"""近期使用设备 HTTP 视图：排除项配置与实体唯一值列表。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import logging
import sqlite3

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DOMAIN, TABLE_DEVICE_HISTORY
from ...core.api_base import _BaseDBView
from ...core.utils.logger import get_logger as _log_local
from .recent_devices import get_exclude_entities, set_exclude_entities

_LOGGER = logging.getLogger(__name__)


class RecentExcludeView(_BaseDBView):
    """「近期使用设备」排除项配置（被排除的 entity_id 不进入 all 节点与 device_last_used）。

    GET  /api/ha_data_store/recent/exclude
      → {success, count, exclude: ["light.a", ...]}
    POST /api/ha_data_store/recent/exclude
      Body: {"exclude": ["light.a", "switch.b"]} 或 {"text": "light.a,switch.b\\nlight.c"}
      → 去重去空后保存，返回保存后的列表（并立即刷新「近期使用设备」传感器）
    """

    url = "/api/ha_data_store/recent/exclude"

    perm_group = "db_edit"
    name = "api:ha_data_store:recent_exclude"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        items = await self._exec_in_executor(hass, get_exclude_entities, db_path)
        return self.json({"success": True, "count": len(items), "exclude": items})

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        raw = body.get("exclude")
        if raw is None:
            raw = body.get("text") or ""
        if isinstance(raw, str):
            raw = raw.replace("，", ",").replace("\n", ",").split(",")
        if not isinstance(raw, (list, tuple)):
            return self.json(
                {"success": False, "error": "exclude 需为数组，或逗号/换行分隔的文本"},
                status_code=400,
            )
        items = await self._exec_in_executor(hass, set_exclude_entities, db_path, list(raw))

        # 保存后立即刷新传感器（失败不影响保存结果）
        try:
            sensor = hass.data.get(DOMAIN, {}).get("user_actions_sensor")
            if sensor is not None:
                await sensor._async_refresh()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[recent] 排除项保存后刷新传感器失败: %s", exc)

        _lg = _log_local()
        if _lg:
            _lg.info("[recent] POST 保存排除项 count=%d", len(items))
        return self.json({"success": True, "count": len(items), "exclude": items})


class RecentEntitiesView(_BaseDBView):
    """近期使用设备：device_history 内实体唯一值（供 db_viewer 选择排除项用）。

    GET /api/ha_data_store/recent/entities
      → {success, count, rows: [{entity_id, name, room}]}
    """

    url = "/api/ha_data_store/recent/entities"

    perm_group = "db_viewer"
    name = "api:ha_data_store:recent_entities"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp

        def _load() -> list[dict]:
            conn = _connect_ro(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                try:
                    rows = conn.execute(
                        f"SELECT entity_id, MAX(name) AS name, MAX(room) AS room "
                        f"FROM {TABLE_DEVICE_HISTORY} GROUP BY entity_id ORDER BY entity_id"
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = conn.execute(
                        f"SELECT entity_id, MAX(name) AS name, '' AS room "
                        f"FROM {TABLE_DEVICE_HISTORY} GROUP BY entity_id ORDER BY entity_id"
                    ).fetchall()
                return [
                    {"entity_id": r["entity_id"] or "", "name": r["name"] or "", "room": r["room"] or ""}
                    for r in rows
                ]
            finally:
                conn.close()

        rows = await self._exec_in_executor(hass, _load)
        return self.json({"success": True, "count": len(rows), "rows": rows})
