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
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, Event, callback
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.event import async_track_time_interval, async_track_time_change
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

# 控制来源登记队列（纯内存旁路；记录"这次变化是自动化/定时器干的"）
from .core.utils import source_registry as _source_registry
from .features.info_center.info_center import DeviceEventsView, InfoCenterSettingsView, schedule_event
from .features.monitoring import _refresh_monitored_set_sync
from .core.utils.time_utils import (
    _get_local_now, _get_local_now_str, _utc_to_local_str, _get_timezone,
)
from .features.entity_config.service import _get_entity_domain, _get_entity_info, _load_all_entity_info
from .features.export_entity.collector import _async_export_entity
from .features.file_source.collector import _async_file_source_poll
from .features.api_source.collector import _async_api_source_poll
from .features.vacuum.collector import (
    _async_vacuum_state_changed,
)
from .features.device.collector import (
    _append_state_attr_to_record,
    _apply_source_values,
    _async_correct_periodic_scan,
    _async_correct_unclosed,
    _async_device_now_kwh_poll,
    _async_midnight_split,
    _extract_climate_state_attr,
    _extract_power_reading,
    _get_pending_json_path,
    _insert_device_change_record,
    _insert_device_on_record,
    _is_off_state,
    _is_on_state,
    _load_pending_json,
    _pending_json_remove,
    _update_device_off_record,
)
from .features.environment.collector import (
    _async_env_poll,
)
from .core.utils.entity_bridge import (
    _extract_nested_value,
    _set_bridge_entity_sync,
)
from .features.attribute.collector import (
    _async_attr_event,
    _async_attr_poll,
    _ensure_all_comm_tables,
)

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
    DEFAULT_PERSON_KEY,
    VALID_METRICS,
    METRIC_SENSOR,
    get_env_table_name,
    get_attr_table_name,
    ATTR_TABLE_PREFIX,
    DEFAULT_TIMEZONE,
    PENDING_JSON_FILENAME,
    SHUTDOWN_THRESHOLD_SECONDS,
)
from .core.utils.logger import get_logger
from .core.utils.db_index import ensure_time_index, ensure_open_rows_index, ensure_entity_key_index
from .core.utils.db_util import open_db, retry_on_locked

_LOGGER = logging.getLogger(__name__)

# 卸载/HA 停止时需要撤销的定时器与事件监听句柄（存于 hass.data[DOMAIN]）
_HDS_TIMER_CANCEL_KEYS = (
    "cancel_bus_listener", "cancel_auto_trigger_listener",
    "cancel_script_started_listener", "cancel_vacuum_listener",
    "cancel_media_queue_listener", "cancel_env_poll", "cancel_attr_poll",
    "cancel_device_kwh", "cancel_file_src", "cancel_api_src",
    "cancel_helper_net_poll", "cancel_midnight_split",
    "cancel_correction_scan", "cancel_daily_summary", "cancel_backup_tick",
)


def _hds_is_stopping(hass: HomeAssistant) -> bool:
    """集成正在卸载/HA 正在停止：此时不再发起新的 executor/网络任务，避免
    \"Executor shutdown has been called\" 等关机噪音错误。"""
    try:
        if getattr(hass, "is_stopping", False):
            return True
        return bool(hass.data.get(DOMAIN, {}).get("_hds_stopping", False))
    except Exception:  # noqa: BLE001
        return False

PLATFORMS: list[str] = [
    "switch", "sensor", "button",
    "light", "climate", "cover", "fan", "lock",
    "number", "select", "binary_sensor", "vacuum",
    "media_player", "text", "date", "camera", "device_tracker",
]


# =========================================================================== #
#  时区辅助函数                                                                   #
# =========================================================================== #







# =========================================================================== #
#  设备类实体的"开/关"状态判定规则                                               #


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
    conn = open_db(db_path, timeout=30)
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
    conn = open_db(db_path, timeout=30)
    local_logger = get_logger()
    _t0 = time.time()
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
                collect_time     TEXT NOT NULL DEFAULT '',
                collect_weekdays TEXT NOT NULL DEFAULT '',
                collect_on_start INTEGER NOT NULL DEFAULT 0,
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
                off_source_name TEXT NOT NULL DEFAULT '',
                -- 实体值快照：设备配置勾选「记录实体值」时，把该次状态变化时的
                -- 实体 state 原样记下来（如 on / off / 22.5 / idle）。
                -- on/off 分两列（与 on_power/off_power、on_time/off_time 同风格），
                -- 一条记录能同时看到「开机时是什么值」和「关机时是什么值」。
                on_entity_state  TEXT NOT NULL DEFAULT '',
                off_entity_state TEXT NOT NULL DEFAULT '',
                -- 设备类型（大 / 小）：code 对应 device_types 表；空串 = 未分类
                device_type      TEXT NOT NULL DEFAULT '',
                device_subtype   TEXT NOT NULL DEFAULT '',
                device_icon      TEXT NOT NULL DEFAULT ''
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
        # 实体值快照双列：设备配置勾选「记录实体值」时写入该次状态变化的 state
        # （on/off 分列，与 on_power/off_power 同风格；旧的单列 entity_state 已废弃）
        for _es_col in ("on_entity_state", "off_entity_state"):
            if _es_col not in existing_cols:
                conn.execute(
                    f"ALTER TABLE {TABLE_DEVICE_HISTORY} "
                    f"ADD COLUMN {_es_col} TEXT NOT NULL DEFAULT ''"
                )
        for _dt_col in ("device_type", "device_subtype", "device_icon"):
            if _dt_col not in existing_cols:
                conn.execute(
                    f"ALTER TABLE {TABLE_DEVICE_HISTORY} "
                    f"ADD COLUMN {_dt_col} TEXT NOT NULL DEFAULT ''"
                )
        if "entity_state" in existing_cols:
            # 早期版本用过单列 entity_state（关机时覆盖开机值）→ 拆成双列后废弃
            try:
                conn.execute(
                    f"UPDATE {TABLE_DEVICE_HISTORY} SET "
                    f"on_entity_state = COALESCE(NULLIF(on_entity_state,''), entity_state)"
                )
                conn.execute(f"ALTER TABLE {TABLE_DEVICE_HISTORY} DROP COLUMN entity_state")
                _LOGGER.info("已把 %s.entity_state（单列）升级为 on/off 双列", TABLE_DEVICE_HISTORY)
            except sqlite3.Error as exc:
                _LOGGER.debug("entity_state 旧列清理失败（忽略）: %s", exc)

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
                icon           TEXT NOT NULL DEFAULT '',
                unit           TEXT NOT NULL DEFAULT '',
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
                params_json    TEXT NOT NULL DEFAULT '',
                body_json      TEXT NOT NULL DEFAULT '',
                body_type      TEXT NOT NULL DEFAULT 'json',
                icon           TEXT NOT NULL DEFAULT '',
                unit           TEXT NOT NULL DEFAULT '',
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
            from .core.api_base import ensure_security_storage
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
        from .features.footprint.footprint import ensure_footprint_tables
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
        from .features.health import ensure_tables as _ensure_health_tables
        _ensure_health_tables(conn)
        # 22) 通讯/账单日汇总表 + 个人账单独立采集配置表
        from .features.daily_agg.daily_agg import ensure_daily_tables as _ensure_daily_tables
        _ensure_daily_tables(conn)
        from .features.bill_hub import ensure_tables as _ensure_billhub_tables
        _ensure_billhub_tables(conn)
        # 22.5) 事件存储独立模块（实体状态变化事件流）
        from .features.event_store import ensure_tables as _ensure_event_store_tables
        _ensure_event_store_tables(conn)
        # 23) 设备类 UI 表单扩展列（兼容旧批量配置）
        from .features.device.device_ui_config import ensure_device_ui_cols
        ensure_device_ui_cols(conn)
        # 23.1) 设备类型字典（大/小类型）建表 + 内置种子 + 中文值迁移
        from .features.device.device_types import (
            ensure_device_type_columns,
            ensure_device_types,
            migrate_legacy_codes_to_names,
        )
        ensure_device_types(conn)
        ensure_device_type_columns(conn)
        migrate_legacy_codes_to_names(conn)
        conn.commit()
        if local_logger:
            local_logger.info("[db] 数据库初始化完成 path=%s cost=%.2fs",
                              db_path, time.time() - _t0)
            # 启动快照：把当前生效的两份信任目录写进本地日志，开机即可核对
            try:
                from .core.api_base import get_custom_fs_roots, get_notification_asset_dirs
                _fs_roots = get_custom_fs_roots(db_path)
                _nc_dirs = get_notification_asset_dirs(db_path)
                _nc_txt = "，".join(
                    "{} ({})".format(d.get("dir"), "/".join(d.get("exts") or []) or "不限后缀")
                    for d in _nc_dirs) or "无"
                local_logger.info(
                    "[config] 启动配置快照：允许的文件根目录=[%s]；通知附件信任目录=[%s]",
                    "，".join(_fs_roots) or "无", _nc_txt)
            except Exception:  # noqa: BLE001
                pass
        _LOGGER.warning("[HDS] 数据库初始化完成: %s", db_path)
    finally:
        conn.close()


# 旧数据一次性整理的完成标记（存 api_settings）：日表回填 + 毫秒时间截断只执行一次
_LEGACY_MAINTENANCE_KEY = "legacy_maintenance_done"


def _legacy_maintenance_pending(conn: sqlite3.Connection) -> bool:
    """旧数据一次性整理是否尚未完成（首次为 True；标记缺失 / 读取失败都视为未完成）。"""
    try:
        row = conn.execute(
            f"SELECT svalue FROM {TABLE_API_SETTINGS} WHERE skey=?", (_LEGACY_MAINTENANCE_KEY,)
        ).fetchone()
        return not (row and str(row[0] or "") == "1")
    except sqlite3.Error:
        return True


def _mark_legacy_maintenance_done(conn: sqlite3.Connection) -> None:
    """记录整理已完成；写入失败不抛错，下次启动会重做一遍。"""
    try:
        conn.execute(
            f"INSERT OR REPLACE INTO {TABLE_API_SETTINGS} (skey, svalue) VALUES (?, '1')",
            (_LEGACY_MAINTENANCE_KEY,),
        )
        conn.commit()
    except sqlite3.Error as exc:
        _LOGGER.debug("[HDS] 写入旧数据整理完成标记失败（下次启动会重做）: %s", exc)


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
                "collect_time TEXT NOT NULL DEFAULT ''",
                "collect_weekdays TEXT NOT NULL DEFAULT ''",
                "collect_on_start INTEGER NOT NULL DEFAULT 0",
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
                          "collect_time", "collect_weekdays", "collect_on_start",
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
            # 每日指定时间采集（collect_mode=daily）
            ("collect_time", "TEXT NOT NULL DEFAULT ''"),
            ("collect_weekdays", "TEXT NOT NULL DEFAULT ''"),
            ("collect_on_start", "INTEGER NOT NULL DEFAULT 0"),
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
                for col, dtype in ("device_id", "TEXT NOT NULL DEFAULT ''"), ("name", "TEXT NOT NULL DEFAULT ''"), ("icon", "TEXT NOT NULL DEFAULT ''"), ("unit", "TEXT NOT NULL DEFAULT ''"):
                    if col not in tbl_columns:
                        conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {dtype}")
                conn.commit()
            except Exception as exc:
                _LOGGER.debug("__init__.py:1233 忽略异常: %s", exc)

        # api_source 表：补充请求参数 / 请求体 / 请求体格式列
        try:
            as_columns = [row[1] for row in conn.execute(f"PRAGMA table_info({TABLE_API_SOURCE_CONFIGS})")]
            for col, dtype in (
                ("params_json", "TEXT NOT NULL DEFAULT ''"),
                ("body_json", "TEXT NOT NULL DEFAULT ''"),
                ("body_type", "TEXT NOT NULL DEFAULT 'json'"),
            ):
                if col not in as_columns:
                    conn.execute(f"ALTER TABLE {TABLE_API_SOURCE_CONFIGS} ADD COLUMN {col} {dtype}")
            conn.commit()
        except Exception as exc:
            _LOGGER.debug("__init__.py: api_source 补充请求参数列失败: %s", exc)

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
        # 旧数据的一次性整理（下面的日表回填 + 末尾的毫秒时间截断）：WHERE 按 LENGTH 过滤
        # 走不了索引，等于每次启动全表扫描 device_history 等表；现有写入路径不会再产生
        # 这类旧数据，所以只在做完第一次后于 api_settings 记完成标记，之后的启动直接跳过。
        legacy_pending = _legacy_maintenance_pending(conn)
        legacy_ok = True
        # 回填：日表历史行的 daily_entity_id 为空时，从配置表补齐
        if legacy_pending:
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
                legacy_ok = False
                _LOGGER.warning("[HDS] power_energy_daily 回填 daily_entity_id 失败（下次启动重试）: %s", e)
        # 17) 指标目录（元数据 + 通用指标引擎）
        #     内置指标在此 seed（INSERT OR IGNORE，不覆盖用户改动）。注：attr_* 类型的指标
        #     需对应数据表已创建才会生成，新建属性类型后可在 db_viewer「指标管理」点
        #     「同步内置指标」补齐。
        try:
            from .features.metrics.metrics import METRICS_CATALOG_SCHEMA_SQL, sync_builtin_metrics
            conn.execute(METRICS_CATALOG_SCHEMA_SQL)
            added = sync_builtin_metrics(conn)
            if added:
                _LOGGER.info("[HDS] %s 已同步内置指标 %d 条", TABLE_METRICS_CATALOG, added)
        except Exception as exc:
            _LOGGER.warning("[HDS] 指标目录初始化失败（不影响主流程）: %s", exc)
        # 18) 通讯录（号码 → 姓名）：用户自行导入，供通讯记录回填 party_name
        #     与归属地/坐标不同，姓名无法从任何内置库推出，只能用户提供。
        try:
            from .features.comm import comm_contacts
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

        # ── 数据清理：截断 on_time / off_time 中的毫秒后缀 ──（同属上面的一次性整理）
        local_logger = get_logger()
        if legacy_pending:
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
                legacy_ok = False
                _LOGGER.debug("__init__.py:1535 忽略异常: %s", exc)

        # ── 健康记录：截断 date_time 中的毫秒后缀 ──
        if legacy_pending:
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
                legacy_ok = False
                _LOGGER.debug("__init__.py:1551 忽略异常: %s", exc)
        if legacy_pending and legacy_ok:
            _mark_legacy_maintenance_done(conn)
            if local_logger:
                local_logger.info("[db] 旧数据一次性整理已完成，后续启动不再全表扫描")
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




# =========================================================================== #
#  设备类：控制来源（on/off_source_*）盖章                                        #


# =========================================================================== #
#  传感器类：写入一条记录（单指标）                                                 #
# =========================================================================== #



# =========================================================================== #
#  实体导出：将 HA 实体状态写入 JSON 文件                                          #
# =========================================================================== #


# =========================================================================== #
#  文件源：JSON 文件 → HA 实体                                                   #
# =========================================================================== #


# =========================================================================== #
#  API 源：网络 API → HA 实体                                                    #
# =========================================================================== #


# =========================================================================== #
async def _async_state_changed(hass: HomeAssistant, db_path: str, event: Event) -> None:
    if _hds_is_stopping(hass):
        return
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
        from .features.xiaoai import async_handle_state_changed as _xiaoai_handle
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
            from .features.printer import handle_state_changed_sync as _printer_handle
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

    info_cache = hass.data.get(DOMAIN, {}).get("entity_info_cache")
    if isinstance(info_cache, dict):
        # 热路径：直接读内存缓存（配置变更时由 refresh_monitored 整体重建）
        info = info_cache.get(entity_id)
    else:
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
    power_live_entity = info.get("power_live_entity", "")
    state_attr_path = info.get("state_attr_path", "")
    state_change_mode = int(info.get("state_change_mode", 0) or 0)
    # 勾选「记录实体值」→ 把该次状态变化时的实体 state 记进 device_history.entity_state
    record_entity_state = int(info.get("record_entity_state", 0) or 0)
    # 三个记录字段各自的来源实体与延迟（留空 = 取设备自己；三组互相独立）
    def _src(key: str) -> str:
        return str(info.get(key, "") or "").strip()

    def _delay(key: str) -> int:
        try:
            return max(0, min(3600, int(info.get(key, 0) or 0)))
        except (TypeError, ValueError):
            return 0

    attr_src_entity = _src("state_attr_source_entity")
    attr_delay_sec = _delay("state_attr_delay_sec")
    on_src_entity = _src("on_state_source_entity")
    on_delay_sec = _delay("on_state_delay_sec")
    off_src_entity = _src("off_state_source_entity")
    off_delay_sec = _delay("off_state_delay_sec")
    room = info.get("room", "")
    device_type = str(info.get("device_type", "") or "")
    device_subtype = str(info.get("device_subtype", "") or "")
    device_icon = str(info.get("device_icon", "") or "")
    tz = _get_timezone(hass)
    # ★ 时间权威源统一为实体 last_changed（与前端 user_actions.ts 同源）：
    #   避免事件处理延迟（_get_entity_info executor 查询等）导致 on/off 时间比
    #   真实状态变化晚 1-2 秒，从而与 user_actions.ts_text 秒级精确匹配失败。
    _lc = getattr(new_state, "last_changed", None)
    now_str = _utc_to_local_str(_lc, tz) if _lc else _get_local_now_str(tz)
    new_state_val = new_state.state

    local_logger = get_logger()
    if local_logger:
        # 每次状态变化都记录，量很大：降为 DEBUG（默认不落盘），需要排查再开
        local_logger.debug(
            "[device] 状态变化 entity_id=%s old_state=%s new_state=%s "
            "power_entity=%s name=%s room=%s category=device",
            entity_id, old_state.state if old_state else "N/A", new_state_val,
            power_entity or "N/A", name or "N/A", room or "N/A",
        )

    # 读取电量值：优先 power_live_entity（实时功率），再 power_entity（累计用电量），
    # 最后回退设备自身属性；power_rating 为固定功率由定时统计使用
    def _get_power_value() -> float | None:
        for eid in (power_live_entity, power_entity):
            if not eid:
                continue
            p_state = hass.states.get(eid)
            if p_state and p_state.state not in ("unavailable", "unknown", None):
                try:
                    return round(float(p_state.state), 2)
                except (ValueError, TypeError) as exc:
                    _LOGGER.debug("__init__.py:4732 忽略异常: %s", exc)
        return _extract_power_reading(new_state)

    # 按 state_attr_path 提取此刻属性快照（写入 device_history.state_attr）
    def _get_state_attr() -> str:
        # 属性快照配了自己的来源实体 → 同步阶段不写（路径指的是来源实体的属性名，
        # 在设备自己身上取不到），统一交给延迟回填。
        if attr_src_entity:
            return ""
        if state_attr_path:
            from .features.device.device_ui_config import extract_attr_path
            # 传 state 进去 → 路径为 $state/state 时能取到顶层状态值
            snap = extract_attr_path(dict(new_state.attributes or {}), state_attr_path,
                                    str(new_state_val))
            if snap:
                return snap
        return ""

    # 延迟回填：来源实体在设备开关瞬间可能还没更新 → 延迟 N 秒再取值
    def _schedule_source_fill(record_id: int, state_col: str, want_state: bool,
                             src_entity: str, delay_sec: int) -> None:
        if not src_entity:
            return

        async def _fill_async() -> None:
            # 回填写库放 executor，避免在事件循环里直接 sqlite3.connect/UPDATE
            try:
                await hass.async_add_executor_job(
                    _apply_source_values, hass, db_path, record_id,
                    src_entity, state_attr_path, state_col, want_state,
                )
            except Exception:
                lg = get_logger()
                if lg:
                    lg.exception("[device] 来源字段回填异常 record_id=%s", record_id)

        if delay_sec <= 0:
            hass.async_create_task(_fill_async())
            return
        from homeassistant.helpers.event import async_call_later

        @callback
        def _do_fill(_now) -> None:
            hass.async_create_task(_fill_async())

        async_call_later(hass, delay_sec, _do_fill)

    is_on = _is_on_state(entity_id, new_state_val, info)
    is_off = _is_off_state(entity_id, new_state_val, info)

    # ★ 状态变化即一次开关：on_time = off_time = 同一时刻，写一条完整会话
    if state_change_mode and old_state is not None and old_state.state != new_state_val:
        from .features.device.device_ui_config import extract_attr_path
        snap = _get_state_attr()
        _sa = f"[{snap}]" if snap else ""
        _pw = _get_power_value()
        try:
            _chg_id = await hass.async_add_executor_job(
                _insert_device_change_record, db_path, entity_id, name,
                now_str, _pw, room, _sa,
                (str(new_state_val) if record_entity_state else ""),
                device_type, device_subtype, device_icon,
            )
            # 来源实体延迟回填：on/off 两列各用自己的来源，属性快照用 attr 组
            if _chg_id:
                _schedule_source_fill(_chg_id, "on_entity_state", bool(record_entity_state),
                                     on_src_entity, on_delay_sec)
                _schedule_source_fill(_chg_id, "off_entity_state", bool(record_entity_state),
                                     off_src_entity, off_delay_sec)
                _schedule_source_fill(_chg_id, "", False,
                                     attr_src_entity, attr_delay_sec)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[device] 写入状态变化记录异常 entity_id=%s", entity_id)
        return

    # pending JSON 路径
    storage_dir = os.path.dirname(db_path)
    pending_json_path = _get_pending_json_path(storage_dir)

    if is_on:
        # ★ 如果旧状态也是 on，说明只是模式/温度/速度等属性变化（非真正开机）
        if old_state and _is_on_state(entity_id, old_state.state, info):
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

        # 预检测：一次查出该实体全部未关闭记录（同时覆盖「今日待修正」与「跨日遗留」）
        today_prefix = now_str[:10]
        def _check_unclosed():
            conn = open_db(db_path, timeout=30)
            try:
                cursor = conn.execute(
                    f"SELECT id, on_time, on_power, room FROM {TABLE_DEVICE_HISTORY} "
                    f"WHERE entity_id = ? AND (off_time = '' OR off_time IS NULL) "
                    f"ORDER BY on_time ASC",
                    (entity_id,),
                )
                return cursor.fetchall()
            finally:
                conn.close()
        unclosed = await hass.async_add_executor_job(_check_unclosed)
        today_unclosed = [
            row for row in (unclosed or [])
            if str(row[1] or "").startswith(today_prefix)
        ]
        if today_unclosed:
            await _async_correct_unclosed(hass, db_path, entity_id, today_unclosed, tz)

        if not unclosed:
            after_unclosed = None
        elif today_unclosed:
            # ★ 修正后再确认是否仍有任意未关闭记录（不限日期，重启后可能 on_time 不是今天）
            def _recheck_unclosed():
                conn = open_db(db_path, timeout=30)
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
        else:
            # 只有非今日的未关闭记录（无今日待修正）：保持原逻辑，视为重复开机
            after_unclosed = unclosed[0]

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

        # 提取初始 state_attr：优先自定义 state_attr_path，其次 climate 专用
        init_state_attr = _get_state_attr()
        if not init_state_attr and _get_entity_domain(entity_id) == "climate":
            entry = _extract_climate_state_attr(new_state, now_str)
            init_state_attr = f"[{entry}]"
        if init_state_attr and not init_state_attr.startswith("["):
            init_state_attr = f"[{init_state_attr}]"

        try:
            _record_id = await hass.async_add_executor_job(
                _insert_device_on_record, db_path, entity_id, name, now_str, on_power, room,
                pending_json_path, init_state_attr, ha_context_id,
                (str(new_state_val) if record_entity_state else ""),
                device_type, device_subtype, device_icon,
            )
            # 来源实体延迟回填：开机值用 on 组配置，属性快照用 attr 组配置
            if _record_id:
                _schedule_source_fill(_record_id, "on_entity_state", bool(record_entity_state),
                                     on_src_entity, on_delay_sec)
                _schedule_source_fill(_record_id, "", False,
                                     attr_src_entity, attr_delay_sec)
            # 信息中心：延迟 4 秒读最终状态后发事件（旁路，不阻塞）
            if _record_id:
                schedule_event(hass, db_path, _record_id, "on")
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[device] 写入开机记录异常 entity_id=%s", entity_id)
    elif is_off:
        # ★ 如果旧状态也是 off，说明只是关闭状态下的属性变化（非真正关机），忽略
        if old_state and _is_off_state(entity_id, old_state.state, info):
            local_logger = get_logger()
            if local_logger:
                local_logger.info(
                    "[device] 忽略关闭态属性变化 entity_id=%s old=%s new=%s (非开关动作)",
                    entity_id, old_state.state, new_state_val,
                )
            return

        # ★ 关机前先追加末态到 state_attr（仅空调设备）
        #   属性快照配了自己的来源实体时不由这里写（统一交给延迟回填）
        if _get_entity_domain(entity_id) == "climate" and not attr_src_entity:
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
                (str(new_state_val) if record_entity_state else ""),
            )
            # 来源实体延迟回填：关机值用 off 组配置，属性快照用 attr 组配置
            if _off_record_id:
                _schedule_source_fill(_off_record_id, "off_entity_state", bool(record_entity_state),
                                     off_src_entity, off_delay_sec)
                _schedule_source_fill(_off_record_id, "", False,
                                     attr_src_entity, attr_delay_sec)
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


# =========================================================================== #
#  同步实体列表到数据库                                                          #
# =========================================================================== #


# =========================================================================== #
#  扫地机器人：配置查询 + 状态变化采集                                             #
# =========================================================================== #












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
        DBViewerBatchUpdateView,
        DBViewerCalcBackupView,
        DBViewerCalcLogSqlView,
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
        AdminForcePasswordView,
        AdminLogoutView,
        ApiCatalogView,
        AdminPermissionsView,
        AdminVerify2FALoginView,
        AdminSecurityView,
        AdminNotifyTargetView,
        AdminResetCodeView,
        AdminResetPasswordView,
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
        HelperTestView,
        HelperView,
        PowerEnergyView,
        DeviceCleanView,
        DeviceTypesView,
        DeviceTypesBackfillView,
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
    # 设备类型字典（大/小类型）与历史回填
    hass.http.register_view(DeviceTypesView(db_path))
    hass.http.register_view(DeviceTypesBackfillView(db_path))
    hass.http.register_view(CustomRoutesView(db_path))
    hass.http.register_view(CustomRoutesListView(db_path))
    hass.http.register_view(DynamicRouterView(db_path, hass))
    hass.http.register_view(QueryView(db_path))
    hass.http.register_view(DBViewerView(db_path))
    hass.http.register_view(DBViewerDataView(db_path))
    hass.http.register_view(DBViewerUpdateView(db_path))
    hass.http.register_view(DBViewerBatchUpdateView(db_path))
    hass.http.register_view(DBViewerCalcBackupView(db_path))
    hass.http.register_view(DBViewerCalcLogSqlView(db_path))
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
    hass.http.register_view(AdminForcePasswordView(db_path))
    hass.http.register_view(AdminLogoutView(db_path))
    hass.http.register_view(ApiCatalogView(db_path))
    hass.http.register_view(AdminPermissionsView(db_path))
    hass.http.register_view(AdminVerify2FALoginView(db_path))
    hass.http.register_view(AdminSecurityView(db_path))
    hass.http.register_view(AdminNotifyTargetView(db_path))
    hass.http.register_view(AdminResetCodeView(db_path))
    hass.http.register_view(AdminResetPasswordView(db_path))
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
    hass.http.register_view(HelperTestView(db_path))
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
    from .features.xiaoai import register_api_views as _xiaoai_register_api_views
    _xiaoai_register_api_views(hass, db_path)

    # db_viewer 首屏聚合 API（独立模块，不改动任何现有接口）
    from .features.api_bootstrap.api_bootstrap import register_api_views as _bootstrap_register_api_views
    _bootstrap_register_api_views(hass, db_path)

    # 打印机 API（独立模块）
    from .features.printer import register_api_views as _printer_register_api_views
    _printer_register_api_views(hass, db_path)

    # 整库备份 API（独立模块）
    from .features.backup import register_api_views as _backup_register_api_views
    _backup_register_api_views(hass, db_path)

    # 通讯数据查询 API（独立模块）
    from .features.comm.comm import register_api_views as _comm_register_api_views
    _comm_register_api_views(hass, db_path)

    # 历史今日查询 API（独立模块；支持通讯 / 设备 / 环境三类数据源）
    from .features.onthisday.onthisday import register_api_views as _onthisday_register_api_views
    _onthisday_register_api_views(hass, db_path)

    # 数据导入 / 导出 API（独立模块）
    from .features.data_import.data_import import register_api_views as _data_import_register_api_views
    _data_import_register_api_views(hass, db_path)

    # 个人账单查询 / 提交 API（独立模块）
    from .features.bill_hub.personal_bill import register_api_views as _bill_register_api_views
    _bill_register_api_views(hass, db_path)

    # 实体编组 API（独立模块：编组壳 + 成员子资源 + 批量/排序/反查）
    from .features.entity_group.entity_group_views import register_api_views as _entity_group_register_api_views
    _entity_group_register_api_views(hass, db_path)

    # 日积月累 API（独立模块：按实体采集每日开启/关闭/使用量）
    from .features.daily_stats.daily_stats import register_api_views as _daily_stats_register_api_views
    _daily_stats_register_api_views(hass, db_path)

    # 文件接收 API（独立模块：POST 上传 + 列表/下载/删除，文件落盘不入库）
    from .features.file_inbox import register_api_views as _file_inbox_register_api_views
    _file_inbox_register_api_views(hass, db_path)

    # 一生足迹 API（独立模块：配置管理 + 点写入 / 导入 / 重算 + 查询）
    from .features.footprint.footprint import register_api_views as _footprint_register_api_views
    _footprint_register_api_views(hass, db_path)

    # 足迹「指标分桶 / 洞察 / 城市 TopN」API（纯聚合查询，独立模块）
    from .features.footprint.footprint_metric import register_api_views as _footprint_metric_register_api_views
    _footprint_metric_register_api_views(hass, db_path)

    # 综合查询 API（足迹 + 通讯 + 账单：概览 / 下钻 / 有数据日期）
    from .features.query.mix_query import register_api_views as _mix_register_api_views
    _mix_register_api_views(hass, db_path)

    # 个人健康 API（独立子包：上报 / 查询 / 用户 / 指标 / 重建 / UI）
    from .features.health import register_views as _health_register_views
    _health_register_views(hass, db_path)
    from .features.comm.comm_post import register_views as _comm_post_register_views
    _comm_post_register_views(hass, db_path)
    # 个人账单独立采集（实体 + POST，配置界面同个人健康，无指标）
    from .features.bill_hub import register_views as _billhub_register_views
    _billhub_register_views(hass, db_path)
    # 事件存储独立模块（实体状态变化事件流）
    from .features.event_store import register_views as _event_store_register_views
    _event_store_register_views(hass, db_path)

    # 接口目录启动自检：登记了但已不存在的独立路径只告警不阻断
    from .core.api_base import REGISTERED_VIEW_URLS, audit_perm_groups
    from .features.api_catalog.api_catalog import audit_route_catalog
    audit_route_catalog(REGISTERED_VIEW_URLS, _LOGGER)
    audit_perm_groups(_LOGGER, strict=True)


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
    db_path = os.path.join(storage_dir, DATABASE_FILENAME)
    inbox_dir = os.path.join(hass.config.config_dir, *FILE_INBOX_SUBDIR)

    def _make_dirs() -> None:
        """创建存储目录与文件接收目录（磁盘 IO，放线程池执行）。"""
        os.makedirs(storage_dir, exist_ok=True)
        # 文件接收目录（config/storage/ha_data_store_in_file/）：与数据库同级，文件不入库
        try:
            os.makedirs(inbox_dir, exist_ok=True)
        except OSError as exc:
            _LOGGER.warning("[HDS] 创建文件接收目录失败（上传接口将不可用）: %s", exc)

    await hass.async_add_executor_job(_make_dirs)

    # 初始化本地文件日志
    from .core.utils.logger import async_setup_local_logger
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
    from .features.backup import apply_pending_restore_sync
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

    # 通知附件内置目录迁移（旧 www/chj/_notify_tmp → 新 www/pobaby_package/_notify_tmp）
    from .features.notifications.manager import migrate_notify_tmp_dir
    _mig = await hass.async_add_executor_job(
        migrate_notify_tmp_dir, db_path, hass.config.config_dir)
    if _mig.get("moved") or _mig.get("skipped"):
        await hass.async_add_executor_job(
            local_logger.info,
            "[sys] 通知附件临时目录迁移完成 moved=%d skipped=%d db_rows=%d",
            _mig["moved"], _mig["skipped"], _mig["db_rows"],
        )

    # 小爱对话模块：独立建表（独立连接，不污染 _init_database）
    from .features.xiaoai import init_database as _xiaoai_init_database
    await hass.async_add_executor_job(_xiaoai_init_database, db_path)

    # 打印机模块：独立建表
    from .features.printer import init_database as _printer_init_database
    await hass.async_add_executor_job(_printer_init_database, db_path)

    # 个人账单模块：独立建表
    from .features.bill_hub.personal_bill import ensure_tables as _bill_ensure_tables
    await hass.async_add_executor_job(_bill_ensure_tables, db_path)

    # 实体编组模块：独立建表（entity_groups / entity_group_members / entity_groups_meta）
    from .features.entity_group.entity_group_store import EntityGroupStore
    entity_group_store = EntityGroupStore(db_path)
    await hass.async_add_executor_job(entity_group_store.ensure_schema)

    # ── SQLite 可靠性：切到 WAL（读写不互斥），切换前自动快照，失败保持原模式 ──
    try:
        from .core.utils.db_util import ensure_wal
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

    # ── WAL 保持连接：进程内常驻一个空闲连接，-wal / -shm 不再随「最后一个连接关闭」
    #    被反复删除重建，其余短连接的开关开销随之减半（见 db_util.open_wal_keeper）。
    #    必须在 WAL 切换之后打开；卸载时在 async_unload_entry 关闭。 ──
    try:
        from .core.utils.db_util import open_wal_keeper
        await hass.async_add_executor_job(open_wal_keeper, db_path)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[HDS] WAL 保持连接未建立: %s", exc)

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
        from .core.api_base import _make_admin_token, admin_password_is_default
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
    # 统一权限策略：首次初始化自动把 HA 当前 LAN 加入可信 CIDR（推不出则默认拒绝）
    try:
        from .core.security import permissions as _perm
        _perm.init_trusted_cidrs(hass, db_path)
    except Exception as _exc:  # noqa: BLE001
        _LOGGER.debug("[HDS] 可信 CIDR 初始化失败: %s", _exc)
    # 实体→网络 控制总开关：默认关闭（由 switch 实体在 async_added_to_hass 中恢复/覆盖）
    hass.data[DOMAIN].setdefault(PUSH_CONTROL_SWITCH_KEY, False)
    # 文件接收接口总开关：默认关闭；用户开启后由 switch 实体恢复（RestoreEntity + api_settings 双保险）
    hass.data[DOMAIN].setdefault(FILE_UPLOAD_SWITCH_KEY, False)
    # 一生足迹自动扫描：默认开启（10 秒检测新文件），用户可在设备页关闭
    hass.data[DOMAIN].setdefault(FOOTPRINT_AUTO_SCAN_SWITCH_KEY, True)

    # 一生足迹：建表 + 查询日期初值 + 文件扫描 tick（失败不影响主流程）
    try:
        from .features.footprint.footprint import async_setup_footprint
        await async_setup_footprint(hass, db_path)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("[HDS] 一生足迹初始化失败: %s", exc)
    # 实体编组存储（纯 sqlite，无 HA 依赖）：HTTP 视图与实体层共用一个实例
    hass.data[DOMAIN]["entity_group_store"] = entity_group_store

    # ── 用户操作记录"收件箱"：POST /action_log 先落 JSON 临时文件，后台迁入 SQLite，
    #    防止 SQLite 瞬时锁库/写入失败导致前端上报（含 sendBeacon 无响应投递）丢数据 ──
    from .features.action_log.action_log_inbox import ActionLogInbox
    action_inbox = ActionLogInbox(hass, db_path)
    hass.data[DOMAIN]["action_log_inbox"] = action_inbox
    await action_inbox.start()

    # 实体→网络 控制：启动时打印动作目录规模，便于排查"动作不存在"类问题
    try:
        from .features.push.push_control import log_catalog_summary
        log_catalog_summary()
    except Exception as exc:
        _LOGGER.warning("[HDS] 控制动作目录加载失败: %s", exc)

    _register_api_views(hass, db_path)

    # ── 简单自动化引擎（定时/间隔/条件 + 执行记录） ──
    from .features.automations.manager import AutomationManager
    automation_manager = AutomationManager(hass, db_path)
    automation_manager.start()
    hass.data[DOMAIN]["automation_manager"] = automation_manager

    # ── 通知中心（v6.1.0）：后端统一调 notify.* 投递 + 历史落库 ──
    #    前端读 sensor.ha_data_store_notifications（未读数）+ HTTP API（历史/已读）。
    #    try 包裹：通知模块异常不应拖垮整个集成加载。
    try:
        from .features.notifications.manager import NotificationManager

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
        from .features.timer_elves.timer_elves import TimerElvesCoordinator
        from .features.timer_elves.timer_elves_api import async_setup_timer_api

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
            from .features.entity_group.entity_group_actions import async_execute_group_action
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
        from .features.entity_group.entity_group_entities import get_manager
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

    from .core.utils.media_queue import is_track_finished as _mq_finished

    async def _handle_media_queue_event(event) -> None:
        """监听 media_player 状态变化，自动推进播放队列。"""
        entity_id = event.data.get("entity_id", "")
        if not entity_id or not entity_id.startswith("media_player."):
            return
        old_state = event.data.get("old_state")
        new_state = event.data.get("new_state")
        if not new_state or not old_state:
            return
        if old_state.state != "playing":
            return
        if new_state.state not in ("idle", "paused", "off", "on", "standby"):
            return
        if _mq_logger and old_state.state != new_state.state:
            _mq_logger.info("[media_queue] 事件收到 entity=%s %s→%s", entity_id, old_state.state, new_state.state)
        if not _mq_finished(old_state.state, old_state.attributes or {}, new_state.state):
            if _mq_logger:
                old_attrs = old_state.attributes or {}
                _mq_logger.info(
                    "[media_queue] 非播完状态变化，忽略 entity=%s %s→%s pos=%s dur=%s",
                    entity_id, old_state.state, new_state.state,
                    old_attrs.get("media_position"), old_attrs.get("media_duration"),
                )
            return
        # 同一实体加锁：避免短时间内多个 state_changed 并发推进导致跳歌/重复切歌
        locks = hass.data.setdefault(DOMAIN, {}).setdefault("_media_queue_locks", {})
        lock = locks.get(entity_id)
        if lock is None:
            lock = asyncio.Lock()
            locks[entity_id] = lock
        async with lock:
            def _read_queue():
                conn = open_db(db_path, timeout=30)
                try:
                    row = conn.execute(
                        f"SELECT tracks, current_index FROM {TABLE_MEDIA_QUEUE} "
                        f"WHERE entity_id = ? AND is_active = 1",
                        (entity_id,),
                    ).fetchone()
                    if not row:
                        return None
                    try:
                        tracks = _json.loads(row[0]) if isinstance(row[0], str) else []
                    except Exception:  # noqa: BLE001
                        tracks = []
                    if not isinstance(tracks, list):
                        tracks = []
                    try:
                        cur_idx = int(row[1])
                    except (TypeError, ValueError):
                        cur_idx = 0
                    return {"tracks": tracks, "cur_idx": cur_idx}
                finally:
                    conn.close()

            try:
                state = await hass.async_add_executor_job(_read_queue)
                if not state:
                    return
                tracks = state["tracks"]
                cur_idx = state["cur_idx"]
                if _mq_logger:
                    _mq_logger.info(
                        "[media_queue] 状态变化 entity=%s %s→%s cur_idx=%d tracks=%d",
                        entity_id, old_state.state, new_state.state, cur_idx, len(tracks),
                    )
                played = False
                chosen_idx = None
                chosen_track = None
                # 从下一首开始扫描：跳过缺 media_content_id 或不是对象的坏数据，play_media 失败也继续尝试后面的
                for idx in range(max(cur_idx + 1, 0), len(tracks)):
                    tr = tracks[idx]
                    if not isinstance(tr, dict):
                        continue
                    mid = str(tr.get("media_content_id") or tr.get("url") or "").strip()
                    if not mid:
                        if _mq_logger:
                            _mq_logger.warning("[media_queue] 跳过无 media_content_id 的曲目 entity=%s idx=%d", entity_id, idx)
                        continue
                    mtype = str(tr.get("media_type") or "music")
                    try:
                        await hass.services.async_call(
                            "media_player", "play_media",
                            {"entity_id": entity_id, "media_content_id": mid,
                             "media_content_type": mtype},
                            blocking=True,
                        )
                    except Exception as exc:  # noqa: BLE001
                        if _mq_logger:
                            _mq_logger.warning(
                                "[media_queue] play_media 失败，尝试下一首 entity=%s idx=%d: %s",
                                entity_id, idx, exc)
                        continue
                    played = True
                    chosen_idx = idx
                    chosen_track = tr
                    break

                def _commit():
                    conn = open_db(db_path, timeout=30)
                    try:
                        now = __import__('datetime').datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        if not played:
                            conn.execute(
                                f"UPDATE {TABLE_MEDIA_QUEUE} SET is_active = 0, updated_at = ? WHERE entity_id = ?",
                                (now, entity_id),
                            )
                            conn.execute(
                                f"DELETE FROM {TABLE_MEDIA_NOW_PLAYING} WHERE entity_id = ?",
                                (entity_id,),
                            )
                            conn.commit()
                            return {"completed": True}
                        conn.execute(
                            f"UPDATE {TABLE_MEDIA_QUEUE} SET current_index = ?, updated_at = ? WHERE entity_id = ?",
                            (chosen_idx, now, entity_id),
                        )
                        song_id = chosen_track.get("id")
                        if song_id:
                            np_row = conn.execute(
                                f"SELECT user, playlist_id FROM {TABLE_MEDIA_NOW_PLAYING} WHERE entity_id = ?",
                                (entity_id,),
                            ).fetchone()
                            np_user = (np_row[0] if np_row and np_row[0] else "")
                            np_playlist_id = np_row[1] if np_row else None
                            conn.execute(
                                f"INSERT OR REPLACE INTO {TABLE_MEDIA_NOW_PLAYING} "
                                f"(entity_id, song_id, playlist_id, user, updated_at) "
                                f"VALUES (?, ?, ?, ?, ?)",
                                (entity_id, song_id, np_playlist_id, np_user, now),
                            )
                        conn.commit()
                        return {
                            "next_idx": chosen_idx, "cur_idx": cur_idx,
                            "title": chosen_track.get("title", ""), "song_id": song_id,
                        }
                    finally:
                        conn.close()

                result = await hass.async_add_executor_job(_commit)
                if result.get("completed"):
                    if _mq_logger:
                        _mq_logger.info("[media_queue] 列表播放完成 entity=%s 共%d首", entity_id, len(tracks))
                    return
                if _mq_logger:
                    _mq_logger.info(
                        "[media_queue] 自动切歌 entity=%s idx=%d->%d title=%s song_id=%s",
                        entity_id, result["cur_idx"], result["next_idx"],
                        result["title"], result.get("song_id"),
                    )
            except Exception:
                if _mq_logger:
                    _mq_logger.exception("[media_queue] 切歌处理异常 entity=%s", entity_id)

    # 监听句柄必须留存：否则集成重载后旧监听器仍在，会重复推进播放队列（跳歌）
    hass.data[DOMAIN]["cancel_media_queue_listener"] = hass.bus.async_listen(
        "state_changed", _handle_media_queue_event)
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
                    conn = open_db(_db_path)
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
    # 实体配置内存缓存（状态变化热路径直接查内存，免去每事件一次 executor + SQLite 查询）
    hass.data[DOMAIN]["entity_info_cache"] = await hass.async_add_executor_job(
        _load_all_entity_info, db_path,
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
    from .features.xiaoai import get_monitored_entities as _xiaoai_get_monitored
    hass.data[DOMAIN]["xiaoai_entities"] = await hass.async_add_executor_job(
        _xiaoai_get_monitored, db_path,
    )

    # 打印机：单独维护 {entity_id: {printer_id, type}} 映射，供 _async_state_changed 快速识别
    from .features.printer import get_printer_entities as _printer_get_entities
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

    # 传感器类：每分钟轮询（错开秒数 second=5，避免与属性/kWh 任务在 :00 同帧叠加）
    async def _env_poll_callback(now=None) -> None:
        if _hds_is_stopping(hass):
            return
        try:
            await _async_env_poll(hass, db_path, now)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[env] 环境轮询异常")

    cancel_poll = async_track_time_change(
        hass, _env_poll_callback, second=5,
    )
    hass.data[DOMAIN]["cancel_env_poll"] = cancel_poll

    # 属性类：每分钟轮询（错开秒数 second=15；整分对齐仍按 minute 判断）
    # 总开关：系统配置 → 属性提取（默认开）；停用后只跳过自动采集，手动触发仍可用
    try:
        from .features.settings.app_settings import get_value as _get_setting
        hass.data[DOMAIN]["attr_enabled"] = (
            await hass.async_add_executor_job(_get_setting, db_path, "attr_enabled", "1")
        ) != "0"
    except Exception:  # noqa: BLE001
        hass.data[DOMAIN]["attr_enabled"] = True

    async def _attr_poll_callback(now=None) -> None:
        if _hds_is_stopping(hass):
            return
        try:
            await _async_attr_poll(hass, db_path, now)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[attr] 属性轮询异常")

    cancel_attr_poll = async_track_time_change(
        hass, _attr_poll_callback, second=15,
    )
    hass.data[DOMAIN]["cancel_attr_poll"] = cancel_attr_poll

    # now_kwh：每分钟更新一次配置了 power_entity 的设备的当前值
    async def _device_kwh_callback(now=None) -> None:
        if _hds_is_stopping(hass):
            return
        try:
            await _async_device_now_kwh_poll(hass, db_path, now)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[device_kwh] now_kwh 轮询异常")

    cancel_device_kwh = async_track_time_change(
        hass, _device_kwh_callback, second=25,
    )
    hass.data[DOMAIN]["cancel_device_kwh"] = cancel_device_kwh

    # 午夜拆分：每天 00:00 执行
    async def _midnight_split_callback(now=None) -> None:
        if _hds_is_stopping(hass):
            return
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
        if _hds_is_stopping(hass):
            return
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
        if _hds_is_stopping(hass):
            return
        try:
            await _async_file_source_poll(hass, db_path)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[filesrc] 文件源轮询异常")

    # 重启时重置文件源的 last_mtime，强制首次刷新实体状态
    def _reset_file_mtimes():
        conn = open_db(db_path, timeout=30)
        try:
            conn.execute(f"UPDATE {TABLE_FILE_SOURCE_CONFIGS} SET last_mtime = 0 WHERE enabled = 1")
            conn.commit()
        finally:
            conn.close()
    await hass.async_add_executor_job(_reset_file_mtimes)

    # 立即触发首次文件源 / API 源刷新
    async def _bridge_startup_callback(now=None):
        if _hds_is_stopping(hass):
            return
        await _async_file_source_poll(hass, db_path)
        await _async_api_source_poll(hass, db_path)
    hass.async_create_task(_bridge_startup_callback())

    cancel_file_src = async_track_time_interval(
        hass, _file_source_callback, timedelta(seconds=5),
    )
    hass.data[DOMAIN]["cancel_file_src"] = cancel_file_src

    # API 源：每 10 秒调度一次（各 API 按自己的 interval 运行）
    async def _api_source_callback(now=None) -> None:
        if _hds_is_stopping(hass):
            return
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

    # 辅助元素网络同步：每 5 秒调度一次（各实体按自己的 poll_interval 取状态）
    async def _helper_net_poll_callback(now=None) -> None:
        if _hds_is_stopping(hass):
            return
        try:
            from .features.helper_entities.http_helper import poll_due_helper_networks
            await poll_due_helper_networks(hass)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[helper] 网络同步轮询异常")

    cancel_helper_net_poll = async_track_time_interval(
        hass, _helper_net_poll_callback, timedelta(seconds=5),
    )
    hass.data[DOMAIN]["cancel_helper_net_poll"] = cancel_helper_net_poll

    # 整库备份：每 10 分钟检查一次是否到期（改计划无需重注册；HA 中途重启也能补上当天备份）
    from .features.backup import TICK_MINUTES as _backup_tick_minutes

    async def _backup_tick_callback(now=None) -> None:
        if _hds_is_stopping(hass):
            return
        try:
            from .features.backup import async_maybe_scheduled_backup
            await async_maybe_scheduled_backup(hass, db_path, hass.config.config_dir)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[backup] 定时备份检查异常")

    cancel_backup_tick = async_track_time_interval(
        hass, _backup_tick_callback, timedelta(minutes=_backup_tick_minutes),
    )
    hass.data[DOMAIN]["cancel_backup_tick"] = cancel_backup_tick

    def _hds_on_hass_stop(_event) -> None:
        """HA 停止时立即撤销本集成定时器/监听与足迹 tick。

        否则 HA 默认线程池关闭后，残留的秒/分钟级回调仍会调用 executor，
        产生 `RuntimeError: Executor shutdown has been called` 噪音错误。
        """
        data = hass.data.get(DOMAIN)
        if not isinstance(data, dict):
            return
        data["_hds_stopping"] = True
        for key in _HDS_TIMER_CANCEL_KEYS:
            cancel = data.get(key)
            if cancel:
                try:
                    cancel()
                except Exception:  # noqa: BLE001
                    pass
        mgr = data.get("footprint_manager")
        if mgr is not None:
            try:
                mgr.async_unload()
            except Exception:  # noqa: BLE001
                pass
        watcher = data.get("footprint_entity_watcher")
        if watcher is not None:
            try:
                watcher.stop()
            except Exception:  # noqa: BLE001
                pass

    try:
        hass.data[DOMAIN]["cancel_hass_stop_listener"] = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, _hds_on_hass_stop)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[HDS] 注册 HA 停止监听失败: %s", exc)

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
        from .features.virtual_devices.virtual_devices import VirtualDeviceManager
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
        from .features.helper_entities.helper_entities import HelperManager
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
    from .features.power.power_energy import PowerEnergyManager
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
    from .features.daily_stats.daily_stats import async_setup_daily_stats

    async def _start_daily_stats():
        await asyncio.sleep(3)  # 等平台全部就绪（async_add_sensor 已就位）
        try:
            await async_setup_daily_stats(hass, db_path)
        except Exception:
            _LOGGER.exception("[daily_stats] 日积月累启动失败")
    hass.async_create_background_task(_start_daily_stats(), "start_daily_stats")

    # 启动个人健康（后台：恢复用户实体 + 5 分钟兜底刷新）
    from .features.health import async_start as _health_async_start
    hass.async_create_background_task(
        _health_async_start(hass, db_path), "start_personal_health"
    )

    # 启动个人账单独立采集（实体 5 分钟兜底刷新）
    from .features.bill_hub import async_start as _billhub_async_start
    hass.async_create_background_task(
        _billhub_async_start(hass, db_path), "start_bill_hub"
    )

    # 启动事件存储独立采集（state_changed 订阅）
    from .features.event_store import async_start as _event_store_async_start
    hass.async_create_background_task(
        _event_store_async_start(hass, db_path), "start_event_store"
    )

    # 启动设备桥接（延迟后台，不阻塞 HA 启动）
    from .features.bridge.bridge import BridgeManager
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

    # 确保「设备桥接」共享设备存在并归属集成条目（无桥接实体时也在集成设备列表中可见；
    # 桥接实体由各平台经 DeviceInfo 自动挂到该设备，并计入设备实体个数）
    try:
        from .features.bridge.bridge_entities import ensure_bridge_device
        ensure_bridge_device(hass, entry.entry_id)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[HDS] 初始化设备桥接设备失败: %s", exc)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # 标记卸载中：周期任务/事件监听立即停止调度（避免在卸载/关机窗口调用 executor）
    try:
        hass.data.setdefault(DOMAIN, {})["_hds_stopping"] = True
    except Exception:  # noqa: BLE001
        pass

    # 停止一生足迹管理器（扫描/脏日/回填定时器 + 实体数据源监听）
    footprint_manager = hass.data.get(DOMAIN, {}).get("footprint_manager")
    if footprint_manager is not None:
        try:
            footprint_manager.async_unload()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("[footprint] 管理器停止异常", exc_info=True)
    footprint_watcher = hass.data.get(DOMAIN, {}).get("footprint_entity_watcher")
    if footprint_watcher is not None:
        try:
            footprint_watcher.stop()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("[footprint] 实体数据源停止异常", exc_info=True)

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
    # 重载时必须逐个取消：async_track_* / bus 监听挂在 hass 上，不随 ConfigEntry 卸载而消失，
    # 漏掉的每一项都会在每次重载后多出一套（vacuum 监听、kWh 轮询、媒体队列监听）
    for key in _HDS_TIMER_CANCEL_KEYS + ("cancel_hass_stop_listener",):
        cancel = hass.data.get(DOMAIN, {}).get(key)
        if cancel:
            try:
                cancel()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("[HDS] 取消监听/定时器失败 key=%s", key, exc_info=True)
    try:
        hass.data.get(DOMAIN, {}).pop("_media_queue_locks", None)
    except Exception:  # noqa: BLE001
        pass

    # 停止个人健康（移除动态实体/设备，取消 dispatcher）
    try:
        from .features.health import async_unload as _health_async_unload
        await _health_async_unload(hass)
        from .features.bill_hub import async_unload as _billhub_async_unload
        await _billhub_async_unload(hass)
        from .features.event_store import async_unload as _event_store_async_unload
        await _event_store_async_unload(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.exception("[ph] 个人健康停止异常")

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    # 关闭 WAL 保持连接（放在各模块停止落库之后）
    try:
        from .core.utils.db_util import close_wal_keeper
        _wal_db_path = hass.data.get(DOMAIN, {}).get("db_path")
        if _wal_db_path:
            await hass.async_add_executor_job(close_wal_keeper, _wal_db_path)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("[HDS] WAL 保持连接关闭异常", exc_info=True)
    # 关闭 API 源轮询复用的 HTTP 会话
    _api_session = hass.data.get(DOMAIN, {}).get("_api_source_session")
    if _api_session is not None:
        try:
            await _api_session.close()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("[HDS] API 源 HTTP 会话关闭异常", exc_info=True)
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
        from .core.utils.logger import close_local_logger
        await hass.async_add_executor_job(close_local_logger)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("[HDS] 本地日志线程停止异常", exc_info=True)
    return unload_ok
