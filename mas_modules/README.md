# MAS (Model API Server)

> **端口**: 8000  
> **文件**: `copycore/model_api_server.py`  
> **职责**: Cloud API 网关 + 多格式输出 + 配额管理

---

## 概述

MAS 是系统的 API 网关层，负责与 Google Cloud API 交互，并按需返回不同格式的响应。

---

## 子模块

### 01.01 Cloud Connector
**文件**: `connector.py`  
**职责**: 访问 Cloud API，获取原始响应

- 建立与 Cloud API 的连接
- 发送请求，等待完整响应
- 透传 429 等错误码

#### 01.01.01 Stream Handler
**职责**: 流式响应处理

- SSE 流式响应，逐行透传
- 真正的异步流式 (aiter_lines)

#### 01.01.02 thoughtSignature Cache
**文件**: `cache.py`  
**职责**: 工具调用签名缓存

- 缓存工具调用的 thoughtSignature
- 用于后续 functionResponse 关联

### 01.02 Format Converter
**文件**: `converter.py`  
**职责**: 按请求返回格式化后的消息

| 格式 | 端点 | 用途 |
|------|------|------|
| Gemini | `/gemini/*` | CCP 透传 |
| OpenAI | `/v1/*` | Cursor、其他 OpenAI 客户端 |

### 01.03 Usage Tracker
**文件**: `usage.py`  
**职责**: 用量统计

- Token 消耗统计 (输入/输出)
- 成本计算 (按模型定价)
- SQLite 存储 (`copycore/data/usage.db`)
- 统计 API (`/v1/usage`)

### 01.04 High Availability
**职责**: 高可用保障

- **Rate Limiter**: 速率限制 (0.3-0.5s 间隔)
- **高并发**: 异步 HTTP 客户端，连接池管理
- **超时控制**: 请求超时 300s，连接超时 30s

### 01.05 Access Log
**职责**: 轻量访问日志

**存储**: `copycore/logs/mas.log`

---

## 认证类型

MAS 支持三种认证来源，每种对应不同的模型：

| 类型 | 代码标识 | Token 来源 | 模型 |
|------|----------|------------|------|
| **A1** | `antigravity` | Token Pool (chatParams) | CS45, CS45T, CO45, G3PH, G3F, GPT |
| **A2** | `antigravity_legacy` | Refresh Token 刷新 | G3PP (3 RPM) |
| **C** | `cli` | ~/.gemini/oauth_creds.json | G25P, G25F |

---

## 模型列表

### A1 模型 (antigravity)

| 简写 | 模型 ID | 别名 | max_input | max_output | RPM |
|------|---------|------|-----------|------------|-----|
| **CS45** | claude-sonnet-4-5 | claude-sonnet | 200K | 65K | 10 |
| **CS45T** | claude-sonnet-4-5-thinking | claude-sonnet-thinking | 200K | 65K | 10 |
| **CO45** | claude-opus-4-5-thinking | claude-opus | 200K | 65K | 5 |
| **G3PH** | gemini-3-pro-high | gemini-pro-high | 1.8M | 65K | 15 |
| **G3F** | gemini-3-flash | - | 1M | 65K | 60 |
| **GPT** | gpt-oss-120b-medium | gpt-oss | 128K | 32K | 10 |

### A2 模型 (antigravity_legacy)

| 简写 | 模型 ID | 别名 | max_input | max_output | RPM |
|------|---------|------|-----------|------------|-----|
| **G3PP** | gemini-3-pro-preview | gemini-3-pro | 1.8M | 65K | **3** |

### C 模型 (cli)

| 简写 | 模型 ID | max_input | max_output | RPM |
|------|---------|-----------|------------|-----|
| **G25P** | gemini-2.5-pro | 1.8M | 65K | 30 |
| **G25F** | gemini-2.5-flash | 1.8M | 65K | 60 |

---

## API 端点

### OpenAI 格式

| 接口 | 方法 | 说明 |
|------|------|------|
| `/v1/chat/completions` | POST | OpenAI 兼容聊天 |
| `/v1/models` | GET | 模型列表 |
| `/v1/models/{id}/quota` | GET | 单模型配额 |
| `/v1/usage` | GET | 用量统计 |
| `/v1/usage/today` | GET | 今日用量 |

### Gemini 格式 (透传)

| 接口 | 方法 | 说明 |
|------|------|------|
| `/gemini/v1/streamGenerateContent` | POST | 流式生成 (SSE) |
| `/gemini/v1/generateContent` | POST | 非流式生成 |

### 通用

| 接口 | 方法 | 说明 |
|------|------|------|
| `/health` | GET | 健康检查 |
| `/` | GET | 服务信息 |

---

## 请求流程

```
Client Request
    ↓
01.04 High Availability (Rate Limit)
    ↓
01.01 Cloud Connector
    ↓ (Gemini 原始响应)
01.02 Format Converter
    ↓ (按请求格式转换)
01.03 Usage Tracker (记录)
    ↓
Response (Gemini / OpenAI)
```

---

## API 详细文档

### POST /v1/chat/completions

**请求体**:
```json
{
  "model": "claude-sonnet",
  "messages": [{"role": "user", "content": "Hello"}],
  "stream": true,
  "max_tokens": 8192
}
```

**请求头**:
| Header | 说明 |
|--------|------|
| X-Client-ID | 客户端标识 |
| X-Request-ID | 请求 ID |

**响应 (非流式)**:
```json
{
  "id": "chatcmpl-abc123",
  "choices": [{"message": {"role": "assistant", "content": "Hello!"}}],
  "usage": {"prompt_tokens": 10, "completion_tokens": 5}
}
```

### POST /gemini/v1/streamGenerateContent

**请求体**:
```json
{
  "model": "gemini-3-pro-high",
  "contents": [{"role": "user", "parts": [{"text": "Hello"}]}],
  "generationConfig": {"maxOutputTokens": 8192}
}
```

**响应 (SSE)**:
```
data: {"candidates":[{"content":{"parts":[{"text":"Hello!"}]}}]}
```

**错误响应 (配额耗尽)**:
```json
{
  "error": {
    "code": 429,
    "message": "quota exhausted",
    "details": [{"metadata": {"quotaResetDelay": "2h20m1s"}}]
  }
}
```

---

## 错误处理

### 配额错误解析

从错误信息中提取等待时间：

```python
import re

def parse_wait_time(error_str: str) -> str:
    """从错误信息中提取等待时间 (如 '2h20m')"""
    hours = re.search(r'(\d+)h', error_str)
    mins = re.search(r'(\d+)m', error_str)
    
    result = ""
    if hours:
        result += f"{hours.group(1)}h"
    if mins:
        result += f"{mins.group(1)}m"
    return result or "unknown"
```

### 状态码

| 状态码 | 说明 |
|--------|------|
| 200 | 成功 |
| 400 | 请求参数错误 |
| 404 | 模型不存在 |
| 429 | 配额耗尽 |
| 499 | 客户端断开 |
| 500 | 服务器错误 |

---

## 速率限制

| 认证类型 | 最小间隔 |
|----------|----------|
| antigravity (A1) | 0.5s |
| antigravity_legacy (A2) | 0.5s |
| cli (C) | 0.3s |

---

## 目录结构

```
copycore/mas_modules/
├── README.md          # 本文档
├── __init__.py
├── cache.py           # 01.01.02 thoughtSignature 缓存
├── connector.py       # 01.01 Cloud Connector
├── converter.py       # 01.02 Format Converter
└── usage.py           # 01.03 Usage Tracker
```

---

## 启动

```bash
cd copycore
python model_api_server.py
```

---

## 相关模块

| 模块 | 端口 | 说明 |
|------|------|------|
| CCP | 8082 | Claude Code Proxy，调用 `/gemini/*` |
| Admin | 8090 | 管理后台，调用 `/gemini/v1/generateContent` 检测状态 |
