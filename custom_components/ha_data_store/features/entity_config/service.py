"""实体配置查询共享服务（原 __init__._get_entity_domain / _get_entity_info）。"""
from __future__ import annotations

import sqlite3
from datetime import datetime

from ...const import TABLE_ENTITY_CONFIGS
from ...core.security.db import connect_query_only as _connect_ro


def _get_entity_domain(entity_id: str) -> str:
    return entity_id.split(".", 1)[0] if "." in entity_id else ""


_ENTITY_INFO_SQL = (
    "SELECT entity_id, enabled, category, metric_type, collect_interval, round_minute, "
    "power_entity, power_rating, "
    "friendly_name, device_name, room, attr_type, collect_mode, "
    "on_values, off_values, state_change_mode, state_attr_path, power_live_entity, "
    "record_entity_state, "
    "state_attr_source_entity, state_attr_delay_sec, "
    "on_state_source_entity, on_state_delay_sec, "
    "off_state_source_entity, off_state_delay_sec "
    f"FROM {TABLE_ENTITY_CONFIGS}"
)


def _row_to_entity_info(entity_id: str, row: sqlite3.Row) -> dict:
    """行 → 配置字典（含气候实体覆盖规则），供单查/全量缓存共用。"""
    info = dict(row)
    info.pop("entity_id", None)
    # 空调(climate)有专用状态/属性快照处理：无视「状态判定」与「属性快照」配置
    if _get_entity_domain(entity_id) == "climate":
        info["on_values"] = ""
        info["off_values"] = ""
        info["state_change_mode"] = 0
        info["state_attr_path"] = ""
        info["state_attr_source_entity"] = ""
        info["state_attr_delay_sec"] = 0
    return info


def _get_entity_info(db_path: str, entity_id: str) -> dict | None:
    """单实体配置查询（热路径优先走 `hass.data[DOMAIN]["entity_info_cache"]`）。

    注意：依赖启动迁移已完成 `ensure_device_ui_cols`，这里不再每次执行 PRAGMA/补列。
    """
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            _ENTITY_INFO_SQL + " WHERE entity_id = ?", (entity_id,)
        ).fetchone()
        return _row_to_entity_info(entity_id, row) if row else None
    finally:
        conn.close()


def _load_all_entity_info(db_path: str) -> dict[str, dict]:
    """一次性加载全部实体配置 → {entity_id: info}，用于状态变化热路径的内存缓存。"""
    conn = _connect_ro(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(_ENTITY_INFO_SQL).fetchall()
        out: dict[str, dict] = {}
        for row in rows:
            eid = str(row["entity_id"] or "")
            if eid:
                out[eid] = _row_to_entity_info(eid, row)
        return out
    finally:
        conn.close()

def _sync_entities_to_db(db_path: str, selected: list[str], category: str,
                          metric_type: str = "", collect_interval: int = 30,
                          room: str = "", round_minute: int = 0) -> None:
    now = datetime.utcnow().isoformat()
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        for entity_id in selected:
            conn.execute(
                f"""
                INSERT INTO {TABLE_ENTITY_CONFIGS}
                    (entity_id, enabled, category, metric_type, collect_interval, round_minute, power_entity, friendly_name, room, created_at, updated_at)
                VALUES (?, 1, ?, ?, ?, ?, '', '', ?, ?, ?)
                ON CONFLICT(entity_id) DO UPDATE SET
                    enabled = 1, category = excluded.category,
                    metric_type = excluded.metric_type,
                    collect_interval = excluded.collect_interval,
                    round_minute = excluded.round_minute,
                    room = excluded.room,
                    updated_at = excluded.updated_at
                """,
                (entity_id, category, metric_type, collect_interval, round_minute, room, now, now),
            )
        conn.commit()
    finally:
        conn.close()
