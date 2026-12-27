"""设备功能包 HTTP 视图：空设备清理等设备专属接口。"""
from __future__ import annotations

import logging

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DOMAIN
from ...core.api_base import _BaseDBView, _safe_error
from ...core.utils.logger import get_logger as _log_local

_LOGGER = logging.getLogger(__name__)


def _device_belongs_to_entry(device_entry, entry_id: str) -> bool:
    """判断设备是否归属指定 config entry（兼容新旧 device registry 属性）。

    新版 HA：DeviceEntry.config_entry_id（单值）；
    旧版 HA：DeviceEntry.config_entries（集合）。两者都取不到时视为归属本集成
    （设备由本集成创建且无 entry 关联，允许清理）。
    """
    if not entry_id:
        return True
    single = getattr(device_entry, "config_entry_id", None)
    if single:
        return single == entry_id
    multi = getattr(device_entry, "config_entries", None)
    if multi:
        return entry_id in multi
    return True

class DeviceCleanView(_BaseDBView):
    """清理本集成下没有任何实体的「空设备」。

    GET  /api/ha_data_store/devices/cleanup        → 预览（dry-run）空设备列表
    POST /api/ha_data_store/devices/cleanup { confirm: true }
                                                  → 真删并返回被删列表
    """

    url = "/api/ha_data_store/devices/cleanup"

    perm_group = "db_edit"
    name = "api:ha_data_store:devices_cleanup"

    def _list_empty_devices(self, hass: HomeAssistant) -> list[dict]:
        """仅筛选本集成创建的空设备。

        判定规则：
          1. device.identifiers 至少有一个以本集成 domain 开头；
          2. 排除 entry 主设备（identifier == (DOMAIN, entry_id) 的设备）；
          3. 通过 entity_registry 统计挂在该 device_id 上的实体数 == 0 才算"空"。
        """
        from homeassistant.helpers import device_registry as dr
        from homeassistant.helpers import entity_registry as er
        drg = dr.async_get(hass)
        erg = er.async_get(hass)

        # 统计每个 device_id 关联的实体数（entity.device_id 是 entity_id 所属 device）。
        # 先建计数表再查，避免对每个设备都扫一遍实体表（O(n·m) → O(n+m)）。
        # 注：entity_registry.entities 的映射用法（.values()/.items()）**未弃用**，
        # 是 HA 源码里的标准写法；弃用仅针对 device_registry.devices（见下）。
        device_entity_count: dict[str, int] = {}
        for ent in erg.entities.values():
            did = getattr(ent, "device_id", None)
            if did:
                device_entity_count[did] = device_entity_count.get(did, 0) + 1

        # 排除 entry 主设备（identifier == (DOMAIN, entry_id)）
        entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")

        result = []
        # 直接迭代 registry.devices（Collection[DeviceEntry]）。
        # 不要用 .values()/.get()/[id] 等映射用法：HA 已弃用把 devices 当 dict 使用，
        # 将于 2027.9 移除（见 helpers/frame.py 的弃用告警）。
        for device in drg.devices:
            ids = set(device.identifiers or set())
            if not any(ident and ident[0] == DOMAIN for ident in ids):
                continue
            # 排除 entry 主设备
            if (DOMAIN, entry_id) in ids:
                continue
            # 实体计数（entity_registry 按 device_id 关联）
            cnt = device_entity_count.get(device.id, 0)
            if cnt > 0:
                continue
            result.append({
                "id": device.id,
                "name": device.name or device.name_by_user or "(未命名)",
                "identifiers": [list(i) for i in ids],
                "disabled": bool(getattr(device, "disabled_by", None)),
            })
        return result

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check
        try:
            empty = self._list_empty_devices(hass)
            return self.json({"success": True, "data": empty, "count": len(empty)})
        except Exception as exc:
            _LOGGER.exception("[devices] 列出空设备失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        confirm = bool(body.get("confirm"))
        if not confirm:
            return self.json({"success": False, "error": "缺少 confirm=true，未执行清理"}, status_code=400)

        # 先做预览（同一函数）
        empty = self._list_empty_devices(hass)
        removed: list[dict] = []
        failed: list[dict] = []
        if empty:
            from homeassistant.helpers import device_registry as dr
            registry = dr.async_get(hass)
            entry_id = hass.data.get(DOMAIN, {}).get("entry_id", "")
            for d in empty:
                try:
                    # 只处理本集成创建的设备（_list_empty_devices 已按 identifiers 过滤，
                    # 这里再按所属 config entry 复核一次，避免误删他人设备）。
                    # 注：device_registry.devices 的映射/in 判定已弃用（2027.9 移除），
                    #     统一改用 async_get 查询；设备只归属单一 config entry，
                    #     remove_config_entry_id 亦已弃用（2027.8 移除），直接移除设备即可。
                    dev = registry.async_get(d["id"])
                    if dev is None:
                        removed.append(d)   # 已被自动移除，视为成功
                        continue
                    if entry_id and not _device_belongs_to_entry(dev, entry_id):
                        failed.append(d)
                        continue
                    try:
                        registry.async_remove_device(d["id"])
                    except Exception as exc:
                        _LOGGER.debug("http_api.py:14444 忽略异常: %s", exc)
                    # 以最终状态判定成功/失败
                    if registry.async_get(d["id"]) is None:
                        removed.append(d)
                    else:
                        failed.append(d)
                except Exception:
                    _LOGGER.warning("[devices] 删除设备失败 %s", d.get("id"), exc_info=True)
                    failed.append(d)
            _lg = _log_local()
            if _lg:
                _lg.info("[devices] 清理空设备: 成功 %d, 失败 %d", len(removed), len(failed))
        return self.json({
            "success": True,
            "count": len(empty),
            "removed": removed,
            "failed": failed,
            "message": f"已清理 {len(removed)} 个空设备" + (f"，失败 {len(failed)}" if failed else "")
                       + ("" if empty else "，无空设备需要清理"),
        })
