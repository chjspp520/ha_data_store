# ============================================================
# footprint_metric.py — 足迹「指标分桶 / 洞察 / 城市 TopN」查询
#
# 【为什么单独一个模块】
#   footprint.py 已 4800 行；这三个接口是**纯聚合查询**，与「导入 / 标注 / 重算」
#   那套写路径完全无关，混在一起会让那个文件继续膨胀。新模块只读、不写。
#
# 【三个接口】
#   1) /footprint/metric_buckets —— 通用「指标 × 粒度」分桶。
#      支撑前端足迹新卡图表页的可下钻柱状图（年 → 月 → 日 → 时 → 15 分钟）。
#      metric: km | segment | event | expense | traffic | point
#   2) /footprint/card_insight —— 概览页洞察条（跨城数 / 走得最多的城市 /
#      里程环比 / 深夜活动），外加**城市中心坐标**（供前端用配置的「家」坐标算距离）。
#   3) /footprint/cities_top —— 区间内到访城市 TopN。
#
# 【口径铁律（写码前必读，踩过坑）】
#   · `footprint_points.ts` 是 **UTC epoch 秒**；`datetime` 是**本地 naive 字符串**。
#     分桶一律用 `substr(datetime, ...)`，**绝不能用 ts//3600%24**（会差 8 小时）。
#   · `attr_comm_records.time` 是**事件时间**，`datetime` 是**入库时间**
#     （实测 12 万行全部不一致）→ 只能用 `time`。
#   · `personal_bills.bill_time` 同理；其中 `00:00:00` 的记录只有日期没时刻，
#     分到 15 分钟时会全部落进 00:00 桶 —— 这是数据事实，不特殊处理。
#   · 通讯表名是**动态的**（`attr_type_defs.mode='comm'` → 实际表 `attr_<type_name>`），
#     必须走 `resolve_comm_type_name()`，硬编码 `attr_comm_records` 会随配置失效。
#   · `personal_bills.direction` 有 4 种值：支出/收入/不计收支/其他；
#     expense **只算「支出」**。
#   · `traffic_usage` 单位是 **MB**（不是 KB）；只有 channel='流量' 的行非零。
#   · `attr_comm_records.duration` 是**在线时长**，不是通话时长。
#   · 距离单位**同时给 m 和 km**（`distance_m` 存的是米）。
#
# 【性能】
#   纯 SQL 聚合 0.1~17 ms；日以下粒度需读 footprint_points 实时算 haversine，
#   峰值日 9870 点 ≈ 20~55 ms（取点 13 ms + 计算 8~42 ms）。
#   `km` 与 `segment` **共用同一次遍历**，性能不叠加。
#   不建物化表：数据量小（footprint_daily 717 行 / personal_bills 25k / comm 122k），
#   物化收益 <5% 而维护成本高。改用进程内 LRU（TTL 60s）消化「反复点父层级」。
# ============================================================

from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import json
import logging
import math
import sqlite3
import time
from collections import OrderedDict
from typing import Any

from homeassistant.components.http import HomeAssistantView  # noqa: F401  (类型/接口约定)
from aiohttp import web

from ...const import (
    FOOTPRINT_GAP_SECONDS,
    TABLE_FOOTPRINT_DAILY,
    TABLE_FOOTPRINT_POINTS,
)
from ..comm.comm import resolve_comm_type_name
from .footprint_cities import center_of as _city_center_of
from ...core.api_base import _BaseDBView, _safe_error
from ...core.utils.logger import get_logger

# 集成日志器是**全局单例**（无参取），可能为 None（尚未 setup_logger）。
# 为 None 时退回标准 logging，保证模块在 HA 之外也能安全 import。
_LOGGER = get_logger() or logging.getLogger(__name__)

CDAY = "footprint_city_daily"    # 日 × 城（点 / 距离）
CSUM = "footprint_city_summary"  # 城 × 用户 物化汇总

# ============================================================
#  常量与口径表
# ============================================================

# metric → (单位, 单位中文)
METRICS: dict[str, tuple[str, str]] = {
    "km": ("km", "公里"),
    "segment": ("段", "段"),
    "event": ("条", "条"),
    "expense": ("元", "元"),
    "traffic": ("MB", "MB"),
    "point": ("个", "个"),
}

GRANULARITIES = ("year", "month", "day", "hour", "quarter")
SCOPES = ("year", "month", "day", "all")

# 一次下钻的桶数量上限（防御：别让一次请求拉出巨量 JSON）
_MAX_BUCKETS = 400

# 进程内 LRU：key = (metric, granularity, scope, user, date, hour, db_path)
_LRU_MAX = 64
_LRU_TTL_SECONDS = 60
_lru: "OrderedDict[tuple, tuple[float, Any]]" = OrderedDict()


def _lru_get(key: tuple):
    """取缓存（过期即删）。返回 None 表示未命中。"""
    hit = _lru.get(key)
    if hit is None:
        return None
    ts, val = hit
    if time.monotonic() - ts > _LRU_TTL_SECONDS:
        _lru.pop(key, None)
        return None
    _lru.move_to_end(key)
    return val


def _lru_put(key: tuple, val: Any) -> None:
    _lru[key] = (time.monotonic(), val)
    _lru.move_to_end(key)
    while len(_lru) > _LRU_MAX:
        _lru.popitem(last=False)


def _err(msg: str, status: int = 400) -> web.Response:
    """统一错误体（与 footprint.py 的 `_err` 同构）。"""
    return web.json_response(
        {"success": False, "error": msg},
        status=status,
        dumps=lambda obj: json.dumps(obj, ensure_ascii=False),
    )


def _db(db_path: str) -> sqlite3.Connection:
    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def _columns(conn: sqlite3.Connection, table: str) -> set:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """两点球面距离（米）。与 footprint.py 的 `_haversine_m` 完全同口径。"""
    radius = 6371008.8
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(min(1.0, a)))


def _round(value: float, digits: int = 3) -> float:
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return 0.0


def _norm_transport(value: Any) -> str:
    """交通方式归一（小写）。与 footprint.py `_recalc_day` 的取值一致。"""
    return str(value or "").strip().lower()


# ============================================================
#  时间桶工具
# ============================================================

def _bucket_key(dt_text: str, granularity: str) -> str:
    """从本地 naive 时间串取桶键。

    ⚠️ **必须用本地时间串，不能用 ts** —— ts 是 UTC 秒，直接取小时会差 8 小时。
    """
    # dt_text 形如 '2026-12-02 08:12:00'
    if granularity == "year":
        return dt_text[0:4]
    if granularity == "month":
        return dt_text[0:7]
    if granularity == "day":
        return dt_text[0:10]
    if granularity == "hour":
        return dt_text[11:13]
    if granularity == "quarter":
        # 15 分钟段：小时 + 段内第几刻
        hh = dt_text[11:13]
        mm = int(dt_text[14:16]) if len(dt_text) >= 16 else 0
        q = min(3, mm // 15)
        return f"{hh}:{q * 15:02d}"
    return dt_text[0:10]


def _bucket_label(key: str, granularity: str) -> str:
    if granularity == "year":
        return f"{key} 年"
    if granularity == "month":
        return f"{key[5:7]} 月" if len(key) >= 7 else key
    if granularity == "day":
        return f"{key[5:7]}-{key[8:10]}" if len(key) >= 10 else key
    if granularity == "hour":
        return f"{key}:00"
    if granularity == "quarter":
        return f"{key}"
    return key


def _scope_range(scope: str, year: str, month: str, date: str) -> tuple[str, str]:
    """把 scope 归一成 [start, end] 日期闭区间（YYYY-MM-DD）。"""
    if scope == "year":
        y = year or ""
        if not y:
            return "", ""
        return f"{y}-01-01", f"{y}-12-31"
    if scope == "month":
        m = month or ""
        if not m:
            return "", ""
        y = m[0:4]
        last = _month_last_day(y, int(m[5:7]))
        return f"{m}-01", last
    if scope == "day":
        d = date or ""
        if not d:
            return "", ""
        return d, d
    # all → 由调用方从库里取 MIN/MAX(date)
    return "", ""


def _month_last_day(year: str, month: int) -> str:
    """月末日（正确处理闰年 2 月）。"""
    if month == 2:
        y = int(year)
        leap = (y % 4 == 0 and y % 100 != 0) or y % 400 == 0
        return f"{year}-02-29" if leap else f"{year}-02-28"
    days = [0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    if month < 1 or month > 12:
        return f"{year}-12-31"
    return f"{year}-{month:02d}-{days[month]:02d}"


# ============================================================
#  数据聚合
# ============================================================

def _comm_table(conn: sqlite3.Connection, db_path: str) -> str:
    """通讯表名（动态解析）。"""
    name = resolve_comm_type_name(db_path, "")
    return f"attr_{name}"


def _agg_comm_bill(
    conn: sqlite3.Connection,
    db_path: str,
    metric: str,
    granularity: str,
    start: str,
    end: str,
) -> dict[str, float]:
    """通讯 + 账单的 SQL 聚合（event / expense / traffic）。

    - `event`     = comm 条数 + bill 条数（**不含** GPS 采样点，见方案 §2.5）
    - `expense`   = personal_bills 方向='支出' 的金额合计
    - `traffic`   = attr_comm_records.traffic_usage 合计（MB）
    """
    out: dict[str, float] = {}
    comm_table = _comm_table(conn, db_path)

    # ── 通讯 ──
    if _has_table(conn, comm_table):
        cols = _columns(conn, comm_table)
        if metric == "event":
            expr = "COUNT(*)"
        elif metric == "traffic":
            if "traffic_usage" not in cols:
                return out
            expr = "SUM(IFNULL(traffic_usage, 0))"
        else:
            expr = ""
        if expr:
            time_col = "time" if "time" in cols else "datetime"
            # 时间桶用 substr 本地时间串；comm 的事件时间是 `time`（datetime 是入库时间）
            sql = (
                f"SELECT substr({time_col}, 1, {len(_bucket_key('2026-01-01 00:00:00', granularity))}) AS bucket, "
                f"{expr} AS v FROM {comm_table} WHERE {time_col} >= ? AND {time_col} <= ? "
                f"GROUP BY bucket"
            )
            try:
                for row in conn.execute(sql, (start, end)):
                    key = str(row["bucket"] or "")
                    if key:
                        out[key] = out.get(key, 0.0) + float(row["v"] or 0)
            except sqlite3.Error as exc:
                _LOGGER.warning("[footprint-metric] 通讯聚合失败：%s", exc)

    # ── 账单 ──
    if _has_table(conn, "personal_bills"):
        cols = _columns(conn, "personal_bills")
        if metric == "event":
            expr = "COUNT(*)"
        elif metric == "expense":
            if "amount" not in cols or "direction" not in cols:
                return out
            expr = "SUM(CASE WHEN direction = '支出' THEN IFNULL(amount, 0) ELSE 0 END)"
        else:
            expr = ""
        if expr:
            time_col = "bill_time" if "bill_time" in cols else "created_at"
            sql = (
                f"SELECT substr({time_col}, 1, {len(_bucket_key('2026-01-01 00:00:00', granularity))}) AS bucket, "
                f"{expr} AS v FROM personal_bills WHERE {time_col} >= ? AND {time_col} <= ? "
                f"GROUP BY bucket"
            )
            try:
                for row in conn.execute(sql, (start, end)):
                    key = str(row["bucket"] or "")
                    if key:
                        out[key] = out.get(key, 0.0) + float(row["v"] or 0)
            except sqlite3.Error as exc:
                _LOGGER.warning("[footprint-metric] 账单聚合失败：%s", exc)

    return out


def _agg_daily_table(
    conn: sqlite3.Connection,
    metric: str,
    granularity: str,
    start: str,
    end: str,
    user: str,
) -> dict[str, float]:
    """footprint_daily 的 SQL 聚合（km / point 的 year|month|day 粒度）。"""
    if not _has_table(conn, TABLE_FOOTPRINT_DAILY):
        return {}
    cols = _columns(conn, TABLE_FOOTPRINT_DAILY)
    if metric == "km":
        if "distance_m" not in cols:
            return {}
        expr = "SUM(IFNULL(distance_m, 0))"
    elif metric == "point":
        if "point_count" not in cols:
            return {}
        expr = "SUM(IFNULL(point_count, 0))"
    else:
        return {}

    where = ["date >= ?", "date <= ?"]
    params: list[Any] = [start, end]
    if user:
        if "user" not in cols:
            return {}
        where.append("user = ?")
        params.append(user)

    # bucket 长度：year=4 / month=7 / day=10
    blen = {"year": 4, "month": 7, "day": 10}.get(granularity, 10)
    sql = (
        f"SELECT substr(date, 1, {blen}) AS bucket, {expr} AS v "
        f"FROM {TABLE_FOOTPRINT_DAILY} WHERE {' AND '.join(where)} GROUP BY bucket"
    )
    out: dict[str, float] = {}
    try:
        for row in conn.execute(sql, params):
            key = str(row["bucket"] or "")
            if key:
                out[key] = out.get(key, 0.0) + float(row["v"] or 0)
    except sqlite3.Error as exc:
        _LOGGER.warning("[footprint-metric] 日表聚合失败：%s", exc)
    return out


def _agg_point_counts(
    conn: sqlite3.Connection,
    day: str,
    user: str,
    granularity: str,
    hour_filter: int | None = None,
) -> dict[str, float]:
    """采样点数按时间桶统计（只数点，不算距离）。

    与 `footprint_daily.point_count` 的口径一致：一天全部点都算。
    """
    if not _has_table(conn, TABLE_FOOTPRINT_POINTS):
        return {}
    cols = _columns(conn, TABLE_FOOTPRINT_POINTS)
    if "datetime" not in cols:
        return {}

    sql = f"SELECT datetime FROM {TABLE_FOOTPRINT_POINTS} WHERE date = ?"
    params: list[Any] = [day]
    if hour_filter is not None:
        sql += " AND substr(datetime, 12, 2) = ?"
        params.append(f"{hour_filter:02d}")
    if user:
        if "user" not in cols:
            return {}
        sql += " AND user = ?"
        params.append(user)

    out: dict[str, float] = {}
    try:
        for row in conn.execute(sql, params):
            dt = str(row["datetime"] or "")
            if len(dt) < 13:
                continue
            key = _bucket_key(dt, granularity)
            out[key] = out.get(key, 0.0) + 1.0
    except sqlite3.Error as exc:
        _LOGGER.warning("[footprint-metric] 采样点数统计失败：%s", exc)
    return out


def _agg_points_buckets(
    conn: sqlite3.Connection,
    day: str,
    user: str,
    granularity: str,
    hour_filter: int | None = None,
) -> tuple[dict[str, float], dict[str, float]]:
    """读当天的点，**一次遍历**同时产出 **里程桶** 与 **段数桶**。

    里程口径与 `footprint.py::_recalc_day` **完全一致**：
      · 只累加 `0 < step <= FOOTPRINT_GAP_SECONDS(300)` 的相邻段；
      · 超过 300s 视为断档，**不计入路径里程**（后端另有 distance_gap_m）。

    段切分口径（与前端 `footprint.js::_fpFootprintSegments` 同规则）：
      · 相邻两点的 transport **都非空且不同** → 切新段；
      · 段的**起点**落在较晚的那个点所在时间桶；
      · 断档（step > 300s）**也切段**（从新的一天/新的一段重新起算）。

    ⚠️ `footprint_points` 不带 `user` 条件时会退化成全表 SCAN（58ms vs 0.2ms），
       所以这里**总是带 date 条件**（date 上有索引），user 有值时再加 user 精确命中。

    @param hour_filter 只统计该小时（0-23）的点；None = 全天
    @return (里程桶 {bucket: 米}, 段数桶 {bucket: 段})
    """
    if not _has_table(conn, TABLE_FOOTPRINT_POINTS):
        return {}, {}
    cols = _columns(conn, TABLE_FOOTPRINT_POINTS)
    if "datetime" not in cols:
        return {}, {}

    sql = (
        f"SELECT ts, lon, lat, transport, datetime FROM {TABLE_FOOTPRINT_POINTS} "
        f"WHERE date = ?"
    )
    params: list[Any] = [day]
    if hour_filter is not None:
        sql += " AND substr(datetime, 12, 2) = ?"
        params.append(f"{hour_filter:02d}")
    if user:
        if "user" not in cols:
            return {}, {}
        sql += " AND user = ?"
        params.append(user)
    sql += " ORDER BY ts, id"

    dist_buckets: dict[str, float] = {}
    seg_buckets: dict[str, float] = {}

    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error as exc:
        _LOGGER.warning("[footprint-metric] 取点失败：%s", exc)
        return {}, {}

    if not rows:
        return {}, {}

    prev_row = None
    prev_ts = 0
    prev_tr = ""
    for row in rows:
        cur_ts = int(row["ts"])
        cur_tr = _norm_transport(row["transport"])

        if prev_row is not None:
            step = cur_ts - prev_ts
            if 0 < step <= FOOTPRINT_GAP_SECONDS:
                seg_m = _haversine_m(
                    float(prev_row["lon"]), float(prev_row["lat"]),
                    float(row["lon"]), float(row["lat"]),
                )
                # 里程归到**上一点**所在时间桶（与 _recalc_day 的顺序遍历一致）
                b = _bucket_key(str(prev_row["datetime"]), granularity)
                dist_buckets[b] = dist_buckets.get(b, 0.0) + seg_m
            # 段切分：transport 变化**或**断档 → 新段
            tr = cur_tr or prev_tr
            transport_changed = bool(prev_tr) and bool(tr) and tr != prev_tr
            gap_break = step > FOOTPRINT_GAP_SECONDS
            if transport_changed or gap_break:
                b = _bucket_key(str(row["datetime"]), granularity)
                seg_buckets[b] = seg_buckets.get(b, 0.0) + 1.0

        prev_row = row
        prev_ts = cur_ts
        prev_tr = cur_tr

    return dist_buckets, seg_buckets


def _aggregate(
    db_path: str,
    metric: str,
    granularity: str,
    scope: str,
    user: str,
    year: str,
    month: str,
    date: str,
    hour: int | None,
) -> dict[str, float]:
    """按 metric + granularity 聚合成 {bucket: value}。

    值单位随 metric 而定（km→米、expense→元、traffic→MB、其余为计数）。
    """
    conn = _db(db_path)
    try:
        # ── scope=all → 从库里推导起止 ──
        start, end = _scope_range(scope, year, month, date)
        if scope == "all":
            if not _has_table(conn, TABLE_FOOTPRINT_DAILY):
                return {}
            row = conn.execute(
                f"SELECT MIN(date) AS a, MAX(date) AS b FROM {TABLE_FOOTPRINT_DAILY}"
            ).fetchone()
            start = str(row["a"] or "")
            end = str(row["b"] or "")
            if not start or not end:
                return {}

        # ── 路径 A：纯 SQL ──
        if metric in ("event", "expense", "traffic"):
            return _agg_comm_bill(conn, db_path, metric, granularity, start, end)

        if metric in ("km", "point") and granularity in ("year", "month", "day"):
            return _agg_daily_table(conn, metric, granularity, start, end, user)

        # ── 路径 B：实时轨迹（km / segment 的 hour|quarter，point 的 hour|quarter） ──
        if metric in ("km", "segment"):
            if granularity == "quarter":
                if not date or hour is None:
                    return {}
                dist, segs = _agg_points_buckets(conn, date, user, "quarter", hour_filter=hour)
                return dist if metric == "km" else segs

            if granularity == "hour":
                # 单日 24 小时 → 一次取点、一次遍历
                if not date:
                    return {}
                dist, segs = _agg_points_buckets(conn, date, user, "hour")
                return dist if metric == "km" else segs

            if granularity in ("year", "month", "day"):
                if metric == "km":
                    # km 的 year/month/day 已由 _agg_daily_table 处理
                    return _agg_daily_table(conn, metric, granularity, start, end, user)
                # segment 的 year/month/day → 逐日实时切段（数据量小，717 天）
                out: dict[str, float] = {}
                if not _has_table(conn, TABLE_FOOTPRINT_DAILY):
                    return out
                where = ["date >= ?", "date <= ?"]
                params: list[Any] = [start, end]
                if user:
                    where.append("user = ?")
                    params.append(user)
                days = conn.execute(
                    f"SELECT DISTINCT date FROM {TABLE_FOOTPRINT_DAILY} "
                    f"WHERE {' AND '.join(where)} ORDER BY date",
                    params,
                ).fetchall()
                for drow in days:
                    d = str(drow["date"] or "")
                    if not d:
                        continue
                    _, segs = _agg_points_buckets(conn, d, user, "day")
                    for k, v in segs.items():
                        out[k] = out.get(k, 0.0) + v
                return out

        if metric == "point" and granularity in ("hour", "quarter"):
            # 采样点数按时间桶统计（直接数点，不做距离计算）
            if not date:
                return {}
            return _agg_point_counts(conn, date, user, granularity, hour)

        return {}
    finally:
        conn.close()


def _empty_buckets(granularity: str) -> list[str]:
    """生成该粒度的**连续**桶键序列（缺失补 0，前端柱图 x 轴才不会跳）。"""
    if granularity == "hour":
        return [f"{h:02d}" for h in range(24)]
    if granularity == "quarter":
        return [f"{h:02d}:{q * 15:02d}" for h in range(24) for q in range(4)]
    return []


# ============================================================
#  接口 1：metric_buckets
# ============================================================

class FootprintMetricBucketsView(_BaseDBView):
    """通用「指标 × 粒度」分桶（图表页下钻柱状图的数据源）。"""

    url = "/api/ha_data_store/footprint/metric_buckets"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_metric_buckets"

    async def get(self, request: web.Request) -> web.Response:
        hass = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp

        q = request.query
        metric = str(q.get("metric") or "km").strip().lower()
        granularity = str(q.get("granularity") or "month").strip().lower()
        scope = str(q.get("scope") or "month").strip().lower()
        user = str(q.get("user") or "").strip()
        year = str(q.get("year") or "").strip()
        month = str(q.get("month") or "").strip()
        date = str(q.get("date") or "").strip()
        hour_raw = str(q.get("hour") or "").strip()

        if metric not in METRICS:
            return _err(f"metric 需为 {'/'.join(METRICS)}")
        if granularity not in GRANULARITIES:
            return _err(f"granularity 需为 {'/'.join(GRANULARITIES)}")
        if scope not in SCOPES:
            return _err(f"scope 需为 {'/'.join(SCOPES)}")

        hour: int | None = None
        if hour_raw != "":
            try:
                hour = int(hour_raw)
            except ValueError:
                return _err("hour 需为 0-23 的整数")
            if not 0 <= hour <= 23:
                return _err("hour 需为 0-23 的整数")

        # 必填校验
        if scope == "year" and not year:
            return _err("scope=year 时需给 year（如 2026）")
        if scope == "month" and not month:
            return _err("scope=month 时需给 month（如 2026-12）")
        if scope == "day" and not date:
            return _err("scope=day 时需给 date（如 2026-12-02）")
        if granularity in ("day", "hour", "quarter") and not date:
            return _err(f"granularity={granularity} 时需给 date（如 2026-12-02）")
        if granularity == "quarter" and hour is None:
            return _err("granularity=quarter 时需给 hour（0-23）")

        cache_key = (metric, granularity, scope, user, year, month, date, str(hour), self._db_path)
        cached = _lru_get(cache_key)
        if cached is not None:
            return self.json(cached)

        try:
            raw = await hass.async_add_executor_job(
                _aggregate,
                self._db_path, metric, granularity, scope, user, year, month, date, hour,
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[footprint-metric] 分桶失败：%s", exc)
            return _err(f"分桶计算失败：{_safe_error(exc)}", 500)

        unit, _label = METRICS[metric]
        buckets: list[dict[str, Any]] = []

        # 固定序列的粒度（hour/quarter）→ 缺失补 0
        fixed = _empty_buckets(granularity)
        if fixed:
            for key in fixed:
                val = float(raw.get(key, 0.0))
                buckets.append({
                    "key": key,
                    "label": _bucket_label(key, granularity),
                    "value": _round(val / 1000.0, 3) if metric == "km" else _round(val, 3),
                    "value_m": _round(val, 3) if metric == "km" else None,
                    "count": int(val) if metric in ("event", "segment", "point") else None,
                })
        else:
            for key in sorted(raw.keys()):
                val = float(raw[key])
                buckets.append({
                    "key": key,
                    "label": _bucket_label(key, granularity),
                    "value": _round(val / 1000.0, 3) if metric == "km" else _round(val, 3),
                    "value_m": _round(val, 3) if metric == "km" else None,
                    "count": int(val) if metric in ("event", "segment", "point") else None,
                })
            if len(buckets) > _MAX_BUCKETS:
                buckets = buckets[-_MAX_BUCKETS:]

        total_raw = sum(raw.values())
        total = {
            "value": _round(total_raw / 1000.0, 3) if metric == "km" else _round(total_raw, 3),
            "value_m": _round(total_raw, 3) if metric == "km" else None,
        }

        payload = {
            "success": True,
            "metric": metric,
            "granularity": granularity,
            "unit": unit,
            "scope": {"scope": scope, "year": year, "month": month, "date": date, "hour": hour},
            "count": len(buckets),
            "total": total,
            "buckets": buckets,
        }
        _lru_put(cache_key, payload)
        return self.json(payload)


# ============================================================
#  接口 2：card_insight
# ============================================================

def _insight_data(
    db_path: str,
    scope: str,
    user: str,
    year: str,
    month: str,
    date: str,
) -> dict[str, Any]:
    """洞察条数据。纯读，随开随算（各子查询都走索引）。"""
    conn = _db(db_path)
    try:
        start, end = _scope_range(scope, year, month, date)
        if scope == "all":
            if not _has_table(conn, TABLE_FOOTPRINT_DAILY):
                start = end = ""
            else:
                row = conn.execute(
                    f"SELECT MIN(date) AS a, MAX(date) AS b FROM {TABLE_FOOTPRINT_DAILY}"
                ).fetchone()
                start = str(row["a"] or "")
                end = str(row["b"] or "")

        out: dict[str, Any] = {}

        # ── 跨城数：footprint_city_daily 是「日 × 城」物化表 ──
        cities_crossed = 0
        if start and end and _has_table(conn, CDAY):
            where = ["date >= ?", "date <= ?"]
            params: list[Any] = [start, end]
            if user:
                where.append("user = ?")
                params.append(user)
            try:
                row = conn.execute(
                    f"SELECT COUNT(DISTINCT city) AS n FROM {CDAY} WHERE {' AND '.join(where)}",
                    params,
                ).fetchone()
                cities_crossed = int(row["n"] or 0)
            except sqlite3.Error as exc:
                _LOGGER.warning("[footprint-metric] 跨城数统计失败：%s", exc)
        out["cities_crossed"] = cities_crossed

        # ── 走得最多的城市（不需要知道「家」在哪） ──
        top_by_distance = None
        if _has_table(conn, CSUM):
            where = []
            params = []
            if user:
                where.append("user = ?")
                params.append(user)
            sql = (
                f"SELECT city, province, distance_m, visit_count, visit_minutes "
                f"FROM {CSUM} {'WHERE ' + ' AND '.join(where) if where else ''} "
                f"ORDER BY distance_m DESC LIMIT 1"
            )
            try:
                row = conn.execute(sql, params).fetchone()
                if row is not None:
                    top_by_distance = {
                        "city": str(row["city"] or ""),
                        "province": str(row["province"] or ""),
                        "distance_km": _round(float(row["distance_m"] or 0) / 1000.0, 3),
                        "visits": int(row["visit_count"] or 0),
                        "visit_minutes": int(row["visit_minutes"] or 0),
                    }
            except sqlite3.Error as exc:
                _LOGGER.warning("[footprint-metric] 走得最多城市失败：%s", exc)
        out["top_city_by_distance"] = top_by_distance

        # ── 里程环比（与上一等长周期比） ──
        change = None
        if start and end and _has_table(conn, TABLE_FOOTPRINT_DAILY):
            where = ["date >= ?", "date <= ?"]
            params = [start, end]
            if user:
                where.append("user = ?")
                params.append(user)
            try:
                row = conn.execute(
                    f"SELECT SUM(IFNULL(distance_m, 0)) AS d FROM {TABLE_FOOTPRINT_DAILY} "
                    f"WHERE {' AND '.join(where)}",
                    params,
                ).fetchone()
                current = float(row["d"] or 0)
                prev = _prev_period_distance(conn, scope, user, start, end, year, month, date)
                if prev is not None:
                    pct = None if prev <= 0 else _round((current - prev) / prev * 100.0, 1)
                    change = {
                        "vs": _prev_period_label(scope, year, month, date),
                        "pct": pct,
                        "current_km": _round(current / 1000.0, 3),
                        "prev_km": _round(prev / 1000.0, 3),
                    }
            except sqlite3.Error as exc:
                _LOGGER.warning("[footprint-metric] 里程环比失败：%s", exc)
        out["distance_change"] = change

        # ── 深夜活动（≥22:00 的最后一条事件） ──
        night = None
        last_ts = ""
        cnt = 0
        comm_table = _comm_table(conn, db_path)
        if _has_table(conn, comm_table):
            cols = _columns(conn, comm_table)
            time_col = "time" if "time" in cols else "datetime"
            try:
                sql = (
                    f"SELECT {time_col} AS t FROM {comm_table} "
                    f"WHERE substr({time_col}, 12, 2) >= '22' "
                    f"AND {time_col} >= ? AND {time_col} <= ? ORDER BY {time_col} DESC"
                )
                rows = conn.execute(sql, (start, end)).fetchall()
                cnt += len(rows)
                if rows:
                    last_ts = str(rows[0]["t"] or "")
            except sqlite3.Error as exc:
                _LOGGER.warning("[footprint-metric] 深夜通讯统计失败：%s", exc)
        if _has_table(conn, "personal_bills"):
            cols = _columns(conn, "personal_bills")
            if "bill_time" in cols:
                try:
                    sql = (
                        "SELECT bill_time AS t FROM personal_bills "
                        "WHERE substr(bill_time, 12, 2) >= '22' "
                        "AND bill_time >= ? AND bill_time <= ? ORDER BY bill_time DESC"
                    )
                    rows = conn.execute(sql, (start, end)).fetchall()
                    cnt += len(rows)
                    if rows and (not last_ts or str(rows[0]["t"] or "") > last_ts):
                        last_ts = str(rows[0]["t"] or "")
                except sqlite3.Error as exc:
                    _LOGGER.warning("[footprint-metric] 深夜账单统计失败：%s", exc)
        if cnt:
            night = {"last_event": last_ts[11:19] if len(last_ts) >= 19 else last_ts, "count": cnt}
        out["night_activity"] = night

        # ── 城市中心坐标（供前端用配置的「家」坐标算最远城市） ──
        centers: dict[str, list[float]] = {}
        if start and end and _has_table(conn, CDAY):
            where = ["date >= ?", "date <= ?"]
            params = [start, end]
            if user:
                where.append("user = ?")
                params.append(user)
            try:
                rows = conn.execute(
                    f"SELECT DISTINCT city FROM {CDAY} WHERE {' AND '.join(where)} LIMIT 60",
                    params,
                ).fetchall()
                for r in rows:
                    cname = str(r["city"] or "")
                    if not cname:
                        continue
                    try:
                        c = _city_center_of(cname)
                    except Exception:  # noqa: BLE001
                        c = None
                    if c:
                        centers[cname] = [_round(c[0], 6), _round(c[1], 6)]
            except sqlite3.Error as exc:
                _LOGGER.warning("[footprint-metric] 城市中心统计失败：%s", exc)
        out["city_centers"] = centers

        return out
    finally:
        conn.close()


def _prev_period_label(scope: str, year: str, month: str, date: str) -> str:
    if scope == "year" and year:
        return str(int(year) - 1)
    if scope == "month" and month:
        y, m = int(month[0:4]), int(month[5:7])
        y -= 1 if m == 1 else 0
        m = 12 if m == 1 else m - 1
        return f"{y:04d}-{m:02d}"
    if scope == "day" and date:
        # 前一天
        try:
            import datetime as _dt
            d = _dt.date.fromisoformat(date) - _dt.timedelta(days=1)
            return d.isoformat()
        except (ValueError, TypeError):
            return ""
    return ""


def _prev_period_distance(
    conn: sqlite3.Connection,
    scope: str,
    user: str,
    start: str,
    end: str,
    year: str,
    month: str,
    date: str,
) -> float | None:
    """上一等长周期的里程（米）。算不出返回 None。"""
    label = _prev_period_label(scope, year, month, date)
    if not label:
        return None
    if scope == "year":
        p_start, p_end = f"{label}-01-01", f"{label}-12-31"
    elif scope == "month":
        p_start = f"{label}-01"
        p_end = _month_last_day(label[0:4], int(label[5:7]))
    elif scope == "day":
        p_start = p_end = label
    else:
        # all → 与前一个等长区间比（按天数往前推）
        try:
            import datetime as _dt
            s = _dt.date.fromisoformat(start)
            e = _dt.date.fromisoformat(end)
            span = (e - s).days + 1
            p_end = (s - _dt.timedelta(days=1)).isoformat()
            p_start = (s - _dt.timedelta(days=span)).isoformat()
        except (ValueError, TypeError):
            return None

    if not _has_table(conn, TABLE_FOOTPRINT_DAILY):
        return None
    where = ["date >= ?", "date <= ?"]
    params: list[Any] = [p_start, p_end]
    if user:
        where.append("user = ?")
        params.append(user)
    try:
        row = conn.execute(
            f"SELECT SUM(IFNULL(distance_m, 0)) AS d FROM {TABLE_FOOTPRINT_DAILY} "
            f"WHERE {' AND '.join(where)}",
            params,
        ).fetchone()
        return float(row["d"] or 0)
    except sqlite3.Error:
        return None


class FootprintCardInsightView(_BaseDBView):
    """概览页洞察条。"""

    url = "/api/ha_data_store/footprint/card_insight"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_card_insight"

    async def get(self, request: web.Request) -> web.Response:
        hass = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp

        q = request.query
        scope = str(q.get("scope") or "day").strip().lower()
        user = str(q.get("user") or "").strip()
        year = str(q.get("year") or "").strip()
        month = str(q.get("month") or "").strip()
        date = str(q.get("date") or "").strip()

        if scope not in SCOPES:
            return _err(f"scope 需为 {'/'.join(SCOPES)}")
        if scope == "year" and not year:
            return _err("scope=year 时需给 year（如 2026）")
        if scope == "month" and not month:
            return _err("scope=month 时需给 month（如 2026-12）")
        if scope == "day" and not date:
            return _err("scope=day 时需给 date（如 2026-12-02）")

        try:
            insights = await hass.async_add_executor_job(
                _insight_data,
                self._db_path, scope, user, year, month, date,
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[footprint-metric] 洞察计算失败：%s", exc)
            return _err(f"洞察计算失败：{_safe_error(exc)}", 500)

        return self.json({
            "success": True,
            "scope": {"scope": scope, "year": year, "month": month, "date": date},
            "insights": insights,
        })


# ============================================================
#  接口 3：cities_top
# ============================================================

def _cities_top_data(db_path: str, start: str, end: str, user: str, limit: int) -> dict[str, Any]:
    """区间内到访城市 TopN（基于 footprint_city_daily 物化表）。"""
    conn = _db(db_path)
    try:
        if not _has_table(conn, CDAY):
            return {"count": 0, "items": []}
        where = ["date >= ?", "date <= ?"]
        params: list[Any] = [start, end]
        if user:
            where.append("user = ?")
            params.append(user)
        try:
            rows = conn.execute(
                f"SELECT city, COUNT(DISTINCT date) AS days, SUM(IFNULL(point_count, 0)) AS points, "
                f"SUM(IFNULL(distance_m, 0)) AS dist "
                f"FROM {CDAY} WHERE {' AND '.join(where)} "
                f"GROUP BY city ORDER BY days DESC, dist DESC LIMIT ?",
                (*params, int(limit)),
            ).fetchall()
        except sqlite3.Error as exc:
            _LOGGER.warning("[footprint-metric] 城市 TopN 失败：%s", exc)
            return {"count": 0, "items": []}

        items = []
        for r in rows:
            cname = str(r["city"] or "")
            if not cname:
                continue
            try:
                c = _city_center_of(cname)
            except Exception:  # noqa: BLE001
                c = None
            items.append({
                "city": cname,
                "days": int(r["days"] or 0),
                "points": int(r["points"] or 0),
                "distance_km": _round(float(r["dist"] or 0) / 1000.0, 3),
                "center": [_round(c[0], 6), _round(c[1], 6)] if c else None,
            })
        return {"count": len(items), "items": items}
    finally:
        conn.close()


class FootprintCitiesTopView(_BaseDBView):
    """区间内到访城市 TopN。"""

    url = "/api/ha_data_store/footprint/cities_top"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_cities_top"

    async def get(self, request: web.Request) -> web.Response:
        hass = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp

        q = request.query
        user = str(q.get("user") or "").strip()
        start = str(q.get("start") or "").strip()
        end = str(q.get("end") or "").strip()
        limit_raw = str(q.get("limit") or "3").strip()

        try:
            limit = max(1, min(int(limit_raw), 50))
        except ValueError:
            return _err("limit 需为 1-50 的整数")

        if not start or not end:
            return _err("需给 start 与 end（如 start=2026-12-01&end=2026-12-31）")
        if start > end:
            start, end = end, start

        try:
            data = await hass.async_add_executor_job(
                _cities_top_data, self._db_path, start, end, user, limit
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[footprint-metric] 城市 TopN 失败：%s", exc)
            return _err(f"城市 TopN 计算失败：{_safe_error(exc)}", 500)

        return self.json({
            "success": True,
            "start": start,
            "end": end,
            **data,
        })


# ============================================================
#  注册
# ============================================================

def register_api_views(hass, db_path: str) -> None:
    """注册足迹「指标 / 洞察 / 城市 TopN」三个接口。"""
    for view_cls in (
        FootprintMetricBucketsView,
        FootprintCardInsightView,
        FootprintCitiesTopView,
    ):
        hass.http.register_view(view_cls(db_path))
    _LOGGER.info("[footprint-metric] API 已注册：/api/ha_data_store/footprint/{metric_buckets,card_insight,cities_top}")
