"""设备类型字典（大类型 / 小类型）管理与历史回填 HTTP 接口。

GET  /api/ha_data_store/device/types
       → {success, count, types: [{code,parent_code,name,sort_order,builtin,enabled,
           config_count,history_count}, ...]}

POST /api/ha_data_store/device/types
  Body: {action:"create", parent_code?, code, name, sort_order?}
        {action:"update", code, name?, sort_order?, enabled?}
        {action:"delete", code}
       → {success, types:[...], data:{...}}

POST /api/ha_data_store/device/types/backfill
  Body: {mode:"missing"|"all", prefill_config?:bool, preview?:bool}
       → {success, mode, preview, configs_prefilled, configs_total,
          configs_with_type, history_matched, history_updated}
"""
from __future__ import annotations

import logging

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView, _safe_error
from ..monitoring import refresh_monitored as _refresh_monitored
from .device_types import (
    backfill_device_types,
    create_device_type,
    delete_device_type,
    list_device_types,
    update_device_type,
)

_LOGGER = logging.getLogger(__name__)


class DeviceTypesView(_BaseDBView):
    """设备类型字典：列表 + 新增 / 修改 / 删除。"""

    url = "/api/ha_data_store/device/types"

    perm_group = "db_viewer"
    name = "api:ha_data_store:device_types"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        try:
            items = await self._exec_in_executor(hass, list_device_types, self._db_path)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[device] 读取设备类型失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        return self.json({"success": True, "count": len(items), "types": items})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为 JSON 对象"}, status_code=400)
        action = str(body.get("action") or "create").strip().lower()
        try:
            if action == "create":
                data = await self._exec_in_executor(
                    hass, create_device_type, self._db_path,
                    str(body.get("parent_code") or ""),
                    str(body.get("code") or ""),
                    str(body.get("name") or ""),
                    body.get("sort_order", 100),
                )
            elif action == "update":
                patch = {
                    k: body[k]
                    for k in ("name", "sort_order", "enabled")
                    if k in body
                }
                data = await self._exec_in_executor(
                    hass, update_device_type, self._db_path,
                    str(body.get("code") or ""), patch,
                )
            elif action == "delete":
                data = await self._exec_in_executor(
                    hass, delete_device_type, self._db_path,
                    str(body.get("code") or ""),
                )
            else:
                return self.json(
                    {"success": False, "error": f"未知 action: {action}"}, status_code=400
                )
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[device] 设备类型操作失败 action=%s", action)
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        items = await self._exec_in_executor(hass, list_device_types, self._db_path)
        return self.json({
            "success": True,
            "data": data,
            "types": items,
            "count": len(items),
        })


class DeviceTypesBackfillView(_BaseDBView):
    """按最新设备类型配置回填 device_history 的旧记录。"""

    url = "/api/ha_data_store/device/types/backfill"

    perm_group = "db_edit"
    name = "api:ha_data_store:device_types_backfill"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        mode = str(body.get("mode") or "missing").strip().lower()
        prefill = bool(body.get("prefill_config"))
        preview = bool(body.get("preview"))
        try:
            result = await self._exec_in_executor(
                hass, backfill_device_types, self._db_path, mode, prefill, preview
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[device] 回填设备类型失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        if not result.get("success"):
            return self.json(
                {"success": False, "error": result.get("error") or "回填失败"},
                status_code=400,
            )
        if not preview:
            try:
                await _refresh_monitored(hass, self._db_path)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("[device] 回填后刷新配置缓存失败: %s", exc)
            _LOGGER.info(
                "[device] 设备类型回填完成 mode=%s prefill=%s 配置预填=%d 历史更新=%d",
                result.get("mode"), prefill,
                int(result.get("configs_prefilled") or 0),
                int(result.get("history_updated") or 0),
            )
        return self.json(result)
