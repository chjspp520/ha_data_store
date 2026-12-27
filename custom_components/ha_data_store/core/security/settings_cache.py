"""api_settings / api_keys 的进程内只读快照（鉴权与安全开关读取的热路径缓存）。

背景
----
鉴权层（api_base._check_request_auth → permissions.evaluate）以及熔断 / 2FA / 可信网段 /
Key 权限等读取，原先每次都新开一个 SQLite 连接：实测一个普通请求要开关 9~14 次，
并且全部发生在事件循环线程上。本模块把这两张小表整表加载成内存快照，读取变为字典查询。

一致性
------
- 进程内经统一写入入口（auth_code.set_setting / permissions._set_json / app_settings 等）
  的变更会调用 invalidate()，立即生效；
- 绕过入口直接改库（管理页单元格编辑、任意 SQL、导入）最多滞后 TTL_SECONDS 秒；
- API Key 在快照里查不到时一律绕过缓存直查，新建 / 轮换的 Key 立即可用；
- 加载失败（库被锁 / 表不存在）不缓存，下一次读取自动重试，行为与无缓存时一致。

本模块只依赖标准库与 core.utils.db_util，不 import api_base / permissions / auth_code。
"""
from __future__ import annotations

import sqlite3
import threading
import time

from ...const import TABLE_API_KEYS, TABLE_API_SETTINGS
from ..utils.db_util import open_db

TTL_SECONDS = 1.0

_LOCK = threading.Lock()
_SNAPSHOTS: dict[str, dict] = {}
_GENERATION: dict[str, int] = {}


def _empty() -> dict:
    """不缓存的空快照（ts<=0 表示永不新鲜，下次读取会重试）。"""
    return {"ts": -1.0, "settings": {}, "keys_by_hash": {}, "keys_by_id": {}}


def _load(db_path: str) -> dict:
    """一次连接加载 api_settings 全表 + api_keys 索引；任何一步失败都按“无记录”处理。"""
    snap = _empty()
    try:
        conn = open_db(db_path)
    except sqlite3.Error:
        return snap
    try:
        settings_ok = False
        try:
            for skey, svalue in conn.execute(f"SELECT skey, svalue FROM {TABLE_API_SETTINGS}"):
                snap["settings"][str(skey)] = "" if svalue is None else str(svalue)
            settings_ok = True
        except sqlite3.Error:
            snap["settings"] = {}
        try:
            for kid, khash, name, enabled in conn.execute(
                    f"SELECT id, key, name, enabled FROM {TABLE_API_KEYS}"):
                entry = (int(kid), str(name or ""), int(enabled or 0))
                snap["keys_by_hash"][str(khash or "")] = entry
                snap["keys_by_id"][int(kid)] = entry
        except sqlite3.Error:
            snap["keys_by_hash"], snap["keys_by_id"] = {}, {}
        if settings_ok:
            snap["ts"] = time.monotonic()
    finally:
        conn.close()
    return snap


def _fresh(db_path: str) -> dict | None:
    snap = _SNAPSHOTS.get(db_path)
    if snap and snap["ts"] > 0 and time.monotonic() - snap["ts"] < TTL_SECONDS:
        return snap
    return None


def _load_locked(db_path: str) -> dict:
    gen = _GENERATION.get(db_path, 0)
    snap = _load(db_path)
    # 加载期间若有写入并失效，丢弃这份可能已过期的结果
    if _GENERATION.get(db_path, 0) == gen:
        _SNAPSHOTS[db_path] = snap
    return snap


def peek(db_path: str) -> dict | None:
    """返回仍新鲜的快照；没有则返回 None（绝不触发数据库读取）。"""
    return _fresh(db_path) if db_path else None


def refresh(db_path: str) -> dict:
    """强制重新加载；可在线程池中调用，供请求进入事件循环前预热。"""
    if not db_path:
        return _empty()
    with _LOCK:
        return _load_locked(db_path)


def get_snapshot(db_path: str) -> dict:
    """取新鲜快照；过期或不存在则重新加载。"""
    snap = _fresh(db_path)
    if snap is not None:
        return snap
    if not db_path:
        return _empty()
    with _LOCK:
        snap = _fresh(db_path)
        return snap if snap is not None else _load_locked(db_path)


def invalidate(db_path: str | None = None) -> None:
    """写入 api_settings / api_keys 后调用，使快照立即失效；不传 db_path 则清空全部。"""
    with _LOCK:
        for path in ([db_path] if db_path else list(_SNAPSHOTS) + list(_GENERATION)):
            _SNAPSHOTS.pop(path, None)
            _GENERATION[path] = _GENERATION.get(path, 0) + 1


def get_value(db_path: str, key: str) -> str | None:
    """读取一条设置；记录不存在 / 库不可用返回 None（调用方自行回退默认值）。"""
    if not db_path or not key:
        return None
    return get_snapshot(db_path)["settings"].get(key)


def lookup_api_key(db_path: str, key_hash: str) -> tuple[int, str, int] | None:
    """按 Key 哈希查 (id, name, enabled)；快照未命中时绕过缓存直查一次。"""
    if not db_path or not key_hash:
        return None
    hit = get_snapshot(db_path)["keys_by_hash"].get(key_hash)
    if hit is not None:
        return hit
    refresh(db_path)
    return get_snapshot(db_path)["keys_by_hash"].get(key_hash)


def key_name(db_path: str, key_id: int | None) -> str:
    """按 id 取 API Key 名称；查不到返回空串。"""
    if key_id is None or not db_path:
        return ""
    try:
        kid = int(key_id)
    except (TypeError, ValueError):
        return ""
    hit = get_snapshot(db_path)["keys_by_id"].get(kid)
    return hit[1] if hit else ""
