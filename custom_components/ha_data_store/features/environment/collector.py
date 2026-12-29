"""传感器类（前台“传感器类 🌡️”，category=environment）采集引擎：写入单指标记录 + 定时轮询。"""
from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime

from homeassistant.core import HomeAssistant

from ...const import (
    CATEGORY_ENVIRONMENT,
    DOMAIN,
    METRIC_SENSOR,
    TABLE_ENTITY_CONFIGS,
    get_env_table_name,
)
from ...core.utils.db_util import open_db, retry_on_locked
from ...core.utils.logger import get_logger
from ...core.utils.time_utils import _get_local_now_str, _get_timezone

_LOGGER = logging.getLogger(__name__)


def _get_all_env_entities(db_path: str) -> list[dict]:
    """获取所有启用的传感器类实体配置。"""
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"SELECT entity_id, metric_type, collect_interval, round_minute, decimal_places, "
            f"friendly_name, room "
            f"FROM {TABLE_ENTITY_CONFIGS} "
            f"WHERE enabled = 1 AND category = '{CATEGORY_ENVIRONMENT}'"
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def _apply_env_round(value, decimal_places):
    """按小数位数四舍五入；非数值原样返回（不报错）。decimal_places < 0 表示默认最多 3 位。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    try:
        dp = int(decimal_places)
    except (TypeError, ValueError):
        dp = -2
    if dp == -1:
        return value
    digits = dp if 0 <= dp <= 6 else 3
    try:
        return round(value, digits)
    except Exception:
        return value


@retry_on_locked(attempts=3, delay=0.2)
def _write_env_records_batch(db_path: str, records: list[tuple]) -> tuple[int, int]:
    """一轮采集批量写入（单连接单事务）；返回 (成功条数, 失败条数)。

    records: [(table, entity_id, name, dt_str, value, room, metric_type, decimal_places), ...]
    """
    if not records:
        return 0, 0
    conn = open_db(db_path, timeout=30)
    ok = 0
    failed = 0
    try:
        for tbl, entity_id, name, dt_str, value, room, metric_type, decimal_places in records:
            value = _apply_env_round(value, decimal_places)
            try:
                conn.execute(
                    f"INSERT INTO {tbl} (entity_id, name, datetime, value, room) VALUES (?, ?, ?, ?, ?)",
                    (entity_id, name, dt_str, value, room),
                )
                ok += 1
            except Exception as exc:
                if "locked" in str(exc).lower():
                    raise
                failed += 1
                _LOGGER.warning("[env] 写入记录失败 entity_id=%s table=%s: %s", entity_id, tbl, exc)
        if ok:
            conn.commit()
    finally:
        conn.close()
    return ok, failed


async def _async_env_poll(hass: HomeAssistant, db_path: str, now=None) -> None:
    """每分钟执行一次：检查哪些环境实体到了采集时间。"""
    now_ts = time.time()

    info_cache = hass.data.get(DOMAIN, {}).get("entity_info_cache")
    if isinstance(info_cache, dict):
        # 复用实体配置内存缓存（配置保存 refresh_monitored 时重建），免每分钟查库
        env_entities = [
            {
                "entity_id": eid,
                "metric_type": info.get("metric_type", ""),
                "collect_interval": info.get("collect_interval", 30),
                "round_minute": info.get("round_minute", 0) or 0,
                "decimal_places": info.get("decimal_places", -2),
                "friendly_name": info.get("friendly_name", ""),
                "room": info.get("room", ""),
            }
            for eid, info in info_cache.items()
            if info.get("enabled") and str(info.get("category") or "") == CATEGORY_ENVIRONMENT
        ]
    else:
        try:
            env_entities = await hass.async_add_executor_job(_get_all_env_entities, db_path)
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[env] 获取环境实体列表失败")
            return

    if not env_entities:
        return

    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)
    pending: list[tuple] = []

    for ent in env_entities:
        entity_id = ent["entity_id"]
        metric_type = ent["metric_type"]
        interval_min = ent.get("collect_interval", 30)
        round_minute = int(ent.get("round_minute", 0))
        decimal_places = ent.get("decimal_places", -2)
        name = ent.get("friendly_name", "")
        room = ent.get("room", "")

        if not metric_type:
            continue

        last_ts = hass.data[DOMAIN].get("last_poll", {}).get(entity_id, 0)

        if round_minute:
            # 整分钟采集：只在分钟数为 interval 的整倍数时采集
            now_dt = datetime.now()
            current_minute = now_dt.minute
            if interval_min < 1:
                interval_min = 1
            if current_minute % interval_min != 0:
                continue
            # 防止同一分钟重复采集
            last_minute = hass.data[DOMAIN].setdefault("last_poll_minute", {}).get(entity_id, -1)
            if last_minute == current_minute:
                continue
        else:
            # 普通间隔采集
            if now_ts - last_ts < interval_min * 60:
                continue

        # 读取当前实体状态
        state = hass.states.get(entity_id)
        if not state or state.state in ("unavailable", "unknown", None):
            continue

        # 提取数值：sensor 类型优先转 float（按小数位数，未设置默认 3 位），非数值则原样存字符串（小数位设置自动失效）
        if metric_type == METRIC_SENSOR:
            try:
                value = float(state.state)
            except (ValueError, TypeError):
                value = state.state
        else:
            try:
                value = float(state.state)
            except (ValueError, TypeError):
                continue
        value = _apply_env_round(value, decimal_places)

        pending.append((
            get_env_table_name(metric_type), entity_id, name, dt_str, value, room, metric_type,
            decimal_places,
        ))

        # 更新最后采集时间
        hass.data[DOMAIN].setdefault("last_poll", {})[entity_id] = now_ts
        if round_minute:
            hass.data[DOMAIN].setdefault("last_poll_minute", {})[entity_id] = datetime.now().minute

    if pending:
        try:
            ok, failed = await hass.async_add_executor_job(
                _write_env_records_batch, db_path, pending,
            )
            local_logger = get_logger()
            if local_logger and (ok or failed):
                local_logger.info(
                    "[env] 本轮采集写入 %d 条%s", ok,
                    f"，失败 {failed} 条" if failed else "",
                )
        except Exception:
            local_logger = get_logger()
            if local_logger:
                local_logger.exception("[env] 环境采集批量写入异常 count=%d", len(pending))

