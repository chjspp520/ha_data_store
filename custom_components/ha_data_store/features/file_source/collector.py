"""JSON 文件源→实体采集：定时检查已配置文件的 mtime 并同步实体。"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from ...const import DOMAIN, TABLE_FILE_SOURCE_CONFIGS
from ...core.utils.logger import get_logger
from ...core.utils.time_utils import _get_local_now_str, _get_timezone
from ...core.utils.entity_bridge import _extract_nested_value, _set_bridge_entity_sync
from ...core.utils.db_util import open_db

_LOGGER = logging.getLogger(__name__)

# 所有 JSON 文件源实体共用一个 HA 设备（同类聚合，不为每个文件源单独建一个设备）
FILE_SOURCE_DEVICE_IDENT = "file_source_group"
FILE_SOURCE_DEVICE_NAME = "json文件→实体"
FILE_SOURCE_DEVICE_MODEL = "JSON 文件源"
FILE_SOURCE_DEFAULT_ICON = "mdi:file-code"


def ensure_file_source_device(hass: HomeAssistant) -> str:
    """获取/创建 json 文件→实体的共享设备，返回 device_id。"""
    device_registry = dr.async_get(hass)
    entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
    ident = (DOMAIN, FILE_SOURCE_DEVICE_IDENT)
    device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={ident},
        name=FILE_SOURCE_DEVICE_NAME,
        manufacturer="HA数据统一存储系统",
        model=FILE_SOURCE_DEVICE_MODEL,
    )
    if device.name != FILE_SOURCE_DEVICE_NAME:
        try:
            device_registry.async_update_device(device.id, name=FILE_SOURCE_DEVICE_NAME)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[filesrc] 更新共享设备名称失败: %s", exc)
    return device.id


def _remove_legacy_file_device(hass: HomeAssistant, cfg_id, shared_device_id: str) -> None:
    """清理旧版「每个文件源一个设备」遗留的设备（标识符 file_src_<id>）。"""
    try:
        device_registry = dr.async_get(hass)
        legacy_ident = (DOMAIN, f"file_src_{cfg_id}")
        get_by_ident = getattr(device_registry, "async_get_device_by_identifier", None)
        if get_by_ident is not None:
            legacy = get_by_ident(legacy_ident)
        else:
            legacy = device_registry.async_get_device(identifiers={legacy_ident})
        if legacy is not None and legacy.id != shared_device_id:
            device_registry.async_remove_device(legacy.id)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[filesrc] 清理旧设备失败 id=%s: %s", cfg_id, exc)


def _sync_file_entity_identity(hass: HomeAssistant, cfg_id, desired_eid: str,
                               entity_name: str, device_id: str, icon: str = "",
                               unit: str = "") -> None:
    """同步文件源实体的注册表标识：设备归属、实体 ID、显示名称、图标、单位。"""
    try:
        er_inst = er.async_get(hass)
        uid = f"file_src_{cfg_id}"
        existing_eid = er_inst.async_get_entity_id("sensor", DOMAIN, uid)
        if not existing_eid:
            return
        entry_obj = er_inst.async_get(existing_eid)
        if entry_obj is None:
            return
        icon_val = icon or None
        unit_val = unit or None
        updates = {}
        if desired_eid and entry_obj.entity_id != desired_eid:
            updates["new_entity_id"] = desired_eid
        if entity_name and entry_obj.name != entity_name:
            updates["name"] = entity_name
        if device_id and entry_obj.device_id != device_id:
            updates["device_id"] = device_id
        if entry_obj.icon != icon_val:
            updates["icon"] = icon_val
        if entry_obj.unit_of_measurement != unit_val:
            updates["unit_of_measurement"] = unit_val
        entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
        if entry_id and entry_obj.config_entry_id != entry_id:
            updates["config_entry_id"] = entry_id
        if not updates:
            return
        try:
            er_inst.async_update_entity(existing_eid, **updates)
        except Exception:
            fallback = {k: v for k, v in updates.items()
                        if k in ("name", "device_id", "icon", "unit_of_measurement", "config_entry_id")}
            if fallback:
                try:
                    er_inst.async_update_entity(existing_eid, **fallback)
                except Exception:
                    pass
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[filesrc] 同步实体标识失败 id=%s: %s", cfg_id, exc)


def resolve_file_source_entity_id(cfg: dict, safe_name: str) -> str:
    """解析文件源实体 ID。

    配置的 entity_prefix 现在按「实体 ID」语义使用（如 sensor.file_gas 直接生成该 ID）；
    兼容旧版前缀写法：以 `_` 或 `.` 结尾时拼接文件名（如 sensor.file_ + gas → sensor.file_gas）；
    留空按 sensor.file_<文件名> 自动生成。
    """
    raw = str(cfg.get("entity_prefix") or "").strip()
    if not raw:
        obj = f"file_{safe_name}" if safe_name else "file"
        return f"sensor.{obj}"
    if "." not in raw:
        raw = "sensor." + raw
    _domain, _, obj = raw.partition(".")
    obj = obj.strip()
    if obj.endswith("_") or obj.endswith("."):
        base = obj.rstrip("._")
        obj = f"{base}_{safe_name}" if (base and safe_name) else (base or safe_name)
    obj = obj.strip("._")
    if not obj:
        obj = f"file_{safe_name}" if safe_name else "file"
    return f"sensor.{obj}"


def _file_state_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (list, dict)):
        return str(len(value))
    return str(value)


def _count_of(value) -> int:
    if isinstance(value, (list, dict, str)):
        return len(value)
    return 0 if value is None else 1


def build_file_source_state(data, state_field: str = "") -> str:
    """按状态字段把 JSON 抽取为实体 state。

    支持 `$json`（完整 JSON）、`$count`（数据条数：顶层列表 / data 列表或对象 / 对象字段数）、
    `<path>.$count`（某字段条数）、带列表下标的点号路径（如 data.0.title；
    顶层列表可省略下标直接从首元素取）。留空时：列表取条数，对象保持空字符串（兼容旧行为）。
    """
    field = str(state_field or "").strip()
    if field == "$json":
        try:
            return json.dumps(data, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(data)
    if field == "$count":
        if isinstance(data, list):
            return str(len(data))
        if isinstance(data, dict):
            if "data" in data:
                inner = data.get("data")
                if isinstance(inner, (list, dict, str)):
                    return str(len(inner))
            return str(len(data))
        return "1" if data is not None else "0"
    if field.endswith(".$count"):
        base = field[: -len(".$count")]
        target = data
        if base:
            target = _extract_nested_value(data, base)
            if target is None and isinstance(data, list) and data and isinstance(data[0], dict):
                target = _extract_nested_value(data[0], base)
        return str(_count_of(target))
    if isinstance(data, list):
        if field and data:
            probe = data[0] if isinstance(data[0], dict) else None
            if probe is not None:
                extracted = _extract_nested_value(probe, field)
                if extracted is not None and extracted != "":
                    return _file_state_text(extracted)
            extracted = _extract_nested_value(data, field)
            if extracted is not None and extracted != "":
                return _file_state_text(extracted)
        return str(len(data))
    if isinstance(data, dict):
        if field:
            extracted = _extract_nested_value(data, field)
            if extracted is not None and extracted != "":
                return _file_state_text(extracted)
        return ""
    return "" if data is None else _file_state_text(data)


async def _async_file_source_poll(hass: HomeAssistant, db_path: str) -> None:
    """每 5 秒检查已配置文件源 mtime，变化时重新加载并更新实体。"""
    def _get_configs() -> list[dict]:
        conn = open_db(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(
                f"SELECT * FROM {TABLE_FILE_SOURCE_CONFIGS} WHERE enabled = 1"
            ).fetchall()]
        finally:
            conn.close()

    cache_ts = hass.data.get(DOMAIN, {}).get("file_source_configs_cache_ts", 0.0)
    configs = hass.data.get(DOMAIN, {}).get("file_source_configs_cache")
    # 配置级缓存：API 增删后立即清空失效；另保留 30s TTL，兜住直接改库等旁路变更
    if configs is None or (time.time() - cache_ts) > 30.0:
        try:
            fresh = await hass.async_add_executor_job(_get_configs)
        except Exception:
            if configs is None:
                return
        else:
            configs = fresh
            hass.data.setdefault(DOMAIN, {})["file_source_configs_cache"] = configs
            hass.data[DOMAIN]["file_source_configs_cache_ts"] = time.time()

    if not configs:
        return

    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)
    now_ts = time.time()

    for cfg in configs:
        cfg_id = cfg["id"]
        interval = max(1, int(cfg.get("poll_interval", 10)))
        last_check = hass.data[DOMAIN].setdefault("last_file_check", {}).get(cfg_id, 0)
        if now_ts - last_check < interval:
            continue

        hass.data[DOMAIN].setdefault("last_file_check", {})[cfg_id] = now_ts

        file_path = cfg["file_path"]
        from ...core.security import paths as _sec_paths
        try:
            file_path, _ = _sec_paths.resolve_config_file(
                hass.config.config_dir, file_path, must_exist=True)
        except _sec_paths.PathDenied:
            continue
        prefix = cfg.get("entity_prefix", "sensor.file_")
        state_field = cfg.get("state_field", "")
        last_mtime = cfg.get("last_mtime") or 0

        # 共享设备「json文件→实体」：所有文件源实体统一挂在该设备下（先于 mtime 检查，
        # 保证旧版单源设备迁移、实体改名/改名即使文件未变化也能完成）
        device_id = ensure_file_source_device(hass)
        if cfg.get("device_id") != device_id:
            def _save_device_id():
                conn = open_db(db_path, timeout=30)
                try:
                    conn.execute(
                        f"UPDATE {TABLE_FILE_SOURCE_CONFIGS} SET device_id = ? WHERE id = ?",
                        (device_id, cfg_id),
                    )
                    conn.commit()
                finally:
                    conn.close()

            try:
                await hass.async_add_executor_job(_save_device_id)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("[filesrc] 保存 device_id 失败 id=%s: %s", cfg_id, exc)
            cfg["device_id"] = device_id

        file_name = os.path.splitext(os.path.basename(file_path))[0]
        safe_name = file_name.replace(".", "_").replace(" ", "_")
        eid = resolve_file_source_entity_id(cfg, safe_name)
        entity_name = str(cfg.get("name") or "").strip() or f"文件源: {os.path.basename(file_path)}"
        icon = str(cfg.get("icon") or "").strip() or FILE_SOURCE_DEFAULT_ICON
        unit = str(cfg.get("unit") or "").strip()

        # 迁移/改名：同步实体注册表标识（设备归属、实体 ID、显示名称、图标、单位）并清理旧单源设备
        _sync_file_entity_identity(hass, cfg_id, eid, entity_name, device_id, icon, unit)
        _remove_legacy_file_device(hass, cfg_id, device_id)

        def _check_and_load() -> bool:
            conn = open_db(db_path, timeout=30)
            try:
                try:
                    mtime = os.path.getmtime(file_path)
                except OSError:
                    return False

                if mtime <= last_mtime:
                    return False

                with open(file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)

                # 更新 mtime
                conn.execute(
                    f"UPDATE {TABLE_FILE_SOURCE_CONFIGS} SET last_mtime = ? WHERE id = ?",
                    (mtime, cfg_id),
                )
                conn.commit()
                cfg["last_mtime"] = mtime
                return True
            except Exception:
                return False
            finally:
                conn.close()

        changed = await hass.async_add_executor_job(_check_and_load)
        if not changed:
            continue

        # 读取最新 JSON（不在 executor 里读，避免重复）
        def _load_data():
            with open(file_path, "r", encoding="utf-8") as f:
                return json.load(f)

        try:
            data = await hass.async_add_executor_job(_load_data)
        except Exception:
            continue

        if isinstance(data, list):
            wrapped = {"data": data, "friendly_name": entity_name, "icon": icon}
            if unit:
                wrapped["unit_of_measurement"] = unit
            state_val = build_file_source_state(data, state_field)
            _set_bridge_entity_sync(
                hass, eid, state_val, wrapped, device_id,
                f"file_src_{cfg_id}",
            )
        elif isinstance(data, dict):
            attrs = dict(data)
            if entity_name and not attrs.get("friendly_name"):
                attrs["friendly_name"] = entity_name
            attrs["icon"] = icon
            if unit:
                attrs["unit_of_measurement"] = unit
            state_val = build_file_source_state(data, state_field)
            _set_bridge_entity_sync(
                hass, eid, state_val, attrs, device_id,
                f"file_src_{cfg_id}",
            )

        # 新建实体后补写注册表标识（已有实体前面已同步过）
        _sync_file_entity_identity(hass, cfg_id, eid, entity_name, device_id, icon, unit)

        local_logger = get_logger()
        if local_logger:
            local_logger.info("[filesrc] 文件源已刷新 file=%s prefix=%s", file_path, prefix)
