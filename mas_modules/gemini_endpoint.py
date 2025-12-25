#!/usr/bin/env python3
"""
MAS Gemini 端点模块
/gemini/v1/* 透传接口，供 CCP 使用
"""

import uuid
import time
import logging
import orjson
import httpx
from typing import Dict, Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

try:
    from .cache import save_thought_signature, get_thought_signature
    from .usage import get_usage_tracker
except ImportError:
    from cache import save_thought_signature, get_thought_signature
    from usage import get_usage_tracker

logger = logging.getLogger("MAS.Gemini")

router = APIRouter(prefix="/gemini/v1", tags=["Gemini"])

# 这些会在 init() 时从主模块注入
_get_token_info_async = None
_http_client = None
_wait_for_rate_limit = None
_api_endpoints = None


def init(get_token_info_async, http_client, wait_for_rate_limit, api_endpoints):
    """初始化模块依赖"""
    global _get_token_info_async, _http_client, _wait_for_rate_limit, _api_endpoints
    _get_token_info_async = get_token_info_async
    _http_client = http_client
    _wait_for_rate_limit = wait_for_rate_limit
    _api_endpoints = api_endpoints


def _inject_thought_signatures(data: dict) -> dict:
    """为请求中的 functionCall 注入缓存的 thoughtSignature"""
    contents = data.get("contents", [])
    for content in contents:
        parts = content.get("parts", [])
        for part in parts:
            if "functionCall" in part:
                fc = part["functionCall"]
                fc_id = fc.get("id", "")
                if fc_id and "thoughtSignature" not in part:
                    cached_sig = get_thought_signature(fc_id)
                    part["thoughtSignature"] = cached_sig or "skip_thought_signature_validator"
    return data


@router.post("/streamGenerateContent")
async def gemini_stream_generate(request: Request):
    """Gemini 格式透传端点 - 真正的异步流式，逐行转发"""
    start_time = time.time()
    req_id = request.headers.get("X-Request-ID", "unknown")
    
    try:
        data = await request.json()
        model = data.pop("model", "gemini-3-pro-high")
        data = _inject_thought_signatures(data)

        token_info = await _get_token_info_async(model)
        auth_source = token_info["auth_source"]
        api_config = _api_endpoints.get(auth_source, _api_endpoints["antigravity"])
        prompt_tokens = len(orjson.dumps(data)) // 4

        # 构建请求体
        if api_config.get("format") == "a1":
            session_id = str(uuid.uuid4())
            body = {
                "model": model, "project": token_info["project_id"],
                "user_prompt_id": f"{session_id}########1",
                "request": {**data, "session_id": session_id}
            }
        else:
            body = {
                "project": token_info["project_id"],
                "requestId": f"ccp-{uuid.uuid4()}",
                "model": model, "userAgent": api_config.get("user_agent", "antigravity"),
                "request": data
            }
        
        url = f"{api_config['base_url']}{api_config['endpoint']}"
        host = api_config['base_url'].replace("https://", "").replace("http://", "")
        headers = {"Authorization": f"Bearer {token_info['access_token']}", "Content-Type": "application/json"}
        if auth_source != "antigravity_legacy":
            headers["Host"] = host
            headers["User-Agent"] = f"{api_config.get('user_agent', 'antigravity')}/1.11.3 darwin/arm64"
        
        await _wait_for_rate_limit(auth_source)
        params = {"alt": "sse"} if api_config.get("format") == "a1" else None
        
        async def generate():
            """流式生成器 - 逐行读取并立即转发"""
            output_chars = 0
            real_prompt_tokens = 0
            real_output_tokens = 0
            
            async with _http_client.stream(
                "POST", url, headers=headers, content=orjson.dumps(body),
                params=params, timeout=httpx.Timeout(300.0, connect=30.0)
            ) as resp:
                if resp.status_code != 200:
                    error_text = await resp.aread()
                    error_str = error_text.decode()[:1000]
                    # 记录详细错误信息
                    logger.warning(f"[{req_id}] HTTP {resp.status_code} 错误详情: {error_str}")
                    try:
                        error_json = orjson.loads(error_text)
                        yield f"data: {orjson.dumps(error_json).decode()}\n\n"
                    except:
                        yield f"data: {orjson.dumps({'error': {'message': error_str[:500]}}).decode()}\n\n"
                    return
                
                async for line in resp.aiter_lines():
                    if line and line.startswith("data: "):
                        try:
                            parsed = orjson.loads(line[6:])
                            gemini_resp = parsed.get("response", parsed)
                            
                            # 提取 usageMetadata
                            usage_meta = gemini_resp.get("usageMetadata", {})
                            if usage_meta:
                                real_prompt_tokens = usage_meta.get("promptTokenCount", 0)
                                real_output_tokens = usage_meta.get("candidatesTokenCount", 0)
                            
                            candidates = gemini_resp.get("candidates", [])
                            if candidates:
                                for part in candidates[0].get("content", {}).get("parts", []):
                                    if "text" in part:
                                        output_chars += len(part["text"])
                                    if "functionCall" in part and part.get("thoughtSignature"):
                                        fc_id = part["functionCall"].get("id", "")
                                        if fc_id:
                                            save_thought_signature(fc_id, part["thoughtSignature"])
                                
                                finish_reason = candidates[0].get("finishReason")
                                if finish_reason:
                                    yield f"data: {orjson.dumps(gemini_resp).decode()}\n\n"
                                    break
                            
                            yield f"data: {orjson.dumps(gemini_resp).decode()}\n\n"
                        except Exception as e:
                            logger.warning(f"[{req_id}] 解析行失败: {e}")
                
                yield "data: [DONE]\n\n"
                
                # 记录 usage
                duration_ms = int((time.time() - start_time) * 1000)
                final_prompt = real_prompt_tokens if real_prompt_tokens > 0 else prompt_tokens
                final_output = real_output_tokens if real_output_tokens > 0 else (output_chars // 4)
                tracker = get_usage_tracker()
                await tracker.track(model, final_prompt, final_output, "gemini_stream", duration_ms)
        
        return StreamingResponse(
            generate(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )
        
    except Exception as e:
        logger.error(f"[GEMINI] 错误: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)


@router.post("/generateContent")
async def gemini_generate(request: Request):
    """Gemini 格式透传端点 (非流式)"""
    start_time = time.time()
    try:
        data = await request.json()
        model = data.pop("model", "gemini-3-pro-high")
        data = _inject_thought_signatures(data)
        prompt_tokens = len(orjson.dumps(data)) // 4

        token_info = await _get_token_info_async(model)
        auth_source = token_info["auth_source"]
        api_config = _api_endpoints.get(auth_source, _api_endpoints["antigravity"])
        endpoint = "/v1internal:generateContent"

        if api_config.get("format") == "a1":
            session_id = str(uuid.uuid4())
            body = {
                "model": model, "project": token_info["project_id"],
                "user_prompt_id": f"{session_id}########1",
                "request": data
            }
        else:
            body = {
                "project": token_info["project_id"],
                "requestId": f"ccp-{uuid.uuid4()}",
                "model": model, "userAgent": api_config.get("user_agent", "antigravity"),
                "request": data
            }

        url = f"{api_config['base_url']}{endpoint}"
        host = api_config['base_url'].replace("https://", "").replace("http://", "")
        headers = {"Authorization": f"Bearer {token_info['access_token']}", "Content-Type": "application/json"}
        if auth_source != "antigravity_legacy":
            headers["Host"] = host
            headers["User-Agent"] = f"{api_config.get('user_agent', 'antigravity')}/1.11.3 darwin/arm64"
        
        await _wait_for_rate_limit(auth_source)
        resp = await _http_client.post(url, headers=headers, content=orjson.dumps(body), timeout=120)
        
        if resp.status_code != 200:
            error_text = resp.text[:1000]
            logger.warning(f"[GEMINI] HTTP {resp.status_code} 错误详情: {error_text}")
            try:
                return JSONResponse(resp.json(), status_code=resp.status_code)
            except:
                return JSONResponse({"error": {"message": error_text[:500]}}, status_code=resp.status_code)
        
        result = resp.json()
        gemini_resp = result.get("response", result)
        
        # 从 usageMetadata 获取真实 token 数
        usage_meta = gemini_resp.get("usageMetadata", {})
        real_prompt_tokens = usage_meta.get("promptTokenCount", 0)
        real_output_tokens = usage_meta.get("candidatesTokenCount", 0)
        
        output_chars = 0
        candidates = gemini_resp.get("candidates", [])
        if candidates:
            for part in candidates[0].get("content", {}).get("parts", []):
                if "text" in part:
                    output_chars += len(part["text"])
                if "functionCall" in part and part.get("thoughtSignature"):
                    fc_id = part["functionCall"].get("id", "")
                    if fc_id:
                        save_thought_signature(fc_id, part["thoughtSignature"])
        
        duration_ms = int((time.time() - start_time) * 1000)
        final_prompt = real_prompt_tokens if real_prompt_tokens > 0 else prompt_tokens
        final_output = real_output_tokens if real_output_tokens > 0 else (output_chars // 4)
        tracker = get_usage_tracker()
        await tracker.track(model, final_prompt, final_output, "gemini", duration_ms)
        
        return JSONResponse(gemini_resp)
        
    except Exception as e:
        logger.error(f"[GEMINI] 错误: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)
