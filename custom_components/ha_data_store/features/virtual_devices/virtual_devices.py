"""虚拟设备模块 — 无需重启 HA 即可动态创建完全功能的虚拟设备。

支持的设备类型：
  - 开关 (switch)     : ON/OFF
  - 灯光 (light)      : ON/OFF、亮度、色温、RGB 颜色
  - 空调 (climate)     : 全部模式、温度、风速、风向 + 模拟温度传感器
  - 窗帘 (cover)      : 开/关/停/位置
  - 风扇 (fan)        : ON/OFF、风速百分比
  - 门锁 (lock)       : 锁定/解锁
  - 传感器 (sensor)    : 可设数值
  - 二元传感器         : ON/OFF
  - 数值 (number)     : 可调范围
  - 选择器 (select)   : 下拉选项

所有实体均使用 RestoreEntity，HA 重启后自动恢复状态。
通过存储的 async_add_entities 回调动态创建，无需重启。
"""

from __future__ import annotations

import asyncio
import colorsys
import logging
import os
import random
import time
import urllib.parse
from datetime import timedelta
from pathlib import Path
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.components.light import LightEntity, ColorMode
from homeassistant.components.climate import (
    ClimateEntity, HVACMode, ClimateEntityFeature,
    SWING_ON, SWING_OFF,
)
from homeassistant.components.cover import CoverEntity, CoverEntityFeature
from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.components.lock import LockEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.number import NumberEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.media_player import (
    MediaPlayerEntity, MediaPlayerEntityFeature, MediaPlayerState,
)

try:
    from homeassistant.components.vacuum import VacuumEntity
except ImportError:
    try:
        from homeassistant.components.vacuum.entity import VacuumEntity
    except ImportError:
        from homeassistant.components.vacuum import StateVacuumEntity as VacuumEntity

try:
    from homeassistant.components.vacuum import VacuumEntityFeature
except ImportError:
    try:
        from homeassistant.components.vacuum.entity import VacuumEntityFeature
    except ImportError:
        try:
            from homeassistant.components.vacuum.const import VacuumEntityFeature
        except ImportError:
            VacuumEntityFeature = None

try:
    from homeassistant.components.vacuum import (
        STATE_CLEANING, STATE_DOCKED, STATE_PAUSED,
        STATE_RETURNING, STATE_IDLE, STATE_ERROR,
    )
except ImportError:
    STATE_CLEANING = "cleaning"
    STATE_DOCKED = "docked"
    STATE_PAUSED = "paused"
    STATE_RETURNING = "returning"
    STATE_IDLE = "idle"
    STATE_ERROR = "error"

from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.event import async_track_time_interval

from ...const import DOMAIN
from ...core.api_base import _safe_error

_LOGGER = logging.getLogger(__name__)

VIRTUAL_DEVICE_DOMAIN = "virtual_device"


async def _probe_media_duration(hass: HomeAssistant, media_id: str) -> int | None:
    """尝试从 media-source:// 媒体 ID 解析本地文件并获取真实时长（秒）。"""
    if not media_id or not media_id.startswith("media-source://"):
        return None
    try:
        path_part = urllib.parse.unquote(media_id.split("/local/", 1)[-1])
        if not path_part:
            _LOGGER.warning("[probe] 无法从 media_id 提取路径: %s", media_id)
            return None

        # 尝试多个可能的媒体目录
        candidates = []
        try:
            candidates.append(hass.config.path("media"))
        except Exception as exc:
            _LOGGER.debug("virtual_devices.py:109 忽略异常: %s", exc)
        try:
            candidates.append(os.path.join(hass.config.config_dir, "media"))
        except Exception as exc:
            _LOGGER.debug("virtual_devices.py:113 忽略异常: %s", exc)

        for base in candidates:
            if not base or not await hass.async_add_executor_job(os.path.isdir, base):
                continue
            full = Path(base) / path_part
            # exists / is_file 都是磁盘 stat：一次线程池任务里取回，避免阻塞事件循环
            _exists, _is_file = await hass.async_add_executor_job(
                lambda: (full.exists(), full.is_file()))
            _LOGGER.warning("[probe] 尝试路径: %s (exists=%s)", full, _exists)
            if _is_file:
                try:
                    from mutagen import File as MFile

                    audio = await hass.async_add_executor_job(MFile, str(full))
                    if audio is None:
                        _LOGGER.warning("[probe] mutagen.File 返回 None，格式可能不支持: %s", full)
                        continue
                    if audio.info is None:
                        _LOGGER.warning("[probe] mutagen File.info 为 None: %s", full)
                        continue
                    length = getattr(audio.info, "length", None)
                    if length:
                        _LOGGER.warning("[probe] 成功读取时长: %s = %ds", full, int(length))
                        return int(length)
                    else:
                        _LOGGER.warning("[probe] audio.info.length 为空: %s", full)
                except ImportError:
                    _LOGGER.warning("[probe] mutagen 库未安装，无法探测时长")
                    return None  # 没安装就没必要继续尝试了
                except Exception:
                    _LOGGER.warning("[probe] 读取文件失败: %s", full, exc_info=True)
            else:
                _LOGGER.warning("[probe] 文件不存在: %s", full)
    except Exception:
        _LOGGER.warning("[probe] 探测过程异常: %s", media_id, exc_info=True)
    return None


# =========================================================================== #
#  虚拟开关                                                                       #
# =========================================================================== #
class VirtualSwitch(SwitchEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo) -> None:
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_is_on = False
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            self._attr_is_on = last.state == "on"

    async def async_turn_on(self, **kwargs) -> None:
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        self._attr_is_on = False
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return self._attr_is_on


# =========================================================================== #
#  虚拟灯光（完整功能：ON/OFF、亮度、色温、RGB）                                      #
# =========================================================================== #
def _light_int(value: Any, default: Any, low: int, high: int) -> int:
    """把亮度/色温之类的输入安全夹到 [low, high] 的整数区间。"""
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        try:
            num = int(default)
        except (TypeError, ValueError):
            num = low
    return max(int(low), min(int(high), num))


# 「颜色」类模式别名：统一收敛成 ColorMode.HS
_COLOR_MODE_ALIASES = frozenset({"hs", "rgb", "rgbw", "rgbww", "xy"})


def _normalize_color_modes(raw: Any, default=("color_temp", "hs")) -> set[str]:
    """把建灯时给的 color modes 收敛成 HA 合法集合。

    HA 硬规则：``onoff`` / ``brightness`` 只能单独出现，``color_temp`` 可与 ``hs``
    共存；违反会被 ``valid_supported_color_modes()`` 拒绝，实体直接加不进来。
    """
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(",") if x.strip()]
    if isinstance(raw, (list, tuple, set)) and raw:
        modes = {str(x).strip().lower() for x in raw}
    else:
        modes = {str(x) for x in default}
    if ColorMode.ONOFF in modes:
        return {ColorMode.ONOFF}
    has_color = bool(modes & _COLOR_MODE_ALIASES)
    has_temp = ColorMode.COLOR_TEMP in modes
    if not has_color and not has_temp:
        return {ColorMode.BRIGHTNESS}
    out: set[str] = set()
    if has_temp:
        out.add(ColorMode.COLOR_TEMP)
    if has_color:
        out.add(ColorMode.HS)
    return out


class VirtualLight(LightEntity, RestoreEntity):
    """虚拟灯光：开关 / 亮度 / 色温 / 颜色（HS·RGB）全支持。

    色温范围可在建灯时用 ``min_color_temp_kelvin`` / ``max_color_temp_kelvin`` 配置
    （默认 2000~6500K），``default_brightness`` 可设初始亮度。
    状态通过 RestoreEntity 持久化，重启后亮度/色温/颜色都会恢复。
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo,
                 config: dict | None = None) -> None:
        config = config or {}
        LightEntity.__init__(self)
        # 能力：默认「色温 + 颜色」（两者可共存）；也支持只做开关/只调亮度（HA 不允许混用）
        self._attr_supported_color_modes = _normalize_color_modes(
            config.get("supported_color_modes"))
        self._supports_color = ColorMode.HS in self._attr_supported_color_modes
        self._supports_temp = ColorMode.COLOR_TEMP in self._attr_supported_color_modes
        self._supports_brightness = ColorMode.ONOFF not in self._attr_supported_color_modes
        if self._supports_temp:
            self._attr_color_mode = ColorMode.COLOR_TEMP
        elif self._supports_color:
            self._attr_color_mode = ColorMode.HS
        elif ColorMode.BRIGHTNESS in self._attr_supported_color_modes:
            self._attr_color_mode = ColorMode.BRIGHTNESS
        else:
            self._attr_color_mode = ColorMode.ONOFF
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_is_on = False
        self._attr_brightness = _light_int(config.get("default_brightness"), 255, 1, 255)
        # 色温范围（建灯时可配）
        self._attr_min_color_temp_kelvin = _light_int(
            config.get("min_color_temp_kelvin"), 2000, 1000, 10000)
        self._attr_max_color_temp_kelvin = _light_int(
            config.get("max_color_temp_kelvin"), 6500, 1001, 12000)
        if self._attr_max_color_temp_kelvin <= self._attr_min_color_temp_kelvin:
            self._attr_max_color_temp_kelvin = self._attr_min_color_temp_kelvin + 500
        self._attr_color_temp_kelvin = _light_int(
            config.get("default_color_temp_kelvin"), 4000,
            self._attr_min_color_temp_kelvin, self._attr_max_color_temp_kelvin)
        self._attr_hs_color = None
        self._attr_rgb_color = None
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is None:
            return
        if last.state is not None:
            self._attr_is_on = last.state == "on"
        attrs = last.attributes or {}
        if attrs.get("brightness") is not None:
            self._attr_brightness = _light_int(attrs["brightness"], self._attr_brightness, 1, 255)
        if attrs.get("color_temp_kelvin") is not None:
            self._attr_color_temp_kelvin = _light_int(
                attrs["color_temp_kelvin"], self._attr_color_temp_kelvin,
                self._attr_min_color_temp_kelvin, self._attr_max_color_temp_kelvin)
        hs = attrs.get("hs_color")
        if self._supports_color and isinstance(hs, (list, tuple)) and len(hs) == 2:
            self._attr_hs_color = (float(hs[0]), float(hs[1]))
        rgb = attrs.get("rgb_color")
        if self._supports_color and isinstance(rgb, (list, tuple)) and len(rgb) == 3:
            self._attr_rgb_color = tuple(int(x) for x in rgb)
        mode = attrs.get("color_mode")
        if mode in self._attr_supported_color_modes:  # 只能是自己支持的模式
            self._attr_color_mode = mode

    def _apply_rgb(self, rgb) -> bool:
        try:
            r, g, b = (int(x) for x in list(rgb)[:3])
        except (TypeError, ValueError):
            return False
        r = max(0, min(255, r))
        g = max(0, min(255, g))
        b = max(0, min(255, b))
        hue, sat, _val = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        self._attr_rgb_color = (r, g, b)
        self._attr_hs_color = (round(hue * 360, 3), round(sat * 100, 3))
        self._attr_color_mode = ColorMode.HS
        return True

    def _apply_hs(self, hs) -> bool:
        try:
            hue = float(list(hs)[0]) % 360
            sat = max(0.0, min(100.0, float(list(hs)[1])))
        except (TypeError, ValueError, IndexError):
            return False
        self._attr_hs_color = (hue, sat)
        r, g, b = colorsys.hsv_to_rgb(hue / 360, sat / 100, 1.0)
        self._attr_rgb_color = (int(r * 255), int(g * 255), int(b * 255))
        self._attr_color_mode = ColorMode.HS
        return True

    async def async_turn_on(self, **kwargs) -> None:
        """支持 brightness / color_temp_kelvin（或老式 color_temp）/ hs_color / rgb_color。

        只处理这盏灯真正声明支持的能力，避免 color_mode 落到 supported 之外
        （HA 会直接拒绝该实体）。
        """
        self._attr_is_on = True
        color_temp = kwargs.get("color_temp_kelvin")
        if color_temp is None and kwargs.get("color_temp") is not None:
            try:  # 老式 mireds → 开尔文
                color_temp = int(1_000_000 / float(kwargs["color_temp"]))
            except (TypeError, ValueError, ZeroDivisionError):
                color_temp = None
        if self._supports_color and kwargs.get("rgb_color") is not None:
            self._apply_rgb(kwargs["rgb_color"])
        elif self._supports_color and kwargs.get("hs_color") is not None:
            self._apply_hs(kwargs["hs_color"])
        elif self._supports_temp and color_temp is not None:
            self._attr_color_temp_kelvin = _light_int(
                color_temp, self._attr_color_temp_kelvin,
                self._attr_min_color_temp_kelvin, self._attr_max_color_temp_kelvin)
            self._attr_color_mode = ColorMode.COLOR_TEMP
        if self._supports_brightness and kwargs.get("brightness") is not None:
            self._attr_brightness = _light_int(kwargs["brightness"], self._attr_brightness, 1, 255)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        self._attr_is_on = False
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return self._attr_is_on


# =========================================================================== #
#  虚拟空调（全部模式 + 温度 + 风速 + 风向 + 模拟温度传感器）                            #
# =========================================================================== #
class VirtualClimate(ClimateEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.COOL, HVACMode.HEAT,
                         HVACMode.AUTO, HVACMode.DRY, HVACMode.FAN_ONLY]
    _attr_fan_modes = ["低", "中", "高", "自动"]
    _attr_swing_modes = [SWING_OFF, "上下", "左右", "上下+左右"]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE |
        ClimateEntityFeature.FAN_MODE |
        ClimateEntityFeature.SWING_MODE |
        ClimateEntityFeature.TURN_ON |
        ClimateEntityFeature.TURN_OFF
    )
    _attr_target_temperature_step = 1
    _attr_min_temp = 16
    _attr_max_temp = 30

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo,
                 temp_sensor_entity_id: str | None = None) -> None:
        from homeassistant.const import UnitOfTemperature
        self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_native_current_temperature = 24
        self._attr_native_target_temperature = 24
        self._attr_fan_mode = "自动"
        self._attr_swing_mode = SWING_OFF
        self._temp_sensor_entity_id = temp_sensor_entity_id
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.attributes:
            hvac = last.attributes.get("hvac_mode")
            if hvac and hvac in HVACMode.__members__:
                self._attr_hvac_mode = HVACMode(hvac)
            self._attr_native_current_temperature = last.attributes.get("current_temperature", 24)
            self._attr_native_target_temperature = last.attributes.get("temperature", 24)
            self._attr_fan_mode = last.attributes.get("fan_mode", "自动")
            self._attr_swing_mode = last.attributes.get("swing_mode", SWING_OFF)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        self._attr_hvac_mode = hvac_mode
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs) -> None:
        if "temperature" in kwargs:
            self._attr_native_target_temperature = kwargs["temperature"]
        self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        self._attr_fan_mode = fan_mode
        self.async_write_ha_state()

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        self._attr_swing_mode = swing_mode
        self.async_write_ha_state()


# =========================================================================== #
#  虚拟空调温度传感器（模拟趋近目标温度）                                               #
# =========================================================================== #
class VirtualClimateSensor(SensorEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_device_class = "temperature"
    _attr_state_class = "measurement"

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo,
                 climate_entity: VirtualClimate) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_native_value = 24.0
        self._climate = climate_entity
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            try:
                self._attr_native_value = float(last.state)
            except (ValueError, TypeError) as exc:
                _LOGGER.debug("virtual_devices.py:454 忽略异常: %s", exc)

    async def _simulate_tick(self, now=None) -> None:
        """每 30 秒模拟温度趋近目标值。"""
        if self._climate._attr_hvac_mode in (HVACMode.COOL, HVACMode.HEAT):
            target = self._climate._attr_native_target_temperature
            current = self._attr_native_value or 22
            # 向目标趋近 6-12%
            diff = target - current
            step = diff * random.uniform(0.06, 0.12)
            # 加入随机波动 ±0.2
            noise = random.uniform(-0.2, 0.2)
            new_val = round(current + step + noise, 1)
            # 制冷不高于设定+0.3，制热不低于设定-0.3
            if self._climate._attr_hvac_mode == HVACMode.COOL:
                new_val = max(new_val, target - 0.3)
            else:
                new_val = min(new_val, target + 0.3)
            self._attr_native_value = new_val
        else:
            # 关机/送风时自然趋近室温 22°C
            current = self._attr_native_value or 22
            diff = 22 - current
            step = diff * 0.03
            self._attr_native_value = round(current + step, 1)

        # 同步到空调实体
        self._climate._attr_native_current_temperature = self._attr_native_value
        self.async_write_ha_state()

    def start_simulation(self, hass: HomeAssistant) -> None:
        """启动温度模拟定时器（每 30 秒）。"""
        async_track_time_interval(hass, self._simulate_tick, timedelta(seconds=30))


# =========================================================================== #
#  虚拟窗帘                                                                       #
# =========================================================================== #
class VirtualCover(CoverEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_supported_features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP | CoverEntityFeature.SET_POSITION

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_is_closed = True
        self._attr_current_cover_position = 0
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            self._attr_is_closed = last.state == "closed"
        if last and last.attributes:
            self._attr_current_cover_position = last.attributes.get("current_position", 0)

    async def async_open_cover(self, **kwargs) -> None:
        self._attr_is_closed = False
        self._attr_current_cover_position = 100
        self.async_write_ha_state()

    async def async_close_cover(self, **kwargs) -> None:
        self._attr_is_closed = True
        self._attr_current_cover_position = 0
        self.async_write_ha_state()

    async def async_set_cover_position(self, **kwargs) -> None:
        pos = kwargs.get("position", 0)
        self._attr_current_cover_position = pos
        self._attr_is_closed = pos == 0
        self.async_write_ha_state()

    @property
    def is_closed(self) -> bool:
        return self._attr_is_closed


# =========================================================================== #
#  虚拟风扇                                                                       #
# =========================================================================== #
class VirtualFan(FanEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_supported_features = FanEntityFeature.SET_SPEED | FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_is_on = False
        self._attr_percentage = 50
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            self._attr_is_on = last.state == "on"
        if last and last.attributes:
            self._attr_percentage = last.attributes.get("percentage", 50)

    def set_percentage(self, percentage: int) -> None:
        self._attr_percentage = percentage
        self.schedule_update_ha_state()

    async def async_turn_on(self, percentage: int | None = None, preset_mode: str | None = None, **kwargs) -> None:
        self._attr_is_on = True
        if percentage is not None:
            self._attr_percentage = percentage
        elif "percentage" in kwargs:
            self._attr_percentage = kwargs["percentage"]
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        self._attr_is_on = False
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return self._attr_is_on

    @property
    def percentage(self) -> int | None:
        return self._attr_percentage

    @property
    def speed_count(self) -> int:
        return 100


# =========================================================================== #
#  虚拟门锁                                                                       #
# =========================================================================== #
class VirtualLock(LockEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_is_locked = True
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            self._attr_is_locked = last.state == "locked"

    async def async_lock(self, **kwargs) -> None:
        self._attr_is_locked = True
        self.async_write_ha_state()

    async def async_unlock(self, **kwargs) -> None:
        self._attr_is_locked = False
        self.async_write_ha_state()

    @property
    def is_locked(self) -> bool:
        return self._attr_is_locked


# =========================================================================== #
#  虚拟传感器                                                                     #
# =========================================================================== #
class VirtualSensor(SensorEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo,
                 native_value: Any = None, unit: str | None = None) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_native_value = native_value
        if unit:
            self._attr_native_unit_of_measurement = unit
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            try:
                self._attr_native_value = float(last.state)
            except (ValueError, TypeError):
                self._attr_native_value = last.state

    def set_value(self, value: Any) -> None:
        self._attr_native_value = value
        self.async_write_ha_state()


# =========================================================================== #
#  虚拟二元传感器                                                                  #
# =========================================================================== #
class VirtualBinarySensor(BinarySensorEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_is_on = False
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            self._attr_is_on = last.state == "on"

    def set_state(self, value: bool) -> None:
        self._attr_is_on = value
        self.async_write_ha_state()


# =========================================================================== #
#  虚拟数值                                                                       #
# =========================================================================== #
class VirtualNumber(NumberEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo,
                 min_val: float = 0, max_val: float = 100, step: float = 1,
                 unit: str | None = None, init_val: float | None = None) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_native_value = init_val if init_val is not None else min_val
        self._attr_native_min_value = min_val
        self._attr_native_max_value = max_val
        self._attr_native_step = step
        if unit:
            self._attr_native_unit_of_measurement = unit
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            try:
                self._attr_native_value = float(last.state)
            except (ValueError, TypeError) as exc:
                _LOGGER.debug("virtual_devices.py:710 忽略异常: %s", exc)

    async def async_set_native_value(self, value: float) -> None:
        self._attr_native_value = value
        self.async_write_ha_state()

    @property
    def native_value(self) -> float:
        return self._attr_native_value or 0


# =========================================================================== #
#  虚拟选择器                                                                     #
# =========================================================================== #
class VirtualSelect(SelectEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo,
                 options: list[str] | None = None) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_options = options or ["选项1", "选项2", "选项3"]
        self._attr_current_option = self._attr_options[0]
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            if last.state in self._attr_options:
                self._attr_current_option = last.state

    async def async_select_option(self, option: str) -> None:
        self._attr_current_option = option
        self.async_write_ha_state()

    @property
    def current_option(self) -> str | None:
        return self._attr_current_option


# =========================================================================== #
#  虚拟扫地机器人                                                                  #
# =========================================================================== #
class VirtualVacuum(VacuumEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_fan_speed_list = ["安静", "标准", "强力", "MAX"]

    @property
    def supported_features(self):
        if VacuumEntityFeature is not None:
            return (
                VacuumEntityFeature.START | VacuumEntityFeature.STOP |
                VacuumEntityFeature.PAUSE | VacuumEntityFeature.RETURN_HOME |
                VacuumEntityFeature.FAN_SPEED |
                VacuumEntityFeature.STATUS | VacuumEntityFeature.STATE
            )
        return 255

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_battery_level = 100
        self._attr_fan_speed = "标准"
        self._attr_state = STATE_DOCKED
        self._attr_status = "已充电完成"
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last:
            if last.state:
                self._attr_state = last.state
            if last.attributes:
                self._attr_battery_level = last.attributes.get("battery_level", 100)
                self._attr_fan_speed = last.attributes.get("fan_speed", "标准")
                self._attr_status = last.attributes.get("status", "已充电完成")

    async def async_start(self) -> None:
        self._attr_state = STATE_CLEANING
        self._attr_status = "正在清扫"
        self.async_write_ha_state()

    async def async_stop(self) -> None:
        self._attr_state = STATE_IDLE
        self._attr_status = "已暂停"
        self.async_write_ha_state()

    async def async_pause(self) -> None:
        self._attr_state = STATE_PAUSED
        self._attr_status = "已暂停"
        self.async_write_ha_state()

    async def async_return_to_base(self) -> None:
        self._attr_state = STATE_RETURNING
        self._attr_status = "正在回充"
        self.async_write_ha_state()

    async def async_set_fan_speed(self, fan_speed: str, **kwargs) -> None:
        self._attr_fan_speed = fan_speed
        self.async_write_ha_state()

    async def async_locate(self, **kwargs) -> None:
        self._attr_status = "正在查找机器人"
        self.async_write_ha_state()


# =========================================================================== #
#  虚拟媒体播放器（完整功能：播放/暂停/停止/音量/音源/媒体信息）                    #
# =========================================================================== #
class VirtualMedia(MediaPlayerEntity, RestoreEntity):
    """通用媒体虚拟设备 — 模拟家庭影院/电视盒子等媒体播放器。"""
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY |
        MediaPlayerEntityFeature.PAUSE |
        MediaPlayerEntityFeature.STOP |
        MediaPlayerEntityFeature.TURN_ON |
        MediaPlayerEntityFeature.TURN_OFF |
        MediaPlayerEntityFeature.VOLUME_SET |
        MediaPlayerEntityFeature.VOLUME_MUTE |
        MediaPlayerEntityFeature.VOLUME_STEP |
        MediaPlayerEntityFeature.SELECT_SOURCE |
        MediaPlayerEntityFeature.NEXT_TRACK |
        MediaPlayerEntityFeature.PREVIOUS_TRACK |
        MediaPlayerEntityFeature.PLAY_MEDIA |
        MediaPlayerEntityFeature.SEEK |
        MediaPlayerEntityFeature.SHUFFLE_SET |
        MediaPlayerEntityFeature.REPEAT_SET |
        MediaPlayerEntityFeature.CLEAR_PLAYLIST |
        MediaPlayerEntityFeature.SELECT_SOUND_MODE
    )
    _attr_source_list = ["HDMI 1", "HDMI 2", "HDMI 3", "TV", "Netflix", "YouTube", "电脑", "游戏机", "蓝牙"]
    _attr_sound_mode_list = ["标准", "影院", "音乐", "新闻", "运动"]

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_state = MediaPlayerState.OFF
        self._attr_volume_level = 0.5
        self._attr_is_volume_muted = False
        self._attr_source = "HDMI 1"
        self._attr_sound_mode = "标准"
        self._attr_media_title = None
        self._attr_media_artist = None
        self._attr_media_album_name = None
        self._attr_media_image_url = None
        self._attr_media_content_id = None
        self._attr_media_content_type = None
        self._attr_media_duration = None
        self._attr_media_position = None
        self._attr_media_position_updated_at = None
        self._attr_shuffle = False
        self._attr_repeat = "off"
        self._attr_app_id = None
        self._attr_app_name = None
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            try:
                self._attr_state = MediaPlayerState(last.state)
            except ValueError:
                self._attr_state = MediaPlayerState.OFF
        if last and last.attributes:
            self._attr_volume_level = last.attributes.get("volume_level", 0.5)
            self._attr_is_volume_muted = last.attributes.get("is_volume_muted", False)
            self._attr_source = last.attributes.get("source", "HDMI 1")
            self._attr_sound_mode = last.attributes.get("sound_mode", "标准")
            self._attr_media_title = last.attributes.get("media_title")
            self._attr_media_artist = last.attributes.get("media_artist")
            self._attr_media_album_name = last.attributes.get("media_album_name")
            self._attr_media_content_id = last.attributes.get("media_content_id")
            self._attr_media_duration = last.attributes.get("media_duration")
            self._attr_media_position = last.attributes.get("media_position")
            self._attr_shuffle = last.attributes.get("shuffle", False)
            self._attr_repeat = last.attributes.get("repeat", "off")

    async def async_turn_on(self) -> None:
        self._attr_state = MediaPlayerState.IDLE
        self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        self._attr_state = MediaPlayerState.OFF
        self.async_write_ha_state()

    async def async_media_play(self) -> None:
        self._attr_state = MediaPlayerState.PLAYING
        self._attr_media_position_updated_at = time.time()
        self.async_write_ha_state()

    async def async_media_pause(self) -> None:
        self._attr_state = MediaPlayerState.PAUSED
        self.async_write_ha_state()

    async def async_media_stop(self) -> None:
        self._attr_state = MediaPlayerState.IDLE
        self.async_write_ha_state()

    async def async_media_seek(self, position: float) -> None:
        """拖动进度条到指定位置。"""
        self._attr_media_position = int(position)
        self._attr_media_position_updated_at = time.time()
        self.async_write_ha_state()

    async def async_media_next_track(self) -> None:
        self._attr_media_position = 0
        self._attr_media_position_updated_at = None
        self.async_write_ha_state()

    async def async_media_previous_track(self) -> None:
        self._attr_media_position = 0
        self._attr_media_position_updated_at = None
        self.async_write_ha_state()

    async def async_set_volume_level(self, volume: float) -> None:
        self._attr_volume_level = max(0.0, min(1.0, volume))
        self.async_write_ha_state()

    async def async_mute_volume(self, mute: bool) -> None:
        self._attr_is_volume_muted = mute
        self.async_write_ha_state()

    async def async_select_source(self, source: str) -> None:
        if source in (self._attr_source_list or []):
            self._attr_source = source
            # 切换音源时模拟媒体信息更新
            if source in ("Netflix", "YouTube"):
                sample = {
                    "Netflix": ("绝命毒师", "Breaking Bad", "TV Shows"),
                    "YouTube": ("Lofi Music", "Chill Beats", "Lofi Mix"),
                }.get(source)
                self._attr_media_title, self._attr_media_artist, self._attr_media_album_name = sample
                self._attr_app_name = source
            elif source == "TV":
                self._attr_media_title = "电视直播"
                self._attr_media_artist = None
                self._attr_media_album_name = None
                self._attr_app_name = None
            else:
                self._attr_media_title = None
                self._attr_media_artist = None
                self._attr_media_album_name = None
                self._attr_app_name = None
            if self._attr_state in (MediaPlayerState.IDLE, MediaPlayerState.OFF):
                self._attr_state = MediaPlayerState.PLAYING
        self.async_write_ha_state()

    async def async_select_sound_mode(self, sound_mode: str) -> None:
        if sound_mode in (self._attr_sound_mode_list or []):
            self._attr_sound_mode = sound_mode
        self.async_write_ha_state()

    async def async_set_shuffle(self, shuffle: bool) -> None:
        self._attr_shuffle = shuffle
        self.async_write_ha_state()

    async def async_set_repeat(self, repeat: str) -> None:
        self._attr_repeat = repeat
        self.async_write_ha_state()

    async def async_play_media(self, media_type: str, media_id: str, **kwargs) -> None:
        """播放指定媒体内容（URL / 媒体源）。"""
        self._attr_media_content_id = media_id
        self._attr_media_content_type = media_type
        # 尝试从媒体 ID 提取标题（URL 尾部路径或整个 media_id）
        title = kwargs.get("title", "") or kwargs.get("extra", {}).get("title", "")
        if not title:
            # 从 URL/路径中提取可读名称
            clean = media_id.rstrip("/").split("/")[-1]
            # 去除文件扩展名再 title-ize
            name_part = clean.rsplit(".", 1)[0] if "." in clean else clean
            title = name_part.replace("_", " ").replace("-", " ").replace("%20", " ").replace("+", " ").strip()
        self._attr_media_title = title
        self._attr_media_artist = kwargs.get("artist") or kwargs.get("extra", {}).get("artist", "")
        self._attr_media_album_name = kwargs.get("album_name") or kwargs.get("extra", {}).get("album_name", "")
        self._attr_media_image_url = kwargs.get("image_url") or kwargs.get("extra", {}).get("image_url", "")
        # 设置时长：优先取传入值 → 探测文件 → 按媒体类型给默认值
        duration = None
        if "duration" in kwargs:
            duration = kwargs["duration"]
        elif "extra" in kwargs and "duration" in kwargs["extra"]:
            duration = kwargs["extra"]["duration"]
        else:
            # 尝试从 media-source:// 本地文件读取真实时长
            if self.hass and media_id and media_id.startswith("media-source://"):
                try:
                    path_part = urllib.parse.unquote(media_id.split("/local/", 1)[-1])
                    if path_part:
                        import os
                        # 尝试多个可能的媒体目录（HA差速器/Docker挂载点不同）
                        candidates = []
                        try:
                            candidates.append(self.hass.config.path("media"))
                        except Exception as exc:
                            _LOGGER.debug("virtual_devices.py:1017 忽略异常: %s", exc)
                        candidates.append("/media")
                        for base in candidates:
                            if not base:
                                continue
                            base_real = os.path.realpath(base)
                            full = os.path.realpath(os.path.join(base_real, path_part))
                            try:
                                if os.path.commonpath([base_real, full]) != base_real:
                                    continue
                            except ValueError:
                                continue
                            if await self.hass.async_add_executor_job(os.path.isfile, full):
                                try:
                                    from mutagen import File as MFile
                                    audio = await self.hass.async_add_executor_job(MFile, full)
                                    if audio and audio.info:
                                        length = audio.info.length
                                        if length:
                                            duration = int(length)
                                except ImportError as exc:
                                    _LOGGER.debug("virtual_devices.py:1032 忽略异常: %s", exc)
                                except Exception as exc:
                                    _LOGGER.debug("virtual_devices.py:1034 忽略异常: %s", exc)
                                break
                except Exception as exc:
                    _LOGGER.debug("virtual_devices.py:1037 忽略异常: %s", exc)
        if duration is None:
            # 按媒体类型推定默认时长
            mt = (media_type or "").lower()
            if mt.startswith("video/"):
                duration = 1800  # 30 分钟
            elif mt.startswith("audio/") or mt == "music":
                duration = 300   # 5 分钟
            else:
                duration = 300
        self._attr_media_duration = duration
        self._attr_media_position = 0
        self._attr_media_position_updated_at = time.time()
        self._attr_state = MediaPlayerState.PLAYING
        self.async_write_ha_state()

    async def async_clear_playlist(self) -> None:
        self._attr_media_title = None
        self._attr_media_artist = None
        self._attr_media_album_name = None
        self._attr_media_content_id = None
        self._attr_media_position = None
        self._attr_media_position_updated_at = None
        self.async_write_ha_state()

    @property
    def state(self) -> MediaPlayerState | None:
        return self._attr_state

    @property
    def volume_level(self) -> float | None:
        return self._attr_volume_level

    @property
    def is_volume_muted(self) -> bool:
        return self._attr_is_volume_muted

    @property
    def source(self) -> str | None:
        return self._attr_source

    @property
    def sound_mode(self) -> str | None:
        return self._attr_sound_mode

    @property
    def media_title(self) -> str | None:
        return self._attr_media_title

    @property
    def media_artist(self) -> str | None:
        return self._attr_media_artist

    @property
    def media_album_name(self) -> str | None:
        return self._attr_media_album_name

    @property
    def media_image_url(self) -> str | None:
        return self._attr_media_image_url

    @property
    def media_content_id(self) -> str | None:
        return self._attr_media_content_id

    @property
    def media_content_type(self) -> str | None:
        return self._attr_media_content_type

    @property
    def media_duration(self) -> int | None:
        return self._attr_media_duration

    @property
    def media_position(self) -> int | None:
        return self._attr_media_position

    @property
    def media_position_updated_at(self) -> float | None:
        return self._attr_media_position_updated_at

    @property
    def shuffle(self) -> bool | None:
        return self._attr_shuffle

    @property
    def repeat(self) -> str | None:
        return self._attr_repeat

    @property
    def app_name(self) -> str | None:
        return self._attr_app_name


# =========================================================================== #
#  虚拟音箱/音响（完整功能：音量/音源/声音模式/播放控制）                            #
# =========================================================================== #
class VirtualSpeaker(MediaPlayerEntity, RestoreEntity):
    """音响虚拟设备 — 模拟蓝牙音箱/HiFi音响等音频设备。"""
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY |
        MediaPlayerEntityFeature.PAUSE |
        MediaPlayerEntityFeature.STOP |
        MediaPlayerEntityFeature.TURN_ON |
        MediaPlayerEntityFeature.TURN_OFF |
        MediaPlayerEntityFeature.VOLUME_SET |
        MediaPlayerEntityFeature.VOLUME_MUTE |
        MediaPlayerEntityFeature.VOLUME_STEP |
        MediaPlayerEntityFeature.SELECT_SOURCE |
        MediaPlayerEntityFeature.SELECT_SOUND_MODE |
        MediaPlayerEntityFeature.NEXT_TRACK |
        MediaPlayerEntityFeature.PREVIOUS_TRACK |
        MediaPlayerEntityFeature.PLAY_MEDIA |
        MediaPlayerEntityFeature.SEEK |
        MediaPlayerEntityFeature.CLEAR_PLAYLIST |
        MediaPlayerEntityFeature.SHUFFLE_SET |
        MediaPlayerEntityFeature.REPEAT_SET
    )
    _attr_source_list = ["AUX", "蓝牙(Bluetooth)", "光纤(Optical)", "同轴(Coaxial)", "USB", "WiFi", "AirPlay"]
    _attr_sound_mode_list = ["标准", "流行", "古典", "摇滚", "爵士", "人声", "重低音", "3D环绕"]

    def __init__(self, entity_id: str, name: str, device_info: DeviceInfo) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_virtual_{entity_id}"
        self._attr_name = name
        self._attr_device_info = device_info
        self._attr_state = MediaPlayerState.OFF
        self._attr_volume_level = 0.3
        self._attr_is_volume_muted = False
        self._attr_source = "蓝牙(Bluetooth)"
        self._attr_sound_mode = "标准"
        self._attr_media_title = None
        self._attr_media_artist = None
        self._attr_media_album_name = None
        self._attr_media_content_id = None
        self._attr_media_content_type = None
        self._attr_media_duration = None
        self._attr_media_position = None
        self._attr_media_position_updated_at = None
        self._attr_shuffle = False
        self._attr_repeat = "off"
        self._attr_app_id = None
        self._attr_app_name = None
        self._attr_media_image_url = None
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            try:
                self._attr_state = MediaPlayerState(last.state)
            except ValueError:
                self._attr_state = MediaPlayerState.OFF
        if last and last.attributes:
            self._attr_volume_level = last.attributes.get("volume_level", 0.3)
            self._attr_is_volume_muted = last.attributes.get("is_volume_muted", False)
            self._attr_source = last.attributes.get("source", "蓝牙(Bluetooth)")
            self._attr_sound_mode = last.attributes.get("sound_mode", "标准")
            self._attr_media_title = last.attributes.get("media_title")
            self._attr_media_artist = last.attributes.get("media_artist")
            self._attr_media_album_name = last.attributes.get("media_album_name")
            self._attr_media_content_id = last.attributes.get("media_content_id")
            self._attr_media_duration = last.attributes.get("media_duration")
            self._attr_media_position = last.attributes.get("media_position")
            self._attr_shuffle = last.attributes.get("shuffle", False)
            self._attr_repeat = last.attributes.get("repeat", "off")

    async def async_turn_on(self) -> None:
        self._attr_state = MediaPlayerState.IDLE
        self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        self._attr_state = MediaPlayerState.OFF
        self.async_write_ha_state()

    async def async_media_play(self) -> None:
        self._attr_state = MediaPlayerState.PLAYING
        if not self._attr_media_title:
            self._attr_media_title = "音乐播放中..."
            self._attr_media_artist = "未知艺术家"
        self._attr_media_position_updated_at = time.time()
        self.async_write_ha_state()

    async def async_media_pause(self) -> None:
        self._attr_state = MediaPlayerState.PAUSED
        self.async_write_ha_state()

    async def async_media_stop(self) -> None:
        self._attr_state = MediaPlayerState.IDLE
        self.async_write_ha_state()

    async def async_media_seek(self, position: float) -> None:
        """拖动进度条到指定位置。"""
        self._attr_media_position = int(position)
        self._attr_media_position_updated_at = time.time()
        self.async_write_ha_state()

    async def async_media_next_track(self) -> None:
        self.async_write_ha_state()

    async def async_media_previous_track(self) -> None:
        self.async_write_ha_state()

    async def async_set_volume_level(self, volume: float) -> None:
        self._attr_volume_level = max(0.0, min(1.0, volume))
        self.async_write_ha_state()

    async def async_mute_volume(self, mute: bool) -> None:
        self._attr_is_volume_muted = mute
        self.async_write_ha_state()

    async def async_select_source(self, source: str) -> None:
        if source in (self._attr_source_list or []):
            self._attr_source = source
            if self._attr_state in (MediaPlayerState.IDLE, MediaPlayerState.OFF):
                self._attr_state = MediaPlayerState.PLAYING
        self.async_write_ha_state()

    async def async_select_sound_mode(self, sound_mode: str) -> None:
        if sound_mode in (self._attr_sound_mode_list or []):
            self._attr_sound_mode = sound_mode
        self.async_write_ha_state()

    @property
    def state(self) -> MediaPlayerState | None:
        return self._attr_state

    @property
    def volume_level(self) -> float | None:
        return self._attr_volume_level

    @property
    def is_volume_muted(self) -> bool:
        return self._attr_is_volume_muted

    @property
    def source(self) -> str | None:
        return self._attr_source

    @property
    def sound_mode(self) -> str | None:
        return self._attr_sound_mode

    @property
    def media_title(self) -> str | None:
        return self._attr_media_title

    @property
    def media_artist(self) -> str | None:
        return self._attr_media_artist

    @property
    def media_album_name(self) -> str | None:
        return self._attr_media_album_name

    async def async_play_media(self, media_type: str, media_id: str, **kwargs) -> None:
        """播放指定媒体内容（URL / 媒体源）。"""
        self._attr_media_content_id = media_id
        self._attr_media_content_type = media_type
        title = kwargs.get("title", "") or kwargs.get("extra", {}).get("title", "")
        if not title:
            clean = media_id.rstrip("/").split("/")[-1]
            name_part = clean.rsplit(".", 1)[0] if "." in clean else clean
            title = name_part.replace("_", " ").replace("-", " ").replace("%20", " ").replace("+", " ").strip()
        self._attr_media_title = title
        self._attr_media_artist = kwargs.get("artist") or kwargs.get("extra", {}).get("artist", "")
        self._attr_media_album_name = kwargs.get("album_name") or kwargs.get("extra", {}).get("album_name", "")
        self._attr_media_image_url = kwargs.get("image_url") or kwargs.get("extra", {}).get("image_url", "")
        duration = None
        if "duration" in kwargs:
            duration = kwargs["duration"]
        elif "extra" in kwargs and "duration" in kwargs["extra"]:
            duration = kwargs["extra"]["duration"]
        else:
            if self.hass and media_id and media_id.startswith("media-source://"):
                try:
                    path_part = urllib.parse.unquote(media_id.split("/local/", 1)[-1])
                    if path_part:
                        import os
                        candidates = []
                        try:
                            candidates.append(self.hass.config.path("media"))
                        except Exception as exc:
                            _LOGGER.debug("virtual_devices.py:1323 忽略异常: %s", exc)
                        candidates.append("/media")
                        for base in candidates:
                            if not base:
                                continue
                            base_real = os.path.realpath(base)
                            full = os.path.realpath(os.path.join(base_real, path_part))
                            try:
                                if os.path.commonpath([base_real, full]) != base_real:
                                    continue
                            except ValueError:
                                continue
                            if await self.hass.async_add_executor_job(os.path.isfile, full):
                                try:
                                    from mutagen import File as MFile
                                    audio = await self.hass.async_add_executor_job(MFile, full)
                                    if audio and audio.info:
                                        length = audio.info.length
                                        if length:
                                            duration = int(length)
                                except ImportError as exc:
                                    _LOGGER.debug("virtual_devices.py:1338 忽略异常: %s", exc)
                                except Exception as exc:
                                    _LOGGER.debug("virtual_devices.py:1340 忽略异常: %s", exc)
                                break
                except Exception as exc:
                    _LOGGER.debug("virtual_devices.py:1343 忽略异常: %s", exc)
        if duration is None:
            mt = (media_type or "").lower()
            if mt.startswith("video/"):
                duration = 1800
            elif mt.startswith("audio/") or mt == "music":
                duration = 300
            else:
                duration = 300
        self._attr_media_duration = duration
        self._attr_media_position = 0
        self._attr_media_position_updated_at = time.time()
        self._attr_state = MediaPlayerState.PLAYING
        self.async_write_ha_state()

    async def async_clear_playlist(self) -> None:
        self._attr_media_title = None
        self._attr_media_artist = None
        self._attr_media_album_name = None
        self._attr_media_content_id = None
        self._attr_media_position = None
        self._attr_media_position_updated_at = None
        self.async_write_ha_state()

    async def async_set_shuffle(self, shuffle: bool) -> None:
        self._attr_shuffle = shuffle
        self.async_write_ha_state()

    async def async_set_repeat(self, repeat: str) -> None:
        self._attr_repeat = repeat
        self.async_write_ha_state()

    @property
    def media_content_id(self) -> str | None:
        return self._attr_media_content_id

    @property
    def media_content_type(self) -> str | None:
        return self._attr_media_content_type

    @property
    def media_duration(self) -> int | None:
        return self._attr_media_duration

    @property
    def media_position(self) -> int | None:
        return self._attr_media_position

    @property
    def media_position_updated_at(self) -> float | None:
        return self._attr_media_position_updated_at

    @property
    def shuffle(self) -> bool | None:
        return self._attr_shuffle

    @property
    def repeat(self) -> str | None:
        return self._attr_repeat

    @property
    def app_name(self) -> str | None:
        return self._attr_app_name

    @property
    def media_image_url(self) -> str | None:
        return self._attr_media_image_url


# =========================================================================== #
#  设备类型映射                                                                    #
# =========================================================================== #
VIRTUAL_DEVICE_CLASSES: dict[str, type] = {
    "switch": VirtualSwitch,
    "light": VirtualLight,
    "climate": VirtualClimate,
    "cover": VirtualCover,
    "fan": VirtualFan,
    "lock": VirtualLock,
    "sensor": VirtualSensor,
    "binary_sensor": VirtualBinarySensor,
    "number": VirtualNumber,
    "select": VirtualSelect,
    "vacuum": VirtualVacuum,
    "media": VirtualMedia,
    "speaker": VirtualSpeaker,
}


# =========================================================================== #
#  动态创建设备管理器                                                                #
# =========================================================================== #
class VirtualDeviceManager:
    """管理虚拟设备的动态创建与删除。"""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._db_path = hass.data.get(DOMAIN, {}).get("db_path", "")

    def _find_inmem_item(self, entity_id: str) -> dict | None:
        """在运行中的虚拟设备追踪列表里按主实体 ID 查找设备项。"""
        vd_list = self._hass.data.get(DOMAIN, {}).get("virtual_devices", [])
        for item in vd_list:
            if item["entity_id"] == entity_id:
                return item
        return None

    async def async_export_devices(self) -> dict:
        """导出全部虚拟设备（配置 + 当前状态快照）。

        配置读取在 executor 中完成（DB 查询不阻塞事件循环），
        状态读取在事件循环中完成（hass.states 需在主线程访问）。
        返回结构：{"schema_version": 1, "devices": [{"config": {...}, "state_snapshot": {entity_id: {state, attributes}}}]
        """
        saved = await self._hass.async_add_executor_job(self.load_from_db)
        devices = []
        for cfg in saved:
            eid = cfg.get("entity_id") or ""
            item = self._find_inmem_item(eid)
            entities = (item or {}).get("entities") or []
            snapshot: dict = {}
            for ent in entities:
                ent_id = getattr(ent, "entity_id", None)
                if not ent_id:
                    continue
                st = self._hass.states.get(ent_id)
                if st is None:
                    continue
                snapshot[ent_id] = {
                    "state": st.state,
                    "attributes": dict(st.attributes),
                }
            devices.append({"config": cfg, "state_snapshot": snapshot})
        return {"schema_version": 1, "devices": devices}

    async def async_import_devices(self, payload: dict | None, mode: str = "skip") -> dict:
        """导入虚拟设备列表（配置 + 可选状态快照），并重建实体。

        导入数据格式与 export_devices() 输出一致：
          {"devices": [{"config": {...}, "state_snapshot": {...}}]}

        mode:
          - "skip"      默认；目标 entity_id 正在运行时跳过（不覆盖现有设备）
          - "overwrite" 目标已运行的先删除再按导入配置重建
        状态快照在实体注册完成后异步写回（实体均为 RestoreEntity，
        写回后会进入 HA restore_state，后续重启仍能保持）。
        """
        devices = (payload or {}).get("devices")
        if not isinstance(devices, list):
            raise ValueError("payload.devices 必须为数组")
        if mode not in ("skip", "overwrite"):
            raise ValueError(f"mode 仅支持 skip/overwrite，收到: {mode!r}")

        result: dict = {"imported": 0, "skipped": 0, "failed": []}
        pending_apply: list[tuple[Any, dict]] = []

        for dev in devices:
            cfg = ((dev or {}).get("config")) or {}
            snap = ((dev or {}).get("state_snapshot")) or {}
            if not isinstance(cfg, dict) or not isinstance(snap, dict):
                snap = {}
            eid = cfg.get("entity_id") or ""
            try:
                if not eid or not cfg.get("device_type"):
                    raise ValueError("缺少 entity_id / device_type")
                running_ids = {
                    it["entity_id"]
                    for it in self._hass.data.get(DOMAIN, {}).get("virtual_devices", [])
                }
                if eid in running_ids:
                    if mode == "skip":
                        result["skipped"] += 1
                        continue
                    # overwrite：先摘除旧设备（registry/state/DB 行），随后重建
                    self.delete_device(eid)
                self.create_device(cfg)
                result["imported"] += 1
                item = self._find_inmem_item(eid)
                if item and snap:
                    for ent in (item.get("entities") or []):
                        ent_id = getattr(ent, "entity_id", None)
                        if ent_id and ent_id in snap:
                            pending_apply.append((ent, snap[ent_id]))
            except Exception as exc:
                result["failed"].append({"entity_id": eid, "error": _safe_error(exc)})
                _LOGGER.warning("[virtual] 导入设备失败 %s: %s", eid, exc)

        if pending_apply:
            self._hass.async_create_task(self._flush_snapshots(pending_apply))
        return result

    async def _flush_snapshots(self, pending_apply: list[tuple[Any, dict]]) -> None:
        """等待实体注册完成后，把导入的状态快照写回实体并刷到 HA。"""
        for ent, snap in pending_apply:
            ready = False
            for _ in range(50):  # 最多等待约 5 秒
                if getattr(ent, "hass", None) is not None:
                    ready = True
                    break
                await asyncio.sleep(0.1)
            if not ready:
                _LOGGER.warning(
                    "[virtual] 导入状态超时（实体未注册，跳过状态回填）: %s",
                    getattr(ent, "entity_id", "?"),
                )
                continue
            try:
                _apply_snapshot_fields(ent, snap)
                # async_write_ha_state 是同步方法（内部会调度实际写状态），不能 await
                ent.async_write_ha_state()
            except Exception:
                _LOGGER.warning(
                    "[virtual] 导入状态写回失败: %s",
                    getattr(ent, "entity_id", "?"),
                    exc_info=True,
                )

    def _save_to_db(self, config: dict) -> None:
        if not self._db_path:
            return
        import sqlite3, json
        now = __import__('datetime').datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        extra = {}
        for k in ("icon", "init_value", "unit", "min", "max", "step", "options",
                  # 灯光调光参数
                  "supported_color_modes", "min_color_temp_kelvin",
                  "max_color_temp_kelvin", "default_brightness",
                  "default_color_temp_kelvin"):
            if k in config and config[k] is not None:
                extra[k] = config[k]
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute(
                "INSERT OR REPLACE INTO virtual_devices (entity_id, device_type, device_name, entity_name, extra_config, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (config["entity_id"], config["device_type"], config.get("device_name", ""),
                 config.get("entity_name", ""), json.dumps(extra, ensure_ascii=False), now),
            )
            conn.commit()
        finally:
            conn.close()

    def _remove_from_db(self, entity_id: str) -> None:
        if not self._db_path:
            return
        import sqlite3
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute("DELETE FROM virtual_devices WHERE entity_id = ?", (entity_id,))
            conn.commit()
        finally:
            conn.close()

    def load_from_db(self) -> list[dict]:
        if not self._db_path:
            return []
        import sqlite3, json
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM virtual_devices").fetchall()
            result = []
            for row in rows:
                config = {
                    "device_type": row["device_type"],
                    "entity_id": row["entity_id"],
                    "device_name": row["device_name"],
                    "entity_name": row["entity_name"] or row["device_name"],
                }
                try:
                    extra = json.loads(row["extra_config"])
                    config.update(extra)
                except (json.JSONDecodeError, TypeError) as exc:
                    _LOGGER.debug("virtual_devices.py:1616 忽略异常: %s", exc)
                result.append(config)
            return result
        finally:
            conn.close()

    def create_device(self, config: dict) -> dict:
        """根据配置创建设备和实体。返回创建结果。"""
        device_type = config["device_type"]
        entity_id = config["entity_id"]
        device_name = config.get("device_name", entity_id.split(".", 1)[1])
        entity_name = config.get("entity_name", device_name)

        device_info = DeviceInfo(
            identifiers={(DOMAIN, "virtual_device_group")},
            name="虚拟设备",
            manufacturer="HA数据存储 — 虚拟设备",
        )

        entity_cls = VIRTUAL_DEVICE_CLASSES.get(device_type)
        if not entity_cls:
            raise ValueError(f"不支持的虚拟设备类型: {device_type}")

        entities = []
        domain = device_type
        # media 和 speaker 类型都使用 media_player 域
        media_types = {"media", "speaker"}
        if device_type in media_types:
            domain = "media_player"
            if not entity_id.startswith("media_player."):
                entity_id = f"media_player.{entity_id.split('.', 1)[1] if '.' in entity_id else entity_id}"
                config["entity_id"] = entity_id

        # 创建实体
        extra_sensors = []  # 附属传感器，需要走 sensor 平台
        if device_type == "climate":
            climate = VirtualClimate(entity_id, entity_name, device_info)
            temp_sensor_id = f"sensor.{entity_id.split('.', 1)[1]}_temp"
            temp_sensor = VirtualClimateSensor(
                temp_sensor_id, f"{device_name} 温度", device_info, climate,
            )
            entities = [climate]
            extra_sensors = [temp_sensor]
            self._hass.loop.call_soon(
                lambda ts=temp_sensor: ts.start_simulation(self._hass)
            )
        elif device_type == "sensor":
            init_val = config.get("init_value")
            unit = config.get("unit")
            sensor = VirtualSensor(entity_id, entity_name, device_info, init_val, unit)
            entities = [sensor]
        elif device_type == "number":
            min_val = float(config.get("min", 0))
            max_val = float(config.get("max", 100))
            step = float(config.get("step", 1))
            unit = config.get("unit")
            init_val = config.get("init_value")
            if init_val is not None:
                init_val = float(init_val)
            number = VirtualNumber(entity_id, entity_name, device_info,
                                   min_val, max_val, step, unit, init_val)
            entities = [number]
        elif device_type == "light":
            # 灯：带调光参数（色温范围 / 初始亮度）
            light = VirtualLight(entity_id, entity_name, device_info, config)
            entities = [light]
        elif device_type == "select":
            options = config.get("options", [])
            if isinstance(options, str):
                options = [s.strip() for s in options.split(",") if s.strip()]
            sel = VirtualSelect(entity_id, entity_name, device_info, options)
            entities = [sel]
        elif device_type == "binary_sensor":
            is_on = config.get("init_value", False)
            bsen = VirtualBinarySensor(entity_id, entity_name, device_info)
            if is_on:
                bsen._attr_is_on = True
            entities = [bsen]
        else:
            entity = entity_cls(entity_id, entity_name, device_info)
            entities = [entity]

        # 自定义图标（mdi:xxx）：应用到该设备下所有实体
        _icon = str(config.get("icon") or "").strip()
        if _icon:
            for _ent in list(entities) + list(extra_sensors):
                try:
                    _ent._attr_icon = _icon
                except Exception:
                    pass

        # 添加主设备实体到对应对平台
        add_cb = self._hass.data.get(DOMAIN, {}).get(f"async_add_{domain}")
        if add_cb:
            add_cb(entities)
        else:
            _LOGGER.warning("[virtual] 域 %s 未就绪", domain)

        # 添加附属传感器到 sensor 平台
        if extra_sensors:
            sensor_cb = self._hass.data.get(DOMAIN, {}).get("async_add_sensor")
            if sensor_cb:
                sensor_cb(extra_sensors)
                for s in extra_sensors:
                    entities.append(s)

        self._save_to_db(config)
        _LOGGER.info("[virtual] 创建虚拟设备 %s (%s), %d 个实体",
                      entity_id, device_type, len(entities))

        # 记录到追踪列表
        self._hass.data.setdefault(DOMAIN, {}).setdefault("virtual_devices", []).append({
            "entity_id": entity_id,
            "device_type": device_type,
            "device_name": device_name,
            "icon": _icon,
            "entity_count": len(entities),
            "entities": entities,
        })

        return {
            "entity_id": entity_id,
            "device_type": device_type,
            "device_name": device_name,
            "entity_count": len(entities),
        }

    def update_device(self, entity_id: str, patch: dict) -> dict:
        """编辑虚拟设备：合并可编辑字段后重建实体，并尽量保留当前状态快照。"""
        saved = self.load_from_db()
        cfg = next((c for c in saved if str(c.get("entity_id") or "") == entity_id), None)
        if not cfg:
            item = self._find_inmem_item(entity_id)
            if not item:
                raise ValueError(f"未找到虚拟设备: {entity_id}")
            cfg = {
                "device_type": item.get("device_type"),
                "entity_id": entity_id,
                "device_name": item.get("device_name", ""),
                "entity_name": item.get("device_name", ""),
                "icon": item.get("icon", ""),
            }
        patch = patch or {}
        for k in ("device_name", "entity_name"):
            if k in patch and patch.get(k) is not None:
                cfg[k] = str(patch.get(k) or "").strip()
        for k in ("icon", "init_value", "unit", "min", "max", "step", "options",
                  "supported_color_modes", "min_color_temp_kelvin",
                  "max_color_temp_kelvin", "default_brightness",
                  "default_color_temp_kelvin"):
            if k in patch:
                cfg[k] = patch.get(k)
        if not cfg.get("device_name"):
            cfg["device_name"] = cfg.get("entity_name") or entity_id
        if not cfg.get("entity_name"):
            cfg["entity_name"] = cfg["device_name"]

        # 编辑前抓取各实体当前状态（重建后写回）
        item = self._find_inmem_item(entity_id)
        snap_map: dict[str, dict] = {}
        for ent in (item or {}).get("entities") or []:
            eid = getattr(ent, "entity_id", None)
            if not eid:
                continue
            st = self._hass.states.get(eid)
            if st is not None:
                snap_map[eid] = {"state": st.state, "attributes": dict(st.attributes)}

        self.delete_device(entity_id)
        self.create_device(cfg)
        new_item = self._find_inmem_item(cfg["entity_id"])
        pending = []
        if new_item and snap_map:
            for ent in new_item.get("entities") or []:
                eid = getattr(ent, "entity_id", None)
                if eid and eid in snap_map:
                    pending.append((ent, snap_map[eid]))
        if pending:
            try:
                self._hass.async_create_task(self._flush_snapshots(pending))
            except Exception:
                _LOGGER.debug("[virtual] 编辑后回填状态任务创建失败", exc_info=True)
        return {
            "entity_id": cfg["entity_id"],
            "device_type": cfg.get("device_type", ""),
            "device_name": cfg.get("device_name", ""),
            "entity_count": (new_item or {}).get("entity_count", 0),
        }

    def list_devices(self) -> list[dict]:
        return self._hass.data.get(DOMAIN, {}).get("virtual_devices", [])

    def delete_device(self, entity_id: str) -> bool:
        vd_list = self._hass.data.get(DOMAIN, {}).get("virtual_devices", [])
        target = None
        for item in vd_list:
            if item["entity_id"] == entity_id:
                target = item
                break
        if not target:
            return False

        # 从 entity_registry 和 state_machine 移除所有关联实体
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(self._hass)
        for ent in target["entities"]:
            eid = getattr(ent, 'entity_id', None) or getattr(ent, '_attr_entity_id', None)
            if eid:
                reg.async_remove(eid)
                self._hass.states.async_remove(eid)

        vd_list.remove(target)
        self._remove_from_db(entity_id)
        _LOGGER.info("[virtual] 删除虚拟设备 %s", entity_id)
        return True

    @staticmethod
    def _type_label(t: str) -> str:
        return {"switch": "开关", "light": "灯", "climate": "空调",
                "cover": "窗帘", "fan": "风扇", "lock": "门锁",
                "sensor": "传感器", "binary_sensor": "二元传感器",
                "number": "数值", "select": "选择器",
                "vacuum": "扫地机器人",
                "media": "媒体播放器", "speaker": "音响/音箱"}.get(t, t)


# =========================================================================== #
#  导入状态回填：把导出快照的 {state, attributes} 写回实体内部字段                   #
# =========================================================================== #
# 媒体播放器（VirtualMedia / VirtualSpeaker）属性键 → 内部 _attr_* 字段映射
_MEDIA_ATTR_MAP: dict[str, str] = {
    "volume_level": "_attr_volume_level",
    "is_volume_muted": "_attr_is_volume_muted",
    "source": "_attr_source",
    "sound_mode": "_attr_sound_mode",
    "media_title": "_attr_media_title",
    "media_artist": "_attr_media_artist",
    "media_album_name": "_attr_media_album_name",
    "media_image_url": "_attr_media_image_url",
    "media_content_id": "_attr_media_content_id",
    "media_content_type": "_attr_media_content_type",
    "media_duration": "_attr_media_duration",
    "media_position": "_attr_media_position",
    "media_position_updated_at": "_attr_media_position_updated_at",
    "shuffle": "_attr_shuffle",
    "repeat": "_attr_repeat",
    "app_id": "_attr_app_id",
    "app_name": "_attr_app_name",
}


def _parse_media_state(value: Any) -> MediaPlayerState:
    """把快照里的媒体状态字符串安全转回 MediaPlayerState。"""
    if not value:
        return MediaPlayerState.OFF
    try:
        return MediaPlayerState(str(value))
    except ValueError:
        return MediaPlayerState.OFF


def _apply_snapshot_fields(entity: Any, snapshot: dict) -> None:
    """按实体类型把 {state, attributes} 快照写回实体内部 _attr_* 字段。

    仅修改内部字段，不负责 async_write_ha_state（由调用方统一刷新），
    便于在实体 add 完成后再调用。
    """
    state = snapshot.get("state")
    attrs = snapshot.get("attributes") or {}
    if not isinstance(attrs, dict):
        attrs = {}

    # 虚拟开关
    if isinstance(entity, VirtualSwitch):
        entity._attr_is_on = state == "on"

    # 虚拟灯光（ON/OFF + 亮度 + 色温 + 颜色）
    elif isinstance(entity, VirtualLight):
        entity._attr_is_on = state == "on"
        if attrs.get("brightness") is not None:
            entity._attr_brightness = _light_int(
                attrs["brightness"], entity._attr_brightness, 1, 255)
        if attrs.get("color_temp_kelvin") is not None:
            entity._attr_color_temp_kelvin = _light_int(
                attrs["color_temp_kelvin"], entity._attr_color_temp_kelvin,
                entity._attr_min_color_temp_kelvin, entity._attr_max_color_temp_kelvin)
        if getattr(entity, "_supports_color", False):
            if attrs.get("rgb_color") is not None:
                entity._apply_rgb(attrs["rgb_color"])
            elif attrs.get("hs_color") is not None:
                entity._apply_hs(attrs["hs_color"])
        mode = attrs.get("color_mode")
        if mode in getattr(entity, "_attr_supported_color_modes", ()):  # 只能落回支持的模式
            entity._attr_color_mode = mode

    # 虚拟空调
    elif isinstance(entity, VirtualClimate):
        hvac = state or attrs.get("hvac_mode")
        if hvac:
            try:
                entity._attr_hvac_mode = HVACMode(str(hvac))
            except ValueError as exc:
                _LOGGER.debug("virtual_devices.py:1846 忽略异常: %s", exc)
        try:
            cur = attrs.get("current_temperature")
            if cur is not None:
                entity._attr_native_current_temperature = float(cur)
        except (TypeError, ValueError) as exc:
            _LOGGER.debug("virtual_devices.py:1852 忽略异常: %s", exc)
        try:
            target = attrs.get("temperature", attrs.get("target_temperature"))
            if target is not None:
                entity._attr_native_target_temperature = float(target)
        except (TypeError, ValueError) as exc:
            _LOGGER.debug("virtual_devices.py:1858 忽略异常: %s", exc)
        if attrs.get("fan_mode") is not None:
            entity._attr_fan_mode = attrs["fan_mode"]
        if attrs.get("swing_mode") is not None:
            entity._attr_swing_mode = attrs["swing_mode"]

    # 空调模拟温度传感器
    elif isinstance(entity, VirtualClimateSensor):
        try:
            if state is not None:
                entity._attr_native_value = float(state)
        except (TypeError, ValueError) as exc:
            _LOGGER.debug("virtual_devices.py:1870 忽略异常: %s", exc)

    # 虚拟窗帘
    elif isinstance(entity, VirtualCover):
        entity._attr_is_closed = state == "closed"
        pos = attrs.get("current_position")
        if pos is not None:
            try:
                entity._attr_current_cover_position = int(pos)
            except (TypeError, ValueError) as exc:
                _LOGGER.debug("virtual_devices.py:1880 忽略异常: %s", exc)

    # 虚拟风扇
    elif isinstance(entity, VirtualFan):
        entity._attr_is_on = state == "on"
        pct = attrs.get("percentage")
        if pct is not None:
            try:
                entity._attr_percentage = int(pct)
            except (TypeError, ValueError) as exc:
                _LOGGER.debug("virtual_devices.py:1890 忽略异常: %s", exc)

    # 虚拟门锁
    elif isinstance(entity, VirtualLock):
        entity._attr_is_locked = state == "locked"

    # 虚拟传感器
    elif isinstance(entity, VirtualSensor):
        if state is not None and state not in ("unknown", "unavailable"):
            try:
                entity._attr_native_value = float(state)
            except (TypeError, ValueError):
                entity._attr_native_value = state

    # 虚拟二元传感器
    elif isinstance(entity, VirtualBinarySensor):
        entity._attr_is_on = state == "on"

    # 虚拟数值
    elif isinstance(entity, VirtualNumber):
        try:
            if state is not None:
                entity._attr_native_value = float(state)
        except (TypeError, ValueError) as exc:
            _LOGGER.debug("virtual_devices.py:1914 忽略异常: %s", exc)

    # 虚拟选择器
    elif isinstance(entity, VirtualSelect):
        if state in (entity._attr_options or []):
            entity._attr_current_option = state

    # 虚拟扫地机器人
    elif isinstance(entity, VirtualVacuum):
        if state in (STATE_CLEANING, STATE_DOCKED, STATE_PAUSED,
                     STATE_RETURNING, STATE_IDLE, STATE_ERROR):
            entity._attr_state = state
        if attrs.get("battery_level") is not None:
            try:
                entity._attr_battery_level = int(attrs["battery_level"])
            except (TypeError, ValueError) as exc:
                _LOGGER.debug("virtual_devices.py:1930 忽略异常: %s", exc)
        if attrs.get("fan_speed") is not None:
            entity._attr_fan_speed = attrs["fan_speed"]
        if attrs.get("status") is not None:
            entity._attr_status = attrs["status"]

    # 虚拟媒体 / 音响
    elif isinstance(entity, (VirtualMedia, VirtualSpeaker)):
        entity._attr_state = _parse_media_state(state)
        for key, attr_name in _MEDIA_ATTR_MAP.items():
            if key in attrs and attrs[key] is not None:
                setattr(entity, attr_name, attrs[key])
