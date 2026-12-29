"""辅助元素模块 — 把原生 HA 辅助元素(helper)导入为本集成自管的实体。

方案 Y 目标域映射（entity_id 前缀会变化，后段保留原名）：
  input_boolean  → switch
  input_number   → number      (保留 min/max/step/unit)
  counter        → number      (保留计数当前值 + min/max/step/initial)
  input_select   → select      (保留 options 与当前选项)
  input_button   → button      (无状态，仅配置)
  input_text     → text        (保留文本值)
  binary_sensor  → binary_sensor

所有实体使用 RestoreEntity，导入后状态写回会进入 HA restore_state，重启自动恢复。
实体通过平台 setup 时存储的 async_add_<domain> 回调动态创建，无需重启。
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.restore_state import RestoreEntity

try:
    from homeassistant.components.text import TextEntity as _TextEntity
except Exception:  # pragma: no cover - 老版本可能无 text 组件
    _TextEntity = None

from ...const import DOMAIN
from ...core.api_base import _safe_error
from .http_helper import (
    NET_SOURCE_TYPES,
    HelperNetMixin,
    normalize_network_config,
    parse_number_remote as _net_parse_number,
    parse_select_remote as _net_parse_select,
    parse_switch_remote as _net_parse_switch,
    parse_text_remote as _net_parse_text,
)

_LOGGER = logging.getLogger(__name__)

HELPER_GROUP_ID = "helper_entities"


# =========================================================================== #
#  辅助元素目标实体类                                                                #
# =========================================================================== #
def _helper_device_info() -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, HELPER_GROUP_ID)},
        name="辅助元素",
        manufacturer="HA数据存储 — 辅助元素",
    )


class HelperSwitch(HelperNetMixin, SwitchEntity, RestoreEntity):
    """由原生 input_boolean 转换而来（域 switch）；网络类型可选绑定 HTTP 动作。"""

    _net_domain = "switch"
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, icon: str | None = None,
                 initial_on: bool = False, network: dict | None = None) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_helper_{entity_id}"
        self._attr_name = name
        self._attr_device_info = _helper_device_info()
        if icon:
            self._attr_icon = icon
        self._attr_is_on = bool(initial_on)
        self.entity_id = entity_id
        self._net_setup(network)
        self._net_confirmed = bool(self._attr_is_on)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            self._attr_is_on = last.state == "on"
        self._net_sync_confirmed()

    async def async_turn_on(self, **kwargs) -> None:
        if self._net_cfg is not None:
            await self._net_do_action(True, True)
            return
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        if self._net_cfg is not None:
            await self._net_do_action(False, True)
            return
        self._attr_is_on = False
        self.async_write_ha_state()

    def _net_get_state_value(self):
        return bool(self._attr_is_on)

    def _net_set_state_value(self, value) -> None:
        self._attr_is_on = bool(value)

    def _net_parse_remote(self, raw):
        return _net_parse_switch(raw)


class HelperBinarySensor(BinarySensorEntity, RestoreEntity):
    """原生 binary_sensor 转换而来（域 binary_sensor）。"""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, icon: str | None = None,
                 initial_on: bool = False) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_helper_{entity_id}"
        self._attr_name = name
        self._attr_device_info = _helper_device_info()
        if icon:
            self._attr_icon = icon
        self._attr_is_on = bool(initial_on)
        self.entity_id = entity_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            self._attr_is_on = last.state == "on"


class HelperNumber(HelperNetMixin, NumberEntity, RestoreEntity):
    """原生 input_number / counter 转换而来（域 number）；网络类型可选绑定 HTTP 动作。"""

    _net_domain = "number"
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, icon: str | None = None,
                 min_val: float | None = None, max_val: float | None = None,
                 step: float | None = None, unit: str | None = None,
                 value: float | None = None, network: dict | None = None) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_helper_{entity_id}"
        self._attr_name = name
        self._attr_device_info = _helper_device_info()
        if icon:
            self._attr_icon = icon
        self._attr_native_min_value = float(min_val) if min_val is not None else 0.0
        self._attr_native_max_value = float(max_val) if max_val is not None else 100.0
        if self._attr_native_max_value < self._attr_native_min_value:
            self._attr_native_max_value = self._attr_native_min_value
        step_val = float(step) if step is not None else 1.0
        self._attr_native_step = step_val if step_val > 0 else 1.0
        if unit:
            self._attr_native_unit_of_measurement = unit
        raw_value = float(value) if value is not None else self._attr_native_min_value
        # 约束到 [min, max]，避免超出范围告警
        self._attr_native_value = max(
            self._attr_native_min_value,
            min(self._attr_native_max_value, raw_value),
        )
        self.entity_id = entity_id
        self._net_setup(network)
        self._net_confirmed = float(self._attr_native_value)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None:
            try:
                self._attr_native_value = float(last.state)
            except (TypeError, ValueError) as exc:
                _LOGGER.debug("helper_entities.py:147 忽略异常: %s", exc)
        self._net_sync_confirmed()

    async def async_set_native_value(self, value: float) -> None:
        val = float(value)
        if self._net_cfg is not None:
            await self._net_do_action(val, True)
            return
        self._attr_native_value = val
        self.async_write_ha_state()

    def _net_get_state_value(self):
        return self._attr_native_value

    def _net_set_state_value(self, value) -> None:
        try:
            val = float(value)
        except (TypeError, ValueError):
            return
        self._attr_native_value = max(
            self._attr_native_min_value,
            min(self._attr_native_max_value, val),
        )

    def _net_parse_remote(self, raw):
        return _net_parse_number(raw)

    @property
    def native_value(self) -> float:
        return self._attr_native_value


class HelperSelect(HelperNetMixin, SelectEntity, RestoreEntity):
    """原生 input_select 转换而来（域 select）；网络类型可选绑定 HTTP 动作。"""

    _net_domain = "select"
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, icon: str | None = None,
                 options: list[str] | None = None,
                 current: str | None = None, network: dict | None = None) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_helper_{entity_id}"
        self._attr_name = name
        self._attr_device_info = _helper_device_info()
        if icon:
            self._attr_icon = icon
        opts = options or ["选项1"]
        if isinstance(opts, str):
            opts = [s.strip() for s in opts.split(",") if s.strip()] or ["选项1"]
        elif not isinstance(opts, list):
            opts = [str(o) for o in opts]
        self._attr_options = opts
        self._attr_current_option = current if current in opts else opts[0]
        self.entity_id = entity_id
        self._net_setup(network)
        self._net_confirmed = self._attr_current_option

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state is not None and last.state in self._attr_options:
            self._attr_current_option = last.state
        self._net_sync_confirmed()

    async def async_select_option(self, option: str) -> None:
        if self._net_cfg is not None:
            await self._net_do_action(option, True)
            return
        self._attr_current_option = option
        self.async_write_ha_state()

    def _net_get_state_value(self):
        return self._attr_current_option

    def _net_set_state_value(self, value) -> None:
        if value in (self._attr_options or []):
            self._attr_current_option = value

    def _net_parse_remote(self, raw):
        return _net_parse_select(raw, list(self._attr_options or []))

    @property
    def current_option(self) -> str | None:
        return self._attr_current_option


class HelperButton(HelperNetMixin, ButtonEntity):
    """原生 input_button 转换而来（域 button，无状态仅配置）；网络类型可选绑定 HTTP 动作。"""

    _net_domain = "button"
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entity_id: str, name: str, icon: str | None = None,
                 network: dict | None = None) -> None:
        super().__init__()
        self._attr_unique_id = f"{DOMAIN}_helper_{entity_id}"
        self._attr_name = name
        self._attr_device_info = _helper_device_info()
        if icon:
            self._attr_icon = icon
        self.entity_id = entity_id
        self._net_setup(network)

    async def async_press(self) -> None:
        if self._net_cfg is not None:
            await self._net_do_action(None, False)
            return
        _LOGGER.info("[helper] 按钮 %s 被按下（无绑定动作）", self.entity_id)


if _TextEntity is not None:

    class HelperText(HelperNetMixin, _TextEntity, RestoreEntity):
        """原生 input_text 转换而来（域 text）；网络类型可选绑定 HTTP 动作。"""

        _net_domain = "text"
        _attr_has_entity_name = True
        _attr_should_poll = False

        def __init__(self, entity_id: str, name: str, icon: str | None = None,
                     value: str | None = None, network: dict | None = None) -> None:
            super().__init__()
            self._attr_unique_id = f"{DOMAIN}_helper_{entity_id}"
            self._attr_name = name
            self._attr_device_info = _helper_device_info()
            if icon:
                self._attr_icon = icon
            self._attr_native_value = value if value is not None else ""
            self.entity_id = entity_id
            self._net_setup(network)
            self._net_confirmed = self._attr_native_value

        async def async_added_to_hass(self) -> None:
            await super().async_added_to_hass()
            last = await self.async_get_last_state()
            if last and last.state not in (None, "unavailable", "unknown"):
                self._attr_native_value = last.state
            self._net_sync_confirmed()

        async def async_set_value(self, value: str) -> None:
            val = str(value)
            if self._net_cfg is not None:
                await self._net_do_action(val, True)
                return
            self._attr_native_value = val
            self.async_write_ha_state()

        def _net_get_state_value(self):
            return self._attr_native_value

        def _net_set_state_value(self, value) -> None:
            self._attr_native_value = "" if value is None else str(value)

        def _net_parse_remote(self, raw):
            return _net_parse_text(raw)

        @property
        def native_value(self) -> str:
            return self._attr_native_value

else:  # pragma: no cover - 老版本无 text 组件
    HelperText = None


# =========================================================================== #
#  类型映射                                                                       #
# =========================================================================== #
HELPER_DOMAIN_MAP: dict[str, str] = {
    "input_boolean": "switch",
    "input_number": "number",
    "counter": "number",
    "input_select": "select",
    "input_button": "button",
    "input_text": "text",
    "binary_sensor": "binary_sensor",
    "net_switch": "switch",
    "net_number": "number",
    "net_select": "select",
    "net_button": "button",
    "net_text": "text",
}

# 扫描候选域（不含 binary_sensor —— 避免把真实二进制传感器当辅助元素误导出）
SCAN_DOMAINS = ["input_boolean", "input_number", "counter",
                "input_select", "input_button", "input_text"]


def _target_entity_id(source_type: str, source_entity_id: str) -> str:
    """由源域类型 + 源实体 ID 计算目标 entity_id（替换前缀）。"""
    obj = source_entity_id.split(".", 1)[1] if "." in source_entity_id else source_entity_id
    return f"{HELPER_DOMAIN_MAP.get(source_type, source_type)}.{obj}"


# =========================================================================== #
#  辅助元素管理器                                                                  #
# =========================================================================== #
class HelperManager:
    """管理辅助元素实体的动态创建、删除、导入、导出与启动恢复。"""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._db_path = hass.data.get(DOMAIN, {}).get("db_path", "")

    # ---------- 内部追踪 ---------- #
    def _find_inmem_item(self, entity_id: str) -> dict | None:
        items = self._hass.data.get(DOMAIN, {}).get("helper_entities", [])
        for item in items:
            if item["entity_id"] == entity_id:
                return item
        return None

    # ---------- 构建实体 ---------- #
    def _build_entity(self, config: dict):
        """根据配置构建目标域实体实例。"""
        eid = config["entity_id"]
        name = config.get("device_name", eid)
        icon = config.get("icon")
        source_type = config.get("source_type", "")
        domain = HELPER_DOMAIN_MAP.get(source_type)
        network = config.get("network") if source_type in NET_SOURCE_TYPES else None
        if source_type in ("input_boolean", "net_switch"):
            return domain, HelperSwitch(eid, name, icon,
                                        initial_on=bool(config.get("initial_on", False)),
                                        network=network)
        if source_type == "binary_sensor":
            return domain, HelperBinarySensor(eid, name, icon,
                                              initial_on=bool(config.get("initial_on", False)))
        if source_type in ("input_number", "counter", "net_number"):
            value = config.get("value")
            return domain, HelperNumber(
                eid, name, icon,
                min_val=config.get("min"), max_val=config.get("max"),
                step=config.get("step"), unit=config.get("unit"),
                value=value, network=network,
            )
        if source_type in ("input_select", "net_select"):
            return domain, HelperSelect(
                eid, name, icon,
                options=config.get("options"),
                current=config.get("current_option", config.get("value")),
                network=network,
            )
        if source_type in ("input_button", "net_button"):
            return domain, HelperButton(eid, name, icon, network=network)
        if source_type in ("input_text", "net_text"):
            if HelperText is None:
                raise ValueError("当前 HA 版本不支持 text 组件，无法创建文本辅助元素")
            return domain, HelperText(eid, name, icon, config.get("value"),
                                      network=network)
        raise ValueError(f"不支持的辅助元素源类型: {source_type}")

    def _normalize_config(self, config: dict) -> dict:
        """规范化（网络类型会校验并补全 network 配置）。"""
        cfg = dict(config)
        src = str(cfg.get("source_type") or "").strip()
        domain = HELPER_DOMAIN_MAP.get(src)
        if not domain:
            raise ValueError(f"不支持的源类型: {src}")
        if src in NET_SOURCE_TYPES:
            cfg["network"] = normalize_network_config(cfg.get("network"), src, domain,
                                                       require_success=False)
        return cfg

    # ---------- 创建（注册实体 + 落库 + 追踪） ---------- #
    def create_helper(self, config: dict) -> dict:
        config = self._normalize_config(config)
        domain, ent = self._build_entity(config)
        add_cb = self._hass.data.get(DOMAIN, {}).get(f"async_add_{domain}")
        if not add_cb:
            raise ValueError(f"域 {domain} 平台未就绪")
        add_cb([ent])
        self._save_to_db(config)
        self._hass.data.setdefault(DOMAIN, {}).setdefault("helper_entities", []).append({
            "entity_id": config["entity_id"],
            "source_type": config.get("source_type", ""),
            "source_entity_id": config.get("source_entity_id", ""),
            "device_name": config.get("device_name", ""),
            "icon": config.get("icon") or "",
            "entity_count": 1,
            "entities": [ent],
            "config": dict(config),
        })
        _LOGGER.info("[helper] 创建辅助元素 %s (%s→%s)",
                     config["entity_id"], config.get("source_type", ""), domain)
        return {"entity_id": config["entity_id"], "entity": ent}

    # ---------- 编辑（原地更新实体属性 + 落库，不重建实体/保留状态） ---------- #
    def update_helper(self, entity_id: str, config: dict) -> dict:
        item = self._find_inmem_item(entity_id)
        if not item:
            raise ValueError(f"辅助元素 {entity_id} 未找到")
        old_cfg = dict(item.get("config") or {})
        source_type = old_cfg.get("source_type") or item.get("source_type") or ""
        domain = HELPER_DOMAIN_MAP.get(source_type)
        if not domain:
            raise ValueError(f"不支持的源类型: {source_type}")
        cfg = dict(old_cfg)
        cfg.update(dict(config))
        cfg["entity_id"] = entity_id
        cfg["source_type"] = source_type
        cfg["source_entity_id"] = (str(cfg.get("source_entity_id") or "").strip()
                                   or old_cfg.get("source_entity_id") or entity_id)
        cfg = self._normalize_config(cfg)
        if source_type not in NET_SOURCE_TYPES:
            cfg.pop("network", None)

        target = item.get("entities") or []
        ent = target[0] if target else None
        if ent is not None:
            if hasattr(ent, "_attr_name"):
                ent._attr_name = cfg.get("device_name") or entity_id
            try:
                ent._attr_icon = cfg.get("icon") or None
            except Exception:  # noqa: BLE001
                pass
            if isinstance(ent, HelperNumber):
                min_v = cfg.get("min")
                max_v = cfg.get("max")
                step_v = cfg.get("step")
                try:
                    ent._attr_native_min_value = float(min_v) if min_v is not None else 0.0
                    ent._attr_native_max_value = float(max_v) if max_v is not None else 100.0
                    if ent._attr_native_max_value < ent._attr_native_min_value:
                        ent._attr_native_max_value = ent._attr_native_min_value
                    if step_v is not None:
                        st = float(step_v)
                        ent._attr_native_step = st if st > 0 else 1.0
                    unit_v = cfg.get("unit")
                    ent._attr_native_unit_of_measurement = unit_v or None
                    cur = float(ent._attr_native_value)
                    ent._attr_native_value = max(
                        ent._attr_native_min_value,
                        min(ent._attr_native_max_value, cur),
                    )
                except (TypeError, ValueError):
                    pass
            elif isinstance(ent, HelperSelect):
                opts = cfg.get("options")
                if isinstance(opts, str):
                    opts = [s.strip() for s in opts.split(",") if s.strip()]
                if isinstance(opts, list):
                    clean_opts = [str(o) for o in opts if str(o).strip()]
                    if clean_opts:
                        ent._attr_options = clean_opts
                        if ent._attr_current_option not in clean_opts:
                            ent._attr_current_option = clean_opts[0]
            if hasattr(ent, "apply_network_config"):
                ent.apply_network_config(cfg.get("network") if source_type in NET_SOURCE_TYPES else None)

        self._save_to_db(cfg)
        item.update({
            "source_type": source_type,
            "source_entity_id": cfg.get("source_entity_id", ""),
            "device_name": cfg.get("device_name", ""),
            "icon": cfg.get("icon") or "",
            "config": cfg,
        })
        if ent is not None:
            try:
                ent.async_write_ha_state()
            except Exception:  # noqa: BLE001
                pass
        _LOGGER.info("[helper] 更新辅助元素 %s (%s)", entity_id, source_type)
        return {"entity_id": entity_id, "entity": ent}

    # ---------- 落库 ---------- #
    def _save_to_db(self, config: dict) -> None:
        if not self._db_path:
            return
        import sqlite3
        from datetime import datetime
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        store_keys = ("source_type", "source_entity_id", "device_name", "icon",
                      "min", "max", "step", "unit", "value",
                      "options", "current_option", "initial_on", "network")
        extra = {k: config.get(k) for k in store_keys if config.get(k) is not None}
        conn = sqlite3.connect(self._db_path)
        try:
            # upsert：保留 created_at（旧实现 INSERT OR REPLACE 在编辑时会重置创建时间）
            conn.execute(
                "INSERT INTO helper_entities "
                "(entity_id, source_type, source_entity_id, device_name, icon, extra_config, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(entity_id) DO UPDATE SET "
                "source_type = excluded.source_type, "
                "source_entity_id = excluded.source_entity_id, "
                "device_name = excluded.device_name, "
                "icon = excluded.icon, "
                "extra_config = excluded.extra_config",
                (config["entity_id"], config.get("source_type") or "",
                 config.get("source_entity_id") or "",
                 config.get("device_name") or "", config.get("icon") or "",
                 json.dumps(extra, ensure_ascii=False), now),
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
            conn.execute("DELETE FROM helper_entities WHERE entity_id = ?", (entity_id,))
            conn.commit()
        finally:
            conn.close()

    # ---------- 读取 ---------- #
    def load_from_db(self) -> list[dict]:
        """从 DB 读出全部辅助元素配置（用于启动恢复/再次导出）。"""
        if not self._db_path:
            return []
        import sqlite3
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM helper_entities").fetchall()
            result = []
            for row in rows:
                config = {
                    "source_type": row["source_type"],
                    "source_entity_id": row["source_entity_id"],
                    "entity_id": row["entity_id"],
                    "device_name": row["device_name"] or row["entity_id"],
                    "icon": row["icon"] or None,
                }
                try:
                    extra = json.loads(row["extra_config"] or "{}")
                    config.update(extra)
                except (json.JSONDecodeError, TypeError) as exc:
                    _LOGGER.debug("helper_entities.py:412 忽略异常: %s", exc)
                result.append(config)
            return result
        finally:
            conn.close()

    def list_helpers(self) -> list[dict]:
        """运行中的辅助元素列表（内存追踪）。"""
        return self._hass.data.get(DOMAIN, {}).get("helper_entities", [])

    # ---------- 删除 ---------- #
    def delete_helper(self, entity_id: str) -> bool:
        items = self.list_helpers()
        target = None
        for item in items:
            if item["entity_id"] == entity_id:
                target = item
                break
        if not target:
            return False
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(self._hass)
        for ent in target.get("entities") or []:
            eid = getattr(ent, "entity_id", None) or getattr(ent, "_attr_entity_id", None)
            if eid:
                try:
                    reg.async_remove(eid)
                except Exception as exc:
                    _LOGGER.debug("helper_entities.py:440 忽略异常: %s", exc)
                self._hass.states.async_remove(eid)
        items.remove(target)
        self._remove_from_db(entity_id)
        _LOGGER.info("[helper] 删除辅助元素 %s", entity_id)
        return True

    # ---------- 导出（已创建项，配置 + 状态快照） ---------- #
    async def async_export_items(self, include_secrets: bool = False) -> dict:
        saved = await self._hass.async_add_executor_job(self.load_from_db)
        items = []
        for cfg in saved:
            eid = cfg["entity_id"]
            export_cfg = copy.deepcopy(cfg)
            if str(export_cfg.get("source_type") or "") in NET_SOURCE_TYPES and not include_secrets:
                net = export_cfg.get("network")
                if isinstance(net, dict) and net.get("headers"):
                    net["headers"] = {}
                    net["secrets_omitted"] = True
            item = self._find_inmem_item(eid)
            snapshot: dict = {}
            for ent in (item or {}).get("entities") or []:
                ent_id = getattr(ent, "entity_id", None)
                if not ent_id:
                    continue
                st = self._hass.states.get(ent_id)
                if st is None:
                    continue
                snapshot[ent_id] = {"state": st.state, "attributes": dict(st.attributes)}
            items.append({"config": export_cfg, "state_snapshot": snapshot})
        return {"schema_version": 1, "items": items}

    # ---------- 导入 ---------- #
    async def async_import_items(self, payload: dict | None, mode: str = "skip") -> dict:
        """导入辅助元素 item 列表（配置 + 可选状态快照），自动建实体。

        mode: skip 默认（目标 entity_id 已存在则跳过）；
              overwrite（目标为本集成已创建的辅助元素/虚拟设备则删旧重建，
              其它来源的同名实体不可覆盖，记录冲突）。
        """
        items = (payload or {}).get("items")
        if not isinstance(items, list):
            raise ValueError("payload.items 必须为数组")
        if mode not in ("skip", "overwrite"):
            raise ValueError(f"mode 仅支持 skip/overwrite，收到: {mode!r}")

        result: dict = {"imported": 0, "skipped": 0, "conflicted": 0, "failed": []}
        pending_apply: list[tuple[Any, dict]] = []

        # 运行中的虚拟设备 entity_id（helper 与 virtual 可能撞名）
        running_virtual = {
            d["entity_id"] for d in self._hass.data.get(DOMAIN, {}).get("virtual_devices", [])
        }

        for item in items:
            cfg = ((item or {}).get("config")) or {}
            snap = ((item or {}).get("state_snapshot")) or {}
            if not isinstance(cfg, dict) or not isinstance(snap, dict):
                snap = {}
            src_type = cfg.get("source_type") or ""
            src_eid = cfg.get("source_entity_id") or ""
            eid = cfg.get("entity_id") or _target_entity_id(src_type, src_eid)
            try:
                if not src_type or not src_eid:
                    raise ValueError("缺少 source_type / source_entity_id")
                if HELPER_DOMAIN_MAP.get(src_type) is None:
                    raise ValueError(f"不支持的源类型: {src_type}")

                exists_inmem = self._find_inmem_item(eid) is not None
                if exists_inmem:
                    if mode == "skip":
                        result["skipped"] += 1
                        continue
                    # overwrite：仅可覆盖本集成创建的辅助元素
                    self.delete_helper(eid)
                elif mode == "overwrite" and eid in running_virtual:
                    # 目标是本集成已有虚拟设备 → 可以删旧重建
                    from ..virtual_devices.virtual_devices import VirtualDeviceManager
                    vm = VirtualDeviceManager(self._hass, self._entry_id)
                    vm.delete_device(eid)
                elif mode == "overwrite" and self._hass.states.get(eid) is not None:
                    # 其它来源（真实实体/桥接/别的集成）已占用，不可覆盖
                    result["conflicted"] += 1
                    continue
                elif self._hass.states.get(eid) is not None:
                    # skip 模式下已有任意同名实体都算跳过
                    result["skipped"] += 1
                    continue

                cfg = dict(cfg)
                cfg["entity_id"] = eid
                created = self.create_helper(cfg)
                result["imported"] += 1
                if snap:
                    ent = created.get("entity")
                    if ent is not None and getattr(ent, "entity_id", None) in snap:
                        pending_apply.append((ent, snap[ent.entity_id]))
            except Exception as exc:
                result["failed"].append({"entity_id": eid, "error": _safe_error(exc)})
                _LOGGER.warning("[helper] 导入辅助元素失败 %s: %s", eid, exc)

        if pending_apply:
            self._hass.async_create_task(self._flush_snapshots(pending_apply))
        return result

    async def _flush_snapshots(self, pending_apply: list[tuple[Any, dict]]) -> None:
        """实体注册完成后，把导入的状态快照写回实体并刷到 HA。"""
        for ent, snap in pending_apply:
            ready = False
            for _ in range(50):  # 最多等待约 5 秒
                if getattr(ent, "hass", None) is not None:
                    ready = True
                    break
                await asyncio.sleep(0.1)
            if not ready:
                _LOGGER.warning("[helper] 导入状态超时（实体未注册，跳过状态回填）: %s",
                                getattr(ent, "entity_id", "?"))
                continue
            try:
                _apply_helper_snapshot(ent, snap)
                ent.async_write_ha_state()
            except Exception:
                _LOGGER.warning("[helper] 导入状态写回失败: %s",
                                getattr(ent, "entity_id", "?"), exc_info=True)


# =========================================================================== #
#  扫描 A 机原生 helper → 导出 item                                             #
# =========================================================================== #
async def async_scan_native_helpers(hass: HomeAssistant,
                                    include_binary_sensor: bool = False) -> list[dict]:
    """扫描当前系统中原生辅助元素(helper)实体，返回可导出 item 列表。

    每项: {"config": {...}, "state_snapshot": {target_eid: {state, attributes}}}
    参数从实体 attributes 提取（min/max/step/options/icon/friendly_name 等）。
    """
    domains = list(SCAN_DOMAINS)
    if include_binary_sensor:
        domains.append("binary_sensor")

    items: list[dict] = []
    for state in hass.states.async_all():
        domain = state.domain
        if domain not in domains:
            continue
        attrs = dict(state.attributes or {})
        obj_id = state.entity_id.split(".", 1)[1]
        name = attrs.get("friendly_name") or obj_id
        icon = attrs.get("icon")
        src_eid = state.entity_id
        src_type = domain

        config: dict = {
            "source_type": src_type,
            "source_entity_id": src_eid,
            "device_name": name,
            "icon": icon or None,
        }
        # 各类型专属参数
        if domain in ("input_number", "counter"):
            config["min"] = attrs.get("min")
            config["max"] = attrs.get("max")
            config["step"] = attrs.get("step")
            if domain == "counter":
                # counter 无 min/max 时给宽松默认（number 域要求 min<=max）
                if config["min"] is None:
                    config["min"] = 0
                if config["max"] is None:
                    config["max"] = 999999999
                if config["step"] is None:
                    config["step"] = 1
        elif domain == "input_select":
            options = attrs.get("options")
            config["options"] = options if isinstance(options, list) else (
                [o for o in (options or "").split(",") if str(o).strip()] if options else ["选项1"]
            )
            config["current_option"] = state.state if state.state in config["options"] else None
        elif domain == "input_text":
            config["value"] = state.state if state.state not in ("unknown", "unavailable") else None
        else:
            # input_boolean / input_button / binary_sensor 无需额外参数
            pass

        # number 当前值（input_number/counter）
        if domain in ("input_number", "counter"):
            try:
                config["value"] = float(state.state)
            except (TypeError, ValueError):
                config["value"] = None

        target_eid = _target_entity_id(src_type, src_eid)
        items.append({
            "config": config,
            "state_snapshot": {
                target_eid: {"state": state.state, "attributes": attrs},
            },
        })
    return items


# =========================================================================== #
#  状态快照回填                                                                   #
# =========================================================================== #
def _apply_helper_snapshot(entity: Any, snapshot: dict) -> None:
    """把 {state, attributes} 快照写回辅助元素实体内部字段。"""
    state = snapshot.get("state")

    if isinstance(entity, HelperSwitch):
        entity._attr_is_on = state == "on"
    elif isinstance(entity, HelperBinarySensor):
        entity._attr_is_on = state == "on"
    elif isinstance(entity, HelperNumber):
        try:
            if state is not None:
                entity._attr_native_value = float(state)
        except (TypeError, ValueError) as exc:
            _LOGGER.debug("helper_entities.py:650 忽略异常: %s", exc)
    elif isinstance(entity, HelperSelect):
        if state in (entity._attr_options or []):
            entity._attr_current_option = state
    elif HelperText is not None and isinstance(entity, HelperText):
        if state not in (None, "unknown", "unavailable"):
            entity._attr_native_value = state
    elif isinstance(entity, HelperButton):
        pass  # 无状态
    if getattr(entity, "_net_cfg", None) is not None:
        try:
            entity._net_sync_confirmed()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("helper_entities.py:659 同步确认值忽略异常: %s", exc)
