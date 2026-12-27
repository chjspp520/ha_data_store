"""用电计量查询 Mixin（原 QueryView 的 electricity_standard / pwr_* 方法）。"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime

from aiohttp import web

from ...core.security import db as _sec_db
from .power_center import (
    compute_power_breakdown_sync,
    compute_power_calendar_sync,
    compute_power_dashboard_sync,
    compute_power_meta_sync,
    compute_power_periods_sync,
    compute_power_query_sync,
    compute_power_reconcile_sync,
)

_LOGGER = logging.getLogger(__name__)

_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe_power_table(raw: object, default: str) -> str:
    """校验电费查询的表名参数：白名单正则 + 拒绝内部表；空串回退默认表。

    旧实现把 day_table/month_table/year_table 直接拼进 f-string SQL，可经
    子查询/UNION 注入读取内部表（api_settings / api_keys 等），必须走本函数。
    """
    name = str(raw or "").strip()
    if not name:
        return default
    if not _TABLE_RE.fullmatch(name):
        raise ValueError(
            f"表名不合法：{name[:60]}（只允许字母/数字/下划线，且不能以数字开头）"
        )
    try:
        _sec_db.assert_user_table(name)
    except ValueError:
        raise ValueError(f"表 {name[:60]} 不允许用于电费查询") from None
    return name


class PowerQueryMixin:
    """用电计量查询方法；由 QueryView 继承。"""

    def _query_electricity_standard(self, db_path: str, request: web.Request) -> dict:
        """返回标准电费数据，包含 state、attributes（daylist/monthlist/yearlist/计费标准等）。"""
        entity_id = request.query.get("entity_id", "").strip()
        if not entity_id:
            raise ValueError("electricity_standard 需要 entity_id 参数")

        day_table = _safe_power_table(
            request.query.get("day_table", "attr_ele_day"), "attr_ele_day")
        month_table = _safe_power_table(
            request.query.get("month_table", "attr_ele_month"), "attr_ele_month")
        year_table = _safe_power_table(
            request.query.get("year_table", "attr_ele_year"), "attr_ele_year")

        # ★ translated 字段来源：默认 dayEleCost，可通过参数指定任意字段
        translated_field = request.query.get("translated_field", "dayEleCost").strip()

        try:
            day_limit = int(request.query.get("day_limit", "0").strip())
        except ValueError:
            day_limit = 0
        try:
            month_limit = int(request.query.get("month_limit", "0").strip())
        except ValueError:
            month_limit = 0
        try:
            year_limit = int(request.query.get("year_limit", "0").strip())
        except ValueError:
            year_limit = 0

        debug = request.query.get("debug", "").strip().lower() in ("true", "1", "yes")

        conn = _sec_db.connect_query_only(db_path, timeout=30)
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.row_factory = sqlite3.Row

            # ---- 辅助：获取表的列名 ----
            def _get_columns(tbl_name: str) -> list[str]:
                try:
                    info = conn.execute(f"PRAGMA table_info({tbl_name})").fetchall()
                    return [row[1] for row in info]
                except Exception:
                    return []

            # ---- 1. 从日表获取最新一条记录（按 day 降序，获取最新日期的数据） ----
            table_missing = False
            try:
                cursor = conn.execute(
                    f"SELECT * FROM {day_table} WHERE entity_id = ? ORDER BY day DESC LIMIT 1",
                    (entity_id,),
                )
                latest_row = cursor.fetchone()
            except Exception:
                latest_row = None
                table_missing = True

            if table_missing:
                raise ValueError(f"表 {day_table} 不存在，请检查表名是否正确（属性表通常带 attr_ 前缀，如 attr_ele_day）")

            if not latest_row:
                raise ValueError(f"在表 {day_table} 中未找到 entity_id={entity_id} 的记录，请确认实体ID和表名是否正确")

            latest = dict(latest_row)

            # ---- 2. 单独获取有计费标准数据的最新记录 ----
            # 日表的最新记录可能计费标准字段为空，需要找有计费标准数据的最新记录
            billing_prefix = "计费标准_"
            day_columns = _get_columns(day_table)
            billing_columns = [c for c in day_columns if c.startswith(billing_prefix)]

            billing_latest = {}
            if billing_columns:
                # 构建：至少一个计费标准字段非空的查询
                billing_non_empty_conditions = " OR ".join(
                    f"({c} IS NOT NULL AND {c} != '')" for c in billing_columns
                )
                try:
                    cursor = conn.execute(
                        f"SELECT * FROM {day_table} WHERE entity_id = ? "
                        f"AND ({billing_non_empty_conditions}) "
                        f"ORDER BY day DESC LIMIT 1",
                        (entity_id,),
                    )
                    billing_row = cursor.fetchone()
                    if billing_row:
                        billing_latest = dict(billing_row)
                except Exception as exc:
                    _LOGGER.debug("http_api.py:8074 忽略异常: %s", exc)

            # 如果找到了有计费标准的记录，用它覆盖计费标准相关字段
            billing_source = billing_latest if billing_latest else latest

            # ---- 3. 构建 state 和时间戳 ----
            raw_value = str(latest.get(translated_field, "")) if translated_field else ""
            updated_at = latest.get("updated_at", "")
            last_changed = updated_at
            last_updated = updated_at
            if updated_at:
                try:
                    dt = datetime.strptime(updated_at, "%Y-%m-%d %H:%M:%S")
                    iso = dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
                    last_changed = iso
                    last_updated = iso
                except (ValueError, TypeError) as exc:
                    _LOGGER.debug("http_api.py:8091 忽略异常: %s", exc)

            # ---- 4. 构建 daylist ----
            daylist = []
            try:
                day_sql = (
                    f"SELECT day, dayEleNum, dayEleCost, dayTPq, dayPPq, dayNPq, dayVPq "
                    f"FROM {day_table} WHERE entity_id = ? ORDER BY day DESC"
                )
                day_params: list = [entity_id]
                if day_limit > 0:
                    day_sql += " LIMIT ?"
                    day_params.append(day_limit)
                cursor = conn.execute(day_sql, day_params)
                for row in cursor.fetchall():
                    daylist.append(dict(row))
            except Exception as exc:
                _LOGGER.debug("http_api.py:8108 忽略异常: %s", exc)

            # ---- 5. 构建 monthlist ----
            monthlist = []
            month_error = None
            actual_month_table = month_table
            try:
                month_sql = (
                    f"SELECT month, monthEleNum, monthEleCost, monthTPq, monthPPq, monthNPq, monthVPq "
                    f"FROM {month_table} WHERE entity_id = ? ORDER BY month DESC"
                )
                month_params: list = [entity_id]
                if month_limit > 0:
                    month_sql += " LIMIT ?"
                    month_params.append(month_limit)
                cursor = conn.execute(month_sql, month_params)
                for row in cursor.fetchall():
                    monthlist.append(dict(row))
            except Exception:
                # 尝试去掉或加上 attr_ 前缀
                fallback = month_table.replace("attr_", "", 1) if month_table.startswith("attr_") else f"attr_{month_table}"
                try:
                    fallback = _safe_power_table(fallback, month_table)
                    month_sql = (
                        f"SELECT month, monthEleNum, monthEleCost, monthTPq, monthPPq, monthNPq, monthVPq "
                        f"FROM {fallback} WHERE entity_id = ? ORDER BY month DESC"
                    )
                    month_params: list = [entity_id]
                    if month_limit > 0:
                        month_sql += " LIMIT ?"
                        month_params.append(month_limit)
                    cursor = conn.execute(month_sql, month_params)
                    for row in cursor.fetchall():
                        monthlist.append(dict(row))
                    actual_month_table = fallback
                except Exception:
                    month_error = f"表 {month_table} 查询失败"

            # ---- 6. 构建 yearlist ----
            yearlist = []
            year_error = None
            actual_year_table = year_table
            try:
                year_sql = (
                    f"SELECT year, yearEleNum, yearEleCost, yearTPq, yearPPq, yearNPq, yearVPq "
                    f"FROM {year_table} WHERE entity_id = ? ORDER BY year DESC"
                )
                year_params: list = [entity_id]
                if year_limit > 0:
                    year_sql += " LIMIT ?"
                    year_params.append(year_limit)
                cursor = conn.execute(year_sql, year_params)
                for row in cursor.fetchall():
                    yearlist.append(dict(row))
            except Exception:
                # 尝试去掉或加上 attr_ 前缀
                fallback = year_table.replace("attr_", "", 1) if year_table.startswith("attr_") else f"attr_{year_table}"
                try:
                    fallback = _safe_power_table(fallback, year_table)
                    year_sql = (
                        f"SELECT year, yearEleNum, yearEleCost, yearTPq, yearPPq, yearNPq, yearVPq "
                        f"FROM {fallback} WHERE entity_id = ? ORDER BY year DESC"
                    )
                    year_params: list = [entity_id]
                    if year_limit > 0:
                        year_sql += " LIMIT ?"
                        year_params.append(year_limit)
                    cursor = conn.execute(year_sql, year_params)
                    for row in cursor.fetchall():
                        yearlist.append(dict(row))
                    actual_year_table = fallback
                except Exception:
                    year_error = f"表 {year_table} 查询失败"

            # ---- 7. 构建 计费标准（从有计费标准数据的最新记录） ----
            billing_standard = {}
            # 优先从独立列读取（旧方式：计费标准_xxx 列）
            for key, value in billing_source.items():
                if key.startswith(billing_prefix):
                    sub_key = key[len(billing_prefix):]
                    if value is not None and str(value).strip() != "":
                        billing_standard[sub_key] = value

            # 如果独立列无数据，尝试从 extra_json 列读取（新方式：JSON 节点）
            if not billing_standard:
                extra_json_str = billing_source.get("extra_json", "")
                if extra_json_str:
                    try:
                        extra_json_data = json.loads(extra_json_str)
                        if isinstance(extra_json_data, dict) and "计费标准" in extra_json_data:
                            billing_val = extra_json_data["计费标准"]
                            if isinstance(billing_val, dict):
                                billing_standard = billing_val
                    except (json.JSONDecodeError, TypeError) as exc:
                        _LOGGER.debug("http_api.py:8200 忽略异常: %s", exc)

            # 如果最新行无计费标准，查找有 extra_json 计费标准数据的最新记录
            if not billing_standard:
                try:
                    # 查找 extra_json 中包含"计费标准"的最新记录
                    cursor = conn.execute(
                        f"SELECT * FROM {day_table} WHERE entity_id = ? "
                        f"AND extra_json LIKE '%计费标准%' "
                        f"ORDER BY day DESC LIMIT 1",
                        (entity_id,),
                    )
                    extra_billing_row = cursor.fetchone()
                    if extra_billing_row:
                        extra_json_str = dict(extra_billing_row).get("extra_json", "")
                        if extra_json_str:
                            try:
                                extra_json_data = json.loads(extra_json_str)
                                if isinstance(extra_json_data, dict) and "计费标准" in extra_json_data:
                                    billing_val = extra_json_data["计费标准"]
                                    if isinstance(billing_val, dict):
                                        billing_standard = billing_val
                            except (json.JSONDecodeError, TypeError) as exc:
                                _LOGGER.debug("http_api.py:8223 忽略异常: %s", exc)
                except Exception as exc:
                    _LOGGER.debug("http_api.py:8225 忽略异常: %s", exc)

            # ---- 8. 构建返回结果（直接返回扁平 attributes，不嵌套 state/attributes） ----
            result = {
                "translated": raw_value if raw_value else "",
                "raw": raw_value,
                "last_changed": last_changed,
                "last_updated": last_updated,
                "日均消费": billing_source.get("日均消费"),
                "剩余天数": billing_source.get("剩余天数"),
                "预付费": billing_source.get("预付费"),
                "date": billing_source.get("date"),
                "daylist": daylist,
                "monthlist": monthlist,
                "yearlist": yearlist,
            }

            if billing_standard:
                result["计费标准"] = billing_standard

            if billing_source.get("数据源") is not None and str(billing_source["数据源"]).strip() != "":
                result["数据源"] = billing_source["数据源"]
            if billing_source.get("最后同步日期") is not None and str(billing_source["最后同步日期"]).strip() != "":
                result["最后同步日期"] = billing_source["最后同步日期"]

            result["unit_of_measurement"] = "元"
            result["icon"] = "mdi:flash"
            if billing_source.get("name"):
                result["friendly_name"] = billing_source["name"]

            # 警告信息
            warnings = []
            if month_error:
                warnings.append(month_error)
            if year_error:
                warnings.append(year_error)
            if warnings:
                result["warnings"] = warnings

            # debug 模式：返回诊断信息
            if debug:
                extra_json_val = latest.get("extra_json", "")
                extra_json_parsed = None
                if extra_json_val:
                    try:
                        extra_json_parsed = list(json.loads(extra_json_val).keys()) if extra_json_val else None
                    except Exception as exc:
                        _LOGGER.debug("http_api.py:8272 忽略异常: %s", exc)
                result["_debug"] = {
                    "day_table": day_table,
                    "day_columns": day_columns,
                    "billing_columns": billing_columns,
                    "latest_record_keys": list(latest.keys()),
                    "latest_has_billing": any(
                        v is not None and str(v).strip() != ""
                        for k, v in latest.items() if k.startswith(billing_prefix)
                    ),
                    "latest_extra_json_nodes": extra_json_parsed,
                    "billing_standard_source": "columns" if any(k.startswith(billing_prefix) for k in billing_source if billing_source.get(k)) else "extra_json",
                    "billing_source_from": "billing_latest" if billing_latest else "latest",
                    "billing_latest_has_data": bool(billing_latest),
                    "month_table_actual": actual_month_table,
                    "year_table_actual": actual_year_table,
                    "monthlist_count": len(monthlist),
                    "yearlist_count": len(yearlist),
                }

            return result
        finally:
            conn.close()

    @staticmethod
    def _power_common(request: web.Request) -> dict:
        """电力接口公共参数（表名可配、全屋实体可配）。"""
        q = request.query
        return {
            "day_table": (q.get("day_table", "") or "").strip(),
            "month_table": (q.get("month_table", "") or "").strip(),
            "year_table": (q.get("year_table", "") or "").strip(),
            "env_entity": (q.get("env_entity", "") or "").strip(),
            "room": (q.get("room", "") or "").strip(),
            "entity_id": (q.get("entity_id", "") or "").strip(),
            "year": (q.get("year", "") or "").strip(),
            "month": (q.get("month", "") or "").strip(),
            "date": (q.get("date", "") or "").strip(),
        }

    def _query_power_meta(self, db_path: str, request: web.Request) -> dict:
        """数据源探测。参数：day_table/month_table/year_table/entity_id/env_entity/room"""
        p = self._power_common(request)
        return compute_power_meta_sync(
            db_path,
            day_table=p["day_table"],
            month_table=p["month_table"],
            year_table=p["year_table"],
            entity_id=p["entity_id"],
            env_entity=p["env_entity"],
            room=p["room"],
        )

    def _query_power_dashboard(self, db_path: str, request: web.Request) -> dict:
        """下钻主查询。参数：level/year/month/date/room/entity_id/source/表名/top/parts"""
        p = self._power_common(request)
        q = request.query
        try:
            top = int((q.get("top", "20") or "20").strip())
        except ValueError:
            top = 20
        return compute_power_dashboard_sync(
            db_path,
            level=(q.get("level", "day") or "day").strip(),
            year=p["year"],
            month=p["month"],
            date=p["date"],
            room=p["room"],
            entity_id=p["entity_id"],
            source=(q.get("source", "auto") or "auto").strip(),
            day_table=p["day_table"],
            month_table=p["month_table"],
            year_table=p["year_table"],
            env_entity=p["env_entity"],
            top=top,
            parts=(q.get("parts", "") or "").strip(),
        )

    def _query_power_breakdown(self, db_path: str, request: web.Request) -> dict:
        """维度明细。参数：group_by=room|device|room_device + level/周期/start/end/room/entity_id/limit"""
        p = self._power_common(request)
        q = request.query
        try:
            limit = int((q.get("limit", "0") or "0").strip())
        except ValueError:
            limit = 0
        return compute_power_breakdown_sync(
            db_path,
            group_by=(q.get("group_by", "room") or "room").strip(),
            level=(q.get("level", "month") or "month").strip(),
            year=p["year"],
            month=p["month"],
            date=p["date"],
            start=(q.get("start", "") or "").strip(),
            end=(q.get("end", "") or "").strip(),
            room=p["room"],
            entity_id=p["entity_id"],
            limit=limit,
            day_table=p["day_table"],
            month_table=p["month_table"],
            year_table=p["year_table"],
            env_entity=p["env_entity"],
        )

    def _query_power_reconcile(self, db_path: str, request: web.Request) -> dict:
        """三源逐日对账。参数：start/end/days（默认最近 30 天）"""
        p = self._power_common(request)
        q = request.query
        try:
            days = int((q.get("days", "30") or "30").strip())
        except ValueError:
            days = 30
        return compute_power_reconcile_sync(
            db_path,
            start=(q.get("start", "") or "").strip(),
            end=(q.get("end", "") or "").strip(),
            day_table=p["day_table"],
            month_table=p["month_table"],
            year_table=p["year_table"],
            env_entity=p["env_entity"],
            days=days,
        )

    def _query_power_periods(self, db_path: str, request: web.Request) -> dict:
        """数据可用性。参数：level=year|month|day + year/month"""
        p = self._power_common(request)
        return compute_power_periods_sync(
            db_path,
            level=(request.query.get("level", "year") or "year").strip(),
            year=p["year"],
            month=p["month"],
            day_table=p["day_table"],
            env_entity=p["env_entity"],
        )

    def _query_power_calendar(self, db_path: str, request: web.Request) -> dict:
        """日历日值。参数：month(必填)/day_table/env_entity/room/include_device"""
        p = self._power_common(request)
        q = request.query
        include_device = (q.get("include_device", "1") or "1").strip().lower() not in ("0", "false", "no")
        return compute_power_calendar_sync(
            db_path,
            month=p["month"],
            day_table=p["day_table"],
            env_entity=p["env_entity"],
            room=p["room"],
            include_device=include_device,
        )

    def _query_power_query(self, db_path: str, request: web.Request) -> dict:
        """查询页：keyword 模糊 + 日期范围 + 房间/实体；给 entity_id 时附逐日趋势"""
        p = self._power_common(request)
        q = request.query
        try:
            limit = int((q.get("limit", "50") or "50").strip())
        except ValueError:
            limit = 50
        return compute_power_query_sync(
            db_path,
            keyword=(q.get("keyword", "") or "").strip(),
            start=(q.get("start", "") or "").strip(),
            end=(q.get("end", "") or "").strip(),
            room=p["room"],
            entity_id=p["entity_id"],
            limit=limit,
            day_table=p["day_table"],
            month_table=p["month_table"],
            year_table=p["year_table"],
            env_entity=p["env_entity"],
        )
