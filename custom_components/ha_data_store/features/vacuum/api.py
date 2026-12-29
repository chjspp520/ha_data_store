"""扫地机器人 HTTP 视图：类型定义与实例配置管理。"""
from __future__ import annotations

import json
import logging
import sqlite3

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DEFAULT_TIMEZONE, TABLE_VACUUM_CONFIGS, TABLE_VACUUM_TYPE_DEFS
from ...core.api_base import _BaseDBView, _get_local_iso, _safe_error
from ...core.utils.logger import get_logger as _log_local
from ..monitoring import refresh_monitored as _refresh_monitored

_LOGGER = logging.getLogger(__name__)


class VacuumTypeDefsView(_BaseDBView):
    """扫地机器人类型定义管理（CRUD）。"""

    url = "/api/ha_data_store/vacuum_types"

    perm_group = "db_viewer"
    name = "api:ha_data_store:vacuum_types"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp

        def _query():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                rows = [dict(r) for r in conn.execute(
                    f"SELECT * FROM {TABLE_VACUUM_TYPE_DEFS} ORDER BY type_name"
                ).fetchall()]
                for row in rows:
                    fm = row.get("field_mapping", "{}")
                    if isinstance(fm, str):
                        try:
                            row["field_mapping"] = json.loads(fm)
                        except Exception:
                            row["field_mapping"] = {}
                return rows
            finally:
                conn.close()

        try:
            data = await self._exec_in_executor(hass, _query)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        type_name = body.get("type_name", "").strip()
        if not type_name:
            return self.json({"success": False, "error": "type_name 不能为空"}, status_code=400)

        position_path = body.get("position_path", "vacuum_position").strip()
        working_states = body.get("working_states", "cleaning").strip()
        field_mapping = json.dumps(body.get("field_mapping", {}), ensure_ascii=False)
        now = _get_local_iso(DEFAULT_TIMEZONE)

        def _upsert():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"""
                    INSERT INTO {TABLE_VACUUM_TYPE_DEFS}
                        (type_name, position_path, working_states, field_mapping, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(type_name) DO UPDATE SET
                        position_path = excluded.position_path,
                        working_states = excluded.working_states,
                        field_mapping = excluded.field_mapping,
                        updated_at = excluded.updated_at
                    """,
                    (type_name, position_path, working_states, field_mapping, now, now),
                )
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _upsert)
            _lg = _log_local()
            if _lg:
                _lg.info("[vacuum] POST 保存类型 type_name=%s position_path=%s",
                         type_name, position_path)
            return self.json({"success": True, "message": f"类型 {type_name} 配置已保存"})
        except Exception as exc:
            _LOGGER.exception("保存真空类型定义失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        type_name = request.query.get("type_name", "").strip()
        if not type_name:
            return self.json({"success": False, "error": "缺少 type_name 参数"}, status_code=400)

        def _delete():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"DELETE FROM {TABLE_VACUUM_TYPE_DEFS} WHERE type_name = ?",
                    (type_name,),
                )
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _delete)
            _lg = _log_local()
            if _lg:
                _lg.info("[vacuum] DELETE 删除类型 type_name=%s", type_name)
            return self.json({"success": True, "message": f"类型 {type_name} 已删除"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class VacuumConfigsView(_BaseDBView):
    """扫地机器人实例配置管理（CRUD）。"""

    url = "/api/ha_data_store/vacuum_configs"

    perm_group = "db_edit"
    name = "api:ha_data_store:vacuum_configs"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp

        def _query():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                rows = [dict(r) for r in conn.execute(
                    f"SELECT vc.*, vtd.working_states, vtd.position_path "
                    f"FROM {TABLE_VACUUM_CONFIGS} vc "
                    f"JOIN {TABLE_VACUUM_TYPE_DEFS} vtd ON vc.type_name = vtd.type_name "
                    f"ORDER BY vc.vacuum_id"
                ).fetchall()]
                return rows
            finally:
                conn.close()

        try:
            data = await self._exec_in_executor(hass, _query)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        vacuum_id = body.get("vacuum_id", "").strip()
        type_name = body.get("type_name", "").strip()
        trigger_entity_id = body.get("trigger_entity_id", "").strip()
        if not vacuum_id or not type_name or not trigger_entity_id:
            return self.json({"success": False, "error": "vacuum_id, type_name, trigger_entity_id 不能为空"}, status_code=400)

        now = _get_local_iso(DEFAULT_TIMEZONE)

        def _upsert():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"""
                    INSERT INTO {TABLE_VACUUM_CONFIGS}
                        (vacuum_id, type_name, trigger_entity_id, enabled, created_at, updated_at)
                    VALUES (?, ?, ?, 1, ?, ?)
                    ON CONFLICT(vacuum_id) DO UPDATE SET
                        type_name = excluded.type_name,
                        trigger_entity_id = excluded.trigger_entity_id,
                        enabled = 1,
                        updated_at = excluded.updated_at
                    """,
                    (vacuum_id, type_name, trigger_entity_id, now, now),
                )
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _upsert)
            await _refresh_monitored(hass, db_path)
            _lg = _log_local()
            if _lg:
                _lg.info("[vacuum] POST 保存配置 vacuum_id=%s type_name=%s trigger=%s",
                         vacuum_id, type_name, trigger_entity_id)
            return self.json({"success": True, "message": f"机器人 {vacuum_id} 配置已保存"})
        except Exception as exc:
            _LOGGER.exception("保存真空配置失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        vacuum_id = request.query.get("vacuum_id", "").strip()
        if not vacuum_id:
            return self.json({"success": False, "error": "缺少 vacuum_id 参数"}, status_code=400)

        def _delete():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"DELETE FROM {TABLE_VACUUM_CONFIGS} WHERE vacuum_id = ?",
                    (vacuum_id,),
                )
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _delete)
            await _refresh_monitored(hass, db_path)
            _lg = _log_local()
            if _lg:
                _lg.info("[vacuum] DELETE 删除配置 vacuum_id=%s", vacuum_id)
            return self.json({"success": True, "message": f"机器人 {vacuum_id} 已删除"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
