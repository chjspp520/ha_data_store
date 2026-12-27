"""系统监控页 HTTP 视图：系统/数据库统计信息。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import logging
import os
import sqlite3

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView, _is_internal_table, _safe_error

_LOGGER = logging.getLogger(__name__)


class StatsView(_BaseDBView):
    """数据统计 API。"""

    url = "/api/ha_data_store/stats"

    perm_group = "db_viewer"
    name = "api:ha_data_store:stats"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path

        def _stats() -> dict:
            conn = _connect_ro(db_path, timeout=30)
            try:
                # 所有用户表
                tables = [
                    row[0] for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                    ).fetchall()
                    if not _is_internal_table(row[0])
                ]
                table_stats = []
                total_rows = 0
                for tbl in tables:
                    try:
                        cnt = conn.execute(f"SELECT COUNT(*) FROM [{tbl}]").fetchone()[0]
                    except Exception:
                        cnt = 0
                    # 最后记录时间
                    last_dt = ""
                    try:
                        cols = [r[1] for r in conn.execute(f"PRAGMA table_info([{tbl}])")]
                        if "datetime" in cols:
                            r = conn.execute(f"SELECT MAX(datetime) FROM [{tbl}]").fetchone()
                            if r and r[0]:
                                last_dt = str(r[0])
                        elif "on_time" in cols:
                            r = conn.execute(f"SELECT MAX(on_time) FROM [{tbl}]").fetchone()
                            if r and r[0]:
                                last_dt = str(r[0])
                    except Exception as exc:
                        _LOGGER.debug("http_api.py:11355 忽略异常: %s", exc)
                    table_stats.append({"name": tbl, "rows": cnt, "last_datetime": last_dt})
                    total_rows += cnt

                db_size = os.path.getsize(db_path) if os.path.isfile(db_path) else 0
                # 格式化大小
                if db_size < 1024:
                    size_str = f"{db_size} B"
                elif db_size < 1048576:
                    size_str = f"{db_size/1024:.1f} KB"
                else:
                    size_str = f"{db_size/1048576:.2f} MB"

                return {"tables": table_stats, "total_rows": total_rows,
                        "db_size_bytes": db_size, "db_size": size_str}
            finally:
                conn.close()

        try:
            hass: HomeAssistant = request.app["hass"]
            if (resp := self._check_api_enabled(request)):
                return resp
            data = await self._exec_in_executor(hass, _stats)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
