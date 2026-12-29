"""辅助元素网络动作与状态同步。

- 网络辅助元素（net_switch / net_number / net_select / net_button / net_text）
  在用户操作实体时由集成向配置的 URL 发送 HTTP POST 请求；
- 请求体可选发送：支持 JSON / 表单（x-www-form-urlencoded）/ 纯文本 / 自定义 Content-Type，
  每个动作（及特定值/下拉选项）可独立配置；
- 每个请求体单独配置响应成功判定：JSON 节点字段、HTTP 2xx（可指定状态码）、响应文本
  （等于/包含/正则）；不满足则回滚乐观状态并记录 last_error；
- URL / 请求头值 / 请求体均支持 HA Jinja2 表达式（{{ ... }} / {% if %} 等）；
  开关 on/off、按钮按下分别独立请求体；数值/下拉/文本除默认请求体外，还可按「特定值/选项」单独配置；
- 可选从成功响应回写状态（JSON 路径 / 整段文本 / 正则），或后台定时 GET 同步
  （连续失败达到阈值置 unavailable）；
- 兼容上一版已保存配置（无 actions 的旧 network 结构会在读取时自动迁移）。
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import math
import re
import time
from typing import Any
from urllib.parse import urlparse

_LOGGER = logging.getLogger(__name__)


def _safe_error(exc: Exception) -> str:
    """安全错误文案（本模块的 ValueError 保留校验提示，其余走统一脱敏）。"""
    if isinstance(exc, ValueError):
        return str(exc) or "参数错误"
    try:
        from ...core.api_base import _safe_error as _core_safe_error
        return _core_safe_error(exc)
    except Exception:  # noqa: BLE001
        return "操作失败，详情请查看本地日志"


def _safe_outbound_url_any(url: str) -> tuple[bool, str]:
    from ...core.api_base import _safe_outbound_url_any as _check
    return _check(url)


NET_HELPER_DOMAINS: dict[str, str] = {
    "net_switch": "switch",
    "net_number": "number",
    "net_select": "select",
    "net_button": "button",
    "net_text": "text",
}
NET_SOURCE_TYPES = frozenset(NET_HELPER_DOMAINS)
NET_TEMPLATE_VARS = frozenset({"value", "date", "time", "datetime", "timestamp", "timestamp_ms"})
SECRET_MASK = "***"

DEFAULT_SWITCH_ON_BODY = '{"state": "on"}'
DEFAULT_SWITCH_OFF_BODY = '{"state": "off"}'
DEFAULT_BUTTON_BODY = '{"action": "press"}'
DEFAULT_BODY_TEMPLATES: dict[str, str] = {
    "number": '{"value": {{ value_json }}}',
    "select": '{"value": {{ value_json }}}',
    "text": '{"value": {{ value_json }}}',
}

DEFAULT_TIMEOUT = 10.0
MIN_TIMEOUT = 1.0
MAX_TIMEOUT = 120.0
DEFAULT_POLL_INTERVAL = 30
MIN_POLL_INTERVAL = 10
MAX_POLL_INTERVAL = 86400
DEFAULT_POLL_FAIL_THRESHOLD = 3
MAX_BODY_LEN = 8000
RESPONSE_MAX_BYTES = 64 * 1024
HEADER_NAME_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
CONTENT_TYPE_RE = re.compile(
    r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+(?:\s*;\s*[^;\r\n]+)*$")
STATE_SOURCES = frozenset({"json", "text", "regex"})
TEXT_SUCCESS_OPS = frozenset({"equals", "contains", "regex"})
_URL_SENSITIVE_RE = re.compile(r"([?&](?:key|token|access_token|secret|password|pwd)=)[^&]*", re.I)


def _to_bool(raw: Any, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    s = str(raw).strip().lower()
    if s in ("1", "true", "yes", "on", "y"):
        return True
    if s in ("0", "false", "no", "off", "n", ""):
        return False
    return default


def _to_float(raw: Any, default: float, low: float, high: float) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        val = default
    if not math.isfinite(val):
        val = default
    return max(low, min(high, val))


def _to_int(raw: Any, default: int, low: int, high: int) -> int:
    try:
        val = int(float(raw))
    except (TypeError, ValueError):
        val = default
    return max(low, min(high, val))


def _validate_url_syntax(url: str, label: str = "动作地址") -> None:
    if not url:
        raise ValueError(f"{label}不能为空")
    try:
        u = urlparse(url)
    except ValueError as exc:
        raise ValueError(f"{label}格式非法") from exc
    if u.scheme.lower() not in ("http", "https") or not u.hostname:
        raise ValueError(f"{label}仅支持 http/https 地址")
    if u.username or u.password:
        raise ValueError(f"{label}不能包含账号密码")


def redact_url(url: str) -> str:
    """日志/展示用：去掉 query 中常见敏感参数值。"""
    s = str(url or "")
    return _URL_SENSITIVE_RE.sub(r"\1***", s)


def _normalize_content_type(raw: Any) -> str:
    """规范化动作请求的 Content-Type；空串表示自动（沿用全局请求头，否则 JSON）。"""
    ct = str(raw or "").strip()
    if not ct:
        return ""
    if len(ct) > 200 or ("\r" in ct) or ("\n" in ct) or not CONTENT_TYPE_RE.match(ct):
        raise ValueError(
            "Content-Type 格式非法（示例：application/json、"
            "application/x-www-form-urlencoded、text/plain）")
    return ct


def _normalize_state_source(raw: Any, label: str = "状态回写") -> str:
    src = str(raw or "json").strip().lower()
    if src in ("", "none"):
        src = "json"
    if src not in STATE_SOURCES:
        raise ValueError(f"{label}解析方式不支持（可选 json / text / regex）")
    return src


def _normalize_headers(raw: Any, existing: dict | None = None) -> dict[str, str]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("请求头需为合法 JSON 对象") from exc
    if not isinstance(raw, dict):
        raise ValueError("请求头需为 JSON 对象")
    if len(raw) > 50:
        raise ValueError("请求头条目过多（最多 50 个）")
    old = existing.get("headers") if isinstance(existing, dict) else None
    old = old if isinstance(old, dict) else {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        key = str(k or "").strip()
        if not key:
            continue
        if not HEADER_NAME_RE.match(key):
            raise ValueError(f"请求头名称非法: {key}")
        sval = "" if v is None else str(v)
        if (("\r" in sval) or ("\n" in sval)) and not _is_template(sval):
            raise ValueError("请求头不能包含换行")
        if sval == SECRET_MASK and key in old:
            sval = str(old.get(key) or "")
        out[key] = sval[:8192]
    return out


def _scalar_to_text(value: Any) -> str:
    """把 JSON 取值转成比较用文本：布尔 true/false、整数去 .0、容器 JSON 紧凑串。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return str(int(value))
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except Exception:  # noqa: BLE001
        return str(value)


def value_key(domain: str, value: Any) -> str:
    """特定值请求体的比较键：数值归一（20 与 20.0 视为同一值），文本原样。"""
    if value is None:
        return ""
    if domain == "number":
        try:
            f = float(value)
        except (TypeError, ValueError):
            return str(value).strip()
        if not math.isfinite(f):
            return str(value).strip()
        if f.is_integer():
            return str(int(f))
        return format(f, ".15g")
    return str(value)


def _template_value_for(domain: str, value: Any) -> Any:
    if domain == "switch":
        return "on" if bool(value) else "off"
    if domain == "button":
        return "press"
    if domain == "number":
        try:
            f = float(value)
        except (TypeError, ValueError):
            return value
        if math.isfinite(f) and f.is_integer():
            return int(f)
        return f
    return "" if value is None else str(value)


def _time_context() -> dict[str, Any]:
    """请求体模板的日期/时间变量（HA 本地时区；无 HA 环境退回系统本地时间）。"""
    try:
        from homeassistant.util import dt as dt_util
        now = dt_util.now()
    except Exception:  # noqa: BLE001
        from datetime import datetime as _dt
        now = _dt.now()
    return {
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M:%S"),
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "timestamp": int(now.timestamp()),
        "timestamp_ms": int(now.timestamp() * 1000),
    }


def _is_template(text: Any) -> bool:
    s = str(text or "")
    return ("{{" in s) or ("{%" in s)


MAX_RENDERED_BODY_BYTES = 64 * 1024
MAX_TEMPLATE_CACHE = 256


def build_render_context(domain: str, value: Any, *, entity_id: str = "",
                         entity_name: str = "") -> dict[str, Any]:
    """Jinja2 模板上下文：value/is_on/value_json + 日期时间 + 实体信息。

    value 保持现有语义：switch 为 "on"/"off" 字符串、button 为 "press"、
    number 为数字、select/text 为字符串；is_on 仅 switch 有意义（布尔）。
    """
    ctx = _time_context()
    val = _template_value_for(domain, value)
    try:
        value_json = json.dumps(val, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        value_json = json.dumps(str(val), ensure_ascii=False)
    ctx.update({
        "value": val,
        "value_json": value_json,
        "is_on": bool(value) if domain == "switch" else False,
        "entity_id": entity_id or "",
        "entity_name": entity_name or entity_id or "",
        "domain": domain,
    })
    return ctx


def _render_context(domain: str, value: Any) -> dict[str, Any]:
    """兼容旧调用：无实体信息的基础上下文。"""
    return build_render_context(domain, value)


def _get_template(hass: Any, key: str, text: str):
    cache = None
    try:
        from ...const import DOMAIN
        cache = hass.data.setdefault(DOMAIN, {}).setdefault("_helper_net_tpl_cache", {})
    except Exception:  # noqa: BLE001
        cache = None
    tpl = cache.get(key) if isinstance(cache, dict) else None
    if tpl is not None:
        return tpl, cache
    try:
        from homeassistant.helpers.template import Template
        tpl = Template(text, hass=hass)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"模板编译失败：{_safe_error(exc)}") from exc
    if isinstance(cache, dict):
        if len(cache) >= MAX_TEMPLATE_CACHE:
            cache.clear()
        cache[key] = tpl
    return tpl, cache


async def render_template(hass: Any, template: Any, ctx: dict[str, Any]) -> str:
    """用 HA Jinja2 渲染模板字符串（支持 {{ }} / {% if %} 等全部 HA 模板能力）。"""
    if template is None:
        return ""
    text = str(template)
    if not _is_template(text):
        return text
    key = hashlib.md5(text.encode("utf-8")).hexdigest()
    cache = None
    try:
        tpl, cache = _get_template(hass, key, text)
        res = tpl.async_render(ctx, parse_result=False)
        if inspect.isawaitable(res):
            res = await res
        return "" if res is None else str(res)
    except Exception as exc:  # noqa: BLE001
        if isinstance(cache, dict):
            cache.pop(key, None)
        if isinstance(exc, ValueError):
            raise
        raise ValueError(f"模板渲染失败：{_safe_error(exc)}") from exc


async def render_headers(hass: Any, headers: dict | None, ctx: dict[str, Any]) -> dict[str, str]:
    """渲染请求头值（每个值独立模板），并校验渲染结果不含换行。"""
    out: dict[str, str] = {}
    for key, raw_val in (headers or {}).items():
        try:
            rendered = await render_template(hass, str(raw_val or ""), ctx)
        except ValueError as exc:
            raise ValueError(f"请求头 {key} {exc}") from exc
        sval = (rendered or "").strip()
        if ("\r" in sval) or ("\n" in sval):
            raise ValueError(f"请求头 {key} 渲染结果包含换行")
        out[str(key)] = sval[:8192]
    return out


def _header_content_type(headers: dict | None) -> str:
    for key, val in (headers or {}).items():
        if str(key).lower() == "content-type":
            return str(val or "").strip()
    return ""


def is_json_content_type(ct: Any) -> bool:
    base = str(ct or "").split(";", 1)[0].strip().lower()
    return base == "application/json" or base.endswith("+json")


async def _render_http_action(hass: Any, cfg: dict, entry: dict,
                              ctx: dict[str, Any]) -> tuple[str, dict[str, str], str | None]:
    """渲染一次动作请求的 URL / 请求头 / 请求体（不发送）；返回 (url, headers, body)。

    send_body=False 时 body 为 None（不发送请求体，也不自动附加 Content-Type）；
    显式 content_type 覆盖全局请求头里的 Content-Type；JSON 请求体在发送前校验合法。
    """
    rendered_url = (await render_template(hass, cfg.get("url", ""), ctx)).strip()
    if not rendered_url:
        raise ValueError("动作地址渲染结果为空")
    headers = dict(await render_headers(hass, cfg.get("headers") or {}, ctx))
    if not _to_bool(entry.get("send_body"), True):
        return rendered_url, headers, None
    explicit_ct = str(entry.get("content_type") or "").strip()
    if explicit_ct:
        headers = {str(k): v for k, v in headers.items() if str(k).lower() != "content-type"}
        headers["Content-Type"] = explicit_ct
    body = await render_template(hass, entry.get("body"), ctx)
    if len(body.encode("utf-8")) > MAX_RENDERED_BODY_BYTES:
        raise ValueError("请求体渲染结果过长")
    eff_ct = explicit_ct or _header_content_type(headers) or "application/json"
    if is_json_content_type(eff_ct):
        try:
            json.loads(body or "")
        except ValueError as exc:
            raise ValueError(f"请求体渲染后不是合法 JSON：{_safe_error(exc)}") from exc
    return rendered_url, headers, body


def _normalize_success(raw: Any, require: bool) -> dict[str, Any] | None:
    if raw is None or raw == "":
        if require:
            raise ValueError("请选择响应成功判定（JSON 字段 / HTTP 2xx / 文本匹配）")
        return None
    if not isinstance(raw, dict):
        raise ValueError("响应成功判定需为对象")
    mode = str(raw.get("mode") or "json").strip().lower()
    if mode == "http":
        code_raw = raw.get("code")
        if code_raw in (None, ""):
            code = 0
        else:
            try:
                code = int(str(code_raw).strip())
            except (TypeError, ValueError) as exc:
                raise ValueError("HTTP 状态码需为整数") from exc
            if code != 0 and not (100 <= code <= 599):
                raise ValueError("HTTP 状态码需在 100~599 之间")
        return {"mode": "http", "code": code}
    if mode == "text":
        op = str(raw.get("op") or "contains").strip().lower()
        if op not in TEXT_SUCCESS_OPS:
            raise ValueError("文本判定方式不支持（可选 equals / contains / regex）")
        value = raw.get("value")
        if value is None:
            value = raw.get("equals")
        value = "" if value is None else str(value)
        if not value:
            if require:
                raise ValueError("文本成功判定需填写期望文本")
            return None
        if op == "regex":
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"成功判定正则表达式非法：{exc}") from exc
        return {"mode": "text", "op": op, "value": value}
    if mode != "json":
        raise ValueError("响应成功判定方式不支持（可选 json / http / text）")
    node = str(raw.get("node") or "").strip()
    field = str(raw.get("field") or "").strip()
    if not field:
        if require:
            raise ValueError("响应成功判定需填写字段名")
        return None
    if "equals" not in raw or raw.get("equals") is None:
        if require:
            raise ValueError("响应成功判定需填写期望值")
        return None
    eq_raw = raw.get("equals")
    equals = _scalar_to_text(eq_raw).strip() if isinstance(eq_raw, str) else _scalar_to_text(eq_raw)
    return {"node": node, "field": field, "equals": equals}


def _normalize_action_entry(raw: Any, label: str, require_success: bool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        if raw is None:
            raise ValueError(f"缺少{label}请求体配置")
        raise ValueError(f"{label}请求体配置需为对象")
    body = raw.get("body")
    if body is None:
        body = raw.get("body_template")
    if body is None:
        body = ""
    body = str(body)
    send_body = _to_bool(raw.get("send_body"), True)
    if send_body and not body.strip():
        raise ValueError(f"{label}请求体不能为空（不发送请求体请关闭「发送请求体」）")
    if len(body) > MAX_BODY_LEN:
        raise ValueError(f"{label}请求体过长")
    content_type = _normalize_content_type(raw.get("content_type"))
    success = _normalize_success(raw.get("success"), require_success)
    state_source = _normalize_state_source(raw.get("state_source"))
    state_path = str(raw.get("state_path") or "").strip()
    if state_source == "regex":
        if not state_path:
            raise ValueError(f"{label}状态回写为正则时请填写正则表达式")
        try:
            re.compile(state_path)
        except re.error as exc:
            raise ValueError(f"{label}状态回写正则表达式非法：{exc}") from exc
    return {
        "body": body,
        "send_body": send_body,
        "content_type": content_type,
        "success": success,
        "state_path": state_path,
        "state_source": state_source,
    }


def _legacy_body_to_new(raw_body: str) -> str:
    body = str(raw_body or "")
    body = re.sub(r"\{\{\s*state\s*\}\}", "{{ value }}", body)
    body = re.sub(r"\{\{\s*entity_id\s*\}\}", "", body)
    return body


def _actions_from_legacy(raw: dict, domain: str, require_success: bool) -> dict[str, Any]:
    old_body = raw.get("body_template")
    if old_body is None:
        old_body = raw.get("body")
    if old_body is None:
        old_body = ""
    body = _legacy_body_to_new(str(old_body))
    state_path = str(raw.get("response_path") or "").strip() if _to_bool(raw.get("response_enabled"), False) else ""
    if domain == "switch":
        if not body.strip():
            body = DEFAULT_SWITCH_ON_BODY
        return {
            "on": _normalize_action_entry({"body": body, "state_path": state_path}, "开", require_success),
            "off": _normalize_action_entry({"body": body, "state_path": state_path}, "关", require_success),
        }
    if domain == "button":
        if not body.strip():
            body = DEFAULT_BUTTON_BODY
        return {"press": _normalize_action_entry({"body": body, "state_path": state_path}, "按下", require_success)}
    default_body = body if body.strip() else DEFAULT_BODY_TEMPLATES.get(domain, '{"value": "{{ value }}"}')
    return {
        "default": _normalize_action_entry({"body": default_body, "state_path": state_path},
                                           "默认", require_success),
        "values": {},
    }


def _normalize_actions(raw_actions: dict, domain: str, require_success: bool) -> dict[str, Any]:
    if domain == "switch":
        out = {}
        for key, label, default_body in (
            ("on", "开", DEFAULT_SWITCH_ON_BODY),
            ("off", "关", DEFAULT_SWITCH_OFF_BODY),
        ):
            item = raw_actions.get(key)
            if item is None:
                item = {"body": default_body} if not require_success else None
            out[key] = _normalize_action_entry(item, label, require_success)
        return out
    if domain == "button":
        item = raw_actions.get("press")
        if item is None:
            item = {"body": DEFAULT_BUTTON_BODY} if not require_success else None
        return {"press": _normalize_action_entry(item, "按下", require_success)}

    default_item = raw_actions.get("default")
    if default_item is None:
        default_item = ({"body": DEFAULT_BODY_TEMPLATES.get(domain, '{"value": "{{ value }}"}')}
                        if not require_success else None)
    default_entry = _normalize_action_entry(default_item, "默认", require_success)

    raw_values = raw_actions.get("values")
    values: dict[str, Any] = {}
    if isinstance(raw_values, dict):
        for vk, vv in raw_values.items():
            if not isinstance(vv, dict):
                continue
            key = value_key(domain, vk)
            if not key:
                continue
            values[key] = _normalize_action_entry(vv, f"特定值「{key}」", require_success)
    elif isinstance(raw_values, list):
        for vv in raw_values:
            if not isinstance(vv, dict):
                continue
            key = value_key(domain, vv.get("value"))
            if not key:
                continue
            values[key] = _normalize_action_entry(vv, f"特定值「{key}」", require_success)
    return {"default": default_entry, "values": values}


def normalize_network_config(raw: Any, source_type: str, domain: str | None = None,
                             existing: dict | None = None,
                             require_success: bool = False) -> dict[str, Any]:
    """校验并规范化网络动作配置。

    existing 传旧 network 配置（用于保留 *** 占位的原始请求头）。
    旧版（无 actions，只有 body_template/response_enabled/poll_*）会自动迁移为新结构；
    require_success=True 用于新建/编辑接口，强制每个请求体都配置响应成功判定。
    """
    if source_type not in NET_SOURCE_TYPES:
        raise ValueError(f"不支持的源类型: {source_type}")
    domain = domain or NET_HELPER_DOMAINS[source_type]
    if raw is None:
        raw = {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("网络配置需为 JSON 对象") from exc
    if not isinstance(raw, dict):
        raise ValueError("网络配置需为对象")

    url = str(raw.get("url") or "").strip()
    if not url:
        raise ValueError("动作地址不能为空")
    if not _is_template(url):
        _validate_url_syntax(url, "动作地址")
    headers = _normalize_headers(raw.get("headers"), existing)
    timeout = _to_float(raw.get("timeout"), DEFAULT_TIMEOUT, MIN_TIMEOUT, MAX_TIMEOUT)
    verify_ssl = _to_bool(raw.get("verify_ssl"), True)

    legacy = ("actions" not in raw) and any(
        k in raw for k in ("body_template", "body", "response_enabled", "response_path")
    )
    if legacy:
        actions = _actions_from_legacy(raw, domain, require_success)
        poll_src = {
            "enabled": raw.get("poll_enabled"),
            "url": raw.get("poll_url"),
            "interval": raw.get("poll_interval"),
            "state_path": raw.get("poll_state_path"),
            "fail_threshold": raw.get("poll_fail_threshold"),
        }
    else:
        raw_actions = raw.get("actions") if isinstance(raw.get("actions"), dict) else {}
        actions = _normalize_actions(raw_actions, domain, require_success)
        if isinstance(raw.get("poll"), dict):
            poll_src = raw["poll"]
        else:
            poll_src = {
                "enabled": raw.get("poll_enabled"),
                "url": raw.get("poll_url"),
                "interval": raw.get("poll_interval"),
                "state_path": raw.get("poll_state_path"),
                "fail_threshold": raw.get("poll_fail_threshold"),
            }

    poll_enabled = _to_bool(poll_src.get("enabled", poll_src.get("poll_enabled")), False)
    poll_url = str(poll_src.get("url", poll_src.get("poll_url")) or "").strip() or url
    poll_interval = _to_int(poll_src.get("interval", poll_src.get("poll_interval")),
                            DEFAULT_POLL_INTERVAL, MIN_POLL_INTERVAL, MAX_POLL_INTERVAL)
    poll_path = str(poll_src.get("state_path", poll_src.get("poll_state_path")) or "").strip()
    poll_source = _normalize_state_source(poll_src.get("state_source"), "定时同步状态")
    poll_threshold = _to_int(poll_src.get("fail_threshold", poll_src.get("poll_fail_threshold")),
                             DEFAULT_POLL_FAIL_THRESHOLD, 1, 100)
    if poll_enabled:
        if not poll_url:
            raise ValueError("轮询地址不能为空")
        if not _is_template(poll_url):
            _validate_url_syntax(poll_url, "轮询地址")
        if poll_source == "json" and not poll_path:
            raise ValueError("启用「定时同步」时请填写状态 JSON 路径")
        if poll_source == "regex":
            if not poll_path:
                raise ValueError("启用「定时同步」时请填写状态正则表达式")
            try:
                re.compile(poll_path)
            except re.error as exc:
                raise ValueError(f"定时同步状态正则表达式非法：{exc}") from exc
    poll = {
        "enabled": poll_enabled,
        "url": poll_url,
        "interval": poll_interval,
        "state_path": poll_path,
        "state_source": poll_source,
        "fail_threshold": poll_threshold,
    }
    return {
        "url": url,
        "headers": headers,
        "timeout": timeout,
        "verify_ssl": verify_ssl,
        "actions": actions,
        "poll": poll,
    }


def mask_network_config(network: dict | None) -> dict | None:
    """列表/前端编辑展示用：请求头值统一打码，其余配置保留。"""
    if not isinstance(network, dict):
        return None
    out = dict(network)
    headers = out.get("headers")
    if isinstance(headers, dict):
        out["headers"] = {str(k): SECRET_MASK for k in headers}
    return out


async def validate_network_endpoints(hass: Any, cfg: dict) -> str:
    """保存/测试前校验静态动作地址、轮询地址可解析且不是环回/元数据地址；
    含 Jinja2 模板的地址跳过静态校验（运行时渲染后再校验）。"""
    checks: list[tuple[str, str]] = [("动作地址", str(cfg.get("url") or ""))]
    poll = cfg.get("poll") if isinstance(cfg.get("poll"), dict) else {}
    if poll.get("enabled"):
        checks.append(("轮询地址", str(poll.get("url") or cfg.get("url") or "")))
    for label, url in checks:
        if _is_template(url):
            continue
        try:
            ok, err = await hass.async_add_executor_job(_safe_outbound_url_any, url)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("[helper] 校验%s异常: %s", label, exc)
            return f"{label}无法校验，请检查地址"
        if not ok:
            return f"{label}不可用：{err}"
    return ""


async def validate_network_templates(hass: Any, cfg: dict, source_type: str,
                                     entity_id: str = "") -> str:
    """保存前验证 URL / 轮询地址 / 请求头值 / 全部请求体渲染及 JSON 合法性；返回错误文案或空串。"""
    domain = NET_HELPER_DOMAINS.get(source_type)
    if not domain:
        return ""
    sample = {"switch": True, "number": 0, "button": None}.get(domain, "")
    ctx = build_render_context(domain, sample, entity_id=entity_id or f"{domain}.test",
                               entity_name=entity_id or "示例")
    checks: list[tuple[str, str]] = [("动作地址模板", str(cfg.get("url") or ""))]
    poll = cfg.get("poll") if isinstance(cfg.get("poll"), dict) else {}
    if poll.get("enabled"):
        checks.append(("轮询地址模板", str(poll.get("url") or "")))
    for label, text in checks:
        if not _is_template(text):
            continue
        try:
            rendered = await render_template(hass, text, ctx)
        except ValueError as exc:
            return f"{label}错误：{_safe_error(exc)}"
        if not rendered.strip():
            return f"{label}渲染结果为空"
    rendered_headers: dict[str, str] = {}
    for key, val in (cfg.get("headers") or {}).items():
        text = str(val or "")
        if not _is_template(text):
            rendered_headers[str(key)] = text.strip()[:8192]
            continue
        try:
            rendered_headers.update(await render_headers(hass, {key: text}, ctx))
        except ValueError as exc:
            return f"请求头 {key} 模板错误：{_safe_error(exc)}"
    actions = cfg.get("actions") if isinstance(cfg.get("actions"), dict) else {}
    entries: list[tuple[str, Any]] = []
    if domain == "switch":
        entries.extend([("开请求体模板", actions.get("on")),
                        ("关请求体模板", actions.get("off"))])
    elif domain == "button":
        entries.append(("按下请求体模板", actions.get("press")))
    else:
        entries.append(("默认请求体模板", actions.get("default")))
        for vk, ve in (actions.get("values") or {}).items():
            entries.append((f"特定值 {vk} 请求体模板", ve))
    for label, entry in entries:
        if not isinstance(entry, dict):
            continue
        if not _to_bool(entry.get("send_body"), True):
            continue
        text = str(entry.get("body") or "")
        if _is_template(text):
            try:
                body = await render_template(hass, text, ctx)
            except ValueError as exc:
                return f"{label}错误：{_safe_error(exc)}"
        else:
            body = text
        eff_ct = (str(entry.get("content_type") or "").strip()
                  or _header_content_type(rendered_headers) or "application/json")
        if is_json_content_type(eff_ct):
            try:
                json.loads(body)
            except ValueError as exc:
                return f"{label}渲染结果不是合法 JSON：{_safe_error(exc)}"
    return ""


def extract_json_path(data: Any, path: str) -> Any:
    """按点/下标路径从 JSON 取值，如 data.state、data[0].value；取不到抛 ValueError。"""
    raw = str(path or "").strip()
    if raw.startswith("$"):
        raw = raw[1:]
        if raw.startswith("."):
            raw = raw[1:]
    if not raw:
        raise ValueError("状态路径为空")
    cur = data
    tokens = re.findall(r"[^.\[\]]+|\[\d+\]", raw)
    if not tokens:
        raise ValueError("状态路径格式非法")
    for token in tokens:
        if token.startswith("[") and token.endswith("]"):
            try:
                idx = int(token[1:-1])
            except ValueError as exc:
                raise ValueError(f"状态路径下标非法: {path}") from exc
            if not isinstance(cur, list) or idx < 0 or idx >= len(cur):
                raise ValueError(f"响应中找不到路径: {path}")
            cur = cur[idx]
        else:
            if not isinstance(cur, dict) or token not in cur:
                raise ValueError(f"响应中找不到路径: {path}")
            cur = cur[token]
    return cur


def action_entry_for(cfg: dict, domain: str, value: Any) -> dict | None:
    actions = cfg.get("actions") if isinstance(cfg.get("actions"), dict) else {}
    if domain == "switch":
        return actions.get("on" if bool(value) else "off")
    if domain == "button":
        return actions.get("press")
    values = actions.get("values") if isinstance(actions.get("values"), dict) else {}
    key = value_key(domain, value)
    if key and key in values:
        return values[key]
    return actions.get("default")


def check_success(json_data: Any, success: dict | None, *,
                  text: Any = None, status: int = 0,
                  truncated: bool = False) -> tuple[bool, str]:
    """判断响应是否表示操作成功。

    支持三种判定模式（success.mode，缺省兼容旧版为 json）：
    - json：节点路径 + 字段 + 期望值（布尔转 true/false、整数去 .0 后文本比较）
    - http：HTTP 2xx，或指定状态码（success.code）
    - text：响应文本 等于 / 包含 / 正则（success.op + success.value）
    """
    if not success:
        return True, ""
    mode = str(success.get("mode") or "json").strip().lower()
    if mode == "http":
        code = int(success.get("code") or 0)
        try:
            st = int(status or 0)
        except (TypeError, ValueError):
            st = 0
        if code > 0:
            if st == code:
                return True, ""
            return False, f"响应校验失败：HTTP {st}（期望 {code}）"
        if 200 <= st < 300:
            return True, ""
        return False, f"响应校验失败：HTTP {st}（期望 2xx）"
    if mode == "text":
        op = str(success.get("op") or "contains").strip().lower()
        raw_exp = success.get("value")
        expected = "" if raw_exp is None else str(raw_exp)
        body_txt = "" if text is None else str(text)
        if op == "equals":
            ok = body_txt.strip() == expected.strip()
        elif op == "contains":
            ok = expected in body_txt
        elif op == "regex":
            try:
                ok = re.search(expected, body_txt, re.S) is not None
            except re.error as exc:
                return False, f"响应校验失败：正则表达式非法（{_safe_error(exc)}）"
        else:
            return False, "响应校验失败：不支持的文本判定方式"
        if ok:
            return True, ""
        snippet = body_txt.strip()[:80]
        return False, f"响应文本校验失败（期望 {op} {expected[:60]}，实际 {snippet}）"
    if json_data is None:
        return False, "响应不是合法 JSON"
    node = str(success.get("node") or "").strip()
    field = str(success.get("field") or "").strip()
    path = f"{node}.{field}" if node else field
    try:
        actual = extract_json_path(json_data, path)
    except ValueError:
        return False, f"响应校验失败：找不到字段 {path}"
    actual_txt = _scalar_to_text(actual)
    expected = str(success.get("equals") if success.get("equals") is not None else "")
    if actual_txt != expected:
        return False, f"响应校验失败：{path}={actual_txt[:60]}（期望 {expected[:60]}）"
    return True, ""


def check_response(res: dict | None, success: dict | None) -> tuple[bool, str]:
    """基于 http_request 的统一返回结构执行成功判定。"""
    res = res if isinstance(res, dict) else {}
    return check_success(res.get("json"), success, text=res.get("text"),
                         status=res.get("status", 0),
                         truncated=bool(res.get("truncated")))


def extract_state_value(res: dict | None, state_source: str, state_path: str) -> Any:
    """按解析方式从响应中取状态值：json 路径 / 整段文本 / 正则（第一个捕获组）。"""
    res = res if isinstance(res, dict) else {}
    src = str(state_source or "json").strip().lower()
    path = str(state_path or "").strip()
    if src == "text":
        return str(res.get("text") or "").strip()
    if src == "regex":
        if not path:
            raise ValueError("状态回写正则表达式为空")
        body_txt = str(res.get("text") or "")
        try:
            m = re.search(path, body_txt, re.S)
        except re.error as exc:
            raise ValueError(f"状态回写正则表达式非法：{_safe_error(exc)}") from exc
        if not m:
            raise ValueError(f"响应中找不到匹配: {path}")
        val = m.group(1) if m.groups() else m.group(0)
        return "" if val is None else str(val).strip()
    if not path:
        raise ValueError("状态 JSON 路径为空")
    return extract_json_path(res.get("json"), path)


def parse_switch_remote(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    s = str(raw).strip().lower()
    if s in ("on", "true", "1", "yes", "open", "开"):
        return True
    if s in ("off", "false", "0", "no", "close", "关"):
        return False
    raise ValueError(f"无法识别的开关状态: {raw!r}")


def parse_number_remote(raw: Any) -> float:
    if isinstance(raw, bool):
        raise ValueError(f"无法识别的数值: {raw!r}")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无法识别的数值: {raw!r}") from exc
    if not math.isfinite(val):
        raise ValueError(f"无法识别的数值: {raw!r}")
    return val


def parse_select_remote(raw: Any, options: list[str]) -> str:
    s = str(raw)
    if s not in (options or []):
        raise ValueError(f"状态不在选项列表中: {raw!r}")
    return s


def parse_text_remote(raw: Any) -> str:
    if isinstance(raw, (dict, list)):
        return json.dumps(raw, ensure_ascii=False)
    if raw is None:
        return ""
    return str(raw)


async def http_request(hass: Any, method: str, url: str, headers: dict | None = None,
                       body: str | None = None, timeout: float = DEFAULT_TIMEOUT,
                       verify_ssl: bool = True) -> dict[str, Any]:
    """发送一次 HTTP 请求并返回统一结构（不抛异常）。

    返回：{ok, status, json, text, truncated, error, elapsed_ms}
    """
    started = time.monotonic()
    result: dict[str, Any] = {
        "ok": False, "status": 0, "json": None, "text": "",
        "truncated": False, "error": "", "elapsed_ms": 0,
    }
    try:
        ok_url, err_url = await hass.async_add_executor_job(_safe_outbound_url_any, url)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("[helper] 校验动作地址异常: %s", exc)
        result["error"] = "动作地址无法校验"
        return result
    if not ok_url:
        result["error"] = f"动作地址不可用：{err_url}"
        return result

    hdrs = {str(k): str(v) for k, v in (headers or {}).items() if str(k).strip()}
    data: bytes | None = None
    if body is not None:
        data = body.encode("utf-8")
        if not any(k.lower() == "content-type" for k in hdrs):
            hdrs["Content-Type"] = "application/json"
    try:
        import aiohttp as _aiohttp
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        session = async_get_clientsession(hass)
        async with session.request(
            method, url, headers=hdrs, data=data,
            timeout=_aiohttp.ClientTimeout(total=float(timeout)),
            allow_redirects=False, ssl=bool(verify_ssl),
        ) as resp:
            raw = await resp.content.read(RESPONSE_MAX_BYTES + 1)
            truncated = len(raw) > RESPONSE_MAX_BYTES
            text = raw[:RESPONSE_MAX_BYTES].decode("utf-8", "replace")
            parsed = None
            if text:
                try:
                    parsed = json.loads(text)
                except (json.JSONDecodeError, ValueError):
                    parsed = None
            ok = 200 <= int(resp.status) < 300
            result.update({
                "ok": ok,
                "status": int(resp.status),
                "json": parsed,
                "text": text,
                "truncated": truncated,
                "error": "" if ok else f"HTTP {resp.status}",
            })
    except asyncio.TimeoutError:
        result["error"] = "请求超时"
    except Exception as exc:  # noqa: BLE001
        ename = type(exc).__name__
        if ename == "ClientSSLError":
            result["error"] = "SSL 证书校验失败"
        elif ename in ("ClientConnectorError", "ClientConnectionError", "ClientError", "OSError") \
                or isinstance(exc, OSError):
            result["error"] = "无法连接动作地址"
        else:
            _LOGGER.warning("[helper] HTTP 动作执行异常 url=%s: %s", redact_url(url), exc)
            result["error"] = "请求失败"
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    if not result["ok"]:
        _LOGGER.warning("[helper] HTTP 动作失败 method=%s url=%s: %s",
                        method, redact_url(url), result["error"])
    return result


async def test_network_action(hass: Any, source_type: str, entity_id: str,
                              network: dict, test_value: Any = None,
                              existing: dict | None = None,
                              action_key: str | None = None,
                              action_value: Any = None) -> dict[str, Any]:
    """前端「测试发送」：按给定动作配置发一次 POST（不写实体状态），并返回成功判定结果。

    action_key: 指定测试哪一条请求体：on / off / press / default / value
    （不传时按 test_value 走正常动作匹配；value 时用 action_value 匹配特定值请求体）。
    """
    domain = NET_HELPER_DOMAINS.get(source_type)
    if not domain:
        return {"ok": False, "error": "不支持的辅助元素类型", "status": 0, "elapsed_ms": 0, "response": ""}
    try:
        cfg = normalize_network_config(network, source_type, domain, existing=existing,
                                       require_success=False)
    except ValueError as exc:
        return {"ok": False, "error": _safe_error(exc), "status": 0, "elapsed_ms": 0, "response": ""}
    err = await validate_network_endpoints(hass, cfg)
    if err:
        return {"ok": False, "error": err, "status": 0, "elapsed_ms": 0, "response": ""}

    raw_val = test_value
    if action_key == "value":
        raw_val = action_value
    if domain == "switch":
        if action_key in ("on", "off"):
            val = action_key == "on"
        else:
            val = str(raw_val).strip().lower() not in ("", "none", "off", "false", "0", "no")
    elif domain == "number":
        try:
            val = float(raw_val) if raw_val not in (None, "") else 0.0
        except (TypeError, ValueError):
            val = 0.0
    elif domain == "button":
        val = None
    else:
        val = "" if raw_val is None else str(raw_val)

    actions = cfg.get("actions") if isinstance(cfg.get("actions"), dict) else {}
    entry = None
    if action_key == "value":
        vals = actions.get("values") if isinstance(actions.get("values"), dict) else {}
        entry = vals.get(value_key(domain, val))
        if not entry:
            return {"ok": False, "error": f"未找到当值为「{action_value}」的特定请求体配置",
                    "status": 0, "elapsed_ms": 0, "response": ""}
    elif action_key in ("on", "off"):
        if domain != "switch":
            return {"ok": False, "error": "只有网络开关支持 on/off 请求体",
                    "status": 0, "elapsed_ms": 0, "response": ""}
        entry = actions.get(action_key)
    elif action_key == "press":
        if domain != "button":
            return {"ok": False, "error": "只有网络按钮支持按下请求体",
                    "status": 0, "elapsed_ms": 0, "response": ""}
        entry = actions.get("press")
    elif action_key == "default":
        entry = actions.get("default")
    elif action_key:
        return {"ok": False, "error": "不支持的动作测试类型", "status": 0, "elapsed_ms": 0, "response": ""}
    else:
        entry = action_entry_for(cfg, domain, val)
    if not entry:
        return {"ok": False, "error": "未找到对应的动作请求体配置", "status": 0, "elapsed_ms": 0, "response": ""}
    ctx = build_render_context(domain, None if domain == "button" else val,
                               entity_id=entity_id, entity_name=entity_id)
    try:
        rendered_url, rendered_headers, body = await _render_http_action(hass, cfg, entry, ctx)
    except ValueError as exc:
        return {"ok": False, "error": _safe_error(exc), "status": 0, "elapsed_ms": 0, "response": ""}
    res = await http_request(
        hass, "POST", rendered_url, rendered_headers, body,
        cfg.get("timeout", DEFAULT_TIMEOUT), cfg.get("verify_ssl", True),
    )
    preview = (res.get("text") or "")[:500]
    if not res.get("ok"):
        return {
            "ok": False, "status": res.get("status", 0),
            "elapsed_ms": res.get("elapsed_ms", 0), "response": preview,
            "error": res.get("error", ""),
        }
    ok_s, err_s = check_response(res, entry.get("success"))
    if not ok_s:
        return {
            "ok": False, "status": res.get("status", 0),
            "elapsed_ms": res.get("elapsed_ms", 0), "response": preview,
            "error": err_s,
        }
    return {
        "ok": True, "status": res.get("status", 0),
        "elapsed_ms": res.get("elapsed_ms", 0), "response": preview,
        "error": "",
    }


# =========================================================================== #
#  实体侧 Mixin：乐观更新 / 成功判定 / 回滚 / 状态回写 / 轮询
# =========================================================================== #
class HelperNetMixin:
    """给 switch/number/select/button/text 辅助元素提供可选 HTTP 动作绑定。"""

    _net_domain: str = ""
    _net_cfg: dict[str, Any] | None = None
    _net_seq: int = 0
    _net_inflight: int = 0
    _net_available: bool = True
    _net_last_error: str = ""
    _net_confirmed: Any = None
    _net_poll_fail_count: int = 0

    def _net_setup(self, network: dict | None = None) -> None:
        self._net_cfg = network or None
        self._net_seq = 0
        self._net_inflight = 0
        self._net_available = True
        self._net_last_error = ""
        self._net_poll_fail_count = 0
        self._net_confirmed = None

    def _net_sync_confirmed(self) -> None:
        if self._net_cfg is not None:
            try:
                self._net_confirmed = self._net_get_state_value()
            except Exception:  # noqa: BLE001
                self._net_confirmed = None

    def apply_network_config(self, network: dict | None) -> None:
        self._net_cfg = network or None
        self._net_seq += 1
        self._net_inflight = 0
        self._net_available = True
        self._net_last_error = ""
        self._net_poll_fail_count = 0
        if self._net_cfg is not None:
            self._net_confirmed = self._net_get_state_value()
        else:
            self._net_confirmed = None

    # ----- 子类按域覆写的状态读写/远端解析钩子 ----- #
    def _net_get_state_value(self) -> Any:  # pragma: no cover - 子类实现
        return None

    def _net_set_state_value(self, value: Any) -> None:  # pragma: no cover - 子类实现
        return None

    def _net_parse_remote(self, raw: Any) -> Any:  # pragma: no cover - 子类实现
        return None

    def _net_entity_name(self) -> str:
        try:
            name = getattr(self, "_attr_name", None)
            if not name:
                name = getattr(self, "name", None)
            if name:
                return str(name)
        except Exception:  # noqa: BLE001
            pass
        return str(getattr(self, "entity_id", "") or "")

    @property
    def available(self) -> bool:
        if self._net_cfg is not None and not self._net_available:
            return False
        return bool(getattr(self, "_attr_available", True))

    @property
    def extra_state_attributes(self):
        attrs = dict(getattr(self, "_attr_extra_state_attributes", None) or {})
        if self._net_cfg is not None and self._net_last_error:
            attrs["last_error"] = str(self._net_last_error)[:240]
        return attrs or None

    async def _net_do_action(self, new_value: Any, has_state: bool = True) -> bool:
        """执行一次外部动作：乐观更新 → POST → 响应成功判定 → 成功确认/回写，失败回滚。"""
        cfg = self._net_cfg
        if not cfg:
            if has_state:
                self._net_set_state_value(new_value)
                self.async_write_ha_state()
            return True
        self._net_seq += 1
        seq = self._net_seq
        if has_state:
            self._net_set_state_value(new_value)
        self.async_write_ha_state()
        self._net_inflight += 1
        try:
            domain = self._net_domain
            entry = action_entry_for(cfg, domain, new_value)
            if not entry:
                if seq == self._net_seq:
                    self._net_last_error = "未配置对应的动作请求体"
                    if has_state and self._net_confirmed is not None:
                        self._net_set_state_value(self._net_confirmed)
                    self.async_write_ha_state()
                return False
            ctx = build_render_context(
                domain, new_value, entity_id=str(getattr(self, "entity_id", "") or ""),
                entity_name=self._net_entity_name(),
            )
            try:
                rendered_url, rendered_headers, body = await _render_http_action(
                    self.hass, cfg, entry, ctx)
            except ValueError as exc:
                if seq == self._net_seq:
                    self._net_last_error = _safe_error(exc)
                    if has_state and self._net_confirmed is not None:
                        self._net_set_state_value(self._net_confirmed)
                    self.async_write_ha_state()
                return False
            res = await http_request(
                self.hass, "POST", rendered_url, rendered_headers,
                body, cfg.get("timeout", DEFAULT_TIMEOUT), cfg.get("verify_ssl", True),
            )
            if not res.get("ok"):
                if seq == self._net_seq:
                    self._net_last_error = res.get("error") or "动作请求失败"
                    if has_state and self._net_confirmed is not None:
                        self._net_set_state_value(self._net_confirmed)
                    self.async_write_ha_state()
                return False
            ok_s, err_s = check_response(res, entry.get("success"))
            if not ok_s:
                if seq == self._net_seq:
                    self._net_last_error = err_s or "响应成功判定失败"
                    if has_state and self._net_confirmed is not None:
                        self._net_set_state_value(self._net_confirmed)
                    self.async_write_ha_state()
                return False
            self._net_available = True
            self._net_poll_fail_count = 0
            final_value = new_value
            warn = ""
            state_source = str(entry.get("state_source") or "json").strip().lower()
            state_path = str(entry.get("state_path") or "").strip()
            if has_state and (state_path or state_source == "text"):
                try:
                    raw = extract_state_value(res, state_source, state_path)
                    final_value = self._net_parse_remote(raw)
                except Exception as exc:  # noqa: BLE001
                    warn = f"响应状态解析失败：{_safe_error(exc)}"
            if has_state:
                self._net_confirmed = final_value
            if seq == self._net_seq:
                self._net_last_error = warn
                if has_state:
                    self._net_set_state_value(final_value)
                self.async_write_ha_state()
            elif warn:
                _LOGGER.warning("[helper] %s 响应回写警告: %s",
                                getattr(self, "entity_id", "?"), warn)
            return True
        finally:
            self._net_inflight = max(0, self._net_inflight - 1)

    async def _net_poll_once(self) -> None:
        cfg = self._net_cfg
        if not cfg:
            return
        poll = cfg.get("poll") if isinstance(cfg.get("poll"), dict) else {}
        if not poll.get("enabled"):
            return
        if self._net_inflight > 0 or getattr(self, "hass", None) is None:
            return
        seq = self._net_seq
        threshold = int(poll.get("fail_threshold") or DEFAULT_POLL_FAIL_THRESHOLD)
        domain = self._net_domain
        cur_raw = None if domain == "button" else self._net_get_state_value()
        ctx = build_render_context(
            domain, cur_raw, entity_id=str(getattr(self, "entity_id", "") or ""),
            entity_name=self._net_entity_name(),
        )
        try:
            url = (await render_template(
                self.hass, poll.get("url") or cfg.get("url") or "", ctx)).strip()
            if not url:
                raise ValueError("轮询地址渲染结果为空")
            headers = await render_headers(self.hass, cfg.get("headers") or {}, ctx)
        except ValueError as exc:
            if seq != self._net_seq or self._net_inflight > 0:
                return
            self._net_poll_fail_count += 1
            self._net_last_error = f"同步模板渲染失败：{_safe_error(exc)}"
            if self._net_poll_fail_count >= threshold:
                self._net_available = False
            self.async_write_ha_state()
            return
        res = await http_request(
            self.hass, "GET", url, headers, None,
            cfg.get("timeout", DEFAULT_TIMEOUT), cfg.get("verify_ssl", True),
        )
        # 轮询期间发生了新的操作（或正在发请求）→ 丢弃本轮结果，避免覆盖新状态
        if self._net_inflight > 0 or seq != self._net_seq:
            return
        if not res.get("ok"):
            self._net_poll_fail_count += 1
            self._net_last_error = f"同步失败：{res.get('error') or '请求失败'}"
            if self._net_poll_fail_count >= threshold:
                self._net_available = False
            self.async_write_ha_state()
            return
        try:
            raw = extract_state_value(res, poll.get("state_source"), poll.get("state_path"))
            val = self._net_parse_remote(raw)
        except Exception as exc:  # noqa: BLE001
            self._net_poll_fail_count += 1
            self._net_last_error = f"同步状态解析失败：{_safe_error(exc)}"
            if self._net_poll_fail_count >= threshold:
                self._net_available = False
            self.async_write_ha_state()
            return
        self._net_poll_fail_count = 0
        self._net_available = True
        self._net_last_error = ""
        self._net_confirmed = val
        if val is not None:
            self._net_set_state_value(val)
        self.async_write_ha_state()


async def poll_due_helper_networks(hass: Any) -> None:
    """共享轮询调度：按各网络实体自己的间隔触发 GET 同步（5 秒 tick 调用一次）。"""
    from ...const import DOMAIN
    domain_data = hass.data.get(DOMAIN) or {}
    if domain_data.get("_helper_net_poll_busy"):
        return
    items = list(domain_data.get("helper_entities") or [])
    if not items:
        return
    domain_data["_helper_net_poll_busy"] = True
    try:
        bus = domain_data.setdefault("_helper_net_poll_bus", {})
        now = time.monotonic()
        due = []
        active: set[str] = set()
        for item in items:
            for ent in item.get("entities") or []:
                cfg = getattr(ent, "_net_cfg", None)
                poll = cfg.get("poll") if isinstance(cfg, dict) and isinstance(cfg.get("poll"), dict) else {}
                if not poll.get("enabled"):
                    continue
                eid = getattr(ent, "entity_id", "") or ""
                if not eid:
                    continue
                active.add(eid)
                interval = max(MIN_POLL_INTERVAL, int(poll.get("interval") or DEFAULT_POLL_INTERVAL))
                prev = float(bus.get(eid, 0.0) or 0.0)
                if now - prev >= interval:
                    bus[eid] = now
                    due.append(ent)
        for key in list(bus.keys()):
            if key not in active:
                bus.pop(key, None)
        for ent in due:
            try:
                await ent._net_poll_once()
            except Exception:  # noqa: BLE001
                _LOGGER.warning("[helper] 同步轮询异常 %s",
                                getattr(ent, "entity_id", "?"), exc_info=True)
    finally:
        domain_data["_helper_net_poll_busy"] = False
