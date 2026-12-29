import logging
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from .const import DOMAIN
from .features.bridge.bridge_entities import get_bridge_entities_for_platform, get_bridge_device_info
_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(hass, entry, async_add_entities):
    hass.data.setdefault(DOMAIN, {})["async_add_binary_sensor"] = async_add_entities
    bdi = get_bridge_device_info(entry.entry_id)
    try: be = get_bridge_entities_for_platform(hass, "binary_sensor", bdi)
    except Exception as e: _LOGGER.error("[bridge] binary_sensor: %s", e); return
    if not be: return
    entities = [ent for _, ent in be]
    rb = hass.data.setdefault(DOMAIN, {}).setdefault("bridge_entity_instances", {})
    for eid, ent in be: rb[eid] = ent
    async_add_entities(entities)
    _LOGGER.info("[bridge] binary_sensor 创建 %d 个", len(be))
