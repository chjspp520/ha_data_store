"""网络 API 源→实体采集：周期性请求外部 API 并把 JSON 响应映射为 HA 实体。"""
from __future__ import annotations

import json
import logging
import sqlite3
import time

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from ...const import DOMAIN, TABLE_API_SOURCE_CONFIGS
from ...core.utils.logger import get_logger
from ...core.utils.time_utils import _get_local_now_str, _get_timezone
from ...core.utils.entity_bridge import (
    _ensure_bridge_entity_config_entry,
    _extract_nested_value,
    _set_bridge_entity_sync,
)
from ...core.utils.db_util import open_db

_LOGGER = logging.getLogger(__name__)

_SESSION_KEY = "_api_source_session"

# 所有 API 源共用一个 HA 设备（同类聚合，不为每个 API 源单独创建设备）
API_SOURCE_DEVICE_IDENT = "api_source_group"
API_SOURCE_DEVICE_NAME = "网络API→实体"
API_SOURCE_DEVICE_MODEL = "网络 API 源"
API_SOURCE_DEFAULT_ICON = "mdi:api"


def api_source_entity_id(cfg: dict) -> str:
    """由配置的 entity_prefix 得到传感器实体 ID（兼容旧配置：缺 sensor. 时自动补）。"""
    prefix = str(cfg.get("entity_prefix") or "sensor.api_").strip()
    eid = prefix.rstrip("_")
    if "." not in eid:
        eid = "sensor." + eid if eid else "sensor.api"
    domain, _, obj = eid.partition(".")
    if domain != "sensor" or not obj:
        obj = (obj or eid).strip("._") or f"api_src_{cfg.get('id', '')}"
        eid = f"sensor.{obj}"
    return eid


def ensure_api_source_device(hass: HomeAssistant) -> str:
    """获取/创建网络 API→实体的共享设备，返回 device_id。

    所有 API 源实体统一挂在该设备下（同类聚合），不再每个 API 源建一个设备。
    """
    device_registry = dr.async_get(hass)
    entry_id = hass.data.get(DOMAIN, {}).get("entry_id")
    ident = (DOMAIN, API_SOURCE_DEVICE_IDENT)
    # async_get_or_create 本身幂等（已存在则返回现有设备），无需先按标识符查询；
    # 旧的 async_get_device(identifiers=...) 在 HA 新版本已被弃用
    device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={ident},
        name=API_SOURCE_DEVICE_NAME,
        manufacturer="HA数据统一存储系统",
        model=API_SOURCE_DEVICE_MODEL,
    )
    if device.name != API_SOURCE_DEVICE_NAME:
        # 兼容旧版设备名（🌐 网络API→实体）：已存在设备时显式改名
        try:
            device_registry.async_update_device(device.id, name=API_SOURCE_DEVICE_NAME)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[apisrc] 更新共享设备名称失败: %s", exc)
    return device.id


def _remove_legacy_device(hass: HomeAssistant, cfg_id, shared_device_id: str) -> None:
    """清理旧版「每个 API 源一个设备」遗留的设备（标识符 api_src_<id>）。"""
    try:
        device_registry = dr.async_get(hass)
        legacy_ident = (DOMAIN, f"api_src_{cfg_id}")
        # 新版本 HA 推荐 async_get_device_by_identifier（async_get_device 已弃用），旧版回退
        get_by_ident = getattr(device_registry, "async_get_device_by_identifier", None)
        if get_by_ident is not None:
            legacy = get_by_ident(legacy_ident)
        else:
            legacy = device_registry.async_get_device(identifiers={legacy_ident})
        if legacy is not None and legacy.id != shared_device_id:
            device_registry.async_remove_device(legacy.id)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[apisrc] 清理旧设备失败 id=%s: %s", cfg_id, exc)


def _sync_entity_name(hass: HomeAssistant, entity_id: str, cfg_name) -> None:
    """把用户配置的名称写入实体注册表 name（避免共用设备下所有传感器同名）。"""
    name = str(cfg_name or "").strip()
    if not name or not entity_id:
        return
    try:
        er_inst = er.async_get(hass)
        entry = er_inst.async_get(entity_id)
        if entry is not None and entry.name != name:
            er_inst.async_update_entity(entity_id, name=name)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[apisrc] 同步实体名称失败 entity=%s: %s", entity_id, exc)


def _sync_entity_icon(hass: HomeAssistant, entity_id: str, cfg_icon) -> None:
    """把用户配置的图标写入实体注册表 icon（未设置时用默认图标）。"""
    if not entity_id:
        return
    icon_val = str(cfg_icon or "").strip() or API_SOURCE_DEFAULT_ICON
    try:
        er_inst = er.async_get(hass)
        entry = er_inst.async_get(entity_id)
        if entry is not None and entry.icon != icon_val:
            er_inst.async_update_entity(entity_id, icon=icon_val)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[apisrc] 同步实体图标失败 entity=%s: %s", entity_id, exc)


def _sync_entity_unit(hass: HomeAssistant, entity_id: str, cfg_unit) -> None:
    """把用户配置的单位写入实体注册表 unit_of_measurement（留空清除）。"""
    if not entity_id:
        return
    unit_val = str(cfg_unit or "").strip() or None
    try:
        er_inst = er.async_get(hass)
        entry = er_inst.async_get(entity_id)
        if entry is not None and entry.unit_of_measurement != unit_val:
            er_inst.async_update_entity(entity_id, unit_of_measurement=unit_val)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[apisrc] 同步实体单位失败 entity=%s: %s", entity_id, exc)


async def ensure_api_source_ready(hass: HomeAssistant, db_path: str, cfg: dict) -> tuple[str, str]:
    """确保共享设备与已注册的传感器实体存在（首次失败/未请求也可见）。

    返回 (device_id, entity_id)：设备为所有 API 源共用的「🌐 网络API→实体」设备，
    实体统一为 sensor 域并关联该设备，状态初始为 unavailable（等待首次同步）。
    """
    cfg_id = cfg.get("id")
    device_id = ensure_api_source_device(hass)
    if cfg.get("device_id") != device_id:
        def _save_device():
            conn = open_db(db_path, timeout=30)
            try:
                conn.execute(
                    f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET device_id = ? WHERE id = ?",
                    (device_id, cfg_id),
                )
                conn.commit()
            finally:
                conn.close()

        try:
            await hass.async_add_executor_job(_save_device)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[apisrc] 保存 device_id 失败 id=%s: %s", cfg_id, exc)
        cfg["device_id"] = device_id

    uid = f"api_src_{cfg_id}"
    desired_eid = api_source_entity_id(cfg)
    er_inst = er.async_get(hass)
    existing = er_inst.async_get_entity_id("sensor", DOMAIN, uid)
    if not existing:
        attrs = {
            "status": "waiting",
            "url": str(cfg.get("url") or "").split("?", 1)[0],
            "fail_count": int(cfg.get("fail_count") or 0),
        }
        fname = str(cfg.get("name") or "").strip()
        if fname:
            attrs["friendly_name"] = fname
        attrs["icon"] = str(cfg.get("icon") or "").strip() or API_SOURCE_DEFAULT_ICON
        cfg_unit = str(cfg.get("unit") or "").strip()
        if cfg_unit:
            attrs["unit_of_measurement"] = cfg_unit
        try:
            existing = _set_bridge_entity_sync(
                hass, desired_eid, "unavailable", attrs, device_id, uid)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[apisrc] 注册实体失败 id=%s: %s", cfg_id, exc)
            existing = desired_eid
    else:
        # 已存在：迁移到共享设备；前缀被编辑修改时同步改实体 ID
        try:
            entry_obj = er_inst.async_get(existing)
            if entry_obj is not None:
                kwargs = {}
                if entry_obj.device_id != device_id:
                    kwargs["device_id"] = device_id
                if entry_obj.entity_id != desired_eid:
                    kwargs["new_entity_id"] = desired_eid
                if kwargs:
                    try:
                        updated = er_inst.async_update_entity(existing, **kwargs)
                        existing = updated.entity_id
                    except Exception:
                        # 新实体 ID 可能被占用/非法：只改设备关联
                        if "device_id" in kwargs:
                            er_inst.async_update_entity(existing, device_id=device_id)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[apisrc] 迁移实体设备失败 id=%s: %s", cfg_id, exc)

    _remove_legacy_device(hass, cfg_id, device_id)
    _sync_entity_name(hass, existing, cfg.get("name"))
    _sync_entity_icon(hass, existing, cfg.get("icon"))
    _sync_entity_unit(hass, existing, cfg.get("unit"))
    _ensure_bridge_entity_config_entry(hass, existing)
    return device_id, existing


def _mark_api_entity(hass: HomeAssistant, cfg: dict, device_id: str, entity_id: str,
                     state: str, attributes: dict) -> str:
    """更新 API 源传感器的注册状态；注册失败时退回直接写 state（仍尽量可见）。"""
    uid = f"api_src_{cfg['id']}"
    attrs = dict(attributes or {})
    fname = str(cfg.get("name") or "").strip()
    if fname and "friendly_name" not in attrs:
        attrs["friendly_name"] = fname
    cfg_icon = str(cfg.get("icon") or "").strip() or API_SOURCE_DEFAULT_ICON
    attrs["icon"] = cfg_icon
    cfg_unit = str(cfg.get("unit") or "").strip()
    if cfg_unit:
        attrs["unit_of_measurement"] = cfg_unit
    target_eid = entity_id or api_source_entity_id(cfg)
    _sync_entity_name(hass, target_eid, fname)
    _sync_entity_icon(hass, target_eid, cfg_icon)
    _sync_entity_unit(hass, target_eid, cfg_unit)
    _ensure_bridge_entity_config_entry(hass, target_eid)
    try:
        return _set_bridge_entity_sync(
            hass, api_source_entity_id(cfg), state, attrs, device_id, uid)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[apisrc] 更新实体状态失败 uid=%s: %s", uid, exc)
        eid = entity_id or api_source_entity_id(cfg)
        hass.states.async_set(eid, state, attributes=attrs)
        return eid


def _state_text(value) -> str:
    """把任意取值转成短状态字符串（列表/对象取条数，布尔转 on/off）。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (list, dict)):
        return str(len(value))
    return str(value)


def _api_response_attrs(data) -> dict:
    """把响应包装成实体属性（列表包 data+count，对象原样，标量包 value）。"""
    if isinstance(data, list):
        return {"data": data, "count": len(data)}
    if isinstance(data, dict):
        return dict(data)
    return {"value": data}


def _count_of(value) -> int:
    if isinstance(value, (list, dict, str)):
        return len(value)
    return 0 if value is None else 1


def parse_api_request_options(cfg: dict) -> tuple[dict, dict]:
    """解析请求头 / 查询参数 / 请求体，返回 (headers, request_kwargs)。

    - 查询参数 params_json（JSON 对象）→ aiohttp params；
    - 请求体 body_json 仅对 POST/PUT/PATCH 生效，body_type:
      json（默认，按 JSON 发送）、form（表单对象或 urlencoded 原文）、text（纯文本）。
    """
    headers: dict = {}
    raw_headers = str(cfg.get("headers_json") or "").strip()
    if raw_headers:
        try:
            parsed_headers = json.loads(raw_headers)
        except json.JSONDecodeError:
            parsed_headers = None
        if isinstance(parsed_headers, dict):
            headers = {str(k): str(v) for k, v in parsed_headers.items()}

    request_kwargs: dict = {}
    raw_params = str(cfg.get("params_json") or "").strip()
    if raw_params:
        try:
            parsed_params = json.loads(raw_params)
        except json.JSONDecodeError:
            parsed_params = None
        if isinstance(parsed_params, dict) and parsed_params:
            request_kwargs["params"] = parsed_params

    method = str(cfg.get("method") or "GET").upper()
    raw_body = str(cfg.get("body_json") or "").strip()
    if raw_body and method in ("POST", "PUT", "PATCH"):
        body_type = str(cfg.get("body_type") or "json").strip().lower()
        if body_type == "json":
            try:
                request_kwargs["json"] = json.loads(raw_body)
            except json.JSONDecodeError:
                request_kwargs["data"] = raw_body
        elif body_type == "form":
            try:
                form_obj = json.loads(raw_body)
            except json.JSONDecodeError:
                request_kwargs["data"] = raw_body
            else:
                request_kwargs["data"] = form_obj if isinstance(form_obj, dict) else raw_body
        else:
            request_kwargs["data"] = raw_body
    return headers, request_kwargs


def build_api_result(data, state_field: str = "") -> tuple[str, dict]:
    """把 API 响应映射为 (state, attributes)。

    - 状态字段支持：
      · `$json`：完整响应 JSON 字符串；
      · `$count`：数据条数（顶层列表 / data 列表或对象 / 对象字段数）；
      · `<path>.$count`：指定路径的条数（如 data.$count）；
      · 点号路径（支持列表下标，如 data.0.title；顶层列表可省略下标直接从首元素取）；
    - 状态字段留空时：列表 → 条数；对象含 data（列表/对象 → 条数，标量 → 值）；含 value → value；否则字段数；标量原样；
    - 属性保留完整响应内容（列表包成 {"data": [...], "count": n}）。
    """
    field = str(state_field or "").strip()
    attrs = _api_response_attrs(data)
    if field == "$json":
        try:
            return json.dumps(data, ensure_ascii=False), attrs
        except (TypeError, ValueError):
            return str(data), attrs
    if field == "$count":
        if isinstance(data, list):
            return str(len(data)), attrs
        if isinstance(data, dict):
            if "data" in data:
                inner = data.get("data")
                if isinstance(inner, (list, dict, str)):
                    return str(len(inner)), attrs
            return str(len(data)), attrs
        return "1" if data is not None else "0", attrs
    if field.endswith(".$count"):
        base = field[: -len(".$count")]
        target = data
        if base:
            target = _extract_nested_value(data, base)
            if target is None and isinstance(data, list) and data and isinstance(data[0], dict):
                target = _extract_nested_value(data[0], base)
        return str(_count_of(target)), attrs
    if field:
        extracted = _extract_nested_value(data, field)
        if extracted is None and isinstance(data, list) and data and isinstance(data[0], dict):
            extracted = _extract_nested_value(data[0], field)
        if extracted is not None and extracted != "":
            return _state_text(extracted), attrs
    if isinstance(data, list):
        return str(len(data)), attrs
    if isinstance(data, dict):
        if "data" in data:
            inner = data.get("data")
            if isinstance(inner, (list, dict)):
                return str(len(inner)), attrs
            if inner is not None and inner != "":
                return _state_text(inner), attrs
        if "value" in data and not isinstance(data.get("value"), (list, dict)):
            return _state_text(data.get("value")), attrs
        return str(len(data)), attrs
    return _state_text(data), attrs


def _get_session(hass: HomeAssistant):
    """进程内复用的 HTTP 会话：首次请求时创建，集成卸载时由 async_unload_entry 关闭。

    以前每次请求都新建 ClientSession，等于每次重做 TCP/TLS 握手。
    """
    session = hass.data.setdefault(DOMAIN, {}).get(_SESSION_KEY)
    if session is None or session.closed:
        import aiohttp
        session = aiohttp.ClientSession()
        hass.data[DOMAIN][_SESSION_KEY] = session
    return session


async def _async_api_source_poll(hass: HomeAssistant, db_path: str) -> None:
    """周期性请求外部 API，将 JSON 响应映射为 HA 实体。"""
    import aiohttp

    def _get_configs() -> list[dict]:
        conn = open_db(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(
                f"SELECT * FROM {TABLE_API_SOURCE_CONFIGS} WHERE enabled = 1"
            ).fetchall()]
        finally:
            conn.close()

    cache_ts = hass.data.get(DOMAIN, {}).get("api_source_configs_cache_ts", 0.0)
    configs = hass.data.get(DOMAIN, {}).get("api_source_configs_cache")
    # 配置级缓存：API 增删后立即清空失效；另保留 30s TTL，兜住直接改库等旁路变更
    if configs is None or (time.time() - cache_ts) > 30.0:
        try:
            fresh = await hass.async_add_executor_job(_get_configs)
        except Exception:
            if configs is None:
                return
        else:
            configs = fresh
            hass.data.setdefault(DOMAIN, {})["api_source_configs_cache"] = configs
            hass.data[DOMAIN]["api_source_configs_cache_ts"] = time.time()

    if not configs:
        return

    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)
    now_ts = time.time()

    for cfg in configs:
        cfg_id = cfg["id"]
        url = str(cfg.get("url") or "").strip()
        if not url:
            continue
        safe_log_url = url.split("?", 1)[0]
        # 先确保共享设备与已注册实体存在（即使首次请求失败也能在 HA 里看到实体）
        try:
            device_id, registered_eid = await ensure_api_source_ready(hass, db_path, cfg)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[apisrc] 创建设备/实体失败 id=%s: %s", cfg_id, exc)
            device_id = str(cfg.get("device_id") or "")
            registered_eid = api_source_entity_id(cfg)

        interval = max(1, int(cfg.get("poll_interval", 60)))
        last_check = hass.data[DOMAIN].setdefault("last_api_check", {}).get(cfg_id, 0)
        if now_ts - last_check < interval:
            continue

        hass.data[DOMAIN].setdefault("last_api_check", {})[cfg_id] = now_ts

        from ...core.api_base import _safe_outbound_url
        # 出站校验内含同步 DNS 解析（socket.getaddrinfo）：放线程池，
        # 否则 DNS 故障时解析超时会直接卡住整个 HA 的事件循环
        try:
            ok_url, _err_url = await hass.async_add_executor_job(_safe_outbound_url, url)
        except Exception:  # noqa: BLE001
            ok_url, _err_url = False, "地址无法校验"
        if not ok_url:
            _mark_api_entity(hass, cfg, device_id, registered_eid, "unavailable", {
                "error": "地址不可用：" + str(_err_url), "url": safe_log_url,
                "fail_count": int(cfg.get("fail_count") or 0), "status": "invalid_url",
            })
            continue

        method = cfg.get("method", "GET").upper()
        state_field = cfg.get("state_field", "")
        prefix = cfg.get("entity_prefix", "sensor.api_")
        timeout = int(cfg.get("timeout", 15))
        max_retries = int(cfg.get("max_retries", 5))
        headers, req_kwargs = parse_api_request_options(cfg)

        local_logger = get_logger()

        data = None
        fetch_ok = False
        for attempt in range(max_retries):
            try:
                session = _get_session(hass)
                async with session.request(
                    method, url, headers=headers, allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=timeout), **req_kwargs,
                ) as resp:
                    if resp.status != 200:
                        raise Exception(f"HTTP {resp.status}")
                    # 部分接口返回 text/json 等非标准 Content-Type，不能让 aiohttp 的
                    # content-type 校验把正常响应判成失败（之前导致请求恒失败）
                    data = await resp.json(content_type=None)
                    fetch_ok = True
                break
            except Exception as exc:
                if local_logger:
                    local_logger.warning(
                        "[apisrc] 请求失败 (第%d次) url=%s: %s", attempt + 1, safe_log_url, exc,
                    )
                if attempt < max_retries - 1:
                    await hass.async_add_executor_job(time.sleep, 1)

        if not fetch_ok:
            # 全部重试失败

            def _inc_fail() -> int:
                conn = open_db(db_path, timeout=30)
                try:
                    conn.execute(
                        f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET fail_count = fail_count + 1, "
                        f"  updated_at = ? WHERE id = ?",
                        (dt_str, cfg_id),
                    )
                    conn.commit()
                    row = conn.execute(
                        f"SELECT fail_count FROM {TABLE_API_SOURCE_CONFIGS} WHERE id = ?",
                        (cfg_id,),
                    ).fetchone()
                    return row[0] if row else 0
                finally:
                    conn.close()

            fc = await hass.async_add_executor_job(_inc_fail)
            cfg["fail_count"] = fc
            if local_logger and fc >= 5:
                local_logger.error(
                    "[apisrc] API 连续失败 %d 次，已标记异常 url=%s prefix=%s",
                    fc, safe_log_url, prefix,
                )
            # 更新已注册实体为不可用（不再创建未注册的 ...error 幽灵状态）
            _mark_api_entity(hass, cfg, device_id, registered_eid, "unavailable", {
                "error": f"请求失败 {fc} 次", "url": safe_log_url,
                "fail_count": fc, "status": "error",
            })
            continue

        # 成功，重置失败计数

        def _reset_fail():
            conn = open_db(db_path, timeout=30)
            try:
                conn.execute(
                    f"UPDATE {TABLE_API_SOURCE_CONFIGS} SET fail_count = 0, "
                    f"  updated_at = ? WHERE id = ?",
                    (dt_str, cfg_id),
                )
                conn.commit()
            finally:
                conn.close()

        await hass.async_add_executor_job(_reset_fail)
        cfg["fail_count"] = 0

        # 写入已注册的实体（统一设备「🌐 网络API→实体」下）
        state_val, attrs = build_api_result(data, state_field)
        eid = _mark_api_entity(hass, cfg, device_id, registered_eid, state_val, attrs)

        if local_logger:
            local_logger.info("[apisrc] API 已刷新 url=%s entity=%s state=%s",
                              safe_log_url, eid, state_val)
