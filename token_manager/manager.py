"""
TMR (Token Management Registry) - 核心管理器

职责：
1. 统一的 get_token(model_id) 接口
2. 路由到正确的 Auth (A1/A2/C)
3. Token 缓存和刷新
4. 冷却管理
5. 负载均衡 (成功率优先)
"""

from typing import Dict, Optional, List
import logging
from datetime import datetime, timedelta

from .db import get_db
from .auth import get_registry
from .provider import TokenProvider
from .config import API_ENDPOINTS, MODELS, MODEL_AUTH_MAP, get_auth_source_for_model

logger = logging.getLogger("TMR")


class TokenManagerRegistry:
    def __init__(self):
        self.db = get_db()
        self.registry = get_registry()
        self.provider = TokenProvider()

    def get_token(self, model_id: str) -> Optional[Dict]:
        """
        获取指定模型的可用 Token
        
        返回: {
            "access_token": str,
            "project_id": str,
            "auth_source": str,
            "auth_id": str,
            ...
        }
        """
        # 1. 确定 Route ID
        auth_source = get_auth_source_for_model(model_id)
        route_map = {
            "antigravity": "A1",
            "antigravity_image": "A1.img",
            "antigravity_legacy": "A2",
            "cli": "C",
            "kiro": "K"
        }
        route_id = route_map.get(auth_source, "A1")

        # 2. 获取该 Route 下的所有 Auth 配置
        auths = self.registry.get_auths_by_route(route_id)
        if not auths:
            logger.error(f"[TMR] No auth configs for route {route_id} (model: {model_id})")
            return None

        # 3. 筛选可用的 Auth (检查冷却)
        available_auths = []
        for auth in auths:
            if not self.db.is_in_cooldown(auth["id"], model_id):
                available_auths.append(auth)

        if not available_auths:
            logger.warning(f"[TMR] All auths for {route_id} are in cooldown")
            return None

        # 4. 负载均衡：优先选择成功率高的
        selected_auth = self._select_best_auth(available_auths)

        # 5. 获取 Token (先查缓存，再刷新)
        token_info = self.db.get_valid_token(selected_auth["id"])

        if not token_info:
            logger.info(f"[TMR] Refreshing token for {selected_auth['id']} (route={route_id})")
            refreshed = self.provider.refresh_token(selected_auth)

            if refreshed:
                expires_in = refreshed.get("expires_in", 3600)
                expires_at = (datetime.now() + timedelta(seconds=expires_in - 300)).isoformat()
                token_id = f"t_{selected_auth['id']}_{int(datetime.now().timestamp())}"
                
                self.db.save_token(token_id, selected_auth["id"], refreshed["access_token"], expires_at)
                token_info = {
                    "token_id": token_id,
                    "auth_id": selected_auth["id"],
                    "access_token": refreshed["access_token"],
                    "expires_at": expires_at
                }
                # 记录成功
                self.db.update_stats(selected_auth["id"], is_success=True)
            else:
                # 刷新失败，触发冷却
                self.mark_cooldown(selected_auth["id"], "_all_", 60, "refresh_failed")
                return None

        # 6. 组装返回信息
        api_config = API_ENDPOINTS.get(route_id, API_ENDPOINTS.get(auth_source, API_ENDPOINTS.get("antigravity", {})))

        return {
            "access_token": token_info["access_token"],
            "auth_id": selected_auth["id"],
            "auth_source": auth_source,
            "route_id": route_id,
            "project_id": selected_auth.get("project_id", "unknown-project"),
            "cloud_api": api_config.get("base_url", ""),
            "endpoint": api_config.get("endpoint", ""),
            "user_agent": api_config.get("user_agent", "antigravity"),
            "format": api_config.get("format", "a1")
        }

    def _select_best_auth(self, auths: List[Dict]) -> Dict:
        """
        负载均衡：选择最佳 Auth
        
        优先级：
        1. 成功率高的
        2. 最近成功过的
        3. 连续失败次数少的
        """
        if len(auths) == 1:
            return auths[0]

        best_auth = auths[0]
        best_score = -1

        for auth in auths:
            stats = self.db.get_auth_stats(auth["id"])
            if not stats:
                # 没有统计数据，给一个中等分数
                score = 50
            else:
                success = stats.get("success_count", 0)
                fail = stats.get("fail_count", 0)
                consecutive_fail = stats.get("consecutive_fail", 0)
                
                # 计算成功率 (0-100)
                total = success + fail
                if total > 0:
                    success_rate = (success / total) * 100
                else:
                    success_rate = 50
                
                # 扣除连续失败惩罚
                score = success_rate - (consecutive_fail * 10)
            
            if score > best_score:
                best_score = score
                best_auth = auth

        return best_auth

    def mark_cooldown(self, auth_id: str, model_id: str, seconds: int, reason: str):
        """标记冷却"""
        until = (datetime.now() + timedelta(seconds=seconds)).isoformat()
        logger.info(f"[TMR] Cooldown: {auth_id} for {seconds}s, reason={reason}")
        self.db.set_cooldown(auth_id, model_id, until, reason)
        self.db.update_stats(auth_id, is_success=False)

    def force_refresh(self, auth_id: str) -> bool:
        """强制刷新指定 Auth 的 Token"""
        auth = self.registry.get_auth(auth_id)
        if not auth:
            return False
        
        logger.info(f"[TMR] Force refreshing token for {auth_id}")
        # 清除该 auth 的缓存 token
        self.db.clear_token(auth_id)
        # 清除冷却状态
        self.db.clear_cooldown(auth_id)
        
        # 刷新
        refreshed = self.provider.refresh_token(auth)
        if refreshed:
            expires_in = refreshed.get("expires_in", 3600)
            expires_at = (datetime.now() + timedelta(seconds=expires_in - 300)).isoformat()
            token_id = f"t_{auth_id}_{int(datetime.now().timestamp())}"
            self.db.save_token(token_id, auth_id, refreshed["access_token"], expires_at)
            self.db.update_stats(auth_id, is_success=True)
            return True
        return False

    def mark_disabled(self, auth_id: str, reason: str):
        """永久禁用 Auth (404 等不可恢复错误)"""
        logger.error(f"[TMR] DISABLED: {auth_id}, reason={reason}")
        # 设置超长冷却 (100年)
        until = (datetime.now() + timedelta(days=36500)).isoformat()
        self.db.set_cooldown(auth_id, "_all_", until, f"DISABLED:{reason}")
        self.db.update_stats(auth_id, is_success=False)

    def record_success(self, auth_id: str):
        """记录成功调用"""
        self.db.update_stats(auth_id, is_success=True)

    def get_route_status(self, route_id: str) -> Dict:
        """获取指定路由的状态"""
        auths = self.registry.get_auths_by_route(route_id)
        result = {
            "route_id": route_id,
            "auths": [],
            "available_count": 0
        }
        
        for auth in auths:
            auth_status = {
                "id": auth["id"],
                "type": auth["type"],
                "in_cooldown": self.db.is_in_cooldown(auth["id"], "_all_"),
                "stats": self.db.get_auth_stats(auth["id"])
            }
            
            # 检查 Token 缓存
            token = self.db.get_valid_token(auth["id"])
            auth_status["has_valid_token"] = token is not None
            
            if not auth_status["in_cooldown"]:
                result["available_count"] += 1
            
            result["auths"].append(auth_status)
        
        return result

    def test_route(self, route_id: str) -> Dict:
        """测试指定路由的 Token 刷新"""
        auths = self.registry.get_auths_by_route(route_id)
        results = []
        
        for auth in auths:
            result = {"id": auth["id"], "type": auth["type"]}
            try:
                refreshed = self.provider.refresh_token(auth)
                if refreshed:
                    result["status"] = "ok"
                    result["token_preview"] = refreshed["access_token"][:30] + "..."
                    result["expires_in"] = refreshed.get("expires_in")
                else:
                    result["status"] = "failed"
            except Exception as e:
                result["status"] = "error"
                result["error"] = str(e)
            results.append(result)
        
        return {"route_id": route_id, "results": results}


# 全局实例
_tmr = None

def get_tmr() -> TokenManagerRegistry:
    global _tmr
    if _tmr is None:
        _tmr = TokenManagerRegistry()
    return _tmr
