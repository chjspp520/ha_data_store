"""事件存储独立 HTTP 视图。

路由：
  GET/POST/DELETE /api/ha_data_store/event_store/configs   配置管理
  GET             /api/ha_data_store/event_store/attrs     取实体当前属性清单（供点选路径）
  GET             /api/ha_data_store/event_store/periods   有数据的年/月/日
  GET             /api/ha_data_store/event_store/events    多实体+时间段明细
  GET             /api/ha_data_store/event_store/summary   通用汇总
"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import json
import sqlite3
from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView
from ...core.utils.db_util import open_db as _open_db
from ...core.utils.logger import get_logger as _log_local
from . import store


def _err(msg: str, status: int = 400) -> web.Response:
    return web.json_response(
        {"success": False, "error": msg}, status=status,
        dumps=lambda obj: json.dumps(obj, ensure_ascii=False),
    )


class EventStoreConfigsView(_BaseDBView):
    url = "/api/ha_data_store/event_store/configs"
    perm_group = "db_edit"
    name = "api:ha_data_store:event_store:configs"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        def _load():
            conn = _connect_ro(self._db_path, timeout=30)
            try:
                return store.list_configs(conn)
            finally:
                conn.close()
        items = await self._exec_in_executor(hass, _load)
        return self.json({"success": True, "items": items})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return _err("请求体不是合法 JSON")
        if not isinstance(body, dict):
            return _err("请求体必须是对象")
        from ... import _get_local_now_str, _get_timezone
        now = _get_local_now_str(_get_timezone(hass))
        def _save():
            conn = _open_db(self._db_path, timeout=30)
            try:
                return store.save_config(conn, body, now)
            finally:
                conn.close()
        try:
            res = await self._exec_in_executor(hass, _save)
        except ValueError as exc:
            return _err(str(exc))
        _lg = _log_local()
        if _lg:
            _lg.info("[event_store] POST 保存配置 entity_id=%s name=%s enabled=%s",
                     str(body.get("entity_id") or "").strip(),
                     str(body.get("name") or "").strip(),
                     1 if body.get("enabled", 1) else 0)
        from .entities import async_reload
        await async_reload(hass, self._db_path)
        return self.json(res)

    async def delete(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        eid = str(request.query.get("entity_id") or "").strip()
        if not eid:
            return _err("缺少 entity_id")
        def _del():
            conn = _open_db(self._db_path, timeout=30)
            try:
                store.delete_config(conn, eid)
            finally:
                conn.close()
        await self._exec_in_executor(hass, _del)
        _lg = _log_local()
        if _lg:
            _lg.info("[event_store] DELETE 删除配置 entity_id=%s", eid)
        from .entities import async_reload
        await async_reload(hass, self._db_path)
        return self.json({"success": True})


class EventStoreAttrsView(_BaseDBView):
    url = "/api/ha_data_store/event_store/attrs"
    perm_group = "db_viewer"
    name = "api:ha_data_store:event_store:attrs"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        eid = str(request.query.get("entity_id") or "").strip()
        st = hass.states.get(eid) if eid else None
        if st is None:
            return self.json({"success": True, "entity_id": eid, "state": "",
                              "attributes": {}, "paths": ["$state"]})
        attrs = dict(st.attributes or {})
        paths = ["$state"] + sorted(attrs.keys())
        return self.json({"success": True, "entity_id": eid, "state": str(st.state),
                          "attributes": attrs, "paths": paths})


class _EventQueryBase(_BaseDBView):
    """三类查询共享的参数解析与 executor 调度。"""

    def _params(self, request: web.Request) -> dict:
        return {k: v for k, v in request.query.items() if k != "key"}

    async def _run(self, request: web.Request, fn) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        params = self._params(request)
        def _query():
            conn = _connect_ro(self._db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                return fn(conn, params)
            finally:
                conn.close()
        try:
            result = await self._exec_in_executor(hass, _query)
        except Exception as exc:
            return _err(str(exc), 500)
        return self.json(result)


class EventStorePeriodsView(_EventQueryBase):
    url = "/api/ha_data_store/event_store/periods"
    perm_group = "api_data"
    perm_group = "api_data"
    name = "api:ha_data_store:event_store:periods"

    async def get(self, request: web.Request) -> web.Response:
        return await self._run(request, store.query_periods)


class EventStoreEventsView(_EventQueryBase):
    url = "/api/ha_data_store/event_store/events"
    perm_group = "api_data"
    perm_group = "api_data"
    name = "api:ha_data_store:event_store:events"

    async def get(self, request: web.Request) -> web.Response:
        return await self._run(request, store.query_events)


class EventStoreSummaryView(_EventQueryBase):
    url = "/api/ha_data_store/event_store/summary"
    perm_group = "api_data"
    perm_group = "api_data"
    name = "api:ha_data_store:event_store:summary"

    async def get(self, request: web.Request) -> web.Response:
        return await self._run(request, store.query_summary)


def register_views(hass: HomeAssistant, db_path: str) -> None:
    for cls in (
        EventStoreConfigsView, EventStoreAttrsView,
        EventStorePeriodsView, EventStoreEventsView, EventStoreSummaryView,
    ):
        hass.http.register_view(cls(db_path))
