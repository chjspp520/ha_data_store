"""日志查看页 HTTP 视图：日志文件列表与按日读取/删除。"""
from __future__ import annotations

import logging
import re

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView, _get_client_ip, _safe_error
from ...core.security import auth_code as _ac
from ...core.security.http_auth import _admin_auth_error
from ...core.utils.logger import get_logger as _log_local

_LOGGER = logging.getLogger(__name__)


class LogDataView(_BaseDBView):
    """日志查看数据 API：列出日志文件或读取指定日期日志内容。"""

    url = "/api/ha_data_store/logs/data"
    perm_group = "db_viewer"
    name = "api:ha_data_store:logs_data"
    # 日志查看属于 db_viewer 管理功能：允许已登录的管理会话，
    # 避免页面注入的 API Key 被禁用/删除后连日志都打不开。
    auth_allow_admin = True

    def __init__(self, hass: HomeAssistant, db_path: str) -> None:
        super().__init__(db_path)  # 管理会话校验 / 日志目录都依赖真实 db_path 上下文
        self._hass = hass

    async def get(self, request: web.Request) -> web.Response:
        from ...core.utils.logger import get_logger as _lg

        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp

        local_logger = _lg()
        if not local_logger:
            return self.json(
                {"success": False, "error": "日志系统未初始化"},
                status_code=500,
            )

        date = request.query.get("date", "").strip()
        if not date:
            # 返回日志文件列表（扔线程池避免阻塞事件循环）
            try:
                files = await self._hass.async_add_executor_job(local_logger.get_log_files)
                return self.json({"success": True, "data": {"files": files}})
            except Exception as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        # 读取指定日期日志内容（严格日期格式，防路径穿越）
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            return self.json({"success": False, "error": "日期格式应为 YYYY-MM-DD"}, status_code=400)
        try:
            content = await self._hass.async_add_executor_job(local_logger.read_log_content, date)
            if content is None:
                return self.json(
                    {"success": False, "error": f"日志文件 {date}.log 不存在"},
                    status_code=404,
                )
            return self.json({"success": True, "data": {"date": date, "content": content}})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        """DELETE /api/ha_data_store/logs/data -> 删除全部日志文件。"""
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        # 删除审计日志属高危反取证操作：需管理密码 +（开启 2FA 时）验证码
        try:
            body = await request.json()
        except Exception:
            body = {}
        admin_pw = str((body or {}).get("admin_password") or "")
        _pw_err = await _admin_auth_error(hass, self._db_path, admin_pw, _get_client_ip(request))
        if _pw_err:
            # 统一失败阶梯/限流：与其他管理口令入口一致，禁止无限探测（审查 H8）
            return self.json(
                {"success": False, "error": _pw_err},
                status_code=403,
            )
        if _ac.get_setting(self._db_path, _ac.TWO_FACTOR_KEY, "0") == "1":
            code = str((body or {}).get("code") or "")
            ok, err = await self._exec_in_executor(
                hass, _ac.verify_code, self._db_path, code, "sensitive_op", _get_client_ip(request))
            if not ok:
                return self.json({"success": False, "error": "二次认证失败：" + err}, status_code=403)

        import glob
        import os as _os

        from ...core.utils.logger import get_logger as _log_local

        local_logger = _log_local()
        if not local_logger:
            return self.json({"success": False, "error": "日志系统未初始化"}, status_code=500)

        def _clear() -> int:
            log_dir = local_logger._log_dir
            count = 0
            for f in glob.glob(_os.path.join(log_dir, "*.log")):
                try:
                    _os.remove(f)
                    count += 1
                except OSError as exc:
                    _LOGGER.debug("http_api.py:9831 忽略异常: %s", exc)
            return count

        try:
            count = await self._exec_in_executor(self._hass, _clear)
            return self.json({"success": True, "message": f"已删除 {count} 个日志文件"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
