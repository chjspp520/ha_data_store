// ============================================================
// db_viewer_security.js：由 db_viewer.js 拆分出的独立功能脚本（按顺序加载，共享全局作用域）
// ============================================================
let apiTabVisited = false;
// 默认就用页面注入的 Key：所有接口都要求 key，生成器也不能给出无 key 地址
let selectedApiKey = (typeof getPageKey === 'function') ? getPageKey() : '';


async function loadApiKeys() {
  const div = document.getElementById('apiKeyList');
  try {
    const resp = await fetch('/api/ha_data_store/apikey');
    const json = await resp.json();
    if (!json.success) { div.innerHTML = '<div class="empty">加载失败</div>'; return; }
    const keys = json.data || [];
    let h = '<div class="table-wrap" style="max-height:200px"><table class="auto-fit"><thead><tr><th style="width:22%">名称</th><th style="width:48%">Key 前缀</th><th style="width:30%">操作</th></tr></thead><tbody>';
    keys.forEach((k) => {
      const prefix = k.key_prefix ? '<code style="font-size:11px;color:var(--text2)">' + escHtml(k.key_prefix) + '…（已哈希）</code>' : '<code style="font-size:11px;color:var(--text2)">已哈希</code>';
      h += '<tr><td>' + escHtml(k.name) + '</td><td>' + prefix + '</td>';
      h += '<td><button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delApiKey(' + k.id + ')">🗑 删除</button></td></tr>';
    });
    h += '</tbody></table></div>';
    div.innerHTML = h;
    generateApiUrl();
  } catch(e) {}
}



async function createApiKey() {
  const name = document.getElementById('akName').value.trim();
  const use2fa = !!window.__HDS_2FA_ENABLED__;
  const ans = use2fa
    ? await askPasswordAndCode('生成新密钥', '需管理员密码 + 通知验证码确认创建 API Key。', '生成')
    : await askPassword('生成新密钥', '请输入管理员密码确认创建 API Key。', '生成');
  if (!ans) return;
  const pw = use2fa ? ans.password : ans;
  const code = use2fa ? ans.code : '';
  try {
    const resp = await fetch('/api/ha_data_store/apikey', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name, admin_password:pw, code})});
    const json = await resp.json();
    if (json.success) {
      selectedApiKey = json.key;
      window.__HDS_RUNTIME_KEY__ = json.key;
      document.getElementById('akName').value = '';
      const box = document.getElementById('akCreated');
      if (box) box.innerHTML = '<div style="margin-top:12px;padding:12px 14px;border:1px solid rgba(63,185,80,.45);'
        + 'border-radius:8px;background:rgba(63,185,80,.08)">'
        + '<div style="display:flex;align-items:center;gap:8px;font-size:13px;font-weight:600;color:var(--green);margin-bottom:8px">'
        + '🔑 新 Key 已生成 <span style="font-size:11px;font-weight:400;color:var(--text2)">只显示一次，请立即复制</span></div>'
        + '<div style="display:flex;gap:8px;align-items:center">'
        + '<input id="akCreatedValue" readonly value="' + escAttr(json.key) + '" '
        + 'style="flex:1;min-width:0;font-family:monospace;font-size:12px;background:#0d1117;color:var(--text);'
        + 'border:1px solid var(--border);border-radius:6px;padding:7px 10px;box-sizing:border-box" onclick="this.select()">'
        + '<button type="button" class="btn-green" onclick="copyAkKey(this)" style="white-space:nowrap">📋 复制</button>'
        + '</div></div>';
      loadApiKeys();
    }
    else showToast('失败: '+json.error, false);
  } catch(e) { showToast('请求失败', false); }
}

async function copyAkKey(btn) {
  const inp = document.getElementById('akCreatedValue');
  if (!inp) return;
  const val = inp.value;
  let ok = false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(val);
      ok = true;
    }
  } catch (e) { /* 回退 execCommand */ }
  if (!ok) {
    try { inp.select(); ok = document.execCommand('copy'); } catch (e) { ok = false; }
  }
  if (btn) { btn.textContent = ok ? '✅ 已复制' : '❌ 复制失败';
             setTimeout(function () { btn.textContent = '📋 复制'; }, 2000); }
  showToast(ok ? 'API Key 已复制到剪贴板' : '复制失败，请手动选中复制', ok);
}

async function delApiKey(id) {
  if (!await HdsDialog.confirm('确定删除此密钥？')) return;
  const pw = await askPassword('删除密钥', '请输入管理员密码确认删除该 API Key。', '删除');
  if (!pw) return;
  let code = '';
  if (window.__HDS_2FA_ENABLED__) {
    try {
      const sr = await fetch('/api/ha_data_store/admin/security', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({action: 'send_sensitive_code', admin_password: pw})
      });
      const sj = await sr.json();
      if (!sj.success) { showToast('发送验证码失败: ' + (sj.error || ''), false); return; }
      code = ((await askPassword('二次认证', '请输入收到的 6 位验证码', '确认')) || '').trim();
      if (!code) return;
    } catch (e) { showToast('二次认证请求失败', false); return; }
  }
  const resp = await fetch('/api/ha_data_store/apikey?id='+encodeURIComponent(id), {
    method: 'DELETE', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({admin_password: pw, code: code})
  });
  const json = await resp.json();
  if (json.success) { loadApiKeys(); }
  else showToast('失败: '+json.error, false);
}

function refreshChange2faUi() {
  const row = document.getElementById('akChangeCodeRow');
  if (row) row.style.display = window.__HDS_2FA_ENABLED__ ? '' : 'none';
  if (!window.__HDS_2FA_ENABLED__) {
    const code = document.getElementById('akChangeCode');
    if (code) code.value = '';
  }
}
async function sendChange2FACode() {
  const oldPw = (document.getElementById('akOldPw') || {}).value || '';
  if (!oldPw) { showToast('请先填写旧密码', false); return; }
  try {
    const resp = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: 'send_sensitive_code', admin_password: oldPw})
    });
    const json = await resp.json();
    showToast(json.success ? (json.message || '验证码已发送') : (json.error || '发送失败'), json.success);
  } catch (e) { showToast('请求失败', false); }
}
async function changeAdminPw() {
  const oldPw = document.getElementById('akOldPw').value;
  const newPw = document.getElementById('akNewPw').value;
  const newPw2 = document.getElementById('akNewPw2').value;
  if (!oldPw) { showToast('请输入旧密码', false); return; }
  if (!newPw) { showToast('请输入新密码', false); return; }
  if (newPw !== newPw2) { showToast('两次新密码不一致', false); return; }
  const code = window.__HDS_2FA_ENABLED__ ? ((document.getElementById('akChangeCode') || {}).value || '').trim() : '';
  if (window.__HDS_2FA_ENABLED__ && !/^\d{6}$/.test(code)) { showToast('请输入 6 位二次认证验证码', false); return; }
  try {
    const resp = await fetch('/api/ha_data_store/apikey/settings', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({old_password:oldPw, new_password:newPw, code:code})
    });
    const json = await resp.json();
    if (json.success) {
      document.getElementById('akOldPw').value = '';
      document.getElementById('akNewPw').value = '';
      document.getElementById('akNewPw2').value = '';
      if (document.getElementById('akChangeCode')) document.getElementById('akChangeCode').value = '';
      akRenderFlow('change', 3, -1);
      showToast('密码已修改，请重新登录', true);
      setTimeout(function () { location.href = '/api/ha_data_store/db_viewer'; }, 800);
    }
    else { akRenderFlow('change', 1, 1); showToast('失败: '+json.error, false); }
  } catch(e) { showToast('请求失败', false); }
}

const AK_FLOW_STEPS = {
  change:   ['填写密码', '校验旧密码', '修改完成'],
  reset:    ['获取验证码', '填写验证码与新密码', '重置完成'],
  bind:     ['验证管理密码', '选择通知设备', '绑定完成'],
  security: ['获取验证码', '验证身份', '修改安全设置'],
  perm:     ['获取验证码', '验证身份', '管理权限矩阵'],
  notify_params: ['获取验证码', '验证身份', '修改通知参数'],
};
function akRenderFlow(mode, activeIdx, errIdx, scope) {
  const box = document.getElementById(mode === 'perm' ? 'perm' + (scope || '') + 'Flow' : 'akFlow');
  if (!box) return;
  const steps = AK_FLOW_STEPS[mode] || [];
  const err = (errIdx === undefined) ? -1 : errIdx;
  let h = '';
  steps.forEach(function (label, i) {
    const cls = i === err ? 'error' : (i < activeIdx ? 'done' : (i === activeIdx ? 'active' : 'pending'));
    if (i) {
      const lineCls = (err === i) ? 'error' : (i <= activeIdx && err < 0 ? 'done' : '');
      h += '<span class="ak-flow-line ' + lineCls + '"></span>';
    }
    h += '<span class="ak-flow-step ' + cls + '"><span class="ak-flow-dot"></span>' + label + '</span>';
  });
  box.innerHTML = h;
}
// 页面初次加载时渲染默认模式的流程轴线（无需先点击选项卡）
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', function () {
    akRenderFlow('change', 0, -1);
    refreshChange2faUi();
    loadSecurityStatus();
  });
} else {
  akRenderFlow('change', 0, -1);
  refreshChange2faUi();
  loadSecurityStatus();
}

function permResetUnlock(scope) {
  (scope === undefined ? PERM_SCOPES : [scope]).forEach(function (sc) {
    window[_permTokenKey(sc)] = '';
    const pl = _permEl(sc, 'Locked');
    const pu = _permEl(sc, 'Unlocked');
    const pcr = _permEl(sc, 'CodeRow');
    if (pl) pl.style.display = '';
    if (pu) pu.style.display = 'none';
    if (pcr) pcr.style.display = 'none';
  });
}
function akSetMode(mode) {
  const conf = {
    change: {title: '🔐 修改管理员密码', hint: ''},
    reset:  {title: '🔑 忘记密码 · 通知验证码重置', hint: ''},
    bind:   {title: '📱 通知渠道配置', hint: ''},
    security: {title: '🛡️ 安全设置 · 二次认证与登录熔断', hint: ''},
    notify_params: {title: '🔔 通知参数 · 验证码有效期 / 限流 / 通知节流', hint: ''},
  };
  const c = conf[mode] || conf.change;
  const t = document.getElementById('akCardTitle');
  const h = document.getElementById('akCardHint');
  if (t) t.textContent = c.title;
  if (h) h.textContent = c.hint;
  const AK_MODE_CAPS = {
    change: 'Change', reset: 'Reset', bind: 'Bind',
    security: 'Security', notify_params: 'NotifyParams',
  };
  Object.keys(AK_MODE_CAPS).forEach(function (m) {
    const cap = AK_MODE_CAPS[m];
    const box = document.getElementById('akMode' + cap);
    if (box) box.style.display = (m === mode) ? '' : 'none';
    const btn = document.getElementById('akTab' + cap);
    if (btn) btn.className = (m === mode) ? 'ak-tab active' : 'ak-tab';
  });
  const rm = document.getElementById('akResetMsg');
  if (rm) rm.textContent = '';
  const bm = document.getElementById('akBindMsg');
  if (bm) bm.textContent = '';
  // 离开绑定模式时重置解锁态，再次进入必须重新验密码
  if (mode !== 'bind') {
    const unlocked = document.getElementById('akBindUnlocked');
    const back = document.getElementById('akBindLockedBack');
    const pw = document.getElementById('akBindPw');
    if (unlocked) unlocked.style.display = 'none';
    if (back) back.style.display = '';
    if (pw) pw.value = '';
  }
  const sm = document.getElementById('secMsg');
  if (sm) sm.textContent = '';
  akRenderFlow(mode, 0, -1);
  refreshSecVerifyUi();
  if (mode === 'bind') {
    window.__HDS_BIND_TOKEN__ = '';
    const bp = document.getElementById('akBindPw');
    const bc = document.getElementById('akBindCode');
    const bcr = document.getElementById('akBindCodeRow');
    const bu = document.getElementById('akBindUnlocked');
    const bb = document.getElementById('akBindLockedBack');
    const bvm = document.getElementById('akBindVerifyMsg');
    if (bp) bp.value = '';
    if (bc) bc.value = '';
    if (bcr) bcr.style.display = 'none';
    if (bu) bu.style.display = 'none';
    if (bb) bb.style.display = '';
    if (bvm) bvm.textContent = '';
    loadSecurityStatus().then(refreshBindVerifyUi);
  }
  if (mode !== 'notify_params') {
    npResetUnlock();
  }
  if (mode !== 'security' && mode !== 'notify_params') {
    window.__HDS_SEC_TOKEN__ = '';
    const locked = document.getElementById('secLocked');
    const unlocked = document.getElementById('secUnlocked');
    if (locked) locked.style.display = '';
    if (unlocked) unlocked.style.display = 'none';
    const pw = document.getElementById('secPw');
    if (pw) pw.value = '';
    const code = document.getElementById('secCode');
    if (code) code.value = '';
  } else {
    const cr = document.getElementById('secCodeRow');
    if (cr) cr.style.display = 'none';
    const code = document.getElementById('secCode');
    if (code) code.value = '';
    loadSecurityStatus();
  }
  const pp = document.getElementById('permPw');
  const pc = document.getElementById('permCode');
  if (pp) pp.value = '';
  if (pc) pc.value = '';
  permResetUnlock();
}
function onSecPwInput() {
  const cr = document.getElementById('secCodeRow');
  if (cr) cr.style.display = 'none';
  const code = document.getElementById('secCode');
  if (code) code.value = '';
}
function refreshBindVerifyUi() {
  const on = !!window.__HDS_2FA_ENABLED__;
  const pwOnly = document.getElementById('akBindPwOnlyBtn');
  const sendCode = document.getElementById('akBindSendCodeBtn');
  const codeRow = document.getElementById('akBindCodeRow');
  if (pwOnly) pwOnly.style.display = on ? 'none' : '';
  if (sendCode) sendCode.style.display = on ? '' : 'none';
  if (codeRow && !on) codeRow.style.display = 'none';
  const tab = document.getElementById('akTabBind');
  const hint = document.getElementById('akCardHint');
  if (tab && tab.classList.contains('active') && hint) {
    hint.textContent = on
      ? '需验证管理密码与通知验证码后解锁；通知渠道在验证成功后显示。'
      : '需验证当前管理密码；绑定后可在忘记密码时接收验证码。';
  }
}
// 统一按「登录二次认证」开关刷新验证身份按钮：开启才发验证码，关闭只需管理密码
function refreshSecVerifyUi() {
  const on = !!window.__HDS_2FA_ENABLED__;
  const pairs = [
    ['secPwOnlyBtn', 'secSendCodeBtn', 'secCodeRow'],
    ['npPwOnlyBtn', 'npSendCodeBtn', 'npCodeRow'],
    ['permPwOnlyBtn', 'permSendCodeBtn', 'permCodeRow'],
    ['ncAssetPwOnlyBtn', 'ncAssetSendCodeBtn', 'ncAssetCodeBox'],
  ];
  pairs.forEach(function (ids) {
    const pwOnly = document.getElementById(ids[0]);
    const sendCode = document.getElementById(ids[1]);
    const codeRow = document.getElementById(ids[2]);
    if (pwOnly) pwOnly.style.display = on ? 'none' : '';
    if (sendCode) sendCode.style.display = on ? '' : 'none';
    if (!on && codeRow) codeRow.style.display = 'none';
  });
}
function onBindPwInput() {
  const cr = document.getElementById('akBindCodeRow');
  const bc = document.getElementById('akBindCode');
  const bu = document.getElementById('akBindUnlocked');
  const bb = document.getElementById('akBindLockedBack');
  const vm = document.getElementById('akBindVerifyMsg');
  window.__HDS_BIND_TOKEN__ = '';
  if (cr) cr.style.display = 'none';
  if (bc) bc.value = '';
  if (bu) bu.style.display = 'none';
  if (bb) bb.style.display = '';
  if (vm) vm.textContent = '';
  akRenderFlow('bind', 0, -1);
}
function showBindUnlocked() {
  const unlocked = document.getElementById('akBindUnlocked');
  const back = document.getElementById('akBindLockedBack');
  const vm = document.getElementById('akBindVerifyMsg');
  if (unlocked) unlocked.style.display = '';
  if (back) back.style.display = 'none';
  if (vm) { vm.textContent = '身份验证通过，可配置通知渠道'; vm.style.color = 'var(--green)'; }
  akRenderFlow('bind', 2, -1);
  loadAdminNotifyTargets();
}
async function verifyAdminPwForBind() {
  const pw = (document.getElementById('akBindPw') || {}).value || '';
  const vm = document.getElementById('akBindVerifyMsg');
  if (!pw) { showToast('请输入管理密码', false); return; }
  try {
    const r = await fetch('/api/ha_data_store/admin/verify', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({password: pw})
    });
    const j = await r.json();
    if (!j.success) {
      if (vm) { vm.textContent = j.error || '管理密码错误'; vm.style.color = 'var(--red)'; }
      akRenderFlow('bind', 0, 0);
      return;
    }
    window.__HDS_BIND_TOKEN__ = '';
    showBindUnlocked();
  } catch (e) {
    if (vm) { vm.textContent = '验证失败：' + e; vm.style.color = 'var(--red)'; }
  }
}
async function sendBindSecCode() {
  const pw = (document.getElementById('akBindPw') || {}).value || '';
  const vm = document.getElementById('akBindVerifyMsg');
  if (!pw) { showToast('请先填写管理密码', false); return; }
  try {
    const r = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: 'send_sensitive_code', admin_password: pw})
    });
    const j = await r.json();
    if (vm) { vm.textContent = j.success ? (j.message || '验证码已发送') : (j.error || '发送失败');
              vm.style.color = j.success ? 'var(--green)' : 'var(--red)'; }
    if (!j.success) { akRenderFlow('bind', 0, 0); return; }
    const cr = document.getElementById('akBindCodeRow');
    if (cr) cr.style.display = '';
    akRenderFlow('bind', 1, -1);
    const bc = document.getElementById('akBindCode');
    if (bc) bc.focus();
  } catch (e) { if (vm) { vm.textContent = '请求失败：' + e; vm.style.color = 'var(--red)'; } }
}
async function verifyBindIdentity() {
  const pw = (document.getElementById('akBindPw') || {}).value || '';
  const code = String((document.getElementById('akBindCode') || {}).value || '').trim();
  const vm = document.getElementById('akBindVerifyMsg');
  if (!pw) { showToast('请输入管理密码', false); return; }
  if (!/^\d{6}$/.test(code)) { showToast('请输入 6 位验证码', false); return; }
  try {
    const r = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: 'verify', admin_password: pw, code: code})
    });
    const j = await r.json();
    if (!j.success) {
      if (vm) { vm.textContent = j.error || '验证失败'; vm.style.color = 'var(--red)'; }
      akRenderFlow('bind', 1, 1);
      return;
    }
    window.__HDS_BIND_TOKEN__ = j.unlock_token || '';
    showBindUnlocked();
  } catch (e) { if (vm) { vm.textContent = '请求失败：' + e; vm.style.color = 'var(--red)'; } }
}
function _bindAuthExpired(j) {
  if (j && !j.success && /管理密码错误|二次认证失败|验证码/.test(j.error || '')) {
    window.__HDS_BIND_TOKEN__ = '';
    const bu = document.getElementById('akBindUnlocked');
    const bb = document.getElementById('akBindLockedBack');
    const cr = document.getElementById('akBindCodeRow');
    const bc = document.getElementById('akBindCode');
    const vm = document.getElementById('akBindVerifyMsg');
    if (bu) bu.style.display = 'none';
    if (bb) bb.style.display = '';
    if (bc) bc.value = '';
    if (cr && window.__HDS_2FA_ENABLED__) cr.style.display = '';
    if (vm) { vm.textContent = '验证已失效，请重新验证身份'; vm.style.color = 'var(--red)'; }
    akRenderFlow('bind', 0, 0);
    return true;
  }
  return false;
}
async function sendAdminResetCode() {
  const msg = document.getElementById('akResetMsg');
  try {
    const r = await fetch('/api/ha_data_store/admin/reset_code', {method:'POST'});
    const j = await r.json();
    if (msg) { msg.textContent = j.success ? (j.message || '验证码已发送') : (j.error || '发送失败');
               msg.style.color = j.success ? 'var(--green)' : 'var(--red)'; }
    akRenderFlow('reset', j.success ? 1 : 0, j.success ? -1 : 0);
  } catch (e) { if (msg) { msg.textContent = '请求失败：' + e; msg.style.color = 'var(--red)'; } }
}
async function submitAdminResetPw() {
  const code = String((document.getElementById('akResetCode') || {}).value || '').trim();
  const p1 = (document.getElementById('akResetNewPw') || {}).value || '';
  const p2 = (document.getElementById('akResetNewPw2') || {}).value || '';
  const msg = document.getElementById('akResetMsg');
  if (p1.length < 6) { showToast('新密码至少 6 位', false); return; }
  if (p1 !== p2) { showToast('两次新密码不一致', false); return; }
  try {
    const r = await fetch('/api/ha_data_store/admin/reset_password', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({code: code, new_password: p1})
    });
    const j = await r.json();
    if (!j.success) { akRenderFlow('reset', 1, 1); showToast('重置失败: ' + (j.error || ''), false); return; }
    akRenderFlow('reset', 3, -1);
    showToast('密码已重置，请重新登录', true);
    setTimeout(function () { location.href = '/api/ha_data_store/db_viewer'; }, 800);
  } catch (e) { showToast('请求失败', false); }
}

function _akBindDevices() { return window.__HDS_NOTIFY_DEVICES__ || []; }
function _akBindDeviceOptions(sel, allowCustom) {
  let h = '<option value="">-- 选择通知设备 --</option>';
  _akBindDevices().forEach(function (d) {
    const s = String(d.service || '');
    if (!s) return;
    h += '<option value="' + escAttr(s) + '"' + (s === sel ? ' selected' : '') + '>'
      + escHtml(d.name || s) + '（' + escHtml(s) + '）</option>';
  });
  if (allowCustom) h += '<option value="__custom__">✏️ 手动填写设备标识</option>';
  return h;
}
function akBindRowHtml(i, ch) {
  ch = ch || {type: 'builtin', target: '', device: ''};
  const t = ch.type || 'builtin';
  const isCustom = t === 'service' && ch.device
    && !_akBindDevices().some(function (d) { return d.service === ch.device; });
  const devSel = isCustom ? '__custom__' : (ch.device || '');
  return '<div class="sec-panel sec-channel-row" data-idx="' + i + '">'
    + '<div class="sec-panel-hd"><span>📡 渠道 ' + (i + 1) + '</span>'
    + '<button type="button" class="sec-ch-del" onclick="akBindRemoveRow(' + i + ')">✕ 删除</button></div>'
    + '<div class="sec-ch-field"><label>通知渠道类型</label>'
    + '<select id="akBindType_' + i + '" onchange="akBindRowTypeChange(' + i + ')">'
    + '<option value="builtin"' + (t === 'builtin' ? ' selected' : '') + '>集成本身（ha_data_store.send_notification）</option>'
    + '<option value="entity"' + (t === 'entity' ? ' selected' : '') + '>实体写入（text.* / input_text.*）</option>'
    + '<option value="service"' + (t === 'service' ? ' selected' : '') + '>其他通知服务（domain.service）</option>'
    + '</select></div>'
    + '<div id="akBindBuiltin_' + i + '" class="sec-ch-group" style="display:' + (t === 'builtin' ? '' : 'none') + '">'
    + '<div class="sec-ch-field"><label>通知设备</label>'
    + '<div class="sec-ch-inline"><select id="akBindTarget_' + i + '">'
    + _akBindDeviceOptions(ch.target || '', false) + '</select>'
    + '<button type="button" onclick="akBindReloadDevices()">🔄 加载</button></div></div></div>'
    + '<div id="akBindEntityRow_' + i + '" class="sec-ch-group" style="display:' + (t === 'entity' ? '' : 'none') + '">'
    + '<div class="sec-ch-field"><label>实体 ID（text.* / input_text.*）</label>'
    + '<input id="akBindEntity_' + i + '" value="' + escAttr(ch.target || '') + '" placeholder="例如 text.clawbot_send_message"></div></div>'
    + '<div id="akBindService_' + i + '" class="sec-ch-group" style="display:' + (t === 'service' ? '' : 'none') + '">'
    + '<div class="sec-ch-field"><label>通知渠道（domain.service）</label>'
    + '<div class="sec-ch-inline">'
    + '<input id="akBindSvc_' + i + '" value="' + escAttr(t === 'service' ? (ch.target || '') : '') + '" oninput="akBindChannelInput(' + i + ')" onblur="akBindCheckChannel(' + i + ')" placeholder="例如 ha_harmony_pushkit.send_message">'
    + '<span class="sec-ch-check" id="akBindCheck_' + i + '"></span></div></div>'
    + '<div class="sec-ch-field"><label>该渠道下的通知设备</label>'
    + '<select id="akBindDevice_' + i + '" onchange="akBindDeviceSelChange(' + i + ')">'
    + _akBindDeviceOptions(devSel, true) + '</select>'
    + '<input id="akBindDeviceCustom_' + i + '" value="' + escAttr(isCustom ? ch.device : '') + '" placeholder="或手动填写设备标识" style="display:' + (isCustom ? '' : 'none') + ';margin-top:8px"></div></div>'
    + '</div>';
}
function akBindCollectChannels() {
  const box = document.getElementById('akBindRows');
  if (!box) return [];
  const count = box.querySelectorAll('.sec-channel-row').length;
  const out = [];
  for (let i = 0; i < count; i++) {
    const t = (document.getElementById('akBindType_' + i) || {}).value || 'builtin';
    let ch = {type: t, target: ''};
    if (t === 'builtin') ch.target = (document.getElementById('akBindTarget_' + i) || {}).value || '';
    else if (t === 'entity') ch.target = ((document.getElementById('akBindEntity_' + i) || {}).value || '').trim();
    else {
      ch.target = ((document.getElementById('akBindSvc_' + i) || {}).value || '').trim();
      const dv = (document.getElementById('akBindDevice_' + i) || {}).value || '';
      ch.device = dv === '__custom__'
        ? ((document.getElementById('akBindDeviceCustom_' + i) || {}).value || '').trim() : dv;
    }
    out.push(ch);
  }
  return out;
}
function akBindRenderRows(channels) {
  const box = document.getElementById('akBindRows');
  if (!box) return;
  const list = (channels && channels.length) ? channels : [{type: 'builtin', target: '', device: ''}];
  window.__HDS_BIND_CHANNELS__ = list;
  box.innerHTML = list.map(function (ch, i) { return akBindRowHtml(i, ch); }).join('');
  const cur = document.getElementById('akBindCurrent');
  if (cur) cur.textContent = '共配置 ' + list.length + ' 个安全通知渠道；验证码与告警将同时发送到全部渠道';
}
function akBindAddRow() {
  const list = akBindCollectChannels();
  list.push({type: 'builtin', target: '', device: ''});
  akBindRenderRows(list);
}
function akBindRemoveRow(idx) {
  const list = akBindCollectChannels();
  list.splice(idx, 1);
  akBindRenderRows(list.length ? list : [{type: 'builtin', target: '', device: ''}]);
}
function akBindRowTypeChange(idx) {
  const list = akBindCollectChannels();
  const t = (document.getElementById('akBindType_' + idx) || {}).value || 'builtin';
  list[idx] = {type: t, target: '', device: ''};
  akBindRenderRows(list);
}
function akBindChannelInput(idx) {
  window.__hdsBindCheckTimers = window.__hdsBindCheckTimers || {};
  clearTimeout(window.__hdsBindCheckTimers[idx]);
  window.__hdsBindCheckTimers[idx] = setTimeout(function () { akBindCheckChannel(idx); }, 350);
}
async function akBindCheckChannel(idx) {
  const el = document.getElementById('akBindCheck_' + idx);
  const v = ((document.getElementById('akBindSvc_' + idx) || {}).value || '').trim();
  if (!el) return;
  if (!v) { el.textContent = ''; el.style.color = ''; return; }
  const seqs = window.__hdsBindCheckSeqs || (window.__hdsBindCheckSeqs = {});
  const seq = (seqs[idx] || 0) + 1;
  seqs[idx] = seq;
  try {
    const r = await fetch('/api/ha_data_store/admin/security?check_channel=' + encodeURIComponent(v));
    const j = await r.json();
    if (seq !== seqs[idx]) return;
    if (!j.success) { el.textContent = ''; return; }
    if (j.exists) { el.textContent = '✔'; el.style.color = 'var(--green)'; }
    else { el.textContent = '没有该渠道'; el.style.color = 'var(--red)'; }
  } catch (e) { /* 校验失败不阻塞输入 */ }
}
function akBindDeviceSelChange(idx) {
  const v = (document.getElementById('akBindDevice_' + idx) || {}).value || '';
  const dc = document.getElementById('akBindDeviceCustom_' + idx);
  if (dc) dc.style.display = v === '__custom__' ? '' : 'none';
}
async function loadAdminNotifyTargets() {
  const prev = akBindCollectChannels();
  const msg = document.getElementById('akBindMsg');
  try {
    const r = await fetch('/api/ha_data_store/admin/security');
    const j = await r.json();
    if (!j.success) { if (msg) msg.textContent = j.error || '加载失败'; return; }
    window.__HDS_NOTIFY_DEVICES__ = j.notify_devices || [];
    if (j.two_factor_enabled !== undefined) window.__HDS_2FA_ENABLED__ = !!j.two_factor_enabled;
    akBindRenderRows((j.notify_channels && j.notify_channels.length) ? j.notify_channels : prev);
    (window.__HDS_BIND_CHANNELS__ || []).forEach(function (ch, i) {
      if (ch.type === 'service' && ch.target) akBindCheckChannel(i);
    });
    if (msg) msg.textContent = '';
  } catch (e) { if (msg) msg.textContent = '加载失败：' + e; }
}
function akBindReloadDevices() { return loadAdminNotifyTargets(); }
async function _postBindChannel(body, okMsg) {
  const pw = (document.getElementById('akBindPw') || {}).value || '';
  const msg = document.getElementById('akBindMsg');
  const code = window.__HDS_2FA_ENABLED__ ? String((document.getElementById('akBindCode') || {}).value || '').trim() : '';
  body.admin_password = pw;
  body.code = code;
  body.unlock_token = window.__HDS_BIND_TOKEN__ || '';
  try {
    const r = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
    });
    const j = await r.json();
    if (msg) { msg.textContent = j.success ? (okMsg || j.message || '已保存') : (j.error || '操作失败');
               msg.style.color = j.success ? 'var(--green)' : 'var(--red)'; }
    if (j.success) { akRenderFlow('bind', 3, -1); loadAdminNotifyTargets(); }
    else { akRenderFlow('bind', 2, 2); _bindAuthExpired(j); }
    return j;
  } catch (e) { if (msg) { msg.textContent = '请求失败：' + e; msg.style.color = 'var(--red)'; } return null; }
}
async function saveBindChannels() {
  const clean = akBindCollectChannels().filter(function (c) {
    return (c.target || '').trim() !== '' || (c.device || '').trim() !== '';
  });
  if (!clean.length) { showToast('请至少配置一个通知渠道', false); return; }
  await _postBindChannel({action: 'set_notify_channels', channels: clean}, '通知渠道已保存');
}
async function testBindChannels() {
  const j = await _postBindChannel({action: 'test_notify_channel'}, '');
  if (j && Array.isArray(j.results)) {
    const msg = document.getElementById('akBindMsg');
    if (msg) {
      msg.textContent = j.message + '：' + j.results.map(function (r, i) {
        return '渠道' + (i + 1) + (r.ok ? ' ✔' : ' ✕ ' + r.error);
      }).join('；');
      msg.style.color = j.success ? 'var(--green)' : 'var(--red)';
    }
  }
}
async function sendSensitive2FACode() {
  const pw = (document.getElementById('akBindPw') || {}).value || '';
  const msg = document.getElementById('akBindMsg');
  if (!pw) { showToast('请先填写管理密码', false); return; }
  try {
    const r = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: 'send_sensitive_code', admin_password: pw})
    });
    const j = await r.json();
    if (msg) { msg.textContent = j.success ? (j.message || '验证码已发送') : (j.error || '发送失败');
               msg.style.color = j.success ? 'var(--green)' : 'var(--red)'; }
  } catch (e) { if (msg) { msg.textContent = '请求失败：' + e; msg.style.color = 'var(--red)'; } }
}
async function loadSecurityStatus() {
  try {
    const r = await fetch('/api/ha_data_store/admin/security');
    const j = await r.json();
    if (!j.success) return;
    if (j.two_factor_enabled !== undefined) window.__HDS_2FA_ENABLED__ = !!j.two_factor_enabled;
    const channels = Array.isArray(j.notify_channels) ? j.notify_channels : [];
    const chShort = channels.length ? (channels.length + ' 个渠道') : '未配置';
    const chDetail = channels.length ? channels.map(function (c) {
      return c.type === 'entity' ? ('实体 ' + c.target)
        : (c.type === 'service' ? ('渠道 ' + c.target + (c.device ? (' · ' + c.device) : '')) : ('内置 ' + c.target));
    }).join('；') : '尚未配置安全通知渠道，点击右侧「配置」添加';
    const on = !!j.two_factor_enabled;
    const n = j.trusted_devices || 0;
    const active = !!(j.lockdown && j.lockdown.active);
    const _set = function (id, text, cls, title) {
      const e = document.getElementById(id);
      if (!e) return;
      e.textContent = text;
      if (cls !== undefined) e.className = cls;
      if (title !== undefined) e.setAttribute('title', title);
    };
    _set('secOv2fa', on ? '已开启' : '已关闭', on ? 'ok' : '');
    _set('secOvTrusted', n + ' 台', n ? 'ok' : '');
    _set('secOvChannel', chShort, channels.length ? 'ok' : '', chDetail);
    _set('secOvLockdown', active ? '熔断中' : '正常', active ? 'warn' : 'ok');
    _set('sec2faBadge', on ? '已开启' : '未开启', 'sec-badge' + (on ? ' ok' : ''));
    _set('secTrustedBadge', n + ' 台', 'sec-badge' + (n ? ' ok' : ''));
    _set('secLockdownBadge', active ? '熔断中' : '正常', 'sec-badge' + (active ? ' warn' : ' ok'));
    const sel2 = document.getElementById('sec2faSel');
    if (sel2) sel2.value = on ? '1' : '0';
    const tr = document.getElementById('secTrusted');
    if (tr) tr.textContent = n > 0
      ? ('当前有 ' + n + ' 台已信任设备；清除后所有设备下次登录均需通知验证码。')
      : '暂无已信任设备；开启二次认证后新设备登录需通知验证码。';
    const banner = document.getElementById('secLockdownBanner');
    const info = document.getElementById('secLockdownInfo');
    const ub = document.getElementById('secUnlockBtn');
    if (banner) banner.style.display = active ? '' : 'none';
    if (ub) ub.style.display = active ? '' : 'none';
    const lockCodeRow = document.getElementById('secLockCodeRow');
    if (lockCodeRow) lockCodeRow.style.display = (active && on) ? 'flex' : 'none';
    // 熔断期跳过「验证身份」阶段，直接展示强认证解锁横幅（后端此时会拦截其它 action）
    document.querySelectorAll('#secUnlocked > .sec-panel, #secUnlocked > .form-actions').forEach(function (el) {
      el.style.display = active ? 'none' : '';
    });
    if (active) {
      const locked0 = document.getElementById('secLocked');
      const unlocked0 = document.getElementById('secUnlocked');
      if (locked0) locked0.style.display = 'none';
      if (unlocked0) unlocked0.style.display = '';
    }
    const tabSec = document.getElementById('akTabSecurity');
    if (tabSec) tabSec.textContent = active ? '⚠️ 安全设置' : '🛡️ 安全设置';
    if (active && info) info.textContent = '触发时间 ' + (j.lockdown.time || '-') + ' · 来源 IP ' +
      (j.lockdown.ip || '-') + ' · 已关闭：前端执行SQL、数据库修改、实体网络控制（状态已持久化，重启不自动解除；'
      + '可在 HA「设备与服务」关闭「登录安全熔断」开关恢复）';
    refreshBindVerifyUi();
    refreshChange2faUi();
    refreshSecVerifyUi();
    if (j.code_params) {
      const npMap = {
        npCodeTtl: 'code_ttl', npCodeMaxFails: 'code_max_fails',
        npRateMinGap: 'rate_min_gap', npRateWindow: 'rate_window',
        npRateMax: 'rate_max', npNotifyMinGap: 'notify_min_gap',
      };
      Object.keys(npMap).forEach(function (id) {
        const el = document.getElementById(id);
        if (el && j.code_params[npMap[id]] != null) el.value = j.code_params[npMap[id]];
      });
    }
    // 只有服务端明确返回配置字段时才覆写本地缓存；缺失字段（如非管理会话摘要）不得当空列表清空（审查 H4）
    if (Array.isArray(j.allowed_fs_roots) || Array.isArray(j.builtin_fs_roots)) {
      secRenderFsRoots(
        Array.isArray(j.allowed_fs_roots) ? j.allowed_fs_roots : (window.__HDS_FS_ROOTS__ || []),
        Array.isArray(j.builtin_fs_roots) ? j.builtin_fs_roots : []
      );
      window.__HDS_FS_ROOTS_LOADED__ = true;
    } else if (window.__HDS_FS_ROOTS_LOADED__ !== true) {
      secRenderFsRoots([], []);
    }
    if (Array.isArray(j.notification_asset_dirs)) {
      ncRenderAssetDirs(j.notification_asset_dirs);
      window.__HDS_NOTIFY_ASSET_DIRS_LOADED__ = true;
    } else if (window.__HDS_NOTIFY_ASSET_DIRS_LOADED__ !== true && !window.__HDS_NOTIFY_ASSET_DIRS__) {
      ncRenderAssetDirs([]);
    }
    if (j.notification_retention_days !== undefined && j.notification_retention_days !== null) {
      ncRenderRetention(j.notification_retention_days);
    }
  } catch (e) { /* 安全状态加载失败不阻塞页面 */ }
}
function secRenderFsRoots(roots, builtin) {
  const list = document.getElementById('secFsRootsList');
  const badge = document.getElementById('secFsRootsBadge');
  const built = document.getElementById('secFsBuiltin');
  const count = document.getElementById('secFsRootsCount');
  if (built) built.innerHTML = (builtin || []).map(function (r) {
    return '<span class="fsroots-chip">' + escHtml(r.replace(/^\//, '')) + '</span>';
  }).join('');
  window.__HDS_FS_ROOTS__ = (roots || []).slice();
  if (badge) badge.textContent = (roots || []).length + ' 个自定义';
  if (count) count.textContent = '（' + (roots || []).length + ' / 10）';
  if (list) {
    list.innerHTML = (roots || []).length
      ? roots.map(function (r) {
          return '<div class="fsroots-item"><code>' + escHtml(r) + '</code>'
            + '<button class="btn-del" style="font-size:11px;padding:2px 8px" onclick="secDelFsRoot(\''
            + escJsAttr(r) + '\')">删除</button></div>';
        }).join('')
      : '<div class="hint">未添加自定义根目录</div>';
  }
}
async function secSetFsRoots(roots, okMsg) {
  const j = await _secPost(_secBody({action: 'set_fs_roots', roots: roots}), okMsg);
  if (j && j.success) await loadSecurityStatus();
}
function secDirsUrl(path, check) {
  return '/api/ha_data_store/backup/dirs?path=' + encodeURIComponent(path || '')
    + (check ? '&check=1' : '');
}
function secDirsFetchOptions(check) {
  // 解锁令牌只能放请求头，禁止进入 URL query/浏览器历史/访问日志（审查 H6/M23）
  if (!check || !window.__HDS_SEC_TOKEN__) return undefined;
  return { headers: { 'X-HDS-Unlock-Token': window.__HDS_SEC_TOKEN__ } };
}
let _secFsRootTimer = null;
function secScheduleFsRootCheck() {
  clearTimeout(_secFsRootTimer);
  _secFsRootTimer = setTimeout(secCheckFsRoot, 250);
}
async function secCheckFsRoot() {
  const inp = document.getElementById('secFsRootInput');
  const hint = document.getElementById('secFsRootCheck');
  const btn = document.getElementById('secFsRootAddBtn');
  const val = ((inp || {}).value || '').trim();
  const seq = (window.__HDS_FS_ROOT_SEQ__ || 0) + 1;
  window.__HDS_FS_ROOT_SEQ__ = seq;
  window.__HDS_FS_ROOT_VALID__ = '';
  if (btn) btn.disabled = true;
  if (!val) {
    if (hint) { hint.textContent = '输入绝对路径后自动检查是否在允许范围内并可访问。'; hint.style.color = ''; }
    return;
  }
  if (val.charAt(0) !== '/') {
    if (hint) { hint.textContent = '❌ 必须是绝对路径（以 / 开头）'; hint.style.color = 'var(--red)'; }
    return;
  }
  try {
    const r = await fetch(secDirsUrl(val, true), secDirsFetchOptions(true));
    const j = await r.json();
    if (seq !== window.__HDS_FS_ROOT_SEQ__) return;
    if (!j.success) {
      if (hint) { hint.textContent = '❌ ' + (j.error || '目录不可访问'); hint.style.color = 'var(--red)'; }
      return;
    }
    window.__HDS_FS_ROOT_VALID__ = j.path;
    if (hint) {
      hint.textContent = '✅ 目录有效：' + j.path + '（' + (j.dirs || []).length + ' 个子目录）';
      hint.style.color = 'var(--green)';
    }
    const roots = (window.__HDS_FS_ROOTS__ || []).slice();
    if (btn) btn.disabled = roots.length >= 10 || roots.indexOf(j.path) >= 0;
  } catch (e) {
    if (hint) { hint.textContent = '❌ 检查失败：' + e; hint.style.color = 'var(--red)'; }
  }
}
function secBrowseFsRoot() {
  pickDir('secFsRootInput', {check: true});
}
async function secAddFsRoot() {
  const inp = document.getElementById('secFsRootInput');
  const val = ((inp || {}).value || '').trim();
  if (!val) { showToast('请输入绝对路径', false); return; }
  await secCheckFsRoot();
  const path = window.__HDS_FS_ROOT_VALID__;
  const hint = document.getElementById('secFsRootCheck');
  if (!path) {
    showToast((hint && hint.textContent) || '目录不合法', false);
    return;
  }
  const roots = (window.__HDS_FS_ROOTS__ || []).slice();
  if (roots.length >= 10) { showToast('最多允许 10 个自定义根目录', false); return; }
  if (roots.indexOf(path) >= 0) { showToast('该根目录已存在', false); return; }
  const j = await secSetFsRoots(roots.concat([path]), '自定义根目录已添加');
  if (j && j.success && inp) { inp.value = ''; secCheckFsRoot(); }
}
async function secDelFsRoot(r) {
  const roots = (window.__HDS_FS_ROOTS__ || []).filter(function (x) { return x !== r; });
  await secSetFsRoots(roots, '自定义根目录已删除');
}
// ── 通知中心：附件代理的信任目录（每目录可单独限定文件后缀） ──
let _ncAssetDirs = [];
let _ncPendingDirs = null;
function ncLoadAssetDirs() {
  return loadSecurityStatus().then(function () {
    if (window.__HDS_NOTIFY_ASSET_DIRS_LOADED__ === true && Array.isArray(window.__HDS_NOTIFY_ASSET_DIRS__)) {
      ncRenderAssetDirs(window.__HDS_NOTIFY_ASSET_DIRS__);
    }
    ncShowAuthBox(!window.__HDS_SEC_TOKEN__);
  });
}
function ncShowAuthBox(show, reason) {
  const box = document.getElementById('ncAssetAuthBox');
  if (box) box.style.display = show ? '' : 'none';
  const dirsCard = document.getElementById('ncAssetDirsCard');
  if (dirsCard) dirsCard.style.display = show ? 'none' : '';
  const retentionCard = document.getElementById('ncRetentionCard');
  if (retentionCard) retentionCard.style.display = show ? 'none' : '';
  if (show) {
    const cr = document.getElementById('ncAssetCodeBox');
    const code = document.getElementById('ncAssetCode');
    if (cr) cr.style.display = 'none';
    if (code) code.value = '';
  }
  refreshSecVerifyUi();
  const msg = document.getElementById('ncAssetAuthMsg');
  if (msg && reason) { msg.textContent = reason; msg.style.color = 'var(--accent)'; }
}
function ncOnAssetPwInput() {
  const cr = document.getElementById('ncAssetCodeBox');
  const code = document.getElementById('ncAssetCode');
  const msg = document.getElementById('ncAssetAuthMsg');
  if (cr) cr.style.display = 'none';
  if (code) code.value = '';
  if (msg) msg.textContent = '';
}
async function ncSendAssetCode() {
  const pw = (document.getElementById('ncAssetPw') || {}).value || '';
  const msg = document.getElementById('ncAssetAuthMsg');
  if (!pw) { showToast('请先填写管理密码', false); return; }
  const j = await _secPost({action: 'send_sensitive_code', admin_password: pw}, '');
  if (msg) {
    msg.textContent = j ? (j.error || j.message || '验证码已发送') : '发送失败';
    msg.style.color = j && j.success ? 'var(--green)' : 'var(--red)';
  }
  if (!j || !j.success) return;
  const cr = document.getElementById('ncAssetCodeBox');
  const code = document.getElementById('ncAssetCode');
  if (cr) cr.style.display = '';
  if (code) code.focus();
  showToast(j.message || '验证码已发送', true);
}
async function ncVerifyAssetIdentity() {
  const pw = (document.getElementById('ncAssetPw') || {}).value || '';
  const code = (document.getElementById('ncAssetCode') || {}).value || '';
  const msg = document.getElementById('ncAssetAuthMsg');
  if (!pw) { showToast('请输入管理密码', false); return; }
  if (window.__HDS_2FA_ENABLED__ && !/^\d{6}$/.test(code)) { showToast('请输入 6 位验证码', false); return; }
  const j = await _secPost({action: 'verify', admin_password: pw, code: code}, '');
  if (!j || !j.success) {
    if (msg) { msg.textContent = (j && j.error) || '验证失败'; msg.style.color = 'var(--red)'; }
    return;
  }
  window.__HDS_SEC_TOKEN__ = j.unlock_token || '';
  ncShowAuthBox(false);
  if (_ncPendingDirs) {
    const dirs = _ncPendingDirs;
    _ncPendingDirs = null;
    await ncSetAssetDirs(dirs, '可信任目录已保存');
  } else {
    showToast('身份验证通过，可保存信任目录', true);
  }
  await loadSecurityStatus();
}
function ncRenderAssetDirs(dirs) {
  _ncAssetDirs = (dirs || []).map(function (d) {
    return {dir: String(d.dir || ''), exts: Array.isArray(d.exts) ? d.exts : []};
  });
  window.__HDS_NOTIFY_ASSET_DIRS__ = _ncAssetDirs.slice();
  const badge = document.getElementById('ncAssetDirsBadge');
  const list = document.getElementById('ncAssetDirsList');
  if (badge) badge.textContent = _ncAssetDirs.length + ' 个';
  if (list) {
    list.innerHTML = _ncAssetDirs.length
      ? _ncAssetDirs.map(function (d, i) {
          const exts = d.exts.length
            ? '<span class="nc-ext-chips">' + d.exts.map(function (e) {
                return '<span class="fsroots-chip nc-ext-chip">' + escHtml(e) + '</span>';
              }).join('') + '</span>'
            : '<span class="hint">不限后缀</span>';
          return '<div class="fsroots-item"><div class="nc-ext-row"><code>' + escHtml(d.dir) + '</code>'
            + exts + '</div>'
            + '<button class="btn-del" style="font-size:11px;padding:2px 8px" onclick="ncDelAssetDir('
            + i + ')">删除</button></div>';
        }).join('')
      : '<div class="hint">未添加可信任目录（仅内置 www/pobaby_package/_notify_tmp 可用）</div>';
  }
}
async function ncSetAssetDirs(dirs, okMsg) {
  const msg = document.getElementById('ncAssetMsg');
  const j = await _secPost(_secBody({action: 'set_notification_asset_dirs', dirs: dirs}), '');
  if (!j) {
    ncShowAuthBox(true, '当前处于登录安全熔断，请在「账户安全」完成强认证解锁');
    if (msg) { msg.textContent = '当前处于登录安全熔断，请先在「账户安全」完成强认证解锁';
               msg.style.color = 'var(--accent)'; }
    return null;
  }
  if (j.success) {
    _ncPendingDirs = null;
    ncRenderAssetDirs(j.notification_asset_dirs || dirs);
    ncShowAuthBox(false);
    if (msg) { msg.textContent = okMsg || '已保存'; msg.style.color = 'var(--green)'; }
    await loadSecurityStatus();
  } else {
    const err = j.error || '保存失败';
    if (/管理密码|验证码|身份|二次认证/.test(err)) {
      _ncPendingDirs = dirs;
      window.__HDS_SEC_TOKEN__ = '';
      ncShowAuthBox(true, '需要重新验证身份（上方输入管理密码'
        + (window.__HDS_2FA_ENABLED__ ? ' + 6 位验证码' : '') + '），通过后自动完成保存');
    }
    if (msg) { msg.textContent = err; msg.style.color = 'var(--red)'; }
  }
  return j;
}
function ncParseExts(text) {
  return String(text || '').split(/[,，\s;；]+/).map(function (s) { return s.trim().toLowerCase(); })
    .filter(Boolean).map(function (s) { return s.charAt(0) === '.' ? s : '.' + s; });
}
async function ncAddAssetDir() {
  const inp = document.getElementById('ncAssetDirInput');
  const extsInp = document.getElementById('ncAssetExtsInput');
  const dir = ((inp || {}).value || '').trim();
  if (!dir) { showToast('请输入目录路径', false); return; }
  const exts = ncParseExts((extsInp || {}).value || '');
  const bad = exts.filter(function (e) { return !/^\.[a-z0-9]{1,16}$/.test(e); });
  if (bad.length) { showToast('非法后缀：' + bad.join(', '), false); return; }
  const dirs = _ncAssetDirs.slice();
  if (dirs.some(function (d) { return d.dir === dir; })) { showToast('该目录已存在', false); return; }
  const j = await ncSetAssetDirs(dirs.concat([{dir: dir, exts: exts}]), '可信任目录已添加');
  if (j && j.success) { if (inp) inp.value = ''; if (extsInp) extsInp.value = ''; }
}
async function ncDelAssetDir(i) {
  const dirs = _ncAssetDirs.slice();
  if (i < 0 || i >= dirs.length) return;
  dirs.splice(i, 1);
  await ncSetAssetDirs(dirs, '可信任目录已删除');
}
function ncBrowseAssetDir() { pickDir('ncAssetDirInput', {check: true}); }
// ── 通知中心：历史保留天数（0 = 永久保存） ──
function ncRenderRetention(days) {
  const n = Number(days);
  const forever = !(n > 0);
  const inp = document.getElementById('ncRetentionDays');
  const chk = document.getElementById('ncRetentionForever');
  const badge = document.getElementById('ncRetentionBadge');
  if (chk) chk.checked = forever;
  if (inp) {
    if (!forever) inp.value = String(n);
    else if (!inp.value) inp.value = '90';
    inp.disabled = forever;   // 勾选永久保存 → 灰色锁定；取消勾选才可输入
  }
  if (badge) badge.textContent = forever ? '永久保存' : (n + ' 天');
  window.__HDS_NOTIFY_RETENTION__ = forever ? 0 : n;
}
function ncOnRetentionForeverChange() {
  const chk = document.getElementById('ncRetentionForever');
  const inp = document.getElementById('ncRetentionDays');
  const badge = document.getElementById('ncRetentionBadge');
  const forever = !!(chk && chk.checked);
  if (inp) {
    inp.disabled = forever;
    if (!forever && (!inp.value || Number(inp.value) <= 0)) inp.value = '90';
  }
  if (badge) badge.textContent = forever ? '永久保存' : ((parseInt((inp && inp.value) || '90', 10) || 90) + ' 天');
  const msg = document.getElementById('ncRetentionMsg');
  if (msg) msg.textContent = '';
}
async function ncSaveRetention() {
  const chk = document.getElementById('ncRetentionForever');
  const inp = document.getElementById('ncRetentionDays');
  const msg = document.getElementById('ncRetentionMsg');
  const forever = !!(chk && chk.checked);
  let days = 0;
  if (!forever) {
    days = parseInt((inp && inp.value) || '', 10);
    if (!isFinite(days) || days < 1 || days > 36500) {
      showToast('保留天数需为 1~36500 的整数，或勾选永久保存', false);
      return;
    }
  }
  const j = await _secPost(_secBody({action: 'set_notification_retention_days', days: days}), '');
  if (!j) {
    ncShowAuthBox(true, '当前处于登录安全熔断，请在「账户安全」完成强认证解锁');
    return;
  }
  if (j.success) {
    const saved = (j.notification_retention_days !== undefined && j.notification_retention_days !== null)
      ? j.notification_retention_days : days;
    ncRenderRetention(saved);
    ncShowAuthBox(false);
    if (msg) {
      msg.textContent = saved <= 0 ? '已保存：永久保存（不自动清理）' : ('已保存：保留 ' + saved + ' 天');
      msg.style.color = 'var(--green)';
    }
    await loadSecurityStatus();
  } else {
    const err = j.error || '保存失败';
    if (/管理密码|验证码|身份|二次认证/.test(err)) {
      window.__HDS_SEC_TOKEN__ = '';
      ncShowAuthBox(true, '需要重新验证身份（上方输入管理密码'
        + (window.__HDS_2FA_ENABLED__ ? ' + 6 位验证码' : '') + '）');
    }
    if (msg) { msg.textContent = err; msg.style.color = 'var(--red)'; }
  }
}
function _secBody(extra) {
  return Object.assign({
    admin_password: (document.getElementById('secPw') || {}).value || '',
    code: (document.getElementById('secCode') || {}).value || '',
    unlock_token: window.__HDS_SEC_TOKEN__ || ''
  }, extra || {});
}
async function verifySecIdentity() {
  const pw = (document.getElementById('secPw') || {}).value || '';
  const code = (document.getElementById('secCode') || {}).value || '';
  if (!pw) { showToast('请输入管理密码', false); return; }
  if (window.__HDS_2FA_ENABLED__ && !/^\d{6}$/.test(code)) { showToast('请输入 6 位验证码', false); return; }
  const body = {action: 'verify', admin_password: pw, code: code};
  const j = await _secPost(body, '');
  if (!j || !j.success) return;
  window.__HDS_SEC_TOKEN__ = j.unlock_token || '';
  const locked = document.getElementById('secLocked');
  const unlocked = document.getElementById('secUnlocked');
  if (locked) locked.style.display = 'none';
  if (unlocked) unlocked.style.display = '';
  await loadSecurityStatus();
  showToast('身份验证通过，安全设置已解锁', true);
}
async function _secPost(body, okMsg) {
  const msg = document.getElementById('secMsg');
  try {
    const r = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
    });
    if (r.status === 204) {
      if (msg) { msg.textContent = '当前处于登录安全熔断，请在上方完成强认证解锁'; msg.style.color = 'var(--accent)'; }
      await loadSecurityStatus();
      return null;
    }
    const j = await r.json();
    if (msg) { msg.textContent = j.success ? (okMsg || j.message || '已保存') : (j.error || '操作失败');
               msg.style.color = j.success ? 'var(--green)' : 'var(--red)'; }
    const a = body.action;
    if (j.success) {
      akRenderFlow('security', a === 'send_sensitive_code' ? 1 : (a === 'verify' ? 2 : 3), -1);
      if (a !== 'send_sensitive_code') loadSecurityStatus();
    } else {
      const idx = a === 'send_sensitive_code' ? 0 : (a === 'verify' ? 1 : 2);
      akRenderFlow('security', idx, idx);
    }
    return j;
  } catch (e) { if (msg) { msg.textContent = '请求失败：' + e; msg.style.color = 'var(--red)'; } return null; }
}
async function sendSecCode() {
  const pw = (document.getElementById('secPw') || {}).value || '';
  if (!pw) { showToast('请先填写管理密码', false); return; }
  const j = await _secPost({action: 'send_sensitive_code', admin_password: pw}, '');
  if (!j || !j.success) return;
  const cr = document.getElementById('secCodeRow');
  if (cr) cr.style.display = '';
  const code = document.getElementById('secCode');
  if (code) code.focus();
  showToast(j.message || '验证码已发送', true);
}
// ── 通知参数（验证码有效期 / 限流 / 通知节流，复用安全设置二次认证）──
function npResetUnlock() {
  const l = document.getElementById('npLocked');
  const u = document.getElementById('npUnlocked');
  const r = document.getElementById('npCodeRow');
  if (l) l.style.display = '';
  if (u) u.style.display = 'none';
  if (r) r.style.display = 'none';
  const pw = document.getElementById('npPw');
  const code = document.getElementById('npCode');
  if (pw) pw.value = '';
  if (code) code.value = '';
  const m = document.getElementById('npMsg');
  if (m) m.textContent = '';
}
async function sendNpCode() {
  const pw = (document.getElementById('npPw') || {}).value || '';
  if (!pw) { showToast('请先填写管理密码', false); return; }
  const j = await _secPost({action: 'send_sensitive_code', admin_password: pw}, '');
  if (!j || !j.success) return;
  const cr = document.getElementById('npCodeRow');
  if (cr) cr.style.display = '';
  const code = document.getElementById('npCode');
  if (code) code.focus();
  showToast(j.message || '验证码已发送', true);
}
async function verifyNpIdentity() {
  const pw = (document.getElementById('npPw') || {}).value || '';
  const code = (document.getElementById('npCode') || {}).value || '';
  if (!pw) { showToast('请输入管理密码', false); return; }
  if (window.__HDS_2FA_ENABLED__ && !/^\d{6}$/.test(code)) { showToast('请输入 6 位验证码', false); return; }
  const j = await _secPost({action: 'verify', admin_password: pw, code: code}, '');
  if (!j || !j.success) return;
  window.__HDS_SEC_TOKEN__ = j.unlock_token || '';
  const l = document.getElementById('npLocked');
  const u = document.getElementById('npUnlocked');
  if (l) l.style.display = 'none';
  if (u) u.style.display = '';
  akRenderFlow('notify_params', 2, -1);
  await loadSecurityStatus();
  showToast('身份验证通过，通知参数已解锁', true);
}
async function saveCodeParams() {
  const v = (id) => (document.getElementById(id) || {}).value || '';
  const params = {
    code_ttl: parseInt(v('npCodeTtl'), 10),
    code_max_fails: parseInt(v('npCodeMaxFails'), 10),
    rate_min_gap: parseInt(v('npRateMinGap'), 10),
    rate_window: parseInt(v('npRateWindow'), 10),
    rate_max: parseInt(v('npRateMax'), 10),
    notify_min_gap: parseInt(v('npNotifyMinGap'), 10),
  };
  for (const k in params) {
    if (!Number.isFinite(params[k]) || params[k] < 0) {
      showToast('请填写有效的数值参数', false); return;
    }
  }
  const body = _secBody({
    action: 'set_code_params', params: params,
    admin_password: v('npPw'), code: v('npCode'),
  });
  const j = await _secPost(body, '通知参数已保存');
  if (j && j.success) { akRenderFlow('notify_params', 3, -1); await loadSecurityStatus(); }
}
async function saveSec2fa() {
  const enabled = (document.getElementById('sec2faSel') || {}).value === '1';
  const j = await _secPost(_secBody({action: 'set_2fa', enabled: enabled}),
                           enabled ? '已开启二次认证' : '已关闭二次认证');
  if (j && j.success) await loadSecurityStatus();
}
async function clearSecDevices() {
  await _secPost(_secBody({action: 'clear_devices'}), '已清除全部信任设备');
}
async function logoutAdminSession() {
  try {
    await fetch('/api/ha_data_store/admin/logout', {method: 'POST'});
    window.__HDS_SEC_TOKEN__ = '';
    window.__HDS_BIND_TOKEN__ = '';
    location.href = '/api/ha_data_store/db_viewer';
  } catch (e) { showToast('退出失败', false); }
}
async function sendSecLockCode() {
  const pw = (document.getElementById('secLockPw') || {}).value || '';
  if (!pw) { showToast('请先填写管理密码', false); return; }
  try {
    const r = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: 'send_sensitive_code', admin_password: pw})
    });
    const j = await r.json();
    showToast(j.success ? (j.message || '验证码已发送') : (j.error || '发送失败'), j.success);
  } catch (e) { showToast('请求失败', false); }
}
async function unlockSecLockdown() {
  const pw = (document.getElementById('secLockPw') || {}).value || '';
  const code = window.__HDS_2FA_ENABLED__ ? ((document.getElementById('secLockCode') || {}).value || '').trim() : '';
  if (!pw) { showToast('请输入管理密码', false); return; }
  if (window.__HDS_2FA_ENABLED__ && !/^\d{6}$/.test(code)) { showToast('请输入 6 位二次认证验证码', false); return; }
  const msg = document.getElementById('secMsg');
  try {
    const r = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: 'unlock', admin_password: pw, code: code})
    });
    const j = await r.json();
    if (msg) { msg.textContent = j.success ? '已解除熔断并恢复开关' : (j.error || '解除失败');
               msg.style.color = j.success ? 'var(--green)' : 'var(--red)'; }
    if (j.success) {
      const lp = document.getElementById('secLockPw');
      const lc = document.getElementById('secLockCode');
      if (lp) lp.value = '';
      if (lc) lc.value = '';
      window.__HDS_SEC_TOKEN__ = '';
      showToast('已解除熔断并恢复开关', true);
      await loadSecurityStatus();
    }
  } catch (e) { if (msg) { msg.textContent = '请求失败：' + e; msg.style.color = 'var(--red)'; } }
}
