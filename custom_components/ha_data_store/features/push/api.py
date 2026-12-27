"""实体→网络 HTTP 视图：推送目标管理 / 外部数据读取 / 控制与能力发现 / 审计日志。"""
from __future__ import annotations

import json
import logging
import re
import secrets
import sqlite3

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import (
    DEFAULT_TIMEZONE,
    DOMAIN,
    PUSH_CONTROL_DEFAULT_RATE_LIMIT,
    TABLE_CONTROL_LOGS,
    TABLE_PUSH_TARGETS,
)
from ...core.api_base import _BaseDBView, _get_client_ip, _get_local_iso, _safe_error
from .push_control import (
    build_capabilities,
    catalog_overview,
    execute_control,
    truthy as _pc_truthy,
)

_LOGGER = logging.getLogger(__name__)


def _extract_nested_value_static(attrs: dict, path: str):
    """根据点号路径从字典中提取值。"""
    if not path or not attrs:
        return None
    val = attrs
    for p in path.split("."):
        if isinstance(val, dict):
            val = val.get(p)
        else:
            return None
    return val


def _load_push_target_by_token(db_path: str, column: str, token: str,
                               need_control: bool = False) -> dict | None:
    """按 token 查目标。need_control=True 时额外要求 control_enabled=1。"""
    if column not in ("push_token", "control_token"):
        return None
    sql = f"SELECT * FROM {TABLE_PUSH_TARGETS} WHERE {column} = ? AND enabled = 1"
    if need_control:
        sql += " AND control_enabled = 1"
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(sql, (token,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


class PushTargetsView(_BaseDBView):
    """管理数据访问目标（读 token + 控制 token）。

    GET    列表（JSON 字段已解析为对象）
    POST   新增（无 id）或更新（带 id）
    DELETE 删除（按 id / entity_id / token）
    """

    url = "/api/ha_data_store/push_targets"

    perm_group = "db_edit"
    name = "api:ha_data_store:push_targets"

    @staticmethod
    def _normalize_row(row: dict) -> dict:
        for key, fallback in (
            ("field_mapping", {}), ("param_constraints", {}), ("allowed_actions", []),
        ):
            raw = row.get(key)
            if isinstance(raw, str):
                try:
                    row[key] = json.loads(raw) if raw.strip() else fallback
                except Exception:
                    row[key] = fallback
            elif raw is None:
                row[key] = fallback
        for key in ("control_enabled", "allow_raw_service", "enabled"):
            row[key] = 1 if row.get(key) else 0
        try:
            row["rate_limit_per_min"] = int(row.get("rate_limit_per_min") or 0)
        except (TypeError, ValueError):
            row["rate_limit_per_min"] = 0
        return row

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp

        def _query():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                rows = [dict(r) for r in conn.execute(
                    f"SELECT * FROM {TABLE_PUSH_TARGETS} ORDER BY entity_id, id"
                ).fetchall()]
            finally:
                conn.close()
            return [self._normalize_row(r) for r in rows]

        try:
            data = await self._exec_in_executor(hass, _query)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体必须是 JSON 对象"}, status_code=400)

        try:
            target_id = int(body.get("id") or 0)
        except (TypeError, ValueError):
            target_id = 0

        entity_id = str(body.get("entity_id") or "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "entity_id 不能为空"}, status_code=400)
        if not re.fullmatch(r"[a-z_][a-z0-9_]*\.[a-z0-9_]+", entity_id):
            return self.json(
                {"success": False, "error": f"entity_id 格式非法: {entity_id}"},
                status_code=400,
            )

        name = str(body.get("name") or entity_id).strip() or entity_id
        body_mode = str(body.get("body_mode") or "full").strip().lower()
        if body_mode not in ("full", "compact", "custom"):
            body_mode = "full"

        field_mapping = body.get("field_mapping")
        if isinstance(field_mapping, dict):
            field_mapping = json.dumps(field_mapping, ensure_ascii=False)
        elif not (isinstance(field_mapping, str) and field_mapping.strip()):
            field_mapping = "{}"

        try:
            interval_min = max(0, int(body.get("interval_min") or 0))
        except (TypeError, ValueError):
            interval_min = 0

        control_enabled = 1 if _pc_truthy(body.get("control_enabled")) else 0
        allow_raw = 1 if _pc_truthy(body.get("allow_raw_service")) else 0

        allowed = body.get("allowed_actions")
        if isinstance(allowed, str):
            try:
                allowed = json.loads(allowed) if allowed.strip() else []
            except Exception:
                allowed = [x.strip() for x in allowed.split(",")]
        if not isinstance(allowed, (list, tuple)):
            allowed = []
        allowed_actions = json.dumps(
            [a for a in (str(x).strip() for x in allowed) if a], ensure_ascii=False)

        constraints = body.get("param_constraints")
        if isinstance(constraints, dict):
            param_constraints = json.dumps(constraints, ensure_ascii=False)
        elif isinstance(constraints, str) and constraints.strip():
            param_constraints = constraints
        else:
            param_constraints = "{}"

        try:
            rate_limit = int(body.get("rate_limit_per_min", PUSH_CONTROL_DEFAULT_RATE_LIMIT))
        except (TypeError, ValueError):
            rate_limit = PUSH_CONTROL_DEFAULT_RATE_LIMIT
        rate_limit = max(0, rate_limit)

        now = _get_local_iso(DEFAULT_TIMEZONE)
        columns = (
            entity_id, name, body_mode, field_mapping, interval_min,
            control_enabled, allowed_actions, param_constraints, rate_limit, allow_raw,
        )

        def _upsert() -> dict:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                if target_id:
                    row = conn.execute(
                        f"SELECT push_token, control_token FROM {TABLE_PUSH_TARGETS} WHERE id = ?",
                        (target_id,),
                    ).fetchone()
                    if not row:
                        raise LookupError(f"目标 id={target_id} 不存在")
                    push_token = row["push_token"] or secrets.token_urlsafe(24)
                    control_token = row["control_token"] or secrets.token_urlsafe(24)
                    conn.execute(
                        f"""
                        UPDATE {TABLE_PUSH_TARGETS} SET
                            entity_id = ?, name = ?, body_mode = ?, field_mapping = ?,
                            interval_min = ?, control_enabled = ?, allowed_actions = ?,
                            param_constraints = ?, rate_limit_per_min = ?, allow_raw_service = ?,
                            push_token = ?, control_token = ?, enabled = 1, updated_at = ?
                        WHERE id = ?
                        """,
                        (*columns, push_token, control_token, now, target_id),
                    )
                    new_id = target_id
                else:
                    # 与个人账单上报 token 同口径：secrets.token_urlsafe(24)
                    push_token = secrets.token_urlsafe(24)
                    control_token = secrets.token_urlsafe(24)
                    cursor = conn.execute(
                        f"""
                        INSERT INTO {TABLE_PUSH_TARGETS}
                            (entity_id, name, body_mode, field_mapping, interval_min,
                             control_enabled, allowed_actions, param_constraints,
                             rate_limit_per_min, allow_raw_service,
                             push_token, control_token, url, enabled, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', 1, ?, ?)
                        """,
                        (*columns, push_token, control_token, now, now),
                    )
                    new_id = cursor.lastrowid
                conn.commit()
                return {"id": new_id, "push_token": push_token, "control_token": control_token}
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(hass, _upsert)
            return self.json({
                "success": True,
                "message": f"数据访问 {entity_id} 已保存",
                **result,
            })
        except LookupError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=404)
        except Exception as exc:
            _LOGGER.exception("保存数据访问目标失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp

        token = (request.query.get("token") or "").strip()
        entity_id = (request.query.get("entity_id") or "").strip()
        # 注意：sqlite3.execute 的 parameters 必须是序列，单个值也要包成 (v,)
        where: str = ""
        param: tuple = ()
        if token:
            where = "push_token = ? OR control_token = ?"
            param = (token, token)
        elif entity_id:
            where = "entity_id = ?"
            param = (entity_id,)
        else:
            try:
                target_id = int((request.query.get("id") or "0").strip())
            except (TypeError, ValueError):
                target_id = 0
            if target_id <= 0:
                return self.json(
                    {"success": False, "error": "需要 id / entity_id / token 参数"},
                    status_code=400,
                )
            where = "id = ?"
            param = (target_id,)

        def _delete() -> int:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                cursor = conn.execute(f"DELETE FROM {TABLE_PUSH_TARGETS} WHERE {where}", param)
                conn.commit()
                return cursor.rowcount
            finally:
                conn.close()

        try:
            removed = await self._exec_in_executor(hass, _delete)
            if not removed:
                return self.json({"success": False, "error": "未找到匹配的配置"}, status_code=404)
            return self.json({"success": True, "message": f"已删除 {removed} 条数据访问配置"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class PushDataView(_BaseDBView):
    """外部系统通过生成的 URL 读取实体数据。"""

    url = "/api/ha_data_store/push_data/{push_token}"

    perm_group = "api_data"
    name = "api:ha_data_store:push_data"
    # token + 全局 API Key 双凭证（与个人账单上报一致）；handler 校验目标 enabled
    # 不再 auth_public：由 _BaseDBView 统一鉴权，权限矩阵 g37/push:data 生效

    async def get(self, request: web.Request, push_token: str = "") -> web.Response:
        try:
            db_path = self._db_path
            hass: HomeAssistant = request.app["hass"]
            push_token = push_token.strip()
            if not push_token:
                return self.json({"success": False, "error": "缺少 push_token"}, status_code=400)

            # 鉴权由 _BaseDBView._check_request_auth 统一处理（API Key + 策略 + token）
            if not hass.data.get(DOMAIN, {}).get("api_enabled", True):
                return web.Response(status=403)

            def _get_target():
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    conn.row_factory = sqlite3.Row
                    row = conn.execute(
                        f"SELECT * FROM {TABLE_PUSH_TARGETS} WHERE push_token = ? AND enabled = 1",
                        (push_token,),
                    ).fetchone()
                    return dict(row) if row else None
                finally:
                    conn.close()

            target = await self._exec_in_executor(hass, _get_target)
            if not target:
                return self.json({"success": False, "error": "无效的 token"}, status_code=404)

            entity_id = target["entity_id"]
            state_obj = hass.states.get(entity_id)
            if not state_obj:
                return self.json({"success": False, "error": f"实体 {entity_id} 不存在"}, status_code=404)

            body_mode = target.get("body_mode", "full")
            if body_mode == "compact":
                data = {
                    "entity_id": entity_id,
                    "state": state_obj.state,
                    "last_updated": str(state_obj.last_updated) if state_obj.last_updated else "",
                }
            elif body_mode == "custom":
                data = {"entity_id": entity_id, "state": state_obj.state}
                try:
                    fm = json.loads(target.get("field_mapping", "{}"))
                except Exception:
                    fm = {}
                attrs = state_obj.attributes or {}
                for src_field, target_col in fm.items():
                    if target_col == "__node__":
                        data[src_field] = _extract_nested_value_static(attrs, src_field)
                    else:
                        val = _extract_nested_value_static(attrs, src_field)
                        data[target_col] = val
            else:
                attrs = state_obj.attributes
                data = {
                    "entity_id": entity_id,
                    "state": state_obj.state,
                    "attributes": dict(attrs) if isinstance(attrs, dict) else {},
                    "last_updated": str(state_obj.last_updated) if state_obj.last_updated else "",
                }

            return self.json({"success": True, "data": data})
        except Exception as exc:
            _LOGGER.exception("PushDataView 异常")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request, push_token: str = "") -> web.Response:
        """读地址不接受写入：给出明确指引，避免调用方误以为控制被静默忽略。"""
        return self.json({
            "success": False,
            "error": "读数据地址仅支持 GET；控制请使用控制地址 "
                     "POST /api/ha_data_store/push_control/{control_token}",
        }, status_code=405)


class PushControlView(_BaseDBView):
    """外部系统通过控制地址触发实体动作（仅 POST）。

    POST /api/ha_data_store/push_control/{control_token}

      Body（动作模式，推荐）:
        {"action": "set_temperature", "params": {"temperature": 26}}
        {"action": "set_cover_position", "params": {"position": 30}, "wait_state": true}

      Body（raw 模式，需该目标开启 allow_raw_service）:
        {"service": "climate.set_temperature", "data": {"temperature": 26}}
        （raw 只允许调用实体自身域，且禁止 shell_command / homeassistant 等域）

    鉴权：control_token + 全局 API Key 双凭证；同时受「API 访问」与「实体网络控制」两个总开关约束。
    """

    url = "/api/ha_data_store/push_control/{control_token}"
    perm_group = "push_control"
    name = "api:ha_data_store:push_control"
    # token + 全局 API Key 双凭证；_BaseDBView 统一鉴权，权限矩阵 g37/push:control 生效

    async def post(self, request: web.Request, control_token: str = "") -> web.Response:
        try:
            db_path = self._db_path
            hass: HomeAssistant = request.app["hass"]
            control_token = (control_token or "").strip()
            if not control_token:
                return self.json({"success": False, "error": "缺少 control_token"}, status_code=400)
            if (resp := self._check_master_switch(hass)):
                return resp
            if (resp := self._check_push_control_enabled(hass)):
                return resp

            target = await self._exec_in_executor(
                hass, _load_push_target_by_token, db_path, "control_token", control_token, True)
            if not target:
                return self.json(
                    {"success": False,
                     "error": "无效的 control_token，或该目标未开启控制"},
                    status_code=404,
                )

            try:
                body = await request.json()
            except Exception:
                return self.json({"success": False, "error": "请求体不是合法的 JSON"},
                                 status_code=400)
            if not isinstance(body, dict):
                return self.json({"success": False, "error": "请求体必须是 JSON 对象"},
                                 status_code=400)

            result = await execute_control(hass, target, body, _get_client_ip(request))
            status = 200 if result.get("success") else int(result.get("code") or 400)
            return self.json(result, status_code=status)
        except Exception as exc:
            _LOGGER.exception("PushControlView 异常")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def get(self, request: web.Request, control_token: str = "") -> web.Response:
        """控制接口不响应 GET：避免被浏览器预取 / 日志重放 / 爬虫误触发。"""
        return self.json({
            "success": False,
            "error": "控制接口仅支持 POST（防止被预取、代理缓存或日志重放触发）",
        }, status_code=405)


class PushCapabilitiesView(_BaseDBView):
    """能力发现：GET /api/ha_data_store/push_capabilities/{control_token}

    返回该 token 实际被授权且实体支持的动作与参数 schema，
    供第三方系统自动发现能力，无需硬编码动作名。
    """

    url = "/api/ha_data_store/push_capabilities/{control_token}"
    perm_group = "push_control"
    name = "api:ha_data_store:push_capabilities"
    # 同 PushControlView：control_token + 全局 API Key 双凭证，g37/push:capabilities

    async def get(self, request: web.Request, control_token: str = "") -> web.Response:
        try:
            db_path = self._db_path
            hass: HomeAssistant = request.app["hass"]
            control_token = (control_token or "").strip()
            if not control_token:
                return self.json({"success": False, "error": "缺少 control_token"}, status_code=400)
            if (resp := self._check_master_switch(hass)):
                return resp
            if (resp := self._check_push_control_enabled(hass)):
                return resp

            target = await self._exec_in_executor(
                hass, _load_push_target_by_token, db_path, "control_token", control_token, True)
            if not target:
                return self.json(
                    {"success": False,
                     "error": "无效的 control_token，或该目标未开启控制"},
                    status_code=404,
                )

            caps = build_capabilities(hass, target["entity_id"], target.get("allowed_actions"))
            caps["allow_raw_service"] = bool(target.get("allow_raw_service"))
            try:
                caps["rate_limit_per_min"] = int(target.get("rate_limit_per_min") or 0)
            except (TypeError, ValueError):
                caps["rate_limit_per_min"] = 0
            caps["name"] = target.get("name") or target.get("entity_id")
            return self.json({"success": True, "data": caps})
        except Exception as exc:
            _LOGGER.exception("PushCapabilitiesView 异常")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class PushEntityCapabilitiesView(_BaseDBView):
    """db_viewer 用：GET /api/ha_data_store/push_entity_capabilities?entity_id=xxx

    返回该实体的可控动作与参数 schema（用于配置向导渲染）；
    不传 entity_id 时返回整个动作目录概览（哪些域支持控制）。
    """

    url = "/api/ha_data_store/push_entity_capabilities"

    perm_group = "db_viewer"
    name = "api:ha_data_store:push_entity_capabilities"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp

        entity_id = (request.query.get("entity_id") or "").strip()
        if not entity_id:
            return self.json({"success": True, "data": {"catalog": catalog_overview()}})
        if not re.fullmatch(r"[a-z_][a-z0-9_]*\.[a-z0-9_]+", entity_id):
            return self.json({"success": False, "error": f"entity_id 格式非法: {entity_id}"},
                             status_code=400)

        try:
            caps = build_capabilities(hass, entity_id, None)
            return self.json({"success": True, "data": caps})
        except Exception as exc:
            _LOGGER.exception("PushEntityCapabilitiesView 异常")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class PushControlLogsView(_BaseDBView):
    """控制审计日志：GET /api/ha_data_store/push_control_logs

    查询参数：limit(默认 100, 最大 500) / entity_id / success(1|0) / target_id
    """

    url = "/api/ha_data_store/push_control_logs"

    perm_group = "db_viewer"
    name = "api:ha_data_store:push_control_logs"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp

        try:
            limit = int((request.query.get("limit") or "100").strip())
        except ValueError:
            limit = 100
        limit = max(1, min(limit, 500))
        entity_id = (request.query.get("entity_id") or "").strip()
        success = (request.query.get("success") or "").strip()
        try:
            target_id = int((request.query.get("target_id") or "0").strip())
        except ValueError:
            target_id = 0

        where, params = [], []
        if entity_id:
            where.append("entity_id = ?")
            params.append(entity_id)
        if success in ("0", "1"):
            where.append("success = ?")
            params.append(int(success))
        if target_id:
            where.append("target_id = ?")
            params.append(target_id)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        params.append(limit)

        def _query():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                return [dict(r) for r in conn.execute(
                    f"SELECT * FROM {TABLE_CONTROL_LOGS}{clause} "
                    f"ORDER BY id DESC LIMIT ?",
                    tuple(params),
                ).fetchall()]
            finally:
                conn.close()

        def _clear():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                cursor = conn.execute(f"DELETE FROM {TABLE_CONTROL_LOGS}")
                conn.commit()
                return cursor.rowcount
            finally:
                conn.close()

        try:
            if (request.query.get("clear") or "").strip() in ("1", "true"):
                removed = await self._exec_in_executor(hass, _clear)
                return self.json({"success": True, "message": f"已清空 {removed} 条控制日志"})
            rows = await self._exec_in_executor(hass, _query)
            for row in rows:
                raw = row.get("params")
                if isinstance(raw, str):
                    try:
                        row["params"] = json.loads(raw) if raw.strip() else {}
                    except Exception:
                        row["params"] = {}
            return self.json({"success": True, "data": rows})
        except Exception as exc:
            _LOGGER.exception("PushControlLogsView 异常")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
