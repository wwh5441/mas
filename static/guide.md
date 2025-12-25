# MAS API 接入指南

Model API Server - 统一模型代理服务

## 1. OpenAI 兼容接口

端点: POST /v1/chat/completions
用途: 兼容 OpenAI API 的客户端 (Cursor, Continue 等)

```bash
curl http://{{HOST}}/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "claude-sonnet",
    "messages": [{"role": "user", "content": "Hello"}],
    "stream": true
  }'
```

### 传图片 (Base64)
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-high",
  "messages": [{
    "role": "user",
    "content": [
      {"type": "text", "text": "这张图片是什么？"},
      {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/4AAQ..."}}
    ]
  }]
}'
```

### 传图片 (URL)
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-high",
  "messages": [{
    "role": "user",
    "content": [
      {"type": "text", "text": "描述这张图片"},
      {"type": "image_url", "image_url": {"url": "https://example.com/image.jpg"}}
    ]
  }]
}'
```

### 传音频 (Base64)
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-high",
  "messages": [{
    "role": "user",
    "content": [
      {"type": "text", "text": "这段音频说了什么？"},
      {"type": "input_audio", "input_audio": {"data": "UklGRi...", "format": "wav"}}
    ]
  }]
}'
```

### 传音频 (URL)
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-high",
  "messages": [{
    "role": "user",
    "content": [
      {"type": "text", "text": "这段音频说了什么？"},
      {"type": "audio_url", "audio_url": {"url": "data:audio/wav;base64,UklGRi..."}}
    ]
  }]
}'
```

### 传视频 (URL)
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-high",
  "messages": [{
    "role": "user",
    "content": [
      {"type": "text", "text": "这个视频讲了什么？"},
      {"type": "video_url", "video_url": {"url": "data:video/mp4;base64,AAAAIG..."}}
    ]
  }]
}'
```

### 传 PDF 文件
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-high",
  "messages": [{
    "role": "user",
    "content": [
      {"type": "text", "text": "总结这个文档"},
      {"type": "file", "file": {"data": "JVBERi0...", "mime_type": "application/pdf"}}
    ]
  }]
}'
```

## 2. Anthropic 兼容接口

端点: POST /anthropic/v1/messages
用途: Claude Code CLI

```bash
# 设置环境变量后启动 Claude Code
export ANTHROPIC_BASE_URL=http://{{HOST}}/anthropic
claude
```

### 直接调用
```bash
curl http://{{HOST}}/anthropic/v1/messages -H "Content-Type: application/json" -d '{
  "model": "claude-sonnet-4-20250514",
  "max_tokens": 4096,
  "messages": [{"role": "user", "content": "你好"}],
  "stream": true
}'
```

## 3. Gemini 透传接口

端点: POST /gemini/v1/streamGenerateContent (流式)
端点: POST /gemini/v1/generateContent (非流式)
用途: 直接透传 Gemini API 请求，支持音频/视频/PDF 等全部多模态

```bash
# 流式
curl http://{{HOST}}/gemini/v1/streamGenerateContent \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gemini-3-pro-high",
    "contents": [{"role": "user", "parts": [{"text": "你好"}]}]
  }'

# 非流式
curl http://{{HOST}}/gemini/v1/generateContent \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gemini-2.5-flash",
    "contents": [{"role": "user", "parts": [{"text": "你好"}]}]
  }'
```

### 传图片
```bash
curl http://{{HOST}}/gemini/v1/streamGenerateContent -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-high",
  "contents": [{
    "role": "user",
    "parts": [
      {"text": "这张图片是什么？"},
      {"inlineData": {"mimeType": "image/jpeg", "data": "/9j/4AAQ..."}}
    ]
  }]
}'
```

### 传音频
```bash
curl http://{{HOST}}/gemini/v1/streamGenerateContent -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-high",
  "contents": [{
    "role": "user",
    "parts": [
      {"text": "这段音频说了什么？"},
      {"inlineData": {"mimeType": "audio/wav", "data": "UklGRi..."}}
    ]
  }]
}'
```

### 传视频
```bash
curl http://{{HOST}}/gemini/v1/streamGenerateContent -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-high",
  "contents": [{
    "role": "user",
    "parts": [
      {"text": "这个视频讲了什么？"},
      {"inlineData": {"mimeType": "video/mp4", "data": "AAAAIG..."}}
    ]
  }]
}'
```

### 传 PDF
```bash
curl http://{{HOST}}/gemini/v1/streamGenerateContent -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-high",
  "contents": [{
    "role": "user",
    "parts": [
      {"text": "总结这个文档"},
      {"inlineData": {"mimeType": "application/pdf", "data": "JVBERi0..."}}
    ]
  }]
}'
```

## 4. 图片生成接口

端点: POST /g3image/generate
用途: Gemini 3 图片生成

```bash
curl http://{{HOST}}/g3image/generate -H "Content-Type: application/json" -d '{
  "prompt": "一只可爱的猫咪",
  "aspect_ratio": "1:1"
}'
```

## 辅助端点

- GET /health - 健康检查
- GET /v1/models - 列出可用模型
- GET /v1/usage - 查看用量统计

## 可用模型

### Claude Sonnet (claude-sonnet-4-5-thinking)
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "claude-sonnet",
  "messages": [{"role": "user", "content": "你好"}],
  "stream": true
}'
```

### Claude Opus (claude-opus-4-5-thinking)
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "claude-opus",
  "messages": [{"role": "user", "content": "你好"}],
  "stream": true
}'
```

### Gemini 3 Pro High
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-high",
  "messages": [{"role": "user", "content": "你好"}],
  "stream": true
}'
```

### Gemini 3 Pro Preview
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gemini-3-pro-preview",
  "messages": [{"role": "user", "content": "你好"}],
  "stream": true
}'
```

### Gemini 2.5 Pro
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gemini-2.5-pro",
  "messages": [{"role": "user", "content": "你好"}],
  "stream": true
}'
```

### Gemini 2.5 Flash
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gemini-2.5-flash",
  "messages": [{"role": "user", "content": "你好"}],
  "stream": true
}'
```

### Gemini 3 Flash
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gemini-3-flash",
  "messages": [{"role": "user", "content": "你好"}],
  "stream": true
}'
```

### GPT OSS 120B Medium
```bash
curl http://{{HOST}}/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "gpt-oss-120b-medium",
  "messages": [{"role": "user", "content": "你好"}],
  "stream": true
}'
```

### Gemini 3 图片生成
```bash
curl http://{{HOST}}/g3image/generate -H "Content-Type: application/json" -d '{
  "prompt": "一只可爱的猫咪",
  "aspect_ratio": "1:1"
}'
```

### Gemini 3 图片生成 Preview
```bash
curl http://{{HOST}}/g3image/generate -H "Content-Type: application/json" -d '{
  "prompt": "一只可爱的猫咪",
  "model": "gemini-3-pro-image-preview",
  "aspect_ratio": "1:1"
}'
```
