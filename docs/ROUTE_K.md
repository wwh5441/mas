# Route K: Kiro IDE 路由

> **认证类型**: `kiro_file`  
> **代码标识**: `kiro`  
> **API 端点**: `https://codewhisperer.us-east-1.amazonaws.com`

---

## 概述

K 路由从 Kiro IDE 的认证文件获取 AWS 凭据，通过 AWS Cognito 刷新 token，调用 CodeWhisperer API 访问 Claude 模型。

## 支持模型

| 模型 | 说明 |
|------|------|
| `claude-opus-4-5-kiro` | Claude Opus 4.5 (via Kiro) |
| `claude-sonnet-4-5-kiro` | Claude Sonnet 4.5 (via Kiro) |

## Token 获取流程

```
┌─────────────────────────────────────────────────────────┐
│                      Kiro IDE                           │
│                                                         │
│  用户登录后凭据保存到:                                   │
│    ~/.kiro/kiro-auth-token.json                        │
│    或 Kiro 应用数据目录                                 │
└────────────────────────┬────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────┐
│                    MAS Provider                         │
│                                                         │
│  1. 自动发现凭据文件                                     │
│  2. 读取 refresh_token 和 auth_method                   │
│  3. 调用 AWS Cognito 刷新                               │
└────────────────────────┬────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────┐
│                   AWS Cognito                           │
│                                                         │
│  根据 auth_method:                                      │
│  - social: Google/GitHub 社交登录                       │
│  - builder_id: AWS Builder ID 登录                      │
│                                                         │
│  返回: access_token, id_token, profile_arn             │
└────────────────────────┬────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────┐
│                 CodeWhisperer API                       │
│                                                         │
│  POST /generateAssistantResponse                        │
│  Headers:                                               │
│    Authorization: Bearer {access_token}                │
│    x-amz-profile-arn: {profile_arn}                    │
└─────────────────────────────────────────────────────────┘
```

## 凭据文件路径

自动发现顺序：
1. `~/.kiro/kiro-auth-token.json`
2. `~/Library/Application Support/Kiro/kiro-auth-token.json` (macOS)
3. `~/.config/Kiro/kiro-auth-token.json` (Linux)

## 凭据文件格式

```json
{
  "accessToken": "eyJxxx...",
  "refreshToken": "eyJxxx...",
  "idToken": "eyJxxx...",
  "expiresAt": 1703123456789,
  "authMethod": "social",
  "profileArn": "arn:aws:codewhisperer:us-east-1:xxx:profile/xxx"
}
```

## 配置

```python
# token_manager/auth.py
"k_primary": {
    "id": "k_primary",
    "route_id": "K",
    "type": "kiro_file",
    "project_id": "kiro-ide",
    "credential": {
        "path": "~/.kiro/kiro-auth-token.json",
        "auth_method": "social"
    }
}
```

## 认证方式

| 方式 | 说明 | Cognito Pool |
|------|------|--------------|
| `social` | Google/GitHub 社交登录 | us-east-1_xxx |
| `builder_id` | AWS Builder ID | 不同的 Pool |

## 与其他路由的区别

| 特性 | A1/A2/C | K |
|------|---------|---|
| 云服务商 | Google Cloud | AWS |
| API 格式 | Gemini | CodeWhisperer |
| 认证方式 | Google OAuth | AWS Cognito |
| 模型 | Gemini/Claude (via Google) | Claude (via AWS) |

## 注意事项

1. **需要 Kiro 登录**: 必须先在 Kiro IDE 中登录
2. **profile_arn**: API 调用需要携带 profile_arn
3. **输出限制**: Kiro 路由的 max_output 可能较低 (4096)
4. **格式转换**: 需要将 Anthropic 格式转换为 CodeWhisperer 格式
