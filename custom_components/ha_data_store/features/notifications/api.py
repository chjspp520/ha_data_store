"""通知 API：列表 / 发送 / 已读标记 / 目标与用户 / 日期聚合 / 附件读取。

主要接口
--------
GET/POST/DELETE  /api/ha_data_store/notifications                列表 / 发送 / 批量删除
PATCH/DELETE     /api/ha_data_store/notifications/{notification_id}  单个
POST             /api/ha_data_store/notifications_mark           标记已读/未读
GET/POST         /api/ha_data_store/notification_targets         推送目标
GET              /api/ha_data_store/notification_users           已注册用户
GET              /api/ha_data_store/notification_dates           按日期聚合（日历用）
GET              /api/ha_data_store/notification_asset           附件（图片/音频）

对外提供
--------
NotificationsView, NotificationItemView, NotificationsMarkView,
NotificationTargetsView, NotificationUsersView, NotificationDatesView,
NotificationAssetView, `_notification_manager`（从 hass.data 取 manager）

依赖
----
api_base（_BaseDBView / _parse_id_list）
const（DOMAIN / NOTIFICATION_ASSET_DENY_DIRS / NOTIFICATION_ASSET_DENY_FILES /
       NOTIFICATION_ASSET_DENY_SUFFIX）

维护提示
--------
附件读取有「目录 + 后缀」白名单（NOTIFICATION_ASSET_DENY_*），新增类型先改白名单；
真正的推送逻辑在 `notifications.py`（NotificationManager），本文件只做 HTTP 出入口。
"""
from __future__ import annotations

import os

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView, _parse_id_list, get_notification_asset_dirs
from ...core.security import paths as _sec_paths
from ...core.utils.logger import get_logger as _log_local
from ...const import (
    DOMAIN,
    NOTIFICATION_ASSET_DENY_DIRS,
    NOTIFICATION_ASSET_ALLOW_DIR,
    NOTIFICATION_ASSET_DENY_FILES,
    NOTIFICATION_ASSET_DENY_SUFFIX,
)


def _notification_manager(hass: HomeAssistant):
    """取 NotificationManager（集成未就绪时返回 None）。"""
    return hass.data.get(DOMAIN, {}).get("notification_manager")


class NotificationsView(_BaseDBView):
    """通知列表 / 发送 / 批量删除。

    GET    /api/ha_data_store/notifications?key=..&limit=20&offset=0
             &unread_only=1&category=..&level=..&since=<毫秒>&until=<毫秒>
    POST   /api/ha_data_store/notifications?key=..[&dry=1]   Body 即载荷契约
    DELETE /api/ha_data_store/notifications?key=..&ids=1,2  或  &mode=read|all
    """

    url = "/api/ha_data_store/notifications"

    perm_group = "db_viewer"
    name = "api:ha_data_store:notifications"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        manager = _notification_manager(hass)
        if manager is None:
            return self.json({"success": False, "error": "通知模块未就绪"}, status_code=503)
        q = request.query
        try:
            limit = int(q.get("limit", 20))
            offset = int(q.get("offset", 0))
            since = int(q.get("since", 0) or 0)
            until = int(q.get("until", 0) or 0)
        except (TypeError, ValueError):
            return self.json({"success": False, "error": "分页参数非法"}, status_code=400)
        result = await manager.list_notifications(
            limit=limit,
            offset=offset,
            unread_only=str(q.get("unread_only", "")).lower() in ("1", "true", "yes"),
            category=str(q.get("category", "") or ""),
            level=str(q.get("level", "") or ""),
            since=since,
            until=until,
            user_id=str(q.get("user", "") or ""),
        )
        return self.json(result)

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        manager = _notification_manager(hass)
        if manager is None:
            return self.json({"success": False, "error": "通知模块未就绪"}, status_code=503)
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体必须是 JSON 对象"}, status_code=400)
        dry = str(request.query.get("dry", "")).lower() in ("1", "true", "yes") or bool(body.get("dry"))
        payload = body.get("payload") if isinstance(body.get("payload"), dict) else body
        result = await manager.send(payload, source={"type": "api"}, dry=dry)
        _lg = _log_local()
        if _lg:
            _lg.info("[notify] POST 发送 title=%s category=%s level=%s dry=%s ok=%s",
                     str(payload.get("title") or "")[:60],
                     str(payload.get("category") or "-"),
                     str(payload.get("level") or "-"),
                     bool(dry), bool(result.get("success")))
        return self.json(result, status_code=200 if result.get("success") else 400)

    async def delete(self, request: web.Request) -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        manager = _notification_manager(hass)
        if manager is None:
            return self.json({"success": False, "error": "通知模块未就绪"}, status_code=503)
        q = request.query
        mode = str(q.get("mode", "") or "").strip().lower() or None
        ids = _parse_id_list(q.get("ids", ""))
        removed = await manager.remove(ids=ids, mode=mode)
        await manager.refresh_sensor()
        _lg = _log_local()
        if _lg:
            _lg.info("[notify] DELETE 批量删除 mode=%s ids=%s removed=%s",
                     mode or "-", ids, removed)
        return self.json({"success": True, "removed": removed})


class NotificationItemView(_BaseDBView):
    """单条通知：查看全文 / 已读状态 / 删除。

    GET    /api/ha_data_store/notifications/{id}?key=..
    PUT    /api/ha_data_store/notifications/{id}?key=..   Body: {"read": true|false}
    DELETE /api/ha_data_store/notifications/{id}?key=..
    """

    url = "/api/ha_data_store/notifications/{notification_id}"

    perm_group = "db_viewer"
    name = "api:ha_data_store:notification_item"

    async def get(self, request: web.Request, notification_id: str = "") -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        manager = _notification_manager(hass)
        if manager is None:
            return self.json({"success": False, "error": "通知模块未就绪"}, status_code=503)
        if not str(notification_id).isdigit():
            return self.json({"success": False, "error": "id 非法"}, status_code=400)
        item = await manager.get(int(notification_id))
        if item is None:
            return self.json({"success": False, "error": "通知不存在"}, status_code=404)
        return self.json({"success": True, "item": item})

    async def put(self, request: web.Request, notification_id: str = "") -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        manager = _notification_manager(hass)
        if manager is None:
            return self.json({"success": False, "error": "通知模块未就绪"}, status_code=503)
        if not str(notification_id).isdigit():
            return self.json({"success": False, "error": "id 非法"}, status_code=400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        read = bool(body.get("read", True)) if isinstance(body, dict) else True
        nid = int(notification_id)
        marked = (
            await manager.mark_read(ids=[nid]) if read
            else await manager.mark_unread(ids=[nid])
        )
        await manager.refresh_sensor()
        _lg = _log_local()
        if _lg:
            _lg.info("[notify] PUT 标记已读 id=%d read=%s changed=%s", nid, read, marked)
        return self.json({"success": True, "id": nid, "read": read, "changed": marked})

    async def delete(self, request: web.Request, notification_id: str = "") -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        manager = _notification_manager(hass)
        if manager is None:
            return self.json({"success": False, "error": "通知模块未就绪"}, status_code=503)
        if not str(notification_id).isdigit():
            return self.json({"success": False, "error": "id 非法"}, status_code=400)
        removed = await manager.remove(ids=[int(notification_id)])
        await manager.refresh_sensor()
        _lg = _log_local()
        if _lg:
            _lg.info("[notify] DELETE 单条 id=%d removed=%s", int(notification_id), removed)
        return self.json({"success": True, "removed": removed})


class NotificationsMarkView(_BaseDBView):
    """批量已读 / 批量标为未读。

    POST /api/ha_data_store/notifications_mark?key=..
      Body: {"ids": [1,2]} 或 {"all": true}；{"read": false} 表示标为未读（默认 true）
    """

    url = "/api/ha_data_store/notifications_mark"

    perm_group = "db_edit"
    name = "api:ha_data_store:notifications_mark"

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        manager = _notification_manager(hass)
        if manager is None:
            return self.json({"success": False, "error": "通知模块未就绪"}, status_code=503)
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        body = body if isinstance(body, dict) else {}
        all_ = bool(body.get("all"))
        ids = _parse_id_list(body.get("ids"))
        if not all_ and not ids:
            return self.json({"success": False, "error": "ids 与 all 至少要给一个"}, status_code=400)
        read = bool(body.get("read", True))
        marked = (
            await manager.mark_read(ids=ids, all_=all_) if read
            else await manager.mark_unread(ids=ids, all_=all_)
        )
        await manager.refresh_sensor()
        _lg = _log_local()
        if _lg:
            _lg.info("[notify] POST 批量标记 read=%s all=%s ids=%s marked=%s",
                     read, all_, ids, marked)
        return self.json({"success": True, "marked": marked, "read": read})


class NotificationTargetsView(_BaseDBView):
    """可用收件人（hass 里注册的 notify.* 平台服务）。

    GET /api/ha_data_store/notification_targets?key=..
      → {"success":1, "count":2, "targets":[{"service":"notify.mobile_app_x","name":"..."}]}
    """

    url = "/api/ha_data_store/notification_targets"

    perm_group = "db_viewer"
    name = "api:ha_data_store:notification_targets"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        manager = _notification_manager(hass)
        if manager is None:
            return self.json({"success": False, "error": "通知模块未就绪"}, status_code=503)
        items = manager.targets()
        return self.json({"success": True, "count": len(items), "targets": items})


class NotificationUsersView(_BaseDBView):
    """HA 用户 + 各自名下的 notify 服务（动作行「收件用户 / 通知设备」下拉的数据源）。

    GET /api/ha_data_store/notification_users?key=..
      → {"success":1, "count":2, "users":[
           {"user_id":"abc","name":"张三","is_admin":true,
            "services":[{"service":"notify.mobile_app_iphone","device_name":"iPhone 15"}]}
         ]}

    没有设备的用户也会返回（services 为空），前端据此禁用勾选。
    匹配不上用户的 notify 服务归到 user_id="" 的「未关联用户」分组，保证不漏。
    """

    url = "/api/ha_data_store/notification_users"

    perm_group = "db_viewer"
    name = "api:ha_data_store:notification_users"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        manager = _notification_manager(hass)
        if manager is None:
            return self.json({"success": False, "error": "通知模块未就绪"}, status_code=503)
        users = await manager.users_with_targets()
        # 有设备的排前面，同组按名字排序
        users.sort(key=lambda u: (0 if u["services"] else 1, str(u["name"])))
        return self.json({"success": True, "count": len(users), "users": users})


class NotificationDatesView(_BaseDBView):
    """通知的日期分布（前端「今日 / 昨天 / 指定日期」选择器用）。

    GET /api/ha_data_store/notification_dates?key=..
      → {"success": true, "count": 2, "months": ["2026-11", "2026-10"]}

    GET /api/ha_data_store/notification_dates?key=..&month=2026-11
      → {"success": true, "count": 2, "month": "2026-11",
         "dates": ["2026-11-16", "2026-11-17"]}

    格式与 project 里同类接口（`room_data_dates` / `device_data_dates`）一致：
    `dates` 是**日期字符串数组**（升序），不是对象数组。
    归组按**本地时区**（与 sensor 的「今日」同一口径），不依赖 SQLite 的 localtime。
    数据量级：90 天 × 每天 100 条 ≈ 9000 行，一次全表扫描 + Python 归组，几十毫秒。
    """

    url = "/api/ha_data_store/notification_dates"

    perm_group = "db_viewer"
    name = "api:ha_data_store:notification_dates"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        db_path = hass.data.get(DOMAIN, {}).get("db_path")
        if not db_path:
            return self.json({"success": False, "error": "数据库未就绪"}, status_code=503)
        month = str(request.query.get("month", "") or "").strip()
        from .manager import build_date_index

        res = await hass.async_add_executor_job(build_date_index, db_path, month)
        if not res.get("ok"):
            return self.json(
                {"success": False, "error": res.get("error") or "查询失败"},
                status_code=400,
            )
        out = {"success": True}
        out.update({k: v for k, v in res.items() if k != "ok"})
        return self.json(out)


class NotificationAssetView(_BaseDBView):
    """通知附件代理：把 config 目录内的文件流式返回给前端。

    GET /api/ha_data_store/notification_asset?key=..&path=<config 相对路径 | 绝对路径>

    · 白名单：内置临时附件目录 + 管理员在「系统配置 → 通知中心」配置的信任目录，
      后者可逐目录限定文件后缀；realpath 解析后再比对，`../` 与符号链接都逃不出去
    · 黑名单始终优先：.storage / .cloud / ssl / secrets.yaml / 数据库本体（.db/.sqlite*）
    · web.FileResponse 流式返回，自带 Range —— 视频可以拖进度条
    """

    url = "/api/ha_data_store/notification_asset"

    perm_group = "db_viewer"
    name = "api:ha_data_store:notification_asset"

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._check_api_enabled(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        raw = str(request.query.get("path", "") or "").strip()
        if not raw:
            return self.json({"success": False, "error": "缺少 path 参数"}, status_code=400)

        config_dir = hass.config.path()
        trusted = await self._exec_in_executor(
            hass, get_notification_asset_dirs, self._db_path)
        try:
            real = _sec_paths.resolve_notification_asset(
                config_dir, raw, trusted,
                builtin_subdir=NOTIFICATION_ASSET_ALLOW_DIR,
                deny_dirs=NOTIFICATION_ASSET_DENY_DIRS,
                deny_files=NOTIFICATION_ASSET_DENY_FILES,
                deny_suffixes=NOTIFICATION_ASSET_DENY_SUFFIX,
            )
        except _sec_paths.PathDenied as exc:
            return self.json({"success": False, "error": exc.public_message},
                             status_code=exc.status)

        if not _sec_paths.is_regular_file(real):
            return self.json({"success": False, "error": "文件不存在"}, status_code=404)

        return web.FileResponse(
            real,
            headers={
                # 撤销信任/删除后不得由客户端缓存继续命中（见安全审查 M9）
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
