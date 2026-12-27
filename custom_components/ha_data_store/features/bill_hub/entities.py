"""个人账单：按数据源的「采集时机」采集 HA 实体属性里的账单数组。

采集时机（与个人健康一致）：
  · change   实体变化 —— 订阅 state_changed，实体属性变了就采；
            另有 30 秒兜底扫描（状态事件偶发丢失时补采）。
  · interval 间隔采集 —— 按数据源自己的 interval_sec 到期采一次。

去重：按数据源配置的「唯一字段」算指纹（可单字段/双字段，默认 person_key + bill_no），
      指纹已存在则跳过，避免同一批账单被反复写入。
"""
from __future__ import annotations

import logging
import time as _time
from datetime import timedelta
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)

from .personal_bill import _insert_rows_sync
from . import store
from .api import normalize_records

_LOGGER = logging.getLogger(__name__)
_MIN_INTERVAL = 30          # 间隔采集最小间隔（秒）
_SCAN_INTERVAL = 30        # change 模式的兜底扫描间隔（秒）
_FIRST_DUE_DELAY = 0.5      # 新配置/启动后首次采集的最小延迟（秒）
_FPS_TTL_SECONDS = 1800     # 去重指纹集合定期从库重载（避免进程内 set 无限增长）
# 说明：interval 模式不再用 1 秒常驻轮询，而是按「最近到期时间」用 async_call_later 调度


def _extract_array(attrs: dict, path: str) -> list[dict]:
    """按点分路径从实体属性里取账单数组（留空则尝试常见键）。"""
    if path:
        cur = attrs
        for part in str(path).split("."):
            if not isinstance(cur, dict):
                return []
            cur = cur.get(part)
        return cur if isinstance(cur, list) else []

    for key in ("bills", "records", "data", "items", "list"):
        val = attrs.get(key)
        if isinstance(val, list):
            return val
    return []


def _fingerprint(rec: dict, fields: list[str]) -> str:
    """按唯一字段算指纹（多字段用 '|' 连接）。"""
    parts = [str(rec.get(f) or "").strip() for f in fields]
    return "|".join(parts)


class BillHubCollector:
    """按数据源配置采集账单（change / interval 两种时机）。"""

    def __init__(self, hass: HomeAssistant, db_path: str) -> None:
        self.hass = hass
        self.db_path = db_path
        self._sources: list[dict] = []
        self._unsub_state = None
        self._unsub_timer = None
        self._unsub_scan = None
        self._next_due: dict[int, float] = {}
        self._fps: dict[int, set[str]] = {}      # source_id → 已有指纹集合
        self._fps_loaded_at: dict[int, float] = {}
        self._started = False

    # ---------------- 生命周期 ----------------
    async def async_start(self) -> None:
        await self.reload()
        self._unsub_state = async_track_state_change_event(
            self.hass, self._change_targets(), self._on_state_event)
        self._unsub_scan = async_track_time_interval(
            self.hass, self._on_change_scan, timedelta(seconds=_SCAN_INTERVAL))
        self._started = True
        self._schedule_interval_timer()

    async def async_stop(self) -> None:
        self._started = False
        for unsub in (self._unsub_state, self._unsub_timer, self._unsub_scan):
            if unsub:
                try:
                    unsub()
                except Exception:
                    pass
        self._unsub_state = self._unsub_timer = self._unsub_scan = None
        self._next_due.clear()

    async def reload(self) -> None:
        """重新读取数据源配置（配置保存后调用）。"""
        try:
            self._sources = await self.hass.async_add_executor_job(
                store.list_sources, self.db_path)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[billhub] 读取数据源失败: %s", exc)
            self._sources = []
        # 配置可能变了（实体/去重字段/窗口）：清空指纹缓存，下次采集重新从库加载
        self._fps.clear()
        self._fps_loaded_at.clear()
        # 换实体后需要重新订阅
        if self._unsub_state:
            try:
                self._unsub_state()
            except Exception:
                pass
            self._unsub_state = async_track_state_change_event(
                self.hass, self._change_targets(), self._on_state_event)
        # 清理已删除源的到期记录，并重排 interval 定时器
        valid_ids = {int(s.get("id") or 0) for s in self._sources if s.get("id")}
        for sid in list(self._next_due):
            if sid not in valid_ids:
                self._next_due.pop(sid, None)
        if self._started:
            self._schedule_interval_timer()

    def _change_targets(self) -> list[str]:
        return sorted({
            str(s.get("entity_id") or "") for s in self._sources
            if s.get("enabled") and str(s.get("collect_mode") or "change") == "change"
            and str(s.get("entity_id") or "")
        })

    # ---------------- 事件 ----------------
    async def _on_state_event(self, event) -> None:
        try:
            entity_id = str(event.data.get("entity_id") or "")
        except Exception:
            return
        if not entity_id:
            return
        for src in list(self._sources):
            if not src.get("enabled"):
                continue
            if str(src.get("collect_mode") or "change") != "change":
                continue
            if str(src.get("entity_id") or "") != entity_id:
                continue
            await self._collect(src)

    async def _on_change_scan(self, _now=None) -> None:
        """change 模式兜底：状态事件丢失时，每 30 秒比对一次实体的 last_updated。"""
        for src in list(self._sources):
            if not src.get("enabled"):
                continue
            if str(src.get("collect_mode") or "change") != "change":
                continue
            state = self.hass.states.get(str(src.get("entity_id") or ""))
            if state is None:
                continue
            marker = str(getattr(state, "last_updated", "") or "")
            if not marker:
                continue
            if marker == str(src.get("last_state_at") or ""):
                continue
            await self._collect(src, state_marker=marker)

    def _interval_sources(self) -> list[dict]:
        return [
            s for s in list(self._sources)
            if s.get("enabled") and str(s.get("collect_mode") or "change") == "interval"
        ]

    def _schedule_interval_timer(self) -> None:
        """按「最近到期时间」调度下一次 interval 采集（替代 1 秒常驻轮询）。"""
        if self._unsub_timer:
            try:
                self._unsub_timer()
            except Exception:
                pass
            self._unsub_timer = None
        sources = self._interval_sources()
        if not sources:
            return
        now = _time.monotonic()
        delays: list[float] = []
        for src in sources:
            sid = int(src.get("id") or 0)
            if not sid:
                continue
            if self._next_due.get(sid, 0.0) <= 0:
                self._next_due[sid] = now + _FIRST_DUE_DELAY
            delays.append(max(0.0, self._next_due[sid] - now))
        if not delays:
            return
        delay = max(0.2, min(delays))
        self._unsub_timer = async_call_later(self.hass, delay, self._on_interval_timer)

    async def _on_interval_timer(self, _now=None) -> None:
        """interval 到期回调：处理到期源后重新调度下一次。"""
        self._unsub_timer = None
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
                await self._collect(src)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("[billhub] interval 采集异常 source_id=%s", sid)
        self._schedule_interval_timer()

    # ---------------- 采集 ----------------
    async def _collect(self, src: dict, state_marker: str = "") -> None:
        entity_id = str(src.get("entity_id") or "")
        sid = int(src.get("id") or 0)
        if not entity_id:
            return
        state = self.hass.states.get(entity_id)
        if state is None:
            await self._touch(src, 0, "实体不存在", state_marker)
            return
        if state.state in ("unavailable", "unknown", ""):
            await self._touch(src, 0, "实体不可用", state_marker)
            return
        try:
            arr = _extract_array(dict(state.attributes or {}), str(src.get("attr_path") or ""))
            person_key = str(src.get("person_key") or "")
            mapping = src.get("field_mapping") or {}
            records = normalize_records(arr, mapping, person_key)
            if not records:
                await self._touch(src, 0, "", state_marker)
                return

            # 唯一字段去重（默认 person_key + bill_no，可单/双字段自定义）
            fields = [f.strip() for f in str(src.get("unique_fields") or "person_key,bill_no").split(",")
                      if f.strip()]
            # 比对窗口：用户可选「最近 N 条」（默认 1000），避免与全表比对太耗资源
            try:
                window = max(50, min(20000, int(src.get("dedup_window") or 1000)))
            except (TypeError, ValueError):
                window = 1000
            known = self._fps.get(sid)
            if known is not None and (_time.monotonic() - self._fps_loaded_at.get(sid, 0.0)) > _FPS_TTL_SECONDS:
                # 定期从库里重载最近窗口的指纹，避免长期运行时 set 只增不减
                known = None
            if known is None:
                known = await self.hass.async_add_executor_job(
                    store.load_existing_fingerprints, self.db_path, person_key, fields, window)
                self._fps[sid] = known
                self._fps_loaded_at[sid] = _time.monotonic()
            fresh = []
            for rec in records:
                fp = _fingerprint(rec, fields)
                if not fp.strip("|"):
                    continue
                if fp in known:
                    continue
                known.add(fp)
                fresh.append(rec)
            if not fresh:
                await self._touch(src, 0, "", state_marker)
                return

            ids = await self.hass.async_add_executor_job(
                _insert_rows_sync, self.db_path, fresh)
            await self._touch(src, len(ids), "", state_marker)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[billhub] 采集失败 %s: %s", entity_id, exc)
            await self._touch(src, 0, str(exc), state_marker)

    async def _touch(self, src: dict, count: int, error: str, state_marker: str = "") -> None:
        try:
            await self.hass.async_add_executor_job(
                store.mark_source, self.db_path, int(src.get("id") or 0),
                int(count), str(error or ""), str(state_marker or ""),
            )
            if state_marker:
                src["last_state_at"] = state_marker
        except Exception:
            pass


_COLLECTOR: "BillHubCollector | None" = None


async def async_start(hass: HomeAssistant, db_path: str) -> None:
    global _COLLECTOR
    _COLLECTOR = BillHubCollector(hass, db_path)
    try:
        await _COLLECTOR.async_start()
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[billhub] 采集器启动失败: %s", exc)


async def async_reload(hass: HomeAssistant, db_path: str) -> None:
    """配置保存后重新加载数据源（重新订阅实体）。"""
    if _COLLECTOR is not None:
        try:
            await _COLLECTOR.reload()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[billhub] 重载数据源失败: %s", exc)


async def async_unload(hass: HomeAssistant) -> None:
    global _COLLECTOR
    if _COLLECTOR is not None:
        try:
            await _COLLECTOR.async_stop()
        except Exception:
            pass
        _COLLECTOR = None
