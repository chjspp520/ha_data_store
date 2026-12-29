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
- 客户端地址：`_get_client_ip`（仅取 request.remote，不信任 X-Forwarded-For）。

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
import logging
import ipaddress
import os
import re
import secrets          # `_json_field` 里 json.loads 用；缺它会 NameError 被 except 吞掉，
                     # 所有"库里存字符串"的 JSON 字段会静默回落成 {} / [] / ""（2026-12-06 修）
import socket
import sqlite3
import time
from urllib.parse import urlparse
from datetime import datetime, timedelta

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.json import json_dumps

from .security import permissions as pm
from .security import db as _sec_db
from .security import paths as _sec_paths
from .security import responses as _sec_responses
from .security import settings_cache as _settings_cache
from .security.credentials import admin_password_is_default  # noqa: F401  (re-export)
from .security.errors import safe_error_message as _sec_safe_error_message
from ..const import (
    DOMAIN, TABLE_API_KEYS, TABLE_API_SETTINGS,
    MAX_NOTIFICATION_ASSET_DIRS, NOTIFICATION_ASSET_DENY_DIRS,
    NOTIFICATION_ASSET_DENY_FILES, NOTIFICATION_ASSET_DENY_SUFFIX,
    NOTIFICATION_TMP_SUBDIR,
)

_LOGGER = logging.getLogger(__name__)

# 统一 JSON 响应默认安全头（防 MIME 嗅探）
_JSON_HEADERS = {"X-Content-Type-Options": "nosniff"}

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


def _safe_error(exc: Exception) -> str:
    """对外回显异常时过滤数据库/文件系统内部细节（统一由 security.errors 提供）。"""
    return _sec_safe_error_message(exc)


def _get_client_ip(request: web.Request) -> str:
    """返回真实 TCP 对端 IP。

    不信任 X-Forwarded-For：该头可由任意客户端伪造，一旦用作登录限流、
    熔断、2FA 新 IP 判定或验证码绑定的键，整套防护都会被随机换头绕过。
    本集成部署在局域网 / 内网穿透（非反向代理），request.remote 即真实来源。
    """
    return request.remote or ""


def _is_private_ip(ip: str) -> bool:
    try:
        parts = [int(p) for p in ip.split(".")]
        if len(parts) != 4:
            return False
        a, b = parts[0], parts[1]
        return a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or a == 127
    except Exception:
        return False


def _ha_config_hosts(request: web.Request) -> list[str]:
    """HA 自身配置的主机名（仅来自 hass.config，绝不采信任何客户端请求头）。"""
    from urllib.parse import urlparse
    out: list[str] = []
    try:
        cfg = getattr(request.app.get("hass"), "config", None)
        for attr in ("internal_url", "external_url"):
            h = urlparse(str(getattr(cfg, attr, "") or "")).hostname
            if h and h not in out:
                out.append(h)
    except Exception:  # noqa: BLE001
        pass
    return out


def _ha_local_hosts(request: web.Request) -> list[str]:
    """同源校验可信主机：HA 配置主机 + 当前请求 Host（用于 Origin 与 Host 比对）。"""
    out = _ha_config_hosts(request)
    host = (request.host or "").split(":")[0]
    if host and host not in out:
        out.append(host)
    return out


def _resolve_private_ip(host: str) -> str:
    """把 LAN 主机名（如 homeassistant.local）解析为私有 IPv4，失败返回空串。"""
    if _is_private_ip(host):
        return host
    if not host or "." not in host:
        return ""
    try:
        import socket
        ip = socket.gethostbyname(host)
        return ip if _is_private_ip(ip) else ""
    except Exception:  # noqa: BLE001
        return ""


def _get_ha_subnet(request: web.Request) -> str:
    """获取 HA 自身局域网 /24 前缀；绝不信任 X-Forwarded-Host 等客户端头。"""
    for host in _ha_config_hosts(request):
        ip = _resolve_private_ip(host)
        if ip:
            return ip.rsplit(".", 1)[0]
    return ""


def audit_perm_groups(logger=None, *, strict: bool = False) -> list[str]:
    """启动自检：列出未显式声明 perm_group 的 View（默认 api_data 属宽松组）。

    strict=True 时直接阻断集成启动，防止新 View 静默落入最宽松权限组。
    """
    missing = sorted({cls.__name__ for cls in REGISTERED_VIEW_CLASSES
                      if not cls.__name__.startswith("_")
                      and not getattr(cls, "perm_group", "")})
    if missing:
        msg = f"[ha_data_store] {len(missing)} 个 View 未声明 perm_group: {', '.join(missing)}"
        if logger is not None:
            logger.error(msg)
        if strict:
            raise RuntimeError(msg)
    return missing


def _safe_outbound_url(url: str, *, allow_lan: bool = False,
                       allow_any_nonlocal: bool = False) -> tuple[bool, str]:
    """校验出站 URL：仅 http(s)、禁内嵌凭据；allow_lan=True 时仅额外放行私有网段（桥接局域网 HA）。环回/链路本地/元数据始终拒绝。

    allow_any_nonlocal=True 时同时放行公网与私网（仍拒绝环回/链路本地/组播/保留地址）——
    用于用户配置的辅助元素 HTTP 动作地址（可能指向局域网设备，也可能是公网 webhook）。
    """
    raw = str(url or "").strip()
    if not raw:
        return False, "URL 不能为空"
    try:
        u = urlparse(raw)
    except ValueError:
        return False, "URL 格式非法"
    if u.scheme.lower() not in ("http", "https") or not u.hostname:
        return False, "仅允许 http(s) URL"
    if u.username or u.password:
        return False, "URL 中不允许内嵌凭据"
    try:
        infos = socket.getaddrinfo(
            u.hostname, u.port or (443 if u.scheme.lower() == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except (socket.gaierror, OSError, ValueError):
        return False, "无法解析目标主机"
    if not infos:
        return False, "无法解析目标主机"
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False, "禁止访问环回/链路本地/元数据地址"
        if allow_any_nonlocal:
            continue
        if allow_lan:
            # 仅允许 RFC1918 / IPv6 ULA 私网；CGNAT(100.64/10) 与 192.0.0.0/24 等保留段一律拒绝
            if not ip.is_private:
                return False, "禁止访问非私网地址"
        elif not ip.is_global:
            return False, "禁止访问私有地址"
    return True, ""


def _safe_outbound_url_any(url: str) -> tuple[bool, str]:
    """辅助元素 HTTP 动作/同步地址：公网与私网都允许，仍拒绝环回/链路本地/元数据/内嵌凭据。"""
    return _safe_outbound_url(url, allow_any_nonlocal=True)


_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe_identifier(name: str) -> str:
    """校验 SQL 标识符（表名/列名），非法直接抛 ValueError。"""
    s = str(name or "").strip()
    if not _IDENT_RE.fullmatch(s):
        raise ValueError("非法的标识符")
    return s


def _mask_secret(value) -> str:
    """统一凭据脱敏：仅保留存在性提示，不返回明文。"""
    return "***" if value else ""


# HA 内置的允许访问顶层目录（及其子目录），固定不可删
ALLOWED_FS_ROOTS = ("/addon_configs", "/addons", "/backup", "/config", "/media", "/share")
ALLOWED_FS_ROOTS_KEY = "allowed_fs_roots"
MAX_CUSTOM_FS_ROOTS = 10
# 自定义根目录禁止的系统目录（大小写不敏感，含根目录本身）
FS_ROOT_DENY = frozenset({
    "/", "/etc", "/root", "/usr", "/var", "/bin", "/sbin", "/lib", "/lib64",
    "/sys", "/proc", "/dev", "/tmp", "/home", "/boot", "/opt", "/run", "/srv",
    "/c", "/windows", "/program files",
})


def _get_allowed_fs_roots(config_dir: str = "", db_path: str = "") -> list[str]:
    """返回内置根 + config_dir + 管理员自定义挂载根（去重 realpath）。"""
    roots = [os.path.realpath(r) for r in ALLOWED_FS_ROOTS]
    if config_dir:
        roots.append(os.path.realpath(config_dir))
    if db_path:
        try:
            from .security import auth_code as _ac
            raw = _ac.get_setting(db_path, ALLOWED_FS_ROOTS_KEY, "")
            if raw:
                import json
                extra = json.loads(raw)
                if isinstance(extra, list):
                    for r in extra[:MAX_CUSTOM_FS_ROOTS]:
                        s = str(r or "").strip()
                        if not s or _sec_paths.is_forbidden_fs_root(s):
                            continue
                        real = os.path.realpath(s)
                        if _sec_paths.is_forbidden_fs_root(real):
                            continue
                        roots.append(real)
        except Exception:  # noqa: BLE001
            pass
    out = []
    for r in roots:
        if r not in out:
            out.append(r)
    return out


def get_custom_fs_roots(db_path: str) -> list[str]:
    """读取管理员自定义的允许根目录清单。"""
    from .security import auth_code as _ac
    try:
        import json
        item = json.loads(_ac.get_setting(db_path, ALLOWED_FS_ROOTS_KEY, "") or "[]")
        if not isinstance(item, list):
            return []
        return [str(x) for x in item if isinstance(x, str) and str(x).strip()][:MAX_CUSTOM_FS_ROOTS]
    except Exception:  # noqa: BLE001
        return []


def check_custom_fs_root(path: str) -> tuple[str, str]:
    """校验候选自定义根目录（不要求已入白名单）：绝对路径、非系统/敏感目录、存在且可读。"""
    s = str(path or "").strip().replace("\\", "/")
    if not s.startswith("/"):
        return "", "根目录必须是绝对路径"
    s = s.rstrip("/") or "/"
    if _sec_paths.is_forbidden_fs_root(s):
        return "", "禁止使用系统目录或静态/敏感目录"
    real = os.path.realpath(s)
    if _sec_paths.is_forbidden_fs_root(real):
        return "", "禁止使用系统目录或静态/敏感目录"
    if not os.path.isdir(real):
        return "", "目录不存在或不可访问"
    try:
        with os.scandir(real):
            pass
    except OSError:
        return "", "目录不可读"
    return real, ""


def set_custom_fs_roots(db_path: str, roots: list[str]) -> list[str]:
    """校验并保存自定义允许根目录（需调用方已完成强认证）。"""
    if not isinstance(roots, list):
        raise ValueError("roots 必须是数组")
    if len(roots) > MAX_CUSTOM_FS_ROOTS:
        raise ValueError(f"最多允许 {MAX_CUSTOM_FS_ROOTS} 个自定义根目录")
    clean = []
    for r in roots:
        real, err = check_custom_fs_root(r)
        if err:
            raise ValueError(err)
        if real not in clean:
            clean.append(real)
    from .security import auth_code as _ac
    import json
    _ac.set_setting(db_path, ALLOWED_FS_ROOTS_KEY, json.dumps(clean))
    return clean


# ── 通知附件代理：管理员配置的信任目录（每项可单独限定文件后缀）──
# 与 ALLOWED_FS_ROOTS 刻意分开：后者管备份/目录浏览且拒绝 /www，
# 而通知附件内置目录 www/pobaby_package/_notify_tmp 就在 /www 下，且代理面向浏览器 HTTP 请求。
_NOTIFY_EXT_RE = re.compile(r"^\.[a-z0-9]{1,16}$")


def _normalize_notification_exts(raw) -> list[str]:
    """把逗号/空格/数组形式的后缀统一成 ['.jpg', '.mp4']；空或 '*' = 不限制。"""
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        tokens = re.split(r"[,，\s;；]+", raw.strip())
    elif isinstance(raw, (list, tuple, set)):
        tokens = []
        for x in raw:
            tokens.extend(re.split(r"[,，\s;；]+", str(x or "").strip()))
    else:
        raise ValueError("后缀列表格式错误")
    out: list[str] = []
    for t in tokens:
        s = str(t or "").strip().lower()
        if not s or s == "*":
            continue
        if not s.startswith("."):
            s = "." + s
        if not _NOTIFY_EXT_RE.match(s):
            raise ValueError(f"非法文件后缀：{t}")
        if s not in out:
            out.append(s)
    return out


def check_notification_asset_dir(path: str, config_dir: str) -> tuple[str, str]:
    """校验候选信任目录，返回 (config 相对 posix 路径或绝对路径, 错误)。

    统一委托 security.paths 校验（配置期与运行期同一套规则）。
    """
    norm_dir, _real, err = _sec_paths.validate_trusted_dir(
        path, config_dir,
        deny_dirs=NOTIFICATION_ASSET_DENY_DIRS,
        deny_files=NOTIFICATION_ASSET_DENY_FILES,
        deny_suffixes=NOTIFICATION_ASSET_DENY_SUFFIX,
    )
    return norm_dir, err


def get_notification_asset_dirs(db_path: str) -> list[dict]:
    """读取管理员配置的通知附件信任目录清单。

    配置损坏的条目直接跳过（fail-closed），不再把非法 exts 当作“不限后缀”。
    """
    from .security import auth_code as _ac
    from ..const import NOTIFICATION_ASSET_DIRS_KEY
    try:
        raw = json.loads(_ac.get_setting(db_path, NOTIFICATION_ASSET_DIRS_KEY, "") or "[]")
        if not isinstance(raw, list):
            return []
        out = []
        for it in raw[:MAX_NOTIFICATION_ASSET_DIRS]:
            if not isinstance(it, dict):
                continue
            d = str(it.get("dir") or "").strip()
            if not d:
                continue
            try:
                exts = _normalize_notification_exts(it.get("exts"))
            except ValueError:
                continue  # 脏配置不再降级为不限后缀
            item = {"dir": d, "exts": exts}
            real = str(it.get("real") or "").strip()
            if real:
                item["real"] = real
            out.append(item)
        return out
    except Exception:  # noqa: BLE001
        return []


def set_notification_asset_dirs(db_path: str, config_dir: str, items) -> list[dict]:
    """校验并保存通知附件信任目录清单（需调用方已完成强认证）。

    保存规范路径 real 供运行期比对根是否被替换；拒绝父子重叠目录。
    """
    from .security import auth_code as _ac
    from ..const import NOTIFICATION_ASSET_DIRS_KEY
    if not isinstance(items, list):
        raise ValueError("dirs 必须是数组")
    if len(items) > MAX_NOTIFICATION_ASSET_DIRS:
        raise ValueError(f"最多允许 {MAX_NOTIFICATION_ASSET_DIRS} 个信任目录")
    clean = []
    seen: list[str] = []
    for it in items:
        if not isinstance(it, dict):
            raise ValueError("每项必须包含 dir 与 exts")
        norm_dir, real, err = _sec_paths.validate_trusted_dir(
            it.get("dir"), config_dir,
            deny_dirs=NOTIFICATION_ASSET_DENY_DIRS,
            deny_files=NOTIFICATION_ASSET_DENY_FILES,
            deny_suffixes=NOTIFICATION_ASSET_DENY_SUFFIX,
        )
        if err:
            raise ValueError(err)
        if any(_sec_paths._cmp(real) == _sec_paths._cmp(x) for x in seen):
            continue
        for existing in seen:
            if _sec_paths.check_no_overlap(existing, real):
                raise ValueError("信任目录不能相互包含（父子目录重叠）")
        seen.append(real)
        clean.append({
            "dir": norm_dir,
            "exts": _normalize_notification_exts(it.get("exts")),
            "real": real,
        })
    _ac.set_setting(db_path, NOTIFICATION_ASSET_DIRS_KEY, json.dumps(clean, ensure_ascii=False))
    return clean


def notification_asset_dir_match(real: str, config_dir: str, dirs: list[dict]) -> tuple[bool, list[str]]:
    """real 是否落在某个信任目录内；重叠时取最具体根，根被替换时跳过。"""
    matches: list[tuple[int, list[str]]] = []
    for it in dirs or []:
        if not isinstance(it, dict):
            continue
        try:
            root = _sec_paths.resolve_trusted_root(
                it, config_dir,
                deny_dirs=NOTIFICATION_ASSET_DENY_DIRS,
                deny_files=NOTIFICATION_ASSET_DENY_FILES,
                deny_suffixes=NOTIFICATION_ASSET_DENY_SUFFIX,
            )
        except _sec_paths.PathDenied:
            continue
        if _sec_paths._is_under(real, root):
            matches.append((len(_sec_paths._cmp(root)), list(it.get("exts") or [])))
    if not matches:
        return False, []
    matches.sort(key=lambda x: x[0], reverse=True)
    return True, matches[0][1]


def _check_remote_allowed(request: web.Request) -> web.Response | None:
    """认证/管理入口同网段门禁：由 permissions 统一求值，默认拒绝（fail-closed）。

    该函数也会被 auth_public 端点直接调用，因此绝不能把内部哨兵状态码 444
    作为真实 HTTP 状态码写出（H1）：reset 策略在这里走统一响应工厂
    （中止连接；中止失败回退 503，绝不回落 200 或发出 444）。
    """
    hass = request.app["hass"]
    dec = pm.evaluate(hass, hass.data.get(DOMAIN, {}).get("db_path", ""),
                      "auth_entry", request=request, credential="anonymous")
    if dec.allowed:
        return None
    if dec.status == pm.STATUS_RESET:
        # 断链策略：直接经统一响应工厂中止连接；中止失败回退 503，绝不写出 444 或 200
        return _sec_responses.drop_connection(request)
    if dec.status == 204:
        return web.Response(status=204)
    return web.json_response({"success": False, "error": dec.reason or "仅允许 HA 同网段访问"},
                             status=dec.status or 403)


def _check_origin(request: web.Request) -> web.Response | None:
    """写操作同源校验；供 auth_public 登录/改密/找回接口与统一鉴权层共用。

    「允许远程访问」开关打开后不再做 Origin/局域网来源限制。
    """
    hass = request.app["hass"]
    if pm.switch_state(hass, "allow_remote_access"):
        return None
    origin = request.headers.get("Origin", "")
    if not origin or request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    db_path = hass.data.get(DOMAIN, {}).get("db_path", "")
    cidrs = pm.get_trusted_cidrs(db_path)
    trusted = pm.is_trusted_ip(_get_client_ip(request), cidrs)
    # Origin: null 常见于 HA App WebView / 沙箱上下文；用浏览器生成的 Sec-Fetch-Site 判定来源性质
    if origin.strip().lower() == "null":
        fetch_site = str(request.headers.get("Sec-Fetch-Site", "")).lower()
        if trusted and fetch_site != "cross-site" and fetch_site in ("same-origin", "none", ""):
            return None
        _LOGGER.warning("[auth] 拒绝跨域写操作(origin=null) host=%s remote=%s sec_fetch_site=%s",
                        request.host, request.remote, fetch_site or "-")
        return web.json_response({"success": False, "error": "不允许跨域写操作"}, status=403)
    if not _origin_allowed(request, origin):
        _LOGGER.warning("[auth] 拒绝跨域写操作 origin=%s host=%s remote=%s",
                        origin, request.host, request.remote)
        return web.json_response({"success": False, "error": "不允许跨域写操作"}, status=403)
    return None


def _origin_allowed(request: web.Request, origin: str) -> bool:
    """同源写操作校验：HA 配置主机、request.host、可信 CIDR 与同 /24 局域网私有 Origin。"""
    from urllib.parse import urlparse
    if origin.strip().lower() == "null":
        return False
    origin_host = (urlparse(origin).hostname or "").lower()
    if not origin_host:
        return False
    allowed = {h.lower().split(":")[0] for h in _ha_local_hosts(request)}
    if origin_host in allowed:
        return True
    hass = request.app["hass"]
    cidrs = pm.get_trusted_cidrs(hass.data.get(DOMAIN, {}).get("db_path", ""))
    origin_ip = _resolve_private_ip(origin_host)
    if origin_ip and pm.is_trusted_ip(origin_ip, cidrs):
        return True
    # 与可信来源或 TCP 对端同 /24 的私有 Origin（反代/Host 改写场景）
    peers = [_get_client_ip(request)] + [_resolve_private_ip(h) for h in _ha_config_hosts(request)]
    return bool(origin_ip and any(
        pm.is_trusted_ip(origin_ip, [f"{p.rsplit('.', 1)[0]}.0/24"])
        for p in peers if p and _is_private_ip(p)))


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
    _settings_cache.invalidate(db_path)  # 可能迁移 / 新建了记录，快照需重载


def _admin_password(db_path: str) -> str:
    """读取管理密码哈希（兼容旧调用；不再返回明文）。

    优先取进程内快照；行不存在（库尚未初始化）时回退旧路径，顺带完成明文→哈希迁移。
    """
    stored = _settings_cache.get_value(db_path, "admin_password")
    if stored is not None:
        return stored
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


_PROCESS_ADMIN_SECRET = secrets.token_hex(32)


def _admin_session_secret(db_path: str) -> str:
    """db_viewer 会话随机 secret（落 api_settings，数据库不可用时用进程内 secret）。

    优先取进程内快照；记录不存在时才走建表 / 首次生成路径。
    """
    cached = _settings_cache.get_value(db_path, "admin_token_secret")
    if cached:
        return cached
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
            _settings_cache.invalidate(db_path)
    except Exception:
        return _PROCESS_ADMIN_SECRET


def _make_admin_token(db_path: str) -> str:
    """管理会话指纹：随机 secret + 管理口令哈希（仅服务端比对，不作为 cookie 值）。"""
    pw_hash = _admin_password(db_path)
    secret = _admin_session_secret(db_path)
    return hashlib.sha256(f"hds_auth_{secret}:{pw_hash}".encode()).hexdigest()


ADMIN_SESSION_TTL = 86400
_ADMIN_SESSIONS: dict[str, tuple[float, str]] = {}  # 随机会话 ID -> (过期时间, 指纹)


def issue_admin_session(db_path: str) -> str:
    """签发一次随机会话 ID；服务端保存签发时间与指纹，可主动注销/过期。"""
    now = time.time()
    for k, (exp, _) in list(_ADMIN_SESSIONS.items()):
        if exp <= now:
            _ADMIN_SESSIONS.pop(k, None)
    token = secrets.token_urlsafe(32)
    _ADMIN_SESSIONS[token] = (now + ADMIN_SESSION_TTL, _make_admin_token(db_path))
    return token


def verify_admin_session(db_path: str, token: str) -> bool:
    """校验随机会话 ID 是否有效、未过期且口令/secret 指纹匹配。"""
    if not token:
        return False
    item = _ADMIN_SESSIONS.get(token)
    if not item:
        return False
    exp, fp = item
    if exp <= time.time():
        _ADMIN_SESSIONS.pop(token, None)
        return False
    return hmac.compare_digest(fp, _make_admin_token(db_path))


def logout_admin_session(db_path: str, token: str) -> None:
    """仅注销当前请求的会话 ID，不影响其他管理员。"""
    _ADMIN_SESSIONS.pop(token, None)


def revoke_admin_sessions(db_path: str) -> None:
    """注销全部管理会话并轮换持久化 secret（改密时使用）。"""
    _ADMIN_SESSIONS.clear()
    try:
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            conn.execute(
                f"INSERT INTO {TABLE_API_SETTINGS} (skey, svalue) VALUES ('admin_token_secret', ?) "
                "ON CONFLICT(skey) DO UPDATE SET svalue=excluded.svalue",
                (secrets.token_hex(32),),
            )
            conn.commit()
        finally:
            conn.close()
        _settings_cache.invalidate(db_path)
    except Exception:
        pass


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


def _api_key_id(db_path: str, key: str) -> int | None:
    """按哈希查找已启用 API Key 的 id（用于接口级授权）。

    经进程内快照读取；快照里查不到时由 settings_cache 绕过缓存直查一次，
    保证刚新建 / 轮换的 Key 立即可用。
    """
    if not key:
        return None
    hit = _settings_cache.lookup_api_key(db_path, hash_api_key(str(key)))
    return int(hit[0]) if hit and hit[2] else None


def _drop_connection(request) -> web.Response:
    """不发送任何 HTTP 响应，直接重置底层 TCP 连接（统一由 security.responses 实现）。

    无法中止连接时回退为明确 503 拒绝，绝不回落默认 200（H2）。
    """
    return _sec_responses.drop_connection(request)


def _auth_guarded(fn):
    """给每个 HTTP handler 套上「必须带有效 API Key」的鉴权层。

    为什么在类级别包：HA 注册视图时直接取 `view.get/post/...` 作为 handler，
    没有统一的 aiohttp View 分发点；用 `__init_subclass__` 包一层是唯一
    覆盖全部 200 个视图、又不用逐个改 handler 的做法。
    `functools.wraps` 保留签名（含路径参数），aiohttp 才能继续按 match_info 注入参数。
    """

    @functools.wraps(fn)
    async def wrapper(self, request, *args, **kwargs):
        resp = None
        try:
            # 鉴权要读的设置 / Key 走进程内快照；快照过期时先在线程池里预热，
            # 不让 SQLite 读取落在事件循环线程上（预热失败不阻断请求，后续按原逻辑兜底）
            db_path = getattr(self, "_db_path", "")
            if db_path and _settings_cache.peek(db_path) is None:
                try:
                    await request.app["hass"].async_add_executor_job(_settings_cache.refresh, db_path)
                except Exception:  # noqa: BLE001
                    pass
            # auth_public 只是“匿名认证模式”，仍要进入统一包装层（异常脱敏 / 444 拦截）
            if (not request.get("hds_auth_checked")
                    and not getattr(self, "auth_public", False)):
                resp = self._check_request_auth(request)
            if resp is None:
                resp = await fn(self, request, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("HTTP handler 未捕获异常 path=%s", getattr(request, "path", ""))
            resp = _sec_responses.exception_response(exc)
        if getattr(resp, "status", None) == pm.STATUS_RESET:
            return _drop_connection(request)
        return resp

    wrapper._hds_auth_guarded = True
    return wrapper


REGISTERED_VIEW_URLS: set[str] = set()
REGISTERED_VIEW_CLASSES: list[type] = []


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
        REGISTERED_VIEW_CLASSES.append(cls)
        if getattr(cls, "url", ""):
            REGISTERED_VIEW_URLS.add(str(cls.url))
        # 所有方法（含 auth_public 匿名端点）都进入统一包装层；匿名模式由 wrapper 内判断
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
                result, status=status_code, dumps=json_dumps, compress=compress,
                headers=_JSON_HEADERS,
            )
        except TypeError:  # 老 aiohttp 没有 compress 参数：退回原始行为
            return web.json_response(
                result, status=status_code, dumps=json_dumps, headers=_JSON_HEADERS)

    async def _exec_in_executor(self, hass: HomeAssistant, func, *args, **kwargs):
        """将阻塞函数提交到 HA 线程池执行（支持关键字参数：HA 的 async_add_executor_job 仅收位置参数）。"""
        if kwargs:
            func = functools.partial(func, *args, **kwargs)
            return await hass.async_add_executor_job(func)
        return await hass.async_add_executor_job(func, *args)

    def _check_api_enabled(self, request: web.Request) -> web.Response | None:
        """检查 API 访问开关 + API Key。开关关闭或无有效 Key 返回 403 JSON（带 body，前端可解析）。"""
        _RESP_COMPRESS.set(_parse_compress(request))
        if request.get("hds_auth_checked"):
            return None
        hass: HomeAssistant = request.app["hass"]
        if not hass.data.get(DOMAIN, {}).get("api_enabled", True):
            return web.json_response(
                {"success": False, "error": "API 访问未启用"},
                status=pm.builtin_effect_status(self._db_path, "api_enabled"))
        # 检查 API Key
        key = request.query.get("key", "") or request.headers.get("Authorization", "").replace("Bearer ", "")
        if not key:
            return web.json_response({"success": False, "error": "缺少 API Key 参数"}, status=403)
        if not _verify_api_key(self._db_path, key):
            return web.json_response({"success": False, "error": "API Key 无效或已禁用"}, status=403)
        request["hds_auth_checked"] = True
        return None

    def _check_admin_session(self, request: web.Request) -> bool:
        """校验 db_viewer 管理会话 cookie（随机会话 ID + 服务端过期 + 同网段门禁）。"""
        token = request.cookies.get("hds_auth", "") or ""
        if not token or not self._db_path:
            return False
        if _check_remote_allowed(request) is not None:
            return False
        hass: HomeAssistant = request.app["hass"]
        # 「数据库浏览器」开关关闭时，旧会话也不再放行
        if not hass.data.get(DOMAIN, {}).get("db_viewer_enabled", True):
            return False
        return verify_admin_session(self._db_path, token)

    def _check_request_auth(self, request: web.Request) -> web.Response | None:
        """统一鉴权：所有接口必须带有效 API Key。

        - 普通接口：`?key=` / `Authorization: Bearer <key>`，缺一不可；
        - `auth_allow_admin=True` 的 bootstrap 接口（密钥管理 / 改管理口令）：
          额外接受 db_viewer 登录会话 cookie，避免「还没有 Key 就进不了管理页」的死锁。
        """
        _RESP_COMPRESS.set(_parse_compress(request))
        # 强认证解锁/取码端点放行到 handler 做 action 级熔断判断（其余 action 仍由 handler 204）
        if str(request.path).rstrip("/") == "/api/ha_data_store/admin/security":
            request["_hds_allow_unlock"] = True
        if request.get("hds_auth_checked"):
            return None
        hass: HomeAssistant = request.app["hass"]
        if not pm.switch_state(hass, "api_enabled"):
            return web.json_response({"success": False, "error": "API 访问未启用"},
                                     status=pm.builtin_effect_status(self._db_path, "api_enabled"))
        key = (request.query.get("key", "")
               or request.headers.get("Authorization", "").replace("Bearer ", ""))
        allow_admin = bool(getattr(self, "auth_allow_admin", False))
        key_id = None
        if key:
            key_id = _api_key_id(self._db_path, key)
            if key_id is None:
                # 提供了无效 Key 一律拒绝；仅熔断解锁所需的 /admin/security 与 /db_viewer
                # 在管理会话有效时允许页面旧 Key 回退（随后仍走 admin_session 资源组求值）。
                unlock_endpoint = str(request.path).rstrip("/") in (
                    "/api/ha_data_store/admin/security", "/api/ha_data_store/db_viewer")
                if (key and not (unlock_endpoint and allow_admin)) or not (allow_admin and self._check_admin_session(request)):
                    return web.json_response(
                        {"success": False, "error": "API Key 无效或已禁用"}, status=403)
                if (resp := _check_origin(request)) is not None:
                    return resp
                dec = pm.evaluate(hass, self._db_path, getattr(self, "perm_group", "api_data"),
                                  request=request, credential="admin_session", key_id=None)
                if not dec.allowed:
                    return web.json_response(
                        {"success": False, "error": dec.reason or "无权访问"},
                        status=dec.status or 403)
            else:
                # 有效 API Key 豁免 Origin 校验（Key 本身即凭据，避免反代下自动化 POST 被误伤）
                # 同时求值该视图所属资源组与 api_data，避免只读 Key 借 ?type 触达高危写/管理接口
                group = getattr(self, "perm_group", "api_data")
                for g in dict.fromkeys((group, "api_data")):
                    dec = pm.evaluate(hass, self._db_path, g,
                                      request=request, credential="api_key", key_id=key_id)
                    if not dec.allowed:
                        return web.json_response(
                            {"success": False, "error": dec.reason or "无权访问"},
                            status=dec.status or 403)
                if group in pm.REMOTE_GUARDED_GROUPS:
                    if (resp := _check_remote_allowed(request)) is not None:
                        return resp
                if not pm.is_api_allowed(self._db_path, key_id, request):
                    return web.json_response(
                        {"success": False, "error": "该 API Key 无权访问此接口"}, status=403)
                # 每枚 Key 独立受控开关：开关关闭时该 Key 全部授权失效
                _ok_sw, _status_sw = pm.is_key_switch_on(hass, self._db_path, key_id)
                if not _ok_sw:
                    return web.json_response(
                        {"success": False, "error": "该 API Key 的受控开关未开启"},
                        status=_status_sw)
        else:
            if (resp := _check_origin(request)) is not None:
                return resp
            if not (allow_admin and self._check_admin_session(request)):
                return web.json_response(
                    {"success": False, "error": "缺少 API Key 参数"}, status=403)
            # 管理会话分支求值视图资源组（不叠加 api_data 的外部 Key 自建开关，避免管理员被锁死）
            group = getattr(self, "perm_group", "api_data")
            for g in (group,):
                dec = pm.evaluate(hass, self._db_path, g,
                                  request=request, credential="admin_session", key_id=None)
                if not dec.allowed:
                    return web.json_response(
                        {"success": False, "error": dec.reason or "无权访问"},
                        status=dec.status or 403)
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
            db_path = hass.data.get(DOMAIN, {}).get("db_path", "")
            return web.json_response(
                {"success": False, "error": "API 访问未启用"},
                status=pm.builtin_effect_status(db_path, "api_enabled"))
        return None

    @staticmethod
    def _check_db_viewer_enabled(hass: HomeAssistant) -> web.Response | None:
        """检查数据库浏览器访问开关，关闭时按关闭处置返回 403 / 204 / 断链。"""
        if not hass.data.get(DOMAIN, {}).get("db_viewer_enabled", True):
            db_path = hass.data.get(DOMAIN, {}).get("db_path", "")
            return web.json_response(
                {"success": False, "error": "数据库浏览器访问未启用"},
                status=pm.builtin_effect_status(db_path, "db_viewer_enabled"))
        return None

    @staticmethod
    def _check_db_edit_enabled(hass: HomeAssistant) -> web.Response | None:
        """检查数据库修改开关，关闭时按关闭处置返回 403 / 204 / 断链。"""
        if not hass.data.get(DOMAIN, {}).get("db_edit_enabled", True):
            db_path = hass.data.get(DOMAIN, {}).get("db_path", "")
            return web.json_response(
                {"success": False, "error": "数据库修改未启用"},
                status=pm.builtin_effect_status(db_path, "db_edit_enabled"))
        return None

    @staticmethod
    def _check_push_control_enabled(hass: HomeAssistant) -> web.Response | None:
        """检查「实体网络控制」总开关（默认关闭），关闭时按关闭处置返回。"""
        if not hass.data.get(DOMAIN, {}).get("push_control_enabled", False):
            db_path = hass.data.get(DOMAIN, {}).get("db_path", "")
            return web.json_response(
                {"success": False, "error": "「实体网络控制」总开关未开启"},
                status=pm.builtin_effect_status(db_path, "push_control_enabled"))
        return None


# 内部/配置表：单一真相源在 security.db（此处保留兼容别名）
_INTERNAL_TABLES = _sec_db.INTERNAL_TABLES


def _is_internal_table(name: str) -> bool:
    """判断是否为内部/配置表（委托 security.db，目录/构造器/所有读写入口共用）。"""
    return _sec_db.is_internal_table(name)


def _assert_user_table(name: str) -> str:
    """统一内部表门禁：所有 SQL/DDL/CSV/路由/指标入口必须调用。"""
    return _sec_db.assert_user_table(name)


def _strip_sql_strings(sql: str) -> str:
    """历史兼容函数（已不再作为安全判定使用；保留给外部旧调用）。"""
    return re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"", " ", sql or "")


def _check_sql_internal_tables(sql: str) -> None:
    """裸 SQL 内部表早期检查（委托 security.db 的严格 token 扫描）。"""
    _sec_db.check_sql_internal_tables(sql)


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


def _to_float_or_none(val) -> float | None:
    """将值转为 float，无效值返回 None。"""
    if val is None:
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _is_safe_column_name(name: str) -> bool:
    """用户自定义列名是否安全：支持中文/英文字母/数字/下划线，不能以数字开头。

    仅允许 Unicode 字母/数字与下划线（拒绝引号、空白、点号及 SQL 符号），
    保证双引号包裹后可安全用于 SQLite 标识符。
    """
    s = str(name or "").strip()
    if not s:
        return False
    if not (s[0].isalpha() or s[0] == "_"):
        return False
    return all(ch.isalnum() or ch == "_" for ch in s)


def _safe_sql_column(name: str) -> str:
    """校验并双引号包裹用户自定义列名（支持中文；拒绝引号/空白/SQL 片段）。"""
    s = str(name or "").strip().replace(".", "_")
    if not _is_safe_column_name(s):
        raise ValueError(f"非法列名: {s[:40]}")
    return '"' + s.replace('"', '""') + '"'
