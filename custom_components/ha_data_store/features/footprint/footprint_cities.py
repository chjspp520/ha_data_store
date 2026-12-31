"""到访城市汇总（足迹 + 通讯 + 账单）。

为什么单独一个模块
------------------
`footprint_dwell.visited_cities` 要把**全部**足迹点读出来做停留聚类（本机实测
31 万点 ≈ 3.8 秒），既不能放进 HTTP 接口现算，也不能按"日"重算 ——
断档停留（在家/公司不记录的那段）必须看到跨天的前后点才补得出来。
所以这里做**物化**：

    footprint_city_daily     日 × 城：点个数 / 距离（由 footprint._recalc_day 顺手写）
    footprint_city_summary   用户 × 城：点 / 距离 / 停留分钟 / visits / 天数 / 首末

`cities_summary()` 只读 summary（毫秒级）+ 现算通讯（attr_comm_records 十万行、
几十毫秒），把两类数据**以城市为主键**合并成一个返回：

    { "city": "西安市",
      "footprint": { point_count, distance_km, visits, total_minutes, total_hours, days, first_date, last_date },
      "comm": { "visit": {...}, "party": {...} },     # 发生地 / 号码归属地
      "kinds": { "footprint": true, "visit": true, "party": false } }

口径
----
· 足迹距离：**只累加同一城市内、相邻两点间隔 ≤ 300s** 的位移（与 `_recalc_day`
  的 `distance_m` 同规则）；跨城跳变段谁也不归 —— 所以"各城市之和 < 全天总里程"是正常的。
· 足迹时长：`iter_stays` 的停留分钟（含断档补全），与 `visited_cities` 同一口径。
· 通讯：`location` = 这条记录的发生地（到访语义）；`party_place` = 对方号码归属地
  （联系语义，**不参与地图着色**，只给气泡用）。
· `location` 只有约 50% 有值、`party_place` 约 29%，所以返回里带 `coverage`。
· 城市名统一归一成边界文件（`data/china_city.json`）里的全名：直辖市补「市」、
  自治州补全称、旧名映射；省名（山东/河南…）不归一，计入 `unmatched_cities`。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import time
from typing import Any

from ...core.utils.logger import get_logger

_LOGGER = logging.getLogger(__name__)


def _log(level: str, msg: str, *args) -> None:
    """优先写集成本地日志（日志查看页可见），本地 logger 不可用时回退 HA 日志。"""
    lg = get_logger()
    if lg is not None:
        try:
            getattr(lg, level, lg.info)(msg, *args)
            return
        except Exception:  # noqa: BLE001
            pass
    try:
        getattr(_LOGGER, level, _LOGGER.info)(msg, *args)
    except Exception:  # noqa: BLE001
        pass

from ...const import (
    TABLE_FOOTPRINT_POINTS,
    TABLE_ATTR_TYPE_DEFS,
)

CDAY = "footprint_city_daily"
# 跨夜合并阈值：相邻两天同城、今天的首个点距昨天末点不超过这么久 → 算同一次到访
_MERGE_GAP_SEC = 12 * 3600
_MAX_BLOCKS = 10
CSUM = "footprint_city_summary"

# 城市名 → 边界文件里的全名（只放**确认过**的映射，宁缺勿错）
CITY_ALIAS = {
    "北京": "北京市",
    "上海": "上海市",
    "天津": "天津市",
    "重庆": "重庆市",
    "延边": "延边朝鲜族自治州",
    "恩施": "恩施土家族苗族自治州",
    "湘西": "湘西土家族苗族自治州",
    "商州": "商洛市",          # 商州是商洛市的老地名（运营商详单里常见）
}

# 省级简称：出现在"城市"字段里是脏数据，不归一、直接计入 unmatched
PROVINCE_SHORT = {
    "河北", "山西", "辽宁", "黑龙江", "江苏", "浙江", "安徽", "福建", "江西",
    "山东", "河南", "湖北", "湖南", "广东", "海南", "四川", "贵州", "云南",
    "陕西", "甘肃", "青海", "台湾", "内蒙古", "广西", "西藏", "宁夏", "新疆",
    "香港", "澳门",
}

_GEO_NAMES: set[str] | None = None
_CITY_CENTERS: dict[str, list[float]] | None = None


# --------------------------------------------------------------------------- #
#  基础工具                                                                    #
# --------------------------------------------------------------------------- #
def _db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _now_str() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _migrate_city_daily(conn: sqlite3.Connection) -> None:
    """把老版 `footprint_city_daily` 升级到含区县/分方式里程的新结构（幂等）。

    ⚠️ SQLite **不能 ALTER 主键**，所以结构变了必须**重建表**：
       新建 → 拷贝（老的按 city 聚合的数据落到 district='' ）→ 删旧 → 改名。
    拷贝过来的历史行只有市级粒度；区县粒度由 `_recalc_day` 回填补齐。

    判定"需要迁移"：缺列 或 主键不含 district。
    """
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({CDAY})")}
    need_cols = [
        "district", "distance_walk_m", "distance_car_m",
        "distance_subway_m", "distance_other_m", "distance_gap_m",
    ]
    missing = [c for c in need_cols if c not in cols]
    # 主键列（PRAGMA table_info 的 pk 序号）
    pk_cols = []
    for r in conn.execute(f"PRAGMA table_info({CDAY})"):
        if r[5]:
            pk_cols.append((r[5], r[1]))
    pk_cols = [name for _, name in sorted(pk_cols)]
    pk_ok = pk_cols == ["user", "date", "city", "district"]

    if not missing and pk_ok:
        return

    _log("info", "[footprint] 升级城市日表结构：加区县 + 分方式里程（district=%r）", missing)
    tmp = f"{CDAY}_new"
    try:
        conn.execute(f"DROP TABLE IF EXISTS {tmp}")
        conn.execute(
            f"""
            CREATE TABLE {tmp} (
                user        TEXT    NOT NULL,
                date        TEXT    NOT NULL,
                city        TEXT    NOT NULL,
                province    TEXT    NOT NULL DEFAULT '',
                district    TEXT    NOT NULL DEFAULT '',
                point_count INTEGER NOT NULL DEFAULT 0,
                distance_m  REAL    NOT NULL DEFAULT 0,
                distance_walk_m   REAL NOT NULL DEFAULT 0,
                distance_car_m    REAL NOT NULL DEFAULT 0,
                distance_subway_m REAL NOT NULL DEFAULT 0,
                distance_other_m  REAL NOT NULL DEFAULT 0,
                distance_gap_m    REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (user, date, city, district)
            )
            """
        )
        # 老表 → 新表：分方式列（若老表没有）按 0 处理
        have = {c for c in cols}
        def _col(name: str) -> str:
            return name if name in have else "0"
        conn.execute(
            f"""
            INSERT OR REPLACE INTO {tmp}
                (user, date, city, province, district, point_count, distance_m,
                 distance_walk_m, distance_car_m, distance_subway_m, distance_other_m, distance_gap_m)
            SELECT user, date, city, province, '', point_count, distance_m,
                   {_col('distance_walk_m')}, {_col('distance_car_m')},
                   {_col('distance_subway_m')}, {_col('distance_other_m')},
                   {_col('distance_gap_m')}
            FROM {CDAY}
            """
        )
        conn.execute(f"DROP TABLE {CDAY}")
        conn.execute(f"ALTER TABLE {tmp} RENAME TO {CDAY}")
        conn.execute(f"CREATE INDEX IF NOT EXISTS ix_fp_cday_city ON {CDAY} (city)")
        conn.execute(f"CREATE INDEX IF NOT EXISTS ix_fp_cday_district ON {CDAY} (district)")
        conn.execute(f"CREATE INDEX IF NOT EXISTS ix_fp_cday_date ON {CDAY} (user, date)")
        conn.commit()
        _log("info", "[footprint] 城市日表结构升级完成")
    except sqlite3.Error as exc:
        _log("warning", "[footprint] 城市日表结构升级失败（保留原表）: %s", exc)
        try:
            conn.execute(f"DROP TABLE IF EXISTS {tmp}")
        except sqlite3.Error:
            pass


def ensure_city_tables(conn: sqlite3.Connection) -> None:
    """建两张城市表（幂等；`ensure_footprint_tables` 会调它）。

    `footprint_city_daily` 现含**区县**与**分交通方式里程**（v7.3）：
      · 原：日 × 城（点/距离）→ 只能回答"某天去过哪些市、各多少公里"
      · 现：日 × 城 × 区县 → 任意粒度（年/月/日）× 任意地点层级（省/市/县）
        都能直接 GROUP BY 得到，不必回表扫原始点。
      · 分方式里程与 `footprint_daily` 同口径（walk/car/subway/other/gap），
        这样"某市/某县开车多少公里"也不用再算。
    """
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {CDAY} (
            user        TEXT    NOT NULL,
            date        TEXT    NOT NULL,
            city        TEXT    NOT NULL,
            province    TEXT    NOT NULL DEFAULT '',
            district    TEXT    NOT NULL DEFAULT '',
            point_count INTEGER NOT NULL DEFAULT 0,
            distance_m  REAL    NOT NULL DEFAULT 0,
            distance_walk_m   REAL NOT NULL DEFAULT 0,
            distance_car_m    REAL NOT NULL DEFAULT 0,
            distance_subway_m REAL NOT NULL DEFAULT 0,
            distance_other_m  REAL NOT NULL DEFAULT 0,
            distance_gap_m    REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (user, date, city, district)
        )
        """
    )
    # 先迁移老表结构，再建索引（老库此时还没有 district 列）
    _migrate_city_daily(conn)
    conn.execute(f"CREATE INDEX IF NOT EXISTS ix_fp_cday_city ON {CDAY} (city)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS ix_fp_cday_district ON {CDAY} (district)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS ix_fp_cday_date ON {CDAY} (user, date)")
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {CSUM} (
            user          TEXT    NOT NULL,
            city          TEXT    NOT NULL,
            province      TEXT    NOT NULL DEFAULT '',
            point_count   INTEGER NOT NULL DEFAULT 0,
            distance_m    REAL    NOT NULL DEFAULT 0,
            stay_minutes  INTEGER NOT NULL DEFAULT 0,   -- 旧口径（停留段），已停用
            visits        INTEGER NOT NULL DEFAULT 0,   -- 旧口径（停留段数），已停用
            days          INTEGER NOT NULL DEFAULT 0,
            first_date    TEXT    NOT NULL DEFAULT '',
            last_date     TEXT    NOT NULL DEFAULT '',
            src_max_ts    INTEGER NOT NULL DEFAULT 0,
            updated_at    TEXT    NOT NULL DEFAULT '',
            visit_minutes INTEGER NOT NULL DEFAULT 0,   -- 新口径：各次到访跨度累加
            visit_count   INTEGER NOT NULL DEFAULT 0,   -- 新口径：到访次数（块数）
            point_days    INTEGER NOT NULL DEFAULT 0,   -- 有该城轨迹点的日期数
            blocks_json   TEXT    NOT NULL DEFAULT '',  -- 到访块明细：top（最久）/ recent（最近）
            districts_json TEXT   NOT NULL DEFAULT '',  -- 区县明细（level=district 用）
            PRIMARY KEY (user, city)
        )
        """
    )
    # 老库补列（CREATE IF NOT EXISTS 对已存在的表不会加新列）
    have = {r[1] for r in conn.execute(f'PRAGMA table_info("{CSUM}")')}
    for col, ddl in (
        ("visit_minutes", "INTEGER NOT NULL DEFAULT 0"),
        ("visit_count", "INTEGER NOT NULL DEFAULT 0"),
        ("point_days", "INTEGER NOT NULL DEFAULT 0"),
        ("blocks_json", "TEXT NOT NULL DEFAULT ''"),
        ("districts_json", "TEXT NOT NULL DEFAULT ''"),
    ):
        if col not in have:
            conn.execute(f"ALTER TABLE {CSUM} ADD COLUMN {col} {ddl}")


def _geo_names() -> set[str]:
    """边界文件里的城市全名（只加载一次，1.4MB）。"""
    global _GEO_NAMES
    if _GEO_NAMES is not None:
        return _GEO_NAMES
    # 拆分后本文件在 features/footprint/ 下，打包资源仍在集成根目录 data/：向上 3 层
    root_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    path = os.path.join(root_dir, "data", "china_city.json")
    names: set[str] = set()
    try:
        with open(path, encoding="utf-8") as fp:
            data = json.load(fp)
        for feat in (data.get("features") or []):
            nm = str((feat.get("properties") or {}).get("name") or "").strip()
            if nm:
                names.add(nm)
    except Exception:
        names = set()
    _GEO_NAMES = names
    return names


def norm_city(raw: Any) -> tuple[str, bool]:
    """城市名归一 → `(全名, 是否匹配到边界文件)`。"""
    s = re.sub(r"\s+", "", str(raw or ""))
    if not s:
        return "", False
    s = CITY_ALIAS.get(s, s)
    names = _geo_names()
    if not names:
        return s, True                    # 没有边界文件 → 不判匹配
    if s in names:
        return s, True
    for suffix in ("市", "地区", "盟", "自治州", "州"):
        if s + suffix in names:
            return s + suffix, True
    return s, False


def _city_centers() -> dict[str, list[float]]:
    """城市中心点（`data/city_coordinates.json`，key 是**简称**：北京 / 西安 / 商洛）。

    用途：直辖市与港澳**不在** `china_city.json` 的 363 个多边形里，
    但通讯/足迹都可能落到这些城市；前端可以用这个坐标画一个圆点代替多边形。
    """
    global _CITY_CENTERS
    if _CITY_CENTERS is not None:
        return _CITY_CENTERS
    root_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    path = os.path.join(root_dir, "data", "city_coordinates.json")
    out: dict[str, list[float]] = {}
    try:
        with open(path, encoding="utf-8") as fp:
            data = json.load(fp) or {}
        raw = data.get("coordinates") if isinstance(data, dict) else None
        if isinstance(raw, dict):
            for key, val in raw.items():
                if isinstance(val, (list, tuple)) and len(val) >= 2:
                    out[str(key)] = [float(val[0]), float(val[1])]
    except Exception:
        out = {}
    _CITY_CENTERS = out
    return out


def center_of(name: str) -> list[float] | None:
    """按城市全名找中心点：全名 → 去后缀 → 别名（都找不到返回 None）。"""
    s = str(name or "").strip()
    if not s:
        return None
    centers = _city_centers()
    if not centers:
        return None
    if s in centers:
        return centers[s]
    for suffix in ("特别行政区", "自治区", "自治州", "地区", "盟", "市", "州"):
        if s.endswith(suffix) and s[:-len(suffix)] in centers:
            return centers[s[:-len(suffix)]]
    return None


def _comm_table(conn: sqlite3.Connection) -> str:
    """通讯记录表名（`attr_<type_name>`，按 `attr_type_defs.mode='comm'` 探测）。"""
    try:
        rows = conn.execute(
            f"SELECT type_name FROM {TABLE_ATTR_TYPE_DEFS} WHERE mode = 'comm' "
            f"ORDER BY type_name"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    for row in rows:
        tn = str(row[0] or "").strip()
        if not tn:
            continue
        tbl = f"attr_{tn}"
        try:
            conn.execute(f"SELECT 1 FROM {tbl} LIMIT 1")
            return tbl
        except sqlite3.Error:
            continue
    try:
        conn.execute("SELECT 1 FROM attr_comm_records LIMIT 1")
        return "attr_comm_records"
    except sqlite3.Error:
        return ""


# --------------------------------------------------------------------------- #
#  物化：用户 × 城市                                                           #
# --------------------------------------------------------------------------- #
def _city_blocks(conn: sqlite3.Connection, user: str) -> tuple[dict[str, dict], dict[tuple[str, str], dict]]:
    """按「日」切段、再跨夜合并，得到每个城市 / 每个区县的「到访块」。

    口径（与用户确认过的）：
      · 基础粒度 = **自然日**：某天在某城的第一个点 → 最后一个点；
      · **跨夜合并**：相邻两天同城、且今天的首个点距昨天末点 ≤ 12 小时 ⇒ 视为同一次到访，
        块时长 = 首日首点 → 末日末点（夜里那几小时自然含在内）；
      · 块时长 = round((end - start) / 60) 分钟；**天数 = ceil(分钟 / 1440)**（进一法）。

    返回 `(city_out, district_out)`：
      · `city_out`: `{原始城市名: {province, days, blocks:[...]}}`
      · `district_out`: `{(原始城市名, 区县): {province, days, blocks:[...]}}`
        （区县为空的点不参与区县块；城市块的统计口径不受影响）
    """
    per: dict[tuple[str, str], list] = {}
    per_d: dict[tuple[str, str, str], list] = {}
    for row in conn.execute(
        f"SELECT city, district, province, date, ts, datetime FROM {TABLE_FOOTPRINT_POINTS} "
        f"WHERE user = ? AND city != '' AND date != '' ORDER BY ts",
        (user,),
    ):
        c = str(row["city"] or "").strip()
        if not c:
            continue
        d = str(row["date"] or "").strip()
        if not d:
            continue
        ts = int(row["ts"] or 0)
        dt = str(row["datetime"] or "")
        prov = str(row["province"] or "")
        key = (d, c)
        a = per.get(key)
        if a is None:
            # [first_ts, last_ts, first_dt, last_dt, n, province]
            per[key] = [ts, ts, dt, dt, 1, prov]
        else:
            a[1] = ts
            a[3] = dt
            a[4] += 1
            if not a[5]:
                a[5] = prov
        dist_name = str(row["district"] or "").strip()
        if dist_name:
            kd = (d, c, dist_name)
            ad = per_d.get(kd)
            if ad is None:
                per_d[kd] = [ts, ts, dt, dt, 1, prov]
            else:
                ad[1] = ts
                ad[3] = dt
                ad[4] += 1
                if not ad[5]:
                    ad[5] = prov

    def _merge(per_day: dict, group_key) -> dict:
        by: dict = {}
        for key, v in per_day.items():
            gk = group_key(key)
            by.setdefault(gk, []).append((key[0], v[0], v[1], v[2], v[3], v[4], v[5]))
        out: dict = {}
        for gk, lst in by.items():
            lst.sort(key=lambda x: x[0])          # 按日期升序
            blocks = []
            s_ts = e_ts = None
            s_dt = e_dt = ""
            for d, a, b, adt, bdt, _n, _prov in lst:
                if s_ts is None:
                    s_ts, e_ts, s_dt, e_dt = a, b, adt, bdt
                elif a - e_ts <= _MERGE_GAP_SEC:
                    e_ts, e_dt = b, bdt       # 同一次到访的后续天
                else:
                    blocks.append((s_ts, e_ts, s_dt, e_dt))
                    s_ts, e_ts, s_dt, e_dt = a, b, adt, bdt
            if s_ts is not None:
                blocks.append((s_ts, e_ts, s_dt, e_dt))

            items = []
            for a, b, adt, bdt in blocks:
                minutes = max(0, int(round((b - a) / 60)))
                items.append({
                    "start": adt, "end": bdt,
                    "minutes": minutes,
                    "days": int(math.ceil(minutes / 1440)) if minutes > 0 else 0,
                    "_ts": a,
                })
            out[gk] = {
                "province": lst[0][6] if lst else "",
                "days": len(lst),                 # 有该城/区县轨迹点的日期数
                "blocks": items,
            }
        return out

    return _merge(per, lambda k: k[1]), _merge(per_d, lambda k: (k[1], k[2]))


def _pick_blocks(blocks: list[dict], mode: str, limit: int) -> tuple[list, list]:
    """按时长 / 时间两种排序各取前 N 个（去掉内部字段）。"""
    clean = lambda arr: [
        {"start": b["start"], "end": b["end"], "minutes": b["minutes"], "days": b["days"]}
        for b in arr
    ]
    if mode in ("top", "both"):
        top = clean(sorted(blocks, key=lambda b: (-int(b.get("minutes") or 0),
                                                  str(b.get("start") or "")))[:limit])
    else:
        top = []
    if mode in ("recent", "both"):
        recent = clean(sorted(blocks, key=lambda b: str(b.get("start") or ""),
                              reverse=True)[:limit])
    else:
        recent = []
    return top, recent


def refresh_city_summary(db_path: str, user: str = "") -> dict[str, Any]:
    """重算 `footprint_city_summary`（用户级全量；只在"数据变了"或手动重建时调）。

    足迹时长：**按日切段 + 跨夜合并（≤12h）的到场跨度累加**（`_city_blocks`），
      不再用 `iter_stays` 的停留段口径 —— 那种把 3000 多个"没写点的空档"拼起来，
      既慢（2~4s）又不直观；现在只扫一遍点，毫秒级。
    点数 / 距离 / 首末日期：`footprint_city_daily`（由 `_recalc_day` 顺手写）。
    """
    started = time.monotonic()
    conn = _db(db_path)
    try:
        ensure_city_tables(conn)
        users = [user] if user else [
            str(r[0]) for r in conn.execute(
                f"SELECT DISTINCT user FROM {TABLE_FOOTPRINT_POINTS}"
            ).fetchall() if str(r[0] or "").strip()
        ]
        total = 0
        for u in users:
            # ① 日表：点数 / 距离 / 首末日期（同一查询同时聚合到「城」与「城×区县」）
            agg: dict[str, dict] = {}
            dist_agg: dict[tuple[str, str], dict] = {}

            def _blank_block_fields() -> dict:
                return {
                    "province": "", "point_count": 0, "distance_m": 0.0,
                    "first_date": "", "last_date": "",
                    "visit_minutes": 0, "visit_count": 0, "point_days": 0,
                    "blocks": [],
                }

            for row in conn.execute(
                f"SELECT city, province, district, SUM(point_count) AS pts, "
                f"SUM(distance_m) AS dist, MIN(date) AS first_date, MAX(date) AS last_date "
                f"FROM {CDAY} WHERE user = ? AND city != '' GROUP BY city, district",
                (u,),
            ):
                nm, _ok = norm_city(row["city"])
                if not nm:
                    continue
                prov = str(row["province"] or "")
                pts = int(row["pts"] or 0)
                dist = float(row["dist"] or 0)
                fd = str(row["first_date"] or "")
                ld = str(row["last_date"] or "")

                cur = agg.setdefault(nm, _blank_block_fields())
                if not cur["province"] and prov:
                    cur["province"] = prov
                cur["point_count"] += pts
                cur["distance_m"] += dist
                if fd and (not cur["first_date"] or fd < cur["first_date"]):
                    cur["first_date"] = fd
                if ld and ld > cur["last_date"]:
                    cur["last_date"] = ld

                dist_name = str(row["district"] or "").strip()
                if dist_name:
                    dcur = dist_agg.setdefault((nm, dist_name), _blank_block_fields())
                    if not dcur["province"] and prov:
                        dcur["province"] = prov
                    dcur["point_count"] += pts
                    dcur["distance_m"] += dist
                    if fd and (not dcur["first_date"] or fd < dcur["first_date"]):
                        dcur["first_date"] = fd
                    if ld and ld > dcur["last_date"]:
                        dcur["last_date"] = ld

            # ② 到访块：按日切 + 跨夜合并（城 / 区县同一遍扫描）
            city_blk, dist_blk = _city_blocks(conn, u)
            for raw, info in (city_blk or {}).items():
                nm, _ok = norm_city(raw)
                if not nm:
                    continue
                cur = agg.setdefault(nm, _blank_block_fields())
                if not cur["province"]:
                    cur["province"] = str(info.get("province") or "")
                cur["point_days"] += int(info.get("days") or 0)
                blocks = info.get("blocks") or []
                cur["visit_count"] += len(blocks)
                cur["visit_minutes"] += sum(int(b.get("minutes") or 0) for b in blocks)
                cur["blocks"].extend(blocks)

            for (raw, dist_name), info in (dist_blk or {}).items():
                nm, _ok = norm_city(raw)
                if not nm or not dist_name:
                    continue
                dcur = dist_agg.setdefault((nm, dist_name), _blank_block_fields())
                if not dcur["province"]:
                    dcur["province"] = str(info.get("province") or "")
                dcur["point_days"] += int(info.get("days") or 0)
                blocks = info.get("blocks") or []
                dcur["visit_count"] += len(blocks)
                dcur["visit_minutes"] += sum(int(b.get("minutes") or 0) for b in blocks)
                dcur["blocks"].extend(blocks)

            districts_by_city: dict[str, list] = {}
            for (nm, dist_name), dit in dist_agg.items():
                blocks_clean = [
                    {"start": b.get("start"), "end": b.get("end"),
                     "minutes": int(b.get("minutes") or 0),
                     "days": int(b.get("days") or 0)}
                    for b in (dit.get("blocks") or []) if b.get("start")
                ]
                districts_by_city.setdefault(nm, []).append({
                    "district": dist_name,
                    "province": str(dit.get("province") or ""),
                    "point_count": int(dit.get("point_count") or 0),
                    "distance_m": round(float(dit.get("distance_m") or 0), 3),
                    "visit_minutes": int(dit.get("visit_minutes") or 0),
                    "visit_count": int(dit.get("visit_count") or 0),
                    "point_days": int(dit.get("point_days") or 0),
                    "first_date": str(dit.get("first_date") or ""),
                    "last_date": str(dit.get("last_date") or ""),
                    "blocks": blocks_clean,
                })
            for lst in districts_by_city.values():
                lst.sort(key=lambda x: (-int(x.get("visit_minutes") or 0),
                                        str(x.get("district") or "")))

            max_ts = int((conn.execute(
                f"SELECT COALESCE(MAX(ts), 0) FROM {TABLE_FOOTPRINT_POINTS} WHERE user = ?",
                (u,),
            ).fetchone() or [0])[0] or 0)
            now = _now_str()

            conn.execute(f"DELETE FROM {CSUM} WHERE user = ?", (u,))
            rows = []
            for nm, it in agg.items():
                top, recent = _pick_blocks(it.get("blocks") or [], "both", _MAX_BLOCKS)
                rows.append((
                    u, nm, str(it.get("province") or ""),
                    int(it.get("point_count") or 0), round(float(it.get("distance_m") or 0), 3),
                    0, 0,                                    # 旧口径（stay_minutes / visits）停用
                    int(it.get("point_days") or 0),
                    str(it.get("first_date") or ""), str(it.get("last_date") or ""),
                    max_ts, now,
                    int(it.get("visit_minutes") or 0), int(it.get("visit_count") or 0),
                    int(it.get("point_days") or 0),
                    json.dumps({"top": top, "recent": recent}, ensure_ascii=False),
                    json.dumps(districts_by_city.get(nm, []), ensure_ascii=False),
                ))
            if rows:
                conn.executemany(
                    f"INSERT OR REPLACE INTO {CSUM} (user, city, province, point_count, "
                    f"distance_m, stay_minutes, visits, days, first_date, last_date, "
                    f"src_max_ts, updated_at, visit_minutes, visit_count, point_days, "
                    f"blocks_json, districts_json) "
                    f"VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    rows,
                )
                total += len(rows)
        conn.commit()
        _log(
            "info",
            "[footprint] 城市汇总重算 user=%s users=%d cities=%d cost=%.2fs",
            user or "all", len(users), total, time.monotonic() - started,
        )
        return {"success": True, "users": len(users), "cities": total, "updated_at": _now_str()}
    except Exception as exc:  # noqa: BLE001
        _log("error", "[footprint] 城市汇总重算失败 user=%s: %s", user or "all", exc)
        raise
    finally:
        conn.close()


def _summary_is_stale(conn: sqlite3.Connection, user: str = "") -> bool:
    """summary 是否落后于点表（逐用户比 `MAX(ts)`；user 为空时检查所有用户）。"""
    try:
        users = [user] if user else [
            str(r[0]) for r in conn.execute(
                f"SELECT DISTINCT user FROM {TABLE_FOOTPRINT_POINTS}"
            ).fetchall() if str(r[0] or "").strip()
        ]
        for u in users:
            row = conn.execute(
                f"SELECT MAX(src_max_ts) AS m FROM {CSUM} WHERE user = ?", (u,)
            ).fetchone()
            have = int((row[0] if row else 0) or 0)
            pts = int((conn.execute(
                f"SELECT COALESCE(MAX(ts), 0) FROM {TABLE_FOOTPRINT_POINTS} WHERE user = ?",
                (u,),
            ).fetchone() or [0])[0] or 0)
            if have < pts:
                return True
        return False
    except sqlite3.Error:
        return True


def _summary_missing_districts(conn: sqlite3.Connection, user: str = "") -> bool:
    """summary 是否缺少区县明细（旧库补 `districts_json` 列后首次使用）。"""
    try:
        sql = f"SELECT 1 FROM {CSUM} WHERE COALESCE(districts_json, '') = ''"
        params: tuple = ()
        if user:
            sql += " AND user = ?"
            params = (user,)
        return conn.execute(sql + " LIMIT 1", params).fetchone() is not None
    except sqlite3.Error:
        return True


# --------------------------------------------------------------------------- #
#  读取：足迹 + 通讯 + 账单合并                                                #
# --------------------------------------------------------------------------- #
def _comm_agg(conn: sqlite3.Connection, tbl: str, field: str,
              unmatched: set[str], by_district: bool = False) -> dict[Any, dict]:
    """按 `location` / `party_place` 聚合通讯；对不上边界文件的城市名进 `unmatched`。

    `by_district=True` 时按 `(城市, district)` 聚合（只用发生地 `location`；
    归属地 `party_place` 没有对应区县，不参与区县拆分）。
    """
    if not tbl or not field:
        return {}
    if by_district:
        try:
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})")}
        except sqlite3.Error:
            return {}
        if "district" not in cols:
            return {}
    out: dict[Any, dict] = {}
    select_extra = ", district" if by_district else ""
    where_extra = " AND COALESCE(district, '') != ''" if by_district else ""
    group_by = f"{field}, district" if by_district else field
    sql = (
        f"SELECT {field} AS city{select_extra}, COUNT(*) AS n, "
        "MIN(substr(time, 1, 10)) AS f, MAX(substr(time, 1, 10)) AS l, "
        "COUNT(DISTINCT substr(time, 1, 10)) AS days, "
        "SUM(CASE WHEN channel = '语音' THEN 1 ELSE 0 END) AS voice, "
        "SUM(CASE WHEN channel = '语音' THEN CAST(COALESCE(duration, 0) AS REAL) ELSE 0 END) AS voice_sec, "
        # 方向：语音 呼叫=发 / 接听=收（呼转等其它不计入两者）；短信/微信按 msg_type
        "SUM(CASE WHEN channel = '语音' AND msg_type = '呼叫' THEN 1 ELSE 0 END) AS voice_out, "
        "SUM(CASE WHEN channel = '语音' AND msg_type = '接听' THEN 1 ELSE 0 END) AS voice_in, "
        "SUM(CASE WHEN channel = '短信' THEN 1 ELSE 0 END) AS sms, "
        "SUM(CASE WHEN channel = '短信' AND msg_type = '发送' THEN 1 ELSE 0 END) AS sms_out, "
        "SUM(CASE WHEN channel = '短信' AND msg_type = '接收' THEN 1 ELSE 0 END) AS sms_in, "
        "SUM(CASE WHEN channel = '微信' THEN 1 ELSE 0 END) AS wechat, "
        "SUM(CASE WHEN channel = '微信' AND msg_type = '发送' THEN 1 ELSE 0 END) AS wx_out, "
        "SUM(CASE WHEN channel = '微信' AND msg_type = '接收' THEN 1 ELSE 0 END) AS wx_in, "
        "SUM(CAST(COALESCE(traffic_usage, 0) AS REAL)) AS traffic_mb, "
        "SUM(CASE WHEN channel = '流量' THEN 1 ELSE 0 END) AS sessions "
        f"FROM {tbl} WHERE COALESCE({field}, '') != ''{where_extra} GROUP BY {group_by}"
    )
    try:
        for row in conn.execute(sql):
            nm, ok = norm_city(row["city"])
            if not nm or nm in PROVINCE_SHORT:
                if nm:
                    unmatched.add(nm)
                continue
            if not ok and center_of(nm) is None:
                unmatched.add(nm)
            key: Any = nm
            if by_district:
                district = str(row["district"] or "").strip()
                if not district:
                    continue
                key = (nm, district)
            cur = out.setdefault(key, {
                "count": 0, "days": 0,
                "first_date": "", "last_date": "",
                "voice": {"count": 0, "minutes": 0, "out": 0, "in": 0},
                "sms": {"count": 0, "out": 0, "in": 0},
                "wechat": {"count": 0, "out": 0, "in": 0},
                "traffic": {"mb": 0.0, "sessions": 0},
            })
            cur["count"] += int(row["n"] or 0)
            cur["days"] = max(cur["days"], int(row["days"] or 0))
            fd = str(row["f"] or "")
            ld = str(row["l"] or "")
            if fd and (not cur["first_date"] or fd < cur["first_date"]):
                cur["first_date"] = fd
            if ld > cur["last_date"]:
                cur["last_date"] = ld
            cur["voice"]["count"] += int(row["voice"] or 0)
            cur["voice"]["minutes"] += round(float(row["voice_sec"] or 0) / 60)
            cur["voice"]["out"] += int(row["voice_out"] or 0)
            cur["voice"]["in"] += int(row["voice_in"] or 0)
            cur["sms"]["count"] += int(row["sms"] or 0)
            cur["sms"]["out"] += int(row["sms_out"] or 0)
            cur["sms"]["in"] += int(row["sms_in"] or 0)
            cur["wechat"]["count"] += int(row["wechat"] or 0)
            cur["wechat"]["out"] += int(row["wx_out"] or 0)
            cur["wechat"]["in"] += int(row["wx_in"] or 0)
            cur["traffic"]["mb"] = round(cur["traffic"]["mb"] + float(row["traffic_mb"] or 0), 3)
            cur["traffic"]["sessions"] += int(row["sessions"] or 0)
    except sqlite3.Error:
        return out
    return out


def cities_summary(db_path: str, user: str = "", blocks: str = "top",
                   block_limit: int = _MAX_BLOCKS,
                   level: str = "city") -> dict[str, Any]:
    """到访城市汇总：足迹 + 通讯 + 账单（并集）。

    `blocks` 控制是否返回「到访块」明细：
      `top`（默认）= 待得最久的 N 次；`recent` = 最近 N 次；`both` = 两者；`none` = 不返回。
    `block_limit` 默认 10，上限 50。

    `level`：
      · `city`（默认）= 旧行为，以城市为主键；
      · `district` = 以「城市 × 区县」为主键，items 额外带 `district` 字段，
        三类指标按区县重新聚合（足迹取 `districts_json` 物化明细，通讯/账单现算）。
        默认 `city` 时输出与旧版完全一致（向后兼容）。

    summary 落后于点表时**先重算一次**（现在只是扫一遍点，毫秒级）。
    """
    _blocks_mode = str(blocks or "top").strip().lower()
    if _blocks_mode not in ("top", "recent", "both", "none"):
        _blocks_mode = "top"
    _level = str(level or "city").strip().lower()
    if _level not in ("city", "district"):
        _level = "city"
    _by_district = _level == "district"
    try:
        _blocks_limit = max(1, min(50, int(block_limit or _MAX_BLOCKS)))
    except (TypeError, ValueError):
        _blocks_limit = _MAX_BLOCKS

    conn = _db(db_path)
    try:
        ensure_city_tables(conn)
        need_refresh = _summary_is_stale(conn, user)
        if not need_refresh and _by_district and _summary_missing_districts(conn, user):
            need_refresh = True
        if need_refresh:
            try:
                refresh_city_summary(db_path, user)
            except Exception as exc:   # noqa: BLE001 - 物化失败也要能返回已有数据
                _log("warning", "[footprint] 城市汇总自动重算失败 user=%s: %s",
                     user or "all", exc)

        items: dict[str, dict] = {}
        dist_fp: dict[tuple[str, str], dict] = {}
        unmatched: set[str] = set()

        # ① 足迹（user 为空 = 所有用户按城市求和；days 取最大，首末日期取 min/max）
        sql = (f"SELECT city, province, point_count, distance_m, point_days, "
               f"visit_minutes, visit_count, blocks_json, districts_json, "
               f"first_date, last_date FROM {CSUM}")
        params: tuple = ()
        if user:
            sql += " WHERE user = ?"
            params = (user,)
        for row in conn.execute(sql, params):
            nm, ok = norm_city(row["city"])
            if not nm:
                continue
            if not ok and center_of(nm) is None:
                unmatched.add(nm)
            it = items.setdefault(nm, {"city": nm, "province": "", "footprint": None,
                                       "comm": {"visit": None, "party": None},
                                       "bill": None})
            fp = it["footprint"] or {
                "point_count": 0, "distance_km": 0.0,
                "visit_minutes": 0, "visit_hours": 0.0, "visit_days": 0,
                "visit_count": 0, "days": 0, "first_date": "", "last_date": "",
                "_blocks": [],
            }
            fp["point_count"] += int(row["point_count"] or 0)
            fp["distance_km"] = round(fp["distance_km"] + float(row["distance_m"] or 0) / 1000, 1)
            fp["visit_minutes"] += int(row["visit_minutes"] or 0)
            fp["visit_count"] += int(row["visit_count"] or 0)
            fp["days"] = max(fp["days"], int(row["point_days"] or 0))
            try:
                bj = json.loads(row["blocks_json"] or "{}")
            except Exception:
                bj = {}
            for b in (bj.get("top") or []) + (bj.get("recent") or []):
                if isinstance(b, dict) and b.get("start"):
                    fp["_blocks"].append(b)
            fd = str(row["first_date"] or "")
            ld = str(row["last_date"] or "")
            if fd and (not fp["first_date"] or fd < fp["first_date"]):
                fp["first_date"] = fd
            if ld > fp["last_date"]:
                fp["last_date"] = ld
            it["footprint"] = fp
            if not it["province"]:
                it["province"] = str(row["province"] or "")
            if _by_district:
                try:
                    dj = json.loads(row["districts_json"] or "[]")
                except Exception:
                    dj = []
                for drec in (dj if isinstance(dj, list) else []):
                    if not isinstance(drec, dict):
                        continue
                    dname = str(drec.get("district") or "").strip()
                    if not dname:
                        continue
                    key = (nm, dname)
                    dfp = dist_fp.get(key)
                    if dfp is None:
                        dfp = {
                            "province": str(drec.get("province") or ""),
                            "point_count": 0, "distance_km": 0.0,
                            "visit_minutes": 0, "visit_count": 0,
                            "days": 0, "first_date": "", "last_date": "",
                            "_blocks": [],
                        }
                        dist_fp[key] = dfp
                    dfp["point_count"] += int(drec.get("point_count") or 0)
                    dfp["distance_km"] = round(
                        dfp["distance_km"] + float(drec.get("distance_m") or 0) / 1000, 1)
                    dfp["visit_minutes"] += int(drec.get("visit_minutes") or 0)
                    dfp["visit_count"] += int(drec.get("visit_count") or 0)
                    dfp["days"] = max(dfp["days"], int(drec.get("point_days") or 0))
                    for b in (drec.get("blocks") or []):
                        if isinstance(b, dict) and b.get("start"):
                            dfp["_blocks"].append(b)
                    dfd = str(drec.get("first_date") or "")
                    dld = str(drec.get("last_date") or "")
                    if dfd and (not dfp["first_date"] or dfd < dfp["first_date"]):
                        dfp["first_date"] = dfd
                    if dld and dld > dfp["last_date"]:
                        dfp["last_date"] = dld
                    if not dfp["province"]:
                        dfp["province"] = str(row["province"] or "")

        # ② 通讯（发生地 / 归属地）
        tbl = _comm_table(conn)
        cov = {"total": 0, "visit": 0, "party": 0}
        if tbl:
            try:
                cov["total"] = int((conn.execute(
                    f"SELECT COUNT(*) FROM {tbl}").fetchone() or [0])[0] or 0)
                cov["visit"] = int((conn.execute(
                    f"SELECT COUNT(*) FROM {tbl} WHERE COALESCE(location, '') != ''"
                ).fetchone() or [0])[0] or 0)
                cov["party"] = int((conn.execute(
                    f"SELECT COUNT(*) FROM {tbl} WHERE COALESCE(party_place, '') != ''"
                ).fetchone() or [0])[0] or 0)
            except sqlite3.Error:
                pass
        for kind, field in (("visit", "location"), ("party", "party_place")):
            for nm, agg in (_comm_agg(conn, tbl, field, unmatched) or {}).items():
                # 省名（河南/山东…）不是城市：无法定位到城市面上，丢弃并记入 unmatched
                if nm in PROVINCE_SHORT:
                    unmatched.add(nm)
                    continue
                it = items.setdefault(nm, {"city": nm, "province": "",
                                           "footprint": None,
                                           "comm": {"visit": None, "party": None},
                                           "bill": None})
                it["comm"][kind] = agg
        dist_comm: dict[tuple[str, str], dict] = {}
        if _by_district and tbl:
            for key, agg in (_comm_agg(conn, tbl, "location", unmatched,
                                       by_district=True) or {}).items():
                if not isinstance(key, tuple) or len(key) != 2:
                    continue
                nm, district = str(key[0]), str(key[1]).strip()
                if not nm or not district:
                    continue
                dist_comm[(nm, district)] = {"visit": agg, "party": None}

        # ③ 账单（发生地）：personal_bills.city（回填时写入的市）
        #    · 只有回填过坐标的账单才有 city（当前约 18%），没有市的行不参与城市汇总；
        #    · 金额口径保持原样：expense=方向'支出'合计、income=方向'收入'合计
        #      （两者都含转账/提现，前端要"纯消费"再自行按 category 过滤）。
        bill_cov = {"total": 0, "with_city": 0}
        dist_bill: dict[tuple[str, str], dict] = {}
        try:
            bcols = {r[1] for r in conn.execute("PRAGMA table_info(personal_bills)")}
            if bcols:
                row = conn.execute(
                    "SELECT COUNT(*), SUM(CASE WHEN COALESCE(city, '') <> '' THEN 1 ELSE 0 END) "
                    "FROM personal_bills"
                ).fetchone()
                bill_cov["total"] = int((row[0] if row else 0) or 0)
                bill_cov["with_city"] = int((row[1] if row else 0) or 0)
            if "city" in bcols:
                sel_prov = "MAX(province) AS province" if "province" in bcols else "'' AS province"
                sql = (
                    "SELECT city AS city, " + sel_prov + ", COUNT(*) AS n, "
                    "MIN(substr(bill_time, 1, 10)) AS f, "
                    "MAX(substr(bill_time, 1, 10)) AS l, "
                    "COUNT(DISTINCT substr(bill_time, 1, 10)) AS days, "
                    "SUM(CASE WHEN direction = '收入' THEN COALESCE(amount, 0) ELSE 0 END) AS income, "
                    "SUM(CASE WHEN direction = '支出' THEN COALESCE(amount, 0) ELSE 0 END) AS expense "
                    "FROM personal_bills WHERE COALESCE(city, '') <> '' GROUP BY city"
                )
                for row in conn.execute(sql):
                    nm, ok = norm_city(row["city"])
                    if not nm or nm in PROVINCE_SHORT:
                        if nm:
                            unmatched.add(nm)
                        continue
                    if not ok and center_of(nm) is None:
                        unmatched.add(nm)
                    it = items.setdefault(nm, {"city": nm, "province": "",
                                               "footprint": None,
                                               "comm": {"visit": None, "party": None},
                                               "bill": None})
                    it["bill"] = {
                        "count": int(row["n"] or 0),
                        "expense": round(float(row["expense"] or 0), 2),
                        "income": round(float(row["income"] or 0), 2),
                        "days": int(row["days"] or 0),
                        "first_date": str(row["f"] or ""),
                        "last_date": str(row["l"] or ""),
                    }
                    if not it["province"]:
                        it["province"] = str(row["province"] or "")
            if _by_district and "city" in bcols and "location" in bcols:
                sql_d = (
                    "SELECT city AS city, location AS district, COUNT(*) AS n, "
                    "MIN(substr(bill_time, 1, 10)) AS f, "
                    "MAX(substr(bill_time, 1, 10)) AS l, "
                    "COUNT(DISTINCT substr(bill_time, 1, 10)) AS days, "
                    "SUM(CASE WHEN direction = '收入' THEN COALESCE(amount, 0) ELSE 0 END) AS income, "
                    "SUM(CASE WHEN direction = '支出' THEN COALESCE(amount, 0) ELSE 0 END) AS expense "
                    "FROM personal_bills WHERE COALESCE(city, '') <> '' "
                    "AND COALESCE(location, '') <> '' GROUP BY city, location"
                )
                for row in conn.execute(sql_d):
                    nm, ok = norm_city(row["city"])
                    if not nm or nm in PROVINCE_SHORT:
                        if nm:
                            unmatched.add(nm)
                        continue
                    if not ok and center_of(nm) is None:
                        unmatched.add(nm)
                    dname = str(row["district"] or "").strip()
                    if not dname:
                        continue
                    key = (nm, dname)
                    cur_b = dist_bill.get(key)
                    if cur_b is None:
                        cur_b = {
                            "count": 0, "expense": 0.0, "income": 0.0,
                            "days": 0, "first_date": "", "last_date": "",
                        }
                        dist_bill[key] = cur_b
                    cur_b["count"] += int(row["n"] or 0)
                    cur_b["expense"] = round(cur_b["expense"] + float(row["expense"] or 0), 2)
                    cur_b["income"] = round(cur_b["income"] + float(row["income"] or 0), 2)
                    cur_b["days"] = max(cur_b["days"], int(row["days"] or 0))
                    fd_b = str(row["f"] or "")
                    ld_b = str(row["l"] or "")
                    if fd_b and (not cur_b["first_date"] or fd_b < cur_b["first_date"]):
                        cur_b["first_date"] = fd_b
                    if ld_b > cur_b["last_date"]:
                        cur_b["last_date"] = ld_b
        except sqlite3.Error:
            pass

        out_items = []
        if _by_district:
            dist_keys = set(dist_fp) | set(dist_comm) | set(dist_bill)
            for key in dist_keys:
                nm, district = key
                dfp = dist_fp.get(key)
                cm = dist_comm.get(key) or {"visit": None, "party": None}
                bl = dist_bill.get(key)
                fp = None
                if dfp:
                    fp = {
                        "point_count": int(dfp.get("point_count") or 0),
                        "distance_km": float(dfp.get("distance_km") or 0),
                        "visit_minutes": int(dfp.get("visit_minutes") or 0),
                        "visit_hours": 0.0,
                        "visit_days": 0,
                        "visit_count": int(dfp.get("visit_count") or 0),
                        "days": int(dfp.get("days") or 0),
                        "first_date": str(dfp.get("first_date") or ""),
                        "last_date": str(dfp.get("last_date") or ""),
                        "_blocks": list(dfp.get("_blocks") or []),
                    }
                kinds = {
                    "footprint": bool(fp and (fp["point_count"] or fp["visit_minutes"])),
                    "visit": bool(cm.get("visit")),
                    "party": False,          # 区县粒度不拆对方归属地
                    "bill": bool(bl),
                }
                if not any(kinds.values()):
                    continue
                if fp:
                    fp["visit_hours"] = round(fp["visit_minutes"] / 60, 1)
                    fp["visit_days"] = int(math.ceil(fp["visit_minutes"] / 1440)) if fp["visit_minutes"] else 0
                    fp["total_hours"] = fp["visit_hours"]
                    fp["visits"] = fp["visit_count"]
                    raw_blocks = fp.pop("_blocks", [])
                    uniq = {}
                    for b in raw_blocks:
                        uniq[(b.get("start"), b.get("end"))] = b
                    picked = list(uniq.values())
                    top, recent = _pick_blocks(picked, _blocks_mode, _blocks_limit)
                    if _blocks_mode == "top":
                        fp["top_blocks"] = top
                    elif _blocks_mode == "recent":
                        fp["recent_blocks"] = recent
                    elif _blocks_mode == "both":
                        fp["top_blocks"] = top
                        fp["recent_blocks"] = recent
                _center = center_of(nm)
                prov = str((dfp or {}).get("province") or "")
                if not prov:
                    city_it = items.get(nm) or {}
                    prov = str(city_it.get("province") or "")
                out_items.append({
                    "province": prov,
                    "city": nm,
                    "district": district,
                    # matched=true 表示边界文件里有这个城市多边形；否则用 center 画圆点
                    "matched": nm in _geo_names(),
                    "center": _center,
                    "kinds": kinds,
                    "footprint": fp,
                    "comm": cm,
                    "bill": bl,
                    "total_hours": (fp or {}).get("total_hours", 0) or 0,
                })
            out_items.sort(key=lambda x: (
                -(x["total_hours"] or 0),
                -((x["comm"]["visit"] or {}).get("count") or 0),
                -((x.get("bill") or {}).get("count") or 0),
                x["city"], x.get("district") or "",
            ))
        else:
            for nm, it in items.items():
                fp = it["footprint"]
                kinds = {
                    "footprint": bool(fp and (fp.get("point_count") or fp.get("total_minutes"))),
                    "visit": bool(it["comm"]["visit"]),
                    "party": bool(it["comm"]["party"]),
                    "bill": bool(it.get("bill")),
                }
                if not any(kinds.values()):
                    continue
                _center = center_of(nm)
                if fp:
                    fp["visit_hours"] = round(fp["visit_minutes"] / 60, 1)
                    fp["visit_days"] = int(math.ceil(fp["visit_minutes"] / 1440)) if fp["visit_minutes"] else 0
                    fp["total_hours"] = fp["visit_hours"]      # 兼容旧前端键名
                    fp["visits"] = fp["visit_count"]
                    raw_blocks = fp.pop("_blocks", [])
                    # 去重（top / recent 可能重叠），再按参数各取前 N
                    uniq = {}
                    for b in raw_blocks:
                        uniq[(b.get("start"), b.get("end"))] = b
                    picked = list(uniq.values())
                    top, recent = _pick_blocks(picked, _blocks_mode, _blocks_limit)
                    if _blocks_mode == "top":
                        fp["top_blocks"] = top
                    elif _blocks_mode == "recent":
                        fp["recent_blocks"] = recent
                    elif _blocks_mode == "both":
                        fp["top_blocks"] = top
                        fp["recent_blocks"] = recent
                out_items.append({
                    "city": nm,
                    "province": it["province"] or "",
                    # matched=true 表示边界文件里有这个多边形；否则用 center 画圆点
                    "matched": nm in _geo_names(),
                    "center": _center,
                    "kinds": kinds,
                    "footprint": fp,
                    "comm": it["comm"],
                    "bill": it.get("bill"),
                    "total_hours": (fp or {}).get("total_hours", 0) or 0,
                })
            out_items.sort(key=lambda x: (
                -(x["total_hours"] or 0),
                -((x["comm"]["visit"] or {}).get("count") or 0),
                -((x.get("bill") or {}).get("count") or 0),
                x["city"],
            ))

        total_dist = sum((x["footprint"] or {}).get("distance_km") or 0 for x in out_items)
        total_pts = sum((x["footprint"] or {}).get("point_count") or 0 for x in out_items)
        total_comm = sum((x["comm"]["visit"] or {}).get("count") or 0 for x in out_items)
        total_mb = sum((x["comm"]["visit"] or {}).get("traffic", {}).get("mb") or 0 for x in out_items)
        total_bill = sum((x.get("bill") or {}).get("count") or 0 for x in out_items)
        total_expense = sum((x.get("bill") or {}).get("expense") or 0 for x in out_items)
        total_income = sum((x.get("bill") or {}).get("income") or 0 for x in out_items)

        out = {
            "success": True,
            "count": len(out_items),
            "items": out_items,
            "totals": {
                "footprint": {"distance_km": round(total_dist, 1), "point_count": total_pts},
                "comm": {"count": total_comm, "traffic_mb": round(total_mb, 1)},
                "bill": {
                    "count": total_bill,
                    "expense": round(total_expense, 2),
                    "income": round(total_income, 2),
                },
            },
            "coverage": {
                "comm_total": cov["total"],
                "comm_with_location": cov["visit"],
                "comm_with_party": cov["party"],
                "visit_ratio": round(cov["visit"] / cov["total"], 3) if cov["total"] else 0,
                "party_ratio": round(cov["party"] / cov["total"], 3) if cov["total"] else 0,
                "bill_total": bill_cov["total"],
                "bill_with_city": bill_cov["with_city"],
                "bill_ratio": round(bill_cov["with_city"] / bill_cov["total"], 3)
                if bill_cov["total"] else 0,
            },
            "unmatched_cities": sorted(unmatched),
            "city_geo_names": len(_geo_names()),
        }
        if _by_district:
            out["level"] = "district"
        return out
    finally:
        conn.close()
