"""数据库浏览页 HTTP 视图：页面壳 / 数据读写 / SQL 执行 / 建表改表清空 / 维护。"""
from __future__ import annotations

import html as _html
import json
import logging
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import (
    DOMAIN,
    TABLE_API_KEYS,
    TABLE_API_SETTINGS,
    TABLE_API_SOURCE_CONFIGS,
    TABLE_ATTR_TYPE_DEFS,
    TABLE_CUSTOM_ROUTES,
    TABLE_ENTITY_CONFIGS,
    TABLE_EXPORT_CONFIGS,
    TABLE_FILE_SOURCE_CONFIGS,
    TABLE_VACUUM_CONFIGS,
    TABLE_VACUUM_TYPE_DEFS,
    VERSION,
)
from ...core.api_base import (
    _BaseDBView,
    _assert_user_table,
    _check_remote_allowed,
    _get_client_ip,
    _is_internal_table,
    _is_safe_column_name,
    _safe_error,
    _safe_identifier,
    admin_password_is_default,
    ensure_security_storage,
    hash_api_key,
    verify_admin_session,
)
from ...core.security import auth_code as _ac
from ...core.security import settings_cache as _settings_cache
from ...core.security.http_auth import (
    _admin_auth_error,
    _login_lock_left,
    _verify_admin_password,
)
from ...core.utils.logger import get_logger as _log_local
from ..query.query_builder import _sql_literal

_LOGGER = logging.getLogger(__name__)

_SPLIT_DIR = Path(__file__).resolve().parent.parent.parent / "db_viewer"

# 管理页页面会话 Key（name='__db_viewer__'）保留策略：
# 每次加载管理页签发一枚新 Key，但不再删除其他仍打开的页面 Key（多标签/多端互踢修复），
# 仅按 TTL + 数量上限清理旧 Key。
_PAGE_KEY_KEEP = 8
_PAGE_KEY_TTL_HOURS = 24

def _compute_asset_version(split_dir: Path) -> str:
    """统计 db_viewer/ 下全部 .js/.css 的 mtime 与数量作为静态资源版本号（executor 中调用）。"""
    try:
        stamps = [
            f.stat().st_mtime_ns
            for f in split_dir.rglob("*")
            if f.is_file() and f.suffix.lower() in (".js", ".css")
        ]
        return "%x%x" % (max(stamps), len(stamps)) if stamps else "0"
    except OSError:
        return "0"


_DB_VIEWER_HTML_CACHE: str | None = None
_DB_VIEWER_HTML_STAMP: tuple | None = None


_LOGIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>登录 - HA数据统一存储系统</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{background:#1a1a2e;color:#eaeaea;font-family:-apple-system,sans-serif;display:flex;justify-content:center;align-items:center;min-height:100vh}
.card{background:#16213e;border:1px solid #0f3460;border-radius:12px;padding:32px 28px;width:380px;text-align:center}
.card h1{font-size:20px;color:#e94560;margin-bottom:8px}
.card p{font-size:13px;color:#a0a0b0;margin-bottom:20px}
.card input,.card select{width:100%;background:#0d1117;color:#eaeaea;border:1px solid #0f3460;border-radius:6px;padding:10px;font-size:14px;margin-bottom:12px}
.card input:focus,.card select:focus{outline:2px solid #e94560}
.card button{width:100%;background:#e94560;color:#fff;border:none;border-radius:6px;padding:10px;font-size:14px;cursor:pointer;margin-bottom:8px}
.card button:hover{background:#c73852}
.card button.skip{background:transparent;border:1px solid #0f3460;color:#a0a0b0}
.card button.skip:hover{background:#0f3460;color:#eaeaea}
.err{color:#e94560;font-size:12px;margin-bottom:8px}
.warn{color:#f0c674;font-size:12px;line-height:1.6;margin-bottom:14px;background:rgba(240,198,116,.08);border:1px solid rgba(240,198,116,.3);border-radius:6px;padding:8px 10px}
.ok{color:#3fb950;font-size:12px;line-height:1.6;margin-bottom:14px}
</style></head>
<body>
<div class="card">
<h1>HA数据统一存储系统</h1>
<p id="subtitle">管理面板</p>
<div class="err" id="err">{error}</div>

<form id="loginForm" method="post" action="/api/ha_data_store/db_viewer/login">
<input type="password" name="password" placeholder="管理员密码" autofocus>
<button type="submit">登 录</button>
<a href="javascript:void(0)" onclick="showReset()" style="font-size:12px;color:#a0a0b0;text-decoration:none">忘记密码？通过通知验证码重置</a>
</form>

<div id="resetBox" style="display:none">
<div class="warn">验证码将发送至已绑定的恢复通知设备（需先在首次改密后绑定）。</div>
<button type="button" onclick="sendResetCode()">发送验证码</button>
<input type="text" id="resetCode" placeholder="6 位验证码" maxlength="6" autocomplete="off">
<input type="password" id="resetNewPw" placeholder="新密码（至少 6 位）">
<input type="password" id="resetNewPw2" placeholder="确认新密码">
<button type="button" onclick="submitReset()">重置密码</button>
<button type="button" class="skip" onclick="location.href='/api/ha_data_store/db_viewer'">返回登录</button>
</div>

<form id="forceForm" style="display:none">
<div class="warn">当前仍使用默认口令 <b>admin</b>，首次登录必须修改后才能进入管理面板。</div>
<input type="password" id="oldPw" value="admin" placeholder="旧密码（admin）">
<input type="password" id="newPw" placeholder="新密码（至少 6 位）">
<input type="password" id="newPw2" placeholder="确认新密码">
<button type="button" onclick="submitForce()">修改密码并继续</button>
</form>

<div id="bindBox" style="display:none">
<div class="ok">✅ 管理员密码已修改。建议配置安全通知渠道，日后忘记密码或登录异常时可通过通知接收验证码。</div>
<select id="firstChannelType" onchange="onFirstChannelTypeChange()">
<option value="builtin">集成本身（ha_data_store.send_notification）</option>
<option value="entity">实体写入（text.* / input_text.*）</option>
<option value="service">其他通知服务（domain.service）</option>
</select>
<div id="firstBuiltinRow">
<select id="targetSel"><option value="">-- 选择通知设备 --</option></select>
</div>
<div id="firstCustomRow" style="display:none">
<label id="firstChannelLabel">通知渠道（domain.service）</label>
<div style="display:flex;align-items:center;gap:8px">
<input id="firstChannelTarget" oninput="onFirstChannelInput()" onblur="checkFirstChannelExists()" placeholder="例如 ha_harmony_pushkit.send_message" style="flex:1">
<span id="firstChannelCheck" style="white-space:nowrap;font-weight:600"></span>
</div>
<div id="firstDeviceRow" style="display:none;margin-top:8px">
<label>该渠道下的通知设备</label>
<select id="firstDeviceSel" onchange="onFirstDeviceSelChange()"><option value="">-- 选择通知设备 --</option></select>
<input id="firstDeviceCustom" placeholder="或手动填写设备标识" style="display:none;margin-top:8px">
</div>
</div>
<div id="first2faRow" style="margin-top:12px;border-top:1px solid #0f3460;padding-top:10px">
<label for="first2faSel">登录二次认证（仅新设备要求验证码）</label>
<select id="first2faSel">
<option value="0">暂不开启</option>
<option value="1">开启二次认证</option>
</select>
</div>
<button type="button" onclick="saveFirstSetup()">💾 保存设置并进入管理面板</button>
<button type="button" class="skip" onclick="location.href='/api/ha_data_store/db_viewer'">暂不绑定，进入管理面板</button>
</div>

<div id="twoFactorBox" style="display:none">
<div class="warn">检测到新设备登录，已向已绑定的恢复通知设备发送 6 位验证码。</div>
<input type="text" id="tfCode" placeholder="6 位验证码" maxlength="6" autocomplete="off">
<button type="button" onclick="submit2FA()">验证并登录</button>
<button type="button" class="skip" onclick="location.href='/api/ha_data_store/db_viewer'">返回登录</button>
</div>
</div>
<script>
const _qs = new URLSearchParams(location.search);
const _err = document.getElementById('err');
if (_qs.get('must_change') === '1') {
  document.getElementById('loginForm').style.display = 'none';
  document.getElementById('forceForm').style.display = '';
  document.getElementById('subtitle').textContent = '首次使用 · 必须修改默认密码';
} else if (_qs.get('two_factor') === '1') {
  document.getElementById('loginForm').style.display = 'none';
  document.getElementById('twoFactorBox').style.display = '';
  document.getElementById('subtitle').textContent = '二次认证 · 新设备登录验证';
}
function showReset() {
  document.getElementById('loginForm').style.display = 'none';
  document.getElementById('resetBox').style.display = '';
  document.getElementById('subtitle').textContent = '找回密码 · 通知验证码';
  _err.textContent = '';
}
async function sendResetCode() {
  _err.textContent = '';
  try {
    const r = await fetch('/api/ha_data_store/admin/reset_code', {method: 'POST'});
    const j = await r.json();
    _err.style.color = j.success ? '#3fb950' : '#e94560';
    _err.textContent = j.success ? (j.message || '验证码已发送') : (j.error || '发送失败');
  } catch (e) { _err.style.color = '#e94560'; _err.textContent = '请求失败：' + e; }
}
async function submitReset() {
  const code = document.getElementById('resetCode').value.trim();
  const p1 = document.getElementById('resetNewPw').value;
  const p2 = document.getElementById('resetNewPw2').value;
  if (p1.length < 6) { _err.style.color = '#e94560'; _err.textContent = '新密码至少 6 位'; return; }
  if (p1 !== p2) { _err.style.color = '#e94560'; _err.textContent = '两次输入的新密码不一致'; return; }
  try {
    const r = await fetch('/api/ha_data_store/admin/reset_password', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({code: code, new_password: p1})
    });
    const j = await r.json();
    if (!j.success) { _err.style.color = '#e94560'; _err.textContent = j.error || '重置失败'; return; }
    location.href = '/api/ha_data_store/db_viewer';
  } catch (e) { _err.style.color = '#e94560'; _err.textContent = '请求失败：' + e; }
}
async function submit2FA() {
  const code = document.getElementById('tfCode').value.trim();
  if (code.length !== 6) { _err.style.color = '#e94560'; _err.textContent = '请输入 6 位验证码'; return; }
  try {
    const r = await fetch('/api/ha_data_store/admin/verify_2fa_login', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({code: code})
    });
    const j = await r.json();
    if (!j.success) { _err.style.color = '#e94560'; _err.textContent = j.error || '验证失败'; return; }
    location.href = '/api/ha_data_store/db_viewer';
  } catch (e) { _err.style.color = '#e94560'; _err.textContent = '请求失败：' + e; }
}
async function submitForce() {
  const oldPw = document.getElementById('oldPw').value;
  const newPw = document.getElementById('newPw').value;
  const newPw2 = document.getElementById('newPw2').value;
  if (newPw.length < 6) { _err.textContent = '新密码至少 6 位'; return; }
  if (newPw !== newPw2) { _err.textContent = '两次输入的新密码不一致'; return; }
  _err.textContent = '';
  try {
    const r = await fetch('/api/ha_data_store/admin/force_password', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({old_password: oldPw, new_password: newPw})
    });
    const j = await r.json();
    if (!j.success) { _err.textContent = j.error || '修改失败'; return; }
    // 改密成功已拿到正式 cookie：就在本页切到「建议绑定恢复设备」，可跳过
    document.getElementById('forceForm').style.display = 'none';
    document.getElementById('bindBox').style.display = '';
    document.getElementById('subtitle').textContent = '安全设置 · 建议绑定恢复通知设备';
    _err.style.color = '#e94560';
    _err.textContent = '';
    loadTargets();
  } catch (e) { _err.textContent = '请求失败：' + e; }
}
async function loadTargets() {
  try {
    const r = await fetch('/api/ha_data_store/admin/notify_target');
    const j = await r.json();
    const sel = document.getElementById('targetSel');
    if (!j.success) { _err.textContent = j.error || '加载设备失败'; return; }
    const devSel = document.getElementById('firstDeviceSel');
    (j.targets || []).forEach(function (t) {
      const o = document.createElement('option');
      o.value = t.service;
      const isCur = t.service === j.current;
      o.textContent = (t.name || t.service) + '（' + t.service + '）' + (isCur ? ' · ✅ 当前绑定' : '');
      if (isCur) o.selected = true;
      sel.appendChild(o);
    });
    if (!(j.targets || []).length) {
      _err.textContent = '未检测到可用的手机通知设备，可先跳过，配置好通知设备后再绑定';
    }
    // 同时加载已配置的安全通知渠道与全部 notify.* 设备
    try {
      const sr = await fetch('/api/ha_data_store/admin/security');
      const sj = await sr.json();
      if (sj.success) {
        if (devSel) {
          const devices = sj.notify_devices || j.targets || [];
          devSel.innerHTML = '';
          const addOpt = function (val, text) {
            const o = document.createElement('option');
            o.value = val; o.textContent = text;
            devSel.appendChild(o);
          };
          addOpt('', '-- 选择通知设备 --');
          devices.forEach(function (t) {
            const s = String(t.service || '');
            addOpt(s, String(t.name || s) + '（' + s + '）');
          });
          addOpt('__custom__', '✏️ 手动填写设备标识');
        }
        const ch = (sj.notify_channels && sj.notify_channels[0])
          || {type: 'builtin', target: '', device: ''};
        const fs = document.getElementById('first2faSel');
        if (fs) fs.value = sj.two_factor_enabled ? '1' : '0';
        const ct = document.getElementById('firstChannelType');
        if (ct) ct.value = ch.type || 'builtin';
        const inp = document.getElementById('firstChannelTarget');
        if (inp) inp.value = ch.target || '';
        const ds = document.getElementById('firstDeviceSel');
        const dc = document.getElementById('firstDeviceCustom');
        if (ds && ch.device) {
          const has = Array.prototype.some.call(ds.options, function (o) { return o.value === ch.device; });
          if (has) ds.value = ch.device;
          else if (dc) { ds.value = '__custom__'; dc.value = ch.device; }
        }
      }
    } catch (e) { /* 渠道配置加载失败不阻塞 */ }
    onFirstChannelTypeChange();
  } catch (e) { _err.textContent = '加载设备失败：' + e; }
}
function onFirstChannelTypeChange() {
  const t = (document.getElementById('firstChannelType') || {}).value || 'builtin';
  const b = document.getElementById('firstBuiltinRow');
  const c = document.getElementById('firstCustomRow');
  const dr = document.getElementById('firstDeviceRow');
  const lbl = document.getElementById('firstChannelLabel');
  const inp = document.getElementById('firstChannelTarget');
  const chk = document.getElementById('firstChannelCheck');
  if (b) b.style.display = t === 'builtin' ? '' : 'none';
  if (c) c.style.display = t === 'builtin' ? 'none' : '';
  if (dr) dr.style.display = t === 'service' ? '' : 'none';
  if (lbl) lbl.textContent = t === 'entity' ? '实体 ID（text.* / input_text.*）' : '通知渠道（domain.service）';
  if (inp) inp.placeholder = t === 'entity' ? '例如 text.clawbot_send_message' : '例如 ha_harmony_pushkit.send_message';
  if (chk && t !== 'service') { chk.textContent = ''; chk.style.color = ''; }
  if (t !== 'builtin' && _err.textContent.indexOf('未检测到可用的手机通知设备') >= 0) _err.textContent = '';
  onFirstDeviceSelChange();
  return checkFirstChannelExists();
}
function onFirstChannelInput() {
  clearTimeout(window.__hdsFirstCheckTimer);
  window.__hdsFirstCheckTimer = setTimeout(checkFirstChannelExists, 350);
}
async function checkFirstChannelExists() {
  const t = (document.getElementById('firstChannelType') || {}).value || 'builtin';
  const el = document.getElementById('firstChannelCheck');
  const v = ((document.getElementById('firstChannelTarget') || {}).value || '').trim();
  if (!el) return;
  if (t !== 'service' || !v) { el.textContent = ''; el.style.color = ''; return; }
  const seq = (window.__hdsFirstCheckSeq || 0) + 1;
  window.__hdsFirstCheckSeq = seq;
  try {
    const r = await fetch('/api/ha_data_store/admin/security?check_channel=' + encodeURIComponent(v));
    const j = await r.json();
    if (seq !== window.__hdsFirstCheckSeq) return;
    if (!j.success) { el.textContent = ''; return; }
    if (j.exists) { el.textContent = '✔'; el.style.color = '#3fb950'; }
    else { el.textContent = '没有该渠道'; el.style.color = '#e94560'; }
  } catch (e) { /* 校验失败不阻塞输入 */ }
}
function onFirstDeviceSelChange() {
  const v = (document.getElementById('firstDeviceSel') || {}).value || '';
  const dc = document.getElementById('firstDeviceCustom');
  if (dc) dc.style.display = v === '__custom__' ? '' : 'none';
}
async function _saveFirstChannel() {
  const t = (document.getElementById('firstChannelType') || {}).value || 'builtin';
  const target = ((document.getElementById('firstChannelTarget') || {}).value || '').trim();
  if (!target) { _err.style.color = '#e94560'; _err.textContent = '请填写通知目标'; return false; }
  const dv = (document.getElementById('firstDeviceSel') || {}).value || '';
  const device = t !== 'service' ? '' : (dv === '__custom__'
    ? ((document.getElementById('firstDeviceCustom') || {}).value || '').trim() : dv);
  try {
    const r = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: 'set_notify_channel', channel_type: t, target: target, device: device,
                            admin_password: document.getElementById('newPw').value})
    });
    const j = await r.json();
    if (!j.success) { _err.style.color = '#e94560'; _err.textContent = j.error || '保存失败'; return false; }
    return true;
  } catch (e) { _err.style.color = '#e94560'; _err.textContent = '请求失败：' + e; return false; }
}
async function _saveFirstTarget() {
  const target = (document.getElementById('targetSel') || {}).value || '';
  if (!target) { _err.textContent = '请先选择一台通知设备'; return false; }
  try {
    const r = await fetch('/api/ha_data_store/admin/notify_target', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({target: target, admin_password: document.getElementById('newPw').value})
    });
    const j = await r.json();
    if (!j.success) { _err.textContent = j.error || '绑定失败'; return false; }
    return true;
  } catch (e) { _err.textContent = '请求失败：' + e; return false; }
}
async function saveFirstSetup() {
  const t = (document.getElementById('firstChannelType') || {}).value || 'builtin';
  let ok = true;
  if (t === 'builtin') {
    const sel = document.getElementById('targetSel');
    if (sel && sel.value) ok = await _saveFirstTarget();
  } else {
    const inp = document.getElementById('firstChannelTarget');
    if (inp && inp.value.trim()) ok = await _saveFirstChannel();
  }
  if (!ok) return;
  const on = (document.getElementById('first2faSel') || {}).value === '1';
  try {
    const r = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: 'set_2fa', enabled: on,
                            admin_password: (document.getElementById('newPw') || {}).value || ''})
    });
    const j = await r.json();
    if (!j.success) { _err.style.color = '#e94560'; _err.textContent = j.error || '保存失败'; return; }
    location.href = '/api/ha_data_store/db_viewer';
  } catch (e) { _err.style.color = '#e94560'; _err.textContent = '请求失败：' + e; }
}
</script>
</body></html>"""


async def _load_db_viewer_html(hass: HomeAssistant) -> str:
    """从同目录下的 db_viewer.html 读取页面内容。

    带缓存但会检查文件 mtime/size：修改 HTML（布局/样式）后刷新页面即可生效，
    无需重启 HA；读取失败时若有旧缓存则继续使用旧内容。
    """
    global _DB_VIEWER_HTML_CACHE, _DB_VIEWER_HTML_STAMP
    html_path = _SPLIT_DIR / "index.html"

    def _read_with_stamp():
        st = html_path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        if _DB_VIEWER_HTML_CACHE is not None and _DB_VIEWER_HTML_STAMP == stamp:
            return None  # 文件未变化，沿用缓存
        return html_path.read_text(encoding="utf-8"), stamp

    try:
        res = await hass.async_add_executor_job(_read_with_stamp)
    except Exception as exc:  # 文件缺失/读取失败
        _LOGGER.error("[HDS] 读取 db_viewer.html 失败: %s", exc)
        return _DB_VIEWER_HTML_CACHE or "<html><body>db_viewer.html 读取失败</body></html>"

    if res is None:
        return _DB_VIEWER_HTML_CACHE
    _DB_VIEWER_HTML_CACHE, _DB_VIEWER_HTML_STAMP = res
    return _DB_VIEWER_HTML_CACHE


def _sqlite_version_ge(major: int, minor: int, patch: int) -> bool:
    """检查 sqlite3 运行时版本是否 >= 指定版本。"""
    parts = sqlite3.sqlite_version.split(".")
    try:
        nums = [int(x) for x in parts]
    except ValueError:
        return False
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2]) >= (major, minor, patch)


class CreateTableView(_BaseDBView):
    """新建数据表（可视化建表）。受「数据库修改」开关控制，表/字段白名单校验。"""

    url = "/api/ha_data_store/create_table"
    perm_group = "db_edit"
    name = "api:ha_data_store:create_table"

    _ALLOWED_TYPES = {
        "TEXT", "INTEGER", "REAL", "BLOB", "NUMERIC", "BOOLEAN", "DATE", "DATETIME",
    }

    @staticmethod
    def _valid_identifier(name: str) -> bool:
        if not name:
            return False
        return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name))

    @staticmethod
    def _type_default_literal(col_type: str, default) -> str | None:
        """把用户填写的默认值转换为安全的 DEFAULT 子句内容；无法转换返回 None（表示无默认）。"""
        if default is None or default == "":
            return None
        text = str(default).strip()
        upper = col_type.upper()
        # 允许 SQLite 表达式/内置关键字形式的默认值（管理员自定义）
        if re.fullmatch(r"(CURRENT_TIMESTAMP|CURRENT_DATE|CURRENT_TIME|NULL)", text, re.IGNORECASE):
            return text.upper()
        if upper in ("TEXT", "DATE", "DATETIME"):
            return _sql_literal(text)
        if upper in ("INTEGER", "BOOLEAN"):
            if not re.fullmatch(r"-?\d+", text):
                raise ValueError(f"字段类型 {upper} 的默认值必须是整数，收到 '{default}'")
            return text
        if upper == "REAL" or upper == "NUMERIC":
            try:
                float(text)
            except ValueError:
                raise ValueError(f"字段类型 {upper} 的默认值必须是数字，收到 '{default}'")
            return text
        raise ValueError(f"字段类型 {upper} 不支持默认值")

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        table = str(body.get("table") or "").strip()
        columns = body.get("columns") or []
        auto_id = bool(body.get("auto_id", False))

        if not table:
            return self.json({"success": False, "error": "表名不能为空"}, status_code=400)
        if not self._valid_identifier(table):
            return self.json({"success": False, "error": "表名只能包含英文字母/数字/下划线，且不能以数字开头"}, status_code=400)
        if table.lower().startswith("sqlite_"):
            return self.json({"success": False, "error": "sqlite_ 前缀为系统保留，不能用于自定义表"}, status_code=400)
        if not isinstance(columns, list) or not columns:
            return self.json({"success": False, "error": "至少需要一个字段"}, status_code=400)

        # 规范化 + 校验字段
        norm = []
        seen_names = set()
        if auto_id:
            norm.append({"name": "id", "type": "INTEGER", "pk": True, "default": None, "autoincr": True})
            seen_names.add("id")
        for col in columns:
            if not isinstance(col, dict):
                return self.json({"success": False, "error": "字段定义格式错误"}, status_code=400)
            name = str(col.get("name") or "").strip()
            col_type = str(col.get("type") or "").strip().upper()
            pk = bool(col.get("pk", False))
            if not name:
                return self.json({"success": False, "error": "存在未命名的字段"}, status_code=400)
            if not _is_safe_column_name(name):
                return self.json({"success": False, "error": f"字段名 '{name}' 非法，支持中文/字母/数字/下划线且不能以数字开头"}, status_code=400)
            if name in seen_names:
                return self.json({"success": False, "error": f"字段名 '{name}' 重复"}, status_code=400)
            seen_names.add(name)
            base_type = col_type.split("(")[0].strip()
            if base_type not in self._ALLOWED_TYPES:
                return self.json({"success": False, "error": f"不允许的字段类型 '{col_type}'"}, status_code=400)
            if col_type != base_type and not re.fullmatch(
                    r"[A-Za-z]+\(\s*\d+(\s*,\s*\d+)?\s*\)", col_type):
                return self.json({"success": False, "error": f"不允许的字段类型 '{col_type}'"}, status_code=400)
            if pk:
                if base_type != "INTEGER":
                    return self.json({"success": False, "error": f"主键字段 '{name}' 必须为 INTEGER 类型"}, status_code=400)
                if any(c["pk"] for c in norm):
                    return self.json({"success": False, "error": "只能设置一个主键字段"}, status_code=400)
            if auto_id and name == "id":
                return self.json({"success": False, "error": "已选择附加自增主键 id，请勿重复添加 id 字段"}, status_code=400)
            norm.append({"name": name, "type": col_type, "pk": pk, "default": col.get("default")})

        # 构造 CREATE TABLE
        try:
            col_defs = []
            for c in norm:
                ddl = f"[{c['name']}] {c['type']}"
                if c.get("autoincr"):
                    ddl += " PRIMARY KEY AUTOINCREMENT"
                elif c["pk"]:
                    ddl += " PRIMARY KEY"
                d = self._type_default_literal(c["type"].split("(")[0], c.get("default"))
                if d:
                    ddl += f" DEFAULT {d}"
                col_defs.append(ddl)
            create_sql = "CREATE TABLE [" + table + "] (\n    " + ",\n    ".join(col_defs) + "\n);"
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)

        def _create() -> None:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                exists = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name = ?", (table,)
                ).fetchone()
                if exists:
                    raise ValueError(f"表 '{table}' 已存在")
                conn.execute(create_sql)
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _create)
            return self.json({"success": True, "message": f"表 '{table}' 创建成功", "table": table})
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("新建表失败")
            return self.json({"success": False, "error": "服务器内部错误：" + _safe_error(exc)}, status_code=500)


class DBViewerDataView(_BaseDBView):
    """数据库浏览器数据 API：返回表列表、分页数据。"""

    url = "/api/ha_data_store/db_viewer/data"
    perm_group = "db_viewer"
    name = "api:ha_data_store:db_viewer_data"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        db_path = self._db_path
        table = request.query.get("table", "").strip()
        try:
            page = int(request.query.get("page", "1").strip())
            if page < 1:
                page = 1
        except ValueError:
            page = 1

        order_by = request.query.get("order_by", "").strip()
        order_dir = request.query.get("order_dir", "DESC").strip().upper()
        if order_dir not in ("ASC", "DESC"):
            order_dir = "DESC"

        filter_raw = request.query.get("filter", "").strip()

        per_page = 100

        def _query() -> dict:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row

                # 获取可浏览表名（内部配置/密钥表不对 API Key 暴露）
                cursor = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                )
                tables = [row[0] for row in cursor.fetchall() if not _is_internal_table(row[0])]

                result: dict[str, Any] = {"tables": tables}

                if table and _is_internal_table(table):
                    result["error"] = "内部表不允许通过数据库浏览器访问"
                    return result
                if not table or table not in tables:
                    return result

                # 获取列名（构建安全白名单）
                cursor = conn.execute(f'PRAGMA table_info("{table}")')
                table_info_rows = cursor.fetchall()
                columns = [row[1] for row in table_info_rows]
                safe_cols = set(columns)

                # 解析筛选条件
                filter_conditions: list[str] = []
                filter_params: list = []
                if filter_raw:
                    try:
                        filters = json.loads(filter_raw)
                    except (json.JSONDecodeError, TypeError):
                        filters = []

                    for f in filters:
                        col = f.get("col", "")
                        op = f.get("op", "eq")
                        val = f.get("val", "")
                        if col not in safe_cols:
                            continue

                        qn = f'"{col}"'
                        if op == "eq":
                            filter_conditions.append(f"{qn} = ?")
                            filter_params.append(val)
                        elif op == "neq":
                            filter_conditions.append(f"{qn} != ?")
                            filter_params.append(val)
                        elif op == "contains":
                            filter_conditions.append(f"{qn} LIKE ?")
                            filter_params.append(f"%{val}%")
                        elif op == "gt":
                            filter_conditions.append(f"{qn} > ?")
                            filter_params.append(val)
                        elif op == "lt":
                            filter_conditions.append(f"{qn} < ?")
                            filter_params.append(val)
                        elif op == "gte":
                            filter_conditions.append(f"{qn} >= ?")
                            filter_params.append(val)
                        elif op == "lte":
                            filter_conditions.append(f"{qn} <= ?")
                            filter_params.append(val)
                        elif op == "null":
                            filter_conditions.append(f"{qn} IS NULL")
                        elif op == "notnull":
                            filter_conditions.append(f"{qn} IS NOT NULL")
                            # 忽略其他未知操作符

                filter_clause = (" AND ".join(filter_conditions)) if filter_conditions else "1=1"

                # 获取总行数和筛选后行数
                cursor = conn.execute(f'SELECT COUNT(*) FROM "{table}"')
                total_count = cursor.fetchone()[0]

                if filter_conditions:
                    cursor = conn.execute(
                        f'SELECT COUNT(*) FROM "{table}" WHERE {filter_clause}',
                        filter_params,
                    )
                    filtered_count = cursor.fetchone()[0]
                else:
                    filtered_count = total_count

                # 确定排序字段和方向
                final_order_by = order_by
                final_order_dir = order_dir

                # 默认排序：attr_* 表优先按 key_field DESC，否则按 rowid DESC
                if not final_order_by and table.startswith("attr_") and table != TABLE_ATTR_TYPE_DEFS:
                    type_name = table[5:]  # 去掉 "attr_" 前缀
                    row = conn.execute(
                        f"SELECT key_field FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?",
                        (type_name,),
                    ).fetchone()
                    if row and row[0] and row[0] in safe_cols:
                        final_order_by = row[0]
                        final_order_dir = "DESC"

                # 校验排序字段
                if final_order_by and final_order_by in safe_cols:
                    order_clause = f'ORDER BY "{final_order_by}" {final_order_dir}'
                else:
                    final_order_by = ""
                    final_order_dir = ""
                    order_clause = "ORDER BY rowid DESC"

                # 分页查询
                offset = (page - 1) * per_page
                cursor = conn.execute(
                    f'SELECT rowid AS _rowid, * FROM "{table}" '
                    f'WHERE {filter_clause} {order_clause} LIMIT ? OFFSET ?',
                    (*filter_params, per_page, offset),
                )
                rows = [dict(row) for row in cursor.fetchall()]

                total_pages = (filtered_count + per_page - 1) // per_page if filtered_count > 0 else 1

                result["table"] = table
                result["columns"] = columns
                result["rows"] = rows
                result["page"] = page
                result["total_pages"] = total_pages
                result["total_count"] = total_count
                result["filtered_count"] = filtered_count
                result["order_by"] = final_order_by
                result["order_dir"] = final_order_dir

                return result
            finally:
                conn.close()

        try:
            hass: HomeAssistant = request.app["hass"]
            if (resp := self._check_api_enabled(request)):
                return resp
            if (resp := self._check_db_viewer_enabled(hass)):
                return resp
            data = await self._exec_in_executor(hass, _query)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            _LOGGER.exception("数据库浏览器查询失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class DBViewerUpdateView(_BaseDBView):
    """数据库浏览器单元格更新 API。"""

    url = "/api/ha_data_store/db_viewer/update"
    perm_group = "db_edit"
    name = "api:ha_data_store:db_viewer_update"

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        table = body.get("table", "").strip()
        try:
            row_id = int(body.get("row_id", 0))
        except (ValueError, TypeError):
            return self.json({"success": False, "error": "row_id 无效"}, status_code=400)
        column = body.get("column", "").strip()
        value = body.get("value")

        if not table or not column or row_id <= 0:
            return self.json({"success": False, "error": "缺少 table / row_id / column 参数"}, status_code=400)
        if _is_internal_table(table):
            return self.json({"success": False, "error": "内部表不允许通过数据库浏览器修改"}, status_code=400)

        # NULL 特殊处理：value 为 None 或空字符串时设为 None
        if value is None:
            value = None
        elif isinstance(value, str):
            value = value.strip()
            if value == "" and column == "state_attr":
                value = '[]'  # state_attr 是 NOT NULL，空值用空数组代替

        # state_attr 是 NOT NULL 列，null 要转为空数组
        if value is None and column == "state_attr":
            value = '[]'

        def _update() -> None:
            conn = sqlite3.connect(db_path, timeout=30)
            local_log = _log_local()
            try:
                # 安全校验：表名必须在 sqlite_master 中
                tables = [r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )]
                if table not in tables:
                    raise ValueError(f"表 '{table}' 不存在")

                # 安全校验：列名必须在表结构中
                cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
                if column not in cols:
                    raise ValueError(f"列 '{column}' 不存在于表 '{table}' 中")

                # 读取旧值
                old_row = conn.execute(
                    f'SELECT "{column}" FROM "{table}" WHERE rowid = ?', (row_id,)
                ).fetchone()
                old_value = old_row[0] if old_row else None

                # 执行参数化 UPDATE
                conn.execute(
                    f'UPDATE "{table}" SET "{column}" = ? WHERE rowid = ?',
                    (value, row_id),
                )
                conn.commit()

                if local_log:
                    local_log.warning(
                        "[db_edit] 单元格修改 table=%s rowid=%d column=%s old=%s new=%s",
                        table, row_id, column, old_value, value,
                    )
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _update)
            return self.json({"success": True, "message": f"{table}.{column} 已更新"})
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("数据库更新失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        """DELETE /api/ha_data_store/db_viewer/update?table=xxx&row_id=123 → 删除整行。
           也支持批量删除: ?table=xxx&row_ids=1,2,3"""
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp

        table = request.query.get("table", "").strip()
        row_ids_str = request.query.get("row_ids", "").strip()

        if not table:
            return self.json({"success": False, "error": "缺少 table 参数"}, status_code=400)

        # 统一内部表/核心表门禁（大小写不敏感）
        try:
            _assert_user_table(table)
        except ValueError as exc:
            return self.json(
                {"success": False, "error": f"核心配置表 '{table}' 不允许通过数据库浏览器删除，请使用系统配置页面操作"},
                status_code=400,
            )

        # 批量删除模式
        if row_ids_str:
            try:
                row_ids = [int(x.strip()) for x in row_ids_str.split(",") if x.strip()]
            except (ValueError, TypeError):
                return self.json({"success": False, "error": "row_ids 格式无效"}, status_code=400)

            if not row_ids:
                return self.json({"success": False, "error": "row_ids 为空"}, status_code=400)

            def _batch_delete() -> int:
                conn = sqlite3.connect(db_path, timeout=30)
                local_log = _log_local()
                deleted = 0
                try:
                    tables = [r[0] for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )]
                    if table not in tables:
                        raise ValueError(f"表 '{table}' 不存在")

                    conn.row_factory = sqlite3.Row
                    placeholders = ",".join("?" for _ in row_ids)
                    conn.execute(
                        f'DELETE FROM "{table}" WHERE rowid IN ({placeholders})',
                        row_ids,
                    )
                    deleted = conn.total_changes
                    conn.commit()

                    if local_log:
                        local_log.warning(
                            "[db_edit] 批量删除 table=%s rowids=%s count=%d",
                            table, str(row_ids)[:200], deleted,
                        )
                finally:
                    conn.close()
                return deleted

            try:
                deleted_count = await self._exec_in_executor(hass, _batch_delete)
                return self.json({
                    "success": True,
                    "deleted_count": deleted_count,
                    "message": f"已批量删除 {deleted_count} 行",
                })
            except ValueError as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
            except Exception as exc:
                _LOGGER.exception("数据库批量删除失败")
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        # 单行删除模式
        try:
            row_id = int(request.query.get("row_id", "0"))
        except (ValueError, TypeError):
            return self.json({"success": False, "error": "row_id 无效"}, status_code=400)

        if row_id <= 0:
            return self.json({"success": False, "error": "缺少 row_id 参数"}, status_code=400)

        def _delete() -> None:
            conn = sqlite3.connect(db_path, timeout=30)
            local_log = _log_local()
            try:
                tables = [r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )]
                if table not in tables:
                    raise ValueError(f"表 '{table}' 不存在")

                # 读取整行数据用于日志记录
                conn.row_factory = sqlite3.Row
                old_row = conn.execute(
                    f'SELECT * FROM "{table}" WHERE rowid = ?', (row_id,)
                ).fetchone()
                row_preview = ""
                if old_row:
                    row_preview = str(dict(old_row))[:200]

                conn.execute(f'DELETE FROM "{table}" WHERE rowid = ?', (row_id,))
                conn.commit()

                if local_log:
                    local_log.warning(
                        "[db_edit] 整行删除 table=%s rowid=%d data=%s",
                        table, row_id, row_preview or "(空)",
                    )
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _delete)
            return self.json({"success": True, "message": f"已删除 {table} 中 rowid={row_id} 的行"})
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("数据库行删除失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


_CALC_PROTECTED_EXACT = {
    "custom_routes", "push_targets", "entity_groups", "entity_group_members",
}


def _calc_is_protected_table(table: str) -> bool:
    """批量计算禁止修改的核心/内部表（与前端 calcIsProtected 口径一致）。"""
    if not table or _is_internal_table(table):
        return True
    low = table.lower()
    if low.startswith(("api_", "sqlite_", "_sqlite_")):
        return True
    if low.endswith(("_configs", "_type_defs")):
        return True
    return low in _CALC_PROTECTED_EXACT


def _sqlite_regexp(pattern: Any, value: Any) -> int:
    """SQLite 自定义 REGEXP 函数（X REGEXP Y → regexp(Y, X)）。

    用户正则经 calc_engine.compile_safe_regex 校验（长度 / 嵌套量词 / 合法性）后才执行，
    不合规或非法正则在 SQL 层按"不匹配"处理（防 ReDoS 阻塞线程池）。
    """
    if value is None:
        return 0
    from . import calc_engine as _ce
    compiled = _ce.compile_safe_regex(pattern)
    if compiled is None:
        return 0
    return 1 if compiled.search(str(value)) else 0


class DBViewerBatchUpdateView(_BaseDBView):
    """🧮 批量计算服务端执行：按条件一次性 UPDATE（支持多字段/表达式/跨表取值/旧值备份）。"""

    url = "/api/ha_data_store/db_viewer/batch_update"
    perm_group = "db_edit"
    name = "api:ha_data_store:db_viewer_batch_update"
    _BACKUP_MAX_ROWS = 200000

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        table = str(body.get("table") or "").strip()
        if not table:
            return self.json({"success": False, "error": "缺少 table 参数"}, status_code=400)
        if _calc_is_protected_table(table):
            return self.json({"success": False, "error": "该表受保护，不允许批量计算"}, status_code=400)

        raw_assign = body.get("assignments")
        if not isinstance(raw_assign, list) or not raw_assign:
            if body.get("target"):
                raw_assign = [{
                    "target": body.get("target"),
                    "value_mode": body.get("value_mode"),
                    "value": body.get("value"),
                    "value_field": body.get("value_field"),
                    "expr": body.get("expr"),
                }]
        assignments = [a for a in (raw_assign or []) if isinstance(a, dict)]
        if not assignments:
            return self.json({"success": False, "error": "缺少 assignments 参数"}, status_code=400)

        policy = str(body.get("policy") or "overwrite").strip()
        if policy not in ("overwrite", "only_empty"):
            return self.json({"success": False, "error": "不支持的写入方式"}, status_code=400)
        scope = str(body.get("scope") or "all").strip()
        if scope not in ("selected", "filtered", "all"):
            return self.json({"success": False, "error": "不支持的处理范围"}, status_code=400)
        join = str(body.get("join") or "all").strip()
        conditions = body.get("conditions") if isinstance(body.get("conditions"), list) else []
        backup_on = bool(body.get("backup", True))
        created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        def _exec() -> dict:
            from ...core.utils.db_util import open_db
            from . import calc_engine as ce
            conn = open_db(db_path, timeout=30)
            try:
                conn.create_function("REGEXP", 2, _sqlite_regexp)
                tables = [r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")]
                if table not in tables:
                    raise ValueError(f"表 '{table}' 不存在")
                cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
                colset = set(cols)

                # ---- WHERE：处理范围 ----
                where: list[str] = []
                where_params: list[Any] = []
                if scope == "selected":
                    raw_ids = body.get("row_ids") or []
                    if not isinstance(raw_ids, list):
                        raw_ids = []
                    ids: list[int] = []
                    for x in raw_ids[:10000]:
                        try:
                            i = int(x)
                            if i > 0:
                                ids.append(i)
                        except (TypeError, ValueError):
                            continue
                    if not ids:
                        raise ValueError("已勾选的行范围下没有勾选任何行")
                    where.append("rowid IN (" + ",".join(["?"] * len(ids)) + ")")
                    where_params.extend(ids)
                elif scope == "filtered":
                    filters = body.get("filters") if isinstance(body.get("filters"), list) else []
                    fparts: list[str] = []
                    for f in filters:
                        if not isinstance(f, dict):
                            continue
                        fc = str(f.get("col") or "").strip()
                        op = str(f.get("op") or "eq").strip()
                        val = "" if f.get("val") is None else str(f.get("val"))
                        if fc not in colset:
                            continue
                        qn = f'"{fc}"'
                        if op == "eq":
                            fparts.append(f"{qn} = ?"); where_params.append(val)
                        elif op == "neq":
                            fparts.append(f"{qn} <> ?"); where_params.append(val)
                        elif op == "contains":
                            fparts.append(f"{qn} LIKE ?"); where_params.append(f"%{val}%")
                        elif op == "gt":
                            fparts.append(f"{qn} > ?"); where_params.append(val)
                        elif op == "lt":
                            fparts.append(f"{qn} < ?"); where_params.append(val)
                        elif op == "gte":
                            fparts.append(f"{qn} >= ?"); where_params.append(val)
                        elif op == "lte":
                            fparts.append(f"{qn} <= ?"); where_params.append(val)
                        elif op == "null":
                            fparts.append(f"{qn} IS NULL")
                        elif op == "notnull":
                            fparts.append(f"{qn} IS NOT NULL")
                    if fparts:
                        where.append("(" + " AND ".join(fparts) + ")")

                # ---- WHERE：当（可多条，且/或）----
                if conditions:
                    csql, cparams = ce.build_condition_sql(conditions, colset, join)
                    if csql:
                        where.append(csql)
                        where_params.extend(cparams)

                # ---- SET 赋值（可多个字段）----
                set_parts: list[str] = []
                set_params: list[Any] = []
                targets_used: list[str] = []
                for a in assignments:
                    tgt = str(a.get("target") or "").strip()
                    if not tgt or tgt not in colset:
                        raise ValueError(f"目标字段 '{tgt}' 不存在于表 '{table}' 中")
                    mode = str(a.get("value_mode") or "fixed").strip()
                    t_ident = f'"{tgt}"'
                    rhs_params: list[Any] = []
                    if mode == "null":
                        rhs_sql = "?"
                        rhs_params.append("[]" if tgt == "state_attr" else None)
                    elif mode == "empty":
                        rhs_sql = "?"
                        rhs_params.append("")
                    elif mode == "field":
                        src = str(a.get("value_field") or "").strip()
                        if not src or src not in colset:
                            raise ValueError(f"来源字段 '{src}' 不存在于表 '{table}' 中")
                        rhs_sql = f'"{src}"'
                    elif mode == "expr":
                        expr_text = str(a.get("expr") or "").strip()
                        if not expr_text:
                            raise ValueError(f"字段 {tgt} 未填写表达式")
                        expr_sql, expr_params = ce.expr_to_sql(expr_text, colset)
                        rhs_sql = f"({expr_sql})"
                        rhs_params.extend(expr_params)
                    elif mode == "lookup":
                        lt = str(a.get("lookup_table") or "").strip()
                        lk = str(a.get("lookup_key_col") or "").strip()
                        lv = str(a.get("lookup_value_col") or "").strip()
                        tk = str(a.get("lookup_target_key_col") or "").strip()
                        if not lt or not lk or not lv or not tk:
                            raise ValueError(f"字段 {tgt} 的跨表取值配置不完整")
                        if _calc_is_protected_table(lt) or lt not in tables:
                            raise ValueError(f"跨表来源 '{lt}' 不可用（仅支持普通数据表）")
                        lcols = {r[1] for r in conn.execute(f'PRAGMA table_info("{lt}")')}
                        if lk not in lcols or lv not in lcols:
                            raise ValueError(f"跨表来源 '{lt}' 缺少列 '{lk}' / '{lv}'")
                        if tk not in colset:
                            raise ValueError(f"跨表匹配字段 '{tk}' 不存在于表 '{table}' 中")
                        rhs_sql = (
                            f'(SELECT lv."{lv}" FROM "{lt}" AS lv '
                            f'WHERE lv."{lk}" = "{table}"."{tk}" ORDER BY lv.rowid LIMIT 1)'
                        )
                    else:
                        rhs_sql = "?"
                        rhs_params.append(_num_or_str_param(a.get("value")))
                    if policy == "only_empty":
                        set_parts.append(
                            f"{t_ident} = CASE WHEN ({t_ident} IS NULL OR TRIM(COALESCE(CAST({t_ident} AS TEXT), '')) = '')"
                            f" THEN {rhs_sql} ELSE {t_ident} END"
                        )
                    else:
                        set_parts.append(f"{t_ident} = {rhs_sql}")
                    set_params.extend(rhs_params)
                    if tgt not in targets_used:
                        targets_used.append(tgt)
                if not set_parts:
                    raise ValueError("没有要修改的字段")

                where_sql = (" WHERE " + " AND ".join(where)) if where else ""

                # ---- 执行前备份旧值（仅备份会真正变化的行范围）----
                backup_id = None
                backup_rows = 0
                if backup_on:
                    bwhere_sql = where_sql
                    bwhere_params = list(where_params)
                    if policy == "only_empty":
                        empties = [
                            f'("{t}" IS NULL OR TRIM(COALESCE(CAST("{t}" AS TEXT), '')) = '')'
                            for t in targets_used
                        ]
                        bwhere_sql = (bwhere_sql + " AND (" + " OR ".join(empties) + ")") if bwhere_sql else (" WHERE (" + " OR ".join(empties) + ")")
                    cnt = conn.execute(
                        f'SELECT COUNT(*) FROM "{table}"{bwhere_sql}', tuple(bwhere_params)
                    ).fetchone()[0]
                    if int(cnt or 0) > self._BACKUP_MAX_ROWS:
                        raise ValueError(
                            f"影响行数 {cnt} 超过备份上限 {self._BACKUP_MAX_ROWS}，"
                            "请取消勾选「执行前备份旧值」后再执行"
                        )
                    backup_id, backup_rows = ce.create_backup(
                        conn, table, targets_used, bwhere_sql, bwhere_params, created_at
                    )

                sql = f'UPDATE "{table}" SET {", ".join(set_parts)}{where_sql}'
                cur = conn.execute(sql, tuple(set_params + where_params))
                affected = int(cur.rowcount if cur.rowcount is not None else 0)
                if backup_id is not None:
                    conn.execute(
                        f"UPDATE {ce.CALC_BACKUP_TABLE} SET affected = ? WHERE id = ?",
                        (affected, backup_id),
                    )
                conn.commit()
                local_log = _log_local()
                if local_log:
                    full_sql = ce.compact_sql(ce.render_sql(sql, list(set_params + where_params)))
                    local_log.warning(
                        "[db_edit] 批量计算·执行 table=%s target=%s policy=%s scope=%s affected=%d backup_id=%s | SQL: %s;",
                        table, ",".join(targets_used), policy, scope, affected, backup_id, full_sql,
                    )
                return {"affected": affected, "backup_id": backup_id, "backup_rows": backup_rows}
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                conn.close()

        try:
            res = await self._exec_in_executor(hass, _exec)
            return self.json({
                "success": True, "affected": res["affected"],
                "backup_id": res.get("backup_id"), "backup_rows": res.get("backup_rows", 0),
                "message": f"已批量更新 {res['affected']} 行",
            })
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("批量计算更新失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


def _num_or_str_param(val: Any) -> Any:
    s = str(val if val is not None else "").strip()
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        try:
            return float(s) if "." in s else int(s)
        except ValueError:
            return str(val if val is not None else "")
    return str(val if val is not None else "")


class DBViewerCalcBackupView(_BaseDBView):
    """🧮 批量计算旧值备份：列表 / 恢复（撤销）/ 删除 / 清空。"""

    url = "/api/ha_data_store/db_viewer/calc_backups"
    perm_group = "db_edit"
    name = "api:ha_data_store:db_viewer_calc_backups"

    def _guard(self, request: web.Request) -> web.Response | None:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        return None

    async def get(self, request: web.Request) -> web.Response:
        if (resp := self._guard(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        db_path = self._db_path

        def _list() -> list[dict]:
            from ...core.utils.db_util import open_db
            from . import calc_engine as ce
            conn = open_db(db_path, timeout=30)
            try:
                return ce.list_backups(conn)
            finally:
                conn.close()

        try:
            backups = await self._exec_in_executor(hass, _list)
            return self.json({"success": True, "backups": backups})
        except Exception as exc:
            _LOGGER.exception("读取批量计算备份失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        if (resp := self._guard(request)):
            return resp
        hass: HomeAssistant = request.app["hass"]
        db_path = self._db_path
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        action = str(body.get("action") or "").strip()
        if action not in ("restore", "delete", "clear"):
            return self.json({"success": False, "error": "action 仅支持 restore / delete / clear"}, status_code=400)
        try:
            backup_id = int(body.get("id")) if body.get("id") not in (None, "") else None
        except (TypeError, ValueError):
            return self.json({"success": False, "error": "id 无效"}, status_code=400)
        if action in ("restore", "delete") and not backup_id:
            return self.json({"success": False, "error": "缺少备份 id"}, status_code=400)

        def _do() -> dict:
            from ...core.utils.db_util import open_db
            from . import calc_engine as ce
            conn = open_db(db_path, timeout=30)
            try:
                if action == "restore":
                    restored = ce.restore_backup(conn, int(backup_id))
                    conn.commit()
                    local_log = _log_local()
                    if local_log:
                        local_log.warning(
                            "[db_edit] 批量计算恢复备份 backup_id=%s restored=%d rows", backup_id, restored)
                    return {"restored": restored}
                if action == "delete":
                    n = ce.delete_backup(conn, int(backup_id))
                    conn.commit()
                    local_log = _log_local()
                    if local_log:
                        local_log.warning("[db_edit] 批量计算删除备份 backup_id=%s deleted=%d", backup_id, n)
                    return {"deleted": n}
                n = ce.delete_backup(conn, None)
                conn.commit()
                local_log = _log_local()
                if local_log:
                    local_log.warning("[db_edit] 批量计算清空备份 deleted=%d", n)
                return {"deleted": n}
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                conn.close()

        try:
            res = await self._exec_in_executor(hass, _do)
            msg = {
                "restore": f"已恢复 {res.get('restored', 0)} 行旧值",
                "delete": "备份已删除",
                "clear": "已清空全部备份",
            }[action]
            return self.json({"success": True, "message": msg, **res})
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("批量计算备份操作失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class DBViewerCalcLogSqlView(_BaseDBView):
    """🧮 批量计算「生成 SQL」时把 SQL 语句写入本地日志（只写日志，不执行）。"""

    url = "/api/ha_data_store/db_viewer/calc_log_sql"
    perm_group = "db_edit"
    name = "api:ha_data_store:db_viewer_calc_log_sql"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)
        sql = str(body.get("sql") or "").strip()
        if not sql:
            return self.json({"success": False, "error": "sql 不能为空"}, status_code=400)
        from . import calc_engine as ce
        sql_one = ce.compact_sql(sql)
        if len(sql_one) > 20000:
            sql_one = sql_one[:20000] + " ...(truncated)"
        table = ce.compact_sql(str(body.get("table") or "").strip())[:120]
        local_log = _log_local()
        if local_log:
            local_log.warning("[db_edit] 批量计算·生成SQL table=%s | %s", table or "-", sql_one)
        return self.json({"success": True})


class DBViewerSQLView(_BaseDBView):
    """数据库浏览器 SQL 执行 API（受独立开关控制，默认关）。"""

    url = "/api/ha_data_store/db_viewer/sql"
    perm_group = "db_sql"
    name = "api:ha_data_store:db_viewer_sql"

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if not hass.data.get(DOMAIN, {}).get("db_sql_enabled", False):
            return self.json({"success": False, "error": "前端执行SQL功能未开启"})

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        sql = body.get("sql", "").strip()
        if not sql:
            return self.json({"success": False, "error": "SQL 不能为空"})

        try:
            page = int(body.get("page", 1))
            if page < 1: page = 1
        except (ValueError, TypeError):
            page = 1
        try:
            page_size = int(body.get("page_size", 100))
            if page_size < 1: page_size = 100
            if page_size > 1000: page_size = 1000
        except (ValueError, TypeError):
            page_size = 100

        def _exec_sql() -> dict:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                try:
                    conn.create_function("REGEXP", 2, _sqlite_regexp)
                except Exception:
                    pass
                sql_upper = sql.strip().upper()

                # 非 SELECT 直接执行
                if not sql_upper.startswith("SELECT"):
                    cursor = conn.execute(sql)
                    affected = conn.total_changes
                    conn.commit()
                    col_names = [d[0] for d in cursor.description] if cursor.description else []
                    rows_data = [dict(r) for r in cursor.fetchall()] if cursor.description else []
                    return {"success": True, "columns": col_names, "rows": rows_data,
                            "affected": affected, "page": 1, "total_pages": 1, "total": len(rows_data)}

                # SELECT 子查询分页
                count_sql = f"SELECT COUNT(*) AS cnt FROM ({sql}) AS _sub"
                cursor = conn.execute(count_sql)
                total = cursor.fetchone()["cnt"]
                total_pages = max(1, (total + page_size - 1) // page_size)
                offset = (page - 1) * page_size
                data_sql = f"SELECT * FROM ({sql}) AS _sub LIMIT ? OFFSET ?"
                cursor = conn.execute(data_sql, (page_size, offset))
                columns = [d[0] for d in cursor.description] if cursor.description else []
                rows_data = [dict(r) for r in cursor.fetchall()]
                return {"success": True, "columns": columns, "rows": rows_data,
                        "page": page, "page_size": page_size, "total_pages": total_pages, "total": total}
            except Exception as e:
                return {"success": False, "error": _safe_error(e)}
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(hass, _exec_sql)
            return self.json(result)
        except Exception as exc:
            _LOGGER.exception("SQL 执行失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


def _rotate_page_key(db_path: str) -> str:
    """签发一枚新的管理页会话 Key（只存哈希），返回明文（仅本次 HTML 注入）。

    保留其他仍打开页面的 Key（多标签/多端互踢修复），仅清理超过 TTL 或超出数量上限的旧 Key。
    """
    try:
        ensure_security_storage(db_path)
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            now_dt = datetime.utcnow()
            first_key = secrets.token_hex(16)
            conn.execute(
                f"INSERT INTO {TABLE_API_KEYS} (key, key_prefix, name, enabled, created_at) "
                "VALUES (?, ?, '__db_viewer__', 1, ?)",
                (hash_api_key(first_key), first_key[:8], now_dt.isoformat()),
            )
            # 清理过期页面 Key（旧版未写 created_at 的空串行保留到数量上限淘汰）
            cutoff = (now_dt - timedelta(hours=_PAGE_KEY_TTL_HOURS)).isoformat()
            conn.execute(
                f"DELETE FROM {TABLE_API_KEYS} WHERE name = '__db_viewer__' "
                "AND created_at <> '' AND created_at < ?",
                (cutoff,),
            )
            # 仅保留最近 _PAGE_KEY_KEEP 枚（防止无限增长）
            conn.execute(
                f"DELETE FROM {TABLE_API_KEYS} WHERE name = '__db_viewer__' AND id NOT IN ("
                f" SELECT id FROM {TABLE_API_KEYS} WHERE name = '__db_viewer__' "
                " ORDER BY id DESC LIMIT ?)",
                (_PAGE_KEY_KEEP,),
            )
            conn.commit()
        finally:
            conn.close()
            _settings_cache.invalidate(db_path)
    except Exception as exc:
        _LOGGER.warning("创建 db_viewer 会话 Key 失败: %s", exc)
        return ""
    return first_key


class DBViewerView(_BaseDBView):
    """数据库浏览器 HTML 页面（同网段 + 登录保护）。

    注意：这是唯一允许匿名的**页面**（未登录时只返回登录表单，不含任何数据）；
    页面里注入的 API Key 才是后续所有数据接口的凭证。
    """

    url = "/api/ha_data_store/db_viewer"
    perm_group = "sensitive_config"
    name = "api:ha_data_store:db_viewer"
    auth_public = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        # 总开关
        if not hass.data.get(DOMAIN, {}).get("api_enabled", True):
            return web.Response(status=403, content_type="text/html; charset=utf-8",
                                headers={"X-Content-Type-Options": "nosniff",
                                         "X-Frame-Options": "SAMEORIGIN",
                                         "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'self'; object-src 'none'"})
        if not hass.data.get(DOMAIN, {}).get("db_viewer_enabled", True):
            return web.Response(status=403, content_type="text/html; charset=utf-8",
                                headers={"X-Content-Type-Options": "nosniff",
                                         "X-Frame-Options": "SAMEORIGIN",
                                         "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'self'; object-src 'none'"})
        # 同网段检查（可通过开关放行）
        if _check_remote_allowed(request) is not None:
            return web.Response(status=403, content_type="text/html; charset=utf-8",
                                headers={"X-Content-Type-Options": "nosniff",
                                         "X-Frame-Options": "SAMEORIGIN",
                                         "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'self'; object-src 'none'"})
        # 登录检查（随机会话 ID + 服务端过期）
        token = request.cookies.get("hds_auth", "")
        if verify_admin_session(self._db_path, token):
            html = await _load_db_viewer_html(hass)
            # 页面会话 Key：DB 只存哈希，仅本次 HTML 注入明文（同旧行为，但不落库明文）
            first_key = await self._exec_in_executor(hass, _rotate_page_key, self._db_path)
            # 注入第一个 API Key + 集成版本号到 JS 全局变量。
            # 注意：**不能匹配固定换行**——db_viewer.html 在 Windows 下是 CRLF，
            # 旧写法 "<script>\n// ===..." 永远匹配不到（静默失败），页面拿不到 Key，
            # v6.6.6 起所有管理接口都要 Key，表现就是「个人健康不能新增用户」。
            # 这里直接插到第一个 <script> 之后，与换行符/注释内容无关。
            inject = 'window.__HDS_VERSION__=' + json.dumps(VERSION) + ';\n'
            inject += 'window.__HDS_2FA_ENABLED__=' + json.dumps(
                _ac.get_setting(self._db_path, _ac.TWO_FACTOR_KEY, '0') == '1') + ';\n'
            if first_key:
                inject += 'window.__HDS_FIRST_KEY__=' + json.dumps(first_key) + ';\n'
            tag = "<script>"
            pos = html.find(tag)
            if pos >= 0:
                pos += len(tag)
                html = html[:pos] + "\n" + inject + html[pos:]
            else:
                _LOGGER.warning("db_viewer.html 中未找到 <script>，API Key 未注入")
            # 拆分版静态资源版本号：按 css/js 的 mtime 生成，文件变动即换新 URL，
            # 配合静态路由的 immutable 强缓存，避免每次刷新重复下载 270 KB。
            if "__HDS_ASSET_VER__" in html:
                _ver = await hass.async_add_executor_job(_compute_asset_version, _SPLIT_DIR)
                html = html.replace("__HDS_ASSET_VER__", _ver)
            # 关键：禁止浏览器缓存本页面。
            # 页面是整份内联 HTML（含全部 JS/CSS），若被浏览器缓存，
            # 服务端虽已热重载新内容，浏览器仍会用旧副本 → 出现"界面/逻辑不更新"
            # 的假象（例如新加的 JS 函数从未被调用）。这里每次都要求重新校验。
            return web.Response(
                text=html, content_type="text/html", charset="utf-8",
                headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                         "Pragma": "no-cache", "Expires": "0",
                         "X-Content-Type-Options": "nosniff",
                         "X-Frame-Options": "SAMEORIGIN",
                         "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'self'; object-src 'none'",
                         "Referrer-Policy": "same-origin"},
            )
        # 未登录 → 若处于锁定/熔断，不渲染密码输入框，直接返回静态锁定提示
        client_ip = _get_client_ip(request)
        if _ac.get_lockdown(self._db_path).get("active") or _login_lock_left(client_ip):
            locked = _ac.get_lockdown(self._db_path).get("active")
            if locked:
                tip = "已触发登录安全熔断，暂不受理登录。请联系管理员解除。"
                countdown = ""
            else:
                left = _login_lock_left(client_ip)
                total = _ac.LOGIN_LOCK_TOTAL.get(client_ip, left)
                tip = ('连续登录失败，登录已暂时锁定。'
                       f'<br>本次锁定时长：<b style="color:#eaeaea">{total}</b> 秒'
                       f' · 剩余时长：<b id="lockLeft" style="color:#e94560">{left}</b> 秒')
                countdown = (
                    '<script>var _l=document.getElementById("lockLeft"),_s=' + str(left) + ';'
                    'setInterval(function(){_s--;if(_s<=0){location.reload();return;}'
                    'if(_l)_l.textContent=_s;},1000);</script>'
                )
            return web.Response(
                text='<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">'
                     '<title>登录已锁定 - HA数据统一存储系统</title></head>'
                     '<body style="background:#1a1a2e;color:#eaeaea;font-family:-apple-system,sans-serif;'
                     'display:flex;justify-content:center;align-items:center;min-height:100vh;margin:0">'
                     '<div style="background:#16213e;border:1px solid #e94560;border-radius:12px;'
                     'padding:32px 28px;width:380px;text-align:center">'
                     '<h1 style="font-size:20px;color:#e94560;margin:0 0 12px">🔒 登录已锁定</h1>'
                     '<p style="font-size:13px;color:#a0a0b0;line-height:1.7;margin:0">'
                     + tip + '</p></div>' + countdown + '</body></html>',
                content_type="text/html", charset="utf-8",
                headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                         "Pragma": "no-cache", "Expires": "0",
                         "X-Content-Type-Options": "nosniff",
                         "X-Frame-Options": "SAMEORIGIN",
                         "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'self'; object-src 'none'",
                         "Referrer-Policy": "same-origin"},
            )
        # 2FA 页面门禁：必须先通过密码校验并已生成对应 IP 的 login_2fa 验证码
        if (request.query.get("two_factor") == "1"
                and not _ac.has_pending_code(
                    self._db_path, "login_2fa", client_ip,
                    request.cookies.get(_ac.PENDING_COOKIE, ""))):
            return web.Response(status=302, headers={
                "Location": "/api/ha_data_store/db_viewer"})
        error = request.query.get("error", "")
        # 默认口令检查要跑一次 PBKDF2（约 100ms），放线程池；结果由 credentials 按口令哈希缓存
        if not error and await hass.async_add_executor_job(admin_password_is_default, self._db_path):
            error = "当前仍为默认口令 admin，登录后需立即修改"
        login_html = _LOGIN_HTML.replace("{error}", _html.escape(str(error or "")))
        return web.Response(
            text=login_html, content_type="text/html", charset="utf-8",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                     "Pragma": "no-cache", "Expires": "0",
                     "X-Content-Type-Options": "nosniff",
                     "X-Frame-Options": "SAMEORIGIN",
                     "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'self'; object-src 'none'",
                     "Referrer-Policy": "same-origin"},
        )


class DbMaintainView(_BaseDBView):
    """数据库维护：VACUUM 压缩、删除表。"""

    url = "/api/ha_data_store/db_maintain"
    perm_group = "db_edit"
    name = "api:ha_data_store:db_maintain"

    async def post(self, request: web.Request) -> web.Response:
        """POST: 执行 VACUUM 压缩数据库。"""
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp

        def _vacuum() -> dict:
            size_before = os.path.getsize(db_path)
            try:
                conn = sqlite3.connect(db_path, timeout=30)
                # 保持 WAL：先收缩 -wal 再 VACUUM，避免把库永久切回 DELETE 模式
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("VACUUM")
                conn.close()
            except Exception as e:
                return {"error": _safe_error(e)}
            size_after = os.path.getsize(db_path)
            return {
                "size_before": f"{size_before / 1024 / 1024:.2f} MB",
                "size_after": f"{size_after / 1024 / 1024:.2f} MB",
                "saved": f"{(size_before - size_after) / 1024 / 1024:.2f} MB",
                "ratio": f"{(1 - size_after / max(size_before, 1)) * 100:.1f}%",
            }

        try:
            result = await self._exec_in_executor(hass, _vacuum)
            if "error" in result:
                return self.json({"success": False, "error": result["error"]}, status_code=500)
            return self.json({"success": True, "data": result, "message": "数据库已压缩"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        """DELETE: 删除指定表（需要密码验证）。保护核心表不被删除。"""
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        ip = _get_client_ip(request)
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp

        table = request.query.get("table", "").strip()
        try:
            body = await request.json()
            if isinstance(body, dict):
                table = str(body.get("table") or table).strip()
                admin_pw = str(body.get("admin_password") or "").strip()
            else:
                admin_pw = ""
        except Exception:
            admin_pw = ""
        if not table:
            return self.json({"success": False, "error": "缺少 table 参数"}, status_code=400)
        if not admin_pw:
            return self.json({"success": False, "error": "管理员密码不能为空"}, status_code=400)

        # 统一内部表/核心表门禁（大小写不敏感，覆盖所有 *_configs / *_type_defs / comm_tokens / push_targets）
        try:
            _assert_user_table(_safe_identifier(table))
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)

        _pw_err = await _admin_auth_error(hass, db_path, admin_pw, ip)
        if _pw_err:
            return self.json({"success": False, "error": _pw_err}, status_code=403)

        def _drop():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                if not conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                    raise ValueError(f"表 '{table}' 不存在")
                conn.execute(f'DROP TABLE IF EXISTS "{table}"')
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _drop)
            return self.json({"success": True, "message": f"表 '{table}' 已删除"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class ClearTableView(_BaseDBView):
    """清空数据表内容并重置自增 ID。

    POST /api/ha_data_store/clear_table
        body:  {"table": "xxx", "admin_password": "xxx", "vacuum": false}
        或 query: ?table=xxx&admin_password=xxx
    """

    url = "/api/ha_data_store/clear_table"
    perm_group = "db_edit"
    name = "api:ha_data_store:clear_table"

    # 与「删表」保持同一份核心表保护名单
    _PROTECTED = {
        TABLE_ENTITY_CONFIGS, TABLE_CUSTOM_ROUTES,
        TABLE_ATTR_TYPE_DEFS, TABLE_API_KEYS, TABLE_API_SETTINGS,
        TABLE_EXPORT_CONFIGS, TABLE_FILE_SOURCE_CONFIGS, TABLE_API_SOURCE_CONFIGS,
        TABLE_VACUUM_TYPE_DEFS, TABLE_VACUUM_CONFIGS,
    }

    async def post(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        ip = _get_client_ip(request)
        if (resp := self._check_master_switch(hass)):
            return resp

        table = request.query.get("table", "").strip()
        admin_pw = ""
        want_vacuum = False
        try:
            body = await request.json()
            if isinstance(body, dict):
                table = str(body.get("table") or table).strip()
                admin_pw = str(body.get("admin_password") or admin_pw).strip()
                want_vacuum = bool(body.get("vacuum"))
        except Exception as exc:
            _LOGGER.debug("http_api.py:12062 忽略异常: %s", exc)

        if not table:
            return self.json({"success": False, "error": "缺少 table 参数"}, status_code=400)
        try:
            _assert_user_table(table)
        except ValueError:
            return self.json(
                {"success": False, "error": f"核心表 '{table}' 不允许清空"}, status_code=400
            )
        if not admin_pw:
            return self.json({"success": False, "error": "管理员密码不能为空"}, status_code=400)
        _pw_err = await _admin_auth_error(hass, db_path, admin_pw, ip)
        if _pw_err:
            return self.json({"success": False, "error": _pw_err}, status_code=403)
        if _ac.get_setting(db_path, _ac.TWO_FACTOR_KEY, "0") == "1":
            code = str(body.get("code") or "") if isinstance(body, dict) else ""
            ok, err = await self._exec_in_executor(
                hass, _ac.verify_code, db_path, code, "sensitive_op", ip)
            if not ok:
                return self.json({"success": False, "error": "二次认证失败：" + err}, status_code=403)

        def _clear() -> dict:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if not exists:
                    raise ValueError(f"表 '{table}' 不存在")

                deleted = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                conn.execute(f'DELETE FROM "{table}"')

                # 重置自增 ID：只有 AUTOINCREMENT 表在 sqlite_sequence 里有对应行；
                # 普通 INTEGER PRIMARY KEY 表在清空后会自动从 1 重新分配。
                reset_id = False
                try:
                    has_seq = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
                    ).fetchone()
                    if has_seq:
                        cur = conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
                        reset_id = bool(cur.rowcount and cur.rowcount > 0)
                except sqlite3.Error as exc:
                    _LOGGER.debug("http_api.py:12098 忽略异常: %s", exc)

                conn.commit()
            finally:
                conn.close()

            if want_vacuum:
                vac = sqlite3.connect(db_path, timeout=30)
                try:
                    vac.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    vac.execute("VACUUM")
                except sqlite3.Error as exc:
                    _LOGGER.debug("http_api.py:12110 忽略异常: %s", exc)
                finally:
                    vac.close()

            return {"deleted": deleted, "reset_auto_increment": reset_id}

        try:
            result = await self._exec_in_executor(hass, _clear)
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("清空表失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        _LOGGER.warning(
            "[db] 已清空表 %s（删除 %s 行，自增重置：%s）",
            table, result["deleted"], result["reset_auto_increment"],
        )
        return self.json({
            "success": True,
            "table": table,
            "deleted": result["deleted"],
            "reset_auto_increment": result["reset_auto_increment"],
            "message": (
                f"表 '{table}' 已清空：删除 {result['deleted']} 行"
                + ("，自增 ID 已重置" if result["reset_auto_increment"] else "")
            ),
        })


class DbAlterTableView(_BaseDBView):
    """增加/删除数据库表字段（ALTER TABLE ADD/DROP COLUMN）。"""

    url = "/api/ha_data_store/alter_table"
    perm_group = "db_edit"
    name = "api:ha_data_store:alter_table"

    # 允许的 SQLite 字段类型白名单
    _ALLOWED_TYPES = {
        "TEXT", "INTEGER", "REAL", "BLOB", "NUMERIC",
        "BOOLEAN", "DATE", "DATETIME",
    }

    # 核心表：禁止增删字段
    _PROTECTED = {
        TABLE_ENTITY_CONFIGS, TABLE_CUSTOM_ROUTES,
        TABLE_ATTR_TYPE_DEFS, TABLE_API_KEYS, TABLE_API_SETTINGS,
        TABLE_EXPORT_CONFIGS, TABLE_FILE_SOURCE_CONFIGS, TABLE_API_SOURCE_CONFIGS,
        TABLE_VACUUM_TYPE_DEFS, TABLE_VACUUM_CONFIGS,
    }

    @staticmethod
    def _valid_identifier(name: str) -> bool:
        """标识符白名单校验：字母/数字/下划线开头，防 SQL 注入。"""
        if not name:
            return False
        return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name))

    def _list_columns(self, conn, table: str) -> list:
        """返回表的所有列信息（PRAGMA table_info）。"""
        return conn.execute(f'PRAGMA table_info("{table}")').fetchall()

    async def post(self, request: web.Request) -> web.Response:
        """POST: 增加或删除字段。body: {table, action: 'add'|'drop', column, type?, default?}"""
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_master_switch(hass)):
            return resp
        if (resp := self._check_db_viewer_enabled(hass)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp

        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体不是合法的 JSON"}, status_code=400)

        table = (body.get("table") or "").strip()
        action = (body.get("action") or "").strip().lower()
        column = (body.get("column") or "").strip()
        col_type = (body.get("type") or "").strip().upper()
        default = body.get("default")

        if not table:
            return self.json({"success": False, "error": "table 不能为空"}, status_code=400)
        if action not in ("add", "drop"):
            return self.json({"success": False, "error": "action 必须为 add 或 drop"}, status_code=400)
        if not self._valid_identifier(table):
            return self.json({"success": False, "error": "表名非法"}, status_code=400)
        try:
            _assert_user_table(table)
        except ValueError:
            return self.json({"success": False, "error": f"核心表 '{table}' 不允许增删字段"}, status_code=400)
        if not _is_safe_column_name(column):
            return self.json({"success": False, "error": "字段名非法（支持中文/字母/数字/下划线且不能以数字开头）"}, status_code=400)

        def _alter() -> str:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                info = self._list_columns(conn, table)
                if not info:
                    raise ValueError(f"表 '{table}' 不存在")
                cols = {row[1] for row in info}
                if action == "add":
                    if column in cols:
                        raise ValueError(f"字段 '{column}' 已存在")
                    if not col_type:
                        raise ValueError("新增字段必须指定类型")
                    # 类型白名单校验（只允许基础类型或带合法精度的类型）
                    base_type = col_type.split("(")[0].strip()
                    if base_type not in self._ALLOWED_TYPES:
                        raise ValueError(f"不允许的字段类型 '{col_type}'")
                    if col_type != base_type and not re.fullmatch(
                            r"[A-Za-z]+\(\s*\d+(\s*,\s*\d+)?\s*\)", col_type):
                        raise ValueError(f"不允许的字段类型 '{col_type}'")
                    ddl = f'ALTER TABLE "{table}" ADD COLUMN "{column}" {col_type}'
                    if default is not None and default != "":
                        ddl += f" DEFAULT {CreateTableView._type_default_literal(base_type, default)}"
                    conn.execute(ddl)
                    conn.commit()
                    return f"字段 '{column}' 已添加"
                else:  # drop
                    if column not in cols:
                        raise ValueError(f"字段 '{column}' 不存在")
                    # 主键列不可删除
                    pk_cols = {row[1] for row in info if row[6] > 0}
                    if column in pk_cols:
                        raise ValueError(f"主键字段 '{column}' 不允许删除")
                    # SQLite 版本检查（DROP COLUMN 需 3.35.0+）
                    if not _sqlite_version_ge(3, 35, 0):
                        raise ValueError("当前 SQLite 版本过低，不支持 DROP COLUMN")
                    conn.execute(f'ALTER TABLE "{table}" DROP COLUMN "{column}"')
                    conn.commit()
                    return f"字段 '{column}' 已删除"
            finally:
                conn.close()

        try:
            message = await self._exec_in_executor(hass, _alter)
            return self.json({"success": True, "message": message, "table": table, "action": action, "column": column})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class TableColumnsView(_BaseDBView):
    """获取指定数据表的列名。"""

    url = "/api/ha_data_store/table_columns"

    perm_group = "db_viewer"
    name = "api:ha_data_store:table_columns"

    async def get(self, request: web.Request) -> web.Response:
        db_path = self._db_path
        hass: HomeAssistant = request.app["hass"]
        table = request.query.get("table", "").strip()
        if not table:
            return self.json({"success": False, "error": "缺少 table 参数"}, status_code=400)
        try:
            _assert_user_table(_safe_identifier(table))
        except ValueError as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=400)

        def _columns() -> list[dict]:
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                cursor = conn.execute(f"PRAGMA table_info(`{table}`)")
                return [{"cid": r[0], "name": r[1], "type": r[2]} for r in cursor.fetchall()]
            finally:
                conn.close()

        try:
            return self.json(
                {"success": True, "data": await self._exec_in_executor(hass, _columns)})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
