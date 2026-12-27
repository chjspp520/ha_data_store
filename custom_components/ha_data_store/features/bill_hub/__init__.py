"""个人账单独立采集模块入口（仿个人健康子包，无指标，含数据维护）。"""
from __future__ import annotations


def ensure_tables(conn) -> None:
    from .store import ensure_tables as _ensure
    _ensure(conn)


def register_views(hass, db_path: str) -> None:
    from .api import register_views as _register
    _register(hass, db_path)


async def async_start(hass, db_path: str) -> None:
    from .entities import async_start as _start
    await _start(hass, db_path)


async def async_unload(hass) -> None:
    from .entities import async_unload as _unload
    await _unload(hass)
