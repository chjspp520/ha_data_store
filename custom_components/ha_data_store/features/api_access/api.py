"""API 和权限页 HTTP 视图：接口目录/权限矩阵/API Key/自定义路由/查询构造器/接口管理。"""
from __future__ import annotations

import json
import logging
import re
import secrets
import sqlite3
from datetime import datetime
from typing import Any

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import (
    DEFAULT_TIMEZONE,
    DOMAIN,
    TABLE_API_ENDPOINTS,
    TABLE_API_KEYS,
    TABLE_API_SETTINGS,
    TABLE_CUSTOM_ROUTES,
)
from ...core.api_base import (
    _BaseDBView,
    _check_remote_allowed,
    _check_sql_internal_tables,
    _get_client_ip,
    _get_local_iso,
    _make_admin_token,
    _safe_error,
    ensure_security_storage,
    hash_api_key,
    hash_password,
    revoke_admin_sessions,
)
from ...core.security import auth_code as _ac
from ...core.security import db as _sec_db
from ...core.security import permissions as _pm
from ...core.security import settings_cache as _settings_cache
from ...core.security.http_auth import _admin_auth_error, _audit_log, _unlock_binding
from ..api_catalog import api_catalog as _api_catalog
from ..query.query_builder import (
    _bv2_execute,
    _bv2_param_schema,
    _bv2_validate,
    _builder_catalog,
    _coerce_param_value,
    _compile_builder_query,
    _route_sql_limit_guard,
)

_LOGGER = logging.getLogger(__name__)

_DANGEROUS_KEYWORDS = ("DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "CREATE", "TRUNCATE", "EXEC", "EXECUTE")
_SOURCE_MANUAL = "manual"
_SOURCE_BUILDER = "builder"


_DANGEROUS_KEYWORDS = ("DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "CREATE", "TRUNCATE", "EXEC", "EXECUTE")


_SOURCE_MANUAL = "manual"


_SOURCE_BUILDER = "builder"


def _ext_valid_name(name: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_\-]{0,63}", name or ""))


def _ext_load_def(db_path: str, name: str) -> dict | None:
    """读取并解析接口定义（executor 内调用）。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            f"SELECT name, title, description, query_def, enabled, max_rows "
            f"FROM {TABLE_API_ENDPOINTS} WHERE name = ?", (name,)
        ).fetchone()
        if row is None:
            return None
        raw = row["query_def"] or ""
        try:
            qd = json.loads(raw) if raw else {}
        except Exception:
            qd = {}
        if not isinstance(qd, dict):
            qd = {}
        return {
            "name": row["name"], "title": row["title"] or "",
            "description": row["description"] or "",
            "query_def": qd, "enabled": int(row["enabled"] or 0),
            "max_rows": int(row["max_rows"] or 1000),
        }
    finally:
        conn.close()


class CustomRoutesListView(_BaseDBView):
    """获取所有自定义路由。

    - db_viewer 登录会话（hds_auth cookie）：返回完整定义（含 SQL / query_def），供管理页编辑。
    - 仅携带 API key 的外部调用：只返回对外字段（不含 SQL），防止通过列表泄露查询定义。
    """

    url = "/api/ha_data_store/routes"

    perm_group = "db_viewer"
    name = "api:ha_data_store:routes_list"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp

        is_session = self._check_admin_session(request)

        def _query() -> list[dict]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                cursor = conn.execute(
                    f"SELECT route_path, sql_statement, description, query_def, source, "
                    f"  enabled, max_rows, param_schema, created_at, updated_at "
                    f"FROM {TABLE_CUSTOM_ROUTES} ORDER BY route_path"
                )
                return [dict(row) for row in cursor.fetchall()]
            finally:
                conn.close()

        try:
            rows = await self._exec_in_executor(hass, _query)
            if not is_session:
                public = []
                for r in rows:
                    public.append({
                        "route_path": r.get("route_path", ""),
                        "description": r.get("description", ""),
                        "source": r.get("source", _SOURCE_MANUAL),
                        "enabled": r.get("enabled", 1),
                        "max_rows": r.get("max_rows", 1000),
                        "param_schema": r.get("param_schema", ""),
                    })
                return self.json({"success": True, "data": public, "full": False})
            return self.json({"success": True, "data": rows, "full": True})
        except Exception as exc:
            _LOGGER.exception("获取自定义路由失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class CustomRoutesView(_BaseDBView):
    """新增/修改/启停自定义路由。

    支持两种来源：
      - 手写 SQL（manual）：body 提供 sql_statement（兼容旧版）。
      - 可视化构造器（builder）：body 提供 query_def，后端编译生成 sql_statement。
    仅传 route_path + enabled 时视为启停切换。
    """

    url = "/api/ha_data_store/routes"

    perm_group = "db_edit"
    name = "api:ha_data_store:routes_update"

    @staticmethod
    def _valid_route_path(path: str) -> bool:
        return bool(re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", path))

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        tz = hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        route_path = body.get("route_path", "").strip()
        description = str(body.get("description") or "").strip()
        if not route_path:
            return self.json({"success": False, "error": "route_path 不能为空"}, status_code=400)
        if not self._valid_route_path(route_path):
            return self.json({"success": False, "error": "route_path 只能包含字母/数字/下划线/中划线，长度≤64"}, status_code=400)

        # 启停切换：仅带 route_path + enabled
        has_enabled = "enabled" in body
        has_query_def = "query_def" in body and body.get("query_def")
        has_sql = bool((body.get("sql_statement") or "").strip())
        if has_enabled and not has_query_def and not has_sql:
            try:
                enabled = 1 if int(body.get("enabled", 1)) else 0
            except (TypeError, ValueError):
                return self.json({"success": False, "error": "enabled 必须为 0/1"}, status_code=400)
            now = _get_local_iso(tz)

            def _toggle() -> None:
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    cur = conn.execute(
                        f"UPDATE {TABLE_CUSTOM_ROUTES} SET enabled = ?, updated_at = ? WHERE route_path = ?",
                        (enabled, now, route_path),
                    )
                    conn.commit()
                    return cur.rowcount
                finally:
                    conn.close()

            try:
                removed = await self._exec_in_executor(hass, _toggle)
                if removed == 0:
                    return self.json({"success": False, "error": f"路由 '{route_path}' 不存在"}, status_code=404)
                state = "启用" if enabled else "停用"
                return self.json({"success": True, "message": f"路由 '{route_path}' 已{state}", "enabled": enabled})
            except Exception as exc:
                _LOGGER.exception("切换路由状态失败")
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        source = str(body.get("source") or (_SOURCE_BUILDER if has_query_def else _SOURCE_MANUAL)).strip()
        try:
            enabled = 1 if int(body.get("enabled", 1)) else 0
        except (TypeError, ValueError):
            return self.json({"success": False, "error": "enabled 必须为 0/1"}, status_code=400)
        try:
            max_rows = int(body.get("max_rows") or 1000)
        except (TypeError, ValueError):
            max_rows = 1000
        max_rows = max(1, min(max_rows, 5000))

        query_def_text = ""
        param_schema_text = ""
        if source == _SOURCE_BUILDER:
            query_def = body.get("query_def")
            if not isinstance(query_def, dict):
                return self.json({"success": False, "error": "构造器保存需要 query_def 对象"}, status_code=400)
            if not isinstance(query_def.get("table"), str) or not query_def.get("table"):
                return self.json({"success": False, "error": "query_def 缺少 table"}, status_code=400)
            # 定义校验（表/字段/操作符/聚合白名单），分 v1 / v2 结构
            try:
                if query_def.get("rev") == 2:
                    # v2 直观版：字段/操作/聚合白名单在此严格校验
                    _bv2_validate(query_def, db_path)
                    sql_statement = ""  # v2 由执行端按运行时参数动态编译
                    params_schema = _bv2_param_schema(query_def)
                    param_schema_text = json.dumps(params_schema, ensure_ascii=False) if params_schema else ""
                else:
                    sql_statement = _compile_builder_query(query_def, db_path, default_limit=max_rows)
                    params = query_def.get("params") or []
                    param_schema_text = json.dumps(params, ensure_ascii=False) if params else ""
            except (ValueError, sqlite3.Error) as exc:
                return self.json({"success": False, "error": "定义编译失败：" + _safe_error(exc)}, status_code=400)
            try:
                query_def_text = json.dumps(query_def, ensure_ascii=False)
            except (TypeError, ValueError):
                return self.json({"success": False, "error": "query_def 不是合法的 JSON"}, status_code=400)
        else:
            sql_statement = body.get("sql_statement", "").strip()
            if not sql_statement:
                return self.json({"success": False, "error": "sql_statement 不能为空"}, status_code=400)
            # --- 保存时做安全预检：只允许 SELECT 开头 ---
            sql_upper = sql_statement.strip().upper()
            if not sql_upper.startswith("SELECT"):
                return self.json(
                    {"success": False, "error": "SQL 必须以 SELECT 开头"},
                    status_code=403,
                )
            for keyword in _DANGEROUS_KEYWORDS:
                if keyword in sql_upper:
                    return self.json(
                        {"success": False, "error": f"SQL 包含危险关键字 '{keyword}'，已拒绝"},
                        status_code=403,
                    )
            try:
                _check_sql_internal_tables(sql_statement)
            except ValueError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=403)
            try:
                query_def_text = body.get("query_def_text", "")
                if not isinstance(query_def_text, str):
                    query_def_text = ""
            except Exception:
                query_def_text = ""
            try:
                param_schema_text = str(body.get("param_schema") or "")
            except Exception:
                param_schema_text = ""

        now = _get_local_iso(tz)

        def _upsert() -> None:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"""
                    INSERT INTO {TABLE_CUSTOM_ROUTES}
                        (route_path, sql_statement, description, query_def, source,
                         enabled, max_rows, param_schema, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(route_path) DO UPDATE SET
                        sql_statement = excluded.sql_statement,
                        description   = excluded.description,
                        query_def     = excluded.query_def,
                        source        = excluded.source,
                        enabled       = excluded.enabled,
                        max_rows      = excluded.max_rows,
                        param_schema  = excluded.param_schema,
                        updated_at    = excluded.updated_at
                    """,
                    (route_path, sql_statement, description, query_def_text, source,
                     enabled, max_rows, param_schema_text, now, now),
                )
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _upsert)
            return self.json({
                "success": True,
                "message": f"路由 '{route_path}' 已保存",
                "source": source,
                "enabled": enabled,
                "max_rows": max_rows,
                "sql": sql_statement,
            })
        except Exception as exc:
            _LOGGER.exception("保存自定义路由失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        """删除指定 route_path 的自定义路由。"""
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp

        route_path = (request.query.get("route_path") or "").strip()
        if not route_path:
            return self.json({"success": False, "error": "route_path 不能为空"}, status_code=400)

        def _del() -> int:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                cur = conn.execute(
                    f"DELETE FROM {TABLE_CUSTOM_ROUTES} WHERE route_path = ?",
                    (route_path,),
                )
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

        try:
            removed = await self._exec_in_executor(hass, _del)
            if removed == 0:
                return self.json({"success": False, "error": f"路由 '{route_path}' 不存在"}, status_code=404)
            return self.json({"success": True, "message": f"路由 '{route_path}' 已删除"})
        except Exception as exc:
            _LOGGER.exception("删除自定义路由失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class DynamicRouterView(_BaseDBView):
    """万能动态路由：拦截请求 → 提取尾缀 → 查库取 SQL → 安全校验 → 执行返回。"""

    url = "/api/ha_data_store/custom/{tail}"

    perm_group = "db_edit"
    name = "api:ha_data_store:dynamic_router"

    def __init__(self, db_path: str, hass: HomeAssistant) -> None:
        super().__init__(db_path)
        self._hass = hass

    # ------------------------------------------------------------------ #
    #  统一入口：所有 HTTP 方法都走此逻辑                                    #
    # ------------------------------------------------------------------ #
    async def _handle_dynamic(self, request: web.Request) -> web.Response:
        """核心调度：提取路径 → 查库 → 安全校验 → 执行 → 返回。"""
        if (resp := self._check_api_enabled(request)):
            return resp
        tail: str = request.match_info.get("tail", "").strip()
        if not tail:
            return self.json({"success": False, "error": "路由路径为空"}, status_code=400)

        tail = tail.strip("/")
        db_path = self._db_path

        def _lookup_sql() -> dict | None:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                cursor = conn.execute(
                    f"SELECT sql_statement, description, source, enabled, max_rows, param_schema, query_def "
                    f"FROM {TABLE_CUSTOM_ROUTES} "
                    f"WHERE route_path = ?",
                    (tail,),
                )
                row = cursor.fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

        try:
            route_info = await self._exec_in_executor(self._hass, _lookup_sql)
        except Exception as exc:
            _LOGGER.exception("动态路由查库失败 [%s]", tail)
            return self.json({"success": False, "error": "数据库查询异常：" + _safe_error(exc)}, status_code=500)

        if route_info is None:
            return self.json(
                {"success": False, "error": f"未找到路由 '{tail}'，请先在前端配置"},
                status_code=404,
            )

        # 发布开关：停用的路由拒绝执行
        if not route_info.get("enabled", 1):
            return self.json(
                {"success": False, "error": f"路由 '{tail}' 已停用，请在数据库浏览器中启用后再调用"},
                status_code=403,
            )

        # 解析 GET Query 参数
        query_params = dict(request.query)
        _NON_SQL_KEYS = {"key", "auth", "access_token", "_debug"}
        try:
            max_rows = int(route_info.get("max_rows") or 1000)
        except (TypeError, ValueError):
            max_rows = 1000
        max_rows = max(1, min(max_rows, 5000))

        # rev2 直观版（query_def 运行时动态编译执行）
        qd_text = route_info.get("query_def") or ""
        qd = None
        if route_info.get("source", _SOURCE_MANUAL) == _SOURCE_BUILDER and qd_text:
            try:
                qd = json.loads(qd_text)
            except Exception:
                qd = None
        if qd is not None and qd.get("rev") == 2:
            values = {k: v for k, v in query_params.items() if k not in _NON_SQL_KEYS}
            try:
                result = await self._exec_in_executor(
                    self._hass, _bv2_execute, db_path, qd, values, max_rows
                )
                # 默认只返回业务数据；加 ?_debug=1 才附带调试字段（sql/columns/dynamic）
                debug = str(query_params.get("_debug", "")).strip() == "1"
                payload: dict = {
                    "success": True,
                    "data": result["rows"],
                    "count": result["count"],
                    "summary": result["aggs"] or None,
                }
                if debug:
                    payload["columns"] = result["columns"]
                    payload["sql"] = result["sql"]
                    payload["dynamic"] = True
                return self.json(payload)
            except ValueError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
            except (sqlite3.OperationalError, sqlite3.ProgrammingError, sqlite3.DatabaseError) as exc:
                return self.json({"success": False, "error": "SQL 执行失败：" + _safe_error(exc)}, status_code=400)
            except Exception as exc:
                _LOGGER.exception("动态路由 rev2 执行异常 [%s]", tail)
                return self.json({"success": False, "error": "服务器内部错误：" + _safe_error(exc)}, status_code=500)

        # ---- 旧式（手写 SQL / v1 builder 预编译 SQL） ----
        sql_statement = route_info["sql_statement"]
        if route_info.get("source", _SOURCE_MANUAL) != _SOURCE_BUILDER:
            sql_statement = _route_sql_limit_guard(sql_statement, max_rows)

        # 安全沙箱校验
        sql_upper = sql_statement.strip().upper()
        if not sql_upper.startswith("SELECT"):
            return self.json({"success": False, "error": "SQL 必须以 SELECT 开头"}, status_code=403)
        for keyword in _DANGEROUS_KEYWORDS:
            if keyword in sql_upper:
                return self.json(
                    {"success": False, "error": f"SQL 包含危险关键字 '{keyword}'，已拒绝执行"},
                    status_code=403,
                )
        try:
            _check_sql_internal_tables(sql_statement)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=403)

        # 参数默认值 + 类型：URL 未传用默认值；list 类型转 JSON 供 json_each
        param_defaults: dict[str, str] = {}
        param_types: dict[str, str] = {}
        try:
            p_schema = route_info.get("param_schema") or ""
            if p_schema:
                parsed = json.loads(p_schema)
                if isinstance(parsed, list):
                    for p in parsed:
                        if isinstance(p, dict) and p.get("name"):
                            nm = str(p["name"])
                            dv = p.get("default")
                            param_defaults[nm] = "" if dv is None else str(dv)
                            param_types[nm] = str(p.get("type") or "text")
        except Exception:
            param_defaults = {}
            param_types = {}
        # 支持两种占位符：
        #  1) 命名占位符（:name / @name / $name）→ 按名从 query 取值绑定（dict）
        #  2) 传统 ? 占位符 → 按 query 参数字母序绑定（list，兼容旧配置）
        named_hits = re.findall(r"[:@$]([A-Za-z_][A-Za-z0-9_]*)", sql_statement)
        if named_hits:
            bind_params: dict = {}
            for nm in named_hits:
                qv = query_params.get(nm)
                if qv is None or qv == "":
                    raw_val = param_defaults.get(nm, "")
                else:
                    raw_val = qv
                bind_params[nm] = _coerce_param_value(param_types.get(nm, "text"), raw_val)
        else:
            bind_params: list = [
                query_params[k] for k in sorted(query_params.keys()) if k not in _NON_SQL_KEYS
            ]

        def _execute_sql() -> list[dict]:
            # 统一只读 SQL 闸门：authorizer 拦截内部表/schema/写操作
            conn = _sec_db.connect_readonly(db_path, timeout=30)
            try:
                cursor = conn.execute(sql_statement, bind_params)
                rows = cursor.fetchall()
                return [dict(row) for row in rows]
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(self._hass, _execute_sql)
            return self.json({"success": True, "data": result})
        except (sqlite3.OperationalError, sqlite3.ProgrammingError, sqlite3.DatabaseError) as exc:
            _LOGGER.warning("动态路由 SQL 执行错误 [%s]: %s", tail, exc)
            return self.json({"success": False, "error": "SQL 执行失败：" + _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("动态路由未知异常 [%s]", tail)
            return self.json({"success": False, "error": "服务器内部错误：" + _safe_error(exc)}, status_code=500)

    async def get(self, request: web.Request, **kwargs) -> web.Response:
        return await self._safe_dynamic(request)

    async def post(self, request: web.Request, **kwargs) -> web.Response:
        return await self._safe_dynamic(request)

    async def put(self, request: web.Request, **kwargs) -> web.Response:
        return await self._safe_dynamic(request)

    async def delete(self, request: web.Request, **kwargs) -> web.Response:
        return await self._safe_dynamic(request)

    async def _safe_dynamic(self, request: web.Request) -> web.Response:
        """动态路由兜底：任何异常都返回明确错误并记录日志，避免 500 空白页。"""
        try:
            return await self._handle_dynamic(request)
        except Exception as exc:
            _LOGGER.exception("动态路由异常 [%s]", request.path)
            return self.json({"success": False, "error": "服务器内部错误：" + _safe_error(exc)}, status_code=500)


class QueryCatalogView(_BaseDBView):
    """可视化查询构造器：返回可查询表目录（分组 + 表 + 列）。"""

    url = "/api/ha_data_store/query_catalog"

    perm_group = "db_viewer"
    name = "api:ha_data_store:query_catalog"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        try:
            groups = await self._exec_in_executor(hass, _builder_catalog, db_path)
            return self.json({"success": True, "data": groups})
        except Exception as exc:
            _LOGGER.exception("获取查询构造器目录失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class RoutesTestView(_BaseDBView):
    """查询构造器试运行：接收 query_def（或 SQL），只读执行并返回前 200 行。"""

    url = "/api/ha_data_store/routes/test"

    perm_group = "db_viewer"
    name = "api:ha_data_store:routes_test"

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        query_def = body.get("query_def") if isinstance(body.get("query_def"), dict) else None
        sql = str(body.get("sql") or "").strip()

        try:
            if query_def and query_def.get("rev") == 2:
                # rev2 直观版：运行时编译执行（含汇总），试运行最多 200 行
                params = body.get("params")
                if params is None or not isinstance(params, dict):
                    params = {}
                _bv2_validate(query_def, db_path)
                result = await self._exec_in_executor(
                    hass, _bv2_execute, db_path, query_def, params, 200
                )
                result["rows"] = result["rows"][:200]
                return self.json({"success": True, **result})
            if query_def:
                if not isinstance(query_def.get("table"), str) or not query_def.get("table"):
                    return self.json({"success": False, "error": "query_def 缺少 table"}, status_code=400)
                sql = _compile_builder_query(query_def, db_path, default_limit=200)
            elif sql:
                sql_upper = sql.strip().upper()
                if not sql_upper.startswith("SELECT"):
                    return self.json({"success": False, "error": "SQL 必须以 SELECT 开头"}, status_code=403)
                for keyword in _DANGEROUS_KEYWORDS:
                    if keyword in sql_upper:
                        return self.json(
                            {"success": False, "error": f"SQL 包含危险关键字 '{keyword}'，已拒绝"},
                            status_code=403,
                        )
                # 禁止试运行读取内部配置/密钥表（统一门禁）
                try:
                    _check_sql_internal_tables(sql)
                except ValueError as exc:
                    return self.json({"success": False, "error": _safe_error(exc)}, status_code=403)
                sql = _route_sql_limit_guard(sql, 200)
            else:
                return self.json({"success": False, "error": "需要 query_def 或 sql"}, status_code=400)

            params = body.get("params")
            if params is None:
                params = {}
            if not isinstance(params, dict):
                params = {}
            # 用 query_def.params 的默认值补足未传参数，并按类型规范化(list→JSON)
            qd_params_meta = {}
            if query_def and isinstance(query_def.get("params"), list):
                for p in query_def["params"]:
                    if isinstance(p, dict) and p.get("name"):
                        qd_params_meta[str(p["name"])] = str(p.get("type") or "text")
                        if not str(p.get("default") or "") == "":
                            params.setdefault(str(p["name"]), p["default"])
            named_hits = re.findall(r"[:@$]([A-Za-z_][A-Za-z0-9_]*)", sql)
            if named_hits:
                bind_params: Any = {
                    name: _coerce_param_value(qd_params_meta.get(name, "text"), params.get(name, ""))
                    for name in named_hits
                }
            elif "?" in sql:
                bind_params = list(params.values()) if isinstance(params, (list, tuple)) else []
            else:
                bind_params = []

            def _run() -> dict:
                # 统一只读 SQL 闸门：authorizer 强制拦截内部表/schema/写操作
                conn = _sec_db.connect_readonly(db_path, timeout=30)
                try:
                    cursor = conn.execute(sql, bind_params)
                    rows = cursor.fetchall()
                    columns = [d[0] for d in cursor.description] if cursor.description else []
                    return {"columns": columns, "rows": [dict(r) for r in rows], "count": len(rows)}
                finally:
                    conn.close()

            result = await self._exec_in_executor(hass, _run)
            return self.json({"success": True, "sql": sql, **result})
        except (ValueError, sqlite3.OperationalError, sqlite3.ProgrammingError, sqlite3.DatabaseError) as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("试运行查询失败")
            return self.json({"success": False, "error": "服务器内部错误"}, status_code=500)


class ApiCatalogView(_BaseDBView):
    """GET /api/ha_data_store/api_catalog — 接口目录（供权限矩阵与 API 工具共用）。"""

    url = "/api/ha_data_store/api_catalog"

    perm_group = "db_viewer"
    name = "api:ha_data_store:api_catalog"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        groups = await self._exec_in_executor(hass, _api_catalog.get_api_catalog, self._db_path)
        return self.json({"success": True, "groups": groups,
                          "total": sum(len(g["items"]) for g in groups)})


class AdminPermissionsView(_BaseDBView):
    """GET|POST /api/ha_data_store/admin/permissions — 内置开关、可信 CIDR、Key 接口授权。"""

    url = "/api/ha_data_store/admin/permissions"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:admin_permissions"
    auth_allow_admin = True

    def _switches(self, hass: HomeAssistant) -> list[dict]:
        effects = _pm.get_builtin_effects(self._db_path)
        return [{"key": k, "name": v[0], "state": _pm.switch_state(hass, k),
                 "entity_id": _pm.SWITCH_ENTITY_IDS.get(k, ""), "desc": v[2],
                 "effect": effects.get(k, "error")}
                for k, v in _pm.BUILTIN_SWITCHES.items()]

    def _api_keys(self) -> list[dict]:
        conn = sqlite3.connect(self._db_path, timeout=30)
        try:
            rows = conn.execute(
                f"SELECT id, name, key_prefix, enabled, created_at FROM {TABLE_API_KEYS} "
                "ORDER BY id"
            ).fetchall()
            return [{"id": r[0], "name": r[1], "key_prefix": r[2],
                     "enabled": r[3], "created_at": r[4]} for r in rows]
        finally:
            conn.close()

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if not self._check_admin_session(request):
            return self.json({"success": False, "error": "需要管理会话"}, status_code=403)
        keys = await self._exec_in_executor(hass, self._api_keys)
        return self.json({
            "success": True,
            "switches": self._switches(hass),
            "trusted_cidrs": await self._exec_in_executor(hass, _pm.get_trusted_cidrs, self._db_path),
            "key_switches": {str(k["id"]): _pm.get_key_switch(self._db_path, k["id"]) for k in keys},
            "key_effects": {str(k["id"]): _pm.get_key_effect(self._db_path, k["id"]) for k in keys},
            "key_api_groups": {str(k["id"]): _pm.key_api_groups(self._db_path, k["id"]) for k in keys},
            "key_apis": {str(k["id"]): _pm.get_key_apis(self._db_path, k["id"]) for k in keys},
            "key_read_only": {str(k["id"]): _pm.is_key_read_only(self._db_path, k["id"]) for k in keys},
            "api_catalog": await self._exec_in_executor(hass, _api_catalog.get_api_catalog, self._db_path),
            "api_keys": keys,
            "two_factor_enabled": _ac.get_setting(self._db_path, _ac.TWO_FACTOR_KEY, "0") == "1",
        })

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        ip = _get_client_ip(request)
        if not self._check_admin_session(request):
            return self.json({"success": False, "error": "需要管理会话"}, status_code=403)
        if (resp := _check_remote_allowed(request)) is not None:
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体必须是 JSON 对象"}, status_code=400)
        action = str(body.get("action") or "").strip()
        pw = str(body.get("admin_password") or "")
        unlock_token = str(body.get("unlock_token") or "")

        # 所有写操作：管理密码 +（2FA 开启时）验证码
        if not _ac.verify_sec_unlock(unlock_token, ip, _unlock_binding(request)):
            _pw_err = await _admin_auth_error(hass, self._db_path, pw, ip)
            if _pw_err:
                return self.json({"success": False,
                                  "error": _pw_err},
                                 status_code=403)
            if _ac.get_setting(self._db_path, _ac.TWO_FACTOR_KEY, "0") == "1":
                _ok2, _err2 = await self._exec_in_executor(
                    hass, _ac.verify_code, self._db_path,
                    str(body.get("code") or ""), "sensitive_op", ip)
                if not _ok2:
                    return self.json({"success": False, "error": "二次认证失败：" + _err2},
                                     status_code=403)
        # 与 /admin/security 一致：解锁令牌在 300s TTL 内可连续复用（且绑定 IP），
        # 不在每次写操作后 clear_sec_unlocks()——否则同一次权限管理里改第二项就被踢回重验；
        # 改管理密码 / 切 2FA / 熔断等场景仍由对应入口主动清空全部令牌。

        try:
            if action == "set_builtin_effect":
                effects_in = body.get("effects")
                if isinstance(effects_in, dict):
                    effects = await self._exec_in_executor(
                        hass, _pm.set_builtin_effects, self._db_path, effects_in)
                else:
                    effects = await self._exec_in_executor(
                        hass, _pm.set_builtin_effect, self._db_path,
                        str(body.get("switch") or ""), str(body.get("effect") or "error"))
                _effect_cn = {"error": "返回403", "drop": "返回204", "reset": "断链·无状态码"}
                _detail = "，".join(
                    f"{k}={v}({_effect_cn.get(v, v)})" for k, v in effects.items())
                # 附当前生效的两份信任目录快照，便于开机/排障时一眼确认配置
                from ...core.api_base import get_custom_fs_roots, get_notification_asset_dirs
                _fs_roots, _nc_dirs = await self._exec_in_executor(
                    hass,
                    lambda: (get_custom_fs_roots(self._db_path),
                             get_notification_asset_dirs(self._db_path)))
                _nc_detail = "，".join(
                    "{} ({})".format(d.get("dir"), "/".join(d.get("exts") or []) or "不限后缀")
                    for d in _nc_dirs) or "无"
                _audit_log(
                    "[perm] 已保存各内置开关的「关闭处置」策略（这是配置值，不是错误）：%s；"
                    "当前信任目录：允许的文件根目录=[%s]，通知附件信任目录=[%s]；来源 ip=%s",
                    _detail, "，".join(_fs_roots) or "无", _nc_detail, ip)
                return self.json({"success": True, "builtin_effects": effects})
            if action == "set_trusted_cidrs":
                cidrs = await self._exec_in_executor(
                    hass, _pm.set_trusted_cidrs, self._db_path, body.get("cidrs") or [])
                _audit_log("[perm] 更新可信 CIDR cidrs=%s ip=%s", cidrs, ip)
                return self.json({"success": True, "trusted_cidrs": cidrs})
            if action == "auto_trusted_lan":
                cidr = _pm._ha_lan_cidr(hass)
                if not cidr:
                    return self.json({"success": False, "error": "未能推断 HA 当前 LAN 网段"},
                                     status_code=400)
                cur = await self._exec_in_executor(hass, _pm.get_trusted_cidrs, self._db_path)
                if cidr not in cur:
                    cur.append(cidr)
                cidrs = await self._exec_in_executor(hass, _pm.set_trusted_cidrs, self._db_path, cur)
                _audit_log("[perm] 自动加入当前 LAN cidr=%s ip=%s", cidr, ip)
                return self.json({"success": True, "trusted_cidrs": cidrs})
            if action == "set_key_switch":
                try:
                    kid = int(body.get("key_id"))
                except (TypeError, ValueError):
                    return self.json({"success": False, "error": "缺少 key_id"}, status_code=400)
                if _settings_cache.key_name(self._db_path, kid) == "__db_viewer__":
                    return self.json({"success": False, "error": "系统页面 Key 不可修改受控开关"}, status_code=403)
                want_sw = str(body.get("switch") or "").strip()
                if want_sw and want_sw not in _pm.BUILTIN_SWITCHES and hass.states.get(want_sw) is None:
                    return self.json({"success": False, "error": f"实体不存在：{want_sw}"}, status_code=400)
                sw = await self._exec_in_executor(hass, _pm.set_key_switch,
                                                  self._db_path, kid, body.get("switch") or "",
                                                  body.get("effect"))
                _audit_log("[perm] 设置 API Key(%s) 受控开关=%s effect=%s ip=%s",
                           kid, sw or "-", body.get("effect") or "-", ip)
                return self.json({"success": True, "key_id": kid, "switch": sw})
            if action == "set_key_api_groups":
                try:
                    kid = int(body.get("key_id"))
                except (TypeError, ValueError):
                    return self.json({"success": False, "error": "缺少 key_id"}, status_code=400)
                if _settings_cache.key_name(self._db_path, kid) == "__db_viewer__":
                    return self.json({"success": False, "error": "系统页面 Key 不可修改授权"}, status_code=403)
                if body.get("all"):
                    await self._exec_in_executor(hass, _pm.clear_key_apis, self._db_path, kid)
                    _audit_log("[perm] 设置 API Key(%s) 全量接口 ip=%s", kid, ip)
                    return self.json({"success": True, "key_id": kid, "all": True})
                groups = body.get("groups") or []
                read_only = bool(body.get("read_only"))
                apis = await self._exec_in_executor(hass, _pm.set_key_api_groups,
                                                    self._db_path, kid, groups, read_only)
                _audit_log("[perm] 设置 API Key(%s) 允许接口组=%s 仅读=%s ip=%s",
                           kid, groups, read_only, ip)
                return self.json({"success": True, "key_id": kid, "groups": groups,
                                  "read_only": read_only, "api_count": len(apis)})
            if action == "set_key_api_items":
                try:
                    kid = int(body.get("key_id"))
                except (TypeError, ValueError):
                    return self.json({"success": False, "error": "缺少 key_id"}, status_code=400)
                if _settings_cache.key_name(self._db_path, kid) == "__db_viewer__":
                    return self.json({"success": False, "error": "系统页面 Key 不可修改授权"}, status_code=403)
                apis = await self._exec_in_executor(hass, _pm.set_key_apis,
                                                    self._db_path, kid, body.get("apis") or [])
                _audit_log("[perm] 设置 API Key(%s) 明细接口 %d 项 ip=%s", kid, len(apis), ip)
                return self.json({"success": True, "key_id": kid, "api_count": len(apis)})
            return self.json({"success": False, "error": "未知操作"}, status_code=400)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)


class ApiKeyView(_BaseDBView):

    url = "/api/ha_data_store/apikey"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:apikey"
    # bootstrap：一个 Key 都没有时，管理页要靠登录会话进来创建第一枚
    auth_allow_admin = True

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        def _query():
            ensure_security_storage(db_path)
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                return [dict(r) for r in conn.execute(
                    f"SELECT id, key_prefix, name, enabled, created_at FROM {TABLE_API_KEYS} "
                    "WHERE name <> '__db_viewer__' ORDER BY id"
                ).fetchall()]
            finally:
                conn.close()
        try:
            hass: HomeAssistant = request.app["hass"]
            if (resp := self._check_master_switch(hass)):
                return resp
            data = await self._exec_in_executor(hass, _query)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        ip = _get_client_ip(request)
        if (resp := self._check_master_switch(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体必须是 JSON 对象"}, status_code=400)
        # 二次确认：即使带了 Key，创建密钥也必须知道管理口令
        _pw_err = await _admin_auth_error(
            hass, db_path, str(body.get("admin_password") or ""), ip)
        if _pw_err:
            return self.json({"success": False, "error": _pw_err}, status_code=403)
        if _ac.get_setting(db_path, _ac.TWO_FACTOR_KEY, "0") == "1":
            _ok2, _err2 = await self._exec_in_executor(
                hass, _ac.verify_code, db_path, str(body.get("code") or ""), "sensitive_op", ip)
            if not _ok2:
                return self.json({"success": False, "error": "二次认证失败：" + _err2}, status_code=403)
        name = body.get("name", "").strip()
        def _create():
            ensure_security_storage(db_path)
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                nk = secrets.token_hex(16)
                conn.execute(
                    f"INSERT INTO {TABLE_API_KEYS} (key, key_prefix, name, enabled, created_at) "
                    "VALUES (?, ?, ?, 1, ?)",
                    (hash_api_key(nk), nk[:8], name or "new key",
                     datetime.utcnow().isoformat()),
                )
                conn.commit()
                return nk
            finally:
                conn.close()
                # 新 Key 未命中快照时也会直查；这里失效只是让之后的读取不再多走一次库
                _settings_cache.invalidate(db_path)
        try:
            nk = await self._exec_in_executor(hass, _create)
            ip = _get_client_ip(request)
            _audit_log("[auth] 生成新 API Key name=%s prefix=%s ip=%s", name or "new key", nk[:8], ip)
            ok, err = await _ac.async_send_security_notification(
                hass,
                "🔑 已生成新 API Key",
                f"已生成新 API Key「{name or 'new key'}」（前缀 {nk[:8]}…）",
                detail=(f"来源 IP：{ip}。明文 Key 只在管理页显示一次，不会通过通知发送。"
                        f"如非本人操作，请立即在用户管理中删除该密钥。"),
                notify_type="new_api_key",
                dedup_key="new_api_key_" + nk[:8],
            )
            if not ok:
                _LOGGER.debug("[auth] 新 Key 通知未发出: %s", err)
            return self.json({"success": True, "key": nk, "message": "密钥已创建"})
        except Exception as exc:
            _LOGGER.exception("[auth] 生成 API Key 失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        ip = _get_client_ip(request)
        if (resp := self._check_master_switch(hass)):
            return resp
        # 二次确认：即使带了 Key，删除密钥也必须知道管理口令（从 body 读取，避免进入 URL 日志）
        try:
            body = await request.json()
        except Exception:
            body = {}
        admin_pw = str((body or {}).get("admin_password") or "") if isinstance(body, dict) else ""
        _pw_err = await _admin_auth_error(hass, db_path, admin_pw, ip)
        if _pw_err:
            return self.json({"success": False, "error": _pw_err}, status_code=403)
        # 开启 2FA 时删除密钥同样需要二次认证（与创建密钥口径一致）
        if _ac.get_setting(db_path, _ac.TWO_FACTOR_KEY, "0") == "1":
            body_obj = body if isinstance(body, dict) else {}
            if not _ac.verify_sec_unlock(str(body_obj.get("unlock_token") or ""), ip, _unlock_binding(request)):
                _ok2, _err2 = await self._exec_in_executor(
                    hass, _ac.verify_code, db_path,
                    str(body_obj.get("code") or ""), "sensitive_op", ip)
                if not _ok2:
                    return self.json({"success": False, "error": "二次认证失败：" + _err2}, status_code=403)
        kid = request.query.get("id", "").strip()
        if not kid:
            return self.json({"success": False, "error": "缺少 id"}, status_code=400)
        def _del():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(f"DELETE FROM {TABLE_API_KEYS} WHERE id = ?", (kid,))
                conn.commit()
            finally:
                conn.close()
            _settings_cache.invalidate(db_path)  # 已删除的 Key 立即失效
        await self._exec_in_executor(hass, _del)
        await _ac.async_send_security_notification(
            hass, "🗑️ 已删除 API Key",
            f"已删除 ID 为 {kid} 的 API Key",
            detail=f"来源 IP：{ip}。如非本人操作请立即检查管理员密码。",
            notify_type="api_key_deleted",
        )
        return self.json({"success": True, "message": "密钥已删除"})


class ApiSettingsView(_BaseDBView):

    url = "/api/ha_data_store/apikey/settings"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:apikey_settings"
    # 改管理口令属于 bootstrap：允许 db_viewer 登录会话（否则改完口令页面立刻失效）
    auth_allow_admin = True

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        ip = _get_client_ip(request)
        if _ac.get_lockdown(db_path).get("active"):
            return web.Response(status=204)
        if not hass.data.get(DOMAIN, {}).get("api_enabled", True):
            return web.Response(status=403)
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体必须是 JSON 对象"}, status_code=400)
        old_pw = body.get("old_password", "")
        new_pw = body.get("new_password", "")
        if not old_pw or not new_pw:
            return self.json({"success": False, "error": "需要旧密码和新密码"}, status_code=400)
        if len(str(new_pw)) < 6 or str(new_pw) == "admin":
            return self.json({"success": False, "error": "新密码至少 6 位且不能为 admin"}, status_code=400)
        # 校验旧密码
        _pw_err = await _admin_auth_error(hass, db_path, old_pw, ip)
        if _pw_err:
            return self.json({"success": False, "error": _pw_err}, status_code=403)
        # 开启 2FA 时改管理口令同样需要二次认证（有效解锁令牌或一次性验证码）
        if _ac.get_setting(db_path, _ac.TWO_FACTOR_KEY, "0") == "1":
            if not _ac.verify_sec_unlock(str(body.get("unlock_token") or ""), ip, _unlock_binding(request)):
                _ok2, _err2 = await self._exec_in_executor(
                    hass, _ac.verify_code, db_path,
                    str(body.get("code") or ""), "sensitive_op", ip)
                if not _ok2:
                    return self.json({"success": False, "error": "二次认证失败：" + _err2}, status_code=403)
        def _update():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"UPDATE {TABLE_API_SETTINGS} SET svalue=? WHERE skey='admin_password'",
                    (hash_password(str(new_pw)),),
                )
                # 改密立即撤销所有 db_viewer 页面会话 Key（旧页面不能再继续读数据）
                conn.execute(
                    f"DELETE FROM {TABLE_API_KEYS} WHERE name = '__db_viewer__'"
                )
                conn.execute(f"DELETE FROM {TABLE_API_SETTINGS} WHERE skey='trusted_2fa_tokens'")
                conn.commit()
            finally:
                conn.close()
            _settings_cache.invalidate(db_path)
        await self._exec_in_executor(hass, _update)
        # 口令已变 → 注销全部管理会话并轮换 secret；同步刷新缓存（当前登录的页面需重新登录）
        await self._exec_in_executor(hass, revoke_admin_sessions, db_path)
        hass.data.setdefault(DOMAIN, {})["admin_token"] = await self._exec_in_executor(
            hass, _make_admin_token, db_path)
        await self._exec_in_executor(hass, _ac.clear_sec_unlocks)
        await _ac.async_send_security_notification(
            hass, "⚠️ 管理员密码已修改",
            f"管理员密码已通过管理页修改，来源 IP：{ip}",
            notify_type="admin_password_changed",
        )
        return self.json({"success": True, "message": "密码已更新"})


class ExtApiView(_BaseDBView):
    """新接口模块执行路由：GET/POST /api/ha_data_store/ext/{name}

    参数由接口定义中的 filters 动态参数决定；每次请求实时读取定义（变更立即生效）。
    """

    url = "/api/ha_data_store/ext/{name}"

    perm_group = "db_edit"
    name = "api:ha_data_store:ext"

    async def _handle(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        db_path = self._db_path
        name = (request.match_info.get("name") or "").strip()
        if not _ext_valid_name(name):
            return self.json({"success": False, "error": "接口名非法"}, status_code=400)

        # 每次请求实时读取定义（不缓存定义内容 → 管理页改完即刻生效，无需重启）
        try:
            ep = await self._exec_in_executor(hass, _ext_load_def, db_path, name)
        except Exception as exc:
            _LOGGER.exception("[ext] 读取接口定义失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        if ep is None:
            return self.json({"success": False, "error": f"接口 '{name}' 不存在"}, status_code=404)
        if not ep["enabled"]:
            return self.json({"success": False, "error": f"接口 '{name}' 已停用"}, status_code=403)

        qd = ep["query_def"]
        if not qd.get("table"):
            return self.json({"success": False, "error": "接口定义不完整（缺少数据表）"}, status_code=500)

        # 收集参数值：query → body(json) 合并
        values: dict = {}
        for k, v in request.query.items():
            values[k] = v
        if request.method == "POST":
            try:
                body = await request.json()
                if isinstance(body, dict):
                    for k, v in body.items():
                        values[k] = v
            except Exception as exc:
                _LOGGER.debug("http_api.py:15844 忽略异常: %s", exc)
        # 排除控制参数
        for ctrl in ("key", "_debug", "include_sql", "_", "limit", "offset"):
            values.pop(ctrl, None)

        try:
            result = await self._exec_in_executor(
                hass, _bv2_execute, db_path, qd, values, ep["max_rows"]
            )
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("[ext] 接口 %s 执行失败", name)
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        out = {
            "success": True,
            "endpoint": {"name": ep["name"], "title": ep["title"],
                         "description": ep["description"]},
            "count": result.get("count"),
            "columns": result.get("columns") or [],
            "rows": result.get("rows") or [],
            "aggs": result.get("aggs") or {},
        }
        if request.query.get("_debug") == "1":
            out["sql"] = result.get("sql")
        return self.json(out)

    async def get(self, request: web.Request) -> web.Response:
        return await self._handle(request)

    async def post(self, request: web.Request) -> web.Response:
        return await self._handle(request)


class ExtApiManageView(_BaseDBView):
    """新接口管理：GET 列表 / POST 新增或更新或启停。

    鉴权：沿用 _check_db_edit_enabled（管理面板登录 + 编辑开关），与自定义路由管理一致。
    """

    url = "/api/ha_data_store/ext_manage"
    perm_group = "db_edit"
    name = "api:ha_data_store:ext_manage"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        db_path = self._db_path

        def _load():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    f"SELECT name, title, description, enabled, max_rows, "
                    f"created_at, updated_at FROM {TABLE_API_ENDPOINTS} "
                    f"ORDER BY name"
                ).fetchall()
                out = []
                for r in rows:
                    item = dict(r)
                    raw_qd = conn.execute(
                        f"SELECT query_def FROM {TABLE_API_ENDPOINTS} WHERE name = ?",
                        (r["name"],)
                    ).fetchone()["query_def"] or "{}"
                    item["query_def"] = raw_qd
                    try:
                        qd = json.loads(raw_qd)
                    except Exception:
                        qd = {}
                    if isinstance(qd, dict):
                        item["table"] = qd.get("table") or ""
                        item["params"] = _bv2_param_schema(qd)
                    out.append(item)
                return out
            finally:
                conn.close()

        try:
            data = await self._exec_in_executor(hass, _load)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            _LOGGER.exception("[ext] 读取接口列表失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        db_path = self._db_path
        tz = hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        name = str(body.get("name") or "").strip()
        if not _ext_valid_name(name):
            return self.json(
                {"success": False, "error": "name 需以字母开头，仅含字母/数字/下划线/中划线，长度≤64"},
                status_code=400,
            )

        # 启停切换：仅带 name + enabled
        if "enabled" in body and "query_def" not in body and "title" not in body:
            try:
                enabled = 1 if int(body.get("enabled", 1)) else 0
            except (TypeError, ValueError):
                return self.json({"success": False, "error": "enabled 必须为 0/1"}, status_code=400)

            def _toggle():
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    cur = conn.execute(
                        f"UPDATE {TABLE_API_ENDPOINTS} SET enabled = ?, updated_at = ? WHERE name = ?",
                        (enabled, _get_local_iso(tz), name),
                    )
                    conn.commit()
                    return cur.rowcount
                finally:
                    conn.close()

            try:
                n = await self._exec_in_executor(hass, _toggle)
                if n == 0:
                    return self.json({"success": False, "error": f"接口 '{name}' 不存在"}, status_code=404)
                return self.json({"success": True, "message": f"接口 '{name}' 已{'启用' if enabled else '停用'}",
                                  "enabled": enabled})
            except Exception as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        qd_raw = body.get("query_def")
        if isinstance(qd_raw, str):
            try:
                qd = json.loads(qd_raw) if qd_raw.strip() else {}
            except Exception as exc:
                return self.json({"success": False, "error": f"query_def 不是合法 JSON: {_safe_error(exc)}"}, status_code=400)
        elif isinstance(qd_raw, dict):
            qd = qd_raw
        else:
            qd = {}

        title = str(body.get("title") or "").strip()
        description = str(body.get("description") or "").strip()
        try:
            max_rows = int(body.get("max_rows") or 1000)
        except (TypeError, ValueError):
            max_rows = 1000
        max_rows = max(1, min(max_rows, 50000))

        # 保存前先严格校验定义（表/列/操作符/聚合白名单）
        try:
            await self._exec_in_executor(hass, _bv2_validate, qd, db_path)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        def _save():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                now = _get_local_iso(tz)
                exists = conn.execute(
                    f"SELECT 1 FROM {TABLE_API_ENDPOINTS} WHERE name = ?", (name,)
                ).fetchone()
                if exists:
                    conn.execute(
                        f"UPDATE {TABLE_API_ENDPOINTS} SET title = ?, description = ?, "
                        f"query_def = ?, max_rows = ?, updated_at = ? WHERE name = ?",
                        (title, description, json.dumps(qd, ensure_ascii=False), max_rows, now, name),
                    )
                    action = "更新"
                else:
                    conn.execute(
                        f"INSERT INTO {TABLE_API_ENDPOINTS} "
                        f"(name, title, description, query_def, enabled, cache_sql, max_rows, created_at, updated_at) "
                        f"VALUES (?, ?, ?, ?, 1, 1, ?, ?, ?)",
                        (name, title, description, json.dumps(qd, ensure_ascii=False), max_rows, now, now),
                    )
                    action = "新增"
                conn.commit()
                return action
            finally:
                conn.close()

        try:
            action = await self._exec_in_executor(hass, _save)
            return self.json({"success": True, "message": f"接口 '{name}' 已{action}", "name": name})
        except Exception as exc:
            _LOGGER.exception("[ext] 保存接口失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class ExtApiDeleteView(_BaseDBView):
    """新接口管理：删除接口 POST /api/ha_data_store/ext_manage/delete"""

    url = "/api/ha_data_store/ext_manage/delete"
    perm_group = "db_edit"
    name = "api:ha_data_store:ext_manage_delete"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        db_path = self._db_path
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        name = str(body.get("name") or "").strip()
        if not name:
            return self.json({"success": False, "error": "name 不能为空"}, status_code=400)

        def _delete():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                cur = conn.execute(
                    f"DELETE FROM {TABLE_API_ENDPOINTS} WHERE name = ?", (name,)
                )
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

        try:
            n = await self._exec_in_executor(hass, _delete)
            if n == 0:
                return self.json({"success": False, "error": f"接口 '{name}' 不存在"}, status_code=404)
            return self.json({"success": True, "message": f"接口 '{name}' 已删除"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class ExtApiTestView(_BaseDBView):
    """新接口管理：试运行（不保存，直接校验+执行）POST /api/ha_data_store/ext_manage/test"""

    url = "/api/ha_data_store/ext_manage/test"

    perm_group = "db_viewer"
    name = "api:ha_data_store:ext_manage_test"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        db_path = self._db_path
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        qd = body.get("query_def")
        if isinstance(qd, str):
            try:
                qd = json.loads(qd) if qd.strip() else {}
            except Exception as exc:
                return self.json({"success": False, "error": f"query_def 不是合法 JSON: {_safe_error(exc)}"}, status_code=400)
        if not isinstance(qd, dict):
            qd = {}
        values = body.get("values") if isinstance(body.get("values"), dict) else {}
        try:
            max_rows = int(body.get("max_rows") or 50)
        except (TypeError, ValueError):
            max_rows = 50

        try:
            await self._exec_in_executor(hass, _bv2_validate, qd, db_path)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        try:
            result = await self._exec_in_executor(
                hass, _bv2_execute, db_path, qd, values, max_rows
            )
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        return self.json({
            "success": True,
            "sql": result.get("sql"),
            "columns": result.get("columns") or [],
            "rows": result.get("rows") or [],
            "count": result.get("count"),
            "aggs": result.get("aggs") or {},
        })
