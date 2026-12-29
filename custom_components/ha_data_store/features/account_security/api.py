"""账户安全页 HTTP 视图：登录/登出/2FA/密码修改与重置/安全设置/通知渠道。

通用组件保留在 core/security（credentials/auth_code/permissions/http_auth）与 core/api_base。
"""
from __future__ import annotations

import logging
import secrets
import sqlite3
from urllib.parse import quote

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DOMAIN, TABLE_API_KEYS, TABLE_API_SETTINGS
from ...core.api_base import (
    _BaseDBView,
    _safe_error,
    _check_origin,
    _check_remote_allowed,
    _get_client_ip,
    _make_admin_token,
    admin_password_is_default,
    hash_password,
    logout_admin_session,
    revoke_admin_sessions,
)
from ...core.security import auth_code as _ac
from ...core.security import credentials as _sec_creds
from ...core.security import permissions as _pm
from ...core.security.http_auth import (
    _admin_auth_error,
    _audit_log,
    _cookie_secure,
    _login_lock_left,
    _make_auth_token,
    _record_login_fail,
    _unlock_binding,
)

_LOGGER = logging.getLogger(__name__)

_LOGIN_FAILS = _ac.LOGIN_FAILS
_LOGIN_STAGE = _ac.LOGIN_STAGE
_LOGIN_LOCK = _ac.LOGIN_LOCK
_LOGIN_LOCK_TOTAL = _ac.LOGIN_LOCK_TOTAL


class DBViewerLoginView(_BaseDBView):
    """数据库浏览器登录验证。"""

    url = "/api/ha_data_store/db_viewer/login"

    perm_group = "db_viewer"
    name = "api:ha_data_store:db_viewer_login"
    auth_public = True

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        ip = _get_client_ip(request)
        if (resp := _check_origin(request)) is not None:
            return resp
        if (resp := _check_remote_allowed(request)) is not None:
            return resp
        # 锁定 / 熔断期间：静默丢弃登录请求，不返回任何数据、不计数、不跳转
        if _ac.get_lockdown(db_path).get("active") or _login_lock_left(ip):
            return web.Response(status=204)
        try:
            body = await request.post()
            pw = body.get("password", "")
        except Exception:
            return web.Response(text="Invalid request", status=400)
        # 校验密码（数据库只存 PBKDF2 哈希）——线程池执行，避免 PBKDF2 阻塞事件循环
        pw_ok = False
        if pw:
            try:
                pw_ok = await self._exec_in_executor(
                    hass, _sec_creds.verify_admin_password_plain, db_path, str(pw))
            except Exception:  # noqa: BLE001
                pw_ok = False
        if pw_ok:
            _LOGIN_FAILS.pop(ip, None)
            _LOGIN_STAGE.pop(ip, None)
            _LOGIN_LOCK.pop(ip, None)
            _LOGIN_LOCK_TOTAL.pop(ip, None)
            # 默认口令 admin 必须先强制修改，不发正式会话 cookie
            # （检查含一次 PBKDF2，约 100ms：放线程池，结果由 credentials 按口令哈希缓存）
            if await self._exec_in_executor(hass, admin_password_is_default, db_path):
                _audit_log("[auth] 登录成功（默认口令，需强制改密）ip=%s", ip)
                return web.Response(
                    status=302,
                    headers={"Location": "/api/ha_data_store/db_viewer?must_change=1"},
                )
            # 2FA（仅新设备）：密码正确但未受信任时先发验证码，不发正式 cookie
            if (_ac.get_setting(db_path, _ac.TWO_FACTOR_KEY, "0") == "1"
                    and not _ac.has_trusted_token(
                        db_path, request.cookies.get(_ac.TRUST_COOKIE, ""))):
                ok_rate, err_rate = _ac.rate_ok(ip, "login_2fa", db_path=db_path)
                if not ok_rate:
                    return web.Response(status=302, headers={
                        "Location": "/api/ha_data_store/db_viewer?error="
                                    + quote("登录验证码" + err_rate)})
                pending_id = secrets.token_urlsafe(24)
                code = await self._exec_in_executor(
                    hass, _ac.create_code, db_path, ip, "login_2fa", pending_id)
                ok_send, err_send = await _ac.async_send_security_notification(
                    hass,
                    "🔐 登录二次认证验证码",
                    f"验证码 {code}，5 分钟内有效，切勿告诉他人",
                    detail=f"来源 IP：{ip}。如非本人操作请忽略，密码未被泄露。",
                    notify_type="login_2fa_code",
                    dedup_key="login_2fa_" + pending_id, sensitive=True,
                )
                if not ok_send:
                    return web.Response(status=302, headers={
                        "Location": "/api/ha_data_store/db_viewer?error=" + quote(err_send)})
                _audit_log("[auth] 新设备登录需二次认证 ip=%s 验证码已发送至全部渠道", ip)
                resp = web.Response(status=302, headers={
                    "Location": "/api/ha_data_store/db_viewer?two_factor=1"})
                resp.set_cookie(_ac.PENDING_COOKIE, pending_id, max_age=300,
                                httponly=True, samesite="Strict", secure=_cookie_secure(request))
                return resp
            _audit_log("[auth] 登录成功 ip=%s", ip)
            token = _make_auth_token(db_path)
            # 会话令牌缓存：bootstrap 接口（密钥管理）用它放行；改口令时同步刷新
            hass.data.setdefault(DOMAIN, {})["admin_token"] = _make_admin_token(db_path)
            resp = web.Response(status=302, headers={"Location": "/api/ha_data_store/db_viewer"})
            resp.set_cookie("hds_auth", token, max_age=86400, httponly=True, samesite="Strict", secure=_cookie_secure(request))
            resp.del_cookie(_ac.PENDING_COOKIE)
            return resp
        waited = await _record_login_fail(hass, db_path, ip)
        _audit_log("[auth] 登录失败（密码错误）ip=%s 连续失败=%d 等待=%ds",
                   ip, _LOGIN_FAILS.get(ip, 0), waited, level="warning")
        if _ac.get_lockdown(db_path).get("active"):
            err = "登录已触发安全熔断"
        elif waited:
            err = f"密码错误，请{waited}秒后再试"
        else:
            err = "密码错误"
        return web.Response(
            status=302,
            headers={"Location": "/api/ha_data_store/db_viewer?error=" + quote(err)},
        )


class AdminVerify2FALoginView(_BaseDBView):
    """POST /api/ha_data_store/admin/verify_2fa_login — 新 IP 登录二次认证。"""

    url = "/api/ha_data_store/admin/verify_2fa_login"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:admin_verify_2fa_login"
    auth_public = True

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        ip = _get_client_ip(request)
        if (resp := _check_origin(request)) is not None:
            return resp
        if (resp := _check_remote_allowed(request)) is not None:
            return resp
        if _ac.get_lockdown(db_path).get("active") or _login_lock_left(ip):
            return web.Response(status=204)
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        code = str((body or {}).get("code") or "").strip()
        if len(code) != 6 or not code.isdigit():
            return self.json({"success": False, "error": "验证码格式错误"}, status_code=400)
        pending = request.cookies.get(_ac.PENDING_COOKIE, "")
        ok, err = await self._exec_in_executor(
            hass, _ac.verify_code, db_path, code, "login_2fa", ip, pending)
        if not ok:
            _audit_log("[auth] 二次认证失败 ip=%s 原因=%s", ip, err, level="warning")
            return self.json({"success": False, "error": err}, status_code=403)
        trust = secrets.token_urlsafe(32)
        await self._exec_in_executor(hass, _ac.add_trusted_token, db_path, trust)
        _audit_log("[auth] 二次认证通过，已绑定信任设备 ip=%s", ip)
        token = _make_auth_token(db_path)
        hass.data.setdefault(DOMAIN, {})["admin_token"] = _make_admin_token(db_path)
        resp = self.json({"success": True})
        resp.set_cookie("hds_auth", token, max_age=86400, httponly=True, samesite="Strict", secure=_cookie_secure(request))
        resp.set_cookie(_ac.TRUST_COOKIE, trust, max_age=30 * 86400,
                        httponly=True, samesite="Strict", secure=_cookie_secure(request))
        resp.del_cookie(_ac.PENDING_COOKIE)
        return resp


class AdminForcePasswordView(_BaseDBView):
    """POST /api/ha_data_store/admin/force_password — 仅默认口令状态下允许首次改密。

    凭旧口令（admin）证明身份，成功后发放正式 hds_auth cookie；一旦口令不再
    是默认值，本接口立即关闭，避免留下任何匿名改密入口。
    """

    url = "/api/ha_data_store/admin/force_password"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:admin_force_password"
    auth_public = True

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        ip = _get_client_ip(request)
        if (resp := _check_origin(request)) is not None:
            return resp
        if (resp := _check_remote_allowed(request)) is not None:
            return resp
        # 默认口令首次改密必须来自 HA 同网段/可信 CIDR（即使打开了「允许远程访问」）
        if not _pm.is_trusted_ip(ip, _pm.get_trusted_cidrs(db_path)):
            _audit_log("[auth] 拒绝非可信网段的默认口令改密请求 ip=%s", ip, level="warning")
            return self.json({"success": False, "error": "默认口令仅允许在 HA 同网段/可信网段修改"},
                             status_code=403)
        if _ac.get_lockdown(db_path).get("active"):
            return web.Response(status=204)
        if not await self._exec_in_executor(hass, admin_password_is_default, db_path):
            return self.json({"success": False, "error": "无需强制改密"}, status_code=403)
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体必须是 JSON 对象"}, status_code=400)
        old_pw = str(body.get("old_password") or "")
        new_pw = str(body.get("new_password") or "")
        if len(new_pw) < 6 or new_pw == "admin":
            return self.json({"success": False, "error": "新密码至少 6 位且不能为 admin"}, status_code=400)
        _pw_err = await _admin_auth_error(hass, db_path, old_pw, ip)
        if _pw_err:
            return self.json({"success": False, "error": _pw_err}, status_code=403)

        def _update():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"UPDATE {TABLE_API_SETTINGS} SET svalue=? WHERE skey='admin_password'",
                    (hash_password(new_pw),),
                )
                conn.execute(f"DELETE FROM {TABLE_API_KEYS} WHERE name = '__db_viewer__'")
                conn.execute(f"DELETE FROM {TABLE_API_SETTINGS} WHERE skey='trusted_2fa_tokens'")
                conn.commit()
            finally:
                conn.close()

        await self._exec_in_executor(hass, _update)
        await self._exec_in_executor(hass, revoke_admin_sessions, db_path)
        _audit_log("[auth] 首次强制修改默认口令成功 ip=%s", _get_client_ip(request))
        await self._exec_in_executor(hass, _ac.clear_sec_unlocks)
        token = _make_auth_token(db_path)
        hass.data.setdefault(DOMAIN, {})["admin_token"] = _make_admin_token(db_path)
        resp = self.json({"success": True, "next": "/api/ha_data_store/db_viewer"})
        resp.set_cookie("hds_auth", token, max_age=86400, httponly=True, samesite="Strict", secure=_cookie_secure(request))
        return resp


class AdminLogoutView(_BaseDBView):
    """POST /api/ha_data_store/admin/logout — 注销当前管理会话并清除 cookie。"""

    url = "/api/ha_data_store/admin/logout"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:admin_logout"
    auth_allow_admin = True

    async def post(self, request: web.Request) -> web.Response:
        if (resp := _check_remote_allowed(request)) is not None:
            return resp
        token = request.cookies.get("hds_auth", "")
        await self._exec_in_executor(request.app["hass"], logout_admin_session, self._db_path, token)
        await self._exec_in_executor(request.app["hass"], _ac.clear_sec_unlocks)
        _audit_log("[auth] 管理会话已注销 ip=%s", _get_client_ip(request))
        resp = self.json({"success": True})
        resp.del_cookie("hds_auth")
        resp.del_cookie(_ac.TRUST_COOKIE)
        resp.del_cookie(_ac.PENDING_COOKIE)
        return resp


class AdminSecurityView(_BaseDBView):
    """GET|POST /api/ha_data_store/admin/security — 2FA / 信任 IP / 熔断通知目标 / 熔断恢复。"""

    url = "/api/ha_data_store/admin/security"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:admin_security"
    auth_allow_admin = True

    def _targets(self, hass: HomeAssistant) -> list[dict]:
        try:
            mgr = hass.data.get(DOMAIN, {}).get("notification_manager")
            if mgr is not None and hasattr(mgr, "targets"):
                return [{"service": t["service"], "name": t.get("name") or t["service"]}
                        for t in mgr.targets()]
        except Exception:  # noqa: BLE001
            pass
        return []

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = str(request.query.get("check_channel") or "").strip()
        if check:
            # 手填渠道实时校验：需管理会话，禁非通知类域，限流防服务枚举
            if not self._check_admin_session(request):
                return self.json({"success": False, "error": "需要管理会话"}, status_code=403)
            ok_rate, err_rate = _ac.rate_ok(_get_client_ip(request), "check_channel",
                                            min_gap=0, window=60, max_count=40)
            if not ok_rate:
                return self.json({"success": False, "error": err_rate}, status_code=429)
            if "." not in check:
                return self.json({"success": True, "exists": False, "channel": check})
            domain, service = check.split(".", 1)
            if domain in _ac._BLOCKED_NOTIFY_DOMAINS:
                return self.json({"success": True, "exists": False, "channel": check})
            try:
                exists = bool(hass.services.has_service(domain, service))
            except Exception:  # noqa: BLE001
                exists = False
            return self.json({"success": True, "exists": exists, "channel": check})
        # 完整渠道明细/设备清单仅向已登录管理会话开放；仅持 API Key 时回脱敏摘要
        full = self._check_admin_session(request)
        def _load():
            from ...core.api_base import (
                ALLOWED_FS_ROOTS, get_custom_fs_roots, get_notification_asset_dirs,
            )
            from ..notifications.manager import get_retention_days
            return {
                "two_factor_enabled": _ac.get_setting(self._db_path, _ac.TWO_FACTOR_KEY, "0") == "1",
                "trusted_devices": len(_ac.get_trusted_tokens(self._db_path)),
                "lockdown": _ac.get_lockdown(self._db_path),
                "notify_channels": _ac.get_notify_channels(self._db_path),
                "code_params": _ac.get_code_params(self._db_path),
                "builtin_fs_roots": list(ALLOWED_FS_ROOTS),
                "allowed_fs_roots": get_custom_fs_roots(self._db_path),
                "notification_asset_dirs": get_notification_asset_dirs(self._db_path),
                "notification_retention_days": get_retention_days(self._db_path),
            }
        data = await self._exec_in_executor(hass, _load)
        if _ac.get_lockdown(self._db_path).get("active"):
            # 熔断期仅回解锁所需的最小状态，不泄露渠道明细/参数/设备清单
            data = {"two_factor_enabled": data["two_factor_enabled"],
                    "lockdown": data["lockdown"],
                    "notify_channel_count": len(data["notify_channels"]),
                    "lockdown_active": True}
        elif full:
            data["targets"] = self._targets(hass)
            data["notify_devices"] = _ac.list_notify_devices(hass)
        else:
            # 非管理会话（仅持 API Key）只回最小摘要，不暴露熔断 IP/快照与内部参数
            data = {"notify_channel_count": len(data["notify_channels"]),
                    "lockdown_active": bool(data["lockdown"] and data["lockdown"].get("active"))}
        return self.json({"success": True, **data})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体必须是 JSON 对象"}, status_code=400)
        action = str(body.get("action") or "").strip()
        ip = _get_client_ip(request)
        pw = str(body.get("admin_password") or "")
        unlock_token = str(body.get("unlock_token") or "")
        two_fa = _ac.get_setting(self._db_path, _ac.TWO_FACTOR_KEY, "0") == "1"
        lockdown = _ac.get_lockdown(self._db_path).get("active")

        # 熔断期间只受理「强认证解锁」与「为解锁获取验证码」，其余操作静默丢弃
        if lockdown and action not in ("unlock", "send_sensitive_code"):
            return web.Response(status=204)
        # 熔断期间禁止凭旧解锁令牌解熔断，必须重新输入管理密码（+2FA 验证码）
        if action == "unlock" and _ac.verify_sec_unlock(unlock_token, ip, _unlock_binding(request)):
            return self.json({"success": False, "error": "熔断期间请重新验证管理密码"}, status_code=403)

        # 发送敏感操作验证码（需管理密码；用于「验证身份」步骤）
        if action == "send_sensitive_code":
            _pw_err = await _admin_auth_error(hass, self._db_path, pw, ip)
            if _pw_err:
                return self.json({"success": False, "error": _pw_err}, status_code=403)
            ok, err = _ac.rate_ok(ip, "sensitive_op", db_path=self._db_path)
            if not ok:
                return self.json({"success": False, "error": err}, status_code=429)
            code = await self._exec_in_executor(
                hass, _ac.create_code, self._db_path, ip, "sensitive_op")
            ok, err = await _ac.async_send_security_notification(
                hass, "🔐 敏感操作验证码",
                f"验证码 {code}，5 分钟内有效，切勿告诉他人",
                detail=f"来源 IP：{ip}。如非本人操作请忽略。",
                notify_type="sensitive_op_code",
                dedup_key="sensitive_op_" + ip, sensitive=True,
            )
            if not ok:
                return self.json({"success": False, "error": err}, status_code=500)
            return self.json({"success": True, "message": "验证码已发送至已配置的通知渠道"})

        # 「验证身份」：管理密码 +（开启 2FA 时）通知验证码
        if action == "verify":
            _pw_err = await _admin_auth_error(hass, self._db_path, pw, ip)
            if _pw_err:
                return self.json({"success": False, "error": _pw_err}, status_code=403)
            if two_fa:
                ok, err = await self._exec_in_executor(
                    hass, _ac.verify_code, self._db_path, str(body.get("code") or ""), "sensitive_op", ip)
                if not ok:
                    return self.json({"success": False, "error": "验证码错误：" + err}, status_code=403)
            token = await self._exec_in_executor(
                hass, _ac.issue_sec_unlock, ip, _unlock_binding(request))
            _audit_log("[auth] 安全设置身份验证通过 ip=%s", ip)
            return self.json({"success": True, "unlock_token": token,
                              "expires": _ac.SEC_UNLOCK_TTL})

        # 身份门禁：有效解锁令牌，或管理密码 +（开启 2FA 时）一次性验证码
        if _ac.verify_sec_unlock(unlock_token, ip, _unlock_binding(request)):
            pass
        else:
            _pw_err = await _admin_auth_error(hass, self._db_path, pw, ip)
            if _pw_err:
                return self.json({"success": False, "error": _pw_err}, status_code=403)
            if two_fa and action != "unlock":
                ok, err = await self._exec_in_executor(
                    hass, _ac.verify_code, self._db_path, str(body.get("code") or ""), "sensitive_op", ip)
                if not ok:
                    return self.json({"success": False, "error": "二次认证失败：" + err}, status_code=403)

        if action == "set_code_params":
            params = body.get("params")
            if not isinstance(params, dict):
                return self.json({"success": False, "error": "params 必须是对象"}, status_code=400)
            saved = await self._exec_in_executor(
                hass, _ac.set_code_params, self._db_path, params)
            _audit_log("[auth] 验证码/限流/通知参数已更新 %s ip=%s", saved, ip)
            return self.json({"success": True, "code_params": saved})

        if action == "set_fs_roots":
            from ...core.api_base import set_custom_fs_roots
            try:
                saved = await self._exec_in_executor(
                    hass, set_custom_fs_roots, self._db_path, body.get("roots") or [])
            except ValueError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
            _audit_log("[auth] 自定义允许文件根目录已更新 roots=%s ip=%s", saved, ip)
            return self.json({"success": True, "allowed_fs_roots": saved})

        if action == "set_notification_asset_dirs":
            from ...core.api_base import set_notification_asset_dirs
            try:
                saved = await self._exec_in_executor(
                    hass, set_notification_asset_dirs, self._db_path,
                    hass.config.path(), body.get("dirs") or [])
            except ValueError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
            _audit_log("[auth] 通知附件信任目录已更新 dirs=%s ip=%s", saved, ip)
            return self.json({"success": True, "notification_asset_dirs": saved})

        if action == "set_notification_retention_days":
            from ..notifications.manager import set_retention_days
            try:
                days = await self._exec_in_executor(
                    hass, set_retention_days, self._db_path, body.get("days"))
            except ValueError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
            mgr = hass.data.get(DOMAIN, {}).get("notification_manager")
            if mgr is not None and hasattr(mgr, "refresh_cleanup_schedule"):
                try:
                    await mgr.refresh_cleanup_schedule()
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("[notification] 刷新清理定时任务失败")
            _audit_log("[auth] 通知历史保留天数已更新 days=%s ip=%s", days, ip)
            return self.json({"success": True, "notification_retention_days": days})

        if action == "set_2fa":
            on = bool(body.get("enabled"))
            _audit_log("[auth] 二次认证%s ip=%s", "开启" if on else "关闭", _get_client_ip(request))
            if on and not _ac.has_notify_channels(self._db_path):
                return self.json({"success": False, "error": "请先配置通知渠道再开启二次认证"}, status_code=400)
            await self._exec_in_executor(
                hass, _ac.set_setting, self._db_path, _ac.TWO_FACTOR_KEY, "1" if on else "0")
            # 无论开启还是关闭都必须作废旧解锁令牌，避免关闭期签发的令牌在开启后绕过 2FA
            await self._exec_in_executor(hass, _ac.clear_sec_unlocks)
            if not on:
                await self._exec_in_executor(hass, _ac.clear_trusted_tokens, self._db_path)
            return self.json({"success": True, "two_factor_enabled": on})

        if action == "clear_devices":
            _audit_log("[auth] 清除全部信任设备 ip=%s", _get_client_ip(request))
            await self._exec_in_executor(hass, _ac.clear_trusted_tokens, self._db_path)
            await self._exec_in_executor(hass, _ac.clear_sec_unlocks)
            resp = self.json({"success": True})
            resp.del_cookie(_ac.TRUST_COOKIE)
            return resp

        if action == "set_notify_channels":
            channels = body.get("channels")
            if not isinstance(channels, list):
                return self.json({"success": False, "error": "channels 必须是数组"}, status_code=400)
            ok_v, err_v = await self._exec_in_executor(
                hass, _ac.validate_notify_channel_list, hass, channels)
            if not ok_v:
                return self.json({"success": False, "error": err_v}, status_code=400)
            await self._exec_in_executor(hass, _ac.set_notify_channels, self._db_path, channels)
            saved = await self._exec_in_executor(hass, _ac.get_notify_channels, self._db_path)
            _audit_log("[auth] 安全通知渠道已保存 %d 条 types=%s ip=%s",
                       len(saved), ",".join(c["type"] for c in saved), ip)
            return self.json({"success": True, "notify_channels": saved})

        if action == "set_notify_channel":
            # 兼容首次引导页单渠道保存：写入渠道列表
            ct = str(body.get("channel_type") or "builtin").strip()
            tgt = str(body.get("target") or "").strip()
            dev = str(body.get("device") or "").strip()
            ok_v, err_v = await self._exec_in_executor(
                hass, _ac.validate_notify_channel, hass, ct, tgt, dev)
            if not ok_v:
                return self.json({"success": False, "error": err_v}, status_code=400)
            ch = {"type": ct, "target": tgt, "device": dev} if ct == "service" else {"type": ct, "target": tgt}
            await self._exec_in_executor(hass, _ac.upsert_notify_channel, self._db_path, ch)
            _audit_log("[auth] 首次配置安全通知渠道 %s target=%s ip=%s", ct, tgt or "-", ip)
            return self.json({"success": True, "channel_type": ct, "target": tgt, "device": dev})

        if action == "test_notify_channel":
            results = await _ac.async_test_notify_channels(hass)
            ok_n = sum(1 for r in results if r["ok"])
            return self.json({"success": ok_n > 0, "results": results,
                              "message": f"测试完成：{ok_n}/{len(results)} 个渠道发送成功"},
                             status_code=200 if ok_n > 0 else 500)

        if action == "unlock":
            # 必须重新完成强认证：管理密码 +（2FA 开启时）一次性验证码，不接受旧解锁令牌
            _pw_err = await _admin_auth_error(hass, self._db_path, pw, ip)
            if _pw_err:
                return self.json({"success": False, "error": _pw_err}, status_code=403)
            if two_fa:
                ok_u, err_u = await self._exec_in_executor(
                    hass, _ac.verify_code, self._db_path, str(body.get("code") or ""),
                    "sensitive_op", ip)
                if not ok_u:
                    return self.json({"success": False, "error": "二次认证失败：" + err_u}, status_code=403)
            _audit_log("[auth] 强认证解除登录安全熔断 ip=%s", ip)
            from ...switch import async_exit_lockdown
            await async_exit_lockdown(hass, self._db_path)
            await self._exec_in_executor(hass, _ac.clear_sec_unlocks)
            return self.json({"success": True})

        return self.json({"success": False, "error": "未知操作"}, status_code=400)


class AdminNotifyTargetView(_BaseDBView):
    """GET|POST /api/ha_data_store/admin/notify_target — 兼容首次引导页的单渠道写入。

    读写统一的安全通知渠道列表（security_notify_channels），不再单独维护恢复设备键。
    """

    url = "/api/ha_data_store/admin/notify_target"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:admin_notify_target"
    auth_allow_admin = True  # 首次改密后只有会话 cookie、尚未注入 API Key

    def _available_targets(self, hass: HomeAssistant) -> list[dict]:
        try:
            mgr = hass.data.get(DOMAIN, {}).get("notification_manager")
            if mgr is not None and hasattr(mgr, "targets"):
                return [{"service": t["service"], "name": t.get("name") or t["service"]}
                        for t in mgr.targets()]
        except Exception:  # noqa: BLE001
            pass
        return []

    def _current_target(self) -> str:
        for ch in _ac.get_notify_channels(self._db_path):
            if ch["type"] == "builtin":
                return ch["target"]
        return ""

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if not self._check_admin_session(request):
            return self.json({"success": False, "error": "需要管理会话"}, status_code=403)
        targets = self._available_targets(hass)
        current = await self._exec_in_executor(hass, self._current_target)
        channels = await self._exec_in_executor(hass, _ac.get_notify_channels, self._db_path)
        return self.json({"success": True, "targets": targets, "current": current,
                          "notify_channels": channels, "notify_devices": _ac.list_notify_devices(hass)})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if _ac.get_lockdown(self._db_path).get("active"):
            return web.Response(status=204)
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体必须是 JSON 对象"}, status_code=400)
        # 绑定/更换恢复设备属敏感操作：短期解锁令牌，或管理密码 +（开启 2FA 时）一次性验证码
        pw = str(body.get("admin_password") or "")
        unlock_token = str(body.get("unlock_token") or "")
        ip = _get_client_ip(request)
        if not _ac.verify_sec_unlock(unlock_token, ip, _unlock_binding(request)):
            _pw_err = await _admin_auth_error(hass, self._db_path, pw, ip)
            if _pw_err:
                return self.json({"success": False, "error": _pw_err}, status_code=403)
            if _ac.get_setting(self._db_path, _ac.TWO_FACTOR_KEY, "0") == "1":
                _ok2, _err2 = await self._exec_in_executor(
                    hass, _ac.verify_code, self._db_path, str(body.get("code") or ""), "sensitive_op", ip)
                if not _ok2:
                    return self.json({"success": False, "error": "二次认证失败：" + _err2}, status_code=403)
        target = str(body.get("target") or "").strip()
        if target:
            allowed = {d["service"] for d in _ac.list_notify_devices(hass)}
            if target not in allowed:
                return self.json({"success": False, "error": "通知设备不在可用列表中"}, status_code=400)
        if target:
            await self._exec_in_executor(hass, _ac.upsert_notify_channel, self._db_path,
                                         {"type": "builtin", "target": target})
        else:
            await self._exec_in_executor(hass, _ac.remove_builtin_channels, self._db_path)
        _audit_log("[auth] 恢复通知设备%s ip=%s target=%s",
                   "绑定" if target else "解绑", _get_client_ip(request), target or "-")
        return self.json({"success": True, "target": target})


class AdminResetCodeView(_BaseDBView):
    """POST /api/ha_data_store/admin/reset_code — 向已绑定的恢复设备发 6 位验证码。"""

    url = "/api/ha_data_store/admin/reset_code"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:admin_reset_code"
    auth_public = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        ip = _get_client_ip(request)
        if (resp := _check_origin(request)) is not None:
            return resp
        if (resp := _check_remote_allowed(request)) is not None:
            return resp
        if _ac.get_lockdown(self._db_path).get("active"):
            return web.Response(status=204)
        ok, msg = _ac.rate_ok(ip, "reset_password", db_path=self._db_path)
        if not ok:
            return self.json({"success": False, "error": msg}, status_code=429)
        if not await self._exec_in_executor(hass, _ac.has_notify_channels, self._db_path):
            return self.json({"success": False, "error": "尚未配置安全通知渠道，无法使用验证码找回"}, status_code=400)
        code = await self._exec_in_executor(
            hass, _ac.create_code, self._db_path, ip, "reset_password")
        ok, err = await _ac.async_send_security_notification(
            hass,
            "管理密码重置验证码",
            f"验证码 {code}，{_ac.CODE_TTL // 60} 分钟内有效，切勿告诉他人",
            detail=f"来源 IP：{ip}。如非本人操作请忽略本通知，密码不会被修改。",
            notify_type="reset_password_code",
            dedup_key="reset_code_" + ip, sensitive=True,
        )
        if not ok:
            return self.json({"success": False, "error": err}, status_code=500)
        return self.json({"success": True, "message": f"验证码已发送至已配置的通知渠道，{_ac.CODE_TTL // 60} 分钟内有效"})


class AdminResetPasswordView(_BaseDBView):
    """POST /api/ha_data_store/admin/reset_password — 凭通知验证码重置管理员密码。"""

    url = "/api/ha_data_store/admin/reset_password"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:admin_reset_password"
    auth_public = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := _check_origin(request)) is not None:
            return resp
        if (resp := _check_remote_allowed(request)) is not None:
            return resp
        if _ac.get_lockdown(self._db_path).get("active"):
            return web.Response(status=204)
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体必须是 JSON 对象"}, status_code=400)
        code = str(body.get("code") or "").strip()
        new_pw = str(body.get("new_password") or "")
        if len(new_pw) < 6 or new_pw == "admin":
            return self.json({"success": False, "error": "新密码至少 6 位且不能为 admin"}, status_code=400)
        if len(code) != 6 or not code.isdigit():
            return self.json({"success": False, "error": "验证码格式错误"}, status_code=400)
        ok, err = await self._exec_in_executor(
            hass, _ac.verify_code, self._db_path, code, "reset_password",
            _get_client_ip(request))
        if not ok:
            return self.json({"success": False, "error": err}, status_code=403)

        def _update_pw():
            conn = sqlite3.connect(self._db_path, timeout=30)
            try:
                conn.execute(
                    f"UPDATE {TABLE_API_SETTINGS} SET svalue=? WHERE skey='admin_password'",
                    (hash_password(new_pw),),
                )
                conn.execute(f"DELETE FROM {TABLE_API_KEYS} WHERE name = '__db_viewer__'")
                conn.execute(f"DELETE FROM {TABLE_API_SETTINGS} WHERE skey='trusted_2fa_tokens'")
                conn.commit()
            finally:
                conn.close()

        await self._exec_in_executor(hass, _update_pw)
        await self._exec_in_executor(hass, revoke_admin_sessions, self._db_path)
        hass.data.setdefault(DOMAIN, {})["admin_token"] = _make_admin_token(self._db_path)
        _audit_log("[auth] 通过通知验证码重置管理员密码成功 ip=%s", _get_client_ip(request))
        await self._exec_in_executor(hass, _ac.clear_sec_unlocks)
        return self.json({"success": True, "message": "密码已重置，请用新密码登录"})


class AdminVerifyView(_BaseDBView):
    """POST /api/ha_data_store/admin/verify — 校验管理员密码（不改变任何状态）。

    仅用于 db_viewer 的前端二次确认（如「显示全部表」），密码仍以哈希校验。
    """

    url = "/api/ha_data_store/admin/verify"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:admin_verify"
    auth_allow_admin = True

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        ip = _get_client_ip(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        pw = str(body.get("password") or "").strip()
        if not pw:
            return self.json({"success": False, "error": "密码不能为空"}, status_code=400)
        _pw_err = await _admin_auth_error(hass, db_path, pw, ip)
        if _pw_err:
            return self.json({"success": False, "error": _pw_err}, status_code=403)
        return self.json({"success": True})
