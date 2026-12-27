"""个人健康查询 Mixin（原 QueryView 的 health_* 方法）。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import sqlite3

from aiohttp import web

from ...const import TABLE_HEALTH_RECORDS


class HealthQueryMixin:
    """个人健康历史/最新查询；由 QueryView 继承。"""

    def _query_health_history(self, db_path: str, request: web.Request) -> dict:
        """查询健康记录。参数: name, type, start, end, limit, offset, order_by"""
        name = request.query.get("name", "").strip()
        health_type = request.query.get("health_type", "").strip()
        start = request.query.get("start", "").strip()
        end = request.query.get("end", "").strip()
        try:
            limit = int(request.query.get("limit", "100").strip())
        except ValueError:
            limit = 100
        try:
            offset = int(request.query.get("offset", "0").strip())
        except ValueError:
            offset = 0
        order_by = request.query.get("order_by", "").strip()

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            where_clauses: list[str] = []
            params: list = []

            if name:
                where_clauses.append("name = ?")
                params.append(name)
            if health_type:
                where_clauses.append("type = ?")
                params.append(health_type)
            if start:
                where_clauses.append("date_time >= ?")
                params.append(start)
            if end:
                where_clauses.append("date_time <= ?")
                params.append(end + " 23:59:59")

            # 排序
            safe_cols = {"date_time", "name", "type", "dp", "sp", "pr", "height", "weight", "bmi", "temp"}
            if order_by and order_by.lstrip("-") in safe_cols:
                desc = "DESC" if order_by.startswith("-") else "ASC"
                col = order_by.lstrip("-")
                order_clause = f'ORDER BY "{col}" {desc}'
            else:
                order_clause = "ORDER BY date_time DESC"

            if where_clauses:
                where_sql = " WHERE " + " AND ".join(where_clauses)
                count_sql = f'SELECT COUNT(*) FROM "{TABLE_HEALTH_RECORDS}"{where_sql}'
                data_sql = f'SELECT * FROM "{TABLE_HEALTH_RECORDS}"{where_sql} {order_clause} LIMIT ? OFFSET ?'
                total = conn.execute(count_sql, tuple(params)).fetchone()[0]
                rows = conn.execute(data_sql, tuple(params) + (limit, offset)).fetchall()
            else:
                count_sql = f'SELECT COUNT(*) FROM "{TABLE_HEALTH_RECORDS}"'
                data_sql = f'SELECT * FROM "{TABLE_HEALTH_RECORDS}" {order_clause} LIMIT ? OFFSET ?'
                total = conn.execute(count_sql).fetchone()[0]
                rows = conn.execute(data_sql, (limit, offset)).fetchall()

            return {
                "rows": [dict(r) for r in rows],
                "total": total,
                "limit": limit,
                "offset": offset,
            }
        finally:
            conn.close()

    def _query_health_latest(self, db_path: str, request: web.Request) -> dict:
        """查询某人最新健康记录。参数: name"""
        name = request.query.get("name", "").strip()
        if not name:
            raise ValueError("health_latest 需要 name 参数")

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                f'SELECT * FROM "{TABLE_HEALTH_RECORDS}" WHERE name = ? ORDER BY date_time DESC LIMIT 1',
                (name,),
            ).fetchone()
            return dict(row) if row else {}
        finally:
            conn.close()
