"""实体→JSON 文件 HTTP 视图：导出配置管理。"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from datetime import timedelta

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DEFAULT_TIMEZONE, DOMAIN, TABLE_EXPORT_CONFIGS
from ...core.api_base import _BaseDBView, _get_local_iso, _safe_error
from ...core.security import paths as _sec_paths

_LOGGER = logging.getLogger(__name__)


def _safe_export_filename(name: str) -> str:
    """导出配置文件名白名单：仅允许 basename + 字母数字下划线短横 + .json。"""
    name = os.path.basename(str(name or "").strip().replace("\\", "/"))
    if not name or name in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_\-]+\.json", name):
        raise ValueError("导出文件名仅允许字母、数字、下划线、短横与 .json 后缀")
    return name


class ExportConfigView(_BaseDBView):
    """实体导出为 JSON 文件的配置管理。JSON 保存到 config/storage/export_entities/。"""

    url = "/api/ha_data_store/export_config"

    perm_group = "db_edit"
    name = "api:ha_data_store:export_config"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path

        def _query() -> list[dict]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                return [dict(row) for row in conn.execute(
                    f"SELECT * FROM {TABLE_EXPORT_CONFIGS} WHERE enabled = 1 ORDER BY entity_id"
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

        entity_id = body.get("entity_id", "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "entity_id 不能为空"}, status_code=400)

        try:
            file_name = _safe_export_filename(
                body.get("file_name", "").strip() or f"{entity_id.replace('.', '_')}.json")
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)

        def _upsert():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"INSERT INTO {TABLE_EXPORT_CONFIGS} (entity_id, file_name, enabled, created_at, updated_at) "
                    f"VALUES (?, ?, 1, ?, ?) "
                    f"ON CONFLICT(entity_id) DO UPDATE SET file_name=excluded.file_name, enabled=1, updated_at=excluded.updated_at",
                    (entity_id, file_name, now, now),
                )
                conn.commit()
            finally:
                conn.close()

        await self._exec_in_executor(hass, _upsert)
        hass.data.get(DOMAIN, {}).pop("export_config_cache", None)

        # 立即触发一次导出
        state_obj = hass.states.get(entity_id)
        if state_obj:
            await self._exec_in_executor(hass, lambda: None)  # just for consistency
            # 写初始 JSON：统一路径闸门校验导出目录与文件名（拒绝符号链接/越界）
            export_dir = os.path.abspath(os.path.join(hass.config.config_dir, "storage", "export_entities"))
            try:
                file_path = await self._exec_in_executor(
                    hass, _sec_paths.ensure_write_path, export_dir, file_name)
            except _sec_paths.PathDenied as exc:
                return self.json({"success": False, "error": exc.public_message},
                                 status_code=400)
            except OSError as exc:
                return self.json({"success": False, "error": _safe_error(exc)},
                                 status_code=500)

            def _write():
                os.makedirs(export_dir, exist_ok=True)
                data = {
                    "entity_id": entity_id,
                    "state": state_obj.state,
                    "attributes": dict(state_obj.attributes),
                    "last_updated": (state_obj.last_updated + timedelta(hours=tz)).isoformat() if state_obj.last_updated else "",
                }
                tmp = file_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2, default=str)
                os.replace(tmp, file_path)

            await self._exec_in_executor(hass, _write)

        return self.json({"success": True, "message": f"导出配置已保存: {entity_id}"})

    async def delete(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        entity_id = request.query.get("entity_id", "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "缺少 entity_id"}, status_code=400)

        def _del():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(f"UPDATE {TABLE_EXPORT_CONFIGS} SET enabled = 0 WHERE entity_id = ?", (entity_id,))
                conn.commit()
            finally:
                conn.close()

        await self._exec_in_executor(hass, _del)
        hass.data.get(DOMAIN, {}).pop("export_config_cache", None)
        return self.json({"success": True, "message": f"导出配置已移除: {entity_id}"})
