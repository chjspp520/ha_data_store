"""操作记录查询 Mixin（原 QueryView 的 user_actions_* 方法）。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import sqlite3

from aiohttp import web

from ...const import DEFAULT_TIMEZONE, TABLE_USER_ACTIONS
from ...core.api_base import _get_local_iso


class ActionLogQueryMixin:
    """用户操作记录查询；由 QueryView 继承。"""

    def _query_user_actions(self, db_path: str, request: web.Request) -> dict:
        """用户操作记录查询（user_actions 表）。

        子类型（type 参数）：
        - user_actions_daily      : date=YYYY-MM-DD（entity_id 可选）→ 指定日期操作
        - user_actions_range      : start/end=YYYY-MM-DD（entity_id 可选）→ 日期段操作
        - user_actions_month_dates: month=YYYY-MM              → 该月哪些日期有数据
        - user_actions_hour_dist  : entity_id(可选)            → 数据点按小时分布（00-23）
        - user_actions_entity_summary : (可选 limit)           → 各实体操作次数排行
        - user_actions_user_summary   :                        → 按用户汇总操作次数
        """
        query_type = request.query.get("type", "").strip().lower()
        entity_id = request.query.get("entity_id", "").strip()
        date = request.query.get("date", "").strip()
        start = request.query.get("start", "").strip()
        end = request.query.get("end", "").strip()
        month = request.query.get("month", "").strip()
        try:
            limit = int(request.query.get("limit", "200").strip())
            if limit < 1:
                limit = 200
        except ValueError:
            limit = 200

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            # 1) 指定日期（entity_id 可选过滤）
            if query_type == "user_actions_daily":
                if not date:
                    raise ValueError("user_actions_daily 需要 date 参数 (YYYY-MM-DD)")
                conds, params = ["substr(ts_text,1,10) = ?"], [date]
                if entity_id:
                    conds.append("entity_id = ?")
                    params.append(entity_id)
                rows = [dict(r) for r in conn.execute(
                    f"SELECT * FROM {TABLE_USER_ACTIONS} "
                    f"WHERE {' AND '.join(conds)} ORDER BY ts ASC LIMIT ?",
                    (*params, limit),
                ).fetchall()]
                return {"date": date, "count": len(rows), "actions": rows}

            # 2) 日期段（entity_id 可选过滤）
            if query_type == "user_actions_range":
                if not start or not end:
                    raise ValueError("user_actions_range 需要 start/end 参数 (YYYY-MM-DD)")
                conds, params = ["substr(ts_text,1,10) >= ?", "substr(ts_text,1,10) <= ?"], [start, end]
                if entity_id:
                    conds.append("entity_id = ?")
                    params.append(entity_id)
                rows = [dict(r) for r in conn.execute(
                    f"SELECT * FROM {TABLE_USER_ACTIONS} "
                    f"WHERE {' AND '.join(conds)} ORDER BY ts ASC LIMIT ?",
                    (*params, limit),
                ).fetchall()]
                return {"start": start, "end": end, "count": len(rows), "actions": rows}

            # 3) 指定月哪些日期有数据
            if query_type == "user_actions_month_dates":
                if not month:
                    raise ValueError("user_actions_month_dates 需要 month 参数 (YYYY-MM)")
                dates = [dict(r) for r in conn.execute(
                    f"SELECT substr(ts_text,1,10) AS day, COUNT(*) AS count "
                    f"FROM {TABLE_USER_ACTIONS} WHERE substr(ts_text,1,7) = ? "
                    f"GROUP BY substr(ts_text,1,10) ORDER BY day ASC",
                    (month,),
                ).fetchall()]
                return {"month": month, "count": len(dates), "dates": dates}

            # 4) 数据点按小时分布（可指定实体）
            if query_type == "user_actions_hour_dist":
                sql = (f"SELECT substr(ts_text,12,2) AS hour, COUNT(*) AS count "
                       f"FROM {TABLE_USER_ACTIONS} ")
                conds, params = [], []
                if entity_id:
                    conds.append("entity_id = ?")
                    params.append(entity_id)
                if conds:
                    sql += " WHERE " + " AND ".join(conds)
                sql += " GROUP BY substr(ts_text,12,2) ORDER BY hour ASC"
                rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
                filled = {f"{h:02d}": 0 for h in range(24)}
                for r in rows:
                    filled[r["hour"]] = r["count"]
                return {"entity_id": entity_id or "*", "hours": filled}

            # 5) 各实体操作次数排行
            if query_type == "user_actions_entity_summary":
                rows = [dict(r) for r in conn.execute(
                    f"SELECT entity_id, name, action, COUNT(*) AS count, MAX(ts_text) AS last_used "
                    f"FROM {TABLE_USER_ACTIONS} GROUP BY entity_id ORDER BY count DESC LIMIT ?",
                    (limit,),
                ).fetchall()]
                return {"total": len(rows), "devices": rows}

            # 6) 按用户汇总
            if query_type == "user_actions_user_summary":
                rows = [dict(r) for r in conn.execute(
                    f"SELECT user_name, COUNT(*) AS count, COUNT(DISTINCT entity_id) AS entities "
                    f"FROM {TABLE_USER_ACTIONS} GROUP BY user_name ORDER BY count DESC",
                ).fetchall()]
                return {"users": rows}

            # 7) 指定实体当日的最后一条记录
            if query_type == "user_actions_entity_last_today":
                if not entity_id:
                    raise ValueError("user_actions_entity_last_today 需要 entity_id 参数")
                today = _get_local_iso(DEFAULT_TIMEZONE)[:10]
                row = conn.execute(
                    f"SELECT * FROM {TABLE_USER_ACTIONS} "
                    f"WHERE entity_id = ? AND substr(ts_text,1,10) = ? "
                    f"ORDER BY ts DESC LIMIT 1",
                    (entity_id, today),
                ).fetchone()
                return {
                    "entity_id": entity_id,
                    "date": today,
                    "record": dict(row) if row else None,
                }

            raise ValueError(f"未知的用户动作查询类型: {query_type}")
        finally:
            conn.close()
