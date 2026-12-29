"""设备类采集引擎（前台“设备类”）。

职责：开关状态判定规则、控制来源盖章、开/关机记录写入、功率/电量（now_kwh）、
今日未关闭记录修正、本地 pending JSON 缓存、午夜拆分。
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant

from ...const import (
    CATEGORY_DEVICE,
    DOMAIN,
    PENDING_JSON_FILENAME,
    SOURCE_PRIORITY,
    SOURCE_TYPE_CARD,
    SOURCE_TYPE_EXTERNAL,
    TABLE_DEVICE_HISTORY,
    TABLE_ENTITY_CONFIGS,
    TABLE_REPORT_ENTITIES,
    TABLE_USER_ACTIONS,
)
from ...core.utils import source_registry as _source_registry
from ...core.utils.db_util import open_db, retry_on_locked
from ...core.utils.logger import get_logger
from ...core.utils.time_utils import (
    _get_local_now,
    _get_local_now_str,
    _utc_to_local_str,
    _get_timezone,
)
from ..entity_config.service import _get_entity_domain, _get_entity_info

_LOGGER = logging.getLogger(__name__)


# =========================================================================== #
_ON_STATES = {
    "climate": {"auto", "cool", "dry", "heat", "fan_only"},
    "cover": {"open"},
    "device_tracker": {"home"},
}
_OFF_STATES = {
    "climate": {"off"},
    "cover": {"closed"},
    "device_tracker": {"not_home"},
}




def _is_on_state(entity_id: str, state: str, info: dict | None = None) -> bool:
    """判定是否 on。优先用实体配置里自定义的 on_values（多值），否则按域默认。"""
    if info:
        from .device_ui_config import decode_values
        custom = decode_values(info.get("on_values"))
        if custom:
            return str(state).strip().lower() in custom
    domain = _get_entity_domain(entity_id)
    on_set = _ON_STATES.get(domain)
    if on_set:
        return state.lower() in on_set
    return state.lower() == "on"


def _is_off_state(entity_id: str, state: str, info: dict | None = None) -> bool:
    """判定是否 off。优先用实体配置里自定义的 off_values（多值），否则按域默认。"""
    if info:
        from .device_ui_config import decode_values
        custom = decode_values(info.get("off_values"))
        if custom:
            return str(state).strip().lower() in custom
    domain = _get_entity_domain(entity_id)
    off_set = _OFF_STATES.get(domain)
    if off_set:
        return state.lower() in off_set
    return state.lower() == "off"


def _lookup_report_entity_icon(conn: sqlite3.Connection, entity_id: str) -> str:
    """从 report_entities 查询该实体最新上报的 icon（无记录则返回空串）。

    device_history 新增记录时调用：取 report_entities 中 entity_id 相同、
    id 最大（最新上报）的一条，原样返回其 icon（可能为空串）。
    """
    try:
        row = conn.execute(
            f"SELECT icon FROM {TABLE_REPORT_ENTITIES} "
            f"WHERE entity_id = ? ORDER BY id DESC LIMIT 1",
            (entity_id,),
        ).fetchone()
        return (row[0] or "") if row else ""
    except Exception:
        return ""


# =========================================================================== #
def _source_priority(value: str) -> int:
    """来源优先级（未知值按 0 处理）。"""
    try:
        return SOURCE_PRIORITY.get(value or "", 0)
    except Exception:
        return 0


def _recent_card_source(conn, entity_id: str, when: str, side: str) -> dict | None:
    """反查最近 ±8 秒的 user_actions，补"操作先到、状态变化后到"的竞态。

    只在引擎队列与 HA context 都未命中时调用；查表走 idx_user_actions_eid，
    单次最多扫几十行。返回 {"type":"card","id":user_actions.id,"name":...} 或 None。
    """
    try:
        want = "off→on" if side == "on" else "on→off"
        dt = datetime.strptime(when, "%Y-%m-%d %H:%M:%S")
        lo = (dt - timedelta(seconds=8)).strftime("%Y-%m-%d %H:%M:%S")
        hi = (dt + timedelta(seconds=8)).strftime("%Y-%m-%d %H:%M:%S")
        rows = conn.execute(
            f"SELECT id, user_name, action, state_log, ts_text, action_snapshot "
            f"FROM {TABLE_USER_ACTIONS} "
            f"WHERE entity_id = ? AND ts_text BETWEEN ? AND ? ORDER BY ts_text DESC LIMIT 20",
            (entity_id, lo, hi),
        ).fetchall()
        best = None
        for row in rows:
            r_id, r_user, r_action, r_log, r_ts, r_snap = row[:6]
            normalized = (r_log or "").replace("->", "→").replace(" ", "").lower()
            if normalized and normalized != want:
                continue
            diff = abs((datetime.strptime(r_ts, "%Y-%m-%d %H:%M:%S") - dt).total_seconds()) if r_ts else 99
            if best is None or diff < best[0]:
                name = " · ".join(x for x in ((r_user or "").strip(), (r_action or "").strip()) if x) or "卡片操作"
                best = (diff, {
                    "type": SOURCE_TYPE_CARD, "id": str(r_id), "name": name,
                    "_user": (r_user or "").strip(), "_snap": (r_snap or "").strip(),
                })
        return best[1] if best else None
    except Exception:
        return None


def _stamp_device_source(
    conn, record_id: int | None, side: str, entity_id: str, when: str,
    ha_context_id: str = "",
) -> None:
    """给 device_history 的一行盖上控制来源（旁路，任何异常都吞掉）。

    来源判定（优先级：hds_automation / ha_automation / timer > card > external > 空）：
      · 引擎登记队列命中（本集成自动化/定时器在动作执行前 push 过）→ 写 hds_automation / timer
      · 队列未命中但 HA context 命中（原生自动化 automation_triggered 登记过）
        → 写 ha_automation，source_id = automation.<slug>
      · 都没有 → 写 external 占位，稍后由 user_actions 异步回填覆盖成 card
      · 已存在更高优先级来源（如跨天继承）→ 不覆盖

    @param side 'on' | 'off'
    @param when on_time / off_time（本地时间字符串，用于和登记条目做 ±2 秒匹配）
    @param ha_context_id 新状态对象的 context.id（HA 原生自动化归因用）
    """
    if record_id is None:
        return
    try:
        prefix = "on" if side == "on" else "off"
        hit = _source_registry.consume(entity_id, when)
        if not (hit and hit.get("type")) and ha_context_id:
            hit = _source_registry.lookup_context(ha_context_id)

        # 竞态补偿：卡片操作记录先入库、设备状态变化稍晚到（慢设备可达数秒）时，
        # 正常回填链路找不到会话行。这里在写会话行时反查最近 ±8 秒的 user_actions，
        # 同实体 + 方向一致（off→on / on→off）就按 card 盖章。
        if not (hit and hit.get("type")):
            card_hit = _recent_card_source(conn, entity_id, when, side)
            if card_hit:
                hit = card_hit

        if hit and hit.get("type"):
            stype = hit.get("type")
            sid = hit.get("id") or ""
            sname = hit.get("name") or ""
        else:
            stype = SOURCE_TYPE_EXTERNAL
            sid = ""
            sname = ""

        # 高优先级不被低优先级覆盖（跨天续接继承来源后尤其重要）
        row = conn.execute(
            f"SELECT {prefix}_source_type FROM {TABLE_DEVICE_HISTORY} WHERE id = ?",
            (record_id,),
        ).fetchone()
        current = (row[0] if row else "") or ""
        if _source_priority(current) > _source_priority(stype):
            return

        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} "
            f"SET {prefix}_source_type = ?, {prefix}_source_id = ?, {prefix}_source_name = ? "
            f"WHERE id = ?",
            (stype, sid, sname, record_id),
        )
        # 竞态补偿命中时，用户/快照也一并补上（正常回填链路此时已跑过但找不到会话行）
        if stype == SOURCE_TYPE_CARD and hit.get("_user"):
            conn.execute(
                f"UPDATE {TABLE_DEVICE_HISTORY} SET {prefix}_user = ? WHERE id = ?",
                (hit["_user"], record_id),
            )
        if stype == SOURCE_TYPE_CARD and hit.get("_snap"):
            conn.execute(
                f"UPDATE {TABLE_DEVICE_HISTORY} SET {prefix}_snapshot = ? WHERE id = ?",
                (hit["_snap"], record_id),
            )
    except Exception as exc:
        _LOGGER.debug("__init__.py:1698 忽略异常: %s", exc)


# =========================================================================== #
#  设备类：开机 → 插入新记录                                                     #
# =========================================================================== #
def _insert_device_on_record(
    db_path: str, entity_id: str, name: str, on_time: str, on_power: float | None,
    room: str = "", pending_json_path: str = "", state_attr: str = "",
    ha_context_id: str = "", on_entity_state: str = "",
    device_type: str = "", device_subtype: str = "", device_icon: str = "",
) -> int | None:
    """写入开机记录，返回新记录 id。若 pending_json_path 非空则同步写入 JSON。"""
    # 毫秒防护：截断可能的毫秒后缀
    if len(on_time) > 19:
        on_time = on_time[:19]
    if on_power is not None:
        on_power = round(on_power, 2)
    record_id: int | None = None
    conn = open_db(db_path, timeout=30)
    try:
        conn.execute(
            f"INSERT INTO {TABLE_DEVICE_HISTORY} "
            "(entity_id, name, on_time, off_time, on_power, off_power, energy_consumed, "
            "duration, room, on_entity_state, device_type, device_subtype, device_icon) "
            "VALUES (?, ?, ?, '', ?, NULL, NULL, NULL, ?, ?, ?, ?, ?)",
            (entity_id, name, on_time, on_power, room, str(on_entity_state or ""),
             str(device_type or ""), str(device_subtype or ""), str(device_icon or "")),
        )
        record_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # 控制来源：自动化/定时器执行前登记过 → 命中；否则记 external 占位
        _stamp_device_source(conn, record_id, "on", entity_id, on_time, ha_context_id)

        # 开机时写入初始 state_attr（兼容旧版设备无此字段则静默失败）
        if state_attr:
            try:
                conn.execute(
                    f"UPDATE {TABLE_DEVICE_HISTORY} SET state_attr = ? WHERE id = ?",
                    (state_attr, record_id),
                )
            except Exception as exc:
                _LOGGER.debug("__init__.py:1736 忽略异常: %s", exc)

        # 新增记录时同步 icon：从 report_entities 取该实体上报的 icon
        icon = _lookup_report_entity_icon(conn, entity_id)
        if icon:
            try:
                conn.execute(
                    f"UPDATE {TABLE_DEVICE_HISTORY} SET icon = ? WHERE id = ?",
                    (icon, record_id),
                )
            except Exception as exc:
                _LOGGER.debug("__init__.py:1747 忽略异常: %s", exc)

        conn.commit()
        local_logger = get_logger()
        if local_logger:
            local_logger.debug(
                "[device] 开机记录已写入 entity_id=%s name=%s on_time=%s on_power=%s room=%s",
                entity_id, name, on_time, on_power or "N/A", room or "N/A",
            )
    except Exception as exc:
        local_logger = get_logger()
        if local_logger:
            local_logger.error("[device] 写入开机记录失败 entity_id=%s: %s", entity_id, exc)
    finally:
        conn.close()

    # 同步写入 pending JSON
    if record_id is not None and pending_json_path:
        try:
            _pending_json_add(pending_json_path, entity_id, record_id, on_time, on_power, room)
        except Exception as exc:
            _LOGGER.debug("__init__.py:1768 忽略异常: %s", exc)

    return record_id


def _apply_source_values(
    hass: HomeAssistant, db_path: str, record_id: int, source_entity: str,
    attr_path: str, state_col: str, want_state: bool,
) -> None:
    """从「来源实体」取值，回填到刚写入的开关机记录。

    · state_col：`on_entity_state` / `off_entity_state`（写哪个列）；空 = 只写 state_attr
    · want_state：是否回填状态值
    · attr_path：非空时回填属性快照 → **追加**到 state_attr 的 JSON 数组
      （开机一条、关机一条，与 climate 的追加语义一致）
    """
    if not source_entity:
        return
    try:
        st = hass.states.get(source_entity)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[device] 读来源实体失败 %s: %s", source_entity, exc)
        return
    if st is None:
        _LOGGER.debug("[device] 来源实体不存在：%s", source_entity)
        return
    sets: list[str] = []
    args: list[Any] = []
    if want_state and state_col:
        sets.append(f"{state_col} = ?")
        args.append(str(st.state))
    if attr_path:
        from .device_ui_config import extract_attr_path
        snap = extract_attr_path(dict(st.attributes or {}), attr_path, st.state)
        if snap:
            # ★ 覆盖语义（与空调的追加不同）：后写的直接覆盖先写的
            sets.append("state_attr = ?")
            args.append(f"[{snap}]")
    if not sets:
        return
    try:
        conn = open_db(db_path, timeout=30)
        try:
            conn.execute(
                f"UPDATE {TABLE_DEVICE_HISTORY} SET {', '.join(sets)} WHERE id = ?",
                (*args, record_id),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        _LOGGER.debug("[device] 回填来源实体失败 record_id=%s: %s", record_id, exc)


def _insert_device_change_record(
    db_path: str, entity_id: str, name: str, ts: str, power: float | None,
    room: str = "", state_attr: str = "", entity_state: str = "",
    device_type: str = "", device_subtype: str = "", device_icon: str = "",
) -> int | None:
    """状态变化即开关：on_time = off_time = 同一时刻，写一条完整会话。

    实体值：on/off 两列写同一个值（这一条记录里开与关发生在同一时刻）。
    """
    if len(ts) > 19:
        ts = ts[:19]
    if power is not None:
        power = round(power, 2)
    conn = open_db(db_path, timeout=30)
    try:
        cur = conn.execute(
            f"INSERT INTO {TABLE_DEVICE_HISTORY} "
            "(entity_id, name, on_time, off_time, on_power, off_power, energy_consumed, duration, "
            "room, state_attr, on_entity_state, off_entity_state, device_type, device_subtype, device_icon) "
            "VALUES (?, ?, ?, ?, ?, ?, NULL, 0, ?, ?, ?, ?, ?, ?, ?)",
            (entity_id, name, ts, ts, power, power, room, state_attr,
             str(entity_state or ""), str(entity_state or ""),
             str(device_type or ""), str(device_subtype or ""), str(device_icon or "")),
        )
        rid = int(cur.lastrowid)
        conn.commit()
        return rid
    finally:
        conn.close()


# =========================================================================== #
#  设备类：关机 → 更新最新未关闭记录                                              #
# =========================================================================== #
@retry_on_locked(attempts=3, delay=0.2)
def _update_device_off_record(
    db_path: str, entity_id: str, off_time: str, off_power: float | None,
    pending_json_path: str = "", ha_context_id: str = "",
    off_entity_state: str = "",
) -> int | None:
    # 毫秒防护：截断可能的毫秒后缀
    if len(off_time) > 19:
        off_time = off_time[:19]
    if off_power is not None:
        off_power = round(off_power, 2)
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT id, on_time, on_power, now_kwh, energy_consumed FROM {TABLE_DEVICE_HISTORY} "
            f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL) "
            f"ORDER BY id DESC LIMIT 1",
            (entity_id,),
        )
        row = cursor.fetchone()
        if not row:
            local_logger = get_logger()
            if local_logger:
                local_logger.warning("[device] 未找到未关闭记录 entity_id=%s", entity_id)
            return

        record_id = row["id"]
        on_time = row["on_time"]
        on_power = row["on_power"]
        now_kwh = row["now_kwh"]
        existing_energy = row["energy_consumed"]

        # ★ 如果关机时没有捕获 off_power，用 now_kwh 回退（每分钟更新，误差可接受）
        if off_power is None and now_kwh is not None:
            off_power = round(now_kwh, 2)

        # 毫秒防护：截断 on_time 中的毫秒
        if len(on_time) > 19:
            on_time = on_time[:19]

        energy_consumed = None
        if existing_energy is not None:
            # 固定功率设备：每分钟已写入 energy_consumed，直接保留
            energy_consumed = existing_energy
        elif on_power is not None and off_power is not None:
            energy_consumed = round(off_power - on_power, 2)

        duration = None
        try:
            fmt = "%Y-%m-%d %H:%M:%S"
            dt_on = datetime.strptime(on_time, fmt)
            dt_off = datetime.strptime(off_time, fmt)
            duration = round((dt_off - dt_on).total_seconds(), 0)
        except Exception as exc:
            local_logger = get_logger()
            if local_logger:
                local_logger.warning("[device] 计算时长失败 entity_id=%s: %s", entity_id, exc)

        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} "
            f"SET off_time = ?, off_power = ?, energy_consumed = ?, duration = ?, now_kwh = NULL "
            + (", off_entity_state = ?" if off_entity_state else "") +
            " WHERE id = ?",
            (off_time, off_power, energy_consumed, duration, off_entity_state, record_id)
            if off_entity_state else
            (off_time, off_power, energy_consumed, duration, record_id),
        )
        # 控制来源（关闭侧）：命中队列 → automation/timer；HA context → ha_automation；否则 external
        _stamp_device_source(conn, record_id, "off", entity_id, off_time, ha_context_id)
        conn.commit()
        local_logger = get_logger()
        if local_logger:
            local_logger.debug(
                "[device] 关机记录已更新 entity_id=%s record_id=%d "
                "on_time=%s off_time=%s on_power=%s off_power=%s energy=%.2fWh duration=%.0fs",
                entity_id, record_id, on_time, off_time,
                on_power or "N/A", off_power or "N/A",
                energy_consumed or 0, duration or 0,
            )
    except Exception as exc:
        local_logger = get_logger()
        if local_logger:
            local_logger.error("[device] 更新关机记录失败 entity_id=%s: %s", entity_id, exc)

    finally:
        conn.close()

    # 同步删除 pending JSON
    if pending_json_path:
        try:
            _pending_json_remove(pending_json_path, entity_id)
        except Exception as exc:
            _LOGGER.debug("__init__.py:1865 忽略异常: %s", exc)

    return record_id if 'record_id' in locals() else None


# =========================================================================== #
#  从实体属性中提取电表读数                                                       #
# =========================================================================== #
def _extract_power_reading(state_obj) -> float | None:
    try:
        val = state_obj.state
        if val not in ("unavailable", "unknown", None, "on", "off",
                        "open", "closed", "auto", "cool", "dry", "heat", "fan_only"):
            return float(val)
    except (ValueError, TypeError, AttributeError) as exc:
        _LOGGER.debug("__init__.py:1878 忽略异常: %s", exc)

    attrs = getattr(state_obj, "attributes", {}) or {}
    for key in ("power", "current_power", "energy", "meter_reading",
                "energy_consumed", "today_energy", "total_energy"):
        val = attrs.get(key)
        if val is not None:
            try:
                return float(val)
            except (ValueError, TypeError):
                continue
    return None


# =========================================================================== #
#  空调状态提取 & 写入 state_attr                                              #
# =========================================================================== #
def _extract_climate_state_attr(state_obj, now_str: str) -> str:
    """从气候实体提取当前状态，返回 JSON entry 字符串。

    temp 记录目标温度（用户设定值），cur_temp 记录当前室温。
    返回格式: {"t":"2026-06-15 13:00:00","state":"cool","temp":26.0,"cur_temp":25.5,"fan":"auto","preset":"eco","swing":"off"}
    state 为实体的主状态值（hvac_mode: cool/heat/auto/dry/fan_only/off）。
    """
    # 实体的 state 就是 HVAC 模式（cool/heat/auto/dry/fan_only/off）
    state_val = state_obj.state if state_obj else ""
    attrs = state_obj.attributes if state_obj else {}

    temp = attrs.get("temperature")  # 目标温度（用户设定值）
    if temp is not None:
        try:
            temp = round(float(temp), 1)
        except (ValueError, TypeError):
            temp = None

    # 当前室温，没有此属性时用 "--" 占位
    cur_temp = attrs.get("current_temperature")
    if cur_temp is not None:
        try:
            cur_temp = round(float(cur_temp), 1)
        except (ValueError, TypeError):
            cur_temp = "--"
    else:
        cur_temp = "--"

    fan = attrs.get("fan_mode", "")
    preset = attrs.get("preset_mode", "")
    swing = attrs.get("swing_mode", "")

    entry = {
        "t": now_str[:19],
        "state": state_val,
        "temp": temp,
        "cur_temp": cur_temp,
        "fan": fan or "",
        "preset": preset or "",
        "swing": swing or "",
    }
    return json.dumps(entry, ensure_ascii=False)


def _append_state_attr_to_record(db_path: str, entity_id: str, new_entry_json: str) -> None:
    """查出当前未关闭记录，将新的 entry 追加到 state_attr JSON 数组。

    ★ 去重：如果新 entry 的 state 和 temp 与最后一条都相同，跳过（仅真实变化才记录）。
    """
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT id, state_attr FROM {TABLE_DEVICE_HISTORY} "
            f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL) "
            f"ORDER BY id DESC LIMIT 1",
            (entity_id,),
        )
        row = cursor.fetchone()
        if not row:
            return

        record_id = row["id"]
        existing = row["state_attr"] or "[]"

        try:
            arr = json.loads(existing)
        except (json.JSONDecodeError, TypeError):
            arr = []

        new_entry = json.loads(new_entry_json)
        new_state = new_entry.get("state", "")
        new_temp = new_entry.get("temp")

        # 去重：state 和 temp 都与最后一条相同则跳过（兼容旧版存储的字符串条目）
        if arr:
            last = arr[-1]
            if isinstance(last, dict) and last.get("state", "") == new_state and last.get("temp") == new_temp:
                return

        arr.append(new_entry)

        new_state_attr = json.dumps(arr, ensure_ascii=False)
        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} SET state_attr = ? WHERE id = ?",
            (new_state_attr, record_id),
        )
        conn.commit()
    finally:
        conn.close()


# =========================================================================== #
#  设备类 now_kwh：每分钟轮询辅助函数                                            #
# =========================================================================== #
def _get_device_kwh_entities(db_path: str) -> list[dict]:
    """获取所有启用的、配了用电量配置的设备类实体。

    用电量配置三选一（互斥）：
      · power_rating     固定功率(W)      → 按 on_time 时长积分
      · power_live_entity 实时功率实体(W) → 每分钟读瞬时功率积分
      · power_entity     累计用电量实体(kWh) → 读累计表，关机差值算用量
    """
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT entity_id, power_entity, power_rating, power_live_entity "
            f"FROM {TABLE_ENTITY_CONFIGS} "
            f"WHERE enabled = 1 AND category = '{CATEGORY_DEVICE}' "
            f"AND (power_entity != '' OR power_rating > 0 OR power_live_entity != '')"
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def _update_device_now_kwh(db_path: str, entity_id: str, value: float) -> None:
    """更新当前未关闭记录的 now_kwh。"""
    conn = open_db(db_path, timeout=30)
    try:
        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} SET now_kwh = ? "
            f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL)",
            (round(value, 3), entity_id),
        )
        conn.commit()
    finally:
        conn.close()


def _update_device_energy_increment(db_path: str, entity_id: str, delta_kwh: float) -> None:
    """实时功率设备：把本分钟累计的电量增量加到当前未关闭记录。

    累加在 now_kwh 上（它在这里表示「按瞬时功率积分出的累计电量」），
    同时同步 energy_consumed，关机时直接可用。
    """
    if delta_kwh <= 0:
        return
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            f"SELECT id, now_kwh FROM {TABLE_DEVICE_HISTORY} "
            f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL) "
            f"ORDER BY id DESC LIMIT 1",
            (entity_id,),
        ).fetchone()
        if not row:
            return
        base = float(row["now_kwh"] or 0.0)
        total = round(base + float(delta_kwh), 3)
        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} SET now_kwh = ?, energy_consumed = ? WHERE id = ?",
            (total, total, int(row["id"])),
        )
        conn.commit()
    finally:
        conn.close()


def _update_device_energy_consumed(db_path: str, entity_id: str, energy: float) -> None:
    """更新当前未关闭记录的 energy_consumed（固定功率设备每分钟计算）。"""
    conn = open_db(db_path, timeout=30)
    try:
        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} SET energy_consumed = ? "
            f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL)",
            (round(energy, 2), entity_id),
        )
        conn.commit()
    finally:
        conn.close()


def _apply_kwh_poll_batch(db_path: str, now_dt, actions: list[tuple]) -> None:
    """每分钟用电计量批量写入：一个连接、一次提交。

    actions: [("rating", entity_id, power_rating) | ("delta", entity_id, delta_kwh)
              | ("now", entity_id, value), ...]
    """
    if not actions:
        return
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        for kind, entity_id, value in actions:
            try:
                if kind == "rating":
                    row = conn.execute(
                        f"SELECT on_time FROM {TABLE_DEVICE_HISTORY} "
                        f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL) "
                        f"ORDER BY id DESC LIMIT 1",
                        (entity_id,),
                    ).fetchone()
                    if not row:
                        continue
                    on_time = str(row[0] or "")
                    if len(on_time) > 19:
                        on_time = on_time[:19]
                    try:
                        dt_on = datetime.strptime(on_time, "%Y-%m-%d %H:%M:%S")
                    except (ValueError, TypeError):
                        continue
                    elapsed_hours = (now_dt - dt_on).total_seconds() / 3600
                    if elapsed_hours < 0:
                        elapsed_hours = 0
                    energy = round(float(value) / 1000.0 * elapsed_hours, 2)
                    conn.execute(
                        f"UPDATE {TABLE_DEVICE_HISTORY} SET energy_consumed = ? "
                        f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL)",
                        (energy, entity_id),
                    )
                elif kind == "delta":
                    delta = float(value)
                    if delta <= 0:
                        continue
                    row = conn.execute(
                        f"SELECT id, now_kwh FROM {TABLE_DEVICE_HISTORY} "
                        f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL) "
                        f"ORDER BY id DESC LIMIT 1",
                        (entity_id,),
                    ).fetchone()
                    if not row:
                        continue
                    total = round(float(row["now_kwh"] or 0.0) + delta, 3)
                    conn.execute(
                        f"UPDATE {TABLE_DEVICE_HISTORY} SET now_kwh = ?, energy_consumed = ? "
                        f"WHERE id = ?",
                        (total, total, int(row["id"])),
                    )
                elif kind == "now":
                    conn.execute(
                        f"UPDATE {TABLE_DEVICE_HISTORY} SET now_kwh = ? "
                        f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL)",
                        (round(float(value), 3), entity_id),
                    )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("[device] kwh 批处理单项失败 %s %s: %s", kind, entity_id, exc)
        conn.commit()
    finally:
        conn.close()


async def _async_device_now_kwh_poll(hass: HomeAssistant, db_path: str, now=None) -> None:
    """每分钟执行：对配置了 power_entity 的设备更新 now_kwh，对固定功率设备更新 energy_consumed。"""
    info_cache = hass.data.get(DOMAIN, {}).get("entity_info_cache")
    if isinstance(info_cache, dict):
        # 复用实体配置内存缓存（配置保存 refresh_monitored 时重建），免每分钟查库
        entities = []
        for eid, info in info_cache.items():
            if not info.get("enabled") or str(info.get("category") or "") != CATEGORY_DEVICE:
                continue
            try:
                rating = float(info.get("power_rating", 0) or 0)
            except (TypeError, ValueError):
                rating = 0.0
            pe = str(info.get("power_entity") or "").strip()
            ple = str(info.get("power_live_entity") or "").strip()
            if pe or rating > 0 or ple:
                entities.append({
                    "entity_id": eid, "power_entity": pe,
                    "power_rating": rating, "power_live_entity": ple,
                })
    else:
        try:
            entities = await hass.async_add_executor_job(_get_device_kwh_entities, db_path)
        except Exception:
            return

    if not entities:
        return

    tz = _get_timezone(hass)
    now_dt = _get_local_now(tz)

    actions: list[tuple] = []
    for ent in entities:
        entity_id = ent["entity_id"]
        power_entity = ent.get("power_entity", "")
        try:
            power_rating = float(ent.get("power_rating", 0) or 0)
        except (TypeError, ValueError):
            power_rating = 0.0
        power_live_entity = ent.get("power_live_entity", "") or ""

        # ★ 用电量配置三选一（互斥，保存时已归一化；这里再兜一层，防止历史脏数据）
        #   优先级：固定功率 > 实时功率实体 > 累计用电量实体
        if power_rating > 0:
            actions.append(("rating", entity_id, power_rating))
        elif power_live_entity:
            # 实时功率实体：每分钟读瞬时功率 → 积分出累计电量
            p_state = hass.states.get(power_live_entity)
            if p_state and p_state.state not in ("unavailable", "unknown", None, ""):
                try:
                    watts = float(p_state.state)
                except (ValueError, TypeError):
                    watts = None
                if watts is not None and watts >= 0:
                    delta = round(watts / 1000.0 / 60.0, 4)
                    if delta > 0:
                        actions.append(("delta", entity_id, delta))
        elif power_entity:
            # 有传感器：读取传感器值 → 写 now_kwh（原逻辑）
            p_state = hass.states.get(power_entity)
            if not p_state or p_state.state in ("unavailable", "unknown", None, ""):
                continue
            try:
                value = float(p_state.state)
            except (ValueError, TypeError):
                continue
            actions.append(("now", entity_id, value))

    if actions:
        try:
            await hass.async_add_executor_job(_apply_kwh_poll_batch, db_path, now_dt, actions)
        except Exception as exc:
            _LOGGER.debug("[device] 用电计量批量更新异常 count=%d: %s", len(actions), exc)


# =========================================================================== #
#  午夜拆分：获取未关闭设备记录（含 power_entity 配置）                           #
# =========================================================================== #
def _get_unclosed_device_records(db_path: str) -> list[dict]:
    """获取所有未关闭的设备记录及其 power_entity 配置。"""
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT dh.id, dh.entity_id, dh.name, dh.on_time, dh.on_power, "
            f"  ec.power_entity, ec.room, dh.on_entity_state, "
            f"  COALESCE(NULLIF(dh.device_type, ''), ec.device_type, '') AS device_type, "
            f"  COALESCE(NULLIF(dh.device_subtype, ''), ec.device_subtype, '') AS device_subtype, "
            f"  COALESCE(NULLIF(dh.device_icon, ''), ec.device_icon, '') AS device_icon "
            f"FROM {TABLE_DEVICE_HISTORY} dh "
            f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
            f"WHERE dh.off_time = '' OR dh.off_time IS NULL"
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


# =========================================================================== #
#  今日数据修正：修正单条未关闭记录                                                  #
# =========================================================================== #
async def _async_correct_single_record(
    hass: HomeAssistant, db_path: str, entity_id: str,
    record_id: int, on_time: str, on_power: float | None,
    next_boundary: str, timezone_offset: int,
) -> None:
    """
    修正单条未关闭记录：通过 HA recorder 查询实际关机时间，
    更新 off_time / off_power / energy_consumed / duration。
    """
    local_logger = get_logger()
    fmt = "%Y-%m-%d %H:%M:%S"

    try:
        dt_on = datetime.strptime(on_time, fmt)
        dt_next = datetime.strptime(next_boundary, fmt)
    except ValueError:
        if local_logger:
            local_logger.warning(
                "[修正] 时间格式解析失败 entity_id=%s on_time=%s", entity_id, on_time,
            )
        return

    # 查询 HA recorder
    try:
        from homeassistant.components.recorder.history import state_changes_during_period
        from homeassistant.components.recorder import get_instance

        instance = get_instance(hass)
        if instance is None:
            if local_logger:
                local_logger.warning(
                    "[修正] recorder 不可用，跳过修正 entity_id=%s on_time=%s",
                    entity_id, on_time,
                )
            return

        start = dt_on - timedelta(seconds=30)
        end = dt_next + timedelta(seconds=30)

        changes = await instance.async_add_executor_job(
            state_changes_during_period, hass, start, end, entity_id,
        )
    except Exception:
        if local_logger:
            local_logger.exception(
                "[修正] 查询 recorder 异常 entity_id=%s on_time=%s", entity_id, on_time,
            )
        return

    states = changes.get(entity_id, [])
    if not states:
        if local_logger:
            local_logger.warning(
                "[修正] 未查询到历史状态 entity_id=%s [%s~%s]",
                entity_id, on_time, next_boundary,
            )
        return

    # 从后往前查找最后一个 off 状态
    off_state = None
    for s in reversed(states):
        if _is_off_state(entity_id, s.state):
            off_state = s
            break

    if off_state is None:
        if local_logger:
            local_logger.warning(
                "[修正] 未找到关机状态 entity_id=%s [%s~%s]",
                entity_id, on_time, next_boundary,
            )
        return

    # 转换 UTC last_changed 为本地时间
    corrected_off_time = _utc_to_local_str(off_state.last_changed, timezone_offset)

    # 计算 duration
    try:
        dt_off = datetime.strptime(corrected_off_time, fmt)
        duration = round((dt_off - dt_on).total_seconds(), 0)
        if duration <= 0:
            if local_logger:
                local_logger.warning(
                    "[修正] duration ≤ 0，跳过 entity_id=%s on_time=%s off_time=%s",
                    entity_id, on_time, corrected_off_time,
                )
            return
    except Exception as exc:
        if local_logger:
            local_logger.warning(
                "[修正] 计算时长失败 entity_id=%s: %s", entity_id, exc,
            )
        return

    # 从设备关机状态中提取功率（不存在就为 NULL）
    off_power = _extract_power_reading(off_state)

    # 计算能耗
    energy_consumed = None
    if on_power is not None and off_power is not None:
        energy_consumed = round(off_power - on_power, 2)

    # 更新数据库
    def _update():
        conn = open_db(db_path, timeout=30)
        try:
            conn.execute(
                f"UPDATE {TABLE_DEVICE_HISTORY} "
                f"SET off_time=?, off_power=?, energy_consumed=?, duration=? "
                f"WHERE id=?",
                (corrected_off_time, off_power, energy_consumed, duration, record_id),
            )
            conn.commit()
        finally:
            conn.close()

    try:
        await hass.async_add_executor_job(_update)
    except Exception as exc:
        if local_logger:
            local_logger.exception(
                "[修正] 更新数据库异常 entity_id=%s: %s", entity_id, exc,
            )
        return

    if local_logger:
        local_logger.info(
            "[修正] entity_id=%s on_time=%s 已修正: "
            "off_time=%s duration=%.0fs off_power=%s energy_consumed=%s",
            entity_id, on_time, corrected_off_time, duration or 0,
            off_power or "N/A", energy_consumed or "N/A",
        )


# =========================================================================== #
#  今日数据修正：批量修正同一实体的多条未关闭记录                                      #
# =========================================================================== #
async def _async_correct_unclosed(
    hass: HomeAssistant, db_path: str, entity_id: str,
    unclosed: list | list[tuple], timezone_offset: int,
) -> None:
    """
    修正同一实体的多条未关闭记录。保留最晚的一条，用其 on_time 作为前一条的修正边界；
    若只有一条，则用当前时间作为修正边界。
    """
    if not unclosed:
        return

    now_str = _get_local_now_str(timezone_offset)

    # 按 on_time 升序排列
    unclosed_sorted = sorted(unclosed, key=lambda r: r[1])

    for i, rec in enumerate(unclosed_sorted):
        # 用下一条的 on_time 或当前时间作为修正边界
        if i < len(unclosed_sorted) - 1:
            next_boundary = unclosed_sorted[i + 1][1]
        else:
            next_boundary = now_str

        rid, ron_time, ron_power, = rec[0], rec[1], rec[2]

        await _async_correct_single_record(
            hass, db_path, entity_id, rid, ron_time, ron_power,
            next_boundary, timezone_offset,
        )


# =========================================================================== #
#  今日数据修正：定时扫描今日未关闭记录异常                                           #
# =========================================================================== #
async def _async_correct_periodic_scan(hass: HomeAssistant, db_path: str) -> None:
    """定时扫描：检测今日数据中同一设备的多条未关闭记录，进行修正。"""
    tz = _get_timezone(hass)
    today_prefix = _get_local_now_str(tz)[:10]

    def _get_today_unclosed():
        conn = open_db(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                f"SELECT id, entity_id, on_time, on_power, room "
                f"FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE off_time = '' AND on_time LIKE ? || '%' "
                f"ORDER BY entity_id, on_time",
                (today_prefix,),
            )
            return [dict(r) for r in cursor.fetchall()]
        finally:
            conn.close()

    records = await hass.async_add_executor_job(_get_today_unclosed)
    if not records:
        return

    # 按 entity_id 分组
    grouped: dict[str, list] = {}
    for r in records:
        grouped.setdefault(r["entity_id"], []).append(r)

    for entity_id, recs in grouped.items():
        if len(recs) < 2:
            continue

        recs.sort(key=lambda r: r["on_time"])

        for i, rec in enumerate(recs[:-1]):
            next_on = recs[i + 1]["on_time"]
            await _async_correct_single_record(
                hass, db_path, entity_id,
                rec["id"], rec["on_time"], rec["on_power"],
                next_on, tz,
            )
# =========================================================================== #
def _read_current_power_value(hass: HomeAssistant, power_entity: str, entity_id: str) -> float | None:
    """读取当前电力值。优先从 power_entity 传感器读取，回退到设备自身属性。"""
    if power_entity:
        p_state = hass.states.get(power_entity)
        if p_state and p_state.state not in ("unavailable", "unknown", None):
            try:
                return round(float(p_state.state), 2)
            except (ValueError, TypeError) as exc:
                _LOGGER.debug("__init__.py:2347 忽略异常: %s", exc)

    state = hass.states.get(entity_id)
    if state:
        val = _extract_power_reading(state)
        if val is not None:
            return val

    return None


# =========================================================================== #
#  午夜拆分：从历史记录获取最近的电量值（回退方案）                                #
# =========================================================================== #
def _get_latest_power_from_history(conn: sqlite3.Connection, entity_id: str) -> float | None:
    """从 device_history 表中获取该实体最近的 off_power 或 on_power。"""
    cursor = conn.execute(
        f"SELECT off_power FROM {TABLE_DEVICE_HISTORY} "
        f"WHERE entity_id = ? AND off_power IS NOT NULL "
        f"ORDER BY id DESC LIMIT 1",
        (entity_id,),
    )
    row = cursor.fetchone()
    if row and row[0] is not None:
        return row[0]

    cursor = conn.execute(
        f"SELECT on_power FROM {TABLE_DEVICE_HISTORY} "
        f"WHERE entity_id = ? AND on_power IS NOT NULL "
        f"ORDER BY id DESC LIMIT 1",
        (entity_id,),
    )
    row = cursor.fetchone()
    if row and row[0] is not None:
        return row[0]

# =========================================================================== #
#  本地 JSON 缓存：防止关机事件丢失                                                #
# =========================================================================== #
def _get_pending_json_path(storage_dir: str) -> str:
    """返回 pending JSON 文件路径。"""
    return os.path.join(storage_dir, PENDING_JSON_FILENAME)


def _load_pending_json(json_path: str) -> dict:
    """读取 pending JSON，返回 {last_shutdown_time, pending: {entity_id: {...}}}。"""
    if not os.path.exists(json_path):
        return {"last_shutdown_time": "", "pending": {}}
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {"last_shutdown_time": "", "pending": {}}
        data.setdefault("last_shutdown_time", "")
        data.setdefault("pending", {})
        return data
    except Exception:
        return {"last_shutdown_time": "", "pending": {}}


def _save_pending_json(json_path: str, data: dict) -> None:
    """原子写入 pending JSON。"""
    try:
        tmp_path = json_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, json_path)
    except Exception as exc:
        local_logger = get_logger()
        if local_logger:
            local_logger.warning("[pending] 写入 JSON 失败: %s", exc)


def _pending_json_add(json_path: str, entity_id: str, record_id: int,
                       on_time: str, on_power: float | None, room: str) -> None:
    """向 pending JSON 添加一条待追踪记录，并更新 last_shutdown_time。"""
    data = _load_pending_json(json_path)
    data["pending"][entity_id] = {
        "record_id": record_id,
        "on_time": on_time,
        "on_power": on_power,
        "room": room,
    }
    # 使用 UTC 时间，避免时区不一致问题
    data["last_shutdown_time"] = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    _save_pending_json(json_path, data)


def _pending_json_remove(json_path: str, entity_id: str) -> None:
    """从 pending JSON 中删除一条记录。"""
    data = _load_pending_json(json_path)
    if entity_id in data["pending"]:
        del data["pending"][entity_id]
        _save_pending_json(json_path, data)


def _pending_json_update(json_path: str, entity_id: str, record_id: int,
                          on_time: str, on_power: float | None, room: str) -> None:
    """更新 pending JSON 中某条记录（午夜拆分后 record_id/on_time 变化时调用）。"""
    data = _load_pending_json(json_path)
    if entity_id in data["pending"]:
        data["pending"][entity_id] = {
            "record_id": record_id,
            "on_time": on_time,
            "on_power": on_power,
            "room": room,
        }
        _save_pending_json(json_path, data)
    else:
        # JSON 中没有（可能之前丢失），补上
        _pending_json_add(json_path, entity_id, record_id, on_time, on_power, room)


# =========================================================================== #
#  午夜拆分：执行数据库拆分操作（阻塞函数）                                       #
# =========================================================================== #
def _do_midnight_splits(db_path: str, items: list[dict], off_time_str: str,
                        on_time_str: str, pending_json_path: str = "") -> None:
    """对未关闭的设备记录执行午夜拆分。

    items 中每条包含: id, entity_id, name, on_time, on_power, current_power, is_on
    off_time_str: 前一天 23:59:59
    on_time_str: 当天 00:00:00
    """
    today_date = on_time_str[:10]  # YYYY-MM-DD
    local_logger = get_logger()
    conn = open_db(db_path, timeout=30)
    try:
        # ── 方案五：清理同实体重复的未关闭记录（只保留 id 最大的，其余直接关闭） ──
        entity_max_id: dict[str, int] = {}
        for item in items:
            eid = item["entity_id"]
            rid = item["id"]
            if eid not in entity_max_id or rid > entity_max_id[eid]:
                entity_max_id[eid] = rid

        duplicate_close_count = 0
        for item in items:
            eid = item["entity_id"]
            rid = item["id"]
            if rid != entity_max_id[eid]:
                # 这是重复的未关闭记录，直接关闭
                current_power = item.get("current_power")
                if current_power is not None:
                    current_power = round(current_power, 2)
                # Bug B 修复：如果 on_time 在 off_time_str 之后，用 on_time 作为 off_time（零时长）
                dup_on_time = item["on_time"]
                if len(dup_on_time) > 19:
                    dup_on_time = dup_on_time[:19]
                dup_off_time = off_time_str
                if dup_on_time > off_time_str:
                    dup_off_time = dup_on_time  # on_time 比 off_time 晚，用 on_time
                conn.execute(
                    f"UPDATE {TABLE_DEVICE_HISTORY} "
                    f"SET off_time = ?, off_power = ?, cross_day = 1 "
                    f"WHERE id = ?",
                    (dup_off_time, current_power, rid),
                )
                duplicate_close_count += 1
                if local_logger:
                    local_logger.info(
                        "[midnight] 清理重复记录 entity_id=%s record_id=%d off_time=%s",
                        eid, rid, dup_off_time,
                    )
                # Bug A 修复：不从 JSON 移除，主循环会处理存活的记录

        if duplicate_close_count and local_logger:
            local_logger.info(
                "[midnight] 清理重复未关闭记录 %d 条", duplicate_close_count,
            )

        # ── 主拆分逻辑 ──
        for item in items:
            record_id = item["id"]
            entity_id = item["entity_id"]
            name = item["name"]
            on_power = item["on_power"]
            current_power = item["current_power"]
            is_on = item.get("is_on", True)
            room = item.get("room", "") or ""

            # 跳过已处理的重复记录
            if record_id != entity_max_id.get(entity_id):
                continue

            # 仅拆分 on_time 在今天之前的记录
            raw_on_time = item["on_time"]
            # 毫秒防护：截断毫秒后缀
            if len(raw_on_time) > 19:
                raw_on_time = raw_on_time[:19]
            on_time_date = raw_on_time[:10]
            if on_time_date >= today_date:
                # 记录是今天的，不需要拆分，但需要确保 JSON 指向这条存活的记录
                if pending_json_path:
                    try:
                        _pending_json_update(pending_json_path, entity_id, record_id,
                                             raw_on_time, on_power, room)
                    except Exception as exc:
                        _LOGGER.debug("__init__.py:2545 忽略异常: %s", exc)
                continue

            # 确认记录仍然未关闭（防止竞态）
            cursor = conn.execute(
                f"SELECT off_time FROM {TABLE_DEVICE_HISTORY} WHERE id = ?",
                (record_id,),
            )
            row = cursor.fetchone()
            if not row or row[0]:
                continue

            # 如果 current_power 仍为空，回退到历史记录
            if current_power is None:
                current_power = _get_latest_power_from_history(conn, entity_id)
            if current_power is not None:
                current_power = round(current_power, 2)

            # 计算旧记录的 energy_consumed 和 duration
            energy_consumed = None
            if on_power is not None and current_power is not None:
                energy_consumed = round(current_power - on_power, 2)

            duration = None
            try:
                fmt = "%Y-%m-%d %H:%M:%S"
                dt_on = datetime.strptime(raw_on_time, fmt)
                dt_off = datetime.strptime(off_time_str, fmt)
                duration = round((dt_off - dt_on).total_seconds(), 0)
            except Exception as exc:
                if local_logger:
                    local_logger.warning("[midnight] 计算时长失败 entity_id=%s: %s", entity_id, exc)

            # 更新旧记录：off_time=前一天23:59:59, cross_day=1
            conn.execute(
                f"UPDATE {TABLE_DEVICE_HISTORY} "
                f"SET off_time = ?, off_power = ?, energy_consumed = ?, duration = ?, cross_day = 1 "
                f"WHERE id = ?",
                (off_time_str, current_power, energy_consumed, duration, record_id),
            )

            # ── 方案二：设备已关机则不创建续接记录 ──
            if not is_on:
                if local_logger:
                    local_logger.info(
                        "[midnight] 设备已关机不续接 entity_id=%s record_id=%d "
                        "on_time=%s off_time=%s off_power=%s cross_day=1",
                        entity_id, record_id, raw_on_time, off_time_str, current_power,
                    )
                # 从 JSON 中移除
                if pending_json_path:
                    try:
                        _pending_json_remove(pending_json_path, entity_id)
                    except Exception as exc:
                        _LOGGER.debug("__init__.py:2599 忽略异常: %s", exc)
                continue

            # ── 方案三：同实体同日防重复续接 ──
            existing_row = conn.execute(
                f"SELECT id FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE entity_id = ? AND on_time = ? AND (off_time = '' OR off_time IS NULL) "
                f"ORDER BY id DESC LIMIT 1",
                (entity_id, on_time_str),
            ).fetchone()
            if existing_row:
                if local_logger:
                    local_logger.info(
                        "[midnight] 跳过重复续接 entity_id=%s on_time=%s 已存在未关闭记录 id=%d",
                        entity_id, on_time_str, existing_row[0],
                    )
                # 更新 JSON 指向已有记录
                if pending_json_path:
                    try:
                        _pending_json_update(pending_json_path, entity_id, existing_row[0],
                                             on_time_str, current_power, room)
                    except Exception as exc:
                        _LOGGER.debug("__init__.py:2621 忽略异常: %s", exc)
                continue

            # 插入新记录：on_time=当天00:00:00, off_time='', cross_day=1, room
            init_sa = item.get("init_state_attr", "")
            # 实体值：跨天拆分是同一次开机，继承原记录的开机值（关机值留空，等真正关机时写）
            init_es = str(item.get("on_entity_state") or "")
            conn.execute(
                f"INSERT INTO {TABLE_DEVICE_HISTORY} "
                "(entity_id, name, on_time, off_time, on_power, off_power, energy_consumed, "
                "duration, cross_day, room, state_attr, on_entity_state, device_type, device_subtype, device_icon) "
                "VALUES (?, ?, ?, '', ?, NULL, NULL, NULL, 1, ?, ?, ?, ?, ?, ?)",
                (entity_id, name, on_time_str, current_power, room, init_sa, init_es,
                 str(item.get("device_type") or ""), str(item.get("device_subtype") or ""),
                 str(item.get("device_icon") or "")),
            )
            new_record_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

            # 跨天续接：来源继承自被拆分的那条 —— 设备并没有真的重新开启，
            #   不能按"新的一次控制"盖成 external（否则跨天设备每行都显示外部控制）。
            try:
                prev = conn.execute(
                    f"SELECT on_source_type, on_source_id, on_source_name "
                    f"FROM {TABLE_DEVICE_HISTORY} WHERE id = ?",
                    (record_id,),
                ).fetchone()
                if prev and (prev[0] or prev[1] or prev[2]):
                    conn.execute(
                        f"UPDATE {TABLE_DEVICE_HISTORY} "
                        f"SET on_source_type = ?, on_source_id = ?, on_source_name = ? "
                        f"WHERE id = ?",
                        (prev[0] or "", prev[1] or "", prev[2] or "", new_record_id),
                    )
            except Exception as exc:
                _LOGGER.debug("__init__.py:2650 忽略异常: %s", exc)

            # 拆分出的新记录同样同步 icon（从 report_entities 取该实体上报的 icon）
            icon = _lookup_report_entity_icon(conn, entity_id)
            if icon:
                try:
                    conn.execute(
                        f"UPDATE {TABLE_DEVICE_HISTORY} SET icon = ? WHERE id = ?",
                        (icon, new_record_id),
                    )
                except Exception as exc:
                    _LOGGER.debug("__init__.py:2661 忽略异常: %s", exc)

            if local_logger:
                local_logger.info(
                    "[midnight] 拆分 entity_id=%s record_id=%d "
                    "on_time=%s off_time=%s off_power=%s cross_day=1 → new_id=%d",
                    entity_id, record_id, raw_on_time, off_time_str, current_power, new_record_id,
                )

            # 更新 pending JSON：record_id 和 on_time 变了
            if pending_json_path:
                try:
                    _pending_json_update(pending_json_path, entity_id, new_record_id,
                                         on_time_str, current_power, room)
                except Exception as exc:
                    if local_logger:
                        local_logger.warning("[attr] 写入附加字段失败 entity_id=%s: %s", entity_id, exc)

        conn.commit()
    except Exception as exc:
        if local_logger:
            local_logger.error("[midnight] 数据库拆分操作失败: %s", exc)
    finally:
        conn.close()


# =========================================================================== #
#  午夜拆分：异步主函数                                                          #
# =========================================================================== #
async def _async_midnight_split(hass: HomeAssistant, db_path: str) -> None:
    """午夜 00:00 执行：对所有未关闭的设备记录按天拆分。"""
    # 1. 获取所有未关闭记录（含 power_entity 配置）
    try:
        unclosed = await hass.async_add_executor_job(_get_unclosed_device_records, db_path)
    except Exception:
        local_logger = get_logger()
        if local_logger:
            local_logger.exception("[midnight] 获取未关闭记录失败")
        return

    if not unclosed:
        return

    local_logger = get_logger()
    tz = _get_timezone(hass)
    local_now = _get_local_now(tz)
    yesterday = local_now - timedelta(days=1)
    off_time_str = yesterday.strftime("%Y-%m-%d") + " 23:59:59"
    on_time_str = local_now.strftime("%Y-%m-%d") + " 00:00:00"

    if local_logger:
        local_logger.info(
            "[midnight] 午夜拆分开始 local_time=%s 未关闭记录=%d",
            local_now.strftime("%Y-%m-%d %H:%M:%S"), len(unclosed),
        )

    # 2. 读取当前电力值 + 设备开关状态（需在 async 上下文访问 hass.states）
    for item in unclosed:
        power_entity = item.get("power_entity", "") or ""
        entity_id = item["entity_id"]
        current_power = _read_current_power_value(hass, power_entity, entity_id)
        item["current_power"] = current_power
        # ── 方案二：读取设备当前是否开机 ──
        state = hass.states.get(entity_id)
        item["is_on"] = state is not None and _is_on_state(entity_id, state.state)

        # ★ 如果是气候实体且当前开机，记录当前状态用于新记录的 state_attr
        domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
        if domain == "climate" and item["is_on"] and state:
            now_str = _get_local_now_str(tz)
            entry = _extract_climate_state_attr(state, now_str)
            item["init_state_attr"] = f"[{entry}]"
        else:
            item["init_state_attr"] = ""

    # 3. 获取 pending JSON 路径
    storage_dir = os.path.dirname(db_path)
    pending_json_path = _get_pending_json_path(storage_dir)

    # 4. 执行拆分
    try:
        await hass.async_add_executor_job(
            _do_midnight_splits, db_path, unclosed, off_time_str, on_time_str, pending_json_path,
        )
    except Exception:
        local_logger = get_logger()
        if local_logger:
            local_logger.exception("[midnight] 午夜拆分执行失败")
