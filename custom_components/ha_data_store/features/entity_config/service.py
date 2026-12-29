"""实体配置查询共享服务（原 __init__._get_entity_domain / _get_entity_info）。"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from typing import Any

from ...const import TABLE_ENTITY_CONFIGS
from ...core.security.db import connect_query_only as _connect_ro


# 每日采集时间（HH:MM，最多 12 个）与周几（0=周一 .. 6=周日，空=每天）规范化
_COLLECT_TIME_MAX = 12
_WEEKDAY_TOKENS: dict[str, int] = {
    "1": 0, "2": 1, "3": 2, "4": 3, "5": 4, "6": 5, "7": 6,
    "一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
    "周一": 0, "周二": 1, "周三": 2, "周四": 3, "周五": 4, "周六": 5, "周日": 6, "周天": 6,
    "星期一": 0, "星期二": 1, "星期三": 2, "星期四": 3, "星期五": 4, "星期六": 5, "星期日": 6, "星期天": 6,
}


def normalize_collect_time(raw: Any) -> str:
    """规范化「每日采集时间」：支持 1~N 个 HH:MM（逗号/空格分隔），返回排序去重串；非法抛 ValueError。"""
    if raw is None:
        return ""
    if isinstance(raw, (list, tuple)):
        parts = [str(x or "").strip() for x in raw]
    else:
        parts = re.split(r"[,，;；\s]+", str(raw).strip())
    out: set[str] = set()
    for item in parts:
        if not item:
            continue
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", item)
        if not m:
            raise ValueError(f"采集时间格式需为 HH:MM：{item[:20]}")
        hh, mm = int(m.group(1)), int(m.group(2))
        if hh > 23 or mm > 59:
            raise ValueError(f"采集时间超出范围（00:00~23:59）：{item[:20]}")
        out.add(f"{hh:02d}:{mm:02d}")
    if len(out) > _COLLECT_TIME_MAX:
        raise ValueError(f"每日采集时间最多 {_COLLECT_TIME_MAX} 个")
    return ",".join(sorted(out))


def normalize_collect_weekdays(raw: Any) -> str:
    """规范化「每日采集的周几」：空/每天=不限（返回 ''）；支持 工作日/周末/周一~周日/1~7/1-5 范围。

    返回内部规范串（0=周一 .. 6=周日，升序逗号串）；非法抛 ValueError。
    """
    if raw is None:
        return ""
    if isinstance(raw, (list, tuple)):
        tokens = [str(x or "").strip() for x in raw]
    else:
        tokens = [t for t in re.split(r"[,，;；\s]+", str(raw).strip()) if t]
    if not tokens:
        return ""
    days: set[int] = set()
    for tk in tokens:
        t = tk.strip()
        if not t:
            continue
        if t.lower() in ("每天", "全部", "all", "daily"):
            return ""
        if t.lower() in ("工作日", "weekday", "weekdays"):
            days.update(range(0, 5))
            continue
        if t.lower() in ("周末", "weekend", "weekends"):
            days.update((5, 6))
            continue
        if t in _WEEKDAY_TOKENS:
            days.add(_WEEKDAY_TOKENS[t])
            continue
        m = re.fullmatch(
            r"(?:周|星期)?([一二三四五六日天1-7])\s*[-~到至]\s*(?:周|星期)?([一二三四五六日天1-7])",
            t,
        )
        if m and m.group(1) in _WEEKDAY_TOKENS and m.group(2) in _WEEKDAY_TOKENS:
            a = _WEEKDAY_TOKENS[m.group(1)]
            b = _WEEKDAY_TOKENS[m.group(2)]
            if a > b:
                raise ValueError(f"周几范围非法：{t[:20]}")
            days.update(range(a, b + 1))
            continue
        raise ValueError(f"周几格式不支持：{t[:20]}（可用 每天/工作日/周末/1,3,5）")
    if not days or days == set(range(7)):
        return ""
    return ",".join(str(d) for d in sorted(days))


def flag_to_int(raw: Any) -> int:
    """布尔开关（启动补采等）→ 0/1。"""
    if isinstance(raw, bool):
        return 1 if raw else 0
    if raw is None or raw == "":
        return 0
    return 1 if str(raw).strip().lower() in ("1", "true", "yes", "on") else 0


def _get_entity_domain(entity_id: str) -> str:
    return entity_id.split(".", 1)[0] if "." in entity_id else ""


_ENTITY_INFO_SQL = (
    "SELECT entity_id, enabled, category, metric_type, collect_interval, round_minute, "
    "power_entity, power_rating, "
    "friendly_name, device_name, room, attr_type, collect_mode, "
    "collect_time, collect_weekdays, collect_on_start, "
    "on_values, off_values, state_change_mode, state_attr_path, power_live_entity, "
    "record_entity_state, "
    "state_attr_source_entity, state_attr_delay_sec, "
    "on_state_source_entity, on_state_delay_sec, "
    "off_state_source_entity, off_state_delay_sec, "
    "device_type, device_subtype, device_icon, decimal_places "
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
