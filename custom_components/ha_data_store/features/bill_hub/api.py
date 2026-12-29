"""个人账单独立采集 HTTP 视图。

路由：
  GET/POST/DELETE /api/ha_data_store/billhub/users     用户（每用户一个 token）
  GET/POST/DELETE /api/ha_data_store/billhub/sources   数据源（实体 + 字段映射）
  GET  /api/ha_data_store/billhub/columns                personal_bills 可映射列清单
  POST /api/ha_data_store/billhub/ingest/{token}         POST 上报（按 token 定位用户）
  POST /api/ha_data_store/billhub/rebuild                数据维护（日汇总回填）
  GET  /api/ha_data_store/billhub/ui.js                  db_viewer 外部 JS
"""
from __future__ import annotations

import json
import logging
import os
from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView
from ...core.utils.logger import get_logger as _log_local
from .personal_bill import _BILL_WRITE_COLS, _insert_rows_sync
from . import store

_LOGGER = logging.getLogger(__name__)

UI_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "billhub.js")

# 字段映射的默认建议（源字段名 → personal_bills 列名）；用户可在 UI 逐字段改
DEFAULT_MAP = {
    "bill_time": "bill_time", "time": "bill_time", "datetime": "bill_time",
    "date": "bill_time", "ts": "bill_time",
    "source": "source", "category": "category", "amount": "amount",
    "money": "amount", "price": "amount", "total": "amount",
    "direction": "direction", "type": "direction",
    "pay_method": "pay_method", "method": "pay_method",
    "counterparty": "counterparty", "peer": "counterparty", "shop": "counterparty",
    "bill_no": "bill_no", "no": "bill_no", "order_no": "bill_no",
    "product": "product", "goods": "product", "item": "product",
    "remark": "remark", "note": "note", "memo": "remark",
    "status": "status", "province": "province", "city": "city",
    "location": "location", "place": "location",
    "lon": "lon", "lat": "lat", "lng": "lon",
}


def _err(msg: str, status: int = 400) -> web.Response:
    """错误出口（api_base 里没有 _err，各模块自己定义）。"""
    return web.json_response(
        {"success": False, "error": msg},
        status=status,
        dumps=lambda obj: json.dumps(obj, ensure_ascii=False),
    )


def map_record(raw: dict, mapping: dict, person_key: str = "") -> dict:
    """按字段映射把源记录转成 personal_bills 行。

    · 映射表里显式指定的优先
    · 没指定的按 DEFAULT_MAP 猜（猜不到就丢弃该字段）
    · person_key 由调用方按 token/用户注入
    """
    out: dict = {}
    for k, v in raw.items():
        target = mapping.get(k)
        if target is None:
            target = DEFAULT_MAP.get(str(k).strip().lower())
        if target:
            out[target] = v
    if person_key:
        out["person_key"] = person_key
    return out


def normalize_records(payload, mapping: dict, person_key: str = "") -> list[dict]:
    records = payload.get("records") if isinstance(payload, dict) else payload
    if isinstance(records, dict):
        records = [records]
    if not isinstance(records, list):
        return []
    out = []
    for r in records:
        if not isinstance(r, dict):
            continue
        rec = map_record(r, mapping, person_key)
        if str(rec.get("bill_time") or "").strip():
            out.append(rec)
    return out


class BillHubUsersView(_BaseDBView):
    """GET/POST/DELETE /api/ha_data_store/billhub/users"""

    url = "/api/ha_data_store/billhub/users"

    perm_group = "sensitive_config"
    name = "api:ha_data_store:billhub_users"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        rows = await self._exec_in_executor(hass, store.list_users, self._db_path, True)
        return self.json({"success": True, "items": rows})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return _err("请求体不是合法 JSON")
        if not isinstance(body, dict):
            body = {}
        result = await self._exec_in_executor(hass, store.save_user, self._db_path, body)
        _lg = _log_local()
        if _lg:
            _lg.info("[billhub] POST 保存用户 person_key=%s ok=%s",
                     str(body.get("person_key") or (result or {}).get("person_key") or ""),
                     bool((result or {}).get("success")))
        return self.json(result, 200 if result.get("success") else 400)

    async def delete(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        pk = str(request.query.get("person_key") or "").strip()
        if not pk:
            return _err("缺少 person_key")
        result = await self._exec_in_executor(hass, store.delete_user, self._db_path, pk)
        _lg = _log_local()
        if _lg:
            _lg.info("[billhub] DELETE 删除用户 person_key=%s ok=%s",
                     pk, bool((result or {}).get("success")))
        return self.json(result)


class BillHubSourcesView(_BaseDBView):
    """GET/POST/DELETE /api/ha_data_store/billhub/sources"""

    url = "/api/ha_data_store/billhub/sources"

    perm_group = "db_edit"
    name = "api:ha_data_store:billhub_sources"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        pk = str(request.query.get("person_key") or "").strip()
        rows = await self._exec_in_executor(hass, store.list_sources, self._db_path, pk)
        return self.json({"success": True, "items": rows})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return _err("请求体不是合法 JSON")
        if not isinstance(body, dict):
            body = {}
        result = await self._exec_in_executor(hass, store.save_source, self._db_path, body)
        if result.get("success"):
            # 配置变了 → 重载采集器（重新订阅实体、刷新间隔调度）
            try:
                from . import entities as _ents
                await _ents.async_reload(hass, self._db_path)
            except Exception:
                pass
        _lg = _log_local()
        if _lg:
            _lg.info("[billhub] POST 保存数据源 id=%s person_key=%s entity=%s ok=%s",
                     (result or {}).get("id", ""), str(body.get("person_key") or ""),
                     str(body.get("entity_id") or ""), bool((result or {}).get("success")))
        return self.json(result, 200 if result.get("success") else 400)

    async def delete(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            sid = int(request.query.get("id") or 0)
        except ValueError:
            return _err("缺少 id")
        result = await self._exec_in_executor(hass, store.delete_source, self._db_path, sid)
        _lg = _log_local()
        if _lg:
            _lg.info("[billhub] DELETE 删除数据源 id=%s ok=%s",
                     sid, bool((result or {}).get("success")))
        return self.json(result)


class BillHubColumnsView(_BaseDBView):
    """GET /api/ha_data_store/billhub/columns — 可映射的目标列清单。"""

    url = "/api/ha_data_store/billhub/columns"

    perm_group = "db_viewer"
    name = "api:ha_data_store:billhub_columns"

    async def get(self, request: web.Request) -> web.Response:
        return self.json({
            "success": True,
            "columns": list(_BILL_WRITE_COLS),
            "default_map": DEFAULT_MAP,
        })


class BillHubIngestView(_BaseDBView):
    """POST /api/ha_data_store/billhub/ingest/{token} — 按 token 定位用户后写入。

    ⚠️ 与个人健康完全一致的安全口径：
      · **必须带全局 API Key**（`_check_api_enabled`）——key 才是写凭证；
      · 用户 token 只负责**归属**（定位写入哪个 person_key），单独持有 token 不能写。
    """

    url = "/api/ha_data_store/billhub/ingest/{token}"

    perm_group = "api_data"
    name = "api:ha_data_store:billhub_ingest"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        # 外网安全：必须带全局 API Key；用户 token 只负责归属，不单独作为写凭证
        if (resp := self._check_api_enabled(request)):
            return resp
        token = str(request.match_info.get("token") or "").strip()
        if not token:
            return _err("缺少 token")
        user = await self._exec_in_executor(hass, store.get_user_by_token, self._db_path, token)
        if not user:
            return _err("上报地址无效", 404)
        if not user.get("enabled"):
            return _err("该用户已停用", 403)
        try:
            body = await request.json()
        except Exception:
            return _err("请求体需为 JSON")
        person_key = str(user.get("person_key") or "")
        # 合并该用户所有数据源的字段映射（后配的覆盖先配的）
        mapping: dict = {}
        srcs = await self._exec_in_executor(
            hass, store.list_sources, self._db_path, person_key)
        for s in srcs:
            if s.get("enabled"):
                mapping.update(s.get("field_mapping") or {})
        records = normalize_records(body, mapping, person_key)
        if not records:
            return _err("没有有效的账单记录（需含 bill_time）")
        ids = await self._exec_in_executor(hass, _insert_rows_sync, self._db_path, records)
        await self._exec_in_executor(
            hass, store.mark_user_post, self._db_path, person_key, request.remote)
        _lg = _log_local()
        if _lg:
            _lg.info("[billhub] POST 上报 person=%s received=%d inserted=%d",
                     person_key, len(records), len(ids))
        return self.json({
            "success": True, "inserted": len(ids),
            "person": user.get("name"), "person_key": person_key,
        })


class BillHubUserTokenView(_BaseDBView):
    """POST /api/ha_data_store/billhub/users/token — 重置用户上报地址（token）。"""

    url = "/api/ha_data_store/billhub/users/token"

    perm_group = "sensitive_config"
    name = "api:ha_data_store:billhub_user_token"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        person = str(body.get("person") or body.get("person_key") or "").strip()
        if not person:
            return _err("缺少 person")
        token = await self._exec_in_executor(hass, store.rotate_token, self._db_path, person)
        if not token:
            return _err(f"用户「{person}」不存在", 404)
        _lg = _log_local()
        if _lg:
            _lg.info("[billhub] POST 重置上报地址 person=%s", person)
        return self.json({"success": True, "person": person, "token": token})


class BillHubRebuildView(_BaseDBView):
    """POST /api/ha_data_store/billhub/rebuild — 数据维护（日汇总回填）"""

    url = "/api/ha_data_store/billhub/rebuild"

    perm_group = "db_edit"
    name = "api:ha_data_store:billhub_rebuild"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        from ..daily_agg.daily_agg import rebuild_all, refresh_bill_days
        days_raw = body.get("days") or ""
        days = [str(x).strip()[:10] for x in (
            days_raw.split(",") if isinstance(days_raw, str) else (days_raw or [])
        ) if str(x).strip()]
        if days:
            result = await self._exec_in_executor(
                hass, refresh_bill_days, self._db_path, days)
            _lg = _log_local()
            if _lg:
                _lg.info("[billhub] POST 重建账单日表 days=%d", len(days))
            return self.json({"success": True, "bill": result})
        result = await self._exec_in_executor(
            hass, rebuild_all, self._db_path, "bill",
            str(body.get("start") or "").strip(), str(body.get("end") or "").strip())
        _lg = _log_local()
        if _lg:
            _lg.info("[billhub] POST 重建账单日表 start=%s end=%s",
                     str(body.get("start") or "-"), str(body.get("end") or "-"))
        return self.json(result)


class BillHubUiView(_BaseDBView):
    """GET /api/ha_data_store/billhub/ui.js — db_viewer 外部 JS"""

    url = "/api/ha_data_store/billhub/ui.js"

    perm_group = "bootstrap"
    name = "api:ha_data_store:billhub_ui"
    requires_auth = False
    auth_public = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            text = await hass.async_add_executor_job(
                lambda: open(UI_FILE, encoding="utf-8").read())
        except OSError:
            text = "/* billhub ui missing */"
        return web.Response(
            text=text, content_type="application/javascript",
            headers={"Cache-Control": "no-cache",
                     "X-Content-Type-Options": "nosniff"},
        )


class BillHubSettingsView(_BaseDBView):
    """账单模块独立设置：账单日表 footprint_bill_daily 是否自动刷新。"""

    url = "/api/ha_data_store/billhub/settings"
    perm_group = "db_edit"
    name = "api:ha_data_store:billhub_settings"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        from ..daily_agg.daily_agg import get_bill_auto_refresh
        val = await self._exec_in_executor(hass, get_bill_auto_refresh, self._db_path)
        return self.json({"success": True, "auto_daily_refresh": bool(val)})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict) or "auto_daily_refresh" not in body:
            return self.json({"success": False, "error": "缺少 auto_daily_refresh"}, status_code=400)
        raw = body.get("auto_daily_refresh")
        enabled = str(raw).strip().lower() in ("1", "true", "yes", "on") if isinstance(raw, str) else bool(raw)
        from ..daily_agg.daily_agg import set_bill_auto_refresh
        saved = await self._exec_in_executor(
            hass, set_bill_auto_refresh, self._db_path, enabled)
        _LOGGER.info("[bill] 自动刷新账单日表已%s", "开启" if saved else "关闭")
        _lg = _log_local()
        if _lg:
            _lg.info("[billhub] POST 保存设置 auto_daily_refresh=%s", bool(saved))
        return self.json({
            "success": True,
            "auto_daily_refresh": bool(saved),
            "message": "已开启：账单写入/更新后自动刷新 footprint_bill_daily"
                       if saved else "已关闭：新数据仅写源表，需在数据维护中手动回填账单日表",
        })


def register_views(hass: HomeAssistant, db_path: str) -> None:
    for cls in (
        BillHubUsersView, BillHubSourcesView, BillHubColumnsView,
        BillHubIngestView, BillHubUserTokenView, BillHubRebuildView,
        BillHubSettingsView, BillHubUiView,
    ):
        hass.http.register_view(cls(db_path))
