"""ha_data_store 按钮实体平台。

button.ha_data_store_daily_summary：
  点击（button.press）→ 立即调用 sensor.today_family_status 的 async_trigger_refresh
  执行今日家庭状态聚合并刷新传感器状态。

button.ha_data_store_automation_status_refresh：
  点击 → 立即调用 sensor.ha_data_store_automation 的 async_trigger_refresh
  手动刷新自动化状态传感器（automations / automation_logs / ha_automation 汇总）。

button.ha_data_store_fill_device_icon：
  点击 → 按 report_entities 覆盖更新 device_history.icon（历史数据回填），
  状态属性记录本次写入行数与执行时间；新增记录时的 icon 同步不受影响。

button.ha_data_store_db_compress：
  点击 → 对集成 SQLite 数据库执行 VACUUM 压缩，状态属性记录压缩前/压缩后大小与压缩时间。
"""

from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .core.api_base import _safe_error

_LOGGER = logging.getLogger(__name__)

_COMPRESS_ENTITY_ID = "button.ha_data_store_db_compress"


def _fmt_size(num_bytes: int) -> str:
    """把字节数格式化为易读大小。"""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1048576:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / 1048576:.2f} MB"


class DailySummaryButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "daily_summary_trigger"
    _attr_icon = "mdi:clipboard-text-play-outline"

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_daily_summary_trigger"
        self._attr_device_info = device_info

    async def async_press(self) -> None:
        """点击触发今日家庭状态总结。"""
        try:
            sensor = self._hass.data.get(DOMAIN, {}).get("today_family_sensor")
            if sensor is None:
                _LOGGER.error("[HDS] 今日总结传感器未初始化，无法触发")
                return
            await sensor.async_trigger_refresh(force=True)
            _LOGGER.info("[HDS] 今日家庭状态总结已触发")
        except Exception as e:
            _LOGGER.exception("[HDS] 触发今日家庭状态总结失败: %s", e)


class AutomationStatusButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "automation_status_refresh"
    _attr_icon = "mdi:refresh"

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_automation_status_refresh"
        self._attr_device_info = device_info

    async def async_press(self) -> None:
        """点击手动刷新自动化状态传感器。"""
        try:
            sensor = self._hass.data.get(DOMAIN, {}).get("automation_status_sensor")
            if sensor is None:
                _LOGGER.error("[HDS] 自动化状态传感器未初始化，无法刷新")
                return
            await sensor.async_trigger_refresh()
            _LOGGER.info("[HDS] 自动化状态已手动刷新")
        except Exception as e:
            _LOGGER.exception("[HDS] 手动刷新自动化状态失败: %s", e)


class FillDeviceIconButton(ButtonEntity):
    """回填设备图标按钮：按 report_entities 覆盖更新 device_history.icon。

    强制实体ID：button.ha_data_store_fill_device_icon
    状态属性：最近一次写入行数 / 执行时间。

    背景：device_history.icon 的历史回填属低频一次性操作（首次升级补列、
    前端批量改了图标需要纠正历史），不再随 HA 启动自动执行，改为本按钮按需触发。
    新增记录时仍会自动同步 icon，不受影响。
    """

    _attr_has_entity_name = True
    _attr_translation_key = "fill_device_icon"
    _attr_icon = "mdi:image-sync"

    def __init__(self, hass: HomeAssistant, device_info: DeviceInfo):
        self._hass = hass
        self.entity_id = "button.ha_data_store_fill_device_icon"
        self._attr_unique_id = f"{DOMAIN}_fill_device_icon"
        self._attr_device_info = device_info
        # 最近一次回填结果（写入行数 / 执行时间）
        self._last: dict[str, object] = {}

    @property
    def extra_state_attributes(self) -> dict[str, object] | None:
        return self._last or None

    async def async_press(self) -> None:
        """点击回填 device_history.icon。"""
        fill = self._hass.data.get(DOMAIN, {}).get("async_fill_device_icon")
        if fill is None:
            _LOGGER.error("[HDS] 设备图标回填处理器未初始化，无法执行")
            return
        try:
            changed = await fill()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[HDS] 回填 device_history.icon 失败: %s", exc)
            return
        self._last = {
            "写入行数": int(changed or 0),
            "执行时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.async_write_ha_state()
        _LOGGER.info("[HDS] device_history.icon 回填完成，写入 %s 行", self._last["写入行数"])


class DatabaseCompressButton(ButtonEntity):
    """数据库压缩按钮：点击执行 VACUUM 压缩。

    强制实体ID：button.ha_data_store_db_compress
    状态属性：压缩前大小 / 压缩后大小 / 压缩时间。
    """

    _attr_has_entity_name = False
    _attr_name = "数据库压缩"
    _attr_icon = "mdi:database-arrow-down"

    def __init__(self, hass: HomeAssistant, device_info: DeviceInfo):
        self._hass = hass
        self.entity_id = _COMPRESS_ENTITY_ID
        self._attr_unique_id = f"{DOMAIN}_db_compress"
        self._attr_device_info = device_info
        # 最近一次压缩结果（压缩前大小 / 压缩后大小 / 压缩时间）
        self._last: dict[str, str] = {}

    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        return self._last or None

    def _do_compress(self) -> dict:
        """在 executor 中执行 VACUUM 压缩（阻塞操作）。"""
        db_path = str(self._hass.data.get(DOMAIN, {}).get("db_path", ""))
        if not db_path or not os.path.isfile(db_path):
            return {"error": f"数据库文件不存在: {db_path}"}
        try:
            size_before = os.path.getsize(db_path)
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                # 保持 WAL：先收缩 -wal，再 VACUUM（WAL 下可正常执行）
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("VACUUM")
                conn.commit()
            finally:
                conn.close()
            size_after = os.path.getsize(db_path)
            return {
                "size_before": size_before,
                "size_after": size_after,
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
        except Exception as exc:
            _LOGGER.exception("[HDS] 数据库压缩执行失败")
            return {"error": _safe_error(exc)}

    async def async_press(self) -> None:
        """点击执行数据库压缩。"""
        try:
            result = await self._hass.async_add_executor_job(self._do_compress)
        except Exception as exc:
            _LOGGER.exception("[HDS] 数据库压缩任务提交失败")
            return
        if "error" in result:
            _LOGGER.error("[HDS] 数据库压缩失败: %s", result["error"])
            return
        self._last = {
            "压缩前大小": _fmt_size(result["size_before"]),
            "压缩后大小": _fmt_size(result["size_after"]),
            "压缩时间": result["time"],
        }
        self.async_write_ha_state()
        _LOGGER.info(
            "[HDS] 数据库压缩完成: %s -> %s (%s)",
            _fmt_size(result["size_before"]),
            _fmt_size(result["size_after"]),
            result["time"],
        )


class FootprintScanButton(ButtonEntity):
    """「一生足迹」设备下的「立即扫描」按钮。"""

    _attr_has_entity_name = True
    _attr_name = "立即扫描"
    _attr_icon = "mdi:map-search"
    _attr_unique_id = f"{DOMAIN}_footprint_scan"
    _attr_suggested_object_id = "hds_footprint_scan"
    _forced_entity_id = "button.hds_footprint_scan"

    def __init__(self, hass: HomeAssistant, device_info) -> None:
        self._hass = hass
        self._attr_device_info = device_info

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._async_force_entity_id()

    def _async_force_entity_id(self) -> None:
        """把已注册的按钮 id 修正为 button.hds_footprint_scan（旧拼音长名迁移）。"""
        try:
            registry = er.async_get(self._hass)
            current = registry.async_get_entity_id("button", DOMAIN, self._attr_unique_id)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[footprint] 读取实体注册表失败: %s", exc)
            return
        if not current or current == self._forced_entity_id:
            return
        if registry.async_get(self._forced_entity_id):
            _LOGGER.warning(
                "[footprint] 目标实体 id %s 已被占用，保留 %s",
                self._forced_entity_id, current,
            )
            return
        try:
            registry.async_update_entity(current, new_entity_id=self._forced_entity_id)
            _LOGGER.info("[footprint] 按钮 id 已修正：%s → %s", current, self._forced_entity_id)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[footprint] 修正按钮 id 失败（%s）: %s", current, exc)

    async def async_press(self) -> None:
        manager = self._hass.data.get(DOMAIN, {}).get("footprint_manager")
        if manager is None:
            _LOGGER.warning("[footprint] 立即扫描失败：manager 未就绪")
            return
        try:
            result = await manager.async_scan_all()
            _LOGGER.info("[footprint] 手动扫描完成: %s", result)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[footprint] 手动扫描失败: %s", exc)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    # 存储回调，供辅助元素动态创建
    hass.data.setdefault(DOMAIN, {})["async_add_button"] = async_add_entities

    device_info = DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name="HA数据统一存储系统", manufacturer="HA数据统一存储系统",
    )
    entities = [
        DailySummaryButton(hass, device_info),
        AutomationStatusButton(hass, device_info),
        FillDeviceIconButton(hass, device_info),
        DatabaseCompressButton(hass, device_info),
    ]
    # 一生足迹设备下的「立即扫描」（独立设备，不挂在主设备上）
    try:
        from .features.footprint.footprint_entities import footprint_device_info
        entities.append(FootprintScanButton(hass, footprint_device_info(hass)))
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("[footprint] 立即扫描按钮创建失败: %s", exc)
    async_add_entities(entities)
