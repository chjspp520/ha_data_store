"""事件存储独立采集器：订阅 state_changed，只在主实体 state 变化时写一条事件。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import json
import logging
import sqlite3
from decimal import Decimal, InvalidOperation
from typing import Any

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event

from ..device.device_ui_config import extract_attr_path
from ...core.utils.db_util import open_db as _open_db
from . import store

_LOGGER = logging.getLogger(__name__)
_COLLECTOR: "EventStoreCollector | None" = None


def _local_now_str(hass: HomeAssistant) -> str:
    """取本地时间字符串 yyyy-mm-dd HH:mm:ss（与集成现有口径一致）。"""
    from ... import _get_timezone, _get_local_now_str
    return _get_local_now_str(_get_timezone(hass))


def _to_local_str(utc_dt: Any, hass: HomeAssistant) -> str:
    from ... import _utc_to_local_str, _get_timezone
    return _utc_to_local_str(utc_dt, _get_timezone(hass))


class EventStoreCollector:
    def __init__(self, hass: HomeAssistant, db_path: str) -> None:
        self.hass = hass
        self.db_path = db_path
        self._configs: dict[str, dict[str, Any]] = {}
        self._unsub: Any = None
        # delta 模式的上次数值基准（按主实体配置 id 隔离；reload 时清空）
        self._last_numeric: dict[str, Decimal] = {}

    def _compute_entity_state(self, entity_id: str, es_src: str, mode: str) -> str:
        """取来源实体值：raw 直接采集；delta 用本次数值减上次数值。

        仅当当前值与上次值都是有限数值时返回差值；非数值 / 首次无基准 /
        来源实体缺失时，一律直接采集当前 state 纯字符串，绝不抛错。
        """
        es_obj = self.hass.states.get(es_src) if es_src else None
        raw = str(es_obj.state or "") if es_obj is not None else ""
        if mode != "delta" or not raw:
            return raw
        try:
            cur = Decimal(raw)
        except (InvalidOperation, ValueError):
            self._last_numeric.pop(entity_id, None)
            return raw
        if not cur.is_finite():
            self._last_numeric.pop(entity_id, None)
            return raw
        prev = self._last_numeric.get(entity_id)
        self._last_numeric[entity_id] = cur
        if prev is None:
            return raw
        return format((cur - prev).normalize(), "f")

    async def reload(self) -> None:
        """重读配置并重建订阅。"""
        self._last_numeric.clear()
        def _load() -> list[dict[str, Any]]:
            conn = _connect_ro(self.db_path, timeout=30)
            try:
                return store.list_configs(conn)
            finally:
                conn.close()

        rows = await self.hass.async_add_executor_job(_load)
        self._configs = {r["entity_id"]: r for r in rows if r.get("enabled")}
        if self._unsub:
            try:
                self._unsub()
            except Exception:
                pass
            self._unsub = None
        targets = list(self._configs.keys())
        if targets:
            self._unsub = async_track_state_change_event(
                self.hass, targets, self._on_state_event
            )
        _LOGGER.info("[event_store] 订阅已刷新 count=%d", len(targets))

    async def async_stop(self) -> None:
        if self._unsub:
            try:
                self._unsub()
            except Exception:
                pass
            self._unsub = None

    @callback
    def _on_state_event(self, event: Event) -> None:
        entity_id = event.data.get("entity_id")
        cfg = self._configs.get(entity_id)
        if not cfg or not cfg.get("enabled"):
            return
        old_state = event.data.get("old_state")
        new_state = event.data.get("new_state")
        if not new_state or not old_state:
            return
        # 属性变化不算事件：只认主实体 state 变化
        if old_state.state == new_state.state:
            return
        lc = getattr(new_state, "last_changed", None)
        ts = (_to_local_str(lc, self.hass) if lc else _local_now_str(self.hass))[:19]
        new_val = str(new_state.state)

        # state_attr：支持 $state 顶层 / 点分路径 / 点选路径；来源可指定其他实体
        attr_src = str(cfg.get("attr_source") or "").strip()
        attr_state_obj = self.hass.states.get(attr_src) if attr_src else new_state
        attr_path = str(cfg.get("attr_path") or "").strip()
        state_attr = ""
        if attr_path and attr_state_obj is not None:
            state_attr = extract_attr_path(
                dict(attr_state_obj.attributes or {}), attr_path, str(attr_state_obj.state)
            )

        # entity_state：另 1 个来源实体的 state（raw 直接采集 / delta 本次减上次）
        es_src = str(cfg.get("entity_state_source") or "").strip()
        es_mode = str(cfg.get("entity_state_mode") or "raw").strip()
        entity_state = self._compute_entity_state(entity_id, es_src, es_mode) if es_src else ""

        row = {
            "entity_id": entity_id,
            "time": ts,
            "state": new_val,
            "state_attr": state_attr,
            "entity_state": entity_state,
        }

        def _write() -> None:
            conn = _open_db(self.db_path, timeout=30)
            try:
                store.insert_event(conn, row)
            finally:
                conn.close()

        self.hass.async_add_executor_job(_write)


async def async_start(hass: HomeAssistant, db_path: str) -> None:
    global _COLLECTOR
    _COLLECTOR = EventStoreCollector(hass, db_path)
    try:
        await _COLLECTOR.reload()
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[event_store] 采集器启动失败: %s", exc)


async def async_reload(hass: HomeAssistant, db_path: str) -> None:
    """配置保存/删除后刷新订阅。"""
    global _COLLECTOR
    if _COLLECTOR is None:
        await async_start(hass, db_path)
        return
    try:
        await _COLLECTOR.reload()
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[event_store] 重载订阅失败: %s", exc)


async def async_unload(hass: HomeAssistant) -> None:
    global _COLLECTOR
    if _COLLECTOR is not None:
        try:
            await _COLLECTOR.async_stop()
        except Exception:
            pass
        _COLLECTOR = None
