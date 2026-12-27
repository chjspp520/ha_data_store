"""用电 / 设备使用量计算（纯函数层，无 View 依赖）。

职责
----
把 `device_history`（开关会话）+ `power_energy_daily`（日用电）聚合成前端要的各种口径：

  全屋            compute_whole_house_usage_sync
  单实体按日      compute_entity_daily_usage_sync
  单实体按月/日   compute_month_entities_daily_sync
  单实体按小时    compute_entity_hour_dates_sync / compute_entity_hour_dist_sync
  多设备对比      compute_device_usage_multi_sync / _detail / _total / _history / _avg
  多实体区间聚合  compute_entities_period_agg_sync
  日期分布        compute_entities_dates_sync
  小时分布        compute_entities_hours_sync
  小时网格        compute_entities_grid_hours_sync / _weekday_hours_sync
  电费口径聚合    compute_power_energy_multi_sync

对外提供
--------
16 个 `compute_*_sync(conn, ...) -> dict`；辅助函数
`_parse_dt` / `_usage_range_params` / `_fetch_usage_rows` / `_row_running_usage` / `_dev_meta`。

调用方
------
`http_api.QueryView`（16 个全用）、`api_power.PowerEnergyView`。

依赖
----
const（TABLE_DEVICE_HISTORY / TABLE_ENTITY_CONFIGS /
       TABLE_POWER_ENERGY_DAILY / TABLE_POWER_METER_CONFIGS）
**不 import 任何 View 或 api_base**，可独立单测。

维护提示
--------
- 「off_time 为空 = 设备仍在运行」的判定在 `_row_running_usage`，跨天/运行中按当前时间
  折算的逻辑都在那里，改用量的口径先看它；
- `_parse_dt` 是本文件私有，别和 http_api 里的同名函数混；
- 这些函数都在 executor 线程执行，内部不要碰 hass / 事件循环。
"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import logging

_LOGGER = logging.getLogger(__name__)

import json
import re
import sqlite3
from datetime import datetime, timedelta

from ...const import (
    TABLE_DEVICE_HISTORY,
    TABLE_ENTITY_CONFIGS,
    TABLE_POWER_ENERGY_DAILY,
    TABLE_POWER_METER_CONFIGS,
)


def compute_whole_house_usage_sync(db_path: str, year: str, month: str = "",
                                   date: str = "",
                                   now_dt: datetime | None = None) -> dict:
    """全屋用电/用时汇总（三级：总计→房间→设备），含正在运行的设备。

    HTTP 接口(whole_house_usage) 与传感器共用，保证口径一致。
    参数：
      year  = YYYY（必填，用来确定范围）
      month = YYYY-MM（可选，指定则查该月）
      date  = YYYY-MM-DD（可选，指定则查该日）
    （三者精确按最近一级：date > month > year）

    统计口径：
      - 已关闭记录（off_time 非空）：时长取 duration(秒)，用电取 energy_consumed(kWh)
      - 正在运行记录（on_time 非空且 off_time 空/空串）：
          · 设备项/房间/总计带 running 标记
          · 时长 A = 当前时间 - on_time（未真正关闭，用当前时间作截止）
          · 有用电数据（now_kwh 与 on_power 均有）：用电 = now_kwh - on_power (kWh)
          · 无电表但有固定功率(power_rating)：用电 = power_rating(W)/1000 × A(小时)
          · 两者皆无/电表缺数据：用电按 0
      返回三级：total/rooms/devices
      duration 为小时(2位)，energy 为 kWh(4位)，count 为开启次数。
      device_count：top total 为范围内参与统计的设备总数；
                    每个 room 的 device_count 为该房间参与统计的设备数。
      room_names：单纯房间名称列表（按 rooms 同一顺序），如 ["客厅","餐厅",...]。
    """
    year = (year or "").strip()
    month = (month or "").strip()
    date = (date or "").strip()

    if not year:
        raise ValueError("whole_house_usage 需要 year 参数（格式：YYYY）")
    if not re.match(r"^\d{4}$", year):
        raise ValueError("year 参数格式错误，应为 YYYY")
    if month and not re.match(r"^\d{4}-\d{2}$", month):
        raise ValueError("month 参数格式错误，应为 YYYY-MM")
    if date and not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise ValueError("date 参数格式错误，应为 YYYY-MM-DD")

    # 精确匹配粒度：date > month > year
    if date:
        pattern = f"{date}%"
        scope_label = date
        scope_key = "date"
    elif month:
        pattern = f"{month}-%"
        scope_label = month
        scope_key = "month"
    else:
        pattern = f"{year}-%"
        scope_label = year
        scope_key = "year"

    if now_dt is None:
        now_dt = datetime.now()

    def _parse_time(ts: str):
        try:
            if len(ts) > 19:
                ts = ts[:19]
            return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return None

    def _hours(seconds: float) -> float:
        return round(float(seconds) / 3600.0, 2)

    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"SELECT dh.room AS room, dh.entity_id AS entity_id, "
            f"  MAX(dh.name) AS name, "
            f"  dh.on_time AS on_time, dh.off_time AS off_time, "
            f"  dh.duration AS duration, dh.energy_consumed AS energy_consumed, "
            f"  dh.on_power AS on_power, dh.now_kwh AS now_kwh, "
            f"  MAX(ec.power_entity) AS power_entity, MAX(ec.power_rating) AS power_rating "
            f"FROM {TABLE_DEVICE_HISTORY} dh "
            f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
            f"WHERE dh.on_time LIKE ? "
            f"GROUP BY dh.room, dh.entity_id, dh.on_time, dh.off_time, "
            f"  dh.duration, dh.energy_consumed, dh.on_power, dh.now_kwh",
            (pattern,),
        ).fetchall()

        # room+entity 聚合（同一实体可能含已关闭与运行中记录）
        buckets: dict[tuple, dict] = {}
        for r in rows:
            room = r["room"] or ""
            eid = r["entity_id"] or ""
            if not eid:
                continue
            off = r["off_time"]
            closed = bool(off and str(off).strip())
            name = r["name"] or eid
            running = not closed

            # 时长（秒）：已关闭取 duration；运行中用当前时间 - on_time
            dur_s = 0.0
            if closed:
                try:
                    dur_s = float(r["duration"] or 0)
                except (TypeError, ValueError):
                    dur_s = 0.0
            else:
                on_dt = _parse_time(r["on_time"] or "")
                if on_dt is not None:
                    secs = (now_dt - on_dt).total_seconds()
                    dur_s = max(secs, 0.0)

            # 用电量（kWh）
            ene = 0.0
            if closed:
                try:
                    ene = float(r["energy_consumed"] or 0)
                except (TypeError, ValueError):
                    ene = 0.0
            else:
                now_kwh = r["now_kwh"]
                on_power = r["on_power"]
                power_entity = r["power_entity"] or ""
                try:
                    power_rating = float(r["power_rating"] or 0)
                except (TypeError, ValueError):
                    power_rating = 0.0
                if now_kwh is not None and on_power is not None:
                    # 有用电表读数：now_kwh - on_power
                    ene = max(float(now_kwh) - float(on_power), 0.0)
                elif not power_entity and power_rating > 0:
                    # 无电表但有固定功率：功率(kW) × 时长(小时)
                    ene = power_rating / 1000.0 * (dur_s / 3600.0)

            key = (room, eid)
            b = buckets.get(key)
            if b is None:
                b = {
                    "room": room, "entity_id": eid, "name": name,
                    "count": 0, "dur_s": 0.0, "ene": 0.0, "running": False,
                }
                buckets[key] = b
            b["count"] += 1
            b["dur_s"] += dur_s
            b["ene"] += ene
            if running:
                b["running"] = True

        total_count = 0
        total_dur = 0.0
        total_ene = 0.0
        total_running = 0
        total_device = 0
        rooms_map: dict[str, dict] = {}

        for key, b in buckets.items():
            total_count += b["count"]
            total_dur += b["dur_s"]
            total_ene += b["ene"]
            if b["running"]:
                total_running += 1
            # 每个 (房间, 设备) 桶即为一个参与统计的设备条目
            total_device += 1
            dev = {
                "entity_id": b["entity_id"],
                "name": b["name"],
                "count": b["count"],
                "duration_hour": _hours(b["dur_s"]),
                "energy_kwh": round(b["ene"], 4),
                "running": b["running"],
            }
            room_obj = rooms_map.get(b["room"])
            if room_obj is None:
                room_obj = {"room": b["room"], "count": 0, "dur_s": 0.0,
                            "ene": 0.0, "running_count": 0, "devices": []}
                rooms_map[b["room"]] = room_obj
            room_obj["count"] += b["count"]
            room_obj["dur_s"] += b["dur_s"]
            room_obj["ene"] += b["ene"]
            if b["running"]:
                room_obj["running_count"] += 1
            room_obj["devices"].append(dev)

        rooms = []
        for room_obj in rooms_map.values():
            room_obj["devices"].sort(
                key=lambda d: (d["duration_hour"], d["energy_kwh"]), reverse=True
            )
            rooms.append({
                "room": room_obj["room"],
                "count": room_obj["count"],
                "device_count": len(room_obj["devices"]),
                "duration_hour": _hours(room_obj["dur_s"]),
                "energy_kwh": round(room_obj["ene"], 4),
                "running_count": room_obj["running_count"],
                "devices": room_obj["devices"],
            })
        rooms.sort(key=lambda x: (x["duration_hour"], x["energy_kwh"]), reverse=True)

        return {
            "scope": scope_key,
            "period": scope_label,
            "total": {
                "count": total_count,
                "device_count": total_device,
                "duration_hour": _hours(total_dur),
                "energy_kwh": round(total_ene, 4),
                "running_count": total_running,
            },
            "rooms": rooms,
            "room_count": len(rooms),
            "room_names": [r["room"] for r in rooms],
        }
    finally:
        conn.close()


def compute_entity_daily_usage_sync(db_path: str, entity_id: str, year: str = "",
                                    now_dt: datetime | None = None) -> dict:
    """单实体按日聚合（每天一行：开启次数 / 时长 / 用电量）。

    行级计算规则与 whole_house_usage 一致：
      - 已关闭记录（off_time 非空）：时长取 duration(秒)，用电取 energy_consumed(kWh)
      - 运行中记录（on_time 非空且 off_time 空/空串）：
          · 当日行标 running=true
          · 时长 A = 当前时间 - on_time（用当前时间作关闭时间）
          · ① 有用电传感器（now_kwh 与 on_power 均有）：
              用电 = now_kwh - on_power (kWh)
          · ② 无用电传感器但配置固定功率（entity_configs.power_rating，W）：
              用电 = power_rating/1000 × A(小时)
          · ③ 既无用电传感器也未配置功率 → 该实体 energy_kwh 返回 null（空值）
      运行中记录按 on_time 归入当日（系统 0 点自动分割，库中不存在跨天记录）。

    year = YYYY（可选；不填则返回该实体全部历史的每日聚合）。
    返回：{entity_id, year, totals, rows}
      totals = {count 次数合计, duration_hour 时长合计(小时), energy_kwh 用电量合计(kWh)}
              （energy_kwh 在实体无用电来源时为 null，规则同行内空值）
      rows   = [{date, count, duration_hour, energy_kwh, running}] 按日期倒序（最新在前）。
    """
    entity_id = (entity_id or "").strip()
    if not entity_id:
        raise ValueError("entity_id 不能为空")
    year = (year or "").strip()
    if year and not re.match(r"^\d{4}$", year):
        raise ValueError("year 参数格式错误，应为 YYYY")

    if now_dt is None:
        now_dt = datetime.now()

    def _parse_time(ts: str):
        try:
            if len(ts) > 19:
                ts = ts[:19]
            return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return None

    def _hours(seconds: float) -> float:
        return round(float(seconds) / 3600.0, 2)

    where = "dh.entity_id = ?"
    params: list = [entity_id]
    if year:
        where += " AND dh.on_time LIKE ?"
        params.append(f"{year}-%")

    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"SELECT dh.entity_id AS entity_id, dh.on_time AS on_time, "
            f"dh.off_time AS off_time, dh.duration AS duration, "
            f"dh.energy_consumed AS energy_consumed, dh.on_power AS on_power, "
            f"dh.now_kwh AS now_kwh, MAX(ec.power_entity) AS power_entity, "
            f"MAX(ec.power_rating) AS power_rating "
            f"FROM {TABLE_DEVICE_HISTORY} dh "
            f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
            f"WHERE {where} "
            f"GROUP BY dh.entity_id, dh.on_time, dh.off_time, dh.duration, "
            f"dh.energy_consumed, dh.on_power, dh.now_kwh",
            params,
        ).fetchall()
    finally:
        conn.close()

    day_map: dict[str, dict] = {}
    source_ok = False
    for r in rows:
        off = r["off_time"]
        closed = bool(off and str(off).strip())
        energy_consumed = r["energy_consumed"]
        now_kwh = r["now_kwh"]
        on_power = r["on_power"]
        power_entity = (r["power_entity"] or "").strip()
        try:
            power_rating = float(r["power_rating"] or 0)
        except (TypeError, ValueError):
            power_rating = 0.0

        # 判断该实体是否存在"可算用电量"来源（任一来源成立即可）
        if (energy_consumed not in (None, "")
                or (now_kwh is not None and on_power is not None)
                or power_entity or power_rating > 0):
            source_ok = True

        date_key = (r["on_time"] or "")[:10]
        if not date_key:
            continue
        day = day_map.setdefault(date_key, {
            "date": date_key, "count": 0, "dur_s": 0.0,
            "ene": 0.0, "running": False,
        })
        day["count"] += 1

        if closed:
            try:
                day["dur_s"] += float(r["duration"] or 0)
            except (TypeError, ValueError) as exc:
                _LOGGER.debug("http_api.py:566 忽略异常: %s", exc)
            try:
                day["ene"] += float(energy_consumed or 0)
            except (TypeError, ValueError) as exc:
                _LOGGER.debug("http_api.py:570 忽略异常: %s", exc)
        else:
            day["running"] = True
            on_dt = _parse_time(r["on_time"] or "")
            secs = max((now_dt - on_dt).total_seconds(), 0.0) if on_dt is not None else 0.0
            day["dur_s"] += secs
            if now_kwh is not None and on_power is not None:
                # ① 有用电传感器：now_kwh - on_power
                day["ene"] += max(float(now_kwh) - float(on_power), 0.0)
            elif not power_entity and power_rating > 0:
                # ② 无传感器但有固定功率：功率(kW) × A(小时)
                day["ene"] += power_rating / 1000.0 * (secs / 3600.0)

    result = []
    tot_count = 0
    tot_dur = 0.0
    tot_ene = 0.0
    for date_key in sorted(day_map, reverse=True):
        d = day_map[date_key]
        item = {
            "date": date_key,
            "count": d["count"],
            "duration_hour": _hours(d["dur_s"]),
            "energy_kwh": round(d["ene"], 4) if source_ok else None,  # ③ 无来源 → 空值
            "running": d["running"],
        }
        result.append(item)
        tot_count += d["count"]
        tot_dur += d["dur_s"]
        tot_ene += d["ene"]
    return {
        "entity_id": entity_id,
        "year": year or None,
        "totals": {
            "count": tot_count,                            # 次数合计
            "duration_hour": _hours(tot_dur),              # 时长合计(小时)
            "energy_kwh": round(tot_ene, 4) if source_ok else None,  # 用电量合计；无来源 → 空值
        },
        "rows": result,
    }


def compute_month_entities_daily_sync(db_path: str, month: str,
                                      now_dt: datetime | None = None) -> dict:
    """指定月内「全部实体按日 × 每设备」聚合（供两个结构相近的接口共用）。

    返回两种形状所需中间数据，接口层再选择输出：
      totals = {count, duration_hour, energy_kwh}  全月(全部实体)合计
      days   = 按日分组，每日含 summary(该日 count/时长/用电合计) 与 devices；供每日数组接口
      flat   = 日×设备扁平行，供平铺接口
    行级计算规则与 compute_entity_daily_usage_sync 完全一致：
      - 已关闭：时长 duration(秒)、用电 energy_consumed(kWh)
      - 运行中（on_time 非空且 off_time 空/空串）：running=true，
        时长 A=当前时间-on_time；① 有用电传感器 now_kwh-on_power
        ② 无传感器但配置固定功率(power_rating W)→功率/1000×A ③ 两者皆无 → 该实体该月 energy 为 null。
    month = YYYY-MM（必填）。
    """
    month = (month or "").strip()
    if not re.match(r"^\d{4}-\d{2}$", month):
        raise ValueError("month 参数格式错误，应为 YYYY-MM")

    if now_dt is None:
        now_dt = datetime.now()

    def _parse_time(ts: str):
        try:
            if len(ts) > 19:
                ts = ts[:19]
            return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return None

    def _hours(seconds: float) -> float:
        return round(float(seconds) / 3600.0, 2)

    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"SELECT dh.entity_id AS entity_id, MAX(dh.name) AS name, "
            f"dh.on_time AS on_time, dh.off_time AS off_time, "
            f"dh.duration AS duration, dh.energy_consumed AS energy_consumed, "
            f"dh.on_power AS on_power, dh.now_kwh AS now_kwh, "
            f"MAX(ec.power_entity) AS power_entity, MAX(ec.power_rating) AS power_rating "
            f"FROM {TABLE_DEVICE_HISTORY} dh "
            f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
            f"WHERE dh.on_time LIKE ? "
            f"GROUP BY dh.entity_id, dh.on_time, dh.off_time, dh.duration, "
            f"dh.energy_consumed, dh.on_power, dh.now_kwh",
            (f"{month}-%",),
        ).fetchall()
    finally:
        conn.close()

    # (date, entity_id) → 桶；同时记录每实体的“是否有用电来源”与名称
    buckets: dict[tuple, dict] = {}
    ent_source_ok: dict[str, bool] = {}
    ent_names: dict[str, str] = {}
    for r in rows:
        eid = (r["entity_id"] or "").strip()
        if not eid:
            continue
        name = (r["name"] or eid).strip()
        ent_names.setdefault(eid, name)
        off = r["off_time"]
        closed = bool(off and str(off).strip())
        energy_consumed = r["energy_consumed"]
        now_kwh = r["now_kwh"]
        on_power = r["on_power"]
        power_entity = (r["power_entity"] or "").strip()
        try:
            power_rating = float(r["power_rating"] or 0)
        except (TypeError, ValueError):
            power_rating = 0.0
        if (energy_consumed not in (None, "")
                or (now_kwh is not None and on_power is not None)
                or power_entity or power_rating > 0):
            ent_source_ok[eid] = True

        date_key = (r["on_time"] or "")[:10]
        if not date_key:
            continue
        key = (date_key, eid)
        b = buckets.get(key)
        if b is None:
            b = {"date": date_key, "entity_id": eid, "count": 0,
                 "dur_s": 0.0, "ene": 0.0, "running": False}
            buckets[key] = b
        b["count"] += 1
        if closed:
            try:
                b["dur_s"] += float(r["duration"] or 0)
            except (TypeError, ValueError) as exc:
                _LOGGER.debug("http_api.py:703 忽略异常: %s", exc)
            try:
                b["ene"] += float(energy_consumed or 0)
            except (TypeError, ValueError) as exc:
                _LOGGER.debug("http_api.py:707 忽略异常: %s", exc)
        else:
            b["running"] = True
            on_dt = _parse_time(r["on_time"] or "")
            secs = max((now_dt - on_dt).total_seconds(), 0.0) if on_dt is not None else 0.0
            b["dur_s"] += secs
            if now_kwh is not None and on_power is not None:
                # ① 有用电传感器：now_kwh - on_power
                b["ene"] += max(float(now_kwh) - float(on_power), 0.0)
            elif not power_entity and power_rating > 0:
                # ② 无传感器但有固定功率：功率(kW) × A(小时)
                b["ene"] += power_rating / 1000.0 * (secs / 3600.0)

    # 组装平铺 + 按日分组（每日附 summary 汇总：count/总时长/总用电量）
    flat = []
    days_map: dict[str, dict] = {}
    day_sum: dict[str, dict] = {}
    for (date_key, eid), b in sorted(buckets.items(), key=lambda kv: kv[0], reverse=True):
        item = {
            "date": date_key,
            "entity_id": eid,
            "name": ent_names.get(eid, eid),
            "count": b["count"],
            "duration_hour": _hours(b["dur_s"]),
            "energy_kwh": round(b["ene"], 4) if ent_source_ok.get(eid) else None,
            "running": b["running"],
        }
        flat.append(item)
        day = days_map.setdefault(date_key, {"date": date_key, "devices": []})
        day["devices"].append(item)
        # 当日汇总：总次数 / 总时长(秒) / 总用电(原始累计) / 是否有用电来源
        ds = day_sum.get(date_key)
        if ds is None:
            ds = {"count": 0, "dur_s": 0.0, "ene": 0.0, "source_ok": False}
            day_sum[date_key] = ds
        ds["count"] += b["count"]
        ds["dur_s"] += b["dur_s"]
        ds["ene"] += b["ene"]
        if ent_source_ok.get(eid):
            ds["source_ok"] = True

    days = []
    for date_key in sorted(days_map, reverse=True):
        day = days_map[date_key]
        day["devices"].sort(key=lambda d: d["duration_hour"], reverse=True)
        ds = day_sum[date_key]
        days.append({
            "date": date_key,
            "summary": {
                "device_count": len(day["devices"]),   # 当日参与统计的设备数量（去重实体）
                "count": ds["count"],
                "duration_hour": _hours(ds["dur_s"]),
                "energy_kwh": round(ds["ene"], 4) if ds["source_ok"] else None,
            },
            "devices": day["devices"],
        })

    tot_count = sum(b["count"] for b in buckets.values())
    tot_dur = sum(b["dur_s"] for b in buckets.values())
    tot_ene = sum(b["ene"] for b in buckets.values())
    return {
        "month": month,
        "totals": {
            "count": tot_count,
            "duration_hour": _hours(tot_dur),
            "energy_kwh": round(tot_ene, 4) if ent_source_ok else None,
        },
        "days": days,
        "flat": flat,
    }


def compute_entity_hour_dates_sync(db_path: str, entity_id: str, hour,
                                   year: str = "", month: str = "",
                                   date: str = "", start: str = "",
                                   end: str = "") -> dict:
    """查询指定实体在「指定小时」发生过开启的所有日期（去重）。

    时间范围（可选，不传 = 全部历史；优先级 start/end > date > month > year）：
      date=YYYY-MM-DD | month=YYYY-MM | year=YYYY | start/end=YYYY-MM-DD（可单边）
    只统计 on_time 所在小时 == hour 的记录（含运行中设备，因其 on_time 仍为开启时刻）。

    返回：{entity_id, hour, range, count(天数), dates:["YYYY-MM-DD",...]}（升序）
    """
    entity_id = (entity_id or "").strip()
    if not entity_id:
        raise ValueError("entity_id 不能为空")
    try:
        hour_int = int(hour)
    except (TypeError, ValueError):
        raise ValueError("hour 参数格式错误，应为 0-23 的整数")
    if not (0 <= hour_int <= 23):
        raise ValueError("hour 参数格式错误，应为 0-23 的整数")
    year = (year or "").strip()
    month = (month or "").strip()
    date = (date or "").strip()
    start = (start or "").strip()
    end = (end or "").strip()
    if year and not re.match(r"^\d{4}$", year):
        raise ValueError("year 参数格式错误，应为 YYYY")
    if month and not re.match(r"^\d{4}-\d{2}$", month):
        raise ValueError("month 参数格式错误，应为 YYYY-MM")
    if date and not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise ValueError("date 参数格式错误，应为 YYYY-MM-DD")
    if start and not re.match(r"^\d{4}-\d{2}-\d{2}$", start):
        raise ValueError("start 参数格式错误，应为 YYYY-MM-DD")
    if end and not re.match(r"^\d{4}-\d{2}-\d{2}$", end):
        raise ValueError("end 参数格式错误，应为 YYYY-MM-DD")

    conds = ["dh.entity_id = ?", "substr(dh.on_time, 12, 2) = ?"]
    params: list = [entity_id, f"{hour_int:02d}"]
    range_used = ""
    if start or end:
        if start:
            conds.append("dh.on_time >= ?")
            params.append(f"{start} 00:00:00")
        if end:
            conds.append("dh.on_time <= ?")
            params.append(f"{end} 23:59:59")
        range_used = f"{start or ''}~{end or ''}"
    elif date:
        conds.append("dh.on_time LIKE ?")
        params.append(f"{date}%")
        range_used = date
    elif month:
        conds.append("dh.on_time LIKE ?")
        params.append(f"{month}-%")
        range_used = month
    elif year:
        conds.append("dh.on_time LIKE ?")
        params.append(f"{year}-%")
        range_used = year

    conn = _connect_ro(db_path, timeout=30)
    try:
        rows = conn.execute(
            f"SELECT DISTINCT substr(dh.on_time, 1, 10) AS d "
            f"FROM {TABLE_DEVICE_HISTORY} dh WHERE {' AND '.join(conds)} "
            f"ORDER BY d ASC",
            params,
        ).fetchall()
    finally:
        conn.close()

    dates = [r[0] for r in rows if r[0]]
    return {
        "entity_id": entity_id,
        "hour": hour_int,
        "range": range_used or None,
        "count": len(dates),
        "dates": dates,
    }


def compute_entity_hour_dist_sync(db_path: str, entity_id: str,
                                  year: str = "", month: str = "",
                                  date: str = "", start: str = "",
                                  end: str = "",
                                  now_dt: datetime | None = None) -> dict:
    """单实体按「小时段」分布（精确拆分跨越小时，用电按段时长比例均摊）。

    时间范围：不传 = 全部历史；可选过滤（优先级区间 start/end > date > month > year）：
      date=YYYY-MM-DD | month=YYYY-MM | year=YYYY | start/end=YYYY-MM-DD（可单边）

    行级口径（含运行中设备）：
      - 已关闭：时段=[on_time, off_time]
      - 运行中（on_time 非空且 off_time 空）：running=true，end=当前时间；
        用电 ① now_kwh-on_power ② 固定功率(W)/1000×A(总秒→小时) ③ 无来源 → 该行不计电
      - 整段用电按「各小时段实际秒数占比」均摊到所跨小时（方案 A，闭合守恒）
      - count（开启次数）按开机时刻所在小时归属

    返回：{entity_id, range, totals:{count,duration_hour,energy_kwh}, hours:[{hour,count,duration_hour,energy_kwh}]}
      hours 只含有数据(次数或时长>0)的时段，hour 0-23；实体全程无任何用电来源时 energy_kwh 为 null。
    """
    entity_id = (entity_id or "").strip()
    if not entity_id:
        raise ValueError("entity_id 不能为空")
    year = (year or "").strip()
    month = (month or "").strip()
    date = (date or "").strip()
    start = (start or "").strip()
    end = (end or "").strip()
    if year and not re.match(r"^\d{4}$", year):
        raise ValueError("year 参数格式错误，应为 YYYY")
    if month and not re.match(r"^\d{4}-\d{2}$", month):
        raise ValueError("month 参数格式错误，应为 YYYY-MM")
    if date and not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise ValueError("date 参数格式错误，应为 YYYY-MM-DD")
    if start and not re.match(r"^\d{4}-\d{2}-\d{2}$", start):
        raise ValueError("start 参数格式错误，应为 YYYY-MM-DD")
    if end and not re.match(r"^\d{4}-\d{2}-\d{2}$", end):
        raise ValueError("end 参数格式错误，应为 YYYY-MM-DD")

    if now_dt is None:
        now_dt = datetime.now()

    # 构建过滤（记录按 on_time 归属到范围）
    conds = ["dh.entity_id = ?"]
    params: list = [entity_id]
    range_used = ""
    if start or end:
        if start:
            conds.append("dh.on_time >= ?")
            params.append(f"{start} 00:00:00")
        if end:
            conds.append("dh.on_time <= ?")
            params.append(f"{end} 23:59:59")
        range_used = f"{start or ''}~{end or ''}"
    elif date:
        conds.append("dh.on_time LIKE ?")
        params.append(f"{date}%")
        range_used = date
    elif month:
        conds.append("dh.on_time LIKE ?")
        params.append(f"{month}-%")
        range_used = month
    elif year:
        conds.append("dh.on_time LIKE ?")
        params.append(f"{year}-%")
        range_used = year

    def _parse_time(ts: str):
        try:
            if len(ts) > 19:
                ts = ts[:19]
            return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return None

    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"SELECT dh.on_time AS on_time, dh.off_time AS off_time, "
            f"dh.duration AS duration, dh.energy_consumed AS energy_consumed, "
            f"dh.on_power AS on_power, dh.now_kwh AS now_kwh, "
            f"MAX(ec.power_entity) AS power_entity, MAX(ec.power_rating) AS power_rating "
            f"FROM {TABLE_DEVICE_HISTORY} dh "
            f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
            f"WHERE {' AND '.join(conds)} "
            f"GROUP BY dh.on_time, dh.off_time, dh.duration, "
            f"dh.energy_consumed, dh.on_power, dh.now_kwh",
            params,
        ).fetchall()
    finally:
        conn.close()

    # 每小时的累计（0-23）：秒数、次数、用电原始值
    dur_s = [0.0] * 24
    cnt = [0] * 24
    ene = [0.0] * 24
    any_energy = False

    for r in rows:
        on_dt = _parse_time(r["on_time"] or "")
        if on_dt is None:
            continue
        off = r["off_time"]
        closed = bool(off and str(off).strip())
        off_dt = _parse_time(r["off_time"] or "") if closed else None
        seg_end_dt = off_dt if closed else now_dt
        if seg_end_dt <= on_dt:
            continue

        # 开启时刻所在小时 → count
        cnt[on_dt.hour] += 1

        # 整段时长与用电
        dur_total = (seg_end_dt - on_dt).total_seconds()
        ene_total = 0.0
        has_ene = False
        if closed:
            try:
                ec = float(r["energy_consumed"] or 0)
            except (TypeError, ValueError):
                ec = 0.0
            if r["energy_consumed"] not in (None, ""):
                ene_total = ec
                has_ene = True
        else:
            now_kwh = r["now_kwh"]
            on_power = r["on_power"]
            power_entity = (r["power_entity"] or "").strip()
            try:
                power_rating = float(r["power_rating"] or 0)
            except (TypeError, ValueError):
                power_rating = 0.0
            if now_kwh is not None and on_power is not None:
                # ① 有用电传感器：now_kwh - on_power
                ene_total = max(float(now_kwh) - float(on_power), 0.0)
                has_ene = True
            elif not power_entity and power_rating > 0:
                # ② 无传感器但有固定功率：功率(W)/1000 × A(小时)
                ene_total = power_rating / 1000.0 * (dur_total / 3600.0)
                has_ene = True
            # ③ 无来源 → has_ene=False，不计电
        if has_ene:
            any_energy = True

        # 精确拆分到每个跨越的小时（方案 A：按实际秒数均摊整段用电）
        cur = on_dt
        while cur < seg_end_dt:
            h = cur.hour
            hour_end = (cur.replace(minute=0, second=0, microsecond=0)
                        + timedelta(hours=1))
            if hour_end > seg_end_dt:
                hour_end = seg_end_dt
            seg_sec = (hour_end - cur).total_seconds()
            if seg_sec > 0:
                dur_s[h] += seg_sec
                if has_ene and dur_total > 0:
                    ene[h] += ene_total * (seg_sec / dur_total)
            cur = hour_end

    hours = []
    for h in range(24):
        if cnt[h] > 0 or dur_s[h] > 0:
            hours.append({
                "hour": h,
                "count": cnt[h],
                "duration_hour": round(dur_s[h] / 3600.0, 2),
                "energy_kwh": round(ene[h], 4) if any_energy else None,
            })

    return {
        "entity_id": entity_id,
        "range": range_used or None,
        "totals": {
            "count": sum(cnt),
            "duration_hour": round(sum(dur_s) / 3600.0, 2),
            "energy_kwh": round(sum(ene), 4) if any_energy else None,
        },
        "hours": hours,
    }


def _parse_dt(ts: str):
    try:
        if len(ts) > 19:
            ts = ts[:19]
        return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def _usage_range_params(entity_ids, start="", end="", date="", month="", year=""):
    """组装多实体 + 时间范围过滤（start/end > date > month > year）。返回 (conds, params, label)。"""
    conds = []
    params: list = []
    label = ""
    if entity_ids:
        conds.append(f"dh.entity_id IN ({','.join(['?'] * len(entity_ids))})")
        params.extend(entity_ids)
    if start or end:
        if start:
            conds.append("dh.on_time >= ?")
            params.append(f"{start} 00:00:00")
        if end:
            conds.append("dh.on_time <= ?")
            params.append(f"{end} 23:59:59")
        label = f"{start or ''}~{end or ''}"
    elif date:
        conds.append("dh.on_time LIKE ?")
        params.append(f"{date}%")
        label = date
    elif month:
        conds.append("dh.on_time LIKE ?")
        params.append(f"{month}-%")
        label = month
    elif year:
        conds.append("dh.on_time LIKE ?")
        params.append(f"{year}-%")
        label = year
    return conds, params, label


def _fetch_usage_rows(db_path, entity_ids, start="", end="", date="", month="", year=""):
    """按过滤取 device_history + entity_configs 电量来源字段。返回 rows(Row 列表)。"""
    conds, params, _label = _usage_range_params(entity_ids, start, end, date, month, year)
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            f"SELECT dh.entity_id AS entity_id, MAX(dh.name) AS name, "
            f"dh.on_time AS on_time, dh.off_time AS off_time, "
            f"dh.duration AS duration, dh.energy_consumed AS energy_consumed, "
            f"dh.on_power AS on_power, dh.now_kwh AS now_kwh, "
            f"MAX(ec.power_entity) AS power_entity, MAX(ec.power_rating) AS power_rating "
            f"FROM {TABLE_DEVICE_HISTORY} dh "
            f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
            f"{where} "
            f"GROUP BY dh.entity_id, dh.on_time, dh.off_time, dh.duration, "
            f"dh.energy_consumed, dh.on_power, dh.now_kwh",
            params,
        ).fetchall()
    finally:
        conn.close()


def _row_running_usage(r, now_dt):
    """单条记录计算 (dur_s, ene_total, has_ene, is_running)；on_time 缺失/区间非法返回 None。

    已关闭：end=off_time；运行中（on_time 非空 off_time 空）end=当前时间。
    用电：① now_kwh-on_power ② 固定功率(W)/1000×小时 ③ 无来源 has_ene=False。
    """
    on_dt = _parse_dt(r["on_time"] or "")
    if on_dt is None:
        return None
    off = r["off_time"]
    closed = bool(off and str(off).strip())
    end_dt = _parse_dt(r["off_time"] or "") if closed else now_dt
    if end_dt is None or end_dt <= on_dt:
        return None
    dur_s = (end_dt - on_dt).total_seconds()
    ene = 0.0
    has_ene = False
    if closed:
        try:
            ec = float(r["energy_consumed"] or 0)
        except (TypeError, ValueError):
            ec = 0.0
        if r["energy_consumed"] not in (None, ""):
            ene = ec
            has_ene = True
    else:
        now_kwh = r["now_kwh"]
        on_power = r["on_power"]
        power_entity = (r["power_entity"] or "").strip()
        try:
            power_rating = float(r["power_rating"] or 0)
        except (TypeError, ValueError):
            power_rating = 0.0
        if now_kwh is not None and on_power is not None:
            ene = max(float(now_kwh) - float(on_power), 0.0)
            has_ene = True
        elif not power_entity and power_rating > 0:
            ene = power_rating / 1000.0 * (dur_s / 3600.0)
            has_ene = True
    return {"dur_s": dur_s, "ene": ene, "has_ene": has_ene,
            "running": not closed, "end_dt": end_dt}


def compute_device_usage_multi_sync(db_path, entity_ids=None,
                                    bucket="day", view="entity",
                                    start="", end="", date="", month="", year="",
                                    include_devices=True,
                                    now_dt=None) -> dict:
    """多实体设备用时/用电（device_history）多维聚合，支持两种返回结构。

    与 compute_power_energy_multi_sync 结构对齐（bucket/view/时间过滤/两种返回形状），
    但数据源是 device_history（设备开关记录），指标为：
      count         开启次数
      duration_hour 时长（小时，保留 2 位）。运行中记录按"当前时间 - on_time"计入
      energy_kwh    用电量（kWh）。已关闭取 energy_consumed；
                    运行中按 ① now_kwh-on_power ② 固定功率/1000×小时 ③ 无来源 → null
      running       该时间桶内是否存在运行中的记录

    参数与返回结构同 power_energy_multi：
      bucket → day(YYYY-MM-DD) | month(YYYY-MM) | year(YYYY)
      view   → entity(实体→时间桶) | date(时间桶→实体)
      时间过滤 start/end > date > month > year；全不传 = 全部时间
    无用电来源的实体，其 energy_kwh 为 null（与 device_history 系列接口口径一致）。
    """
    if bucket not in ("day", "month", "year"):
        bucket = "day"
    if view not in ("entity", "date"):
        view = "entity"
    entity_ids = [x for x in (entity_ids or []) if x]
    if now_dt is None:
        now_dt = datetime.now()

    conds, params, label = _usage_range_params(
        entity_ids, start=start, end=end, date=date, month=month, year=year)
    where = ("WHERE " + " AND ".join(conds)) if conds else ""

    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"SELECT dh.entity_id AS entity_id, MAX(dh.name) AS name, "
            f"dh.on_time AS on_time, dh.off_time AS off_time, "
            f"dh.duration AS duration, dh.energy_consumed AS energy_consumed, "
            f"dh.on_power AS on_power, dh.now_kwh AS now_kwh, "
            f"MAX(ec.power_entity) AS power_entity, MAX(ec.power_rating) AS power_rating, "
            f"MAX(ec.room) AS room "
            f"FROM {TABLE_DEVICE_HISTORY} dh "
            f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
            f"{where} "
            f"GROUP BY dh.entity_id, dh.on_time, dh.off_time, dh.duration, "
            f"dh.energy_consumed, dh.on_power, dh.now_kwh "
            f"ORDER BY dh.on_time ASC",
            params,
        ).fetchall()
    finally:
        conn.close()

    # (entity_id, bucket) → 累加桶；运行中记录按 on_time 归入当日（与其它接口一致）
    acc: dict = {}
    any_energy_global = False
    for r in rows:
        info = _row_running_usage(r, now_dt)
        if info is None:
            continue
        on_dt = _parse_dt(r["on_time"] or "")
        if on_dt is None:
            continue
        # 按维度截取：day=YYYY-MM-DD(10) / month=YYYY-MM(7) / year=YYYY(4)
        key = on_dt.strftime("%Y-%m-%d")[:{"day": 10, "month": 7, "year": 4}[bucket]]
        eid = r["entity_id"]
        b = acc.setdefault((eid, key), {
            "count": 0, "dur_s": 0.0, "ene": 0.0, "running": False,
            "name": r["name"] or "", "room": r["room"] or "",
        })
        b["count"] += 1
        b["dur_s"] += info["dur_s"]
        if info["running"]:
            b["running"] = True
        if info["has_ene"]:
            b["ene"] += info["ene"]
            any_energy_global = True
        if r["name"]:
            b["name"] = r["name"]
        if r["room"]:
            b["room"] = r["room"]

    def _hours(sec: float) -> float:
        return round(float(sec) / 3600.0, 2)

    # 每实体是否有用电来源（决定 energy_kwh 是否返回 null，与口径一致）
    ent_has_ene: dict = {}
    for (eid, _k), b in acc.items():
        if b["ene"] > 0:
            ent_has_ene[eid] = True

    range_info = {"start": start, "end": end, "date": date,
                  "month": month, "year": year, "label": label}

    if view == "date":
        buckets: dict = {}
        for (eid, key), b in acc.items():
            g = buckets.setdefault(key, {
                "key": key, "totals": {"count": 0, "duration_hour": 0.0,
                                       "energy_kwh": 0.0},
                "devices": [], "_any": False, "_running": False,
            })
            dur = _hours(b["dur_s"])
            g["totals"]["count"] += b["count"]
            g["totals"]["duration_hour"] = round(g["totals"]["duration_hour"] + dur, 2)
            g["totals"]["energy_kwh"] = round(g["totals"]["energy_kwh"] + b["ene"], 4)
            if b["ene"] > 0:
                g["_any"] = True
            if b["running"]:
                g["_running"] = True
            g["devices"].append({
                "entity_id": eid,
                "name": b["name"],
                "room": b["room"],
                "count": b["count"],
                "duration_hour": dur,
                "energy_kwh": round(b["ene"], 4) if ent_has_ene.get(eid) else None,
                "running": b["running"],
            })
        dates = []
        for key in sorted(buckets.keys(), reverse=True):
            g = buckets.pop(key)
            g["devices"].sort(
                key=lambda d: (d["duration_hour"], d["energy_kwh"] or 0), reverse=True)
            g["device_count"] = len(g["devices"])
            g["totals"]["device_count"] = g["device_count"]
            if not g["_any"]:
                g["totals"]["energy_kwh"] = None
            g["running"] = g.pop("_running", False)
            g.pop("_any", None)
            if not include_devices:
                g.pop("devices", None)
            dates.append(g)
        tot_dur = round(sum(float(d["totals"]["duration_hour"]) for d in dates), 2)
        tot_cnt = sum(int(d["totals"]["count"]) for d in dates)
        tot_ene = round(sum(float(d["totals"]["energy_kwh"] or 0) for d in dates), 4)
        return {
            "view": "date", "bucket": bucket, "range": range_info,
            "entity_count": len({e for e, _ in acc}),
            "totals": {
                "count": tot_cnt, "duration_hour": tot_dur,
                "energy_kwh": tot_ene if any_energy_global else None,
                "bucket_count": len(dates),
                "entity_count": len({e for e, _ in acc}),
            },
            "dates": dates,
        }

    ents: dict = {}
    for (eid, key), b in acc.items():
        it = ents.setdefault(eid, {
            "entity_id": eid, "name": b["name"], "room": b["room"],
            "totals": {"count": 0, "duration_hour": 0.0, "energy_kwh": 0.0},
            "series": [], "_any": False, "_running": False,
        })
        dur = _hours(b["dur_s"])
        it["totals"]["count"] += b["count"]
        it["totals"]["duration_hour"] = round(it["totals"]["duration_hour"] + dur, 2)
        it["totals"]["energy_kwh"] = round(it["totals"]["energy_kwh"] + b["ene"], 4)
        if b["ene"] > 0:
            it["_any"] = True
        if b["running"]:
            it["_running"] = True
        if b["name"]:
            it["name"] = b["name"]
        if b["room"]:
            it["room"] = b["room"]
        it["series"].append({
            "key": key, "count": b["count"], "duration_hour": dur,
            "energy_kwh": round(b["ene"], 4) if ent_has_ene.get(eid) else None,
            "running": b["running"],
        })
    entities = []
    for it in ents.values():
        it["series"].sort(key=lambda s: s["key"], reverse=True)
        if not it["_any"]:
            it["totals"]["energy_kwh"] = None
        it["running"] = it.pop("_running", False)
        it.pop("_any", None)
        entities.append(it)
    entities.sort(key=lambda d: (d["totals"]["duration_hour"],
                                 d["totals"]["energy_kwh"] or 0), reverse=True)
    tot_dur = round(sum(float(e["totals"]["duration_hour"]) for e in entities), 2)
    tot_cnt = sum(int(e["totals"]["count"]) for e in entities)
    tot_ene = round(sum(float(e["totals"]["energy_kwh"] or 0) for e in entities), 4)
    return {
        "view": "entity", "bucket": bucket, "range": range_info,
        "entity_count": len(entities),
        "totals": {
            "count": tot_cnt, "duration_hour": tot_dur,
            "energy_kwh": tot_ene if any_energy_global else None,
            "entity_count": len(entities),
        },
        "entities": entities,
    }


def _dev_meta(db_path, entity_ids) -> dict:
    """取实体的展示元信息（name / room），供各设备类接口统一补齐。"""
    out: dict = {}
    if not entity_ids:
        return out
    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        ph = ",".join(["?"] * len(entity_ids))
        for r in conn.execute(
            f"SELECT entity_id, MAX(name) AS name FROM {TABLE_DEVICE_HISTORY} "
            f"WHERE entity_id IN ({ph}) GROUP BY entity_id", entity_ids
        ).fetchall():
            out[r["entity_id"]] = {"name": r["name"] or "", "room": ""}
        for r in conn.execute(
            f"SELECT entity_id, MAX(room) AS room FROM {TABLE_ENTITY_CONFIGS} "
            f"WHERE entity_id IN ({ph}) GROUP BY entity_id", entity_ids
        ).fetchall():
            out.setdefault(r["entity_id"], {"name": "", "room": ""})
            out[r["entity_id"]]["room"] = r["room"] or ""
    finally:
        conn.close()
    return out


def compute_device_usage_detail_sync(db_path, entity_ids=None,
                                     start="", end="", date="", month="", year="",
                                     limit=0, offset=0, full=False,
                                     include_summary=True, now_dt=None) -> dict:
    """【设备类·接口 1】多实体明细查询（**不聚合**）。

    返回每条 device_history 记录一行，含起止时间、时长、用电量、是否运行中。
    支持按实体过滤 + 指定日期/时间段；按 on_time 倒序（最新在前）。

    参数：
      entity_ids → 多实体（空 = 全部）
      start/end  → 时间段（可单边）；date/month/year → 指定某日/某月/某年
      limit/offset → 分页（limit=0 表示不限）
      full       → True 返回**全部字段**（device_history 全列 + 计算字段），
                   否则只返回精简字段（entity_id/name/room/on_time/off_time/
                   duration_hour/energy_kwh/running）

    full=True 时额外字段：
      id, on_power, off_power, energy_consumed, duration(秒), cross_day,
      state_attr(解析后的 JSON 数组), now_kwh, on_user, off_user,
      on_snapshot, off_snapshot, power_entity, power_rating
    返回：
      { full, range, entity_count, total, returned, limit, offset,
        summary:{ totals:{count,duration_hour,energy_kwh,running_count,
                          entity_count},
                  entities:[{entity_id,name,room,count,duration_hour,
                             energy_kwh,running_count}] },
        records[] }

    注意：summary 是针对**全量匹配记录**（不受 limit/offset 影响）的合计，
    因为分页只用于翻看明细，合计应始终反映整个查询范围。
    """
    entity_ids = [x for x in (entity_ids or []) if x]
    if now_dt is None:
        now_dt = datetime.now()
    conds, params, label = _usage_range_params(
        entity_ids, start=start, end=end, date=date, month=month, year=year)

    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if full:
            # 全字段：device_history 全列 + entity_configs 补充字段。
            # 注意：
            #  · room 用 COALESCE 合并到**原名**（dh.room 可能为空）
            #  · power_entity / power_rating 只存在于 entity_configs，
            #    这里补成**原名**输出，因为 _row_running_usage 依赖这两个键名
            #    计算运行中用电；切勿改成 cfg_xxx 别名，否则 helper 取键报错。
            rows = conn.execute(
                f"SELECT dh.*, "
                f"  COALESCE(NULLIF(dh.room, ''), ec.room, '') AS room, "
                f"  COALESCE(ec.power_entity, '') AS power_entity, "
                f"  COALESCE(ec.power_rating, 0) AS power_rating "
                f"FROM {TABLE_DEVICE_HISTORY} dh "
                f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
                f"{where} "
                f"ORDER BY dh.on_time DESC",
                params,
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT dh.entity_id AS entity_id, MAX(dh.name) AS name, "
                f"  MAX(ec.room) AS room, "
                f"  dh.on_time AS on_time, dh.off_time AS off_time, "
                f"  dh.duration AS duration, dh.energy_consumed AS energy_consumed, "
                f"  dh.on_power AS on_power, dh.now_kwh AS now_kwh, "
                f"  MAX(ec.power_entity) AS power_entity, MAX(ec.power_rating) AS power_rating "
                f"FROM {TABLE_DEVICE_HISTORY} dh "
                f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
                f"{where} "
                f"GROUP BY dh.entity_id, dh.on_time, dh.off_time, dh.duration, "
                f"  dh.energy_consumed, dh.on_power, dh.now_kwh "
                f"ORDER BY dh.on_time DESC",
                params,
            ).fetchall()
    finally:
        conn.close()

    recs = []
    for r in rows:
        info = _row_running_usage(r, now_dt)
        if info is None:
            continue
        d = dict(r)
        if full:
            # room / power_entity / power_rating 已在 SQL 侧合并到原名
            # state_attr 字符串 → JSON 数组（与 device_history 接口一致）
            sa = d.get("state_attr")
            if sa:
                try:
                    d["state_attr"] = json.loads(sa)
                except (json.JSONDecodeError, TypeError):
                    d["state_attr"] = []
            else:
                d["state_attr"] = []
            # 计算字段
            d["duration_hour"] = round(float(info["dur_s"]) / 3600.0, 2)
            d["energy_kwh"] = round(float(info["ene"]), 4) if info["has_ene"] else None
            d["running"] = info["running"]
        else:
            d = {
                "entity_id": d["entity_id"],
                "name": d.get("name") or "",
                "room": d.get("room") or "",
                "on_time": d.get("on_time") or "",
                "off_time": d.get("off_time") or "",
                "duration_hour": round(float(info["dur_s"]) / 3600.0, 2),
                "energy_kwh": round(float(info["ene"]), 4) if info["has_ene"] else None,
                "running": info["running"],
            }
        recs.append(d)

    # 合计节点：基于**全量匹配记录**（分页前）计算，含每实体合计 + 全局总计。
    # 单条记录的 running 只表示"该次会话仍在进行"，无法直接相加，
    # 因此这里额外给出 running_count（当前仍在运行的会话条数）。
    # include_summary=False 时跳过计算（纯明细场景可减小响应体积）。
    agg: dict = {}
    for rec in (recs if include_summary else []):
        eid = rec["entity_id"]
        b = agg.setdefault(eid, {
            "entity_id": eid,
            "name": rec.get("name", ""), "room": rec.get("room", ""),
            "count": 0, "duration_hour": 0.0, "energy_kwh": 0.0,
            "has_ene": False, "running_count": 0,
        })
        b["count"] += 1
        b["duration_hour"] = round(b["duration_hour"] + float(rec.get("duration_hour") or 0), 2)
        if rec.get("energy_kwh") is not None:
            b["energy_kwh"] = round(b["energy_kwh"] + float(rec["energy_kwh"]), 4)
            b["has_ene"] = True
        if rec.get("running"):
            b["running_count"] += 1
        if rec.get("name"):
            b["name"] = rec["name"]
        if rec.get("room"):
            b["room"] = rec["room"]

    sum_entities = []
    for b in agg.values():
        sum_entities.append({
            "entity_id": b["entity_id"], "name": b["name"], "room": b["room"],
            "count": b["count"], "duration_hour": b["duration_hour"],
            "energy_kwh": b["energy_kwh"] if b["has_ene"] else None,
            "running_count": b["running_count"],
        })
    sum_entities.sort(key=lambda d: (d["duration_hour"], d["energy_kwh"] or 0),
                      reverse=True)
    any_ene = any(e["energy_kwh"] is not None for e in sum_entities)
    summary = {
        "totals": {
            "count": sum(int(e["count"]) for e in sum_entities),
            "duration_hour": round(sum(float(e["duration_hour"]) for e in sum_entities), 2),
            "energy_kwh": (round(sum(float(e["energy_kwh"] or 0) for e in sum_entities), 4)
                           if any_ene else None),
            "entity_count": len(sum_entities),
            "running_count": sum(int(e["running_count"]) for e in sum_entities),
        },
        "entities": sum_entities,
    }

    total = len(recs)
    if offset and offset > 0:
        recs = recs[offset:]
    if limit and limit > 0:
        recs = recs[:limit]
    out = {
        "full": bool(full),
        "range": {"start": start, "end": end, "date": date,
                  "month": month, "year": year, "label": label},
        "entity_count": summary["totals"]["entity_count"] or len({r["entity_id"] for r in recs}) or len(entity_ids),
        "total": total,
        "returned": len(recs),
        "limit": limit, "offset": offset,
        "records": recs,
    }
    if include_summary:
        out["summary"] = summary
    return out


def compute_device_usage_total_sync(db_path, entity_ids=None,
                                    scope="all", year="", month="", date="",
                                    now_dt=None) -> dict:
    """【设备类·接口 2】多实体合计数据（按 年/月/日/全部）。

    scope 决定聚合范围：
      all（默认，全部时间）| year（需 year）| month（需 year+month）| date（需 date）
    返回每个实体一行合计 + 全局合计，指标口径与 device_history 系列一致：
      count 次数 / duration_hour 时长 / energy_kwh 用电量（无来源为 null）

    返回：
      { scope, range:{...}, entity_count,
        totals:{count, duration_hour, energy_kwh},
        entities:[{entity_id, name, room, count, duration_hour, energy_kwh}] }
    """
    entity_ids = [x for x in (entity_ids or []) if x]
    if now_dt is None:
        now_dt = datetime.now()
    scope = (scope or "all").strip().lower()
    if scope not in ("all", "year", "month", "date"):
        scope = "all"

    # 宽容拼装时间范围：month 支持 "9"（配 year）/"09"/"2026-09" 三种写法
    kw = {}
    month = (month or "").strip()
    year = (year or "").strip()
    if scope == "date" and date:
        kw["date"] = date
    elif scope == "month" and month:
        if len(month) == 7:                       # 已是 YYYY-MM
            kw["month"] = month
        elif month.isdigit() and len(month) <= 2 and year:
            kw["month"] = f"{year}-{int(month):02d}"
        elif month.isdigit() and len(month) <= 2:
            kw["month"] = month                    # 只给 MM → 走 LIKE 'MM-%' 不匹配，退化为 all
            scope = "all"
            kw = {}
        else:
            kw["year"] = year
            scope = "all"
            kw = {}
    elif scope == "year" and year:
        kw["year"] = year
    else:
        scope = "all"

    rows = _fetch_usage_rows(db_path, entity_ids, **kw)
    meta = _dev_meta(db_path, entity_ids or [r["entity_id"] for r in rows])

    agg: dict = {}
    for r in rows:
        info = _row_running_usage(r, now_dt)
        if info is None:
            continue
        eid = r["entity_id"]
        b = agg.setdefault(eid, {"count": 0, "dur_s": 0.0, "ene": 0.0,
                                 "has_ene": False, "running": False})
        b["count"] += 1
        b["dur_s"] += info["dur_s"]
        if info["has_ene"]:
            b["ene"] += info["ene"]
            b["has_ene"] = True
        if info["running"]:
            b["running"] = True

    entities = []
    for eid, b in agg.items():
        m = meta.get(eid, {})
        entities.append({
            "entity_id": eid,
            "name": m.get("name", ""),
            "room": m.get("room", ""),
            "count": b["count"],
            "duration_hour": round(b["dur_s"] / 3600.0, 2),
            "energy_kwh": round(b["ene"], 4) if b["has_ene"] else None,
            "running": b["running"],
        })
    entities.sort(key=lambda d: (d["duration_hour"], d["energy_kwh"] or 0), reverse=True)

    any_ene = any(e["energy_kwh"] is not None for e in entities)
    tot_dur = round(sum(float(e["duration_hour"]) for e in entities), 2)
    tot_cnt = sum(int(e["count"]) for e in entities)
    tot_ene = round(sum(float(e["energy_kwh"] or 0) for e in entities), 4)
    return {
        "scope": scope,
        "range": {"scope": scope, **kw},
        "entity_count": len(entities),
        "totals": {
            "count": tot_cnt, "duration_hour": tot_dur,
            "energy_kwh": tot_ene if any_ene else None,
        },
        "entities": entities,
    }


def compute_device_usage_history_sync(db_path, entity_ids=None,
                                      scope="today", now_dt=None) -> dict:
    """【设备类·接口 3】多实体「历史同期」合计（历史今日 / 历史本月）。

    scope=today → 取往年**同月同日**（不含今年），如 09-11 对应历年 09-11
    scope=month → 取往年**同月**（不含本月/今年），如 9 月对应历年 9 月
    另返回今年同期（year_current）便于对比。

    返回：
      { scope, month_day, current:{label,totals,entity_count},
        history:{ years:n, totals, entities:[{entity_id,name,room,years,
                 count,duration_hour,energy_kwh}] },
        by_year:[{year, totals}] }
    """
    entity_ids = [x for x in (entity_ids or []) if x]
    if now_dt is None:
        now_dt = datetime.now()
    scope = (scope or "today").strip().lower()
    if scope not in ("today", "month"):
        scope = "today"

    mm = now_dt.strftime("%m")
    dd = now_dt.strftime("%d")
    cur_year = str(now_dt.year)

    if scope == "today":
        like_hist = f"%-{mm}-{dd} %"          # 历年同月同日（时刻前有空格，避免 LIKE 歧义）
        like_cur = f"{cur_year}-{mm}-{dd} %"
        month_day = f"{mm}-{dd}"
    else:
        like_hist = f"%-{mm}-%"
        like_cur = f"{cur_year}-{mm}-%"
        month_day = mm

    def _run(like, exclude_year="", only_year=""):
        conds = ["dh.on_time LIKE ?"]
        params: list = [like]
        if entity_ids:
            conds.append(f"dh.entity_id IN ({','.join(['?'] * len(entity_ids))})")
            params.extend(entity_ids)
        if exclude_year:
            conds.append("dh.on_time NOT LIKE ?")
            params.append(f"{exclude_year}-%")
        if only_year:
            conds.append("dh.on_time LIKE ?")
            params.append(f"{only_year}-%")
        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(
                f"SELECT dh.entity_id AS entity_id, MAX(dh.name) AS name, "
                f"  MAX(ec.room) AS room, dh.on_time AS on_time, dh.off_time AS off_time, "
                f"  dh.duration AS duration, dh.energy_consumed AS energy_consumed, "
                f"  dh.on_power AS on_power, dh.now_kwh AS now_kwh, "
                f"  MAX(ec.power_entity) AS power_entity, MAX(ec.power_rating) AS power_rating "
                f"FROM {TABLE_DEVICE_HISTORY} dh "
                f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
                f"WHERE {' AND '.join(conds)} "
                f"GROUP BY dh.entity_id, dh.on_time, dh.off_time, dh.duration, "
                f"  dh.energy_consumed, dh.on_power, dh.now_kwh "
                f"ORDER BY dh.on_time ASC",
                params,
            ).fetchall()
        finally:
            conn.close()

    def _agg(rows):
        out: dict = {}
        for r in rows:
            info = _row_running_usage(r, now_dt)
            if info is None:
                continue
            eid = r["entity_id"]
            b = out.setdefault(eid, {"count": 0, "dur_s": 0.0, "ene": 0.0,
                                     "has_ene": False, "name": r["name"] or "",
                                     "room": r["room"] or "", "years": set()})
            b["count"] += 1
            b["dur_s"] += info["dur_s"]
            if info["has_ene"]:
                b["ene"] += info["ene"]
                b["has_ene"] = True
            if r["name"]:
                b["name"] = r["name"]
            if r["room"]:
                b["room"] = r["room"]
            ts = str(r["on_time"] or "")[:4]
            if ts.isdigit():
                b["years"].add(int(ts))
        return out

    hist_rows = _run(like_hist, exclude_year=cur_year)
    cur_rows = _run(like_cur, only_year=cur_year)
    hist, cur = _agg(hist_rows), _agg(cur_rows)

    def _pack(d):
        ents = []
        for eid, b in d.items():
            ents.append({
                "entity_id": eid, "name": b["name"], "room": b["room"],
                "years": sorted(b["years"]),
                "count": b["count"],
                "duration_hour": round(b["dur_s"] / 3600.0, 2),
                "energy_kwh": round(b["ene"], 4) if b["has_ene"] else None,
            })
        ents.sort(key=lambda x: (x["duration_hour"], x["energy_kwh"] or 0), reverse=True)
        any_e = any(e["energy_kwh"] is not None for e in ents)
        return ents, {
            "count": sum(e["count"] for e in ents),
            "duration_hour": round(sum(e["duration_hour"] for e in ents), 2),
            "energy_kwh": round(sum(float(e["energy_kwh"] or 0) for e in ents), 4) if any_e else None,
        }

    h_ents, h_tot = _pack(hist)
    c_ents, c_tot = _pack(cur)

    # 逐年合计
    year_agg: dict = {}
    for r in hist_rows:
        info = _row_running_usage(r, now_dt)
        if info is None:
            continue
        y = str(r["on_time"] or "")[:4]
        if not y.isdigit():
            continue
        b = year_agg.setdefault(int(y), {"count": 0, "dur_s": 0.0, "ene": 0.0, "has_ene": False})
        b["count"] += 1
        b["dur_s"] += info["dur_s"]
        if info["has_ene"]:
            b["ene"] += info["ene"]
            b["has_ene"] = True
    by_year = [{
        "year": y,
        "totals": {
            "count": v["count"],
            "duration_hour": round(v["dur_s"] / 3600.0, 2),
            "energy_kwh": round(v["ene"], 4) if v["has_ene"] else None,
        },
    } for y, v in sorted(year_agg.items())]

    return {
        "scope": scope,
        "month_day": month_day,
        "current": {"label": cur_year if scope == "month" else f"{cur_year}-{month_day}",
                    "entity_count": len(c_ents), "totals": c_tot, "entities": c_ents},
        "history": {"years": len({y for e in h_ents for y in e["years"]}),
                    "entity_count": len(h_ents), "totals": h_tot,
                    "entities": h_ents, "by_year": by_year},
    }


def compute_device_usage_avg_sync(db_path, entity_ids=None,
                                  start="", end="", date="", month="", year="",
                                  now_dt=None) -> dict:
    """【设备类·接口 4】多实体平均指标。

    返回每个实体的：
      avg_daily_count   平均每日使用次数（= 次数 / 有数据天数）
      avg_daily_hour    平均每日使用时长（小时，对外命名 avg_daily_duration_hour）
      avg_per_count_hour 平均每次时长（小时，= 总时长 / 次数）
      days_with_data    参与统计的天数（按实际出现记录的日期数）
      span_days         首末记录跨越的自然天数（用于对比口径）
    全局平均按**加权**计算（总时长/总次数、总次数/总天数），而非各实体简单平均。

    返回：
      { range, entity_count,
        totals:{count, duration_hour, energy_kwh_days,
                avg_daily_count, avg_daily_duration_hour, avg_per_count_hour},
        entities:[{entity_id,name,room,count,active_days,duration_hour,
                   avg_daily_count,avg_daily_duration_hour,avg_per_count_hour}] }
    """
    entity_ids = [x for x in (entity_ids or []) if x]
    if now_dt is None:
        now_dt = datetime.now()
    rows = _fetch_usage_rows(db_path, entity_ids, start=start, end=end,
                             date=date, month=month, year=year)
    meta = _dev_meta(db_path, entity_ids or [r["entity_id"] for r in rows])

    agg: dict = {}
    for r in rows:
        info = _row_running_usage(r, now_dt)
        if info is None:
            continue
        eid = r["entity_id"]
        day = str(r["on_time"] or "")[:10]
        b = agg.setdefault(eid, {"count": 0, "dur_s": 0.0, "ene": 0.0,
                                 "has_ene": False, "days": set(), "all_days": set()})
        b["count"] += 1
        b["dur_s"] += info["dur_s"]
        if info["has_ene"]:
            b["ene"] += info["ene"]
            b["has_ene"] = True
        if len(day) == 10:
            b["days"].add(day)
        if len(day) == 10:
            b["all_days"].add(day)

    entities = []
    for eid, b in agg.items():
        m = meta.get(eid, {})
        n = b["count"]
        days = len(b["days"]) or 0
        dur_h = round(b["dur_s"] / 3600.0, 2)
        entities.append({
            "entity_id": eid,
            "name": m.get("name", ""),
            "room": m.get("room", ""),
            "count": n,
            "active_days": days,
            "duration_hour": dur_h,
            "energy_kwh": round(b["ene"], 4) if b["has_ene"] else None,
            "avg_daily_count": round(n / days, 2) if days else None,
            "avg_daily_duration_hour": round(dur_h / days, 2) if days else None,
            "avg_per_count_hour": round(dur_h / n, 2) if n else None,
        })
    entities.sort(key=lambda d: (d["duration_hour"], d["count"]), reverse=True)

    # 全局：按天数并集算"平均每日"，按总次数算"平均每次"
    all_days: set = set()
    for b in agg.values():
        all_days |= b["all_days"]
    t_cnt = sum(e["count"] for e in entities)
    t_dur = round(sum(e["duration_hour"] for e in entities), 2)
    t_days = len(all_days)
    any_e = any(e["energy_kwh"] is not None for e in entities)
    return {
        "range": {"start": start, "end": end, "date": date,
                  "month": month, "year": year,
                  "label": _usage_range_params([], start, end, date, month, year)[2]},
        "entity_count": len(entities),
        "totals": {
            "count": t_cnt,
            "duration_hour": t_dur,
            "active_days": t_days,
            "energy_kwh": round(sum(float(e["energy_kwh"] or 0) for e in entities), 4) if any_e else None,
            "avg_daily_count": round(t_cnt / t_days, 2) if t_days else None,
            "avg_daily_duration_hour": round(t_dur / t_days, 2) if t_days else None,
            "avg_per_count_hour": round(t_dur / t_cnt, 2) if t_cnt else None,
        },
        "entities": entities,
    }


def compute_power_energy_multi_sync(db_path, entity_ids=None,
                                    bucket="day", view="entity",
                                    start="", end="", date="", month="", year="",
                                    include_devices=True) -> dict:
    """多实体用电量（power_energy_daily）多维聚合，支持两种返回结构。

    数据源：power_energy_daily（按天存储的 kwh），LEFT JOIN power_meter_configs
    取 device_name / room / id_slug / daily_entity_id（配置缺失时回退日表自带值）。

    参数：
      entity_ids → 多个实体（逗号分隔已在调用方解析）；为空 = 全部实体
      bucket     → 聚合维度：day(YYYY-MM-DD) | month(YYYY-MM) | year(YYYY)
      view       → 返回结构：
                     entity（默认）→ "实体 → 时间桶"：entities[{entity_id,...,series[],totals}]
                     date         → "时间桶 → 实体"：dates[{key,...,devices[],totals}]
      start/end  → 日期区间（可单边）；与 date/month/year 互斥，优先级最高
      date/month/year → 指定某日 / 某月 / 某年（优先级递减）
      不传任何时间参数 = 全部时间

    返回：
      {view, bucket, range:{start,end,date,month,year,label},
       entity_count, totals:{kwh, day_count, entity_count},
       entities:[...] 或 dates:[...]}
    """
    if bucket not in ("day", "month", "year"):
        bucket = "day"
    if view not in ("entity", "date"):
        view = "entity"
    entity_ids = [x for x in (entity_ids or []) if x]

    # --- 时间过滤（start/end > date > month > year；全空 = 全部） ---
    conds: list = []
    params: list = []
    label = ""
    if start or end:
        if start:
            conds.append("de.date >= ?")
            params.append(start)
        if end:
            conds.append("de.date <= ?")
            params.append(end)
        label = f"{start or ''}~{end or ''}"
    elif date:
        conds.append("de.date = ?")
        params.append(date)
        label = date
    elif month:
        conds.append("de.date LIKE ?")
        params.append(f"{month}-%")
        label = month
    elif year:
        conds.append("de.date LIKE ?")
        params.append(f"{year}-%")
        label = year
    if entity_ids:
        conds.append(f"de.entity_id IN ({','.join(['?'] * len(entity_ids))})")
        params.extend(entity_ids)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""

    # 时间桶表达式（SQLite substr，uniform 长度便于字符串排序）
    bucket_expr = {
        "day": "de.date",
        "month": "substr(de.date, 1, 7)",
        "year": "substr(de.date, 1, 4)",
    }[bucket]

    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        # 逐条明细：实体 × 时间桶（同时拿到展示用元信息）
        rows = conn.execute(
            f"SELECT de.entity_id AS entity_id, "
            f"  COALESCE(NULLIF(mc.device_name, ''), de.device_name, '') AS device_name, "
            f"  COALESCE(NULLIF(mc.room, ''), de.room, '') AS room, "
            f"  COALESCE(mc.id_slug, '') AS id_slug, "
            f"  COALESCE(NULLIF(de.daily_entity_id, ''), mc.daily_entity_id, '') AS daily_entity_id, "
            f"  {bucket_expr} AS bucket, "
            f"  ROUND(SUM(de.kwh), 4) AS kwh, "
            f"  COUNT(*) AS day_count "
            f"FROM {TABLE_POWER_ENERGY_DAILY} de "
            f"LEFT JOIN {TABLE_POWER_METER_CONFIGS} mc ON de.entity_id = mc.entity_id "
            f"{where} "
            f"GROUP BY de.entity_id, bucket "
            f"ORDER BY de.entity_id ASC, bucket ASC",
            params,
        ).fetchall()
        entries = [dict(r) for r in rows]
    finally:
        conn.close()

    # --- 汇总 ---
    grand = round(sum(float(e.get("kwh") or 0.0) for e in entries), 4)
    all_days = sum(int(e.get("day_count") or 0) for e in entries)
    range_info = {"start": start, "end": end, "date": date,
                  "month": month, "year": year, "label": label}

    if view == "date":
        # 时间桶 → 实体
        buckets: dict = {}
        for e in entries:
            b = buckets.setdefault(e["bucket"], {
                "key": e["bucket"], "totals": {"kwh": 0.0, "day_count": 0},
                "devices": [], "_idx": {},
            })
            kwh = round(float(e.get("kwh") or 0.0), 4)
            b["totals"]["kwh"] = round(b["totals"]["kwh"] + kwh, 4)
            b["totals"]["day_count"] += int(e.get("day_count") or 0)
            item = {
                "entity_id": e["entity_id"],
                "device_name": e.get("device_name", ""),
                "room": e.get("room", ""),
                "id_slug": e.get("id_slug", ""),
                "daily_entity_id": e.get("daily_entity_id", ""),
                "kwh": kwh,
                "day_count": int(e.get("day_count") or 0),
            }
            b["devices"].append(item)
            b["_idx"][e["entity_id"]] = len(b["devices"]) - 1
        dates = []
        for key in sorted(buckets.keys(), reverse=True):
            b = buckets.pop(key)
            b["devices"].sort(key=lambda d: (-float(d.get("kwh") or 0), d["entity_id"]))
            b["device_count"] = len(b["devices"])
            b["totals"]["entity_count"] = b["device_count"]
            b["totals"]["kwh"] = round(b["totals"]["kwh"], 4)
            b.pop("_idx", None)
            if not include_devices:
                b.pop("devices", None)
            dates.append(b)
        return {
            "view": "date", "bucket": bucket, "range": range_info,
            "entity_count": len({e["entity_id"] for e in entries}),
            "totals": {"kwh": grand, "day_count": all_days,
                       "bucket_count": len(dates),
                       "entity_count": len({e["entity_id"] for e in entries})},
            "dates": dates,
        }

    # 实体 → 时间桶（默认）
    ents: dict = {}
    for e in entries:
        it = ents.setdefault(e["entity_id"], {
            "entity_id": e["entity_id"],
            "device_name": e.get("device_name", ""),
            "room": e.get("room", ""),
            "id_slug": e.get("id_slug", ""),
            "daily_entity_id": e.get("daily_entity_id", ""),
            "totals": {"kwh": 0.0, "day_count": 0},
            "series": [],
        })
        kwh = round(float(e.get("kwh") or 0.0), 4)
        it["totals"]["kwh"] = round(it["totals"]["kwh"] + kwh, 4)
        it["totals"]["day_count"] += int(e.get("day_count") or 0)
        # device_name/room 取最新非空值（同一实体在不同日行可能补填过）
        if e.get("device_name"):
            it["device_name"] = e["device_name"]
        if e.get("room"):
            it["room"] = e["room"]
        it["series"].append({
            "key": e["bucket"], "kwh": kwh,
            "day_count": int(e.get("day_count") or 0),
        })
    entities = sorted(ents.values(),
                      key=lambda d: (-float(d["totals"]["kwh"]), d["entity_id"]))
    return {
        "view": "entity", "bucket": bucket, "range": range_info,
        "entity_count": len(entities),
        "totals": {"kwh": grand, "day_count": all_days,
                   "entity_count": len(entities)},
        "entities": entities,
    }


def compute_entities_period_agg_sync(db_path, entity_ids=None, bucket="day",
                                     view="entity",
                                     start="", end="", date="", month="", year="",
                                     now_dt=None) -> dict:
    """多实体按 日/月/年 汇聚，含运行中设备，支持两种返回结构。

    运行中设备（on_time 非空 off_time 空）：时长 end=当前时间；
    用电 ①now_kwh-on_power ②固定功率(W)/1000×A ③无来源 → 该实体系列/合计为空值。
    bucket: day(YYYY-MM-DD) | month(YYYY-MM) | year(YYYY)。
    view（返回结构）：
      entity（默认）→ "实体→日期"：entities[].series[]（向后兼容原结构）
      date         → "日期→实体"：dates[] 唯一，每个 key 下 devices[] 每实体含
                     count/duration_hour/energy_kwh/running（running=该段存在运行中设备）
    时间范围优先级 start/end > date > month > year；entity_ids 为空 = 全部实体。
    """
    if bucket not in ("day", "month", "year"):
        raise ValueError("bucket 需为 day|month|year")
    if view not in ("entity", "date"):
        raise ValueError("view 需为 entity|date")
    if now_dt is None:
        now_dt = datetime.now()
    eids = [x.strip() for x in (entity_ids or []) if (x or "").strip()]
    rows = _fetch_usage_rows(db_path, eids, start, end, date, month, year)

    # 每 (实体,key) 桶（记录 running）+ 实体级别来源/名称
    buckets: dict[tuple, dict] = {}
    ent_name: dict[str, str] = {}
    ent_src: dict[str, bool] = {}
    for r in rows:
        eid = (r["entity_id"] or "").strip()
        if not eid:
            continue
        ent_name.setdefault(eid, (r["name"] or "").strip() or eid)
        use = _row_running_usage(r, now_dt)
        if use is None:
            continue
        on_key = (r["on_time"] or "")[:10]
        if bucket == "month":
            on_key = on_key[:7]
        elif bucket == "year":
            on_key = on_key[:4]
        if not on_key:
            continue
        if use["has_ene"]:
            ent_src[eid] = True
        key = (eid, on_key)
        b = buckets.get(key)
        if b is None:
            b = {"count": 0, "dur_s": 0.0, "ene": 0.0, "running": False}
            buckets[key] = b
        b["count"] += 1
        b["dur_s"] += use["dur_s"]
        b["ene"] += use["ene"]
        if use["running"]:
            b["running"] = True

    # 汇总：实体级聚合 + 日期级聚合
    ent_data: dict[str, dict] = {}
    date_data: dict[str, dict] = {}
    for (eid, on_key), b in buckets.items():
        ed = ent_data.setdefault(eid, {"count": 0, "dur_s": 0.0, "ene": 0.0,
                                       "series": {}})
        ed["count"] += b["count"]
        ed["dur_s"] += b["dur_s"]
        ed["ene"] += b["ene"]
        ed["series"][on_key] = b
        if view == "date":
            dd = date_data.setdefault(on_key, {"devices": {}})
            dev_b = dd["devices"].setdefault(eid, {
                "count": 0, "dur_s": 0.0, "ene": 0.0, "running": False})
            dev_b["count"] += b["count"]
            dev_b["dur_s"] += b["dur_s"]
            dev_b["ene"] += b["ene"]
            dev_b["running"] = dev_b["running"] or b["running"]

    t_count = 0
    t_dur = 0.0
    t_ene = 0.0
    t_src = False

    if view == "date":
        # 日期→实体：日期唯一，其下每个实体含 用电量/时长/条数 + running 标记
        dates = []
        for k in sorted(date_data):
            dd = date_data[k]
            d_count = 0
            d_dur = 0.0
            d_ene = 0.0
            d_src = False
            devices = []
            for eid in sorted(dd["devices"], key=lambda x: (ent_name.get(x, x) or "")):
                db = dd["devices"][eid]
                src = ent_src.get(eid, False)
                d_count += db["count"]
                d_dur += db["dur_s"]
                d_ene += db["ene"]
                if src:
                    d_src = True
                devices.append({
                    "entity_id": eid,
                    "name": ent_name.get(eid, eid),
                    "count": db["count"],
                    "duration_hour": round(db["dur_s"] / 3600.0, 2),
                    "energy_kwh": round(db["ene"], 4) if src else None,
                    "running": db["running"],
                })
            devices.sort(key=lambda d: d["duration_hour"], reverse=True)
            if d_src:
                t_src = True
            t_count += d_count
            t_dur += d_dur
            t_ene += d_ene
            dates.append({
                "key": k,
                "count": d_count,
                "duration_hour": round(d_dur / 3600.0, 2),
                "energy_kwh": round(d_ene, 4) if d_src else None,
                "devices": devices,
            })
        _c, _p, label = _usage_range_params(eids, start, end, date, month, year)
        return {
            "bucket": bucket,
            "view": "date",
            "entity_ids": eids or None,
            "range": label or None,
            "totals": {
                "count": t_count,
                "duration_hour": round(t_dur / 3600.0, 2),
                "energy_kwh": round(t_ene, 4) if t_src else None,
            },
            "dates": dates,
        }

    # 实体→日期（默认，结构不变）
    entities = []
    for eid in sorted(ent_data, key=lambda x: (ent_name.get(x, x) or "")):
        ed = ent_data[eid]
        src = ent_src.get(eid, False)
        if src:
            t_src = True
        t_count += ed["count"]
        t_dur += ed["dur_s"]
        t_ene += ed["ene"]
        series = []
        for k in sorted(ed["series"]):
            s = ed["series"][k]
            series.append({"key": k, "count": s["count"],
                           "duration_hour": round(s["dur_s"] / 3600.0, 2),
                           "energy_kwh": round(s["ene"], 4) if src else None})
        entities.append({
            "entity_id": eid,
            "name": ent_name.get(eid, eid),
            "count": ed["count"],
            "duration_hour": round(ed["dur_s"] / 3600.0, 2),
            "energy_kwh": round(ed["ene"], 4) if src else None,
            "series": series,
        })

    _c, _p, label = _usage_range_params(eids, start, end, date, month, year)
    return {
        "bucket": bucket,
        "view": "entity",
        "entity_ids": eids or None,
        "range": label or None,
        "totals": {
            "count": t_count,
            "duration_hour": round(t_dur / 3600.0, 2),
            "energy_kwh": round(t_ene, 4) if t_src else None,
        },
        "entities": entities,
    }


def compute_entities_dates_sync(db_path, entity_ids=None,
                                start="", end="", date="", month="", year="",
                                group="all") -> dict:
    """多实体：返回哪些日期有开启数据（含运行中设备，其 on_time 即开启日）。

    entity_ids 为空 = 全部实体。

    group 分组方式（5 种）：
      all    ① 合并返回：去重日期总表 `all_dates` + 每实体日期
      entity ② 按实体分组：`entities[].dates`（与上一版 group=1 等价）
      count  ③ **按日期数量返回**：把"当天有数据的实体数"相同的日期聚成一组，
               返回 `count_groups:[{date_count, dates[], date_total}]`
               另附 `date_counts`（每个日期 → 当天实体数）速查表
      both   ④ **按日期数量 + 实体返回**：在 ③ 的基础上，每组日期再带出
               当天具体是哪些实体（`details[]` / `entities[]`）
      simple ⑤ **极简返回**：直接给 `[{date, count}]` 扁平数组（`list`），
               `count` = 当天有数据的实体数，按日期倒序，开箱即用

    注：为向后兼容，group 仍接受布尔式写法 `1`(→entity) / `0`(→all)。

    返回（按 group 逐项出现）：
      { entity_ids, range, group,
        all_count, all_dates,                     # all / entity
        entities:[{entity_id,name,count,dates}],  # all / entity / both
        date_counts:{date:entity_count},           # count / both
        count_groups:[{date_count, dates:[], date_total, entities?}],
        list:[{date, count}] }                     # simple
    """
    # 兼容旧的 0/1 写法
    g = str(group if group is not None else "all").strip().lower()
    if g in ("1", "true", "yes"):
        g = "entity"
    elif g in ("0", "false", "no", ""):
        g = "all"
    if g not in ("all", "entity", "count", "both", "simple"):
        g = "all"

    eids = [x.strip() for x in (entity_ids or []) if (x or "").strip()]
    rows = _fetch_usage_rows(db_path, eids, start, end, date, month, year)

    # date -> {entity_id: name}
    date_ents: dict[str, dict] = {}
    # entity_id -> {name, date_set}
    ent_map: dict[str, dict] = {}
    for r in rows:
        eid = (r["entity_id"] or "").strip()
        d = (r["on_time"] or "")[:10]
        if not eid or not d:
            continue
        nm = (r["name"] or "").strip() or eid
        date_ents.setdefault(d, {})[eid] = nm
        em = ent_map.setdefault(eid, {"entity_id": eid, "name": nm, "date_set": set()})
        em["date_set"].add(d)

    all_dates = sorted(date_ents.keys())
    date_counts = {d: len(date_ents[d]) for d in all_dates}

    entities = []
    for eid in sorted(ent_map):
        em = ent_map[eid]
        entities.append({
            "entity_id": eid,
            "name": em["name"],
            "count": len(em["date_set"]),
            "dates": sorted(em["date_set"]),
        })

    _c, _p, label = _usage_range_params(eids, start, end, date, month, year)
    out: dict = {
        "entity_ids": eids or None,
        "range": label or None,
        "group": g,
    }

    if g in ("all", "entity"):
        out["all_count"] = len(all_dates)
        out["all_dates"] = all_dates
        out["entities"] = entities
        return out

    # ---- group=simple：极简 [{date, count}]（日期倒序） ----
    if g == "simple":
        out["date_count"] = len(all_dates)
        out["list"] = [{"date": d, "count": date_counts[d]}
                       for d in sorted(all_dates, reverse=True)]
        return out

    # ---- group=count / both：按"当天有数据的实体数"分组 ----
    buckets: dict[int, list] = {}
    for d in all_dates:
        buckets.setdefault(date_counts[d], []).append(d)

    count_groups = []
    for n in sorted(buckets.keys()):          # 数量升序，便于看"只有1台"到"全部"
        ds = sorted(buckets[n], reverse=True)  # 组内日期倒序（最新在前）
        g_obj: dict = {
            "date_count": n,
            "date_total": len(ds),
            "dates": ds,
        }
        if g == "both":
            # 该组每个日期对应的实体明细（组内实体集合并集，便于一眼看清涉及哪些设备）
            per_date = []
            union: dict = {}
            for d in ds:
                ents = [{"entity_id": e, "name": date_ents[d][e]}
                        for e in sorted(date_ents[d])]
                per_date.append({"date": d, "entity_count": len(ents), "entities": ents})
                for e, nm in date_ents[d].items():
                    union.setdefault(e, {"entity_id": e, "name": nm, "date_count": 0})
                    union[e]["date_count"] += 1
            g_obj["details"] = per_date
            ue = sorted(union.values(), key=lambda x: (-x["date_count"], x["entity_id"]))
            g_obj["entities"] = ue
            g_obj["entity_count"] = len(ue)
        count_groups.append(g_obj)

    out["date_counts"] = date_counts
    out["count_groups"] = count_groups
    if g == "both":
        out["entities"] = entities           # 同时保留按实体的汇总，便于交叉查看
    return out


def compute_entities_hours_sync(db_path, entity_ids=None,
                                start="", end="", date="", month="", year="",
                                now_dt=None) -> dict:
    """多实体：时段(小时 0-23)分布——按实体分组 + 全部合并，两种一起返回。

    复用与单实体 entity_hour_dist 完全一致的行级口径：
      - 精确拆分到跨越小时；运行中设备 end=当前时间
      - 用电按各小时实际秒数占比均摊整段（方案 A）；无用电来源实体能源为 None
    返回：
      { entity_ids, range,
        merged: {totals, hours:[{hour,count,duration_hour,energy_kwh}]},
        entities: [{entity_id, name, totals, hours:[...]}] }
    """
    if now_dt is None:
        now_dt = datetime.now()
    eids = [x.strip() for x in (entity_ids or []) if (x or "").strip()]
    rows = _fetch_usage_rows(db_path, eids, start, end, date, month, year)
    ent_name: dict[str, str] = {}

    # merged / per-entity 小时桶（0-23）与来源标记
    m_cnt = [0] * 24
    m_dur = [0.0] * 24
    m_ene = [0.0] * 24
    m_src = False
    per: dict[str, dict] = {}

    for r in rows:
        eid = (r["entity_id"] or "").strip()
        if not eid:
            continue
        ent_name.setdefault(eid, (r["name"] or "").strip() or eid)
        on_dt = _parse_dt(r["on_time"] or "")
        if on_dt is None:
            continue
        use = _row_running_usage(r, now_dt)
        if use is None:
            continue
        if use["has_ene"]:
            m_src = True

        pe = per.setdefault(eid, {
            "cnt": [0] * 24, "dur": [0.0] * 24, "ene": [0.0] * 24, "src": False,
        })
        if use["has_ene"]:
            pe["src"] = True
        pe["cnt"][on_dt.hour] += 1
        m_cnt[on_dt.hour] += 1

        dur_total = use["dur_s"]
        cur = on_dt
        while cur < use["end_dt"]:
            h = cur.hour
            hour_end = (cur.replace(minute=0, second=0, microsecond=0)
                        + timedelta(hours=1))
            if hour_end > use["end_dt"]:
                hour_end = use["end_dt"]
            seg = (hour_end - cur).total_seconds()
            if seg > 0:
                pe["dur"][h] += seg
                m_dur[h] += seg
                if use["has_ene"] and dur_total > 0:
                    val = use["ene"] * (seg / dur_total)
                    pe["ene"][h] += val
                    m_ene[h] += val
            cur = hour_end

    def _pack(tot_cnt, tot_dur, tot_ene, cnt, dur, ene, src_ok):
        hours = []
        for h in range(24):
            if cnt[h] > 0 or dur[h] > 0:
                hours.append({"hour": h, "count": cnt[h],
                              "duration_hour": round(dur[h] / 3600.0, 2),
                              "energy_kwh": round(ene[h], 4) if src_ok else None})
        return {
            "totals": {"count": sum(cnt),
                       "duration_hour": round(sum(dur) / 3600.0, 2),
                       "energy_kwh": round(sum(ene), 4) if src_ok else None},
            "hours": hours,
        }

    merged = _pack(sum(m_cnt), sum(m_dur), sum(m_ene), m_cnt, m_dur, m_ene, m_src)
    entities = []
    for eid in sorted(per, key=lambda x: (ent_name.get(x, x) or "")):
        p = per[eid]
        entities.append({
            "entity_id": eid,
            "name": ent_name.get(eid, eid),
            **_pack(sum(p["cnt"]), sum(p["dur"]), sum(p["ene"]),
                    p["cnt"], p["dur"], p["ene"], p["src"]),
        })

    _c, _p, label = _usage_range_params(eids, start, end, date, month, year)
    return {"entity_ids": eids or None, "range": label or None,
            "merged": merged, "entities": entities}


def compute_entities_grid_hours_sync(db_path, entity_ids=None, dim="week",
                                     start="", end="", date="", month="",
                                     year="", group=0,
                                     now_dt=None) -> dict:
    """多实体 × 时间段 ×「分组维度 × 24 小时」聚合使用情况（通用网格）。

    dim（分组维度）：
      week  → 星期几（0=周一…6=周日，7 格）
      month → 月份 1–12（跨年同名月份合并，12 格）
      day   → 几号 1–31（跨月同号合并，31 格）
    行级口径与 entity_hour_dist / entities_hours_agg 完全一致：
      - 逐小时精确拆分（跨小时/跨天按真实时间切段，各段归其自然时刻的维度格+小时）
      - 运行中设备（on_time 非空 off_time 空）end=当前时间
      - 用电按各小时实际秒数占比均摊整段（方案 A）；无来源实体能源为 None
      - count（开启次数）按开机时刻所在的 维度格+小时 归属
    hours 固定输出 0-23 全部 24 项（无数据为 0），便于前端 N×24 网格直接渲染。
    group=1 → 每个维度格另含 devices[]（按实体分组的 totals/hours）
    返回：{entity_ids, range, dim, group, totals,
           cells: [{index, label, totals, hours:[{hour,count,duration_hour,energy_kwh}], devices?}]}
    """
    if now_dt is None:
        now_dt = datetime.now()
    dim = (dim or "week").strip().lower()
    if dim not in ("week", "month", "day"):
        raise ValueError("dim 需为 week|month|day")
    eids = [x.strip() for x in (entity_ids or []) if (x or "").strip()]
    want_group = bool(group)

    if dim == "week":
        size = 7
        labels = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
    elif dim == "month":
        size = 12
        labels = tuple(f"{i}月" for i in range(1, 13))
    else:
        size = 31
        labels = tuple(f"{i}号" for i in range(1, 32))

    def _dim_index(dt_obj) -> int:
        if dim == "week":
            return dt_obj.weekday()
        if dim == "month":
            return dt_obj.month - 1
        return dt_obj.day - 1

    rows = _fetch_usage_rows(db_path, eids, start, end, date, month, year)
    ent_name: dict[str, str] = {}

    def _blank():
        return {"cnt": [0] * 24, "dur": [0.0] * 24, "ene": [0.0] * 24, "src": False}

    grid = [_blank() for _ in range(size)]
    per: dict[str, list] = {}   # eid → [size 个 blank]
    all_src = False

    for r in rows:
        eid = (r["entity_id"] or "").strip()
        if not eid:
            continue
        ent_name.setdefault(eid, (r["name"] or "").strip() or eid)
        on_dt = _parse_dt(r["on_time"] or "")
        if on_dt is None:
            continue
        use = _row_running_usage(r, now_dt)
        if use is None:
            continue
        if use["has_ene"]:
            all_src = True

        idx = _dim_index(on_dt)
        gb = grid[idx]
        if use["has_ene"]:
            gb["src"] = True
        gb["cnt"][on_dt.hour] += 1

        pb = None
        if want_group:
            plist = per.setdefault(eid, [_blank() for _ in range(size)])
            pb = plist[idx]
            if use["has_ene"]:
                pb["src"] = True
            pb["cnt"][on_dt.hour] += 1

        dur_total = use["dur_s"]
        cur = on_dt
        while cur < use["end_dt"]:
            h = cur.hour
            hour_end = (cur.replace(minute=0, second=0, microsecond=0)
                        + timedelta(hours=1))
            if hour_end > use["end_dt"]:
                hour_end = use["end_dt"]
            seg = (hour_end - cur).total_seconds()
            if seg > 0:
                gi = _dim_index(cur)   # 跨天/跨月段归其自然时刻的维度格
                gb2 = grid[gi]
                gb2["dur"][h] += seg
                if use["has_ene"] and dur_total > 0:
                    gb2["ene"][h] += use["ene"] * (seg / dur_total)
                if want_group and pb is not None:
                    pb2 = per[eid][gi]
                    pb2["dur"][h] += seg
                    if use["has_ene"] and dur_total > 0:
                        pb2["ene"][h] += use["ene"] * (seg / dur_total)
            cur = hour_end

    def _hours_grid(b):
        # 固定输出 0-23 全部 24 项（无数据为 0），便于 N×24 网格渲染
        return [{
            "hour": h, "count": b["cnt"][h],
            "duration_hour": round(b["dur"][h] / 3600.0, 2),
            "energy_kwh": round(b["ene"][h], 4) if b["src"] else None,
        } for h in range(24)]

    def _totals_of(b):
        return {
            "count": sum(b["cnt"]),
            "duration_hour": round(sum(b["dur"]) / 3600.0, 2),
            "energy_kwh": round(sum(b["ene"]), 4) if b["src"] else None,
        }

    cells = []
    for i in range(size):
        b = grid[i]
        item = {
            "index": i,
            "label": labels[i],
            "totals": _totals_of(b),
            "hours": _hours_grid(b),
        }
        if want_group:
            devices = []
            for eid in sorted(per, key=lambda x: (ent_name.get(x, x) or "")):
                pb = per[eid][i]
                devices.append({
                    "entity_id": eid,
                    "name": ent_name.get(eid, eid),
                    "totals": _totals_of(pb),
                    "hours": _hours_grid(pb),
                })
            item["devices"] = devices
        cells.append(item)

    t_cnt = sum(sum(m["cnt"]) for m in grid)
    t_dur = sum(sum(m["dur"]) for m in grid)
    t_ene = sum(sum(m["ene"]) for m in grid)
    _c, _p, label = _usage_range_params(eids, start, end, date, month, year)
    return {
        "entity_ids": eids or None,
        "range": label or None,
        "dim": dim,
        "group": 1 if want_group else 0,
        "totals": {
            "count": t_cnt,
            "duration_hour": round(t_dur / 3600.0, 2),
            "energy_kwh": round(t_ene, 4) if all_src else None,
        },
        "cells": cells,
    }


def compute_entities_weekday_hours_sync(db_path, entity_ids=None,
                                        start="", end="", date="", month="",
                                        year="", group=0,
                                        now_dt=None) -> dict:
    """「星期几 × 24 小时」聚合（compute_entities_grid_hours_sync 的 week 维度包装）。

    返回结构保持 v3.6.2 兼容：weekdays[{weekday, weekday_name, totals, hours, devices?}]
    """
    data = compute_entities_grid_hours_sync(
        db_path, entity_ids, dim="week", start=start, end=end, date=date,
        month=month, year=year, group=group, now_dt=now_dt,
    )
    weekdays = []
    for cell in data["cells"]:
        item = {
            "weekday": cell["index"],
            "weekday_name": cell["label"],
            "totals": cell["totals"],
            "hours": cell["hours"],
        }
        if "devices" in cell:
            item["devices"] = cell["devices"]
        weekdays.append(item)
    return {
        "entity_ids": data["entity_ids"],
        "range": data["range"],
        "group": data["group"],
        "totals": data["totals"],
        "weekdays": weekdays,
    }
