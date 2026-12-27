"""ha_data_store 统一权限策略与决策模块（唯一真相）。

设计目标
--------
- 集中管理内置开关、资源组、策略矩阵、可信 CIDR、自建开关与 API Key 接口授权；
- 所有 HTTP 入口经同一决策函数 `evaluate()` 判定「放行 / 403 / 204 静默丢弃」；
- 默认策略与既有行为保持一致；远程访问开关关闭时仅拦管理/认证入口，
  不影响基于 API Key 的数据读写；可信 CIDR 初始化时自动加入 HA 当前 LAN，
  无法推断时 fail-closed（默认拒绝），避免开关失效。

所有持久化读写均为同步纯 SQLite，可在 executor 中调用；不依赖 api_base（避免循环导入）。
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import sqlite3
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from ...const import DOMAIN
from . import settings_cache as _settings_cache

_LOGGER = logging.getLogger(__name__)

POLICY_KEY = "perm_policy"
TRUSTED_CIDRS_KEY = "perm_trusted_cidrs"
KEY_SCOPES_KEY = "perm_key_scopes"
KEY_APIS_KEY = "perm_key_apis"

# 内置开关：key -> (中文名, 默认状态, 说明)
BUILTIN_SWITCHES: dict[str, tuple[str, bool, str]] = {
    "api_enabled": ("API 访问", True, "所有 /api/ha_data_store/* 接口总闸"),
    "db_viewer_enabled": ("数据库浏览器", True, "管理面板、bootstrap 与管理会话"),
    "db_edit_enabled": ("数据库修改", True, "建表/改表/删表/导入/导出配置"),
    "db_sql_enabled": ("前端执行SQL语句", False, "管理页任意 SQL 执行（每次启动强制关闭）"),
    "push_control_enabled": ("实体网络控制", False, "实体控制 /push_control/*"),
    "file_upload_enabled": ("文件上传接口", False, "文件接收 /file/*"),
    "allow_remote_access": ("远程访问", False, "允许远程进入管理面板/改密（不影响 API Key 数据读写）"),
    "security_lockdown": ("登录安全熔断", False, "熔断：认证与高危写操作静默丢弃"),
}

# 资源组 → 默认绑定开关、默认处置、说明
RESOURCE_GROUPS: dict[str, dict[str, Any]] = {
    "api_data":      {"name": "API 数据读写", "switch": "api_enabled", "effect": "error",
                      "desc": "持有有效 API Key 的普通数据查询/上报，不受远程访问开关约束"},
    "auth_entry":    {"name": "登录与认证入口", "switch": "", "effect": "error",
                      "desc": "登录、二次认证、首次改密、找回密码（由远程访问开关+可信 CIDR 控制）"},
    "bootstrap":     {"name": "管理页与 bootstrap", "switch": "db_viewer_enabled", "effect": "error",
                      "desc": "管理页面、bootstrap/monitor_bundle、管理会话接口"},
    "db_viewer":     {"name": "数据库浏览与查询", "switch": "db_viewer_enabled", "effect": "error",
                      "desc": "浏览表、查询构造器、试运行 SQL"},
    "db_edit":       {"name": "数据库修改", "switch": "db_edit_enabled", "effect": "error",
                      "desc": "建表/改表/删表/清空/导入/导出配置"},
    "db_sql":        {"name": "前端执行 SQL", "switch": "db_sql_enabled", "effect": "error",
                      "desc": "管理页直接执行任意 SQL"},
    "push_control":  {"name": "实体网络控制", "switch": "push_control_enabled", "effect": "error",
                      "desc": "/push_control/* 实体控制"},
    "file_upload":   {"name": "文件上传接口", "switch": "file_upload_enabled", "effect": "error",
                      "desc": "/file/* 文件接收"},
    "sensitive_config": {"name": "安全与权限配置", "switch": "db_viewer_enabled", "effect": "error",
                      "desc": "安全设置、权限矩阵、API Key 管理"},
    "internal_tables": {"name": "内部表读写", "switch": "", "effect": "error",
                      "desc": "api_settings/api_keys/comm_tokens/push_targets 等，默认始终拒绝"},
}

# 熔断期间静默丢弃的资源组（204，不给未授权方任何反馈）
LOCKDOWN_DROP_GROUPS = frozenset({
    "auth_entry", "db_viewer", "db_edit", "db_sql",
    "push_control", "file_upload", "sensitive_config",
})
# 远程开关关闭时受约束的管理/认证入口（API Key 数据读写不在此列）
REMOTE_GUARDED_GROUPS = frozenset({"auth_entry", "bootstrap", "sensitive_config"})

SWITCH_ENTITY_IDS = {
    "api_enabled": "switch.has_api_access",
    "db_viewer_enabled": "switch.has_db_viewer_access",
    "db_edit_enabled": "switch.has_db_edit_access",
    "db_sql_enabled": "switch.has_db_sql_enabled",
    "push_control_enabled": "switch.has_push_control",
    "file_upload_enabled": "switch.has_file_in_box",
    "allow_remote_access": "switch.has_remote_access",
    "security_lockdown": "switch.hds_security_lockdown",
}

# 关闭处置三态：error(403) / drop(204) / reset(不发任何 HTTP 响应，直接重置连接)
EFFECT_RESET = "reset"
STATUS_RESET = 444  # 仅进程内哨兵，绝不会作为 HTTP 状态码发出
VALID_EFFECTS = ("error", "drop", EFFECT_RESET)


def effect_status(effect: str) -> int:
    """把关闭处置映射为状态码；reset 返回内部哨兵 444，由 api_base 断链。"""
    return {"error": 403, "drop": 204, EFFECT_RESET: STATUS_RESET}.get(effect, 403)


# 内置开关默认作用的资源组（矩阵按开关行展示时一次性更新这些组）
SWITCH_DEFAULT_GROUPS: dict[str, list[str]] = {
    "api_enabled": ["api_data"],
    "db_viewer_enabled": ["bootstrap", "db_viewer", "sensitive_config"],
    "db_edit_enabled": ["db_edit"],
    "db_sql_enabled": ["db_sql"],
    "push_control_enabled": ["push_control"],
    "file_upload_enabled": ["file_upload"],
    "allow_remote_access": ["auth_entry"],
    "security_lockdown": list(RESOURCE_GROUPS.keys()),
}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    status: int = 200
    reason: str = ""
    rule: str = ""


def _get_json(db_path: str, key: str, default: Any) -> Any:
    """读取 JSON 设置（经进程内快照缓存；记录缺失 / 库不可用 / JSON 非法返回 default）。"""
    if not db_path:
        return default
    try:
        raw = _settings_cache.get_value(db_path, key)
        return json.loads(raw) if raw else default
    except Exception:  # noqa: BLE001
        return default


def _set_json(db_path: str, key: str, value: Any) -> None:
    if not db_path:
        return
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute(
            "INSERT INTO api_settings (skey, svalue) VALUES (?, ?) "
            "ON CONFLICT(skey) DO UPDATE SET svalue=excluded.svalue",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        conn.commit()
    finally:
        conn.close()
    _settings_cache.invalidate(db_path)


def default_rules() -> list[dict]:
    """默认策略矩阵：与既有行为一致，仅修复远程开关 fail-closed。"""
    return [
        {"group": g, "switch": cfg["switch"], "effect": cfg["effect"],
         "require_2fa": False, "note": cfg["desc"]}
        for g, cfg in RESOURCE_GROUPS.items()
    ]


def get_policy(db_path: str) -> dict:
    """读取完整策略配置；缺失字段自动补默认值。"""
    raw = _get_json(db_path, POLICY_KEY, {}) or {}
    if not isinstance(raw, dict):
        raw = {}
    defaults = {r["group"]: r for r in default_rules()}
    rules = raw.get("rules")
    merged: list[dict] = []
    seen: set[str] = set()
    if isinstance(rules, list):
        for item in rules:
            if not isinstance(item, dict) or item.get("group") not in RESOURCE_GROUPS:
                continue
            g = item["group"]
            base = dict(defaults[g])
            base.update({k: v for k, v in item.items()
                         if k in ("switch", "effect", "require_2fa", "note")})
            merged.append(base)
            seen.add(g)
    for g, base in defaults.items():
        if g not in seen:
            merged.append(base)
    custom = raw.get("custom_switches")
    if not isinstance(custom, list):
        custom = []
    scopes = raw.get("key_scopes")
    if not isinstance(scopes, dict):
        scopes = {}
    key_apis = raw.get("key_apis")
    if not isinstance(key_apis, dict):
        key_apis = {}
    return {"rules": merged, "custom_switches": custom,
            "key_scopes": scopes, "key_apis": key_apis}


def set_policy(db_path: str, policy: dict) -> None:
    clean = get_policy(db_path)
    if isinstance(policy.get("rules"), list):
        clean["rules"] = policy["rules"]
    if isinstance(policy.get("custom_switches"), list):
        clean["custom_switches"] = policy["custom_switches"]
    if isinstance(policy.get("key_scopes"), dict):
        clean["key_scopes"] = policy["key_scopes"]
    if isinstance(policy.get("key_apis"), dict):
        clean["key_apis"] = policy["key_apis"]
    _set_json(db_path, POLICY_KEY, clean)


def get_rule(db_path: str, group: str) -> dict:
    for r in get_policy(db_path)["rules"]:
        if r["group"] == group:
            return r
    return default_rules()[0] if group not in RESOURCE_GROUPS else {
        "group": group, **RESOURCE_GROUPS[group], "require_2fa": False}


def update_rule(db_path: str, group: str, **fields) -> dict:
    if group not in RESOURCE_GROUPS:
        raise ValueError(f"未知资源组 {group}")
    policy = get_policy(db_path)
    for r in policy["rules"]:
        if r["group"] == group:
            if "switch" in fields and fields["switch"] and fields["switch"] not in BUILTIN_SWITCHES:
                raise ValueError("绑定开关非法")
            if "effect" in fields and fields["effect"] not in ("allow", "error", "drop"):
                raise ValueError("处置方式必须为 allow / error / drop")
            r.update({k: v for k, v in fields.items() if k in ("switch", "effect", "require_2fa", "note")})
            break
    _set_json(db_path, POLICY_KEY, policy)
    return get_rule(db_path, group)


def _normalize_cidrs(cidrs: Any) -> list[str]:
    out: list[str] = []
    for item in (cidrs or []):
        s = str(item or "").strip()
        if not s:
            continue
        try:
            net = ipaddress.ip_network(s, strict=False)
        except ValueError as exc:
            raise ValueError(f"非法 CIDR: {s}") from exc
        text = str(net)
        if text not in out:
            out.append(text)
        if len(out) > 32:
            raise ValueError("最多配置 32 条可信 CIDR")
    return out


def get_trusted_cidrs(db_path: str) -> list[str]:
    raw = _get_json(db_path, TRUSTED_CIDRS_KEY, None)
    if raw is None:
        return []
    return _normalize_cidrs(raw)


def set_trusted_cidrs(db_path: str, cidrs: Any) -> list[str]:
    norm = _normalize_cidrs(cidrs)
    _set_json(db_path, TRUSTED_CIDRS_KEY, norm)
    return norm


def _ha_lan_cidr(hass: Any) -> str:
    """从 HA 自身配置推导当前 LAN 的 /24 CIDR，不采信任何客户端请求头。"""
    try:
        cfg = getattr(hass, "config", None)
        host = urlparse(str(getattr(cfg, "internal_url", "") or "")).hostname or ""
        if not host:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.connect(("8.8.8.8", 80))
                host = sock.getsockname()[0]
            except Exception:  # noqa: BLE001
                host = socket.gethostbyname(socket.gethostname())
            finally:
                sock.close()
        ip = ipaddress.ip_address(host)
        if ip.is_private and isinstance(ip, ipaddress.IPv4Address):
            return str(ipaddress.ip_network(f"{ip}/24", strict=False))
    except Exception:  # noqa: BLE001
        pass
    return ""


def init_trusted_cidrs(hass: Any, db_path: str) -> list[str]:
    """首次初始化：自动把 HA 当前 LAN 加入可信 CIDR；推不出则留空（fail-closed）。"""
    raw = _get_json(db_path, TRUSTED_CIDRS_KEY, None)
    if raw is not None:
        return _normalize_cidrs(raw)
    cidr = _ha_lan_cidr(hass)
    out = [cidr] if cidr else []
    _set_json(db_path, TRUSTED_CIDRS_KEY, out)
    return out


def is_trusted_ip(ip: str, cidrs: list[str]) -> bool:
    """判断来源 IP 是否命中可信 CIDR（本机回环始终视为本地可信）。"""
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
        if addr.is_loopback:
            return True
        for cidr in cidrs:
            if addr in ipaddress.ip_network(cidr, strict=False):
                return True
    except ValueError:
        return False
    return False


def switch_state(hass: Any, key: str) -> bool:
    """读取内置开关当前状态（优先 hass.data，兼容实体状态）。"""
    if not hass:
        return BUILTIN_SWITCHES.get(key, (False, False, ""))[1]
    eid = SWITCH_ENTITY_IDS.get(key)
    if eid:
        st = None
        try:
            st = hass.states.get(eid)
        except Exception:  # noqa: BLE001
            pass
        if st is not None:
            return str(st.state).lower() == "on"
    return bool(hass.data.get(DOMAIN, {}).get(key, BUILTIN_SWITCHES.get(key, (False, False, ""))[1]))


def custom_switch_allowed(hass: Any, db_path: str, group: str) -> Decision | None:
    """自建 input_boolean.* / switch.* 绑定检查；返回 None 表示无匹配规则。"""
    for item in get_policy(db_path)["custom_switches"]:
        if not isinstance(item, dict) or item.get("group") != group:
            continue
        eid = str(item.get("entity_id") or "")
        if not re.fullmatch(r"(input_boolean|switch)\.[A-Za-z0-9_]+", eid):
            return Decision(False, 403, f"自建开关 {eid} 非法", "custom_switch")
        st = None
        try:
            st = hass.states.get(eid)
        except Exception:  # noqa: BLE001
            pass
        if st is None:
            return Decision(False, 403, f"自建开关 {eid} 不存在", "custom_switch")
        effect = item.get("effect", "error")
        if str(st.state).lower() == "on":
            continue
        status = 200 if effect == "allow" else effect_status(effect)
        return Decision(effect == "allow", status, f"自建开关 {eid} 关闭", f"custom:{eid}")
    return None


def api_key_scopes(db_path: str, key_id: int | None) -> list[str] | None:
    """返回指定 API Key 允许的资源组；未配置返回 None（不限制）。"""
    if key_id is None:
        return None
    if _settings_cache.key_name(db_path, key_id) == "__db_viewer__":
        return None  # 系统页面 Key 固定全量，不可被前台策略锁死
    scopes = get_policy(db_path)["key_scopes"]
    val = scopes.get(str(key_id))
    if val is None:
        return None
    if isinstance(val, list):
        return [str(x) for x in val]
    return None


def set_api_key_scopes(db_path: str, key_id: int, groups: list[str]) -> None:
    valid = set(RESOURCE_GROUPS)
    for g in groups:
        if g not in valid:
            raise ValueError(f"未知资源组 {g}")
    policy = get_policy(db_path)
    policy["key_scopes"][str(key_id)] = [str(g) for g in groups]
    _set_json(db_path, POLICY_KEY, policy)


def get_key_apis(db_path: str, key_id: int | None) -> list[str] | None:
    """返回指定 API Key 允许的 cascader 接口键；未配置返回 None（不限制）。"""
    if key_id is None:
        return None
    if _settings_cache.key_name(db_path, key_id) == "__db_viewer__":
        return None
    val = get_policy(db_path)["key_apis"].get(str(key_id))
    if isinstance(val, list):
        return [str(x) for x in val]
    return None


def set_key_apis(db_path: str, key_id: int, apis: list[str]) -> list[str]:
    policy = get_policy(db_path)
    clean = [str(x).strip() for x in (apis or []) if str(x or "").strip()][:2000]
    policy["key_apis"][str(key_id)] = clean
    _set_json(db_path, POLICY_KEY, policy)
    return clean


def clear_key_apis(db_path: str, key_id: int) -> None:
    """清除 Key 的接口限制，恢复全量不限制。"""
    policy = get_policy(db_path)
    policy["key_apis"].pop(str(key_id), None)
    _set_json(db_path, POLICY_KEY, policy)


def key_api_groups(db_path: str, key_id: int | None) -> list[str] | None:
    """把 Key 的接口键清单折算为勾选的接口组（None = 全量不限制）。"""
    allowed = get_key_apis(db_path, key_id)
    if allowed is None:
        return None
    from ...features.api_catalog import api_catalog as cat
    s = set(allowed)
    return [g["key"] for g in cat.get_api_catalog(db_path)
            if g["items"] and any(it["value"] in s for it in g["items"])]


def set_key_api_groups(db_path: str, key_id: int, group_keys: list[str],
                       read_only: bool = False) -> list[str]:
    """按接口组授权：展开组内接口键写入 perm_key_apis。

    read_only=True 时跳过写入 / 上传类接口，仅放行读取接口。
    """
    from ...features.api_catalog import api_catalog as cat
    by = {g["key"]: g for g in cat.get_api_catalog(db_path)}
    vals: list[str] = []
    for gk in group_keys or []:
        g = by.get(str(gk))
        if g:
            for it in g["items"]:
                if read_only and cat.is_write_item(it["value"], it.get("text", "")):
                    continue
                vals.append(it["value"])
    return set_key_apis(db_path, key_id, vals)


def is_key_read_only(db_path: str, key_id: int) -> bool:
    """按组授权的 Key 是否只放行读取接口（全量 Key 返回 False）。"""
    from ...features.api_catalog import api_catalog as cat
    allowed = get_key_apis(db_path, key_id)
    if allowed is None:
        return False
    s = set(allowed)
    by_val = {it["value"]: it for g in cat.get_api_catalog(db_path) for it in g["items"]}
    return bool(s) and not any(
        by_val.get(v, {}).get("access") == "write"
        or cat.is_write_item(v, by_val.get(v, {}).get("text", ""))
        for v in s)


# 仅这些参数化查询入口允许用 ?type/query_type/q 决定接口键；
# 其余路径（含 alter_table / ext / custom / logs 等）必须由实际 method+path 决定，防止 ?type 越权。
_TYPE_DRIVEN_PATHS = frozenset({
    "/api/ha_data_store/query",
    "/api/ha_data_store/attr_types",
    "/api/ha_data_store/ph",
})


def is_api_allowed(db_path: str, key_id: int, request: Any, api_key: str = "") -> bool:
    """按目录接口键校验受限 API Key 是否有权访问本次请求（fail-closed）。

    只有全量 Key（allowed is None）不受具体接口清单约束；
    受限 Key 必须命中目录登记的接口键，未登记路径一律拒绝。
    """
    allowed = get_key_apis(db_path, key_id)
    if allowed is None:
        return True
    from ...features.api_catalog import api_catalog as cat
    method = str(getattr(request, "method", "") or "GET").upper()
    path = str(getattr(request, "path", "") or "").rstrip("/")
    qt = api_key or cat.api_key_by_route(method, path)
    if not qt:
        # 动态目录项：ext 免重启接口与自定义路由
        if path.startswith("/api/ha_data_store/ext/"):
            qt = "ext:" + path.rsplit("/", 1)[-1]
        elif path.startswith("/api/ha_data_store/custom/"):
            qt = path.split("/api/ha_data_store/custom/", 1)[1]
        elif path in _TYPE_DRIVEN_PATHS and request is not None:
            for name in ("type", "query_type", "q"):
                v = getattr(request, "query", {}).get(name, "")
                if v and str(v) in cat.all_api_values(db_path):
                    qt = str(v)
                    break
    if not qt:
        return False
    return qt in allowed


def _lockdown_active(hass: Any, db_path: str) -> bool:
    """熔断真相取持久化状态，避免 HA 实体 ID 被占用/改名导致 204 门禁 fail-open。"""
    try:
        from . import auth_code as _ac
        return bool(_ac.get_lockdown(db_path).get("active"))
    except Exception:  # noqa: BLE001
        # 读库失败按 fail-closed 处理，不回退到可改名的 HA 实体状态
        _LOGGER.warning("[perm] 读取持久化熔断状态失败，按熔断中处理")
        return True


def evaluate(
    hass: Any, db_path: str, group: str, *,
    request: Any = None, credential: str = "api_key", key_id: int | None = None,
) -> Decision:
    """统一策略求值：返回放行 / 403 错误 / 204 静默丢弃。

    credential: "api_key" | "admin_session" | "anonymous"
    """
    if group not in RESOURCE_GROUPS:
        return Decision(False, 403, "未知资源组", "invalid_group")
    # 1) API 总闸（不阻断 HA 本地实体）
    if group != "internal_tables" and not switch_state(hass, "api_enabled"):
        return Decision(False, builtin_effect_status(db_path, "api_enabled"),
                        "API 访问总开关未开启", "api_enabled")
    # 2) 登录安全熔断：高危写/认证入口静默丢弃；
    #    默认 api_data 组上的写/删方法也一并 204，避免未声明 perm_group 的高危 View 漏网
    allow_unlock = bool(request.get("_hds_allow_unlock", False)) if request is not None else False
    if _lockdown_active(hass, db_path) and not allow_unlock:
        method = str(getattr(request, "method", "") or "").upper() if request is not None else ""
        if group in LOCKDOWN_DROP_GROUPS or (group == "api_data" and method in ("POST", "PUT", "PATCH", "DELETE")):
            return Decision(False, builtin_effect_status(db_path, "security_lockdown"),
                            "登录安全熔断中", "security_lockdown")
    # 3) 远程访问开关：只约束管理/认证入口，API Key 数据读写放行
    if (group in REMOTE_GUARDED_GROUPS
            and not switch_state(hass, "allow_remote_access")):
        cidrs = get_trusted_cidrs(db_path)
        ip = str(getattr(request, "remote", "") or "")
        if not is_trusted_ip(ip, cidrs):
            return Decision(False, 403, "仅允许 HA 同网段访问", "allow_remote_access")
    # 4) 自建开关
    dec = custom_switch_allowed(hass, db_path, group)
    if dec is not None:
        return dec
    # 5) 绑定内置开关的策略矩阵
    rule = get_rule(db_path, group)
    sw = rule.get("switch") or ""
    if sw and sw in BUILTIN_SWITCHES and not switch_state(hass, sw):
        effect = rule.get("effect", "error")
        status = 200 if effect == "allow" else effect_status(effect)
        reason = f"{BUILTIN_SWITCHES[sw][0]}未开启"
        return Decision(effect == "allow", status, reason, sw)
    # 6) API Key 接口授权
    if credential == "api_key":
        allowed = api_key_scopes(db_path, key_id)
        if allowed is not None and group not in allowed:
            return Decision(False, 403, "该 API Key 无权访问此接口组", "key_scope")
    return Decision(True, 200, "", f"rule:{group}")


# ── Key 受控开关（每枚 Key 独立绑定一个 input_boolean/switch/内置开关）──────
KEY_SWITCH_KEY = "perm_key_switch"
KEY_EFFECTS_KEY = "perm_key_effects"
BUILTIN_EFFECTS_KEY = "perm_builtin_effects"
DEFAULT_BUILTIN_EFFECTS = {
    "api_enabled": "error",
    "db_viewer_enabled": "error",
    "db_edit_enabled": "error",
    "db_sql_enabled": "error",
    "push_control_enabled": "error",
    "file_upload_enabled": "drop",
    "allow_remote_access": "error",
    "security_lockdown": "drop",
}
CUSTOM_SWITCH_RE = re.compile(r"(input_boolean|switch)\.[A-Za-z0-9_]+")


def get_builtin_effects(db_path: str) -> dict:
    """内置开关关闭时的处置（error=403 / drop=204 / reset=断链），默认与既有行为一致。"""
    raw = _get_json(db_path, BUILTIN_EFFECTS_KEY, {}) or {}
    out = dict(DEFAULT_BUILTIN_EFFECTS)
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k in out and v in VALID_EFFECTS:
                out[k] = v
    return out


def set_builtin_effect(db_path: str, sw: str, effect: str) -> dict:
    if sw not in BUILTIN_SWITCHES or effect not in VALID_EFFECTS:
        raise ValueError("开关或处置方式非法")
    cur = get_builtin_effects(db_path)
    cur[sw] = effect
    _set_json(db_path, BUILTIN_EFFECTS_KEY, cur)
    return cur


def set_builtin_effects(db_path: str, items: dict) -> dict:
    """批量设置内置开关关闭处置（一次校验、一次落库），返回完整 effects。"""
    if not isinstance(items, dict):
        raise ValueError("effects 必须是对象")
    for sw, eff in items.items():
        if sw not in BUILTIN_SWITCHES or eff not in VALID_EFFECTS:
            raise ValueError("开关或处置方式非法")
    cur = get_builtin_effects(db_path)
    cur.update(items)
    _set_json(db_path, BUILTIN_EFFECTS_KEY, cur)
    return cur


def builtin_effect_status(db_path: str, sw: str) -> int:
    return effect_status(get_builtin_effects(db_path).get(sw, "error"))


def _get_key_switches(db_path: str) -> dict:
    raw = _get_json(db_path, KEY_SWITCH_KEY, {}) or {}
    return raw if isinstance(raw, dict) else {}


def get_key_switch(db_path: str, key_id: int | None) -> str:
    """返回指定 Key 绑定的受控开关实体/内置 key；空串表示不绑定。"""
    if key_id is None:
        return ""
    return str(_get_key_switches(db_path).get(str(key_id)) or "")


def set_key_switch(db_path: str, key_id: int, switch_key: str,
                   effect: str | None = None) -> str:
    """设置 Key 受控开关与关闭处置；switch_key 为空表示解除绑定。"""
    sw = str(switch_key or "").strip()
    if sw and sw not in BUILTIN_SWITCHES and not CUSTOM_SWITCH_RE.fullmatch(sw):
        raise ValueError("受控开关仅支持内置开关或 input_boolean.* / switch.*")
    cur = _get_key_switches(db_path)
    if sw:
        cur[str(key_id)] = sw
    else:
        cur.pop(str(key_id), None)
    _set_json(db_path, KEY_SWITCH_KEY, cur)
    if effect is not None:
        set_key_effect(db_path, key_id, effect)
    return sw


def get_key_effect(db_path: str, key_id: int | None) -> str:
    """Key 受控开关关闭时的处置：error(403) / drop(204) / reset(断链)。"""
    if key_id is None:
        return "error"
    raw = _get_json(db_path, KEY_EFFECTS_KEY, {}) or {}
    val = raw.get(str(key_id)) if isinstance(raw, dict) else None
    return val if val in VALID_EFFECTS else "error"


def set_key_effect(db_path: str, key_id: int, effect: str) -> str:
    if effect not in VALID_EFFECTS:
        raise ValueError("关闭处置必须为 error / drop / reset")
    raw = _get_json(db_path, KEY_EFFECTS_KEY, {}) or {}
    if not isinstance(raw, dict):
        raw = {}
    raw[str(key_id)] = effect
    _set_json(db_path, KEY_EFFECTS_KEY, raw)
    return effect


def is_key_switch_on(hass: Any, db_path: str, key_id: int | None) -> tuple[bool, int]:
    """Key 受控开关是否允许访问；返回 (允许, 关闭时状态码)。"""
    sw = get_key_switch(db_path, key_id)
    if not sw:
        return True, 200
    eff = get_key_effect(db_path, key_id)
    if sw in BUILTIN_SWITCHES:
        on = switch_state(hass, sw)
        return on, builtin_effect_status(db_path, sw)
    try:
        st = hass.states.get(sw) if hass else None
    except Exception:  # noqa: BLE001
        st = None
    on = bool(st and str(st.state).lower() == "on")
    return on, effect_status(eff)
