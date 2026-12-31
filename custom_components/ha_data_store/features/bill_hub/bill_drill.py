"""个人账单：每日账单与地点 / 账单逐级下钻（与一生足迹 daily_regions / city_drilldown 同形）。

两个只读查询（通过 ``/api/ha_data_store/bill?type=bill_daily_regions|bill_city_drilldown`` 调用）：

1. ``bill_daily_regions``   —— 按日期返回每日账单指标与地点（省 / 市 / 县可选）。
2. ``bill_city_drilldown``  —— 逐级下钻（全部→年→月→日→小时），每个时间桶返回涉及的地点与账单指标。

数据来源与口径
--------------
- 表 ``personal_bills``（固定结构，字段：bill_time / amount / direction / province /
  city / location；location 对应「区县」）。
- 指标：``amount`` 金额合计（所有方向）、``count`` 笔数、``income`` direction=收入、
  ``expense`` direction=支出、``none_amount`` 其余方向（不计收支 / 其他）。
- 地点键统一输出 ``province`` / ``city`` / ``district``（district 取 personal_bills.location），
  与足迹接口保持同形。
"""
from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta

from ...core.security.db import connect_readonly as _connect_ro

_TABLE = "personal_bills"
_LEVELS = ("province", "city", "district")
_SCOPES = ("all", "year", "month", "day")
_LEVEL_COLS = {
    "province": ("province",),
    "city": ("province", "city"),
    "district": ("province", "city", "district"),
}
_BUCKET_TYPE = {"all": "year", "year": "month", "month": "day", "day": "hour"}
# 输出键 → personal_bills 实际列
_REGION_SRC_COL = {"province": "province", "city": "city", "district": "location"}
_METRIC_KEYS = ("amount", "count", "income", "expense", "none_amount")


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


def _region_exprs(level: str) -> list[tuple[str, str]]:
    out = []
    for name in _LEVEL_COLS[level]:
        col = _REGION_SRC_COL[name]
        out.append((name, f"COALESCE({col}, '')"))
    return out


def _metric_sql() -> str:
    amt = "COALESCE(amount, 0)"
    return ", ".join([
        f"COALESCE(SUM({amt}), 0) AS amount",
        "COUNT(*) AS count",
        f"COALESCE(SUM(CASE WHEN direction = '收入' THEN {amt} ELSE 0 END), 0) AS income",
        f"COALESCE(SUM(CASE WHEN direction = '支出' THEN {amt} ELSE 0 END), 0) AS expense",
        ("COALESCE(SUM(CASE WHEN IFNULL(direction, '') NOT IN ('收入', '支出') "
         f"THEN {amt} ELSE 0 END), 0) AS none_amount"),
    ])


def _zero_raw() -> dict:
    return {k: 0.0 for k in _METRIC_KEYS}


def _row_raw(row) -> dict:
    return {
        "amount": float(row["amount"] or 0),
        "count": float(row["count"] or 0),
        "income": float(row["income"] or 0),
        "expense": float(row["expense"] or 0),
        "none_amount": float(row["none_amount"] or 0),
    }


def _acc_raw(dst: dict, src: dict) -> None:
    for k in _METRIC_KEYS:
        dst[k] += float(src.get(k) or 0)


def _sum_raw(rmap: dict) -> dict:
    total = _zero_raw()
    for raw in rmap.values():
        _acc_raw(total, raw)
    return total


def _shape_metrics(raw: dict) -> dict:
    return {
        "amount": round(float(raw.get("amount") or 0.0), 2),
        "count": int(round(float(raw.get("count") or 0))),
        "income": round(float(raw.get("income") or 0.0), 2),
        "expense": round(float(raw.get("expense") or 0.0), 2),
        "none_amount": round(float(raw.get("none_amount") or 0.0), 2),
    }


def _sorted_regions(rmap: dict, level_cols: tuple) -> list[dict]:
    out = []
    for key, raw in rmap.items():
        item = {c: key[i] for i, c in enumerate(level_cols)}
        item.update(_shape_metrics(raw))
        out.append(item)
    out.sort(key=lambda x: (
        -x["amount"], -x["count"], tuple(x.get(c, "") for c in level_cols),
    ))
    return out


def _bucket(period: str, rmap: dict, level_cols: tuple) -> dict:
    total = _sum_raw(rmap)
    item = {"period": period}
    item.update(_shape_metrics(total))
    item["regions"] = _sorted_regions(rmap, level_cols)
    return item


def _open_db(db_path: str):
    conn = _connect_ro(db_path, timeout=30)
    try:
        # 只需要检查表是否存在；用一次轻量 SELECT 代替 PRAGMA（只读连接拒绝 PRAGMA）
        conn.execute(f"SELECT 1 FROM {_TABLE} LIMIT 1").fetchall()
    except Exception as exc:
        conn.close()
        raise ValueError(
            "账单表 personal_bills 未就绪或查询失败（请稍后重试）"
        ) from exc
    return conn


def bill_daily_regions(db_path: str, params: dict | None = None) -> dict:
    """按日期返回每日账单指标与地点（省 / 市 / 县可选）。

    参数：start / end（YYYY-MM-DD，闭区间，可留空=全部数据）、
    level=province|city|district（默认 city）、fill=1 补齐空缺日期。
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

    conn = _open_db(db_path)
    try:
        exprs = _region_exprs(level)
        level_cols = tuple(name for name, _ in exprs)
        sel_regions = ", ".join(f'{expr} AS "{name}"' for name, expr in exprs)
        where_parts = ["IFNULL(bill_time, '') <> ''"]
        args: list = []
        if start_s:
            where_parts.append("bill_time >= ?")
            args.append(start_s + " 00:00:00")
        if end_s:
            where_parts.append("bill_time <= ?")
            args.append(end_s + " 23:59:59")
        where_sql = " WHERE " + " AND ".join(where_parts)
        region_group = ", ".join(expr for _, expr in exprs)
        sql = (
            f"SELECT SUBSTR(bill_time, 1, 10) AS period, {sel_regions}, {_metric_sql()} "
            f"FROM {_TABLE}{where_sql} "
            f"GROUP BY SUBSTR(bill_time, 1, 10), {region_group} ORDER BY period"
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
            "note": "amount 为全部记录金额合计；income/expense 按 direction=收入/支出 汇总，其余方向归入 none_amount；district 取 personal_bills.location",
        }
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("账单表查询失败（请稍后重试）") from exc
    finally:
        conn.close()


def bill_city_drilldown(db_path: str, params: dict | None = None) -> dict:
    """账单逐级下钻：全部→年→月→日→小时（可选省 / 市 / 县）。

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

    conn = _open_db(db_path)
    try:
        exprs = _region_exprs(level)
        level_cols = tuple(name for name, _ in exprs)
        sel_regions = ", ".join(f'{expr} AS "{name}"' for name, expr in exprs)
        region_group = ", ".join(expr for _, expr in exprs)

        args: list = []
        if scope == "all":
            period_expr = "SUBSTR(bill_time, 1, 4)"
            where_sql = " WHERE IFNULL(bill_time, '') <> ''"
        elif scope == "year":
            period_expr = "SUBSTR(bill_time, 1, 7)"
            where_sql = " WHERE bill_time >= ? AND bill_time <= ?"
            args = [f"{val}-01-01 00:00:00", f"{val}-12-31 23:59:59"]
        elif scope == "month":
            period_expr = "SUBSTR(bill_time, 1, 10)"
            where_sql = " WHERE bill_time >= ? AND bill_time <= ?"
            year, month = int(val[:4]), int(val[5:7])
            last_day = calendar.monthrange(year, month)[1]
            args = [f"{val}-01 00:00:00", f"{val}-{last_day:02d} 23:59:59"]
        else:  # day
            period_expr = "SUBSTR(bill_time, 12, 2)"
            where_sql = " WHERE bill_time >= ? AND bill_time <= ?"
            args = [f"{val} 00:00:00", f"{val} 23:59:59"]

        sql = (
            f"SELECT {period_expr} AS period, {sel_regions}, {_metric_sql()} "
            f"FROM {_TABLE}{where_sql} "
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
            "note": "amount 为全部记录金额合计；income/expense 按 direction=收入/支出 汇总，其余方向归入 none_amount；district 取 personal_bills.location",
        }
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("账单表查询失败（请稍后重试）") from exc
    finally:
        conn.close()
