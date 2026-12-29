"""ha_data_store — 通讯数据 POST 接入。

与健康数据的 `/ph/ingest/{token}` 同思路：
  POST /api/ha_data_store/comm/ingest/{token}?key=<API_KEY>
  Body: 单条记录，或 {"records":[...]}。

token 绑定 person_key + 通讯类型（attr_<type_name>），
请求体里的 person_key 不生效，避免越权写别人数据。
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import sqlite3
from datetime import datetime
from typing import Any

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView, _get_client_ip, _safe_error
from ...core.utils.logger import get_logger as _log_local
from ...const import (
    ATTR_MODE_COMM,
    COMM_COLUMN_TYPES,
    COMM_COLUMNS,
    DEFAULT_PERSON_KEY,
    TABLE_ATTR_TYPE_DEFS,
    get_attr_table_name,
)

_LOGGER = logging.getLogger(__name__)

TABLE_COMM_TOKENS = "comm_tokens"
_TOKEN_MAX_ROWS = 1000


def _db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_tables(db_path: str) -> None:
    conn = _db(db_path)
    try:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE_COMM_TOKENS} (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                token        TEXT NOT NULL UNIQUE,
                person_key   TEXT NOT NULL DEFAULT '',
                type_name    TEXT NOT NULL DEFAULT 'comm_records',
                table_name   TEXT NOT NULL DEFAULT 'attr_comm_records',
                my_number    TEXT NOT NULL DEFAULT '',
                name         TEXT NOT NULL DEFAULT '通讯 POST 上报',
                note         TEXT NOT NULL DEFAULT '',
                enabled      INTEGER NOT NULL DEFAULT 1,
                created_at   TEXT NOT NULL DEFAULT '',
                updated_at   TEXT NOT NULL DEFAULT '',
                last_post_at TEXT NOT NULL DEFAULT '',
                last_post_ip TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS ix_comm_tokens_person "
            f"ON {TABLE_COMM_TOKENS} (person_key, type_name)"
        )
        conn.commit()
    finally:
        conn.close()


def _token_row(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    return conn.execute(
        f"SELECT * FROM {TABLE_COMM_TOKENS} WHERE token = ?", (str(token or ""),)
    ).fetchone()


def _comm_type(conn: sqlite3.Connection, type_name: str) -> sqlite3.Row | None:
    return conn.execute(
        f"SELECT * FROM {TABLE_ATTR_TYPE_DEFS} "
        "WHERE type_name = ? AND LOWER(IFNULL(mode, '')) = ?",
        (str(type_name or ""), ATTR_MODE_COMM),
    ).fetchone()


def _ensure_comm_ingest_table(conn: sqlite3.Connection, table: str) -> None:
    cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
    if not cols:
        raise ValueError(f"通讯数据表不存在: {table}")
    for col in ("person_key", "external_id"):
        if col not in cols:
            conn.execute(
                f'ALTER TABLE "{table}" ADD COLUMN {col} TEXT NOT NULL DEFAULT \'\''
            )
    conn.execute(
        f'CREATE UNIQUE INDEX IF NOT EXISTS ux_{table}_external '
        f'ON "{table}" (entity_id, external_id) WHERE external_id <> \'\''
    )


def list_tokens(db_path: str) -> list[dict]:
    conn = _db(db_path)
    try:
        ensure_tables(db_path)
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM {TABLE_COMM_TOKENS} ORDER BY id DESC"
        ).fetchall()]
    finally:
        conn.close()


def create_token(db_path: str, data: dict) -> dict:
    type_name = str(data.get("type_name") or "comm_records").strip() or "comm_records"
    person = str(data.get("person_key") or DEFAULT_PERSON_KEY).strip() or DEFAULT_PERSON_KEY
    if len(person) > 32:
        raise ValueError("person_key 最长 32 字")
    conn = _db(db_path)
    try:
        ensure_tables(db_path)
        if not _comm_type(conn, type_name):
            raise ValueError(f"通讯类型不存在或不是 comm 模式: {type_name}")
        table = get_attr_table_name(type_name)
        token = secrets.token_urlsafe(24)
        now = now_str()
        cur = conn.execute(
            f"INSERT INTO {TABLE_COMM_TOKENS} "
            "(token, person_key, type_name, table_name, my_number, name, note, "
            "enabled, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (
                token, person, type_name, table,
                str(data.get("my_number") or "").strip(),
                str(data.get("name") or "通讯 POST 上报").strip()[:60] or "通讯 POST 上报",
                str(data.get("note") or "").strip(),
                now, now,
            ),
        )
        conn.commit()
        row = conn.execute(
            f"SELECT * FROM {TABLE_COMM_TOKENS} WHERE id = ?", (int(cur.lastrowid or 0),)
        ).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def rotate_token(db_path: str, token_id: int) -> dict:
    conn = _db(db_path)
    try:
        ensure_tables(db_path)
        token = secrets.token_urlsafe(24)
        conn.execute(
            f"UPDATE {TABLE_COMM_TOKENS} SET token = ?, updated_at = ? WHERE id = ?",
            (token, now_str(), int(token_id)),
        )
        conn.commit()
        row = conn.execute(
            f"SELECT * FROM {TABLE_COMM_TOKENS} WHERE id = ?", (int(token_id),)
        ).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def set_token_enabled(db_path: str, token_id: int, enabled: bool) -> dict:
    conn = _db(db_path)
    try:
        ensure_tables(db_path)
        conn.execute(
            f"UPDATE {TABLE_COMM_TOKENS} SET enabled = ?, updated_at = ? WHERE id = ?",
            (1 if enabled else 0, now_str(), int(token_id)),
        )
        conn.commit()
        row = conn.execute(
            f"SELECT * FROM {TABLE_COMM_TOKENS} WHERE id = ?", (int(token_id),)
        ).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def delete_token(db_path: str, token_id: int) -> bool:
    conn = _db(db_path)
    try:
        ensure_tables(db_path)
        cur = conn.execute(
            f"DELETE FROM {TABLE_COMM_TOKENS} WHERE id = ?", (int(token_id),)
        )
        conn.commit()
        return bool(cur.rowcount)
    finally:
        conn.close()


def _norm_time(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) == 10:
        text += " 00:00:00"
    elif len(text) == 16:
        text += ":00"
    try:
        datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError as exc:
        raise ValueError(f"time 必须是 YYYY-MM-DD HH:MM:SS: {text}") from exc
    return text[:19]


def _norm_num(col: str, value: Any) -> Any:
    if value is None or value == "":
        return None
    if col in ("duration",):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return 0
    if col in ("cost", "traffic_usage"):
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0
    return value


def ingest(db_path: str, token: str, body: Any, ip: str = "") -> dict:
    """把 POST 记录写入 token 绑定的通讯表。"""
    conn = _db(db_path)
    try:
        ensure_tables(db_path)
        trow = _token_row(conn, token)
        if not trow:
            return {"success": False, "error": "token 无效", "status": 403}
        if not int(trow["enabled"] or 0):
            return {"success": False, "error": "token 已停用", "status": 403}
        type_name = str(trow["type_name"] or "comm_records")
        table = str(trow["table_name"] or get_attr_table_name(type_name))
        if not _comm_type(conn, type_name):
            return {"success": False, "error": f"通讯类型不存在: {type_name}", "status": 400}
        _ensure_comm_ingest_table(conn, table)

        if isinstance(body, list):
            records = body
        elif isinstance(body, dict):
            records = body.get("records")
            if records is None:
                records = [body]
        else:
            records = []
        if not isinstance(records, list):
            return {"success": False, "error": "body 需为对象或 {records:[...]}", "status": 400}
        if len(records) > _TOKEN_MAX_ROWS:
            return {"success": False, "error": f"单次最多 {_TOKEN_MAX_ROWS} 条", "status": 400}

        person = str(trow["person_key"] or DEFAULT_PERSON_KEY)
        entity_id = f"comm_post:{int(trow['id'])}"
        name = str(trow["name"] or "通讯 POST 上报")
        my_number = str(trow["my_number"] or "")
        inserted = updated = ignored = 0
        dates: set[str] = set()
        errors: list[dict] = []
        known = set(COMM_COLUMNS) | {
            "entity_id", "name", "room", "datetime", "updated_at", "extra_json",
        }
        for idx, raw in enumerate(records):
            if not isinstance(raw, dict):
                ignored += 1
                errors.append({"index": idx, "reason": "not_object"})
                continue
            try:
                ttext = _norm_time(raw.get("time") or raw.get("call_time"))
            except ValueError as exc:
                ignored += 1
                errors.append({"index": idx, "reason": _safe_error(exc)})
                continue
            if not ttext:
                ignored += 1
                errors.append({"index": idx, "reason": "缺少 time"})
                continue
            party = str(raw.get("party_number") or "").strip()
            msg_type = str(raw.get("msg_type") or "").strip()
            channel = str(raw.get("channel") or "").strip()
            content = str(raw.get("content") or "")
            external_id = str(raw.get("external_id") or "").strip()
            if not external_id:
                seed = f"{ttext}|{party}|{msg_type}|{channel}|{content[:80]}"
                external_id = "post_" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:24]

            vals: dict[str, Any] = {}
            for col in COMM_COLUMNS:
                if raw.get(col) is not None and raw.get(col) != "":
                    vals[col] = _norm_num(col, raw.get(col))
            vals["time"] = ttext
            vals["person_key"] = person
            vals["external_id"] = external_id
            vals["entity_id"] = entity_id
            vals["name"] = name
            vals["room"] = ""
            vals["datetime"] = now_str()
            vals["updated_at"] = now_str()
            if my_number:
                vals["my_number"] = my_number
            extras = {k: v for k, v in raw.items() if k not in known}
            if extras:
                vals["extra_json"] = json.dumps(extras, ensure_ascii=False)

            existing = conn.execute(
                f'SELECT id FROM "{table}" WHERE entity_id = ? AND external_id = ? LIMIT 1',
                (entity_id, external_id),
            ).fetchone()
            try:
                if existing:
                    cols = list(vals.keys())
                    conn.execute(
                        f'UPDATE "{table}" SET '
                        + ", ".join(f'"{c}" = ?' for c in cols)
                        + " WHERE id = ?",
                        tuple(vals[c] for c in cols) + (int(existing["id"]),),
                    )
                    updated += 1
                else:
                    cols = list(vals.keys())
                    conn.execute(
                        f'INSERT INTO "{table}" ('
                        + ", ".join(f'"{c}"' for c in cols)
                        + ") VALUES ("
                        + ", ".join("?" for _ in cols)
                        + ")",
                        tuple(vals[c] for c in cols),
                    )
                    inserted += 1
                dates.add(ttext[:10])
            except sqlite3.Error as exc:
                ignored += 1
                errors.append({"index": idx, "reason": _safe_error(exc)})

        conn.execute(
            f"UPDATE {TABLE_COMM_TOKENS} SET last_post_at = ?, last_post_ip = ? WHERE id = ?",
            (now_str(), str(ip or ""), int(trow["id"])),
        )
        conn.commit()
        # 新增/更新后按天自动补坐标（同人优先；person_key 来自 token）
        try:
            from ..footprint.footprint_geo_fill import fill_comm_admin, fill_comm_coords
            for day in sorted(dates):
                fill_comm_coords(
                    db_path, comm_table=table, mode="missing", days=[day],
                    target_persons=[person], match_mode="same_first",
                )
                fill_comm_admin(
                    db_path, comm_table=table, mode="missing", days=[day],
                    target_persons=[person],
                )
        except Exception:  # noqa: BLE001 - 回填失败不阻断通讯入库
            _LOGGER.debug("[comm] POST 后自动回填坐标失败", exc_info=True)
        # 只刷新本次写入涉及的日期（坐标回填之后，确保省市县是最新的；受自动刷新设置控制）
        try:
            from ..daily_agg.daily_agg import refresh_comm_days, get_comm_auto_refresh
            if dates and get_comm_auto_refresh(db_path):
                refresh_comm_days(db_path, dates, comm_table=table)
            elif dates:
                _LOGGER.debug("[comm] 自动刷新通讯日表已关闭，跳过 POST 涉及日期")
        except Exception:  # noqa: BLE001 - 日汇总失败不阻断入库
            _LOGGER.debug("[comm] POST 后刷新通讯日汇总失败", exc_info=True)
        return {
            "success": True,
            "received": len(records),
            "inserted": inserted,
            "updated": updated,
            "ignored": ignored,
            "errors": errors[:20],
            "dates": sorted(dates),
            "person_key": person,
            "type_name": type_name,
        }
    finally:
        conn.close()


class CommTokensView(_BaseDBView):
    """通讯 POST token 管理。"""

    url = "/api/ha_data_store/comm/tokens"

    perm_group = "sensitive_config"
    name = "api:ha_data_store:comm_tokens"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            rows = await self._exec_in_executor(hass, list_tokens, self._db_path)
        except Exception as exc:  # noqa: BLE001
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        return self.json({"success": True, "tokens": rows})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        action = str(body.get("action") or "create").strip().lower()
        try:
            token_id = int(body.get("id") or 0)
        except (TypeError, ValueError):
            token_id = 0
        try:
            if action == "create":
                row = await self._exec_in_executor(hass, create_token, self._db_path, body)
            elif action == "rotate" and token_id:
                row = await self._exec_in_executor(hass, rotate_token, self._db_path, token_id)
            elif action == "toggle" and token_id:
                row = await self._exec_in_executor(
                    hass, set_token_enabled, self._db_path, token_id,
                    bool(body.get("enabled", True)),
                )
            elif action == "delete" and token_id:
                ok = await self._exec_in_executor(hass, delete_token, self._db_path, token_id)
                _lg = _log_local()
                if _lg:
                    _lg.info("[comm] POST token 操作 action=delete id=%s ok=%s",
                             token_id, bool(ok))
                return self.json({"success": bool(ok)})
            else:
                return self.json({"success": False, "error": "未知动作"}, status_code=400)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[comm] token 操作失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        _lg = _log_local()
        if _lg:
            _lg.info("[comm] POST token 操作 action=%s id=%s enabled=%s",
                     action, (row or {}).get("id", token_id), (row or {}).get("enabled"))
        return self.json({"success": True, "token": row})


class CommIngestView(_BaseDBView):
    """POST /api/ha_data_store/comm/ingest/{token}（token + 全局 API Key）。"""

    url = "/api/ha_data_store/comm/ingest/{token}"

    perm_group = "api_data"
    name = "api:ha_data_store:comm_ingest"

    async def post(self, request: web.Request, token: str = "") -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        try:
            result = await self._exec_in_executor(
                hass, ingest, self._db_path, token, body,
                _get_client_ip(request),
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("[comm] POST 导入失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
        if not result.get("success"):
            _lg = _log_local()
            if _lg:
                _lg.warning("[comm] POST 上报失败: %s", result.get("error") or "未知错误")
            return self.json(result, status_code=int(result.pop("status", 400) or 400))
        _lg = _log_local()
        if _lg:
            _lg.info("[comm] POST 上报 type=%s person=%s received=%s inserted=%s updated=%s ignored=%s",
                     result.get("type_name"), result.get("person_key"),
                     result.get("received"), result.get("inserted"),
                     result.get("updated"), result.get("ignored"))
        return self.json(result)


def register_views(hass: HomeAssistant, db_path: str) -> None:
    ensure_tables(db_path)
    hass.http.register_view(CommTokensView(db_path))
    hass.http.register_view(CommIngestView(db_path))
