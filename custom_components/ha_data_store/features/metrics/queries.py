"""指标管理查询 Mixin（原 QueryView 的 metrics_* 方法）。"""
from __future__ import annotations

import json

from aiohttp import web

from ...core.security.errors import safe_error_message as _safe_error

from .metrics import compute_metrics_query_sync, list_metrics_sync


class MetricsQueryMixin:
    """指标目录/查询方法；由 QueryView 继承。"""

    def _query_metrics_query(self, db_path: str, request: web.Request) -> dict:
        """【通用指标】按指标目录中的定义执行查询（元数据驱动的通用引擎）。

        参数：
          metric_id → 指标 ID（必填；目录见 type=metrics_catalog 或管理页「📊 指标管理」）
          start/end/date/month/year/days → 时间过滤（优先级同其它接口；days = 最近 N 天）
          entities  → 逗号分隔实体过滤（别名 entity_id）
          room      → 房间过滤
          group_by  → 覆盖默认分组（none/entity/room/name/day/hour/month/year）
          agg       → 覆盖聚合（avg/sum/max/min/count/count_distinct）
          order     → asc/desc（默认 auto：时间维度 asc，其余按值 desc）
          filters   → 附加等值过滤，JSON 对象字符串，如 {"room":"客厅"}
          limit/offset → 分页（0 = 不限）
          detail    → 1 额外返回原始记录（条数由 detail_limit 控制，默认 50）
          sql       → 1 返回生成的 SQL（调试用）

        返回：{metric_id, name, unit, range, group_by, agg, row_count, count,
              summary{rows,samples,total_count,value,avg,min,max}, rows[], series{labels,values}}
        """
        q = request.query
        metric_id = (q.get("metric_id", "") or "").strip()
        if not metric_id:
            raise ValueError("缺少 metric_id 参数")

        def _csv(name: str) -> list[str]:
            raw = (q.get(name, "") or "").replace("，", ",")
            return [x.strip() for x in raw.split(",") if x.strip()]

        filters = None
        raw_filters = (q.get("filters", "") or "").strip()
        if raw_filters:
            try:
                parsed = json.loads(raw_filters)
            except Exception as exc:
                raise ValueError(f"filters 需为 JSON 对象字符串，如 {{\"room\":\"客厅\"}}: {_safe_error(exc)}") from exc
            if not isinstance(parsed, dict):
                raise ValueError("filters 需为 JSON 对象字符串")
            filters = {str(k): v for k, v in parsed.items()}

        return compute_metrics_query_sync(
            db_path,
            metric_id,
            start=(q.get("start", "") or "").strip(),
            end=(q.get("end", "") or "").strip(),
            date=(q.get("date", "") or "").strip(),
            month=(q.get("month", "") or "").strip(),
            year=(q.get("year", "") or "").strip(),
            days=self._to_int(q.get("days", ""), 0),
            entities=_csv("entities") or _csv("entity_id"),
            room=(q.get("room", "") or "").strip(),
            group_by=(q.get("group_by", "") or "").strip(),
            agg=(q.get("agg", "") or "").strip(),
            order=(q.get("order", "auto") or "auto").strip(),
            limit=self._to_int(q.get("limit", ""), 0),
            offset=self._to_int(q.get("offset", ""), 0),
            filters=filters,
            detail=(q.get("detail", "0") or "0").strip() in ("1", "true", "yes"),
            detail_limit=self._to_int(q.get("detail_limit", ""), 50),
            include_sql=(q.get("sql", "0") or "0").strip() in ("1", "true", "yes"),
        )

    def _query_metrics_catalog(self, db_path: str, request: web.Request) -> dict:
        """【通用指标】指标目录（对外只读，配合 type=metrics_query 使用）。

        参数：category（分类过滤）、keyword（模糊搜索）、enabled_only（默认 1，只看启用）
        返回：{count, metrics: [{metric_id, name, category, source_table, agg, unit, ...}]}
        """
        q = request.query
        items = list_metrics_sync(
            db_path,
            (q.get("category", "") or "").strip(),
            (q.get("enabled_only", "1") or "1").strip() in ("1", "true", "yes"),
            (q.get("keyword", "") or "").strip(),
        )
        return {"count": len(items), "metrics": items}
