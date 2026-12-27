"""功率→用电计量模块。

用户在前台登记功率实体（+设备名称/房间/英文 ID 段/单位），本模块：
  1. 每 30 秒采样功率实体当前功率，按「时间差 × 功率」积分；
  2. 为每个登记自动注册 3 个固定 ID 传感器：
       sensor.ha_data_store_{id_slug}_daily_ele    今日累计 (kWh)
       sensor.ha_data_store_{id_slug}_monthly_ele  本月累计 (kWh，由日数据实时聚合)
       sensor.ha_data_store_{id_slug}_yearly_ele   本年累计 (kWh，由日数据实时聚合)
  3. 每天一条记录持久化到 power_energy_daily 表（每 60s 落盘），
     月/年通过当日行 + 内存累计实时算出，不单独建月/年表。
  4. 三个传感器状态属性附加历史列表（全量、不含 0 值占位）：
       daylist    [{day, usage}, ...]  — 每日用电（日用电实体）
       monthlist  [{month, usage}, ...] — 每月用电（月用电实体）
       yearlist   [{year, usage}, ...]  — 每年用电（年用电实体）
     列表在 60s 落盘时/跨日重置时从日表重建缓存，
     实体刷新时把「今天/本月/当年」实时值并入尾项（与 state 保持一致）。

积分口径：两次成功采样之间认为功率恒定；
空窗处理：unavailable/unknown 不累计并重置基线；采样间隔异常(>10min)丢弃该空窗。
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from datetime import datetime, timedelta

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.event import async_track_time_interval

from ...const import DOMAIN, TABLE_POWER_ENERGY_DAILY, TABLE_POWER_METER_CONFIGS
from ...core.utils.db_util import open_db
_LOGGER = logging.getLogger(__name__)

# 已确认建过表的库路径（每进程一次）：避免 _open_db 每次调用都跑建表 + 归一化 UPDATE。
# 该 UPDATE 是写操作，在事件循环线程里执行时一旦遇到 database is locked 会卡住整个 HA。
_ENSURED_PATHS: set[str] = set()

SAMPLE_SECONDS = 10        # 采样/积分间隔
PERSIST_SECONDS = 60       # 日表落盘间隔
GAP_DROP_SECONDS = 300     # 采样间隔超过此值丢弃该空窗（防 HA 停机误算）

# 用电传感器「最小写状态间隔」（秒）。调大更省数据库/事件，调小更实时。
# 原实现：每次源功率变化（约 10 秒）就重建 1.9KB 列表属性并写状态，
# 63 个计量 × 3 个周期 ≈ 19 次/秒的 state_changed 事件；且 updated_at
# 每次都变，使 recorder 的 attributes 去重完全失效（每天约 350MB）。
# 用电量是缓慢累积量，10 分钟粒度完全够用（跨日仍会强制写一次）。
POWER_SENSOR_WRITE_INTERVAL = 600  # 600=每 10 分钟；想更实时可改 60


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def ensure_tables(db_path: str) -> None:
    """确保功率计量所需的两张表存在（幂等，供模块独立运行时兜底）。"""
    if db_path in _ENSURED_PATHS:
        return
    conn = open_db(db_path, timeout=30)
    try:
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
        try:
            _cols = [r[1] for r in conn.execute(f"PRAGMA table_info({TABLE_POWER_METER_CONFIGS})")]
            if "daily_entity_id" not in _cols:
                conn.execute(
                    f"ALTER TABLE {TABLE_POWER_METER_CONFIGS} "
                    f"ADD COLUMN daily_entity_id TEXT NOT NULL DEFAULT ''"
                )
        except Exception as exc:
            _LOGGER.debug("power_energy.py:88 忽略异常: %s", exc)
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
        try:
            _cols2 = [r[1] for r in conn.execute(f"PRAGMA table_info({TABLE_POWER_ENERGY_DAILY})")]
            if "daily_entity_id" not in _cols2:
                conn.execute(
                    f"ALTER TABLE {TABLE_POWER_ENERGY_DAILY} "
                    f"ADD COLUMN daily_entity_id TEXT NOT NULL DEFAULT ''"
                )
        except Exception as exc:
            _LOGGER.debug("power_energy.py:113 忽略异常: %s", exc)
        # 纠正 daily_entity_id：该字段是「登记产物」而非用户输入，
        # 权威值 = sensor.ha_data_store_{id_slug}_daily_ele（由 id_slug 派生）。
        # 历史库里可能有空值 / 手工填错的值，这里统一按 id_slug 重算并回写
        # 配置表与日表（幂等，可重复执行）。
        #
        # 注意：不用「同表自引用子查询」（SQLite 对 UPDATE 目标表的子查询求值
        # 时机不稳定，实测会得到 0 行）；改为先取映射在 Python 侧配对再 UPDATE。
        try:
            _pairs = conn.execute(
                f"SELECT entity_id, id_slug, COALESCE(daily_entity_id, '') "
                f"FROM {TABLE_POWER_METER_CONFIGS}"
            ).fetchall()
            for _eid, _slug, _cur in _pairs:
                _want = daily_entity_id_of(_slug)
                if _cur == _want:
                    continue
                conn.execute(
                    f"UPDATE {TABLE_POWER_METER_CONFIGS} SET daily_entity_id = ? "
                    f"WHERE entity_id = ?",
                    (_want, _eid),
                )
                conn.execute(
                    f"UPDATE {TABLE_POWER_ENERGY_DAILY} SET daily_entity_id = ? "
                    f"WHERE entity_id = ?",
                    (_want, _eid),
                )
        except Exception as exc:
            _LOGGER.debug("power_energy.py:141 忽略异常: %s", exc)
        # 归一化 enabled：修复历史脏值（NULL / 字符串 '0'·'1' / TEXT 列类型）
        #
        # 注意：SQLite 是动态类型，若建表时该列被声明为 TEXT（历史版本），
        # 直接 UPDATE SET enabled = 0 写进去仍是 TEXT '0'；Python 侧
        # bool('0') 为 True，会导致归档项被误判为"生效"而在回收站消失。
        # 这里用 CAST 强制转 INTEGER 落库（SQLite 会按值改列亲和性语义）。
        try:
            _einfo = conn.execute(
                f"PRAGMA table_info({TABLE_POWER_METER_CONFIGS})"
            ).fetchall()
            _etype = ""
            for _c in _einfo:
                if _c[1] == "enabled":
                    _etype = (_c[2] or "").upper()
                    break
            if _etype != "INTEGER":
                # 该列不是 INTEGER 亲和性 → 重建列以彻底修正存储类型
                conn.execute(
                    f"UPDATE {TABLE_POWER_METER_CONFIGS} SET enabled = "
                    f"CASE WHEN COALESCE(CAST(enabled AS TEXT), '1') IN ('0', 'false', 'no', '') "
                    f"THEN 0 ELSE 1 END"
                )
                try:
                    conn.execute(
                        f"ALTER TABLE {TABLE_POWER_METER_CONFIGS} RENAME TO "
                        f"{TABLE_POWER_METER_CONFIGS}__old"
                    )
                    conn.execute(
                        f"""CREATE TABLE {TABLE_POWER_METER_CONFIGS} (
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
                        )"""
                    )
                    _cols = ["id", "entity_id", "device_name", "room", "id_slug",
                             "daily_entity_id", "unit", "enabled", "created_at", "updated_at"]
                    _has = {r[1] for r in conn.execute(
                        f"PRAGMA table_info({TABLE_POWER_METER_CONFIGS}__old)")}
                    _cols = [c for c in _cols if c in _has]
                    _cl = ", ".join(_cols)
                    conn.execute(
                        f"INSERT INTO {TABLE_POWER_METER_CONFIGS} ({_cl}) "
                        f"SELECT {_cl} FROM {TABLE_POWER_METER_CONFIGS}__old"
                    )
                    conn.execute(f"DROP TABLE {TABLE_POWER_METER_CONFIGS}__old")
                except Exception as exc:
                    # 重建失败则退回原地 UPDATE（至少让值语义正确）
                    _LOGGER.debug("power_energy.py:196 忽略异常: %s", exc)
            else:
                # 注：曾试过「先查脏值、脏了才 UPDATE」，实测无收益（21 行表的 SELECT
                # 比 UPDATE 本身还贵，且连接关闭即检查点，WAL 不累积），故保持原写法。
                conn.execute(
                    f"UPDATE {TABLE_POWER_METER_CONFIGS} SET enabled = "
                    f"CASE WHEN COALESCE(CAST(enabled AS TEXT), '1') IN ('0', 'false', 'no', '') "
                    f"THEN 0 ELSE 1 END"
                )
        except Exception as exc:
            _LOGGER.debug("power_energy.py:206 忽略异常: %s", exc)
        conn.commit()
    finally:
        conn.close()
    # 每个进程只做一次：_open_db 每次调用都会走到这里，重复执行等于
    # 每 30 秒在事件循环线程里跑一次 UPDATE，库一忙就卡住整个 HA。
    _ENSURED_PATHS.add(db_path)


def _open_db(db_path: str):
    """打开 DB 连接，若表缺失则自动建表（模块级兜底）。"""
    ensure_tables(db_path)
    return open_db(db_path, timeout=30)


def _is_enabled(row: dict) -> bool:
    """宽容判定配置是否生效中。

    兼容历史脏值：True/1/'1'/'true'/'yes' → 生效；False/0/'0'/'false'/'no'/None → 归档。
    避免直接 bool(row["enabled"]) 时字符串 '0' 被误判为"生效"（'0' 非空即真）。
    """
    v = row.get("enabled")
    if v is None:
        return True
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return int(v) != 0
    return str(v).strip().lower() not in ("0", "false", "no", "", "none")


def _power_to_kw(value: float, unit: str | None) -> float:
    """按单位把功率数值换算为 kW。登记单位缺省按 W。"""
    u = (unit or "W").strip().lower()
    if "kw" in u or "kwh" in u:
        return value
    return value / 1000.0


def daily_entity_id_of(id_slug: str | None) -> str:
    """由 id_slug 派生「日用电量实体」ID。

    该实体是登记后由本模块**自动注册**的固定 ID 传感器
    （见 PowerDailySensor.entity_id），因此 daily_entity_id 不是用户输入项，
    而是登记的直接产物：sensor.ha_data_store_{id_slug}_daily_ele。

    落库到 power_meter_configs / power_energy_daily 仅用于前端关联跳转查询。
    """
    slug = (id_slug or "").strip()
    if not slug:
        return ""
    return f"sensor.ha_data_store_{slug}_daily_ele"


def _meter_display_name(cfg: dict, suffix: str) -> str:
    """生成用电实体显示名称（不改变实体 ID）。

    格式：房间_设备_{日/月/年}用电量（下划线分隔）
    - room 与 device_name 相同时去重（如 全屋_全屋 → 全屋）；
    - 不相同或一方为空时只保留存在的部分；
    - 返回如 "客厅_空调_日用电量" / "全屋_日用电量" / "空调_月用电量"。
    """
    room = (cfg.get("room") or "").strip()
    dev = (cfg.get("device_name") or "").strip()
    if room and dev:
        base = room if room == dev else f"{room}_{dev}"
    elif dev:
        base = dev
    elif room:
        base = room
    else:
        base = cfg.get("id_slug") or cfg.get("entity_id") or "用电"
    return f"{base}_{suffix}"


def _merge_period_list(
    cache: list[dict[str, object]], field: str, key: str, value: float
) -> list[dict[str, object]]:
    """把当前周期（日/月/年）的实时累计值并入列表尾项。

    - value > 0：尾项若是 key 则覆盖 usage，否则尾部追加新条目；
    - value <= 0：当前周期暂无数据，尾项若恰为 key 则移除（无数据不占位）。

    返回全新列表，避免污染缓存与已写出的 state 属性。
    field/key 示例：日 ("day", "2026-09-03")、月 ("month", "2026-09")、年 ("year", "2026")。
    """
    items = [dict(x) for x in cache]
    if value > 0:
        if items and items[-1].get(field) == key:
            items[-1]["usage"] = round(value, 3)
        else:
            items.append({field: key, "usage": round(value, 3)})
    elif items and items[-1].get(field) == key:
        items.pop()
    return items


def _push_period_state(
    ent,
    period: str,
    field: str,
    list_field: str,
    key: str,
    date: str,
    value: float,
    list_value: float,
) -> None:
    """写入日/月/年用电传感器的状态（脏检查 + 节流 + 属性稳定化）。

    三个实体共用同一份逻辑，改这里即可同时生效：
      · 值没变且未跨日 → 直接返回，连 state_changed 事件都不产生；
      · 同一日期内最多每 POWER_SENSOR_WRITE_INTERVAL 秒写一次；
      · 跨日强制写一次，保证新一天的第一条数据不延迟。
    """
    cfg = ent._cfg
    eid = cfg["entity_id"]
    now = time.monotonic()
    new_value = round(value, 3)
    date_changed = ent._last_date != date

    if not date_changed and new_value == ent._attr_native_value:
        return
    if not date_changed and now - ent._last_write < POWER_SENSOR_WRITE_INTERVAL:
        return

    attrs = {
        "room": cfg.get("room") or "",
        "device_name": cfg.get("device_name") or "",
        "source_entity": eid,
        "period": period,
        "date": date,
        "updated_at": _now_str(),
        list_field: ent._mgr.period_list_of(eid, field, key, list_value),
    }
    if attrs == ent._attr_extra_state_attributes:
        ent._last_write = now
        ent._last_date = date
        return

    ent._last_write = now
    ent._last_date = date
    ent._attr_native_value = new_value
    ent._attr_extra_state_attributes = attrs
    ent.async_write_ha_state()


class PowerDailySensor(SensorEntity):
    """今日用电量传感器（固定 ID）。"""

    _attr_has_entity_name = True
    _attr_icon = "mdi:flash"
    _attr_native_unit_of_measurement = "kWh"
    _attr_should_poll = False

    def __init__(self, mgr, cfg: dict) -> None:
        super().__init__()
        self._mgr = mgr
        slug = cfg["id_slug"]
        self._cfg = cfg
        self._attr_unique_id = f"{DOMAIN}_power_meter_{slug}_daily"
        self._attr_name = _meter_display_name(cfg, "日用电量")
        self._attr_device_info = mgr.device_info(cfg)
        self._attr_native_value = 0.0
        self._attr_extra_state_attributes = {}
        # 写状态节流状态（见 _push_period_state）
        self._last_write = 0.0
        self._last_date = ""
        # 固定实体 ID
        self.entity_id = f"sensor.ha_data_store_{slug}_daily_ele"

    def refresh_from_mgr(self) -> None:
        cur = self._mgr.state_of(self._cfg["entity_id"])
        _push_period_state(
            self, "daily", "day", "daylist",
            cur["date"], cur["date"], cur["daily"], cur["daily"],
        )


class PowerMonthlySensor(SensorEntity):
    """本月用电量传感器（由日数据实时聚合）。"""

    _attr_has_entity_name = True
    _attr_icon = "mdi:calendar-month"
    _attr_native_unit_of_measurement = "kWh"
    _attr_should_poll = False

    def __init__(self, mgr, cfg: dict) -> None:
        super().__init__()
        self._mgr = mgr
        slug = cfg["id_slug"]
        self._cfg = cfg
        self._attr_unique_id = f"{DOMAIN}_power_meter_{slug}_monthly"
        self._attr_name = _meter_display_name(cfg, "月用电量")
        self._attr_device_info = mgr.device_info(cfg)
        self._attr_native_value = 0.0
        self._attr_extra_state_attributes = {}
        # 写状态节流状态（见 _push_period_state）
        self._last_write = 0.0
        self._last_date = ""
        self.entity_id = f"sensor.ha_data_store_{slug}_monthly_ele"

    def refresh_from_mgr(self) -> None:
        cur = self._mgr.state_of(self._cfg["entity_id"])
        _push_period_state(
            self, "monthly", "month", "monthlist",
            cur["date"][:7], cur["date"], cur["monthly"], cur["monthly"],
        )


class PowerYearlySensor(SensorEntity):
    """本年用电量传感器（由日数据实时聚合）。"""

    _attr_has_entity_name = True
    _attr_icon = "mdi:calendar"
    _attr_native_unit_of_measurement = "kWh"
    _attr_should_poll = False

    def __init__(self, mgr, cfg: dict) -> None:
        super().__init__()
        self._mgr = mgr
        slug = cfg["id_slug"]
        self._cfg = cfg
        self._attr_unique_id = f"{DOMAIN}_power_meter_{slug}_yearly"
        self._attr_name = _meter_display_name(cfg, "年用电量")
        self._attr_device_info = mgr.device_info(cfg)
        self._attr_native_value = 0.0
        self._attr_extra_state_attributes = {}
        # 写状态节流状态（见 _push_period_state）
        self._last_write = 0.0
        self._last_date = ""
        self.entity_id = f"sensor.ha_data_store_{slug}_yearly_ele"

    def refresh_from_mgr(self) -> None:
        cur = self._mgr.state_of(self._cfg["entity_id"])
        _push_period_state(
            self, "yearly", "year", "yearlist",
            cur["date"][:4], cur["date"], cur["yearly"], cur["yearly"],
        )


class PowerEnergyManager:
    """功率登记配置与用电计量管理。"""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._db_path = hass.data.get(DOMAIN, {}).get("db_path", "")
        # 运行态: entity_id(功率实体) -> 内部状态
        self._meters: dict[str, dict] = {}
        self._last_persist_mono = None
        self._unsub = None
        self._configs_cache: list[dict] | None = None
        self._configs_cache_ts = 0.0

    # ---------- 工具 ---------- #
    def device_info(self, cfg: dict) -> DeviceInfo:
        # 所有用电计量实体共用一个设备「用电计量」
        return DeviceInfo(
            identifiers={(DOMAIN, "power_meter_group")},
            name="用电计量",
            manufacturer="HA数据存储 — 用电计量",
        )

    def invalidate_configs_cache(self) -> None:
        """配置变更后清空生效配置缓存（下次 _tick 重新读取）。"""
        self._configs_cache = None
        self._configs_cache_ts = 0.0

    def get_active_configs_cached(self, max_age: float = 15.0) -> list[dict]:
        """读取生效配置（15 秒短缓存；空结果不缓存，避免新增登记被延迟发现）。"""
        now = time.monotonic()
        cache = self._configs_cache
        if cache is None or (now - self._configs_cache_ts) > max_age:
            cache = self.load_configs()
            if cache:
                self._configs_cache = cache
                self._configs_cache_ts = now
            else:
                self._configs_cache = None
                self._configs_cache_ts = 0.0
        return cache

    # ---------- 配置 CRUD（DB 同步，供 executor 调用） ---------- #
    def load_configs(self, include_archived: bool = False) -> list[dict]:
        """读取登记配置。

        默认只返回**生效中**的登记（enabled=1），归档（enabled=0，即已取消登记）
        的行不参与采样与实体注册，仅供回收站展示/恢复。
        """
        if not self._db_path:
            return []
        conn = _open_db(self._db_path)
        conn.row_factory = sqlite3.Row
        try:
            sql = f"SELECT * FROM {TABLE_POWER_METER_CONFIGS}"
            if not include_archived:
                sql += (" WHERE COALESCE(CAST(enabled AS TEXT), '1') "
                        "NOT IN ('0', 'false', 'no', '')")
            sql += " ORDER BY id"
            rows = conn.execute(sql).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def find_config(self, entity_id: str) -> dict | None:
        """查单个登记（含已归档），不存在返回 None。"""
        if not self._db_path or not entity_id:
            return None
        conn = _open_db(self._db_path)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                f"SELECT * FROM {TABLE_POWER_METER_CONFIGS} WHERE entity_id = ?",
                (entity_id,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def save_config(self, cfg: dict) -> None:
        """新增/更新登记（UPSERT by entity_id）。

        已归档（enabled=0）的同一 entity_id 重新登记时会**沿用原行**：
        保留原 id、created_at，并补齐未显式传入的 id_slug / device_name / room
        （即"沿用历史配置与日表数据"），避免实体 ID 分叉。

        `daily_entity_id` **不接受外部传入**：它由 id_slug 派生
        （sensor.ha_data_store_{id_slug}_daily_ele），即登记后自动生成的那个
        日用电实体，保证与 PowerDailySensor 实际注册的实体 ID 永远一致。
        """
        self.invalidate_configs_cache()
        entity_id = cfg["entity_id"]
        old = self.find_config(entity_id) or {}
        id_slug = cfg.get("id_slug") or old.get("id_slug", "")
        conn = _open_db(self._db_path)
        now = _now_str()
        created_at = old.get("created_at") or now
        try:
            conn.execute(
                f"""INSERT OR REPLACE INTO {TABLE_POWER_METER_CONFIGS}
                    (id, entity_id, device_name, room, id_slug, daily_entity_id,
                     unit, enabled, created_at, updated_at)
                    VALUES (
                      COALESCE((SELECT id FROM {TABLE_POWER_METER_CONFIGS} WHERE entity_id=?), NULL),
                      ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (entity_id, entity_id,
                 cfg.get("device_name") or old.get("device_name", ""),
                 cfg.get("room") or old.get("room", ""),
                 id_slug,
                 daily_entity_id_of(id_slug),
                 cfg.get("unit") or old.get("unit", "W"),
                 1 if cfg.get("enabled", True) else 0, created_at, now),
            )
            conn.commit()
        finally:
            conn.close()

    def archive_config(self, entity_id: str) -> bool:
        """取消登记 = 软删除归档（enabled=0）。

        与真删除的区别：配置行保留，重新登记同一 entity_id 时自动沿用原
        id_slug/设备名/房间/日用电量实体，并天然接续 power_energy_daily 的
        历史日用电数据（不重新分叉实体 ID）；power_energy_daily 始终不删。
        """
        self.invalidate_configs_cache()
        conn = _open_db(self._db_path)
        try:
            cur = conn.execute(
                f"UPDATE {TABLE_POWER_METER_CONFIGS} SET enabled = 0, updated_at = ? "
                f"WHERE entity_id = ? AND COALESCE(CAST(enabled AS TEXT), '1') NOT IN "
                f"('0', 'false', 'no', '')",
                (_now_str(), entity_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def restore_config(self, entity_id: str) -> bool:
        """恢复已归档的登记（归档 → 生效）。"""
        self.invalidate_configs_cache()
        conn = _open_db(self._db_path)
        try:
            cur = conn.execute(
                f"UPDATE {TABLE_POWER_METER_CONFIGS} SET enabled = 1, updated_at = ? "
                f"WHERE entity_id = ? AND COALESCE(CAST(enabled AS TEXT), '1') IN "
                f"('0', 'false', 'no', '')",
                (_now_str(), entity_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def purge_config(self, entity_id: str) -> bool:
        """彻底删除登记（物理删除配置行，日表历史数据仍保留）。"""
        self.invalidate_configs_cache()
        conn = _open_db(self._db_path)
        try:
            cur = conn.execute(
                f"DELETE FROM {TABLE_POWER_METER_CONFIGS} WHERE entity_id = ?",
                (entity_id,),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def purge_all_archived(self) -> int:
        """清空回收站（物理删除全部已归档登记），返回删除条数。"""
        self.invalidate_configs_cache()
        conn = _open_db(self._db_path)
        try:
            cur = conn.execute(
                f"DELETE FROM {TABLE_POWER_METER_CONFIGS} "
                f"WHERE COALESCE(CAST(enabled AS TEXT), '1') IN ('0', 'false', 'no', '')"
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    def repair_daily_entity_ids(self) -> int:
        """按 id_slug 重新派生并纠正 daily_entity_id（配置表 + 日表）。

        因为 daily_entity_id 是登记产物而非用户输入，历史数据里可能出现：
          · 空值（旧版本未写）
          · 手工填错的值（旧前端提供过输入框）
          · 遗留的 `sensor.xxx_daily_ele` 等自定义实体名
        本方法一律按 id_slug 重新派生为权威值，并同步刷写日表历史行，
        返回被纠正的行数（配置表 + 日表合计）。
        """
        self.invalidate_configs_cache()
        if not self._db_path:
            return 0
        conn = _open_db(self._db_path)
        try:
            rows = conn.execute(
                f"SELECT entity_id, id_slug, daily_entity_id FROM {TABLE_POWER_METER_CONFIGS}"
            ).fetchall()
            total = 0
            for eid, slug, cur_val in rows:
                want = daily_entity_id_of(slug)
                if (cur_val or "") == want:
                    continue
                conn.execute(
                    f"UPDATE {TABLE_POWER_METER_CONFIGS} SET daily_entity_id = ?, updated_at = ? "
                    f"WHERE entity_id = ?",
                    (want, _now_str(), eid),
                )
                total += 1
                cur2 = conn.execute(
                    f"UPDATE {TABLE_POWER_ENERGY_DAILY} SET daily_entity_id = ? "
                    f"WHERE entity_id = ? AND COALESCE(daily_entity_id, '') <> ?",
                    (want, eid, want),
                )
                total += cur2.rowcount
            conn.commit()
            return total
        finally:
            conn.close()

    def backfill_daily_entity_ids(self) -> int:
        """按 id_slug 派生值回填日表缺失/错误的 daily_entity_id，返回改动行数。

        等价于 repair_daily_entity_ids（统一按权威派生值纠正），
        保留本方法名以兼容既有调用方。
        """
        self.invalidate_configs_cache()
        return self.repair_daily_entity_ids()

    def list_orphan_meters(self) -> list[dict]:
        """列出"日表有数据但配置表无登记"的实体（孤儿电表）。

        用于配置行被物理删除后（旧版本「取消登记」是真 DELETE）从历史日表
        反向识别出曾经登记过哪些功率实体，给出 device_name/room 与
        时间跨度，便于重新登记时填回正确的 id_slug，接续历史数据。
        """
        if not self._db_path:
            return []
        conn = _open_db(self._db_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                f"SELECT de.entity_id, "
                f"       MAX(de.device_name) AS device_name, "
                f"       MAX(de.room) AS room, "
                f"       MIN(de.date) AS first_date, "
                f"       MAX(de.date) AS last_date, "
                f"       COUNT(*) AS day_count, "
                f"       ROUND(SUM(de.kwh), 3) AS total_kwh "
                f"FROM {TABLE_POWER_ENERGY_DAILY} de "
                f"WHERE NOT EXISTS (SELECT 1 FROM {TABLE_POWER_METER_CONFIGS} mc "
                f"  WHERE mc.entity_id = de.entity_id) "
                f"GROUP BY de.entity_id ORDER BY de.entity_id"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def load_archived_configs(self) -> list[dict]:
        """回收站列表：已取消登记（归档）的配置。

        用 _is_enabled 宽容判定，避免历史脏值（'0' 字符串 / NULL）导致
        归档项被误判为"生效"而从回收站消失。
        """
        return [c for c in self.load_configs(include_archived=True) if not _is_enabled(c)]

    def restore_all_archived(self) -> list[dict]:
        """一键还原回收站中的**全部**登记，返回已恢复的配置列表。

        仅做 DB 层状态翻转；实体注册由调用方在事件循环中完成
        （register_entities 涉及平台 add_cb，不能放 executor）。
        """
        self.invalidate_configs_cache()
        archived = self.load_archived_configs()
        if not archived:
            return []
        conn = _open_db(self._db_path)
        try:
            conn.execute(
                f"UPDATE {TABLE_POWER_METER_CONFIGS} SET enabled = 1, updated_at = ? "
                f"WHERE COALESCE(CAST(enabled AS TEXT), '1') IN ('0', 'false', 'no', '')",
                (_now_str(),),
            )
            conn.commit()
        finally:
            conn.close()
        # 重新读取以带上最新字段，便于调用方注册实体
        return [self.find_config(c["entity_id"]) or c for c in archived]

    # ---------- 日表读写（DB 同步） ---------- #
    def _get_day_row(self, entity_id: str, date: str) -> float:
        if not self._db_path:
            return 0.0
        conn = _open_db(self._db_path)
        try:
            row = conn.execute(
                f"SELECT kwh FROM {TABLE_POWER_ENERGY_DAILY} WHERE entity_id = ? AND date = ?",
                (entity_id, date),
            ).fetchone()
            return float(row[0]) if row else 0.0
        finally:
            conn.close()

    def _persist_day(self, cfg: dict, date: str, kwh: float,
                     conn: sqlite3.Connection | None = None,
                     commit: bool = True) -> None:
        """把某日累计写入日表（UPSERT）。kwh 保留 3 位小数。

        daily_entity_id（日用电量实体）随行落库，便于前端按实体查询；
        若传入的 cfg 未带该键（旧调用方/内存缓存），则以配置表当前值为准，
        避免写空覆盖已登记的值。

        可选传入 `conn`（批量落盘复用同一连接），此时 commit=False 由调用方统一提交。
        """
        entity_id = cfg.get("entity_id") or ""
        daily_entity_id = cfg.get("daily_entity_id")
        if daily_entity_id is None:
            cur = self._config_of(entity_id) or {}
            daily_entity_id = cur.get("daily_entity_id", "")
        own = conn is None
        if own:
            conn = _open_db(self._db_path)
        try:
            conn.execute(
                f"""INSERT INTO {TABLE_POWER_ENERGY_DAILY}
                    (entity_id, device_name, room, date, kwh, daily_entity_id, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(entity_id, date) DO UPDATE SET
                      kwh = excluded.kwh,
                      daily_entity_id = excluded.daily_entity_id,
                      updated_at = excluded.updated_at""",
                (entity_id, cfg.get("device_name", ""), cfg.get("room", ""),
                 date, round(kwh, 3), daily_entity_id or "", _now_str()),
            )
            if commit:
                conn.commit()
        finally:
            if own:
                conn.close()

    def _sum_before(self, entity_id: str, prefix: str, date: str,
                    conn: sqlite3.Connection | None = None) -> float:
        """统计 date 之前（< date 且以 prefix 开头）的历史累计，用于月/年基数。"""
        if not self._db_path:
            return 0.0
        own = conn is None
        if own:
            conn = _open_db(self._db_path)
        try:
            row = conn.execute(
                f"SELECT COALESCE(SUM(kwh), 0) FROM {TABLE_POWER_ENERGY_DAILY} "
                f"WHERE entity_id = ? AND date LIKE ? AND date < ?",
                (entity_id, prefix + "%", date),
            ).fetchone()
            return float(row[0]) if row else 0.0
        finally:
            if own:
                conn.close()

    def recompute_bases(self, cfg: dict, date: str,
                        conn: sqlite3.Connection | None = None) -> None:
        """重算月/年基数（本月/本年 < date 的日数据总和）。"""
        st = self._meters.get(cfg["entity_id"])
        if not st:
            return
        month_prefix = date[:7]
        year_prefix = date[:4]
        st["month_base"] = self._sum_before(cfg["entity_id"], month_prefix, date, conn=conn)
        st["year_base"] = self._sum_before(cfg["entity_id"], year_prefix, date, conn=conn)

    # ---------- 日/月/年列表缓存 ---------- #
    def _rebuild_lists(self, entity_id: str, st: dict,
                       conn: sqlite3.Connection | None = None) -> None:
        """从日表重建日/月/年列表缓存（仅计 kwh>0 的行，无数据日期不占位）。

        在 60s 落盘与跨日重置后调用（executor 线程）；缓存缺失时
        period_list_of 会在实体刷新时懒重建兜底（覆盖重启后首个刷新）。
        """
        day_items: list[dict] = []
        month_acc: dict[str, float] = {}
        year_acc: dict[str, float] = {}
        if self._db_path:
            own = conn is None
            if own:
                conn = _open_db(self._db_path)
            try:
                rows = conn.execute(
                    f"SELECT date, kwh FROM {TABLE_POWER_ENERGY_DAILY} "
                    "WHERE entity_id = ? AND kwh > 0 ORDER BY date",
                    (entity_id,),
                ).fetchall()
            finally:
                if own:
                    conn.close()
            for date, kwh in rows:
                v = float(kwh)
                day_items.append({"day": date, "usage": round(v, 3)})
                m = date[:7]
                month_acc[m] = month_acc.get(m, 0.0) + v
                y = date[:4]
                year_acc[y] = year_acc.get(y, 0.0) + v
        st["_lists"] = {
            "day": day_items,
            "month": [{"month": m, "usage": round(v, 3)}
                      for m, v in sorted(month_acc.items())],
            "year": [{"year": y, "usage": round(v, 3)}
                     for y, v in sorted(year_acc.items())],
        }

    def period_list_of(
        self, entity_id: str, field: str, key: str, value: float
    ) -> list[dict[str, object]]:
        """返回某实体的日/月/年列表：缓存 + 当前周期实时值并入尾项。"""
        st = self._meters.get(entity_id)
        if not st:
            return []
        if "_lists" not in st:
            self._rebuild_lists(entity_id, st)
        return _merge_period_list(st["_lists"].get(field, []), field, key, value)

    # ---------- 运行时状态 ---------- #
    def state_of(self, entity_id: str) -> dict:
        """返回某功率实体当前累计（daily 内存实时 / monthly / yearly 由基数+实时算）。"""
        st = self._meters.get(entity_id)
        if not st:
            return {"date": _today_str(), "daily": 0.0, "monthly": 0.0, "yearly": 0.0}
        return {
            "date": st["date"],
            "daily": st["cur"],
            "monthly": st["month_base"] + st["cur"],
            "yearly": st["year_base"] + st["cur"],
        }

    def _new_meter_state(self, cfg: dict) -> dict:
        date = _today_str()
        base = self._get_day_row(cfg["entity_id"], date)
        st = {
            "date": date,
            "cur": base,          # 今日累计（从日表上次落盘恢复）
            "month_base": 0.0,
            "year_base": 0.0,
            "last_ts": None,
            "last_power_kw": None,
            "last_persist": None,
            "sensors": {},
        }
        self._meters[cfg["entity_id"]] = st
        self.recompute_bases(cfg, date)
        return st

    # ---------- 实体注册 ---------- #
    def register_entities(self, cfg: dict) -> None:
        add_cb = self._hass.data.get(DOMAIN, {}).get("async_add_sensor")
        if not add_cb:
            raise ValueError("sensor 平台未就绪")
        daily = PowerDailySensor(self, cfg)
        monthly = PowerMonthlySensor(self, cfg)
        yearly = PowerYearlySensor(self, cfg)
        st = self._meters.get(cfg["entity_id"]) or self._new_meter_state(cfg)
        st["sensors"] = {"daily": daily, "monthly": monthly, "yearly": yearly}
        add_cb([daily, monthly, yearly])
        # add 后 hass 可能尚未立即附加，首次刷新失败不影响后续 tick 刷新
        for s in (daily, monthly, yearly):
            try:
                s.refresh_from_mgr()
            except Exception as exc:
                _LOGGER.debug("power_energy.py:865 忽略异常: %s", exc)

    def unregister_entities(self, cfg: dict) -> None:
        st = self._meters.get(cfg["entity_id"])
        if not st:
            return
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(self._hass)
        for name, ent in st["sensors"].items():
            eid = getattr(ent, "entity_id", None)
            if eid:
                try:
                    reg.async_remove(eid)
                except Exception as exc:
                    _LOGGER.debug("power_energy.py:879 忽略异常: %s", exc)
                self._hass.states.async_remove(eid)
        self._meters.pop(cfg["entity_id"], None)

    # ---------- 启动恢复 ---------- #
    def restore_all(self) -> None:
        """启动/重载时恢复全部已登记（生效中）功率实体。

        已归档（enabled=0）的登记不注册实体，但仍保留在配置表中，
        随时可从数据浏览器「回收站」恢复。
        """
        self.restore_from(self.load_configs())

    def restore_from(self, configs: list[dict]) -> None:
        """按已读出的配置注册实体（调用方保证在事件循环线程执行）。"""
        for cfg in configs:
            if not cfg.get("enabled"):
                continue
            try:
                self.register_entities(cfg)
            except Exception:
                _LOGGER.exception("[power] 恢复功率计量失败 %s", cfg.get("entity_id"))
        _LOGGER.info("[power] 已恢复 %d 个功率计量登记", len(configs))

    # ---------- 积分采样 ---------- #
    async def _tick(self, now=None) -> None:
        now_dt = datetime.now()
        date = now_dt.strftime("%Y-%m-%d")
        # 读配置走 executor：_tick 跑在事件循环线程，同步查库（尤其建表/UPDATE）
        # 遇到 database is locked 会把整个 HA 卡住 30 秒。
        try:
            configs = await self._hass.async_add_executor_job(self.get_active_configs_cached)
        except Exception:
            _LOGGER.debug("[power] 读取配置失败", exc_info=True)
            return
        if not configs:
            # 登记被清空/全部归档：停掉 30s 采样，不再空转查库
            self._stop_timer()
            _LOGGER.info("[power] 无有效登记，已停止 30s 采样")
            return
        # 跨日切换（落盘昨日 + 恢复今日累计 + 重算基数）也放 executor：
        # 午夜时它与「午夜拆分」同时发生，留在事件循环里容易被锁住
        try:
            await self._hass.async_add_executor_job(self._rollover, configs, date)
        except Exception:
            _LOGGER.debug("[power] 跨日切换失败", exc_info=True)
        for cfg in configs:
            if not cfg.get("enabled"):
                continue
            eid = cfg["entity_id"]
            st = self._meters.get(eid)
            if not st:
                self._new_meter_state(cfg)
                st = self._meters[eid]
            try:
                self._sample_one(cfg, st, now_dt, date)
            except Exception:
                _LOGGER.warning("[power] 采样失败 %s", eid, exc_info=True)
        # 定期落盘（内存累计 → 日表）：距上次落盘 ≥60s 才执行一次
        if getattr(self, "_last_persist_mono", None) is None or \
           (now_dt - self._last_persist_mono).total_seconds() >= PERSIST_SECONDS:
            self._last_persist_mono = now_dt
            await self._hass.async_add_executor_job(self._persist_all, date, configs)

    def _rollover(self, configs: list[dict], date: str) -> None:
        """跨日切换（executor 内执行）：落盘昨日、恢复今日累计、重算月/年基数。

        与原先 `_sample_one` 里的跨日分支一致，只是把 DB 操作移出事件循环；
        `_sample_one` 里仍保留同样的兜底分支（此时 date 已对齐，不会再触发）。
        """
        for cfg in configs:
            eid = cfg.get("entity_id") or ""
            st = self._meters.get(eid)
            if not st or st.get("date") == date:
                continue
            try:
                self._persist_day(cfg, st["date"], st["cur"])
                st["date"] = date
                st["cur"] = self._get_day_row(eid, date)
                st["last_ts"] = None
                st["last_power_kw"] = None
                self.recompute_bases(cfg, date)
            except Exception:
                _LOGGER.debug("[power] 跨日切换失败 %s", eid, exc_info=True)

    def _sample_one(self, cfg: dict, st: dict, now_dt: datetime, date: str) -> None:
        eid = cfg["entity_id"]
        # 跨日：先落盘昨日，重置今日
        if st["date"] != date:
            self._persist_day(cfg, st["date"], st["cur"])
            st["date"] = date
            st["cur"] = self._get_day_row(eid, date)  # 今日已落盘值（重启后为 0）
            st["last_ts"] = None
            st["last_power_kw"] = None
            self.recompute_bases(cfg, date)

        state = self._hass.states.get(eid)
        if not state or state.state in ("unavailable", "unknown", "", None):
            st["last_ts"] = None
            st["last_power_kw"] = None
            return

        try:
            value = float(state.state)
        except (TypeError, ValueError):
            st["last_ts"] = None
            st["last_power_kw"] = None
            return

        unit = cfg.get("unit") or state.attributes.get("unit_of_measurement") or "W"
        kw = _power_to_kw(value, unit)

        if st["last_ts"] is None:
            # 首次采样仅建立基线
            st["last_ts"] = now_dt
            st["last_power_kw"] = kw
            return

        elapsed = (now_dt - st["last_ts"]).total_seconds()
        if elapsed <= 0 or elapsed > GAP_DROP_SECONDS:
            # 异常间隔（时钟回拨 / 停机空窗）丢弃
            st["last_ts"] = now_dt
            st["last_power_kw"] = kw
            return

        st["cur"] += kw * elapsed / 3600.0
        st["last_ts"] = now_dt
        st["last_power_kw"] = kw

        # 实时刷新 3 个实体
        for name, ent in list(st["sensors"].items()):
            try:
                ent.refresh_from_mgr()
            except Exception as exc:
                _LOGGER.debug("power_energy.py:971 忽略异常: %s", exc)

    def _persist_all(self, date: str, configs: list[dict] | None = None) -> None:
        """定期落盘：一个连接、一次提交完成全部计量表（不再每个计量各开 5 个连接）。"""
        if not self._db_path or not self._meters:
            return
        if configs is None:
            configs = self.load_configs()
        cfg_by_eid = {
            str(c.get("entity_id") or ""): c
            for c in configs if c.get("entity_id")
        }
        if not cfg_by_eid:
            return
        conn = _open_db(self._db_path)
        try:
            for eid, st in list(self._meters.items()):
                cfg_row = cfg_by_eid.get(eid)
                if not cfg_row:
                    continue
                self._persist_day(cfg_row, st["date"], st["cur"], conn=conn, commit=False)
                # 顺带重算月/年基数（date 已是最新）
                self.recompute_bases(cfg_row, st["date"], conn=conn)
                # 重建日/月/年列表缓存（当前日期行刚已落盘）
                self._rebuild_lists(eid, st, conn=conn)
            conn.commit()
        finally:
            conn.close()

    def _config_of(self, entity_id: str) -> dict | None:
        for cfg in self.load_configs():
            if cfg["entity_id"] == entity_id:
                return cfg
        return None

    # ---------- 生命周期 ---------- #
    async def async_start(self) -> None:
        """启动：恢复登记实体并开始定时采样。

        注意：register_entities 内部通过平台 add_cb 注册实体，
        add_cb 必须在事件循环线程中调用（不能放入 executor），
        否则会报 "loop is not the running loop" / coroutine never awaited。
        建表/迁移先丢到 executor 完成，避免启动时在事件循环里跑写操作。

        **没有登记任何功率实体时直接跳过**：不注册实体、不启动 30s 采样，
        这样未启用「用电计量」的用户完全不会碰这个模块的库。
        """
        try:
            await self._hass.async_add_executor_job(ensure_tables, self._db_path)
            configs = await self._hass.async_add_executor_job(self.load_configs)
        except Exception:
            _LOGGER.debug("[power] 用电计量初始化失败", exc_info=True)
            configs = []
        if not configs:
            _LOGGER.info("[power] 未配置用电计量，跳过启动（不启动 30s 采样）")
            return
        self.restore_from(configs)
        self.ensure_timer()

    def ensure_timer(self) -> None:
        """按需启动 30 秒采样定时器（已有则跳过）。"""
        if getattr(self, "_unsub", None):
            return
        self._unsub = async_track_time_interval(
            self._hass, self._tick, timedelta(seconds=SAMPLE_SECONDS)
        )

    def _stop_timer(self) -> None:
        unsub = getattr(self, "_unsub", None)
        if unsub:
            try:
                unsub()
            except Exception:
                pass
            self._unsub = None

    async def async_stop(self) -> None:
        # 停止前把内存累计落盘一次（没有登记时 _persist_all 内部也会直接返回）
        try:
            await self._hass.async_add_executor_job(self._persist_all, _today_str())
        except Exception as exc:
            _LOGGER.debug("power_energy.py:1009 忽略异常: %s", exc)
        self._stop_timer()
