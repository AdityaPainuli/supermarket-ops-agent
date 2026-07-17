"""SQLite access: WAL mode, explicit BEGIN IMMEDIATE transactions.

Connections are thread-local over a single configured DB path. The bot itself
is one asyncio process (tool handlers run on the event loop thread), but
thread-local connections keep the layer correct under any executor, and let
the concurrency tests attack the same file DB from real threads. Safety comes
from BEGIN IMMEDIATE transaction boundaries plus atomic conditional UPDATEs
(see tools/billing.py), never from assuming calls don't interleave.
"""

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

_local = threading.local()
_db_path: str | None = None


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.executescript(SCHEMA_PATH.read_text())
    return conn


def configure(db_path: str | None) -> None:
    """Set (or reset, with None) the process-wide DB path. Drops this thread's
    cached connection; other threads reconnect lazily on path mismatch."""
    global _db_path
    _db_path = db_path
    if getattr(_local, "conn", None) is not None:
        _local.conn.close()
        _local.conn = None


def get_db() -> sqlite3.Connection:
    path = _db_path or os.environ.get("DB_PATH", "store.db")
    if getattr(_local, "conn", None) is None or getattr(_local, "path", None) != path:
        _local.conn = connect(path)
        _local.path = path
    return _local.conn


@contextmanager
def txn(conn: sqlite3.Connection | None = None):
    """BEGIN IMMEDIATE .. COMMIT/ROLLBACK. Nesting is a bug, not supported."""
    conn = conn or get_db()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
