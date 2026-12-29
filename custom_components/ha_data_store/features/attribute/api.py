"""属性提取（前台“属性类/属性提取”）HTTP 视图：属性类型、配置、实体映射、手动触发、总开关。"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import Any

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import (
    ATTR_MODE_COMM,
    ATTR_MODE_FIELDS,
    ATTR_MODE_LIST,
    ATTR_MODE_MULTI,
    CATEGORY_ATTRIBUTE,
    COMM_COLUMNS,
    COMM_COLUMN_TYPES,
    COMM_DEFAULT_TYPE_NAME,
    COMM_FIELDS,
    COMM_INDEX_DEFS,
    COMM_REQUIRED_COLUMNS,
    DEFAULT_PERSON_KEY,
    DEFAULT_TIMEZONE,
    DOMAIN,
    EXTRA_JSON_COLUMN,
    TABLE_ATTR_TYPE_DEFS,
    TABLE_ENTITY_CONFIGS,
    get_attr_table_name,
)
from ...core.api_base import (
    _BaseDBView,
    _assert_user_table,
    _get_local_iso,
    _safe_error,
    _safe_identifier,
    _safe_sql_column,
)
from ...core.utils.db_index import ensure_time_index
from ..entity_config.service import (
    flag_to_int,
    normalize_collect_time,
    normalize_collect_weekdays,
)
from ..monitoring import refresh_monitored as _refresh_monitored
from ..settings.app_settings import get_value, set_value

_LOGGER = logging.getLogger(__name__)


def _normalize_extra_fields_api(extra_fields) -> dict:
    """将 extra_fields 统一为 {"src_path": {"target_col": "xxx"}} 格式。

    兼容旧格式: {"src_path": "target_col"} → {"target_col": "target_col"}。
    新格式:     {"src_path": {"target_col": "xxx", ...}} → 取 target_col。
    """
    if not extra_fields or not isinstance(extra_fields, dict):
        return {}
    result = {}
    for src_path, value in extra_fields.items():
        if isinstance(value, str):
            result[src_path] = {"target_col": value}
        elif isinstance(value, dict):
            target_col = value.get("target_col", src_path.replace(".", "_"))
            result[src_path] = {"target_col": target_col}
        else:
            result[src_path] = {"target_col": str(value)}
    return result

def _comm_columns_sql() -> list:
    """生成通讯固定字段的列定义片段列表。"""
    defs = []
    for col, col_type, _label, _required in COMM_FIELDS:
        default = "''" if col_type == "TEXT" else "0"
        defs.append(f'"{col}" {col_type} NOT NULL DEFAULT {default}')
    return defs

def _ensure_comm_indexes_api(conn: sqlite3.Connection, tbl: str) -> None:
    """为通讯数据表补齐查询索引（幂等）：时间/号码/姓名/地点 + 写入时间列。"""
    for suffix, cols in COMM_INDEX_DEFS:
        col_sql = ", ".join(f'"{c}"' for c in cols)
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{tbl}_{suffix} ON {tbl} ({col_sql});"
        )
    # POST 幂等键：entity_id + external_id（空 external_id 不参与，兼容老数据）
    try:
        conn.execute(
            f'CREATE UNIQUE INDEX IF NOT EXISTS ux_{tbl}_external '
            f'ON {tbl} (entity_id, external_id) WHERE external_id <> \'\''
        )
    except sqlite3.Error:
        pass
    # datetime（采集写入时间）另建 NOCASE 独立索引：按日期前缀整表过滤时用
    ensure_time_index(conn, tbl, "datetime")

def query_attr_types(db_path: str) -> list[dict]:
    """查询全部属性类型定义（解析 JSON + 实体清单 + 采集方式），供 /attr_types 与首屏聚合共用。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT type_name, mode, array_path, key_field, compare_limit, "
            f"  field_mapping, extra_fields, description, created_at, updated_at "
            f"FROM {TABLE_ATTR_TYPE_DEFS} ORDER BY type_name"
        )
        rows = [dict(row) for row in cursor.fetchall()]

        # 解析 field_mapping JSON
        for row in rows:
            fm = row.get("field_mapping", "")
            if isinstance(fm, str) and fm:
                try:
                    row["field_mapping"] = json.loads(fm)
                except json.JSONDecodeError:
                    row["field_mapping"] = {}
            # 解析 extra_fields JSON
            ef = row.get("extra_fields", "")
            if isinstance(ef, str) and ef:
                try:
                    row["extra_fields"] = json.loads(ef)
                except json.JSONDecodeError:
                    row["extra_fields"] = {}
            elif not ef:
                row["extra_fields"] = {}

        # 补充每个类型的实体数和更新方式
        for row in rows:
            cursor2 = conn.execute(
                f"SELECT entity_id, collect_mode, collect_interval, "
                f"  collect_time, collect_weekdays, collect_on_start "
                f"FROM {TABLE_ENTITY_CONFIGS} "
                f"WHERE enabled = 1 AND category = ? AND attr_type = ?",
                (CATEGORY_ATTRIBUTE, row["type_name"]),
            )
            rows2 = cursor2.fetchall()
            entity_ids = [r[0] for r in rows2]
            row["entity_ids"] = entity_ids
            row["entity_count"] = len(entity_ids)
            # 取第一个实体的采集方式（用于显示）
            if rows2:
                row["collect_mode"] = rows2[0]["collect_mode"] or ""
                row["collect_interval"] = rows2[0]["collect_interval"] or 30
                row["collect_time"] = rows2[0]["collect_time"] or ""
                row["collect_weekdays"] = rows2[0]["collect_weekdays"] or ""
                row["collect_on_start"] = int(rows2[0]["collect_on_start"] or 0)
            else:
                row["collect_mode"] = ""
                row["collect_interval"] = 30
                row["collect_time"] = ""
                row["collect_weekdays"] = ""
                row["collect_on_start"] = 0

        # 每个类型「最后一条数据的 datetime」：重启后内存统计会清空，
        # 前端用它兜底显示真实的采集时间（表不存在 = 孤儿类型，留空）
        for row in rows:
            tbl = get_attr_table_name(row["type_name"])
            try:
                r = conn.execute(f'SELECT MAX(datetime) AS t FROM "{tbl}"').fetchone()
                row["last_data_time"] = (r[0] if r and r[0] else "")
            except sqlite3.Error:
                row["last_data_time"] = ""

        return rows
    finally:
        conn.close()


class AttrTypesView(_BaseDBView):
    """获取所有属性类型定义。"""

    url = "/api/ha_data_store/attr_types"

    perm_group = "db_viewer"
    name = "api:ha_data_store:attr_types"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        detail = str(request.query.get("detail") or "").strip().lower() in ("1", "true", "yes")
        type_name = str(request.query.get("type") or "").strip()
        if detail and type_name:
            def _detail() -> dict:
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    conn.row_factory = sqlite3.Row
                    row = conn.execute(
                        f"SELECT * FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?",
                        (type_name,),
                    ).fetchone()
                    if not row:
                        return {"success": False, "error": f"未找到类型定义「{type_name}」"}
                    entities = [
                        dict(x) for x in conn.execute(
                            f"SELECT * FROM {TABLE_ENTITY_CONFIGS} "
                            "WHERE category = ? AND attr_type = ? AND enabled = 1",
                            (CATEGORY_ATTRIBUTE, type_name),
                        ).fetchall()
                    ]
                    return {"success": True, "def": dict(row), "entities": entities}
                finally:
                    conn.close()

            return self.json(await self._exec_in_executor(request.app["hass"], _detail))

        try:
            hass: HomeAssistant = request.app["hass"]
            if (resp := self._check_api_enabled(request)):
                return resp
            data = await self._exec_in_executor(hass, query_attr_types, db_path)
            # 附加上次触发统计
            stats = hass.data.get(DOMAIN, {}).get("_attr_trigger_stats", {})
            for row in data:
                tn = row["type_name"]
                st = stats.get(tn, {})
                row["last_trigger_count"] = st.get("count", 0)
                row["last_trigger_time"] = st.get("time", "")
            return self.json({"success": True, "data": data})
        except Exception as exc:
            _LOGGER.exception("获取属性类型列表失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

class AttrConfigView(_BaseDBView):
    """属性提取配置管理。"""

    url = "/api/ha_data_store/attr_config"

    perm_group = "db_edit"
    name = "api:ha_data_store:attr_config"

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

        type_name = body.get("type_name", "").strip()
        mode = body.get("mode", ATTR_MODE_FIELDS)
        entity_id = body.get("entity_id", "").strip()
        array_path = body.get("array_path", "").strip()
        key_field = body.get("key_field", "").strip()
        compare_limit = int(body.get("compare_limit", 30))
        field_mapping = body.get("field_mapping", {})
        field_types = body.get("field_types", {})
        extra_fields = body.get("extra_fields", {})
        extra_json_nodes = body.get("extra_json_nodes", [])
        decimal_places = int(body.get("decimal_places", 2))
        collect_interval = int(body.get("collect_interval", 30))
        collect_mode = body.get("collect_mode", "poll").strip()
        room = body.get("room", "").strip()
        try:
            collect_time = normalize_collect_time(body.get("collect_time")) if "collect_time" in body else ""
            collect_weekdays = (
                normalize_collect_weekdays(body.get("collect_weekdays"))
                if "collect_weekdays" in body else ""
            )
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        collect_on_start = flag_to_int(body.get("collect_on_start")) if "collect_on_start" in body else 0

        if mode == ATTR_MODE_COMM and not type_name:
            # 通讯模式：未指定类型名时使用约定的默认类型
            type_name = COMM_DEFAULT_TYPE_NAME
        if not type_name:
            return self.json({"success": False, "error": "type_name 不能为空"}, status_code=400)
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", type_name):
            return self.json({"success": False, "error": "type_name 仅允许字母、数字、下划线且以字母或下划线开头"}, status_code=400)
        if not entity_id:
            return self.json({"success": False, "error": "entity_id 不能为空"}, status_code=400)
        if not field_mapping:
            return self.json({"success": False, "error": "field_mapping 不能为空"}, status_code=400)
        if mode not in (ATTR_MODE_FIELDS, ATTR_MODE_LIST, ATTR_MODE_MULTI, ATTR_MODE_COMM):
            return self.json({"success": False, "error": f"mode 必须是 {ATTR_MODE_FIELDS}、{ATTR_MODE_LIST}、{ATTR_MODE_MULTI} 或 {ATTR_MODE_COMM}"}, status_code=400)
        if collect_mode not in ("poll", "event", "daily"):
            return self.json({"success": False, "error": "collect_mode 必须是 poll、event 或 daily"}, status_code=400)
        if collect_mode == "daily" and not collect_time:
            return self.json(
                {"success": False, "error": "每日指定时间模式（daily）必须填写采集时间（HH:MM，多个用逗号分隔）"},
                status_code=400,
            )
        if mode in (ATTR_MODE_LIST, ATTR_MODE_MULTI, ATTR_MODE_COMM):
            if not array_path:
                return self.json({"success": False, "error": "list/multi/comm 模式必须指定 array_path"}, status_code=400)
            if not key_field:
                return self.json({"success": False, "error": "list/multi/comm 模式必须指定 key_field"}, status_code=400)

        if mode == ATTR_MODE_COMM:
            # 通讯模式：目标列必须落在固定字段白名单内，且必填列（time）必须映射
            if not isinstance(field_mapping, dict):
                return self.json({"success": False, "error": "通讯模式的 field_mapping 必须是 源字段→目标列 的映射对象"}, status_code=400)
            invalid_cols = sorted({str(c) for c in field_mapping.values() if str(c) not in COMM_COLUMNS})
            if invalid_cols:
                return self.json({
                    "success": False,
                    "error": "通讯模式目标列仅支持固定字段："
                             + "、".join(COMM_COLUMNS)
                             + f"；非法列：{'、'.join(invalid_cols)}",
                }, status_code=400)
            mapped_cols = {str(c) for c in field_mapping.values()}
            missing_cols = [c for c in COMM_REQUIRED_COLUMNS if c not in mapped_cols]
            if missing_cols:
                return self.json({
                    "success": False,
                    "error": f"通讯模式缺少必填字段映射：{'、'.join(missing_cols)}",
                }, status_code=400)
            # 列类型固定为约定类型，忽略前端传入
            field_types = {c: COMM_COLUMN_TYPES[c] for c in mapped_cols}
            # 去重窗口由用户配置（前端默认 1000），这里只兜底一个下限
            compare_limit = max(compare_limit, 100)
            # 通讯模式不使用附加标量字段 / JSON 节点
            extra_fields = {}
            extra_json_nodes = []

        field_mapping_json = json.dumps(field_mapping, ensure_ascii=False)
        field_types_json = json.dumps(field_types, ensure_ascii=False) if isinstance(field_types, dict) else "{}"
        extra_fields_json = json.dumps(extra_fields, ensure_ascii=False) if isinstance(extra_fields, dict) and extra_fields else ""
        extra_json_nodes_json = json.dumps(extra_json_nodes, ensure_ascii=False) if isinstance(extra_json_nodes, list) and extra_json_nodes else ""

        def _do_config() -> str:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                # 1. 检查该 entity 是否已关联此 type（防止重复）
                existing = conn.execute(
                    f"SELECT attr_type FROM {TABLE_ENTITY_CONFIGS} "
                    f"WHERE entity_id = ? AND enabled = 1 AND category = ?",
                    (entity_id, CATEGORY_ATTRIBUTE),
                ).fetchone()
                if existing:
                    existing_type = existing[0]
                    if existing_type == type_name:
                        raise ValueError(f"实体 {entity_id} 已关联类型 '{type_name}'，不能重复添加")
                    # 不同 type 允许

                # 2. 检查 type 是否已存在
                existing_type_row = conn.execute(
                    f"SELECT type_name, field_mapping FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?",
                    (type_name,),
                ).fetchone()

                if existing_type_row:
                    # 已存在：校验 field_mapping 一致性
                    existing_fm = existing_type_row[1]
                    if existing_fm != field_mapping_json:
                        if mode == ATTR_MODE_COMM:
                            # 通讯模式列结构固定，允许直接调整映射（含改为固定值）
                            conn.execute(
                                f"UPDATE {TABLE_ATTR_TYPE_DEFS} "
                                f"SET field_mapping = ?, field_types = ?, updated_at = ? "
                                f"WHERE type_name = ?",
                                (field_mapping_json, field_types_json, now, type_name),
                            )
                        else:
                            raise ValueError(
                                f"类型 '{type_name}' 已存在，字段定义为 {existing_fm}，"
                                f"与当前定义 {field_mapping_json} 不一致"
                            )
                    if mode == ATTR_MODE_COMM:
                        # 通讯模式：数组路径 / 唯一键 / 去重窗口 / 小数位等采集参数允许随时调整
                        conn.execute(
                            f"UPDATE {TABLE_ATTR_TYPE_DEFS} "
                            f"SET array_path = ?, key_field = ?, compare_limit = ?, "
                            f"decimal_places = ?, updated_at = ? WHERE type_name = ?",
                            (array_path, key_field, compare_limit, decimal_places, now, type_name),
                        )
                    # 更新 extra_fields 和/或 extra_json_nodes（允许追加附加字段）
                    if extra_fields_json or extra_json_nodes_json:
                        conn.execute(
                            f"UPDATE {TABLE_ATTR_TYPE_DEFS} SET extra_fields = ?, extra_json_nodes = ?, updated_at = ? WHERE type_name = ?",
                            (extra_fields_json, extra_json_nodes_json, now, type_name),
                        )
                else:
                    # 不存在：创建类型定义
                    conn.execute(
                        f"""
                        INSERT INTO {TABLE_ATTR_TYPE_DEFS}
                            (type_name, mode, array_path, key_field, compare_limit, decimal_places, field_mapping, field_types, extra_fields, extra_json_nodes, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (type_name, mode, array_path, key_field, compare_limit, decimal_places, field_mapping_json, field_types_json, extra_fields_json, extra_json_nodes_json, now, now),
                    )

                # 3. 立即创建数据表（如已存在则添加 extra_fields 列）
                tbl = get_attr_table_name(type_name)
                normalized_extra = _normalize_extra_fields_api(extra_fields)
                existing_tbl = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                    (tbl,),
                ).fetchone()
                if not existing_tbl:
                    valid_types = {"TEXT", "INTEGER", "REAL"}
                    columns_defs = [
                        "id INTEGER PRIMARY KEY AUTOINCREMENT",
                        "entity_id TEXT NOT NULL",
                        "name TEXT NOT NULL DEFAULT ''",
                        "datetime TEXT NOT NULL DEFAULT ''",
                        "room TEXT NOT NULL DEFAULT ''",
                    ]
                    if mode == ATTR_MODE_COMM:
                        # 通讯模式：固定字段列（列名与类型不受用户配置影响）
                        columns_defs.extend(_comm_columns_sql())
                    else:
                        for target_col in field_mapping.values():
                            safe_name = _safe_sql_column(target_col)
                            col_type = "REAL"
                            if isinstance(field_types, dict) and target_col in field_types:
                                ft = str(field_types[target_col]).upper()
                                if ft in valid_types:
                                    col_type = ft
                            columns_defs.append(f"{safe_name} {col_type}")
                    # extra_fields 列（所有 extra_fields 均建独立列）
                    if normalized_extra:
                        for src_path, info in normalized_extra.items():
                            target_col = info["target_col"]
                            safe_name = _safe_sql_column(target_col)
                            col_type = "TEXT"
                            if isinstance(field_types, dict) and target_col in field_types:
                                ft = str(field_types[target_col]).upper()
                                if ft in valid_types:
                                    col_type = ft
                            columns_defs.append(f"{safe_name} {col_type}")
                    # extra_json 列：始终创建（供 extra_json_nodes 使用）
                    columns_defs.append(f"{EXTRA_JSON_COLUMN} TEXT NOT NULL DEFAULT ''")
                    columns_defs.append("updated_at TEXT NOT NULL DEFAULT ''")
                    create_sql = f"CREATE TABLE {tbl} (\n    " + ",\n    ".join(columns_defs) + "\n);"
                    conn.execute(create_sql)
                    conn.execute(
                        f"CREATE INDEX IF NOT EXISTS idx_{tbl}_entity_time "
                        f"ON {tbl} (entity_id, datetime);"
                    )
                    if mode == ATTR_MODE_COMM:
                        _ensure_comm_indexes_api(conn, tbl)
                    # 时间列独立索引：属性表按 `datetime LIKE '日期%'` 整表过滤时用
                    ensure_time_index(conn, tbl, "datetime")
                else:
                    # 表已存在：添加 extra_fields 列 + 确保 extra_json 列
                    existing_cols = {row[1] for row in conn.execute(f"PRAGMA table_info({tbl})")}
                    if mode == ATTR_MODE_COMM:
                        # 补齐通讯固定字段列（幂等）
                        added_person = False
                        for _col, _col_type, _label, _required in COMM_FIELDS:
                            if _col in existing_cols:
                                continue
                            _default = "''" if _col_type == "TEXT" else "0"
                            conn.execute(
                                f'ALTER TABLE {tbl} ADD COLUMN "{_col}" {_col_type} NOT NULL DEFAULT {_default}'
                            )
                            existing_cols.add(_col)
                            if _col == "person_key":
                                added_person = True
                        if added_person:
                            try:
                                conn.execute(
                                    f'UPDATE {tbl} SET person_key = ? WHERE COALESCE(person_key, \'\') = \'\'',
                                    (DEFAULT_PERSON_KEY,),
                                )
                            except Exception as _exc:  # noqa: BLE001
                                _LOGGER.warning("通讯表 %s 存量归属人回填失败: %s", tbl, _exc)
                    if normalized_extra:
                        for src_path, info in normalized_extra.items():
                            safe_name = _safe_sql_column(info["target_col"]).strip('"')
                            if safe_name not in existing_cols:
                                conn.execute(
                                    f'ALTER TABLE {tbl} ADD COLUMN "{safe_name}" TEXT NOT NULL DEFAULT ""'
                                )
                    # 确保 extra_json 列存在
                    if EXTRA_JSON_COLUMN not in existing_cols:
                        conn.execute(
                            f'ALTER TABLE {tbl} ADD COLUMN {EXTRA_JSON_COLUMN} TEXT NOT NULL DEFAULT ""'
                        )
                    if mode == ATTR_MODE_COMM:
                        _ensure_comm_indexes_api(conn, tbl)
                    # 老表升级：补时间列独立索引（原先只有 (entity_id, datetime) 复合索引）
                    ensure_time_index(conn, tbl, "datetime")

                # 4. 写入 entity_configs（联合唯一 entity_id+attr_type）
                conn.execute(
                    f"""
                    INSERT INTO {TABLE_ENTITY_CONFIGS}
                        (entity_id, enabled, category, metric_type, collect_interval,
                         power_entity, friendly_name, room, attr_type, collect_mode,
                         collect_time, collect_weekdays, collect_on_start, created_at, updated_at)
                    VALUES (?, 1, ?, '', ?, '', '', ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(entity_id, attr_type) DO UPDATE SET
                        enabled          = 1,
                        category         = excluded.category,
                        collect_mode     = excluded.collect_mode,
                        collect_time     = excluded.collect_time,
                        collect_weekdays = excluded.collect_weekdays,
                        collect_on_start = excluded.collect_on_start,
                        collect_interval = excluded.collect_interval,
                        room             = excluded.room,
                        updated_at       = excluded.updated_at
                    """,
                    (entity_id, CATEGORY_ATTRIBUTE, collect_interval, room, type_name, collect_mode,
                     collect_time, collect_weekdays, collect_on_start, now, now),
                )
                conn.commit()
                return type_name
            finally:
                conn.close()

        try:
            result_type = await self._exec_in_executor(hass, _do_config)
            await _refresh_monitored(hass, db_path)
            return self.json({
                "success": True,
                "message": f"属性提取配置已保存，类型: {result_type}, 实体: {entity_id}",
            })
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("保存属性提取配置失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        """DELETE /api/ha_data_store/attr_config?entity_id=xxx 或 ?type_name=xxx → 删除配置。"""
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp

        entity_id = request.query.get("entity_id", "").strip()
        type_name = request.query.get("type_name", "").strip()

        def _do_delete() -> str:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                if entity_id:
                    conn.execute(
                        f"UPDATE {TABLE_ENTITY_CONFIGS} SET enabled = 0, updated_at = ? WHERE entity_id = ?",
                        (_get_local_iso(hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)), entity_id),
                    )
                    conn.commit()
                    return f"实体 {entity_id} 已移除"
                elif type_name:
                    # 删除类型定义 + 禁用关联实体
                    conn.execute(f"DELETE FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?", (type_name,))
                    conn.execute(
                        f"UPDATE {TABLE_ENTITY_CONFIGS} SET enabled = 0 WHERE attr_type = ?",
                        (type_name,),
                    )
                    conn.commit()
                    return f"类型 '{type_name}' 及关联实体已移除"
                else:
                    raise ValueError("缺少 entity_id 或 type_name 参数")
            finally:
                conn.close()

        try:
            msg = await self._exec_in_executor(hass, _do_delete)
            await _refresh_monitored(hass, db_path)
            return self.json({"success": True, "message": msg})
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

def _json_or(raw: Any, default: Any) -> Any:
    """把 JSON 字符串解析为对象；空值 / 非法 JSON 时返回 default。"""
    text = str(raw or "").strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001 - 配置损坏时按「未设置」处理，不阻断页面
        return default

class AttrEntityMappingView(_BaseDBView):
    """实体级字段映射：多个实体共用一张表时，为单个实体单独指定源字段映射。

    GET  /api/ha_data_store/attr_entity_mapping?entity_id=&attr_type=
      → {success, entity_id, attr_type, scope, field_mapping, field_types,
         type_field_mapping, type_field_types}
        scope = "entity"（该实体有自己的映射）| "type"（继承类型级）

    POST /api/ha_data_store/attr_entity_mapping
      Body: {entity_id, attr_type, field_mapping: {...}, field_types: {...}}
      · field_mapping 为空（{} / "" / null）→ **清除**实体级映射，回退类型级
      · 通讯模式（mode=comm）下目标列必须在 COMM_COLUMNS 白名单内，
        且必填列（COMM_REQUIRED_COLUMNS，即 time）必须映射；列类型强制使用固定类型

    说明：实体级映射只影响该实体写入的行；列结构仍是全表并集（各实体采集时各自补列），
    未映射的列在该实体写入时取默认值。留空即完全沿用类型级映射（旧行为）。
    """

    url = "/api/ha_data_store/attr_entity_mapping"

    perm_group = "db_edit"
    name = "api:ha_data_store:attr_entity_mapping"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp

        entity_id = (request.query.get("entity_id") or "").strip()
        attr_type = (request.query.get("attr_type") or "").strip()
        if not entity_id or not attr_type:
            return self.json(
                {"success": False, "error": "缺少 entity_id / attr_type 参数"}, status_code=400
            )

        def _load() -> dict:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    f"SELECT field_mapping, field_types, array_path, key_field, "
                    f"  compare_limit, decimal_places, autofill FROM {TABLE_ENTITY_CONFIGS} "
                    f"WHERE entity_id = ? AND attr_type = ?",
                    (entity_id, attr_type),
                ).fetchone()
                type_row = conn.execute(
                    f"SELECT field_mapping, field_types, array_path, key_field, "
                    f"  compare_limit, decimal_places, mode FROM {TABLE_ATTR_TYPE_DEFS} "
                    f"WHERE type_name = ?", (attr_type,),
                ).fetchone()
                rd = dict(row) if row else {}
                td = dict(type_row) if type_row else {}
                # 内置预设：通讯模式下按实体 ID 后缀匹配（供前端展示 / 一键应用）
                preset: dict = {"available": False}
                if str(td.get("mode") or "") == ATTR_MODE_COMM:
                    try:
                        from ..comm.comm_presets import preset_summary
                        preset = preset_summary(entity_id)
                    except Exception:  # noqa: BLE001
                        preset = {"available": False}
                ec_fm = str(rd.get("field_mapping") or "")
                ec_ft = str(rd.get("field_types") or "")
                ec_ap = str(rd.get("array_path") or "")
                ec_kf = str(rd.get("key_field") or "")
                ec_cl = int(rd.get("compare_limit") or 0)
                ec_dp = int(rd.get("decimal_places", -2))
                ec_af = int(rd["autofill"]) if rd.get("autofill") is not None else 1
                return {
                    "entity_id": entity_id,
                    "attr_type": attr_type,
                    "scope": "entity" if (ec_fm.strip() or ec_ap.strip() or ec_kf.strip()
                                          or ec_cl > 0 or ec_dp >= -1) else "type",
                    "field_mapping": _json_or(ec_fm, {}),
                    "field_types": _json_or(ec_ft, {}),
                    # 实体级采集参数；留空 / 哨兵值 = 继承类型级
                    "array_path": ec_ap,
                    "key_field": ec_kf,
                    "compare_limit": ec_cl,
                    "decimal_places": ec_dp,
                    "autofill": ec_af,
                    "type_field_mapping": _json_or(str(td.get("field_mapping") or ""), {}),
                    "type_field_types": _json_or(str(td.get("field_types") or ""), {}),
                    "type_array_path": str(td.get("array_path") or ""),
                    "type_key_field": str(td.get("key_field") or ""),
                    "type_compare_limit": int(td.get("compare_limit") or 30),
                    "type_decimal_places": int(td.get("decimal_places", 2)),
                    "mode": str(td.get("mode") or ""),
                    "preset": preset,
                }
            finally:
                conn.close()

        try:
            data = await self._exec_in_executor(hass, _load)
        except Exception as exc:  # noqa: BLE001
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        return self.json({"success": True, **data})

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

        entity_id = str(body.get("entity_id") or "").strip()
        attr_type = str(body.get("attr_type") or "").strip()
        if not entity_id or not attr_type:
            return self.json(
                {"success": False, "error": "缺少 entity_id / attr_type 参数"}, status_code=400
            )

        # ── 动作：更换被采集的实体 ──
        # 走专用分支而不是通用的单元格更新：① 按 (entity_id, attr_type) 定位，
        # 不依赖前端拿到的 rowid；② 在 HA 里校验新实体确实存在；③ 冲突时给出明确错误。
        if str(body.get("action") or "").strip().lower() == "rename":
            new_id = str(body.get("new_entity_id") or "").strip()
            if not new_id:
                return self.json(
                    {"success": False, "error": "缺少 new_entity_id 参数"}, status_code=400
                )
            if new_id == entity_id:
                return self.json(
                    {"success": True, "renamed": False, "entity_id": entity_id,
                     "attr_type": attr_type}
                )
            rename_now = _get_local_iso(
                hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)
            )

            def _rename() -> dict:
                if hass.states.get(new_id) is None:
                    raise ValueError(f"实体「{new_id}」不存在或不可用（未在 Home Assistant 中注册）")
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    old = conn.execute(
                        f"SELECT 1 FROM {TABLE_ENTITY_CONFIGS} "
                        f"WHERE entity_id = ? AND attr_type = ?",
                        (entity_id, attr_type),
                    ).fetchone()
                    if not old:
                        raise ValueError(
                            f"未找到实体「{entity_id}」的类型「{attr_type}」采集配置，"
                            f"请重新打开配置页核对"
                        )
                    clash = conn.execute(
                        f"SELECT 1 FROM {TABLE_ENTITY_CONFIGS} "
                        f"WHERE entity_id = ? AND attr_type = ?",
                        (new_id, attr_type),
                    ).fetchone()
                    if clash:
                        raise ValueError(
                            f"实体「{new_id}」已有类型「{attr_type}」的采集配置，"
                            f"请先删除它的旧配置再更换"
                        )
                    cur = conn.execute(
                        f"UPDATE {TABLE_ENTITY_CONFIGS} SET entity_id = ?, updated_at = ? "
                        f"WHERE entity_id = ? AND attr_type = ?",
                        (new_id, rename_now, entity_id, attr_type),
                    )
                    if not cur.rowcount:
                        raise ValueError("更换实体失败：未找到原配置行")
                    conn.commit()
                    # 回读确认：避免「接口说成功、库里其实没变」这类静默失败
                    check = conn.execute(
                        f"SELECT entity_id FROM {TABLE_ENTITY_CONFIGS} "
                        f"WHERE entity_id = ? AND attr_type = ?",
                        (new_id, attr_type),
                    ).fetchone()
                    if not check:
                        raise ValueError(
                            f"更换实体失败：写入后未查到「{new_id}」的配置行，请重试"
                        )
                    return {"renamed": True, "entity_id": new_id,
                            "old_entity_id": entity_id}
                finally:
                    conn.close()

            try:
                result = await self._exec_in_executor(hass, _rename)
            except ValueError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
            except sqlite3.IntegrityError as exc:
                return self.json(
                    {"success": False,
                     "error": f"更换实体失败（该实体已有同类型配置）：{_safe_error(exc)}"},
                    status_code=400,
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.exception("[attr] 更换采集实体失败")
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

            _LOGGER.info(
                "[attr] 更换采集实体 %s → %s type=%s", entity_id, new_id, attr_type
            )
            return self.json({"success": True, "attr_type": attr_type, **result})

        now = _get_local_iso(
            hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)
        )

        # ── 动作：更新类型级定义（field_mapping / field_types / extra_fields / extra_json_nodes）──
        if str(body.get("action") or "").strip().lower() == "update_type":
            tname = str(body.get("type_name") or "").strip()
            if not tname:
                return self.json({"success": False, "error": "缺少 type_name 参数"}, status_code=400)
            raw_upd = body.get("updates")
            if not isinstance(raw_upd, dict) or not raw_upd:
                return self.json({"success": False, "error": "缺少 updates 参数"}, status_code=400)
            sets: list[str] = []
            vals: list = []
            for key in ("field_mapping", "field_types", "extra_fields", "extra_json_nodes"):
                if key not in raw_upd:
                    continue
                v = raw_upd[key]
                if key in ("field_mapping", "field_types"):
                    v = json.dumps(v if isinstance(v, dict) else {}, ensure_ascii=False)
                elif isinstance(v, (dict, list)):
                    v = json.dumps(v, ensure_ascii=False) if v else ""
                else:
                    v = str(v or "").strip()
                sets.append(f"{key} = ?")
                vals.append(v)
            if not sets:
                return self.json({"success": False, "error": "没有可更新的类型字段"}, status_code=400)

            def _upd_type() -> None:
                from ...core.utils.db_util import open_db
                conn = open_db(db_path, timeout=30)
                try:
                    if not conn.execute(
                        f"SELECT 1 FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?", (tname,)
                    ).fetchone():
                        raise ValueError(f"类型「{tname}」不存在，请先在属性提取中创建")
                    conn.execute(
                        f"UPDATE {TABLE_ATTR_TYPE_DEFS} SET {', '.join(sets)}, updated_at = ? "
                        f"WHERE type_name = ?",
                        (*vals, now, tname),
                    )
                    conn.commit()
                finally:
                    conn.close()

            try:
                await self._exec_in_executor(hass, _upd_type)
            except ValueError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.exception("[attr] 更新属性提取类型定义失败")
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
            return self.json({"success": True, "type_name": tname})

        def _map_dict(raw) -> dict:
            if isinstance(raw, dict):
                return {str(k): str(v) for k, v in raw.items() if str(k).strip()}
            s = str(raw or "").strip()
            if not s:
                return {}
            try:
                v = json.loads(s)
            except Exception:
                return {}
            return {str(k): str(x) for k, x in v.items() if str(k).strip()} if isinstance(v, dict) else {}

        # ── 默认保存：实体级参数（按「键存在才更新」合并：未传的字段保持旧值，不会误清空）──
        has_fm = "field_mapping" in body
        field_mapping: dict = {}
        if has_fm:
            raw_fm = body.get("field_mapping")
            if raw_fm is None or (isinstance(raw_fm, str) and not raw_fm.strip()) or raw_fm == {}:
                field_mapping = {}
            elif isinstance(raw_fm, dict):
                field_mapping = {str(k): str(v) for k, v in raw_fm.items() if str(k).strip()}
            else:
                return self.json(
                    {"success": False, "error": "field_mapping 需为「源字段 → 目标列」的对象"},
                    status_code=400,
                )
        has_ft = "field_types" in body
        raw_ft = body.get("field_types")
        field_types: dict = raw_ft if isinstance(raw_ft, dict) else {}

        # 采集节点（数组路径）/ 唯一键字段：可选；空 = 清除实体级、回退类型级（仅请求带该键时生效）
        array_path_in = None
        if "array_path" in body:
            array_path_in = str(body.get("array_path") or "").strip()
            if array_path_in in ("none", "-"):
                array_path_in = ""
        key_field_in = None
        if "key_field" in body:
            key_field_in = str(body.get("key_field") or "").strip()
            if key_field_in in ("none", "-"):
                key_field_in = ""

        # 去重窗口 / 小数位：用哨兵值表示「未设置」（compare_limit 用 0、decimal_places 用 -2）
        def _opt_int(value, default: int) -> int:
            if value is None or value == "":
                return default
            try:
                return int(value)
            except (TypeError, ValueError):
                return default

        compare_limit_in = _opt_int(body.get("compare_limit"), 0) if "compare_limit" in body else None
        decimal_places_in = (
            _opt_int(body.get("decimal_places"), -2) if "decimal_places" in body else None
        )
        # 自动回填开关：未传 = 保持不变；None/空 = 保持；0/false 关闭、其余开启
        autofill_in = None
        if "autofill" in body:
            raw_af = body.get("autofill")
            autofill_in = -1 if raw_af is None else (1 if str(raw_af) not in ("0", "False", "false") else 0)

        # 实体级采集参数（daily 每日指定时间等）：未传 = 保持旧值
        mode_in = None
        if "collect_mode" in body:
            mode_in = str(body.get("collect_mode") or "").strip().lower()
            if mode_in not in ("poll", "event", "daily"):
                return self.json(
                    {"success": False, "error": "collect_mode 必须是 poll、event 或 daily"},
                    status_code=400,
                )
        time_in = None
        if "collect_time" in body:
            try:
                time_in = normalize_collect_time(body.get("collect_time"))
            except ValueError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        weekdays_in = None
        if "collect_weekdays" in body:
            try:
                weekdays_in = normalize_collect_weekdays(body.get("collect_weekdays"))
            except ValueError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        on_start_in = flag_to_int(body.get("collect_on_start")) if "collect_on_start" in body else None
        room_in = str(body.get("room") or "").strip() if "room" in body else None
        enabled_in = None
        if "enabled" in body:
            enabled_in = 1 if str(body.get("enabled")) not in ("0", "False", "false", "") else 0
        interval_in = None
        if "collect_interval" in body:
            try:
                interval_in = max(1, min(1440, int(body.get("collect_interval"))))
            except (TypeError, ValueError):
                interval_in = None

        def _save() -> dict:
            conn = sqlite3.connect(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                type_row = conn.execute(
                    f"SELECT mode FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?", (attr_type,),
                ).fetchone()
                if not type_row:
                    raise ValueError(f"类型「{attr_type}」不存在，请先在属性提取中创建")
                row = conn.execute(
                    f"SELECT * FROM {TABLE_ENTITY_CONFIGS} WHERE entity_id = ? AND attr_type = ?",
                    (entity_id, attr_type),
                ).fetchone()
                if not row:
                    raise ValueError(
                        f"未找到实体「{entity_id}」的类型「{attr_type}」采集配置，请先添加该实体"
                    )
                old = dict(row)

                if has_fm:
                    fm_use = field_mapping
                    if fm_use and str(type_row[0] or "") == ATTR_MODE_COMM:
                        # 通讯模式：目标列受固定白名单约束，且必填列必须映射
                        invalid = sorted({str(c) for c in fm_use.values()
                                          if str(c) not in COMM_COLUMNS})
                        if invalid:
                            raise ValueError(
                                "通讯模式目标列仅支持固定字段：" + "、".join(COMM_COLUMNS)
                                + "；非法列：" + "、".join(invalid)
                            )
                        mapped = {str(c) for c in fm_use.values()}
                        missing = [c for c in COMM_REQUIRED_COLUMNS if c not in mapped]
                        if missing:
                            raise ValueError("通讯模式缺少必填字段映射：" + "、".join(missing))
                        ft_use = {c: COMM_COLUMN_TYPES[c] for c in mapped}
                    elif has_ft:
                        ft_use = {str(k): str(v) for k, v in field_types.items()} if fm_use else {}
                    elif not fm_use:
                        ft_use = {}
                    else:
                        ft_use = _map_dict(old.get("field_types"))
                else:
                    fm_use = _map_dict(old.get("field_mapping"))
                    if has_ft:
                        ft_use = {str(k): str(v) for k, v in field_types.items()} if fm_use else {}
                    else:
                        ft_use = _map_dict(old.get("field_types"))

                array_path = array_path_in if array_path_in is not None else str(old.get("array_path") or "")
                key_field = key_field_in if key_field_in is not None else str(old.get("key_field") or "")
                compare_limit = (
                    compare_limit_in if compare_limit_in is not None
                    else int(old.get("compare_limit") or 0)
                )
                old_dp = old.get("decimal_places")
                decimal_places = (
                    decimal_places_in if decimal_places_in is not None
                    else int(old_dp if old_dp is not None else -2)
                )
                old_af = old.get("autofill")
                autofill = (
                    autofill_in if autofill_in is not None
                    else int(old_af if old_af is not None else 1)
                )
                collect_mode = (
                    mode_in if mode_in is not None else str(old.get("collect_mode") or "poll")
                )
                collect_time = (
                    time_in if time_in is not None else str(old.get("collect_time") or "")
                )
                collect_weekdays = (
                    weekdays_in if weekdays_in is not None
                    else str(old.get("collect_weekdays") or "")
                )
                collect_on_start = (
                    on_start_in if on_start_in is not None
                    else int(old.get("collect_on_start") or 0)
                )
                room = room_in if room_in is not None else str(old.get("room") or "")
                old_en = old.get("enabled")
                enabled = (
                    enabled_in if enabled_in is not None
                    else int(old_en if old_en is not None else 1)
                )
                old_ci = old.get("collect_interval")
                collect_interval = (
                    interval_in if interval_in is not None
                    else int(old_ci if old_ci is not None else 30)
                )
                if collect_mode == "daily" and not collect_time:
                    raise ValueError(
                        "每日指定时间模式（daily）必须填写采集时间（HH:MM，多个用逗号分隔）"
                    )

                conn.execute(
                    f"UPDATE {TABLE_ENTITY_CONFIGS} SET field_mapping = ?, field_types = ?, "
                    f"array_path = ?, key_field = ?, compare_limit = ?, decimal_places = ?, "
                    f"autofill = ?, collect_mode = ?, collect_time = ?, collect_weekdays = ?, "
                    f"collect_on_start = ?, room = ?, enabled = ?, collect_interval = ?, "
                    f"updated_at = ? WHERE entity_id = ? AND attr_type = ?",
                    (
                        json.dumps(fm_use, ensure_ascii=False) if fm_use else "",
                        json.dumps(ft_use, ensure_ascii=False) if ft_use else "",
                        array_path, key_field, compare_limit, decimal_places,
                        autofill, collect_mode, collect_time, collect_weekdays,
                        collect_on_start, room, enabled, collect_interval,
                        now, entity_id, attr_type,
                    ),
                )
                conn.commit()
                return {
                    "scope": ("entity" if (fm_use or array_path or key_field
                                           or compare_limit > 0 or decimal_places >= -1)
                              else "type"),
                    "field_mapping": fm_use,
                    "field_types": ft_use,
                    "array_path": array_path,
                    "key_field": key_field,
                    "compare_limit": compare_limit,
                    "decimal_places": decimal_places,
                    "autofill": autofill,
                    "collect_mode": collect_mode,
                    "collect_interval": collect_interval,
                    "collect_time": collect_time,
                    "collect_weekdays": collect_weekdays,
                    "collect_on_start": collect_on_start,
                    "room": room,
                    "enabled": enabled,
                }
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(hass, _save)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[attr] 实体级字段映射保存失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        _LOGGER.info(
            "[attr] 实体级字段映射已保存 entity=%s type=%s scope=%s fields=%d",
            entity_id, attr_type, result["scope"], len(result["field_mapping"]),
        )
        return self.json({"success": True, "entity_id": entity_id, "attr_type": attr_type, **result})

class AttrManualTriggerView(_BaseDBView):
    """手动立即触发属性采集（无需密码）。"""

    url = "/api/ha_data_store/attr_trigger"

    perm_group = "db_edit"
    name = "api:ha_data_store:attr_trigger"

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp

        try:
            body = await request.json()
        except Exception:
            body = {}
        type_name = body.get("type_name", "").strip()

        try:
            from .collector import _async_attr_manual_trigger
            result = await _async_attr_manual_trigger(hass, db_path, type_name=type_name)
            return self.json({"success": True, "data": result})
        except Exception as exc:
            _LOGGER.exception("手动触发属性采集失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

class AttrSwitchView(_BaseDBView):
    """属性提取总开关：GET 读取 / POST 设置（管理页同源或 API Key）。"""

    url = "/api/ha_data_store/attr_switch"

    perm_group = "db_edit"
    name = "api:ha_data_store:attr_switch"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_manage_or_api(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        raw = await self._exec_in_executor(
            hass, get_value, self._db_path, "attr_enabled", "1"
        )
        return self.json({"success": True, "enabled": str(raw) != "0"})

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
        enabled = bool(body.get("enabled", True))
        await self._exec_in_executor(
            hass, set_value, self._db_path, "attr_enabled", "1" if enabled else "0"
        )
        # 运行时缓存：轮询/事件立刻生效，无需重启
        hass.data.setdefault(DOMAIN, {})["attr_enabled"] = enabled
        return self.json({"success": True, "enabled": enabled})
