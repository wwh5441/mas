"""
TMR 配置 - API 端点、模型映射等

路由说明:
- A1: 主路由 (Claude, Gemini 3 Pro High)
- A1.img: 图像生成路由 (Gemini 3 Pro Image)
- A2: Legacy 路由 (Gemini 3 Pro Preview)
- C: CLI 路由 (Gemini 2.5)
- K: Kiro 路由 (Claude via Kiro)

使用前请根据你的实际情况修改 API_ENDPOINTS 中的 base_url
"""

# ========== API 端点配置 ==========
API_ENDPOINTS = {
    "A1": {
        "base_url": "https://daily-cloudcode-pa.sandbox.googleapis.com",
        "endpoint": "/v1internal:streamGenerateContent",
        "format": "a1",
        "user_agent": "antigravity",
        "params": {"alt": "sse"}
    },
    "A2": {
        "base_url": "https://daily-cloudcode-pa.sandbox.googleapis.com",
        "endpoint": "/v1internal:streamGenerateContent",
        "format": "a2",
        "user_agent": "antigravity",
        "params": None
    },
    "C": {
        "base_url": "https://cloudcode-pa.googleapis.com",
        "endpoint": "/v1internal:streamGenerateContent",
        "format": "a1",
        "user_agent": "gemini-cli",
        "params": {"alt": "sse"}
    },
    "K": {
        "base_url": "https://codewhisperer.us-east-1.amazonaws.com",
        "endpoint": "/generateAssistantResponse",
        "format": "kiro",
        "user_agent": "KiroIDE",
        "params": None
    },
    # 兼容旧代码的别名
    "antigravity": {
        "base_url": "https://daily-cloudcode-pa.sandbox.googleapis.com",
        "endpoint": "/v1internal:streamGenerateContent",
        "format": "a1",
        "user_agent": "antigravity",
        "params": {"alt": "sse"}
    },
    "antigravity_legacy": {
        "base_url": "https://daily-cloudcode-pa.sandbox.googleapis.com",
        "endpoint": "/v1internal:streamGenerateContent",
        "format": "a1",
        "user_agent": "antigravity",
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
    "claude-3-5-haiku-20241022": "gemini-3-pro-high",
    "claude-haiku-4-5-20251001": "gemini-3-pro-high",
    "claude-3-5-sonnet-20241022": "claude-sonnet-4-5-thinking",
    "claude-sonnet-4-20250514": "claude-sonnet-4-5-thinking",
    "claude-sonnet-4-5-20250929": "claude-sonnet-4-5-thinking",
    "claude-3-opus-20240229": "claude-opus-4-5-thinking",
    "claude-opus-4-20250514": "claude-opus-4-5-thinking",
    "claude-opus-4-1-20250805": "claude-opus-4-5-thinking",
    # 内部别名
    "claude-sonnet": "claude-sonnet-4-5-thinking",
    "claude-sonnet-4-5": "claude-sonnet-4-5-thinking",
    "claude-sonnet-4-5-thinking": "claude-sonnet-4-5-thinking",
    "claude-opus": "claude-opus-4-5-thinking",
    "claude-opus-4-5": "claude-opus-4-5-thinking",
    "claude-opus-4-5-thinking": "claude-opus-4-5-thinking",
    "claude-4-sonnet": "claude-sonnet-4-5-thinking",
    "claude-4-opus": "claude-opus-4-5-thinking",
    "gemini-3-pro": "gemini-3-pro-high",
    "gemini-3-pro-high": "gemini-3-pro-high",
    "gemini-3-pro-preview": "gemini-3-pro-preview",
    "gemini-2.5-flash": "gemini-2.5-flash",
    "gemini-2.5-pro": "gemini-2.5-pro",
    # Kiro 模型
    "claude-opus-4-5-kiro": "claude-opus-4-5-kiro",
    "claude-sonnet-4-5-kiro": "claude-sonnet-4-5-kiro",
}

# ========== 模型 → 认证来源映射 ==========
MODEL_AUTH_MAP = {
    # A1 模型
    "claude-sonnet-4-5-thinking": "antigravity",
    "claude-opus-4-5-thinking": "antigravity",
    "gemini-3-pro-high": "antigravity",
    "gemini-3-flash": "antigravity",
    "gpt-oss-120b-medium": "antigravity",

    # A2 模型
    "gemini-3-pro-preview": "antigravity_legacy",
    # C 模型
    "gemini-2.5-flash": "cli",
    "gemini-2.5-pro": "cli",
    # K 模型
    "claude-opus-4-5-kiro": "kiro",
    "claude-sonnet-4-5-kiro": "kiro",
}

# ========== 模型限制 ==========
MODEL_LIMITS = {
    "claude-sonnet-4-5-thinking": {"max_input": 200000, "max_output": 65000, "rpm": 50, "tpm": 100000},
    "claude-opus-4-5-thinking": {"max_input": 200000, "max_output": 65000, "rpm": 20, "tpm": 50000},
    "claude-opus-4-5-kiro": {"max_input": 200000, "max_output": 4096, "rpm": 50, "tpm": 100000},
    "gemini-3-pro-high": {"max_input": 1800000, "max_output": 65000, "rpm": 50, "tpm": 100000},

    "gemini-2.5-flash": {"max_input": 1000000, "max_output": 65000, "rpm": 100, "tpm": 200000},
    "gemini-2.5-pro": {"max_input": 1000000, "max_output": 65000, "rpm": 50, "tpm": 100000},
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
        "antigravity_legacy": "A2",
        "cli": "C",
        "kiro": "K"
    }
    return route_map.get(auth_source, "A1")

def get_model_limits(model_id: str) -> dict:
    """获取模型限制"""
    resolved = MODELS.get(model_id, model_id)
    return MODEL_LIMITS.get(resolved, {"max_input": 100000, "max_output": 8192})
