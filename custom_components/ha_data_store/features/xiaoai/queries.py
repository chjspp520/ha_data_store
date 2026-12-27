"""小爱对话查询 Mixin（原 QueryView 的 xiaoai_history 方法）。"""
from __future__ import annotations

from aiohttp import web


class XiaoaiQueryMixin:
    """小爱对话历史查询；由 QueryView 继承。"""

    def _query_xiaoai_history(self, db_path: str, request: web.Request) -> dict:
        """查询小爱对话记录。参数: entity_id(必填), start, end, limit"""
        from . import query_history_sync
        entity_id = request.query.get("entity_id", "").strip()
        start = request.query.get("start", "").strip()
        end = request.query.get("end", "").strip()
        try:
            limit = int(request.query.get("limit", "500").strip())
        except ValueError:
            limit = 500
        return query_history_sync(db_path, entity_id, start, end, limit)
