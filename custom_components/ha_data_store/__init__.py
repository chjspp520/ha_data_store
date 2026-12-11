"""ha_data_store — HA数据统一存储系统集成。

核心特性：
  - 设备类：监听 ON/OFF 状态变化，自动记录开关时间和用电量
  - 传感器类：定时轮询采集，每个指标可指定独立传感器和采集频率
  - 属性类：提取实体状态属性中的指定字段，支持字段快照和列表展开两种模式
  - 统一泛域名动态路由，运行时从 SQLite 实时检索并执行 SQL
  - 通过 Config Flow 添加，无需修改 configuration.yaml
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, Event, callback
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.event import async_track_time_interval, async_track_time_change
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

# 控制来源登记队列（纯内存旁路；记录"这次变化是自动化/定时器干的"）
from . import source_registry as _source_registry
from .info_center import DeviceEventsView, InfoCenterSettingsView, schedule_event

from .const import (
    DOMAIN,
    DATABASE_FILENAME,
    MANAGER_PATH,
    TABLE_ENTITY_CONFIGS,
    TABLE_DEVICE_HISTORY,
    TABLE_ENVIRONMENT_HISTORY,
    TABLE_CUSTOM_ROUTES,
    TABLE_API_ENDPOINTS,
    TABLE_ATTR_TYPE_DEFS,
    TABLE_ATTR_POLL_STATE,
    TABLE_EXPORT_CONFIGS,
    TABLE_FILE_SOURCE_CONFIGS,
    TABLE_API_SOURCE_CONFIGS,
    TABLE_API_KEYS,
    TABLE_API_SETTINGS,
    TABLE_VACUUM_TYPE_DEFS,
    TABLE_VACUUM_CONFIGS,
    TABLE_VACUUM_HISTORY,
    TABLE_PUSH_TARGETS,
    TABLE_CONTROL_LOGS,
    PUSH_CONTROL_SWITCH_KEY,
    FILE_UPLOAD_SWITCH_KEY,
    FOOTPRINT_AUTO_SCAN_SWITCH_KEY,
    FILE_INBOX_SUBDIR,
    TABLE_BRIDGE_CONNECTIONS,
    TABLE_BRIDGE_ENTITIES,
    TABLE_HEALTH_RECORDS,
    TABLE_REPORT_ENTITIES,
    TABLE_USER_ACTIONS,
    TABLE_MEDIA_PLAYLISTS,
    TABLE_MEDIA_SONGS,
    TABLE_MEDIA_QUEUE,
    TABLE_MEDIA_NOW_PLAYING,
    TABLE_AUTOMATIONS,
    TABLE_AUTOMATION_LOGS,
    TABLE_POWER_METER_CONFIGS,
    TABLE_POWER_ENERGY_DAILY,
    TABLE_METRICS_CATALOG,
    TABLE_NOTIFICATIONS,
    SOURCE_TYPE_EXTERNAL,
    SOURCE_TYPE_CARD,
    SOURCE_TYPE_HA_AUTOMATION,
    SOURCE_PRIORITY,
    CATEGORY_DEVICE,
    CATEGORY_ENVIRONMENT,
    CATEGORY_ATTRIBUTE,
    ATTR_MODE_FIELDS,
    ATTR_MODE_LIST,
    ATTR_MODE_MULTI,
    ATTR_MODE_COMM,
    COLLECT_MODE_POLL,
    COLLECT_MODE_EVENT,
    EXTRA_JSON_COLUMN,
    COMM_FIELDS,
    COMM_INDEX_DEFS,
    VALID_METRICS,
    METRIC_SENSOR,
    get_env_table_name,
    get_attr_table_name,
    ATTR_TABLE_PREFIX,
    DEFAULT_TIMEZONE,
    PENDING_JSON_FILENAME,
    SHUTDOWN_THRESHOLD_SECONDS,
)
from .logger import get_logger
from .db_index import ensure_time_index, ensure_open_rows_index, ensure_entity_key_index
from .db_util import retry_on_locked

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[str] = [
    "switch", "sensor", "button",
    "light", "climate", "cover", "fan", "lock",
    "number", "select", "binary_sensor", "vacuum",
    "media_player", "text", "date", "camera", "device_tracker",
]


def _refresh_monitored_set_sync(db_path: str) -> set[str]:
    """同步查询数据库，返回需要监听 state_changed 的 entity_id 集合。

    只包含用户主动配置且已启用的实体，避免全量监听 HA 所有实体变化。
    """
    import sqlite3
    monitored: set[str] = set()
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        # 1. device 类：entity_id + power_entity
        rows = conn.execute(
            f"SELECT entity_id, power_entity FROM {TABLE_ENTITY_CONFIGS} "
            f"WHERE enabled = 1 AND category = ?",
            (CATEGORY_DEVICE,),
        ).fetchall()
        for row in rows:
            monitored.add(row["entity_id"])
            if row["power_entity"]:
                monitored.add(row["power_entity"])
        # 2. attribute 类 event 模式：entity_id
        rows = conn.execute(
            f"SELECT entity_id FROM {TABLE_ENTITY_CONFIGS} "
            f"WHERE enabled = 1 AND category = ? AND collect_mode = ?",
            (CATEGORY_ATTRIBUTE, COLLECT_MODE_EVENT),
        ).fetchall()
        for row in rows:
            monitored.add(row["entity_id"])
        # 3. vacuum 类：trigger_entity_id
        rows = conn.execute(
            f"SELECT trigger_entity_id FROM {TABLE_VACUUM_CONFIGS} WHERE enabled = 1"
        ).fetchall()
        for row in rows:
            monitored.add(row["trigger_entity_id"])
    finally:
        conn.close()
    # 4. 小爱对话类：entity_id（独立配置表，并入总白名单）
    from .xiaoai import get_monitored_entities as _xiaoai_get_monitored
    monitored |= _xiaoai_get_monitored(db_path)
    # 5. 打印机类：stats_entity + detail_entity（独立配置表，并入总白名单）
    from .printer import get_monitored_entities as _printer_get_monitored
    monitored |= _printer_get_monitored(db_path)
    return monitored


# =========================================================================== #
#  时区辅助函数                                                                   #
# =========================================================================== #
def _get_local_now(timezone_offset: int) -> datetime:
    """将当前 UTC 时间加上时区偏移，返回本地时间。"""
    return datetime.utcnow() + timedelta(hours=timezone_offset)


def _get_local_now_str(timezone_offset: int, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """返回格式化的本地时间字符串。"""
    return _get_local_now(timezone_offset).strftime(fmt)


def _utc_to_local_str(utc_dt: datetime, timezone_offset: int) -> str:
    """将 UTC datetime 按自定义时区偏移转为本地时间字符串。"""
    if utc_dt.tzinfo is not None:
        utc_dt = utc_dt.replace(tzinfo=None) - utc_dt.utcoffset()
    return (utc_dt + timedelta(hours=timezone_offset)).strftime("%Y-%m-%d %H:%M:%S")


def _get_timezone(hass: HomeAssistant) -> int:
    """从 hass.data 获取当前配置的时区偏移。"""
    return hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)

# =========================================================================== #
#  设备类实体的"开/关"状态判定规则                                               #
# =========================================================================== #
_ON_STATES = {
    "climate": {"auto", "cool", "dry", "heat", "fan_only"},
    "cover": {"open"},
    "device_tracker": {"home"},
}
_OFF_STATES = {
    "climate": {"off"},
    "cover": {"closed"},
    "device_tracker": {"not_home"},
}


def _get_entity_domain(entity_id: str) -> str:
    return entity_id.split(".", 1)[0] if "." in entity_id else ""


def _is_on_state(entity_id: str, state: str) -> bool:
    domain = _get_entity_domain(entity_id)
    on_set = _ON_STATES.get(domain)
    if on_set:
        return state.lower() in on_set
    return state.lower() == "on"


def _is_off_state(entity_id: str, state: str) -> bool:
    domain = _get_entity_domain(entity_id)
    off_set = _OFF_STATES.get(domain)
    if off_set:
        return state.lower() in off_set
    return state.lower() == "off"


# =========================================================================== #
#  async_setup                                                                 #
# =========================================================================== #
async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    return True


# =========================================================================== #
#  数据库初始化 + 迁移                                                          #
# =========================================================================== #
def _migrate_legacy_songs_column(conn: sqlite3.Connection) -> None:
    """将 media_playlists.songs JSON 列迁移到 media_songs 子表，然后删除该列。

    迁移逻辑：
      1. 遍历 media_playlists 每行，解析 songs JSON
      2. 每首歌 INSERT 一行到 media_songs（仅 media_content_id/media_type/title，
         元数据字段待 refresh_meta 探测）
      3. SQLite 3.35+ 支持 DROP COLUMN，旧版本则保留空列（不影响功能）
    """
    import json as _json
    local_logger = get_logger()
    rows = conn.execute(
        f"SELECT id, songs FROM {TABLE_MEDIA_PLAYLISTS} WHERE songs IS NOT NULL AND songs != '[]'"
    ).fetchall()
    migrated = 0
    for playlist_id, songs_json in rows:
        try:
            songs = _json.loads(songs_json) if isinstance(songs_json, str) else (songs_json or [])
        except _json.JSONDecodeError:
            songs = []
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for idx, song in enumerate(songs):
            if not isinstance(song, dict):
                continue
            media_content_id = song.get("media_content_id") or song.get("url") or ""
            if not media_content_id:
                continue
            conn.execute(
                f"INSERT INTO {TABLE_MEDIA_SONGS} "
                f"(playlist_id, sort_order, media_content_id, media_type, title, "
                f"has_cover, has_lyrics, created_at, updated_at) "
                f"VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?)",
                (
                    playlist_id, idx, media_content_id,
                    song.get("media_type", "music"),
                    song.get("title", ""),
                    now, now,
                ),
            )
            migrated += 1
    # 尝试删除旧列（SQLite 3.35+ 支持，失败则忽略，列保留为空不影响功能）
    try:
        conn.execute(f"ALTER TABLE {TABLE_MEDIA_PLAYLISTS} DROP COLUMN songs")
        local_logger.info("[HDS] media_playlists.songs 列已迁移并删除 rows_migrated=%d", migrated)
    except Exception:
        # 旧版本 SQLite 不支持 DROP COLUMN，清空列内容即可
        conn.execute(f"UPDATE {TABLE_MEDIA_PLAYLISTS} SET songs = '[]'")
        local_logger.info("[HDS] media_playlists.songs 已迁移到子表(rows=%d)，旧列保留(SQlite版本不支持DROP)", migrated)


def _lookup_report_entity_icon(conn: sqlite3.Connection, entity_id: str) -> str:
    """从 report_entities 查询该实体最新上报的 icon（无记录则返回空串）。

    device_history 新增记录时调用：取 report_entities 中 entity_id 相同、
    id 最大（最新上报）的一条，原样返回其 icon（可能为空串）。
    """
    try:
        row = conn.execute(
            f"SELECT icon FROM {TABLE_REPORT_ENTITIES} "
            f"WHERE entity_id = ? ORDER BY id DESC LIMIT 1",
            (entity_id,),
        ).fetchone()
        return (row[0] or "") if row else ""
    except Exception:
        return ""


def _backfill_device_history_icon(conn: sqlite3.Connection) -> int:
    """回填 device_history.icon（历史数据统一覆盖更新），返回实际写入行数。

    按 entity_id 取 report_entities 中最新上报（id 最大）的 icon，**覆盖**写入
    device_history 中该实体的所有记录 —— 不管原有 icon 是否有值都以本次结果为准
    （含纠正此前误写其它来源/旧值的情况）；report_entities 中无记录的实体不动。

    结果幂等（同一来源重复执行结果一致）；`icon IS NOT ?` 仅为跳过取值相同的行，
    结果与无条件覆盖等价。

    调用时机：**不再在 HA 启动时自动执行**，改由按钮
    `button.ha_data_store_fill_device_icon`（或前端 SQL）按需触发。
    """
    try:
        rows = conn.execute(
            f"SELECT entity_id, icon FROM {TABLE_REPORT_ENTITIES} WHERE id IN ("
            f"  SELECT MAX(id) FROM {TABLE_REPORT_ENTITIES} GROUP BY entity_id"
            f")"
        ).fetchall()
    except Exception as exc:
        _LOGGER.warning("[HDS] device_history.icon 回填：查询 report_entities 失败: %s", exc)
        return 0
    params = [((icon or ""), eid, (icon or "")) for eid, icon in rows if eid]
    if not params:
        return 0
    try:
        before = conn.total_changes
        conn.executemany(
            f"UPDATE {TABLE_DEVICE_HISTORY} SET icon = ? "
            f"WHERE entity_id = ? AND icon IS NOT ?",
            params,
        )
        conn.commit()
        changed = int(conn.total_changes - before)
        _LOGGER.info("[HDS] device_history.icon 回填完成：来源 report_entities（覆盖更新），实体 %d 个，写入行数 %d",
                     len(params), changed)
        return changed
    except Exception as exc:
        _LOGGER.warning("[HDS] device_history.icon 回填失败: %s", exc)
        return 0


def _fill_device_icon_sync(db_path: str) -> int:
    """打开数据库并回填 device_history.icon，返回写入行数（供按钮 executor 调用）。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        return _backfill_device_history_icon(conn)
    finally:
        conn.close()


def _migrate_push_targets_drop_unique(conn: sqlite3.Connection) -> None:
    """v4.0.0 迁移：去掉 push_targets.entity_id 的 UNIQUE 约束。

    旧版本 entity_id 唯一，导致「同一实体只能有一套访问配置」，无法做到
    「A 系统只读 / B 系统可控」或「同实体多个受限 token」。SQLite 不支持
    DROP CONSTRAINT，只能重建表。唯一性改由 push_token / control_token 的
    部分唯一索引保证（见 _init_database）。
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (TABLE_PUSH_TARGETS,),
    ).fetchone()
    table_sql = (row[0] or "") if row else ""
    if not table_sql or "UNIQUE" not in table_sql.upper():
        return  # 已是新结构（或无表，无表由 CREATE 负责）

    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({TABLE_PUSH_TARGETS})")]
    keep = [c for c in cols if c != "id"]
    col_list = ", ".join(f'"{c}"' for c in keep)

    conn.execute("DROP TABLE IF EXISTS push_targets_mig_tmp")
    conn.execute(
        f"""
        CREATE TABLE push_targets_mig_tmp (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id       TEXT NOT NULL,
            name            TEXT NOT NULL DEFAULT '',
            push_token      TEXT NOT NULL DEFAULT '',
            control_token   TEXT NOT NULL DEFAULT '',
            url             TEXT NOT NULL DEFAULT '',
            body_mode       TEXT NOT NULL DEFAULT 'full',
            field_mapping   TEXT NOT NULL DEFAULT '{{}}',
            interval_min    INTEGER NOT NULL DEFAULT 0,
            enabled         INTEGER NOT NULL DEFAULT 1,
            control_enabled INTEGER NOT NULL DEFAULT 0,
            allowed_actions TEXT NOT NULL DEFAULT '[]',
            param_constraints TEXT NOT NULL DEFAULT '{{}}',
            rate_limit_per_min INTEGER NOT NULL DEFAULT 60,
            allow_raw_service INTEGER NOT NULL DEFAULT 0,
            created_at      TEXT NOT NULL DEFAULT '',
            updated_at      TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        f"INSERT INTO push_targets_mig_tmp ({col_list}) "
        f"SELECT {col_list} FROM {TABLE_PUSH_TARGETS}"
    )
    conn.execute(f"DROP TABLE {TABLE_PUSH_TARGETS}")
    conn.execute(f"ALTER TABLE push_targets_mig_tmp RENAME TO {TABLE_PUSH_TARGETS}")
    conn.execute(
        f"UPDATE {TABLE_PUSH_TARGETS} SET control_token = hex(randomblob(16)) "
        f"WHERE control_token = ''"
    )
    rows = conn.execute(f"SELECT COUNT(*) FROM {TABLE_PUSH_TARGETS}").fetchone()
    _LOGGER.info("[HDS] push_targets 已重建（放开 entity_id 唯一约束），保留 %d 行",
                 int(rows[0]) if rows else 0)


def _init_database(db_path: str) -> None:
    conn = sqlite3.connect(db_path, timeout=30)
    local_logger = get_logger()
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")

        # 1) 实体配置表（联合唯一(entity_id, attr_type)，允许同一实体多个属性类型）
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_ENTITY_CONFIGS} (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id        TEXT NOT NULL,
                enabled          INTEGER NOT NULL DEFAULT 1,
                category         TEXT NOT NULL DEFAULT '{CATEGORY_DEVICE}',
                metric_type      TEXT NOT NULL DEFAULT '',
                collect_interval INTEGER NOT NULL DEFAULT 30,
                round_minute     INTEGER NOT NULL DEFAULT 0,
                power_entity     TEXT NOT NULL DEFAULT '',
                power_rating     REAL NOT NULL DEFAULT 0,
                friendly_name    TEXT NOT NULL DEFAULT '',
                device_name      TEXT NOT NULL DEFAULT '',
                room             TEXT NOT NULL DEFAULT '',
                attr_type        TEXT NOT NULL DEFAULT '',
                collect_mode     TEXT NOT NULL DEFAULT '{COLLECT_MODE_POLL}',
                field_mapping    TEXT NOT NULL DEFAULT '',
                field_types      TEXT NOT NULL DEFAULT '',
                array_path       TEXT NOT NULL DEFAULT '',
                key_field        TEXT NOT NULL DEFAULT '',
                compare_limit    INTEGER NOT NULL DEFAULT 0,
                decimal_places   INTEGER NOT NULL DEFAULT -2,
                autofill         INTEGER NOT NULL DEFAULT 1,
                created_at       TEXT NOT NULL DEFAULT '',
                updated_at       TEXT NOT NULL DEFAULT '',
                UNIQUE(entity_id, attr_type)
            );
            """
        )

        # 2) 设备类历史表
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_DEVICE_HISTORY} (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id       TEXT NOT NULL,
                name            TEXT NOT NULL DEFAULT '',
                on_time         TEXT NOT NULL DEFAULT '',
                off_time        TEXT NOT NULL DEFAULT '',
                on_power        REAL,
                off_power       REAL,
                energy_consumed REAL,
                duration        REAL,
                cross_day       INTEGER NOT NULL DEFAULT 0,
                room            TEXT NOT NULL DEFAULT '',
                state_attr      TEXT NOT NULL DEFAULT '',
                now_kwh         REAL,
                on_user         TEXT NOT NULL DEFAULT '',
                off_user        TEXT NOT NULL DEFAULT '',
                on_snapshot     TEXT NOT NULL DEFAULT '',
                off_snapshot    TEXT NOT NULL DEFAULT '',
                icon            TEXT NOT NULL DEFAULT '',
                -- 控制来源（谁/什么渠道让设备状态变化）：
                --   type = card / automation / timer / external；空串 = 老数据（未知）
                --   id   = 对应表主键（user_actions.id / automations.id / timer_id）
                --   name = 写入时的展示名快照（引用行被删也能显示）
                on_source_type  TEXT NOT NULL DEFAULT '',
                on_source_id    TEXT NOT NULL DEFAULT '',
                on_source_name  TEXT NOT NULL DEFAULT '',
                off_source_type TEXT NOT NULL DEFAULT '',
                off_source_id   TEXT NOT NULL DEFAULT '',
                off_source_name TEXT NOT NULL DEFAULT ''
            );
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_device_entity_time "
            f"ON {TABLE_DEVICE_HISTORY} (entity_id, on_time);"
        )
        # 时间列独立索引：让 `on_time LIKE '2026-10-03%'` 走索引而非全表扫描
        #（必须 NOCASE，原因见 db_index.py 模块说明；16.8 万行实测 22.9 → 2.2 ms）
        ensure_time_index(conn, TABLE_DEVICE_HISTORY, "on_time")
        # 「未关闭行」部分索引：实时状态判断（人在/入户门/灯）只查 off_time='' 的行，
        # 索引体积近 0，查询代价与历史行数无关（实测 presence 277 ms → <1 ms）
        ensure_open_rows_index(conn, TABLE_DEVICE_HISTORY, "off_time")

        # 迁移：已有表补充新列
        existing_cols = [row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_DEVICE_HISTORY})")]
        if "state_attr" not in existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_DEVICE_HISTORY} ADD COLUMN state_attr TEXT NOT NULL DEFAULT ''")
        if "now_kwh" not in existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_DEVICE_HISTORY} ADD COLUMN now_kwh REAL")
        if "on_user" not in existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_DEVICE_HISTORY} ADD COLUMN on_user TEXT NOT NULL DEFAULT ''")
        if "off_user" not in existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_DEVICE_HISTORY} ADD COLUMN off_user TEXT NOT NULL DEFAULT ''")
        if "on_snapshot" not in existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_DEVICE_HISTORY} ADD COLUMN on_snapshot TEXT NOT NULL DEFAULT ''")
        if "off_snapshot" not in existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_DEVICE_HISTORY} ADD COLUMN off_snapshot TEXT NOT NULL DEFAULT ''")
        if "icon" not in existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_DEVICE_HISTORY} ADD COLUMN icon TEXT NOT NULL DEFAULT ''")
            _LOGGER.info(
                "已为 %s 表补充 icon 列；如需为历史数据回填图标，"
                "请点击按钮 button.ha_data_store_fill_device_icon（不再随启动自动回填）",
                TABLE_DEVICE_HISTORY,
            )
        # 控制来源 6 列：纯增量（SQLite 加列只改元数据，16.8 万行毫秒级）
        #   老数据保持空串 → 前端显示「未知」；不回填，避免"猜错归属"
        for _src_col in (
            "on_source_type", "on_source_id", "on_source_name",
            "off_source_type", "off_source_id", "off_source_name",
        ):
            if _src_col not in existing_cols:
                conn.execute(
                    f"ALTER TABLE {TABLE_DEVICE_HISTORY} "
                    f"ADD COLUMN {_src_col} TEXT NOT NULL DEFAULT ''"
                )

        # 3) 传感器数据表：每种指标独立建表（统一结构 id, entity_id, name, datetime, value）
        #    sensor 类型 value 为 TEXT（支持非数值），其余为 REAL
        for metric in VALID_METRICS:
            tbl = get_env_table_name(metric)
            value_type = "TEXT" if metric == METRIC_SENSOR else "REAL"
            conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {tbl} (
                    id        INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_id TEXT NOT NULL,
                    name      TEXT NOT NULL DEFAULT '',
                    datetime  TEXT NOT NULL DEFAULT '',
                    value     {value_type},
                    room      TEXT NOT NULL DEFAULT ''
                );
                """
            )
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{tbl}_entity_time "
                f"ON {tbl} (entity_id, datetime);"
            )
            # 时间列独立索引：环境表按 `datetime LIKE '日期%'` 整表过滤时用（19.2 万行实测 27.9 → 2.4 ms）
            ensure_time_index(conn, tbl, "datetime")

        # 4) 自定义路由表（兼容：可视化查询构造器发布的定义也存于此表）
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_CUSTOM_ROUTES} (
                route_path    TEXT PRIMARY KEY,
                sql_statement TEXT NOT NULL,
                description   TEXT NOT NULL DEFAULT '',
                query_def     TEXT NOT NULL DEFAULT '',
                source        TEXT NOT NULL DEFAULT 'manual',
                enabled       INTEGER NOT NULL DEFAULT 1,
                max_rows      INTEGER NOT NULL DEFAULT 1000,
                param_schema  TEXT NOT NULL DEFAULT '',
                created_at    TEXT NOT NULL DEFAULT '',
                updated_at    TEXT NOT NULL DEFAULT ''
            );
            """
        )
        # 4.1) 新接口管理模块表（声明式接口定义，运行时加载执行 → 新增/修改无需重启 HA）
        #      与旧 custom_routes 完全独立；旧接口不迁移、逻辑不变
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_API_ENDPOINTS} (
                name          TEXT PRIMARY KEY,          -- 接口名（URL: /ext/<name>）
                title         TEXT NOT NULL DEFAULT '',   -- 中文显示名
                description   TEXT NOT NULL DEFAULT '',
                query_def     TEXT NOT NULL DEFAULT '',   -- 声明式定义（复用查询构造器 v2 结构）
                enabled       INTEGER NOT NULL DEFAULT 1,
                cache_sql     INTEGER NOT NULL DEFAULT 1,
                max_rows      INTEGER NOT NULL DEFAULT 1000,
                created_at    TEXT NOT NULL DEFAULT '',
                updated_at    TEXT NOT NULL DEFAULT ''
            );
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_api_endpoints_enabled "
            f"ON {TABLE_API_ENDPOINTS} (enabled);"
        )
        # 迁移：已有表补充列
        _ep_existing_cols = [
            row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_API_ENDPOINTS})")
        ]
        for _c, _def in (
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("cache_sql", "INTEGER NOT NULL DEFAULT 1"),
        ):
            if _c not in _ep_existing_cols:
                try:
                    conn.execute(
                        f"ALTER TABLE {TABLE_API_ENDPOINTS} ADD COLUMN {_c} {_def}"
                    )
                except Exception as e:
                    _LOGGER.warning("[HDS] api_endpoints 补充列 %s 失败（可忽略）: %s", _c, e)

        # 迁移：已有表补充查询构造器所需列
        _cr_existing_cols = [
            row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_CUSTOM_ROUTES})")
        ]
        if "query_def" not in _cr_existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_CUSTOM_ROUTES} ADD COLUMN query_def TEXT NOT NULL DEFAULT ''")
        if "source" not in _cr_existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_CUSTOM_ROUTES} ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")
        if "enabled" not in _cr_existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_CUSTOM_ROUTES} ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
        if "max_rows" not in _cr_existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_CUSTOM_ROUTES} ADD COLUMN max_rows INTEGER NOT NULL DEFAULT 1000")
        if "param_schema" not in _cr_existing_cols:
            conn.execute(f"ALTER TABLE {TABLE_CUSTOM_ROUTES} ADD COLUMN param_schema TEXT NOT NULL DEFAULT ''")

        # 5) 属性类型定义表
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_ATTR_TYPE_DEFS} (
                type_name      TEXT PRIMARY KEY,
                mode           TEXT NOT NULL DEFAULT '{ATTR_MODE_FIELDS}',
                array_path     TEXT NOT NULL DEFAULT '',
                key_field      TEXT NOT NULL DEFAULT '',
                compare_limit  INTEGER NOT NULL DEFAULT 30,
                decimal_places INTEGER NOT NULL DEFAULT 2,
                field_mapping  TEXT NOT NULL DEFAULT '',
                field_types    TEXT NOT NULL DEFAULT '',
                description    TEXT NOT NULL DEFAULT '',
                created_at     TEXT NOT NULL DEFAULT '',
                updated_at     TEXT NOT NULL DEFAULT ''
            );
            """
        )

        # 5.1) 属性采集状态：持久化「上次尝试时间」，重启后按间隔延续而不是立刻重采
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_ATTR_POLL_STATE} (
                entity_id  TEXT NOT NULL,
                attr_type  TEXT NOT NULL,
                last_ts    INTEGER NOT NULL DEFAULT 0,
                last_ok    INTEGER NOT NULL DEFAULT 1,
                fail_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (entity_id, attr_type)
            );
            """
        )

        # 6) 实体导出配置表
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_EXPORT_CONFIGS} (
                entity_id   TEXT PRIMARY KEY,
                file_name   TEXT NOT NULL DEFAULT '',
                enabled     INTEGER NOT NULL DEFAULT 1,
                created_at  TEXT NOT NULL DEFAULT '',
                updated_at  TEXT NOT NULL DEFAULT ''
            );
            """
        )

        # 7) 文件源配置表（JSON 文件 → 实体）
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_FILE_SOURCE_CONFIGS} (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                name           TEXT NOT NULL DEFAULT '',
                file_path      TEXT NOT NULL,
                state_field    TEXT NOT NULL DEFAULT '',
                entity_prefix  TEXT NOT NULL DEFAULT 'sensor.file_',
                poll_interval  INTEGER NOT NULL DEFAULT 10,
                enabled        INTEGER NOT NULL DEFAULT 1,
                last_mtime     REAL NOT NULL DEFAULT 0,
                device_id      TEXT NOT NULL DEFAULT '',
                created_at     TEXT NOT NULL DEFAULT '',
                updated_at     TEXT NOT NULL DEFAULT ''
            );
            """
        )

        # 8) API 源配置表（网络 API → 实体）
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_API_SOURCE_CONFIGS} (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                name           TEXT NOT NULL DEFAULT '',
                url            TEXT NOT NULL,
                method         TEXT NOT NULL DEFAULT 'GET',
                state_field    TEXT NOT NULL DEFAULT '',
                entity_prefix  TEXT NOT NULL DEFAULT 'sensor.api_',
                poll_interval  INTEGER NOT NULL DEFAULT 60,
                timeout        INTEGER NOT NULL DEFAULT 15,
                max_retries    INTEGER NOT NULL DEFAULT 5,
                headers_json   TEXT NOT NULL DEFAULT '',
                enabled        INTEGER NOT NULL DEFAULT 1,
                fail_count     INTEGER NOT NULL DEFAULT 0,
                device_id      TEXT NOT NULL DEFAULT '',
                created_at     TEXT NOT NULL DEFAULT '',
                updated_at     TEXT NOT NULL DEFAULT ''
            );
            """
        )

        # 9) API 密钥表
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_API_KEYS} (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                key        TEXT NOT NULL UNIQUE,
                key_prefix TEXT NOT NULL DEFAULT '',
                name       TEXT NOT NULL DEFAULT '',
                enabled    INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT ''
            );
            """
        )

        # 10) API 设置表
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_API_SETTINGS} (
                skey TEXT PRIMARY KEY,
                svalue TEXT NOT NULL DEFAULT ''
            );
            """
        )
        # 管理密码/API Key 迁移为哈希（不落明文）
        conn.commit()
        try:
            from .api_base import ensure_security_storage
            ensure_security_storage(db_path)
            # 重启后旧页面会话 Key 全部失效，避免改密/重启后旧页面继续读数据
            conn.execute(
                f"DELETE FROM {TABLE_API_KEYS} WHERE name = '__db_viewer__'"
            )
            conn.commit()
        except Exception as exc:
            _LOGGER.warning("[HDS] 安全存储迁移失败: %s", exc)

        # 健康记录表
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_HEALTH_RECORDS} (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                date_time   TEXT NOT NULL DEFAULT '',
                name        TEXT NOT NULL DEFAULT '',
                dp          REAL,
                sp          REAL,
                pr          REAL,
                height      REAL,
                weight      REAL,
                bmi         REAL,
                temp        REAL,
                type        TEXT NOT NULL DEFAULT '',
                remark      TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT ''
            );
            """
        )
        # 迁移：旧表无 description 列时补充（备注 remark 已存在）
        _has_desc_col = conn.execute(
            f"SELECT COUNT(*) FROM pragma_table_info('{TABLE_HEALTH_RECORDS}') WHERE name = 'description'"
        ).fetchone()[0]
        if _has_desc_col == 0:
            conn.execute(f"ALTER TABLE {TABLE_HEALTH_RECORDS} ADD COLUMN description TEXT NOT NULL DEFAULT ''")
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_health_name_time ON {TABLE_HEALTH_RECORDS} (name, date_time);"
        )
        # 时间列独立索引（daily_summary._agg_health 用 date_time LIKE '日期%'）
        ensure_time_index(conn, TABLE_HEALTH_RECORDS, "date_time")

        # 注：个人账单表（personal_bills）为独立模块 personal_bill.py，
        #     其建表见 personal_bill.ensure_tables()（由启动流程调用）。
        # 前端卡片实体上报表（从 room-elves-card 等前端卡片提取上报）
        # 迁移：旧表以 entity_id 为主键（不允许重复）；新表改为自增 id 主键、entity_id 允许重复。
        # 检测到旧结构（无 id 列）时 DROP 重建（该表每次全量重置，数据可安全丢弃）。
        _has_id_col = conn.execute(
            f"SELECT COUNT(*) FROM pragma_table_info('{TABLE_REPORT_ENTITIES}') WHERE name = 'id'"
        ).fetchone()[0]
        if _has_id_col == 0:
            conn.execute(f"DROP TABLE IF EXISTS {TABLE_REPORT_ENTITIES}")
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_REPORT_ENTITIES} (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id       TEXT NOT NULL DEFAULT '',
                name            TEXT NOT NULL DEFAULT '',
                icon            TEXT NOT NULL DEFAULT '',
                room_name       TEXT NOT NULL DEFAULT '',
                source          TEXT NOT NULL DEFAULT 'room_elves',
                rooms           TEXT NOT NULL DEFAULT '',
                entity_type     TEXT NOT NULL DEFAULT '',
                entity_device   TEXT NOT NULL DEFAULT '',
                entity_area     TEXT NOT NULL DEFAULT '',
                card_type       TEXT NOT NULL DEFAULT '',
                last_report_time TEXT NOT NULL DEFAULT ''
            );
            """
        )
        # 迁移：为已存在的旧表补充 rooms 列（前端去重后合并的"使用房间"列表，多房间逗号连接）
        _has_rooms_col = conn.execute(
            f"SELECT COUNT(*) FROM pragma_table_info('{TABLE_REPORT_ENTITIES}') WHERE name = 'rooms'"
        ).fetchone()[0]
        if _has_rooms_col == 0:
            conn.execute(
                f"ALTER TABLE {TABLE_REPORT_ENTITIES} ADD COLUMN rooms TEXT NOT NULL DEFAULT ''"
            )
        # 迁移：为已存在的旧表补充实体来源/设备/区域/卡片类型列（前端上报）
        for _col, _col_default in (
            ('entity_type', "''"),
            ('entity_device', "''"),
            ('entity_area', "''"),
            ('card_type', "''"),
        ):
            _has_col = conn.execute(
                f"SELECT COUNT(*) FROM pragma_table_info('{TABLE_REPORT_ENTITIES}') WHERE name = '{_col}'"
            ).fetchone()[0]
            if _has_col == 0:
                conn.execute(
                    f"ALTER TABLE {TABLE_REPORT_ENTITIES} ADD COLUMN {_col} TEXT NOT NULL DEFAULT {_col_default}"
                )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_report_entities_room ON {TABLE_REPORT_ENTITIES} (room_name);"
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_report_entities_eid ON {TABLE_REPORT_ENTITIES} (entity_id);"
        )
        # 注：device_history.icon 的历史回填**不在启动时执行**（低频一次性操作，
        #     避免每次启动全表扫描），改由按钮 button.ha_data_store_fill_device_icon 按需触发，
        #     走 _backfill_device_history_icon（按 report_entities 覆盖更新，见 idx_report_entities_eid）。
        # 13.5) 用户操作记录表（前端埋点上报，供分析使用习惯 + 还原设备面板）
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_USER_ACTIONS} (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                op_id           TEXT NOT NULL DEFAULT '',
                user_name       TEXT NOT NULL DEFAULT '',
                entity_id       TEXT NOT NULL DEFAULT '',
                action          TEXT NOT NULL DEFAULT '',
                name            TEXT NOT NULL DEFAULT '',
                icon            TEXT NOT NULL DEFAULT '',
                room_name       TEXT NOT NULL DEFAULT '',
                source          TEXT NOT NULL DEFAULT '',
                service         TEXT NOT NULL DEFAULT '',
                card_type       TEXT NOT NULL DEFAULT '',
                other           TEXT NOT NULL DEFAULT '',
                state_log       TEXT NOT NULL DEFAULT '',
                ts              INTEGER NOT NULL DEFAULT 0,
                ts_text         TEXT NOT NULL DEFAULT '',
                action_snapshot TEXT NOT NULL DEFAULT '',
                config_id       TEXT NOT NULL DEFAULT '',
                device_type     TEXT NOT NULL DEFAULT '',
                created_at      TEXT NOT NULL DEFAULT ''
            );
            """
        )
        # 迁移：旧表可能缺少部分列（历史版本创建），此处逐个补列
        _ALTER_COLS = ("ts_text", "card_type", "other", "state_log", "config_id", "device_type", "op_id")
        try:
            cols = {row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_USER_ACTIONS})").fetchall()}
            for col in _ALTER_COLS:
                if col not in cols:
                    conn.execute(f"ALTER TABLE {TABLE_USER_ACTIONS} ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
                    _LOGGER.info("已为 %s 表补充 %s 列", TABLE_USER_ACTIONS, col)
        except Exception as exc:
            _LOGGER.warning("迁移 %s 表列失败: %s", TABLE_USER_ACTIONS, exc)
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_user_actions_ts ON {TABLE_USER_ACTIONS} (ts);"
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_user_actions_eid ON {TABLE_USER_ACTIONS} (entity_id);"
        )
        # 幂等去重：同一操作(op_id=前端 _id)重复上报只保留一条。
        # 用部分唯一索引（op_id 非空才生效），兼容历史旧行 op_id='' 的多条空值。
        conn.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS idx_user_actions_op_id "
            f"ON {TABLE_USER_ACTIONS} (op_id) WHERE op_id <> '';"
        )
        # 14) 媒体播放列表表
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_MEDIA_PLAYLISTS} (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                user_name   TEXT NOT NULL,
                name        TEXT NOT NULL DEFAULT '',
                created_at  TEXT NOT NULL DEFAULT '',
                updated_at  TEXT NOT NULL DEFAULT '',
                UNIQUE(user_name, name)
            )
            """
        )
        # 14b) 媒体歌曲子表 — 每首歌独立一行，元数据 + 内嵌歌词
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_MEDIA_SONGS} (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                playlist_id      INTEGER NOT NULL,
                sort_order       INTEGER NOT NULL DEFAULT 0,
                media_content_id TEXT NOT NULL,
                media_type       TEXT NOT NULL DEFAULT 'music',
                title            TEXT,
                artist           TEXT,
                album            TEXT,
                duration         INTEGER,
                has_cover        INTEGER NOT NULL DEFAULT 0,
                has_lyrics       INTEGER NOT NULL DEFAULT 0,
                lyrics           TEXT,
                extra            TEXT NOT NULL DEFAULT '{{}}',
                created_at       TEXT NOT NULL DEFAULT '',
                updated_at       TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (playlist_id) REFERENCES {TABLE_MEDIA_PLAYLISTS}(id) ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_media_songs_playlist ON {TABLE_MEDIA_SONGS}(playlist_id, sort_order);"
        )
        # 迁移：旧 media_playlists.songs JSON 列 → 拆入 media_songs 子表后删除该列
        mp_columns = [row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_MEDIA_PLAYLISTS})")]
        if "songs" in mp_columns:
            _migrate_legacy_songs_column(conn)
        # 15) 媒体播放队列表 — 后端列表播放
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_MEDIA_QUEUE} (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id     TEXT NOT NULL UNIQUE,
                tracks        TEXT NOT NULL DEFAULT '[]',
                current_index INTEGER NOT NULL DEFAULT 0,
                is_active     INTEGER NOT NULL DEFAULT 0,
                created_at    TEXT NOT NULL DEFAULT '',
                updated_at    TEXT NOT NULL DEFAULT ''
            )
            """
        )
        # 16) 媒体正在播放记录表 — 前端点歌时上报，用于恢复播放上下文
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_MEDIA_NOW_PLAYING} (
                entity_id   TEXT PRIMARY KEY,
                song_id     INTEGER,
                playlist_id INTEGER,
                user        TEXT,
                updated_at  TEXT NOT NULL DEFAULT ''
            )
            """
        )
        # 17) 简单自动化配置表 — 定时/间隔触发 + 多条件 + 服务调用动作
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_AUTOMATIONS} (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                name           TEXT NOT NULL DEFAULT '',
                enabled        INTEGER NOT NULL DEFAULT 1,
                trigger_type   TEXT NOT NULL DEFAULT 'time',
                trigger_config TEXT NOT NULL DEFAULT '{{}}',
                conditions     TEXT NOT NULL DEFAULT '[]',
                logic          TEXT NOT NULL DEFAULT 'all',
                condition_tree TEXT NOT NULL DEFAULT '',
                actions        TEXT NOT NULL DEFAULT '[]',
                stop_on_error  INTEGER NOT NULL DEFAULT 0,
                next_run       TEXT NOT NULL DEFAULT '',
                last_run       TEXT NOT NULL DEFAULT '',
                last_result    TEXT NOT NULL DEFAULT '',
                created_at     TEXT NOT NULL DEFAULT '',
                updated_at     TEXT NOT NULL DEFAULT ''
            )
            """
        )
        # 【v6.14.93】老库补列：条件分组树。
        #   默认空串 = 没有分组 → 引擎走原来的平铺 all/any 求值，老规则行为一行不变
        #   （用户明确要求：老数据不迁移，新功能只对新数据起作用）。
        _auto_cols = [r[1] for r in conn.execute(f"PRAGMA table_info({TABLE_AUTOMATIONS})")]
        if "condition_tree" not in _auto_cols:
            conn.execute(
                f"ALTER TABLE {TABLE_AUTOMATIONS} "
                f"ADD COLUMN condition_tree TEXT NOT NULL DEFAULT ''"
            )
        # 18) 自动化执行记录表 — 时间/触发/条件明细/动作结果/耗时
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_AUTOMATION_LOGS} (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                automation_id     INTEGER NOT NULL DEFAULT 0,
                automation_name   TEXT NOT NULL DEFAULT '',
                trigger_type      TEXT NOT NULL DEFAULT '',
                trigger_desc      TEXT NOT NULL DEFAULT '',
                trigger_time      TEXT NOT NULL DEFAULT '',
                condition_result  INTEGER NOT NULL DEFAULT 0,
                conditions_checked TEXT NOT NULL DEFAULT '[]',
                status            TEXT NOT NULL DEFAULT '',
                actions_result    TEXT NOT NULL DEFAULT '[]',
                duration_ms       INTEGER NOT NULL DEFAULT 0,
                created_at        TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_automations_enabled ON {TABLE_AUTOMATIONS} (enabled);"
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_automation_logs_aid ON {TABLE_AUTOMATION_LOGS} (automation_id);"
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_automation_logs_time ON {TABLE_AUTOMATION_LOGS} (created_at);"
        )
        # 19) 通知中心（v6.1.0）— 后端统一投递 notify.* 后落库，前端读 sensor/API 展示
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_NOTIFICATIONS} (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                ts           INTEGER NOT NULL DEFAULT 0,
                level        TEXT NOT NULL DEFAULT 'info',
                category     TEXT NOT NULL DEFAULT '通知',
                title        TEXT NOT NULL DEFAULT '',
                message      TEXT NOT NULL DEFAULT '',
                detail       TEXT NOT NULL DEFAULT '',
                targets      TEXT NOT NULL DEFAULT '[]',
                status       TEXT NOT NULL DEFAULT '',
                results      TEXT NOT NULL DEFAULT '[]',
                url          TEXT NOT NULL DEFAULT '',
                payload      TEXT NOT NULL DEFAULT '{{}}',
                source_type  TEXT NOT NULL DEFAULT '',
                source_id    TEXT NOT NULL DEFAULT '',
                source_name  TEXT NOT NULL DEFAULT '',
                attachments  TEXT NOT NULL DEFAULT '[]',
                from_config_id TEXT NOT NULL DEFAULT '',
                user_ids     TEXT NOT NULL DEFAULT '[]',
                read         INTEGER NOT NULL DEFAULT 0,
                read_at      INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_notifications_ts ON {TABLE_NOTIFICATIONS} (ts);"
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_notifications_read ON {TABLE_NOTIFICATIONS} (read, ts);"
        )

        # 20) 一生足迹（v6.5.0）：配置 / 点 / 日汇总 / 导入记录（SQL 在 footprint.py 内）
        from .footprint import ensure_footprint_tables
        ensure_footprint_tables(conn)

        if local_logger:
            local_logger.info(
                "[db] 数据库表结构已就绪 tables=%d env_tables=%s",
                8 + len(VALID_METRICS), [get_env_table_name(m) for m in VALID_METRICS],
            )

        conn.commit()
        _migrate_database(conn)
        # 通讯表字段兜底升级：覆盖「采集配置记录已丢失、但表和数据仍在」的情况
        _ensure_all_comm_tables(conn)
        # 21) 个人健康（ph_*）：建表 + 指标种子（子包自包含，现有文件只留钩子）
        from .health import ensure_tables as _ensure_health_tables
        _ensure_health_tables(conn)
        conn.commit()
        if local_logger:
            local_logger.info("[db] 数据库初始化完成 path=%s", db_path)
        _LOGGER.warning("[HDS] 数据库初始化完成: %s", db_path)
    finally:
        conn.close()


def _migrate_database(conn: sqlite3.Connection) -> None:
    """迁移：为旧表补充缺失的列 + 调整主键为 (entity_id, attr_type) 联合唯一。"""
    try:
        columns = [row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_ENTITY_CONFIGS})")]

        # ★ 关键迁移：将 entity_configs 主键从 entity_id 改为 (entity_id, attr_type)
        # 允许同一实体有多个属性类型（如 ele_day + ele_month 同时采集同一实体）
        if "id" not in columns:
            # 创建新表结构
            new_columns_def = [
                "id INTEGER PRIMARY KEY AUTOINCREMENT",
                "entity_id TEXT NOT NULL",
                "enabled INTEGER NOT NULL DEFAULT 1",
                f"category TEXT NOT NULL DEFAULT '{CATEGORY_DEVICE}'",
                "metric_type TEXT NOT NULL DEFAULT ''",
                "collect_interval INTEGER NOT NULL DEFAULT 30",
                "round_minute INTEGER NOT NULL DEFAULT 0",
                "power_entity TEXT NOT NULL DEFAULT ''",
                "power_rating REAL NOT NULL DEFAULT 0",
                "friendly_name TEXT NOT NULL DEFAULT ''",
                "device_name TEXT NOT NULL DEFAULT ''",
                "room TEXT NOT NULL DEFAULT ''",
                "attr_type TEXT NOT NULL DEFAULT ''",
                f"collect_mode TEXT NOT NULL DEFAULT '{COLLECT_MODE_POLL}'",
                "field_mapping TEXT NOT NULL DEFAULT ''",
                "field_types TEXT NOT NULL DEFAULT ''",
                "array_path TEXT NOT NULL DEFAULT ''",
                "key_field TEXT NOT NULL DEFAULT ''",
                "compare_limit INTEGER NOT NULL DEFAULT 0",
                "decimal_places INTEGER NOT NULL DEFAULT -2",
                "autofill INTEGER NOT NULL DEFAULT 1",
                "created_at TEXT NOT NULL DEFAULT ''",
                "updated_at TEXT NOT NULL DEFAULT ''",
                "UNIQUE(entity_id, attr_type)",
            ]
            conn.execute(f"CREATE TABLE {TABLE_ENTITY_CONFIGS}_new ({', '.join(new_columns_def)})")

            # 获取旧表所有列名
            old_columns = [row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_ENTITY_CONFIGS})")]

            # 找出两表共有的列（排除 id，旧表没有）
            old_col_names = [c for c in old_columns if c != "id"]
            # 收集实际需要复制的列（新表中有定义的）
            copy_cols = []
            for c in old_col_names:
                if c in ["entity_id", "enabled", "category", "metric_type", "collect_interval",
                          "round_minute", "power_entity", "power_rating", "friendly_name",
                          "device_name", "room", "attr_type", "collect_mode",
                          "field_mapping", "field_types", "array_path",
                          "key_field", "compare_limit", "decimal_places",
                          "autofill", "created_at", "updated_at"]:
                    copy_cols.append(c)

            col_str = ", ".join(copy_cols)
            placeholders = ", ".join(["?" for _ in copy_cols])

            # 从旧表复制数据
            old_rows = conn.execute(f"SELECT {col_str} FROM {TABLE_ENTITY_CONFIGS}").fetchall()
            conn.executemany(
                f"INSERT INTO {TABLE_ENTITY_CONFIGS}_new ({col_str}) VALUES ({placeholders})",
                old_rows,
            )

            # 替换表
            conn.execute(f"DROP TABLE {TABLE_ENTITY_CONFIGS}")
            conn.execute(f"ALTER TABLE {TABLE_ENTITY_CONFIGS}_new RENAME TO {TABLE_ENTITY_CONFIGS}")
            conn.commit()

        if "category" not in columns:
            conn.execute(
                f"ALTER TABLE {TABLE_ENTITY_CONFIGS} "
                f"ADD COLUMN category TEXT NOT NULL DEFAULT '{CATEGORY_DEVICE}'"
            )
        if "metric_type" not in columns:
            conn.execute(
                f"ALTER TABLE {TABLE_ENTITY_CONFIGS} "
                f"ADD COLUMN metric_type TEXT NOT NULL DEFAULT ''"
            )
        if "collect_interval" not in columns:
            conn.execute(
                f"ALTER TABLE {TABLE_ENTITY_CONFIGS} "
                f"ADD COLUMN collect_interval INTEGER NOT NULL DEFAULT 30"
            )
        if "power_entity" not in columns:
            conn.execute(
                f"ALTER TABLE {TABLE_ENTITY_CONFIGS} "
                f"ADD COLUMN power_entity TEXT NOT NULL DEFAULT ''"
            )
        if "power_rating" not in columns:
            conn.execute(
                f"ALTER TABLE {TABLE_ENTITY_CONFIGS} "
                f"ADD COLUMN power_rating REAL NOT NULL DEFAULT 0"
            )
        if "room" not in columns:
            conn.execute(
                f"ALTER TABLE {TABLE_ENTITY_CONFIGS} "
                f"ADD COLUMN room TEXT NOT NULL DEFAULT ''"
            )
        if "attr_type" not in columns:
            conn.execute(
                f"ALTER TABLE {TABLE_ENTITY_CONFIGS} "
                f"ADD COLUMN attr_type TEXT NOT NULL DEFAULT ''"
            )
        if "collect_mode" not in columns:
            conn.execute(
                f"ALTER TABLE {TABLE_ENTITY_CONFIGS} "
                f"ADD COLUMN collect_mode TEXT NOT NULL DEFAULT '{COLLECT_MODE_POLL}'"
            )
        if "round_minute" not in columns:
            conn.execute(
                f"ALTER TABLE {TABLE_ENTITY_CONFIGS} "
                f"ADD COLUMN round_minute INTEGER NOT NULL DEFAULT 0"
            )
        if "device_name" not in columns:
            conn.execute(
                f"ALTER TABLE {TABLE_ENTITY_CONFIGS} "
                f"ADD COLUMN device_name TEXT NOT NULL DEFAULT ''"
            )

        # 实体级字段映射：允许多个实体共用一张表、各自独立映射
        # （留空 = 继承 attr_type_defs 的类型级映射；两者始终兼容）
        ec_columns = [row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_ENTITY_CONFIGS})")]
        for _col, _ddl in (
            ("field_mapping", "TEXT NOT NULL DEFAULT ''"),
            ("field_types", "TEXT NOT NULL DEFAULT ''"),
            ("array_path", "TEXT NOT NULL DEFAULT ''"),
            ("key_field", "TEXT NOT NULL DEFAULT ''"),
            # 数值类用哨兵默认值表示「未设置」（0 对 decimal_places 是合法值，故用 -2）
            ("compare_limit", "INTEGER NOT NULL DEFAULT 0"),
            ("decimal_places", "INTEGER NOT NULL DEFAULT -2"),
            # 实体级「自动回填」开关：1=采集时自动补归属地/运营商/姓名/坐标，0=不补
            ("autofill", "INTEGER NOT NULL DEFAULT 1"),
        ):
            if _col not in ec_columns:
                conn.execute(
                    f"ALTER TABLE {TABLE_ENTITY_CONFIGS} ADD COLUMN {_col} {_ddl}"
                )

        # device_history 表：补充 cross_day / room 列
        dh_columns = [row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_DEVICE_HISTORY})")]
        if "cross_day" not in dh_columns:
            conn.execute(
                f"ALTER TABLE {TABLE_DEVICE_HISTORY} "
                f"ADD COLUMN cross_day INTEGER NOT NULL DEFAULT 0"
            )
        if "room" not in dh_columns:
            conn.execute(
                f"ALTER TABLE {TABLE_DEVICE_HISTORY} "
                f"ADD COLUMN room TEXT NOT NULL DEFAULT ''"
            )

        # env_* 表：补充 room 列
        for metric in VALID_METRICS:
            tbl = get_env_table_name(metric)
            try:
                env_columns = [row[1] for row in conn.execute(f"PRAGMA table_info({tbl})")]
                if "room" not in env_columns:
                    conn.execute(
                        f"ALTER TABLE {tbl} "
                        f"ADD COLUMN room TEXT NOT NULL DEFAULT ''"
                    )
            except Exception as exc:
                _LOGGER.debug("__init__.py:1193 忽略异常: %s", exc)

        conn.commit()

        # attr_type_defs 表：补充 field_types / decimal_places / extra_fields 列
        try:
            atd_columns = [row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_ATTR_TYPE_DEFS})")]
            if "field_types" not in atd_columns:
                conn.execute(
                    f"ALTER TABLE {TABLE_ATTR_TYPE_DEFS} "
                    f"ADD COLUMN field_types TEXT NOT NULL DEFAULT ''"
                )
            if "decimal_places" not in atd_columns:
                conn.execute(
                    f"ALTER TABLE {TABLE_ATTR_TYPE_DEFS} "
                    f"ADD COLUMN decimal_places INTEGER NOT NULL DEFAULT 2"
                )
            if "extra_fields" not in atd_columns:
                conn.execute(
                    f"ALTER TABLE {TABLE_ATTR_TYPE_DEFS} "
                    f"ADD COLUMN extra_fields TEXT NOT NULL DEFAULT ''"
                )
            if "extra_json_nodes" not in atd_columns:
                conn.execute(
                    f"ALTER TABLE {TABLE_ATTR_TYPE_DEFS} "
                    f"ADD COLUMN extra_json_nodes TEXT NOT NULL DEFAULT ''"
                )
            conn.commit()
        except Exception as exc:
            _LOGGER.debug("__init__.py:1222 忽略异常: %s", exc)

        # file_source / api_source 表：补充 device_id / name 列
        for tbl in (TABLE_FILE_SOURCE_CONFIGS, TABLE_API_SOURCE_CONFIGS):
            try:
                tbl_columns = [row[1] for row in conn.execute(f"PRAGMA table_info({tbl})")]
                for col, dtype in ("device_id", "TEXT NOT NULL DEFAULT ''"), ("name", "TEXT NOT NULL DEFAULT ''"):
                    if col not in tbl_columns:
                        conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {dtype}")
                conn.commit()
            except Exception as exc:
                _LOGGER.debug("__init__.py:1233 忽略异常: %s", exc)

        # 迁移旧 environment_history 表数据到新的分指标表
        _migrate_env_table(conn)

        # 扫地机器人：创建类型定义表、实例配置表、历史记录表
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_VACUUM_TYPE_DEFS} (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                type_name       TEXT NOT NULL UNIQUE,
                position_path   TEXT NOT NULL DEFAULT 'vacuum_position',
                working_states  TEXT NOT NULL DEFAULT 'cleaning',
                field_mapping   TEXT NOT NULL DEFAULT '{{}}',
                created_at      TEXT NOT NULL DEFAULT '',
                updated_at      TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_VACUUM_CONFIGS} (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                vacuum_id           TEXT NOT NULL UNIQUE,
                type_name           TEXT NOT NULL,
                trigger_entity_id   TEXT NOT NULL,
                enabled             INTEGER NOT NULL DEFAULT 1,
                created_at          TEXT NOT NULL DEFAULT '',
                updated_at          TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_VACUUM_HISTORY} (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                vacuum_id   TEXT NOT NULL,
                entity_id   TEXT NOT NULL,
                datetime    TEXT NOT NULL,
                seq         INTEGER NOT NULL DEFAULT 0,
                pos_x       REAL,
                pos_y       REAL,
                pos_a       REAL,
                state       TEXT NOT NULL DEFAULT ''
            )
            """
        )
        # 时间列独立索引：扫地机轨迹按 `datetime LIKE '日期%'` 查询（原先该表无任何索引）
        ensure_time_index(conn, TABLE_VACUUM_HISTORY, "datetime")
        # 实体→网络 访问目标表
        # 注：entity_id 不再唯一 —— 同一实体可挂多套配置（读写可分离给不同调用方），
        #     唯一性由 push_token / control_token 保证（见下方两处部分唯一索引）。
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_PUSH_TARGETS} (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id       TEXT NOT NULL,
                name            TEXT NOT NULL DEFAULT '',
                push_token      TEXT NOT NULL DEFAULT '',
                control_token   TEXT NOT NULL DEFAULT '',
                url             TEXT NOT NULL DEFAULT '',
                body_mode       TEXT NOT NULL DEFAULT 'full',
                field_mapping   TEXT NOT NULL DEFAULT '{{}}',
                interval_min    INTEGER NOT NULL DEFAULT 0,
                enabled         INTEGER NOT NULL DEFAULT 1,
                control_enabled INTEGER NOT NULL DEFAULT 0,
                allowed_actions TEXT NOT NULL DEFAULT '[]',
                param_constraints TEXT NOT NULL DEFAULT '{{}}',
                rate_limit_per_min INTEGER NOT NULL DEFAULT 60,
                allow_raw_service INTEGER NOT NULL DEFAULT 0,
                created_at      TEXT NOT NULL DEFAULT '',
                updated_at      TEXT NOT NULL DEFAULT ''
            )
            """
        )
        # 实体→网络 控制审计表
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_CONTROL_LOGS} (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                target_id   INTEGER NOT NULL DEFAULT 0,
                entity_id   TEXT NOT NULL DEFAULT '',
                action      TEXT NOT NULL DEFAULT '',
                service     TEXT NOT NULL DEFAULT '',
                params      TEXT NOT NULL DEFAULT '{{}}',
                success     INTEGER NOT NULL DEFAULT 0,
                error       TEXT NOT NULL DEFAULT '',
                client_ip   TEXT NOT NULL DEFAULT '',
                source      TEXT NOT NULL DEFAULT 'api',
                created_at  TEXT NOT NULL DEFAULT ''
            )
            """
        )
        # 11) 桥接连接表 — 远程 HA 连接配置
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_BRIDGE_CONNECTIONS} (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                name            TEXT NOT NULL DEFAULT '',
                remote_url      TEXT NOT NULL,
                access_token    TEXT NOT NULL,
                verify_ssl      INTEGER NOT NULL DEFAULT 1,
                enabled         INTEGER NOT NULL DEFAULT 1,
                created_at      TEXT NOT NULL DEFAULT '',
                updated_at      TEXT NOT NULL DEFAULT ''
            )
            """,
        )
        # 12) 桥接实体表 — 要桥接的实体列表
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_BRIDGE_ENTITIES} (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                connection_id   INTEGER NOT NULL,
                entity_id       TEXT NOT NULL,
                enabled         INTEGER NOT NULL DEFAULT 1,
                created_at      TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (connection_id) REFERENCES {TABLE_BRIDGE_CONNECTIONS}(id),
                UNIQUE(connection_id, entity_id)
            )
            """,
        )
        # 13) 虚拟设备持久化表
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS virtual_devices (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id       TEXT NOT NULL UNIQUE,
                device_type     TEXT NOT NULL,
                device_name     TEXT NOT NULL DEFAULT '',
                entity_name     TEXT NOT NULL DEFAULT '',
                extra_config    TEXT NOT NULL DEFAULT '{{}}',
                created_at      TEXT NOT NULL DEFAULT ''
            )
            """,
        )
        # 14) 辅助元素(helper)持久化表 —— 原生 HA helper 导入为本集成自管实体
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS helper_entities (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id         TEXT NOT NULL UNIQUE,
                source_type       TEXT NOT NULL DEFAULT '',
                source_entity_id  TEXT NOT NULL DEFAULT '',
                device_name       TEXT NOT NULL DEFAULT '',
                icon              TEXT NOT NULL DEFAULT '',
                extra_config      TEXT NOT NULL DEFAULT '{{}}',
                created_at        TEXT NOT NULL DEFAULT ''
            )
            """,
        )
        # 15) 功率→用电计量：登记表（用户前台登记功率实体）
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_POWER_METER_CONFIGS} (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id         TEXT NOT NULL UNIQUE,
                device_name       TEXT NOT NULL DEFAULT '',
                room              TEXT NOT NULL DEFAULT '',
                id_slug           TEXT NOT NULL DEFAULT '',
                daily_entity_id   TEXT NOT NULL DEFAULT '',
                unit              TEXT NOT NULL DEFAULT 'W',
                enabled           INTEGER NOT NULL DEFAULT 1,
                created_at        TEXT NOT NULL DEFAULT '',
                updated_at        TEXT NOT NULL DEFAULT ''
            )
            """,
        )
        # 迁移：补充「显示日用电量实体」字段（旧表自动补列）
        for _col, _def in (("daily_entity_id", "TEXT NOT NULL DEFAULT ''"),):
            try:
                _cols = [r[1] for r in conn.execute(f"PRAGMA table_info({TABLE_POWER_METER_CONFIGS})")]
                if _col not in _cols:
                    conn.execute(f"ALTER TABLE {TABLE_POWER_METER_CONFIGS} ADD COLUMN {_col} {_def}")
            except Exception as e:
                _LOGGER.warning("[HDS] power_meter_configs 补充列 %s 失败（可忽略）: %s", _col, e)
        # 16) 功率→用电计量：每日用电量表（每实体每天一行）
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_POWER_ENERGY_DAILY} (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id         TEXT NOT NULL,
                device_name       TEXT NOT NULL DEFAULT '',
                room              TEXT NOT NULL DEFAULT '',
                date              TEXT NOT NULL,
                kwh               REAL NOT NULL DEFAULT 0,
                daily_entity_id   TEXT NOT NULL DEFAULT '',
                updated_at        TEXT NOT NULL DEFAULT '',
                UNIQUE(entity_id, date)
            )
            """,
        )
        # 迁移：日表补充「日用电量实体」字段（旧表自动补列，便于前端按实体查询）
        for _col, _def in (("daily_entity_id", "TEXT NOT NULL DEFAULT ''"),):
            try:
                _cols2 = [r[1] for r in conn.execute(f"PRAGMA table_info({TABLE_POWER_ENERGY_DAILY})")]
                if _col not in _cols2:
                    conn.execute(f"ALTER TABLE {TABLE_POWER_ENERGY_DAILY} ADD COLUMN {_col} {_def}")
            except Exception as e:
                _LOGGER.warning("[HDS] power_energy_daily 补充列 %s 失败（可忽略）: %s", _col, e)
        # 回填：日表历史行的 daily_entity_id 为空时，从配置表补齐（一次性，可重复执行）
        try:
            conn.execute(
                f"UPDATE {TABLE_POWER_ENERGY_DAILY} SET daily_entity_id = ("
                f"  SELECT mc.daily_entity_id FROM {TABLE_POWER_METER_CONFIGS} mc "
                f"  WHERE mc.entity_id = {TABLE_POWER_ENERGY_DAILY}.entity_id"
                f") WHERE (daily_entity_id IS NULL OR daily_entity_id = '') "
                f"AND EXISTS (SELECT 1 FROM {TABLE_POWER_METER_CONFIGS} mc2 "
                f"  WHERE mc2.entity_id = {TABLE_POWER_ENERGY_DAILY}.entity_id "
                f"  AND COALESCE(mc2.daily_entity_id, '') <> '')"
            )
        except Exception as e:
            _LOGGER.warning("[HDS] power_energy_daily 回填 daily_entity_id 失败（可忽略）: %s", e)
        # 17) 指标目录（元数据 + 通用指标引擎）
        #     内置指标在此 seed（INSERT OR IGNORE，不覆盖用户改动）。注：attr_* 类型的指标
        #     需对应数据表已创建才会生成，新建属性类型后可在 db_viewer「指标管理」点
        #     「同步内置指标」补齐。
        try:
            from .metrics import METRICS_CATALOG_SCHEMA_SQL, sync_builtin_metrics
            conn.execute(METRICS_CATALOG_SCHEMA_SQL)
            added = sync_builtin_metrics(conn)
            if added:
                _LOGGER.info("[HDS] %s 已同步内置指标 %d 条", TABLE_METRICS_CATALOG, added)
        except Exception as exc:
            _LOGGER.warning("[HDS] 指标目录初始化失败（不影响主流程）: %s", exc)
        # 18) 通讯录（号码 → 姓名）：用户自行导入，供通讯记录回填 party_name
        #     与归属地/坐标不同，姓名无法从任何内置库推出，只能用户提供。
        try:
            from . import comm_contacts
            comm_contacts.ensure_table(conn)
        except Exception as exc:
            _LOGGER.warning("[HDS] 通讯录表初始化失败（不影响主流程）: %s", exc)
        # 迁移旧表：补缺失列、补 token、修复 url 约束
        try:
            pt_columns = [row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_PUSH_TARGETS})")]
            for col_name, col_def in [
                ("push_token", "TEXT NOT NULL DEFAULT ''"),
                ("interval_min", "INTEGER NOT NULL DEFAULT 0"),
                ("body_mode", "TEXT NOT NULL DEFAULT 'full'"),
                ("field_mapping", "TEXT NOT NULL DEFAULT '{}'"),
                ("url", "TEXT NOT NULL DEFAULT ''"),  # 旧表可能残留 NOT NULL 无默认值
                # ── v4.0.0 控制相关列 ──
                ("control_token", "TEXT NOT NULL DEFAULT ''"),
                ("control_enabled", "INTEGER NOT NULL DEFAULT 0"),
                ("allowed_actions", "TEXT NOT NULL DEFAULT '[]'"),
                ("param_constraints", "TEXT NOT NULL DEFAULT '{}'"),
                ("rate_limit_per_min", "INTEGER NOT NULL DEFAULT 60"),
                ("allow_raw_service", "INTEGER NOT NULL DEFAULT 0"),
            ]:
                if col_name not in pt_columns:
                    conn.execute(f"ALTER TABLE {TABLE_PUSH_TARGETS} ADD COLUMN {col_name} {col_def}")
            conn.execute(f"UPDATE {TABLE_PUSH_TARGETS} SET push_token = hex(randomblob(16)) WHERE push_token = ''")
            conn.execute(f"UPDATE {TABLE_PUSH_TARGETS} SET control_token = hex(randomblob(16)) WHERE control_token = ''")
        except Exception as exc:
            _LOGGER.debug("__init__.py:1487 忽略异常: %s", exc)
        # 迁移 v4.0.0：旧表 entity_id 带 UNIQUE 约束 → 重建为「同实体可多份配置」
        try:
            _migrate_push_targets_drop_unique(conn)
        except Exception as exc:
            _LOGGER.warning("[HDS] push_targets 唯一约束迁移失败（不影响主流程）: %s", exc)
        # token 部分唯一索引（空串不参与，避免多行空 token 冲突）
        try:
            conn.execute(
                f"CREATE UNIQUE INDEX IF NOT EXISTS idx_push_targets_push_token "
                f"ON {TABLE_PUSH_TARGETS}(push_token) WHERE push_token != ''"
            )
            conn.execute(
                f"CREATE UNIQUE INDEX IF NOT EXISTS idx_push_targets_control_token "
                f"ON {TABLE_PUSH_TARGETS}(control_token) WHERE control_token != ''"
            )
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_push_targets_entity "
                f"ON {TABLE_PUSH_TARGETS}(entity_id)"
            )
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_control_logs_created "
                f"ON {TABLE_CONTROL_LOGS}(created_at DESC)"
            )
        except Exception as exc:
            _LOGGER.warning("[HDS] push_targets 索引创建失败: %s", exc)
        conn.commit()

        # ── 数据清理：截断 on_time / off_time 中的毫秒后缀 ──
        try:
            cleaned_on = conn.execute(
                f"UPDATE {TABLE_DEVICE_HISTORY} "
                f"SET on_time = SUBSTR(on_time, 1, 19) "
                f"WHERE LENGTH(on_time) > 19"
            ).rowcount
            cleaned_off = conn.execute(
                f"UPDATE {TABLE_DEVICE_HISTORY} "
                f"SET off_time = SUBSTR(off_time, 1, 19) "
                f"WHERE LENGTH(off_time) > 19 AND off_time != ''"
            ).rowcount
            if cleaned_on or cleaned_off:
                conn.commit()
                if local_logger:
                    local_logger.info(
                        "[db] 毫秒清理: on_time=%d条 off_time=%d条",
                        cleaned_on, cleaned_off,
                    )
        except Exception as exc:
            _LOGGER.debug("__init__.py:1535 忽略异常: %s", exc)

        # ── 健康记录：截断 date_time 中的毫秒后缀 ──
        try:
            cleaned_health = conn.execute(
                f"UPDATE {TABLE_HEALTH_RECORDS} "
                f"SET date_time = SUBSTR(date_time, 1, 19) "
                f"WHERE LENGTH(date_time) > 19"
            ).rowcount
            if cleaned_health:
                conn.commit()
                if local_logger:
                    local_logger.info(
                        "[db] 健康毫秒清理: date_time=%d条", cleaned_health,
                    )
        except Exception as exc:
            _LOGGER.debug("__init__.py:1551 忽略异常: %s", exc)
    except Exception as exc:
        local_logger = get_logger()
        if local_logger:
            local_logger.warning("[db] 数据库迁移异常: %s", exc)


def _migrate_env_table(conn: sqlite3.Connection) -> None:
    """将旧 environment_history 表数据迁移到新的分指标表。"""
    local_logger = get_logger()
    try:
        # 检查旧表是否存在
        tables = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )]
        if TABLE_ENVIRONMENT_HISTORY not in tables:
            return

        if local_logger:
            local_logger.info("[db] 检测到旧环境表 %s，开始迁移...", TABLE_ENVIRONMENT_HISTORY)

        # 确保新表存在
        for metric in VALID_METRICS:
            tbl = get_env_table_name(metric)
            value_type = "TEXT" if metric == METRIC_SENSOR else "REAL"
            conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {tbl} (
                    id        INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_id TEXT NOT NULL,
                    name      TEXT NOT NULL DEFAULT '',
                    datetime  TEXT NOT NULL DEFAULT '',
                    value     {value_type},
                    room      TEXT NOT NULL DEFAULT ''
                );
                """
            )

        # 逐指标迁移数据
        total_migrated = 0
        conn.row_factory = sqlite3.Row
        for metric in VALID_METRICS:
            tbl = get_env_table_name(metric)
            try:
                cursor = conn.execute(
                    f"SELECT entity_id, name, datetime, {metric} "
                    f"FROM {TABLE_ENVIRONMENT_HISTORY} "
                    f"WHERE {metric} IS NOT NULL"
                )
                count = 0
                for row in cursor:
                    conn.execute(
                        f"INSERT INTO {tbl} (entity_id, name, datetime, value) "
                        f"VALUES (?, ?, ?, ?)",
                        (row["entity_id"], row["name"], row["datetime"], row[metric]),
                    )
                    count += 1
                if count > 0:
                    total_migrated += count
                    if local_logger:
                        local_logger.info("[db] 迁移指标 %s → %s: %d 条记录", metric, tbl, count)
            except Exception as exc:
                if local_logger:
                    local_logger.warning("[db] 迁移指标 %s 异常: %s", metric, exc)

        # 删除旧表
        conn.execute(f"DROP TABLE IF EXISTS {TABLE_ENVIRONMENT_HISTORY}")
        conn.commit()
        if local_logger:
            local_logger.info("[db] 旧环境表迁移完成，共迁移 %d 条记录，旧表已删除", total_migrated)
    except Exception as exc:
        if local_logger:
            local_logger.error("[db] 旧环境表迁移异常: %s", exc)


# =========================================================================== #
#  数据库查询辅助（阻塞函数）                                                    #
# =========================================================================== #
def _get_entity_info(db_path: str, entity_id: str) -> dict | None:
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT enabled, category, metric_type, collect_interval, power_entity, power_rating, "
            f"friendly_name, device_name, room, attr_type, collect_mode "
            f"FROM {TABLE_ENTITY_CONFIGS} WHERE entity_id = ?",
            (entity_id,),
        )
        row = cursor.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _get_all_env_entities(db_path: str) -> list[dict]:
    """获取所有启用的传感器类实体配置。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT entity_id, metric_type, collect_interval, round_minute, friendly_name, room "
            f"FROM {TABLE_ENTITY_CONFIGS} "
            f"WHERE enabled = 1 AND category = '{CATEGORY_ENVIRONMENT}'"
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


# =========================================================================== #
#  设备类：控制来源（on/off_source_*）盖章                                        #
# =========================================================================== #
def _source_priority(value: str) -> int:
    """来源优先级（未知值按 0 处理）。"""
    try:
        return SOURCE_PRIORITY.get(value or "", 0)
    except Exception:
        return 0


def _recent_card_source(conn, entity_id: str, when: str, side: str) -> dict | None:
    """反查最近 ±8 秒的 user_actions，补"操作先到、状态变化后到"的竞态。

    只在引擎队列与 HA context 都未命中时调用；查表走 idx_user_actions_eid，
    单次最多扫几十行。返回 {"type":"card","id":user_actions.id,"name":...} 或 None。
    """
    try:
        want = "off→on" if side == "on" else "on→off"
        dt = datetime.strptime(when, "%Y-%m-%d %H:%M:%S")
        lo = (dt - timedelta(seconds=8)).strftime("%Y-%m-%d %H:%M:%S")
        hi = (dt + timedelta(seconds=8)).strftime("%Y-%m-%d %H:%M:%S")
        rows = conn.execute(
            f"SELECT id, user_name, action, state_log, ts_text, action_snapshot "
            f"FROM {TABLE_USER_ACTIONS} "
            f"WHERE entity_id = ? AND ts_text BETWEEN ? AND ? ORDER BY ts_text DESC LIMIT 20",
            (entity_id, lo, hi),
        ).fetchall()
        best = None
        for row in rows:
            r_id, r_user, r_action, r_log, r_ts, r_snap = row[:6]
            normalized = (r_log or "").replace("->", "→").replace(" ", "").lower()
            if normalized and normalized != want:
                continue
            diff = abs((datetime.strptime(r_ts, "%Y-%m-%d %H:%M:%S") - dt).total_seconds()) if r_ts else 99
            if best is None or diff < best[0]:
                name = " · ".join(x for x in ((r_user or "").strip(), (r_action or "").strip()) if x) or "卡片操作"
                best = (diff, {
                    "type": SOURCE_TYPE_CARD, "id": str(r_id), "name": name,
                    "_user": (r_user or "").strip(), "_snap": (r_snap or "").strip(),
                })
        return best[1] if best else None
    except Exception:
        return None


def _stamp_device_source(
    conn, record_id: int | None, side: str, entity_id: str, when: str,
    ha_context_id: str = "",
) -> None:
    """给 device_history 的一行盖上控制来源（旁路，任何异常都吞掉）。

    来源判定（优先级：hds_automation / ha_automation / timer > card > external > 空）：
      · 引擎登记队列命中（本集成自动化/定时器在动作执行前 push 过）→ 写 hds_automation / timer
      · 队列未命中但 HA context 命中（原生自动化 automation_triggered 登记过）
        → 写 ha_automation，source_id = automation.<slug>
      · 都没有 → 写 external 占位，稍后由 user_actions 异步回填覆盖成 card
      · 已存在更高优先级来源（如跨天继承）→ 不覆盖

    @param side 'on' | 'off'
    @param when on_time / off_time（本地时间字符串，用于和登记条目做 ±2 秒匹配）
    @param ha_context_id 新状态对象的 context.id（HA 原生自动化归因用）
    """
    if record_id is None:
        return
    try:
        prefix = "on" if side == "on" else "off"
        hit = _source_registry.consume(entity_id, when)
        if not (hit and hit.get("type")) and ha_context_id:
            hit = _source_registry.lookup_context(ha_context_id)

        # 竞态补偿：卡片操作记录先入库、设备状态变化稍晚到（慢设备可达数秒）时，
        # 正常回填链路找不到会话行。这里在写会话行时反查最近 ±8 秒的 user_actions，
        # 同实体 + 方向一致（off→on / on→off）就按 card 盖章。
        if not (hit and hit.get("type")):
            card_hit = _recent_card_source(conn, entity_id, when, side)
            if card_hit:
                hit = card_hit

        if hit and hit.get("type"):
            stype = hit.get("type")
            sid = hit.get("id") or ""
            sname = hit.get("name") or ""
        else:
            stype = SOURCE_TYPE_EXTERNAL
            sid = ""
            sname = ""

        # 高优先级不被低优先级覆盖（跨天续接继承来源后尤其重要）
        row = conn.execute(
            f"SELECT {prefix}_source_type FROM {TABLE_DEVICE_HISTORY} WHERE id = ?",
            (record_id,),
        ).fetchone()
        current = (row[0] if row else "") or ""
        if _source_priority(current) > _source_priority(stype):
            return

        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} "
            f"SET {prefix}_source_type = ?, {prefix}_source_id = ?, {prefix}_source_name = ? "
            f"WHERE id = ?",
            (stype, sid, sname, record_id),
        )
        # 竞态补偿命中时，用户/快照也一并补上（正常回填链路此时已跑过但找不到会话行）
        if stype == SOURCE_TYPE_CARD and hit.get("_user"):
            conn.execute(
                f"UPDATE {TABLE_DEVICE_HISTORY} SET {prefix}_user = ? WHERE id = ?",
                (hit["_user"], record_id),
            )
        if stype == SOURCE_TYPE_CARD and hit.get("_snap"):
            conn.execute(
                f"UPDATE {TABLE_DEVICE_HISTORY} SET {prefix}_snapshot = ? WHERE id = ?",
                (hit["_snap"], record_id),
            )
    except Exception as exc:
        _LOGGER.debug("__init__.py:1698 忽略异常: %s", exc)


# =========================================================================== #
#  设备类：开机 → 插入新记录                                                     #
# =========================================================================== #
def _insert_device_on_record(
    db_path: str, entity_id: str, name: str, on_time: str, on_power: float | None,
    room: str = "", pending_json_path: str = "", state_attr: str = "",
    ha_context_id: str = "",
) -> int | None:
    """写入开机记录，返回新记录 id。若 pending_json_path 非空则同步写入 JSON。"""
    # 毫秒防护：截断可能的毫秒后缀
    if len(on_time) > 19:
        on_time = on_time[:19]
    if on_power is not None:
        on_power = round(on_power, 2)
    record_id: int | None = None
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute(
            f"INSERT INTO {TABLE_DEVICE_HISTORY} "
            f"(entity_id, name, on_time, off_time, on_power, off_power, energy_consumed, duration, room) "
            f"VALUES (?, ?, ?, '', ?, NULL, NULL, NULL, ?)",
            (entity_id, name, on_time, on_power, room),
        )
        record_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # 控制来源：自动化/定时器执行前登记过 → 命中；否则记 external 占位
        _stamp_device_source(conn, record_id, "on", entity_id, on_time, ha_context_id)

        # 开机时写入初始 state_attr（兼容旧版设备无此字段则静默失败）
        if state_attr:
            try:
                conn.execute(
                    f"UPDATE {TABLE_DEVICE_HISTORY} SET state_attr = ? WHERE id = ?",
                    (state_attr, record_id),
                )
            except Exception as exc:
                _LOGGER.debug("__init__.py:1736 忽略异常: %s", exc)

        # 新增记录时同步 icon：从 report_entities 取该实体上报的 icon
        icon = _lookup_report_entity_icon(conn, entity_id)
        if icon:
            try:
                conn.execute(
                    f"UPDATE {TABLE_DEVICE_HISTORY} SET icon = ? WHERE id = ?",
                    (icon, record_id),
                )
            except Exception as exc:
                _LOGGER.debug("__init__.py:1747 忽略异常: %s", exc)

        conn.commit()
        local_logger = get_logger()
        if local_logger:
            local_logger.info(
                "[device] 开机记录已写入 entity_id=%s name=%s on_time=%s on_power=%s room=%s",
                entity_id, name, on_time, on_power or "N/A", room or "N/A",
            )
    except Exception as exc:
        local_logger = get_logger()
        if local_logger:
            local_logger.error("[device] 写入开机记录失败 entity_id=%s: %s", entity_id, exc)
    finally:
        conn.close()

    # 同步写入 pending JSON
    if record_id is not None and pending_json_path:
        try:
            _pending_json_add(pending_json_path, entity_id, record_id, on_time, on_power, room)
        except Exception as exc:
            _LOGGER.debug("__init__.py:1768 忽略异常: %s", exc)

    return record_id


# =========================================================================== #
#  设备类：关机 → 更新最新未关闭记录                                              #
# =========================================================================== #
@retry_on_locked(attempts=3, delay=0.2)
def _update_device_off_record(
    db_path: str, entity_id: str, off_time: str, off_power: float | None,
    pending_json_path: str = "", ha_context_id: str = "",
) -> int | None:
    # 毫秒防护：截断可能的毫秒后缀
    if len(off_time) > 19:
        off_time = off_time[:19]
    if off_power is not None:
        off_power = round(off_power, 2)
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT id, on_time, on_power, now_kwh, energy_consumed FROM {TABLE_DEVICE_HISTORY} "
            f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL) "
            f"ORDER BY id DESC LIMIT 1",
            (entity_id,),
        )
        row = cursor.fetchone()
        if not row:
            local_logger = get_logger()
            if local_logger:
                local_logger.warning("[device] 未找到未关闭记录 entity_id=%s", entity_id)
            return

        record_id = row["id"]
        on_time = row["on_time"]
        on_power = row["on_power"]
        now_kwh = row["now_kwh"]
        existing_energy = row["energy_consumed"]

        # ★ 如果关机时没有捕获 off_power，用 now_kwh 回退（每分钟更新，误差可接受）
        if off_power is None and now_kwh is not None:
            off_power = round(now_kwh, 2)

        # 毫秒防护：截断 on_time 中的毫秒
        if len(on_time) > 19:
            on_time = on_time[:19]

        energy_consumed = None
        if existing_energy is not None:
            # 固定功率设备：每分钟已写入 energy_consumed，直接保留
            energy_consumed = existing_energy
        elif on_power is not None and off_power is not None:
            energy_consumed = round(off_power - on_power, 2)

        duration = None
        try:
            fmt = "%Y-%m-%d %H:%M:%S"
            dt_on = datetime.strptime(on_time, fmt)
            dt_off = datetime.strptime(off_time, fmt)
            duration = round((dt_off - dt_on).total_seconds(), 0)
        except Exception as exc:
            local_logger = get_logger()
            if local_logger:
                local_logger.warning("[device] 计算时长失败 entity_id=%s: %s", entity_id, exc)

        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} "
            f"SET off_time = ?, off_power = ?, energy_consumed = ?, duration = ?, now_kwh = NULL "
            f"WHERE id = ?",
            (off_time, off_power, energy_consumed, duration, record_id),
        )
        # 控制来源（关闭侧）：命中队列 → automation/timer；HA context → ha_automation；否则 external
        _stamp_device_source(conn, record_id, "off", entity_id, off_time, ha_context_id)
        conn.commit()
        local_logger = get_logger()
        if local_logger:
            local_logger.info(
                "[device] 关机记录已更新 entity_id=%s record_id=%d "
                "on_time=%s off_time=%s on_power=%s off_power=%s energy=%.2fWh duration=%.0fs",
                entity_id, record_id, on_time, off_time,
                on_power or "N/A", off_power or "N/A",
                energy_consumed or 0, duration or 0,
            )
    except Exception as exc:
        local_logger = get_logger()
        if local_logger:
            local_logger.error("[device] 更新关机记录失败 entity_id=%s: %s", entity_id, exc)

    finally:
        conn.close()

    # 同步删除 pending JSON
    if pending_json_path:
        try:
            _pending_json_remove(pending_json_path, entity_id)
        except Exception as exc:
            _LOGGER.debug("__init__.py:1865 忽略异常: %s", exc)

    return record_id if 'record_id' in locals() else None


# =========================================================================== #
#  从实体属性中提取电表读数                                                       #
# =========================================================================== #
def _extract_power_reading(state_obj) -> float | None:
    try:
        val = state_obj.state
        if val not in ("unavailable", "unknown", None, "on", "off",
                        "open", "closed", "auto", "cool", "dry", "heat", "fan_only"):
            return float(val)
    except (ValueError, TypeError, AttributeError) as exc:
        _LOGGER.debug("__init__.py:1878 忽略异常: %s", exc)

    attrs = getattr(state_obj, "attributes", {}) or {}
    for key in ("power", "current_power", "energy", "meter_reading",
                "energy_consumed", "today_energy", "total_energy"):
        val = attrs.get(key)
        if val is not None:
            try:
                return float(val)
            except (ValueError, TypeError):
                continue
    return None


# =========================================================================== #
#  空调状态提取 & 写入 state_attr                                              #
# =========================================================================== #
def _extract_climate_state_attr(state_obj, now_str: str) -> str:
    """从气候实体提取当前状态，返回 JSON entry 字符串。

    temp 记录目标温度（用户设定值），cur_temp 记录当前室温。
    返回格式: {"t":"2026-06-15 13:00:00","state":"cool","temp":26.0,"cur_temp":25.5,"fan":"auto","preset":"eco","swing":"off"}
    state 为实体的主状态值（hvac_mode: cool/heat/auto/dry/fan_only/off）。
    """
    # 实体的 state 就是 HVAC 模式（cool/heat/auto/dry/fan_only/off）
    state_val = state_obj.state if state_obj else ""
    attrs = state_obj.attributes if state_obj else {}

    temp = attrs.get("temperature")  # 目标温度（用户设定值）
    if temp is not None:
        try:
            temp = round(float(temp), 1)
        except (ValueError, TypeError):
            temp = None

    # 当前室温，没有此属性时用 "--" 占位
    cur_temp = attrs.get("current_temperature")
    if cur_temp is not None:
        try:
            cur_temp = round(float(cur_temp), 1)
        except (ValueError, TypeError):
            cur_temp = "--"
    else:
        cur_temp = "--"

    fan = attrs.get("fan_mode", "")
    preset = attrs.get("preset_mode", "")
    swing = attrs.get("swing_mode", "")

    entry = {
        "t": now_str[:19],
        "state": state_val,
        "temp": temp,
        "cur_temp": cur_temp,
        "fan": fan or "",
        "preset": preset or "",
        "swing": swing or "",
    }
    return json.dumps(entry, ensure_ascii=False)


def _append_state_attr_to_record(db_path: str, entity_id: str, new_entry_json: str) -> None:
    """查出当前未关闭记录，将新的 entry 追加到 state_attr JSON 数组。

    ★ 去重：如果新 entry 的 state 和 temp 与最后一条都相同，跳过（仅真实变化才记录）。
    """
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT id, state_attr FROM {TABLE_DEVICE_HISTORY} "
            f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL) "
            f"ORDER BY id DESC LIMIT 1",
            (entity_id,),
        )
        row = cursor.fetchone()
        if not row:
            return

        record_id = row["id"]
        existing = row["state_attr"] or "[]"

        try:
            arr = json.loads(existing)
        except (json.JSONDecodeError, TypeError):
            arr = []

        new_entry = json.loads(new_entry_json)
        new_state = new_entry.get("state", "")
        new_temp = new_entry.get("temp")

        # 去重：state 和 temp 都与最后一条相同则跳过
        if arr:
            last = arr[-1]
            if last.get("state", "") == new_state and last.get("temp") == new_temp:
                return

        arr.append(new_entry)

        new_state_attr = json.dumps(arr, ensure_ascii=False)
        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} SET state_attr = ? WHERE id = ?",
            (new_state_attr, record_id),
        )
        conn.commit()
    finally:
        conn.close()


# =========================================================================== #
#  设备类 now_kwh：每分钟轮询辅助函数                                            #
# =========================================================================== #
def _get_device_kwh_entities(db_path: str) -> list[dict]:
    """获取所有启用的、配置了 power_entity 或 power_rating 的设备类实体。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT entity_id, power_entity, power_rating FROM {TABLE_ENTITY_CONFIGS} "
            f"WHERE enabled = 1 AND category = '{CATEGORY_DEVICE}' "
            f"AND (power_entity != '' OR power_rating > 0)"
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def _update_device_now_kwh(db_path: str, entity_id: str, value: float) -> None:
    """更新当前未关闭记录的 now_kwh。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} SET now_kwh = ? "
            f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL)",
            (round(value, 3), entity_id),
        )
        conn.commit()
    finally:
        conn.close()


def _update_device_energy_consumed(db_path: str, entity_id: str, energy: float) -> None:
    """更新当前未关闭记录的 energy_consumed（固定功率设备每分钟计算）。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} SET energy_consumed = ? "
            f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL)",
            (round(energy, 2), entity_id),
        )
        conn.commit()
    finally:
        conn.close()


async def _async_device_now_kwh_poll(hass: HomeAssistant, db_path: str, now=None) -> None:
    """每分钟执行：对配置了 power_entity 的设备更新 now_kwh，对固定功率设备更新 energy_consumed。"""
    try:
        entities = await hass.async_add_executor_job(_get_device_kwh_entities, db_path)
    except Exception:
        return

    if not entities:
        return

    tz = _get_timezone(hass)
    now_dt = _get_local_now(tz)

    for ent in entities:
        entity_id = ent["entity_id"]
        power_entity = ent.get("power_entity", "")
        power_rating = ent.get("power_rating", 0)

        if power_entity:
            # 有传感器：读取传感器值 → 写 now_kwh（原逻辑）
            p_state = hass.states.get(power_entity)
            if not p_state or p_state.state in ("unavailable", "unknown", None, ""):
                continue
            try:
                value = float(p_state.state)
            except (ValueError, TypeError):
                continue
            try:
                await hass.async_add_executor_job(
                    _update_device_now_kwh, db_path, entity_id, value,
                )
            except Exception as exc:
                _LOGGER.debug("__init__.py:2065 忽略异常: %s", exc)

        elif power_rating > 0:
            # 固定功率：按 on_time 计算时长 → 写 energy_consumed
            def _calc_and_update():
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    row = conn.execute(
                        f"SELECT on_time FROM {TABLE_DEVICE_HISTORY} "
                        f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL) "
                        f"ORDER BY id DESC LIMIT 1",
                        (entity_id,),
                    ).fetchone()
                    if not row:
                        return
                    on_time = row[0]
                    if len(on_time) > 19:
                        on_time = on_time[:19]
                    dt_on = datetime.strptime(on_time, "%Y-%m-%d %H:%M:%S")
                    elapsed_hours = (now_dt - dt_on).total_seconds() / 3600
                    if elapsed_hours < 0:
                        elapsed_hours = 0
                    energy = round(power_rating / 1000.0 * elapsed_hours, 2)
                    conn.execute(
                        f"UPDATE {TABLE_DEVICE_HISTORY} SET energy_consumed = ? "
                        f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL)",
                        (energy, entity_id),
                    )
                    conn.commit()
                finally:
                    conn.close()
            try:
                await hass.async_add_executor_job(_calc_and_update)
            except Exception as exc:
                _LOGGER.debug("__init__.py:2099 忽略异常: %s", exc)


# =========================================================================== #
#  午夜拆分：获取未关闭设备记录（含 power_entity 配置）                           #
# =========================================================================== #
def _get_unclosed_device_records(db_path: str) -> list[dict]:
    """获取所有未关闭的设备记录及其 power_entity 配置。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT dh.id, dh.entity_id, dh.name, dh.on_time, dh.on_power, "
            f"  ec.power_entity, ec.room "
            f"FROM {TABLE_DEVICE_HISTORY} dh "
            f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
            f"WHERE dh.off_time = '' OR dh.off_time IS NULL"
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


# =========================================================================== #
#  今日数据修正：修正单条未关闭记录                                                  #
# =========================================================================== #
async def _async_correct_single_record(
    hass: HomeAssistant, db_path: str, entity_id: str,
    record_id: int, on_time: str, on_power: float | None,
    next_boundary: str, timezone_offset: int,
) -> None:
    """
    修正单条未关闭记录：通过 HA recorder 查询实际关机时间，
    更新 off_time / off_power / energy_consumed / duration。
    """
    local_logger = get_logger()
    fmt = "%Y-%m-%d %H:%M:%S"

    try:
        dt_on = datetime.strptime(on_time, fmt)
        dt_next = datetime.strptime(next_boundary, fmt)
    except ValueError:
        if local_logger:
            local_logger.warning(
                "[修正] 时间格式解析失败 entity_id=%s on_time=%s", entity_id, on_time,
            )
        return

    # 查询 HA recorder
    try:
        from homeassistant.components.recorder.history import state_changes_during_period
        from homeassistant.components.recorder import get_instance

        instance = get_instance(hass)
        if instance is None:
            if local_logger:
                local_logger.warning(
                    "[修正] recorder 不可用，跳过修正 entity_id=%s on_time=%s",
                    entity_id, on_time,
                )
            return

        start = dt_on - timedelta(seconds=30)
        end = dt_next + timedelta(seconds=30)

        changes = await instance.async_add_executor_job(
            state_changes_during_period, hass, start, end, entity_id,
        )
    except Exception:
        if local_logger:
            local_logger.exception(
                "[修正] 查询 recorder 异常 entity_id=%s on_time=%s", entity_id, on_time,
            )
        return

    states = changes.get(entity_id, [])
    if not states:
        if local_logger:
            local_logger.warning(
                "[修正] 未查询到历史状态 entity_id=%s [%s~%s]",
                entity_id, on_time, next_boundary,
            )
        return

    # 从后往前查找最后一个 off 状态
    off_state = None
    for s in reversed(states):
        if _is_off_state(entity_id, s.state):
            off_state = s
            break

    if off_state is None:
        if local_logger:
            local_logger.warning(
                "[修正] 未找到关机状态 entity_id=%s [%s~%s]",
                entity_id, on_time, next_boundary,
            )
        return

    # 转换 UTC last_changed 为本地时间
    corrected_off_time = _utc_to_local_str(off_state.last_changed, timezone_offset)

    # 计算 duration
    try:
        dt_off = datetime.strptime(corrected_off_time, fmt)
        duration = round((dt_off - dt_on).total_seconds(), 0)
        if duration <= 0:
            if local_logger:
                local_logger.warning(
                    "[修正] duration ≤ 0，跳过 entity_id=%s on_time=%s off_time=%s",
                    entity_id, on_time, corrected_off_time,
                )
            return
    except Exception as exc:
        if local_logger:
            local_logger.warning(
                "[修正] 计算时长失败 entity_id=%s: %s", entity_id, exc,
            )
        return

    # 从设备关机状态中提取功率（不存在就为 NULL）
    off_power = _extract_power_reading(off_state)

    # 计算能耗
    energy_consumed = None
    if on_power is not None and off_power is not None:
        energy_consumed = round(off_power - on_power, 2)

    # 更新数据库
    def _update():
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            conn.execute(
                f"UPDATE {TABLE_DEVICE_HISTORY} "
                f"SET off_time=?, off_power=?, energy_consumed=?, duration=? "
                f"WHERE id=?",
                (corrected_off_time, off_power, energy_consumed, duration, record_id),
            )
            conn.commit()
        finally:
            conn.close()

    try:
        await hass.async_add_executor_job(_update)
    except Exception as exc:
        if local_logger:
            local_logger.exception(
                "[修正] 更新数据库异常 entity_id=%s: %s", entity_id, exc,
            )
        return

    if local_logger:
        local_logger.info(
            "[修正] entity_id=%s on_time=%s 已修正: "
            "off_time=%s duration=%.0fs off_power=%s energy_consumed=%s",
            entity_id, on_time, corrected_off_time, duration or 0,
            off_power or "N/A", energy_consumed or "N/A",
        )


# =========================================================================== #
#  今日数据修正：批量修正同一实体的多条未关闭记录                                      #
# =========================================================================== #
async def _async_correct_unclosed(
    hass: HomeAssistant, db_path: str, entity_id: str,
    unclosed: list | list[tuple], timezone_offset: int,
) -> None:
    """
    修正同一实体的多条未关闭记录。保留最晚的一条，用其 on_time 作为前一条的修正边界；
    若只有一条，则用当前时间作为修正边界。
    """
    if not unclosed:
        return

    now_str = _get_local_now_str(timezone_offset)

    # 按 on_time 升序排列
    unclosed_sorted = sorted(unclosed, key=lambda r: r[1])

    for i, rec in enumerate(unclosed_sorted):
        # 用下一条的 on_time 或当前时间作为修正边界
        if i < len(unclosed_sorted) - 1:
            next_boundary = unclosed_sorted[i + 1][1]
        else:
            next_boundary = now_str

        rid, ron_time, ron_power, = rec[0], rec[1], rec[2]

        await _async_correct_single_record(
            hass, db_path, entity_id, rid, ron_time, ron_power,
            next_boundary, timezone_offset,
        )


# =========================================================================== #
#  今日数据修正：定时扫描今日未关闭记录异常                                           #
# =========================================================================== #
async def _async_correct_periodic_scan(hass: HomeAssistant, db_path: str) -> None:
    """定时扫描：检测今日数据中同一设备的多条未关闭记录，进行修正。"""
    tz = _get_timezone(hass)
    today_prefix = _get_local_now_str(tz)[:10]

    def _get_today_unclosed():
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                f"SELECT id, entity_id, on_time, on_power, room "
                f"FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE off_time = '' AND on_time LIKE ? || '%' "
                f"ORDER BY entity_id, on_time",
                (today_prefix,),
            )
            return [dict(r) for r in cursor.fetchall()]
        finally:
            conn.close()

    records = await hass.async_add_executor_job(_get_today_unclosed)
    if not records:
        return

    # 按 entity_id 分组
    grouped: dict[str, list] = {}
    for r in records:
        grouped.setdefault(r["entity_id"], []).append(r)

    for entity_id, recs in grouped.items():
        if len(recs) < 2:
            continue

        recs.sort(key=lambda r: r["on_time"])

        for i, rec in enumerate(recs[:-1]):
            next_on = recs[i + 1]["on_time"]
            await _async_correct_single_record(
                hass, db_path, entity_id,
                rec["id"], rec["on_time"], rec["on_power"],
                next_on, tz,
            )
# =========================================================================== #
def _read_current_power_value(hass: HomeAssistant, power_entity: str, entity_id: str) -> float | None:
    """读取当前电力值。优先从 power_entity 传感器读取，回退到设备自身属性。"""
    if power_entity:
        p_state = hass.states.get(power_entity)
        if p_state and p_state.state not in ("unavailable", "unknown", None):
            try:
                return round(float(p_state.state), 2)
            except (ValueError, TypeError) as exc:
                _LOGGER.debug("__init__.py:2347 忽略异常: %s", exc)

    state = hass.states.get(entity_id)
    if state:
        val = _extract_power_reading(state)
        if val is not None:
            return val

    return None


# =========================================================================== #
#  午夜拆分：从历史记录获取最近的电量值（回退方案）                                #
# =========================================================================== #
def _get_latest_power_from_history(conn: sqlite3.Connection, entity_id: str) -> float | None:
    """从 device_history 表中获取该实体最近的 off_power 或 on_power。"""
    cursor = conn.execute(
        f"SELECT off_power FROM {TABLE_DEVICE_HISTORY} "
        f"WHERE entity_id = ? AND off_power IS NOT NULL "
        f"ORDER BY id DESC LIMIT 1",
        (entity_id,),
    )
    row = cursor.fetchone()
    if row and row[0] is not None:
        return row[0]

    cursor = conn.execute(
        f"SELECT on_power FROM {TABLE_DEVICE_HISTORY} "
        f"WHERE entity_id = ? AND on_power IS NOT NULL "
        f"ORDER BY id DESC LIMIT 1",
        (entity_id,),
    )
    row = cursor.fetchone()
    if row and row[0] is not None:
        return row[0]

# =========================================================================== #
#  本地 JSON 缓存：防止关机事件丢失                                                #
# =========================================================================== #
def _get_pending_json_path(storage_dir: str) -> str:
    """返回 pending JSON 文件路径。"""
    return os.path.join(storage_dir, PENDING_JSON_FILENAME)


def _load_pending_json(json_path: str) -> dict:
    """读取 pending JSON，返回 {last_shutdown_time, pending: {entity_id: {...}}}。"""
    if not os.path.exists(json_path):
        return {"last_shutdown_time": "", "pending": {}}
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {"last_shutdown_time": "", "pending": {}}
        data.setdefault("last_shutdown_time", "")
        data.setdefault("pending", {})
        return data
    except Exception:
        return {"last_shutdown_time": "", "pending": {}}


def _save_pending_json(json_path: str, data: dict) -> None:
    """原子写入 pending JSON。"""
    try:
        tmp_path = json_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, json_path)
    except Exception as exc:
        local_logger = get_logger()
        if local_logger:
            local_logger.warning("[pending] 写入 JSON 失败: %s", exc)


def _pending_json_add(json_path: str, entity_id: str, record_id: int,
                       on_time: str, on_power: float | None, room: str) -> None:
    """向 pending JSON 添加一条待追踪记录，并更新 last_shutdown_time。"""
    data = _load_pending_json(json_path)
    data["pending"][entity_id] = {
        "record_id": record_id,
        "on_time": on_time,
        "on_power": on_power,
        "room": room,
    }
    # 使用 UTC 时间，避免时区不一致问题
    data["last_shutdown_time"] = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    _save_pending_json(json_path, data)


def _pending_json_remove(json_path: str, entity_id: str) -> None:
    """从 pending JSON 中删除一条记录。"""
    data = _load_pending_json(json_path)
    if entity_id in data["pending"]:
        del data["pending"][entity_id]
        _save_pending_json(json_path, data)


def _pending_json_update(json_path: str, entity_id: str, record_id: int,
                          on_time: str, on_power: float | None, room: str) -> None:
    """更新 pending JSON 中某条记录（午夜拆分后 record_id/on_time 变化时调用）。"""
    data = _load_pending_json(json_path)
    if entity_id in data["pending"]:
        data["pending"][entity_id] = {
            "record_id": record_id,
            "on_time": on_time,
            "on_power": on_power,
            "room": room,
        }
        _save_pending_json(json_path, data)
    else:
        # JSON 中没有（可能之前丢失），补上
        _pending_json_add(json_path, entity_id, record_id, on_time, on_power, room)


# =========================================================================== #
#  午夜拆分：执行数据库拆分操作（阻塞函数）                                       #
# =========================================================================== #
def _do_midnight_splits(db_path: str, items: list[dict], off_time_str: str,
                        on_time_str: str, pending_json_path: str = "") -> None:
    """对未关闭的设备记录执行午夜拆分。

    items 中每条包含: id, entity_id, name, on_time, on_power, current_power, is_on
    off_time_str: 前一天 23:59:59
    on_time_str: 当天 00:00:00
    """
    today_date = on_time_str[:10]  # YYYY-MM-DD
    local_logger = get_logger()
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        # ── 方案五：清理同实体重复的未关闭记录（只保留 id 最大的，其余直接关闭） ──
        entity_max_id: dict[str, int] = {}
        for item in items:
            eid = item["entity_id"]
            rid = item["id"]
            if eid not in entity_max_id or rid > entity_max_id[eid]:
                entity_max_id[eid] = rid

        duplicate_close_count = 0
        for item in items:
            eid = item["entity_id"]
            rid = item["id"]
            if rid != entity_max_id[eid]:
                # 这是重复的未关闭记录，直接关闭
                current_power = item.get("current_power")
                if current_power is not None:
                    current_power = round(current_power, 2)
                # Bug B 修复：如果 on_time 在 off_time_str 之后，用 on_time 作为 off_time（零时长）
                dup_on_time = item["on_time"]
                if len(dup_on_time) > 19:
                    dup_on_time = dup_on_time[:19]
                dup_off_time = off_time_str
                if dup_on_time > off_time_str:
                    dup_off_time = dup_on_time  # on_time 比 off_time 晚，用 on_time
                conn.execute(
                    f"UPDATE {TABLE_DEVICE_HISTORY} "
                    f"SET off_time = ?, off_power = ?, cross_day = 1 "
                    f"WHERE id = ?",
                    (dup_off_time, current_power, rid),
                )
                duplicate_close_count += 1
                if local_logger:
                    local_logger.info(
                        "[midnight] 清理重复记录 entity_id=%s record_id=%d off_time=%s",
                        eid, rid, dup_off_time,
                    )
                # Bug A 修复：不从 JSON 移除，主循环会处理存活的记录

        if duplicate_close_count and local_logger:
            local_logger.info(
                "[midnight] 清理重复未关闭记录 %d 条", duplicate_close_count,
            )

        # ── 主拆分逻辑 ──
        for item in items:
            record_id = item["id"]
            entity_id = item["entity_id"]
            name = item["name"]
            on_power = item["on_power"]
            current_power = item["current_power"]
            is_on = item.get("is_on", True)
            room = item.get("room", "") or ""

            # 跳过已处理的重复记录
            if record_id != entity_max_id.get(entity_id):
                continue

            # 仅拆分 on_time 在今天之前的记录
            raw_on_time = item["on_time"]
            # 毫秒防护：截断毫秒后缀
            if len(raw_on_time) > 19:
                raw_on_time = raw_on_time[:19]
            on_time_date = raw_on_time[:10]
            if on_time_date >= today_date:
                # 记录是今天的，不需要拆分，但需要确保 JSON 指向这条存活的记录
                if pending_json_path:
                    try:
                        _pending_json_update(pending_json_path, entity_id, record_id,
                                             raw_on_time, on_power, room)
                    except Exception as exc:
                        _LOGGER.debug("__init__.py:2545 忽略异常: %s", exc)
                continue

            # 确认记录仍然未关闭（防止竞态）
            cursor = conn.execute(
                f"SELECT off_time FROM {TABLE_DEVICE_HISTORY} WHERE id = ?",
                (record_id,),
            )
            row = cursor.fetchone()
            if not row or row[0]:
                continue

            # 如果 current_power 仍为空，回退到历史记录
            if current_power is None:
                current_power = _get_latest_power_from_history(conn, entity_id)
            if current_power is not None:
                current_power = round(current_power, 2)

            # 计算旧记录的 energy_consumed 和 duration
            energy_consumed = None
            if on_power is not None and current_power is not None:
                energy_consumed = round(current_power - on_power, 2)

            duration = None
            try:
                fmt = "%Y-%m-%d %H:%M:%S"
                dt_on = datetime.strptime(raw_on_time, fmt)
                dt_off = datetime.strptime(off_time_str, fmt)
                duration = round((dt_off - dt_on).total_seconds(), 0)
            except Exception as exc:
                if local_logger:
                    local_logger.warning("[midnight] 计算时长失败 entity_id=%s: %s", entity_id, exc)

            # 更新旧记录：off_time=前一天23:59:59, cross_day=1
            conn.execute(
                f"UPDATE {TABLE_DEVICE_HISTORY} "
                f"SET off_time = ?, off_power = ?, energy_consumed = ?, duration = ?, cross_day = 1 "
                f"WHERE id = ?",
                (off_time_str, current_power, energy_consumed, duration, record_id),
            )

            # ── 方案二：设备已关机则不创建续接记录 ──
            if not is_on:
                if local_logger:
                    local_logger.info(
                        "[midnight] 设备已关机不续接 entity_id=%s record_id=%d "
                        "on_time=%s off_time=%s off_power=%s cross_day=1",
                        entity_id, record_id, raw_on_time, off_time_str, current_power,
                    )
                # 从 JSON 中移除
                if pending_json_path:
                    try:
                        _pending_json_remove(pending_json_path, entity_id)
                    except Exception as exc:
                        _LOGGER.debug("__init__.py:2599 忽略异常: %s", exc)
                continue

            # ── 方案三：同实体同日防重复续接 ──
            existing_row = conn.execute(
                f"SELECT id FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE entity_id = ? AND on_time = ? AND (off_time = '' OR off_time IS NULL) "
                f"ORDER BY id DESC LIMIT 1",
                (entity_id, on_time_str),
            ).fetchone()
            if existing_row:
                if local_logger:
                    local_logger.info(
                        "[midnight] 跳过重复续接 entity_id=%s on_time=%s 已存在未关闭记录 id=%d",
                        entity_id, on_time_str, existing_row[0],
                    )
                # 更新 JSON 指向已有记录
                if pending_json_path:
                    try:
                        _pending_json_update(pending_json_path, entity_id, existing_row[0],
                                             on_time_str, current_power, room)
                    except Exception as exc:
                        _LOGGER.debug("__init__.py:2621 忽略异常: %s", exc)
                continue

            # 插入新记录：on_time=当天00:00:00, off_time='', cross_day=1, room
            init_sa = item.get("init_state_attr", "")
            conn.execute(
                f"INSERT INTO {TABLE_DEVICE_HISTORY} "
                f"(entity_id, name, on_time, off_time, on_power, off_power, energy_consumed, duration, cross_day, room, state_attr) "
                f"VALUES (?, ?, ?, '', ?, NULL, NULL, NULL, 1, ?, ?)",
                (entity_id, name, on_time_str, current_power, room, init_sa),
            )
            new_record_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

            # 跨天续接：来源继承自被拆分的那条 —— 设备并没有真的重新开启，
            #   不能按"新的一次控制"盖成 external（否则跨天设备每行都显示外部控制）。
            try:
                prev = conn.execute(
                    f"SELECT on_source_type, on_source_id, on_source_name "
                    f"FROM {TABLE_DEVICE_HISTORY} WHERE id = ?",
                    (record_id,),
                ).fetchone()
                if prev and (prev[0] or prev[1] or prev[2]):
                    conn.execute(
                        f"UPDATE {TABLE_DEVICE_HISTORY} "
                        f"SET on_source_type = ?, on_source_id = ?, on_source_name = ? "
                        f"WHERE id = ?",
                        (prev[0] or "", prev[1] or "", prev[2] or "", new_record_id),
                    )
            except Exception as exc:
                _LOGGER.debug("__init__.py:2650 忽略异常: %s", exc)

            # 拆分出的新记录同样同步 icon（从 report_entities 取该实体上报的 icon）
            icon = _lookup_report_entity_icon(conn, entity_id)
            if icon:
                try:
                    conn.execute(
                        f"UPDATE {TABLE_DEVICE_HISTORY} SET icon = ? WHERE id = ?",
                        (icon, new_record_id),
                    )
                except Exception as exc:
                    _LOGGER.debug("__init__.py:2661 忽略异常: %s", exc)

            if local_logger:
                local_logger.info(
                    "[midnight] 拆分 entity_id=%s record_id=%d "
                    "on_time=%s off_time=%s off_power=%s cross_day=1 → new_id=%d",
                    entity_id, record_id, raw_on_time, off_time_str, current_power, new_record_id,
                )

            # 更新 pending JSON：record_id 和 on_time 变了
            if pending_json_path:
                try:
                    _pending_json_update(pending_json_path, entity_id, new_record_id,
                                         on_time_str, current_power, room)
                except Exception as exc:
                    if local_logger:
                        local_logger.warning("[attr] 写入附加字段失败 entity_id=%s: %s", entity_id, exc)

        conn.commit()
    except Exception as exc:
        if local_logger:
            local_logger.error("[midnight] 数据库拆分操作失败: %s", exc)
    finally:
        conn.close()


# =========================================================================== #
#  午夜拆分：异步主函数                                                          #
# =========================================================================== #
async def _async_midnight_split(hass: HomeAssistant, db_path: str) -> None:
    """午夜 00:00 执行：对所有未关闭的设备记录按天拆分。"""
    # 1. 获取所有未关闭记录（含 power_entity 配置）
    try:
        unclosed = await hass.async_add_executor_job(_get_unclosed_device_records, db_path)
    except Exception:
        local_logger = get_logger()
        if local_logger:
            local_logger.exception("[midnight] 获取未关闭记录失败")
        return

    if not unclosed:
        return

    local_logger = get_logger()
    tz = _get_timezone(hass)
    local_now = _get_local_now(tz)
    yesterday = local_now - timedelta(days=1)
    off_time_str = yesterday.strftime("%Y-%m-%d") + " 23:59:59"
    on_time_str = local_now.strftime("%Y-%m-%d") + " 00:00:00"

    if local_logger:
        local_logger.info(
            "[midnight] 午夜拆分开始 local_time=%s 未关闭记录=%d",
            local_now.strftime("%Y-%m-%d %H:%M:%S"), len(unclosed),
        )

    # 2. 读取当前电力值 + 设备开关状态（需在 async 上下文访问 hass.states）
    for item in unclosed:
        power_entity = item.get("power_entity", "") or ""
        entity_id = item["entity_id"]
        current_power = _read_current_power_value(hass, power_entity, entity_id)
        item["current_power"] = current_power
        # ── 方案二：读取设备当前是否开机 ──
        state = hass.states.get(entity_id)
        item["is_on"] = state is not None and _is_on_state(entity_id, state.state)

        # ★ 如果是气候实体且当前开机，记录当前状态用于新记录的 state_attr
        domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
        if domain == "climate" and item["is_on"] and state:
            now_str = _get_local_now_str(tz)
            entry = _extract_climate_state_attr(state, now_str)
            item["init_state_attr"] = f"[{entry}]"
        else:
            item["init_state_attr"] = ""

    # 3. 获取 pending JSON 路径
    storage_dir = os.path.dirname(db_path)
    pending_json_path = _get_pending_json_path(storage_dir)

    # 4. 执行拆分
    try:
        await hass.async_add_executor_job(
            _do_midnight_splits, db_path, unclosed, off_time_str, on_time_str, pending_json_path,
        )
    except Exception:
        local_logger = get_logger()
        if local_logger:
            local_logger.exception("[midnight] 午夜拆分执行失败")


# =========================================================================== #
#  传感器类：写入一条记录（单指标）                                                 #
# =========================================================================== #
@retry_on_locked(attempts=3, delay=0.2)
def _write_env_metric_record(
    db_path: str,
    entity_id: str,
    name: str,
    dt_str: str,
    metric_type: str,
    value: float | str | None,
    room: str = "",
) -> None:
    """向对应的指标分表写入一条记录。数值类型保留3位小数，sensor 类型原样存入。"""
    if value is not None and metric_type != METRIC_SENSOR:
        value = round(value, 3)

    tbl = get_env_table_name(metric_type)
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute(
            f"INSERT INTO {tbl} (entity_id, name, datetime, value, room) VALUES (?, ?, ?, ?, ?)",
            (entity_id, name, dt_str, value, room),
        )
        conn.commit()
        local_logger = get_logger()
        if local_logger:
            local_logger.info(
                "[env] 采集写入 entity_id=%s name=%s metric=%s value=%s table=%s room=%s dt=%s",
                entity_id, name or "N/A", metric_type, value, tbl, room or "N/A", dt_str,
            )
    except Exception as exc:
        local_logger = get_logger()
        if local_logger:
            local_logger.error("[env] 写入记录失败 entity_id=%s: %s", entity_id, exc)
    finally:
        conn.close()


# =========================================================================== #
#  属性提取：通用辅助函数                                                          #
# =========================================================================== #
def _extract_nested_value(attrs: dict, path: str) -> Any | None:
    """根据点号路径从属性字典中提取值，如 'power.total' → attrs['power']['total']。"""
    parts = path.split(".")
    value = attrs
    for part in parts:
        if isinstance(value, dict):
            value = value.get(part)
        else:
            return None
    return value


def _resolve_field_value(source: Any, src_field: str) -> Any | None:
    """解析字段取值。

    src_field 以 '=' 开头表示固定值（不使用源数据，直接返回等号后的字面量），
    例如 '=wechat' → 'wechat'；其余按点号路径从源数据中提取。
    """
    if isinstance(src_field, str) and src_field.startswith("="):
        return src_field[1:]
    return _extract_nested_value(source, src_field)


def _infer_sqlite_type(value: Any) -> str:
    """根据 Python 值推断 SQLite 列类型。"""
    if isinstance(value, bool):
        return "INTEGER"
    if isinstance(value, int):
        return "INTEGER"
    if isinstance(value, float):
        return "REAL"
    return "TEXT"


def _safe_column_name(name: str) -> str:
    """将字段名转为安全的 SQL 列名（替换点号为下划线，包裹在双引号中以防关键字冲突）。"""
    safe = name.replace(".", "_")
    return f'"{safe}"'


def _set_bridge_entity_sync(
    hass: HomeAssistant, entity_id: str, state: str, attributes: dict,
    device_id: str, unique_id: str,
) -> None:
    """创建或更新一个关联到设备的实体（同步版本，放线程池执行）。"""
    # 1. 用 entity_registry 注册实体并获取实际的 entity_id
    entity_registry = er.async_get(hass)
    entry = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        unique_id,
        device_id=device_id,
        suggested_object_id=entity_id.split(".", 1)[-1] if "." in entity_id else entity_id,
    )
    actual_entity_id = entry.entity_id

    # 2. 设置状态
    hass.states.async_set(actual_entity_id, state, attributes=attributes)


def _apply_decimal_places(row_data: dict, decimal_places: int) -> None:
    """对 row_data 中数值类型的值应用小数位数量化。decimal_places < 0 表示不限制。"""
    if decimal_places < 0:
        return
    for key, val in row_data.items():
        if isinstance(val, (int, float)) and key not in ("id", "entity_id", "name", "datetime", "room", "updated_at"):
            if decimal_places == 0:
                row_data[key] = int(round(val))
            else:
                row_data[key] = round(float(val), decimal_places)


# =========================================================================== #
#  属性提取：动态建表                                                              #
# =========================================================================== #
def _normalize_extra_fields(extra_fields: dict | None) -> dict:
    """将 extra_fields 统一为 {"src_path": {"target_col": "xxx"}} 格式。

    兼容旧格式: {"src_path": "target_col"} → {"target_col": "target_col"}。
    所有 extra_fields 条目均为独立列；JSON 节点由 extra_json_nodes 独立处理。
    """
    if not extra_fields:
        return {}
    result = {}
    for src_path, value in extra_fields.items():
        if isinstance(value, str):
            # 旧格式：值是目标列名字符串
            result[src_path] = {"target_col": value}
        elif isinstance(value, dict):
            target_col = value.get("target_col", src_path.replace(".", "_"))
            result[src_path] = {"target_col": target_col}
        else:
            result[src_path] = {"target_col": str(value)}
    return result


def _comm_column_ddl(col: str, col_type: str) -> str:
    """生成通讯固定字段的列定义片段（含 NOT NULL 默认值）。"""
    default = "''" if col_type == "TEXT" else "0"
    return f"{_safe_column_name(col)} {col_type} NOT NULL DEFAULT {default}"


def _ensure_comm_columns(conn: sqlite3.Connection, tbl: str, existing_cols: set) -> set:
    """为通讯数据表补齐固定字段列（幂等）。返回新增的列名集合。"""
    added: set = set()
    for col, col_type, _label, _required in COMM_FIELDS:
        if col in existing_cols:
            continue
        default = "''" if col_type == "TEXT" else "0"
        conn.execute(
            f'ALTER TABLE {tbl} ADD COLUMN "{col}" {col_type} NOT NULL DEFAULT {default}'
        )
        added.add(col)
    return added


def _ensure_comm_indexes(conn: sqlite3.Connection, tbl: str) -> None:
    """为通讯数据表补齐查询索引（幂等）：时间/号码/姓名/地点 + 写入时间列。"""
    for suffix, cols in COMM_INDEX_DEFS:
        col_sql = ", ".join(f'"{c}"' for c in cols)
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{tbl}_{suffix} ON {tbl} ({col_sql});"
        )
    # datetime（采集写入时间）另建 NOCASE 独立索引：按日期前缀整表过滤时用
    ensure_time_index(conn, tbl, "datetime")


def _ensure_all_comm_tables(conn: sqlite3.Connection) -> list[str]:
    """启动时为**所有**通讯表补齐固定字段列与索引（幂等）。返回有新增列的表描述。

    识别通讯表有两条途径，缺一不可：
      1. `attr_type_defs` 中 `mode=comm` 的 type_name —— 正常配置的表；
      2. **结构符合通讯表特征**的表（含 `my_number` / `party_number` / `time` 三列）——
         即使采集配置记录已被删除，表与数据仍在，不能因此漏掉字段升级。

    此前只在 `_ensure_attr_table()` 里补列，而该函数要求 `attr_type_defs` 存在对应记录；
    配置记录丢失（或从未存库）时，表结构就永远停在旧版本——老库升级会踩到。
    """
    local_logger = get_logger()
    names: list[str] = []
    try:
        for row in conn.execute(
            f"SELECT type_name FROM {TABLE_ATTR_TYPE_DEFS} "
            "WHERE LOWER(IFNULL(mode, '')) = ?", (ATTR_MODE_COMM,)
        ).fetchall():
            name = str(row[0] or "").strip()
            if name and name not in names:
                names.append(name)
    except sqlite3.OperationalError as exc:
        _LOGGER.debug("__init__.py:2942 忽略异常: %s", exc)

    for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE ?",
        (f"{ATTR_TABLE_PREFIX}%",),
    ).fetchall():
        tbl = str(row[0] or "")
        if not tbl or tbl == TABLE_ATTR_TYPE_DEFS:
            continue
        try:
            cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{tbl}")')}
        except sqlite3.OperationalError:
            continue
        if {"my_number", "party_number", "time"} <= cols:
            name = tbl[len(ATTR_TABLE_PREFIX):]
            if name and name not in names:
                names.append(name)

    touched: list[str] = []
    for name in names:
        tbl = get_attr_table_name(name)
        try:
            cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{tbl}")')}
        except sqlite3.OperationalError:
            continue
        if not cols:
            continue
        added = _ensure_comm_columns(conn, tbl, cols)
        _ensure_comm_indexes(conn, tbl)
        if added:
            touched.append(f"{tbl} += {','.join(sorted(added))}")
    if touched:
        conn.commit()
        if local_logger:
            local_logger.info("[db] 通讯表字段已补齐：%s", "；".join(touched))
    return touched


def _normalize_comm_time(value: Any) -> str:
    """将通讯时间规范化为 'YYYY-MM-DD HH:MM:SS'（无法识别时原样转字符串）。"""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e11:      # 毫秒时间戳
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return str(value)
    text = str(value).strip()
    if not text:
        return ""
    # 数字字符串（时间戳）
    if text.isdigit() and len(text) >= 10:
        return _normalize_comm_time(int(text))
    # 已是目标格式
    if len(text) >= 19 and text[4] == "-" and text[10] == " ":
        return text[:19]
    # ISO8601：2026-09-01T17:24:33(+08:00)
    candidate = text.replace("T", " ")
    if len(candidate) >= 19 and candidate[4] == "-" and candidate[10] == " ":
        return candidate[:19]
    # 仅日期：2026-09-01
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return f"{text} 00:00:00"
    # 其他格式交给解析器
    try:
        parsed = datetime.fromisoformat(text)
        return parsed.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text


# 通讯时长：数值 + 可选单位（顺序敏感，"小时/分钟" 必须排在 "时/分" 之前）
_COMM_DURATION_TOKEN_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(小时|时|分钟|分|h|H|m|M|s|S)?"
)

# 时长单位 → 秒
_COMM_DURATION_UNITS = {
    "小时": 3600, "时": 3600, "h": 3600,
    "分钟": 60, "分": 60, "m": 60,
    "秒": 1, "s": 1,
}


def _comm_unit_seconds(unit: str) -> int:
    """把时长单位换算为秒，无法识别返回 0。"""
    if not unit:
        return 0
    return _COMM_DURATION_UNITS.get(unit.strip().lower(), 0)


def _parse_colon_duration(text: str) -> int | None:
    """解析冒号格式时长：'3:53' → 233（分:秒），'1:02:03' → 3723（时:分:秒）。"""
    parts = [p.strip() for p in text.split(":")]
    if not 2 <= len(parts) <= 3:
        return None
    if any(not p for p in parts):
        return None
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        return int(round(nums[0] * 60 + nums[1]))
    return int(round(nums[0] * 3600 + nums[1] * 60 + nums[2]))


def _parse_comm_duration(value: Any) -> int:
    """把通讯时长解析为秒（无法识别或无值时返回 0）。

    支持的形式（中英文单位、允许空格）：
        233 / 233.5            纯数字按秒
        '27秒' / '27s'         → 27
        '3分53秒' / '3m53s'    → 233
        '1小时2分3秒' / '1h2m3s' → 3723
        '3分53'（省略"秒"）    → 233
        '1小时30'              → 5400（省略单位时按上一单位降一级推断）
        '3:53'                 → 233（分:秒）
        '1:02:03' / '00:03:53' → 3723 / 233（时:分:秒）
    """
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(round(float(value)))

    text = str(value).strip()
    if not text:
        return 0

    # 1) 冒号分隔：分:秒 或 时:分:秒
    colon_value = _parse_colon_duration(text)
    if colon_value is not None:
        return colon_value

    # 2) 单位扫描：'3分53秒' / '1小时2分3秒' / '27s'
    total = 0.0
    last_unit_sec = 0
    matched = False
    for match in _COMM_DURATION_TOKEN_RE.finditer(text):
        number = float(match.group(1))
        unit_sec = _comm_unit_seconds(match.group(2) or "")
        if unit_sec:
            last_unit_sec = unit_sec
        else:
            # 省略单位：按上一个单位降一级推断（时→分），其余按秒
            unit_sec = 60 if last_unit_sec == 3600 else 1
        total += number * unit_sec
        matched = True
    if matched:
        return int(round(total))

    # 3) 纯数字字符串
    try:
        return int(round(float(text)))
    except ValueError:
        return 0


def _comm_to_number(value: Any) -> float | int:
    """把通讯数值字段转为数值，无法识别时返回 0。"""
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        pass  # 带单位的写法（如 0.00元）交给 float 兜底，不再逐行打 DEBUG
    try:
        return float(text)
    except ValueError:
        return 0


# 流量单位 → 换算为 MB 的系数（大小写不敏感，兼容单个字母写法）
_TRAFFIC_UNITS: dict[str, float] = {
    "b": 1 / (1024 * 1024),
    "kb": 1 / 1024, "k": 1 / 1024,
    "mb": 1.0, "m": 1.0,
    "gb": 1024.0, "g": 1024.0,
    "tb": 1024.0 * 1024, "t": 1024.0 * 1024,
}


def _parse_comm_traffic(value: Any) -> float:
    """把流量解析为 MB（无法识别或无值时返回 0）。

    支持的形式（中英文单位、允许空格、大小写不敏感）：
        123 / '123.5'     纯数字按 MB
        '512MB' / '200kb' → 512 / 0.1953（MB）
        '1.5GB' / '2G'    → 1536 / 2048
        '1T' / '1TB'      → 1048576
    结果保留 4 位小数。
    """
    if value is None or value == "":
        return 0.0
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return round(float(value), 4)

    text = str(value).strip().lower()
    if not text:
        return 0.0
    match = re.match(r"^([0-9]*\.?[0-9]+)\s*([a-z]*)$", text)
    if not match:
        return 0.0
    num = float(match.group(1))
    unit = match.group(2)
    if not unit:
        return round(num, 4)
    factor = _TRAFFIC_UNITS.get(unit)
    if factor is None:
        return 0.0
    return round(num * factor, 4)


def _normalize_comm_row(row_data: dict) -> None:
    """就地规范化通讯行：时间转标准格式，时长转秒，金额/流量转数值。"""
    if "time" in row_data:
        row_data["time"] = _normalize_comm_time(row_data.get("time"))
    if "duration" in row_data:
        row_data["duration"] = _parse_comm_duration(row_data.get("duration"))
    if "cost" in row_data:
        row_data["cost"] = float(_comm_to_number(row_data.get("cost")))
    if "traffic_usage" in row_data:
        row_data["traffic_usage"] = _parse_comm_traffic(row_data.get("traffic_usage"))


def _resolve_collect_key(field_mapping: dict, key_field: str) -> tuple[str, str, bool]:
    """确定去重键在「本实体映射」下对应的源字段与目标列。

    背景：`key_field` 是**类型级**配置，而 `field_mapping` 可以被实体级覆盖。
    多实体共用一张表、各写各的源字段名时（如手机 A 用 `a_time`、手机 B 用 `b_when`
    都映射到 `time`），类型级的 `key_field` 对 B 而言根本不存在——若不处理，
    B 的数组元素会因取不到 key 而被**整批静默跳过**（一条都不写）。

    回退顺序：

      1. `key_field` 本身就在本实体映射的源字段中 → 直接用
      2. 本实体映射中有源字段指向 `time` 列 → 用该源字段（comm 模式 time 必填，必命中）
      3. 退化为映射中的第一个目标列（保证是表中真实存在的列，避免取列时抛异常）

    返回 `(源字段, 目标列, 是否发生了回退)`；第 3 种情况同样置回退标记，
    由调用方记录警告提示用户显式配置 `key_field`。
    """
    name = str(key_field or "").strip()
    if name and name in field_mapping:
        return name, field_mapping[name], False
    for src, target in field_mapping.items():
        if target == "time":
            return src, "time", True
    for src, target in field_mapping.items():
        return src, target, True
    return name, name, True


def _merge_entity_mapping(row: dict[str, Any], mode: str = "") -> dict[str, Any]:
    """把查询行里的「实体级配置」合并进 row。

    优先级：**实体级配置 → 内置预设（按实体 ID 后缀）→ 类型级配置**。

    多实体共用一张表时，各实体往往有不同的数据形状（同一类型下的
    `xxx_traffic` / `xxx_sms` / `xxx_calls` 三个实体，数组节点就各不相同），
    因此这几项都支持实体级覆盖：

    - `field_mapping`：源字段 → 目标列
    - `field_types`：目标列类型
    - `array_path`：要采集的数组节点
    - `key_field` / `compare_limit` / `decimal_places`：唯一键 / 去重窗口 / 小数位

    中间那层「内置预设」只对**通讯模式**生效（预设的映射项都是通讯固定列），
    由 `comm_presets.detect_preset(entity_id)` 按实体 ID 后缀（`_calls` / `_sms` /
    `_traffic`）匹配，让这些实体**开箱即用**；实体级一旦配了就优先于预设。
    """
    # 内置预设：仅通讯模式、且按后缀命中时才有值
    preset: dict[str, Any] = {}
    preset_fm: dict[str, str] = {}
    if mode == ATTR_MODE_COMM:
        try:
            from .comm_presets import detect_preset, preset_field_mapping  # 延迟导入
            _eid = row.get("entity_id")
            preset = detect_preset(_eid) or {}
            # 含按实体 ID 动态生成的 my_number（=号码 固定值）
            preset_fm = preset_field_mapping(_eid) if preset else {}
        except Exception:  # noqa: BLE001 - 预设不可用不应影响采集
            preset, preset_fm = {}, {}

    ec_fm = str(row.pop("ec_field_mapping", "") or "").strip()
    ec_ft = str(row.pop("ec_field_types", "") or "").strip()
    ec_ap = str(row.pop("ec_array_path", "") or "").strip()
    ec_kf = str(row.pop("ec_key_field", "") or "").strip()

    if ec_fm:
        row["field_mapping"] = ec_fm
    elif preset_fm:
        row["field_mapping"] = json.dumps(preset_fm, ensure_ascii=False)
    if ec_ft:
        row["field_types"] = ec_ft
    if ec_ap:
        row["array_path"] = ec_ap
    elif preset.get("array_path"):
        row["array_path"] = preset["array_path"]
    if ec_kf:
        row["key_field"] = ec_kf
    elif preset.get("key_field"):
        row["key_field"] = preset["key_field"]

    # 实体级「自动回填」开关：默认开（列缺失 / 未设置时按 1 处理）
    _af = row.pop("ec_autofill", 1)
    row["autofill"] = 0 if str(_af) in ("0", "False", "false") else 1

    # 数值项：用哨兵值表示「未设置」—— compare_limit 用 <=0、decimal_places 用 <-1
    # （decimal_places 的 -1 是合法值「不限小数位」，0~6 也是合法值，故哨兵取 -2）
    try:
        _cl = int(row.pop("ec_compare_limit", 0) or 0)
    except (TypeError, ValueError):
        _cl = 0
    if _cl > 0:
        row["compare_limit"] = _cl
    elif preset.get("compare_limit"):
        row["compare_limit"] = int(preset["compare_limit"])
    try:
        _dp = int(row.pop("ec_decimal_places", -2))
    except (TypeError, ValueError):
        _dp = -2
    if _dp >= -1:
        row["decimal_places"] = _dp
    return row


def _ensure_attr_table(db_path: str, type_name: str, field_mapping: dict,
                        extra_fields: dict | None = None,
                        field_types_override: dict | None = None) -> str:
    """确保 attr_{type_name} 表存在，不存在则根据 field_mapping 和 field_types 创建。

    field_mapping: {"源字段": "目标列名", ...}
    extra_fields: {"源路径": {"target_col": "目标列名"}, ...}
                   所有 extra_fields 条目均为独立列；extra_json 列始终创建（供 extra_json_nodes 使用）。
                   兼容旧格式: {"源路径": "目标列名"} → 默认 column 模式
    field_types_override: 实体级列类型。多实体共用一张表、各自映射不同时由调用方传入；
                   为空则回退 attr_type_defs 的类型级定义。
    返回表名。
    """
    tbl = get_attr_table_name(type_name)
    conn = sqlite3.connect(db_path, timeout=ATTR_DB_TIMEOUT)
    try:
        # 解析 extra_fields 为统一格式
        normalized_extra = _normalize_extra_fields(extra_fields)

        # 读取类型定义（mode / field_types）：comm 模式使用固定通讯字段列
        mode = ATTR_MODE_FIELDS
        field_types: dict = {}
        try:
            type_row = conn.execute(
                f"SELECT mode, field_types FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?",
                (type_name,),
            ).fetchone()
        except sqlite3.OperationalError:
            type_row = None
        if type_row:
            mode = type_row[0] or ATTR_MODE_FIELDS
            if type_row[1]:
                try:
                    field_types = json.loads(type_row[1])
                except json.JSONDecodeError as exc:
                    _LOGGER.debug("__init__.py:3318 忽略异常: %s", exc)
        if field_types_override:
            # 实体级类型优先（多实体各写自己的列，列类型不应被类型级定义覆盖）
            field_types = dict(field_types_override)
        is_comm = mode == ATTR_MODE_COMM

        # 检查表是否已存在
        existing = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (tbl,),
            )
        ]
        if existing:
            # 表已存在：检查是否需要添加列
            existing_cols = {row[1] for row in conn.execute(f"PRAGMA table_info({tbl})")}
            if is_comm:
                existing_cols |= _ensure_comm_columns(conn, tbl, existing_cols)
            if normalized_extra:
                for src_path, info in normalized_extra.items():
                    unquoted_name = info["target_col"].replace(".", "_")
                    if unquoted_name not in existing_cols:
                        col_type = "TEXT"
                        conn.execute(
                            f'ALTER TABLE {tbl} ADD COLUMN "{unquoted_name}" {col_type} NOT NULL DEFAULT ""'
                        )
            # 确保 extra_json 列存在（供 extra_json_nodes 使用）
            if EXTRA_JSON_COLUMN not in existing_cols:
                conn.execute(
                    f'ALTER TABLE {tbl} ADD COLUMN {EXTRA_JSON_COLUMN} TEXT NOT NULL DEFAULT ""'
                )
            if is_comm:
                _ensure_comm_indexes(conn, tbl)
            # 时间列独立索引（老表升级：原先只有 (entity_id, datetime) 复合索引）
            ensure_time_index(conn, tbl, "datetime")
            conn.commit()
            return tbl

        # 构建列定义：元数据列 + 属性字段列（comm 模式使用固定通讯字段列）
        columns_defs = [
            "id INTEGER PRIMARY KEY AUTOINCREMENT",
            "entity_id TEXT NOT NULL",
            "name TEXT NOT NULL DEFAULT ''",
            "datetime TEXT NOT NULL DEFAULT ''",
            "room TEXT NOT NULL DEFAULT ''",
        ]
        valid_types = {"TEXT", "INTEGER", "REAL"}
        if is_comm:
            # 通讯模式：固定字段列（列名与类型不受用户配置影响）
            for col, col_type, _label, _required in COMM_FIELDS:
                columns_defs.append(_comm_column_ddl(col, col_type))
        else:
            for target_col in field_mapping.values():
                safe_name = _safe_column_name(target_col)
                col_type = "REAL"  # 默认
                if field_types and target_col in field_types:
                    ft = str(field_types[target_col]).upper()
                    if ft in valid_types:
                        col_type = ft
                columns_defs.append(f"{safe_name} {col_type}")

        # 附加标量字段列：所有 extra_fields 均建独立列
        if normalized_extra:
            for src_path, info in normalized_extra.items():
                safe_name = _safe_column_name(info["target_col"])
                col_type = "TEXT"  # 附加字段默认 TEXT
                if field_types and info["target_col"] in field_types:
                    ft = str(field_types[info["target_col"]]).upper()
                    if ft in valid_types:
                        col_type = ft
                columns_defs.append(f"{safe_name} {col_type}")

        # extra_json 列：始终创建（供 extra_json_nodes 使用）
        columns_defs.append(f"{EXTRA_JSON_COLUMN} TEXT NOT NULL DEFAULT ''")

        # list 模式额外列
        columns_defs.append("updated_at TEXT NOT NULL DEFAULT ''")

        create_sql = f"CREATE TABLE {tbl} (\n    " + ",\n    ".join(columns_defs) + "\n);"
        conn.execute(create_sql)

        # 建索引
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{tbl}_entity_time "
            f"ON {tbl} (entity_id, datetime);"
        )
        if is_comm:
            _ensure_comm_indexes(conn, tbl)
        # 时间列独立索引：属性表按 `datetime LIKE '日期%'` 整表过滤时用
        ensure_time_index(conn, tbl, "datetime")
        conn.commit()

        local_logger = get_logger()
        if local_logger:
            local_logger.info("[attr] 创建属性数据表 table=%s columns=%d", tbl, len(columns_defs))
        return tbl
    finally:
        conn.close()


# 进程内「去重键索引已建」缓存：(表名, 键列) —— 每进程每表只尝试一次
_ATTR_KEY_INDEX_READY: set[tuple[str, str]] = set()
# 建索引失败后的重试时间：库繁忙时不要每轮都刷警告、也不要每轮都重试
_ATTR_KEY_INDEX_RETRY_AT: dict[tuple[str, str], float] = {}
# 去重键重复告警节流：(表名, entity_id, 键列) → 上次告警时间
_ATTR_DUP_KEY_WARNED: dict[tuple[str, str, str], float] = {}


def _ensure_attr_key_index(db_path: str, tbl: str, key_col: str) -> None:
    """确保属性表有 `(entity_id, key_col)` 复合索引（每进程每表只建一次）。

    用**独立连接 + 单独提交**，并且赶在采集连接开启前完成：建索引要扫全表
    （百万行约 1~2 秒），不能让这段耗时落在采集的写事务里。失败（多为库被
    占用）10 分钟后重试，期间不再刷日志。
    """
    sig = (tbl, key_col)
    if sig in _ATTR_KEY_INDEX_READY:
        return
    now = time.time()
    if now < _ATTR_KEY_INDEX_RETRY_AT.get(sig, 0):
        return
    name = None
    try:
        conn = sqlite3.connect(db_path, timeout=ATTR_DB_TIMEOUT)
        try:
            name = ensure_entity_key_index(conn, tbl, key_col)
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 —— 建索引失败不应影响采集
        _LOGGER.warning("[attr] 建去重键索引异常 table=%s key_col=%s: %s", tbl, key_col, exc)
    if name:
        _ATTR_KEY_INDEX_READY.add(sig)
        _ATTR_KEY_INDEX_RETRY_AT.pop(sig, None)
    else:
        _ATTR_KEY_INDEX_RETRY_AT[sig] = now + 600


# =========================================================================== #
#  属性提取：核心采集逻辑                                                          #
# =========================================================================== #
@retry_on_locked(attempts=2, delay=0.3)
def _attr_collect_for_entity(db_path: str, entity_id: str, cfg: dict, state_obj,
                              dt_str: str = "", force: bool = False) -> int:
    """对单个属性实体执行采集。

    cfg 包含: attr_type, mode, array_path, key_field, compare_limit, field_mapping, extra_fields, room
    dt_str: 采集时间字符串
    force: 为 True 时强制刷新。fields 模式不再与上一行比对、直接追加一条快照；
           list/multi/comm 模式仍按 key 对齐——只更新变化的值与插入新 key，
           不会产生重复 key 的行（手工「触发」不会再把整表重写一遍）。
    返回写入/更新的行数。
    """
    type_name = cfg.get("attr_type", "")
    if not type_name:
        return 0

    if not dt_str:
        dt_str = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

    tbl = get_attr_table_name(type_name)
    mode = cfg.get("mode", ATTR_MODE_FIELDS)
    room = cfg.get("room", "")
    name = cfg.get("friendly_name", "") or (state_obj.attributes.get("friendly_name", "") if state_obj else "")
    attrs = dict(state_obj.attributes) if state_obj else {}
    # 同时支持从 state 提取：将 state 值注入 attrs 的特殊键
    state_value = state_obj.state if state_obj else None

    # 解析 field_mapping
    field_mapping_raw = cfg.get("field_mapping", "")
    if isinstance(field_mapping_raw, str):
        try:
            field_mapping = json.loads(field_mapping_raw) if field_mapping_raw else {}
        except json.JSONDecodeError:
            return 0
    elif isinstance(field_mapping_raw, dict):
        field_mapping = field_mapping_raw
    else:
        return 0

    if not field_mapping:
        return 0

    # 列表/通讯模式的去重键：提前解析。
    # 去重、建索引、重复键告警必须用同一口径（类型级 key_field 对多实体共用一张表
    # 时可能不适用，见 _resolve_collect_key）。
    key_field = ""
    key_target_col = ""
    key_fallback = False
    if mode in (ATTR_MODE_LIST, ATTR_MODE_MULTI, ATTR_MODE_COMM):
        key_field, key_target_col, key_fallback = _resolve_collect_key(
            field_mapping, cfg.get("key_field", ""))

    # 解析 extra_fields（附加标量字段，list/multi/fields 模式下附加到每行）
    extra_fields: dict = {}
    extra_fields_raw = cfg.get("extra_fields", "")
    if isinstance(extra_fields_raw, str):
        try:
            extra_fields = json.loads(extra_fields_raw) if extra_fields_raw else {}
        except json.JSONDecodeError:
            extra_fields = {}
    elif isinstance(extra_fields_raw, dict):
        extra_fields = extra_fields_raw

    # 将 extra_fields 统一为新格式
    normalized_extra = _normalize_extra_fields(extra_fields)

    # 读取小数位数配置（实体级优先；未设置时回退类型级定义）
    decimal_places = 2
    _dp_cfg = cfg.get("decimal_places")
    if _dp_cfg is None:
        try:
            conn2 = sqlite3.connect(db_path, timeout=ATTR_DB_TIMEOUT)
            row = conn2.execute(
                f"SELECT decimal_places FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?",
                (type_name,),
            ).fetchone()
            if row and row[0] is not None:
                _dp_cfg = int(row[0])
            conn2.close()
        except Exception as exc:
            _LOGGER.debug("__init__.py:3490 忽略异常: %s", exc)
    try:
        if _dp_cfg is not None:
            decimal_places = int(_dp_cfg)
    except (TypeError, ValueError):
        decimal_places = 2

    # 确保表存在（传入 extra_fields 以便建列；实体级 field_types 优先）
    # 进程内缓存：同一类型 + 同一映射只检查一次，避免每个实体每轮都跑 DDL 检查
    raw_types = cfg.get("field_types")
    if isinstance(raw_types, str):
        try:
            cfg_types = json.loads(raw_types) if raw_types else {}
        except json.JSONDecodeError:
            cfg_types = {}
    elif isinstance(raw_types, dict):
        cfg_types = raw_types
    else:
        cfg_types = {}
    extra_sig = tuple(sorted(
        (k, (v or {}).get("target_col", "")) for k, v in (normalized_extra or {}).items()
    ))
    table_sig = (
        type_name,
        tuple(sorted(field_mapping.items())),
        extra_sig,
        tuple(sorted(cfg_types.items())) if isinstance(cfg_types, dict) else (),
    )
    if table_sig not in _ATTR_TABLE_READY:
        _ensure_attr_table(db_path, type_name, field_mapping, normalized_extra or None,
                           cfg_types if isinstance(cfg_types, dict) and cfg_types else None)
        _ATTR_TABLE_READY[table_sig] = True

    # 去重键索引：(entity_id, key_col)。没有它，命中已有键的 UPDATE
    # （WHERE entity_id = ? AND key_col = ?）会退化成全表扫描——百万行表一轮
    # 几百次更新就能把写锁占成分钟级，其它模块全部 database is locked。
    if key_target_col:
        _ensure_attr_key_index(db_path, tbl, key_target_col)

    # 提取独立列附加字段的值（从父实体属性中提取）
    extra_column_values: dict = {}   # {target_col: value}
    if normalized_extra:
        for src_path, info in normalized_extra.items():
            target_col = info["target_col"]
            if src_path == "$state":
                val = state_value
            else:
                val = _extract_nested_value(attrs, src_path)
            extra_column_values[target_col] = val

    # 提取 JSON 节点的值（按节点动态采集，保留原始结构）
    extra_json_node_values: dict = {}   # {node_name: {dict/list值}}
    extra_json_nodes_raw = cfg.get("extra_json_nodes", "")
    if isinstance(extra_json_nodes_raw, str):
        try:
            extra_json_nodes_list = json.loads(extra_json_nodes_raw) if extra_json_nodes_raw else []
        except json.JSONDecodeError:
            extra_json_nodes_list = []
    elif isinstance(extra_json_nodes_raw, list):
        extra_json_nodes_list = extra_json_nodes_raw
    else:
        extra_json_nodes_list = []

    for node_path in extra_json_nodes_list:
        node_val = _extract_nested_value(attrs, node_path)
        if isinstance(node_val, (dict, list)):
            extra_json_node_values[node_path] = node_val

    local_logger = get_logger()
    written = 0

    conn = sqlite3.connect(db_path, timeout=ATTR_DB_TIMEOUT)
    try:
        if mode in (ATTR_MODE_LIST, ATTR_MODE_MULTI, ATTR_MODE_COMM):
            # --- 列表展开模式（含 multi 模式的列表部分、comm 通讯模式）---
            array_path = cfg.get("array_path", "")
            compare_limit = int(cfg.get("compare_limit", 30))
            # 去重键已在函数开头按「本实体映射」解析（建索引 / 去重 / 告警共用）
            if key_fallback and local_logger:
                local_logger.warning(
                    "[attr] key_field=%r 不在实体 %s 的字段映射中，已自动改用 %r"
                    "（映射到 %s 列）；如需精确控制请在「属性提取」中调整该类型的 key_field",
                    cfg.get("key_field"), entity_id, key_field, key_target_col,
                )

            array = _extract_nested_value(attrs, array_path) if array_path else None
            if not isinstance(array, list) or not array:
                if local_logger:
                    local_logger.warning(
                        "[attr] 数组路径无效或为空 entity_id=%s type=%s array_path=%s",
                        entity_id, type_name, array_path,
                    )
                return 0

            # 查询 DB 中最近 N 条记录用于去重（避免全表加载：通讯数据会累积到数十万条）
            # 窗口至少覆盖「本次数组全部元素 + 上一次的」，防止旧键漏比对导致重复插入
            # 注：去重按 entity_id 隔离，因此不同实体的 time 相同也不会互相干扰
            conn.row_factory = sqlite3.Row
            lookup_limit = min(max(int(compare_limit), len(array) * 2, 100), 200000)
            existing_rows = conn.execute(
                f"SELECT * FROM {tbl} WHERE entity_id = ? ORDER BY id DESC LIMIT ?",
                (entity_id, lookup_limit),
            ).fetchall()

            lookup: dict[str, dict] = {}
            key_counts: dict[str, int] = {}
            for row in existing_rows:
                _k = str(row[key_target_col])
                key_counts[_k] = key_counts.get(_k, 0) + 1
                # 重复键保留 id 更大（更新）的那行，与原先「后写覆盖」一致
                lookup[_k] = dict(row)

            # 去重键不唯一时，同一 key 的历史行只能更新其中一行，其余永远匹配不上，
            # 表会静默膨胀（真实事故：单表 67 万行，只因 key 全指向同一天）。
            # 只在「窗口内重复行占比过半」或「不同键数不到数组元素数一半」时告警，
            # 且每实体每小时最多一次，避免正常的新数据增长被误报成刷屏。
            dup_rows = len(existing_rows) - len(lookup)
            if local_logger and dup_rows > 0 and (
                dup_rows * 2 >= len(existing_rows) or len(lookup) * 2 <= len(array)
            ):
                warn_sig = (tbl, entity_id, key_target_col)
                now_ts = time.time()
                if now_ts - _ATTR_DUP_KEY_WARNED.get(warn_sig, 0) >= 3600:
                    _ATTR_DUP_KEY_WARNED[warn_sig] = now_ts
                    dominant_key, dominant_n = max(key_counts.items(), key=lambda kv: kv[1])
                    local_logger.warning(
                        "[attr] 去重键疑似不唯一 table=%s entity_id=%s key_col=%s："
                        "最近 %d 行只有 %d 个不同键（重复 %d 行，最多的是 %r 出现 %d 次）。"
                        "重复行无法被去重更新、只会持续累积，请检查该类型的 key_field=%r "
                        "是否指向每条记录唯一且稳定的字段",
                        tbl, entity_id, key_target_col, len(existing_rows), len(lookup),
                        dup_rows, dominant_key, dominant_n, cfg.get("key_field", ""),
                    )

            # 首次采集：表中无数据，INSERT不带独立列，循环后仅给最新行追加
            # 后续采集：表中已有数据，INSERT/UPDATE随行写入独立列
            is_first_collect = len(lookup) == 0

            # 通讯模式：准备本地自动回填器（号码→归属地/运营商/姓名，地名→坐标），
            # 让**新进来**的数据在写入前就补齐，用户不必事后再点「自动填写」。
            # 三个数据源都带缓存，只在本次采集开始时各读一次。
            comm_filler = None
            # 实体级开关：`autofill=0` 时完全跳过自动回填（默认开）
            if mode == ATTR_MODE_COMM and int(cfg.get("autofill", 1) or 0):
                try:
                    from . import comm_backfill as _cb

                    _tbl_cols = {
                        _r[1] for _r in conn.execute(f'PRAGMA table_info("{tbl}")')
                    }
                    comm_filler = _cb.build_filler(
                        db_path, only_empty=True, table_cols=_tbl_cols
                    )
                    if local_logger:
                        # 用 info：排查「为什么没补上姓名 / 归属地」时这是第一手线索
                        local_logger.info(
                            "[attr] 通讯自动回填已启用 entity_id=%s 归属地=%s 坐标=%s 通讯录=%d 条",
                            entity_id,
                            "有" if comm_filler.index is not None else "无",
                            "有" if comm_filler.coords_ready else "无",
                            len(comm_filler.contacts),
                        )
                except Exception as _exc:  # noqa: BLE001 - 回填不可用不应影响采集
                    if local_logger:
                        local_logger.warning("[attr] 通讯自动回填不可用: %s", _exc)
                    comm_filler = None

            # 遍历数组元素
            # 独立列规则：首次采集只写最新行；后续采集只随新插入行写入，UPDATE已存在行时排除独立列
            # JSON规则：永远只写最新行
            latest_key_str = None
            extra_col_keys = set(extra_column_values.keys())

            for element in array:
                if not isinstance(element, dict):
                    continue

                key_value = _extract_nested_value(element, key_field)
                if key_value is None:
                    continue
                key_str = str(key_value)

                if latest_key_str is None or key_str > latest_key_str:
                    latest_key_str = key_str

                # 构建行数据（源字段以 '=' 开头表示固定值，直接写入字面量）
                row_data = {"entity_id": entity_id, "name": name, "room": room, "datetime": dt_str}
                for src_field, target_col in field_mapping.items():
                    row_data[target_col] = _resolve_field_value(element, src_field)
                if mode == ATTR_MODE_COMM:
                    _normalize_comm_row(row_data)
                    # 本地自动回填：只填空值，不动源数据已经给出的内容。
                    # 与「📇 自动填写」按钮走的是同一份判定逻辑（comm_backfill.CommFiller），
                    # 区别只是时机——这里在**写入前**，所以新数据一进来就是全的。
                    if comm_filler is not None:
                        row_data.update(comm_filler.fill(row_data))
                _apply_decimal_places(row_data, decimal_places)

                is_new_row = key_str not in lookup

                # 独立列：仅新插入行时附带写入；UPDATE已存在行时排除
                if not is_first_collect and is_new_row:
                    row_data.update(extra_column_values)

                # --- force + 已存在 ---
                if force and not is_new_row:
                    existing = lookup[key_str]
                    changed = False
                    for target_col, new_val in row_data.items():
                        if target_col == "datetime":
                            # 采集时间每轮都不同，参与比较等于「每轮必变」，
                            # 会把整批已有行重复 UPDATE（与字段快照模式一致：跳过）
                            continue
                        old_val = existing.get(target_col)
                        if old_val is None and new_val is None:
                            continue
                        if str(old_val) != str(new_val):
                            changed = True
                            break
                    if changed:
                        # UPDATE 时排除独立列，不回填历史行
                        update_data = {k: v for k, v in row_data.items() if k not in extra_col_keys}
                        if update_data:
                            conn.execute(
                                f"UPDATE {tbl} SET {', '.join([f'{_safe_column_name(c)} = ?' for c in update_data.keys()])} "
                                f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} = ?",
                                [update_data.get(c) for c in update_data.keys()] + [entity_id, key_str],
                            )
                        written += 1

                # --- force + 新数据 ---
                elif force and is_new_row:
                    columns = list(row_data.keys())
                    conn.execute(
                        f"INSERT INTO {tbl} ({', '.join([_safe_column_name(c) for c in columns])}) "
                        f"VALUES ({', '.join(['?' for _ in columns])})",
                        [row_data.get(c) for c in columns],
                    )
                    written += 1

                # --- 非force + 新数据 ---
                elif not force and is_new_row:
                    columns = list(row_data.keys())
                    conn.execute(
                        f"INSERT INTO {tbl} ({', '.join([_safe_column_name(c) for c in columns])}) "
                        f"VALUES ({', '.join(['?' for _ in columns])})",
                        [row_data.get(c) for c in columns],
                    )
                    written += 1

                # --- 非force + 已存在 ---
                else:
                    existing = lookup[key_str]
                    changed = False
                    for target_col, new_val in row_data.items():
                        if target_col == "datetime":
                            # 采集时间每轮都不同，参与比较等于「每轮必变」，
                            # 会把整批已有行重复 UPDATE（与字段快照模式一致：跳过）
                            continue
                        old_val = existing.get(target_col)
                        if old_val is None and new_val is None:
                            continue
                        if str(old_val) != str(new_val):
                            changed = True
                            break
                    if changed:
                        # UPDATE 时排除独立列，不回填历史行
                        update_data = {k: v for k, v in row_data.items() if k not in extra_col_keys}
                        if update_data:
                            conn.execute(
                                f"UPDATE {tbl} SET {', '.join([f'{_safe_column_name(c)} = ?' for c in update_data.keys()])} "
                                f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} = ?",
                                [update_data.get(c) for c in update_data.keys()] + [entity_id, key_str],
                            )
                        written += 1

            # --- 首次采集：给最新行追加独立列 ---
            # --- 始终：给最新行追加 JSON ---
            if latest_key_str:
                try:
                    if is_first_collect and extra_column_values:
                        # 首次采集：独立列只写最新行，清空其他行
                        set_clauses = [
                            f"{_safe_column_name(c)} = ?" for c in extra_column_values.keys()
                        ]
                        conn.execute(
                            f"UPDATE {tbl} SET {', '.join(set_clauses)} "
                            f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} = ?",
                            list(extra_column_values.values()) + [entity_id, latest_key_str],
                        )
                        clear_clauses = [
                            f"{_safe_column_name(c)} = ''" for c in extra_column_values.keys()
                        ]
                        conn.execute(
                            f"UPDATE {tbl} SET {', '.join(clear_clauses)} "
                            f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} != ?",
                            (entity_id, latest_key_str),
                        )
                    if extra_json_node_values:
                        json_str = json.dumps(extra_json_node_values, ensure_ascii=False, default=str)
                        conn.execute(
                            f'UPDATE {tbl} SET {EXTRA_JSON_COLUMN} = ? '
                            f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} = ?",
                            (json_str, entity_id, latest_key_str),
                        )
                        conn.execute(
                            f"UPDATE {tbl} SET {EXTRA_JSON_COLUMN} = '' "
                            f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} != ?",
                            (entity_id, latest_key_str),
                        )
                except Exception as exc:
                    if local_logger:
                        local_logger.warning("[attr] 写入附加字段失败 entity_id=%s: %s", entity_id, exc)

        else:
            # --- 字段快照模式 ---
            # 判断是否首次采集（表中无该实体数据）
            is_first_collect_fields = True
            try:
                count = conn.execute(
                    f"SELECT COUNT(*) FROM {tbl} WHERE entity_id = ?",
                    (entity_id,),
                ).fetchone()[0]
                if count > 0:
                    is_first_collect_fields = False
            except Exception as exc:
                _LOGGER.debug("__init__.py:3768 忽略异常: %s", exc)

            row_data: dict[str, Any] = {
                "entity_id": entity_id, "name": name, "room": room, "datetime": dt_str,
            }
            for src_field, target_col in field_mapping.items():
                if src_field == "$state":
                    row_data[target_col] = state_value
                else:
                    row_data[target_col] = _resolve_field_value(attrs, src_field)
            _apply_decimal_places(row_data, decimal_places)
            # 非首次采集：独立列随新行写入
            if not is_first_collect_fields:
                row_data.update(extra_column_values)

            # 去重：与最近一条记录对比，仅对比主字段（排除独立列）
            extra_col_keys = set(extra_column_values.keys())
            if not force:
                try:
                    conn.row_factory = sqlite3.Row
                    last_row = conn.execute(
                        f"SELECT * FROM {tbl} WHERE entity_id = ? ORDER BY datetime DESC LIMIT 1",
                        (entity_id,),
                    ).fetchone()
                    if last_row:
                        last_dict = dict(last_row)
                        changed = False
                        for target_col, new_val in row_data.items():
                            if target_col == "datetime" or target_col == "id":
                                continue
                            if target_col in extra_col_keys:
                                continue  # 排除独立列
                            old_val = last_dict.get(target_col)
                            if old_val is None and new_val is None:
                                continue
                            if str(old_val) != str(new_val):
                                changed = True
                                break
                        if not changed:
                            return 0  # 无变化，跳过
                except Exception as exc:
                    if local_logger:
                        local_logger.warning("[attr] 写入附加字段失败 entity_id=%s: %s", entity_id, exc)  # 首次采集或表不存在时继续
            # force 模式：跳过去重，直接写入

            columns = list(row_data.keys())
            placeholders = ", ".join(["?" for _ in columns])
            col_names = ", ".join([_safe_column_name(c) for c in columns])
            values = [row_data.get(c) for c in columns]
            conn.execute(
                f"INSERT INTO {tbl} ({col_names}) VALUES ({placeholders})",
                values,
            )
            written += 1

            # --- fields 模式下附加字段 ---
            # 首次采集：仅给最新行追加独立列+JSON
            # 后续采集：独立列已随新行写入，仅追加JSON到最新行
            if extra_column_values or extra_json_node_values:
                try:
                    last_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                    # 首次采集：独立列只写最新行
                    if is_first_collect_fields and extra_column_values:
                        set_clauses = [
                            f"{_safe_column_name(c)} = ?" for c in extra_column_values.keys()
                        ]
                        conn.execute(
                            f"UPDATE {tbl} SET {', '.join(set_clauses)} "
                            f"WHERE entity_id = ? AND id = ?",
                            list(extra_column_values.values()) + [entity_id, last_id],
                        )
                        clear_clauses = [
                            f"{_safe_column_name(c)} = ''" for c in extra_column_values.keys()
                        ]
                        conn.execute(
                            f"UPDATE {tbl} SET {', '.join(clear_clauses)} "
                            f"WHERE entity_id = ? AND id != ?",
                            (entity_id, last_id),
                        )
                    # JSON 合并附加字段：始终仅最新行
                    if extra_json_node_values:
                        json_str = json.dumps(extra_json_node_values, ensure_ascii=False, default=str)
                        conn.execute(
                            f'UPDATE {tbl} SET {EXTRA_JSON_COLUMN} = ? '
                            f"WHERE entity_id = ? AND id = ?",
                            (json_str, entity_id, last_id),
                        )
                        conn.execute(
                            f"UPDATE {tbl} SET {EXTRA_JSON_COLUMN} = '' "
                            f"WHERE entity_id = ? AND id != ?",
                            (entity_id, last_id),
                        )
                except Exception as exc:
                    if local_logger:
                        local_logger.warning("[attr] 写入附加字段失败 entity_id=%s: %s", entity_id, exc)

        conn.commit()

        if local_logger and written > 0:
            local_logger.info(
                "[attr] 采集完成 entity_id=%s type=%s mode=%s written=%d",
                entity_id, type_name, mode, written,
            )
        return written
    except Exception as exc:
        if local_logger:
            local_logger.error("[attr] 采集异常 entity_id=%s: %s", entity_id, exc)
        return 0
    finally:
        conn.close()


# =========================================================================== #
#  属性提取：获取属性实体配置                                                       #
# =========================================================================== #
def _get_all_attr_entities(db_path: str, collect_mode: str | None = None) -> list[dict]:
    """获取所有启用的属性提取实体配置。

    返回包含 attr_type_defs 关联信息的列表。
    """
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        where_clause = (
            f"WHERE ec.enabled = 1 AND ec.category = '{CATEGORY_ATTRIBUTE}' "
            f"AND ec.collect_mode = ?"
            if collect_mode
            else f"WHERE ec.enabled = 1 AND ec.category = '{CATEGORY_ATTRIBUTE}'"
        )
        query = (
            f"SELECT ec.entity_id, ec.attr_type, ec.collect_mode, ec.collect_interval, "
            f"  ec.round_minute, ec.friendly_name, ec.room, "
            f"  ec.field_mapping AS ec_field_mapping, ec.field_types AS ec_field_types, "
            f"  ec.array_path AS ec_array_path, ec.key_field AS ec_key_field, "
            f"  ec.compare_limit AS ec_compare_limit, ec.decimal_places AS ec_decimal_places, "
            f"  ec.autofill AS ec_autofill, "
            f"  atd.mode, atd.array_path, atd.key_field, atd.compare_limit, atd.field_mapping, "
            f"  atd.field_types, atd.decimal_places, atd.extra_fields, atd.extra_json_nodes "
            f"FROM {TABLE_ENTITY_CONFIGS} ec "
            f"JOIN {TABLE_ATTR_TYPE_DEFS} atd ON ec.attr_type = atd.type_name "
            + where_clause
        )
        params = (collect_mode,) if collect_mode else ()
        cursor = conn.execute(query, params)
        # 实体级映射非空则覆盖类型级（多实体共用一张表、各自独立映射）；
        # 通讯模式还会在两者之间插入「按实体 ID 后缀匹配的内置预设」
        out: list[dict[str, Any]] = []
        for row in cursor.fetchall():
            data = dict(row)
            out.append(_merge_entity_mapping(data, str(data.get("mode") or "")))
        return out
    except Exception:
        return []
    finally:
        conn.close()


# =========================================================================== #
#  属性提取：定时轮询                                                              #
# =========================================================================== #
# 采集连接的等待时间：宁可本轮失败下一轮再来，也不要把 executor 线程占住几十秒
ATTR_DB_TIMEOUT = 5
# 进程内「表结构已验证」缓存：同一类型 + 同一映射只 ensure 一次
_ATTR_TABLE_READY: dict[tuple, bool] = {}


def _attr_enabled(hass: HomeAssistant) -> bool:
    """属性提取总开关（系统配置 → 属性提取）。默认开启。"""
    return bool(hass.data.get(DOMAIN, {}).get("attr_enabled", True))


def _attr_phase(key: str, interval_min: int) -> int:
    """首次采集的稳定相位（0 ~ interval*60 秒），用于把一批配置打散。"""
    span = max(1, int(interval_min) * 60)
    return int(hashlib.md5(key.encode("utf-8")).hexdigest()[:8], 16) % span


def _attr_text_to_ts(text, tz_offset: int = 0) -> int:
    """HA 本地时间字符串 → epoch；解析失败返回 0。

    采集写入的是「UTC + tz_offset」的墙钟字符串，这里按同一口径反算，
    不能直接用 strptime().timestamp()（容器 OS 时区可能不是 HA 配置的时区）。
    """
    s = str(text or "").strip()[:19]
    if not s:
        return 0
    try:
        dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return int(dt.timestamp()) - int(tz_offset or 0) * 3600
    except ValueError:
        return 0


def _attr_state_load(db_path: str, pairs: list[tuple[str, str]], tz_offset: int = 0) -> dict:
    """读取采集状态；没有记录的用「数据表最后一条 datetime」作为上次采集时间参考。"""
    out: dict[tuple[str, str], dict] = {}
    if not pairs:
        return out
    conn = sqlite3.connect(db_path, timeout=ATTR_DB_TIMEOUT)
    try:
        conn.row_factory = sqlite3.Row
        for r in conn.execute(
            f"SELECT entity_id, attr_type, last_ts, last_ok, fail_count "
            f"FROM {TABLE_ATTR_POLL_STATE}"
        ).fetchall():
            out[(r["entity_id"], r["attr_type"])] = {
                "last_ts": int(r["last_ts"] or 0),
                "last_ok": int(r["last_ok"] or 0),
                "fail_count": int(r["fail_count"] or 0),
                "seeded": False,
            }
        for eid, atype in pairs:
            key = (eid, atype)
            if key in out or not atype:
                continue
            ts = 0
            try:
                r = conn.execute(
                    f'SELECT MAX(datetime) AS t FROM "{get_attr_table_name(atype)}" '
                    "WHERE entity_id = ?",
                    (eid,),
                ).fetchone()
                if r and r["t"]:
                    ts = _attr_text_to_ts(r["t"], tz_offset)
            except sqlite3.Error:
                ts = 0  # 孤儿类型：表还没建
            out[key] = {"last_ts": ts, "last_ok": 1, "fail_count": 0, "seeded": True}
        return out
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _attr_state_save(db_path: str, updates: dict) -> None:
    """批量写入采集状态：{(entity_id, attr_type): (last_ts, ok, fail_count)}。"""
    if not updates:
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_path, timeout=ATTR_DB_TIMEOUT)
    try:
        conn.executemany(
            f"INSERT INTO {TABLE_ATTR_POLL_STATE} "
            "(entity_id, attr_type, last_ts, last_ok, fail_count, updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(entity_id, attr_type) DO UPDATE SET "
            "last_ts=excluded.last_ts, last_ok=excluded.last_ok, "
            "fail_count=excluded.fail_count, updated_at=excluded.updated_at",
            [
                (eid, atype, int(ts), int(ok), int(fc), now)
                for (eid, atype), (ts, ok, fc) in updates.items()
            ],
        )
        conn.commit()
    finally:
        conn.close()

async def _async_attr_poll(hass: HomeAssistant, db_path: str, now=None) -> None:
    """每分钟入口：开关检查 + 防重入，再跑一轮采集。"""
    if not _attr_enabled(hass):
        return
    if hass.data.get(DOMAIN, {}).get("attr_poll_running"):
        # 上一轮还没跑完（例如某个实体等锁）：直接跳过，避免多轮叠加把线程池占满
        return
    hass.data[DOMAIN]["attr_poll_running"] = True
    try:
        await _attr_poll_round(hass, db_path, now)
    finally:
        hass.data[DOMAIN]["attr_poll_running"] = False


async def _attr_poll_round(hass: HomeAssistant, db_path: str, now=None) -> None:
    """每分钟执行一次：检查哪些 poll 模式的属性实体到了采集时间。"""
    now_ts = time.time()

    try:
        attr_entities = await hass.async_add_executor_job(
            _get_all_attr_entities, db_path, COLLECT_MODE_POLL,
        )
    except Exception:
        local_logger = get_logger()
        if local_logger:
            local_logger.exception("[attr] 获取属性实体列表失败")
        return

    if not attr_entities:
        return

    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)

    # 按类型累计本次采集写入数
    poll_stats: dict[str, int] = {}

    # 读取持久化采集状态（重启后据此延续间隔，不再立刻重采）
    try:
        state_map = await hass.async_add_executor_job(
            _attr_state_load, db_path,
            [(e["entity_id"], e.get("attr_type", "")) for e in attr_entities],
            tz,
        )
    except Exception:
        state_map = {}
    state_updates: dict[tuple[str, str], tuple[int, int, int]] = {}

    for ent in attr_entities:
        entity_id = ent["entity_id"]
        attr_type = ent.get("attr_type", "")
        interval_min = int(ent.get("collect_interval", 30))
        round_minute = int(ent.get("round_minute", 0))
        dedup_key = f"{entity_id}|{attr_type}"
        local_logger = get_logger()
        key = (entity_id, attr_type)

        if interval_min < 1:
            interval_min = 1
        interval_sec = interval_min * 60

        st = state_map.get(key) or {}
        last_ts = int(st.get("last_ts") or 0)
        last_ok = int(st.get("last_ok", 1))
        fail_count = int(st.get("fail_count", 0))

        if not last_ts:
            if round_minute:
                # 整分钟采集：交给分钟对齐决定（新配置最多等一个对齐点）
                last_ts = int(now_ts - interval_sec)
            else:
                # 普通间隔：错峰 0~5 分钟内首采
                last_ts = int(
                    now_ts - interval_sec + _attr_phase(dedup_key, min(interval_min, 5))
                )
            state_updates[key] = (last_ts, 1, 0)
        elif st.get("seeded"):
            # 首次见到（升级后）：把「数据表最后一条」作为基准持久化，
            # 避免之后每一轮都去 MAX(datetime) 查一遍
            state_updates[key] = (last_ts, 1, 0)

        # 失败重试：连续失败 < 3 次时 5 分钟后再试，之后恢复常规间隔
        retry_sec = 300 if (not last_ok and fail_count < 3) else interval_sec
        if now_ts - last_ts < retry_sec:
            continue
        # 整分钟采集：仍要求分钟对齐（间隔判断已在上面做过）
        if round_minute and datetime.now().minute % interval_min != 0:
            continue

        state_obj = hass.states.get(entity_id)
        if not state_obj:
            continue

        written = 0
        ok = True
        try:
            # 把 datetime 注入到 state_obj 的临时属性中（供 _attr_collect_for_entity 使用）
            cfg = dict(ent)

            written = await hass.async_add_executor_job(
                _attr_collect_for_entity, db_path, entity_id, cfg, state_obj, dt_str,
            )
            if written:
                atype = ent.get("attr_type", "")
                if atype:
                    poll_stats[atype] = poll_stats.get(atype, 0) + written
        except Exception:
            ok = False
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[attr] 属性轮询写入异常 entity_id=%s", entity_id)

        # 记录本次尝试（成功清零失败计数；失败累计，用于 5 分钟退避）
        state_updates[key] = (
            int(now_ts),
            1 if ok else 0,
            0 if ok else fail_count + 1,
        )

        if local_logger:
            local_logger.info("[attr] 采集完成 %s attr_type=%s written=%s dedup_key=%s",
                              entity_id, attr_type, written, dedup_key)

    if state_updates:
        try:
            await hass.async_add_executor_job(_attr_state_save, db_path, state_updates)
        except Exception:
            _LOGGER.debug("[attr] 保存采集状态失败", exc_info=True)

    # 存储本次轮询的按类型统计
    if poll_stats:
        stats = hass.data[DOMAIN].get("_attr_trigger_stats", {})
        for atype, count in poll_stats.items():
            stats[atype] = {"count": count, "time": dt_str}
        hass.data[DOMAIN]["_attr_trigger_stats"] = stats


# =========================================================================== #
#  属性提取：手动触发采集                                                          #
# =========================================================================== #
async def _async_attr_manual_trigger(hass: HomeAssistant, db_path: str,
                                     type_name: str = "") -> dict:
    """手动触发属性采集（立即执行，不受间隔限制）。

    type_name 非空时仅触发该类型下的所有实体，为空则触发全部。
    返回 {"triggered": N, "written": N}。
    """
    local_logger = get_logger()
    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)
    written_total = 0
    triggered = 0
    per_type: dict[str, int] = {}
    state_updates: dict[tuple[str, str], tuple[int, int, int]] = {}

    if local_logger:
        local_logger.info("[attr] 手动触发开始 type_name=%s", type_name or "_all")

    try:
        all_configs = await hass.async_add_executor_job(
            _get_all_attr_entities, db_path,
        )
        if type_name:
            configs = [c for c in all_configs if c.get("attr_type") == type_name]
        else:
            configs = all_configs
    except Exception:
        if local_logger:
            local_logger.exception("[attr] 手动触发获取实体列表失败")
        return {"triggered": 0, "written": 0, "error": "获取实体列表失败"}

    if local_logger:
        local_logger.info(
            "[attr] 手动触发 待处理实体数=%d type_name=%s",
            len(configs), type_name or "_all",
        )

    for cfg in configs:
        eid = cfg.get("entity_id", "")
        if not eid:
            continue
        state_obj = hass.states.get(eid)
        if not state_obj or state_obj.state in ("unavailable", "unknown", None):
            continue
        ok = True
        written = 0
        try:
            written = await hass.async_add_executor_job(
                _attr_collect_for_entity, db_path, eid, cfg, state_obj, dt_str, True,
            )
            written_total += written
            atype = str(cfg.get("attr_type") or "")
            if atype:
                per_type[atype] = per_type.get(atype, 0) + written
        except Exception:
            ok = False
            if local_logger:
                local_logger.exception("[attr] 手动触发采集异常 entity_id=%s", eid)
        # 手动触发也算一次采集，写入状态避免紧接着又被定时轮询采一次
        state_updates[(eid, str(cfg.get("attr_type") or ""))] = (
            int(time.time()), 1 if ok else 0, 0 if ok else 1,
        )
        triggered += 1

    if state_updates:
        try:
            await hass.async_add_executor_job(_attr_state_save, db_path, state_updates)
        except Exception:
            _LOGGER.debug("[attr] 保存手动触发状态失败", exc_info=True)

    # 存储上次触发统计到 hass.data（按类型分别记录，「触发全部」也能刷新各类型）
    if not hass.data.get(DOMAIN):
        hass.data[DOMAIN] = {}
    stats = hass.data[DOMAIN].get("_attr_trigger_stats", {})
    if type_name:
        stats[type_name] = {"count": written_total, "time": dt_str}
    else:
        for tn, cnt in per_type.items():
            stats[tn] = {"count": cnt, "time": dt_str}
        stats["_all"] = {"count": written_total, "time": dt_str}
    hass.data[DOMAIN]["_attr_trigger_stats"] = stats

    if local_logger:
        local_logger.info(
            "[attr] 手动触发结束 type_name=%s triggered=%d written=%d",
            type_name or "_all", triggered, written_total,
        )

    return {"triggered": triggered, "written": written_total}


# =========================================================================== #
#  属性提取：事件触发                                                              #
# =========================================================================== #
async def _async_attr_event(hass: HomeAssistant, db_path: str, entity_id: str,
                             old_state, new_state) -> None:
    """处理 event 模式属性实体的状态变化事件。"""
    if not _attr_enabled(hass):
        return
    if not new_state:
        return

    # 检查 attributes 是否有变化
    if old_state and new_state.attributes == old_state.attributes:
        return  # 无变化，跳过

    # 获取该实体配置
    try:
        info = await hass.async_add_executor_job(_get_entity_info, db_path, entity_id)
    except Exception:
        return

    if not info or not info["enabled"]:
        return

    category = info.get("category", "")
    if category != CATEGORY_ATTRIBUTE:
        return

    collect_mode = info.get("collect_mode", COLLECT_MODE_POLL)
    if collect_mode != COLLECT_MODE_EVENT:
        return  # poll 模式由定时轮询处理

    attr_type = info.get("attr_type", "")
    if not attr_type:
        return

    # 获取类型定义
    def _get_type_def() -> dict | None:
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                f"SELECT * FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?",
                (attr_type,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    type_def = await hass.async_add_executor_job(_get_type_def)
    if not type_def:
        return

    # 内置预设（仅通讯模式、按实体 ID 后缀匹配）：实体级没配的项由它兜底
    _preset: dict = {}
    _pfm: dict = {}
    if str(type_def.get("mode") or "") == ATTR_MODE_COMM:
        try:
            from .comm_presets import detect_preset, preset_field_mapping  # 延迟导入

            _preset = detect_preset(entity_id) or {}
            # 含按实体 ID 动态生成的 my_number（=号码 固定值）
            _pfm = preset_field_mapping(entity_id) if _preset else {}
        except Exception:  # noqa: BLE001 - 预设不可用不影响采集
            _preset, _pfm = {}, {}

    # 合并配置
    cfg = {
        "attr_type": attr_type,
        "mode": type_def.get("mode", ATTR_MODE_FIELDS),
        # 采集节点也支持实体级覆盖（各实体数据形状不同时用各自的节点）
        "array_path": (str(info.get("array_path") or "").strip()
                       or _preset.get("array_path")
                       or type_def.get("array_path", "")),
        # 唯一键 / 去重窗口 / 小数位同样支持实体级覆盖
        "key_field": (str(info.get("key_field") or "").strip()
                      or _preset.get("key_field")
                      or type_def.get("key_field", "")),
        "compare_limit": (int(info.get("compare_limit") or 0)
                          or int(_preset.get("compare_limit") or 0)
                          or int(type_def.get("compare_limit") or 30)),
        "decimal_places": (int(info.get("decimal_places"))
                           if info.get("decimal_places") is not None
                           and int(info.get("decimal_places")) >= -1
                           else None),
        # 实体级「自动回填」开关（默认开）
        "autofill": int(info.get("autofill", 1) or 0),
        # 实体级映射优先 → 内置预设 → 类型级
        "field_mapping": (str(info.get("field_mapping") or "").strip()
                          or (json.dumps(_pfm, ensure_ascii=False) if _pfm else "")
                          or type_def.get("field_mapping", "")),
        "field_types": (str(info.get("field_types") or "").strip()
                        or type_def.get("field_types", "")),
        "extra_fields": type_def.get("extra_fields", ""),
        "extra_json_nodes": type_def.get("extra_json_nodes", ""),
        "room": info.get("room", ""),
        "friendly_name": info.get("friendly_name", ""),
        "collect_interval": info.get("collect_interval", 30),
    }

    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)

    local_logger = get_logger()
    if local_logger:
        local_logger.info(
            "[attr] 事件触发 entity_id=%s type=%s mode=%s dt=%s",
            entity_id, attr_type, cfg["mode"], dt_str,
        )

    try:
        await hass.async_add_executor_job(
            _attr_collect_for_entity, db_path, entity_id, cfg, new_state, dt_str,
        )
    except Exception:
        if local_logger:
            local_logger.exception("[attr] 事件写入异常 entity_id=%s", entity_id)


# =========================================================================== #
#  实体导出：将 HA 实体状态写入 JSON 文件                                          #
# =========================================================================== #
async def _async_export_entity(hass: HomeAssistant, db_path: str, entity_id: str,
                                new_state) -> None:
    """将实体状态 + 属性导出为 JSON 文件到 config/storage/export_entities/。"""
    try:
        info = await hass.async_add_executor_job(_get_entity_info, db_path, entity_id)
    except Exception:
        return

    if not info or not info["enabled"]:
        return

    # 读取导出配置
    def _get_export_config() -> dict | None:
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"SELECT * FROM {TABLE_EXPORT_CONFIGS} WHERE entity_id = ? AND enabled = 1",
                (entity_id,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    export_cfg = await hass.async_add_executor_job(_get_export_config)
    if not export_cfg:
        return

    export_dir = os.path.join(hass.config.config_dir, "storage", "export_entities")
    file_name = export_cfg.get("file_name", "") or f"{entity_id.replace('.', '_')}.json"
    file_path = os.path.join(export_dir, file_name)

    tz = _get_timezone(hass)
    last_updated = ""
    if new_state.last_updated:
        last_updated = (new_state.last_updated + timedelta(hours=tz)).isoformat()

    export_data = {
        "entity_id": entity_id,
        "state": new_state.state,
        "attributes": dict(new_state.attributes),
        "last_updated": last_updated,
    }

    def _write_json() -> None:
        os.makedirs(export_dir, exist_ok=True)
        tmp_path = file_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(export_data, f, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp_path, file_path)

    await hass.async_add_executor_job(_write_json)

    local_logger = get_logger()
    if local_logger:
        local_logger.info("[export] 实体已导出 entity_id=%s file=%s", entity_id, file_name)


# =========================================================================== #
#  文件源：JSON 文件 → HA 实体                                                   #
# =========================================================================== #
async def _async_file_source_poll(hass: HomeAssistant, db_path: str) -> None:
    """每 5 秒检查已配置文件源 mtime，变化时重新加载并更新实体。"""
    def _get_configs() -> list[dict]:
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(
                f"SELECT * FROM {TABLE_FILE_SOURCE_CONFIGS} WHERE enabled = 1"
            ).fetchall()]
        finally:
            conn.close()

    try:
        configs = await hass.async_add_executor_job(_get_configs)
    except Exception:
        return

    if not configs:
        return

    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)
    now_ts = time.time()

    for cfg in configs:
        cfg_id = cfg["id"]
        interval = max(1, int(cfg.get("poll_interval", 10)))
        last_check = hass.data[DOMAIN].setdefault("last_file_check", {}).get(cfg_id, 0)
        if now_ts - last_check < interval:
            continue

        hass.data[DOMAIN].setdefault("last_file_check", {})[cfg_id] = now_ts

        file_path = cfg["file_path"]
        prefix = cfg.get("entity_prefix", "sensor.file_")
        state_field = cfg.get("state_field", "")
        last_mtime = cfg.get("last_mtime") or 0

        def _check_and_load() -> bool:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                try:
                    mtime = os.path.getmtime(file_path)
                except OSError:
                    return False

                if mtime <= last_mtime:
                    return False

                with open(file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)

                # 更新 mtime
                conn.execute(
                    f"UPDATE {TABLE_FILE_SOURCE_CONFIGS} SET last_mtime = ? WHERE id = ?",
                    (mtime, cfg_id),
                )
                conn.commit()
                return True
            except Exception:
                return False
            finally:
                conn.close()

        changed = await hass.async_add_executor_job(_check_and_load)
        if not changed:
            continue

        # 读取最新 JSON（不在 executor 里读，避免重复）
        def _load_data():
            with open(file_path, "r", encoding="utf-8") as f:
                return json.load(f)

        try:
            data = await hass.async_add_executor_job(_load_data)
        except Exception:
            continue

        # 创建/获取设备
        device_id = cfg.get("device_id", "")
        device_registry = dr.async_get(hass)
        entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
        ident = (DOMAIN, f"file_src_{cfg_id}")
        if not device_id:
            device = device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={ident},
                name=cfg.get("name") or f"文件源: {os.path.basename(file_path)}",
                manufacturer="HA数据统一存储系统",
                model="JSON 文件源",
            )
            device_id = device.id

            def _save_device_id():
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    conn.execute(
                        f"UPDATE {TABLE_FILE_SOURCE_CONFIGS} SET device_id = ? WHERE id = ?",
                        (device_id, cfg_id),
                    )
                    conn.commit()
                finally:
                    conn.close()

            await hass.async_add_executor_job(_save_device_id)
        else:
            device = device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={ident},
            )
            if device.id != device_id:
                # 数据库中持久化的 device_id 已失效（设备被删除/重建，registry 重新分配了 id）
                # → 用新 id 回写数据库，避免后续 _set_bridge_entity_sync 引用不存在的设备
                device_id = device.id

                def _save_device_id():
                    conn = sqlite3.connect(db_path, timeout=30)
                    try:
                        conn.execute(
                            f"UPDATE {TABLE_FILE_SOURCE_CONFIGS} SET device_id = ? WHERE id = ?",
                            (device_id, cfg_id),
                        )
                        conn.commit()
                    finally:
                        conn.close()

                await hass.async_add_executor_job(_save_device_id)

        file_name = os.path.splitext(os.path.basename(file_path))[0]
        safe_name = file_name.replace(".", "_").replace(" ", "_")

        if isinstance(data, list):
            eid = f"{prefix}{safe_name}"
            wrapped = {"data": data}
            if state_field and len(data) > 0 and isinstance(data[0], dict):
                state_val = str(_extract_nested_value(data[0], state_field))
            else:
                state_val = str(len(data))
            _set_bridge_entity_sync(
                hass, eid, state_val, wrapped, device_id,
                f"file_src_{cfg_id}",
            )
        elif isinstance(data, dict):
            eid = f"{prefix}{safe_name}"
            state_val = str(_extract_nested_value(data, state_field)) if state_field else ""
            _set_bridge_entity_sync(
                hass, eid, state_val, data, device_id,
                f"file_src_{cfg_id}",
            )

        local_logger = get_logger()
        if local_logger:
            local_logger.info("[filesrc] 文件源已刷新 file=%s prefix=%s", file_path, prefix)


# =========================================================================== #
#  API 源：网络 API → HA 实体                                                    #
# =========================================================================== #
async def _async_api_source_poll(hass: HomeAssistant, db_path: str) -> None:
    """周期性请求外部 API，将 JSON 响应映射为 HA 实体。"""
    import aiohttp

    def _get_configs() -> list[dict]:
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(
                f"SELECT * FROM {TABLE_API_SOURCE_CONFIGS} WHERE enabled = 1"
            ).fetchall()]
        finally:
            conn.close()

    try:
        configs = await hass.async_add_executor_job(_get_configs)
    except Exception:
        return

    if not configs:
        return

    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)
    now_ts = time.time()

    for cfg in configs:
        cfg_id = cfg["id"]
        interval = max(1, int(cfg.get("poll_interval", 60)))
        last_check = hass.data[DOMAIN].setdefault("last_api_check", {}).get(cfg_id, 0)
        if now_ts - last_check < interval:
            continue

        hass.data[DOMAIN].setdefault("last_api_check", {})[cfg_id] = now_ts

        url = cfg["url"].strip()
        if not url:
            continue

        method = cfg.get("method", "GET").upper()
        state_field = cfg.get("state_field", "")
        prefix = cfg.get("entity_prefix", "sensor.api_")
        timeout = int(cfg.get("timeout", 15))
        max_retries = int(cfg.get("max_retries", 5))
        headers_raw = cfg.get("headers_json", "")

        headers = {}
        if headers_raw:
            try:
                headers = json.loads(headers_raw)
            except json.JSONDecodeError as exc:
                _LOGGER.debug("__init__.py:4479 忽略异常: %s", exc)

        local_logger = get_logger()

        data = None
        for attempt in range(max_retries):
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.request(
                        method, url, headers=headers,
                        timeout=aiohttp.ClientTimeout(total=timeout),
                    ) as resp:
                        if resp.status != 200:
                            raise Exception(f"HTTP {resp.status}")
                        data = await resp.json()
                break
            except Exception as exc:
                if local_logger:
                    local_logger.warning(
                        "[apisrc] 请求失败 (第%d次) url=%s: %s", attempt + 1, url, exc,
                    )
                if attempt < max_retries - 1:
                    await hass.async_add_executor_job(time.sleep, 1)

        if data is None:
            # 全部重试失败

            def _inc_fail() -> int:
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    conn.execute(
                        f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET fail_count = fail_count + 1, "
                        f"  updated_at = ? WHERE id = ?",
                        (dt_str, cfg_id),
                    )
                    conn.commit()
                    row = conn.execute(
                        f"SELECT fail_count FROM {TABLE_API_SOURCE_CONFIGS} WHERE id = ?",
                        (cfg_id,),
                    ).fetchone()
                    return row[0] if row else 0
                finally:
                    conn.close()

            fc = await hass.async_add_executor_job(_inc_fail)
            if local_logger and fc >= 5:
                local_logger.error(
                    "[apisrc] API 连续失败 %d 次，已标记异常 url=%s prefix=%s",
                    fc, url, prefix,
                )
            # 更新实体为不可用
            eid = f"{prefix}error"
            hass.states.async_set(eid, "unavailable", attributes={
                "error": f"请求失败 {fc} 次", "url": url,
            })
            continue

        # 成功，重置失败计数

        def _reset_fail():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET fail_count = 0, "
                    f"  updated_at = ? WHERE id = ?",
                    (dt_str, cfg_id),
                )
                conn.commit()
            finally:
                conn.close()

        await hass.async_add_executor_job(_reset_fail)

        # 创建/获取设备
        device_id = cfg.get("device_id", "")
        device_registry = dr.async_get(hass)
        entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
        ident = (DOMAIN, f"api_src_{cfg_id}")
        if not device_id:
            device = device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={ident},
                name=cfg.get("name") or f"API源: {url[:50]}",
                manufacturer="HA数据统一存储系统",
                model="网络 API 源",
            )
            device_id = device.id

            def _save_api_device_id():
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    conn.execute(
                        f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET device_id = ? WHERE id = ?",
                        (device_id, cfg_id),
                    )
                    conn.commit()
                finally:
                    conn.close()

            await hass.async_add_executor_job(_save_api_device_id)
        else:
            device = device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={ident},
            )
            if device.id != device_id:
                # 数据库中持久化的 device_id 已失效（设备被删除/重建）→ 回写新 id
                device_id = device.id

                def _save_api_device_id():
                    conn = sqlite3.connect(db_path, timeout=30)
                    try:
                        conn.execute(
                            f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET device_id = ? WHERE id = ?",
                            (device_id, cfg_id),
                        )
                        conn.commit()
                    finally:
                        conn.close()

                await hass.async_add_executor_job(_save_api_device_id)

        # 创建实体
        if isinstance(data, list):
            eid = prefix.rstrip("_")
            wrapped = {"data": data}
            if state_field and len(data) > 0 and isinstance(data[0], dict):
                state_val = str(_extract_nested_value(data[0], state_field))
            else:
                state_val = str(len(data))
            _set_bridge_entity_sync(
                hass, eid, state_val, wrapped, device_id,
                f"api_src_{cfg_id}",
            )
        elif isinstance(data, dict):
            eid = prefix.rstrip("_")
            state_val = str(_extract_nested_value(data, state_field)) if state_field else ""
            _set_bridge_entity_sync(
                hass, eid, state_val, data, device_id,
                f"api_src_{cfg_id}",
            )

        if local_logger:
            local_logger.info("[apisrc] API 已刷新 url=%s prefix=%s", url, prefix)


# =========================================================================== #
async def _async_state_changed(hass: HomeAssistant, db_path: str, event: Event) -> None:
    entity_id = event.data.get("entity_id")
    old_state = event.data.get("old_state")
    new_state = event.data.get("new_state")
    # HA 原生自动化归因：本次状态变化的 context.id（自动化动作携带自己的运行上下文）
    ha_context_id = ""
    try:
        _ctx = getattr(new_state, "context", None) or getattr(event, "context", None)
        ha_context_id = str(getattr(_ctx, "id", "") or "")
    except Exception:
        ha_context_id = ""

    if not entity_id or not new_state:
        return

    # 小爱对话：独立采集分支（不进 entity_configs 表，O(1) 识别后直接处理）
    xiaoai_entities = hass.data.get(DOMAIN, {}).get("xiaoai_entities")
    if xiaoai_entities and entity_id in xiaoai_entities:
        from .xiaoai import async_handle_state_changed as _xiaoai_handle
        try:
            await _xiaoai_handle(hass, db_path, entity_id, old_state, new_state)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[xiaoai] 采集异常 entity_id=%s", entity_id)
        return  # 小爱实体不走后续 device/attr/vacuum 流程

    # 打印机：独立采集分支。统计实体 state 已改为五项累计值合计（每次打印都变化），
    # 详细实体 state 为当日作业总数（每次打印变化），因此以状态值变化作为触发判定。
    printer_entities = hass.data.get(DOMAIN, {}).get("printer_entities")
    if printer_entities and entity_id in printer_entities:
        old_val = getattr(old_state, "state", None)
        new_val = getattr(new_state, "state", None)
        if old_val != new_val:
            from .printer import handle_state_changed_sync as _printer_handle
            meta = printer_entities[entity_id]
            # detail 实体触发时，传入配套统计数据实体的当前状态，用于提取当日墨量(ink_*)
            partner_state = None
            if meta.get("type") == "detail" and meta.get("stats_entity"):
                partner_state = hass.states.get(meta["stats_entity"])
            try:
                await hass.async_add_executor_job(
                    _printer_handle, db_path, entity_id, new_state, meta, partner_state,
                )
            except Exception:
                local_logger = get_logger()
                if local_logger:
                    local_logger.exception("[printer] 采集异常 entity_id=%s", entity_id)
        return  # 打印机实体不走后续 device/attr/vacuum 流程

    try:
        info = await hass.async_add_executor_job(_get_entity_info, db_path, entity_id)
    except RuntimeError as exc:
        # HA 关闭时 executor 已 shutdown，静默跳过
        if "shutdown" in str(exc).lower():
            return
        local_logger = get_logger()
        if local_logger:
            local_logger.exception("[device] 查询实体配置异常 entity_id=%s", entity_id)
        return
    except Exception:
        local_logger = get_logger()
        if local_logger:
            local_logger.exception("[device] 查询实体配置异常 entity_id=%s", entity_id)
        return

    if not info or not info["enabled"]:
        return

    # 分类处理
    category = info.get("category", CATEGORY_DEVICE)

    if category == CATEGORY_ATTRIBUTE:
        collect_mode = info.get("collect_mode", COLLECT_MODE_POLL)
        if collect_mode == COLLECT_MODE_EVENT:
            # 事件模式的属性提取：在 state_changed 中即时处理
            await _async_attr_event(hass, db_path, entity_id, old_state, new_state)
        return  # 属性实体不由 device 逻辑处理

    if category != CATEGORY_DEVICE:
        return  # 传感器类由定时轮询处理

    name = info.get("device_name", "") or info.get("friendly_name", "") or new_state.attributes.get("friendly_name", "")
    power_entity = info.get("power_entity", "")
    power_rating = info.get("power_rating", 0)
    room = info.get("room", "")
    tz = _get_timezone(hass)
    # ★ 时间权威源统一为实体 last_changed（与前端 user_actions.ts 同源）：
    #   避免事件处理延迟（_get_entity_info executor 查询等）导致 on/off 时间比
    #   真实状态变化晚 1-2 秒，从而与 user_actions.ts_text 秒级精确匹配失败。
    _lc = getattr(new_state, "last_changed", None)
    now_str = _utc_to_local_str(_lc, tz) if _lc else _get_local_now_str(tz)
    new_state_val = new_state.state

    local_logger = get_logger()
    if local_logger:
        local_logger.info(
            "[device] 状态变化 entity_id=%s old_state=%s new_state=%s "
            "power_entity=%s name=%s room=%s category=device",
            entity_id, old_state.state if old_state else "N/A", new_state_val,
            power_entity or "N/A", name or "N/A", room or "N/A",
        )

    # 读取电量值：优先从 power_entity 配置的传感器读取
    def _get_power_value() -> float | None:
        if not power_entity:
            return _extract_power_reading(new_state)
        # 从配置的电量传感器读取
        p_state = hass.states.get(power_entity)
        if p_state and p_state.state not in ("unavailable", "unknown", None):
            try:
                return round(float(p_state.state), 2)
            except (ValueError, TypeError) as exc:
                _LOGGER.debug("__init__.py:4732 忽略异常: %s", exc)
        # 回退：从设备自身属性尝试
        return _extract_power_reading(new_state)

    is_on = _is_on_state(entity_id, new_state_val)
    is_off = _is_off_state(entity_id, new_state_val)

    # pending JSON 路径
    storage_dir = os.path.dirname(db_path)
    pending_json_path = _get_pending_json_path(storage_dir)

    if is_on:
        # ★ 如果旧状态也是 on，说明只是模式/温度/速度等属性变化（非真正开机）
        if old_state and _is_on_state(entity_id, old_state.state):
            # ★ 空调设备：HVAC 模式或目标温度变化时记录到 state_attr
            if _get_entity_domain(entity_id) == "climate":
                old_attrs = old_state.attributes if old_state else {}
                old_temp = old_attrs.get("temperature")
                new_temp = new_state.attributes.get("temperature") if new_state.attributes else None
                temp_changed = old_temp is not None and old_temp != new_temp
                if old_state.state != new_state_val or temp_changed:
                    entry = _extract_climate_state_attr(new_state, now_str)
                    await hass.async_add_executor_job(
                        _append_state_attr_to_record, db_path, entity_id, entry,
                    )
            return  # 非开关动作，跳过后续流程

        # 预检测：今日是否有未关闭的旧记录，有则先修正再插入新记录
        today_prefix = now_str[:10]
        def _check_unclosed():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                cursor = conn.execute(
                    f"SELECT id, on_time, on_power, room FROM {TABLE_DEVICE_HISTORY} "
                    f"WHERE entity_id = ? AND off_time = '' AND on_time LIKE ? || '%' "
                    f"ORDER BY on_time ASC",
                    (entity_id, today_prefix),
                )
                return cursor.fetchall()
            finally:
                conn.close()
        unclosed = await hass.async_add_executor_job(_check_unclosed)
        if unclosed:
            await _async_correct_unclosed(hass, db_path, entity_id, unclosed, tz)

        # ★ 修正后再检查是否有任意未关闭记录（不限日期，重启后可能 on_time 不是今天）
        def _recheck_unclosed():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                cursor = conn.execute(
                    f"SELECT id FROM {TABLE_DEVICE_HISTORY} "
                    f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL) "
                    f"LIMIT 1",
                    (entity_id,),
                )
                return cursor.fetchone()
            finally:
                conn.close()
        after_unclosed = await hass.async_add_executor_job(_recheck_unclosed)

        if after_unclosed:
            # 修正后仍有未关闭记录 → 设备之前就是开机状态，此次是重启后的重复事件，跳过
            local_logger = get_logger()
            if local_logger:
                local_logger.info(
                    "[device] 重启后跳过重复开机 entity_id=%s (已有未关闭记录)", entity_id,
                )
            return

        on_power = _get_power_value()
        local_logger = get_logger()
        if local_logger:
            local_logger.info(
                "[device] 设备开机 entity_id=%s on_time=%s on_power=%s name=%s room=%s",
                entity_id, now_str, on_power or "N/A", name or "N/A", room or "N/A",
            )

        # 提取初始 climate state_attr
        init_state_attr = ""
        if _get_entity_domain(entity_id) == "climate":
            entry = _extract_climate_state_attr(new_state, now_str)
            init_state_attr = f"[{entry}]"

        try:
            _record_id = await hass.async_add_executor_job(
                _insert_device_on_record, db_path, entity_id, name, now_str, on_power, room,
                pending_json_path, init_state_attr, ha_context_id,
            )
            # 信息中心：延迟 4 秒读最终状态后发事件（旁路，不阻塞）
            if _record_id:
                schedule_event(hass, db_path, _record_id, "on")
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[device] 写入开机记录异常 entity_id=%s", entity_id)
    elif is_off:
        # ★ 如果旧状态也是 off，说明只是关闭状态下的属性变化（非真正关机），忽略
        if old_state and _is_off_state(entity_id, old_state.state):
            local_logger = get_logger()
            if local_logger:
                local_logger.info(
                    "[device] 忽略关闭态属性变化 entity_id=%s old=%s new=%s (非开关动作)",
                    entity_id, old_state.state, new_state_val,
                )
            return

        # ★ 关机前先追加末态到 state_attr（仅空调设备）
        if _get_entity_domain(entity_id) == "climate":
            entry = _extract_climate_state_attr(new_state, now_str)
            await hass.async_add_executor_job(
                _append_state_attr_to_record, db_path, entity_id, entry,
            )

        off_power = _get_power_value()

        local_logger = get_logger()
        if local_logger:
            local_logger.info(
                "[device] 设备关机 entity_id=%s off_time=%s off_power=%s name=%s room=%s",
                entity_id, now_str, off_power or "N/A", name or "N/A", room or "N/A",
            )
        try:
            _off_record_id = await hass.async_add_executor_job(
                _update_device_off_record, db_path, entity_id, now_str, off_power,
                pending_json_path, ha_context_id,
            )
            # 信息中心：延迟 4 秒读最终状态后发事件（旁路，不阻塞）
            if _off_record_id:
                schedule_event(hass, db_path, _off_record_id, "off")
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[device] 更新关机记录异常 entity_id=%s", entity_id)

    # 实体导出检查：所有实体状态变化都触发（含设备、环境、属性类）
    try:
        await _async_export_entity(hass, db_path, entity_id, new_state)
    except Exception as exc:
        _LOGGER.debug("__init__.py:4864 忽略异常: %s", exc)


# =========================================================================== #
#  传感器类定时轮询                                                                #
# =========================================================================== #
async def _async_env_poll(hass: HomeAssistant, db_path: str, now=None) -> None:
    """每分钟执行一次：检查哪些环境实体到了采集时间。"""
    now_ts = time.time()

    try:
        env_entities = await hass.async_add_executor_job(_get_all_env_entities, db_path)
    except Exception:
        local_logger = get_logger()
        if local_logger:
            local_logger.exception("[env] 获取环境实体列表失败")
        return

    if not env_entities:
        return

    for ent in env_entities:
        entity_id = ent["entity_id"]
        metric_type = ent["metric_type"]
        interval_min = ent.get("collect_interval", 30)
        round_minute = int(ent.get("round_minute", 0))
        name = ent.get("friendly_name", "")
        room = ent.get("room", "")

        if not metric_type:
            continue

        last_ts = hass.data[DOMAIN].get("last_poll", {}).get(entity_id, 0)

        if round_minute:
            # 整分钟采集：只在分钟数为 interval 的整倍数时采集
            now_dt = datetime.now()
            current_minute = now_dt.minute
            if interval_min < 1:
                interval_min = 1
            if current_minute % interval_min != 0:
                continue
            # 防止同一分钟重复采集
            last_minute = hass.data[DOMAIN].setdefault("last_poll_minute", {}).get(entity_id, -1)
            if last_minute == current_minute:
                continue
        else:
            # 普通间隔采集
            if now_ts - last_ts < interval_min * 60:
                continue

        # 读取当前实体状态
        state = hass.states.get(entity_id)
        if not state or state.state in ("unavailable", "unknown", None):
            continue

        # 提取数值：sensor 类型优先转 float 并保留3位小数，非数值则原样存字符串
        if metric_type == METRIC_SENSOR:
            try:
                value = round(float(state.state), 3)
            except (ValueError, TypeError):
                value = state.state
        else:
            try:
                value = float(state.state)
            except (ValueError, TypeError):
                continue

        tz = _get_timezone(hass)
        dt_str = _get_local_now_str(tz)

        try:
            await hass.async_add_executor_job(
                _write_env_metric_record, db_path, entity_id, name, dt_str, metric_type, value, room,
            )
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[env] 环境采集写入异常 entity_id=%s", entity_id)

        # 更新最后采集时间
        hass.data[DOMAIN].setdefault("last_poll", {})[entity_id] = now_ts
        if round_minute:
            hass.data[DOMAIN].setdefault("last_poll_minute", {})[entity_id] = datetime.now().minute


# =========================================================================== #
#  同步实体列表到数据库                                                          #
# =========================================================================== #
def _sync_entities_to_db(db_path: str, selected: list[str], category: str,
                          metric_type: str = "", collect_interval: int = 30,
                          room: str = "", round_minute: int = 0) -> None:
    now = datetime.utcnow().isoformat()
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        for entity_id in selected:
            conn.execute(
                f"""
                INSERT INTO {TABLE_ENTITY_CONFIGS}
                    (entity_id, enabled, category, metric_type, collect_interval, round_minute, power_entity, friendly_name, room, created_at, updated_at)
                VALUES (?, 1, ?, ?, ?, ?, '', '', ?, ?, ?)
                ON CONFLICT(entity_id) DO UPDATE SET
                    enabled = 1, category = excluded.category,
                    metric_type = excluded.metric_type,
                    collect_interval = excluded.collect_interval,
                    round_minute = excluded.round_minute,
                    room = excluded.room,
                    updated_at = excluded.updated_at
                """,
                (entity_id, category, metric_type, collect_interval, round_minute, room, now, now),
            )
        conn.commit()
    finally:
        conn.close()


# =========================================================================== #
#  扫地机器人：配置查询 + 状态变化采集                                             #
# =========================================================================== #
def _get_vacuum_configs(db_path: str) -> list[dict]:
    """获取所有启用的扫地机器人实例配置。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT vc.*, vtd.position_path, vtd.working_states, vtd.field_mapping "
            f"FROM {TABLE_VACUUM_CONFIGS} vc "
            f"JOIN {TABLE_VACUUM_TYPE_DEFS} vtd ON vc.type_name = vtd.type_name "
            f"WHERE vc.enabled = 1"
        )
        return [dict(row) for row in cursor.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()


def _get_next_vacuum_seq(db_path: str, vacuum_id: str) -> int:
    """获取该机器人的下一个坐标顺序号。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        row = conn.execute(
            f"SELECT COALESCE(MAX(seq), 0) FROM {TABLE_VACUUM_HISTORY} WHERE vacuum_id = ?",
            (vacuum_id,),
        ).fetchone()
        return (row[0] or 0) + 1
    finally:
        conn.close()


def _ensure_vacuum_history_columns(db_path: str, field_mapping: dict) -> None:
    """确保 vacuum_history 表包含 field_mapping 中指定的额外列。"""
    if not field_mapping:
        return
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        existing = [row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_VACUUM_HISTORY})")]
        for col_name, col_info in field_mapping.items():
            if col_name not in existing:
                col_type = col_info.get("col_type", "REAL")
                conn.execute(
                    f"ALTER TABLE {TABLE_VACUUM_HISTORY} ADD COLUMN {col_name} {col_type}"
                )
        conn.commit()
    finally:
        conn.close()


def _write_vacuum_record(db_path: str, vacuum_id: str, entity_id: str,
                         dt_str: str, seq: int, pos_x: float, pos_y: float,
                         pos_a: float, state: str, extra_values: dict) -> None:
    """写入一条扫地机器人位置记录。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        _ensure_vacuum_history_columns(db_path, extra_values)
        field_mapping_for_cols = {k: v for k, v in extra_values.items() if k}
        if field_mapping_for_cols:
            columns = ["vacuum_id", "entity_id", "datetime", "seq", "pos_x", "pos_y", "pos_a", "state"] + list(field_mapping_for_cols.keys())
            placeholders = ("?, " * len(columns)).rstrip(", ")
            values = [vacuum_id, entity_id, dt_str, seq, pos_x, pos_y, pos_a, state] + list(field_mapping_for_cols.values())
            conn.execute(
                f"INSERT INTO {TABLE_VACUUM_HISTORY} ({', '.join(columns)}) VALUES ({placeholders})",
                values,
            )
        else:
            conn.execute(
                f"INSERT INTO {TABLE_VACUUM_HISTORY} "
                f"(vacuum_id, entity_id, datetime, seq, pos_x, pos_y, pos_a, state) "
                f"VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (vacuum_id, entity_id, dt_str, seq, pos_x, pos_y, pos_a, state),
            )
        conn.commit()
    finally:
        conn.close()


async def _async_vacuum_state_changed(hass: HomeAssistant, db_path: str, event: Event) -> None:
    """扫地机器人 state_changed 事件处理：坐标变化时采集多实体快照。"""
    new_state = event.data.get("new_state")
    if not new_state:
        return

    entity_id = new_state.entity_id
    tz = _get_timezone(hass)

    try:
        vacuum_configs = await hass.async_add_executor_job(_get_vacuum_configs, db_path)
    except Exception:
        return

    for cfg in vacuum_configs:
        if cfg["trigger_entity_id"] != entity_id:
            continue

        # 检查状态是否在工作状态中
        working_states_raw = cfg.get("working_states", "cleaning")
        working_states = set(s.strip().lower() for s in working_states_raw.split(",") if s.strip())
        if new_state.state.lower() not in working_states:
            return

        # 从 attributes 中提取坐标
        position_path = cfg.get("position_path", "vacuum_position")
        attrs = new_state.attributes or {}
        pos = _extract_nested_value(attrs, position_path) if position_path else None
        if not isinstance(pos, dict):
            return

        pos_x = pos.get("x")
        pos_y = pos.get("y")
        pos_a = pos.get("a")
        if pos_x is None or pos_y is None:
            return

        # 去重：和最近一条坐标对比
        try:
            last_pos = await hass.async_add_executor_job(
                lambda: _get_last_vacuum_position(db_path, cfg["vacuum_id"])
            )
        except Exception:
            last_pos = None
        if last_pos and last_pos.get("pos_x") == pos_x and last_pos.get("pos_y") == pos_y:
            return

        dt_str = _get_local_now_str(tz)
        seq = await hass.async_add_executor_job(_get_next_vacuum_seq, db_path, cfg["vacuum_id"])

        # 读取额外数据源
        extra_values = {}
        field_mapping_raw = cfg.get("field_mapping", "{}")
        if isinstance(field_mapping_raw, str):
            try:
                field_mapping = json.loads(field_mapping_raw)
            except Exception:
                field_mapping = {}
        else:
            field_mapping = field_mapping_raw

        for col_name, col_info in field_mapping.items():
            src_entity = col_info.get("source_entity", "")
            src_path = col_info.get("source_path", "state")
            if not src_entity:
                continue
            src_state = hass.states.get(src_entity)
            if not src_state:
                continue
            if src_path == "state":
                raw_val = src_state.state
            else:
                raw_val = _extract_nested_value(src_state.attributes, src_path) if src_state.attributes else None
            # 类型转换
            col_type = col_info.get("col_type", "TEXT")
            try:
                if col_type in ("REAL", "INTEGER"):
                    extra_values[col_name] = float(raw_val) if raw_val is not None else None
                else:
                    extra_values[col_name] = str(raw_val) if raw_val is not None else None
            except (ValueError, TypeError):
                extra_values[col_name] = None

        await hass.async_add_executor_job(
            _write_vacuum_record, db_path,
            cfg["vacuum_id"], entity_id, dt_str, seq,
            pos_x, pos_y, pos_a, new_state.state,
            extra_values,
        )


def _get_last_vacuum_position(db_path: str, vacuum_id: str) -> dict | None:
    """获取指定真空机器人最近一条位置记录。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            f"SELECT pos_x, pos_y FROM {TABLE_VACUUM_HISTORY} "
            f"WHERE vacuum_id = ? ORDER BY seq DESC LIMIT 1",
            (vacuum_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


# =========================================================================== #
#  注册 HTTP API 视图                                                          #
# =========================================================================== #
def _register_api_views(hass: HomeAssistant, db_path: str) -> None:
    from .http_api import (
        EntityConfigView,
        EntityConfigListView,
        CustomRoutesView,
        CustomRoutesListView,
        DynamicRouterView,
        QueryView,
        DBViewerView,
        DBViewerDataView,
        DBViewerUpdateView,
        DBViewerSQLView,
        LogDataView,
        EntityMonitorView,
        EntityStateView,
        AttrTypesView,
        AttrConfigView,
        AttrEntityMappingView,
        ExportConfigView,
        FileSourceConfigView,
        ApiSourceConfigView,
        StatsView,
        ApiKeyView,
        ApiSettingsView,
        DBViewerLoginView,
        AdminVerifyView,
        VacuumTypeDefsView,
        VacuumConfigsView,
        AttrManualTriggerView,
        AttrSwitchView,
        DbMaintainView,
        ClearTableView,
        DbAlterTableView,
        BatchEntityStateView,
        PushTargetsView,
        PushDataView,
        PushControlView,
        PushCapabilitiesView,
        PushEntityCapabilitiesView,
        PushControlLogsView,
        BridgeConnectionsView,
        BridgeEntitiesView,
        BridgeReloadView,
        VirtualDeviceView,
        VirtualDeviceExportView,
        VirtualDeviceImportView,
        VirtualDeviceStateView,
        HelperScanView,
        HelperExportView,
        HelperImportView,
        HelperView,
        PowerEnergyView,
        DeviceCleanView,
        HealthAddView,
        HealthTypesView,
        HealthDeleteView,
        MediaPlaylistView,
        MediaPlaylistItemView,
        MediaSongsView,
        MediaSongItemView,
        MediaLyricsView,
        MediaCoverView,
        MediaQueueView,
        MediaNowPlayingView,
        TableColumnsView,
        QueryCatalogView,
        RoutesTestView,
        CreateTableView,
        ReportEntitiesView,
        ReportAutoEntitiesView,
        ReportSearchView,
        ExtApiView,
        ExtApiManageView,
        ExtApiDeleteView,
        ExtApiTestView,
        ActionLogView,
        AutomationsView,
        AutomationItemView,
        AutomationRunView,
        AutomationLogsView,
        AutomationLookupView,
        AutomationStatsView,
        NotificationsView,
        NotificationItemView,
        NotificationsMarkView,
        NotificationTargetsView,
        NotificationUsersView,
        NotificationDatesView,
        NotificationAssetView,
        RecentExcludeView,
        RecentEntitiesView,
        OnThisDayExcludeView,
        OnThisDayEntitiesView,
        MetricsListView,
        MetricsSchemaView,
        MetricsTestView,
        MetricsSyncView,
    )
    hass.http.register_view(EntityConfigView(db_path))
    hass.http.register_view(EntityConfigListView(db_path))
    hass.http.register_view(CustomRoutesView(db_path))
    hass.http.register_view(CustomRoutesListView(db_path))
    hass.http.register_view(DynamicRouterView(db_path, hass))
    hass.http.register_view(QueryView(db_path))
    hass.http.register_view(DBViewerView(db_path))
    hass.http.register_view(DBViewerDataView(db_path))
    hass.http.register_view(DBViewerUpdateView(db_path))
    hass.http.register_view(DBViewerSQLView(db_path))
    # 近期使用设备：排除项配置（api_settings.recent_exclude_entities）+ 实体唯一值
    hass.http.register_view(RecentExcludeView(db_path))
    hass.http.register_view(RecentEntitiesView(db_path))
    # 历史今日：排除实体配置（api_settings.today_in_history_exclude_entities）+ 实体候选列表
    hass.http.register_view(OnThisDayExcludeView(db_path))
    hass.http.register_view(OnThisDayEntitiesView(db_path))
    # 指标管理（元数据 + 通用指标引擎 metrics_catalog）
    hass.http.register_view(MetricsListView(db_path))
    hass.http.register_view(MetricsSchemaView(db_path))
    hass.http.register_view(MetricsTestView(db_path))
    hass.http.register_view(MetricsSyncView(db_path))
    hass.http.register_view(LogDataView(hass, db_path))
    hass.http.register_view(EntityMonitorView(db_path, hass))
    hass.http.register_view(EntityStateView(db_path, hass))
    hass.http.register_view(AttrTypesView(db_path))
    hass.http.register_view(AttrConfigView(db_path))
    # 实体级字段映射：多实体共用一张表时各实体独立映射
    hass.http.register_view(AttrEntityMappingView(db_path))
    hass.http.register_view(ExportConfigView(db_path))
    hass.http.register_view(FileSourceConfigView(db_path))
    hass.http.register_view(ApiSourceConfigView(db_path))
    hass.http.register_view(StatsView(db_path))
    hass.http.register_view(ApiKeyView(db_path))
    hass.http.register_view(ApiSettingsView(db_path))
    hass.http.register_view(DBViewerLoginView(db_path))
    hass.http.register_view(AdminVerifyView(db_path))
    hass.http.register_view(VacuumTypeDefsView(db_path))
    hass.http.register_view(VacuumConfigsView(db_path))
    hass.http.register_view(AttrManualTriggerView(db_path))
    hass.http.register_view(AttrSwitchView(db_path))
    hass.http.register_view(DbMaintainView(db_path))
    hass.http.register_view(ClearTableView(db_path))
    hass.http.register_view(DbAlterTableView(db_path))
    hass.http.register_view(QueryCatalogView(db_path))
    # 信息中心（事件推送 + 历史查询 + 配置），逻辑全在 info_center.py
    hass.http.register_view(DeviceEventsView(db_path))
    hass.http.register_view(InfoCenterSettingsView(db_path))
    hass.http.register_view(RoutesTestView(db_path))
    hass.http.register_view(CreateTableView(db_path))
    hass.http.register_view(BatchEntityStateView(db_path))
    hass.http.register_view(PushTargetsView(db_path))
    hass.http.register_view(PushDataView(db_path))
    # 实体→网络 控制（读写分离：control_token 专用写通道）
    hass.http.register_view(PushControlView(db_path))
    hass.http.register_view(PushCapabilitiesView(db_path))
    hass.http.register_view(PushEntityCapabilitiesView(db_path))
    hass.http.register_view(PushControlLogsView(db_path))
    # 设备桥接 API
    hass.http.register_view(BridgeConnectionsView(db_path))
    hass.http.register_view(BridgeEntitiesView(db_path))
    hass.http.register_view(BridgeReloadView(db_path))
    hass.http.register_view(VirtualDeviceView(db_path))
    hass.http.register_view(VirtualDeviceExportView(db_path))
    hass.http.register_view(VirtualDeviceImportView(db_path))
    hass.http.register_view(VirtualDeviceStateView(db_path))
    hass.http.register_view(HelperScanView(db_path))
    hass.http.register_view(HelperExportView(db_path))
    hass.http.register_view(HelperImportView(db_path))
    hass.http.register_view(HelperView(db_path))
    hass.http.register_view(PowerEnergyView(db_path))
    hass.http.register_view(DeviceCleanView(db_path))
    hass.http.register_view(HealthAddView(db_path))
    hass.http.register_view(HealthTypesView(db_path))
    hass.http.register_view(HealthDeleteView(db_path))
    hass.http.register_view(MediaPlaylistView(db_path))
    hass.http.register_view(MediaPlaylistItemView(db_path))
    hass.http.register_view(MediaSongsView(db_path))
    hass.http.register_view(MediaSongItemView(db_path))
    hass.http.register_view(MediaLyricsView(db_path))
    hass.http.register_view(MediaCoverView(db_path))
    hass.http.register_view(MediaQueueView(db_path))
    hass.http.register_view(MediaNowPlayingView(db_path))
    hass.http.register_view(TableColumnsView(db_path))
    hass.http.register_view(ReportEntitiesView(db_path))
    hass.http.register_view(ReportAutoEntitiesView(db_path))
    hass.http.register_view(ReportSearchView(db_path))
    # 新接口管理模块（固定通配路由，定义存库 → 新增/修改接口无需重启）
    hass.http.register_view(ExtApiView(db_path))
    hass.http.register_view(ExtApiManageView(db_path))
    hass.http.register_view(ExtApiDeleteView(db_path))
    hass.http.register_view(ExtApiTestView(db_path))
    hass.http.register_view(ActionLogView(db_path))
    hass.http.register_view(AutomationsView(db_path))
    hass.http.register_view(AutomationItemView(db_path))
    hass.http.register_view(AutomationRunView(db_path))
    hass.http.register_view(AutomationLogsView(db_path))
    hass.http.register_view(AutomationLookupView(db_path))
    hass.http.register_view(AutomationStatsView(db_path))
    # 通知中心（列表/发送/批量删除 + 单条 + 批量已读 + 收件人清单）
    hass.http.register_view(NotificationsView(db_path))
    hass.http.register_view(NotificationItemView(db_path))
    hass.http.register_view(NotificationsMarkView(db_path))
    hass.http.register_view(NotificationTargetsView(db_path))
    hass.http.register_view(NotificationUsersView(db_path))
    # 通知日期分布（哪些年月 / 某月哪些日有数据，前端日期选择器用）
    hass.http.register_view(NotificationDatesView(db_path))
    # 通知附件代理（config 内任意路径，带越界/黑名单校验）
    hass.http.register_view(NotificationAssetView(db_path))

    # 小爱对话 API（独立模块）
    from .xiaoai import register_api_views as _xiaoai_register_api_views
    _xiaoai_register_api_views(hass, db_path)

    # 打印机 API（独立模块）
    from .printer import register_api_views as _printer_register_api_views
    _printer_register_api_views(hass, db_path)

    # 整库备份 API（独立模块）
    from .backup import register_api_views as _backup_register_api_views
    _backup_register_api_views(hass, db_path)

    # 通讯数据查询 API（独立模块）
    from .comm import register_api_views as _comm_register_api_views
    _comm_register_api_views(hass, db_path)

    # 历史今日查询 API（独立模块；支持通讯 / 设备 / 环境三类数据源）
    from .onthisday import register_api_views as _onthisday_register_api_views
    _onthisday_register_api_views(hass, db_path)

    # 数据导入 / 导出 API（独立模块）
    from .data_import import register_api_views as _data_import_register_api_views
    _data_import_register_api_views(hass, db_path)

    # 个人账单查询 / 提交 API（独立模块）
    from .personal_bill import register_api_views as _bill_register_api_views
    _bill_register_api_views(hass, db_path)

    # 实体编组 API（独立模块：编组壳 + 成员子资源 + 批量/排序/反查）
    from .entity_group_views import register_api_views as _entity_group_register_api_views
    _entity_group_register_api_views(hass, db_path)

    # 日积月累 API（独立模块：按实体采集每日开启/关闭/使用量）
    from .daily_stats import register_api_views as _daily_stats_register_api_views
    _daily_stats_register_api_views(hass, db_path)

    # 文件接收 API（独立模块：POST 上传 + 列表/下载/删除，文件落盘不入库）
    from .file_inbox import register_api_views as _file_inbox_register_api_views
    _file_inbox_register_api_views(hass, db_path)

    # 一生足迹 API（独立模块：配置管理 + 点写入 / 导入 / 重算 + 查询）
    from .footprint import register_api_views as _footprint_register_api_views
    _footprint_register_api_views(hass, db_path)

    # 个人健康 API（独立子包：上报 / 查询 / 用户 / 指标 / 重建 / UI）
    from .health import register_views as _health_register_views
    _health_register_views(hass, db_path)


# =========================================================================== #
#  主设备「访问」链接（管理页面）                                                  #
# =========================================================================== #
def get_manager_url(hass: HomeAssistant) -> str | None:
    """返回管理页面（数据库浏览器 db_viewer）的绝对访问地址，取不到返回 None。

    device_registry 的 configuration_url 必须是带 scheme + host 的绝对地址
    （HA 只接受 http / https / homeassistant 三种 scheme，相对路径会被直接拒绝），
    因此用 hass_network.get_url 取 HA 当前对外的基地址——与「数据库浏览器地址」
    传感器（DbViewerUrlSensor）口径一致：自动优先 external_url，其次 internal_url /
    网络探测。
    """
    try:
        from homeassistant.helpers import network as hass_network
        base = hass_network.get_url(hass).rstrip("/")
    except Exception as exc:  # 地址探测失败（NoURLAvailableError 等）不影响集成加载
        _LOGGER.warning("[HDS] 获取管理页面地址失败（设备「访问」链接不可用）: %s", exc)
        return None
    return f"{base}{MANAGER_PATH}"


@callback
def async_set_manager_link(hass: HomeAssistant, entry_id: str | None, url: str | None = None) -> None:
    """把管理页面地址写进主设备的 configuration_url（设备页右上角「访问」按钮）。

    主设备的 identifier 是 (DOMAIN, entry.entry_id)，实体平台注册 DeviceInfo 时
    不传 configuration_url，因此这里写入的值不会被它们覆盖。
    url 为空时现场探测；探测失败则原样保留设备现有链接，不写 None（避免清空）。
    """
    if not entry_id:
        return
    if not url:
        url = get_manager_url(hass)
    if not url:
        return
    try:
        device_registry = dr.async_get(hass)
        device_registry.async_get_or_create(
            config_entry_id=entry_id,
            identifiers={(DOMAIN, entry_id)},
            name="HA数据统一存储系统",
            manufacturer="HA数据统一存储系统",
            configuration_url=url,
        )
    except Exception as exc:  # 写设备注册表失败不应影响集成加载
        _LOGGER.warning("[HDS] 写入主设备「访问」链接失败: %s", exc)


# =========================================================================== #
#  Config Entry 入口                                                           #
# =========================================================================== #
async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    storage_dir = os.path.join(hass.config.config_dir, "storage")
    os.makedirs(storage_dir, exist_ok=True)
    db_path = os.path.join(storage_dir, DATABASE_FILENAME)

    # 文件接收目录（config/storage/ha_data_store_in_file/）：与数据库同级，文件不入库
    try:
        os.makedirs(os.path.join(hass.config.config_dir, *FILE_INBOX_SUBDIR), exist_ok=True)
    except OSError as exc:
        _LOGGER.warning("[HDS] 创建文件接收目录失败（上传接口将不可用）: %s", exc)

    # 初始化本地文件日志
    from .logger import async_setup_local_logger
    log_retention_days = entry.options.get("log_retention_days", 7)
    log_dir = os.path.join(os.path.dirname(__file__), "logs")
    local_logger = await async_setup_local_logger(hass, log_dir, keep_days=log_retention_days)
    await hass.async_add_executor_job(
        local_logger.info, "[sys] 本地日志系统已启动 log_dir=%s keep_days=%d",
        log_dir, log_retention_days,
    )

    # ── 整库备份：若上次排队了「恢复」，必须在任何连接打开数据库之前应用 ──
    #    运行期直接覆盖正在写入的库有「半写状态」和「在途写入打进新库」两类风险，
    #    因此恢复采用「排队 + 启动时原子替换」，替换前会自动留一份恢复前快照。
    from .backup import apply_pending_restore_sync
    restore_info = await hass.async_add_executor_job(
        apply_pending_restore_sync, db_path, hass.config.config_dir)
    if restore_info is not None:
        await hass.async_add_executor_job(
            local_logger.info,
            "[backup] 启动恢复处理 applied=%s name=%s snapshot=%s reason=%s",
            restore_info.get("applied"), restore_info.get("name"),
            restore_info.get("snapshot"), restore_info.get("reason"),
        )

    await hass.async_add_executor_job(_init_database, db_path)

    # 小爱对话模块：独立建表（独立连接，不污染 _init_database）
    from .xiaoai import init_database as _xiaoai_init_database
    await hass.async_add_executor_job(_xiaoai_init_database, db_path)

    # 打印机模块：独立建表
    from .printer import init_database as _printer_init_database
    await hass.async_add_executor_job(_printer_init_database, db_path)

    # 个人账单模块：独立建表
    from .personal_bill import ensure_tables as _bill_ensure_tables
    await hass.async_add_executor_job(_bill_ensure_tables, db_path)

    # 实体编组模块：独立建表（entity_groups / entity_group_members / entity_groups_meta）
    from .entity_group_store import EntityGroupStore
    entity_group_store = EntityGroupStore(db_path)
    await hass.async_add_executor_job(entity_group_store.ensure_schema)

    # ── SQLite 可靠性：切到 WAL（读写不互斥），切换前自动快照，失败保持原模式 ──
    try:
        from .db_util import ensure_wal
        wal_info = await hass.async_add_executor_job(ensure_wal, db_path)
        if wal_info.get("migrated"):
            await hass.async_add_executor_job(
                local_logger.info,
                "[sys] 数据库已切换到 WAL 模式（快照 %s）", wal_info.get("backup", "-"),
            )
        elif not wal_info.get("ok"):
            await hass.async_add_executor_job(
                local_logger.warning,
                "[sys] WAL 未启用（保持原模式）: %s", wal_info.get("error", ""),
            )
    except Exception as exc:  # noqa: BLE001
        await hass.async_add_executor_job(
            local_logger.warning, "[sys] WAL 切换异常（保持原模式）: %s", exc
        )

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN]["entry_id"] = entry.entry_id
    hass.data[DOMAIN]["db_path"] = db_path
    hass.data[DOMAIN]["log_dir"] = log_dir
    hass.data[DOMAIN]["last_poll"] = {}  # 记录每个环境实体最后采集时间
    # 属性提取的「上次采集时间」已持久化到 attr_poll_state 表（重启后继续按间隔执行）
    hass.data[DOMAIN]["timezone"] = entry.options.get("timezone", DEFAULT_TIMEZONE)
    # db_viewer 管理会话令牌（仅 bootstrap 接口用：密钥管理 / 改管理口令）。
    # 启动时算一次，改口令时由 ApiSettingsView 刷新；数据接口一律只认 API Key。
    try:
        from .api_base import _make_admin_token, admin_password_is_default
        hass.data[DOMAIN]["admin_token"] = await hass.async_add_executor_job(
            _make_admin_token, db_path)
        if await hass.async_add_executor_job(admin_password_is_default, db_path):
            _LOGGER.warning(
                "[HDS] db_viewer 管理口令仍是默认 admin —— 请尽快在 "
                "「API 工具 → 密钥管理」里修改，否则局域网内任何人都能登录管理页并读取 API Key"
            )
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[HDS] 初始化管理会话令牌失败: %s", exc)
    hass.data[DOMAIN].setdefault("api_enabled", True)
    hass.data[DOMAIN].setdefault("db_viewer_enabled", True)
    hass.data[DOMAIN].setdefault("db_edit_enabled", True)
    hass.data[DOMAIN].setdefault("allow_remote_access", False)
    # 实体→网络 控制总开关：默认关闭（由 switch 实体在 async_added_to_hass 中恢复/覆盖）
    hass.data[DOMAIN].setdefault(PUSH_CONTROL_SWITCH_KEY, False)
    # 文件接收接口总开关：默认关闭；用户开启后由 switch 实体恢复（RestoreEntity + api_settings 双保险）
    hass.data[DOMAIN].setdefault(FILE_UPLOAD_SWITCH_KEY, False)
    # 一生足迹自动扫描：默认开启（10 秒检测新文件），用户可在设备页关闭
    hass.data[DOMAIN].setdefault(FOOTPRINT_AUTO_SCAN_SWITCH_KEY, True)

    # 一生足迹：建表 + 查询日期初值 + 文件扫描 tick（失败不影响主流程）
    try:
        from .footprint import async_setup_footprint
        await async_setup_footprint(hass, db_path)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("[HDS] 一生足迹初始化失败: %s", exc)
    # 实体编组存储（纯 sqlite，无 HA 依赖）：HTTP 视图与实体层共用一个实例
    hass.data[DOMAIN]["entity_group_store"] = entity_group_store

    # ── 用户操作记录"收件箱"：POST /action_log 先落 JSON 临时文件，后台迁入 SQLite，
    #    防止 SQLite 瞬时锁库/写入失败导致前端上报（含 sendBeacon 无响应投递）丢数据 ──
    from .action_log_inbox import ActionLogInbox
    action_inbox = ActionLogInbox(hass, db_path)
    hass.data[DOMAIN]["action_log_inbox"] = action_inbox
    await action_inbox.start()

    # 实体→网络 控制：启动时打印动作目录规模，便于排查"动作不存在"类问题
    try:
        from .push_control import log_catalog_summary
        log_catalog_summary()
    except Exception as exc:
        _LOGGER.warning("[HDS] 控制动作目录加载失败: %s", exc)

    _register_api_views(hass, db_path)

    # ── 简单自动化引擎（定时/间隔/条件 + 执行记录） ──
    from .automations import AutomationManager
    automation_manager = AutomationManager(hass, db_path)
    automation_manager.start()
    hass.data[DOMAIN]["automation_manager"] = automation_manager

    # ── 通知中心（v6.1.0）：后端统一调 notify.* 投递 + 历史落库 ──
    #    前端读 sensor.ha_data_store_notifications（未读数）+ HTTP API（历史/已读）。
    #    try 包裹：通知模块异常不应拖垮整个集成加载。
    try:
        from .notifications import NotificationManager

        notification_manager = NotificationManager(hass, db_path)
        await notification_manager.start()
        hass.data[DOMAIN]["notification_manager"] = notification_manager
        _LOGGER.info("[HDS] 通知中心已启动（db=%s）", os.path.basename(db_path))
    except Exception:
        _LOGGER.exception("[HDS] 通知中心初始化失败（其它模块不受影响）")

    # ── 定时精灵（设备倒计时/周期任务 + 空调窗帘状态恢复；与上面的简单自动化独立并存）──
    #    持久化直接用本集成 SQLite（timer_tasks 表），不落 JSON 文件。
    #    单独 try 包裹：它出问题不应拖垮整个集成加载。
    try:
        from .timer_elves import TimerElvesCoordinator
        from .timer_elves_api import async_setup_timer_api

        timer_coordinator = TimerElvesCoordinator(
            hass,
            db_path,
            time_zone=entry.options.get("timezone", DEFAULT_TIMEZONE),
        )
        await timer_coordinator.async_setup()
        hass.data[DOMAIN]["timer_elves"] = timer_coordinator
        await async_setup_timer_api(hass, db_path, timer_coordinator)
        _LOGGER.info("[HDS] 定时精灵已启动（db=%s）", os.path.basename(db_path))
    except Exception:
        _LOGGER.exception("[HDS] 定时精灵初始化失败（其它模块不受影响）")

    # ── 服务：今日家庭状态总结（按需生成） ──
    from homeassistant.helpers import config_validation as cv
    from homeassistant.helpers.service import ServiceCall
    import voluptuous as vol

    async def _async_generate_daily_summary(call: ServiceCall) -> None:
        """按需生成今日家庭状态总结并刷新传感器。"""
        try:
            date_str = call.data.get("date") or None
            sensor = hass.data.get(DOMAIN, {}).get("today_family_sensor")
            if sensor is None:
                _LOGGER.warning("[HDS] 今日总结传感器未初始化，无法生成")
                return
            await sensor.async_trigger_refresh(date_str, force=True)
        except Exception as e:
            _LOGGER.exception("[HDS] 生成今日家庭状态总结失败: %s", e)

    hass.services.async_register(
        DOMAIN,
        "generate_daily_summary",
        _async_generate_daily_summary,
        schema=vol.Schema({
            vol.Optional("date", default=""): cv.string,
        }),
    )
    hass.data.setdefault(DOMAIN, {})["async_generate_daily_summary"] = _async_generate_daily_summary

    # ── 服务：发送通知（v6.1.0）──
    #    本批的验证入口：开发者工具 / 原生自动化 / 脚本都能调；
    #    下一批自建自动化的「HA推送」动作会直接复用 NotificationManager.send()。
    async def _async_send_notification(call) -> None:
        manager = hass.data.get(DOMAIN, {}).get("notification_manager")
        if manager is None:
            _LOGGER.warning("[notification] 服务调用失败：通知模块未初始化")
            return
        data = dict(call.data or {})
        targets = data.get("targets") or []
        if isinstance(targets, str):
            targets = [x.strip() for x in targets.replace("，", ",").split(",") if x.strip()]
        # 收件用户（HA user_id）：后端按用户展开成其名下所有 notify 服务
        users = data.get("users") or []
        if isinstance(users, str):
            users = [x.strip() for x in users.replace("，", ",").split(",") if x.strip()]
        result = await manager.send(
            {
                "title": data.get("title") or "",
                "message": data.get("message") or "",
                "detail": data.get("detail") or "",
                "level": data.get("level") or "info",
                "category": data.get("category") or "",
                "targets": targets,
                "users": users,
                "url": data.get("url") or "",
                "attachments": data.get("attachments") or [],
                "from_config_id": data.get("from_config_id") or "",
            },
            source={"type": "service"},
            dry=bool(data.get("dry")),
        )
        if not result.get("success"):
            _LOGGER.warning("[notification] 服务调用未发送: %s", result.get("error"))
        else:
            _LOGGER.info(
                "[notification] 已发送 id=%s status=%s",
                result.get("id"), result.get("status"),
            )

    hass.services.async_register(
        DOMAIN,
        "send_notification",
        _async_send_notification,
        schema=vol.Schema({
            vol.Optional("title", default=""): cv.string,
            vol.Required("message"): cv.string,
            vol.Optional("detail", default=""): cv.string,
            vol.Optional("targets", default=[]): vol.Any(cv.string, [cv.string]),
            vol.Optional("users", default=[]): vol.Any(cv.string, [cv.string]),
            vol.Optional("level", default="info"): cv.string,
            vol.Optional("category", default=""): cv.string,
            vol.Optional("url", default=""): cv.string,
            vol.Optional("attachments", default=[]): vol.Any(list, cv.string),
            vol.Optional("from_config_id", default=""): cv.string,
            vol.Optional("dry", default=False): cv.boolean,
        }),
    )

    # ── 实体编组：执行预设动作 / 内置 on·off（自动化与外部脚本的统一入口） ──
    async def _async_run_entity_group_action(call) -> None:
        data = call.data or {}
        group_id = str(data.get("group_id") or "").strip()
        action_id = str(data.get("action_id") or "").strip() or None
        command = str(data.get("command") or "").strip().lower() or None
        if not group_id:
            _LOGGER.warning("[HDS] run_entity_group_action 缺少 group_id")
            return
        store = hass.data.get(DOMAIN, {}).get("entity_group_store")
        if store is None:
            _LOGGER.warning("[HDS] 编组存储未初始化，忽略执行请求")
            return
        if action_id:
            command = None
        elif command not in ("on", "off"):
            command = "on"
        try:
            group = await hass.async_add_executor_job(store.get_group, group_id, True)
            if not group:
                _LOGGER.warning("[HDS] 编组不存在，无法执行: %s", group_id)
                return
            from .entity_group_actions import async_execute_group_action
            await async_execute_group_action(
                hass, group, action_id or None, command, source="service"
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[HDS] 执行编组动作失败: %s", exc)

    hass.services.async_register(
        DOMAIN,
        "run_entity_group_action",
        _async_run_entity_group_action,
        schema=vol.Schema({
            vol.Required("group_id"): cv.string,
            vol.Optional("action_id", default=""): cv.string,
            vol.Optional("command", default=""): cv.string,
        }),
    )

    # 手动同步编组实体（排查"编组没生成 switch"用：调用后看日志里的三项数字）
    async def _async_sync_entity_groups(call) -> None:
        from .entity_group_entities import get_manager
        try:
            manager = get_manager(hass)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.error("[entity_group] 同步失败（管理器未就绪）: %s", exc)
            return
        snapshot = await manager.async_reload()
        _LOGGER.warning(
            "[entity_group] 手动同步完成：快照 %d 个编组 / 已建 switch %d 个 / 回调就绪=%s",
            len(snapshot.get("groups") or []), len(manager._switches),
            manager._add_switch is not None,
        )

    hass.services.async_register(
        DOMAIN, "sync_entity_groups", _async_sync_entity_groups,
        schema=vol.Schema({}),
    )

    # ── 按钮：手动回填 device_history.icon（历史数据，按 report_entities 覆盖更新） ──
    async def _async_fill_device_icon() -> int:
        """供按钮 button.ha_data_store_fill_device_icon 调用，返回写入行数。

        历史回填已从「HA 启动时自动执行」改为按钮按需触发（低频一次性操作）。
        """
        db_path = str(hass.data.get(DOMAIN, {}).get("db_path") or "")
        if not db_path:
            raise RuntimeError("db_path 缺失")
        return await hass.async_add_executor_job(_fill_device_icon_sync, db_path)

    hass.data.setdefault(DOMAIN, {})["async_fill_device_icon"] = _async_fill_device_icon

    # ── 媒体播放队列：后端自动切歌 ──
    import json as _json
    _mq_logger = get_logger()

    async def _handle_media_queue_event(event) -> None:
        """监听 media_player 状态变化，自动推进播放队列。"""
        entity_id = event.data.get("entity_id", "")
        if not entity_id or not entity_id.startswith("media_player."):
            return
        old_state = event.data.get("old_state")
        new_state = event.data.get("new_state")
        if not new_state or not old_state:
            return
        # 日志：仅记录有意义的状态变化（playing→playing 不记录，减少日志量）
        if old_state.state != new_state.state:
            if _mq_logger:
                _mq_logger.info("[media_queue] 事件收到 entity=%s %s→%s", entity_id, old_state.state, new_state.state)
        # 只处理从 playing 变为 idle/paused 的情况
        if old_state.state != "playing" or new_state.state not in ("idle", "paused"):
            return
        # 查询该实体是否有活跃队列（先查队列再决定是否切歌，有活跃队列就切）
        import sqlite3
        # sqlite 操作放 executor 避免阻塞事件循环
        def _query_and_update():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                row = conn.execute(
                    f"SELECT * FROM {TABLE_MEDIA_QUEUE} WHERE entity_id = ? AND is_active = 1",
                    (entity_id,),
                ).fetchone()
                if not row:
                    return None  # 无活跃队列，不处理
                tracks = _json.loads(row[2]) if isinstance(row[2], str) else []
                cur_idx = int(row[3])
                old_attrs = old_state.attributes or {}
                old_pos = old_attrs.get("media_position", 0) or 0
                old_dur = old_attrs.get("media_duration", 0) or 0
                if _mq_logger:
                    _mq_logger.info("[media_queue] 状态变化 entity=%s %s→%s pos=%s dur=%s cur_idx=%d tracks=%d",
                             entity_id, old_state.state, new_state.state, old_pos, old_dur, cur_idx, len(tracks))
                next_idx = cur_idx + 1
                if next_idx >= len(tracks):
                    # 播完，停止队列
                    conn.execute(
                        f"UPDATE {TABLE_MEDIA_QUEUE} SET is_active = 0, updated_at = ? WHERE entity_id = ?",
                        (__import__('datetime').datetime.now().strftime("%Y-%m-%d %H:%M:%S"), entity_id),
                    )
                    conn.commit()
                    if _mq_logger:
                        _mq_logger.info("[media_queue] 列表播放完成 entity=%s 共%d首", entity_id, len(tracks))
                    return "completed"
                next_track = tracks[next_idx]
                media_id = next_track.get("media_content_id") or next_track.get("url", "")
                if not media_id:
                    if _mq_logger:
                        _mq_logger.warning("[media_queue] 下一首无 media_content_id entity=%s idx=%d", entity_id, next_idx)
                    return None
                # 更新索引
                now = __import__('datetime').datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    f"UPDATE {TABLE_MEDIA_QUEUE} SET current_index = ?, updated_at = ? WHERE entity_id = ?",
                    (next_idx, now, entity_id),
                )
                conn.commit()
                # 读取原 now_playing 记录的 user 和 playlist_id（用于切歌后保留上下文）
                np_row = conn.execute(
                    f"SELECT user, playlist_id FROM {TABLE_MEDIA_NOW_PLAYING} WHERE entity_id = ?",
                    (entity_id,),
                ).fetchone()
                np_user = np_row[0] if np_row else ""
                np_playlist_id = np_row[1] if np_row else None
                return {"media_id": media_id, "media_type": next_track.get("media_type", "music"),
                        "title": next_track.get("title", ""), "next_idx": next_idx, "cur_idx": cur_idx,
                        "song_id": next_track.get("id"), "user": np_user, "playlist_id": np_playlist_id}
            finally:
                conn.close()
        try:
            result = await hass.async_add_executor_job(_query_and_update)
            if not result:
                return
            if result == "completed":
                return
            # 在事件循环线程中调用 HA 服务（异步）
            await hass.services.async_call(
                "media_player", "play_media",
                {"entity_id": entity_id, "media_content_id": result["media_id"],
                 "media_content_type": result["media_type"]},
            )
            # 同步更新 now_playing 表（后端切歌后记录新歌曲，保留原 user 和 playlist_id）
            if result.get("song_id"):
                _np_song_id = result["song_id"]
                _np_user = result.get("user", "")
                _np_playlist_id = result.get("playlist_id")
                def _update_now_playing():
                    import sqlite3 as _sql3
                    _now = __import__('datetime').datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    _conn = _sql3.connect(db_path)
                    try:
                        _conn.execute(
                            f"INSERT OR REPLACE INTO {TABLE_MEDIA_NOW_PLAYING} "
                            f"(entity_id, song_id, playlist_id, user, updated_at) "
                            f"VALUES (?, ?, ?, ?, ?)",
                            (entity_id, _np_song_id, _np_playlist_id, _np_user, _now),
                        )
                        _conn.commit()
                    finally:
                        _conn.close()
                await hass.async_add_executor_job(_update_now_playing)
            if _mq_logger:
                _mq_logger.info("[media_queue] 自动切歌 entity=%s idx=%d->%d title=%s song_id=%s",
                         entity_id, result["cur_idx"], result["next_idx"], result["title"], result.get("song_id"))
        except Exception:
            if _mq_logger:
                _mq_logger.exception("[media_queue] 切歌处理异常 entity=%s", entity_id)

    hass.bus.async_listen("state_changed", _handle_media_queue_event)
    if _mq_logger:
        _mq_logger.info("[media_queue] 后端列表播放监听已启动")

    # ── 方案一：启动时从 pending JSON 恢复丢失的关机事件 ──
    async def _recover_pending_on_startup(_now=None) -> None:
        """HA 启动后恢复 pending JSON 中未关闭的设备记录。"""
        storage_dir = os.path.dirname(db_path)
        json_path = _get_pending_json_path(storage_dir)

        # 阻塞文件读取走 executor
        data = await hass.async_add_executor_job(_load_pending_json, json_path)
        pending = data.get("pending", {})
        if not pending:
            return

        tz = _get_timezone(hass)
        local_now = _get_local_now(tz)
        now_str = local_now.strftime("%Y-%m-%d %H:%M:%S")
        last_shutdown_time = data.get("last_shutdown_time", "")

        # 计算停机时长（用 UTC 比较，与写入时一致）
        downtime_seconds = 0
        if last_shutdown_time:
            try:
                dt_shutdown = datetime.strptime(last_shutdown_time[:19], "%Y-%m-%d %H:%M:%S")
                downtime_seconds = (datetime.utcnow() - dt_shutdown).total_seconds()
            except Exception as exc:
                _LOGGER.debug("__init__.py:5921 忽略异常: %s", exc)

        local_logger = get_logger()
        if local_logger:
            local_logger.info(
                "[pending] 启动恢复开始 pending=%d last_shutdown=%s downtime=%.0fs",
                len(pending), last_shutdown_time or "N/A", downtime_seconds,
            )

        recovered = deleted = kept = 0
        for entity_id, info in list(pending.items()):
            record_id = info.get("record_id")
            if not record_id:
                continue

            state = hass.states.get(entity_id)
            is_on = state is not None and _is_on_state(entity_id, state.state)

            if is_on:
                # 设备仍然开机，保留记录和 JSON
                kept += 1
                continue

            # 设备已关机
            if downtime_seconds > 0 and downtime_seconds <= SHUTDOWN_THRESHOLD_SECONDS:
                # 停机 ≤30 分钟，用当前时间作为 off_time
                try:
                    await hass.async_add_executor_job(
                        _update_device_off_record, db_path, entity_id, now_str, None,
                        json_path,
                    )
                    recovered += 1
                except Exception as exc:
                    if local_logger:
                        local_logger.warning("[attr] 写入附加字段失败 entity_id=%s: %s", entity_id, exc)
            elif downtime_seconds > SHUTDOWN_THRESHOLD_SECONDS:
                # 停机 >30 分钟，删除数据库中该条未关闭记录
                def _delete_unclosed_record(_db_path=db_path, _rid=record_id) -> None:
                    conn = sqlite3.connect(_db_path)
                    try:
                        conn.execute(
                            f"DELETE FROM {TABLE_DEVICE_HISTORY} WHERE id = ?",
                            (_rid,),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                try:
                    await hass.async_add_executor_job(_delete_unclosed_record)
                    # 从 JSON 中移除（阻塞 I/O，走 executor）
                    await hass.async_add_executor_job(_pending_json_remove, json_path, entity_id)
                    deleted += 1
                except Exception as exc:
                    if local_logger:
                        local_logger.warning("[attr] 写入附加字段失败 entity_id=%s: %s", entity_id, exc)
            else:
                # downtime_seconds == 0（首次使用新代码，无 last_shutdown_time），
                # 用当前时间作为 off_time（保守处理，保留记录）
                try:
                    await hass.async_add_executor_job(
                        _update_device_off_record, db_path, entity_id, now_str, None,
                        json_path,
                    )
                    recovered += 1
                except Exception as exc:
                    if local_logger:
                        local_logger.warning("[attr] 写入附加字段失败 entity_id=%s: %s", entity_id, exc)

        if local_logger:
            local_logger.info(
                "[pending] 启动恢复完成 recovered=%d deleted=%d kept=%d",
                recovered, deleted, kept,
            )

    # 在 HA 完全启动后执行恢复
    hass.bus.async_listen_once("homeassistant_started", _recover_pending_on_startup)

    # 初始化受监控实体的白名单（必须在监听器注册之前，避免空窗期穿透）
    hass.data[DOMAIN]["monitored_entities"] = await hass.async_add_executor_job(
        _refresh_monitored_set_sync, db_path,
    )
    monitored_count = len(hass.data[DOMAIN]["monitored_entities"])
    _LOGGER.warning("[HDS] 受监控实体白名单已加载 count=%d", monitored_count)
    if local_logger:
        await hass.async_add_executor_job(
            local_logger.info,
            "[sys] 受监控实体白名单已加载 count=%d entities=%s",
            monitored_count, sorted(hass.data[DOMAIN]["monitored_entities"]),
        )

    # 小爱对话：单独维护实体集合，供 _async_state_changed 快速识别（不进 entity_configs 表）
    from .xiaoai import get_monitored_entities as _xiaoai_get_monitored
    hass.data[DOMAIN]["xiaoai_entities"] = await hass.async_add_executor_job(
        _xiaoai_get_monitored, db_path,
    )

    # 打印机：单独维护 {entity_id: {printer_id, type}} 映射，供 _async_state_changed 快速识别
    from .printer import get_printer_entities as _printer_get_entities
    hass.data[DOMAIN]["printer_entities"] = await hass.async_add_executor_job(
        _printer_get_entities, db_path,
    )

    # 设备类：监听 state_changed 事件（仅处理用户配置过的实体）
    async def _internal_state_listener(event: Event) -> None:
        entity_id = event.data.get("entity_id")
        monitored = hass.data.get(DOMAIN, {}).get("monitored_entities")
        if monitored is not None and entity_id and entity_id not in monitored:
            return  # 不在监控白名单中，跳过
        try:
            await _async_state_changed(hass, db_path, event)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[device] 状态回调异常")

    cancel_bus = hass.bus.async_listen("state_changed", _internal_state_listener)
    hass.data[DOMAIN]["cancel_bus_listener"] = cancel_bus

    # HA 原生自动化归因：把 automation_triggered 的 context.id 登记为来源。
    # 自动化动作（含 delay 后的动作）产生的 state_changed 携带同一 context，
    # 写 device_history 时由 _stamp_device_source 反查，标成 ha_automation。
    @callback
    def _automation_triggered_listener(event: Event) -> None:
        try:
            ctx = getattr(event, "context", None)
            if ctx is None:
                return
            auto_eid = (event.data.get("entity_id") or "").strip()
            if not auto_eid:
                return
            auto_name = (
                event.data.get("name")
                or event.data.get("friendly_name")
                or auto_eid
            )
            _source_registry.register_context(
                getattr(ctx, "id", ""),
                SOURCE_TYPE_HA_AUTOMATION,
                auto_eid,
                auto_name,
                getattr(ctx, "parent_id", "") or "",
            )
        except Exception as exc:
            _LOGGER.debug("__init__.py:automation_triggered 忽略异常: %s", exc)

    cancel_auto_bus = hass.bus.async_listen("automation_triggered", _automation_triggered_listener)
    hass.data[DOMAIN]["cancel_auto_trigger_listener"] = cancel_auto_bus

    # 脚本 / 嵌套动作：把子 context 指回父 context，便于沿 parent_id 上溯找到自动化
    @callback
    def _script_started_listener(event: Event) -> None:
        try:
            ctx = getattr(event, "context", None)
            if ctx is None:
                return
            _source_registry.register_context_parent(
                getattr(ctx, "id", ""), getattr(ctx, "parent_id", "") or ""
            )
        except Exception as exc:
            _LOGGER.debug("__init__.py:script_started 忽略异常: %s", exc)

    cancel_script_bus = hass.bus.async_listen("script_started", _script_started_listener)
    hass.data[DOMAIN]["cancel_script_started_listener"] = cancel_script_bus

    # 扫地机器人：监听 state_changed 事件（坐标变化时触发多实体快照采集）
    async def _vacuum_state_listener(event: Event) -> None:
        entity_id = event.data.get("entity_id")
        monitored = hass.data.get(DOMAIN, {}).get("monitored_entities")
        if monitored is not None and entity_id and entity_id not in monitored:
            return  # 不在监控白名单中，跳过
        try:
            await _async_vacuum_state_changed(hass, db_path, event)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[vacuum] 状态回调异常")

    cancel_vacuum_bus = hass.bus.async_listen("state_changed", _vacuum_state_listener)
    hass.data[DOMAIN]["cancel_vacuum_listener"] = cancel_vacuum_bus

    # 传感器类：整秒轮询（second=0 对齐分钟边界，确保 round_minute 整分钟采集精确）
    async def _env_poll_callback(now=None) -> None:
        try:
            await _async_env_poll(hass, db_path, now)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[env] 环境轮询异常")

    cancel_poll = async_track_time_change(
        hass, _env_poll_callback, second=0,
    )
    hass.data[DOMAIN]["cancel_env_poll"] = cancel_poll

    # 属性类：整秒轮询（second=0 对齐分钟边界，确保 round_minute 整分钟采集精确）
    # 总开关：系统配置 → 属性提取（默认开）；停用后只跳过自动采集，手动触发仍可用
    try:
        from .app_settings import get_value as _get_setting
        hass.data[DOMAIN]["attr_enabled"] = (
            await hass.async_add_executor_job(_get_setting, db_path, "attr_enabled", "1")
        ) != "0"
    except Exception:  # noqa: BLE001
        hass.data[DOMAIN]["attr_enabled"] = True

    async def _attr_poll_callback(now=None) -> None:
        try:
            await _async_attr_poll(hass, db_path, now)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[attr] 属性轮询异常")

    cancel_attr_poll = async_track_time_change(
        hass, _attr_poll_callback, second=0,
    )
    hass.data[DOMAIN]["cancel_attr_poll"] = cancel_attr_poll

    # now_kwh：每分钟更新一次配置了 power_entity 的设备的当前值
    async def _device_kwh_callback(now=None) -> None:
        try:
            await _async_device_now_kwh_poll(hass, db_path, now)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[device_kwh] now_kwh 轮询异常")

    cancel_device_kwh = async_track_time_change(
        hass, _device_kwh_callback, second=0,
    )
    hass.data[DOMAIN]["cancel_device_kwh"] = cancel_device_kwh

    # 午夜拆分：每天 00:00 执行
    async def _midnight_split_callback(now=None) -> None:
        try:
            await _async_midnight_split(hass, db_path)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[midnight] 午夜拆分异常")

    cancel_midnight = async_track_time_change(
        hass, _midnight_split_callback, hour=0, minute=0, second=0,
    )
    hass.data[DOMAIN]["cancel_midnight_split"] = cancel_midnight

    # 定时修正扫描：每 10 分钟检测今日数据中同一设备的多条未关闭记录并修正
    async def _correction_scan_callback(now=None) -> None:
        try:
            await _async_correct_periodic_scan(hass, db_path)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[correction] 定时修正扫描异常")

    cancel_correction = async_track_time_interval(
        hass, _correction_scan_callback, timedelta(minutes=10),
    )
    hass.data[DOMAIN]["cancel_correction_scan"] = cancel_correction

    # 文件源：每 5 秒检查 mtime
    async def _file_source_callback(now=None) -> None:
        try:
            await _async_file_source_poll(hass, db_path)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[filesrc] 文件源轮询异常")

    # 重启时重置文件源的 last_mtime，强制首次刷新实体状态
    def _reset_file_mtimes():
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            conn.execute(f"UPDATE {TABLE_FILE_SOURCE_CONFIGS} SET last_mtime = 0 WHERE enabled = 1")
            conn.commit()
        finally:
            conn.close()
    await hass.async_add_executor_job(_reset_file_mtimes)

    # 立即触发首次文件源 / API 源刷新
    async def _bridge_startup_callback(now=None):
        await _async_file_source_poll(hass, db_path)
        await _async_api_source_poll(hass, db_path)
    hass.async_create_task(_bridge_startup_callback())

    cancel_file_src = async_track_time_interval(
        hass, _file_source_callback, timedelta(seconds=5),
    )
    hass.data[DOMAIN]["cancel_file_src"] = cancel_file_src

    # API 源：每 10 秒调度一次（各 API 按自己的 interval 运行）
    async def _api_source_callback(now=None) -> None:
        try:
            await _async_api_source_poll(hass, db_path)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[apisrc] API 源轮询异常")

    cancel_api_src = async_track_time_interval(
        hass, _api_source_callback, timedelta(seconds=10),
    )
    hass.data[DOMAIN]["cancel_api_src"] = cancel_api_src

    # 整库备份：每 10 分钟检查一次是否到期（改计划无需重注册；HA 中途重启也能补上当天备份）
    from .backup import TICK_MINUTES as _backup_tick_minutes

    async def _backup_tick_callback(now=None) -> None:
        try:
            from .backup import async_maybe_scheduled_backup
            await async_maybe_scheduled_backup(hass, db_path, hass.config.config_dir)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[backup] 定时备份检查异常")

    cancel_backup_tick = async_track_time_interval(
        hass, _backup_tick_callback, timedelta(minutes=_backup_tick_minutes),
    )
    hass.data[DOMAIN]["cancel_backup_tick"] = cancel_backup_tick

    _LOGGER.warning("[HDS] 监听已注册（白名单+环境轮询+属性轮询+文件源+API源+午夜拆分+整库备份）")

    if local_logger:
        await hass.async_add_executor_job(
            local_logger.info,
            "[sys] 监听已注册 功能=白名单过滤+环境轮询+午夜拆分 "
            "db_path=%s log_dir=%s domain=%s",
            db_path, log_dir, DOMAIN,
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # 启动时恢复已持久化的虚拟设备（后台任务，不阻塞启动）
    async def _restore_virtual_devices():
        from .virtual_devices import VirtualDeviceManager
        vm = VirtualDeviceManager(hass, entry.entry_id)
        saved = await hass.async_add_executor_job(vm.load_from_db)
        if saved:
            _LOGGER.info("[virtual] 正在恢复 %d 个虚拟设备...", len(saved))
            for cfg in saved:
                try:
                    vm.create_device(cfg)
                except Exception:
                    _LOGGER.exception("[virtual] 恢复设备失败 %s", cfg.get("entity_id"))
            _LOGGER.info("[virtual] 已恢复 %d 个虚拟设备", len(saved))
    hass.async_create_background_task(_restore_virtual_devices(), "restore_virtual_devices")

    # 启动时恢复已持久化的辅助元素（后台任务，不阻塞启动）
    async def _restore_helper_entities():
        from .helper_entities import HelperManager
        hm = HelperManager(hass, entry.entry_id)
        saved = await hass.async_add_executor_job(hm.load_from_db)
        if saved:
            _LOGGER.info("[helper] 正在恢复 %d 个辅助元素...", len(saved))
            for cfg in saved:
                try:
                    hm.create_helper(cfg)
                except Exception:
                    _LOGGER.exception("[helper] 恢复辅助元素失败 %s", cfg.get("entity_id"))
            _LOGGER.info("[helper] 已恢复 %d 个辅助元素", len(saved))
    hass.async_create_background_task(_restore_helper_entities(), "restore_helper_entities")

    # 启动功率→用电计量（后台：恢复登记实体 + 30s 采样积分）
    from .power_energy import PowerEnergyManager
    power_manager = PowerEnergyManager(hass, entry.entry_id)
    hass.data[DOMAIN]["power_energy_manager"] = power_manager

    async def _start_power_energy():
        await asyncio.sleep(2)  # 等平台全部就绪
        try:
            await power_manager.async_start()
        except Exception:
            _LOGGER.exception("[power] 用电计量启动失败")
    hass.async_create_background_task(_start_power_energy(), "start_power_energy")

    # 启动日积月累（后台：恢复配置实体 + 启动状态监听 + 零点拆段）
    from .daily_stats import async_setup_daily_stats

    async def _start_daily_stats():
        await asyncio.sleep(3)  # 等平台全部就绪（async_add_sensor 已就位）
        try:
            await async_setup_daily_stats(hass, db_path)
        except Exception:
            _LOGGER.exception("[daily_stats] 日积月累启动失败")
    hass.async_create_background_task(_start_daily_stats(), "start_daily_stats")

    # 启动个人健康（后台：恢复用户实体 + 5 分钟兜底刷新）
    from .health import async_start as _health_async_start
    hass.async_create_background_task(
        _health_async_start(hass, db_path), "start_personal_health"
    )

    # 启动设备桥接（延迟后台，不阻塞 HA 启动）
    from .bridge import BridgeManager
    bridge_manager = BridgeManager(hass, db_path, entry.entry_id)
    hass.data[DOMAIN]["bridge_manager"] = bridge_manager

    async def _delayed_bridge_start():
        await asyncio.sleep(3)  # 等 HA 完全启动后再连接
        await bridge_manager.start_all()

    hass.async_create_background_task(_delayed_bridge_start(), "bridge_start")

    if local_logger:
        await hass.async_add_executor_job(
            local_logger.info, "[sys] 设备桥接已启动",
        )

    # ── 主设备「访问」链接 → 管理页面（db_viewer） ──
    #    写在设备注册表的 configuration_url 上，设备页右上角即出现「访问」按钮，
    #    点击直达管理页面（同网段 + 登录保护逻辑不变）。
    #    放在各实体平台注册完毕之后：实体侧 DeviceInfo 不带 configuration_url，
    #    此处是本次 setup 的最后一笔写入，不会被它们覆盖。
    async_set_manager_link(hass, entry.entry_id)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # 停止设备桥接
    bridge_manager = hass.data.get(DOMAIN, {}).get("bridge_manager")
    if bridge_manager:
        await bridge_manager.stop_all()

    # 停止简单自动化调度器
    automation_manager = hass.data.get(DOMAIN, {}).get("automation_manager")
    if automation_manager:
        automation_manager.stop()

    # 停止通知中心（取消每日清理定时器）
    notification_manager = hass.data.get(DOMAIN, {}).get("notification_manager")
    if notification_manager:
        try:
            await notification_manager.stop()
        except Exception:
            _LOGGER.exception("[HDS] 通知中心停止异常")

    # 停止定时精灵（取消句柄 + 强制落盘）
    timer_coordinator = hass.data.get(DOMAIN, {}).get("timer_elves")
    if timer_coordinator:
        try:
            await timer_coordinator.async_unload()
        except Exception:
            _LOGGER.exception("[HDS] 定时精灵停止异常")

    # 停止用户操作记录收件箱后台搬运（残留数据已落盘 JSON，下次启动自动补迁）
    action_inbox = hass.data.get(DOMAIN, {}).get("action_log_inbox")
    if action_inbox:
        try:
            await action_inbox.stop()
        except Exception:
            _LOGGER.exception("[action_log] 收件箱停止异常")

    # 停止功率→用电计量（落盘后取消采样）
    power_manager = hass.data.get(DOMAIN, {}).get("power_energy_manager")
    if power_manager:
        try:
            await power_manager.async_stop()
        except Exception:
            _LOGGER.exception("[power] 用电计量停止异常")

    # 停止日积月累（取消状态监听 + 零点定时器；会话行已在事件发生时落库）
    daily_stats_manager = hass.data.get(DOMAIN, {}).get("daily_stats_manager")
    if daily_stats_manager:
        try:
            await daily_stats_manager.async_stop()
        except Exception:
            _LOGGER.exception("[daily_stats] 日积月累停止异常")

    entity_group_manager = hass.data.get(DOMAIN, {}).get("entity_group_manager")
    if entity_group_manager is not None:
        try:
            entity_group_manager.async_shutdown()
        except Exception:
            _LOGGER.debug("[entity_group] 管理器停止异常", exc_info=True)

    _source_registry.clear()
    for key in ("cancel_bus_listener", "cancel_auto_trigger_listener", "cancel_script_started_listener", "cancel_env_poll", "cancel_attr_poll", "cancel_file_src", "cancel_api_src", "cancel_midnight_split", "cancel_correction_scan", "cancel_daily_summary", "cancel_backup_tick"):
        cancel = hass.data.get(DOMAIN, {}).get(key)
        if cancel:
            cancel()

    # 停止个人健康（移除动态实体/设备，取消 dispatcher）
    try:
        from .health import async_unload as _health_async_unload
        await _health_async_unload(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.exception("[ph] 个人健康停止异常")

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.pop(DOMAIN, None)

    local_logger = get_logger()
    if local_logger:
        # 写日志本身是非阻塞的（QueueHandler），这里用 executor 只是沿袭旧写法
        await hass.async_add_executor_job(
            local_logger.info, "[sys] ha_data_store 已卸载",
        )

    # 最后再停本地日志的后台线程（QueueListener）：
    #   必须放在所有 stop 之后，否则上面那些 "xx 停止异常" 的日志会丢；
    #   listener.stop() 会先把队列里剩余的记录 flush 掉再退线程。
    try:
        from .logger import close_local_logger
        await hass.async_add_executor_job(close_local_logger)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("[HDS] 本地日志线程停止异常", exc_info=True)
    return unload_ok
