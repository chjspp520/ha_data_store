"""API 视图公共基类与工具（所有 HTTP 接口模块的地基）。

职责
----
- `_BaseDBView`：所有 `*View` 的基类，提供主开关 / db_viewer 开关 / db_edit 开关 /
  push 控制开关检查、API Key 校验（`_check_api_enabled`）、线程池执行（`_exec_in_executor`）；
- 时间工具：`_get_local_iso`（当前本地 ISO）、`_format_ts_ms`（毫秒戳 → 本地字符串）；
- JSON/ID 工具：`_json_field`（安全取 JSON 字段）、`_parse_id_list`（"1,2,3" → [1,2,3]）；
- 表元信息：`_is_internal_table`（内部表黑名单）、`_table_columns`（列名+类型）；
- 客户端地址：`_get_client_ip`（优先 X-Forwarded-For）。

对外提供
--------
_BaseDBView, _get_local_iso, _format_ts_ms, _get_client_ip,
_is_internal_table, _table_columns, _json_field, _parse_id_list

被谁使用
--------
http_api.py、api_automations.py、api_reports.py、api_media.py、
api_notifications.py、api_action_log.py、query_builder.py（共 7 个模块）。

依赖
----
仅 `const`（DOMAIN / TABLE_API_KEYS / TABLE_API_SETTINGS）。
**不 import 任何其他本集成模块**，所以不会形成循环依赖。

维护提示
--------
改鉴权 / 开关逻辑只动这里，所有 40+ 个 View 立即生效；
不要在这里 import `http_api` 或任何 `api_*`（会循环）。
"""
from __future__ import annotations

import contextvars
import json          # `_json_field` 里 json.loads 用；缺它会 NameError 被 except 吞掉，
                     # 所有"库里存字符串"的 JSON 字段会静默回落成 {} / [] / ""（2026-12-06 修）
import sqlite3
from datetime import datetime, timedelta

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.json import json_dumps

from .const import DOMAIN, TABLE_API_KEYS, TABLE_API_SETTINGS

def _get_local_iso(timezone_offset: int) -> str:
    """返回当前本地时间的 ISO 格式字符串。"""
    return (datetime.utcnow() + timedelta(hours=timezone_offset)).isoformat()


def _format_ts_ms(ts_ms, timezone_offset: int) -> str:
    """把毫秒时间戳格式化为本地可读时间字符串；非法/空值返回空串。

    与 _get_local_iso 使用同一时区偏移（DEFAULT_TIMEZONE）保持一致。
    """
    if not ts_ms:
        return ""
    try:
        dt = datetime.utcfromtimestamp(ts_ms / 1000.0) + timedelta(hours=timezone_offset)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def _get_client_ip(request: web.Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote or ""


# 响应压缩开关（**按请求隔离**）：`?compress=0` 关闭 gzip / `=1` 强制开启 / 不传按 Accept-Encoding。
# 为什么用 contextvar 而不是实例属性：View 实例是单例，同时来两个请求会互相覆盖；
# contextvar 由每个请求 Task 各持一份，天然隔离。
_RESP_COMPRESS: contextvars.ContextVar = contextvars.ContextVar(
    "ha_data_store_resp_compress", default=None
)


def _parse_compress(request) -> bool | None:
    """query → 压缩开关：True 强制 / False 关闭 / None 跟随 Accept-Encoding。"""
    if request is None:
        return None
    raw = str(request.query.get("compress") or "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    return None


class _BaseDBView(HomeAssistantView):
    """所有 API 视图的公共基类，封装线程池数据库操作。"""

    requires_auth = False  # 外部 UI 跨域免鉴权
    cors_allowed = True    # 允许跨域

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path

    def json(self, result, status_code: int = 200) -> web.Response:
        """统一 JSON 出口：支持 `?compress` 控制 gzip（默认沿用 aiohttp 自动压缩）。

        背景：这座库里单日足迹点可达 1 万，原始 JSON 约 1.3 MB；aiohttp 的
        `Response(compress=None)` 会按请求的 `Accept-Encoding` 自动 gzip（浏览器都带），
        实测压到 263 KB。但"压不压"过去无法从外部控制，也没法在 db_viewer 里对比验证。

        - 不传 / `auto`  → `compress=None`（按 Accept-Encoding，**与改造前完全一致**）
        - `0/false/no`   → 关闭压缩（用于对比体积、极老客户端）
        - `1/true/yes`   → 强制压缩

        改这里，**所有 _BaseDBView 子类（40+ 接口）**同时具备该能力。

        注意 1：必须带 `dumps=json_dumps` —— HA 的 `HomeAssistantView.json()` 原本就是
        这么实现的（处理 datetime 等类型），覆盖后漏掉会直接序列化失败。

        注意 2：**不能靠 `self.request`** —— HA 注册视图时传的是绑定方法
        （`add_route(..., getattr(view, 'get'))`），走的是普通 handler 而非 aiohttp 的
        `View` 机制，`self.request` 永远不会被赋值。所以 compress 由鉴权方法通过
        contextvar（`_RESP_COMPRESS`）按请求隔离地传进来，两路兜底。
        """
        compress = _RESP_COMPRESS.get()
        if compress is None:
            compress = _parse_compress(getattr(self, "request", None))
        try:
            return web.json_response(
                result, status=status_code, dumps=json_dumps, compress=compress
            )
        except TypeError:  # 老 aiohttp 没有 compress 参数：退回原始行为
            return web.json_response(result, status=status_code, dumps=json_dumps)

    async def _exec_in_executor(self, hass: HomeAssistant, func, *args):
        """将阻塞函数提交到 HA 线程池执行。"""
        return await hass.async_add_executor_job(func, *args)

    def _check_api_enabled(self, request: web.Request) -> web.Response | None:
        """检查 API 访问开关 + API Key。开关关闭或无有效 Key 返回 403 JSON（带 body，前端可解析）。"""
        _RESP_COMPRESS.set(_parse_compress(request))
        hass: HomeAssistant = request.app["hass"]
        if not hass.data.get(DOMAIN, {}).get("api_enabled", True):
            return web.json_response({"success": False, "error": "API 访问未启用"}, status=403)
        # 检查 API Key
        key = request.query.get("key", "") or request.headers.get("Authorization", "").replace("Bearer ", "")
        if not key:
            return web.json_response({"success": False, "error": "缺少 API Key 参数"}, status=403)
        def _verify():
            conn = sqlite3.connect(self._db_path)
            try:
                # 确保表存在
                conn.execute(
                    f"CREATE TABLE IF NOT EXISTS {TABLE_API_KEYS} ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE,"
                    "name TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,"
                    "created_at TEXT NOT NULL DEFAULT '')"
                )
                conn.execute(
                    f"CREATE TABLE IF NOT EXISTS {TABLE_API_SETTINGS} ("
                    "skey TEXT PRIMARY KEY, svalue TEXT NOT NULL DEFAULT '')"
                )
                conn.execute(
                    f"INSERT OR IGNORE INTO {TABLE_API_SETTINGS} (skey, svalue) VALUES ('admin_password', 'admin')"
                )
                conn.commit()
                row = conn.execute(
                    f"SELECT id FROM {TABLE_API_KEYS} WHERE key = ? AND enabled = 1", (key,)
                ).fetchone()
                return row is not None
            except Exception:
                return False
            finally:
                conn.close()
        if not _verify():
            return web.json_response({"success": False, "error": "API Key 无效或已禁用"}, status=403)
        return None

    def _check_manage_or_api(self, request: web.Request) -> web.Response | None:
        """管理页面（无 key，同源按钮）或外部 API Key 都放行。

        带 `key` / `Authorization` → 走完整 Key 校验（外部调用）；
        不带 key → **必须是从 db_viewer 页面发起的同源请求**（校验 Referer / Origin），
        再查「数据库浏览器」开关。纯 curl / 外部脚本伪造不了同源 Referer 之外的
        组合时会被 403 拦住。
        """
        _RESP_COMPRESS.set(_parse_compress(request))
        hass: HomeAssistant = request.app["hass"]
        if not hass.data.get(DOMAIN, {}).get("api_enabled", True):
            return web.json_response({"success": False, "error": "API 访问未启用"}, status=403)
        key = (request.query.get("key", "")
               or request.headers.get("Authorization", "").replace("Bearer ", ""))
        if key:
            return self._check_api_enabled(request)
        # 无 key：只放行管理页面（db_viewer）发起的请求
        ref = request.headers.get("Referer", "") or ""
        origin = request.headers.get("Origin", "") or ""
        if "/api/ha_data_store/db_viewer" not in (ref + " " + origin):
            return web.json_response(
                {"success": False, "error": "缺少 API Key 参数"}, status=403
            )
        return self._check_db_viewer_enabled(hass)

    @staticmethod
    def _check_master_switch(hass: HomeAssistant) -> web.Response | None:
        """仅检查主开关（不含 Key），用于 db_viewer 等管理页面。"""
        if not hass.data.get(DOMAIN, {}).get("api_enabled", True):
            return web.json_response({"success": False, "error": "API 访问未启用"}, status=403)
        return None

    @staticmethod
    def _check_db_viewer_enabled(hass: HomeAssistant) -> web.Response | None:
        """检查数据库浏览器访问开关，关闭时返回 403 JSON。"""
        if not hass.data.get(DOMAIN, {}).get("db_viewer_enabled", True):
            return web.json_response({"success": False, "error": "数据库浏览器访问未启用"}, status=403)
        return None

    @staticmethod
    def _check_db_edit_enabled(hass: HomeAssistant) -> web.Response | None:
        """检查数据库修改开关，关闭时返回 403 JSON。"""
        if not hass.data.get(DOMAIN, {}).get("db_edit_enabled", True):
            return web.json_response({"success": False, "error": "数据库修改未启用"}, status=403)
        return None

    @staticmethod
    def _check_push_control_enabled(hass: HomeAssistant) -> web.Response | None:
        """检查「实体网络控制」总开关（默认关闭），关闭时返回 403 JSON。"""
        if not hass.data.get(DOMAIN, {}).get("push_control_enabled", False):
            return web.json_response(
                {"success": False, "error": "「实体网络控制」总开关未开启"}, status=403)
        return None


def _is_internal_table(name: str) -> bool:
    """判断是否为内部/配置表（构造器目录与编译均须排除）。"""
    if not name:
        return True
    low = name.lower()
    if low.startswith("sqlite_") or low.startswith("_sqlite_"):
        return True
    if low.endswith("_configs") or low.endswith("_type_defs"):
        return True
    return name in _INTERNAL_TABLES


def _table_columns(db_path: str, table: str) -> list[dict]:
    """返回表的列信息 {name, type}。表不存在返回 []。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        if _is_internal_table(table):
            return []
        rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        return [{"name": r[1], "type": r[2]} for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


def _json_field(raw, default):
    """兼容「对象」与「JSON 字符串」两种传入形态的字段解析。"""
    if isinstance(raw, (list, dict)):
        return raw
    if raw is None or raw == "":
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _parse_id_list(raw: Any) -> list[int]:
    """把 "1,2,3" / [1,2] / [1,"2"] 统一成去重后的 int 列表。"""
    items: list[int] = []
    if isinstance(raw, str):
        raw = raw.replace("，", ",").split(",")
    if not isinstance(raw, (list, tuple)):
        return items
    for x in raw:
        s = str(x).strip()
        if s.isdigit():
            v = int(s)
            if v not in items:
                items.append(v)
    return items
