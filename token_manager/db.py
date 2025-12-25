import sqlite3
import os
import logging
from contextlib import contextmanager
from datetime import datetime

logger = logging.getLogger("TMR.DB")

class TMRDatabase:
    def __init__(self, db_path: str = None):
        if db_path is None:
            # 默认存储在 core/data/wexus.db
            base_dir = os.path.dirname(os.path.dirname(__file__))  # core/
            self.db_path = os.path.join(base_dir, "data", "wexus.db")
        else:
            self.db_path = db_path

        self._init_db()

    @contextmanager
    def get_connection(self):
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self):
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        with self.get_connection() as conn:
            # 1. Token Cache 表
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tokens (
                    token_id TEXT PRIMARY KEY,
                    auth_id TEXT NOT NULL,
                    access_token TEXT NOT NULL,
                    expires_at TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # 2. Auth Stats 表 (统计成功/失败)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS auth_stats (
                    auth_id TEXT PRIMARY KEY,
                    success_count INTEGER DEFAULT 0,
                    fail_count INTEGER DEFAULT 0,
                    consecutive_fail INTEGER DEFAULT 0,
                    last_success_at TEXT,
                    last_fail_at TEXT
                )
            """)

            # 3. Cooldowns 表 (配额冷却)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS cooldowns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    auth_id TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    cooldown_until TEXT NOT NULL,
                    reason TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(auth_id, model_id)
                )
            """)
            conn.commit()

    def save_token(self, token_id: str, auth_id: str, access_token: str, expires_at: str = None):
        """保存或更新 Token"""
        with self.get_connection() as conn:
            conn.execute("""
                INSERT INTO tokens (token_id, auth_id, access_token, expires_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(token_id) DO UPDATE SET
                    access_token=excluded.access_token,
                    expires_at=excluded.expires_at,
                    updated_at=excluded.updated_at
            """, (token_id, auth_id, access_token, expires_at, datetime.now().isoformat()))
            conn.commit()

    def get_valid_token(self, auth_id: str) -> dict:
        """获取有效的 Token"""
        with self.get_connection() as conn:
            # 查找属于该 auth_id 且未过期的 token
            now = datetime.now().isoformat()
            row = conn.execute("""
                SELECT * FROM tokens
                WHERE auth_id = ?
                AND (expires_at IS NULL OR expires_at > ?)
                ORDER BY expires_at DESC
                LIMIT 1
            """, (auth_id, now)).fetchone()

            if row:
                return dict(row)
            return None

    def update_stats(self, auth_id: str, is_success: bool):
        """更新统计信息"""
        now = datetime.now().isoformat()
        with self.get_connection() as conn:
            if is_success:
                conn.execute("""
                    INSERT INTO auth_stats (auth_id, success_count, consecutive_fail, last_success_at)
                    VALUES (?, 1, 0, ?)
                    ON CONFLICT(auth_id) DO UPDATE SET
                        success_count = success_count + 1,
                        consecutive_fail = 0,
                        last_success_at = excluded.last_success_at
                """, (auth_id, now))
            else:
                conn.execute("""
                    INSERT INTO auth_stats (auth_id, fail_count, consecutive_fail, last_fail_at)
                    VALUES (?, 1, 1, ?)
                    ON CONFLICT(auth_id) DO UPDATE SET
                        fail_count = fail_count + 1,
                        consecutive_fail = consecutive_fail + 1,
                        last_fail_at = excluded.last_fail_at
                """, (auth_id, now))
            conn.commit()

    def set_cooldown(self, auth_id: str, model_id: str, until: str, reason: str):
        """设置冷却"""
        with self.get_connection() as conn:
            conn.execute("""
                INSERT INTO cooldowns (auth_id, model_id, cooldown_until, reason)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(auth_id, model_id) DO UPDATE SET
                    cooldown_until = excluded.cooldown_until,
                    reason = excluded.reason
            """, (auth_id, model_id, until, reason))
            conn.commit()

    def is_in_cooldown(self, auth_id: str, model_id: str) -> bool:
        """检查是否在冷却中"""
        now = datetime.now().isoformat()
        with self.get_connection() as conn:
            # 检查特定模型冷却 或 全局冷却 (_all_)
            row = conn.execute("""
                SELECT 1 FROM cooldowns
                WHERE auth_id = ?
                AND (model_id = ? OR model_id = '_all_')
                AND cooldown_until > ?
            """, (auth_id, model_id, now)).fetchone()
            return bool(row)

    def get_auth_stats(self, auth_id: str) -> dict:
        """获取 Auth 统计信息"""
        with self.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM auth_stats WHERE auth_id = ?", (auth_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_all_tokens(self) -> list:
        """获取所有 Token"""
        with self.get_connection() as conn:
            rows = conn.execute("SELECT * FROM tokens ORDER BY updated_at DESC").fetchall()
            return [dict(row) for row in rows]

    def get_all_cooldowns(self) -> list:
        """获取所有冷却状态"""
        now = datetime.now().isoformat()
        with self.get_connection() as conn:
            rows = conn.execute("""
                SELECT * FROM cooldowns 
                WHERE cooldown_until > ?
                ORDER BY cooldown_until ASC
            """, (now,)).fetchall()
            return [dict(row) for row in rows]

    def clear_all_cooldowns(self):
        """清除所有冷却"""
        with self.get_connection() as conn:
            conn.execute("DELETE FROM cooldowns")
            conn.commit()

# 全局实例
_db = None
def get_db() -> TMRDatabase:
    global _db
    if _db is None:
        _db = TMRDatabase()
    return _db
