"""个人健康模块入口（自包含子包）。

只暴露 4 个入口，现有 __init__.py 只调用这 4 个函数：
- ensure_tables(conn)
- register_views(hass, db_path)
- async_start(hass, db_path)
- async_unload(hass)

store / geo 不依赖 Home Assistant，可直接被测试脚本 import。
"""
from __future__ import annotations


def ensure_tables(conn) -> None:
    from .store import ensure_tables as _ensure
    _ensure(conn)


def register_views(hass, db_path: str) -> None:
    from .api import register_views as _register
    _register(hass, db_path)


async def async_start(hass, db_path: str) -> None:
    from .entities import async_start as _start
    from .sources import async_start as _start_sources
    try:
        await _start(hass, db_path)
    finally:
        # 实体管理器失败也不能拖累数据源采集
        await _start_sources(hass, db_path)


async def async_unload(hass) -> None:
    from .entities import async_unload as _unload
    from .sources import async_unload as _unload_sources
    await _unload_sources(hass)
    await _unload(hass)


__all__ = ["ensure_tables", "register_views", "async_start", "async_unload"]
from .legacy_api import *  # noqa: F401,F403
from .queries import *  # noqa: F401,F403
