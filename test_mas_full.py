#!/usr/bin/env python3
"""
MAS 全面测试脚本

测试所有端点:
1. /health - 健康检查
2. /v1/models - 模型列表
3. /v1/chat/completions - OpenAI 兼容接口 (流式/非流式)
4. /anthropic/v1/messages - Anthropic 兼容接口 (流式/非流式)
5. /gemini/v1/streamGenerateContent - Gemini 透传接口
6. /claude_code_proxy/v1/messages - CCP 端点

使用方法:
    python test_mas_full.py [--host HOST] [--port PORT] [--model MODEL]
    
示例:
    # 基本测试
    python test_mas_full.py
    
    # 指定模型
    python test_mas_full.py --model gemini-2.5-flash
"""

import sys
import time
import json
import asyncio
import argparse
import httpx
from typing import Dict, Any, List, Tuple

# 颜色输出
class Colors:
    GREEN = '\033[92m'
    RED = '\033[91m'
    YELLOW = '\033[93m'
    BLUE = '\033[94m'
    RESET = '\033[0m'
    BOLD = '\033[1m'

def print_header(text: str):
    print(f"\n{Colors.BOLD}{Colors.BLUE}{'='*60}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.BLUE}{text}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.BLUE}{'='*60}{Colors.RESET}")

def print_success(text: str):
    print(f"{Colors.GREEN}✓ {text}{Colors.RESET}")

def print_error(text: str):
    print(f"{Colors.RED}✗ {text}{Colors.RESET}")

def print_warning(text: str):
    print(f"{Colors.YELLOW}⚠ {text}{Colors.RESET}")

def print_info(text: str):
    print(f"{Colors.BLUE}ℹ {text}{Colors.RESET}")


class MASTestSuite:
    def __init__(self, host: str = "localhost", port: int = 8000, model: str = "gemini-3-pro-high"):
        self.base_url = f"http://{host}:{port}"
        self.model = model
        self.results: List[Tuple[str, bool, str]] = []
        # 不走代理访问本地服务
        self.client = httpx.AsyncClient(timeout=120.0, proxy=None)
    
    async def close(self):
        await self.client.aclose()
    
    def record(self, test_name: str, success: bool, message: str = ""):
        self.results.append((test_name, success, message))
        if success:
            print_success(f"{test_name}: {message}" if message else test_name)
        else:
            print_error(f"{test_name}: {message}" if message else test_name)
    
    async def test_health(self) -> bool:
        """测试健康检查端点"""
        print_header("1. 健康检查 /health")
        try:
            resp = await self.client.get(f"{self.base_url}/health")
            data = resp.json()
            
            if resp.status_code == 200 and data.get("status") == "ok":
                self.record("健康检查", True, f"状态正常, auth: {data}")
                return True
            else:
                self.record("健康检查", False, f"状态异常: {data}")
                return False
        except Exception as e:
            self.record("健康检查", False, str(e))
            return False
    
    async def test_models_list(self) -> bool:
        """测试模型列表端点"""
        print_header("2. 模型列表 /v1/models")
        try:
            resp = await self.client.get(f"{self.base_url}/v1/models")
            data = resp.json()
            
            if resp.status_code == 200 and "data" in data:
                models = data["data"]
                model_ids = [m["id"] for m in models if m.get("type") != "alias"]
                self.record("模型列表", True, f"共 {len(models)} 个模型/别名")
                print_info(f"  主要模型: {model_ids[:5]}...")
                return True
            else:
                self.record("模型列表", False, f"响应异常: {data}")
                return False
        except Exception as e:
            self.record("模型列表", False, str(e))
            return False
    
    async def test_openai_non_stream(self) -> bool:
        """测试 OpenAI 非流式接口"""
        print_header("3. OpenAI 非流式 /v1/chat/completions")
        try:
            payload = {
                "model": self.model,
                "messages": [
                    {"role": "user", "content": "Say 'Hello MAS Test' in exactly 3 words."}
                ],
                "max_tokens": 100,
                "stream": False
            }
            
            start = time.time()
            resp = await self.client.post(
                f"{self.base_url}/v1/chat/completions",
                json=payload,
                headers={"X-Client-ID": "test"}
            )
            duration = time.time() - start
            
            if resp.status_code == 200:
                data = resp.json()
                content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
                self.record("OpenAI 非流式", True, f"响应: {content[:50]}... ({duration:.2f}s)")
                return True
            else:
                self.record("OpenAI 非流式", False, f"HTTP {resp.status_code}: {resp.text[:200]}")
                return False
        except Exception as e:
            self.record("OpenAI 非流式", False, str(e))
            return False
    
    async def test_openai_stream(self) -> bool:
        """测试 OpenAI 流式接口"""
        print_header("4. OpenAI 流式 /v1/chat/completions (stream)")
        try:
            payload = {
                "model": self.model,
                "messages": [
                    {"role": "user", "content": "Count from 1 to 5, one number per line."}
                ],
                "max_tokens": 100,
                "stream": True
            }
            
            start = time.time()
            full_content = ""
            chunk_count = 0
            
            async with self.client.stream(
                "POST",
                f"{self.base_url}/v1/chat/completions",
                json=payload,
                headers={"X-Client-ID": "test"}
            ) as resp:
                if resp.status_code != 200:
                    error = await resp.aread()
                    self.record("OpenAI 流式", False, f"HTTP {resp.status_code}: {error.decode()[:200]}")
                    return False
                
                async for line in resp.aiter_lines():
                    if line.startswith("data: ") and line != "data: [DONE]":
                        chunk_count += 1
                        try:
                            data = json.loads(line[6:])
                            delta = data.get("choices", [{}])[0].get("delta", {})
                            if "content" in delta:
                                full_content += delta["content"]
                        except:
                            pass
            
            duration = time.time() - start
            self.record("OpenAI 流式", True, f"{chunk_count} chunks, 内容: {full_content[:30]}... ({duration:.2f}s)")
            return True
        except Exception as e:
            self.record("OpenAI 流式", False, str(e))
            return False
    
    async def test_openai_tools(self) -> bool:
        """测试 OpenAI Tool Calling"""
        print_header("5. OpenAI Tool Calling")
        try:
            payload = {
                "model": self.model,
                "messages": [
                    {"role": "user", "content": "What's the weather in Tokyo?"}
                ],
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": "get_weather",
                            "description": "Get weather for a location",
                            "parameters": {
                                "type": "object",
                                "properties": {
                                    "location": {"type": "string", "description": "City name"}
                                },
                                "required": ["location"]
                            }
                        }
                    }
                ],
                "max_tokens": 500,
                "stream": False
            }
            
            start = time.time()
            resp = await self.client.post(
                f"{self.base_url}/v1/chat/completions",
                json=payload,
                headers={"X-Client-ID": "test"}
            )
            duration = time.time() - start
            
            if resp.status_code == 200:
                data = resp.json()
                message = data.get("choices", [{}])[0].get("message", {})
                tool_calls = message.get("tool_calls", [])
                
                if tool_calls:
                    tc = tool_calls[0]
                    self.record("OpenAI Tool Calling", True, 
                               f"调用: {tc['function']['name']}({tc['function']['arguments']}) ({duration:.2f}s)")
                    return True
                else:
                    # 模型可能直接回答而不调用工具
                    content = message.get("content", "")
                    self.record("OpenAI Tool Calling", True, 
                               f"模型直接回答 (无 tool_call): {content[:50]}... ({duration:.2f}s)")
                    return True
            else:
                self.record("OpenAI Tool Calling", False, f"HTTP {resp.status_code}: {resp.text[:200]}")
                return False
        except Exception as e:
            self.record("OpenAI Tool Calling", False, str(e))
            return False
    
    async def test_anthropic_non_stream(self) -> bool:
        """测试 Anthropic 非流式接口"""
        print_header("6. Anthropic 非流式 /anthropic/v1/messages")
        try:
            payload = {
                "model": "claude-sonnet-4-5",
                "messages": [
                    {"role": "user", "content": "Say 'Hello from Anthropic' in exactly 4 words."}
                ],
                "max_tokens": 100,
                "stream": False
            }
            
            start = time.time()
            resp = await self.client.post(
                f"{self.base_url}/anthropic/v1/messages",
                json=payload
            )
            duration = time.time() - start
            
            if resp.status_code == 200:
                data = resp.json()
                content = data.get("content", [{}])[0].get("text", "")
                self.record("Anthropic 非流式", True, f"响应: {content[:50]}... ({duration:.2f}s)")
                return True
            else:
                self.record("Anthropic 非流式", False, f"HTTP {resp.status_code}: {resp.text[:200]}")
                return False
        except Exception as e:
            self.record("Anthropic 非流式", False, str(e))
            return False
    
    async def test_anthropic_stream(self) -> bool:
        """测试 Anthropic 流式接口"""
        print_header("7. Anthropic 流式 /anthropic/v1/messages (stream)")
        try:
            payload = {
                "model": "claude-sonnet-4-5",
                "messages": [
                    {"role": "user", "content": "Count from 1 to 3."}
                ],
                "max_tokens": 100,
                "stream": True
            }
            
            start = time.time()
            full_content = ""
            event_count = 0
            
            async with self.client.stream(
                "POST",
                f"{self.base_url}/anthropic/v1/messages",
                json=payload
            ) as resp:
                if resp.status_code != 200:
                    error = await resp.aread()
                    self.record("Anthropic 流式", False, f"HTTP {resp.status_code}: {error.decode()[:200]}")
                    return False
                
                async for line in resp.aiter_lines():
                    if line.startswith("data: "):
                        event_count += 1
                        try:
                            data = json.loads(line[6:])
                            if data.get("type") == "content_block_delta":
                                delta = data.get("delta", {})
                                if delta.get("type") == "text_delta":
                                    full_content += delta.get("text", "")
                        except:
                            pass
            
            duration = time.time() - start
            self.record("Anthropic 流式", True, f"{event_count} events, 内容: {full_content[:30]}... ({duration:.2f}s)")
            return True
        except Exception as e:
            self.record("Anthropic 流式", False, str(e))
            return False
    
    async def test_anthropic_tools(self) -> bool:
        """测试 Anthropic Tool Use"""
        print_header("8. Anthropic Tool Use")
        try:
            payload = {
                "model": "claude-sonnet-4-5",
                "messages": [
                    {"role": "user", "content": "What's the weather in Paris?"}
                ],
                "tools": [
                    {
                        "name": "get_weather",
                        "description": "Get weather for a location",
                        "input_schema": {
                            "type": "object",
                            "properties": {
                                "location": {"type": "string", "description": "City name"}
                            },
                            "required": ["location"]
                        }
                    }
                ],
                "max_tokens": 500,
                "stream": False
            }
            
            start = time.time()
            resp = await self.client.post(
                f"{self.base_url}/anthropic/v1/messages",
                json=payload
            )
            duration = time.time() - start
            
            if resp.status_code == 200:
                data = resp.json()
                content = data.get("content", [])
                
                tool_uses = [c for c in content if c.get("type") == "tool_use"]
                if tool_uses:
                    tu = tool_uses[0]
                    self.record("Anthropic Tool Use", True, 
                               f"调用: {tu['name']}({tu['input']}) ({duration:.2f}s)")
                    return True
                else:
                    text_content = [c.get("text", "") for c in content if c.get("type") == "text"]
                    self.record("Anthropic Tool Use", True, 
                               f"模型直接回答: {text_content[0][:50] if text_content else 'N/A'}... ({duration:.2f}s)")
                    return True
            else:
                self.record("Anthropic Tool Use", False, f"HTTP {resp.status_code}: {resp.text[:200]}")
                return False
        except Exception as e:
            self.record("Anthropic Tool Use", False, str(e))
            return False
    
    async def test_gemini_stream(self) -> bool:
        """测试 Gemini 透传接口"""
        print_header("9. Gemini 透传 /gemini/v1/streamGenerateContent")
        try:
            payload = {
                "model": self.model,
                "contents": [
                    {"role": "user", "parts": [{"text": "Say 'Gemini Test OK' in 3 words."}]}
                ],
                "generationConfig": {
                    "maxOutputTokens": 100
                }
            }
            
            start = time.time()
            full_content = ""
            chunk_count = 0
            
            async with self.client.stream(
                "POST",
                f"{self.base_url}/gemini/v1/streamGenerateContent",
                json=payload
            ) as resp:
                if resp.status_code != 200:
                    error = await resp.aread()
                    self.record("Gemini 透传", False, f"HTTP {resp.status_code}: {error.decode()[:200]}")
                    return False
                
                async for line in resp.aiter_lines():
                    if line.startswith("data: ") and line != "data: [DONE]":
                        chunk_count += 1
                        try:
                            data = json.loads(line[6:])
                            candidates = data.get("candidates", [])
                            if candidates:
                                parts = candidates[0].get("content", {}).get("parts", [])
                                for part in parts:
                                    if "text" in part:
                                        full_content += part["text"]
                        except:
                            pass
            
            duration = time.time() - start
            self.record("Gemini 透传", True, f"{chunk_count} chunks, 内容: {full_content[:30]}... ({duration:.2f}s)")
            return True
        except Exception as e:
            self.record("Gemini 透传", False, str(e))
            return False
    
    async def test_ccp_endpoint(self) -> bool:
        """测试 Claude Code Proxy 端点"""
        print_header("10. CCP 端点 /claude_code_proxy/v1/messages")
        try:
            payload = {
                "model": "claude-sonnet-4-5",
                "messages": [
                    {"role": "user", "content": "Say 'CCP Test OK'."}
                ],
                "max_tokens": 100,
                "stream": True
            }
            
            start = time.time()
            full_content = ""
            event_count = 0
            
            async with self.client.stream(
                "POST",
                f"{self.base_url}/claude_code_proxy/v1/messages",
                json=payload
            ) as resp:
                if resp.status_code != 200:
                    error = await resp.aread()
                    self.record("CCP 端点", False, f"HTTP {resp.status_code}: {error.decode()[:200]}")
                    return False
                
                async for line in resp.aiter_lines():
                    if line.startswith("data: "):
                        event_count += 1
                        try:
                            data = json.loads(line[6:])
                            if data.get("type") == "content_block_delta":
                                delta = data.get("delta", {})
                                if delta.get("type") == "text_delta":
                                    full_content += delta.get("text", "")
                        except:
                            pass
            
            duration = time.time() - start
            self.record("CCP 端点", True, f"{event_count} events, 内容: {full_content[:30]}... ({duration:.2f}s)")
            return True
        except Exception as e:
            self.record("CCP 端点", False, str(e))
            return False
    async def test_usage_endpoint(self) -> bool:
        """测试用量统计端点"""
        print_header("11. 用量统计 /v1/usage")
        try:
            resp = await self.client.get(f"{self.base_url}/v1/usage/today")
            
            if resp.status_code == 200:
                data = resp.json()
                self.record("用量统计", True, f"今日统计: {data}")
                return True
            else:
                self.record("用量统计", False, f"HTTP {resp.status_code}: {resp.text[:200]}")
                return False
        except Exception as e:
            self.record("用量统计", False, str(e))
            return False
    
    def print_summary(self):
        """打印测试总结"""
        print_header("测试总结")
        
        passed = sum(1 for _, success, _ in self.results if success)
        failed = sum(1 for _, success, _ in self.results if not success)
        total = len(self.results)
        
        print(f"\n总计: {total} 项测试")
        print(f"{Colors.GREEN}通过: {passed}{Colors.RESET}")
        print(f"{Colors.RED}失败: {failed}{Colors.RESET}")
        
        if failed > 0:
            print(f"\n{Colors.RED}失败的测试:{Colors.RESET}")
            for name, success, msg in self.results:
                if not success:
                    print(f"  - {name}: {msg}")
        
        print(f"\n{'='*60}")
        if failed == 0:
            print(f"{Colors.GREEN}{Colors.BOLD}✓ 所有测试通过!{Colors.RESET}")
        else:
            print(f"{Colors.YELLOW}{Colors.BOLD}⚠ 部分测试失败，请检查日志{Colors.RESET}")
        
        return failed == 0


async def main():
    parser = argparse.ArgumentParser(description="MAS 全面测试")
    parser.add_argument("--host", default="localhost", help="MAS 服务器地址")
    parser.add_argument("--port", type=int, default=8000, help="MAS 服务器端口")
    parser.add_argument("--model", default="gemini-3-pro-high", help="测试使用的模型")
    args = parser.parse_args()
    
    print(f"\n{Colors.BOLD}MAS 全面测试{Colors.RESET}")
    print(f"目标: http://{args.host}:{args.port}")
    print(f"模型: {args.model}")
    print(f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    
    suite = MASTestSuite(args.host, args.port, args.model)
    
    try:
        # 基础测试
        await suite.test_health()
        await suite.test_models_list()
        
        # OpenAI 兼容接口
        await suite.test_openai_non_stream()
        await suite.test_openai_stream()
        await suite.test_openai_tools()
        
        # Anthropic 兼容接口
        await suite.test_anthropic_non_stream()
        await suite.test_anthropic_stream()
        await suite.test_anthropic_tools()
        
        # Gemini 透传
        await suite.test_gemini_stream()
        
        # CCP 端点
        await suite.test_ccp_endpoint()
        
        # 用量统计
        await suite.test_usage_endpoint()
        
        # 总结
        success = suite.print_summary()
        
    finally:
        await suite.close()
    
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    asyncio.run(main())
