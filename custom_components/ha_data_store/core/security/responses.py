"""统一响应出口（唯一允许直接构造拒绝/断链响应的地方）。

先实现安全错误响应与断链 fallback；后续 handler 逐步改为只返回业务数据。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from aiohttp import web

from .errors import ErrorCode, HdsSecurityError, safe_error_message

_LOGGER = logging.getLogger(__name__)


def json_response(result: Any, *, status: int = 200,
                  headers: dict[str, str] | None = None) -> web.Response:
    """不依赖 HA 的 JSON 响应（错误/拒绝出口使用）。"""
    body = json.dumps(result, ensure_ascii=False)
    hdrs = {"X-Content-Type-Options": "nosniff"}
    if headers:
        hdrs.update(headers)
    return web.Response(
        text=body,
        status=status,
        content_type="application/json",
        charset="utf-8",
        headers=hdrs,
    )


def error_response(code: ErrorCode | str, message: str, *, status: int = 403,
                   headers: dict[str, str] | None = None) -> web.Response:
    return json_response(
        {"success": False, "error": message, "code": str(getattr(code, "value", code))},
        status=status, headers=headers,
    )


def security_error_response(exc: HdsSecurityError) -> web.Response:
    return error_response(exc.code, exc.public_message, status=exc.status)


def exception_response(exc: Exception, *, request_id: str = "") -> web.Response:
    """未捕获异常统一脱敏；完整异常由调用方写日志。"""
    if isinstance(exc, HdsSecurityError):
        return security_error_response(exc)
    headers = {"X-HDS-Request-Id": request_id} if request_id else None
    return error_response(
        ErrorCode.INTERNAL_ERROR,
        "服务器内部错误，详情请查看本地日志",
        status=500,
        headers=headers,
    )


def drop_connection(request: web.Request) -> web.Response:
    """重置底层连接；无法重置时回退为明确的 503 拒绝响应（绝不回落 200）。"""
    transport = getattr(request, "transport", None)
    aborted = False
    if transport is not None:
        try:
            transport.abort()
            aborted = True
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[security] transport.abort 失败，回退 503: %s", exc)
    if aborted:
        # 连接已中止，aiohttp 要求的返回对象不会被写出
        return web.Response()
    return json_response(
        {"success": False, "error": "访问被拒绝", "code": ErrorCode.POLICY_DENIED.value},
        status=503,
    )
