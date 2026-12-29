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


def _normalize_api_source_icon(raw) -> str:
    """图标规范化：支持 mdi:xxx（省略前缀自动补 mdi:），空字符串表示跟随默认。"""
    icon = str(raw or "").strip()
    if icon and ":" not in icon:
        icon = "mdi:" + icon
    return icon


def _preview_json_fields(data, *, prefix: str = "", depth: int = 0,
                         out: list[dict] | None = None, limit: int = 200) -> list[dict]:
    """从 JSON 生成可点击填入「状态字段」的字段清单（支持对象嵌套与数组首元素）。"""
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
            if isinstance(v, dict):
                _preview_json_fields(v, prefix=path, depth=depth + 1, out=out, limit=limit)
            elif isinstance(v, list) and v and isinstance(v[0], dict):
                _preview_json_fields(v[0], prefix=f"{path}.0", depth=depth + 1,
                                     out=out, limit=limit)
    elif isinstance(data, list) and data and isinstance(data[0], dict):
        _preview_json_fields(data[0], prefix=prefix, depth=depth + 1, out=out, limit=limit)
    return out


def _preview_response_payload(data, raw_text: str = "", status: int = 200) -> dict:
    """生成响应预览结构：字段清单 + 原始 JSON 截断文本 + 提示。"""
    if isinstance(data, list):
        note = ("顶层为数组：可直接选「数据条数 ($count)」，"
                "或点选第 1 个元素的字段路径（如 title，无需写下标）")
        fields = _preview_json_fields(data[0]) if data and isinstance(data[0], dict) else []
    else:
        note = ""
        fields = _preview_json_fields(data)
    raw = raw_text or json.dumps(data, ensure_ascii=False, indent=2)
    return {
        "fields": fields,
        "note": note,
        "raw": raw[:4000],
        "truncated": len(raw) > 4000,
        "status": status,
    }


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
        # 补充注册表/运行态信息，便于前端直接看到实体与错误原因
        try:
            from homeassistant.helpers import entity_registry as er
            from .collector import api_source_entity_id
            reg = er.async_get(hass)
            for row in data:
                uid = f"api_src_{row.get('id')}"
                eid = reg.async_get_entity_id("sensor", DOMAIN, uid) or api_source_entity_id(row)
                row["entity_id"] = eid
                st = hass.states.get(eid)
                row["state"] = st.state if st is not None else ""
                row["state_error"] = str((st.attributes or {}).get("error") or "") if st is not None else ""
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[apisrc] 补充实体状态失败: %s", exc)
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

        # 响应预览：按当前填写的 URL/方法/请求头/参数/请求体试请求一次，
        # 返回可点选的字段清单（不保存配置）
        if str(body.get("action") or "") == "preview":
            url = str(body.get("url") or "").strip()
            if not url:
                return self.json({"success": False, "error": "url 不能为空"}, status_code=400)
            ok_url, err_url = await self._exec_in_executor(hass, _safe_outbound_url, url)
            if not ok_url:
                return self.json({"success": False, "error": err_url}, status_code=400)
            method = str(body.get("method") or "GET").strip().upper()
            if method not in ("GET", "POST", "PUT", "PATCH"):
                return self.json({"success": False, "error": "不支持的请求方法"}, status_code=400)
            try:
                timeout = max(1, min(30, int(body.get("timeout") or 15)))
            except (TypeError, ValueError):
                timeout = 15
            from .collector import _get_session, parse_api_request_options
            cfg = {
                "method": method,
                "headers_json": str(body.get("headers_json") or ""),
                "params_json": str(body.get("params_json") or ""),
                "body_json": str(body.get("body_json") or ""),
                "body_type": str(body.get("body_type") or "json"),
            }
            headers, req_kwargs = parse_api_request_options(cfg)
            import aiohttp
            try:
                session = _get_session(hass)
                async with session.request(
                    method, url, headers=headers, allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=timeout), **req_kwargs,
                ) as resp:
                    status_code = resp.status
                    raw_text = await resp.text()
            except Exception as exc:  # noqa: BLE001
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
            if status_code != 200:
                return self.json(
                    {"success": False, "error": f"接口返回 HTTP {status_code}"},
                    status_code=400,
                )
            try:
                parsed = json.loads(raw_text) if raw_text.strip() else None
            except json.JSONDecodeError:
                return self.json({"success": True, "preview": {
                    "fields": [], "note": "响应不是 JSON，无法点选字段",
                    "raw": raw_text[:4000], "truncated": len(raw_text) > 4000,
                    "status": status_code,
                }})
            return self.json({"success": True,
                              "preview": _preview_response_payload(parsed, raw_text, status_code)})

        raw_id = body.get("id")
        try:
            cfg_id = int(raw_id) if raw_id not in (None, "", 0, "0") else 0
        except (TypeError, ValueError):
            return self.json({"success": False, "error": "id 必须是整数"}, status_code=400)

        url = body.get("url", "").strip()
        if not url:
            return self.json({"success": False, "error": "url 不能为空"}, status_code=400)
        ok_url, err_url = await self._exec_in_executor(hass, _safe_outbound_url, url)
        if not ok_url:
            return self.json({"success": False, "error": err_url}, status_code=400)

        name = body.get("name", "").strip()
        icon = _normalize_api_source_icon(body.get("icon"))
        unit = str(body.get("unit", "") or "").strip()[:32]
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
        headers_raw = str(body.get("headers_json", "") or "").strip()

        if headers_raw:
            try:
                json.loads(headers_raw)
            except json.JSONDecodeError:
                return self.json({"success": False, "error": "请求头不是合法的 JSON"}, status_code=400)

        params_raw = str(body.get("params_json", "") or "").strip()
        if params_raw:
            try:
                params_obj = json.loads(params_raw)
            except json.JSONDecodeError:
                return self.json({"success": False, "error": "查询参数不是合法的 JSON"}, status_code=400)
            if not isinstance(params_obj, dict):
                return self.json({"success": False,
                                  "error": "查询参数必须是 JSON 对象（如 {\"key\": \"xxx\"}）"},
                                 status_code=400)

        body_raw = str(body.get("body_json", "") or "").strip()
        body_type = str(body.get("body_type") or "json").strip().lower()
        if body_type not in ("json", "form", "text"):
            return self.json({"success": False, "error": "请求体格式只能是 json / form / text"},
                             status_code=400)
        if body_raw and body_type == "json":
            try:
                json.loads(body_raw)
            except json.JSONDecodeError:
                return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        if body_raw and body_type == "form" and body_raw.lstrip().startswith(("{", "[")):
            try:
                form_obj = json.loads(body_raw)
            except json.JSONDecodeError:
                return self.json({"success": False, "error": "表单请求体 JSON 不合法"}, status_code=400)
            if not isinstance(form_obj, dict):
                return self.json({"success": False, "error": "表单请求体必须是 JSON 对象"},
                                 status_code=400)

        def _upsert():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                if cfg_id:
                    cur = conn.execute(
                        f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET name = ?, icon = ?, unit = ?, url = ?, method = ?, "
                        f"  state_field = ?, entity_prefix = ?, poll_interval = ?, timeout = ?, "
                        f"  max_retries = ?, headers_json = ?, params_json = ?, body_json = ?, "
                        f"  body_type = ?, fail_count = 0, updated_at = ? "
                        f"WHERE id = ?",
                        (name, icon, unit, url, method, state_field, entity_prefix, poll_interval,
                         timeout, max_retries, headers_raw, params_raw, body_raw,
                         body_type, now, cfg_id),
                    )
                    conn.commit()
                    if cur.rowcount == 0:
                        return {}
                    row_id = cfg_id
                else:
                    cur = conn.execute(
                        f"INSERT INTO {TABLE_API_SOURCE_CONFIGS} "
                        f"(name, icon, unit, url, method, state_field, entity_prefix, poll_interval, timeout, max_retries, headers_json, params_json, body_json, body_type, enabled, created_at, updated_at) "
                        f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                        (name, icon, unit, url, method, state_field, entity_prefix, poll_interval,
                         timeout, max_retries, headers_raw, params_raw, body_raw,
                         body_type, now, now),
                    )
                    conn.commit()
                    row_id = cur.lastrowid
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    f"SELECT * FROM {TABLE_API_SOURCE_CONFIGS} WHERE id = ?",
                    (row_id,),
                ).fetchone()
                return dict(row) if row else {}
            finally:
                conn.close()

        row = await self._exec_in_executor(hass, _upsert)
        if cfg_id and not row:
            return self.json({"success": False, "error": f"API 源不存在: {cfg_id}"}, status_code=404)
        hass.data.get(DOMAIN, {}).pop("api_source_configs_cache", None)
        if cfg_id:
            # 编辑后立即重新请求一次（清掉节流时间戳，下一轮轮询马上生效）
            try:
                hass.data.get(DOMAIN, {}).get("last_api_check", {}).pop(cfg_id, None)
            except Exception:  # noqa: BLE001
                pass
        # 立即确保共享设备与实体存在（首次轮询前也可见；初始 unavailable，首次成功/失败后更新）
        entity_id = ""
        device_id = ""
        try:
            from .collector import ensure_api_source_ready
            if row:
                device_id, entity_id = await ensure_api_source_ready(hass, db_path, row)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[apisrc] 保存后创建设备/实体失败: %s", exc)
        return self.json({
            "success": True,
            "message": (f"API 源已更新: {url}" if cfg_id else f"API 源已添加: {url}"),
            "id": row.get("id") if row else 0,
            "device_id": device_id,
            "entity_id": entity_id,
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
                conn.execute(f"DELETE FROM {TABLE_API_SOURCE_CONFIGS} WHERE id = ?", (sid,))
                conn.commit()
            finally:
                conn.close()

        await self._exec_in_executor(hass, _del)
        hass.data.get(DOMAIN, {}).pop("api_source_configs_cache", None)
        try:
            hass.data.get(DOMAIN, {}).get("last_api_check", {}).pop(sid, None)
        except Exception:  # noqa: BLE001
            pass
        # 只清理该配置对应的实体（unique_id 匹配）及旧版遗留的单源设备；
        # 共享设备「🌐 网络API→实体」保留，供其它 API 源继续使用
        try:
            from homeassistant.helpers import entity_registry as er2
            from homeassistant.helpers import device_registry as dr2
            er2_inst = er2.async_get(hass)
            uid = f"api_src_{sid}"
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
            _LOGGER.warning("[HDS] API源删除清理 entities=%d", len(remove_ids))
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[apisrc] 删除清理实体/设备失败: %s", exc)
        return self.json({"success": True, "message": f"API 源已删除: {sid}"})
