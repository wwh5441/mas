#!/usr/bin/env python3
"""
Claude Code Proxy 端点

提供 /claude_code_proxy 路由，带上下文压缩功能。
"""

import uuid
import time
import logging
import orjson
from typing import Dict, Any
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .compressor import should_compress, compress_messages, estimate_tokens

logger = logging.getLogger("MAS.CCP")

router = APIRouter(prefix="/claude_code_proxy", tags=["Claude Code Proxy"])

# 模块依赖 (由 init 注入)
_anthropic_messages_handler = None
_call_model_for_compress = None


def init(anthropic_messages_handler, call_model_for_compress):
    """
    初始化模块依赖
    
    Args:
        anthropic_messages_handler: /anthropic/v1/messages 的处理函数
        call_model_for_compress: 用于压缩的模型调用函数
    """
    global _anthropic_messages_handler, _call_model_for_compress
    _anthropic_messages_handler = anthropic_messages_handler
    _call_model_for_compress = call_model_for_compress


@router.post("/v1/messages")
async def ccp_messages(request: Request):
    """
    Claude Code Proxy 端点 - 带上下文压缩
    
    接收 Anthropic 格式请求，检测是否需要压缩，然后转发到内部处理。
    """
    req_id = f"ccp-{uuid.uuid4().hex[:8]}"
    start_time = time.time()
    
    try:
        data = await request.json()
        messages = data.get("messages", [])
        system_prompt = data.get("system", "")
        
        # 估算 token
        token_estimate = estimate_tokens(messages)
        logger.info(f"[{req_id}] 收到请求: {len(messages)} 条消息, 约 {token_estimate} tokens")
        
        # 检查是否需要压缩
        if should_compress(messages):
            logger.info(f"[{req_id}] 触发压缩...")
            
            if _call_model_for_compress:
                messages, system_prompt = await compress_messages(
                    messages=messages,
                    call_model_func=_call_model_for_compress,
                    system_prompt=system_prompt
                )
                data["messages"] = messages
                data["system"] = system_prompt
                
                new_token_estimate = estimate_tokens(messages)
                logger.info(f"[{req_id}] 压缩完成: {token_estimate} → {new_token_estimate} tokens")
            else:
                logger.warning(f"[{req_id}] 压缩函数未初始化，跳过压缩")
        
        # 转发到 anthropic 处理
        if _anthropic_messages_handler:
            # 创建新的 request 对象，带修改后的 body
            # 由于 FastAPI 的 request.json() 只能调用一次，我们需要直接调用处理函数
            return await _anthropic_messages_handler(request, data)
        else:
            return JSONResponse(
                {"type": "error", "error": {"type": "server_error", "message": "Handler not initialized"}},
                status_code=500
            )
    
    except Exception as e:
        logger.error(f"[{req_id}] 错误: {e}")
        return JSONResponse(
            {"type": "error", "error": {"type": "api_error", "message": str(e)}},
            status_code=500
        )


@router.get("/health")
async def ccp_health():
    """CCP 健康检查"""
    return JSONResponse({
        "status": "ok",
        "service": "Claude Code Proxy",
        "features": ["context_compression"]
    })
