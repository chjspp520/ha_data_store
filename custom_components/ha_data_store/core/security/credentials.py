"""统一凭证与会话状态闸门。

职责：
- 管理口令校验的唯一异步入口（含失败阶梯/熔断/登录告警/锁定拦截）；
- 登录失败阶梯状态读写（状态复用 auth_code 中的进程内 map，单一真相源）；
- 解锁令牌（绑定 IP + 管理会话 cookie 摘要 + 可选动作集合 + TTL）。

说明：验证码生成/校验与限流仍由 auth_code 提供，后续可继续迁入本模块；
本模块不依赖 aiohttp/HA，运行时按需延迟 import 业务模块，避免循环依赖。
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from typing import Any, Iterable

_LOGGER = logging.getLogger(__name__)

SEC_UNLOCK_TTL = 300
# token -> (expires, ip, session_binding, allowed_actions | None=不限制/兼容旧行为)
_UNLOCKS: dict[str, tuple[float, str, str, frozenset[str] | None]] = {}


def _ac():
    from . import auth_code  # 延迟 import，避免与 auth_code 的兼容委托形成循环
    return auth_code


def _audit_log(msg: str, *args, level: str = "info") -> None:
    """写集成本地日志（无 logger 时静默）。"""
    try:
        from ..utils.logger import get_logger
        lg = get_logger()
        if lg is not None:
            getattr(lg, level)(msg, *args)
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
#  解锁令牌（短期强认证凭据）
# --------------------------------------------------------------------------- #
def unlock_binding(admin_cookie: str) -> str:
    """把管理会话 cookie 折叠成绑定摘要，避免解锁令牌跨会话/跨浏览器复用。"""
    text = str(admin_cookie or "")
    if not text:
        return ""
    return hashlib.sha256(("hds_sec_unlock_binding:" + text).encode("utf-8")).hexdigest()


def prune_sec_unlocks(now: float | None = None) -> None:
    now = time.time() if now is None else now
    for k, item in list(_UNLOCKS.items()):
        if item[0] <= now:
            _UNLOCKS.pop(k, None)


def issue_sec_unlock(ip: str, binding: str = "",
                     actions: Iterable[str] | None = None,
                     ttl: float | None = None) -> str:
    """签发解锁令牌。

    actions=None 表示兼容旧前端的“一次验证覆盖管理页敏感操作”（仍受 IP+会话+TTL 约束）；
    传入 actions 集合时，后续 verify 必须携带匹配的 action 才放行。
    """
    prune_sec_unlocks()
    token = secrets.token_urlsafe(24)
    action_set = None if actions is None else frozenset(
        str(a).strip() for a in actions if str(a).strip())
    expire = time.time() + (SEC_UNLOCK_TTL if ttl is None else max(1.0, float(ttl)))
    _UNLOCKS[token] = (expire, str(ip or ""), str(binding or ""), action_set)
    return token


def verify_sec_unlock(token: str, ip: str, binding: str = "", action: str = "") -> bool:
    if not token:
        return False
    item = _UNLOCKS.get(token)
    if not item:
        return False
    exp, bound_ip, bound_binding, actions = item
    if exp <= time.time() or bound_ip != str(ip or ""):
        _UNLOCKS.pop(token, None)
        return False
    if bound_binding and not hmac.compare_digest(bound_binding, str(binding or "")):
        return False
    if actions is not None:
        act = str(action or "").strip()
        if not act or act not in actions:
            return False
    return True


def clear_sec_unlocks() -> None:
    _UNLOCKS.clear()


# --------------------------------------------------------------------------- #
#  管理口令失败阶梯 / 锁定 / 熔断
# --------------------------------------------------------------------------- #
def login_lock_left(ip: str) -> int:
    return _ac().login_lock_left(str(ip or ""))


def is_password_locked(ip: str) -> bool:
    """当前 IP 是否处于口令失败锁定窗口（只检查短时锁定，不拦熔断解锁流程）。"""
    return login_lock_left(ip) > 0


async def _send_login_alert(hass: Any, db_path: str, title: str,
                            message: str, detail: str, dedup_key: str) -> tuple[bool, str]:
    ac = _ac()
    ok, err = await ac.async_send_security_notification(
        hass, title, message, detail=detail,
        dedup_key=dedup_key, notify_type="login_failed",
    )
    if not ok:
        _LOGGER.warning("[auth] 登录告警通知未发出: %s", err)
    return ok, err


async def _trigger_login_lockdown(hass: Any, db_path: str, ip: str, fails: int) -> None:
    try:
        from ...switch import async_enter_lockdown
        await async_enter_lockdown(hass, db_path, ip=ip, fails=fails, reason="login_fails")
    except Exception as exc:  # noqa: BLE001
        _LOGGER.error("[auth] 触发熔断失败: %s", exc)
    _audit_log("[auth] 登录失败触发安全熔断 ip=%s 累计失败=%d 已关闭3个高危开关",
               ip, fails, level="error")


async def record_login_fail(hass: Any, db_path: str, ip: str) -> int:
    """记录一次失败，返回需等待秒数（0=未锁）；达到最终阶段触发熔断。

    状态读写复用 auth_code 的进程内 map（http_api 中 _LOGIN_* 为其别名），
    避免出现第二份失败计数。
    """
    ac = _ac()
    ip = str(ip or "")
    stage = ac.LOGIN_STAGE.get(ip, 0)
    fails = ac.LOGIN_FAILS.get(ip, 0) + 1
    ac.LOGIN_FAILS[ip] = fails
    if stage >= 2:
        await _trigger_login_lockdown(hass, db_path, ip, fails + 3)
        ac.LOGIN_FAILS[ip] = 0
        return 0
    if fails >= 3:
        wait = 10 if stage == 0 else 60
        ac.LOGIN_LOCK[ip] = time.time() + wait
        ac.LOGIN_LOCK_TOTAL[ip] = wait
        ac.LOGIN_STAGE[ip] = stage + 1
        ac.LOGIN_FAILS[ip] = 0
        next_hint = ("再次连续失败将锁定 1 分钟" if stage == 0
                     else "再次失败将触发安全熔断，关闭前端执行SQL、数据库修改、实体网络控制")
        ok, err = await _send_login_alert(
            hass, db_path,
            "⚠️ 检测到连续登录失败",
            f"来源 {ip} 连续 3 次密码错误，已临时锁定 {wait} 秒",
            detail=f"如非本人操作请忽略。{next_hint}。",
            dedup_key=f"login_fail_stage{stage}_{ip}",
        )
        _audit_log("[auth] 登录连续失败达到阈值，锁定 %ds ip=%s 阶段=%d 通知=%s",
                   wait, ip, stage + 1, "已发送" if ok else err, level="warning")
        return wait
    return 0


async def admin_password_failure_message(hass: Any, db_path: str, ip: str) -> str:
    """失败计数 + 审计，返回统一安全错误文案。"""
    ip = str(ip or "")
    waited = await record_login_fail(hass, db_path, ip)
    _audit_log("[auth] 管理密码校验失败 ip=%s 等待=%ds", ip, waited, level="warning")
    return "管理密码错误" + (f"，请 {waited} 秒后再试" if waited else "")


def _verify_password_sync(db_path: str, password: Any) -> bool:
    from ..api_base import verify_admin_password
    return verify_admin_password(db_path, str(password or ""))


async def verify_admin_or_fail(hass: Any, db_path: str, password: Any, ip: str,
                               *, check_lock: bool = True) -> tuple[bool, str]:
    """管理口令校验唯一入口：返回 (是否通过, 失败安全文案)。

    - 校验前检查短时锁定窗口（3 次失败后的 10s/60s 锁）；命中锁定直接拒绝且不再计数；
    - 失败走统一阶梯（计数 / 通知 / 熔断）；
    - 成功清理当前 IP 的失败计数，避免正确口令后仍残留“即将熔断”的脏状态；
    - 校验放在线程池执行，避免 PBKDF2 + SQLite 阻塞事件循环。
    """
    ip = str(ip or "")
    if check_lock:
        left = login_lock_left(ip)
        if left > 0:
            return False, f"登录尝试过于频繁，请 {left} 秒后再试"
    try:
        ok = await hass.async_add_executor_job(_verify_password_sync, db_path, password)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.exception("[auth] 管理密码校验异常: %s", exc)
        ok = False
    if ok:
        try:
            _ac().reset_login_fails(ip)
        except Exception:  # noqa: BLE001
            pass
        return True, ""
    return False, await admin_password_failure_message(hass, db_path, ip)


def verify_admin_password_plain(db_path: str, password: Any) -> bool:
    """仅供特殊认证流程（DBViewerLoginView）在 executor 中调用的原始校验。"""
    return _verify_password_sync(db_path, password)


# db_path -> (库内口令哈希, 是否默认口令)
_DEFAULT_PW_CACHE: dict[str, tuple[str, bool]] = {}


def admin_password_is_default(db_path: str) -> bool:
    """管理口令是否仍是默认 admin（启动告警、登录页提示、首次强制改密用；不经过失败阶梯）。

    结果只取决于库内存储的口令哈希，因此按哈希缓存：改密后哈希变化自动重算，
    其余调用不再重复执行 PBKDF2（单次约 100ms）。首次计算请在 executor 中调用。
    """
    from ..api_base import _admin_password, verify_password
    stored = _admin_password(db_path)
    hit = _DEFAULT_PW_CACHE.get(db_path)
    if hit is not None and hit[0] == stored:
        return hit[1]
    result = verify_password("admin", stored)
    _DEFAULT_PW_CACHE[db_path] = (stored, result)
    return result
