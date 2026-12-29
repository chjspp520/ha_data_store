"""健康记录遗留 HTTP 视图（HealthAddView / HealthTypesView / HealthDeleteView）。"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import TABLE_API_SETTINGS, TABLE_HEALTH_RECORDS
from ...core.api_base import _BaseDBView, _safe_error, _to_float_or_none
from ...core.security import settings_cache as _settings_cache
from ...core.utils.logger import get_logger as _log_local

_LOGGER = logging.getLogger(__name__)


class HealthAddView(_BaseDBView):
    """提交健康记录。

    POST /api/ha_data_store/health/add
    Body: { name (必填), dp, sp, pr, height, weight, bmi, temp, type, date_time, remark, description }
    """

    url = "/api/ha_data_store/health/add"

    perm_group = "db_edit"
    name = "api:ha_data_store:health_add"

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)

        name = (body.get("name") or "").strip()
        if not name:
            return self.json({"success": False, "error": "name 必填"}, status_code=400)

        date_time = body.get("date_time", "").strip()
        # 移除毫秒部分（如 2026-04-15 09:20:00.000 → 2026-04-15 09:20:00）
        if date_time and "." in date_time:
            date_time = date_time.split(".")[0]
        if not date_time:
            date_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        def _insert() -> int:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                cursor = conn.execute(
                    f"""INSERT INTO {TABLE_HEALTH_RECORDS}
                        (date_time, name, dp, sp, pr, height, weight, bmi, temp, type, remark, description)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        date_time,
                        name,
                        _to_float_or_none(body.get("dp")),
                        _to_float_or_none(body.get("sp")),
                        _to_float_or_none(body.get("pr")),
                        _to_float_or_none(body.get("height")),
                        _to_float_or_none(body.get("weight")),
                        _to_float_or_none(body.get("bmi")),
                        _to_float_or_none(body.get("temp")),
                        (body.get("type") or "").strip(),
                        (body.get("remark") or "").strip(),
                        (body.get("description") or "").strip(),
                    ),
                )
                conn.commit()
                return cursor.lastrowid
            finally:
                conn.close()

        try:
            rid = await self._exec_in_executor(hass, _insert)
            _lg = _log_local()
            if _lg:
                _lg.info("[health] POST 新增健康记录 id=%s name=%s date_time=%s",
                         rid, name, date_time)
            return self.json({"success": True, "id": rid, "message": "健康记录已添加"})
        except Exception as exc:
            _LOGGER.exception("添加健康记录失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class HealthTypesView(_BaseDBView):
    """管理健康类型列表（存储在 api_settings 中）。

    GET  /api/ha_data_store/health/types → 获取类型列表
    POST /api/ha_data_store/health/types → 添加新类型  Body: { type: "运动后" }
    """

    url = "/api/ha_data_store/health/types"

    perm_group = "db_edit"
    name = "api:ha_data_store:health_types"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp

        def _load():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                # 从 api_settings 读取预定义类型
                row = conn.execute(
                    f"SELECT svalue FROM {TABLE_API_SETTINGS} WHERE skey = 'health_types'"
                ).fetchone()
                defined_types: list = json.loads(row[0]) if row and row[0] else []

                # 从实际数据中取唯一的 type 值（排除空值）
                distinct_types = conn.execute(
                    f"SELECT DISTINCT type FROM {TABLE_HEALTH_RECORDS} WHERE type != '' ORDER BY type"
                ).fetchall()
                data_types = [r[0] for r in distinct_types]

                # 合并去重
                seen = set()
                merged_types: list[str] = []
                for t in defined_types + data_types:
                    if t not in seen:
                        seen.add(t)
                        merged_types.append(t)

                # 从实际数据中取唯一的 name 值（排除空值）
                distinct_names = conn.execute(
                    f"SELECT DISTINCT name FROM {TABLE_HEALTH_RECORDS} WHERE name != '' ORDER BY name"
                ).fetchall()
                names = [r[0] for r in distinct_names]

                return {"types": merged_types, "names": names}
            except Exception:
                return {"types": [], "names": []}
            finally:
                conn.close()

        try:
            types = await self._exec_in_executor(hass, _load)
            return self.json({"success": True, "data": types})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)

        new_type = (body.get("type") or "").strip()
        if not new_type:
            return self.json({"success": False, "error": "type 必填"}, status_code=400)

        def _add():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                row = conn.execute(
                    f"SELECT svalue FROM {TABLE_API_SETTINGS} WHERE skey = 'health_types'"
                ).fetchone()
                types = json.loads(row[0]) if row and row[0] else []
                if new_type in types:
                    return False
                types.append(new_type)
                conn.execute(
                    f"INSERT OR REPLACE INTO {TABLE_API_SETTINGS} (skey, svalue) VALUES ('health_types', ?)",
                    (json.dumps(types, ensure_ascii=False),),
                )
                conn.commit()
                return True
            finally:
                conn.close()
                _settings_cache.invalidate(db_path)

        try:
            added = await self._exec_in_executor(hass, _add)
            _lg = _log_local()
            if _lg:
                _lg.info("[health] POST 新增健康类型 type=%s added=%s", new_type, bool(added))
            if added:
                return self.json({"success": True, "message": f"类型 '{new_type}' 已添加"})
            return self.json({"success": True, "message": f"类型 '{new_type}' 已存在"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class HealthDeleteView(_BaseDBView):
    """删除健康记录。

    DELETE /api/ha_data_store/health/delete?id=123
    """

    url = "/api/ha_data_store/health/delete"
    perm_group = "db_edit"
    name = "api:ha_data_store:health_delete"

    async def delete(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp

        id_str = request.query.get("id", "").strip()
        if not id_str:
            return self.json({"success": False, "error": "缺少 id 参数"}, status_code=400)
        try:
            record_id = int(id_str)
        except ValueError:
            return self.json({"success": False, "error": "id 必须为整数"}, status_code=400)

        def _delete():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(f"DELETE FROM {TABLE_HEALTH_RECORDS} WHERE id = ?", (record_id,))
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _delete)
            _lg = _log_local()
            if _lg:
                _lg.info("[health] DELETE 删除健康记录 id=%d", record_id)
            return self.json({"success": True, "message": f"记录 {record_id} 已删除"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
