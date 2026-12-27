"""网络 API 源→实体采集：周期性请求外部 API 并把 JSON 响应映射为 HA 实体。"""
from __future__ import annotations

import json
import logging
import sqlite3
import time

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from ...const import DOMAIN, TABLE_API_SOURCE_CONFIGS
from ...core.utils.logger import get_logger
from ...core.utils.time_utils import _get_local_now_str, _get_timezone
from ..attribute.collector import _extract_nested_value, _set_bridge_entity_sync
from ...core.utils.db_util import open_db

_LOGGER = logging.getLogger(__name__)

_SESSION_KEY = "_api_source_session"


def _get_session(hass: HomeAssistant):
    """进程内复用的 HTTP 会话：首次请求时创建，集成卸载时由 async_unload_entry 关闭。

    以前每次请求都新建 ClientSession，等于每次重做 TCP/TLS 握手。
    """
    session = hass.data.setdefault(DOMAIN, {}).get(_SESSION_KEY)
    if session is None or session.closed:
        import aiohttp
        session = aiohttp.ClientSession()
        hass.data[DOMAIN][_SESSION_KEY] = session
    return session


async def _async_api_source_poll(hass: HomeAssistant, db_path: str) -> None:
    """周期性请求外部 API，将 JSON 响应映射为 HA 实体。"""
    import aiohttp

    def _get_configs() -> list[dict]:
        conn = open_db(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(
                f"SELECT * FROM {TABLE_API_SOURCE_CONFIGS} WHERE enabled = 1"
            ).fetchall()]
        finally:
            conn.close()

    cache_ts = hass.data.get(DOMAIN, {}).get("api_source_configs_cache_ts", 0.0)
    configs = hass.data.get(DOMAIN, {}).get("api_source_configs_cache")
    # 配置级缓存：API 增删后立即清空失效；另保留 30s TTL，兜住直接改库等旁路变更
    if configs is None or (time.time() - cache_ts) > 30.0:
        try:
            fresh = await hass.async_add_executor_job(_get_configs)
        except Exception:
            if configs is None:
                return
        else:
            configs = fresh
            hass.data.setdefault(DOMAIN, {})["api_source_configs_cache"] = configs
            hass.data[DOMAIN]["api_source_configs_cache_ts"] = time.time()

    if not configs:
        return

    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)
    now_ts = time.time()

    for cfg in configs:
        cfg_id = cfg["id"]
        interval = max(1, int(cfg.get("poll_interval", 60)))
        last_check = hass.data[DOMAIN].setdefault("last_api_check", {}).get(cfg_id, 0)
        if now_ts - last_check < interval:
            continue

        hass.data[DOMAIN].setdefault("last_api_check", {})[cfg_id] = now_ts

        url = cfg["url"].strip()
        if not url:
            continue
        from ...core.api_base import _safe_outbound_url
        # 出站校验内含同步 DNS 解析（socket.getaddrinfo）：放线程池，
        # 否则 DNS 故障时解析超时会直接卡住整个 HA 的事件循环
        try:
            ok_url, _ = await hass.async_add_executor_job(_safe_outbound_url, url)
        except Exception:  # noqa: BLE001
            ok_url = False
        if not ok_url:
            continue
        safe_log_url = url.split("?", 1)[0]

        method = cfg.get("method", "GET").upper()
        state_field = cfg.get("state_field", "")
        prefix = cfg.get("entity_prefix", "sensor.api_")
        timeout = int(cfg.get("timeout", 15))
        max_retries = int(cfg.get("max_retries", 5))
        headers_raw = cfg.get("headers_json", "")

        headers = {}
        if headers_raw:
            try:
                headers = json.loads(headers_raw)
            except json.JSONDecodeError as exc:
                _LOGGER.debug("__init__.py:4479 忽略异常: %s", exc)

        local_logger = get_logger()

        data = None
        for attempt in range(max_retries):
            try:
                session = _get_session(hass)
                async with session.request(
                    method, url, headers=headers, allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as resp:
                    if resp.status != 200:
                        raise Exception(f"HTTP {resp.status}")
                    data = await resp.json()
                break
            except Exception as exc:
                if local_logger:
                    local_logger.warning(
                        "[apisrc] 请求失败 (第%d次) url=%s: %s", attempt + 1, safe_log_url, exc,
                    )
                if attempt < max_retries - 1:
                    await hass.async_add_executor_job(time.sleep, 1)

        if data is None:
            # 全部重试失败

            def _inc_fail() -> int:
                conn = open_db(db_path, timeout=30)
                try:
                    conn.execute(
                        f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET fail_count = fail_count + 1, "
                        f"  updated_at = ? WHERE id = ?",
                        (dt_str, cfg_id),
                    )
                    conn.commit()
                    row = conn.execute(
                        f"SELECT fail_count FROM {TABLE_API_SOURCE_CONFIGS} WHERE id = ?",
                        (cfg_id,),
                    ).fetchone()
                    return row[0] if row else 0
                finally:
                    conn.close()

            fc = await hass.async_add_executor_job(_inc_fail)
            cfg["fail_count"] = fc
            if local_logger and fc >= 5:
                local_logger.error(
                    "[apisrc] API 连续失败 %d 次，已标记异常 url=%s prefix=%s",
                    fc, safe_log_url, prefix,
                )
            # 更新实体为不可用
            eid = f"{prefix}error"
            hass.states.async_set(eid, "unavailable", attributes={
                "error": f"请求失败 {fc} 次", "url": safe_log_url,
            })
            continue

        # 成功，重置失败计数

        def _reset_fail():
            conn = open_db(db_path, timeout=30)
            try:
                conn.execute(
                    f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET fail_count = 0, "
                    f"  updated_at = ? WHERE id = ?",
                    (dt_str, cfg_id),
                )
                conn.commit()
            finally:
                conn.close()

        await hass.async_add_executor_job(_reset_fail)
        cfg["fail_count"] = 0

        # 创建/获取设备
        device_id = cfg.get("device_id", "")
        device_registry = dr.async_get(hass)
        entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
        ident = (DOMAIN, f"api_src_{cfg_id}")
        if not device_id:
            device = device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={ident},
                name=cfg.get("name") or f"API源: {url[:50]}",
                manufacturer="HA数据统一存储系统",
                model="网络 API 源",
            )
            device_id = device.id

            def _save_api_device_id():
                conn = open_db(db_path, timeout=30)
                try:
                    conn.execute(
                        f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET device_id = ? WHERE id = ?",
                        (device_id, cfg_id),
                    )
                    conn.commit()
                finally:
                    conn.close()

            await hass.async_add_executor_job(_save_api_device_id)
            cfg["device_id"] = device_id
        else:
            device = device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={ident},
            )
            if device.id != device_id:
                # 数据库中持久化的 device_id 已失效（设备被删除/重建）→ 回写新 id
                device_id = device.id

                def _save_api_device_id():
                    conn = open_db(db_path, timeout=30)
                    try:
                        conn.execute(
                            f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET device_id = ? WHERE id = ?",
                            (device_id, cfg_id),
                        )
                        conn.commit()
                    finally:
                        conn.close()

                await hass.async_add_executor_job(_save_api_device_id)
                cfg["device_id"] = device_id

        # 创建实体
        if isinstance(data, list):
            eid = prefix.rstrip("_")
            wrapped = {"data": data}
            if state_field and len(data) > 0 and isinstance(data[0], dict):
                state_val = str(_extract_nested_value(data[0], state_field))
            else:
                state_val = str(len(data))
            _set_bridge_entity_sync(
                hass, eid, state_val, wrapped, device_id,
                f"api_src_{cfg_id}",
            )
        elif isinstance(data, dict):
            eid = prefix.rstrip("_")
            state_val = str(_extract_nested_value(data, state_field)) if state_field else ""
            _set_bridge_entity_sync(
                hass, eid, state_val, data, device_id,
                f"api_src_{cfg_id}",
            )

        if local_logger:
            local_logger.info("[apisrc] API 已刷新 url=%s prefix=%s", safe_log_url, prefix)
