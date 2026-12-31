"""综合查询：足迹 + 通讯 + 账单 三类数据的统一口径聚合。

【为什么单独一个模块】
footprint.py / footprint_dwell.py / footprint_metric.py 各管一段，
前端要拿「概览页全部信息」得发 6~8 个请求。本模块把三类数据按**同一时间口径**
聚合成 3 个接口：

  /api/ha_data_store/mix/overview?date=&user=     单日概览（概览页全部信息一次给全）
  /api/ha_data_store/mix/drill?level=...&...      全部/年/月/日/时 下钻 + 地点聚合
  /api/ha_data_store/mix/periods?level=...&...    哪些年/月/日有数据 + 各自合计

【口径铁律】（与 footprint_dwell.py / footprint_metric.py 保持一致）
  · 时间列：足迹 footprint_points.datetime / date；通讯 attr_comm_records.time；
    账单 personal_bills.bill_time。**全部是集成时区**，不做任何时区转换。
  · 通讯分渠道靠 `channel`：流量 / 微信 / 短信 / 语音（电话）；
    语音的 msg_type 区分 呼叫/接听/呼转；duration 是**秒**；traffic_usage 是 **MB**。
  · 账单：`amount` 有正负，方向在 `direction`（支出/收入/不计收支）；
    汇总时支出取 amount>0 的部分，收入取 direction='收入'。
  · 足迹里程：footprint_daily.distance_m（米）为准；没有日表时用
    footprint_points 的经纬度按 Haversine 累加（点级回填）。
  · 地点口径：年/时 → 省；月 → 市；日 → 县（用户指定）。
  · 空值：0 就是 0，不补 None；错误体 {"success":false,"error":"中文"}。

【性能】
单日概览：3 条 SQL（日表 1 + 通讯 1 + 账单 1），点级只在日表缺失时兜底。
下钻 / periods：按 level 一次 group by，避免 N+1。
"""

from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

from datetime import date as _date
import json
import logging
import math
import sqlite3
from typing import Any

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from aiohttp import web

from ...core.api_base import _BaseDBView
from ...core.utils.logger import get_logger as _log_local
from ...const import TABLE_FOOTPRINT_POINTS
from ..footprint.footprint_dwell import BILL_TABLE, _columns, _has_table, _num

_LOGGER = logging.getLogger(__name__)


def _err(msg: str, status: int = 400) -> web.Response:
    """与 footprint.py / footprint_metric.py 同口径的错误出口。"""
    return web.json_response(
        {"success": False, "error": msg},
        status=status,
        dumps=lambda obj: json.dumps(obj, ensure_ascii=False),
    )

# 通讯表：运行时由 resolve_comm_type_name 决定，这里只做默认；View 里会传入解析后的表名
DEFAULT_COMM_TABLE = "attr_comm_records"
FOOTPRINT_DAILY = "footprint_daily"

# channel 归一（真实库里取值：流量 / 微信 / 短信 / 语音 / 论坛留言）
CHANNEL_TRAFFIC = ("流量",)
CHANNEL_WECHAT = ("微信",)
CHANNEL_SMS = ("短信",)
CHANNEL_CALL = ("语音", "电话", "通话")


# ============================================================
#  工具
# ============================================================

def _conn(db_path: str) -> sqlite3.Connection:
    # 查询接口一律只读打开：避免与 HA 写入抢锁，也避免 disk I/O error
    try:
        c = _connect_ro(db_path, timeout=30)
    except Exception:
        c = _connect_ro(db_path, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def _cols(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    except Exception:
        return set()


def _table_nonempty(conn: sqlite3.Connection, table: str) -> bool:
    """表存在且至少有一行（避免日汇总表已建但未回填时误走空表）。"""
    if not _has_table(conn, table):
        return False
    try:
        return conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None
    except Exception:
        return False


def _sel(cols: set[str], *names: str) -> str:
    """只选真实存在的列（避免老库缺列导致 SQL 失败）。"""
    return ", ".join(n for n in names if n in cols)


def _date_expr(col: str) -> str:
    return f"substr(CAST({col} AS TEXT), 1, 10)"


def _day_str(value: Any) -> str:
    """日期归一为 YYYY-MM-DD（兼容 YYYY/M/D 历史导入格式）。"""
    return str(value or "").strip().replace("/", "-")[:10]


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """两点球面距离（米）。"""
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _fmt_traffic(mb: float) -> str:
    """流量给个可读字符串（MB/GB/TB），数值字段仍是 MB。"""
    mb = float(mb or 0)
    if mb >= 1024 * 1024:
        return f"{mb / 1024 / 1024:.2f} TB"
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.0f} MB"


def _category_of_channel(channel: str) -> str:
    ch = str(channel or "").strip()
    if ch in CHANNEL_TRAFFIC:
        return "traffic"
    if ch in CHANNEL_WECHAT:
        return "wechat"
    if ch in CHANNEL_SMS:
        return "sms"
    if ch in CHANNEL_CALL:
        return "call"
    return "other"


def _resolve_comm_table(conn: sqlite3.Connection, requested: str = "") -> str:
    """与 footprint.py 的 resolve_comm_type_name 同口径：优先指定的，否则自动找一张存在的。"""
    if requested:
        return requested
    try:
        rows = conn.execute(
            "SELECT type_name FROM attr_type_defs "
            "WHERE LOWER(IFNULL(mode,'')) = 'comm' ORDER BY type_name"
        ).fetchall()
    except Exception:
        rows = []
    for r in rows:
        name = str(r[0] or "").strip()
        if name and _has_table(conn, f"attr_{name}"):
            return f"attr_{name}"
    if _has_table(conn, DEFAULT_COMM_TABLE):
        return DEFAULT_COMM_TABLE
    return ""


# ============================================================
#  ① 概览接口：单日全部信息
# ============================================================

def mix_overview(db_path: str, date: str = "", user: str = "",
                 comm_table: str = "", level: str = "day",
                 year: str = "", month: str = "",
                 start: str = "", end: str = "") -> dict:
    """概览页全部信息，一次给全（支持 全部/日/月/年/自定义区间）。

    参数（按 level 选一个时间范围）：
      level=all    → 全部数据（忽略 date/month/year，可按 user 过滤足迹），地点=province（省），分桶=按年
      level=day    → date=YYYY-MM-DD（必填），地点=district（县区），分桶=24 小时
      level=month  → month=YYYY-MM（必填），地点=city（市），分桶=当月每日
      level=year   → year=YYYY（必填），地点=province（省），分桶=当年每月
      level=custom → start/end=YYYY-MM-DD（必填，闭区间），按跨度自动选粒度：
                      ≤31 天=按日(县区) / ≤366 天=按月(市) / >366 天=按年(省)

    返回：
      level, place_field, scope,
      footprint:{distance_km,moving_minutes,point_count,by_transport},
      places:{count, cities:[{name, footprint:{points,km}, comm:{...}, bill:{...}}]},
      comm:{count,traffic_mb,by_channel,by_place},
      bill:{count,expense,income,net,by_source,by_place},
      series:[{key,label,footprint,footprint_km,comm,comm_traffic_mb,bill,bill_amount,cities:[]}],
      hourly: series 的别名（仅 day 层级等价于 24 小时），
      transport:[{transport,label,km,points}]
    """
    if level not in ("all", "day", "month", "year", "custom"):
        return {"success": False, "error": "level 只能是 all/day/month/year/custom"}

    # 时间范围与分桶定义
    if level == "custom":
        s_s, e_s = str(start or "").strip(), str(end or "").strip()
        try:
            sd = _date.fromisoformat(s_s)
            ed = _date.fromisoformat(e_s)
        except ValueError:
            return {"success": False, "error": "custom 层级 start/end 需为 YYYY-MM-DD"}
        if ed < sd:
            sd, ed = ed, sd
            s_s, e_s = e_s, s_s
        start, end = s_s, e_s
        span = (ed - sd).days + 1
        scope_key = "custom"
        prefix = ""
        if span <= 31:
            place_field = "district"
            bucket_len = 10          # YYYY-MM-DD
            bucket_kind = "day"
        elif span <= 366:
            place_field = "city"
            bucket_len = 7           # YYYY-MM
            bucket_kind = "month"
        else:
            place_field = "province"
            bucket_len = 4           # YYYY
            bucket_kind = "year"
    elif level == "all":
        place_field = "province"
        date = month = year = ""
        scope_key = "all"
        prefix = ""
        bucket_len = 4           # YYYY
        bucket_kind = "year"
    elif level == "day":
        if not date:
            return {"success": False, "error": "day 层级缺少 date"}
        place_field = "district"
        scope_key = "date"
        prefix = str(date)
        bucket_len = 13          # YYYY-MM-DD HH
        bucket_kind = "hour"
    elif level == "month":
        if not month:
            return {"success": False, "error": "month 层级缺少 month（YYYY-MM）"}
        place_field = "city"
        scope_key = "month"
        prefix = str(month)
        bucket_len = 10          # YYYY-MM-DD
        bucket_kind = "day"
    else:
        if not year:
            return {"success": False, "error": "year 层级缺少 year（YYYY）"}
        place_field = "province"
        scope_key = "year"
        prefix = str(year)
        bucket_len = 7           # YYYY-MM
        bucket_kind = "month"

    def _time_where(col: str):
        """按 level / 自定义区间返回 (sql, args)；col 为日期列名或日期表达式。"""
        if level == "all":
            return "", []
        if level == "day":
            return f"{col} = ?", [date]
        if level == "custom":
            return (f"substr(CAST({col} AS TEXT),1,10) >= ? "
                    f"AND substr(CAST({col} AS TEXT),1,10) <= ?", [start, end])
        return f"substr({col},1,{len(prefix)}) = ?", [prefix]

    conn = _conn(db_path)
    try:
        fp_cols = _cols(conn, TABLE_FOOTPRINT_POINTS)
        daily_cols = _cols(conn, FOOTPRINT_DAILY)
        comm = _resolve_comm_table(conn, comm_table)
        comm_cols = _cols(conn, comm) if comm else set()
        bill_cols = _cols(conn, BILL_TABLE)

        # 分桶容器（key -> 三类聚合）；day 固定 24 格，其它层级按需建
        buckets: dict[str, dict] = {}

        def bucket(key: str) -> dict:
            key = str(key or "")[:bucket_len]
            if not key:
                key = ""
            if key not in buckets:
                if bucket_kind == "hour":
                    label = f"{key[11:13]}:00" if len(key) >= 13 else key
                elif bucket_kind == "day":
                    label = f"{key[8:10]} 日" if len(key) >= 10 else key
                elif bucket_kind == "year":
                    label = f"{key[:4]} 年" if len(key) >= 4 else key
                else:
                    label = f"{key[5:7]} 月" if len(key) >= 7 else key
                buckets[key] = {
                    "key": key, "label": label,
                    "footprint": {"points": 0, "meters": 0.0},
                    "comm": {"count": 0, "traffic_mb": 0.0, "sms_count": 0,
                             "wechat_count": 0, "call_count": 0, "call_duration_sec": 0},
                    "bill": {"count": 0, "amount": 0.0, "expense": 0.0, "income": 0.0, "none_amount": 0.0},
                    "places": {}
                }
            return buckets[key]

        def place_slot(b: dict, name: str) -> dict:
            return b["places"].setdefault(name, {
                "footprint": {"points": 0, "meters": 0.0},
                "comm": {"count": 0, "traffic_mb": 0.0, "sms_count": 0,
                         "wechat_count": 0, "call_count": 0},
                "bill": {"count": 0, "amount": 0.0}
            })

        # 全局地点聚合（跨分桶）
        all_places: dict[str, dict] = {}

        def global_place(name: str) -> dict:
            return all_places.setdefault(name, {
                "footprint": {"points": 0, "meters": 0.0},
                "comm": {"count": 0, "traffic_mb": 0.0, "sms_count": 0,
                         "wechat_count": 0, "call_count": 0, "call_duration_sec": 0},
                "bill": {"count": 0, "amount": 0.0}
            })

        # ── ① 足迹：日表（总里程/时长/分方式） ──
        fp = {"distance_km": 0.0, "moving_minutes": 0, "point_count": 0, "by_transport": {}}
        daily_rows = []
        if _has_table(conn, FOOTPRINT_DAILY):
            where, _args = _time_where("date")
            if user:
                where = (where + " AND " if where else "") + "user = ?"
                _args = list(_args) + [user]
            args = tuple(_args)
            _sql = f"SELECT * FROM {FOOTPRINT_DAILY}" + (f" WHERE {where}" if where else "")
            rows = conn.execute(_sql, args).fetchall()
            daily_rows = [dict(r) for r in rows]
            for d in daily_rows:
                fp["distance_km"] += _num(d.get("distance_m")) / 1000
                fp["moving_minutes"] += int(_num(d.get("moving_minutes")))
                for key in ("walk", "car", "subway", "other", "gap"):
                    meters = _num(d.get(f"distance_{key}_m"))
                    if meters > 0:
                        slot = fp["by_transport"].setdefault(key, {"km": 0.0, "points": 0})
                        slot["km"] += meters / 1000
            fp["distance_km"] = round(fp["distance_km"], 3)
            for v in fp["by_transport"].values():
                v["km"] = round(v["km"], 3)

        # ── ② 足迹地点/点数/分桶里程：优先用预聚合表 footprint_city_daily ──
        #   · 年/月/日的 places（省/市/县）与点数：全走预聚合，不扫点表
        #   · 年/月的 series 里程：日表按分桶累加（已有）
        #   · 日的 series 24 小时：日表无法拆小时，仅此一处读点表最小列集算段距离
        CD = "footprint_city_daily"
        cd_cols = _cols(conn, CD)
        has_cd = _has_table(conn, CD) and "date" in cd_cols and place_field in cd_cols
        transport_points: dict[str, int] = {}
        fp["point_count"] = 0

        if has_cd:
            where, _args = _time_where("date")
            if user:
                where = (where + " AND " if where else "") + "user = ?"
                _args = list(_args) + [user]
            args = tuple(_args)
            select_cols = _sel(cd_cols, "date", "province", "city", "district",
                               "point_count", "distance_m")
            _sql = f"SELECT {select_cols} FROM {CD}" + (f" WHERE {where}" if where else "")
            for r in conn.execute(_sql, args):
                d = dict(r)
                n = int(_num(d.get("point_count")))
                meters = _num(d.get("distance_m"))
                fp["point_count"] += n
                pname = str(d.get(place_field) or "").strip() or "未知"
                gp = global_place(pname)["footprint"]
                gp["points"] += n
                gp["meters"] += meters
                if level != "day":
                    # 年/月层级的 series 里程由 city_daily 按分桶给出
                    b = bucket(str(d.get("date") or ""))
                    b["footprint"]["points"] += n
                    b["footprint"]["meters"] += meters
                    ps = place_slot(b, pname)["footprint"]
                    ps["points"] += n
                    ps["meters"] += meters

        # 日层级：仅为了把全天轨迹拆成 24 小时（series 的 footprint_km / cities），
        # 读点表的最小列集（datetime/lon/lat），日数据仅约 2 千点、耗时 ~50ms
        if level == "day" and "date" in fp_cols:
            where = "date = ?" + (" AND user = ?" if user else "")
            args = (date, user) if user else (date,)
            rows = conn.execute(
                f"SELECT datetime, lon, lat FROM {TABLE_FOOTPRINT_POINTS} "
                f"WHERE {where} ORDER BY date, datetime",
                args,
            ).fetchall()
            prev = None
            for r in rows:
                t = str(r["datetime"] or "")
                hour = int(t[11:13]) if len(t) >= 13 and t[11:13].isdigit() else -1
                if not (0 <= hour < 24):
                    continue
                b = bucket(f"{prefix} {hour:02d}")
                b["footprint"]["points"] += 1
                if r["lon"] is not None and r["lat"] is not None:
                    if prev and r["lon"] is not None:
                        try:
                            seg = _haversine_m(float(prev[0]), float(prev[1]),
                                               float(r["lon"]), float(r["lat"]))
                            if seg < 5000:
                                b["footprint"]["meters"] += seg
                        except (TypeError, ValueError):
                            pass
                    prev = (r["lon"], r["lat"])



        # ── ③ 通讯（年/月走日汇总表，日层级走源表以保留小时拆分） ──
        comm_sum = {
            "count": 0, "traffic_mb": 0.0,
            "traffic_text": "0 MB", "sms_count": 0, "wechat_count": 0,
            "call_count": 0, "call_duration_sec": 0, "call_duration_text": "0m",
            "by_channel": {}, "by_place": {}
        }
        _cd_comm = _table_nonempty(conn, "footprint_comm_daily")
        if level != "day" and _cd_comm:
            c_cols = _cols(conn, "footprint_comm_daily")
            csel = _sel(c_cols, "date", place_field,
                        "call_out_count", "call_out_duration_sec",
                        "call_in_count", "call_in_duration_sec",
                        "call_transfer_count", "call_transfer_duration_sec",
                        "sms_send_count", "sms_recv_count", "wechat_count",
                        "other_count", "traffic_count", "traffic_mb")
            cwhere, cargs = _time_where("date")
            _sql = f"SELECT {csel} FROM footprint_comm_daily" + (
                f" WHERE {cwhere}" if cwhere else "")
            for r in conn.execute(_sql, cargs):
                d = dict(r)
                co = int(_num(d.get("call_out_count")))
                ci = int(_num(d.get("call_in_count")))
                ct = int(_num(d.get("call_transfer_count")))
                ss = int(_num(d.get("sms_send_count")))
                sr = int(_num(d.get("sms_recv_count")))
                wc = int(_num(d.get("wechat_count")))
                oc = int(_num(d.get("other_count")))
                tc = int(_num(d.get("traffic_count")))
                dur = int(_num(d.get("call_out_duration_sec"))) + int(_num(d.get("call_in_duration_sec"))) \
                      + int(_num(d.get("call_transfer_duration_sec")))
                traffic = float(_num(d.get("traffic_mb")))
                n = co + ci + ct + ss + sr + wc + oc + tc
                sms = ss + sr
                calls = co + ci + ct
                b = bucket(str(d.get("date") or ""))
                pname = str(d.get(place_field) or "").strip() or "未知"
                for slot in (b["comm"], place_slot(b, pname)["comm"],
                             global_place(pname)["comm"], comm_sum["by_place"].setdefault(pname, {
                                 "count": 0, "traffic_mb": 0.0, "sms_count": 0,
                                 "wechat_count": 0, "call_count": 0, "call_duration_sec": 0})):
                    slot["count"] += n
                    slot["traffic_mb"] += traffic
                    slot["sms_count"] = slot.get("sms_count", 0) + sms
                    slot["wechat_count"] = slot.get("wechat_count", 0) + wc
                    slot["call_count"] = slot.get("call_count", 0) + calls
                    slot["call_duration_sec"] = slot.get("call_duration_sec", 0) + dur
                comm_sum["count"] += n
                comm_sum["traffic_mb"] += traffic
                comm_sum["sms_count"] += sms
                comm_sum["wechat_count"] += wc
                comm_sum["call_count"] += calls
                comm_sum["call_duration_sec"] += dur
                for kind, cnt, tr in (("call", calls, 0.0), ("sms", sms, 0.0),
                                      ("wechat", wc, 0.0), ("traffic", tc, traffic),
                                      ("other", oc, 0.0)):
                    if cnt or tr:
                        cs = comm_sum["by_channel"].setdefault(kind, {
                            "count": 0, "traffic_mb": 0.0, "duration_sec": 0})
                        cs["count"] += cnt
                        cs["traffic_mb"] += tr
            comm_sum["traffic_mb"] = round(comm_sum["traffic_mb"], 3)
            comm_sum["traffic_text"] = _fmt_traffic(comm_sum["traffic_mb"])
            dur = comm_sum["call_duration_sec"]
            comm_sum["call_duration_text"] = (
                f"{dur // 3600}h {dur % 3600 // 60}m" if dur >= 3600 else f"{dur // 60}m")
        if (level == "day" or not _cd_comm) and comm and "time" in comm_cols:
            select_cols = _sel(comm_cols, "time", "channel", "msg_type", "duration",
                               "traffic_usage", "cost", place_field)
            where, args = _time_where(_date_expr('time'))
            _sql = f"SELECT {select_cols} FROM {comm}" + (f" WHERE {where}" if where else "")
            rows = conn.execute(_sql, args).fetchall()
            for r in rows:
                d = dict(r)
                kind = _category_of_channel(d.get("channel"))
                traffic = _num(d.get("traffic_usage"))
                dur = int(_num(d.get("duration")))
                comm_sum["count"] += 1
                comm_sum["traffic_mb"] += traffic
                cs = comm_sum["by_channel"].setdefault(kind, {
                    "count": 0, "traffic_mb": 0.0, "duration_sec": 0})
                cs["count"] += 1
                cs["traffic_mb"] += traffic
                if kind == "sms":
                    comm_sum["sms_count"] += 1
                elif kind == "wechat":
                    comm_sum["wechat_count"] += 1
                elif kind == "call":
                    comm_sum["call_count"] += 1
                    comm_sum["call_duration_sec"] += dur
                    cs["duration_sec"] += dur
                t = str(d.get("time") or "")
                b = bucket(t)
                bc = b["comm"]
                bc["count"] += 1
                bc["traffic_mb"] += traffic
                pname = str(d.get(place_field) or "").strip() or "未知"
                for slot in (place_slot(b, pname)["comm"], global_place(pname)["comm"]):
                    slot["count"] += 1
                    slot["traffic_mb"] += traffic
                if kind == "sms":
                    bc["sms_count"] += 1
                elif kind == "wechat":
                    bc["wechat_count"] += 1
                elif kind == "call":
                    bc["call_count"] += 1
                    bc["call_duration_sec"] += dur
                gp = global_place(pname)["comm"]
                if kind == "sms":
                    gp["sms_count"] += 1
                elif kind == "wechat":
                    gp["wechat_count"] += 1
                elif kind == "call":
                    gp["call_count"] += 1
                    gp["call_duration_sec"] += dur
                cp = comm_sum["by_place"].setdefault(pname, {
                    "count": 0, "traffic_mb": 0.0, "sms_count": 0,
                    "wechat_count": 0, "call_count": 0, "call_duration_sec": 0})
                cp["count"] += 1
                cp["traffic_mb"] += traffic
                if kind == "sms":
                    cp["sms_count"] += 1
                elif kind == "wechat":
                    cp["wechat_count"] += 1
                elif kind == "call":
                    cp["call_count"] += 1
                    cp["call_duration_sec"] += dur
            comm_sum["traffic_mb"] = round(comm_sum["traffic_mb"], 3)
            comm_sum["traffic_text"] = _fmt_traffic(comm_sum["traffic_mb"])
            dur = comm_sum["call_duration_sec"]
            comm_sum["call_duration_text"] = (
                f"{dur // 3600}h {dur % 3600 // 60}m" if dur >= 3600 else f"{dur // 60}m")


        # ── ④ 账单（年/月走日汇总表，日层级走源表以保留小时拆分） ──
        bill_sum = {"count": 0, "expense": 0.0, "income": 0.0, "net": 0.0,
                    "by_source": {}, "by_place": {}}
        _cd_bill = _table_nonempty(conn, "footprint_bill_daily")
        if level != "day" and _cd_bill:
            b_cols = _cols(conn, "footprint_bill_daily")
            bplace = place_field if place_field in b_cols else "city"
            bsel = _sel(b_cols, "date", bplace, "count", "expense", "income", "none_amount", "other_amount")
            _bw, _ba = _time_where("date")
            _bsql = (f"SELECT {bsel} FROM footprint_bill_daily"
                     + (f" WHERE {_bw}" if _bw else ""))
            _bargs = tuple(_ba)
            for r in conn.execute(_bsql, _bargs):
                d = dict(r)
                exp = float(_num(d.get("expense")))
                inc = float(_num(d.get("income")))
                none_a = float(_num(d.get("none_amount")))
                other_a = float(_num(d.get("other_amount")))
                amt = exp + inc + none_a + other_a
                cnt = int(_num(d.get("count")))
                b = bucket(str(d.get("date") or ""))
                pname = str(d.get(bplace) or "").strip() or "未知"
                for slot in (b["bill"], place_slot(b, pname)["bill"], global_place(pname)["bill"]):
                    slot["count"] += cnt
                    slot["amount"] += amt
                bb = b["bill"]
                bb["expense"] += exp
                bb["income"] += inc
                bb["none_amount"] += none_a + other_a
                bp = bill_sum["by_place"].setdefault(pname, {
                    "count": 0, "amount": 0.0, "expense": 0.0, "income": 0.0})
                bp["count"] += cnt
                bp["amount"] += amt
                bp["expense"] += exp
                bp["income"] += inc
                bill_sum["count"] += cnt
                bill_sum["expense"] += exp
                bill_sum["income"] += inc
            bill_sum["expense"] = round(bill_sum["expense"], 2)
            bill_sum["income"] = round(bill_sum["income"], 2)
            bill_sum["net"] = round(bill_sum["income"] - bill_sum["expense"], 2)
        if (level == "day" or not _cd_bill) and "bill_time" in bill_cols:
            # 账单县级列名是 location（不是 district）
            bill_place_col = (place_field if place_field in bill_cols else
                              "location" if place_field == "district" and "location" in bill_cols else
                              "city" if "city" in bill_cols else "province")
            select_cols = _sel(bill_cols, "bill_time", "source", "amount", "direction", bill_place_col)
            where, args = _time_where(_date_expr('bill_time'))
            _sql = f"SELECT {select_cols} FROM {BILL_TABLE}" + (f" WHERE {where}" if where else "")
            rows = conn.execute(_sql, args).fetchall()
            for r in rows:
                d = dict(r)
                amt = _num(d.get("amount"))
                direction = str(d.get("direction") or "")
                bill_sum["count"] += 1
                if direction == "收入":
                    bill_sum["income"] += amt
                elif direction == "支出" or amt > 0:
                    bill_sum["expense"] += amt
                src = str(d.get("source") or "其它")
                ss = bill_sum["by_source"].setdefault(src, {"count": 0, "amount": 0.0})
                ss["count"] += 1
                ss["amount"] += amt
                t = str(d.get("bill_time") or "")
                b = bucket(t)
                b["bill"]["count"] += 1
                b["bill"]["amount"] += amt
                if direction == "收入":
                    b["bill"]["income"] += amt
                elif direction == "支出":
                    b["bill"]["expense"] += amt
                else:
                    b["bill"]["none_amount"] += amt
                pname = str(d.get(bill_place_col) or "").strip() or "未知"
                for slot in (place_slot(b, pname)["bill"], global_place(pname)["bill"]):
                    slot["count"] += 1
                    slot["amount"] += amt
                bp = bill_sum["by_place"].setdefault(pname, {
                    "count": 0, "amount": 0.0, "expense": 0.0, "income": 0.0})
                bp["count"] += 1
                bp["amount"] += amt
                if direction == "收入":
                    bp["income"] += amt
                elif direction == "支出" or amt > 0:
                    bp["expense"] += amt
            bill_sum["expense"] = round(bill_sum["expense"], 2)
            bill_sum["income"] = round(bill_sum["income"], 2)
            bill_sum["net"] = round(bill_sum["income"] - bill_sum["expense"], 2)
            for s in bill_sum["by_source"].values():
                s["amount"] = round(s["amount"], 2)

        # ── ⑤ series（分桶序列；day 层级固定 24 小时格） ──
        series = []
        keys = sorted(buckets)
        if bucket_kind == "hour":
            # 日层级：固定 00~23 全 24 格，没数据的格也返回
            keys = [f"{prefix} {h:02d}" for h in range(24)]
        for key in keys:
            b = buckets.get(key) or bucket(key)
            city_rows = []
            for cname, slot in sorted(
                b["places"].items(),
                key=lambda kv: -(kv[1]["footprint"]["points"] + kv[1]["comm"]["count"]
                                 + kv[1]["bill"]["count"])
            ):
                city_rows.append({
                    "name": cname,
                    "footprint": slot["footprint"]["points"],
                    "footprint_km": round(slot["footprint"]["meters"] / 1000, 3),
                    "comm": slot["comm"]["count"],
                    "comm_traffic_mb": round(slot["comm"]["traffic_mb"], 3),
                    "bill": slot["bill"]["count"],
                    "bill_amount": round(slot["bill"]["amount"], 2)
                })
            c = b["comm"]
            series.append({
                "key": b["key"], "label": b["label"],
                "footprint": b["footprint"]["points"],
                "footprint_km": round(b["footprint"]["meters"] / 1000, 3),
                "comm": c["count"],
                "comm_traffic_mb": round(c["traffic_mb"], 3),
                "comm_sms_count": c["sms_count"],
                "comm_wechat_count": c["wechat_count"],
                "comm_call_count": c["call_count"],
                "bill": b["bill"]["count"],
                "bill_amount": round(b["bill"]["amount"], 2),
                "bill_income": round(b["bill"]["income"], 2),
                "bill_expense": round(b["bill"]["expense"], 2),
                "bill_none_amount": round(b["bill"]["none_amount"], 2),
                "cities": city_rows
            })

        # ── ⑥ places：三类按地点合并 ──
        places = []
        for name, slot in sorted(
            all_places.items(),
            key=lambda kv: -(kv[1]["footprint"]["points"] + kv[1]["comm"]["count"]
                             + kv[1]["bill"]["count"])
        ):
            fp_s = slot["footprint"]
            cm_s = slot["comm"]
            bl_s = slot["bill"]
            places.append({
                "name": name,
                "footprint": {
                    "points": fp_s["points"],
                    "km": round(fp_s["meters"] / 1000, 3)
                },
                "comm": {
                    "count": cm_s["count"],
                    "traffic_mb": round(cm_s["traffic_mb"], 3),
                    "sms_count": cm_s["sms_count"],
                    "wechat_count": cm_s["wechat_count"],
                    "call_count": cm_s["call_count"]
                },
                "bill": {"count": bl_s["count"], "amount": round(bl_s["amount"], 2)}
            })

        # ── ⑦ 交通里程 ──
        labels = {
            "car": "驾车", "walk": "步行", "subway": "地铁", "boat": "船",
            "bike": "骑行", "bus": "公交", "known": "其它", "gap": "未识别",
            "unknown": "静止", "": "静止"
        }
        transport = []
        for key, data in sorted(fp["by_transport"].items(), key=lambda kv: -kv[1].get("km", 0)):
            transport.append({
                "transport": key, "label": labels.get(key, key),
                "km": data.get("km", 0.0), "points": data.get("points", 0)
            })
        if not transport:
            for key, n in sorted(transport_points.items(), key=lambda kv: -kv[1]):
                transport.append({
                    "transport": key, "label": labels.get(key, key),
                    "km": 0.0, "points": n
                })

        # 数值取整（by_place 明细）
        for s in comm_sum.get("by_place", {}).values():
            s["traffic_mb"] = round(s["traffic_mb"], 3)
        for s in bill_sum.get("by_place", {}).values():
            for k in ("amount", "expense", "income"):
                s[k] = round(s[k], 2)

        scope = {"date": str(date), "year": str(year), "month": str(month)}
        if level == "custom":
            scope[scope_key] = {"start": start, "end": end}
        else:
            scope[scope_key] = "all" if level == "all" else prefix
        return {
            "success": True,
            "level": level,
            "place_field": place_field,
            "scope": scope,
            "user": user or "all",
            "footprint": fp,
            "places": {"count": len(places), "cities": places},
            "comm": comm_sum,
            "bill": bill_sum,
            "series": series,
            "hourly": series if level == "day" else [],   # 兼容旧字段名
            "transport": transport
        }
    finally:
        conn.close()

def _place_column(level: str) -> str:
    """地点口径：全部/年/时=省、月=市、日=县（用户指定）。"""
    return {
        "all": "province",
        "year": "province",
        "month": "city",
        "day": "district",
        "hour": "district"
    }.get(level, "district")


def mix_drill(db_path: str, level: str, year: str = "", month: str = "",
              date: str = "", hour: str = "", user: str = "",
              comm_table: str = "", start: str = "", end: str = "") -> dict:
    """全部 / 年 / 月 / 日 / 时 的各类合计 + 地点。

    参数：
      level = all | year | month | day | hour
      level=all 表示全部数据（不按时间过滤，忽略 year/month/date/hour/start/end；可传 user 指定人员）
      year  = 2026（level>=month 时用于缩小范围）
      month = 2026-12（level>=day 时）
      date  = 2026-12-22（level=hour 时）
      hour  = 08（level=hour 时可指定单小时）
      user  = 用户（足迹按 user 过滤；留空=全部）
      start / end = YYYY-MM-DD（可选，闭区间；用于自定义时间段，与 level 的 year/month/date 叠加）

    返回：
      level, scope:{year,month,date,hour,start,end}, place_field, buckets:[{
        key, label,
        footprint:{km, points},
        comm:{traffic_mb, traffic_text, sms_count, wechat_count, call_count, call_duration_sec},
        bill:{amount, count},
        places:[{name, km, count}]     // 全部/年时为省、月为市、日/时为县
      }], totals:{...}
    """
    if level not in ("all", "year", "month", "day", "hour"):
        return {"success": False, "error": "level 只能是 all/year/month/day/hour"}
    if level == "all":
        # 全部数据：不按时间过滤（只保留 user 人员过滤）
        year = month = date = hour = start = end = ""
    conn = _conn(db_path)
    try:
        fp_cols = _cols(conn, TABLE_FOOTPRINT_POINTS)
        daily_cols = _cols(conn, FOOTPRINT_DAILY)
        comm = _resolve_comm_table(conn, comm_table)
        comm_cols = _cols(conn, comm) if comm else set()
        bill_cols = _cols(conn, BILL_TABLE)

        # 时间范围（用前缀过滤，缩小扫描）
        range_sql = []
        range_args: list = []
        if year:
            range_sql.append("substr(CAST(date AS TEXT),1,4) = ?")
            range_args.append(str(year))
        if month:
            range_sql.append("substr(CAST(date AS TEXT),1,7) = ?")
            range_args.append(str(month))
        if date:
            range_sql.append("date = ?")
            range_args.append(str(date))
        if start:
            range_sql.append("substr(CAST(date AS TEXT),1,10) >= ?")
            range_args.append(str(start))
        if end:
            range_sql.append("substr(CAST(date AS TEXT),1,10) <= ?")
            range_args.append(str(end))
        where_fp = " AND ".join(range_sql) if range_sql else "1=1"
        if user and "user" in fp_cols:
            where_fp += " AND user = ?"
            range_args.append(user)

        # 桶 key 长度：全部=单桶、年4 月7 日10 时13
        keylen = {"all": 0, "year": 4, "month": 7, "day": 10, "hour": 13}[level]
        all_mode = level == "all"
        place_col = _place_column(level)

        buckets: dict[str, dict] = {}

        def place_slot(b: dict, name: str) -> dict:
            """桶内的地点聚合槽（三类统一结构）。"""
            return b["_places"].setdefault(name, {
                "footprint": {"points": 0, "meters": 0.0},
                "comm": {"count": 0, "traffic_mb": 0.0, "sms_count": 0,
                         "wechat_count": 0, "call_count": 0, "call_duration_sec": 0},
                "bill": {"count": 0, "amount": 0.0},
                "_bill_level": None   # 账单实际层级（无 district 时退回 city）
            })

        def bucket(key: str) -> dict:
            if all_mode:
                key = "all"
            else:
                key = str(key or "")
                if len(key) > keylen:
                    key = key[:keylen]
            if key not in buckets:
                if all_mode:
                    label = "全部"
                else:
                    label = {
                        "year": lambda k: f"{k} 年",
                        "month": lambda k: f"{k[5:7]} 月",
                        "day": lambda k: f"{k[8:10]} 日",
                        "hour": lambda k: f"{k[11:13]}:00"
                    }[level](key)
                buckets[key] = {
                    "key": key, "label": label,
                    "footprint": {"km": 0.0, "points": 0, "meters": 0.0},
                    "comm": {"traffic_mb": 0.0, "sms_count": 0, "wechat_count": 0,
                             "call_count": 0, "call_duration_sec": 0},
                    "bill": {"amount": 0.0, "count": 0, "expense": 0.0, "income": 0.0, "none_amount": 0.0},
                    "_places": {}   # name -> {footprint:{points,meters}, comm:{...}, bill:{...}}
                }
            return buckets[key]

        # ── 足迹：优先用预聚合 footprint_city_daily（年/月/日层级不扫点表） ──
        CD = "footprint_city_daily"
        cd_cols = _cols(conn, CD)
        has_cd = _has_table(conn, CD) and "date" in cd_cols and place_col in cd_cols
        has_daily_km = False
        if level == "hour" or not has_cd:
            # 只有 hour 层级（需要小时）或预聚合表不可用时才扫点表
            if _has_table(conn, FOOTPRINT_DAILY) and "date" in daily_cols:
                dsql = f"SELECT date, distance_m FROM {FOOTPRINT_DAILY}"
                dwhere = []
                dargs: list = []
                if year:
                    dwhere.append("substr(date,1,4)=?"); dargs.append(str(year))
                if month:
                    dwhere.append("substr(date,1,7)=?"); dargs.append(str(month))
                if date:
                    dwhere.append("date=?"); dargs.append(str(date))
                if start:
                    dwhere.append("substr(CAST(date AS TEXT),1,10)>=?"); dargs.append(str(start))
                if end:
                    dwhere.append("substr(CAST(date AS TEXT),1,10)<=?"); dargs.append(str(end))
                if user and "user" in daily_cols:
                    dwhere.append("user=?"); dargs.append(user)
                if dwhere:
                    dsql += " WHERE " + " AND ".join(dwhere)
                for r in conn.execute(dsql, dargs):
                    if level == "hour":
                        continue
                    if _num(r["distance_m"]) > 0:
                        has_daily_km = True
                    b = bucket(str(r["date"] or "")[:10])
                    b["footprint"]["meters"] += _num(r["distance_m"])

            if "date" in fp_cols:
                select = _sel(fp_cols, "date", "datetime", "lon", "lat", "city", "district", "province")
                if "datetime" not in select:
                    select = (select + ", datetime" if select else "datetime")
                rows = conn.execute(
                    f"SELECT {select} FROM {TABLE_FOOTPRINT_POINTS} WHERE {where_fp} ORDER BY date, datetime",
                    list(range_args),
                ).fetchall()
                prev = None
                for r in rows:
                    d = dict(r)
                    t = str(d.get("datetime") or "")
                    key = t[:keylen] if len(t) >= keylen else str(d.get("date") or "")[:keylen]
                    if not key and not all_mode:
                        continue
                    b = bucket(key)
                    b["footprint"]["points"] += 1
                    place = str(d.get(place_col) or "").strip() or "未知"
                    slot = place_slot(b, place)["footprint"]
                    slot["points"] += 1
                    if d.get("lon") is not None and d.get("lat") is not None:
                        if prev and prev[0] == str(d.get("date") or "")[:10]:
                            try:
                                seg = _haversine_m(float(prev[1]), float(prev[2]),
                                                   float(d["lon"]), float(d["lat"]))
                                if seg < 5000:
                                    if not has_daily_km or level == "hour":
                                        b["footprint"]["meters"] += seg
                                    place_slot(b, place)["footprint"]["meters"] += seg
                            except (TypeError, ValueError):
                                pass
                        prev = (str(d.get("date") or "")[:10], d["lon"], d["lat"])
        else:
            # 预聚合路径：年/月/日层级一次 GROUP BY 出桶与地点
            dwhere = []
            dargs: list = []
            if year:
                dwhere.append("substr(date,1,4)=?"); dargs.append(str(year))
            if month:
                dwhere.append("substr(date,1,7)=?"); dargs.append(str(month))
            if date:
                dwhere.append("date=?"); dargs.append(str(date))
            if start:
                dwhere.append("substr(CAST(date AS TEXT),1,10)>=?"); dargs.append(str(start))
            if end:
                dwhere.append("substr(CAST(date AS TEXT),1,10)<=?"); dargs.append(str(end))
            if user and "user" in cd_cols:
                dwhere.append("user=?"); dargs.append(user)
            sql = (f"SELECT date, point_count, distance_m, {place_col} AS pl, "
                   "distance_walk_m, distance_car_m, distance_subway_m, "
                   "distance_other_m, distance_gap_m "
                   f"FROM {CD}" + (" WHERE " + " AND ".join(dwhere) if dwhere else ""))
            for r in conn.execute(sql, dargs):
                d = dict(r)
                key = str(d.get("date") or "")[:keylen]
                if not key and not all_mode:
                    continue
                b = bucket(key)
                n = int(_num(d.get("point_count")))
                meters = _num(d.get("distance_m"))
                b["footprint"]["points"] += n
                b["footprint"]["meters"] += meters
                pname = str(d.get("pl") or "").strip() or "未知"
                ps = place_slot(b, pname)["footprint"]
                ps["points"] += n
                ps["meters"] += meters



        # ── 通讯：按桶 group by ──
        if comm and "time" in comm_cols:
            select = _sel(comm_cols, "time", "channel", "traffic_usage", "duration", place_col)
            cwhere = []
            cargs: list = []
            if year:
                cwhere.append(f"substr({_date_expr('time')},1,4)=?"); cargs.append(str(year))
            if month:
                cwhere.append(f"substr({_date_expr('time')},1,7)=?"); cargs.append(str(month))
            if date:
                cwhere.append(f"{_date_expr('time')}=?"); cargs.append(str(date))
            if start:
                cwhere.append(f"{_date_expr('time')}>=?"); cargs.append(str(start))
            if end:
                cwhere.append(f"{_date_expr('time')}<=?"); cargs.append(str(end))
            if hour:
                cwhere.append(f"substr(CAST(time AS TEXT),12,2)=?"); cargs.append(str(hour).zfill(2))
            sql = f"SELECT {select} FROM {comm}"
            if cwhere:
                sql += " WHERE " + " AND ".join(cwhere)
            for r in conn.execute(sql, cargs):
                d = dict(r)
                key = str(d.get("time") or "")[:keylen]
                if not key and not all_mode:
                    continue
                b = bucket(key)
                kind = _category_of_channel(d.get("channel"))
                c = b["comm"]
                traffic = _num(d.get("traffic_usage"))
                dur = int(_num(d.get("duration")))
                c["traffic_mb"] += traffic
                if kind == "sms":
                    c["sms_count"] += 1
                elif kind == "wechat":
                    c["wechat_count"] += 1
                elif kind == "call":
                    c["call_count"] += 1
                    c["call_duration_sec"] += dur
                # 地点聚合（通讯）
                cname = str(d.get(place_col) or "").strip() or "未知"
                cs = place_slot(b, cname)["comm"]
                cs["count"] += 1
                cs["traffic_mb"] += traffic
                if kind == "sms":
                    cs["sms_count"] += 1
                elif kind == "wechat":
                    cs["wechat_count"] += 1
                elif kind == "call":
                    cs["call_count"] += 1
                    cs["call_duration_sec"] += dur

        # ── 账单：按桶 group by ──
        if "bill_time" in bill_cols:
            bill_place_col = place_col if place_col in bill_cols else (
                "city" if "city" in bill_cols else "province"
            )
            select = _sel(bill_cols, "bill_time", "amount", "direction", bill_place_col)
            bwhere = []
            bargs: list = []
            if year:
                bwhere.append(f"substr({_date_expr('bill_time')},1,4)=?"); bargs.append(str(year))
            if month:
                bwhere.append(f"substr({_date_expr('bill_time')},1,7)=?"); bargs.append(str(month))
            if date:
                bwhere.append(f"{_date_expr('bill_time')}=?"); bargs.append(str(date))
            if start:
                bwhere.append(f"{_date_expr('bill_time')}>=?"); bargs.append(str(start))
            if end:
                bwhere.append(f"{_date_expr('bill_time')}<=?"); bargs.append(str(end))
            if hour:
                bwhere.append(f"substr(CAST(bill_time AS TEXT),12,2)=?"); bargs.append(str(hour).zfill(2))
            sql = f"SELECT {select} FROM {BILL_TABLE}"
            if bwhere:
                sql += " WHERE " + " AND ".join(bwhere)
            for r in conn.execute(sql, bargs):
                key = str(r["bill_time"] or "")[:keylen]
                if not key and not all_mode:
                    continue
                b = bucket(key)
                row_d = dict(r)
                amt = _num(row_d.get("amount"))
                direction = str(row_d.get("direction") or "")
                b["bill"]["amount"] += amt
                b["bill"]["count"] += 1
                if direction == "收入":
                    b["bill"]["income"] += amt
                elif direction == "支出":
                    b["bill"]["expense"] += amt
                else:
                    b["bill"]["none_amount"] += amt
                # 地点聚合（账单）
                bname = str(row_d.get(bill_place_col) or "").strip() or "未知"
                bslot = place_slot(b, bname)
                bslot["_bill_level"] = bill_place_col
                bs = bslot["bill"]
                bs["count"] += 1
                bs["amount"] += amt

        # ── 组装输出 ──
        out = []
        totals = {
            "footprint_km": 0.0, "comm_traffic_mb": 0.0, "sms_count": 0,
            "wechat_count": 0, "call_count": 0, "call_duration_sec": 0,
            "bill_amount": 0.0, "bill_count": 0
        }
        for key in sorted(buckets):
            b = buckets[key]
            km = round(b["footprint"]["meters"] / 1000, 3)
            c = b["comm"]
            places = []
            for name, slot in sorted(
                b["_places"].items(),
                key=lambda kv: -(kv[1]["footprint"]["points"]
                                 + kv[1]["comm"]["count"]
                                 + kv[1]["bill"]["count"])
            ):
                fp_s = slot["footprint"]
                cm_s = slot["comm"]
                bl_s = slot["bill"]
                places.append({
                    "name": name,
                    "bill_place_level": slot.get("_bill_level") or "",
                    "footprint": {
                        "points": fp_s["points"],
                        "km": round(fp_s["meters"] / 1000, 3)
                    },
                    "comm": {
                        "count": cm_s["count"],
                        "traffic_mb": round(cm_s["traffic_mb"], 3),
                        "sms_count": cm_s["sms_count"],
                        "wechat_count": cm_s["wechat_count"],
                        "call_count": cm_s["call_count"],
                        "call_duration_sec": cm_s["call_duration_sec"]
                    },
                    "bill": {
                        "count": bl_s["count"],
                        "amount": round(bl_s["amount"], 2)
                    }
                })
            out.append({
                "key": b["key"], "label": b["label"],
                "footprint": {"km": km, "points": b["footprint"]["points"]},
                "comm": {
                    "traffic_mb": round(c["traffic_mb"], 3),
                    "traffic_text": _fmt_traffic(c["traffic_mb"]),
                    "sms_count": c["sms_count"], "wechat_count": c["wechat_count"],
                    "call_count": c["call_count"],
                    "call_duration_sec": c["call_duration_sec"],
                    "call_duration_text": (
                        f"{c['call_duration_sec'] // 3600}h {c['call_duration_sec'] % 3600 // 60}m"
                        if c["call_duration_sec"] >= 3600
                        else f"{c['call_duration_sec'] // 60}m"
                    )
                },
                "bill": {
                    "amount": round(b["bill"]["amount"], 2),
                    "count": b["bill"]["count"],
                    "income": round(b["bill"]["income"], 2),
                    "expense": round(b["bill"]["expense"], 2),
                    "none_amount": round(b["bill"]["none_amount"], 2)
                },
                "places": places
            })
            totals["footprint_km"] += km
            totals["comm_traffic_mb"] += c["traffic_mb"]
            totals["sms_count"] += c["sms_count"]
            totals["wechat_count"] += c["wechat_count"]
            totals["call_count"] += c["call_count"]
            totals["call_duration_sec"] += c["call_duration_sec"]
            totals["bill_amount"] += b["bill"]["amount"]
            totals["bill_count"] += b["bill"]["count"]

        totals["footprint_km"] = round(totals["footprint_km"], 3)
        totals["comm_traffic_mb"] = round(totals["comm_traffic_mb"], 3)
        totals["comm_traffic_text"] = _fmt_traffic(totals["comm_traffic_mb"])
        totals["bill_amount"] = round(totals["bill_amount"], 2)

        return {
            "success": True,
            "level": level,
            "scope": {"year": str(year), "month": str(month), "date": str(date),
                      "hour": str(hour), "start": str(start), "end": str(end)},
            "user": user or "all",
            "place_field": place_col,
            "buckets": out,
            "totals": totals
        }
    finally:
        conn.close()


# ============================================================
#  ③ 接口：哪些年/月/日有数据（足迹、通讯、账单）+ 合计
# ============================================================

def mix_periods(db_path: str, level: str, user: str = "",
                start: str = "", end: str = "", comm_table: str = "") -> dict:
    """查询哪些年/月/日有数据，并给出各自合计。

    level = year | month | day
    start / end 为 YYYY-MM-DD（可选，闭区间；用于自定义时间段筛选）

    返回 items:[{key,label,
                 has:{footprint,comm,bill},        // 三类是否各有数据
                 footprint_km, footprint_points,
                 comm_count, comm_traffic_mb,
                 bill_count, bill_amount}],
           totals:{...}
    """
    if level not in ("year", "month", "day"):
        return {"success": False, "error": "level 只能是 year/month/day"}
    conn = _conn(db_path)
    try:
        fp_cols = _cols(conn, TABLE_FOOTPRINT_POINTS)
        daily_cols = _cols(conn, FOOTPRINT_DAILY)
        comm = _resolve_comm_table(conn, comm_table)
        comm_cols = _cols(conn, comm) if comm else set()
        bill_cols = _cols(conn, BILL_TABLE)

        keylen = {"year": 4, "month": 7, "day": 10}[level]
        items: dict[str, dict] = {}

        def slot(key: str) -> dict:
            key = str(key or "")[:keylen]
            if not key:
                key = ""
            if key not in items:
                label = {
                    "year": lambda k: f"{k} 年",
                    "month": lambda k: f"{k[:4]}-{k[4:6]}",
                    "day": lambda k: k
                }[level](key)
                items[key] = {
                    "key": key, "label": label,
                    "has": {"footprint": False, "comm": False, "bill": False},
                    "footprint_km": 0.0, "footprint_points": 0,
                    "comm_count": 0, "comm_traffic_mb": 0.0,
                    "bill_count": 0, "bill_amount": 0.0
                }
            return items[key]

        def range_clause(col: str, params: list) -> str:
            parts = []
            if start:
                parts.append(f"substr(CAST({col} AS TEXT),1,10) >= ?")
                params.append(str(start))
            if end:
                parts.append(f"substr(CAST({col} AS TEXT),1,10) <= ?")
                params.append(str(end))
            return " AND ".join(parts)

        # 足迹：日表里程 + 点表点数 + city_daily 兜底（避免仅物化表有数据的年份漏掉）
        seen_fp_days: set[str] = set()
        if _has_table(conn, FOOTPRINT_DAILY):
            args: list = []
            where = range_clause("date", args)
            if user and "user" in daily_cols:
                where += (" AND " if where else "") + "user = ?"
                args.append(user)
            sql = f"SELECT date, distance_m FROM {FOOTPRINT_DAILY}"
            if where:
                sql += " WHERE " + where
            for r in conn.execute(sql, args):
                day = _day_str(r["date"])
                s = slot(day)
                if s["key"]:
                    seen_fp_days.add(day)
                    s["has"]["footprint"] = True
                    s["footprint_km"] += _num(r["distance_m"]) / 1000

        if "date" in fp_cols:
            args = []
            p_date_expr = ("COALESCE(NULLIF(date,''), substr(datetime,1,10))"
                           if "datetime" in fp_cols else "date")
            where = range_clause(p_date_expr, args)
            if user and "user" in fp_cols:
                where += (" AND " if where else "") + "user = ?"
                args.append(user)
            sql = f"SELECT {p_date_expr} AS d FROM {TABLE_FOOTPRINT_POINTS}"
            if where:
                sql += " WHERE " + where
            for r in conn.execute(sql, args):
                day = _day_str(r["d"])
                s = slot(day)
                if s["key"]:
                    seen_fp_days.add(day)
                    s["has"]["footprint"] = True
                    s["footprint_points"] += 1

        # city_daily 兜底：仅统计日表/点表没有覆盖到的日期，避免重复累加
        CD = "footprint_city_daily"
        if _has_table(conn, CD):
            cd_cols = _cols(conn, CD)
            if "date" in cd_cols and "distance_m" in cd_cols:
                args = []
                where = range_clause("date", args)
                if user and "user" in cd_cols:
                    where += (" AND " if where else "") + "user = ?"
                    args.append(user)
                csel = _sel(cd_cols, "date", "point_count", "distance_m")
                sql = f"SELECT {csel} FROM {CD}"
                if where:
                    sql += " WHERE " + where
                for r in conn.execute(sql, args):
                    d = dict(r)
                    day = _day_str(d.get("date"))
                    if not day or day in seen_fp_days:
                        continue
                    s = slot(day)
                    if s["key"]:
                        seen_fp_days.add(day)
                        s["has"]["footprint"] = True
                        s["footprint_km"] += _num(d.get("distance_m")) / 1000
                        s["footprint_points"] += int(_num(d.get("point_count")))

        # 通讯
        if comm and "time" in comm_cols:
            args = []
            c_time_expr = ("COALESCE(NULLIF(time,''), datetime)"
                           if "datetime" in comm_cols else "time")
            where = range_clause(c_time_expr, args)
            sql = f"SELECT {_date_expr(c_time_expr)} AS d, traffic_usage FROM {comm}"
            if where:
                sql += " WHERE " + where
            for r in conn.execute(sql, args):
                s = slot(_day_str(r["d"]))
                if s["key"]:
                    s["has"]["comm"] = True
                    s["comm_count"] += 1
                    s["comm_traffic_mb"] += _num(r["traffic_usage"])

        # 账单
        if "bill_time" in bill_cols:
            args = []
            where = range_clause("bill_time", args)
            sql = f"SELECT {_date_expr('bill_time')} AS d, amount FROM {BILL_TABLE}"
            if where:
                sql += " WHERE " + where
            for r in conn.execute(sql, args):
                s = slot(_day_str(r["d"]))
                if s["key"]:
                    s["has"]["bill"] = True
                    s["bill_count"] += 1
                    s["bill_amount"] += _num(r["amount"])

        out = []
        totals = {
            "footprint_km": 0.0, "footprint_points": 0, "comm_count": 0,
            "comm_traffic_mb": 0.0, "bill_count": 0, "bill_amount": 0.0,
            "days_with_footprint": 0, "days_with_comm": 0, "days_with_bill": 0
        }
        for key in sorted(items):
            s = items[key]
            if not key:
                continue
            s["footprint_km"] = round(s["footprint_km"], 3)
            s["comm_traffic_mb"] = round(s["comm_traffic_mb"], 3)
            s["bill_amount"] = round(s["bill_amount"], 2)
            out.append(s)
            totals["footprint_km"] += s["footprint_km"]
            totals["footprint_points"] += s["footprint_points"]
            totals["comm_count"] += s["comm_count"]
            totals["comm_traffic_mb"] += s["comm_traffic_mb"]
            totals["bill_count"] += s["bill_count"]
            totals["bill_amount"] += s["bill_amount"]
            if s["has"]["footprint"]:
                totals["days_with_footprint"] += 1
            if s["has"]["comm"]:
                totals["days_with_comm"] += 1
            if s["has"]["bill"]:
                totals["days_with_bill"] += 1
        for k in ("footprint_km", "comm_traffic_mb", "bill_amount"):
            totals[k] = round(totals[k], 3 if k != "bill_amount" else 2)
        totals["comm_traffic_text"] = _fmt_traffic(totals["comm_traffic_mb"])

        return {
            "success": True,
            "level": level,
            "start": str(start), "end": str(end),
            "user": user or "all",
            "items": out,
            "totals": totals
        }
    finally:
        conn.close()


# ============================================================
#  HTTP 视图
# ============================================================

class MixOverviewView(_BaseDBView):
    """概览：足迹+通讯+账单+分时序列+交通，一次给全（全部/日/月/年四种粒度）。"""

    url = "/api/ha_data_store/mix/overview"

    perm_group = "api_data"
    name = "api:ha_data_store:mix_overview"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        q = request.query
        data = await self._exec_in_executor(
            hass, mix_overview, self._db_path,
            str(q.get("date") or "").strip(),
            str(q.get("user") or "").strip(),
            str(q.get("comm_table") or "").strip(),
            str(q.get("level") or "day").strip().lower(),
            str(q.get("year") or "").strip(),
            str(q.get("month") or "").strip(),
            str(q.get("start") or "").strip(),
            str(q.get("end") or "").strip(),
        )
        if isinstance(data, dict) and not data.get("success"):
            return _err(data.get("error") or "查询失败", 400)
        return self.json(data)


class MixDrillView(_BaseDBView):
    """全部/年/月/日/时下钻：各类合计 + 地点（level=all 为全部数据，可按 user 指定人员）。"""

    url = "/api/ha_data_store/mix/drill"

    perm_group = "api_data"
    name = "api:ha_data_store:mix_drill"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        q = request.query
        level = str(q.get("level") or "day").strip().lower()
        data = await self._exec_in_executor(
            hass, mix_drill, self._db_path, level,
            str(q.get("year") or "").strip(),
            str(q.get("month") or "").strip(),
            str(q.get("date") or "").strip(),
            str(q.get("hour") or "").strip(),
            str(q.get("user") or "").strip(),
            str(q.get("comm_table") or "").strip(),
            str(q.get("start") or "").strip(),
            str(q.get("end") or "").strip(),
        )
        if isinstance(data, dict) and not data.get("success"):
            return _err(data.get("error") or "查询失败", 400)
        return self.json(data)


class MixPeriodsView(_BaseDBView):
    """哪些年/月/日有数据 + 合计。"""

    url = "/api/ha_data_store/mix/periods"

    perm_group = "api_data"
    name = "api:ha_data_store:mix_periods"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        q = request.query
        data = await self._exec_in_executor(
            hass, mix_periods, self._db_path,
            str(q.get("level") or "day").strip().lower(),
            str(q.get("user") or "").strip(),
            str(q.get("start") or "").strip(),
            str(q.get("end") or "").strip(),
            str(q.get("comm_table") or "").strip(),
        )
        if isinstance(data, dict) and not data.get("success"):
            return _err(data.get("error") or "查询失败", 400)
        return self.json(data)


# ============================================================
#  ④ 城市汇总接口：按省/市/县汇总三类，可筛选指定城市
# ============================================================

def mix_city(db_path: str, level: str = "city", city: str = "",
             date: str = "", start: str = "", end: str = "",
             user: str = "", comm_table: str = "", sub_level: str = "") -> dict:
    """按省/市/县**三级逐级汇总**足迹、通讯、账单三类数据。

    参数：
      level     = province | city | district（树的根层级）
      sub_level = 可选下级汇总层：level=province 可选 city / district；
                  level=city 可选 district；level=district 无下级。
                  留空 = 只输出根层（每级都是该行政区全量合计）
      city      = 指定城市名（模糊包含匹配省/市/县任一字段，空=全部）
      date      = 单日；start/end = 日期区间（闭区间）
      user      = 用户

    口径：每条记录按其**最细可用行政区**落到叶子，再逐级上卷到省/市/县；
    因此父级数值恒等于其所有下级之和，且不重复计数。
    数据粒度不齐时（如足迹、账单无县级）自动落在「市」这一级，不会造出「未知」县。

    返回 items:[{name, footprint, comm, bill, children?:[...]}], totals:{...}
    """
    if level not in ("province", "city", "district"):
        return {"success": False, "error": "level 只能是 province/city/district"}
    # 合法下级层：省→市/县，市→县，县→无
    SUB_LEVELS = {"province": ("city", "district"), "city": ("district",), "district": ()}
    sub_level = str(sub_level or "").strip().lower()
    if sub_level and sub_level not in SUB_LEVELS[level]:
        allowed = "、".join(SUB_LEVELS[level]) or "无"
        return {"success": False,
                "error": f"level={level} 时 sub_level 只能是 {allowed}（或留空）"}
    ORDER = ("province", "city", "district")
    li = ORDER.index(level)
    si = ORDER.index(sub_level) if sub_level else li

    conn = _conn(db_path)
    try:
        fp_cols = _cols(conn, TABLE_FOOTPRINT_POINTS)
        daily_cols = _cols(conn, FOOTPRINT_DAILY)
        comm = _resolve_comm_table(conn, comm_table)
        comm_cols = _cols(conn, comm) if comm else set()
        bill_cols = _cols(conn, BILL_TABLE)

        def range_sql(col: str, params: list) -> str:
            parts = []
            if date:
                parts.append(f"substr(CAST({col} AS TEXT),1,10) = ?")
                params.append(str(date))
            else:
                if start:
                    parts.append(f"substr(CAST({col} AS TEXT),1,10) >= ?")
                    params.append(str(start))
                if end:
                    parts.append(f"substr(CAST({col} AS TEXT),1,10) <= ?")
                    params.append(str(end))
            return " AND ".join(parts)

        needle = str(city).strip() if city else ""

        def match_city(*values) -> bool:
            if not needle:
                return True
            return any(needle in str(v or "") for v in values)

        def blank_v() -> dict:
            return {
                "footprint": {"points": 0, "meters": 0.0},
                "comm": {"count": 0, "traffic_mb": 0.0, "sms_count": 0,
                         "wechat_count": 0, "call_count": 0, "call_duration_sec": 0},
                "bill": {"count": 0, "amount": 0.0, "expense": 0.0, "income": 0.0}
            }

        # 三级各自按完整路径聚合：同一批记录分别累加到省/市/县 → 父级恒等于下级之和
        agg = {k: {} for k in ORDER}

        def bucket(kind: str, key: tuple) -> dict:
            d = agg[kind]
            if key not in d:
                d[key] = blank_v()
            return d[key]

        # 参与汇总数据的实际日期边界（没输入 start/end 时回填到 scope）
        date_bounds = {"min": "", "max": ""}

        def track_date(dt) -> None:
            s = str(dt or "")[:10]
            if not s:
                return
            if not date_bounds["min"] or s < date_bounds["min"]:
                date_bounds["min"] = s
            if not date_bounds["max"] or s > date_bounds["max"]:
                date_bounds["max"] = s

        def add_row(p: str, c: str, d: str, apply, dt="") -> None:
            """把一条记录按省/市/县路径上卷（city 筛选在入口做，三类口径一致）。"""
            p = str(p or "").strip() or "未知"
            c = str(c or "").strip()
            d = str(d or "").strip()
            if not match_city(p, c, d):
                return
            track_date(dt)
            apply(bucket("province", (p,)))
            if c:
                apply(bucket("city", (p, c)))
            if d and c:
                apply(bucket("district", (p, c, d)))

        # ── 足迹：直接用预聚合 footprint_city_daily（不扫点表） ──
        CD = "footprint_city_daily"
        cd_cols = _cols(conn, CD)
        if _has_table(conn, CD) and "date" in cd_cols:
            args: list = []
            where = range_sql("date", args)
            if user and "user" in cd_cols:
                where += (" AND " if where else "") + "user = ?"
                args.append(user)
            if needle:
                have = [c for c in ("province", "city", "district") if c in cd_cols]
                if have:
                    where += (" AND " if where else "") + "(" + " OR ".join(
                        f"{c} LIKE ?" for c in have) + ")"
                    args.extend([f"%{needle}%"] * len(have))
            sel = _sel(cd_cols, "date", "point_count", "distance_m",
                       "province", "city", "district")
            if sel:
                for r in conn.execute(
                    f"SELECT {sel} FROM {CD}" + (" WHERE " + where if where else ""), args,
                ):
                    d = dict(r)
                    pts = int(_num(d.get("point_count")))
                    meters = _num(d.get("distance_m"))
                    def _add(s, pts=pts, meters=meters):
                        s["footprint"]["points"] += pts
                        s["footprint"]["meters"] += meters
                    add_row(d.get("province"), d.get("city"), d.get("district"), _add, d.get("date"))

        # ── 通讯 ──
        if comm and "time" in comm_cols:
            args = []
            where = range_sql("time", args)
            if needle:
                have = [c for c in ("province", "city", "district") if c in comm_cols]
                if have:
                    where += (" AND " if where else "") + "(" + " OR ".join(
                        f"{c} LIKE ?" for c in have) + ")"
                    args.extend([f"%{needle}%"] * len(have))
            select_cols = _sel(comm_cols, "time", "channel", "traffic_usage", "duration",
                               "province", "city", "district")
            if select_cols:
                for r in conn.execute(
                    f"SELECT {select_cols} FROM {comm}" + (" WHERE " + where if where else ""),
                    args,
                ):
                    d = dict(r)
                    kind = _category_of_channel(d.get("channel"))
                    traffic = _num(d.get("traffic_usage"))
                    dur = int(_num(d.get("duration")))
                    def _add(s, kind=kind, traffic=traffic, dur=dur):
                        c = s["comm"]
                        c["count"] += 1
                        c["traffic_mb"] += traffic
                        if kind == "sms":
                            c["sms_count"] += 1
                        elif kind == "wechat":
                            c["wechat_count"] += 1
                        elif kind == "call":
                            c["call_count"] += 1
                            c["call_duration_sec"] += dur
                    add_row(d.get("province"), d.get("city"), d.get("district"), _add, d.get("time"))

        # ── 账单（县级列名 location，无 location 的记录自然落在「市」级） ──
        if "bill_time" in bill_cols:
            args = []
            where = range_sql("bill_time", args)
            # 账单县级列名为 location（不是 district）
            have = [c for c in ("province", "city", "location") if c in bill_cols]
            if needle and have:
                where += (" AND " if where else "") + "(" + " OR ".join(
                    f"{c} LIKE ?" for c in have) + ")"
                args.extend([f"%{needle}%"] * len(have))
            select_cols = _sel(bill_cols, "bill_time", "amount", "direction",
                               "province", "city", "location")
            if select_cols:
                for r in conn.execute(
                    f"SELECT {select_cols} FROM {BILL_TABLE}"
                    + (" WHERE " + where if where else ""),
                    args,
                ):
                    d = dict(r)
                    amt = _num(d.get("amount"))
                    direction = str(d.get("direction") or "")
                    def _add(s, amt=amt, direction=direction):
                        b = s["bill"]
                        b["count"] += 1
                        b["amount"] += amt
                        if direction == "收入":
                            b["income"] += amt
                        elif direction == "支出" or amt > 0:
                            b["expense"] += amt
                    add_row(d.get("province"), d.get("city"), d.get("location"),
                            _add, d.get("bill_time"))

        # ── 把 value 渲染成输出结构 ──
        def render_node(kind: str, key: tuple, v: dict,
                        children: list | None = None) -> dict:
            """每个节点自描述：level + 完整三级路径 + name（展示名）+ 三类汇总。"""
            p = key[0] if len(key) > 0 else ""
            c = key[1] if len(key) > 1 else ""
            d = key[2] if len(key) > 2 else ""
            name = {"province": p, "city": c, "district": d}[kind]
            fp = v["footprint"]
            cm = v["comm"]
            bl = v["bill"]
            node = {
                "level": kind,
                "province": p,
                "city": c,
                "district": d,
                "name": name,
                "footprint": {"points": fp["points"], "km": round(fp["meters"] / 1000, 3)},
                "comm": {
                    "count": cm["count"],
                    "traffic_mb": round(cm["traffic_mb"], 3),
                    "traffic_text": _fmt_traffic(cm["traffic_mb"]),
                    "sms_count": cm["sms_count"], "wechat_count": cm["wechat_count"],
                    "call_count": cm["call_count"],
                    "call_duration_sec": cm["call_duration_sec"]
                },
                "bill": {
                    "count": bl["count"], "amount": round(bl["amount"], 2),
                    "expense": round(bl["expense"], 2), "income": round(bl["income"], 2)
                },
            }
            if children is not None:
                node["children"] = children
            return node

        def build_sub(parent_key: tuple, cur_idx: int) -> list | None:
            """为 parent_key 生成下一级（到 si 为止）的子节点列表；到底返回 None。"""
            if cur_idx > si:
                return None
            kind = ORDER[cur_idx]
            out_children = []
            for key, v in sorted(agg[kind].items()):
                if key[:cur_idx] != parent_key:
                    continue
                out_children.append(
                    render_node(kind, key, v, build_sub(key, cur_idx + 1)))
            return out_children

        out = []
        totals = blank_v()
        for key, v in sorted(agg[level].items()):
            # 只有指定了下级汇总层时才挂 children（不汇总下级时不输出该字段）
            out.append(render_node(level, key, v,
                                   build_sub(key, li + 1) if si > li else None))
            for dst, src in (("footprint", "footprint"), ("comm", "comm"), ("bill", "bill")):
                for field in totals[dst]:
                    totals[dst][field] += v[src][field]

        t = {
            "footprint_km": round(totals["footprint"]["meters"] / 1000, 3),
            "footprint_points": totals["footprint"]["points"],
            "comm_count": totals["comm"]["count"],
            "comm_traffic_mb": round(totals["comm"]["traffic_mb"], 3),
            "bill_count": totals["bill"]["count"],
            "bill_amount": round(totals["bill"]["amount"], 2),
        }
        t["comm_traffic_text"] = _fmt_traffic(totals["comm"]["traffic_mb"])

        return {
            "success": True,
            "level": level,
            "sub_level": sub_level,
            "group_level": sub_level or level,
            "city_filter": str(city),
            "scope": {"date": str(date),
                   "start": str(start) or str(date) or date_bounds["min"],
                   "end": str(end) or str(date) or date_bounds["max"]},
            "user": user or "all",
            "items": out,
            "totals": t
        }
    finally:
        conn.close()


class MixCityView(_BaseDBView):
    """按省/市/县汇总三类数据，可筛选指定城市。"""

    url = "/api/ha_data_store/mix/city"

    perm_group = "api_data"
    name = "api:ha_data_store:mix_city"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        q = request.query
        data = await self._exec_in_executor(
            hass, mix_city, self._db_path,
            str(q.get("level") or "city").strip().lower(),
            str(q.get("city") or "").strip(),
            str(q.get("date") or "").strip(),
            str(q.get("start") or "").strip(),
            str(q.get("end") or "").strip(),
            str(q.get("user") or "").strip(),
            str(q.get("comm_table") or "").strip(),
            str(q.get("sub_level") or "").strip(),
        )
        if isinstance(data, dict) and not data.get("success"):
            return _err(data.get("error") or "查询失败", 400)
        return self.json(data)


class MixRebuildView(_BaseDBView):
    """手动回填通讯/账单日汇总表（POST，支持 start/end 或 days）。"""

    url = "/api/ha_data_store/mix/rebuild"

    perm_group = "db_edit"
    name = "api:ha_data_store:mix_rebuild"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_manage_or_api(request)):
            return resp
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        q = request.query
        source = str(body.get("source") or q.get("source") or "all").strip().lower()
        start = str(body.get("start") or q.get("start") or "").strip()
        end = str(body.get("end") or q.get("end") or "").strip()
        days_raw = body.get("days") or q.get("days") or ""
        days = [str(x).strip()[:10] for x in (
            days_raw.split(",") if isinstance(days_raw, str) else (days_raw or [])
        ) if str(x).strip()]

        from ..daily_agg.daily_agg import rebuild_all, refresh_comm_days, refresh_bill_days

        def _run():
            if days:
                out = {"success": True, "days": days}
                if source in ("all", "comm"):
                    out["comm"] = refresh_comm_days(self._db_path, days)
                if source in ("all", "bill"):
                    out["bill"] = refresh_bill_days(self._db_path, days)
                return out
            return rebuild_all(self._db_path, source, start, end)

        data = await self._exec_in_executor(hass, _run)
        _lg = _log_local()
        if _lg:
            _lg.info("[mix] POST 重建日汇总 source=%s start=%s end=%s days=%d",
                     source, start or "-", end or "-", len(days))
        return self.json(data)


def register_api_views(hass: HomeAssistant, db_path: str) -> None:
    """注册综合查询 API View。由 __init__._register_api_views 调用。"""
    for cls in (MixOverviewView, MixDrillView, MixPeriodsView, MixCityView, MixRebuildView):
        hass.http.register_view(cls(db_path))
    _LOGGER.info("[mix] API 已注册：/api/ha_data_store/mix/{overview,drill,periods,city,rebuild}")
