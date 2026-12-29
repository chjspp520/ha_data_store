"""实体会话数据源：把 HA 实体的坐标写进 footprint_points。

职责
----
监听 `device_tracker` / `person` / `sensor` 的状态变化，读取
`attributes.latitude / longitude / gps_accuracy / speed`，按配置的节流规则
（时间间隔 + 移动距离，AND / OR）写入点表。

配置（footprint_configs，source_type='entity'）
---------------------------------------------
  entity_id         TEXT    实体 ID，如 device_tracker.phone_a
  min_interval_sec  INTEGER 最小写入间隔（秒，默认 10）
  min_distance_m    INTEGER 最小移动距离（米，默认 100）
  filter_mode       TEXT    'and'（都满足才写）/ 'or'（任一满足就写）

写入的点
--------
  source        = 'entity:<entity_id>'（和 file / post / interpolated 区分）
  config_id     = 配置的 id（能追溯是哪个配置写的）
  ts            = 收到状态变化的时刻（不是实体自带时间戳）
  acc           = attributes.gps_accuracy（照存，不设阈值）
  speed         = attributes.speed（有就存，没有留空等重算）
  transport     = 空（由 _recalc_day 按速度分类）

去重
----
依赖唯一索引 `(user, ts, lon, lat)` + `INSERT OR IGNORE`。
同一 user 的多个实体（手机 + 手表）自动合并到同一个 user 下。

维护提示
--------
- 不要把自己的 `device_tracker.hds_footprint_*` 配进来（会自我循环，_validate_config 已拦截）；
- 配置增删改后调用 `async_reload()` 重新注册监听；
- 实体变 unavailable / unknown（没有坐标）时跳过，不写"无坐标"的点。
"""
from __future__ import annotations

import logging
import math
import sqlite3
import time
from datetime import datetime, timedelta

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send

from ...const import (
    DEFAULT_TIMEZONE,
    DOMAIN,
    FOOTPRINT_SIGNAL_DATA,
    TABLE_FOOTPRINT_CONFIGS,
    TABLE_FOOTPRINT_POINTS,
)
from ...core.utils.db_util import open_db

_LOGGER = logging.getLogger(__name__)


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, h)))


def _now_text(tz: int) -> str:
    return (datetime.utcnow() + timedelta(hours=tz)).strftime("%Y-%m-%d %H:%M:%S")


def _now_day(tz: int) -> str:
    return (datetime.utcnow() + timedelta(hours=tz)).strftime("%Y-%m-%d")


class EntitySourceWatcher:
    """实体坐标 → 足迹点。"""

    def __init__(self, hass: HomeAssistant, db_path: str) -> None:
        self._hass = hass
        self._db_path = db_path
        self._configs: list[dict] = []
        self._unsub = None
        self._last: dict[str, tuple] = {}   # entity_id -> (ts, lon, lat)

    # ------------------------------------------------------------------ #
    #  生命周期                                                            #
    # ------------------------------------------------------------------ #
    async def async_start(self) -> None:
        await self.async_reload()

    async def async_reload(self) -> None:
        """重新读取配置（配置增删改后调用）。"""
        self._configs = await self._hass.async_add_executor_job(self._load_configs)
        # 已删除 / 已改掉数据源的实体不再有配置，清掉它们的节流状态：
        # 一是避免残留内存，二是若日后重新启用同一实体，首个点不会被旧坐标吞掉。
        active = {str(c.get("entity_id") or "") for c in self._configs}
        for eid in [k for k in self._last if k not in active]:
            self._last.pop(eid, None)
        if self._unsub is None and self._configs:
            self._unsub = self._hass.bus.async_listen(EVENT_STATE_CHANGED, self._handle)
        _LOGGER.info("[footprint] 实体数据源：%d 个配置", len(self._configs))

    def stop(self) -> None:
        """注销状态监听（同步，可在 HA 停止事件/卸载中直接调用）。"""
        if self._unsub:
            try:
                self._unsub()
            except Exception:  # noqa: BLE001
                pass
            self._unsub = None

    async def async_stop(self) -> None:
        self.stop()

    # ------------------------------------------------------------------ #
    #  内部                                                                #
    # ------------------------------------------------------------------ #
    def _load_configs(self) -> list[dict]:
        conn = open_db(self._db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                f"SELECT id, user, entity_id, min_interval_sec, min_distance_m, filter_mode "
                f"FROM {TABLE_FOOTPRINT_CONFIGS} "
                "WHERE source_type = 'entity' AND enabled = 1 AND entity_id != ''"
            ).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.Error as exc:
            _LOGGER.debug("[footprint] 实体配置读取失败: %s", exc)
            return []
        finally:
            conn.close()

    @callback
    def _handle(self, event: Event) -> None:
        if not self._configs or getattr(self._hass, "is_stopping", False):
            return
        entity_id = event.data.get("entity_id") or ""
        cfg = next((c for c in self._configs if c["entity_id"] == entity_id), None)
        if cfg is None:
            return
        state = event.data.get("new_state")
        if state is None:
            return
        attrs = state.attributes or {}
        lon = attrs.get("longitude")
        lat = attrs.get("latitude")
        if lon is None or lat is None:
            return
        try:
            lon = float(lon)
            lat = float(lat)
        except (TypeError, ValueError):
            return

        now = time.time()
        last = self._last.get(entity_id)
        interval = int(cfg.get("min_interval_sec") or 0)
        distance = int(cfg.get("min_distance_m") or 0)
        mode = str(cfg.get("filter_mode") or "and").lower()
        if last and interval > 0 and distance > 0:
            elapsed = now - last[0]
            moved = _haversine_m(last[1], last[2], lon, lat)
            if mode == "and":
                ok = elapsed >= interval and moved >= distance
            else:
                ok = elapsed >= interval or moved >= distance
            if not ok:
                return
        self._last[entity_id] = (now, lon, lat)
        self._hass.async_add_executor_job(
            self._write_point, cfg, lon, lat,
            attrs.get("gps_accuracy"), attrs.get("speed"),
        )

    def _write_point(self, cfg: dict, lon: float, lat: float,
                     acc, speed) -> None:
        ts = int(time.time())
        tz = DEFAULT_TIMEZONE
        day = _now_day(tz)
        try:
            manager = self._hass.data.get(DOMAIN, {}).get("footprint_manager")
        except Exception:  # noqa: BLE001
            manager = None
        flags = dict(getattr(manager, "_auto_flags", {}) or {}) if manager is not None else {}
        auto_region = bool(flags.get("region", True)) if flags else True
        auto_any = any(flags.values()) if flags else True
        # 写入前即时解析行政区（省/市/县）；解析器不可用时保留 region_checked=0，
        # 交给后续脏日重算补算，避免出现「新点已入库但省市县为空」。
        # 关闭「自动计算-行政区」时跳过即时解析，仅入库并排队，等手动重算 / 重新开启。
        province = ""
        city = ""
        district = ""
        region_checked = 0
        if auto_region:
            try:
                config_dir = getattr(getattr(self._hass, "config", None), "config_dir", "") or ""
                if config_dir:
                    from .footprint_regions import get_resolver
                    resolver = get_resolver(config_dir)
                    if resolver.ensure_loaded():
                        meta = resolver.lookup(lon, lat)
                        region_checked = 1
                        if meta:
                            province = str(meta.get("province") or "")
                            city = str(meta.get("city") or "")
                            district = str(meta.get("district") or "")
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("[footprint] 实体点行政区解析失败: %s", exc)
        inserted = False
        conn = open_db(self._db_path, timeout=30)
        try:
            cur = conn.execute(
                f"INSERT OR IGNORE INTO {TABLE_FOOTPRINT_POINTS} "
                "(user, config_id, ts, datetime, date, lon, lat, alt, acc, source,"
                " created_at, speed, transport, transport_src, province, city, district,"
                " region_checked) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, '', '', ?, ?, ?, ?)",
                (
                    cfg["user"], cfg["id"], ts, _now_text(tz), day,
                    round(lon, 6), round(lat, 6),
                    float(acc) if acc is not None else None,
                    f"entity:{cfg['entity_id']}",
                    _now_text(tz),
                    float(speed) if speed is not None else None,
                    province, city, district, region_checked,
                ),
            )
            inserted = bool(cur.rowcount and cur.rowcount > 0)
            conn.commit()
        except sqlite3.Error as exc:
            _LOGGER.debug("[footprint] 实体点写入失败 %s: %s", cfg["entity_id"], exc)
        finally:
            conn.close()
        # 标记脏日：由脏日重算补速度/交通工具与日汇总（自动维护关闭时队列保留，
        # 重新开启后统一补算）
        try:
            if manager is not None:
                self._hass.loop.call_soon_threadsafe(
                    manager.mark_dirty, [(cfg["user"], day)]
                )
                if inserted:
                    self._hass.loop.call_soon_threadsafe(
                        manager.schedule_auto_backfill, [day]
                    )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[footprint] 实体点标记脏日失败: %s", exc)
        if auto_any:
            try:
                async_dispatcher_send(self._hass, FOOTPRINT_SIGNAL_DATA, cfg["user"])
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("[footprint] 广播失败: %s", exc)


async def async_setup_entity_source(hass: HomeAssistant, db_path: str) -> EntitySourceWatcher:
    """创建并启动 watcher（由 __init__ 调用）。"""
    watcher = EntitySourceWatcher(hass, db_path)
    await watcher.async_start()
    return watcher
