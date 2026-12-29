"""通讯 / 账单 按日 × 省 × 市 × 县 预聚合表。

【为什么】
通讯 `attr_comm_records` 有 12 万行、账单 `personal_bills` 有 2.5 万行；
年粒度概览要扫 2.2 万行通讯，是「约 1 秒」的主要来源。
物化成按日的省市县汇总后，年粒度只读几百行 → 毫秒级。

【表】
  footprint_comm_daily(date, province, city, district,
      call_out_count, call_out_duration_sec,
      call_in_count, call_in_duration_sec,
      call_transfer_count, call_transfer_duration_sec,
      sms_send_count, sms_recv_count, wechat_count, traffic_mb)
  footprint_bill_daily(date, province, city, district,
      expense, income, none_amount, other_amount)

【口径】
  · 通讯靠 channel × msg_type 分类（真实库取值）：
      语音·呼叫 → call_out_*；语音·接听 → call_in_*；语音·呼转 → call_transfer_*
      短信·发送 → sms_send_count；短信·接收 → sms_recv_count
      微信·发送/接收 → wechat_count；流量 → traffic_mb（traffic_usage，MB）
      其它 channel（如论坛留言）→ 计入 wechat_count 之外的独立 other_count
  · 账单靠 direction：支出 → expense；收入 → income；
      不计收支 → none_amount；其他 → other_amount
  · 县级口径：通讯源表 `attr_comm_records` 用 `district`；
      账单源表 `personal_bills` 用 `location`（写入两张日表的 `district` 列）
  · 地点缺省（未回填省市县）→ 空串，不丢数据，汇总总量仍然准确。
  · 两表均无 user 列（源表没有）。

【增量】
  refresh_comm_days(db_path, days) / refresh_bill_days(db_path, days)
  只 DELETE + 重算传入的日期；写入侧挂了钩子，写哪些日只刷哪些日。
"""

from __future__ import annotations

import logging
import sqlite3
import time
from typing import Any, Iterable

from ..footprint.footprint_dwell import BILL_TABLE, _columns, _has_table, _num
from ...const import COMM_AUTO_DAILY_REFRESH_KEY, BILL_AUTO_DAILY_REFRESH_KEY
from ...core.utils.db_util import open_db
from ...core.utils.logger import get_logger as _log_local


def _read_bool_setting(db_path: str, key: str, default: bool = True) -> bool:
    try:
        from ..settings.app_settings import get_value
        raw = str(get_value(db_path, key, "")).strip()
        if raw == "":
            return default
        return raw.lower() not in ("0", "false", "no", "off")
    except Exception:  # noqa: BLE001
        return default


def _write_bool_setting(db_path: str, key: str, enabled: bool) -> bool:
    from ..settings.app_settings import set_value
    val = bool(enabled)
    set_value(db_path, key, "1" if val else "0")
    return val


def get_comm_auto_refresh(db_path: str) -> bool:
    """通讯写入/上报后是否自动刷新 footprint_comm_daily（默认开）。"""
    return _read_bool_setting(db_path, COMM_AUTO_DAILY_REFRESH_KEY, True)


def set_comm_auto_refresh(db_path: str, enabled: bool) -> bool:
    return _write_bool_setting(db_path, COMM_AUTO_DAILY_REFRESH_KEY, enabled)


def get_bill_auto_refresh(db_path: str) -> bool:
    """账单写入/更新后是否自动刷新 footprint_bill_daily（默认开）。"""
    return _read_bool_setting(db_path, BILL_AUTO_DAILY_REFRESH_KEY, True)


def set_bill_auto_refresh(db_path: str, enabled: bool) -> bool:
    return _write_bool_setting(db_path, BILL_AUTO_DAILY_REFRESH_KEY, enabled)


def _resolve_comm_table(conn: sqlite3.Connection, requested: str = "") -> str:
    """与 footprint.py 同口径：优先指定，否则找 attr_type_defs.mode=comm 且表已存在的。"""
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
    if _has_table(conn, "attr_comm_records"):
        return "attr_comm_records"
    return ""

_LOGGER = logging.getLogger(__name__)


def _write_log(level: str, msg: str, *args) -> None:
    """写集成本地日志（日志查看页可见）；无 logger 时静默。"""
    try:
        lg = _log_local()
        if lg is not None:
            getattr(lg, level)(msg, *args)
    except Exception:  # noqa: BLE001
        pass

CDAY_COMM = "footprint_comm_daily"
CDAY_BILL = "footprint_bill_daily"

_COMM_ALL_COLS = (
    "date", "province", "city", "district",
    "call_out_count", "call_out_duration_sec",
    "call_in_count", "call_in_duration_sec",
    "call_transfer_count", "call_transfer_duration_sec",
    "sms_send_count", "sms_recv_count", "wechat_count",
    "other_count", "traffic_count", "traffic_mb",
)
_BILL_ALL_COLS = (
    "date", "province", "city", "district",
    "count", "expense", "income", "none_amount", "other_amount",
)


def _conn(db_path: str) -> sqlite3.Connection:
    c = open_db(db_path, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def _sel(cols: set[str], *names: str) -> str:
    return ", ".join(n for n in names if n in cols)


def ensure_daily_tables(conn: sqlite3.Connection) -> None:
    """建两张日汇总表（幂等；迁移时兼容老结构缺列）。"""
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {CDAY_COMM} (
            date   TEXT NOT NULL,
            province TEXT NOT NULL DEFAULT '',
            city     TEXT NOT NULL DEFAULT '',
            district TEXT NOT NULL DEFAULT '',
            call_out_count   INTEGER NOT NULL DEFAULT 0,
            call_out_duration_sec INTEGER NOT NULL DEFAULT 0,
            call_in_count    INTEGER NOT NULL DEFAULT 0,
            call_in_duration_sec  INTEGER NOT NULL DEFAULT 0,
            call_transfer_count   INTEGER NOT NULL DEFAULT 0,
            call_transfer_duration_sec INTEGER NOT NULL DEFAULT 0,
            sms_send_count   INTEGER NOT NULL DEFAULT 0,
            sms_recv_count   INTEGER NOT NULL DEFAULT 0,
            wechat_count     INTEGER NOT NULL DEFAULT 0,
            other_count      INTEGER NOT NULL DEFAULT 0,
            traffic_count    INTEGER NOT NULL DEFAULT 0,
            traffic_mb       REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (date, province, city, district)
        )
        """
    )
    conn.execute(f"CREATE INDEX IF NOT EXISTS ix_fcdate ON {CDAY_COMM} (date)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS ix_fccity ON {CDAY_COMM} (city)")
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {CDAY_BILL} (
            date   TEXT NOT NULL,
            province TEXT NOT NULL DEFAULT '',
            city     TEXT NOT NULL DEFAULT '',
            district TEXT NOT NULL DEFAULT '',
            count     INTEGER NOT NULL DEFAULT 0,
            expense   REAL NOT NULL DEFAULT 0,
            income    REAL NOT NULL DEFAULT 0,
            none_amount REAL NOT NULL DEFAULT 0,
            other_amount REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (date, province, city, district)
        )
        """
    )
    conn.execute(f"CREATE INDEX IF NOT EXISTS ix_fbdate ON {CDAY_BILL} (date)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS ix_fbcity ON {CDAY_BILL} (city)")
    # 幂等补列（后续扩展字段时不用重建表）
    _ensure_cols(conn, CDAY_COMM, _COMM_ALL_COLS)
    _ensure_cols(conn, CDAY_BILL, _BILL_ALL_COLS)


def _ensure_cols(conn: sqlite3.Connection, table: str, cols: Iterable[str]) -> None:
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    for c in cols:
        if c in have:
            continue
        is_int = any(k in c for k in ("count", "duration"))
        typ = "INTEGER NOT NULL DEFAULT 0" if is_int else (
            "REAL NOT NULL DEFAULT 0" if c.endswith("_mb") or c.endswith("_amount")
            or c in ("expense", "income") else "TEXT NOT NULL DEFAULT ''"
        )
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {c} {typ}")
        except sqlite3.Error as exc:
            _LOGGER.debug("[daily_agg] 补列失败 %s.%s: %s", table, c, exc)


def _chunks(items: list[str], size: int = 400):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _date_expr(col: str) -> str:
    return f"substr(CAST({col} AS TEXT), 1, 10)"


def refresh_comm_days(db_path: str, days: Iterable[str],
                      comm_table: str = "") -> dict:
    """只重算传入日期的通讯日汇总。"""
    days = sorted({str(d or "").strip()[:10] for d in days if str(d or "").strip()})
    if not days:
        return {"days": 0, "rows": 0}
    started = time.monotonic()
    conn = _conn(db_path)
    try:
        ensure_daily_tables(conn)
        comm = _resolve_comm_table(conn, comm_table)
        if not comm or not _has_table(conn, comm):
            _write_log("warning", "[daily_agg] 通讯日表重算跳过：通讯表不存在 table=%s",
                       comm or comm_table or "-")
            return {"days": 0, "rows": 0, "error": "通讯表不存在"}
        cols = _columns(conn, comm)
        if "time" not in cols:
            _write_log("warning", "[daily_agg] 通讯日表重算跳过：通讯表缺 time 列 table=%s", comm)
            return {"days": 0, "rows": 0, "error": "通讯表缺 time 列"}
        sel = _sel(cols, "time", "channel", "msg_type", "duration",
                   "traffic_usage", "province", "city", "district")
        rows = 0
        for chunk in _chunks(days):
            conn.execute(
                f"DELETE FROM {CDAY_COMM} WHERE date IN ({','.join('?' * len(chunk))})",
                chunk,
            )
            aggs: dict[tuple[str, str, str, str], dict[str, Any]] = {}
            ph = ",".join("?" * len(chunk))
            for r in conn.execute(f"SELECT {sel} FROM {comm} WHERE {_date_expr('time')} IN ({ph})", chunk):
                d = dict(r)
                day = str(d.get("time") or "")[:10]
                if not day:
                    continue
                key = (
                    day,
                    str(d.get("province") or "").strip(),
                    str(d.get("city") or "").strip(),
                    str(d.get("district") or "").strip(),
                )
                slot = aggs.setdefault(key, {
                    "call_out_count": 0, "call_out_duration_sec": 0,
                    "call_in_count": 0, "call_in_duration_sec": 0,
                    "call_transfer_count": 0, "call_transfer_duration_sec": 0,
                    "sms_send_count": 0, "sms_recv_count": 0,
                    "wechat_count": 0, "other_count": 0,
                    "traffic_count": 0, "traffic_mb": 0.0,
                })
                ch = str(d.get("channel") or "").strip()
                mt = str(d.get("msg_type") or "").strip()
                dur = int(_num(d.get("duration")))
                traffic = float(_num(d.get("traffic_usage")))
                if ch == "流量":
                    slot["traffic_count"] += 1
                    slot["traffic_mb"] += traffic
                elif ch == "语音":
                    if mt == "呼叫":
                        slot["call_out_count"] += 1
                        slot["call_out_duration_sec"] += dur
                    elif mt == "接听":
                        slot["call_in_count"] += 1
                        slot["call_in_duration_sec"] += dur
                    elif mt == "呼转":
                        slot["call_transfer_count"] += 1
                        slot["call_transfer_duration_sec"] += dur
                    else:
                        slot["other_count"] += 1
                elif ch == "短信":
                    if mt == "发送":
                        slot["sms_send_count"] += 1
                    elif mt == "接收":
                        slot["sms_recv_count"] += 1
                    else:
                        slot["other_count"] += 1
                elif ch == "微信":
                    slot["wechat_count"] += 1
                else:
                    slot["other_count"] += 1
            if aggs:
                cols_sql = ", ".join(_COMM_ALL_COLS)
                ph_sql = ",".join("?" * len(_COMM_ALL_COLS))
                conn.executemany(
                    f"INSERT INTO {CDAY_COMM} ({cols_sql}) VALUES ({ph_sql})",
                    [key + tuple(round(v, 3) if isinstance(v, float) else v
                                 for v in slot.values())
                            for key, slot in sorted(aggs.items())],
                )
                rows += len(aggs)
            conn.commit()
        _write_log(
            "info",
            "[daily_agg] 通讯日表重算 days=%d rows=%d table=%s cost=%.2fs",
            len(days), rows, comm or "-", time.monotonic() - started,
        )
        return {"days": len(days), "rows": rows}
    except Exception as exc:  # noqa: BLE001
        _write_log("error", "[daily_agg] 通讯日表重算异常 table=%s: %s",
                   comm_table or "-", exc)
        raise
    finally:
        conn.close()


def refresh_bill_days(db_path: str, days: Iterable[str]) -> dict:
    """只重算传入日期的账单日汇总。"""
    days = sorted({str(d or "").strip()[:10] for d in days if str(d or "").strip()})
    if not days:
        return {"days": 0, "rows": 0}
    started = time.monotonic()
    conn = _conn(db_path)
    try:
        ensure_daily_tables(conn)
        if not _has_table(conn, BILL_TABLE):
            _write_log("warning", "[daily_agg] 账单日表重算跳过：账单表不存在")
            return {"days": 0, "rows": 0, "error": "账单表不存在"}
        cols = _columns(conn, BILL_TABLE)
        if "bill_time" not in cols:
            _write_log("warning", "[daily_agg] 账单日表重算跳过：账单表缺 bill_time 列")
            return {"days": 0, "rows": 0, "error": "账单表缺 bill_time 列"}
        sel = _sel(cols, "bill_time", "amount", "direction",
                   "province", "city", "location")
        rows = 0
        for chunk in _chunks(days):
            conn.execute(
                f"DELETE FROM {CDAY_BILL} WHERE date IN ({','.join('?' * len(chunk))})",
                chunk,
            )
            aggs: dict[tuple[str, str, str, str], dict[str, Any]] = {}
            ph = ",".join("?" * len(chunk))
            for r in conn.execute(f"SELECT {sel} FROM {BILL_TABLE} WHERE {_date_expr('bill_time')} IN ({ph})", chunk):
                d = dict(r)
                day = str(d.get("bill_time") or "")[:10]
                if not day:
                    continue
                # 账单县级列名是 location（不是 district）
                key = (
                    day,
                    str(d.get("province") or "").strip(),
                    str(d.get("city") or "").strip(),
                    str(d.get("location") or "").strip(),
                )
                slot = aggs.setdefault(key, {
                    "count": 0, "expense": 0.0, "income": 0.0,
                    "none_amount": 0.0, "other_amount": 0.0,
                })
                slot["count"] += 1
                amt = float(_num(d.get("amount")))
                direction = str(d.get("direction") or "").strip()
                if direction == "支出":
                    slot["expense"] += amt
                elif direction == "收入":
                    slot["income"] += amt
                elif direction in ("不计收支", "不计入", ""):
                    slot["none_amount"] += amt
                else:
                    slot["other_amount"] += amt
            if aggs:
                cols_sql = ", ".join(_BILL_ALL_COLS)
                ph_sql = ",".join("?" * len(_BILL_ALL_COLS))
                conn.executemany(
                    f"INSERT INTO {CDAY_BILL} ({cols_sql}) VALUES ({ph_sql})",
                    [key + tuple(round(v, 2) for v in slot.values())
                     for key, slot in sorted(aggs.items())],
                )
                rows += len(aggs)
            conn.commit()
        _write_log(
            "info",
            "[daily_agg] 账单日表重算 days=%d rows=%d cost=%.2fs",
            len(days), rows, time.monotonic() - started,
        )
        return {"days": len(days), "rows": rows}
    except Exception as exc:  # noqa: BLE001
        _write_log("error", "[daily_agg] 账单日表重算异常: %s", exc)
        raise
    finally:
        conn.close()


def list_source_days(db_path: str, source: str = "comm",
                     start: str = "", end: str = "") -> list[str]:
    """列出源表里所有有数据的日期（用于全量/区间回填）。"""
    conn = _conn(db_path)
    try:
        if source == "comm":
            comm = _resolve_comm_table(conn)
            if not comm or not _has_table(conn, comm):
                return []
            table, col = comm, "time"
        else:
            table, col = BILL_TABLE, "bill_time"
        if not _has_table(conn, table):
            return []
        where, args = [], []
        if start:
            where.append(f"{_date_expr(col)} >= ?"); args.append(start)
        if end:
            where.append(f"{_date_expr(col)} <= ?"); args.append(end)
        sql = f"SELECT DISTINCT {_date_expr(col)} AS d FROM {table}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY d"
        return [str(r["d"]) for r in conn.execute(sql, args) if r["d"]]
    finally:
        conn.close()


def rebuild_all(db_path: str, source: str = "all",
                start: str = "", end: str = "") -> dict:
    """全量/区间回填（手动维护入口）。"""
    out: dict[str, Any] = {"success": True, "start": start, "end": end}
    if source in ("all", "comm"):
        days = list_source_days(db_path, "comm", start, end)
        out["comm"] = refresh_comm_days(db_path, days)
    if source in ("all", "bill"):
        days = list_source_days(db_path, "bill", start, end)
        out["bill"] = refresh_bill_days(db_path, days)
    return out
