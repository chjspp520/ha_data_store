"""打印机查询 Mixin（原 QueryView 的 printer_* 方法）。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import sqlite3

from aiohttp import web


class PrinterQueryMixin:
    """打印机统计查询；由 QueryView 继承。"""

    def _query_printer(self, db_path: str, request: web.Request) -> dict:
        """打印数据查询。参数: stats_entity(必填), month, date, start, end。

        以统计数据实体 stats_entity 定位打印机配置；调用 printer.py 中对应查询函数。
        """
        from . import (
            TABLE_PRINTER_CONFIGS,
            query_printer_years,
            query_printer_month_dates,
            query_printer_total,
            query_printer_monthly_total,
            query_printer_daily_range,
            query_printer_detail,
        )
        query_type = request.query.get("type", "").strip().lower()
        stats_entity = request.query.get("stats_entity", "").strip()
        if not stats_entity:
            raise ValueError("printer_* 查询需要 stats_entity 参数（打印机统计数据实体）")

        # 根据统计实体定位打印机名称 name
        conn = _connect_ro(db_path, timeout=30)
        try:
            row = conn.execute(
                f"SELECT name FROM {TABLE_PRINTER_CONFIGS} WHERE stats_entity = ?",
                (stats_entity,),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            raise ValueError(f"未找到打印机配置: {stats_entity}")
        name = row[0]

        if query_type == "printer_years":
            return query_printer_years(db_path, name)
        if query_type == "printer_month_dates":
            return query_printer_month_dates(
                db_path, name, request.query.get("month", "").strip()
            )
        if query_type == "printer_total":
            return query_printer_total(db_path, name)
        if query_type == "printer_monthly_total":
            return query_printer_monthly_total(db_path, name)
        if query_type == "printer_daily_range":
            return query_printer_daily_range(
                db_path, name,
                request.query.get("start", "").strip(),
                request.query.get("end", "").strip(),
            )
        if query_type == "printer_detail":
            return query_printer_detail(
                db_path, name, request.query.get("date", "").strip()
            )
        raise ValueError(f"未知的打印机查询类型: {query_type}")
