"""设备桥接 HTTP 视图：连接与代理实体管理 / 重新加载。"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DOMAIN, TABLE_BRIDGE_CONNECTIONS, TABLE_BRIDGE_ENTITIES
from ...core.api_base import _BaseDBView, _safe_error, _safe_outbound_url
from ...core.utils.db_util import open_db

_LOGGER = logging.getLogger(__name__)


class BridgeConnectionsView(_BaseDBView):
    """桥接连接管理。"""

    url = "/api/ha_data_store/bridge/connections"
    perm_group = "db_edit"
    name = "api:ha_data_store:bridge_connections"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        db_path = self._db_path
        check = self._check_api_enabled(request)
        if check is not None:
            return check

        def _list():
            conn = sqlite3.connect(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                rows = [dict(r) for r in conn.execute(
                    f"SELECT * FROM {TABLE_BRIDGE_CONNECTIONS} ORDER BY id"
                ).fetchall()]
                for row in rows:
                    if row.get("access_token"):
                        row["access_token"] = "***"
                return rows
            finally:
                conn.close()

        try:
            data = await self._exec_in_executor(hass, _list)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        db_path = self._db_path
        check = self._check_api_enabled(request)
        if check is not None:
            return check

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为 JSON 对象"}, status_code=400)

        cid_raw = body.get("id")
        updating = cid_raw not in (None, "", 0, "0")
        cid = 0
        old = {}
        if updating:
            try:
                cid = int(cid_raw)
            except (TypeError, ValueError):
                return self.json({"success": False, "error": "id 必须为整数"}, status_code=400)

            def _get_old():
                conn = open_db(db_path, timeout=30)
                conn.row_factory = sqlite3.Row
                try:
                    row = conn.execute(
                        f"SELECT * FROM {TABLE_BRIDGE_CONNECTIONS} WHERE id = ?", (cid,)
                    ).fetchone()
                    return dict(row) if row else None
                finally:
                    conn.close()

            old = await self._exec_in_executor(hass, _get_old) or {}
            if not old:
                return self.json({"success": False, "error": f"连接 {cid} 不存在"}, status_code=404)

        # 部分更新：只传 enabled 也可以（启停）；编辑时令牌留空 = 保持原令牌不变
        remote_url = str(body.get("remote_url", old.get("remote_url", "")) or "").strip().rstrip("/")
        access_token = str(body.get("access_token") or "").strip() or str(old.get("access_token") or "")
        name = str(body.get("name", old.get("name", "")) or "").strip()
        if "verify_ssl" in body:
            verify_ssl = 1 if body.get("verify_ssl") else 0
        else:
            verify_ssl = int(old.get("verify_ssl", 1) or 0) if updating else 1
        if "enabled" in body:
            enabled = 1 if body.get("enabled") else 0
        else:
            enabled = int(old.get("enabled", 1) or 0) if updating else 1

        if not remote_url or not access_token:
            return self.json({"success": False, "error": "remote_url 和 access_token 必填"}, status_code=400)
        ok_url, err_url = await self._exec_in_executor(
            hass, _safe_outbound_url, remote_url, allow_lan=True)
        if not ok_url:
            return self.json({"success": False, "error": err_url}, status_code=400)

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if updating:
            def _update():
                conn = open_db(db_path, timeout=30)
                try:
                    conn.execute(
                        f"UPDATE {TABLE_BRIDGE_CONNECTIONS} SET name = ?, remote_url = ?, "
                        "access_token = ?, verify_ssl = ?, enabled = ?, updated_at = ? WHERE id = ?",
                        (name, remote_url, access_token, verify_ssl, enabled, now, cid),
                    )
                    conn.commit()
                finally:
                    conn.close()

            try:
                await self._exec_in_executor(hass, _update)
                return self.json({"success": True, "id": cid,
                                  "message": f"连接 {cid} 已更新"})
            except Exception as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        def _add():
            conn = open_db(db_path, timeout=30)
            try:
                conn.execute(
                    f"INSERT INTO {TABLE_BRIDGE_CONNECTIONS} (name, remote_url, access_token, verify_ssl, enabled, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (name, remote_url, access_token, verify_ssl, enabled, now, now),
                )
                conn.commit()
                cid2 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                return cid2
            finally:
                conn.close()

        try:
            cid2 = await self._exec_in_executor(hass, _add)
            return self.json({"success": True, "id": cid2})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        db_path = self._db_path
        check = self._check_api_enabled(request)
        if check is not None:
            return check

        cid_str = request.query.get("id", "")
        if not cid_str:
            return self.json({"success": False, "error": "缺少 id 参数"}, status_code=400)
        try:
            cid = int(cid_str)
        except ValueError:
            return self.json({"success": False, "error": "id 必须为整数"}, status_code=400)

        # 先查出该连接下所有桥接实体的 entity_id
        def _query_entity_ids() -> list[str]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                rows = conn.execute(
                    f"SELECT entity_id FROM {TABLE_BRIDGE_ENTITIES} WHERE connection_id = ?",
                    (cid,),
                ).fetchall()
                return [r[0] for r in rows]
            finally:
                conn.close()

        entity_ids = await self._exec_in_executor(hass, _query_entity_ids)

        # 清理 HA 中的实体：entity_registry + state_machine + 内存实例
        if entity_ids:
            from homeassistant.helpers import entity_registry as er
            reg = er.async_get(hass)
            instances = hass.data.get(DOMAIN, {}).get("bridge_entity_instances", {})
            for eid in entity_ids:
                reg_entry = reg.async_get(eid)
                if reg_entry and reg_entry.platform == DOMAIN:
                    reg.async_remove(eid)
                    hass.states.async_remove(eid)
                instances.pop(eid, None)

        def _delete():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(f"DELETE FROM {TABLE_BRIDGE_ENTITIES} WHERE connection_id = ?", (cid,))
                conn.execute(f"DELETE FROM {TABLE_BRIDGE_CONNECTIONS} WHERE id = ?", (cid,))
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _delete)
            _LOGGER.warning("[HDS] 桥接连接删除清理 entities=%d", len(entity_ids))
            return self.json({"success": True, "message": f"连接 {cid} 已删除"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class BridgeEntitiesView(_BaseDBView):
    """桥接实体管理。"""

    url = "/api/ha_data_store/bridge/entities"

    perm_group = "db_edit"
    name = "api:ha_data_store:bridge_entities"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        db_path = self._db_path
        check = self._check_api_enabled(request)
        if check is not None:
            return check

        conn_id_str = request.query.get("connection_id", "")

        def _list():
            conn = sqlite3.connect(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                if conn_id_str:
                    conn_id = int(conn_id_str)
                    rows = [dict(r) for r in conn.execute(
                        f"SELECT * FROM {TABLE_BRIDGE_ENTITIES} WHERE connection_id = ? ORDER BY entity_id",
                        (conn_id,),
                    ).fetchall()]
                else:
                    rows = [dict(r) for r in conn.execute(
                        f"SELECT * FROM {TABLE_BRIDGE_ENTITIES} ORDER BY connection_id, entity_id"
                    ).fetchall()]
                return rows
            finally:
                conn.close()

        try:
            data = await self._exec_in_executor(hass, _list)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        db_path = self._db_path
        check = self._check_api_enabled(request)
        if check is not None:
            return check

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)

        connection_id = body.get("connection_id")
        entity_ids = body.get("entity_ids", [])

        if not connection_id:
            return self.json({"success": False, "error": "connection_id 必填"}, status_code=400)
        if not entity_ids or not isinstance(entity_ids, list):
            return self.json({"success": False, "error": "entity_ids 必须为非空数组"}, status_code=400)
        if not all(isinstance(x, str) for x in entity_ids):
            return self.json({"success": False, "error": "entity_ids 每项必须为实体 ID 字符串"}, status_code=400)

        # 域白名单校验：不支持的域写入后永远不会生成实体，提前明确拒绝
        from .bridge_entities import SUPPORTED_BRIDGE_DOMAINS
        bad_domains = sorted({
            str(eid).strip().split(".", 1)[0]
            for eid in entity_ids
            if "." in str(eid) and str(eid).strip().split(".", 1)[0] not in SUPPORTED_BRIDGE_DOMAINS
        })
        if bad_domains:
            return self.json({
                "success": False,
                "error": "不支持的实体域：" + "、".join(bad_domains)
                         + "（支持：" + "、".join(SUPPORTED_BRIDGE_DOMAINS) + "）",
            }, status_code=400)

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        def _add():
            conn = sqlite3.connect(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                count = 0
                added_ids = []
                for eid in entity_ids:
                    eid = eid.strip()
                    if not eid or "." not in eid:
                        continue
                    cursor = conn.execute(
                        f"INSERT OR IGNORE INTO {TABLE_BRIDGE_ENTITIES} (connection_id, entity_id, enabled, created_at) "
                        "VALUES (?, ?, 1, ?)",
                        (connection_id, eid, now),
                    )
                    if cursor.rowcount:
                        count += 1
                        added_ids.append(eid)
                conn.commit()
                rows = []
                if added_ids:
                    ph = ",".join("?" for _ in added_ids)
                    rows = [dict(r) for r in conn.execute(
                        f"SELECT be.entity_id, be.connection_id, bc.remote_url, bc.access_token, bc.verify_ssl "
                        f"FROM {TABLE_BRIDGE_ENTITIES} be "
                        f"JOIN bridge_connections bc ON be.connection_id = bc.id "
                        f"WHERE be.connection_id = ? AND be.entity_id IN ({ph})",
                        (connection_id, *added_ids),
                    ).fetchall()]
                return count, added_ids, rows
            finally:
                conn.close()

        try:
            count, added_ids, rows = await self._exec_in_executor(hass, _add)
            # 运行期动态创建实体（无需重载集成），并立即同步远程当前状态
            created: list[str] = []
            if rows:
                from .bridge_entities import async_add_bridge_entities
                try:
                    created = await async_add_bridge_entities(hass, rows)
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.warning("[bridge] 动态新增桥接实体失败（重启/重载后可生效）: %s", exc)
            return self.json({"success": True, "added": count, "created": created})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        db_path = self._db_path
        check = self._check_api_enabled(request)
        if check is not None:
            return check

        eid_str = request.query.get("id", "")
        if not eid_str:
            return self.json({"success": False, "error": "缺少 id 参数"}, status_code=400)
        try:
            eid = int(eid_str)
        except ValueError:
            return self.json({"success": False, "error": "id 必须为整数"}, status_code=400)

        # 先查出该桥接实体的 entity_id 与所属连接
        def _query_entity_id() -> tuple[str, int | None]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                row = conn.execute(
                    f"SELECT entity_id, connection_id FROM {TABLE_BRIDGE_ENTITIES} WHERE id = ?",
                    (eid,),
                ).fetchone()
                return (row[0], row[1]) if row else ("", None)
            finally:
                conn.close()

        ent_id, conn_id = await self._exec_in_executor(hass, _query_entity_id)

        # 清理 HA 中的实体（移除平台实体 + 实体注册表 + 状态机 + 运行期实例）
        if ent_id:
            from homeassistant.helpers import entity_registry as er
            reg = er.async_get(hass)
            instances = hass.data.get(DOMAIN, {}).get("bridge_entity_instances", {})
            inst = instances.pop(ent_id, None)
            if inst is not None:
                async_remove = getattr(inst, "async_remove", None)
                if async_remove is not None:
                    try:
                        await async_remove()
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.debug("[bridge] 移除桥接实体实例失败 %s: %s", ent_id, exc)
            reg_entry = reg.async_get(ent_id)
            owned = inst is not None
            if reg_entry and reg_entry.platform == DOMAIN:
                reg.async_remove(ent_id)
                owned = True
            if owned:
                hass.states.async_remove(ent_id)
            manager = hass.data.get(DOMAIN, {}).get("bridge_manager")
            if manager is not None:
                try:
                    manager.unregister_entity(conn_id, ent_id)
                except Exception:  # noqa: BLE001
                    pass

        def _delete():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(f"DELETE FROM {TABLE_BRIDGE_ENTITIES} WHERE id = ?", (eid,))
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _delete)
            _LOGGER.warning("[HDS] 桥接实体删除清理 entity=%s id=%s", ent_id, eid)
            return self.json({"success": True, "message": f"桥接实体 {eid} 已删除"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class BridgeReloadView(_BaseDBView):
    """重新加载桥接配置（重连 WebSocket + 重建实体）。

    POST /api/ha_data_store/bridge/reload
    """

    url = "/api/ha_data_store/bridge/reload"

    perm_group = "db_edit"
    name = "api:ha_data_store:bridge_reload"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check

        entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
        if not entry_id:
            return self.json({"success": False, "error": "集成条目未找到"}, status_code=500)

        # 先保存 entry_id（重载期间 hass.data[DOMAIN] 会被清理）
        try:
            await hass.config_entries.async_reload(entry_id)
            return self.json({"success": True, "message": "桥接已重新加载，实体已刷新"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
