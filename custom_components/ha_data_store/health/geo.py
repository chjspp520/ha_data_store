"""用「一生足迹」给 ph_samples / ph_workouts 回填坐标与省市区县。

复用 footprint_geo_fill 的 9 种定位情况，不重新实现算法。
足迹匹配不区分 user。
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any

from ..footprint_geo_fill import _load_index, _locate, has_footprint_data
from . import store
from .const import COORD_SOURCE, LOC_NO_FOOTPRINT, LOC_OK

_LOGGER = logging.getLogger(__name__)
_last_run: dict[str, float] = {}
_BATCH = 500


def _debounce(key: str, seconds: float = 30.0) -> bool:
    now = time.time()
    if now - _last_run.get(key, 0.0) < seconds:
        return False
    _last_run[key] = now
    return True


def _ref_ts(row: dict, rule: str) -> int:
    start = int(row.get("start_ts") or 0)
    end = int(row.get("end_ts") or start)
    if rule == "mid" and end > start:
        return start + (end - start) // 2
    if rule == "end":
        return end
    return start


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def fill_health_coords(
    db_path: str,
    mode: str = "missing",
    start: str | None = None,
    end: str | None = None,
    days: list[str] | None = None,
    debounce: bool = False,
) -> dict:
    t0 = time.time()
    if debounce and not _debounce("health"):
        return {"success": True, "skipped": True, "reason": "30 秒内已跑过"}
    ok, why = has_footprint_data(db_path)
    if not ok:
        return {"success": False, "error": why}

    day_list = sorted({str(d).strip() for d in (days or []) if str(d).strip()})
    if day_list:
        min_day, max_day = day_list[0], day_list[-1]
        only_days = set(day_list)
    else:
        if not start and not end:
            end = _today()
            start = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        start = (start or end)[:10]
        end = (end or start)[:10]
        if end < start:
            return {"success": False, "error": "结束日期早于开始日期"}
        min_day, max_day = start, end
        only_days = None

    conn = store.open_db(db_path)
    conn.row_factory = store.sqlite3.Row
    try:
        index, times, prev_last = _load_index(conn, min_day, max_day, only_days)
        if not index:
            return {"success": True, "scanned": 0, "matched": 0, "skipped": 0,
                    "kinds": {}, "no_footprint": 0, "elapsed_ms": int((time.time() - t0) * 1000)}

        rules = {
            r["metric_key"]: (r["loc_rule"] or "start")
            for r in conn.execute("SELECT metric_key, loc_rule FROM ph_metrics")
        }
        where = []
        args: list[Any] = []
        if day_list:
            where.append("date IN (" + ",".join("?" for _ in day_list) + ")")
            args.extend(day_list)
        else:
            where.append("date >= ? AND date <= ?")
            args.extend([min_day, max_day])
        if mode != "all":
            where.append("(lon IS NULL OR COALESCE(loc_status, '') <> 'ok')")
        rows = conn.execute(
            "SELECT * FROM ph_samples WHERE " + " AND ".join(where) + " ORDER BY date, start_ts",
            tuple(args),
        ).fetchall()

        scanned = matched = 0
        kinds: dict[str, int] = {}
        no_fp = 0
        updates: list[tuple] = []
        misses: list[tuple] = []
        for r in rows:
            scanned += 1
            d = dict(r)
            rule = rules.get(d["metric_key"], "start")
            ref_ts = _ref_ts(d, rule)
            local = store.local_dt_from_ts(ref_ts)  # epoch 即字面墙钟，无需偏移
            hit = _locate(local.strftime("%Y-%m-%d"), local, index, times, prev_last)
            if hit is None:
                no_fp += 1
                misses.append((LOC_NO_FOOTPRINT, d["id"]))
                continue
            lon, lat, province, city, district, kind = hit
            kinds[kind] = kinds.get(kind, 0) + 1
            updates.append((
                lon, lat, province or "", city or "", district or "",
                COORD_SOURCE, LOC_OK, kind, d["id"],
            ))
            matched += 1
            if len(updates) >= _BATCH:
                _flush(conn, updates, misses)
                updates, misses = [], []

        if updates or misses:
            _flush(conn, updates, misses)

        # 锻炼：起点/终点两套位置
        w_scanned = w_matched = 0
        try:
            w_scanned, w_matched = _fill_workouts(conn, mode, day_list, min_day, max_day, index, times, prev_last)
        except Exception:
            _LOGGER.debug("[ph] 锻炼坐标回填失败", exc_info=True)
        conn.commit()
        return {
            "success": True,
            "scanned": scanned, "matched": matched, "skipped": scanned - matched,
            "kinds": kinds, "no_footprint": no_fp,
            "workouts": {"scanned": w_scanned, "matched": w_matched},
            "elapsed_ms": int((time.time() - t0) * 1000),
        }
    except Exception as exc:  # noqa: BLE001
        _LOGGER.exception("[ph] 回填坐标失败")
        return {"success": False, "error": str(exc)}
    finally:
        conn.close()


def _flush(conn, updates: list[tuple], misses: list[tuple]) -> None:
    if updates:
        conn.executemany(
            "UPDATE ph_samples SET lon = ?, lat = ?, "
            "province = COALESCE(NULLIF(?, ''), province), "
            "city = COALESCE(NULLIF(?, ''), city), "
            "district = COALESCE(NULLIF(?, ''), district), "
            "coord_source = ?, loc_status = ?, loc_kind = ? WHERE id = ?",
            updates,
        )
    if misses:
        conn.executemany(
            "UPDATE ph_samples SET loc_status = ? WHERE id = ?",
            misses,
        )
    conn.commit()


def _fill_workouts(conn, mode: str, day_list: list[str], min_day: str, max_day: str,
                   index: dict, times: dict, prev_last: dict) -> tuple[int, int]:
    where = []
    args: list[Any] = []
    if day_list:
        where.append("date(start_ts, 'unixepoch', 'localtime') IN (" + ",".join("?" for _ in day_list) + ")")
        args.extend(day_list)
    else:
        where.append("date(start_ts, 'unixepoch', 'localtime') >= ?")
        where.append("date(start_ts, 'unixepoch', 'localtime') <= ?")
        args.extend([min_day, max_day])
    if mode != "all":
        where.append("(start_lon IS NULL OR COALESCE(loc_status, '') <> 'ok')")
    rows = conn.execute(
        "SELECT * FROM ph_workouts WHERE " + " AND ".join(where), tuple(args)
    ).fetchall()
    scanned = matched = 0
    now = store.now_str()
    for r in rows:
        scanned += 1
        st = datetime.fromtimestamp(int(r["start_ts"]))
        et = datetime.fromtimestamp(int(r["end_ts"]))
        hs = _locate(st.strftime("%Y-%m-%d"), st, index, times, prev_last)
        he = _locate(et.strftime("%Y-%m-%d"), et, index, times, prev_last)
        if hs is None and he is None:
            conn.execute(
                "UPDATE ph_workouts SET loc_status = ?, loc_updated_at = ? WHERE id = ?",
                (LOC_NO_FOOTPRINT, now, r["id"]),
            )
            continue
        slon, slat, sp, sc, sd, sk = hs or (None, None, "", "", "", "")
        elon, elat, ep, ec, ed, ek = he or (None, None, "", "", "", "")
        conn.execute(
            "UPDATE ph_workouts SET start_lon = ?, start_lat = ?, "
            "start_province = COALESCE(NULLIF(?, ''), start_province), "
            "start_city = COALESCE(NULLIF(?, ''), start_city), "
            "start_district = COALESCE(NULLIF(?, ''), start_district), start_loc_kind = ?, "
            "end_lon = ?, end_lat = ?, "
            "end_province = COALESCE(NULLIF(?, ''), end_province), "
            "end_city = COALESCE(NULLIF(?, ''), end_city), "
            "end_district = COALESCE(NULLIF(?, ''), end_district), end_loc_kind = ?, "
            "coord_source = ?, loc_status = ?, loc_updated_at = ? WHERE id = ?",
            (slon, slat, sp or "", sc or "", sd or "", sk,
             elon, elat, ep or "", ec or "", ed or "", ek,
             COORD_SOURCE, LOC_OK, now, r["id"]),
        )
        matched += 1
    return scanned, matched


def auto_fill_days(db_path: str, days: list[str]) -> dict:
    return fill_health_coords(db_path, mode="missing", days=days, debounce=True)
