// ============================================================
// db_viewer_admin.js：由 db_viewer.js 拆分出的独立功能脚本（按顺序加载，共享全局作用域）
// ============================================================
// ==============================
//  权限管理（策略矩阵 / 可信 CIDR / 自建开关 / API Key 授权）
// ==============================
let permData = null;
let permApiCatalog = null;
// 权限管理实例作用域（当前仅 API和权限 一处，保留 scope 便于后续扩展）
const PERM_SCOPES = [''];
function _permScopeOf(el) {
  return '';
}
function _permEl(scope, name) {
  return document.getElementById('perm' + (scope || '') + name);
}
function _permTokenKey(scope) {
  return scope ? '__HDS_PERM_TOKEN_' + scope : '__HDS_PERM_TOKEN__';
}
function permHideCodeRow(el) {
  const row = _permEl(_permScopeOf(el), 'CodeRow');
  if (row) row.style.display = 'none';
}
// 权限管理：内置开关（保留原控制范围）+ 可信 CIDR + Key 接口组矩阵
async function sendPermCode(el) {
  const sc = _permScopeOf(el);
  const pw = (_permEl(sc, 'Pw') || {}).value || '';
  if (!pw) { showToast('请先填写管理密码', false); return; }
  try {
    const r = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: 'send_sensitive_code', admin_password: pw})
    });
    const j = await r.json();
    if (j.success) {
      const row = _permEl(sc, 'CodeRow');
      if (row) row.style.display = '';
      const c = _permEl(sc, 'Code');
      if (c) c.focus();
    }
    showToast(j.success ? (j.message || '验证码已发送') : (j.error || '发送失败'), j.success);
  } catch (e) { showToast('请求失败', false); }
}
async function verifyPermIdentity(el) {
  const sc = _permScopeOf(el);
  const pw = (_permEl(sc, 'Pw') || {}).value || '';
  const code = ((_permEl(sc, 'Code') || {}).value || '').trim();
  if (!pw || (window.__HDS_2FA_ENABLED__ && !/^\d{6}$/.test(code))) {
    showToast(window.__HDS_2FA_ENABLED__ ? '请输入管理密码与 6 位验证码' : '请输入管理密码', false);
    return;
  }
  try {
    const r = await fetch('/api/ha_data_store/admin/security', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: 'verify', admin_password: pw, code: code})
    });
    const j = await r.json();
    if (!j.success) { showToast(j.error || '验证失败', false); return; }
    window[_permTokenKey(sc)] = j.unlock_token || '';
    const l = _permEl(sc, 'Locked');
    const u = _permEl(sc, 'Unlocked');
    if (l) l.style.display = 'none';
    if (u) u.style.display = '';
    akRenderFlow('perm', 2, -1, sc);
    await loadPermMatrix(sc);
    showToast('身份验证通过，权限设置已解锁', true);
  } catch (e) { showToast('请求失败', false); }
}
async function permAction(body, okMsg, scopeOrEl) {
  const sc = (typeof scopeOrEl === 'string') ? scopeOrEl : _permScopeOf(scopeOrEl);
  const msg = _permEl(sc, 'Msg');
  const pw = (_permEl(sc, 'Pw') || {}).value || '';
  const code = window.__HDS_2FA_ENABLED__ ? ((_permEl(sc, 'Code') || {}).value || '').trim() : '';
  body.unlock_token = window[_permTokenKey(sc)] || '';
  body.admin_password = pw;
  body.code = code;
  try {
    const r = await fetch('/api/ha_data_store/admin/permissions', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
    });
    const j = await r.json();
    if (msg) { msg.textContent = j.success ? (okMsg || j.message || '已保存') : (j.error || '操作失败');
               msg.style.color = j.success ? 'var(--green)' : 'var(--red)'; }
    if (j.success) {
      akRenderFlow('perm', 3, -1, sc);
      await loadPermMatrix(sc);
      showToast(okMsg || j.message || '已保存', true);
    } else {
      if (r.status === 403 && /管理密码|二次认证|验证码/.test(j.error || '')) {
        window[_permTokenKey(sc)] = '';
        const l = _permEl(sc, 'Locked');
        const u = _permEl(sc, 'Unlocked');
        if (l) l.style.display = '';
        if (u) u.style.display = 'none';
        showToast('验证已失效，请重新验证身份', false);
      } else {
        showToast(j.error || '操作失败', false);
      }
    }
    return j;
  } catch (e) { if (msg) { msg.textContent = '请求失败：' + e; msg.style.color = 'var(--red)'; } return null; }
}
function permSetBuiltinEffect(sw, eff, el) {
  if (el) el.classList.toggle('perm-eff-dirty', el.value !== (el.getAttribute('data-orig') || 'error'));
}
async function savePermBuiltinEffects(el) {
  const box = _permEl(_permScopeOf(el), 'Switches');
  if (!box) return;
  const sels = Array.prototype.slice.call(box.querySelectorAll('.permEffSel'));
  const changed = {};
  sels.forEach(function (s) {
    const sw = s.getAttribute('data-switch') || '';
    const orig = s.getAttribute('data-orig') || 'error';
    if (sw && s.value !== orig) changed[sw] = s.value;
  });
  if (!Object.keys(changed).length) { showToast('没有需要保存的改动', false); return; }
  const j = await permAction({action: 'set_builtin_effect', effects: changed}, '关闭处置已保存', el);
  if (!j || !j.success) {
    sels.forEach(function (s) {
      s.value = s.getAttribute('data-orig') || 'error';
      s.classList.remove('perm-eff-dirty');
    });
  }
}
function savePermCidrs(el) {
  const sc = _permScopeOf(el);
  const text = (_permEl(sc, 'CidrText') || {}).value || '';
  const cidrs = text.split(/[\n,;]+/).map(function (s) { return s.trim(); }).filter(Boolean);
  permAction({action: 'set_trusted_cidrs', cidrs: cidrs}, '可信 CIDR 已保存', sc);
}
// API Key × 接口组 权限矩阵（接口清单来自 /api/ha_data_store/api_catalog）
function _permApiGroups(j) {
  return (j && j.api_catalog || []).filter(function (g) { return (g.items || []).length > 0; });
}
function _permShortLabel(label) {
  return String(label || '').replace(/^[^\u4e00-\u9fa5A-Za-z0-9]+/, '').slice(0, 4);
}
function _permApiGroups(j) {
  return (j && j.api_catalog || []).filter(function (g) { return (g.items || []).length > 0; });
}
function _permKeyMatrixHtml(j, scope) {
  const p = 'perm' + (scope || '');
  const groups = _permApiGroups(j);
  const keys = j.api_keys || [];
  if (!groups.length || !keys.length) return '<div class="hint">暂无接口目录或 API Key</div>';
  const head = '<th class="perm-key-corner"><div class="perm-gname">接口组</div>'
    + '<div class="perm-gdesc">' + groups.length + ' 组 · ' + keys.length + ' 枚 Key · 点组名展开明细</div></th>'
    + keys.map(function (k) {
        const allowed = (j.key_api_groups || {})[String(k.id)];
        const all = !Array.isArray(allowed);
        const isSys = k.name === '__db_viewer__';
        const curSw = (j.key_switches || {})[String(k.id)] || '';
        const eff = (j.key_effects || {})[String(k.id)] || 'error';
        const ro = !!((j.key_read_only || {})[String(k.id)]);
        return '<th class="perm-key-th"><div class="perm-key-hdr">'
          + '<div class="perm-key-th-title"><span class="perm-key-name">'
          + escHtml(k.name || ('Key #' + k.id)) + '</span>'
          + '<label class="perm-key-mode sec-badge' + (all ? ' ok' : '')
          + '" title="勾选=全量不限制，取消=按组授权">'
          + '<input type="checkbox" id="' + p + 'KeyAll_' + k.id + '"' + (all ? ' checked' : '')
          + (isSys ? ' disabled' : '') + ' onchange="permToggleKeyAll(' + k.id
          + ', this)" title="全量不限制">'
          + '<span id="' + p + 'KeyModeTxt_' + k.id + '">' + (all ? '全量' : '按组') + '</span>'
          + '</label></div>'
          + (isSys ? ''
              : '<div class="perm-key-ctrl">'
                + '<label class="perm-key-cb perm-key-ro" title="仅放行读取接口，不含上传 / 写入接口">'
                + '<input type="checkbox" id="' + p + 'KeyRo_' + k.id + '" data-key="' + k.id + '"'
                + (ro ? ' checked' : '') + (all ? ' disabled' : '')
                + ' onchange="permOnReadonlyChange(this)"> 仅读（不含写入）</label>'
                + '<input class="permKeySwInput" id="' + p + 'KeySw_' + k.id + '" value="'
                + escAttr(curSw) + '" placeholder="受控开关实体 ID（留空=不限制）" '
                + 'title="填 input_boolean.* / switch.* 或内置开关 key；关闭时此 Key 全部授权失效">'
                + '<div class="perm-key-ctrl-row">'
                + '<select class="permKeyEffSel" id="' + p + 'KeyEff_' + k.id
                + '" title="受控开关关闭时返回">'
                + '<option value="error"' + (eff === 'error' ? ' selected' : '') + '>关→403</option>'
                + '<option value="drop"' + (eff === 'drop' ? ' selected' : '') + '>关→204</option>'
                + '<option value="reset"' + (eff === 'reset' ? ' selected' : '') + '>关→断链</option>'
                + '</select>'
                + '<button class="btn-green perm-btn-sm" onclick="savePermKeySwitch('
                + k.id + ', this)" title="校验并保存受控开关">💾 保存</button>'
                + '</div></div>')
          + '</div></th>';
      }).join('');
  const keyAllowed = {};
  keys.forEach(function (k) {
    const raw = (j.key_apis || {})[String(k.id)];
    keyAllowed[k.id] = Array.isArray(raw) ? raw : null; // null = 全量不限制
  });
  const rows = groups.map(function (g) {
    const items = g.items || [];
    const hasWrite = items.some(function (it) { return it.access === 'write'; });
    const groupRow = '<tr class="perm-group-row"><td>'
      + '<div class="perm-gname perm-group-toggle" onclick="permToggleGroup(this)" title="点击展开 / 收起接口明细">'
      + '<span class="perm-expand-icon">▸</span> ' + escHtml(g.label) + '</div>'
      + '<div class="perm-gdesc">' + escHtml(g.key) + ' · ' + items.length + ' 个接口'
      + (hasWrite ? ' <span class="perm-write-tag" title="含上传 / 写入接口">✏️ 含写入</span>' : '')
      + ' <span class="perm-custom-tag" style="display:none">自定义</span></div></td>'
      + keys.map(function (k) {
          const allowed = keyAllowed[k.id];
          const all = allowed === null;
          const isSys = k.name === '__db_viewer__';
          let on = items.length;
          if (!all) on = items.filter(function (it) { return allowed.indexOf(it.value) >= 0; }).length;
          const ck = all || on === items.length;
          return '<td style="text-align:center' + ((isSys || all) ? ';opacity:.4' : '') + '">'
            + '<input type="checkbox" class="' + p + 'KeyGroup_' + k.id + '" value="' + escAttr(g.key)
            + '" data-key="' + k.id + '" data-sys="' + (isSys ? '1' : '0') + '"'
            + (on > 0 && on < items.length ? ' data-partial="1"' : '')
            + (ck ? ' checked' : '') + ((isSys || all) ? ' disabled' : '')
            + ' onchange="permOnGroupChange(this)"'
            + ' title="' + escAttr(k.name || ('Key #' + k.id)) + ' · ' + escAttr(g.label) + '"></td>';
        }).join('') + '</tr>';
    const detailRow = '<tr class="perm-group-detail" style="display:none"><td colspan="'
      + (keys.length + 1) + '"><div class="perm-items-wrap"><table class="perm-items-table"><thead><tr><th>接口</th>'
      + keys.map(function (k) {
          return '<th>' + escHtml(k.name || ('Key #' + k.id)) + '</th>';
        }).join('') + '</tr></thead><tbody>'
      + items.map(function (it) {
          const isWrite = it.access === 'write';
          return '<tr><td><code>' + escHtml(it.value) + '</code> ' + escHtml(it.text)
            + (isWrite ? ' <span class="perm-write-tag">POST/写</span>' : '') + '</td>'
            + keys.map(function (k) {
                const allowed = keyAllowed[k.id];
                const all = allowed === null;
                const isSys = k.name === '__db_viewer__';
                const ck = all || allowed.indexOf(it.value) >= 0;
                return '<td style="text-align:center"><input type="checkbox" class="' + p + 'KeyItem_' + k.id
                  + '" value="' + escAttr(it.value) + '" data-key="' + k.id + '" data-group="' + escAttr(g.key)
                  + '" data-sys="' + (isSys ? '1' : '0') + '"' + (isWrite ? ' data-write="1"' : '')
                  + (ck ? ' checked' : '') + (isSys ? ' disabled' : '')
                  + ' onchange="permOnItemChange(this)" title="'
                  + escAttr(k.name || ('Key #' + k.id)) + ' · ' + escAttr(it.value) + '"></td>';
              }).join('') + '</tr>';
        }).join('') + '</tbody></table></div></td></tr>';
    return groupRow + detailRow;
  }).join('');
  const footer = '<tr><td>操作</td>' + keys.map(function (k) {
    return '<td style="text-align:center">' + (k.name === '__db_viewer__'
      ? '<span class="sec-badge ok">固定全量</span>'
      : '<button class="btn-green perm-btn-sm" onclick="savePermKeyMatrix(' + k.id
        + ', this)">💾 保存</button>') + '</td>';
  }).join('') + '</tr>';
  return '<div class="perm-key-matrix-scroll"><table class="perm-table perm-key-matrix"><thead><tr>'
    + head + '</tr></thead><tbody>' + rows + footer + '</tbody></table></div>';
}
function permInitMatrix() {
  document.querySelectorAll('.perm-key-matrix .permKeyGroup_[data-partial="1"]').forEach(function (cb) {
    cb.indeterminate = true;
    const row = cb.closest('tr');
    const tag = row && row.querySelector('.perm-custom-tag');
    if (tag) tag.style.display = '';
  });
}
function permToggleGroup(el) {
  const row = el.closest('tr');
  if (!row) return;
  const detail = row.nextElementSibling;
  if (!detail || !detail.classList.contains('perm-group-detail')) return;
  const show = detail.style.display === 'none';
  detail.style.display = show ? '' : 'none';
  const icon = el.querySelector('.perm-expand-icon');
  if (icon) icon.textContent = show ? '▾' : '▸';
}
function permUpdateGroupBadge(cb) {
  const row = cb.closest('tr');
  const tag = row && row.querySelector('.perm-custom-tag');
  if (tag) tag.style.display = cb.indeterminate ? '' : 'none';
}
function permOnGroupChange(cb) {
  const sc = _permScopeOf(cb);
  const kid = cb.getAttribute('data-key');
  document.querySelectorAll('.perm' + sc + 'KeyItem_' + kid + '[data-group="' + cb.value + '"]')
    .forEach(function (it) { it.checked = cb.checked; });
  cb.indeterminate = false;
  permUpdateGroupBadge(cb);
}
function permOnItemChange(cb) {
  const sc = _permScopeOf(cb);
  const kid = cb.getAttribute('data-key');
  const group = cb.getAttribute('data-group');
  const groupCb = document.querySelector('.perm' + sc + 'KeyGroup_' + kid + '[value="' + group + '"]');
  if (!groupCb) return;
  const items = document.querySelectorAll('.perm' + sc + 'KeyItem_' + kid + '[data-group="' + group + '"]');
  const on = Array.prototype.filter.call(items, function (x) { return x.checked; }).length;
  groupCb.checked = on === items.length;
  groupCb.indeterminate = on > 0 && on < items.length;
  permUpdateGroupBadge(groupCb);
}
function permOnReadonlyChange(cb) {
  if (!cb.checked) return;
  const sc = _permScopeOf(cb);
  const kid = cb.getAttribute('data-key');
  document.querySelectorAll('.perm' + sc + 'KeyItem_' + kid + '[data-write="1"]')
    .forEach(function (it) { it.checked = false; permOnItemChange(it); });
}
function permToggleKeyAll(id, el) {
  const sc = _permScopeOf(el);
  const p = 'perm' + sc;
  const all = !!((_permEl(sc, 'KeyAll_' + id) || {}).checked);
  const modeTxt = _permEl(sc, 'KeyModeTxt_' + id);
  if (modeTxt) {
    modeTxt.textContent = all ? '全量' : '按组';
    if (modeTxt.parentElement) modeTxt.parentElement.classList.toggle('ok', all);
  }
  const roEl = _permEl(sc, 'KeyRo_' + id);
  if (roEl) roEl.disabled = all;
  document.querySelectorAll('.' + p + 'KeyItem_' + id).forEach(function (cb) {
    cb.checked = all;
    cb.disabled = all || cb.getAttribute('data-sys') === '1';
    if (!all) permOnItemChange(cb);
  });
  document.querySelectorAll('.' + p + 'KeyGroup_' + id).forEach(function (cb) {
    cb.checked = all;
    cb.disabled = all || cb.getAttribute('data-sys') === '1';
    cb.indeterminate = false;
    if (cb.parentElement) cb.parentElement.style.opacity = all ? '.4' : '1';
    permUpdateGroupBadge(cb);
  });
}
function savePermKeyMatrix(id, el) {
  const sc = _permScopeOf(el);
  const all = !!((_permEl(sc, 'KeyAll_' + id) || {}).checked);
  if (all) { permAction({action: 'set_key_api_groups', key_id: id, all: true}, '接口授权已保存（全量）', sc); return; }
  const readOnly = !!((_permEl(sc, 'KeyRo_' + id) || {}).checked);
  const apis = [];
  document.querySelectorAll('.perm' + sc + 'KeyItem_' + id).forEach(function (cb) {
    if (cb.checked && !(readOnly && cb.getAttribute('data-write') === '1')) apis.push(cb.value);
  });
  permAction({action: 'set_key_api_items', key_id: id, apis: apis},
             '接口授权已保存（' + apis.length + ' 个接口' + (readOnly ? ' · 仅读' : '') + '）', sc);
}
async function refreshPermKeys(el) {
  await loadPermMatrix(_permScopeOf(el));
  showToast('已刷新 Key 与接口授权', true);
}
async function savePermKeySwitch(id, el) {
  const sc = _permScopeOf(el);
  const inp = _permEl(sc, 'KeySw_' + id);
  const effEl = _permEl(sc, 'KeyEff_' + id);
  const sw = ((inp && inp.value) || '').trim();
  const eff = ((effEl && effEl.value) || 'error');
  const j = await permAction({action: 'set_key_switch', key_id: id, switch: sw, effect: eff}, '', sc);
  const msg = _permEl(sc, 'Msg');
  if (!j) return;
  if (j.success) {
    const text = sw ? '保存成功：受控开关 ' + sw : '保存成功：已解除受控开关';
    if (msg) { msg.textContent = text; msg.style.color = 'var(--green)'; }
    showToast(text, true);
  } else {
    const text = (j.error || '').indexOf('不存在') >= 0 ? '实体不存在' : (j.error || '保存失败');
    if (msg) { msg.textContent = text; msg.style.color = 'var(--red)'; }
    showToast(text, false);
  }
}
async function loadPermMatrix(scope) {
  const sc = scope || '';
  try {
    const r = await fetch('/api/ha_data_store/admin/permissions');
    const j = await r.json();
    if (!j.success) { showToast(j.error || '加载权限失败', false); return; }
    permData = j;
    const swBox = _permEl(sc, 'Switches');
    if (swBox) {
      swBox.innerHTML = (j.switches || []).map(function (s) {
        return '<div class="perm-sw-card" title="' + escAttr(s.entity_id + ' · ' + s.desc) + '">'
          + '<div class="perm-sw-hd">'
          + '<span class="perm-sw-name">' + escHtml(s.name) + '</span>'
          + '<span class="perm-sw-state ' + (s.state ? 'ok' : 'warn') + '">'
          + (s.state ? '已开启' : '已关闭') + '</span></div>'
          + '<select class="permEffSel" data-switch="' + escAttr(s.key) + '" '
          + 'data-orig="' + escAttr(s.effect || 'error') + '" '
          + 'style="margin-top:6px;width:100%" '
          + 'onchange="permSetBuiltinEffect(\'' + escJsAttr(s.key) + '\', this.value, this)" '
          + 'title="该开关关闭时返回"><option value="error"'
          + (s.effect === 'error' ? ' selected' : '') + '>关→403</option>'
          + '<option value="drop"' + (s.effect === 'drop' ? ' selected' : '') + '>关→204</option>'
          + '<option value="reset"' + (s.effect === 'reset' ? ' selected' : '') + '>关→断链</option></select>'
          + '</div>';
      }).join('');
    }
    const cidr = _permEl(sc, 'CidrText');
    if (cidr) cidr.value = (j.trusted_cidrs || []).join('\n');
    const keysBox = _permEl(sc, 'Keys');
    if (keysBox) {
      keysBox.innerHTML = (j.api_keys || []).length ? _permKeyMatrixHtml(j, sc) : '<div class="hint">暂无 API Key</div>';
      permInitMatrix();
    }
  } catch (e) { showToast('加载权限设置失败：' + e, false); }
}
const origSwitchTab3 = switchTab;
switchTab = function(name) {
  origSwitchTab3(name);
  if (name === 'api' && !apiTabVisited) {
    apiTabVisited = true;
    loadApiEntitiesAndRooms();
    onApiTypeChange();
  }
  if (name === 'api') {
    const keysBox = document.getElementById('apisub-keys');
    if (keysBox && keysBox.classList.contains('active')) {
      if (typeof loadApiKeys === 'function') loadApiKeys();
      if (typeof loadPermMatrix === 'function') loadPermMatrix();
    }
  }
  if (name !== 'api' && typeof permResetUnlock === 'function') permResetUnlock();
  if (name === 'user' && typeof permResetUnlock === 'function') permResetUnlock('U');
};

// ==============================
//  简单自动化管理
// ==============================
let autoPage = 1, autoLogPage = 1, autoEditingId = null, autoTabVisited = false;
let autoCache = [], autoLogCache = [];
const AUTO_DAY_NAMES = ['周一','周二','周三','周四','周五','周六','周日'];
const AUTO_OPS = ['==','!=','>=','<=','>','<','contains'];
const AUTO_STAT_MAP = { success: '成功', failed: '失败', partial_failed: '部分失败', skipped: '条件未满足' };
// 常用服务下拉（动作行使用）
const AUTO_COMMON_SERVICES = [
  { group: '灯光', items: [ ['light.turn_on','开灯'], ['light.turn_off','关灯'], ['light.toggle','切换'] ] },
  { group: '开关', items: [ ['switch.turn_on','开'], ['switch.turn_off','关'], ['switch.toggle','切换'] ] },
  { group: '空调', items: [ ['climate.set_temperature','设定温度'], ['climate.set_hvac_mode','切换模式'], ['climate.set_fan_mode','设定风速'], ['climate.turn_on','开机'], ['climate.turn_off','关机'] ] },
  { group: '风扇', items: [ ['fan.turn_on','开'], ['fan.turn_off','关'], ['fan.set_percentage','设定风速'] ] },
  { group: '窗帘', items: [ ['cover.open_cover','打开'], ['cover.close_cover','关闭'], ['cover.stop_cover','停止'], ['cover.set_cover_position','设定开度'] ] },
  { group: '媒体', items: [ ['media_player.turn_on','开机'], ['media_player.turn_off','关机'], ['media_player.media_play','播放'], ['media_player.media_pause','暂停'], ['media_player.media_stop','停止'], ['media_player.media_next_track','下一首'], ['media_player.media_previous_track','上一首'] ] },
  { group: '场景/自动化', items: [ ['scene.turn_on','激活场景'], ['automation.turn_on','启用自动化'], ['automation.turn_off','停用自动化'], ['script.turn_on','运行脚本'] ] },
  { group: '通知/杂项', items: [ ['notify.send_message','发送通知'], ['button.press','按按钮'], ['input_boolean.turn_on','开（布尔）'], ['input_boolean.turn_off','关（布尔）'], ['input_boolean.toggle','切（布尔）'], ['homeassistant.turn_on','开（通用）'], ['homeassistant.turn_off','关（通用）'] ] }
];
const AUTO_SVC_VALUES = new Set(AUTO_COMMON_SERVICES.flatMap(g => g.items.map(it => it[0])));

function switchAutoSubTab(name) {
  document.querySelectorAll('.auto-sub-tab-btn').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('.auto-sub-panel').forEach(p => p.classList.remove('active'));
  const btn = document.querySelector(`.auto-sub-tab-btn[onclick*="'${name}'"]`);
  if (btn) btn.classList.add('active');
  const panel = document.getElementById('auto-sub-' + name);
  if (panel) panel.classList.add('active');
  if (name === 'list') loadAutomations(1);
  if (name === 'logs') { fillAutoLogFilter(); loadAutomationLogs(1); }
}

// ── 自动化列表 ──
async function loadAutomations(page) {
  autoPage = page;
  const kw = encodeURIComponent(document.getElementById('autoKeyword').value.trim());
  try {
    const r = await fetch(`/api/ha_data_store/automations?page=${page}&size=20${kw ? '&keyword=' + kw : ''}`);
    const d = await r.json();
    if (!d.success) { showToast(d.error || '加载失败', false); return; }
    autoCache = d.items || [];
    // 有搜索词时 d.total 是筛选后数量，角标需取全量总数
    if (kw) loadAutomationBadge();
    else setSubTabBadge('automation', d.total || 0);
    renderAutoList(autoCache, d.total || 0, d.page || 1);
  } catch (e) { showToast('请求失败', false); }
}

function describeAutoTrigger(a) {
  const tc = a.trigger_config || {};
  if (a.trigger_type === 'interval') {
    const s = parseInt(tc.interval_seconds) || 60;
    if (s % 3600 === 0) return `每 ${s / 3600} 小时`;
    if (s % 60 === 0) return `每 ${s / 60} 分钟`;
    return `每 ${s} 秒`;
  }
  const t = tc.time || '00:00';
  const days = Array.isArray(tc.days) ? tc.days : [];
  if (!days.length) return `每天 ${t}`;
  return days.slice().sort((a, b) => a - b).map(d => AUTO_DAY_NAMES[d]).join('、') + ' ' + t;
}

function renderAutoList(items, total, page) {
  const size = 20, totalPages = Math.max(1, Math.ceil(total / size));
  const cnt = arr => (Array.isArray(arr) ? arr.length : 0);
  let html = `<div class="table-wrap"><table class="data-table">`;
  html += `<tr><th style="width:44px">ID</th><th>名称</th><th style="width:130px">触发</th><th style="width:48px">条件</th><th style="width:48px">动作</th><th style="width:60px">启用</th><th style="width:140px">下次运行</th><th style="width:140px">上次运行</th><th style="width:80px">上次结果</th><th style="width:230px">操作</th></tr>`;
  if (!items.length) html += `<tr><td colspan="10" style="text-align:center;color:var(--text2);padding:24px">暂无自动化，点击右上角「＋ 新增自动化」创建</td></tr>`;
  items.forEach(a => {
    html += `<tr>
      <td>${a.id}</td>
      <td>${escHtml(String(a.name || ''))}</td>
      <td style="font-size:12px">${escHtml(describeAutoTrigger(a))}</td>
      <td>${cnt(a.conditions)}</td>
      <td>${cnt(a.actions)}</td>
      <td><input type="checkbox" ${a.enabled ? 'checked' : ''} onchange="toggleAutoEnabled(${a.id}, this.checked)"></td>
      <td style="font-size:12px">${escHtml(a.next_run || '待计算')}</td>
      <td style="font-size:12px">${escHtml(a.last_run || '-')}</td>
      <td style="font-size:12px">${a.last_result ? escHtml(AUTO_STAT_MAP[a.last_result] || a.last_result) : '-'}</td>
      <td class="td-ops"><div class="ops-flex">
        <button class="btn-filter" onclick="runAuto(${a.id}, false)">▶ 运行</button>
        <button class="btn-filter" onclick="runAuto(${a.id}, true)" title="跳过条件强制执行">⏩ 强制</button>
        <button class="btn-filter" onclick="openAutoModalById(${a.id})">✏️ 编辑</button>
        <button class="btn-filter" style="color:#f85149" onclick="deleteAuto(${a.id})">🗑 删除</button>
      </div></td>
    </tr>`;
  });
  html += `</table></div>`;
  html += `<div class="pagination">
    <button onclick="loadAutomations(1)" ${page <= 1 ? 'disabled' : ''}>首页</button>
    <button onclick="loadAutomations(${page - 1})" ${page <= 1 ? 'disabled' : ''}>上一页</button>
    <span class="info">第 ${page} / ${totalPages} 页（共 ${total} 条）</span>
    <button onclick="loadAutomations(${page + 1})" ${page >= totalPages ? 'disabled' : ''}>下一页</button>
    <button onclick="loadAutomations(${totalPages})" ${page >= totalPages ? 'disabled' : ''}>末页</button>
  </div>`;
  document.getElementById('autoListWrap').innerHTML = html;
}

async function toggleAutoEnabled(id, checked) {
  try {
    const r = await fetch(`/api/ha_data_store/automations/${id}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: checked })
    });
    const d = await r.json();
    if (!d.success) { showToast(d.error || '操作失败', false); loadAutomations(autoPage); return; }
    showToast(checked ? '已启用' : '已停用', true);
    loadAutomations(autoPage);
  } catch (e) { showToast('请求失败', false); }
}

async function runAuto(id, force) {
  if (!await HdsDialog.confirm(force ? '强制触发（跳过条件）？' : '立即触发该自动化？')) return;
  try {
    const r = await fetch(`/api/ha_data_store/automations/${id}/run${force ? '?force=1' : ''}`, { method: 'POST' });
    const d = await r.json();
    if (!d.success) { showToast(d.error || '触发失败', false); return; }
    showToast(`执行完成：${d.status}`, true);
    loadAutomations(autoPage);
  } catch (e) { showToast('请求失败', false); }
}

async function deleteAuto(id) {
  if (!await HdsDialog.confirm('确定删除该自动化？执行记录会保留。')) return;
  try {
    const r = await fetch(`/api/ha_data_store/automations/${id}`, { method: 'DELETE' });
    const d = await r.json();
    if (!d.success) { showToast(d.error || '删除失败', false); return; }
    showToast('已删除', true);
    loadAutomations(autoPage);
  } catch (e) { showToast('请求失败', false); }
}

// ── 新增/编辑弹窗 ──
function initAutoDaysWrap() {
  const wrap = document.getElementById('autoDaysWrap');
  wrap.innerHTML = '';
  AUTO_DAY_NAMES.forEach((n, i) => {
    const lb = document.createElement('label');
    lb.style.cssText = 'display:flex;align-items:center;gap:4px;color:var(--text);font-size:13px;cursor:pointer;white-space:nowrap';
    lb.innerHTML = `<input type="checkbox" value="${i}"> ${n}`;
    wrap.appendChild(lb);
  });
}

function openAutoModalById(id) {
  const it = autoCache.find(x => x.id === id);
  if (it) openAutoModal(it);
}

function openAutoModal(item) {
  autoEditingId = item ? item.id : null;
  document.getElementById('autoModalTitle').textContent = item ? `编辑自动化 #${item.id}` : '新增自动化';
  document.getElementById('autoName').value = item ? (item.name || '') : '';
  document.getElementById('autoEnabled').checked = item ? !!item.enabled : true;
  document.getElementById('autoStopOnError').checked = item ? !!item.stop_on_error : false;
  const tc = (item && item.trigger_config) || {};
  document.getElementById('autoTriggerType').value = item ? (item.trigger_type || 'time') : 'time';
  document.getElementById('autoTime').value = tc.time || '08:30';
  const days = Array.isArray(tc.days) ? tc.days : [];
  document.querySelectorAll('#autoDaysWrap input').forEach(cb => { cb.checked = days.includes(parseInt(cb.value)); });
  document.getElementById('autoIntervalSecs').value = tc.interval_seconds || 1800;
  document.getElementById('autoLogic').value = item ? (item.logic || 'all') : 'all';
  toggleAutoTriggerFields();
  const conds = (item && Array.isArray(item.conditions)) ? item.conditions : [];
  document.getElementById('autoCondRows').innerHTML = '';
  if (!conds.length) addAutoCondRow();
  conds.forEach(c => addAutoCondRow(c));
  const acts = (item && Array.isArray(item.actions)) ? item.actions : [];
  document.getElementById('autoActionRows').innerHTML = '';
  if (!acts.length) addAutoActionRow();
  acts.forEach(a => addAutoActionRow(a));
  document.getElementById('autoModalOverlay').style.display = 'block';
}

function closeAutoModal() { document.getElementById('autoModalOverlay').style.display = 'none'; }

function toggleAutoTriggerFields() {
  const t = document.getElementById('autoTriggerType').value;
  document.getElementById('autoTimeFields').style.display = t === 'time' ? 'block' : 'none';
  document.getElementById('autoIntervalFields').style.display = t === 'interval' ? 'block' : 'none';
}

function addAutoCondRow(cond) {
  const rows = document.getElementById('autoCondRows');
  const row = document.createElement('div');
  row.style.cssText = 'display:flex;gap:8px;margin-bottom:8px;align-items:center';
  row.innerHTML = `
    <input type="text" placeholder="实体ID，如 sensor.temperature" style="flex:2;background:#0d1117;color:var(--text);border:1px solid var(--border);border-radius:6px;padding:7px 10px;font-size:13px" value="${cond ? escAttr(cond.entity_id || '') : ''}">
    <select style="width:90px;background:#0d1117;color:var(--text);border:1px solid var(--border);border-radius:6px;padding:7px 6px;font-size:13px">
      ${AUTO_OPS.map(op => `<option value="${op}" ${cond && cond.operator === op ? 'selected' : ''}>${op}</option>`).join('')}
    </select>
    <input type="text" placeholder="比较值" style="flex:1;background:#0d1117;color:var(--text);border:1px solid var(--border);border-radius:6px;padding:7px 10px;font-size:13px" value="${cond !== undefined && cond.value !== undefined ? escAttr(String(cond.value)) : ''}">
    <button class="btn-filter" style="color:#f85149" onclick="this.parentNode.remove()">✕</button>`;
  rows.appendChild(row);
}

// 下拉选择"自定义..."时显示/隐藏对应的自定义输入框
function toggleAutoCustomField(sel, cls) {
  const custom = sel.parentNode.querySelector('.' + cls);
  if (custom) custom.style.display = sel.value === '__custom__' ? 'block' : 'none';
}

function addAutoActionRow(act) {
  const rows = document.getElementById('autoActionRows');
  const row = document.createElement('div');
  row.style.cssText = 'display:flex;gap:8px;margin-bottom:8px;align-items:center;flex-wrap:wrap';
  let dataStr = '';
  if (act && act.data) dataStr = typeof act.data === 'string' ? act.data : JSON.stringify(act.data);
  const svc = act ? (act.service || '') : '';
  const eid = act ? (act.entity_id || '') : '';
  const svcInList = svc && AUTO_SVC_VALUES.has(svc);
  row.innerHTML = `
    <select class="auto-svc" style="flex:1.3;min-width:200px;background:#0d1117;color:var(--text);border:1px solid var(--border);border-radius:6px;padding:7px 6px;font-size:13px" onchange="toggleAutoCustomField(this,'auto-svc-custom')">
      ${AUTO_COMMON_SERVICES.map(g => `<optgroup label="${escAttr(g.group)}">` + g.items.map(it => `<option value="${it[0]}" ${svc === it[0] ? 'selected' : ''}>${it[0]}（${it[1]}）</option>`).join('') + '</optgroup>').join('')}
      <option value="__custom__" ${!svcInList ? 'selected' : ''}>✏️ 自定义服务...</option>
    </select>
    <input type="text" class="auto-svc-custom" placeholder="自定义服务，如 light.turn_on" style="flex:1.3;min-width:200px;display:${(!svcInList && svc) ? 'block' : 'none'};background:#0d1117;color:var(--text);border:1px solid var(--border);border-radius:6px;padding:7px 10px;font-size:13px" value="${svcInList ? '' : escAttr(svc)}">
    <input type="text" class="auto-eid" placeholder="实体ID（可空，手动输入）" style="flex:1.5;min-width:200px;background:#0d1117;color:var(--text);border:1px solid var(--border);border-radius:6px;padding:7px 10px;font-size:13px" value="${escAttr(eid)}">
    <input type="text" class="auto-data" placeholder='参数 JSON，如 {"brightness":255}' style="flex:2;min-width:220px;background:#0d1117;color:var(--text);border:1px solid var(--border);border-radius:6px;padding:7px 10px;font-size:13px" value="${escAttr(dataStr)}">
    <button class="btn-filter" style="color:#f85149" onclick="this.parentNode.remove()">✕</button>`;
  rows.appendChild(row);
}

async function saveAutoModal() {
  const name = document.getElementById('autoName').value.trim();
  if (!name) { showToast('名称不能为空', false); return; }
  const ttype = document.getElementById('autoTriggerType').value;
  let trigger_config;
  if (ttype === 'time') {
    const days = [];
    document.querySelectorAll('#autoDaysWrap input:checked').forEach(cb => days.push(parseInt(cb.value)));
    trigger_config = { time: document.getElementById('autoTime').value || '00:00', days };
  } else {
    trigger_config = { interval_seconds: Math.max(10, parseInt(document.getElementById('autoIntervalSecs').value) || 60) };
  }
  const conditions = [];
  document.querySelectorAll('#autoCondRows > div').forEach(row => {
    const inputs = row.querySelectorAll('input');
    const sel = row.querySelector('select');
    const entity_id = inputs[0].value.trim();
    if (entity_id) conditions.push({ entity_id, operator: sel.value, value: inputs[1].value });
  });
  const actions = [];
  let jsonErr = false;
  document.querySelectorAll('#autoActionRows > div').forEach(row => {
    const svcSel = row.querySelector('.auto-svc');
    const svcCustom = row.querySelector('.auto-svc-custom');
    const service = (svcSel.value === '__custom__' ? svcCustom.value : svcSel.value).trim();
    const entity_id = row.querySelector('.auto-eid').value.trim();
    const dataRaw = row.querySelector('.auto-data').value.trim();
    let data = {};
    if (dataRaw) {
      try { data = JSON.parse(dataRaw); } catch (e) { jsonErr = true; }
    }
    if (service) actions.push({ service, entity_id, data });
  });
  if (jsonErr) { showToast('动作参数 JSON 格式错误', false); return; }
  const body = {
    name, enabled: document.getElementById('autoEnabled').checked,
    trigger_type: ttype, trigger_config,
    conditions, logic: document.getElementById('autoLogic').value,
    actions, stop_on_error: document.getElementById('autoStopOnError').checked
  };
  const url = autoEditingId ? `/api/ha_data_store/automations/${autoEditingId}` : '/api/ha_data_store/automations';
  const method = autoEditingId ? 'PUT' : 'POST';
  try {
    const r = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const d = await r.json();
    if (!d.success) { showToast(d.error || '保存失败', false); return; }
    showToast('保存成功', true);
    closeAutoModal();
    loadAutomations(autoPage);
  } catch (e) { showToast('请求失败', false); }
}

// ── 执行记录 ──
async function fillAutoLogFilter() {
  const sel = document.getElementById('autoLogFilter');
  if (sel.dataset.filled) return;
  try {
    const r = await fetch('/api/ha_data_store/automations?page=1&size=200');
    const d = await r.json();
    if (!d.success || !d.items) return;
    sel.dataset.filled = '1';
    (d.items || []).forEach(a => {
      const op = document.createElement('option');
      op.value = a.id;
      op.textContent = `#${a.id} ${a.name}`;
      sel.appendChild(op);
    });
  } catch (e) {}
}

async function loadAutomationLogs(page) {
  autoLogPage = page;
  const aid = document.getElementById('autoLogFilter').value;
  const st = document.getElementById('autoLogStatus').value;
  const qs = `page=${page}&size=20&limit=20${aid ? '&automation_id=' + aid : ''}${st ? '&status=' + st : ''}`;
  try {
    const r = await fetch('/api/ha_data_store/automation_logs?' + qs);
    const d = await r.json();
    if (!d.success) { showToast(d.error || '加载失败', false); return; }
    autoLogCache = d.items || [];
    renderAutoLogs(autoLogCache, d.total || 0, d.page || 1, d.size || 20);
  } catch (e) { showToast('请求失败', false); }
}

function renderAutoLogs(items, total, page, size) {
  size = size || 20;
  const totalPages = Math.max(1, Math.ceil(total / size));
  const trigMap = { time: '定时', interval: '间隔' };
  let html = `<div class="table-wrap"><table class="data-table">`;
  html += `<tr><th style="width:50px">ID</th><th>自动化</th><th style="width:70px">触发</th><th style="width:150px">触发时间</th><th style="width:70px">条件</th><th style="width:90px">状态</th><th style="width:80px">耗时</th><th style="width:60px">操作</th></tr>`;
  if (!items.length) html += `<tr><td colspan="8" style="text-align:center;color:var(--text2);padding:24px">暂无执行记录</td></tr>`;
  items.forEach(l => {
    const stName = AUTO_STAT_MAP[l.status] || l.status;
    const stColor = l.status === 'success' ? 'var(--green)' : (l.status === 'failed' ? '#f85149' : (l.status === 'partial_failed' ? '#d29922' : 'var(--text2)'));
    const condTxt = l.condition_result ? '通过' : ((Array.isArray(l.conditions_checked) && l.conditions_checked.length) ? '未满足' : '-');
    html += `<tr>
      <td>${l.id}</td>
      <td>${escHtml(l.automation_name || '')} <span style="color:var(--text2);font-size:11px">#${l.automation_id}</span></td>
      <td style="font-size:12px">${trigMap[l.trigger_type] || escHtml(l.trigger_type || '')}</td>
      <td style="font-size:12px">${escHtml(l.trigger_time || '')}</td>
      <td style="font-size:12px">${condTxt}</td>
      <td style="font-size:12px;color:${stColor}">${escHtml(stName)}</td>
      <td style="font-size:12px">${l.duration_ms}ms</td>
      <td><button class="btn-filter" onclick="showAutoLogDetail(${l.id})">明细</button></td>
    </tr>`;
  });
  html += `</table></div>`;
  html += `<div class="pagination">
    <button onclick="loadAutomationLogs(1)" ${page <= 1 ? 'disabled' : ''}>首页</button>
    <button onclick="loadAutomationLogs(${page - 1})" ${page <= 1 ? 'disabled' : ''}>上一页</button>
    <span class="info">第 ${page} / ${totalPages} 页（共 ${total} 条）</span>
    <button onclick="loadAutomationLogs(${page + 1})" ${page >= totalPages ? 'disabled' : ''}>下一页</button>
    <button onclick="loadAutomationLogs(${totalPages})" ${page >= totalPages ? 'disabled' : ''}>末页</button>
  </div>`;
  document.getElementById('autoLogsWrap').innerHTML = html;
}

function showAutoLogDetail(id) {
  const l = autoLogCache.find(x => x.id === id);
  if (!l) return;
  const conds = Array.isArray(l.conditions_checked) ? l.conditions_checked : [];
  const acts = Array.isArray(l.actions_result) ? l.actions_result : [];
  const stName = AUTO_STAT_MAP[l.status] || l.status;
  let html = `<div style="font-size:13px;color:var(--text2);margin-bottom:10px">
    自动化：<b style="color:var(--text)">${escHtml(l.automation_name || '')}</b>（#${l.automation_id}）｜
    触发：${escHtml(l.trigger_desc || '')}｜时间：${escHtml(l.trigger_time || '')}｜
    状态：<b>${escHtml(stName)}</b>｜耗时：${l.duration_ms}ms
  </div>`;
  html += `<div class="sep-title">条件明细${conds.length ? '' : '（无条件）'}</div>`;
  if (conds.length) {
    html += `<div class="table-wrap" style="max-height:240px"><table class="data-table">
      <tr><th>实体</th><th style="width:80px">运算符</th><th>期望值</th><th>实际值</th><th style="width:60px">结果</th></tr>`;
    conds.forEach(c => {
      html += `<tr>
        <td>${escHtml(c.entity_id || '')}</td>
        <td>${escHtml(c.operator || '')}</td>
        <td>${escHtml(c.value !== undefined ? String(c.value) : '')}</td>
        <td>${escHtml(c.actual !== undefined ? String(c.actual) : '')}</td>
        <td style="color:${c.matched ? 'var(--green)' : '#f85149'}">${c.matched ? '✓' : '✗'}</td>
      </tr>`;
    });
    html += `</table></div>`;
  }
  html += `<div class="sep-title">动作结果（${acts.length}）</div>`;
  if (!acts.length) html += `<div style="color:var(--text2);font-size:13px">条件未满足，未执行动作</div>`;
  acts.forEach(a => {
    html += `<div style="font-size:13px;padding:6px 0;border-bottom:1px solid var(--border)">
      <span style="color:${a.ok ? 'var(--green)' : '#f85149'};margin-right:8px">${a.ok ? '✓' : '✗'}</span>
      <b>${escHtml(a.service || '')}</b>
      <span style="color:var(--text2);margin-left:8px">${escHtml(a.entity_id || '')}</span>
      ${a.error ? `<span style="color:#f85149;margin-left:8px">${escHtml(a.error)}</span>` : ''}
    </div>`;
  });
  document.getElementById('autoLogDetailBody').innerHTML = html;
  document.getElementById('autoLogDetailOverlay').style.display = 'block';
}

function closeAutoLogDetail() { document.getElementById('autoLogDetailOverlay').style.display = 'none'; }

async function clearAutomationLogs() {
  const days = await HdsDialog.prompt('清理 N 天前的执行记录（输入天数，≥1）：', '30');
  if (days === null) return;
  const n = parseInt(days);
  if (!n || n < 1) { showToast('天数无效', false); return; }
  if (!await HdsDialog.confirm(`确定清理 ${n} 天前的全部执行记录？`)) return;
  try {
    const r = await fetch(`/api/ha_data_store/automation_logs?days=${n}`, { method: 'DELETE' });
    const d = await r.json();
    if (!d.success) { showToast(d.error || '清理失败', false); return; }
    showToast(`已清理 ${d.deleted} 条`, true);
    loadAutomationLogs(1);
  } catch (e) { showToast('请求失败', false); }
}
