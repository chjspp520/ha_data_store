"""常去地点（家 / 公司）识别与持久化。

`stay_points` 是实时聚类、每次查询重算；这里把结果**落库**，支持命名（家/公司），
供需固定位置的场景复用（通讯/账单回填的 `location`、热力图的常驻点标注）。

识别规则
--------
· 停留：连续点与「段首点」距离 <= `radius_m` 且相邻间隔 <= 600 秒；
· 一次停留时长 >= `min_minutes` 分钟才算一次「访问」；
· 同一网格（0.001°，约 100 米）累计访问 >= `min_visits` 次 → 记为常去地点；
· `name` / `type`（home / work / other）可手动改，自动识别只填 other。
"""
from __future__ import annotations

import logging
import math
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta

from .const import TABLE_FOOTPRINT_POINTS

_LOGGER = logging.getLogger(__name__)

PLACES_TABLE = "footprint_places"
_GRID = 0.001          # ~100 米
_MAX_GAP = 600         # 停留段内允许的最大点间隔（秒）
_RADIUS_M = 150.0      # 停留判定半径


def _db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _haversine_m(lon1, lat1, lon2, lat2) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, h)))


def ensure_places_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {PLACES_TABLE} (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user          TEXT NOT NULL DEFAULT '',
            name          TEXT NOT NULL DEFAULT '',
            type          TEXT NOT NULL DEFAULT 'other',
            lon           REAL NOT NULL DEFAULT 0,
            lat           REAL NOT NULL DEFAULT 0,
            grid_key      TEXT NOT NULL DEFAULT '',
            radius_m      REAL NOT NULL DEFAULT 150,
            visits        INTEGER NOT NULL DEFAULT 0,
            total_minutes INTEGER NOT NULL DEFAULT 0,
            first_seen    TEXT NOT NULL DEFAULT '',
            last_seen     TEXT NOT NULL DEFAULT '',
            updated_at    TEXT NOT NULL DEFAULT '',
            UNIQUE (user, grid_key)
        )
        """
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS ix_places_user ON {PLACES_TABLE} (user)"
    )


def list_places(db_path: str, user: str = "") -> list[dict]:
    conn = _db(db_path)
    try:
        ensure_places_table(conn)
        sql = f"SELECT * FROM {PLACES_TABLE}"
        params: list = []
        if user:
            sql += " WHERE user = ?"
            params.append(user)
        sql += " ORDER BY visits DESC, total_minutes DESC"
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def rename_place(db_path: str, place_id: int, name: str = "", type_: str = "") -> dict:
    """改名称 / 类型（home / work / other）。"""
    conn = _db(db_path)
    try:
        ensure_places_table(conn)
        sets, params = [], []
        if name:
            sets.append("name = ?")
            params.append(str(name).strip()[:40])
        if type_ in ("home", "work", "other"):
            sets.append("type = ?")
            params.append(type_)
        if not sets:
            return {"success": False, "error": "缺少 name / type"}
        sets.append("updated_at = ?")
        params.append(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        params.append(int(place_id))
        conn.execute(
            f"UPDATE {PLACES_TABLE} SET {', '.join(sets)} WHERE id = ?", params
        )
        conn.commit()
        row = conn.execute(
            f"SELECT * FROM {PLACES_TABLE} WHERE id = ?", (int(place_id),)
        ).fetchone()
        if row is None:
            return {"success": False, "error": "记录不存在"}
        return {"success": True, "place": dict(row)}
    finally:
        conn.close()


def rebuild_places(
    db_path: str,
    user: str = "",
    days: int = 180,
    min_minutes: int = 20,
    min_visits: int = 3,
    radius_m: float = _RADIUS_M,
    grid: float = 0.0,
) -> dict:
    """扫描最近 N 天的点，重建常去地点（保留手动改过的 name/type）。

    ``radius_m``：停留判定半径（点距段首 <= 它才算同一次停留）。
    ``grid``：聚合格子（度）。留空/0 → **自动 = radius_m / 111320**，
    保证「一次停留基本落 1 个格子」，不会因为格子比半径小而被拆成多个地点。
    """
    conn = _db(db_path)
    try:
        ensure_places_table(conn)
        start = ""
        if days and days > 0:
            start = (datetime.now() - timedelta(days=int(days))).strftime("%Y-%m-%d")

        # 统一停留推断（① 连续点停留 + ② 断档停留）
        # 「静止不记录」是常态：只看连续点会漏掉「家 / 公司」这种最长停留，
        # 反而把等红灯、取快递这类短暂停顿识别成常去地点。
        from .footprint_dwell import iter_stays
        stays = iter_stays(conn, user, start, "", min_minutes, radius_m)
        if not stays:
            return {"success": True, "places": 0, "scanned": 0, "stays": 0}

        # 聚合格子跟随半径：一次停留基本落 1 格
        try:
            grid_v = float(grid or 0) or (float(radius_m) / 111320.0)
        except (TypeError, ValueError):
            grid_v = float(radius_m) / 111320.0
        grid_v = min(max(grid_v, 0.00005), 0.05)

        visits: dict[tuple, list] = defaultdict(list)
        for st in stays:
            gx = round(float(st["lon"]) / grid_v)
            gy = round(float(st["lat"]) / grid_v)
            visits[(st["user"], gx, gy)].append(st)

        total = 0
        # 精确到微秒：同一秒内连续 rebuild（换档位试效果）时，
        # 用秒级时间戳会让「本次写入」和「上次写入」相等 → 清理删不掉旧记录
        run_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
        for (u, gx, gy), items in visits.items():
            if len(items) < max(1, int(min_visits)):
                continue
            total_min = sum(int(x["minutes"]) for x in items)
            lon = round(gx * grid_v, 6)
            lat = round(gy * grid_v, 6)
            gkey = f"{gx}:{gy}"
            first_seen = min(str(x["start_time"]) for x in items)
            last_seen = max(str(x["end_time"]) for x in items)
            conn.execute(
                f"INSERT INTO {PLACES_TABLE} "
                "(user, name, type, lon, lat, grid_key, radius_m, visits, "
                " total_minutes, first_seen, last_seen, updated_at) "
                "VALUES (?, '', 'other', ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user, grid_key) DO UPDATE SET "
                "lon = excluded.lon, lat = excluded.lat, radius_m = excluded.radius_m, "
                "visits = excluded.visits, total_minutes = excluded.total_minutes, "
                "first_seen = excluded.first_seen, last_seen = excluded.last_seen, "
                "updated_at = excluded.updated_at",
                (u, lon, lat, gkey, float(radius_m), len(items),
                 total_min, first_seen, last_seen, run_at),
            )
            total += 1
        conn.commit()

        # 3) 清理「本次没扫到」的旧格子（手动命名只在同名格子更新，不受影响）
        if user:
            conn.execute(
                f"DELETE FROM {PLACES_TABLE} WHERE user = ? AND updated_at < ?",
                (user, run_at),
            )
        else:
            conn.execute(
                f"DELETE FROM {PLACES_TABLE} WHERE updated_at < ?", (run_at,)
            )
        conn.commit()
        return {"success": True, "places": total,
                "scanned": len(stays), "stays": len(stays)}
    finally:
        conn.close()
