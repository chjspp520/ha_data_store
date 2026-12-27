"""扫地机器人查询 Mixin（原 QueryView 的 vacuum_history 方法）。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import sqlite3

from aiohttp import web

from ...const import TABLE_VACUUM_HISTORY


class VacuumQueryMixin:
    """扫地机器人历史查询；由 QueryView 继承。"""

    def _query_vacuum_history(self, db_path: str, request: web.Request) -> dict:
        """查询扫地机器人位置轨迹。

        参数：
          - vacuum_id: 机器人ID（必填）
          - date:      YYYY-MM-DD（可选）
          - limit:     返回条数（默认 5000）
        """
        vacuum_id = request.query.get("vacuum_id", "").strip()
        date = request.query.get("date", "").strip()
        try:
            limit = int(request.query.get("limit", "5000").strip())
        except ValueError:
            limit = 5000

        if not vacuum_id:
            raise ValueError("vacuum_history 需要 vacuum_id 参数")

        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row

            conditions = ["vacuum_id = ?"]
            sql_params: list = [vacuum_id]

            if date:
                conditions.append("datetime LIKE ?")
                sql_params.append(f"{date}%")

            where_clause = " AND ".join(conditions)

            cursor = conn.execute(
                f"SELECT * FROM {TABLE_VACUUM_HISTORY} "
                f"WHERE {where_clause} ORDER BY seq ASC LIMIT ?",
                (*sql_params, limit),
            )
            records = [dict(row) for row in cursor.fetchall()]

            # 获取列名
            table_info = conn.execute(f"PRAGMA table_info({TABLE_VACUUM_HISTORY})").fetchall()
            col_names = [row[1] for row in table_info if row[1] != "id"]

            count_row = conn.execute(
                f"SELECT COUNT(*) FROM {TABLE_VACUUM_HISTORY} WHERE {where_clause}",
                sql_params,
            ).fetchone()
            total = count_row[0] if count_row else 0

            return {
                "records": records,
                "total": total,
                "columns": col_names,
                "vacuum_id": vacuum_id,
            }
        finally:
            conn.close()
