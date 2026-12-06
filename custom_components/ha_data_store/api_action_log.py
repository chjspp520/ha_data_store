"""用户操作记录 API + 与 device_history 的用户/来源回填。

主要接口
--------
POST  /api/ha_data_store/action_log    前端上报「谁在哪个卡片上操作了什么」

对外提供
--------
ActionLogView
_link_device_history_to_actions(db_path, items)  给 device_history 盖 on_user/off_user、
    on_snapshot/off_snapshot、on_source_*/off_source_*（type='card'，id=user_actions.id）
    —— `action_log_inbox.py` 在批量迁入收件箱后调用它。

依赖
----
api_base（_BaseDBView / _format_ts_ms / _get_local_iso）
const（TABLE_USER_ACTIONS / TABLE_DEVICE_HISTORY / DEFAULT_TIMEZONE）

链路（排查时按这个顺序看）
------------------------
前端上报 → `action_log_inbox` 落 JSON 临时文件 → 后台批量 INSERT 到 user_actions
→ 调本文件的 `_link_device_history_to_actions` 回填 device_history。

维护提示
--------
匹配容差 `_LINK_TOLERANCE_SECONDS = 2` 秒（覆盖旧数据 1~2 秒偏差）；
已有值不覆盖（先到先得），改这里会影响「设备历史里显示是谁开的」。
"""
from __future__ import annotations

import json
import sqlite3
import time

from aiohttp import web
from homeassistant.core import HomeAssistant

from .api_base import _BaseDBView, _format_ts_ms, _get_local_iso
from .const import DEFAULT_TIMEZONE, DOMAIN, TABLE_DEVICE_HISTORY, TABLE_USER_ACTIONS


_LINK_TOLERANCE_SECONDS = 2  # 关联容差（秒）：覆盖历史数据/旧版写入的 on/off 时间与 ts 之间的 1-2 秒偏差


def _ts_diff_seconds(a: str, b: str) -> float:
    """两个 'YYYY-MM-DD HH:MM:SS' 字符串的绝对差值（秒）；解析失败返回无穷。"""
    try:
        da = datetime.strptime(a, "%Y-%m-%d %H:%M:%S")
        db = datetime.strptime(b, "%Y-%m-%d %H:%M:%S")
        return abs((da - db).total_seconds())
    except Exception:
        return float("inf")


def _stamp_card_source(conn, record_id, side: str, user: str, action: str, ua_id) -> None:
    """把「卡片操作」来源写到 device_history（旁路，异常吞掉）。

    只覆盖 **空值 / external** —— automation / timer 由引擎侧在写入时就盖好了，
    优先级更高，回填不允许把它们改回 card。

    @param side 'on' | 'off'
    """
    try:
        if not record_id:
            return
        st = f"{side}_source_type"
        sid = f"{side}_source_id"
        sn = f"{side}_source_name"
        sname = " · ".join(
            [x for x in ((user or "").strip(), (action or "").strip()) if x]
        ) or "卡片操作"
        conn.execute(
            f"UPDATE {TABLE_DEVICE_HISTORY} "
            f"SET {st} = ?, {sid} = ?, {sn} = ? "
            f"WHERE id = ? AND ({st} = '' OR {st} = ?)",
            (
                SOURCE_TYPE_CARD,
                "" if ua_id is None else str(ua_id),
                sname,
                record_id,
                SOURCE_TYPE_EXTERNAL,
            ),
        )
    except Exception as exc:
        _LOGGER.debug("http_api.py:16183 忽略异常: %s", exc)


def _link_device_history_to_actions(db_path: str, items: list) -> None:
    """把新写入 user_actions 的用户/快照关联回填到 device_history。

    关联规则：device_history.entity_id == user_actions.entity_id 且
      on_time  == ts_text → 该操作视为开启，回填 on_user / on_snapshot；
      off_time == ts_text → 该操作视为关闭，回填 off_user / off_snapshot。
    时间权威源已统一为实体 last_changed（正常写入同秒精确匹配）；若精确匹配
    未命中，再按 ±_LINK_TOLERANCE_SECONDS 秒容差窗口查找最接近的一条兜底
    （覆盖历史数据/旧版写入的 1-2 秒偏差）。

    items: [{entity_id, ts_text, user_name, action_snapshot}]（本次新写入的操作）。
    同一条 device_history 记录的 on_time 与 off_time 可分别由不同操作匹配，
    互不影响。ts_text 为空或 entity_id 为空则跳过。
    """
    valid = [it for it in items if it and it.get("entity_id") and it.get("ts_text")]
    if not valid:
        return
    try:
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            for it in valid:
                eid = it["entity_id"]
                ts_text = it["ts_text"]
                user = (it.get("user_name") or "").strip()
                snap = it.get("action_snapshot") or ""
                # ① 精确匹配：on_time == ts_text / off_time == ts_text（权威时间源同秒必然命中）
                rows = conn.execute(
                    f"SELECT id, on_time, off_time, on_user, off_user FROM {TABLE_DEVICE_HISTORY} "
                    f"WHERE entity_id = ? AND (on_time = ? OR off_time = ?)",
                    (eid, ts_text, ts_text),
                ).fetchall()
                if not rows:
                    # ② 容差兜底：±2 秒窗口内选时间差最小的一条，回填最接近的 on/off 字段
                    try:
                        ts_dt = datetime.strptime(ts_text, "%Y-%m-%d %H:%M:%S")
                        lo = (ts_dt - timedelta(seconds=_LINK_TOLERANCE_SECONDS)).strftime("%Y-%m-%d %H:%M:%S")
                        hi = (ts_dt + timedelta(seconds=_LINK_TOLERANCE_SECONDS)).strftime("%Y-%m-%d %H:%M:%S")
                    except Exception:
                        lo = hi = None
                    if lo:
                        candidates = conn.execute(
                            f"SELECT id, on_time, off_time, on_user, off_user FROM {TABLE_DEVICE_HISTORY} "
                            f"WHERE entity_id = ? AND ((on_time BETWEEN ? AND ?) OR (off_time BETWEEN ? AND ?))",
                            (eid, lo, hi, lo, hi),
                        ).fetchall()
                        best = None  # (diff, record_id, field)  field: 'on' | 'off'
                        for row in candidates:
                            for field, t in (("on", row[1]), ("off", row[2])):
                                if not t:
                                    continue
                                diff = _ts_diff_seconds(t, ts_text)
                                if diff <= _LINK_TOLERANCE_SECONDS and (best is None or diff < best[0]):
                                    best = (diff, row[0], field)
                        if best:
                            col_user = "on_user" if best[2] == "on" else "off_user"
                            col_snap = "on_snapshot" if best[2] == "on" else "off_snapshot"
                            if user:
                                conn.execute(
                                    f"UPDATE {TABLE_DEVICE_HISTORY} SET {col_user} = ? WHERE id = ?",
                                    (user, best[1]),
                                )
                            if snap:
                                conn.execute(
                                    f"UPDATE {TABLE_DEVICE_HISTORY} SET {col_snap} = ? WHERE id = ?",
                                    (snap, best[1]),
                                )
                            # 控制来源：card（只覆盖 空/external，不动 automation/timer）
                            _stamp_card_source(
                                conn, best[1], best[2], user,
                                it.get("action"), it.get("user_action_id"),
                            )
                        continue
                for row in rows:
                    record_id = row[0]
                    # 命中 on_time → 开启用户（用户/快照非空才覆盖）
                    if row[1] == ts_text:
                        if user:
                            conn.execute(
                                f"UPDATE {TABLE_DEVICE_HISTORY} SET on_user = ? WHERE id = ?",
                                (user, record_id),
                            )
                        if snap:
                            conn.execute(
                                f"UPDATE {TABLE_DEVICE_HISTORY} SET on_snapshot = ? WHERE id = ?",
                                (snap, record_id),
                            )
                        _stamp_card_source(
                            conn, record_id, "on", user,
                            it.get("action"), it.get("user_action_id"),
                        )
                    # 命中 off_time → 关闭用户
                    if row[2] == ts_text:
                        if user:
                            conn.execute(
                                f"UPDATE {TABLE_DEVICE_HISTORY} SET off_user = ? WHERE id = ?",
                                (user, record_id),
                            )
                        if snap:
                            conn.execute(
                                f"UPDATE {TABLE_DEVICE_HISTORY} SET off_snapshot = ? WHERE id = ?",
                                (snap, record_id),
                            )
                        _stamp_card_source(
                            conn, record_id, "off", user,
                            it.get("action"), it.get("user_action_id"),
                        )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        _LOGGER.warning("[action_log] 关联 device_history 用户失败: %s", exc)


class ActionLogView(_BaseDBView):
    """前端操作记录上报。

    POST /api/ha_data_store/action_log  Body: { key, actions:[{...}] }
      → 追加写入 user_actions（不去重），返回写入条数
    GET  /api/ha_data_store/action_log?key=xxx&days=30
      → 返回近 N 天按 action_snapshot 聚合的设备列表（与 sensor 属性一致，方便调试）
    """

    url = "/api/ha_data_store/action_log"
    name = "api:ha_data_store:action_log"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)

        raw_actions = body.get("actions")
        if not isinstance(raw_actions, list) or not raw_actions:
            return self.json({"success": False, "error": "actions 数组为空"}, status_code=400)

        # ── 优先走"收件箱"：先写本地 JSON 临时文件、立即返回成功，后台再迁入 SQLite ──
        # 避免 SQLite 瞬时锁库/写入慢导致前端（尤其 sendBeacon 无响应投递）丢数据。
        inbox = hass.data.get(DOMAIN, {}).get("action_log_inbox")
        if inbox is not None and hasattr(inbox, "enqueue"):
            try:
                queued = await inbox.enqueue(raw_actions)
                return self.json({"success": True, "inserted": queued, "queued": True})
            except Exception as exc:
                # 收件箱异常：回退到下方直写 SQLite 兜底，尽量不拒绝
                _LOGGER.exception("[action_log] 收件箱写入失败，回退直写: %s", exc)

        db_path = self._db_path
        now = _get_local_iso(DEFAULT_TIMEZONE)

        def _insert() -> tuple[int, list]:
            conn = sqlite3.connect(db_path, timeout=20.0)
            try:
                conn.execute("PRAGMA busy_timeout=20000")
                inserted = 0
                # 收集本次成功写入的记录，用于后续关联 device_history（on_user/off_user 等）
                matched_items: list = []
                for item in raw_actions:
                    if not isinstance(item, dict):
                        continue
                    eid = (item.get("entity_id") or "").strip()
                    action = (item.get("action") or "").strip()
                    try:
                        ts = int(item.get("ts") or 0)
                    except (TypeError, ValueError):
                        ts = 0
                    ts_text = _format_ts_ms(ts, DEFAULT_TIMEZONE)
                    if not action:
                        continue
                    # 幂等键：前端每条记录自带 _id（形如 "<时间戳>_<随机>"），
                    # 后端以 op_id 唯一约束去重，重复上报（beacon 重发/页面重开补报）不会写两遍
                    op_id = (item.get("_id") or item.get("op_id") or "").strip()
                    # user_name 兼容两种字段名：后端规范为 user_name，前端旧版上报 user
                    user_name = (item.get("user_name") or item.get("user") or "").strip()
                    snap = (item.get("action_snapshot") or "")
                    # config_id：优先取前端显式上报字段，其次从 action_snapshot JSON 中解析
                    config_id = ""
                    for ck in ("config_id", "device_config_id"):
                        cv = item.get(ck)
                        if isinstance(cv, str) and cv.strip():
                            config_id = cv.strip()
                            break
                    if not config_id and snap:
                        try:
                            snap_obj = json.loads(snap)
                            if isinstance(snap_obj, dict) and isinstance(snap_obj.get("config_id"), str):
                                config_id = snap_obj["config_id"].strip()
                        except Exception as exc:
                            _LOGGER.debug("http_api.py:16376 忽略异常: %s", exc)
                    # device_type：设备类型，由前端上报（如 light/socket/ac 等）
                    device_type = (item.get("device_type") or "").strip() if isinstance(item.get("device_type"), str) else ""
                    cur = conn.execute(
                        f"INSERT OR IGNORE INTO {TABLE_USER_ACTIONS} "
                        f"(op_id, user_name, entity_id, action, name, icon, room_name, source, service, "
                        f"card_type, other, state_log, ts, ts_text, action_snapshot, config_id, device_type, created_at) "
                        f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            op_id,
                            user_name,
                            eid,
                            action,
                            (item.get("name") or "").strip(),
                            (item.get("icon") or "").strip() if isinstance(item.get("icon"), str) else "",
                            (item.get("room_name") or "").strip(),
                            (item.get("source") or "").strip(),
                            (item.get("service") or "").strip() if isinstance(item.get("service"), str) else "",
                            (item.get("card_type") or "").strip() if isinstance(item.get("card_type"), str) else "",
                            (item.get("other") or "").strip() if isinstance(item.get("other"), str) else "",
                            (item.get("state_log") or "").strip() if isinstance(item.get("state_log"), str) else "",
                            ts,
                            ts_text,
                            snap,
                            config_id,
                            device_type,
                            now,
                        ),
                    )
                    if cur.rowcount <= 0:
                        # 该 op_id 已存在（幂等去重命中），跳过，不重复统计/关联
                        continue
                    inserted += 1
                    # 收集本次插入记录，用于 device_history 关联（含可能的空用户/空快照）
                    matched_items.append({
                        "entity_id": eid,
                        "ts_text": ts_text,
                        "user_name": user_name,
                        "action_snapshot": snap,
                    })
                conn.commit()
                return (inserted, matched_items)
            finally:
                conn.close()

        try:
            inserted, matched_items = await self._exec_in_executor(hass, _insert)
        except Exception as exc:
            _LOGGER.exception("[action_log] 写入失败")
            return self.json({"success": False, "error": str(exc)}, status_code=500)

        # 关联 device_history：把本次操作的用户/快照回填到对应 on_time/off_time 记录
        if matched_items:
            try:
                await self._exec_in_executor(hass, _link_device_history_to_actions, db_path, matched_items)
            except Exception as exc:
                _LOGGER.warning("[action_log] 关联 device_history 用户失败: %s", exc)

        # 写入成功后实时刷新常用设备统计 sensor
        try:
            ua_sensor = hass.data.get(DOMAIN, {}).get("user_actions_sensor")
            if ua_sensor is not None and hasattr(ua_sensor, "_async_refresh"):
                await ua_sensor._async_refresh()
        except Exception as exc:
            _LOGGER.warning("[action_log] 刷新常用设备 sensor 失败: %s", exc)

        return self.json({"success": True, "inserted": inserted})

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        try:
            days = max(1, min(365, int(request.query.get("days", 30))))
        except Exception:
            days = 30
        db_path = self._db_path

        def _load() -> list[dict]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                cutoff = int(time.time() * 1000) - days * 24 * 3600 * 1000
                conn.row_factory = sqlite3.Row
                rows = [dict(r) for r in conn.execute(
                    f"SELECT user_name, entity_id, action, name, icon, room_name, "
                    f"service, card_type, other, state_log, ts, ts_text, action_snapshot, config_id, device_type FROM {TABLE_USER_ACTIONS} "
                    f"WHERE ts >= ? ORDER BY ts ASC", (cutoff,)
                ).fetchall()]
                return rows
            finally:
                conn.close()

        try:
            rows = await self._exec_in_executor(hass, _load)
            return self.json({"success": True, "count": len(rows), "actions": rows})
        except Exception as exc:
            return self.json({"success": False, "error": str(exc)}, status_code=500)
