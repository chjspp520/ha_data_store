"""db_viewer 首屏数据聚合专属模块（独立路由，不改动任何现有接口）。

路由（专属命名空间，仅本模块持有）：
  GET /api/ha_data_store/db_viewer/bootstrap      首屏轻量元数据（DOMContentLoaded 使用）
  GET /api/ha_data_store/db_viewer/monitor_bundle  监控页分区数据（loadMonitor 使用）

设计约定：
  1. 继承 _BaseDBView，自动获得 API Key 鉴权 / compress / CRLF 注入防护；
  2. 仅复用各业务模块已暴露的纯同步函数与短 SQL，不 import 任何 View 类，
     不伪造 web.Request，不修改 http_api.py 及其 40+ 路由；
  3. 所有取数在单个 executor 任务内顺序执行（避免 40 个并发 SQLite 连接），
     字段级 try/except 隔离，单字段失败不影响其余；
  4. 安全口径：仅暴露 API Key 权限内字段 —— 不含 SQL / query_def / token 明文 /
     bridge access_token；需要完整定义的管理页仍走原接口按需获取；
  5. 每个字段的返回结构与对应原接口一致，前端可直接消费并保留原接口 fallback。
"""

from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

from homeassistant.core import HomeAssistant
from aiohttp import web

from ...core.api_base import _BaseDBView, _safe_error
from ..settings.app_settings import get_list
from ...const import (
    DOMAIN,
    TABLE_API_ENDPOINTS,
    TABLE_ATTR_TYPE_DEFS,
    TABLE_AUTOMATIONS,
    TABLE_BRIDGE_CONNECTIONS,
    TABLE_BRIDGE_ENTITIES,
    TABLE_CUSTOM_ROUTES,
    TABLE_MEDIA_PLAYLISTS,
    TABLE_MEDIA_SONGS,
    TABLE_PUSH_TARGETS,
    TODAY_IN_HISTORY_EXCLUDE_SETTING_KEY,
)

_LOGGER = logging.getLogger(__name__)


def _connect(db_path: str) -> sqlite3.Connection:
    conn = _connect_ro(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _mask_secret(value: Any) -> str:
    """脱敏 token / access_token：仅保留存在性提示，不返回明文。"""
    return "***" if value else ""


# --------------------------------------------------------------------------- #
#  A 组：首屏轻量元数据（bootstrap）
#  每个函数返回 dict，字段与原接口响应对齐；db_path / hass 由统一调度器传入
# --------------------------------------------------------------------------- #

def _recent_exclude(db_path: str, hass: HomeAssistant) -> dict:
    from ..recent_devices.recent_devices import get_exclude_entities
    items = get_exclude_entities(db_path)
    return {"exclude": items, "count": len(items)}


def _onthisday_exclude(db_path: str, hass: HomeAssistant) -> dict:
    items = get_list(db_path, TODAY_IN_HISTORY_EXCLUDE_SETTING_KEY)
    return {"exclude": items, "count": len(items)}


def _attr_types(db_path: str, hass: HomeAssistant) -> dict:
    from ...const import get_attr_table_name
    conn = _connect(db_path)
    try:
        rows = _rows(conn, f"SELECT * FROM {TABLE_ATTR_TYPE_DEFS} ORDER BY type_name")
        for row in rows:
            tn = row.get("type_name", "")
            r2 = conn.execute(
                "SELECT collect_mode, collect_interval FROM entity_configs "
                "WHERE category = 'attribute' AND attr_type = ? AND enabled = 1 LIMIT 1",
                (tn,),
            ).fetchone()
            row["collect_mode"] = (r2["collect_mode"] or "") if r2 else ""
            row["collect_interval"] = (r2["collect_interval"] or 30) if r2 else 30
            try:
                tbl = get_attr_table_name(tn)
                r3 = conn.execute(f'SELECT MAX(datetime) AS t FROM "{tbl}"').fetchone()
                row["last_data_time"] = (r3[0] if r3 and r3[0] else "")
            except sqlite3.Error:
                row["last_data_time"] = ""
        stats = hass.data.get(DOMAIN, {}).get("_attr_trigger_stats", {})
        for row in rows:
            st = stats.get(row.get("type_name"), {})
            row["last_trigger_count"] = st.get("count", 0)
            row["last_trigger_time"] = st.get("time", "")
        return {"data": rows}
    finally:
        conn.close()


def _metrics(db_path: str, hass: HomeAssistant) -> dict:
    from ..metrics.metrics import list_metrics_sync
    items = list_metrics_sync(db_path, "", False, "")
    return {"metrics": items, "count": len(items)}


def _daily_stats(db_path: str, hass: HomeAssistant) -> dict:
    from ..daily_stats.daily_stats import list_configs_sync
    items = list_configs_sync(db_path, False)
    return {"items": items, "count": len(items)}


def _ph_users(db_path: str, hass: HomeAssistant) -> dict:
    from ..health import store as ph_store
    users = ph_store.list_users(db_path, with_token=False)
    return {"users": users}


def _billhub_users(db_path: str, hass: HomeAssistant) -> dict:
    from ..bill_hub import store as bill_store
    rows = bill_store.list_users(db_path, False)
    return {"items": rows}


def _billhub_sources(db_path: str, hass: HomeAssistant) -> dict:
    from ..bill_hub import store as bill_store
    rows = bill_store.list_sources(db_path, "")
    return {"items": rows}


def _billhub_columns(db_path: str, hass: HomeAssistant) -> dict:
    from ..bill_hub.api import DEFAULT_MAP
    from ..bill_hub.personal_bill import _BILL_WRITE_COLS
    return {"columns": list(_BILL_WRITE_COLS), "default_map": DEFAULT_MAP}


def _routes(db_path: str, hass: HomeAssistant) -> dict:
    """API Key 口径：只返回对外字段，不含 sql_statement / query_def。"""
    conn = _connect(db_path)
    try:
        rows = _rows(
            conn,
            f"SELECT route_path, description, source, enabled, max_rows, param_schema "
            f"FROM {TABLE_CUSTOM_ROUTES} ORDER BY route_path",
        )
        return {"data": rows, "full": False}
    finally:
        conn.close()


def _ext_manage(db_path: str, hass: HomeAssistant) -> dict:
    """只返回 API Key 可见的定义摘要（参数通过 _bv2_param_schema 提取，不含原始 query_def）。"""
    from ..query.query_builder import _bv2_param_schema
    conn = _connect(db_path)
    try:
        rows = _rows(
            conn,
            f"SELECT name, title, description, enabled, max_rows, created_at, updated_at, query_def "
            f"FROM {TABLE_API_ENDPOINTS} ORDER BY name",
        )
        out = []
        for item in rows:
            raw = item.pop("query_def", None) or "{}"
            try:
                qd = json.loads(raw)
            except Exception:
                qd = {}
            if isinstance(qd, dict):
                item["table"] = qd.get("table") or ""
                item["params"] = _bv2_param_schema(qd)
            else:
                item["table"] = ""
                item["params"] = {}
            out.append(item)
        return {"data": out}
    finally:
        conn.close()


def _push_targets(db_path: str, hass: HomeAssistant) -> dict:
    conn = _connect(db_path)
    try:
        rows = _rows(conn, f"SELECT * FROM {TABLE_PUSH_TARGETS} ORDER BY entity_id, id")
        for row in rows:
            for k in ("field_mapping", "param_constraints", "allowed_actions"):
                raw = row.get(k)
                if isinstance(raw, str):
                    try:
                        row[k] = json.loads(raw) if raw.strip() else ({} if k != "allowed_actions" else [])
                    except Exception:
                        row[k] = {} if k != "allowed_actions" else []
                elif raw is None:
                    row[k] = {} if k != "allowed_actions" else []
            for k in ("control_enabled", "allow_raw_service", "enabled"):
                row[k] = 1 if row.get(k) else 0
            for k in list(row):
                low = k.lower()
                if low in ("token", "access_token", "secret") or low.endswith("_token"):
                    row[k] = _mask_secret(row[k])
        return {"data": rows}
    finally:
        conn.close()


def _comm_tokens(db_path: str, hass: HomeAssistant) -> dict:
    from ..comm.comm_post import list_tokens
    rows = list_tokens(db_path)
    for row in rows:
        if isinstance(row, dict) and row.get("token"):
            row["token"] = _mask_secret(row["token"])
    return {"tokens": rows}


def _stats(db_path: str, hass: HomeAssistant) -> dict:
    conn = _connect(db_path)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()]
        table_stats, total_rows = [], 0
        for tbl in tables:
            try:
                cnt = conn.execute(f"SELECT COUNT(*) FROM [{tbl}]").fetchone()[0]
            except Exception:
                cnt = 0
            last_dt = ""
            try:
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info([{tbl}])")]
                for time_col in ("datetime", "on_time"):
                    if time_col in cols:
                        r = conn.execute(f"SELECT MAX({time_col}) FROM [{tbl}]").fetchone()
                        if r and r[0]:
                            last_dt = str(r[0])
                        break
            except Exception:
                pass
            table_stats.append({"name": tbl, "rows": cnt, "last_datetime": last_dt})
            total_rows += cnt
        db_size = os.path.getsize(db_path) if os.path.isfile(db_path) else 0
        size_str = (f"{db_size} B" if db_size < 1024 else
                    f"{db_size / 1024:.1f} KB" if db_size < 1048576 else
                    f"{db_size / 1048576:.2f} MB")
        # 与 StatsView.get 对齐：业务数据放在 data 字段内
        return {"data": {"tables": table_stats, "total_rows": total_rows,
                         "db_size_bytes": db_size, "db_size": size_str}}
    finally:
        conn.close()


def _media_playlists(db_path: str, hass: HomeAssistant) -> dict:
    conn = _connect(db_path)
    try:
        rows = _rows(conn, f"SELECT * FROM {TABLE_MEDIA_PLAYLISTS} ORDER BY user_name, name")
        playlists = []
        for d in rows:
            songs = _rows(
                conn,
                f"SELECT id, playlist_id, sort_order, media_content_id, media_type, "
                f"title, artist, album, duration, has_cover, has_lyrics, extra, "
                f"created_at, updated_at FROM {TABLE_MEDIA_SONGS} "
                f"WHERE playlist_id = ? ORDER BY sort_order",
                (d["id"],),
            )
            d["songs"] = songs
            d["song_count"] = len(songs)
            playlists.append(d)
        # 与 MediaPlaylistsView.get 对齐：业务数据放在 data 字段内
        return {"data": {"playlists": playlists, "total": len(rows)}}
    finally:
        conn.close()


def _power_energy_configs(db_path: str, hass: HomeAssistant) -> dict:
    from ..power.power_energy import PowerEnergyManager
    mgr = PowerEnergyManager(hass, hass.data.get(DOMAIN, {}).get("entry_id", ""))
    return {"data": mgr.load_configs()}


def _footprint_overview(db_path: str, hass: HomeAssistant) -> dict:
    from ..footprint.footprint import _overview
    return {"user": "all", **_overview(db_path, None)}


def _footprint_users(db_path: str, hass: HomeAssistant) -> dict:
    from ..footprint.footprint import _tz, _user_stats
    items = _user_stats(db_path, _tz(hass))
    return {"users": [x["user"] for x in items], "items": items}


def _event_store_configs(db_path: str, hass: HomeAssistant) -> dict:
    from ..event_store import store as ev_store
    conn = _connect(db_path)
    try:
        return {"items": ev_store.list_configs(conn)}
    finally:
        conn.close()


BOOTSTRAP_FIELDS: dict[str, Callable[[str, HomeAssistant], dict]] = {
    "recent_exclude": _recent_exclude,
    "onthisday_exclude": _onthisday_exclude,
    "attr_types": _attr_types,
    "metrics": _metrics,
    "daily_stats": _daily_stats,
    "ph_users": _ph_users,
    "billhub_users": _billhub_users,
    "billhub_sources": _billhub_sources,
    "billhub_columns": _billhub_columns,
    "routes": _routes,
    "ext_manage": _ext_manage,
    "push_targets": _push_targets,
    "comm_tokens": _comm_tokens,
    "stats": _stats,
    "media_playlists": _media_playlists,
    "power_energy_configs": _power_energy_configs,
    "footprint_overview": _footprint_overview,
    "footprint_users": _footprint_users,
    "event_store_configs": _event_store_configs,
}


# --------------------------------------------------------------------------- #
#  B 组：监控页独有数据（monitor_bundle）
#  与 A 组重叠的字段由前端直接复用 bootstrap 缓存，不重复传输
# --------------------------------------------------------------------------- #

def _event_store_periods(db_path: str, hass: HomeAssistant) -> dict:
    from ..event_store import store as ev_store
    conn = _connect(db_path)
    try:
        return ev_store.query_periods(conn, {})
    finally:
        conn.close()


def _event_store_latest(db_path: str, hass: HomeAssistant) -> dict:
    from ..event_store import store as ev_store
    conn = _connect(db_path)
    try:
        return ev_store.query_events(conn, {"size": "1"})
    finally:
        conn.close()


def _bridge_connections(db_path: str, hass: HomeAssistant) -> dict:
    conn = _connect(db_path)
    try:
        rows = _rows(conn, f"SELECT * FROM {TABLE_BRIDGE_CONNECTIONS} ORDER BY id")
        for row in rows:
            for k in ("access_token", "token", "secret"):
                if k in row:
                    row[k] = _mask_secret(row[k])
        return {"data": rows}
    finally:
        conn.close()


def _bridge_entities(db_path: str, hass: HomeAssistant) -> dict:
    conn = _connect(db_path)
    try:
        return {"data": _rows(
            conn, f"SELECT * FROM {TABLE_BRIDGE_ENTITIES} ORDER BY connection_id, entity_id"
        )}
    finally:
        conn.close()


def _virtual_devices(db_path: str, hass: HomeAssistant) -> dict:
    from ...const import DOMAIN as _DOMAIN
    light_keys = ("brightness", "color_mode", "color_temp_kelvin",
                  "min_color_temp_kelvin", "max_color_temp_kelvin",
                  "rgb_color", "hs_color", "supported_color_modes")
    data = []
    for d in hass.data.get(_DOMAIN, {}).get("virtual_devices", []):
        st = hass.states.get(d["entity_id"])
        attrs = dict(st.attributes) if st is not None else {}
        data.append({
            "entity_id": d["entity_id"], "device_type": d["device_type"],
            "device_name": d["device_name"], "entity_count": d["entity_count"],
            "state": st.state if st is not None else None,
            "attributes": {k: attrs[k] for k in light_keys if attrs.get(k) is not None},
        })
    return {"data": data}


def _automations(db_path: str, hass: HomeAssistant) -> dict:
    from ..automations.api import _json_field
    conn = _connect(db_path)
    try:
        total = conn.execute(f"SELECT COUNT(*) AS c FROM {TABLE_AUTOMATIONS}").fetchone()["c"]
        rows = _rows(conn, f"SELECT * FROM {TABLE_AUTOMATIONS} ORDER BY id DESC LIMIT ? OFFSET ?", (200, 0))
        for row in rows:
            row["trigger_config"] = _json_field(row.get("trigger_config"), {})
            row["conditions"] = _json_field(row.get("conditions"), [])
            row["actions"] = _json_field(row.get("actions"), [])
        return {"total": total, "page": 1, "size": 200, "items": rows}
    finally:
        conn.close()


def _timer_summary(db_path: str, hass: HomeAssistant) -> dict:
    from ..timer_elves.timer_elves_api import _SUMMARY_KEYS
    # coordinator 由注册的 View 持有，首屏摘要调用独立只读轻量 SQL 兜底（避免耦合 coordinator）
    conn = _connect(db_path)
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        summary = {}
        if "timer_tasks" in tables:
            summary["active_tasks"] = conn.execute(
                "SELECT COUNT(*) FROM timer_tasks WHERE status='active'"
            ).fetchone()[0]
            summary["total_tasks"] = conn.execute("SELECT COUNT(*) FROM timer_tasks").fetchone()[0]
        return {k: summary.get(k, 0) for k in _SUMMARY_KEYS}
    finally:
        conn.close()


def _helper(db_path: str, hass: HomeAssistant) -> dict:
    """与 HelperView.get 等价：读内存态 helper_entities。"""
    items = hass.data.get(DOMAIN, {}).get("helper_entities", [])
    data = [{"entity_id": d["entity_id"], "source_type": d["source_type"],
             "source_entity_id": d["source_entity_id"], "device_name": d["device_name"],
             "entity_count": d.get("entity_count", 1)}
            for d in items]
    return {"data": data, "count": len(data)}


def _ph_meta(db_path: str, hass: HomeAssistant) -> dict:
    from ..health import store as ph_store
    return ph_store.run_query(db_path, "ph_meta", {"type": "ph_meta"})


def _ph_status(db_path: str, hass: HomeAssistant) -> dict:
    """按 ph_users 的用户列表一次性取所有人的 ph_status，返回 {person_key: result}。"""
    from ..health import store as ph_store
    users = ph_store.list_users(db_path, with_token=False)
    out: dict[str, Any] = {}
    for u in users:
        pk = str(u.get("person_key") or "").strip()
        if not pk:
            continue
        try:
            out[pk] = ph_store.run_query(
                db_path, "ph_status", {"type": "ph_status", "person": pk}
            )
        except Exception as exc:  # noqa: BLE001
            out[pk] = {"success": False, "error": _safe_error(exc)}
    return out


def _entity_groups(db_path: str, hass: HomeAssistant) -> dict:
    """与 EntityGroupListView.get(?enabled=all&include_members=1) 等价。"""
    from ..entity_group.entity_group_store import EntityGroupStore
    store = EntityGroupStore(db_path)
    result = store.list_groups(
        None, None, None, None, None, True, "sort", None, 0
    )
    version = store.get_version()
    return {"success": True, "groups": result["groups"],
            "total": result["total"], "version": version["version"]}


MONITOR_FIELDS: dict[str, Callable[[str, HomeAssistant], dict]] = {
    "event_store_periods": _event_store_periods,
    "event_store_latest": _event_store_latest,
    "bridge_connections": _bridge_connections,
    "bridge_entities": _bridge_entities,
    "virtual_devices": _virtual_devices,
    "automations": _automations,
    "timer_summary": _timer_summary,
    "helper": _helper,
    "ph_meta": _ph_meta,
    "ph_status": _ph_status,
    "entity_groups": _entity_groups,
}


def _collect(db_path: str, hass: HomeAssistant,
             fields: dict[str, Callable[[str, HomeAssistant], dict]]) -> tuple[dict, dict]:
    """单线程顺序取数，字段级异常隔离。"""
    data: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for key, fn in fields.items():
        try:
            data[key] = fn(db_path, hass)
        except Exception as exc:  # noqa: BLE001
            errors[key] = _safe_error(exc)
            _LOGGER.debug("[db_viewer_bootstrap] 字段 %s 取数失败: %s", key, exc)
    return data, errors


# 短时聚合缓存：连续刷新 / 多标签打开时避免重复全量扫描（_stats 等）
_BOOT_CACHE: dict[tuple, tuple[float, dict, dict]] = {}
_BOOT_TTL = 5.0


def _db_stamp(db_path: str) -> tuple:
    """含 WAL 的文件指纹：WAL 模式下主库 mtime 可能不变，必须一并检查。"""
    try:
        st = os.stat(db_path)
        wal = db_path + "-wal"
        wst = os.stat(wal) if os.path.isfile(wal) else None
        return (db_path, st.st_mtime_ns, st.st_size,
                wst.st_mtime_ns if wst else 0, wst.st_size if wst else 0)
    except OSError:
        return (db_path, 0, 0, 0, 0)


class _BootstrapBaseView(_BaseDBView):
    """两个专属接口的共享基类：单次鉴权 + 短时缓存 + executor 顺序聚合 + 字段级错误隔离。"""

    fields: dict[str, Callable[[str, HomeAssistant], dict]] = {}

    def __init__(self, db_path: str, hass: HomeAssistant) -> None:
        super().__init__(db_path)
        self._hass = hass

    def _cache_key(self) -> tuple:
        return (self.name, _db_stamp(self._db_path))

    def _cache_hit(self, key: tuple) -> web.Response | None:
        hit = _BOOT_CACHE.get(key)
        if hit and time.monotonic() - hit[0] < _BOOT_TTL:
            return self.json({"success": True, "data": hit[1], "errors": hit[2]})
        return None

    def _cache_store(self, key: tuple, data: dict, errors: dict) -> None:
        # 每个视图只保留最新一份，避免内存增长且不影响另一视图的缓存
        for k in list(_BOOT_CACHE):
            if k[0] == key[0] and k != key:
                _BOOT_CACHE.pop(k, None)
        _BOOT_CACHE[key] = (time.monotonic(), data, errors)

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        key = self._cache_key()
        if (hit := self._cache_hit(key)) is not None:
            return hit
        data, errors = await self._exec_in_executor(
            self._hass, _collect, self._db_path, self._hass, self.fields
        )
        self._cache_store(key, data, errors)
        return self.json({"success": True, "data": data, "errors": errors})


class DbViewerBootstrapView(_BootstrapBaseView):
    """GET /api/ha_data_store/db_viewer/bootstrap — 首屏轻量元数据聚合。"""

    url = "/api/ha_data_store/db_viewer/bootstrap"
    perm_group = "bootstrap"
    name = "api:ha_data_store:db_viewer_bootstrap"
    fields = BOOTSTRAP_FIELDS


class DbViewerMonitorBundleView(_BootstrapBaseView):
    """GET /api/ha_data_store/db_viewer/monitor_bundle — 监控页独有数据聚合。"""

    url = "/api/ha_data_store/db_viewer/monitor_bundle"

    perm_group = "bootstrap"
    name = "api:ha_data_store:db_viewer_monitor_bundle"
    fields = MONITOR_FIELDS

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        key = self._cache_key()
        if (hit := self._cache_hit(key)) is not None:
            return hit
        data, errors = await self._exec_in_executor(
            self._hass, _collect, self._db_path, self._hass, self.fields
        )
        # 定时精灵依赖 coordinator（异步方法，需在事件循环调用）
        coord = self._hass.data.get(DOMAIN, {}).get("timer_elves")
        if coord is not None:
            try:
                data["timer"] = await coord.get_summary()
            except Exception as exc:  # noqa: BLE001
                errors["timer"] = _safe_error(exc)
            try:
                data["timer_history"] = await coord.get_history(limit=20)
            except Exception as exc:  # noqa: BLE001
                errors["timer_history"] = _safe_error(exc)
        self._cache_store(key, data, errors)
        return self.json({"success": True, "data": data, "errors": errors})


# --------------------------------------------------------------------------- #
#  拆分用静态资源路由（与 health/api.py 的 /ph/ui.js 完全同构：静态 URL + 匿名）
# --------------------------------------------------------------------------- #
_SPLIT_DIR = Path(__file__).resolve().parent.parent.parent / "db_viewer"


class _DbViewerStaticBase(_BaseDBView):
    """静态资源公共实现：读 db_viewer/ 下指定文件，异常只记日志不 500。"""

    requires_auth = False
    auth_public = True  # 纯静态源码，无业务数据（与 ph/ui.js 一致）
    _subdir = ""
    _filename = ""
    _content_type = "text/plain"

    def __init__(self, db_path: str, hass: HomeAssistant) -> None:
        super().__init__(db_path)
        self._hass = hass

    async def get(self, request: web.Request, *args, **kwargs) -> web.Response:
        filename = self._filename or str(request.match_info.get("filename", "") or "")
        if not re.fullmatch(r"[A-Za-z0-9_]+\.(?:js|css)", filename):
            return web.Response(status=404, text="static asset missing")

        def _read_static() -> tuple[str, str]:
            if self._subdir:
                path = _SPLIT_DIR / self._subdir / filename
            else:
                path = _SPLIT_DIR / filename
                # 兼容旧地址：JS 已迁入 js/ 子目录，旧 /db_viewer_static/<name>.js 仍可读取
                if not path.is_file() and filename.endswith(".js"):
                    alt = _SPLIT_DIR / "js" / filename
                    if alt.is_file():
                        path = alt
            return str(path), path.read_text(encoding="utf-8")

        try:
            path, text = await self._hass.async_add_executor_job(_read_static)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.error("[db_viewer_bootstrap] 静态资源读取失败 %s: %s", filename, exc)
            return web.Response(status=404, text="static asset missing")
        # 带版本号（?v=）时启用长缓存；无版本号仍 no-cache，便于调试/回滚
        versioned = bool(request.query.get("v"))
        cache = ("public, max-age=31536000, immutable" if versioned
                 else "no-store, no-cache, must-revalidate")
        ctype = self._content_type or ("text/css" if filename.endswith(".css") else "application/javascript")
        return web.Response(
            text=text,
            content_type=ctype,
            headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff"},
        )


class DbViewerCssView(_DbViewerStaticBase):
    """GET /api/ha_data_store/db_viewer_static/db_viewer.css"""

    url = "/api/ha_data_store/db_viewer_static/db_viewer.css"
    perm_group = "bootstrap"
    name = "api:ha_data_store:db_viewer_static_css"
    _filename = "db_viewer.css"
    _content_type = "text/css"


class DbViewerJsView(_DbViewerStaticBase):
    """GET /api/ha_data_store/db_viewer_static/db_viewer.js"""

    url = "/api/ha_data_store/db_viewer_static/db_viewer.js"
    perm_group = "bootstrap"
    name = "api:ha_data_store:db_viewer_static_js"
    _subdir = "js"
    _filename = "db_viewer.js"
    _content_type = "application/javascript"


class DbViewerAssetView(_DbViewerStaticBase):
    """GET /api/ha_data_store/db_viewer_static/{filename}（拆分后的 js/css 资源）"""

    url = "/api/ha_data_store/db_viewer_static/{filename}"
    perm_group = "bootstrap"
    name = "api:ha_data_store:db_viewer_static_asset"
    _filename = ""
    _content_type = ""


class DbViewerJsAssetView(_DbViewerStaticBase):
    """GET /api/ha_data_store/db_viewer_static/js/{filename}（拆分后的 JS 资源）"""

    url = "/api/ha_data_store/db_viewer_static/js/{filename}"
    perm_group = "bootstrap"
    name = "api:ha_data_store:db_viewer_static_js_asset"
    _subdir = "js"
    _filename = ""
    _content_type = ""


def register_api_views(hass: HomeAssistant, db_path: str) -> None:
    """由 __init__._register_api_views 调用，注册本模块的专属视图。"""
    hass.http.register_view(DbViewerBootstrapView(db_path, hass))
    hass.http.register_view(DbViewerMonitorBundleView(db_path, hass))
    hass.http.register_view(DbViewerCssView(db_path, hass))
    hass.http.register_view(DbViewerJsView(db_path, hass))
    hass.http.register_view(DbViewerAssetView(db_path, hass))
    hass.http.register_view(DbViewerJsAssetView(db_path, hass))
