"""实体→JSON 文件采集：把实体状态与属性导出为 JSON 文件。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import json
import logging
import os
import re
import sqlite3
from datetime import timedelta

from homeassistant.core import HomeAssistant

from ...const import DOMAIN, TABLE_EXPORT_CONFIGS
from ...core.utils.logger import get_logger
from ...core.utils.time_utils import _get_timezone
from ..entity_config.service import _get_entity_info

_LOGGER = logging.getLogger(__name__)


def _load_export_configs(db_path: str) -> dict[str, dict]:
    """一次读取全部启用的导出配置 → {entity_id: cfg}，供状态热路径内存缓存。"""
    conn = _connect_ro(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"SELECT * FROM {TABLE_EXPORT_CONFIGS} WHERE enabled = 1"
        ).fetchall()
        return {str(r["entity_id"]): dict(r) for r in rows if r["entity_id"]}
    finally:
        conn.close()


async def _async_export_entity(hass: HomeAssistant, db_path: str, entity_id: str,
                                new_state) -> None:
    """将实体状态 + 属性导出为 JSON 文件到 config/storage/export_entities/。"""
    info_cache = hass.data.get(DOMAIN, {}).get("entity_info_cache")
    if isinstance(info_cache, dict):
        info = info_cache.get(entity_id)
    else:
        try:
            info = await hass.async_add_executor_job(_get_entity_info, db_path, entity_id)
        except Exception:
            return

    if not info or not info["enabled"]:
        return

    # 导出配置走内存缓存（API 增删时清空立即生效），未配置导出的实体直接返回、不查库
    cfg_cache = hass.data.get(DOMAIN, {}).get("export_config_cache")
    if cfg_cache is None:
        try:
            cfg_cache = await hass.async_add_executor_job(_load_export_configs, db_path)
        except Exception:
            return
        hass.data.setdefault(DOMAIN, {})["export_config_cache"] = cfg_cache
    export_cfg = cfg_cache.get(entity_id) if isinstance(cfg_cache, dict) else None
    if not export_cfg:
        return

    export_dir = os.path.abspath(os.path.join(hass.config.config_dir, "storage", "export_entities"))
    file_name = os.path.basename(str(
        export_cfg.get("file_name", "") or f"{entity_id.replace('.', '_')}.json"
    ).replace("\\", "/"))
    if not re.fullmatch(r"[A-Za-z0-9_\-]+\.json", file_name):
        return
    from ...core.security import paths as _sec_paths
    try:
        file_path = await hass.async_add_executor_job(
            _sec_paths.ensure_write_path, export_dir, file_name)
    except Exception:  # noqa: BLE001 - 不安全的导出路径/写盘冲突直接放弃本次导出
        return

    tz = _get_timezone(hass)
    last_updated = ""
    if new_state.last_updated:
        last_updated = (new_state.last_updated + timedelta(hours=tz)).isoformat()

    export_data = {
        "entity_id": entity_id,
        "state": new_state.state,
        "attributes": dict(new_state.attributes),
        "last_updated": last_updated,
    }

    def _write_json() -> None:
        os.makedirs(export_dir, exist_ok=True)
        tmp_path = file_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(export_data, f, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp_path, file_path)

    await hass.async_add_executor_job(_write_json)

    local_logger = get_logger()
    if local_logger:
        local_logger.debug("[export] 实体已导出 entity_id=%s file=%s", entity_id, file_name)
