"""指标管理 HTTP 视图：指标目录 CRUD / 表元数据 / 试运行 / 同步内置指标。"""
from __future__ import annotations

import logging

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView, _safe_error
from ...core.utils.logger import get_logger as _log_local
from .metrics import (
    delete_metric_sync,
    get_schema_catalog_sync,
    list_metrics_sync,
    sync_builtin_metrics_sync,
    test_metric_sync,
    upsert_metric_sync,
)

_LOGGER = logging.getLogger(__name__)


class MetricsListView(_BaseDBView):
    """指标目录（metrics_catalog）：列表 / 新增修改 / 删除。

    GET    /api/ha_data_store/metrics?category=&keyword=&enabled_only=1
      → {success, count, metrics: [{metric_id, name, category, source_table, ...}]}
    POST   /api/ha_data_store/metrics
      Body: 指标定义 JSON（metric_id 已存在则更新；内置指标允许改参数）
      → {success, metric: {...}}
    DELETE /api/ha_data_store/metrics?metric_id=xxx
      → {success}（内置指标不可删除，只能停用）
    """

    url = "/api/ha_data_store/metrics"

    perm_group = "db_viewer"
    name = "api:ha_data_store:metrics"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        q = request.query
        items = await self._exec_in_executor(
            hass, list_metrics_sync, db_path,
            (q.get("category", "") or "").strip(),
            (q.get("enabled_only", "") or "").strip() in ("1", "true", "yes"),
            (q.get("keyword", "") or "").strip(),
        )
        return self.json({"success": True, "count": len(items), "metrics": items})

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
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
        # 兼容：{action: "delete", metric_id: "xxx"}
        if str(body.get("action", "")).strip().lower() == "delete":
            return await self._delete(db_path, hass, str(body.get("metric_id", "")).strip())
        try:
            metric = await self._exec_in_executor(hass, upsert_metric_sync, db_path, body)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("保存指标失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        _lg = _log_local()
        if _lg:
            _lg.info("[metrics] POST 保存指标 metric_id=%s name=%s",
                     (metric or {}).get("metric_id", "") if isinstance(metric, dict) else "",
                     (metric or {}).get("name", "") if isinstance(metric, dict) else "")
        return self.json({"success": True, "metric": metric})

    async def delete(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        return await self._delete(db_path, hass, (request.query.get("metric_id", "") or "").strip())

    async def _delete(self, db_path: str, hass: HomeAssistant, metric_id: str) -> web.Response:
        if not metric_id:
            return self.json({"success": False, "error": "缺少 metric_id"}, status_code=400)
        try:
            ok = await self._exec_in_executor(hass, delete_metric_sync, db_path, metric_id)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        if not ok:
            return self.json({"success": False, "error": f"指标不存在: {metric_id}"}, status_code=404)
        _lg = _log_local()
        if _lg:
            _lg.info("[metrics] DELETE 删除指标 metric_id=%s", metric_id)
        return self.json({"success": True, "metric_id": metric_id})


class MetricsSchemaView(_BaseDBView):
    """指标管理：数据表 / 列元数据（供前端下拉选择，同时是引擎的列白名单）。

    GET /api/ha_data_store/metrics_schema
      → {success, groups: [{key, label, tables: [{table, label, time_col, entity_col,
          value_col, columns: [{name, type}]}]}]}
    """

    url = "/api/ha_data_store/metrics_schema"

    perm_group = "db_viewer"
    name = "api:ha_data_store:metrics_schema"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        groups = await self._exec_in_executor(hass, get_schema_catalog_sync, db_path)
        return self.json({"success": True, "groups": groups})


class MetricsTestView(_BaseDBView):
    """指标「试运行」：不保存定义，按传入定义 + 参数直接执行并返回 SQL。

    POST /api/ha_data_store/metrics_test
      Body: {"metric": {...定义...}, "start": "2026-09-01", "group_by": "day", ...}
      → {success, result: {rows, summary, series, sql}}
    """

    url = "/api/ha_data_store/metrics_test"

    perm_group = "db_viewer"
    name = "api:ha_data_store:metrics_test"

    _PARAM_KEYS = ("start", "end", "date", "month", "year", "room", "group_by", "agg", "order")

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为 JSON 对象"}, status_code=400)

        defn = body.get("metric") if isinstance(body.get("metric"), dict) else body
        kw = {k: str(body.get(k, "") or "").strip()
              for k in self._PARAM_KEYS if str(body.get(k, "") or "").strip()}
        try:
            kw["days"] = int(body.get("days", 0) or 0)
            kw["limit"] = int(body.get("limit", 0) or 0)
            kw["detail_limit"] = int(body.get("detail_limit", 20) or 20)
        except (TypeError, ValueError):
            return self.json({"success": False, "error": "days/limit/detail_limit 需为整数"}, status_code=400)
        kw["entities"] = [str(x).strip() for x in (body.get("entities") or []) if str(x).strip()]
        kw["filters"] = body.get("filters") if isinstance(body.get("filters"), dict) else None
        kw["detail"] = bool(body.get("detail"))

        try:
            # 注意：_exec_in_executor 只接受位置参数，关键字参数需包一层 lambda
            result = await self._exec_in_executor(
                hass, lambda: test_metric_sync(db_path, defn, **kw)
            )
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("指标试运行失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        return self.json({"success": True, "result": result})


class MetricsSyncView(_BaseDBView):
    """同步内置指标到 metrics_catalog（新建属性类型 / 结构变更后补齐指标）。

    POST /api/ha_data_store/metrics_sync
      Body: {"reset": false}
        reset=false（默认）→ 只补齐缺失的内置指标，不覆盖已有改动
        reset=true          → 按最新定义覆盖内置指标参数
      → {success, changed: N, count: 总指标数}
    """

    url = "/api/ha_data_store/metrics_sync"

    perm_group = "api_data"
    name = "api:ha_data_store:metrics_sync"

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        reset = False
        try:
            body = await request.json()
            if isinstance(body, dict):
                reset = str(body.get("reset", "")).strip().lower() in ("1", "true", "yes")
        except Exception as exc:
            _LOGGER.debug("http_api.py:9646 忽略异常: %s", exc)
        changed = await self._exec_in_executor(hass, sync_builtin_metrics_sync, db_path, reset)
        count = len(await self._exec_in_executor(hass, list_metrics_sync, db_path))
        _lg = _log_local()
        if _lg:
            _lg.info("[metrics] POST 同步内置指标 reset=%s changed=%d count=%d",
                     bool(reset), changed, count)
        return self.json({"success": True, "changed": changed, "count": count})
