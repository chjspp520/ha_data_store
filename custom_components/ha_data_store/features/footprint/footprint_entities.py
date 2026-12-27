"""一生足迹的实体：设备「一生足迹」+ 1 个日期实体 + 每人 1 个数据传感器。

- 日期实体 `date.hds_footprint_date`：查询哪天（默认今日，跨日 00:00:00 无条件重置）；
- 数据传感器 `sensor.hds_<config_id>`：显示「日期实体所指那天」的里程（km，1 位小数）；
- 日期变化 / 数据重算完成 → dispatcher 广播 → 所有传感器立即刷新。
"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import logging
import sqlite3
from datetime import date as date_cls
from datetime import datetime, timedelta

from homeassistant.components.date import DateEntity
from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.network import get_url
from homeassistant.helpers.restore_state import RestoreEntity

from ...const import (
    DEFAULT_TIMEZONE,
    DOMAIN,
    FOOTPRINT_DATE_UNIQUE_ID,
    MANAGER_PATH,
    FOOTPRINT_DEVICE_IDENT,
    FOOTPRINT_DEVICE_MANUFACTURER,
    FOOTPRINT_DEVICE_NAME,
    FOOTPRINT_SENSOR_PREFIX,
    FOOTPRINT_SIGNAL_DATA,
    FOOTPRINT_SIGNAL_DATE,
    TABLE_FOOTPRINT_CONFIGS,
    TABLE_FOOTPRINT_DAILY,
)

_LOGGER = logging.getLogger(__name__)


# =========================================================================== #
#  本地查询（不 import footprint.py，避免循环依赖）                              #
# =========================================================================== #
def _load_enabled_configs(db_path: str) -> list[dict]:
    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(
            f"SELECT * FROM {TABLE_FOOTPRINT_CONFIGS} WHERE enabled = 1 ORDER BY id"
        ).fetchall()]
    finally:
        conn.close()


def _query_day_bundle(db_path: str, user: str, day: str) -> tuple[dict | None, list]:
    """一次取出当天日汇总 + 当天全部点。

    点格式（实体属性展示用）：
        {"time": "07:21:49", "coord": "经度,纬度,海拔", "accuracy": 14.2}
      · coord：经纬度 6 位小数、海拔 1 位；没有海拔时只给 2 段（不留空段）；
      · accuracy：数字（1 位小数）；没有精度时省略该字段。
    """
    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            f"SELECT * FROM {TABLE_FOOTPRINT_DAILY} WHERE user = ? AND date = ?", (user, day)
        ).fetchone()
        rows = conn.execute(
            "SELECT datetime, lon, lat, alt, acc, speed, transport, district "
            "FROM footprint_points WHERE user = ? AND date = ? ORDER BY ts, id",
            (user, day),
        ).fetchall()
        points = []
        for item in rows:
            stamp = (item["datetime"] or "").split(" ")[-1]
            coord = f"{float(item['lon']):.6f},{float(item['lat']):.6f}"
            if item["alt"] is not None:
                coord += f",{float(item['alt']):.1f}"
            entry = {"time": stamp, "coord": coord}
            if item["acc"] is not None:
                entry["accuracy"] = round(float(item["acc"]), 1)
            if item["district"]:
                entry["district"] = item["district"]
            if item["speed"] is not None:
                entry["speed"] = round(float(item["speed"]), 1)
            if item["transport"]:
                entry["transport"] = item["transport"]
            points.append(entry)
        return dict(row) if row else None, points
    finally:
        conn.close()


def _today(hass: HomeAssistant) -> date_cls:
    tz = int(hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE))
    return (datetime.utcnow() + timedelta(hours=tz)).date()


def _today_str(hass: HomeAssistant) -> str:
    return _today(hass).isoformat()


def footprint_device_info(hass: HomeAssistant | None = None) -> DeviceInfo:
    """设备「一生足迹」。

    ⚠️ 不能传 `config_entry_id`（DeviceInfo 没有这个字段，会直接 TypeError 让 date 平台加载失败）；
    实体注册时 HA 会按当前 config entry 自动把设备关联到集成下。

    `configuration_url` 指向 db_viewer 的「纯地图」模式（`?fp_map_only=1`）：
    前端注入的 `footprint-embed.js` 会拦截「访问」点击，改用 HA 页面内的 iframe
    悬浮窗显示，**不会整页跳转**。必须是 http(s) 绝对地址（HA 会校验），
    取不到 URL 时就不设（只少了「访问」按钮，不影响实体）。
    """
    kwargs: dict = {
        "identifiers": {(DOMAIN, FOOTPRINT_DEVICE_IDENT)},
        "name": FOOTPRINT_DEVICE_NAME,
        "manufacturer": FOOTPRINT_DEVICE_MANUFACTURER,
        "model": "一生足迹",
    }
    if hass is not None:
        try:
            base = get_url(hass)
        except Exception:  # noqa: BLE001  # 内部/外部 URL 都没配时会抛
            base = ""
        if base:
            kwargs["configuration_url"] = f"{base.rstrip('/')}{MANAGER_PATH}?fp_map_only=1"
    return DeviceInfo(**kwargs)


# =========================================================================== #
#  日期实体                                                                     #
# =========================================================================== #
def _force_entity_id(hass: HomeAssistant, platform: str, unique_id: str, target: str) -> None:
    """把已注册实体改名到 target（目标被别的实体占用时保留原样并告警）。"""
    try:
        registry = er.async_get(hass)
        current = registry.async_get_entity_id(platform, DOMAIN, unique_id)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("[footprint] 读取实体注册表失败: %s", exc)
        return
    if not current or current == target:
        return
    if registry.async_get(target):
        _LOGGER.warning("[footprint] 目标实体 id %s 已被占用，保留 %s", target, current)
        return
    try:
        registry.async_update_entity(current, new_entity_id=target)
        _LOGGER.info("[footprint] 实体 id 已修正：%s → %s", current, target)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("[footprint] 修正实体 id 失败（%s）: %s", current, exc)


class FootprintDateEntity(DateEntity, RestoreEntity):
    """查询日期（全局一个）。"""

    _attr_has_entity_name = True
    _attr_name = "查询日期"
    _attr_icon = "mdi:calendar-search"
    _attr_unique_id = FOOTPRINT_DATE_UNIQUE_ID
    _attr_suggested_object_id = "hds_footprint_date"
    _forced_entity_id = "date.hds_footprint_date"

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._attr_device_info = footprint_device_info(hass)
        self._value: date_cls = _today(hass)
        self._unsub_midnight = None

    # ------------------------------------------------------------------ #
    #  HA 接口                                                            #
    # ------------------------------------------------------------------ #
    @property
    def native_value(self) -> date_cls:
        return self._value

    @property
    def native_min_value(self) -> date_cls:
        return date_cls(2000, 1, 1)

    @property
    def native_max_value(self) -> date_cls:
        return _today(self._hass)

    async def async_set_value(self, value: date_cls) -> None:
        self._value = value
        self._hass.data.setdefault(DOMAIN, {})["footprint_query_date"] = value.isoformat()
        self.async_write_ha_state()
        async_dispatcher_send(self._hass, FOOTPRINT_SIGNAL_DATE, value.isoformat())

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        _force_entity_id(self._hass, "date", self._attr_unique_id, self._forced_entity_id)
        last = await self.async_get_last_state()
        if last is not None and last.state:
            try:
                self._value = date_cls.fromisoformat(last.state)
            except ValueError:
                self._value = _today(self._hass)
        self._hass.data.setdefault(DOMAIN, {})["footprint_query_date"] = self._value.isoformat()
        self._hass.data[DOMAIN]["footprint_date_entity"] = self
        self._unsub_midnight = async_track_time_change(
            self._hass, self._async_midnight, hour=0, minute=0, second=0
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_midnight is not None:
            self._unsub_midnight()
            self._unsub_midnight = None
        self._hass.data.get(DOMAIN, {}).pop("footprint_date_entity", None)

    # ------------------------------------------------------------------ #
    #  跨日：无条件重置为今天                                                #
    # ------------------------------------------------------------------ #
    async def _async_midnight(self, now=None) -> None:
        today = _today(self._hass)
        changed = today != self._value
        self._value = today
        self._hass.data.setdefault(DOMAIN, {})["footprint_query_date"] = today.isoformat()
        if changed:
            self.async_write_ha_state()
        async_dispatcher_send(self._hass, FOOTPRINT_SIGNAL_DATE, today.isoformat())


# =========================================================================== #
#  数据传感器                                                                   #
# =========================================================================== #
class FootprintDaySensor(SensorEntity):
    """某人某天的里程（km）+ 当天全部点。"""

    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = "km"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:map-marker-path"
    # points 一天可能几千个点，不进 recorder（否则撑爆 16KB 属性上限）；
    # state machine 里仍完整可读，模板/卡片/自动化都能直接取。
    _attr_unrecorded_attributes = frozenset({"points"})

    def __init__(self, hass: HomeAssistant, db_path: str, cfg: dict) -> None:
        self._hass = hass
        self._db_path = db_path
        self._user = str(cfg.get("user") or "")
        self._cfg_id = str(cfg.get("id") or "")
        self._attr_name = str(cfg.get("name") or self._cfg_id)
        self._attr_unique_id = f"{DOMAIN}_fp_{self._cfg_id}"
        self._attr_suggested_object_id = f"hds_footprint_{self._cfg_id}"
        # 强制实体 id：sensor.hds_footprint_<id>（旧版 hds_<id> / 拼音长名都会迁移）
        self._forced_entity_id = f"sensor.hds_footprint_{self._cfg_id}"
        self._attr_device_info = footprint_device_info(hass)
        self._attr_native_value = 0.0
        self._attr_extra_state_attributes = {
            "date": "", "point_count": 0, "distance_m": 0,
            "has_data": False, "user": self._user, "config_id": self._cfg_id,
        }
        self._unsubs: list = []
        self._refresh_lock = False

    # ------------------------------------------------------------------ #
    #  HA 生命周期                                                        #
    # ------------------------------------------------------------------ #
    async def async_added_to_hass(self) -> None:
        # 先设 unit 再迁 entity_id：迁移瞬间 recorder 会读实体属性，
        # 读不到 unit 就会报「unit (None) cannot be converted to km」
        self._attr_native_unit_of_measurement = "km"
        self._attr_suggested_unit_of_measurement = "km"
        self._async_force_entity_id()
        self._unsubs.append(async_dispatcher_connect(
            self._hass, FOOTPRINT_SIGNAL_DATE, self._on_signal))
        self._unsubs.append(async_dispatcher_connect(
            self._hass, FOOTPRINT_SIGNAL_DATA, self._on_signal))
        await self._async_refresh()

    def _async_force_entity_id(self) -> None:
        """把已注册的传感器 id 修正为 sensor.hds_footprint_<config_id>。

        `_attr_suggested_object_id` 只对「首次注册」生效；旧版按「设备名 + 实体名」
        生成过 sensor.yi_sheng_zu_ji_me 这类拼音 id、或 sensor.hds_<id> 短名，
        这里统一显式改名迁移。目标 id 被别的实体占用时保留原样并告警，不抢占。
        """
        _force_entity_id(self._hass, "sensor", self._attr_unique_id, self._forced_entity_id)

    async def async_will_remove_from_hass(self) -> None:
        for unsub in self._unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._unsubs.clear()

    @callback
    def _on_signal(self, *args) -> None:
        self._hass.async_create_task(self._async_refresh())

    # ------------------------------------------------------------------ #
    #  刷新                                                               #
    # ------------------------------------------------------------------ #
    async def _async_refresh(self) -> None:
        if self._refresh_lock:
            return
        self._refresh_lock = True
        try:
            # 兜底：实体迁移/重建时可能丢掉 unit（recorder 会报
            # 「unit (None) cannot be converted to km」），每次刷新显式设回
            self._attr_native_unit_of_measurement = "km"
            self._attr_suggested_unit_of_measurement = "km"
            day = str(self._hass.data.get(DOMAIN, {}).get("footprint_query_date")
                      or _today_str(self._hass))
            row, points = await self._hass.async_add_executor_job(
                _query_day_bundle, self._db_path, self._user, day
            )
            distance_m = float(row["distance_m"] or 0) if row else 0.0
            # 地铁补全段里程（单独一列，不并入 distance_m）
            distance_subway_m = 0.0
            if row is not None:
                try:
                    distance_subway_m = float(row["distance_subway_m"] or 0)
                except (KeyError, IndexError, TypeError, ValueError):
                    distance_subway_m = 0.0
            # 按交通方式拆分的里程（v6.4.1）
            by_transport = {}
            for key in ("distance_walk_m", "distance_car_m", "distance_other_m",
                        "distance_gap_m"):
                val = 0.0
                if row is not None:
                    try:
                        val = float(row[key] or 0)
                    except (KeyError, IndexError, TypeError, ValueError):
                        val = 0.0
                by_transport[key] = round(val, 3)
            self._attr_native_value = round(distance_m / 1000, 1)
            self._attr_extra_state_attributes = {
                "date": day,
                "point_count": int(row["point_count"] or 0) if row else 0,
                "distance_m": round(distance_m, 3),
                "distance_subway_m": round(distance_subway_m, 3),
                "distance_total_m": round(distance_m + distance_subway_m, 3),
                **by_transport,
                "direct_m": round(float(row["direct_m"] or 0), 3) if row else 0.0,
                "start_time": row["start_time"] if row else "",
                "end_time": row["end_time"] if row else "",
                "start_lon": row["start_lon"] if row else None,
                "start_lat": row["start_lat"] if row else None,
                "end_lon": row["end_lon"] if row else None,
                "end_lat": row["end_lat"] if row else None,
                "has_data": bool(row),
                "user": self._user,
                "config_id": self._cfg_id,
                "updated_at": row["updated_at"] if row else "",
                "avg_speed_kmh": row["avg_speed_kmh"] if row else None,
                "max_speed_kmh": row["max_speed_kmh"] if row else None,
                "moving_minutes": row["moving_minutes"] if row else 0,
                "transports": row["transports"] if row else "",
                "regions": row["regions"] if row else "",
                # 当天全部轨迹点（按时间顺序）；不进 recorder
                "points": points,
                "point_total": len(points),
            }
            self.async_write_ha_state()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[footprint] 传感器刷新失败 id=%s: %s", self._cfg_id, exc)
        finally:
            self._refresh_lock = False


# =========================================================================== #
#  平台入口                                                                     #
# =========================================================================== #
async def async_setup_footprint_date(hass, entry, async_add_entities) -> None:
    """date 平台：创建查询日期实体（失败不影响 sensor 平台）。"""
    async_add_entities([FootprintDateEntity(hass)])


async def async_setup_footprint_sensors(hass, entry, async_add_entities) -> None:
    """sensor 平台：按配置创建数据传感器，并登记动态增删入口。"""
    db_path = hass.data.get(DOMAIN, {}).get("db_path", "")
    if not db_path:
        return
    hass.data.setdefault(DOMAIN, {})["async_add_footprint_sensors"] = async_add_entities
    try:
        configs = await hass.async_add_executor_job(_load_enabled_configs, db_path)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("[footprint] 读取配置失败: %s", exc)
        return
    store = hass.data[DOMAIN].setdefault("footprint_sensors", {})
    entities = []
    for cfg in configs:
        if not cfg.get("user"):
            continue
        ent = FootprintDaySensor(hass, db_path, cfg)
        store[str(cfg["id"])] = ent
        entities.append(ent)
    if entities:
        async_add_entities(entities)


async def async_sync_sensor(hass: HomeAssistant, db_path: str, cfg: dict) -> None:
    """配置保存后同步实体（改配置/停用/启用都不需要重启）。"""
    store = hass.data.setdefault(DOMAIN, {}).setdefault("footprint_sensors", {})
    old = store.pop(str(cfg.get("id")), None)
    if old is not None:
        try:
            await old.async_remove(force_remove=True)
        except Exception:  # noqa: BLE001
            pass
    if not cfg.get("enabled") or not cfg.get("user"):
        return
    add = hass.data[DOMAIN].get("async_add_footprint_sensors")
    if add is None:
        # sensor 平台尚未加载完成：下次启动会按配置重建
        _LOGGER.info("[footprint] sensor 平台未就绪，实体将在下次启动时创建 id=%s",
                     cfg.get("id"))
        return
    ent = FootprintDaySensor(hass, db_path, cfg)
    store[str(cfg["id"])] = ent
    add([ent])


async def async_remove_sensor(hass: HomeAssistant, cfg_id: str) -> None:
    store = hass.data.setdefault(DOMAIN, {}).setdefault("footprint_sensors", {})
    ent = store.pop(str(cfg_id), None)
    if ent is not None:
        try:
            await ent.async_remove(force_remove=True)
        except Exception:  # noqa: BLE001
            pass
