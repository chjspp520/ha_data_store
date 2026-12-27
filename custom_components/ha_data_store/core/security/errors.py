"""统一错误码与安全异常。

业务 handler 可抛 DomainError；未捕获异常由统一响应工厂脱敏。
"""
from __future__ import annotations

import sqlite3
from enum import Enum


class ErrorCode(str, Enum):
    AUTH_MISSING_KEY = "AUTH_MISSING_KEY"
    AUTH_INVALID_KEY = "AUTH_INVALID_KEY"
    AUTH_SESSION_REQUIRED = "AUTH_SESSION_REQUIRED"
    REMOTE_DENIED = "REMOTE_DENIED"
    ORIGIN_DENIED = "ORIGIN_DENIED"
    POLICY_DENIED = "POLICY_DENIED"
    LOCKDOWN = "LOCKDOWN"
    RATE_LIMITED = "RATE_LIMITED"
    LOCKED = "LOCKED"
    PATH_DENIED = "PATH_DENIED"
    SQL_DENIED = "SQL_DENIED"
    BAD_REQUEST = "BAD_REQUEST"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    CONFIG_ERROR = "CONFIG_ERROR"


class HdsSecurityError(Exception):
    """安全闸门异常基类（对外只暴露安全文案与错误码）。"""

    default_code = ErrorCode.INTERNAL_ERROR
    default_status = 403

    def __init__(self, message: str = "", *, code: ErrorCode | str | None = None,
                 status: int | None = None, detail: str = "") -> None:
        super().__init__(message)
        self.code = code or self.default_code
        self.status = status or self.default_status
        self.public_message = message or "访问被拒绝"
        self.detail = detail or ""


class PathDenied(HdsSecurityError):
    default_code = ErrorCode.PATH_DENIED
    default_status = 403


class DbDenied(HdsSecurityError):
    default_code = ErrorCode.SQL_DENIED
    default_status = 403


class DomainError(HdsSecurityError):
    default_code = ErrorCode.BAD_REQUEST
    default_status = 400


def safe_error_message(exc: Exception) -> str:
    """对外回显异常时过滤数据库/文件系统内部细节。"""
    if isinstance(exc, HdsSecurityError):
        return exc.public_message
    if isinstance(exc, (sqlite3.Error, OSError, UnicodeError)):
        return "操作失败，详情请查看本地日志"
    return str(exc) or "操作失败"
