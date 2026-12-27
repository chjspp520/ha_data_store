"""统一验证码与安全通知底座（ha_data_store）。

供「忘记密码重置」「新 IP 登录 2FA」「敏感操作 2FA」共用：
- 6 位数字验证码，5 分钟有效，只存 SHA-256 哈希，一次性，错 3 次作废；
- purpose 隔离，防止用登录验证码重置密码；
- 按 IP 限流（60 秒 1 次、10 分钟最多 3 次）防通知轰炸；
- 统一扇出推送到用户配置的全部安全通知渠道，带去重节流。

所有校验函数均为同步纯 SQLite，可在 executor 中调用；只有发送函数为 async。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from typing import Any

from ...const import DOMAIN
from . import credentials as _sec_creds
from . import settings_cache as _settings_cache

CODE_TTL = 300            # 5 分钟
CODE_MAX_FAILS = 3        # 错 3 次作废
RATE_MIN_GAP = 60         # 两次申请最小间隔（秒）
RATE_WINDOW = 600         # 限流窗口（秒）
RATE_MAX = 3              # 窗口内最多申请次数
NOTIFY_MIN_GAP = 30       # 同一用途通知最小间隔（秒）

# 可在「账户安全 → 通知参数」调整；默认即上述常量，范围防误配导致锁死
CODE_PARAM_DEFS: dict[str, tuple[str, int, int, int]] = {
    "code_ttl":       ("CODE_TTL", 300, 30, 3600),
    "code_max_fails": ("CODE_MAX_FAILS", 3, 1, 20),
    "rate_min_gap":   ("RATE_MIN_GAP", 60, 0, 3600),
    "rate_window":    ("RATE_WINDOW", 600, 60, 86400),
    "rate_max":       ("RATE_MAX", 3, 1, 50),
    "notify_min_gap": ("NOTIFY_MIN_GAP", 30, 0, 3600),
}
CODE_PARAMS_KEY = "security_code_params"


def get_code_params(db_path: str = "") -> dict:
    """读取验证码/限流/通知节流参数（未配置时回退到模块默认值）。"""
    out = {k: v[1] for k, v in CODE_PARAM_DEFS.items()}
    if not db_path:
        return out
    try:
        raw = get_setting(db_path, CODE_PARAMS_KEY, "")
        if raw:
            saved = json.loads(raw)
            if isinstance(saved, dict):
                for k, (_, default, lo, hi) in CODE_PARAM_DEFS.items():
                    try:
                        out[k] = max(lo, min(hi, int(saved.get(k, default))))
                    except (TypeError, ValueError):
                        pass
    except Exception:  # noqa: BLE001
        pass
    return out


def set_code_params(db_path: str, params: dict) -> dict:
    """保存并立即生效（清空内存限流/通知节流窗口）。"""
    cur = get_code_params(db_path)
    if isinstance(params, dict):
        for k, (_, default, lo, hi) in CODE_PARAM_DEFS.items():
            if k in params:
                try:
                    cur[k] = max(lo, min(hi, int(params[k])))
                except (TypeError, ValueError):
                    pass
    set_setting(db_path, CODE_PARAMS_KEY, json.dumps(cur))
    _RATE.clear()
    _LAST_NOTIFY.clear()
    return cur

_STATE_PREFIX = "recovery_code_state:"
_STATE_KEY = "recovery_code_state"  # 兼容清理历史单槽
_CODE_SECRET_KEY = "auth_code_hmac_secret"
_RATE: dict[tuple[str, str], list[float]] = {}  # (ip, purpose) -> 申请时间戳
_LAST_NOTIFY: dict[str, float] = {}

# 进程内存字典上限与回收周期（防长期运行/伪装 IP 攻击下无界增长）
_MAX_RATE_KEYS = 4096
_MAX_NOTIFY_KEYS = 2048
_MAX_LOGIN_KEYS = 4096
_LAST_PRUNE = 0.0


def _prune_memory(now: float | None = None, db_path: str = "") -> None:
    """按窗口清理过期的限流/通知/登录计数，并限制字典规模。"""
    global _LAST_PRUNE
    now = now if now is not None else time.time()
    if now - _LAST_PRUNE < 60:
        return
    p = get_code_params(db_path)
    if db_path:
        _LAST_PRUNE = now
        rate_window, notify_min_gap = p["rate_window"], p["notify_min_gap"]
    else:
        # 无 db_path 的调用（如登录锁检查）不刷新修剪时钟，且按最大窗口保守清理，
        # 避免用默认 600s/30s 提前清掉管理员配置的自定义长窗口记录
        rate_window, notify_min_gap = CODE_PARAM_DEFS["rate_window"][3], CODE_PARAM_DEFS["notify_min_gap"][3]
    for k, hits in list(_RATE.items()):
        fresh = [t for t in hits if now - t < rate_window]
        if fresh:
            _RATE[k] = fresh
        else:
            _RATE.pop(k, None)
    if len(_RATE) > _MAX_RATE_KEYS:
        for k in sorted(_RATE, key=lambda x: _RATE[x][-1])[:len(_RATE) - _MAX_RATE_KEYS]:
            _RATE.pop(k, None)
    for k, ts in list(_LAST_NOTIFY.items()):
        if now - ts >= notify_min_gap:
            _LAST_NOTIFY.pop(k, None)
    if len(_LAST_NOTIFY) > _MAX_NOTIFY_KEYS:
        for k in sorted(_LAST_NOTIFY, key=_LAST_NOTIFY.get)[:len(_LAST_NOTIFY) - _MAX_NOTIFY_KEYS]:
            _LAST_NOTIFY.pop(k, None)
    for k, ts in list(LOGIN_LOCK.items()):
        if ts <= now:
            LOGIN_LOCK.pop(k, None)
            LOGIN_LOCK_TOTAL.pop(k, None)
    if len(LOGIN_LOCK) > _MAX_LOGIN_KEYS:
        for k in sorted(LOGIN_LOCK, key=LOGIN_LOCK.get)[:len(LOGIN_LOCK) - _MAX_LOGIN_KEYS]:
            LOGIN_LOCK.pop(k, None)
            LOGIN_LOCK_TOTAL.pop(k, None)
            LOGIN_FAILS.pop(k, None)
            LOGIN_STAGE.pop(k, None)
    if len(LOGIN_FAILS) > _MAX_LOGIN_KEYS:
        for k in list(LOGIN_FAILS)[:len(LOGIN_FAILS) - _MAX_LOGIN_KEYS]:
            if k not in LOGIN_LOCK:
                LOGIN_FAILS.pop(k, None)
                LOGIN_STAGE.pop(k, None)
    _sec_creds.prune_sec_unlocks(now)


def _code_secret(db_path: str) -> str:
    """获取/初始化服务端验证码 HMAC 密钥（持久化，不随重启变化）。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute(
            "INSERT OR IGNORE INTO api_settings (skey, svalue) VALUES (?, ?)",
            (_CODE_SECRET_KEY, secrets.token_hex(32)),
        )
        conn.commit()
        row = conn.execute(
            "SELECT svalue FROM api_settings WHERE skey=?", (_CODE_SECRET_KEY,)
        ).fetchone()
        return str(row[0] or "") if row else ""
    finally:
        conn.close()


def _hash_code(code: str, *, purpose: str = "", ip: str = "",
               pending_id: str = "", expires: int = 0, secret: str = "") -> str:
    """带服务端密钥与会话上下文的 HMAC-SHA256，防止哈希被读库后离线爆破/跨会话重放。"""
    msg = f"{code}|{purpose}|{ip}|{pending_id}|{expires}".encode("utf-8")
    return "hmac-sha256:" + hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _ip_key(ip: str) -> str:
    return str(ip or "").strip() or "unknown"


def _code_key(purpose: str, ip: str, pending_id: str = "") -> str:
    tag = hashlib.sha256(f"{_ip_key(ip)}|{pending_id}".encode("utf-8")).hexdigest()[:16]
    return f"{_STATE_PREFIX}{purpose}:{tag}"


def _prune_expired_codes(conn: sqlite3.Connection) -> None:
    for skey, svalue in conn.execute(
        "SELECT skey, svalue FROM api_settings WHERE skey LIKE ?", (_STATE_PREFIX + "%",)
    ).fetchall():
        try:
            if int(time.time()) > int(json.loads(svalue).get("expires", 0)):
                conn.execute("DELETE FROM api_settings WHERE skey=?", (skey,))
        except Exception:  # noqa: BLE001
            conn.execute("DELETE FROM api_settings WHERE skey=?", (skey,))


def rate_ok(ip: str, purpose: str = "", *, min_gap: int | None = None,
            window: int | None = None, max_count: int | None = None,
            db_path: str = "") -> tuple[bool, str]:
    """按 (IP, 用途) 限流：登录 2FA / 忘记密码 / 敏感操作互不串扰。"""
    p = get_code_params(db_path)
    min_gap = p["rate_min_gap"] if min_gap is None else min_gap
    window = p["rate_window"] if window is None else window
    max_count = p["rate_max"] if max_count is None else max_count
    _prune_memory(db_path=db_path)
    now = time.time()
    key = (ip, purpose)
    hits = [t for t in _RATE.get(key, []) if now - t < window]
    _RATE[key] = hits
    if hits and now - hits[-1] < min_gap:
        return False, f"请求过于频繁，请 {min_gap} 秒后再试"
    if len(hits) >= max_count:
        return False, f"{window // 60} 分钟内申请次数已达上限，请稍后再试"
    hits.append(now)
    return True, ""


def reset_rate(ip: str, purpose: str = "") -> None:
    _RATE.pop((ip, purpose), None)


def create_code(db_path: str, ip: str, purpose: str, pending_id: str = "") -> str:
    """生成 6 位验证码并写入 api_settings（只存带密钥的 HMAC，按会话分槽）。"""
    code = str(secrets.randbelow(1000000)).zfill(6)
    expires = int(time.time()) + get_code_params(db_path)["code_ttl"]
    secret = _code_secret(db_path)
    ip = _ip_key(ip)
    state = json.dumps({
        "hash": _hash_code(code, purpose=purpose, ip=ip, pending_id=pending_id,
                           expires=expires, secret=secret),
        "expires": expires,
        "fails": 0,
        "ip": ip,
        "purpose": purpose,
        "pending_id": pending_id,
    })
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _prune_expired_codes(conn)
        conn.execute(
            "INSERT INTO api_settings (skey, svalue) VALUES (?, ?) "
            "ON CONFLICT(skey) DO UPDATE SET svalue=excluded.svalue",
            (_code_key(purpose, ip, pending_id), state),
        )
        conn.commit()
    finally:
        conn.close()
    return code


def verify_code(db_path: str, code: str, purpose: str | None = None,
                expect_ip: str | None = None, expect_pending: str | None = None) -> tuple[bool, str]:
    """校验并原子消费验证码；无 purpose/expect_ip 一律拒绝。"""
    max_fails = get_code_params(db_path)["code_max_fails"]
    if not purpose or not expect_ip:
        return False, "验证码校验缺少用途或来源信息"
    key = _code_key(purpose, expect_ip, expect_pending or "")
    secret = _code_secret(db_path)  # 必须在 BEGIN IMMEDIATE 之前，避免同一进程二次连接自锁
    conn = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT svalue FROM api_settings WHERE skey=?", (key,)
        ).fetchone()
        if not row or not row[0]:
            conn.execute("ROLLBACK")
            return False, "请先获取验证码"
        try:
            st = json.loads(row[0])
        except Exception:
            conn.execute("DELETE FROM api_settings WHERE skey=?", (key,))
            conn.commit()
            return False, "请先获取验证码"
        if int(time.time()) > int(st.get("expires", 0)):
            conn.execute("DELETE FROM api_settings WHERE skey=?", (key,))
            conn.commit()
            return False, "验证码已过期，请重新获取"
        if int(st.get("fails", 0)) >= max_fails:
            conn.execute("DELETE FROM api_settings WHERE skey=?", (key,))
            conn.commit()
            return False, "错误次数过多，请重新获取验证码"
        if st.get("purpose") != purpose or st.get("ip") != _ip_key(expect_ip):
            conn.execute("ROLLBACK")
            return False, "验证码与当前会话不匹配，请重新获取"
        if st.get("pending_id") and not hmac.compare_digest(
                str(st.get("pending_id")), str(expect_pending or "")):
            conn.execute("ROLLBACK")
            return False, "验证码与当前登录会话不匹配，请重新获取"
        expected = _hash_code(code, purpose=purpose, ip=_ip_key(expect_ip),
                              pending_id=str(st.get("pending_id") or ""),
                              expires=int(st.get("expires", 0)), secret=secret)
        if not hmac.compare_digest(expected, str(st.get("hash") or "")):
            st["fails"] = int(st.get("fails", 0)) + 1
            conn.execute(
                "UPDATE api_settings SET svalue=? WHERE skey=?",
                (json.dumps(st), key),
            )
            if st["fails"] >= max_fails:
                conn.execute("DELETE FROM api_settings WHERE skey=?", (key,))
            conn.commit()
            return (False, "验证码错误次数过多，请重新获取") if st["fails"] >= max_fails else (False, "验证码错误")
        cur = conn.execute("DELETE FROM api_settings WHERE skey=?", (key,))
        conn.commit()
        return (True, "") if cur.rowcount > 0 else (False, "验证码已使用")
    except sqlite3.Error:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        return False, "验证码校验失败"
    finally:
        conn.close()


def clear_code(db_path: str, purpose: str = "", ip: str = "",
               pending_id: str = "") -> None:
    """清空指定会话验证码；不传参数则清空全部验证码槽位。"""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        if purpose and ip:
            conn.execute("DELETE FROM api_settings WHERE skey=?",
                         (_code_key(purpose, ip, pending_id),))
        else:
            conn.execute("DELETE FROM api_settings WHERE skey LIKE ?", (_STATE_PREFIX + "%",))
            conn.execute("DELETE FROM api_settings WHERE skey=?", (_STATE_KEY,))
        conn.commit()
    finally:
        conn.close()


def get_setting(db_path: str, key: str, default: str = "") -> str:
    """读取一条设置（经进程内快照缓存；记录缺失 / 库不可用返回 default）。"""
    value = _settings_cache.get_value(db_path, key)
    return value if value else default


def set_setting(db_path: str, key: str, value: Any) -> None:
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute(
            "INSERT INTO api_settings (skey, svalue) VALUES (?, ?) "
            "ON CONFLICT(skey) DO UPDATE SET svalue=excluded.svalue",
            (key, str(value)),
        )
        conn.commit()
    finally:
        conn.close()
    _settings_cache.invalidate(db_path)


# 通知类型定义（与 services.yaml 的 level/category 选项、通知中心 NC_LEVELS 对齐）
NOTIFY_LEVELS = ("info", "success", "warning", "error", "message", "action")
NOTIFY_CATEGORIES = ("HDS安防", "系统", "通知")
DEFAULT_NOTIFY_CATEGORY = "HDS安防"

# 安全通知类型 → (level, category)：所有调用点按类型取，避免手写字符串漂移
SECURITY_NOTIFY_TYPES: dict[str, tuple[str, str]] = {
    "login_2fa_code":         ("info", "HDS安防"),
    "sensitive_op_code":      ("info", "HDS安防"),
    "reset_password_code":    ("info", "HDS安防"),
    "channel_test":           ("success", "HDS安防"),
    "login_failed":           ("warning", "HDS安防"),
    "new_api_key":            ("warning", "HDS安防"),
    "api_key_deleted":        ("warning", "HDS安防"),
    "admin_password_changed": ("warning", "HDS安防"),
    "security_lockdown":      ("error", "HDS安防"),
}

NOTIFY_CHANNELS_KEY = "security_notify_channels"
# 旧单渠道配置键：仅在首次读取时迁移到 NOTIFY_CHANNELS_KEY
_LEGACY_CHANNEL_TYPE_KEY = "security_notify_channel_type"
_LEGACY_CHANNEL_TARGET_KEY = "security_notify_channel_target"
_LEGACY_CHANNEL_DEVICE_KEY = "security_notify_channel_device"
_LEGACY_RECOVERY_TARGET_KEY = "recovery_notify_target"
_CONTENT_KEYS = ("message", "body", "text", "content")
_DEVICE_KEYS = (
    "targets", "target", "devices", "device", "device_id", "device_ids",
    "entity_id", "entity_ids", "notify_service", "recipient", "recipients",
    "to", "user", "user_id",
)
_LIST_DEVICE_KEYS = {"targets", "devices", "device_ids", "entity_ids", "recipients"}
# 禁止把安全验证码/告警投递到非通知类服务（会被朗读、执行或改变设备状态）
_BLOCKED_NOTIFY_DOMAINS = frozenset({
    "tts", "conversation", "homeassistant", "automation", "script", "light",
    "switch", "cover", "climate", "lock", "media_player", "camera", "button",
    "input_boolean", "input_number", "input_select", "input_datetime", "input_button",
    "number", "select", "event", "recorder", "logbook", "system_log", "config",
    "person", "device_tracker", "zone", "http", "websocket_api", "api", "hassio",
    "backup", "update", "scene", "timer", "counter", "utility_meter", "sql",
    "shell_command", "python_script", "mqtt", "rest", "webhook", "file",
    "template", "command_line", "ifttt", "pushover", "apprise",
})


def _service_domain_allowed(svc: str) -> bool:
    """service 渠道 domain 安全检查（保存、迁移、发送三处统一调用）。"""
    return "." in svc and svc.split(".", 1)[0].lower() not in _BLOCKED_NOTIFY_DOMAINS


def _normalize_channel(item: Any) -> dict | None:
    if not isinstance(item, dict):
        return None
    ct = str(item.get("type") or "").strip()
    tgt = str(item.get("target") or "").strip()
    dev = str(item.get("device") or "").strip()
    if ct not in ("builtin", "entity", "service") or not tgt:
        return None
    if ct == "service":
        if not _service_domain_allowed(tgt):
            return None
        return {"type": ct, "target": tgt, "device": dev}
    return {"type": ct, "target": tgt}


def get_notify_channels(db_path: str) -> list[dict]:
    """读取安全通知渠道列表；首次读取自动迁移旧单渠道配置。"""
    raw = get_setting(db_path, NOTIFY_CHANNELS_KEY, None)
    if raw is not None:
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return [c for c in (_normalize_channel(x) for x in data) if c]
        except Exception:  # noqa: BLE001
            pass
        return []
    legacy: list[dict] = []
    ct = get_setting(db_path, _LEGACY_CHANNEL_TYPE_KEY, "builtin") or "builtin"
    tgt = get_setting(db_path, _LEGACY_CHANNEL_TARGET_KEY)
    dev = get_setting(db_path, _LEGACY_CHANNEL_DEVICE_KEY)
    rec = get_setting(db_path, _LEGACY_RECOVERY_TARGET_KEY)
    if ct in ("entity", "service") and tgt:
        legacy.append({"type": ct, "target": tgt, "device": dev})
    if rec:
        legacy.append({"type": "builtin", "target": rec})
    elif ct == "builtin" and tgt:
        legacy.append({"type": "builtin", "target": tgt})
    out = [c for c in (_normalize_channel(x) for x in legacy) if c]
    set_notify_channels(db_path, out)
    return out


def set_notify_channels(db_path: str, channels: list[dict]) -> None:
    clean = [c for c in (_normalize_channel(x) for x in channels) if c]
    set_setting(db_path, NOTIFY_CHANNELS_KEY, json.dumps(clean, ensure_ascii=False))


def has_notify_channels(db_path: str) -> bool:
    return bool(get_notify_channels(db_path))


def upsert_notify_channel(db_path: str, ch: dict) -> list[dict]:
    """兼容单渠道入口：按 (type,target,device) 去重追加或更新，不覆盖其它渠道。"""
    clean = _normalize_channel(ch)
    if not clean:
        return get_notify_channels(db_path)
    channels = get_notify_channels(db_path)
    for i, existing in enumerate(channels):
        if (existing.get("type"), existing.get("target"), existing.get("device", "")) == (
                clean.get("type"), clean.get("target"), clean.get("device", "")):
            channels[i] = clean
            break
    else:
        channels.append(clean)
    set_notify_channels(db_path, channels)
    return channels


def remove_builtin_channels(db_path: str, target: str = "") -> list[dict]:
    """解绑内置渠道：仅移除指定（或全部）内置渠道，保留实体/其他渠道。"""
    channels = [c for c in get_notify_channels(db_path)
                if not (c["type"] == "builtin" and (not target or c["target"] == target))]
    set_notify_channels(db_path, channels)
    return channels


def _ha_services_map(hass: Any) -> dict:
    """读取 HA 服务注册表（与页面候选列表同源）。"""
    try:
        getter = getattr(hass.services, "async_services", None)
        return (getter() or {}) if callable(getter) else (getattr(hass.services, "services", {}) or {})
    except Exception:  # noqa: BLE001
        return {}


def list_notify_devices(hass: Any) -> list[dict]:
    """列出全部 notify.* 收件候选：notify 实体（如 ha_harmony_pushkit 的 NotifyEntity）+ notify.* 服务。"""
    found: dict[str, str] = {}
    try:
        for st in hass.states.async_all("notify"):
            name = str((getattr(st, "attributes", None) or {}).get("friendly_name") or "")
            found[st.entity_id] = name or st.entity_id.partition(".")[2]
    except Exception:  # noqa: BLE001
        pass
    try:
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(hass)
        for entry in er.async_entries_for_domain(reg, "notify"):
            label = str(getattr(entry, "original_name", None)
                        or getattr(entry, "name", None)
                        or entry.entity_id.partition(".")[2])
            found.setdefault(entry.entity_id, label)
    except Exception:  # noqa: BLE001
        pass
    for name, svc in (_ha_services_map(hass).get("notify") or {}).items():
        label = ""
        try:
            label = str(getattr(svc, "name", "") or "")
        except Exception:  # noqa: BLE001
            pass
        found.setdefault(f"notify.{name}", label or name)
    return [{"service": k, "name": v} for k, v in sorted(found.items())]


def _service_schema_keys(hass: Any, domain: str, service: str) -> set[str] | None:
    """尽力内省 HA 服务 schema 的顶层参数名；无法解析返回 None。"""
    try:
        svcs = _ha_services_map(hass)
        entry = (svcs.get(domain) or {}).get(service)
        schema = getattr(entry, "schema", None) if entry else None
        if schema is None:
            return None
        def _extract(sc):
            d = getattr(sc, "schema", None)
            if isinstance(d, dict):
                return {str(getattr(k, "schema", k)) for k in d.keys()}
            for attr in ("validators", "schemas"):
                seq = getattr(sc, attr, None)
                if isinstance(seq, (list, tuple)):
                    for sub in seq:
                        got = _extract(sub)
                        if got:
                            return got
            return None
        return _extract(schema)
    except Exception:  # noqa: BLE001
        return None


def validate_notify_channel(
    hass: Any, channel_type: str, target: str, device: str = ""
) -> tuple[bool, str]:
    """保存前校验渠道目标与设备是否可用，并保证最小推送参数。"""
    device = str(device or "").strip()
    target = str(target or "").strip()
    if not target:
        return False, "请填写通知目标"
    if channel_type == "builtin":
        if not target.startswith("notify."):
            return False, "内置渠道需选择 notify.* 设备"
        dev_ok = any(d["service"] == target for d in list_notify_devices(hass))
        if not dev_ok:
            try:
                dev_ok = bool(hass.services.has_service("notify", target.split(".", 1)[1]))
            except Exception:  # noqa: BLE001
                dev_ok = False
        if not dev_ok:
            return False, f"通知设备 {target} 不存在"
        return True, ""
    if channel_type == "entity":
        if not target.startswith(("text.", "input_text.")):
            return False, "实体仅支持 text.* / input_text.*"
        st = None
        try:
            st = hass.states.get(target)
        except Exception:  # noqa: BLE001
            pass
        if st is None:
            return False, f"实体 {target} 不存在"
        return True, ""
    if channel_type == "service":
        if "." not in target:
            return False, "通知渠道格式应为 domain.service"
        domain, service = target.split(".", 1)
        if domain in _BLOCKED_NOTIFY_DOMAINS:
            return False, f"不允许使用非通知类服务 {domain}.* 作为安全通知渠道"
        svcs = _ha_services_map(hass)
        ok = service in (svcs.get(domain) or {})
        if not ok:
            try:
                ok = bool(hass.services.has_service(domain, service))
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            return False, f"渠道 {target} 不存在"
        keys = _service_schema_keys(hass, domain, service)
        if keys is not None and not (set(_CONTENT_KEYS) & keys):
            return False, f"渠道 {target} 不支持消息内容字段（message/body/text/content）"
        if device.startswith("notify."):
            dev_ok = any(d["service"] == device for d in list_notify_devices(hass))
            if not dev_ok:
                try:
                    dev_ok = bool(hass.services.has_service("notify", device.split(".", 1)[1]))
                except Exception:  # noqa: BLE001
                    dev_ok = False
            if not dev_ok:
                return False, f"通知设备 {device} 不存在"
        return True, ""
    return False, "未知通知渠道类型"


def validate_notify_channel_list(hass: Any, channels: list[dict]) -> tuple[bool, str]:
    if not channels:
        return False, "请至少配置一个通知渠道"
    for idx, ch in enumerate(channels, 1):
        ok, err = validate_notify_channel(
            hass, ch.get("type"), ch.get("target"), ch.get("device", ""))
        if not ok:
            return False, f"第 {idx} 个渠道：{err}"
    return True, ""


async def _async_send_one(
    hass: Any, cfg: dict, title: str, message: str, *,
    detail: str, level: str, category: str, redact: bool = False,
) -> str:
    """向单个渠道发送；返回空串表示成功，否则返回错误说明。"""
    ctype = cfg.get("type", "builtin")
    try:
        if ctype == "entity":
            ent = str(cfg.get("target") or "").strip()
            if not ent:
                return "尚未配置通知实体"
            body = "\n".join(x for x in (title, message, detail) if x)
            try:
                st = hass.states.get(ent)
                max_len = int((st.attributes.get("max") or 255) if st else 255)
            except Exception:  # noqa: BLE001
                max_len = 255
            await hass.services.async_call(
                ent.split(".", 1)[0], "set_value",
                {"entity_id": ent, "value": body[:max(1, max_len)]},
                blocking=False,
            )
            return ""
        if ctype == "service":
            svc = str(cfg.get("target") or "").strip()
            if not svc or "." not in svc:
                return "尚未配置通知渠道"
            if not _service_domain_allowed(svc):
                return f"{ctype} 渠道 domain 不允许"
            domain, service = svc.split(".", 1)
            # 其他渠道与 ha_data_store.send_notification 参数一致：
            # 渠道手填 domain.service，设备走该渠道下的 targets
            device = str(cfg.get("device") or "").strip()
            payload = {
                "title": title, "message": message, "detail": detail,
                "level": level, "category": category,
                "targets": [device] if device else [],
                "target": device, "device": device,
            }
            keys = _service_schema_keys(hass, domain, service)
            if keys is None:
                # 无 schema 的服务（如 ha_harmony_pushkit.send_message）：
                # 直接使用与 ha_data_store.send_notification 完全相同的参数格式
                data = {
                    "title": title, "message": message, "detail": detail,
                    "targets": [device] if device else [],
                    "level": level, "category": category,
                }
            else:
                content_key = next((k for k in _CONTENT_KEYS if k in keys), None)
                if not content_key:
                    return f"渠道 {svc} 不支持消息内容字段"
                parts = []
                if title and "title" not in keys:
                    parts.append(title)
                if message:
                    parts.append(message)
                if detail and "detail" not in keys:
                    parts.append(detail)
                data = {k: v for k, v in payload.items() if k in keys}
                data[content_key] = "\n".join(parts) if parts else message
                dev_key = next((k for k in _DEVICE_KEYS if k in keys), None)
                if device and dev_key:
                    data[dev_key] = [device] if dev_key in _LIST_DEVICE_KEYS else device
            await hass.services.async_call(domain, service, data, blocking=False)
            return ""
        tgt = str(cfg.get("target") or "").strip()
        if not tgt:
            return "尚未选择内置通知设备"
        await hass.services.async_call(
            DOMAIN, "send_notification",
            {
                "title": title, "message": message, "detail": detail,
                "targets": [tgt], "level": level, "category": category,
            },
            blocking=False,
        )
        return ""
    except Exception as exc:  # noqa: BLE001
        return f"{ctype} 渠道发送失败：{type(exc).__name__}"


async def async_send_security_notification(
    hass: Any, title: str, message: str, *,
    detail: str = "", level: str = "warning",
    category: str = DEFAULT_NOTIFY_CATEGORY,
    dedup_key: str | None = None, sensitive: bool = False,
    notify_type: str | None = None,
) -> tuple[bool, str]:
    """统一安全通知扇出：同一内容发往用户配置的全部渠道，带去重节流。

    notify_type 指定安全通知类型时，按 SECURITY_NOTIFY_TYPES 的定义自动填写
    level 与 category（与 services.yaml 类型选项一致）；sensitive=True 时实体渠道脱敏。
    """
    if notify_type:
        level, category = SECURITY_NOTIFY_TYPES.get(
            notify_type, ("info", DEFAULT_NOTIFY_CATEGORY))
    elif level not in NOTIFY_LEVELS:
        level = "info"
    db_path = hass.data.get(DOMAIN, {}).get("db_path", "")
    _prune_memory(db_path=db_path)
    now = time.time()
    if dedup_key and now - _LAST_NOTIFY.get(dedup_key, 0) < get_code_params(db_path)["notify_min_gap"]:
        return False, "通知发送过于频繁，请稍后再试"
    channels = get_notify_channels(db_path) if db_path else []
    if not channels:
        return False, "尚未配置安全通知渠道"
    errors = []
    ok_any = False
    for cfg in channels:
        err = await _async_send_one(
            hass, cfg, title, message,
            detail=detail, level=level, category=category,
        )
        if err:
            errors.append(err)
        else:
            ok_any = True
    if not ok_any:
        return False, "；".join(errors[:3]) or "通知发送失败"
    if dedup_key:
        _LAST_NOTIFY[dedup_key] = now
    return True, ""


async def async_test_notify_channels(hass: Any) -> list[dict]:
    """逐条测试全部已配置渠道，返回每条成功/失败明细。"""
    db_path = hass.data.get(DOMAIN, {}).get("db_path", "")
    channels = get_notify_channels(db_path) if db_path else []
    level, category = SECURITY_NOTIFY_TYPES["channel_test"]
    out = []
    for cfg in channels:
        err = await _async_send_one(
            hass, cfg, "🔔 安全通知渠道测试",
            "这是一条测试消息，收到说明当前安全通知渠道配置正确。",
            detail="", level=level, category=category,
        )
        # 脱敏：不回显具体 target/device，避免测试结果泄露通知目标
        out.append({"index": len(out) + 1, "type": cfg.get("type", "builtin"),
                    "ok": not err, "error": err or ""})
    return out


# --------------------------------------------------------------------------- #
#  安全开关 / 熔断状态 / 信任设备（全部持久化在 api_settings）
# --------------------------------------------------------------------------- #
TWO_FACTOR_KEY = "two_factor_enabled"
TRUSTED_DEVICES_KEY = "trusted_2fa_tokens"
TRUST_COOKIE = "hds_2fa_trust"
PENDING_COOKIE = "hds_2fa_pending"  # 2FA 发起者浏览器凭据
LOCKDOWN_KEY = "security_lockdown"
LOCKDOWN_SWITCHES = ("db_sql_enabled", "db_edit_enabled", "push_control_enabled")


def get_lockdown(db_path: str) -> dict:
    raw = get_setting(db_path, LOCKDOWN_KEY)
    if not raw:
        return {}
    try:
        st = json.loads(raw)
        return st if isinstance(st, dict) else {}
    except Exception:
        return {}


def set_lockdown(db_path: str, ip: str, fails: int,
                 prev_states: dict | None = None, reason: str = "login_fails") -> dict:
    st = {
        "active": True,
        "ip": ip,
        "fails": fails,
        "reason": reason,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "switches": list(LOCKDOWN_SWITCHES),
        "prev_states": {k: bool(v) for k, v in (prev_states or {}).items()},
    }
    set_setting(db_path, LOCKDOWN_KEY, json.dumps(st, ensure_ascii=False))
    return st


def clear_lockdown(db_path: str) -> None:
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute("DELETE FROM api_settings WHERE skey=?", (LOCKDOWN_KEY,))
        conn.commit()
    finally:
        conn.close()
    _settings_cache.invalidate(db_path)


def _hash_trust(token: str) -> str:
    return "sha256:" + hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def get_trusted_tokens(db_path: str) -> list[str]:
    """已信任设备的令牌哈希列表（不存明文）。"""
    raw = get_setting(db_path, TRUSTED_DEVICES_KEY)
    if not raw:
        return []
    try:
        arr = json.loads(raw)
        return [str(x) for x in arr if isinstance(x, str)] if isinstance(arr, list) else []
    except Exception:
        return []


def add_trusted_token(db_path: str, token: str) -> None:
    hs = get_trusted_tokens(db_path)
    h = _hash_trust(token)
    if h not in hs:
        hs.append(h)
        set_setting(db_path, TRUSTED_DEVICES_KEY, json.dumps(hs))


def has_trusted_token(db_path: str, token: str) -> bool:
    if not token:
        return False
    h = _hash_trust(token)
    return any(hmac.compare_digest(h, x) for x in get_trusted_tokens(db_path))


def clear_trusted_tokens(db_path: str) -> None:
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute("DELETE FROM api_settings WHERE skey=?", (TRUSTED_DEVICES_KEY,))
        conn.commit()
    finally:
        conn.close()
    _settings_cache.invalidate(db_path)


# --------------------------------------------------------------------------- #
#  登录失败计数与锁定（进程内；熔断解除时统一清零）
# --------------------------------------------------------------------------- #
LOGIN_FAILS: dict[str, int] = {}
LOGIN_STAGE: dict[str, int] = {}
LOGIN_LOCK: dict[str, float] = {}
LOGIN_LOCK_TOTAL: dict[str, int] = {}  # ip -> 本次锁定时长（秒）


def login_lock_left(ip: str) -> int:
    _prune_memory()
    left = LOGIN_LOCK.get(ip, 0) - time.time()
    return int(left) + 1 if left > 0 else 0


def reset_login_fails(ip: str | None = None) -> None:
    if ip is None:
        LOGIN_FAILS.clear(); LOGIN_STAGE.clear(); LOGIN_LOCK.clear(); LOGIN_LOCK_TOTAL.clear()
    else:
        LOGIN_FAILS.pop(ip, None); LOGIN_STAGE.pop(ip, None)
        LOGIN_LOCK.pop(ip, None); LOGIN_LOCK_TOTAL.pop(ip, None)


def has_pending_code(db_path: str, purpose: str, ip: str, pending_id: str = "") -> bool:
    """指定会话是否已有未消费、未过期、用途匹配的验证码（用于 2FA 页面门禁）。"""
    max_fails = get_code_params(db_path)["code_max_fails"]
    if purpose == "login_2fa" and not pending_id:
        return False
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        row = conn.execute(
            "SELECT svalue FROM api_settings WHERE skey=?",
            (_code_key(purpose, ip, pending_id),),
        ).fetchone()
        if not row or not row[0]:
            return False
        try:
            st = json.loads(row[0])
        except Exception:
            return False
        return (st.get("purpose") == purpose
                and st.get("ip") == _ip_key(ip)
                and (not pending_id or hmac.compare_digest(
                    str(st.get("pending_id") or ""), pending_id))
                and int(time.time()) <= int(st.get("expires", 0))
                and int(st.get("fails", 0)) < max_fails)
    except sqlite3.Error:
        return False
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
#  安全设置短期解锁令牌（验证密码 + 2FA 后签发，5 分钟内可连续操作）
#  状态与校验实现统一在 security.credentials；这里保留旧函数名作兼容委托。
# --------------------------------------------------------------------------- #
SEC_UNLOCK_TTL = _sec_creds.SEC_UNLOCK_TTL


def unlock_binding(admin_cookie: str) -> str:
    """兼容委托：管理会话 cookie 绑定摘要。"""
    return _sec_creds.unlock_binding(admin_cookie)


def issue_sec_unlock(ip: str, binding: str = "",
                     actions=None, ttl: float | None = None) -> str:
    return _sec_creds.issue_sec_unlock(ip, binding, actions=actions, ttl=ttl)


def verify_sec_unlock(token: str, ip: str, binding: str = "", action: str = "") -> bool:
    return _sec_creds.verify_sec_unlock(token, ip, binding, action)


def clear_sec_unlocks() -> None:
    _sec_creds.clear_sec_unlocks()
