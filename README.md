# MAS - Model API Server

<p align="center">
  <b>统一模型 API 代理服务</b><br>
  为 Claude Code 等 AI 编程工具提供稳定的本地 API
</p>

---

## ⚠️ 重要说明

**本项目是从稳定运行的生产服务中抽离的核心代码思路版本**，旨在分享架构设计和实现思路。

- 🔧 **需要调试**: 代码可能需要根据你的环境进行调整
- 🤖 **建议使用 AI Coding 工具**: 推荐使用 Cursor、Claude Code、Kiro 等工具 clone 本项目，让 AI 帮你理解、调试和部署
- 🏠 **仅限本地使用**: 本项目设计用于本地开发环境，不建议暴露到公网

---

## 🎯 核心特性

### a. 多客户端认证持久化

从四个主流 AI 客户端自动提取并持久化认证信息：

| 路由 | 客户端 | Token 来源 | 支持模型 |
|------|--------|------------|----------|
| **A1** | Antigravity | 日志提取 refresh_token → OAuth 刷新 | Claude, Gemini 3 Pro High |
| **A2** | Antigravity | chatParams / state.vscdb | Gemini 3 Pro Preview |
| **C** | Gemini CLI | `~/.gemini/oauth_creds.json` | Gemini 2.5 Flash/Pro |
| **K** | Kiro IDE | `kiro-auth-token.json` | Claude via AWS |

核心能力：
- 自动刷新过期 Token
- SQLite 持久化缓存
- 冷却管理，避免频繁刷新
- 多 Token 负载均衡

> 详细说明见 `token_manager/README.md`

### b. 多格式兼容

一套后端，三种 API 格式互转：

```
┌─────────────┐     ┌─────────────┐     ┌─────────────┐
│   OpenAI    │     │  Anthropic  │     │   Gemini    │
│   格式      │     │    格式     │     │    格式     │
└──────┬──────┘     └──────┬──────┘     └──────┬──────┘
       │                   │                   │
       └───────────────────┼───────────────────┘
                           ▼
                    ┌─────────────┐
                    │     MAS     │
                    │  格式转换   │
                    └──────┬──────┘
                           ▼
                    ┌─────────────┐
                    │  Cloud API  │
                    └─────────────┘
```

- `/v1/chat/completions` - OpenAI 兼容 (Cursor, Continue 等)
- `/anthropic/v1/messages` - Anthropic 兼容 (Claude Code)
- `/gemini/v1/*` - Gemini 原生格式

### c. 本地稳定 API

解决直连云端 API 的痛点：

- **429 智能处理**: 自动重试、Token 切换、模型降级
- **连接稳定**: 本地服务不受网络波动影响
- **统一入口**: `localhost:8000` 访问所有模型
- **用量统计**: 按模型/日期统计 Token 消耗

### d. Claude Code 深度支持

专为 Claude Code CLI 优化：

```bash
# 一行配置，即可使用
export ANTHROPIC_BASE_URL=http://localhost:8000/anthropic
claude
```

- 完整的 Anthropic 消息格式支持
- Tool Calling / Tool Result 正确转换
- 流式响应 (SSE) 完美兼容
- thoughtSignature 缓存 (Gemini 3 特殊要求)

---

## 🔧 特殊处理

### 1. Gemini 3 的 thoughtSignature

Gemini 3 系列模型要求 `functionResponse` 必须携带对应 `functionCall` 的 `thoughtSignature`。MAS 自动缓存并注入：

```python
# 模型返回 functionCall 时，缓存 thoughtSignature
save_thought_signature(tool_id, signature)

# 用户返回 tool_result 时，自动注入
cached_sig = get_thought_signature(tool_id)
```

### 2. functionCall/functionResponse 顺序

Gemini 要求 `functionResponse` 必须紧跟在 `functionCall` 之后，但 OpenAI/Anthropic 格式允许中间有其他消息。MAS 在转换时自动重排序。

### 3. 429 分类处理

| 错误类型 | 处理方式 |
|----------|----------|
| `RATE_LIMIT_EXCEEDED` | 等待 retryDelay 后重试 (最多 3 次) |
| `RESOURCE_EXHAUSTED` | 标记 Token 冷却，切换到其他 Token |
| 所有 Token 耗尽 | 触发模型降级链 |

降级链: `claude-opus → claude-sonnet → gemini-3-pro-high → gemini-3-flash`

### 4. Schema 清理

Gemini API 不支持某些 JSON Schema 字段，MAS 自动清理：

```python
skip_keys = {"$schema", "additionalProperties", "default", "$ref", ...}
```

---

## 🗜️ 上下文压缩 (重点特性)

### 问题背景

Claude Code 使用 conversation cache 来处理长上下文，但存在严重问题：

1. **Cache 吃 Token**: 每次请求都要发送完整历史，Token 消耗巨大
2. **费用高昂**: 长对话的 cache 费用可能超过实际生成费用
3. **200K 限制**: Claude 最大上下文 200K，超出就报错

### MAS 的解决方案

**真正的长上下文工程**，通过智能压缩替代 cache，打破 Claude Code cache 吃 token 吃费用的壁垒：

```
┌─────────────────────────────────────────────────────────┐
│                    Claude Code                          │
│                 (发送完整历史)                           │
└────────────────────────┬────────────────────────────────┘
                         ▼
┌─────────────────────────────────────────────────────────┐
│                       MAS                               │
│  ┌─────────────────────────────────────────────────┐   │
│  │              Context Compressor                  │   │
│  │                                                  │   │
│  │  1. 检测上下文长度 (> 150K tokens?)              │   │
│  │  2. 超过阈值时触发压缩                           │   │
│  │  3. 保留最近 N 轮完整对话                        │   │
│  │  4. 历史对话压缩为摘要                           │   │
│  │  5. 压缩后的上下文 < 100K tokens                 │   │
│  └─────────────────────────────────────────────────┘   │
└────────────────────────┬────────────────────────────────┘
                         ▼
┌─────────────────────────────────────────────────────────┐
│                    Cloud API                            │
│              (只收到压缩后的上下文)                       │
└─────────────────────────────────────────────────────────┘
```

### 压缩策略

```python
# claude_code_proxy/compressor.py

def should_compress(messages, max_tokens=180000):
    """检测是否需要压缩"""
    return estimate_tokens(messages) > max_tokens

async def compress_messages(messages, call_model_func, system_prompt):
    """
    压缩策略:
    1. 保留最近 10 条完整消息 (保持上下文连贯)
    2. 更早的对话压缩为摘要
    3. 摘要包含: 用户目标、已完成操作、当前状态、重要代码
    """
```

### 效果对比

| 场景 | Claude Code 原生 | MAS 压缩 |
|------|------------------|----------|
| 100 轮对话 | ~500K tokens (报错) | ~80K tokens ✓ |
| Token 费用 | 每次发送完整历史 | 只发送压缩后的 |
| 响应速度 | 慢 (处理大量 token) | 快 |
| 上下文丢失 | 超限后丢失全部 | 保留关键信息 |

### 使用方式

通过 `/claude_code_proxy/v1/messages` 端点自动启用压缩：

```bash
export ANTHROPIC_BASE_URL=http://localhost:8000/claude_code_proxy
claude
```

---

## 🚀 快速开始

### 1. Clone 项目

```bash
git clone https://github.com/your-repo/mas.git
cd mas
```

### 2. 用 AI 工具打开

推荐使用 Cursor、Claude Code 或 Kiro 打开项目，让 AI 帮你：
- 理解代码结构
- 配置认证信息
- 调试运行问题

### 3. 安装依赖

```bash
pip install -r requirements.txt
```

### 4. 配置认证

编辑 `token_manager/config.py` 和 `token_manager/auth.py`，填入你的 API 端点和认证信息。

### 5. 启动服务

```bash
python model_api_server.py
```

### 6. 配置 Claude Code

```bash
export ANTHROPIC_BASE_URL=http://localhost:8000/anthropic
claude
```

---

## 🔄 格式转换参考

> ⚠️ **强烈推荐**: 格式转换是复杂且持续演进的领域，建议参考成熟开源项目：
> - **[LiteLLM](https://github.com/BerriAI/litellm)** - 最全面的多模型代理，支持 100+ 模型
> - **[One API](https://github.com/songquanpeng/one-api)** - 国内流行的接口管理平台

本项目的转换逻辑主要参考了 LiteLLM，但针对特定场景做了简化。

---

## 📁 项目结构

```
mas/
├── model_api_server.py      # 主服务入口
├── mas_modules/             # 核心模块
│   ├── openai_endpoint.py   # OpenAI → Gemini 转换
│   ├── anthropic_endpoint.py # Anthropic → Gemini 转换
│   ├── gemini_endpoint.py   # Gemini 透传
│   ├── connector.py         # Cloud API 连接 + 429 处理
│   ├── cache.py             # thoughtSignature 缓存
│   └── usage.py             # 用量统计
├── claude_code_proxy/       # Claude Code 代理
│   ├── endpoint.py          # CCP 端点
│   └── compressor.py        # 上下文压缩 ⭐
├── token_manager/           # Token 管理
│   ├── manager.py           # 统一 Token 接口
│   ├── provider.py          # 多源 Token 提供
│   ├── auth.py              # 认证配置
│   └── db.py                # SQLite 持久化
└── static/guide.md          # API 文档
```

---

## ⚠️ 免责声明

- 本项目**仅供学习和本地开发使用**
- **不建议**将服务暴露到公网
- 请遵守相关 API 的使用条款
- 作者不对使用本项目造成的任何问题负责

---

## 📄 License

MIT License - 自由使用、修改、分发。
