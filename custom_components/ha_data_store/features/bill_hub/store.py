"""个人账单独立采集模块的表与数据访问（仿个人健康 health/store.py）。

两张表：
  bill_hub_users    用户（**每个用户一个 token**，POST 上报按 token 定位用户）
  bill_hub_sources  用户的数据源（HA 实体 + 数组路径 + **逐字段映射**）

与个人健康的差异：账单没有「指标」概念，数据源直接映射到 personal_bills 的列。
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import sqlite3
import time
from typing import Any

_LOGGER = logging.getLogger(__name__)


def _conn(db_path: str) -> sqlite3.Connection:
    c = sqlite3.connect(db_path, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def ensure_tables(conn: sqlite3.Connection) -> None:
    """建表 + 兼容迁移（幂等）。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bill_hub_users (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            person_key    TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name          TEXT NOT NULL DEFAULT '',
            token         TEXT NOT NULL DEFAULT '',
            enabled       INTEGER NOT NULL DEFAULT 1,
            remark        TEXT NOT NULL DEFAULT '',
            created_at    TEXT NOT NULL DEFAULT '',
            updated_at    TEXT NOT NULL DEFAULT '',
            last_post_at  TEXT NOT NULL DEFAULT '',
            last_post_ip  TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bill_hub_sources (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            person_key    TEXT NOT NULL DEFAULT '',
            name          TEXT NOT NULL DEFAULT '',
            entity_id     TEXT NOT NULL DEFAULT '',
            attr_path     TEXT NOT NULL DEFAULT '',
            field_mapping TEXT NOT NULL DEFAULT '{}',
            collect_mode  TEXT NOT NULL DEFAULT 'change',
            interval_sec  INTEGER NOT NULL DEFAULT 300,
            unique_fields TEXT NOT NULL DEFAULT 'person_key,bill_no',
            dedup_window INTEGER NOT NULL DEFAULT 1000,
            enabled       INTEGER NOT NULL DEFAULT 1,
            last_at       TEXT NOT NULL DEFAULT '',
            last_count    INTEGER NOT NULL DEFAULT 0,
            last_error    TEXT NOT NULL DEFAULT '',
            last_state_at TEXT NOT NULL DEFAULT '',
            created_at    TEXT NOT NULL DEFAULT '',
            updated_at    TEXT NOT NULL DEFAULT ''
        )
    """)
    # ⚠️ 先迁移老表结构（补 person_key 列），再建依赖该列的索引
    _migrate_old(conn)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_bhs_person ON bill_hub_sources (person_key)"
    )
    conn.commit()


def _migrate_old(conn: sqlite3.Connection) -> None:
    """兼容早期版本：无 person_key 的 sources 表、独立的 tokens 表。

    · 旧 sources 表：补 person_key 列（默认空串），保留原有行
    · 旧 tokens 表：token 迁到 users（按 source_id 反查 person_key），
      迁完删掉旧表（token 语义已变为「每用户一个」）
    · 旧格式 token（24 位纯 hex，与全局 API Key 长得一样，容易混淆）→
      重新生成成 32 位 base64url（与个人健康同款，一眼可辨）
    """
    # 旧 sources 表缺 person_key → 补列
    cols = {r[1] for r in conn.execute("PRAGMA table_info(bill_hub_sources)")}
    if "person_key" not in cols:
        conn.execute("ALTER TABLE bill_hub_sources ADD COLUMN person_key TEXT NOT NULL DEFAULT ''")
    for col, typ, default in (
        ("name", "TEXT", "''"), ("last_error", "TEXT", "''"),
        ("last_state_at", "TEXT", "''"),
        ("created_at", "TEXT", "''"), ("updated_at", "TEXT", "''"),
        ("collect_mode", "TEXT", "'change'"),
        ("interval_sec", "INTEGER", "300"),
        ("unique_fields", "TEXT", "'person_key,bill_no'"),
        ("dedup_window", "INTEGER", "1000"),
    ):
        if col not in cols:
            conn.execute(f"ALTER TABLE bill_hub_sources ADD COLUMN {col} {typ} NOT NULL DEFAULT {default}")

    # 旧格式 token（24 位纯 hex）→ 换成 32 位 base64url（与个人健康同款）
    try:
        legacy = re.compile(r"^[0-9a-f]{24}$")
        rows = conn.execute("SELECT person_key, token FROM bill_hub_users").fetchall()
        changed = 0
        for r in rows:
            tok = str(r[1] or "")
            if tok and legacy.match(tok):
                conn.execute(
                    "UPDATE bill_hub_users SET token=?, updated_at=? WHERE person_key=?",
                    (secrets.token_urlsafe(24), _now(), str(r[0])),
                )
                changed += 1
        if changed:
            conn.commit()
            _LOGGER.info("[billhub] 已把 %d 个旧格式 token 换成 base64url（避免与全局 Key 混淆）", changed)
    except sqlite3.Error:
        pass

    # 旧 tokens 表 → users
    has_old = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='bill_hub_tokens'"
    ).fetchone()[0]
    if not has_old:
        return
    try:
        # 外部可能传裸连接（无 row_factory）→ 临时用 Row 才能 dict(row)
        prev_factory = conn.row_factory
        conn.row_factory = sqlite3.Row
        tcols = {r[1] for r in conn.execute("PRAGMA table_info(bill_hub_tokens)")}
        rows = conn.execute("SELECT * FROM bill_hub_tokens").fetchall()
        for r in rows:
            d = dict(r)
            sid = int(d.get("source_id") or 0)
            person = ""
            if sid and "source_id" in tcols:
                srow = conn.execute(
                    "SELECT person_key FROM bill_hub_sources WHERE id=?", (sid,)
                ).fetchone()
                person = str(srow["person_key"] or "") if srow else ""
            if not person:
                person = str(d.get("name") or "").strip() or "default"
            token = str(d.get("token") or "")
            if not token:
                continue
            exists = conn.execute(
                "SELECT id FROM bill_hub_users WHERE token=?", (token,)
            ).fetchone()
            if exists:
                continue
            now = time.strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                "INSERT INTO bill_hub_users (person_key,name,token,enabled,created_at,updated_at) "
                "VALUES (?,?,?,1,?,?)",
                (person, str(d.get("name") or person), token, now, now),
            )
        conn.execute("DROP TABLE bill_hub_tokens")
        conn.commit()
    except sqlite3.Error:
        pass
    finally:
        try:
            conn.row_factory = prev_factory
        except Exception:
            pass


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def list_users(db_path: str, with_token: bool = False) -> list[dict[str, Any]]:
    conn = _conn(db_path)
    try:
        ensure_tables(conn)
        rows = [dict(r) for r in conn.execute("SELECT * FROM bill_hub_users ORDER BY id")]
        if not with_token:
            for r in rows:
                r.pop("token", None)
        # 记录数 + 最后一条数据时间：直接从 personal_bills 统计（按 person_key）
        stats: dict[str, dict[str, Any]] = {}
        try:
            for r in conn.execute(
                "SELECT person_key, COUNT(*) AS n, MAX(bill_time) AS last_time "
                "FROM personal_bills GROUP BY person_key"
            ):
                stats[str(r["person_key"] or "")] = {
                    "bill_count": int(r["n"] or 0),
                    "last_bill_time": str(r["last_time"] or ""),
                }
        except sqlite3.Error:
            pass
        for r in rows:
            n = conn.execute(
                "SELECT COUNT(*) FROM bill_hub_sources WHERE person_key = ?",
                (r["person_key"],),
            ).fetchone()[0]
            r["source_count"] = int(n)
            st = stats.get(str(r["person_key"] or ""), {})
            r["bill_count"] = int(st.get("bill_count", 0))
            r["last_bill_time"] = str(st.get("last_bill_time", ""))
        return rows
    finally:
        conn.close()


def get_user_by_token(db_path: str, token: str) -> dict[str, Any] | None:
    conn = _conn(db_path)
    try:
        ensure_tables(conn)
        r = conn.execute(
            "SELECT * FROM bill_hub_users WHERE token = ? AND enabled = 1", (token,)
        ).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


def save_user(db_path: str, body: dict[str, Any]) -> dict[str, Any]:
    """新增/更新用户；token 为空则自动生成（每个用户一个）。"""
    now = _now()
    pid = str(body.get("person_key") or "").strip()
    if not pid:
        return {"success": False, "error": "用户标识（person_key）不能为空"}
    if not re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fa5]{1,64}", pid):
        return {"success": False, "error": "person_key 仅支持字母/数字/下划线/中划线/中文，最长 64 字"}
    token_in = str(body.get("token") or "").strip()
    if token_in and not re.fullmatch(r"[A-Za-z0-9_\-]{8,128}", token_in):
        return {"success": False, "error": "token 仅支持字母/数字/下划线/中划线，长度 8~128"}
    name = str(body.get("name") or "").strip()
    remark = str(body.get("remark") or "").strip()
    enabled = 0 if str(body.get("enabled", "1")).lower() in ("0", "false", "no") else 1
    conn = _conn(db_path)
    try:
        ensure_tables(conn)
        row = conn.execute(
            "SELECT id, token FROM bill_hub_users WHERE person_key = ? COLLATE NOCASE", (pid,)
        ).fetchone()
        if row:
            token = str(body.get("token") or row["token"] or "")
            conn.execute(
                "UPDATE bill_hub_users SET name=?, remark=?, enabled=?, token=?, updated_at=? "
                "WHERE person_key=? COLLATE NOCASE",
                (name, remark, enabled, token, now, pid),
            )
            uid = int(row["id"])
        else:
            token = str(body.get("token") or "") or secrets.token_urlsafe(24)
            cur = conn.execute(
                "INSERT INTO bill_hub_users (person_key,name,token,enabled,remark,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (pid, name, token, enabled, remark, now, now),
            )
            uid = int(cur.lastrowid)
        conn.commit()
        return {"success": True, "id": uid, "person_key": pid, "token": token}
    finally:
        conn.close()


def delete_user(db_path: str, person_key: str) -> dict[str, Any]:
    conn = _conn(db_path)
    try:
        ensure_tables(conn)
        conn.execute("DELETE FROM bill_hub_sources WHERE person_key = ? COLLATE NOCASE", (person_key,))
        conn.execute("DELETE FROM bill_hub_users WHERE person_key = ? COLLATE NOCASE", (person_key,))
        conn.commit()
        return {"success": True}
    finally:
        conn.close()


def list_sources(db_path: str, person_key: str = "") -> list[dict[str, Any]]:
    conn = _conn(db_path)
    try:
        ensure_tables(conn)
        if person_key:
            rows = conn.execute(
                "SELECT * FROM bill_hub_sources WHERE person_key = ? COLLATE NOCASE ORDER BY id",
                (person_key,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM bill_hub_sources ORDER BY id").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["field_mapping"] = json.loads(d.get("field_mapping") or "{}")
            except Exception:
                d["field_mapping"] = {}
            out.append(d)
        return out
    finally:
        conn.close()


def save_source(db_path: str, body: dict[str, Any]) -> dict[str, Any]:
    """新增/更新数据源（person_key + 实体 + 字段映射）。"""
    now = _now()
    sid = int(body.get("id") or 0)
    person_key = str(body.get("person_key") or "").strip()
    if not person_key:
        return {"success": False, "error": "缺少 person_key"}
    name = str(body.get("name") or "").strip()
    entity_id = str(body.get("entity_id") or "").strip()
    attr_path = str(body.get("attr_path") or "").strip()
    mapping = body.get("field_mapping") or {}
    if isinstance(mapping, str):
        try:
            mapping = json.loads(mapping)
        except Exception:
            mapping = {}
    collect_mode = str(body.get("collect_mode") or "change").strip().lower()
    if collect_mode not in ("change", "interval"):
        collect_mode = "change"
    try:
        interval_sec = max(30, int(body.get("interval_sec") or 300))
    except (TypeError, ValueError):
        interval_sec = 300
    unique_fields = str(body.get("unique_fields") or "person_key,bill_no").strip()
    # 去重窗口：比对最近 N 条已有账单的指纹（用户可选，避免与全表比对太耗资源）
    try:
        dedup_window = max(50, min(20000, int(body.get("dedup_window") or 1000)))
    except (TypeError, ValueError):
        dedup_window = 1000
    enabled = 0 if str(body.get("enabled", "1")).lower() in ("0", "false", "no") else 1
    conn = _conn(db_path)
    try:
        ensure_tables(conn)
        if sid:
            conn.execute(
                "UPDATE bill_hub_sources SET person_key=?,name=?,entity_id=?,attr_path=?,"
                "field_mapping=?,collect_mode=?,interval_sec=?,unique_fields=?,dedup_window=?,"
                "enabled=?,updated_at=? WHERE id=?",
                (person_key, name, entity_id, attr_path,
                 json.dumps(mapping, ensure_ascii=False), collect_mode, interval_sec,
                 unique_fields, dedup_window, enabled, now, sid),
            )
        else:
            cur = conn.execute(
                "INSERT INTO bill_hub_sources (person_key,name,entity_id,attr_path,field_mapping,"
                "collect_mode,interval_sec,unique_fields,dedup_window,enabled,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (person_key, name, entity_id, attr_path,
                 json.dumps(mapping, ensure_ascii=False), collect_mode, interval_sec,
                 unique_fields, dedup_window, enabled, now, now),
            )
            sid = int(cur.lastrowid)
        conn.commit()
        return {"success": True, "id": sid}
    finally:
        conn.close()


def delete_source(db_path: str, sid: int) -> dict[str, Any]:
    conn = _conn(db_path)
    try:
        ensure_tables(conn)
        conn.execute("DELETE FROM bill_hub_sources WHERE id=?", (sid,))
        conn.commit()
        return {"success": True}
    finally:
        conn.close()


def rotate_token(db_path: str, person_key: str) -> str:
    """重置用户的上报 token（旧地址立即失效）。返回新 token；用户不存在返回空串。"""
    conn = _conn(db_path)
    try:
        ensure_tables(conn)
        row = conn.execute(
            "SELECT id FROM bill_hub_users WHERE person_key = ? COLLATE NOCASE",
            (person_key,),
        ).fetchone()
        if not row:
            return ""
        token = secrets.token_urlsafe(24)
        conn.execute(
            "UPDATE bill_hub_users SET token=?, updated_at=? WHERE id=?",
            (token, _now(), int(row["id"])),
        )
        conn.commit()
        return token
    finally:
        conn.close()


def mark_source(db_path: str, sid: int, count: int = 0, error: str = "",
                state_at: str = "") -> None:
    conn = _conn(db_path)
    try:
        sets = ["last_at=?", "last_count=?", "last_error=?"]
        args: list[Any] = [_now(), int(count), str(error or "")[:200]]
        if state_at:
            sets.append("last_state_at=?")
            args.append(str(state_at))
        args.append(sid)
        conn.execute(f"UPDATE bill_hub_sources SET {', '.join(sets)} WHERE id=?", args)
        conn.commit()
    finally:
        conn.close()


def load_existing_fingerprints(db_path: str, person_key: str, fields: list[str],
                               limit: int = 3000) -> set[str]:
    """取该用户已有账单的「唯一字段指纹」集合（用于采集去重）。

    fields 是唯一字段名列表（如 ['person_key', 'bill_no']），
    指纹 = 各字段值用 '|' 拼接。读最近 limit 条即可覆盖「手机 App 推最近 N 条」的场景。
    """
    if not fields:
        return set()
    out: set[str] = set()
    conn = _conn(db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(personal_bills)")}
        use = [f for f in fields if f in cols]
        if not use:
            return out
        sel = ", ".join(use)
        where = "WHERE person_key = ?" if "person_key" in cols and person_key else ""
        params = [person_key] if where else []
        sql = f"SELECT {sel} FROM personal_bills {where} ORDER BY id DESC LIMIT ?"
        args = params + [int(limit)]
        for r in conn.execute(sql, args):
            parts = []
            for f in use:
                v = r[f] if not isinstance(r, tuple) else r[use.index(f)]
                parts.append(str(v or "").strip())
            fp = "|".join(parts)
            if fp.strip("|"):
                out.add(fp)
        return out
    except sqlite3.Error:
        return out
    finally:
        conn.close()


def mark_user_post(db_path: str, person_key: str, ip: str = "") -> None:
    conn = _conn(db_path)
    try:
        conn.execute(
            "UPDATE bill_hub_users SET last_post_at=?, last_post_ip=? WHERE person_key=? COLLATE NOCASE",
            (_now(), str(ip or ""), person_key),
        )
        conn.commit()
    finally:
        conn.close()
