"""万能参数化查询视图 QueryView（GET /api/ha_data_store/query?type=...）。

设备/传感器/属性/指标/扫地机/电力/健康/小爱/打印机/操作记录/家庭洞察等域查询方法
已拆到对应 `features/*/queries.py` 的 Mixin，由本类多继承组合；这里只保留公共路由、
通用聚合/房间/排行查询与公共参数辅助方法。
"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import json
import logging
import re
import sqlite3

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import (
    CATEGORY_ATTRIBUTE,
    CATEGORY_DEVICE,
    CATEGORY_ENVIRONMENT,
    CATEGORY_VACUUM,
    TABLE_ATTR_TYPE_DEFS,
    TABLE_DEVICE_HISTORY,
    TABLE_ENTITY_CONFIGS,
    TABLE_VACUUM_HISTORY,
    VALID_METRICS,
    get_attr_table_name,
    get_env_table_name,
)
from ...core.api_base import _BaseDBView, _safe_error
from ..action_log.queries import ActionLogQueryMixin
from ..attribute.queries import AttributeQueryMixin
from ..device.queries import DeviceQueryMixin
from ..environment.queries import EnvironmentQueryMixin
from ..health.queries import HealthQueryMixin
from ..insights.queries import InsightsQueryMixin
from ..metrics.queries import MetricsQueryMixin
from ..power.power_calc import (
    compute_entities_dates_sync,
    compute_entities_grid_hours_sync,
    compute_entities_hours_sync,
    compute_entities_period_agg_sync,
    compute_entities_weekday_hours_sync,
    compute_entity_daily_usage_sync,
    compute_entity_hour_dates_sync,
    compute_entity_hour_dist_sync,
    compute_month_entities_daily_sync,
    compute_whole_house_usage_sync,
)
from ..power.queries import PowerQueryMixin
from ..printer.queries import PrinterQueryMixin
from ..vacuum.queries import VacuumQueryMixin
from ..xiaoai.queries import XiaoaiQueryMixin

_LOGGER = logging.getLogger(__name__)


class QueryView(DeviceQueryMixin, EnvironmentQueryMixin, AttributeQueryMixin, MetricsQueryMixin, VacuumQueryMixin, PowerQueryMixin, HealthQueryMixin, XiaoaiQueryMixin, PrinterQueryMixin, ActionLogQueryMixin, InsightsQueryMixin, _BaseDBView):
    """万能参数化查询：通过 type 参数路由到预定义查询。

    支持的 type:
      - device_history  : 设备开关记录（按日/月/年智能返回 + 内嵌汇总）
      - device_summary  : 纯汇总（不返回记录，仅汇总数字）
      - env_history     : 环境历史记录（含元数据：最新日期、总条数、起止时间）
      - env_latest      : 环境最新一条记录
      - attr_history    : 属性历史记录
      - attr_latest     : 属性最新一条记录
      - entities        : 已配置实体列表
    """

    url = "/api/ha_data_store/query"

    perm_group = "db_viewer"
    name = "api:ha_data_store:query"

    # ------------------------------------------------------------------ #
    #  GET 入口                                                           #
    # ------------------------------------------------------------------ #
    async def get(self, request: web.Request) -> web.Response:
        query_type = request.query.get("type", "").strip().lower()
        if not query_type:
            return self.json(
                {"success": False, "error": "缺少 type 参数，可选: device_history, device_entities, device_last_used, timeline, room_occupancy, metrics_query, metrics_catalog, device_summary, device_users_list, device_user_history, device_user_summary, device_on_user_history, device_off_user_history, device_user_by_date, device_user_by_month, device_user_month_dates, env_history, env_latest, attr_history, attr_latest, attr_daily, entities, rooms_daily, rooms_multi_metric, vacuum_history, entity_data_dates, room_data_dates, all_rooms_data_dates, aggregate_daily, aggregate_monthly, aggregate_yearly, aggregate_room_daily, aggregate_room_monthly, aggregate_room_yearly_daily, whole_house_usage, ranking_daily, ranking_monthly, ranking_yearly, electricity_standard, health_history, health_latest, xiaoai_history, printer_years, printer_month_dates, printer_total, printer_monthly_total, printer_daily_range, printer_detail, power_energy_joined, power_energy_multi, device_usage_multi, device_usage_detail, device_usage_total, device_usage_history, device_usage_avg, pwr_meta, pwr_dashboard, pwr_breakdown, pwr_reconcile, pwr_periods, pwr_calendar, pwr_query"},
                status_code=400,
            )

        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp

        try:
            if query_type == "device_history":
                result = await self._exec_in_executor(hass, self._query_device_history, db_path, request)
            elif query_type == "device_entities":
                result = await self._exec_in_executor(hass, self._query_device_entities, db_path, request)
            elif query_type == "device_last_used":
                result = await self._exec_in_executor(hass, self._query_device_last_used, db_path, request)
            elif query_type == "timeline":
                result = await self._exec_in_executor(hass, self._query_timeline, db_path, request)
            elif query_type == "room_occupancy":
                result = await self._exec_in_executor(hass, self._query_room_occupancy, db_path, request)
            elif query_type == "metrics_query":
                result = await self._exec_in_executor(hass, self._query_metrics_query, db_path, request)
            elif query_type == "metrics_catalog":
                result = await self._exec_in_executor(hass, self._query_metrics_catalog, db_path, request)
            elif query_type == "power_energy_joined":
                result = await self._exec_in_executor(hass, self._query_power_energy_joined, db_path, request)
            elif query_type == "power_energy_multi":
                result = await self._exec_in_executor(hass, self._query_power_energy_multi, db_path, request)
            elif query_type == "device_usage_multi":
                result = await self._exec_in_executor(hass, self._query_device_usage_multi, db_path, request)
            elif query_type == "device_usage_detail":
                result = await self._exec_in_executor(hass, self._query_device_usage_detail, db_path, request)
            elif query_type == "device_usage_total":
                result = await self._exec_in_executor(hass, self._query_device_usage_total, db_path, request)
            elif query_type == "device_usage_history":
                result = await self._exec_in_executor(hass, self._query_device_usage_history, db_path, request)
            elif query_type == "device_usage_avg":
                result = await self._exec_in_executor(hass, self._query_device_usage_avg, db_path, request)
            elif query_type == "device_summary":
                result = await self._exec_in_executor(hass, self._query_device_summary, db_path, request)
            elif query_type == "device_users_list":
                result = await self._exec_in_executor(hass, self._query_device_users_list, db_path, request)
            elif query_type == "device_user_history":
                result = await self._exec_in_executor(hass, self._query_device_user_history, db_path, request)
            elif query_type == "device_user_summary":
                result = await self._exec_in_executor(hass, self._query_device_user_summary, db_path, request)
            elif query_type == "device_on_user_history":
                result = await self._exec_in_executor(hass, self._query_device_on_user_history, db_path, request)
            elif query_type == "device_off_user_history":
                result = await self._exec_in_executor(hass, self._query_device_off_user_history, db_path, request)
            elif query_type == "device_user_by_date":
                result = await self._exec_in_executor(hass, self._query_device_user_by_date, db_path, request)
            elif query_type == "device_user_by_month":
                result = await self._exec_in_executor(hass, self._query_device_user_by_month, db_path, request)
            elif query_type == "device_user_month_dates":
                result = await self._exec_in_executor(hass, self._query_device_user_month_dates, db_path, request)
            elif query_type == "device_data_periods":
                # 设备类：指定/多个/全部实体「有数据」的年 / 年月 / 年月日
                result = await self._exec_in_executor(
                    hass, self._query_device_data_periods, db_path, request)
            elif query_type == "env_data_periods":
                # 环境类：指定/多个/全部类型「有数据」的年 / 年月 / 年月日
                result = await self._exec_in_executor(
                    hass, self._query_env_data_periods, db_path, request)
            elif query_type == "env_history":
                result = await self._exec_in_executor(hass, self._query_env_history, db_path, request)
            elif query_type == "env_latest":
                result = await self._exec_in_executor(hass, self._query_env_latest, db_path, request)
            elif query_type == "attr_history":
                result = await self._exec_in_executor(hass, self._query_attr_history, db_path, request)
            elif query_type == "attr_latest":
                result = await self._exec_in_executor(hass, self._query_attr_latest, db_path, request)
            elif query_type == "attr_daily":
                result = await self._exec_in_executor(hass, self._query_attr_daily, db_path, request)
            elif query_type == "entities":
                result = await self._exec_in_executor(hass, self._query_entities, db_path, request)
            elif query_type == "rooms_daily":
                result = await self._exec_in_executor(hass, self._query_rooms_daily, db_path, request)
            elif query_type == "rooms_multi_metric":
                result = await self._exec_in_executor(hass, self._query_rooms_multi_metric, db_path, request)
            elif query_type == "vacuum_history":
                result = await self._exec_in_executor(hass, self._query_vacuum_history, db_path, request)
            elif query_type == "entity_data_dates":
                result = await self._exec_in_executor(hass, self._query_entity_data_dates, db_path, request)
            elif query_type == "room_data_dates":
                result = await self._exec_in_executor(hass, self._query_room_data_dates, db_path, request)
            elif query_type == "all_rooms_data_dates":
                result = await self._exec_in_executor(hass, self._query_all_rooms_data_dates, db_path, request)
            elif query_type == "aggregate_daily":
                result = await self._exec_in_executor(hass, self._query_aggregate_daily, db_path, request)
            elif query_type == "aggregate_monthly":
                result = await self._exec_in_executor(hass, self._query_aggregate_monthly, db_path, request)
            elif query_type == "aggregate_yearly":
                result = await self._exec_in_executor(hass, self._query_aggregate_yearly, db_path, request)
            elif query_type == "aggregate_room_daily":
                result = await self._exec_in_executor(hass, self._query_aggregate_room_daily, db_path, request)
            elif query_type == "aggregate_room_monthly":
                result = await self._exec_in_executor(hass, self._query_aggregate_room_monthly, db_path, request)
            elif query_type == "aggregate_room_yearly_daily":
                result = await self._exec_in_executor(hass, self._query_aggregate_room_yearly_daily, db_path, request)
            elif query_type == "entity_daily_by_year":
                result = await self._exec_in_executor(
                    hass, self._query_entity_daily_usage, db_path, request, True
                )
            elif query_type == "entity_daily_all":
                result = await self._exec_in_executor(
                    hass, self._query_entity_daily_usage, db_path, request
                )
            elif query_type == "entity_hour_dates":
                result = await self._exec_in_executor(
                    hass, self._query_entity_hour_dates, db_path, request
                )
            elif query_type == "entities_period_agg":
                result = await self._exec_in_executor(
                    hass, self._query_entities_period_agg, db_path, request
                )
            elif query_type == "entities_dates":
                result = await self._exec_in_executor(
                    hass, self._query_entities_dates, db_path, request
                )
            elif query_type == "entities_hours_agg":
                result = await self._exec_in_executor(
                    hass, self._query_entities_hours, db_path, request
                )
            elif query_type == "entities_weekday_hours":
                result = await self._exec_in_executor(
                    hass, self._query_entities_weekday_hours, db_path, request
                )
            elif query_type == "entity_hour_dist":
                result = await self._exec_in_executor(
                    hass, self._query_entity_hour_dist, db_path, request
                )
            elif query_type == "entities_daily_flat":
                result = await self._exec_in_executor(
                    hass, self._query_entities_daily, db_path, request
                )
            elif query_type == "entities_daily_by_day":
                result = await self._exec_in_executor(
                    hass, self._query_entities_daily, db_path, request, True
                )
            elif query_type == "whole_house_usage":
                result = await self._exec_in_executor(hass, self._query_whole_house_usage, db_path, request)
            elif query_type in ("ranking_daily", "ranking_monthly", "ranking_yearly"):
                result = await self._exec_in_executor(hass, self._query_ranking, db_path, request)
            elif query_type == "electricity_standard":
                result = await self._exec_in_executor(hass, self._query_electricity_standard, db_path, request)
                # electricity_standard 直接返回，不走 success/data 包装
                return self.json(result)
            # 电力综合查询：type 用 pwr_ 前缀 —— 刻意避开既有的 power_*（那批属于
            # /power_energy 独立路径，db_viewer 里 isPowerApi 会按前缀截走）
            elif query_type == "pwr_meta":
                result = await self._exec_in_executor(hass, self._query_power_meta, db_path, request)
            elif query_type == "pwr_dashboard":
                result = await self._exec_in_executor(hass, self._query_power_dashboard, db_path, request)
            elif query_type == "pwr_breakdown":
                result = await self._exec_in_executor(hass, self._query_power_breakdown, db_path, request)
            elif query_type == "pwr_reconcile":
                result = await self._exec_in_executor(hass, self._query_power_reconcile, db_path, request)
            elif query_type == "pwr_periods":
                result = await self._exec_in_executor(hass, self._query_power_periods, db_path, request)
            elif query_type == "pwr_calendar":
                result = await self._exec_in_executor(hass, self._query_power_calendar, db_path, request)
            elif query_type == "pwr_query":
                result = await self._exec_in_executor(hass, self._query_power_query, db_path, request)
            elif query_type == "health_history":
                result = await self._exec_in_executor(hass, self._query_health_history, db_path, request)
            elif query_type == "health_latest":
                result = await self._exec_in_executor(hass, self._query_health_latest, db_path, request)
            elif query_type == "xiaoai_history":
                result = await self._exec_in_executor(hass, self._query_xiaoai_history, db_path, request)
            elif query_type in ("printer_years", "printer_month_dates", "printer_total",
                                "printer_monthly_total", "printer_daily_range", "printer_detail"):
                result = await self._exec_in_executor(hass, self._query_printer, db_path, request)
            elif query_type in ("user_actions_daily", "user_actions_range", "user_actions_month_dates",
                                "user_actions_hour_dist", "user_actions_entity_summary", "user_actions_user_summary",
                                "user_actions_entity_last_today"):
                result = await self._exec_in_executor(hass, self._query_user_actions, db_path, request)
            else:
                return self.json(
                    {"success": False, "error": f"未知的 type '{query_type}'"},
                    status_code=400,
                )
            return self.json({"success": True, "data": result})
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("万能查询异常 [%s]", query_type)
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    # ------------------------------------------------------------------ #
    #  辅助：从请求中提取公共参数                                            #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _extract_params(request: web.Request) -> dict:
        """提取并校验公共查询参数。"""
        entity_id = request.query.get("entity_id", "").strip()
        date = request.query.get("date", "").strip()       # YYYY-MM-DD
        month = request.query.get("month", "").strip()     # YYYY-MM
        year = request.query.get("year", "").strip()       # YYYY
        start = request.query.get("start", "").strip()     # YYYY-MM-DD（起始日期，与 end 配合使用）
        end = request.query.get("end", "").strip()         # YYYY-MM-DD（截止日期，与 start 配合使用）
        detail = request.query.get("detail", "").strip().lower() in ("true", "1", "yes")
        metric = request.query.get("metric", "").strip()   # temperature/humidity/pm25/co2/power/sensor
        try:
            limit = int(request.query.get("limit", "0").strip())
        except ValueError:
            limit = 0
        category = request.query.get("category", "").strip()  # device/environment
        room = request.query.get("room", "").strip()          # 房间过滤
        return {
            "entity_id": entity_id, "date": date, "month": month,
            "year": year, "start": start, "end": end,
            "detail": detail, "metric": metric,
            "limit": limit, "category": category, "room": room,
        }

    # ------------------------------------------------------------------ #
    #  辅助：根据 room 查找 entity_id 列表                                 #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _get_entity_ids_by_room(conn: sqlite3.Connection, room: str) -> list[str]:
        """从 entity_configs 表中获取指定房间的所有 entity_id。"""
        cursor = conn.execute(
            f"SELECT entity_id FROM {TABLE_ENTITY_CONFIGS} WHERE room = ? AND enabled = 1",
            (room,),
        )
        return [row[0] for row in cursor.fetchall()]

    # ------------------------------------------------------------------ #
    #  device_history：按时间粒度智能返回 + 内嵌汇总                        #
    # ------------------------------------------------------------------ #
    def _parse_records_state_attr(self, records: list[dict]) -> None:
        """将 records 中 state_attr 字符串原地解析为 JSON 数组。"""
        for r in records:
            sa = r.get("state_attr")
            if sa:
                try:
                    r["state_attr"] = json.loads(sa)
                except (json.JSONDecodeError, TypeError):
                    r["state_attr"] = []
            else:
                r["state_attr"] = []


    # ------------------------------------------------------------------ #
    #  device_entities：device_history 表实体去重清单                        #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  device_last_used：近期使用设备（每实体最新使用情况，device_history）    #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  metrics_query：通用指标查询（按 metrics_catalog 中的指标定义执行）    #
    # ------------------------------------------------------------------ #


    # ------------------------------------------------------------------ #
    #  timeline：统一事件流（多来源合并，按天/日期/时间段，不分页）              #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  room_occupancy：房间占用排行（严谨区间并集）+ 门户事件                   #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  device_usage_detail / total / history / avg：设备类多实体扩展接口      #
    # ------------------------------------------------------------------ #






    # ------------------------------------------------------------------ #
    #  device_usage_multi：设备用时/用电 多实体 × 多维度（年/月/日）聚合      #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  power_energy_multi：用电量多实体 × 多维度（年/月/日）聚合             #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  power_energy_joined：用电计量 ↔ 电表配置 关联查询                     #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  device_summary：纯汇总（不返回记录）                                  #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  设备历史 - 用户维度查询                                              #
    #  说明：基于 device_history 表新增的 on_user / off_user / on_snapshot /
    #        off_snapshot 字段，提供"按用户 / 按开启 / 按关闭"维度的查询。
    #        仅新增，不影响已有 device_history / device_summary 逻辑。        #
    # ------------------------------------------------------------------ #






    # ------------------------------------------------------------------ #
    #  device_user_by_date：指定实体指定日期的用户操作记录                    #
    #  查询 device_history 中指定实体或房间、指定日期（on_time 前缀匹配）且      #
    #  on_user 或 off_user 非空（或匹配指定用户）的记录，返回 JSON。            #
    #  参数：entity_id 或 room（至少一个）、date（YYYY-MM-DD，必填）、           #
    #       user_name（可选）、limit                                            #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  device_user_by_month：指定实体指定月份的用户操作记录                    #
    #  查询 device_history 中指定实体或房间、指定月份（on_time 前缀匹配 YYYY-MM） #
    #  on_user 或 off_user 非空（或匹配指定用户）的记录，返回 JSON。            #
    #  参数：entity_id 或 room（至少一个）、month（YYYY-MM，必填）、             #
    #       user_name（可选）、limit                                            #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  device_user_month_dates：指定实体指定月份有用户操作的日期列表            #
    #  查询 device_history 中指定实体、指定月份（on_time 前缀匹配 YYYY-MM）且    #
    #  on_user 或 off_user 非空的记录，按日期去重，返回该月内有用户操作的日期。    #
    #  参数：entity_id（必填）、month（YYYY-MM，必填）、user_name（可选）       #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  env_history：环境历史 + 元数据                                       #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  env_latest：环境最新一条记录                                         #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  entities：已配置实体列表                                              #
    # ------------------------------------------------------------------ #
    def _query_entities(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        category = params["category"]
        room = params["room"]

        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            sql = (
                f"SELECT entity_id, enabled, category, metric_type, collect_interval, "
                f"  power_entity, friendly_name, room, created_at, updated_at "
                f"FROM {TABLE_ENTITY_CONFIGS}"
            )
            sql_params: list = []
            conditions = []
            if category:
                conditions.append("category = ?")
                sql_params.append(category)
            if room:
                conditions.append("room = ?")
                sql_params.append(room)
            if conditions:
                sql += " WHERE " + " AND ".join(conditions)
            sql += " ORDER BY entity_id"

            cursor = conn.execute(sql, sql_params)
            rows = [dict(row) for row in cursor.fetchall()]
            return {"entities": rows}
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    #  数据可用性：有数据的 年 / 年月 / 年月日                               #
    #    设备类 device_data_periods：按 entity_id（可用逗号指定多个 / 留空=全部）
    #    环境类 env_data_periods   ：按 metric（可用逗号指定多个 / 留空=全部类型）
    #  两者共用同一实现，只是数据源不同。                                    #
    # ------------------------------------------------------------------ #
    # 各表候选时间列（按优先级），与既有的 date_field 自动检测口径一致
    _PERIOD_FIELDS = ("on_time", "datetime", "time", "date")

    @staticmethod
    def _sqlite_table_exists(conn: sqlite3.Connection, table: str) -> bool:
        return bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
        )

    def _period_field(self, conn: sqlite3.Connection, table: str) -> str:
        """挑出该表用于日期切分的列；找不到返回空串。

        设备类历史用 `on_time`，环境/属性类用 `datetime` —— 与
        `entity_data_dates` 的自动检测保持一致。
        """
        try:
            cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
        except sqlite3.OperationalError:
            return ""
        for name in self._PERIOD_FIELDS:
            if name in cols:
                return name
        return ""

    def _query_data_periods(
        self, db_path: str, request: web.Request, kind: str = "device"
    ) -> dict:
        """返回「有数据的 年 / 年月 / 年月日」清单。

        公共参数：

        - `level`：`year`（默认）/ `month` / `day` —— 决定切分粒度
        - `year`：`level=month` 时可选，只看该年
        - `month`：`level=day` 时可选，只看该月

        按 kind 区分的参数：

        - `kind="device"`（type=device_data_periods）：`entity_id` 可逗号指定多个，
          留空 = **全部实体**；数据源 `device_history`
        - `kind="env"`（type=env_data_periods）：`metric` 可逗号指定多个，
          留空 = **全部类型**（VALID_METRICS）；数据源 `env_<metric>` 各表，结果**跨表合并**

        返回体按 level 给出 `years` / `months` / `dates`，每项含 `value` 与 `count`
        （该桶内的数据条数），另附 `total`（总条数）与 `bucket_count`（桶个数）。
        """
        params = self._extract_params(request)
        level = (request.query.get("level") or "year").strip().lower()
        if level not in ("year", "month", "day"):
            level = "year"
        year = params["year"]
        month = params["month"]

        # ── 数据源：目标表清单 + 附加过滤 ──
        if kind == "env":
            raw_metric = params["metric"]
            metrics = [m.strip() for m in raw_metric.split(",") if m.strip()]
            if not metrics:
                metrics = list(VALID_METRICS)          # 留空 = 全部类型
            invalid = [m for m in metrics if m not in VALID_METRICS]
            if invalid:
                raise ValueError(
                    f"无效的 metric: {', '.join(invalid)}，可选: {', '.join(VALID_METRICS)}"
                )
            targets = [(m, get_env_table_name(m)) for m in metrics]
        else:
            targets = [("", TABLE_DEVICE_HISTORY)]

        raw_eid = params["entity_id"]
        entity_ids = [e.strip() for e in raw_eid.split(",") if e.strip()]

        cut = {"year": 4, "month": 7, "day": 10}[level]
        buckets: Dict[str, int] = {}
        used_tables: list[str] = []
        skipped_tables: list[str] = []

        conn = _connect_ro(db_path, timeout=30)
        try:
            for _label, table in targets:
                if not self._sqlite_table_exists(conn, table):
                    skipped_tables.append(table)
                    continue
                field = self._period_field(conn, table)
                if not field:
                    skipped_tables.append(table)
                    continue

                conditions = [f"{field} IS NOT NULL", f"TRIM(CAST({field} AS TEXT)) <> ''"]
                args: list = []
                if entity_ids:
                    conditions.append(
                        "entity_id IN (" + ",".join("?" for _ in entity_ids) + ")"
                    )
                    args.extend(entity_ids)
                # year 只在「按年收窄」时有意义；level=month/day 都可叠加
                if year and level in ("month", "day"):
                    conditions.append(f"{field} LIKE ?")
                    args.append(f"{year}-%")
                if month and level == "day":
                    conditions.append(f"{field} LIKE ?")
                    args.append(f"{month}-%")

                sql = (
                    f'SELECT substr(CAST({field} AS TEXT), 1, {cut}) AS bucket, '
                    f"COUNT(*) AS n FROM \"{table}\" "
                    f"WHERE {' AND '.join(conditions)} "
                    f"GROUP BY bucket ORDER BY bucket"
                )
                try:
                    rows = conn.execute(sql, args).fetchall()
                except sqlite3.OperationalError:
                    skipped_tables.append(table)
                    continue
                for bucket, n in rows:
                    key = str(bucket or "")
                    if key:
                        buckets[key] = buckets.get(key, 0) + int(n or 0)
                used_tables.append(table)
        finally:
            conn.close()

        items = [{"value": k, "count": v} for k, v in sorted(buckets.items())]
        out: dict = {
            "level": level,
            "kind": kind,
            "entity_ids": entity_ids,
            "tables": used_tables,
            "total": sum(buckets.values()),
            "bucket_count": len(items),
        }
        if skipped_tables:
            out["skipped_tables"] = skipped_tables
        if kind == "env":
            out["metrics"] = metrics
        if level == "year":
            out["years"] = items
        elif level == "month":
            out["year"] = year
            out["months"] = items
        else:
            out["month"] = month
            out["dates"] = items
        return out



    # ------------------------------------------------------------------ #
    #  entity_data_dates：查询指定实体某月哪些日期有数据                       #
    # ------------------------------------------------------------------ #
    def _query_entity_data_dates(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        month = params["month"]

        if not entity_id:
            raise ValueError("entity_data_dates 需要 entity_id 参数")
        if not month:
            raise ValueError("entity_data_dates 需要 month 参数（格式：YYYY-MM）")

        # 校验 month 格式
        import re
        if not re.match(r"^\d{4}-\d{2}$", month):
            raise ValueError("month 参数格式错误，应为 YYYY-MM")

        date_field = request.query.get("date_field", "").strip()

        conn = _connect_ro(db_path, timeout=30)
        try:
            # 如果未指定 date_field，则自动检测
            if not date_field:
                # 从 entity_configs 获取实体的 category
                cursor = conn.execute(
                    f"SELECT category, metric_type, attr_type FROM {TABLE_ENTITY_CONFIGS} WHERE entity_id = ?",
                    (entity_id,),
                )
                row = cursor.fetchone()
                if not row:
                    raise ValueError(f"未找到实体 {entity_id} 的配置")

                category = row[0]
                metric_type = row[1]
                attr_type = row[2]

                if category == CATEGORY_DEVICE:
                    date_field = "on_time"
                elif category == CATEGORY_ENVIRONMENT:
                    date_field = "datetime"
                elif category == CATEGORY_ATTRIBUTE:
                    date_field = "datetime"
                elif category == CATEGORY_VACUUM:
                    date_field = "datetime"
                else:
                    date_field = "datetime"

            pattern = f"{month}-%"

            # 确定要查询的表
            tables_to_query = []

            if date_field == "on_time":
                # 查 device_history 表
                tables_to_query.append((TABLE_DEVICE_HISTORY, "on_time"))
            elif date_field == "datetime":
                # 需要确定具体的环境/属性表
                cursor = conn.execute(
                    f"SELECT category, metric_type, attr_type FROM {TABLE_ENTITY_CONFIGS} WHERE entity_id = ?",
                    (entity_id,),
                )
                row = cursor.fetchone()
                if row:
                    category = row[0]
                    metric_type = row[1]
                    attr_type = row[2]
                    if category == CATEGORY_ENVIRONMENT and metric_type:
                        tables_to_query.append((get_env_table_name(metric_type), "datetime"))
                    elif category == CATEGORY_ATTRIBUTE and attr_type:
                        tables_to_query.append((get_attr_table_name(attr_type), "datetime"))
                    else:
                        # 尝试所有环境表和属性表
                        for metric in VALID_METRICS:
                            tables_to_query.append((get_env_table_name(metric), "datetime"))
                        # 也尝试常见的属性表
                        cursor2 = conn.execute(
                            f"SELECT type_name FROM {TABLE_ATTR_TYPE_DEFS}"
                        )
                        for arow in cursor2.fetchall():
                            tables_to_query.append((get_attr_table_name(arow[0]), "datetime"))
                else:
                    # 未找到配置，尝试所有表
                    tables_to_query.append((TABLE_DEVICE_HISTORY, "on_time"))
                    for metric in VALID_METRICS:
                        tables_to_query.append((get_env_table_name(metric), "datetime"))
                    cursor2 = conn.execute(
                        f"SELECT type_name FROM {TABLE_ATTR_TYPE_DEFS}"
                    )
                    for arow in cursor2.fetchall():
                        tables_to_query.append((get_attr_table_name(arow[0]), "datetime"))
            else:
                # 用户指定了自定义 date_field，查询所有可能的表
                tables_to_query.append((TABLE_DEVICE_HISTORY, date_field))
                for metric in VALID_METRICS:
                    tables_to_query.append((get_env_table_name(metric), date_field))
                cursor2 = conn.execute(
                    f"SELECT type_name FROM {TABLE_ATTR_TYPE_DEFS}"
                )
                for arow in cursor2.fetchall():
                    tables_to_query.append((get_attr_table_name(arow[0]), date_field))

            all_dates = set()
            for tbl, dfield in tables_to_query:
                # 检查表是否存在
                try:
                    conn.execute(f"SELECT 1 FROM {tbl} LIMIT 1")
                except Exception:
                    continue
                # 检查字段是否存在
                try:
                    col_info = conn.execute(f"PRAGMA table_info({tbl})").fetchall()
                    col_names = [c[1] for c in col_info]
                    if dfield not in col_names:
                        continue
                except Exception:
                    continue

                cursor = conn.execute(
                    f"SELECT DISTINCT SUBSTR({dfield}, 1, 10) AS date "
                    f"FROM {tbl} "
                    f"WHERE entity_id = ? AND {dfield} LIKE ? "
                    f"ORDER BY date",
                    (entity_id, pattern),
                )
                for row in cursor.fetchall():
                    if row[0]:
                        all_dates.add(row[0])

            dates = sorted(all_dates)
            return {"dates": dates, "count": len(dates), "month": month, "entity_id": entity_id, "date_field": date_field}
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    #  room_data_dates：查询指定房间某月哪些日期有数据                          #
    # ------------------------------------------------------------------ #
    def _query_room_data_dates(self, db_path: str, request: web.Request) -> dict:
        """返回指定房间在指定月份内指定类别的哪些日期有数据。

        参数：
          - room:       房间名（必填）
          - month:      YYYY-MM（必填）
          - category:   必填，逗号分隔，可多选 device/environment/attribute
          - date_field: 可选，自定义日期字段；不填则按表自动检测（设备用 on_time，其余用 datetime）
        """
        params = self._extract_params(request)
        room = params["room"]
        month = params["month"]

        if not room:
            raise ValueError("room_data_dates 需要 room 参数")
        if not month:
            raise ValueError("room_data_dates 需要 month 参数（格式：YYYY-MM）")

        import re
        if not re.match(r"^\d{4}-\d{2}$", month):
            raise ValueError("month 参数格式错误，应为 YYYY-MM")

        category_raw = params["category"].lower() if params["category"] else ""
        date_field = request.query.get("date_field", "").strip()

        categories = [c.strip() for c in category_raw.split(",") if c.strip()]
        if not categories:
            raise ValueError("room_data_dates 需要 category 参数（device/environment/attribute，可多选，逗号分隔）")
        invalid = [c for c in categories if c not in ("device", "environment", "attribute")]
        if invalid:
            raise ValueError(f"category 参数无效: {', '.join(invalid)}，可选: device, environment, attribute")

        pattern = f"{month}-%"

        conn = _connect_ro(db_path, timeout=30)
        try:
            # 按类别收集 (表名, 日期字段) 列表
            tables_to_query: list[tuple[str, str]] = []

            for category in categories:
                if category == "device":
                    dfield = date_field or "on_time"
                    tables_to_query.append((TABLE_DEVICE_HISTORY, dfield))
                elif category == "environment":
                    dfield = date_field or "datetime"
                    for metric in VALID_METRICS:
                        tables_to_query.append((get_env_table_name(metric), dfield))
                elif category == "attribute":
                    dfield = date_field or "datetime"
                    cursor = conn.execute(f"SELECT type_name FROM {TABLE_ATTR_TYPE_DEFS}")
                    for arow in cursor.fetchall():
                        tables_to_query.append((get_attr_table_name(arow[0]), dfield))

            all_dates: set = set()

            for tbl, dfield in tables_to_query:
                # 检查表是否存在
                try:
                    conn.execute(f"SELECT 1 FROM {tbl} LIMIT 1")
                except Exception:
                    continue
                # 检查 room / 日期字段是否存在
                try:
                    col_info = conn.execute(f"PRAGMA table_info({tbl})").fetchall()
                    col_names = [c[1] for c in col_info]
                    if dfield not in col_names or "room" not in col_names:
                        continue
                except Exception:
                    continue

                try:
                    cursor = conn.execute(
                        f"SELECT DISTINCT SUBSTR({dfield}, 1, 10) AS date "
                        f"FROM {tbl} "
                        f"WHERE room = ? AND {dfield} LIKE ?",
                        (room, pattern),
                    )
                    for row in cursor.fetchall():
                        if row[0]:
                            all_dates.add(row[0])
                except sqlite3.OperationalError as exc:
                    _LOGGER.warning("[room_data_dates] 查询 %s 失败: %s", tbl, exc)

            dates = sorted(all_dates)
            return {
                "dates": dates,
                "count": len(dates),
                "month": month,
                "room": room,
                "categories": categories,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    #  all_rooms_data_dates：全屋指定月哪些日期有数据（不按房间过滤）          #
    # ------------------------------------------------------------------ #
    def _query_all_rooms_data_dates(self, db_path: str, request: web.Request) -> dict:
        """返回全屋（所有房间）在指定月份内指定类别的哪些日期有数据。

        参数：
          - month:      YYYY-MM（必填）
          - category:   必填，逗号分隔，可多选 device/environment/attribute
          - date_field: 可选，自定义日期字段；不填则按表自动检测（设备用 on_time，其余用 datetime）
        """
        params = self._extract_params(request)
        month = params["month"]

        if not month:
            raise ValueError("all_rooms_data_dates 需要 month 参数（格式：YYYY-MM）")

        import re
        if not re.match(r"^\d{4}-\d{2}$", month):
            raise ValueError("month 参数格式错误，应为 YYYY-MM")

        category_raw = params["category"].lower() if params["category"] else ""
        date_field = request.query.get("date_field", "").strip()

        categories = [c.strip() for c in category_raw.split(",") if c.strip()]
        if not categories:
            raise ValueError("all_rooms_data_dates 需要 category 参数（device/environment/attribute，可多选，逗号分隔）")
        invalid = [c for c in categories if c not in ("device", "environment", "attribute")]
        if invalid:
            raise ValueError(f"category 参数无效: {', '.join(invalid)}，可选: device, environment, attribute")

        pattern = f"{month}-%"

        conn = _connect_ro(db_path, timeout=30)
        try:
            # 按类别收集 (表名, 日期字段) 列表
            tables_to_query: list[tuple[str, str]] = []

            for category in categories:
                if category == "device":
                    dfield = date_field or "on_time"
                    tables_to_query.append((TABLE_DEVICE_HISTORY, dfield))
                elif category == "environment":
                    dfield = date_field or "datetime"
                    for metric in VALID_METRICS:
                        tables_to_query.append((get_env_table_name(metric), dfield))
                elif category == "attribute":
                    dfield = date_field or "datetime"
                    cursor = conn.execute(f"SELECT type_name FROM {TABLE_ATTR_TYPE_DEFS}")
                    for arow in cursor.fetchall():
                        tables_to_query.append((get_attr_table_name(arow[0]), dfield))

            all_dates: set = set()

            for tbl, dfield in tables_to_query:
                # 检查表是否存在
                try:
                    conn.execute(f"SELECT 1 FROM {tbl} LIMIT 1")
                except Exception:
                    continue
                # 检查日期字段是否存在（全屋模式不要求 room 列）
                try:
                    col_info = conn.execute(f"PRAGMA table_info({tbl})").fetchall()
                    col_names = [c[1] for c in col_info]
                    if dfield not in col_names:
                        continue
                except Exception:
                    continue

                try:
                    cursor = conn.execute(
                        f"SELECT DISTINCT SUBSTR({dfield}, 1, 10) AS date "
                        f"FROM {tbl} "
                        f"WHERE {dfield} LIKE ?",
                        (pattern,),
                    )
                    for row in cursor.fetchall():
                        if row[0]:
                            all_dates.add(row[0])
                except sqlite3.OperationalError as exc:
                    _LOGGER.warning("[all_rooms_data_dates] 查询 %s 失败: %s", tbl, exc)

            dates = sorted(all_dates)
            return {
                "dates": dates,
                "count": len(dates),
                "month": month,
                "categories": categories,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    #  aggregate_daily：指定实体指定月的每日数据汇总                            #
    # ------------------------------------------------------------------ #
    def _query_aggregate_daily(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        month = params["month"]

        if not entity_id:
            raise ValueError("aggregate_daily 需要 entity_id 参数")
        if not month:
            raise ValueError("aggregate_daily 需要 month 参数（格式：YYYY-MM）")

        import re
        if not re.match(r"^\d{4}-\d{2}$", month):
            raise ValueError("month 参数格式错误，应为 YYYY-MM")

        date_field = request.query.get("date_field", "").strip()

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            # 自动检测 date_field
            if not date_field:
                cursor = conn.execute(
                    f"SELECT category, metric_type, attr_type FROM {TABLE_ENTITY_CONFIGS} WHERE entity_id = ?",
                    (entity_id,),
                )
                row = cursor.fetchone()
                if not row:
                    raise ValueError(f"未找到实体 {entity_id} 的配置")
                category = row[0]
                if category == CATEGORY_DEVICE:
                    date_field = "on_time"
                elif category == CATEGORY_VACUUM:
                    date_field = "datetime"
                else:
                    date_field = "datetime"

            # 确定要查询的表
            table_name, actual_date_field = self._resolve_aggregate_table(conn, entity_id, date_field)
            if not table_name:
                raise ValueError(f"未找到实体 {entity_id} 对应的数据表")

            # 检查表是否包含 duration/energy_consumed 字段
            col_names = self._get_table_columns(conn, table_name)
            has_duration = "duration" in col_names
            has_energy = "energy_consumed" in col_names

            if not has_duration and not has_energy:
                return {
                    "entity_id": entity_id,
                    "month": month,
                    "date_field": actual_date_field,
                    "daily_summaries": [],
                    "warning": f"表 {table_name} 不包含 duration/energy_consumed 字段，无法聚合",
                }

            pattern = f"{month}-%"
            sum_parts = [f"COUNT(*) AS on_count"]
            if has_energy:
                sum_parts.append(f"COALESCE(SUM(CASE WHEN energy_consumed IS NOT NULL THEN energy_consumed ELSE 0 END), 0) AS total_energy")
            if has_duration:
                sum_parts.append(f"COALESCE(SUM(CASE WHEN duration IS NOT NULL THEN duration ELSE 0 END), 0) AS total_duration")

            cursor = conn.execute(
                f"SELECT SUBSTR({actual_date_field}, 1, 10) AS date, "
                f"  {', '.join(sum_parts)}, "
                f"  MAX(CASE WHEN off_time IS NULL OR off_time = '' THEN 1 ELSE 0 END) AS is_running "
                f"FROM {table_name} "
                f"WHERE entity_id = ? AND {actual_date_field} LIKE ? "
                f"GROUP BY SUBSTR({actual_date_field}, 1, 10) "
                f"ORDER BY date",
                (entity_id, pattern),
            )

            has_off_time_col = "off_time" in col_names
            daily_summaries = []
            for row in cursor.fetchall():
                item = {"date": row["date"], "on_count": row["on_count"]}
                if has_energy:
                    item["total_energy"] = round(row["total_energy"], 2)
                if has_duration:
                    item["total_duration"] = round(row["total_duration"], 0)
                # 有 off_time 列时，标记该日是否有正在运行的记录
                if has_off_time_col:
                    item["is_running"] = row["is_running"] == 1
                daily_summaries.append(item)

            return {
                "entity_id": entity_id,
                "month": month,
                "date_field": actual_date_field,
                "daily_summaries": daily_summaries,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    #  aggregate_monthly：指定实体指定年的每月数据汇总                          #
    # ------------------------------------------------------------------ #
    def _query_aggregate_monthly(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        year = params["year"]

        if not entity_id:
            raise ValueError("aggregate_monthly 需要 entity_id 参数")
        if not year:
            raise ValueError("aggregate_monthly 需要 year 参数（格式：YYYY）")

        import re
        if not re.match(r"^\d{4}$", year):
            raise ValueError("year 参数格式错误，应为 YYYY")

        date_field = request.query.get("date_field", "").strip()

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            # 自动检测 date_field
            if not date_field:
                cursor = conn.execute(
                    f"SELECT category, metric_type, attr_type FROM {TABLE_ENTITY_CONFIGS} WHERE entity_id = ?",
                    (entity_id,),
                )
                row = cursor.fetchone()
                if not row:
                    raise ValueError(f"未找到实体 {entity_id} 的配置")
                category = row[0]
                if category == CATEGORY_DEVICE:
                    date_field = "on_time"
                elif category == CATEGORY_VACUUM:
                    date_field = "datetime"
                else:
                    date_field = "datetime"

            # 确定要查询的表
            table_name, actual_date_field = self._resolve_aggregate_table(conn, entity_id, date_field)
            if not table_name:
                raise ValueError(f"未找到实体 {entity_id} 对应的数据表")

            # 检查表是否包含 duration/energy_consumed 字段
            col_names = self._get_table_columns(conn, table_name)
            has_duration = "duration" in col_names
            has_energy = "energy_consumed" in col_names

            if not has_duration and not has_energy:
                return {
                    "entity_id": entity_id,
                    "year": year,
                    "date_field": actual_date_field,
                    "monthly_summaries": [],
                    "warning": f"表 {table_name} 不包含 duration/energy_consumed 字段，无法聚合",
                }

            pattern = f"{year}-%"
            sum_parts = [f"COUNT(*) AS on_count"]
            if has_energy:
                sum_parts.append(f"COALESCE(SUM(CASE WHEN energy_consumed IS NOT NULL THEN energy_consumed ELSE 0 END), 0) AS total_energy")
            if has_duration:
                sum_parts.append(f"COALESCE(SUM(CASE WHEN duration IS NOT NULL THEN duration ELSE 0 END), 0) AS total_duration")

            cursor = conn.execute(
                f"SELECT SUBSTR({actual_date_field}, 1, 7) AS month, "
                f"  {', '.join(sum_parts)} "
                f"FROM {table_name} "
                f"WHERE entity_id = ? AND {actual_date_field} LIKE ? "
                f"GROUP BY SUBSTR({actual_date_field}, 1, 7) "
                f"ORDER BY month",
                (entity_id, pattern),
            )
            monthly_summaries = []
            for row in cursor.fetchall():
                item = {"month": row["month"], "on_count": row["on_count"]}
                if has_energy:
                    item["total_energy"] = round(row["total_energy"], 2)
                if has_duration:
                    item["total_duration"] = round(row["total_duration"], 0)
                monthly_summaries.append(item)

            return {
                "entity_id": entity_id,
                "year": year,
                "date_field": actual_date_field,
                "monthly_summaries": monthly_summaries,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    #  aggregate_yearly：指定实体所有年的年度数据汇总                           #
    # ------------------------------------------------------------------ #
    def _query_aggregate_yearly(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]

        if not entity_id:
            raise ValueError("aggregate_yearly 需要 entity_id 参数")

        date_field = request.query.get("date_field", "").strip()

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            # 自动检测 date_field
            if not date_field:
                cursor = conn.execute(
                    f"SELECT category, metric_type, attr_type FROM {TABLE_ENTITY_CONFIGS} WHERE entity_id = ?",
                    (entity_id,),
                )
                row = cursor.fetchone()
                if not row:
                    raise ValueError(f"未找到实体 {entity_id} 的配置")
                category = row[0]
                if category == CATEGORY_DEVICE:
                    date_field = "on_time"
                elif category == CATEGORY_VACUUM:
                    date_field = "datetime"
                else:
                    date_field = "datetime"

            # 确定要查询的表
            table_name, actual_date_field = self._resolve_aggregate_table(conn, entity_id, date_field)
            if not table_name:
                raise ValueError(f"未找到实体 {entity_id} 对应的数据表")

            # 检查表是否包含 duration/energy_consumed 字段
            col_names = self._get_table_columns(conn, table_name)
            has_duration = "duration" in col_names
            has_energy = "energy_consumed" in col_names

            if not has_duration and not has_energy:
                return {
                    "entity_id": entity_id,
                    "date_field": actual_date_field,
                    "yearly_summaries": [],
                    "warning": f"表 {table_name} 不包含 duration/energy_consumed 字段，无法聚合",
                }

            sum_parts = [f"COUNT(*) AS on_count"]
            if has_energy:
                sum_parts.append(f"COALESCE(SUM(CASE WHEN energy_consumed IS NOT NULL THEN energy_consumed ELSE 0 END), 0) AS total_energy")
            if has_duration:
                sum_parts.append(f"COALESCE(SUM(CASE WHEN duration IS NOT NULL THEN duration ELSE 0 END), 0) AS total_duration")

            cursor = conn.execute(
                f"SELECT SUBSTR({actual_date_field}, 1, 4) AS year, "
                f"  {', '.join(sum_parts)} "
                f"FROM {table_name} "
                f"WHERE entity_id = ? "
                f"GROUP BY SUBSTR({actual_date_field}, 1, 4) "
                f"ORDER BY year",
                (entity_id,),
            )
            yearly_summaries = []
            for row in cursor.fetchall():
                item = {"year": row["year"], "on_count": row["on_count"]}
                if has_energy:
                    item["total_energy"] = round(row["total_energy"], 2)
                if has_duration:
                    item["total_duration"] = round(row["total_duration"], 0)
                yearly_summaries.append(item)

            return {
                "entity_id": entity_id,
                "date_field": actual_date_field,
                "yearly_summaries": yearly_summaries,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    #  ranking_daily/monthly/yearly：按实体ID汇总排行                         #
    # ------------------------------------------------------------------ #
    def _query_ranking(self, db_path: str, request: web.Request) -> dict:
        """排行榜查询：按 entity_id 汇总 duration / energy_consumed，降序排列。"""
        query_type = request.query.get("type", "").strip().lower()
        limit = int(request.query.get("limit", "0").strip()) or 50

        # 根据排行榜类型解析时间参数
        if query_type == "ranking_daily":
            date = request.query.get("date", "").strip()
            if not date:
                raise ValueError("ranking_daily 必须指定 date 参数（YYYY-MM-DD）")
            pattern = f"{date}%"
            period_label = date
        elif query_type == "ranking_monthly":
            month = request.query.get("month", "").strip()
            if not month:
                raise ValueError("ranking_monthly 必须指定 month 参数（YYYY-MM）")
            pattern = f"{month}-%"
            period_label = month
        elif query_type == "ranking_yearly":
            year = request.query.get("year", "").strip()
            if not year:
                raise ValueError("ranking_yearly 必须指定 year 参数（YYYY）")
            pattern = f"{year}-%"
            period_label = year
        else:
            raise ValueError(f"未知的排行榜类型: {query_type}")

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            cursor = conn.execute(
                f"SELECT entity_id, "
                f"  MAX(name) AS name, "
                f"  MAX(room) AS room, "
                f"  COUNT(*) AS on_count, "
                f"  COALESCE(SUM(duration), 0) AS total_duration, "
                f"  COALESCE(SUM(energy_consumed), 0) AS total_energy "
                f"FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE on_time LIKE ? "
                f"  AND off_time != '' AND off_time IS NOT NULL "
                f"GROUP BY entity_id "
                f"ORDER BY total_duration DESC "
                f"LIMIT ?",
                (pattern, limit),
            )
            rankings = []
            for rank, row in enumerate(cursor.fetchall(), start=1):
                rankings.append({
                    "rank": rank,
                    "entity_id": row["entity_id"],
                    "name": row["name"],
                    "room": row["room"],
                    "on_count": row["on_count"],
                    "total_duration": round(row["total_duration"], 2),
                    "total_energy": round(row["total_energy"], 4),
                })

            return {
                "type": query_type,
                "period": period_label,
                "count": len(rankings),
                "rankings": rankings,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    #  多实体接口：汇聚(entities_period_agg) / 日期(entities_dates) / 时段  #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _parse_multi_entities(request) -> list | None:
        raw = (request.query.get("entities", "") or "").strip()
        if not raw:
            raw = (request.query.get("entity_id", "") or "").strip()
        if not raw:
            return None
        parts = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
        return parts or None

    def _query_entities_period_agg(self, db_path, request) -> dict:
        """多实体按日/月/年汇聚，可选时间段，两种返回结构。

        参数：
          entities(逗号分隔，空=全部) bucket=day|month|year
          view=entity|date（entity=实体→日期默认；date=日期→实体，实体含 running 标记）
          start/end/date/month/year（时间范围）
        """
        return compute_entities_period_agg_sync(
            db_path, self._parse_multi_entities(request),
            bucket=(request.query.get("bucket", "day") or "").strip(),
            view=(request.query.get("view", "entity") or "").strip(),
            start=(request.query.get("start", "") or "").strip(),
            end=(request.query.get("end", "") or "").strip(),
            date=(request.query.get("date", "") or "").strip(),
            month=(request.query.get("month", "") or "").strip(),
            year=(request.query.get("year", "") or "").strip(),
        )

    def _query_entities_dates(self, db_path, request) -> dict:
        """多实体：返回哪些日期有数据。

        分组方式 group：
          all(默认,兼容0) 合并日期列表 + 每实体 dates
          entity(兼容1)   按实体分组
          count           按"当天有数据的实体数"分组（count_groups + date_counts）
          both            按日期数量 + 实体（count_groups 内每组含 details/entities）
          simple          极简 [{date, count}] 扁平数组（date 倒序）
        """
        data = compute_entities_dates_sync(
            db_path, self._parse_multi_entities(request),
            start=(request.query.get("start", "") or "").strip(),
            end=(request.query.get("end", "") or "").strip(),
            date=(request.query.get("date", "") or "").strip(),
            month=(request.query.get("month", "") or "").strip(),
            year=(request.query.get("year", "") or "").strip(),
            group=(request.query.get("group", "") or "all").strip(),
        )
        g = data.get("group", "all")
        if g == "simple":
            return {k: data[k] for k in
                    ("entity_ids", "range", "group", "date_count", "list") if k in data}
        keys = ["entity_ids", "range", "group"]
        if g in ("all", "entity"):
            keys += ["all_count", "all_dates", "entities"]
        else:
            keys += ["date_counts", "count_groups"]
            if g == "both":
                keys += ["entities"]
        return {k: data[k] for k in keys if k in data}

    def _query_entities_hours(self, db_path, request) -> dict:
        """多实体时段分布：group=1 按实体分组；否则只返回全部合并(merged)。"""
        data = compute_entities_hours_sync(
            db_path, self._parse_multi_entities(request),
            start=(request.query.get("start", "") or "").strip(),
            end=(request.query.get("end", "") or "").strip(),
            date=(request.query.get("date", "") or "").strip(),
            month=(request.query.get("month", "") or "").strip(),
            year=(request.query.get("year", "") or "").strip(),
        )
        grouped = (request.query.get("group", "") or "").strip() == "1"
        if grouped:
            return {k: data[k] for k in ("entity_ids", "range", "merged", "entities")}
        return {k: data[k] for k in ("entity_ids", "range", "merged")}

    def _query_entities_weekday_hours(self, db_path, request) -> dict:
        """多实体 × 时间段 ×「分组维度 × 24 小时」聚合使用情况。

        参数：
          entities(逗号,空=全部) start/end（可选）
          dim=week|month|day（默认 week=星期几；month=月份1-12；day=几号1-31）
          group=0 合并 / 1 每维度格另含按实体分组 devices[]
        dim=week 返回兼容旧结构（weekdays 键）；month/day 返回 cells 键。
        """
        dim = (request.query.get("dim", "week") or "").strip() or "week"
        if dim == "week":
            return compute_entities_weekday_hours_sync(
                db_path, self._parse_multi_entities(request),
                start=(request.query.get("start", "") or "").strip(),
                end=(request.query.get("end", "") or "").strip(),
                date=(request.query.get("date", "") or "").strip(),
                month=(request.query.get("month", "") or "").strip(),
                year=(request.query.get("year", "") or "").strip(),
                group=1 if (request.query.get("group", "") or "").strip() == "1" else 0,
            )
        return compute_entities_grid_hours_sync(
            db_path, self._parse_multi_entities(request),
            dim=dim,
            start=(request.query.get("start", "") or "").strip(),
            end=(request.query.get("end", "") or "").strip(),
            date=(request.query.get("date", "") or "").strip(),
            month=(request.query.get("month", "") or "").strip(),
            year=(request.query.get("year", "") or "").strip(),
            group=1 if (request.query.get("group", "") or "").strip() == "1" else 0,
        )

    # ------------------------------------------------------------------ #
    #  whole_house_usage：全屋用电/用时（三级：总计→房间→设备）               #
    # ------------------------------------------------------------------ #
    def _query_entities_daily(self, db_path: str, request: web.Request,
                              grouped: bool = False) -> dict:
        """指定月内「全部实体按日 × 每设备」聚合。

        参数：
          month = YYYY-MM（必填）
        计算规则（running 标记/时长/用电①②③）见模块级函数
        compute_month_entities_daily_sync 的 docstring。
        grouped=False → rows 为 日×设备 扁平行；
        grouped=True  → days 为 每日内 devices 数组。
        """
        month = request.query.get("month", "").strip()
        data = compute_month_entities_daily_sync(db_path, month)
        result = {
            "month": data["month"],
            "totals": data["totals"],
        }
        if grouped:
            result["days"] = data["days"]
        else:
            result["rows"] = data["flat"]
        return result

    def _query_entity_hour_dates(self, db_path: str, request: web.Request) -> dict:
        """查询指定实体在「指定小时」发生开启的所有日期。

        参数：
          entity_id = 实体 ID（必填）
          hour      = 0-23（必填）
          时间范围（不传 = 全部历史；优先级 start/end > date > month > year）：
            date/start/end = YYYY-MM-DD；month = YYYY-MM；year = YYYY
        """
        entity_id = request.query.get("entity_id", "").strip()
        hour = request.query.get("hour", "").strip()
        year = request.query.get("year", "").strip()
        month = request.query.get("month", "").strip()
        date = request.query.get("date", "").strip()
        start = request.query.get("start", "").strip()
        end = request.query.get("end", "").strip()
        return compute_entity_hour_dates_sync(db_path, entity_id, hour, year,
                                              month, date, start, end)

    def _query_entity_hour_dist(self, db_path: str, request: web.Request) -> dict:
        """单实体「小时段」分布（几点最常使用 + 分时段长/用电）。

        参数：
          entity_id = 实体 ID（必填）
          时间范围（不传 = 全部历史；优先级 start/end > date > month > year）：
            date/start/end = YYYY-MM-DD；month = YYYY-MM；year = YYYY
        计算规则（精确拆分跨越小时、运行中设备处理、用电比例均摊）
        见模块级函数 compute_entity_hour_dist_sync 的 docstring。
        """
        entity_id = request.query.get("entity_id", "").strip()
        year = request.query.get("year", "").strip()
        month = request.query.get("month", "").strip()
        date = request.query.get("date", "").strip()
        start = request.query.get("start", "").strip()
        end = request.query.get("end", "").strip()
        return compute_entity_hour_dist_sync(db_path, entity_id, year, month,
                                              date, start, end)

    def _query_entity_daily_usage(self, db_path: str, request: web.Request,
                                  require_year: bool = False) -> dict:
        """实体按日聚合（指定实体；可选限定指定年，空=全部历史）。

        参数：
          entity_id = 实体 ID（必填）
          year      = YYYY（可选，填写则限定该年；entity_daily_by_year 必填）
        计算规则（运行中设备 running 标记/时长/用电①②③）见模块级函数
        compute_entity_daily_usage_sync 的 docstring。
        """
        entity_id = request.query.get("entity_id", "").strip()
        year = request.query.get("year", "").strip()
        if require_year and not year:
            raise ValueError("entity_daily_by_year 需要 year 参数（格式：YYYY）")
        return compute_entity_daily_usage_sync(db_path, entity_id, year)

    def _query_whole_house_usage(self, db_path: str, request: web.Request) -> dict:
        """全屋用电/用时汇总（指定年/月/日），含正在运行的设备。

        参数：
          year  = YYYY（必填，用来确定范围）
          month = YYYY-MM（可选，指定则查该月）
          date  = YYYY-MM-DD（可选，指定则查该日）
        （三者精确按最近一级：date > month > year）

        统计口径（时长/用电/运行中设备处理）与实现见模块级函数
        compute_whole_house_usage_sync 的 docstring。
        """
        year = request.query.get("year", "").strip()
        month = request.query.get("month", "").strip()
        date = request.query.get("date", "").strip()
        return compute_whole_house_usage_sync(db_path, year, month, date)

    # ------------------------------------------------------------------ #
    #  内部：按房间+时间周期聚合多类别数据（设备/环境/属性）                     #
    #  categories: device/environment/attribute（可多选）                     #
    #  pattern: 时间匹配模式，如 "2026-06-%" 或 "2026-%"                      #
    #  group_len: 分组截取长度（10=按日，7=按月）                              #
    #  group_key: 分组键名（"date" 或 "month"）                               #
    # ------------------------------------------------------------------ #
    def _aggregate_room_by_period(
        self, conn: sqlite3.Connection, room: str, pattern: str,
        group_len: int, group_key: str, categories: list,
    ) -> dict:
        """按类别分别聚合，返回 {category: [summary_rows]}。"""
        summaries: dict[str, list] = {}

        for category in categories:
            rows_out: list = []
            if category == "device":
                dfield = "on_time"
                col_names = self._get_table_columns(conn, TABLE_DEVICE_HISTORY)
                has_duration = "duration" in col_names
                has_energy = "energy_consumed" in col_names
                sum_parts = ["COUNT(*) AS on_count"]
                if has_energy:
                    sum_parts.append(
                        "COALESCE(SUM(CASE WHEN energy_consumed IS NOT NULL THEN energy_consumed ELSE 0 END), 0) AS total_energy"
                    )
                if has_duration:
                    sum_parts.append(
                        "COALESCE(SUM(CASE WHEN duration IS NOT NULL THEN duration ELSE 0 END), 0) AS total_duration"
                    )
                try:
                    cursor = conn.execute(
                        f"SELECT SUBSTR({dfield}, 1, {group_len}) AS {group_key}, {', '.join(sum_parts)} "
                        f"FROM {TABLE_DEVICE_HISTORY} "
                        f"WHERE room = ? AND {dfield} LIKE ? "
                        f"GROUP BY SUBSTR({dfield}, 1, {group_len}) "
                        f"ORDER BY {group_key}",
                        (room, pattern),
                    )
                    for row in cursor.fetchall():
                        item = {group_key: row[group_key], "on_count": row["on_count"]}
                        if has_energy:
                            item["total_energy"] = round(row["total_energy"], 2)
                        if has_duration:
                            item["total_duration"] = round(row["total_duration"], 0)
                        rows_out.append(item)
                except sqlite3.OperationalError as exc:
                    _LOGGER.warning("[aggregate_room] device 聚合失败: %s", exc)

            elif category == "environment":
                dfield = "datetime"
                for metric in VALID_METRICS:
                    tbl = get_env_table_name(metric)
                    try:
                        conn.execute(f"SELECT 1 FROM {tbl} LIMIT 1")
                    except Exception:
                        continue
                    col_names = self._get_table_columns(conn, tbl)
                    if dfield not in col_names or "room" not in col_names:
                        continue
                    has_value = "value" in col_names
                    sum_parts = ["COUNT(*) AS on_count"]
                    if has_value:
                        sum_parts.append(
                            "COALESCE(SUM(CASE WHEN value IS NOT NULL THEN value ELSE 0 END), 0) AS total_value"
                        )
                    try:
                        cursor = conn.execute(
                            f"SELECT SUBSTR({dfield}, 1, {group_len}) AS {group_key}, {', '.join(sum_parts)} "
                            f"FROM {tbl} "
                            f"WHERE room = ? AND {dfield} LIKE ? "
                            f"GROUP BY SUBSTR({dfield}, 1, {group_len}) "
                            f"ORDER BY {group_key}",
                            (room, pattern),
                        )
                        for row in cursor.fetchall():
                            item = {
                                group_key: row[group_key],
                                "metric": metric,
                                "on_count": row["on_count"],
                            }
                            if has_value:
                                item["total_value"] = round(row["total_value"], 2)
                            rows_out.append(item)
                    except sqlite3.OperationalError as exc:
                        _LOGGER.warning("[aggregate_room] env %s 聚合失败: %s", metric, exc)

            elif category == "attribute":
                dfield = "datetime"
                cursor_types = conn.execute(f"SELECT type_name FROM {TABLE_ATTR_TYPE_DEFS}")
                for arow in cursor_types.fetchall():
                    attr_type = arow[0]
                    tbl = get_attr_table_name(attr_type)
                    try:
                        conn.execute(f"SELECT 1 FROM {tbl} LIMIT 1")
                    except Exception:
                        continue
                    col_names = self._get_table_columns(conn, tbl)
                    if dfield not in col_names or "room" not in col_names:
                        continue
                    try:
                        cursor = conn.execute(
                            f"SELECT SUBSTR({dfield}, 1, {group_len}) AS {group_key}, COUNT(*) AS on_count "
                            f"FROM {tbl} "
                            f"WHERE room = ? AND {dfield} LIKE ? "
                            f"GROUP BY SUBSTR({dfield}, 1, {group_len}) "
                            f"ORDER BY {group_key}",
                            (room, pattern),
                        )
                        for row in cursor.fetchall():
                            item = {
                                group_key: row[group_key],
                                "attr_type": attr_type,
                                "on_count": row["on_count"],
                            }
                            rows_out.append(item)
                    except sqlite3.OperationalError as exc:
                        _LOGGER.warning("[aggregate_room] attr %s 聚合失败: %s", attr_type, exc)

            if rows_out:
                summaries[category] = rows_out

        return summaries

    # ------------------------------------------------------------------ #
    #  aggregate_room_daily：指定房间指定月每日汇总（多类别）                  #
    # ------------------------------------------------------------------ #
    def _query_aggregate_room_daily(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        room = params["room"]
        month = params["month"]
        category_raw = params["category"].lower() if params["category"] else "device"

        if not room:
            raise ValueError("aggregate_room_daily 需要 room 参数")
        if not month:
            raise ValueError("aggregate_room_daily 需要 month 参数（格式：YYYY-MM）")

        import re
        if not re.match(r"^\d{4}-\d{2}$", month):
            raise ValueError("month 参数格式错误，应为 YYYY-MM")

        categories = [c.strip() for c in category_raw.split(",") if c.strip()]
        if not categories:
            raise ValueError("aggregate_room_daily 需要 category 参数（device/environment/attribute，可多选）")
        invalid = [c for c in categories if c not in ("device", "environment", "attribute")]
        if invalid:
            raise ValueError(f"category 参数无效: {', '.join(invalid)}，可选: device, environment, attribute")

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            summaries = self._aggregate_room_by_period(
                conn, room, f"{month}-%", 10, "date", categories,
            )
            return {
                "room": room,
                "month": month,
                "categories": categories,
                "summaries": summaries,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    #  aggregate_room_monthly：指定房间指定年每月汇总（多类别）                #
    # ------------------------------------------------------------------ #
    def _query_aggregate_room_monthly(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        room = params["room"]
        year = params["year"]
        category_raw = params["category"].lower() if params["category"] else "device"

        if not room:
            raise ValueError("aggregate_room_monthly 需要 room 参数")
        if not year:
            raise ValueError("aggregate_room_monthly 需要 year 参数（格式：YYYY）")

        import re
        if not re.match(r"^\d{4}$", year):
            raise ValueError("year 参数格式错误，应为 YYYY")

        categories = [c.strip() for c in category_raw.split(",") if c.strip()]
        if not categories:
            raise ValueError("aggregate_room_monthly 需要 category 参数（device/environment/attribute，可多选）")
        invalid = [c for c in categories if c not in ("device", "environment", "attribute")]
        if invalid:
            raise ValueError(f"category 参数无效: {', '.join(invalid)}，可选: device, environment, attribute")

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            summaries = self._aggregate_room_by_period(
                conn, room, f"{year}-%", 7, "month", categories,
            )
            return {
                "room": room,
                "year": year,
                "categories": categories,
                "summaries": summaries,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    #  aggregate_room_yearly_daily：指定房间指定年每日汇总（多类别）           #
    # ------------------------------------------------------------------ #
    def _query_aggregate_room_yearly_daily(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        room = params["room"]
        year = params["year"]
        category_raw = params["category"].lower() if params["category"] else "device"

        if not room:
            raise ValueError("aggregate_room_yearly_daily 需要 room 参数")
        if not year:
            raise ValueError("aggregate_room_yearly_daily 需要 year 参数（格式：YYYY）")

        import re
        if not re.match(r"^\d{4}$", year):
            raise ValueError("year 参数格式错误，应为 YYYY")

        categories = [c.strip() for c in category_raw.split(",") if c.strip()]
        if not categories:
            raise ValueError("aggregate_room_yearly_daily 需要 category 参数（device/environment/attribute，可多选）")
        invalid = [c for c in categories if c not in ("device", "environment", "attribute")]
        if invalid:
            raise ValueError(f"category 参数无效: {', '.join(invalid)}，可选: device, environment, attribute")

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            summaries = self._aggregate_room_by_period(
                conn, room, f"{year}-%", 10, "date", categories,
            )
            return {
                "room": room,
                "year": year,
                "categories": categories,
                "summaries": summaries,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    #  内部：根据 entity_id 和 date_field 解析聚合查询的目标表                  #
    # ------------------------------------------------------------------ #
    def _resolve_aggregate_table(self, conn: sqlite3.Connection, entity_id: str, date_field: str) -> tuple:
        """返回 (table_name, actual_date_field)，未找到返回 (None, None)。"""
        if date_field == "on_time":
            # 查 device_history 表
            try:
                conn.execute(f"SELECT 1 FROM {TABLE_DEVICE_HISTORY} LIMIT 1")
                col_names = self._get_table_columns(conn, TABLE_DEVICE_HISTORY)
                if "on_time" in col_names:
                    return (TABLE_DEVICE_HISTORY, "on_time")
            except Exception as exc:
                _LOGGER.debug("http_api.py:7239 忽略异常: %s", exc)
        elif date_field == "datetime":
            # 需要确定具体的环境/属性表
            cursor = conn.execute(
                f"SELECT category, metric_type, attr_type FROM {TABLE_ENTITY_CONFIGS} WHERE entity_id = ?",
                (entity_id,),
            )
            row = cursor.fetchone()
            if row:
                category, metric_type, attr_type = row[0], row[1], row[2]
                if category == CATEGORY_ENVIRONMENT and metric_type:
                    tbl = get_env_table_name(metric_type)
                    try:
                        conn.execute(f"SELECT 1 FROM {tbl} LIMIT 1")
                        return (tbl, "datetime")
                    except Exception as exc:
                        _LOGGER.debug("http_api.py:7255 忽略异常: %s", exc)
                elif category == CATEGORY_ATTRIBUTE and attr_type:
                    tbl = get_attr_table_name(attr_type)
                    try:
                        conn.execute(f"SELECT 1 FROM {tbl} LIMIT 1")
                        return (tbl, "datetime")
                    except Exception as exc:
                        _LOGGER.debug("http_api.py:7262 忽略异常: %s", exc)
            return (None, None)
        else:
            # 自定义 date_field，尝试所有表
            tables = [(TABLE_DEVICE_HISTORY, date_field)]
            for metric in VALID_METRICS:
                tables.append((get_env_table_name(metric), date_field))
            cursor2 = conn.execute(f"SELECT type_name FROM {TABLE_ATTR_TYPE_DEFS}")
            for arow in cursor2.fetchall():
                tables.append((get_attr_table_name(arow[0]), date_field))
            for tbl, df in tables:
                try:
                    conn.execute(f"SELECT 1 FROM {tbl} LIMIT 1")
                    col_names = self._get_table_columns(conn, tbl)
                    if df in col_names:
                        return (tbl, df)
                except Exception:
                    continue
        return (None, None)

    # ------------------------------------------------------------------ #
    #  内部：获取表的列名列表                                                 #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _get_table_columns(conn: sqlite3.Connection, table_name: str) -> list:
        """返回指定表的列名列表。"""
        col_info = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        return [c[1] for c in col_info]


    @staticmethod
    def _build_on_time_range(start: str, end: str) -> tuple[list[str], list[str]]:
        """根据 start/end（YYYY-MM-DD）生成 on_time 区间条件与参数。

        支持三种形态：仅 start、仅 end、start+end。
        """
        conds: list[str] = []
        params: list[str] = []
        if start:
            conds.append("on_time >= ?")
            params.append(f"{start} 00:00:00")
        if end:
            conds.append("on_time <= ?")
            params.append(f"{end} 23:59:59")
        return conds, params


    # ------------------------------------------------------------------ #
    #  attr_history：属性历史记录（单表兼容旧格式，多表按表分组，支持start/end范围）#
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  attr_daily：按天返回指定月份的属性记录（仅单表）                         #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  attr_latest：最新一条属性记录                                        #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  attr_latest：属性最新记录（兼容旧格式）                               #
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    #  rooms_daily：某一天指定类型的全部房间数据                            #
    # ------------------------------------------------------------------ #
    def _query_rooms_daily(self, db_path: str, request: web.Request) -> dict:
        """返回某一天指定 category/type 的所有房间数据，按 room 分组。

        参数：
          - category: device | environment | attribute
          - date:     YYYY-MM-DD
          - attr_type: 属性类型名（category=attribute 时必需）
          - metric:    环境指标（category=environment 时必需）
          - limit:     每个房间最多返回条数（默认 1000）
        """
        category = request.query.get("category", "").strip().lower()
        date = request.query.get("date", "").strip()
        try:
            limit = int(request.query.get("limit", "1000").strip())
        except ValueError:
            limit = 1000

        if not category:
            raise ValueError("rooms_daily 需要 category 参数（device/environment/attribute）")
        if not date:
            raise ValueError("rooms_daily 需要 date 参数（YYYY-MM-DD 格式）")

        conn = _connect_ro(db_path, timeout=30)
        pattern = f"{date}%"
        try:
            conn.row_factory = sqlite3.Row

            if category == "device":
                # 查询 device_history 表
                cursor = conn.execute(
                    f"SELECT DISTINCT room FROM {TABLE_DEVICE_HISTORY} "
                    f"WHERE on_time LIKE ? AND room != '' ORDER BY room",
                    (pattern,),
                )
                all_rooms = [row["room"] for row in cursor.fetchall()]

                rooms_data = {}
                for room in all_rooms:
                    cursor = conn.execute(
                        f"SELECT * FROM {TABLE_DEVICE_HISTORY} "
                        f"WHERE room = ? AND on_time LIKE ? "
                        f"ORDER BY on_time ASC LIMIT ?",
                        (room, pattern, limit),
                    )
                    rooms_data[room] = [dict(row) for row in cursor.fetchall()]

                return {
                    "date": date,
                    "category": "device",
                    "rooms": rooms_data,
                    "room_list": all_rooms,
                    "total_rooms": len(all_rooms),
                    "total_records": sum(len(v) for v in rooms_data.values()),
                }

            elif category == "environment":
                metric_raw = request.query.get("metric", "").strip()
                if not metric_raw:
                    raise ValueError("category=environment 时需要 metric 参数")

                # 支持逗号分隔的多指标
                metrics = [m.strip() for m in metric_raw.split(",") if m.strip()]
                invalid = [m for m in metrics if m not in VALID_METRICS]
                if invalid:
                    raise ValueError(f"无效的 metric: {', '.join(invalid)}，可选: {', '.join(VALID_METRICS)}")

                # 收集所有房间（跨指标合并）
                all_rooms_set: set = set()
                for metric in metrics:
                    tbl = get_env_table_name(metric)
                    cursor = conn.execute(
                        f"SELECT DISTINCT room FROM {tbl} "
                        f"WHERE datetime LIKE ? AND room != ''",
                        (pattern,),
                    )
                    for row in cursor.fetchall():
                        all_rooms_set.add(row["room"])
                all_rooms = sorted(all_rooms_set)

                # 按 room → metric 查询
                rooms_data: dict = {}
                total_records = 0
                for room in all_rooms:
                    room_metrics: dict = {}
                    for metric in metrics:
                        tbl = get_env_table_name(metric)
                        cursor = conn.execute(
                            f"SELECT id, entity_id, name, datetime, value "
                            f"FROM {tbl} WHERE room = ? AND datetime LIKE ? "
                            f"ORDER BY datetime ASC LIMIT ?",
                            (room, pattern, limit),
                        )
                        records = [dict(row) for row in cursor.fetchall()]
                        room_metrics[metric] = records
                        total_records += len(records)
                    rooms_data[room] = room_metrics

                return {
                    "date": date,
                    "category": "environment",
                    "metrics": metrics,
                    "rooms": rooms_data,
                    "room_list": all_rooms,
                    "total_rooms": len(all_rooms),
                    "total_records": total_records,
                }

            elif category == "attribute":
                attr_type = request.query.get("attr_type", "").strip()
                if not attr_type:
                    raise ValueError("category=attribute 时需要 attr_type 参数")

                tbl = get_attr_table_name(attr_type)
                cursor = conn.execute(
                    f"SELECT DISTINCT room FROM {tbl} "
                    f"WHERE datetime LIKE ? AND room != '' ORDER BY room",
                    (pattern,),
                )
                all_rooms = [row["room"] for row in cursor.fetchall()]

                # 获取列名
                table_info = conn.execute(f"PRAGMA table_info({tbl})").fetchall()
                col_names = [row[1] for row in table_info if row[1] != "id"]

                rooms_data = {}
                total = 0
                for room in all_rooms:
                    cursor = conn.execute(
                        f"SELECT * FROM {tbl} WHERE room = ? AND datetime LIKE ? "
                        f"ORDER BY datetime ASC LIMIT ?",
                        (room, pattern, limit),
                    )
                    records = [dict(row) for row in cursor.fetchall()]
                    rooms_data[room] = records
                    total += len(records)

                return {
                    "date": date,
                    "category": "attribute",
                    "attr_type": attr_type,
                    "rooms": rooms_data,
                    "room_list": all_rooms,
                    "total_rooms": len(all_rooms),
                    "total_records": total,
                    "columns": col_names,
                }
            elif category == "vacuum_cleaner":
                # 按 vacuum_id 分组返回
                cursor = conn.execute(
                    f"SELECT DISTINCT vacuum_id FROM {TABLE_VACUUM_HISTORY} "
                    f"WHERE datetime LIKE ? AND vacuum_id != '' ORDER BY vacuum_id",
                    (pattern,),
                )
                all_vacuum_ids = [row["vacuum_id"] for row in cursor.fetchall()]
                rooms_data = {}
                total = 0
                for vid in all_vacuum_ids:
                    cursor = conn.execute(
                        f"SELECT * FROM {TABLE_VACUUM_HISTORY} "
                        f"WHERE vacuum_id = ? AND datetime LIKE ? "
                        f"ORDER BY seq ASC LIMIT 5000",
                        (vid, pattern),
                    )
                    records = [dict(row) for row in cursor.fetchall()]
                    rooms_data[vid] = records
                    total += len(records)
                return {
                    "date": date,
                    "category": "vacuum_cleaner",
                    "rooms": rooms_data,
                    "room_list": all_vacuum_ids,
                    "total_rooms": len(all_vacuum_ids),
                    "total_records": total,
                }
            else:
                raise ValueError(f"无效的 category: {category}，可选: device, environment, attribute, vacuum_cleaner")

        except sqlite3.OperationalError as exc:
            _LOGGER.warning("[rooms_daily] 表不存在或查询失败: %s", exc)
            return {"date": date, "category": category, "rooms": {}, "room_list": [], "total_rooms": 0, "total_records": 0, "error": _safe_error(exc)}
        finally:
            conn.close()


    # ------------------------------------------------------------------ #
    #  rooms_multi_metric：多指标按日按房间汇总                                 #
    # ------------------------------------------------------------------ #
    def _query_rooms_multi_metric(self, db_path: str, request: web.Request) -> dict:
        """返回指定日期所有房间的多个环境指标数据，按 room → metric 分组。

        参数：
          - date:    YYYY-MM-DD（必填）
          - metrics: 逗号分隔的指标列表，如 temperature,humidity（必填）
          - limit:   每个房间每种指标最多返回条数（默认 500）
        """
        date = request.query.get("date", "").strip()
        if not date:
            raise ValueError("rooms_multi_metric 需要 date 参数（YYYY-MM-DD 格式）")

        metrics_str = request.query.get("metrics", "").strip()
        if not metrics_str:
            raise ValueError("rooms_multi_metric 需要 metrics 参数，如: temperature,humidity,pm25")

        metrics = [m.strip() for m in metrics_str.split(",") if m.strip()]
        invalid = [m for m in metrics if m not in VALID_METRICS]
        if invalid:
            raise ValueError(
                f"无效的 metrics: {', '.join(invalid)}，可选: {', '.join(VALID_METRICS)}"
            )

        try:
            limit = int(request.query.get("limit", "500").strip())
        except ValueError:
            limit = 500

        pattern = f"{date}%"
        conn = _connect_ro(db_path, timeout=30)

        try:
            conn.row_factory = sqlite3.Row

            # 收集所有房间
            all_rooms_set: set = set()
            for metric in metrics:
                tbl = get_env_table_name(metric)
                cursor = conn.execute(
                    f"SELECT DISTINCT room FROM {tbl} WHERE datetime LIKE ? AND room != ''",
                    (pattern,),
                )
                for row in cursor.fetchall():
                    all_rooms_set.add(row["room"])

            all_rooms = sorted(all_rooms_set)

            # 按 room → metric 查询数据
            rooms_data: dict[str, dict[str, list]] = {}
            total_records = 0
            for room in all_rooms:
                room_metrics: dict[str, list] = {}
                for metric in metrics:
                    tbl = get_env_table_name(metric)
                    cursor = conn.execute(
                        f"SELECT id, entity_id, name, datetime, value "
                        f"FROM {tbl} WHERE room = ? AND datetime LIKE ? "
                        f"ORDER BY datetime ASC LIMIT ?",
                        (room, pattern, limit),
                    )
                    records = [dict(row) for row in cursor.fetchall()]
                    room_metrics[metric] = records
                    total_records += len(records)
                rooms_data[room] = room_metrics

            return {
                "date": date,
                "metrics": metrics,
                "rooms": rooms_data,
                "room_list": all_rooms,
                "total_rooms": len(all_rooms),
                "total_records": total_records,
            }

        except sqlite3.OperationalError as exc:
            _LOGGER.warning("[rooms_multi_metric] 查询失败: %s", exc)
            return {
                "date": date, "metrics": metrics, "rooms": {}, "room_list": [],
                "total_rooms": 0, "total_records": 0, "error": _safe_error(exc),
            }
        finally:
            conn.close()
