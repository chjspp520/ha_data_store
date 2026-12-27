"""SQLite 公共工具：WAL 迁移（含一致性快照）、统一连接、锁冲突重试。

背景：项目里各模块各自 `sqlite3.connect(db_path, timeout=30)`，默认 5 秒 busy timeout +
回滚日志（DELETE）模式，写操作会锁全库；状态风暴（属性提取 / 环境采集 /
日积月累 / 足迹重算同时写）时排在后面的连接直接 "database is locked"。

本模块提供四件事：
  · `ensure_wal()`      —— 切到 WAL（读写不互斥），切换前先做一致性备份，失败不动数据；
  · `open_db()`         —— 统一连接（timeout + busy_timeout + WAL 下 synchronous=NORMAL），新写路径优先用它；
  · `open_wal_keeper()` —— 进程内常驻一个空闲连接，避免 -wal / -shm 被反复删除重建；
  · `retry_on_locked()` —— 兜底重试，锁冲突时指数退避。
"""
from __future__ import annotations

import functools
import logging
import os
import sqlite3
import time
from datetime import datetime

from ..security.errors import safe_error_message as _safe_error

_LOGGER = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0          # connect timeout（秒）
BUSY_TIMEOUT_MS = 30000         # PRAGMA busy_timeout（毫秒）


def _raw_connect(path: str, timeout: float = DEFAULT_TIMEOUT, **kwargs) -> sqlite3.Connection:
    return sqlite3.connect(path, timeout=timeout, **kwargs)


def open_db(
    path: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    uri: bool = False,
    check_same_thread: bool = True,
    **kwargs,
) -> sqlite3.Connection:
    """统一建连：默认 30 秒等待 + busy_timeout，避免瞬时锁冲突直接报错。

    WAL 模式下同时启用 synchronous=NORMAL：WAL + NORMAL 不会损坏数据库（断电最多回滚
    最后几笔未检查点的提交），却免去每次提交的 fsync；回滚日志模式保持系统默认不动。
    """
    conn = sqlite3.connect(
        path, timeout=timeout, uri=uri,
        check_same_thread=check_same_thread, **kwargs,
    )
    try:
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        if str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal":
            conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.Error:  # 只读库 / 不支持 PRAGMA 的情况下忽略
        pass
    return conn


def backup_db(db_path: str, tag: str = "manual") -> str:
    """用 SQLite 在线备份生成一致性快照（WAL 模式下也安全）。

    返回快照路径；失败抛异常（调用方决定是否中止后续操作）。
    """
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = f"{db_path}.{tag}-{stamp}.bak"
    src = _raw_connect(db_path, 30)
    try:
        dst_conn = _raw_connect(dst, 30)
        try:
            src.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src.close()
    _LOGGER.info("[db] 已备份 %s -> %s", db_path, dst)
    return dst


def ensure_wal(db_path: str) -> dict:
    """确保数据库为 WAL 模式；切换前先备份，备份失败则中止（不动数据）。"""
    if not os.path.isfile(db_path):
        return {"ok": False, "error": "数据库文件不存在"}

    conn = _raw_connect(db_path, 30)
    try:
        try:
            mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        except sqlite3.Error as exc:
            return {"ok": False, "error": f"读取 journal_mode 失败: {_safe_error(exc)}"}
        if mode == "wal":
            return {"ok": True, "mode": "wal", "migrated": False}

        try:
            backup = backup_db(db_path, "pre-wal")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"备份失败，已中止切换: {_safe_error(exc)}"}

        try:
            new_mode = str(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower()
        except sqlite3.Error as exc:
            return {"ok": False, "error": f"切换失败: {_safe_error(exc)}", "backup": backup}

        if new_mode != "wal":
            return {"ok": False, "error": f"切换后模式仍为 {new_mode}", "backup": backup}
        _LOGGER.info("[db] journal_mode %s → wal（快照 %s）", mode, backup)
        return {"ok": True, "mode": "wal", "migrated": True, "from": mode,
                "backup": backup}
    finally:
        conn.close()


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    """表是否存在（sqlite_master 精确匹配；多模块统一入口）。"""
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
    )


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """表的列名集合（PRAGMA table_info；表不存在 / 库异常返回空集）。"""
    try:
        return {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
    except sqlite3.Error:
        return set()


# ---------------------------------------------------------------------------
#  WAL 保持连接
# ---------------------------------------------------------------------------
# 本集成几乎所有数据库访问都是「新开连接 → 用完即关」。WAL 模式下最后一个连接关闭时
# SQLite 会删除 -wal / -shm，下个连接要重建 wal-index；实测这一建一拆约占单次连接
# 周期的一半（3.4 ms → 1.65 ms）。进程内常驻一个不持事务的空闲连接，这两个文件就不会
# 被删除，其余短连接随之变轻。该连接只用于「保持打开」，不执行业务 SQL，因此不占
# 读锁，也不影响 checkpoint 与 VACUUM。
_WAL_KEEPERS: dict[str, sqlite3.Connection] = {}


def open_wal_keeper(db_path: str) -> bool:
    """打开（或复用）WAL 保持连接；库不是 WAL 模式或打开失败返回 False，不影响主流程。"""
    if not db_path or not os.path.isfile(db_path):
        return False
    if db_path in _WAL_KEEPERS:
        return True
    try:
        conn = _raw_connect(db_path, DEFAULT_TIMEOUT, check_same_thread=False)
    except sqlite3.Error:
        return False
    try:
        if str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
            conn.close()
            return False
        # 真正读一次才会挂上 wal-index（只 connect / 执行 PRAGMA 不会）
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error:
        conn.close()
        return False
    _WAL_KEEPERS[db_path] = conn
    return True


def close_wal_keeper(db_path: str) -> None:
    """关闭 WAL 保持连接（集成卸载时调用）。"""
    conn = _WAL_KEEPERS.pop(db_path, None)
    if conn is not None:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def retry_on_locked(func=None, *, attempts: int = 3, delay: float = 0.2):
    """装饰器：遇到 "database is locked" 时指数退避重试。"""

    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            last: Exception | None = None
            for index in range(attempts):
                try:
                    return fn(*args, **kwargs)
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).lower():
                        raise
                    last = exc
                    time.sleep(delay * (2 ** index))
            if last is not None:
                raise last
            return fn(*args, **kwargs)

        return wrapper

    if func is not None:
        return decorator(func)
    return decorator
