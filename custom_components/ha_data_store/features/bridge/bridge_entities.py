"""设备桥接代理实体 — 将远程 HA 的实体以同 entity_id 映射到本地。

提供以下代理实体类型：
  - switch / light / climate / cover / fan / lock / number / select（可读写）
  - sensor / binary_sensor（只读）

所有控制操作通过 REST API 转发到远程 HA，状态通过 WebSocket 推送同步到本地。
"""

from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import logging
import aiohttp
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.components.light import LightEntity, ColorMode
from homeassistant.components.climate import ClimateEntity, HVACMode
from homeassistant.components.cover import CoverEntity
from homeassistant.components.fan import FanEntity
from homeassistant.components.lock import LockEntity
from homeassistant.components.number import NumberEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import DeviceInfo

from ...const import DOMAIN, TABLE_BRIDGE_ENTITIES

_LOGGER = logging.getLogger(__name__)

BRIDGE_DEVICE_IDENTIFIER = "bridge_group"
BRIDGE_DEVICE_NAME = "设备桥接"
BRIDGE_DEVICE_MODEL = "远程 HA 实体代理"


# =========================================================================== #
#  REST API 辅助函数                                                              #
# =========================================================================== #
async def _call_remote_service(
    hass: HomeAssistant,
    bridge_config: dict,
    domain: str,
    service: str,
    target_entity_id: str,
    extra_data: dict | None = None,
) -> bool:
    url = f"{bridge_config['remote_url'].rstrip('/')}/api/services/{domain}/{service}"
    headers = {
        "Authorization": f"Bearer {bridge_config['access_token']}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {"entity_id": target_entity_id}
    if extra_data:
        payload.update(extra_data)

    verify_ssl = bridge_config.get("verify_ssl", 1) != 0
    try:
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        session = async_get_clientsession(hass)
        async with session.post(url, json=payload, headers=headers, ssl=verify_ssl,
                                allow_redirects=False,
                                timeout=aiohttp.ClientTimeout(total=10, connect=4, sock_read=6)) as resp:
            if resp.status in (200, 201, 202):
                _LOGGER.debug("[bridge] ✅ %s/%s → %s", domain, service, target_entity_id)
                return True
            else:
                body = await resp.text()
                _LOGGER.warning("[bridge] ❌ %s/%s → %s status=%s %s",
                                domain, service, target_entity_id, resp.status, body[:200])
                return False
    except Exception as e:
        _LOGGER.error("[bridge] ❌ %s/%s → %s: %s", domain, service, target_entity_id, e)
        return False


# =========================================================================== #
#  基类                                                                           #
# =========================================================================== #
class BridgeBaseEntity:
    _attr_has_entity_name = False
    _attr_should_poll = False  # 由 WebSocket 推送更新，不轮询

    def __init__(self, bridge_config: dict[str, Any], entity_id: str) -> None:
        self._bridge_config = bridge_config
        self._bridge_remote_entity_id = entity_id
        # 强制实体 ID 与远程一致（HA 平台会据此生成/匹配实体注册表项，并自动关联设备）
        self.entity_id = entity_id
        self._bridge_remote_state: str = ""
        self._bridge_remote_attributes: dict[str, Any] = {}
        # 远程状态属性完整镜像（extra_state_attributes 会合并覆盖本地默认属性）
        self._attr_extra_state_attributes: dict[str, Any] = {}

    @callback
    def _apply_remote_state(self, new_state_obj: Any) -> None:
        """把远程状态/属性写进实体（不写 HA 状态机；用于新增实体挂载前预置状态）。"""
        if new_state_obj is None:
            return
        state = new_state_obj.get("state", "")
        attrs = new_state_obj.get("attributes") or {}
        if not isinstance(attrs, dict):
            attrs = dict(attrs)
        state_str = "" if state is None else str(state)
        self._bridge_remote_state = state_str
        self._bridge_remote_attributes = dict(attrs)
        self._attr_extra_state_attributes = dict(attrs)
        # 远程 unavailable 时本地也显示不可用（与远程一致）
        try:
            self._attr_available = state_str != "unavailable"
        except Exception:  # noqa: BLE001
            pass
        friendly = attrs.get("friendly_name")
        if friendly:
            self._attr_name = friendly
        # HA 会在 extra 合并之后再次写入 supported_features，这里同步远程值保持一致
        if "supported_features" in attrs:
            try:
                self._attr_supported_features = int(attrs["supported_features"])
            except (TypeError, ValueError):
                pass
        self._bridge_update_from_remote(state_str, attrs)

    @callback
    def push_remote_state(self, new_state_obj: Any) -> None:
        if new_state_obj is None:
            return
        try:
            self._apply_remote_state(new_state_obj)
            self.async_write_ha_state()
        except Exception:
            _LOGGER.error("[bridge] 状态同步失败 entity=%s", self._bridge_remote_entity_id, exc_info=True)

    def _bridge_update_from_remote(self, state: str, attributes: dict) -> None:
        raise NotImplementedError

    async def _service_call(self, domain: str, service: str, extra: dict | None = None) -> bool:
        return await _call_remote_service(
            self.hass if self.hass else None,
            self._bridge_config,
            domain, service,
            self._bridge_remote_entity_id,
            extra,
        )


# =========================================================================== #
#  Switch                                                                        #
# =========================================================================== #
class BridgeSwitch(SwitchEntity, BridgeBaseEntity):
    def __init__(self, hass: HomeAssistant, bridge_config: dict, entity_id: str) -> None:
        SwitchEntity.__init__(self)
        BridgeBaseEntity.__init__(self, bridge_config, entity_id)
        self._attr_unique_id = f"{DOMAIN}_bridge_{entity_id}"
        self._attr_name = entity_id  # 显示"switch.fan"
        self._attr_is_on = False

    def _bridge_update_from_remote(self, state: str, attributes: dict) -> None:
        self._attr_is_on = state == "on"

    async def async_turn_on(self, **kwargs) -> None:
        if await self._service_call("switch", "turn_on"):
            self._attr_is_on = True
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        if await self._service_call("switch", "turn_off"):
            self._attr_is_on = False
            self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return self._attr_is_on


# =========================================================================== #
#  Light                                                                         #
# =========================================================================== #
class BridgeLight(LightEntity, BridgeBaseEntity):
    def __init__(self, hass: HomeAssistant, bridge_config: dict, entity_id: str) -> None:
        # 必须在 LightEntity.__init__ 之前设置，因 proxcache 会立即缓存
        self._attr_supported_color_modes = {ColorMode.ONOFF}
        self._attr_color_mode = ColorMode.ONOFF
        LightEntity.__init__(self)
        BridgeBaseEntity.__init__(self, bridge_config, entity_id)
        self._attr_unique_id = f"{DOMAIN}_bridge_{entity_id}"
        self._attr_name = entity_id
        self._attr_is_on = False

    def _bridge_update_from_remote(self, state: str, attributes: dict) -> None:
        self._attr_is_on = state == "on"
        if "brightness" in attributes:
            try:
                b = attributes.get("brightness")
                self._attr_brightness = int(b) if b is not None else None
            except (TypeError, ValueError):
                pass
        modes = attributes.get("supported_color_modes")
        if isinstance(modes, (list, tuple, set)) and modes:
            parsed = set()
            for m in modes:
                try:
                    parsed.add(ColorMode(str(m)))
                except ValueError:
                    continue
            if parsed:
                self._attr_supported_color_modes = parsed
        cm = attributes.get("color_mode")
        if cm:
            try:
                self._attr_color_mode = ColorMode(str(cm))
            except ValueError:
                pass
        for key, prop, is_color in (
            ("color_temp_kelvin", "_attr_color_temp_kelvin", False),
            ("rgb_color", "_attr_rgb_color", True),
            ("hs_color", "_attr_hs_color", True),
            ("xy_color", "_attr_xy_color", True),
            ("effect", "_attr_effect", False),
            ("effect_list", "_attr_effect_list", False),
        ):
            if key in attributes and attributes[key] is not None:
                val = attributes[key]
                if isinstance(val, list):
                    val = tuple(val) if is_color else list(val)
                try:
                    setattr(self, prop, val)
                except Exception:  # noqa: BLE001
                    pass

    async def async_turn_on(self, **kwargs) -> None:
        extra: dict[str, Any] = {}
        for key in ("brightness", "brightness_pct", "color_temp_kelvin",
                    "color_temp", "rgb_color", "hs_color", "xy_color",
                    "effect", "transition"):
            val = kwargs.get(key)
            if val is not None:
                extra[key] = list(val) if isinstance(val, tuple) else val
        if await self._service_call("light", "turn_on", extra if extra else None):
            self._attr_is_on = True
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        if await self._service_call("light", "turn_off"):
            self._attr_is_on = False
            self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return self._attr_is_on


# =========================================================================== #
#  Climate                                                                       #
# =========================================================================== #
class BridgeClimate(ClimateEntity, BridgeBaseEntity):
    def __init__(self, hass: HomeAssistant, bridge_config: dict, entity_id: str) -> None:
        from homeassistant.const import UnitOfTemperature
        self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        ClimateEntity.__init__(self)
        BridgeBaseEntity.__init__(self, bridge_config, entity_id)
        self._attr_unique_id = f"{DOMAIN}_bridge_{entity_id}"
        self._attr_name = entity_id
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_hvac_modes = [HVACMode.OFF, HVACMode.COOL, HVACMode.HEAT, HVACMode.AUTO, HVACMode.DRY, HVACMode.FAN_ONLY]
        self._attr_native_current_temperature = None
        self._attr_native_target_temperature = 24
        self._attr_target_temperature_step = 1
        self._attr_min_temp = 16
        self._attr_max_temp = 30

    def _bridge_update_from_remote(self, state: str, attributes: dict) -> None:
        # HA 空调实体的 state 字符串就是 hvac_mode（远程关闭时 state=off），
        # 优先用 state 更新，否则远程关闭/切换模式后本地不更新
        mode_raw = state or attributes.get("hvac_mode")
        if mode_raw:
            mode_val = str(mode_raw).strip()
            if mode_val:
                try:
                    self._attr_hvac_mode = HVACMode(mode_val)
                except ValueError:
                    try:
                        self._attr_hvac_mode = HVACMode(mode_val.lower())
                    except ValueError:
                        pass
        if state == "off":
            self._attr_hvac_mode = HVACMode.OFF
        modes = attributes.get("hvac_modes")
        if isinstance(modes, (list, tuple)) and modes:
            parsed_modes = []
            for m in modes:
                try:
                    parsed_modes.append(HVACMode(str(m)))
                except ValueError:
                    continue
            if parsed_modes:
                self._attr_hvac_modes = parsed_modes
        self._attr_native_current_temperature = attributes.get("current_temperature")
        t = attributes.get("temperature")
        if t is not None:
            self._attr_native_target_temperature = t
        if attributes.get("min_temp") is not None:
            self._attr_min_temp = attributes["min_temp"]
        if attributes.get("max_temp") is not None:
            self._attr_max_temp = attributes["max_temp"]
        if attributes.get("target_temp_step") is not None:
            try:
                self._attr_target_temperature_step = float(attributes["target_temp_step"])
            except (TypeError, ValueError):
                pass
        for key, prop in (
            ("current_humidity", "_attr_current_humidity"),
            ("target_humidity", "_attr_target_humidity"),
            ("target_temperature_high", "_attr_target_temperature_high"),
            ("target_temperature_low", "_attr_target_temperature_low"),
            ("preset_mode", "_attr_preset_mode"),
            ("fan_mode", "_attr_fan_mode"),
            ("swing_mode", "_attr_swing_mode"),
        ):
            if attributes.get(key) is not None:
                try:
                    setattr(self, prop, attributes[key])
                except Exception:  # noqa: BLE001
                    pass
        for key, prop in (
            ("preset_modes", "_attr_preset_modes"),
            ("fan_modes", "_attr_fan_modes"),
            ("swing_modes", "_attr_swing_modes"),
        ):
            val = attributes.get(key)
            if isinstance(val, (list, tuple)) and val:
                try:
                    setattr(self, prop, list(val))
                except Exception:  # noqa: BLE001
                    pass
        sf = attributes.get("supported_features")
        if sf is not None:
            try:
                from homeassistant.components.climate import ClimateEntityFeature
                self._attr_supported_features = ClimateEntityFeature(int(sf))
            except Exception:  # noqa: BLE001
                pass

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        mode = hvac_mode.value if hasattr(hvac_mode, "value") else str(hvac_mode)
        if await self._service_call("climate", "set_hvac_mode", {"hvac_mode": mode}):
            try:
                self._attr_hvac_mode = HVACMode(mode)
            except ValueError:
                self._attr_hvac_mode = HVACMode.OFF
            self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        if await self._service_call("climate", "turn_off"):
            self._attr_hvac_mode = HVACMode.OFF
            self.async_write_ha_state()

    async def async_turn_on(self) -> None:
        if await self._service_call("climate", "turn_on"):
            self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs) -> None:
        extra = {}
        for key in ("temperature", "target_temp_high", "target_temp_low", "hvac_mode"):
            val = kwargs.get(key)
            if val is not None:
                extra[key] = val.value if hasattr(val, "value") else val
        if await self._service_call("climate", "set_temperature", extra if extra else None):
            if "temperature" in kwargs:
                self._attr_native_target_temperature = kwargs["temperature"]
            if "target_temp_high" in kwargs:
                self._attr_target_temperature_high = kwargs["target_temp_high"]
            if "target_temp_low" in kwargs:
                self._attr_target_temperature_low = kwargs["target_temp_low"]
            self.async_write_ha_state()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if await self._service_call("climate", "set_preset_mode", {"preset_mode": preset_mode}):
            self._attr_preset_mode = preset_mode
            self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        if await self._service_call("climate", "set_fan_mode", {"fan_mode": fan_mode}):
            self._attr_fan_mode = fan_mode
            self.async_write_ha_state()

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        if await self._service_call("climate", "set_swing_mode", {"swing_mode": swing_mode}):
            self._attr_swing_mode = swing_mode
            self.async_write_ha_state()


# =========================================================================== #
#  Cover                                                                         #
# =========================================================================== #
class BridgeCover(CoverEntity, BridgeBaseEntity):
    def __init__(self, hass: HomeAssistant, bridge_config: dict, entity_id: str) -> None:
        CoverEntity.__init__(self)
        BridgeBaseEntity.__init__(self, bridge_config, entity_id)
        self._attr_unique_id = f"{DOMAIN}_bridge_{entity_id}"
        self._attr_name = entity_id
        self._attr_is_closed = True

    def _bridge_update_from_remote(self, state: str, attributes: dict) -> None:
        self._attr_is_closed = state == "closed"
        try:
            self._attr_is_opening = state == "opening"
            self._attr_is_closing = state == "closing"
        except Exception:  # noqa: BLE001
            pass
        if "current_position" in attributes:
            try:
                pos = attributes.get("current_position")
                self._attr_current_cover_position = int(pos) if pos is not None else None
            except (TypeError, ValueError):
                pass
        if "current_tilt_position" in attributes:
            try:
                tpos = attributes.get("current_tilt_position")
                self._attr_current_cover_tilt_position = int(tpos) if tpos is not None else None
            except (TypeError, ValueError):
                pass

    async def async_open_cover(self, **kwargs) -> None:
        if await self._service_call("cover", "open_cover"):
            self._attr_is_closed = False
            self.async_write_ha_state()

    async def async_close_cover(self, **kwargs) -> None:
        if await self._service_call("cover", "close_cover"):
            self._attr_is_closed = True
            self.async_write_ha_state()

    async def async_stop_cover(self, **kwargs) -> None:
        if await self._service_call("cover", "stop_cover"):
            self.async_write_ha_state()

    async def async_set_cover_position(self, **kwargs) -> None:
        pos = kwargs.get("position")
        extra = {"position": pos} if pos is not None else None
        if await self._service_call("cover", "set_cover_position", extra):
            if pos is not None:
                self._attr_current_cover_position = int(pos)
            self.async_write_ha_state()

    async def async_set_cover_tilt_position(self, **kwargs) -> None:
        pos = kwargs.get("tilt_position")
        extra = {"tilt_position": pos} if pos is not None else None
        if await self._service_call("cover", "set_cover_tilt_position", extra):
            if pos is not None:
                self._attr_current_cover_tilt_position = int(pos)
            self.async_write_ha_state()

    @property
    def is_closed(self) -> bool:
        return self._attr_is_closed


# =========================================================================== #
#  Fan                                                                           #
# =========================================================================== #
class BridgeFan(FanEntity, BridgeBaseEntity):
    def __init__(self, hass: HomeAssistant, bridge_config: dict, entity_id: str) -> None:
        FanEntity.__init__(self)
        BridgeBaseEntity.__init__(self, bridge_config, entity_id)
        self._attr_unique_id = f"{DOMAIN}_bridge_{entity_id}"
        self._attr_name = entity_id
        self._attr_is_on = False

    def _bridge_update_from_remote(self, state: str, attributes: dict) -> None:
        self._attr_is_on = state == "on"
        if "percentage" in attributes:
            try:
                pct = attributes.get("percentage")
                self._attr_percentage = int(pct) if pct is not None else None
            except (TypeError, ValueError):
                pass
        if attributes.get("preset_mode") is not None:
            self._attr_preset_mode = attributes["preset_mode"]
        pmodes = attributes.get("preset_modes")
        if isinstance(pmodes, (list, tuple)) and pmodes:
            self._attr_preset_modes = list(pmodes)

    async def async_turn_on(self, percentage: int | None = None, preset_mode: str | None = None, **kwargs) -> None:
        extra: dict[str, Any] = {}
        if percentage is not None:
            extra["percentage"] = percentage
        if preset_mode is not None:
            extra["preset_mode"] = preset_mode
        if await self._service_call("fan", "turn_on", extra if extra else None):
            self._attr_is_on = True
            if percentage is not None:
                self._attr_percentage = percentage
            if preset_mode is not None:
                self._attr_preset_mode = preset_mode
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        if await self._service_call("fan", "turn_off"):
            self._attr_is_on = False
            self.async_write_ha_state()

    async def async_set_percentage(self, percentage: int) -> None:
        if await self._service_call("fan", "set_percentage", {"percentage": percentage}):
            self._attr_percentage = percentage
            self.async_write_ha_state()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if await self._service_call("fan", "set_preset_mode", {"preset_mode": preset_mode}):
            self._attr_preset_mode = preset_mode
            self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return self._attr_is_on


# =========================================================================== #
#  Lock                                                                          #
# =========================================================================== #
class BridgeLock(LockEntity, BridgeBaseEntity):
    def __init__(self, hass: HomeAssistant, bridge_config: dict, entity_id: str) -> None:
        LockEntity.__init__(self)
        BridgeBaseEntity.__init__(self, bridge_config, entity_id)
        self._attr_unique_id = f"{DOMAIN}_bridge_{entity_id}"
        self._attr_name = entity_id
        self._attr_is_locked = True

    def _bridge_update_from_remote(self, state: str, attributes: dict) -> None:
        self._attr_is_locked = state == "locked"
        for key, prop in (("_attr_is_jammed", "is_jammed"), ("_attr_is_open", "is_open")):
            try:
                setattr(self, key, state == prop)
            except Exception:  # noqa: BLE001
                pass

    async def async_lock(self, **kwargs) -> None:
        if await self._service_call("lock", "lock"):
            self._attr_is_locked = True
            self.async_write_ha_state()

    async def async_unlock(self, **kwargs) -> None:
        if await self._service_call("lock", "unlock"):
            self._attr_is_locked = False
            self.async_write_ha_state()

    @property
    def is_locked(self) -> bool:
        return self._attr_is_locked


# =========================================================================== #
#  Number                                                                       #
# =========================================================================== #
class BridgeNumber(NumberEntity, BridgeBaseEntity):
    def __init__(self, hass: HomeAssistant, bridge_config: dict, entity_id: str) -> None:
        NumberEntity.__init__(self)
        BridgeBaseEntity.__init__(self, bridge_config, entity_id)
        self._attr_unique_id = f"{DOMAIN}_bridge_{entity_id}"
        self._attr_name = entity_id
        self._attr_native_value: float = 0
        self._attr_native_min_value = 0
        self._attr_native_max_value = 100
        self._attr_native_step = 1

    def _bridge_update_from_remote(self, state: str, attributes: dict) -> None:
        try:
            self._attr_native_value = float(state)
        except (ValueError, TypeError):
            try:
                self._attr_native_value = float(attributes.get("value"))
            except (TypeError, ValueError):
                self._attr_native_value = None
        for key, prop in (("min", "_attr_native_min_value"), ("max", "_attr_native_max_value"),
                          ("step", "_attr_native_step")):
            if attributes.get(key) is not None:
                try:
                    setattr(self, prop, float(attributes[key]))
                except (TypeError, ValueError):
                    pass
        if attributes.get("mode") is not None:
            try:
                from homeassistant.components.number import NumberMode
                self._attr_mode = NumberMode(str(attributes["mode"]))
            except Exception:  # noqa: BLE001
                pass
        if attributes.get("unit_of_measurement") is not None:
            self._attr_native_unit_of_measurement = attributes["unit_of_measurement"]

    async def async_set_native_value(self, value: float) -> None:
        if await self._service_call("number", "set_value", {"value": value}):
            self._attr_native_value = value
            self.async_write_ha_state()

    @property
    def native_value(self) -> float | None:
        return self._attr_native_value


# =========================================================================== #
#  Select                                                                        #
# =========================================================================== #
class BridgeSelect(SelectEntity, BridgeBaseEntity):
    def __init__(self, hass: HomeAssistant, bridge_config: dict, entity_id: str) -> None:
        SelectEntity.__init__(self)
        BridgeBaseEntity.__init__(self, bridge_config, entity_id)
        self._attr_unique_id = f"{DOMAIN}_bridge_{entity_id}"
        self._attr_name = entity_id
        self._attr_current_option: str | None = None
        self._attr_options: list[str] = ["—"]

    def _bridge_update_from_remote(self, state: str, attributes: dict) -> None:
        self._attr_current_option = state or None
        options = attributes.get("options")
        if options and isinstance(options, (list, tuple)):
            self._attr_options = [str(o) for o in options]

    async def async_select_option(self, option: str) -> None:
        if await self._service_call("select", "select_option", {"option": option}):
            self._attr_current_option = option
            self.async_write_ha_state()

    @property
    def current_option(self) -> str | None:
        return self._attr_current_option


# =========================================================================== #
#  Sensor（只读）                                                                  #
# =========================================================================== #
class BridgeSensor(SensorEntity, BridgeBaseEntity):
    def __init__(self, hass: HomeAssistant, bridge_config: dict, entity_id: str) -> None:
        SensorEntity.__init__(self)
        BridgeBaseEntity.__init__(self, bridge_config, entity_id)
        self._attr_unique_id = f"{DOMAIN}_bridge_{entity_id}"
        self._attr_name = entity_id
        self._attr_native_value = None

    def _bridge_update_from_remote(self, state: str, attributes: dict) -> None:
        # 状态字符串原样镜像（避免 12.30 → 12.3 之类被 float 改写）
        self._attr_native_value = state if state != "" else None
        if attributes.get("unit_of_measurement") is not None:
            self._attr_native_unit_of_measurement = attributes["unit_of_measurement"]


# =========================================================================== #
#  BinarySensor（只读）                                                             #
# =========================================================================== #
class BridgeBinarySensor(BinarySensorEntity, BridgeBaseEntity):
    def __init__(self, hass: HomeAssistant, bridge_config: dict, entity_id: str) -> None:
        BinarySensorEntity.__init__(self)
        BridgeBaseEntity.__init__(self, bridge_config, entity_id)
        self._attr_unique_id = f"{DOMAIN}_bridge_{entity_id}"
        self._attr_name = entity_id
        self._attr_is_on = False

    def _bridge_update_from_remote(self, state: str, attributes: dict) -> None:
        self._attr_is_on = state == "on"


# =========================================================================== #
#  Domain → 实体类 映射                                                           #
# =========================================================================== #
BRIDGE_ENTITY_MAP: dict[str, type] = {
    "switch": BridgeSwitch,
    "light": BridgeLight,
    "climate": BridgeClimate,
    "cover": BridgeCover,
    "fan": BridgeFan,
    "lock": BridgeLock,
    "number": BridgeNumber,
    "select": BridgeSelect,
    "sensor": BridgeSensor,
    "binary_sensor": BridgeBinarySensor,
}

SUPPORTED_BRIDGE_DOMAINS = list(BRIDGE_ENTITY_MAP.keys())


# =========================================================================== #
#  平台辅助函数                                                                     #
# =========================================================================== #
def get_bridge_entities_for_platform(
    hass: HomeAssistant, domain: str, device_info: DeviceInfo,
) -> list:
    import sqlite3

    db_path = hass.data.get(DOMAIN, {}).get("db_path")
    if not db_path:
        return []

    entity_class = BRIDGE_ENTITY_MAP.get(domain)
    if not entity_class:
        return []

    try:
        ensure_bridge_device(hass)
    except Exception as e:  # noqa: BLE001
        _LOGGER.debug("[bridge] 确保桥接设备失败: %s", e)

    try:
        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                f"SELECT be.entity_id, bc.remote_url, bc.access_token, bc.verify_ssl "
                f"FROM {TABLE_BRIDGE_ENTITIES} be "
                f"JOIN bridge_connections bc ON be.connection_id = bc.id "
                f"WHERE be.enabled = 1 AND bc.enabled = 1 "
                f"AND be.entity_id LIKE ?",
                (f"{domain}.%",),
            ).fetchall()
        finally:
            conn.close()

        result = []
        for row in rows:
            entity_id = row["entity_id"]
            verify_ssl = row["verify_ssl"]
            if verify_ssl is None:
                verify_ssl = 1
            bridge_config = {
                "remote_url": row["remote_url"],
                "access_token": row["access_token"],
                "verify_ssl": verify_ssl,
            }
            entity = entity_class(hass, bridge_config, entity_id)
            entity._attr_device_info = device_info
            result.append((entity_id, entity))

        _LOGGER.info("[bridge] 加载 %s 桥接实体: %d 个", domain, len(result))
        return result

    except Exception as e:
        _LOGGER.error("[bridge] 加载 %s 桥接实体失败: %s", domain, e)
        return []


def get_bridge_device_info(entry_id: str = "") -> DeviceInfo:
    """返回「设备桥接」共享设备的 DeviceInfo（独立于本集成其他设备）。"""
    return DeviceInfo(
        identifiers={(DOMAIN, BRIDGE_DEVICE_IDENTIFIER)},
        name=BRIDGE_DEVICE_NAME,
        manufacturer="HA数据统一存储系统",
        model=BRIDGE_DEVICE_MODEL,
    )


def ensure_bridge_device(hass: HomeAssistant, entry_id: str | None = None) -> str | None:
    """确保「设备桥接」共享设备存在并归属集成条目，返回 device_id。

    与辅助元素/编组设备一致：固定 2 元组标识符 `(DOMAIN, "bridge_group")`，
    显式带 config_entry_id，保证集成页设备卡片显示桥接实体数与实体列表。
    兼容迁移旧版 3 元组标识 `(DOMAIN, "bridge", entry_id)` 与旧设备名「桥接设备」。
    """
    device_registry = dr.async_get(hass)
    if not entry_id:
        entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
    ident = (DOMAIN, BRIDGE_DEVICE_IDENTIFIER)

    # 旧版 3 元组标识迁移到标准 2 元组，避免出现两个桥接设备
    if entry_id:
        legacy_ident = (DOMAIN, "bridge", entry_id)
        legacy = None
        try:
            getter = getattr(device_registry, "async_get_device_by_identifier", None)
            if getter is not None:
                try:
                    legacy = getter(legacy_ident, entry_id)
                except TypeError:
                    legacy = getter(legacy_ident)
            else:
                legacy = device_registry.async_get_device(identifiers={legacy_ident})
        except Exception:  # noqa: BLE001
            legacy = None
        if legacy is not None:
            try:
                try:
                    device_registry.async_update_device(legacy.id, new_identifiers={ident})
                except TypeError:
                    device_registry.async_update_device(legacy.id, identifiers={ident})
            except Exception as e:  # noqa: BLE001
                _LOGGER.debug("[bridge] 迁移旧桥接设备标识失败: %s", e)

    kwargs: dict[str, Any] = {
        "identifiers": {ident},
        "name": BRIDGE_DEVICE_NAME,
        "manufacturer": "HA数据统一存储系统",
        "model": BRIDGE_DEVICE_MODEL,
    }
    if entry_id:
        kwargs["config_entry_id"] = entry_id
    device = device_registry.async_get_or_create(**kwargs)
    if device.name != BRIDGE_DEVICE_NAME:
        try:
            device_registry.async_update_device(device.id, name=BRIDGE_DEVICE_NAME)
        except Exception as e:  # noqa: BLE001
            _LOGGER.debug("[bridge] 更新桥接设备名称失败: %s", e)
    return device.id


async def async_fetch_remote_state(
    hass: HomeAssistant, bridge_config: dict, entity_id: str,
) -> dict | None:
    """通过远程 HA REST 拉取单个实体当前状态（运行期新增实体时立即同步）。"""
    bridge_config = bridge_config or {}
    remote_url = str(bridge_config.get("remote_url") or "").rstrip("/")
    token = str(bridge_config.get("access_token") or "")
    if not remote_url or not token or not entity_id:
        return None
    verify_ssl = bridge_config.get("verify_ssl", 1) not in (0, False, "0")
    url = f"{remote_url}/api/states/{entity_id}"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        session = async_get_clientsession(hass)
        async with session.get(url, headers=headers, ssl=verify_ssl,
                               allow_redirects=False,
                               timeout=aiohttp.ClientTimeout(total=8, connect=3, sock_read=5)) as resp:
            if resp.status != 200:
                _LOGGER.warning("[bridge] 获取远程状态失败 %s status=%s", entity_id, resp.status)
                return None
            data = await resp.json()
            return data if isinstance(data, dict) else None
    except Exception as e:  # noqa: BLE001
        _LOGGER.warning("[bridge] 获取远程状态异常 %s: %s", entity_id, e)
        return None


async def async_add_bridge_entities(hass: HomeAssistant, rows: list[dict]) -> list[str]:
    """运行期动态新增桥接实体（无需重载集成）：挂到「设备桥接」并立即同步当前状态。

    rows 每项至少含 entity_id / connection_id / remote_url / access_token / verify_ssl。
    """
    if not rows:
        return []
    entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
    device_info = get_bridge_device_info(entry_id or "")
    try:
        ensure_bridge_device(hass, entry_id)
    except Exception as e:  # noqa: BLE001
        _LOGGER.debug("[bridge] 动态新增前确保桥接设备失败: %s", e)
    instances = hass.data.setdefault(DOMAIN, {}).setdefault("bridge_entity_instances", {})
    added: list[str] = []
    for row in rows:
        entity_id = str(row.get("entity_id") or "").strip()
        if not entity_id or "." not in entity_id:
            continue
        domain = entity_id.split(".", 1)[0]
        entity_class = BRIDGE_ENTITY_MAP.get(domain)
        add_cb = hass.data.get(DOMAIN, {}).get(f"async_add_{domain}")
        if entity_class is None or add_cb is None:
            _LOGGER.warning("[bridge] 动态新增失败：不支持的域或平台未就绪 entity=%s", entity_id)
            continue
        verify_ssl = row.get("verify_ssl")
        bridge_config = {
            "remote_url": row.get("remote_url", ""),
            "access_token": row.get("access_token", ""),
            "verify_ssl": 1 if verify_ssl is None else verify_ssl,
        }
        existing = instances.get(entity_id)
        if existing is not None:
            existing._bridge_config = bridge_config
            sync_target = existing
        else:
            entity = entity_class(hass, bridge_config, entity_id)
            entity._attr_device_info = device_info
            instances[entity_id] = entity
            add_cb([entity])
            sync_target = entity
        added.append(entity_id)
        manager = hass.data.get(DOMAIN, {}).get("bridge_manager")
        if manager is not None:
            try:
                manager.register_entity(row.get("connection_id"), entity_id)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("[bridge] 注册到活动桥接连接失败 entity=%s", entity_id, exc_info=True)

        # 初始状态异步拉取（带短超时，不阻塞 HTTP 保存响应；成功后再写状态）
        async def _pull_state(target=sync_target, cfg=bridge_config, eid=entity_id):
            st = await async_fetch_remote_state(hass, cfg, eid)
            if not st:
                return
            try:
                target._apply_remote_state(st)
                if getattr(target, "hass", None) is not None:
                    target.async_write_ha_state()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("[bridge] 新桥接实体初始状态同步失败 entity=%s", eid, exc_info=True)

        try:
            hass.async_create_task(_pull_state())
        except Exception:  # noqa: BLE001
            _LOGGER.debug("[bridge] 安排新桥接实体初始状态同步失败 entity=%s", entity_id)
    return added
