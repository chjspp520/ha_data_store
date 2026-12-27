"""受监控实体白名单 / 功能实体集合的统一刷新入口（原 core.monitoring 与 __init__ 内实现）。"""
from __future__ import annotations

from ...core.utils.db_util import open_db

import logging

from homeassistant.core import HomeAssistant

from ...const import (
    CATEGORY_ATTRIBUTE,
    CATEGORY_DEVICE,
    COLLECT_MODE_EVENT,
    DOMAIN,
    TABLE_ENTITY_CONFIGS,
    TABLE_VACUUM_CONFIGS,
)

_LOGGER = logging.getLogger(__name__)


def _refresh_monitored_set_sync(db_path: str) -> set[str]:
    """同步查询数据库，返回需要监听 state_changed 的 entity_id 集合。

    只包含用户主动配置且已启用的实体，避免全量监听 HA 所有实体变化。
    """
    import sqlite3
    monitored: set[str] = set()
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        # 1. device 类：entity_id + power_entity
        from ..device.device_ui_config import ensure_device_ui_cols
        ensure_device_ui_cols(conn)
        rows = conn.execute(
            f"SELECT entity_id, power_entity, power_live_entity FROM {TABLE_ENTITY_CONFIGS} "
            f"WHERE enabled = 1 AND category = ?",
            (CATEGORY_DEVICE,),
        ).fetchall()
        for row in rows:
            monitored.add(row["entity_id"])
            if row["power_entity"]:
                monitored.add(row["power_entity"])
            if row["power_live_entity"]:
                monitored.add(row["power_live_entity"])
        # 2. attribute 类 event 模式：entity_id
        rows = conn.execute(
            f"SELECT entity_id FROM {TABLE_ENTITY_CONFIGS} "
            f"WHERE enabled = 1 AND category = ? AND collect_mode = ?",
            (CATEGORY_ATTRIBUTE, COLLECT_MODE_EVENT),
        ).fetchall()
        for row in rows:
            monitored.add(row["entity_id"])
        # 3. vacuum 类：trigger_entity_id
        rows = conn.execute(
            f"SELECT trigger_entity_id FROM {TABLE_VACUUM_CONFIGS} WHERE enabled = 1"
        ).fetchall()
        for row in rows:
            monitored.add(row["trigger_entity_id"])
    finally:
        conn.close()
    # 4. 小爱对话类：entity_id（独立配置表，并入总白名单）
    from ..xiaoai import get_monitored_entities as _xiaoai_get_monitored
    monitored |= _xiaoai_get_monitored(db_path)
    # 5. 打印机类：stats_entity + detail_entity（独立配置表，并入总白名单）
    from ..printer import get_monitored_entities as _printer_get_monitored
    monitored |= _printer_get_monitored(db_path)
    return monitored


async def refresh_monitored(hass: HomeAssistant, db_path: str) -> None:
    """在 executor 中刷新受监控实体白名单及各功能集合，并输出日志。"""
    monitored = await hass.async_add_executor_job(_refresh_monitored_set_sync, db_path)
    hass.data.setdefault(DOMAIN, {})["monitored_entities"] = monitored
    # 状态变化热路径缓存：配置变更（各保存入口都会调 refresh_monitored）后整体刷新
    from ..entity_config.service import _load_all_entity_info
    hass.data[DOMAIN]["entity_info_cache"] = await hass.async_add_executor_job(
        _load_all_entity_info, db_path,
    )

    # 小爱对话实体集合（独立配置表）
    from ..xiaoai import get_monitored_entities as _xiaoai_get_monitored
    hass.data[DOMAIN]["xiaoai_entities"] = await hass.async_add_executor_job(
        _xiaoai_get_monitored, db_path,
    )
    # 打印机实体映射（独立配置表）
    from ..printer import get_printer_entities as _printer_get_entities
    hass.data[DOMAIN]["printer_entities"] = await hass.async_add_executor_job(
        _printer_get_entities, db_path,
    )

    _LOGGER.info("[HDS] 受监控实体白名单已刷新 count=%d entities=%s",
                 len(monitored), sorted(monitored))
    from ...core.utils.logger import get_logger as _lg
    local_logger = _lg()
    if local_logger:
        await hass.async_add_executor_job(
            local_logger.info,
            "[sys] 受监控实体白名单已刷新 count=%d entities=%s",
            len(monitored), sorted(monitored),
        )
