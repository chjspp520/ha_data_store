"""事件存储独立模块：实体状态变化事件流（含属性快照与来源实体值）。"""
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


async def async_reload(hass, db_path: str) -> None:
    from .entities import async_reload as _reload
    await _reload(hass, db_path)


async def async_unload(hass) -> None:
    from .entities import async_unload as _unload
    await _unload(hass)
