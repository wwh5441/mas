# WXS-90: TMR (Token Management Registry)

> **目录**: `copycore/token_manager/`
> **职责**: 统一管理认证凭据、Token 生命周期、配额状态和调用统计

---

## 概述

TMR 是 WEXUS 架构中的认证中枢，为 MAS 提供统一的 `get_token(model_id)` 接口。它负责：

1. **认证注册** - 管理多个认证来源 (A1/A2/C)
2. **Token 缓存** - SQLite 持久化，避免重复刷新
3. **冷却管理** - 失败后自动冷却，防止频繁重试
4. **统计追踪** - 记录成功/失败次数

---

## 目录结构

```
copycore/token_manager/
├── __init__.py      # 包入口，导出 get_tmr, get_registry, get_db
├── README.md        # 本文档
├── manager.py       # 核心管理器 - get_token() 统一接口
├── auth.py          # 认证注册表 - Auth 配置管理
├── provider.py      # Token 提供者 - 刷新逻辑实现
└── db.py            # 数据层 - SQLite 持久化
```

---

## 快速开始

### 基本用法

```python
from token_manager import get_tmr

tmr = get_tmr()

# 获取指定模型的 Token
token_info = tmr.get_token("gemini-2.5-flash")
if token_info:
    print(f"Token: {token_info['access_token'][:20]}...")
    print(f"Auth ID: {token_info['auth_id']}")
    print(f"Project: {token_info['project_id']}")
```

### 在 MAS 中使用

MAS 通过 `get_token_info()` 函数统一获取 Token，优先使用 TMR，失败时回退到 legacy：

```python
# model_api_server.py
def get_token_info(model_id: str) -> Dict[str, Any]:
    """统一的 Token 获取接口"""
    # 1. 尝试 TMR
    token_info = get_tmr().get_token(model_id)
    if token_info:
        return {..., "from_tmr": True}

    # 2. 回退到 legacy TokenManager
    tm = TokenManager(source=auth_source)
    token = tm.get_valid_token()
    return {..., "from_tmr": False}
```

---

## 认证路由

TMR 根据模型自动路由到对应的认证来源：

| 路由 | 代码标识 | Token 来源 | 模型 | 状态 |
|------|----------|------------|------|------|
| **A1** | `antigravity` | Refresh Token 刷新 | Claude, G3 Pro High, GPT | ✅ 工作 |
| **A2** | `antigravity_legacy` | chatParams/state.vscdb | G3 Pro Preview | ✅ 工作 |
| **C** | `cli` | ~/.gemini/oauth_creds.json | G2.5 Pro, G2.5 Flash | ✅ 工作 |
| **K** | `kiro` | kiro-auth-token.json | Claude via Kiro | ✅ 工作 |

### 路由映射

```python
# config.py 中的 MODEL_AUTH_MAP
MODEL_AUTH_MAP = {
    # A1: Antigravity 主路由
    "claude-sonnet-4-5-thinking": "antigravity",
    "claude-opus-4-5-thinking": "antigravity",
    "gemini-3-pro-high": "antigravity",

    # A2: Antigravity Legacy (低 RPM)
    "gemini-3-pro-preview": "antigravity_legacy",

    # C: Gemini CLI
    "gemini-2.5-flash": "cli",
    "gemini-2.5-pro": "cli",

    # K: Kiro IDE
    "claude-opus-4-5-kiro": "kiro",
    "claude-sonnet-4-5-kiro": "kiro",
}
```

---

## 认证路由详解

### A1: Antigravity 主路由

**Token 来源**: 从 Antigravity 日志自动提取 `refresh_token`，通过 OAuth 刷新获取 `access_token`

**日志路径**:
```
~/Library/Application Support/Antigravity/logs/*/window1/exthost/google.antigravity/Antigravity.log
```

**工作流程**:
1. 扫描日志文件，正则匹配 `Bearer 1//xxx` 或 `"refresh_token":"1//xxx"`
2. 使用 refresh_token 调用 Google OAuth 端点刷新
3. 缓存 access_token 到 SQLite，设置过期时间
4. 过期前自动刷新

**支持模型**: Claude Sonnet/Opus, Gemini 3 Pro High, GPT

### A2: Antigravity Legacy 路由

**Token 来源**: 从 Antigravity 本地服务或数据库获取

**获取方式** (优先级从高到低):
1. `localhost:9092` chatParams - 需要 Antigravity 运行
2. `state.vscdb` SQLite 数据库 - Antigravity 关闭时可用

**工作流程**:
1. 尝试访问 `http://localhost:9092/`，解析 `window.chatParams`
2. Base64 解码获取 `apiKey` (即 access_token)
3. 如果失败，读取 `~/Library/Application Support/Antigravity/User/globalStorage/state.vscdb`
4. 查询包含 `ya29.` 的 token

**支持模型**: Gemini 3 Pro Preview (低 RPM 限制)

### C: Gemini CLI 路由

**Token 来源**: Gemini CLI 登录凭据文件

**凭据路径**:
```
~/.gemini/oauth_creds.json
# 或
~/.config/gemini/oauth_creds.json
```

**工作流程**:
1. 读取 JSON 文件获取 `refresh_token`
2. 使用文件中的 `client_id`/`client_secret` 刷新
3. 如果文件中没有，使用默认的 CLI 凭据

**支持模型**: Gemini 2.5 Flash, Gemini 2.5 Pro

### K: Kiro IDE 路由

**Token 来源**: Kiro IDE 认证文件

**凭据路径** (自动发现):
```
~/.kiro/kiro-auth-token.json
# 或 Kiro 应用数据目录
```

**工作流程**:
1. 自动发现 Kiro 凭据文件
2. 支持 `social` 和 `builder_id` 两种认证方式
3. 调用 AWS Cognito 刷新 token
4. 获取 `profile_arn` 用于 API 调用

**支持模型**: Claude Sonnet/Opus (通过 Kiro/AWS CodeWhisperer)

---

## 数据存储

### SQLite 数据库

**路径**: `copycore/data/wexus.db`

#### tokens 表 - Token 缓存

| 字段 | 类型 | 说明 |
|------|------|------|
| token_id | TEXT PK | Token 唯一 ID |
| auth_id | TEXT | 关联的 Auth ID |
| access_token | TEXT | Access Token |
| expires_at | TEXT | 过期时间 (ISO) |
| created_at | TEXT | 创建时间 |
| updated_at | TEXT | 更新时间 |

#### auth_stats 表 - 统计信息

| 字段 | 类型 | 说明 |
|------|------|------|
| auth_id | TEXT PK | Auth ID |
| success_count | INT | 成功次数 |
| fail_count | INT | 失败次数 |
| consecutive_fail | INT | 连续失败次数 |
| last_success_at | TEXT | 最后成功时间 |
| last_fail_at | TEXT | 最后失败时间 |

#### cooldowns 表 - 冷却状态

| 字段 | 类型 | 说明 |
|------|------|------|
| auth_id | TEXT | Auth ID |
| model_id | TEXT | 模型 ID (`_all_` 表示全局) |
| cooldown_until | TEXT | 冷却结束时间 |
| reason | TEXT | 冷却原因 |

---

## Auth 配置

### 当前配置 (auth.py)

```python
auths = {
    # A1: Antigravity (Refresh Token)
    "a1_primary": {
        "id": "a1_primary",
        "route_id": "A1",
        "type": "refresh_token",
        "project_id": "your-project-id",
        "credential": {
            "client_id": "...",
            "client_secret": "...",
            "refresh_token": "..."  # 待配置
        }
    },

    # C: Gemini CLI
    "c_cli": {
        "id": "c_cli",
        "route_id": "C",
        "type": "cli_file",
        "credential": {
            "path": "~/.gemini/oauth_creds.json"
        }
    }
}
```

### Auth 类型

| 类型 | 说明 | 实现 |
|------|------|------|
| `refresh_token` | OAuth Refresh Token 刷新 | `provider._refresh_via_oauth()` |
| `cli_file` | 读取 CLI 凭据文件 | `provider._refresh_via_cli_file()` |
| `antigravity_service` | 从日志提取 | `provider._read_from_logs()` |

---

## API 参考

### get_tmr() -> TokenManagerRegistry

获取 TMR 单例。

### TokenManagerRegistry.get_token(model_id) -> Optional[Dict]

获取指定模型的 Token。

**参数**:
- `model_id`: 模型 ID (如 `gemini-2.5-flash`)

**返回**:
```python
{
    "access_token": "ya29.xxx...",
    "auth_id": "c_cli",
    "project_id": "your-project-id",
    "cloud_api": "https://...",
    "endpoint": "/v1internal:streamGenerateContent",
    "user_agent": "gemini-cli",
    "format": "standard"
}
```

**失败时返回 `None`**。

### TokenManagerRegistry.mark_cooldown(auth_id, model_id, seconds, reason)

标记冷却状态。

```python
tmr.mark_cooldown("a1_primary", "_all_", 60, "refresh_failed")
```

### TokenManagerRegistry.record_success(auth_id)

记录成功调用。

---

## 与 MAS 的联动

```
┌─────────────────────────────────────────────────────────────┐
│                         MAS                                 │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  get_token_info(model_id)                           │   │
│  │    ├── 1. TMR.get_token(model_id)                   │   │
│  │    │     ├── 查询 MODEL_AUTH_MAP → route_id         │   │
│  │    │     ├── 获取 Auth 配置                         │   │
│  │    │     ├── 检查冷却状态                           │   │
│  │    │     ├── 查询 Token 缓存                        │   │
│  │    │     └── 刷新 Token (如需要)                    │   │
│  │    │                                                │   │
│  │    └── 2. 回退: legacy TokenManager                 │   │
│  └─────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
          │
          ▼
┌─────────────────┐     ┌─────────────────┐
│      TMR        │     │  model_client   │
│  (token_manager)│◄────│  (MODEL_AUTH_MAP)│
└─────────────────┘     └─────────────────┘
          │
          ▼
┌─────────────────┐
│   wexus.db      │
│  (SQLite)       │
└─────────────────┘
```

---

## 冷却机制

当 Token 刷新失败时，TMR 会自动标记冷却：

1. **刷新失败**: 冷却 60 秒
2. **连续失败 3 次**: 冷却 5 分钟
3. **配额耗尽 (429)**: 按返回的 `quotaResetDelay` 冷却

冷却期间，该 Auth 不会被选中，请求会路由到其他可用 Auth 或回退到 legacy。

---

## 待实现功能

### A1 Refresh Token 自动提取

从 Antigravity 日志中提取 Refresh Token：

```
~/Library/Application Support/Antigravity/logs/*/window1/exthost/
  google.antigravity/Antigravity.log
```

### 多 Auth 负载均衡

当同一路由有多个 Auth 时，优先选择：
1. 成功率高的
2. 最近成功过的
3. 冷却时间最短的

### 配额预测

根据历史调用统计，预测配额剩余量，提前切换 Auth。

---

## 相关模块

| 模块 | 说明 |
|------|------|
| `model_api_server.py` | MAS 主入口，调用 TMR |
| `model_client.py` | MMR 模型配置，提供 MODEL_AUTH_MAP |
| `token_manager_legacy.py` | 旧版 TokenManager，作为回退 |
