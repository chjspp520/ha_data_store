"""用「一生足迹」的点回填通讯 / 账单的坐标。

职责
----
1. **自动**：通讯导入完成、账单批量写入完成时，对**当天**新数据算坐标
   （前提：足迹表当天有数据；否则跳过、原值不动）。
2. **手动**：按时间范围批量回填，支持两种模式：
   - ``missing``：只填空值（NULL / ''），已有坐标不动；
   - ``all``：覆盖全部（通讯表里那批「市中心假坐标」必须用这个）。

前置条件
--------
``footprint_configs`` 里有 ``enabled=1`` 的配置，且 ``footprint_points`` 有数据；
缺一不可，否则拒绝回填并返回原因。

时间口径
--------
通讯 ``time``、账单 ``bill_time``、足迹 ``datetime`` 都是**本地时间字符串**
（``YYYY-MM-DD HH:MM:SS``），统一解析成 **naive datetime** 直接比较，
**不做任何时区换算**（不要再 +8）。

定位算法（阶梯 + 有条件插值）
-----------------------------
足迹点是连续采样的（在家不记录是唯一例外），所以任意时刻 T 的位置按下面
9 种情况处理——**先判断「人在动还是不动」，再决定用哪个点**：

| # | 情况                                   | 判定条件                                    | 用哪个                   |
|---|----------------------------------------|---------------------------------------------|--------------------------|
| ① | T 在两个点之间，**移动中**             | gap<=300s 且 dist>=50m 且 v>=1km/h          | **线性插值** P + ratio*(N-P) |
| ② | T 在两个点之间，**静止**               | dist<50m 或 v<1km/h                          | P（前一个点，阶梯）      |
| ③ | T 在两个点之间，**长断档**（>300s）    | 在家/断电，人没动                            | P（前一个点，阶梯）      |
| ④ | T 在**当天最后点之后**                 | 之后无点                                     | 当天最后点               |
| ⑤ | T 在**当天第一点之前**，前一天有点     | 跨天回家／还没出门                            | **前一天最后点**         |
| ⑥ | T 在**当天第一点之前**，前一天无点     | 首条足迹之前                                 | 跳过                     |
| ⑦ | T 早于**所有**足迹                     | 无历史                                       | 跳过                     |
| ⑧ | T 恰好等于某点                         | bisect 命中                                  | 该点                     |
| ⑨ | T 在**补全地铁段内**                   | 补点 30 秒间隔，属移动中                     | **线性插值**（同 ①）     |

关键点
------
- **移动中插值**：地铁 60 km/h、30 秒一个点，用前一个点会差 500 米（可能跨区），
  插值后误差 ≈ GPS 精度（几十米）。
- **静止/断档阶梯**：在家 11 小时（19:53 到家 → 次日 07:33 出门），中间若插值
  会算到「半路」，必须用前一个点（家）。
- **跨天**：次日凌晨的记录（还没出门）用**前一天最后一个点**，即「家」。
- **不使用时间窗口**：旧版 ±300/±900 秒窗口在静止时找不到点就跳过，命中率只有
  51%；改成本算法后实测 **96.5%**（通讯）/ **97.4%**（账单）。

写回
----
通讯：``location_coordinate = "lon,lat"``（6 位小数）、``location = city``（市一级）、
      ``coord_source = '一生足迹'``
账单：``lon`` / ``lat``（REAL）、``province``（省）、``city``（市）、
      ``location = district``（区县）、``coord_source = '一生足迹'``

无坐标账单（``bill_time`` 为 00:00:00 或只有日期）
----------------------------------------------
这类账单时刻是"当天开始"，按「当天第一点之前」的规则容易落到很远的前一天。
规则：**直接取时间上最近的一个足迹点**（可以跨天，不限同日），
但最近点与账单时间的距离**不得超过 24 小时**；超过则视为无法定位、跳过
（早期账单早于足迹起点时会这样，不编造位置）。
"""
from __future__ import annotations

import bisect
import json
import logging
import math
import sqlite3
import time
from collections import defaultdict
from datetime import datetime, timedelta

from ...const import TABLE_FOOTPRINT_CONFIGS, TABLE_FOOTPRINT_POINTS
from ...core.api_base import _safe_error
from ...core.utils.db_util import open_db as _open_db

_LOGGER = logging.getLogger(__name__)

TABLE_BILLS = "personal_bills"
COORD_SOURCE = "一生足迹"
DEFAULT_COMM_TABLE = "attr_comm_records"

_COORD_FMT = "{:.6f},{:.6f}"
_BATCH = 500

# 移动段判定（情况 ①）：间隔不超过 5 分钟、位移至少 50 米、速度至少 1 km/h
_MOVE_MAX_GAP = 300.0
_MOVE_MIN_DIST = 50.0
_MOVE_MIN_KMH = 1.0

# 无坐标账单的「最近点」上限：24 小时（可跨天，但不能更远）
_NEAREST_MAX_SEC = 24 * 3600.0

_last_run: dict[str, float] = {}


# --------------------------------------------------------------------------- #
#  工具                                                                        #
# --------------------------------------------------------------------------- #
def _parse_dt(text) -> datetime | None:
    """本地时间字符串 → naive datetime（不转时区）。"""
    s = str(text or "").strip()
    if len(s) < 10:
        return None
    for fmt, n in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(s[:n], fmt)
        except ValueError:
            continue
    return None


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, h)))


def table_ok(name: str) -> bool:
    """只允许字母 / 数字 / 下划线的表名（防注入）。"""
    return bool(name) and all(c.isalnum() or c == "_" for c in name)


def has_footprint_data(db_path: str) -> tuple[bool, str]:
    """能不能回填：(bool, 原因)。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        row = conn.execute(
            f"SELECT 1 FROM {TABLE_FOOTPRINT_CONFIGS} WHERE enabled = 1 LIMIT 1"
        ).fetchone()
        if not row:
            return False, "未创建或未启用「一生足迹」配置"
        row = conn.execute(f"SELECT 1 FROM {TABLE_FOOTPRINT_POINTS} LIMIT 1").fetchone()
        if not row:
            return False, "足迹表还没有任何点"
        return True, ""
    except sqlite3.Error as exc:
        return False, f"数据库不可读：{_safe_error(exc)}"
    finally:
        conn.close()


def _ensure_columns(conn: sqlite3.Connection, table: str, defs: dict) -> None:
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if not cols:
        return
    for name, typ in defs.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")


def ensure_bill_columns(conn: sqlite3.Connection) -> None:
    _ensure_columns(conn, TABLE_BILLS, {
        "lon": "REAL", "lat": "REAL", "location": "TEXT",
        "province": "TEXT", "city": "TEXT", "coord_source": "TEXT",
        "person_key": "TEXT",
    })


def ensure_comm_columns(conn: sqlite3.Connection, table: str) -> None:
    _ensure_columns(conn, table, {
        "province": "TEXT", "city": "TEXT", "district": "TEXT",
        "coord_source": "TEXT", "person_key": "TEXT",
    })


def _build_index(raw: dict[str, list]) -> tuple[dict, dict, dict]:
    """把 ``{day: [points]}`` 转成索引 + 二分时间 + 跨天阶梯。"""
    index: dict[str, list] = {}
    times: dict[str, list] = {}
    for day, pts in raw.items():
        pts.sort(key=lambda x: x[0])
        index[day] = pts
        times[day] = [p[0] for p in pts]
    days = sorted(index)
    prev_last: dict[str, tuple] = {}
    if days:
        last = None
        cur = datetime.strptime(days[0], "%Y-%m-%d")
        end_d = datetime.strptime(days[-1], "%Y-%m-%d")
        while cur <= end_d:
            key = cur.strftime("%Y-%m-%d")
            pts = index.get(key)
            if pts:
                prev_last[key] = last
                last = pts[-1]
            else:
                prev_last[key] = last
            cur += timedelta(days=1)
    return index, times, prev_last


def _point_person_col(conn: sqlite3.Connection) -> str:
    """足迹点的人列：新库用 person_key，老库回退 user。"""
    try:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({TABLE_FOOTPRINT_POINTS})")}
    except sqlite3.Error:
        cols = set()
    return "person_key" if "person_key" in cols else "user"


def _load_indexes(
    conn: sqlite3.Connection,
    min_day: str,
    max_day: str,
    only_days: set | None = None,
    persons: list[str] | None = None,
) -> dict:
    """按人 + 合并池两套索引。

    返回 ``{"by_person": {person: (index,times,prev_last)}, "pooled": (index,times,prev_last),
    "persons": set}``。``persons`` 空 = 全部人。
    """
    load_min = min_day
    if only_days:
        first = min(only_days)
        prev_day = (
            datetime.strptime(first, "%Y-%m-%d") - timedelta(days=1)
        ).strftime("%Y-%m-%d")
        load_min = min(load_min, prev_day)

    pcol = _point_person_col(conn)
    where = ["date >= ?", "date <= ?"]
    params: list = [load_min, max_day]
    wanted = [str(p).strip() for p in (persons or []) if str(p).strip()]
    if wanted:
        where.append(f"COALESCE({pcol}, '') IN (" + ",".join("?" for _ in wanted) + ")")
        params.extend(wanted)
    sql = (
        f"SELECT COALESCE({pcol}, '') AS person, date, datetime, lon, lat, "
        f"province, city, district FROM {TABLE_FOOTPRINT_POINTS} "
        f"WHERE {' AND '.join(where)}"
    )
    raw_by_person: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for row in conn.execute(sql, tuple(params)):
        day = str(row[1] or "")
        if not day:
            continue
        if only_days is not None and day not in only_days:
            prev_day = (
                datetime.strptime(min(only_days), "%Y-%m-%d") - timedelta(days=1)
            ).strftime("%Y-%m-%d")
            if day != prev_day:
                continue
        dt = _parse_dt(row[2])
        if dt is None:
            continue
        person = str(row[0] or "")
        raw_by_person[person][day].append(
            (dt, float(row[3]), float(row[4]), row[5] or "", row[6] or "", row[7] or "")
        )

    by_person: dict[str, tuple] = {}
    pooled_raw: dict[str, list] = defaultdict(list)
    for person, days in raw_by_person.items():
        if not days:
            continue
        by_person[person] = _build_index(days)
        for day, pts in days.items():
            pooled_raw[day].extend(pts)
    pooled = _build_index(pooled_raw) if pooled_raw else ({}, {}, {})
    flat_by_person = {p: _flatten(v[0]) for p, v in by_person.items()}
    flat_pooled = _flatten(pooled[0])
    return {
        "by_person": by_person,
        "pooled": pooled,
        "flat_by_person": flat_by_person,
        "flat_pooled": flat_pooled,
        "persons": set(by_person),
    }


def _load_index(
    conn: sqlite3.Connection, min_day: str, max_day: str, only_days: set | None = None
) -> tuple[dict, dict, dict]:
    """兼容旧调用：返回合并池索引（不区分人）。"""
    data = _load_indexes(conn, min_day, max_day, only_days)
    pooled = data.get("pooled") or ({}, {}, {})
    return pooled


def _locate(day: str, t: datetime, index: dict, times: dict, prev_last: dict):
    """按模块文档的 9 种情况定位 T 时刻的位置。

    返回 ``(lon, lat, province, city, district, kind)``；无历史可推时返回 ``None``。
    kind: ``interp`` / ``hold_static`` / ``hold_last`` / ``prev_day``
    """
    pts = index.get(day)
    if pts:
        arr = times[day]
        i = bisect.bisect_right(arr, t) - 1
        if i >= 0:
            p = pts[i]
            nxt = pts[i + 1] if i + 1 < len(pts) else None
            # ④ 当天最后点之后：人没动，用最后一点
            if nxt is None:
                return p[1], p[2], p[3], p[4], p[5], "hold_last"
            gap = (nxt[0] - p[0]).total_seconds()
            dist = _haversine_m(p[1], p[2], nxt[1], nxt[2])
            # ① / ⑨ 移动中（含地铁补点的 30 秒间隔）：线性插值
            if (gap > 0 and gap <= _MOVE_MAX_GAP
                    and dist >= _MOVE_MIN_DIST
                    and dist / gap * 3.6 >= _MOVE_MIN_KMH):
                ratio = (t - p[0]).total_seconds() / gap
                return (
                    p[1] + (nxt[1] - p[1]) * ratio,
                    p[2] + (nxt[2] - p[2]) * ratio,
                    p[3], p[4], p[5], "interp",
                )
            # ② 静止 / ③ 长断档：人没动，用前一个点
            return p[1], p[2], p[3], p[4], p[5], "hold_static"
        # ⑤ 当天第一点之前，前一天有点：用前一天最后点（跨天回家/还没出门）
        prev = prev_last.get(day)
        if prev:
            return prev[1], prev[2], prev[3], prev[4], prev[5], "prev_day"
        # ⑥ 前一天也没有（全库第一天）→ 用当天第一个点兜底，
        #    否则首日早于第一个 GPS 点的记录会全部落空（实测只剩 8 条）
        return pts[0][1], pts[0][2], pts[0][3], pts[0][4], pts[0][5], "first_day"
    # 当天没有任何点：用前一天最后点（没有就跳过）
    prev = prev_last.get(day)
    if prev:
        return prev[1], prev[2], prev[3], prev[4], prev[5], "prev_day"
    return None


def _flatten(index: dict) -> tuple[list, list]:
    """把按天索引摊平成「按时间排序的点列表 + 时间列表」，供最近点查找。"""
    pts = [p for day in sorted(index) for p in index[day]]
    pts.sort(key=lambda p: p[0])
    return pts, [p[0] for p in pts]


def _nearest(pts: list, times: list, t: datetime):
    """时间上最近的点（可跨天），超过 24 小时返回 ``None``。"""
    if not pts:
        return None
    i = bisect.bisect_left(times, t)
    best = None
    best_gap = None
    for j in (i - 1, i):
        if 0 <= j < len(pts):
            gap = abs((times[j] - t).total_seconds())
            if best_gap is None or gap < best_gap:
                best, best_gap = pts[j], gap
    if best is None or best_gap is None or best_gap > _NEAREST_MAX_SEC:
        return None
    return best[1], best[2], best[3], best[4], best[5], "nearest"


def _match_hit(
    person: str,
    day: str,
    dt: datetime,
    indexes: dict,
    match_mode: str,
    *,
    midnight_nearest: bool = False,
):
    """按模式取一个定位结果：返回 ``(hit, kind, source_person)``。"""
    mode = match_mode if match_mode in ("same_only", "same_first", "any") else "same_first"
    person = str(person or "").strip()
    by_person = indexes.get("by_person") or {}
    pooled = indexes.get("pooled") or ({}, {}, {})

    if mode in ("same_only", "same_first"):
        if not person:
            return None, "unassigned", ""
        same = by_person.get(person)
        if same:
            if midnight_nearest:
                pts, times = indexes["flat_by_person"].get(person, ([], []))
                hit = _nearest(pts, times, dt)
            else:
                hit = _locate(day, dt, *same)
            if hit:
                return hit, "same", person
        if mode == "same_only":
            return None, "no_same_person", ""

    if midnight_nearest:
        pts, times = indexes.get("flat_pooled", ([], []))
        hit = _nearest(pts, times, dt)
    else:
        hit = _locate(day, dt, *pooled)
    if not hit:
        return None, "no_point", ""
    return hit, ("fallback" if mode == "same_first" else "any"), ""


def _selected_persons(values) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    out: list[str] = []
    for value in values:
        name = str(value or "").strip()
        if name and name not in out:
            out.append(name)
    return out


def _person_where(
    column: str,
    target_persons: list[str],
    include_unassigned: bool,
    match_mode: str,
) -> tuple[list[str], list]:
    """目标表的人过滤条件。"""
    where: list[str] = []
    params: list = []
    if target_persons:
        where.append(f"COALESCE({column}, '') IN (" + ",".join("?" for _ in target_persons) + ")")
        params.extend(target_persons)
    if match_mode in ("same_only", "same_first"):
        if not target_persons:
            where.append(f"COALESCE({column}, '') <> ''")
    elif not include_unassigned and not target_persons:
        where.append(f"COALESCE({column}, '') <> ''")
    return where, params


def _debounce(key: str, seconds: float = 30.0) -> bool:
    """30 秒内同一类回填只跑一次（批量导入防抖）。"""
    now = time.time()
    if now - _last_run.get(key, 0.0) < seconds:
        return False
    _last_run[key] = now
    return True


# --------------------------------------------------------------------------- #
#  核心                                                                        #
# --------------------------------------------------------------------------- #
def _fill_common(
    db_path: str,
    table: str,
    kind: str,
    mode: str,
    days: list | None,
    start: str | None,
    end: str | None,
    *,
    source_persons: list[str] | None = None,
    target_persons: list[str] | None = None,
    match_mode: str = "same_first",
    include_unassigned: bool = False,
    job_id: int = 0,
    preview: bool = False,
) -> dict:
    t0 = time.time()
    base = {"kind": kind, "mode": mode, "match_mode": match_mode}
    source_persons = _selected_persons(source_persons)
    target_persons = _selected_persons(target_persons)

    ok, why = has_footprint_data(db_path)
    if not ok:
        return {**base, "success": False, "error": why}
    if not table_ok(table):
        return {**base, "success": False, "error": f"非法表名: {table}"}

    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if kind == "bill":
            ensure_bill_columns(conn)
        else:
            ensure_comm_columns(conn, table)
        person_col = "person_key"
        try:
            tcols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            if person_col not in tcols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN person_key TEXT NOT NULL DEFAULT ''")
        except sqlite3.Error:
            pass

        only_days: set | None = None
        if days:
            day_list = sorted({str(d).strip() for d in days if str(d).strip()})
            if not day_list:
                return {**base, "success": True, "days": 0, "scanned": 0, "matched": 0}
            min_day, max_day = day_list[0], day_list[-1]
            only_days = set(day_list)
        else:
            rng = conn.execute(
                f"SELECT MIN(date), MAX(date) FROM {TABLE_FOOTPRINT_POINTS}"
            ).fetchone()
            if not rng or not rng[0]:
                return {**base, "success": False, "error": "足迹表没有日期"}
            min_day = start or rng[0]
            max_day = end or rng[1]
        if max_day < min_day:
            return {**base, "success": False, "error": "结束日期早于开始日期"}

        indexes = _load_indexes(
            conn, min_day, max_day, only_days, source_persons or None
        )
        if not indexes.get("pooled", ({}, {}, {}))[0] and not indexes.get("by_person"):
            return {**base, "success": True, "days": 0, "scanned": 0, "matched": 0}

        tcol = "bill_time" if kind == "bill" else "time"
        if kind == "bill" and not (start or end):
            where: list = []
            params: list = []
        else:
            where = [f"{tcol} >= ?", f"{tcol} <= ?"]
            params = [min_day + " 00:00:00", max_day + " 23:59:59"]
        person_where, person_args = _person_where(
            person_col, target_persons, include_unassigned, match_mode
        )
        where.extend(person_where)
        params.extend(person_args)
        if mode == "missing":
            if kind == "bill":
                where.append("(lon IS NULL OR lat IS NULL)")
            else:
                where.append(
                    "(location_coordinate IS NULL OR location_coordinate = '')"
                )

        old_cols = (
            "id, person_key, " + tcol + ", lon, lat, location, province, city, coord_source"
            if kind == "bill"
            else "id, person_key, " + tcol + ", location_coordinate, location, province, city, district, coord_source"
        )
        rows = conn.execute(
            f"SELECT {old_cols} FROM {table}"
            + ((" WHERE " + " AND ".join(where)) if where else ""),
            params,
        ).fetchall()

        scanned = matched = 0
        hit_days: set[str] = set()
        kinds: dict[str, int] = defaultdict(int)
        updates: list = []
        changes: list = []
        for r in rows:
            scanned += 1
            ttext = r[tcol]
            dt = _parse_dt(ttext)
            if dt is None:
                kinds["bad_time"] += 1
                continue
            target_person = str(r["person_key"] or "")
            midnight = kind == "bill" and (dt.hour, dt.minute, dt.second) == (0, 0, 0)
            hit, hit_kind, source_person = _match_hit(
                target_person, dt.strftime("%Y-%m-%d"), dt, indexes, match_mode,
                midnight_nearest=midnight,
            )
            if hit is None and kind == "bill":
                # 账单原逻辑：当天无点/无前一天时，退回「最近点 ≤ 24h」
                if match_mode in ("same_only", "same_first") and target_person:
                    pts, times = indexes.get("flat_by_person", {}).get(target_person, ([], []))
                    hit = _nearest(pts, times, dt)
                    if hit:
                        hit_kind, source_person = "same", target_person
                if hit is None and match_mode in ("same_first", "any"):
                    pts, times = indexes.get("flat_pooled", ([], []))
                    hit = _nearest(pts, times, dt)
                    if hit:
                        hit_kind = "fallback" if match_mode == "same_first" else "any"
            if hit is None:
                kinds["skip_" + hit_kind] += 1
                continue
            lon, lat, province, city, district, use = hit
            kinds[use] += 1
            kinds["hit_" + hit_kind] += 1
            if hit_kind == "same":
                coord_source = "一生足迹:" + (source_person or target_person)
            elif hit_kind == "fallback":
                coord_source = "一生足迹:兜底"
            else:
                coord_source = "一生足迹:全部"
            if kind == "bill":
                new_vals = (lon, lat, province or "", city or "", district or "", coord_source)
                if not preview:
                    updates.append((*new_vals, r["id"]))
                    changes.append((
                        job_id, table, int(r["id"]), target_person, source_person or "",
                        use, json.dumps({
                            "lon": r["lon"], "lat": r["lat"], "location": r["location"],
                            "province": r["province"], "city": r["city"],
                            "coord_source": r["coord_source"],
                        }, ensure_ascii=False),
                        json.dumps({
                            "lon": lon, "lat": lat, "location": district or "",
                            "province": province or "", "city": city or "",
                            "coord_source": coord_source,
                        }, ensure_ascii=False),
                    ))
            else:
                # 通讯 SQL 用 COALESCE(NULLIF(新值,''), 旧值)：空值不会覆盖旧省市，
                # 变更记录必须写“实际生效值”，否则撤销比对会误判冲突。
                eff_prov = province or r["province"] or ""
                eff_city = city or r["city"] or ""
                eff_district = district or r["district"] or ""
                new_vals = (
                    _COORD_FMT.format(lon, lat), eff_city, eff_prov,
                    eff_city, eff_district, coord_source,
                )
                if not preview:
                    updates.append((*new_vals, r["id"]))
                    changes.append((
                        job_id, table, int(r["id"]), target_person, source_person or "",
                        use, json.dumps({
                            "location_coordinate": r["location_coordinate"],
                            "location": r["location"], "province": r["province"],
                            "city": r["city"], "district": r["district"],
                            "coord_source": r["coord_source"],
                        }, ensure_ascii=False),
                        json.dumps({
                            "location_coordinate": _COORD_FMT.format(lon, lat),
                            "location": eff_city, "province": eff_prov,
                            "city": eff_city, "district": eff_district,
                            "coord_source": coord_source,
                        }, ensure_ascii=False),
                    ))
            matched += 1
            hit_days.add(dt.strftime("%Y-%m-%d"))
            if len(updates) >= _BATCH and not preview:
                _flush(conn, table, kind, updates)
                updates = []
                if job_id:
                    _flush_changes(conn, changes)
                changes = []
        if updates and not preview:
            _flush(conn, table, kind, updates)
        if changes and not preview and job_id:
            _flush_changes(conn, changes)
        if not preview:
            conn.commit()

        return {
            **base,
            "success": True,
            "days": len(indexes.get("pooled", ({},))[0]),
            "scanned": scanned,
            "matched": matched,
            "skipped": scanned - matched,
            "kinds": dict(kinds),
            "dates": sorted(hit_days),
            "preview": bool(preview),
            "elapsed_ms": int((time.time() - t0) * 1000),
        }
    except sqlite3.Error as exc:
        return {**base, "success": False, "error": _safe_error(exc)}
    finally:
        conn.close()


def _flush_changes(conn: sqlite3.Connection, changes: list) -> None:
    if not changes:
        return
    conn.executemany(
        "INSERT INTO footprint_backfill_changes "
        "(job_id, table_name, row_id, target_person, source_person, hit_kind, "
        "old_json, new_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        changes,
    )


def _flush(conn: sqlite3.Connection, table: str, kind: str, updates: list) -> None:
    if kind == "bill":
        conn.executemany(
            f"UPDATE {table} SET lon = ?, lat = ?, province = ?, city = ?, "
            "location = ?, coord_source = ? WHERE id = ?",
            updates,
        )
    else:
        conn.executemany(
            f"UPDATE {table} SET location_coordinate = ?, location = ?, "
            "province = COALESCE(NULLIF(?, ''), province), "
            "city = COALESCE(NULLIF(?, ''), city), "
            "district = COALESCE(NULLIF(?, ''), district), "
            "coord_source = ? WHERE id = ?",
            updates,
        )
    conn.commit()


def fill_comm_coords(
    db_path: str,
    comm_table: str = DEFAULT_COMM_TABLE,
    mode: str = "all",
    days: list | None = None,
    start: str | None = None,
    end: str | None = None,
    window: float | None = None,   # 保留参数兼容前端，定位算法已不需要时间窗口
    debounce: bool = False,
    *,
    source_persons: list[str] | None = None,
    target_persons: list[str] | None = None,
    match_mode: str = "same_first",
    include_unassigned: bool = False,
    job_id: int = 0,
    preview: bool = False,
) -> dict:
    """回填通讯表坐标。"""
    if debounce and not _debounce("comm"):
        return {"success": True, "skipped": True, "reason": "30 秒内已跑过", "kind": "comm"}
    return _fill_common(
        db_path, comm_table, "comm", mode, days, start, end,
        source_persons=source_persons, target_persons=target_persons,
        match_mode=match_mode, include_unassigned=include_unassigned,
        job_id=job_id, preview=preview,
    )


def fill_bill_admin(
    db_path: str,
    days: list | None = None,
    start: str | None = None,
    end: str | None = None,
    target_persons: list[str] | None = None,
) -> dict:
    """把账单的 ``province`` / ``city`` 补齐。

    区县/城市 → 省市的对照**来自足迹点自身**（``province`` / ``city`` / ``district``，
    取同一区县出现次数最多的组合）——账单的 ``location`` 本来就是足迹回填的区县，
    当前 31 万点里省市覆盖率 99.95%，不需要再引入行政区划文件。

    只补空值；已有省市的不动。坐标回填时新写入的行已带省市，这里主要处理
    「旧版本只回填了坐标、没有省市」的存量账单。
    """
    t0 = time.time()
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        ensure_bill_columns(conn)
        where = ["(COALESCE(province, '') = '' OR COALESCE(city, '') = '')"]
        params: list = []
        wanted = _selected_persons(target_persons)
        if wanted:
            where.append("COALESCE(person_key, '') IN (" + ",".join("?" for _ in wanted) + ")")
            params.extend(wanted)
        if days:
            day_list = sorted({str(d).strip() for d in days if str(d).strip()})
            if not day_list:
                return {"success": True, "scanned": 0, "filled": 0}
            where.append("bill_time >= ? AND bill_time <= ?")
            params += [day_list[0] + " 00:00:00", day_list[-1] + " 23:59:59"]
        else:
            if start:
                where.append("bill_time >= ?")
                params.append(start)
            if end:
                where.append("bill_time <= ?")
                params.append(end + (" 23:59:59" if len(end) <= 10 else ""))
        rows = conn.execute(
            f"SELECT id, location, province, city, bill_time FROM {TABLE_BILLS} WHERE "
            + " AND ".join(where),
            params,
        ).fetchall()
        if not rows:
            return {"success": True, "scanned": 0, "filled": 0, "dates": [],
                    "elapsed_ms": int((time.time() - t0) * 1000)}

        # 区县 → (省, 市)：取足迹点里出现最多的组合（同名区县按足迹实际分布消歧）
        by_district: dict[str, tuple] = {}
        by_city: dict[str, tuple] = {}
        for prov, city, district, cnt in conn.execute(
            "SELECT province, city, district, COUNT(*) AS n FROM footprint_points "
            "WHERE COALESCE(district, '') <> '' "
            "GROUP BY province, city, district ORDER BY n DESC"
        ):
            nm = str(district or "")
            if nm and nm not in by_district:
                by_district[nm] = (prov or "", city or "")
        for prov, city, cnt in conn.execute(
            "SELECT province, city, COUNT(*) AS n FROM footprint_points "
            "WHERE COALESCE(city, '') <> '' GROUP BY province, city ORDER BY n DESC"
        ):
            nm = str(city or "")
            if nm and nm not in by_city:
                by_city[nm] = (prov or "", city or "")

        updates: list = []
        filled_days: set[str] = set()
        for rid, loc, prov, city, btime in rows:
            nm = str(loc or "").strip()
            p2, c2 = by_district.get(nm) or by_city.get(nm) or ("", "")
            np = prov or p2
            nc = city or c2
            if (np or "") == (prov or "") and (nc or "") == (city or ""):
                continue
            if not np and not nc:
                continue
            updates.append((np, nc, rid))
            day = str(btime or "")[:10]
            if day:
                filled_days.add(day)
        for i in range(0, len(updates), _BATCH):
            conn.executemany(
                f"UPDATE {TABLE_BILLS} SET province = ?, city = ? WHERE id = ?",
                updates[i:i + _BATCH],
            )
        conn.commit()
        return {
            "success": True,
            "scanned": len(rows),
            "filled": len(updates),
            "dates": sorted(filled_days),
            "elapsed_ms": int((time.time() - t0) * 1000),
        }
    except sqlite3.Error as exc:
        return {"success": False, "error": _safe_error(exc)}
    finally:
        conn.close()


def fill_bill_coords(
    db_path: str,
    mode: str = "missing",
    days: list | None = None,
    start: str | None = None,
    end: str | None = None,
    window: float | None = None,
    debounce: bool = False,
    *,
    source_persons: list[str] | None = None,
    target_persons: list[str] | None = None,
    match_mode: str = "same_first",
    include_unassigned: bool = False,
    job_id: int = 0,
    preview: bool = False,
) -> dict:
    """回填账单表坐标 + 省 / 市。"""
    if debounce and not _debounce("bill"):
        return {"success": True, "skipped": True, "reason": "30 秒内已跑过", "kind": "bill"}
    out = _fill_common(
        db_path, TABLE_BILLS, "bill", mode, days, start, end,
        source_persons=source_persons, target_persons=target_persons,
        match_mode=match_mode, include_unassigned=include_unassigned,
        job_id=job_id, preview=preview,
    )
    if out.get("success"):
        out["admin"] = fill_bill_admin(
            db_path, days=days, start=start, end=end, target_persons=target_persons,
        )
    return out


def fill_comm_admin(
    db_path: str,
    comm_table: str = DEFAULT_COMM_TABLE,
    mode: str = "missing",
    days: list | None = None,
    start: str | None = None,
    end: str | None = None,
    debounce: bool = False,
    target_persons: list[str] | None = None,
) -> dict:
    """只补通讯表的 province / city / district，不动坐标与 location。

    用于升级后存量通讯记录：已有坐标、但新三列为空的行。
    """
    if debounce and not _debounce("comm_admin"):
        return {"success": True, "skipped": True, "reason": "30 秒内已跑过"}
    t0 = time.time()
    ok, why = has_footprint_data(db_path)
    if not ok:
        return {"success": False, "error": why}
    if not table_ok(comm_table):
        return {"success": False, "error": f"非法表名: {comm_table}"}

    conn = sqlite3.connect(db_path, timeout=30)
    try:
        ensure_comm_columns(conn, comm_table)
        day_list = sorted({str(d).strip() for d in (days or []) if str(d).strip()})
        if day_list:
            min_day, max_day = day_list[0], day_list[-1]
            only_days = set(day_list)
        else:
            rng = conn.execute(
                f"SELECT MIN(date), MAX(date) FROM {TABLE_FOOTPRINT_POINTS}"
            ).fetchone()
            if not rng or not rng[0]:
                return {"success": False, "error": "足迹表没有日期"}
            min_day = start or rng[0]
            max_day = end or rng[1]
            only_days = None
        index, times, prev_last = _load_index(conn, min_day, max_day, only_days)
        if not index:
            return {"success": True, "scanned": 0, "filled": 0}

        where = [
            "(COALESCE(province, '') = '' OR COALESCE(city, '') = '' "
            "OR COALESCE(district, '') = '')"
        ]
        args: list = []
        wanted = _selected_persons(target_persons)
        if wanted:
            where.append("COALESCE(person_key, '') IN (" + ",".join("?" for _ in wanted) + ")")
            args.extend(wanted)
        if day_list:
            where.append("time >= ? AND time <= ?")
            args.extend([min_day + " 00:00:00", max_day + " 23:59:59"])
        else:
            where.append("time >= ? AND time <= ?")
            args.extend([min_day + " 00:00:00", max_day + " 23:59:59"])
        rows = conn.execute(
            f"SELECT id, time, location, province, city, district FROM {comm_table} "
            f"WHERE {' AND '.join(where)}", tuple(args),
        ).fetchall()

        # 老数据的 location 本来就是市：先补 city，不覆盖已有值
        conn.execute(
            f"UPDATE {comm_table} SET city = location "
            "WHERE COALESCE(city, '') = '' AND COALESCE(location, '') <> '' "
            "AND time >= ? AND time <= ?",
            (min_day + " 00:00:00", max_day + " 23:59:59"),
        )

        updates: list = []
        kinds: dict[str, int] = defaultdict(int)
        filled = 0
        filled_days: set[str] = set()
        for rid, ttext, _loc, prov, city, district in rows:
            dt = _parse_dt(ttext)
            if dt is None:
                continue
            hit = _locate(dt.strftime("%Y-%m-%d"), dt, index, times, prev_last)
            if hit is None:
                continue
            _lon, _lat, nprov, ncity, ndistrict, kind = hit
            if not (nprov or ncity or ndistrict):
                continue
            if not ((nprov and not prov) or (ncity and not city) or (ndistrict and not district)):
                continue
            kinds[kind] += 1
            updates.append((
                nprov or "", nprov or "",
                ncity or "", ncity or "",
                ndistrict or "", ndistrict or "",
                rid,
            ))
            filled += 1
            day = str(ttext or "")[:10]
            if day:
                filled_days.add(day)
            if len(updates) >= _BATCH:
                _flush_comm_admin(conn, comm_table, updates)
                updates = []
        if updates:
            _flush_comm_admin(conn, comm_table, updates)
        conn.commit()
        return {
            "success": True, "scanned": len(rows), "filled": filled,
            "dates": sorted(filled_days),
            "kinds": dict(kinds), "elapsed_ms": int((time.time() - t0) * 1000),
        }
    except sqlite3.Error as exc:
        return {"success": False, "error": _safe_error(exc)}
    finally:
        conn.close()


def _flush_comm_admin(conn: sqlite3.Connection, table: str, updates: list) -> None:
    conn.executemany(
        f"UPDATE {table} SET "
        "province = CASE WHEN COALESCE(province, '') = '' AND ? <> '' THEN ? ELSE province END, "
        "city = CASE WHEN COALESCE(city, '') = '' AND ? <> '' THEN ? ELSE city END, "
        "district = CASE WHEN COALESCE(district, '') = '' AND ? <> '' THEN ? ELSE district END "
        "WHERE id = ?",
        updates,
    )
    conn.commit()


def backfill(
    db_path: str,
    comm_table: str = DEFAULT_COMM_TABLE,
    target: str = "both",
    mode: str = "missing",
    start: str | None = None,
    end: str | None = None,
    window: float | None = None,
    *,
    comm_tables: list[str] | None = None,
    source_persons: list[str] | None = None,
    target_persons: list[str] | None = None,
    match_mode: str = "same_first",
    include_unassigned: bool = False,
    job_id: int = 0,
    preview: bool = False,
    target_types: list[str] | None = None,
) -> dict:
    """手动回填入口（target=comm / bill / both / health / all）。"""
    ok, why = has_footprint_data(db_path)
    if not ok:
        return {"success": False, "error": why}
    target = (target or "both").lower()
    if target not in ("comm", "bill", "both", "health", "all"):
        target = "both"
    match_mode = match_mode if match_mode in ("same_only", "same_first", "any") else "same_first"
    source_persons = _selected_persons(source_persons)
    target_persons = _selected_persons(target_persons)
    types = [str(t).strip().lower() for t in (target_types or []) if str(t).strip()]
    types = [t for t in types if t in ("comm", "bill", "health")]
    if not types:
        types = (
            ["comm", "bill", "health"] if target == "all"
            else (["comm", "bill"] if target == "both" else [target])
        )
    out: dict = {
        "success": True, "target": target, "target_types": types,
        "mode": mode, "match_mode": match_mode, "preview": bool(preview),
    }
    if "comm" in types:
        tables = [str(t).strip() for t in (comm_tables or [comm_table]) if str(t).strip()]
        entries: list[dict] = []
        for tbl in tables:
            if not table_ok(tbl):
                entries.append({"table": tbl, "success": False, "error": "非法表名"})
                continue
            res = fill_comm_coords(
                db_path, comm_table=tbl, mode=mode, start=start, end=end,
                source_persons=source_persons, target_persons=target_persons,
                match_mode=match_mode, include_unassigned=include_unassigned,
                job_id=job_id, preview=preview,
            )
            try:
                admin_res = fill_comm_admin(
                    db_path, comm_table=tbl, mode="missing",
                    start=start, end=end, target_persons=target_persons,
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("[footprint] 通讯省市县补齐失败 %s: %s", tbl, exc)
                admin_res = {"success": False, "error": _safe_error(exc)}
            res["admin"] = admin_res
            if not preview:
                changed_days = sorted(set(res.get("dates") or [])
                                      | set((admin_res or {}).get("dates") or []))
                if changed_days:
                    try:
                        from ..daily_agg.daily_agg import refresh_comm_days
                        res["daily_refresh"] = refresh_comm_days(
                            db_path, changed_days, comm_table=tbl)
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.debug("[footprint] 通讯日表刷新失败 %s: %s", tbl, exc)
            res["table"] = tbl
            entries.append(res)
        out["comm"] = {
            "success": all(e.get("success", True) for e in entries),
            "tables": entries,
            "matched": sum(int(e.get("matched") or 0) for e in entries),
            "scanned": sum(int(e.get("scanned") or 0) for e in entries),
            "admin": {"filled": sum(int((e.get("admin") or {}).get("filled") or 0) for e in entries)},
        }
    if "bill" in types:
        out["bill"] = fill_bill_coords(
            db_path, mode=mode, start=start, end=end,
            source_persons=source_persons, target_persons=target_persons,
            match_mode=match_mode, include_unassigned=include_unassigned,
            job_id=job_id, preview=preview,
        )
        if not preview and out["bill"].get("success"):
            changed_days = sorted(set(out["bill"].get("dates") or [])
                                  | set((out["bill"].get("admin") or {}).get("dates") or []))
            if changed_days:
                try:
                    from ..daily_agg.daily_agg import refresh_bill_days
                    out["bill"]["daily_refresh"] = refresh_bill_days(db_path, changed_days)
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.debug("[footprint] 账单日表刷新失败: %s", exc)
    if "health" in types:
        try:
            from ..health import geo as _health_geo
            out["health"] = _health_geo.fill_health_coords(
                db_path, mode=mode, start=start, end=end,
                source_persons=source_persons, target_persons=target_persons,
                match_mode=match_mode, include_unassigned=include_unassigned,
                job_id=job_id, preview=preview,
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[footprint] 健康坐标回填失败")
            out["health"] = {"success": False, "error": _safe_error(exc)}
    ok_flags = [v.get("success", True) for v in out.values() if isinstance(v, dict)]
    if ok_flags and not any(ok_flags):
        out["success"] = False
        out["error"] = next(
            (v.get("error") for v in out.values() if isinstance(v, dict) and v.get("error")),
            "回填失败",
        )
    return out


def auto_fill_day(
    db_path: str, day: str, comm_table: str = DEFAULT_COMM_TABLE, target: str = "both"
) -> dict:
    """自动触发（只算当天，带 30 秒防抖）；没有足迹数据直接跳过。"""
    if not day:
        return {"success": False, "error": "缺少日期"}
    ok, why = has_footprint_data(db_path)
    if not ok:
        _LOGGER.debug("[footprint] 跳过坐标回填：%s", why)
        return {"success": True, "skipped": True, "reason": why}
    out: dict = {"success": True, "day": day}
    if target in ("comm", "both", "all"):
        out["comm"] = fill_comm_coords(
            db_path, comm_table=comm_table, mode="all",
            days=[day], debounce=True,
        )
        try:
            out["comm"]["admin"] = fill_comm_admin(
                db_path, comm_table=comm_table, mode="missing",
                days=[day], debounce=True,
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[footprint] 自动补通讯省市县失败: %s", exc)
    if target in ("bill", "both", "all"):
        out["bill"] = fill_bill_coords(
            db_path, mode="missing", days=[day], debounce=True,
        )
    if target in ("health", "all"):
        try:
            from ..health import geo as _health_geo
            out["health"] = _health_geo.auto_fill_days(db_path, [day])
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[footprint] 自动补健康坐标失败: %s", exc)
    return out


def auto_backfill_days(db_path: str, days: list[str]) -> dict:
    """足迹有新数据后延迟自动回填（健康 / 通讯 / 账单，只补空缺）。

    与采集时即时回填（comm_post / personal_bill._insert_rows_sync / health ingest）
    互补：那些入口在「业务数据先到、足迹后到」时拿不到坐标；本函数在足迹新增点
    （文件导入 / POST / 实体监听 / 地铁补点）延迟 N 分钟后对受影响日期补跑。

    - 通讯：所有 attr_* 通讯表；mode="all" 覆盖本地城市坐标表的「市中心假坐标」，
      再补省市县（已有不动）。
    - 账单：mode="missing"（坐标 + 省 / 市 / 区县；fill_bill_coords 已含 admin）。
    - 健康：仅回填 ph_users 中 enabled=1 且 auto_geo=1 的人（与上报自动回填同口径）。
    - 通讯 / 账单回填后按各自「自动刷新日表」开关刷新受影响日期。
    """
    day_list = sorted({str(d).strip()[:10] for d in (days or []) if str(d).strip()})
    day_list = [d for d in day_list if len(d) == 10]
    if not day_list:
        return {"success": True, "skipped": True, "reason": "无日期", "days": []}
    ok, why = has_footprint_data(db_path)
    if not ok:
        _LOGGER.debug("[footprint] 跳过延迟自动回填：%s", why)
        return {"success": True, "skipped": True, "reason": why, "days": day_list}
    out: dict = {"success": True, "days": day_list}

    # 1) 通讯（可能存在多张 attr_* 通讯表）
    comm_tables: list[str] = []
    try:
        from .footprint import _comm_backfill_tables
        comm_tables = _comm_backfill_tables(db_path)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[footprint] 读取通讯表清单失败: %s", exc)
    if not comm_tables:
        comm_tables = [DEFAULT_COMM_TABLE]
    comm_entries: list[dict] = []
    for tbl in comm_tables:
        if not table_ok(tbl):
            continue
        entry: dict = {"table": tbl}
        try:
            res = fill_comm_coords(
                db_path, comm_table=tbl, mode="all", days=day_list,
                match_mode="same_first",
            )
            entry["coords"] = res
            try:
                entry["admin"] = fill_comm_admin(
                    db_path, comm_table=tbl, mode="missing", days=day_list,
                )
            except Exception as exc:  # noqa: BLE001
                entry["admin"] = {"success": False, "error": _safe_error(exc)}
            if res.get("success") and not res.get("skipped"):
                changed = sorted(set(res.get("dates") or [])
                                 | set((entry.get("admin") or {}).get("dates") or []))
                if changed:
                    try:
                        from ..daily_agg.daily_agg import refresh_comm_days, get_comm_auto_refresh
                        if get_comm_auto_refresh(db_path):
                            entry["daily_refresh"] = refresh_comm_days(
                                db_path, changed, comm_table=tbl)
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.debug("[footprint] 通讯日表刷新失败 %s: %s", tbl, exc)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[footprint] 通讯自动回填失败 %s: %s", tbl, exc)
            entry["coords"] = {"success": False, "error": _safe_error(exc)}
        comm_entries.append(entry)
    out["comm"] = comm_entries

    # 2) 账单
    try:
        bill_res = fill_bill_coords(
            db_path, mode="missing", days=day_list, match_mode="same_first",
        )
        out["bill"] = bill_res
        if bill_res.get("success") and not bill_res.get("skipped"):
            changed = sorted(set(bill_res.get("dates") or [])
                             | set((bill_res.get("admin") or {}).get("dates") or []))
            if changed:
                try:
                    from ..daily_agg.daily_agg import refresh_bill_days, get_bill_auto_refresh
                    if get_bill_auto_refresh(db_path):
                        bill_res["daily_refresh"] = refresh_bill_days(db_path, changed)
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.debug("[footprint] 账单日表刷新失败: %s", exc)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[footprint] 账单自动回填失败: %s", exc)
        out["bill"] = {"success": False, "error": _safe_error(exc)}

    # 3) 健康（仅 auto_geo 用户）
    auto_users: list[str] = []
    try:
        conn = _open_db(db_path, timeout=30)
        try:
            auto_users = [
                str(r[0] or "").strip()
                for r in conn.execute(
                    "SELECT person_key FROM ph_users "
                    "WHERE COALESCE(enabled, 1) = 1 AND COALESCE(auto_geo, 1) = 1"
                )
            ]
            auto_users = [p for p in auto_users if p]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        _LOGGER.debug("[footprint] 读取健康用户失败: %s", exc)
    if auto_users:
        try:
            from ..health import geo as _health_geo
            out["health"] = _health_geo.fill_health_coords(
                db_path, mode="missing", days=day_list,
                target_persons=auto_users, match_mode="same_first",
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[footprint] 健康自动回填失败: %s", exc)
            out["health"] = {"success": False, "error": _safe_error(exc)}
    else:
        out["health"] = {"success": True, "skipped": True, "reason": "无启用自动回填的健康用户"}

    out["comm_matched"] = sum(
        int(((e.get("coords") or {}).get("matched") or 0)) for e in comm_entries
    )
    out["bill_matched"] = int((out.get("bill") or {}).get("matched") or 0)
    out["health_matched"] = int((out.get("health") or {}).get("matched") or 0)
    return out
