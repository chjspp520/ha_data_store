"""JSON 文件源→实体 HTTP 视图：文件源配置管理。"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import timedelta

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DEFAULT_TIMEZONE, DOMAIN, TABLE_FILE_SOURCE_CONFIGS
from ...core.api_base import _BaseDBView, _get_local_iso, _safe_error
from ...core.security import paths as _sec_paths

_LOGGER = logging.getLogger(__name__)


def _normalize_file_source_path(config_dir: str, raw: str) -> str:
    """把 /config/... 或 config 内绝对路径归一为 config 相对路径（兼容 pickPath 的返回值）。"""
    s = str(raw or "").strip().replace("\\", "/")
    if s.startswith("/config/"):
        s = s[len("/config/"):]
    if os.path.isabs(s):
        base = os.path.realpath(config_dir)
        full = os.path.realpath(s)
        try:
            rel = os.path.relpath(full, base)
        except ValueError:
            return str(raw or "").strip()
        if not rel.startswith("..") and not os.path.isabs(rel):
            return rel.replace(os.sep, "/")
    return s


def _preview_json_fields(data, *, prefix: str = "", depth: int = 0,
                         out: list[dict] | None = None, limit: int = 200) -> list[dict]:
    """从 JSON 生成可直接填入「状态字段（点号路径）」的字段清单。"""
    if out is None:
        out = []
    if depth > 6 or len(out) >= limit:
        return out
    if isinstance(data, dict):
        for k, v in data.items():
            if len(out) >= limit:
                break
            key = str(k)
            path = f"{prefix}.{key}" if prefix else key
            if isinstance(v, (dict, list)):
                kind = "object" if isinstance(v, dict) else "array"
                val = f"{len(v)} 项"
            else:
                kind = type(v).__name__
                val = str(v)[:80]
            out.append({"path": path, "type": kind, "preview": val})
            if isinstance(v, dict) and len(out) < limit:
                _preview_json_fields(v, prefix=path, depth=depth + 1, out=out, limit=limit)
    return out


class FileSourceConfigView(_BaseDBView):
    """JSON 文件源配置管理。"""

    url = "/api/ha_data_store/file_source"

    perm_group = "db_edit"
    name = "api:ha_data_store:file_source"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp

        preview = str(request.query.get("preview") or "").strip()
        if preview:
            try:
                full, rel = _sec_paths.resolve_config_file(
                    hass.config.config_dir, preview, exts=(".json",))
            except _sec_paths.PathDenied as exc:
                return self.json({"success": False, "error": exc.public_message}, status_code=400)

            def _stat_preview() -> int:
                """返回文件大小；文件不存在返回 -1（磁盘 IO，放线程池）。"""
                return os.path.getsize(full) if os.path.isfile(full) else -1

            _size = await self._exec_in_executor(hass, _stat_preview)
            if _size < 0:
                return self.json({"success": False, "error": "文件不存在"}, status_code=404)
            if _size > 1024 * 1024:
                return self.json({"success": False, "error": "文件超过 1 MB，无法预览"}, status_code=400)

            def _read_preview():
                with open(full, "r", encoding="utf-8") as f:
                    obj = json.load(f)
                raw_text = json.dumps(obj, ensure_ascii=False, indent=2)
                if isinstance(obj, list):
                    note = "顶层为数组：状态字段从第 1 个元素的字段路径填写（不需要数组下标）"
                    fields = _preview_json_fields(obj[0]) if obj and isinstance(obj[0], dict) else []
                else:
                    note = ""
                    fields = _preview_json_fields(obj)
                return {"path": rel, "fields": fields, "note": note,
                        "raw": raw_text[:4000], "truncated": len(raw_text) > 4000}

            try:
                info = await self._exec_in_executor(hass, _read_preview)
            except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
                return self.json({"success": False, "error": "JSON 解析失败"}, status_code=400)
            except OSError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
            return self.json({"success": True, "preview": info})

        def _query() -> list[dict]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                return [dict(row) for row in conn.execute(
                    f"SELECT * FROM {TABLE_FILE_SOURCE_CONFIGS} ORDER BY id"
                ).fetchall()]
            finally:
                conn.close()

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

        raw_path = str(body.get("file_path", "") or "").strip()
        if not raw_path:
            return self.json({"success": False, "error": "file_path 不能为空"}, status_code=400)
        try:
            _, file_path = _sec_paths.resolve_config_file(hass.config.config_dir, raw_path)
        except _sec_paths.PathDenied as exc:
            return self.json({"success": False, "error": exc.public_message}, status_code=400)

        name = body.get("name", "").strip()
        state_field = body.get("state_field", "").strip()
        entity_prefix = body.get("entity_prefix", "").strip() or "sensor.file_"
        poll_interval = int(body.get("poll_interval", 10))

        def _upsert():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"INSERT INTO {TABLE_FILE_SOURCE_CONFIGS} "
                    f"(name, file_path, state_field, entity_prefix, poll_interval, enabled, last_mtime, created_at, updated_at) "
                    f"VALUES (?, ?, ?, ?, ?, 1, 0, ?, ?)",
                    (name, file_path, state_field, entity_prefix, poll_interval, now, now),
                )
                conn.commit()
            finally:
                conn.close()

        await self._exec_in_executor(hass, _upsert)
        hass.data.get(DOMAIN, {}).pop("file_source_configs_cache", None)
        return self.json({"success": True, "message": f"文件源已添加: {file_path}"})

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
                    f"SELECT device_id FROM {TABLE_FILE_SOURCE_CONFIGS} WHERE id = ?",
                    (sid,),
                ).fetchone()
                device_id = row[0] if row else ""
                conn.execute(f"DELETE FROM {TABLE_FILE_SOURCE_CONFIGS} WHERE id = ?", (sid,))
                conn.commit()
                return device_id
            finally:
                conn.close()

        device_id = await self._exec_in_executor(hass, _del)
        hass.data.get(DOMAIN, {}).pop("file_source_configs_cache", None)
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
            _LOGGER.warning("[HDS] 文件源删除清理 devices=%s entities=%d", device_id, len(remove_ids))
        return self.json({"success": True, "message": f"文件源已删除: {sid}"})
