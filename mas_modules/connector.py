#!/usr/bin/env python3
"""
MAS Connector - Cloud API 调用层 (方案 B 重构版)

职责：
1. Cloud API 调用 (流式/非流式)
2. 429 处理 (exhausted → 换 Token, rate_limited → 等待重试)
3. Token 获取 (通过 TMR)
4. 非 429 错误重试 (500/超时)

架构: CCP → MAS → Connector → Cloud API
                      ↓
                     TMR
"""

import os
import time
import uuid
import re
import asyncio
import logging
import orjson
import httpx
from typing import List, Dict, Any, AsyncGenerator, Optional
from dataclasses import dataclass

try:
    from .cache import save_thought_signature
except ImportError:
    from cache import save_thought_signature

logger = logging.getLogger("MAS.Connector")

# A1 路由降级链
A1_FALLBACK_CHAIN = {
    "claude-opus-4-5-thinking": ["claude-sonnet-4-5-thinking", "gemini-3-pro-high", "gemini-3-flash"],
    "claude-sonnet-4-5-thinking": ["gemini-3-pro-high", "gemini-3-flash"],
    "gemini-3-pro-high": ["gemini-3-flash"],
    "gemini-3-flash": [],
}


def build_request_body(model_id: str, project_id: str, contents: List[Dict],
                       system_prompt: str, tools: List[Dict], max_tokens: int,
                       auth_source: str, api_config: Dict) -> Dict:
    """构建 Cloud API 请求体"""
    # Gemini 3 thinking 模型需要更大的 maxOutputTokens (思考也消耗 token)
    # 最小 16384，确保有足够空间给思考和输出
    if "gemini-3" in model_id:
        effective_max_tokens = max(max_tokens, 16384)
    else:
        effective_max_tokens = max_tokens
    
    generation_config = {"temperature": 1.0, "topP": 0.95, "maxOutputTokens": effective_max_tokens}

    if api_config.get("format") == "a1":
        session_id = str(uuid.uuid4())
        body = {
            "model": model_id,
            "project": project_id,
            "user_prompt_id": f"{session_id}########1",
            "request": {"contents": contents, "session_id": session_id, "generationConfig": generation_config}
        }
        # A1 格式也需要 system_prompt 和 tools
        if system_prompt:
            body["request"]["systemInstruction"] = {"role": "user", "parts": [{"text": system_prompt}]}
        if tools:
            body["request"]["tools"] = tools
            body["request"]["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
    elif api_config.get("format") == "kiro":
        # Kiro 格式 (CodeWhisperer)
        # model_id 必须是 Claude 模型名
        cw_model_id = "claude-opus-4.5" if "opus" in model_id.lower() else "CLAUDE_SONNET_4_5_20250929_V1_0"

        # 提取 content
        prompt = ""
        # 拼接 System Prompt (因为 Kiro 不支持独立 System Prompt)
        if system_prompt:
            prompt += f"<system>{system_prompt}</system>\n\n"

        for c in contents:
            for p in c.get("parts", []):
                prompt += p.get("text", "")

        body = {
            "conversationState": {
                "chatTriggerType": "MANUAL",
                "conversationId": str(uuid.uuid4()),
                "currentMessage": {
                    "userInputMessage": {
                        "content": prompt,
                        "modelId": cw_model_id,
                        "origin": "AI_EDITOR"
                    }
                }
            }
        }
        # Kiro 暂不支持 Tools，或者需要特殊处理
        # 这里暂时忽略 tools 参数
    else:
        body = {
            "project": project_id,
            "requestId": f"mas-{uuid.uuid4()}",
            "model": model_id,
            "userAgent": "antigravity",
            "request": {"contents": contents, "generationConfig": generation_config}
        }

        if system_prompt:
            body["request"]["systemInstruction"] = {"role": "user", "parts": [{"text": system_prompt}]}
        if tools:
            body["request"]["tools"] = tools
            body["request"]["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}

    return body

# ============================================================================
#                              429 处理配置
# ============================================================================
RATE_LIMIT_MAX_RETRIES = 3          # 速率限制最大重试次数
RATE_LIMIT_DEFAULT_DELAY = 5.0      # 默认等待时间 (秒)
EXHAUSTED_COOLDOWN_MIN = 1          # 最小冷却时间 (秒)
EXHAUSTED_COOLDOWN_MAX = 3600 * 4   # 最大冷却时间 (4小时)
MAX_NON_429_RETRIES = 2             # 非 429 错误 (500/超时) 的重试次数


@dataclass
class Error429Info:
    """429 错误解析结果"""
    error_type: str  # "exhausted" | "rate_limited" | "unknown"
    delay_seconds: float
    message: str


def _parse_time_string(text: str) -> float:
    """
    解析时间字符串，支持多种格式:
    - "1h17m8.351112205" (无 s 后缀)
    - "1h17m8.35s" (有 s 后缀)
    - "51m22.254534133" (无 s 后缀)
    - "36m6.75498371" (分钟+秒，无 s 后缀)
    - "30s"
    - "after 1h17m8.351112205"
    """
    # 匹配 after 后面的时间
    # 格式: [Nh][Nm]N[.N][s] - 小时/分钟可选，秒数必须
    match = re.search(r'after\s+(?:(\d+)h)?(?:(\d+)m)?(\d+(?:\.\d+)?)s?', text)
    if match and match.group(3):
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2) or 0)
        seconds = float(match.group(3))
        return hours * 3600 + minutes * 60 + seconds
    
    # 直接匹配时间格式 (不带 after)
    # 需要更严格的匹配，确保是时间格式
    match = re.search(r'\b(?:(\d+)h)?(?:(\d+)m)?(\d+(?:\.\d+)?)s?\b', text)
    if match and match.group(3):
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2) or 0)
        seconds = float(match.group(3))
        return hours * 3600 + minutes * 60 + seconds
    return 0


def parse_429_error(error_text: str) -> Error429Info:
    """
    解析 429 错误，区分 exhausted 和 rate_limited
    
    关键：用 details 里的 reason 字段判断类型
    - reason: "RESOURCE_EXHAUSTED" → exhausted (换 Token)
    - reason: "RATE_LIMIT_EXCEEDED" → rate_limited (等待重试)
    """
    result = Error429Info(
        error_type="unknown",
        delay_seconds=RATE_LIMIT_DEFAULT_DELAY,
        message=error_text[:200]
    )
    
    try:
        # 尝试解析 JSON
        if error_text.startswith("{"):
            data = orjson.loads(error_text)
        else:
            data = {"message": error_text}
        
        # MAS 返回格式: {"type": "error", "error": {"type": "api_error", "message": "{...}"}}
        if data.get("type") == "error" and "error" in data:
            inner_error = data["error"]
            inner_message = inner_error.get("message", "")
            if inner_message.startswith("{"):
                try:
                    data = orjson.loads(inner_message)
                except:
                    pass
        
        # 提取 error 对象
        error_obj = data.get("error", data)
        message = error_obj.get("message", str(data))
        result.message = message[:200]
        
        # 从 details 提取 reason 和 delay
        details = error_obj.get("details", [])
        reason = None
        retry_delay = None
        quota_reset_delay = None
        
        for detail in details:
            # 提取 reason (在 ErrorInfo 里)
            if detail.get("reason"):
                reason = detail["reason"]
            
            # 提取 retryDelay (在 RetryInfo 里)
            if "retryDelay" in detail:
                delay_str = detail["retryDelay"]
                if delay_str.endswith("s"):
                    retry_delay = float(delay_str[:-1])
            
            # 提取 quotaResetDelay (在 metadata 里)
            metadata = detail.get("metadata", {})
            if "quotaResetDelay" in metadata:
                delay_str = metadata["quotaResetDelay"]
                if delay_str.endswith("ms"):
                    quota_reset_delay = float(delay_str[:-2]) / 1000
                elif delay_str.endswith("s"):
                    quota_reset_delay = float(delay_str[:-1])
        
        # 用 reason 判断类型
        if reason == "RESOURCE_EXHAUSTED":
            result.error_type = "exhausted"
            if quota_reset_delay is not None:
                result.delay_seconds = max(EXHAUSTED_COOLDOWN_MIN, 
                                          min(quota_reset_delay, EXHAUSTED_COOLDOWN_MAX))
            else:
                # 备用: 从 message 解析
                delay = _parse_time_string(message)
                if delay > 0:
                    result.delay_seconds = max(EXHAUSTED_COOLDOWN_MIN, 
                                              min(delay, EXHAUSTED_COOLDOWN_MAX))
        
        elif reason == "RATE_LIMIT_EXCEEDED":
            result.error_type = "rate_limited"
            if retry_delay is not None:
                result.delay_seconds = retry_delay
            elif quota_reset_delay is not None:
                result.delay_seconds = quota_reset_delay
        
        # 如果没有 reason，用 message 作为备用判断
        elif reason is None:
            message_lower = message.lower()
            if "exhausted" in message_lower and "rate limit" not in message_lower:
                result.error_type = "exhausted"
                # 尝试从 message 解析时间 (支持 1h17m8.351112205 格式)
                delay = _parse_time_string(message)
                if delay > 0:
                    result.delay_seconds = max(EXHAUSTED_COOLDOWN_MIN, 
                                              min(delay, EXHAUSTED_COOLDOWN_MAX))
            elif "rate limit" in message_lower:
                result.error_type = "rate_limited"
                if retry_delay:
                    result.delay_seconds = retry_delay
        
    except Exception as e:
        logger.warning(f"Failed to parse 429 error: {e}")
    
    return result


# ============================================================================
#                              非流式调用
# ============================================================================
async def call_cloud_api(
    contents: List[Dict],
    model_id: str,
    system_prompt: str,
    tools: List[Dict],
    max_tokens: int,
    auth_source: str,
    api_config: Dict,
    token: str,
    project_id: str,
    http_client: httpx.AsyncClient,
    wait_for_rate_limit_func,
    auth_id: str = None,
    tmr = None,
    req_id: str = None
) -> Dict:
    """
    异步调用 Cloud API (非流式)
    
    429 处理:
    - exhausted: 标记 Token 冷却，重新获取 Token 重试
    - rate_limited: 等待后用同一 Token 重试，最多 3 次
    """
    await wait_for_rate_limit_func(auth_source)

    body = build_request_body(model_id, project_id, contents, system_prompt, tools, max_tokens, auth_source, api_config)

    url = f"{api_config['base_url']}{api_config['endpoint']}"
    host = api_config['base_url'].replace("https://", "").replace("http://", "")
    user_agent = api_config.get('user_agent', 'antigravity')
    
    def build_headers(tk: str) -> Dict:
        hdrs = {"Authorization": f"Bearer {tk}", "Content-Type": "application/json"}
        if api_config.get("format") == "kiro":
            hdrs["x-amzn-kiro-agent-mode"] = "vibe"
            # Kiro 不需要 Host header (或者需要 codewhisperer 的 Host)
            # httpx 会自动设置 Host，除非手动覆盖
        elif auth_source != "antigravity_legacy":
            hdrs["Host"] = host
            hdrs["User-Agent"] = f"{user_agent}/1.11.3 darwin/arm64"
        return hdrs

    params = {"alt": "sse"} if api_config.get("format") == "a1" else None
    # 返回 Gemini 原始格式
    result = {"parts": []}
    
    current_token = token
    current_auth_id = auth_id
    rate_limit_retries = 0

    for attempt in range(MAX_NON_429_RETRIES + RATE_LIMIT_MAX_RETRIES * 2):
        try:
            headers = build_headers(current_token)
            async with http_client.stream(
                "POST", url, headers=headers, content=orjson.dumps(body), params=params, 
                timeout=httpx.Timeout(120.0, connect=30.0)
            ) as resp:
                if resp.status_code == 429:
                    error_text = await resp.aread()
                    raise Exception(f"429:{error_text.decode()}")
                
                if resp.status_code == 500:
                    error_text = await resp.aread()
                    logger.warning(f"[{req_id}] 500 错误, 重试 ({attempt+1})")
                    await asyncio.sleep(2)
                    continue
                
                # 404 处理: 可能是模型名/格式问题，不是 token 问题
                # 不标记 cooldown，直接返回错误让上层降级
                if resp.status_code == 404:
                    error_text = await resp.aread()
                    error_str = error_text.decode()[:300]
                    logger.warning(f"[{req_id}] 404 错误: {error_str}")
                    return {"error": "not_found", "message": error_str}
                
                if resp.status_code != 200:
                    error_text = await resp.aread()
                    raise Exception(f"API 调用失败 ({resp.status_code}): {error_text.decode()[:500]}")

                async for line in resp.aiter_lines():
                    if line and line.startswith("data: "):
                        try:
                            data = orjson.loads(line[6:])
                            candidates = data.get("response", {}).get("candidates", [])
                            if candidates:
                                for part in candidates[0].get("content", {}).get("parts", []):
                                    result["parts"].append(part)
                        except orjson.JSONDecodeError:
                            pass
                
                # 成功，记录统计
                if tmr and current_auth_id:
                    tmr.record_success(current_auth_id)
                return result
        
        except httpx.TimeoutException as e:
            logger.warning(f"[{req_id}] 超时: {str(e)[:50]}, 重试")
            await asyncio.sleep(2)
            continue
        
        except httpx.ConnectError as e:
            logger.warning(f"[{req_id}] 连接错误: {str(e)[:50]}, 重试")
            await asyncio.sleep(2)
            continue
        
        except Exception as e:
            error_str = str(e)
            if not error_str.startswith("429:"):
                raise
            
            # 429 处理
            error_text = error_str[4:]
            parsed = parse_429_error(error_text)
            
            logger.info(f"[{req_id}] 429 {parsed.error_type}: auth={current_auth_id}, delay={parsed.delay_seconds}s")
            
            if parsed.error_type == "exhausted":
                # Exhausted: 标记冷却，换 Token
                if tmr and current_auth_id:
                    tmr.mark_cooldown(current_auth_id, model_id, int(parsed.delay_seconds), "exhausted")
                    # 重新获取 Token
                    new_token_info = tmr.get_token(model_id)
                    if new_token_info:
                        current_token = new_token_info["access_token"]
                        current_auth_id = new_token_info.get("auth_id")
                        rate_limit_retries = 0
                        logger.info(f"[{req_id}] 换 Token: {current_auth_id}")
                        continue
                    else:
                        raise Exception("no_token_after_exhausted: All tokens exhausted")
                else:
                    raise Exception(f"exhausted: {parsed.message}")
            
            elif parsed.error_type == "rate_limited":
                # Rate limited: 等待重试
                rate_limit_retries += 1
                if rate_limit_retries > RATE_LIMIT_MAX_RETRIES:
                    raise Exception(f"rate_limit_exceeded: After {RATE_LIMIT_MAX_RETRIES} retries")
                
                wait_time = parsed.delay_seconds + 1.0
                logger.info(f"[{req_id}] Rate limited, 等待 {wait_time}s, 重试 {rate_limit_retries}/{RATE_LIMIT_MAX_RETRIES}")
                await asyncio.sleep(wait_time)
                continue
            
            else:
                # Unknown 429
                rate_limit_retries += 1
                if rate_limit_retries > RATE_LIMIT_MAX_RETRIES:
                    raise Exception(f"unknown_429: {parsed.message}")
                await asyncio.sleep(RATE_LIMIT_DEFAULT_DELAY + 1.0)
                continue
    
    raise Exception(f"API 调用失败: 所有重试都失败 (model={model_id})")


# ============================================================================
#                              流式调用
# ============================================================================
async def stream_cloud_api(
    contents: List[Dict],
    model_id: str,
    system_prompt: str,
    tools: List[Dict],
    max_tokens: int,
    auth_source: str,
    api_config: Dict,
    token: str,
    project_id: str,
    http_client: httpx.AsyncClient,
    wait_for_rate_limit_func,
    auth_id: str = None,
    tmr = None,
    req_id: str = None
) -> AsyncGenerator[Dict, None]:
    """
    流式调用 Cloud API
    
    429 处理:
    - exhausted: 标记 Token 冷却，重新获取 Token 重试
    - rate_limited: 等待后用同一 Token 重试，最多 3 次
    
    Yields:
        Dict: Gemini 响应 chunk 或 {"error": ...}
    """
    body = build_request_body(model_id, project_id, contents, system_prompt, tools, max_tokens, auth_source, api_config)

    url = f"{api_config['base_url']}{api_config['endpoint']}"
    host = api_config['base_url'].replace("https://", "").replace("http://", "")
    user_agent = api_config.get('user_agent', 'antigravity')
    
    def build_headers(tk: str) -> Dict:
        hdrs = {"Authorization": f"Bearer {tk}", "Content-Type": "application/json"}
        if api_config.get("format") == "kiro":
            hdrs["x-amzn-kiro-agent-mode"] = "vibe"
        elif auth_source != "antigravity_legacy":
            hdrs["Host"] = host
            hdrs["User-Agent"] = f"{user_agent}/1.11.3 darwin/arm64"
        return hdrs

    params = {"alt": "sse"} if api_config.get("format") == "a1" else None
    
    current_token = token
    current_auth_id = auth_id
    rate_limit_retries = 0

    for attempt in range(MAX_NON_429_RETRIES + RATE_LIMIT_MAX_RETRIES * 2):
        await wait_for_rate_limit_func(auth_source)
        resp = None
        
        try:
            headers = build_headers(current_token)
            resp = await http_client.send(
                http_client.build_request("POST", url, headers=headers, content=orjson.dumps(body), params=params),
                stream=True
            )

            if resp.status_code == 200:
                content_type = resp.headers.get("Content-Type", "")
                if "application/json" in content_type and "text/event-stream" not in content_type:
                    # 非流式响应
                    full_response_text = await resp.aread()
                    try:
                        data = orjson.loads(full_response_text)
                        yield data
                    except orjson.JSONDecodeError:
                        logger.error(f"[{req_id}] Failed to decode JSON: {full_response_text.decode()[:500]}")
                        yield {"error": "json_decode_error", "message": full_response_text.decode()[:500]}
                    finally:
                        await resp.aclose()
                    
                    # 成功，记录统计
                    if tmr and current_auth_id:
                        tmr.record_success(current_auth_id)
                    return
                else:
                    # 流式响应 - 成功，开始 yield
                    try:
                        async for line in resp.aiter_lines():
                            if line and line.startswith("data: "):
                                try:
                                    data = orjson.loads(line[6:])
                                    yield data
                                except orjson.JSONDecodeError:
                                    continue
                    finally:
                        await resp.aclose()
                    
                    # 成功，记录统计
                    if tmr and current_auth_id:
                        tmr.record_success(current_auth_id)
                    return

            # 429 处理
            if resp.status_code == 429:
                body_text = await resp.aread()
                await resp.aclose()
                raise Exception(f"429:{body_text.decode()}")
            
            # 500 重试
            if resp.status_code == 500:
                error_text = await resp.aread()
                await resp.aclose()
                logger.warning(f"[{req_id}] 500 错误, 重试 ({attempt+1})")
                await asyncio.sleep(2)
                continue
            
            # 404 处理: 模型/资源不存在，不是 token 问题
            if resp.status_code == 404:
                error_text = await resp.aread()
                await resp.aclose()
                logger.warning(f"[{req_id}] 404 资源不存在: {error_text.decode()[:200]}")
                # 404 不是 token 问题，直接返回错误，让上层降级
                yield {"error": "not_found", "message": error_text.decode()[:500]}
                return

            # 其他错误
            error_text = await resp.aread()
            await resp.aclose()
            logger.warning(f"[{req_id}] HTTP {resp.status_code}: {error_text.decode()[:300]}")
            yield {"error": f"http_{resp.status_code}", "message": error_text.decode()[:500]}
            return
        
        except httpx.TimeoutException as e:
            if resp:
                await resp.aclose()
            logger.warning(f"[{req_id}] 超时: {str(e)[:50]}, 重试 ({attempt+1})")
            await asyncio.sleep(2)
            continue
        
        except httpx.ConnectError as e:
            if resp:
                await resp.aclose()
            logger.warning(f"[{req_id}] 连接错误: {str(e)[:50]}, 重试 ({attempt+1})")
            await asyncio.sleep(2)
            continue
        
        except Exception as e:
            if resp:
                await resp.aclose()
            
            error_str = str(e)
            if not error_str.startswith("429:"):
                yield {"error": "stream_error", "message": error_str[:500]}
                return
            
            # 429 处理
            error_text = error_str[4:]
            parsed = parse_429_error(error_text)
            
            logger.info(f"[{req_id}] 429 {parsed.error_type}: auth={current_auth_id}, delay={parsed.delay_seconds}s, retry={rate_limit_retries}")
            
            if parsed.error_type == "exhausted":
                # Exhausted: 标记冷却，尝试换 Token 或降级
                if tmr and current_auth_id:
                    tmr.mark_cooldown(current_auth_id, model_id, int(parsed.delay_seconds), "exhausted")
                    # 重新获取 Token
                    new_token_info = tmr.get_token(model_id)
                    if new_token_info:
                        current_token = new_token_info["access_token"]
                        current_auth_id = new_token_info.get("auth_id")
                        rate_limit_retries = 0
                        logger.info(f"[{req_id}] 换 Token: {current_auth_id}")
                        continue
                    else:
                        # 没有可用 Token，返回降级信号
                        fallback_models = A1_FALLBACK_CHAIN.get(model_id, [])
                        if fallback_models:
                            yield {"error": "need_fallback", "fallback_models": fallback_models, "original_model": model_id}
                        else:
                            yield {"error": "no_token_after_exhausted", "message": "All tokens exhausted"}
                        return
                else:
                    yield {"error": "exhausted", "message": parsed.message}
                    return
            
            elif parsed.error_type == "rate_limited":
                # Rate limited: 等待重试
                rate_limit_retries += 1
                if rate_limit_retries > RATE_LIMIT_MAX_RETRIES:
                    yield {"error": "rate_limit_exceeded", "message": f"After {RATE_LIMIT_MAX_RETRIES} retries"}
                    return
                
                wait_time = parsed.delay_seconds + 1.0
                logger.info(f"[{req_id}] Rate limited, 等待 {wait_time}s, 重试 {rate_limit_retries}/{RATE_LIMIT_MAX_RETRIES}")
                await asyncio.sleep(wait_time)
                continue
            
            else:
                # Unknown 429 - 检查是否是 exhausted
                if "exhausted" in parsed.message.lower():
                    # 实际上是 exhausted，走降级
                    if tmr and current_auth_id:
                        tmr.mark_cooldown(current_auth_id, model_id, 3600, "exhausted_unknown")
                        new_token_info = tmr.get_token(model_id)
                        if new_token_info:
                            current_token = new_token_info["access_token"]
                            current_auth_id = new_token_info.get("auth_id")
                            rate_limit_retries = 0
                            logger.info(f"[{req_id}] 换 Token: {current_auth_id}")
                            continue
                        else:
                            fallback_models = A1_FALLBACK_CHAIN.get(model_id, [])
                            if fallback_models:
                                yield {"error": "need_fallback", "fallback_models": fallback_models, "original_model": model_id}
                            else:
                                yield {"error": "exhausted", "message": parsed.message}
                            return
                
                rate_limit_retries += 1
                if rate_limit_retries > RATE_LIMIT_MAX_RETRIES:
                    # 最后一次也检查是否 exhausted
                    if "exhausted" in parsed.message.lower():
                        fallback_models = A1_FALLBACK_CHAIN.get(model_id, [])
                        if fallback_models:
                            yield {"error": "need_fallback", "fallback_models": fallback_models, "original_model": model_id}
                        else:
                            yield {"error": "exhausted", "message": parsed.message}
                    else:
                        yield {"error": "unknown_429", "message": parsed.message}
                    return
                await asyncio.sleep(RATE_LIMIT_DEFAULT_DELAY + 1.0)
                continue
    
    yield {"error": "all_retries_failed", "message": f"API 调用失败: 所有重试都失败 (model={model_id})"}
