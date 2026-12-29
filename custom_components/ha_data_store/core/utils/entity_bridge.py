"""跨功能通用：路径取值与桥接实体注册（文件源 / 网络 API 源 / 属性提取共用）。

放在 core/utils/ 下，避免文件源、网络 API 源等独立模块反向依赖「属性提取」模块。
"""
from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from ...const import DOMAIN


def _extract_nested_value(attrs: dict, path: str) -> Any | None:
    """根据点号路径从属性字典中提取值，如 'power.total' → attrs['power']['total']。

    路径段为数字时也支持从列表取下标的元素（如 'data.0.title'）。
    """
    parts = path.split(".")
    value = attrs
    for part in parts:
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list):
            try:
                value = value[int(part)]
            except (ValueError, IndexError, TypeError):
                return None
        else:
            return None
    return value


def _ensure_bridge_entity_config_entry(hass: HomeAssistant, entity_id: str) -> None:
    """补齐实体注册表的 config_entry_id（缺失时设备页/集成页不计入实体数与列表）。"""
    entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
    if not entry_id or not entity_id:
        return
    try:
        entity_registry = er.async_get(hass)
        entry = entity_registry.async_get(entity_id)
        if entry is not None and entry.config_entry_id != entry_id:
            entity_registry.async_update_entity(entity_id, config_entry_id=entry_id)
    except Exception:  # noqa: BLE001 —— 兼容不同 HA 版本，失败不影响实体写入
        pass


def _set_bridge_entity_sync(
    hass: HomeAssistant, entity_id: str, state: str, attributes: dict,
    device_id: str, unique_id: str,
) -> str:
    """创建或更新一个关联到设备的实体（同步版本，放线程池执行）；返回实际 entity_id。"""
    entity_registry = er.async_get(hass)
    entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
    config_entry = None
    if entry_id:
        try:
            config_entry = hass.config_entries.async_get_entry(entry_id)
        except Exception:  # noqa: BLE001
            config_entry = None
    kwargs = {
        "device_id": device_id,
        "suggested_object_id": entity_id.split(".", 1)[-1] if "." in entity_id else entity_id,
    }
    if config_entry is not None:
        kwargs["config_entry"] = config_entry
    entry = entity_registry.async_get_or_create("sensor", DOMAIN, unique_id, **kwargs)
    actual_entity_id = entry.entity_id
    # 旧实体可能是在未绑定 config_entry 的情况下创建的：补绑，确保集成页/设备页统计与列出
    if config_entry is not None and entry.config_entry_id != config_entry.entry_id:
        try:
            entry = entity_registry.async_update_entity(
                actual_entity_id, config_entry_id=config_entry.entry_id)
            actual_entity_id = entry.entity_id
        except Exception:  # noqa: BLE001
            pass
    hass.states.async_set(actual_entity_id, state, attributes=attributes)
    return actual_entity_id
