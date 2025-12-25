#!/usr/bin/env python3
"""
MAS Anthropic 端点模块 - 方案 B 重构版

接收 Anthropic 格式请求，转换为 Gemini 格式调用云端，再转回 Anthropic 格式响应。
包含完整的 429 处理逻辑 (通过 connector)。

架构: CCP → MAS /anthropic/v1/messages → Connector → Cloud API
                                            ↓
                                           TMR
"""

import uuid
import time
import logging
import orjson
import httpx
from typing import Dict, List, Any, Optional, AsyncGenerator

try:
    from .cache import get_thought_signature, save_thought_signature
    from .connector import stream_cloud_api, call_cloud_api, build_request_body
except ImportError:
    from cache import get_thought_signature, save_thought_signature
    from connector import stream_cloud_api, call_cloud_api, build_request_body

logger = logging.getLogger("MAS.Anthropic")


def _clean_schema(schema: Any) -> Any:
    """清理 schema 中不支持的字段"""
    if not isinstance(schema, dict):
        return schema
    skip_keys = {"$schema", "additionalProperties", "default", "$id", "$ref", "definitions", "$defs", 
                 "examples", "title", "const", "minItems", "maxItems", "minLength", "maxLength", 
                 "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "pattern", "format",
                 "uniqueItems", "multipleOf", "contentEncoding", "contentMediaType"}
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


def convert_anthropic_to_gemini(
    messages: List[Dict],
    system_prompt: Any,
    anthropic_tools: List[Dict] = None
) -> tuple:
    """
    Anthropic 格式直接转 Gemini 格式 (参考 LiteLLM 逻辑)
    
    核心规则:
    1. assistant + tool_use → model 消息 (text + functionCall)
    2. user + tool_result → 紧跟的 user 消息 (只有 functionResponse parts)
    3. functionResponse 必须紧跟在 functionCall 之后
    
    Returns:
        (contents, sys_prompt, gemini_tools, missing_signatures)
    """
    contents = []
    sys_prompt = None
    missing_signatures = []
    
    # 处理 system
    if system_prompt:
        if isinstance(system_prompt, str):
            sys_prompt = system_prompt
        elif isinstance(system_prompt, list):
            sys_prompt = "\n".join(p.get("text", "") for p in system_prompt if p.get("type") == "text")
    
    # 第一遍: 收集所有 tool_use 信息 (id → name)
    tool_info = {}
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, list):
            for b in content:
                if b.get("type") == "tool_use":
                    tool_info[b.get("id", "")] = b.get("name", "")
    
    # 第二遍: 转换消息
    msg_i = 0
    tool_call_responses = []  # 收集 functionResponse parts
    
    while msg_i < len(messages):
        msg = messages[msg_i]
        role = msg.get("role", "user")
        content = msg.get("content", "")
        
        # === USER 消息 ===
        if role == "user":
            user_parts = []
            
            if isinstance(content, str):
                if content:
                    user_parts.append({"text": content})
            elif isinstance(content, list):
                for block in content:
                    block_type = block.get("type", "")
                    
                    if block_type == "text":
                        text = block.get("text", "")
                        if text:
                            # 如果有待处理的 tool_result，先 flush
                            if tool_call_responses:
                                contents.append({"role": "user", "parts": tool_call_responses})
                                tool_call_responses = []
                            user_parts.append({"text": text})
                    
                    elif block_type == "tool_result":
                        # 先 flush 之前的 user_parts
                        if user_parts:
                            contents.append({"role": "user", "parts": user_parts})
                            user_parts = []
                        
                        tool_use_id = block.get("tool_use_id", "")
                        result_content = block.get("content", "")
                        
                        # 解析 content
                        if isinstance(result_content, list):
                            result_content = "\n".join(
                                str(x.get("text", x) if isinstance(x, dict) else x)
                                for x in result_content
                            )
                        
                        fr_part = {
                            "functionResponse": {
                                "id": tool_use_id,  # Gemini 3 需要 id
                                "name": tool_info.get(tool_use_id, "tool"),
                                "response": {"content": str(result_content)[:8000]}
                            }
                        }
                        # thoughtSignature
                        cached_sig = get_thought_signature(tool_use_id)
                        if cached_sig:
                            fr_part["thoughtSignature"] = cached_sig
                        
                        tool_call_responses.append(fr_part)
            
            # flush user_parts
            if user_parts:
                # 先 flush tool_call_responses
                if tool_call_responses:
                    contents.append({"role": "user", "parts": tool_call_responses})
                    tool_call_responses = []
                contents.append({"role": "user", "parts": user_parts})
            
            msg_i += 1
            continue
        
        # === ASSISTANT 消息 ===
        if role == "assistant":
            # 先 flush 之前的 tool_call_responses
            if tool_call_responses:
                contents.append({"role": "user", "parts": tool_call_responses})
                tool_call_responses = []
            
            assistant_parts = []
            has_function_call = False
            
            if isinstance(content, str):
                if content and content != "(no content)":
                    assistant_parts.append({"text": content})
            elif isinstance(content, list):
                for block in content:
                    block_type = block.get("type", "")
                    
                    if block_type == "text":
                        text = block.get("text", "")
                        # 过滤空文本和 "(no content)"，特别是 functionCall 后面的
                        if text and text != "(no content)":
                            # 如果已经有 functionCall，不再添加 text
                            # (Gemini 要求 functionCall 后面紧跟 functionResponse)
                            if not has_function_call:
                                assistant_parts.append({"text": text})
                    
                    elif block_type == "tool_use":
                        has_function_call = True
                        fc_id = block.get("id", f"call_{uuid.uuid4().hex[:24]}")
                        fc_part = {
                            "functionCall": {
                                "id": fc_id,  # Gemini 3 需要 id
                                "name": block.get("name", ""),
                                "args": block.get("input", {})
                            }
                        }
                        # thoughtSignature
                        cached_sig = get_thought_signature(fc_id)
                        if cached_sig:
                            fc_part["thoughtSignature"] = cached_sig
                        else:
                            missing_signatures.append(fc_id)
                        
                        assistant_parts.append(fc_part)
            
            if assistant_parts:
                contents.append({"role": "model", "parts": assistant_parts})
            
            msg_i += 1
            continue
        
        msg_i += 1
    
    # 最后 flush 剩余的 tool_call_responses
    if tool_call_responses:
        contents.append({"role": "user", "parts": tool_call_responses})
    
    # 转换 tools
    gemini_tools = None
    if anthropic_tools:
        declarations = []
        for tool in anthropic_tools:
            params = _clean_schema(tool.get("input_schema", {}))
            declarations.append({
                "name": tool.get("name", ""),
                "description": tool.get("description", ""),
                "parameters": params
            })
        gemini_tools = [{"functionDeclarations": declarations}] if declarations else None
    
    return contents, sys_prompt, gemini_tools, missing_signatures


async def stream_anthropic_response(
    contents: List[Dict],
    model_id: str,
    sys_prompt: Optional[str],
    gemini_tools: Optional[List[Dict]],
    max_tokens: int,
    auth_source: str,
    api_config: Dict,
    token: str,
    project_id: str,
    http_client: Any,
    wait_for_rate_limit_func: Any,
    req_id: str,
    auth_id: str = None,
    tmr: Any = None,
    step_logger: Any = None,
    get_token_func: Any = None,
    api_endpoints: Dict = None
) -> AsyncGenerator[str, None]:
    """
    流式 Anthropic 响应 - 方案 B 版本 (支持降级)
    
    使用 connector.stream_cloud_api 处理 Cloud 调用和 429 重试，
    然后将 Gemini 响应转换为 Anthropic SSE 格式。
    支持 A1 路由内降级: opus → sonnet → gemini3 → gemini3-flash
    """
    response_id = f"msg_{uuid.uuid4().hex[:24]}"
    full_text = ""
    tool_uses = []
    first_byte_logged = False
    has_error = False
    
    current_model = model_id
    current_token = token
    current_project = project_id
    current_auth_source = auth_source
    current_api_config = api_config
    current_auth_id = auth_id
    
    while True:
        try:
            async for chunk in stream_cloud_api(
                contents=contents,
                model_id=current_model,
                system_prompt=sys_prompt,
                tools=gemini_tools,
                max_tokens=max_tokens,
                auth_source=current_auth_source,
                api_config=current_api_config,
                token=current_token,
                project_id=current_project,
                http_client=http_client,
                wait_for_rate_limit_func=wait_for_rate_limit_func,
                auth_id=current_auth_id,
                tmr=tmr,
                req_id=req_id
            ):
                # 检查是否需要降级
                if chunk.get("error") == "need_fallback":
                    fallback_models = chunk.get("fallback_models", [])
                    original_model = chunk.get("original_model", current_model)
                    
                    # 尝试降级到下一个模型
                    fallback_success = False
                    for fallback_model in fallback_models:
                        if get_token_func:
                            try:
                                new_token_info = await get_token_func(fallback_model)
                                if new_token_info and new_token_info.get("access_token"):
                                    current_model = fallback_model
                                    current_token = new_token_info["access_token"]
                                    current_project = new_token_info.get("project_id", current_project)
                                    current_auth_source = new_token_info.get("auth_source", current_auth_source)
                                    current_auth_id = new_token_info.get("auth_id")
                                    if api_endpoints:
                                        current_api_config = api_endpoints.get(current_auth_source, current_api_config)
                                    logger.info(f"[{req_id}] 降级: {original_model} → {fallback_model}")
                                    fallback_success = True
                                    break
                            except Exception as e:
                                logger.warning(f"[{req_id}] 降级到 {fallback_model} 失败: {e}")
                                continue
                    
                    if fallback_success:
                        # 重新开始循环，用新模型
                        break
                    else:
                        # 所有降级都失败
                        has_error = True
                        yield f"event: error\ndata: {orjson.dumps({'type': 'error', 'error': {'type': 'all_models_exhausted', 'message': 'All models exhausted'}}).decode()}\n\n"
                        return
                
                # 检查其他错误 - 某些错误可以尝试降级
                if chunk.get("error"):
                    error_code = chunk.get("error", "unknown")
                    error_msg = chunk.get("message", "")
                    
                    # 可降级的错误类型: 403, 429 相关, token 无效等
                    # 注意: 400 Bad Request 不降级，因为是请求格式问题
                    degradable_errors = ["http_403", "http_500", "http_502", "http_503", "http_504",
                                        "token_invalid", "exhausted", "no_token_after_exhausted", 
                                        "rate_limit_exceeded", "unknown_429", "all_retries_failed"]
                    
                    if error_code in degradable_errors or ("invalid" in error_msg.lower() and "400" not in error_code):
                        # 尝试降级
                        from .connector import A1_FALLBACK_CHAIN
                        fallback_models = A1_FALLBACK_CHAIN.get(current_model, [])
                        
                        if fallback_models and get_token_func:
                            fallback_success = False
                            for fallback_model in fallback_models:
                                try:
                                    new_token_info = await get_token_func(fallback_model)
                                    if new_token_info and new_token_info.get("access_token"):
                                        logger.info(f"[{req_id}] 错误 {error_code} 触发降级: {current_model} → {fallback_model}")
                                        current_model = fallback_model
                                        current_token = new_token_info["access_token"]
                                        current_project = new_token_info.get("project_id", current_project)
                                        current_auth_source = new_token_info.get("auth_source", current_auth_source)
                                        current_auth_id = new_token_info.get("auth_id")
                                        if api_endpoints:
                                            current_api_config = api_endpoints.get(current_auth_source, current_api_config)
                                        fallback_success = True
                                        break
                                except Exception as e:
                                    logger.warning(f"[{req_id}] 降级到 {fallback_model} 失败: {e}")
                                    continue
                            
                            if fallback_success:
                                break  # 重新开始 while 循环
                    
                    # 无法降级，返回错误
                    has_error = True
                    yield f"event: error\ndata: {orjson.dumps({'type': 'error', 'error': {'type': error_code, 'message': error_msg}}).decode()}\n\n"
                    return
                
                # 云端返回第一个 chunk 时，先 yield message_start
                if not first_byte_logged:
                    msg_start = {
                        'type': 'message_start',
                        'message': {
                            'id': response_id, 'type': 'message', 'role': 'assistant',
                            'content': [], 'model': current_model,
                            'stop_reason': None, 'stop_sequence': None,
                            'usage': {'input_tokens': 0, 'output_tokens': 0}
                        }
                    }
                    yield f"event: message_start\ndata: {orjson.dumps(msg_start).decode()}\n\n"
                    yield f"event: content_block_start\ndata: {orjson.dumps({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}}).decode()}\n\n"
                    first_byte_logged = True

                # === 解析 Kiro 格式 (CodeWhisperer SSE) ===
                if "assistantResponseEvent" in chunk:
                    event = chunk["assistantResponseEvent"]
                    text_chunk = event.get("content") or event.get("token", "")
                    if text_chunk:
                        full_text += text_chunk
                        yield f"event: content_block_delta\ndata: {orjson.dumps({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': text_chunk}}).decode()}\n\n"
                    continue

                # === 解析 Gemini 响应 ===
                data_chunk = chunk.get("response", chunk)
                candidates = data_chunk.get("candidates", [])
                if candidates:
                    for part in candidates[0].get("content", {}).get("parts", []):
                        if "text" in part and not part.get("thought"):
                            text = part["text"]
                            full_text += text
                            yield f"event: content_block_delta\ndata: {orjson.dumps({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': text}}).decode()}\n\n"
                        elif "functionCall" in part:
                            fc = part["functionCall"]
                            tool_id = fc.get("id") or f"toolu_{uuid.uuid4().hex[:24]}"
                            tool_uses.append({
                                "type": "tool_use",
                                "id": tool_id,
                                "name": fc.get("name", ""),
                                "input": fc.get("args", {})
                            })
                            if part.get("thoughtSignature"):
                                save_thought_signature(tool_id, part["thoughtSignature"])
            else:
                # for 循环正常结束，没有 break
                break
            
            # 如果是 break 出来的（降级），继续外层 while 循环
            continue
        
        except Exception as e:
            logger.error(f"[{req_id}] stream_anthropic_response 错误: {e}")
            yield f"event: error\ndata: {orjson.dumps({'type': 'error', 'error': {'type': 'stream_error', 'message': str(e)}}).decode()}\n\n"
            return
    
    if has_error:
        return
    
    # 如果没有收到任何数据，也要发送 message_start
    if not first_byte_logged:
        msg_start = {
            'type': 'message_start',
            'message': {
                'id': response_id, 'type': 'message', 'role': 'assistant',
                'content': [], 'model': current_model,
                'stop_reason': None, 'stop_sequence': None,
                'usage': {'input_tokens': 0, 'output_tokens': 0}
            }
        }
        yield f"event: message_start\ndata: {orjson.dumps(msg_start).decode()}\n\n"
        yield f"event: content_block_start\ndata: {orjson.dumps({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}}).decode()}\n\n"
    
    # content_block_stop
    yield f"event: content_block_stop\ndata: {orjson.dumps({'type': 'content_block_stop', 'index': 0}).decode()}\n\n"
    
    # tool_use blocks
    for i, tool_use in enumerate(tool_uses):
        idx = i + 1
        yield f"event: content_block_start\ndata: {orjson.dumps({'type': 'content_block_start', 'index': idx, 'content_block': {'type': 'tool_use', 'id': tool_use['id'], 'name': tool_use['name'], 'input': {}}}).decode()}\n\n"
        input_json = orjson.dumps(tool_use.get('input', {})).decode()
        yield f"event: content_block_delta\ndata: {orjson.dumps({'type': 'content_block_delta', 'index': idx, 'delta': {'type': 'input_json_delta', 'partial_json': input_json}}).decode()}\n\n"
        yield f"event: content_block_stop\ndata: {orjson.dumps({'type': 'content_block_stop', 'index': idx}).decode()}\n\n"
    
    # message_delta + message_stop
    stop_reason = "tool_use" if tool_uses else "end_turn"
    yield f"event: message_delta\ndata: {orjson.dumps({'type': 'message_delta', 'delta': {'stop_reason': stop_reason, 'stop_sequence': None}, 'usage': {'output_tokens': len(full_text) // 4}}).decode()}\n\n"
    yield f"event: message_stop\ndata: {orjson.dumps({'type': 'message_stop'}).decode()}\n\n"


async def call_anthropic_api(
    contents: List[Dict],
    model_id: str,
    sys_prompt: Optional[str],
    gemini_tools: Optional[List[Dict]],
    max_tokens: int,
    auth_source: str,
    api_config: Dict,
    token: str,
    project_id: str,
    http_client: Any,
    wait_for_rate_limit_func: Any,
    req_id: str,
    auth_id: str = None,
    tmr: Any = None
) -> Dict:
    """
    非流式 Anthropic 响应
    
    Gemini parts → Anthropic content blocks
    """
    try:
        result = await call_cloud_api(
            contents=contents,
            model_id=model_id,
            system_prompt=sys_prompt,
            tools=gemini_tools,
            max_tokens=max_tokens,
            auth_source=auth_source,
            api_config=api_config,
            token=token,
            project_id=project_id,
            http_client=http_client,
            wait_for_rate_limit_func=wait_for_rate_limit_func,
            auth_id=auth_id,
            tmr=tmr,
            req_id=req_id
        )
        
        # Gemini parts → Anthropic content blocks
        content_blocks = []
        has_tool_use = False
        
        for part in result.get("parts", []):
            if "text" in part and not part.get("thought"):
                content_blocks.append({"type": "text", "text": part["text"]})
            
            elif "functionCall" in part:
                has_tool_use = True
                fc = part["functionCall"]
                tool_id = fc.get("id", f"toolu_{uuid.uuid4().hex[:24]}")
                content_blocks.append({
                    "type": "tool_use",
                    "id": tool_id,
                    "name": fc.get("name", ""),
                    "input": fc.get("args", {})
                })
                # 保存 thoughtSignature
                if part.get("thoughtSignature"):
                    save_thought_signature(tool_id, part["thoughtSignature"])
        
        stop_reason = "tool_use" if has_tool_use else "end_turn"
        
        return {
            "id": f"msg_{uuid.uuid4().hex[:24]}",
            "type": "message",
            "role": "assistant",
            "model": model_id,
            "content": content_blocks,
            "stop_reason": stop_reason,
            "usage": {"input_tokens": 0, "output_tokens": 0}
        }
    
    except Exception as e:
        logger.error(f"[{req_id}] Call error: {e}")
        return {
            "type": "error",
            "error": {"type": "api_error", "message": str(e)}
        }
