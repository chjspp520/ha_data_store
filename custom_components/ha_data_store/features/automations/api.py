"""自动化 API：自建自动化的增删改查、立即执行、运行日志、快速查找、统计。

主要接口
--------
GET/POST/DELETE  /api/ha_data_store/automations            列表 / 新建 / 批量删除
PATCH/DELETE     /api/ha_data_store/automations/{auto_id} 修改 / 删除单个
POST             /api/ha_data_store/automations/{auto_id}/run  立即执行
GET              /api/ha_data_store/automation_logs       运行日志
GET              /api/ha_data_store/automation_lookup     按实体/触发类型快速查找
GET              /api/ha_data_store/automation_stats      统计

对外提供
--------
AutomationsView, AutomationItemView, AutomationRunView,
AutomationLogsView, AutomationLookupView, AutomationStatsView

依赖
----
api_base（_BaseDBView / _get_local_iso / _json_field）
const（TABLE_AUTOMATIONS / TABLE_AUTOMATION_LOGS / AUTOMATION_TRIGGER_TYPES / DEFAULT_TIMEZONE）

维护提示
--------
自动化「引擎本体」在 `automations.py`（触发/条件/动作执行），本文件只负责 HTTP 出入口；
改接口返回结构要同步前端「系统配置 → 🤖 自动化」页。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView, _get_local_iso, _json_field, _safe_error
from ...const import (
    AUTOMATION_TRIGGER_TYPES,
    DEFAULT_TIMEZONE,
    DOMAIN,
    TABLE_AUTOMATIONS,
    TABLE_AUTOMATION_LOGS,
)


class AutomationsView(_BaseDBView):
    """自动化配置：列表查询 + 新增。"""

    url = "/api/ha_data_store/automations"

    perm_group = "db_viewer"
    name = "api:ha_data_store:automations"

    async def get(self, request):
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        try:
            page = max(1, int(request.query.get("page", 1) or 1))
        except Exception:
            page = 1
        try:
            size = max(1, min(200, int(request.query.get("size", 50) or 50)))
        except Exception:
            size = 50
        keyword = (request.query.get("keyword") or "").strip()
        db_path = self._db_path

        def _load() -> tuple[int, list[dict]]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                where, params = "", []
                if keyword:
                    where = "WHERE name LIKE ?"
                    params.append(f"%{keyword}%")
                total = conn.execute(
                    f"SELECT COUNT(*) AS c FROM {TABLE_AUTOMATIONS} {where}", params
                ).fetchone()["c"]
                rows = [dict(r) for r in conn.execute(
                    f"SELECT * FROM {TABLE_AUTOMATIONS} {where} "
                    f"ORDER BY id DESC LIMIT ? OFFSET ?",
                    params + [size, (page - 1) * size],
                ).fetchall()]
                return total, rows
            finally:
                conn.close()

        try:
            total, rows = await self._exec_in_executor(hass, _load)
            for row in rows:
                row["trigger_config"] = _json_field(row.get("trigger_config"), {})
                row["conditions"] = _json_field(row.get("conditions"), [])
                row["actions"] = _json_field(row.get("actions"), [])
            return self.json({
                "success": True, "total": total, "page": page, "size": size, "items": rows,
            })
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request):
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        # 新建自动化属于配置写入（可含任意 service 动作），与修改/运行接口同口径要求 db_edit
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            body = {}
        db_path = self._db_path
        try:
            name = str(body.get("name") or "").strip()
            if not name:
                return self.json({"success": False, "error": "name 不能为空"}, status_code=400)
            trigger_type = str(body.get("trigger_type") or "time").strip()
            # 【v6.14.80】加入 state（状态触发）——
            #   v6.14.76 实现了状态触发，但漏改了这两处入参校验，
            #   保存时被 400 拒绝（前端提示 "trigger_type 仅支持 time / interval"）。
            # 【v7.0.4.0】文案改为按 AUTOMATION_TRIGGER_TYPES 动态拼，加类型时不会再漏。
            if trigger_type not in AUTOMATION_TRIGGER_TYPES:
                return self.json(
                    {"success": False,
                     "error": "trigger_type 仅支持 " + " / ".join(AUTOMATION_TRIGGER_TYPES)},
                    status_code=400,
                )
            trigger_config = _json_field(body.get("trigger_config"), {})
            if not isinstance(trigger_config, dict):
                trigger_config = {}
            # 【v6.14.82】状态触发必须有 entity_id —— 前端有拦截，但绕过前端直接调 API
            #   时（或旧版前端缓存）会建出"永远不会被触发"的规则（entity_id 为空 →
            #   reload_state_watch 跳过订阅），列表里还显示「（未设置实体）」。
            if trigger_type == "state" and not str(trigger_config.get("entity_id") or "").strip():
                return self.json(
                    {"success": False, "error": "状态触发（state）必须填写 trigger_config.entity_id"},
                    status_code=400,
                )
            conditions = _json_field(body.get("conditions"), [])
            if not isinstance(conditions, list):
                conditions = []
            logic = str(body.get("logic") or "all").strip()
            if logic not in ("all", "any"):
                logic = "all"
            # 【v6.14.93】条件分组树：新数据专用。不是 dict → 存空串（走老平铺求值）
            tree = _json_field(body.get("condition_tree"), None)
            tree_json = json.dumps(tree, ensure_ascii=False) if isinstance(tree, dict) and tree.get("items") else ""
            # 【v7.0.4.0】条件触发：条件本身就是触发源 —— 空条件会建出一条
            #   "启动时记录一次基线、之后永远不会触发"的规则，且界面看不出异常。
            if trigger_type == "condition" and not conditions and not tree_json:
                return self.json(
                    {"success": False,
                     "error": "条件触发（condition）必须至少设置一个执行条件"},
                    status_code=400,
                )
            actions = _json_field(body.get("actions"), [])
            if not isinstance(actions, list):
                actions = []
            stop_on_error = 1 if body.get("stop_on_error") else 0
            enabled = 1 if body.get("enabled", True) else 0
            now = _get_local_iso(DEFAULT_TIMEZONE)

            def _insert() -> int:
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    cur = conn.execute(
                        f"INSERT INTO {TABLE_AUTOMATIONS} "
                        f"(name, enabled, trigger_type, trigger_config, conditions, logic, "
                        f"condition_tree, actions, stop_on_error, created_at, updated_at) "
                        f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (name, enabled, trigger_type,
                         json.dumps(trigger_config, ensure_ascii=False),
                         json.dumps(conditions, ensure_ascii=False),
                         logic, tree_json, json.dumps(actions, ensure_ascii=False),
                         stop_on_error, now, now),
                    )
                    conn.commit()
                    return cur.lastrowid
                finally:
                    conn.close()

            new_id = await self._exec_in_executor(hass, _insert)
            next_run = None
            manager = hass.data.get(DOMAIN, {}).get("automation_manager")
            if manager:
                next_run = await manager.recompute_next_run(new_id)
                # 【v6.14.76】规则变了 → 重建状态监听（状态触发型靠它才会被订阅）
                await manager.reload_state_watch()
                # 【v7.0.4.0】条件触发有独立的订阅表，也必须重建
                await manager.reload_cond_watch()
            return self.json({"success": True, "id": new_id, "next_run": next_run})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class AutomationItemView(_BaseDBView):
    """自动化配置：修改（部分更新）+ 删除。"""

    url = "/api/ha_data_store/automations/{auto_id}"

    perm_group = "db_edit"
    name = "api:ha_data_store:automations_item"

    async def put(self, request, auto_id: str = ""):
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        try:
            auto_id = int(auto_id)
        except Exception:
            return self.json({"success": False, "error": "auto_id 无效"}, status_code=400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        db_path = self._db_path
        try:
            fields: list[str] = []
            params: list = []
            if "name" in body:
                fields.append("name = ?")
                params.append(str(body["name"] or "").strip())
            if "enabled" in body:
                fields.append("enabled = ?")
                params.append(1 if body["enabled"] else 0)
            if "trigger_type" in body:
                ttype = str(body["trigger_type"] or "").strip()
                # 【v6.14.80】与新增路径同步加入 state
                # 【v7.0.4.0】文案按常量拼，加类型时不用再改这里
                if ttype not in AUTOMATION_TRIGGER_TYPES:
                    return self.json(
                        {"success": False,
                         "error": "trigger_type 仅支持 " + " / ".join(AUTOMATION_TRIGGER_TYPES)},
                        status_code=400,
                    )
                fields.append("trigger_type = ?")
                params.append(ttype)
            if "trigger_config" in body:
                cfg = _json_field(body["trigger_config"], {})
                if not isinstance(cfg, dict):
                    cfg = {}
                fields.append("trigger_config = ?")
                params.append(json.dumps(cfg, ensure_ascii=False))
            if "conditions" in body:
                conds = _json_field(body["conditions"], [])
                if not isinstance(conds, list):
                    conds = []
                fields.append("conditions = ?")
                params.append(json.dumps(conds, ensure_ascii=False))
            if "logic" in body:
                logic = str(body["logic"] or "all").strip()
                if logic not in ("all", "any"):
                    logic = "all"
                fields.append("logic = ?")
                params.append(logic)
            # 【v6.14.93】条件分组树（新数据）。传 null / 空 dict = 清空，回到老平铺模式
            if "condition_tree" in body:
                tree = _json_field(body["condition_tree"], None)
                tree_json = (json.dumps(tree, ensure_ascii=False)
                             if isinstance(tree, dict) and tree.get("items") else "")
                fields.append("condition_tree = ?")
                params.append(tree_json)
            if "actions" in body:
                acts = _json_field(body["actions"], [])
                if not isinstance(acts, list):
                    acts = []
                fields.append("actions = ?")
                params.append(json.dumps(acts, ensure_ascii=False))
            if "stop_on_error" in body:
                fields.append("stop_on_error = ?")
                params.append(1 if body["stop_on_error"] else 0)
            if not fields:
                return self.json({"success": False, "error": "没有可更新的字段"}, status_code=400)
            # 【v7.0.4.0】条件触发：条件就是触发源。PUT 是部分更新，必须把
            #   「库里的旧值 + 本次提交」合并后再判空 —— 只传 trigger_type=condition
            #   而不带 conditions 时，条件来自库里的旧值，仍然合法。
            if ("trigger_type" in body) or ("conditions" in body) or ("condition_tree" in body):
                def _read_cur():
                    conn = sqlite3.connect(db_path, timeout=30)
                    try:
                        conn.row_factory = sqlite3.Row
                        row = conn.execute(
                            f"SELECT trigger_type, conditions, condition_tree "
                            f"FROM {TABLE_AUTOMATIONS} WHERE id = ?",
                            (auto_id,),
                        ).fetchone()
                        return dict(row) if row else None
                    finally:
                        conn.close()

                cur_row = await self._exec_in_executor(hass, _read_cur)
                if cur_row is None:
                    return self.json({"success": False, "error": "自动化不存在"}, status_code=404)
                final_tt = str(body.get("trigger_type") or cur_row.get("trigger_type") or "").strip()
                if final_tt == "condition":
                    if "conditions" in body:
                        final_conds = _json_field(body.get("conditions"), [])
                    else:
                        final_conds = _json_field(cur_row.get("conditions"), [])
                    if not isinstance(final_conds, list):
                        final_conds = []
                    if "condition_tree" in body:
                        final_tree = _json_field(body.get("condition_tree"), None)
                    else:
                        final_tree = _json_field(cur_row.get("condition_tree"), None)
                    final_has_tree = isinstance(final_tree, dict) and bool(final_tree.get("items"))
                    if not final_conds and not final_has_tree:
                        return self.json(
                            {"success": False,
                             "error": "条件触发（condition）必须至少设置一个执行条件"},
                            status_code=400,
                        )
            # 修改后强制重新计算 next_run（旧值作废，避免过期立即触发）
            fields.append("next_run = ''")
            fields.append("updated_at = ?")
            params.append(_get_local_iso(DEFAULT_TIMEZONE))
            params.append(auto_id)

            def _update() -> int:
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    cur = conn.execute(
                        f"UPDATE {TABLE_AUTOMATIONS} SET {', '.join(fields)} WHERE id = ?",
                        params,
                    )
                    conn.commit()
                    return cur.rowcount
                finally:
                    conn.close()

            affected = await self._exec_in_executor(hass, _update)
            if not affected:
                return self.json({"success": False, "error": "自动化不存在"}, status_code=404)
            next_run = None
            manager = hass.data.get(DOMAIN, {}).get("automation_manager")
            if manager:
                next_run = await manager.recompute_next_run(auto_id)
                # 【v6.14.76】改过的规则要重新订阅（实体可能换了、可能从定时改成状态触发）
                await manager.reload_state_watch()
                # 【v7.0.4.0】条件触发的条件变了 → 订阅实体集合也要跟着换
                await manager.reload_cond_watch()
            return self.json({"success": True, "id": auto_id, "next_run": next_run})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request, auto_id: str = ""):
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        try:
            auto_id = int(auto_id)
        except Exception:
            return self.json({"success": False, "error": "auto_id 无效"}, status_code=400)
        db_path = self._db_path

        def _delete() -> int:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                cur = conn.execute(
                    f"DELETE FROM {TABLE_AUTOMATIONS} WHERE id = ?", (auto_id,)
                )
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

        try:
            affected = await self._exec_in_executor(hass, _delete)
            if not affected:
                return self.json({"success": False, "error": "自动化不存在"}, status_code=404)
            # 【v6.14.76】删掉的规则必须解绑 —— 否则状态监听还留着它，
            #   下次状态变化会执行一条用户以为已经删掉的规则。
            manager = hass.data.get(DOMAIN, {}).get("automation_manager")
            if manager:
                await manager.reload_state_watch()
                # 【v7.0.4.0】条件触发同理：删掉的规则不能还留在订阅表里
                await manager.reload_cond_watch()
            return self.json({"success": True, "id": auto_id})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class AutomationRunView(_BaseDBView):
    """手动触发自动化（?force=1 跳过条件直接执行）。"""

    url = "/api/ha_data_store/automations/{auto_id}/run"

    perm_group = "db_edit"
    name = "api:ha_data_store:automations_run"

    async def post(self, request, auto_id: str = ""):
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        try:
            auto_id = int(auto_id)
        except Exception:
            return self.json({"success": False, "error": "auto_id 无效"}, status_code=400)
        force = request.query.get("force", "") in ("1", "true", "True", "yes", "on")
        # 【v6.14.92】?dry=1 → 只算条件、不执行动作
        dry = request.query.get("dry", "") in ("1", "true", "True", "yes", "on")
        manager = hass.data.get(DOMAIN, {}).get("automation_manager")
        if not manager:
            return self.json({"success": False, "error": "自动化引擎未运行"}, status_code=500)
        try:
            result = await manager.run_by_id(auto_id, force=force, dry_run=dry)
            return self.json(result)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class AutomationLogsView(_BaseDBView):
    """自动化执行记录：分页查询 + 清理。"""

    url = "/api/ha_data_store/automation_logs"

    perm_group = "db_viewer"
    name = "api:ha_data_store:automation_logs"

    async def get(self, request):
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        auto_id = (request.query.get("automation_id") or "").strip()
        status = (request.query.get("status") or "").strip()
        keyword = (request.query.get("keyword") or "").strip()
        date = (request.query.get("date") or "").strip()
        try:
            page = max(1, int(request.query.get("page", 1) or 1))
        except Exception:
            page = 1
        try:
            size = int(request.query.get("limit", 0) or 0)
        except Exception:
            size = 0
        if size <= 0:
            try:
                size = int(request.query.get("size", 20) or 20)
            except Exception:
                size = 20
        size = max(1, min(200, size))
        try:
            offset = max(0, int(request.query.get("offset", 0) or 0))
        except Exception:
            offset = 0
        offset_val = offset if offset else (page - 1) * size
        db_path = self._db_path

        def _load() -> tuple[int, list[dict]]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                where, params = [], []
                if auto_id:
                    where.append("automation_id = ?")
                    params.append(auto_id)
                if keyword:
                    where.append("automation_name LIKE ?")
                    params.append(f"%{keyword}%")
                if status:
                    where.append("status = ?")
                    params.append(status)
                if date:
                    where.append("substr(trigger_time,1,10) = ?")
                    params.append(date)
                where_sql = ("WHERE " + " AND ".join(where)) if where else ""
                total = conn.execute(
                    f"SELECT COUNT(*) AS c FROM {TABLE_AUTOMATION_LOGS} {where_sql}", params
                ).fetchone()["c"]
                stats_row = conn.execute(
                    f"SELECT COUNT(*) AS run_count, "
                    f"SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS success_count, "
                    f"SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_count, "
                    f"SUM(CASE WHEN status = 'partial_failed' THEN 1 ELSE 0 END) AS partial_failed_count, "
                    f"SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped_count, "
                    f"AVG(duration_ms) AS avg_duration_ms, "
                    f"MIN(duration_ms) AS min_duration_ms, "
                    f"MAX(duration_ms) AS max_duration_ms, "
                    f"MAX(trigger_time) AS last_run, "
                    f"MIN(trigger_time) AS first_run "
                    f"FROM {TABLE_AUTOMATION_LOGS} {where_sql}",
                    params,
                ).fetchone()
                stats = {k: (v or 0) for k, v in dict(stats_row).items()}
                stats["avg_duration_ms"] = round(stats["avg_duration_ms"], 1) if stats["avg_duration_ms"] else 0
                stats["min_duration_ms"] = stats["min_duration_ms"] or 0
                stats["max_duration_ms"] = stats["max_duration_ms"] or 0
                stats["success_rate"] = round(stats["success_count"] / stats["run_count"] * 100, 1) if stats["run_count"] else 0.0
                rows = [dict(r) for r in conn.execute(
                    f"SELECT * FROM {TABLE_AUTOMATION_LOGS} {where_sql} "
                    f"ORDER BY id DESC LIMIT ? OFFSET ?",
                    params + [size, offset_val],
                ).fetchall()]
                return total, stats, rows
            finally:
                conn.close()

        try:
            total, stats, rows = await self._exec_in_executor(hass, _load)
            for row in rows:
                row["conditions_checked"] = _json_field(row.get("conditions_checked"), [])
                row["actions_result"] = _json_field(row.get("actions_result"), [])
            return self.json({
                "success": True, "total": total, "page": page, "size": size,
                "run_count": stats.get("run_count", 0),
                "success_count": stats.get("success_count", 0),
                "stats": stats, "items": rows,
            })
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request):
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        # 清理执行日志同属写入操作，要求 db_edit
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            days = max(1, int(request.query.get("days", 0) or 0))
        except Exception:
            days = 0
        auto_id = (request.query.get("automation_id") or "").strip()
        db_path = self._db_path

        def _clean() -> int:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                if auto_id:
                    cur = conn.execute(
                        f"DELETE FROM {TABLE_AUTOMATION_LOGS} WHERE automation_id = ?",
                        (auto_id,),
                    )
                elif days > 0:
                    # 与引擎写入格式保持一致（YYYY-MM-DD HH:MM:SS，空格分隔）
                    cutoff_str = (
                        datetime.utcnow()
                        + timedelta(hours=DEFAULT_TIMEZONE, days=-days)
                    ).strftime("%Y-%m-%d %H:%M:%S")
                    cur = conn.execute(
                        f"DELETE FROM {TABLE_AUTOMATION_LOGS} WHERE created_at < ?",
                        (cutoff_str,),
                    )
                else:
                    return -1
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

        try:
            affected = await self._exec_in_executor(hass, _clean)
            if affected < 0:
                return self.json(
                    {"success": False, "error": "需要 days 或 automation_id 参数"}, status_code=400
                )
            return self.json({"success": True, "deleted": affected})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class AutomationLookupView(_BaseDBView):
    """按名称查询指定自动化的详细信息（完整配置 + 执行统计 + 最近执行记录）。

    GET /api/ha_data_store/automation_lookup?name=自动化名称[&fuzzy=1][&date=YYYY-MM-DD][&limit=5]
    - 默认精确匹配（name = ?）；传 fuzzy=1 时改为 LIKE 模糊匹配
    - date 可选：recent_logs 仅返回指定日期的执行记录（按 trigger_time 日期过滤）
    - limit 可选：recent_logs 条数限制（默认 5，上限 50）
    - 返回 items 数组（按 id 倒序，同名/模糊匹配的全部返回），每项含：
        trigger_config / conditions / actions（JSON 已解析）
        run_count / success_count / failed_count / skipped_count 统计
        recent_logs：最近执行记录（含 conditions_checked / actions_result 已解析）
    """

    url = "/api/ha_data_store/automation_lookup"

    perm_group = "db_viewer"
    name = "api:ha_data_store:automation_lookup"

    async def get(self, request):
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        name = (request.query.get("name") or "").strip()
        if not name:
            return self.json({"success": False, "error": "name 不能为空"}, status_code=400)
        fuzzy = (request.query.get("fuzzy") or "").strip() in ("1", "true", "True", "yes", "on")
        date = (request.query.get("date") or "").strip()
        try:
            log_limit = max(1, min(50, int(request.query.get("limit", 5) or 5)))
        except Exception:
            log_limit = 5
        db_path = self._db_path

        def _load() -> list[dict]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                if fuzzy:
                    rows = conn.execute(
                        f"SELECT * FROM {TABLE_AUTOMATIONS} WHERE name LIKE ? ORDER BY id DESC",
                        (f"%{name}%",),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT * FROM {TABLE_AUTOMATIONS} WHERE name = ? ORDER BY id DESC",
                        (name,),
                    ).fetchall()
                items = []
                for r in rows:
                    item = dict(r)
                    stats = conn.execute(
                        f"SELECT COUNT(*) AS run_count, "
                        f"SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS success_count, "
                        f"SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_count, "
                        f"SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped_count "
                        f"FROM {TABLE_AUTOMATION_LOGS} WHERE automation_id = ?",
                        (item["id"],),
                    ).fetchone()
                    item.update({k: (v or 0) for k, v in dict(stats).items()})
                    logs = conn.execute(
                        f"SELECT * FROM {TABLE_AUTOMATION_LOGS} WHERE automation_id = ? "
                        f"AND substr(trigger_time,1,10) = ? "
                        f"ORDER BY id DESC LIMIT ?",
                        (item["id"], date, log_limit),
                    ).fetchall() if date else conn.execute(
                        f"SELECT * FROM {TABLE_AUTOMATION_LOGS} WHERE automation_id = ? "
                        f"ORDER BY id DESC LIMIT ?",
                        (item["id"], log_limit),
                    ).fetchall()
                    item["recent_logs"] = [dict(l) for l in logs]
                    items.append(item)
                return items
            finally:
                conn.close()

        try:
            items = await self._exec_in_executor(hass, _load)
            if not items:
                return self.json(
                    {"success": False, "error": f"未找到自动化: {name}"}, status_code=404
                )
            for item in items:
                item["trigger_config"] = _json_field(item.get("trigger_config"), {})
                item["conditions"] = _json_field(item.get("conditions"), [])
                item["actions"] = _json_field(item.get("actions"), [])
                for log in item.get("recent_logs") or []:
                    log["conditions_checked"] = _json_field(log.get("conditions_checked"), [])
                    log["actions_result"] = _json_field(log.get("actions_result"), [])
            return self.json({"success": True, "total": len(items), "items": items})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class AutomationStatsView(_BaseDBView):
    """自动化运行统计汇总（日常使用）。

    GET /api/ha_data_store/automation_stats?[date=YYYY-MM-DD][&limit=20]
    - date 可选：指定"今日统计"的日期（默认系统当前日期，东八区）
    - limit 可选：排行条数（默认 20，上限 50）
    - 返回三部分：
        today    : 指定日期执行统计（run_count/success/failed/skipped + date）
        total    : 全部累计统计（同上 + automation_count 自动化总数）
        ranking  : 各自动化执行排行（run_count DESC，含 success_rate 成功率）
    """

    url = "/api/ha_data_store/automation_stats"

    perm_group = "db_viewer"
    name = "api:ha_data_store:automation_stats"

    async def get(self, request):
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        date = (request.query.get("date") or "").strip()
        try:
            limit = max(1, min(50, int(request.query.get("limit", 20) or 20)))
        except Exception:
            limit = 20
        db_path = self._db_path

        def _load() -> dict:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                if not date:
                    date = (datetime.utcnow() + timedelta(hours=DEFAULT_TIMEZONE)).strftime("%Y-%m-%d")

                def _stat(where_sql: str = "", params: tuple = ()) -> dict:
                    row = conn.execute(
                        f"SELECT COUNT(*) AS run_count, "
                        f"SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS success_count, "
                        f"SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_count, "
                        f"SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped_count "
                        f"FROM {TABLE_AUTOMATION_LOGS} {where_sql}",
                        params,
                    ).fetchone()
                    return {k: (v or 0) for k, v in dict(row).items()}

                today = _stat("WHERE substr(trigger_time,1,10) = ?", (date,))
                today["date"] = date
                total = _stat()
                total["automation_count"] = conn.execute(
                    f"SELECT COUNT(*) AS c FROM {TABLE_AUTOMATIONS}"
                ).fetchone()["c"]
                ranking = [dict(r) for r in conn.execute(
                    f"SELECT automation_id, automation_name, "
                    f"COUNT(*) AS run_count, "
                    f"SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS success_count, "
                    f"SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_count, "
                    f"SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped_count, "
                    f"MAX(trigger_time) AS last_run "
                    f"FROM {TABLE_AUTOMATION_LOGS} "
                    f"GROUP BY automation_id, automation_name "
                    f"ORDER BY run_count DESC LIMIT ?",
                    (limit,),
                ).fetchall()]
                for r in ranking:
                    r["run_count"] = r.get("run_count") or 0
                    r["success_count"] = r.get("success_count") or 0
                    r["failed_count"] = r.get("failed_count") or 0
                    r["skipped_count"] = r.get("skipped_count") or 0
                    rate = (r["success_count"] / r["run_count"] * 100) if r["run_count"] else 0.0
                    r["success_rate"] = round(rate, 1)
                return {"today": today, "total": total, "ranking": ranking}
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(hass, _load)
            return self.json({"success": True, **result})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
