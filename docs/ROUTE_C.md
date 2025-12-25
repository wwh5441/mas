# Route C: Gemini CLI 路由

> **认证类型**: `cli_file`  
> **代码标识**: `cli`  
> **API 端点**: `https://cloudcode-pa.googleapis.com`

---

## 概述

C 路由从 Gemini CLI 的本地凭据文件读取 `refresh_token`，通过 OAuth 刷新获取 `access_token`。

## 支持模型

| 模型 | 说明 |
|------|------|
| `gemini-2.5-flash` | Gemini 2.5 Flash |
| `gemini-2.5-pro` | Gemini 2.5 Pro |

## Token 获取流程

```
┌─────────────────────────────────────────────────────────┐
│                    Gemini CLI                           │
│                                                         │
│  用户执行: gemini auth login                            │
│  凭据保存到:                                             │
│    ~/.gemini/oauth_creds.json                          │
│    或 ~/.config/gemini/oauth_creds.json                │
└────────────────────────┬────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────┐
│                    MAS Provider                         │
│                                                         │
│  1. 读取 oauth_creds.json                               │
│  2. 提取 refresh_token, client_id, client_secret       │
│  3. 调用 Google OAuth 刷新                              │
└────────────────────────┬────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────┐
│                   Google OAuth                          │
│                                                         │
│  POST https://oauth2.googleapis.com/token               │
│  使用文件中的 client_id/client_secret                   │
│                                                         │
│  返回: { "access_token": "ya29.xxx", "expires_in": 3600 }│
└─────────────────────────────────────────────────────────┘
```

## 凭据文件格式

```json
{
  "client_id": "xxx.apps.googleusercontent.com",
  "client_secret": "xxx",
  "refresh_token": "1//xxx",
  "token_uri": "https://oauth2.googleapis.com/token"
}
```

## 配置

```python
# token_manager/auth.py
"c_cli": {
    "id": "c_cli",
    "route_id": "C",
    "type": "cli_file",
    "project_id": "your-project-id",
    "credential": {
        "path": "~/.gemini/oauth_creds.json"
    }
}
```

## 使用前提

1. 安装 Gemini CLI: `npm install -g @anthropic-ai/gemini-cli` 或官方安装方式
2. 登录: `gemini auth login`
3. 确认凭据文件存在: `cat ~/.gemini/oauth_creds.json`

## 注意事项

1. **凭据路径**: 优先检查 `~/.gemini/`，其次 `~/.config/gemini/`
2. **自带凭据**: 文件中包含 client_id/client_secret，无需额外配置
3. **配额独立**: C 路由的配额与 A1/A2 独立
