"""联合查询（足迹 + 账单 + 通讯）与地图热力图数据。

两个只读接口的数据层：

1. ``day_bundle`` —— 某一天的「足迹汇总 + 足迹点 + 通讯 + 账单」一次取回；
   每段字段可由调用方指定（白名单过滤，防注入，也避免返回一堆用不上的列）。
2. ``heatmap`` —— 按日期段 + 小时段把足迹点聚合成网格（默认 0.001°，约 100 米），
   输出与高德/Leaflet.heat 一致的 ``[{lng, lat, count}]`` + ``max``。

字段白名单
----------
- 足迹点：time / lon / lat / alt / acc / speed / transport / district / source
- 通讯：time / my_number / party_number / party_place / party_name / location /
        msg_type / channel / call_type / duration / cost / traffic_usage /
        content / location_coordinate / coord_source
- 账单：bill_time / amount / counterparty / category / direction / pay_method /
        product / status / location / lon / lat / coord_source / note
"""
from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict

from .const import TABLE_FOOTPRINT_DAILY, TABLE_FOOTPRINT_POINTS

_LOGGER = logging.getLogger(__name__)

TABLE_BILLS = "personal_bills"
DEFAULT_COMM_TABLE = "attr_comm_records"

FP_POINT_FIELDS = (
    "time", "lon", "lat", "alt", "acc", "speed", "transport", "district", "source",
)
FP_POINT_DEFAULT = ("time", "lon", "lat", "speed", "transport", "district", "source")

COMM_FIELDS = (
    "time", "my_number", "party_number", "party_place", "party_name", "location",
    "msg_type", "channel", "call_type", "duration", "cost",
    "traffic_usage", "traffic_type",
    "content", "location_coordinate", "coord_source",
    "party_isp", "party_coordinate",
)
COMM_DEFAULT = (
    "time", "party_number", "party_name", "msg_type", "duration",
    "location", "location_coordinate",
)

BILL_FIELDS = (
    "bill_time", "amount", "counterparty", "category", "direction", "pay_method",
    "product", "status", "location", "lon", "lat", "coord_source", "note",
    "source", "bill_no", "remark",
)
BILL_DEFAULT = (
    "bill_time", "amount", "counterparty", "category", "product", "location",
    "lon", "lat",
)

SECTIONS = ("footprint", "comm", "bill")


def _table_ok(name: str) -> bool:
    return bool(name) and all(c.isalnum() or c == "_" for c in name)


def _pick_fields(raw, allowed, defaults) -> list:
    """字段筛选：只留白名单内、去重保序；空则用默认集。"""
    if not raw:
        return list(defaults)
    out: list = []
    for item in raw:
        name = str(item).strip()
        if name and name in allowed and name not in out:
            out.append(name)
    return out or list(defaults)


def _split(raw) -> list:
    """把 "a,b" / ["a","b"] / "a;b" 统一成 list。"""
    if not raw:
        return []
    if isinstance(raw, (list, tuple, set)):
        return [str(x).strip() for x in raw if str(x).strip()]
    return [x.strip() for x in str(raw).replace(";", ",").split(",") if x.strip()]


def _rows_to_dicts(rows, cols: list) -> list:
    return [dict(zip(cols, row)) for row in rows]


def day_bundle(
    db_path: str,
    day: str,
    user: str = "",
    comm_table: str = DEFAULT_COMM_TABLE,
    sections=None,
    fp_fields=None,
    comm_fields=None,
    bill_fields=None,
    limit: int = 500,
) -> dict:
    """某一天的「足迹 + 通讯 + 账单」联合数据。"""
    if not day:
        return {"success": False, "error": "缺少 date"}
    if not _table_ok(comm_table):
        return {"success": False, "error": f"非法通讯表名: {comm_table}"}
    limit = max(1, min(int(limit or 500), 5000))
    want = [s for s in (_split(sections) or list(SECTIONS)) if s in SECTIONS]
    if not want:
        want = list(SECTIONS)

    conn = sqlite3.connect(db_path, timeout=30)
    try:
        out: dict = {"success": True, "date": day, "user": user or "", "limit": limit}

        # ---- 足迹 ----
        if "footprint" in want:
            daily = None
            sql = f"SELECT * FROM {TABLE_FOOTPRINT_DAILY} WHERE date = ?"
            params: list = [day]
            if user:
                sql += " AND user = ?"
                params.append(user)
            row = conn.execute(sql + " LIMIT 1", params).fetchone()
            if row is not None:
                daily = dict(zip([d[0] for d in conn.execute(
                    f"SELECT * FROM {TABLE_FOOTPRINT_DAILY} LIMIT 0"
                ).description], row))

            cols = _pick_fields(_split(fp_fields), FP_POINT_FIELDS, FP_POINT_DEFAULT)
            select = ", ".join(
                "substr(datetime, 12) AS time" if c == "time" else c for c in cols
            )
            where = ["date = ?"]
            params = [day]
            if user:
                where.append("user = ?")
                params.append(user)
            rows = conn.execute(
                f"SELECT {select} FROM {TABLE_FOOTPRINT_POINTS} "
                f"WHERE {' AND '.join(where)} ORDER BY ts, id LIMIT ?",
                (*params, limit),
            ).fetchall()
            points = _rows_to_dicts(rows, cols)
            out["footprint"] = {
                "daily": daily,
                "fields": cols,
                "points": points,
                "count": len(points),
            }

        # ---- 通讯 ----
        if "comm" in want:
            cols = _pick_fields(_split(comm_fields), COMM_FIELDS, COMM_DEFAULT)
            try:
                rows = conn.execute(
                    f"SELECT {', '.join(cols)} FROM {comm_table} "
                    "WHERE time >= ? AND time <= ? ORDER BY time LIMIT ?",
                    (day + " 00:00:00", day + " 23:59:59", limit),
                ).fetchall()
                items = _rows_to_dicts(rows, cols)
                out["comm"] = {"table": comm_table, "fields": cols,
                               "items": items, "count": len(items)}
            except sqlite3.Error as exc:
                out["comm"] = {"table": comm_table, "fields": cols,
                               "items": [], "count": 0, "error": str(exc)}

        # ---- 账单 ----
        if "bill" in want:
            cols = _pick_fields(_split(bill_fields), BILL_FIELDS, BILL_DEFAULT)
            try:
                rows = conn.execute(
                    f"SELECT {', '.join(cols)} FROM {TABLE_BILLS} "
                    "WHERE bill_time >= ? AND bill_time <= ? ORDER BY bill_time LIMIT ?",
                    (day + " 00:00:00", day + " 23:59:59", limit),
                ).fetchall()
                items = _rows_to_dicts(rows, cols)
                out["bill"] = {"table": TABLE_BILLS, "fields": cols,
                               "items": items, "count": len(items)}
            except sqlite3.Error as exc:
                out["bill"] = {"table": TABLE_BILLS, "fields": cols,
                               "items": [], "count": 0, "error": str(exc)}

        return out
    except sqlite3.Error as exc:
        return {"success": False, "error": str(exc)}
    finally:
        conn.close()


def heatmap(
    db_path: str,
    start: str,
    end: str,
    hour_from: int = 0,
    hour_to: int = 23,
    grid: float = 0.001,
    user: str = "",
    limit: int = 5000,
    weight: str = "count",
) -> dict:
    """足迹 → 网格热力（输出对齐高德/Leaflet.heat：``{lng, lat, count}``）。

    ``weight``：
      · ``count``（默认）：格内**点数**（≈停留时间越久越热）；
      · ``dwell``：格内**停留分钟数**（只算 >=1 分钟的停留段，更贴近「待了多久」）。
    """
    if not start or not end:
        return {"success": False, "error": "缺少 start / end"}
    if end < start:
        return {"success": False, "error": "结束日期早于开始日期"}
    try:
        grid = float(grid or 0.001)
    except (TypeError, ValueError):
        grid = 0.001
    grid = min(max(grid, 0.0001), 0.05)
    hour_from = max(0, min(int(hour_from or 0), 23))
    hour_to = max(0, min(int(hour_to if hour_to is not None else 23), 23))
    if hour_to < hour_from:
        hour_from, hour_to = hour_to, hour_from
    limit = max(1, min(int(limit or 5000), 20000))

    # 停留时长热力：按停留段的分钟数累加（不是点数）
    if str(weight or "").lower() == "dwell":
        return _heatmap_by_dwell(
            db_path, start, end, hour_from, hour_to, grid, user, limit
        )

    conn = sqlite3.connect(db_path, timeout=60)
    try:
        where = ["date >= ?", "date <= ?"]
        params: list = [start, end]
        if hour_from > 0 or hour_to < 23:
            where.append(
                "CAST(substr(datetime, 12, 2) AS INTEGER) BETWEEN ? AND ?"
            )
            params.extend([hour_from, hour_to])
        if user:
            where.append("user = ?")
            params.append(user)

        counts: dict = defaultdict(int)
        total = 0
        for lon, lat in conn.execute(
            f"SELECT lon, lat FROM {TABLE_FOOTPRINT_POINTS} "
            f"WHERE {' AND '.join(where)}",
            params,
        ):
            if lon is None or lat is None:
                continue
            counts[(round(float(lon) / grid), round(float(lat) / grid))] += 1
            total += 1

        if not counts:
            return {
                "success": True, "grid": grid, "max": 0,
                "cells": 0, "returned": 0, "points_total": 0, "points": [],
            }

        max_count = max(counts.values())
        ranked = sorted(counts.items(), key=lambda kv: -kv[1])[:limit]
        points = [
            {"lng": round(kx * grid, 6), "lat": round(ky * grid, 6), "count": n}
            for (kx, ky), n in ranked
        ]
        return {
            "success": True,
            "weight": "count",
            "unit": "points",
            "grid": grid,
            "hour_from": hour_from,
            "hour_to": hour_to,
            "max": max_count,
            "cells": len(counts),
            "returned": len(points),
            "points_total": total,
            "points": points,
            "hint": ("点数热力对「静止不记录」的地点（家/公司/睡觉）不敏感，"
                     "想反映真实停留请用 weight=dwell"),
        }
    except sqlite3.Error as exc:
        return {"success": False, "error": str(exc)}
    finally:
        conn.close()


def _heatmap_by_dwell(
    db_path: str, start: str, end: str, hour_from: int, hour_to: int,
    grid: float, user: str, limit: int,
) -> dict:
    """停留时长热力：每个格子累加「停留分钟数」。

    复用 ``footprint_dwell.dwell_segments``（>=1 分钟的停留都算），
    再按 100 米网格归并，输出结构和点数热力完全一致（``count`` = 分钟）。
    """
    from .footprint_dwell import dwell_segments

    res = dwell_segments(
        db_path, user, start, end, min_minutes=1, limit=200000
    )
    if not res.get("success"):
        return res

    counts: dict = defaultdict(float)
    total = 0
    for it in res.get("items") or []:
        # 时段过滤：按停留段的「起始小时」判定（跨小时的段只算一次）
        if hour_from > 0 or hour_to < 23:
            try:
                hh = int(str(it.get("start_time") or "")[11:13])
            except (TypeError, ValueError):
                continue
            if not (hour_from <= hh <= hour_to):
                continue
        kx = round(float(it["lon"]) / grid)
        ky = round(float(it["lat"]) / grid)
        counts[(kx, ky)] += float(it.get("minutes") or 0)
        total += int(it.get("minutes") or 0)

    if not counts:
        return {
            "success": True, "weight": "dwell", "unit": "minutes",
            "grid": grid, "hour_from": hour_from, "hour_to": hour_to,
            "max": 0, "cells": 0, "returned": 0, "points_total": 0, "points": [],
        }

    max_count = max(counts.values())
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])[:limit]
    points = [
        {"lng": round(kx * grid, 6), "lat": round(ky * grid, 6),
         "count": round(n, 1)}
        for (kx, ky), n in ranked
    ]
    return {
        "success": True,
        "weight": "dwell",
        "unit": "minutes",
        "grid": grid,
        "hour_from": hour_from,
        "hour_to": hour_to,
        "max": round(max_count, 1),
        "cells": len(counts),
        "returned": len(points),
        "points_total": total,
        "points": points,
    }
