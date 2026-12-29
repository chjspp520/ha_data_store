"""辅助元素 HTTP 视图：扫描原生辅助元素 / 导出 / 导入 / 管理。"""
from __future__ import annotations

import logging
import re

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DOMAIN
from ...core.api_base import _BaseDBView, _safe_error
from ...core.utils.logger import get_logger as _log_local
from .http_helper import (
    NET_SOURCE_TYPES,
    mask_network_config,
    normalize_network_config,
    redact_url,
    test_network_action,
    validate_network_endpoints,
    validate_network_templates,
)

_LOGGER = logging.getLogger(__name__)


def _first_present(body: dict, key: str, old: dict, default=None):
    if key in body:
        return body.get(key)
    if key in (old or {}):
        return old.get(key)
    return default


def _build_helper_config(body: dict, entity_id: str, source_type: str,
                         old_cfg: dict | None = None) -> dict:
    """把请求体合并为辅助元素配置（新建/编辑共用），校验网络配置与类型专属字段。"""
    from .helper_entities import HELPER_DOMAIN_MAP
    old_cfg = dict(old_cfg or {})
    domain = HELPER_DOMAIN_MAP.get(source_type)
    if not domain:
        raise ValueError(f"不支持的源类型: {source_type}")
    if source_type in NET_SOURCE_TYPES and not entity_id.startswith(domain + "."):
        raise ValueError(f"网络辅助元素实体 ID 需以 {domain}. 开头")

    cfg = dict(old_cfg)
    cfg["entity_id"] = entity_id
    cfg["source_type"] = source_type
    cfg["source_entity_id"] = str(
        body.get("source_entity_id") or old_cfg.get("source_entity_id") or entity_id
    ).strip() or entity_id
    cfg["device_name"] = str(_first_present(body, "device_name", old_cfg, "") or "").strip()
    icon = _first_present(body, "icon", old_cfg, None)
    cfg["icon"] = str(icon).strip() if icon else None

    if source_type in ("input_boolean", "binary_sensor", "net_switch"):
        if "state" in body:
            cfg["initial_on"] = str(body.get("state") or "").strip().lower() == "on"
        elif "initial_on" in body:
            cfg["initial_on"] = bool(body.get("initial_on"))
        elif old_cfg:
            cfg["initial_on"] = bool(old_cfg.get("initial_on", False))
    elif source_type in ("input_number", "counter", "net_number"):
        for k in ("min", "max", "step", "value"):
            if k in body or k in old_cfg:
                val = _first_present(body, k, old_cfg, None)
                if val is None or val == "":
                    cfg.pop(k, None)
                else:
                    cfg[k] = val
        if "unit" in body or "unit" in old_cfg:
            unit = _first_present(body, "unit", old_cfg, None)
            cfg["unit"] = str(unit).strip() if unit else None
        if source_type == "net_number":
            for k in ("min", "max", "step", "value"):
                if cfg.get(k) is not None:
                    try:
                        cfg[k] = float(cfg[k])
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"{k} 需为数字") from exc
            if (cfg.get("min") is not None and cfg.get("max") is not None
                    and float(cfg["min"]) > float(cfg["max"])):
                raise ValueError("最小值不能大于最大值")
            if cfg.get("step") is not None and float(cfg["step"]) <= 0:
                raise ValueError("步长必须大于 0")
    elif source_type in ("input_select", "net_select"):
        if "options" in body or "options" in old_cfg:
            raw_opts = _first_present(body, "options", old_cfg, [])
            if isinstance(raw_opts, str):
                opts = [s.strip() for s in raw_opts.replace("，", ",").split(",") if s.strip()]
            elif isinstance(raw_opts, list):
                opts = [str(s).strip() for s in raw_opts if str(s).strip()]
            else:
                opts = []
            if source_type == "net_select" and not opts:
                raise ValueError("请至少填写一个选项")
            if opts:
                cfg["options"] = opts
        if "current_option" in body or "value" in body or "current_option" in old_cfg:
            cur = body.get("current_option", body.get("value", old_cfg.get("current_option")))
            if cur is not None:
                cfg["current_option"] = str(cur)
    elif source_type in ("input_text", "net_text"):
        if "value" in body or "value" in old_cfg:
            val = _first_present(body, "value", old_cfg, "")
            cfg["value"] = "" if val is None else str(val)

    if source_type in NET_SOURCE_TYPES:
        existing_net = old_cfg.get("network") if isinstance(old_cfg.get("network"), dict) else None
        net_raw = body.get("network")
        if net_raw is None:
            net_raw = existing_net or {}
        cfg["network"] = normalize_network_config(
            net_raw, source_type, domain, existing=existing_net, require_success=True,
        )
    else:
        cfg.pop("network", None)
    return cfg


def _helper_public_item(item: dict) -> dict:
    """列表/编辑返回：保留配置字段，但网络请求头统一打码；附带运行态错误信息。"""
    cfg = dict(item.get("config") or {})
    src_type = str(item.get("source_type") or cfg.get("source_type") or "")
    data = {
        "entity_id": item.get("entity_id", ""),
        "source_type": src_type,
        "source_entity_id": item.get("source_entity_id") or cfg.get("source_entity_id", ""),
        "device_name": item.get("device_name") or cfg.get("device_name", ""),
        "entity_count": item.get("entity_count", 1),
        "icon": cfg.get("icon") or item.get("icon") or "",
        "is_network": src_type in NET_SOURCE_TYPES,
    }
    for k in ("min", "max", "step", "unit", "value", "options",
              "current_option", "initial_on"):
        if cfg.get(k) is not None:
            data[k] = cfg[k]
    net = cfg.get("network")
    if isinstance(net, dict):
        data["network"] = mask_network_config(net)
        data["network_url"] = redact_url(str(net.get("url") or ""))
    ents = item.get("entities") or []
    if ents:
        ent = ents[0]
        data["available"] = bool(getattr(ent, "_net_available", True))
        data["last_error"] = str(getattr(ent, "_net_last_error", "") or "")
    return data


class HelperScanView(_BaseDBView):
    """扫描当前系统中原生 HA 辅助元素(helper)实体，生成可导出 item。

    GET /api/ha_data_store/helper/scan?include_binary_sensor=1
    → { "success": true, "data": [{config, state_snapshot}, ...] }
    """

    url = "/api/ha_data_store/helper/scan"

    perm_group = "db_viewer"
    name = "api:ha_data_store:helper_scan"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check
        try:
            from .helper_entities import async_scan_native_helpers
            include_bs = (request.query.get("include_binary_sensor") or "").strip() == "1"
            items = await async_scan_native_helpers(hass, include_binary_sensor=include_bs)
            _lg = _log_local()
            if _lg:
                _lg.info("[helper] GET 扫描辅助元素 include_binary_sensor=%s count=%d",
                         include_bs, len(items))
            return self.json({"success": True, "data": items, "count": len(items)})
        except Exception as exc:
            _LOGGER.exception("[helper] 扫描辅助元素失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class HelperExportView(_BaseDBView):
    """导出本集成已创建的辅助元素（配置 + 当前状态）。

    GET /api/ha_data_store/helper/export
    → { "success": true, "data": {schema_version, items:[{config, state_snapshot}]} }
    """

    url = "/api/ha_data_store/helper/export"

    perm_group = "db_viewer"
    name = "api:ha_data_store:helper_export"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check
        try:
            from .helper_entities import HelperManager
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            mgr = HelperManager(hass, entry_id)
            include_secrets = (request.query.get("include_secrets") or "").strip().lower() in (
                "1", "true", "yes", "on",
            )
            payload = await mgr.async_export_items(include_secrets=include_secrets)
            _lg = _log_local()
            if _lg:
                _lg.info("[helper] GET 导出辅助元素 count=%d include_secrets=%s",
                         len((payload or {}).get("items") or []), include_secrets)
            return self.json({"success": True, "data": payload})
        except Exception as exc:
            _LOGGER.exception("[helper] 导出辅助元素失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class HelperTestView(_BaseDBView):
    """测试发送网络辅助元素的一次 POST（不创建实体、不写状态）。

    POST /api/ha_data_store/helper/test
    Body: { source_type, entity_id, network, test_value? }
    """

    url = "/api/ha_data_store/helper/test"

    perm_group = "db_edit"
    name = "api:ha_data_store:helper_test"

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
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "body 必须为 JSON 对象"}, status_code=400)
        source_type = str(body.get("source_type") or "").strip()
        if source_type not in NET_SOURCE_TYPES:
            return self.json({"success": False, "error": "不支持的辅助元素类型"}, status_code=400)
        entity_id = str(body.get("entity_id") or "").strip()
        if not entity_id:
            from .helper_entities import HELPER_DOMAIN_MAP
            entity_id = f"{HELPER_DOMAIN_MAP.get(source_type, 'switch')}.test"
        # 编辑时前端请求头为 ***，从当前实体配置中取原始请求头用于测试
        existing = None
        try:
            for item in hass.data.get(DOMAIN, {}).get("helper_entities", []):
                if item.get("entity_id") == entity_id:
                    cfg = item.get("config") or {}
                    if isinstance(cfg.get("network"), dict):
                        existing = cfg.get("network")
                    break
        except Exception:  # noqa: BLE001
            existing = None
        try:
            result = await test_network_action(
                hass, source_type, entity_id, body.get("network"),
                test_value=body.get("test_value"), existing=existing,
                action_key=body.get("action_key"),
                action_value=body.get("action_value"),
            )
            lg = _log_local()
            if lg:
                lg.info("[helper] 测试发送 entity_id=%s source_type=%s ok=%s status=%s",
                        entity_id, source_type, result.get("ok"), result.get("status"))
            return self.json({"success": True, "data": result})
        except Exception as exc:
            _LOGGER.exception("[helper] 测试发送失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class HelperImportView(_BaseDBView):
    """导入辅助元素 JSON，自动创建为本集成自管实体并回填状态。

    POST /api/ha_data_store/helper/import
    Body: { "mode": "skip"|"overwrite", "items": [{config, state_snapshot}] }
    """

    url = "/api/ha_data_store/helper/import"

    perm_group = "db_edit"
    name = "api:ha_data_store:helper_import"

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
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            return self.json({"success": False, "error": "body.items 必须为数组"}, status_code=400)

        mode = (body.get("mode") or "skip").strip()
        if mode not in ("skip", "overwrite"):
            return self.json({"success": False, "error": f"mode 仅支持 skip/overwrite，收到: {mode}"}, status_code=400)

        try:
            from .helper_entities import HelperManager
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            mgr = HelperManager(hass, entry_id)
            result = await mgr.async_import_items(body, mode)
            failed = result.get("failed") or []
            _lg = _log_local()
            if _lg:
                _lg.info("[helper] POST 导入辅助元素 mode=%s total=%d imported=%d skipped=%d conflicted=%d failed=%d",
                         mode, len((body.get("items")) or []), result.get("imported", 0),
                         result.get("skipped", 0), result.get("conflicted", 0), len(failed))
            return self.json({
                "success": True,
                "data": result,
                "message": f"导入完成：新建 {result.get('imported', 0)}，跳过 {result.get('skipped', 0)}"
                           + (f"，冲突 {result.get('conflicted', 0)}" if result.get('conflicted') else "")
                           + (f"，失败 {len(failed)}" if failed else ""),
            })
        except Exception as exc:
            _LOGGER.exception("[helper] 导入辅助元素失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class HelperView(_BaseDBView):
    """列出 / 新建 / 编辑 / 删除本集成已创建的辅助元素。

    GET    /api/ha_data_store/helper        → 列出运行中辅助元素
    POST   /api/ha_data_store/helper        → 新建辅助元素
    PUT    /api/ha_data_store/helper        → 编辑辅助元素（不重建实体，保留状态）
    DELETE /api/ha_data_store/helper?entity_id= → 删除
    """

    url = "/api/ha_data_store/helper"

    perm_group = "db_edit"
    name = "api:ha_data_store:helper"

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
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "body 必须为 JSON 对象"}, status_code=400)

        entity_id = (body.get("entity_id") or "").strip()
        source_type = (body.get("source_type") or "").strip()
        if not entity_id or not source_type:
            return self.json({"success": False, "error": "缺少 entity_id / source_type"}, status_code=400)
        if not re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", entity_id):
            return self.json({"success": False, "error": "entity_id 格式非法"}, status_code=400)

        try:
            from .helper_entities import HelperManager
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            mgr = HelperManager(hass, entry_id)

            # 已存在则返回冲突
            if hass.states.get(entity_id) is not None:
                return self.json({"success": False, "error": f"实体 {entity_id} 已存在"}, status_code=409)

            config = _build_helper_config(body, entity_id, source_type)
            if isinstance(config.get("network"), dict):
                err = await validate_network_endpoints(hass, config["network"])
                if err:
                    return self.json({"success": False, "error": err}, status_code=400)
                err = await validate_network_templates(
                    hass, config["network"], source_type, entity_id)
                if err:
                    return self.json({"success": False, "error": err}, status_code=400)
            created = mgr.create_helper(config)
            _lg = _log_local()
            if _lg:
                _lg.info("[helper] POST 新建辅助元素 entity_id=%s source_type=%s",
                         entity_id, source_type)
            return self.json({"success": True, "data": {"entity_id": entity_id},
                              "message": f"已创建辅助元素 {entity_id}"})
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("[helper] 新建辅助元素失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def put(self, request: web.Request) -> web.Response:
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
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "body 必须为 JSON 对象"}, status_code=400)
        entity_id = str(body.get("entity_id") or "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "缺少 entity_id"}, status_code=400)
        items = hass.data.get(DOMAIN, {}).get("helper_entities", [])
        item = next((x for x in items if x.get("entity_id") == entity_id), None)
        if not item:
            return self.json({"success": False, "error": "辅助元素未找到"}, status_code=404)
        old_cfg = dict(item.get("config") or {})
        source_type = str(old_cfg.get("source_type") or item.get("source_type") or "")
        body_src = str(body.get("source_type") or "").strip()
        if body_src and body_src != source_type:
            return self.json({"success": False, "error": "编辑时不允许修改辅助元素类型"}, status_code=400)
        try:
            from .helper_entities import HelperManager
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            mgr = HelperManager(hass, entry_id)
            config = _build_helper_config(body, entity_id, source_type, old_cfg)
            if isinstance(config.get("network"), dict):
                err = await validate_network_endpoints(hass, config["network"])
                if err:
                    return self.json({"success": False, "error": err}, status_code=400)
                err = await validate_network_templates(
                    hass, config["network"], source_type, entity_id)
                if err:
                    return self.json({"success": False, "error": err}, status_code=400)
            mgr.update_helper(entity_id, config)
            _lg = _log_local()
            if _lg:
                _lg.info("[helper] PUT 更新辅助元素 entity_id=%s source_type=%s",
                         entity_id, source_type)
            return self.json({"success": True, "data": {"entity_id": entity_id},
                              "message": f"已更新辅助元素 {entity_id}"})
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("[helper] 更新辅助元素失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check
        items = hass.data.get(DOMAIN, {}).get("helper_entities", [])
        data = [_helper_public_item(d) for d in items]
        return self.json({"success": True, "data": data})

    async def delete(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check
        entity_id = request.query.get("entity_id", "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "缺少 entity_id 参数"}, status_code=400)
        try:
            from .helper_entities import HelperManager
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            mgr = HelperManager(hass, entry_id)
            ok = mgr.delete_helper(entity_id)
            if ok:
                _lg = _log_local()
                if _lg:
                    _lg.info("[helper] DELETE 删除辅助元素 entity_id=%s", entity_id)
                return self.json({"success": True, "message": f"辅助元素 {entity_id} 已删除"})
            return self.json({"success": False, "error": "辅助元素未找到"}, status_code=404)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
