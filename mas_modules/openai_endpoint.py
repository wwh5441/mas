#!/usr/bin/env python3
"""
MAS OpenAI 端点模块
/v1/chat/completions 等 OpenAI 兼容接口
"""

import uuid
import time
import logging
import orjson
from typing import Dict, List, Any, AsyncGenerator

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.requests import ClientDisconnect

try:
    from .cache import save_thought_signature, get_thought_signature
    from .connector import stream_cloud_api, call_cloud_api
    from .usage import get_usage_tracker
except ImportError:
    from cache import save_thought_signature, get_thought_signature
    from connector import stream_cloud_api, call_cloud_api
    from usage import get_usage_tracker

logger = logging.getLogger("MAS.OpenAI")

router = APIRouter(prefix="/v1", tags=["OpenAI"])

# ============================================================================
#                         格式转换函数
# ============================================================================
def openai_to_gemini_messages(messages: List[Dict], get_thought_signature_func=None) -> tuple:
    """OpenAI messages → Gemini contents，支持图片/音频/视频"""
    contents = []
    system_prompt = None

    i = 0
    while i < len(messages):
        msg = messages[i]
        role = msg.get("role", "user")
        content = msg.get("content", "")

        if role == "system":
            system_prompt = content if isinstance(content, str) else str(content)
            i += 1
            continue

        gemini_role = "model" if role == "assistant" else "user"
        parts = []

        if isinstance(content, str):
            if content:
                parts.append({"text": content})
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, dict):
                    item_type = item.get("type", "")
                    if item_type == "text":
                        parts.append({"text": item.get("text", "")})
                    elif item_type == "image_url":
                        # 图片
                        image_url = item.get("image_url", {})
                        url = image_url.get("url", "") if isinstance(image_url, dict) else str(image_url)
                        part = _parse_data_url(url)
                        if part:
                            parts.append(part)
                    elif item_type == "image":
                        # Anthropic 风格图片
                        source = item.get("source", {})
                        if source.get("type") == "base64":
                            parts.append({
                                "inlineData": {
                                    "mimeType": source.get("media_type", "image/jpeg"),
                                    "data": source.get("data", "")
                                }
                            })
                    elif item_type == "input_audio":
                        # 音频 (OpenAI 格式)
                        audio_data = item.get("input_audio", {})
                        if audio_data.get("data"):
                            fmt = audio_data.get("format", "wav")
                            mime_map = {"wav": "audio/wav", "mp3": "audio/mp3", "webm": "audio/webm", "ogg": "audio/ogg"}
                            parts.append({
                                "inlineData": {
                                    "mimeType": mime_map.get(fmt, f"audio/{fmt}"),
                                    "data": audio_data["data"]
                                }
                            })
                    elif item_type == "audio_url":
                        # 音频 URL
                        audio_url = item.get("audio_url", {})
                        url = audio_url.get("url", "") if isinstance(audio_url, dict) else str(audio_url)
                        part = _parse_data_url(url, default_mime="audio/wav")
                        if part:
                            parts.append(part)
                    elif item_type == "video_url":
                        # 视频 URL
                        video_url = item.get("video_url", {})
                        url = video_url.get("url", "") if isinstance(video_url, dict) else str(video_url)
                        part = _parse_data_url(url, default_mime="video/mp4")
                        if part:
                            parts.append(part)
                    elif item_type == "file":
                        # 通用文件 (PDF 等)
                        file_data = item.get("file", {})
                        if file_data.get("data"):
                            parts.append({
                                "inlineData": {
                                    "mimeType": file_data.get("mime_type", "application/pdf"),
                                    "data": file_data["data"]
                                }
                            })
                        elif file_data.get("url"):
                            part = _parse_data_url(file_data["url"], default_mime="application/pdf")
                            if part:
                                parts.append(part)

        # assistant tool_calls → functionCall
        if role == "assistant" and msg.get("tool_calls"):
            for tc in msg["tool_calls"]:
                func = tc.get("function", {})
                args_str = func.get("arguments", "{}")
                try:
                    args = orjson.loads(args_str) if isinstance(args_str, str) else args_str
                except:
                    args = {}
                tc_id = tc.get("id", f"call_{uuid.uuid4().hex[:24]}")
                fc_part = {"functionCall": {"id": tc_id, "name": func.get("name", ""), "args": args}}
                if get_thought_signature_func:
                    cached_sig = get_thought_signature_func(tc_id)
                    fc_part["thoughtSignature"] = cached_sig or "skip_thought_signature_validator"
                parts.append(fc_part)

        # tool → functionResponse
        if role == "tool":
            tool_responses = []
            while i < len(messages) and messages[i].get("role") == "tool":
                tool_msg = messages[i]
                tool_call_id = tool_msg.get("tool_call_id", f"call_{uuid.uuid4().hex[:24]}")
                tool_content = tool_msg.get("content", "")
                if not isinstance(tool_content, str):
                    tool_content = orjson.dumps(tool_content).decode()
                tool_responses.append({
                    "functionResponse": {
                        "id": tool_call_id,
                        "name": tool_msg.get("name", "tool"),
                        "response": {"result": tool_content[:8000]}
                    }
                })
                i += 1
            contents.append({"role": "user", "parts": tool_responses})
            continue

        if parts:
            contents.append({"role": gemini_role, "parts": parts})
        i += 1

    return contents, system_prompt


def _parse_data_url(url: str, default_mime: str = "image/jpeg") -> dict:
    """解析 data URL 或 http URL"""
    if url.startswith("data:"):
        try:
            header, data = url.split(",", 1)
            mime_type = header.split(":")[1].split(";")[0]
            return {"inlineData": {"mimeType": mime_type, "data": data}}
        except:
            return None
    elif url.startswith("http"):
        return {"fileData": {"mimeType": default_mime, "fileUri": url}}
    return None


def openai_tools_to_gemini(tools: List[Dict]) -> List[Dict]:
    """OpenAI tools → Gemini functionDeclarations"""
    if not tools:
        return None
    declarations = []
    for tool in tools:
        if tool.get("type") == "function":
            func = tool.get("function", {})
            params = _clean_schema(func.get("parameters", {}))
            declarations.append({
                "name": func.get("name", ""),
                "description": func.get("description", ""),
                "parameters": params
            })
    return [{"functionDeclarations": declarations}] if declarations else None


def _clean_schema(schema: Any) -> Any:
    """清理 schema 中不支持的字段"""
    if not isinstance(schema, dict):
        return schema
    skip_keys = {"$schema", "additionalProperties", "default", "$id", "$ref", "definitions", "$defs", "examples", "title", "const", "minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum"}
    properties_keys = set(schema.get("properties", {}).keys()) if isinstance(schema.get("properties"), dict) else set()
    cleaned = {}
    for k, v in schema.items():
        if k in skip_keys:
            continue
        if k == "required" and isinstance(v, list) and properties_keys:
            filtered = [r for r in v if r in properties_keys]
            if filtered:
                cleaned[k] = filtered
            continue
        if isinstance(v, dict):
            cleaned[k] = _clean_schema(v)
        elif isinstance(v, list):
            cleaned[k] = [_clean_schema(i) if isinstance(i, dict) else i for i in v]
        else:
            cleaned[k] = v
    return cleaned

# 这些会在 init() 时从主模块注入
_get_token_info_async = None
_http_client = None
_wait_for_rate_limit = None
_resolve_model = None
_api_endpoints = None
_get_model_limits = None
_model_auth_map = None
_models = None


def init(get_token_info_async, http_client, wait_for_rate_limit, 
         resolve_model, api_endpoints, get_model_limits, model_auth_map, models):
    """初始化模块依赖"""
    global _get_token_info_async, _http_client, _wait_for_rate_limit
    global _resolve_model, _api_endpoints, _get_model_limits, _model_auth_map, _models
    _get_token_info_async = get_token_info_async
    _http_client = http_client
    _wait_for_rate_limit = wait_for_rate_limit
    _resolve_model = resolve_model
    _api_endpoints = api_endpoints
    _get_model_limits = get_model_limits
    _model_auth_map = model_auth_map
    _models = models


async def stream_openai_response(
    contents: List[Dict], model: str, system_prompt: str,
    tools: List[Dict], max_tokens: int, source: str,
    start_time: float, req_id: str = None
) -> AsyncGenerator[str, None]:
    """OpenAI 格式异步流式响应"""
    response_id = f"chatcmpl-{uuid.uuid4().hex[:8]}"
    created = int(time.time())
    full_text = ""
    tool_calls = []

    try:
        token_info = await _get_token_info_async(model)
        auth_source = token_info["auth_source"]
        api_config = _api_endpoints.get(auth_source, _api_endpoints["antigravity"])

        async for data in stream_cloud_api(
            contents=contents, model_id=model, system_prompt=system_prompt,
            tools=tools, max_tokens=max_tokens, auth_source=auth_source,
            api_config=api_config, token=token_info["access_token"],
            project_id=token_info["project_id"], http_client=_http_client,
            wait_for_rate_limit_func=_wait_for_rate_limit, req_id=req_id
        ):
            candidates = data.get("candidates", [])
            if not candidates:
                candidates = data.get("response", {}).get("candidates", [])
            if candidates:
                for part in candidates[0].get("content", {}).get("parts", []):
                    if "text" in part and not part.get("thought"):
                        text = part["text"]
                        full_text += text
                        chunk = {
                            "id": response_id, "object": "chat.completion.chunk",
                            "created": created, "model": model,
                            "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]
                        }
                        yield f"data: {orjson.dumps(chunk).decode()}\n\n"
                    elif "functionCall" in part:
                        fc = part["functionCall"]
                        tc_id = fc.get("id", f"call_{uuid.uuid4().hex[:24]}")
                        tc = {
                            "id": tc_id, "type": "function",
                            "function": {"name": fc.get("name", ""), "arguments": orjson.dumps(fc.get("args", {})).decode()}
                        }
                        tool_calls.append(tc)
                        if part.get("thoughtSignature"):
                            save_thought_signature(tc_id, part["thoughtSignature"])
                        chunk = {
                            "id": response_id, "object": "chat.completion.chunk",
                            "created": created, "model": model,
                            "choices": [{"index": 0, "delta": {"tool_calls": [{"index": len(tool_calls)-1, "id": tc["id"], "type": "function", "function": tc["function"]}]}, "finish_reason": None}]
                        }
                        yield f"data: {orjson.dumps(chunk).decode()}\n\n"

        finish_reason = "tool_calls" if tool_calls else "stop"
        final_chunk = {
            "id": response_id, "object": "chat.completion.chunk",
            "created": created, "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}]
        }
        yield f"data: {orjson.dumps(final_chunk).decode()}\n\n"
        yield "data: [DONE]\n\n"

        # 记录用量
        duration_ms = int((time.time() - start_time) * 1000)
        prompt_tokens = sum(len(orjson.dumps(c)) for c in contents) // 4
        output_tokens = len(full_text) // 4
        tracker = get_usage_tracker()
        await tracker.track(model, prompt_tokens, output_tokens, source, duration_ms)

    except Exception as e:
        logger.error(f"[STREAM_ERROR] {e}")
        yield f"data: {orjson.dumps({'error': {'message': str(e)}}).decode()}\n\n"


@router.post("/chat/completions")
async def chat_completions(request: Request):
    """OpenAI 兼容的 chat completions 接口"""
    try:
        data = await request.json()
        model_input = data.get("model", "claude-sonnet")
        messages = data.get("messages", [])
        stream = data.get("stream", False)
        tools = data.get("tools", None)
        max_tokens = data.get("max_tokens", 64000)
        
        source = request.headers.get("X-Client-ID", "unknown")
        req_id = request.headers.get("X-Request-ID")
        start_time = time.time()

        if not messages:
            return JSONResponse({"error": {"message": "messages is required"}}, status_code=400)

        model_id = _resolve_model(model_input)
        contents, system_prompt = openai_to_gemini_messages(messages, get_thought_signature)
        gemini_tools = openai_tools_to_gemini(tools)

        if stream:
            return StreamingResponse(
                stream_openai_response(contents, model_id, system_prompt, gemini_tools, max_tokens, source, start_time, req_id),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
            )
        else:
            token_info = await _get_token_info_async(model_id)
            auth_source = token_info["auth_source"]
            api_config = _api_endpoints.get(auth_source, _api_endpoints["antigravity"])
            
            result = await call_cloud_api(
                contents=contents, model_id=model_id, system_prompt=system_prompt,
                tools=gemini_tools, max_tokens=max_tokens, auth_source=auth_source,
                api_config=api_config, token=token_info["access_token"],
                project_id=token_info["project_id"], http_client=_http_client,
                wait_for_rate_limit_func=_wait_for_rate_limit
            )
            
            # Gemini parts → OpenAI 格式
            text = ""
            tool_calls = []
            for part in result.get("parts", []):
                if "text" in part and not part.get("thought"):
                    text += part["text"]
                elif "functionCall" in part:
                    fc = part["functionCall"]
                    tc_id = fc.get("id", f"call_{uuid.uuid4().hex[:24]}")
                    tool_calls.append({
                        "id": tc_id,
                        "type": "function",
                        "function": {"name": fc.get("name", ""), "arguments": orjson.dumps(fc.get("args", {})).decode()}
                    })
                    if part.get("thoughtSignature"):
                        save_thought_signature(tc_id, part["thoughtSignature"])
            
            duration_ms = int((time.time() - start_time) * 1000)
            prompt_tokens = sum(len(orjson.dumps(c)) for c in contents) // 4
            output_tokens = len(text) // 4
            tracker = get_usage_tracker()
            await tracker.track(model_id, prompt_tokens, output_tokens, source, duration_ms)

            message = {"role": "assistant", "content": text}
            finish_reason = "stop"
            if tool_calls:
                finish_reason = "tool_calls"
                message["tool_calls"] = tool_calls
                if not message["content"]:
                    message["content"] = None

            return JSONResponse({
                "id": f"chatcmpl-{uuid.uuid4().hex[:8]}",
                "object": "chat.completion",
                "created": int(time.time()),
                "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
                "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": output_tokens, "total_tokens": prompt_tokens + output_tokens}
            })

    except ClientDisconnect:
        return JSONResponse({"error": {"message": "Client disconnected"}}, status_code=499)
    except Exception as e:
        logger.error(f"[ERROR] {e}")
        return JSONResponse({"error": {"message": str(e)}}, status_code=500)


@router.get("/models")
async def list_models(status: str = "false", quota: str = "false"):
    """列出所有可用模型"""
    check_status = status.lower() == "true"
    models = []
    
    for model_id, auth_type in _model_auth_map.items():
        limits = _get_model_limits(model_id)
        if "image" in model_id:
            model_type, owned_by = "image", "google"
        elif "gemini" in model_id:
            model_type, owned_by = "text", "google"
        elif "claude" in model_id:
            model_type, owned_by = "text", "anthropic"
        else:
            model_type, owned_by = "text", "openai"

        model_info = {"id": model_id, "object": "model", "type": model_type, "owned_by": owned_by, "auth_type": auth_type, "limits": limits}
        if check_status:
            try:
                token_info = await _get_token_info_async(model_id)
                model_info["status"] = "available" if token_info.get("access_token") else "unavailable"
            except:
                model_info["status"] = "error"
        models.append(model_info)

    for alias, model_id in _models.items():
        if alias != model_id:
            models.append({"id": alias, "object": "model", "type": "alias", "owned_by": "alias", "maps_to": model_id})

    return JSONResponse({"object": "list", "data": models})


@router.get("/models/{model_id}/quota")
async def get_model_quota(model_id: str):
    """检查单个模型的配额状态"""
    resolved_id = _resolve_model(model_id)
    auth_type = _model_auth_map.get(resolved_id)
    if not auth_type:
        return JSONResponse({"error": f"Unknown model: {model_id}"}, status_code=404)
    limits = _get_model_limits(resolved_id)
    return JSONResponse({"model": resolved_id, "alias": model_id if model_id != resolved_id else None, "limits": limits})


@router.get("/usage")
async def get_usage(date: str = None):
    tracker = get_usage_tracker()
    return JSONResponse(tracker.get_summary(date))


@router.get("/usage/today")
async def get_today_usage():
    tracker = get_usage_tracker()
    return JSONResponse(tracker.get_summary())
