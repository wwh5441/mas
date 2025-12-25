"""
TMR Auth Registry - 认证配置管理

三条链路：
- A1 (antigravity): Claude/Gemini 3 系列，从日志提取 refresh_token
- A2 (antigravity_legacy): Gemini 3 Pro Preview，从 chatParams/state.vscdb 获取
- C (cli): Gemini 2.5 系列，从 ~/.gemini/oauth_creds.json 读取
"""

import os
from typing import Dict, List, Optional


class AuthRegistry:
    def __init__(self):
        self.auths = {}
        self._init_a1_auths()
        self._init_a2_auths()
        self._init_c_auths()
        self._init_k_auths()

    def _init_a1_auths(self):
        """
        A1: Antigravity 链路
        - 模型: Claude 系列, Gemini 3 Pro High, GPT
        - Token 来源: 从 Antigravity 日志提取 refresh_token，OAuth 刷新
        """
        self.auths["a1_primary"] = {
            "id": "a1_primary",
            "route_id": "A1",
            "type": "refresh_token",
            "project_id": "your-project-id",
            "status": "active",
            "description": "Primary account (refresh_token from logs)",
            "credential": {
                "client_id": "YOUR_CLIENT_ID.apps.googleusercontent.com",
                "client_secret": "YOUR_CLIENT_SECRET",
                # refresh_token 会从日志自动提取，这里不硬编码
            }
        }

    def _init_a2_auths(self):
        """
        A2: Antigravity Legacy 链路
        - 模型: Gemini 3 Pro Preview (低 RPM)
        - Token 来源: localhost:9092 chatParams 或 state.vscdb
        """
        self.auths["a2_local"] = {
            "id": "a2_local",
            "route_id": "A2",
            "type": "antigravity_service",
            "project_id": "your-project-id",
            "status": "active",
            "description": "Local service (chatParams/state.vscdb)",
            "credential": {}
        }

        # A2: 也可以使用 refresh_token (备用)
        self.auths["a2_refresh"] = {
            "id": "a2_refresh",
            "route_id": "A2",
            "type": "refresh_token",
            "project_id": "your-project-id",
            "status": "active",
            "description": "Preview (Refresh Token)",
            "credential": {
                "client_id": "YOUR_CLIENT_ID.apps.googleusercontent.com",
                "client_secret": "YOUR_CLIENT_SECRET",
            }
        }

    def _init_c_auths(self):
        """
        C: Gemini CLI 链路
        - 模型: Gemini 2.5 Flash/Pro
        - Token 来源: ~/.gemini/oauth_creds.json
        """
        cli_path = os.path.expanduser("~/.gemini/oauth_creds.json")

        self.auths["c_cli"] = {
            "id": "c_cli",
            "route_id": "C",
            "type": "cli_file",
            "project_id": "your-project-id",
            "status": "active",
            "description": "Gemini CLI OAuth",
            "credential": {
                "path": cli_path
            }
        }

    def _init_k_auths(self):
        """
        K: Kiro 链路
        - 模型: Claude Sonnet/Opus
        - Token 来源: kiro-auth-token.json (Auto discovered)
        """
        # 使用 kiro.py 的逻辑自动发现凭据
        try:
            from .kiro import KiroTokenProvider
            provider = KiroTokenProvider()

            # 如果能加载凭据，则添加 K Auth
            if provider.load_credentials():
                self.auths["k_primary"] = {
                    "id": "k_primary",
                    "route_id": "K",
                    "type": "kiro_file",
                    "project_id": "kiro-ide",
                    "status": "active",
                    "description": f"Kiro ({provider.auth_method})",
                    "credential": {
                        "path": provider._get_creds_path(),
                        "auth_method": provider.auth_method
                    }
                }
        except Exception as e:
            pass

    def get_auth(self, auth_id: str) -> Optional[Dict]:
        """获取指定 Auth 的配置"""
        return self.auths.get(auth_id)

    def get_auths_by_route(self, route_id: str) -> List[Dict]:
        """获取指定 Route 下的所有 Auth"""
        return [
            auth for auth in self.auths.values()
            if auth["route_id"] == route_id and auth["status"] == "active"
        ]

    def list_all(self) -> List[Dict]:
        """列出所有 Auth"""
        return list(self.auths.values())

    def get_route_summary(self) -> Dict:
        """获取各路由的摘要"""
        summary = {"A1": [], "A2": [], "C": []}
        for auth in self.auths.values():
            route = auth["route_id"]
            if route in summary:
                summary[route].append({
                    "id": auth["id"],
                    "type": auth["type"],
                    "status": auth["status"],
                    "description": auth.get("description", "")
                })
        return summary


# 全局实例
_registry = None

def get_registry() -> AuthRegistry:
    global _registry
    if _registry is None:
        _registry = AuthRegistry()
    return _registry
