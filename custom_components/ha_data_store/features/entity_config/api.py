"""实体配置共享 HTTP 视图：实体配置 CRUD / 实体监控 / 实体状态 / 批量状态。"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import (
    CATEGORY_ATTRIBUTE,
    COLLECT_MODE_EVENT,
    COLLECT_MODE_POLL,
    DEFAULT_TIMEZONE,
    DOMAIN,
    TABLE_API_SOURCE_CONFIGS,
    TABLE_ATTR_TYPE_DEFS,
    TABLE_DEVICE_HISTORY,
    TABLE_ENTITY_CONFIGS,
    TABLE_EXPORT_CONFIGS,
    TABLE_FILE_SOURCE_CONFIGS,
    TABLE_PUSH_TARGETS,
    VALID_METRICS,
    get_attr_table_name,
    get_env_table_name,
)
from ...core.api_base import _BaseDBView, _get_local_iso, _safe_error
from ...core.utils.logger import get_logger as _log_local
from .service import flag_to_int, normalize_collect_time, normalize_collect_weekdays
from ..metrics.metrics import list_metrics_sync
from ..monitoring import refresh_monitored as _refresh_monitored
from ..recent_devices.recent_devices import compute_device_last_used_sync, get_window_days

_LOGGER = logging.getLogger(__name__)


class EntityConfigListView(_BaseDBView):
    """获取所有监控实体配置。"""

    url = "/api/ha_data_store/config"

    perm_group = "db_viewer"
    name = "api:ha_data_store:config_list"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path

        def _query() -> list[dict]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                from ..device.device_ui_config import ensure_device_ui_cols
                ensure_device_ui_cols(conn)
                cursor = conn.execute(
                    f"SELECT entity_id, enabled, category, metric_type, collect_interval, round_minute, "
                    f"  power_entity, power_rating, friendly_name, device_name, room, "
                    f"attr_type, collect_mode, collect_time, collect_weekdays, collect_on_start, "
                    f"  created_at, updated_at, decimal_places, "
                    f"on_values, off_values, state_change_mode, state_attr_path, power_live_entity, "
                    f"record_entity_state, state_attr_source_entity, state_attr_delay_sec, "
                    f"on_state_source_entity, on_state_delay_sec, "
                    f"off_state_source_entity, off_state_delay_sec, "
                    f"device_type, device_subtype, device_icon "
                    f"FROM {TABLE_ENTITY_CONFIGS} ORDER BY entity_id"
                )
                return [dict(row) for row in cursor.fetchall()]
            finally:
                conn.close()

        try:
            hass: HomeAssistant = request.app["hass"]
            if (resp := self._check_api_enabled(request)):
                return resp
            rows = await self._exec_in_executor(hass, _query)
            # 附加 HA 实时状态
            for row in rows:
                state_obj = hass.states.get(row["entity_id"])
                if state_obj:
                    row["status"] = "online" if state_obj.state not in ("unavailable", "unknown", None) else "unavailable"
                    row["state_label"] = state_obj.state
                else:
                    row["status"] = "offline"
                    row["state_label"] = "N/A"
                # 查询真实最后数据时间
                row["last_data_time"] = ""
            # 批量查询各实体的最后数据时间
            await self._exec_in_executor(hass, self._fill_last_data_times, rows, db_path)
            return self.json({"success": True, "data": rows})
        except Exception as exc:
            _LOGGER.exception("获取实体配置失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    @staticmethod
    def _fill_last_data_times(rows: list[dict], db_path: str) -> None:
        """为每个实体查询其在数据库中的最新数据时间。"""
        if not rows:
            return
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            for row in rows:
                eid = row.get("entity_id", "")
                cat = row.get("category", "")
                try:
                    if cat == "device":
                        r = conn.execute(
                            f"SELECT COALESCE(NULLIF(off_time,''), on_time) AS last_time "
                            f"FROM {TABLE_DEVICE_HISTORY} WHERE entity_id = ? "
                            f"ORDER BY id DESC LIMIT 1",
                            (eid,),
                        ).fetchone()
                        if r and r["last_time"]:
                            row["last_data_time"] = r["last_time"]
                    elif cat == "environment":
                        metric = row.get("metric_type", "")
                        if metric and metric in VALID_METRICS:
                            tbl = get_env_table_name(metric)
                            r = conn.execute(
                                f"SELECT MAX(datetime) AS last_time FROM {tbl} "
                                f"WHERE entity_id = ?",
                                (eid,),
                            ).fetchone()
                            if r and r["last_time"]:
                                row["last_data_time"] = r["last_time"]
                    elif cat == CATEGORY_ATTRIBUTE:
                        atype = row.get("attr_type", "")
                        if atype:
                            tbl = get_attr_table_name(atype)
                            r = conn.execute(
                                f"SELECT MAX(datetime) AS last_time FROM {tbl} "
                                f"WHERE entity_id = ?",
                                (eid,),
                            ).fetchone()
                            if r and r["last_time"]:
                                row["last_data_time"] = r["last_time"]
                except Exception as exc:
                    _LOGGER.debug("http_api.py:2853 忽略异常: %s", exc)
        finally:
            conn.close()


class EntityConfigView(_BaseDBView):
    """新增或修改监控实体配置（使用 ON CONFLICT 实现无感 upsert）。"""

    url = "/api/ha_data_store/config"

    perm_group = "db_edit"
    name = "api:ha_data_store:config_update"

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        tz = hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        entity_id = body.get("entity_id", "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "entity_id 不能为空"}, status_code=400)

        enabled = int(body.get("enabled", 1))
        category = body.get("category", "device")
        metric_type = body.get("metric_type", "")
        collect_interval = int(body.get("collect_interval", 30))
        round_minute = int(body.get("round_minute", 0))
        # 小数位数（传感器类采集用）：-2=未设置（默认最多3位）/ -1=不限 / 0~6=四舍五入到该位数
        has_decimal_places = "decimal_places" in body
        raw_decimal_places = body.get("decimal_places", -2)
        try:
            raw_decimal_places = int(raw_decimal_places) if raw_decimal_places not in (None, "") else -2
        except (TypeError, ValueError):
            raw_decimal_places = -2
        if raw_decimal_places < -2 or raw_decimal_places > 6:
            raw_decimal_places = -2
        power_entity = body.get("power_entity", "")
        power_rating = float(body.get("power_rating", 0))
        power_live_entity = str(body.get("power_live_entity", "") or "").strip()

        # ★ 用电量配置三选一：固定功率(W) / 实时功率实体(W) / 累计用电量实体(kWh)
        #   三者语义互斥，同时配会打架 → 归一化只留一个（固定功率 > 实时功率 > 累计电量）
        from ..device.device_ui_config import normalize_power_config
        power_rating, power_live_entity, power_entity, _power_conflict = normalize_power_config(
            power_rating, power_live_entity, power_entity,
        )
        friendly_name = body.get("friendly_name", "")
        device_name = body.get("device_name", "")
        room = body.get("room", "")
        now = _get_local_iso(tz)
        from ..device.device_ui_config import ensure_device_ui_cols, encode_values
        on_values = encode_values(body["on_values"]) if "on_values" in body else "[]"
        off_values = encode_values(body["off_values"]) if "off_values" in body else "[]"
        state_change_mode = int(body.get("state_change_mode", 0) or 0)
        state_attr_path = str(body.get("state_attr_path", "") or "").strip()
        # 勾选「记录实体值」→ 开关机记录写入 entity_state
        record_entity_state = int(body.get("record_entity_state", 0) or 0)
        # 三个记录字段各自的来源实体 + 延迟秒（留空 = 取设备自己）
        def _src_param(key: str) -> str:
            val = str(body.get(key, "") or "").strip()
            if val and not re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", val):
                raise ValueError(f"{key} 格式非法")
            return val

        def _delay_param(key: str) -> int:
            try:
                return max(0, min(3600, int(body.get(key, 0) or 0)))
            except (TypeError, ValueError):
                return 0

        state_attr_source_entity = _src_param("state_attr_source_entity")
        state_attr_delay_sec = _delay_param("state_attr_delay_sec")
        on_state_source_entity = _src_param("on_state_source_entity")
        on_state_delay_sec = _delay_param("on_state_delay_sec")
        off_state_source_entity = _src_param("off_state_source_entity")
        off_state_delay_sec = _delay_param("off_state_delay_sec")
        # 设备类型（大/小）：请求未带该键时保留旧值（向后兼容）；带了空串才清空
        has_device_type = "device_type" in body
        has_device_subtype = "device_subtype" in body
        raw_device_type = str(body.get("device_type") or "").strip()
        raw_device_subtype = str(body.get("device_subtype") or "").strip()
        has_device_icon = "device_icon" in body
        raw_device_icon = str(body.get("device_icon") or "").strip()
        # 空调(climate)有专用状态/属性快照逻辑：无论前端或 API 传什么，均强制清空这两组配置
        if entity_id.startswith("climate."):
            on_values, off_values = "[]", "[]"
            state_change_mode = 0
            state_attr_path = ""
            state_attr_source_entity = ""
            state_attr_delay_sec = 0
        # power_live_entity 已在上面声明并做过三选一归一化，这里不要重复赋值

        def _upsert() -> None:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                ensure_device_ui_cols(conn)
                # 检查是否已存在，保护 attr_type/collect_mode 不被覆盖
                row = conn.execute(
                    f"SELECT attr_type, collect_mode, device_type, device_subtype, device_icon, decimal_places, "
                    f"  collect_time, collect_weekdays, collect_on_start "
                    f"FROM {TABLE_ENTITY_CONFIGS} WHERE entity_id = ?",
                    (entity_id,),
                ).fetchone()
                existing_attr_type = row[0] if row else ""
                existing_collect_mode = row[1] if row else ""
                existing_device_type = str((row[2] if row else "") or "")
                existing_device_subtype = str((row[3] if row else "") or "")
                existing_device_icon = str((row[4] if row else "") or "")
                existing_decimal_places = int(row[5]) if row and row[5] is not None else -2
                existing_collect_time = str(row[6] if row and len(row) > 6 and row[6] is not None else "")
                existing_collect_weekdays = str(row[7] if row and len(row) > 7 and row[7] is not None else "")
                existing_collect_on_start = int(row[8] or 0) if row and len(row) > 8 else 0
                decimal_places_val = raw_decimal_places if has_decimal_places else existing_decimal_places
                device_type_val = raw_device_type if has_device_type else existing_device_type
                device_subtype_val = raw_device_subtype if has_device_subtype else existing_device_subtype
                device_icon_val = raw_device_icon if has_device_icon else existing_device_icon
                from ..device.device_types import (
                    normalize_device_icon, validate_device_type_pair,
                )
                device_type_val, device_subtype_val = validate_device_type_pair(
                    conn, device_type_val, device_subtype_val,
                )
                device_icon_val = normalize_device_icon(device_icon_val)

                # 请求没有传 attr_type 时保留旧值
                if "attr_type" not in body:
                    attr_type_val = existing_attr_type
                    collect_mode_val = existing_collect_mode
                    category_val = body.get("category", "device")
                    # 如果旧值是 attribute 类别，且请求也没说要改，保留
                    if not body.get("category") and row:
                        cat_row = conn.execute(
                            f"SELECT category FROM {TABLE_ENTITY_CONFIGS} WHERE entity_id = ?",
                            (entity_id,),
                        ).fetchone()
                        if cat_row and cat_row[0] == CATEGORY_ATTRIBUTE:
                            category_val = CATEGORY_ATTRIBUTE
                else:
                    attr_type_val = body.get("attr_type", "")
                    collect_mode_val = body.get("collect_mode", COLLECT_MODE_POLL)
                    category_val = body.get("category", "device")

                # 每日指定时间采集（collect_mode=daily）：未传的字段保留旧值，传了则规范化
                collect_time_val = (
                    normalize_collect_time(body.get("collect_time"))
                    if "collect_time" in body else existing_collect_time
                )
                collect_weekdays_val = (
                    normalize_collect_weekdays(body.get("collect_weekdays"))
                    if "collect_weekdays" in body else existing_collect_weekdays
                )
                collect_on_start_val = (
                    flag_to_int(body.get("collect_on_start"))
                    if "collect_on_start" in body else existing_collect_on_start
                )
                if collect_mode_val not in (COLLECT_MODE_POLL, COLLECT_MODE_EVENT, "daily"):
                    collect_mode_val = COLLECT_MODE_POLL
                if collect_mode_val == "daily" and not collect_time_val:
                    raise ValueError("每日指定时间模式（daily）必须填写采集时间（HH:MM，多个用逗号分隔）")

                conn.execute(
                    f"""
                    INSERT INTO {TABLE_ENTITY_CONFIGS}
                        (entity_id, enabled, category, metric_type, collect_interval, round_minute,
                         power_entity, power_rating, friendly_name, device_name, room,
                         attr_type, collect_mode, created_at, updated_at,
                         on_values, off_values, state_change_mode, state_attr_path, power_live_entity,
                         record_entity_state, state_attr_source_entity, state_attr_delay_sec,
                         on_state_source_entity, on_state_delay_sec,
                         off_state_source_entity, off_state_delay_sec,
                         device_type, device_subtype, device_icon, decimal_places,
                         collect_time, collect_weekdays, collect_on_start)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                            ?, ?, ?)
                    ON CONFLICT(entity_id, attr_type) DO UPDATE SET
                        enabled          = excluded.enabled,
                        category         = excluded.category,
                        metric_type      = excluded.metric_type,
                        collect_interval = excluded.collect_interval,
                        round_minute     = excluded.round_minute,
                        power_entity     = excluded.power_entity,
                        power_rating     = excluded.power_rating,
                        friendly_name    = excluded.friendly_name,
                        device_name      = excluded.device_name,
                        room             = excluded.room,
                        collect_mode     = excluded.collect_mode,
                        on_values        = excluded.on_values,
                        off_values       = excluded.off_values,
                        state_change_mode= excluded.state_change_mode,
                        state_attr_path  = excluded.state_attr_path,
                        power_live_entity= excluded.power_live_entity,
                        record_entity_state= excluded.record_entity_state,
                        state_attr_source_entity= excluded.state_attr_source_entity,
                        state_attr_delay_sec= excluded.state_attr_delay_sec,
                        on_state_source_entity= excluded.on_state_source_entity,
                        on_state_delay_sec= excluded.on_state_delay_sec,
                        off_state_source_entity= excluded.off_state_source_entity,
                        off_state_delay_sec= excluded.off_state_delay_sec,
                        device_type      = excluded.device_type,
                        device_subtype   = excluded.device_subtype,
                        device_icon      = excluded.device_icon,
                        decimal_places   = excluded.decimal_places,
                        collect_time     = excluded.collect_time,
                        collect_weekdays = excluded.collect_weekdays,
                        collect_on_start = excluded.collect_on_start,
                        updated_at       = excluded.updated_at
                    """,
                    (entity_id, enabled, category_val, metric_type, collect_interval, round_minute,
                     power_entity, power_rating, friendly_name, device_name, room,
                     attr_type_val, collect_mode_val, now, now,
                     on_values, off_values, state_change_mode, state_attr_path, power_live_entity,
                     record_entity_state, state_attr_source_entity, state_attr_delay_sec,
                     on_state_source_entity, on_state_delay_sec,
                     off_state_source_entity, off_state_delay_sec,
                     device_type_val, device_subtype_val, device_icon_val, decimal_places_val,
                     collect_time_val, collect_weekdays_val, collect_on_start_val),
                )
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _upsert)
            await _refresh_monitored(hass, db_path)
            _lg = _log_local()
            if _lg:
                _lg.info("[config] POST 保存实体配置 entity_id=%s category=%s enabled=%d room=%s",
                         entity_id, category, enabled, room)
            return self.json({
                "success": True,
                "message": f"实体 {entity_id} 配置已保存",
                "power_normalized": _power_conflict,
            })
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("保存实体配置失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        """DELETE /api/ha_data_store/config?entity_id=xxx → 禁用该实体。"""
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        entity_id = request.query.get("entity_id", "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "缺少 entity_id 参数"}, status_code=400)

        tz = hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)
        now = _get_local_iso(tz)

        def _disable() -> None:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"UPDATE {TABLE_ENTITY_CONFIGS} SET enabled = 0, updated_at = ? "
                    f"WHERE entity_id = ?", (now, entity_id),
                )
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _disable)
            await _refresh_monitored(hass, db_path)
            _lg = _log_local()
            if _lg:
                _lg.info("[config] DELETE 移除实体配置 entity_id=%s", entity_id)
            return self.json({"success": True, "message": f"实体 {entity_id} 已移除"})
        except Exception as exc:
            _LOGGER.exception("删除实体配置失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class EntityMonitorView(_BaseDBView):
    """实体监控 API：返回所有启用实体的实时状态快照。"""

    url = "/api/ha_data_store/monitor"
    perm_group = "db_viewer"
    name = "api:ha_data_store:monitor"

    def __init__(self, db_path: str, hass: HomeAssistant) -> None:
        super().__init__(db_path)
        self._hass = hass

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path

        def _query() -> dict:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                cursor = conn.execute(
                    f"SELECT entity_id, enabled, category, metric_type, attr_type, "
                    f"  collect_interval, collect_mode, power_entity, power_rating, "
                    f"friendly_name, device_name, room "
                    f"FROM {TABLE_ENTITY_CONFIGS} WHERE enabled = 1 "
                    f"ORDER BY category, entity_id"
                )
                configs = [dict(row) for row in cursor.fetchall()]
            finally:
                conn.close()

            entities = []
            summary = {"total": 0, "online": 0, "offline": 0, "unavailable": 0}
            tz = self._hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)

            for cfg in configs:
                entity_id = cfg["entity_id"]
                state_obj = self._hass.states.get(entity_id)
                state_val = state_obj.state if state_obj else "unavailable"

                # 状态判定
                if state_val in ("unavailable", "unknown", None):
                    status = "unavailable"
                    state_label = "不可用"
                elif cfg["category"] == "device":
                    if state_val in ("on", "open", "heat", "cool", "auto", "dry", "fan_only"):
                        status = "online"
                        state_label = "运行中"
                    elif state_val in ("off", "closed"):
                        status = "offline"
                        state_label = "已关闭"
                    else:
                        status = "online"
                        state_label = state_val
                elif cfg["category"] == CATEGORY_ATTRIBUTE:
                    # 属性提取类：只要实体可用就算在线
                    status = "online"
                    state_label = f"数值: {state_val}"
                else:
                    # 传感器类
                    metric_type = cfg.get("metric_type", "")
                    if metric_type == "sensor":
                        # sensor 类型：任何有效 state 都算在线
                        status = "online"
                        state_label = str(state_val)
                    else:
                        try:
                            float(state_val)
                            status = "online"
                            state_label = f"数值: {state_val}"
                        except (ValueError, TypeError):
                            status = "unavailable"
                            state_label = "不可用"

                entities.append({
                    "entity_id": entity_id,
                    "name": cfg.get("device_name", "") or cfg.get("friendly_name", "") or (state_obj.attributes.get("friendly_name", "") if state_obj else ""),
                    "category": cfg["category"],
                    "category_label": "设备类" if cfg["category"] == "device" else ("属性提取" if cfg["category"] == CATEGORY_ATTRIBUTE else "传感器类"),
                    "metric_type": cfg.get("metric_type", ""),
                    "attr_type": cfg.get("attr_type", ""),
                    "collect_mode": cfg.get("collect_mode", ""),
                    "room": cfg.get("room", ""),
                    "state": state_val,
                    "state_label": state_label,
                    "status": status,
                    "last_updated": "",
                    "collect_interval": cfg.get("collect_interval", 30),
                    "power_entity": cfg.get("power_entity", ""),
                })
                summary["total"] += 1
                if status == "online":
                    summary["online"] += 1
                elif status == "offline":
                    summary["offline"] += 1
                else:
                    summary["unavailable"] += 1

            # -- 查询属性类型定义（补 array_path / key_field）--
            attr_defs_lookup: dict = {}
            conn3 = sqlite3.connect(db_path, timeout=30)
            try:
                conn3.row_factory = sqlite3.Row
                ad_rows = conn3.execute(
                    f"SELECT type_name, mode, array_path, key_field, compare_limit FROM {TABLE_ATTR_TYPE_DEFS}"
                ).fetchall()
                for r in ad_rows:
                    attr_defs_lookup[r["type_name"]] = dict(r)
                for ent in entities:
                    if ent["category"] == CATEGORY_ATTRIBUTE and ent.get("attr_type"):
                        ad = attr_defs_lookup.get(ent["attr_type"])
                        if ad:
                            ent["attr_mode"] = ad.get("mode", "")
                            ent["array_path"] = ad.get("array_path", "")
                            ent["key_field"] = ad.get("key_field", "")
                            ent["compare_limit"] = ad.get("compare_limit", 30)

                # -- 查询各实体在数据库中的最新数据时间 --
                for ent in entities:
                    eid = ent["entity_id"]
                    cat = ent["category"]
                    try:
                        if cat == "device":
                            row = conn3.execute(
                                f"SELECT COALESCE(NULLIF(off_time,''), on_time) AS last_time "
                                f"FROM {TABLE_DEVICE_HISTORY} WHERE entity_id = ? "
                                f"ORDER BY id DESC LIMIT 1",
                                (eid,),
                            ).fetchone()
                            if row and row["last_time"]:
                                ent["last_updated"] = row["last_time"]
                        elif cat == "environment":
                            metric = ent.get("metric_type", "")
                            if metric and metric in VALID_METRICS:
                                tbl = get_env_table_name(metric)
                                row = conn3.execute(
                                    f"SELECT MAX(datetime) AS last_time FROM {tbl} "
                                    f"WHERE entity_id = ?",
                                    (eid,),
                                ).fetchone()
                                if row and row["last_time"]:
                                    ent["last_updated"] = row["last_time"]
                        elif cat == CATEGORY_ATTRIBUTE:
                            atype = ent.get("attr_type", "")
                            if atype:
                                tbl = get_attr_table_name(atype)
                                row = conn3.execute(
                                    f"SELECT MAX(datetime) AS last_time FROM {tbl} "
                                    f"WHERE entity_id = ?",
                                    (eid,),
                                ).fetchone()
                                if row and row["last_time"]:
                                    ent["last_updated"] = row["last_time"]
                    except Exception as exc:
                        _LOGGER.debug("http_api.py:9997 忽略异常: %s", exc)
            finally:
                conn3.close()

            # -- 实体导出 --
            exports = []
            try:
                conn2 = sqlite3.connect(db_path, timeout=30)
                conn2.row_factory = sqlite3.Row
                exp_rows = conn2.execute(
                    f"SELECT * FROM {TABLE_EXPORT_CONFIGS} WHERE enabled = 1 ORDER BY entity_id"
                ).fetchall()
                conn2.close()
                for row in exp_rows:
                    r = dict(row)
                    eid = r["entity_id"]
                    st = self._hass.states.get(eid)
                    # 获取导出文件的实际写入时间
                    export_last_time = ""
                    fname = r.get("file_name", "") or f"{eid.replace('.', '_')}.json"
                    fpath = os.path.join("/config", "storage", "export_entities", fname)
                    try:
                        if os.path.isfile(fpath):
                            mtime = os.path.getmtime(fpath)
                            export_last_time = (datetime.fromtimestamp(mtime) + timedelta(hours=tz)).strftime("%Y-%m-%d %H:%M:%S")
                    except Exception as exc:
                        _LOGGER.debug("http_api.py:10023 忽略异常: %s", exc)
                    exports.append(dict(
                        entity_id=eid, file_name=r["file_name"],
                        state=st.state if st else "unavailable",
                        status="在线" if (st and st.state not in ("unavailable","unknown")) else "不可用",
                        updated_at=export_last_time,
                    ))
            except Exception as exc:
                _LOGGER.debug("http_api.py:10031 忽略异常: %s", exc)

            # -- 文件源 --
            file_sources = []
            try:
                conn2 = sqlite3.connect(db_path, timeout=30)
                conn2.row_factory = sqlite3.Row
                fs_rows = conn2.execute(
                    f"SELECT * FROM {TABLE_FILE_SOURCE_CONFIGS} WHERE enabled = 1 ORDER BY id"
                ).fetchall()
                conn2.close()
                for row in fs_rows:
                    r = dict(row)
                    # 将 last_mtime (float) 转为可读时间
                    fs_last_time = ""
                    try:
                        lm = r.get("last_mtime")
                        if lm:
                            fs_last_time = (datetime.fromtimestamp(float(lm)) + timedelta(hours=tz)).strftime("%Y-%m-%d %H:%M:%S")
                    except Exception as exc:
                        _LOGGER.debug("http_api.py:10051 忽略异常: %s", exc)
                    file_sources.append(dict(
                        id=r["id"], name=r.get("name",""), file_path=r["file_path"],
                        entity_prefix=r["entity_prefix"], poll_interval=r["poll_interval"],
                        last_mtime=r["last_mtime"],
                        updated_at=fs_last_time,
                    ))
            except Exception as exc:
                _LOGGER.debug("http_api.py:10059 忽略异常: %s", exc)

            # -- API 源 --
            api_sources = []
            try:
                conn2 = sqlite3.connect(db_path, timeout=30)
                conn2.row_factory = sqlite3.Row
                as_rows = conn2.execute(
                    f"SELECT * FROM {TABLE_API_SOURCE_CONFIGS} WHERE enabled = 1 ORDER BY id"
                ).fetchall()
                conn2.close()
                for row in as_rows:
                    r = dict(row)
                    api_sources.append(dict(
                        id=r["id"], name=r.get("name",""), url=str(r["url"]).split("?", 1)[0],
                        entity_prefix=r["entity_prefix"], poll_interval=r["poll_interval"],
                        fail_count=r["fail_count"],
                        updated_at=r.get("updated_at",""),
                    ))
            except Exception as exc:
                _LOGGER.debug("http_api.py:10079 忽略异常: %s", exc)

            # 构建类型健康度
            types = {}
            # 设备类
            d_ents = [e for e in entities if e["category"] == "device"]
            d_online = sum(1 for e in d_ents if e["status"] == "online")
            d_unavail = sum(1 for e in d_ents if e["status"] == "unavailable")
            types["device"] = dict(
                count=len(d_ents), online=d_online, offline=len(d_ents)-d_online-d_unavail,
                unavailable=d_unavail,
                health="good" if len(d_ents)==0 or d_unavail==0 else ("warn" if d_unavail<len(d_ents) else "bad"),
            )
            # 传感器类
            e_ents = [e for e in entities if e["category"] == "environment"]
            e_online = sum(1 for e in e_ents if e["status"] == "online")
            e_unavail = sum(1 for e in e_ents if e["status"] == "unavailable")
            types["environment"] = dict(
                count=len(e_ents), online=e_online, unavailable=e_unavail,
                health="good" if len(e_ents)==0 or e_unavail==0 else ("warn" if e_unavail<len(e_ents) else "bad"),
            )
            # 属性提取
            a_ents = [e for e in entities if e["category"] == CATEGORY_ATTRIBUTE]
            a_online = sum(1 for e in a_ents if e["status"] == "online")
            a_unavail = sum(1 for e in a_ents if e["status"] == "unavailable")
            types["attribute"] = dict(
                count=len(a_ents), online=a_online, unavailable=a_unavail,
                health="good" if a_unavail == 0 else "bad",
            )
            # 实体导出：检查实体在线 + 导出文件存在
            exp_bad = 0
            export_dir = os.path.join("/config", "storage", "export_entities")
            for e in exports:
                fname = e.get("file_name", "") or f"{e['entity_id'].replace('.', '_')}.json"
                fpath = os.path.join(export_dir, fname)
                file_exists = os.path.isfile(fpath)
                ent_ok = e["status"] == "在线"
                if not ent_ok or not file_exists:
                    exp_bad += 1
            types["export"] = dict(
                count=len(exports), bad=exp_bad, ok=len(exports)-exp_bad,
                health="good" if len(exports)==0 or exp_bad==0 else ("warn" if exp_bad<len(exports) else "bad"),
            )
            # 文件源：检查文件是否存在 + 通过 entity_registry 查生成的实体状态
            from homeassistant.helpers import entity_registry as _er
            entity_reg = _er.async_get(self._hass)
            fs_info = []
            fs_bad = 0
            for fs in file_sources:
                cfg_id = fs["id"]
                fpath = fs["file_path"]
                exists = os.path.isfile(fpath) if fpath else False
                # 通过 unique_id 查找生成的实体
                ent_ok = True
                uid_prefix = f"file_src_{cfg_id}"
                for ent in entity_reg.entities.values():
                    if ent.unique_id.startswith(uid_prefix) and ent.entity_id:
                        st = self._hass.states.get(ent.entity_id)
                        if st and st.state in ("unavailable", "unknown"):
                            ent_ok = False
                            break
                is_bad = (not exists) or (not ent_ok)
                if is_bad:
                    fs_bad += 1
                fs_info.append(dict(exists=exists, path=fpath, name=fs.get("name",""),
                                    prefix=fs.get("entity_prefix",""), ent_ok=ent_ok))
            types["file_source"] = dict(
                count=len(file_sources), bad=fs_bad,
                health="good" if len(file_sources)==0 or fs_bad==0 else ("warn" if fs_bad<len(file_sources) else "bad"),
                files=fs_info,
            )
            # API 源：检查 fail_count + 通过 entity_registry 查生成的实体状态
            api_src_info = []
            api_bad = 0
            for a in api_sources:
                cfg_id = a["id"]
                has_fail = int(a.get("fail_count", 0)) > 0
                ent_ok = True
                uid_prefix = f"api_src_{cfg_id}"
                for ent in entity_reg.entities.values():
                    if ent.unique_id.startswith(uid_prefix) and ent.entity_id:
                        st = self._hass.states.get(ent.entity_id)
                        if st and st.state in ("unavailable", "unknown"):
                            ent_ok = False
                            break
                is_bad = has_fail or (not ent_ok)
                if is_bad:
                    api_bad += 1
                api_src_info.append(dict(has_fail=has_fail, ent_ok=ent_ok, prefix=a.get("entity_prefix","")))
            types["api_source"] = dict(
                count=len(api_sources), bad=api_bad, ok=len(api_sources)-api_bad,
                health="good" if len(api_sources)==0 or api_bad==0 else ("warn" if api_bad<len(api_sources) else "bad"),
                sources=api_src_info,
            )

            # -- 实体→网络 推送目标 --
            push_targets = []
            try:
                conn2 = sqlite3.connect(db_path, timeout=30)
                conn2.row_factory = sqlite3.Row
                pt_rows = conn2.execute(
                    f"SELECT * FROM {TABLE_PUSH_TARGETS} WHERE enabled = 1 ORDER BY entity_id"
                ).fetchall()
                conn2.close()
                for row in pt_rows:
                    r = dict(row)
                    eid = r["entity_id"]
                    st = self._hass.states.get(eid)
                    try:
                        pt_actions = json.loads(r.get("allowed_actions") or "[]")
                    except Exception:
                        pt_actions = []
                    if not isinstance(pt_actions, list):
                        pt_actions = []
                    push_targets.append(dict(
                        entity_id=eid, name=r.get("name", eid), body_mode=r.get("body_mode", "full"),
                        push_token=r.get("push_token", ""),
                        control_token=r.get("control_token", ""),
                        control_enabled=1 if r.get("control_enabled") else 0,
                        allowed_actions=pt_actions,
                        allow_raw_service=1 if r.get("allow_raw_service") else 0,
                        status="在线" if (st and st.state not in ("unavailable","unknown")) else "不可用",
                        state=st.state if st else "N/A",
                        updated_at=r.get("updated_at",""),
                    ))
            except Exception as exc:
                _LOGGER.debug("http_api.py:10205 忽略异常: %s", exc)
            pt_bad = sum(1 for p in push_targets if p["status"] != "在线")
            types["push_target"] = dict(
                count=len(push_targets), bad=pt_bad, ok=len(push_targets)-pt_bad,
                health="good" if len(push_targets)==0 or pt_bad==0 else ("warn" if pt_bad<len(push_targets) else "bad"),
            )

            # -- 小爱对话 --
            xiaoai_info = []
            try:
                from ..xiaoai import TABLE_XIAOAI_CONFIGS, TABLE_XIAOAI_CONVERSATIONS
                conn2 = sqlite3.connect(db_path, timeout=30)
                conn2.row_factory = sqlite3.Row
                x_rows = conn2.execute(
                    f"SELECT * FROM {TABLE_XIAOAI_CONFIGS} WHERE enabled = 1 ORDER BY id"
                ).fetchall()
                for row in x_rows:
                    r = dict(row)
                    eid = r["entity_id"]
                    st = self._hass.states.get(eid)
                    # 统计该实体对话记录数 + 最新对话时间
                    cnt_row = conn2.execute(
                        f"SELECT COUNT(*), MAX(conv_time) FROM {TABLE_XIAOAI_CONVERSATIONS} WHERE entity_id = ?",
                        (eid,),
                    ).fetchone()
                    conv_count = cnt_row[0] if cnt_row else 0
                    last_conv = cnt_row[1] if cnt_row else ""
                    xiaoai_info.append(dict(
                        entity_id=eid, name=r.get("name", ""),
                        status="在线" if (st and st.state not in ("unavailable", "unknown")) else "不可用",
                        state=(st.state if st else "N/A")[:20],
                        conv_count=conv_count,
                        last_conv=last_conv or "",
                        updated_at=r.get("updated_at", ""),
                    ))
                conn2.close()
            except Exception as exc:
                _LOGGER.debug("http_api.py:10242 忽略异常: %s", exc)
            x_bad = sum(1 for x in xiaoai_info if x["status"] != "在线")
            types["xiaoai"] = dict(
                count=len(xiaoai_info), bad=x_bad, ok=len(xiaoai_info)-x_bad,
                health="good" if len(xiaoai_info)==0 or x_bad==0 else ("warn" if x_bad<len(xiaoai_info) else "bad"),
            )

            # -- 打印机监控 --
            printer_info = []
            try:
                from ..printer import TABLE_PRINTER_CONFIGS, TABLE_PRINTER_DAILY
                conn3 = sqlite3.connect(db_path, timeout=30)
                conn3.row_factory = sqlite3.Row
                p_rows = conn3.execute(
                    f"SELECT * FROM {TABLE_PRINTER_CONFIGS} WHERE enabled = 1 ORDER BY id"
                ).fetchall()
                today = datetime.now().strftime("%Y-%m-%d")
                for row in p_rows:
                    r = dict(row)
                    pname = r.get("name", "")
                    stats_entity = r.get("stats_entity", "")
                    detail_entity = r.get("detail_entity", "")
                    st = self._hass.states.get(stats_entity) if stats_entity else None
                    dt = self._hass.states.get(detail_entity) if detail_entity else None
                    status = "在线" if (st and st.state not in ("unavailable", "unknown")) else "不可用"
                    # 当日 + 累计：从 printer_daily 统计
                    today_row = None
                    total_row = None
                    try:
                        today_row = conn3.execute(
                            f"SELECT * FROM {TABLE_PRINTER_DAILY} WHERE name = ? AND day = ?",
                            (pname, today),
                        ).fetchone()
                        total_row = conn3.execute(
                            f"SELECT COALESCE(SUM(print),0) p, COALESCE(SUM(scan),0) s, "
                            f"COALESCE(SUM(copy),0) c, COALESCE(SUM(fax),0) f, "
                            f"COALESCE(SUM(jam_printer),0) j FROM {TABLE_PRINTER_DAILY} WHERE name = ?",
                            (pname,),
                        ).fetchone()
                    except Exception as exc:
                        _LOGGER.debug("http_api.py:10282 忽略异常: %s", exc)
                    td = dict(today_row) if today_row else {}
                    printer_info.append(dict(
                        name=pname,
                        status=status,
                        stats_entity=stats_entity,
                        detail_entity=detail_entity,
                        stats_state=(st.state if st else "N/A")[:20],
                        detail_state=(dt.state if dt else "N/A")[:20],
                        ink_black=td.get("ink_black", ""),
                        ink_cyan=td.get("ink_cyan", ""),
                        ink_magenta=td.get("ink_magenta", ""),
                        ink_yellow=td.get("ink_yellow", ""),
                        day_print=td.get("print", 0), day_scan=td.get("scan", 0),
                        day_copy=td.get("copy", 0), day_fax=td.get("fax", 0),
                        day_jam=td.get("jam_printer", 0),
                        total_print=total_row[0] if total_row else 0,
                        total_scan=total_row[1] if total_row else 0,
                        total_copy=total_row[2] if total_row else 0,
                        total_fax=total_row[3] if total_row else 0,
                        total_jam=total_row[4] if total_row else 0,
                        updated_at=r.get("updated_at", ""),
                    ))
                conn3.close()
            except Exception as exc:
                _LOGGER.debug("http_api.py:10307 忽略异常: %s", exc)
            types["printer"] = dict(
                count=len(printer_info),
                ok=sum(1 for p in printer_info if p["status"] == "在线"),
                bad=sum(1 for p in printer_info if p["status"] != "在线"),
                health="good" if len(printer_info)==0 or all(p["status"]=="在线" for p in printer_info)
                        else "warn",
            )

            # -- 最近使用设备（device_history 全量；窗口天数读设置实体，排除项取自 api_settings）--
            recent_info: dict = {"count": 0, "total": 0, "running": 0, "window_days": 0,
                                 "range": "", "exclude_count": 0, "items": []}
            try:
                rdata = compute_device_last_used_sync(
                    db_path, window_days=get_window_days(self._hass)
                )
                r_items = rdata.get("items") or []
                recent_info = {
                    "count": len(r_items),
                    "total": rdata.get("total", len(r_items)),
                    "running": sum(1 for i in r_items if i.get("running")),
                    "window_days": rdata.get("window_days", 0),
                    "range": rdata.get("range", ""),
                    "exclude_count": rdata.get("exclude_count", 0),
                    "items": r_items[:100],   # 监控页只取前 100 台，避免响应过大
                }
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("[monitor] 最近使用设备统计失败: %s", exc)
            types["recent"] = dict(
                count=recent_info["count"], ok=recent_info["count"], bad=0,
                health="good", running=recent_info["running"],
            )

            # -- 指标管理（metrics_catalog：元数据 + 通用指标引擎）--
            metrics_info: dict = {"total": 0, "enabled": 0, "disabled": 0, "builtin": 0,
                                  "custom": 0, "categories": {}, "items": []}
            try:
                mrows = list_metrics_sync(db_path)
                cats: dict[str, int] = {}
                for m in mrows:
                    cat = str(m.get("category") or "custom")
                    cats[cat] = cats.get(cat, 0) + 1
                metrics_info = {
                    "total": len(mrows),
                    "enabled": sum(1 for m in mrows if m.get("enabled")),
                    "disabled": sum(1 for m in mrows if not m.get("enabled")),
                    "builtin": sum(1 for m in mrows if m.get("builtin")),
                    "custom": sum(1 for m in mrows if not m.get("builtin")),
                    "categories": cats,
                    # 监控页只取前 100 条，避免响应过大
                    "items": [
                        {k: m.get(k) for k in ("metric_id", "name", "category", "source_table",
                                               "value_col", "value_expr", "agg", "unit",
                                               "group_by", "enabled", "builtin", "remark")}
                        for m in mrows[:100]
                    ],
                }
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("[monitor] 指标管理统计失败: %s", exc)
            types["metrics"] = dict(
                count=metrics_info["total"], ok=metrics_info["enabled"],
                bad=metrics_info["disabled"], health="good",
            )

            return {"entities": entities, "summary": summary,
                    "exports": exports, "file_sources": file_sources, "api_sources": api_sources,
                    "push_targets": push_targets,
                    "xiaoai": xiaoai_info,
                    "printer": printer_info,
                    "recent": recent_info,
                    "metrics": metrics_info,
                    "types": types}

        try:
            hass: HomeAssistant = request.app["hass"]
            if (resp := self._check_api_enabled(request)):
                return resp
            data = await self._exec_in_executor(hass, _query)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            _LOGGER.exception("实体监控查询失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class EntityStateView(_BaseDBView):
    """获取指定实体的当前状态和属性（用于前端属性提取配置的字段选择器）。"""

    url = "/api/ha_data_store/entity_state"

    perm_group = "db_viewer"
    name = "api:ha_data_store:entity_state"

    def __init__(self, db_path: str, hass: HomeAssistant) -> None:
        super().__init__(db_path)
        self._hass = hass

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp

        entity_id = request.query.get("entity_id", "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "缺少 entity_id 参数"}, status_code=400)

        state_obj = hass.states.get(entity_id)
        if not state_obj:
            return self.json({"success": False, "error": f"实体 {entity_id} 不存在"}, status_code=404)

        try:
            tz = hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)

            # 构建属性树：扁平化 + 标注数组 + 展开dict子字段
            attr_tree = []
            attrs = dict(state_obj.attributes)
            for key, value in attrs.items():
                node: dict[str, Any] = {"path": key, "type": type(value).__name__}
                if isinstance(value, list):
                    node["type"] = "list"
                    node["length"] = len(value)
                    if value and isinstance(value[0], dict):
                        node["first_element"] = {
                            k: type(v).__name__ for k, v in value[0].items()
                        }
                elif isinstance(value, dict):
                    node["type"] = "dict"
                    node["keys"] = list(value.keys())
                    # 展开 dict 子字段，供 extra_fields 或 fields 模式选择
                    for sub_key, sub_value in value.items():
                        sub_node: dict[str, Any] = {"path": f"{key}.{sub_key}"}
                        if isinstance(sub_value, dict):
                            sub_node["type"] = "dict"
                            sub_node["keys"] = list(sub_value.keys())
                            # 二级展开
                            for sub2_key, sub2_value in sub_value.items():
                                sub2_node: dict[str, Any] = {"path": f"{key}.{sub_key}.{sub2_key}"}
                                if isinstance(sub2_value, (str, int, float, bool)) or sub2_value is None:
                                    sub2_node["type"] = type(sub2_value).__name__ if sub2_value is not None else "NoneType"
                                    sub2_node["value"] = sub2_value
                                else:
                                    sub2_node["type"] = type(sub2_value).__name__
                                attr_tree.append(sub2_node)
                        elif isinstance(sub_value, list):
                            sub_node["type"] = "list"
                            sub_node["length"] = len(sub_value)
                        else:
                            sub_node["type"] = type(sub_value).__name__ if sub_value is not None else "NoneType"
                            sub_node["value"] = sub_value
                        attr_tree.append(sub_node)
                else:
                    node["value"] = value
                attr_tree.append(node)

            return self.json({
                "success": True,
                "data": {
                    "entity_id": entity_id,
                    "state": state_obj.state,
                    "last_changed": (
                        state_obj.last_changed.isoformat() if state_obj.last_changed else ""
                    ),
                    "last_updated": (
                        state_obj.last_updated.isoformat() if state_obj.last_updated else ""
                    ),
                    "attributes": attrs,
                    "attribute_tree": attr_tree,
                },
            })
        except Exception as exc:
            _LOGGER.exception("获取实体状态失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class BatchEntityStateView(_BaseDBView):
    """接受 entity_ids 列表，返回每个实体的 HA 实时状态。"""

    url = "/api/ha_data_store/batch_states"

    perm_group = "db_viewer"
    name = "api:ha_data_store:batch_states"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        entity_ids = body.get("entity_ids", [])
        if not isinstance(entity_ids, list):
            entity_ids = []

        states = {}
        for eid in entity_ids:
            s = hass.states.get(eid)
            if s:
                states[eid] = {
                    "state": s.state,
                    "status": "online" if s.state not in ("unavailable", "unknown", None) else "unavailable",
                }
            else:
                states[eid] = {"state": "N/A", "status": "offline"}
        return self.json({"success": True, "data": states})
