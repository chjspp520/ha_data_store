"""个人健康 HTTP 视图。

路由前缀统一 /api/ha_data_store/ph：
- POST /ph/post/{token}     每人独立上报
- GET  /ph?type=ph_*        查询
- GET/POST/DELETE /ph/users 用户管理（db_viewer 同源）
- POST /ph/users/token      重置上报地址
- GET/POST /ph/metrics      指标字典
- POST /ph/rebuild          重建日汇总
- GET  /ph/ui.js            db_viewer 静态 UI
"""
from __future__ import annotations

import logging
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView, _get_client_ip, _safe_error
from ...core.utils.logger import get_logger as _log_local
from ...const import DOMAIN
from . import store

_LOGGER = logging.getLogger(__name__)

UI_FILE = Path(__file__).parent / "static" / "health.js"

# 正常范围重算任务状态（单进程、同一时间只允许一个任务）
_REF_REBUILD_STATE: dict[str, Any] = {
    "running": False, "total": 0, "done": 0, "updated": 0, "skipped": 0,
    "age_updated": 0, "refresh_age": False,
    "scope": "", "person": "", "metric": "", "from": "", "to": "",
    "started_at": "", "finished_at": "", "error": "",
}


class HealthPingView(_BaseDBView):
    """临时：POST /api/ha_data_store/ph/ping，验证健康模块 POST 路由是否正常。"""

    url = "/api/ha_data_store/ph/ping"

    perm_group = "api_data"
    name = "api:ha_data_store:ph_ping"
    auth_public = True  # 只回 pong，不含任何数据

    async def post(self, request: web.Request) -> web.Response:
        return web.json_response({"success": True, "pong": True})


class HealthIngestView(_BaseDBView):
    """POST /api/ha_data_store/ph/post/{token} — 用户 token + 全局 API Key 双凭证。"""

    url = "/api/ha_data_store/ph/post/{token}"

    perm_group = "api_data"
    name = "api:ha_data_store:ph_ingest"

    async def post(self, request: web.Request, token: str = "") -> web.Response:
        # HA 会把路径参数作为关键字参数传入；必须显式接收 token，
        # 否则调用阶段就 TypeError（通用 500），根本进不到函数体。
        try:
            return await self._post(request, token)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] 上报未捕获异常")
            # 纯文本兜底：排除 JSON 序列化/contextvar 再次抛异常的可能
            return web.Response(
                text="服务器内部错误，详情请查看本地日志", status=500
            )

    async def _post(self, request: web.Request, token: str = "") -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        # 外网安全：必须带全局 API Key；用户 token 只负责归属，不单独作为写凭证
        if (resp := self._check_api_enabled(request)):
            return resp
        token = (token or request.match_info.get("token") or "").strip()
        if not token:
            return self.json({"success": False, "error": "缺少 token"}, status_code=400)
        try:
            user = await self._exec_in_executor(
                hass, store.get_user_by_token, self._db_path, token
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] token 查询异常")
            return self.json(
                {"success": False, "error": _safe_error(exc)},
                status_code=500,
            )
        if not user:
            return self.json({"success": False, "error": "上报地址无效"}, status_code=404)
        if not user.get("enabled"):
            return self.json({"success": False, "error": "该用户已停用"}, status_code=403)

        try:
            payload = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(payload, (dict, list)):
            return self.json({"success": False, "error": "请求体需为对象或数组"}, status_code=400)

        defer = str(request.query.get("defer_rollup") or "").lower() in ("1", "true", "yes")
        source_default = "shortcut"
        if isinstance(payload, dict) and payload.get("source"):
            source_default = str(payload.get("source"))
        person_key = user["person_key"]

        def _run() -> dict:
            return store.ingest_batch(
                self._db_path, person_key, payload,
                source_default=source_default, defer_rollup=defer, rebuild=True,
            )

        try:
            result = await self._exec_in_executor(hass, _run)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] 上报失败 person=%s", person_key)
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        try:
            ip = _get_client_ip(request)
            await self._exec_in_executor(hass, store.touch_user_post, self._db_path, person_key, ip)
        except Exception:
            pass

        # 通知实体刷新（必须在事件循环里）
        manager = hass.data.get(DOMAIN, {}).get("health_manager")
        if manager is not None and not defer:
            try:
                manager.notify_person(person_key)
            except Exception:
                _LOGGER.debug("[ph] 实体刷新通知失败", exc_info=True)

        # 自动回填坐标：只对本次涉及的日期，后台执行，不阻塞上报
        if user.get("auto_geo") and not defer:
            days = result.get("dates_recomputed") or []
            if days:
                hass.async_create_background_task(
                    self._auto_geo(hass, days), f"ph_auto_geo_{person_key}"
                )

        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 上报 person=%s received=%s inserted=%s updated=%s ignored=%s deduped=%s",
                     person_key, result.get("received"), result.get("inserted"),
                     result.get("updated"), result.get("ignored"), result.get("deduped"))
        return self.json({"success": True, "person": user.get("name"), **result})

    async def _auto_geo(self, hass: HomeAssistant, days: list[str]) -> None:
        try:
            from . import geo
            await hass.async_add_executor_job(geo.auto_fill_days, self._db_path, days)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("[ph] 自动回填坐标失败", exc_info=True)


class HealthIngestAltView(HealthIngestView):
    """备用上报路径：/api/ha_data_store/ph/ingest/{token}。

    与 /post/ 同一套处理代码，用于绕过旧路径在 HA 路由层的异常；
    验证稳定后可把管理页生成的地址切到这里。
    """

    url = "/api/ha_data_store/ph/ingest/{token}"

    perm_group = "api_data"
    name = "api:ha_data_store:ph_ingest_alt"


class HealthQueryView(_BaseDBView):
    """GET|POST /api/ha_data_store/ph?type=ph_xxx"""

    url = "/api/ha_data_store/ph"

    perm_group = "api_data"
    name = "api:ha_data_store:ph_query"

    async def _handle(self, request: web.Request) -> web.Response:
        # 外部卡片带 key；db_viewer 同源管理页免 key（与 users/metrics 一致）
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        params: dict[str, Any] = {k: v for k, v in request.query.items()}
        if request.method == "POST":
            try:
                body = await request.json()
                if isinstance(body, dict):
                    for k, v in body.items():
                        # query 参数优先，避免 body 覆盖 type 绕过接口级 Key 授权
                        if k in request.query:
                            continue
                        params[k] = v
            except Exception:
                pass
        qtype = str(params.get("type") or "").strip().lower()
        if not qtype:
            return self.json({"success": False, "error": "缺少 type 参数"}, status_code=400)
        try:
            result = await self._exec_in_executor(
                hass, store.run_query, self._db_path, qtype, params
            )
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] 查询失败 type=%s", qtype)
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        return self.json(result)

    async def get(self, request: web.Request) -> web.Response:
        return await self._handle(request)

    async def post(self, request: web.Request) -> web.Response:
        return await self._handle(request)


class HealthUsersView(_BaseDBView):
    """用户管理：GET 列表 / POST 新建或编辑 / DELETE 删除（只删用户，样本保留）。"""

    url = "/api/ha_data_store/ph/users"

    perm_group = "sensitive_config"
    name = "api:ha_data_store:ph_users"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        with_token = str(request.query.get("with_token") or "").lower() in ("1", "true", "yes")
        users = await self._exec_in_executor(
            hass, lambda: store.list_users(self._db_path, with_token=with_token)
        )
        return self.json({"success": True, "users": users})

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为对象"}, status_code=400)
        try:
            user = await self._exec_in_executor(hass, store.upsert_user, self._db_path, body)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] 保存用户失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        manager = hass.data.get(DOMAIN, {}).get("health_manager")
        if manager is not None:
            try:
                await manager.async_reload()
            except Exception:
                _LOGGER.debug("[ph] 用户实体重载失败", exc_info=True)
        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 保存用户 person=%s name=%s",
                     (user or {}).get("person_key", ""), (user or {}).get("name", ""))
        return self.json({"success": True, "user": user})

    async def delete(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        person = str(request.query.get("person") or "").strip()
        if not person:
            return self.json({"success": False, "error": "缺少 person"}, status_code=400)
        ok = await self._exec_in_executor(hass, store.delete_user, self._db_path, person)
        manager = hass.data.get(DOMAIN, {}).get("health_manager")
        if manager is not None:
            try:
                await manager.async_reload()
            except Exception:
                _LOGGER.debug("[ph] 删除用户后实体重载失败", exc_info=True)
        _lg = _log_local()
        if _lg:
            _lg.info("[health] DELETE 删除用户 person=%s ok=%s", person, bool(ok))
        return self.json({"success": bool(ok), "person": person})


class HealthUserTokenView(_BaseDBView):
    """POST /api/ha_data_store/ph/users/token — 重置上报地址。"""

    url = "/api/ha_data_store/ph/users/token"

    perm_group = "sensitive_config"
    name = "api:ha_data_store:ph_user_token"

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        person = str((body or {}).get("person") or "").strip()
        if not person:
            return self.json({"success": False, "error": "缺少 person"}, status_code=400)
        token = await self._exec_in_executor(hass, store.rotate_token, self._db_path, person)
        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 重置上报地址 person=%s", person)
        return self.json({"success": True, "person": person, "token": token})


class HealthMetricsView(_BaseDBView):
    """GET/POST /api/ha_data_store/ph/metrics — 指标字典。"""

    url = "/api/ha_data_store/ph/metrics"

    perm_group = "api_data"
    name = "api:ha_data_store:ph_metrics"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        enabled_raw = str(request.query.get("enabled") or "")
        enabled = None if enabled_raw in ("", "all") else enabled_raw in ("1", "true")
        rows = await self._exec_in_executor(
            hass, lambda: store.list_metrics(self._db_path, enabled=enabled)
        )
        return self.json({"success": True, "metrics": rows})

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为对象"}, status_code=400)
        try:
            row = await self._exec_in_executor(hass, store.update_metric, self._db_path, body)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] 更新指标失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 保存指标 metric=%s enabled=%s",
                     (row or {}).get("metric_key", ""), (row or {}).get("enabled", ""))
        return self.json({"success": True, "metric": row})

    async def delete(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        metric = str(request.query.get("metric") or "").strip()
        if not metric:
            return self.json({"success": False, "error": "缺少 metric"}, status_code=400)
        try:
            result = await self._exec_in_executor(hass, store.delete_metric, self._db_path, metric)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] 删除指标失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        _lg = _log_local()
        if _lg:
            _lg.info("[health] DELETE 删除指标 metric=%s", metric)
        return self.json(result)


class HealthMetricRefsView(_BaseDBView):
    """GET/POST /api/ha_data_store/ph/metrics/refs — 阈值矩阵。"""

    url = "/api/ha_data_store/ph/metrics/refs"

    perm_group = "api_data"
    name = "api:ha_data_store:ph_metric_refs"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        metric = str(request.query.get("metric") or "").strip() or None
        rows = await self._exec_in_executor(hass, store.list_metric_refs, self._db_path, metric)
        return self.json({"success": True, "refs": rows})

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为对象"}, status_code=400)
        try:
            result = await self._exec_in_executor(
                hass, store.save_metric_refs, self._db_path,
                str(body.get("metric_key") or ""), body.get("refs") or [],
            )
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] 保存阈值失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 保存阈值 metric=%s refs=%d",
                     str(body.get("metric_key") or ""),
                     len(body.get("refs") or []) if isinstance(body.get("refs"), list) else 0)
        return self.json(result)


class HealthMetricCreateView(_BaseDBView):
    """POST /api/ha_data_store/ph/metrics/create — 新增指标。"""

    url = "/api/ha_data_store/ph/metrics/create"

    perm_group = "db_edit"
    name = "api:ha_data_store:ph_metric_create"

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为对象"}, status_code=400)
        try:
            row = await self._exec_in_executor(hass, store.create_metric, self._db_path, body)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] 新增指标失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 新增指标 metric=%s name=%s",
                     (row or {}).get("metric_key", ""), (row or {}).get("name", ""))
        return self.json({"success": True, "metric": row})


class HealthDedupeView(_BaseDBView):
    """POST /api/ha_data_store/ph/dedupe — 清理历史重复样本并重建日汇总。"""

    url = "/api/ha_data_store/ph/dedupe"

    perm_group = "db_edit"
    name = "api:ha_data_store:ph_dedupe"

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        person = str(body.get("person") or "").strip() or None
        start = str(body.get("from") or body.get("start") or "").strip() or None
        end = str(body.get("to") or body.get("end") or "").strip() or None
        result = await self._exec_in_executor(
            hass, store.dedupe_samples, self._db_path, person, start, end
        )
        if person:
            manager = hass.data.get(DOMAIN, {}).get("health_manager")
            if manager is not None:
                try:
                    manager.notify_person(person)
                except Exception:
                    pass
        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 去重 person=%s start=%s end=%s",
                     person or "-", start or "-", end or "-")
        return self.json(result)


class HealthRebuildView(_BaseDBView):
    """POST /api/ha_data_store/ph/rebuild — 按范围重建日汇总。"""

    url = "/api/ha_data_store/ph/rebuild"

    perm_group = "db_edit"
    name = "api:ha_data_store:ph_rebuild"

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        person = str(body.get("person") or "").strip()
        if not person:
            return self.json({"success": False, "error": "缺少 person"}, status_code=400)
        start = str(body.get("from") or body.get("start") or "").strip() or None
        end = str(body.get("to") or body.get("end") or "").strip() or None
        metric = str(body.get("metric") or "").strip()
        result = await self._exec_in_executor(
            hass, store.rebuild_daily, self._db_path, person, start, end,
            [metric] if metric else None,
        )
        manager = hass.data.get(DOMAIN, {}).get("health_manager")
        if manager is not None:
            try:
                manager.notify_person(person)
            except Exception:
                pass
        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 重建日汇总 person=%s metric=%s start=%s end=%s",
                     person, metric or "-", start or "-", end or "-")
        return self.json(result)


class HealthRefRebuildView(_BaseDBView):
    """POST /api/ha_data_store/ph/ref_rebuild — 按当前规则重算 ref_status。

    参数：person? metric? from? to? scope=stale|empty|all
    后台分批执行，GET /ph/ref_rebuild 看进度；同一时间只允许一个任务。
    """

    url = "/api/ha_data_store/ph/ref_rebuild"

    perm_group = "db_edit"
    name = "api:ha_data_store:ph_ref_rebuild"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        return self.json({"success": True, "task": dict(_REF_REBUILD_STATE)})

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if _REF_REBUILD_STATE.get("running"):
            return self.json(
                {"success": False, "error": "已有重算任务在运行", "task": dict(_REF_REBUILD_STATE)},
                status_code=409,
            )
        person = str(body.get("person") or "").strip()
        metric = str(body.get("metric") or "").strip()
        start = str(body.get("from") or body.get("start") or "").strip()
        end = str(body.get("to") or body.get("end") or "").strip()
        scope = str(body.get("scope") or "stale").strip().lower()
        if scope not in ("stale", "empty", "all"):
            scope = "stale"
        refresh_age = bool(body.get("refresh_age"))
        _REF_REBUILD_STATE.update({
            "running": True, "total": 0, "done": 0, "updated": 0, "skipped": 0,
            "age_updated": 0, "refresh_age": refresh_age,
            "scope": scope, "person": person, "metric": metric,
            "from": start, "to": end, "error": "",
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": "",
        })

        def progress(done: int, total: int) -> None:
            _REF_REBUILD_STATE["done"] = int(done)
            _REF_REBUILD_STATE["total"] = int(total)

        job = partial(
            store.rebuild_ref_status,
            self._db_path,
            person=person or None,
            metric=metric or None,
            start_date=start or None,
            end_date=end or None,
            scope=scope,
            refresh_age=refresh_age,
            progress=progress,
        )

        async def _run() -> None:
            try:
                result = await hass.async_add_executor_job(job)
                _REF_REBUILD_STATE.update({
                    "total": int(result.get("total") or 0),
                    "updated": int(result.get("updated") or 0),
                    "skipped": int(result.get("skipped") or 0),
                    "age_updated": int(result.get("age_updated") or 0),
                })
            except Exception as exc:  # noqa: BLE001
                _LOGGER.exception("[ph] 重算 ref_status 失败")
                _REF_REBUILD_STATE["error"] = _safe_error(exc)
            finally:
                _REF_REBUILD_STATE["running"] = False
                _REF_REBUILD_STATE["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        hass.async_create_task(_run())
        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 重算参考状态 scope=%s person=%s metric=%s from=%s to=%s",
                     scope, person or "-", metric or "-", start or "-", end or "-")
        return self.json({"success": True, "started": True, "task": dict(_REF_REBUILD_STATE)})


class HealthSourcesView(_BaseDBView):
    """GET/POST/DELETE /api/ha_data_store/ph/sources — 用户实体数据源。"""

    url = "/api/ha_data_store/ph/sources"

    perm_group = "api_data"
    name = "api:ha_data_store:ph_sources"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        person = str(request.query.get("person") or "").strip() or None
        rows = await self._exec_in_executor(hass, store.list_sources, self._db_path, person)
        return self.json({"success": True, "sources": rows})

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为对象"}, status_code=400)
        try:
            row = await self._exec_in_executor(hass, store.upsert_source, self._db_path, body)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] 保存数据源失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        manager = await self._reload_sources(hass)
        # 保存后立刻按当前实体值采集一次，不必等状态变化
        if manager is not None:
            try:
                await manager.async_collect_person(str(body.get("person_key") or ""))
            except Exception:  # noqa: BLE001
                _LOGGER.debug("[ph] 数据源首次采集失败", exc_info=True)
        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 保存数据源 person=%s entity=%s",
                     (row or {}).get("person_key", body.get("person_key", "")),
                     (row or {}).get("entity_id", ""))
        return self.json({"success": True, "source": row})

    async def delete(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        raw = str(request.query.get("id") or "").strip()
        if not raw.isdigit():
            return self.json({"success": False, "error": "缺少 id"}, status_code=400)
        result = await self._exec_in_executor(hass, store.delete_source, self._db_path, int(raw))
        await self._reload_sources(hass)
        _lg = _log_local()
        if _lg:
            _lg.info("[health] DELETE 删除数据源 id=%s", raw)
        return self.json(result)

    async def _reload_sources(self, hass: HomeAssistant) -> None:
        manager = hass.data.get(DOMAIN, {}).get("health_source_manager")
        if manager is not None:
            try:
                await manager.async_reload()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("[ph] 数据源重载失败", exc_info=True)
        return manager


class HealthReplaceRulesView(_BaseDBView):
    """GET/POST/DELETE /ph/replace_rules — 覆盖上传规则（按用户+指标）。"""

    url = "/api/ha_data_store/ph/replace_rules"

    perm_group = "db_edit"
    name = "api:ha_data_store:ph_replace_rules"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        person = str(request.query.get("person") or "").strip() or None
        rules = await self._exec_in_executor(
            hass, lambda: store.list_replace_rules(self._db_path, person)
        )
        archived = await self._exec_in_executor(
            hass, lambda: store.list_archived(self._db_path, person)
        )
        return self.json({"success": True, "rules": rules, "archived": archived})

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为对象"}, status_code=400)
        try:
            rule = await self._exec_in_executor(
                hass, store.upsert_replace_rule, self._db_path, body
            )
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] 保存覆盖规则失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 保存覆盖规则 person=%s metric=%s",
                     (rule or {}).get("person_key", ""), (rule or {}).get("metric_key", ""))
        return self.json({"success": True, "rule": rule})

    async def delete(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        raw = str(request.query.get("id") or "").strip()
        if not raw.isdigit():
            return self.json({"success": False, "error": "缺少 id"}, status_code=400)
        result = await self._exec_in_executor(
            hass, store.delete_replace_rule, self._db_path, int(raw)
        )
        _lg = _log_local()
        if _lg:
            _lg.info("[health] DELETE 删除覆盖规则 id=%s", raw)
        return self.json(result)


class HealthReplaceRestoreView(_BaseDBView):
    """POST /ph/replace_restore — 回滚最近一次覆盖删除（或指定 batch_id）。"""

    url = "/api/ha_data_store/ph/replace_restore"

    perm_group = "db_edit"
    name = "api:ha_data_store:ph_replace_restore"

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        person = str(body.get("person") or body.get("person_key") or "").strip()
        metric = str(body.get("metric") or body.get("metric_key") or "").strip()
        if not person or not metric:
            return self.json(
                {"success": False, "error": "person / metric 必填"}, status_code=400
            )
        batch_id = str(body.get("batch_id") or "").strip() or None
        try:
            result = await self._exec_in_executor(
                hass, store.restore_archived, self._db_path, person, metric,
                batch_id=batch_id,
            )
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[ph] 回滚覆盖删除失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        manager = hass.data.get(DOMAIN, {}).get("health_manager")
        if manager is not None and result.get("restored"):
            try:
                manager.notify_person(person)
            except Exception:
                pass
        _lg = _log_local()
        if _lg:
            _lg.info("[health] POST 回滚覆盖删除 person=%s metric=%s restored=%s",
                     person, metric, result.get("restored"))
        return self.json(result)


class HealthUiView(_BaseDBView):
    """GET /api/ha_data_store/ph/ui.js — db_viewer 的外部 JS（不含敏感数据）。"""

    url = "/api/ha_data_store/ph/ui.js"

    perm_group = "bootstrap"
    name = "api:ha_data_store:ph_ui"
    requires_auth = False
    auth_public = True  # 只是 JS 源码，无业务数据；页面用 <script src> 加载

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            # 静态文件必须走 executor：事件循环里 read_text 会触发 HA 阻塞告警
            text = await hass.async_add_executor_job(UI_FILE.read_text, "utf-8")
        except OSError:
            text = "/* health ui missing */"
        return web.Response(
            text=text,
            content_type="application/javascript",
            headers={"Cache-Control": "no-cache",
                     "X-Content-Type-Options": "nosniff"},
        )


def register_views(hass: HomeAssistant, db_path: str) -> None:
    hass.http.register_view(HealthPingView(db_path))
    hass.http.register_view(HealthIngestView(db_path))
    hass.http.register_view(HealthIngestAltView(db_path))
    hass.http.register_view(HealthQueryView(db_path))
    hass.http.register_view(HealthUsersView(db_path))
    hass.http.register_view(HealthUserTokenView(db_path))
    hass.http.register_view(HealthMetricsView(db_path))
    hass.http.register_view(HealthMetricRefsView(db_path))
    hass.http.register_view(HealthMetricCreateView(db_path))
    hass.http.register_view(HealthSourcesView(db_path))
    hass.http.register_view(HealthReplaceRulesView(db_path))
    hass.http.register_view(HealthReplaceRestoreView(db_path))
    hass.http.register_view(HealthDedupeView(db_path))
    hass.http.register_view(HealthRebuildView(db_path))
    hass.http.register_view(HealthRefRebuildView(db_path))
    hass.http.register_view(HealthUiView(db_path))
