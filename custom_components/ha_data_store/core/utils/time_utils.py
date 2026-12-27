"""时间/时区辅助工具（原 __init__.py 时区辅助函数，跨域共享）。"""
from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.core import HomeAssistant

from ...const import DEFAULT_TIMEZONE, DOMAIN


def _get_local_now(timezone_offset: int) -> datetime:
    """将当前 UTC 时间加上时区偏移，返回本地时间。"""
    return datetime.utcnow() + timedelta(hours=timezone_offset)


def _get_local_now_str(timezone_offset: int, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """返回格式化的本地时间字符串。"""
    return _get_local_now(timezone_offset).strftime(fmt)


def _utc_to_local_str(utc_dt: datetime, timezone_offset: int) -> str:
    """将 UTC datetime 按自定义时区偏移转为本地时间字符串。"""
    if utc_dt.tzinfo is not None:
        utc_dt = utc_dt.replace(tzinfo=None) - utc_dt.utcoffset()
    return (utc_dt + timedelta(hours=timezone_offset)).strftime("%Y-%m-%d %H:%M:%S")


def _get_timezone(hass: HomeAssistant) -> int:
    """从 hass.data 获取当前配置的时区偏移。"""
    return hass.data.get(DOMAIN, {}).get("timezone", DEFAULT_TIMEZONE)

