"""事件存储：独立表结构、配置 CRUD 与通用查询（periods / events / summary）。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

TABLE_CONFIGS = "event_store_configs"
TABLE_EVENTS = "event_store_events"

# 汇总允许的维度与指标
GROUP_BY_MAP = {
    "entity": "entity_id",
    "date": "substr(time,1,10)",
    "month": "substr(time,1,7)",
    "year": "substr(time,1,4)",
    "state": "state",
    "entity_state": "entity_state",
    "hour": "substr(time,12,2)",
    "weekday": "CAST(strftime('%w', substr(time,1,10)) AS INTEGER)",
}
METRICS = ("count", "state_dist", "first_time", "last_time",
           "distinct_entities", "distinct_states")


def ensure_tables(conn: sqlite3.Connection) -> None:
    """幂等建表（不改动任何其他模块的表）。"""
    conn.execute(
        f"""CREATE TABLE IF NOT EXISTS {TABLE_CONFIGS} (
            entity_id           TEXT PRIMARY KEY,
            name                TEXT NOT NULL DEFAULT '',
            room                TEXT NOT NULL DEFAULT '',
            enabled             INTEGER NOT NULL DEFAULT 1,
            attr_path           TEXT NOT NULL DEFAULT '',
            attr_source         TEXT NOT NULL DEFAULT '',
            entity_state_source TEXT NOT NULL DEFAULT '',
            entity_state_mode   TEXT NOT NULL DEFAULT 'raw',
            created_at          TEXT NOT NULL DEFAULT '',
            updated_at          TEXT NOT NULL DEFAULT ''
        )"""
    )
    # 幂等迁移：老表补 entity_state_mode 列（raw=直接采集，delta=本次减上次）
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({TABLE_CONFIGS})").fetchall()}
    if "entity_state_mode" not in cols:
        conn.execute(
            f"ALTER TABLE {TABLE_CONFIGS} ADD COLUMN entity_state_mode TEXT NOT NULL DEFAULT 'raw'"
        )
        conn.commit()
    conn.execute(
        f"""CREATE TABLE IF NOT EXISTS {TABLE_EVENTS} (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id     TEXT NOT NULL DEFAULT '',
            time          TEXT NOT NULL DEFAULT '',
            state         TEXT NOT NULL DEFAULT '',
            state_attr    TEXT NOT NULL DEFAULT '',
            entity_state  TEXT NOT NULL DEFAULT ''
        )"""
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_es_entity_time ON {TABLE_EVENTS} (entity_id, time)"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_es_time ON {TABLE_EVENTS} (time)"
    )


def list_configs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM {TABLE_CONFIGS} ORDER BY entity_id"
    ).fetchall()]


def save_config(conn: sqlite3.Connection, body: dict[str, Any], now: str) -> dict[str, Any]:
    eid = str(body.get("entity_id") or "").strip()
    if not eid:
        raise ValueError("缺少 entity_id")
    name = str(body.get("name") or "").strip()
    room = str(body.get("room") or "").strip()
    enabled = 1 if body.get("enabled", 1) else 0
    attr_path = str(body.get("attr_path") or "").strip()
    attr_source = str(body.get("attr_source") or "").strip()
    entity_state_source = str(body.get("entity_state_source") or "").strip()
    entity_state_mode = str(body.get("entity_state_mode") or "raw").strip()
    if entity_state_mode not in ("raw", "delta"):
        entity_state_mode = "raw"
    conn.execute(
        f"""INSERT INTO {TABLE_CONFIGS}
            (entity_id, name, room, enabled, attr_path, attr_source,
             entity_state_source, entity_state_mode, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(entity_id) DO UPDATE SET
                name = excluded.name,
                room = excluded.room,
                enabled = excluded.enabled,
                attr_path = excluded.attr_path,
                attr_source = excluded.attr_source,
                entity_state_source = excluded.entity_state_source,
                entity_state_mode = excluded.entity_state_mode,
                updated_at = excluded.updated_at""",
        (eid, name, room, enabled, attr_path, attr_source,
         entity_state_source, entity_state_mode, now, now),
    )
    conn.commit()
    return {"success": True, "entity_id": eid}


def delete_config(conn: sqlite3.Connection, entity_id: str) -> None:
    conn.execute(f"DELETE FROM {TABLE_CONFIGS} WHERE entity_id = ?", (entity_id,))
    conn.commit()


def insert_event(conn: sqlite3.Connection, row: dict[str, Any]) -> int:
    cur = conn.execute(
        f"""INSERT INTO {TABLE_EVENTS}
            (entity_id, time, state, state_attr, entity_state)
            VALUES (?, ?, ?, ?, ?)""",
        (
            str(row.get("entity_id") or ""),
            str(row.get("time") or "")[:19],
            str(row.get("state") or ""),
            str(row.get("state_attr") or ""),
            str(row.get("entity_state") or ""),
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def _norm_time(value: str, end: bool = False) -> str:
    """把 YYYY-MM-DD / YYYY-MM-DD HH:MM:SS 归一化到 19 位。"""
    s = str(value or "").strip()
    if len(s) == 10:
        return s + (" 23:59:59" if end else " 00:00:00")
    return s[:19]


def _where(params: dict[str, Any]) -> tuple[str, list[Any]]:
    """组装三类查询共享的过滤条件。"""
    where: list[str] = []
    args: list[Any] = []
    entities = [x.strip() for x in str(params.get("entities") or "").split(",") if x.strip()]
    if entities:
        where.append("entity_id IN (" + ",".join("?" for _ in entities) + ")")
        args.extend(entities)
    date = str(params.get("date") or "").strip()
    start = str(params.get("start") or "").strip()
    end = str(params.get("end") or "").strip()
    if date:
        where.append("time >= ? AND time <= ?")
        args.extend([_norm_time(date), _norm_time(date, True)])
    else:
        if start:
            where.append("time >= ?")
            args.append(_norm_time(start))
        if end:
            where.append("time <= ?")
            args.append(_norm_time(end, True))
    for key in ("state", "entity_state"):
        vals = [x.strip() for x in str(params.get(key) or "").split(",") if x.strip()]
        if vals:
            where.append(f"{key} IN (" + ",".join("?" for _ in vals) + ")")
            args.extend(vals)
    return ("WHERE " + " AND ".join(where)) if where else "", args


def query_periods(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    """年 / 指定年的月 / 指定年月的日 + 条数。"""
    where, args = _where(params)
    year = str(params.get("year") or "").strip()
    month = str(params.get("month") or "").strip()
    if year and month:
        where_sql = (where + " AND " if where else "WHERE ") + "substr(time,1,7) = ?"
        rows = conn.execute(
            f"SELECT substr(time,1,10) AS label, COUNT(*) AS c "
            f"FROM {TABLE_EVENTS} {where_sql} GROUP BY label ORDER BY label DESC",
            args + [f"{year}-{int(month):02d}"],
        ).fetchall()
        return {"level": "day", "year": year, "month": f"{year}-{int(month):02d}",
                "items": [{"date": r["label"], "count": r["c"]} for r in rows]}
    if year:
        where_sql = (where + " AND " if where else "WHERE ") + "substr(time,1,4) = ?"
        rows = conn.execute(
            f"SELECT substr(time,1,7) AS label, COUNT(*) AS c "
            f"FROM {TABLE_EVENTS} {where_sql} GROUP BY label ORDER BY label DESC",
            args + [year],
        ).fetchall()
        return {"level": "month", "year": year,
                "items": [{"month": r["label"], "count": r["c"]} for r in rows]}
    rows = conn.execute(
        f"SELECT substr(time,1,4) AS label, COUNT(*) AS c "
        f"FROM {TABLE_EVENTS} {where} GROUP BY label ORDER BY label DESC",
        args,
    ).fetchall()
    return {"level": "year",
            "items": [{"year": r["label"], "count": r["c"]} for r in rows]}


def query_events(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    """多实体 + 时间段明细查询（分页）。"""
    where, args = _where(params)
    conn.row_factory = sqlite3.Row
    total = conn.execute(
        f"SELECT COUNT(*) AS c FROM {TABLE_EVENTS} {where}", args
    ).fetchone()["c"]
    try:
        page = max(1, int(params.get("page", 1) or 1))
    except Exception:
        page = 1
    try:
        size = max(1, min(500, int(params.get("limit", 0) or 0)))
    except Exception:
        size = 0
    if size <= 0:
        try:
            size = max(1, min(500, int(params.get("size", 20) or 20)))
        except Exception:
            size = 20
    order = "ASC" if str(params.get("order") or "").lower() == "asc" else "DESC"
    rows = conn.execute(
        f"SELECT * FROM {TABLE_EVENTS} {where} ORDER BY time {order}, id {order} LIMIT ? OFFSET ?",
        args + [size, (page - 1) * size],
    ).fetchall()
    return {"success": True, "total": total, "page": page, "size": size,
            "items": [dict(r) for r in rows]}


def query_summary(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    """通用汇总：group_by（可组合） + metrics（可组合）。"""
    where, args = _where(params)
    conn.row_factory = sqlite3.Row
    raw_gb = str(params.get("group_by") or "entity").strip()
    dims = [x.strip() for x in raw_gb.split(",") if x.strip() in GROUP_BY_MAP] or ["entity"]
    raw_m = str(params.get("metrics") or "count,state_dist").strip()
    metrics = [x.strip() for x in raw_m.split(",") if x.strip() in METRICS] or ["count"]

    exprs = [GROUP_BY_MAP[d] for d in dims]
    sel_cols = [f"{e} AS g{i}" for i, e in enumerate(exprs)]
    sel_cols.append("COUNT(*) AS c")
    sel_cols.append("MIN(time) AS first_time")
    sel_cols.append("MAX(time) AS last_time")
    sel_cols.append("COUNT(DISTINCT entity_id) AS distinct_entities")
    sel_cols.append("COUNT(DISTINCT state) AS distinct_states")
    sql = (
        f"SELECT {', '.join(sel_cols)} FROM {TABLE_EVENTS} {where} "
        f"GROUP BY {', '.join(exprs)} ORDER BY {' DESC, '.join(exprs)}"
    )
    rows = conn.execute(sql, args).fetchall()

    groups = []
    for r in rows:
        g: dict[str, Any] = {dims[i]: r[f"g{i}"] for i in range(len(dims))}
        if "count" in metrics:
            g["count"] = r["c"]
        if "first_time" in metrics:
            g["first_time"] = r["first_time"]
        if "last_time" in metrics:
            g["last_time"] = r["last_time"]
        if "distinct_entities" in metrics:
            g["distinct_entities"] = r["distinct_entities"]
        if "distinct_states" in metrics:
            g["distinct_states"] = r["distinct_states"]
        if "state_dist" in metrics:
            sub_where = where + (" AND " if where else "WHERE ")
            sub_conds = [f"{GROUP_BY_MAP[d]} = ?" for d in dims]
            sub_args = list(args) + [r[f"g{i}"] for i in range(len(dims))]
            sd = conn.execute(
                f"SELECT state, COUNT(*) AS c FROM {TABLE_EVENTS} "
                f"{sub_where}{' AND '.join(sub_conds)} GROUP BY state ORDER BY c DESC",
                sub_args,
            ).fetchall()
            g["state_dist"] = {x["state"]: x["c"] for x in sd}
        groups.append(g)

    total = conn.execute(f"SELECT COUNT(*) AS c FROM {TABLE_EVENTS} {where}", args).fetchone()["c"]
    return {"success": True, "total": total, "group_by": dims, "metrics": metrics,
            "groups": groups}
