"""历史今日 HTTP 视图：排除实体配置与实体唯一值列表。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import logging
import sqlite3

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DOMAIN, TABLE_DEVICE_HISTORY, TODAY_IN_HISTORY_EXCLUDE_SETTING_KEY
from ...core.api_base import _BaseDBView
from ...core.utils.logger import get_logger as _log_local
from ..settings.app_settings import get_list, set_list

_LOGGER = logging.getLogger(__name__)


class OnThisDayExcludeView(_BaseDBView):
    """「历史今日」排除实体配置（被排除的 entity_id 不进入任何 source / mode 的统计）。

    GET  /api/ha_data_store/onthisday/exclude
      → {success, count, exclude: ["sensor.a", "switch.b"]}
    POST /api/ha_data_store/onthisday/exclude
      Body: {"exclude": ["sensor.a", "switch.b"]} 或 {"text": "sensor.a,switch.b\\nsensor.c"}
      → 去重去空后保存，返回保存后的列表（并立即刷新「历史今日」传感器）

    说明：本设置对「历史今日」API 与传感器同时生效；单次查询还可用参数
    `exclude_entities` 临时追加排除项，两者取并集。
    """

    url = "/api/ha_data_store/onthisday/exclude"

    perm_group = "db_edit"
    name = "api:ha_data_store:onthisday_exclude"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        items = await self._exec_in_executor(
            hass, get_list, db_path, TODAY_IN_HISTORY_EXCLUDE_SETTING_KEY
        )
        return self.json({"success": True, "count": len(items), "exclude": items})

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        raw = body.get("exclude")
        if raw is None:
            raw = body.get("text") or ""
        if isinstance(raw, str):
            raw = raw.replace("，", ",").replace("\n", ",").split(",")
        if not isinstance(raw, (list, tuple)):
            return self.json(
                {"success": False, "error": "exclude 需为数组，或逗号/换行分隔的文本"},
                status_code=400,
            )
        items = await self._exec_in_executor(
            hass, set_list, db_path, TODAY_IN_HISTORY_EXCLUDE_SETTING_KEY, list(raw)
        )

        # 保存后立即刷新「历史今日」传感器（失败不影响保存结果）
        try:
            sensor = hass.data.get(DOMAIN, {}).get("today_in_history_sensor")
            if sensor is not None:
                await sensor._async_refresh()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[onthisday] 排除实体保存后刷新传感器失败: %s", exc)

        _lg = _log_local()
        if _lg:
            _lg.info("[onthisday] POST 保存排除实体 count=%d", len(items))
        return self.json({"success": True, "count": len(items), "exclude": items})


class OnThisDayEntitiesView(_BaseDBView):
    """历史今日：数据表内出现过的 entity_id 唯一值（供 db_viewer 选择排除项用）。

    GET /api/ha_data_store/onthisday/entities
      → {success, count, rows: [{entity_id, name, room, table}]}

    扫描 device_history、env_*、attr_* 三类表（历史今日的三个数据源），
    合并 entity_id 并集；同一条 entity_id 取首个出现表的 name / room。
    """

    url = "/api/ha_data_store/onthisday/entities"

    perm_group = "db_viewer"
    name = "api:ha_data_store:onthisday_entities"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp

        def _load() -> list[dict]:
            conn = _connect_ro(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            out: list[dict] = []
            seen: set[str] = set()
            try:
                tables = [r["name"] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND ("
                    f"name = '{TABLE_DEVICE_HISTORY}' OR name GLOB 'env_*' OR name GLOB 'attr_*')"
                ).fetchall()]
                for tbl in tables:
                    cols = {r["name"] for r in conn.execute(f'PRAGMA table_info("{tbl}")')}
                    if "entity_id" not in cols:
                        continue
                    name_expr = 'MAX("name")' if "name" in cols else "''"
                    room_expr = 'MAX("room")' if "room" in cols else "''"
                    try:
                        rows = conn.execute(
                            f'SELECT "entity_id" AS entity_id, {name_expr} AS name, '
                            f'{room_expr} AS room FROM "{tbl}" '
                            f"WHERE IFNULL(\"entity_id\", '') <> '' GROUP BY \"entity_id\""
                        ).fetchall()
                    except sqlite3.OperationalError:
                        continue
                    for r in rows:
                        eid = str(r["entity_id"] or "").strip()
                        if not eid or eid in seen:
                            continue
                        seen.add(eid)
                        out.append({
                            "entity_id": eid,
                            "name": str(r["name"] or ""),
                            "room": str(r["room"] or ""),
                            "table": tbl,
                        })
            except sqlite3.OperationalError as exc:
                _LOGGER.debug("http_api.py:9445 忽略异常: %s", exc)
            finally:
                conn.close()
            out.sort(key=lambda x: x["entity_id"])
            return out

        rows = await self._exec_in_executor(hass, _load)
        return self.json({"success": True, "count": len(rows), "rows": rows})
