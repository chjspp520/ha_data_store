"""个人健康实体与管理器。

设备「个人健康」下每个启用用户一个 sensor：
- state = 最近一条样本时间（timestamp）
- attributes = 最近 7 天、每指标每天一个值的紧凑快照
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timedelta

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from ...const import DOMAIN
from . import store

_LOGGER = logging.getLogger(__name__)

DEVICE_IDENTIFIER = (DOMAIN, "personal_health")


def _device_info() -> DeviceInfo:
    return DeviceInfo(
        identifiers={DEVICE_IDENTIFIER},
        name="个人健康",
        manufacturer="HA数据统一存储系统",
        model="个人健康数据服务",
        entry_type=DeviceEntryType.SERVICE,
    )


def _signal(person_key: str) -> str:
    return f"{DOMAIN}_health_{person_key}"


def _entity_slug(person_key: str) -> str:
    """HA entity_id 只允许 ASCII；中文标识用短哈希兜底。"""
    slug = re.sub(r"[^a-z0-9_]+", "_", str(person_key or "").lower()).strip("_")
    if not slug:
        slug = "p_" + hashlib.md5(str(person_key).encode("utf-8")).hexdigest()[:6]
    return slug


class HealthPersonSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:account-heart"
    _unrecorded_attributes = frozenset({
        "range", "metrics", "values", "latest", "location", "cities_7d",
    })

    def __init__(self, hass: HomeAssistant, db_path: str, user: dict) -> None:
        self._hass = hass
        self._db_path = db_path
        self._person_key = user["person_key"]
        self._person_name = user.get("name") or self._person_key
        self._attr_name = self._person_name
        self._attr_unique_id = f"{DOMAIN}_health_{self._person_key}"
        self._attr_device_info = _device_info()
        self.entity_id = f"sensor.health_{_entity_slug(self._person_key)}"
        self._attr_native_value = None
        self._attr_extra_state_attributes = {
            "person": self._person_name,
            "person_key": self._person_key,
        }
        self._unsub = None
        self._timer_unsub = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._unsub = async_dispatcher_connect(
            self.hass, _signal(self._person_key), self._on_signal
        )
        self._timer_unsub = async_track_time_interval(
            self.hass, self._on_timer, timedelta(minutes=5)
        )
        await self.async_trigger_refresh()

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
        if self._timer_unsub:
            self._timer_unsub()
            self._timer_unsub = None
        await super().async_will_remove_from_hass()

    def _on_signal(self) -> None:
        # dispatcher 可能在非事件循环线程触发；add_job 是线程安全的
        self.hass.add_job(self.async_trigger_refresh)

    async def _on_timer(self, now=None) -> None:
        await self.async_trigger_refresh()

    async def async_trigger_refresh(self) -> None:
        try:
            snap = await self.hass.async_add_executor_job(
                store.person_snapshot, self._db_path, self._person_key, 7
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("[ph] 实体快照失败 person=%s", self._person_key, exc_info=True)
            return
        if snap:
            self.apply_snapshot(snap)

    def apply_snapshot(self, snap: dict) -> None:
        ts = snap.get("last_sample_ts")
        # epoch 是「字面墙钟当 UTC」：先取 UTC 墙钟，再挂本地时区，显示出来才是用户提交的时间
        self._attr_native_value = (
            datetime.utcfromtimestamp(int(ts)).replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
            if ts else None
        )
        self._attr_extra_state_attributes = {
            "person": snap.get("name") or self._person_name,
            "person_key": self._person_key,
            "updated_at": snap.get("updated_at"),
            "last_sample_at": snap.get("last_sample_at"),
            "range": snap.get("range") or [],
            "metrics": snap.get("metrics") or {},
            "values": snap.get("values") or {},
            "latest": snap.get("latest") or {},
            "location": snap.get("location"),
            "cities_7d": snap.get("cities_7d") or [],
            "counts": snap.get("counts") or {},
        }
        if self.hass is not None:
            self.async_write_ha_state()


class HealthEntityManager:
    """按 ph_users 同步实体；用户为 0 时移除设备。"""

    def __init__(self, hass: HomeAssistant, db_path: str) -> None:
        self.hass = hass
        self._db_path = db_path
        self._entities: dict[str, HealthPersonSensor] = {}
        self._started = False

    async def async_start(self) -> None:
        if self._started:
            return
        self._started = True
        # 等 sensor 平台注册完 async_add_sensor
        for _ in range(10):
            if self.hass.data.get(DOMAIN, {}).get("async_add_sensor"):
                break
            await asyncio.sleep(0.5)
        await self.async_reload()

    async def async_reload(self) -> None:
        try:
            users = await self.hass.async_add_executor_job(
                lambda: store.list_users(self._db_path, enabled_only=True)
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("[ph] 读取用户失败")
            return
        wanted = {u["person_key"]: u for u in users if u.get("enabled")}
        # 删除已不存在 / 已停用的实体
        for key in list(self._entities):
            if key not in wanted:
                await self._remove_entity(key)
        # 新增
        add_cb = self.hass.data.get(DOMAIN, {}).get("async_add_sensor")
        new_entities: list[HealthPersonSensor] = []
        for key, user in wanted.items():
            if key in self._entities:
                ent = self._entities[key]
                ent._attr_name = user.get("name") or key
                if getattr(ent, "hass", None) is not None:
                    try:
                        ent.async_write_ha_state()
                    except Exception:
                        pass
                continue
            if add_cb is None:
                _LOGGER.warning("[ph] sensor 平台未就绪，%s 待下次重载", key)
                continue
            ent = HealthPersonSensor(self.hass, self._db_path, user)
            self._entities[key] = ent
            new_entities.append(ent)
        if new_entities and add_cb is not None:
            add_cb(new_entities)
        if not self._entities:
            self._remove_device_if_empty()

    async def _remove_entity(self, person_key: str) -> None:
        ent = self._entities.pop(person_key, None)
        if ent is None:
            return
        eid = ent.entity_id
        try:
            reg = er.async_get(self.hass)
            if reg.async_get(eid) is not None:
                reg.async_remove(eid)
        except Exception:
            _LOGGER.debug("[ph] 移除实体注册失败 %s", eid, exc_info=True)
        try:
            self.hass.states.async_remove(eid)
        except Exception:
            pass
        try:
            await ent.async_remove(force_remove=True)
        except Exception:
            _LOGGER.debug("[ph] 移除实体失败 %s", eid, exc_info=True)

    def _remove_device_if_empty(self) -> None:
        if self._entities:
            return
        try:
            reg = dr.async_get(self.hass)
            entry_id = self.hass.data.get(DOMAIN, {}).get("entry_id") or ""
            dev = None
            # HA 2027.8 起 async_get_device(identifiers=...) 被移除；
            # 新 API 优先按 (identifier, config_entry_id) 查，再退回 async_get_devices。
            by_identifier = getattr(reg, "async_get_device_by_identifier", None)
            if by_identifier is not None and entry_id:
                dev = by_identifier(DEVICE_IDENTIFIER, entry_id)
            elif hasattr(reg, "async_get_devices"):
                devices = reg.async_get_devices(identifiers={DEVICE_IDENTIFIER})
                dev = devices[0] if devices else None
            else:
                dev = reg.async_get_device(identifiers={DEVICE_IDENTIFIER})
            if dev is not None:
                reg.async_remove_device(dev.id)
        except Exception:
            _LOGGER.debug("[ph] 移除设备失败", exc_info=True)

    def notify_person(self, person_key: str) -> None:
        # 线程安全：调用方可能来自 executor，统一排到事件循环再派发
        self.hass.add_job(async_dispatcher_send, self.hass, _signal(person_key))

    async def async_stop(self) -> None:
        for key in list(self._entities):
            await self._remove_entity(key)
        self._started = False
        self._remove_device_if_empty()


async def async_start(hass: HomeAssistant, db_path: str) -> None:
    manager = HealthEntityManager(hass, db_path)
    hass.data.setdefault(DOMAIN, {})["health_manager"] = manager
    try:
        await manager.async_start()
    except Exception:  # noqa: BLE001
        _LOGGER.exception("[ph] 个人健康实体启动失败")


async def async_unload(hass: HomeAssistant) -> None:
    manager = hass.data.get(DOMAIN, {}).get("health_manager")
    if manager is not None:
        try:
            await manager.async_stop()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("[ph] 个人健康实体停止异常")
        hass.data.get(DOMAIN, {}).pop("health_manager", None)
