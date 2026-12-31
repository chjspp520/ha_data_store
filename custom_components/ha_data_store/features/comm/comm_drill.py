"""通讯数据：每日通讯与地点 / 通讯逐级下钻（与一生足迹 daily_regions / city_drilldown 同形）。

两个只读查询（通过 ``/api/ha_data_store/comm?type=daily_regions|city_drilldown`` 调用）：

1. ``daily_regions``   —— 按日期返回每日通讯指标与地点（省 / 市 / 县可选）。
2. ``city_drilldown``  —— 逐级下钻（全部→年→月→日→小时），每个时间桶返回涉及的地点与通讯指标。

数据来源与口径
--------------
- 通讯动态表 ``attr_<type_name>``（由 ``comm.resolve_comm_type_name`` 解析，缺省自动探测）。
- 时间列 ``time``（'YYYY-MM-DD HH:MM:SS'），按 SUBSTR 分桶。
- 地点列：优先 ``province`` / ``city`` / ``district``（老表缺失时回退 ``location``）。
- 指标：``count`` 条数、``traffic_mb`` 流量合计（traffic_usage，MB）、``sms_count`` /
  ``wechat_count`` / ``call_count`` 按 ``channel`` 归类（兼容中文与英文别名）、
  ``call_duration_sec`` 仅统计语音 / 电话 / 通话渠道的 duration（秒）、``cost`` 费用合计。
"""
from __future__ import annotations

import calendar
import re
import sqlite3
from datetime import datetime, timedelta

from ...const import get_attr_table_name
from ...core.security.db import connect_query_only as _connect_ro

_LEVELS = ("province", "city", "district")
_SCOPES = ("all", "year", "month", "day")
_LEVEL_COLS = {
    "province": ("province",),
    "city": ("province", "city"),
    "district": ("province", "city", "district"),
}
_BUCKET_TYPE = {"all": "year", "year": "month", "month": "day", "day": "hour"}

# channel 归类别名：中文（真实库取值）+ 英文别名（兼容自定义表）
_CH_SMS = ("短信", "sms")
_CH_WECHAT = ("微信", "wechat")
_CH_CALL = ("语音", "电话", "通话", "call", "phone")

_METRIC_KEYS = (
    "count", "traffic_mb", "sms_count", "wechat_count",
    "call_count", "call_duration_sec", "cost",
)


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


def _sql_in(names: tuple) -> str:
    return ",".join("'" + str(n).replace("'", "''") + "'" for n in names)


def _open_table(db_path: str, type_name: str):
    tbl = get_attr_table_name(type_name)
    conn = _connect_ro(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
        ).fetchone()
        if not exists:
            try:
                from .comm import CommTableMissing
            except Exception:  # noqa: BLE001
                CommTableMissing = ValueError  # type: ignore[assignment,misc]
            raise CommTableMissing(
                f"未找到通讯数据表 {tbl}（请先在「系统配置 → 属性提取」中配置通讯数据采集）"
            )
        cols = {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{tbl}")')}
        if "time" not in cols:
            raise ValueError("通讯数据表缺少 time 列，无法按时间统计")
        return conn, tbl, cols
    except Exception:
        conn.close()
        raise


def _region_exprs(cols: set, level: str) -> list[tuple[str, str]]:
    """地点列 → [(输出键, SQL 表达式)]；老表缺失省市区列时回退 location / 空串。"""
    out: list[tuple[str, str]] = []
    for name in _LEVEL_COLS[level]:
        if name == "province":
            col = "province" if "province" in cols else None
        elif name == "city":
            col = "city" if "city" in cols else ("location" if "location" in cols else None)
        else:
            col = "district" if "district" in cols else ("location" if "location" in cols else None)
        expr = f'COALESCE("{col}", \'\')' if col else "''"
        out.append((name, expr))
    return out


def _metric_sql(cols: set) -> str:
    """通讯指标聚合 SQL（所有列都做存在性兜底，老表缺列也不会报错）。"""
    has_ch = "channel" in cols
    traffic = 'COALESCE("traffic_usage", 0)' if "traffic_usage" in cols else "0"
    duration = 'COALESCE("duration", 0)' if "duration" in cols else "0"
    cost = 'COALESCE("cost", 0)' if "cost" in cols else "0"

    def cond_sum(names: tuple, inner: str) -> str:
        if not has_ch:
            return "0"
        return (f'SUM(CASE WHEN "channel" IN ({_sql_in(names)}) '
                f"THEN {inner} ELSE 0 END)")

    return ", ".join([
        "COUNT(*) AS count",
        f"COALESCE(SUM({traffic}), 0) AS traffic_mb",
        f"({cond_sum(_CH_SMS, '1')}) AS sms_count",
        f"({cond_sum(_CH_WECHAT, '1')}) AS wechat_count",
        f"({cond_sum(_CH_CALL, '1')}) AS call_count",
        f"({cond_sum(_CH_CALL, duration)}) AS call_duration_sec",
        f"COALESCE(SUM({cost}), 0) AS cost",
    ])


def _zero_raw() -> dict:
    return {k: 0.0 for k in _METRIC_KEYS}


def _row_raw(row) -> dict:
    return {
        "count": float(row["count"] or 0),
        "traffic_mb": float(row["traffic_mb"] or 0),
        "sms_count": float(row["sms_count"] or 0),
        "wechat_count": float(row["wechat_count"] or 0),
        "call_count": float(row["call_count"] or 0),
        "call_duration_sec": float(row["call_duration_sec"] or 0),
        "cost": float(row["cost"] or 0),
    }


def _acc_raw(dst: dict, src: dict) -> None:
    for k in _METRIC_KEYS:
        dst[k] += float(src.get(k) or 0)


def _shape_metrics(raw: dict) -> dict:
    return {
        "count": int(round(float(raw.get("count") or 0))),
        "traffic_mb": round(float(raw.get("traffic_mb") or 0.0), 3),
        "sms_count": int(round(float(raw.get("sms_count") or 0))),
        "wechat_count": int(round(float(raw.get("wechat_count") or 0))),
        "call_count": int(round(float(raw.get("call_count") or 0))),
        "call_duration_sec": int(round(float(raw.get("call_duration_sec") or 0))),
        "cost": round(float(raw.get("cost") or 0.0), 4),
    }


def _sorted_regions(rmap: dict, level_cols: tuple) -> list[dict]:
    out = []
    for key, raw in rmap.items():
        item = {c: key[i] for i, c in enumerate(level_cols)}
        item.update(_shape_metrics(raw))
        out.append(item)
    out.sort(key=lambda x: (
        -x["count"], -x["traffic_mb"], -x["cost"],
        tuple(x.get(c, "") for c in level_cols),
    ))
    return out


def _bucket(period: str, rmap: dict, level_cols: tuple) -> dict:
    total = _zero_raw()
    for raw in rmap.values():
        _acc_raw(total, raw)
    item = {"period": period}
    item.update(_shape_metrics(total))
    item["regions"] = _sorted_regions(rmap, level_cols)
    return item


def _sum_raw(rmap: dict) -> dict:
    total = _zero_raw()
    for raw in rmap.values():
        _acc_raw(total, raw)
    return total


def daily_regions(db_path: str, type_name: str, params: dict | None = None) -> dict:
    """按日期返回每日通讯指标与地点（省 / 市 / 县可选）。

    参数（params）：start / end（YYYY-MM-DD，闭区间，可留空=全部数据）、
    level（province / city / district，默认 city）、fill（1=补齐空缺日期）。
    """
    params = params or {}
    level = _norm_level(params.get("level"))
    fill_flag = _flag(params.get("fill"))
    start_s = str(params.get("start") or "").strip()
    end_s = str(params.get("end") or "").strip()
    if start_s:
        dt = _parse_day(start_s)
        if dt is None:
            raise ValueError("start 需为 YYYY-MM-DD")
        start_s = dt.strftime("%Y-%m-%d")
    if end_s:
        dt = _parse_day(end_s)
        if dt is None:
            raise ValueError("end 需为 YYYY-MM-DD")
        end_s = dt.strftime("%Y-%m-%d")
    if start_s and end_s and start_s > end_s:
        raise ValueError("start 不能晚于 end")

    conn, tbl, cols = _open_table(db_path, type_name)
    try:
        exprs = _region_exprs(cols, level)
        level_cols = tuple(name for name, _ in exprs)
        sel_regions = ", ".join(f'{expr} AS "{name}"' for name, expr in exprs)
        where_parts = ["IFNULL(time, '') <> ''"]
        args: list = []
        if start_s:
            where_parts.append("time >= ?")
            args.append(start_s + " 00:00:00")
        if end_s:
            where_parts.append("time <= ?")
            args.append(end_s + " 23:59:59")
        where_sql = " WHERE " + " AND ".join(where_parts)
        region_group = ", ".join(expr for _, expr in exprs)
        sql = (
            f"SELECT SUBSTR(time, 1, 10) AS period, {sel_regions}, {_metric_sql(cols)} "
            f'FROM "{tbl}"{where_sql} '
            f"GROUP BY SUBSTR(time, 1, 10), {region_group} ORDER BY period"
        )
        day_regions: dict[str, dict] = {}
        for row in conn.execute(sql, args):
            day = str(row["period"] or "")[:10]
            if not day:
                continue
            key = tuple(str(row[name] or "") for name in level_cols)
            rmap = day_regions.setdefault(day, {})
            slot = rmap.setdefault(key, _zero_raw())
            _acc_raw(slot, _row_raw(row))

        dates = set(day_regions.keys())
        if fill_flag and (start_s or end_s or dates):
            d0 = start_s or min(dates)
            d1 = end_s or max(dates)
            try:
                dt0 = datetime.strptime(d0, "%Y-%m-%d")
                dt1 = datetime.strptime(d1, "%Y-%m-%d")
            except ValueError:
                dt0 = dt1 = None
            if dt0 and dt1:
                if (dt1 - dt0).days + 1 > 3660:
                    raise ValueError("fill 日期跨度过大（最多 3660 天）")
                cur = dt0
                while cur <= dt1:
                    dates.add(cur.strftime("%Y-%m-%d"))
                    cur += timedelta(days=1)

        items = []
        grand = _zero_raw()
        for day in sorted(dates):
            rmap = day_regions.get(day, {})
            total = _sum_raw(rmap)
            _acc_raw(grand, total)
            item = {"date": day}
            item.update(_shape_metrics(total))
            item["regions"] = _sorted_regions(rmap, level_cols)
            items.append(item)

        return {
            "level": level,
            "start": start_s,
            "end": end_s,
            "count": len(items),
            "items": items,
            "totals": _shape_metrics(grand),
            "note": "regions 按地点分层聚合；无地点的记录归入空字符串地点；call_duration_sec 仅统计语音/电话/通话渠道",
        }
    finally:
        conn.close()


def city_drilldown(db_path: str, type_name: str, params: dict | None = None) -> dict:
    """通讯逐级下钻：全部→年→月→日→小时（可选省 / 市 / 县）。

    参数：scope=all|year|month|day、value（year=YYYY；month=YYYY-MM；day=YYYY-MM-DD）、
    level=province|city|district（默认 city）、fill=1 补齐空桶。
    """
    params = params or {}
    scope = str(params.get("scope") or "all").strip().lower()
    if scope not in _SCOPES:
        raise ValueError("scope 只能是 all / year / month / day")
    level = _norm_level(params.get("level"))
    fill_flag = _flag(params.get("fill"))
    val = str(params.get("value") or "").strip()
    if not val:
        if scope == "year":
            val = str(params.get("year") or "").strip()
        elif scope == "month":
            val = str(params.get("month") or "").strip()
        elif scope == "day":
            val = str(params.get("date") or params.get("day") or "").strip()
    if scope == "year":
        year = _parse_year(val)
        if year is None:
            raise ValueError("scope=year 需要 value=YYYY")
        val = f"{year:04d}"
    elif scope == "month":
        ym = _parse_month(val)
        if ym is None:
            raise ValueError("scope=month 需要 value=YYYY-MM")
        year, month = ym
        val = f"{year:04d}-{month:02d}"
    elif scope == "day":
        dt = _parse_day(val)
        if dt is None:
            raise ValueError("scope=day 需要 value=YYYY-MM-DD")
        val = dt.strftime("%Y-%m-%d")

    conn, tbl, cols = _open_table(db_path, type_name)
    try:
        exprs = _region_exprs(cols, level)
        level_cols = tuple(name for name, _ in exprs)
        sel_regions = ", ".join(f'{expr} AS "{name}"' for name, expr in exprs)
        region_group = ", ".join(expr for _, expr in exprs)

        args: list = []
        if scope == "all":
            period_expr = "SUBSTR(time, 1, 4)"
            where_sql = " WHERE IFNULL(time, '') <> ''"
        elif scope == "year":
            period_expr = "SUBSTR(time, 1, 7)"
            where_sql = " WHERE time >= ? AND time <= ?"
            args = [f"{val}-01-01 00:00:00", f"{val}-12-31 23:59:59"]
        elif scope == "month":
            period_expr = "SUBSTR(time, 1, 10)"
            where_sql = " WHERE time >= ? AND time <= ?"
            year, month = int(val[:4]), int(val[5:7])
            last_day = calendar.monthrange(year, month)[1]
            args = [f"{val}-01 00:00:00", f"{val}-{last_day:02d} 23:59:59"]
        else:  # day
            period_expr = "SUBSTR(time, 12, 2)"
            where_sql = " WHERE time >= ? AND time <= ?"
            args = [f"{val} 00:00:00", f"{val} 23:59:59"]

        sql = (
            f"SELECT {period_expr} AS period, {sel_regions}, {_metric_sql(cols)} "
            f'FROM "{tbl}"{where_sql} '
            f"GROUP BY {period_expr}, {region_group} ORDER BY period"
        )
        raw: dict[str, dict] = {}
        for row in conn.execute(sql, args):
            period = str(row["period"] or "")
            if scope == "day":
                period = period[:2]
                if period.isdigit():
                    period = period.zfill(2)
            if not period:
                continue
            key = tuple(str(row[name] or "") for name in level_cols)
            rmap = raw.setdefault(period, {})
            slot = rmap.setdefault(key, _zero_raw())
            _acc_raw(slot, _row_raw(row))

        periods = sorted(raw.keys())
        if fill_flag:
            if scope == "all":
                digits = [int(p) for p in periods if p.isdigit()]
                if digits:
                    periods = [f"{y:04d}" for y in range(min(digits), max(digits) + 1)]
            elif scope == "year":
                periods = [f"{val[:4]}-{m:02d}" for m in range(1, 13)]
            elif scope == "month":
                year, month = int(val[:4]), int(val[5:7])
                last_day = calendar.monthrange(year, month)[1]
                periods = [f"{val}-{d:02d}" for d in range(1, last_day + 1)]
            else:
                periods = [f"{h:02d}" for h in range(24)]

        buckets = [_bucket(p, raw.get(p, {}), level_cols) for p in periods]
        grand = _zero_raw()
        for rmap in raw.values():
            for slot in rmap.values():
                _acc_raw(grand, slot)
        totals = _shape_metrics(grand)
        totals["bucket_count"] = len(buckets)
        return {
            "scope": scope,
            "value": val if scope != "all" else "",
            "level": level,
            "bucket_type": _BUCKET_TYPE[scope],
            "count": len(buckets),
            "buckets": buckets,
            "totals": totals,
            "note": "regions 按地点分层聚合；无地点的记录归入空字符串地点；call_duration_sec 仅统计语音/电话/通话渠道",
        }
    except sqlite3.Error as exc:
        raise ValueError(f"通讯数据查询失败：{exc}") from exc
    finally:
        conn.close()
