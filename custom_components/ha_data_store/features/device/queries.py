"""设备类查询 Mixin（原 QueryView 的 device_* / power_energy_* 查询方法）。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import sqlite3

from aiohttp import web

from ...const import (
    TABLE_DEVICE_HISTORY,
    TABLE_ENTITY_CONFIGS,
    TABLE_POWER_ENERGY_DAILY,
    TABLE_POWER_METER_CONFIGS,
)
from ..power.power_calc import (
    compute_device_usage_avg_sync,
    compute_device_usage_detail_sync,
    compute_device_usage_history_sync,
    compute_device_usage_multi_sync,
    compute_device_usage_total_sync,
    compute_power_energy_multi_sync,
)
from ..recent_devices.recent_devices import compute_device_last_used_sync, get_window_days


class DeviceQueryMixin:
    """设备类（含电力）查询方法；由 QueryView 继承，方法通过 self 调用宿主辅助。"""

    def _query_device_history(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        room = params["room"]

        if not entity_id and not room:
            raise ValueError("entity_id 或 room 至少需要一个")

        date = params["date"]
        month = params["month"]
        year = params["year"]
        detail = params["detail"]
        limit = params["limit"] or 1000

        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row

            # 构建 WHERE 条件：entity_id 和/或 room
            conditions = []
            sql_params: list = []

            if entity_id:
                conditions.append("entity_id = ?")
                sql_params.append(entity_id)
            if room:
                conditions.append("room = ?")
                sql_params.append(room)

            where_clause = " AND ".join(conditions)

            # ---------- 按日查：返回当天所有记录 + 汇总 ----------
            if date:
                pattern = f"{date}%"
                cursor = conn.execute(
                    f"SELECT * FROM {TABLE_DEVICE_HISTORY} "
                    f"WHERE {where_clause} AND on_time LIKE ? "
                    f"ORDER BY on_time ASC LIMIT ?",
                    (*sql_params, pattern, limit),
                )
                records = [dict(row) for row in cursor.fetchall()]
                self._parse_records_state_attr(records)
                summary = self._calc_device_summary_by_where(conn, where_clause, sql_params, pattern)
                return {"records": records, "summary": summary}

            # ---------- start/end 区间查：返回区间内记录 + 汇总 ----------
            start = params["start"]
            end = params["end"]
            if start or end:
                range_conds, range_params = self._build_on_time_range(start, end)
                cursor = conn.execute(
                    f"SELECT * FROM {TABLE_DEVICE_HISTORY} "
                    f"WHERE {where_clause} AND {' AND '.join(range_conds)} "
                    f"ORDER BY on_time ASC LIMIT ?",
                    (*sql_params, *range_params, limit),
                )
                records = [dict(row) for row in cursor.fetchall()]
                self._parse_records_state_attr(records)
                summary = self._calc_device_summary_by_range(
                    conn, where_clause, sql_params, range_conds, range_params
                )
                return {"records": records, "summary": summary}

            # ---------- 按月查：默认返回每日汇总，detail=true 返回原始记录 ----------
            if month:
                pattern = f"{month}-%"
                if detail:
                    cursor = conn.execute(
                        f"SELECT * FROM {TABLE_DEVICE_HISTORY} "
                        f"WHERE {where_clause} AND on_time LIKE ? "
                        f"ORDER BY on_time ASC LIMIT ?",
                        (*sql_params, pattern, limit),
                    )
                    records = [dict(row) for row in cursor.fetchall()]
                    self._parse_records_state_attr(records)
                    summary = self._calc_device_summary_by_where(conn, where_clause, sql_params, pattern)
                    return {"records": records, "summary": summary}
                else:
                    # 按日汇总
                    cursor = conn.execute(
                        f"SELECT SUBSTR(on_time, 1, 10) AS date, "
                        f"  COUNT(*) AS on_count, "
                        f"  COALESCE(SUM(energy_consumed), 0) AS total_energy, "
                        f"  COALESCE(SUM(duration), 0) AS total_duration "
                        f"FROM {TABLE_DEVICE_HISTORY} "
                        f"WHERE {where_clause} AND on_time LIKE ? "
                        f"  AND off_time != '' AND off_time IS NOT NULL "
                        f"GROUP BY SUBSTR(on_time, 1, 10) "
                        f"ORDER BY date",
                        (*sql_params, pattern),
                    )
                    daily_summaries = [dict(row) for row in cursor.fetchall()]
                    summary = self._calc_device_summary_by_where(conn, where_clause, sql_params, pattern)
                    return {"daily_summaries": daily_summaries, "summary": summary}

            # ---------- 按年查：返回每月汇总 ----------
            if year:
                pattern = f"{year}-%"
                cursor = conn.execute(
                    f"SELECT SUBSTR(on_time, 1, 7) AS month, "
                    f"  COUNT(*) AS on_count, "
                    f"  COALESCE(SUM(energy_consumed), 0) AS total_energy, "
                    f"  COALESCE(SUM(duration), 0) AS total_duration "
                    f"FROM {TABLE_DEVICE_HISTORY} "
                    f"WHERE {where_clause} AND on_time LIKE ? "
                    f"  AND off_time != '' AND off_time IS NOT NULL "
                    f"GROUP BY SUBSTR(on_time, 1, 7) "
                    f"ORDER BY month",
                    (*sql_params, pattern),
                )
                monthly_summaries = [dict(row) for row in cursor.fetchall()]
                summary = self._calc_device_summary_by_where(conn, where_clause, sql_params, pattern)
                return {"monthly_summaries": monthly_summaries, "summary": summary}

            # ---------- 无时间范围：返回最近记录 + 累计汇总 ----------
            cursor = conn.execute(
                f"SELECT * FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE {where_clause} ORDER BY on_time DESC LIMIT ?",
                (*sql_params, limit),
            )
            records = [dict(row) for row in cursor.fetchall()]
            self._parse_records_state_attr(records)
            summary = self._calc_device_summary_by_where(conn, where_clause, sql_params, "%")
            return {"records": records, "summary": summary}

        finally:
            conn.close()

    def _query_device_entities(self, db_path: str, request: web.Request) -> dict:
        """查询 device_history 表中实体去重后的 entity_id / name / room。

        另按 device_history.entity_id = entity_configs.entity_id 左连接，
        附带该实体的用电配置：power_entity（电量/功率传感器）、power_rating（固定功率 W）。
        无配置时两者为空（power_rating 返回 null）。

        可选参数：
          entity_id → 按实体模糊过滤（LIKE %值%）
          room      → 按房间精确过滤
          name      → 按名称模糊过滤（LIKE %值%）
          has_power → 1=只看配置了 power_entity 的；0=只看未配置的（power_entity 为空）
          order_by  → entity_id|name|room（默认 entity_id）
          order     → asc|desc（默认 asc）
        返回 {count, rows:[{entity_id, name, room, power_entity, power_rating}]}
        """
        entity_id = (request.query.get("entity_id", "") or "").strip()
        room = (request.query.get("room", "") or "").strip()
        name = (request.query.get("name", "") or "").strip()
        has_power = (request.query.get("has_power", "") or "").strip()
        order_by = (request.query.get("order_by", "") or "").strip()
        order = (request.query.get("order", "") or "").strip().lower() or "asc"
        if order not in ("asc", "desc"):
            order = "asc"
        if order_by not in ("entity_id", "name", "room"):
            order_by = "entity_id"

        conds = []
        params: list = []
        if entity_id:
            conds.append("dh.entity_id LIKE ?")
            params.append(f"%{entity_id}%")
        if room:
            conds.append("dh.room = ?")
            params.append(room)
        if name:
            conds.append("dh.name LIKE ?")
            params.append(f"%{name}%")
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        # 聚合结果过滤必须用 HAVING（WHERE 中不能出现聚合函数）
        having = ""
        if has_power == "1":
            having = " HAVING COALESCE(MAX(ec.power_entity), '') <> ''"
        elif has_power == "0":
            having = " HAVING COALESCE(MAX(ec.power_entity), '') = ''"

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                f"SELECT dh.entity_id AS entity_id, MAX(dh.name) AS name, "
                f"  MAX(dh.room) AS room, "
                f"  MAX(ec.power_entity) AS power_entity, "
                f"  MAX(ec.power_rating) AS power_rating "
                f"FROM {TABLE_DEVICE_HISTORY} dh "
                f"LEFT JOIN {TABLE_ENTITY_CONFIGS} ec ON dh.entity_id = ec.entity_id "
                f"{where} "
                f"GROUP BY dh.entity_id{having} "
                f"ORDER BY {order_by} {order.upper()}",
                params,
            ).fetchall()
        finally:
            conn.close()

        out = []
        for r in rows:
            try:
                rating = float(r["power_rating"]) if r["power_rating"] not in (None, "") else None
            except (TypeError, ValueError):
                rating = None
            out.append({
                "entity_id": r["entity_id"] or "",
                "name": r["name"] or "",
                "room": r["room"] or "",
                "power_entity": r["power_entity"] or "",
                "power_rating": rating,
            })
        return {"count": len(out), "rows": out}

    def _query_device_last_used(self, db_path: str, request: web.Request) -> dict:
        """【设备类】近期使用设备：每个 entity_id 的最新使用情况（device_history 来源）。

        与传感器「近期使用设备」的 all 节点同源同口径（含自动化触发等非前端卡片操作），
        返回按最近使用时间倒序；主体 `entities` 为去重后的 entity_id 列表。

        参数：
          entities     → 逗号分隔实体（空 = 全部）
          start/end    → 时间段（作用 on_time）
          date/month/year → 指定 日/月/年（优先级 start/end > date > month > year）
          window_days  → 窗口天数（无时间过滤时生效；缺省读 number.ha_data_store_recent_days；
                         传 0 = 不限窗口/全部历史）
          filter       → 是否启用「排除项过滤」，默认 1（启用）；0 = 不应用排除项（别名 use_exclude）
          exclude      → 逗号分隔排除实体；不传则用 db_viewer 保存的排除项，显式传空 = 不排除
          running      → 1 只返回正在运行的设备
          detail       → 0 不返回 items 明细（只要 entities 列表），默认 1
          limit/offset → 分页（0 = 不限）

        返回：{range, window_days, use_exclude, exclude_count, total, count, entities[], items[]}
        """
        q = request.query

        def _csv(name: str) -> list[str]:
            raw = (q.get(name, "") or "").replace("，", ",")
            return [x.strip() for x in raw.split(",") if x.strip()]

        entities = _csv("entities") or _csv("entity_id")

        # filter（别名 use_exclude）：0/false/no/off = 关闭排除项过滤
        raw_filter = (q.get("filter", q.get("use_exclude", "1")) or "1").strip().lower()
        use_exclude = raw_filter not in ("0", "false", "no", "off")

        # 未显式传 exclude → 用保存的排除项；传了（即使为空）→ 以传入为准
        exclude = _csv("exclude") if "exclude" in q else None

        # window_days：
        #   未传 / 非法   → 读设置实体 number.ha_data_store_recent_days（缺失回退 30）
        #   传 0          → 不限窗口（全部历史）
        #   1~365         → 指定窗口天数
        # 注：时间模式选了时间段/指定日/月/年时，本参数不生效（后端按 on_time 过滤优先）。
        raw_days = (q.get("window_days", "") or "").strip()
        window_days = self._to_int(raw_days, -1) if raw_days != "" else -1
        if window_days < 0:
            window_days = get_window_days(request.app.get("hass"))

        return compute_device_last_used_sync(
            db_path,
            window_days=window_days,
            start=(q.get("start", "") or "").strip(),
            end=(q.get("end", "") or "").strip(),
            date=(q.get("date", "") or "").strip(),
            month=(q.get("month", "") or "").strip(),
            year=(q.get("year", "") or "").strip(),
            entities=entities,
            exclude=exclude,
            use_exclude=use_exclude,
            running_only=(q.get("running", "") or "").strip() in ("1", "true", "yes"),
            limit=self._to_int(q.get("limit", ""), 0),
            offset=self._to_int(q.get("offset", ""), 0),
            detail=(q.get("detail", "1") or "1").strip() not in ("0", "false", "no"),
        )

    @staticmethod
    def _dev_multi_params(request):
        """统一解析设备类多实体接口的公共参数。(entity_ids, kwargs)"""
        q = request.query
        raw = (q.get("entities", "") or "").strip() or (q.get("entity_id", "") or "").strip()
        entity_ids = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
        kw = {
            "start": (q.get("start", "") or "").strip(),
            "end": (q.get("end", "") or "").strip(),
            "date": (q.get("date", "") or "").strip(),
            "month": (q.get("month", "") or "").strip(),
            "year": (q.get("year", "") or "").strip(),
        }
        return entity_ids, kw

    @staticmethod
    def _to_int(v, default=0) -> int:
        try:
            return int(str(v or "").strip())
        except (TypeError, ValueError):
            return default

    def _query_device_usage_detail(self, db_path: str, request: web.Request) -> dict:
        """【设备类·1】多实体明细（不聚合）。

        参数：entities（逗号分隔，空=全部）、start/end/date/month/year、
              limit/offset（分页，limit=0 不限）、full=1（返回全部字段）、
              summary=0（不返回 summary 合计节点，默认返回）
        """
        q = request.query
        entity_ids, kw = self._dev_multi_params(request)

        def _flag(name, default=True):
            v = (q.get(name, "") or "").strip().lower()
            if v == "":
                return default
            return v not in ("0", "false", "no")

        return compute_device_usage_detail_sync(
            db_path, entity_ids, **kw,
            limit=self._to_int(q.get("limit"), 0),
            offset=self._to_int(q.get("offset"), 0),
            full=_flag("full", False),
            include_summary=_flag("summary", True),
        )

    def _query_device_usage_total(self, db_path: str, request: web.Request) -> dict:
        """【设备类·2】多实体合计（年/月/日/全部）。

        参数：entities、scope=all|year|month|date（配合 year/month/date）
        """
        q = request.query
        entity_ids, kw = self._dev_multi_params(request)
        return compute_device_usage_total_sync(
            db_path, entity_ids,
            scope=(q.get("scope", "all") or "all").strip(),
            year=kw["year"], month=kw["month"], date=kw["date"],
        )

    def _query_device_usage_history(self, db_path: str, request: web.Request) -> dict:
        """【设备类·3】多实体历史同期合计（历史今日 / 历史本月）。

        参数：entities、scope=today|month
        """
        q = request.query
        entity_ids, _kw = self._dev_multi_params(request)
        return compute_device_usage_history_sync(
            db_path, entity_ids,
            scope=(q.get("scope", "today") or "today").strip(),
        )

    def _query_device_usage_avg(self, db_path: str, request: web.Request) -> dict:
        """【设备类·4】多实体平均指标（平均每日次数/时长、平均每次时长）。

        参数：entities、start/end/date/month/year（默认全部时间）
        """
        entity_ids, kw = self._dev_multi_params(request)
        return compute_device_usage_avg_sync(db_path, entity_ids, **kw)

    def _query_device_usage_multi(self, db_path: str, request: web.Request) -> dict:
        """多实体设备用时/用电按 日/月/年 聚合，支持全部/指定时间/时间段，两种返回结构。

        参数：
          entities → 多个实体，逗号分隔（空 = 全部实体）
          bucket   → day(默认) | month | year
          view     → entity(默认，实体→时间桶) | date(时间桶→实体)
          start/end/date/month/year → 时间范围（start/end > date > month > year；
                                      全不传 = 全部时间）
          devices  → date 视图下是否返回 devices 明细，0 可关闭（默认 1）
        指标：count 开启次数 / duration_hour 时长 / energy_kwh 用电量（无来源为 null）。
        """
        q = request.query
        raw = (q.get("entities", "") or "").strip() or (q.get("entity_id", "") or "").strip()
        entity_ids = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
        devices = (q.get("devices", "1") or "1").strip() not in ("0", "false", "no")
        return compute_device_usage_multi_sync(
            db_path, entity_ids,
            bucket=(q.get("bucket", "day") or "").strip(),
            view=(q.get("view", "entity") or "").strip(),
            start=(q.get("start", "") or "").strip(),
            end=(q.get("end", "") or "").strip(),
            date=(q.get("date", "") or "").strip(),
            month=(q.get("month", "") or "").strip(),
            year=(q.get("year", "") or "").strip(),
            include_devices=devices,
        )

    def _query_power_energy_multi(self, db_path: str, request: web.Request) -> dict:
        """多实体用电量按 日/月/年 聚合，支持全部/指定时间/时间段，两种返回结构。

        参数：
          entities → 多个实体，逗号分隔（空 = 全部实体）
          bucket   → day(默认) | month | year
          view     → entity(默认，实体→时间桶) | date(时间桶→实体)
          start/end/date/month/year → 时间范围（start/end > date > month > year；
                                      全不传 = 全部时间）
          devices  → date 视图下是否返回 devices 明细，0 可关闭（默认 1）
        返回见 compute_power_energy_multi_sync。
        """
        q = request.query
        raw = (q.get("entities", "") or "").strip() or (q.get("entity_id", "") or "").strip()
        entity_ids = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
        devices = (q.get("devices", "1") or "1").strip() not in ("0", "false", "no")
        return compute_power_energy_multi_sync(
            db_path, entity_ids,
            bucket=(q.get("bucket", "day") or "").strip(),
            view=(q.get("view", "entity") or "").strip(),
            start=(q.get("start", "") or "").strip(),
            end=(q.get("end", "") or "").strip(),
            date=(q.get("date", "") or "").strip(),
            month=(q.get("month", "") or "").strip(),
            year=(q.get("year", "") or "").strip(),
            include_devices=devices,
        )

    def _query_power_energy_joined(self, db_path: str, request: web.Request) -> dict:
        """power_energy_daily 与 power_meter_configs 按 entity_id 关联。

        返回每条日用电记录：entity_id / device_name / room / date / kwh / id_slug / daily_entity_id
        （device_name/room 取电表配置表中的值，缺失时回退日表自带值；
          id_slug、daily_entity_id 均来自 power_meter_configs）

        可选参数：
          entity_id → 单个或多个（逗号分隔），按实体精确过滤
          start/end → 日期区间（date >= start 且 <= end，可单边）
          date      → 指定某天（YYYY-MM-DD）
          month     → 指定某月（YYYY-MM）
          year      → 指定某年（YYYY）
          id_slug   → 按 slug 精确过滤
          limit/offset → 分页（默认全部）
          order     → asc|desc（按 date + entity_id，默认 asc）
        返回 {count, rows:[{entity_id, device_name, room, date, kwh, id_slug}]}
        """
        entity_ids = [x.strip() for x in
                      (request.query.get("entity_id", "") or "").replace("，", ",").split(",")
                      if x.strip()]
        date = (request.query.get("date", "") or "").strip()
        month = (request.query.get("month", "") or "").strip()
        year = (request.query.get("year", "") or "").strip()
        start = (request.query.get("start", "") or "").strip()
        end = (request.query.get("end", "") or "").strip()
        id_slug = (request.query.get("id_slug", "") or "").strip()
        order = (request.query.get("order", "") or "").strip().lower() or "asc"
        if order not in ("asc", "desc"):
            order = "asc"
        try:
            limit = int(request.query.get("limit", "") or 0)
            offset = int(request.query.get("offset", "") or 0)
        except (TypeError, ValueError):
            raise ValueError("limit/offset 需为整数")
        if limit < 0 or offset < 0:
            raise ValueError("limit/offset 不能为负")

        conds = []
        params: list = []
        if entity_ids:
            conds.append(f"de.entity_id IN ({','.join(['?'] * len(entity_ids))})")
            params.extend(entity_ids)
        # 日期过滤优先级：start/end > date > month > year
        if start:
            conds.append("de.date >= ?")
            params.append(start)
        if end:
            conds.append("de.date <= ?")
            params.append(end)
        if not start and not end:
            if date:
                conds.append("de.date = ?")
                params.append(date)
            elif month:
                conds.append("de.date LIKE ?")
                params.append(f"{month}-%")
            elif year:
                conds.append("de.date LIKE ?")
                params.append(f"{year}-%")
        if id_slug:
            conds.append("mc.id_slug = ?")
            params.append(id_slug)
        where = (" WHERE " + " AND ".join(conds)) if conds else ""

        base_sql = (
            f"FROM {TABLE_POWER_ENERGY_DAILY} de "
            f"INNER JOIN {TABLE_POWER_METER_CONFIGS} mc ON de.entity_id = mc.entity_id "
            f"{where}"
        )
        order_sql = f"de.date {order.upper()}, de.entity_id ASC"

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            total = conn.execute(f"SELECT COUNT(*) {base_sql}", params).fetchone()[0]
            sql = (
                f"SELECT de.entity_id AS entity_id, "
                f"  COALESCE(NULLIF(mc.device_name, ''), de.device_name, '') AS device_name, "
                f"  COALESCE(NULLIF(mc.room, ''), de.room, '') AS room, "
                f"  de.date AS date, de.kwh AS kwh, mc.id_slug AS id_slug, "
                f"  COALESCE(NULLIF(de.daily_entity_id, ''), mc.daily_entity_id, '') AS daily_entity_id "
                f"{base_sql} ORDER BY {order_sql}"
            )
            binds = list(params)
            if limit > 0:
                sql += " LIMIT ? OFFSET ?"
                binds += [limit, offset]
            rows = conn.execute(sql, binds).fetchall()
        finally:
            conn.close()

        out = []
        for r in rows:
            try:
                kwh = round(float(r["kwh"] or 0), 4)
            except (TypeError, ValueError):
                kwh = None
            out.append({
                "entity_id": r["entity_id"] or "",
                "device_name": r["device_name"] or "",
                "room": r["room"] or "",
                "date": r["date"] or "",
                "kwh": kwh,
                "id_slug": r["id_slug"] or "",
                "daily_entity_id": r["daily_entity_id"] or "",
            })
        return {"count": total, "rows": out}

    def _query_device_summary(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        room = params["room"]

        if not entity_id and not room:
            raise ValueError("entity_id 或 room 至少需要一个")

        date = params["date"]
        month = params["month"]
        year = params["year"]
        start = params["start"]
        end = params["end"]

        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row   # 汇总结果按字段名取值（避免 tuple 索引报错）
        try:
            conditions = []
            sql_params: list = []
            if entity_id:
                conditions.append("entity_id = ?")
                sql_params.append(entity_id)
            if room:
                conditions.append("room = ?")
                sql_params.append(room)
            where_clause = " AND ".join(conditions)

            # start/end 区间优先（比 date/month/year 更细粒度）
            if start or end:
                range_conds, range_params = self._build_on_time_range(start, end)
                return self._calc_device_summary_by_range(
                    conn, where_clause, sql_params, range_conds, range_params
                )

            # 确定时间匹配模式（date/month/year）
            if date:
                pattern = f"{date}%"
            elif month:
                pattern = f"{month}-%"
            elif year:
                pattern = f"{year}-%"
            else:
                pattern = "%"  # 全部累计
            return self._calc_device_summary_by_where(conn, where_clause, sql_params, pattern)
        finally:
            conn.close()

    @staticmethod
    def _build_device_user_where(params: dict, user_name: str, mode: str) -> tuple:
        """构建设备用户维度的 WHERE 条件。

        params: _extract_params 的结果（含 entity_id/room/date/month/year）
        user_name: 用户过滤值（空串则不按用户过滤）
        mode: 'on'/'off'/'both'/'none' —— 决定用户字段匹配方式
        返回 (conditions, sql_params, pattern)
        """
        conditions: list = []
        sql_params: list = []
        if params.get("entity_id"):
            conditions.append("entity_id = ?")
            sql_params.append(params["entity_id"])
        if params.get("room"):
            conditions.append("room = ?")
            sql_params.append(params["room"])
        if user_name:
            if mode == "on":
                conditions.append("on_user = ?")
                sql_params.append(user_name)
            elif mode == "off":
                conditions.append("off_user = ?")
                sql_params.append(user_name)
            elif mode == "both":
                conditions.append("(on_user = ? OR off_user = ?)")
                sql_params += [user_name, user_name]
        if params.get("date"):
            pattern = f'{params["date"]}%'
        elif params.get("month"):
            pattern = f'{params["month"]}-%'
        elif params.get("year"):
            pattern = f'{params["year"]}-%'
        else:
            pattern = "%"
        return conditions, sql_params, pattern

    def _query_device_users_list(self, db_path: str, request: web.Request) -> dict:
        """列出所有操作过设备的用户（on_user ∪ off_user 去重）。
        每个用户一行：on_count（开启次数）、off_count（关闭次数）、
        total_count（参与次数=on+off）、entity_count（涉及设备数）。
        支持可选 date/month/year/room 过滤。
        """
        params = self._extract_params(request)
        conditions, sql_params, pattern = self._build_device_user_where(params, "", "none")
        where_clause = " AND ".join(conditions) if conditions else "1=1"

        conn = _connect_ro(db_path, timeout=30)
        try:
            rows = conn.execute(
                f"SELECT user, "
                f"  SUM(on_cnt) AS on_count, "
                f"  SUM(off_cnt) AS off_count, "
                f"  SUM(on_cnt) + SUM(off_cnt) AS total_count, "
                f"  COUNT(DISTINCT entity_id) AS entity_count "
                f"FROM ( "
                f"  SELECT on_user AS user, 1 AS on_cnt, 0 AS off_cnt, entity_id "
                f"    FROM {TABLE_DEVICE_HISTORY} "
                f"    WHERE {where_clause} AND on_time LIKE ? AND on_user != '' "
                f"  UNION ALL "
                f"  SELECT off_user AS user, 0 AS on_cnt, 1 AS off_cnt, entity_id "
                f"    FROM {TABLE_DEVICE_HISTORY} "
                f"    WHERE {where_clause} AND on_time LIKE ? AND off_user != '' "
                f") "
                f"GROUP BY user "
                f"ORDER BY total_count DESC",
                (*sql_params, pattern, *sql_params, pattern),
            ).fetchall()
            users = [dict(r) for r in rows]
            total_users = len(users)
            total_actions = sum((u["on_count"] or 0) + (u["off_count"] or 0) for u in users)
            return {"users": users, "total_users": total_users, "total_actions": total_actions}
        finally:
            conn.close()

    def _query_device_user_history(self, db_path: str, request: web.Request) -> dict:
        """按用户查设备使用记录（匹配 on_user 或 off_user）。
        参数：user_name（必填）、direction=on|off|both（默认 both）、
             date/month/year/room/entity_id/limit。
        每条记录标注 matched（on/off）指明匹配到开启还是关闭字段。
        """
        params = self._extract_params(request)
        user_name = (request.query.get("user_name") or "").strip()
        if not user_name:
            raise ValueError("user_name 必填")
        direction = (request.query.get("direction") or "both").strip().lower()
        if direction not in ("on", "off", "both"):
            direction = "both"
        limit = params["limit"] or 200

        conditions, sql_params, pattern = self._build_device_user_where(params, user_name, direction)
        conditions.append("on_time LIKE ?")
        sql_params.append(pattern)
        where_clause = " AND ".join(conditions)

        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT * FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE {where_clause} ORDER BY on_time DESC LIMIT ?",
                (*sql_params, limit),
            ).fetchall()
            records = []
            for row in rows:
                d = dict(row)
                # 标注该记录匹配到的用户方向
                if direction == "on":
                    d["matched"] = "on"
                elif direction == "off":
                    d["matched"] = "off"
                else:
                    d["matched"] = "on" if d.get("on_user") == user_name else "off"
                records.append(d)
            self._parse_records_state_attr(records)
            return {"user_name": user_name, "direction": direction, "count": len(records), "records": records}
        finally:
            conn.close()

    def _query_device_user_summary(self, db_path: str, request: web.Request) -> dict:
        """按用户汇总（device_history 的 on_user/off_user）。
        每个用户一行：on_count（开启次数）、off_count（关闭次数）、
        total_count、entity_count、total_energy、total_duration。
        支持可选 user_name 过滤、date/month/year/room 过滤。
        """
        params = self._extract_params(request)
        user_name = (request.query.get("user_name") or "").strip()
        conditions, sql_params, pattern = self._build_device_user_where(params, user_name, "both")
        where_clause = " AND ".join(conditions) if conditions else "1=1"

        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT user, "
                f"  SUM(on_cnt) AS on_count, "
                f"  SUM(off_cnt) AS off_count, "
                f"  SUM(on_cnt) + SUM(off_cnt) AS total_count, "
                f"  COUNT(DISTINCT entity_id) AS entity_count, "
                f"  COALESCE(SUM(energy), 0) AS total_energy, "
                f"  COALESCE(SUM(duration), 0) AS total_duration "
                f"FROM ( "
                f"  SELECT on_user AS user, 1 AS on_cnt, 0 AS off_cnt, "
                f"         entity_id, energy_consumed AS energy, duration "
                f"    FROM {TABLE_DEVICE_HISTORY} "
                f"    WHERE {where_clause} AND on_time LIKE ? AND on_user != '' "
                f"  UNION ALL "
                f"  SELECT off_user AS user, 0 AS on_cnt, 1 AS off_cnt, "
                f"         entity_id, energy_consumed AS energy, duration "
                f"    FROM {TABLE_DEVICE_HISTORY} "
                f"    WHERE {where_clause} AND on_time LIKE ? AND off_user != '' "
                f") "
                f"GROUP BY user "
                f"ORDER BY total_count DESC",
                (*sql_params, pattern, *sql_params, pattern),
            ).fetchall()
            users = []
            for r in rows:
                d = dict(r)
                d["total_energy"] = round(d.get("total_energy") or 0, 2)
                d["total_duration"] = round(d.get("total_duration") or 0, 0)
                users.append(d)
            total_users = len(users)
            total_actions = sum((u["on_count"] or 0) + (u["off_count"] or 0) for u in users)
            return {"users": users, "total_users": total_users, "total_actions": total_actions}
        finally:
            conn.close()

    def _query_device_on_user_history(self, db_path: str, request: web.Request) -> dict:
        """只看开启用户维度：查 on_user 非空（或指定 user_name）的设备开启记录。"""
        params = self._extract_params(request)
        user_name = (request.query.get("user_name") or "").strip()
        limit = params["limit"] or 200
        conditions, sql_params, pattern = self._build_device_user_where(params, user_name, "on")
        conditions.append("on_time LIKE ?")
        sql_params.append(pattern)
        where_clause = " AND ".join(conditions)

        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT * FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE {where_clause} ORDER BY on_time DESC LIMIT ?",
                (*sql_params, limit),
            ).fetchall()
            records = [dict(r) for r in rows]
            self._parse_records_state_attr(records)
            # 用户下拉候选：该维度下出现过的开启用户
            user_conds, user_params, _p = self._build_device_user_where(params, "", "none")
            user_where = " AND ".join(user_conds) if user_conds else "1=1"
            users = [r["user"] for r in conn.execute(
                f"SELECT DISTINCT on_user AS user FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE {user_where} AND on_time LIKE ? AND on_user != '' ORDER BY user",
                (*user_params, pattern),
            ).fetchall()]
            return {"user_name": user_name, "count": len(records), "users": users, "records": records}
        finally:
            conn.close()

    def _query_device_off_user_history(self, db_path: str, request: web.Request) -> dict:
        """只看关闭用户维度：查 off_user 非空（或指定 user_name）的设备关闭记录。"""
        params = self._extract_params(request)
        user_name = (request.query.get("user_name") or "").strip()
        limit = params["limit"] or 200
        conditions, sql_params, pattern = self._build_device_user_where(params, user_name, "off")
        conditions.append("on_time LIKE ?")
        sql_params.append(pattern)
        where_clause = " AND ".join(conditions)

        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT * FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE {where_clause} ORDER BY on_time DESC LIMIT ?",
                (*sql_params, limit),
            ).fetchall()
            records = [dict(r) for r in rows]
            self._parse_records_state_attr(records)
            user_conds, user_params, _p = self._build_device_user_where(params, "", "none")
            user_where = " AND ".join(user_conds) if user_conds else "1=1"
            users = [r["user"] for r in conn.execute(
                f"SELECT DISTINCT off_user AS user FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE {user_where} AND on_time LIKE ? AND off_user != '' ORDER BY user",
                (*user_params, pattern),
            ).fetchall()]
            return {"user_name": user_name, "count": len(records), "users": users, "records": records}
        finally:
            conn.close()

    def _query_device_user_by_date(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        room = params["room"]
        date = params["date"]
        if not entity_id and not room:
            raise ValueError("entity_id 与 room 至少提供一个")
        if not date:
            raise ValueError("date 必填（格式 YYYY-MM-DD）")
        user_name = (request.query.get("user_name") or "").strip()
        limit = params["limit"] or 200

        pattern = f"{date}%"
        # 用户过滤：指定 user_name 时按 on_user/off_user 精确匹配；否则取任意非空用户
        if user_name:
            user_cond = "(on_user = ? OR off_user = ?)"
            user_params = [user_name, user_name]
        else:
            user_cond = "(on_user != '' OR off_user != '')"
            user_params = []
        # entity_id 与 room 过滤（二选一，可同时传）
        conds = []
        cond_params = []
        if entity_id:
            conds.append("entity_id = ?")
            cond_params.append(entity_id)
        if room:
            conds.append("room = ?")
            cond_params.append(room)
        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT * FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE {' AND '.join(conds)} AND on_time LIKE ? AND {user_cond} "
                f"ORDER BY on_time ASC LIMIT ?",
                (*cond_params, pattern, *user_params, limit),
            ).fetchall()
            records = [dict(r) for r in rows]
            self._parse_records_state_attr(records)
            return {
                "entity_id": entity_id,
                "room": room,
                "date": date,
                "user_name": user_name,
                "count": len(records),
                "records": records,
            }
        finally:
            conn.close()

    def _query_device_user_by_month(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        room = params["room"]
        month = params["month"]
        if not entity_id and not room:
            raise ValueError("entity_id 与 room 至少提供一个")
        if not month:
            raise ValueError("month 必填（格式 YYYY-MM）")
        user_name = (request.query.get("user_name") or "").strip()
        limit = params["limit"] or 500

        pattern = f"{month}-%"
        # 用户过滤：指定 user_name 时按 on_user/off_user 精确匹配；否则取任意非空用户
        if user_name:
            user_cond = "(on_user = ? OR off_user = ?)"
            user_params = [user_name, user_name]
        else:
            user_cond = "(on_user != '' OR off_user != '')"
            user_params = []
        # entity_id 与 room 过滤（二选一，可同时传）
        conds = []
        cond_params = []
        if entity_id:
            conds.append("entity_id = ?")
            cond_params.append(entity_id)
        if room:
            conds.append("room = ?")
            cond_params.append(room)
        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT * FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE {' AND '.join(conds)} AND on_time LIKE ? AND {user_cond} "
                f"ORDER BY on_time ASC LIMIT ?",
                (*cond_params, pattern, *user_params, limit),
            ).fetchall()
            records = [dict(r) for r in rows]
            self._parse_records_state_attr(records)
            return {
                "entity_id": entity_id,
                "room": room,
                "month": month,
                "user_name": user_name,
                "count": len(records),
                "records": records,
            }
        finally:
            conn.close()

    def _query_device_user_month_dates(self, db_path: str, request: web.Request) -> dict:
        params = self._extract_params(request)
        entity_id = params["entity_id"]
        room = params["room"]
        month = params["month"]
        if not entity_id and not room:
            raise ValueError("entity_id 与 room 至少提供一个")
        if not month:
            raise ValueError("month 必填（格式 YYYY-MM）")
        user_name = (request.query.get("user_name") or "").strip()

        pattern = f"{month}-%"
        # 用户过滤：指定 user_name 时按 on_user/off_user 精确匹配；否则取任意非空用户
        if user_name:
            user_cond = "(on_user = ? OR off_user = ?)"
            user_params = [user_name, user_name]
        else:
            user_cond = "(on_user != '' OR off_user != '')"
            user_params = []
        # entity_id 与 room 过滤（二选一，可同时传）
        conds = []
        cond_params = []
        if entity_id:
            conds.append("entity_id = ?")
            cond_params.append(entity_id)
        if room:
            conds.append("room = ?")
            cond_params.append(room)
        conn = _connect_ro(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT SUBSTR(on_time, 1, 10) AS date, COUNT(*) AS count "
                f"FROM {TABLE_DEVICE_HISTORY} "
                f"WHERE {' AND '.join(conds)} AND on_time LIKE ? AND {user_cond} "
                f"GROUP BY SUBSTR(on_time, 1, 10) "
                f"ORDER BY date",
                (*cond_params, pattern, *user_params),
            ).fetchall()
            dates = [dict(r) for r in rows]
            total = sum((d["count"] or 0) for d in dates)
            return {
                "entity_id": entity_id,
                "room": room,
                "month": month,
                "user_name": user_name,
                "day_count": len(dates),
                "total": total,
                "dates": dates,
            }
        finally:
            conn.close()

    def _query_device_data_periods(self, db_path: str, request: web.Request) -> dict:
        return self._query_data_periods(db_path, request, kind="device")

    @staticmethod
    def _calc_device_summary_by_where(conn: sqlite3.Connection, where_clause: str, where_params: list, pattern: str) -> dict:
        """计算设备汇总：通过自定义 WHERE 条件过滤（支持 entity_id 和 room 组合）。

        注意：不依赖调用方连接设置，内部统一启用 Row 工厂，
        否则无 row_factory 的连接会返回 tuple，row["xx"] 将报
        TypeError: tuple indices must be integers or slices, not str。
        """
        if conn.row_factory is not sqlite3.Row:
            conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT COUNT(*) AS on_count, "
            f"  COALESCE(SUM(energy_consumed), 0) AS total_energy, "
            f"  COALESCE(SUM(duration), 0) AS total_duration "
            f"FROM {TABLE_DEVICE_HISTORY} "
            f"WHERE {where_clause} AND on_time LIKE ? "
            f"  AND off_time != '' AND off_time IS NOT NULL",
            (*where_params, pattern),
        )
        row = cursor.fetchone()
        if row:
            return {
                "on_count": row["on_count"],
                "total_energy": round(row["total_energy"], 2),
                "total_duration": round(row["total_duration"], 0),
            }
        return {"on_count": 0, "total_energy": 0, "total_duration": 0}

    def _calc_device_summary_by_range(
        self, conn: sqlite3.Connection,
        where_clause: str, where_params: list,
        range_conds: list[str], range_params: list,
    ) -> dict:
        """计算设备汇总：区间（on_time >=/<）过滤版本。

        同 _calc_device_summary_by_where：内部统一启用 Row 工厂，避免依赖调用方设置。
        """
        if conn.row_factory is not sqlite3.Row:
            conn.row_factory = sqlite3.Row
        full_conds = f"{where_clause} AND " + " AND ".join(range_conds) if range_conds else where_clause
        cursor = conn.execute(
            f"SELECT COUNT(*) AS on_count, "
            f"  COALESCE(SUM(energy_consumed), 0) AS total_energy, "
            f"  COALESCE(SUM(duration), 0) AS total_duration "
            f"FROM {TABLE_DEVICE_HISTORY} "
            f"WHERE {full_conds} AND off_time != '' AND off_time IS NOT NULL",
            (*where_params, *range_params),
        )
        row = cursor.fetchone()
        if row:
            return {
                "on_count": row["on_count"],
                "total_energy": round(row["total_energy"], 2),
                "total_duration": round(row["total_duration"], 0),
            }
        return {"on_count": 0, "total_energy": 0, "total_duration": 0}
