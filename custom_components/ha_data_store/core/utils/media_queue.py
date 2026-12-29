"""媒体播放队列纯逻辑：判断一次 media_player 状态变化是否为「当前曲目播完」。"""
from __future__ import annotations


def is_track_finished(old_state: str, old_attributes: dict | None, new_state: str) -> bool:
    """判断 playing 状态离开时是否代表当前曲目播放结束。

    - paused：仅当有有效时长且播放位置接近结尾才算播完（手动暂停不切歌）；
    - idle：有位置/时长且明显未到结尾视为手动停止/切源，不切歌；
      播放器不报 media_position（时长/位置未知）时按播完处理，避免队列不推进；
    - off/on/standby：只有明确接近结尾才切歌，避免关机/切换源误触发；
    - 其它状态：不算播完。
    """
    if old_state != "playing":
        return False
    attrs = old_attributes or {}
    try:
        old_pos = float(attrs.get("media_position") or 0)
    except (TypeError, ValueError):
        old_pos = 0.0
    try:
        old_dur = float(attrs.get("media_duration") or 0)
    except (TypeError, ValueError):
        old_dur = 0.0
    has_pos = old_dur > 0 and old_pos > 0
    near_end = False
    if has_pos:
        tolerance = max(3.0, min(8.0, old_dur * 0.05))
        near_end = old_pos >= max(0.0, old_dur - tolerance)
    if new_state == "paused":
        return has_pos and near_end
    if new_state == "idle":
        if has_pos and not near_end:
            return False
        return True
    if new_state in ("off", "on", "standby"):
        return has_pos and near_end
    return False
