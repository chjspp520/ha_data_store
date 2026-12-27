"""统一安全闸门（路径 / SQL / 响应与错误），位于 core/security。

模块保持纯标准库（responses 仅依赖 aiohttp 时由调用方加载），
不反向 import 业务模块，避免循环依赖。
"""
from __future__ import annotations

__all__ = ["errors", "paths", "db", "responses", "credentials", "auth_code", "permissions", "http_auth",
           "settings_cache"]
