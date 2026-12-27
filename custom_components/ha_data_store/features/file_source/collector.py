"""JSON 文件源→实体采集：定时检查已配置文件的 mtime 并同步实体。"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from ...const import DOMAIN, TABLE_FILE_SOURCE_CONFIGS
from ...core.utils.logger import get_logger
from ...core.utils.time_utils import _get_local_now_str, _get_timezone
from ..attribute.collector import _extract_nested_value, _set_bridge_entity_sync
from ...core.utils.db_util import open_db

_LOGGER = logging.getLogger(__name__)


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

        # 创建/获取设备
        device_id = cfg.get("device_id", "")
        device_registry = dr.async_get(hass)
        entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
        ident = (DOMAIN, f"file_src_{cfg_id}")
        if not device_id:
            device = device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={ident},
                name=cfg.get("name") or f"文件源: {os.path.basename(file_path)}",
                manufacturer="HA数据统一存储系统",
                model="JSON 文件源",
            )
            device_id = device.id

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

            await hass.async_add_executor_job(_save_device_id)
            cfg["device_id"] = device_id
        else:
            device = device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={ident},
            )
            if device.id != device_id:
                # 数据库中持久化的 device_id 已失效（设备被删除/重建，registry 重新分配了 id）
                # → 用新 id 回写数据库，避免后续 _set_bridge_entity_sync 引用不存在的设备
                device_id = device.id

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

                await hass.async_add_executor_job(_save_device_id)
                cfg["device_id"] = device_id

        file_name = os.path.splitext(os.path.basename(file_path))[0]
        safe_name = file_name.replace(".", "_").replace(" ", "_")

        if isinstance(data, list):
            eid = f"{prefix}{safe_name}"
            wrapped = {"data": data}
            if state_field and len(data) > 0 and isinstance(data[0], dict):
                state_val = str(_extract_nested_value(data[0], state_field))
            else:
                state_val = str(len(data))
            _set_bridge_entity_sync(
                hass, eid, state_val, wrapped, device_id,
                f"file_src_{cfg_id}",
            )
        elif isinstance(data, dict):
            eid = f"{prefix}{safe_name}"
            state_val = str(_extract_nested_value(data, state_field)) if state_field else ""
            _set_bridge_entity_sync(
                hass, eid, state_val, data, device_id,
                f"file_src_{cfg_id}",
            )

        local_logger = get_logger()
        if local_logger:
            local_logger.info("[filesrc] 文件源已刷新 file=%s prefix=%s", file_path, prefix)
