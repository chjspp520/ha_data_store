"""date 平台：一生足迹的「查询日期」实体。

HA 的平台入口必须放在集成根目录（与 sensor.py 同级）；实现放在 footprint_entities.py。
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    from .footprint_entities import async_setup_footprint_date

    await async_setup_footprint_date(hass, entry, async_add_entities)
