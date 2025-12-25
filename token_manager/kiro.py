"""
K 链路 - Kiro Token Manager

独立管理 Kiro/CodeWhisperer 的 Token 刷新

两种认证方式：
- Social: https://prod.{{region}}.auth.desktop.kiro.dev/refreshToken
- IDC:    https://oidc.{{region}}.amazonaws.com/token

支持的模型：
- claude-opus-4-5
- claude-haiku-4-5
- claude-sonnet-4-5
- claude-sonnet-4-20250514
- claude-3-7-sonnet-20250219
"""

import httpx
import orjson
import os
import logging
from datetime import datetime, timedelta
from typing import Dict, Optional

logger = logging.getLogger("TMR.Kiro")

# ========== Kiro 常量 ==========
KIRO_CONSTANTS = {
    "REFRESH_URL": "https://prod.{region}.auth.desktop.kiro.dev/refreshToken",
    "REFRESH_IDC_URL": "https://oidc.{region}.amazonaws.com/token",
    "BASE_URL": "https://codewhisperer.{region}.amazonaws.com/generateAssistantResponse",
    "AMAZON_Q_URL": "https://codewhisperer.{region}.amazonaws.com/SendMessageStreaming",
    "USAGE_LIMITS_URL": "https://q.{region}.amazonaws.com/getUsageLimits",
    "DEFAULT_REGION": "us-east-1",
    "AUTH_METHOD_SOCIAL": "social",
}

# 模型映射
KIRO_MODEL_MAPPING = {
    "claude-opus-4-5": "claude-opus-4.5",
    "claude-opus-4-5-20251101": "claude-opus-4.5",
    "claude-haiku-4-5": "claude-haiku-4.5",
    "claude-sonnet-4-5": "CLAUDE_SONNET_4_5_20250929_V1_0",
    "claude-sonnet-4-5-20250929": "CLAUDE_SONNET_4_5_20250929_V1_0",
    "claude-sonnet-4-20250514": "CLAUDE_SONNET_4_20250514_V1_0",
    "claude-3-7-sonnet-20250219": "CLAUDE_3_7_SONNET_20250219_V1_0",
}

# 默认凭据文件路径
KIRO_AUTH_TOKEN_FILE = "kiro-auth-token.json"
KIRO_DEFAULT_CREDS_DIR = os.path.expanduser("~/.kiro")

# 项目内的 Kiro 凭据目录（用于开发/测试）
KIRO_PROJECT_CREDS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "comparison/AIClient-2-API/configs/kiro"
)


class KiroTokenProvider:
    """Kiro Token 提供者 - 独立管理 K 链路的 Token"""

    def __init__(self, config: Optional[Dict] = None):
        self.config = config or {}
        self.http = httpx.Client(timeout=30.0)

        # Token 状态
        self.access_token: Optional[str] = None
        self.refresh_token: Optional[str] = None
        self.expires_at: Optional[datetime] = None

        # 认证配置
        self.region = self.config.get("region", KIRO_CONSTANTS["DEFAULT_REGION"])
        self.auth_method = self.config.get("auth_method", KIRO_CONSTANTS["AUTH_METHOD_SOCIAL"])
        self.client_id = self.config.get("client_id")
        self.client_secret = self.config.get("client_secret")
        self.profile_arn = self.config.get("profile_arn")

        # 凭据文件路径 - 支持自动发现
        self.creds_dir = self.config.get("creds_dir")
        self.creds_file = self.config.get("creds_file")
        self._creds_path: Optional[str] = None  # 缓存已发现的凭据路径

        # 如果没有指定凭据目录，尝试自动发现
        if not self.creds_dir:
            self._auto_discover_credentials()

        # 构建 URL
        self._build_urls()

    def _auto_discover_credentials(self):
        """
        自动发现凭据文件

        搜索顺序：
        1. 项目内的 Kiro 配置目录 (comparison/AIClient-2-API/configs/kiro/)
        2. 用户目录 ~/.kiro/
        """
        search_paths = [
            KIRO_PROJECT_CREDS_DIR,
            KIRO_DEFAULT_CREDS_DIR,
        ]

        for base_dir in search_paths:
            if not os.path.exists(base_dir):
                continue

            # 直接检查目录下的凭据文件
            direct_path = os.path.join(base_dir, KIRO_AUTH_TOKEN_FILE)
            if os.path.exists(direct_path):
                self.creds_dir = base_dir
                self.creds_file = KIRO_AUTH_TOKEN_FILE
                self._creds_path = direct_path
                logger.info(f"K: 自动发现凭据文件: {direct_path}")
                return

            # 检查子目录（支持类似 1766554699062_kiro-auth-token/ 的结构）
            try:
                for subdir in os.listdir(base_dir):
                    subdir_path = os.path.join(base_dir, subdir)
                    if os.path.isdir(subdir_path):
                        # 检查子目录下的同名 json 文件
                        json_file = f"{subdir}.json"
                        json_path = os.path.join(subdir_path, json_file)
                        if os.path.exists(json_path):
                            self.creds_dir = subdir_path
                            self.creds_file = json_file
                            self._creds_path = json_path
                            logger.info(f"K: 自动发现凭据文件: {json_path}")
                            return

                        # 也检查标准文件名
                        std_path = os.path.join(subdir_path, KIRO_AUTH_TOKEN_FILE)
                        if os.path.exists(std_path):
                            self.creds_dir = subdir_path
                            self.creds_file = KIRO_AUTH_TOKEN_FILE
                            self._creds_path = std_path
                            logger.info(f"K: 自动发现凭据文件: {std_path}")
                            return
            except OSError as e:
                logger.debug(f"K: 无法读取目录 {base_dir}: {e}")
                continue

        # 没有找到，使用默认值
        self.creds_dir = KIRO_DEFAULT_CREDS_DIR
        self.creds_file = KIRO_AUTH_TOKEN_FILE
        logger.debug(f"K: 未发现凭据文件，使用默认路径: {self._get_creds_path()}")

    def __del__(self):
        try:
            self.http.close()
        except:
            pass

    def _build_urls(self):
        """根据 region 构建 API URL"""
        self.refresh_url = KIRO_CONSTANTS["REFRESH_URL"].format(region=self.region)
        self.refresh_idc_url = KIRO_CONSTANTS["REFRESH_IDC_URL"].format(region=self.region)
        self.base_url = KIRO_CONSTANTS["BASE_URL"].format(region=self.region)
        self.amazon_q_url = KIRO_CONSTANTS["AMAZON_Q_URL"].format(region=self.region)
        self.usage_limits_url = KIRO_CONSTANTS["USAGE_LIMITS_URL"].format(region=self.region)

    def _get_creds_path(self) -> str:
        """获取凭据文件完整路径"""
        # 使用缓存的路径（如果有）
        if self._creds_path:
            return self._creds_path
        return os.path.join(self.creds_dir, self.creds_file)

    def load_credentials(self) -> bool:
        """从文件加载凭据"""
        creds_path = self._get_creds_path()

        if not os.path.exists(creds_path):
            logger.debug(f"K: 凭据文件不存在: {creds_path}")
            return False

        try:
            with open(creds_path, "rb") as f:
                creds = orjson.loads(f.read())

            self.access_token = creds.get("accessToken")
            self.refresh_token = creds.get("refreshToken")
            self.client_id = creds.get("clientId") or self.client_id
            self.client_secret = creds.get("clientSecret") or self.client_secret
            self.auth_method = creds.get("authMethod") or self.auth_method
            self.profile_arn = creds.get("profileArn") or self.profile_arn
            self.region = creds.get("region") or self.region

            # 解析过期时间
            expires_at = creds.get("expiresAt")
            if expires_at:
                if isinstance(expires_at, (int, float)):
                    self.expires_at = datetime.fromtimestamp(expires_at)
                elif isinstance(expires_at, str):
                    self.expires_at = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))

            # 重建 URL（region 可能已更新）
            self._build_urls()

            logger.info(f"K: 从文件加载凭据成功: {creds_path}")
            return True

        except Exception as e:
            logger.error(f"K: 加载凭据失败: {e}")
            return False

    def save_credentials(self) -> bool:
        """保存凭据到文件"""
        creds_path = self._get_creds_path()

        try:
            # 确保目录存在
            os.makedirs(os.path.dirname(creds_path), exist_ok=True)

            # 读取现有内容（如果存在）
            existing = {}
            if os.path.exists(creds_path):
                try:
                    with open(creds_path, "rb") as f:
                        existing = orjson.loads(f.read())
                except:
                    pass

            # 合并更新
            creds = {
                **existing,
                "accessToken": self.access_token,
                "refreshToken": self.refresh_token,
                "authMethod": self.auth_method,
                "region": self.region,
            }

            if self.client_id:
                creds["clientId"] = self.client_id
            if self.client_secret:
                creds["clientSecret"] = self.client_secret
            if self.profile_arn:
                creds["profileArn"] = self.profile_arn
            if self.expires_at:
                creds["expiresAt"] = self.expires_at.isoformat()

            with open(creds_path, "wb") as f:
                f.write(orjson.dumps(creds, option=orjson.OPT_INDENT_2))

            logger.info(f"K: 凭据已保存: {creds_path}")
            return True

        except Exception as e:
            logger.error(f"K: 保存凭据失败: {e}")
            return False

    def is_token_valid(self) -> bool:
        """检查当前 token 是否有效"""
        if not self.access_token:
            return False
        if not self.expires_at:
            return True  # 没有过期时间，假设有效
        # 提前 5 分钟认为过期
        return datetime.now() < (self.expires_at - timedelta(minutes=5))

    def refresh(self, force: bool = False) -> Optional[Dict]:
        """
        刷新 Token

        Args:
            force: 是否强制刷新（即使 token 未过期）

        Returns:
            {"access_token": str, "expires_in": int} 或 None
        """
        # 如果不强制刷新且 token 有效，直接返回
        if not force and self.is_token_valid():
            logger.debug("K: Token 仍然有效，跳过刷新")
            return {
                "access_token": self.access_token,
                "expires_in": int((self.expires_at - datetime.now()).total_seconds()) if self.expires_at else 3600
            }

        # 尝试加载凭据
        if not self.refresh_token:
            self.load_credentials()

        if not self.refresh_token:
            logger.error("K: 没有可用的 refresh_token")
            return None

        try:
            # 根据认证方式选择 URL 和请求体
            if self.auth_method == KIRO_CONSTANTS["AUTH_METHOD_SOCIAL"]:
                # Social 方式 - 使用 JSON
                url = self.refresh_url
                request_body = {
                    "refreshToken": self.refresh_token
                }
            else:
                # IDC 方式 (builder-id) - 也使用 JSON，与 Kiro IDE 一致
                url = self.refresh_idc_url
                request_body = {
                    "refreshToken": self.refresh_token,
                    "clientId": self.client_id,
                    "clientSecret": self.client_secret,
                    "grantType": "refresh_token"
                }

            logger.info(f"K: 刷新 Token ({self.auth_method})...")
            resp = self.http.post(
                url,
                json=request_body,
                headers={"Content-Type": "application/json"}
            )

            if resp.status_code == 200:
                data = resp.json()

                # AWS OIDC 响应统一使用 camelCase
                self.access_token = data.get("accessToken")
                self.refresh_token = data.get("refreshToken") or self.refresh_token
                self.profile_arn = data.get("profileArn") or self.profile_arn
                expires_in = data.get("expiresIn", 3600)

                # 计算过期时间
                self.expires_at = datetime.now() + timedelta(seconds=expires_in)

                # 保存到文件
                self.save_credentials()

                logger.info(f"K: Token 刷新成功，有效期 {expires_in}s")
                return {
                    "access_token": self.access_token,
                    "expires_in": expires_in
                }
            else:
                logger.error(f"K: Token 刷新失败: {resp.status_code} - {resp.text[:200]}")
                return None

        except Exception as e:
            logger.error(f"K: Token 刷新异常: {e}")
            return None

    def get_access_token(self) -> Optional[str]:
        """获取有效的 access_token（自动刷新）"""
        result = self.refresh()
        return result.get("access_token") if result else None

    def get_auth_header(self) -> Optional[Dict[str, str]]:
        """获取认证头"""
        token = self.get_access_token()
        if token:
            return {"Authorization": f"Bearer {token}"}
        return None


# ========== 全局实例 ==========
_kiro_provider: Optional[KiroTokenProvider] = None


def get_kiro_provider(config: Optional[Dict] = None) -> KiroTokenProvider:
    """获取 Kiro Token Provider 全局实例"""
    global _kiro_provider
    if _kiro_provider is None:
        _kiro_provider = KiroTokenProvider(config)
    return _kiro_provider


def refresh_kiro_token(force: bool = False, config: Optional[Dict] = None) -> Optional[Dict]:
    """便捷函数：刷新 Kiro Token"""
    provider = get_kiro_provider(config)
    return provider.refresh(force)


# ========== 测试入口 ==========
if __name__ == "__main__":
    """
    测试 Kiro Token 刷新和 API 调用

    用法:
        python -m core.token_manager.kiro
        或
        python core/token_manager/kiro.py
    """
    import sys
    import uuid

    # 配置日志
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )

    print("=" * 50)
    print("Kiro Token Manager 测试")
    print("=" * 50)

    # 创建 Provider（会自动发现凭据）
    provider = KiroTokenProvider()

    print(f"\n凭据路径: {provider._get_creds_path()}")
    print(f"认证方式: {provider.auth_method}")
    print(f"区域: {provider.region}")

    # 尝试加载凭据
    if provider.load_credentials():
        print(f"✅ 凭据加载成功")
        print(f"   - Client ID: {provider.client_id[:20] if provider.client_id else 'N/A'}...")
        print(f"   - Auth Method: {provider.auth_method}")
        print(f"   - Has Refresh Token: {bool(provider.refresh_token)}")

        # 刷新 Token
        print(f"\n正在刷新 Token...")
        result = provider.refresh(force=True)

        if result:
            print(f"✅ Token 刷新成功!")
            print(f"   - Access Token: {result['access_token'][:50]}...")
            print(f"   - Expires In: {result['expires_in']}s")

            # 测试 API 调用
            print(f"\n正在测试 API 调用...")
            print(f"   - URL: {provider.base_url}")

            # 构建简单请求
            conversation_id = str(uuid.uuid4())
            # 使用正确的模型 ID 格式
            model_id = KIRO_MODEL_MAPPING.get("claude-sonnet-4-20250514", "CLAUDE_SONNET_4_20250514_V1_0")
            request_body = {
                "conversationState": {
                    "chatTriggerType": "MANUAL",
                    "conversationId": conversation_id,
                    "currentMessage": {
                        "userInputMessage": {
                            "content": "Say hello in one word",
                            "modelId": model_id,
                            "origin": "AI_EDITOR"
                        }
                    }
                }
            }

            # 如果是 social 方式，需要 profileArn
            if provider.auth_method == KIRO_CONSTANTS["AUTH_METHOD_SOCIAL"] and provider.profile_arn:
                request_body["profileArn"] = provider.profile_arn

            try:
                resp = provider.http.post(
                    provider.base_url,
                    json=request_body,
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {provider.access_token}",
                        "x-amzn-kiro-agent-mode": "vibe"
                    },
                    timeout=60.0
                )

                if resp.status_code == 200:
                    # 解析 SSE 响应
                    raw_text = resp.text
                    # 简单提取 assistantResponseMessage 中的 content
                    import re
                    # 匹配 assistantResponseMessage 中的 content
                    content_match = re.search(r'"assistantResponseMessage"\s*:\s*\{[^}]*"content"\s*:\s*"([^"]*)"', raw_text)
                    if content_match:
                        model_reply = content_match.group(1)
                        print(f"✅ API 调用成功!")
                        print(f"   - 模型回复: {model_reply}")
                    else:
                        # 尝试其他方式提取
                        content_match = re.search(r'"content"\s*:\s*"([^"]+)"', raw_text)
                        if content_match:
                            model_reply = content_match.group(1)
                            print(f"✅ API 调用成功!")
                            print(f"   - 模型回复: {model_reply}")
                        else:
                            print(f"✅ API 调用成功!")
                            print(f"   - 响应长度: {len(raw_text)} bytes")
                            print(f"   - 原始响应: {raw_text[:300]}...")
                else:
                    print(f"❌ API 调用失败: {resp.status_code}")
                    print(f"   - 响应: {resp.text[:200]}")

            except Exception as e:
                print(f"❌ API 调用异常: {e}")

        else:
            print(f"❌ Token 刷新失败")
            sys.exit(1)
    else:
        print(f"❌ 凭据加载失败")
        print(f"   请确保凭据文件存在: {provider._get_creds_path()}")
        sys.exit(1)

    print("\n" + "=" * 50)
    print("测试完成")
    print("=" * 50)
