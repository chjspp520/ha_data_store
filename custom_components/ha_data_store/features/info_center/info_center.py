"""信息中心模块 — device_history 事件推送 + 历史查询 + 配置。

设计
----
1. **实时**：每次 device_history 会话行写入后，延迟 4 秒重新读库（等 user_actions
   异步回填完成），组装全字段 payload，通过 HA 事件总线发 `ha_data_store_device_event`。
   on/off 各一条。延迟写死 4 秒；锁冲突等极端情况下来源可能仍是 external（接受）。
2. **历史**：`GET /api/ha_data_store/device_events` 独立 API，支持
   entity_id / user_name / action / source_type / room / start / end / limit / offset，
   start/end 支持 YYYY-MM-DD 与 YYYY-MM-DD HH:MM:SS 两种精度。
3. **配置**：`GET/POST /api/ha_data_store/info_center_settings` 存 api_settings，
   保存即时生效（每次事件/查询都重新读配置），不重启 HA。
4. **sensor 数据**：`build_stats(db_path, limit)` 供 DeviceEventsSensor 使用，
   state = 今日事件数，latest 条数由配置控制。

边界
----
- 全部旁路：任何异常都吞掉，绝不影响 device_history 写库主流程。
- 黑名单过滤：排除列表为空 = 全量推送。
- 不改历史数据；不写新表（配置存 api_settings，事件不落库）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView, _get_local_iso, _safe_error
from ...core.security import settings_cache as _settings_cache
from ...core.utils.logger import get_logger as _log_local
from ..settings.app_settings import get_list
from ...const import (
    DEFAULT_TIMEZONE,
    DOMAIN,
    INFO_CENTER_EVENT,
    INFO_CENTER_DELAY_SECONDS,
    TABLE_API_SETTINGS,
    TABLE_DEVICE_HISTORY,
)
from ...core.utils.db_util import open_db

_LOGGER = logging.getLogger(__name__)

# ── 常量 ──────────────────────────────────────────────────────────────────────
EVENT_DELAY_SECONDS = INFO_CENTER_DELAY_SECONDS  # 写死 4 秒，等 user_actions 异步回填

CFG_ENABLED = "info_center_enabled"
CFG_EXCLUDE = "info_center_exclude_entities"
CFG_ATTR_LIMIT = "info_center_attr_limit"
DEFAULT_ATTR_LIMIT = 10

_CFG_DEFAULTS: dict[str, str] = {
    CFG_ENABLED: "1",
    CFG_EXCLUDE: "[]",
    CFG_ATTR_LIMIT: str(DEFAULT_ATTR_LIMIT),
}

# device_history 全字段（事件 payload 与 API 返回共用，保证前端拿到完整信息）
_EVENT_FIELDS: tuple[str, ...] = (
    "id", "entity_id", "name", "on_time", "off_time", "on_power", "off_power",
    "energy_consumed", "duration", "cross_day", "room", "state_attr", "now_kwh",
    "on_user", "off_user", "on_snapshot", "off_snapshot", "icon",
    "on_source_type", "on_source_id", "on_source_name",
    "off_source_type", "off_source_id", "off_source_name",
)


# ── 配置读写 ──────────────────────────────────────────────────────────────────
def _read_cfg_sync(db_path: str, key: str) -> str:
    try:
        conn = open_db(db_path, timeout=30)
        try:
            row = conn.execute(
                f"SELECT svalue FROM {TABLE_API_SETTINGS} WHERE skey = ?", (key,)
            ).fetchone()
            return (row[0] if row else "") or _CFG_DEFAULTS.get(key, "")
        finally:
            conn.close()
    except Exception as exc:
        _LOGGER.debug("info_center.py:56 读配置失败 key=%s: %s", key, exc)
        return _CFG_DEFAULTS.get(key, "")


def _write_cfg_sync(db_path: str, key: str, value: str) -> None:
    conn = open_db(db_path, timeout=30)
    try:
        conn.execute(
            f"INSERT OR REPLACE INTO {TABLE_API_SETTINGS} (skey, svalue) VALUES (?, ?)",
            (key, str(value or "")),
        )
        conn.commit()
    finally:
        conn.close()
        _settings_cache.invalidate(db_path)


def load_config(db_path: str) -> dict[str, Any]:
    """每次调用直接读库，保证配置即时生效。"""
    try:
        enabled_raw = _read_cfg_sync(db_path, CFG_ENABLED).strip().lower()
        enabled = enabled_raw not in ("0", "false", "no", "off", "")
        # 排除项复用 app_settings 的列表兼容读法（JSON 数组 / 逗号 / 换行）
        exclude = get_list(db_path, CFG_EXCLUDE)
        try:
            limit = int(_read_cfg_sync(db_path, CFG_ATTR_LIMIT) or DEFAULT_ATTR_LIMIT)
        except (TypeError, ValueError):
            limit = DEFAULT_ATTR_LIMIT
        return {"enabled": enabled, "exclude": exclude, "attr_limit": max(0, min(200, limit))}
    except Exception as exc:
        _LOGGER.debug("info_center.py:80 加载配置失败: %s", exc)
        return {"enabled": True, "exclude": [], "attr_limit": DEFAULT_ATTR_LIMIT}


def should_emit(entity_id: str, config: dict | None = None, db_path: str = "") -> bool:
    """黑名单过滤：未配置排除项 = 全量推送。"""
    try:
        if config is None:
            if not db_path:
                return True
            config = load_config(db_path)
        if not config.get("enabled", True):
            return False
        return entity_id not in set(config.get("exclude") or [])
    except Exception:
        return True


# ── 事件组装 ──────────────────────────────────────────────────────────────────
_JSON_TEXT_FIELDS = ("state_attr", "on_snapshot", "off_snapshot")


def _decode_json_text(value: Any) -> Any:
    """合法 JSON 文本转原生对象；空串/非法内容保持原样。"""
    if not isinstance(value, str):
        return value
    raw = value.strip()
    if not raw:
        return value
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return value


def _normalize_json_fields(data: dict[str, Any]) -> dict[str, Any]:
    """把 device_history 的三个 JSON 文本字段转成原生对象。"""
    for field in _JSON_TEXT_FIELDS:
        if field in data:
            data[field] = _decode_json_text(data[field])
    # 与既有 /query 的 device_history 返回口径一致：空 state_attr = []
    if not data.get("state_attr"):
        data["state_attr"] = []
    return data


def _build_event(row: sqlite3.Row, side: str) -> dict[str, Any]:
    """从一行 device_history 组装全字段事件 payload。"""
    d = dict(row)
    out: dict[str, Any] = {"kind": "device_event", "side": side}
    for field in _EVENT_FIELDS:
        out[field] = d.get(field)
    _normalize_json_fields(out)
    # 事件唯一 id：会话行 id + 侧，便于前端将来按 id 去重（当前单条发送不用）
    out["event_id"] = f"{d.get('id')}:{side}"
    return out


def _read_row_sync(db_path: str, record_id: int) -> sqlite3.Row | None:
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            f"SELECT {', '.join(_EVENT_FIELDS)} FROM {TABLE_DEVICE_HISTORY} WHERE id = ?",
            (record_id,),
        ).fetchone()
    finally:
        conn.close()


# ── 延迟事件 ──────────────────────────────────────────────────────────────────
async def emit_delayed(hass: HomeAssistant, db_path: str, record_id: int, side: str) -> None:
    """延迟 4 秒重新读库并发送事件（不阻塞调用方）。

    正常路径下 user_actions 回填已在此窗口内完成，事件携带最终来源。
    锁冲突等极端情况下来源可能仍是 external —— 明确接受。
    """
    try:
        await asyncio.sleep(EVENT_DELAY_SECONDS)
    except asyncio.CancelledError:
        return
    try:
        cfg = await hass.async_add_executor_job(load_config, db_path)
        if not cfg.get("enabled", True):
            return
        row = await hass.async_add_executor_job(_read_row_sync, db_path, record_id)
        if row is None:
            return
        if not should_emit(row["entity_id"], cfg):
            return
        payload = _build_event(row, side)
        hass.bus.async_fire(INFO_CENTER_EVENT, payload)
        # 刷新 sensor（旁路，失败不影响事件）
        sensor = hass.data.get(DOMAIN, {}).get("device_events_sensor")
        if sensor is not None and hasattr(sensor, "async_refresh_now"):
            try:
                await sensor.async_refresh_now()
            except Exception as exc:
                _LOGGER.debug("info_center.py:145 sensor 刷新失败: %s", exc)
    except Exception as exc:
        _LOGGER.debug("info_center.py:149 延迟事件失败 record=%s: %s", record_id, exc)


def schedule_event(hass: HomeAssistant, db_path: str, record_id: int, side: str) -> None:
    """从状态回调（事件循环内）调用：起一个独立延迟任务，不 await。"""
    if not record_id:
        return
    try:
        hass.async_create_task(emit_delayed(hass, db_path, record_id, side))
    except Exception as exc:
        _LOGGER.debug("info_center.py:160 起延迟任务失败: %s", exc)


# ── sensor 数据 ───────────────────────────────────────────────────────────────
def build_stats(db_path: str, limit: int | None = None) -> dict[str, Any]:
    """信息中心 sensor 数据：今日会话数 + 最近 N 条事件（N 由配置控制）。

    state = 今日开启会话数（on_time 在 today 内）。
    latest 按事件时间倒序：一个会话拆成开启/关闭两条事件，关闭时间不会再丢。
    """
    data: dict[str, Any] = {
        "today": 0, "total": 0, "latest": [], "event": INFO_CENTER_EVENT,
    }
    try:
        cfg = load_config(db_path)
        n = cfg["attr_limit"] if limit is None else max(0, min(200, int(limit)))
        conn = open_db(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            data["total"] = int(conn.execute(
                f"SELECT COUNT(*) FROM {TABLE_DEVICE_HISTORY}"
            ).fetchone()[0])
            today_prefix = datetime.now().strftime("%Y-%m-%d")
            data["today"] = int(conn.execute(
                f"SELECT COUNT(*) FROM {TABLE_DEVICE_HISTORY} WHERE on_time LIKE ?",
                (today_prefix + "%",),
            ).fetchone()[0])
            if n > 0:
                rows = conn.execute(
                    f"SELECT {', '.join(_EVENT_FIELDS)} FROM {TABLE_DEVICE_HISTORY} "
                    f"WHERE on_time LIKE ? ORDER BY on_time DESC",
                    (today_prefix + "%",),
                ).fetchall()
                events: list[dict[str, Any]] = []
                for r in rows:
                    d = dict(r)
                    events.append(_build_event(r, "on"))
                    if d.get("off_time"):
                        events.append(_build_event(r, "off"))
                events.sort(
                    key=lambda e: str(
                        (e.get("off_time") if e.get("side") == "off" else e.get("on_time")) or ""
                    ),
                    reverse=True,
                )
                data["latest"] = events[:n]
        finally:
            conn.close()
    except Exception as exc:
        _LOGGER.debug("info_center.py:190 统计失败: %s", exc)
    return data


# ── 历史查询 API ──────────────────────────────────────────────────────────────
def _normalize_time(value: str, is_end: bool = False) -> str:
    """start/end 支持 YYYY-MM-DD 与 YYYY-MM-DD HH:MM:SS；纯日期补全到当天边界。"""
    raw = (value or "").strip()
    if not raw:
        return ""
    if len(raw) == 10:
        return raw + (" 23:59:59" if is_end else " 00:00:00")
    if len(raw) >= 19:
        return raw[:19]
    return raw


def _query_events_split_sync(
    db_path: str,
    *,
    entity_id: str = "",
    user_name: str = "",
    action: str = "",
    source_type: str = "",
    room: str = "",
    start: str = "",
    end: str = "",
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """事件级查询：一条会话拆成 on/off 两条，按事件时间分页。

    start/end 仍按会话开始时间 on_time 归属日期，与 device_data_periods 口径一致；
    返回总数、分页条数、has_more / next_offset 都按**事件**计算。
    """
    base_where: list[str] = []
    base_args: list[Any] = []
    if entity_id:
        ids = [x.strip() for x in entity_id.replace("，", ",").split(",") if x.strip()]
        if ids:
            base_where.append(f"entity_id IN ({','.join('?' * len(ids))})")
            base_args.extend(ids)
    if room:
        base_where.append("room = ?")
        base_args.append(room)
    lo = _normalize_time(start, False)
    hi = _normalize_time(end, True)
    if lo:
        base_where.append("on_time >= ?")
        base_args.append(lo)
    if hi:
        base_where.append("on_time <= ?")
        base_args.append(hi)
    base_sql = " AND ".join(base_where) if base_where else "1=1"

    event_where: list[str] = []
    event_args: list[Any] = []
    if action in ("on", "off"):
        event_where.append("_side = ?")
        event_args.append(action)
    if user_name:
        event_where.append(
            "((_side = 'on' AND on_user = ?) OR (_side = 'off' AND off_user = ?))"
        )
        event_args.extend([user_name, user_name])
    if source_type:
        event_where.append(
            "((_side = 'on' AND on_source_type = ?) OR (_side = 'off' AND off_source_type = ?))"
        )
        event_args.extend([source_type, source_type])
    event_sql = " AND ".join(event_where) if event_where else "1=1"

    fields = ", ".join(_EVENT_FIELDS)
    cte = (
        "WITH ev AS ("
        f"SELECT {fields}, 'on' AS _side, on_time AS _event_time "
        f"FROM {TABLE_DEVICE_HISTORY} WHERE {base_sql} AND on_time <> '' "
        "UNION ALL "
        f"SELECT {fields}, 'off' AS _side, off_time AS _event_time "
        f"FROM {TABLE_DEVICE_HISTORY} WHERE {base_sql} AND off_time <> ''"
        ")"
    )
    n_limit = max(0, min(1000, int(limit)))
    n_offset = max(0, int(offset))
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        count_args = [*base_args, *base_args, *event_args]
        total = int(conn.execute(
            f"{cte} SELECT COUNT(*) FROM ev WHERE {event_sql}", count_args
        ).fetchone()[0])
        rows = conn.execute(
            f"{cte} SELECT {fields}, _side, _event_time FROM ev WHERE {event_sql} "
            f"ORDER BY _event_time DESC, id DESC LIMIT ? OFFSET ?",
            (*count_args, n_limit, n_offset),
        ).fetchall()
        records: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            side = str(d.pop("_side", "on") or "on")
            event_time = str(d.pop("_event_time", "") or "")
            _normalize_json_fields(d)
            prefix = "on" if side == "on" else "off"
            d["side"] = side
            d["event_time"] = event_time
            d["event_id"] = f"{d.get('id')}:{side}"
            d["kind"] = "device_event"
            d["user"] = d.get(f"{prefix}_user") or ""
            d["source_type"] = d.get(f"{prefix}_source_type") or ""
            d["source_id"] = d.get(f"{prefix}_source_id") or ""
            d["source_name"] = d.get(f"{prefix}_source_name") or ""
            d["snapshot"] = d.get(f"{prefix}_snapshot") or ""
            records.append(d)
        count = len(records)
        has_more = n_offset + count < total
        return {
            "success": True,
            "total": total,
            "count": count,
            "limit": n_limit,
            "offset": n_offset,
            "has_more": has_more,
            "next_offset": (n_offset + count) if has_more else None,
            "split": True,
            "records": records,
        }
    finally:
        conn.close()


def _query_events_sync(
    db_path: str,
    *,
    entity_id: str = "",
    user_name: str = "",
    action: str = "",
    source_type: str = "",
    room: str = "",
    start: str = "",
    end: str = "",
    limit: int = 100,
    offset: int = 0,
    split: bool = False,
) -> dict[str, Any]:
    if split:
        return _query_events_split_sync(
            db_path,
            entity_id=entity_id,
            user_name=user_name,
            action=action,
            source_type=source_type,
            room=room,
            start=start,
            end=end,
            limit=limit,
            offset=offset,
        )
    where: list[str] = []
    args: list[Any] = []

    if entity_id:
        ids = [x.strip() for x in entity_id.replace("，", ",").split(",") if x.strip()]
        if ids:
            where.append(f"entity_id IN ({','.join('?' * len(ids))})")
            args.extend(ids)
    if room:
        where.append("room = ?")
        args.append(room)
    if user_name:
        where.append("(on_user = ? OR off_user = ?)")
        args.extend([user_name, user_name])
    if action in ("on", "off"):
        where.append("off_time = ''" if action == "on" else "off_time <> ''")
    if source_type:
        where.append(
            "(on_source_type = ? OR off_source_type = ?)"
        )
        args.extend([source_type, source_type])
    lo = _normalize_time(start, False)
    hi = _normalize_time(end, True)
    if lo:
        where.append("on_time >= ?")
        args.append(lo)
    if hi:
        where.append("on_time <= ?")
        args.append(hi)

    where_sql = " AND ".join(where) if where else "1=1"
    n_limit = max(0, min(1000, int(limit)))
    n_offset = max(0, int(offset))
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        total = int(conn.execute(
            f"SELECT COUNT(*) FROM {TABLE_DEVICE_HISTORY} WHERE {where_sql}", args
        ).fetchone()[0])
        rows = conn.execute(
            f"SELECT {', '.join(_EVENT_FIELDS)} FROM {TABLE_DEVICE_HISTORY} "
            f"WHERE {where_sql} ORDER BY on_time DESC LIMIT ? OFFSET ?",
            (*args, n_limit, n_offset),
        ).fetchall()
        records = []
        for r in rows:
            d = dict(r)
            _normalize_json_fields(d)
            # 每次会话按当前关闭状态给出一条事件（on 或 off）
            side = "on" if not d.get("off_time") else "off"
            d["event_id"] = f"{d.get('id')}:{side}"
            d["kind"] = "device_event"
            d["side"] = side
            d["event_time"] = d.get("off_time") if side == "off" else d.get("on_time")
            records.append(d)
        count = len(records)
        has_more = n_offset + count < total
        return {
            "success": True,
            "total": total,
            "count": count,
            "limit": n_limit,
            "offset": n_offset,
            "has_more": has_more,
            "next_offset": (n_offset + count) if has_more else None,
            "split": False,
            "records": records,
        }
    finally:
        conn.close()


class DeviceEventsView(_BaseDBView):
    """GET /api/ha_data_store/device_events — 信息中心历史事件查询。"""

    url = "/api/ha_data_store/device_events"

    perm_group = "db_viewer"
    name = "api:ha_data_store:device_events"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        q = request.query
        try:
            limit = int(q.get("limit", 100) or 100)
        except (TypeError, ValueError):
            limit = 100
        try:
            offset = int(q.get("offset", 0) or 0)
        except (TypeError, ValueError):
            offset = 0
        split = (q.get("split") or "").strip().lower() in ("1", "true", "yes", "on")
        try:
            # _exec_in_executor 只接受位置参数；把查询参数封进 partial，
            # 避免 async_add_executor_job(func, *args) 收到意外的关键字参数。
            query = partial(
                _query_events_sync,
                self._db_path,
                entity_id=(q.get("entity_id") or "").strip(),
                user_name=(q.get("user_name") or "").strip(),
                action=(q.get("action") or "").strip(),
                source_type=(q.get("source_type") or "").strip(),
                room=(q.get("room") or "").strip(),
                start=(q.get("start") or "").strip(),
                end=(q.get("end") or "").strip(),
                limit=limit, offset=offset, split=split,
            )
            result = await self._exec_in_executor(hass, query)
            return self.json(result)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class InfoCenterSettingsView(_BaseDBView):
    """GET/POST /api/ha_data_store/info_center_settings — 信息中心配置。"""

    url = "/api/ha_data_store/info_center_settings"

    perm_group = "db_edit"
    name = "api:ha_data_store:info_center_settings"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        cfg = await self._exec_in_executor(hass, load_config, self._db_path)
        return self.json({"success": True, **cfg})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为对象"}, status_code=400)

        def _save() -> dict[str, Any]:
            if "enabled" in body:
                _write_cfg_sync(self._db_path, CFG_ENABLED, "1" if body["enabled"] else "0")
            if "exclude" in body:
                raw = body["exclude"]
                if isinstance(raw, str):
                    items = [x.strip() for x in raw.replace("，", ",").replace("\n", ",").split(",") if x.strip()]
                elif isinstance(raw, (list, tuple)):
                    items = [str(x).strip() for x in raw if str(x).strip()]
                else:
                    items = []
                _write_cfg_sync(self._db_path, CFG_EXCLUDE, json.dumps(items, ensure_ascii=False))
            if "attr_limit" in body:
                try:
                    n = max(0, min(200, int(body["attr_limit"])))
                except (TypeError, ValueError):
                    n = DEFAULT_ATTR_LIMIT
                _write_cfg_sync(self._db_path, CFG_ATTR_LIMIT, str(n))
            return load_config(self._db_path)

        try:
            cfg = await self._exec_in_executor(hass, _save)
            _lg = _log_local()
            if _lg:
                _lg.info("[info_center] POST 保存配置 enabled=%s exclude=%d attr_limit=%s",
                         cfg.get("enabled"), len(cfg.get("exclude") or []),
                         cfg.get("attr_limit"))
            return self.json({"success": True, **cfg})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
