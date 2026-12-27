"""家庭洞察查询 Mixin（原 QueryView 的 timeline / room_occupancy 方法）。"""
from __future__ import annotations

from aiohttp import web

from .insights import build_timeline_sync, compute_room_occupancy_sync


class InsightsQueryMixin:
    """家庭洞察时间线/房间占用查询；由 QueryView 继承。"""

    def _query_timeline(self, db_path: str, request: web.Request) -> dict:
        """【家庭洞察】统一事件流：设备开关 / 用户操作 / 自动化 / 扫地机 / 小爱 / 健康 / 打印机合并成一条时间线。

        设备记录按 A 方案展开为 on / off 两个事件（运行中只有 on）；
        时间为「天/日期/时间段/月/年」粒度（`device_history` 已在午夜拆分，无跨天记录），**不分页**。

        参数：
          date / start+end / month / year / today=1 → 时间窗（默认今日）
          sources  → 来源过滤（默认全部）：
                     device,user_action,automation,vacuum,xiaoai,health,printer
          events   → 仅 device 有效：on / off（默认两者）
          entities → 实体过滤（device / user_action / vacuum / xiaoai）
          rooms    → 房间过滤（device.room / user_action.room_name）
          users    → 用户过滤（device.on_user/off_user、user_action.user_name）
          keyword  → 关键词（设备名 / 操作 / 自动化 / 小爱文本 / 健康名称·备注 / 打印机名）
          limit    → 单次上限（默认 500，上限 5000；超出时 truncated=true）
          detail   → 0 不返回 extra 明细（默认 1）

        返回：{range, count, total, truncated, by_source{}, items[]}
        """
        q = request.query

        def _flag(name: str, default: bool = False) -> bool:
            raw = (q.get(name, "") or "").strip().lower()
            return default if raw == "" else raw in ("1", "true", "yes", "on")

        return build_timeline_sync(
            db_path,
            date=(q.get("date", "") or "").strip(),
            start=(q.get("start", "") or "").strip(),
            end=(q.get("end", "") or "").strip(),
            month=(q.get("month", "") or "").strip(),
            year=(q.get("year", "") or "").strip(),
            today=_flag("today"),
            sources=(q.get("sources", "") or ""),
            events=(q.get("events", "") or ""),
            entities=(q.get("entities", "") or "") or (q.get("entity_id", "") or ""),
            rooms=(q.get("rooms", "") or ""),
            users=(q.get("users", "") or ""),
            keyword=(q.get("keyword", "") or ""),
            limit=self._to_int(q.get("limit", ""), 500) or 500,
            detail=_flag("detail", True),
        )

    def _query_room_occupancy(self, db_path: str, request: web.Request) -> dict:
        """【家庭洞察】房间占用排行：由 `device_history` 中 `name='人在'` 记录计算。

        严谨口径：同一房间的重叠区间先做**区间并集**再累计时长（多个"人在"实体、
        抖动重复上报都不会重复计时）；另附门户（`name='入户门'`）事件与日/小时分解。

        参数：
          date / start+end / month / year / today=1 → 时间窗（默认今日）
          rooms         → 只统计这些房间
          include_empty → 1 时无数据的房间也返回 0（房间清单取自 entity_configs.room）
          bucket        → none | day（按日序列）| hour（24 小时分布，单日查询）
          door          → 0 不返回门户事件（默认 1）
          detail        → 0 不返回每房间合并区间明细（默认 1）

        返回：{range, total_duration_hour, top_room, occupied_rooms, rooms[], series?, by_hour?, door?}
        """
        q = request.query

        def _flag(name: str, default: bool = False) -> bool:
            raw = (q.get(name, "") or "").strip().lower()
            return default if raw == "" else raw in ("1", "true", "yes", "on")

        return compute_room_occupancy_sync(
            db_path,
            date=(q.get("date", "") or "").strip(),
            start=(q.get("start", "") or "").strip(),
            end=(q.get("end", "") or "").strip(),
            month=(q.get("month", "") or "").strip(),
            year=(q.get("year", "") or "").strip(),
            today=_flag("today"),
            rooms=(q.get("rooms", "") or ""),
            include_empty=_flag("include_empty"),
            bucket=(q.get("bucket", "") or "none").strip(),
            door=_flag("door", True),
            detail=_flag("detail", True),
        )
