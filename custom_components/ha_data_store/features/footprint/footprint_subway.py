"""地铁断档补全：用地铁真实轨道几何补全 GPS 隧道断档。

数据
----
`data/西安地铁.geojson`（14 条线真实轨道 LineString + 247 站 Point，WGS-84）。
文件不存在 → 不做任何补全（与 china_city.json 一致的降级策略）。

算法
----
1) 断档检测：相邻点 dt >= 180s 且 dist >= 1000m 且 均速 >= 8 km/h
2) 合并零星点：两个断档之间 <= 3 个点、<= 300s、<= 800m → 视为一个大断档
   （隧道口短暂恢复的零星点忽略，用户要求）
3) 地铁匹配：断档前后点各找 <= 600m 站点；进站 != 出站；两站线路有交集
4) 补点：沿线路取「站 A → 站 B」子段（8 号线环线走较短弧），每 30s 一个点，
   transport='subway'、source='interpolated'（假点可一键删除/重算）

幂等
----
fill 前先删该天 user 的 source='interpolated' 点，再重补；重复执行结果一致。
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from shapely.geometry import LineString, Point
from shapely.strtree import STRtree

from ...const import (
    DEFAULT_TIMEZONE,
    TABLE_FOOTPRINT_CONFIGS,
    TABLE_FOOTPRINT_DAILY,
    TABLE_FOOTPRINT_POINTS,
)
from ...core.api_base import _safe_error
from ...core.security import paths as _sec_paths
from ...core.utils.logger import get_logger as _log_local

_LOGGER = logging.getLogger(__name__)


def _local_log(level: str, msg: str, *args) -> None:
    """写集成本地日志（日志查看页可见）；无 logger 时静默。"""
    try:
        lg = _log_local()
        if lg is not None:
            getattr(lg, level)(msg, *args)
    except Exception:  # noqa: BLE001
        pass


def _fmt_hm(ts: int, tz: int = DEFAULT_TIMEZONE) -> str:
    """Unix 秒 → 本地 HH:MM（容器时区可能是 UTC，必须显式加 tz）。"""
    return (datetime.utcfromtimestamp(ts) + timedelta(hours=tz)).strftime("%H:%M")


def _fmt_local(ts: int, tz: int = DEFAULT_TIMEZONE) -> str:
    """Unix 秒 → 本地 YYYY-MM-DD HH:MM:SS（与库里 datetime 字段同口径）。"""
    return (datetime.utcfromtimestamp(ts) + timedelta(hours=tz)).strftime("%Y-%m-%d %H:%M:%S")

# 断档阈值
GAP_MIN_SECONDS = 180          # 断档最短 3 分钟
GAP_MIN_METERS = 1000          # 断档最短 1 km
GAP_MIN_KMH = 8.0              # 平均速度下限（排除静止/睡觉）
# 合并零星点
MERGE_MAX_POINTS = 3           # 中间最多 3 个点
MERGE_MAX_SECONDS = 300        # 中间间隔最多 5 分钟
MERGE_MAX_METERS = 800
# 匹配阈值
STATION_MAX_METERS = 600       # 前后点离站点 <= 600m
LINE_MAX_METERS = 1200         # 离线路 <= 1200m
# 补点间隔
FILL_STEP_SECONDS = 30

# 拆分后本文件在 features/footprint/ 下，打包资源仍在集成根目录 data/：向上 3 层
_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data",
)
_GEO_FILE = os.path.join(_DATA_DIR, "西安地铁.geojson")

_cache: dict = {
    "path": "", "mtime": 0.0, "lines": None, "line_tree": None,
    "stations": None, "station_tree": None,
}


def _user_subway_file(db_path: str, user: str) -> str:
    """取该 user 配置里指定的地铁数据文件（空 = 用内置数据）。"""
    if not user:
        return ""
    conn = _db(db_path)
    try:
        row = conn.execute(
            f"SELECT subway_file FROM {TABLE_FOOTPRINT_CONFIGS} "
            f"WHERE user = ? AND enabled = 1 AND subway_file != '' LIMIT 1",
            (user,),
        ).fetchone()
        return str(row["subway_file"] or "") if row else ""
    except sqlite3.Error:
        return ""
    finally:
        conn.close()


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, h)))


def _meters_per_deg(lat: float) -> float:
    return 111320.0 * math.cos(math.radians(lat))


def _metro_files(path: str | None) -> list[str]:
    """把配置里的「多个文件」拆成路径列表（逗号 / 分号 / 换行都行）。"""
    raw = str(path or "").strip() or _GEO_FILE
    items = [p.strip() for p in re.split(r"[,;\n]+", raw) if p.strip()]
    return items or [_GEO_FILE]


def check_files(paths: list[str], config_dir: str = "") -> list[dict]:
    """逐个检查地铁数据文件是否可用（供前端「检查文件」按钮）。"""
    out: list[dict] = []
    for raw in paths or []:
        path = str(raw or "").strip()
        if not path:
            continue
        item = {"path": path, "exists": False, "ok": False,
                "lines": 0, "stations": 0, "error": ""}
        if config_dir:
            try:
                path, _rel = _sec_paths.resolve_config_file(
                    config_dir, path, allow_absolute=True)
            except _sec_paths.PathDenied as exc:
                item["error"] = exc.public_message
                out.append(item)
                continue
        if not os.path.isfile(path):
            item["error"] = "文件不存在"
            out.append(item)
            continue
        item["exists"] = True
        try:
            fc = json.load(open(path, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            item["error"] = "解析失败：文件不是合法 JSON"
            out.append(item)
            continue
        feats = fc.get("features") or []
        lines = [f for f in feats if (f.get("properties") or {}).get("kind") == "line"]
        stas = [f for f in feats if (f.get("properties") or {}).get("kind") == "station"]
        item["lines"] = len(lines)
        item["stations"] = len(stas)
        if not lines:
            item["error"] = "没有 kind=line 的线路（格式不对，请用「导入并转换」）"
        elif not stas:
            item["error"] = "没有 kind=station 的站点（补全无法匹配断档）"
        else:
            item["ok"] = True
        out.append(item)
    return out


def _load_metro(path: str | None = None) -> dict | None:
    """加载地铁 GeoJSON（支持多个文件，按 path+mtime 缓存）；无可用数据返回 None。"""
    files = _metro_files(path)
    keys: list[str] = []
    for f in files:
        if os.path.isfile(f):
            try:
                keys.append(f + "@" + str(os.path.getmtime(f)))
            except OSError:
                keys.append(f + "@err")
        else:
            keys.append(f + "@missing")
    cache_key = "|".join(keys)
    if _cache["lines"] is not None and _cache.get("path") == cache_key:
        return _cache

    lines: list[dict] = []
    stations: list[dict] = []
    seen_station: set[tuple] = set()
    loaded = 0
    for f in files:
        if not os.path.isfile(f):
            _LOGGER.debug("[footprint] 地铁数据文件不存在: %s", f)
            continue
        try:
            fc = json.load(open(f, encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[footprint] 地铁数据加载失败 %s: %s", f, exc)
            continue
        loaded += 1
        for feat in fc.get("features") or []:
            pr = feat.get("properties") or {}
            geo = feat.get("geometry") or {}
            if geo.get("type") != "LineString":
                if pr.get("kind") == "station":
                    name = pr.get("name") or ""
                    c = geo.get("coordinates") or []
                    if len(c) < 2:
                        continue
                    skey = (name, round(float(c[0]), 5), round(float(c[1]), 5))
                    if skey in seen_station:
                        continue
                    seen_station.add(skey)
                    stations.append({
                        "name": name,
                        "lines": pr.get("lines") or [],
                        "point": Point(float(c[0]), float(c[1])),
                    })
                continue
            if pr.get("kind") != "line":
                continue
            coords = geo.get("coordinates") or []
            if len(coords) < 2:
                continue
            ls = LineString(coords)
            lines.append({
                "name": pr.get("name") or "",
                "line": pr.get("line") or pr.get("name") or "",
                "ring": bool(pr.get("ring")),
                "length_m": float(ls.length) * _meters_per_deg(34.3) if ls.length else 0.0,
                "geometry": ls,
                "coords": coords,
            })

    if not lines or not stations:
        _LOGGER.warning("[footprint] 地铁数据为空（files=%d lines=%d stations=%d）",
                        loaded, len(lines), len(stations))
        return None

    _cache.update({
        "path": cache_key,
        "mtime": 0.0,
        "lines": lines,
        "line_tree": STRtree([ln["geometry"] for ln in lines]),
        "stations": stations,
        "station_tree": STRtree([st["point"] for st in stations]),
    })
    _LOGGER.info("[footprint] 地铁数据已加载：%d 文件 / %d 线 / %d 站",
                 loaded, len(lines), len(stations))
    return _cache


def _nearest_station(metro: dict, pt: Point, max_m: float = STATION_MAX_METERS) -> dict | None:
    idx = metro["station_tree"].nearest(pt)
    st = metro["stations"][idx]
    dist = pt.distance(st["point"]) * _meters_per_deg(pt.y)
    return st if dist <= max_m else None


def _nearest_line(metro: dict, pt: Point, max_m: float = LINE_MAX_METERS) -> dict | None:
    idx = metro["line_tree"].nearest(pt)
    ln = metro["lines"][idx]
    dist = pt.distance(ln["geometry"]) * _meters_per_deg(pt.y)
    return ln if dist <= max_m else None


# --------------------------------------------------------------------------- #
#  数据库                                                                      #
# --------------------------------------------------------------------------- #
def _db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=30000")
    except sqlite3.Error:
        pass
    return conn


def ensure_ignore_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS footprint_fill_ignore ("
        " user TEXT NOT NULL, date TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',"
        " created_at TEXT NOT NULL DEFAULT '', PRIMARY KEY (user, date))"
    )


def ensure_daily_columns(conn: sqlite3.Connection) -> None:
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_FOOTPRINT_DAILY})")}
    if "distance_subway_m" not in cols:
        conn.execute(
            f"ALTER TABLE {TABLE_FOOTPRINT_DAILY} "
            "ADD COLUMN distance_subway_m REAL NOT NULL DEFAULT 0"
        )


def ensure_backup_table(conn: sqlite3.Connection) -> None:
    """补全时被「忽略中间零星点」删掉的原点备份（撤销时恢复）。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS footprint_fill_backup ("
        " user TEXT NOT NULL, date TEXT NOT NULL, ts INTEGER NOT NULL,"
        " lon REAL NOT NULL, lat REAL NOT NULL,"
        " source TEXT NOT NULL DEFAULT '', transport TEXT NOT NULL DEFAULT '',"
        " transport_src TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '',"
        " PRIMARY KEY (user, ts, lon, lat))"
    )


# --------------------------------------------------------------------------- #
#  断档检测                                                                    #
# --------------------------------------------------------------------------- #
def _detect_gaps(points: list[tuple[int, float, float]]) -> list[dict]:
    """points: [(ts, lon, lat)]（已按 ts 升序）；返回断档列表。

    注意：不是只比较「相邻两点」。隧道口常有三五个零星点，真正的断档要从
    最后一个「进站前」的点跳到第一个「出站后」的点，中间的零星点视为噪声。
    所以从 i 开始向后找第一个满足断档条件的 j（中间点数 <= MERGE_MAX_POINTS）。
    """
    raw: list[dict] = []
    n = len(points)
    i = 0
    while i < n - 1:
        found = False
        for j in range(i + 1, n):
            if j - i - 1 > MERGE_MAX_POINTS:
                break
            t1, lo1, la1 = points[i]
            t2, lo2, la2 = points[j]
            dt = t2 - t1
            if dt < GAP_MIN_SECONDS:
                continue
            dist = _haversine_m(lo1, la1, lo2, la2)
            if dist < GAP_MIN_METERS:
                continue
            if (dist / 1000.0) / (dt / 3600.0) < GAP_MIN_KMH:
                continue
            # 起点要落在「密集段末尾」：进站前的连续点（如 08:48/08:53/08:55/08:57）
            # 属于正常轨迹，补全应从最后一个点开始，否则补点会与它们交叉成锯齿
            k = i
            while k + 1 < j:
                dt_k = points[k + 1][0] - points[k][0]
                d_k = _haversine_m(
                    points[k][1], points[k][2], points[k + 1][1], points[k + 1][2]
                )
                if dt_k <= MERGE_MAX_SECONDS and d_k <= MERGE_MAX_METERS:
                    k += 1
                else:
                    break
            raw.append({
                "i1": k, "i2": j,
                "dt": points[j][0] - points[k][0],
                "dist": _haversine_m(
                    points[k][1], points[k][2], points[j][1], points[j][2]
                ),
            })
            i = j
            found = True
            break
        if not found:
            i += 1
    if not raw:
        return []

    merged: list[dict] = []
    for g in raw:
        if not merged:
            merged.append(dict(g))
            continue
        cur = merged[-1]
        # 重叠 / 相接（同一终点的重复断档）：直接延伸到更远终点
        if g["i1"] <= cur["i2"]:
            if g["i2"] > cur["i2"]:
                cur["i2"] = g["i2"]
                cur["dt"] = points[cur["i2"]][0] - points[cur["i1"]][0]
                cur["dist"] = _haversine_m(
                    points[cur["i1"]][1], points[cur["i1"]][2],
                    points[cur["i2"]][1], points[cur["i2"]][2],
                )
            continue
        mid_points = g["i1"] - cur["i2"]
        mid_dt = points[g["i1"]][0] - points[cur["i2"]][0]
        mid_dist = _haversine_m(
            points[cur["i2"]][1], points[cur["i2"]][2],
            points[g["i1"]][1], points[g["i1"]][2],
        )
        if (mid_points <= MERGE_MAX_POINTS
                and mid_dt <= MERGE_MAX_SECONDS
                and mid_dist <= MERGE_MAX_METERS):
            cur["i2"] = g["i2"]
            cur["dt"] = points[cur["i2"]][0] - points[cur["i1"]][0]
            cur["dist"] = _haversine_m(
                points[cur["i1"]][1], points[cur["i1"]][2],
                points[cur["i2"]][1], points[cur["i2"]][2],
            )
            cur["mid"] = cur.get("mid", 0) + mid_points
        else:
            merged.append(dict(g))
    return merged


def _arc_hit(s_start: float, delta: float, s_mid: float, total: float) -> bool:
    """s_mid 是否落在「从 s_start 沿 delta 走到 s_start+delta」这条弧上。"""
    if delta >= 0:
        return (s_mid - s_start) % total <= delta + 1e-9
    return (s_start - s_mid) % total <= (-delta) + 1e-9


def _match_subway(
    metro: dict, a: tuple, b: tuple, mid_coords: list | None = None,
) -> dict | None:
    """断档 A→B 是否地铁；命中返回带方向的子段信息。

    · 子段方向固定为 A→B（delta 可正可负），补点从 A 走向 B
    · 环线（8 号线）任意两站之间有两条路（顺时针 / 逆时针），选哪条由
      **被删除的中间点**决定：中间点落在哪条弧上，就走哪条弧
      （内外环几何几乎重合，统一用内环几何，靠 delta 表达走的是哪一边）
    """
    pt_a = Point(a[1], a[2])
    pt_b = Point(b[1], b[2])
    st_a = _nearest_station(metro, pt_a)
    st_b = _nearest_station(metro, pt_b)
    if st_a and st_b and st_a["name"] == st_b["name"]:
        return None  # 同站进出不算
    if not (st_a and st_b and set(st_a["lines"]) & set(st_b["lines"])):
        return None
    shared = sorted(set(st_a["lines"]) & set(st_b["lines"]))
    ln = _nearest_line(metro, pt_a) or _nearest_line(metro, pt_b)
    if ln is None:
        return None

    if ln.get("ring"):
        rings = [
            item for item in metro["lines"]
            if item.get("ring") and item.get("line") == ln.get("line")
        ]
        if rings:
            # 几何统一用内环（内外环几乎重合）；走哪一边由下面的 delta 决定
            ln = sorted(rings, key=lambda item: item.get("name") or "")[0]

    line_geom = ln["geometry"]
    total = line_geom.length
    if total <= 0:
        return None
    # 用「站点投影」而不是 GPS 点投影：GPS 点常偏离轨道几百米，环线上可能投到
    # 对面一侧，导致子段绕大半圈（地图上补出整条 8 号线闭环）。站点就在轨道上，投影准确。
    s_a = line_geom.project(st_a["point"])
    s_b = line_geom.project(st_b["point"])
    # 有向增量：环线有两条路（正向 forward / 反向 backward），
    # 用「被删除的中间点」决定走哪条：中间点落在哪条弧上就走哪条
    if ln["ring"]:
        forward = (s_b - s_a) % total          # 正向弧长（0~total）
        backward = forward - total             # 反向（负数）
        if mid_coords:
            f_cnt = b_cnt = 0
            for c in mid_coords:
                mp = Point(c)
                # 离轨道太远的点（比如 800m 外的基站定位）不参与判断
                if line_geom.distance(mp) * _meters_per_deg(c[1]) > 500:
                    continue
                s_mid = line_geom.project(mp)
                if _arc_hit(s_a, forward, s_mid, total):
                    f_cnt += 1
                if _arc_hit(s_a, backward, s_mid, total):
                    b_cnt += 1
            delta = forward if f_cnt >= b_cnt else backward
        else:
            delta = forward if forward <= total / 2 else backward
    else:
        delta = s_b - s_a
    if abs(delta) <= 0:
        return None
    seg_m = abs(delta) * _meters_per_deg((a[2] + b[2]) / 2)

    # 采样点（含首尾，严格 A→B）
    samples = 12
    coords = []
    for i in range(samples + 1):
        s = s_a + delta * i / samples
        if ln["ring"]:
            s %= total
        p = line_geom.interpolate(s)
        coords.append((p.x, p.y))
    return {
        "line": shared[0] if shared else (ln["line"] or ln["name"]),
        "line_name": ln["name"],
        "from_station": st_a["name"],
        "to_station": st_b["name"],
        "segment_m": seg_m,
        "segment_coords": coords,
        "geom": line_geom,
        "s_start": s_a,
        "s_delta": delta,
        "ring": ln["ring"],
        "total": total,
    }


# --------------------------------------------------------------------------- #
#  对外：候选 / 补全 / 忽略                                                     #
# --------------------------------------------------------------------------- #
def find_candidates(db_path: str, user: str = "", exclude_ignored: bool = True) -> list[dict]:
    """实时检测待补全（断档 + 地铁匹配），按日期倒序返回。"""
    metro = _load_metro(_user_subway_file(db_path, user) or None)
    if metro is None:
        return []

    conn = _db(db_path)
    try:
        ensure_ignore_table(conn)
        sql = (f"SELECT user, date, ts, lon, lat FROM {TABLE_FOOTPRINT_POINTS} "
               f"ORDER BY user, date, ts")
        params: list = []
        if user:
            sql = (f"SELECT user, date, ts, lon, lat FROM {TABLE_FOOTPRINT_POINTS} "
                   f"WHERE user = ? ORDER BY date, ts")
            params.append(user)
        rows = conn.execute(sql, params).fetchall()

        ignored = set()
        if exclude_ignored:
            try:
                for r in conn.execute("SELECT user, date FROM footprint_fill_ignore"):
                    ignored.add((r["user"], r["date"]))
            except sqlite3.Error:
                pass
    finally:
        conn.close()

    by_day: dict[tuple[str, str], list[tuple[int, float, float]]] = {}
    for r in rows:
        by_day.setdefault((r["user"], r["date"]), []).append(
            (int(r["ts"]), float(r["lon"]), float(r["lat"]))
        )

    out: list[dict] = []
    for (usr, day), pts in by_day.items():
        if (usr, day) in ignored:
            continue
        gaps = _detect_gaps(pts)
        for g in gaps:
            a = pts[g["i1"]]
            b = pts[g["i2"]]
            match = _match_subway(metro, a, b)
            if match is None:
                continue
            out.append({
                "user": usr,
                "date": day,
                "from_ts": a[0],
                "to_ts": b[0],
                "from_time": _fmt_hm(a[0]),
                "to_time": _fmt_hm(b[0]),
                "minutes": round(g["dt"] / 60.0, 1),
                "distance_km": round(g["dist"] / 1000.0, 2),
                "avg_kmh": round((g["dist"] / 1000.0) / (g["dt"] / 3600.0), 1),
                "mid_points": g.get("mid", 0),
                "line": match["line"],
                "line_name": match["line_name"],
                "from_station": match["from_station"],
                "to_station": match["to_station"],
                "segment_km": round(match["segment_m"] / 1000.0, 2),
                "points_to_add": max(2, int(g["dt"] // FILL_STEP_SECONDS) + 1),
            })

    out.sort(key=lambda x: (x["date"], x["from_ts"]), reverse=True)
    return out


def _fill_one(conn: sqlite3.Connection, user: str, day: str, metro: dict,
              tz: int, dry_run: bool = False) -> dict:
    rows = conn.execute(
        f"SELECT ts, lon, lat FROM {TABLE_FOOTPRINT_POINTS} "
        f"WHERE user = ? AND date = ? ORDER BY ts",
        (user, day),
    ).fetchall()
    pts = [(int(r["ts"]), float(r["lon"]), float(r["lat"])) for r in rows]
    gaps = _detect_gaps(pts)
    if not gaps:
        return {"date": day, "filled": 0, "segments": 0, "km": 0.0}

    filled = segments = 0
    total_km = 0.0
    now = datetime.utcnow()   # 容器时区可能是 UTC，created_at 统一按 utc + tz 写
    for g in gaps:
        a = pts[g["i1"]]
        b = pts[g["i2"]]
        # 中间零星点：既用于「决定走哪条弧」，也会被删掉
        mid_points = [pts[i] for i in range(g["i1"] + 1, g["i2"])]
        match = _match_subway(
            metro, a, b, [(p[1], p[2]) for p in mid_points] or None
        )
        if match is None:
            continue
        segments += 1
        total_km += match["segment_m"] / 1000.0

        # 合并断档的「中间零星点」：它们会打断补全线，先备份再删（撤销时恢复）
        if mid_points and not dry_run:
            ensure_backup_table(conn)
            for ts_mid, lon_mid, lat_mid in mid_points:
                conn.execute(
                    "INSERT OR IGNORE INTO footprint_fill_backup "
                    "(user, date, ts, lon, lat, source, transport, transport_src, created_at) "
                    "SELECT user, date, ts, lon, lat, source, transport, transport_src, ? "
                    f"FROM {TABLE_FOOTPRINT_POINTS} "
                    "WHERE user = ? AND ts = ? AND ABS(lon - ?) < 1e-6 AND ABS(lat - ?) < 1e-6",
                    (datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
                     user, ts_mid, lon_mid, lat_mid),
                )
                conn.execute(
                    f"DELETE FROM {TABLE_FOOTPRINT_POINTS} "
                    "WHERE user = ? AND ts = ? AND ABS(lon - ?) < 1e-6 AND ABS(lat - ?) < 1e-6",
                    (user, ts_mid, lon_mid, lat_mid),
                )
        if dry_run:
            filled += max(2, int(g["dt"] // FILL_STEP_SECONDS) + 1)
            continue

        count = max(2, int(g["dt"] // FILL_STEP_SECONDS) + 1)
        geom = match["geom"]
        s0 = match["s_start"]
        delta = match["s_delta"]     # 有向：A→B 的较短方向，可为负
        total = match["total"]
        # 补点速度：与上一个点（真实点或上一个补点）的位移 / 时间
        prev_ts, prev_lon, prev_lat = int(a[0]), float(a[1]), float(a[2])
        for i in range(1, count):
            ratio = i / count
            s = s0 + delta * ratio
            if match["ring"]:
                s %= total
            p = geom.interpolate(s)
            ts = int(a[0] + (b[0] - a[0]) * ratio)
            dt_text = _fmt_local(ts, tz)
            # 与上一条/下一条真实点重复就跳过
            dup = conn.execute(
                f"SELECT 1 FROM {TABLE_FOOTPRINT_POINTS} "
                f"WHERE user = ? AND ts = ? AND ABS(lon - ?) < 1e-6 AND ABS(lat - ?) < 1e-6",
                (user, ts, p.x, p.y),
            ).fetchone()
            if dup:
                continue
            gap_dt = ts - prev_ts
            gap_m = _haversine_m(prev_lon, prev_lat, p.x, p.y)
            speed = round(gap_m / gap_dt * 3.6, 1) if gap_dt > 0 else None
            conn.execute(
                f"INSERT OR IGNORE INTO {TABLE_FOOTPRINT_POINTS} "
                f"(user, config_id, ts, datetime, date, lon, lat, alt, acc, source,"
                f" created_at, speed, transport, transport_src) "
                f"VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, 'interpolated', ?, ?, 'subway', 'auto')",
                (
                    user,
                    (conn.execute(
                        f"SELECT config_id FROM {TABLE_FOOTPRINT_POINTS} "
                        f"WHERE user = ? AND date = ? LIMIT 1", (user, day)
                    ).fetchone() or [""])[0],
                    int(ts),
                    dt_text,
                    day,
                    round(p.x, 6),
                    round(p.y, 6),
                    (now + timedelta(hours=tz)).strftime("%Y-%m-%d %H:%M:%S"),
                    speed,
                ),
            )
            prev_ts, prev_lon, prev_lat = ts, p.x, p.y
            filled += 1

    # 更新日汇总的补全里程
    if not dry_run:
        ensure_daily_columns(conn)
        conn.execute(
            f"UPDATE {TABLE_FOOTPRINT_DAILY} SET distance_subway_m = ? "
            f"WHERE user = ? AND date = ?",
            (round(total_km * 1000, 1), user, day),
        )
    # 补全后复查：删掉「夹在补全段中间」的真实点
    # （断档检测的 i2 未必覆盖到所有零星点，尤其补全后又重新导入过原始数据时）
    cleaned = 0
    if not dry_run and filled:
        try:
            cleaned = _cleanup_stray_points(conn, user, day)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[footprint] 补全后清理残留点失败 %s: %s", day, exc)
    return {"date": day, "filled": filled, "segments": segments,
            "cleaned": cleaned, "km": round(total_km, 2)}


def _cleanup_stray_points(
    conn: sqlite3.Connection, user: str, day: str, dry_run: bool = False
) -> int:
    """删除夹在补全段中间的真实点（隧道里误采的 GPS 抖动）。

    补全时只删了「断档检测识别出的中间点」；如果真实点在补全之后又被导入、
    或者断档的 i2 没覆盖到，就会残留成「补点 → 真实点 → 补点」的锯齿。
    这里按「前后最近的点都是 interpolated」判定，先备份再删（撤销可恢复）。
    """
    rows = conn.execute(
        f"SELECT id, ts, lon, lat, source FROM {TABLE_FOOTPRINT_POINTS} "
        "WHERE user = ? AND date = ? ORDER BY ts, id",
        (user, day),
    ).fetchall()
    if not rows:
        return 0

    def is_int(row) -> bool:
        return (row["source"] or "") == "interpolated"

    if not any(is_int(r) for r in rows):
        return 0

    victims = []
    n = len(rows)
    for i, row in enumerate(rows):
        if is_int(row):
            continue
        left = i - 1
        while left >= 0 and not is_int(rows[left]):
            left -= 1
        right = i + 1
        while right < n and not is_int(rows[right]):
            right += 1
        # 前后都能找到补点 → 这个真实点被补全段夹住了
        if left >= 0 and right < n:
            victims.append(row)

    if not victims:
        return 0
    if dry_run:
        return len(victims)

    ensure_backup_table(conn)
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    for row in victims:
        conn.execute(
            "INSERT OR IGNORE INTO footprint_fill_backup "
            "(user, date, ts, lon, lat, source, transport, transport_src, created_at) "
            f"SELECT user, date, ts, lon, lat, source, transport, transport_src, ? "
            f"FROM {TABLE_FOOTPRINT_POINTS} WHERE id = ?",
            (now, row["id"]),
        )
        conn.execute(
            f"DELETE FROM {TABLE_FOOTPRINT_POINTS} WHERE id = ?", (row["id"],)
        )
    _LOGGER.info("[footprint] %s 补全后清理残留点：%d 个", day, len(victims))
    return len(victims)


def _fill_regions(
    conn: sqlite3.Connection, user: str, day: str, resolver
) -> int:
    """给当天 region_checked=0 的点补行政区（补点插入后调用）。"""
    if resolver is None:
        return 0
    rows = conn.execute(
        f"SELECT id, lon, lat FROM {TABLE_FOOTPRINT_POINTS} "
        "WHERE user = ? AND date = ? AND region_checked = 0",
        (user, day),
    ).fetchall()
    if not rows:
        return 0
    # 用下标取值：调用方传进来的连接不一定设置了 row_factory
    metas = resolver.lookup_many([(float(r[1]), float(r[2])) for r in rows])
    if metas is None:
        return 0
    updates = []
    for row, meta in zip(rows, metas):
        if meta:
            updates.append((meta["province"], meta["city"], meta["district"], row[0]))
        else:
            updates.append(("", "", "", row[0]))
    conn.executemany(
        f"UPDATE {TABLE_FOOTPRINT_POINTS} SET province = ?, city = ?, district = ?, "
        "region_checked = 1 WHERE id = ?",
        updates,
    )
    return len(updates)


def fill_days(
    db_path: str, user: str, dates: list[str], config_dir: str = "",
    dry_run: bool = False,
) -> dict:
    """补全指定日期（幂等：先删该天 interpolated 点）。

    ``dry_run=True`` 只检测、不写库（前端「预览」用）：返回每天会补多少段/点/km。
    """
    metro = _load_metro(_user_subway_file(db_path, user) or None)
    if metro is None:
        return {"success": False, "error": "地铁数据缺失（data/西安地铁.geojson 或配置里指定的文件）"}
    if not user or not dates:
        return {"success": False, "error": "缺少 user 或 dates"}

    conn = _db(db_path)
    results = []
    try:
        ensure_ignore_table(conn)
        if not dry_run:
            ensure_daily_columns(conn)
        for day in dates:
            if not dry_run:
                conn.execute(
                    f"DELETE FROM {TABLE_FOOTPRINT_POINTS} "
                    f"WHERE user = ? AND date = ? AND source = 'interpolated'",
                    (user, day),
                )
                conn.commit()
            result = _fill_one(conn, user, day, metro, DEFAULT_TIMEZONE, dry_run=dry_run)
            results.append(result)
            if dry_run:
                continue
            conn.commit()
            # 补完后重算日汇总：里程 / 点数 / transports(subway) 都要把补点算进去，
            # 同时 _recalc_day 会顺带补 province/city/district（region_checked=0 的点）。
            try:
                from .footprint import _recalc_day
                resolver = None
                if config_dir:
                    from .footprint_regions import get_resolver
                    resolver = get_resolver(config_dir)
                _recalc_row = _recalc_day(conn, user, day, DEFAULT_TIMEZONE, force=False, resolver=resolver)
                # _recalc_day 用 INSERT OR REPLACE 重建日汇总，会把 distance_subway_m 重置为 0，
                # 这里补回去（补全段里程单独一列，不并入 distance_m）
                if result.get("km"):
                    ensure_daily_columns(conn)
                    conn.execute(
                        f"UPDATE {TABLE_FOOTPRINT_DAILY} SET distance_subway_m = ? "
                        f"WHERE user = ? AND date = ?",
                        (round(result["km"] * 1000, 1), user, day),
                    )
                conn.commit()
                _local_log(
                    "info",
                    "[footprint] 地铁补全后重算 user=%s date=%s 城市日表=%d 行",
                    user, day, int((_recalc_row or {}).get("city_rows") or 0),
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("[footprint] 补全后重算日汇总失败 %s: %s", day, exc)
                _local_log("warning", "[footprint] 地铁补全后重算失败 user=%s date=%s: %s",
                           user, day, exc)
    finally:
        conn.close()
    total_filled = sum(r["filled"] for r in results)
    total_km = round(sum(r["km"] for r in results), 2)
    return {"success": True, "dry_run": dry_run, "days": results,
            "filled": total_filled, "km": total_km}


def ignore_days(db_path: str, user: str, dates: list[str], reason: str = "") -> dict:
    if not user or not dates:
        return {"success": False, "error": "缺少 user 或 dates"}
    conn = _db(db_path)
    try:
        ensure_ignore_table(conn)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for day in dates:
            conn.execute(
                "INSERT OR REPLACE INTO footprint_fill_ignore (user, date, reason, created_at) "
                "VALUES (?, ?, ?, ?)",
                (user, day, reason, now),
            )
        conn.commit()
        return {"success": True, "ignored": len(dates)}
    finally:
        conn.close()


def list_ignored(db_path: str, user: str = "") -> list[dict]:
    conn = _db(db_path)
    try:
        ensure_ignore_table(conn)
        sql = "SELECT user, date, reason, created_at FROM footprint_fill_ignore"
        params: list = []
        if user:
            sql += " WHERE user = ?"
            params.append(user)
        sql += " ORDER BY date DESC"
        return [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def import_overpass(config_dir: str, city: str, fc: dict) -> dict:
    """把 Overpass Turbo 导出的 GeoJSON 转成 footprint_subway 标准格式并落盘。

    转换内容
    --------
    · `LineString` + `properties.route == 'subway'`  → `kind='line'`
    · `Point`（带 name）                              → `kind='station'`
    · 站点 `lines`：按「离哪条线 < 500 米」反推（Overpass 导出没有 stop 成员关系）
    · 环线：名称含「内环 / 外环」或首尾坐标相同 → `ring=True`
    · 每条线补 `length_km`（沿坐标累计）

    目标文件：`<config_dir>/data/<city>地铁.geojson`
    """
    if not isinstance(fc, dict) or fc.get("type") != "FeatureCollection":
        return {"success": False, "error": "不是合法的 GeoJSON FeatureCollection"}
    features = fc.get("features") or []
    if not isinstance(features, list) or not features:
        return {"success": False, "error": "文件里没有 features"}

    lines_raw: list[dict] = []
    stations_raw: list[dict] = []
    seen_line: set[str] = set()
    seen_station: set[tuple] = set()
    skipped_stations = 0

    for feat in features:
        geom = (feat or {}).get("geometry") or {}
        props = (feat or {}).get("properties") or {}
        gtype = geom.get("type")
        if gtype in ("LineString", "MultiLineString") and props.get("route") == "subway":
            coords = geom.get("coordinates") or []
            if gtype == "MultiLineString":
                segs = [s for s in coords if isinstance(s, list) and len(s) >= 2]
                if not segs:
                    continue
                coords = max(segs, key=len)
            if len(coords) < 2:
                continue
            ref = str(props.get("ref") or "").strip()
            raw_name = str(props.get("name") or "").strip()
            # Overpass 的 name 常带方向（"南京地铁1号线: A→B"），去掉方向保留线路名
            base = raw_name.split(":")[0].split("：")[0].strip() or raw_name
            if not base:
                base = f"{ref}号线" if ref else ""
            if not base:
                continue
            length_m = sum(
                _haversine_m(coords[i][0], coords[i][1], coords[i + 1][0], coords[i + 1][1])
                for i in range(len(coords) - 1)
            )
            ring = ("内环" in base or "外环" in base or coords[0] == coords[-1])
            line_name = (ref + "号线") if ref.isdigit() else (ref or base)
            item = {
                "ref": ref, "name": base, "line": line_name,
                "color": str(props.get("colour") or "#888888"),
                "ring": ring, "coords": coords,
                "length_km": round(length_m / 1000.0, 2),
                "osm_id": str(props.get("@id") or ""),
                "_pts": len(coords),
            }
            # 去重：同一线路（ref + 线路名 + 是否环线）只留坐标点最多的一条
            dkey = (ref, base, ring)
            old_idx = next(
                (i for i, x in enumerate(lines_raw) if x.get("_dkey") == dkey), None
            )
            if old_idx is not None:
                if item["_pts"] > lines_raw[old_idx]["_pts"]:
                    item["_dkey"] = dkey
                    lines_raw[old_idx] = item
                continue
            item["_dkey"] = dkey
            lines_raw.append(item)
        elif gtype == "Point":
            # Overpass 的 out geom 不返回 tags（站点没有 name），必须用 out body geom
            name = str(props.get("name") or props.get("name:zh") or "").strip()
            if not name:
                skipped_stations += 1
                continue
            coords = geom.get("coordinates") or []
            if len(coords) < 2:
                continue
            lon, lat = float(coords[0]), float(coords[1])
            skey = (name, round(lon, 5), round(lat, 5))
            if skey in seen_station:
                continue
            seen_station.add(skey)
            stations_raw.append({"name": name, "lon": lon, "lat": lat})

    if not lines_raw:
        return {
            "success": False,
            "error": "没有找到 route=subway 的线路。请确认 Overpass 查询用 out geom 导出",
        }
    if not stations_raw:
        if skipped_stations:
            return {
                "success": False,
                "skipped_stations": skipped_stations,
                "error": (
                    f"{skipped_stations} 个站点节点没有 name（tags 丢失）。"
                    "Overpass 的 out geom 不返回 tags，必须用 out body geom 重新导出：\n"
                    '( relation["route"="subway"](bbox); node["station"="subway"](bbox); ); out body geom;'
                ),
            }
        return {
            "success": False,
            "error": (
                "文件里只有线路、没有站点（Point）。补全需要站点来匹配断档，"
                "请用同时包含站点的查询重新导出：\n"
                '( relation["route"="subway"](bbox); node["station"="subway"](bbox); ); out body geom;'
            ),
        }

    # 站点 → 线路（最近线路 500m 内）
    line_geoms = [LineString([(c[0], c[1]) for c in l["coords"]]) for l in lines_raw]
    for st in stations_raw:
        pt = Point(st["lon"], st["lat"])
        st["lines"] = [
            l["name"] for l, geom in zip(lines_raw, line_geoms)
            if geom.distance(pt) * _meters_per_deg(st["lat"]) <= 500
        ]

    out_features: list[dict] = []
    for l in lines_raw:
        out_features.append({
            "type": "Feature",
            "properties": {
                "kind": "line", "id": l["ref"], "name": l["name"], "line": l["line"],
                "color": l["color"], "ring": l["ring"],
                "length_km": l["length_km"],
                "geometry_source": ("OSM " + l["osm_id"]) if l["osm_id"] else "OSM (overpass)",
            },
            "geometry": {"type": "LineString", "coordinates": l["coords"]},
        })
    for st in stations_raw:
        out_features.append({
            "type": "Feature",
            "properties": {"kind": "station", "name": st["name"], "lines": st["lines"]},
            "geometry": {"type": "Point", "coordinates": [st["lon"], st["lat"]]},
        })

    payload = {
        "type": "FeatureCollection",
        "name": f"{city}地铁（站点 + 线路）",
        "metadata": {
            "source": "OpenStreetMap route=subway（经 Overpass Turbo 导出后转换）",
            "coord_system": "WGS-84",
            "line_count": len(lines_raw),
            "station_count": len(stations_raw),
            "converted_by": "ha_data_store footprint_subway.import_overpass",
        },
        "features": out_features,
    }

    fname = f"{os.path.basename(str(city or '城市'))}地铁.geojson"
    try:
        out_path = _sec_paths.ensure_write_path(config_dir, f"data/{fname}")
    except _sec_paths.PathDenied as exc:
        return {"success": False, "error": exc.public_message or "文件路径越界"}
    try:
        with open(out_path, "w", encoding="utf-8", newline="") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
    except OSError as exc:
        return {"success": False, "error": f"写入失败: {_safe_error(exc)}"}

    return {
        "success": True,
        "path": out_path,
        "file": fname,
        "lines": len(lines_raw),
        "stations": len(stations_raw),
        "km": round(sum(l["length_km"] for l in lines_raw), 2),
        "skipped_stations": skipped_stations,
    }


def list_stations(db_path: str, user: str = "") -> list[dict]:
    """返回地铁站点列表（给前端「手动补全」下拉用）。"""
    metro = _load_metro(_user_subway_file(db_path, user) or None)
    if metro is None:
        return []
    return [
        {
            "name": s["name"],
            "lon": round(s["point"].x, 6),
            "lat": round(s["point"].y, 6),
            "lines": s["lines"],
        }
        for s in sorted(metro["stations"], key=lambda x: x["name"])
    ]


def fill_manual(
    db_path: str, user: str, day: str, from_station: str, to_station: str,
    from_time: str, to_time: str, config_dir: str = "",
) -> dict:
    """手动补全：指定「起点站 / 终点站 / 时间段」，沿线路补点。

    用于自动检测（断档 + 站点匹配）覆盖不到的场景，比如：
      · 隧道里 GPS 完全没点；
      · 换乘导致断档跨两条线；
      · 用户确认那天确实坐了地铁。
    """
    if not (user and day and from_station and to_station and from_time and to_time):
        return {"success": False, "error": "缺少参数"}
    metro = _load_metro(_user_subway_file(db_path, user) or None)
    if metro is None:
        return {"success": False, "error": "地铁数据缺失（data/西安地铁.geojson）"}
    st_a = next((s for s in metro["stations"] if s["name"] == from_station), None)
    st_b = next((s for s in metro["stations"] if s["name"] == to_station), None)
    if st_a is None or st_b is None:
        return {"success": False, "error": "站点不存在"}
    if st_a["name"] == st_b["name"]:
        return {"success": False, "error": "起点和终点不能是同一站"}
    try:
        tzinfo = timezone(timedelta(hours=DEFAULT_TIMEZONE))
        from_ts = int(datetime.strptime(f"{day} {from_time}", "%Y-%m-%d %H:%M")
                      .replace(tzinfo=tzinfo).timestamp())
        to_ts = int(datetime.strptime(f"{day} {to_time}", "%Y-%m-%d %H:%M")
                    .replace(tzinfo=tzinfo).timestamp())
    except ValueError:
        return {"success": False, "error": "时间格式应为 HH:MM"}
    if to_ts <= from_ts:
        return {"success": False, "error": "结束时间必须晚于开始时间"}

    a = (from_ts, st_a["point"].x, st_a["point"].y)
    b = (to_ts, st_b["point"].x, st_b["point"].y)
    match = _match_subway(metro, a, b)
    if match is None:
        return {"success": False, "error": "两站不在同一条线（或线路匹配失败）"}

    conn = _db(db_path)
    filled = 0
    try:
        ensure_daily_columns(conn)
        count = max(2, (to_ts - from_ts) // FILL_STEP_SECONDS)
        geom, s0, delta, total = match["geom"], match["s_start"], match["s_delta"], match["total"]
        config_id = (conn.execute(
            f"SELECT config_id FROM {TABLE_FOOTPRINT_POINTS} "
            f"WHERE user = ? AND date = ? LIMIT 1", (user, day)
        ).fetchone() or [""])[0]
        now = datetime.utcnow()
        prev = (from_ts, st_a["point"].x, st_a["point"].y)
        for i in range(1, count):
            ratio = i / count
            s = s0 + delta * ratio
            if match["ring"]:
                s %= total
            p = geom.interpolate(s)
            ts = int(from_ts + (to_ts - from_ts) * ratio)
            dup = conn.execute(
                f"SELECT 1 FROM {TABLE_FOOTPRINT_POINTS} "
                f"WHERE user = ? AND ts = ? AND ABS(lon - ?) < 1e-6 AND ABS(lat - ?) < 1e-6",
                (user, ts, p.x, p.y),
            ).fetchone()
            if dup:
                continue
            gap_dt = ts - prev[0]
            gap_m = _haversine_m(prev[1], prev[2], p.x, p.y)
            speed = round(gap_m / gap_dt * 3.6, 1) if gap_dt > 0 else None
            conn.execute(
                f"INSERT OR IGNORE INTO {TABLE_FOOTPRINT_POINTS} "
                f"(user, config_id, ts, datetime, date, lon, lat, alt, acc, source,"
                f" created_at, speed, transport, transport_src) "
                f"VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, 'interpolated', ?, ?, 'subway', 'auto')",
                (
                    user, config_id, int(ts), _fmt_local(ts, DEFAULT_TIMEZONE), day,
                    round(p.x, 6), round(p.y, 6),
                    (now + timedelta(hours=DEFAULT_TIMEZONE)).strftime("%Y-%m-%d %H:%M:%S"),
                    speed,
                ),
            )
            prev = (ts, p.x, p.y)
            filled += 1
        conn.commit()

        # 重算日汇总（里程 / 点数 / transports）+ 补行政区
        try:
            from .footprint import _recalc_day
            resolver = None
            if config_dir:
                from .footprint_regions import get_resolver
                resolver = get_resolver(config_dir)
            _recalc_row = _recalc_day(conn, user, day, DEFAULT_TIMEZONE, force=False, resolver=resolver)
            # 手动补全的里程累加到 distance_subway_m（_recalc_day 会重置为 0）
            conn.execute(
                f"UPDATE {TABLE_FOOTPRINT_DAILY} "
                f"SET distance_subway_m = COALESCE(distance_subway_m, 0) + ? "
                f"WHERE user = ? AND date = ?",
                (round(match["segment_m"], 1), user, day),
            )
            conn.commit()
            _local_log(
                "info",
                "[footprint] 地铁手动补全后重算 user=%s date=%s 城市日表=%d 行",
                user, day, int((_recalc_row or {}).get("city_rows") or 0),
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[footprint] 手动补全后重算失败 %s: %s", day, exc)
            _local_log("warning", "[footprint] 地铁手动补全后重算失败 user=%s date=%s: %s",
                       user, day, exc)
    finally:
        conn.close()
    return {
        "success": True, "filled": filled,
        "km": round(match["segment_m"] / 1000, 2),
        "line": match["line_name"],
        "from_station": match["from_station"], "to_station": match["to_station"],
    }


def list_filled(db_path: str, user: str = "") -> list[dict]:
    """已补全的日期（有 source='interpolated' 的点）。"""
    conn = _db(db_path)
    try:
        sql = (f"SELECT p.user, p.date, COUNT(*) AS points, "
               f"COALESCE(d.distance_subway_m, 0) AS distance_subway_m "
               f"FROM {TABLE_FOOTPRINT_POINTS} p "
               f"LEFT JOIN {TABLE_FOOTPRINT_DAILY} d "
               f"  ON d.user = p.user AND d.date = p.date "
               f"WHERE p.source = 'interpolated' ")
        params: list = []
        if user:
            sql += "AND p.user = ? "
            params.append(user)
        sql += "GROUP BY p.user, p.date ORDER BY p.date DESC"
        return [{
            "user": r["user"],
            "date": r["date"],
            "points": int(r["points"] or 0),
            "distance_subway_km": round(float(r["distance_subway_m"] or 0) / 1000.0, 2),
        } for r in conn.execute(sql, params)]
    finally:
        conn.close()


def clear_filled(db_path: str, user: str, dates: list[str], config_dir: str = "") -> int:
    """撤销补全：删 interpolated 点 + 恢复被忽略的中间零星点 + 清零补全里程。"""
    if not user or not dates:
        return 0
    resolver = None
    if config_dir:
        try:
            from .footprint_regions import get_resolver
            resolver = get_resolver(config_dir)
        except Exception:  # noqa: BLE001
            resolver = None
    conn = _db(db_path)
    removed = 0
    try:
        ensure_backup_table(conn)
        for day in dates:
            cur = conn.execute(
                f"DELETE FROM {TABLE_FOOTPRINT_POINTS} "
                f"WHERE user = ? AND date = ? AND source = 'interpolated'",
                (user, day),
            )
            removed += cur.rowcount or 0
            # 恢复补全时删掉的中间零星点
            for row in conn.execute(
                "SELECT * FROM footprint_fill_backup WHERE user = ? AND date = ?",
                (user, day),
            ).fetchall():
                conn.execute(
                    f"INSERT OR IGNORE INTO {TABLE_FOOTPRINT_POINTS} "
                    f"(user, config_id, ts, datetime, date, lon, lat, alt, acc, source,"
                    f" created_at, speed, transport, transport_src) "
                    f"VALUES (?, '', ?, ?, ?, ?, ?, NULL, NULL, ?, ?, NULL, ?, ?)",
                    (
                        row["user"], int(row["ts"]),
                        _fmt_local(int(row["ts"])),
                        day, row["lon"], row["lat"], row["source"],
                        row["created_at"], row["transport"], row["transport_src"],
                    ),
                )
            conn.execute(
                "DELETE FROM footprint_fill_backup WHERE user = ? AND date = ?",
                (user, day),
            )
            conn.execute(
                f"UPDATE {TABLE_FOOTPRINT_DAILY} SET distance_subway_m = 0 "
                f"WHERE user = ? AND date = ?",
                (user, day),
            )
            # 恢复的点没有 province/city/district（region_checked 默认 0），
            # 重算当天：补行政区 + 日汇总 + 城市日表
            try:
                from .footprint import _recalc_day
                _recalc_row = _recalc_day(conn, user, day, DEFAULT_TIMEZONE, force=False, resolver=resolver)
                _local_log(
                    "info",
                    "[footprint] 地铁撤销补全后重算 user=%s date=%s 城市日表=%d 行",
                    user, day, int((_recalc_row or {}).get("city_rows") or 0),
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("[footprint] 撤销补全后重算失败 %s: %s", day, exc)
                _local_log("warning", "[footprint] 地铁撤销补全后重算失败 user=%s date=%s: %s",
                           user, day, exc)
        conn.commit()
    finally:
        conn.close()
    return removed
