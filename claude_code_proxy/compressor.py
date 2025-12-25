#!/usr/bin/env python3
"""
上下文压缩模块

当对话历史过长时，调用模型生成摘要，替换早期消息。
"""

import logging
from typing import List, Dict, Any, Tuple

logger = logging.getLogger("MAS.CCP.Compressor")

# 压缩配置
MAX_MESSAGES_BEFORE_COMPRESS = 50  # 超过这个数量触发压缩
KEEP_RECENT_MESSAGES = 10  # 压缩后保留最近的消息数
COMPRESS_MODEL = "gemini-2.5-flash"  # 用于压缩的模型

COMPRESS_PROMPT = """请将以下对话历史压缩成一个简洁的摘要，保留关键信息：
1. 用户的主要目标和需求
2. 已完成的重要操作
3. 当前的工作状态和上下文
4. 重要的代码片段或文件路径

对话历史：
{history}

请用中文输出摘要，格式清晰，不超过 2000 字。"""


def estimate_tokens(messages: List[Dict]) -> int:
    """粗略估算 token 数量"""
    total_chars = 0
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, str):
            total_chars += len(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict):
                    if block.get("type") == "text":
                        total_chars += len(block.get("text", ""))
                    elif block.get("type") == "tool_use":
                        total_chars += len(str(block.get("input", {})))
                    elif block.get("type") == "tool_result":
                        total_chars += len(str(block.get("content", "")))
    # 粗略估算: 1 token ≈ 4 字符 (中英混合)
    return total_chars // 3


def should_compress(messages: List[Dict], max_tokens: int = 180000) -> bool:
    """判断是否需要压缩"""
    if len(messages) > MAX_MESSAGES_BEFORE_COMPRESS:
        return True
    if estimate_tokens(messages) > max_tokens:
        return True
    return False


def format_messages_for_compress(messages: List[Dict]) -> str:
    """将消息格式化为压缩用的文本"""
    lines = []
    for i, msg in enumerate(messages):
        role = msg.get("role", "unknown")
        content = msg.get("content", "")
        
        if isinstance(content, str):
            text = content[:1000]  # 截断过长内容
        elif isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    if block.get("type") == "text":
                        parts.append(block.get("text", "")[:500])
                    elif block.get("type") == "tool_use":
                        parts.append(f"[调用工具: {block.get('name', '')}]")
                    elif block.get("type") == "tool_result":
                        result = str(block.get("content", ""))[:200]
                        parts.append(f"[工具结果: {result}]")
            text = " ".join(parts)
        else:
            text = str(content)[:500]
        
        lines.append(f"[{role}]: {text[:800]}")
    
    return "\n".join(lines)


async def compress_messages(
    messages: List[Dict],
    call_model_func: Any,
    system_prompt: str = ""
) -> Tuple[List[Dict], str]:
    """
    压缩消息历史
    
    Args:
        messages: 原始消息列表
        call_model_func: 调用模型的函数 async def(model, messages, system) -> str
        system_prompt: 原始 system prompt
    
    Returns:
        (压缩后的消息列表, 新的 system prompt)
    """
    if len(messages) <= KEEP_RECENT_MESSAGES:
        return messages, system_prompt
    
    # 分割: 早期消息用于压缩，保留最近的消息
    messages_to_compress = messages[:-KEEP_RECENT_MESSAGES]
    recent_messages = messages[-KEEP_RECENT_MESSAGES:]
    
    # 格式化早期消息
    history_text = format_messages_for_compress(messages_to_compress)
    
    # 调用模型生成摘要
    compress_request = COMPRESS_PROMPT.format(history=history_text)
    
    try:
        summary = await call_model_func(
            model=COMPRESS_MODEL,
            messages=[{"role": "user", "content": compress_request}],
            system=""
        )
        logger.info(f"[Compressor] 压缩完成: {len(messages_to_compress)} 条消息 → 摘要 {len(summary)} 字符")
    except Exception as e:
        logger.error(f"[Compressor] 压缩失败: {e}")
        # 压缩失败，简单截断
        summary = f"[历史摘要: 之前有 {len(messages_to_compress)} 条对话，因压缩失败已省略]"
    
    # 构建新的 system prompt
    new_system = system_prompt
    if summary:
        if new_system:
            new_system = f"{new_system}\n\n--- 对话历史摘要 ---\n{summary}"
        else:
            new_system = f"--- 对话历史摘要 ---\n{summary}"
    
    return recent_messages, new_system
