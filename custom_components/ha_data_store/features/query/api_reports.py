"""报告 API：实体清单采集、自动发现实体、跨实体搜索。

主要接口
--------
GET/POST  /api/ha_data_store/report                  报告实体清单（读 / 覆盖写入）
POST      /api/ha_data_store/report/auto_entities    按房间+品类自动发现实体
GET       /api/ha_data_store/report/search           跨实体字段搜索

对外提供
--------
ReportEntitiesView, ReportAutoEntitiesView, ReportSearchView,
_REPORT_SEARCH_FIELDS（搜索字段白名单）

依赖
----
api_base（_BaseDBView / _get_local_iso）
const（TABLE_REPORT_ENTITIES / DEFAULT_TIMEZONE）

维护提示
--------
新增「可搜索字段」只改 `_REPORT_SEARCH_FIELDS`；
实体清单表 `report_entities` 由本文件维护，`ReportSearchView` 依赖它的列。
"""
from __future__ import annotations

import logging

_LOGGER = logging.getLogger(__name__)

import sqlite3

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView, _get_local_iso, _safe_error
from ...const import DEFAULT_TIMEZONE, DOMAIN, TABLE_REPORT_ENTITIES


_REPORT_SEARCH_FIELDS = ("entity_id", "name", "icon", "room_name", "source",
                         "rooms", "entity_type", "entity_device",
                         "entity_area", "card_type")


class ReportEntitiesView(_BaseDBView):
    """前端卡片实体上报与查询。

    POST /api/ha_data_store/report  Body: { key, room_name, entities:[{entity_id,name,icon}] }
      → 按 entity_id 去重 upsert（保留 name/icon 数据最全的）
    GET  /api/ha_data_store/report?key=xxx
      → 返回全部上报实体
    """

    url = "/api/ha_data_store/report"

    perm_group = "db_viewer"
    name = "api:ha_data_store:report_entities"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)

        raw_entities = body.get("entities")
        if not isinstance(raw_entities, list) or not raw_entities:
            return self.json({"success": False, "error": "entities 数组为空"}, status_code=400)

        db_path = self._db_path

        def _reset() -> dict:
            """全量重置：清空整表，再插入本次上报的全部实体（不去重，允许 entity_id 重复）。

            说明：entity_id 是否重复由前端决定（前端可去重可不去重），后端不做去重，
            直接存储所有上报行；表主键为自增 id，同一 entity_id 可存在多行。
            """
            now = _get_local_iso(DEFAULT_TIMEZONE)
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(f"DELETE FROM {TABLE_REPORT_ENTITIES}")
                inserted = 0
                for item in raw_entities:
                    if not isinstance(item, dict):
                        continue
                    eid = (item.get("entity_id") or "").strip()
                    if not eid or "." not in eid:
                        continue
                    name = (item.get("name") or "").strip()
                    icon = (item.get("icon") or "").strip() if isinstance(item.get("icon"), str) else ""
                    room_name = (item.get("room_name") or "").strip()
                    # source：上报来源标识，默认 room_elves；可被前端覆盖（兼容旧前端不传）
                    source = (item.get("source") or "room_elves").strip() or "room_elves"
                    # rooms：前端去重后合并的"使用房间"列表（多房间逗号连接），可为空
                    rooms = (item.get("rooms") or "").strip()
                    # 实体来源/设备/区域/卡片类型：前端从 hass 注册表映射后上报，可为空
                    entity_type = (item.get("entity_type") or "").strip()
                    entity_device = (item.get("entity_device") or "").strip()
                    entity_area = (item.get("entity_area") or "").strip()
                    # card_type：该实体所属卡片的类型（如 ac/sensor/switch...），前端自行组织上报
                    card_type = (item.get("card_type") or "").strip()
                    conn.execute(
                        f"INSERT INTO {TABLE_REPORT_ENTITIES} "
                        f"(entity_id, name, icon, room_name, source, rooms, "
                        f"entity_type, entity_device, entity_area, card_type, last_report_time) "
                        f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (eid, name, icon, room_name, source, rooms,
                         entity_type, entity_device, entity_area, card_type, now),
                    )
                    inserted += 1
                conn.commit()
                total = conn.execute(f"SELECT COUNT(*) FROM {TABLE_REPORT_ENTITIES}").fetchone()[0]
                return {"inserted": inserted, "total": total}
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(hass, _reset)
            # report_entities 表已变化 → 触发「全屋实体」传感器刷新（表不变时不会走到这里）
            try:
                sensor_ref = hass.data.get(DOMAIN, {}).get("all_entities_sensor")
                if sensor_ref is not None:
                    await sensor_ref._async_refresh()
            except Exception as exc:
                _LOGGER.warning("[report] 刷新全屋实体 sensor 失败: %s", exc)
            return self.json({"success": True, "data": result})
        except Exception as exc:
            _LOGGER.exception("[report] 全量重置失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        db_path = self._db_path

        def _load() -> list[dict]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                cursor = conn.execute(
                    f"SELECT entity_id, name, icon, room_name, source, rooms, "
                    f"entity_type, entity_device, entity_area, card_type, last_report_time "
                    f"FROM {TABLE_REPORT_ENTITIES} ORDER BY room_name, entity_id"
                )
                return [dict(r) for r in cursor.fetchall()]
            finally:
                conn.close()

        try:
            rows = await self._exec_in_executor(hass, _load)
            return self.json({"success": True, "data": rows})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class ReportAutoEntitiesView(_BaseDBView):
    """查询上报实体中的自动化实体。

    GET /api/ha_data_store/report/auto_entities?key=xxx
      → 返回 entity_id 以 automation. 开头的全部上报实体
        （id/entity_id/name/icon/room_name/source/rooms/last_report_time）
    """

    url = "/api/ha_data_store/report/auto_entities"

    perm_group = "db_viewer"
    name = "api:ha_data_store:report_auto_entities"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        db_path = self._db_path

        def _load() -> list[dict]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                cursor = conn.execute(
                    f"SELECT id, entity_id, name, icon, room_name, source, rooms, "
                    f"entity_type, entity_device, entity_area, card_type, last_report_time "
                    f"FROM {TABLE_REPORT_ENTITIES} "
                    f"WHERE entity_id LIKE 'automation.%' "
                    f"ORDER BY entity_id, name"
                )
                return [dict(r) for r in cursor.fetchall()]
            finally:
                conn.close()

        try:
            rows = await self._exec_in_executor(hass, _load)
            return self.json({"success": True, "total": len(rows), "data": rows})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class ReportSearchView(_BaseDBView):
    """按给定值对 report_entities 进行复合条件查询（精确/模糊）。

    GET /api/ha_data_store/report/search?key=xxx&f=<字段>&op=<eq|like>&v=<值>&c=<and|or>&...
      f/op/v/c 可重复出现形成多个条件（每个条件一组），条件按出现顺序
      用 c（and/or，第一条忽略，默认 and）线性组合并加括号（严格从左到右）。
      支持字段见 _REPORT_SEARCH_FIELDS。
      可选：limit=<n>（默认不限）&offset=<n>（默认0）
            order_by=<字段>&order=<asc|desc>（默认 room_name, entity_id 升序）
    返回：{success, data: {count, limit, offset, order, rows: [...]}}
    """

    url = "/api/ha_data_store/report/search"

    perm_group = "db_viewer"
    name = "api:ha_data_store:report_search"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        db_path = self._db_path

        q = request.query
        fields = q.getall("f", [])
        ops = q.getall("op", [])
        vals = q.getall("v", [])
        conns = q.getall("c", [])
        try:
            limit = int(q.get("limit", "") or 0)
            offset = int(q.get("offset", "") or 0)
        except (TypeError, ValueError):
            return self.json({"success": False, "error": "limit/offset 需为整数"}, status_code=400)
        if limit < 0 or offset < 0:
            return self.json({"success": False, "error": "limit/offset 不能为负"}, status_code=400)
        order_by = (q.get("order_by", "") or "").strip() or None
        order = (q.get("order", "") or "").strip().lower() or "asc"
        if order not in ("asc", "desc"):
            return self.json({"success": False, "error": "order 需为 asc|desc"}, status_code=400)

        # 收集有效条件（跳过空值条件）；同下标字段/操作/值/连接符为一组
        conds = []
        n = max(len(fields), len(ops), len(vals))
        for i in range(n):
            f = (fields[i] if i < len(fields) else "").strip()
            op = (ops[i] if i < len(ops) else "").strip().lower()
            v = (vals[i] if i < len(vals) else "").strip()
            if not f or not v:
                continue
            if f not in _REPORT_SEARCH_FIELDS:
                return self.json(
                    {"success": False,
                     "error": f"不支持的字段: {f}（可选 {', '.join(_REPORT_SEARCH_FIELDS)}）"},
                    status_code=400,
                )
            if op not in ("eq", "like"):
                return self.json({"success": False, "error": "op 需为 eq|like"}, status_code=400)
            if i < len(conns):
                c = conns[i].strip().lower()
            else:
                c = ""
            conds.append({"field": f, "op": op, "value": v, "conn": c})

        def _query() -> dict:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                where_sql = ""
                params: list = []
                for idx, cd in enumerate(conds):
                    if cd["op"] == "like":
                        piece = f"{cd['field']} LIKE ?"
                        params.append(f"%{cd['value']}%")
                    else:
                        piece = f"{cd['field']} = ?"
                        params.append(cd["value"])
                    if idx == 0:
                        where_sql = piece
                    else:
                        rel = cd["conn"] if cd["conn"] in ("and", "or") else "and"
                        where_sql = f"({where_sql}) {rel.upper()} ({piece})"
                where_sql = (" WHERE " + where_sql) if where_sql else ""

                sel_fields = ", ".join(_REPORT_SEARCH_FIELDS)
                if order_by is not None:
                    if order_by not in _REPORT_SEARCH_FIELDS:
                        return {"error": f"order_by 不支持字段: {order_by}"}
                    order_sql = f"{order_by} {order.upper()}"
                else:
                    order_sql = "room_name ASC, entity_id ASC"

                total = conn.execute(
                    f"SELECT COUNT(*) FROM {TABLE_REPORT_ENTITIES}{where_sql}", params
                ).fetchone()[0]

                sql = (f"SELECT id, {sel_fields}, last_report_time "
                       f"FROM {TABLE_REPORT_ENTITIES}{where_sql} "
                       f"ORDER BY {order_sql}")
                if limit > 0:
                    sql += " LIMIT ? OFFSET ?"
                    params = params + [limit, offset]
                rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
                return {"total": total, "rows": rows}
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(hass, _query)
            if "error" in result:
                return self.json({"success": False, "error": result["error"]}, status_code=400)
            return self.json({"success": True, "data": {
                "count": result["total"],
                "limit": limit or None,
                "offset": offset,
                "order": order_by or "room_name,entity_id",
                "order_dir": order,
                "rows": result["rows"],
            }})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
