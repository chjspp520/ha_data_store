"""一生足迹：城市里程逐级下钻 / 每日区域里程。

两个只读查询：

1. ``city_drilldown`` —— 逐级下钻（全部→年→月→日→小时）：
   每个时间桶返回「涉及的城市/区县/省 + 里程 + 点数」。

2. ``daily_regions`` —— 按日期返回每日里程与地点（省市县可选）。

数据来源与口径
--------------
- 年/月/日 粒度：读 ``footprint_city_daily``（日 × 城 × 区县，由
  ``_recalc_day`` 自动维护；已有 ``(user, date)`` 索引，毫秒级）。
- 小时粒度：``footprint_city_daily`` 没有小时列，但只出现在「指定日」这一层，
  单日直接扫 ``footprint_points``（``(user, date, ts)`` 索引，单日几百到几千点）。
- 每日总里程：``footprint_daily.distance_m``（全天路径总长，不含 gap）。
- 里程口径提示：区域级 ``distance_m`` 只归集「相邻两点同县区」的位移
  （含同县区断档，与 ``_recalc_day`` 写入 ``footprint_city_daily`` 的规则一致），
  与 ``footprint_daily.distance_m``（不含 gap、含跨区段）口径不同，二者可能不相等；
  接口同时返回两个值，避免误读。
"""
from __future__ import annotations

import calendar
import logging
import math
import re
import sqlite3
from datetime import datetime, timedelta

from ...const import FOOTPRINT_GAP_SECONDS
from ...core.security.db import connect_readonly as _connect_ro

_LOGGER = logging.getLogger(__name__)

_LEVELS = ("province", "city", "district")
_SCOPES = ("all", "year", "month", "day")
_LEVEL_COLS = {
    "province": ("province",),
    "city": ("province", "city"),
    "district": ("province", "city", "district"),
}
_BUCKET_TYPE = {"all": "year", "year": "month", "month": "day", "day": "hour"}


def _haversine_m(lon1, lat1, lon2, lat2) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, h)))


def _norm_level(raw) -> str:
    s = str(raw or "city").strip().lower()
    if s in ("county", "区县", "县"):
        return "district"
    if s == "市":
        return "city"
    if s == "省":
        return "province"
    return s if s in _LEVELS else "city"


def _flag(raw) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def _km(meters) -> float:
    return round(float(meters or 0.0) / 1000.0, 3)


def _region_dict(cols: tuple, vals: tuple) -> dict:
    return {c: str(v or "") for c, v in zip(cols, vals)}


def _sorted_regions(bucket_map: dict, cols: tuple) -> list[dict]:
    out = []
    for key, v in bucket_map.items():
        item = _region_dict(cols, key)
        item["distance_m"] = round(float(v.get("dist") or 0.0), 3)
        item["distance_km"] = _km(v.get("dist") or 0.0)
        item["point_count"] = int(v.get("pts") or 0)
        out.append(item)
    out.sort(key=lambda x: (
        -x["distance_m"], -x["point_count"],
        tuple(x.get(c, "") for c in cols),
    ))
    return out


def _bucket(period: str, region_map: dict, cols: tuple) -> dict:
    dist = sum(float(v.get("dist") or 0.0) for v in region_map.values())
    pts = sum(int(v.get("pts") or 0) for v in region_map.values())
    return {
        "period": period,
        "distance_m": round(dist, 3),
        "distance_km": _km(dist),
        "point_count": pts,
        "regions": _sorted_regions(region_map, cols),
    }


def _empty_bucket(period: str) -> dict:
    return {
        "period": period,
        "distance_m": 0.0,
        "distance_km": 0.0,
        "point_count": 0,
        "regions": [],
    }


def _parse_day(text: str) -> datetime | None:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(text or "")):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return None


def _parse_month(text: str) -> tuple[int, int] | None:
    if not re.fullmatch(r"\d{4}-\d{2}", str(text or "")):
        return None
    try:
        dt = datetime.strptime(text + "-01", "%Y-%m-%d")
    except ValueError:
        return None
    return dt.year, dt.month


def _parse_year(text: str) -> int | None:
    if not re.fullmatch(r"\d{4}", str(text or "")):
        return None
    year = int(text)
    return year if 1900 <= year <= 2999 else None


def _hour_of(dt_text, ts) -> int:
    raw = str(dt_text or "")
    if len(raw) >= 13 and raw[11:13].isdigit():
        return max(0, min(23, int(raw[11:13])))
    try:
        return max(0, min(23, int(datetime.utcfromtimestamp(int(ts)).strftime("%H"))))
    except Exception:  # noqa: BLE001
        return 0


def _hourly_buckets(conn: sqlite3.Connection, day: str, user: str,
                    cols: tuple, fill: bool) -> list[dict]:
    """单日按小时聚合（直接扫 footprint_points，口径与 ``_recalc_day`` 一致）。

    · 点：按自身时间戳归小时，只统计 city 非空的点；
    · 里程：相邻点间隔 > 0 且前后 city+district 相同时归到**前一个点**所在小时
      （含 >300s 断档的同县区位移，与 ``footprint_city_daily`` 同规则）。
    """
    sql = (
        "SELECT user, ts, datetime, lon, lat, province, city, district "
        "FROM footprint_points WHERE date = ?"
    )
    params: list = [day]
    if user:
        sql += " AND user = ?"
        params.append(user)
    sql += " ORDER BY user, ts, id"
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error as exc:
        _LOGGER.debug("[footprint] 小时下钻读取点失败: %s", exc)
        return []

    hours: dict[int, dict] = {}

    def _slot(hour: int, vals: tuple) -> dict:
        hmap = hours.setdefault(hour, {})
        return hmap.setdefault(vals, {"dist": 0.0, "pts": 0})

    prev = None
    for row in rows:
        city = str(row["city"] or "").strip()
        province = str(row["province"] or "").strip()
        district = str(row["district"] or "").strip()
        row_hour = _hour_of(row["datetime"], row["ts"])
        if city:
            vals = tuple({"province": province, "city": city, "district": district}[c]
                         for c in cols)
            _slot(row_hour, vals)["pts"] += 1
        if prev is not None and prev["user"] == row["user"]:
            step = int(row["ts"] or 0) - int(prev["ts"] or 0)
            if step > 0 and city and prev["city"]:
                if prev["city"] == city and prev["district"] == district:
                    try:
                        seg = _haversine_m(
                            float(prev["lon"]), float(prev["lat"]),
                            float(row["lon"]), float(row["lat"]),
                        )
                    except (TypeError, ValueError):
                        seg = 0.0
                    if seg > 0:
                        pvals = tuple(
                            {"province": prev["province"], "city": prev["city"],
                             "district": prev["district"]}[c]
                            for c in cols
                        )
                        _slot(prev["hour"], pvals)["dist"] += seg
        prev = {
            "user": row["user"], "ts": row["ts"], "lon": row["lon"], "lat": row["lat"],
            "province": province, "city": city, "district": district,
            "hour": row_hour,
        }

    hour_list = list(range(24)) if fill else sorted(hours.keys())
    return [_bucket(f"{h:02d}", hours.get(h, {}), cols) for h in hour_list]


def city_drilldown(db_path: str, user: str = "", scope: str = "all",
                   value: str = "", level: str = "city",
                   fill=False) -> dict:
    """城市里程逐级下钻。

    scope=all   → 每一年（period=YYYY）
    scope=year  → 指定年每个月（value=YYYY，period=YYYY-MM）
    scope=month → 指定月每一天（value=YYYY-MM，period=YYYY-MM-DD）
    scope=day   → 指定日每个小时（value=YYYY-MM-DD，period=HH）
    level       → province / city / district
    fill        → 补齐空桶（年/月/日按日历补齐，小时补齐 0~23）
    """
    scope = str(scope or "all").strip().lower()
    if scope not in _SCOPES:
        return {"success": False, "error": "scope 只能是 all / year / month / day"}
    level = str(level or "city").strip().lower()
    if level not in _LEVELS:
        return {"success": False, "error": "level 只能是 province / city / district"}
    cols = _LEVEL_COLS[level]
    fill_flag = _flag(fill)
    val = str(value or "").strip()
    user = str(user or "").strip()

    if scope == "year":
        year = _parse_year(val)
        if year is None:
            return {"success": False, "error": "scope=year 需要 value=YYYY"}
        val = f"{year:04d}"
    elif scope == "month":
        ym = _parse_month(val)
        if ym is None:
            return {"success": False, "error": "scope=month 需要 value=YYYY-MM"}
        year, month = ym
        val = f"{year:04d}-{month:02d}"
    elif scope == "day":
        dt = _parse_day(val)
        if dt is None:
            return {"success": False, "error": "scope=day 需要 value=YYYY-MM-DD"}
        val = dt.strftime("%Y-%m-%d")

    try:
        conn = _connect_ro(db_path, timeout=30)
    except sqlite3.Error as exc:
        _LOGGER.debug("[footprint] 城市下钻连接失败: %s", exc)
        return {"success": False, "error": "足迹城市日表未就绪或查询失败（请稍后重试）"}
    try:
        if scope == "day":
            buckets = _hourly_buckets(conn, val, user, cols, fill_flag)
        else:
            if scope == "all":
                period_expr = "substr(date, 1, 4)"
                where, params = "", []
            elif scope == "year":
                period_expr = "substr(date, 1, 7)"
                where = " AND date >= ? AND date <= ?"
                params = [f"{val}-01-01", f"{val}-12-31"]
            else:  # month
                period_expr = "date"
                year, month = int(val[:4]), int(val[5:7])
                last_day = calendar.monthrange(year, month)[1]
                where = " AND date >= ? AND date <= ?"
                params = [f"{val}-01", f"{val}-{last_day:02d}"]
            sel = ", ".join(f"COALESCE({c}, '') AS {c}" for c in cols)
            sql = (
                f"SELECT {period_expr} AS period, {sel}, "
                f"COALESCE(SUM(point_count), 0) AS pts, "
                f"COALESCE(SUM(distance_m), 0) AS dist "
                f"FROM footprint_city_daily WHERE 1=1"
            )
            args: list = []
            if user:
                sql += " AND user = ?"
                args.append(user)
            sql += where
            args.extend(params)
            sql += f" GROUP BY period, {', '.join(cols)} ORDER BY period"

            raw: dict[str, dict] = {}
            for row in conn.execute(sql, args):
                period = str(row["period"] or "")
                if not period:
                    continue
                key = tuple(str(row[c] or "") for c in cols)
                rmap = raw.setdefault(period, {})
                slot = rmap.setdefault(key, {"dist": 0.0, "pts": 0})
                slot["dist"] += float(row["dist"] or 0.0)
                slot["pts"] += int(row["pts"] or 0)

            periods = list(raw.keys())
            if fill_flag:
                if scope == "all" and periods:
                    y0, y1 = min(int(p) for p in periods), max(int(p) for p in periods)
                    periods = [f"{y:04d}" for y in range(y0, y1 + 1)]
                elif scope == "year":
                    periods = [f"{int(val[:4]):04d}-{m:02d}" for m in range(1, 13)]
                elif scope == "month":
                    year, month = int(val[:4]), int(val[5:7])
                    last_day = calendar.monthrange(year, month)[1]
                    periods = [f"{val}-{d:02d}" for d in range(1, last_day + 1)]
                else:
                    periods = sorted(periods)
            else:
                periods = sorted(periods)
            buckets = [
                _bucket(p, raw.get(p, {}), cols) if p in raw else _empty_bucket(p)
                for p in periods
            ]

        total_m = sum(float(b.get("distance_m") or 0.0) for b in buckets)
        total_pts = sum(int(b.get("point_count") or 0) for b in buckets)
        return {
            "success": True,
            "scope": scope,
            "value": val if scope != "all" else "",
            "user": user or "all",
            "level": level,
            "bucket_type": _BUCKET_TYPE[scope],
            "count": len(buckets),
            "buckets": buckets,
            "totals": {
                "distance_m": round(total_m, 3),
                "distance_km": _km(total_m),
                "point_count": total_pts,
                "bucket_count": len(buckets),
            },
            "note": "区域里程只归集同县区相邻位移（含同县区断档），与 footprint_daily.distance_m（不含 gap）口径不同，两者可能不相等",
        }
    except sqlite3.Error as exc:
        _LOGGER.debug("[footprint] 城市下钻查询失败: %s", exc)
        return {"success": False, "error": "足迹城市日表未就绪或查询失败（请稍后重试）"}
    finally:
        conn.close()


def daily_regions(db_path: str, user: str = "", start: str = "",
                  end: str = "", level: str = "city",
                  fill=False) -> dict:
    """按日期返回每日里程与地点（省市县可选）。

    返回 items 按日期升序；``distance_m`` 为 footprint_daily 的当日总里程
    （与 ``/footprint/distance_by_day`` 同口径），``regions`` 为行政区分摊
    （只归集同县区相邻位移，合计可能小于 ``distance_m``）。
    """
    level = str(level or "city").strip().lower()
    if level not in _LEVELS:
        return {"success": False, "error": "level 只能是 province / city / district"}
    cols = _LEVEL_COLS[level]
    fill_flag = _flag(fill)
    user = str(user or "").strip()
    start_s = str(start or "").strip()
    end_s = str(end or "").strip()
    if start_s:
        dt = _parse_day(start_s)
        if dt is None:
            return {"success": False, "error": "start 需为 YYYY-MM-DD"}
        start_s = dt.strftime("%Y-%m-%d")
    if end_s:
        dt = _parse_day(end_s)
        if dt is None:
            return {"success": False, "error": "end 需为 YYYY-MM-DD"}
        end_s = dt.strftime("%Y-%m-%d")
    if start_s and end_s and start_s > end_s:
        return {"success": False, "error": "start 不能晚于 end"}

    try:
        conn = _connect_ro(db_path, timeout=30)
    except sqlite3.Error as exc:
        _LOGGER.debug("[footprint] 每日区域连接失败: %s", exc)
        return {"success": False, "error": "足迹日表未就绪或查询失败（请稍后重试）"}
    try:
        # ① 各日期 × 区域聚合（footprint_city_daily）
        sel = ", ".join(f"COALESCE({c}, '') AS {c}" for c in cols)
        sql = (
            f"SELECT date, {sel}, COALESCE(SUM(point_count), 0) AS pts, "
            f"COALESCE(SUM(distance_m), 0) AS dist "
            f"FROM footprint_city_daily WHERE 1=1"
        )
        args: list = []
        if user:
            sql += " AND user = ?"
            args.append(user)
        if start_s:
            sql += " AND date >= ?"
            args.append(start_s)
        if end_s:
            sql += " AND date <= ?"
            args.append(end_s)
        sql += f" GROUP BY date, {', '.join(cols)} ORDER BY date"

        day_regions: dict[str, dict] = {}
        for row in conn.execute(sql, args):
            day = str(row["date"] or "")
            if not day:
                continue
            key = tuple(str(row[c] or "") for c in cols)
            rmap = day_regions.setdefault(day, {})
            slot = rmap.setdefault(key, {"dist": 0.0, "pts": 0})
            slot["dist"] += float(row["dist"] or 0.0)
            slot["pts"] += int(row["pts"] or 0)

        # ② 每日总里程（footprint_daily：全天路径总长，不含 gap）
        dsql = f"SELECT date, COALESCE(SUM(point_count), 0) AS pts, " \
               f"COALESCE(SUM(distance_m), 0) AS dist FROM footprint_daily WHERE 1=1"
        dargs: list = []
        if user:
            dsql += " AND user = ?"
            dargs.append(user)
        if start_s:
            dsql += " AND date >= ?"
            dargs.append(start_s)
        if end_s:
            dsql += " AND date <= ?"
            dargs.append(end_s)
        dsql += " GROUP BY date ORDER BY date"
        day_totals: dict[str, tuple] = {}
        try:
            for row in conn.execute(dsql, dargs):
                day = str(row["date"] or "")
                if day:
                    day_totals[day] = (
                        int(row["pts"] or 0), float(row["dist"] or 0.0),
                    )
        except sqlite3.Error as exc:
            _LOGGER.debug("[footprint] 日汇总读取失败: %s", exc)

        dates = set(day_regions) | set(day_totals)
        if fill_flag:
            if start_s or end_s or dates:
                d0 = start_s or min(dates)
                d1 = end_s or max(dates)
                try:
                    dt0 = datetime.strptime(d0, "%Y-%m-%d")
                    dt1 = datetime.strptime(d1, "%Y-%m-%d")
                except ValueError:
                    dt0 = dt1 = None
                if dt0 and dt1:
                    span = (dt1 - dt0).days + 1
                    if span > 3660:
                        return {"success": False,
                                "error": "fill 日期跨度过大（最多 3660 天）"}
                    cur = dt0
                    while cur <= dt1:
                        dates.add(cur.strftime("%Y-%m-%d"))
                        cur += timedelta(days=1)

        items = []
        for day in sorted(dates):
            rmap = day_regions.get(day, {})
            regions = _sorted_regions(rmap, cols)
            reg_dist = sum(float(r.get("distance_m") or 0.0) for r in regions)
            reg_pts = sum(int(r.get("point_count") or 0) for r in regions)
            if day in day_totals:
                total_pts, total_dist = day_totals[day]
            else:
                total_pts, total_dist = reg_pts, reg_dist
            items.append({
                "date": day,
                "distance_m": round(float(total_dist), 3),
                "distance_km": _km(total_dist),
                "point_count": int(total_pts),
                "regions_distance_m": round(reg_dist, 3),
                "regions_point_count": int(reg_pts),
                "regions": regions,
            })

        total_m = sum(float(it["distance_m"]) for it in items)
        total_pts = sum(int(it["point_count"]) for it in items)
        return {
            "success": True,
            "user": user or "all",
            "level": level,
            "start": start_s,
            "end": end_s,
            "count": len(items),
            "items": items,
            "totals": {
                "distance_m": round(total_m, 3),
                "distance_km": _km(total_m),
                "point_count": total_pts,
            },
            "note": "distance_m 取 footprint_daily 当日总里程（不含 gap）；regions[].distance_m 只归集同县区相邻位移（含同县区断档），口径不同、可能不相等",
        }
    except sqlite3.Error as exc:
        _LOGGER.debug("[footprint] 每日区域里程查询失败: %s", exc)
        return {"success": False, "error": "足迹日表未就绪或查询失败（请稍后重试）"}
    finally:
        conn.close()
