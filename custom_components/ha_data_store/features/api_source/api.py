"""网络 API 源→实体 HTTP 视图：API 源配置管理。"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import timedelta

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DEFAULT_TIMEZONE, DOMAIN, TABLE_API_SOURCE_CONFIGS
from ...core.api_base import _BaseDBView, _get_local_iso, _safe_error, _safe_outbound_url

_LOGGER = logging.getLogger(__name__)


class ApiSourceConfigView(_BaseDBView):
    """网络 API 源配置管理。"""

    url = "/api/ha_data_store/api_source"

    perm_group = "db_edit"
    name = "api:ha_data_store:api_source"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path

        def _query() -> list[dict]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                return [dict(row) for row in conn.execute(
                    f"SELECT * FROM {TABLE_API_SOURCE_CONFIGS} ORDER BY id"
                ).fetchall()]
            finally:
                conn.close()

        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        data = await self._exec_in_executor(hass, _query)
        return self.json({"success": True, "data": data})

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        tz = hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)
        now = _get_local_iso(tz)

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        url = body.get("url", "").strip()
        if not url:
            return self.json({"success": False, "error": "url 不能为空"}, status_code=400)
        ok_url, err_url = await self._exec_in_executor(hass, _safe_outbound_url, url)
        if not ok_url:
            return self.json({"success": False, "error": err_url}, status_code=400)

        name = body.get("name", "").strip()
        method = body.get("method", "GET").strip().upper()
        if method not in ("GET", "POST", "PUT", "PATCH"):
            return self.json({"success": False, "error": "不支持的请求方法"}, status_code=400)
        state_field = body.get("state_field", "").strip()
        entity_prefix = body.get("entity_prefix", "").strip() or "sensor.api_"
        try:
            poll_interval = max(10, min(86400, int(body.get("poll_interval", 60))))
            timeout = max(1, min(30, int(body.get("timeout", 15))))
            max_retries = max(1, min(3, int(body.get("max_retries", 5))))
        except (TypeError, ValueError):
            return self.json({"success": False, "error": "轮询参数必须是整数"}, status_code=400)
        headers_raw = body.get("headers_json", "").strip()

        if headers_raw:
            try:
                json.loads(headers_raw)
            except json.JSONDecodeError:
                return self.json({"success": False, "error": "请求头不是合法的 JSON"}, status_code=400)

        def _upsert():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"INSERT INTO {TABLE_API_SOURCE_CONFIGS} "
                    f"(name, url, method, state_field, entity_prefix, poll_interval, timeout, max_retries, headers_json, enabled, created_at, updated_at) "
                    f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                    (name, url, method, state_field, entity_prefix, poll_interval, timeout, max_retries, headers_raw, now, now),
                )
                conn.commit()
            finally:
                conn.close()

        await self._exec_in_executor(hass, _upsert)
        hass.data.get(DOMAIN, {}).pop("api_source_configs_cache", None)
        return self.json({"success": True, "message": f"API 源已添加: {url}"})

    async def delete(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        sid = request.query.get("id", "").strip()
        if not sid:
            return self.json({"success": False, "error": "缺少 id"}, status_code=400)

        def _del() -> str:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                row = conn.execute(
                    f"SELECT device_id FROM {TABLE_API_SOURCE_CONFIGS} WHERE id = ?",
                    (sid,),
                ).fetchone()
                device_id = row[0] if row else ""
                conn.execute(f"DELETE FROM {TABLE_API_SOURCE_CONFIGS} WHERE id = ?", (sid,))
                conn.commit()
                return device_id
            finally:
                conn.close()

        device_id = await self._exec_in_executor(hass, _del)
        hass.data.get(DOMAIN, {}).pop("api_source_configs_cache", None)
        if device_id:
            # 清理该设备下所有残留在 entity_registry 中的实体
            from homeassistant.helpers import entity_registry as er2
            er2_inst = er2.async_get(hass)
            remove_ids = [
                eid for eid, entry in er2_inst.entities.items()
                if entry.device_id == device_id and entry.platform == DOMAIN
            ]
            for eid in remove_ids:
                er2_inst.async_remove(eid)
                hass.states.async_remove(eid)
            from homeassistant.helpers import device_registry as dr2
            dr2_inst = dr2.async_get(hass)
            dr2_inst.async_remove_device(device_id)
            _LOGGER.warning("[HDS] API源删除清理 devices=%s entities=%d", device_id, len(remove_ids))
        return self.json({"success": True, "message": f"API 源已删除: {sid}"})
