"""一生足迹：停留时长 / 当日时间线 / 分交通方式里程。

四个只读函数：

1. ``dwell_segments`` —— 停留段明细（哪里待了多久、从几点到几点）；
2. ``dwell_summary``  —— 按 100 米网格聚合的停留排行（最常待的地方）；
3. ``day_timeline``   —— 某天「足迹 + 通讯 + 账单」按时间排序的事件流；
4. ``distance_by_transport`` —— 按日/月/年输出分交通方式的里程趋势。

停留判定（与 ``footprint_places`` 一致）：
    连续点与「段首点」距离 <= radius_m（默认 150 米），
    相邻点间隔 <= 600 秒，段总时长 >= min_minutes（默认 10 分钟）。
"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro
from ...core.utils.db_util import open_db as _open_db

import logging
import math
import sqlite3
from collections import defaultdict
from datetime import datetime

from ...const import TABLE_FOOTPRINT_DAILY, TABLE_FOOTPRINT_POINTS

_LOGGER = logging.getLogger(__name__)

_GRID = 0.001
_MAX_GAP = 600
_RADIUS_M = 150.0
BILL_TABLE = "personal_bills"
DEFAULT_COMM_TABLE = "attr_comm_records"


def _db(db_path: str) -> sqlite3.Connection:
    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _haversine_m(lon1, lat1, lon2, lat2) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, h)))


def _table_ok(name: str) -> bool:
    return bool(name) and all(c.isalnum() or c == "_" for c in name)


def iter_stays(
    conn: sqlite3.Connection,
    user: str = "",
    start: str = "",
    end: str = "",
    min_minutes: int = 10,
    radius_m: float = _RADIUS_M,
    include_gap: bool = True,
) -> list[dict]:
    """统一停留推断：① 连续点停留 + ② 断档停留。

    「静止时不记录」是常态（在家 / 公司 / 睡觉），只看连续点会漏掉最长的那段。
    所以停留有两种来源：

    | 类型 | 判定 | 时长 | kind |
    |------|------|------|------|
    | ① 连续点停留 | 连续点距段首 <= radius_m 且相邻间隔 <= 600s | 段尾 - 段首 | `segment` |
    | ② 断档停留 | 断档 >= min_minutes 且**前后两点**距离 <= radius_m | 断档时长 | `gap` |

    ② 用来补「在家 11 小时一个点都没有」：断档前后两点都在家门口 →
    说明人一直在原地，位置取断档前那个点。前后相距很远（坐飞机/关机）不算。

    跨天断档也按 ② 处理（前一天最后点 → 今天第一个点）。
    """
    where, params = [], []
    if user:
        where.append("user = ?")
        params.append(user)
    if start:
        where.append("date >= ?")
        params.append(start)
    if end:
        where.append("date <= ?")
        params.append(end)

    sql = (f"SELECT user, date, ts, datetime, lon, lat, district, province, city "
           f"FROM {TABLE_FOOTPRINT_POINTS}")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY user, date, ts, id"
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        return []

    min_sec = max(1, int(min_minutes or 10)) * 60
    items: list[dict] = []

    def _emit(anchor, end_row, dur_sec: int, kind: str) -> None:
        items.append({
            "date": anchor["date"],
            "user": anchor["user"],
            "start_time": anchor["datetime"],
            "end_time": (end_row["datetime"] if end_row is not None
                         else anchor["datetime"]),
            "minutes": round(dur_sec / 60),
            "lon": round(float(anchor["lon"]), 6),
            "lat": round(float(anchor["lat"]), 6),
            "district": anchor["district"] or "",
            "province": (anchor["province"] or "") if "province" in anchor.keys() else "",
            "city": (anchor["city"] or "") if "city" in anchor.keys() else "",
            "kind": kind,
        })

    # 按 (user, date) 分组；用户之间不交叉
    groups: dict[tuple, list] = {}
    for row in rows:
        groups.setdefault((row["user"], row["date"]), []).append(row)

    prev_last: dict[str, object] = {}
    for key in sorted(groups):
        u = key[0]
        pts = groups[key]
        # ② 跨天断档：前一天最后点 → 今天第一个点
        if include_gap and u in prev_last:
            prev = prev_last[u]
            gap_sec = int(pts[0]["ts"]) - int(prev["ts"])
            if gap_sec >= min_sec:
                dist = _haversine_m(
                    float(prev["lon"]), float(prev["lat"]),
                    float(pts[0]["lon"]), float(pts[0]["lat"]),
                )
                if dist <= radius_m:
                    _emit(prev, pts[0], gap_sec, "gap")

        n = len(pts)
        i = 0
        while i < n:
            a = pts[i]
            j = i + 1
            while j < n:
                seg_gap = int(pts[j]["ts"]) - int(pts[j - 1]["ts"])
                if seg_gap > _MAX_GAP:
                    break
                dist = _haversine_m(
                    float(a["lon"]), float(a["lat"]),
                    float(pts[j]["lon"]), float(pts[j]["lat"]),
                )
                if dist > radius_m:
                    break
                j += 1
            b = pts[j - 1]
            dur = int(b["ts"]) - int(a["ts"])
            # ① 连续点停留
            if dur >= min_sec:
                _emit(a, b, dur, "segment")
            # ② 段间断档：b 之后隔了很久才有下一个点，且两点相距很近
            if include_gap and j < n:
                gap_sec = int(pts[j]["ts"]) - int(b["ts"])
                if gap_sec >= min_sec:
                    dist = _haversine_m(
                        float(b["lon"]), float(b["lat"]),
                        float(pts[j]["lon"]), float(pts[j]["lat"]),
                    )
                    if dist <= radius_m:
                        _emit(b, pts[j], gap_sec, "gap")
            i = max(j, i + 1)

        prev_last[u] = pts[-1]

    return items


def dwell_segments(
    db_path: str,
    user: str = "",
    start: str = "",
    end: str = "",
    min_minutes: int = 10,
    radius_m: float = _RADIUS_M,
    limit: int = 500,
) -> dict:
    """停留段明细：`[{date, start_time, end_time, minutes, lon, lat, district, kind}]`。"""
    # 上限放到 20 万：停留热力图需要拿到全部停留段（两年约 7000 段）
    limit = max(1, min(int(limit or 500), 200000))
    conn = _db(db_path)
    try:
        # 统一停留推断（含「断档停留」：在家不记录时也能算出长停留）
        items = iter_stays(conn, user, start, end, min_minutes or 10, radius_m)
        # 时长降序（最久的一次停留排前面）
        items.sort(key=lambda x: (-x["minutes"], x["date"]))
        return {
            "success": True,
            "items": items[:limit],
            "count": len(items),
            "days": len({x["date"] for x in items}),
        }
    finally:
        conn.close()


def dwell_summary(
    db_path: str,
    user: str = "",
    start: str = "",
    end: str = "",
    min_minutes: int = 10,
    limit: int = 50,
) -> dict:
    """停留排行：按 100 米网格聚合，返回「最常待的地方」。"""
    limit = max(1, min(int(limit or 50), 500))
    res = dwell_segments(db_path, user, start, end, min_minutes, _RADIUS_M, limit=100000)
    if not res.get("success"):
        return res
    cells: dict[tuple, dict] = defaultdict(lambda: {
        "visits": 0, "total_minutes": 0, "lon": 0.0, "lat": 0.0,
        "district": "", "first": "", "last": "",
    })
    for it in res.get("items") or []:
        key = (round(it["lon"] / _GRID), round(it["lat"] / _GRID))
        c = cells[key]
        c["visits"] += 1
        c["total_minutes"] += it["minutes"]
        c["lon"] = key[0] * _GRID
        c["lat"] = key[1] * _GRID
        if it["district"]:
            c["district"] = it["district"]
        if not c["first"]:
            c["first"] = it["start_time"]
        c["last"] = it["end_time"]

    items = [
        {
            "lon": round(v["lon"], 6), "lat": round(v["lat"], 6),
            "district": v["district"], "visits": v["visits"],
            "total_minutes": v["total_minutes"],
            "avg_minutes": round(v["total_minutes"] / v["visits"]) if v["visits"] else 0,
            "first_time": v["first"], "last_time": v["last"],
        }
        for v in cells.values()
    ]
    items.sort(key=lambda x: (-x["total_minutes"], -x["visits"]))
    return {
        "success": True, "items": items[:limit],
        "count": len(items), "places": len(cells),
    }


def visited_cities(
    db_path: str,
    user: str = "",
    start: str = "",
    end: str = "",
    min_minutes: int = 20,
    radius_m: float = _RADIUS_M,
) -> dict:
    """到访城市列表：按 `iter_stays` 聚合（含断档停留）。

    时长 = 每次停留的分钟数累加（断档停留补上了「在家/公司不记录」那段），
    所以「在西安市待了 66 天」这种数字才是对的。
    """
    conn = _db(db_path)
    try:
        # ① 点表清单：**只要落过 1 个点就算到访**（中转、路过、短暂停留都算）
        where, params = [], []
        if user:
            where.append("user = ?")
            params.append(user)
        if start:
            where.append("date >= ?")
            params.append(start)
        if end:
            where.append("date <= ?")
            params.append(end)
        sql = (
            "SELECT city, province, COUNT(*) AS pts, COUNT(DISTINCT date) AS days, "
            "MIN(date) AS first_date, MAX(date) AS last_date "
            f"FROM {TABLE_FOOTPRINT_POINTS} WHERE city != ''"
        )
        if where:
            sql += " AND " + " AND ".join(where)
        sql += " GROUP BY city"
        buckets: dict[str, dict] = {}
        for row in conn.execute(sql, params):
            city = str(row["city"] or "").strip()
            if not city:
                continue
            buckets[city] = {
                "city": city,
                "province": str(row["province"] or ""),
                "point_count": int(row["pts"] or 0),
                "visits": 0,
                "total_minutes": 0,
                "days": set(),
                "first_date": str(row["first_date"] or ""),
                "last_date": str(row["last_date"] or ""),
            }

        # 一次性取「城市 → 日期集合」（原实现按城市逐个查询，城市多时为 N+1）
        dates_sql = (
            f"SELECT DISTINCT city, date FROM {TABLE_FOOTPRINT_POINTS} WHERE city != ''"
        )
        if where:
            dates_sql += " AND " + " AND ".join(where)
        for drow in conn.execute(dates_sql, params):
            c = str(drow["city"] or "").strip()
            if c in buckets:
                buckets[c]["days"].add(str(drow["date"]))

        # ② 停留聚合（补「次数 / 时长」）：iter_stays 含断档停留
        stays = iter_stays(conn, user, start, end, min_minutes, radius_m)
    finally:
        conn.close()

    for st in stays:
        city = str(st.get("city") or "").strip()
        if not city:
            continue
        b = buckets.get(city)
        if b is None:      # 停留点没有 city（边界/未补行政区）→ 也建一条
            b = {
                "city": city, "province": str(st.get("province") or ""),
                "point_count": 0, "visits": 0, "total_minutes": 0, "days": set(),
                "first_date": "", "last_date": "",
            }
            buckets[city] = b
        b["visits"] += 1
        b["total_minutes"] += int(st["minutes"])
        day = str(st["date"])
        b["days"].add(day)
        if not b["first_date"] or day < b["first_date"]:
            b["first_date"] = day
        if day > b["last_date"]:
            b["last_date"] = day

    items = [
        {
            "city": b["city"], "province": b["province"],
            "point_count": b["point_count"],
            "visits": b["visits"],
            "total_minutes": b["total_minutes"],
            "total_hours": round(b["total_minutes"] / 60, 1),
            "days": len(b["days"]),
            "first_date": b["first_date"], "last_date": b["last_date"],
        }
        for b in buckets.values()
    ]
    # 排序：有停留时长的优先，其次按点数（路过也算）
    items.sort(key=lambda x: (-x["total_minutes"], -x["point_count"]))
    return {
        "success": True, "items": items, "count": len(items),
        "total_minutes": sum(x["total_minutes"] for x in items),
        "total_points": sum(x["point_count"] for x in items),
    }


def city_stats(
    db_path: str,
    city: str,
    user: str = "",
    start: str = "",
    end: str = "",
    min_minutes: int = 20,
    bucket: str = "month",
) -> dict:
    """按城市查询到访时长 / 次数（日 / 月 / 年）。"""
    city = str(city or "").strip()
    if not city:
        return {"success": False, "error": "缺少 city"}
    bucket = (bucket or "month").lower()
    if bucket not in ("day", "month", "year"):
        bucket = "month"

    conn = _db(db_path)
    try:
        stays = iter_stays(conn, user, start, end, min_minutes, _RADIUS_M)
    finally:
        conn.close()

    periods: dict[str, dict] = {}
    for st in stays:
        if str(st.get("city") or "").strip() != city:
            continue
        day = str(st["date"])
        if bucket == "year":
            key = day[:4]
        elif bucket == "month":
            key = day[:7]
        else:
            key = day
        p = periods.get(key)
        if p is None:
            p = {"period": key, "visits": 0, "total_minutes": 0, "days": set()}
            periods[key] = p
        p["visits"] += 1
        p["total_minutes"] += int(st["minutes"])
        p["days"].add(day)

    items = [
        {
            "period": p["period"], "visits": p["visits"],
            "total_minutes": p["total_minutes"],
            "total_hours": round(p["total_minutes"] / 60, 1),
            "days": len(p["days"]),
        }
        for p in sorted(periods.values(), key=lambda x: x["period"])
    ]
    return {
        "success": True, "city": city, "bucket": bucket,
        "items": items, "count": len(items),
        "total_minutes": sum(x["total_minutes"] for x in items),
        "total_visits": sum(x["visits"] for x in items),
    }


# ── 时间线字段顺序（决定 JSON 键顺序；成员必须是 footprint_unified 白名单的子集）──
_TIMELINE_COMM_ORDER = (
    "time", "channel", "msg_type", "call_type",
    "party_name", "party_number", "party_place", "my_number",
    "duration", "cost", "traffic_usage", "traffic_type", "content",
    "location", "location_coordinate", "coord_source",
    "party_isp", "party_coordinate",
)
_TIMELINE_BILL_ORDER = (
    "bill_time", "amount", "direction", "category", "product", "counterparty",
    "pay_method", "source", "status", "bill_no", "note", "remark",
    "location", "lon", "lat", "coord_source",
)
# with_region=1 时三段的附加字段（省市县）；不传参数时输出与旧版完全一致
_TIMELINE_REGION_COLS = ("province", "city", "district")
# 这些列是数值：None 原样保留（前端按空值渲染）；其余 TEXT 列 None → ''
_TIMELINE_NUM_COLS = frozenset({
    "ts", "duration", "cost", "traffic_usage", "amount", "lon", "lat", "speed",
})


def _columns(conn: sqlite3.Connection, table: str) -> set:
    """表实际列名集合；表不存在 / 读失败 → 空集（调用方据此跳过该段）。

    用途：`personal_bills` 的 `lon/lat/location/coord_source` 在旧库里可能缺失
    （早期版本只由坐标回填动态补列）。若无条件 `SELECT` 这些列，SQLite 会抛
    `no such column`，而调用点又是 `except sqlite3.Error` 兜底 —— 整段账单会
    静默消失。改为「期望列 ∩ 实际列」后，任何库形态都不会再整段丢失。
    """
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    if not _table_ok(table):
        return False
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone() is not None
    except sqlite3.Error:
        return False


def _num(value, default: float = 0.0) -> float:
    """安全转 float（None / 非数字 / NaN / Inf → default）。"""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _round6(value):
    """坐标统一保留 6 位小数（≈0.1 米）；None / 非法 → None。"""
    if value is None or value == "":
        return None
    try:
        return round(float(value), 6)
    except (TypeError, ValueError):
        return None


def _parse_coord(text) -> tuple:
    """`"lon,lat"` → (lon, lat)，各自 6 位；解析失败 / 越界 → (None, None)。

    通讯表的坐标是字符串列，足迹/账单是两个数字列 —— 时间线统一输出 `lon`/`lat`
    数字字段，前端不必再为三类事件写三套取值分支。
    """
    raw = str(text or "").strip()
    if "," not in raw:
        return None, None
    left, right = raw.split(",", 1)
    lon, lat = _round6(left), _round6(right)
    if lon is None or lat is None:
        return None, None
    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        return None, None
    return lon, lat


def _split_channels(raw):
    """`"语音,短信"` / `["语音"]` → set；空 → None（= 全含）。"""
    if not raw:
        return None
    if isinstance(raw, (list, tuple, set)):
        parts = [str(x) for x in raw]
    else:
        parts = str(raw).replace(";", ",").split(",")
    picked = {p.strip() for p in parts if p and p.strip()}
    return picked or None


def _comm_kind(channel, msg_type) -> str:
    """通讯记录归类：talk / sms / wechat / net / other。

    为什么需要单独归类：`channel` 里的「流量」是上网会话，`duration` 是**在线时长**
    （实测某天 52804 秒总时长里有 52757 秒是流量），拿 `total_duration` 当"通话时长"
    会差三个数量级。分类小计让任何调用方都能直接取到正确的口径。
    """
    ch = str(channel or "").strip()
    if ch in ("语音", "通话"):
        return "talk"
    if ch in ("短信", "彩信"):
        return "sms"
    if ch in ("微信",):
        return "wechat"
    if ch in ("流量",):
        return "net"
    # 兜底：channel 为空时按 msg_type 反推（存量数据的兜底，实测 channel 无空值）
    mt = str(msg_type or "").strip()
    if mt in ("接听", "呼叫", "呼转"):
        return "talk"
    if mt in ("接收", "发送"):
        return "sms"
    return "other"


def _day_daily(conn: sqlite3.Connection, day: str, user: str = "") -> dict | None:
    """取当天 `footprint_daily` 汇总行（多用户时相加）。

    时间线里的足迹是「每 5 分钟采样 1 点」，**算不出里程**；距离 / 移动时长 /
    分交通方式距离一律取日表（准确值），时间线只提供采样点数。
    """
    sql = f"SELECT * FROM {TABLE_FOOTPRINT_DAILY} WHERE date = ?"
    params: list = [day]
    if user:
        sql += " AND user = ?"
        params.append(user)
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        return None
    if not rows:
        return None
    sum_cols = (
        "distance_m", "moving_minutes", "point_count",
        "distance_walk_m", "distance_car_m", "distance_subway_m",
        "distance_other_m", "distance_gap_m",
    )
    agg = {key: 0.0 for key in sum_cols}
    for row in rows:
        for key in sum_cols:
            agg[key] += _num(row[key])
    agg["max_speed_kmh"] = max(_num(row["max_speed_kmh"]) for row in rows)
    return agg


def _summarize_timeline(items: list, counts: dict, daily: dict | None) -> dict:
    """分类汇总（时长 / 次数 / 用量 / 首末 / 平均）。

    明细已经在内存里，这里只做聚合、**不再回查数据库** —— 再查一遍 SQL 属于重复劳动，
    而且无法保证与 items 完全一致。
    """
    comm = {
        "count": counts.get("comm", 0),
        # total_* = 全部通讯记录合计（含上网会话），**不要拿它当"通话时长"**
        "total_duration": 0, "avg_duration": 0.0, "max_duration": 0,
        "total_cost": 0.0, "total_traffic_mb": 0.0,
        # ↓ 分类小计：调用方直接取对应口径，不必自己从 by_channel 里挑
        "talk_count": 0, "talk_duration": 0, "talk_avg_duration": 0.0, "talk_cost": 0.0,
        "sms_count": 0, "sms_cost": 0.0,
        "wechat_count": 0,
        "net_count": 0, "net_duration": 0, "net_traffic_mb": 0.0,
        "by_channel": {}, "by_msg_type": {},
    }
    bill = {
        "count": counts.get("bill", 0),
        "count_expense": 0, "expense": 0.0,
        "count_income": 0, "income": 0.0,
        "count_none": 0, "count_other": 0, "net": 0.0,
        "by_direction": {}, "by_category": {},
        # 时分秒为 00:00:00 的账单（只有日期、没有时刻的导入记录）：
        # 只统计、不改数据；前端据此把这些归成一条「当日账单元」。
        "at_midnight": {"count": 0, "expense": 0.0, "income": 0.0},
        "top_category": "",
    }
    footprint = {"count": counts.get("fp", 0)}
    by_hour = [
        {"hour": h, "count": 0, "footprint": 0, "comm": 0, "bill": 0}
        for h in range(24)
    ]

    for item in items:
        time_text = str(item.get("time") or "")
        hour = -1
        if len(time_text) >= 13 and time_text[11:13].isdigit():
            hour = int(time_text[11:13])
        if 0 <= hour < 24:
            by_hour[hour]["count"] += 1

        kind = item.get("type")

        if kind == "footprint":
            if 0 <= hour < 24:
                by_hour[hour]["footprint"] += 1
            continue

        if kind == "comm":
            if 0 <= hour < 24:
                by_hour[hour]["comm"] += 1
            duration = int(_num(item.get("duration")))
            cost = _num(item.get("cost"))
            traffic = _num(item.get("traffic_usage"))
            comm["total_duration"] += duration
            comm["total_cost"] += cost
            comm["total_traffic_mb"] += traffic
            if duration > comm["max_duration"]:
                comm["max_duration"] = duration
            ch_key = str(item.get("channel") or item.get("msg_type") or "(未知)")
            ch_slot = comm["by_channel"].setdefault(
                ch_key,
                {"count": 0, "total_duration": 0, "avg_duration": 0.0,
                 "total_cost": 0.0, "total_traffic_mb": 0.0},
            )
            ch_slot["count"] += 1
            ch_slot["total_duration"] += duration
            ch_slot["total_cost"] += cost
            ch_slot["total_traffic_mb"] += traffic
            mt_key = str(item.get("msg_type") or "")
            mt_slot = comm["by_msg_type"].setdefault(
                mt_key, {"count": 0, "total_duration": 0}
            )
            mt_slot["count"] += 1
            mt_slot["total_duration"] += duration
            # 分类小计（通话 / 短信 / 微信 / 流量）
            kind = _comm_kind(item.get("channel"), item.get("msg_type"))
            if kind == "talk":
                comm["talk_count"] += 1
                comm["talk_duration"] += duration
                comm["talk_cost"] += cost
            elif kind == "sms":
                comm["sms_count"] += 1
                comm["sms_cost"] += cost
            elif kind == "wechat":
                comm["wechat_count"] += 1
            elif kind == "net":
                comm["net_count"] += 1
                comm["net_duration"] += duration
                comm["net_traffic_mb"] += traffic
            continue

        if kind == "bill":
            if 0 <= hour < 24:
                by_hour[hour]["bill"] += 1
            amount = _num(item.get("amount"))
            direction = str(item.get("direction") or "")
            dir_slot = bill["by_direction"].setdefault(
                direction or "(空)", {"count": 0, "amount": 0.0}
            )
            dir_slot["count"] += 1
            dir_slot["amount"] += amount
            if direction == "支出":
                bill["count_expense"] += 1
                bill["expense"] += amount
            elif direction == "收入":
                bill["count_income"] += 1
                bill["income"] += amount
            elif direction in ("", "不计收支"):
                bill["count_none"] += 1
            else:
                bill["count_other"] += 1
            cat_key = str(item.get("category") or "(未分类)")
            cat_slot = bill["by_category"].setdefault(
                cat_key, {"count": 0, "amount": 0.0}
            )
            cat_slot["count"] += 1
            cat_slot["amount"] += amount
            if time_text[11:19] == "00:00:00":
                bill["at_midnight"]["count"] += 1
                if direction == "支出":
                    bill["at_midnight"]["expense"] += amount
                elif direction == "收入":
                    bill["at_midnight"]["income"] += amount

    if comm["count"]:
        comm["avg_duration"] = round(comm["total_duration"] / comm["count"], 1)
    comm["total_cost"] = round(comm["total_cost"], 2)
    comm["total_traffic_mb"] = round(comm["total_traffic_mb"], 3)
    if comm["talk_count"]:
        comm["talk_avg_duration"] = round(
            comm["talk_duration"] / comm["talk_count"], 1
        )
    comm["talk_cost"] = round(comm["talk_cost"], 2)
    comm["sms_cost"] = round(comm["sms_cost"], 2)
    comm["net_traffic_mb"] = round(comm["net_traffic_mb"], 3)
    for slot in comm["by_channel"].values():
        if slot["count"]:
            slot["avg_duration"] = round(slot["total_duration"] / slot["count"], 1)
        slot["total_cost"] = round(slot["total_cost"], 2)
        slot["total_traffic_mb"] = round(slot["total_traffic_mb"], 3)

    for slot in bill["by_direction"].values():
        slot["amount"] = round(slot["amount"], 2)
    for slot in bill["by_category"].values():
        slot["amount"] = round(slot["amount"], 2)
    bill["expense"] = round(bill["expense"], 2)
    bill["income"] = round(bill["income"], 2)
    bill["net"] = round(bill["income"] - bill["expense"], 2)
    bill["at_midnight"]["expense"] = round(bill["at_midnight"]["expense"], 2)
    bill["at_midnight"]["income"] = round(bill["at_midnight"]["income"], 2)
    if bill["by_category"]:
        bill["top_category"] = max(
            bill["by_category"].items(), key=lambda kv: kv[1]["count"]
        )[0]

    if daily:
        distance_m = _num(daily.get("distance_m"))
        minutes = _num(daily.get("moving_minutes"))
        footprint["distance_km"] = round(distance_m / 1000.0, 3)
        footprint["moving_minutes"] = int(minutes)
        footprint["max_speed_kmh"] = round(_num(daily.get("max_speed_kmh")), 1)
        footprint["avg_speed_kmh"] = (
            round((distance_m / 1000.0) / (minutes / 60.0), 1) if minutes > 0 else 0.0
        )
        footprint["by_transport"] = {}
        for transport, column in (
            ("walk", "distance_walk_m"),
            ("car", "distance_car_m"),
            ("subway", "distance_subway_m"),
            ("other", "distance_other_m"),
            ("gap", "distance_gap_m"),
        ):
            meters = _num(daily.get(column))
            if meters > 0:
                footprint["by_transport"][transport] = {
                    "distance_km": round(meters / 1000.0, 3)
                }

    return {
        "count": len(items),
        "first_time": str(items[0].get("time") or "") if items else "",
        "last_time": str(items[-1].get("time") or "") if items else "",
        "by_type": {"footprint": footprint, "comm": comm, "bill": bill},
        "by_hour": by_hour,
    }


def day_timeline(
    db_path: str,
    day: str,
    user: str = "",
    comm_table: str = DEFAULT_COMM_TABLE,
    limit: int = 1000,
    content_len: int = 0,
    fp_limit: int = 0,
    comm_limit: int = 0,
    bill_limit: int = 0,
    channels=None,
    with_region: bool = False,
) -> dict:
    """某天的事件流：足迹（每 5 分钟采样 1 点）+ 通讯 + 账单，按时间升序。

    参数
    ----
    limit      三段共用的默认上限（1~5000）
    content_len 通讯 `content` 截断字数；0 = 不截断（与 comm.py 同名同义）
    fp_limit / comm_limit / bill_limit  分段上限；0 = 继承 `limit`
    channels   通讯 channel 白名单（`"语音,短信"` / `["语音"]`）；None = 全含
    with_region 1 = 每条事件附加 `province` / `city` / `district`；默认 0（旧输出不变）

    返回
    ----
    items[] / count          混合事件（footprint / comm / bill）
    counts                   {fp, comm, bill} 各段实际条数
    counts_by_channel        当日各 channel 的**全量**条数（不受 channels 筛选影响，
                             供前端筛选胶囊显示角标，如「微信 332」）
    truncated                {fp, comm, bill} 该段是否被上限截断
    summary                  分类汇总（见 _summarize_timeline）

    注意：**不再对合并结果做 `items[:limit]` 二次截断** —— 三段各自 LIMIT 已控量，
    排序后再截会把当天晚间的事件整批丢掉（曾导致傍晚以后的事件全部"消失"）。
    """
    if not day:
        return {"success": False, "error": "缺少 date"}

    base_limit = max(1, min(int(limit or 1000), 5000))
    fp_max = max(1, min(int(fp_limit or 0) or base_limit, 5000))
    comm_max = max(1, min(int(comm_limit or 0) or base_limit, 5000))
    bill_max = max(1, min(int(bill_limit or 0) or base_limit, 5000))
    cut_content = max(0, int(content_len or 0))
    channel_filter = _split_channels(channels)
    want_region = bool(with_region)

    conn = _db(db_path)
    try:
        items: list[dict] = []

        # ── 足迹：每 5 分钟取一个代表点（避免上万点淹没事件流）──
        fp_count = 0
        fp_truncated = False
        if _has_table(conn, TABLE_FOOTPRINT_POINTS):
            fp_cols = _columns(conn, TABLE_FOOTPRINT_POINTS)
            fp_picked = ["ts", "datetime", "lon", "lat", "district", "transport", "speed"]
            if want_region:
                for rc in ("province", "city"):
                    if rc in fp_cols and rc not in fp_picked:
                        fp_picked.append(rc)
            sql = (f"SELECT {', '.join(fp_picked)} "
                   f"FROM {TABLE_FOOTPRINT_POINTS} WHERE date = ?")
            params: list = [day]
            if user:
                sql += " AND user = ?"
                params.append(user)
            sql += " ORDER BY ts, id"
            last_ts = None
            for row in conn.execute(sql, params):
                ts = int(row["ts"])
                if last_ts is not None and ts - last_ts < 300:
                    continue
                last_ts = ts
                if fp_count >= fp_max:
                    fp_truncated = True
                    break
                fp_count += 1
                fp_item = {
                    "type": "footprint",
                    "time": row["datetime"],
                    "ts": ts,
                    "lon": _round6(row["lon"]), "lat": _round6(row["lat"]),
                    "district": row["district"] or "",
                    "transport": row["transport"] or "",
                    "speed": row["speed"],
                }
                if want_region:
                    fp_item["province"] = (row["province"] if "province" in row.keys() else "") or ""
                    fp_item["city"] = (row["city"] if "city" in row.keys() else "") or ""
                    fp_item["district"] = row["district"] or ""
                items.append(fp_item)

        # ── 通讯（列存在性校验 + channel 筛选 + content 截断）──
        comm_count = 0
        comm_truncated = False
        if _has_table(conn, comm_table):
            cols = _columns(conn, comm_table)
            picked = [c for c in _TIMELINE_COMM_ORDER if c in cols]
            if want_region:
                for rc in _TIMELINE_REGION_COLS:
                    if rc in cols and rc not in picked:
                        picked.append(rc)
            if "time" in picked:
                sql = (f"SELECT {', '.join(picked)} FROM {comm_table} "
                       "WHERE time >= ? AND time <= ?")
                params = [day + " 00:00:00", day + " 23:59:59"]
                if channel_filter and "channel" in cols:
                    sql += f" AND channel IN ({', '.join('?' * len(channel_filter))})"
                    params.extend(sorted(channel_filter))
                sql += " ORDER BY time LIMIT ?"
                params.append(comm_max + 1)  # 多取 1 条用于判断是否触顶
                try:
                    rows = conn.execute(sql, params).fetchall()
                except sqlite3.Error as exc:
                    _LOGGER.debug("[footprint] 时间线读取通讯失败: %s", exc)
                    rows = []
                comm_truncated = len(rows) > comm_max
                for row in rows[:comm_max]:
                    item = dict(row)
                    item["type"] = "comm"
                    if cut_content and item.get("content"):
                        text = str(item["content"])
                        if len(text) > cut_content:
                            item["content"] = text[:cut_content] + "…"
                    comm_lon, comm_lat = _parse_coord(item.get("location_coordinate"))
                    item["lon"], item["lat"] = comm_lon, comm_lat
                    if want_region:
                        for rc in _TIMELINE_REGION_COLS:
                            item.setdefault(rc, "")
                    for key in list(item.keys()):
                        if key in _TIMELINE_NUM_COLS:
                            continue
                        if item[key] is None:
                            item[key] = ""
                    items.append(item)
                    comm_count += 1

        # ── 账单（列存在性校验；bill_time → time + 同值别名）──
        bill_count = 0
        bill_truncated = False
        bill_cols = _columns(conn, BILL_TABLE)
        picked = [c for c in _TIMELINE_BILL_ORDER if c in bill_cols]
        if want_region:
            for rc in ("province", "city", "district"):
                if rc in bill_cols and rc not in picked:
                    picked.append(rc)
        if "bill_time" in picked:
            sql = (f"SELECT {', '.join(picked)} FROM {BILL_TABLE} "
                   "WHERE bill_time >= ? AND bill_time <= ? ORDER BY bill_time LIMIT ?")
            try:
                rows = conn.execute(
                    sql, (day + " 00:00:00", day + " 23:59:59", bill_max + 1)
                ).fetchall()
            except sqlite3.Error as exc:
                _LOGGER.debug("[footprint] 时间线读取账单失败: %s", exc)
                rows = []
            bill_truncated = len(rows) > bill_max
            for row in rows[:bill_max]:
                item = dict(row)
                time_text = item.pop("bill_time", "") or ""
                item["type"] = "bill"
                item["time"] = time_text
                item["bill_time"] = time_text  # 兼容按表字段名取值的旧消费方
                item["lon"] = _round6(item.get("lon"))
                item["lat"] = _round6(item.get("lat"))
                if want_region:
                    # 账单表没有 district 列：区县存在 location（与 mix_query 同口径）
                    if "district" not in item:
                        item["district"] = item.get("location") or ""
                    for rc in ("province", "city", "district"):
                        item.setdefault(rc, "")
                for key in list(item.keys()):
                    if key in _TIMELINE_NUM_COLS:
                        continue
                    if item[key] is None:
                        item[key] = ""
                items.append(item)
                bill_count += 1

        # ── 当日各 channel 全量条数（不受筛选影响，供前端角标）──
        counts_by_channel: dict = {}
        if _has_table(conn, comm_table):
            try:
                for row in conn.execute(
                    f"SELECT channel, COUNT(*) AS n FROM {comm_table} "
                    "WHERE time >= ? AND time <= ? GROUP BY channel",
                    (day + " 00:00:00", day + " 23:59:59"),
                ):
                    counts_by_channel[str(row["channel"] or "(未知)")] = int(row["n"] or 0)
            except sqlite3.Error:
                pass

        items.sort(key=lambda x: str(x.get("time") or ""))
        counts = {"fp": fp_count, "comm": comm_count, "bill": bill_count}
        daily = _day_daily(conn, day, user)
        return {
            "success": True,
            "date": day,
            "user": user or "all",
            "items": items,
            "count": len(items),
            "counts": counts,
            "counts_by_channel": counts_by_channel,
            "truncated": {
                "fp": fp_truncated, "comm": comm_truncated, "bill": bill_truncated,
            },
            "summary": _summarize_timeline(items, counts, daily),
        }
    finally:
        conn.close()


def distance_by_transport(
    db_path: str,
    user: str = "",
    start: str = "",
    end: str = "",
    bucket: str = "day",
    limit: int = 1000,
) -> dict:
    """分交通方式里程趋势（日 / 月 / 年）。"""
    bucket = (bucket or "day").lower()
    if bucket not in ("day", "month", "year"):
        bucket = "day"
    expr = {"day": "date", "month": "substr(date, 1, 7)", "year": "substr(date, 1, 4)"}[bucket]
    where, params = [], []
    if user:
        where.append("user = ?")
        params.append(user)
    if start:
        where.append("date >= ?")
        params.append(start)
    if end:
        where.append("date <= ?")
        params.append(end)

    conn = _open_db(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        # 老库可能还没有 distance_walk_m 等列（v6.4.1 新增），先补上再聚合
        from .footprint import ensure_footprint_tables
        ensure_footprint_tables(conn)
        sql = (
            f"SELECT {expr} AS period, "
            "COALESCE(SUM(distance_m), 0) AS total_m, "
            "COALESCE(SUM(distance_walk_m), 0) AS walk_m, "
            "COALESCE(SUM(distance_car_m), 0) AS car_m, "
            "COALESCE(SUM(distance_subway_m), 0) AS subway_m, "
            "COALESCE(SUM(distance_other_m), 0) AS other_m, "
            "COALESCE(SUM(distance_gap_m), 0) AS gap_m, "
            "COALESCE(SUM(point_count), 0) AS points, "
            "COALESCE(SUM(moving_minutes), 0) AS moving "
            f"FROM {TABLE_FOOTPRINT_DAILY}"
        )
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" GROUP BY {expr} ORDER BY period LIMIT ?"
        params.append(max(1, min(int(limit or 1000), 5000)))
        items = [
            {
                "period": row["period"], "points": int(row["points"] or 0),
                "distance_m": round(float(row["total_m"] or 0), 1),
                "walk_m": round(float(row["walk_m"] or 0), 1),
                "car_m": round(float(row["car_m"] or 0), 1),
                "subway_m": round(float(row["subway_m"] or 0), 1),
                "other_m": round(float(row["other_m"] or 0), 1),
                "gap_m": round(float(row["gap_m"] or 0), 1),
                "moving_minutes": int(row["moving"] or 0),
            }
            for row in conn.execute(sql, params)
        ]
        return {"success": True, "bucket": bucket, "items": items, "count": len(items)}
    finally:
        conn.close()
