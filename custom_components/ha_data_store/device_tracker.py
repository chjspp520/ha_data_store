"""「一生足迹」device_tracker 平台：实时定位（最新点）。

每个配置一个 `device_tracker.hds_footprint_<id>`：
  · 坐标 = 该 user 最新一个点（`ORDER BY ts DESC LIMIT 1`）；
  · 精度照实显示（`gps_accuracy`），属性里标 `accuracy_ok`；
  · 没有新点时保持最后位置（不置 unknown），属性给 `stale_minutes`；
  · 由 `FOOTPRINT_SIGNAL_DATA` 广播驱动，`ts` 没变不重复写 state（避免写爆 recorder）。
"""
from __future__ import annotations

import logging
import sqlite3
import time

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    FOOTPRINT_SIGNAL_DATA,
    TABLE_FOOTPRINT_CONFIGS,
    TABLE_FOOTPRINT_POINTS,
)
from .footprint_entities import _force_entity_id, footprint_device_info

_LOGGER = logging.getLogger(__name__)

# 精度 ≤ 该值（米）视为可信；只写属性，不过滤坐标
ACCURACY_OK_M = 100


def _load_enabled_configs(db_path: str) -> list[dict]:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(
            f"SELECT * FROM {TABLE_FOOTPRINT_CONFIGS} WHERE enabled = 1 ORDER BY id"
        ).fetchall()]
    finally:
        conn.close()


def _latest_point(db_path: str, user: str) -> dict | None:
    """该 user 最新一个点（依赖索引 ix_fp_points_user_ts）。"""
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            f"SELECT ts, datetime, lon, lat, acc, speed, transport, district "
            f"FROM {TABLE_FOOTPRINT_POINTS} WHERE user = ? ORDER BY ts DESC LIMIT 1",
            (user,),
        ).fetchone()
        return dict(row) if row else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _count_points(db_path: str, user: str) -> int:
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        return int(conn.execute(
            f"SELECT COUNT(*) FROM {TABLE_FOOTPRINT_POINTS} WHERE user = ?", (user,)
        ).fetchone()[0])
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


class FootprintTracker(TrackerEntity):
    """某人当前最新位置。"""

    _attr_has_entity_name = True
    _attr_name = "定位"
    _attr_icon = "mdi:crosshairs-gps"
    _attr_source_type = SourceType.GPS
    _attr_should_poll = False

    def __init__(self, hass: HomeAssistant, db_path: str, cfg: dict) -> None:
        self._hass = hass
        self._db_path = db_path
        self._user = str(cfg.get("user") or "")
        self._cfg_id = str(cfg.get("id") or "")
        self._attr_unique_id = f"{DOMAIN}_fp_track_{self._cfg_id}"
        self._attr_suggested_object_id = f"hds_footprint_{self._cfg_id}"
        self._forced_entity_id = f"device_tracker.hds_footprint_{self._cfg_id}"
        self._attr_device_info = footprint_device_info(hass)
        self._last_ts: int | None = None
        self._unsub = None
        self._attr_latitude = None
        self._attr_longitude = None
        self._attr_location_accuracy = 0
        self._attr_extra_state_attributes = {}

    # ------------------------------------------------------------------ #
    #  HA 生命周期                                                        #
    # ------------------------------------------------------------------ #
    async def async_added_to_hass(self) -> None:
        self._async_force_entity_id()
        self._unsub = async_dispatcher_connect(
            self._hass, FOOTPRINT_SIGNAL_DATA, self._on_signal
        )
        await self._async_refresh()

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub:
            try:
                self._unsub()
            except Exception:  # noqa: BLE001
                pass
            self._unsub = None

    @callback
    def _on_signal(self, *args) -> None:
        # dispatcher 会带 payload（如 {'users': [...], 'dates': [...]}），
        # 这里忽略即可——不能只收 self，否则每次广播都抛 TypeError
        self._hass.async_create_task(self._async_refresh())

    def _async_force_entity_id(self) -> None:
        """把已注册的 tracker id 修正为 device_tracker.hds_footprint_<id>。"""
        _force_entity_id(
            self._hass, "device_tracker", self._attr_unique_id, self._forced_entity_id
        )

    # ------------------------------------------------------------------ #
    #  刷新                                                              #
    # ------------------------------------------------------------------ #
    async def _async_refresh(self) -> None:
        point = await self._hass.async_add_executor_job(
            _latest_point, self._db_path, self._user
        )
        if not point:
            return
        try:
            ts = int(point["ts"])
            lon = float(point["lon"])
            lat = float(point["lat"])
        except (TypeError, ValueError):
            return
        if self._last_ts == ts:
            return  # 最新点没变，不重复写 state

        self._last_ts = ts
        self._attr_latitude = lat
        self._attr_longitude = lon
        acc = point.get("acc")
        accuracy = int(round(float(acc))) if acc is not None else 0
        self._attr_location_accuracy = max(0, accuracy)

        total = await self._hass.async_add_executor_job(
            _count_points, self._db_path, self._user
        )
        attrs: dict = {
            "ts": ts,
            "time": point.get("datetime") or "",
            "config_id": self._cfg_id,
            "user": self._user,
            "point_total": total,
            "stale_minutes": max(0, int((time.time() - ts) / 60)),
            "accuracy_ok": bool(accuracy and accuracy <= ACCURACY_OK_M),
        }
        if point.get("speed") is not None:
            attrs["speed"] = round(float(point["speed"]), 1)
        if point.get("transport"):
            attrs["transport"] = point["transport"]
        if point.get("district"):
            attrs["district"] = point["district"]
        self._attr_extra_state_attributes = attrs
        self.async_write_ha_state()


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    db_path = str(hass.data.get(DOMAIN, {}).get("db_path") or "")
    if not db_path:
        _LOGGER.warning("[footprint] device_tracker 未就绪（缺少 db_path）")
        return
    hass.data.setdefault(DOMAIN, {})["async_add_footprint_trackers"] = async_add_entities
    try:
        configs = await hass.async_add_executor_job(_load_enabled_configs, db_path)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("[footprint] 读取配置失败: %s", exc)
        return
    store = hass.data[DOMAIN].setdefault("footprint_trackers", {})
    entities = []
    for cfg in configs:
        if not cfg.get("user"):
            continue
        ent = FootprintTracker(hass, db_path, cfg)
        store[str(cfg["id"])] = ent
        entities.append(ent)
    if entities:
        async_add_entities(entities)


async def async_sync_tracker(hass: HomeAssistant, db_path: str, cfg: dict) -> None:
    """配置保存后同步 tracker（动态增删，无需重启）。"""
    store = hass.data.setdefault(DOMAIN, {}).setdefault("footprint_trackers", {})
    old = store.pop(str(cfg.get("id")), None)
    if old is not None:
        try:
            await old.async_remove(force_remove=True)
        except Exception:  # noqa: BLE001
            pass
    if not cfg.get("enabled") or not cfg.get("user"):
        return
    add = hass.data[DOMAIN].get("async_add_footprint_trackers")
    if add is None:
        _LOGGER.info(
            "[footprint] device_tracker 平台未就绪，下次启动创建 id=%s", cfg.get("id")
        )
        return
    ent = FootprintTracker(hass, db_path, cfg)
    store[str(cfg["id"])] = ent
    add([ent])


async def async_remove_tracker(hass: HomeAssistant, cfg_id: str) -> None:
    store = hass.data.setdefault(DOMAIN, {}).setdefault("footprint_trackers", {})
    ent = store.pop(str(cfg_id), None)
    if ent is not None:
        try:
            await ent.async_remove(force_remove=True)
        except Exception:  # noqa: BLE001
            pass
