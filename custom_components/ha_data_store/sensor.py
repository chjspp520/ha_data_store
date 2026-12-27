"""ha_data_store 传感器实体平台。"""
from __future__ import annotations

import asyncio
import json, logging, os, sqlite3, time
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import EVENT_STATE_CHANGED, HomeAssistant
from homeassistant.helpers import entity_registry as er, network as hass_network
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval

from .const import (DOMAIN, TABLE_ENTITY_CONFIGS, TABLE_EXPORT_CONFIGS,
    TABLE_FILE_SOURCE_CONFIGS, TABLE_API_SOURCE_CONFIGS, TABLE_REPORT_ENTITIES,
    TABLE_USER_ACTIONS, TABLE_AUTOMATIONS, TABLE_AUTOMATION_LOGS,
    CATEGORY_ATTRIBUTE, VERSION, AUTOMATION_ENGINE_VERSION, RECENT_DAYS_ENTITY_ID,
    TABLE_DEVICE_HISTORY,
    TODAY_IN_HISTORY_SENSOR_ID, TODAY_IN_HISTORY_RANGE_ENTITY_ID,
    COMM_TYPE_NAME_ENTITY_ID, MANAGER_PATH,
    NOTIFICATION_SENSOR_ID, NOTIFICATION_TODAY_LATEST_MAX,
    INFO_CENTER_SENSOR_ID)
from .core.security.errors import safe_error_message as _safe_error
from .core.security.db import connect_query_only as _connect_ro
from .features.bridge.bridge_entities import get_bridge_entities_for_platform, get_bridge_device_info
from .features.daily_summary.daily_summary import build_daily_summary_sync
from .features.recent_devices.recent_devices import compute_device_last_used_sync, get_window_days
from .features.system_resources.system_resources import (CpuUsageSensor, DiskUsageSensor,
    MemoryUsageSensor, async_collect_system_info)

_LOGGER = logging.getLogger(__name__)

# 自动化星期名（与 automations.py 保持一致）
_WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# 今日家庭状态：定时（30 秒）刷新是否强制写入状态
#   True  → 每 30 秒都写状态（generated_at/last_updated 持续更新，刷新节奏可见）
#   False → 内容签名（忽略 generated_at）未变化时跳过写入，减轻 recorder 压力
FAMILY_STATUS_FORCE_WRITE = True

# ── 全屋用电/用时汇总的「本年 / 本月」节点缓存（P2） ──────────────────────
# 这两个节点需要对 device_history 做整年 / 整月扫描 + 多列 GROUP BY
# （16.8 万行库实测：本年 822 ms、本月 47 ms，而传感器每 60 秒刷新一次）。
# 与「今日」节点相比它们变化极慢，故按 device_history 的 (行数, 最大 id) 签名缓存：
#   签名变化（有新记录）→ 立即重算；签名不变 → 复用，最多复用 WHOLE_USAGE_CACHE_SECONDS。
# 「今日」节点始终实时重算（运行中设备的时长/用电要看当下）。
_WHOLE_USAGE_CACHE: dict[str, Any] = {
    "sig": None, "ts": 0.0, "monthly": None, "yearly": None,
}
WHOLE_USAGE_CACHE_SECONDS = 300.0


class TodayInHistorySensor(SensorEntity):
    """历史今日：按「月日相同」汇总通讯 / 设备 / 环境三类数据。

    状态值 = 三类数据在「历年今日」（可按设置实体的时间范围收窄）下的记录总数。

    状态属性为三个节点（分别对应一类数据源），每个节点含：
        count      匹配到的总记录数
        summary    总体汇总（含各指标）
        years      各年汇总列表（便于做年度对比）
        detail     逐条明细（最多 DETAIL_LIMIT 条）
        metrics    该数据源可用的指标说明
        dimensions 该数据源可用的分组维度

    实现直接复用历史今日接口（onthisday.run_onthisday_query），
    时间范围取自 text.ha_data_store_today_in_history_set，写法 `<时间>,<前后分钟>`
    （如 "01,80" = 01:00 前后 80 分钟、"now,60" = 此刻前后 60 分钟）；留空 = 全部数据。
    通讯类型名取自 text.ha_data_store_comm_type_name，留空则自动探测
    attr_type_defs 中 mode=comm 的类型名（见 comm.resolve_comm_type_name）。
    排除实体取自 api_settings（db_viewer → 系统配置 → 📜 历史今日）。

    刷新时机：
        1) 每整点（分钟 0、秒 0）定时刷新一次
        2) 上述任一设置实体变化时立即刷新三个节点
        3) HA 启动后延迟 5 秒首次刷新
    """

    _attr_has_entity_name = False
    _attr_name = "历史今日"
    _attr_icon = "mdi:calendar-star"
    _attr_unique_id = f"{DOMAIN}_today_in_history"
    # 不使用 HA 轮询：刷新完全由「每整点定时 + 设置变化 + 启动首次」三种方式驱动
    _attr_should_poll = False
    # 每类数据源最多返回多少条明细（控制状态属性体积，避免 recorder 截断）
    DETAIL_LIMIT = 10
    # 各年汇总最多保留多少年
    YEARS_LIMIT = 10
    # 明细字段裁剪——通讯：剔除属性提取的通用元数据列（保留全部通讯业务字段）
    DETAIL_DROP_FIELDS = "id,datetime,extra_json,name,room,updated_at"
    # 环境明细：按「房间 × 时间点」聚合（一个房间一行、多种指标成列）；
    # False = 退回逐条平铺（此时各指标混在同一个 value 列，难以区分）
    DETAIL_ENV_BY_ROOM = True

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_device_info = device_info
        self._attr_native_value = 0
        self._attr_extra_state_attributes = {}
        self.entity_id = TODAY_IN_HISTORY_SENSOR_ID

    def _read_window(self) -> tuple[str, int] | None:
        """读取设置实体的时间范围；缺失/非法/留空一律返回 None（= 全部数据）。"""
        from .features.onthisday.onthisday import parse_window_setting  # 延迟导入，避免模块互相导入

        state = self._hass.states.get(TODAY_IN_HISTORY_RANGE_ENTITY_ID)
        raw = getattr(state, "state", "") if state else ""
        return parse_window_setting(raw)

    def _read_comm_type_name(self) -> str:
        """读取通讯数据表类型名设置（与通讯 / 历史今日 API 共用同一实现，避免口径不一致）。"""
        from .features.comm.comm import read_comm_type_name_setting  # 延迟导入，避免模块互相导入

        return read_comm_type_name_setting(self._hass)

    def _load_data(self, parsed: tuple[str, int] | None, comm_type_name: str = ""):
        from .features.onthisday.onthisday import describe_window_setting, run_onthisday_query

        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        if not db_path:
            return {"total": 0, "error": "数据库路径未就绪"}

        now = datetime.now()
        params = {
            "date": now.strftime("%Y-%m-%d"),
            "mode": "detail",          # detail 同时给出明细与汇总
            "limit": self.DETAIL_LIMIT,
            "content_len": 60,
            "with_years": 1,
            "years_limit": self.YEARS_LIMIT,
        }
        if parsed:
            # 设置形如 "01,80" / "now,60" → 接口的 at=<时间>&window=<前后分钟>
            at, window = parsed
            params["at"] = at
            if window:
                params["window"] = window
        # 通讯数据表类型名：留空则由 onthisday 自动探测 attr_type_defs 中 mode=comm 的类型名
        if comm_type_name:
            params["type_name"] = comm_type_name

        nodes: dict[str, Any] = {}
        total = 0
        warnings: list[str] = []
        exclude_ids: list[str] = []
        resolved_type_name = ""
        for source in ("comm", "device", "env"):
            node: dict[str, Any] = {}
            query = {**params, "source": source}
            # 明细字段裁剪（只影响 detail，汇总/各年统计不受影响）
            if source == "comm":
                query["drop_fields"] = self.DETAIL_DROP_FIELDS
            elif source == "env" and self.DETAIL_ENV_BY_ROOM:
                # 一个房间一行、多种指标成列（温度/湿度/… 不再混在同一个 value 里）
                query["env_by_room"] = 1
            try:
                result = run_onthisday_query(db_path, query)
            except Exception as exc:  # noqa: BLE001 - 某类无数据/表未建不影响其它两类
                node["error"] = _safe_error(exc)
                nodes[source] = node
                warnings.append(f"{source}: {_safe_error(exc)}")
                continue
            if not exclude_ids:
                # 三个数据源读到的是同一份设置，取其一即可
                exclude_ids = list(result.get("exclude_entities") or [])
            if source == "comm":
                # 回显实际生效的类型名（可能来自设置，也可能是自动探测的结果）
                resolved_type_name = str(result.get("type_name") or "")
            count = int(result.get("total") or 0)
            node.update({
                "count": count,
                "returned": int(result.get("count") or 0),
                "tables": result.get("tables", []),
                "metrics": result.get("metrics", {}),
                "dimensions": result.get("dimensions", []),
                "summary": result.get("summary", {}),
                "years": result.get("year_summaries", []),
                "detail": result.get("rows", []),
            })
            nodes[source] = node
            total += count

        data: dict[str, Any] = {
            "on_this_day": now.strftime("%m-%d"),
            "base_date": now.strftime("%Y-%m-%d"),
            "range": describe_window_setting(parsed),
            "at": parsed[0] if parsed else "",
            "window": parsed[1] if parsed else 0,
            "exclude_entities": exclude_ids,
            "exclude_count": len(exclude_ids),
            "comm_type_name": resolved_type_name or comm_type_name or "（自动探测）",
            "total": total,
            "comm": nodes.get("comm", {}),
            "device": nodes.get("device", {}),
            "env": nodes.get("env", {}),
        }
        if warnings:
            data["warnings"] = warnings
        return data

    async def _async_refresh(self, now=None):
        # hass.states 只能在事件循环线程访问，先取设置值再进 executor 查库
        parsed = self._read_window()
        comm_type_name = self._read_comm_type_name()
        try:
            data = await self._hass.async_add_executor_job(
                self._load_data, parsed, comm_type_name)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[HDS] 历史今日传感器刷新失败: %s", exc)
            return
        self._attr_native_value = data.get("total", 0)
        self._attr_extra_state_attributes = data
        self.async_write_ha_state()


class MonitoredEntitiesSensor(SensorEntity):
    _attr_has_entity_name = True; _attr_translation_key = "monitored_entities"
    _attr_icon = "mdi:server"; _attr_native_unit_of_measurement = "个"

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_monitored_entities"
        self._attr_device_info = device_info
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}

    def _load_data(self):
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        if not db_path: return {"total": 0}
        try:
            conn = _connect_ro(db_path, timeout=30); conn.row_factory = sqlite3.Row
            try:
                rows = [dict(r) for r in conn.execute(f"SELECT * FROM {TABLE_ENTITY_CONFIGS} WHERE enabled = 1 ORDER BY category, entity_id").fetchall()]
                exports = [dict(r) for r in conn.execute(f"SELECT * FROM {TABLE_EXPORT_CONFIGS} WHERE enabled = 1").fetchall()]
                file_srcs = [dict(r) for r in conn.execute(f"SELECT * FROM {TABLE_FILE_SOURCE_CONFIGS} WHERE enabled = 1").fetchall()]
                api_srcs = [dict(r) for r in conn.execute(f"SELECT * FROM {TABLE_API_SOURCE_CONFIGS} WHERE enabled = 1").fetchall()]
            finally: conn.close()

            device_list, env_list, attr_list = [], [], []
            for r in rows:
                eid = r["entity_id"]; st = self._hass.states.get(eid)
                status = "unknown"; state_val = st.state if st else "unavailable"
                if state_val in ("unavailable", "unknown"): status = "unavailable"
                elif r["category"] == "device":
                    status = "online" if state_val in ("on","open","heat","cool","auto","dry","fan_only","home") else ("offline" if state_val in ("off","closed","not_home") else "online")
                elif r["category"] == CATEGORY_ATTRIBUTE: status = "online"
                else:
                    try: float(state_val); status = "online"
                    except: status = "unavailable"
                item = {"entity_id": eid, "status": status, "state": state_val[:30]}
                if r["category"] == "device": device_list.append(item)
                elif r["category"] == CATEGORY_ATTRIBUTE: attr_list.append(item)
                else: env_list.append(item)

            def _health(lst, sk="unavailable"):
                if not lst: return "good", 0, 0
                bad = sum(1 for e in lst if e["status"] == sk)
                t = len(lst)
                if bad == 0: return "good", t-bad, bad
                if bad < t: return "warn", t-bad, bad
                return "bad", t-bad, bad

            d_h, d_o, d_b = _health(device_list); e_h, e_o, e_b = _health(env_list)
            a_b = sum(1 for e in attr_list if e["status"] == "unavailable")
            a_h = "good" if a_b == 0 else "bad"
            a_o = len(attr_list) - a_b
            exp_bad = sum(1 for r in exports if not self._hass.states.get(r["entity_id"]) or self._hass.states.get(r["entity_id"]).state in ("unavailable","unknown"))
            exp_h = "good" if not exports or exp_bad==0 else ("warn" if exp_bad<len(exports) else "bad")
            fs_bad = sum(1 for r in file_srcs if not r.get("file_path") or not os.path.isfile(r["file_path"]))
            fs_h = "good" if not file_srcs or fs_bad==0 else "bad"
            as_bad = sum(1 for r in api_srcs if int(r.get("fail_count",0))>0)
            as_h = "good" if not api_srcs or as_bad==0 else ("warn" if as_bad<len(api_srcs) else "bad")
            db_size = os.path.getsize(db_path) if os.path.isfile(db_path) else 0
            if db_size<1024: sz = f"{db_size} B"
            elif db_size<1048576: sz = f"{db_size/1024:.0f} KB"
            else: sz = f"{db_size/1048576:.1f} MB"
            return {"total":len(rows),"device":{"count":len(device_list),"health":d_h,"ok":d_o,"bad":d_b},"environment":{"count":len(env_list),"health":e_h,"ok":e_o,"bad":e_b},"attribute":{"count":len(attr_list),"health":a_h,"ok":a_o,"bad":a_b},"export":{"count":len(exports),"health":exp_h,"bad":exp_bad,"ok":len(exports)-exp_bad},"file_source":{"count":len(file_srcs),"health":fs_h,"bad":fs_bad},"api_source":{"count":len(api_srcs),"health":as_h,"bad":as_bad,"ok":len(api_srcs)-as_bad},"db_size":sz,"db_size_bytes":db_size,"entities":rows}
        except Exception as e:
            _LOGGER.error("[HDS] 传感器加载失败: %s", e); return {"total":0,"error":str(e)}

    async def _async_refresh(self, now=None):
        data = await self._hass.async_add_executor_job(self._load_data)
        self._attr_native_value = data.get("total", 0)
        self._attr_extra_state_attributes = data; self.async_write_ha_state()


class UserActionsSensor(SensorEntity):
    """前端操作记录统计传感器（常用设备分析）。

    状态值 = 近 N 天有操作的不同设备实体数（按 entity_id 去重，不随用户重复计算）
    状态属性 = 近 N 天按 (用户, action_snapshot) 聚合的设备列表（含完整 tapAction 快照，
              前端可直接据此还原设备控制面板），同一实体被不同用户操作时各自独立成条，
              每条带独立 user_name / count / last_used，按使用次数降序。
              额外字段：total_user_devices = 用户×设备 组合条数。

    另有 all 节点（数据源 device_history，与 devices 节点互补）：
      all / total_all → 每个 entity_id 一条「最近使用」记录，覆盖自动化触发等非前端卡片操作，
        字段 entity_id/name/room/icon/running/last_used/last_used_text/on_time/off_time/
        count/duration/duration_hour/energy，按最近使用时间倒序；
        all_range = 实际统计范围文案，exclude_count = 生效的排除项个数。
      规则：最新记录 on_time 有值且 off_time 空 → running=true、last_used_text=当前时刻；
            否则 last_used_text = 该记录 off_time。

    窗口天数：读 number.ha_data_store_recent_days（本类的 WINDOW_DAYS 仅为默认值）；
    排除项：api_settings.recent_exclude_entities（db_viewer「近期使用设备排除项」配置）。
    """

    _attr_has_entity_name = False
    _attr_name = "近期使用设备"
    _attr_icon = "mdi:chart-histogram"
    _attr_native_unit_of_measurement = "个"

    # 统计窗口（天）默认值；实际值优先读设置实体 number.ha_data_store_recent_days
    # （缺失/非法/超范围回退此默认值，见 recent_devices.get_window_days）
    WINDOW_DAYS = 30

    # 多入口触发时的最小刷新间隔（秒），见 _async_refresh 注释（P2 防抖）
    MIN_REFRESH_INTERVAL = 5.0

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_user_actions"
        self._attr_device_info = device_info
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}
        self._last_refresh = 0.0  # P2 防抖用（单调时钟）

    def _load_data(self):
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        # 窗口天数：优先取设置实体 number.ha_data_store_recent_days，缺失/非法回退 30
        days = get_window_days(self._hass)
        if not db_path:
            return {"window_days": days, "total_actions": 0, "total_devices": 0,
                    "devices": [], "all": [], "total_all": 0}
        try:
            conn = _connect_ro(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                cutoff = int(time.time() * 1000) - days * 24 * 3600 * 1000
                rows = [dict(r) for r in conn.execute(
                    f"SELECT user_name, entity_id, action, name, icon, room_name, "
                    f"service, card_type, other, state_log, ts, ts_text, action_snapshot, config_id, device_type FROM {TABLE_USER_ACTIONS} "
                    f"WHERE ts >= ? ORDER BY ts ASC", (cutoff,)
                ).fetchall()]
            finally:
                conn.close()
        except Exception as e:
            _LOGGER.error("[HDS] user_actions 传感器加载失败: %s", e)
            return {"window_days": days, "total_actions": 0, "total_devices": 0,
                    "devices": [], "all": [], "total_all": 0, "error": str(e)}

        # 按 (用户, action_snapshot) 归一化聚合。
        # 同一设备面板多实体组合归为一条；同一实体被不同用户操作时，各自独立成条
        # （每条带独立 user_name / count / last_used），供前端按用户筛选与展示。
        groups = {}
        for r in rows:
            snap = r.get("action_snapshot") or ""
            skey = self._normalize_snapshot_key(snap, r.get("entity_id"))
            user = (r.get("user_name") or "").strip()
            # 用户 + 快照键 作为聚合键：不同用户操作同一实体拆分为独立记录
            key = f"{user}\x00{skey}"
            g = groups.get(key)
            if g is None:
                # config_id：优先取库中独立列，其次从 action_snapshot JSON 解析
                config_id = (r.get("config_id") or "").strip()
                if not config_id and snap:
                    try:
                        snap_obj = json.loads(snap)
                        if isinstance(snap_obj, dict) and isinstance(snap_obj.get("config_id"), str):
                            config_id = snap_obj["config_id"].strip()
                    except Exception as exc:
                        _LOGGER.debug("sensor.py:372 忽略异常: %s", exc)
                g = {
                    "entity_id": r.get("entity_id") or "",
                    "action": r.get("action") or "",
                    "name": r.get("name") or "",
                    "icon": r.get("icon") or "",
                    "room_name": r.get("room_name") or "",
                    "service": r.get("service") or "",
                    "user_name": user,
                    "config_id": config_id,
                    "device_type": (r.get("device_type") or "").strip(),
                    "count": 0,
                    "last_used": 0,
                    "state_log": "",
                    "action_snapshot": snap,
                }
                groups[key] = g
            g["count"] += 1
            # 记录最近一次的状态变化（rows 按 ts 升序，最后覆盖的即最新）
            cur_state = r.get("state_log") or ""
            if cur_state:
                g["state_log"] = cur_state
            if (r.get("ts") or 0) > g["last_used"]:
                g["last_used"] = r.get("ts") or 0

        devices = list(groups.values())
        # total_devices 保持为去重实体数（不随用户重复计算）
        dedup_entities = len({d["entity_id"] for d in devices if d["entity_id"]})
        for d in devices:
            # 增加人类可读的最近使用时间（本地时区），保留原始时间戳供程序使用
            d["last_used_text"] = self._format_ts(d.get("last_used") or 0)
        devices.sort(key=lambda d: (d["count"], d["last_used"]), reverse=True)

        # all 节点：device_history 全量设备的「最近使用」（每个 entity_id 一条，
        # 覆盖自动化触发等非前端卡片操作，与 devices 节点互补）。
        # 规则：最新记录 on_time 有值且 off_time 空 → running=true、last_used_text=当前时刻；
        #       否则 last_used_text = 该记录 off_time。排除项来自 api_settings（db_viewer 配置）。
        all_items: list = []
        all_range = ""
        exclude_count = 0
        try:
            all_data = compute_device_last_used_sync(db_path, window_days=days)
            all_items = all_data.get("items") or []
            all_range = all_data.get("range") or ""
            exclude_count = int(all_data.get("exclude_count") or 0)
        except Exception as e:  # noqa: BLE001
            _LOGGER.warning("[HDS] 近期使用设备 all 节点计算失败: %s", e)

        return {
            "window_days": days,
            "total_actions": len(rows),
            "total_devices": dedup_entities,
            "total_user_devices": len(devices),
            "devices": devices,
            "all": all_items,
            "total_all": len(all_items),
            "all_range": all_range,
            "exclude_count": exclude_count,
        }

    @staticmethod
    def _format_ts(ts_ms):
        """把毫秒时间戳格式化为本地可读时间字符串；非法值返回空串。"""
        if not ts_ms:
            return ""
        try:
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_ms / 1000.0))
        except Exception:
            return ""

    @staticmethod
    def _normalize_snapshot_key(snapshot_json, entity_id):
        """把 action_snapshot 归一化为稳定的聚合键。

        策略：能解析为 JSON 对象时，剔除运行时动态字段（ts 等），按键名排序后
        JSON 序列化作为键；解析失败则回退用 entity_id 作键（保证不塌缩）。
        """
        if not snapshot_json:
            return f"eid:{entity_id}"
        try:
            obj = json.loads(snapshot_json)
            if isinstance(obj, dict):
                # 剔除明显属于运行时动态/实例相关的字段
                for k in ("ts", "timestamp"):
                    obj.pop(k, None)
                try:
                    return json.dumps(obj, sort_keys=True, ensure_ascii=False)
                except Exception:
                    return f"eid:{entity_id}"
            return snapshot_json
        except Exception:
            return f"eid:{entity_id}"

    async def _async_refresh(self, now=None):
        # P2 防抖：本传感器有 4 个触发入口（30 秒定时、窗口天数设置变化、
        # 每次操作记录上报 ActionLogView、收件箱迁入完成），一次点击就能连触发多次，
        # 而每次都是「近 N 天 user_actions 全量聚合 + device_history 全量扫描」。
        # 这里限制最小刷新间隔，避免同一秒重复跑同一份聚合。
        now_mono = time.monotonic()
        if self._last_refresh and (now_mono - self._last_refresh) < self.MIN_REFRESH_INTERVAL:
            return
        self._last_refresh = now_mono
        data = await self._hass.async_add_executor_job(self._load_data)
        self._attr_native_value = data.get("total_devices", 0)
        self._attr_extra_state_attributes = data
        self.async_write_ha_state()


class ReportedEntitiesHealthSensor(SensorEntity):
    """前端卡片上报实体的健康监控传感器。

    状态值 = 掉线（unavailable）的实体个数
    状态属性 = 每个上报实体的明细（entity_id/name/icon/room_name/status/state）
    status 取值：offline=unavailable（真离线）、unknown=unknown（无状态值，
    如未被点击过的 button/input_button）、online=其余正常状态。
    """

    _attr_has_entity_name = True
    _attr_translation_key = "reported_entities_health"
    _attr_icon = "mdi:monitor-cellphone"
    _attr_native_unit_of_measurement = "个"

    def __init__(self, hass, device_info):
        self._hass = hass
        # 强制固定实体 id：sensor.ha_data_entities_health
        self._attr_unique_id = f"{DOMAIN}_reported_entities_health"
        self.entity_id = "sensor.ha_data_entities_health"
        self._attr_device_info = device_info
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}

    def _load_data(self):
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        if not db_path:
            return {"total": 0, "unknown": 0, "offline": 0, "entities": []}
        try:
            conn = _connect_ro(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                rows = [dict(r) for r in conn.execute(
                    f"SELECT entity_id, name, icon, room_name, rooms, "
                    f"entity_type, entity_device, entity_area FROM {TABLE_REPORT_ENTITIES} "
                    f"ORDER BY room_name, entity_id"
                ).fetchall()]
            finally:
                conn.close()

            # 属性：保留所有上报行（含重复 entity_id，各自带 room_name）
            entity_list = []
            # 统计按"去重后的 entity_id"计算（同一实体多行只计一次）
            seen = set()
            total_unique = 0
            offline = 0
            unknown = 0
            for r in rows:
                eid = r["entity_id"]
                st = self._hass.states.get(eid)
                if st is None:
                    # 实体不存在于 states（被删除/集成未加载）视为真离线
                    state_val = "unavailable"
                else:
                    state_val = st.state
                if state_val == "unavailable":
                    status = "offline"
                elif state_val == "unknown":
                    status = "unknown"
                else:
                    status = "online"
                entity_list.append({
                    "entity_id": eid,
                    "name": r["name"],
                    "icon": r["icon"],
                    "room_name": r["room_name"],
                    "rooms": r.get("rooms") or "",
                    "entity_type": r.get("entity_type") or "",
                    "entity_device": r.get("entity_device") or "",
                    "entity_area": r.get("entity_area") or "",
                    "status": status,
                    "state": state_val[:30],
                })
                if eid not in seen:
                    seen.add(eid)
                    total_unique += 1
                    if status == "offline":
                        offline += 1
                    elif status == "unknown":
                        unknown += 1

            return {
                "total": total_unique,           # 去重后的实体总数
                "offline": offline,              # 去重后的掉线数（unavailable）
                "unknown": unknown,              # 去重后的未知数（unknown，无状态值）
                "online": total_unique - unknown - offline,  # 去重后的在线数
                "total_rows": len(entity_list),  # 原始上报行数（含重复）
                "entities": entity_list,
            }
        except Exception as e:
            _LOGGER.error("[HDS] 上报实体健康传感器加载失败: %s", e)
            return {"total": 0, "unknown": 0, "offline": 0, "entities": []}

    async def _async_refresh(self, now=None):
        data = await self._hass.async_add_executor_job(self._load_data)
        self._attr_native_value = data.get("offline", 0)
        self._attr_extra_state_attributes = data
        self.async_write_ha_state()


class DeviceEventsSensor(SensorEntity):
    """信息中心传感器：state = 今日会话数，latest = 最近 N 条（默认极简）。

    N 由 api_settings.info_center_attr_limit 控制（0~200），默认 10。
    latest 不写 recorder（16KB 上限），仅随状态推送给订阅的前端。
    """

    _attr_has_entity_name = False
    _attr_name = "信息中心"
    _attr_icon = "mdi:information-outline"
    _attr_native_unit_of_measurement = "条"
    _unrecorded_attributes = frozenset({"latest", "event"})

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_device_events"
        self.entity_id = INFO_CENTER_SENSOR_ID
        self._attr_device_info = device_info
        self._attr_native_value = 0
        self._attr_extra_state_attributes = {}

    async def async_added_to_hass(self):
        await self.async_refresh_now()

    async def async_refresh_now(self, now=None):
        try:
            from .features.info_center.info_center import build_stats
            db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
            data = await self._hass.async_add_executor_job(build_stats, db_path)
            self._attr_native_value = int(data.get("today") or 0)
            self._attr_extra_state_attributes = data
            self.async_write_ha_state()
        except Exception as exc:
            _LOGGER.debug("[HDS] 信息中心传感器刷新失败: %s", exc)


class NotificationSensor(SensorEntity):
    """通知中心传感器。

    状态值 = 未读通知条数（**必须是纯数字**：前端据此判定是否自动弹窗）
    状态属性 = 汇总（total/today/by_level/by_category）+ 最近 N 条明细（latest）

    latest 里 detail 超长会截断（前端点开时走单条 API 取全文），并进
    `_unrecorded_attributes` 不写 recorder 历史，避免撑爆 16KB 上限。
    """

    # 显式 False：has_entity_name=True 时 HA 会把 friendly_name 拼成「设备名 + 实体名」，
    # 这里要的就是纯「通知」（entity_id 仍固定为 sensor.ha_data_store_notifications）
    _attr_has_entity_name = False
    _attr_name = "通知"
    _attr_icon = "mdi:bell"
    _attr_native_unit_of_measurement = "条"
    # recorder 单状态属性上限 16384 字节：latest / targets 不进历史
    _unrecorded_attributes = frozenset({"latest", "targets"})

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_notifications"
        # 强制固定实体 id：sensor.ha_data_store_notifications
        self.entity_id = NOTIFICATION_SENSOR_ID
        self._attr_device_info = device_info
        self._attr_native_value = 0
        self._attr_extra_state_attributes = {}

    async def async_added_to_hass(self):
        """实体加入后：修正注册表名称 + 立即读一次。"""
        # 旧版本注册时 has_entity_name=True，friendly_name 会带「设备名 + 」前缀；
        # 这里把注册表里的名称固定为「通知」（只在不曾手动改名时写，之后用户改的优先）。
        try:
            from homeassistant.helpers import entity_registry as _er
            _reg = _er.async_get(self._hass)
            _entry = _reg.async_get(self.entity_id)
            if _entry and not _entry.name_by_user and _entry.name != "通知":
                _reg.async_update_entity(self.entity_id, name="通知")
        except Exception as _exc:  # noqa: BLE001
            _LOGGER.debug("[HDS] 通知传感器名称修正失败: %s", _exc)
        await self.async_refresh_now()

    async def _collect_notify_targets(self):
        """枚举 hass 里已注册的 notify.* 平台服务（排除 send_message / notify 两个通用项）。

        放在属性里是为了让前端/模板能直接拿到「能发给谁」，不用再查一次接口。
        """
        # 优先复用 NotificationManager（单一来源，排除项与投递侧完全一致）
        _mgr = self._hass.data.get(DOMAIN, {}).get("notification_manager")
        if _mgr is not None:
            try:
                # 带上归属用户：前端「收件用户 / 通知设备」两个下拉都靠它，
                # 不需要额外配 API 地址（sensor 属性任何卡片都能读）
                return await _mgr.targets_with_users()
            except Exception:
                try:
                    return _mgr.targets()
                except Exception as exc:
                    _LOGGER.debug("sensor.py:637 忽略异常: %s", exc)
        out = []
        try:
            services = self._hass.services.async_services().get("notify", {})
        except Exception:
            return out
        for name, svc in (services or {}).items():
            if name in ("send_message", "notify", "persistent_notification"):
                continue
            label = getattr(svc, "name", None) or name
            out.append({
                "service": f"notify.{name}",
                "name": str(label),
                "user_id": "",
                "user_name": "",
            })
        out.sort(key=lambda x: x["service"])
        return out

    def _load_data(self):
        from .features.notifications.manager import build_sensor_stats
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        # 只装「今日」+ 软上限（统计仍按全量算，见 build_sensor_stats 的注释）
        return build_sensor_stats(db_path, NOTIFICATION_TODAY_LATEST_MAX)

    async def async_refresh_now(self, now=None):
        """主动刷新（通知投递/已读/删除后由 NotificationManager 调用）。"""
        data = await self._hass.async_add_executor_job(self._load_data)
        # targets 在事件循环里枚举（services 是循环内的对象，不要丢进 executor）
        data["targets"] = await self._collect_notify_targets()
        self._attr_native_value = int(data.get("unread") or 0)
        self._attr_extra_state_attributes = data
        self.async_write_ha_state()


class HelperSummarySensor(SensorEntity):
    """辅助元素统计传感器。

    把「辅助元素」下所有实体聚合为一个新实体：
      状态值        = 辅助元素个数
      状态属性      = 每个辅助元素的明细列表（entity_id/name/icon/source_type/source_entity_id）
    """

    _attr_has_entity_name = True
    _attr_translation_key = "helper_summary"
    _attr_icon = "mdi:puzzle"
    _attr_native_unit_of_measurement = "个"

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_helper_summary"
        # 强制固定实体 id：sensor.ha_data_store_helper
        self.entity_id = "sensor.ha_data_store_helper"
        self._attr_device_info = device_info
        self._attr_native_value = 0
        self._attr_extra_state_attributes = {}

    def _load_data(self):
        items = self._hass.data.get(DOMAIN, {}).get("helper_entities", []) or []
        entities = []
        for it in items:
            inst_list = it.get("entities") or []
            if not inst_list:
                # 无实体实例兜底：用 item 自身字段
                eid = it.get("entity_id") or ""
                if not eid:
                    continue
                entities.append({
                    "entity_id": eid,
                    "name": it.get("device_name") or eid,
                    "icon": "",
                    "source_type": it.get("source_type") or "",
                    "source_entity_id": it.get("source_entity_id") or "",
                })
                continue
            for ent in inst_list:
                eid = getattr(ent, "entity_id", None) or it.get("entity_id") or ""
                if not eid:
                    continue
                name = getattr(ent, "_attr_name", None) or it.get("device_name") or eid
                icon = getattr(ent, "_attr_icon", None) or ""
                entities.append({
                    "entity_id": eid,
                    "name": name,
                    "icon": icon,
                    "source_type": it.get("source_type") or "",
                    "source_entity_id": it.get("source_entity_id") or "",
                })
        # 按 entity_id 去重（同一实体多引用只保留一份）
        seen = set()
        unique = []
        for x in entities:
            if x["entity_id"] in seen:
                continue
            seen.add(x["entity_id"])
            unique.append(x)
        unique.sort(key=lambda x: (x["name"] or "").lower())
        return {"total": len(unique), "entities": unique}

    async def _async_refresh(self, now=None):
        data = await self._hass.async_add_executor_job(self._load_data)
        self._attr_native_value = data.get("total", 0)
        self._attr_extra_state_attributes = data
        self.async_write_ha_state()


class PowerAllSensor(SensorEntity):
    """全部用电量统计传感器。

    把「用电计量」下所有已注册的用电实体聚合为一个新实体：
      状态值        = 用电实体个数（去重，三个累计实体传感器/功率设备）
      状态属性 total（合计节点，不受 text.ha_data_store_ele_list 条数限制）：
        count  → 用电实体个数（与状态值一致）
        power  → 当前全屋功率(W)：全部启用 meter 的有效读数求和
                 （unavailable/unknown/非数值/负值不参与）
        today  → 今日用电合计(kWh，各 meter 今日实时累计求和)
        month  → 本月用电合计(kWh = 月基数 + 今日实时)
        year   → 本年用电合计(kWh = 年基数 + 今日实时)
        room[] → 按房间汇总同四项（房间由各 meter 配置 room 决定，
                 空 room 归入「未分配」），count = 该房间用电实体个数
      状态属性 entities = 每个用电实体的明细（受列表条数限制）
        entity_id / name / icon / room / device / power_entity / period /
        daylist/monthlist/yearlist
    实体 ID 固定为 sensor.ha_data_store_all_power。
    """

    _attr_has_entity_name = True
    _attr_icon = "mdi:flash"
    _attr_native_unit_of_measurement = "个"

    # 列表条数设置实体与默认值（日,月,年）
    _EL_LIST_ENTITY = "text.ha_data_store_ele_list"
    _EL_LIMITS_DEFAULT = (3, 3, 3)

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_power_all_summary"
        self.entity_id = "sensor.ha_data_store_all_power"
        self._attr_name = "全部用电量"
        self._attr_device_info = device_info
        self._attr_native_value = 0
        self._attr_extra_state_attributes = {}

    def _ele_limits(self):
        """从 text.ha_data_store_ele_list 解析 (日条数, 月条数, 年条数)。

        状态缺失 / 格式非法 / 含负数 → 一律回退默认 (3,3,3)。
        """
        try:
            state = self._hass.states.get(self._EL_LIST_ENTITY)
            raw = (state.state if state else "") or ""
        except Exception:
            return self._EL_LIMITS_DEFAULT
        parts = [p.strip() for p in str(raw).split(",")]
        if len(parts) != 3:
            return self._EL_LIMITS_DEFAULT
        nums = []
        for p in parts:
            try:
                v = int(p)
            except (TypeError, ValueError):
                return self._EL_LIMITS_DEFAULT
            if v < 0:
                return self._EL_LIMITS_DEFAULT
            nums.append(v)
        return (nums[0], nums[1], nums[2])

    def _load_data(self, limits, power_values):
        """采集 all_power 合计节点 + 明细（executor 线程执行）。

        limits       = (日,月,年) 各列表显示条数；0 表示不显示该列表。
        power_values = {功率实体: 当前数值}（异步侧预取），每项明细的
                       power_value 与 total.power 合计均只取该值；
                       仅有效读数(>=0)计入 power 合计。
        三个用电实体自身的 daylist/monthlist/yearlist 保持全量，不受影响；
        total 合计不受 limits 限制。
        """
        mgr = self._hass.data.get(DOMAIN, {}).get("power_energy_manager")
        entities = []
        # 合计节点：按 meter（功率设备配置）逐路汇总
        sum_power = 0.0
        sum_today = 0.0
        sum_month = 0.0
        sum_year = 0.0
        room_acc: dict[str, dict] = {}
        if mgr is not None:
            for eid, st in list(getattr(mgr, "_meters", {}).items()):
                cur = mgr.state_of(eid)
                sensors = st.get("sensors") or {}
                # 取该 meter 的配置（room/device_name/entity_id 等）
                cfg = {}
                for _ent in list(sensors.values()):
                    _c = getattr(_ent, "_cfg", None)
                    if _c:
                        cfg = _c
                        break
                room = (cfg.get("room") or "").strip() or "未分配"
                # 用电合计（kWh）：今日实时累计 / 月基数+今日 / 年基数+今日
                today_v = float(cur.get("daily") or 0)
                month_v = float(cur.get("monthly") or 0)
                year_v = float(cur.get("yearly") or 0)
                # 功率合计（W）：仅有效读数（>=0）参与，unavailable/负值不参与
                pv = power_values.get(cfg.get("entity_id") or eid)
                power_v = pv if (pv is not None and pv >= 0) else 0.0
                acc = room_acc.get(room)
                if acc is None:
                    acc = {"room": room, "power": 0.0, "today": 0.0,
                           "month": 0.0, "year": 0.0, "count": 0}
                    room_acc[room] = acc
                acc["power"] += power_v
                acc["today"] += today_v
                acc["month"] += month_v
                acc["year"] += year_v
                acc["count"] += len(sensors)
                sum_power += power_v
                sum_today += today_v
                sum_month += month_v
                sum_year += year_v

                # ↓ 明细列表（受 ele_list 条数限制，原逻辑不变）↓
                period_def = {
                    "daily": ("day", cur["date"], cur["daily"], "daylist", limits[0]),
                    "monthly": ("month", cur["date"][:7], cur["monthly"], "monthlist", limits[1]),
                    "yearly": ("year", cur["date"][:4], cur["yearly"], "yearlist", limits[2]),
                }
                for suffix, ent in list(sensors.items()):
                    ent_id = getattr(ent, "entity_id", None)
                    if not ent_id:
                        continue
                    device_name = cfg.get("device_name") or ""
                    power_entity = cfg.get("entity_id") or ""
                    item = {
                        "entity_id": ent_id,
                        "name": getattr(ent, "_attr_name", None) or ent_id,
                        "icon": getattr(ent, "_attr_icon", None) or "mdi:flash",
                        "room": cfg.get("room") or "",
                        "device": device_name,
                        "power_entity": power_entity,
                    }
                    # 功率实体当前值（已由 async 侧预取）
                    if power_entity and power_entity in power_values:
                        item["power_value"] = power_values[power_entity]
                    if suffix in period_def:
                        field, key, value, list_attr, limit_n = period_def[suffix]
                        item["period"] = suffix
                        # 条数为 0 → 不输出该列表字段（0,0,0 表示不显示 day/month/year 列表）
                        if not limit_n:
                            entities.append(item)
                            continue
                        # 列表为升序（旧→新），保留最近 N 条后倒序 → 最新在最上面
                        full = mgr.period_list_of(eid, field, key, value)
                        if full:
                            item[list_attr] = full[-limit_n:][::-1]
                    entities.append(item)
        # 去重（同一实体只保留一份）并按名称排序
        seen = set()
        unique = []
        for x in entities:
            if x["entity_id"] in seen:
                continue
            seen.add(x["entity_id"])
            unique.append(x)
        unique.sort(key=lambda x: (x["name"] or "").lower())

        # 房间合计列表（按今日用电降序，其次房间名）
        rooms = []
        for acc in room_acc.values():
            rooms.append({
                "room": acc["room"],
                "count": acc["count"],
                "power": round(acc["power"], 1),
                "today": round(acc["today"], 2),
                "month": round(acc["month"], 2),
                "year": round(acc["year"], 2),
            })
        rooms.sort(key=lambda x: (-x["today"], x["room"]))

        return {
            "total": {
                "count": len(unique),
                "power": round(sum_power, 1),
                "today": round(sum_today, 2),
                "month": round(sum_month, 2),
                "year": round(sum_year, 2),
                "room": rooms,
            },
            "entities": unique,
        }

    async def _async_refresh(self, now=None):
        limits = self._ele_limits()
        # async 线程内预取各功率实体的当前值（executor 中不允许访问 hass.states）
        power_values = {}
        mgr = self._hass.data.get(DOMAIN, {}).get("power_energy_manager")
        if mgr is not None:
            seen_power = set()
            for _eid, st in list(getattr(mgr, "_meters", {}).items()):
                for _suffix, ent in list((st.get("sensors") or {}).items()):
                    cfg = getattr(ent, "_cfg", {}) or {}
                    pe = cfg.get("entity_id") or ""
                    if not pe or pe in seen_power:
                        continue
                    seen_power.add(pe)
                    s = self._hass.states.get(pe)
                    if s is None:
                        continue
                    try:
                        pv = round(float(str(s.state)), 2)
                    except (TypeError, ValueError):
                        continue
                    power_values[pe] = pv
        data = await self._hass.async_add_executor_job(self._load_data, limits, power_values)
        total = data.get("total") or {}
        self._attr_native_value = total.get("count", 0)
        self._attr_extra_state_attributes = data
        self.async_write_ha_state()


class WholeHouseUsageSensor(SensorEntity):
    """全屋用电/用时汇总传感器（本年/本月/今日 三个三级节点）。

    与 whole_house_usage API 同口径（总计→房间→设备，含正在运行设备）。
    状态值        = 今日节点 total.energy_kwh（kWh，2 位小数）
    状态属性      = 三个节点，各自为 {scope, period, total, rooms, room_count}：
        yearly  → 本年节点
        monthly → 本月节点
        daily   → 今日节点
        rooms[].devices[] 结构：entity_id/name/count/duration_hour/energy_kwh/running
        运行中设备口径：时长=当前时间-on_time；用电：有电表取 now_kwh-on_power(kWh)，
        否则按固定功率 power_rating(W)/1000 × 时长(小时) 折算。
        generated_at → 本次计算时间（本地时区）
    每 1 分钟刷新一次。实体 ID 固定为 sensor.ha_data_store_all_room_usage。
    """

    _attr_has_entity_name = True
    _attr_icon = "mdi:lightning-bolt"
    _attr_native_unit_of_measurement = "kWh"

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_all_room_usage"
        self.entity_id = "sensor.ha_data_store_all_room_usage"
        self._attr_name = "全屋用电/用时汇总"
        self._attr_device_info = device_info
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}

    @staticmethod
    def _device_history_signature(db_path: str):
        """device_history 的轻量签名 (行数, 最大 id)，用于判断汇总是否需要重算。

        COUNT(*) 走 idx_device_entity_time 覆盖索引（16.8 万行约 8 ms），
        MAX(id) 走主键（O(1)）。
        """
        try:
            conn = _connect_ro(db_path, timeout=30)
            try:
                row = conn.execute(
                    f"SELECT COUNT(*), MAX(id) FROM {TABLE_DEVICE_HISTORY}").fetchone()
                return (row[0], row[1]) if row else None
            finally:
                conn.close()
        except Exception:  # noqa: BLE001
            return None

    def _load_data(self):
        """计算 本年/本月/今日 三个三级节点（executor 线程执行）。

        P2 优化：本年 / 本月节点走签名缓存（见 _WHOLE_USAGE_CACHE 说明），
        今日节点始终实时计算。
        """
        from .http_api import compute_whole_house_usage_sync
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        now_dt = datetime.now()
        base = {"generated_at": now_dt.strftime("%Y-%m-%d %H:%M:%S")}
        if not db_path:
            return {**base, "error": "db_path 缺失",
                    "yearly": None, "monthly": None, "daily": None}
        year = now_dt.strftime("%Y")
        month = now_dt.strftime("%Y-%m")
        today = now_dt.strftime("%Y-%m-%d")
        try:
            # 三个节点共用同一 now_dt，保证运行中设备的时长/用电口径一致
            daily = compute_whole_house_usage_sync(db_path, year, month, today, now_dt)
            sig = self._device_history_signature(db_path)
            cache = _WHOLE_USAGE_CACHE
            fresh = (
                sig is not None
                and cache["sig"] == sig
                and (time.monotonic() - cache["ts"]) < WHOLE_USAGE_CACHE_SECONDS
            )
            if fresh:
                monthly, yearly = cache["monthly"], cache["yearly"]
            else:
                monthly = compute_whole_house_usage_sync(db_path, year, month, "", now_dt)
                yearly = compute_whole_house_usage_sync(db_path, year, "", "", now_dt)
                cache.update(sig=sig, ts=time.monotonic(), monthly=monthly, yearly=yearly)
        except Exception as e:
            _LOGGER.error("[HDS] all_room_usage 计算失败: %s", e)
            return {**base, "error": str(e),
                    "yearly": None, "monthly": None, "daily": None}
        return {**base, "yearly": yearly, "monthly": monthly, "daily": daily}

    async def _async_refresh(self, now=None):
        data = await self._hass.async_add_executor_job(self._load_data)
        daily = data.get("daily") or {}
        try:
            val = (daily.get("total") or {}).get("energy_kwh")
            state = round(float(val), 2) if val is not None else None
        except (TypeError, ValueError):
            state = None
        self._attr_native_value = state
        self._attr_extra_state_attributes = data
        self.async_write_ha_state()


class AllEntitiesSensor(SensorEntity):
    """全屋实体传感器（按 entity_type 分组展示前端上报实体）。

    数据源：report_entities 表（room-elves-card 等前端实体上报）。
    状态值      = 去重后的实体个数（按 entity 去重，一个实体多个节点仍计 1 个）
    状态属性：
      nodes      → {节点名: [实体...]}，节点名 = 全表 entity_type 按逗号拆分后去重排序
      type_list  → 全部节点名（与 nodes 键一致）
      total      → 去重实体个数
      total_rows → 表内原始行数（同一 entity 存在多行时 total < total_rows）
      updated_at → 最近一次读取时间
    每个实体字段：entity/name/icon/room_name/rooms/entity_type/entity_device/entity_area
    entity_type 支持多值逗号分隔（如 "全屋灯光,快捷操作,大卫生间灯光"），拆分后
    一个实体可归属多个节点（属正常现象）；同一实体在同一节点内只出现一次。
    entity_type 为空的行归入「未分类」节点，保证不丢失。
    更新规则：report_entities 表发生变化（前端上报全量重置成功）时由写路径触发刷新，
    不做定时轮询——表不变则不更新。
    实体 ID 固定为 sensor.ha_data_store_all_entities。
    """

    _attr_has_entity_name = True
    _attr_icon = "mdi:apps"
    _attr_native_unit_of_measurement = "个"

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_all_entities"
        self.entity_id = "sensor.ha_data_store_all_entities"
        self._attr_name = "全屋实体"
        self._attr_device_info = device_info
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}
        self._last_sig = None

    def _split_types(self, raw):
        """拆分 entity_type 多值（兼容中英文逗号），返回去除空白后的非空类型列表。"""
        out = []
        for part in (raw or "").replace("，", ",").split(","):
            part = part.strip()
            if part:
                out.append(part)
        return out

    def _load_signature(self):
        """表的 (总行数, 最后上报时间)，作为"表是否变化"的轻量签名；db 缺失返回 None。"""
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        if not db_path:
            return None
        try:
            conn = _connect_ro(db_path, timeout=30)
            try:
                row = conn.execute(
                    f"SELECT COUNT(*), MAX(last_report_time) FROM {TABLE_REPORT_ENTITIES}"
                ).fetchone()
                return None if row is None else (row[0], row[1])
            finally:
                conn.close()
        except Exception as e:
            _LOGGER.error("[HDS] all_entities 变化检测失败: %s", e)
            return None

    def _load_data(self):
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        empty = {"total": 0, "total_rows": 0, "nodes": {}, "type_list": []}
        if not db_path:
            return empty
        try:
            conn = _connect_ro(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                rows = [dict(r) for r in conn.execute(
                    f"SELECT entity_id, name, icon, room_name, rooms, "
                    f"entity_type, entity_device, entity_area FROM {TABLE_REPORT_ENTITIES} "
                    f"ORDER BY room_name, entity_id"
                ).fetchall()]
            finally:
                conn.close()
        except Exception as e:
            _LOGGER.error("[HDS] all_entities 传感器加载失败: %s", e)
            return empty

        nodes = {}
        seen_eid = set()
        for r in rows:
            eid = (r.get("entity_id") or "").strip()
            if not eid:
                continue
            seen_eid.add(eid)
            entry = {
                "entity": eid,
                "name": r.get("name") or "",
                "icon": r.get("icon") or "",
                "room_name": r.get("room_name") or "",
                "rooms": r.get("rooms") or "",
                "entity_type": r.get("entity_type") or "",
                "entity_device": r.get("entity_device") or "",
                "entity_area": r.get("entity_area") or "",
            }
            types = self._split_types(entry["entity_type"])
            if not types:
                types = ["未分类"]
            for t in types:
                lst = nodes.setdefault(t, [])
                # 同一节点内同一实体只保留一份（同 entity 多行时先到先得）
                if not any(x["entity"] == eid for x in lst):
                    lst.append(entry)

        type_list = sorted(nodes.keys())
        return {
            "total": len(seen_eid),
            "total_rows": len(rows),
            "nodes": {k: nodes[k] for k in type_list},
            "type_list": type_list,
        }

    async def _async_refresh(self, now=None):
        data = await self._hass.async_add_executor_job(self._load_data)
        sig = await self._hass.async_add_executor_job(self._load_signature)
        self._last_sig = sig
        # 表内容未变化 → 不重写状态（值/节点均一致时才视为未变化）
        old_attrs = self._attr_extra_state_attributes or {}
        unchanged = (
            self._attr_native_value == data.get("total", 0)
            and old_attrs.get("total_rows") == data.get("total_rows")
            and old_attrs.get("type_list") == data.get("type_list")
            and old_attrs.get("nodes") == data.get("nodes")
        )
        if unchanged:
            return
        data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._attr_native_value = data.get("total", 0)
        self._attr_extra_state_attributes = data
        self.async_write_ha_state()

    async def _async_tick(self, now=None):
        """每分钟轻量检测 report_entities 是否变化；变化才刷新，不变不动作。"""
        sig = await self._hass.async_add_executor_job(self._load_signature)
        if sig is None:
            return
        if self._last_sig != sig:
            await self._async_refresh()


class TodayFamilyStatusSensor(SensorEntity):
    """今日家庭状态总结传感器。

    状态值（native_value）= 精简中文段落（为 0 的项整节跳过）
    attributes：
      summary      → 同一段精简文本
      sections     → 完整结构化分节（environment/devices/vacuum/health/xiaoai）
      date         → 总结日期（东八区）
      alerts       → 异常提醒列表
      overall      → normal | warning（存在提醒时为 warning）
      generated_at → 生成时间
      sections.devices.devices[] 每台设备含实时字段：
        time（最近一次关闭时间，运行中为空）/ state（实体实时状态值）/
        running（是否正在运行）/ on_user / off_user

    刷新：每 30 秒定时聚合（设备 running / state / 操作用户实时性要求）；
    另可由按钮 button.ha_data_store_daily_summary 或服务
    ha_data_store.generate_daily_summary 手动触发 async_trigger_refresh。
    定时刷新默认**强制写入**（`FAMILY_STATUS_FORCE_WRITE=True`），保证
    generated_at / last_updated 每 30 秒确实刷新；若置 False 则走内容签名去重
    （忽略 generated_at），内容未变时跳过写入以减轻 recorder 压力。
    手动触发（按钮/服务）始终强制写入。
    """

    _attr_has_entity_name = True
    _attr_translation_key = "today_family_status"
    _attr_icon = "mdi:clipboard-text-clock-outline"
    _attr_native_value = None
    _attr_extra_state_attributes = {}

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_today_family_status"
        self._attr_device_info = device_info
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}
        self._last_sig = None      # 上一次写入的数据签名（忽略 generated_at）

    def _load_data(self, date_str=None):
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        if not db_path:
            return {"date": date_str, "summary": "今日家庭状态：暂无有效数据。",
                    "status_value": "暂无数据", "sections": {}, "overall": "normal",
                    "alerts": [], "error": "db_path 缺失"}
        return build_daily_summary_sync(db_path, self._hass, date_str)

    @staticmethod
    def _signature(data: dict) -> str:
        """数据签名（忽略 generated_at）：用于判断聚合结果是否真发生变化。"""
        try:
            payload = {k: v for k, v in data.items() if k != "generated_at"}
            return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        except Exception:
            return ""

    async def async_trigger_refresh(self, date_str=None, force: bool = False):
        """生成今日总结。

        force=True  → 强制写入状态（30 秒定时刷新默认走此分支，按钮/服务手动触发）
        force=False → 内容与上次一致则跳过写入（可选，减轻 recorder 压力）
        """
        try:
            data = await self._hass.async_add_executor_job(self._load_data, date_str)
        except Exception as e:
            _LOGGER.error("[HDS] 今日总结生成失败: %s", e)
            data = {"date": date_str, "summary": f"今日家庭状态：生成失败（{e}）",
                    "status_value": "生成失败", "sections": {}, "overall": "warning",
                    "alerts": [], "error": str(e)}
        sig = self._signature(data)
        if not force and sig and sig == self._last_sig:
            return   # 内容无变化：不写状态（generated_at 变化不算变化）
        self._last_sig = sig
        self._attr_native_value = data.get("status_value", data.get("summary"))
        self._attr_extra_state_attributes = data
        self.async_write_ha_state()


class TimerElvesSensor(SensorEntity):
    """定时精灵传感器（固定实体 ID: sensor.ha_data_store_timer）。

    状态值 = 活跃任务数（一次性定时器 + 周期任务）
    状态属性：
      active_tasks      → 活跃任务数（= 状态值）
      active_timers     → 活跃一次性定时器数
      active_schedules  → 活跃周期任务数
      total_tasks       → 内存中任务总数（含历史）
      current_task      → 当前活动任务数（与 active_tasks 同义，兼容旧字段名）
      successful_task   → 成功执行数
      failed_task       → 失败执行数
      today_task        → 今日任务数
      all_task_list[]   → 全部任务明细
      time_zone         → 定时引擎时区
      updated_at        → 数据刷新时间

    数据源 = hass.data["ha_data_store"]["timer_elves"]（协调器内存，无 IO），
    由 TIMER_SIGNAL_UPDATE_SENSOR 信号实时推送刷新，另有 30 秒定时兜底。
    """

    _attr_has_entity_name = True
    _attr_name = "定时精灵"
    _attr_icon = "mdi:timer-cog-outline"

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_timer_elves"
        self._attr_device_info = device_info
        self._attr_native_value = 0
        self._attr_extra_state_attributes = {}

    def _collect(self) -> dict:
        """汇总协调器内存状态（纯内存读取，可安全在事件循环内调用）。"""
        coord = self._hass.data.get(DOMAIN, {}).get("timer_elves")
        empty = {
            "active_tasks": 0, "active_timers": 0, "active_schedules": 0,
            "total_tasks": 0, "current_task": 0, "successful_task": 0,
            "failed_task": 0, "today_task": 0, "all_task_list": [], "time_zone": "",
        }
        if coord is None:
            return empty
        try:
            tasks = coord.tasks
            timers = sum(
                1 for td in tasks.values()
                if not td.get("is_recurring") and td.get("status") == "active"
            )
            schedules = sum(
                1 for td in tasks.values()
                if td.get("is_recurring") and td.get("status") == "active"
            )
            return {
                "active_tasks": timers + schedules,
                "active_timers": timers,
                "active_schedules": schedules,
                "total_tasks": len(tasks),
                "current_task": timers + schedules,
                "successful_task": coord.stats.get("successful_task", 0),
                "failed_task": coord.stats.get("failed_task", 0),
                "today_task": coord.stats.get("today_task", 0),
                # 【必须实时构建】不能读 stats 缓存：创建/取消任务只调 _update_sensor()、
                # 不调 update_stats()，缓存里会残留"已取消的任务仍是 active / 新任务不存在"，
                # 前端据此画的进度条就会与事实相反（实测：浴霸已取消却显示客厅大灯在计时）。
                "all_task_list": (
                    coord.build_task_briefs()
                    if hasattr(coord, "build_task_briefs")
                    else coord.stats.get("all_task_list", [])
                ),
                "time_zone": coord.time_zone,
            }
        except Exception:
            return empty

    async def _async_refresh(self, now=None, payload: dict | None = None):
        """刷新状态；带 payload（信号推送）时直接采用，避免重复统计。"""
        data = payload if isinstance(payload, dict) else self._collect()
        attrs = dict(data)
        attrs.setdefault("time_zone", self._hass.data.get(DOMAIN, {}).get("timezone", ""))
        attrs["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self._attr_native_value = int(attrs.get("active_tasks") or 0)
        self._attr_extra_state_attributes = attrs
        self.async_write_ha_state()

    async def _async_apply_payload(self, payload: dict) -> None:
        """信号回调入口（payload 由 TIMER_SIGNAL_UPDATE_SENSOR 推送）。

        单独定义此方法是因为 `hass.add_job()` 只接受位置参数，
        无法用 `add_job(self._async_refresh, payload=...)` 传关键字。
        """
        await self._async_refresh(payload=payload)

    async def async_added_to_hass(self) -> None:
        """订阅协调器的任务变更信号（每次创建/执行/取消都会推送）。"""
        try:
            from homeassistant.helpers.dispatcher import async_dispatcher_connect

            from .features.timer_elves.timer_elves_const import TIMER_SIGNAL_UPDATE_SENSOR

            self.async_on_remove(
                async_dispatcher_connect(
                    self._hass,
                    TIMER_SIGNAL_UPDATE_SENSOR,
                    # hass.add_job 是线程安全入口：信号可能在非事件循环线程被派发
                    # （注意 add_job 只接受位置参数，故走专用的 payload 回调入口）
                    lambda payload: self._hass.add_job(self._async_apply_payload, payload),
                )
            )
        except Exception as e:
            _LOGGER.warning("[HDS] 定时精灵传感器信号订阅失败: %s", e)


class AutomationStatusSensor(SensorEntity):
    """简单自动化 + 上报自动化实体（ha_automation）状态传感器。

    状态值 = 启用自动化总数（简单自动化 enabled 数 + 上报自动化实体中状态为 on 的个数）
    状态属性：
      total        → 自动化总数（简单自动化 + 上报自动化实体）
      enabled      → 启用数（简单自动化 enabled + 上报自动化实体状态 on 数，= 状态值）
      disabled     → 停用数（简单自动化 disabled + 上报自动化实体状态 off/不可用 数）
      success      → 最近一次执行为成功的自动化数（上报自动化按 last_triggered 非空近似）
      failed       → 最近一次执行为失败/部分失败的自动化数
      skipped      → 最近一次执行为条件跳过的自动化数
      never        → 从未执行过的自动化数（上报自动化按 last_triggered 为空）
      total_runs   → 全部执行次数合计（上报自动化按"触发过"各计 1 次近似）
      updated_at   → 数据刷新时间
      automations[] → 每个自动化的详细信息（id/name/enabled/trigger_type/trigger_desc/
                      stop_on_error/next_run/last_run/last_result/last_duration_ms/
                      run_count/success_count/failed_count/skipped_count）
      ha_automation[] → 上报实体中的自动化实体（report_entities 表 entity_id 以
                      automation. 开头的行：entity_id/name/icon/room_name/source/
                      rooms/last_report_time）
    """

    _attr_has_entity_name = True
    _attr_translation_key = "automation_status"
    _attr_icon = "mdi:creation"
    _attr_native_unit_of_measurement = "个"

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_automation_status"
        self._attr_device_info = device_info
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}
        self._last_log_max_id: int | None = None  # automation_logs 最大 id（检测新数据）
        self._state_debounce_until = 0.0          # automation.* 实体变化防抖截止时间（monotonic）
        self._refreshing = False                  # 防重入标志

    @staticmethod
    def _parse_json(raw, default):
        """兼容 dict/list/JSON 字符串。"""
        if isinstance(raw, (dict, list)):
            return raw
        try:
            return json.loads(raw) if raw else default
        except Exception:
            return default

    @staticmethod
    def _describe_trigger(ttype, tcfg, conds=None, tree=None):
        """生成人类可读的触发描述（与 automations.py describe_trigger 一致）。

        【v7.0.4.0】
          · condition 型直接复用 automations.py 的同一份实现 —— 描述文案只维护一处；
          · 顺手补上 state 型分支：原先这里没有 state，状态触发规则在列表里
            会显示成「每天 00:00」（既有 bug）。
        """
        tcfg = tcfg if isinstance(tcfg, dict) else {}
        if ttype == "condition":
            from .features.automations.manager import AutomationManager
            return AutomationManager._describe_condition_trigger(
                conds if isinstance(conds, list) else [], tree, tcfg
            )
        if ttype == "state":
            eid = str(tcfg.get("entity_id") or "").strip() or "（未设置实体）"
            frm = str(tcfg.get("from") or "").strip()
            to = str(tcfg.get("to") or "").strip()
            attr = str(tcfg.get("attribute") or "").strip()
            subject = f"{eid}[{attr}]" if attr else eid
            try:
                hold = int(tcfg.get("for") or 0)
            except (TypeError, ValueError):
                hold = 0
            suffix = f"（持续 {hold} 秒）" if hold > 0 else ""
            if frm and to:
                return f"{subject} 从 {frm} 变为 {to}{suffix}"
            if to:
                return f"{subject} 变为 {to}{suffix}"
            if frm:
                return f"{subject} 离开 {frm}{suffix}"
            return f"{subject} 任意变化{suffix}"
        if ttype == "interval":
            try:
                secs = max(int(tcfg.get("interval_seconds") or 60), 10)
            except (TypeError, ValueError):
                secs = 60
            if secs % 3600 == 0:
                return f"每 {secs // 3600} 小时"
            if secs % 60 == 0:
                return f"每 {secs // 60} 分钟"
            return f"每 {secs} 秒"
        time_str = str(tcfg.get("time") or "00:00")
        days = tcfg.get("days") or []
        if not isinstance(days, list) or not days:
            return f"每天 {time_str}"
        names = "、".join(_WEEKDAY_NAMES[d] for d in sorted(days) if 0 <= d <= 6)
        return f"{names} {time_str}"

    def _load_data(self):
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        empty = {"total": 0, "enabled": 0, "disabled": 0, "success": 0,
                 "failed": 0, "skipped": 0, "never": 0, "total_runs": 0,
                 # 空数据（数据库未就绪）时也要能读到引擎版本
                 "engine_version": AUTOMATION_ENGINE_VERSION,
                 "updated_at": "", "automations": [], "ha_automation": []}
        if not db_path:
            return empty
        try:
            conn = _connect_ro(db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                # 【v7.0.4.0】多读 conditions / condition_tree：条件触发的描述由它们生成
                rows = [dict(r) for r in conn.execute(
                    f"SELECT id, name, enabled, trigger_type, trigger_config, "
                    f"conditions, condition_tree, stop_on_error, "
                    f"next_run, last_run, last_result FROM {TABLE_AUTOMATIONS} ORDER BY id ASC"
                ).fetchall()]
                # 按 (automation_id, status) 聚合执行记录数
                stat_rows = [dict(r) for r in conn.execute(
                    f"SELECT automation_id, status, COUNT(*) AS cnt FROM {TABLE_AUTOMATION_LOGS} "
                    f"GROUP BY automation_id, status"
                ).fetchall()]
                # 每个自动化最近一次执行的耗时
                dur_rows = [dict(r) for r in conn.execute(
                    f"SELECT automation_id, duration_ms FROM {TABLE_AUTOMATION_LOGS} "
                    f"WHERE id IN (SELECT MAX(id) FROM {TABLE_AUTOMATION_LOGS} GROUP BY automation_id)"
                ).fetchall()]
                # 当前 automation_logs 最大 id（用于检测新数据触发自动刷新）
                max_log_row = conn.execute(
                    f"SELECT COALESCE(MAX(id), 0) FROM {TABLE_AUTOMATION_LOGS}"
                ).fetchone()
                max_log_id = int(max_log_row[0] if max_log_row else 0)
                # 上报实体中的自动化实体（前端实体健康上报的 automation.* 实体）
                report_rows = [dict(r) for r in conn.execute(
                    f"SELECT entity_id, name, icon, room_name, source, rooms, "
                    f"entity_type, entity_device, entity_area, last_report_time "
                    f"FROM {TABLE_REPORT_ENTITIES} "
                    f"WHERE entity_id LIKE 'automation.%' ORDER BY entity_id ASC"
                ).fetchall()]
            finally:
                conn.close()
        except Exception as e:
            _LOGGER.error("[HDS] 自动化状态传感器加载失败: %s", e)
            empty["error"] = str(e)
            return empty

        stats: dict[int, dict[str, int]] = {}
        for s in stat_rows:
            stats.setdefault(s["automation_id"], {})[s["status"]] = s["cnt"]
        last_dur = {r["automation_id"]: r["duration_ms"] for r in dur_rows}

        automations: list[dict[str, Any]] = []
        success = failed = skipped = never = 0
        total_runs = 0
        for r in rows:
            aid = r["id"]
            st = stats.get(aid, {})
            run_count = int(sum(st.values())) if st else 0
            success_count = int(st.get("success", 0) or 0)
            failed_count = int(st.get("failed", 0) or 0) + int(st.get("partial_failed", 0) or 0)
            skipped_count = int(st.get("skipped", 0) or 0)
            total_runs += run_count
            last_result = str(r.get("last_result") or "")
            item = {
                "id": aid,
                "name": str(r.get("name") or ""),
                "enabled": bool(r.get("enabled")),
                "trigger_type": str(r.get("trigger_type") or ""),
                "trigger_desc": self._describe_trigger(
                    r.get("trigger_type"),
                    self._parse_json(r.get("trigger_config"), {}),
                    self._parse_json(r.get("conditions"), []),
                    self._parse_json(r.get("condition_tree"), None),
                ),
                "stop_on_error": bool(r.get("stop_on_error")),
                "next_run": str(r.get("next_run") or ""),
                "last_run": str(r.get("last_run") or ""),
                "last_result": last_result,
                "last_duration_ms": int(last_dur.get(aid, 0) or 0),
                "run_count": run_count,
                "success_count": success_count,
                "failed_count": failed_count,
                "skipped_count": skipped_count,
            }
            automations.append(item)
            # 按最近一次执行结果统计自动化数量
            if last_result == "success":
                success += 1
            elif last_result in ("failed", "partial_failed"):
                failed += 1
            elif last_result == "skipped":
                skipped += 1
            else:
                never += 1

        return {
            "total": len(automations),
            "enabled": sum(1 for a in automations if a["enabled"]),
            "disabled": sum(1 for a in automations if not a["enabled"]),
            "success": success,
            "failed": failed,
            "skipped": skipped,
            "never": never,
            "total_runs": total_runs,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            # 【v6.14.74】自动化引擎版本 —— 确认后端改动是否真的生效。
            #   后端目录没有 git，改了文件但没重启 HA 是常见误判，
            #   看到这个号没变就说明还在跑旧代码。
            "engine_version": AUTOMATION_ENGINE_VERSION,
            "automations": automations,
            "ha_automation": report_rows,
            "log_max_id": max_log_id,
        }

    async def async_trigger_refresh(self, now=None):
        """手动/事件/写日志回调触发的按需刷新（防重入）。

        定时器、automation_logs 新数据回调、automation.* 实体状态变化、
        按钮手动触发均走此入口；若上一轮刷新尚未结束则跳过本次。
        """
        if self._refreshing:
            return
        self._refreshing = True
        try:
            await self._async_refresh(now)
        finally:
            self._refreshing = False

    async def _async_refresh(self, now=None):
        data = await self._hass.async_add_executor_job(self._load_data)
        # 检测 automation_logs 是否有新数据（写日志回调之外的兜底，如外部直写数据库）
        log_max_id = int(data.get("log_max_id") or 0)
        if self._last_log_max_id is not None and log_max_id > self._last_log_max_id:
            _LOGGER.info(
                "[HDS] 检测到 automation_logs 新数据（id %d→%d），已自动刷新自动化状态",
                self._last_log_max_id, log_max_id,
            )
        self._last_log_max_id = log_max_id
        data.pop("log_max_id", None)
        # 合并 ha_automation（上报的 HA 原生自动化实体）状态统计：
        #   - on/off 由实体实时状态判定（无法检测/不可用/unknown 均视为停用）
        #   - last_triggered 非空视为"执行过"（计入 success 与 total_runs 各 1 次近似）
        ha_list = data.get("ha_automation") or []
        if ha_list:
            ha_on = ha_off = ha_triggered = 0
            for item in ha_list:
                st = self._hass.states.get(item.get("entity_id") or "")
                if st is not None and st.state == "on":
                    ha_on += 1
                else:
                    ha_off += 1  # off / unknown / unavailable / 实体不存在 → 停用
                if st and st.attributes.get("last_triggered"):
                    ha_triggered += 1
            data["total"] = int(data.get("total", 0)) + len(ha_list)
            data["enabled"] = int(data.get("enabled", 0)) + ha_on
            data["disabled"] = int(data.get("disabled", 0)) + ha_off
            data["success"] = int(data.get("success", 0)) + ha_triggered
            data["never"] = int(data.get("never", 0)) + (len(ha_list) - ha_triggered)
            data["total_runs"] = int(data.get("total_runs", 0)) + ha_triggered
        self._attr_native_value = data.get("enabled", 0)
        self._attr_extra_state_attributes = data
        self.async_write_ha_state()

    async def _async_on_automation_state_changed(self, event):
        """ha_automation 节点（automation.* 实体）状态变化 → 自动刷新。

        每次变化都刷新会导致高频执行（HA 原生自动化运行即产生 on/off 变化），
        故做 2 秒防抖合并；30 秒定时轮询仍作为最终兜底。
        """
        entity_id = (event.data or {}).get("entity_id", "") or ""
        if not entity_id.startswith("automation."):
            return
        now = time.monotonic()
        if now < self._state_debounce_until:
            return
        self._state_debounce_until = now + 2.0
        try:
            await self.async_trigger_refresh()
            _LOGGER.debug("[HDS] %s 状态变化，已自动刷新自动化状态", entity_id)
        except Exception as e:
            _LOGGER.error("[HDS] 响应 automation 实体变化刷新失败: %s", e)


class DbViewerUrlSensor(SensorEntity):
    """数据库浏览器访问地址传感器。

    state  = 完整可访问地址（http://IP:端口/api/ha_data_store/db_viewer）
    attributes: path / base_url / updated_at
    """

    _attr_has_entity_name = True
    _attr_translation_key = "db_viewer_url"
    _attr_icon = "mdi:database-search-outline"

    def __init__(self, hass, device_info):
        self._hass = hass
        self._attr_unique_id = f"{DOMAIN}_db_viewer_url"
        self._attr_device_info = device_info
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}

    def _load_db_info(self):
        """读取数据库存储位置、文件大小与各表记录数（同步，供 executor 调用）。

        返回 (db_path, size_bytes, total_records, records_by_table)；异常时返回 None 项。
        """
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        if not db_path:
            return None, None, None, None
        size_bytes = None
        total_records = 0
        records_by_table = {}
        try:
            size_bytes = os.path.getsize(db_path)
        except Exception as e:
            _LOGGER.warning("[HDS] 读取数据库文件大小失败: %s", e)
        try:
            conn = _connect_ro(db_path, timeout=30)
            try:
                tables = [r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()]
                for t in tables:
                    try:
                        cnt = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                    except Exception:
                        continue
                    records_by_table[t] = cnt
                    total_records += cnt
            finally:
                conn.close()
        except Exception as e:
            _LOGGER.warning("[HDS] 读取数据库记录数失败: %s", e)
        return db_path, size_bytes, total_records, records_by_table

    async def _fetch_url(self):
        """计算 db_viewer 访问地址与数据库信息（不写 state），返回 (url, attributes)。"""
        try:
            # get_url 是同步函数（返回 str），非协程
            base = hass_network.get_url(self._hass).rstrip("/")
            path = MANAGER_PATH
            attrs = {
                "path": path,
                "base_url": base,
                "version": VERSION,
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            # 数据库存储位置 / 大小 / 记录总条数（executor 避免阻塞事件循环）
            db_path, size_bytes, total_records, records_by_table = \
                await self._hass.async_add_executor_job(self._load_db_info)
            if db_path:
                attrs["db_path"] = db_path
                attrs["db_size_bytes"] = size_bytes
                attrs["db_size_mb"] = round(size_bytes / 1048576, 2) if size_bytes else 0
                attrs["total_records"] = total_records
                attrs["records_by_table"] = records_by_table
            # 系统/HA 基本信息（CPU/内存/硬盘/版本等，低频：随 10 分钟刷新更新）
            try:
                attrs["system"] = await async_collect_system_info(self._hass)
            except Exception as e:
                _LOGGER.warning("[HDS] 采集系统基本信息失败: %s", e)
                attrs["system"] = {"error": str(e)}
            return f"{base}{path}", attrs
        except Exception as e:
            _LOGGER.error("[HDS] 获取 db_viewer 访问地址失败: %s", e)
            return None, {"error": str(e)}

    async def async_trigger_refresh(self, now=None):
        """重新获取 db_viewer 访问地址并刷新传感器。"""
        url, attrs = await self._fetch_url()
        self._attr_native_value = url
        self._attr_extra_state_attributes = attrs
        self.async_write_ha_state()
        # 地址可能变化（用户新配了 internal_url / external_url、网络地址变动等），
        # 同步主设备的「访问」链接，避免设备页按钮指向旧地址（HA 重启前不再刷新）。
        if url:
            try:
                from . import async_set_manager_link
                async_set_manager_link(self._hass, self._hass.data.get(DOMAIN, {}).get("entry_id"), url)
            except Exception as e:
                _LOGGER.warning("[HDS] 同步主设备「访问」链接失败: %s", e)


def _staggered_interval(hass, callback, seconds: float, slot: int, slots: int):
    """错峰注册周期任务；返回可调用的取消句柄（与 async_track_time_interval 用法一致）。

    背景（P2）：本平台一次性注册了十几个 30 / 60 秒定时器，而
    `async_track_time_interval` 以「注册时刻」为相位，于是它们**同一帧**集中触发——
    每 30 秒一次的执行器任务风暴（多张表聚合 + 多传感器写状态）正是 CPU 尖峰的来源。
    这里把各任务的启动时间按 slot 均匀分散到 0 ~ 1 个周期内（延迟只影响首个触发点，
    之后各自保持错开的相位），从而把尖峰摊平。
    """
    offset = seconds * slot / max(1, slots)
    state: dict = {"unsub": None, "cancelled": False}

    async def _delayed_start():
        if offset:
            await asyncio.sleep(offset)
        if state["cancelled"]:
            return
        state["unsub"] = async_track_time_interval(
            hass, callback, timedelta(seconds=seconds))

    task = hass.async_create_task(_delayed_start(), f"{DOMAIN}_stagger_{slot}_{int(seconds)}")

    def _cancel():
        state["cancelled"] = True
        if state["unsub"] is not None:
            state["unsub"]()
        if not task.done():
            task.cancel()

    return _cancel


async def async_setup_entry(hass, entry, async_add_entities):
    # 存储回调
    hass.data.setdefault(DOMAIN, {})["async_add_sensor"] = async_add_entities

    device_info = DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)}, name="HA数据统一存储系统", manufacturer="HA数据统一存储系统")
    sensor = MonitoredEntitiesSensor(hass, device_info)
    report_sensor = ReportedEntitiesHealthSensor(hass, device_info)
    summary_sensor = TodayFamilyStatusSensor(hass, device_info)
    user_actions_sensor = UserActionsSensor(hass, device_info)
    automation_status_sensor = AutomationStatusSensor(hass, device_info)
    db_viewer_url_sensor = DbViewerUrlSensor(hass, device_info)
    helper_summary_sensor = HelperSummarySensor(hass, device_info)
    power_all_sensor = PowerAllSensor(hass, device_info)
    whole_usage_sensor = WholeHouseUsageSensor(hass, device_info)
    all_entities_sensor = AllEntitiesSensor(hass, device_info)
    cpu_sensor = CpuUsageSensor(hass, device_info)
    mem_sensor = MemoryUsageSensor(hass, device_info)
    disk_sensor = DiskUsageSensor(hass, device_info)
    timer_elves_sensor = TimerElvesSensor(hass, device_info)
    today_in_history_sensor = TodayInHistorySensor(hass, device_info)
    notification_sensor = NotificationSensor(hass, device_info)
    device_events_sensor = DeviceEventsSensor(hass, device_info)
    # 实体编组（挂在「编组设备」下）：
    #   sensor.ha_data_store_entity_groups  目录 sensor，属性即全量快照
    #   sensor.ha_data_store_group_entities 所有编组实体，属性只留 icon/name
    from .features.entity_group.entity_group_entities import async_setup_entity_group_sensor
    entity_group_sensor, group_entities_sensor = await async_setup_entity_group_sensor(hass)
    # 存引用，供按钮/服务触发按需刷新
    hass.data.setdefault(DOMAIN, {})["today_family_sensor"] = summary_sensor
    hass.data.setdefault(DOMAIN, {})["user_actions_sensor"] = user_actions_sensor
    hass.data.setdefault(DOMAIN, {})["automation_status_sensor"] = automation_status_sensor
    hass.data.setdefault(DOMAIN, {})["all_entities_sensor"] = all_entities_sensor
    hass.data.setdefault(DOMAIN, {})["timer_elves_sensor"] = timer_elves_sensor
    hass.data.setdefault(DOMAIN, {})["notification_sensor"] = notification_sensor
    hass.data.setdefault(DOMAIN, {})["device_events_sensor"] = device_events_sensor
    entities = [sensor, report_sensor, summary_sensor, user_actions_sensor,
                automation_status_sensor, db_viewer_url_sensor,
                helper_summary_sensor, power_all_sensor, whole_usage_sensor,
                all_entities_sensor,
                cpu_sensor, mem_sensor, disk_sensor, timer_elves_sensor,
                today_in_history_sensor, notification_sensor, device_events_sensor,
                entity_group_sensor, group_entities_sensor]
    # db_viewer 访问地址：启动时立即获取一次，后续低频刷新
    url, attrs = await db_viewer_url_sensor._fetch_url()
    db_viewer_url_sensor._attr_native_value = url
    db_viewer_url_sensor._attr_extra_state_attributes = attrs

    # 自动化状态传感器：固定实体 ID 为 sensor.ha_data_store_automation
    # （HA 实体 ID 只允许小写字母/数字/下划线，配置里的点号写法会自动归一为下划线）
    try:
        reg = er.async_get(hass)
        new_eid = "sensor.ha_data_store_automation"
        old_eid = reg.async_get_entity_id("sensor", DOMAIN, automation_status_sensor.unique_id)
        if old_eid and old_eid != new_eid:
            try:
                reg.async_update_entity(old_eid, new_entity_id=new_eid)
            except Exception as e:
                _LOGGER.warning("[HDS] 自动化状态传感器实体重命名失败（%s → %s）: %s", old_eid, new_eid, e)
        reg.async_get_or_create(domain="sensor", platform=DOMAIN,
                                unique_id=automation_status_sensor.unique_id,
                                suggested_object_id="ha_data_store_automation")
    except Exception as e:
        _LOGGER.warning("[HDS] 自动化状态传感器实体ID设置失败: %s", e)

    # 定时精灵传感器：强制固定实体 ID 为 sensor.ha_data_store_timer
    try:
        reg = er.async_get(hass)
        new_eid = "sensor.ha_data_store_timer"
        old_eid = reg.async_get_entity_id("sensor", DOMAIN, timer_elves_sensor.unique_id)
        if old_eid and old_eid != new_eid:
            try:
                reg.async_update_entity(old_eid, new_entity_id=new_eid)
            except Exception as e:
                _LOGGER.warning("[HDS] 定时精灵传感器实体重命名失败（%s → %s）: %s", old_eid, new_eid, e)
        reg.async_get_or_create(domain="sensor", platform=DOMAIN,
                                unique_id=timer_elves_sensor.unique_id,
                                suggested_object_id="ha_data_store_timer")
    except Exception as e:
        _LOGGER.warning("[HDS] 定时精灵传感器实体ID设置失败: %s", e)

    # 数据库浏览器地址传感器：强制固定实体 ID 为 sensor.ha_data_store_db_viewer_url
    try:
        reg = er.async_get(hass)
        new_eid = "sensor.ha_data_store_db_viewer_url"
        old_eid = reg.async_get_entity_id("sensor", DOMAIN, db_viewer_url_sensor.unique_id)
        if old_eid and old_eid != new_eid:
            try:
                reg.async_update_entity(old_eid, new_entity_id=new_eid)
            except Exception as e:
                _LOGGER.warning("[HDS] 数据库浏览器地址传感器实体重命名失败（%s → %s）: %s", old_eid, new_eid, e)
        reg.async_get_or_create(domain="sensor", platform=DOMAIN,
                                unique_id=db_viewer_url_sensor.unique_id,
                                suggested_object_id="ha_data_store_db_viewer_url")
    except Exception as e:
        _LOGGER.warning("[HDS] 数据库浏览器地址传感器实体ID设置失败: %s", e)

    # 三个系统资源占用传感器：固定实体 ID（cpu_usage/memory_usage/disk_usage）
    _sys_sensor_id_map = [
        (cpu_sensor, "ha_data_store_cpu_usage"),
        (mem_sensor, "ha_data_store_memory_usage"),
        (disk_sensor, "ha_data_store_disk_usage"),
    ]
    for _s, _oid in _sys_sensor_id_map:
        try:
            reg = er.async_get(hass)
            new_eid = f"sensor.{_oid}"
            old_eid = reg.async_get_entity_id("sensor", DOMAIN, _s.unique_id)
            if old_eid and old_eid != new_eid:
                try:
                    reg.async_update_entity(old_eid, new_entity_id=new_eid)
                except Exception as e:
                    _LOGGER.warning("[HDS] 系统资源传感器实体重命名失败（%s → %s）: %s", old_eid, new_eid, e)
            reg.async_get_or_create(domain="sensor", platform=DOMAIN,
                                    unique_id=_s.unique_id, suggested_object_id=_oid)
        except Exception as e:
            _LOGGER.warning("[HDS] 系统资源传感器实体ID设置失败（%s）: %s", _oid, e)

    # 辅助元素统计传感器：强制固定实体 ID 为 sensor.ha_data_store_helper
    try:
        reg = er.async_get(hass)
        new_eid = "sensor.ha_data_store_helper"
        old_eid = reg.async_get_entity_id("sensor", DOMAIN, helper_summary_sensor.unique_id)
        if old_eid and old_eid != new_eid:
            try:
                reg.async_update_entity(old_eid, new_entity_id=new_eid)
            except Exception as e:
                _LOGGER.warning("[HDS] 辅助元素统计传感器实体重命名失败（%s → %s）: %s", old_eid, new_eid, e)
        reg.async_get_or_create(domain="sensor", platform=DOMAIN,
                                unique_id=helper_summary_sensor.unique_id,
                                suggested_object_id="ha_data_store_helper")
    except Exception as e:
        _LOGGER.warning("[HDS] 辅助元素统计传感器实体ID设置失败: %s", e)

    # 全部用电量统计传感器：强制固定实体 ID 为 sensor.ha_data_store_all_power
    try:
        reg = er.async_get(hass)
        new_eid = "sensor.ha_data_store_all_power"
        old_eid = reg.async_get_entity_id("sensor", DOMAIN, power_all_sensor.unique_id)
        if old_eid and old_eid != new_eid:
            try:
                reg.async_update_entity(old_eid, new_entity_id=new_eid)
            except Exception as e:
                _LOGGER.warning("[HDS] 全部用电量传感器实体重命名失败（%s → %s）: %s", old_eid, new_eid, e)
        reg.async_get_or_create(domain="sensor", platform=DOMAIN,
                                unique_id=power_all_sensor.unique_id,
                                suggested_object_id="ha_data_store_all_power")
    except Exception as e:
        _LOGGER.warning("[HDS] 全部用电量传感器实体ID设置失败: %s", e)

    # 全屋用电/用时汇总传感器：强制固定实体 ID 为 sensor.ha_data_store_all_room_usage
    try:
        reg = er.async_get(hass)
        new_eid = "sensor.ha_data_store_all_room_usage"
        old_eid = reg.async_get_entity_id("sensor", DOMAIN, whole_usage_sensor.unique_id)
        if old_eid and old_eid != new_eid:
            try:
                reg.async_update_entity(old_eid, new_entity_id=new_eid)
            except Exception as e:
                _LOGGER.warning("[HDS] 全屋用电/用时传感器实体重命名失败（%s → %s）: %s", old_eid, new_eid, e)
        reg.async_get_or_create(domain="sensor", platform=DOMAIN,
                                unique_id=whole_usage_sensor.unique_id,
                                suggested_object_id="ha_data_store_all_room_usage")
    except Exception as e:
        _LOGGER.warning("[HDS] 全屋用电/用时传感器实体ID设置失败: %s", e)

    # 全屋实体传感器：强制固定实体 ID 为 sensor.ha_data_store_all_entities
    try:
        reg = er.async_get(hass)
        new_eid = "sensor.ha_data_store_all_entities"
        old_eid = reg.async_get_entity_id("sensor", DOMAIN, all_entities_sensor.unique_id)
        if old_eid and old_eid != new_eid:
            try:
                reg.async_update_entity(old_eid, new_entity_id=new_eid)
            except Exception as e:
                _LOGGER.warning("[HDS] 全屋实体传感器实体重命名失败（%s → %s）: %s", old_eid, new_eid, e)
        reg.async_get_or_create(domain="sensor", platform=DOMAIN,
                                unique_id=all_entities_sensor.unique_id,
                                suggested_object_id="ha_data_store_all_entities")
    except Exception as e:
        _LOGGER.warning("[HDS] 全屋实体传感器实体ID设置失败: %s", e)

    bdi = get_bridge_device_info(entry.entry_id)
    try:
        bridge_entities = get_bridge_entities_for_platform(hass, "sensor", bdi)
    except Exception as e:
        bridge_entities = []
        _LOGGER.error("[bridge] sensor 失败: %s", e)
    if bridge_entities:
        entities.extend(ent for _, ent in bridge_entities)
        reg_er = er.async_get(hass)
        for eid, ent in bridge_entities:
            reg_er.async_get_or_create(domain="sensor", platform=DOMAIN, unique_id=ent.unique_id, suggested_object_id=eid.split(".", 1)[1])
        reg = hass.data.setdefault(DOMAIN, {}).setdefault("bridge_entity_instances", {})
        for eid, ent in bridge_entities: reg[eid] = ent
        _LOGGER.info("[bridge] sensor 创建 %d 个实体", len(bridge_entities))

    async_add_entities(entities)

    # ── 一生足迹：每人一个里程传感器（独立模块，失败不影响其它传感器）──
    try:
        from .features.footprint.footprint_entities import async_setup_footprint_sensors
        await async_setup_footprint_sensors(hass, entry, async_add_entities)
    except Exception as e:  # noqa: BLE001
        _LOGGER.warning("[footprint] 数据传感器初始化失败: %s", e)

    # ── 通知中心：60 秒兜底刷新 ──
    # 正常路径由 NotificationManager 在投递/已读/删除后主动刷新（1 秒合并）；
    # 这里兜「外部直接改库」；实体挂载时的首次读取在 async_added_to_hass 里。
    try:
        async_track_time_interval(
            hass, notification_sensor.async_refresh_now, timedelta(seconds=60)
        )
    except Exception as e:  # noqa: BLE001
        _LOGGER.warning("[HDS] 通知传感器兜底刷新注册失败: %s", e)

    # 供配置端（如「历史今日」排除实体保存后）主动触发刷新
    hass.data.setdefault(DOMAIN, {})["today_in_history_sensor"] = today_in_history_sensor
    # 历史今日：每整点刷新一次（分钟 0、秒 0）；设置实体变化时另有即时刷新
    async_track_time_change(hass, today_in_history_sensor._async_refresh, minute=0, second=0)

    async def _on_otd_range_changed(event):
        """历史今日相关设置实体变化时，立即重算传感器的三个节点。"""
        entity_id = event.data.get("entity_id")
        if entity_id not in (TODAY_IN_HISTORY_RANGE_ENTITY_ID, COMM_TYPE_NAME_ENTITY_ID):
            return
        new_state = event.data.get("new_state")
        raw = getattr(new_state, "state", "") or ""
        if entity_id == COMM_TYPE_NAME_ENTITY_ID:
            _LOGGER.info("[HDS] 通讯数据表类型名已变更为 %s，立即刷新传感器",
                         raw or "（空 = 自动探测）")
        else:
            _LOGGER.info("[HDS] 历史今日时间范围已变更为 %s，立即刷新传感器",
                         raw or "（空 = 全部数据）")
        await today_in_history_sensor._async_refresh()

    hass.bus.async_listen(EVENT_STATE_CHANGED, _on_otd_range_changed)

    async def _first_otd_refresh():
        try:
            await asyncio.sleep(5)
            await today_in_history_sensor._async_refresh()
        except Exception as e:  # noqa: BLE001
            _LOGGER.exception("[HDS] 历史今日传感器首次刷新失败: %s", e)

    hass.async_create_task(_first_otd_refresh())

    # 注意：这些 30 秒级定时器统一走 _staggered_interval 错峰注册（见函数说明），
    # 否则十几个任务会同帧触发形成 CPU 尖峰。
    async_track_time_interval(hass, sensor._async_refresh, timedelta(seconds=30))
    # 定时精灵：信号推送为主，30 秒轮询兜底（防止信号丢失导致状态滞留）
    _staggered_interval(hass, timer_elves_sensor._async_refresh, 30, 1, 11)
    _staggered_interval(hass, report_sensor._async_refresh, 30, 2, 11)
    _staggered_interval(hass, helper_summary_sensor._async_refresh, 30, 3, 11)
    _staggered_interval(hass, power_all_sensor._async_refresh, 30, 4, 11)
    _staggered_interval(hass, user_actions_sensor._async_refresh, 30, 5, 11)
    # 全屋用电/用时汇总：每 1 分钟刷新
    _staggered_interval(hass, whole_usage_sensor._async_refresh, 60, 0, 2)

    # 定时精灵：启动后尽快刷一次（协调器建立任务早于本实体订阅信号）
    async def _first_timer_elves_refresh():
        try:
            await asyncio.sleep(3)
            await timer_elves_sensor._async_refresh()
        except Exception as e:  # noqa: BLE001
            _LOGGER.exception("[HDS] 定时精灵传感器首次刷新失败: %s", e)

    hass.async_create_task(_first_timer_elves_refresh())

    # 注册完成后先刷一次全屋用电/用时汇总（避免初始未知等待 1 分钟）
    async def _first_whole_usage_refresh():
        try:
            await asyncio.sleep(3)
            await whole_usage_sensor._async_refresh()
        except Exception as e:  # noqa: BLE001
            _LOGGER.exception("[HDS] 全屋用电/用时传感器首次刷新失败: %s", e)

    hass.async_create_task(_first_whole_usage_refresh())

    # 全屋实体：启动先刷一次拿初始值；之后每分钟只做轻量变化检测
    # （report_entities 内容变化才重建并写状态，不变则不更新）
    _staggered_interval(hass, all_entities_sensor._async_tick, 60, 1, 2)
    async def _first_all_entities_refresh():
        try:
            await asyncio.sleep(3)
            await all_entities_sensor._async_refresh()
        except Exception as e:  # noqa: BLE001
            _LOGGER.exception("[HDS] 全屋实体传感器首次刷新失败: %s", e)

    hass.async_create_task(_first_all_entities_refresh())

    # text.ha_data_store_ele_list（列表条数设置）变化 → 立即刷新 all_power
    async def _on_ele_list_changed(event):
        if not event.data:
            return
        if event.data.get("entity_id") != PowerAllSensor._EL_LIST_ENTITY:
            return
        try:
            await power_all_sensor._async_refresh(None)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("[HDS] 列表条数变化刷新 all_power 失败")

    hass.bus.async_listen(EVENT_STATE_CHANGED, _on_ele_list_changed)

    # number.ha_data_store_recent_days（近期使用天数设置）变化 → 立即刷新「近期使用设备」
    async def _on_recent_days_changed(event):
        if not event.data or event.data.get("entity_id") != RECENT_DAYS_ENTITY_ID:
            return
        try:
            await user_actions_sensor._async_refresh(None)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("[HDS] 窗口天数变化刷新近期使用设备失败")

    hass.bus.async_listen(EVENT_STATE_CHANGED, _on_recent_days_changed)

    # 自动化状态传感器：定时轮询作为兜底；automation_logs 新数据由写日志回调触发；
    # automation.* 实体（ha_automation 节点）状态变化实时监听触发（2 秒防抖）
    _staggered_interval(hass, automation_status_sensor.async_trigger_refresh, 30, 6, 11)
    hass.bus.async_listen(
        EVENT_STATE_CHANGED, automation_status_sensor._async_on_automation_state_changed
    )
    # db_viewer 访问地址：每 10 分钟低频刷新（HA 外部/内部地址变化时更新）
    async_track_time_interval(hass, db_viewer_url_sensor.async_trigger_refresh, timedelta(minutes=10))
    # 系统资源占用传感器：每 30 秒刷新
    _staggered_interval(hass, cpu_sensor._async_refresh, 30, 7, 11)
    _staggered_interval(hass, mem_sensor._async_refresh, 30, 8, 11)
    _staggered_interval(hass, disk_sensor._async_refresh, 30, 9, 11)

    # ── 今日家庭状态：启动后 1 分钟自动生成 + 每 30 秒更新 ──
    # 说明：设备 running / state / 操作用户需实时性，故 30 秒轮询；
    #       默认强制写入状态（FAMILY_STATUS_FORCE_WRITE=True），保证每 30 秒
    #       generated_at/last_updated 都刷新（置 False 则内容未变时跳过写入）。
    async def _delayed_first_refresh():
        """启动后延迟 1 分钟生成一次家庭状态。"""
        try:
            await asyncio.sleep(60)
            await summary_sensor.async_trigger_refresh(force=True)
            _LOGGER.info("[HDS] 今日家庭状态已自动生成（启动后1分钟）")
        except Exception as e:
            _LOGGER.exception("[HDS] 启动后自动生成今日家庭状态失败: %s", e)

    async def _periodic_refresh(now=None):
        """每 30 秒刷新家庭状态（按 FAMILY_STATUS_FORCE_WRITE 决定是否强制写入）。"""
        try:
            await summary_sensor.async_trigger_refresh(force=FAMILY_STATUS_FORCE_WRITE)
        except Exception as e:
            _LOGGER.exception("[HDS] 定时更新今日家庭状态失败: %s", e)

    hass.async_create_task(_delayed_first_refresh())
    hass.data.setdefault(DOMAIN, {})["cancel_daily_summary"] = _staggered_interval(
        hass, _periodic_refresh, 30, 10, 11,
    )
