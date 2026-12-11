"""控制来源登记队列（内存，旁路）。

用途
----
`device_history` 记录的是「设备会话」（on_time → off_time），写入发生在状态变化监听里；
而"这次变化是自动化/定时器干的"这个事实只有引擎侧知道。引擎在 `hass.services.async_call`
之前把身份丢进本模块，写库时再按 `entity_id + 时间` 取回，从而给 device_history 盖上来
源戳（`on_source_*` / `off_source_*`）。

设计约束（务必遵守）
--------------------
1. **纯内存**：不建表、不落盘、不起定时器；重启丢几条只影响来源标注，不影响任务执行。
2. **旁路**：本模块任何异常都必须被吞掉并返回安全的空值 —— 绝不能让写库或引擎执行失败。
3. **有界**：容量上限 + 30 秒过期，防止长时间运行的实例内存增长。
4. **一次性消费**：一条登记只能匹配一次，避免同一登记被重复盖章。

时间语义
--------
`device_history.on_time / off_time` 是本地时间字符串（`YYYY-MM-DD HH:MM:SS`），
而 push 时用的是 `time.time()` 秒级浮点。`consume()` 会按本地时区把字符串解析回时间戳再比较，
容差默认 ±2 秒（与 `_link_device_history_to_actions` 的容差一致）。
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime

_LOGGER = logging.getLogger(__name__)

# 队列容量：一次只会有极少数引擎在"执行中"，500 已经非常宽松
CAPACITY = 500

# 登记有效期（秒）：超过这个时间的登记不会被任何写入匹配
TTL_SECONDS = 30.0

# 匹配容差（秒）：与 http_api._LINK_TOLERANCE_SECONDS 保持一致
TOLERANCE_SECONDS = 2.0

_lock = threading.Lock()

# [{ "entity_id": str, "ts": float, "type": str, "id": str, "name": str }]
_items: list[dict] = []


def _prune_locked(now: float) -> None:
    """丢弃过期条目（调用方必须已持锁）。"""
    if not _items:
        return
    keep = [it for it in _items if (now - it.get("ts", 0.0)) <= TTL_SECONDS]
    if len(keep) != len(_items):
        _items[:] = keep
    # 超容量时丢最旧的
    overflow = len(_items) - CAPACITY
    if overflow > 0:
        del _items[:overflow]


def _to_ts(value) -> float:
    """把 'YYYY-MM-DD HH:MM:SS' / ISO / 毫秒时间戳 统一成秒级时间戳；失败返回 0。"""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        v = float(value)
        # 毫秒（> 1e11）自动降级成秒
        return v / 1000.0 if v > 1e11 else v
    text = str(value).strip()
    if not text:
        return 0.0
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text[:19] if "T" in fmt or len(text) >= 19 else text, fmt).timestamp()
        except Exception:
            continue
    try:
        return datetime.fromisoformat(text).timestamp()
    except Exception:
        return 0.0


def push(entity_id: str, source_type: str, source_id, source_name: str, ts=None) -> bool:
    """登记一次"即将发生的控制"。

    @param entity_id   被控实体
    @param source_type 'hds_automation' / 'timer'（'card' 走 user_actions 回填，无需登记）
    @param source_id   对应表主键（automations.id / timer_id）
    @param source_name 展示名快照（自动化名 / 「倒计时 关灯」）
    @param ts          发生时刻（默认 now）
    @return 是否登记成功（异常时 False，调用方无需关心）
    """
    try:
        eid = str(entity_id or "").strip()
        if not eid:
            return False
        when = _to_ts(ts) or time.time()
        item = {
            "entity_id": eid,
            "ts": when,
            "type": str(source_type or ""),
            "id": "" if source_id is None else str(source_id),
            "name": str(source_name or ""),
        }
        with _lock:
            _prune_locked(time.time())
            _items.append(item)
        return True
    except Exception:
        return False


def push_many(entity_ids, source_type: str, source_id, source_name: str, ts=None) -> int:
    """一次登记多个实体（一条自动化控制多台设备时用）。返回成功条数。"""
    count = 0
    try:
        for eid in (entity_ids or []):
            if push(eid, source_type, source_id, source_name, ts):
                count += 1
    except Exception as exc:
        _LOGGER.debug("source_registry.py:118 忽略异常: %s", exc)
    return count


def consume(entity_id: str, when, tolerance: float = TOLERANCE_SECONDS) -> dict | None:
    """取回并删除一条最匹配的登记。

    @param entity_id 被控实体
    @param when      写入 device_history 的时间（on_time / off_time 字符串，或时间戳）
    @param tolerance 允许的时间差（秒）
    @return {"type","id","name"} 或 None（无匹配 / 异常）
    """
    try:
        eid = str(entity_id or "").strip()
        if not eid:
            return None
        target = _to_ts(when)
        if not target:
            return None
        now = time.time()
        best_idx = -1
        best_diff = None
        with _lock:
            _prune_locked(now)
            for idx, it in enumerate(_items):
                if it.get("entity_id") != eid:
                    continue
                diff = abs(float(it.get("ts", 0.0)) - target)
                if diff > tolerance:
                    continue
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    best_idx = idx
            if best_idx < 0:
                return None
            it = _items.pop(best_idx)
        return {"type": it.get("type", ""), "id": it.get("id", ""), "name": it.get("name", "")}
    except Exception:
        return None


def peek(entity_id: str, when=None, tolerance: float = TOLERANCE_SECONDS) -> dict | None:
    """只读查询是否有匹配的登记 —— **不删除**。

    与 `consume` 的区别：
      · `consume` 会 pop 掉记录，供 device_history 写「这次变化是自动化造成的」时
        **一次性消费**；
      · `peek` 只判断、不消费。状态触发的回调需要它来回答一个相反的问题：
        「这次状态变化是不是我自己刚才造成的？」—— 如果是，就跳过，避免自触发死循环。

    用 consume 代替会出问题：那会把本该给 device_history 的记录吃掉，
    导致历史曲线里这次变化丢失「自动化」来源标记。

    @param entity_id 被控实体
    @param when      可选。传了就按时间窗匹配（同 consume）；不传则只要该实体
                     有未过期的登记就返回（状态回调不关心精确时刻）
    @return {"type","id","name"} 或 None
    """
    try:
        eid = str(entity_id or "").strip()
        if not eid:
            return None
        now = time.time()
        target = _to_ts(when) if when is not None else None
        best_idx = -1
        best_diff = None
        with _lock:
            _prune_locked(now)
            for idx, it in enumerate(_items):
                if it.get("entity_id") != eid:
                    continue
                if target is None:
                    best_idx = idx
                    break
                diff = abs(float(it.get("ts", 0.0)) - target)
                if diff > tolerance:
                    continue
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    best_idx = idx
            if best_idx < 0:
                return None
            it = _items[best_idx]
        return {"type": it.get("type", ""), "id": it.get("id", ""), "name": it.get("name", "")}
    except Exception:
        return None


def pending_count() -> int:
    """当前待匹配条数（仅用于日志/调试，正常应长期接近 0）。"""
    try:
        with _lock:
            _prune_locked(time.time())
            return len(_items)
    except Exception:
        return 0


def clear() -> None:
    """清空队列（测试 / 卸载时用）。"""
    try:
        with _lock:
            _items.clear()
            _context_items.clear()
            _context_parent.clear()
    except Exception as exc:
        _LOGGER.debug("source_registry.py:222 忽略异常: %s", exc)


# =========================================================================== #
#  HA 原生自动化归因（context → 自动化名）                                       #
# =========================================================================== #
# HA 的 automation_triggered 事件自带一个 context（自动化本次运行的上下文）；
# 自动化动作产生的 state_changed 携带同一个 context（或其子 context）。
# 在事件回调里把 context.id 登记为本模块来源，写 device_history 时再按
# state.context.id / parent_id 反查，即可标出 ha_automation。
#
# 与 _items 一样：纯内存、有界、异常全吞、不落盘。TTL 给 10 分钟是为了覆盖
# 用户自动化里常见的 delay（本项目有 20 秒 / 60 秒延迟动作）。

CONTEXT_TTL_SECONDS = 600.0
CONTEXT_CAPACITY = 500
_CONTEXT_DEPTH = 3  # 最多沿 parent_id 上溯 3 层（自动化 → 脚本 → 服务调用）

# context_id -> {"type","id","name","ts"}
_context_items: dict[str, dict] = {}
# child context_id -> parent context_id（脚本等子上下文指回自动化）
_context_parent: dict[str, str] = {}


def _prune_context_locked(now: float) -> None:
    """清理过期 context 登记与父子链（调用方必须已持锁）。"""
    expired = [k for k, v in _context_items.items() if (now - v.get("ts", 0.0)) > CONTEXT_TTL_SECONDS]
    for k in expired:
        _context_items.pop(k, None)
        _context_parent.pop(k, None)
    over = max(0, len(_context_items) - CONTEXT_CAPACITY)
    if over:
        for k in list(_context_items)[:over]:
            _context_items.pop(k, None)
            _context_parent.pop(k, None)


def register_context(
    context_id, source_type: str, source_id, source_name: str, parent_id: str = ""
) -> bool:
    """登记一个 HA 原生自动化的运行 context。

    @param context_id  event.context.id（自动化本次运行上下文）
    @param source_type 固定为 ha_automation（保留参数便于将来扩展 script 等）
    @param source_id   自动化 entity_id（automation.<slug>）
    @param source_name 自动化友好名
    @param parent_id   event.context.parent_id（触发它的上下文，仅用于链路记录）
    """
    try:
        cid = str(context_id or "").strip()
        if not cid:
            return False
        with _lock:
            now = time.time()
            _prune_context_locked(now)
            _context_items[cid] = {
                "type": str(source_type or ""),
                "id": "" if source_id is None else str(source_id),
                "name": str(source_name or ""),
                "ts": now,
            }
            pid = str(parent_id or "").strip()
            if pid:
                _context_parent[cid] = pid
        return True
    except Exception:
        return False


def register_context_parent(child_id, parent_id) -> bool:
    """登记子 context → 父 context 的链路（脚本 / 嵌套动作产生的 context）。"""
    try:
        child = str(child_id or "").strip()
        parent = str(parent_id or "").strip()
        if not child or not parent or child == parent:
            return False
        with _lock:
            _prune_context_locked(time.time())
            _context_parent[child] = parent
        return True
    except Exception:
        return False


def lookup_context(context_id) -> dict | None:
    """按 context.id 反查来源，最多沿 parent_id 上溯 _CONTEXT_DEPTH 层。

    @return {"type","id","name"} 或 None（未登记 / 异常）
    """
    try:
        cid = str(context_id or "").strip()
        if not cid:
            return None
        with _lock:
            _prune_context_locked(time.time())
            seen = set()
            for _ in range(_CONTEXT_DEPTH):
                if not cid or cid in seen:
                    break
                seen.add(cid)
                hit = _context_items.get(cid)
                if hit and hit.get("type"):
                    return {"type": hit["type"], "id": hit.get("id", ""), "name": hit.get("name", "")}
                cid = _context_parent.get(cid, "")
        return None
    except Exception:
        return None
