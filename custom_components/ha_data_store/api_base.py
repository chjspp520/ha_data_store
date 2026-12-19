"""API 视图公共基类与工具（所有 HTTP 接口模块的地基）。

职责
----
- `_BaseDBView`：所有 `*View` 的基类。**鉴权统一在这里强制**：`__init_subclass__`
  给每个子类的 get/post/put/patch/delete 包一层 `_check_request_auth`（必须带有效
  API Key；只有 `auth_public=True` 的静态资源/登录页例外，`auth_allow_admin=True`
  的 bootstrap 接口额外接受 db_viewer 管理会话）。另提供主开关 / db_viewer 开关 /
  db_edit 开关 / push 控制开关检查、线程池执行（`_exec_in_executor`）；
- 会话令牌：`_make_admin_token`（db_viewer 管理会话）、`admin_password_is_default`；
- 时间工具：`_get_local_iso`（当前本地 ISO）、`_format_ts_ms`（毫秒戳 → 本地字符串）；
- JSON/ID 工具：`_json_field`（安全取 JSON 字段）、`_parse_id_list`（"1,2,3" → [1,2,3]）；
- 表元信息：`_is_internal_table`（内部表黑名单）、`_table_columns`（列名+类型）；
- 客户端地址：`_get_client_ip`（优先 X-Forwarded-For）。

对外提供
--------
_BaseDBView, _make_admin_token, admin_password_is_default, verify_admin_password, hash_password, verify_password, hash_api_key, ensure_security_storage, _get_local_iso,
_format_ts_ms, _get_client_ip, _is_internal_table, _table_columns, _json_field,
_parse_id_list

被谁使用
--------
http_api.py、api_automations.py、api_reports.py、api_media.py、
api_notifications.py、api_action_log.py、query_builder.py、daily_stats.py、
printer.py、xiaoai.py、health/api.py 等（所有 HTTP 视图模块）。

依赖
----
仅 `const`（DOMAIN / TABLE_API_KEYS / TABLE_API_SETTINGS）。
**不 import 任何其他本集成模块**，所以不会形成循环依赖。

维护提示
--------
改鉴权 / 开关逻辑只动这里，所有 190+ 个 View 立即生效；
新增视图默认就会被鉴权层包住——**不要**在 handler 里再写「同源即放行」的旁路；
确需匿名（纯静态资源）才在类体里写 `auth_public = True`。
不要在这里 import `http_api` 或任何 `api_*`（会循环）。
"""
from __future__ import annotations

import contextvars
import functools
import hashlib
import hmac
import json
import secrets          # `_json_field` 里 json.loads 用；缺它会 NameError 被 except 吞掉，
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


_PASSWORD_ALGO = "pbkdf2_sha256"
_PASSWORD_ITER = 260000


def hash_password(password: str) -> str:
    """PBKDF2-SHA256 加盐哈希（数据库只存这个字符串）。"""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"),
                             salt.encode("ascii"), _PASSWORD_ITER)
    return f"{_PASSWORD_ALGO}${_PASSWORD_ITER}${salt}${dk.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    """校验 PBKDF2 哈希；兼容尚未迁移的旧明文（迁移后不应走到这里）。"""
    if not password or not encoded:
        return False
    text = str(encoded)
    if not text.startswith(_PASSWORD_ALGO + "$"):
        return hmac.compare_digest(str(password), text)
    try:
        _algo, iter_s, salt, digest = text.split("$", 3)
        dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"),
                                 salt.encode("ascii"), int(iter_s))
        return hmac.compare_digest(dk.hex(), digest)
    except (ValueError, TypeError):
        return False


def hash_api_key(key: str) -> str:
    return "sha256:" + hashlib.sha256(str(key).encode("utf-8")).hexdigest()


def ensure_security_storage(db_path: str) -> None:
    """确保 api_keys/api_settings 存在，并把旧的明文 Key/密码迁移为哈希。

    - API Key: `key` 列改存 `sha256:<hex>`，`key_prefix` 仅存前 8 位；
    - 管理密码: `admin_password` 改存 `pbkdf2_sha256$...`；
    - 幂等；旧客户端继续用原 Key / 原密码登录。
    """
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {TABLE_API_KEYS} ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE,"
            "key_prefix TEXT NOT NULL DEFAULT '',"
            "name TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,"
            "created_at TEXT NOT NULL DEFAULT '')"
        )
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {TABLE_API_SETTINGS} ("
            "skey TEXT PRIMARY KEY, svalue TEXT NOT NULL DEFAULT '')"
        )
        cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{TABLE_API_KEYS}")')}
        if "key_prefix" not in cols:
            conn.execute(f"ALTER TABLE {TABLE_API_KEYS} ADD COLUMN key_prefix TEXT NOT NULL DEFAULT ''")
        for row in conn.execute(f"SELECT id,key,key_prefix FROM {TABLE_API_KEYS}").fetchall():
            kid, raw, prefix = row[0], str(row[1] or ""), str(row[2] or "")
            if not raw or raw.startswith("sha256:"):
                continue
            new_hash = hash_api_key(raw)
            conn.execute(
                f"UPDATE {TABLE_API_KEYS} SET key = ?, key_prefix = ? WHERE id = ?",
                (new_hash, prefix or raw[:8], kid),
            )

        row = conn.execute(
            f"SELECT svalue FROM {TABLE_API_SETTINGS} WHERE skey='admin_password'"
        ).fetchone()
        stored = str(row[0]) if row else ""
        if not stored:
            conn.execute(
                f"INSERT INTO {TABLE_API_SETTINGS} (skey, svalue) VALUES ('admin_password', ?)",
                (hash_password("admin"),),
            )
        elif not stored.startswith(_PASSWORD_ALGO + "$"):
            conn.execute(
                f"UPDATE {TABLE_API_SETTINGS} SET svalue = ? WHERE skey='admin_password'",
                (hash_password(stored),),
            )
        conn.commit()
    finally:
        conn.close()


def _admin_password(db_path: str) -> str:
    """读取管理密码哈希（兼容旧调用；不再返回明文）。"""
    try:
        ensure_security_storage(db_path)
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            row = conn.execute(
                f"SELECT svalue FROM {TABLE_API_SETTINGS} WHERE skey='admin_password'"
            ).fetchone()
            return str(row[0]) if row else ""
        finally:
            conn.close()
    except Exception:
        return ""


def verify_admin_password(db_path: str, password: str) -> bool:
    return verify_password(password, _admin_password(db_path))


def admin_password_is_default(db_path: str) -> bool:
    """管理口令是否仍是默认 admin（启动时告警用）。"""
    return verify_admin_password(db_path, "admin")


_PROCESS_ADMIN_SECRET = secrets.token_hex(32)


def _admin_session_secret(db_path: str) -> str:
    """db_viewer 会话随机 secret（落 api_settings，数据库不可用时用进程内 secret）。"""
    try:
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {TABLE_API_SETTINGS} ("
                "skey TEXT PRIMARY KEY, svalue TEXT NOT NULL DEFAULT '')"
            )
            conn.execute(
                f"INSERT OR IGNORE INTO {TABLE_API_SETTINGS} (skey, svalue) "
                "VALUES ('admin_token_secret', ?)",
                (secrets.token_hex(32),),
            )
            conn.commit()
            row = conn.execute(
                f"SELECT svalue FROM {TABLE_API_SETTINGS} WHERE skey='admin_token_secret'"
            ).fetchone()
            return str(row[0]) if row and row[0] else _PROCESS_ADMIN_SECRET
        finally:
            conn.close()
    except Exception:
        return _PROCESS_ADMIN_SECRET


def _make_admin_token(db_path: str) -> str:
    """db_viewer 管理会话令牌：随机 secret + 管理口令。

    cookie 值由登录接口写入；API 层只在「密钥管理 / 改管理口令 / 日志」
    这类 bootstrap 接口上才接受它（其余接口一律要 API Key）。
    """
    pw_hash = _admin_password(db_path)
    secret = _admin_session_secret(db_path)
    return hashlib.sha256(f"hds_auth_{secret}:{pw_hash}".encode()).hexdigest()


def _verify_api_key(db_path: str, key: str) -> bool:
    """校验 API Key：数据库只存 SHA-256 哈希，入参哈希后比对。"""
    if not key:
        return False
    try:
        conn = sqlite3.connect(db_path)
        try:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (TABLE_API_KEYS,),
            ).fetchone()
            if not exists:
                conn.close()
                ensure_security_storage(db_path)
                conn = sqlite3.connect(db_path)
            row = conn.execute(
                f"SELECT id FROM {TABLE_API_KEYS} WHERE key = ? AND enabled = 1",
                (hash_api_key(str(key)),),
            ).fetchone()
            return row is not None
        finally:
            conn.close()
    except Exception:
        return False


def _auth_guarded(fn):
    """给每个 HTTP handler 套上「必须带有效 API Key」的鉴权层。

    为什么在类级别包：HA 注册视图时直接取 `view.get/post/...` 作为 handler，
    没有统一的 aiohttp View 分发点；用 `__init_subclass__` 包一层是唯一
    覆盖全部 200 个视图、又不用逐个改 handler 的做法。
    `functools.wraps` 保留签名（含路径参数），aiohttp 才能继续按 match_info 注入参数。
    """

    @functools.wraps(fn)
    async def wrapper(self, request, *args, **kwargs):
        if not request.get("hds_auth_checked"):
            resp = self._check_request_auth(request)
            if resp is not None:
                return resp
        return await fn(self, request, *args, **kwargs)

    wrapper._hds_auth_guarded = True
    return wrapper


class _BaseDBView(HomeAssistantView):
    """所有 API 视图的公共基类，封装线程池数据库操作。"""

    requires_auth = False  # 外部 UI 跨域免鉴权
    cors_allowed = True    # 允许跨域
    # 纯静态资源 / 登录页：无业务数据，允许匿名访问（子类覆盖）
    auth_public = False
    # 仅「密钥管理 / 改管理口令」这类 bootstrap 接口：允许 db_viewer 登录会话
    auth_allow_admin = False

    def __init_subclass__(cls, **kwargs):
        """给每个子类的 get/post/put/patch/delete 自动套鉴权层。

        与 `_BaseGroupView` 的异常兜底可叠加：先鉴权，再进业务（异常兜底在外层）。
        """
        super().__init_subclass__(**kwargs)
        if getattr(cls, "auth_public", False):
            return
        for method_name in ("get", "post", "put", "patch", "delete"):
            fn = cls.__dict__.get(method_name)
            if fn is None or getattr(fn, "_hds_auth_guarded", False):
                continue
            setattr(cls, method_name, _auth_guarded(fn))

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
        if request.get("hds_auth_checked"):
            return None
        hass: HomeAssistant = request.app["hass"]
        if not hass.data.get(DOMAIN, {}).get("api_enabled", True):
            return web.json_response({"success": False, "error": "API 访问未启用"}, status=403)
        # 检查 API Key
        key = request.query.get("key", "") or request.headers.get("Authorization", "").replace("Bearer ", "")
        if not key:
            return web.json_response({"success": False, "error": "缺少 API Key 参数"}, status=403)
        if not _verify_api_key(self._db_path, key):
            return web.json_response({"success": False, "error": "API Key 无效或已禁用"}, status=403)
        request["hds_auth_checked"] = True
        return None

    def _check_admin_session(self, request: web.Request) -> bool:
        """校验 db_viewer 管理会话 cookie（仅 bootstrap 接口用，不是数据接口的通行证）。"""
        token = request.cookies.get("hds_auth", "") or ""
        if not token or not self._db_path:
            return False
        hass: HomeAssistant = request.app["hass"]
        # 「数据库浏览器」开关关闭时，旧会话也不再放行
        if not hass.data.get(DOMAIN, {}).get("db_viewer_enabled", True):
            return False
        data = hass.data.setdefault(DOMAIN, {})
        expected = str(data.get("admin_token") or "")
        if not expected:
            expected = _make_admin_token(self._db_path)
            data["admin_token"] = expected
        try:
            return hmac.compare_digest(token, expected)
        except Exception:
            return False

    def _check_request_auth(self, request: web.Request) -> web.Response | None:
        """统一鉴权：所有接口必须带有效 API Key。

        - 普通接口：`?key=` / `Authorization: Bearer <key>`，缺一不可；
        - `auth_allow_admin=True` 的 bootstrap 接口（密钥管理 / 改管理口令）：
          额外接受 db_viewer 登录会话 cookie，避免「还没有 Key 就进不了管理页」的死锁。
        """
        _RESP_COMPRESS.set(_parse_compress(request))
        if request.get("hds_auth_checked"):
            return None
        hass: HomeAssistant = request.app["hass"]
        if not hass.data.get(DOMAIN, {}).get("api_enabled", True):
            return web.json_response({"success": False, "error": "API 访问未启用"}, status=403)
        key = (request.query.get("key", "")
               or request.headers.get("Authorization", "").replace("Bearer ", ""))
        allow_admin = bool(getattr(self, "auth_allow_admin", False))
        if key:
            if not _verify_api_key(self._db_path, key):
                # bootstrap 接口：Key 失效（被删/禁用）但管理会话仍有效时放行，
                # 否则「在管理页里把当前 Key 删掉」会立刻把自己锁在门外。
                if not (allow_admin and self._check_admin_session(request)):
                    return web.json_response(
                        {"success": False, "error": "API Key 无效或已禁用"}, status=403)
        elif allow_admin and self._check_admin_session(request):
            pass
        else:
            return web.json_response(
                {"success": False, "error": "缺少 API Key 参数"}, status=403)
        request["hds_auth_checked"] = True
        return None

    def _check_manage_or_api(self, request: web.Request) -> web.Response | None:
        """历史名：管理页调用与外部 API 现在**一律要求 API Key**。

        db_viewer 页面在加载时由服务端注入 API Key，页面内所有 fetch 由
        db_viewer.html 的全局 fetch 包装自动补 `?key=`；因此这里不再有
        「无 key + 伪造 Referer 即放行」的旁路（旧实现可被 curl 伪造 Referer 绕过）。
        """
        return self._check_request_auth(request)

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


# 内部/配置表：不进入可查询表目录，也不允许通过 db_viewer 直接读写
_INTERNAL_TABLES = frozenset({
    "entity_configs", "custom_routes", "attr_type_defs",
    "export_configs", "file_source_configs", "api_source_configs",
    "api_keys", "api_settings",
    "comm_tokens",
    "vacuum_type_defs", "vacuum_configs", "power_meter_configs",
})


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
