"""传感器类（environment）查询 Mixin（原 QueryView 的 env_* 方法）。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import sqlite3

from aiohttp import web

from ...const import VALID_METRICS, get_env_table_name


class EnvironmentQueryMixin:
    """传感器类（environment）查询方法；由 QueryView 继承。"""

    def _query_env_history(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        room = params["room"]

        if not entity_id and not room:
            raise ValueError("entity_id 或 room 至少需要一个")

        metric_raw = params["metric"]
        if not metric_raw:
            raise ValueError("env_history 必须指定 metric 参数（temperature/humidity/pm25/co2/power/sensor）")

        # 支持逗号分隔的多指标
        metrics = [m.strip() for m in metric_raw.split(",") if m.strip()]
        invalid = [m for m in metrics if m not in VALID_METRICS]
        if invalid:
            raise ValueError(f"无效的 metric: {', '.join(invalid)}，可选: {', '.join(VALID_METRICS)}")

        date = params["date"]
        month = params["month"]
        year = params["year"]
        start = params["start"]
        end = params["end"]
        limit = params["limit"] or 1000

        # 构建 datetime 过滤条件
        datetime_conditions: list[str] = []
        datetime_params: list[str] = []

        if start and end:
            # start/end 范围查询
            datetime_conditions.append("datetime >= ?")
            datetime_params.append(f"{start} 00:00:00")
            datetime_conditions.append("datetime <= ?")
            datetime_params.append(f"{end} 23:59:59")
        elif date:
            datetime_conditions.append("datetime LIKE ?")
            datetime_params.append(f"{date}%")
        elif month:
            datetime_conditions.append("datetime LIKE ?")
            datetime_params.append(f"{month}-%")
        elif year:
            datetime_conditions.append("datetime LIKE ?")
            datetime_params.append(f"{year}-%")

        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row

            conditions = []
            sql_params_base: list = []
            if entity_id:
                conditions.append("entity_id = ?")
                sql_params_base.append(entity_id)
            if room:
                conditions.append("room = ?")
                sql_params_base.append(room)
            conditions.extend(datetime_conditions)
            where_clause = " AND ".join(conditions) if conditions else "1=1"

            all_records: list = []
            for metric in metrics:
                tbl = get_env_table_name(metric)
                sql = (
                    f"SELECT id, entity_id, name, datetime, value, room, "
                    f"  '{metric}' AS metric "
                    f"FROM {tbl} WHERE {where_clause} "
                    f"ORDER BY datetime ASC LIMIT ?"
                )
                sql_params = list(sql_params_base) + datetime_params + [limit]
                cursor = conn.execute(sql, sql_params)
                for row in cursor.fetchall():
                    all_records.append(dict(row))

            # 多指标时按 datetime 排序
            if len(metrics) > 1:
                all_records.sort(key=lambda r: r.get("datetime", ""))

            return {
                "metrics": metrics,
                "records": all_records,
                "metadata": {"total_count": len(all_records)},
            }
        finally:
            conn.close()

    def _query_env_latest(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        room = params["room"]

        if not entity_id and not room:
            raise ValueError("entity_id 或 room 至少需要一个")

        metric_raw = params["metric"]
        if not metric_raw:
            raise ValueError("env_latest 必须指定 metric 参数（temperature/humidity/pm25/co2/power/sensor）")

        # 支持逗号分隔的多指标
        metrics = [m.strip() for m in metric_raw.split(",") if m.strip()]
        invalid = [m for m in metrics if m not in VALID_METRICS]
        if invalid:
            raise ValueError(f"无效的 metric: {', '.join(invalid)}，可选: {', '.join(VALID_METRICS)}")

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
            where_clause = " AND ".join(conditions)

            results: dict = {}
            for metric in metrics:
                tbl = get_env_table_name(metric)
                cursor = conn.execute(
                    f"SELECT id, entity_id, name, datetime, value, room, '{metric}' AS metric "
                    f"FROM {tbl} WHERE {where_clause} ORDER BY datetime DESC LIMIT 1",
                    (*sql_params,),
                )
                row = cursor.fetchone()
                if row:
                    results[metric] = dict(row)

            return {"metrics": metrics, "latest": results}
        finally:
            conn.close()

    def _query_env_data_periods(self, db_path: str, request: web.Request) -> dict:
        return self._query_data_periods(db_path, request, kind="env")
