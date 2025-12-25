"""
TMR Token Provider - 负责各种认证类型的 Token 获取/刷新

认证类型:
- A1 (refresh_token): 从 Antigravity 日志提取 refresh_token，OAuth 刷新
- A2 (antigravity_service): 从 localhost:9092 chatParams 或 state.vscdb 获取
- C (cli_file): 从 ~/.gemini/oauth_creds.json 读取
"""

import httpx
import orjson
import os
import glob
import re
import sqlite3
import logging
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple

logger = logging.getLogger("TMR")

# ========== OAuth 凭据 ==========
# Antigravity Client (A1) - 需要替换为你自己的凭据
ANTIGRAVITY_CLIENT_ID = "YOUR_ANTIGRAVITY_CLIENT_ID.apps.googleusercontent.com"
ANTIGRAVITY_CLIENT_SECRET = "YOUR_ANTIGRAVITY_CLIENT_SECRET"

# Gemini CLI Client (C) - 需要替换为你自己的凭据
CLI_CLIENT_ID = "YOUR_CLI_CLIENT_ID.apps.googleusercontent.com"
CLI_CLIENT_SECRET = "YOUR_CLI_CLIENT_SECRET"

TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"

# ========== 路径配置 ==========
ANTIGRAVITY_LOG_PATTERN = os.path.expanduser(
    "~/Library/Application Support/Antigravity/logs/*/window1/exthost/google.antigravity/Antigravity.log"
)
ANTIGRAVITY_STATE_DB = os.path.expanduser(
    "~/Library/Application Support/Antigravity/User/globalStorage/state.vscdb"
)
CLI_CONFIG_PATHS = [
    os.path.expanduser("~/.gemini/oauth_creds.json"),
    os.path.expanduser("~/.config/gemini/oauth_creds.json"),
]
CHATPARAMS_PORT = 9092


class TokenProvider:
    """Token 提供者 - 负责各种认证类型的 Token 获取/刷新"""

    def __init__(self):
        self.http = httpx.Client(timeout=30.0)
        # A1 refresh_token 缓存 (从日志提取后缓存)
        self._a1_refresh_token: Optional[str] = None

    def __del__(self):
        try:
            self.http.close()
        except:
            pass

    def refresh_token(self, auth_config: Dict) -> Optional[Dict]:
        """
        根据 Auth 配置刷新/获取 Token

        返回: {"access_token": str, "expires_in": int}
        """
        auth_type = auth_config.get("type")
        auth_id = auth_config.get("id", "unknown")

        if auth_type == "refresh_token":
            return self._refresh_a1(auth_config)
        elif auth_type == "cli_file":
            return self._refresh_c(auth_config)
        elif auth_type == "antigravity_service":
            return self._refresh_a2(auth_config)
        elif auth_type == "kiro_file":
            return self._refresh_k(auth_config)

        logger.warning(f"Unknown auth type: {auth_type}")
        return None

    # ========== A1: Antigravity Refresh Token ==========

    def _refresh_a1(self, auth_config: Dict) -> Optional[Dict]:
        """
        A1: 使用 refresh_token 刷新 access_token

        如果配置中的 refresh_token 无效，尝试从日志自动提取
        """
        creds = auth_config.get("credential", {})
        refresh_token = creds.get("refresh_token")

        # 检查是否是有效的 refresh_token
        if not refresh_token or not self._is_valid_refresh_token(refresh_token):
            # 尝试从日志提取
            logger.info("A1 refresh_token 无效，尝试从日志提取...")
            refresh_token = self._discover_refresh_token_from_logs()
            if refresh_token:
                self._a1_refresh_token = refresh_token
            else:
                logger.error("无法从日志提取 refresh_token")
                return None

        # 使用缓存的 refresh_token
        if not refresh_token and self._a1_refresh_token:
            refresh_token = self._a1_refresh_token

        if not refresh_token:
            return None

        # OAuth 刷新
        try:
            resp = self.http.post(
                TOKEN_ENDPOINT,
                data={
                    "client_id": ANTIGRAVITY_CLIENT_ID,
                    "client_secret": ANTIGRAVITY_CLIENT_SECRET,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token"
                }
            )

            if resp.status_code == 200:
                data = resp.json()
                logger.info(f"A1 Token 刷新成功，有效期 {data.get('expires_in', 3600)}s")
                # 缓存有效的 refresh_token
                self._a1_refresh_token = refresh_token
                return {
                    "access_token": data["access_token"],
                    "expires_in": data.get("expires_in", 3600)
                }
            else:
                logger.error(f"A1 OAuth 刷新失败: {resp.status_code} - {resp.text[:200]}")
        except Exception as e:
            logger.error(f"A1 OAuth 刷新异常: {e}")

        return None

    def _is_valid_refresh_token(self, token: str) -> bool:
        """检查 refresh_token 是否有效（格式正确且不是占位符）"""
        if not token:
            return False
        if not token.startswith("1//"):
            return False
        if len(token) < 50:  # 有效的 refresh_token 通常较长
            return False
        if "..." in token:  # 占位符
            return False
        return True

    def _discover_refresh_token_from_logs(self) -> Optional[str]:
        """从 Antigravity 日志提取 refresh_token"""
        log_files = glob.glob(ANTIGRAVITY_LOG_PATTERN)

        if not log_files:
            logger.warning("未找到 Antigravity 日志文件")
            return None

        # 按修改时间排序，从最新开始
        log_files_sorted = sorted(log_files, key=os.path.getmtime, reverse=True)

        for log_file in log_files_sorted[:5]:  # 最多检查 5 个文件
            try:
                file_size = os.path.getsize(log_file)
                # 读取最后 2MB
                read_size = min(file_size, 2 * 1024 * 1024)

                with open(log_file, 'rb') as f:
                    if file_size > read_size:
                        f.seek(file_size - read_size)
                    content = f.read().decode('utf-8', errors='ignore')

                # 查找 Refresh Token (格式: Bearer 1//xxx 或 "refresh_token":"1//xxx")
                patterns = [
                    r'Bearer (1//[A-Za-z0-9_-]+)',
                    r'"refresh_token"\s*:\s*"(1//[A-Za-z0-9_-]+)"',
                ]

                all_matches = []
                for pattern in patterns:
                    matches = re.findall(pattern, content)
                    all_matches.extend(matches)

                if all_matches:
                    # 取最长的（最完整的）
                    token = max(all_matches, key=len)
                    if len(token) > 50:
                        logger.info(f"从日志提取到 refresh_token: {token[:20]}...")
                        return token

            except Exception as e:
                logger.debug(f"读取日志文件失败 {log_file}: {e}")
                continue

        return None

    # ========== A2: Antigravity chatParams / state.vscdb ==========

    def _refresh_a2(self, auth_config: Dict) -> Optional[Dict]:
        """
        A2: 从 Antigravity chatParams 或 state.vscdb 获取 access_token

        优先级:
        1. localhost:9092 chatParams (需要 Antigravity 运行)
        2. state.vscdb SQLite 数据库
        """
        # 1. 尝试 chatParams
        token = self._get_token_from_chatparams()
        if token:
            return token

        # 2. 尝试 state.vscdb
        token = self._get_token_from_statedb()
        if token:
            return token

        logger.warning("A2: chatParams 和 state.vscdb 均无法获取 token")
        return None

    def _get_token_from_chatparams(self) -> Optional[Dict]:
        """从 localhost:9092 chatParams 获取 access_token"""
        import base64
        
        try:
            resp = self.http.get(
                f"http://localhost:{CHATPARAMS_PORT}/",
                timeout=5.0
            )

            if resp.status_code != 200:
                return None

            html = resp.text

            # chatParams 是 base64 编码的字符串: window.chatParams = 'base64string';
            match = re.search(r"window\.chatParams\s*=\s*'([^']+)'", html)
            if not match:
                logger.debug("A2: 未找到 window.chatParams")
                return None

            # Base64 解码
            try:
                params_json = base64.b64decode(match.group(1)).decode('utf-8')
                params = orjson.loads(params_json)
            except Exception as e:
                logger.debug(f"A2: chatParams 解码失败: {e}")
                return None

            # 提取 apiKey (就是 access_token)
            access_token = params.get("apiKey")
            if access_token and access_token.startswith("ya29."):
                logger.info("A2: 从 chatParams 获取到 token")
                return {
                    "access_token": access_token,
                    "expires_in": 3600  # 假设 1 小时
                }

        except httpx.ConnectError:
            logger.debug("A2: Antigravity 未运行 (localhost:9092 不可达)")
        except Exception as e:
            logger.debug(f"A2: chatParams 获取失败: {e}")

        return None

    def _get_token_from_statedb(self) -> Optional[Dict]:
        """从 Antigravity state.vscdb 获取 access_token"""
        if not os.path.exists(ANTIGRAVITY_STATE_DB):
            logger.debug("A2: state.vscdb 不存在")
            return None

        try:
            conn = sqlite3.connect(f"file:{ANTIGRAVITY_STATE_DB}?mode=ro", uri=True)
            cursor = conn.cursor()

            # 查找 token 相关的 key
            cursor.execute("""
                SELECT key, value FROM ItemTable
                WHERE key LIKE '%token%' OR key LIKE '%auth%' OR key LIKE '%credential%'
            """)

            for key, value in cursor.fetchall():
                if value and isinstance(value, str) and "ya29." in value:
                    # 尝试解析 JSON
                    try:
                        data = orjson.loads(value)
                        if isinstance(data, dict):
                            access_token = data.get("access_token") or data.get("token")
                            if access_token and access_token.startswith("ya29."):
                                logger.info(f"A2: 从 state.vscdb ({key}) 获取到 token")
                                conn.close()
                                return {
                                    "access_token": access_token,
                                    "expires_in": 3600
                                }
                    except:
                        pass

            conn.close()

        except Exception as e:
            logger.debug(f"A2: state.vscdb 读取失败: {e}")

        return None

    # ========== C: Gemini CLI ==========

    def _refresh_c(self, auth_config: Dict) -> Optional[Dict]:
        """C: 从 Gemini CLI 凭据文件刷新 token"""
        creds = auth_config.get("credential", {})
        config_path = creds.get("path")

        # 如果没有指定路径，尝试默认路径
        paths_to_try = [config_path] if config_path else []
        paths_to_try.extend(CLI_CONFIG_PATHS)

        for path in paths_to_try:
            if not path:
                continue
            path = os.path.expanduser(path)
            if not os.path.exists(path):
                continue

            try:
                with open(path, "rb") as f:
                    cli_creds = orjson.loads(f.read())

                refresh_token = cli_creds.get("refresh_token")
                if not refresh_token:
                    continue

                # 优先使用文件中的 client_id/secret，否则用默认的
                client_id = cli_creds.get("client_id", CLI_CLIENT_ID)
                client_secret = cli_creds.get("client_secret", CLI_CLIENT_SECRET)

                resp = self.http.post(
                    TOKEN_ENDPOINT,
                    data={
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "refresh_token": refresh_token,
                        "grant_type": "refresh_token"
                    }
                )

                if resp.status_code == 200:
                    data = resp.json()
                    logger.info(f"C: CLI Token 刷新成功 ({path})")
                    return {
                        "access_token": data["access_token"],
                        "expires_in": data.get("expires_in", 3600)
                    }
                else:
                    logger.warning(f"C: CLI Token 刷新失败: {resp.status_code}")

            except Exception as e:
                logger.debug(f"C: 读取 CLI 配置失败 ({path}): {e}")
                continue

        logger.warning("C: 无法从任何 CLI 配置路径获取 token")
        return None

    # ========== K: Kiro ==========

    def _refresh_k(self, auth_config: Dict) -> Optional[Dict]:
        """K: 从 Kiro 配置刷新 token (调用 kiro.py 逻辑)"""
        try:
            # 动态导入，避免循环依赖
            from .kiro import get_kiro_provider

            # 使用 Auth Config 中的路径初始化 provider
            creds = auth_config.get("credential", {})
            config_path = creds.get("path")
            auth_method = creds.get("auth_method", "social")

            # 这里的 config 结构需要适配 KiroTokenProvider
            kiro_config = {}
            if config_path:
                kiro_config["creds_dir"] = os.path.dirname(config_path)
                kiro_config["creds_file"] = os.path.basename(config_path)
            if auth_method:
                kiro_config["auth_method"] = auth_method

            provider = get_kiro_provider(kiro_config)

            # 调用 refresh (kiro.py 会处理文件加载和保存)
            result = provider.refresh()

            if result:
                logger.info(f"K: Kiro Token 刷新成功 ({provider.auth_method})")
                return {
                    "access_token": result["access_token"],
                    "expires_in": result["expires_in"],
                    # Kiro 需要的额外信息，如 profile_arn，可以存在这里，但 TMR 核心只用 access_token
                    "profile_arn": provider.profile_arn
                }
            else:
                logger.error("K: Kiro Token 刷新失败")
                return None

        except ImportError:
            logger.error("K: 无法导入 core.token_manager.kiro")
            return None
        except Exception as e:
            logger.error(f"K: Kiro 刷新异常: {e}")
            return None
