#!/usr/bin/env python3
"""
WXS-50: 计量服务 - SQLite 版本
只存 token 数量，cost 由前端根据价格表计算
"""

import os
import sqlite3
import threading
import logging
from datetime import datetime
from contextlib import contextmanager
from typing import Dict, Any, List

logger = logging.getLogger("MAS.Usage")


class UsageTracker:
    """本地调用计量服务 - SQLite 版本"""

    def __init__(self, db_path: str = None):
        if db_path is None:
            base_dir = os.path.dirname(os.path.dirname(__file__))
            db_path = os.path.join(base_dir, "data", "usage.db")
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()
        self._merge_legacy_data()

    @contextmanager
    def _get_connection(self):
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self):
        """初始化数据库"""
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        with self._get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS usage_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    date TEXT NOT NULL,
                    model TEXT NOT NULL,
                    source TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    total_tokens INTEGER NOT NULL,
                    response_time_ms INTEGER DEFAULT 0
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_date ON usage_records(date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_model ON usage_records(model)")
            
            # Access Log 表 (WXS-01.05)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS access_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    date TEXT NOT NULL,
                    model TEXT NOT NULL,
                    source TEXT NOT NULL,
                    token_id TEXT,
                    status_code INTEGER NOT NULL,
                    prompt_tokens INTEGER DEFAULT 0,
                    output_tokens INTEGER DEFAULT 0,
                    response_time_ms INTEGER DEFAULT 0
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_access_date ON access_log(date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_access_status ON access_log(status_code)")
            
            # 记录已合并的来源
            conn.execute("""
                CREATE TABLE IF NOT EXISTS merged_sources (
                    source_path TEXT PRIMARY KEY,
                    merged_at TEXT NOT NULL,
                    record_count INTEGER DEFAULT 0
                )
            """)
            conn.commit()

    def _merge_legacy_data(self):
        """合并 core 和 wexus_nouse 的历史数据"""
        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        
        legacy_sources = [
            os.path.join(base_dir, "core", "data", "usage.db"),
            os.path.join(base_dir, "wexus_nouse", "data", "usage.db"),
        ]
        
        for source_path in legacy_sources:
            if not os.path.exists(source_path):
                continue
            
            # 检查是否已合并
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT 1 FROM merged_sources WHERE source_path = ?",
                    (source_path,)
                ).fetchone()
                if row:
                    continue
            
            # 合并数据
            try:
                count = self._import_from_db(source_path)
                with self._get_connection() as conn:
                    conn.execute(
                        "INSERT INTO merged_sources (source_path, merged_at, record_count) VALUES (?, ?, ?)",
                        (source_path, datetime.now().isoformat(), count)
                    )
                    conn.commit()
                logger.info(f"合并 {source_path}: {count} 条记录")
            except Exception as e:
                logger.warning(f"合并 {source_path} 失败: {e}")

    def _import_from_db(self, source_path: str) -> int:
        """从另一个 SQLite 数据库导入数据"""
        source_conn = sqlite3.connect(source_path)
        source_conn.row_factory = sqlite3.Row
        
        # 检查表结构
        cursor = source_conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='usage_records'")
        if not cursor.fetchone():
            source_conn.close()
            return 0
        
        # 获取源表的列
        cursor = source_conn.execute("PRAGMA table_info(usage_records)")
        source_columns = [col[1] for col in cursor.fetchall()]
        
        rows = source_conn.execute("SELECT * FROM usage_records").fetchall()
        source_conn.close()
        
        if not rows:
            return 0
        
        # 确定来源标识
        source_name = "legacy_core" if "core" in source_path else "legacy_wexus"
        
        with self._get_connection() as conn:
            for row in rows:
                response_time = row["response_time_ms"] if "response_time_ms" in source_columns else 0
                
                conn.execute(
                    """INSERT INTO usage_records 
                       (timestamp, date, model, source, prompt_tokens, output_tokens, total_tokens, response_time_ms)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        row["timestamp"],
                        row["date"],
                        row["model"],
                        source_name,
                        row["prompt_tokens"],
                        row["output_tokens"],
                        row["total_tokens"],
                        response_time
                    )
                )
            conn.commit()
        
        return len(rows)

    async def track(self, model: str, prompt_tokens: int, output_tokens: int,
                    source: str = "mas", response_time_ms: int = 0):
        """异步记录 API 调用"""
        with self._lock:
            with self._get_connection() as conn:
                now = datetime.now()
                conn.execute(
                    """INSERT INTO usage_records 
                       (timestamp, date, model, source, prompt_tokens, output_tokens, total_tokens, response_time_ms) 
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        now.isoformat(),
                        now.date().isoformat(),
                        model,
                        source,
                        prompt_tokens,
                        output_tokens,
                        prompt_tokens + output_tokens,
                        response_time_ms
                    )
                )
                conn.commit()

    def log_access(self, request_id: str, model: str, source: str, 
                   status_code: int, prompt_tokens: int = 0, output_tokens: int = 0,
                   response_time_ms: int = 0, token_id: str = None):
        """记录访问日志 (WXS-01.05)"""
        with self._lock:
            with self._get_connection() as conn:
                now = datetime.now()
                conn.execute(
                    """INSERT INTO access_log 
                       (request_id, timestamp, date, model, source, token_id, status_code, 
                        prompt_tokens, output_tokens, response_time_ms) 
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        request_id,
                        now.isoformat(),
                        now.date().isoformat(),
                        model,
                        source,
                        token_id,
                        status_code,
                        prompt_tokens,
                        output_tokens,
                        response_time_ms
                    )
                )
                conn.commit()

    def get_access_log(self, date: str = None, limit: int = 100) -> List[Dict]:
        """获取访问日志"""
        with self._get_connection() as conn:
            if date:
                rows = conn.execute(
                    """SELECT * FROM access_log WHERE date = ? ORDER BY timestamp DESC LIMIT ?""",
                    (date, limit)
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT * FROM access_log ORDER BY timestamp DESC LIMIT ?""",
                    (limit,)
                ).fetchall()
            return [dict(row) for row in rows]

    def get_today_summary(self) -> Dict[str, Any]:
        """获取今日统计"""
        today = datetime.now().date().isoformat()
        
        with self._get_connection() as conn:
            # 今日总计
            row = conn.execute(
                """SELECT COUNT(*) as calls, 
                          COALESCE(SUM(prompt_tokens), 0) as prompt_tokens,
                          COALESCE(SUM(output_tokens), 0) as output_tokens
                   FROM usage_records WHERE date = ?""",
                (today,)
            ).fetchone()
            
            # 今日按模型统计
            model_rows = conn.execute(
                """SELECT model, COUNT(*) as calls,
                          SUM(prompt_tokens) as prompt_tokens,
                          SUM(output_tokens) as output_tokens
                   FROM usage_records WHERE date = ? GROUP BY model""",
                (today,)
            ).fetchall()
            
            by_model = {}
            for r in model_rows:
                by_model[r["model"]] = {
                    "calls": r["calls"],
                    "prompt_tokens": r["prompt_tokens"] or 0,
                    "output_tokens": r["output_tokens"] or 0,
                }
            
            return {
                "date": today,
                "calls": row["calls"],
                "prompt_tokens": row["prompt_tokens"],
                "output_tokens": row["output_tokens"],
                "by_model": by_model,
            }

    def get_by_model(self) -> Dict[str, Dict]:
        """按模型统计"""
        with self._get_connection() as conn:
            rows = conn.execute(
                """SELECT model, COUNT(*) as calls,
                          SUM(prompt_tokens) as prompt_tokens,
                          SUM(output_tokens) as output_tokens
                   FROM usage_records GROUP BY model"""
            ).fetchall()
            
            result = {}
            for row in rows:
                result[row["model"]] = {
                    "calls": row["calls"],
                    "prompt_tokens": row["prompt_tokens"] or 0,
                    "output_tokens": row["output_tokens"] or 0,
                }
            return result

    def get_by_date(self, limit: int = 30) -> Dict[str, Dict]:
        """按日期统计"""
        with self._get_connection() as conn:
            rows = conn.execute(
                """SELECT date, COUNT(*) as calls,
                          SUM(prompt_tokens) as prompt_tokens,
                          SUM(output_tokens) as output_tokens
                   FROM usage_records GROUP BY date ORDER BY date DESC LIMIT ?""",
                (limit,)
            ).fetchall()
            
            result = {}
            for row in rows:
                result[row["date"]] = {
                    "calls": row["calls"],
                    "prompt_tokens": row["prompt_tokens"] or 0,
                    "output_tokens": row["output_tokens"] or 0,
                }
            return result

    def get_full_summary(self) -> Dict[str, Any]:
        """获取完整统计"""
        return {
            "today": self.get_today_summary(),
            "by_model": self.get_by_model(),
            "by_date": self.get_by_date()
        }

    def get_summary(self, date: str = None) -> Dict[str, Any]:
        """获取统计 (兼容 MAS 调用)"""
        if date is None:
            return self.get_full_summary()
        
        # 指定日期的统计
        with self._get_connection() as conn:
            row = conn.execute(
                """SELECT COUNT(*) as calls, 
                          COALESCE(SUM(prompt_tokens), 0) as prompt_tokens,
                          COALESCE(SUM(output_tokens), 0) as output_tokens
                   FROM usage_records WHERE date = ?""",
                (date,)
            ).fetchone()
            
            model_rows = conn.execute(
                """SELECT model, COUNT(*) as calls,
                          SUM(prompt_tokens) as prompt_tokens,
                          SUM(output_tokens) as output_tokens
                   FROM usage_records WHERE date = ? GROUP BY model""",
                (date,)
            ).fetchall()
            
            by_model = {}
            for r in model_rows:
                by_model[r["model"]] = {
                    "calls": r["calls"],
                    "prompt_tokens": r["prompt_tokens"] or 0,
                    "output_tokens": r["output_tokens"] or 0,
                }
            
            return {
                "date": date,
                "calls": row["calls"],
                "prompt_tokens": row["prompt_tokens"],
                "output_tokens": row["output_tokens"],
                "by_model": by_model,
            }


# 全局单例
_tracker: UsageTracker = None

def get_usage_tracker() -> UsageTracker:
    global _tracker
    if _tracker is None:
        _tracker = UsageTracker()
    return _tracker
