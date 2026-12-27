"""属性提取查询 Mixin（原 QueryView 的 attr_* 方法）。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import logging
import re
import sqlite3

from aiohttp import web

from ...const import get_attr_table_name
from ...core.api_base import _safe_error

_LOGGER = logging.getLogger(__name__)


class AttributeQueryMixin:
    """属性提取查询方法；由 QueryView 继承。"""

    def _query_attr_history(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        room = params["room"]
        date = params["date"]
        start = params["start"]
        end = params["end"]
        limit = params["limit"] or 500
        attr_type_raw = request.query.get("attr_type", "").strip()
        order_by = request.query.get("order_by", "").strip()
        try:
            offset = int(request.query.get("offset", "0").strip())
        except ValueError:
            offset = 0
        fields_raw = request.query.get("fields", "").strip()

        if not entity_id and not room:
            raise ValueError("attr_history 需要 entity_id 或 room 参数")
        if not attr_type_raw:
            raise ValueError("attr_history 需要 attr_type 参数")

        # 支持逗号分隔的多类型
        attr_types = [a.strip() for a in attr_type_raw.split(",") if a.strip()]

        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row

            conditions = []
            sql_params: list = []
            if entity_id:
                conditions.append("entity_id = ?")
                sql_params.append(entity_id)
            if room:
                conditions.append("room = ?")
                sql_params.append(room)
            if date:
                conditions.append("datetime LIKE ?")
                sql_params.append(f"{date}%")
            if start:
                conditions.append("datetime >= ?")
                sql_params.append(start)
            if end:
                conditions.append("datetime <= ?")
                sql_params.append(end + " 23:59:59")

            where_clause = " AND ".join(conditions) if conditions else "1=1"

            records_by_table = {}
            all_tables = []
            grand_total = 0

            for attr_type in attr_types:
                tbl = get_attr_table_name(attr_type)
                all_tables.append(tbl)

                try:
                    table_info = conn.execute(f"PRAGMA table_info({tbl})").fetchall()
                    col_names = [row[1] for row in table_info if row[1] != "id"]

                    cursor = conn.execute(
                        f"SELECT * FROM {tbl} WHERE {where_clause} "
                        f"ORDER BY datetime DESC LIMIT ?",
                        (*sql_params, limit),
                    )
                    batch = [dict(row) for row in cursor.fetchall()]

                    count_row = conn.execute(
                        f"SELECT COUNT(*) FROM {tbl} WHERE {where_clause}",
                        sql_params,
                    ).fetchone()
                    tbl_total = count_row[0] if count_row else 0

                    records_by_table[tbl] = {
                        "records": batch,
                        "total": tbl_total,
                        "columns": col_names,
                    }
                    grand_total += tbl_total
                except Exception:
                    records_by_table[tbl] = {
                        "records": [],
                        "total": 0,
                        "columns": [],
                        "error": "表不存在或查询失败",
                    }
                    _LOGGER.warning("[query] attr_history 表 %s 不存在或查询失败", tbl)

            # 单表保持旧格式兼容，多表按表分组
            is_multi = len(attr_types) > 1
            single_tbl = all_tables[0] if all_tables else ""

            if is_multi:
                return {
                    "records": records_by_table,
                    "total": grand_total,
                    "tables": all_tables,
                }
            else:
                tbl_info = records_by_table.get(single_tbl, {})
                return {
                    "records": tbl_info.get("records", []),
                    "total": tbl_info.get("total", 0),
                    "table": single_tbl,
                    "columns": tbl_info.get("columns", []),
                }
        except Exception:
            if len(attr_types) > 1:
                return {"records": {}, "total": 0, "tables": [get_attr_table_name(a) for a in attr_types], "error": f"表查询失败: {', '.join(get_attr_table_name(a) for a in attr_types)}"}
            tbl = get_attr_table_name(attr_types[0]) if attr_types else ""
            return {"records": [], "total": 0, "table": tbl, "columns": [], "error": f"表 {tbl} 可能不存在"}
        finally:
            conn.close()

    def _query_attr_daily(self, db_path: str, request: web.Request) -> dict:
        """返回指定月份每一天的属性记录分组。
        参数: attr_type(单表), entity_id, month(YYYY-MM), date_field(可选，默认从表列名自动检测)
        """
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        month = params["month"]
        attr_type_raw = request.query.get("attr_type", "").strip()
        date_field = request.query.get("date_field", "").strip()

        if not entity_id:
            raise ValueError("attr_daily 需要 entity_id 参数")
        if not attr_type_raw:
            raise ValueError("attr_daily 需要 attr_type 参数")
        if not month:
            raise ValueError("attr_daily 需要 month 参数（格式：YYYY-MM）")

        import re
        if not re.match(r"^\d{4}-\d{2}$", month):
            raise ValueError("month 参数格式错误，应为 YYYY-MM")

        # 仅支持单表
        if "," in attr_type_raw:
            raise ValueError("attr_daily 仅支持单表查询，请指定一个 attr_type")
        attr_type = attr_type_raw.strip()
        tbl = get_attr_table_name(attr_type)

        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row

            # 从表结构自动检测日期字段
            table_info = conn.execute(f"PRAGMA table_info({tbl})").fetchall()
            if not table_info:
                return {
                    "entity_id": entity_id, "attr_type": attr_type,
                    "month": month, "table": tbl,
                    "daily_records": [], "error": f"表 {tbl} 不存在",
                }

            col_names = [row[1] for row in table_info if row[1] != "id"]

            if not date_field:
                # 优先 datetime，其次按常见日期字段名匹配
                if "datetime" in col_names:
                    date_field = "datetime"
                else:
                    candidates = [c for c in col_names if c in ("on_time", "date", "day", "created_at", "updated_at")]
                    if not candidates:
                        candidates = [c for c in col_names if "time" in c.lower() or "date" in c.lower()]
                    date_field = candidates[0] if candidates else col_names[0]
            elif date_field not in col_names:
                raise ValueError(f"日期字段 '{date_field}' 在表 {tbl} 中不存在，可选字段: {', '.join(col_names)}")

            pattern = f"{month}-%"
            cursor = conn.execute(
                f"SELECT * FROM {tbl} WHERE entity_id = ? AND {date_field} LIKE ? "
                f"ORDER BY {date_field} DESC",
                (entity_id, pattern),
            )
            all_rows = [dict(row) for row in cursor.fetchall()]

            daily: dict[str, list] = {}
            for row in all_rows:
                val = str(row.get(date_field, ""))
                day_key = val[:10] if len(val) >= 10 else val
                daily.setdefault(day_key, []).append(row)

            daily_records = []
            for day_key in sorted(daily.keys(), reverse=True):
                daily_records.append({
                    "date": day_key,
                    "records": daily[day_key],
                    "count": len(daily[day_key]),
                })

            # 取第一条记录的日期字段值作为参考
            sample_val = str(all_rows[0].get(date_field, ""))[:19] if all_rows else None

            return {
                "entity_id": entity_id,
                "attr_type": attr_type,
                "table": tbl,
                "month": month,
                "date_field": date_field,
                "daily_records": daily_records,
                "total_days": len(daily_records),
                "columns": col_names,
                "total_rows": len(all_rows),
                "sample_date_value": sample_val,
            }
        except Exception as exc:
            _LOGGER.exception("[query] attr_daily 查询异常")
            return {
                "entity_id": entity_id, "attr_type": attr_type,
                "month": month, "table": tbl,
                "daily_records": [], "error": _safe_error(exc),
            }
        finally:
            conn.close()

    def _query_attr_latest(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        attr_type_raw = request.query.get("attr_type", "").strip()

        if not entity_id:
            raise ValueError("attr_latest 需要 entity_id 参数")
        if not attr_type_raw:
            raise ValueError("attr_latest 需要 attr_type 参数")

        # 支持逗号分隔的多类型
        attr_types = [a.strip() for a in attr_type_raw.split(",") if a.strip()]

        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            results: dict = {}
            for attr_type in attr_types:
                tbl = get_attr_table_name(attr_type)
                try:
                    cursor = conn.execute(
                        f"SELECT * FROM {tbl} WHERE entity_id = ? "
                        f"ORDER BY datetime DESC LIMIT 1",
                        (entity_id,),
                    )
                    row = cursor.fetchone()
                    results[attr_type] = dict(row) if row else None
                except Exception:
                    results[attr_type] = None
            return {"attr_types": attr_types, "results": results}
        finally:
            conn.close()

    def _query_attr_latest_single(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        attr_type = request.query.get("attr_type", "").strip()

        if not entity_id:
            raise ValueError("attr_latest 需要 entity_id 参数")
        if not attr_type:
            raise ValueError("attr_latest 需要 attr_type 参数")

        tbl = get_attr_table_name(attr_type)
        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            table_info = conn.execute(f"PRAGMA table_info({tbl})").fetchall()
            col_names = [row[1] for row in table_info if row[1] != "id"]

            cursor = conn.execute(
                f"SELECT * FROM {tbl} WHERE entity_id = ? "
                f"ORDER BY datetime DESC LIMIT 1",
                (entity_id,),
            )
            row = cursor.fetchone()
            return {"record": dict(row) if row else None, "columns": col_names}
        except Exception:
            return {"record": None, "error": f"表 {tbl} 可能不存在"}
        finally:
            conn.close()
