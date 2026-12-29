"""虚拟设备 HTTP 视图：管理 / 导出 / 导入 / 控制。"""
from __future__ import annotations

import logging
import re
from typing import Any

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DOMAIN
from ...core.api_base import _BaseDBView, _safe_error
from ...core.utils.logger import get_logger as _log_local

_LOGGER = logging.getLogger(__name__)


def _normalize_vd_icon(raw: Any) -> str:
    """规范化虚拟设备图标（mdi:xxx）；空串表示不设置。"""
    val = str(raw or "").strip()
    if not val:
        return ""
    if not val.startswith("mdi:"):
        val = "mdi:" + val
    if not re.fullmatch(r"mdi:[a-z0-9]+(?:-[a-z0-9]+)*", val):
        raise ValueError("图标格式需为 mdi:xxx（小写字母、数字、连字符）")
    return val


class VirtualDeviceView(_BaseDBView):
    """动态创建/管理虚拟设备。

    GET    /api/ha_data_store/virtual_device            → 列出所有
    POST   /api/ha_data_store/virtual_device            → 创建设备
    DELETE /api/ha_data_store/virtual_device?entity_id= → 删除
    """

    url = "/api/ha_data_store/virtual_device"

    perm_group = "db_edit"
    name = "api:ha_data_store:virtual_device"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check

        vd_list = hass.data.get(DOMAIN, {}).get("virtual_devices", [])
        # 读取持久化配置（图标 + 类型专属参数，供列表显示与「编辑」回填）
        saved_map: dict[str, dict] = {}
        try:
            from .virtual_devices import VirtualDeviceManager
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            mgr = VirtualDeviceManager(hass, entry_id)
            saved_list = await hass.async_add_executor_job(mgr.load_from_db)
            saved_map = {str(c.get("entity_id") or ""): c for c in saved_list}
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[virtual] 读取虚拟设备配置失败: %s", exc)
        # 灯光调光相关属性（前端「🎛 调光」面板要读当前亮度/色温/颜色）
        light_keys = ("brightness", "color_mode", "color_temp_kelvin",
                      "min_color_temp_kelvin", "max_color_temp_kelvin",
                      "rgb_color", "hs_color", "supported_color_modes")
        data = []
        for d in vd_list:
            st = hass.states.get(d["entity_id"])
            attrs = dict(st.attributes) if st is not None else {}
            cfg = saved_map.get(d["entity_id"]) or {}
            data.append({
                "entity_id": d["entity_id"],
                "device_type": d["device_type"],
                "device_name": d["device_name"],
                "entity_count": d["entity_count"],
                "icon": cfg.get("icon") or d.get("icon") or "",
                "config": cfg,
                "state": st.state if st is not None else None,
                "attributes": {k: attrs[k] for k in light_keys if attrs.get(k) is not None},
            })
        return self.json({"success": True, "data": data})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)

        device_type = (body.get("device_type") or "").strip()
        entity_id = (body.get("entity_id") or "").strip()
        device_name = (body.get("device_name") or "").strip()
        entity_name = (body.get("entity_name") or "").strip()

        # 编辑模式：action=update（不改 device_type / entity_id，重建并保留当前状态）
        action = str(body.get("action") or "").strip().lower()
        if action == "update":
            if not entity_id:
                return self.json({"success": False, "error": "entity_id 必填"}, status_code=400)
            try:
                icon = _normalize_vd_icon(body.get("icon"))
                patch = {}
                for k in ("device_name", "entity_name", "init_value", "unit", "min", "max",
                          "step", "options", "supported_color_modes",
                          "min_color_temp_kelvin", "max_color_temp_kelvin",
                          "default_brightness", "default_color_temp_kelvin"):
                    if k in body:
                        patch[k] = body.get(k)
                if "icon" in body:
                    patch["icon"] = icon
                from .virtual_devices import VirtualDeviceManager
                entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
                mgr = VirtualDeviceManager(hass, entry_id)
                result = mgr.update_device(entity_id, patch)
                _lg = _log_local()
                if _lg:
                    _lg.info("[virtual] POST 更新虚拟设备 entity_id=%s", entity_id)
                return self.json({"success": True, "data": result})
            except ValueError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
            except Exception as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        if not device_type or not entity_id:
            return self.json({"success": False, "error": "device_type 和 entity_id 必填"}, status_code=400)
        if not all(ord(c) < 128 for c in entity_id):
            return self.json({"success": False, "error": "entity_id 必须为纯英文（如 light.test）"}, status_code=400)

        valid_types = ["switch", "light", "climate", "cover", "fan", "lock", "sensor", "binary_sensor", "number", "select", "vacuum", "media", "speaker"]
        if device_type not in valid_types:
            return self.json({"success": False, "error": f"类型需为 {', '.join(valid_types)}"}, status_code=400)

        try:
            icon = _normalize_vd_icon(body.get("icon"))
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)

        domain = entity_id.split(".", 1)[0] if "." in entity_id else device_type
        if not entity_name:
            entity_name = entity_id.split(".", 1)[1] if "." in entity_id else entity_id
        if not device_name:
            device_name = entity_name

        config = {
            "device_type": device_type,
            "entity_id": entity_id,
            "device_name": device_name,
            "entity_name": entity_name,
            "icon": icon,
            "init_value": body.get("init_value"),
            "unit": body.get("unit"),
            "min": body.get("min"),
            "max": body.get("max"),
            "step": body.get("step"),
            "options": body.get("options"),
            # 虚拟灯光调光参数（支持模式 / 色温范围 / 初始亮度）
            "supported_color_modes": body.get("supported_color_modes"),
            "min_color_temp_kelvin": body.get("min_color_temp_kelvin"),
            "max_color_temp_kelvin": body.get("max_color_temp_kelvin"),
            "default_brightness": body.get("default_brightness"),
            "default_color_temp_kelvin": body.get("default_color_temp_kelvin"),
        }

        try:
            from .virtual_devices import VirtualDeviceManager
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            mgr = VirtualDeviceManager(hass, entry_id)
            result = mgr.create_device(config)
            _lg = _log_local()
            if _lg:
                _lg.info("[virtual] POST 创建虚拟设备 entity_id=%s device_type=%s entity_count=%s",
                         entity_id, device_type, result.get("entity_count"))
            return self.json({"success": True, "data": result})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check

        entity_id = request.query.get("entity_id", "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "缺少 entity_id 参数"}, status_code=400)

        try:
            from .virtual_devices import VirtualDeviceManager
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            mgr = VirtualDeviceManager(hass, entry_id)
            ok = mgr.delete_device(entity_id)
            if ok:
                _lg = _log_local()
                if _lg:
                    _lg.info("[virtual] DELETE 删除虚拟设备 entity_id=%s", entity_id)
                return self.json({"success": True, "message": f"虚拟设备 {entity_id} 已删除"})
            return self.json({"success": False, "error": "设备未找到"}, status_code=404)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class VirtualDeviceExportView(_BaseDBView):
    """导出全部虚拟设备（配置 + 当前状态快照）。

    GET /api/ha_data_store/virtual_device/export
    → { "success": true, "data": { schema_version, devices: [{config, state_snapshot}] } }
    """

    url = "/api/ha_data_store/virtual_device/export"

    perm_group = "db_viewer"
    name = "api:ha_data_store:virtual_device_export"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check
        try:
            from .virtual_devices import VirtualDeviceManager
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            mgr = VirtualDeviceManager(hass, entry_id)
            payload = await mgr.async_export_devices()
            _lg = _log_local()
            if _lg:
                _lg.info("[virtual] GET 导出虚拟设备 count=%d",
                         len((payload or {}).get("devices") or []))
            return self.json({"success": True, "data": payload})
        except Exception as exc:
            _LOGGER.exception("[virtual] 导出虚拟设备失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class VirtualDeviceImportView(_BaseDBView):
    """导入虚拟设备（配置 + 可选状态快照），自动重建实体。

    POST /api/ha_data_store/virtual_device/import
    Body: { "mode": "skip"|"overwrite", "devices": [{config, state_snapshot}] }
    mode 缺省为 skip：目标 entity_id 正在运行时跳过，不覆盖现有设备。
    """

    url = "/api/ha_data_store/virtual_device/import"

    perm_group = "db_edit"
    name = "api:ha_data_store:virtual_device_import"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check
        if (resp := self._check_db_edit_enabled(hass)):
            return resp

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)

        if not isinstance(body, dict) or not isinstance(body.get("devices"), list):
            return self.json({"success": False, "error": "body.devices 必须为数组"}, status_code=400)

        mode = (body.get("mode") or "skip").strip()
        if mode not in ("skip", "overwrite"):
            return self.json({"success": False, "error": f"mode 仅支持 skip/overwrite，收到: {mode}"}, status_code=400)

        try:
            from .virtual_devices import VirtualDeviceManager
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            mgr = VirtualDeviceManager(hass, entry_id)
            result = await mgr.async_import_devices(body, mode)
            failed = result.get("failed") or []
            _lg = _log_local()
            if _lg:
                _lg.info("[virtual] POST 导入虚拟设备 mode=%s total=%d imported=%d skipped=%d failed=%d",
                         mode, len((body.get("devices")) or []), result.get("imported", 0),
                         result.get("skipped", 0), len(failed))
            return self.json({
                "success": True,
                "data": result,
                "message": f"导入完成：新建 {result.get('imported', 0)}，跳过 {result.get('skipped', 0)}"
                           + (f"，失败 {len(failed)}" if failed else ""),
            })
        except Exception as exc:
            _LOGGER.exception("[virtual] 导入虚拟设备失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class VirtualDeviceStateView(_BaseDBView):
    """控制虚拟设备（主要用于虚拟灯光：开关 / 亮度 / 色温 / 颜色）。

    POST /api/ha_data_store/virtual_device/state
    Body: {
      "entity_id": "light.test",
      "action": "on" | "off" | "toggle",          // 缺省 on
      "brightness": 1-255,
      "color_temp_kelvin": 2000-6500,
      "rgb_color": [255, 0, 0],
      "hs_color": [30, 80]
    }
    走标准服务调用（light.turn_on / switch.turn_on / …），不直接改内部字段，
    所以状态、属性、自动化联动都与真实设备一致。
    """

    url = "/api/ha_data_store/virtual_device/state"

    perm_group = "db_viewer"
    name = "api:ha_data_store:virtual_device_state"

    _DOMAINS = ("light", "switch", "fan", "cover", "climate")

    @staticmethod
    async def _is_virtual_device(hass: HomeAssistant, entity_id: str) -> bool:
        """判断 entity_id 是否属于已登记/运行中的虚拟设备（防止借本接口控制真实设备）。"""
        if not entity_id:
            return False
        vd_list = hass.data.get(DOMAIN, {}).get("virtual_devices") or []
        for d in vd_list:
            if isinstance(d, dict) and str(d.get("entity_id") or "") == entity_id:
                return True
        try:
            from .virtual_devices import VirtualDeviceManager
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            mgr = VirtualDeviceManager(hass, entry_id)
            configured = await hass.async_add_executor_job(mgr.load_from_db)
            for c in configured or []:
                if isinstance(c, dict) and str(c.get("entity_id") or "") == entity_id:
                    return True
        except Exception:  # noqa: BLE001
            pass
        return False

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为 JSON 对象"}, status_code=400)

        entity_id = str(body.get("entity_id") or "").strip()
        if "." not in entity_id:
            return self.json({"success": False, "error": "entity_id 必填（如 light.test）"},
                             status_code=400)
        domain = entity_id.split(".", 1)[0]
        if domain not in self._DOMAINS:
            return self.json(
                {"success": False,
                 "error": f"只支持 {', '.join(self._DOMAINS)} 域的实体，收到 {domain}"},
                status_code=400,
            )

        # 只允许控制已登记的虚拟设备实体（真实设备不归本接口管，避免越权控制/绕过总开关）
        if not await self._is_virtual_device(hass, entity_id):
            return self.json(
                {"success": False,
                 "error": f"实体 {entity_id} 不是已登记的虚拟设备，拒绝控制"},
                status_code=403,
            )

        action = str(body.get("action") or body.get("state") or "").strip().lower()
        data: dict[str, Any] = {"entity_id": entity_id}

        def _int_range(key: str, low: int, high: int) -> None:
            raw = body.get(key)
            if raw is None or raw == "":
                return
            try:
                data[key] = max(low, min(high, int(round(float(raw)))))
            except (TypeError, ValueError) as exc:
                _LOGGER.debug("http_api.py:13656 忽略异常: %s", exc)

        def _seq(key: str, size: int, cast) -> None:
            raw = body.get(key)
            if not isinstance(raw, (list, tuple)) or len(raw) < size:
                return
            try:
                data[key] = [cast(x) for x in list(raw)[:size]]
            except (TypeError, ValueError) as exc:
                _LOGGER.debug("http_api.py:13665 忽略异常: %s", exc)

        _int_range("brightness", 1, 255)
        _int_range("color_temp_kelvin", 1000, 12000)
        _seq("rgb_color", 3, int)
        _seq("hs_color", 2, float)
        if body.get("effect") not in (None, ""):
            data["effect"] = str(body["effect"])

        try:
            if action == "off":
                await hass.services.async_call(
                    domain, "turn_off", {"entity_id": entity_id}, blocking=True)
            elif action == "toggle":
                await hass.services.async_call(
                    domain, "toggle", {"entity_id": entity_id}, blocking=True)
            else:
                if domain == "cover":  # 窗帘没有 turn_on，按开/关处理
                    service = "close_cover" if action in ("close", "closed") else "open_cover"
                    await hass.services.async_call(
                        domain, service, {"entity_id": entity_id}, blocking=True)
                else:
                    await hass.services.async_call(domain, "turn_on", data, blocking=True)
        except Exception as exc:
            _LOGGER.exception("[virtual] 控制虚拟设备失败: %s", entity_id)
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        state = hass.states.get(entity_id)
        _lg = _log_local()
        if _lg:
            _lg.info("[virtual] POST 控制虚拟设备 entity_id=%s action=%s data=%s state=%s",
                     entity_id, action or "on", data, state.state if state else None)
        return self.json({
            "success": True,
            "data": {
                "entity_id": entity_id,
                "state": state.state if state else None,
                "attributes": dict(state.attributes) if state else {},
            },
        })
