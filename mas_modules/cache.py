"""
thoughtSignature 缓存 - SQLite 共享存储版本

解决问题：多 worker 模式下内存缓存不共享导致 thoughtSignature 丢失

方案：使用 SQLite 文件作为共享存储
- WAL 模式支持并发读写
- 自动清理过期数据
- 多进程安全
"""
import sqlite3
import threading
import time
import os
from typing import Optional
from pathlib import Path

# 缓存文件路径 (放在 copycore/data 目录)
_CACHE_DIR = Path(__file__).parent.parent / "data"
_CACHE_DB = _CACHE_DIR / "thought_signature_cache.db"

# 缓存过期时间 (秒) - 1小时足够覆盖一次对话
_CACHE_TTL = 3600

# 最大缓存条目数
_MAX_ENTRIES = 2000

# 线程本地存储，每个线程维护自己的连接
_local = threading.local()

def _get_connection() -> sqlite3.Connection:
    """获取线程本地的数据库连接"""
    if not hasattr(_local, 'conn') or _local.conn is None:
        # 确保目录存在
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        
        conn = sqlite3.connect(str(_CACHE_DB), timeout=10.0)
        # WAL 模式支持并发读写
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        
        # 创建表
        conn.execute("""
            CREATE TABLE IF NOT EXISTS thought_signatures (
                tool_call_id TEXT PRIMARY KEY,
                signature TEXT NOT NULL,
                created_at REAL NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_created_at ON thought_signatures(created_at)")
        conn.commit()
        
        _local.conn = conn
    
    return _local.conn


def save_thought_signature(tool_call_id: str, signature: str):
    """保存 thoughtSignature 到 SQLite"""
    if not tool_call_id or not signature:
        return
    
    try:
        conn = _get_connection()
        now = time.time()
        
        # 插入或更新
        conn.execute("""
            INSERT OR REPLACE INTO thought_signatures (tool_call_id, signature, created_at)
            VALUES (?, ?, ?)
        """, (tool_call_id, signature, now))
        conn.commit()
        
        # 定期清理 (每 100 次写入清理一次)
        if int(now) % 100 == 0:
            _cleanup_old_entries(conn)
            
    except Exception as e:
        # 缓存失败不应影响主流程
        import logging
        logging.getLogger("cache").warning(f"[TS] 保存失败: {e}")


def get_thought_signature(tool_call_id: str) -> Optional[str]:
    """从 SQLite 获取 thoughtSignature"""
    if not tool_call_id:
        return None
    
    try:
        conn = _get_connection()
        cursor = conn.execute(
            "SELECT signature FROM thought_signatures WHERE tool_call_id = ?",
            (tool_call_id,)
        )
        row = cursor.fetchone()
        return row[0] if row else None
        
    except Exception as e:
        import logging
        logging.getLogger("cache").warning(f"[TS] 读取失败: {e}")
        return None


def _cleanup_old_entries(conn: sqlite3.Connection):
    """清理过期和超量的缓存条目"""
    try:
        now = time.time()
        cutoff = now - _CACHE_TTL
        
        # 删除过期条目
        conn.execute("DELETE FROM thought_signatures WHERE created_at < ?", (cutoff,))
        
        # 如果还是太多，删除最旧的
        count = conn.execute("SELECT COUNT(*) FROM thought_signatures").fetchone()[0]
        if count > _MAX_ENTRIES:
            conn.execute("""
                DELETE FROM thought_signatures WHERE tool_call_id IN (
                    SELECT tool_call_id FROM thought_signatures 
                    ORDER BY created_at ASC 
                    LIMIT ?
                )
            """, (count - _MAX_ENTRIES // 2,))
        
        conn.commit()
        
    except Exception:
        pass  # 清理失败不影响主流程


def clear_cache():
    """清空缓存 (用于测试)"""
    try:
        conn = _get_connection()
        conn.execute("DELETE FROM thought_signatures")
        conn.commit()
    except Exception:
        pass


def get_cache_stats() -> dict:
    """获取缓存统计信息 (用于调试)"""
    try:
        conn = _get_connection()
        count = conn.execute("SELECT COUNT(*) FROM thought_signatures").fetchone()[0]
        oldest = conn.execute("SELECT MIN(created_at) FROM thought_signatures").fetchone()[0]
        newest = conn.execute("SELECT MAX(created_at) FROM thought_signatures").fetchone()[0]
        return {
            "count": count,
            "oldest_age": time.time() - oldest if oldest else 0,
            "newest_age": time.time() - newest if newest else 0,
            "db_path": str(_CACHE_DB)
        }
    except Exception as e:
        return {"error": str(e)}
