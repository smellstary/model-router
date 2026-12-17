"""多进程共用的请求频率表。每个进程自己打开连接，写入靠 SQLite 的 IMMEDIATE 事务排队。"""

import os
import sqlite3
import threading
import time


def default_rate_limit_path() -> str:
    override = os.environ.get("RATE_LIMIT_DB_PATH", "").strip()
    if override:
        return override
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "data", "rate_limit.sqlite")


class SqliteRateLimiter:
    """按 IP 记录最近一小时的命中。两个进程打开同一个文件时计数是同一份。"""

    def __init__(self, path: str):
        self.path = path
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
        self._local = threading.local()
        connection = self._connection()
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS hits (
                ip TEXT NOT NULL,
                ts REAL NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_hits_ip_ts ON hits(ip, ts)"
        )
        connection.commit()

    def _connection(self) -> sqlite3.Connection:
        connection = getattr(self._local, "conn", None)
        if connection is None:
            connection = sqlite3.connect(self.path, timeout=5.0, check_same_thread=True)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA busy_timeout=5000")
            self._local.conn = connection
        return connection

    def allow(
        self,
        ip: str,
        per_minute: int,
        per_hour: int,
        now: float | None = None,
    ) -> bool:
        current = time.time() if now is None else now
        identity = ip or "unknown"
        with self._lock:
            connection = self._connection()
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "DELETE FROM hits WHERE ip = ? AND ts < ?",
                    (identity, current - 3600),
                )
                hour_count = connection.execute(
                    "SELECT COUNT(*) FROM hits WHERE ip = ? AND ts >= ?",
                    (identity, current - 3600),
                ).fetchone()[0]
                minute_count = connection.execute(
                    "SELECT COUNT(*) FROM hits WHERE ip = ? AND ts >= ?",
                    (identity, current - 60),
                ).fetchone()[0]
                if minute_count >= per_minute or hour_count >= per_hour:
                    connection.commit()
                    return False
                connection.execute(
                    "INSERT INTO hits (ip, ts) VALUES (?, ?)",
                    (identity, current),
                )
                connection.commit()
                return True
            except Exception:
                connection.rollback()
                raise
