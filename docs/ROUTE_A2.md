# Route A2: Antigravity Legacy 路由

> **认证类型**: `antigravity_service`  
> **代码标识**: `antigravity_legacy`  
> **API 端点**: `https://daily-cloudcode-pa.sandbox.googleapis.com`

---

## 概述

A2 是 Antigravity 的备用路由，直接从运行中的 Antigravity 服务或本地数据库获取 `access_token`，无需 OAuth 刷新。

## 支持模型

| 模型 | 说明 |
|------|------|
| `gemini-3-pro-preview` | Gemini 3 Pro Preview (低 RPM) |

## Token 获取流程

```
┌─────────────────────────────────────────────────────────┐
│                 方式 1: chatParams                      │
│                                                         │
│  Antigravity 运行时:                                    │
│  GET http://localhost:9092/                            │
│                                                         │
│  解析 HTML:                                             │
│  window.chatParams = 'base64string';                   │
│                                                         │
│  Base64 解码后:                                         │
│  { "apiKey": "ya29.xxx", ... }                         │
└────────────────────────┬────────────────────────────────┘
                         │
                         │ 失败时
                         ▼
┌─────────────────────────────────────────────────────────┐
│                 方式 2: state.vscdb                     │
│                                                         │
│  Antigravity 关闭时:                                    │
│  ~/Library/Application Support/Antigravity/            │
│    └── User/globalStorage/state.vscdb                  │
│                                                         │
│  SQLite 查询:                                           │
│  SELECT value FROM ItemTable                           │
│  WHERE key LIKE '%token%'                              │
│  AND value LIKE '%ya29.%'                              │
└─────────────────────────────────────────────────────────┘
```

## 配置

```python
# token_manager/auth.py
"a2_local": {
    "id": "a2_local",
    "route_id": "A2",
    "type": "antigravity_service",
    "project_id": "your-project-id",
    "credential": {}
}
```

## 与 A1 的区别

| 特性 | A1 | A2 |
|------|----|----|
| Token 类型 | refresh_token → access_token | 直接获取 access_token |
| 需要 OAuth | ✅ 是 | ❌ 否 |
| 需要 Antigravity 运行 | ❌ 否 (只需日志) | ⚠️ 优先需要 |
| Token 有效期 | 可刷新 | 依赖 Antigravity |
| RPM 限制 | 较高 | 较低 |

## 注意事项

1. **优先使用 A1**: A2 主要作为备用，RPM 限制较低
2. **Antigravity 状态**: 如果 Antigravity 未运行，会尝试从 state.vscdb 读取
3. **Token 过期**: A2 获取的 token 无法自动刷新，过期后需要重新打开 Antigravity
