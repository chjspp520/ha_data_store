"""HTTP 层共享安全辅助：审计日志、会话 cookie/token、失败阶梯、口令校验、解锁令牌绑定。"""
from __future__ import annotations

from aiohttp import web
from homeassistant.core import HomeAssistant

from ..api_base import issue_admin_session
from ..utils.logger import get_logger as _log_local
from . import credentials as _sec_creds

def _audit_log(msg: str, *args, level: str = "info") -> None:
    """写集成本地日志（logger.py，非阻塞）；禁止记录密码 / 验证码 / API Key 明文。"""
    try:
        lg = _log_local()
        if lg is not None:
            getattr(lg, level)(msg, *args)
    except Exception:  # noqa: BLE001
        pass


def _same_subnet(ip1: str, ip2: str) -> bool:
    """判断两个 IP 是否在同一 /24 子网。"""
    try:
        p1 = ip1.rsplit(".", 1)[0] if "." in ip1 else ""
        p2 = ip2.rsplit(".", 1)[0] if "." in ip2 else ""
        return bool(p1 and p1 == p2)
    except Exception:
        return False


def _cookie_secure(request: web.Request) -> bool:
    """HTTPS 访问才给 cookie 加 Secure，避免局域网 HTTP 下 cookie 完全失效。"""
    return (request.scheme == "https"
            or str(request.headers.get("X-Forwarded-Proto", "")).lower() == "https")


def _make_auth_token(db_path: str) -> str:
    """签发一次性随机会话 ID（cookie 值；服务端存签发时间与指纹）。"""
    return issue_admin_session(db_path)


def _login_lock_left(ip: str) -> int:
    return _sec_creds.login_lock_left(ip)


async def _record_login_fail(hass: HomeAssistant, db_path: str, ip: str) -> int:
    """兼容委托：登录失败阶梯统一由 security.credentials 维护。"""
    return await _sec_creds.record_login_fail(hass, db_path, ip)


async def _admin_pw_fail_msg(hass: HomeAssistant, db_path: str, ip: str) -> str:
    """兼容委托：管理口令失败阶梯/通知/熔断统一由 security.credentials 维护。"""
    return await _sec_creds.admin_password_failure_message(hass, db_path, ip)


async def _admin_auth_error(hass: HomeAssistant, db_path: str,
                            password, ip: str) -> str:
    """统一管理器口令校验入口：通过返回空串，失败返回可直接展示的安全文案。"""
    ok, err = await _sec_creds.verify_admin_or_fail(hass, db_path, password, ip)
    return "" if ok else (err or "管理密码错误")


def _unlock_binding(request: web.Request) -> str:
    """解锁令牌绑定到当前管理会话 cookie，防跨会话/跨浏览器复用（H6）。"""
    return _sec_creds.unlock_binding(request.cookies.get("hds_auth", ""))


def _verify_admin_password(db_path: str, pw: str) -> bool:
    """历史兼容（新代码请统一走 _admin_auth_error / security.credentials）。"""
    return _sec_creds.verify_admin_password_plain(db_path, str(pw))


def _verify_admin(db_path: str, password: str) -> bool:
    """历史兼容（新代码请统一走 _admin_auth_error / security.credentials）。"""
    return _sec_creds.verify_admin_password_plain(db_path, str(password or ""))
