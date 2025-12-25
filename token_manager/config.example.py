"""
TMR 配置示例 - 复制为 config.py 并填入你的配置

路由说明:
- A1: 主路由 (Claude, Gemini 3 Pro High)
- A2: Legacy 路由 (Gemini 3 Pro Preview)
- C: CLI 路由 (Gemini 2.5)
- K: Kiro 路由 (Claude via Kiro)
"""

# ========== API 端点配置 ==========
API_ENDPOINTS = {
    "A1": {
        "base_url": "https://your-api-endpoint.com",
        "endpoint": "/v1/chat",
        "format": "a1",
        "user_agent": "your-agent",
        "params": {"alt": "sse"}
    },
    "C": {
        "base_url": "https://cloudcode-pa.googleapis.com",
        "endpoint": "/v1internal:streamGenerateContent",
        "format": "a1",
        "user_agent": "gemini-cli",
        "params": {"alt": "sse"}
    },
    # 兼容旧代码的别名
    "antigravity": {
        "base_url": "https://your-api-endpoint.com",
        "endpoint": "/v1/chat",
        "format": "a1",
        "user_agent": "your-agent",
        "params": {"alt": "sse"}
    },
    "cli": {
        "base_url": "https://cloudcode-pa.googleapis.com",
        "endpoint": "/v1internal:streamGenerateContent",
        "format": "a1",
        "user_agent": "gemini-cli",
        "params": {"alt": "sse"}
    }
}

# ========== 模型别名映射 ==========
MODELS = {
    # Anthropic 模型名 → 内部模型
    "claude-3-5-sonnet-20241022": "claude-sonnet-4-5-thinking",
    "claude-sonnet-4-20250514": "claude-sonnet-4-5-thinking",
    "claude-3-opus-20240229": "claude-opus-4-5-thinking",
    
    # 内部别名
    "claude-sonnet": "claude-sonnet-4-5-thinking",
    "claude-opus": "claude-opus-4-5-thinking",
    "gemini-3-pro": "gemini-3-pro-high",
}

# ========== 模型 → 认证来源映射 ==========
MODEL_AUTH_MAP = {
    "claude-sonnet-4-5-thinking": "antigravity",
    "claude-opus-4-5-thinking": "antigravity",
    "gemini-3-pro-high": "antigravity",
    "gemini-3-flash": "antigravity",
    "gemini-2.5-flash": "cli",
    "gemini-2.5-pro": "cli",
}

# ========== 模型限制 ==========
MODEL_LIMITS = {
    "claude-sonnet-4-5-thinking": {"max_input": 200000, "max_output": 65000, "rpm": 50},
    "claude-opus-4-5-thinking": {"max_input": 200000, "max_output": 65000, "rpm": 20},
    "gemini-3-pro-high": {"max_input": 1800000, "max_output": 65000, "rpm": 50},
    "gemini-2.5-flash": {"max_input": 1000000, "max_output": 65000, "rpm": 100},
    "gemini-2.5-pro": {"max_input": 1000000, "max_output": 65000, "rpm": 50},
}

# ========== 辅助函数 ==========
def get_auth_source_for_model(model_id: str) -> str:
    """根据模型 ID 获取认证来源"""
    resolved = MODELS.get(model_id, model_id)
    return MODEL_AUTH_MAP.get(resolved, MODEL_AUTH_MAP.get(model_id, "antigravity"))

def get_route_for_auth_source(auth_source: str) -> str:
    """根据认证来源获取路由 ID"""
    route_map = {
        "antigravity": "A1",
        "cli": "C",
    }
    return route_map.get(auth_source, "A1")

def get_model_limits(model_id: str) -> dict:
    """获取模型限制"""
    resolved = MODELS.get(model_id, model_id)
    return MODEL_LIMITS.get(resolved, {"max_input": 100000, "max_output": 8192})
