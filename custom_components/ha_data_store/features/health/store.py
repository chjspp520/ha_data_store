"""个人健康模块 — 纯 SQLite 数据层。

不 import Home Assistant，方便独立测试。
所有表统一 ph_ 前缀；点数据与区间数据共用 ph_samples。
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import secrets
import sqlite3
from collections import defaultdict
from datetime import date as _date, datetime, timedelta, timezone
from typing import Any, Iterable

_LOGGER = logging.getLogger(__name__)

try:
    from ...core.utils.db_util import open_db
except ImportError:  # 允许脱离 HA 做本地 SQLite 冒烟测试
    from db_util import open_db
from .const import (
    AGG_AVG, AGG_BOOL_SUM, AGG_COUNT, AGG_DURATION, AGG_FIRST, AGG_LAST,
    AGG_MAX, AGG_MIN, AGG_POLICY_AVG, AGG_POLICY_LAST, AGG_POLICY_MAX_SOURCE,
    AGG_POLICY_MERGE, AGG_POLICY_NONE, AGG_POLICY_PRIORITY, AGG_POLICY_SUM,
    AGG_SUM, BUILTIN_METRICS, COORD_SOURCE, DEFAULT_AGE_REFS, DEFAULT_METRIC_REFS, DEFAULT_PROFILE_REFS,
    DEFAULT_SOURCE, LOC_OK, LOC_TOO_FAR, TABLE_PH_DAILY, TABLE_PH_METRIC_REFS, TABLE_PH_METRICS,
    TABLE_PH_SAMPLES, TABLE_PH_SOURCES, TABLE_PH_USERS, TABLE_PH_WORKOUTS,
    TABLE_PH_INGEST_RULES, TABLE_PH_SAMPLES_ARCHIVE,
)

SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS {TABLE_PH_USERS} (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    person_key    TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name          TEXT NOT NULL DEFAULT '',
    gender        TEXT NOT NULL DEFAULT '',
    lifestage     TEXT NOT NULL DEFAULT '',
    birth_date    TEXT NOT NULL DEFAULT '',
    token         TEXT NOT NULL UNIQUE,
    auto_geo      INTEGER NOT NULL DEFAULT 1,
    enabled       INTEGER NOT NULL DEFAULT 1,
    color         TEXT NOT NULL DEFAULT '',
    remark        TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL DEFAULT '',
    last_post_at  TEXT NOT NULL DEFAULT '',
    last_post_ip  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS {TABLE_PH_METRICS} (
    metric_key     TEXT PRIMARY KEY,
    title          TEXT NOT NULL DEFAULT '',
    category       TEXT NOT NULL DEFAULT '',
    unit           TEXT NOT NULL DEFAULT '',
    value_type     TEXT NOT NULL DEFAULT 'num',
    agg            TEXT NOT NULL DEFAULT 'avg',
    agg_policy     TEXT NOT NULL DEFAULT 'sum',
    day_rule       TEXT NOT NULL DEFAULT 'start',
    loc_rule       TEXT NOT NULL DEFAULT 'start',
    source_priority TEXT NOT NULL DEFAULT '',
    decimals       INTEGER NOT NULL DEFAULT 0,
    icon           TEXT NOT NULL DEFAULT '',
    color          TEXT NOT NULL DEFAULT '',
    aliases        TEXT NOT NULL DEFAULT '',
    card_enabled   INTEGER NOT NULL DEFAULT 1,
    sort_order     INTEGER NOT NULL DEFAULT 100,
    enabled        INTEGER NOT NULL DEFAULT 1,
    builtin        INTEGER NOT NULL DEFAULT 0,
    derived        INTEGER NOT NULL DEFAULT 0,
    derived_formula TEXT NOT NULL DEFAULT '',
    remark         TEXT NOT NULL DEFAULT '',
    updated_at     TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS {TABLE_PH_METRIC_REFS} (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    metric_key     TEXT NOT NULL,
    gender         TEXT NOT NULL DEFAULT '*',
    lifestage      TEXT NOT NULL DEFAULT '*',
    age_min        REAL NOT NULL DEFAULT 0,
    age_max        REAL NOT NULL DEFAULT 999,
    ref_kind       TEXT NOT NULL DEFAULT '',
    ref_low        REAL,
    ref_high       REAL,
    warn_low       REAL,
    warn_high      REAL,
    ref_scope      TEXT NOT NULL DEFAULT 'sample',
    ref_note       TEXT NOT NULL DEFAULT '',
    updated_at     TEXT NOT NULL DEFAULT '',
    UNIQUE (metric_key, gender, lifestage, age_min, age_max)
);

CREATE TABLE IF NOT EXISTS {TABLE_PH_SOURCES} (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    person_key    TEXT NOT NULL,
    metric_key    TEXT NOT NULL,
    entity_id     TEXT NOT NULL DEFAULT '',
    collect_mode  TEXT NOT NULL DEFAULT 'change',
    interval_sec  INTEGER NOT NULL DEFAULT 300,
    value_mode    TEXT NOT NULL DEFAULT 'absolute',
    enabled       INTEGER NOT NULL DEFAULT 1,
    last_value    TEXT NOT NULL DEFAULT '',
    last_ts       INTEGER,
    last_poll_at  TEXT NOT NULL DEFAULT '',
    last_error    TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL DEFAULT '',
    UNIQUE (person_key, metric_key)
);

CREATE TABLE IF NOT EXISTS {TABLE_PH_SAMPLES} (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    person_key     TEXT NOT NULL,
    metric_key     TEXT NOT NULL,
    external_id    TEXT NOT NULL DEFAULT '',  -- HealthKit UUID / 客户端样本 ID（可选）
    start_ts       INTEGER NOT NULL,
    end_ts         INTEGER NOT NULL,
    duration_sec   INTEGER NOT NULL DEFAULT 0,
    date           TEXT NOT NULL,
    age_months     INTEGER,
    time_str       TEXT NOT NULL DEFAULT '',
    value_num      REAL,
    value_text     TEXT NOT NULL DEFAULT '',
    unit           TEXT NOT NULL DEFAULT '',
    source_key     TEXT NOT NULL DEFAULT '',
    via_post       INTEGER,
    meta           TEXT NOT NULL DEFAULT '',
    lon            REAL,
    lat            REAL,
    province       TEXT NOT NULL DEFAULT '',
    city           TEXT NOT NULL DEFAULT '',
    district       TEXT NOT NULL DEFAULT '',
    coord_source   TEXT NOT NULL DEFAULT '',
    loc_status     TEXT NOT NULL DEFAULT '',
    loc_kind       TEXT NOT NULL DEFAULT '',
    ref_status     TEXT NOT NULL DEFAULT '',
    ref_ver        TEXT NOT NULL DEFAULT '',
    ref_checked_at TEXT NOT NULL DEFAULT '',
    UNIQUE (person_key, metric_key, source_key, start_ts, end_ts)
);

-- 按用户+指标配置的「覆盖上传」规则：本次上传按最大区间删旧再写新
CREATE TABLE IF NOT EXISTS {TABLE_PH_INGEST_RULES} (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    person_key    TEXT NOT NULL,
    metric_key    TEXT NOT NULL,
    enabled       INTEGER NOT NULL DEFAULT 1,
    tolerance_sec INTEGER NOT NULL DEFAULT 1800,  -- 边界吸附容差（±秒），默认 30 分钟
    note          TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL DEFAULT '',
    UNIQUE (person_key, metric_key)
);
CREATE INDEX IF NOT EXISTS ix_ph_ingest_rules_person ON {TABLE_PH_INGEST_RULES}(person_key);

-- 覆盖删除前的备份：字段与 ph_samples 对齐，额外带 batch_id / archived_at。
-- 每个 (person_key, metric_key) 只保留最近 1 次覆盖被删掉的行。
CREATE TABLE IF NOT EXISTS {TABLE_PH_SAMPLES_ARCHIVE} (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id       TEXT NOT NULL DEFAULT '',
    archived_at    TEXT NOT NULL DEFAULT '',
    person_key     TEXT NOT NULL,
    metric_key     TEXT NOT NULL,
    external_id    TEXT NOT NULL DEFAULT '',
    start_ts       INTEGER NOT NULL,
    end_ts         INTEGER NOT NULL,
    duration_sec   INTEGER NOT NULL DEFAULT 0,
    date           TEXT NOT NULL DEFAULT '',
    age_months     INTEGER,
    time_str       TEXT NOT NULL DEFAULT '',
    value_num      REAL,
    value_text     TEXT NOT NULL DEFAULT '',
    unit           TEXT NOT NULL DEFAULT '',
    source_key     TEXT NOT NULL DEFAULT '',
    via_post       INTEGER,
    meta           TEXT NOT NULL DEFAULT '',
    lon            REAL,
    lat            REAL,
    province       TEXT NOT NULL DEFAULT '',
    city           TEXT NOT NULL DEFAULT '',
    district       TEXT NOT NULL DEFAULT '',
    coord_source   TEXT NOT NULL DEFAULT '',
    loc_status     TEXT NOT NULL DEFAULT '',
    loc_kind       TEXT NOT NULL DEFAULT '',
    ref_status     TEXT NOT NULL DEFAULT '',
    ref_ver        TEXT NOT NULL DEFAULT '',
    ref_checked_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_ph_archive_pm ON {TABLE_PH_SAMPLES_ARCHIVE}(person_key, metric_key);


CREATE TABLE IF NOT EXISTS {TABLE_PH_DAILY} (
    person_key   TEXT NOT NULL,
    metric_key   TEXT NOT NULL,
    date         TEXT NOT NULL,
    n            INTEGER NOT NULL DEFAULT 0,
    v_sum        REAL,
    v_sum_all    REAL,
    v_max_src    REAL,
    v_avg        REAL,
    v_min        REAL,
    v_max        REAL,
    v_first      REAL,
    v_last       REAL,
    v_text       TEXT NOT NULL DEFAULT '',
    extra        TEXT NOT NULL DEFAULT '',
    covered_sec  INTEGER NOT NULL DEFAULT 0,
    src_json     TEXT NOT NULL DEFAULT '',
    policy       TEXT NOT NULL DEFAULT '',
    flags        TEXT NOT NULL DEFAULT '',
    ref_status     TEXT NOT NULL DEFAULT '',
    ref_ver        TEXT NOT NULL DEFAULT '',
    ref_checked_at TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (person_key, metric_key, date)
);

CREATE TABLE IF NOT EXISTS {TABLE_PH_WORKOUTS} (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    person_key     TEXT NOT NULL,
    activity_type  TEXT NOT NULL DEFAULT '',
    start_ts       INTEGER NOT NULL,
    end_ts         INTEGER NOT NULL,
    duration_sec   INTEGER NOT NULL DEFAULT 0,
    energy_kcal    REAL,
    distance_m     REAL,
    avg_mets       REAL,
    indoor         INTEGER NOT NULL DEFAULT 0,
    timezone       TEXT NOT NULL DEFAULT '',
    source_key     TEXT NOT NULL DEFAULT '',
    source_name    TEXT NOT NULL DEFAULT '',
    batch_id       TEXT NOT NULL DEFAULT '',
    meta           TEXT NOT NULL DEFAULT '',
    start_lon      REAL,
    start_lat      REAL,
    start_province TEXT NOT NULL DEFAULT '',
    start_city     TEXT NOT NULL DEFAULT '',
    start_district TEXT NOT NULL DEFAULT '',
    start_loc_kind TEXT NOT NULL DEFAULT '',
    end_lon        REAL,
    end_lat        REAL,
    end_province   TEXT NOT NULL DEFAULT '',
    end_city       TEXT NOT NULL DEFAULT '',
    end_district   TEXT NOT NULL DEFAULT '',
    end_loc_kind   TEXT NOT NULL DEFAULT '',
    coord_source   TEXT NOT NULL DEFAULT '',
    loc_status     TEXT NOT NULL DEFAULT '',
    loc_updated_at TEXT NOT NULL DEFAULT '',
    route_json     TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL DEFAULT '',
    UNIQUE (person_key, activity_type, start_ts, end_ts, source_key)
);
CREATE INDEX IF NOT EXISTS ix_ph_workouts_person_start ON {TABLE_PH_WORKOUTS}(person_key, start_ts DESC);
CREATE INDEX IF NOT EXISTS ix_ph_workouts_person_city ON {TABLE_PH_WORKOUTS}(person_key, start_city, start_ts);
"""

# ph_samples 的索引单独一份：重建表（瘦身迁移）后要用它重刷
SAMPLE_INDEX_SQL = f"""
CREATE INDEX IF NOT EXISTS ix_ph_samples_pm_start ON {TABLE_PH_SAMPLES}(person_key, metric_key, start_ts DESC);
CREATE INDEX IF NOT EXISTS ix_ph_samples_pm_date  ON {TABLE_PH_SAMPLES}(person_key, metric_key, date);
CREATE INDEX IF NOT EXISTS ix_ph_samples_date     ON {TABLE_PH_SAMPLES}(date);
CREATE INDEX IF NOT EXISTS ix_ph_samples_metric_date ON {TABLE_PH_SAMPLES}(metric_key, date);
CREATE INDEX IF NOT EXISTS ix_ph_samples_pm_city_date ON {TABLE_PH_SAMPLES}(person_key, city, date);
CREATE INDEX IF NOT EXISTS ix_ph_samples_pm_prov_date ON {TABLE_PH_SAMPLES}(person_key, province, date);
CREATE INDEX IF NOT EXISTS ix_ph_samples_pm_district_date ON {TABLE_PH_SAMPLES}(person_key, district, date);
CREATE INDEX IF NOT EXISTS ix_ph_samples_pm_geo_status ON {TABLE_PH_SAMPLES}(person_key, loc_status, date);
"""

# 瘦身前的历史列（出现任意一个就触发一次性重建）
_LEGACY_SAMPLE_COLUMNS = (
    "source_name", "product_type", "timezone", "is_user_entered", "batch_id",
    "loc_ts", "loc_gap_sec", "loc_updated_at", "created_at", "updated_at", "tz_offset",
)


# --------------------------------------------------------------------------- #
#  基础工具                                                                    #
# --------------------------------------------------------------------------- #
def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _safe_slug(text: str, fallback: str = "") -> str:
    s = str(text or "").strip().lower()
    s = re.sub(r"[\s/\\]+", "_", s)
    s = re.sub(r"[^0-9a-zA-Z_\u4e00-\u9fff.-]+", "", s)
    return s or fallback


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_dt(value: Any) -> datetime | None:
    """解析入库时间，返回带 tz 或 naive datetime。"""
    if isinstance(value, datetime):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            f = float(value)
            if f > 1e12:  # 13 位毫秒
                f /= 1000.0
            return datetime.fromtimestamp(f, tz=timezone.utc)
        except (ValueError, OSError):
            return None
    s = str(value).strip()
    if not s:
        return None
    # 纯数字：epoch 秒 / 毫秒
    if re.fullmatch(r"\d+(\.\d+)?", s):
        try:
            f = float(s)
            if f > 1e12:
                f /= 1000.0
            return datetime.fromtimestamp(f, tz=timezone.utc)
        except (ValueError, OSError):
            return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def normalize_time(
    value: Any,
    *,
    date_hint: str | None = None,
    tz_offset: int | None = None,
) -> tuple[int, str, str, int] | None:
    """把任意时间输入规范成 (墙钟 epoch, 日期, 时间, 0)。

    **不做任何时区换算**：提交的字面墙钟就是库里的 ``date`` / ``time_str``，
    ``epoch`` 只是「把墙钟当 UTC」的数值编码（仅供排序 / 去重 / 索引），
    因此四种写法都落到同一个值：

    - ``2026-12-08 06:53:52``            → 06:53:52
    - ``2026-12-08T06:53:52+08:00``      → 06:53:52（忽略偏移，只取字面）
    - ``2026-12-08T06:53:52Z``           → 06:53:52
    - ``1765600000``（epoch / 毫秒）      → 按 UTC 墙钟

    ``tz_offset`` 参数仅为兼容旧调用保留，已不再参与计算。
    """
    dt = _parse_dt(value)
    if dt is None:
        if date_hint:
            try:
                d = datetime.strptime(str(date_hint)[:10], "%Y-%m-%d")
            except ValueError:
                return None
            return int(d.replace(tzinfo=timezone.utc).timestamp()), d.strftime("%Y-%m-%d"), "00:00:00", 0
        return None

    local = dt.replace(tzinfo=None)  # 带偏移的取本地字段，epoch 取 UTC，都不换算
    ts = int(local.replace(tzinfo=timezone.utc).timestamp())
    return ts, local.strftime("%Y-%m-%d"), local.strftime("%H:%M:%S"), 0


def local_dt_from_ts(ts: int) -> datetime:
    """墙钟 epoch → naive datetime（编码即字面时间，无需偏移）。"""
    return datetime.utcfromtimestamp(int(ts))


# --------------------------------------------------------------------------- #
#  建表 / 指标种子                                                              #
# --------------------------------------------------------------------------- #
def backfill_daily_ref_status(conn: sqlite3.Connection) -> int:
    """给老库的 ph_daily 补「按天状态」空值（只补空，不覆盖已有状态）。

    升级到「按天判定」前，日汇总表没有 ref_status 列；启动时补一次，
    卡片/弹窗不必等用户手动点数据维护。日常新写入由 rebuild_daily 负责。
    """
    old_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        return _backfill_daily_ref_status(conn)
    finally:
        conn.row_factory = old_factory


def _backfill_daily_ref_status(conn: sqlite3.Connection) -> int:
    try:
        refs = load_metric_refs(conn)
    except sqlite3.Error:
        return 0
    per_day = per_day_metric_keys(refs)
    if not per_day:
        return 0
    rows = conn.execute(
        f"SELECT person_key, metric_key, date, v_sum FROM {TABLE_PH_DAILY} "
        "WHERE (ref_status IS NULL OR ref_status = '') AND v_sum IS NOT NULL "
        "AND metric_key IN (" + ",".join("?" for _ in per_day) + ")",
        tuple(sorted(per_day)),
    ).fetchall()
    if not rows:
        return 0
    users = {
        str(r[0]): (str(r[1] or ""), str(r[2] or ""), str(r[3] or ""))
        for r in conn.execute(
            f"SELECT person_key, gender, lifestage, birth_date FROM {TABLE_PH_USERS}"
        )
    }
    heights = {pk: _latest_metric_num(conn, pk, "height") for pk in users}
    now = now_str()
    updated = 0
    for r in rows:
        pk, mk, day, v_sum = str(r[0]), str(r[1]), str(r[2]), r[3]
        gender, lifestage, birth = users.get(pk) or ("", "", "")
        ref = resolve_metric_ref(
            refs, mk, gender, lifestage, age_months_on(birth, day)
        )
        if not ref_is_per_day(ref):
            continue
        status, ver = daily_ref_status(mk, v_sum, ref, heights.get(pk))
        if not status:
            continue
        conn.execute(
            f"UPDATE {TABLE_PH_DAILY} SET ref_status = ?, ref_ver = ?, ref_checked_at = ? "
            "WHERE person_key = ? AND metric_key = ? AND date = ?",
            (status, ver, now, pk, mk, day),
        )
        updated += 1
    return updated


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL + SAMPLE_INDEX_SQL)
    _ensure_columns(conn, TABLE_PH_USERS, {
        "gender": "TEXT NOT NULL DEFAULT ''",
        "lifestage": "TEXT NOT NULL DEFAULT ''",
        "birth_date": "TEXT NOT NULL DEFAULT ''",
    })
    _ensure_columns(conn, TABLE_PH_METRICS, {
        "loc_rule": "TEXT NOT NULL DEFAULT 'start'",
        "source_priority": "TEXT NOT NULL DEFAULT ''",
        "card_enabled": "INTEGER NOT NULL DEFAULT 1",
        "derived": "INTEGER NOT NULL DEFAULT 0",
        "derived_formula": "TEXT NOT NULL DEFAULT ''",
    })
    _ensure_columns(conn, TABLE_PH_SAMPLES, {
        "external_id": "TEXT NOT NULL DEFAULT ''",
        "via_post": "INTEGER",
        "lon": "REAL", "lat": "REAL",
        "province": "TEXT NOT NULL DEFAULT ''",
        "city": "TEXT NOT NULL DEFAULT ''",
        "district": "TEXT NOT NULL DEFAULT ''",
        "coord_source": "TEXT NOT NULL DEFAULT ''",
        "loc_status": "TEXT NOT NULL DEFAULT ''",
        "loc_kind": "TEXT NOT NULL DEFAULT ''",
        "age_months": "INTEGER",
        "ref_status": "TEXT NOT NULL DEFAULT ''",
        "ref_ver": "TEXT NOT NULL DEFAULT ''",
        "ref_checked_at": "TEXT NOT NULL DEFAULT ''",
    })
    _ensure_columns(conn, TABLE_PH_SOURCES, {
        "value_mode": "TEXT NOT NULL DEFAULT 'absolute'",
    })
    # 按天判定的指标（ref_scope='per_day'）状态落在日汇总行上：
    # 样本只是当天的增量/片段，单值不能拿去和「≥8000 步/日」比较
    _ensure_columns(conn, TABLE_PH_DAILY, {
        "ref_status": "TEXT NOT NULL DEFAULT ''",
        "ref_ver": "TEXT NOT NULL DEFAULT ''",
        "ref_checked_at": "TEXT NOT NULL DEFAULT ''",
    })
    try:
        _migrate_samples(conn)
    except Exception:  # noqa: BLE001
        # 迁移失败不能拖垮集成启动：保留旧数据，下次启动重试
        _LOGGER.exception("[ph] ph_samples 迁移失败，本次跳过")
    # 瘦身迁移会重建 ph_samples：迁移后再补一次新列，避免刚加的 ref_* 被重建掉
    _ensure_columns(conn, TABLE_PH_SAMPLES, {
        "age_months": "INTEGER",
        "ref_status": "TEXT NOT NULL DEFAULT ''",
        "ref_ver": "TEXT NOT NULL DEFAULT ''",
        "ref_checked_at": "TEXT NOT NULL DEFAULT ''",
    })
    try:
        _migrate_metric_refs(conn)
    except Exception:  # noqa: BLE001
        _LOGGER.exception("[ph] ph_metric_refs 迁移失败，本次跳过")
    seed_metrics(conn)
    seed_metric_refs(conn)
    # 全年龄兜底统一为 0–121，避免历史 0–999 行与年龄段规则重复
    conn.execute(
        f"UPDATE {TABLE_PH_METRIC_REFS} SET age_max = 121 WHERE age_max IS NULL OR age_max >= 999"
    )
    try:
        filled = backfill_daily_ref_status(conn)
        if filled:
            _LOGGER.info("[ph] ph_daily 按天状态回填 %s 行", filled)
    except Exception:  # noqa: BLE001
        # 回填失败不影响启动；数据维护/下次写入还会补
        _LOGGER.exception("[ph] ph_daily 按天状态回填失败，本次跳过")
    conn.commit()


def _migrate_samples(conn: sqlite3.Connection) -> None:
    """一次性瘦身 + 时间编码迁移（单次重建表完成）。

    旧库出现任意历史列时触发：
    1. 新建只含保留列的表，``start_ts``/``end_ts`` 按 ``date`` + ``time_str`` 重算
       （字面墙钟当 UTC，幂等，不依赖旧偏移）；
    2. 用同一批数据填充、删旧表、改名、重建索引（一次写入，避免 10 次 DROP COLUMN 重写）；
    3. 锻炼表没有 date/time_str，按样本的统一切换量平移（切换量为 0 时不动）。
    """
    try:
        cols = {row[1] for row in conn.execute(f'PRAGMA table_info("{TABLE_PH_SAMPLES}")')}
    except sqlite3.Error:
        return
    if not (cols & set(_LEGACY_SAMPLE_COLUMNS)):
        return

    delta: int | None = None
    try:
        diffs = [
            int(r[0]) for r in conn.execute(
                f"SELECT DISTINCT CAST(strftime('%s', date || ' ' || time_str) AS INTEGER) - start_ts "
                f"FROM {TABLE_PH_SAMPLES} WHERE time_str <> ''"
            )
        ]
        if len(diffs) == 1:
            delta = diffs[0]
    except (sqlite3.Error, TypeError, ValueError):
        delta = None

    try:
        conn.execute("DROP TABLE IF EXISTS ph_samples_new")
        conn.execute(f"""
            CREATE TABLE ph_samples_new (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                person_key     TEXT NOT NULL,
                metric_key     TEXT NOT NULL,
                external_id    TEXT NOT NULL DEFAULT '',
                start_ts       INTEGER NOT NULL,
                end_ts         INTEGER NOT NULL,
                duration_sec   INTEGER NOT NULL DEFAULT 0,
                date           TEXT NOT NULL,
                time_str       TEXT NOT NULL DEFAULT '',
                value_num      REAL,
                value_text     TEXT NOT NULL DEFAULT '',
                unit           TEXT NOT NULL DEFAULT '',
                source_key     TEXT NOT NULL DEFAULT '',
                via_post       INTEGER,
                meta           TEXT NOT NULL DEFAULT '',
                lon            REAL,
                lat            REAL,
                province       TEXT NOT NULL DEFAULT '',
                city           TEXT NOT NULL DEFAULT '',
                district       TEXT NOT NULL DEFAULT '',
                coord_source   TEXT NOT NULL DEFAULT '',
                loc_status     TEXT NOT NULL DEFAULT '',
                loc_kind       TEXT NOT NULL DEFAULT '',
                UNIQUE (person_key, metric_key, source_key, start_ts, end_ts)
            )
        """)
        conn.execute(f"""
            INSERT INTO ph_samples_new (
                id, person_key, metric_key, external_id, start_ts, end_ts, duration_sec,
                date, time_str, value_num, value_text, unit, source_key, via_post, meta,
                lon, lat, province, city, district, coord_source, loc_status, loc_kind
            )
            SELECT
                id, person_key, metric_key, external_id,
                CASE WHEN time_str <> ''
                     THEN CAST(strftime('%s', date || ' ' || time_str) AS INTEGER)
                     ELSE start_ts END,
                CASE WHEN time_str <> ''
                     THEN CAST(strftime('%s', date || ' ' || time_str) AS INTEGER) + duration_sec
                     ELSE end_ts END,
                duration_sec, date, time_str, value_num, value_text, unit, source_key,
                via_post, meta, lon, lat, province, city, district, coord_source,
                loc_status, loc_kind
            FROM {TABLE_PH_SAMPLES}
        """)
        conn.execute(f"DROP TABLE {TABLE_PH_SAMPLES}")
        conn.execute("ALTER TABLE ph_samples_new RENAME TO ph_samples")
        for stmt in SAMPLE_INDEX_SQL.split(";"):
            if stmt.strip():
                conn.execute(stmt)
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        _LOGGER.exception("[ph] 重建 ph_samples 失败，保留原表")
        return

    if delta:
        try:
            conn.execute(
                f"UPDATE {TABLE_PH_WORKOUTS} SET start_ts = start_ts + ?, end_ts = end_ts + ?",
                (delta, delta),
            )
            conn.commit()
        except sqlite3.Error:
            _LOGGER.debug("[ph] 锻炼时间平移失败", exc_info=True)

    _LOGGER.info("[ph] ph_samples 瘦身完成（时间编码已统一，统一切换量 %s 秒）", delta)


def _ensure_columns(conn: sqlite3.Connection, table: str, defs: dict[str, str]) -> None:
    try:
        cols = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
    except sqlite3.Error:
        return
    if not cols:
        return
    for name, typ in defs.items():
        if name not in cols:
            conn.execute(f'ALTER TABLE "{table}" ADD COLUMN {name} {typ}')


def _migrate_metric_refs(conn: sqlite3.Connection) -> None:
    """旧表 (metric_key,gender,lifestage) 主键 -> 带 id + 年龄段的新表。"""
    try:
        cols = {row[1] for row in conn.execute(f'PRAGMA table_info("{TABLE_PH_METRIC_REFS}")')}
    except sqlite3.Error:
        return
    if not cols or ("id" in cols and "age_min" in cols and "age_max" in cols):
        return
    try:
        conn.execute(f"ALTER TABLE {TABLE_PH_METRIC_REFS} RENAME TO {TABLE_PH_METRIC_REFS}_old")
        conn.execute(f"""
            CREATE TABLE {TABLE_PH_METRIC_REFS} (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                metric_key     TEXT NOT NULL,
                gender         TEXT NOT NULL DEFAULT '*',
                lifestage      TEXT NOT NULL DEFAULT '*',
                age_min        REAL NOT NULL DEFAULT 0,
                age_max        REAL NOT NULL DEFAULT 999,
                ref_kind       TEXT NOT NULL DEFAULT '',
                ref_low        REAL,
                ref_high       REAL,
                warn_low       REAL,
                warn_high      REAL,
                ref_scope      TEXT NOT NULL DEFAULT 'sample',
                ref_note       TEXT NOT NULL DEFAULT '',
                updated_at     TEXT NOT NULL DEFAULT '',
                UNIQUE (metric_key, gender, lifestage, age_min, age_max)
            )
        """)
        life = "lifestage" if "lifestage" in cols else "'*'"
        amin = "age_min" if "age_min" in cols else "0"
        amax = "age_max" if "age_max" in cols else "121"
        conn.execute(f"""
            INSERT INTO {TABLE_PH_METRIC_REFS}
                (metric_key,gender,lifestage,age_min,age_max,ref_kind,ref_low,ref_high,
                 warn_low,warn_high,ref_scope,ref_note,updated_at)
            SELECT metric_key,gender,{life},{amin},{amax},ref_kind,ref_low,ref_high,
                   warn_low,warn_high,ref_scope,ref_note,updated_at
            FROM {TABLE_PH_METRIC_REFS}_old
        """)
        conn.execute(f"DROP TABLE {TABLE_PH_METRIC_REFS}_old")
        conn.commit()
        _LOGGER.info("[ph] ph_metric_refs 已迁移到年龄段结构")
    except sqlite3.Error:
        conn.rollback()
        _LOGGER.exception("[ph] 迁移 ph_metric_refs 失败，保留原表")


def seed_metrics(conn: sqlite3.Connection) -> int:
    """插入内置指标（已存在不覆盖用户编辑）。返回新增数量。"""
    added = 0
    now = now_str()
    for m in BUILTIN_METRICS:
        cur = conn.execute(
            f"INSERT OR IGNORE INTO {TABLE_PH_METRICS} "
            "(metric_key,title,category,unit,value_type,agg,agg_policy,day_rule,loc_rule,"
            "source_priority,decimals,icon,color,aliases,card_enabled,sort_order,enabled,builtin,derived,derived_formula,remark,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                m["metric_key"], m["title"], m["category"], m["unit"], m["value_type"],
                m["agg"], m["agg_policy"], m["day_rule"], m["loc_rule"],
                m.get("source_priority", ""), m["decimals"], m["icon"], m["color"],
                m["aliases"], m["card_enabled"], m["sort_order"], m["enabled"],
                m["builtin"], m.get("derived", 0), m.get("derived_formula", ""),
                m["remark"], now,
            ),
        )
        added += int(cur.rowcount or 0)
    return added


def seed_metric_refs(conn: sqlite3.Connection) -> int:
    """插入默认阈值（已存在不覆盖用户编辑）。返回新增数量。"""
    added = 0
    now = now_str()

    def _add(metric_key, gender, lifestage, age_min, age_max, ref):
        nonlocal added
        cur = conn.execute(
            f"INSERT OR IGNORE INTO {TABLE_PH_METRIC_REFS} "
            "(metric_key,gender,lifestage,age_min,age_max,ref_kind,ref_low,ref_high,"
            "warn_low,warn_high,ref_scope,ref_note,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                metric_key, gender or "*", lifestage or "*",
                float(age_min or 0), float(age_max if age_max is not None else 999),
                ref.get("ref_kind", ""), ref.get("ref_low"), ref.get("ref_high"),
                ref.get("warn_low"), ref.get("warn_high"),
                ref.get("ref_scope", "sample"), ref.get("ref_note", ""), now,
            ),
        )
        added += int(cur.rowcount or 0)

    for key, ref in DEFAULT_METRIC_REFS.items():
        _add(key, "*", "*", 0, 121, ref)
    for (key, gender, lifestage), ref in DEFAULT_PROFILE_REFS.items():
        _add(key, gender, lifestage, 0, 121, ref)
    for ref in DEFAULT_AGE_REFS:
        _add(ref["metric_key"], ref.get("gender") or "*", "*",
             ref.get("age_min", 0), ref.get("age_max", 999), ref)
    return added


# --------------------------------------------------------------------------- #
#  正常范围：解析 / 判定 / 指纹                                                 #
# --------------------------------------------------------------------------- #
_REF_FIELDS = (
    "age_min", "age_max",
    "ref_kind", "ref_low", "ref_high", "warn_low", "warn_high",
    "ref_scope", "ref_note",
)


def load_metric_refs(conn: sqlite3.Connection) -> dict[str, list[dict]]:
    """metric_key -> [ref...]（含年龄段；解析时按性别/年龄挑最具体的一行）"""
    out: dict[str, list[dict]] = {}
    try:
        rows = conn.execute(f"SELECT * FROM {TABLE_PH_METRIC_REFS}").fetchall()
    except sqlite3.Error:
        return out
    for r in rows:
        d = dict(r)
        out.setdefault(d["metric_key"], []).append(d)
    return out


def _ref_span(row: dict) -> float:
    try:
        return max(0.0, float(row.get("age_max") or 999) - float(row.get("age_min") or 0))
    except (TypeError, ValueError):
        return 999.0


def resolve_metric_ref(
    refs: dict[str, list[dict]],
    metric_key: str,
    gender: str = "",
    lifestage: str = "",
    age_months: int | float | None = None,
) -> dict | None:
    rows = refs.get(str(metric_key or "")) or []
    if not rows:
        return None
    g = str(gender or "").strip().lower() or "*"
    l = str(lifestage or "").strip().lower() or "*"
    age_years: float | None = None
    if age_months is not None:
        try:
            age_years = max(0.0, float(age_months) / 12.0)
        except (TypeError, ValueError):
            age_years = None

    if age_years is not None:
        hits = []
        for r in rows:
            try:
                lo = float(r.get("age_min") if r.get("age_min") is not None else 0)
                hi = float(r.get("age_max") if r.get("age_max") is not None else 999)
            except (TypeError, ValueError):
                continue
            if lo <= age_years < hi:
                hits.append(r)
        if hits:
            def score(r):
                exact_gender = 1 if str(r.get("gender") or "*") == g else 0
                age_specific = 1 if _ref_span(r) < 120 else 0
                exact_stage = 1 if str(r.get("lifestage") or "*") == l else 0
                # 有生日时年龄段优先于旧的阶段兜底；同段内再按性别/阶段/区间
                return (-age_specific, -exact_gender, -exact_stage, _ref_span(r), int(r.get("id") or 0))
            return sorted(hits, key=score)[0]

    # 生日缺失 / 旧数据：退回 age=0..999 的 lifestage 组合
    legacy = [r for r in rows if _ref_span(r) >= 120]
    for key in ((g, l), (g, "*"), ("*", l), ("*", "*")):
        for r in legacy:
            if (str(r.get("gender") or "*"), str(r.get("lifestage") or "*")) == key:
                return r
    return None


def _ref_ver(ref: dict | None) -> str:
    if not ref:
        return ""
    payload = "|".join(
        f"{k}={ref.get(k) if ref.get(k) is not None else ''}" for k in _REF_FIELDS
    )
    return hashlib.md5(payload.encode("utf-8")).hexdigest()[:16]


def classify_ref_value(value: Any, ref: dict | None) -> str:
    """返回 normal / high / low / borderline_high / borderline_low / ''。"""
    if value is None or not ref:
        return ""
    kind = str(ref.get("ref_kind") or "").strip().lower()
    if not kind:
        return ""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ""
    if math.isnan(v) or math.isinf(v):
        return ""
    low = ref.get("ref_low")
    high = ref.get("ref_high")
    warn_low = ref.get("warn_low")
    warn_high = ref.get("warn_high")
    if kind in ("range", "bmi"):
        if low is not None and v < float(low):
            return "borderline_low" if (warn_low is not None and v >= float(warn_low)) else "low"
        if high is not None and v > float(high):
            return "borderline_high" if (warn_high is not None and v <= float(warn_high)) else "high"
        return "normal"
    if kind == "min":
        if low is not None and v < float(low):
            return "borderline_low" if (warn_low is not None and v >= float(warn_low)) else "low"
        return "normal"
    if kind == "max":
        if high is not None and v > float(high):
            return "borderline_high" if (warn_high is not None and v <= float(warn_high)) else "high"
        return "normal"
    return ""


def status_for_metric(
    metric_key: str,
    value_num: float | None,
    ref: dict | None,
    height_cm: float | None = None,
) -> tuple[str, str]:
    """按指标口径计算状态 + 规则指纹；无法判定返回 ('','')。"""
    if not ref or value_num is None:
        return "", ""
    if str(ref.get("ref_kind") or "").strip().lower() == "bmi":
        # 体重按 BMI 判定；其它指标不套 BMI
        if metric_key != "weight" or not height_cm or float(height_cm) <= 0:
            return "", ""
        try:
            h = float(height_cm) / 100.0
            bmi = float(value_num) / (h * h)
        except (TypeError, ValueError, ZeroDivisionError):
            return "", ""
        return classify_ref_value(bmi, ref), _ref_ver(ref)
    status = classify_ref_value(value_num, ref)
    return status, (_ref_ver(ref) if status else "")


def ref_is_per_day(ref: dict | None) -> bool:
    """阈值口径是否「按天累计」：单值/样本值不参与判定。"""
    return str((ref or {}).get("ref_scope") or "").strip().lower() == "per_day"


def per_day_metric_keys(refs: dict[str, list[dict]]) -> set[str]:
    """哪些指标存在按天口径的阈值（同指标口径固定，不会一半样本一半按天）。"""
    return {
        str(k) for k, rows in (refs or {}).items()
        if any(ref_is_per_day(r) for r in (rows or []))
    }


def daily_ref_status(
    metric_key: str, value: float | None, ref: dict | None,
    height_cm: float | None = None,
) -> tuple[str, str]:
    """日汇总状态：只有 per_day 指标才有；睡眠 0 分钟视为「无入睡数据」不判定。"""
    if value is None or not ref_is_per_day(ref):
        return "", ""
    if metric_key == "sleep" and float(value) <= 0:
        return "", ""
    return status_for_metric(metric_key, value, ref, height_cm)


def age_months_on(birth_date: str | None, day: str | None) -> int | None:
    """出生日期 + 样本日期 -> 月龄（不依赖今天，便于重算历史数据）。"""
    try:
        b = datetime.strptime(str(birth_date or "")[:10], "%Y-%m-%d")
        d = datetime.strptime(str(day or "")[:10], "%Y-%m-%d")
    except (TypeError, ValueError):
        return None
    if d < b:
        return None
    months = (d.year - b.year) * 12 + (d.month - b.month)
    if d.day < b.day:
        months -= 1
    return max(0, months)


def _user_profile(conn: sqlite3.Connection, person_key: str) -> tuple[str, str, str]:
    try:
        row = conn.execute(
            f"SELECT gender,lifestage,birth_date FROM {TABLE_PH_USERS} WHERE person_key = ?",
            (str(person_key),),
        ).fetchone()
    except sqlite3.Error:
        return "", "", ""
    if not row:
        return "", "", ""
    return str(row["gender"] or ""), str(row["lifestage"] or ""), str(row["birth_date"] or "")


def _latest_metric_num(
    conn: sqlite3.Connection, person_key: str, metric_key: str
) -> float | None:
    try:
        row = conn.execute(
            f"SELECT value_num FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
            "AND value_num IS NOT NULL ORDER BY start_ts DESC LIMIT 1",
            (str(person_key), str(metric_key)),
        ).fetchone()
    except sqlite3.Error:
        return None
    return float(row["value_num"]) if row and row["value_num"] is not None else None


def _ref_payload(ref: dict | None) -> dict | None:
    if not ref:
        return None
    return {
        "kind": ref.get("ref_kind") or "",
        "age_min": ref.get("age_min"),
        "age_max": ref.get("age_max"),
        "low": ref.get("ref_low"),
        "high": ref.get("ref_high"),
        "warn_low": ref.get("warn_low"),
        "warn_high": ref.get("warn_high"),
        "scope": ref.get("ref_scope") or "sample",
        "note": ref.get("ref_note") or "",
    }


def derived_value(conn: sqlite3.Connection, person_key: str, metric_key: str) -> float | None:
    """派生指标（无 ph_samples 行）：按最新原始值计算。"""
    key = str(metric_key or "")
    if key == "bmi":
        w = _latest_metric_num(conn, person_key, "weight")
        h = _latest_metric_num(conn, person_key, "height")
        if w is None or not h or h <= 0:
            return None
        return round(float(w) / ((float(h) / 100.0) ** 2), 4)
    if key == "pulse_pressure":
        sys = _latest_metric_num(conn, person_key, "bp_systolic")
        dia = _latest_metric_num(conn, person_key, "bp_diastolic")
        if sys is None or dia is None:
            return None
        return round(float(sys) - float(dia), 4)
    if key == "waist_hip_ratio":
        waist = _latest_metric_num(conn, person_key, "waist")
        hip = _latest_metric_num(conn, person_key, "hip")
        if waist is None or not hip or hip <= 0:
            return None
        return round(float(waist) / float(hip), 4)
    return None


def load_metrics(conn: sqlite3.Connection) -> dict[str, dict]:
    rows = conn.execute(f"SELECT * FROM {TABLE_PH_METRICS}").fetchall()
    return {r["metric_key"]: dict(r) for r in rows}


def build_alias_index(metrics: dict[str, dict]) -> dict[str, str]:
    idx: dict[str, str] = {}
    for key, m in metrics.items():
        for name in (key, m.get("title") or "", *(str(m.get("aliases") or "").split(","))):
            n = str(name).strip().lower()
            if n and n not in idx:
                idx[n] = key
    return idx


def list_metrics(db_path: str, *, enabled: bool | None = None) -> list[dict]:
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        sql = f"SELECT * FROM {TABLE_PH_METRICS}"
        args: list[Any] = []
        if enabled is not None:
            sql += " WHERE enabled = ?"
            args.append(1 if enabled else 0)
        sql += " ORDER BY sort_order, metric_key"
        return [dict(r) for r in conn.execute(sql, tuple(args))]
    finally:
        conn.close()


_METRIC_EDITABLE = (
    "title", "category", "unit", "value_type", "agg", "agg_policy",
    "day_rule", "loc_rule", "source_priority", "decimals", "icon", "color",
    "aliases", "card_enabled", "sort_order", "enabled", "remark",
    "derived", "derived_formula",
)


def list_metric_refs(db_path: str, metric: str | None = None) -> list[dict]:
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        sql = f"SELECT * FROM {TABLE_PH_METRIC_REFS}"
        args: tuple = ()
        if metric:
            sql += " WHERE metric_key = ?"
            args = (str(metric),)
        sql += " ORDER BY metric_key, gender, lifestage"
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def save_metric_refs(db_path: str, metric_key: str, refs: list[dict]) -> dict:
    """整体替换某个指标的阈值矩阵（只动配置，不重算样本）。"""
    key = str(metric_key or "").strip()
    if not key:
        raise ValueError("metric_key 必填")
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(f"SELECT metric_key FROM {TABLE_PH_METRICS} WHERE metric_key = ?", (key,)).fetchone()
        if not row:
            raise ValueError(f"指标不存在: {key}")
        now = now_str()
        conn.execute(f"DELETE FROM {TABLE_PH_METRIC_REFS} WHERE metric_key = ?", (key,))
        n = 0
        for ref in (refs or []):
            if not isinstance(ref, dict):
                continue
            kind = str(ref.get("ref_kind") or "").strip().lower()
            if kind not in ("", "range", "min", "max", "bmi"):
                continue
            gender = str(ref.get("gender") or "*").strip().lower() or "*"
            lifestage = str(ref.get("lifestage") or "*").strip().lower() or "*"
            try:
                age_min = max(0.0, min(120.0, float(ref.get("age_min") if ref.get("age_min") is not None else 0)))
                age_max = max(0.0, min(121.0, float(ref.get("age_max") if ref.get("age_max") is not None else 999)))
            except (TypeError, ValueError):
                raise ValueError("age_min / age_max 需为数字（岁）")
            if age_min >= age_max:
                raise ValueError("age_min 必须小于 age_max")
            if gender not in ("*", "boy", "girl"):
                raise ValueError(f"gender 只能是 * / boy / girl: {gender}")
            if lifestage not in ("*", "child", "adult", "elder"):
                raise ValueError(f"lifestage 只能是 * / child / adult / elder: {lifestage}")
            def _num(v):
                if v is None or v == "":
                    return None
                try:
                    f = float(v)
                except (TypeError, ValueError):
                    raise ValueError("阈值必须是数值")
                if f != f or f in (float("inf"), float("-inf")):
                    raise ValueError("阈值必须是有限数值")
                return f

            low = _num(ref.get("ref_low"))
            high = _num(ref.get("ref_high"))
            warn_low = _num(ref.get("warn_low"))
            warn_high = _num(ref.get("warn_high"))
            if kind in ("range", "bmi") and (low is None or high is None):
                raise ValueError("range/bmi 需要同时给 ref_low 与 ref_high")
            if kind == "min" and low is None:
                raise ValueError("min 需要 ref_low")
            if kind == "max" and high is None:
                raise ValueError("max 需要 ref_high")
            if low is not None and high is not None and low > high:
                raise ValueError("ref_low 不能大于 ref_high")
            if warn_low is not None and low is not None and warn_low > low:
                raise ValueError("warn_low 不能大于 ref_low")
            if warn_high is not None and high is not None and warn_high < high:
                raise ValueError("warn_high 不能小于 ref_high")
            conn.execute(
                f"INSERT OR REPLACE INTO {TABLE_PH_METRIC_REFS} "
                "(metric_key,gender,lifestage,age_min,age_max,ref_kind,ref_low,ref_high,"
                "warn_low,warn_high,ref_scope,ref_note,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, gender, lifestage, age_min, age_max, kind, low, high,
                 warn_low, warn_high,
                 str(ref.get("ref_scope") or "sample"), str(ref.get("ref_note") or ""), now),
            )
            n += 1
        conn.commit()
        return {"success": True, "metric_key": key, "saved": n}
    finally:
        conn.close()


def create_metric(db_path: str, data: dict) -> dict:
    key = str(data.get("metric_key") or "").strip().lower()
    if not re.match(r"^[a-z][a-z0-9_]{1,40}$", key):
        raise ValueError("metric_key 只能用小写字母/数字/下划线，且以字母开头")
    if key.startswith("auto_"):
        raise ValueError("auto_ 前缀保留给自动注册指标")
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        if conn.execute(f"SELECT 1 FROM {TABLE_PH_METRICS} WHERE metric_key = ?", (key,)).fetchone():
            raise ValueError(f"指标已存在: {key}")
        now = now_str()
        conn.execute(
            f"INSERT INTO {TABLE_PH_METRICS} "
            "(metric_key,title,category,unit,value_type,agg,agg_policy,day_rule,loc_rule,"
            "source_priority,decimals,icon,color,aliases,card_enabled,sort_order,enabled,builtin,"
            "derived,derived_formula,remark,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                key, str(data.get("title") or key), str(data.get("category") or "custom"),
                str(data.get("unit") or ""), str(data.get("value_type") or "num"),
                str(data.get("agg") or "avg"), str(data.get("agg_policy") or "avg"),
                str(data.get("day_rule") or "start"), str(data.get("loc_rule") or "start"),
                str(data.get("source_priority") or ""), int(data.get("decimals") or 0),
                str(data.get("icon") or "mdi:chart-line"), str(data.get("color") or ""),
                str(data.get("aliases") or ""), 1 if data.get("card_enabled") else 0,
                int(data.get("sort_order") or 900), 1 if data.get("enabled", True) else 0,
                0, 1 if data.get("derived") else 0, str(data.get("derived_formula") or ""),
                str(data.get("remark") or ""), now,
            ),
        )
        conn.commit()
        row = conn.execute(f"SELECT * FROM {TABLE_PH_METRICS} WHERE metric_key = ?", (key,)).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def delete_metric(db_path: str, metric_key: str) -> dict:
    key = str(metric_key or "").strip()
    if not key:
        raise ValueError("metric_key 必填")
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(f"SELECT builtin FROM {TABLE_PH_METRICS} WHERE metric_key = ?", (key,)).fetchone()
        if not row:
            raise ValueError(f"指标不存在: {key}")
        n = int(conn.execute(
            f"SELECT COUNT(*) AS n FROM {TABLE_PH_SAMPLES} WHERE metric_key = ?", (key,)
        ).fetchone()["n"])
        if n > 0:
            conn.execute(
                f"UPDATE {TABLE_PH_METRICS} SET enabled = 0, card_enabled = 0, updated_at = ? "
                "WHERE metric_key = ?",
                (now_str(), key),
            )
            conn.commit()
            return {"success": True, "metric_key": key, "disabled": True, "samples": n}
        conn.execute(f"DELETE FROM {TABLE_PH_METRIC_REFS} WHERE metric_key = ?", (key,))
        conn.execute(f"DELETE FROM {TABLE_PH_METRICS} WHERE metric_key = ?", (key,))
        conn.commit()
        return {"success": True, "metric_key": key, "disabled": False, "samples": 0}
    finally:
        conn.close()


def update_metric(db_path: str, data: dict) -> dict:
    key = str(data.get("metric_key") or "").strip()
    if not key:
        raise ValueError("metric_key 必填")
    allowed = {k: data[k] for k in _METRIC_EDITABLE if k in data}
    if not allowed:
        raise ValueError("没有可更新字段")
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        sets = ", ".join(f"{k} = ?" for k in allowed)
        args = list(allowed.values()) + [now_str(), key]
        cur = conn.execute(
            f"UPDATE {TABLE_PH_METRICS} SET {sets}, updated_at = ? WHERE metric_key = ?",
            tuple(args),
        )
        if not cur.rowcount:
            raise ValueError(f"指标不存在: {key}")
        conn.commit()
        row = conn.execute(f"SELECT * FROM {TABLE_PH_METRICS} WHERE metric_key = ?", (key,)).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def resolve_metric(name: str, metrics: dict[str, dict], aliases: dict[str, str]) -> str | None:
    n = str(name or "").strip()
    if not n:
        return None
    if n in metrics:
        return n
    low = n.lower()
    if low in aliases:
        return aliases[low]
    # 去掉空格/下划线再试一次
    compact = re.sub(r"[\s_\-]+", "", low)
    for k, v in aliases.items():
        if re.sub(r"[\s_\-]+", "", k) == compact:
            return v
    return None


def auto_register_metric(
    conn: sqlite3.Connection,
    raw_name: str,
    unit: str,
    metrics: dict[str, dict],
    aliases: dict[str, str],
) -> str:
    name = str(raw_name or "").strip() or "unknown"
    key = "auto_" + hashlib.md5(name.encode("utf-8")).hexdigest()[:8]
    if key in metrics:
        return key
    unit_l = str(unit or "").strip().lower()
    count_like = unit_l in ("count", "step", "steps", "kcal", "km", "m", "min", "h", "小时", "分钟", "次")
    agg = AGG_SUM if count_like else AGG_AVG
    policy = AGG_POLICY_SUM if count_like else AGG_POLICY_AVG
    now = now_str()
    conn.execute(
        f"INSERT OR IGNORE INTO {TABLE_PH_METRICS} "
        "(metric_key,title,category,unit,value_type,agg,agg_policy,day_rule,loc_rule,"
        "source_priority,decimals,icon,color,aliases,card_enabled,sort_order,enabled,builtin,remark,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (key, name, "custom", unit or "", "num", agg, policy, "start", "start",
         "", 1, "mdi:heart-pulse", "", name, 0, 900, 1, 0, "自动注册", now),
    )
    metrics[key] = {
        "metric_key": key, "title": name, "category": "custom", "unit": unit or "",
        "value_type": "num", "agg": agg, "agg_policy": policy, "day_rule": "start",
        "loc_rule": "start", "source_priority": "", "decimals": 1, "icon": "mdi:heart-pulse",
        "color": "", "aliases": name, "card_enabled": 0, "sort_order": 900,
        "enabled": 1, "builtin": 0, "remark": "自动注册",
    }
    aliases[name.lower()] = key
    return key


# --------------------------------------------------------------------------- #
#  用户                                                                        #
# --------------------------------------------------------------------------- #
def list_users(db_path: str, *, with_token: bool = False, enabled_only: bool = False) -> list[dict]:
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        sql = f"SELECT * FROM {TABLE_PH_USERS}"
        where = []
        if enabled_only:
            where.append("enabled = 1")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id"
        out = []
        for r in conn.execute(sql):
            d = dict(r)
            if not with_token:
                d.pop("token", None)
            out.append(d)
        return out
    finally:
        conn.close()


def get_user_by_token(db_path: str, token: str) -> dict | None:
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            f"SELECT * FROM {TABLE_PH_USERS} WHERE token = ?", (str(token or ""),)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _normalize_birth_date(value: Any, *, required: bool) -> str:
    raw = str(value or "").strip()
    if not raw:
        if required:
            raise ValueError("出生日期必填（YYYY-MM-DD）")
        return ""
    try:
        d = datetime.strptime(raw[:10], "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("出生日期格式应为 YYYY-MM-DD") from exc
    if d.date() > datetime.now().date():
        raise ValueError("出生日期不能晚于今天")
    return d.strftime("%Y-%m-%d")


def upsert_user(db_path: str, data: dict) -> dict:
    """新建/编辑用户。person_key 建后不可改；token 只在新建或重置时生成。"""
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    now = now_str()
    try:
        person_key = _safe_slug(data.get("person_key") or data.get("name") or "", "")
        if not person_key:
            raise ValueError("person_key 不能为空")
        name = str(data.get("name") or person_key).strip()
        existing = conn.execute(
            f"SELECT * FROM {TABLE_PH_USERS} WHERE person_key = ?", (person_key,)
        ).fetchone()
        if existing:
            fields = []
            args: list[Any] = []
            if "birth_date" in data:
                fields.append("birth_date = ?")
                args.append(_normalize_birth_date(data.get("birth_date"), required=True))
            for col in ("name", "color", "remark", "gender", "lifestage"):
                if col in data:
                    fields.append(f"{col} = ?")
                    args.append(str(data.get(col) or ""))
            if "enabled" in data:
                fields.append("enabled = ?")
                args.append(1 if data.get("enabled") else 0)
            if "auto_geo" in data:
                fields.append("auto_geo = ?")
                args.append(1 if data.get("auto_geo") else 0)
            if fields:
                fields.append("updated_at = ?")
                args.append(now)
                args.append(person_key)
                conn.execute(
                    f"UPDATE {TABLE_PH_USERS} SET {', '.join(fields)} WHERE person_key = ?",
                    tuple(args),
                )
        else:
            token = secrets.token_urlsafe(24)
            birth_date = _normalize_birth_date(data.get("birth_date"), required=True)
            conn.execute(
                f"INSERT INTO {TABLE_PH_USERS} "
                "(person_key,name,gender,lifestage,birth_date,token,auto_geo,enabled,color,remark,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (person_key, name, str(data.get("gender") or ""),
                 str(data.get("lifestage") or ""), birth_date, token,
                 1 if data.get("auto_geo", True) else 0,
                 1 if data.get("enabled", True) else 0, str(data.get("color") or ""),
                 str(data.get("remark") or ""), now, now),
            )
        conn.commit()
        row = conn.execute(
            f"SELECT * FROM {TABLE_PH_USERS} WHERE person_key = ?", (person_key,)
        ).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def delete_user(db_path: str, person_key: str) -> bool:
    """只删用户行，样本保留（按需求原始数据永不删除）。"""
    conn = open_db(db_path)
    try:
        cur = conn.execute(
            f"DELETE FROM {TABLE_PH_USERS} WHERE person_key = ?", (str(person_key),)
        )
        conn.commit()
        return bool(cur.rowcount)
    finally:
        conn.close()


def rotate_token(db_path: str, person_key: str) -> str:
    conn = open_db(db_path)
    try:
        token = secrets.token_urlsafe(24)
        conn.execute(
            f"UPDATE {TABLE_PH_USERS} SET token = ?, updated_at = ? WHERE person_key = ?",
            (token, now_str(), str(person_key)),
        )
        conn.commit()
        return token
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
#  实体数据源                                                                  #
# --------------------------------------------------------------------------- #
_SOURCE_FIELDS = ("person_key", "metric_key", "entity_id", "collect_mode",
                  "interval_sec", "value_mode", "enabled")


def list_sources(db_path: str, person: str | None = None) -> list[dict]:
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        sql = f"SELECT * FROM {TABLE_PH_SOURCES}"
        args: tuple = ()
        if person:
            sql += " WHERE person_key = ?"
            args = (str(person),)
        sql += " ORDER BY person_key, id"
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def upsert_source(db_path: str, data: dict) -> dict:
    person = str(data.get("person_key") or "").strip()
    metric = str(data.get("metric_key") or "").strip()
    entity = str(data.get("entity_id") or "").strip()
    mode = str(data.get("collect_mode") or "change").strip().lower()
    value_mode = str(data.get("value_mode") or "absolute").strip().lower()
    if not person or not metric or not entity:
        raise ValueError("person_key / metric_key / entity_id 必填")
    if mode not in ("change", "interval"):
        mode = "change"
    if value_mode not in ("absolute", "delta"):
        value_mode = "absolute"
    try:
        interval = int(float(data.get("interval_sec") or 300))
    except (TypeError, ValueError):
        interval = 300
    interval = max(5, min(86400, interval))
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        if not conn.execute(f"SELECT 1 FROM {TABLE_PH_USERS} WHERE person_key = ?", (person,)).fetchone():
            raise ValueError(f"用户不存在: {person}")
        m = conn.execute(f"SELECT * FROM {TABLE_PH_METRICS} WHERE metric_key = ?", (metric,)).fetchone()
        if not m:
            raise ValueError(f"指标不存在: {metric}")
        if int(m["derived"] or 0):
            raise ValueError("派生指标不能配置实体数据源")
        sid = int(data.get("id") or 0)
        dup = conn.execute(
            f"SELECT id FROM {TABLE_PH_SOURCES} WHERE person_key = ? AND metric_key = ? AND id <> ?",
            (person, metric, sid),
        ).fetchone()
        if dup:
            raise ValueError("该用户已有这个指标的数据源，请直接编辑原记录")
        now = now_str()
        if sid:
            owner = conn.execute(
                f"SELECT person_key FROM {TABLE_PH_SOURCES} WHERE id = ?", (sid,)
            ).fetchone()
            if not owner or str(owner["person_key"]) != person:
                raise ValueError("数据源不存在或不属于该用户")
            cur = conn.execute(
                f"UPDATE {TABLE_PH_SOURCES} SET metric_key = ?, entity_id = ?, collect_mode = ?, "
                "interval_sec = ?, value_mode = ?, enabled = ?, updated_at = ? WHERE id = ?",
                (metric, entity, mode, interval, value_mode,
                 1 if data.get("enabled", True) else 0, now, sid),
            )
            if not cur.rowcount:
                raise ValueError("数据源不存在")
        else:
            cur = conn.execute(
                f"INSERT OR REPLACE INTO {TABLE_PH_SOURCES} "
                "(person_key,metric_key,entity_id,collect_mode,interval_sec,value_mode,enabled,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (person, metric, entity, mode, interval, value_mode,
                 1 if data.get("enabled", True) else 0, now, now),
            )
            sid = int(cur.lastrowid or 0)
        conn.commit()
        row = conn.execute(f"SELECT * FROM {TABLE_PH_SOURCES} WHERE id = ?", (sid,)).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def delete_source(db_path: str, source_id: int) -> dict:
    conn = open_db(db_path)
    try:
        cur = conn.execute(f"DELETE FROM {TABLE_PH_SOURCES} WHERE id = ?", (int(source_id),))
        conn.commit()
        return {"success": bool(cur.rowcount), "id": int(source_id)}
    finally:
        conn.close()


# 归档表要复制的样本列（不含归档表自身的 id / batch_id / archived_at）
_ARCHIVE_COPY_COLS = (
    "person_key", "metric_key", "external_id", "start_ts", "end_ts", "duration_sec",
    "date", "age_months", "time_str", "value_num", "value_text", "unit", "source_key",
    "via_post", "meta", "lon", "lat", "province", "city", "district", "coord_source",
    "loc_status", "loc_kind", "ref_status", "ref_ver", "ref_checked_at",
)


def list_replace_rules(db_path: str, person: str | None = None) -> list[dict]:
    """列出覆盖上传规则。"""
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        sql = f"SELECT * FROM {TABLE_PH_INGEST_RULES}"
        args: tuple = ()
        if person:
            sql += " WHERE person_key = ?"
            args = (str(person),)
        sql += " ORDER BY person_key, metric_key"
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def upsert_replace_rule(db_path: str, data: dict) -> dict:
    """新增/更新一条覆盖上传规则（person_key + metric_key 唯一）。"""
    person = str(data.get("person_key") or "").strip()
    metric = str(data.get("metric_key") or "").strip()
    if not person or not metric:
        raise ValueError("person_key / metric_key 必填")
    try:
        tol = int(float(data.get("tolerance_sec") or 1800))
    except (TypeError, ValueError):
        tol = 1800
    tol = max(60, min(86400, tol))
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        if not conn.execute(f"SELECT 1 FROM {TABLE_PH_USERS} WHERE person_key = ?", (person,)).fetchone():
            raise ValueError(f"用户不存在: {person}")
        m = conn.execute(f"SELECT * FROM {TABLE_PH_METRICS} WHERE metric_key = ?", (metric,)).fetchone()
        if not m:
            raise ValueError(f"指标不存在: {metric}")
        if int(m["derived"] or 0):
            raise ValueError("派生指标不能配置覆盖上传")
        now = now_str()
        conn.execute(
            f"INSERT INTO {TABLE_PH_INGEST_RULES} "
            "(person_key,metric_key,enabled,tolerance_sec,note,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(person_key,metric_key) DO UPDATE SET "
            "enabled=excluded.enabled, tolerance_sec=excluded.tolerance_sec, "
            "note=excluded.note, updated_at=excluded.updated_at",
            (person, metric, 1 if data.get("enabled", True) else 0, tol,
             str(data.get("note") or ""), now, now),
        )
        conn.commit()
        row = conn.execute(
            f"SELECT * FROM {TABLE_PH_INGEST_RULES} WHERE person_key = ? AND metric_key = ?",
            (person, metric),
        ).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def delete_replace_rule(db_path: str, rule_id: int) -> dict:
    conn = open_db(db_path)
    try:
        cur = conn.execute(
            f"DELETE FROM {TABLE_PH_INGEST_RULES} WHERE id = ?", (int(rule_id),)
        )
        conn.commit()
        return {"success": bool(cur.rowcount), "id": int(rule_id)}
    finally:
        conn.close()


def list_archived(db_path: str, person: str | None = None, metric: str | None = None) -> list[dict]:
    """查看最近一次归档（供 UI 展示/核对）。"""
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        where, args = ["1=1"], []
        if person:
            where.append("person_key = ?"); args.append(str(person))
        if metric:
            where.append("metric_key = ?"); args.append(str(metric))
        sql = (f"SELECT batch_id, archived_at, person_key, metric_key, "
               f"COUNT(*) AS n, MIN(date) AS d0, MAX(date) AS d1 "
               f"FROM {TABLE_PH_SAMPLES_ARCHIVE} WHERE {' AND '.join(where)} "
               "GROUP BY batch_id, archived_at, person_key, metric_key "
               "ORDER BY archived_at DESC LIMIT 50")
        return [dict(r) for r in conn.execute(sql, tuple(args))]
    finally:
        conn.close()


def restore_archived(
    db_path: str, person: str, metric: str, *, batch_id: str | None = None,
) -> dict:
    """把最近一次（或指定 batch_id）归档行恢复回 ph_samples，然后重建日汇总。

    用 INSERT OR IGNORE：与库里现存行冲突时保留库里的，不覆盖。
    """
    person = str(person or "").strip()
    metric = str(metric or "").strip()
    if not person or not metric:
        raise ValueError("person / metric 必填")
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN IMMEDIATE")
        if batch_id:
            rows = conn.execute(
                f"SELECT * FROM {TABLE_PH_SAMPLES_ARCHIVE} WHERE person_key = ? "
                "AND metric_key = ? AND batch_id = ? ORDER BY id",
                (person, metric, str(batch_id)),
            ).fetchall()
        else:
            last = conn.execute(
                f"SELECT batch_id FROM {TABLE_PH_SAMPLES_ARCHIVE} WHERE person_key = ? "
                "AND metric_key = ? ORDER BY archived_at DESC, id DESC LIMIT 1",
                (person, metric),
            ).fetchone()
            if not last:
                conn.rollback()
                return {"success": True, "restored": 0, "message": "没有可恢复的备份"}
            rows = conn.execute(
                f"SELECT * FROM {TABLE_PH_SAMPLES_ARCHIVE} WHERE person_key = ? "
                "AND metric_key = ? AND batch_id = ? ORDER BY id",
                (person, metric, last["batch_id"]),
            ).fetchall()
        if not rows:
            conn.rollback()
            return {"success": True, "restored": 0, "message": "没有可恢复的备份"}

        cols = ",".join(_ARCHIVE_COPY_COLS)
        ph = ",".join("?" for _ in _ARCHIVE_COPY_COLS)
        restored = 0
        days: set[str] = set()
        for r in rows:
            d = dict(r)
            vals = [d.get(c) for c in _ARCHIVE_COPY_COLS]
            cur = conn.execute(
                f"INSERT OR IGNORE INTO {TABLE_PH_SAMPLES} ({cols}) VALUES ({ph})",
                tuple(vals),
            )
            restored += int(cur.rowcount or 0)
            if d.get("date"):
                days.add(str(d["date"]))
        # 删除已恢复的这批归档（保留 1 次语义：恢复后归档清空）
        ids = [int(r["id"]) for r in rows]
        conn.executemany(
            f"DELETE FROM {TABLE_PH_SAMPLES_ARCHIVE} WHERE id = ?",
            [(i,) for i in ids],
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    rebuilt = 0
    if days:
        try:
            rebuild_daily(db_path, person, min(days), max(days), [metric])
            rebuilt = 1
        except Exception:  # noqa: BLE001
            _LOGGER.debug("[ph] 回滚后重建日汇总失败", exc_info=True)
    return {"success": True, "restored": restored, "skipped": len(rows) - restored,
            "days": sorted(days), "rebuilt": rebuilt}


def _apply_ingest_replace(
    conn: sqlite3.Connection,
    person_key: str,
    batch_items: list[dict],
    batch_id: str,
    now: str,
    affected: set[tuple[str, str]],
) -> list[dict]:
    """在 ingest_batch 事务内执行「按规则覆盖删除」。

    对每个启用规则的 (person, metric)：
      1. 取本批该指标样本的 [S, E] = [min(start_ts), max(end_ts)]；空批跳过。
      2. 在库里按 tolerance_sec 吸附边界：start 最接近 S 的、end 最接近 E 的；
         找不到则用 S/E 本身。
      3. 归档将被删除的旧行（先清空该指标旧归档，保留 1 次），再重叠删除。
      4. 被删行的日期并入 affected 以触发日汇总重建。
    返回本批的覆盖动作明细。
    """
    rules = {
        r["metric_key"]: dict(r)
        for r in conn.execute(
            f"SELECT * FROM {TABLE_PH_INGEST_RULES} WHERE person_key = ? AND enabled = 1",
            (person_key,),
        )
    }
    if not rules:
        return []

    # 本批按指标统计最大区间
    spans: dict[str, dict[str, int]] = {}
    for it in batch_items:
        mk = it["metric_key"]
        if mk not in rules:
            continue
        s, e = int(it["start_ts"]), int(it["end_ts"])
        sp = spans.get(mk)
        if sp is None:
            spans[mk] = {"s": s, "e": e}
        else:
            sp["s"] = min(sp["s"], s)
            sp["e"] = max(sp["e"], e)

    actions: list[dict] = []
    cols = ",".join(_ARCHIVE_COPY_COLS)
    ph = ",".join("?" for _ in _ARCHIVE_COPY_COLS)

    for mk, sp in spans.items():
        rule = rules[mk]
        tol = int(rule.get("tolerance_sec") or 1800)
        s, e = sp["s"], sp["e"]

        # 边界吸附：库里 start_ts 最接近 s 的、end_ts 最接近 e 的（限 ±tol）
        lo_row = conn.execute(
            f"SELECT start_ts FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
            "AND start_ts >= ? AND start_ts <= ? "
            "ORDER BY ABS(start_ts - ?) ASC, start_ts ASC LIMIT 1",
            (person_key, mk, s - tol, s + tol, s),
        ).fetchone()
        hi_row = conn.execute(
            f"SELECT end_ts FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
            "AND end_ts >= ? AND end_ts <= ? "
            "ORDER BY ABS(end_ts - ?) ASC, end_ts DESC LIMIT 1",
            (person_key, mk, e - tol, e + tol, e),
        ).fetchone()
        # 吸附后仍保证 lo <= hi；找不到匹配的边界则用批次本身
        lo = int(lo_row["start_ts"]) if lo_row else s
        hi = int(hi_row["end_ts"]) if hi_row else e
        if lo > hi:
            lo, hi = s, e

        victims = conn.execute(
            f"SELECT * FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
            "AND start_ts <= ? AND end_ts >= ? ORDER BY id",
            (person_key, mk, hi, lo),
        ).fetchall()
        if not victims:
            continue

        # 归档：先清该 (person, metric) 的旧归档（保留 1 次），再写本次
        conn.execute(
            f"DELETE FROM {TABLE_PH_SAMPLES_ARCHIVE} WHERE person_key = ? AND metric_key = ?",
            (person_key, mk),
        )
        for v in victims:
            d = dict(v)
            vals = [d.get(c) for c in _ARCHIVE_COPY_COLS]
            conn.execute(
                f"INSERT INTO {TABLE_PH_SAMPLES_ARCHIVE} "
                f"(batch_id, archived_at, {cols}) VALUES (?, ?, {ph})",
                (batch_id, now, *vals),
            )
        conn.execute(
            f"DELETE FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
            "AND start_ts <= ? AND end_ts >= ?",
            (person_key, mk, hi, lo),
        )
        for v in victims:
            affected.add((mk, str(v["date"])))
        actions.append({
            "metric_key": mk,
            "batch_window": [s, e],
            "applied_window": [lo, hi],
            "deleted": len(victims),
        })

    return actions


def touch_source(
    db_path: str, source_id: int, *,
    value: str = "", ts: int | None = None, error: str = "", polled: bool = False,
) -> None:
    conn = open_db(db_path)
    try:
        sets = ["last_error = ?"]
        args: list[Any] = [str(error or "")]
        if value != "" or ts:
            sets += ["last_value = ?", "last_ts = ?"]
            args += [str(value or ""), ts]
        if polled:
            sets.append("last_poll_at = ?")
            args.append(now_str())
        args.append(int(source_id))
        conn.execute(f"UPDATE {TABLE_PH_SOURCES} SET {', '.join(sets)} WHERE id = ?", tuple(args))
        conn.commit()
    finally:
        conn.close()


def source_key_of(source: str) -> str:
    """与 ingest 写入时的 source_key 保持同一套 slug 规则。"""
    return _safe_slug(str(source or ""), DEFAULT_SOURCE)


def recent_source_sample(
    db_path: str, person_key: str, metric_key: str, source_key: str, since_ts: int
) -> dict | None:
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            f"SELECT value_num,value_text,start_ts FROM {TABLE_PH_SAMPLES} "
            "WHERE person_key = ? AND metric_key = ? AND source_key = ? AND start_ts >= ? "
            "ORDER BY start_ts DESC LIMIT 1",
            (str(person_key), str(metric_key), str(source_key), int(since_ts)),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def touch_user_post(db_path: str, person_key: str, ip: str = "") -> None:
    conn = open_db(db_path)
    try:
        conn.execute(
            f"UPDATE {TABLE_PH_USERS} SET last_post_at = ?, last_post_ip = ? WHERE person_key = ?",
            (now_str(), str(ip or ""), str(person_key)),
        )
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
#  ingest                                                                      #
# --------------------------------------------------------------------------- #
def _normalize_sample(
    raw: dict,
    metrics: dict[str, dict],
    aliases: dict[str, str],
    conn: sqlite3.Connection,
    default_source: str,
) -> tuple[dict | None, str]:
    metric_raw = str(raw.get("metric") or raw.get("metric_key") or "").strip()
    if not metric_raw:
        return None, "missing_metric"
    metric_key = resolve_metric(metric_raw, metrics, aliases)
    if metric_key is None:
        metric_key = auto_register_metric(conn, metric_raw, str(raw.get("unit") or ""), metrics, aliases)
    m = metrics.get(metric_key) or {}
    if not m:
        return None, "unknown_metric"
    if int(m.get("derived") or 0):
        return None, "derived_metric"

    # 时间点：start / ts / start_ts / timestamp / datetime / at 都认（快捷指令常见写法）
    start_raw = (
        raw.get("start") or raw.get("ts") or raw.get("start_ts")
        or raw.get("timestamp") or raw.get("datetime") or raw.get("at")
        or raw.get("time_point")
    )
    end_raw = raw.get("end") or raw.get("end_ts")
    date_hint = str(raw.get("date") or "").strip() or None
    # 只给「日期 + 时间点」（date=2026-12-08 & time=16:00）时拼成完整时间；
    # 否则 time 会被忽略、样本落到当天 00:00:00。
    if start_raw in (None, ""):
        t_only = str(raw.get("time") or "").strip()
        if t_only:
            if len(t_only) >= 10 and "-" in t_only[:10]:
                start_raw = t_only              # time 里已经是完整日期时间
            elif date_hint:
                start_raw = f"{date_hint} {t_only}"
            else:
                start_raw = t_only
    st = normalize_time(start_raw, date_hint=date_hint)
    if st is None:
        return None, "bad_time"
    start_ts, day, time_str, _offset = st

    if end_raw not in (None, ""):
        et = normalize_time(end_raw, date_hint=day)
        if et is None:
            return None, "bad_end"
        end_ts = et[0]
    else:
        dur = _to_float(raw.get("duration"))
        end_ts = start_ts + int(max(0, dur)) if dur else start_ts
    if end_ts < start_ts:
        return None, "end_before_start"

    unit = str(raw.get("unit") or "").strip()
    canonical = str(m.get("unit") or "").strip()
    if unit and canonical and unit.lower().replace(" ", "") != canonical.lower().replace(" ", ""):
        return None, f"unit_mismatch:{unit}!={canonical}"

    value = raw.get("value")
    value_num = _to_float(value)
    value_text = ""
    if value_num is None and value is not None:
        value_text = str(value).strip()

    source = str(raw.get("source") or default_source or DEFAULT_SOURCE).strip()
    source_key = _safe_slug(source, DEFAULT_SOURCE)
    external_id = str(raw.get("external_id") or raw.get("uuid") or raw.get("sample_id") or "").strip()

    return {
        "metric_key": metric_key,
        "external_id": external_id,
        "start_ts": int(start_ts),
        "end_ts": int(end_ts),
        "duration_sec": int(max(0, end_ts - start_ts)),
        "date": day,
        "time_str": time_str,
        "value_num": value_num,
        "value_text": value_text,
        "unit": unit or canonical,
        "source_key": source_key,
        # 客户端可带 post / via_post 标记「这是实时上报」，不带则 NULL（历史导入）
        "via_post": 1 if (raw.get("post") or raw.get("via_post")) else None,
        "meta": json.dumps(raw.get("meta") or {}, ensure_ascii=False) if isinstance(raw.get("meta"), (dict, list)) else str(raw.get("meta") or ""),
    }, ""


def _num_prefix(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = re.match(r"\s*(-?\d+(?:\.\d+)?)", str(value))
    return float(m.group(1)) if m else None


def _ingest_workouts(
    conn: sqlite3.Connection,
    person_key: str,
    rows: list,
    batch_id: str,
    default_source: str,
) -> tuple[int, int, int]:
    inserted = updated = ignored = 0
    now = now_str()
    for raw in rows:
        if not isinstance(raw, dict):
            ignored += 1
            continue
        st = normalize_time(raw.get("start") or raw.get("ts"))
        if st is None:
            ignored += 1
            continue
        start_ts, day, _time, _offset = st
        et = normalize_time(raw.get("end"), date_hint=day)
        if et is None:
            dur = _to_float(raw.get("duration"))
            end_ts = start_ts + int(max(0, dur or 0))
        else:
            end_ts = et[0]
        if end_ts < start_ts:
            ignored += 1
            continue
        activity = str(raw.get("activity_type") or raw.get("type") or raw.get("activity") or "workout").strip()
        source = str(raw.get("source") or default_source or DEFAULT_SOURCE).strip()
        source_key = _safe_slug(source, DEFAULT_SOURCE)
        dur_raw = _to_float(raw.get("duration"))
        duration_sec = int(dur_raw) if dur_raw and dur_raw > 0 else int(end_ts - start_ts)
        values = (
            person_key, activity, start_ts, end_ts, duration_sec,
            _num_prefix(raw.get("energy_kcal", raw.get("energy"))),
            _num_prefix(raw.get("distance_m", raw.get("distance"))),
            _num_prefix(raw.get("avg_mets")),
            1 if raw.get("indoor") else 0,
            str(raw.get("timezone") or ""),
            source_key, source, batch_id,
            json.dumps(raw.get("meta") or {}, ensure_ascii=False) if isinstance(raw.get("meta"), (dict, list)) else str(raw.get("meta") or ""),
            now,
        )
        existing = conn.execute(
            f"SELECT id FROM {TABLE_PH_WORKOUTS} WHERE person_key = ? AND activity_type = ? "
            "AND start_ts = ? AND end_ts = ? AND source_key = ?",
            (person_key, activity, start_ts, end_ts, source_key),
        ).fetchone()
        if existing:
            conn.execute(
                f"UPDATE {TABLE_PH_WORKOUTS} SET duration_sec = ?, energy_kcal = ?, "
                "distance_m = ?, avg_mets = ?, indoor = ?, timezone = ?, source_name = ?, "
                "batch_id = ?, meta = ? WHERE id = ?",
                (values[4], values[5], values[6], values[7], values[8], values[9],
                 values[11], values[12], values[13], existing["id"]),
            )
            updated += 1
        else:
            conn.execute(
                f"INSERT INTO {TABLE_PH_WORKOUTS} "
                "(person_key,activity_type,start_ts,end_ts,duration_sec,energy_kcal,"
                "distance_m,avg_mets,indoor,timezone,source_key,source_name,batch_id,meta,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                values,
            )
            inserted += 1
    return inserted, updated, ignored


def ingest_batch(
    db_path: str,
    person_key: str,
    payload: Any,
    *,
    source_default: str = DEFAULT_SOURCE,
    defer_rollup: bool = False,
    rebuild: bool = True,
) -> dict:
    """批量幂等写入。payload 支持 list / {"samples":[...]} / 单条 dict。"""
    if isinstance(payload, list):
        raw_samples = payload
        workouts_raw = []
    elif isinstance(payload, dict):
        raw_samples = payload.get("samples")
        workouts_raw = payload.get("workouts") or []
        if raw_samples is None and workouts_raw:
            raw_samples = []
        elif raw_samples is None:
            raw_samples = [payload]
    else:
        return {"success": False, "error": "请求体需为 JSON 数组或对象"}

    if not isinstance(raw_samples, list):
        return {"success": False, "error": "samples 必须是数组"}
    if not isinstance(workouts_raw, list):
        return {"success": False, "error": "workouts 必须是数组"}

    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("BEGIN IMMEDIATE")
    inserted = updated = ignored = deduped = 0
    ignored_details: list[dict] = []
    affected: set[tuple[str, str]] = set()
    batch_id = hashlib.md5(
        (str(person_key) + now_str()).encode("utf-8")
    ).hexdigest()[:12]
    now = now_str()
    auto_metrics: list[str] = []
    try:
        metrics = load_metrics(conn)
        aliases = build_alias_index(metrics)
        before_keys = set(metrics)
        refs = load_metric_refs(conn)
        profile = _user_profile(conn, person_key)
        height_cm = _latest_metric_num(conn, person_key, "height")
        # 第一遍：规范化 + 计算 ref 状态，先不写库（覆盖删除要先看到整批的时间区间）
        norm_items: list[dict] = []
        for idx, raw in enumerate(raw_samples):
            if not isinstance(raw, dict):
                ignored += 1
                ignored_details.append({"index": idx, "reason": "not_object"})
                continue
            item, reason = _normalize_sample(raw, metrics, aliases, conn, source_default)
            if item is None:
                ignored += 1
                if len(ignored_details) < 20:
                    ignored_details.append({"index": idx, "reason": reason})
                continue
            # 正常范围状态：写入时按样本日期反推年龄 + 当前阈值算一次（规则改了不会自动重算）
            age_m = age_months_on(profile[2], item["date"])
            item["age_months"] = age_m
            ref = resolve_metric_ref(refs, item["metric_key"], profile[0], profile[1], age_m)
            if ref_is_per_day(ref):
                # 步数/锻炼/饮水这类按天累计指标：单个样本（增量）不判定，
                # 状态在日汇总（ph_daily）上按当天合计计算。
                ref_status, ref_ver = "", ""
            else:
                ref_status, ref_ver = status_for_metric(
                    item["metric_key"], item["value_num"], ref, height_cm
                )
            item["ref_status"] = ref_status
            item["ref_ver"] = ref_ver
            item["ref_checked_at"] = now if ref_status else ""
            norm_items.append(item)

        # 覆盖上传：按规则取本批最大区间，吸附库里边界后归档+删旧。
        # 必须在写库前做，本批样本才能干净写入；空批时 norm_items 为空，
        # _apply_ingest_replace 不会处理任何指标，不会误删。
        replace_actions = _apply_ingest_replace(
            conn, person_key, norm_items, batch_id, now, affected
        )

        # 第二遍：查重 + 写入
        for item in norm_items:
            existing = None
            if item["external_id"]:
                existing = conn.execute(
                    f"SELECT * FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
                    "AND external_id = ? ORDER BY id DESC LIMIT 1",
                    (person_key, item["metric_key"], item["external_id"]),
                ).fetchone()
            if existing is None:
                # 同一 (人, 指标, 来源, 开始时间) 只保留一行：
                # iOS 快捷指令反复上传「今日数据」时，未结束样本的 end_ts 会往后延，
                # 按 start 查重可以覆盖旧行而不是新增一行。
                existing = conn.execute(
                    f"SELECT * FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
                    "AND source_key = ? AND start_ts = ? ORDER BY end_ts DESC, id DESC LIMIT 1",
                    (person_key, item["metric_key"], item["source_key"], item["start_ts"]),
                ).fetchone()
            if existing:
                prev_end = int(existing["end_ts"] or 0)
                new_end = int(item["end_ts"] or 0)
                # 没有 external_id 时，较短的重传视为旧数据，不收缩已有区间
                if not item["external_id"] and new_end < prev_end:
                    deduped += 1
                    continue
                # 完全相同（end / 值 / 单位都没变）直接跳过，避免每次上传都写一遍
                if (new_end == prev_end
                        and item["value_num"] == existing["value_num"]
                        and item["value_text"] == existing["value_text"]
                        and (item["unit"] or "") == (existing["unit"] or "")):
                    deduped += 1
                    continue
                affected.add((item["metric_key"], existing["date"]))
                conn.execute(
                    f"UPDATE {TABLE_PH_SAMPLES} SET external_id = COALESCE(NULLIF(?, ''), external_id), "
                    "start_ts = ?, end_ts = ?, "
                    "duration_sec = ?, date = ?, age_months = ?, time_str = ?, value_num = ?, value_text = ?, "
                    "unit = ?, via_post = COALESCE(?, via_post), meta = ?, "
                    "ref_status = ?, ref_ver = ?, ref_checked_at = ? WHERE id = ?",
                    (item["external_id"], item["start_ts"], item["end_ts"],
                     item["duration_sec"], item["date"], item["age_months"], item["time_str"],
                     item["value_num"], item["value_text"], item["unit"],
                     item["via_post"], item["meta"],
                     item["ref_status"], item["ref_ver"], item["ref_checked_at"],
                     existing["id"]),
                )
                updated += 1
            else:
                conn.execute(
                    f"INSERT INTO {TABLE_PH_SAMPLES} "
                    "(person_key,metric_key,external_id,start_ts,end_ts,duration_sec,date,age_months,time_str,"
                    "value_num,value_text,unit,source_key,via_post,meta,"
                    "ref_status,ref_ver,ref_checked_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (person_key, item["metric_key"], item["external_id"],
                     item["start_ts"], item["end_ts"],
                     item["duration_sec"], item["date"], item["age_months"], item["time_str"],
                     item["value_num"], item["value_text"], item["unit"],
                     item["source_key"], item["via_post"], item["meta"],
                     item["ref_status"], item["ref_ver"], item["ref_checked_at"]),
                )
                inserted += 1
            affected.add((item["metric_key"], item["date"]))
            if item["duration_sec"] > 0:
                try:
                    cur = local_dt_from_ts(item["start_ts"]).date()
                    end_d = local_dt_from_ts(item["end_ts"]).date()
                    while cur <= end_d:
                        affected.add((item["metric_key"], cur.strftime("%Y-%m-%d")))
                        cur += timedelta(days=1)
                except Exception:
                    pass
        auto_metrics = sorted(set(metrics) - before_keys)
        w_ins = w_upd = w_ign = 0
        if workouts_raw:
            w_ins, w_upd, w_ign = _ingest_workouts(
                conn, person_key, workouts_raw, batch_id, source_default
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    dates_recomputed: list[str] = []
    rebuild_error = ""
    if rebuild and not defer_rollup and affected:
        dates = sorted({d for _, d in affected})
        metric_keys = sorted({m for m, _ in affected})
        try:
            rebuild_daily(
                db_path, person_key,
                start_date=dates[0], end_date=dates[-1],
                metric_keys=metric_keys, commit=True,
            )
            dates_recomputed = dates
        except Exception as exc:  # noqa: BLE001
            rebuild_error = str(exc)

    return {
        "success": True,
        "person_key": person_key,
        "batch_id": batch_id,
        "received": len(raw_samples),
        "inserted": inserted,
        "updated": updated,
        "ignored": ignored,
        "deduped": deduped,
        "ignored_details": ignored_details,
        "auto_metrics": auto_metrics,
        "replace_actions": replace_actions,
        "workouts_inserted": w_ins,
        "workouts_updated": w_upd,
        "workouts_ignored": w_ign,
        "dates_recomputed": dates_recomputed,
        "rebuild_error": rebuild_error,
    }


# --------------------------------------------------------------------------- #
#  日汇总                                                                      #
# --------------------------------------------------------------------------- #
def _iter_day_segments(row: dict):
    """区间按自然日切分，产出 (日期, 占比)。点数据产出一条占比 1。

    epoch 已经是「字面墙钟当 UTC」，直接用 UTC 字段切天，不需要偏移。
    """
    start_ts = int(row["start_ts"])
    end_ts = int(row["end_ts"])
    dur = max(0, int(row.get("duration_sec") or 0))
    if dur <= 0 or end_ts <= start_ts:
        yield str(row["date"]), 1.0
        return
    cur = start_ts
    guard = 0
    while cur < end_ts and guard < 4000:
        guard += 1
        local = local_dt_from_ts(cur)
        next_day = datetime(local.year, local.month, local.day) + timedelta(days=1)
        seg_end = min(end_ts, int(next_day.replace(tzinfo=timezone.utc).timestamp()))
        if seg_end <= cur:
            seg_end = end_ts
        yield local.strftime("%Y-%m-%d"), (seg_end - cur) / dur
        cur = seg_end


def _target_day(row: dict, metric: dict) -> str:
    rule = str(metric.get("day_rule") or "start")
    if rule != "end":
        return str(row["date"])
    try:
        return local_dt_from_ts(int(row["end_ts"] or row["start_ts"])).strftime("%Y-%m-%d")
    except Exception:
        return str(row["date"])


def _source_priority(metric: dict) -> list[str]:
    raw = str(metric.get("source_priority") or "")
    return [x.strip() for x in raw.split(",") if x.strip()]


def _merge_sources(
    metric: dict,
    source_stats: dict[str, dict],
) -> tuple[float | None, float | None, float | None, str, str]:
    """返回 (v_sum, v_sum_all, v_max_src, policy, src_json)。"""
    if not source_stats:
        return None, None, None, "", ""
    agg = str(metric.get("agg") or AGG_AVG)
    policy = str(metric.get("agg_policy") or AGG_POLICY_SUM)
    cumulative = agg in (AGG_SUM, AGG_BOOL_SUM, AGG_DURATION)

    if cumulative:
        vals = {src: float(st.get("sum") or 0.0) for src, st in source_stats.items()}
        sum_all = sum(vals.values())
        max_src = max(vals.values()) if vals else None
        if policy == AGG_POLICY_MAX_SOURCE:
            chosen = max_src
        elif policy == AGG_POLICY_PRIORITY:
            chosen = None
            for src in _source_priority(metric):
                if src in vals:
                    chosen = vals[src]
                    break
            if chosen is None:
                chosen = max_src
        elif policy == AGG_POLICY_AVG:
            chosen = sum_all / len(vals) if vals else None
        elif policy == AGG_POLICY_LAST:
            last_src = max(source_stats, key=lambda s: source_stats[s].get("last_ts") or -1)
            chosen = source_stats[last_src].get("last_val")
        elif policy == AGG_POLICY_MERGE:
            chosen = max_src
        else:
            chosen = sum_all
        src_json = json.dumps({k: round(v, 4) for k, v in vals.items()}, ensure_ascii=False)
        return chosen, sum_all, max_src, policy, src_json

    # 测量型：把所有来源的值放一起算
    if agg == AGG_COUNT:
        src_n = {src: float(st.get("n") or 0) for src, st in source_stats.items()}
        total = sum(src_n.values())
        return (total, None, max(src_n.values()) if src_n else None, policy,
                json.dumps(src_n, ensure_ascii=False))
    all_vals: list[float] = []
    for st in source_stats.values():
        all_vals.extend(st.get("vals") or [])
    if not all_vals:
        return None, None, None, policy, ""
    src_means: dict[str, float] = {}
    for src, st in source_stats.items():
        vs = st.get("vals") or []
        if vs:
            src_means[src] = sum(vs) / len(vs)
    max_src = max(src_means.values()) if src_means else None
    v_avg = sum(all_vals) / len(all_vals)
    v_min = min(all_vals)
    v_max = max(all_vals)
    last_src = max(source_stats, key=lambda s: source_stats[s].get("last_ts") or -1)
    v_last = source_stats[last_src].get("last_val")
    first_src = min(source_stats, key=lambda s: source_stats[s].get("first_ts") or 10 ** 18)
    v_first = source_stats[first_src].get("first_val")

    if policy == AGG_POLICY_LAST or agg == AGG_LAST:
        chosen = v_last
    elif agg == AGG_MIN:
        chosen = v_min
    elif agg == AGG_MAX:
        chosen = v_max
    elif agg == AGG_COUNT:
        chosen = float(sum(st.get("n") or 0 for st in source_stats.values()))
    elif agg == AGG_FIRST:
        chosen = v_first
    else:
        chosen = v_avg
    src_json = json.dumps({k: round(v, 4) for k, v in src_means.items()}, ensure_ascii=False)
    return chosen, None, max_src, policy, src_json


def _build_daily_for_metric(
    metric: dict,
    rows: list[dict],
    start_date: str,
    end_date: str,
) -> list[dict]:
    agg = str(metric.get("agg") or AGG_AVG)
    metric_key = metric["metric_key"]

    # 防御性去重：同一 (来源, start) 只保留 end 最大的一行，
    # 兜住旧版本/手工导入留下的重复（正常 ingest 已按 start 覆盖）。
    best: dict[tuple[str, int], dict] = {}
    for row in rows:
        key = (str(row.get("source_key") or ""), int(row.get("start_ts") or 0))
        prev = best.get(key)
        if prev is None:
            best[key] = row
            continue
        if (int(row.get("end_ts") or 0), int(row.get("id") or 0)) > (
            int(prev.get("end_ts") or 0), int(prev.get("id") or 0)
        ):
            best[key] = row
    rows = list(best.values())

    # 睡眠：按夜间阶段合并，选分期最全的来源，避免 inBed 与 asleep 重复
    if metric_key == "sleep" or (agg == AGG_DURATION and str(metric.get("value_type")) == "text"):
        per_day: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
        counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for row in rows:
            day = _target_day(row, metric)
            if not (start_date <= day <= end_date):
                continue
            src = row.get("source_key") or "unknown"
            stage = str(row.get("value_text") or "").strip()
            minutes = max(0.0, float(row.get("duration_sec") or 0) / 60.0)
            if not stage:
                # 只有总时长的单段睡眠（华为 / 小米 / 三星等）：value 即分钟数，按 asleep 计
                if row.get("value_num") is None:
                    stage = "unknown"
                else:
                    stage = "asleep"
                    minutes = max(0.0, float(row.get("value_num") or 0))
            if minutes <= 0:
                continue
            per_day[day][src][stage] += minutes
            counts[day][src] += 1
        out = []
        for day, srcs in per_day.items():
            chosen = None
            best = -1.0
            for src, stages in srcs.items():
                score = sum(1 for st in stages if st not in ("in_bed", "inbed", "awake")) + counts[day][src] / 1000.0
                if score > best:
                    best, chosen = score, src
            if chosen is None:
                continue
            stages = srcs[chosen]
            in_bed = float(stages.get("in_bed", stages.get("inbed", 0.0)))
            asleep = float(sum(v for k, v in stages.items() if k in ("asleep", "core", "deep", "rem")))
            extra = {
                "in_bed_min": round(in_bed, 1),
                "asleep_min": round(asleep, 1),
                "core_min": round(stages.get("core", 0.0), 1),
                "deep_min": round(stages.get("deep", 0.0), 1),
                "rem_min": round(stages.get("rem", 0.0), 1),
                "awake_min": round(stages.get("awake", 0.0), 1),
            }
            out.append({
                "date": day, "n": int(counts[day][chosen]),
                "v_sum": asleep, "v_sum_all": None, "v_max_src": None,
                "v_avg": None, "v_min": None, "v_max": None,
                "v_first": None, "v_last": None, "v_text": "",
                "extra": json.dumps(extra, ensure_ascii=False),
                "covered_sec": int(in_bed * 60),
                "src_json": json.dumps({chosen: round(asleep, 1)}, ensure_ascii=False),
                "policy": AGG_POLICY_MERGE,
                "flags": "multi_source" if len(srcs) > 1 else "",
            })
        return out

    days: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(lambda: {
        "sum": 0.0, "n": 0, "durs": 0, "vals": [], "last_ts": -1,
        "last_val": None, "first_ts": 10 ** 18, "first_val": None, "text": "",
        "long": 0,
    }))
    for row in rows:
        src = row.get("source_key") or "unknown"
        dur = int(row.get("duration_sec") or 0)
        val = _to_float(row.get("value_num"))
        text = str(row.get("value_text") or "").strip()
        if agg in (AGG_SUM, AGG_BOOL_SUM, AGG_DURATION) and dur > 0:
            segments = list(_iter_day_segments(row))
            base = float(val or 0.0) if agg != AGG_DURATION else max(0.0, dur / 60.0)
            for day, frac in segments:
                st = days[day][src]
                st["sum"] += base * frac
                st["durs"] += int(dur * frac)
                st["n"] += 1
                if dur >= 3600:
                    st["long"] += 1
                if int(row["start_ts"]) > st["last_ts"]:
                    st["last_ts"] = int(row["start_ts"])
                    st["last_val"] = val
                if int(row["start_ts"]) < st["first_ts"]:
                    st["first_ts"] = int(row["start_ts"])
                    st["first_val"] = val
                if text:
                    st["text"] = text
        else:
            day = _target_day(row, metric)
            if not (start_date <= day <= end_date):
                continue
            st = days[day][src]
            st["n"] += 1
            if val is not None:
                st["vals"].append(float(val))
                st["sum"] += float(val)
            if text:
                st["text"] = text
            if int(row["start_ts"]) >= st["last_ts"]:
                st["last_ts"] = int(row["start_ts"])
                st["last_val"] = val if val is not None else text
            if int(row["start_ts"]) <= st["first_ts"]:
                st["first_ts"] = int(row["start_ts"])
                st["first_val"] = val if val is not None else text

    out = []
    for day, srcs in days.items():
        if not (start_date <= day <= end_date):
            continue
        v_sum, sum_all, max_src, policy, src_json = _merge_sources(metric, srcs)
        all_vals = [v for st in srcs.values() for v in (st.get("vals") or [])]
        v_avg = sum(all_vals) / len(all_vals) if all_vals else None
        v_min = min(all_vals) if all_vals else None
        v_max = max(all_vals) if all_vals else None
        last_src = max(srcs, key=lambda s: srcs[s].get("last_ts") or -1) if srcs else None
        v_last = srcs[last_src].get("last_val") if last_src else None
        first_src = min(srcs, key=lambda s: srcs[s].get("first_ts") or 10 ** 18) if srcs else None
        v_first = srcs[first_src].get("first_val") if first_src else None
        v_text = ""
        for st in srcs.values():
            if st.get("text"):
                v_text = st["text"]
        covered = 0
        if max_src is not None and agg in (AGG_SUM, AGG_BOOL_SUM, AGG_DURATION):
            # 取与最大值同源的覆盖时长（找不到就取总时长）
            for st in srcs.values():
                if abs(float(st.get("sum") or 0) - float(max_src)) < 1e-9:
                    covered = int(st.get("durs") or 0)
                    break
            if not covered:
                covered = int(sum(st.get("durs") or 0 for st in srcs.values()))
        flags = []
        if len(srcs) > 1:
            flags.append("multi_source")
        if any((st.get("long") or 0) > 0 for st in srcs.values()):
            flags.append("long_interval")
        out.append({
            "date": day,
            "n": int(sum(st.get("n") or 0 for st in srcs.values())),
            "v_sum": v_sum, "v_sum_all": sum_all, "v_max_src": max_src,
            "v_avg": v_avg, "v_min": v_min, "v_max": v_max,
            "v_first": v_first, "v_last": v_last, "v_text": v_text,
            "extra": "",
            "covered_sec": covered,
            "src_json": src_json,
            "policy": policy,
            "flags": ",".join(flags),
        })
    return out


def _shift_date(day: str, delta: int) -> str:
    try:
        return (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=delta)).strftime("%Y-%m-%d")
    except ValueError:
        return day


def rebuild_daily(
    db_path: str,
    person_key: str,
    start_date: str | None = None,
    end_date: str | None = None,
    metric_keys: Iterable[str] | None = None,
    *,
    commit: bool = True,
) -> dict:
    """按日期范围重算 ph_daily。只删该范围的派生行，不碰 ph_samples。"""
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        metrics = load_metrics(conn)
        if not start_date or not end_date:
            rng = conn.execute(
                f"SELECT MIN(date), MAX(date) FROM {TABLE_PH_SAMPLES} WHERE person_key = ?",
                (person_key,),
            ).fetchone()
            start_date = start_date or (rng[0] if rng else None)
            end_date = end_date or (rng[1] if rng else None)
        if not start_date or not end_date:
            return {"success": True, "days": 0, "metrics": 0}
        keys = [k for k in (metric_keys or metrics.keys()) if k in metrics]
        refs = load_metric_refs(conn)
        profile = _user_profile(conn, person_key)
        height_cm = _latest_metric_num(conn, person_key, "height")
        now = now_str()
        removed = written = 0
        for key in keys:
            metric = metrics[key]
            conn.execute(
                f"DELETE FROM {TABLE_PH_DAILY} WHERE person_key = ? AND metric_key = ? "
                "AND date >= ? AND date <= ?",
                (person_key, key, start_date, end_date),
            )
            rows = conn.execute(
                f"SELECT * FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
                "AND date >= ? AND date <= ?",
                (person_key, key, _shift_date(start_date, -8), end_date),
            ).fetchall()
            if not rows:
                continue
            built = _build_daily_for_metric(metric, [dict(r) for r in rows], start_date, end_date)
            for d in built:
                # 按天判定的指标：拿当天合计（policy 已选定来源）去比阈值；
                # 其它指标日汇总不承载状态，保持空。
                ref = resolve_metric_ref(
                    refs, key, profile[0], profile[1],
                    age_months_on(profile[2], d["date"]),
                )
                if ref_is_per_day(ref) and d.get("v_sum") is not None:
                    status, ver = daily_ref_status(key, d["v_sum"], ref, height_cm)
                else:
                    status, ver = "", ""
                conn.execute(
                    f"INSERT OR REPLACE INTO {TABLE_PH_DAILY} "
                    "(person_key,metric_key,date,n,v_sum,v_sum_all,v_max_src,v_avg,v_min,"
                    "v_max,v_first,v_last,v_text,extra,covered_sec,src_json,policy,flags,"
                    "ref_status,ref_ver,ref_checked_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (person_key, key, d["date"], d["n"], d["v_sum"], d["v_sum_all"],
                     d["v_max_src"], d["v_avg"], d["v_min"], d["v_max"], d["v_first"],
                     d["v_last"], d["v_text"], d["extra"], d["covered_sec"],
                     d["src_json"], d["policy"], d["flags"],
                     status, ver, now if status else "", now),
                )
                written += 1
            removed += 1
        if commit:
            conn.commit()
        return {"success": True, "from": start_date, "to": end_date,
                "metrics": removed, "rows": written}
    finally:
        conn.close()


def rebuild_ref_status(
    db_path: str,
    *,
    person: str | None = None,
    metric: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    scope: str = "stale",
    refresh_age: bool = False,
    progress=None,
) -> dict:
    """按当前档案/阈值重算 ph_samples.ref_status。

    scope:
      · stale（默认）：只更新「状态/指纹与当前规则不一致」的行
      · empty        ：只补 ref_status='' 的历史行
      · all          ：扫描范围内全部行（内容没变也不重复写）

    refresh_age=True 时同时按 user.birth_date + 样本 date 重算 age_months
    （“年龄维护”用），再按新年龄重算状态。
    只写 age_months/ref_status/ref_ver/ref_checked_at，不动原始值、不重建日汇总。
    """
    scope = str(scope or "stale").strip().lower()
    if scope not in ("stale", "empty", "all"):
        scope = "stale"
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    write_conn = open_db(db_path)
    try:
        refs = load_metric_refs(conn)
        users = {r["person_key"]: dict(r) for r in conn.execute(f"SELECT * FROM {TABLE_PH_USERS}")}
        heights = {pk: _latest_metric_num(conn, pk, "height") for pk in users}
        where: list[str] = []
        args: list[Any] = []
        if person:
            where.append("person_key = ?")
            args.append(str(person))
        if metric:
            where.append("metric_key = ?")
            args.append(str(metric))
        if start_date:
            where.append("date >= ?")
            args.append(str(start_date)[:10])
        if end_date:
            where.append("date <= ?")
            args.append(str(end_date)[:10])
        if scope == "empty":
            where.append("(ref_status IS NULL OR ref_status = '')")
        base = (
            f"SELECT id,person_key,metric_key,value_num,date,age_months,ref_status,ref_ver "
            f"FROM {TABLE_PH_SAMPLES}"
        )
        if where:
            base += " WHERE " + " AND ".join(where)
        total = int(conn.execute(f"SELECT COUNT(*) AS n FROM ({base})", tuple(args)).fetchone()["n"])
        done = updated = skipped = age_updated = 0
        force = scope == "all"  # 全量重算 = 每行都重写，不因结果相同而跳过
        now = now_str()
        batch: list[tuple] = []
        for row in conn.execute(base, tuple(args)):
            pk = str(row["person_key"])
            mk = str(row["metric_key"])
            u = users.get(pk) or {}
            old_age = row["age_months"]
            age_m = old_age
            if (refresh_age and u.get("birth_date")) or age_m is None:
                age_m = age_months_on(u.get("birth_date"), row["date"])
            if age_m != old_age:
                age_updated += 1
            ref = resolve_metric_ref(refs, mk, u.get("gender", ""), u.get("lifestage", ""), age_m)
            if ref_is_per_day(ref):
                # 这些指标的样本只是当天增量/片段，状态统一记在 ph_daily 上
                status, ver = "", ""
            else:
                status, ver = status_for_metric(mk, row["value_num"], ref, heights.get(pk))
            done += 1
            old_status = str(row["ref_status"] or "")
            if (not force and status == old_status and ver == str(row["ref_ver"] or "")
                    and age_m == old_age):
                skipped += 1
                continue
            batch.append((age_m, status, ver, now if status else "", row["id"]))
            updated += 1
            if len(batch) >= 2000:
                write_conn.executemany(
                    f"UPDATE {TABLE_PH_SAMPLES} SET age_months = ?, ref_status = ?, ref_ver = ?, "
                    "ref_checked_at = ? WHERE id = ?",
                    batch,
                )
                write_conn.commit()
                batch = []
                if progress:
                    progress(updated, total)
        if batch:
            write_conn.executemany(
                f"UPDATE {TABLE_PH_SAMPLES} SET age_months = ?, ref_status = ?, ref_ver = ?, "
                "ref_checked_at = ? WHERE id = ?",
                batch,
            )
            write_conn.commit()
        # —— 日汇总状态：per_day 指标按当天合计重算（样本级状态已在上面清空） ——
        dwhere: list[str] = []
        dargs: list[Any] = []
        if person:
            dwhere.append("person_key = ?")
            dargs.append(str(person))
        if metric:
            dwhere.append("metric_key = ?")
            dargs.append(str(metric))
        if start_date:
            dwhere.append("date >= ?")
            dargs.append(str(start_date)[:10])
        if end_date:
            dwhere.append("date <= ?")
            dargs.append(str(end_date)[:10])
        if scope == "empty":
            dwhere.append("(ref_status IS NULL OR ref_status = '')")
        dbase = (
            f"SELECT person_key,metric_key,date,v_sum,ref_status,ref_ver "
            f"FROM {TABLE_PH_DAILY}"
        )
        if dwhere:
            dbase += " WHERE " + " AND ".join(dwhere)
        daily_total = int(
            conn.execute(f"SELECT COUNT(*) AS n FROM ({dbase})", tuple(dargs)).fetchone()["n"]
        )
        daily_updated = 0
        dbatch: list[tuple] = []
        for row in conn.execute(dbase, tuple(dargs)):
            pk = str(row["person_key"])
            mk = str(row["metric_key"])
            u = users.get(pk) or {}
            ref = resolve_metric_ref(
                refs, mk, u.get("gender", ""), u.get("lifestage", ""),
                age_months_on(u.get("birth_date"), row["date"]),
            )
            if ref_is_per_day(ref) and row["v_sum"] is not None:
                status, ver = daily_ref_status(mk, row["v_sum"], ref, heights.get(pk))
            else:
                status, ver = "", ""
            old_status = str(row["ref_status"] or "")
            if (not force and status == old_status and ver == str(row["ref_ver"] or "")):
                continue
            dbatch.append((status, ver, now if status else "", pk, mk, row["date"]))
            daily_updated += 1
            if len(dbatch) >= 2000:
                write_conn.executemany(
                    f"UPDATE {TABLE_PH_DAILY} SET ref_status = ?, ref_ver = ?, "
                    "ref_checked_at = ? WHERE person_key = ? AND metric_key = ? AND date = ?",
                    dbatch,
                )
                write_conn.commit()
                dbatch = []
        if dbatch:
            write_conn.executemany(
                f"UPDATE {TABLE_PH_DAILY} SET ref_status = ?, ref_ver = ?, "
                "ref_checked_at = ? WHERE person_key = ? AND metric_key = ? AND date = ?",
                dbatch,
            )
            write_conn.commit()
        if progress:
            progress(updated, total)
        return {
            "success": True, "scope": scope,
            "from": start_date or "", "to": end_date or "",
            "person": person or "", "metric": metric or "",
            "total": total, "updated": updated, "skipped": skipped,
            "daily_total": daily_total, "daily_updated": daily_updated,
            "age_updated": age_updated, "refresh_age": bool(refresh_age),
            "force": force,
        }
    finally:
        conn.close()
        write_conn.close()


def dedupe_samples(
    db_path: str,
    person_key: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict:
    """清理历史重复：同一 (人, 指标, 来源, start_ts) 只保留 end_ts 最大的一行。

    正常 ingest 已按 start 覆盖；这个函数用于兜住旧版本/手工导入留下的重复。
    """
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    where = ["1=1"]
    args: list[Any] = []
    if person_key:
        where.append("person_key = ?")
        args.append(person_key)
    if start_date:
        where.append("date >= ?")
        args.append(start_date)
    if end_date:
        where.append("date <= ?")
        args.append(end_date)
    deleted = 0
    group_count = 0
    affected: set[tuple[str, str, str]] = set()
    try:
        groups = conn.execute(
            f"SELECT person_key, metric_key, source_key, start_ts, COUNT(*) AS c "
            f"FROM {TABLE_PH_SAMPLES} WHERE {' AND '.join(where)} "
            "GROUP BY person_key, metric_key, source_key, start_ts HAVING c > 1",
            tuple(args),
        ).fetchall()
        group_count = len(groups)
        for g in groups:
            rows = conn.execute(
                f"SELECT id, date FROM {TABLE_PH_SAMPLES} WHERE person_key = ? "
                "AND metric_key = ? AND source_key = ? AND start_ts = ? "
                "ORDER BY end_ts DESC, id DESC",
                (g["person_key"], g["metric_key"], g["source_key"], g["start_ts"]),
            ).fetchall()
            if not rows:
                continue
            for r in rows[1:]:
                conn.execute(f"DELETE FROM {TABLE_PH_SAMPLES} WHERE id = ?", (r["id"],))
                deleted += 1
                affected.add((g["person_key"], g["metric_key"], r["date"]))
            affected.add((g["person_key"], g["metric_key"], rows[0]["date"]))
        conn.commit()
    finally:
        conn.close()

    if affected:
        by_metric: dict[tuple[str, str], list[str]] = defaultdict(list)
        for p, m, d in affected:
            by_metric[(p, m)].append(d)
        for (p, m), days in by_metric.items():
            try:
                rebuild_daily(db_path, p, min(days), max(days), [m])
            except Exception:
                pass
    return {
        "success": True,
        "groups": group_count,
        "deleted": deleted,
        "rebuilt_dates": len(affected),
    }


# --------------------------------------------------------------------------- #
#  查询                                                                        #
# --------------------------------------------------------------------------- #
def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _range(params: dict, default_days: int = 7) -> tuple[str, str]:
    end = str(params.get("to") or params.get("end") or params.get("date") or "").strip()
    start = str(params.get("from") or params.get("start") or "").strip()
    if not end:
        end = _today()
    if not start:
        # days=N：最近 N 天（截至 end，默认今天）——给「最新 N 日」这类固定 URL 用；
        # 显式 from 优先，与既有 from/to 调用方完全兼容。
        days = 0
        try:
            days = int(str(params.get("days") or "0").strip() or 0)
        except (TypeError, ValueError):
            days = 0
        span = days if days > 0 else default_days
        span = min(max(1, span), 36500)
        try:
            start = (datetime.strptime(end[:10], "%Y-%m-%d") - timedelta(days=span - 1)).strftime("%Y-%m-%d")
        except (ValueError, OverflowError):
            start = end
    return start[:10], end[:10]


def _person(conn: sqlite3.Connection, params: dict) -> str:
    person = str(params.get("person") or params.get("person_key") or "").strip()
    if person:
        return person
    rows = conn.execute(f"SELECT person_key FROM {TABLE_PH_USERS} WHERE enabled = 1 ORDER BY id").fetchall()
    if len(rows) == 1:
        return rows[0]["person_key"]
    raise ValueError("person 必填（存在多个用户）")


def _metric_keys(conn: sqlite3.Connection, params: dict, *, card_only: bool = False) -> list[str]:
    raw = str(params.get("metrics") or params.get("metric") or "").strip()
    if raw:
        metrics = load_metrics(conn)
        aliases = build_alias_index(metrics)
        return [
            resolve_metric(x, metrics, aliases) or x
            for x in raw.replace("，", ",").split(",") if x.strip()
        ]
    where = ["enabled = 1"]
    if card_only:
        where.append("card_enabled = 1")
    rows = conn.execute(
        f"SELECT metric_key FROM {TABLE_PH_METRICS} WHERE {' AND '.join(where)} ORDER BY sort_order, metric_key"
    ).fetchall()
    return [r["metric_key"] for r in rows]


def _metric_map(conn: sqlite3.Connection) -> dict[str, dict]:
    return load_metrics(conn)


def _daily_rows(
    conn: sqlite3.Connection, person: str, keys: list[str], start: str, end: str
) -> list[dict]:
    if not keys:
        return []
    placeholders = ",".join("?" for _ in keys)
    rows = conn.execute(
        f"SELECT * FROM {TABLE_PH_DAILY} WHERE person_key = ? AND date >= ? AND date <= ? "
        f"AND metric_key IN ({placeholders}) ORDER BY date", (person, start, end, *keys),
    ).fetchall()
    return [dict(r) for r in rows]


def _daily_map(rows: list[dict]) -> dict[str, dict[str, dict]]:
    out: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in rows:
        out[r["metric_key"]][r["date"]] = r
    return out


def _date_list(start: str, end: str) -> list[str]:
    try:
        a = datetime.strptime(start, "%Y-%m-%d")
        b = datetime.strptime(end, "%Y-%m-%d")
    except ValueError:
        return []
    out = []
    while a <= b and len(out) < 3660:
        out.append(a.strftime("%Y-%m-%d"))
        a += timedelta(days=1)
    return out


def _agg_values(values: list[float], agg: str) -> float | None:
    if not values:
        return None
    if agg == AGG_MAX:
        return max(values)
    if agg == AGG_MIN:
        return min(values)
    if agg == AGG_COUNT:
        return float(len(values))
    if agg in (AGG_LAST, AGG_FIRST):
        return values[-1] if agg == AGG_LAST else values[0]
    if agg == AGG_SUM or agg == AGG_DURATION or agg == AGG_BOOL_SUM:
        return sum(values)
    return sum(values) / len(values)


def _user_snapshot(
    conn: sqlite3.Connection, user: dict, days: int, end: str
) -> dict:
    person = str(user.get("person_key") or "")
    name = str(user.get("name") or person)
    gender = str(user.get("gender") or "")
    lifestage = str(user.get("lifestage") or "")
    end = end or _today()
    start = (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=max(1, days) - 1)).strftime("%Y-%m-%d")
    metrics = _metric_map(conn)
    keys = [k for k, m in metrics.items() if m.get("enabled") and m.get("card_enabled")]
    dmap = _daily_map(_daily_rows(conn, person, keys, start, end))
    dates = _date_list(start, end)
    used_keys = [k for k in keys if k in dmap]
    meta = {k: {"title": metrics[k]["title"], "unit": metrics[k]["unit"],
                "agg": metrics[k]["agg"], "decimals": metrics[k]["decimals"]} for k in used_keys}
    values = {}
    for k in used_keys:
        vals = []
        for d in dates:
            r = dmap[k].get(d)
            v = r.get("v_sum") if r else None
            vals.append(round(float(v), 4) if v is not None else None)
        values[k] = vals
    refs = load_metric_refs(conn)
    per_day = per_day_metric_keys(refs)
    latest = {}
    for k in used_keys:
        if k in per_day:
            # 按天判定：最新值/状态都取最近一个有数据的日汇总，而不是最后一条增量样本
            drow = None
            for day in reversed(dates):
                r = dmap[k].get(day)
                if r and r.get("v_sum") is not None:
                    drow = r
                    break
            if drow:
                age_m = age_months_on(user.get("birth_date"), drow["date"])
                ref = resolve_metric_ref(refs, k, gender, lifestage, age_m)
                status = str(drow.get("ref_status") or "")
                latest[k] = {
                    "value": drow["v_sum"],
                    "at": f"{drow['date']} 全天",
                    "ts": None, "unit": metrics[k]["unit"],
                    "status": status,
                    "stale": bool(status and _ref_ver(ref) and str(drow.get("ref_ver") or "") != _ref_ver(ref)),
                    "ref": _ref_payload(ref),
                    "daily": True,
                }
                continue
        row = conn.execute(
            f"SELECT value_num,value_text,start_ts,date,age_months,time_str,unit,"
            f"ref_status,ref_ver FROM {TABLE_PH_SAMPLES} "
            "WHERE person_key = ? AND metric_key = ? ORDER BY start_ts DESC LIMIT 1",
            (person, k),
        ).fetchone()
        if row:
            age_m = row["age_months"]
            if age_m is None:
                age_m = age_months_on(user.get("birth_date"), row["date"])
            ref = resolve_metric_ref(refs, k, gender, lifestage, age_m)
            status = str(row["ref_status"] or "")
            stale = bool(status and _ref_ver(ref) and str(row["ref_ver"] or "") != _ref_ver(ref))
            latest[k] = {
                "value": row["value_num"] if row["value_num"] is not None else row["value_text"],
                "at": f"{row['date']} {row['time_str']}",
                "ts": row["start_ts"], "unit": row["unit"] or metrics[k]["unit"],
                "status": status,
                "stale": stale,
                "ref": _ref_payload(ref),
            }
    loc = conn.execute(
        f"SELECT province,city,district,lon,lat,date,time_str FROM {TABLE_PH_SAMPLES} "
        "WHERE person_key = ? AND loc_status = ? AND lon IS NOT NULL "
        "ORDER BY start_ts DESC LIMIT 1", (person, LOC_OK),
    ).fetchone()
    cities = conn.execute(
        f"SELECT city, COUNT(DISTINCT date) AS days FROM {TABLE_PH_SAMPLES} "
        "WHERE person_key = ? AND date >= ? AND date <= ? AND city <> '' AND loc_status = ? "
        "GROUP BY city ORDER BY days DESC", (person, start, end, LOC_OK),
    ).fetchall()
    counts = conn.execute(
        f"SELECT COUNT(*) AS n, COUNT(DISTINCT date) AS days FROM {TABLE_PH_SAMPLES} "
        "WHERE person_key = ? AND date >= ? AND date <= ?", (person, start, end),
    ).fetchone()
    last_ts = conn.execute(
        f"SELECT MAX(start_ts) AS ts FROM {TABLE_PH_SAMPLES} WHERE person_key = ?", (person,)
    ).fetchone()
    return {
        "person_key": person,
        "name": name,
        "updated_at": now_str(),
        "last_sample_at": (f"{loc['date']} {loc['time_str']}" if loc else ""),
        "last_sample_ts": last_ts["ts"] if last_ts else None,
        "range": dates,
        "metrics": meta,
        "values": values,
        "latest": latest,
        "location": ({
            "province": loc["province"], "city": loc["city"], "district": loc["district"],
            "lon": loc["lon"], "lat": loc["lat"], "at": f"{loc['date']} {loc['time_str']}",
        } if loc else None),
        "cities_7d": [{"city": r["city"], "days": r["days"]} for r in cities],
        "counts": {
            "samples_7d": int(counts["n"] if counts else 0),
            "metrics": len(used_keys),
            "days_with_data": int(counts["days"] if counts else 0),
        },
        "gender": gender,
        "lifestage": lifestage,
        "birth_date": str(user.get("birth_date") or ""),
    }


def person_snapshot(db_path: str, person_key: str, days: int = 7) -> dict:
    """实体用的 7 天快照。"""
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        u = conn.execute(f"SELECT * FROM {TABLE_PH_USERS} WHERE person_key = ?", (person_key,)).fetchone()
        if not u:
            return {}
        return _user_snapshot(conn, dict(u), days, _today())
    finally:
        conn.close()


def _q_users(conn: sqlite3.Connection, params: dict) -> dict:
    # 查询接口永不返回 token；token 只由 /ph/users?with_token=1（同源管理页）提供
    return {"users": list_users_from_conn(conn, with_token=False)}


def list_users_from_conn(conn: sqlite3.Connection, *, with_token: bool = False) -> list[dict]:
    out = []
    for r in conn.execute(f"SELECT * FROM {TABLE_PH_USERS} ORDER BY id"):
        d = dict(r)
        if not with_token:
            d.pop("token", None)
        out.append(d)
    return out


def _q_metrics(conn: sqlite3.Connection, params: dict) -> dict:
    where = []
    args: list[Any] = []
    if params.get("category"):
        where.append("category = ?")
        args.append(str(params["category"]))
    if params.get("enabled") not in (None, "", "all"):
        where.append("enabled = ?")
        args.append(1 if str(params["enabled"]) in ("1", "true") else 0)
    sql = f"SELECT * FROM {TABLE_PH_METRICS}"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY sort_order, metric_key"
    return {"metrics": [dict(r) for r in conn.execute(sql, tuple(args))]}


def _q_overview(conn: sqlite3.Connection, params: dict) -> dict:
    days = int(params.get("days") or 7)
    end = str(params.get("to") or _today())[:10]
    users = conn.execute(f"SELECT * FROM {TABLE_PH_USERS} WHERE enabled = 1 ORDER BY id").fetchall()
    person = str(params.get("person") or "").strip()
    if person:
        users = [u for u in users if u["person_key"] == person]
    out = []
    for u in users:
        out.append(_user_snapshot(conn, dict(u), days, end))
    last = conn.execute(
        f"SELECT MAX(start_ts) AS ts FROM {TABLE_PH_SAMPLES}"
    ).fetchone()
    return {"users": out, "last_ingest_ts": last["ts"] if last else None}


def _q_daily(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params)
    keys = _metric_keys(conn, params)
    metrics = _metric_map(conn)
    rows = _daily_rows(conn, person, keys, start, end)
    grouped = _daily_map(rows)
    explicit = bool(str(params.get("metric") or params.get("metrics") or "").strip())
    series = []
    for k in keys:
        if not explicit and k not in grouped:
            continue
        if k not in grouped and k not in metrics:
            continue
        points = []
        for d in _date_list(start, end):
            r = grouped.get(k, {}).get(d)
            if r:
                points.append({
                    "date": d, "value": r.get("v_sum"), "sum_all": r.get("v_sum_all"),
                    "max_src": r.get("v_max_src"), "n": r.get("n"),
                })
            elif params.get("fill") in ("1", "true"):
                points.append({"date": d, "value": None})
        series.append({
            "metric": k,
            "title": metrics.get(k, {}).get("title", k),
            "unit": metrics.get(k, {}).get("unit", ""),
            "agg": metrics.get(k, {}).get("agg", ""),
            "points": points,
        })
    return {"person": person, "from": start, "to": end, "series": series}


_TREND_BUCKETS = ("year", "month", "day", "hour")
_TREND_AGGS = ("sum", "avg", "min", "max", "count", "first", "last")


def _trend_default_agg(metric: dict) -> str:
    """趋势聚合的默认口径：按指标自身 agg 映射到桶级聚合。"""
    agg = str((metric or {}).get("agg") or "avg").strip().lower()
    if agg in ("sum", "bool_sum"):
        return "sum"
    if agg == "duration":
        # 年/月看「平均每晚」比总量更有意义；要总量显式传 agg=sum
        return "avg"
    if agg in _TREND_AGGS:
        return agg
    return "avg"


def _month_end(day: str) -> str:
    try:
        d = datetime.strptime(str(day)[:10], "%Y-%m-%d")
    except ValueError:
        return str(day)[:10]
    nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return (nxt - timedelta(days=1)).strftime("%Y-%m-%d")


def _trend_range(conn: sqlite3.Connection, person: str, params: dict, bucket: str) -> tuple[str, str]:
    """解析趋势范围：from/to > date > year/month > days > 最近有数据的区间。"""
    start_raw = str(params.get("from") or params.get("start") or "").strip()
    end_raw = str(params.get("to") or params.get("end") or "").strip()
    if start_raw or end_raw:
        return _range(params, default_days=7)
    date = str(params.get("date") or "").strip()[:10]
    if date:
        return date, date
    year = str(params.get("year") or "").strip()
    month = str(params.get("month") or "").strip()
    try:
        y = int(year) if year else 0
        m = int(month) if month else 0
    except (TypeError, ValueError):
        y = m = 0
    if bucket in ("month", "day") and y and m:
        s = f"{y:04d}-{m:02d}-01"
        return s, _month_end(s)
    if y:
        return f"{y:04d}-01-01", f"{y:04d}-12-31"
    if params.get("days"):
        return _range(params, default_days=7)
    rng = conn.execute(
        f"SELECT MIN(date), MAX(date) FROM {TABLE_PH_DAILY} WHERE person_key = ?", (person,)
    ).fetchone()
    if not rng or not rng[0] or not rng[1]:
        return _today(), _today()
    dmin, dmax = str(rng[0])[:10], str(rng[1])[:10]
    if bucket == "year":
        return dmin, dmax
    if bucket == "month":
        return f"{dmax[:4]}-01-01", f"{dmax[:4]}-12-31"
    if bucket == "day":
        s = f"{dmax[:7]}-01"
        return s, _month_end(s)
    return dmax, dmax


def _trend_bucket_keys(start: str, end: str, bucket: str) -> list[str]:
    """fill=1 时补齐空桶的 key 列表（时间升序）。"""
    if bucket == "year":
        try:
            a, b = int(start[:4]), int(end[:4])
        except (TypeError, ValueError):
            return []
        return [str(y) for y in range(a, b + 1)]
    if bucket == "month":
        out: list[str] = []
        try:
            a = datetime.strptime(start[:7] + "-01", "%Y-%m-%d")
            b = datetime.strptime(end[:7] + "-01", "%Y-%m-%d")
        except ValueError:
            return out
        while a <= b and len(out) < 3660:
            out.append(a.strftime("%Y-%m"))
            a = (a.replace(day=28) + timedelta(days=4)).replace(day=1)
        return out
    if bucket == "day":
        return _date_list(start[:10], end[:10])
    if start[:10] == end[:10]:
        return [f"{start[:10]} {h:02d}" for h in range(24)]
    out = []
    try:
        d = datetime.strptime(start[:10], "%Y-%m-%d")
        last = datetime.strptime(end[:10], "%Y-%m-%d")
    except ValueError:
        return out
    while d <= last and len(out) < 20000:
        out.extend(f"{d.strftime('%Y-%m-%d')} {h:02d}" for h in range(24))
        d += timedelta(days=1)
    return out


def _trend_label(bucket: str, key: str, multi_day: bool) -> str:
    if bucket == "year":
        return key
    if bucket == "month":
        try:
            return f"{int(key[5:7])}月"
        except (TypeError, ValueError):
            return key
    if bucket == "day":
        return key[5:]
    if bucket == "hour":
        return f"{key[5:10]} {key[11:13]}:00" if multi_day else f"{key[11:13]}:00"
    return key


def _trend_pick(agg: str, row) -> float | None:
    if agg == "sum":
        return row["s"]
    if agg == "avg":
        return row["a"]
    if agg == "min":
        return row["mn"]
    if agg == "max":
        return row["mx"]
    if agg == "count":
        return row["ns"]
    return None


def _trend_daily_points(
    conn: sqlite3.Connection, person: str, metric_key: str,
    start: str, end: str, bucket: str, agg: str,
) -> list[dict]:
    bexpr = {"year": "substr(date,1,4)", "month": "substr(date,1,7)", "day": "date"}[bucket]
    rows = conn.execute(
        f"SELECT {bexpr} AS b, SUM(v_sum) AS s, AVG(v_sum) AS a, MIN(v_sum) AS mn, MAX(v_sum) AS mx, "
        "COUNT(*) AS days, SUM(n) AS ns, MIN(date) AS dmin, MAX(date) AS dmax "
        f"FROM {TABLE_PH_DAILY} WHERE person_key = ? AND metric_key = ? AND date >= ? AND date <= ? "
        "AND v_sum IS NOT NULL "
        f"GROUP BY {bexpr} ORDER BY b",
        (person, metric_key, start, end),
    ).fetchall()
    out = []
    for r in rows:
        value = _trend_pick(agg, r)
        if agg in ("first", "last"):
            d = r["dmax"] if agg == "last" else r["dmin"]
            row2 = conn.execute(
                f"SELECT v_sum FROM {TABLE_PH_DAILY} WHERE person_key = ? AND metric_key = ? AND date = ?",
                (person, metric_key, d),
            ).fetchone()
            value = row2["v_sum"] if row2 else None
        out.append({
            "key": str(r["b"]),
            "value": value,
            "sum": r["s"], "avg": r["a"], "min": r["mn"], "max": r["mx"],
            "n": r["ns"], "days": r["days"],
            "first": r["dmin"], "last": r["dmax"],
        })
    return out


def _trend_hour_points(
    conn: sqlite3.Connection, person: str, metric_key: str,
    start: str, end: str, agg: str,
) -> list[dict]:
    bexpr = "date || ' ' || substr(time_str,1,2)"
    rows = conn.execute(
        f"SELECT {bexpr} AS b, SUM(value_num) AS s, AVG(value_num) AS a, "
        "MIN(value_num) AS mn, MAX(value_num) AS mx, COUNT(*) AS ns, "
        "MIN(date) AS dmin, MAX(date) AS dmax "
        f"FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? AND date >= ? AND date <= ? "
        "AND value_num IS NOT NULL "
        f"GROUP BY {bexpr} ORDER BY b",
        (person, metric_key, start, end),
    ).fetchall()
    out = []
    for r in rows:
        value = _trend_pick(agg, r)
        if agg in ("first", "last"):
            key = str(r["b"])
            d, hh = key.split(" ")[0], key.split(" ")[1]
            order = "DESC" if agg == "last" else "ASC"
            row2 = conn.execute(
                f"SELECT value_num FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
                "AND date = ? AND substr(time_str,1,2) = ? AND value_num IS NOT NULL "
                f"ORDER BY start_ts {order} LIMIT 1",
                (person, metric_key, d, hh),
            ).fetchone()
            value = row2["value_num"] if row2 else None
        out.append({
            "key": str(r["b"]),
            "value": value,
            "sum": r["s"], "avg": r["a"], "min": r["mn"], "max": r["mx"],
            "n": r["ns"], "days": 1,
            "first": r["dmin"], "last": r["dmax"],
        })
    return out


def _trend_geo_points(
    conn: sqlite3.Connection, person: str, metric_key: str,
    start: str, end: str, bucket: str, agg: str, geo: dict,
) -> list[dict]:
    """按省/市/县过滤的样本聚合（ph_daily 没有地点列，只能回落到 ph_samples）。"""
    bexpr = {
        "year": "substr(date,1,4)", "month": "substr(date,1,7)",
        "day": "date", "hour": "date || ' ' || substr(time_str,1,2)",
    }[bucket]
    where = (
        "person_key = ? AND metric_key = ? AND date >= ? AND date <= ? "
        "AND loc_status = 'ok' AND lon IS NOT NULL AND lat IS NOT NULL "
        "AND value_num IS NOT NULL"
    )
    args: list[Any] = [person, metric_key, start, end]
    for f in ("province", "city", "district"):
        v = str((geo or {}).get(f) or "").strip()
        if v:
            where += f" AND {f} = ?"
            args.append(v)
    rows = conn.execute(
        f"SELECT {bexpr} AS b, SUM(value_num) AS s, AVG(value_num) AS a, "
        "MIN(value_num) AS mn, MAX(value_num) AS mx, COUNT(*) AS ns, "
        "COUNT(DISTINCT date) AS days, MIN(date) AS dmin, MAX(date) AS dmax "
        f"FROM ph_samples WHERE {where} GROUP BY {bexpr} ORDER BY b",
        args,
    ).fetchall()
    out = []
    for r in rows:
        value = _trend_pick(agg, r)
        if agg in ("first", "last"):
            key = str(r["b"])
            order = "DESC" if agg == "last" else "ASC"
            row2 = conn.execute(
                f"SELECT value_num FROM ph_samples WHERE {where} AND {bexpr} = ? "
                f"ORDER BY start_ts {order} LIMIT 1",
                [*args, key],
            ).fetchone()
            value = row2["value_num"] if row2 else None
        out.append({
            "key": str(r["b"]),
            "value": value,
            "sum": r["s"], "avg": r["a"], "min": r["mn"], "max": r["mx"],
            "n": r["ns"], "days": r["days"],
            "first": r["dmin"], "last": r["dmax"],
        })
    return out


def _trend_locations(
    conn: sqlite3.Connection,
    person: str,
    keys: list[str],
    start: str,
    end: str,
    bucket: str,
    geo: dict | None = None,
) -> dict:
    """按桶收集样本地点（省/市/县 + 样本数）。

    返回 {metric_key: {bucket_key: [ {province, city, district, samples}, ... ]}}，
    每个桶内按 samples 倒序（取第一个作为默认展示地点）。
    """
    if not keys:
        return {}
    places = ",".join("?" for _ in keys)
    bexpr = {
        "year": "substr(date,1,4)",
        "month": "substr(date,1,7)",
        "day": "date",
        "hour": "date || ' ' || substr(time_str,1,2)",
    }.get(bucket, "date")
    args: list = [person, start, end, LOC_OK, *keys]
    where_geo = ""
    if geo:
        for field in ("province", "city", "district"):
            if geo.get(field):
                where_geo += f" AND {field} = ?"
                args.append(geo[field])
    sql = (
        f"SELECT metric_key, {bexpr} AS b, province, city, district, COUNT(*) AS n "
        f"FROM {TABLE_PH_SAMPLES} "
        "WHERE person_key = ? AND date >= ? AND date <= ? AND loc_status = ? AND city <> '' "
        f"AND metric_key IN ({places})" + where_geo +
        " GROUP BY metric_key, b, province, city, district "
        "ORDER BY metric_key, b, n DESC, province, city, district"
    )
    out: dict[str, dict[str, list]] = {}
    for r in conn.execute(sql, args):
        by_key = out.setdefault(r["metric_key"], {})
        item = {
            "province": r["province"] or "",
            "city": r["city"] or "",
            "district": r["district"] or "",
            "samples": int(r["n"] or 0),
        }
        by_key.setdefault(str(r["b"]), []).append(item)
    return out


def _q_trend(conn: sqlite3.Connection, params: dict) -> dict:
    """趋势下钻聚合：按年/月/日/时把 ph_daily（时=ph_samples）聚成少量点。

    参数（全部可组合，便于复用）：
      person   必填（多用户时）       metrics  指标 key，逗号分隔
      bucket   year|month|day|hour    agg      sum/avg/min/max/count/first/last（默认按指标自身）
      from/to  日期范围               days     最近 N 天（无 from/to 时）
      year     年；month 1-12；date 日（小时桶）
      fill     1 = 补齐空桶为 null    limit    最大点数（默认 2000，超出取最近部分）
      province/city/district         按地点过滤（只统计有坐标样本；睡眠暂不支持）

    返回的每个 points[] 额外带：
      · province / city / district —— 该桶样本数最多的地点（完整三级）
      · locations [{province, city, district, samples}] —— 该桶全部地点，按样本数倒序
    """
    person = _person(conn, params)
    keys = _metric_keys(conn, params)
    metrics = _metric_map(conn)
    bucket = str(params.get("bucket") or "year").strip().lower()
    if bucket not in _TREND_BUCKETS:
        bucket = "year"
    override = str(params.get("agg") or "").strip().lower()
    fill = str(params.get("fill") or "").strip().lower() in ("1", "true", "yes", "y")
    try:
        limit = int(str(params.get("limit") or "2000").strip())
    except (TypeError, ValueError):
        limit = 2000
    limit = min(max(1, limit), 20000)
    start, end = _trend_range(conn, person, params, bucket)
    multi_day = start[:10] != end[:10]
    geo = {f: str(params.get(f) or "").strip() for f in ("province", "city", "district")}
    geo_active = any(geo.values())
    # 每个指标的地点索引：bucket -> [{province, city, district, samples}]（样本数倒序）
    loc_index = _trend_locations(
        conn, person, keys, start, end, bucket,
        geo if geo_active else None,
    )
    series = []
    for k in keys:
        m = metrics.get(k)
        if not m:
            continue
        agg = override if override in _TREND_AGGS else _trend_default_agg(m)
        if geo_active:
            if k == "sleep" or agg == "duration":
                raise ValueError("睡眠暂不支持按城市筛选")
            points = _trend_geo_points(conn, person, k, start, end, bucket, agg, geo)
        else:
            points = (_trend_hour_points(conn, person, k, start, end, agg)
                      if bucket == "hour" else
                      _trend_daily_points(conn, person, k, start, end, bucket, agg))
        if fill:
            data = {p["key"]: p for p in points}
            filled = []
            for key in _trend_bucket_keys(start, end, bucket):
                p = data.get(key)
                if p is None:
                    p = {"key": key, "value": None, "sum": None, "avg": None,
                         "min": None, "max": None, "n": None, "days": None,
                         "first": None, "last": None}
                filled.append(p)
            points = filled
        for p in points:
            p["label"] = _trend_label(bucket, p["key"], multi_day)
        if len(points) > limit:
            points = points[-limit:]
        locs_by_key = loc_index.get(k, {})
        for p in points:
            locs = locs_by_key.get(str(p.get("key") or ""), [])
            p["locations"] = locs
            top = locs[0] if locs else {}
            p["province"] = top.get("province", "")
            p["city"] = top.get("city", "")
            p["district"] = top.get("district", "")
        series.append({
            "metric": k,
            "title": m.get("title", k),
            "unit": m.get("unit", ""),
            "decimals": m.get("decimals", 0),
            "agg": agg,
            "points": points,
        })
    return {
        "person": person, "bucket": bucket, "agg": override or "auto",
        "from": start, "to": end,
        "geo": {f: v for f, v in geo.items() if v},
        "series": series,
    }


def _q_series(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params)
    keys = _metric_keys(conn, params)
    metrics = _metric_map(conn)
    bucket = str(params.get("bucket") or "auto").strip().lower()
    if bucket == "auto":
        try:
            span = (datetime.strptime(end, "%Y-%m-%d") - datetime.strptime(start, "%Y-%m-%d")).days
        except ValueError:
            span = 0
        bucket = "hour" if span <= 1 else "day"
    if bucket == "day":
        return _q_daily(conn, params)
    series = []
    for k in keys:
        m = metrics.get(k, {})
        if bucket == "hour":
            rows = conn.execute(
                f"SELECT date, substr(time_str,1,2) AS hh, SUM(value_num) AS s, "
                "AVG(value_num) AS a, MIN(value_num) AS mn, MAX(value_num) AS mx, COUNT(*) AS n "
                f"FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
                "AND date >= ? AND date <= ? GROUP BY date, hh ORDER BY date, hh",
                (person, k, start, end),
            ).fetchall()
            points = []
            for r in rows:
                v = {"sum": r["s"], "avg": r["a"], "min": r["mn"], "max": r["mx"],
                     "count": r["n"], "last": r["s"]}.get(m.get("agg"), r["a"])
                points.append({"at": f"{r['date']} {r['hh']}:00", "value": v, "n": r["n"]})
        else:
            rows = conn.execute(
                f"SELECT * FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
                "AND date >= ? AND date <= ? ORDER BY start_ts",
                (person, k, start, end),
            ).fetchall()
            points = []
            for r in rows:
                points.append({
                    "start": f"{r['date']} {r['time_str']}",
                    "end": local_dt_from_ts(r["end_ts"]).strftime("%Y-%m-%d %H:%M:%S"),
                    "duration_sec": r["duration_sec"],
                    "kind": "interval" if r["duration_sec"] else "point",
                    "value": r["value_num"] if r["value_num"] is not None else r["value_text"],
                    "source": r["source_key"],
                    "lon": r["lon"], "lat": r["lat"], "city": r["city"],
                })
        series.append({"metric": k, "title": m.get("title", k), "unit": m.get("unit", ""),
                       "bucket": bucket, "points": points})
    return {"person": person, "from": start, "to": end, "series": series}


def _q_summary(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params)
    keys = _metric_keys(conn, params)
    metrics = _metric_map(conn)
    grouped = _daily_map(_daily_rows(conn, person, keys, start, end))
    compare = str(params.get("compare") or "none").lower()
    explicit = bool(str(params.get("metric") or params.get("metrics") or "").strip())
    out = []
    for k in keys:
        if not explicit and k not in grouped:
            continue
        m = metrics.get(k, {})
        vals = [float(r["v_sum"]) for r in grouped.get(k, {}).values() if r.get("v_sum") is not None]
        item = {
            "metric": k, "title": m.get("title", k), "unit": m.get("unit", ""),
            "sum": round(sum(vals), 4) if vals else None,
            "avg": round(sum(vals) / len(vals), 4) if vals else None,
            "min": min(vals) if vals else None,
            "max": max(vals) if vals else None,
            "count": len(vals),
            "last": vals[-1] if vals else None,
        }
        if compare in ("prev", "yoy") and vals:
            try:
                a = datetime.strptime(start, "%Y-%m-%d")
                b = datetime.strptime(end, "%Y-%m-%d")
                delta = (b - a).days + 1
                if compare == "yoy":
                    ps = a.replace(year=a.year - 1).strftime("%Y-%m-%d")
                    pe = b.replace(year=b.year - 1).strftime("%Y-%m-%d")
                else:
                    ps = (a - timedelta(days=delta)).strftime("%Y-%m-%d")
                    pe = (a - timedelta(days=1)).strftime("%Y-%m-%d")
                prev_rows = _daily_map(_daily_rows(conn, person, [k], ps, pe)).get(k, {})
                prev_vals = [float(r["v_sum"]) for r in prev_rows.values() if r.get("v_sum") is not None]
                prev_sum = sum(prev_vals) if prev_vals else None
                item["prev"] = prev_sum
                if prev_sum:
                    item["delta_pct"] = round((item["sum"] - prev_sum) / abs(prev_sum) * 100, 1)
            except (ValueError, OverflowError):
                pass
        out.append(item)
    return {"person": person, "from": start, "to": end, "compare": compare, "metrics": out}


def _q_latest(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    keys = _metric_keys(conn, params)
    metrics = _metric_map(conn)
    refs = load_metric_refs(conn)
    profile = _user_profile(conn, person)
    per_day = per_day_metric_keys(refs)
    out = []
    for k in keys:
        # 按天判定的指标：最新值 = 最近一个有数据的日合计，状态也取日行
        if k in per_day:
            d = conn.execute(
                f"SELECT date,v_sum,ref_status,ref_ver FROM {TABLE_PH_DAILY} "
                "WHERE person_key = ? AND metric_key = ? AND v_sum IS NOT NULL "
                "ORDER BY date DESC LIMIT 1", (person, k),
            ).fetchone()
            if d:
                age_m = age_months_on(profile[2], d["date"])
                ref = resolve_metric_ref(refs, k, profile[0], profile[1], age_m)
                status = str(d["ref_status"] or "")
                try:
                    age = (datetime.now() - datetime.strptime(d["date"], "%Y-%m-%d")).days
                except ValueError:
                    age = None
                out.append({
                    "metric": k, "title": metrics.get(k, {}).get("title", k),
                    "value": d["v_sum"],
                    "unit": metrics.get(k, {}).get("unit", ""),
                    "at": f"{d['date']} 全天", "age_days": age,
                    "source": "daily",
                    "status": status,
                    "stale": bool(status and _ref_ver(ref) and str(d["ref_ver"] or "") != _ref_ver(ref)),
                    "age_months": age_m,
                    "ref": _ref_payload(ref),
                    "daily": True,
                })
                continue
        r = conn.execute(
            f"SELECT * FROM {TABLE_PH_SAMPLES} WHERE person_key = ? AND metric_key = ? "
            "ORDER BY start_ts DESC LIMIT 1", (person, k),
        ).fetchone()
        if not r:
            continue
        try:
            age = (datetime.now() - datetime.strptime(f"{r['date']} {r['time_str']}", "%Y-%m-%d %H:%M:%S")).days
        except ValueError:
            age = None
        age_m = r["age_months"]
        if age_m is None:
            age_m = age_months_on(profile[2], r["date"])
        ref = resolve_metric_ref(refs, k, profile[0], profile[1], age_m)
        status = str(r["ref_status"] or "")
        stale = bool(status and _ref_ver(ref) and str(r["ref_ver"] or "") != _ref_ver(ref))
        out.append({
            "metric": k, "title": metrics.get(k, {}).get("title", k),
            "value": r["value_num"] if r["value_num"] is not None else r["value_text"],
            "unit": r["unit"] or metrics.get(k, {}).get("unit", ""),
            "at": f"{r['date']} {r['time_str']}", "age_days": age,
            "source": r["source_key"],
            "status": status,
            "stale": stale,
            "age_months": age_m,
            "ref": _ref_payload(ref),
        })
    # 派生指标（BMI / 脉压 / 腰臀比）没有样本行，查询时按最新原始值计算
    seen = {o["metric"] for o in out}
    for k in keys:
        if k in seen:
            continue
        m = metrics.get(k) or {}
        if not int(m.get("derived") or 0):
            continue
        v = derived_value(conn, person, k)
        if v is None:
            continue
        ref = resolve_metric_ref(
            refs, k, profile[0], profile[1], age_months_on(profile[2], _today())
        )
        out.append({
            "metric": k, "title": m.get("title", k), "value": v,
            "unit": m.get("unit", ""), "at": "", "age_days": None,
            "source": "derived", "derived": True,
            "status": classify_ref_value(v, ref),
            "stale": False,
            "ref": _ref_payload(ref),
        })
    return {"person": person, "metrics": out}


def _q_audit(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    day = str(params.get("date") or _today())[:10]
    keys = _metric_keys(conn, params)
    metrics = _metric_map(conn)
    out = []
    for k in keys:
        row = conn.execute(
            f"SELECT * FROM {TABLE_PH_DAILY} WHERE person_key = ? AND metric_key = ? AND date = ?",
            (person, k, day),
        ).fetchone()
        if not row:
            continue
        raw = conn.execute(
            f"SELECT source_key, COUNT(*) AS n, SUM(value_num) AS s FROM {TABLE_PH_SAMPLES} "
            "WHERE person_key = ? AND metric_key = ? AND date = ? GROUP BY source_key",
            (person, k, day),
        ).fetchall()
        out.append({
            "metric": k, "title": metrics.get(k, {}).get("title", k),
            "v_sum": row["v_sum"], "v_sum_all": row["v_sum_all"],
            "v_max_src": row["v_max_src"], "src_json": row["src_json"],
            "policy": row["policy"], "flags": row["flags"],
            "raw_sources": [{"source": r["source_key"], "n": r["n"], "sum": r["s"]} for r in raw],
        })
    return {"person": person, "date": day, "metrics": out}


def _q_calendar(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    key = (_metric_keys(conn, params) or ["steps"])[0]
    year = int(params.get("year") or datetime.now().year)
    month = str(params.get("month") or "").strip()
    if month:
        if "-" in month:
            start, end = month + "-01", month + "-31"
        else:
            start, end = f"{year}-{int(month):02d}-01", f"{year}-{int(month):02d}-31"
    else:
        start, end = f"{year}-01-01", f"{year}-12-31"
    rows = conn.execute(
        f"SELECT date, v_sum FROM {TABLE_PH_DAILY} WHERE person_key = ? AND metric_key = ? "
        "AND date >= ? AND date <= ? ORDER BY date", (person, key, start, end),
    ).fetchall()
    return {"person": person, "metric": key, "from": start, "to": end,
            "days": [{"date": r["date"], "value": r["v_sum"]} for r in rows]}


def _q_hourly(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    key = (_metric_keys(conn, params) or ["steps"])[0]
    day = str(params.get("date") or _today())[:10]
    m = _metric_map(conn).get(key, {})
    buckets: dict[int, list[float]] = defaultdict(list)
    rows = conn.execute(
        f"SELECT substr(time_str,1,2) AS hh, value_num, value_text FROM {TABLE_PH_SAMPLES} "
        "WHERE person_key = ? AND metric_key = ? AND date = ?", (person, key, day),
    ).fetchall()
    for r in rows:
        try:
            h = int(r["hh"])
        except (TypeError, ValueError):
            continue
        if r["value_num"] is not None:
            buckets[h].append(float(r["value_num"]))
    points = [{"hour": h, "value": _agg_values(buckets.get(h, []), m.get("agg", AGG_AVG))}
              for h in range(24)]
    return {"person": person, "metric": key, "date": day, "points": points}


def _q_weekday(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params, default_days=30)
    keys = _metric_keys(conn, params)
    metrics = _metric_map(conn)
    grouped = _daily_map(_daily_rows(conn, person, keys, start, end))
    explicit = bool(str(params.get("metric") or params.get("metrics") or "").strip())
    out = []
    for k in keys:
        if not explicit and k not in grouped:
            continue
        buckets: dict[int, list[float]] = defaultdict(list)
        for d, r in grouped.get(k, {}).items():
            if r.get("v_sum") is None:
                continue
            try:
                wd = datetime.strptime(d, "%Y-%m-%d").weekday()
            except ValueError:
                continue
            buckets[wd].append(float(r["v_sum"]))
        out.append({"metric": k, "title": metrics.get(k, {}).get("title", k),
                    "points": [{"weekday": wd, "value": _agg_values(buckets.get(wd, []), metrics.get(k, {}).get("agg", AGG_AVG))}
                               for wd in range(7)]})
    return {"person": person, "from": start, "to": end, "series": out}


def _parse_dt_param(text: Any) -> tuple[str, str | None]:
    """把 ``2026-12-08`` / ``2026-12-08 16:00`` / ``2026-12-08T16:00:00`` 解析成 (日期, 时间)。

    只给日期时时间返回 ``None``（按整天处理）。返回的是**字面值**，不做时区换算，
    与入库的 ``date`` / ``time_str`` 直接比较即可。
    """
    s = str(text or "").strip().replace("T", " ")
    if not s:
        return "", None
    day = s[:10]
    rest = s[10:].strip()
    if not rest:
        return day, None
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return day, datetime.strptime(rest, fmt).strftime("%H:%M:%S")
        except ValueError:
            continue
    return day, None


def _loc_where(where: list[str], args: list[Any], loc: Any) -> None:
    """位置状态筛选：ok / missing（未定位）/ none（无坐标）/ no_footprint。"""
    v = str(loc or "").strip().lower()
    if not v or v == "any":
        return
    if v == "ok":
        where.append("loc_status = ?")
        args.append(LOC_OK)
    elif v in ("missing", "no"):
        where.append("(lon IS NULL OR COALESCE(loc_status, '') <> ?)")
        args.append(LOC_OK)
    elif v == "none":
        where.append("lon IS NULL")
    else:
        where.append("loc_status = ?")
        args.append(v)


def _q_records(conn: sqlite3.Connection, params: dict) -> dict:
    """原始明细：支持精确到秒的时间段 + 指标/来源/位置/数值筛选。"""
    person = _person(conn, params)
    start, end = _range(params, default_days=7)
    # from/to 带时间（HH:MM[:SS]）时精确到秒；只给日期按整天
    day_start, time_start = _parse_dt_param(params.get("from") or params.get("start"))
    day_end, time_end = _parse_dt_param(params.get("to") or params.get("end"))
    start = day_start or start
    end = day_end or end
    if end < start:
        raise ValueError("结束时间早于开始时间")
    keys = _metric_keys(conn, params)
    limit = min(max(int(params.get("limit") or 200), 1), 5000)
    offset = max(int(params.get("offset") or 0), 0)
    order = "ASC" if str(params.get("order") or "desc").strip().lower() == "asc" else "DESC"
    where = ["person_key = ?", "date >= ?", "date <= ?"]
    args: list[Any] = [person, start, end]
    if time_start is not None:
        # 用提交的字面时间比较，不做时区换算
        where.append("(date > ? OR (date = ? AND time_str >= ?))")
        args.extend([start, start, time_start])
    if time_end is not None:
        where.append("(date < ? OR (date = ? AND time_str <= ?))")
        args.extend([end, end, time_end])
    if keys:
        where.append("metric_key IN (" + ",".join("?" for _ in keys) + ")")
        args.extend(keys)
    if params.get("source"):
        where.append("source_key = ?")
        args.append(str(params["source"]).strip())
    if params.get("city"):
        where.append("city = ?")
        args.append(str(params["city"]))
    if params.get("loc_status"):
        where.append("loc_status = ?")
        args.append(str(params["loc_status"]))
    _loc_where(where, args, params.get("loc"))
    for key, op in (("min_value", ">="), ("max_value", "<=")):
        raw = params.get(key)
        if raw in (None, ""):
            continue
        try:
            where.append(f"value_num {op} ?")
            args.append(float(raw))
        except (TypeError, ValueError):
            raise ValueError(f"{key} 必须是数字")
    sql_where = " AND ".join(where)
    total = conn.execute(
        f"SELECT COUNT(*) FROM {TABLE_PH_SAMPLES} WHERE {sql_where}", tuple(args)
    ).fetchone()[0]
    agg = conn.execute(
        f"SELECT SUM(value_num) AS s, AVG(value_num) AS a, MIN(value_num) AS mn, "
        f"MAX(value_num) AS mx FROM {TABLE_PH_SAMPLES} WHERE {sql_where}", tuple(args)
    ).fetchone()
    rows = conn.execute(
        f"SELECT * FROM {TABLE_PH_SAMPLES} WHERE {sql_where} "
        f"ORDER BY start_ts {order} LIMIT ? OFFSET ?", (*args, limit, offset),
    ).fetchall()
    return {
        "person": person, "from": start, "to": end,
        "from_time": params.get("from") or params.get("start") or "",
        "to_time": params.get("to") or params.get("end") or "",
        "total": total, "limit": limit, "offset": offset, "order": order.lower(),
        "stats": {
            "sum": round(agg["s"], 4) if agg and agg["s"] is not None else None,
            "avg": round(agg["a"], 4) if agg and agg["a"] is not None else None,
            "min": agg["mn"] if agg else None,
            "max": agg["mx"] if agg else None,
        },
        "rows": [{
            "id": r["id"], "metric": r["metric_key"],
            # 时间一律输出可读字符串；ts 保留给需要机器时间的调用方
            "start": f"{r['date']} {r['time_str']}",
            "end": local_dt_from_ts(r["end_ts"]).strftime("%Y-%m-%d %H:%M:%S"),
            "start_ts": r["start_ts"], "end_ts": r["end_ts"],
            "duration_sec": r["duration_sec"],
            "kind": "interval" if r["duration_sec"] else "point",
            "value": r["value_num"] if r["value_num"] is not None else r["value_text"],
            "unit": r["unit"], "source": r["source_key"],
            "province": r["province"], "city": r["city"], "district": r["district"],
            "lon": r["lon"], "lat": r["lat"], "loc_status": r["loc_status"],
            "loc_kind": r["loc_kind"], "coord_source": r["coord_source"],
            "via_post": r["via_post"],
        } for r in rows],
    }


def _q_status(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    user = conn.execute(f"SELECT * FROM {TABLE_PH_USERS} WHERE person_key = ?", (person,)).fetchone()
    total = conn.execute(f"SELECT COUNT(*) FROM {TABLE_PH_SAMPLES} WHERE person_key = ?", (person,)).fetchone()[0]
    last = conn.execute(
        f"SELECT MAX(start_ts) AS ts FROM {TABLE_PH_SAMPLES} WHERE person_key = ?", (person,)
    ).fetchone()
    by_metric = conn.execute(
        f"SELECT metric_key, COUNT(*) AS n, MIN(date) AS first, MAX(date) AS last "
        f"FROM {TABLE_PH_SAMPLES} WHERE person_key = ? GROUP BY metric_key ORDER BY n DESC", (person,),
    ).fetchall()
    geo = conn.execute(
        f"SELECT COUNT(*) AS n, SUM(CASE WHEN loc_status = ? THEN 1 ELSE 0 END) AS ok "
        f"FROM {TABLE_PH_SAMPLES} WHERE person_key = ?", (LOC_OK, person),
    ).fetchone()
    return {
        "person": person, "name": user["name"] if user else "",
        "enabled": bool(user["enabled"]) if user else False,
        "last_post_at": user["last_post_at"] if user else "",
        "samples": total,
        "last_sample_ts": last["ts"] if last else None,
        "geo": {"total": geo["n"] if geo else 0, "ok": geo["ok"] if geo else 0},
        "metrics": [{"metric": r["metric_key"], "n": r["n"], "first": r["first"], "last": r["last"]} for r in by_metric],
    }


def _q_compare(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    key = (_metric_keys(conn, params) or ["steps"])[0]
    period = str(params.get("period") or "week").lower()
    offset = int(params.get("offset") or 0)
    end = datetime.now()
    if period == "month":
        cur_start = end.replace(day=1)
        prev_end = cur_start - timedelta(days=1)
        prev_start = prev_end.replace(day=1)
    elif period == "year":
        cur_start = end.replace(month=1, day=1)
        prev_end = cur_start - timedelta(days=1)
        prev_start = prev_end.replace(month=1, day=1)
    else:
        cur_start = end - timedelta(days=end.weekday())
        prev_end = cur_start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=6)
    if offset:
        # 简单平移：按月/年/周
        pass
    cs, ce = cur_start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    ps, pe = prev_start.strftime("%Y-%m-%d"), prev_end.strftime("%Y-%m-%d")
    cur = conn.execute(
        f"SELECT SUM(v_sum) AS s, AVG(v_sum) AS a, COUNT(*) AS n FROM {TABLE_PH_DAILY} "
        "WHERE person_key = ? AND metric_key = ? AND date >= ? AND date <= ?",
        (person, key, cs, ce),
    ).fetchone()
    prev = conn.execute(
        f"SELECT SUM(v_sum) AS s, AVG(v_sum) AS a, COUNT(*) AS n FROM {TABLE_PH_DAILY} "
        "WHERE person_key = ? AND metric_key = ? AND date >= ? AND date <= ?",
        (person, key, ps, pe),
    ).fetchone()
    return {"person": person, "metric": key, "period": period,
            "current": {"from": cs, "to": ce, "sum": cur["s"], "avg": cur["a"], "n": cur["n"]},
            "previous": {"from": ps, "to": pe, "sum": prev["s"], "avg": prev["a"], "n": prev["n"]}}


def _q_rank(conn: sqlite3.Connection, params: dict) -> dict:
    start, end = _range(params, default_days=30)
    key = (_metric_keys(conn, params) or ["steps"])[0]
    m = _metric_map(conn).get(key, {})
    rows = conn.execute(
        f"SELECT person_key, SUM(v_sum) AS s, AVG(v_sum) AS a, COUNT(*) AS n FROM {TABLE_PH_DAILY} "
        "WHERE metric_key = ? AND date >= ? AND date <= ? GROUP BY person_key",
        (key, start, end),
    ).fetchall()
    names = {r["person_key"]: r["name"] for r in conn.execute(f"SELECT person_key,name FROM {TABLE_PH_USERS}")}
    out = [{"person_key": r["person_key"], "name": names.get(r["person_key"], ""),
            "value": r["s"] if m.get("agg") in (AGG_SUM, AGG_DURATION, AGG_BOOL_SUM) else r["a"],
            "n": r["n"]} for r in rows]
    out.sort(key=lambda x: (-(x["value"] or 0), x["person_key"]))
    return {"metric": key, "from": start, "to": end, "rows": out}


def _q_sources(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params, default_days=30)
    rows = conn.execute(
        f"SELECT source_key, COUNT(*) AS n, MIN(date) AS first, MAX(date) AS last, "
        "SUM(value_num) AS s FROM ph_samples WHERE person_key = ? AND date >= ? AND date <= ? "
        "GROUP BY source_key ORDER BY n DESC", (person, start, end),
    ).fetchall()
    return {"person": person, "from": start, "to": end,
            "sources": [{"source": r["source_key"], "n": r["n"], "first": r["first"],
                         "last": r["last"], "sum": r["s"]} for r in rows]}


def _q_meta(conn: sqlite3.Connection, params: dict) -> dict:
    person = str(params.get("person") or "").strip()
    where = " WHERE person_key = ?" if person else ""
    args = (person,) if person else ()
    samples = conn.execute(f"SELECT COUNT(*) AS n, MIN(date) AS a, MAX(date) AS b FROM ph_samples{where}", args).fetchone()
    workouts = conn.execute(f"SELECT COUNT(*) AS n FROM ph_workouts{where}", args).fetchone()
    users = conn.execute(f"SELECT COUNT(*) AS n FROM {TABLE_PH_USERS}").fetchone()
    metrics = conn.execute(f"SELECT COUNT(*) AS n FROM {TABLE_PH_METRICS}").fetchone()
    return {"users": users["n"], "metrics": metrics["n"], "samples": samples["n"],
            "from": samples["a"], "to": samples["b"], "workouts": workouts["n"]}


def _q_periods(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    # 只有显式传 metric/metrics 才按指标收窄；不传 = 该用户**全部指标**。
    # 不能直接取 `_metric_keys(...)[0]`：没传指标时它返回全部启用指标，取第一条
    # 会让年份列表被首个启用指标（steps）的覆盖范围悄悄限制住。
    explicit = str(params.get("metric") or params.get("metrics") or "").strip()
    key = (_metric_keys(conn, params) or [""])[0] if explicit else ""
    where = ["person_key = ?"]
    args: list[Any] = [person]
    if key:
        where.append("metric_key = ?")
        args.append(key)
    rows = conn.execute(
        f"SELECT DISTINCT substr(date,1,4) AS y, substr(date,1,7) AS m, date AS d "
        f"FROM ph_samples WHERE {' AND '.join(where)} ORDER BY d DESC", tuple(args),
    ).fetchall()
    return {"person": person, "metric": key,
            "years": sorted({r["y"] for r in rows}, reverse=True),
            "months": sorted({r["m"] for r in rows}, reverse=True),
            "days": [r["d"] for r in rows]}


def _q_geo_summary(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params, default_days=30)
    raw = str(params.get("metric") or params.get("metrics") or "").strip()
    keys = _metric_keys(conn, params) if raw else []
    key = keys[0] if keys else ""
    level = str(params.get("level") or "city").lower()
    if level not in ("province", "city", "district"):
        level = "city"
    bucket = str(params.get("bucket") or "total").lower()
    where = (
        "person_key = ? AND date >= ? AND date <= ? AND loc_status = ? "
        "AND lon IS NOT NULL AND lat IS NOT NULL"
    )
    args: list[Any] = [person, start, end, LOC_OK]
    if key:
        where += " AND metric_key = ?"
        args.append(key)
    rows = conn.execute(f"SELECT * FROM ph_samples WHERE {where}", args).fetchall()
    # 区域元信息：经纬度均值 / 有数据天数 / 样本数 / 最近时间（地图气泡与排行用）
    region_stats: dict[str, dict] = {}
    for r in rows:
        region = str(r[level] or "").strip()
        if not region:
            continue
        st = region_stats.setdefault(region, {
            "lon": 0.0, "lat": 0.0, "n": 0, "dates": set(), "samples": 0, "last_ts": 0,
        })
        st["lon"] += float(r["lon"] or 0.0)
        st["lat"] += float(r["lat"] or 0.0)
        st["n"] += 1
        st["dates"].add(r["date"])
        st["samples"] += 1
        try:
            ts = int(r["start_ts"] or 0)
        except (TypeError, ValueError):
            ts = 0
        if ts > st["last_ts"]:
            st["last_ts"] = ts
    if key:
        # 原有口径：按天/地区/来源先求和，再取当天最大来源，最后按 bucket 汇总
        per_day_src: dict[tuple[str, str, str], float] = defaultdict(float)
        for r in rows:
            region = str(r[level] or "").strip()
            if not region:
                continue
            per_day_src[(r["date"], region, r["source_key"] or "")] += float(r["value_num"] or 0)
        day_region: dict[tuple[str, str], float] = defaultdict(float)
        for (day, region, src), v in per_day_src.items():
            day_region[(day, region)] = max(day_region.get((day, region), 0.0), v)
        merged: dict[tuple[str, str], float] = defaultdict(float)
        for (day, region), v in day_region.items():
            dk = day if bucket == "day" else (day[:7] if bucket == "month" else "total")
            merged[(dk, region)] += v
    else:
        # 不带 metric：按样本数统计（地图/城市存在感），不掺指标口径
        merged: dict[tuple[str, str], int] = defaultdict(int)
        for r in rows:
            region = str(r[level] or "").strip()
            if not region:
                continue
            dk = r["date"] if bucket == "day" else (r["date"][:7] if bucket == "month" else "total")
            merged[(dk, region)] += 1
    out = []
    for (bk, region), v in merged.items():
        st = region_stats.get(region) or {}
        n = int(st.get("n") or 0)
        out.append({
            "bucket": bk, "region": region, "value": round(float(v), 4),
            "lon": round(st["lon"] / n, 6) if n else None,
            "lat": round(st["lat"] / n, 6) if n else None,
            "days": len(st.get("dates") or ()),
            "samples": int(st.get("samples") or 0),
            "last_ts": int(st.get("last_ts") or 0),
        })
    out.sort(key=lambda x: (-(x["value"] or 0), x["region"]))
    return {"person": person, "from": start, "to": end, "level": level,
            "bucket": bucket, "metric": key, "regions": out}


def _q_geo_points(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params, default_days=30)
    limit = min(max(int(params.get("limit") or 2000), 1), 10000)
    rows = conn.execute(
        f"SELECT * FROM ph_samples WHERE person_key = ? AND date >= ? AND date <= ? "
        "AND loc_status = ? AND lon IS NOT NULL ORDER BY start_ts DESC LIMIT ?",
        (person, start, end, LOC_OK, limit),
    ).fetchall()
    return {"person": person, "from": start, "to": end,
            "points": [{"ts": r["start_ts"], "date": r["date"], "time": r["time_str"],
                        "metric": r["metric_key"], "value": r["value_num"] if r["value_num"] is not None else r["value_text"],
                        "lon": r["lon"], "lat": r["lat"], "province": r["province"],
                        "city": r["city"], "district": r["district"]} for r in rows]}


def _q_city_timeline(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params, default_days=7)
    rows = conn.execute(
        f"SELECT start_ts,date,time_str,city,province,district FROM ph_samples "
        "WHERE person_key = ? AND date >= ? AND date <= ? AND city <> '' AND loc_status = ? "
        "ORDER BY start_ts", (person, start, end, LOC_OK),
    ).fetchall()
    segments = []
    for r in rows:
        city = r["city"]
        if segments and segments[-1]["city"] == city:
            segments[-1]["end"] = f"{r['date']} {r['time_str']}"
            segments[-1]["samples"] += 1
        else:
            segments.append({"start": f"{r['date']} {r['time_str']}",
                             "end": f"{r['date']} {r['time_str']}",
                             "province": r["province"], "city": city,
                             "district": r["district"], "samples": 1})
    return {"person": person, "from": start, "to": end, "segments": segments}


def _q_sleep(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params, default_days=7)
    rows = conn.execute(
        "SELECT * FROM ph_samples WHERE person_key = ? AND metric_key = 'sleep' "
        "AND date >= ? AND date <= ? ORDER BY start_ts", (person, _shift_date(start, -1), end),
    ).fetchall()
    sessions = []
    cur = None
    last_end = 0
    for r in rows:
        if cur is None or (r["start_ts"] - last_end) > 90 * 60:
            cur = {
                "start": f"{r['date']} {r['time_str']}",
                "end": local_dt_from_ts(r["end_ts"]).strftime("%Y-%m-%d %H:%M:%S"),
                "stages": defaultdict(float),
            }
            sessions.append(cur)
        stage = str(r["value_text"] or "unknown")
        cur["stages"][stage] += max(0.0, float(r["duration_sec"] or 0) / 60.0)
        end_text = local_dt_from_ts(r["end_ts"]).strftime("%Y-%m-%d %H:%M:%S")
        if end_text > cur["end"]:
            cur["end"] = end_text
        last_end = r["end_ts"]
    out = []
    for s in sessions:
        st = dict(s["stages"])
        in_bed = st.get("in_bed", st.get("inbed", 0.0))
        asleep = sum(v for k, v in st.items() if k in ("asleep", "core", "deep", "rem"))
        out.append({
            "start": s["start"],
            "end": s["end"],
            "in_bed_min": round(in_bed, 1), "asleep_min": round(asleep, 1),
            "stages": {k: round(v, 1) for k, v in st.items()},
        })
    return {"person": person, "from": start, "to": end, "sessions": out}


def _q_workouts(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params, default_days=30)
    where = ["person_key = ?"]
    args: list[Any] = [person]
    if params.get("type"):
        where.append("activity_type = ?")
        args.append(str(params["type"]))
    rows = conn.execute(
        f"SELECT * FROM {TABLE_PH_WORKOUTS} WHERE {' AND '.join(where)} ORDER BY start_ts DESC",
        tuple(args),
    ).fetchall()
    # 查询范围是本地日期；工作流表只存 epoch，按服务器本地日期过滤（仅输出便利）
    rows = [r for r in rows
            if start <= datetime.utcfromtimestamp(r["start_ts"]).strftime("%Y-%m-%d") <= end]
    return {"person": person, "from": start, "to": end,
            "workouts": [{
                "id": r["id"], "type": r["activity_type"],
                "start": datetime.utcfromtimestamp(r["start_ts"]).strftime("%Y-%m-%d %H:%M:%S"),
                "end": datetime.utcfromtimestamp(r["end_ts"]).strftime("%Y-%m-%d %H:%M:%S"),
                "duration_sec": r["duration_sec"], "energy_kcal": r["energy_kcal"],
                "distance_m": r["distance_m"], "avg_mets": r["avg_mets"],
                "start_province": r["start_province"], "start_city": r["start_city"],
                "start_district": r["start_district"],
                "end_province": r["end_province"], "end_city": r["end_city"],
                "end_district": r["end_district"],
            } for r in rows]}


_QUERY_GROUPS = (
    "none", "day", "week", "month", "year", "weekday", "hour",
    "metric", "source", "province", "city", "district",
)
_QUERY_AGGS = {
    "sum": AGG_SUM, "avg": AGG_AVG, "min": AGG_MIN, "max": AGG_MAX,
    "count": AGG_COUNT, "first": AGG_FIRST, "last": AGG_LAST,
}


def _week_key(day: str) -> str:
    try:
        iso = datetime.strptime(day, "%Y-%m-%d").isocalendar()
    except ValueError:
        return day
    return f"{iso[0]}-W{iso[1]:02d}"


def _q_query(conn: sqlite3.Connection, params: dict) -> dict:
    """通用查询：任意时间段 + 条件筛选 + 聚合/分组。

    参数：person / metric(s) / from / to（可精确到秒）/ agg / group /
    source / loc / min_value / max_value / category / dedupe / order / limit / offset
    """
    person = _person(conn, params)
    start, end = _range(params, default_days=7)
    day_start, time_start = _parse_dt_param(params.get("from") or params.get("start"))
    day_end, time_end = _parse_dt_param(params.get("to") or params.get("end"))
    start = day_start or start
    end = day_end or end
    if end < start:
        raise ValueError("结束时间早于开始时间")

    agg_name = str(params.get("agg") or "sum").strip().lower()
    if agg_name not in _QUERY_AGGS:
        raise ValueError("agg 只支持 " + "/".join(_QUERY_AGGS))
    agg = _QUERY_AGGS[agg_name]
    group = str(params.get("group") or "day").strip().lower()
    if group not in _QUERY_GROUPS:
        raise ValueError("group 只支持 " + "/".join(_QUERY_GROUPS))
    dedupe = str(params.get("dedupe", "1")).strip().lower() not in ("0", "false", "no", "off")
    limit = min(max(int(params.get("limit") or 1000), 1), 10000)
    offset = max(int(params.get("offset") or 0), 0)
    order = str(params.get("order") or "").strip().lower()

    metrics = _metric_map(conn)
    keys = _metric_keys(conn, params)
    category = str(params.get("category") or "").strip().lower()
    if category:
        keys = [
            k for k in keys
            if str((metrics.get(k) or {}).get("category") or "").lower() == category
        ]
        if not keys:
            return {
                "person": person, "from": start, "to": end, "agg": agg_name,
                "group": group, "dedupe": dedupe, "metrics": [],
                "row_count": 0, "limit": limit, "offset": offset, "rows": [],
            }

    where = ["person_key = ?", "date >= ?", "date <= ?"]
    args: list[Any] = [person, start, end]
    if time_start is not None:
        where.append("(date > ? OR (date = ? AND time_str >= ?))")
        args.extend([start, start, time_start])
    if time_end is not None:
        where.append("(date < ? OR (date = ? AND time_str <= ?))")
        args.extend([end, end, time_end])
    where.append("metric_key IN (" + ",".join("?" for _ in keys) + ")")
    args.extend(keys)
    if params.get("source"):
        where.append("source_key = ?")
        args.append(str(params["source"]).strip())
    _loc_where(where, args, params.get("loc"))
    for key, op in (("min_value", ">="), ("max_value", "<=")):
        raw = params.get(key)
        if raw in (None, ""):
            continue
        try:
            where.append(f"value_num {op} ?")
            args.append(float(raw))
        except (TypeError, ValueError):
            raise ValueError(f"{key} 必须是数字")

    sql = (
        "SELECT metric_key,date,time_str,start_ts,value_num,value_text,duration_sec,"
        "source_key,province,city,district FROM " + TABLE_PH_SAMPLES +
        " WHERE " + " AND ".join(where) + " ORDER BY start_ts"
    )
    # (指标, 分组键) -> (去重周期, 来源) -> 单源统计
    stats: dict[tuple[str, str], dict[tuple[str, str], dict]] = {}
    for r in conn.execute(sql, tuple(args)):
        if r["metric_key"] == "sleep":
            # 睡眠是阶段样本：只累加真正睡着的阶段（与 ph_daily 的 v_sum 口径一致）；
            # in_bed / awake 记为 0；没有阶段文本但带数值的，视为「单段总时长」（分钟）。
            stage = str(r["value_text"] or "").strip().lower()
            if stage in ("asleep", "core", "deep", "rem"):
                val = max(0.0, float(r["duration_sec"] or 0) / 60.0)
            elif stage in ("in_bed", "inbed", "awake"):
                val = 0.0
            elif not stage and r["value_num"] is not None:
                val = max(0.0, float(r["value_num"]))
            else:
                continue
        else:
            val = r["value_num"]
            if val is None:  # 文本 / 纯区间样本不参与数值聚合
                continue
        day = r["date"]
        if group == "hour":
            hh = (r["time_str"] or "00:00")[:2]
            pk, gk = f"{day} {hh}", hh
        elif group == "day":
            pk, gk = day, day
        elif group == "week":
            pk, gk = day, _week_key(day)
        elif group == "month":
            pk, gk = day, day[:7]
        elif group == "year":
            pk, gk = day, day[:4]
        elif group == "weekday":
            try:
                pk, gk = day, str(datetime.strptime(day, "%Y-%m-%d").weekday())
            except ValueError:
                continue
        elif group == "none":
            pk, gk = day, "全部"
        elif group == "metric":
            pk, gk = day, r["metric_key"]
        elif group == "source":
            pk, gk = day, (r["source_key"] or "")
        else:  # province / city / district
            region = str(r[group] or "")
            if not region:
                continue
            pk, gk = day, region

        per = stats.setdefault((r["metric_key"], gk), {})
        src = r["source_key"] or ""
        st = per.get((pk, src))
        if st is None:
            st = per[(pk, src)] = {
                "n": 0, "vals": [], "sum": 0.0, "durs": 0,
                "last_ts": -1, "last_val": None,
                "first_ts": 10 ** 18, "first_val": None, "text": "",
            }
        st["n"] += 1
        st["vals"].append(float(val))
        st["sum"] += float(val)
        st["durs"] += int(r["duration_sec"] or 0)
        ts = int(r["start_ts"] or 0)
        if ts >= st["last_ts"]:
            st["last_ts"] = ts
            st["last_val"] = val
        if ts <= st["first_ts"]:
            st["first_ts"] = ts
            st["first_val"] = val

    rows = []
    for (mkey, gk), per in stats.items():
        by_pk: dict[str, dict[str, dict]] = defaultdict(dict)
        for (pk, src), st in per.items():
            by_pk[pk][src] = st
        m = metrics.get(mkey) or {}
        vals: list[float] = []
        n = 0
        for srcs in by_pk.values():
            v_sum, sum_all, _mx, _pol, _sj = _merge_sources(m, srcs)
            v = v_sum if (dedupe or sum_all is None) else sum_all
            if v is not None:
                vals.append(float(v))
            n += sum(int(s.get("n") or 0) for s in srcs.values())
        v = _agg_values(vals, agg)
        rows.append({
            "metric": mkey, "title": m.get("title", mkey), "unit": m.get("unit", ""),
            "key": gk, "value": round(v, 4) if v is not None else None,
            "n": n, "periods": len(vals),
        })

    if order in ("value_desc", "value_asc", "desc_value", "asc_value"):
        asc = order.endswith("asc")
        rows.sort(
            key=lambda x: ((x["value"] is None), x["value"] if x["value"] is not None else 0,
                           x["metric"], str(x["key"])),
            reverse=not asc,
        )
    elif order == "desc":
        rows.sort(key=lambda x: (x["metric"], str(x["key"])), reverse=True)
    else:
        rows.sort(key=lambda x: (x["metric"], str(x["key"])))

    total_rows = len(rows)
    return {
        "person": person, "from": start, "to": end,
        "agg": agg_name, "group": group, "dedupe": dedupe,
        "metrics": keys, "row_count": total_rows, "limit": limit, "offset": offset,
        "rows": rows[offset:offset + limit],
    }



# --------------------------------------------------------------------------- #
#  地理分析：多城市 / 日期段 / 按日期·类型聚合（ph_geo_agg 及 6 个预设）
# --------------------------------------------------------------------------- #
_GEO_AGGS = ("sum", "count", "avg", "min", "max", "first", "last")
_GEO_CITY_CENTERS: dict[str, tuple[float, float]] | None = None


def _geo_city_centers() -> dict[str, tuple[float, float]]:
    """data/china_city.json 的城市中心；按文件 mtime 缓存（只读一次）。"""
    global _GEO_CITY_CENTERS
    if _GEO_CITY_CENTERS is not None:
        return _GEO_CITY_CENTERS
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "china_city.json")
    out: dict[str, tuple[float, float]] = {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for feat in (data or {}).get("features") or []:
            prop = (feat or {}).get("properties") or {}
            c = prop.get("center")
            if prop.get("name") and isinstance(c, (list, tuple)) and len(c) >= 2:
                out[str(prop["name"])] = (float(c[0]), float(c[1]))
    except Exception:  # noqa: BLE001
        out = {}
    _GEO_CITY_CENTERS = out
    return out


def _geo_haversine(a, b) -> float:
    if not a or not b:
        return 0.0
    lon1, lat1 = a
    lon2, lat2 = b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(min(1.0, h)))


def _geo_parse(v) -> datetime | None:
    try:
        return datetime.strptime(str(v)[:19], "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def _geo_weekday(day: str) -> int:
    try:
        return datetime.strptime(day[:10], "%Y-%m-%d").isoweekday() % 7
    except ValueError:
        return 0


def _geo_day_map(segments: list[dict], level: str, day_rule: str = "longest") -> dict[str, dict]:
    """时间线 → 每天归到哪个地区（默认当天停留最长；可 last/first）。"""
    by_day: dict[str, dict] = {}
    for seg in segments or []:
        a = _geo_parse(seg.get("start"))
        b = _geo_parse(seg.get("end"))
        if not a or not b or b < a:
            continue
        region = str(seg.get(level) or seg.get("city") or "")
        if not region:
            continue
        meta = {
            "province": str(seg.get("province") or ""),
            "city": str(seg.get("city") or ""),
            "district": str(seg.get("district") or ""),
        }
        d = datetime(a.year, a.month, a.day)
        while d.date() <= b.date():
            ds = max(a, d)
            de = min(b, d + timedelta(days=1))
            hours = (de - ds).total_seconds() / 3600.0
            if hours <= 0:
                # 单点段（start == end）也要把这一天算进该城市
                hours = 0.001
            if hours > 0:
                key = d.strftime("%Y-%m-%d")
                rec = by_day.setdefault(key, {"hours": defaultdict(float), "meta": {}, "first": {}, "last": {}})
                rec["hours"][region] += hours
                rec["meta"][region] = meta
                rec["first"].setdefault(region, int(a.timestamp()))
                rec["last"][region] = int(b.timestamp())
            d += timedelta(days=1)
    out: dict[str, dict] = {}
    for day, rec in by_day.items():
        if not rec["hours"]:
            continue
        if day_rule == "last":
            region = max(rec["last"], key=lambda r: rec["last"][r])
        elif day_rule == "first":
            region = min(rec["first"], key=lambda r: rec["first"][r])
        else:
            region = max(rec["hours"], key=lambda r: rec["hours"][r])
        out[day] = {"region": region, "meta": rec["meta"].get(region) or {}, "hours": rec["hours"][region]}
    return out


def _geo_daily_values(conn: sqlite3.Connection, person: str, keys: list[str], start: str, end: str) -> dict[str, dict[str, dict]]:
    if not keys:
        return {}
    placeholders = ",".join("?" for _ in keys)
    rows = conn.execute(
        f"SELECT metric_key, date, v_sum, n FROM {TABLE_PH_DAILY} "
        f"WHERE person_key = ? AND metric_key IN ({placeholders}) AND date >= ? AND date <= ?",
        (person, *keys, start, end),
    ).fetchall()
    out: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in rows:
        if r["v_sum"] is None:
            continue
        out[r["metric_key"]][r["date"]] = {"value": float(r["v_sum"]), "n": int(r["n"] or 0)}
    return out


def _geo_bucket(day: str, bucket: str) -> str:
    if bucket == "year":
        return day[:4]
    if bucket == "month":
        return day[:7]
    if bucket == "week":
        d = datetime.strptime(day[:10], "%Y-%m-%d")
        iso = d.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"
    return day


def _geo_stats(vals: list[tuple[str, float]], ns: list[int], agg: str) -> dict:
    if not vals:
        return {"value": None, "sum": 0, "count": 0, "samples": 0, "avg": None,
                "min": None, "max": None, "first": None, "last": None}
    ordered = sorted(vals, key=lambda x: x[0])
    nums = [float(v) for _, v in ordered]
    total = sum(nums)
    cnt = len(nums)
    samples = sum(int(n or 0) for n in ns)
    def rnd(x):
        return round(x, 4) if x is not None else None
    stats = {
        "value": None, "sum": rnd(total), "count": cnt, "samples": samples,
        "avg": rnd(total / cnt) if cnt else None, "min": rnd(min(nums)),
        "max": rnd(max(nums)), "first": rnd(nums[0]), "last": rnd(nums[-1]),
    }
    stats["value"] = {
        "sum": stats["sum"], "count": stats["count"], "avg": stats["avg"],
        "min": stats["min"], "max": stats["max"], "first": stats["first"], "last": stats["last"],
    }.get(agg, stats["avg"])
    return stats


def _geo_set(params: dict, *names: str) -> set[str]:
    out: set[str] = set()
    for n in names:
        raw = str(params.get(n) or "").strip()
        for x in raw.replace("，", ",").split(","):
            x = x.strip()
            if x:
                out.add(x)
    return out


def _geo_metric_keys(conn: sqlite3.Connection, params: dict) -> tuple[list[str], dict]:
    metrics = _metric_map(conn)
    raw = str(params.get("metrics") or params.get("metric") or "").strip()
    cats = _geo_set(params, "categories", "category")
    if raw:
        keys = _metric_keys(conn, params)
    elif cats:
        keys = [k for k, m in metrics.items() if m.get("enabled", 1) and str(m.get("category") or "other") in cats]
    else:
        keys = [k for k, m in metrics.items() if m.get("enabled", 1)]
    return [k for k in keys if k in metrics], metrics


def _geo_home(segments: list[dict], params: dict) -> str:
    explicit = str(params.get("home") or "").strip()
    if explicit:
        return explicit
    by: dict[str, int] = defaultdict(int)
    for s in segments or []:
        c = str(s.get("city") or "")
        if c:
            by[c] += int(s.get("samples") or 0)
    return max(by.items(), key=lambda x: x[1])[0] if by else ""


def _geo_collect(conn: sqlite3.Connection, params: dict, *, default_group: str = "region,metric",
                 default_bucket: str = "day") -> dict:
    person = _person(conn, params)
    start, end = _range(params, default_days=365)
    level = str(params.get("level") or "city").lower()
    if level not in ("province", "city", "district"):
        level = "city"
    bucket = str(params.get("bucket") or default_bucket).lower()
    if bucket not in ("day", "week", "month", "year", "total"):
        bucket = default_bucket
    agg = str(params.get("agg") or "avg").lower()
    if agg not in _GEO_AGGS:
        agg = "avg"
    group = [x.strip() for x in str(params.get("group") or default_group).replace("，", ",").split(",") if x.strip()]
    keys, metrics = _geo_metric_keys(conn, params)
    segs = _q_city_timeline(conn, {"person": person, "from": start, "to": end})["segments"]
    daymap = _geo_day_map(segs, level, str(params.get("day_rule") or "longest"))
    daily = _geo_daily_values(conn, person, keys, start, end)
    home = _geo_home(segs, params)
    regions_f = _geo_set(params, "regions", "region")
    provinces_f = _geo_set(params, "provinces", "province")
    cities_f = _geo_set(params, "cities", "city")
    districts_f = _geo_set(params, "districts", "district")
    only_away = str(params.get("only_away") or "").lower() in ("1", "true", "yes")
    exclude_home = str(params.get("exclude_home") or "").lower() in ("1", "true", "yes")
    sleep_zero = str(params.get("sleep_zero") or "skip").lower() != "include"
    groups: dict[tuple, dict] = {}
    for key in keys:
        meta_m = metrics.get(key) or {}
        cat = str(meta_m.get("category") or "other")
        for day, rec in (daily.get(key) or {}).items():
            info = daymap.get(day)
            if not info:
                continue
            meta = info.get("meta") or {}
            region = info.get("region") or ""
            if regions_f and region not in regions_f:
                continue
            if provinces_f and str(meta.get("province") or "") not in provinces_f:
                continue
            if cities_f and str(meta.get("city") or "") not in cities_f:
                continue
            if districts_f and str(meta.get("district") or "") not in districts_f:
                continue
            if home and only_away and str(meta.get("city") or "") == home:
                continue
            if home and exclude_home and str(meta.get("city") or "") == home:
                continue
            if sleep_zero and key == "sleep" and float(rec.get("value") or 0) <= 0:
                continue
            if "date" in group:
                bkey = _geo_bucket(day, bucket) if bucket != "total" else "total"
            elif "weekday" in group:
                bkey = str(_geo_weekday(day))
            else:
                bkey = "total"
            rkey = region if "region" in group else ""
            gkey = (rkey, bkey, key, cat)
            g = groups.setdefault(gkey, {
                "region": rkey, "bucket": bkey, "metric": key, "category": cat,
                "meta": meta, "vals": [], "ns": [],
            })
            g["vals"].append((day, float(rec.get("value") or 0)))
            g["ns"].append(int(rec.get("n") or 0))
    rows = []
    for (rkey, bkey, key, cat), g in groups.items():
        stats = _geo_stats(g["vals"], g["ns"], agg)
        meta = g.get("meta") or {}
        rows.append({
            **stats, "region": rkey or "全部", "province": meta.get("province") or "",
            "city": meta.get("city") or "", "district": meta.get("district") or "",
            "metric": key, "category": cat, "bucket": bkey,
        })
    try:
        min_days = int(str(params.get("min_days") or "0").strip() or 0)
    except (TypeError, ValueError):
        min_days = 0
    if min_days > 0:
        rows = [r for r in rows if int(r.get("count") or 0) >= min_days]
    order = str(params.get("order") or "").strip().lower()
    if order in ("value_desc", "value_asc"):
        rows.sort(key=lambda r: float(r.get("value") or 0), reverse=order == "value_desc")
    elif order in ("key_desc", "key_asc"):
        rows.sort(key=lambda r: (str(r.get("bucket") or ""), str(r.get("region") or ""), str(r.get("metric") or "")),
                  reverse=order == "key_desc")
    try:
        limit = int(str(params.get("limit") or "0").strip() or 0)
    except (TypeError, ValueError):
        limit = 0
    if limit > 0:
        rows = rows[:min(limit, 20000)]
    return {
        "person": person, "from": start, "to": end, "level": level, "bucket": bucket,
        "group": group, "agg": agg, "home": home, "rows": rows,
    }


def _q_geo_agg(conn: sqlite3.Connection, params: dict) -> dict:
    return _geo_collect(conn, params, default_group="region,metric", default_bucket="day")


def _q_city_stats(conn: sqlite3.Connection, params: dict) -> dict:
    p = dict(params or {})
    p.setdefault("group", "region,metric")
    p.setdefault("bucket", "total")
    p.setdefault("agg", "avg")
    res = _geo_collect(conn, p, default_group="region,metric", default_bucket="total")
    regions: dict[str, dict] = {}
    for row in res["rows"]:
        key = str(row.get("region") or "全部")
        reg = regions.setdefault(key, {
            "region": key, "province": row.get("province") or "",
            "city": row.get("city") or "", "district": row.get("district") or "",
            "days": 0, "metrics": {},
        })
        reg["metrics"][row.get("metric") or ""] = {
            k: row.get(k) for k in ("value", "sum", "avg", "count", "samples", "min", "max", "first", "last")
        }
        reg["days"] = max(int(reg.get("days") or 0), int(row.get("count") or 0))
    out = sorted(regions.values(), key=lambda r: (-int(r.get("days") or 0), str(r.get("region") or "")))
    return {"person": res["person"], "from": res["from"], "to": res["to"],
            "level": res["level"], "agg": res["agg"], "home": res["home"], "regions": out}


def _q_city_series(conn: sqlite3.Connection, params: dict) -> dict:
    p = dict(params or {})
    p.setdefault("group", "date,region,metric")
    p.setdefault("bucket", "day")
    p.setdefault("agg", "avg")
    res = _geo_collect(conn, p, default_group="date,region,metric", default_bucket="day")
    series: dict[tuple[str, str], dict] = {}
    for row in res["rows"]:
        key = (str(row.get("region") or ""), str(row.get("metric") or ""))
        s = series.setdefault(key, {
            "region": key[0], "metric": key[1], "category": row.get("category") or "",
            "points": [],
        })
        s["points"].append({
            "bucket": row.get("bucket"), "value": row.get("value"), "sum": row.get("sum"),
            "avg": row.get("avg"), "count": row.get("count"), "samples": row.get("samples"),
            "min": row.get("min"), "max": row.get("max"),
        })
    out = list(series.values())
    for s in out:
        s["points"].sort(key=lambda x: str(x.get("bucket") or ""))
    out.sort(key=lambda s: (str(s.get("region") or ""), str(s.get("metric") or "")))
    return {"person": res["person"], "from": res["from"], "to": res["to"],
            "level": res["level"], "bucket": res["bucket"], "agg": res["agg"],
            "home": res["home"], "series": out}


def _q_city_rank(conn: sqlite3.Connection, params: dict) -> dict:
    p = dict(params or {})
    p.setdefault("group", "region,metric")
    p.setdefault("agg", "sum")
    p.setdefault("order", "value_desc")
    res = _geo_collect(conn, p, default_group="region,metric", default_bucket="total")
    return {"person": res["person"], "from": res["from"], "to": res["to"],
            "level": res["level"], "agg": res["agg"], "home": res["home"],
            "ranking": res["rows"]}


def _q_city_matrix(conn: sqlite3.Connection, params: dict) -> dict:
    p = dict(params or {})
    p.setdefault("group", "region,date,metric")
    p.setdefault("bucket", "day")
    p.setdefault("agg", "sum")
    res = _geo_collect(conn, p, default_group="region,date,metric", default_bucket="day")
    return {"person": res["person"], "from": res["from"], "to": res["to"],
            "level": res["level"], "bucket": res["bucket"], "agg": res["agg"],
            "home": res["home"], "rows": res["rows"]}


def _q_city_hours(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    day = str(params.get("date") or params.get("from") or _today())[:10]
    level = str(params.get("level") or "city").lower()
    if level not in ("province", "city", "district"):
        level = "city"
    keys, metrics = _geo_metric_keys(conn, params)
    agg = str(params.get("agg") or "avg").lower()
    if agg not in _GEO_AGGS:
        agg = "avg"
    places = ",".join("?" for _ in keys) if keys else "''"
    args = [person, day, LOC_OK]
    if keys:
        args.extend(keys)
    rows = conn.execute(
        f"SELECT metric_key, time_str, value_num, province, city, district FROM {TABLE_PH_SAMPLES} "
        "WHERE person_key = ? AND date = ? AND loc_status = ? AND value_num IS NOT NULL "
        + (f"AND metric_key IN ({places}) " if keys else "")
        + "ORDER BY start_ts",
        args,
    ).fetchall()
    filters = {
        "regions": _geo_set(params, "regions", "region"),
        "provinces": _geo_set(params, "provinces", "province"),
        "cities": _geo_set(params, "cities", "city"),
        "districts": _geo_set(params, "districts", "district"),
    }
    sleep_zero = str(params.get("sleep_zero") or "skip").lower() != "include"
    groups: dict[tuple[str, int, str], dict] = {}
    for r in rows:
        if sleep_zero and r["metric_key"] == "sleep" and float(r["value_num"] or 0) <= 0:
            continue
        meta = {
            "province": r["province"] or "", "city": r["city"] or "", "district": r["district"] or "",
        }
        region = str(r[level] or r["city"] or "")
        if filters["regions"] and region not in filters["regions"]:
            continue
        if filters["provinces"] and meta["province"] not in filters["provinces"]:
            continue
        if filters["cities"] and meta["city"] not in filters["cities"]:
            continue
        if filters["districts"] and meta["district"] not in filters["districts"]:
            continue
        try:
            hour = int(str(r["time_str"] or "0")[:2])
        except ValueError:
            hour = 0
        gkey = (region, hour, r["metric_key"])
        g = groups.setdefault(gkey, {"region": region, "hour": hour, "metric": r["metric_key"],
                                     "meta": meta, "vals": [], "ns": []})
        g["vals"].append((f"{day} {hour:02d}", float(r["value_num"] or 0)))
        g["ns"].append(1)
    out = []
    for (region, hour, key), g in groups.items():
        stats = _geo_stats(g["vals"], g["ns"], agg)
        meta = g.get("meta") or {}
        out.append({**stats, "region": region, "province": meta.get("province") or "",
                    "city": meta.get("city") or "", "district": meta.get("district") or "",
                    "metric": key, "category": (metrics.get(key) or {}).get("category") or "",
                    "bucket": f"{hour:02d}:00", "hour": hour})
    out.sort(key=lambda r: (r.get("region") or "", r.get("hour") or 0, r.get("metric") or ""))
    return {"person": person, "date": day, "level": level, "agg": agg, "rows": out}


def _geo_trip_metrics(daily: dict, keys: list[str], start_day: str, end_day: str, agg: str = "avg") -> dict:
    out = {}
    for key in keys:
        vals = []
        ns = []
        for day, rec in (daily.get(key) or {}).items():
            if start_day <= day <= end_day:
                if key == "sleep" and float(rec.get("value") or 0) <= 0:
                    continue
                vals.append((day, float(rec.get("value") or 0)))
                ns.append(int(rec.get("n") or 0))
        out[key] = _geo_stats(vals, ns, agg)
    return out


def _q_trips(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params, default_days=365)
    keys, metrics = _geo_metric_keys(conn, params)
    if not keys:
        keys = ["steps", "sleep", "resting_hr"]
    agg = str(params.get("agg") or "avg").lower()
    if agg not in _GEO_AGGS:
        agg = "avg"
    try:
        max_trips = int(str(params.get("max_trips") or "50").strip() or 50)
    except (TypeError, ValueError):
        max_trips = 50
    try:
        gap_h = float(str(params.get("merge_gap_hours") or "36").strip() or 36)
    except (TypeError, ValueError):
        gap_h = 36.0
    try:
        min_h = float(str(params.get("min_hours") or "0").strip() or 0)
    except (TypeError, ValueError):
        min_h = 0.0
    segs = _q_city_timeline(conn, {"person": person, "from": start, "to": end})["segments"]
    home = _geo_home(segs, params)
    daily = _geo_daily_values(conn, person, keys, start, end)
    centers = _geo_city_centers()
    trips: list[dict] = []
    cur = None
    prev_end = None
    for seg in segs:
        city = str(seg.get("city") or "")
        if not city:
            continue
        a = _geo_parse(seg.get("start"))
        b = _geo_parse(seg.get("end"))
        if not a or not b:
            continue
        if city == home:
            if cur:
                trips.append(cur)
                cur = None
            prev_end = b
            continue
        if cur and prev_end and (a - prev_end).total_seconds() > gap_h * 3600:
            trips.append(cur)
            cur = None
        if cur is None:
            cur = {
                "cities": [], "start": seg.get("start"), "end": seg.get("end"),
                "samples": 0, "ts_start": a, "ts_end": b, "from": str(seg.get("start"))[:10],
                "to": str(seg.get("end"))[:10],
            }
        if city not in cur["cities"]:
            cur["cities"].append(city)
        cur["end"] = seg.get("end")
        cur["ts_end"] = b
        cur["to"] = str(seg.get("end"))[:10]
        cur["samples"] += int(seg.get("samples") or 0)
        prev_end = b
    if cur:
        trips.append(cur)
    out = []
    for t in trips:
        hours = (t["ts_end"] - t["ts_start"]).total_seconds() / 3600.0
        if hours < min_h:
            continue
        days = (t["ts_end"].date() - t["ts_start"].date()).days + 1
        km = 0.0
        for i in range(1, len(t["cities"])):
            km += _geo_haversine(centers.get(t["cities"][i - 1]), centers.get(t["cities"][i]))
        out.append({
            "cities": t["cities"], "start": t["start"], "end": t["end"],
            "days": days, "hours": round(hours, 1), "samples": t["samples"],
            "km": round(km), "from": t["from"], "to": t["to"],
            "metrics": _geo_trip_metrics(daily, keys, t["from"], t["to"], agg),
        })
    trip_total = len(out)
    out.sort(key=lambda t: str(t.get("start") or ""), reverse=True)
    if max_trips > 0:
        out = out[:min(max_trips, 500)]
    home_metrics = {}
    if home and segs:
        daymap = _geo_day_map(segs, "city")
        for key in keys:
            vals = []
            ns = []
            for day, rec in (daily.get(key) or {}).items():
                info = daymap.get(day) or {}
                if str(info.get("meta", {}).get("city") or "") != home:
                    continue
                if key == "sleep" and float(rec.get("value") or 0) <= 0:
                    continue
                vals.append((day, float(rec.get("value") or 0)))
                ns.append(int(rec.get("n") or 0))
            home_metrics[key] = _geo_stats(vals, ns, agg)
    return {"person": person, "from": start, "to": end, "home": home,
            "total": trip_total, "home_metrics": home_metrics, "trips": out}


def _q_user_sources(conn: sqlite3.Connection, params: dict) -> dict:
    person = str(params.get("person") or "").strip()
    sql = f"SELECT * FROM {TABLE_PH_SOURCES}"
    args: tuple = ()
    if person:
        sql += " WHERE person_key = ?"
        args = (person,)
    sql += " ORDER BY person_key, id"
    return {"sources": [dict(r) for r in conn.execute(sql, args)]}


def _q_metric_refs(conn: sqlite3.Connection, params: dict) -> dict:
    metric = str(params.get("metric") or "").strip()
    person = str(params.get("person") or "").strip()
    rows = [dict(r) for r in conn.execute(
        f"SELECT * FROM {TABLE_PH_METRIC_REFS}"
        + (" WHERE metric_key = ?" if metric else "")
        + " ORDER BY metric_key, gender, age_min, age_max, lifestage",
        (metric,) if metric else (),
    )]
    out = {"refs": rows, "effective": []}
    if person:
        refs = load_metric_refs(conn)
        profile = _user_profile(conn, person)
        age_m = age_months_on(profile[2], _today())
        keys = sorted({r["metric_key"] for r in rows})
        for k in keys:
            ref = resolve_metric_ref(refs, k, profile[0], profile[1], age_m)
            item = _ref_payload(ref) or {}
            item.update({
                "metric_key": k, "gender": profile[0], "lifestage": profile[1],
                "age_months": age_m, "age_years": (round(age_m / 12.0, 1) if age_m is not None else None),
            })
            out["effective"].append(item)
    return out


def _q_metric_ref(conn: sqlite3.Connection, params: dict) -> dict:
    metric = str(params.get("metric") or "").strip()
    if not metric:
        raise ValueError("缺少 metric")
    return _q_metric_refs(conn, params)


def _q_ref_check(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    metric = str(params.get("metric") or "").strip()
    start, end = _range(params)
    where = ["person_key = ?", "date >= ?", "date <= ?"]
    args: list[Any] = [person, start, end]
    if metric:
        where.append("metric_key = ?")
        args.append(metric)
    refs = load_metric_refs(conn)
    profile = _user_profile(conn, person)
    per_day = per_day_metric_keys(refs)
    sample_ok, swhere, sargs, daily_ok, dwhere, dargs = _split_ref_sources(
        where, args, per_day, metric
    )
    counts: dict[str, int] = {}
    stale = 0

    def _absorb(status: str, ver: str, day: str, age_m: int | None, mk: str, n: int) -> None:
        nonlocal stale
        counts[status or "unchecked"] = counts.get(status or "unchecked", 0) + n
        if age_m is None:
            age_m = age_months_on(profile[2], day)
        ref = resolve_metric_ref(refs, mk, profile[0], profile[1], age_m)
        if status and ref and str(ver or "") != _ref_ver(ref):
            stale += n

    if sample_ok:
        for r in conn.execute(
            f"SELECT metric_key, ref_status, ref_ver, date, age_months, COUNT(*) AS n "
            f"FROM {TABLE_PH_SAMPLES} WHERE " + " AND ".join(swhere)
            + " GROUP BY metric_key, ref_status, ref_ver, date, age_months",
            tuple(sargs),
        ).fetchall():
            _absorb(str(r["ref_status"] or ""), str(r["ref_ver"] or ""), r["date"],
                    r["age_months"], r["metric_key"], int(r["n"]))
    if daily_ok:
        for r in conn.execute(
            f"SELECT metric_key, ref_status, ref_ver, date FROM {TABLE_PH_DAILY} "
            "WHERE " + " AND ".join(dwhere) + " AND v_sum IS NOT NULL",
            tuple(dargs),
        ):
            _absorb(str(r["ref_status"] or ""), str(r["ref_ver"] or ""), r["date"],
                    None, r["metric_key"], 1)
    anomalies = []
    if sample_ok:
        for r in conn.execute(
            f"SELECT metric_key,value_num,date,time_str,ref_status FROM {TABLE_PH_SAMPLES} "
            "WHERE " + " AND ".join(swhere) + " AND ref_status NOT IN ('', 'normal') "
            "ORDER BY start_ts DESC LIMIT 50",
            tuple(sargs),
        ):
            anomalies.append({
                "metric": r["metric_key"], "value": r["value_num"],
                "date": r["date"], "time": r["time_str"], "status": r["ref_status"],
                "scope": "sample",
            })
    if daily_ok:
        for r in conn.execute(
            f"SELECT metric_key,v_sum,date,ref_status FROM {TABLE_PH_DAILY} "
            "WHERE " + " AND ".join(dwhere) + " AND v_sum IS NOT NULL "
            "AND ref_status NOT IN ('', 'normal') ORDER BY date DESC LIMIT 50",
            tuple(dargs),
        ):
            anomalies.append({
                "metric": r["metric_key"], "value": r["v_sum"],
                "date": r["date"], "time": "", "status": r["ref_status"],
                "scope": "day", "daily": True,
            })
    anomalies.sort(key=lambda x: (x["date"], x["time"]), reverse=True)
    anomalies = anomalies[:50]
    return {"person": person, "from": start, "to": end,
            "counts": counts, "stale": stale, "anomalies": anomalies}


_REF_STATUS_ALL = (
    "normal", "high", "low", "borderline_high", "borderline_low", "unchecked",
)


def _ref_status_list(params: dict) -> list[str]:
    raw = str(params.get("status") or params.get("ref_status") or "").strip().lower()
    if not raw or raw == "all":
        return []
    out = []
    for x in raw.replace("，", ",").split(","):
        x = x.strip()
        if x == "unchecked":
            x = ""
        if x in _REF_STATUS_ALL:
            out.append(x)
    return out


def _ref_scope(conn: sqlite3.Connection, params: dict):
    start, end = _range(params)
    person = str(params.get("person") or params.get("person_key") or "").strip()
    metric = str(params.get("metric") or "").strip()
    where = ["date >= ?", "date <= ?"]
    args: list[Any] = [start, end]
    if person:
        where.append("person_key = ?")
        args.append(person)
    if metric:
        where.append("metric_key = ?")
        args.append(metric)
    return start, end, person, metric, where, args


def _split_ref_sources(
    where: list[str], args: list[Any], per_day: set[str], metric: str,
) -> tuple[bool, list[str], list[Any], bool, list[str], list[Any]]:
    """把「样本级指标 / 按天指标」两类查询条件分开。

    返回 (sample_ok, sample_where, sample_args, daily_ok, daily_where, daily_args)：
      · 样本级指标（心率/血压…）仍查 ph_samples；
      · per_day 指标（步数/锻炼/饮水…）只查 ph_daily，一行 = 一天。
    """
    sample_ok = True
    swhere = list(where)
    sargs: list[Any] = list(args)
    if per_day:
        if metric and metric in per_day:
            sample_ok = False
        else:
            swhere.append("metric_key NOT IN (" + ",".join("?" for _ in per_day) + ")")
            sargs.extend(sorted(per_day))
    daily_ok = bool(per_day) and not (metric and metric not in per_day)
    dwhere = list(where)
    dargs: list[Any] = list(args)
    if daily_ok and not metric:
        dwhere.append("metric_key IN (" + ",".join("?" for _ in per_day) + ")")
        dargs.extend(sorted(per_day))
    return sample_ok, swhere, sargs, daily_ok, dwhere, dargs


def _ref_profiles(conn: sqlite3.Connection, person: str = "") -> dict[str, dict]:
    sql = f"SELECT * FROM {TABLE_PH_USERS}"
    args: tuple = ()
    if person:
        sql += " WHERE person_key = ?"
        args = (person,)
    return {r["person_key"]: dict(r) for r in conn.execute(sql, args)}


def _ref_status_meta(counts: dict[str, int]) -> dict:
    total = sum(counts.values())
    normal = counts.get("normal", 0)
    unchecked = counts.get("unchecked", 0)
    abnormal = total - normal - unchecked
    return {
        "total": total, "normal": normal, "abnormal": abnormal,
        "unchecked": unchecked,
        "abnormal_rate": round(abnormal / total * 100, 2) if total else 0.0,
        "counts": counts,
    }


def _q_ref_summary(conn: sqlite3.Connection, params: dict) -> dict:
    start, end, person, metric, where, args = _ref_scope(conn, params)
    refs = load_metric_refs(conn)
    per_day = per_day_metric_keys(refs)
    sample_ok, swhere, sargs, daily_ok, dwhere, dargs = _split_ref_sources(
        where, args, per_day, metric
    )
    counts: dict[str, int] = {}
    by_person: dict[str, dict[str, int]] = {}

    def _absorb(pk: str, status: str, n: int) -> None:
        key = status or "unchecked"
        counts[key] = counts.get(key, 0) + n
        bucket = by_person.setdefault(pk, {})
        bucket[key] = bucket.get(key, 0) + n

    if sample_ok:
        for r in conn.execute(
            f"SELECT person_key, ref_status, COUNT(*) AS n FROM {TABLE_PH_SAMPLES} "
            "WHERE " + " AND ".join(swhere) + " GROUP BY person_key, ref_status",
            tuple(sargs),
        ):
            _absorb(r["person_key"], str(r["ref_status"] or ""), int(r["n"]))
    if daily_ok:
        for r in conn.execute(
            f"SELECT person_key, ref_status, COUNT(*) AS n FROM {TABLE_PH_DAILY} "
            "WHERE " + " AND ".join(dwhere) + " AND v_sum IS NOT NULL "
            "GROUP BY person_key, ref_status",
            tuple(dargs),
        ):
            _absorb(r["person_key"], str(r["ref_status"] or ""), int(r["n"]))
    users = _ref_profiles(conn, person)
    person_rows = []
    for pk, c in by_person.items():
        meta = _ref_status_meta(c)
        meta.update({"person_key": pk, "name": (users.get(pk) or {}).get("name") or pk})
        person_rows.append(meta)
    person_rows.sort(key=lambda x: x["abnormal"], reverse=True)
    out = {"from": start, "to": end, "person": person or "all",
           "metric": metric or "all", ** _ref_status_meta(counts)}
    out["by_person"] = person_rows
    return out


def _q_ref_persons(conn: sqlite3.Connection, params: dict) -> dict:
    start, end, person, metric, where, args = _ref_scope(conn, params)
    users = _ref_profiles(conn, person)
    refs = load_metric_refs(conn)
    per_day = per_day_metric_keys(refs)
    sample_ok, swhere, sargs, daily_ok, dwhere, dargs = _split_ref_sources(
        where, args, per_day, metric
    )
    counts: dict[str, dict[str, int]] = {}

    def _absorb(pk: str, status: str, n: int) -> None:
        key = status or "unchecked"
        bucket = counts.setdefault(pk, {})
        bucket[key] = bucket.get(key, 0) + n

    if sample_ok:
        for r in conn.execute(
            f"SELECT person_key, ref_status, COUNT(*) AS n FROM {TABLE_PH_SAMPLES} "
            "WHERE " + " AND ".join(swhere) + " GROUP BY person_key, ref_status",
            tuple(sargs),
        ):
            _absorb(r["person_key"], str(r["ref_status"] or ""), int(r["n"]))
    if daily_ok:
        for r in conn.execute(
            f"SELECT person_key, ref_status, COUNT(*) AS n FROM {TABLE_PH_DAILY} "
            "WHERE " + " AND ".join(dwhere) + " AND v_sum IS NOT NULL "
            "GROUP BY person_key, ref_status",
            tuple(dargs),
        ):
            _absorb(r["person_key"], str(r["ref_status"] or ""), int(r["n"]))
    rows = []
    for pk, u in users.items():
        meta = _ref_status_meta(counts.get(pk, {}))
        meta.update({"person_key": pk, "name": u.get("name") or pk})
        rows.append(meta)
    rows.sort(key=lambda x: x["abnormal"], reverse=True)
    return {"from": start, "to": end, "metric": metric or "all", "persons": rows}


def _q_ref_metrics(conn: sqlite3.Connection, params: dict) -> dict:
    start, end, person, metric, where, args = _ref_scope(conn, params)
    users = _ref_profiles(conn, person)
    refs = load_metric_refs(conn)
    metrics = _metric_map(conn)
    per_day = per_day_metric_keys(refs)
    sample_ok, swhere, sargs, daily_ok, dwhere, dargs = _split_ref_sources(
        where, args, per_day, metric
    )
    agg: dict[str, dict] = {}
    stale = 0

    def _absorb(mk: str, status: str, n: int) -> None:
        nonlocal stale
        item = agg.setdefault(mk, {
            "metric": mk, "title": (metrics.get(mk) or {}).get("title") or mk,
            "unit": (metrics.get(mk) or {}).get("unit") or "", "counts": {},
        })
        key = status or "unchecked"
        item["counts"][key] = item["counts"].get(key, 0) + n

    if sample_ok:
        for r in conn.execute(
            f"SELECT person_key, metric_key, date, age_months, ref_status, ref_ver, COUNT(*) AS n "
            f"FROM {TABLE_PH_SAMPLES} WHERE " + " AND ".join(swhere)
            + " GROUP BY person_key, metric_key, date, age_months, ref_status, ref_ver",
            tuple(sargs),
        ):
            n = int(r["n"])
            _absorb(r["metric_key"], str(r["ref_status"] or ""), n)
            u = users.get(r["person_key"]) or {}
            age_m = r["age_months"]
            if age_m is None:
                age_m = age_months_on(u.get("birth_date"), r["date"])
            ref = resolve_metric_ref(refs, r["metric_key"], u.get("gender", ""), u.get("lifestage", ""), age_m)
            if r["ref_status"] and ref and str(r["ref_ver"] or "") != _ref_ver(ref):
                stale += n
    if daily_ok:
        for r in conn.execute(
            f"SELECT person_key, metric_key, date, ref_status, ref_ver FROM {TABLE_PH_DAILY} "
            "WHERE " + " AND ".join(dwhere) + " AND v_sum IS NOT NULL",
            tuple(dargs),
        ):
            _absorb(r["metric_key"], str(r["ref_status"] or ""), 1)
            u = users.get(r["person_key"]) or {}
            age_m = age_months_on(u.get("birth_date"), r["date"])
            ref = resolve_metric_ref(refs, r["metric_key"], u.get("gender", ""), u.get("lifestage", ""), age_m)
            if r["ref_status"] and ref and str(r["ref_ver"] or "") != _ref_ver(ref):
                stale += 1
    out = []
    for item in agg.values():
        meta = _ref_status_meta(item.pop("counts"))
        meta.update(item)
        out.append(meta)
    out.sort(key=lambda x: x["abnormal"], reverse=True)
    return {"from": start, "to": end, "person": person or "all",
            "metric": metric or "all", "metrics": out, "stale": stale}


def _q_ref_timeline(conn: sqlite3.Connection, params: dict) -> dict:
    start, end, person, metric, where, args = _ref_scope(conn, params)
    bucket = str(params.get("bucket") or "day").strip().lower()
    exprs = {
        "day": "date", "week": "strftime('%Y-W%W', date)",
        "month": "substr(date, 1, 7)", "year": "substr(date, 1, 4)",
    }
    expr = exprs.get(bucket, exprs["day"])
    if bucket not in exprs:
        bucket = "day"
    statuses = _ref_status_list(params)
    status_sql = ""
    if statuses:
        status_sql = " AND ref_status IN (" + ",".join("?" for _ in statuses) + ")"
    refs = load_metric_refs(conn)
    per_day = per_day_metric_keys(refs)
    sample_ok, swhere, sargs, daily_ok, dwhere, dargs = _split_ref_sources(
        where, args, per_day, metric
    )
    merged: dict[tuple[str, str], int] = {}
    if sample_ok:
        qargs = list(sargs) + (list(statuses) if statuses else [])
        for r in conn.execute(
            f"SELECT {expr} AS bucket, ref_status, COUNT(*) AS n FROM {TABLE_PH_SAMPLES} "
            "WHERE " + " AND ".join(swhere) + status_sql
            + " GROUP BY bucket, ref_status",
            tuple(qargs),
        ):
            key = (str(r["bucket"] or ""), str(r["ref_status"] or "") or "unchecked")
            merged[key] = merged.get(key, 0) + int(r["n"])
    if daily_ok:
        qargs = list(dargs) + (list(statuses) if statuses else [])
        for r in conn.execute(
            f"SELECT {expr} AS bucket, ref_status, COUNT(*) AS n FROM {TABLE_PH_DAILY} "
            "WHERE " + " AND ".join(dwhere) + status_sql + " AND v_sum IS NOT NULL"
            + " GROUP BY bucket, ref_status",
            tuple(qargs),
        ):
            key = (str(r["bucket"] or ""), str(r["ref_status"] or "") or "unchecked")
            merged[key] = merged.get(key, 0) + int(r["n"])
    points = [{"bucket": b, "status": s, "count": n}
              for (b, s), n in sorted(merged.items(), key=lambda kv: kv[0][0])]
    return {"from": start, "to": end, "person": person or "all",
            "metric": metric or "all", "bucket": bucket, "points": points}


def _q_ref_series(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    metric = str(params.get("metric") or "").strip()
    if not metric:
        raise ValueError("缺少 metric")
    metrics = _metric_map(conn)
    metric = resolve_metric(metric, metrics, build_alias_index(metrics)) or metric
    start, end, _, _, _, _ = _ref_scope(conn, {"person": person, "metric": metric, **params})
    try:
        limit = max(1, min(int(params.get("limit") or 500), 5000))
        offset = max(0, int(params.get("offset") or 0))
    except (TypeError, ValueError):
        limit, offset = 500, 0
    users = _ref_profiles(conn, person)
    refs = load_metric_refs(conn)
    u = users.get(person) or {}
    metrics = _metric_map(conn)
    meta = metrics.get(metric) or {}
    rows = []
    if metric in per_day_metric_keys(refs):
        # 按天指标：序列就是每天的合计值
        for r in conn.execute(
            f"SELECT date, v_sum, ref_status, ref_ver FROM {TABLE_PH_DAILY} "
            "WHERE person_key = ? AND metric_key = ? AND date >= ? AND date <= ? "
            "AND v_sum IS NOT NULL ORDER BY date LIMIT ? OFFSET ?",
            (person, metric, start, end, limit, offset),
        ):
            age_m = age_months_on(u.get("birth_date"), r["date"])
            ref = resolve_metric_ref(refs, metric, u.get("gender", ""), u.get("lifestage", ""), age_m)
            status = str(r["ref_status"] or "")
            rows.append({
                "id": None, "date": r["date"], "time": "",
                "value": r["v_sum"], "unit": meta.get("unit") or "", "age_months": age_m,
                "status": status, "stale": bool(status and ref and str(r["ref_ver"] or "") != _ref_ver(ref)),
                "source": "daily", "daily": True, "ref": _ref_payload(ref),
            })
        return {"person": person, "metric": metric, "title": meta.get("title") or metric,
                "from": start, "to": end, "limit": limit, "offset": offset, "rows": rows}
    for r in conn.execute(
        f"SELECT id, date, time_str, start_ts, value_num, value_text, unit, age_months, "
        f"ref_status, ref_ver, source_key FROM {TABLE_PH_SAMPLES} "
        "WHERE person_key = ? AND metric_key = ? AND date >= ? AND date <= ? "
        "ORDER BY start_ts, id LIMIT ? OFFSET ?",
        (person, metric, start, end, limit, offset),
    ):
        age_m = r["age_months"]
        if age_m is None:
            age_m = age_months_on(u.get("birth_date"), r["date"])
        ref = resolve_metric_ref(refs, metric, u.get("gender", ""), u.get("lifestage", ""), age_m)
        status = str(r["ref_status"] or "")
        rows.append({
            "id": r["id"], "date": r["date"], "time": r["time_str"],
            "value": r["value_num"] if r["value_num"] is not None else r["value_text"],
            "unit": r["unit"] or meta.get("unit") or "", "age_months": age_m,
            "status": status, "stale": bool(status and ref and str(r["ref_ver"] or "") != _ref_ver(ref)),
            "source": r["source_key"], "ref": _ref_payload(ref),
        })
    return {"person": person, "metric": metric, "title": meta.get("title") or metric,
            "from": start, "to": end, "limit": limit, "offset": offset, "rows": rows}


def _q_ref_abnormal(conn: sqlite3.Connection, params: dict) -> dict:
    start, end, person, metric, where, args = _ref_scope(conn, params)
    statuses = _ref_status_list(params)
    try:
        limit = max(1, min(int(params.get("limit") or 100), 1000))
        offset = max(0, int(params.get("offset") or 0))
    except (TypeError, ValueError):
        limit, offset = 100, 0
    users = _ref_profiles(conn, person)
    refs = load_metric_refs(conn)
    metrics = _metric_map(conn)
    per_day = per_day_metric_keys(refs)
    fetch = limit + offset  # 两路各取前 fetch 条，合并后截断即可覆盖分页

    def _status_filter(parts: list[str], values: list[Any]) -> None:
        if statuses:
            parts.append("ref_status IN (" + ",".join("?" for _ in statuses) + ")")
            values.extend(statuses)
        else:
            parts.append("ref_status NOT IN ('', 'normal')")

    rows = []
    # 1) 样本级指标（心率/血压/体重…）
    swhere = list(where)
    sargs: list[Any] = list(args)
    if per_day:
        swhere.append("metric_key NOT IN (" + ",".join("?" for _ in per_day) + ")")
        sargs.extend(sorted(per_day))
    _status_filter(swhere, sargs)
    if not (metric and metric in per_day):
        for r in conn.execute(
            f"SELECT person_key, metric_key, date, time_str, value_num, value_text, unit, "
            f"age_months, ref_status, ref_ver, source_key FROM {TABLE_PH_SAMPLES} "
            "WHERE " + " AND ".join(swhere)
            + " ORDER BY start_ts DESC, id DESC LIMIT ?",
            tuple(sargs) + (fetch,),
        ):
            u = users.get(r["person_key"]) or {}
            age_m = r["age_months"]
            if age_m is None:
                age_m = age_months_on(u.get("birth_date"), r["date"])
            ref = resolve_metric_ref(refs, r["metric_key"], u.get("gender", ""), u.get("lifestage", ""), age_m)
            status = str(r["ref_status"] or "")
            rows.append({
                "person": r["person_key"], "name": u.get("name") or r["person_key"],
                "metric": r["metric_key"],
                "title": (metrics.get(r["metric_key"]) or {}).get("title") or r["metric_key"],
                "value": r["value_num"] if r["value_num"] is not None else r["value_text"],
                "unit": r["unit"] or (metrics.get(r["metric_key"]) or {}).get("unit") or "",
                "date": r["date"], "time": r["time_str"], "age_months": age_m,
                "status": status,
                "stale": bool(status and ref and str(r["ref_ver"] or "") != _ref_ver(ref)),
                "source": r["source_key"], "scope": "sample", "ref": _ref_payload(ref),
            })
    # 2) 按天判定的指标（步数/锻炼/饮水…）：一行 = 一天合计
    if per_day:
        dwhere = list(where)
        dargs: list[Any] = list(args)
        if metric:
            if metric not in per_day:
                dwhere.append("1 = 0")
        else:
            dwhere.append("metric_key IN (" + ",".join("?" for _ in per_day) + ")")
            dargs.extend(sorted(per_day))
        _status_filter(dwhere, dargs)
        dwhere.append("v_sum IS NOT NULL")
        for r in conn.execute(
            f"SELECT person_key, metric_key, date, v_sum, ref_status, ref_ver "
            f"FROM {TABLE_PH_DAILY} WHERE " + " AND ".join(dwhere)
            + " ORDER BY date DESC LIMIT ?",
            tuple(dargs) + (fetch,),
        ):
            u = users.get(r["person_key"]) or {}
            age_m = age_months_on(u.get("birth_date"), r["date"])
            ref = resolve_metric_ref(refs, r["metric_key"], u.get("gender", ""), u.get("lifestage", ""), age_m)
            status = str(r["ref_status"] or "")
            rows.append({
                "person": r["person_key"], "name": u.get("name") or r["person_key"],
                "metric": r["metric_key"],
                "title": (metrics.get(r["metric_key"]) or {}).get("title") or r["metric_key"],
                "value": r["v_sum"],
                "unit": (metrics.get(r["metric_key"]) or {}).get("unit") or "",
                "date": r["date"], "time": "", "age_months": age_m,
                "status": status,
                "stale": bool(status and ref and str(r["ref_ver"] or "") != _ref_ver(ref)),
                "source": "daily", "scope": "day", "daily": True, "ref": _ref_payload(ref),
            })
    rows.sort(key=lambda x: (x["date"], x["time"] or "23:59:59"), reverse=True)
    total = len(rows)
    rows = rows[offset:offset + limit]
    return {"from": start, "to": end, "person": person or "all", "metric": metric or "all",
            "status": params.get("status") or "abnormal", "limit": limit, "offset": offset,
            "total": total, "rows": rows}


def _q_ref_latest(conn: sqlite3.Connection, params: dict) -> dict:
    base = _q_latest(conn, params)
    statuses = _ref_status_list(params)
    abnormal_only = bool(params.get("abnormal_only")) or str(
        params.get("status") or "").strip().lower() == "abnormal"
    rows = []
    for item in base.get("metrics", []):
        status = str(item.get("status") or "")
        if abnormal_only and status in ("", "normal"):
            continue
        if statuses and (status or "unchecked") not in statuses:
            continue
        rows.append(item)
    return {"person": base.get("person"), "rows": rows}


def _q_ref_coverage(conn: sqlite3.Connection, params: dict) -> dict:
    start, end, person, metric, where, args = _ref_scope(conn, params)
    users = _ref_profiles(conn, person)
    refs = load_metric_refs(conn)
    per_day = per_day_metric_keys(refs)
    sample_ok, swhere, sargs, daily_ok, dwhere, dargs = _split_ref_sources(
        where, args, per_day, metric
    )
    total = checked = unchecked = stale = age_missing = 0
    by_person: dict[str, dict] = {}
    by_metric: dict[str, dict] = {}

    def _absorb(pk: str, mk: str, status: str, n: int, ref, is_stale: bool, no_age: bool) -> None:
        nonlocal total, checked, unchecked, stale, age_missing
        total += n
        if status:
            checked += n
        else:
            unchecked += n
        if is_stale:
            stale += n
        if no_age:
            age_missing += n
        for bucket in (
            by_person.setdefault(pk, {"total": 0, "checked": 0, "unchecked": 0, "stale": 0}),
            by_metric.setdefault(mk, {"total": 0, "checked": 0, "unchecked": 0, "stale": 0}),
        ):
            bucket["total"] += n
            bucket["checked" if status else "unchecked"] += n
            if is_stale:
                bucket["stale"] += n

    if sample_ok:
        for r in conn.execute(
            f"SELECT person_key, metric_key, date, age_months, ref_status, ref_ver, COUNT(*) AS n "
            f"FROM {TABLE_PH_SAMPLES} WHERE " + " AND ".join(swhere)
            + " GROUP BY person_key, metric_key, date, age_months, ref_status, ref_ver",
            tuple(sargs),
        ):
            n = int(r["n"])
            u = users.get(r["person_key"]) or {}
            age_m = r["age_months"]
            no_age = age_m is None
            if no_age:
                age_m = age_months_on(u.get("birth_date"), r["date"])
            ref = resolve_metric_ref(refs, r["metric_key"], u.get("gender", ""), u.get("lifestage", ""), age_m)
            _absorb(
                r["person_key"], r["metric_key"], str(r["ref_status"] or ""), n, ref,
                bool(r["ref_status"] and ref and str(r["ref_ver"] or "") != _ref_ver(ref)),
                no_age,
            )
    if daily_ok:
        for r in conn.execute(
            f"SELECT person_key, metric_key, date, ref_status, ref_ver FROM {TABLE_PH_DAILY} "
            "WHERE " + " AND ".join(dwhere) + " AND v_sum IS NOT NULL",
            tuple(dargs),
        ):
            u = users.get(r["person_key"]) or {}
            age_m = age_months_on(u.get("birth_date"), r["date"])
            ref = resolve_metric_ref(refs, r["metric_key"], u.get("gender", ""), u.get("lifestage", ""), age_m)
            _absorb(
                r["person_key"], r["metric_key"], str(r["ref_status"] or ""), 1, ref,
                bool(r["ref_status"] and ref and str(r["ref_ver"] or "") != _ref_ver(ref)),
                age_m is None,
            )
    return {
        "from": start, "to": end, "person": person or "all", "metric": metric or "all",
        "total": total, "checked": checked, "unchecked": unchecked,
        "stale": stale, "age_missing": age_missing,
        "coverage_pct": round(checked / total * 100, 2) if total else 0.0,
        "by_person": by_person, "by_metric": by_metric,
    }


def _q_ref_rank(conn: sqlite3.Connection, params: dict) -> dict:
    start, end, person, metric, where, args = _ref_scope(conn, params)
    try:
        limit = max(1, min(int(params.get("limit") or 50), 500))
        min_total = max(1, int(params.get("min_total") or 1))
    except (TypeError, ValueError):
        limit, min_total = 50, 1
    metrics = _metric_map(conn)
    refs = load_metric_refs(conn)
    per_day = per_day_metric_keys(refs)
    sample_ok, swhere, sargs, daily_ok, dwhere, dargs = _split_ref_sources(
        where, args, per_day, metric
    )
    agg: dict[str, dict] = {}

    def _absorb(mk: str, status: str, n: int) -> None:
        item = agg.setdefault(mk, {"metric": mk, "title": (metrics.get(mk) or {}).get("title") or mk,
                                   "unit": (metrics.get(mk) or {}).get("unit") or "",
                                   "counts": {}})
        key = status or "unchecked"
        item["counts"][key] = item["counts"].get(key, 0) + n

    if sample_ok:
        for r in conn.execute(
            f"SELECT metric_key, ref_status, COUNT(*) AS n FROM {TABLE_PH_SAMPLES} "
            "WHERE " + " AND ".join(swhere) + " GROUP BY metric_key, ref_status",
            tuple(sargs),
        ):
            _absorb(r["metric_key"], str(r["ref_status"] or ""), int(r["n"]))
    if daily_ok:
        for r in conn.execute(
            f"SELECT metric_key, ref_status, COUNT(*) AS n FROM {TABLE_PH_DAILY} "
            "WHERE " + " AND ".join(dwhere) + " AND v_sum IS NOT NULL "
            "GROUP BY metric_key, ref_status",
            tuple(dargs),
        ):
            _absorb(r["metric_key"], str(r["ref_status"] or ""), int(r["n"]))
    rows = []
    for item in agg.values():
        counts = item.pop("counts")
        meta = _ref_status_meta(counts)
        if meta["total"] < min_total:
            continue
        meta.update(item)
        rows.append(meta)
    rows.sort(key=lambda x: (x["abnormal_rate"], x["abnormal"]), reverse=True)
    return {"from": start, "to": end, "person": person or "all",
            "metric": metric or "all", "min_total": min_total, "rank": rows[:limit]}


def _q_ref_source(conn: sqlite3.Connection, params: dict) -> dict:
    start, end, person, metric, where, args = _ref_scope(conn, params)
    refs = load_metric_refs(conn)
    per_day = per_day_metric_keys(refs)
    sample_ok, swhere, sargs, daily_ok, dwhere, dargs = _split_ref_sources(
        where, args, per_day, metric
    )
    agg: dict[str, dict] = {}

    def _absorb(src: str, status: str, n: int) -> None:
        item = agg.setdefault(src, {"source": src, "counts": {}})
        key = status or "unchecked"
        item["counts"][key] = item["counts"].get(key, 0) + n

    if sample_ok:
        for r in conn.execute(
            f"SELECT source_key, ref_status, COUNT(*) AS n FROM {TABLE_PH_SAMPLES} "
            "WHERE " + " AND ".join(swhere) + " GROUP BY source_key, ref_status",
            tuple(sargs),
        ):
            _absorb(r["source_key"] or "unknown", str(r["ref_status"] or ""), int(r["n"]))
    if daily_ok:
        for r in conn.execute(
            f"SELECT ref_status, COUNT(*) AS n FROM {TABLE_PH_DAILY} "
            "WHERE " + " AND ".join(dwhere) + " AND v_sum IS NOT NULL GROUP BY ref_status",
            tuple(dargs),
        ):
            _absorb("daily", str(r["ref_status"] or ""), int(r["n"]))
    rows = []
    for item in agg.values():
        meta = _ref_status_meta(item.pop("counts"))
        meta.update(item)
        rows.append(meta)
    rows.sort(key=lambda x: x["total"], reverse=True)
    return {"from": start, "to": end, "person": person or "all",
            "metric": metric or "all", "sources": rows}


def _q_ref_hour(conn: sqlite3.Connection, params: dict) -> dict:
    start, end, person, metric, where, args = _ref_scope(conn, params)
    refs = load_metric_refs(conn)
    per_day = per_day_metric_keys(refs)
    # 按天判定的指标没有「小时」维度，分时只统计样本级指标
    if per_day:
        if metric and metric in per_day:
            return {"from": start, "to": end, "person": person or "all",
                    "metric": metric or "all", "points": []}
        where = list(where) + ["metric_key NOT IN (" + ",".join("?" for _ in per_day) + ")"]
        args = list(args) + sorted(per_day)
    points = []
    for r in conn.execute(
        f"SELECT substr(time_str,1,2) AS hour, ref_status, COUNT(*) AS n "
        f"FROM {TABLE_PH_SAMPLES} WHERE " + " AND ".join(where)
        + " GROUP BY hour, ref_status ORDER BY hour",
        tuple(args),
    ):
        points.append({"hour": str(r["hour"] or "00"), "status": str(r["ref_status"] or "") or "unchecked",
                       "count": int(r["n"])})
    return {"from": start, "to": end, "person": person or "all",
            "metric": metric or "all", "points": points}


def _q_ref_streaks(conn: sqlite3.Connection, params: dict) -> dict:
    start, end, person, metric, where, args = _ref_scope(conn, params)
    try:
        limit = max(1, min(int(params.get("limit") or 50), 500))
    except (TypeError, ValueError):
        limit = 50
    users = _ref_profiles(conn, person)
    metrics = _metric_map(conn)
    refs = load_metric_refs(conn)
    per_day = per_day_metric_keys(refs)
    sample_ok, swhere, sargs, daily_ok, dwhere, dargs = _split_ref_sources(
        where, args, per_day, metric
    )
    rank = {"high": 5, "borderline_high": 4, "low": 3, "borderline_low": 2,
            "normal": 1, "": 0}
    daily: dict[tuple[str, str], dict[str, str]] = {}

    def _absorb_day(pk: str, mk: str, day: str, status: str) -> None:
        map_ = daily.setdefault((pk, mk), {})
        if rank.get(status, 0) >= rank.get(map_.get(day, ""), 0):
            map_[day] = status

    if sample_ok:
        for r in conn.execute(
            f"SELECT person_key, metric_key, date, ref_status "
            f"FROM {TABLE_PH_SAMPLES} WHERE " + " AND ".join(swhere)
            + " GROUP BY person_key, metric_key, date, ref_status",
            tuple(sargs),
        ):
            _absorb_day(r["person_key"], r["metric_key"], r["date"], str(r["ref_status"] or ""))
    if daily_ok:
        for r in conn.execute(
            f"SELECT person_key, metric_key, date, ref_status FROM {TABLE_PH_DAILY} "
            "WHERE " + " AND ".join(dwhere) + " AND v_sum IS NOT NULL",
            tuple(dargs),
        ):
            _absorb_day(r["person_key"], r["metric_key"], r["date"], str(r["ref_status"] or ""))
    out = []
    for (pk, mk), days in daily.items():
        dates = sorted(days)
        cur_start = prev = None
        cur_status = ""
        for d in dates:
            st = days[d]
            abnormal = st not in ("", "normal")
            if not abnormal:
                if cur_start and prev:
                    out.append((pk, mk, cur_start, prev, cur_status))
                cur_start = prev = None
                cur_status = ""
                continue
            try:
                current = datetime.strptime(d, "%Y-%m-%d")
            except ValueError:
                continue
            if cur_start and prev and current - datetime.strptime(prev, "%Y-%m-%d") == timedelta(days=1):
                prev = d
                if rank.get(st, 0) > rank.get(cur_status, 0):
                    cur_status = st
            else:
                if cur_start and prev:
                    out.append((pk, mk, cur_start, prev, cur_status))
                cur_start = prev = d
                cur_status = st
        if cur_start and prev:
            out.append((pk, mk, cur_start, prev, cur_status))
    rows = []
    for pk, mk, ds, de, st in out:
        days_n = (datetime.strptime(de, "%Y-%m-%d") - datetime.strptime(ds, "%Y-%m-%d")).days + 1
        rows.append({
            "person": pk, "name": (users.get(pk) or {}).get("name") or pk,
            "metric": mk, "title": (metrics.get(mk) or {}).get("title") or mk,
            "start": ds, "end": de, "days": days_n, "status": st,
        })
    rows.sort(key=lambda x: (x["days"], x["end"]), reverse=True)
    return {"from": start, "to": end, "person": person or "all",
            "metric": metric or "all", "limit": limit, "streaks": rows[:limit]}


def _q_workout_stats(conn: sqlite3.Connection, params: dict) -> dict:
    person = _person(conn, params)
    start, end = _range(params, default_days=30)
    activity = str(params.get("type") or "").strip()
    where = ["person_key = ?"]
    args: list[Any] = [person]
    if activity:
        where.append("activity_type = ?")
        args.append(activity)
    rows = conn.execute(
        f"SELECT * FROM {TABLE_PH_WORKOUTS} WHERE {' AND '.join(where)} ORDER BY start_ts DESC",
        tuple(args),
    ).fetchall()
    rows = [r for r in rows
            if start <= datetime.utcfromtimestamp(r["start_ts"]).strftime("%Y-%m-%d") <= end]
    agg: dict[str, dict] = {}
    total = {"count": 0, "duration_sec": 0, "energy_kcal": 0.0, "distance_m": 0.0}
    for r in rows:
        typ = r["activity_type"] or "workout"
        item = agg.setdefault(typ, {"type": typ, "count": 0, "duration_sec": 0,
                                    "energy_kcal": 0.0, "distance_m": 0.0})
        dur = int(r["duration_sec"] or 0)
        energy = float(r["energy_kcal"] or 0)
        dist = float(r["distance_m"] or 0)
        item["count"] += 1
        item["duration_sec"] += dur
        item["energy_kcal"] += energy
        item["distance_m"] += dist
        total["count"] += 1
        total["duration_sec"] += dur
        total["energy_kcal"] += energy
        total["distance_m"] += dist
    rows_out = list(agg.values())
    for item in rows_out:
        item["duration_min"] = round(item["duration_sec"] / 60.0, 1)
        item["energy_kcal"] = round(item["energy_kcal"], 1)
        item["distance_m"] = round(item["distance_m"], 1)
    rows_out.sort(key=lambda x: x["duration_sec"], reverse=True)
    return {"person": person, "from": start, "to": end,
            "total": {**total, "duration_min": round(total["duration_sec"] / 60.0, 1)},
            "types": rows_out}


_QUERY_FUNCS = {
    "ph_users": _q_users,
    "ph_metrics": _q_metrics,
    "ph_overview": _q_overview,
    "ph_daily": _q_daily,
    "ph_trend": _q_trend,
    "ph_series": _q_series,
    "ph_summary": _q_summary,
    "ph_latest": _q_latest,
    "ph_user_sources": _q_user_sources,
    "ph_metric_refs": _q_metric_refs,
    "ph_metric_ref": _q_metric_ref,
    "ph_ref_check": _q_ref_check,
    "ph_ref_summary": _q_ref_summary,
    "ph_ref_persons": _q_ref_persons,
    "ph_ref_metrics": _q_ref_metrics,
    "ph_ref_timeline": _q_ref_timeline,
    "ph_ref_series": _q_ref_series,
    "ph_ref_abnormal": _q_ref_abnormal,
    "ph_ref_latest": _q_ref_latest,
    "ph_ref_coverage": _q_ref_coverage,
    "ph_ref_rank": _q_ref_rank,
    "ph_ref_source": _q_ref_source,
    "ph_ref_hour": _q_ref_hour,
    "ph_ref_streaks": _q_ref_streaks,
    "ph_workout_stats": _q_workout_stats,
    "ph_audit": _q_audit,
    "ph_calendar": _q_calendar,
    "ph_hourly": _q_hourly,
    "ph_weekday": _q_weekday,
    "ph_records": _q_records,
    "ph_detail": _q_records,
    "ph_query": _q_query,
    "ph_status": _q_status,
    "ph_compare": _q_compare,
    "ph_rank": _q_rank,
    "ph_sources": _q_sources,
    "ph_meta": _q_meta,
    "ph_periods": _q_periods,
    "ph_geo_summary": _q_geo_summary,
    "ph_geo_points": _q_geo_points,
    "ph_geo_agg": _q_geo_agg,
    "ph_city_stats": _q_city_stats,
    "ph_city_series": _q_city_series,
    "ph_city_rank": _q_city_rank,
    "ph_city_matrix": _q_city_matrix,
    "ph_city_hours": _q_city_hours,
    "ph_trips": _q_trips,
    "ph_city_timeline": _q_city_timeline,
    "ph_sleep": _q_sleep,
    "ph_workouts": _q_workouts,
}


def run_query(db_path: str, query_type: str, params: dict | None = None) -> dict:
    qtype = str(query_type or "").strip().lower()
    func = _QUERY_FUNCS.get(qtype)
    if func is None:
        raise ValueError(f"未知查询类型: {query_type}")
    conn = open_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        data = func(conn, params or {})
        return {"success": True, "type": qtype, "data": data}
    finally:
        conn.close()


