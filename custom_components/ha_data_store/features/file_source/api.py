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


def _normalize_file_source_icon(raw) -> str:
    """图标规范化：支持 mdi:xxx（省略前缀自动补 mdi:），空字符串表示跟随默认。"""
    icon = str(raw or "").strip()
    if icon and ":" not in icon:
        icon = "mdi:" + icon
    return icon


def _normalize_file_source_entity_id(raw) -> str:
    """实体 ID 规范化：缺域名自动补 sensor.；保留旧前缀写法（以 _/. 结尾）。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    if "." not in s:
        s = "sensor." + s
    _domain, _, obj = s.partition(".")
    obj = obj.strip()
    if obj.endswith("_") or obj.endswith("."):
        return f"sensor.{obj}" if obj else ""
    obj = obj.strip("._")
    return f"sensor.{obj}" if obj else ""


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
    """从 JSON 生成可直接填入「状态字段（点号路径）」的字段清单（含数组首元素）。"""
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
            if isinstance(v, dict):
                kind, val = "object", f"{len(v)} 项"
            elif isinstance(v, list):
                kind, val = "array", f"{len(v)} 项"
            else:
                kind, val = type(v).__name__, str(v)[:80]
            out.append({"path": path, "type": kind, "preview": val})
            if isinstance(v, dict) and len(out) < limit:
                _preview_json_fields(v, prefix=path, depth=depth + 1, out=out, limit=limit)
            elif isinstance(v, list) and v and isinstance(v[0], dict) and len(out) < limit:
                _preview_json_fields(v[0], prefix=f"{path}.0", depth=depth + 1,
                                     out=out, limit=limit)
    elif isinstance(data, list) and data and isinstance(data[0], dict):
        _preview_json_fields(data[0], prefix=prefix, depth=depth + 1, out=out, limit=limit)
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
                    note = ("顶层为数组：可直接选「数据条数 ($count)」，"
                            "或点选第 1 个元素的字段路径（如 title，无需写下标）")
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
        # 补充实际生成的实体 ID（按完整实体 ID / 旧前缀 / 默认规则解析）
        try:
            from .collector import resolve_file_source_entity_id
            for row in data:
                fp = str(row.get("file_path") or "").replace("\\", "/")
                fname = os.path.splitext(os.path.basename(fp))[0]
                safe_name = fname.replace(".", "_").replace(" ", "_")
                row["entity_id"] = resolve_file_source_entity_id(row, safe_name)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[filesrc] 补充实体 ID 失败: %s", exc)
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

        raw_id = body.get("id")
        try:
            cfg_id = int(raw_id) if raw_id not in (None, "", 0, "0") else 0
        except (TypeError, ValueError):
            return self.json({"success": False, "error": "id 必须是整数"}, status_code=400)

        raw_path = str(body.get("file_path", "") or "").strip()
        if not raw_path:
            return self.json({"success": False, "error": "file_path 不能为空"}, status_code=400)
        try:
            _, file_path = _sec_paths.resolve_config_file(hass.config.config_dir, raw_path)
        except _sec_paths.PathDenied as exc:
            return self.json({"success": False, "error": exc.public_message}, status_code=400)

        name = str(body.get("name", "") or "").strip()
        icon = _normalize_file_source_icon(body.get("icon"))
        unit = str(body.get("unit", "") or "").strip()[:32]
        state_field = str(body.get("state_field", "") or "").strip()
        entity_prefix = _normalize_file_source_entity_id(
            body.get("entity_id") if body.get("entity_id") is not None else body.get("entity_prefix"))
        try:
            poll_interval = max(1, min(86400, int(body.get("poll_interval", 10))))
        except (TypeError, ValueError):
            return self.json({"success": False, "error": "检查间隔必须是整数"}, status_code=400)

        def _upsert():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                if cfg_id:
                    cur = conn.execute(
                        f"UPDATE {TABLE_FILE_SOURCE_CONFIGS} SET name = ?, icon = ?, unit = ?, file_path = ?, "
                        f"  state_field = ?, entity_prefix = ?, poll_interval = ?, "
                        f"  last_mtime = 0, updated_at = ? WHERE id = ?",
                        (name, icon, unit, file_path, state_field, entity_prefix, poll_interval, now, cfg_id),
                    )
                    conn.commit()
                    if cur.rowcount == 0:
                        return {}
                    row_id = cfg_id
                else:
                    cur = conn.execute(
                        f"INSERT INTO {TABLE_FILE_SOURCE_CONFIGS} "
                        f"(name, icon, unit, file_path, state_field, entity_prefix, poll_interval, enabled, last_mtime, created_at, updated_at) "
                        f"VALUES (?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?)",
                        (name, icon, unit, file_path, state_field, entity_prefix, poll_interval, now, now),
                    )
                    conn.commit()
                    row_id = cur.lastrowid
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    f"SELECT * FROM {TABLE_FILE_SOURCE_CONFIGS} WHERE id = ?",
                    (row_id,),
                ).fetchone()
                return dict(row) if row else {}
            finally:
                conn.close()

        row = await self._exec_in_executor(hass, _upsert)
        if cfg_id and not row:
            return self.json({"success": False, "error": f"文件源不存在: {cfg_id}"}, status_code=404)
        hass.data.get(DOMAIN, {}).pop("file_source_configs_cache", None)
        if cfg_id:
            # 编辑后立即重新读取文件并刷新实体（清掉节流时间戳）
            try:
                hass.data.get(DOMAIN, {}).get("last_file_check", {}).pop(cfg_id, None)
            except Exception:  # noqa: BLE001
                pass
        return self.json({
            "success": True,
            "message": (f"文件源已更新: {file_path}" if cfg_id else f"文件源已添加: {file_path}"),
            "id": row.get("id") if row else 0,
        })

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

        def _del() -> None:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(f"DELETE FROM {TABLE_FILE_SOURCE_CONFIGS} WHERE id = ?", (sid,))
                conn.commit()
            finally:
                conn.close()

        await self._exec_in_executor(hass, _del)
        hass.data.get(DOMAIN, {}).pop("file_source_configs_cache", None)
        try:
            hass.data.get(DOMAIN, {}).get("last_file_check", {}).pop(sid, None)
        except Exception:  # noqa: BLE001
            pass
        # 只清理该文件源对应的实体及旧版单源设备；共享设备「json文件→实体」保留
        try:
            from homeassistant.helpers import entity_registry as er2
            from homeassistant.helpers import device_registry as dr2
            er2_inst = er2.async_get(hass)
            uid = f"file_src_{sid}"
            remove_ids = [
                eid for eid, entry in er2_inst.entities.items()
                if entry.platform == DOMAIN and entry.unique_id == uid
            ]
            for eid in remove_ids:
                er2_inst.async_remove(eid)
                hass.states.async_remove(eid)
            dr2_inst = dr2.async_get(hass)
            get_by_ident = getattr(dr2_inst, "async_get_device_by_identifier", None)
            if get_by_ident is not None:
                legacy = get_by_ident((DOMAIN, uid))
            else:
                legacy = dr2_inst.async_get_device(identifiers={(DOMAIN, uid)})
            if legacy is not None:
                dr2_inst.async_remove_device(legacy.id)
            _LOGGER.warning("[HDS] 文件源删除清理 entities=%d", len(remove_ids))
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[filesrc] 删除清理实体/设备失败: %s", exc)
        return self.json({"success": True, "message": f"文件源已删除: {sid}"})
