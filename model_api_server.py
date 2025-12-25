#!/usr/bin/env python3
"""
统一模型 API 服务 (8000 端口) - FastAPI 异步版本

OpenAI 兼容 API - /v1/chat/completions
Gemini 透传 API - /gemini/v1/*
Anthropic 兼容 API - /anthropic/v1/messages

路由已拆分至 mas_modules/ 目录下。
"""

import os
import time
import logging
import asyncio
import uuid
from typing import Dict, Any, Optional
from contextlib import asynccontextmanager
import concurrent.futures

import httpx
import uvicorn
import orjson
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse, PlainTextResponse

# ============================================================================
#                              日志配置
# ============================================================================
LOG_DIR = os.path.join(os.path.dirname(__file__), "logs")
os.makedirs(LOG_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [MAS] %(message)s',
    handlers=[
        logging.FileHandler(os.path.join(LOG_DIR, "mas.log"), encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("MAS")

# ============================================================================
#                              导入配置和模块
# ============================================================================
try:
    from .token_manager import get_tmr
    from .token_manager.config import (
        MODELS, MODEL_AUTH_MAP, API_ENDPOINTS,
        get_auth_source_for_model, get_model_limits
    )
except ImportError:
    from token_manager import get_tmr
    from token_manager.config import (
        MODELS, MODEL_AUTH_MAP, API_ENDPOINTS,
        get_auth_source_for_model, get_model_limits
    )

# 导入拆分后的端点模块
from mas_modules import openai_endpoint, gemini_endpoint
from mas_modules.anthropic_endpoint import (
    convert_anthropic_to_gemini, 
    stream_anthropic_response,
    call_anthropic_api
)
from mas_modules.connector import stream_cloud_api, call_cloud_api
from mas_modules.usage import get_usage_tracker
from claude_code_proxy import endpoint as ccp_endpoint

# ============================================================================
#                              全局实例
# ============================================================================
http_client: httpx.AsyncClient = None
_tmr = None
_api_request_lock: Optional[asyncio.Lock] = None
_last_api_request_time: Dict[str, float] = {}

MIN_API_INTERVAL = {"antigravity": 0.1, "cli": 0.1, "default": 0.1}


async def wait_for_rate_limit(auth_source: str = "default"):
    """异步等待以满足速率限制"""
    global _last_api_request_time, _api_request_lock
    if _api_request_lock is None:
        _api_request_lock = asyncio.Lock()

    interval = MIN_API_INTERVAL.get(auth_source, MIN_API_INTERVAL["default"])
    async with _api_request_lock:
        now = time.time()
        last_time = _last_api_request_time.get(auth_source, 0)
        target_time = max(now, last_time + interval)
        wait_time = target_time - now
        _last_api_request_time[auth_source] = target_time

    if wait_time > 0.001:
        await asyncio.sleep(wait_time)


def resolve_model(model: str) -> str:
    """模型别名解析"""
    return MODELS.get(model, model)


async def get_token_info_async(model_id: str, max_retries: int = 1) -> Dict[str, Any]:
    """统一的 Token 获取接口 - 异步版本"""
    loop = asyncio.get_event_loop()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        try:
            result = await asyncio.wait_for(
                loop.run_in_executor(executor, _get_token_info_sync, model_id, max_retries),
                timeout=10.0
            )
            return result
        except asyncio.TimeoutError:
            raise Exception(f"Token 获取超时 (model={model_id})")


def _get_token_info_sync(model_id: str, max_retries: int = 1) -> Dict[str, Any]:
    """同步版本的 Token 获取"""
    global _tmr
    auth_source = get_auth_source_for_model(model_id)

    for attempt in range(max_retries):
        try:
            if _tmr is None:
                _tmr = get_tmr()
            token_info = _tmr.get_token(model_id)
            if token_info and token_info.get("access_token"):
                return {
                    "access_token": token_info["access_token"],
                    "project_id": token_info.get("project_id", "unknown"),
                    "auth_source": token_info.get("auth_source", auth_source),
                    "auth_id": token_info.get("auth_id"),
                    "from_tmr": True
                }
        except Exception as e:
            logger.warning(f"[TMR] 获取 Token 失败: {e}")
            break  # 不重试，直接失败让上层降级

    raise Exception(f"无法获取有效 Token: model={model_id}")


# ============================================================================
#                              FastAPI App
# ============================================================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    global http_client, _tmr
    http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(300.0, connect=30.0),
        limits=httpx.Limits(max_connections=50, max_keepalive_connections=20)
    )
    
    # 初始化 TMR
    _tmr = get_tmr()
    
    # 初始化端点模块
    openai_endpoint.init(
        get_token_info_async=get_token_info_async,
        http_client=http_client,
        wait_for_rate_limit=wait_for_rate_limit,
        resolve_model=resolve_model,
        api_endpoints=API_ENDPOINTS,
        get_model_limits=get_model_limits,
        model_auth_map=MODEL_AUTH_MAP,
        models=MODELS
    )
    gemini_endpoint.init(
        get_token_info_async=get_token_info_async,
        http_client=http_client,
        wait_for_rate_limit=wait_for_rate_limit,
        api_endpoints=API_ENDPOINTS
    )
    
    # 初始化 CCP
    ccp_endpoint.init(
        anthropic_messages_handler=_handle_anthropic_messages,
        call_model_for_compress=_call_model_for_compress
    )
    
    logger.info("[INIT] MAS 启动完成")
    yield
    if http_client:
        await http_client.aclose()
    logger.info("[SHUTDOWN] MAS 关闭")


app = FastAPI(title="Model API Server", version="4.0", lifespan=lifespan)

# 注册路由
app.include_router(openai_endpoint.router)
app.include_router(gemini_endpoint.router)
app.include_router(ccp_endpoint.router)


# Claude Code 遥测端点 (空响应，避免 404 日志)
@app.post("/anthropic/api/event_logging/batch")
async def anthropic_event_logging():
    return {"status": "ok"}

# ============================================================================
#                    Anthropic 端点 (需要访问 http_client)
# ============================================================================

async def _call_model_for_compress(model: str, messages: list, system: str) -> str:
    """用于压缩的模型调用函数"""
    try:
        token_info = await get_token_info_async(model)
        contents = [{"role": "user", "parts": [{"text": messages[0]["content"]}]}]
        
        result = await call_cloud_api(
            contents=contents,
            model_id=model,
            system_prompt=system,
            tools=[],
            max_tokens=4096,
            auth_source=token_info.get("auth_source", "antigravity"),
            api_config=API_ENDPOINTS.get("antigravity"),
            token=token_info["access_token"],
            project_id=token_info.get("project_id", "unknown"),
            http_client=http_client,
            wait_for_rate_limit_func=wait_for_rate_limit,
            auth_id=token_info.get("auth_id"),
            tmr=_tmr,
            req_id=f"compress-{uuid.uuid4().hex[:8]}"
        )
        
        # 提取文本
        text_parts = [p.get("text", "") for p in result.get("parts", []) if "text" in p]
        return "".join(text_parts)
    except Exception as e:
        logger.error(f"[Compress] 调用模型失败: {e}")
        raise


async def _handle_anthropic_messages(request: Request, data: dict = None):
    """Anthropic 消息处理核心逻辑"""
    start_time = time.time()
    req_id = request.headers.get("X-Request-ID", f"anth-{uuid.uuid4().hex[:8]}")
    
    try:
        if data is None:
            data = await request.json()
        
        model_input = data.get("model", "claude-sonnet-4")
        messages = data.get("messages", [])
        system_prompt = data.get("system", "")
        max_tokens = data.get("max_tokens", 64000)
        stream = data.get("stream", False)
        anthropic_tools = data.get("tools", [])
        
        model_id = resolve_model(model_input)

        # ========== 模型降级策略 ==========
        fallback_chain = [model_id]

        if model_id == "claude-opus-4-5-thinking":
            fallback_chain = [
                "claude-opus-4-5-thinking",
                "claude-sonnet-4-5-thinking",
                "claude-opus-4-5-kiro",
                "gemini-3-pro-high",
                "gemini-3-flash"
            ]
        elif model_id == "claude-sonnet-4-5-thinking":
            fallback_chain = [
                "claude-sonnet-4-5-thinking",
                "claude-sonnet-4-5-kiro",
                "gemini-3-pro-high",
                "gemini-3-flash"
            ]

        last_error = None

        for attempt_model_id in fallback_chain:
            try:
                if attempt_model_id != model_id:
                    logger.info(f"[{req_id}] 降级尝试: {model_id} -> {attempt_model_id}")

                contents, sys_prompt, gemini_tools, _ = convert_anthropic_to_gemini(
                    messages, system_prompt, anthropic_tools
                )

                auth_header = request.headers.get("Authorization", "")
                auth_id = None

                if auth_header.startswith("Bearer ") and request.headers.get("X-Auth-Source"):
                    token = auth_header[7:]
                    project_id = request.headers.get("X-Project-ID", "unknown")
                    auth_source = request.headers.get("X-Auth-Source", "antigravity")
                    auth_id = request.headers.get("X-Auth-ID")
                else:
                    token_info = await get_token_info_async(attempt_model_id)
                    token = token_info["access_token"]
                    project_id = token_info["project_id"]
                    auth_source = token_info["auth_source"]
                    auth_id = token_info.get("auth_id")

                if auth_source == "kiro":
                    route_key = "K"
                else:
                    from token_manager.config import get_route_for_auth_source
                    route_key = get_route_for_auth_source(auth_source)

                api_config = API_ENDPOINTS.get(route_key, API_ENDPOINTS["antigravity"])

                global _tmr
                if _tmr is None:
                    _tmr = get_tmr()
                tmr = _tmr

                if stream:
                    generator = stream_anthropic_response(
                        contents=contents, model_id=attempt_model_id, sys_prompt=sys_prompt,
                        gemini_tools=gemini_tools, max_tokens=max_tokens,
                        auth_source=auth_source, api_config=api_config,
                        token=token, project_id=project_id,
                        http_client=http_client, wait_for_rate_limit_func=wait_for_rate_limit,
                        req_id=req_id, auth_id=auth_id, tmr=tmr, step_logger=None,
                        get_token_func=get_token_info_async, api_endpoints=API_ENDPOINTS
                    )

                    return StreamingResponse(
                        generator,
                        media_type="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Request-ID": req_id}
                    )
                else:
                    result = await call_anthropic_api(
                        contents=contents, model_id=attempt_model_id, sys_prompt=sys_prompt,
                        gemini_tools=gemini_tools, max_tokens=max_tokens,
                        auth_source=auth_source, api_config=api_config,
                        token=token, project_id=project_id,
                        http_client=http_client, wait_for_rate_limit_func=wait_for_rate_limit,
                        req_id=req_id, auth_id=auth_id, tmr=tmr
                    )

                    if result.get("type") == "error":
                        error_msg = result.get("error", {}).get("message", "")
                        raise Exception(f"API Error: {error_msg}")

                    return JSONResponse(result, headers={"X-Request-ID": req_id})

            except Exception as e:
                last_error = e
                logger.warning(f"[{req_id}] 模型 {attempt_model_id} 失败: {e}")
                if attempt_model_id == fallback_chain[-1]:
                    break
                continue

        raise last_error if last_error else Exception("Unknown error")
    
    except Exception as e:
        logger.error(f"[ANTHROPIC] 错误: {e}")
        return JSONResponse(
            {"type": "error", "error": {"type": "api_error", "message": str(e)}}, 
            status_code=500, 
            headers={"X-Request-ID": req_id}
        )


@app.post("/anthropic/v1/messages")
async def anthropic_messages(request: Request):
    """
    Anthropic 格式端点 - 方案 B 版本
    
    CCP 直接调用此端点，MAS 负责:
    1. Token 获取 (通过 TMR)
    2. 格式转换 (Anthropic → Gemini → Anthropic)
    3. 429 处理 (exhausted → 换 Token, rate_limited → 等待重试)
    """
    return await _handle_anthropic_messages(request)


# ============================================================================
#                              通用端点
# ============================================================================
@app.get("/health")
async def health():
    """健康检查"""
    status = {"status": "ok", "timestamp": int(time.time())}
    test_models = {"antigravity": "claude-sonnet-4-5", "cli": "gemini-2.5-flash"}
    for src, test_model in test_models.items():
        try:
            token_info = await get_token_info_async(test_model)
            status[f"{src}_auth"] = "ok" if token_info.get("access_token") else "unavailable"
        except Exception as e:
            status[f"{src}_auth"] = f"error: {str(e)[:50]}"
    return JSONResponse(status)


@app.get("/")
async def index():
    return JSONResponse({
        "service": "Model API Server",
        "version": "4.0",
        "endpoints": ["/v1/*", "/gemini/v1/*", "/anthropic/v1/messages", "/health", "/guide"]
    })


@app.get("/guide", response_class=PlainTextResponse)
async def api_guide(request: Request):
    """API 接入文档"""
    host = request.headers.get("host", "localhost:8000")
    guide_path = os.path.join(os.path.dirname(__file__), "static", "guide.md")
    with open(guide_path, "r", encoding="utf-8") as f:
        content = f.read().replace("{{HOST}}", host)
    return content


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
