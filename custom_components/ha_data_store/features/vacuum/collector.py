"""扫地机器人采集引擎：配置查询、坐标快照写入与状态变化采集。"""
from __future__ import annotations

import json
import logging
import sqlite3

from homeassistant.core import HomeAssistant

from ...const import TABLE_VACUUM_CONFIGS, TABLE_VACUUM_HISTORY, TABLE_VACUUM_TYPE_DEFS
from ...core.utils.time_utils import _get_local_now_str, _get_timezone
from ...core.utils.entity_bridge import _extract_nested_value
from ...core.utils.db_util import open_db

_LOGGER = logging.getLogger(__name__)


def _get_vacuum_configs(db_path: str) -> list[dict]:
    """获取所有启用的扫地机器人实例配置。"""
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT vc.*, vtd.position_path, vtd.working_states, vtd.field_mapping "
            f"FROM {TABLE_VACUUM_CONFIGS} vc "
            f"JOIN {TABLE_VACUUM_TYPE_DEFS} vtd ON vc.type_name = vtd.type_name "
            f"WHERE vc.enabled = 1"
        )
        return [dict(row) for row in cursor.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()

def _get_next_vacuum_seq(db_path: str, vacuum_id: str) -> int:
    """获取该机器人的下一个坐标顺序号。"""
    conn = open_db(db_path, timeout=30)
    try:
        row = conn.execute(
            f"SELECT COALESCE(MAX(seq), 0) FROM {TABLE_VACUUM_HISTORY} WHERE vacuum_id = ?",
            (vacuum_id,),
        ).fetchone()
        return (row[0] or 0) + 1
    finally:
        conn.close()

def _ensure_vacuum_history_columns(db_path: str, field_mapping: dict) -> None:
    """确保 vacuum_history 表包含 field_mapping 中指定的额外列。"""
    if not field_mapping:
        return
    conn = open_db(db_path, timeout=30)
    try:
        existing = [row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_VACUUM_HISTORY})")]
        for col_name, col_info in field_mapping.items():
            if col_name not in existing:
                col_type = col_info.get("col_type", "REAL")
                conn.execute(
                    f"ALTER TABLE {TABLE_VACUUM_HISTORY} ADD COLUMN {col_name} {col_type}"
                )
        conn.commit()
    finally:
        conn.close()

def _write_vacuum_record(db_path: str, vacuum_id: str, entity_id: str,
                         dt_str: str, seq: int, pos_x: float, pos_y: float,
                         pos_a: float, state: str, extra_values: dict) -> None:
    """写入一条扫地机器人位置记录。"""
    conn = open_db(db_path, timeout=30)
    try:
        _ensure_vacuum_history_columns(db_path, extra_values)
        field_mapping_for_cols = {k: v for k, v in extra_values.items() if k}
        if field_mapping_for_cols:
            columns = ["vacuum_id", "entity_id", "datetime", "seq", "pos_x", "pos_y", "pos_a", "state"] + list(field_mapping_for_cols.keys())
            placeholders = ("?, " * len(columns)).rstrip(", ")
            values = [vacuum_id, entity_id, dt_str, seq, pos_x, pos_y, pos_a, state] + list(field_mapping_for_cols.values())
            conn.execute(
                f"INSERT INTO {TABLE_VACUUM_HISTORY} ({', '.join(columns)}) VALUES ({placeholders})",
                values,
            )
        else:
            conn.execute(
                f"INSERT INTO {TABLE_VACUUM_HISTORY} "
                f"(vacuum_id, entity_id, datetime, seq, pos_x, pos_y, pos_a, state) "
                f"VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (vacuum_id, entity_id, dt_str, seq, pos_x, pos_y, pos_a, state),
            )
        conn.commit()
    finally:
        conn.close()

async def _async_vacuum_state_changed(hass: HomeAssistant, db_path: str, event: Event) -> None:
    """扫地机器人 state_changed 事件处理：坐标变化时采集多实体快照。"""
    new_state = event.data.get("new_state")
    if not new_state:
        return

    entity_id = new_state.entity_id
    tz = _get_timezone(hass)

    try:
        vacuum_configs = await hass.async_add_executor_job(_get_vacuum_configs, db_path)
    except Exception:
        return

    for cfg in vacuum_configs:
        if cfg["trigger_entity_id"] != entity_id:
            continue

        # 检查状态是否在工作状态中
        working_states_raw = cfg.get("working_states", "cleaning")
        working_states = set(s.strip().lower() for s in working_states_raw.split(",") if s.strip())
        if new_state.state.lower() not in working_states:
            return

        # 从 attributes 中提取坐标
        position_path = cfg.get("position_path", "vacuum_position")
        attrs = new_state.attributes or {}
        pos = _extract_nested_value(attrs, position_path) if position_path else None
        if not isinstance(pos, dict):
            return

        pos_x = pos.get("x")
        pos_y = pos.get("y")
        pos_a = pos.get("a")
        if pos_x is None or pos_y is None:
            return

        # 去重：和最近一条坐标对比
        try:
            last_pos = await hass.async_add_executor_job(
                lambda: _get_last_vacuum_position(db_path, cfg["vacuum_id"])
            )
        except Exception:
            last_pos = None
        if last_pos and last_pos.get("pos_x") == pos_x and last_pos.get("pos_y") == pos_y:
            return

        dt_str = _get_local_now_str(tz)
        seq = await hass.async_add_executor_job(_get_next_vacuum_seq, db_path, cfg["vacuum_id"])

        # 读取额外数据源
        extra_values = {}
        field_mapping_raw = cfg.get("field_mapping", "{}")
        if isinstance(field_mapping_raw, str):
            try:
                field_mapping = json.loads(field_mapping_raw)
            except Exception:
                field_mapping = {}
        else:
            field_mapping = field_mapping_raw

        for col_name, col_info in field_mapping.items():
            src_entity = col_info.get("source_entity", "")
            src_path = col_info.get("source_path", "state")
            if not src_entity:
                continue
            src_state = hass.states.get(src_entity)
            if not src_state:
                continue
            if src_path == "state":
                raw_val = src_state.state
            else:
                raw_val = _extract_nested_value(src_state.attributes, src_path) if src_state.attributes else None
            # 类型转换
            col_type = col_info.get("col_type", "TEXT")
            try:
                if col_type in ("REAL", "INTEGER"):
                    extra_values[col_name] = float(raw_val) if raw_val is not None else None
                else:
                    extra_values[col_name] = str(raw_val) if raw_val is not None else None
            except (ValueError, TypeError):
                extra_values[col_name] = None

        await hass.async_add_executor_job(
            _write_vacuum_record, db_path,
            cfg["vacuum_id"], entity_id, dt_str, seq,
            pos_x, pos_y, pos_a, new_state.state,
            extra_values,
        )

def _get_last_vacuum_position(db_path: str, vacuum_id: str) -> dict | None:
    """获取指定真空机器人最近一条位置记录。"""
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            f"SELECT pos_x, pos_y FROM {TABLE_VACUUM_HISTORY} "
            f"WHERE vacuum_id = ? ORDER BY seq DESC LIMIT 1",
            (vacuum_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()
