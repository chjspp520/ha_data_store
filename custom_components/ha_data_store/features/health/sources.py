"""个人健康：实体数据源采集（实体变化 + 间隔轮询）。

两种模式：
- change：监听 state_changed，状态一变立即采集（同值由 24h 去重）；
- interval：统一 1 秒 tick 检查到期（每源自定义秒数，最小 5 秒）。

写入复用 store.ingest_batch；去重只看近 24 小时同值，避免轮询把库写满。
"""
from __future__ import annotations

import logging
from datetime import timedelta
from functools import partial

from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from ...const import DOMAIN
from . import store

_LOGGER = logging.getLogger(__name__)

_MIN_INTERVAL = 5
_DEDUPE_SEC = 24 * 3600


def _norm_unit(u: str) -> str:
    return str(u or "").strip().lower().replace(" ", "")


_CONVERSIONS = {
    ("g", "kg"): lambda v: v / 1000.0,
    ("kg", "g"): lambda v: v * 1000.0,
    ("m", "cm"): lambda v: v * 100.0,
    ("cm", "m"): lambda v: v / 100.0,
    ("h", "min"): lambda v: v * 60.0,
    ("min", "h"): lambda v: v / 60.0,
}


def convert_unit(value: float, from_unit: str, to_unit: str) -> float | None:
    f = _norm_unit(from_unit)
    t = _norm_unit(to_unit)
    if not t or not f or f == t:
        return value
    fn = _CONVERSIONS.get((f, t))
    if fn is None:
        return None
    try:
        return fn(float(value))
    except (TypeError, ValueError):
        return None


class HealthSourceManager:
    def __init__(self, hass: HomeAssistant, db_path: str) -> None:
        self.hass = hass
        self._db_path = db_path
        self._sources: list[dict] = []
        self._metrics: dict[str, dict] = {}
        self._unsub_state = None
        self._unsub_timer = None
        self._unsub_scan = None
        self._last_seen: dict[int, str] = {}
        self._next_due: dict[int, float] = {}
        self._started = False

    async def async_start(self) -> None:
        if self._started:
            return
        self._started = True
        await self._reload_config()
        self._subscribe()

    async def async_reload(self) -> None:
        self._unsubscribe()
        await self._reload_config()
        self._subscribe()

    async def async_stop(self) -> None:
        self._unsubscribe()
        self._started = False

    async def _reload_config(self) -> None:
        try:
            self._sources = await self.hass.async_add_executor_job(
                store.list_sources, self._db_path, None
            )
            metrics = await self.hass.async_add_executor_job(store.list_metrics, self._db_path)
            self._metrics = {m["metric_key"]: m for m in metrics}
        except Exception:  # noqa: BLE001
            _LOGGER.exception("[ph] 读取实体数据源失败")
            self._sources = []
            self._metrics = {}
        self._next_due = {int(s["id"]): 0.0 for s in self._sources}
        self._last_seen = {
            int(s["id"]): str(s.get("last_value") or "") for s in self._sources
        }

    def _subscribe(self) -> None:
        ids = sorted({str(s["entity_id"]) for s in self._sources if s.get("enabled") and s.get("entity_id")})
        if ids:
            try:
                self._unsub_state = async_track_state_change_event(
                    self.hass, ids, self._on_state_event
                )
            except Exception:  # noqa: BLE001
                _LOGGER.exception("[ph] 实体数据源订阅失败")
        # interval 模式：按「最近到期时间」用 async_call_later 调度，不再常驻 1 秒 tick
        self._schedule_interval_timer()
        # 兜底扫描：状态事件偶发丢失（或配置保存后管理器未及时重载）时，
        # 每 30 秒对比一次 change 源的当前值与上次值，变了就补采一次。
        if any(s.get("enabled") and str(s.get("collect_mode")) == "change" for s in self._sources):
            self._unsub_scan = async_track_time_interval(
                self.hass, self._on_change_scan, timedelta(seconds=30)
            )

    def _unsubscribe(self) -> None:
        for unsub in (self._unsub_state, self._unsub_timer, self._unsub_scan):
            if unsub:
                try:
                    unsub()
                except Exception:  # noqa: BLE001
                    pass
        self._unsub_state = None
        self._unsub_timer = None
        self._unsub_scan = None

    async def _on_state_event(self, event) -> None:
        try:
            entity_id = event.data.get("entity_id")
        except Exception:  # noqa: BLE001
            return
        if entity_id:
            # 直接采集；同值重复由 24h 去重挡住，不再用 async_call_later 防抖
            await self._collect_entity(entity_id)

    async def async_collect_person(self, person_key: str) -> None:
        """保存数据源后立即按当前实体值采集一次（不等状态变化）。"""
        person = str(person_key or "").strip()
        if not person:
            return
        for src in list(self._sources):
            if not src.get("enabled") or str(src.get("person_key")) != person:
                continue
            await self._collect(src, polled=False)

    async def _on_change_scan(self, _now=None) -> None:
        for src in list(self._sources):
            if not src.get("enabled") or str(src.get("collect_mode")) != "change":
                continue
            sid = int(src["id"])
            state = self.hass.states.get(str(src.get("entity_id") or ""))
            if state is None or state.state in ("unavailable", "unknown", ""):
                continue
            if str(state.state) == str(self._last_seen.get(sid, "")):
                continue
            await self._collect(src, polled=False)

    async def _collect_entity(self, entity_id: str) -> None:
        for src in list(self._sources):
            if not src.get("enabled") or str(src.get("collect_mode")) != "change":
                continue
            if str(src.get("entity_id")) != str(entity_id):
                continue
            await self._collect(src, polled=False)

    def _interval_sources(self) -> list[dict]:
        return [
            s for s in list(self._sources)
            if s.get("enabled") and str(s.get("collect_mode")) == "interval"
        ]

    def _schedule_interval_timer(self) -> None:
        """按「最近到期时间」调度下一次 interval 采集（替代 1 秒常驻轮询）。"""
        if self._unsub_timer:
            try:
                self._unsub_timer()
            except Exception:  # noqa: BLE001
                pass
            self._unsub_timer = None
        sources = self._interval_sources()
        if not sources:
            return
        import time as _time

        now = _time.monotonic()
        delays: list[float] = []
        for src in sources:
            sid = int(src.get("id") or 0)
            if not sid:
                continue
            if self._next_due.get(sid, 0.0) <= 0:
                self._next_due[sid] = now + 0.5
            delays.append(max(0.0, self._next_due[sid] - now))
        if not delays:
            return
        delay = max(0.2, min(delays))
        self._unsub_timer = async_call_later(self.hass, delay, self._on_interval_timer)

    async def _on_interval_timer(self, _now=None) -> None:
        self._unsub_timer = None
        import time as _time

        now = _time.monotonic()
        for src in self._interval_sources():
            sid = int(src.get("id") or 0)
            if not sid:
                continue
            due = self._next_due.get(sid, 0.0)
            if due and now < due - 0.05:
                continue
            interval = max(_MIN_INTERVAL, int(src.get("interval_sec") or 300))
            self._next_due[sid] = now + interval
            try:
                await self._collect(src, polled=True)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("[ph] interval 采集异常 source_id=%s", sid)
        self._schedule_interval_timer()

    async def _collect(self, src: dict, *, polled: bool) -> None:
        entity_id = str(src.get("entity_id") or "")
        metric_key = str(src.get("metric_key") or "")
        if not entity_id or not metric_key:
            return
        state = self.hass.states.get(entity_id)
        if state is None:
            self._touch(src, error="实体不存在", polled=polled)
            return
        if state.state in ("unavailable", "unknown", ""):
            self._touch(src, error="实体不可用", polled=polled)
            return
        try:
            value = float(state.state)
        except (TypeError, ValueError):
            self._touch(src, error="实体状态不是数字", polled=polled)
            return
        metric = self._metrics.get(metric_key)
        if not metric:
            self._touch(src, error="指标不存在", polled=polled)
            return
        unit = state.attributes.get("unit_of_measurement") or ""
        converted = convert_unit(value, unit, str(metric.get("unit") or ""))
        if converted is None:
            self._touch(src, error=f"单位无法换算: {unit} -> {metric.get('unit')}", polled=polled)
            return
        sid = int(src.get("id") or 0)
        value_mode = str(src.get("value_mode") or "absolute").strip().lower()
        prev_abs = None
        try:
            if str(self._last_seen.get(sid, "")).strip() != "":
                prev_abs = float(self._last_seen[sid])
        except (TypeError, ValueError):
            prev_abs = None
        sample_value = converted
        if value_mode == "delta":
            if prev_abs is None:
                sample_value = converted  # 首次采集没有上一次，按当前值记
            elif converted >= prev_abs:
                sample_value = converted - prev_abs
            else:
                sample_value = converted  # 计数器清零/回绕：本次值当增量

        # 间隔采集：每次轮询都记一条，时间用轮询时刻；
        # 变化采集：沿用实体的最后变化时刻，并做 24h 同值去重。
        is_interval = str(src.get("collect_mode")) == "interval" or polled
        try:
            if is_interval:
                local = dt_util.now()
            else:
                local = dt_util.as_local(state.last_changed)
            at = local.strftime("%Y-%m-%d %H:%M:%S")
            ts = int(local.timestamp())
        except Exception:  # noqa: BLE001
            at = dt_util.now().strftime("%Y-%m-%d %H:%M:%S")
            ts = 0
        source_key = "entity:" + entity_id
        dedupe_key = store.source_key_of(source_key)
        person = str(src.get("person_key") or "")
        try:
            if not is_interval:
                if value_mode == "delta" and abs(float(sample_value)) <= 1e-9:
                    self._last_seen[sid] = str(converted)
                    self._touch(src, value=str(converted), ts=ts, polled=polled)
                    return
                if value_mode != "delta":
                    recent = await self.hass.async_add_executor_job(
                        store.recent_source_sample,
                        self._db_path, person, metric_key, dedupe_key, ts - _DEDUPE_SEC,
                    )
                    if recent and recent.get("value_num") is not None:
                        try:
                            prev = float(recent["value_num"])
                            if abs(prev - float(sample_value)) <= max(1e-6, abs(prev) * 1e-6):
                                self._last_seen[sid] = str(converted)
                                self._touch(src, value=str(converted), ts=ts, polled=polled)
                                return
                        except (TypeError, ValueError):
                            pass
            sample = {
                "metric": metric_key,
                "value": sample_value,
                "unit": str(metric.get("unit") or ""),
                "at": at,
                "source": source_key,
                "external_id": f"{entity_id}:{at}" if is_interval else f"{entity_id}:{state.last_changed.isoformat()}",
            }
            result = await self.hass.async_add_executor_job(partial(
                store.ingest_batch, self._db_path, person,
                {"samples": [sample]}, defer_rollup=False, rebuild=True,
            ))
            self._last_seen[int(src.get("id") or 0)] = str(converted)
            if result.get("success") and (result.get("inserted") or result.get("updated")):
                self._touch(src, value=str(converted), ts=ts, polled=polled)
            else:
                self._touch(src, value=str(converted), ts=ts, polled=polled,
                            error=str(result.get("error") or "写入被忽略"))
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[ph] 实体采集失败 %s", entity_id, exc_info=True)
            self._touch(src, error=str(exc), polled=polled)

    def _touch(self, src: dict, *, value: str = "", ts: int | None = None,
               error: str = "", polled: bool = False) -> None:
        sid = int(src.get("id") or 0)
        if not sid:
            return
        # 不能在事件循环里把 executor 的 Future 塞给 async_create_task（它只收协程），
        # 这里包一层协程；_touch 的调用点都在事件循环内（async 回调）。
        self.hass.async_create_task(
            self._touch_db(sid, value=value, ts=ts, error=error, polled=polled)
        )

    async def _touch_db(self, sid: int, *, value: str = "", ts: int | None = None,
                        error: str = "", polled: bool = False) -> None:
        try:
            await self.hass.async_add_executor_job(partial(
                store.touch_source, self._db_path, sid,
                value=value, ts=ts, error=error, polled=polled,
            ))
        except Exception:  # noqa: BLE001
            _LOGGER.debug("[ph] 数据源状态回写失败", exc_info=True)


async def async_start(hass: HomeAssistant, db_path: str) -> None:
    manager = HealthSourceManager(hass, db_path)
    hass.data.setdefault(DOMAIN, {})["health_source_manager"] = manager
    try:
        await manager.async_start()
    except Exception:  # noqa: BLE001
        _LOGGER.exception("[ph] 实体数据源启动失败")


async def async_unload(hass: HomeAssistant) -> None:
    manager = hass.data.get(DOMAIN, {}).get("health_source_manager")
    if manager is not None:
        try:
            await manager.async_stop()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("[ph] 实体数据源停止异常")
        hass.data.get(DOMAIN, {}).pop("health_source_manager", None)
