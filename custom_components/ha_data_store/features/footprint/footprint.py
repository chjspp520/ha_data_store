"""一生足迹（footprint）：点数据采集 → 日汇总 → 查询 API。

两条写入入口：
  ① 文件目录导入：扫描配置目录（含一层子目录），解析「时间戳,经度,纬度,海拔,精度」前 5 列；
  ② HTTP POST：/api/ha_data_store/footprint/points（单点或批量）。

设计要点：
  · 点表 `footprint_points` 只存明细，唯一键 (user, ts, lon, lat) 保证重复导入幂等；
  · 日汇总表 `footprint_daily` 承担所有年/月/日统计，年/月查询不扫点表；
  · 里程 = 当日**起点 → 终点**的 Haversine 距离（只算一次，不是逐段累加 / 环长）；
  · 不过滤异常点（用户明确要求，隧道丢点也照样用首尾点）；
  · 首尾坐标取原始点（ts 最小/最大），不做有效点判断；
  · 文件默认解析成功后删除（先改名 *.processing，失败回滚原名）；
  · 时间以时间戳为准，按 HA 时区偏移（hass.data[DOMAIN]["timezone"]）折算本地日期。
"""
from __future__ import annotations

import asyncio
import calendar
import hashlib
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from aiohttp import web
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_time_interval

from ...const import (
    DEFAULT_TIMEZONE,
    DOMAIN,
    FOOTPRINT_AUTO_BACKFILL_DEFAULT_DELAY_MIN,
    FOOTPRINT_AUTO_BACKFILL_DELAY_KEY,
    FOOTPRINT_AUTO_BACKFILL_KEY,
    FOOTPRINT_AUTO_BACKFILL_MAX_DELAY_MIN,
    FOOTPRINT_AUTO_FLAG_KEYS,
    FOOTPRINT_AUTO_MAINTAIN_KEY,
    FOOTPRINT_AUTO_SCAN_SWITCH_KEY,
    FOOTPRINT_CAR_MAX_KMH,
    FOOTPRINT_DEFAULT_EXTS,
    FOOTPRINT_DIRTY_MAX_DAYS,
    FOOTPRINT_DIRTY_TICK_SECONDS,
    FOOTPRINT_GAP_SECONDS,
    FOOTPRINT_HSR_MAX_KMH,
    FOOTPRINT_MAX_ACC_M,
    FOOTPRINT_MAX_FILES_PER_SCAN,
    FOOTPRINT_MAX_SPEED_KMH,
    FOOTPRINT_MIN_DT_SECONDS,
    FOOTPRINT_MIN_SEGMENT_MINUTES,
    FOOTPRINT_SPEED_SMOOTH_WINDOW,
    FOOTPRINT_SCAN_SECONDS,
    FOOTPRINT_WATCH_TICK_SECONDS,
    FOOTPRINT_SIGNAL_DATA,
    FOOTPRINT_SIGNAL_DATE,
    FOOTPRINT_SPEED_WINDOW_POINTS,
    FOOTPRINT_STATIC_MAX_KMH,
    FOOTPRINT_TRANSPORT_LABELS,
    FOOTPRINT_WALK_MAX_KMH,
    TABLE_FOOTPRINT_CONFIGS,
    TABLE_FOOTPRINT_DAILY,
    TABLE_FOOTPRINT_FILES,
    TABLE_FOOTPRINT_POINTS,
    TABLE_ATTR_TYPE_DEFS,
    ATTR_MODE_COMM,
    get_attr_table_name,
)
from .footprint_regions import (
    CACHE_SUFFIX,
    LEGACY_CACHE_SUFFIX,
    get_resolver,
    release_all,
    resolver_stats,
)
from ...core.api_base import _safe_error
from ...core.api_base import _BaseDBView
from ...core.security import paths as _sec_paths
from ...core.utils.logger import get_logger
from ...core.utils.db_util import open_db

_LOGGER = logging.getLogger(__name__)

# 数据变化 / 日期变化广播（常量在 const.py，避免与 footprint_entities 循环导入）
SIGNAL_FP_DATA_UPDATED = FOOTPRINT_SIGNAL_DATA
SIGNAL_FP_DATE_CHANGED = FOOTPRINT_SIGNAL_DATE

# 前端悬浮窗模块（frontend.add_extra_js_url 注入；设备页「访问」拦截用）
FOOTPRINT_EMBED_JS_URL = "/api/ha_data_store/footprint/embed.js"

_CFG = TABLE_FOOTPRINT_CONFIGS
_PTS = TABLE_FOOTPRINT_POINTS
_DAY = TABLE_FOOTPRINT_DAILY
_CDAY = "footprint_city_daily"   # 日 × 城（点 / 距离），见 footprint_cities.py
_FILES = TABLE_FOOTPRINT_FILES
TABLE_FOOTPRINT_BACKFILL_JOBS = "footprint_backfill_jobs"
TABLE_FOOTPRINT_BACKFILL_CHANGES = "footprint_backfill_changes"

_ID_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_EXT_RE = re.compile(r"^\.[a-z0-9]{1,10}$")
_DENY_DIRS = (".storage", ".cloud", "ssl")
_MIN_TS = 946684800  # 2000-01-01 00:00:00 UTC

# 文件稳定性阈值：mtime 距今不足这么多秒 → 认为还在被写，本轮不处理。
# 采集端是"边采边追加"，撞上正在写的那一瞬间会读到半截数据。
FOOTPRINT_FILE_STABLE_SECONDS = 5

_INSERT_POINT_SQL = (
    f"INSERT OR IGNORE INTO {_PTS} "
    "(user, person_key, config_id, ts, datetime, date, lon, lat, alt, acc, source, created_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_POINT_COLS = "ts, lon, lat, alt, acc"


# =========================================================================== #
#  工具                                                                        #
# =========================================================================== #
def _log(level: str, msg: str, *args) -> None:
    lg = get_logger()
    if lg is None:
        return
    try:
        getattr(lg, level)(msg, *args)
    except Exception:  # noqa: BLE001
        pass


def _err(msg: str, status: int = 400) -> web.Response:
    return web.json_response(
        {"success": False, "error": msg},
        status=status,
        dumps=lambda obj: json.dumps(obj, ensure_ascii=False),
    )


def _tz(hass: HomeAssistant) -> int:
    """时区偏移（小时，整数；与项目其它模块一致）。"""
    return int(hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE))


def _local_dt(ts: int, tz: int) -> datetime:
    return datetime.utcfromtimestamp(int(ts)) + timedelta(hours=tz)


def _local_str(ts: int, tz: int) -> str:
    return _local_dt(ts, tz).strftime("%Y-%m-%d %H:%M:%S")


def _local_date(ts: int, tz: int) -> str:
    return _local_dt(ts, tz).strftime("%Y-%m-%d")


def _now_str(tz: int) -> str:
    return (datetime.utcnow() + timedelta(hours=tz)).strftime("%Y-%m-%d %H:%M:%S")


def _today_str(tz: int) -> str:
    return (datetime.utcnow() + timedelta(hours=tz)).strftime("%Y-%m-%d")


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """两点球面距离（米）。"""
    radius = 6371008.8
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(min(1.0, a)))


def _db(db_path: str) -> sqlite3.Connection:
    # timeout/busy_timeout：扫描、POST、脏日重算可能并发写同一个库，给足等待避免 locked
    conn = open_db(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


# =========================================================================== #
#  建表                                                                        #
# =========================================================================== #
def _ensure_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> bool:
    """老库补列（SQLite 没有 ADD COLUMN IF NOT EXISTS）；返回是否真的补了列。"""
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    added = False
    for name, ddl in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
            added = True
            _log("info", "[footprint] 表 %s 补列 %s", table, name)
    return added


# bike 迁移是一次性的：成功后不再执行；失败（库忙）按 10 分钟退避重试，
# 避免每 10~60 秒的巡检都去扫一遍 footprint_points 并抢写锁。
_BIKE_MIGRATION = {"done": False, "next_try": 0.0}

# 回填任务 + 逐行快照（撤销用的 old_json / new_json）只保留最近 N 次；
# 更早的快照就是用户说的"回填前的数据"，不再需要，自动删除。
# ⚠️ N=1 时体积最小（只保留最后一次回填的可撤销依据）；
#     代价是更早的回填不能再撤销。
FOOTPRINT_BACKFILL_KEEP = 1
_BACKFILL_PRUNED = {"done": False}


def _prune_backfill_jobs(conn: sqlite3.Connection,
                         keep: int = FOOTPRINT_BACKFILL_KEEP) -> int:
    """只保留最近 keep 次回填任务及其快照，删除更早的任务与 old_json 备份。

    只删「撤销依据」，不动目标业务表（通讯/账单/健康）里已回填进去的值。
    返回被删掉的任务数。
    """
    rows = conn.execute(
        f"SELECT id FROM {TABLE_FOOTPRINT_BACKFILL_JOBS} "
        "ORDER BY id DESC LIMIT -1 OFFSET ?",
        (max(1, int(keep)),),
    ).fetchall()
    ids = [int(r[0]) for r in rows]
    if not ids:
        return 0
    ph = ",".join("?" for _ in ids)
    conn.execute(
        f"DELETE FROM {TABLE_FOOTPRINT_BACKFILL_CHANGES} WHERE job_id IN ({ph})", ids
    )
    conn.execute(f"DELETE FROM {TABLE_FOOTPRINT_BACKFILL_JOBS} WHERE id IN ({ph})", ids)
    conn.commit()
    return len(ids)


def ensure_footprint_tables(conn: sqlite3.Connection) -> None:
    """4 张表 + 索引（幂等，由 __init__ 建表流程调用）。"""
    # 城市明细/汇总表（到访城市图层用；DDL 收在 footprint_cities.py）
    try:
        from .footprint_cities import ensure_city_tables as _ensure_city_tables
        _ensure_city_tables(conn)
    except Exception as _exc:  # noqa: BLE001
        _log("warning", "[footprint] 城市表创建失败: %s", _exc)
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_CFG} (
            id           TEXT PRIMARY KEY,
            name         TEXT NOT NULL DEFAULT '',
            user         TEXT NOT NULL DEFAULT '',
            person_key   TEXT NOT NULL DEFAULT '',
            enabled      INTEGER NOT NULL DEFAULT 1,
            watch_dir    TEXT NOT NULL DEFAULT '',
            watch_exts   TEXT NOT NULL DEFAULT '{FOOTPRINT_DEFAULT_EXTS}',
            file_mode    TEXT NOT NULL DEFAULT 'delete',
            done_subdir  TEXT NOT NULL DEFAULT 'done',
            allow_post   INTEGER NOT NULL DEFAULT 0,
            post_token   TEXT NOT NULL DEFAULT '',
            last_scan_at TEXT NOT NULL DEFAULT '',
            last_error   TEXT NOT NULL DEFAULT '',
            created_at   TEXT NOT NULL DEFAULT '',
            updated_at   TEXT NOT NULL DEFAULT ''
        )
        """
    )
    # v6.5.3：是否允许该 user 走 POST /footprint/points（老配置升级后默认保留，避免突然 403）
    if _ensure_columns(conn, _CFG, {"allow_post": "INTEGER NOT NULL DEFAULT 0"}):
        conn.execute(f"UPDATE {_CFG} SET allow_post = 1")
        _log("info", "[footprint] 老配置已默认开启 POST 权限（可在配置里关闭）")
    # v6.7.7：地铁补全数据文件（空 = 用内置 data/西安地铁.geojson）
    # v6.9.1：交通工具判定方式 point（点速度）/ segment（线速度，默认）
    # v6.11.0：数据来源 file / post / entity + 实体监听节流参数
    _had_cfg_person = "person_key" in {
        row[1] for row in conn.execute(f"PRAGMA table_info({_CFG})").fetchall()
    }
    _ensure_columns(conn, _CFG, {
        "person_key": "TEXT NOT NULL DEFAULT ''",
        "subway_file": "TEXT NOT NULL DEFAULT ''",
        "transport_mode": "TEXT NOT NULL DEFAULT 'segment'",
        "source_type": "TEXT NOT NULL DEFAULT 'file'",
        "entity_id": "TEXT NOT NULL DEFAULT ''",
        "min_interval_sec": "INTEGER NOT NULL DEFAULT 10",
        "min_distance_m": "INTEGER NOT NULL DEFAULT 100",
        "filter_mode": "TEXT NOT NULL DEFAULT 'and'",
        # v6.5.1：导入模式 append（只导最新时间之后的）/ all（全部）
        "import_mode": "TEXT NOT NULL DEFAULT 'append'",
        # POST 上报 token（与个人账单同口径：secrets.token_urlsafe(24)）
        "post_token": "TEXT NOT NULL DEFAULT ''",
    })
    try:
        rows = conn.execute(f"SELECT id FROM {_CFG} WHERE COALESCE(post_token, '') = ''").fetchall()
        for r in rows:
            conn.execute(f"UPDATE {_CFG} SET post_token = ? WHERE id = ?",
                         (secrets.token_urlsafe(24), r[0]))
        if rows:
            _log("info", "[footprint] 已为 %d 个配置补齐 POST token", len(rows))
    except sqlite3.Error as exc:
        _log("warning", "[footprint] post_token 回填失败: %s", exc)
    if not _had_cfg_person:
        try:
            conn.execute(f"UPDATE {_CFG} SET person_key = user WHERE COALESCE(person_key, '') = ''")
        except sqlite3.Error as exc:
            _log("warning", "[footprint] 配置 person_key 回填失败: %s", exc)
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_PTS} (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user       TEXT    NOT NULL,
            person_key TEXT    NOT NULL DEFAULT '',
            config_id  TEXT    NOT NULL DEFAULT '',
            ts         INTEGER NOT NULL,
            datetime   TEXT    NOT NULL,
            date       TEXT    NOT NULL,
            lon        REAL    NOT NULL,
            lat        REAL    NOT NULL,
            alt        REAL,
            acc        REAL,
            source     TEXT    NOT NULL DEFAULT '',
            created_at TEXT    NOT NULL DEFAULT '',
            speed          REAL,
            transport      TEXT NOT NULL DEFAULT '',
            transport_src  TEXT NOT NULL DEFAULT '',
            province       TEXT NOT NULL DEFAULT '',
            city           TEXT NOT NULL DEFAULT '',
            district       TEXT NOT NULL DEFAULT '',
            region_checked INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS ux_fp_points_key ON {_PTS} (user, ts, lon, lat)"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS ix_fp_points_user_date ON {_PTS} (user, date, ts)"
    )
    # 定位实体查「该 user 最新点」，没有这个索引会全表扫
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS ix_fp_points_user_ts ON {_PTS} (user, ts DESC)"
    )
    # v6.5.1：点级速度 / 交通工具；v6.5.2：省市区（老库补列；只回填空值）
    _had_person_key = "person_key" in {
        row[1] for row in conn.execute(f"PRAGMA table_info({_PTS})").fetchall()
    }
    _ensure_columns(conn, _PTS, {
        "person_key": "TEXT NOT NULL DEFAULT ''",
        "speed": "REAL",
        "transport": "TEXT NOT NULL DEFAULT ''",
        "transport_src": "TEXT NOT NULL DEFAULT ''",
        "province": "TEXT NOT NULL DEFAULT ''",
        "city": "TEXT NOT NULL DEFAULT ''",
        "district": "TEXT NOT NULL DEFAULT ''",
        "region_checked": "INTEGER NOT NULL DEFAULT 0",
    })
    # 首次加 person_key：存量点沿用 user（现有 = pobaby）；之后由配置/导入决定
    if not _had_person_key:
        try:
            conn.execute(f"UPDATE {_PTS} SET person_key = user WHERE COALESCE(person_key, '') = ''")
            _log("info", "[footprint] 存量点人已按 user 回填 person_key")
        except sqlite3.Error as exc:
            _log("warning", "[footprint] 存量点 person_key 回填失败: %s", exc)
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS ix_fp_points_person_date ON {_PTS} (person_key, date, ts)"
    )
    # v6.7.0：去掉「骑行」档（步行上限 6 → 10，10~160 归开车）；历史 bike 一并迁移
    # 只改自动分类的，手工标注（transport_src='manual'）保持不动。
    # 一次性执行：成功后不再重复；失败（database is locked）退避 10 分钟再试，
    # 不能让 10 秒巡检每次都扫全表抢写锁。
    if not _BIKE_MIGRATION["done"] and time.time() >= _BIKE_MIGRATION["next_try"]:
        try:
            # 按新阈值重新分流：<10 km/h → 步行，>=10 → 开车（不能一律改 car）
            cur = conn.execute(
                f"UPDATE {_PTS} SET transport = CASE "
                f"  WHEN COALESCE(speed, 0) < {FOOTPRINT_WALK_MAX_KMH} THEN 'walk' "
                f"  ELSE 'car' END, transport_src = 'auto' "
                "WHERE transport = 'bike' AND transport_src != 'manual'"
            )
            _BIKE_MIGRATION["done"] = True
            if cur.rowcount:
                _log("info", "[footprint] 骑行档按速度重新分流：%d 个点", cur.rowcount)
        except sqlite3.Error as exc:
            _BIKE_MIGRATION["next_try"] = time.time() + 600
            _log("warning", "[footprint] bike 迁移失败（10 分钟后再试）: %s", exc)
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_DAY} (
            user        TEXT    NOT NULL,
            date        TEXT    NOT NULL,
            start_ts    INTEGER NOT NULL DEFAULT 0,
            end_ts      INTEGER NOT NULL DEFAULT 0,
            start_time  TEXT    NOT NULL DEFAULT '',
            end_time    TEXT    NOT NULL DEFAULT '',
            start_lon   REAL,
            start_lat   REAL,
            end_lon     REAL,
            end_lat     REAL,
            point_count INTEGER NOT NULL DEFAULT 0,
            distance_m  REAL    NOT NULL DEFAULT 0,
            direct_m    REAL    NOT NULL DEFAULT 0,
            updated_at  TEXT    NOT NULL DEFAULT '',
            avg_speed_kmh   REAL,
            max_speed_kmh   REAL,
            moving_minutes  INTEGER NOT NULL DEFAULT 0,
            transports      TEXT NOT NULL DEFAULT '',
            regions         TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (user, date)
        )
        """
    )
    conn.execute(f"CREATE INDEX IF NOT EXISTS ix_fp_daily_date ON {_DAY} (date)")
    _ensure_columns(conn, _DAY, {
        "avg_speed_kmh": "REAL",
        "max_speed_kmh": "REAL",
        "moving_minutes": "INTEGER NOT NULL DEFAULT 0",
        "transports": "TEXT NOT NULL DEFAULT ''",
        "regions": "TEXT NOT NULL DEFAULT ''",
        "direct_m": "REAL NOT NULL DEFAULT 0",
        # v6.4.1：按交通方式拆里程 + 断档里程估算
        "distance_walk_m": "REAL NOT NULL DEFAULT 0",
        "distance_car_m": "REAL NOT NULL DEFAULT 0",
        "distance_subway_m": "REAL NOT NULL DEFAULT 0",
        "distance_other_m": "REAL NOT NULL DEFAULT 0",
        "distance_gap_m": "REAL NOT NULL DEFAULT 0",
    })
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_FILES} (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            config_id    TEXT    NOT NULL,
            rel_path     TEXT    NOT NULL,
            size         INTEGER NOT NULL DEFAULT 0,
            mtime        REAL    NOT NULL DEFAULT 0,
            imported     INTEGER NOT NULL DEFAULT 0,
            duplicates   INTEGER NOT NULL DEFAULT 0,
            skipped      INTEGER NOT NULL DEFAULT 0,
            error        TEXT    NOT NULL DEFAULT '',
            processed_at TEXT    NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS ux_fp_files_key ON {_FILES} (config_id, rel_path)"
    )
    # v6.5.2：文件内容指纹（size+mtime 相同但内容变了也能识别）
    # v7.0.4.15：补三列，解决"imported=0 却看不出原因"的排查黑洞
    #   · skipped_old   被 append 游标（ts <= 库内最新）跳过的条数
    #   · min_ts/max_ts 该文件里 ts 的实际范围（判断"是否含新数据"一眼可见）
    _ensure_columns(conn, _FILES, {
        "content_hash": "TEXT NOT NULL DEFAULT ''",
        "skipped_old": "INTEGER NOT NULL DEFAULT 0",
        "min_ts": "INTEGER NOT NULL DEFAULT 0",
        "max_ts": "INTEGER NOT NULL DEFAULT 0",
    })
    # 回填任务日志 / 逐行变更（撤销用）
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {TABLE_FOOTPRINT_BACKFILL_JOBS} (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at        TEXT NOT NULL DEFAULT '',
            finished_at       TEXT NOT NULL DEFAULT '',
            status            TEXT NOT NULL DEFAULT '',
            source_persons    TEXT NOT NULL DEFAULT '[]',
            target_types      TEXT NOT NULL DEFAULT '[]',
            target_persons    TEXT NOT NULL DEFAULT '[]',
            match_mode        TEXT NOT NULL DEFAULT 'same_first',
            include_unassigned INTEGER NOT NULL DEFAULT 0,
            mode              TEXT NOT NULL DEFAULT 'missing',
            start_date        TEXT NOT NULL DEFAULT '',
            end_date          TEXT NOT NULL DEFAULT '',
            counts_json       TEXT NOT NULL DEFAULT '{{}}',
            error             TEXT NOT NULL DEFAULT '',
            note              TEXT NOT NULL DEFAULT '',
            undone            INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {TABLE_FOOTPRINT_BACKFILL_CHANGES} (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id        INTEGER NOT NULL DEFAULT 0,
            table_name    TEXT NOT NULL DEFAULT '',
            row_id        INTEGER NOT NULL DEFAULT 0,
            target_person TEXT NOT NULL DEFAULT '',
            source_person TEXT NOT NULL DEFAULT '',
            hit_kind      TEXT NOT NULL DEFAULT '',
            old_json      TEXT NOT NULL DEFAULT '{{}}',
            new_json      TEXT NOT NULL DEFAULT '{{}}',
            created_at    TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS ix_fp_bf_changes_job "
        f"ON {TABLE_FOOTPRINT_BACKFILL_CHANGES} (job_id, id)"
    )
    # 升级后首次建表检查时清一次历史快照；之后由 _create_backfill_job 每次裁剪
    if not _BACKFILL_PRUNED["done"]:
        try:
            _prune_backfill_jobs(conn)
            _BACKFILL_PRUNED["done"] = True
        except sqlite3.Error as exc:
            _log("warning", "[footprint] 回填历史清理失败: %s", exc)


def _ensure_db(db_path: str) -> None:
    conn = open_db(db_path, timeout=30)
    try:
        ensure_footprint_tables(conn)
        conn.commit()
    finally:
        conn.close()


# =========================================================================== #
#  配置校验                                                                    #
# =========================================================================== #
def _normalize_exts(raw: str) -> list[str]:
    exts: list[str] = []
    for part in str(raw or FOOTPRINT_DEFAULT_EXTS).replace(";", ",").split(","):
        item = part.strip().lower()
        if not item:
            continue
        if not item.startswith("."):
            item = "." + item
        if _EXT_RE.match(item) and item not in exts:
            exts.append(item)
    return exts or _normalize_exts(FOOTPRINT_DEFAULT_EXTS)


def _validate_config(payload: dict[str, Any], config_dir: str = "") -> tuple[dict[str, Any], str]:
    """校验并规范化配置；返回 (配置, 错误)。"""
    cfg_id = str(payload.get("id") or "").strip()
    if not _ID_RE.match(cfg_id):
        return {}, "id 只能是小写字母/数字/下划线（1~32 位，不自动转小写）"
    user = str(payload.get("user") or "").strip()
    if not user:
        return {}, "user 不能为空"
    if len(user) > 32:
        return {}, "user 最长 32 字"

    watch_dir = str(payload.get("watch_dir") or "").strip().replace("\\", "/")
    if watch_dir:
        if os.path.isabs(watch_dir) or re.match(r"^[a-zA-Z]:", watch_dir):
            return {}, "watch_dir 只允许 config 内的相对路径"
        parts = [p for p in watch_dir.split("/") if p not in ("", ".")]
        if any(p == ".." for p in parts):
            return {}, "watch_dir 不能包含 .."
        if parts and parts[0] in _DENY_DIRS:
            return {}, "该目录不允许监控"
        watch_dir = "/".join(parts)

    mode = str(payload.get("file_mode") or "delete").strip().lower()
    if mode not in ("delete", "keep", "move"):
        mode = "delete"
    done_subdir = str(payload.get("done_subdir") or "done").strip().replace("\\", "/").strip("/")
    if not done_subdir or "/" in done_subdir or done_subdir.startswith("."):
        done_subdir = "done"

    # 地铁补全用的数据文件（可选，支持多个）：留空 = 内置 data/西安地铁.geojson
    subway_file = str(payload.get("subway_file") or "").strip().replace("\\", "/")
    if subway_file:
        for one in re.split(r"[,;\n]+", subway_file):
            one = one.strip()
            if not one:
                continue
            if not one.lower().endswith((".geojson", ".json")):
                return {}, f"地铁数据文件必须是 .geojson 或 .json: {one}"
            target_one = one
            if config_dir:
                try:
                    target_one, _rel = _sec_paths.resolve_config_file(
                        config_dir, one, allow_absolute=True)
                except _sec_paths.PathDenied as exc:
                    return {}, f"地铁数据文件非法: {exc.public_message}"
            if not os.path.isfile(target_one):
                return {}, f"地铁数据文件不存在: {one}"

    # 交通工具判定方式：point（点速度）/ segment（线速度·段均速，默认）
    transport_mode = str(payload.get("transport_mode") or "segment").strip().lower()
    if transport_mode not in ("point", "segment"):
        transport_mode = "segment"

    # 数据来源：file / post / entity
    source_type = str(payload.get("source_type") or "file").strip().lower()
    if source_type not in ("file", "post", "entity"):
        source_type = "file"
    entity_id = str(payload.get("entity_id") or "").strip()
    if source_type == "entity":
        if not entity_id:
            return {}, "数据来源为实体时必须填实体 ID"
        if entity_id.startswith("device_tracker.hds_footprint_"):
            return {}, "不能选本集成生成的 device_tracker（会自我循环）"
        if entity_id.split(".", 1)[0] not in ("device_tracker", "person", "sensor"):
            return {}, "只支持 device_tracker / person / sensor 实体"
    try:
        min_interval_sec = max(0, int(payload.get("min_interval_sec") or 10))
    except (TypeError, ValueError):
        min_interval_sec = 10
    try:
        min_distance_m = max(0, int(payload.get("min_distance_m") or 100))
    except (TypeError, ValueError):
        min_distance_m = 100
    filter_mode = str(payload.get("filter_mode") or "and").strip().lower()
    if filter_mode not in ("and", "or"):
        filter_mode = "and"
    # 导入模式：append（只导数据库最新时间之后的）/ all（全部，靠唯一键去重）
    import_mode = str(payload.get("import_mode") or "append").strip().lower()
    if import_mode not in ("append", "all"):
        import_mode = "append"
    # 归属人：空 = 沿用 user；决定点表 person_key，回填按此匹配
    person_key = str(payload.get("person_key") or user).strip()[:32] or user

    return {
        "id": cfg_id,
        "name": str(payload.get("name") or cfg_id).strip()[:60],
        "user": user,
        "person_key": person_key,
        "enabled": 1 if payload.get("enabled", True) else 0,
        "watch_dir": watch_dir,
        "watch_exts": ",".join(_normalize_exts(payload.get("watch_exts") or "")),
        "file_mode": mode,
        "done_subdir": done_subdir,
        # 是否允许该 user 走 POST /footprint/points（默认允许，可在配置里关闭）
        "allow_post": 1 if payload.get("allow_post", True) else 0,
        # 地铁补全数据文件（空 = 用集成内置的 data/西安地铁.geojson）
        "subway_file": subway_file,
        # 交通工具判定方式
        "transport_mode": transport_mode,
        # 数据来源：file（文件扫描）/ post（POST 接口）/ entity（实体监听）
        "source_type": source_type,
        "entity_id": entity_id,
        "min_interval_sec": min_interval_sec,
        "min_distance_m": min_distance_m,
        "filter_mode": filter_mode,
        "import_mode": import_mode,
    }, ""


def _resolve_watch_dir(config_dir: str, watch_dir: str) -> tuple[str, str]:
    """把 config 相对路径解析成绝对路径；越界/不存在返回错误。"""
    raw = str(watch_dir or "").strip().replace("\\", "/")
    if not raw:
        return "", "未配置监控目录"
    base = os.path.realpath(config_dir)
    try:
        full = os.path.realpath(os.path.join(base, raw))
    except (OSError, ValueError) as exc:
        return "", f"路径非法: {_safe_error(exc)}"
    if full != base and not full.startswith(base + os.sep):
        return "", "路径越界"
    rel = os.path.relpath(full, base).replace(os.sep, "/")
    if rel.split("/")[0] in _DENY_DIRS:
        return "", "该目录不允许监控"
    if not os.path.isdir(full):
        return "", f"目录不存在: {raw}"
    return full, ""


# =========================================================================== #
#  文件解析                                                                    #
# =========================================================================== #
def _detect_encoding(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            head = fh.read(65536)
    except OSError:
        return "utf-8"
    for enc in ("utf-8-sig", "gbk"):
        try:
            head.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    return "utf-8"


def _iter_file_lines(path: str):
    with open(path, "r", encoding=_detect_encoding(path), errors="replace") as fh:
        for line in fh:
            yield line


def _parse_line_ex(text: str) -> tuple[tuple[int, float, float, float, float] | None, str]:
    """解析一行，同时给出**失败原因**。

    为什么要把原因带出来：`skipped` 是个混合计数器，格式错 / 坐标越界 / 时钟异常
    全算在一起，出问题时无法判断是"文件格式变了"还是"设备时钟跑飞了"。

    返回 ``(parsed, reason)``，reason 取值：``''``（成功）/ ``format`` / ``time`` / ``range``。
    """
    parts = text.split(",")
    if len(parts) < 5:
        return None, "format"
    try:
        ts = int(float(parts[0].strip()))
        lon = float(parts[1])
        lat = float(parts[2])
        alt = float(parts[3])
        acc = float(parts[4])
    except (TypeError, ValueError):
        return None, "format"
    if ts > 10 ** 12:  # 毫秒
        ts //= 1000
    if ts < _MIN_TS or ts > int(time.time()) + 86400:
        return None, "time"
    if not (math.isfinite(lon) and math.isfinite(lat)):
        return None, "range"
    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        return None, "range"
    return (ts, lon, lat, alt, acc), ""


def _parse_line(text: str) -> tuple[int, float, float, float, float] | None:
    """解析一行：「时间戳,经度,纬度,海拔,精度」；不合规返回 None。

    保留旧签名（其它模块/历史调用点可能用），内部走 `_parse_line_ex`。
    """
    return _parse_line_ex(text)[0]


def _file_fingerprint(path: str, st=None) -> str:
    """文件内容指纹：大小 + 头尾各 4KB 的 sha1。

    只看 size+mtime 会漏掉「内容变了但大小/时间恰好没变」的情况（Samba 复制、
    覆盖写同长度文件）；整文件 hash 对几十 MB 太慢，头尾各 4KB 足够区分。
    """
    try:
        size = int(st.st_size) if st is not None else int(os.path.getsize(path))
        digest = hashlib.sha1(str(size).encode("utf-8"))
        with open(path, "rb") as fh:
            digest.update(fh.read(4096))
            if size > 4096:
                fh.seek(max(0, size - 4096))
                digest.update(fh.read(4096))
        return digest.hexdigest()[:20]
    except OSError:
        return ""


def _insert_lines(
    conn: sqlite3.Connection, user: str, config_id: str, source: str, lines, tz: int,
    batch: int = 500, min_ts: int = 0, person_key: str = "",
) -> dict[str, Any]:
    """流式解析并写入点表；返回统计与受影响日期。

    ``min_ts > 0`` 时只导入 ``ts > min_ts`` 的点（append 模式：老数据已处理过，
    不再重复导入），被跳过的记在 ``skipped_old``。
    ``person_key`` 为空时沿用 user（兼容老配置）。
    """
    person_key = str(person_key or user or "").strip() or user
    imported = duplicates = skipped = skipped_old = 0
    affected: set[str] = set()
    created = _now_str(tz)
    buf: list[tuple] = []
    # 失败原因分档：出问题时能立刻区分"格式变了"和"时钟跑飞"
    reasons = {"format": 0, "time": 0, "range": 0}
    # 文件内 ts 实际范围（含被 append 游标跳过的行）—— 判断"这文件有没有新数据"用
    file_min_ts = 0
    file_max_ts = 0

    def _flush() -> None:
        nonlocal imported, duplicates
        if not buf:
            return
        cur = conn.executemany(_INSERT_POINT_SQL, buf)
        inserted = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        imported += inserted
        duplicates += len(buf) - inserted
        buf.clear()
        # 每 500 行提交一次：30 万点导入不再是一个长事务（否则持写锁几十秒）
        conn.commit()

    for line in lines:
        text = line.strip().lstrip("\ufeff")
        if not text or text.startswith("#"):
            continue
        parsed, reason = _parse_line_ex(text)
        if not parsed:
            skipped += 1
            if reason in reasons:
                reasons[reason] += 1
            continue
        ts, lon, lat, alt, acc = parsed
        if not file_min_ts or ts < file_min_ts:
            file_min_ts = ts
        if ts > file_max_ts:
            file_max_ts = ts
        # append 模式：早于「数据库里该 user 真实点的最新时间」的记录跳过
        if min_ts and ts <= min_ts:
            skipped_old += 1
            continue
        day = _local_date(ts, tz)
        affected.add(day)
        buf.append((user, person_key, config_id, ts, _local_str(ts, tz), day, lon, lat, alt, acc,
                    source, created))
        if len(buf) >= batch:
            _flush()
    _flush()
    return {
        "imported": imported,
        "duplicates": duplicates,
        "skipped": skipped,
        "skipped_old": skipped_old,
        "reasons": reasons,
        "min_ts": file_min_ts,
        "max_ts": file_max_ts,
        "dates": sorted(affected),
    }


# =========================================================================== #
#  速度 / 交通工具                                                              #
# =========================================================================== #
def _classify_speed(value: float | None) -> str:
    """速度 → 交通工具短码。"""
    if value is None:
        return "unknown"
    if value < FOOTPRINT_STATIC_MAX_KMH:
        return "static"
    if value < FOOTPRINT_WALK_MAX_KMH:
        return "walk"
    # v6.7.0：去掉「骑行」档，10~160 km/h 统一归为开车
    if value < FOOTPRINT_CAR_MAX_KMH:
        return "car"
    if value < FOOTPRINT_HSR_MAX_KMH:
        return "hsr"
    return "plane"


def _format_regions(points: list[dict]) -> str:
    """把当天点归并成紧凑的行政区串。

    同一省内按市分组、区县去重；直辖市（市名=省名）不再重复市名；
    跨省时用 "; " 分隔。例：
        陕西省 西安市(未央区,长安区) 宝鸡市(凤翔区,千阳县)
        北京市 东城区,西城区; 上海市 黄浦区
    """
    tree: dict[str, dict[str, set[str]]] = {}
    for point in points:
        prov = (point.get("province") or "").strip()
        if not prov:
            continue
        city = (point.get("city") or "").strip()
        dist = (point.get("district") or "").strip()
        tree.setdefault(prov, {}).setdefault(city, set())
        if dist:
            tree[prov][city].add(dist)

    provinces: list[str] = []
    for prov, cities in sorted(tree.items()):
        city_parts: list[str] = []
        for city, dists in sorted(cities.items()):
            names = ",".join(sorted(dists))
            if city and city != prov:
                city_parts.append(f"{city}({names})" if names else city)
            elif names:
                city_parts.append(names)
        provinces.append(f"{prov} {' '.join(city_parts)}".strip())
    return "; ".join(provinces)


def _normalize_transport(value: Any) -> str:
    """把用户传入的交通工具（短码或中文）规范成短码；无法识别归 other。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if text in FOOTPRINT_TRANSPORT_LABELS:
        return text
    reverse = {label: code for code, label in FOOTPRINT_TRANSPORT_LABELS.items()}
    if text in reverse:
        return reverse[text]
    return "other"


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
    return ordered[idx]


def _fill_speeds(points: list[dict], force: bool = False) -> None:
    """窗口速度（前后各 2 点，共 5 点）；只填空值（force=True 时全填）。"""
    n = len(points)
    half = FOOTPRINT_SPEED_WINDOW_POINTS // 2
    for i in range(n):
        # 地铁补全点的速度在补全时已按「相邻补点位移 / 时间」算好，
        # 不要再走 5 点窗口（窗口里有 30 秒/200 米的点，会算出噪声）
        if (points[i].get("source") or "") == "interpolated":
            continue
        if points[i].get("speed") is not None and not force:
            continue
        lo = max(0, i - half)
        hi = min(n - 1, i + half)
        if hi - lo < 2:  # 至少 3 点，否则时间量化误差太大
            continue
        a, b = points[lo], points[hi]
        dt = int(b["ts"]) - int(a["ts"])
        if dt < FOOTPRINT_MIN_DT_SECONDS:
            continue
        if any(p.get("acc") is not None and float(p["acc"]) > FOOTPRINT_MAX_ACC_M
               for p in points[lo:hi + 1]):
            continue
        dist = _haversine_m(float(a["lon"]), float(a["lat"]), float(b["lon"]), float(b["lat"]))
        speed = dist / dt * 3.6
        if speed > FOOTPRINT_MAX_SPEED_KMH:
            continue
        points[i]["speed"] = round(speed, 1)
        points[i]["_new_speed"] = True


def _merge_short_runs(labels: list[str], stamps: list[int], min_seconds: int) -> list[str]:
    """把短于 min_seconds 的分类段并入相邻段（迭代到稳定）。"""
    if len(labels) <= 1:
        return labels
    result = list(labels)
    for _ in range(5):
        runs: list[list] = []
        i = 0
        while i < len(result):
            j = i
            while j + 1 < len(result) and result[j + 1] == result[i]:
                j += 1
            runs.append([i, j, result[i], stamps[j] - stamps[i]])
            i = j + 1
        merged = False
        for k, (start, end, _label, duration) in enumerate(runs):
            if duration >= min_seconds:
                continue
            prev = runs[k - 1] if k > 0 else None
            nxt = runs[k + 1] if k + 1 < len(runs) else None
            target = None
            if prev and nxt:
                if prev[2] == nxt[2]:
                    target = prev[2]
                else:
                    target = prev[2] if prev[3] >= nxt[3] else nxt[2]
            elif prev:
                target = prev[2]
            elif nxt:
                target = nxt[2]
            if target is None:
                continue
            for x in range(start, end + 1):
                result[x] = target
            merged = True
            break
        if not merged:
            break
    return result


def _get_transport_mode(conn: sqlite3.Connection, user: str) -> str:
    """读该 user 的交通工具判定方式：point（点速度）/ segment（线速度，默认）。"""
    try:
        row = conn.execute(
            f"SELECT transport_mode FROM {_CFG} WHERE user = ? AND enabled = 1 LIMIT 1",
            (user,),
        ).fetchone()
        mode = str(row["transport_mode"] or "").strip().lower() if row else ""
        return mode if mode in ("point", "segment") else "segment"
    except sqlite3.Error:
        return "segment"


def _median_smooth(values: list, window: int) -> list:
    """滑动中位数（边界裁剪）：消除单点速度毛刺。

    走路时 GPS 抖动会让某个点算出 12 km/h，中位数会把它拉回 3~5。
    """
    n = len(values)
    if n == 0 or window <= 1:
        return list(values)
    half = window // 2
    out = []
    for i in range(n):
        seg = [v for v in values[max(0, i - half): min(n, i + half + 1)] if v is not None]
        if not seg:
            out.append(None)
            continue
        seg.sort()
        out.append(seg[len(seg) // 2])
    return out


def _segment_classify(
    labels: list[str], stamps: list[int], speeds: list, min_seconds: int
) -> list[str]:
    """段级修正：长段按「段均速」重分类，短段并入相邻更长的段。

    点速度初判（labels）保留为初始标签，这里只做段内统一与毛刺抹平：
      · 段时长 >= min_seconds → 用该段所有点的原始速度均值重新分类，段内统一；
      · 段时长 <  min_seconds → 并入最近的长段邻居（找不到就沿用原标签）。
    """
    n = len(labels)
    if n == 0:
        return []

    # 1) 按标签切段
    runs: list[dict] = []
    start = 0
    for i in range(1, n):
        if labels[i] != labels[start]:
            runs.append({"start": start, "end": i - 1})
            start = i
    runs.append({"start": start, "end": n - 1})

    # 2) 每段时长 / 原始速度均值
    for seg in runs:
        s, e = seg["start"], seg["end"]
        seg["dur"] = stamps[e] - stamps[s] if e > s else 0
        vals = [speeds[i] for i in range(s, e + 1) if speeds[i] is not None]
        seg["mean"] = (sum(vals) / len(vals)) if vals else None
        seg["label"] = labels[s]

    # 3) 长段：按段均速重分类（段内统一）
    for seg in runs:
        if seg["dur"] >= min_seconds and seg["mean"] is not None:
            new = _classify_speed(seg["mean"])
            if new != "unknown":
                seg["label"] = new

    # 4) 短段：并入最近的长段邻居
    for idx, seg in enumerate(runs):
        if seg["dur"] >= min_seconds or seg["mean"] is None:
            continue
        prev_label = nxt_label = None
        j = idx - 1
        while j >= 0:
            if runs[j]["dur"] >= min_seconds:
                prev_label = runs[j]["label"]
                break
            j -= 1
        j = idx + 1
        while j < len(runs):
            if runs[j]["dur"] >= min_seconds:
                nxt_label = runs[j]["label"]
                break
            j += 1
        if prev_label and nxt_label:
            seg["label"] = prev_label if runs[idx - 1]["dur"] >= runs[idx + 1]["dur"] else nxt_label
        elif prev_label:
            seg["label"] = prev_label
        elif nxt_label:
            seg["label"] = nxt_label

    # 5) 写回
    out = list(labels)
    for seg in runs:
        for i in range(seg["start"], seg["end"] + 1):
            out[i] = seg["label"]
    return out


def _fill_transports(
    points: list[dict], force: bool = False, mode: str = "segment"
) -> None:
    """按速度标注交通工具。

    mode
    ----
    - ``"point"``   点速度：逐点按自身速度分类（不过平滑、不段合并）
    - ``"segment"`` 线速度（段均速，默认）：5 点中位数平滑 → 点级初判 →
                    连续 >= 90 秒的段按「段均速」统一，短段并入相邻长段

    只填 transport 为空的点（force=True 时全填）；manual / interpolated 不动。
    """
    if not points:
        return
    # 按断档切块：块之间不合并
    chunks: list[list[int]] = []
    start = 0
    for i in range(1, len(points)):
        if int(points[i]["ts"]) - int(points[i - 1]["ts"]) > FOOTPRINT_GAP_SECONDS:
            chunks.append(list(range(start, i)))
            start = i
    chunks.append(list(range(start, len(points))))

    min_seconds = int(FOOTPRINT_MIN_SEGMENT_MINUTES * 60)
    for idxs in chunks:
        speeds = [points[i].get("speed") for i in idxs]
        if mode == "point":
            # 点速度：直接用每个点自己的速度分类，不做平滑/段合并
            merged = [_classify_speed(s) for s in speeds]
        else:
            # ① 5 点中位数平滑：抹掉单点 GPS 抖动（走路中间冒出的 12 km/h）
            smoothed = _median_smooth(speeds, FOOTPRINT_SPEED_SMOOTH_WINDOW)
            # ② 点级初判（保留逐点速度判断）
            labels = [_classify_speed(s) for s in smoothed]
            stamps = [int(points[i]["ts"]) for i in idxs]
            # ③ 段级修正：长段按「段均速」统一，短段并入相邻更长段
            merged = _segment_classify(labels, stamps, speeds, min_seconds)
        for pos, idx in enumerate(idxs):
            # 地铁补全点（source='interpolated'）固定是 subway，重算不能改
            if (points[idx].get("source") or "") == "interpolated":
                continue
            # 手工标注（transport_src == 'manual'）永远不动
            if points[idx].get("transport_src") == "manual":
                continue
            if points[idx].get("transport") and not force:
                continue
            # 速度算不出来的点（NULL / 跳点 / 精度差）：一律不写交通工具。
            # 它们会被段合并「并入」相邻段，如果照抄 merged 就会显示成相邻段的
            # car/walk，用户看到「没速度也是 car」就是这个原因。
            if points[idx].get("speed") is None:
                if force and points[idx].get("transport"):
                    points[idx]["transport"] = ""
                    points[idx]["transport_src"] = "auto"
                    points[idx]["_new_transport"] = True
                continue
            label = merged[pos]
            if label in ("static", "unknown"):
                if force and points[idx].get("transport"):
                    points[idx]["transport"] = ""
                    points[idx]["transport_src"] = "auto"
                    points[idx]["_new_transport"] = True
                continue  # 静止/未知不写交通工具
            points[idx]["transport"] = label
            points[idx]["_new_transport"] = True


# =========================================================================== #
#  日汇总重算                                                                  #
# =========================================================================== #
def _recalc_day(
    conn: sqlite3.Connection, user: str, day: str, tz: int, force: bool = False,
    resolver=None, flags: dict | None = None,
) -> dict[str, Any] | None:
    if conn.row_factory is None:  # 兼容外部传入的裸连接
        conn.row_factory = sqlite3.Row
    flags = flags or {}
    do_region = bool(flags.get("region", True))
    do_speed = bool(flags.get("speed", True))
    do_transport = bool(flags.get("transport", True))
    do_daily = bool(flags.get("daily", True))
    do_city = bool(flags.get("city_daily", True))
    rows = conn.execute(
        f"SELECT id, ts, lon, lat, alt, acc, speed, transport, transport_src, source, "
        f"province, city, district, region_checked "
        f"FROM {_PTS} WHERE user = ? AND date = ? ORDER BY ts, id",
        (user, day),
    ).fetchall()
    if not rows:
        conn.execute(f"DELETE FROM {_DAY} WHERE user = ? AND date = ?", (user, day))
        return None

    points = [dict(row) for row in rows]
    # 0) 行政区归属：只处理未查过的点（region_checked=0）
    #    没有 regions.csv（或加载失败）时 lookup_many 返回 None：
    #    保持「未检查」状态，等文件就绪后重算即可补齐，不写入空省市县。
    regions_checked = 0
    regions_filled = 0
    if resolver is not None and do_region:
        pending = [p for p in points if not p.get("region_checked")]
        if pending:
            metas = resolver.lookup_many([
                (float(p["lon"]), float(p["lat"])) for p in pending
            ])
            if metas is not None:
                regions_checked = len(pending)
                regions_filled = sum(1 for meta in metas if meta)
                updates = []
                for point, meta in zip(pending, metas):
                    if meta:
                        point["province"] = meta["province"]
                        point["city"] = meta["city"]
                        point["district"] = meta["district"]
                    else:
                        point["province"] = point["city"] = point["district"] = ""
                    point["region_checked"] = 1
                    updates.append((
                        point["province"], point["city"], point["district"], point["id"],
                    ))
                conn.executemany(
                    f"UPDATE {_PTS} SET province = ?, city = ?, district = ?, "
                    f"region_checked = 1 WHERE id = ?",
                    updates,
                )

    # 1) 速度：只填空值（POST 提交过的 speed 不覆盖）
    if do_speed:
        _fill_speeds(points, force)
    # 2) 交通工具：按配置选「点速度 / 线速度（段均速）」，只填空值（manual 不覆盖）
    if do_transport:
        _fill_transports(points, force, _get_transport_mode(conn, user))

    speed_rows = [(p["speed"], p["id"]) for p in points if p.get("_new_speed")]
    if speed_rows:
        sql = (f"UPDATE {_PTS} SET speed = ? WHERE id = ?" if force
               else f"UPDATE {_PTS} SET speed = ? WHERE id = ? AND speed IS NULL")
        conn.executemany(sql, speed_rows)
    trans_rows = [(p["transport"], p["id"]) for p in points if p.get("_new_transport")]
    if trans_rows:
        sql = (f"UPDATE {_PTS} SET transport = ?, transport_src = 'auto' WHERE id = ?" if force
               else f"UPDATE {_PTS} SET transport = ?, transport_src = 'auto' "
               f"WHERE id = ? AND transport = ''")
        conn.executemany(sql, trans_rows)
    speed_filled = sum(1 for p in points if p.get("_new_speed"))
    transport_filled = sum(1 for p in points if p.get("_new_transport"))
    if not do_daily and not do_city:
        return {
            "user": user, "date": day, "points": len(points), "point_count": len(points),
            "regions_checked": regions_checked, "regions_filled": regions_filled,
            "speed_filled": speed_filled, "transport_filled": transport_filled,
        }

    # 3) 日汇总：里程 = 路径总长（相邻点累加，跳过 >5 分钟断档）
    #    首尾直线另存 direct_m 作参考（用于「净位移」场景）
    #    v6.4.1：同时按「交通方式」拆里程，并单独估算断档里程
    first, last = points[0], points[-1]
    first_ts, last_ts = int(first["ts"]), int(last["ts"])
    path_m = 0.0
    dist_by = {"walk": 0.0, "car": 0.0, "subway": 0.0, "other": 0.0}
    gap_m = 0.0
    prev = points[0]
    # 城市日表聚合（v7.3：粒度细到「日 × 城 × 区县」）
    #   · 点数按 (city, district)
    #   · 里程按 (city, district)，且**同县区**才计入（跨县/跨城跳变谁也不归）
    #   · 分方式里程与 footprint_daily 同口径（walk/car/subway/other/gap）
    city_pts: dict[tuple[str, str], int] = {}
    city_dist: dict[tuple[str, str], float] = {}
    city_dist_by: dict[tuple[str, str], dict[str, float]] = {}
    city_prov: dict[tuple[str, str], str] = {}
    for p in points:
        _c = str(p.get("city") or "").strip()
        if _c:
            _d = str(p.get("district") or "").strip()
            _k = (_c, _d)
            city_pts[_k] = city_pts.get(_k, 0) + 1
            if not city_prov.get(_k):
                city_prov[_k] = str(p.get("province") or "")
    for cur in points[1:]:
        step = int(cur["ts"]) - int(prev["ts"])
        seg = _haversine_m(
            float(prev["lon"]), float(prev["lat"]),
            float(cur["lon"]), float(cur["lat"]),
        )
        # 同县区位移：**前后点同属同一县区**才计入（跨县/跨城跳变谁也不归）
        _cp = str(prev.get("city") or "").strip()
        _cc = str(cur.get("city") or "").strip()
        _dp = str(prev.get("district") or "").strip()
        _dc = str(cur.get("district") or "").strip()
        _same_place = bool(_cp) and _cp == _cc and _dp == _dc
        if 0 < step <= FOOTPRINT_GAP_SECONDS:
            path_m += seg
            tr = str(cur.get("transport") or prev.get("transport") or "").lower()
            if tr == "subway":
                dist_by["subway"] += seg
                _slot = "subway"
            elif tr == "walk":
                dist_by["walk"] += seg
                _slot = "walk"
            elif tr in ("car", "bus", "train", "hsr", "plane", "boat"):
                dist_by["car"] += seg
                _slot = "car"
            else:
                dist_by["other"] += seg
                _slot = "other"
            if _same_place:
                _k = (_cp, _dp)
                city_dist[_k] = city_dist.get(_k, 0.0) + seg
                _bd = city_dist_by.setdefault(_k, {"walk": 0.0, "car": 0.0,
                                                  "subway": 0.0, "other": 0.0})
                _bd[_slot] += seg
        elif step > FOOTPRINT_GAP_SECONDS:
            gap_m += seg
            if _same_place:
                # 断档里程也归到所在县区（与 footprint_daily 的 gap_m 口径一致）
                _k = (_cp, _dp)
                city_dist[_k] = city_dist.get(_k, 0.0) + seg
                _bd = city_dist_by.setdefault(_k, {"walk": 0.0, "car": 0.0,
                                                  "subway": 0.0, "other": 0.0})
                _bd["gap"] = _bd.get("gap", 0.0) + seg
        prev = cur
    dist = path_m
    direct_m = _haversine_m(
        float(first["lon"]), float(first["lat"]), float(last["lon"]), float(last["lat"])
    )
    duration = last_ts - first_ts
    avg_speed = round(dist / duration * 3.6, 1) if duration > 0 else 0.0

    speeds = [float(p["speed"]) for p in points if p.get("speed") is not None]
    max_speed = round(_p95(speeds), 1) if speeds else 0.0

    # 移动时长：速度 >= 静止阈值，或位移 >= 10 米（堵车时速度接近 0 但车在动）
    moving_seconds = 0
    for a, b in zip(points, points[1:]):
        dt = int(b["ts"]) - int(a["ts"])
        if dt <= 0 or dt > FOOTPRINT_GAP_SECONDS:
            continue
        sa, sb = a.get("speed"), b.get("speed")
        if sa is not None and sb is not None and min(sa, sb) >= FOOTPRINT_STATIC_MAX_KMH:
            moving_seconds += dt
            continue
        moved = _haversine_m(
            float(a["lon"]), float(a["lat"]), float(b["lon"]), float(b["lat"])
        )
        if moved >= 10.0:
            moving_seconds += dt
    moving_minutes = round(moving_seconds / 60)

    transports = ",".join(sorted({
        p["transport"] for p in points if p.get("transport")
    }))
    regions = _format_regions(points)

    if do_daily:
        conn.execute(
            f"INSERT OR REPLACE INTO {_DAY} (user, date, start_ts, end_ts, start_time, end_time, "
            "start_lon, start_lat, end_lon, end_lat, point_count, distance_m, direct_m, "
            "updated_at, avg_speed_kmh, max_speed_kmh, moving_minutes, transports, regions, "
            "distance_walk_m, distance_car_m, distance_other_m, distance_gap_m) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user, day, first_ts, last_ts, _local_str(first_ts, tz), _local_str(last_ts, tz),
             float(first["lon"]), float(first["lat"]), float(last["lon"]), float(last["lat"]),
             len(points), round(dist, 3), round(direct_m, 3), _now_str(tz), avg_speed,
             max_speed, moving_minutes, transports, regions,
             round(dist_by["walk"], 3), round(dist_by["car"], 3),
             round(dist_by["other"], 3), round(gap_m, 3)),
        )
    # 城市日表：该日各「城 × 区县」的点数 / 同县位移 / 分方式里程
    # （供「到访城市」「城市/区县汇总」等接口直接 GROUP BY 读取，无需回表扫原始点）
    city_count = 0
    if do_city:
        try:
            conn.execute(f"DELETE FROM {_CDAY} WHERE user = ? AND date = ?", (user, day))
            city_rows = []
            for _k in sorted(set(city_pts) | set(city_dist)):
                _c, _d = _k
                _bd = city_dist_by.get(_k, {})
                city_rows.append((
                    user, day, _c, city_prov.get(_k, ""), _d,
                    int(city_pts.get(_k, 0)),
                    round(float(city_dist.get(_k, 0.0)), 3),
                    round(float(_bd.get("walk", 0.0)), 3),
                    round(float(_bd.get("car", 0.0)), 3),
                    round(float(_bd.get("subway", 0.0)), 3),
                    round(float(_bd.get("other", 0.0)), 3),
                    round(float(_bd.get("gap", 0.0)), 3),
                ))
            if city_rows:
                conn.executemany(
                    f"INSERT OR REPLACE INTO {_CDAY} (user, date, city, province, district, "
                    "point_count, distance_m, distance_walk_m, distance_car_m, "
                    "distance_subway_m, distance_other_m, distance_gap_m) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    city_rows,
                )
                city_count = len(city_rows)
        except sqlite3.Error as _exc:
            _log("warning", "[footprint] 城市日表写入失败 user=%s date=%s: %s",
                 user, day, _exc)

    return {
        "user": user, "date": day,
        "start_ts": first_ts, "end_ts": last_ts,
        "start_time": _local_str(first_ts, tz), "end_time": _local_str(last_ts, tz),
        "start_lon": float(first["lon"]), "start_lat": float(first["lat"]),
        "end_lon": float(last["lon"]), "end_lat": float(last["lat"]),
        "points": len(points), "point_count": len(points),
        "distance_m": round(dist, 3),
        "direct_m": round(direct_m, 3),
        "distance_walk_m": round(dist_by["walk"], 3),
        "distance_car_m": round(dist_by["car"], 3),
        "distance_subway_m": round(dist_by["subway"], 3),
        "distance_other_m": round(dist_by["other"], 3),
        "distance_gap_m": round(gap_m, 3),
        "avg_speed_kmh": avg_speed, "max_speed_kmh": max_speed,
        "moving_minutes": moving_minutes, "transports": transports, "regions": regions,
        "regions_checked": regions_checked, "regions_filled": regions_filled,
        "speed_filled": speed_filled, "transport_filled": transport_filled,
        "city_rows": city_count, "city_off": 0 if do_city else 1,
    }


def _recalc_days(
    conn: sqlite3.Connection, pairs: list[tuple[str, str]], tz: int, force: bool = False,
    resolver=None, commit_every: int = 0, flags: dict | None = None,
) -> list[dict]:
    """逐天重算；commit_every>0 时每 N 天提交一次（避免长事务持写锁）。"""
    done: list[dict] = []
    total = len(pairs)
    for index, (user, day) in enumerate(pairs, 1):
        row = _recalc_day(conn, user, day, tz, force, resolver, flags)
        if row:
            done.append(row)
        if commit_every and index % commit_every == 0 and index < total:
            conn.commit()
    return done


def _recalc_stats(done: list[dict]) -> dict[str, int]:
    """汇总一次重算的补全统计（供日志 / 接口返回）。"""
    return {
        "days": len(done or []),
        "regions_checked": sum(int(x.get("regions_checked") or 0) for x in (done or [])),
        "regions_filled": sum(int(x.get("regions_filled") or 0) for x in (done or [])),
        "speed_filled": sum(int(x.get("speed_filled") or 0) for x in (done or [])),
        "transport_filled": sum(int(x.get("transport_filled") or 0) for x in (done or [])),
        "city_rows": sum(int(x.get("city_rows") or 0) for x in (done or [])),
        "city_off_days": sum(int(x.get("city_off") or 0) for x in (done or [])),
    }


def _log_recalc_summary(prefix: str, done: list[dict]) -> dict[str, int]:
    """把一次重算的摘要写入本地日志（日志查看页可见；统一格式，避免逐点刷屏）。"""
    st = _recalc_stats(done)
    if st["days"] <= 0:
        return st
    _log(
        "info",
        "[footprint] %s：%d 天（行政区补全 %d/%d 点，速度补全 %d 点，交通补全 %d 点，"
        "城市日表 %d 行%s）",
        prefix, st["days"], st["regions_filled"], st["regions_checked"],
        st["speed_filled"], st["transport_filled"], st["city_rows"],
        ("，%d 天未启用" % st["city_off_days"]) if st.get("city_off_days") else "",
    )
    return st


def _auto_bool(raw: Any, default: bool = True) -> bool:
    if raw is None:
        return default
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "")


def get_auto_maintain_flags(db_path: str) -> dict[str, bool]:
    """读取逐项自动计算设置（行政区/速度/交通/日汇总/城市日表，默认全开）。"""
    try:
        from ..settings.app_settings import get_value
        legacy = _auto_bool(get_value(db_path, FOOTPRINT_AUTO_MAINTAIN_KEY, "1"), True)
        out: dict[str, bool] = {}
        for name, key in FOOTPRINT_AUTO_FLAG_KEYS.items():
            raw = get_value(db_path, key, "")
            out[name] = legacy if raw == "" else _auto_bool(raw, legacy)
        return out
    except Exception:  # noqa: BLE001
        return {name: True for name in FOOTPRINT_AUTO_FLAG_KEYS}


def set_auto_maintain_flags(db_path: str, flags: dict) -> dict[str, bool]:
    """保存逐项自动计算设置（只写传入的项；返回完整结果）。"""
    from ..settings.app_settings import set_value
    current = get_auto_maintain_flags(db_path)
    for name, key in FOOTPRINT_AUTO_FLAG_KEYS.items():
        if name in (flags or {}):
            current[name] = _auto_bool(flags.get(name), current.get(name, True))
            set_value(db_path, key, "1" if current[name] else "0")
    return current


def get_auto_maintain(db_path: str) -> bool:
    """兼容旧接口：任一自动计算项开启即返回 True。"""
    return any(get_auto_maintain_flags(db_path).values())


def set_auto_maintain(db_path: str, enabled: bool) -> bool:
    """兼容旧接口：统一设置所有自动计算项。"""
    val = bool(enabled)
    flags = {name: val for name in FOOTPRINT_AUTO_FLAG_KEYS}
    set_auto_maintain_flags(db_path, flags)
    return val


def get_auto_backfill_setting(db_path: str) -> dict:
    """足迹新数据 → 延迟自动回填健康/通讯/账单 设置（默认开，5 分钟）。"""
    from ..settings.app_settings import get_value
    enabled = True
    delay = FOOTPRINT_AUTO_BACKFILL_DEFAULT_DELAY_MIN
    try:
        raw_en = get_value(db_path, FOOTPRINT_AUTO_BACKFILL_KEY, "")
        if raw_en != "":
            enabled = _auto_bool(raw_en, True)
        raw_delay = str(get_value(db_path, FOOTPRINT_AUTO_BACKFILL_DELAY_KEY, "") or "").strip()
        if raw_delay:
            delay = int(float(raw_delay))
    except Exception:  # noqa: BLE001
        pass
    delay = max(1, min(FOOTPRINT_AUTO_BACKFILL_MAX_DELAY_MIN, int(delay or 5)))
    return {"enabled": bool(enabled), "delay_min": delay}


def set_auto_backfill_setting(db_path: str, patch: dict) -> dict:
    """保存延迟自动回填设置（只写传入的项；返回完整结果）。"""
    from ..settings.app_settings import set_value
    cur = get_auto_backfill_setting(db_path)
    if isinstance(patch, dict):
        if "enabled" in patch:
            cur["enabled"] = _auto_bool(patch.get("enabled"), cur["enabled"])
            set_value(db_path, FOOTPRINT_AUTO_BACKFILL_KEY, "1" if cur["enabled"] else "0")
        if "delay_min" in patch and patch.get("delay_min") not in (None, ""):
            try:
                val = int(float(patch.get("delay_min")))
            except (TypeError, ValueError):
                val = cur["delay_min"]
            cur["delay_min"] = max(
                1, min(FOOTPRINT_AUTO_BACKFILL_MAX_DELAY_MIN, val)
            )
            set_value(db_path, FOOTPRINT_AUTO_BACKFILL_DELAY_KEY, str(cur["delay_min"]))
    return cur


# =========================================================================== #
#  文件扫描                                                                    #
# =========================================================================== #
def _list_candidate_files(root: str, exts: list[str]) -> list[str]:
    """列出 root 与其一层子目录里的候选文件（不递归更深、跳过隐藏文件）。"""
    found: list[str] = []

    def _take(base: str) -> None:
        try:
            with os.scandir(base) as it:
                for entry in it:
                    if entry.name.startswith(".") or entry.name.endswith(".processing"):
                        continue
                    try:
                        if entry.is_file(follow_symlinks=False):
                            if os.path.splitext(entry.name)[1].lower() in exts:
                                found.append(entry.path)
                    except OSError:
                        continue
        except OSError:
            return

    _take(root)
    try:
        with os.scandir(root) as it:
            for entry in it:
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        _take(entry.path)
                except OSError:
                    continue
    except OSError as exc:
        _LOGGER.debug("footprint.py:829 忽略异常: %s", exc)
    return found


def _cleanup_empty_dirs(path: str, stop_at: str) -> None:
    """删除处理完文件后留下的空子目录（只往上删到 stop_at 为止）。"""
    cur = os.path.dirname(os.path.abspath(path))
    stop = os.path.abspath(stop_at)
    while cur.startswith(stop + os.sep):
        try:
            if os.listdir(cur):
                return
            os.rmdir(cur)
        except OSError:
            return
        cur = os.path.dirname(cur)


def _fmt_ts(ts, tz: int = 8) -> str:
    """时间戳 → `MM-DD HH:MM`（日志用；非法/0 返回 `-`）。"""
    try:
        t = int(ts)
    except (TypeError, ValueError):
        return "-"
    if t <= 0:
        return "-"
    try:
        return (datetime.utcfromtimestamp(t) + timedelta(hours=tz)).strftime("%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return "-"


def _tail_max_ts(path: str, tail_bytes: int = 8192) -> int:
    """读文件尾部若干字节，取其中最大的 ts（用于判断"这文件有没有比库里更新的数据"）。

    只读尾部：done/ 里可能积压几百个历史文件，全读太贵；追加型文件的"最新点"
    一定在末尾。尾部第一行常是半截，解析失败自动跳过。
    """
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(max(0, size - tail_bytes))
            chunk = fh.read()
    except OSError:
        return 0
    best = 0
    for raw in chunk.split(b"\n"):
        head = raw.split(b",")[0].strip()
        if not head:
            continue
        try:
            ts = int(float(head))
        except (TypeError, ValueError):
            continue
        if ts > 10 ** 12:  # 毫秒
            ts //= 1000
        if ts > best:
            best = ts
    return best


def _warn_done_backlog(
    conn: sqlite3.Connection, cfg: dict, root: str, done_name: str, tz: int,
    limit: int = 3,
) -> None:
    """巡检 done/：里面若有"比库里最新点还新"的文件，说明它从没被导入过。

    典型成因：文件被放错目录（直接落进 done/），或被覆盖后残留。
    这类数据静默丢失、界面上完全看不出来 —— 至少要在日志里喊一声。
    """
    done_dir = os.path.join(root, done_name)
    if not os.path.isdir(done_dir):
        return
    try:
        names = [os.path.join(done_dir, n) for n in os.listdir(done_dir)]
        files = sorted(
            [p for p in names if os.path.isfile(p)],
            key=lambda p: os.path.getmtime(p),
            reverse=True,
        )[:limit]
    except OSError:
        return
    if not files:
        return
    try:
        row = conn.execute(
            f"SELECT COALESCE(MAX(ts), 0) FROM {_PTS} "
            "WHERE user = ? AND source != 'interpolated'",
            (cfg["user"],),
        ).fetchone()
        db_max = int((row[0] if row else 0) or 0)
    except sqlite3.Error:
        return
    for p in files:
        last_ts = _tail_max_ts(p)
        if last_ts > db_max:
            _log(
                "warning",
                "[footprint] done/ 里的 %s 最新点(%s)比库里(%s)还新 —— 它没被导入过，"
                "可能是文件放错目录；移回 %s 即可补录",
                os.path.basename(p), _fmt_ts(last_ts, tz), _fmt_ts(db_max, tz),
                cfg.get("watch_dir"),
            )


def _resolve_file_mode(cfg: dict, max_ts: int, tz: int) -> str:
    """按**用户配置**决定文件收尾方式（keep / move / delete）。

    ⚠️ **不要按"当天"做任何特例。**

    这些文件是**接口上传型**（一次性完整文件），不是采集端持续追加：

        上传 → 后端导入 → 必须立刻按配置收尾

    若把"内容属于今天"的文件强行 keep：
      · 下一次上传会**覆盖同名文件**，后端又要全量重读一遍（几十 KB 白白解析）；
      · `done/` 永远收不到归档 —— 用户配了「移动到 done」却看不到文件被移走；
      · 上传端若按"文件还在就跳过"，会直接卡住后续上传。

    防"读到半截"靠的是**稳定性检查**（`_scan_config` 里 `mtime` 距今
    < `FOOTPRINT_FILE_STABLE_SECONDS` 则本轮跳过），不是靠"当天不动"。

    `max_ts` / `tz` 保留在签名里：将来若要按内容日期做特例（例如"补历史数据
    自动改名"），在这里加分支即可，调用方不用动。
    """
    mode = str(cfg.get("file_mode") or "keep").lower()
    if mode not in ("keep", "move", "delete"):
        mode = "keep"
    return mode


def _import_file(
    conn: sqlite3.Connection, cfg: dict, path: str, rel_path: str, tz: int,
    dry_run: bool = False, st=None,
) -> dict[str, Any]:
    """导入单个文件（含删除/移动/保留三种收尾）。

    ``dry_run=True``：只解析入库（由调用方 rollback），不动源文件、不记文件表。
    ``st``：调用方已 stat 过的结果。传进来可避免"stat 一次、导入时再 stat 一次"
    之间的文件变化（TOCTOU），也让写入 footprint_files 的 size/mtime 与实际读取的一致。
    """
    # append 模式：只导入「该 user 真实点最新时间」之后的点
    # （补点 source='interpolated' 不算最新，否则补到晚间的补点会把白天真实点挡掉）
    import_mode = str(cfg.get("import_mode") or "append").lower()
    min_ts = 0
    if import_mode == "append":
        try:
            row = conn.execute(
                f"SELECT COALESCE(MAX(ts), 0) FROM {_PTS} "
                "WHERE user = ? AND source != 'interpolated'",
                (cfg["user"],),
            ).fetchone()
            min_ts = int((row[0] if row else 0) or 0)
        except sqlite3.Error:
            min_ts = 0
    try:
        # 用调用方 stat 的结果（没有才自己 stat）：避免两次 stat 之间文件变化，
        # 也保证写进 footprint_files 的 size/mtime 与实际读到的一致
        if st is None:
            st = os.stat(path)
        result = _insert_lines(
            conn, cfg["user"], cfg["id"], f"file:{os.path.basename(path)}",
            _iter_file_lines(path), tz, min_ts=min_ts,
            person_key=str(cfg.get("person_key") or cfg["user"]),
        )
    except Exception as exc:  # noqa: BLE001
        return {"error": _safe_error(exc), "imported": 0, "duplicates": 0, "skipped": 0, "dates": []}

    if not dry_run:
        # skipped_old / min_ts / max_ts 一并落库：
        #   只记 imported 时，"imported=0/dup=0/skip=0" 无法区分"空文件"和
        #   "644 条全是旧数据被 append 游标挡掉" —— 排查时只能靠猜（2026-12-03 就卡在这）。
        conn.execute(
            f"INSERT INTO {_FILES} (config_id, rel_path, size, mtime, imported, duplicates, "
            "skipped, skipped_old, min_ts, max_ts, error, processed_at, content_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?) "
            "ON CONFLICT(config_id, rel_path) DO UPDATE SET size = excluded.size, "
            "mtime = excluded.mtime, imported = excluded.imported, "
            "duplicates = excluded.duplicates, skipped = excluded.skipped, "
            "skipped_old = excluded.skipped_old, min_ts = excluded.min_ts, "
            "max_ts = excluded.max_ts, error = '', "
            "processed_at = excluded.processed_at, content_hash = excluded.content_hash",
            (cfg["id"], rel_path, int(st.st_size), float(st.st_mtime), result["imported"],
             result["duplicates"], result["skipped"], result["skipped_old"],
             int(result["min_ts"] or 0), int(result["max_ts"] or 0),
             _now_str(tz), _file_fingerprint(path, st)),
        )

    # 收尾：按**内容里的最新日期**决定（要导入后才知道 max_ts，所以放在这里）
    mode = "keep" if dry_run else _resolve_file_mode(cfg, result.get("max_ts"), tz)
    if mode == "delete":
        try:
            os.remove(path)
        except OSError as exc:
            _log("warning", "[footprint] 删除失败 %s: %s（文件留在原地）", rel_path, exc)
        _cleanup_empty_dirs(path, cfg["_root"])
    elif mode == "move":
        done = os.path.join(os.path.dirname(path), cfg["done_subdir"])
        try:
            os.makedirs(done, exist_ok=True)
            dst = os.path.join(done, os.path.basename(path))
            # done 里已有同名文件：加时间戳后缀，不覆盖历史（用户会反复上传同名文件）
            if os.path.exists(dst):
                stem, ext = os.path.splitext(os.path.basename(path))
                dst = os.path.join(
                    done, f"{stem}_{datetime.now().strftime('%Y%m%d_%H%M%S')}{ext}"
                )
            os.replace(path, dst)
        except OSError as exc:
            # 归档失败不能只打 debug：文件会留在原地、下轮重复读取，
            # 用户完全看不到（表现为"扫描一直在跑但没新数据"）
            _log("warning", "[footprint] 归档失败 %s: %s（文件留在原地）", rel_path, exc)
    return {**result, "error": ""}


def _scan_config(
    conn: sqlite3.Connection, cfg: dict, config_dir: str, tz: int,
) -> dict[str, Any]:
    """扫描一个配置；返回统计（不抛异常）。"""
    # 未配置监控目录且启用了 POST / 实体监听时，文件扫描为空属正常，不是错误
    if not str(cfg.get("watch_dir") or "").strip() and (cfg.get("allow_post") or cfg.get("entity_id")):
        return {"error": "", "files": 0, "imported": 0, "duplicates": 0, "skipped": 0,
                "dates": []}
    root, err = _resolve_watch_dir(config_dir, cfg["watch_dir"])
    if err:
        return {"error": err, "files": 0, "imported": 0, "duplicates": 0, "skipped": 0,
                "dates": []}
    exts = _normalize_exts(cfg["watch_exts"])
    cfg = dict(cfg, _root=root)
    done_name = str(cfg.get("done_subdir") or "done").strip("/")
    paths = [
        path for path in _list_candidate_files(root, exts)
        if done_name not in os.path.relpath(path, root).replace(os.sep, "/").split("/")[:-1]
    ]
    # 截断必须留痕：目录里积压超过上限时，用户只会看到"扫描在跑但没进展"
    if len(paths) > FOOTPRINT_MAX_FILES_PER_SCAN:
        _log(
            "warning",
            "[footprint] 待处理文件 %d 个，本轮只处理前 %d 个（其余下一轮继续）",
            len(paths), FOOTPRINT_MAX_FILES_PER_SCAN,
        )
    totals: dict[str, Any] = {
        "error": "", "files": 0, "imported": 0, "duplicates": 0,
        "skipped": 0, "skipped_old": 0, "dates": set(),
    }
    now = time.time()
    for path in paths[:FOOTPRINT_MAX_FILES_PER_SCAN]:
        try:
            st = os.stat(path)
        except OSError:
            continue
        # 【稳定性】mtime 距今不足 N 秒 → 认为还在被追加，本轮跳过。
        # 采集端是"边采边追加"，撞上写入瞬间会读到半截数据；虽然 append 游标
        # 能兜住重复，但"半截文件被移走"会打断采集（当天剩余数据丢失）。
        if now - float(st.st_mtime) < FOOTPRINT_FILE_STABLE_SECONDS:
            continue
        rel = os.path.relpath(path, config_dir).replace(os.sep, "/")
        row = conn.execute(
            f"SELECT size, mtime, content_hash FROM {_FILES} "
            "WHERE config_id = ? AND rel_path = ?",
            (cfg["id"], rel),
        ).fetchone()
        if row and int(row["size"]) == int(st.st_size) and abs(float(row["mtime"]) - st.st_mtime) < 0.001:
            old_hash = str(row["content_hash"] or "")
            new_hash = _file_fingerprint(path, st)
            if not old_hash:
                # 老记录没有指纹：补一次（本次仍跳过，避免升级后把历史文件全部重导）
                if new_hash:
                    conn.execute(
                        f"UPDATE {_FILES} SET content_hash = ? "
                        "WHERE config_id = ? AND rel_path = ?",
                        (new_hash, cfg["id"], rel),
                    )
                    conn.commit()
                continue
            if not new_hash or old_hash == new_hash:
                continue   # 内容也没变 -> 跳过
            # 内容变了（同名文件被覆盖）-> 继续导入
        result = _import_file(conn, cfg, path, rel, tz, st=st)
        totals["files"] += 1
        totals["imported"] += result["imported"]
        totals["duplicates"] += result["duplicates"]
        totals["skipped"] += result["skipped"]
        totals["skipped_old"] += result.get("skipped_old", 0)
        totals["dates"].update(result["dates"])
        if result["error"]:
            totals["error"] = result["error"]
            _log("warning", "[footprint] 导入失败 %s: %s", rel, result["error"])
        elif result["imported"]:
            # 有新数据才打 info（每次新增都值得看）
            _log(
                "info",
                "[footprint] %s size=%d ts=%s..%s imported=%d skipped_old=%d dup=%d skip=%d",
                rel, int(st.st_size),
                _fmt_ts(result.get("min_ts"), tz), _fmt_ts(result.get("max_ts"), tz),
                result["imported"], result.get("skipped_old", 0),
                result["duplicates"], result["skipped"],
            )
        elif result.get("skipped_old"):
            # 全是旧数据：降为 debug。采集端整天在追加同一个文件，
            # 每次扫描都会命中"全部已入库"，打 info 会 60 秒一条刷屏，
            # 反而把真正的异常淹掉（汇总行里仍有 skipped_old 总数）。
            _log(
                "debug",
                "[footprint] %s 无新数据 ts=%s..%s skipped_old=%d（已全部入库）",
                rel, _fmt_ts(result.get("min_ts"), tz),
                _fmt_ts(result.get("max_ts"), tz), result.get("skipped_old", 0),
            )
            reasons = result.get("reasons") or {}
            if any(reasons.values()):
                _log(
                    "warning",
                    "[footprint] %s 有 %d 行解析失败（format=%d time=%d range=%d）",
                    rel, result["skipped"], reasons.get("format", 0),
                    reasons.get("time", 0), reasons.get("range", 0),
                )
    totals["dates"] = sorted(totals["dates"])
    # done/ 巡检：发现"比库里还新"的文件就告警（文件放错目录的唯一发现途径）
    try:
        _warn_done_backlog(conn, cfg, root, done_name, tz)
    except Exception as exc:  # noqa: BLE001
        _log("debug", "[footprint] done 巡检跳过: %s", exc)
    return totals


def _has_pending_files(db_path: str, config_dir: str, tz: int) -> bool:
    """轻量检查：是否有「新文件 / 已变化」尚未处理（10 秒自动扫描用）。

    只做目录扫描 + 与 footprint_files 记录比对，不解析文件。
    """
    conn = _db(db_path)
    try:
        # 不再每次巡检都建表/跑迁移：表由 _ensure_db 在启动时建好；
        # 这里只是 10 秒一次的轻量探测，表不存在直接当「没有待处理文件」。
        try:
            configs = [dict(row) for row in conn.execute(
                f"SELECT * FROM {_CFG} WHERE enabled = 1"
            ).fetchall()]
        except sqlite3.OperationalError:
            return False
        for cfg in configs:
            root, err = _resolve_watch_dir(config_dir, cfg["watch_dir"])
            if err:
                continue
            exts = _normalize_exts(cfg["watch_exts"])
            known = {
                row["rel_path"]: (
                    int(row["size"]), float(row["mtime"]), str(row["content_hash"] or "")
                )
                for row in conn.execute(
                    f"SELECT rel_path, size, mtime, content_hash FROM {_FILES} "
                    "WHERE config_id = ?",
                    (cfg["id"],),
                ).fetchall()
            }
            done_name = str(cfg.get("done_subdir") or "done").strip("/")
            for path in _list_candidate_files(root, exts):
                parts = os.path.relpath(path, root).replace(os.sep, "/").split("/")
                if done_name in parts[:-1]:
                    continue
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                rel = os.path.relpath(path, config_dir).replace(os.sep, "/")
                prev = known.get(rel)
                if (prev is None
                        or prev[0] != int(st.st_size)
                        or abs(prev[1] - st.st_mtime) > 0.001):
                    return True
                # 大小/时间都没变，还要比内容指纹（同名文件被覆盖成等长内容）。
                # 老记录**没有指纹**时也必须返回 True —— 交给 _scan_config 去补一次；
                # 否则"等长覆盖"在老记录上第一次必然漏检（补指纹那轮被 continue 掉了）。
                if not prev[2]:
                    return True
                if prev[2] != _file_fingerprint(path, st):
                    return True
        return False
    finally:
        conn.close()


def _scan_sync(db_path: str, config_dir: str, tz: int, only_id: str | None = None,
               auto_flags: dict | None = None) -> dict:
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        sql = f"SELECT * FROM {_CFG} WHERE enabled = 1"
        params: tuple = ()
        if only_id:
            sql += " AND id = ?"
            params = (only_id,)
        configs = [dict(row) for row in conn.execute(sql, params).fetchall()]
        out: dict[str, Any] = {"configs": 0, "files": 0, "imported": 0, "duplicates": 0,
                               "skipped": 0, "errors": [], "dates": [],
                               "imported_dates": []}
        affected: set[tuple[str, str]] = set()
        imported_dates: set[str] = set()
        for cfg in configs:
            res = _scan_config(conn, cfg, config_dir, tz)
            out["configs"] += 1
            out["files"] += res["files"]
            out["imported"] += res["imported"]
            out["duplicates"] += res["duplicates"]
            out["skipped"] += res["skipped"]
            if res.get("imported"):
                imported_dates.update(res.get("dates") or [])
            if res["error"]:
                out["errors"].append(f"{cfg['id']}: {res['error']}")
            for day in res["dates"]:
                affected.add((cfg["user"], day))
            conn.execute(
                f"UPDATE {_CFG} SET last_scan_at = ?, last_error = ? WHERE id = ?",
                (_now_str(tz), res["error"], cfg["id"]),
            )
        flags = auto_flags if auto_flags is not None else {
            name: True for name in FOOTPRINT_AUTO_FLAG_KEYS}
        any_flag = any(bool(v) for v in flags.values())
        if affected and any_flag:
            use_resolver = bool(flags.get("region", True))
            resolver = get_resolver(config_dir) if use_resolver else None
            # 重算天数多时先喊一声：导入 30 万点的历史文件会重算几百天，
            # 期间持有写锁，用户看到的是"扫描一直在跑"却没有任何输出
            if len(affected) > 30:
                _log("info", "[footprint] 开始重算 %d 天（分批提交）", len(affected))
            done = _recalc_days(
                conn, sorted(affected), tz, resolver=resolver, commit_every=30, flags=flags
            )
            out["dates"] = sorted({item["date"] for item in done})
            out["recalc"] = len(done)
            out["recalc_stats"] = _log_recalc_summary("导入后自动重算", done)
        elif affected:
            out["recalc_skipped"] = len(affected)
            out["affected_pairs"] = [[u, d] for u, d in sorted(affected)]
            _log(
                "info",
                "[footprint] 已导入新点 %d 天，但自动计算已全部关闭：暂不计算行政区/日汇总，"
                "可在「维护」中手动重算或在自动计算设置中重新开启",
                len(affected),
            )
        conn.commit()
        out["imported_dates"] = sorted(imported_dates)
        return out
    finally:
        conn.close()


# =========================================================================== #
#  查询同步函数                                                                #
# =========================================================================== #
def _configs_list(db_path: str) -> list[dict]:
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        rows = []
        for row in conn.execute(f"SELECT * FROM {_CFG} ORDER BY id").fetchall():
            item = dict(row)
            item["point_count"] = conn.execute(
                f"SELECT COUNT(*) FROM {_PTS} WHERE user = ?", (item["user"],)
            ).fetchone()[0]
            item["day_count"] = conn.execute(
                f"SELECT COUNT(*) FROM {_DAY} WHERE user = ?", (item["user"],)
            ).fetchone()[0]
            # 首日 / 最后一日（按该 user 的点表算，口径和用户表一致）
            rng = conn.execute(
                f"SELECT MIN(date) AS first_date, MAX(date) AS last_date "
                f"FROM {_PTS} WHERE user = ?", (item["user"],)
            ).fetchone()
            item["first_date"] = (rng["first_date"] if rng else "") or ""
            item["last_date"] = (rng["last_date"] if rng else "") or ""
            rows.append(item)
        return rows
    finally:
        conn.close()


def _configs_raw(db_path: str, only_enabled: bool = False) -> list[dict]:
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        sql = f"SELECT * FROM {_CFG}"
        if only_enabled:
            sql += " WHERE enabled = 1"
        return [dict(row) for row in conn.execute(sql + " ORDER BY id").fetchall()]
    finally:
        conn.close()


def _save_config(db_path: str, cfg: dict, tz: int) -> None:
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        now = _now_str(tz)
        old = conn.execute(f"SELECT post_token FROM {_CFG} WHERE id = ?", (cfg["id"],)).fetchone()
        exists = bool(old)
        post_token = (old["post_token"] if old and old["post_token"] else "") or secrets.token_urlsafe(24)
        conn.execute(
            f"INSERT INTO {_CFG} (id, name, user, person_key, enabled, watch_dir, watch_exts, file_mode, "
            "done_subdir, allow_post, post_token, subway_file, transport_mode, source_type, entity_id, "
            "min_interval_sec, min_distance_m, filter_mode, import_mode, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, user = excluded.user, "
            "person_key = excluded.person_key, "
            "enabled = excluded.enabled, watch_dir = excluded.watch_dir, "
            "watch_exts = excluded.watch_exts, file_mode = excluded.file_mode, "
            "done_subdir = excluded.done_subdir, allow_post = excluded.allow_post, "
            "post_token = excluded.post_token, "
            "subway_file = excluded.subway_file, "
            "transport_mode = excluded.transport_mode, "
            "source_type = excluded.source_type, entity_id = excluded.entity_id, "
            "min_interval_sec = excluded.min_interval_sec, "
            "min_distance_m = excluded.min_distance_m, "
            "filter_mode = excluded.filter_mode, "
            "import_mode = excluded.import_mode, "
            "updated_at = excluded.updated_at",
            (cfg["id"], cfg["name"], cfg["user"],
             str(cfg.get("person_key") or cfg["user"]),
             cfg["enabled"], cfg["watch_dir"],
             cfg["watch_exts"], cfg["file_mode"], cfg["done_subdir"],
             int(cfg.get("allow_post", 0)), post_token, cfg.get("subway_file", "") or "",
             cfg.get("transport_mode", "segment") or "segment",
             cfg.get("source_type", "file") or "file", cfg.get("entity_id", "") or "",
             int(cfg.get("min_interval_sec", 10)), int(cfg.get("min_distance_m", 100)),
             cfg.get("filter_mode", "and") or "and",
             cfg.get("import_mode", "append") or "append", now, now),
        )
        conn.commit()
        if exists:
            _log("info", "[footprint] 配置已更新 id=%s user=%s", cfg["id"], cfg["user"])
        else:
            _log("info", "[footprint] 配置已创建 id=%s user=%s", cfg["id"], cfg["user"])
    finally:
        conn.close()


def _rotate_post_token(db_path: str, cfg_id: str) -> str:
    """重置某个配置的 POST 上报 token（与个人账单同口径），返回新 token。"""
    token = secrets.token_urlsafe(24)
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        cur = conn.execute(f"UPDATE {_CFG} SET post_token = ? WHERE id = ?", (token, cfg_id))
        conn.commit()
        return token if cur.rowcount else ""
    finally:
        conn.close()


def _delete_config(db_path: str, cfg_id: str, keep_data: bool) -> dict:
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        row = conn.execute(f"SELECT user FROM {_CFG} WHERE id = ?", (cfg_id,)).fetchone()
        if not row:
            return {"ok": False, "error": "配置不存在"}
        user = row["user"]
        conn.execute(f"DELETE FROM {_CFG} WHERE id = ?", (cfg_id,))
        if not keep_data and user:
            conn.execute(f"DELETE FROM {_PTS} WHERE user = ?", (user,))
            conn.execute(f"DELETE FROM {_DAY} WHERE user = ?", (user,))
        conn.execute(f"DELETE FROM {_FILES} WHERE config_id = ?", (cfg_id,))
        conn.commit()
        return {"ok": True, "user": user}
    finally:
        conn.close()


def _periods(db_path: str, user: str | None) -> dict:
    conn = _db(db_path)
    try:
        where = "WHERE user = ?" if user else ""
        params: tuple = (user,) if user else ()
        years = [dict(row) for row in conn.execute(
            f"SELECT substr(date,1,4) AS year, COUNT(*) AS days, SUM(point_count) AS point_count, "
            f"SUM(distance_m) AS distance_m FROM {_DAY} {where} GROUP BY year ORDER BY year",
            params,
        ).fetchall()]
        months = [dict(row) for row in conn.execute(
            f"SELECT substr(date,1,4) AS year, substr(date,6,2) AS month, COUNT(*) AS days, "
            f"SUM(point_count) AS point_count, SUM(distance_m) AS distance_m "
            f"FROM {_DAY} {where} GROUP BY year, month ORDER BY year, month",
            params,
        ).fetchall()]
        for item in years:
            item["distance_km"] = round(float(item["distance_m"] or 0) / 1000, 3)
        for item in months:
            item["distance_km"] = round(float(item["distance_m"] or 0) / 1000, 3)
        return {"years": years, "months": months}
    finally:
        conn.close()


def _month_days(db_path: str, user: str | None, month: str) -> list[dict]:
    conn = _db(db_path)
    try:
        sql = f"SELECT * FROM {_DAY} WHERE date LIKE ?"
        params: list = [f"{month}%"]
        if user:
            sql += " AND user = ?"
            params.append(user)
        rows = []
        for row in conn.execute(sql + " ORDER BY date", params).fetchall():
            item = dict(row)
            item["distance_km"] = round(float(item["distance_m"] or 0) / 1000, 3)
            rows.append(item)
        return rows
    finally:
        conn.close()


def _query_daily(db_path: str, user: str, day: str) -> dict | None:
    """单日汇总（传感器用；无数据返回 None）。"""
    conn = _db(db_path)
    try:
        row = conn.execute(
            f"SELECT * FROM {_DAY} WHERE user = ? AND date = ?", (user, day)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _compare_periods(
    db_path: str, user: str | None, scope: str, base: str, target: str
) -> dict:
    """同比 / 环比：比较两个周期的点数 / 里程 / 天数 / 交通方式。"""
    scope = (scope or "month").lower()
    if scope not in ("day", "month", "year"):
        scope = "month"
    # 归一化：month 只取 YYYY-MM，year 只取 YYYY（允许传 2024-01-01 这种完整日期）
    if scope == "year":
        base, target = str(base).strip()[:4], str(target).strip()[:4]
    elif scope == "month":
        base, target = str(base).strip()[:7], str(target).strip()[:7]
    else:
        base, target = str(base).strip()[:10], str(target).strip()[:10]
    conn = _db(db_path)
    try:
        # 老库可能还没有 distance_walk_m 等列，这里顺手补上（否则 SELECT 直接报错）
        ensure_footprint_tables(conn)

        def agg(period: str) -> dict:
            if scope == "month":
                cond, param = "substr(date, 1, 7) = ?", period
            elif scope == "year":
                cond, param = "substr(date, 1, 4) = ?", period
            else:
                cond, param = "date = ?", period
            sql = (
                f"SELECT COUNT(*) AS days, COALESCE(SUM(point_count), 0) AS pts, "
                f"COALESCE(SUM(distance_m), 0) AS dist, "
                f"COALESCE(SUM(distance_walk_m), 0) AS walk, "
                f"COALESCE(SUM(distance_car_m), 0) AS car, "
                f"COALESCE(SUM(distance_subway_m), 0) AS subway, "
                f"COALESCE(SUM(distance_other_m), 0) AS other, "
                f"COALESCE(SUM(distance_gap_m), 0) AS gap, "
                f"COALESCE(SUM(moving_minutes), 0) AS moving "
                f"FROM {_DAY} WHERE {cond}"
            )
            params: list = [param]
            if user:
                sql += " AND user = ?"
                params.append(user)
            row = conn.execute(sql, params).fetchone()
            d = {k: (row[k] if row else 0) for k in (
                "days", "pts", "dist", "walk", "car", "subway", "other", "gap", "moving"
            )} if row else {}
            return {
                "period": period,
                "days": int(d.get("days") or 0),
                "points": int(d.get("pts") or 0),
                "distance_m": round(float(d.get("dist") or 0), 3),
                "distance_walk_m": round(float(d.get("walk") or 0), 3),
                "distance_car_m": round(float(d.get("car") or 0), 3),
                "distance_subway_m": round(float(d.get("subway") or 0), 3),
                "distance_other_m": round(float(d.get("other") or 0), 3),
                "distance_gap_m": round(float(d.get("gap") or 0), 3),
                "moving_minutes": int(d.get("moving") or 0),
            }

        b = agg(base)
        t = agg(target)

        def diff(key: str) -> dict:
            bv, tv = b.get(key, 0) or 0, t.get(key, 0) or 0
            d = round(tv - bv, 3)
            pct = round(d / bv * 100, 1) if bv else None
            return {"base": bv, "target": tv, "diff": d, "pct": pct}

        return {
            "success": True, "scope": scope, "user": user or "all",
            "base": b, "target": t,
            "diff": {k: diff(k) for k in (
                "days", "points", "distance_m", "distance_walk_m",
                "distance_car_m", "distance_subway_m", "moving_minutes",
            )},
        }
    finally:
        conn.close()


def _simplify_points(points: list[dict], tolerance_m: float = 10.0) -> list[dict]:
    """Douglas-Peucker 抽稀（经纬度按本地米折算，容差默认 10 米）。

    2000 点的一天通常能压到 200~400 点，前端画线不卡，里程误差 <0.5%。
    """
    if len(points) <= 2:
        return points
    try:
        lat0 = float(points[0]["lat"])
    except (KeyError, TypeError, ValueError):
        return points
    m_per_deg = 111320.0
    mx = m_per_deg * math.cos(math.radians(lat0))
    coords = []
    for p in points:
        try:
            coords.append((float(p["lon"]) * mx, float(p["lat"]) * m_per_deg))
        except (KeyError, TypeError, ValueError):
            return points

    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        ax, ay = coords[i]
        bx, by = coords[j]
        dx, dy = bx - ax, by - ay
        norm = math.hypot(dx, dy)
        best = -1
        best_d = tolerance_m
        for k in range(i + 1, j):
            px, py = coords[k]
            if norm <= 1e-9:
                d = math.hypot(px - ax, py - ay)
            else:
                d = abs(dy * px - dx * py + bx * ay - by * ax) / norm
            if d > best_d:
                best, best_d = k, d
        if best >= 0:
            keep[best] = True
            stack.append((i, best))
            stack.append((best, j))
    return [p for p, k in zip(points, keep) if k]


def _day_payload(
    db_path: str, user: str | None, day: str, limit: int, fmt: str,
) -> dict:
    conn = _db(db_path)
    try:
        sql = f"SELECT * FROM {_DAY} WHERE date = ?"
        params: list = [day]
        if user:
            sql += " AND user = ?"
            params.append(user)
        daily_rows = [dict(row) for row in conn.execute(sql, params).fetchall()]
        users = [row["user"] for row in daily_rows] or ([user] if user else [])
        points: list[dict] = []
        # province / city / district 一并返回：前端轨迹悬停要显示「省市县」地址，
        # 光有 district（区县）拼不出完整地址
        psql = (f"SELECT ts, datetime, lon, lat, alt, acc, speed, transport, "
                f"province, city, district "
                f"FROM {_PTS} WHERE date = ?")
        pparams: list = [day]
        if user:
            psql += " AND user = ?"
            pparams.append(user)
        psql += " ORDER BY ts, id"
        if limit and limit > 0:
            psql += " LIMIT ?"
            pparams.append(int(limit))
        for row in conn.execute(psql, pparams).fetchall():
            points.append({
                "ts": int(row["ts"]), "time": row["datetime"],
                "lon": row["lon"], "lat": row["lat"],
                "alt": row["alt"], "acc": row["acc"],
                "speed": row["speed"],
                "transport": row["transport"] or "",
                "province": row["province"] or "",
                "city": row["city"] or "",
                "district": row["district"] or "",
            })
        for item in daily_rows:
            item["distance_km"] = round(float(item["distance_m"] or 0) / 1000, 3)
        if fmt == "geojson":
            coords = [[p["lon"], p["lat"]] for p in points]
            feature = {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": coords} if len(coords) > 1 else None,
                "properties": {
                    "date": day, "users": users,
                    "point_count": len(points),
                    "distance_m": sum(float(d["distance_m"] or 0) for d in daily_rows),
                },
            }
            return {"type": "FeatureCollection", "features": [feature]}
        return {"daily": daily_rows, "points": points, "point_count": len(points)}
    finally:
        conn.close()


def _summary(db_path: str, user: str | None, scope: str, value: str) -> dict:
    conn = _db(db_path)
    try:
        if scope == "date":
            where, params = "date = ?", [value]
        elif scope == "month":
            where, params = "date LIKE ?", [f"{value}%"]
        else:
            where, params = "date LIKE ?", [f"{value}%"]
        if user:
            where += " AND user = ?"
            params.append(user)
        row = conn.execute(
            f"SELECT COUNT(*) AS active_days, SUM(point_count) AS point_count, "
            f"SUM(distance_m) AS distance_m, MIN(start_time) AS first_time, "
            f"MAX(end_time) AS last_time FROM {_DAY} WHERE {where}",
            params,
        ).fetchone()
        distance_m = float(row["distance_m"] or 0)
        return {
            "scope": scope, "value": value, "user": user or "all",
            "active_days": int(row["active_days"] or 0),
            "point_count": int(row["point_count"] or 0),
            "distance_m": round(distance_m, 3),
            "distance_km": round(distance_m / 1000, 3),
            "first_time": row["first_time"] or "",
            "last_time": row["last_time"] or "",
        }
    finally:
        conn.close()


def _calendar(db_path: str, user: str | None, month: str) -> list[dict]:
    """日历格子：按日期聚合（不传 user 时多用户合计，每个日期只出一行）。"""
    conn = _db(db_path)
    try:
        sql = (f"SELECT date, SUM(point_count) AS point_count, SUM(distance_m) AS distance_m "
               f"FROM {_DAY} WHERE date LIKE ?")
        params: list = [f"{month}%"]
        if user:
            sql += " AND user = ?"
            params.append(user)
        sql += " GROUP BY date ORDER BY date"
        return [
            {"date": row["date"], "point_count": int(row["point_count"] or 0),
             "distance_m": round(float(row["distance_m"] or 0), 3),
             "distance_km": round(float(row["distance_m"] or 0) / 1000, 3)}
            for row in conn.execute(sql, params).fetchall()
        ]
    finally:
        conn.close()


def _distance_by_day(db_path: str, user: str | None, start: str, end: str) -> list[dict]:
    conn = _db(db_path)
    try:
        sql = f"SELECT date, SUM(point_count) AS point_count, SUM(distance_m) AS distance_m " \
              f"FROM {_DAY} WHERE date >= ? AND date <= ?"
        params: list = [start, end]
        if user:
            sql += " AND user = ?"
            params.append(user)
        raw = {row["date"]: row for row in conn.execute(
            sql + " GROUP BY date ORDER BY date", params).fetchall()}
        # 缺失日期补 0
        out: list[dict] = []
        cur = datetime.strptime(start, "%Y-%m-%d")
        last = datetime.strptime(end, "%Y-%m-%d")
        while cur <= last:
            key = cur.strftime("%Y-%m-%d")
            row = raw.get(key)
            dist = float(row["distance_m"] or 0) if row else 0.0
            out.append({
                "date": key,
                "point_count": int(row["point_count"] or 0) if row else 0,
                "distance_m": round(dist, 3),
                "distance_km": round(dist / 1000, 3),
            })
            cur += timedelta(days=1)
        return out
    finally:
        conn.close()


def _last_points(db_path: str, user: str | None) -> list[dict]:
    conn = _db(db_path)
    try:
        if user:
            rows = conn.execute(
                f"SELECT * FROM {_PTS} WHERE user = ? ORDER BY ts DESC, id DESC LIMIT 1",
                (user,),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT p.* FROM {_PTS} p JOIN ("
                f"  SELECT user, MAX(ts) AS mts FROM {_PTS} GROUP BY user"
                f") m ON p.user = m.user AND p.ts = m.mts GROUP BY p.user"
            ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def _set_transport(
    db_path: str, user: str, day: str, start: str, end: str, transport: str, tz: int,
) -> int:
    """按时间段批量标注交通工具（manual）；transport 为空 = 清除标注。"""
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        if transport:
            sql = (f"UPDATE {_PTS} SET transport = ?, transport_src = 'manual' "
                   f"WHERE user = ? AND date = ?")
            params: list = [transport, user, day]
        else:
            sql = (f"UPDATE {_PTS} SET transport = '', transport_src = '' "
                   f"WHERE user = ? AND date = ?")
            params = [user, day]
        if start:
            sql += " AND substr(datetime, 12) >= ?"
            params.append(start)
        if end:
            sql += " AND substr(datetime, 12) <= ?"
            params.append(end)
        cur = conn.execute(sql, params)
        updated = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        _recalc_row = None
        if updated:
            _recalc_row = _recalc_day(conn, user, day, tz)  # 刷新日汇总的 transports
        conn.commit()
        if updated:
            _log(
                "info",
                "[footprint] 交通工具变更后重算 user=%s date=%s 点数=%d 城市日表=%d 行",
                user, day, updated, int((_recalc_row or {}).get("city_rows") or 0),
            )
        return updated
    finally:
        conn.close()


def _routes(
    db_path: str, user: str | None, start: str, end: str,
    min_times: int = 2, grid_deg: float = 0.005,
) -> list[dict]:
    """常走线路：按「当天起点→终点」网格聚类，统计次数与平均值。

    grid_deg 默认 0.005° ≈ 500 米：起终点落在同一格内视为同一条线路。
    """
    grid = max(0.0005, float(grid_deg))
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        sql = (
            f"SELECT date, start_lon, start_lat, end_lon, end_lat, distance_m, "
            f"start_ts, end_ts FROM {_DAY} "
            f"WHERE start_lon IS NOT NULL AND end_lon IS NOT NULL "
            f"AND date >= ? AND date <= ?"
        )
        params: list = [start, end]
        if user:
            sql += " AND user = ?"
            params.append(user)
        buckets: dict[tuple, dict] = {}
        for row in conn.execute(sql, params).fetchall():
            slon, slat = float(row["start_lon"]), float(row["start_lat"])
            elon, elat = float(row["end_lon"]), float(row["end_lat"])
            dist = float(row["distance_m"] or 0)
            if dist < grid * 111000 * 1.5:  # 起终点太近（原地打转），不算线路
                continue
            key = (round(slon / grid), round(slat / grid), round(elon / grid), round(elat / grid))
            item = buckets.get(key)
            if item is None:
                item = {
                    "start_lon": slon, "start_lat": slat, "end_lon": elon, "end_lat": elat,
                    "times": 0, "sum_dist": 0.0, "sum_sec": 0, "last_date": "",
                }
                buckets[key] = item
            item["times"] += 1
            item["sum_dist"] += dist
            item["sum_sec"] += max(0, int(row["end_ts"] or 0) - int(row["start_ts"] or 0))
            if (row["date"] or "") > item["last_date"]:
                item["last_date"] = row["date"] or ""
        result = []
        for item in buckets.values():
            if item["times"] < min_times:
                continue
            n = item["times"]
            result.append({
                "start_lon": round(item["start_lon"], 6),
                "start_lat": round(item["start_lat"], 6),
                "end_lon": round(item["end_lon"], 6),
                "end_lat": round(item["end_lat"], 6),
                "times": n,
                "avg_distance_km": round(item["sum_dist"] / n / 1000, 2),
                "avg_minutes": round(item["sum_sec"] / n / 60),
                "last_date": item["last_date"],
            })
        result.sort(key=lambda it: (-it["times"], -it["avg_distance_km"]))
        return result[:50]
    finally:
        conn.close()


def _stay_points(
    db_path: str, user: str | None, start: str, end: str,
    radius: float = 200.0, min_minutes: int = 20, limit: int = 30,
) -> list[dict]:
    """常去地点：统一停留推断（连续点停留 + 断档停留），按 ~400 米网格聚合。

    「静止不记录」是常态，只看连续点会漏掉在家/公司的长停留（详见
    `footprint_dwell.iter_stays`）。
    """
    radius = max(20.0, float(radius))
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        from .footprint_dwell import iter_stays
        stays = iter_stays(conn, user or "", start, end, min_minutes, radius)

        buckets: dict[tuple, dict] = {}
        for st in stays:
            clon = float(st["lon"])
            clat = float(st["lat"])
            key = (round(clon / 0.004), round(clat / 0.004))  # ~400 米聚合
            item = buckets.get(key)
            if item is None:
                item = {
                    "lon": clon, "lat": clat, "visits": 0, "total_sec": 0,
                    "days": set(), "first_date": "", "last_date": "",
                }
                buckets[key] = item
            item["visits"] += 1
            item["total_sec"] += int(st["minutes"]) * 60
            day = str(st["date"])
            item["days"].add(day)
            if not item["first_date"] or day < item["first_date"]:
                item["first_date"] = day
            if day > item["last_date"]:
                item["last_date"] = day

        result = []
        for item in buckets.values():
            result.append({
                "lon": round(item["lon"], 6), "lat": round(item["lat"], 6),
                "visits": item["visits"],
                "total_minutes": round(item["total_sec"] / 60),
                "days": len(item["days"]),
                "first_date": item["first_date"], "last_date": item["last_date"],
            })
        result.sort(key=lambda it: (-it["visits"], -it["total_minutes"]))
        return result[:max(1, int(limit))]
    finally:
        conn.close()


def _pattern(db_path: str, user: str | None, start: str, end: str, tz: int = 8) -> dict:
    """出行规律：按小时的点数/移动时长（0=周日 … 6=周六）、按星期的里程/天数。"""
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        hours = [{"hour": h, "points": 0, "moving_minutes": 0} for h in range(24)]
        sql = f"SELECT user, date, ts, speed FROM {_PTS} WHERE date >= ? AND date <= ?"
        params: list = [start, end]
        if user:
            sql += " AND user = ?"
            params.append(user)
        sql += " ORDER BY user, date, ts"
        prev = None
        for row in conn.execute(sql, params).fetchall():
            ts = int(row["ts"])
            hour = min(23, max(0, ((ts + tz * 3600) % 86400) // 3600))
            hours[hour]["points"] += 1
            if prev is not None and prev[0] == row["user"] and prev[1] == row["date"]:
                dt = ts - prev[2]
                sp = row["speed"]
                if 0 < dt <= FOOTPRINT_GAP_SECONDS and sp is not None and float(sp) >= 1:
                    hours[hour]["moving_minutes"] += dt
            prev = (row["user"], row["date"], ts)
        for item in hours:
            item["moving_minutes"] = round(item["moving_minutes"] / 60)

        weekdays = [{"weekday": i, "days": 0, "distance_km": 0} for i in range(7)]
        wsql = (
            f"SELECT strftime('%w', date) AS wd, COUNT(DISTINCT date) AS days, "
            f"SUM(distance_m) AS dist FROM {_DAY} WHERE date >= ? AND date <= ?"
        )
        wparams: list = [start, end]
        if user:
            wsql += " AND user = ?"
            wparams.append(user)
        wsql += " GROUP BY wd"
        for row in conn.execute(wsql, wparams).fetchall():
            try:
                wd = int(row["wd"])
            except (TypeError, ValueError):
                continue
            if 0 <= wd <= 6:
                weekdays[wd]["days"] = int(row["days"] or 0)
                weekdays[wd]["distance_km"] = round(float(row["dist"] or 0) / 1000, 2)
        return {"hours": hours, "weekdays": weekdays, "start": start, "end": end}
    finally:
        conn.close()


def _overview(db_path: str, user: str | None) -> dict:
    """总览：总点数/天数/里程、时间范围、最长一天、最常出现的省市。"""
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        cond = " WHERE user = ?" if user else ""
        params = [user] if user else []
        row = conn.execute(
            f"SELECT COUNT(*) AS points FROM {_PTS}{cond}", params
        ).fetchone()
        points = int(row["points"] or 0)
        # 天数与时间范围以日汇总为准（点表只覆盖有明细的日期）
        day_row = conn.execute(
            f"SELECT COUNT(*) AS days, MIN(date) AS first_date, MAX(date) AS last_date "
            f"FROM {_DAY}{cond}",
            params,
        ).fetchone()
        days = int(day_row["days"] or 0) if day_row else 0
        sum_row = conn.execute(
            f"SELECT SUM(distance_m) AS dist, SUM(point_count) AS pc, "
            f"SUM(moving_minutes) AS mv FROM {_DAY}{cond}", params
        ).fetchone()
        top = conn.execute(
            f"SELECT date, distance_m FROM {_DAY}{cond} ORDER BY distance_m DESC LIMIT 1",
            params,
        ).fetchone()
        province = conn.execute(
            f"SELECT province, COUNT(*) AS c FROM {_PTS} "
            f"WHERE province != ''" + (" AND user = ?" if user else "") +
            " GROUP BY province ORDER BY c DESC LIMIT 1",
            params,
        ).fetchone()
        return {
            "points": points,
            "days": days,
            "distance_km": round(float(sum_row["dist"] or 0) / 1000, 1),
            "moving_minutes": int(sum_row["mv"] or 0),
            "first_date": (day_row["first_date"] or "") if day_row else "",
            "last_date": (day_row["last_date"] or "") if day_row else "",
            "longest_date": top["date"] if top else "",
            "longest_km": round(float(top["distance_m"] or 0) / 1000, 1) if top else 0.0,
            "top_province": province["province"] if province else "",
        }
    finally:
        conn.close()


def _region_stats(
    db_path: str, user: str | None, start: str, end: str,
) -> list[dict]:
    """按行政区聚合（省市区）：只统计已归属的点。"""
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        sql = (
            f"SELECT province, city, district, COUNT(*) AS points, "
            f"COUNT(DISTINCT date) AS days FROM {_PTS} "
            f"WHERE region_checked = 1 AND province != '' AND date >= ? AND date <= ?"
        )
        params: list = [start, end]
        if user:
            sql += " AND user = ?"
            params.append(user)
        sql += " GROUP BY province, city, district ORDER BY days DESC, points DESC"
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _rebuild_regions(db_path: str, config_dir: str) -> dict:
    """删缓存并重新加载；成功后把「无归属」的点重置为待查（放好数据后重算即可补齐）。"""
    resolver = get_resolver(config_dir)
    src = resolver.source_path()
    if not src:
        return {"ok": False, "error": "regions.csv 不存在（放到 config/storage/ha_data_store_regions/ 或集成 data/ 下）"}
    for cache in (src + CACHE_SUFFIX, src + LEGACY_CACHE_SUFFIX):
        try:
            os.remove(cache)
        except OSError as exc:
            _LOGGER.debug("footprint.py:1622 忽略异常: %s", exc)
    resolver.release()
    ok = resolver.ensure_loaded()
    reset = 0
    if ok:
        conn = _db(db_path)
        try:
            cur = conn.execute(
                f"UPDATE {_PTS} SET region_checked = 0 WHERE province = ''"
            )
            reset = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            conn.commit()
        finally:
            conn.close()
    return {"ok": ok, "reset_points": reset, **resolver.stats()}


def _user_stats(db_path: str, tz: int) -> list[dict]:
    """用户表：数据里出现过的 user + 配置里的 user（含点数为 0 的），带统计。"""
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        cfg_users: dict[str, list[str]] = {}
        for row in conn.execute(f"SELECT id, user FROM {_CFG} ORDER BY id").fetchall():
            if row["user"]:
                cfg_users.setdefault(row["user"], []).append(row["id"])

        items: dict[str, dict] = {}
        for row in conn.execute(
            f"SELECT user, COUNT(*) AS point_count, COUNT(DISTINCT date) AS day_count, "
            f"MIN(ts) AS first_ts, MAX(ts) AS last_ts, "
            f"MIN(date) AS first_date, MAX(date) AS last_date "
            f"FROM {_PTS} GROUP BY user"
        ).fetchall():
            items[row["user"]] = {
                "user": row["user"],
                "point_count": int(row["point_count"] or 0),
                "day_count": int(row["day_count"] or 0),
                "first_time": _local_str(row["first_ts"], tz) if row["first_ts"] else "",
                "last_time": _local_str(row["last_ts"], tz) if row["last_ts"] else "",
                "first_date": row["first_date"] or "",
                "last_date": row["last_date"] or "",
                "config_ids": cfg_users.get(row["user"], []),
            }
        for user, ids in cfg_users.items():
            items.setdefault(user, {
                "user": user, "point_count": 0, "day_count": 0,
                "first_time": "", "last_time": "", "first_date": "", "last_date": "",
                "config_ids": ids,
            })
        for user, item in items.items():
            row = conn.execute(
                f"SELECT SUM(distance_m) AS dist FROM {_DAY} WHERE user = ?", (user,)
            ).fetchone()
            dist = float(row["dist"] or 0) if row else 0.0
            item["distance_m"] = round(dist, 3)
            item["distance_km"] = round(dist / 1000, 3)
            item["matched"] = bool(item["config_ids"])
        return [items[key] for key in sorted(items)]
    finally:
        conn.close()


_INSERT_POINT_API_SQL = (
    f"INSERT OR IGNORE INTO {_PTS} "
    "(user, person_key, config_id, ts, datetime, date, lon, lat, alt, acc, source, created_at, "
    "speed, transport, transport_src, province, city, district, region_checked) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _users_denied_post(db_path: str, users: list[str]) -> list[str]:
    """返回没有 POST 权限的 user（未在任何配置出现，或配置未勾选「允许 POST」）。"""
    if not users:
        return []
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        placeholders = ",".join("?" * len(users))
        rows = conn.execute(
            f"SELECT DISTINCT user FROM {_CFG} "
            f"WHERE allow_post = 1 AND user IN ({placeholders})",
            users,
        ).fetchall()
        allowed = {row["user"] for row in rows}
        return [user for user in users if user not in allowed]
    finally:
        conn.close()


def _insert_api_points(db_path: str, prepared: list[dict], tz: int,
                       config_dir: str = "") -> dict:
    """POST 点入库（单事务），返回统计与受影响日期。

    写入前即时解析 province/city/district（解析器不可用时 region_checked=0，
    留给脏日重算补算），避免新数据入库后省市县为空。
    """
    resolver = None
    if config_dir:
        try:
            resolver = get_resolver(config_dir)
            if not resolver.ensure_loaded():
                resolver = None
        except Exception as exc:  # noqa: BLE001
            _log("debug", "[footprint] POST 点行政区解析器不可用: %s", exc)
            resolver = None
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        imported = duplicates = 0
        affected: set[tuple[str, str]] = set()
        created = _now_str(tz)
        for item in prepared:
            ts = int(item["ts"])
            day = _local_date(ts, tz)
            transport = item.get("transport") or ""
            province = city = district = ""
            region_checked = 0
            if resolver is not None:
                region_checked = 1
                meta = resolver.lookup(float(item["lon"]), float(item["lat"]))
                if meta:
                    province = str(meta.get("province") or "")
                    city = str(meta.get("city") or "")
                    district = str(meta.get("district") or "")
            cur = conn.execute(
                _INSERT_POINT_API_SQL,
                (item["user"], item.get("person_key") or item["user"],
                 item.get("config_id") or "", ts,
                 _local_str(ts, tz), day, item["lon"], item["lat"],
                 item["alt"], item["acc"], item.get("source") or "post", created,
                 item.get("speed"), transport, "manual" if transport else "",
                 province, city, district, region_checked),
            )
            if cur.rowcount and cur.rowcount > 0:
                imported += 1
                affected.add((item["user"], day))
            else:
                duplicates += 1
        conn.commit()
        return {
            "inserted": imported, "duplicates": duplicates,
            "affected": [{"user": u, "date": d} for u, d in sorted(affected)],
            "dates": sorted({d for _, d in affected}),
        }
    finally:
        conn.close()


def _recalc_sync(
    db_path: str, pairs: list[tuple[str, str]], tz: int, force: bool = False,
    config_dir: str | None = None, flags: dict | None = None,
) -> list[dict]:
    conn = _db(db_path)
    try:
        use_resolver = flags is None or bool((flags or {}).get("region", True))
        resolver = get_resolver(config_dir) if (config_dir and use_resolver) else None
        done = _recalc_days(conn, pairs, tz, force, resolver, commit_every=50, flags=flags)
        conn.commit()
        return done
    finally:
        conn.close()


def recalc_recent_days(db_path: str, days: int = 30) -> int:
    """重算最近 N 天的足迹日汇总（供「重算刷新」等外部入口顺带调用）。"""
    from datetime import datetime as _dt, timedelta as _td
    end = _today_str(DEFAULT_TIMEZONE)
    start = (_dt.strptime(end, "%Y-%m-%d") - _td(days=max(1, days))).strftime("%Y-%m-%d")
    done = _recalc_range(db_path, None, start, end, DEFAULT_TIMEZONE, force=False, config_dir=None)
    if done:
        _log_recalc_summary("最近 %d 天重算" % max(1, days), done)
    return len(done)


def _pending_region_days(db_path: str) -> list[tuple[str, str]]:
    """还有哪些 (user, date) 存在 region_checked=0 的待查行政区点。"""
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        rows = conn.execute(
            f"SELECT DISTINCT user, date FROM {_PTS} "
            "WHERE region_checked = 0 AND IFNULL(date, '') != ''"
        ).fetchall()
        return [(str(r["user"] or ""), str(r["date"] or "")) for r in rows
                if r["user"] and r["date"]]
    finally:
        conn.close()


def _region_pending_stats(db_path: str) -> dict[str, int]:
    """行政区归属状态统计：总点数 / 待查点与天数 / 省市县为空的点数。"""
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        total = int(conn.execute(f"SELECT COUNT(*) FROM {_PTS}").fetchone()[0] or 0)
        pending_points = int(conn.execute(
            f"SELECT COUNT(*) FROM {_PTS} WHERE region_checked = 0"
        ).fetchone()[0] or 0)
        pending_days = int(conn.execute(
            f"SELECT COUNT(*) FROM (SELECT 1 FROM {_PTS} "
            "WHERE region_checked = 0 AND IFNULL(date, '') != '' "
            "GROUP BY user, date)"
        ).fetchone()[0] or 0)
        empty_points = int(conn.execute(
            f"SELECT COUNT(*) FROM {_PTS} WHERE IFNULL(province, '') = ''"
        ).fetchone()[0] or 0)
        return {
            "total_points": total,
            "pending_points": pending_points,
            "pending_days": pending_days,
            "empty_region_points": empty_points,
        }
    finally:
        conn.close()


def _fill_pending_regions(db_path: str, user: str | None = None,
                          start: str = "", end: str = "",
                          recheck_empty: bool = False, config_dir: str = "",
                          tz: int = DEFAULT_TIMEZONE) -> dict:
    """行政区维护：补全 region_checked=0 的日期（可强制重查省市县为空的点）。"""
    resolver = get_resolver(config_dir) if config_dir else None
    if resolver is None or not resolver.ensure_loaded():
        return {"success": False, "error": "行政区数据不可用（regions.csv 缺失或加载失败）"}
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        filters: list[str] = []
        fargs: list = []
        if user:
            filters.append("user = ?")
            fargs.append(user)
        if start:
            filters.append("substr(CAST(date AS TEXT),1,10) >= ?")
            fargs.append(start)
        if end:
            filters.append("substr(CAST(date AS TEXT),1,10) <= ?")
            fargs.append(end)
        fwhere = (" WHERE " + " AND ".join(filters)) if filters else ""
        reset = 0
        if recheck_empty:
            where = (" WHERE (IFNULL(province,'') = '')"
                     + ("".join(" AND " + x for x in filters) if filters else ""))
            cur = conn.execute(
                f"UPDATE {_PTS} SET region_checked = 0{where}",
                list(fargs),
            )
            reset = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            conn.commit()
        where = (" WHERE region_checked = 0"
                 + ("" if user else "")
                 + ("".join(" AND " + x for x in filters) if filters else ""))
        rows = conn.execute(
            f"SELECT DISTINCT user, date FROM {_PTS}{where} "
            "ORDER BY user, date", list(fargs),
        ).fetchall()
        pairs = [(str(r["user"] or ""), str(r["date"] or "")) for r in rows
                 if r["user"] and r["date"]]
        done = _recalc_days(conn, pairs, tz, resolver=resolver, commit_every=50)
        conn.commit()
        stats = _recalc_stats(done)
        if done:
            _log_recalc_summary("行政区补全", done)
        users = sorted({item["user"] for item in done if item.get("user")})
        dates = sorted({item["date"] for item in done if item.get("date")})
        pend = _region_pending_stats(db_path)
        return {
            "success": True,
            **stats,
            "reset": reset,
            "users": users,
            "dates": dates,
            "pending_left": pend.get("pending_points", 0),
            "pending_days_left": pend.get("pending_days", 0),
        }
    finally:
        conn.close()


def _recalc_range(
    db_path: str, user: str | None, start: str, end: str, tz: int, force: bool = False,
    config_dir: str | None = None,
) -> list[dict]:
    conn = _db(db_path)
    try:
        sql = f"SELECT DISTINCT user, date FROM {_PTS} WHERE date >= ? AND date <= ?"
        params: list = [start, end]
        if user:
            sql += " AND user = ?"
            params.append(user)
        pairs = [(row["user"], row["date"]) for row in conn.execute(sql, params).fetchall()]
        # 同时清理"已无点但仍留在日汇总"的行
        if user:
            conn.execute(
                f"DELETE FROM {_DAY} WHERE user = ? AND date >= ? AND date <= ? AND NOT EXISTS ("
                f"SELECT 1 FROM {_PTS} p WHERE p.user = {_DAY}.user AND p.date = {_DAY}.date)",
                (user, start, end),
            )
        resolver = get_resolver(config_dir) if config_dir else None
        done = _recalc_days(conn, pairs, tz, force, resolver, commit_every=50)
        conn.commit()
        return done
    finally:
        conn.close()


# =========================================================================== #
#  Manager                                                                     #
# =========================================================================== #
class FootprintManager:
    """文件扫描 tick + 脏日重算 tick + 数据变化广播。"""

    def __init__(self, hass: HomeAssistant, db_path: str, config_dir: str) -> None:
        self._hass = hass
        self._db_path = db_path
        self._config_dir = config_dir
        self._dirty: set[tuple[str, str]] = set()
        self._lock = asyncio.Lock()
        self._unsub_scan = None
        self._unsub_dirty = None
        self._unsub_watch = None
        self._watch_cool_until = 0.0
        self._auto_flags: dict[str, bool] = {name: True for name in FOOTPRINT_AUTO_FLAG_KEYS}
        # 足迹新数据 → 延迟自动回填（健康/通讯/账单）
        self._backfill_enabled = True
        self._backfill_delay_min = FOOTPRINT_AUTO_BACKFILL_DEFAULT_DELAY_MIN
        self._backfill_days: set[str] = set()
        self._unsub_backfill = None
        self._unloaded = False

    def _stopping(self) -> bool:
        """已卸载或 HA 正在停止：不再调度新的 executor/扫描任务。"""
        return bool(self._unloaded or getattr(self._hass, "is_stopping", False))

    def mark_dirty(self, pairs: list[tuple[str, str]]) -> None:
        for pair in pairs:
            if pair[0] and pair[1]:
                self._dirty.add(pair)

    def set_auto_backfill_setting(self, setting: dict) -> None:
        """更新延迟自动回填设置；关闭时取消待触发的回填。"""
        if not isinstance(setting, dict):
            return
        if "enabled" in setting:
            self._backfill_enabled = bool(setting.get("enabled"))
        if "delay_min" in setting and setting.get("delay_min") not in (None, ""):
            try:
                delay = int(float(setting.get("delay_min")))
                self._backfill_delay_min = max(
                    1, min(FOOTPRINT_AUTO_BACKFILL_MAX_DELAY_MIN, delay)
                )
            except (TypeError, ValueError):
                pass
        if not self._backfill_enabled:
            self._cancel_backfill_timer()
            self._backfill_days.clear()

    def _cancel_backfill_timer(self) -> None:
        unsub = self._unsub_backfill
        self._unsub_backfill = None
        if unsub:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass

    def schedule_auto_backfill(self, days) -> bool:
        """足迹有新数据时调用：累计受影响日期，延迟 delay_min 分钟后回填。

        注意：同一延迟窗口内再来新数据会重新计时（trailing debounce），
        保证「数据上传完成后」再跑一次完整回填。
        """
        if not self._backfill_enabled:
            return False
        valid: list[str] = []
        for day in days or []:
            s = str(day or "").strip()[:10]
            if len(s) == 10 and s[4] == "-" and s[7] == "-":
                valid.append(s)
        if not valid:
            return False
        self._backfill_days.update(valid)
        if len(self._backfill_days) > 120:
            self._backfill_days = set(sorted(self._backfill_days)[-120:])
        self._cancel_backfill_timer()
        delay = max(1, int(self._backfill_delay_min or 5))
        try:
            self._unsub_backfill = async_call_later(
                self._hass, delay * 60, self._auto_backfill_cb
            )
        except Exception as exc:  # noqa: BLE001
            _log("warning", "[footprint] 自动回填定时器创建失败: %s", exc)
            return False
        _log(
            "info",
            "[footprint] 检测到新足迹数据 %s：%d 分钟后自动回填健康/通讯/账单"
            "（期间再来新数据会重新计时）",
            ",".join(sorted(set(valid))), delay,
        )
        return True

    async def _auto_backfill_cb(self, now=None) -> None:
        self._unsub_backfill = None
        if self._stopping():
            return
        days = sorted(self._backfill_days)
        self._backfill_days.clear()
        if not days or not self._backfill_enabled:
            return
        try:
            from .footprint_geo_fill import auto_backfill_days
            res = await self._hass.async_add_executor_job(
                auto_backfill_days, self._db_path, days
            )
        except Exception as exc:  # noqa: BLE001
            if "Executor shutdown" in str(exc):
                return
            _log("error", "[footprint] 延迟自动回填异常: %s", exc)
            return
        if res.get("skipped"):
            _log("info", "[footprint] 延迟自动回填跳过：%s", res.get("reason") or "未知原因")
            return
        _log(
            "info",
            "[footprint] 延迟自动回填完成 days=%d（%s ~ %s）：通讯匹配 %s，账单匹配 %s，健康匹配 %s",
            len(days), days[0], days[-1],
            res.get("comm_matched", 0), res.get("bill_matched", 0),
            res.get("health_matched", 0),
        )

    def set_auto_flags(self, flags: dict) -> None:
        """更新逐项自动计算设置；重新开启项时唤醒对应自动任务。"""
        for name in FOOTPRINT_AUTO_FLAG_KEYS:
            if name in (flags or {}):
                self._auto_flags[name] = bool(flags.get(name))
        if self._auto_flags.get("region", True):
            self._hass.async_create_task(self.async_repair_pending_regions())
        if any(self._auto_flags.values()):
            self._hass.async_create_task(self._kick_dirty())

    def set_auto_maintain(self, enabled: bool) -> None:
        """兼容旧接口：统一设置所有自动计算项。"""
        self.set_auto_flags({name: bool(enabled) for name in FOOTPRINT_AUTO_FLAG_KEYS})

    async def _kick_dirty(self) -> None:
        if self._stopping():
            return
        try:
            await self._tick_dirty()
        except Exception as exc:  # noqa: BLE001
            _log("debug", "[footprint] 立即重算触发失败: %s", exc)

    async def async_setup(self) -> None:
        await self._hass.async_add_executor_job(_ensure_db, self._db_path)
        try:
            self._auto_flags = await self._hass.async_add_executor_job(
                get_auto_maintain_flags, self._db_path
            )
        except Exception:  # noqa: BLE001
            self._auto_flags = {name: True for name in FOOTPRINT_AUTO_FLAG_KEYS}
        try:
            bf = await self._hass.async_add_executor_job(
                get_auto_backfill_setting, self._db_path
            )
            self._backfill_enabled = bool(bf.get("enabled", True))
            self._backfill_delay_min = int(
                bf.get("delay_min") or FOOTPRINT_AUTO_BACKFILL_DEFAULT_DELAY_MIN
            )
        except Exception:  # noqa: BLE001
            self._backfill_enabled = True
            self._backfill_delay_min = FOOTPRINT_AUTO_BACKFILL_DEFAULT_DELAY_MIN
        self._unsub_scan = async_track_time_interval(
            self._hass, self._tick_scan, timedelta(seconds=FOOTPRINT_SCAN_SECONDS)
        )
        self._unsub_dirty = async_track_time_interval(
            self._hass, self._tick_dirty, timedelta(seconds=FOOTPRINT_DIRTY_TICK_SECONDS)
        )
        # 10 秒检测新文件（受「一生足迹自动扫描」开关控制）
        self._unsub_watch = async_track_time_interval(
            self._hass, self._tick_watch, timedelta(seconds=FOOTPRINT_WATCH_TICK_SECONDS)
        )
        if self._hass.data.get(DOMAIN, {}).get(FOOTPRINT_AUTO_SCAN_SWITCH_KEY, True):
            self._hass.async_create_task(self.async_scan_all())
        # 自愈：上次因解析器未就绪/路径异常而留下 region_checked=0 的日期，
        # 加入脏日队列复用脏日重算补齐省市县（每 30s 一批，不阻塞启动）
        if self._auto_flags.get("region", True):
            self._hass.async_create_task(self.async_repair_pending_regions())

    async def async_repair_pending_regions(self) -> None:
        if self._stopping():
            return
        if not self._auto_flags.get("region", True):
            return
        try:
            pairs = await self._hass.async_add_executor_job(
                _pending_region_days, self._db_path
            )
            if pairs:
                self.mark_dirty(pairs)
                _log(
                    "info",
                    "[footprint] 发现 %d 个待补行政区的日期，已加入自动重算队列",
                    len(pairs),
                )
                await self._kick_dirty()
        except Exception as exc:  # noqa: BLE001
            if "Executor shutdown" in str(exc):
                return
            _log("debug", "[footprint] 待补行政区巡检跳过: %s", exc)

    def async_unload(self) -> None:
        self._unloaded = True
        self._cancel_backfill_timer()
        for unsub in (self._unsub_scan, self._unsub_dirty, self._unsub_watch):
            try:
                if unsub:
                    unsub()
            except Exception:  # noqa: BLE001
                pass
        self._unsub_scan = self._unsub_dirty = self._unsub_watch = None

    async def _tick_scan(self, now=None) -> None:
        if self._stopping():
            return
        # 60 秒兜底扫描同样受自动扫描开关控制（关闭后只保留手动「立即扫描」）
        if not self._hass.data.get(DOMAIN, {}).get(FOOTPRINT_AUTO_SCAN_SWITCH_KEY, True):
            return
        try:
            await self.async_scan_all()
        except Exception as exc:  # noqa: BLE001
            if "Executor shutdown" in str(exc):
                return
            _log("error", "[footprint] 定时扫描异常: %s", exc)

    async def _tick_watch(self, now=None) -> None:
        """10 秒检测：监控目录出现新文件 / 文件变化 → 自动扫描（开关关闭时跳过）。"""
        if self._stopping():
            return
        if not self._hass.data.get(DOMAIN, {}).get(FOOTPRINT_AUTO_SCAN_SWITCH_KEY, True):
            return
        if self._lock.locked():  # 上一轮扫描还没结束
            return
        if time.time() < self._watch_cool_until:
            return
        try:
            pending = await self._hass.async_add_executor_job(
                _has_pending_files, self._db_path, self._config_dir, _tz(self._hass)
            )
        except Exception as exc:  # noqa: BLE001
            if "Executor shutdown" in str(exc):
                return
            _log("warning", "[footprint] 自动扫描检测失败: %s", exc)
            return
        if not pending:
            return
        self._watch_cool_until = time.time() + FOOTPRINT_WATCH_TICK_SECONDS
        _log("info", "[footprint] 检测到新文件，自动扫描")
        try:
            await self.async_scan_all()
        except Exception as exc:  # noqa: BLE001
            if "Executor shutdown" in str(exc):
                return
            _log("error", "[footprint] 自动扫描异常: %s", exc)

    async def _tick_dirty(self, now=None) -> None:
        if self._stopping():
            return
        # 行政区解析器空闲释放（不计算时不占内存）
        try:
            await self._hass.async_add_executor_job(release_all)
        except Exception as exc:  # noqa: BLE001
            if "Executor shutdown" in str(exc):
                return
        if not any(self._auto_flags.values()):
            return
        if not self._dirty:
            return
        pairs = sorted(self._dirty)[:FOOTPRINT_DIRTY_MAX_DAYS]
        self._dirty.difference_update(pairs)
        try:
            done = await self._hass.async_add_executor_job(
                _recalc_sync, self._db_path, pairs, _tz(self._hass), False,
                self._config_dir, dict(self._auto_flags),
            )
            if done:
                _log_recalc_summary("自动重算", done)
                async_dispatcher_send(self._hass, SIGNAL_FP_DATA_UPDATED, {
                    "users": sorted({item["user"] for item in done}),
                    "dates": sorted({item["date"] for item in done}),
                })
        except Exception as exc:  # noqa: BLE001
            if "Executor shutdown" in str(exc):
                return
            _log("error", "[footprint] 脏日重算异常: %s", exc)

    async def async_scan_all(self, only_id: str | None = None) -> dict:
        if self._stopping():
            return {"files": 0, "imported": 0, "duplicates": 0, "skipped": 0}
        async with self._lock:
            result = await self._hass.async_add_executor_job(
                _scan_sync, self._db_path, self._config_dir, _tz(self._hass),
                only_id, dict(self._auto_flags),
            )
        if result.get("recalc_skipped") and result.get("affected_pairs"):
            # 自动计算全部关闭：数据先入库并进入脏日队列，待设置开启后补算
            self.mark_dirty([(u, d) for u, d in result["affected_pairs"]])
        # 新导入的足迹点：安排延迟自动回填（健康/通讯/账单可能先到、足迹后到）
        if result.get("imported") and result.get("imported_dates"):
            self.schedule_auto_backfill(result["imported_dates"])
        if result.get("dates"):
            async_dispatcher_send(self._hass, SIGNAL_FP_DATA_UPDATED, {
                "users": [], "dates": result["dates"],
            })
        if result.get("files"):
            # 汇总行带上 skipped_old：单文件明细降为 debug 后，这里是唯一能看出
            # "本轮读了多少旧数据"的地方（imported=0 时也能区分"没文件"和"全是旧数据"）
            _log(
                "info",
                "[footprint] 扫描完成 files=%d imported=%d skipped_old=%d "
                "duplicates=%d skipped=%d",
                result["files"], result["imported"], result.get("skipped_old", 0),
                result["duplicates"], result["skipped"],
            )
        return result

    async def async_recalc(
        self, user: str | None, start: str, end: str, force: bool = False,
    ) -> list[dict]:
        done = await self._hass.async_add_executor_job(
            _recalc_range, self._db_path, user, start, end, _tz(self._hass), force,
            self._config_dir,
        )
        if done:
            _log_recalc_summary("手动重算", done)
            async_dispatcher_send(self._hass, SIGNAL_FP_DATA_UPDATED, {
                "users": sorted({item["user"] for item in done}),
                "dates": sorted({item["date"] for item in done}),
            })
        return done


async def async_setup_footprint(hass: HomeAssistant, db_path: str) -> FootprintManager:
    """建表 + 初始化日期 + 启动扫描（由 __init__ 调用）。"""
    config_dir = hass.config.config_dir
    await hass.async_add_executor_job(_ensure_db, db_path)
    data = hass.data.setdefault(DOMAIN, {})
    manager = FootprintManager(hass, db_path, config_dir)
    data["footprint_manager"] = manager
    data.setdefault("footprint_query_date", _today_str(_tz(hass)))
    await manager.async_setup()

    # 实体数据源：监听 device_tracker / person / sensor 的坐标写入点表
    try:
        from .footprint_entity_source import async_setup_entity_source
        data["footprint_entity_watcher"] = await async_setup_entity_source(hass, db_path)
    except Exception as exc:  # noqa: BLE001
        _log("warning", "[footprint] 实体数据源启动失败（不影响其它功能）: %s", exc)

    # 后台预热行政区解析器：首次加载 regions.csv 约 20 秒，
    # 不预热的话「重算日汇总」第一次会卡住
    try:
        from .footprint_regions import get_resolver
        hass.async_add_executor_job(get_resolver, config_dir)
        _log("debug", "[footprint] 行政区解析器后台预热中")
    except Exception as exc:  # noqa: BLE001
        _log("warning", "[footprint] 行政区预热失败: %s", exc)

    # 注入前端悬浮窗模块：设备页「访问」不再整页跳转，改为 HA 内 iframe 弹窗
    if not data.get("fp_embed_registered"):
        try:
            from homeassistant.components import frontend as _frontend
            _frontend.add_extra_js_url(hass, FOOTPRINT_EMBED_JS_URL)
            data["fp_embed_registered"] = True
            _log("info", "[footprint] 已注入悬浮窗模块 %s", FOOTPRINT_EMBED_JS_URL)
        except Exception as exc:  # noqa: BLE001
            _log("warning", "[footprint] 悬浮窗模块注入失败（不影响独立页面访问）: %s", exc)
    return manager


# =========================================================================== #
#  HTTP API                                                                    #
# =========================================================================== #
class FootprintConfigsView(_BaseDBView):
    """配置列表 / 新建·修改 / 删除。"""

    url = "/api/ha_data_store/footprint/configs"
    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_configs"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        rows = await hass.async_add_executor_job(_configs_list, self._db_path)
        return self.json({"success": True, "configs": rows,
                          "query_date": hass.data.get(DOMAIN, {}).get("footprint_query_date", "")})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return _err("请求体不是合法的 JSON", 400)
        if not isinstance(body, dict):
            return _err("请求体必须是 JSON 对象", 400)
        if body.get("action") == "rotate_token":
            cfg_id = str(body.get("id") or "").strip()
            if not cfg_id:
                return _err("缺少配置 id", 400)
            token = await hass.async_add_executor_job(_rotate_post_token, self._db_path, cfg_id)
            if not token:
                return _err("配置不存在", 404)
            return self.json({"success": True, "id": cfg_id, "post_token": token})
        cfg, err = _validate_config(body, getattr(getattr(hass, "config", None), "config_dir", "") or "")
        if err:
            return _err(err, 400)
        await hass.async_add_executor_job(_save_config, self._db_path, cfg, _tz(hass))
        await _sync_config_entity(hass, self._db_path, cfg)
        return self.json({"success": True, "config": cfg})

    async def delete(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        cfg_id = str(request.query.get("id") or "").strip()
        keep_data = str(request.query.get("keep_data") or "1") not in ("0", "false", "no")
        if not cfg_id:
            return _err("缺少 id", 400)
        result = await hass.async_add_executor_job(
            _delete_config, self._db_path, cfg_id, keep_data
        )
        if not result["ok"]:
            return _err(result["error"], 404)
        await _remove_config_entity(hass, cfg_id)
        return self.json({"success": True, "user": result.get("user", "")})


class FootprintFilesView(_BaseDBView):
    """导入记录。"""

    url = "/api/ha_data_store/footprint/files"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_files"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        config_id = str(request.query.get("config_id") or "").strip()
        try:
            limit = max(1, min(int(request.query.get("limit") or 100), 1000))
        except ValueError:
            limit = 100

        def _query() -> list[dict]:
            conn = _db(self._db_path)
            try:
                sql = f"SELECT * FROM {_FILES}"
                params: list = []
                if config_id:
                    sql += " WHERE config_id = ?"
                    params.append(config_id)
                return [dict(row) for row in conn.execute(
                    sql + " ORDER BY processed_at DESC, id DESC LIMIT ?", params + [limit]
                ).fetchall()]
            finally:
                conn.close()

        return self.json({"success": True, "files": await hass.async_add_executor_job(_query)})


class FootprintPointsView(_BaseDBView):
    """POST 点数据（单点或批量，≤1000 点）。"""

    url = "/api/ha_data_store/footprint/points"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_points"

    async def post(self, request: web.Request) -> web.Response:
        return await self._post_points(request)

    async def _post_points(self, request: web.Request, default_user: str = "",
                           default_config_id: str = "") -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        # 外部写入接口：必须带 API Key（不受管理页面免 key 影响）
        if (resp := self._check_api_enabled(request)):
            return resp
        if "hds_fp_body" in request:
            body = request["hds_fp_body"]
        else:
            try:
                body = await request.json()
            except Exception:  # noqa: BLE001
                return _err("请求体不是合法的 JSON", 400)
        if isinstance(body, list):
            items = body
        elif isinstance(body, dict) and isinstance(body.get("points"), list):
            items = body["points"]
        elif isinstance(body, dict):
            items = [body]
        else:
            items = []
        if not items:
            return _err("请求体为空（单点对象 或 {\"points\": [...]}）", 400)
        if len(items) > 1000:
            return _err("单次最多 1000 个点", 400)

        if not default_user:
            default_user = str(request.query.get("user") or "").strip()
        tz = _tz(hass)
        prepared: list[dict] = []
        for raw in items:
            if not isinstance(raw, dict):
                return _err("points 里必须是对象", 400)
            user = str(raw.get("user") or default_user).strip()
            if not user:
                return _err("缺少 user（body.user 或 ?user=）", 400)
            ts = _parse_time_value(raw.get("ts"), raw.get("time"), tz)
            if ts is None:
                return _err("ts/time 非法", 400)
            try:
                lon = float(raw.get("lon"))
                lat = float(raw.get("lat"))
            except (TypeError, ValueError):
                return _err("lon/lat 必须是数字", 400)
            if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
                return _err("lon/lat 超出范围", 400)
            alt = _opt_float(raw.get("alt"))
            acc = _opt_float(raw.get("acc"))
            # speed / transport 可由上报方直接给（回填时不会覆盖非空值）
            speed = _opt_float(raw.get("speed"))
            if speed is not None:
                speed = round(max(0.0, min(float(speed), float(FOOTPRINT_MAX_SPEED_KMH))), 1)
            transport = _normalize_transport(raw.get("transport"))
            cfg_id = str(raw.get("config_id") or default_config_id or "").strip()[:64]
            prepared.append({
                "user": user[:32], "config_id": cfg_id, "ts": ts, "lon": lon, "lat": lat,
                "alt": alt, "acc": acc, "source": "post",
                "speed": speed, "transport": transport,
            })

        # 只有配置里勾选「允许 POST」的 user 才允许写入（未配置的 user 一律拒绝）
        denied = await hass.async_add_executor_job(
            _users_denied_post, self._db_path, sorted({item["user"] for item in prepared})
        )
        if denied:
            return _err(
                "以下 user 未开启 POST 权限：" + "、".join(denied)
                + "（请在「系统配置 → 👣 一生足迹 → 配置」里勾选「允许 POST」）",
                403,
            )

        config_dir = getattr(getattr(hass, "config", None), "config_dir", "") or ""
        manager = hass.data.get(DOMAIN, {}).get("footprint_manager")
        auto_flags = dict(getattr(manager, "_auto_flags", {}) or {}) if manager is not None else {}
        if auto_flags and not auto_flags.get("region", True):
            config_dir = ""   # 自动计算-行政区关闭：不即时解析，留给手动重算/后续开启
        result = await hass.async_add_executor_job(
            _insert_api_points, self._db_path, prepared, tz, config_dir
        )
        if manager and result["affected"]:
            manager.mark_dirty([(item["user"], item["date"]) for item in result["affected"]])
        if manager and result.get("inserted") and result.get("dates"):
            manager.schedule_auto_backfill(result["dates"])
        _log("info", "[footprint] POST 点 inserted=%d duplicates=%d",
             result["inserted"], result["duplicates"])
        return self.json({"success": True, **result})


class FootprintPointsTokenView(FootprintPointsView):
    """POST 点数据（token 路径）：/api/ha_data_store/footprint/points/{token}。

    与个人账单上报同口径：token 绑定配置与 user，另需全局 API Key 双凭证。
    """

    url = "/api/ha_data_store/footprint/points/{token}"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_points_token"

    async def post(self, request: web.Request, token: str = "") -> web.Response:
        token = str(token or request.match_info.get("token") or "").strip()
        if not token:
            return _err("缺少 token", 400)

        def _find():
            conn = _db(self._db_path)
            try:
                ensure_footprint_tables(conn)
                row = conn.execute(
                    f"SELECT id, user, enabled, allow_post FROM {_CFG} WHERE post_token = ?",
                    (token,),
                ).fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

        cfg = await request.app["hass"].async_add_executor_job(_find)
        if not cfg or not cfg.get("enabled") or not cfg.get("allow_post"):
            return _err("无效的 token，或该配置未启用 / 未允许 POST", 403)
        # token 路径固定绑定配置与 user，body 中不允许覆盖
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if isinstance(body, dict):
            body.pop("user", None)
            body.pop("config_id", None)
        elif isinstance(body, list):
            body = [dict(x, user=None, config_id=None) if isinstance(x, dict) else x for x in body]
        request["hds_fp_body"] = body
        return await self._post_points(request, default_user=str(cfg.get("user") or ""),
                                       default_config_id=str(cfg.get("id") or ""))


class FootprintImportView(_BaseDBView):
    """立即扫描（全部启用配置 / 指定配置 / 单个文件试导）。"""

    url = "/api/ha_data_store/footprint/import"
    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_import"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        config_id = str(body.get("config_id") or request.query.get("config_id") or "").strip()
        manager = hass.data.get(DOMAIN, {}).get("footprint_manager")
        if manager is None:
            return _err("足迹模块未就绪", 503)
        file_path = str(body.get("path") or "").strip()
        dry_run = bool(body.get("dry_run")) or str(
            request.query.get("dry_run") or ""
        ).lower() in ("1", "true", "yes")
        if file_path:
            return await _import_single_file(
                hass, self._db_path, file_path, config_id, dry_run
            )
        result = await manager.async_scan_all(config_id or None)
        return self.json({"success": True, **result})


class FootprintRecalcView(_BaseDBView):
    """重算日汇总。"""

    url = "/api/ha_data_store/footprint/recalc"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_recalc"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        user = str(body.get("user") or request.query.get("user") or "").strip() or None
        start = str(body.get("start") or request.query.get("start") or "").strip()
        end = str(body.get("end") or request.query.get("end") or "").strip()
        if not start or not end:
            start = "2000-01-01"
            end = _today_str(_tz(hass))
        force = str(body.get("force") or request.query.get("force") or "").strip().lower() in (
            "1", "true", "yes", "on",
        )
        manager = hass.data.get(DOMAIN, {}).get("footprint_manager")
        if manager is None:
            return _err("足迹模块未就绪", 503)
        done = await manager.async_recalc(user, start, end, force)
        st = _recalc_stats(done)
        return self.json({
            "success": True, "recalc": len(done), "dates": len({
                item["date"] for item in done
            }),
            "regions_checked": st["regions_checked"],
            "regions_filled": st["regions_filled"],
            "speed_filled": st["speed_filled"],
            "transport_filled": st["transport_filled"],
        })


class FootprintTransportView(_BaseDBView):
    """按时间段批量标注交通工具（manual）；transport 为空 = 清除标注。"""

    url = "/api/ha_data_store/footprint/transport"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_transport"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            return _err("请求体必须是 JSON 对象", 400)
        user = str(body.get("user") or request.query.get("user") or "").strip()
        if not user:
            return _err("缺少 user", 400)
        day = (str(body.get("date") or request.query.get("date") or "").strip()
               or _today_str(_tz(hass)))
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            return _err("date 需为 YYYY-MM-DD", 400)
        start = str(body.get("start") or "").strip()
        end = str(body.get("end") or "").strip()
        transport = _normalize_transport(body.get("transport"))
        updated = await hass.async_add_executor_job(
            _set_transport, self._db_path, user, day, start, end, transport, _tz(hass)
        )
        manager = hass.data.get(DOMAIN, {}).get("footprint_manager")
        if manager and updated:
            manager.mark_dirty([(user, day)])
        _log(
            "info", "[footprint] 交通工具标注 user=%s date=%s %s~%s → %s（%d 点）",
            user, day, start or "-", end or "-", transport or "清除", updated,
        )
        return self.json({
            "success": True, "user": user, "date": day,
            "transport": transport,
            "transport_label": FOOTPRINT_TRANSPORT_LABELS.get(transport, ""),
            "updated": updated,
        })


def _range_params(request: web.Request, hass: HomeAssistant) -> tuple[str, str]:
    start = str(request.query.get("start") or "").strip() or "2000-01-01"
    end = str(request.query.get("end") or "").strip() or _today_str(_tz(hass))
    return start, end


class FootprintRoutesView(_BaseDBView):
    """常走线路：按「当天起点→终点」网格聚类。"""

    url = "/api/ha_data_store/footprint/routes"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_routes"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        start, end = _range_params(request, hass)
        min_times = int(_opt_float(request.query.get("min_times")) or 2)
        grid = float(_opt_float(request.query.get("grid")) or 0.005)
        routes = await hass.async_add_executor_job(
            _routes, self._db_path, user, start, end, max(1, min_times), grid
        )
        return self.json({
            "success": True, "user": user or "all", "start": start, "end": end,
            "routes": routes,
        })


class FootprintStayPointsView(_BaseDBView):
    """常去地点：连续点停留 ≥ min_minutes 记为一次驻留。"""

    url = "/api/ha_data_store/footprint/stay_points"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_stay_points"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        start, end = _range_params(request, hass)
        radius = float(_opt_float(request.query.get("radius")) or 200.0)
        min_minutes = int(_opt_float(request.query.get("min_minutes")) or 20)
        limit = int(_opt_float(request.query.get("limit")) or 30)
        points = await hass.async_add_executor_job(
            _stay_points, self._db_path, user, start, end, radius, min_minutes, limit
        )
        return self.json({
            "success": True, "user": user or "all", "start": start, "end": end,
            "radius": radius, "min_minutes": min_minutes, "points": points,
        })


class FootprintPatternView(_BaseDBView):
    """出行规律：按小时的点数/移动时长、按星期的里程/天数。"""

    url = "/api/ha_data_store/footprint/pattern"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_pattern"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        start, end = _range_params(request, hass)
        data = await hass.async_add_executor_job(
            _pattern, self._db_path, user, start, end, _tz(hass)
        )
        return self.json({"success": True, "user": user or "all", **data})


class FootprintOverviewView(_BaseDBView):
    """总览：总点数 / 天数 / 里程、时间范围、最长一天、最常出现的省。"""

    url = "/api/ha_data_store/footprint/overview"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_overview"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        data = await hass.async_add_executor_job(_overview, self._db_path, user)
        return self.json({"success": True, "user": user or "all", **data})


class FootprintEmbedView(_BaseDBView):
    """前端悬浮窗模块（由 frontend.add_extra_js_url 注入，供设备页「访问」拦截使用）。"""

    url = "/api/ha_data_store/footprint/embed.js"

    perm_group = "bootstrap"
    name = "api:ha_data_store:footprint_embed"
    auth_public = True  # 静态资源（无业务数据），前端注入/地图底图匿名加载

    async def get(self, request: web.Request) -> web.Response:
        # 拆分后本文件在 features/footprint/ 下，打包资源仍在集成根目录：向上 3 层
        root_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        path = os.path.join(root_dir, "www_footprint", "footprint-embed.js")
        if not await request.app["hass"].async_add_executor_job(os.path.isfile, path):
            return _err("footprint-embed.js 不存在", 404)
        return web.FileResponse(
            path,
            headers={
                "Content-Type": "application/javascript; charset=utf-8",
                "Cache-Control": "public, max-age=3600",
                "X-Content-Type-Options": "nosniff",
            },
        )


class FootprintGeoView(_BaseDBView):
    """离线底图 GEOJSON（集成 data/china_city.json，省/市两级）。

    文件不存在时返回 404，前端据此「不绘制底图」，只画轨迹。
    """

    url = "/api/ha_data_store/footprint/geo"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_geo"
    auth_public = True  # 静态资源（无业务数据），前端注入/地图底图匿名加载

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        root_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        path = os.path.join(root_dir, "data", "china_city.json")
        if not await hass.async_add_executor_job(os.path.isfile, path):
            return _err("china_city.json 不存在（放在集成 data/ 目录下）", 404)
        return web.FileResponse(
            path, headers={"Cache-Control": "public, max-age=86400",
                           "X-Content-Type-Options": "nosniff"}
        )


class FootprintSubwayCandidatesView(_BaseDBView):
    """地铁补全候选：实时检测 GPS 断档 + 地铁匹配。

    悬浮窗点「🧩 地铁补全」时调用；返回按日期倒序的待补全天/段列表。
    """

    url = "/api/ha_data_store/footprint/subway/candidates"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_subway_candidates"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        from . import footprint_subway as _fs
        user = str(request.query.get("user") or "").strip()
        items = await self._exec_in_executor(hass, _fs.find_candidates, self._db_path, user)
        return self.json({"success": True, "items": items, "count": len(items)})


class FootprintSubwayFillView(_BaseDBView):
    """补全指定日期（body: {"user": "...", "dates": ["2026-11-30", ...]}）。"""

    url = "/api/ha_data_store/footprint/subway/fill"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_subway_fill"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        user = str(body.get("user") or request.query.get("user") or "").strip()
        dates = body.get("dates") or []
        if isinstance(dates, str):
            dates = [d.strip() for d in dates.split(",") if d.strip()]
        dates = [str(d).strip() for d in dates if str(d).strip()]
        if not user or not dates:
            return _err("缺少 user 或 dates", 400)
        from . import footprint_subway as _fs
        config_dir = getattr(getattr(hass, "config", None), "config_dir", "") or ""
        # dry_run=1：只预览（不写库），供前端确认后再补
        dry_run = bool(body.get("dry_run")) or str(
            request.query.get("dry_run") or ""
        ).lower() in ("1", "true", "yes")
        result = await self._exec_in_executor(
            hass, _fs.fill_days, self._db_path, user, dates, config_dir, dry_run
        )
        if not result.get("success"):
            return _err(result.get("error") or "补全失败", 400)
        if not dry_run:
            changed_days = [
                str(item.get("date") or "").strip()
                for item in (result.get("days") or [])
                if isinstance(item, dict) and int(item.get("filled") or 0) > 0
            ]
            changed_days = [d for d in changed_days if d]
            manager = hass.data.get(DOMAIN, {}).get("footprint_manager")
            if manager is not None and changed_days:
                manager.schedule_auto_backfill(changed_days)
        return self.json(result)


class FootprintSubwayIgnoreView(_BaseDBView):
    """忽略指定日期（不再出现在候选列表）。"""

    url = "/api/ha_data_store/footprint/subway/ignore"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_subway_ignore"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        user = str(body.get("user") or "").strip()
        reason = str(body.get("reason") or "").strip()
        dates = body.get("dates") or []
        if isinstance(dates, str):
            dates = [d.strip() for d in dates.split(",") if d.strip()]
        dates = [str(d).strip() for d in dates if str(d).strip()]
        if not user or not dates:
            return _err("缺少 user 或 dates", 400)
        from . import footprint_subway as _fs
        result = await self._exec_in_executor(
            hass, _fs.ignore_days, self._db_path, user, dates, reason
        )
        return self.json(result)

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        from . import footprint_subway as _fs
        user = str(request.query.get("user") or "").strip()
        items = await self._exec_in_executor(hass, _fs.list_ignored, self._db_path, user)
        return self.json({"success": True, "items": items})

    async def delete(self, request: web.Request) -> web.Response:
        """撤销补全（body: {"user": "...", "dates": [...]}）：删补点 + 恢复中间零星点。"""
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        user = str((body or {}).get("user") or "").strip()
        dates = (body or {}).get("dates") or []
        if isinstance(dates, str):
            dates = [d.strip() for d in dates.split(",") if d.strip()]
        dates = [str(d).strip() for d in dates if str(d).strip()]
        if not user or not dates:
            return _err("缺少 user 或 dates", 400)
        from . import footprint_subway as _fs
        config_dir = getattr(getattr(hass, "config", None), "config_dir", "") or ""
        removed = await self._exec_in_executor(
            hass, _fs.clear_filled, self._db_path, user, dates, config_dir
        )
        return self.json({"success": True, "removed": removed})


class FootprintUnifiedDayView(_BaseDBView):
    """一生足迹 + 通讯 + 账单 联合查询（某一天的详细数据，字段可选）。

    额外参数 `with_region=1`：三段字段集末尾补 `province` / `city` / `district`
    （账单 district 取 location）；不传时保持原默认字段集，向后兼容。
    """

    url = "/api/ha_data_store/unified/day"

    perm_group = "api_data"
    name = "api:ha_data_store:unified_day"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        day = str(request.query.get("date") or "").strip()
        if not day:
            return _err("缺少 date", 400)
        user = str(request.query.get("user") or "").strip()
        sections = str(request.query.get("sections") or "").strip()
        fp_fields = str(request.query.get("footprint_fields") or "").strip()
        comm_fields = str(request.query.get("comm_fields") or "").strip()
        bill_fields = str(request.query.get("bill_fields") or "").strip()
        try:
            limit = int(request.query.get("limit") or 500)
        except (TypeError, ValueError):
            limit = 500
        with_region = str(request.query.get("with_region") or "").strip().lower() in (
            "1", "true", "yes", "on",
        )

        from . import footprint_unified as _fu
        from ..comm.comm import resolve_comm_type_name

        try:
            type_name = await self._exec_in_executor(
                hass, resolve_comm_type_name, self._db_path, ""
            )
        except Exception:  # noqa: BLE001
            type_name = ""
        comm_table = f"attr_{type_name}" if type_name else _fu.DEFAULT_COMM_TABLE

        result = await self._exec_in_executor(
            hass, _fu.day_bundle, self._db_path, day, user, comm_table,
            sections, fp_fields, comm_fields, bill_fields, limit, with_region,
        )
        if not result.get("success"):
            return _err(result.get("error") or "查询失败", 400)
        return self.json(result)


class FootprintHeatmapView(_BaseDBView):
    """地图热力图数据（网格聚合，输出对齐高德/Leaflet.heat）。"""

    url = "/api/ha_data_store/heatmap"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_heatmap"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        start = str(request.query.get("start") or "").strip()
        end = str(request.query.get("end") or "").strip()
        if not start or not end:
            return _err("缺少 start / end（YYYY-MM-DD）", 400)
        user = str(request.query.get("user") or "").strip()
        try:
            hour_from = int(request.query.get("hour_from") or 0)
            hour_to = int(request.query.get("hour_to") or 23)
        except (TypeError, ValueError):
            hour_from, hour_to = 0, 23
        try:
            grid = float(request.query.get("grid") or 0.001)
        except (TypeError, ValueError):
            grid = 0.001
        try:
            limit = int(request.query.get("limit") or 5000)
        except (TypeError, ValueError):
            limit = 5000
        # weight=count（点数热力）/ dwell（停留时长热力，单位分钟）
        weight = str(request.query.get("weight") or "count").strip().lower()
        if weight not in ("count", "dwell"):
            weight = "count"

        from . import footprint_unified as _fu
        result = await self._exec_in_executor(
            hass, _fu.heatmap, self._db_path, start, end,
            hour_from, hour_to, grid, user, limit, weight,
        )
        if not result.get("success"):
            return _err(result.get("error") or "热力图计算失败", 400)
        return self.json(result)


def _comm_backfill_tables(db_path: str) -> list[str]:
    """所有通讯表：attr_type_defs mode=comm + 结构符合通讯特征的表。"""
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        names: list[str] = []
        try:
            for row in conn.execute(
                f"SELECT type_name FROM {TABLE_ATTR_TYPE_DEFS} "
                "WHERE LOWER(IFNULL(mode, '')) = ?", (ATTR_MODE_COMM,)
            ).fetchall():
                name = str(row[0] or "").strip()
                if name:
                    names.append(get_attr_table_name(name))
        except sqlite3.Error:
            pass
        try:
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'attr_%'"
            ).fetchall():
                tbl = str(row[0] or "")
                if not tbl or tbl == TABLE_ATTR_TYPE_DEFS:
                    continue
                try:
                    cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{tbl}")')}
                except sqlite3.Error:
                    continue
                if {"my_number", "party_number", "time"} <= cols:
                    names.append(tbl)
        except sqlite3.Error:
            pass
        out: list[str] = []
        for tbl in names:
            if tbl and tbl not in out:
                out.append(tbl)
        return out
    finally:
        conn.close()


def _create_backfill_job(db_path: str, params: dict) -> int:
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        cur = conn.execute(
            f"INSERT INTO {TABLE_FOOTPRINT_BACKFILL_JOBS} "
            "(created_at, status, source_persons, target_types, target_persons, "
            "match_mode, include_unassigned, mode, start_date, end_date, counts_json, note) "
            "VALUES (?, 'running', ?, ?, ?, ?, ?, ?, ?, ?, '{{}}', ?)",
            (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                json.dumps(params.get("source_persons") or [], ensure_ascii=False),
                json.dumps(params.get("target_types") or [], ensure_ascii=False),
                json.dumps(params.get("target_persons") or [], ensure_ascii=False),
                str(params.get("match_mode") or "same_first"),
                1 if params.get("include_unassigned") else 0,
                str(params.get("mode") or "missing"),
                str(params.get("start") or ""),
                str(params.get("end") or ""),
                str(params.get("note") or ""),
            ),
        )
        # 新任务落库后裁剪：只保留最近 FOOTPRINT_BACKFILL_KEEP 次任务及其撤销快照
        try:
            _prune_backfill_jobs(conn)
        except sqlite3.Error as exc:
            _log("warning", "[footprint] 回填历史清理失败: %s", exc)
        conn.commit()
        return int(cur.lastrowid or 0)
    finally:
        conn.close()


def _finish_backfill_job(db_path: str, job_id: int, result: dict, error: str = "") -> None:
    if not job_id:
        return
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        counts = {k: v for k, v in (result or {}).items() if k not in ("success",)}
        conn.execute(
            f"UPDATE {TABLE_FOOTPRINT_BACKFILL_JOBS} SET finished_at = ?, "
            "status = ?, counts_json = ?, error = ? WHERE id = ?",
            (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "failed" if error or not (result or {}).get("success", True) else "done",
                json.dumps(counts, ensure_ascii=False),
                str(error or ""),
                int(job_id),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _undo_backfill_job(db_path: str, job_id: int) -> dict:
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        job = conn.execute(
            f"SELECT * FROM {TABLE_FOOTPRINT_BACKFILL_JOBS} WHERE id = ?", (int(job_id),)
        ).fetchone()
        if not job:
            return {"success": False, "error": "任务不存在"}
        if int(job["undone"] or 0):
            return {"success": False, "error": "该任务已撤销"}
        changes = conn.execute(
            f"SELECT * FROM {TABLE_FOOTPRINT_BACKFILL_CHANGES} "
            "WHERE job_id = ? ORDER BY id DESC", (int(job_id),)
        ).fetchall()
        restored = conflicts = 0
        for ch in changes:
            tbl = str(ch["table_name"] or "")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", tbl):
                conflicts += 1
                continue
            try:
                old = json.loads(str(ch["old_json"] or "{}"))
                new = json.loads(str(ch["new_json"] or "{}"))
            except Exception:  # noqa: BLE001
                conflicts += 1
                continue
            if not isinstance(old, dict) or not isinstance(new, dict):
                conflicts += 1
                continue
            cols = [c for c in new.keys() if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", c)]
            if not cols:
                conflicts += 1
                continue
            try:
                row = conn.execute(
                    f'SELECT {", ".join(chr(34)+c+chr(34) for c in cols)} '
                    f'FROM "{tbl}" WHERE id = ?', (int(ch["row_id"]),)
                ).fetchone()
            except sqlite3.Error:
                conflicts += 1
                continue
            if not row:
                conflicts += 1
                continue
            same = True
            for c in cols:
                if str(row[c] if row[c] is not None else "") != str(new.get(c) if new.get(c) is not None else ""):
                    same = False
                    break
            if not same:
                conflicts += 1
                continue
            sets = ", ".join(f'"{c}" = ?' for c in cols)
            try:
                conn.execute(
                    f'UPDATE "{tbl}" SET {sets} WHERE id = ?',
                    tuple(old.get(c) for c in cols) + (int(ch["row_id"]),),
                )
                restored += 1
            except sqlite3.Error:
                conflicts += 1
        conn.execute(
            f"UPDATE {TABLE_FOOTPRINT_BACKFILL_JOBS} SET undone = 1, status = 'undone', "
            "finished_at = ? WHERE id = ?",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), int(job_id)),
        )
        conn.commit()
        return {"success": True, "job_id": int(job_id),
                "restored": restored, "conflicts": conflicts,
                "total": len(changes)}
    finally:
        conn.close()


def _backfill_jobs(db_path: str, limit: int = 30) -> list[dict]:
    conn = _db(db_path)
    try:
        ensure_footprint_tables(conn)
        rows = conn.execute(
            f"SELECT * FROM {TABLE_FOOTPRINT_BACKFILL_JOBS} ORDER BY id DESC LIMIT ?",
            (max(1, min(200, int(limit))),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


class FootprintBackfillCoordsView(_BaseDBView):
    """用一生足迹的点回填通讯 / 账单 / 健康坐标（支持按人/跨人/全部）。"""

    url = "/api/ha_data_store/footprint/backfill_coords"
    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_backfill_coords"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        target = str(body.get("target") or "both").strip().lower()
        mode = str(body.get("mode") or "missing").strip().lower()
        if mode not in ("missing", "all"):
            mode = "missing"
        start = str(body.get("start") or "").strip() or None
        end = str(body.get("end") or "").strip() or None
        try:
            window = float(body.get("window") or 300)
        except (TypeError, ValueError):
            window = 300.0
        source_persons = _gf_list(body.get("source_persons"))
        target_persons = _gf_list(body.get("target_persons"))
        match_mode = str(body.get("match_mode") or "same_first").strip().lower()
        if match_mode not in ("same_only", "same_first", "any"):
            match_mode = "same_first"
        include_unassigned = bool(body.get("include_unassigned"))
        preview = bool(body.get("preview"))
        target_types = (
            _gf_list(body.get("target_types"))
            or (["comm", "bill"] if target == "both" else [target])
        )
        if target == "all":
            target_types = ["comm", "bill", "health"]
        if target == "comm":
            target_types = ["comm"]
        elif target == "bill":
            target_types = ["bill"]
        elif target == "health":
            target_types = ["health"]
        target_types = [t for t in target_types if t in ("comm", "bill", "health")]

        from . import footprint_geo_fill as _gf

        comm_tables = await self._exec_in_executor(
            hass, _comm_backfill_tables, self._db_path
        ) or [_gf.DEFAULT_COMM_TABLE]
        params = {
            "source_persons": source_persons,
            "target_persons": target_persons,
            "target_types": target_types,
            "match_mode": match_mode,
            "include_unassigned": include_unassigned,
            "mode": mode,
            "start": start or "",
            "end": end or "",
        }
        job_id = 0
        if not preview:
            job_id = await self._exec_in_executor(
                hass, _create_backfill_job, self._db_path, params
            )

        result = await self._exec_in_executor(
            hass,
            partial(
                _gf.backfill, self._db_path, _gf.DEFAULT_COMM_TABLE,
                target, mode, start, end, window,
                comm_tables=comm_tables,
                source_persons=source_persons,
                target_persons=target_persons,
                match_mode=match_mode,
                include_unassigned=include_unassigned,
                job_id=job_id,
                preview=preview,
                target_types=target_types,
            ),
        )
        if job_id:
            await self._exec_in_executor(
                hass, _finish_backfill_job, self._db_path, job_id, result,
                "" if result.get("success") else str(result.get("error") or ""),
            )
        result["job_id"] = job_id
        result["preview"] = preview
        if not result.get("success"):
            return _err(result.get("error") or "回填失败", 400)
        _log("info", "[footprint] 坐标回填 %s/%s/%s：通讯命中 %s，账单命中 %s",
             target, mode, match_mode,
             (result.get("comm") or {}).get("matched", 0),
             (result.get("bill") or {}).get("matched", 0))
        return self.json(result)


def _gf_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


class FootprintBackfillJobsView(_BaseDBView):
    """回填任务列表。"""

    url = "/api/ha_data_store/footprint/backfill/jobs"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_backfill_jobs"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            limit = int(request.query.get("limit") or 30)
        except (TypeError, ValueError):
            limit = 30
        jobs = await self._exec_in_executor(
            hass, _backfill_jobs, self._db_path, limit
        )
        for job in jobs:
            for key in ("source_persons", "target_types", "target_persons", "counts_json"):
                try:
                    job[key] = json.loads(str(job.get(key) or "{}"))
                except Exception:  # noqa: BLE001
                    pass
        return self.json({"success": True, "jobs": jobs})


class FootprintBackfillUndoView(_BaseDBView):
    """撤销一次回填任务。"""

    url = "/api/ha_data_store/footprint/backfill/undo"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_backfill_undo"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        try:
            job_id = int((body or {}).get("job_id") or 0)
        except (TypeError, ValueError):
            job_id = 0
        if not job_id:
            return _err("缺少 job_id", 400)
        result = await self._exec_in_executor(
            hass, _undo_backfill_job, self._db_path, job_id
        )
        if not result.get("success"):
            return _err(result.get("error") or "撤销失败", 400)
        return self.json(result)


class FootprintSubwayCheckView(_BaseDBView):
    """检查地铁数据文件是否可用（存在 / kind=line / kind=station）。"""

    url = "/api/ha_data_store/footprint/subway/check"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_subway_check"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        paths = body.get("paths") or []
        if isinstance(paths, str):
            paths = [p.strip() for p in paths.replace(";", ",").replace("\n", ",").split(",")]
        paths = [str(p).strip() for p in paths if str(p).strip()]
        if not paths:
            return _err("缺少 paths", 400)
        from . import footprint_subway as _fs
        config_dir = getattr(getattr(hass, "config", None), "config_dir", "") or ""
        items = await self._exec_in_executor(hass, _fs.check_files, paths, config_dir)
        return self.json({"success": True, "items": items})


class FootprintSubwayImportView(_BaseDBView):
    """导入 Overpass Turbo 导出的 GeoJSON，转换成补全用的标准格式并落盘。"""

    url = "/api/ha_data_store/footprint/subway/import"
    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_subway_import"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            return _err("请求体需为 JSON", 400)
        city = str(body.get("city") or "").strip()[:20] or "城市"
        # 城市名直接拼入文件名，必须净化，防止 ../ 路径穿越
        city = "".join(ch for ch in city if ch.isalnum() or ch in ("_", "-")) or "城市"
        data = body.get("data")
        if not isinstance(data, dict):
            return _err("缺少 data（GeoJSON FeatureCollection）", 400)
        from . import footprint_subway as _fs
        config_dir = getattr(getattr(hass, "config", None), "config_dir", "") or ""
        result = await self._exec_in_executor(
            hass, _fs.import_overpass, config_dir, city, data
        )
        if not result.get("success"):
            return _err(result.get("error") or "导入失败", 400)
        _log("info", "[footprint] 地铁数据已导入 %s：%d 线 / %d 站",
             result.get("path"), result.get("lines", 0), result.get("stations", 0))
        return self.json(result)


class FootprintDwellView(_BaseDBView):
    """停留段明细：哪里待了多久（起点/终点时间、时长、坐标、区县）。"""

    url = "/api/ha_data_store/footprint/dwell"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_dwell"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip()
        start = str(request.query.get("start") or "").strip()
        end = str(request.query.get("end") or "").strip()
        try:
            min_minutes = int(request.query.get("min_minutes") or 10)
        except (TypeError, ValueError):
            min_minutes = 10
        try:
            limit = int(request.query.get("limit") or 500)
        except (TypeError, ValueError):
            limit = 500
        from . import footprint_dwell as _dw
        result = await self._exec_in_executor(
            hass, _dw.dwell_segments, self._db_path, user, start, end,
            min_minutes, _dw._RADIUS_M, limit,
        )
        return self.json(result)


class FootprintDwellSummaryView(_BaseDBView):
    """停留排行：按 100 米网格聚合「最常待的地方」。"""

    url = "/api/ha_data_store/footprint/dwell/summary"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_dwell_summary"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip()
        start = str(request.query.get("start") or "").strip()
        end = str(request.query.get("end") or "").strip()
        try:
            min_minutes = int(request.query.get("min_minutes") or 10)
        except (TypeError, ValueError):
            min_minutes = 10
        try:
            limit = int(request.query.get("limit") or 50)
        except (TypeError, ValueError):
            limit = 50
        from . import footprint_dwell as _dw
        result = await self._exec_in_executor(
            hass, _dw.dwell_summary, self._db_path, user, start, end,
            min_minutes, limit,
        )
        return self.json(result)


class FootprintTimelineView(_BaseDBView):
    """当日事件流：足迹（每 5 分钟采样 1 点）+ 通讯 + 账单，按时间排序。

    参数
    ----
    date        必填，`YYYY-MM-DD`
    user        留空 = 全部用户
    limit       三段共用的默认上限（默认 1000，1~5000）
    fp_limit / comm_limit / bill_limit   分段上限（0 = 继承 limit）
    content_len 通讯 content 截断字数（0 = 全文）
    channels    通讯 channel 白名单，逗号分隔（如 `语音,短信`）；不传 = 全含
    summary     1/0，是否返回分类汇总（默认 1）
    with_region 1/0，是否给每条事件附加 `province` / `city` / `district`
                （默认 0；不开时输出与旧版完全一致，向后兼容）

    返回里 `counts` / `counts_by_channel` / `truncated` / `summary` 均为新增字段，
    老调用方只读 `items` / `count` 时行为不变。
    """

    url = "/api/ha_data_store/footprint/timeline"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_timeline"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        day = str(request.query.get("date") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            return _err("date 需为 YYYY-MM-DD", 400)
        user = str(request.query.get("user") or "").strip()

        def _int(name: str, default: int) -> int:
            raw = request.query.get(name)
            if raw is None or str(raw).strip() == "":
                return default
            try:
                return int(str(raw).strip())
            except (TypeError, ValueError):
                return default

        limit = _int("limit", 1000)
        content_len = _int("content_len", 0)
        fp_limit = _int("fp_limit", 0)
        comm_limit = _int("comm_limit", 0)
        bill_limit = _int("bill_limit", 0)
        channels = str(request.query.get("channels") or "").strip()
        want_summary = _int("summary", 1) != 0
        with_region = str(request.query.get("with_region") or "").strip().lower() in (
            "1", "true", "yes", "on",
        )

        from . import footprint_dwell as _dw
        from ..comm.comm import resolve_comm_type_name

        try:
            type_name = await self._exec_in_executor(
                hass, resolve_comm_type_name, self._db_path, ""
            )
        except Exception:  # noqa: BLE001
            type_name = ""
        comm_table = f"attr_{type_name}" if type_name else _dw.DEFAULT_COMM_TABLE

        result = await self._exec_in_executor(
            hass, _dw.day_timeline, self._db_path, day, user, comm_table,
            limit, content_len, fp_limit, comm_limit, bill_limit, channels,
            with_region,
        )
        if not result.get("success"):
            return _err(result.get("error") or "查询失败", 400)
        if not want_summary:
            result.pop("summary", None)
        return self.json(result)


class FootprintCitiesView(_BaseDBView):
    """到访城市列表：每城市的总时长 / 访问次数 / 天数 / 首末日期。"""

    url = "/api/ha_data_store/footprint/cities"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_cities"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip()
        start = str(request.query.get("start") or "").strip()
        end = str(request.query.get("end") or "").strip()
        try:
            min_minutes = int(request.query.get("min_minutes") or 20)
        except (TypeError, ValueError):
            min_minutes = 20
        from . import footprint_dwell as _dw
        result = await self._exec_in_executor(
            hass, _dw.visited_cities, self._db_path, user, start, end, min_minutes,
        )
        return self.json(result)


class FootprintCitiesSummaryView(_BaseDBView):
    """到访城市汇总：**足迹 + 通讯 + 账单**，以城市为主键（并集）。

    足迹来自物化表 `footprint_city_summary`（毫秒级）；通讯现算 `attr_comm_records`
    （`location` = 发生地 / `party_place` = 归属地）；账单读 `personal_bills.city`
    （回填时写入的市，只有有坐标的账单才有）。三组都放回同一个 item。

    粒度参数
    --------
    level       `city`（默认，旧行为） / `district`（按「城市 × 区县」输出，
                item 额外带 `district` 字段；也接受 `with_district=1` 作为别名）
    blocks      `top`（默认）/ `recent` / `both` / `none`
    block_limit 到访块条数（默认 10，上限 50）
    """

    url = "/api/ha_data_store/footprint/cities_summary"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_cities_summary"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip()
        # blocks=top（默认，最久的 N 段）/ recent（最近 N 段）/ both / none
        blocks = str(request.query.get("blocks") or "top").strip()
        try:
            block_limit = int(request.query.get("block_limit") or 10)
        except (TypeError, ValueError):
            block_limit = 10
        level = str(request.query.get("level") or "").strip().lower()
        if not level and str(request.query.get("with_district") or "").strip().lower() in (
            "1", "true", "yes", "on",
        ):
            level = "district"
        if level not in ("city", "district"):
            level = "city"
        from .footprint_cities import cities_summary
        result = await self._exec_in_executor(
            hass, cities_summary, self._db_path, user, blocks, block_limit, level
        )
        return self.json(result)


class FootprintCitiesRebuildView(_BaseDBView):
    """重建城市汇总：先重算全部日的「日 × 城」表，再物化 summary。

    只在数据改动后（或首次启用该图层）调一次；日常读取走 `cities_summary`。
    """

    url = "/api/ha_data_store/footprint/cities_rebuild"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_cities_rebuild"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        user = str(body.get("user") or request.query.get("user") or "").strip()
        # recalc=0 时只刷新物化（距离已在 footprint_city_daily 里），不重算日汇总
        _rc = body.get("recalc")
        if _rc is None:
            _rc = request.query.get("recalc", "1")
        do_recalc = str(_rc).strip().lower() not in ("0", "false", "no", "off")
        manager = hass.data.get(DOMAIN, {}).get("footprint_manager")
        if manager is None:
            return _err("足迹模块未就绪", 503)
        done = []
        if do_recalc:
            done = await manager.async_recalc(user or None, "2000-01-01",
                                              _today_str(_tz(hass)), True)
        from .footprint_cities import refresh_city_summary
        info = await self._exec_in_executor(hass, refresh_city_summary, self._db_path, user)
        return self.json({
            "success": True, "recalc_days": len(done or []), "summary": info,
        })


class FootprintCityStatsView(_BaseDBView):
    """按城市查询到访时长 / 次数（`bucket=day|month|year`）。"""

    url = "/api/ha_data_store/footprint/city_stats"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_city_stats"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        city = str(request.query.get("city") or "").strip()
        if not city:
            return _err("缺少 city（如 西安市）", 400)
        user = str(request.query.get("user") or "").strip()
        start = str(request.query.get("start") or "").strip()
        end = str(request.query.get("end") or "").strip()
        bucket = str(request.query.get("bucket") or "month").lower()
        try:
            min_minutes = int(request.query.get("min_minutes") or 20)
        except (TypeError, ValueError):
            min_minutes = 20
        from . import footprint_dwell as _dw
        result = await self._exec_in_executor(
            hass, _dw.city_stats, self._db_path, city, user, start, end,
            min_minutes, bucket,
        )
        if not result.get("success"):
            return _err(result.get("error") or "查询失败", 400)
        return self.json(result)


class FootprintCityDrilldownView(_BaseDBView):
    """城市里程逐级下钻：全部→年→月→日→小时（每个时间桶 × 省市县里程）。

    参数
    ----
    user     留空 = 全部用户
    scope    all（按年）/ year（按月）/ month（按日）/ day（按小时）
    value    scope=year 用 YYYY；month 用 YYYY-MM；day 用 YYYY-MM-DD
             （也接受 year / month / date 别名参数；scope 缺省时按传入参数推断）
    level    province / city / district（默认 city）
    fill     1 = 补齐空桶（年/月按日历、小时 0~23）；默认 0 只返回有数据的桶

    数据源：年/月/日读 `footprint_city_daily`；day 的小时层直接扫 `footprint_points`。
    """

    url = "/api/ha_data_store/footprint/city_drilldown"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_city_drilldown"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip()
        scope = str(request.query.get("scope") or "").strip().lower()
        value = str(request.query.get("value") or "").strip()
        if not scope:
            if request.query.get("date") or request.query.get("day"):
                scope = "day"
            elif request.query.get("month"):
                scope = "month"
            elif request.query.get("year"):
                scope = "year"
            else:
                scope = "all"
        if not value:
            if scope == "year":
                value = str(request.query.get("year") or "").strip()
            elif scope == "month":
                value = str(request.query.get("month") or "").strip()
            elif scope == "day":
                value = str(request.query.get("date") or request.query.get("day") or "").strip()
        level = str(request.query.get("level") or "city").strip()
        fill = str(request.query.get("fill") or "").strip().lower() in (
            "1", "true", "yes", "on",
        )
        from . import footprint_drill as _dr
        result = await self._exec_in_executor(
            hass, _dr.city_drilldown, self._db_path, user, scope, value, level, fill,
        )
        if not result.get("success"):
            return _err(result.get("error") or "查询失败", 400)
        return self.json(result)


class FootprintDailyRegionsView(_BaseDBView):
    """按日期返回每日里程与地点（省市县可选）。

    参数
    ----
    user    留空 = 全部用户
    start / end  YYYY-MM-DD，都可省略（省略 = 全部数据）
    level   province / city / district（默认 city）
    fill    1 = 补齐 start~end（或数据首末日期）之间无数据日期；默认 0

    `distance_m` = footprint_daily 当日总里程；`regions[].distance_m` 为行政区分摊
    （只归集同县区相邻位移，合计可能小于 `distance_m`）。
    """

    url = "/api/ha_data_store/footprint/daily_regions"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_daily_regions"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip()
        start = str(request.query.get("start") or "").strip()
        end = str(request.query.get("end") or "").strip()
        level = str(request.query.get("level") or "city").strip()
        fill = str(request.query.get("fill") or "").strip().lower() in (
            "1", "true", "yes", "on",
        )
        from . import footprint_drill as _dr
        result = await self._exec_in_executor(
            hass, _dr.daily_regions, self._db_path, user, start, end, level, fill,
        )
        if not result.get("success"):
            return _err(result.get("error") or "查询失败", 400)
        return self.json(result)


class FootprintDistanceByTransportView(_BaseDBView):
    """分交通方式里程趋势（日 / 月 / 年）。"""

    url = "/api/ha_data_store/footprint/distance_by_transport"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_distance_by_transport"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip()
        start = str(request.query.get("start") or "").strip()
        end = str(request.query.get("end") or "").strip()
        bucket = str(request.query.get("bucket") or "day").lower()
        try:
            limit = int(request.query.get("limit") or 1000)
        except (TypeError, ValueError):
            limit = 1000
        from . import footprint_dwell as _dw
        result = await self._exec_in_executor(
            hass, _dw.distance_by_transport, self._db_path, user,
            start, end, bucket, limit,
        )
        return self.json(result)


class FootprintCompareView(_BaseDBView):
    """同比 / 环比：两个周期的点数、里程（按交通方式）、移动时长。"""

    url = "/api/ha_data_store/footprint/compare"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_compare"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        scope = str(request.query.get("scope") or "month").lower()
        base = str(request.query.get("base") or "").strip()
        target = str(request.query.get("target") or "").strip()
        if not base or not target:
            return _err("缺少 base / target（如 2026-11 与 2025-11）", 400)
        result = await self._exec_in_executor(
            hass, _compare_periods, self._db_path, user, scope, base, target
        )
        return self.json(result)


class FootprintPlacesView(_BaseDBView):
    """常去地点列表（家 / 公司 / 其他）。"""

    url = "/api/ha_data_store/footprint/places"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_places"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip()
        from . import footprint_places as _pl
        items = await self._exec_in_executor(hass, _pl.list_places, self._db_path, user)
        out: dict = {"success": True, "items": items, "count": len(items)}
        if not items:
            # 表空：告诉用户先跑重建（GET 不自动跑，避免慢查询）
            out["hint"] = (
                "还没有常去地点数据，先调用 "
                "POST /api/ha_data_store/footprint/places/rebuild "
                '{"user":"me","days":180} 生成一次'
            )
        return self.json(out)


class FootprintPlacesRebuildView(_BaseDBView):
    """重建常去地点（保留手动命名）。"""

    url = "/api/ha_data_store/footprint/places/rebuild"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_places_rebuild"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        user = str(body.get("user") or "").strip()
        try:
            days = int(body.get("days") or 180)
        except (TypeError, ValueError):
            days = 180
        try:
            min_minutes = int(body.get("min_minutes") or 20)
        except (TypeError, ValueError):
            min_minutes = 20
        try:
            min_visits = int(body.get("min_visits") or 3)
        except (TypeError, ValueError):
            min_visits = 3
        try:
            radius_m = float(body.get("radius_m") or 150)
        except (TypeError, ValueError):
            radius_m = 150.0
        radius_m = min(max(radius_m, 20.0), 2000.0)
        try:
            grid = float(body.get("grid") or 0)
        except (TypeError, ValueError):
            grid = 0.0
        from . import footprint_places as _pl
        result = await self._exec_in_executor(
            hass, _pl.rebuild_places, self._db_path, user,
            days, min_minutes, min_visits, radius_m, grid,
        )
        return self.json(result)


class FootprintPlacesRenameView(_BaseDBView):
    """给常去地点命名 / 标类型（home / work / other）。"""

    url = "/api/ha_data_store/footprint/places/rename"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_places_rename"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        try:
            place_id = int(body.get("id") or 0)
        except (TypeError, ValueError):
            place_id = 0
        if not place_id:
            return _err("缺少 id", 400)
        from . import footprint_places as _pl
        result = await self._exec_in_executor(
            hass, _pl.rename_place, self._db_path, place_id,
            str(body.get("name") or "").strip(),
            str(body.get("type") or "").strip(),
        )
        if not result.get("success"):
            return _err(result.get("error") or "改名失败", 400)
        return self.json(result)


class FootprintEntitiesView(_BaseDBView):
    """可用的定位实体列表（配置「数据来源=实体」时的搜索候选）。"""

    url = "/api/ha_data_store/footprint/entities"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_entities"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        q = str(request.query.get("q") or "").strip().lower()
        domain = str(request.query.get("domain") or "").strip()
        items: list[dict] = []
        try:
            states = hass.states.async_all()
        except Exception:  # noqa: BLE001
            states = []
        for state in states:
            entity_id = state.entity_id
            if entity_id.startswith("device_tracker.hds_footprint_"):
                continue  # 本集成自己的输出实体，不能当输入
            if domain and not entity_id.startswith(domain + "."):
                continue
            if not domain and entity_id.split(".", 1)[0] not in (
                "device_tracker", "person", "sensor"
            ):
                continue
            attrs = state.attributes or {}
            if attrs.get("latitude") is None or attrs.get("longitude") is None:
                continue
            name = str(attrs.get("friendly_name") or "")
            if q and q not in entity_id.lower() and q not in name.lower():
                continue
            items.append({
                "entity_id": entity_id,
                "name": name or entity_id,
                "state": str(state.state),
                "gps_accuracy": attrs.get("gps_accuracy"),
            })
        items.sort(key=lambda x: x["entity_id"])
        return self.json({"success": True, "items": items[:300], "count": len(items)})


class FootprintSubwayStationsView(_BaseDBView):
    """地铁站点列表（手动补全下拉用）。"""

    url = "/api/ha_data_store/footprint/subway/stations"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_subway_stations"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        from . import footprint_subway as _fs
        user = str(request.query.get("user") or "").strip()
        items = await self._exec_in_executor(hass, _fs.list_stations, self._db_path, user)
        return self.json({"success": True, "items": items})


class FootprintSubwayManualView(_BaseDBView):
    """手动补全：指定起点站 / 终点站 / 时间段，沿线路补点。"""

    url = "/api/ha_data_store/footprint/subway/manual"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_subway_manual"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        user = str(body.get("user") or "").strip()
        day = str(body.get("date") or "").strip()
        from_station = str(body.get("from_station") or "").strip()
        to_station = str(body.get("to_station") or "").strip()
        from_time = str(body.get("from_time") or "").strip()
        to_time = str(body.get("to_time") or "").strip()
        if not (user and day and from_station and to_station and from_time and to_time):
            return _err("缺少 user / date / from_station / to_station / from_time / to_time", 400)
        from . import footprint_subway as _fs
        config_dir = getattr(getattr(hass, "config", None), "config_dir", "") or ""
        result = await self._exec_in_executor(
            hass, _fs.fill_manual, self._db_path, user, day,
            from_station, to_station, from_time, to_time, config_dir,
        )
        if not result.get("success"):
            return _err(result.get("error") or "手动补全失败", 400)
        return self.json(result)


class FootprintSubwayFilledView(_BaseDBView):
    """已补全的日期（用于「撤销」列表）。"""

    url = "/api/ha_data_store/footprint/subway/filled"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_subway_filled"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        from . import footprint_subway as _fs
        user = str(request.query.get("user") or "").strip()
        items = await self._exec_in_executor(hass, _fs.list_filled, self._db_path, user)
        return self.json({"success": True, "items": items})


class FootprintRegionStatsView(_BaseDBView):
    """按行政区聚合（省/市/区县）。"""

    url = "/api/ha_data_store/footprint/region_stats"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_region_stats"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        scope = str(request.query.get("scope") or "year").lower()
        if scope not in ("date", "month", "year"):
            return _err("scope 只能是 date / month / year", 400)
        if scope == "date":
            value = str(request.query.get("date") or "").strip() or _today_str(_tz(hass))
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                return _err("date 需为 YYYY-MM-DD", 400)
            start = end = value
        elif scope == "month":
            value = str(request.query.get("month") or "").strip()
            if not re.fullmatch(r"\d{4}-\d{2}", value):
                return _err("month 需为 YYYY-MM", 400)
            start, end = f"{value}-01", f"{value}-31"
        else:
            value = str(request.query.get("year") or "").strip()
            if not re.fullmatch(r"\d{4}", value):
                return _err("year 需为 YYYY", 400)
            start, end = f"{value}-01-01", f"{value}-12-31"
        groups = await hass.async_add_executor_job(
            _region_stats, self._db_path, user, start, end
        )
        return self.json({
            "success": True, "user": user or "all", "scope": scope, "value": value,
            "start": start, "end": end, "groups": groups,
        })


class FootprintRegionsStatusView(_BaseDBView):
    """行政区数据状态（文件是否存在 / 是否已加载 / 加载耗时 / 区县数）。"""

    url = "/api/ha_data_store/footprint/regions/status"

    perm_group = "api_data"
    name = "api:ha_data_store:footprint_regions_status"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        stats = await hass.async_add_executor_job(
            resolver_stats, hass.config.config_dir
        )
        pend: dict = {}
        try:
            pend = await hass.async_add_executor_job(_region_pending_stats, self._db_path)
        except Exception:  # noqa: BLE001
            pend = {}
        return self.json({"success": True, **stats, **pend})


class FootprintRegionsFillView(_BaseDBView):
    """行政区维护：补全待查（region_checked=0）日期，可强制重查省市县为空的点。"""

    url = "/api/ha_data_store/footprint/regions/fill"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_regions_fill"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        user = str(body.get("user") or request.query.get("user") or "").strip() or None
        start = str(body.get("start") or request.query.get("start") or "").strip()
        end = str(body.get("end") or request.query.get("end") or "").strip()
        recheck = str(body.get("recheck_empty") or request.query.get("recheck_empty")
                      or "").strip().lower() in ("1", "true", "yes", "on")
        result = await hass.async_add_executor_job(
            _fill_pending_regions, self._db_path, user, start, end, recheck,
            hass.config.config_dir, _tz(hass),
        )
        if not result.get("success"):
            return _err(result.get("error") or "行政区补全失败", 400)
        if result.get("dates"):
            async_dispatcher_send(hass, SIGNAL_FP_DATA_UPDATED, {
                "users": result.get("users") or [],
                "dates": result.get("dates") or [],
            })
        return self.json(result)


class FootprintMaintainSettingView(_BaseDBView):
    """自动维护设置：新数据/启动自愈是否自动计算行政区、速度、交通、日汇总等。"""

    url = "/api/ha_data_store/footprint/maintain_setting"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_maintain_setting"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        flags = await hass.async_add_executor_job(get_auto_maintain_flags, self._db_path)
        auto_backfill = await hass.async_add_executor_job(
            get_auto_backfill_setting, self._db_path
        )
        return self.json({
            "success": True,
            "flags": flags,
            "auto_maintain": any(flags.values()),
            "auto_backfill": auto_backfill,
        })

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return _err("请求体需为 JSON", 400)
        if not isinstance(body, dict):
            return _err("请求体必须为 JSON 对象", 400)
        patch: dict = {}
        raw_flags = body.get("flags")
        if isinstance(raw_flags, dict):
            for name in FOOTPRINT_AUTO_FLAG_KEYS:
                if name in raw_flags:
                    patch[name] = _auto_bool(raw_flags.get(name), True)
        else:
            for name in FOOTPRINT_AUTO_FLAG_KEYS:
                if name in body:
                    patch[name] = _auto_bool(body.get(name), True)

        # 延迟自动回填设置：body.auto_backfill={enabled, delay_min}（或扁平字段）
        ab_patch: dict = {}
        raw_ab = body.get("auto_backfill")
        if isinstance(raw_ab, dict):
            if "enabled" in raw_ab:
                ab_patch["enabled"] = _auto_bool(raw_ab.get("enabled"), True)
            if "delay_min" in raw_ab and raw_ab.get("delay_min") not in (None, ""):
                try:
                    ab_patch["delay_min"] = int(float(raw_ab.get("delay_min")))
                except (TypeError, ValueError):
                    return _err("自动回填延迟需为数字（分钟）", 400)
        else:
            if "auto_backfill_enabled" in body:
                ab_patch["enabled"] = _auto_bool(body.get("auto_backfill_enabled"), True)
            if "auto_backfill_delay_min" in body and body.get("auto_backfill_delay_min") not in (None, ""):
                try:
                    ab_patch["delay_min"] = int(float(body.get("auto_backfill_delay_min")))
                except (TypeError, ValueError):
                    return _err("自动回填延迟需为数字（分钟）", 400)

        if not patch and not ab_patch and "auto_maintain" in body:
            # 兼容旧客户端：统一开关映射到所有项
            val = _auto_bool(body.get("auto_maintain"), True)
            patch = {name: val for name in FOOTPRINT_AUTO_FLAG_KEYS}
        if not patch and not ab_patch:
            return _err("缺少自动计算设置项", 400)

        manager = hass.data.get(DOMAIN, {}).get("footprint_manager")
        saved = await hass.async_add_executor_job(get_auto_maintain_flags, self._db_path)
        msg_parts: list[str] = []
        if patch:
            saved = await hass.async_add_executor_job(
                set_auto_maintain_flags, self._db_path, patch
            )
            if manager is not None:
                manager.set_auto_flags(saved)
            names = {"region": "行政区", "speed": "速度", "transport": "交通",
                     "daily": "日汇总", "city_daily": "城市日表"}
            summary = "，".join(
                f"{names.get(k, k)}={'开' if saved.get(k) else '关'}"
                for k in FOOTPRINT_AUTO_FLAG_KEYS
            )
            _log("info", "[footprint] 自动计算设置已保存：%s", summary)
            msg_parts.append("自动计算设置已保存：" + summary)
        saved_ab = await hass.async_add_executor_job(
            get_auto_backfill_setting, self._db_path
        )
        if ab_patch:
            saved_ab = await hass.async_add_executor_job(
                set_auto_backfill_setting, self._db_path, ab_patch
            )
            if manager is not None:
                manager.set_auto_backfill_setting(saved_ab)
            ab_text = (
                f"延迟自动回填：{'开' if saved_ab.get('enabled') else '关'}"
                f"（新足迹数据后 {saved_ab.get('delay_min')} 分钟触发）"
            )
            _log("info", "[footprint] %s", ab_text)
            msg_parts.append(ab_text)
        return self.json({
            "success": True,
            "flags": saved,
            "auto_maintain": any(saved.values()),
            "auto_backfill": saved_ab,
            "message": "；".join(msg_parts),
        })


class FootprintRegionsRebuildView(_BaseDBView):
    """删除缓存并重新加载行政区数据（会重新解析 CSV，耗时较长）。"""

    url = "/api/ha_data_store/footprint/regions/rebuild"

    perm_group = "db_edit"
    name = "api:ha_data_store:footprint_regions_rebuild"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        result = await hass.async_add_executor_job(
            _rebuild_regions, self._db_path, hass.config.config_dir
        )
        return self.json({"success": bool(result.get("ok")), **result})


class FootprintPeriodsView(_BaseDBView):
    url = "/api/ha_data_store/footprint/periods"
    perm_group = "api_data"
    name = "api:ha_data_store:footprint_periods"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        data = await hass.async_add_executor_job(_periods, self._db_path, user)
        return self.json({"success": True, "user": user or "all", **data})


class FootprintMonthDaysView(_BaseDBView):
    url = "/api/ha_data_store/footprint/month_days"
    perm_group = "api_data"
    name = "api:ha_data_store:footprint_month_days"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        month = str(request.query.get("month") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}", month):
            return _err("month 需为 YYYY-MM", 400)
        days = await hass.async_add_executor_job(_month_days, self._db_path, user, month)
        total = sum(float(item["distance_m"] or 0) for item in days)
        return self.json({
            "success": True, "user": user or "all", "month": month, "days": days,
            "total_days": len(days), "total_points": sum(int(item["point_count"] or 0) for item in days),
            "total_distance_m": round(total, 3), "total_distance_km": round(total / 1000, 3),
        })


class FootprintDayView(_BaseDBView):
    url = "/api/ha_data_store/footprint/day"
    perm_group = "api_data"
    name = "api:ha_data_store:footprint_day"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        day = str(request.query.get("date") or "").strip() or _today_str(_tz(hass))
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            return _err("date 需为 YYYY-MM-DD", 400)
        try:
            limit = max(0, int(request.query.get("limit") or 0))
        except ValueError:
            limit = 0
        fmt = "geojson" if str(request.query.get("format") or "").lower() == "geojson" else "json"
        # simplify=1：Douglas-Peucker 抽稀（容差可调，默认 10 米）
        simplify = str(request.query.get("simplify") or "").lower() in ("1", "true", "yes")
        try:
            tolerance = max(1.0, float(request.query.get("tolerance") or 10))
        except (TypeError, ValueError):
            tolerance = 10.0
        data = await hass.async_add_executor_job(
            _day_payload, self._db_path, user, day, limit, fmt
        )
        if simplify and data.get("points"):
            original = len(data["points"])
            data["points"] = _simplify_points(data["points"], tolerance)
            data["simplified"] = True
            data["original_count"] = original
            data["tolerance_m"] = tolerance
        return self.json({"success": True, "user": user or "all", "date": day, **data})


class FootprintSummaryView(_BaseDBView):
    url = "/api/ha_data_store/footprint/summary"
    perm_group = "api_data"
    name = "api:ha_data_store:footprint_summary"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip()
        scope = str(request.query.get("scope") or "date").lower()
        if scope not in ("date", "month", "year"):
            return _err("scope 只能是 date / month / year", 400)
        if scope == "date":
            value = str(request.query.get("date") or "").strip() or _today_str(_tz(hass))
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                return _err("date 需为 YYYY-MM-DD", 400)
        elif scope == "month":
            value = str(request.query.get("month") or "").strip()
            if not re.fullmatch(r"\d{4}-\d{2}", value):
                return _err("month 需为 YYYY-MM", 400)
        else:
            value = str(request.query.get("year") or "").strip()
            if not re.fullmatch(r"\d{4}", value):
                return _err("year 需为 YYYY", 400)
        data = await hass.async_add_executor_job(
            _summary, self._db_path, user or None, scope, value
        )
        return self.json({"success": True, **data})


class FootprintCalendarView(_BaseDBView):
    url = "/api/ha_data_store/footprint/calendar"
    perm_group = "api_data"
    name = "api:ha_data_store:footprint_calendar"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        month = str(request.query.get("month") or "").strip()
        if not month:
            month = _today_str(_tz(hass))[:7]
        if not re.fullmatch(r"\d{4}-\d{2}", month):
            return _err("month 需为 YYYY-MM", 400)
        days = await hass.async_add_executor_job(_calendar, self._db_path, user, month)
        return self.json({"success": True, "month": month, "days": days})


class FootprintDistanceByDayView(_BaseDBView):
    url = "/api/ha_data_store/footprint/distance_by_day"
    perm_group = "api_data"
    name = "api:ha_data_store:footprint_distance_by_day"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        end = str(request.query.get("end") or "").strip() or _today_str(_tz(hass))
        start = str(request.query.get("start") or "").strip() or end
        if not (re.fullmatch(r"\d{4}-\d{2}-\d{2}", start)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", end)):
            return _err("start/end 需为 YYYY-MM-DD", 400)
        if start > end:
            start, end = end, start
        series = await hass.async_add_executor_job(
            _distance_by_day, self._db_path, user, start, end
        )
        return self.json({"success": True, "user": user or "all", "start": start, "end": end,
                          "series": series, "total_distance_m": round(
                              sum(float(i["distance_m"] or 0) for i in series), 3)})


class FootprintLastView(_BaseDBView):
    url = "/api/ha_data_store/footprint/last"
    perm_group = "api_data"
    name = "api:ha_data_store:footprint_last"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        user = str(request.query.get("user") or "").strip() or None
        rows = await hass.async_add_executor_job(_last_points, self._db_path, user)
        return self.json({"success": True, "points": rows})


class FootprintUsersView(_BaseDBView):
    url = "/api/ha_data_store/footprint/users"
    perm_group = "api_data"
    name = "api:ha_data_store:footprint_users"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        items = await hass.async_add_executor_job(_user_stats, self._db_path, _tz(hass))
        return self.json({
            "success": True,
            "users": [item["user"] for item in items],
            "items": items,
        })


# =========================================================================== #
#  辅助（API 内部）                                                             #
# =========================================================================== #
def _opt_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_time_value(ts_raw: Any, time_text: Any, tz: int) -> int | None:
    """ts 优先（秒/毫秒）；否则解析 'YYYY-MM-DD HH:MM:SS'（按 HA 时区偏移）；都空=当前时间。"""
    if ts_raw not in (None, ""):
        try:
            value = int(float(ts_raw))
        except (TypeError, ValueError):
            return None
        if value > 10 ** 12:
            value //= 1000
        return value if value >= _MIN_TS else None
    text = str(time_text or "").strip()
    if not text:
        return int(time.time())
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            local_naive = datetime.strptime(text, fmt)
        except ValueError:
            continue
        utc_naive = local_naive - timedelta(hours=tz)
        return int(calendar.timegm(utc_naive.timetuple()))
    return None


async def _import_single_file(
    hass: HomeAssistant, db_path: str, file_path: str, config_id: str,
    dry_run: bool = False,
) -> web.Response:
    """单文件试导：路径必须落在 config 内且属于某个启用配置的目录。

    ``dry_run=True``：只统计会导入多少点/几天，写库后整体回滚，不动源文件。
    """
    config_dir = hass.config.config_dir
    try:
        target, _rel = _sec_paths.resolve_config_file(
            config_dir, file_path, allow_absolute=True)
    except _sec_paths.PathDenied as exc:
        return _err(exc.public_message, 403)
    if not await hass.async_add_executor_job(os.path.isfile, target):
        return _err("文件不存在", 404)

    def _run() -> dict:
        conn = _db(db_path)
        try:
            ensure_footprint_tables(conn)
            sql = f"SELECT * FROM {_CFG} WHERE enabled = 1"
            params: tuple = ()
            if config_id:
                sql += " AND id = ?"
                params = (config_id,)
            cfgs = [dict(row) for row in conn.execute(sql, params).fetchall()]
            if not cfgs:
                return {"error": "没有可用的启用配置", "imported": 0}
            rel = os.path.relpath(target, config_dir).replace(os.sep, "/")
            cfg = next((c for c in cfgs if rel.startswith(str(c["watch_dir"]).strip("/") + "/")
                        or rel == str(c["watch_dir"]).strip("/")), None)
            if cfg is None:
                return {"error": "文件不属于任何启用配置的监控目录", "imported": 0}
            cfg = dict(cfg, _root=os.path.dirname(target))
            res = _import_file(conn, cfg, target, rel, _tz(hass), dry_run=dry_run)
            if dry_run:
                conn.rollback()
                return {
                    **res, "dry_run": True, "user": cfg["user"],
                    "config_id": cfg["id"],
                }
            if res["dates"]:
                try:
                    resolver = get_resolver(config_dir)
                except Exception:  # noqa: BLE001
                    resolver = None
                done = _recalc_days(
                    conn, [(cfg["user"], d) for d in res["dates"]], _tz(hass),
                    resolver=resolver, commit_every=30,
                )
                _log_recalc_summary("单文件导入重算", done)
            conn.commit()
            return {**res, "user": cfg["user"], "config_id": cfg["id"]}
        finally:
            conn.close()

    result = await hass.async_add_executor_job(_run)
    if result.get("error"):
        return _err(result["error"], 400)
    manager = hass.data.get(DOMAIN, {}).get("footprint_manager")
    if manager and result.get("dates"):
        manager.mark_dirty([(result["user"], d) for d in result["dates"]])
    if manager and result.get("imported") and result.get("dates"):
        manager.schedule_auto_backfill(result["dates"])
    return web.json_response({"success": True, **result},
                             dumps=lambda obj: json.dumps(obj, ensure_ascii=False))


async def _sync_config_entity(hass: HomeAssistant, db_path: str, cfg: dict) -> None:
    """配置保存后同步传感器 / 定位实体（动态增删，无需重启）。"""
    try:
        from .footprint_entities import async_sync_sensor
        await async_sync_sensor(hass, db_path, cfg)
    except Exception as exc:  # noqa: BLE001
        _log("warning", "[footprint] 同步传感器失败 id=%s: %s", cfg.get("id"), exc)
    try:
        from ...device_tracker import async_sync_tracker
        await async_sync_tracker(hass, db_path, cfg)
    except Exception as exc:  # noqa: BLE001
        _log("warning", "[footprint] 同步定位实体失败 id=%s: %s", cfg.get("id"), exc)
    # 实体数据源：配置增删改后重新加载监听
    try:
        watcher = hass.data.get(DOMAIN, {}).get("footprint_entity_watcher")
        if watcher is not None:
            await watcher.async_reload()
    except Exception as exc:  # noqa: BLE001
        _log("warning", "[footprint] 实体数据源重载失败 id=%s: %s", cfg.get("id"), exc)


async def _remove_config_entity(hass: HomeAssistant, cfg_id: str) -> None:
    try:
        from .footprint_entities import async_remove_sensor
        await async_remove_sensor(hass, cfg_id)
    except Exception as exc:  # noqa: BLE001
        _log("warning", "[footprint] 移除传感器失败 id=%s: %s", cfg_id, exc)
    try:
        from ...device_tracker import async_remove_tracker
        await async_remove_tracker(hass, cfg_id)
    except Exception as exc:  # noqa: BLE001
        _log("warning", "[footprint] 移除定位实体失败 id=%s: %s", cfg_id, exc)
    # 关键：删除配置必须立刻重载实体数据源。
    # watcher 的 _configs 是进程内缓存，只在启动与「保存配置」时重载；若不在这里
    # 同步，源实体状态继续变化时会用已删的 user/config_id 继续写 footprint_points。
    try:
        watcher = hass.data.get(DOMAIN, {}).get("footprint_entity_watcher")
        if watcher is not None:
            await watcher.async_reload()
    except Exception as exc:  # noqa: BLE001
        _log("warning", "[footprint] 实体数据源重载失败(删除) id=%s: %s", cfg_id, exc)


# =========================================================================== #
#  注册入口                                                                     #
# =========================================================================== #
def register_api_views(hass: HomeAssistant, db_path: str) -> None:
    """注册一生足迹 API（配置管理 + 写入 + 查询）。"""
    for view_cls in (
        FootprintConfigsView,
        FootprintFilesView,
        FootprintPointsView,
        FootprintPointsTokenView,
        FootprintImportView,
        FootprintRecalcView,
        FootprintTransportView,
        FootprintEmbedView,
        FootprintGeoView,
        FootprintSubwayCandidatesView,
        FootprintSubwayFillView,
        FootprintSubwayIgnoreView,
        FootprintSubwayStationsView,
        FootprintSubwayManualView,
        FootprintSubwayImportView,
        FootprintSubwayCheckView,
        FootprintDwellView,
        FootprintDwellSummaryView,
        FootprintTimelineView,
        FootprintDistanceByTransportView,
        FootprintCitiesView,
        FootprintCitiesSummaryView,
        FootprintCitiesRebuildView,
        FootprintCityStatsView,
        FootprintCityDrilldownView,
        FootprintDailyRegionsView,
        FootprintCompareView,
        FootprintPlacesView,
        FootprintPlacesRebuildView,
        FootprintPlacesRenameView,
        FootprintEntitiesView,
        FootprintBackfillCoordsView,
        FootprintBackfillJobsView,
        FootprintBackfillUndoView,
        FootprintUnifiedDayView,
        FootprintHeatmapView,
        FootprintSubwayFilledView,
        FootprintRoutesView,
        FootprintStayPointsView,
        FootprintPatternView,
        FootprintOverviewView,
        FootprintRegionStatsView,
        FootprintRegionsStatusView,
        FootprintRegionsRebuildView,
        FootprintRegionsFillView,
        FootprintMaintainSettingView,
        FootprintPeriodsView,
        FootprintMonthDaysView,
        FootprintDayView,
        FootprintSummaryView,
        FootprintCalendarView,
        FootprintDistanceByDayView,
        FootprintLastView,
        FootprintUsersView,
    ):
        hass.http.register_view(view_cls(db_path))
    _LOGGER.info("[footprint] API 已注册：/api/ha_data_store/footprint/*")
