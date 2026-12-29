// ============================================================
// db_viewer_devices.js：由 db_viewer.js 拆分出的独立功能脚本（按顺序加载，共享全局作用域）
// ============================================================
// ==============================
//  数据备份
// ==============================
const BACKUP_API = '/api/ha_data_store/backup';
const BACKUP_DL_API = '/api/ha_data_store/backup/download';
let bkData = null;

async function bkLoad() {
  const status = document.getElementById('bkStatus');
  status.textContent = '加载中…';
  try {
    const resp = await fetch(BACKUP_API);
    const json = await resp.json();
    if (!json.success) {
      status.innerHTML = '<span style="color:#e56">加载失败: ' + escHtml(json.error) + '</span>';
      return;
    }
    bkData = json.data;
    bkRenderStatus();
    bkRenderForm();
    bkRenderPending();
    bkRenderList();
  } catch(e) {
    status.innerHTML = '<span style="color:#e56">请求失败: ' + escHtml(String(e)) + '</span>';
  }
}

async function bkPost(body) {
  try {
    const resp = await fetch(BACKUP_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const json = await resp.json();
    showToast(json.message || (json.success ? '完成' : ('失败: ' + json.error)), !!json.success);
    if (json.success) await bkLoad();
    return json;
  } catch(e) {
    showToast('请求失败: ' + e, false);
    return null;
  }
}

function bkRenderStatus() {
  const d = bkData;
  const db = d.database || {};
  const bits = [];
  bits.push('<b>数据库</b> <code>' + escHtml(db.path || '-') + '</code>');
  bits.push('<b>大小</b> ' + escHtml(db.total_size_h || '-') +
    (db.extra_size ? '（含 WAL/SHM ' + escHtml(db.extra_size_h) + '）' : ''));
  if (db.table_count !== undefined) bits.push('<b>表数</b> ' + db.table_count);
  if (db.journal_mode) bits.push('journal=' + escHtml(db.journal_mode));
  bits.push('<b>备份目录</b> <code>' + escHtml(d.settings.dir) + '</code>' +
    (d.settings.dir_is_default ? ' <span class="hint">默认</span>' : ''));
  bits.push('<b>备份</b> ' + d.count + ' 份 / ' + escHtml(d.total_size_h) +
    '（其中自动 ' + d.auto_count + ' 份）');
  bits.push('<b>最近自动备份</b> ' + (d.settings.last_at ? escHtml(d.settings.last_at) : '从未'));
  document.getElementById('bkStatus').innerHTML = bits.join(' ｜ ');
  document.getElementById('bkTick').textContent = d.tick_minutes;

  const warns = d.warnings || [];
  document.getElementById('bkWarnings').innerHTML = warns.length
    ? warns.map(t => '<div class="hint" style="color:#e6a23c;margin:2px 0">⚠ ' + escHtml(t) + '</div>').join('')
    : '<div class="hint" style="color:var(--green);margin:2px 0">✔ 目录可写，计划备份配置正常</div>';
}

function bkRenderForm() {
  const s = bkData.settings;
  document.getElementById('bkEnabled').checked = !!s.enabled;
  document.getElementById('bkSchedule').value = s.schedule || 'daily';
  const hv = s.hour;
  document.getElementById('bkHour').value = /^\d{1,2}:\d{2}$/.test(String(hv))
    ? String(hv).padStart(5, '0')
    : String(Math.max(0, Math.min(23, Number(hv == null ? 3 : hv) || 0))).padStart(2, '0') + ':00';
  document.getElementById('bkWeekday').value = s.weekday;
  document.getElementById('bkKeep').value = s.keep;
  document.getElementById('bkDir').value = s.dir || '';
  bkOnScheduleChange();
}

function bkOnScheduleChange() {
  const v = document.getElementById('bkSchedule').value;
  document.getElementById('bkHourWrap').style.display =
    (v === 'daily' || v === 'weekly') ? '' : 'none';
  document.getElementById('bkWeekdayWrap').style.display = (v === 'weekly') ? '' : 'none';
  const hint = document.getElementById('bkScheduleHint');
  if (v === 'off') hint.textContent = '已关闭计划备份，只能手动点「立即备份」。';
  else if (v === 'hourly') hint.textContent = '每小时整点后检查一次，距上次备份满 1 小时才执行。';
  else if (v === 'daily') hint.textContent = '每天到点后执行一次；若到点时 HA 没运行，启动后会自动补上当天那次。';
  else hint.textContent = '每周指定星期几到点后执行一次；错过也会在下次检查时补上。';
}

function bkRenderPending() {
  const p = (bkData && bkData.pending) || {};
  const banner = document.getElementById('bkPendingBanner');
  if (!p.queued) { banner.style.display = 'none'; return; }
  banner.style.display = 'block';
  document.getElementById('bkPendingText').innerHTML =
    '排队时间 ' + escHtml(p.queued_at || '-') +
    ' ｜ 来源备份 <code>' + escHtml(p.name || '-') + '</code>' +
    ' ｜ 大小 ' + escHtml(p.size_h || '-') +
    (p.pending_exists ? '' : ' <span style="color:#e56">（待恢复文件缺失，重启时会自动取消）</span>');
}

function bkRenderList() {
  const wrap = document.getElementById('bkListWrap');
  const items = bkData.backups || [];
  let html = '<div class="section">'
    + '<div class="eg-head"><h3>📦 备份列表 <span class="hint">共 ' + items.length
    + ' 份 / ' + escHtml(bkData.total_size_h) + '</span></h3>'
    + '<div class="eg-head-actions"><button class="btn-accent" onclick="bkLoad()">🔄 刷新</button></div></div>';
  if (!items.length) {
    wrap.innerHTML = html +
      '<div class="empty" style="padding:14px">还没有备份，点上方「立即备份」生成第一份。</div></div>';
    return;
  }
  const colors = { auto: 'var(--text2)', manual: 'var(--green)', prerestore: '#e6a23c', uploaded: 'var(--accent)' };
  html += '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
    + '<th style="width:150px">时间</th><th style="width:110px">类型</th><th style="width:90px">大小</th>'
    + '<th>文件名</th><th style="width:210px">操作</th></tr></thead><tbody>';
  items.forEach(function(b) {
    html += '<tr>';
    html += '<td style="font-size:12px;white-space:nowrap">' + escHtml(b.created_at) + '</td>';
    html += '<td><span class="badge" style="color:' + (colors[b.tag] || 'var(--text2)') + '">' +
      escHtml(b.tag_label) + '</span></td>';
    html += '<td style="font-size:12px">' + escHtml(b.size_h) + '</td>';
    html += '<td style="font-size:11px;word-break:break-all"><code>' + escHtml(b.name) + '</code></td>';
    html += '<td style="white-space:nowrap">';
    html += '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="bkDownload(\'' + escJsAttr(b.name) + '\')">⬇ 下载</button> ';
    html += '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="bkRestore(\'' + escJsAttr(b.name) +
      '\',\'' + escJsAttr(b.created_at) + '\')">♻ 恢复</button> ';
    html += '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="bkDelete(\'' + escJsAttr(b.name) + '\')">🗑 删除</button>';
    html += '</td></tr>';
  });
  html += '</tbody></table></div>';
  html += '<div class="hint" style="margin-top:8px">「恢复前快照」是每次应用恢复前自动留下的退路；'
    + '手动备份与快照类备份不会被自动清理，只有「自动」备份按保留份数滚动删除。</div>';
  wrap.innerHTML = html + '</div>';
}

async function bkCreate() {
  await bkPost({ action: 'create' });
}

// 通用可视化目录选择器：回填指定输入框；relative=true 时选中的 config 内路径自动换算为相对路径
async function pickPath(inputId, opts) {
  const o = opts || {};
  const isFileMode = o.mode === 'file';
  const multi = !!o.multi && isFileMode;
  const box = document.getElementById(inputId);
  if (!box) return;
  const curRaw = (box.value || '').trim();
  const cur = multi
    ? (curRaw.split(/[\n,]+/).map(function(s) { return s.trim(); }).filter(Boolean)[0] || '')
    : curRaw;
  const picked = new Set();
  ensurePwDialogStyle();
  const mask = document.createElement('div');
  mask.className = 'hds-pw-mask';
  mask.innerHTML = '<div class="hds-pw-dialog hds-dir-dialog" role="dialog" aria-modal="true">'
    + '<h4>' + (multi ? '📄 选择文件（可多选）' : (isFileMode ? '📄 选择文件' : '📂 选择目录')) + '</h4>'
    + (o.check ? '' : '<div class="hds-dir-tip">如需访问其他目录，请到 <a href="javascript:void(0)" data-act="goto-security">【账户安全 → 安全设置】</a> 中添加</div>')
    + '<div data-role="roots" class="hds-dir-roots"></div>'
    + '<div class="hds-dir-bar">'
    + '<button class="btn-accent" type="button" data-act="up">⬆ 上一级</button>'
    + '<input type="text" data-role="path" placeholder="可直接输入绝对路径">'
    + '</div>'
    + '<div data-role="list" class="hds-dir-list"></div>'
    + '<div class="hds-pw-err"></div>'
    + '<div class="hds-dir-actions"><button class="btn-accent" type="button" data-act="cancel">取消</button>'
    + '<button class="btn-green" type="button" data-act="ok">'
    + (multi ? '添加所选文件' : (isFileMode ? '选择此路径' : '选择此目录')) + '</button></div></div>';
  document.body.appendChild(mask);
  const gotoSec = mask.querySelector('[data-act="goto-security"]');
  if (gotoSec) gotoSec.addEventListener('click', function () {
    close();
    switchTab('user');
    akSetMode('security');
  });
  const pathInput = mask.querySelector('[data-role="path"]');
  const listEl = mask.querySelector('[data-role="list"]');
  const rootsEl = mask.querySelector('[data-role="roots"]');
  const errEl = mask.querySelector('.hds-pw-err');
  let state = { path: cur, parent: '', configDir: '' };
  function close() { mask.remove(); }
  async function load(p) {
    errEl.textContent = '';
    listEl.innerHTML = '<div class="hint" style="padding:8px">加载中…</div>';
    try {
      const url = secDirsUrl(p, !!o.check)
        + (isFileMode ? '&files=1&ext=' + encodeURIComponent((o.exts || []).join(',')) : '');
      const r = await fetch(url, secDirsFetchOptions(!!o.check));
      const j = await r.json();
      if (!j.success) { errEl.textContent = j.error || '读取目录失败'; listEl.innerHTML = ''; return; }
      state = { path: j.path, parent: j.parent || '', configDir: j.config_dir || '' };
      pathInput.value = j.path;
      mask.querySelector('[data-act="up"]').disabled = !j.parent;
      rootsEl.innerHTML = (j.roots || []).map(function (r) {
        return '<button type="button" class="hds-dir-root' + (r === j.path ? ' active' : '')
          + '" data-root="' + escAttr(r) + '">' + escHtml(r) + '</button>';
      }).join('');
      const dirRows = (j.dirs || []).map(d => '<div class="hds-dir-item" data-p="' + escAttr(d.path)
        + '" title="' + escAttr(d.path) + '"><span class="ic">📁</span><span>'
        + escHtml(d.name) + '</span></div>').join('');
      const fileRows = (j.files || []).map(f => {
        if (multi) {
          return '<div class="hds-dir-item' + (picked.has(f.path) ? ' is-picked' : '')
            + '" data-p="' + escAttr(f.path) + '" data-kind="file" style="cursor:pointer" title="' + escAttr(f.path) + '">'
            + '<input type="checkbox" style="width:auto;margin:0"' + (picked.has(f.path) ? ' checked' : '') + '>'
            + '<span class="ic">📄</span><span>' + escHtml(f.name) + '</span></div>';
        }
        return '<div class="hds-dir-item" data-p="' + escAttr(f.path)
          + '" data-kind="file" title="' + escAttr(f.path) + '"><span class="ic">📄</span><span>'
          + escHtml(f.name) + '</span></div>';
      }).join('');
      listEl.innerHTML = (dirRows + fileRows)
        || '<div class="hint" style="padding:10px">（无子目录或匹配文件）</div>';
    } catch (e) {
      errEl.textContent = '请求失败：' + e;
      listEl.innerHTML = '';
    }
  }
  listEl.addEventListener('click', function (e) {
    const row = e.target.closest('[data-p]');
    if (!row) return;
    if (row.getAttribute('data-kind') === 'file') {
      if (multi) {
        const p = row.getAttribute('data-p');
        const cb = row.querySelector('input[type="checkbox"]');
        if (e.target === cb) {
          if (cb.checked) picked.add(p); else picked.delete(p);
        } else {
          if (picked.has(p)) picked.delete(p); else picked.add(p);
          if (cb) cb.checked = picked.has(p);
        }
        row.classList.toggle('is-picked', picked.has(p));
        return;
      }
      box.value = row.getAttribute('data-p');
      close();
      if (typeof o.onChange === 'function') { try { o.onChange(); } catch (e) { /* ignore */ } }
      return;
    }
    load(row.getAttribute('data-p'));
  });
  pathInput.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') { e.preventDefault(); load(pathInput.value.trim()); }
  });
  rootsEl.addEventListener('click', function (e) {
    const btn = e.target.closest('[data-root]');
    if (btn) load(btn.getAttribute('data-root'));
  });
  mask.querySelector('[data-act="up"]').addEventListener('click', function () {
    if (state.parent) load(state.parent);
  });
  mask.querySelector('[data-act="cancel"]').addEventListener('click', close);
  mask.querySelector('[data-act="ok"]').addEventListener('click', function () {
    if (multi) {
      let extra = Array.from(picked);
      if (!extra.length) {
        const manual = (pathInput.value.trim() || '');
        if (manual) extra = [manual];
      }
      if (!extra.length) { errEl.textContent = '请先勾选要添加的文件'; return; }
      const existing = String(box.value || '').split(/[\n,]+/).map(function(s) { return s.trim(); }).filter(Boolean);
      extra.forEach(function(p) { if (existing.indexOf(p) < 0) existing.push(p); });
      box.value = existing.join('\n');
      close();
      if (typeof o.onChange === 'function') { try { o.onChange(); } catch (e) { /* ignore */ } }
      return;
    }
    let val = pathInput.value.trim() || state.path;
    if (o.relative && state.configDir) {
      const base = state.configDir.replace(/\\/g, '/').replace(/\/+$/, '');
      const norm = val.replace(/\\/g, '/');
      if (norm.indexOf(base + '/') === 0) val = norm.slice(base.length + 1);
    }
    box.value = val;
    close();
    if (typeof o.onChange === 'function') { try { o.onChange(); } catch (e) { /* ignore */ } }
    if (o.check && typeof secCheckFsRoot === 'function') secCheckFsRoot();
  });
  mask.addEventListener('click', function (e) { if (e.target === mask) close(); });
  if (o.check) {
    // 候选根测试浏览：直接打开输入路径（空则默认 /media 或 config 目录）
    await load(cur || '');
  } else {
    let start = '';
    if (multi && cur) {
      const c0 = cur.replace(/\\/g, '/');
      if (c0.charAt(0) === '/') start = c0.replace(/\/[^/]*$/, '') || '/';
    }
    await load(start);
    if (!multi && cur) {
      const start2 = (o.relative && cur.charAt(0) !== '/' && state.configDir)
        ? state.configDir.replace(/\\/g, '/').replace(/\/+$/, '') + '/' + cur
        : cur;
      await load(start2);
    }
  }
}
async function pickDir(inputId, opts) { return pickPath(inputId, opts); }
async function bkPickDir() { return pickDir('bkDir'); }

async function bkSaveSettings() {
  const use2fa = !!window.__HDS_2FA_ENABLED__;
  const ans = use2fa
    ? await askPasswordAndCode('保存备份设置', '需管理员密码 + 通知验证码确认修改备份设置。', '保存')
    : await askPassword('保存备份设置', '请输入管理员密码确认修改备份设置。', '保存');
  if (!ans) return;
  await bkPost({
    action: 'save_settings',
    enabled: document.getElementById('bkEnabled').checked,
    schedule: document.getElementById('bkSchedule').value,
    hour: parseInt(document.getElementById('bkHour').value, 10) || 0,
    weekday: parseInt(document.getElementById('bkWeekday').value),
    keep: parseInt(document.getElementById('bkKeep').value),
    dir: document.getElementById('bkDir').value.trim(),
    admin_password: use2fa ? ans.password : ans,
    code: use2fa ? ans.code : '',
  });
}

async function bkIntegrity() {
  if (!await HdsDialog.confirm('对运行中的数据库做完整性检查？\n\n检查是只读的，不会修改数据；较大的库可能需要几十秒。')) return;
  const box = document.getElementById('bkIntegrityResult');
  box.style.color = '';
  box.textContent = '检查中，请稍候…';
  const json = await bkPost({ action: 'integrity' });
  if (!json) { box.style.color = '#e56'; box.textContent = '请求失败'; return; }
  if (!json.success) { box.style.color = '#e56'; box.textContent = '失败: ' + json.error; return; }
  const ok = json.data && json.data.ok;
  box.style.color = ok ? 'var(--green)' : '#e56';
  box.textContent = (ok ? '✔ ' : '✘ ') + ((json.data && json.data.message) || '');
}

async function bkPrune() {
  const s = (bkData && bkData.settings) || {};
  if (!await HdsDialog.confirm('清理多余的「自动」备份，保留最近 ' + s.keep + ' 份？\n\n手动备份与恢复前快照不会被删除。')) return;
  await bkPost({ action: 'prune' });
}

function bkDownload(name) {
  window.open(withPageKey(BACKUP_DL_API + '?name=' + encodeURIComponent(name)), '_blank');
}

async function bkDelete(name) {
  if (!await HdsDialog.confirm('确定删除这份备份？\n\n' + name + '\n\n删除后无法恢复。')) return;
  try {
    const resp = await fetch(BACKUP_API + '?name=' + encodeURIComponent(name), { method: 'DELETE' });
    const json = await resp.json();
    showToast(json.success ? json.message : ('失败: ' + json.error), json.success);
    if (json.success) bkLoad();
  } catch(e) { showToast('请求失败: ' + e, false); }
}

async function bkRestore(name, createdAt) {
  if (!await HdsDialog.confirm('确定恢复这份备份？\n\n' + name + '\n创建时间：' + createdAt + '\n\n' +
    '· 会用这份备份覆盖当前整个数据库（含全部历史记录、配置、接口定义、实体→网络 token）\n' +
    '· 服务端会先自动留一份「恢复前快照」作为退路\n' +
    '· 恢复需要你手动重启 Home Assistant 后才会真正应用')) return;
  const use2fa = !!window.__HDS_2FA_ENABLED__;
  const ans = use2fa
    ? await askPasswordAndCode('恢复数据库备份', '需管理员密码 + 通知验证码确认恢复。', '排队恢复')
    : await askPassword('恢复数据库备份', '请输入管理员密码确认恢复。', '排队恢复');
  if (!ans) return;
  await bkPost({ action: 'queue_restore', name: name, confirm: 'RESTORE',
                 admin_password: use2fa ? ans.password : ans,
                 code: use2fa ? ans.code : '' });
}

async function bkCancelRestore() {
  if (!await HdsDialog.confirm('取消排队中的恢复？当前数据库不会发生任何变化。')) return;
  await bkPost({ action: 'cancel_restore' });
}

function bkToggleGuide() {
  const body = document.getElementById('bkGuideBody');
  const btn = document.getElementById('bkGuideToggle');
  const summary = document.getElementById('bkGuideSummary');
  if (!body || !btn) return;
  const hidden = body.style.display === 'none';
  body.style.display = hidden ? 'block' : 'none';
  if (summary) summary.style.display = hidden ? 'none' : 'block';
  btn.textContent = hidden ? '收起 ▲' : '展开 ▼';
}

// ==============================
//  实体→网络 推送管理
// ==============================
const PUSH_API = '/api/ha_data_store/push_targets';
const PUSH_CONTROL_API = '/api/ha_data_store/push_control/';
const PUSH_CAP_API = '/api/ha_data_store/push_entity_capabilities';
const PUSH_LOGS_API = '/api/ha_data_store/push_control_logs';
let pushEntityAttrs = null;
let pushTargetsCache = [];
let ptCapabilities = null;   // 当前加载实体的可控能力
let ptEditingId = 0;         // 0 = 新增，非 0 = 编辑中的目标 id
let ptTestTarget = null;
let ptTestCaps = null;
let ptTestActions = [];

// ── 使用说明：折叠 / 动作目录懒加载 ──────────────────────────


async function loadPushGuideCatalog() {
  const box = document.getElementById('pushGuideCatalog');
  box.innerHTML = '<div class="hint" style="margin:0">加载中…</div>';
  try {
    const resp = await fetch(PUSH_CAP_API);
    const json = await resp.json();
    if (!json.success) {
      box.innerHTML = '<div class="hint" style="margin:0">加载失败: ' + escHtml(json.error) + '</div>';
      return;
    }
    const catalog = (json.data && json.data.catalog) || [];
    if (!catalog.length) {
      box.innerHTML = '<div class="hint" style="margin:0">后端未返回动作目录</div>';
      return;
    }
    let total = 0;
    let html = '<div class="table-wrap" style="max-height:360px;overflow-y:auto"><table style="font-size:12px">';
    html += '<thead><tr><th style="width:130px">域</th><th style="width:70px">风险</th><th>可用动作（点击可展开该域的参数字段）</th></tr></thead><tbody>';
    catalog.forEach(function(d) {
      const acts = d.actions || [];
      total += acts.length;
      const names = acts.map(function(a) {
        return '<code>' + escHtml(a.action) + '</code>';
      }).join(' ');
      html += '<tr>';
      html += '<td><code>' + escHtml(d.domain) + '</code></td>';
      html += '<td>' + (d.high_risk
        ? '<span class="badge" style="color:#e6a23c">高风险</span>'
        : '<span class="hint" style="margin:0">普通</span>') + '</td>';
      html += '<td style="line-height:2">' + names + '</td>';
      html += '</tr>';
    });
    html += '</tbody></table></div>';
    html += '<div class="hint" style="margin-top:6px">共 <b>' + catalog.length + '</b> 个域 / <b>' + total +
      '</b> 个动作。具体某个实体能用哪些动作、参数范围多少，以「加载属性」后步骤 3 的清单为准（枚举与范围从实体属性实时读取）。</div>';
    box.innerHTML = html;
  } catch(e) {
    box.innerHTML = '<div class="hint" style="margin:0">加载失败: ' + escHtml(String(e)) + '</div>';
  }
}

async function loadPushTargets() {
  const div = document.getElementById('pushTargetList');
  try {
    const resp = await fetch(PUSH_API);
    const json = await resp.json();
    if (!json.success) { div.innerHTML = '<div class="empty">加载失败</div>'; return; }
    const items = json.data || [];
    pushTargetsCache = items;
    setSubTabBadge('push', items.length);
    const hintEl = document.getElementById('pushListHint');
    if (hintEl) hintEl.textContent = '共 ' + items.length + ' 条';
    if (items.length === 0) {
      div.innerHTML = '<div class="empty" style="padding:8px">暂无数据访问配置</div>';
      return;
    }
    const readBase = window.location.origin + '/api/ha_data_store/push_data/';
    const ctrlBase = window.location.origin + PUSH_CONTROL_API;
    let html = '<div class="table-wrap"><table class="auto-fit"><thead><tr>';
    html += '<th>实体ID</th><th>名称</th><th>访问地址（只读）</th><th>控制地址（POST）</th><th>控制</th><th>更新时间</th><th style="width:150px">操作</th>';
    html += '</tr></thead><tbody>';
    items.forEach(t => {
      // 展示/复制用模板：token + <你的key>，不嵌入当前页面 Key
      const readUrl = readBase + (t.push_token || '') + '?key=<你的key>';
      const ctrlUrl = ctrlBase + (t.control_token || '') + '?key=<你的key>';
      const acts = Array.isArray(t.allowed_actions) ? t.allowed_actions : [];
      const isAll = acts.indexOf('*') >= 0;
      let ctrlCell;
      if (!t.control_enabled) ctrlCell = '<span class="badge" style="opacity:.55">未开启</span>';
      else if (!acts.length) ctrlCell = '<span class="badge" style="color:#e6a23c">无动作</span>';
      else ctrlCell = '<span class="badge" style="color:var(--green)">' + (isAll ? '全部动作' : acts.length + ' 个动作') + '</span>';

      html += '<tr>';
      html += '<td><strong>' + escHtml(t.entity_id) + '</strong><div class="hint" style="margin:0">#' + t.id + '</div></td>';
      html += '<td>' + escHtml(t.name || t.entity_id) + '</td>';
      html += '<td>' + pushUrlCell(readUrl, t.push_token) + '</td>';
      html += '<td>' + pushUrlCell(ctrlUrl, t.control_token) + '</td>';
      html += '<td>' + ctrlCell + '</td>';
      html += '<td style="font-size:12px;color:var(--text2)">' + fmtTime(t.updated_at) + '</td>';
      html += '<td style="white-space:nowrap">';
      html += '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="editPushTarget(' + t.id + ')">编辑</button> ';
      if (t.control_enabled) html += '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="openPushTest(' + t.id + ', event)">测试</button> ';
      html += '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delPushTarget(' + t.id + ')">🗑 删除</button>';
      html += '</td></tr>';
    });
    html += '</tbody></table></div>';
    div.innerHTML = html;
  } catch(e) { div.innerHTML = '<div class="empty">请求失败</div>'; }
}

function pushUrlCell(url, token) {
  if (!token) return '<span class="hint">-</span>';
  return '<div class="push-url-cell">'
    + '<code class="push-url-txt" title="' + escAttr(url) + '">' + escHtml(url) + '</code>'
    + '<button type="button" class="push-url-copy" '
    + 'onclick="event.stopPropagation();copyPushUrl(\'' + escJsAttr(url) + '\')" '
    + 'title="复制地址（请把 <你的key> 替换成自己的 API Key）">📋 复制</button>'
    + '</div>';
}

async function loadPushEntityState() {
  const entityId = document.getElementById('ptEntityId').value.trim();
  if (!entityId) { showToast('请输入实体 ID', false); return; }

    document.getElementById('ptEntityMeta').textContent = '加载中...';
  document.getElementById('ptBodyStep').style.display = 'none';
  document.getElementById('ptControlStep').style.display = 'none';
  document.getElementById('ptSaveStep').style.display = 'none';
  pushEntityAttrs = null;
  ptCapabilities = null;

  try {
    const [stateResp, capResp] = await Promise.all([
      fetch('/api/ha_data_store/entity_state?entity_id=' + encodeURIComponent(entityId)),
      fetch(PUSH_CAP_API + '?entity_id=' + encodeURIComponent(entityId)),
    ]);
    const json = await stateResp.json();
    if (!json.success) {
      document.getElementById('ptEntityMeta').textContent = '错误: ' + json.error; return;
    }
    pushEntityAttrs = json.data;
    const d = pushEntityAttrs;
    document.getElementById('ptEntityMeta').innerHTML =
      '<b>状态:</b> ' + escHtml(String(d.state)) +
      ' | <b>属性字段数:</b> ' + (d.attribute_tree ? d.attribute_tree.length : 0);

    document.getElementById('ptBodyStep').style.display = 'block';
    document.getElementById('ptSaveStep').style.display = 'block';

    // 填充属性树
    const tree = d.attribute_tree || [];
    renderPtAttrTree(tree);

    // 控制能力探测（失败不阻塞读取配置）
    try {
      const capJson = await capResp.json();
      if (capJson.success) ptCapabilities = capJson.data;
    } catch(e) { ptCapabilities = null; }
    renderPtControlStep(entityId);
  } catch(e) {
    document.getElementById('ptEntityMeta').textContent = '请求失败: ' + e;
  }
}

// ── 步骤 3：控制能力与动作清单 ──────────────────────────────
function renderPtControlStep(entityId) {
  const step = document.getElementById('ptControlStep');
  const meta = document.getElementById('ptControlMeta');
  const unsup = document.getElementById('ptControlUnsupported');
  const body = document.getElementById('ptControlBody');
  step.style.display = 'block';

  const caps = ptCapabilities;
  const domain = (caps && caps.domain) || entityId.split('.')[0];
  if (!caps || !caps.controllable) {
    body.style.display = 'none';
    unsup.style.display = 'block';
    unsup.innerHTML = '该实体不支持控制：' + escHtml((caps && caps.error) || '能力探测失败') +
      ' — 仍可保存为只读数据访问。';
    meta.innerHTML = '<b>域:</b> ' + escHtml(domain);
    return;
  }
  unsup.style.display = 'none';
  body.style.display = 'block';
  meta.innerHTML = '<b>域:</b> ' + escHtml(domain) +
    ' | <b>可用动作:</b> ' + caps.actions.length +
    ' | <b>当前状态:</b> ' + escHtml(String(caps.state));

  const warn = document.getElementById('ptHighRiskWarn');
  if (caps.high_risk) {
    warn.style.display = 'block';
    warn.innerHTML = '⚠ 该实体属于<b>高风险域</b>（门锁 / 报警器 / 警报器等）。映射出去等于交出该设备的控制权，请只在必要时开启，并严格限制允许动作与参数。';
  } else {
    warn.style.display = 'none';
  }
  renderPtActionList(caps.actions || []);
  onPtControlToggle();
}

function renderPtActionList(actions) {
  const box = document.getElementById('ptActionList');
  if (!actions.length) { box.innerHTML = '<div class="hint">该实体当前没有可用动作</div>'; return; }
  let html = '';
  actions.forEach(function(a, idx) {
    const params = a.params || {};
    const pkeys = Object.keys(params);
    html += '<div style="border-bottom:1px solid var(--border);padding:6px 2px">';
    html += '<label style="display:flex;align-items:center;gap:8px;cursor:pointer;flex-wrap:wrap">';
    html += '<input type="checkbox" class="pt-act-cb" data-action="' + escAttr(a.action) + '" style="width:auto" onchange="onPtActionToggle()">';
    html += '<b>' + escHtml(a.label || a.action) + '</b>';
    html += '<code style="font-size:11px;color:var(--text2)">' + escHtml(a.action) + '</code>';
    html += '<span class="hint" style="margin:0">' + escHtml(a.service) + '</span>';
    if (a.high_risk) html += '<span class="badge" style="color:#e6a23c">高风险</span>';
    if (pkeys.length) {
      html += '<span style="cursor:pointer;color:var(--accent);font-size:11px" onclick="event.preventDefault();togglePtActParams(' + idx + ')">参数 ▾</span>';
    }
    html += '</label>';
    if (pkeys.length) {
      html += '<div id="pt-act-' + idx + '" style="display:none;margin:6px 0 4px 24px">';
      pkeys.forEach(function(pk) {
        const spec = params[pk] || {};
        html += '<div style="display:flex;align-items:center;gap:8px;margin:4px 0;flex-wrap:wrap">';
        html += '<span style="min-width:140px;font-size:12px">' + escHtml(spec.label || pk) + '</span>';
        html += '<code style="font-size:11px;color:var(--text2)">' + escHtml(pk) + '</code>';
        html += '<span class="hint" style="margin:0">' + escHtml(ptParamDesc(spec)) + '</span>';
        html += '<select class="pt-lock-sel" data-action="' + escAttr(a.action) + '" data-param="' + escAttr(pk) +
          '" onchange="onPtLockChange(this)" style="width:96px;font-size:12px">';
        html += '<option value="free">可传入</option><option value="value">固定值</option><option value="range">限幅</option>';
        html += '</select>';
        html += '<span class="pt-lock-val" data-action="' + escAttr(a.action) + '" data-param="' + escAttr(pk) +
          '" style="display:none;align-items:center;gap:4px"></span>';
        html += '</div>';
      });
      html += '</div>';
    }
    html += '</div>';
  });
  box.innerHTML = html;
}

function ptParamDesc(spec) {
  if (!spec) return '';
  if (spec.type === 'enum') return '枚举: ' + ((spec.options || []).join(' / ') || '无') + (spec.required ? ' · 必填' : '');
  if (spec.type === 'rgb') return 'RGB 0-255 · 形如 255,0,0';
  if (spec.type === 'bool') return '是 / 否' + (spec.required ? ' · 必填' : '');
  if (spec.type === 'str') return '文本' + (spec.max_len ? '（≤' + spec.max_len + '）' : '') + (spec.required ? ' · 必填' : '');
  const parts = [];
  if (spec.min !== undefined && spec.min !== null) parts.push('min ' + spec.min);
  if (spec.max !== undefined && spec.max !== null) parts.push('max ' + spec.max);
  if (spec.step) parts.push('step ' + spec.step);
  return (spec.type || '') + (parts.length ? '（' + parts.join(', ') + '）' : '') + (spec.required ? ' · 必填' : '');
}

function ptValueInputHtml(cls, spec, val, param) {
  const v = (val === undefined || val === null) ? '' : String(val);
  const dataAttr = param ? ' data-param="' + escAttr(param) + '"' : '';
  const base = 'class="' + cls + '"' + dataAttr;
  if (spec && spec.type === 'enum') {
    let h = '<select ' + base + ' style="width:150px;font-size:12px">';
    (spec.options || []).forEach(function(o) {
      h += '<option value="' + escAttr(o) + '"' + (String(o) === v ? ' selected' : '') + '>' + escHtml(o) + '</option>';
    });
    return h + '</select>';
  }
  if (spec && spec.type === 'bool') {
    return '<select ' + base + ' style="width:90px;font-size:12px">' +
      '<option value="true"' + (v === 'true' ? ' selected' : '') + '>是</option>' +
      '<option value="false"' + (v === 'false' ? ' selected' : '') + '>否</option></select>';
  }
  if (spec && spec.type === 'str') {
    return '<input ' + base + ' style="width:150px;font-size:12px" value="' + escAttr(v) + '">';
  }
  if (spec && spec.type === 'rgb') {
    return '<input ' + base + ' placeholder="255,0,0" style="width:110px;font-size:12px" value="' + escAttr(v) + '">';
  }
  return '<input type="number" step="any" ' + base + ' style="width:110px;font-size:12px" value="' + escAttr(v) + '">';
}

function ptFindParamSpec(action, param) {
  if (!ptCapabilities || !ptCapabilities.actions) return null;
  for (let i = 0; i < ptCapabilities.actions.length; i++) {
    const a = ptCapabilities.actions[i];
    if (a.action === action) return (a.params || {})[param] || null;
  }
  return null;
}

function togglePtActParams(idx) {
  const el = document.getElementById('pt-act-' + idx);
  if (el) el.style.display = el.style.display === 'none' ? 'block' : 'none';
}

function onPtActionToggle() {
  // 勾选动作时自动展开其参数区，便于发现可锁定项
  document.querySelectorAll('#ptActionList .pt-act-cb').forEach(function(cb) {
    if (!cb.checked) return;
    const label = cb.closest('label');
    const box = label && label.nextElementSibling;
    if (box && box.id && box.id.indexOf('pt-act-') === 0 && box.style.display === 'none') {
      box.style.display = 'block';
    }
  });
}

function ptSelectAllActions(on) {
  document.querySelectorAll('#ptActionList .pt-act-cb').forEach(function(cb) { cb.checked = !!on; });
}

function onPtControlToggle() {
  const on = document.getElementById('ptControlEnabled').checked;
  const warn = document.getElementById('ptSaveHint');
  const acts = document.querySelectorAll('#ptActionList .pt-act-cb:checked').length;
  if (on && acts === 0) {
    warn.style.display = 'block';
    warn.textContent = '已启用控制但未勾选任何动作：该控制地址会拒绝所有控制请求（等价于不可用）。';
  } else {
    warn.style.display = 'none';
  }
}

function onPtLockChange(sel) {
  const wrap = sel.parentElement.querySelector('.pt-lock-val');
  const mode = sel.value;
  if (!wrap) return;
  const spec = ptFindParamSpec(sel.dataset.action, sel.dataset.param);
  if (mode === 'free') { wrap.style.display = 'none'; wrap.innerHTML = ''; return; }
  wrap.style.display = 'inline-flex';
  if (mode === 'value') {
    wrap.innerHTML = '<span class="hint" style="margin:0">=</span>' + ptValueInputHtml('pt-cst-val', spec, '', '');
    const el = wrap.querySelector('.pt-cst-val');
    if (spec && spec.type === 'bool') el.value = 'true';
  } else {
    const lo = (spec && spec.min !== undefined) ? spec.min : '';
    const hi = (spec && spec.max !== undefined) ? spec.max : '';
    wrap.innerHTML = '下限 <input class="pt-cst-min" style="width:70px;font-size:12px" value="' + escAttr(lo) + '">'
      + ' 上限 <input class="pt-cst-max" style="width:70px;font-size:12px" value="' + escAttr(hi) + '">';
  }
}

function collectPtConstraints() {
  const out = {};
  document.querySelectorAll('#ptActionList .pt-lock-sel').forEach(function(sel) {
    const mode = sel.value;
    if (mode === 'free') return;
    const action = sel.dataset.action;
    const param = sel.dataset.param;
    const wrap = sel.parentElement.querySelector('.pt-lock-val');
    if (!wrap) return;
    out[action] = out[action] || {};
    if (mode === 'value') {
      const el = wrap.querySelector('.pt-cst-val');
      if (!el) return;
      const spec = ptFindParamSpec(action, param);
      let val = el.value;
      if (val === '' || val === null) return;
      if (spec && spec.type === 'bool') val = (val === 'true');
      else if (spec && spec.type !== 'str' && spec.type !== 'enum' && spec.type !== 'rgb') {
        const num = Number(val);
        if (isNaN(num)) return;
        val = num;
      }
      out[action][param] = { lock: 'value', value: val };
    } else {
      const rule = { lock: 'range' };
      const lo = wrap.querySelector('.pt-cst-min');
      const hi = wrap.querySelector('.pt-cst-max');
      if (lo && lo.value !== '') rule.min = Number(lo.value);
      if (hi && hi.value !== '') rule.max = Number(hi.value);
      if (rule.min === undefined && rule.max === undefined) return;
      out[action][param] = rule;
    }
  });
  return out;
}

function ptApplyConstraints(constraints) {
  if (!constraints) return;
  document.querySelectorAll('#ptActionList .pt-lock-sel').forEach(function(sel) {
    const action = sel.dataset.action;
    const param = sel.dataset.param;
    const rule = (constraints[action] || {})[param];
    if (!rule || !rule.lock) return;
    sel.value = rule.lock;
    onPtLockChange(sel);
    const wrap = sel.parentElement.querySelector('.pt-lock-val');
    if (rule.lock === 'value') {
      const el = wrap.querySelector('.pt-cst-val');
      if (el) el.value = (rule.value === null || rule.value === undefined) ? '' : String(rule.value);
    } else {
      const lo = wrap.querySelector('.pt-cst-min');
      const hi = wrap.querySelector('.pt-cst-max');
      if (lo && rule.min !== undefined) lo.value = rule.min;
      if (hi && rule.max !== undefined) hi.value = rule.max;
    }
  });
}

function ptApplyFieldMapping(fm) {
  if (!fm) return;
  const keys = Object.keys(fm);
  if (!keys.length) return;
  document.querySelectorAll('#ptAttrTreeContent .pt-tree-cb').forEach(function(cb) {
    if (keys.indexOf(cb.dataset.path) >= 0) cb.checked = true;
  });
}

function ptResetForm() {
  ptEditingId = 0;
  ptCapabilities = null;
  document.getElementById('ptFormTitle').textContent = '添加数据访问';
  document.getElementById('ptEntityId').value = '';
  document.getElementById('ptEntityMeta').textContent = '';
  document.getElementById('ptName').value = '';
  document.getElementById('ptInterval').value = '0';
  document.getElementById('ptRateLimit').value = '60';
  document.getElementById('ptAllowRaw').checked = false;
  document.getElementById('ptControlEnabled').checked = false;
  document.getElementById('ptBodyStep').style.display = 'none';
  document.getElementById('ptControlStep').style.display = 'none';
  document.getElementById('ptSaveStep').style.display = 'none';
  document.querySelector('input[name="ptBodyMode"][value="full"]').checked = true;
  onPtBodyModeChange();
  closePushTest();
}

async function ptLoadIntoForm(t) {
  ptEditingId = t.id;
  document.getElementById('ptFormTitle').textContent = '编辑数据访问 #' + t.id + '（' + t.entity_id + '）';
  document.getElementById('ptEntityId').value = t.entity_id;
  document.getElementById('ptName').value = t.name || '';
  document.getElementById('ptInterval').value = t.interval_min || 0;
  document.getElementById('ptRateLimit').value = (t.rate_limit_per_min === undefined ? 60 : t.rate_limit_per_min);
  document.getElementById('ptAllowRaw').checked = !!t.allow_raw_service;

  const mode = t.body_mode || 'full';
  const radio = document.querySelector('input[name="ptBodyMode"][value="' + mode + '"]');
  if (radio) radio.checked = true;
  onPtBodyModeChange();

  await loadPushEntityState();

  const acts = Array.isArray(t.allowed_actions) ? t.allowed_actions : [];
  const isAll = acts.indexOf('*') >= 0;
  document.querySelectorAll('#ptActionList .pt-act-cb').forEach(function(cb) {
    cb.checked = isAll || acts.indexOf(cb.dataset.action) >= 0;
  });
  ptApplyConstraints(t.param_constraints || {});
  ptApplyFieldMapping(t.field_mapping || {});
  document.getElementById('ptControlEnabled').checked = !!t.control_enabled;
  onPtControlToggle();
}

async function editPushTarget(id) {
  const t = pushTargetsCache.find(function(x) { return x.id === id; });
  if (!t) { showToast('未找到该配置，请先刷新列表', false); return; }
  await ptLoadIntoForm(t);
  toggleCreateSection('pushCreateSection', 'pushCreateToggle',
    '➕ 添加数据访问', '✕ 收起添加', 'ptEntityId', true);
  showToast('已载入 #' + id + '，修改后点保存生效', true);
}

function renderPtAttrTree(tree) {
  const container = document.getElementById('ptAttrTreeContent');
  // 将扁平路径重组为树
  const rootNodes = [];
  const pathMap = {};
  tree.forEach(n => { pathMap[n.path] = n; });
  
  tree.forEach(node => {
    const path = node.path;
    const lastDot = path.lastIndexOf('.');
    if (lastDot > 0) {
      const parentPath = path.substring(0, lastDot);
      const parent = pathMap[parentPath];
      if (parent) {
        if (!parent._children) parent._children = [];
        parent._children.push(node);
      } else {
        rootNodes.push(node);
      }
    } else {
      rootNodes.push(node);
    }
  });

  let html = '';
  rootNodes.forEach(node => {
    html += buildPtTreeNode(node, 0);
  });
  container.innerHTML = html || '<div class="empty">无属性</div>';
}

function buildPtTreeNode(node, depth) {
  const path = escHtml(node.path);
  const pad = 'padding-left:' + (depth * 16 + 4) + 'px';
  let html = '';
  const hasChildren = node._children && node._children.length > 0;
  
  if (node.type === 'list') {
    html += '<div class="tree-node" style="' + pad + '"><input type="checkbox" class="pt-tree-cb" data-path="' + escAttr(node.path) + '" onchange="onPtTreeChange()"> 📋 <b>' + path + '</b>: [<em>' + (node.length || 0) + ' 个元素</em>]</div>';
  } else if (node.type === 'dict' || hasChildren) {
    const subKeys = hasChildren ? node._children.map(c => c.path.split('.').pop()).join(', ') : (node.keys || []).join(', ');
    const cid = 'pt-ch-' + path.replace(/\./g, '_');
    html += '<div class="tree-node array-node" style="' + pad + '" onclick="togglePtTreeNode(this)"><input type="checkbox" class="pt-tree-cb" data-path="' + escAttr(node.path) + '" onchange="onPtNodeCheck(this)" onclick="event.stopPropagation()"> 📂 <b>' + path + '</b>: {' + escHtml(subKeys) + '}</div>';
    if (hasChildren) {
      html += '<div id="' + cid + '" class="pt-children" style="display:none">';
      node._children.forEach(child => { html += buildPtTreeNode(child, depth + 1); });
      html += '</div>';
    }
  } else {
    const v = node.value === null ? '<span style="color:#666">null</span>' : escHtml(String(node.value !== undefined ? node.value : ''));
    html += '<div class="tree-node" style="' + pad + '"><input type="checkbox" class="pt-tree-cb" data-path="' + escAttr(node.path) + '" onchange="onPtTreeChange()"> ' + path + ': <span style="color:#7ec699">' + v + '</span> <span style="color:#666">(' + escHtml(node.type) + ')</span></div>';
  }
  return html;
}

function togglePtTreeNode(el) {
  const children = el.nextElementSibling;
  if (children && children.classList.contains('pt-children')) {
    children.style.display = children.style.display === 'none' ? 'block' : 'none';
  }
}

function onPtNodeCheck(cb) {
  // 勾选/取消父节点时，联动所有子节点
  const parentDiv = cb.closest('.tree-node');
  const childDiv = parentDiv ? parentDiv.nextElementSibling : null;
  if (childDiv && childDiv.classList.contains('pt-children')) {
    // 勾选时展开子节点
    if (cb.checked) childDiv.style.display = 'block';
    // 联动子节点复选框
    childDiv.querySelectorAll('.pt-tree-cb').forEach(cc => { cc.checked = cb.checked; });
  }
  onPtTreeChange();
}

function onPtTreeChange() {
  document.querySelector('input[name="ptBodyMode"][value="custom"]').checked = true;
}

function onPtBodyModeChange() {
  const mode = document.querySelector('input[name="ptBodyMode"]:checked');
  document.getElementById('ptCustomFields').style.display = mode && mode.value === 'custom' ? 'block' : 'none';
}

async function savePushTarget() {
  const entityId = document.getElementById('ptEntityId').value.trim();
  if (!entityId) { showToast('请输入实体ID', false); return; }

  const name = document.getElementById('ptName').value.trim();
  const intervalMin = parseInt(document.getElementById('ptInterval').value) || 0;

  const bodyMode = document.querySelector('input[name="ptBodyMode"]:checked').value;
  let fieldMapping = {};
  if (bodyMode === 'custom') {
    const checks = document.querySelectorAll('#ptAttrTreeContent .pt-tree-cb:checked');
    checks.forEach(cb => {
      const src = cb.getAttribute('data-path') || '';
      if (!src) return;
      // 判断是否为父节点（有子节点的 dict/list）
      const parentDiv = cb.closest('.tree-node');
      const childDiv = parentDiv ? parentDiv.nextElementSibling : null;
      const isNode = childDiv && childDiv.classList.contains('pt-children');
      if (isNode) {
        // 父节点：标记为 __node__，返回整棵子树
        fieldMapping[src] = '__node__';
      } else {
        // 叶节点：返回单个值
        fieldMapping[src] = src.replace(/\./g, '_');
      }
    });
  }

  // 控制配置
  const controlEnabled = document.getElementById('ptControlEnabled').checked;
  const allowedActions = [];
  const cbs = document.querySelectorAll('#ptActionList .pt-act-cb');
  const checkedCbs = document.querySelectorAll('#ptActionList .pt-act-cb:checked');
  const allSelected = cbs.length > 0 && cbs.length === checkedCbs.length;
  if (allSelected) {
    allowedActions.push('*');
  } else {
    checkedCbs.forEach(cb => allowedActions.push(cb.dataset.action));
  }
  const paramConstraints = collectPtConstraints();
  const rateRaw = parseInt(document.getElementById('ptRateLimit').value);
  const payload = {
    entity_id: entityId, name,
    body_mode: bodyMode, field_mapping: fieldMapping,
    interval_min: intervalMin,
    control_enabled: controlEnabled,
    allowed_actions: allowedActions,
    param_constraints: paramConstraints,
    rate_limit_per_min: isNaN(rateRaw) ? 60 : rateRaw,
    allow_raw_service: document.getElementById('ptAllowRaw').checked,
  };
  if (ptEditingId) payload.id = ptEditingId;

  try {
    const resp = await fetch(PUSH_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const json = await resp.json();
    if (json.success) {
      showToast(json.message + (ptEditingId ? ' · 已更新' : ' · 读/写地址已生成'), true);
      ptResetForm();
      loadPushTargets();
      loadPushControlLogs();
      hdsCloseModalFor('pushCreateSection');
    } else {
      showToast('失败: ' + json.error, false);
    }
  } catch(e) { showToast('请求失败', false); }
}

function copyPushUrl(url) {
  const fallback = function () {
    const ta = document.createElement('textarea');
    ta.value = String(url || '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); showToast('地址已复制（替换 <你的key> 后使用）', true); }
    catch (e) { showToast('复制失败', false); }
    finally { document.body.removeChild(ta); }
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(String(url || '')).then(
      () => showToast('地址已复制（替换 <你的key> 后使用）', true), fallback);
    return;
  }
  fallback();
}

async function delPushTarget(id) {
  const t = pushTargetsCache.find(function(x) { return x.id === id; });
  const label = t ? (t.entity_id + ' #' + id) : ('#' + id);
  if (!await HdsDialog.confirm('确定删除数据访问 "' + label + '"？\n对应的读地址与控制地址将同时失效。')) return;
  try {
    const resp = await fetch(PUSH_API + '?id=' + id, { method: 'DELETE' });
    const json = await resp.json();
    showToast(json.success ? json.message : ('失败: ' + json.error), json.success);
    if (json.success) {
      if (ptEditingId === id) ptResetForm();
      loadPushTargets();
      loadPushControlLogs();
    }
  } catch(e) { showToast('请求失败', false); }
}

// ── 控制测试（悬浮窗，仿 vd-light-float）────────────────────
let _pushTestEvt = null;

function _pushTestPosition(evt) {
  const box = document.getElementById('pushTestSection');
  if (!box || box.style.display === 'none') return;
  const w = box.offsetWidth || Math.min(560, window.innerWidth * 0.94);
  const h = box.offsetHeight || 280;
  let x = 8, y = 8;
  if (evt && evt.clientX != null) {
    x = Math.min(Math.max(8, evt.clientX + 8), Math.max(8, window.innerWidth - w - 8));
    y = Math.min(Math.max(8, evt.clientY + 8), Math.max(8, window.innerHeight - h - 8));
  }
  box.style.left = x + 'px';
  box.style.top = y + 'px';
}

function _pushTestBindOutside() {
  if (window._pushTestOutsideBound) return;
  window._pushTestOutsideBound = true;
  document.addEventListener('mousedown', function(e) {
    var box = document.getElementById('pushTestSection');
    if (!box || box.style.display === 'none') return;
    if (box.contains(e.target)) return;
    var t = e.target;
    if (t && t.closest && t.closest('[onclick*="openPushTest"]')) return;
    closePushTest();
  });
}

async function openPushTest(id, evt) {
  const t = pushTargetsCache.find(function(x) { return x.id === id; });
  if (!t) { showToast('未找到该配置，请先刷新列表', false); return; }
  ptTestTarget = t;
  ptTestCaps = null;
  ptTestActions = [];
  _pushTestEvt = evt || null;
  _pushTestBindOutside();
  const box = document.getElementById('pushTestSection');
  box.style.display = 'block';
  _pushTestPosition(_pushTestEvt);
  document.getElementById('pushTestTarget').textContent = t.entity_id + ' （#' + id + '）';
  document.getElementById('pushTestBody').innerHTML = '<div class="hint">正在加载可用动作…</div>';
  _pushTestPosition(_pushTestEvt);
  try {
    const resp = await fetch(PUSH_CAP_API + '?entity_id=' + encodeURIComponent(t.entity_id));
    const json = await resp.json();
    if (!json.success) {
      document.getElementById('pushTestBody').innerHTML = '<div class="hint">加载失败: ' + escHtml(json.error) + '</div>';
      _pushTestPosition(_pushTestEvt);
      return;
    }
    ptTestCaps = json.data;
    renderPushTest();
  } catch(e) {
    document.getElementById('pushTestBody').innerHTML = '<div class="hint">加载失败: ' + escHtml(String(e)) + '</div>';
    _pushTestPosition(_pushTestEvt);
  }
}

function closePushTest() {
  ptTestTarget = null;
  ptTestCaps = null;
  ptTestActions = [];
  _pushTestEvt = null;
  document.getElementById('pushTestSection').style.display = 'none';
  document.getElementById('pushTestBody').innerHTML = '';
}

function renderPushTest() {
  const t = ptTestTarget;
  const caps = ptTestCaps;
  const allowed = (t && Array.isArray(t.allowed_actions)) ? t.allowed_actions : [];
  const isAll = allowed.indexOf('*') >= 0;
  const acts = ((caps && caps.actions) || []).filter(function(a) {
    return isAll || allowed.indexOf(a.action) >= 0;
  });
  if (!acts.length) {
    document.getElementById('pushTestBody').innerHTML =
      '<div class="hint">该控制地址未授权任何动作（或实体当前无可用动作）。</div>';
    _pushTestPosition(_pushTestEvt);
    return;
  }
  ptTestActions = acts;
  let html = '<div class="push-test-field"><label>动作</label>';
  html += '<select id="pushTestAction" onchange="renderPushTestParams()">';
  acts.forEach(function(a) {
    html += '<option value="' + escAttr(a.action) + '">' + escHtml((a.label || a.action) + ' · ' + a.action) + '</option>';
  });
  html += '</select></div>';
  html += '<div id="pushTestParams" class="push-test-params"></div>';
  html += '<div class="push-test-foot">';
  html += '<label class="push-check"><input type="checkbox" id="pushTestWait">等待状态刷新</label>';
  html += '<button class="btn-green" onclick="sendPushTest()">发送</button>';
  html += '</div>';
  html += '<div id="pushTestResult" class="push-test-result hint"></div>';
  document.getElementById('pushTestBody').innerHTML = html;
  renderPushTestParams();
  _pushTestPosition(_pushTestEvt);
}

function renderPushTestParams() {
  const action = document.getElementById('pushTestAction').value;
  const def = ptTestActions.find(function(a) { return a.action === action; });
  const box = document.getElementById('pushTestParams');
  const params = (def && def.params) || {};
  const keys = Object.keys(params);
  if (!keys.length) { box.innerHTML = '<div class="push-test-noparam">该动作无需参数</div>'; return; }
  const constraints = (ptTestTarget && ptTestTarget.param_constraints) || {};
  const actRules = constraints[action] || {};
  let html = '';
  keys.forEach(function(pk) {
    const spec = params[pk] || {};
    const rule = actRules[pk] || {};
    let note = '';
    if (rule.lock === 'value') note = '已锁定为固定值 ' + JSON.stringify(rule.value) + '（传参会被忽略）';
    else if (rule.lock === 'range') note = '已限幅 ' + (rule.min === undefined ? '' : rule.min) + ' ~ ' + (rule.max === undefined ? '' : rule.max);
    else if (spec.required) note = '必填';
    const desc = note || ptParamDesc(spec);
    html += '<div class="push-test-param">';
    html += '<span class="pt-name" title="' + escAttr(spec.label || pk) + '">' + escHtml(spec.label || pk) + '</span>';
    html += ptValueInputHtml('pt-test-val', spec, '', pk);
    if (desc) html += '<span class="hint pt-note">' + escHtml(desc) + '</span>';
    html += '</div>';
  });
  box.innerHTML = html;
}

async function sendPushTest() {
  const t = ptTestTarget;
  const resBox = document.getElementById('pushTestResult');
  const action = document.getElementById('pushTestAction').value;
  const params = {};
  document.querySelectorAll('#pushTestParams .pt-test-val').forEach(function(el) {
    const pk = el.dataset.param;
    const v = el.value;
    if (pk && v !== '') params[pk] = v;
  });
  resBox.textContent = '发送中…';
  try {
    const resp = await fetch(PUSH_CONTROL_API + encodeURIComponent(t.control_token), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        action: action,
        params: params,
        wait_state: document.getElementById('pushTestWait').checked,
      }),
    });
    const json = await resp.json();
    if (json.success) {
      resBox.innerHTML = '<span style="color:var(--green)">✔ 下发成功</span> · service=' + escHtml(json.service) +
        ' · params=' + escHtml(JSON.stringify(json.applied_params || {})) +
        ' · 当前状态=' + escHtml(String(json.state)) +
        (json.waited ? '（已观察到状态刷新）' : '') +
        (json.rate_limit_remaining !== undefined ? ' · 剩余配额=' + json.rate_limit_remaining : '');
    } else {
      resBox.innerHTML = '<span style="color:#e56">✘ 失败 [' + escHtml(String(json.code || '')) + '] ' + escHtml(json.error) + '</span>';
    }
    loadPushControlLogs();
  } catch(e) {
    resBox.textContent = '请求失败: ' + e;
  }
}

// ── 控制审计日志 ────────────────────────────────────────────
async function loadPushControlLogs() {
  const wrap = document.getElementById('pushControlLogsWrap');
  wrap.style.display = 'block';
  try {
    const resp = await fetch(PUSH_LOGS_API + '?limit=50');
    const json = await resp.json();
    if (!json.success) {
      wrap.innerHTML = '<div class="empty">控制日志加载失败: ' + escHtml(json.error) + '</div>';
      return;
    }
    const rows = json.data || [];
    let html = '<div class="section"><h3>📜 控制日志'
      + '<button class="btn-del" style="float:right;padding:3px 10px;margin-left:6px" onclick="clearPushControlLogs()">清空</button>'
      + '<button class="btn-accent" style="float:right;padding:3px 10px" onclick="loadPushControlLogs()">刷新</button>'
      + '<span class="hint" style="margin-left:8px">最近 ' + rows.length + ' 条 · 保留 30 天</span></h3>';
    if (!rows.length) {
      wrap.innerHTML = html + '<div class="empty" style="padding:8px">暂无控制记录</div></div>';
      return;
    }
    html += '<div class="table-wrap"><table><thead><tr><th>时间</th><th>实体</th><th>动作</th><th>服务</th><th>参数</th><th>结果</th><th>来源IP</th></tr></thead><tbody>';
    rows.forEach(function(r) {
      const ok = r.success
        ? '<span class="badge" style="color:var(--green)">成功</span>'
        : '<span class="badge" style="color:#e56">失败</span>';
      const err = r.error ? '<div class="hint" style="margin:0;color:#e56">' + escHtml(r.error) + '</div>' : '';
      html += '<tr>';
      html += '<td style="font-size:12px;white-space:nowrap">' + fmtTime(r.created_at) + '</td>';
      html += '<td style="font-size:12px">' + escHtml(r.entity_id) + '</td>';
      html += '<td style="font-size:12px">' + escHtml(r.action) + '</td>';
      html += '<td style="font-size:12px">' + escHtml(r.service) + '</td>';
      html += '<td style="font-size:11px;max-width:260px;word-break:break-all">' + escHtml(JSON.stringify(r.params || {})) + '</td>';
      html += '<td>' + ok + err + '</td>';
      html += '<td style="font-size:12px">' + escHtml(r.client_ip || '-') + '</td>';
      html += '</tr>';
    });
    html += '</tbody></table></div></div>';
    wrap.innerHTML = html;
  } catch(e) {
    wrap.innerHTML = '<div class="empty">控制日志请求失败</div>';
  }
}

async function clearPushControlLogs() {
  if (!await HdsDialog.confirm('确定清空全部控制日志？该操作不可撤销。')) return;
  try {
    const resp = await fetch(PUSH_LOGS_API + '?clear=1');
    const json = await resp.json();
    showToast(json.success ? json.message : ('失败: ' + json.error), json.success);
    loadPushControlLogs();
  } catch(e) { showToast('请求失败', false); }
}

// ==============================
//  扫地机器人管理
// ==============================
const VACUUM_TYPES_API = '/api/ha_data_store/vacuum_types';
const VACUUM_CONFIGS_API = '/api/ha_data_store/vacuum_configs';
let vacuumFieldMapping = {};
let vacuumEntityAttrs = null;

async function loadVacuumData() {
  await loadVacuumConfigs();
}

// 添加扫地机器人采集：以弹窗打开（与传感器类一致）
function toggleVacuumCreate(force) {
  toggleCreateSection('vacuumCreateSection', 'vacuumCreateToggle',
    '➕ 添加扫地机器人采集', '✕ 收起添加', 'vtTriggerEntity', force);
}

async function loadVacuumConfigs() {
  const listDiv = document.getElementById('vacuumConfigList');
  try {
    const resp = await fetch(VACUUM_CONFIGS_API);
    const json = await resp.json();
    if (!json.success) { listDiv.innerHTML = '<div class="empty">加载失败</div>'; return; }
    const configs = json.data || [];
    setSubTabBadge('vacuum', configs.length);
    if (configs.length === 0) {
      listDiv.innerHTML = '<div class="empty" style="padding:8px">暂无已配置的机器人</div>';
      return;
    }
    const eids = configs.map(c => c.trigger_entity_id);
    const stateMap = await fetchBatchStates(eids);
    let html = '<div class="table-wrap"><table><thead><tr><th>机器人</th><th>类型</th><th>触发实体</th><th>坐标路径</th><th>工作状态</th><th>实体状态</th><th>上次更新</th><th>操作</th></tr></thead><tbody>';
    configs.forEach(c => {
      const s = stateMap[c.trigger_entity_id] || {};
      html += '<tr>';
      html += '<td><strong>' + escHtml(c.vacuum_id) + '</strong></td>';
      html += '<td>' + escHtml(c.type_name) + '</td>';
      html += '<td>' + escHtml(c.trigger_entity_id) + '</td>';
      html += '<td>' + escHtml(c.position_path || 'vacuum_position') + '</td>';
      html += '<td>' + escHtml(c.working_states || 'cleaning') + '</td>';
      html += '<td>' + statusBadge(s.status, s.state) + '</td>';
      html += '<td style="font-size:12px;color:var(--text2)">' + fmtTime(c.updated_at) + '</td>';
      html += '<td><button class="btn-del" onclick="delVacuumConfig(\'' + escJsAttr(c.vacuum_id) + '\')">删除</button></td>';
      html += '</tr>';
    });
    html += '</tbody></table></div>';
    listDiv.innerHTML = html;
  } catch(e) { listDiv.innerHTML = '<div class="empty">请求失败</div>'; }
}

async function delVacuumConfig(vacuumId) {
  if (!await HdsDialog.confirm('确定删除机器人实例 "' + vacuumId + '"？（历史数据保留）')) return;
  try {
    const resp = await fetch(VACUUM_CONFIGS_API + '?vacuum_id=' + encodeURIComponent(vacuumId), { method: 'DELETE' });
    const json = await resp.json();
    showToast(json.success ? json.message : ('失败: ' + json.error), json.success);
    if (json.success) loadVacuumData();
  } catch(e) { showToast('请求失败', false); }
}

// ---------- Step 1: 加载触发实体 ----------
async function loadVacuumEntityState() {
  const entityId = document.getElementById('vtTriggerEntity').value.trim();
  if (!entityId) { showToast('请输入触发实体 ID', false); return; }

  document.getElementById('vtEntityMeta').textContent = '加载中...';
  document.getElementById('vtTreeStep').style.display = 'none';
  document.getElementById('vtStateStep').style.display = 'none';
  document.getElementById('vtFieldsStep').style.display = 'none';
  document.getElementById('vtSaveStep').style.display = 'none';
  vacuumEntityAttrs = null;
  vacuumFieldMapping = {};
  renderVacuumFieldTable();

  try {
    const resp = await fetch('/api/ha_data_store/entity_state?entity_id=' + encodeURIComponent(entityId));
    const json = await resp.json();
    if (!json.success) {
      document.getElementById('vtEntityMeta').textContent = '错误: ' + json.error;
      return;
    }
    vacuumEntityAttrs = json.data;
    const d = vacuumEntityAttrs;
    document.getElementById('vtEntityMeta').innerHTML =
      '<b>状态:</b> ' + escHtml(String(d.state)) +
      ' | <b>最后更新:</b> ' + escHtml(d.last_updated || '-');

    // 渲染属性树
    renderVacuumAttrTree(d.attribute_tree || []);
    document.getElementById('vtTreeStep').style.display = 'block';
    document.getElementById('vtStateStep').style.display = 'block';
    document.getElementById('vtFieldsStep').style.display = 'block';
    document.getElementById('vtSaveStep').style.display = 'block';

    // 自动选中 vacuum_position
    const tree = d.attribute_tree || [];
    const vpNode = tree.find(n => n.path === 'vacuum_position' && n.type === 'dict');
    if (vpNode) {
      document.getElementById('vtPositionPath').value = 'vacuum_position';
    }
    // 自动填类型名
    const parts = entityId.replace(/^vacuum\./, '').replace(/[^a-zA-Z0-9_]/g, '_');
    const typeInput = document.getElementById('vtTypeName');
    if (!typeInput.value) typeInput.value = parts;
    const vidInput = document.getElementById('vtVacuumId');
    if (!vidInput.value) vidInput.value = parts;
  } catch(e) {
    document.getElementById('vtEntityMeta').textContent = '请求失败: ' + e;
  }
}

function renderVacuumAttrTree(tree) {
  const container = document.getElementById('vtTreeContent');
  let html = '';
  tree.forEach(node => {
    const path = escHtml(node.path);
    const isVp = path === 'vacuum_position';
    if (node.type === 'dict') {
      html += '<div class="tree-node' + (isVp ? ' array-node' : '') + '" onclick="selectVacuumPath(\'' + escJsAttr(node.path) + '\')" style="' + (isVp ? 'background:rgba(233,69,96,.15)' : '') + '">';
      html += (isVp ? ' <span style="font-size:14px">📍</span> ' : '') + '<b>' + path + '</b>: {' + escHtml((node.keys || []).join(', ')) + '}';
      html += isVp ? ' ← 坐标节点' : '';
      html += '</div>';
    } else if (node.type === 'list') {
      html += '<div class="tree-node array-node" onclick="selectVacuumPath(\'' + escJsAttr(node.path) + '\')">';
      html += '📋 <b>' + path + '</b>: [...]</div>';
    } else {
      const v = node.value === null ? '<span style="color:#666">null</span>' : escHtml(String(node.value !== undefined ? node.value : ''));
      html += '<div class="tree-node">' + path + ': <span style="color:#7ec699">' + v + '</span> <span style="color:#666">(' + escHtml(node.type) + ')</span></div>';
    }
  });
  container.innerHTML = html || '<div class="empty">无属性</div>';
}

function selectVacuumPath(path) {
  document.getElementById('vtPositionPath').value = path;
}

// ---------- Step 4: 额外数据源 ----------
function addVacuumField() {
  const srcEntity = document.getElementById('vtSrcEntity').value.trim();
  const srcPath = document.getElementById('vtSrcPath').value.trim();
  const colName = document.getElementById('vtColName').value.trim();
  const colType = document.getElementById('vtColType').value;
  if (!srcEntity || !colName) { showToast('来源实体和目标列名不能为空', false); return; }
  if (!/^[a-zA-Z_][a-zA-Z0-9_]*$/.test(colName)) { showToast('列名只能包含英文、数字和下划线', false); return; }
  vacuumFieldMapping[colName] = { source_entity: srcEntity, source_path: srcPath || 'state', col_type: colType };
  renderVacuumFieldTable();
  document.getElementById('vtSrcEntity').value = '';
  document.getElementById('vtSrcPath').value = 'state';
  document.getElementById('vtColName').value = '';
}

function renderVacuumFieldTable() {
  const tbody = document.getElementById('vtFieldMappingBody');
  let html = '';
  for (const [col, info] of Object.entries(vacuumFieldMapping)) {
    html += '<tr>';
    html += '<td>' + escHtml(info.source_entity) + '</td>';
    html += '<td><code>' + escHtml(info.source_path) + '</code></td>';
    html += '<td><strong>' + escHtml(col) + '</strong></td>';
    html += '<td>' + escHtml(info.col_type) + '</td>';
    html += '<td><button class="btn-del" onclick="removeVacuumField(\'' + escJsAttr(col) + '\')">✕</button></td>';
    html += '</tr>';
  }
  tbody.innerHTML = html || '<tr><td colspan="5" style="color:var(--text2)">暂无额外数据源（可选）</td></tr>';
}

function removeVacuumField(colName) {
  delete vacuumFieldMapping[colName];
  renderVacuumFieldTable();
}

// ---------- Step 5: 保存（类型 + 实例一次性完成） ----------
async function saveVacuumConfig() {
  const typeName = document.getElementById('vtTypeName').value.trim();
  const vacuumId = document.getElementById('vtVacuumId').value.trim();
  const triggerEntity = document.getElementById('vtTriggerEntity').value.trim();
  const positionPath = document.getElementById('vtPositionPath').value.trim() || 'vacuum_position';
  const workingStates = document.getElementById('vtWorkingStates').value.trim() || 'cleaning,paused';

  if (!triggerEntity) { showToast('请先加载触发实体', false); return; }
  if (!typeName) { showToast('请输入类型名', false); return; }
  if (!vacuumId) { showToast('请输入机器人名称', false); return; }
  if (!/^[a-zA-Z_][a-zA-Z0-9_]*$/.test(typeName)) { showToast('类型名只能包含英文、数字和下划线', false); return; }

  // 先保存类型定义
  try {
    const typeResp = await fetch(VACUUM_TYPES_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ type_name: typeName, position_path: positionPath, working_states: workingStates, field_mapping: vacuumFieldMapping }),
    });
    const typeJson = await typeResp.json();
    if (!typeJson.success) { showToast('保存类型失败: ' + typeJson.error, false); return; }
  } catch(e) { showToast('保存类型失败', false); return; }

  // 再保存实例配置
  try {
    const cfgResp = await fetch(VACUUM_CONFIGS_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ type_name: typeName, vacuum_id: vacuumId, trigger_entity_id: triggerEntity }),
    });
    const cfgJson = await cfgResp.json();
    if (cfgJson.success) {
      showToast('机器人 ' + vacuumId + ' 配置已保存 ✨', true);
      vacuumFieldMapping = {};
      renderVacuumFieldTable();
      document.getElementById('vtTriggerEntity').value = '';
      document.getElementById('vtEntityMeta').textContent = '';
      document.getElementById('vtTreeStep').style.display = 'none';
      document.getElementById('vtStateStep').style.display = 'none';
      document.getElementById('vtFieldsStep').style.display = 'none';
      document.getElementById('vtSaveStep').style.display = 'none';
      document.getElementById('vtTypeName').value = '';
      document.getElementById('vtVacuumId').value = '';
      if (typeof hdsCloseModalFor === 'function') hdsCloseModalFor('vacuumCreateSection');
      loadVacuumData();
    } else {
      showToast('保存实例失败: ' + cfgJson.error, false);
    }
  } catch(e) { showToast('保存实例失败', false); }
}

// ==============================
//  设备桥接管理
// ==============================
const BRIDGE_CONN_API = '/api/ha_data_store/bridge/connections';
const BRIDGE_ENT_API = '/api/ha_data_store/bridge/entities';
const BRIDGE_RELOAD_API = '/api/ha_data_store/bridge/reload';

let _bridgeConnsCache = [];
let _bridgeEntitiesCache = [];

let _bridgeEditId = null;

async function loadBridgeData() {
  const connDiv = document.getElementById('bridgeConnectionList');
  const sel = document.getElementById('bridgeEntityConnId');
  if (connDiv) connDiv.innerHTML = '<div class="hint" style="padding:10px">加载中…</div>';
  if (sel) sel.innerHTML = '<option value="">加载中…</option>';
  try {
    const results = await Promise.all([fetch(BRIDGE_CONN_API), fetch(BRIDGE_ENT_API)]);
    const cJson = await results[0].json();
    const eJson = await results[1].json();
    const conns = (cJson && cJson.success && Array.isArray(cJson.data)) ? cJson.data : [];
    const entities = (eJson && eJson.success && Array.isArray(eJson.data)) ? eJson.data : [];
    _bridgeConnsCache = conns;
    _bridgeEntitiesCache = entities;
    const hintEl = document.getElementById('bridgeConnHint');
    if (hintEl) hintEl.textContent = '共 ' + conns.length + ' 个连接 · ' + entities.length + ' 个桥接实体';
    if (sel) {
      if (!conns.length) {
        sel.innerHTML = '<option value="">请先添加连接…</option>';
      } else {
        sel.innerHTML = '<option value="">选择连接…</option>' + conns.map(function(c) {
          return '<option value="' + c.id + '">[' + c.id + '] ' + escHtml(c.name || c.remote_url) + '</option>';
        }).join('');
      }
    }
    const hint2 = document.getElementById('bridgeEntityConnHint');
    if (hint2) {
      hint2.textContent = conns.length
        ? ('将实体添加到所选连接；当前共 ' + conns.length + ' 个连接')
        : '还没有桥接连接，请先点右上角「➕ 添加连接」创建。';
    }
    renderBridgeConnections(conns, entities);
    renderBridgeEntities(entities, conns);
  } catch(e) {
    if (connDiv) connDiv.innerHTML = '<div class="hint" style="color:var(--accent);padding:10px">加载失败</div>';
  }
}

function renderBridgeConnections(conns, entities) {
  const connDiv = document.getElementById('bridgeConnectionList');
  if (!connDiv) return;
  if (!conns.length) {
    connDiv.innerHTML = '<div class="empty" style="padding:14px">暂无桥接连接，点右上角「➕ 添加连接」创建。</div>';
    return;
  }
  const counts = {};
  (entities || []).forEach(function(e) { counts[e.connection_id] = (counts[e.connection_id] || 0) + 1; });
  let html = '<div class="bridge-list-head"><span class="bridge-list-title">🔗 桥接连接</span><span class="hint">' + conns.length + ' 个</span></div>';
  html += '<div class="table-wrap"><table class="auto-fit bridge-table"><thead><tr>' +
    '<th>连接</th><th>远程地址</th><th>SSL</th><th>状态</th><th>桥接实体</th><th style="width:150px">操作</th>' +
    '</tr></thead><tbody>';
  conns.forEach(function(c) {
    const n = counts[c.id] || 0;
    html += '<tr>' +
      '<td><strong>' + escHtml(c.name || '未命名连接') + '</strong><div class="hint" style="margin:0">#' + c.id + '</div></td>' +
      '<td><code class="bridge-addr" title="' + escAttr(c.remote_url || '') + '">' + escHtml(c.remote_url || '-') + '</code></td>' +
      '<td>' + (c.verify_ssl ? '<span class="bridge-badge ok">已校验</span>' : '<span class="bridge-badge off">不校验</span>') + '</td>' +
      '<td>' + (c.enabled ? '<span class="bridge-badge on">已启用</span>' : '<span class="bridge-badge off">已禁用</span>') + '</td>' +
      '<td><span class="bridge-badge">' + n + ' 个</span></td>' +
      '<td style="white-space:nowrap">' +
        '<button class="btn-accent" style="font-size:11px;padding:2px 7px;margin-right:3px" onclick="editBridgeConnection(' + c.id + ')">编辑</button>' +
        '<button class="btn-accent" style="font-size:11px;padding:2px 7px;margin-right:3px" onclick="toggleBridgeConnectionEnabled(' + c.id + ',' + (c.enabled ? 'false' : 'true') + ')">' + (c.enabled ? '停用' : '启用') + '</button>' +
        '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delBridgeConnection(' + c.id + ')">🗑 删除</button>' +
      '</td>' +
      '</tr>';
  });
  html += '</tbody></table></div>';
  connDiv.innerHTML = html;
}

function renderBridgeEntities(entities, conns) {
  const sel = document.getElementById('bridgeEntityFilterConn');
  if (sel) {
    const cur = sel.value || '';
    sel.innerHTML = '<option value="">全部连接</option>' + (conns || []).map(function(c) {
      return '<option value="' + c.id + '">[' + c.id + '] ' + escHtml(c.name || c.remote_url) + '</option>';
    }).join('');
    sel.value = (conns || []).some(function(c) { return String(c.id) === cur; }) ? cur : '';
  }
  renderBridgeEntityTable();
}

function renderBridgeEntityTable() {
  const wrap = document.getElementById('bridgeEntityTableWrap');
  const cntEl = document.getElementById('bridgeEntityCount');
  if (!wrap) return;
  const entities = _bridgeEntitiesCache || [];
  const conns = _bridgeConnsCache || [];
  const fConn = ((document.getElementById('bridgeEntityFilterConn') || {}).value || '');
  const kw = ((document.getElementById('bridgeEntitySearch') || {}).value || '').trim().toLowerCase();
  const list = entities.filter(function(e) {
    if (fConn && String(e.connection_id) !== String(fConn)) return false;
    if (kw && String(e.entity_id || '').toLowerCase().indexOf(kw) < 0) return false;
    return true;
  });
  if (cntEl) cntEl.textContent = (list.length === entities.length)
    ? (entities.length + ' 个') : (list.length + ' / ' + entities.length + ' 个');
  if (!entities.length) {
    wrap.innerHTML = '<div class="empty" style="padding:14px">暂无桥接实体，点右上角「➕ 添加桥接实体」批量添加。</div>';
    return;
  }
  if (!list.length) {
    wrap.innerHTML = '<div class="empty" style="padding:14px">没有匹配的桥接实体</div>';
    return;
  }
  const cmap = {};
  conns.forEach(function(c) { cmap[c.id] = c; });
  let html = '<div class="table-wrap"><table class="auto-fit bridge-table"><thead><tr>' +
    '<th>实体 ID</th><th>所属连接</th><th>添加时间</th><th style="width:80px">操作</th>' +
    '</tr></thead><tbody>';
  list.forEach(function(e) {
    const c = cmap[e.connection_id];
    const conTxt = c ? ((c.name || c.remote_url) + ' #' + c.id) : ('连接 #' + e.connection_id + '（已删除）');
    html += '<tr>' +
      '<td><code>' + escHtml(e.entity_id) + '</code></td>' +
      '<td><span class="hint" style="margin:0">' + escHtml(conTxt) + '</span></td>' +
      '<td style="font-size:12px;color:var(--text2)">' + escHtml(e.created_at || '-') + '</td>' +
      '<td><button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delBridgeEntity(' + e.id + ')">🗑 删除</button></td>' +
      '</tr>';
  });
  html += '</tbody></table></div>';
  wrap.innerHTML = html;
}

async function loadBridgeEntities() { await loadBridgeData(); }

function resetBridgeConnForm() {
  _bridgeEditId = null;
  ['bridgeConnName', 'bridgeConnUrl', 'bridgeConnToken'].forEach(function(id) {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
  const ssl = document.getElementById('bridgeConnSsl');
  if (ssl) ssl.checked = true;
  const en = document.getElementById('bridgeConnEnabled');
  if (en) en.checked = true;
  const tok = document.getElementById('bridgeConnToken');
  if (tok) tok.placeholder = '在远程 HA「用户资料 → 安全 → 长期访问令牌」中创建';
  const title = document.getElementById('bridgeConnFormTitle');
  if (title) title.textContent = '🌉 添加远程 HA 连接';
  const btn = document.getElementById('bridgeConnSubmitBtn');
  if (btn) btn.textContent = '添加连接';
}

function openBridgeConnCreate() {
  const sec = document.getElementById('bridgeConnCreateSection');
  if (!sec) return;
  if (typeof HdsModal !== 'undefined' && HdsModal.hasNode(sec)) { HdsModal.close(); return; }
  resetBridgeConnForm();
  toggleCreateSection('bridgeConnCreateSection', 'bridgeConnCreateToggle',
    '➕ 添加连接', '✕ 收起添加', 'bridgeConnName', true);
}

function editBridgeConnection(id) {
  const c = _bridgeConnsCache.find(function(x) { return String(x.id) === String(id); });
  if (!c) { showToast('未找到该连接，请刷新后重试', false); return; }
  resetBridgeConnForm();
  _bridgeEditId = c.id;
  const set = function(i, v) { const el = document.getElementById(i); if (el) el.value = v; };
  set('bridgeConnName', c.name || '');
  set('bridgeConnUrl', c.remote_url || '');
  set('bridgeConnToken', '');
  const tok = document.getElementById('bridgeConnToken');
  if (tok) tok.placeholder = '留空则保持原令牌不变（重新填写可替换）';
  const ssl = document.getElementById('bridgeConnSsl');
  if (ssl) ssl.checked = !!c.verify_ssl;
  const en = document.getElementById('bridgeConnEnabled');
  if (en) en.checked = !!c.enabled;
  const title = document.getElementById('bridgeConnFormTitle');
  if (title) title.textContent = '✏️ 编辑远程 HA 连接';
  const btn = document.getElementById('bridgeConnSubmitBtn');
  if (btn) btn.textContent = '保存修改';
  toggleCreateSection('bridgeConnCreateSection', 'bridgeConnCreateToggle',
    '➕ 添加连接', '✕ 收起添加', 'bridgeConnName', true);
}

function cancelBridgeConnForm() {
  resetBridgeConnForm();
  hdsCloseModalFor('bridgeConnCreateSection');
}

function cancelBridgeEntityForm() {
  const ta = document.getElementById('bridgeEntityIds');
  if (ta) ta.value = '';
  const sel = document.getElementById('bridgeEntityConnId');
  if (sel) sel.value = '';
  hdsCloseModalFor('bridgeEntityCreateSection');
}

async function addBridgeConnection() {
  const name = document.getElementById('bridgeConnName').value.trim();
  const remoteUrl = document.getElementById('bridgeConnUrl').value.trim().replace(/\/+$/, '');
  const accessToken = document.getElementById('bridgeConnToken').value.trim();
  const verifySsl = document.getElementById('bridgeConnSsl').checked;
  const enabledEl = document.getElementById('bridgeConnEnabled');
  const enabled = enabledEl ? enabledEl.checked : true;
  const editing = _bridgeEditId !== null && _bridgeEditId !== undefined;

  if (!remoteUrl) { showToast('请输入远程 HA 地址', false); return; }
  if (!editing && !accessToken) { showToast('请输入长期访问令牌', false); return; }

  const payload = { name: name, remote_url: remoteUrl, access_token: accessToken, verify_ssl: verifySsl, enabled: enabled };
  if (editing) payload.id = _bridgeEditId;

  try {
    const resp = await fetch(BRIDGE_CONN_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const json = await resp.json();
    if (json.success) {
      const msg = editing ? '连接已更新 ✓' : '连接已添加 ✓';
      showToast(msg, true);
      resetBridgeConnForm();
      loadBridgeData();
      hdsCloseModalFor('bridgeConnCreateSection');
    } else {
      showToast((editing ? '保存失败: ' : '添加失败: ') + (json.error || '未知错误'), false);
    }
  } catch(e) {
    showToast('请求失败', false);
  }
}

async function toggleBridgeConnectionEnabled(id, enabled) {
  try {
    const resp = await fetch(BRIDGE_CONN_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: id, enabled: !!enabled }),
    });
    const json = await resp.json();
    if (json.success) {
      showToast(enabled ? '连接已启用' : '连接已停用', true);
      loadBridgeData();
    } else {
      showToast('操作失败: ' + (json.error || '未知错误'), false);
    }
  } catch(e) { showToast('请求失败', false); }
}

async function delBridgeConnection(cid) {
  const conn = _bridgeConnsCache.find(function(c) { return String(c.id) === String(cid); });
  const label = conn ? ((conn.name || conn.remote_url) + ' #' + cid) : ('#' + cid);
  const entCount = (_bridgeEntitiesCache || []).filter(function(e) {
    return String(e.connection_id) === String(cid);
  }).length;
  const msg = '确定删除连接「' + label + '」？'
    + (entCount ? ('\n将同时删除其下 ' + entCount + ' 个桥接实体。') : '')
    + '\n删除后不可恢复。';
  if (!await HdsDialog.confirm(msg)) return;
  try {
    const resp = await fetch(BRIDGE_CONN_API + '?id=' + cid, { method: 'DELETE' });
    const json = await resp.json();
    showToast(json.success ? (json.message || '已删除') : ('删除失败: ' + json.error), json.success);
    if (json.success) loadBridgeData();
  } catch(e) { showToast('请求失败', false); }
}

async function addBridgeEntities() {
  const connId = parseInt(document.getElementById('bridgeEntityConnId').value);
  const raw = document.getElementById('bridgeEntityIds').value.trim();

  if (!connId) { showToast('请先选择一个连接', false); return; }
  if (!raw) { showToast('请输入至少一个实体 ID', false); return; }

  const entityIds = raw.split(/[\n,]+/).map(s => s.trim()).filter(s => s.includes('.'));

  if (!entityIds.length) { showToast('未找到有效的实体 ID（需包含 .）', false); return; }

  try {
    const resp = await fetch(BRIDGE_ENT_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ connection_id: connId, entity_ids: entityIds }),
    });
    const json = await resp.json();
    if (json.success) {
      const created = Array.isArray(json.created) ? json.created.length : 0;
      showToast('已添加 ' + json.added + ' 个桥接实体'
        + (created ? '，已立即创建 ' + created + ' 个并同步状态' : '') + ' ✓', true);
      document.getElementById('bridgeEntityIds').value = '';
      loadBridgeData();
      hdsCloseModalFor('bridgeEntityCreateSection');
    } else {
      showToast('添加失败: ' + (json.error || '未知错误'), false);
    }
  } catch(e) {
    showToast('请求失败', false);
  }
}

async function delBridgeEntity(eid) {
  if (!await HdsDialog.confirm('确定删除桥接实体 [' + eid + '] ？')) return;
  try {
    const resp = await fetch(BRIDGE_ENT_API + '?id=' + eid, { method: 'DELETE' });
    const json = await resp.json();
    showToast(json.success ? (json.message || '已删除') : ('删除失败: ' + json.error), json.success);
    if (json.success) loadBridgeData();
  } catch(e) { showToast('请求失败', false); }
}

async function reloadBridge() {
  if (!await HdsDialog.confirm('重新加载桥接将断开并重新建立 WebSocket 连接，确定？')) return;
  try {
    const resp = await fetch(BRIDGE_RELOAD_API, { method: 'POST' });
    const json = await resp.json();
    showToast(json.success ? '桥接已重新加载 ✓' : ('重新加载失败: ' + json.error), json.success);
  } catch(e) {
    showToast('请求失败', false);
  }
}

// ==============================
//  虚拟设备管理
// ==============================
const VD_API = '/api/ha_data_store/virtual_device';
let VD_DEVICES_CACHE = [];
let VD_EDITING_ID = '';
const VD_TYPE_ICON = {
  switch: 'mdi:toggle-switch', light: 'mdi:lightbulb', climate: 'mdi:air-conditioner',
  cover: 'mdi:curtains', fan: 'mdi:fan', lock: 'mdi:lock', sensor: 'mdi:eye',
  binary_sensor: 'mdi:check-circle', number: 'mdi:counter',
  select: 'mdi:playlist-check', vacuum: 'mdi:robot-vacuum',
  media: 'mdi:television', speaker: 'mdi:speaker',
};
function vdIconHtml(iconName, size) {
  if (!iconName) return '<span style="color:var(--text2)">-</span>';
  try {
    if (typeof window !== 'undefined' && window.HdsIconPicker && window.HdsIconPicker.svg) {
      return '<span title="' + escAttr(iconName) + '" style="display:inline-flex;vertical-align:-4px">'
        + window.HdsIconPicker.svg(iconName, size || 18) + '</span>';
    }
  } catch (e) { /* ignore */ }
  return '<code style="font-size:11px">' + escHtml(iconName) + '</code>';
}

// 虚拟设备的实体域：media / speaker 两个类型都映射到 media_player
function vdDomainOf(t) {
  return (t === 'media' || t === 'speaker') ? 'media_player' : String(t || 'switch');
}

function onVdTypeChange() {
  var t = document.getElementById('vdType').value;
  var div = document.getElementById('vdExtraFields');
  // 实体 ID 的「域.」前缀固定显示在输入框左侧，随类型变化；用户只填后半段
  var prefixEl = document.getElementById('vdEntityPrefix');
  if (prefixEl) prefixEl.textContent = vdDomainOf(t) + '.';
  if (t === 'sensor') {
    div.style.display = 'block';
    div.innerHTML = '<div class="form-grid" style="margin-top:8px">' +
      '<div><label>初始值</label><input type="text" id="vdInitVal" style="width:100%"></div>' +
      '<div><label>单位</label><input type="text" id="vdUnit" placeholder="°C、W、%" style="width:100%"></div></div>';
  } else if (t === 'number') {
    div.style.display = 'block';
    div.innerHTML = '<div class="form-grid" style="margin-top:8px">' +
      '<div><label>最小值</label><input type="number" id="vdMin" value="0" style="width:100%"></div>' +
      '<div><label>最大值</label><input type="number" id="vdMax" value="100" style="width:100%"></div>' +
      '<div><label>步长</label><input type="number" id="vdStep" value="1" step="0.1" style="width:100%"></div>' +
      '<div><label>单位</label><input type="text" id="vdUnit" placeholder="%" style="width:100%"></div>' +
      '<div class="full"><label>初始值</label><input type="number" id="vdInitVal" style="width:100%"></div></div>';
  } else if (t === 'select') {
    div.style.display = 'block';
    div.innerHTML = '<div class="form-grid" style="margin-top:8px">' +
      '<div class="full"><label>选项（逗号分隔）</label><input type="text" id="vdOptions" value="选项1,选项2,选项3" style="width:100%"></div></div>';
  } else if (t === 'binary_sensor') {
    div.style.display = 'block';
    div.innerHTML = '<div class="form-grid" style="margin-top:8px">' +
      '<div><label>初始状态</label><select id="vdInitVal" style="width:100%"><option value="">OFF</option><option value="1">ON</option></select></div></div>';
  } else if (t === 'light') {
    // 虚拟灯光：支持模式 + 色温范围 + 初始亮度/色温（创建后也能在「🎛 调光」面板里实时调整）
    div.style.display = 'block';
    div.innerHTML = '<div class="form-grid" style="margin-top:8px">' +
      '<div class="full"><label>支持模式（HA 规定 onoff / brightness 只能单独出现）</label>' +
        '<select id="vdColorModes" style="width:100%">' +
          '<option value="color_temp,hs">色温 + 颜色（推荐，含亮度）</option>' +
          '<option value="color_temp">仅色温（含亮度）</option>' +
          '<option value="hs">仅颜色（含亮度）</option>' +
          '<option value="brightness">仅亮度</option>' +
          '<option value="onoff">仅开关</option>' +
        '</select></div>' +
      '<div><label>最低色温（K）</label><input type="number" id="vdMinKelvin" value="2000" min="1000" max="10000" style="width:100%"></div>' +
      '<div><label>最高色温（K）</label><input type="number" id="vdMaxKelvin" value="6500" min="1001" max="12000" style="width:100%"></div>' +
      '<div><label>初始亮度（1-255）</label><input type="number" id="vdBrightness" value="255" min="1" max="255" style="width:100%"></div>' +
      '<div><label>初始色温（K）</label><input type="number" id="vdKelvin" value="4000" min="1000" max="12000" style="width:100%"></div>' +
      '<div class="full hint">创建后点列表里的「🎛 调光」可实时调 亮度 / 色温 / 颜色</div></div>';
  } else {
    div.style.display = 'none';
  }
}

// 重置创建/编辑表单（回到「创建」状态）
function vdResetForm() {
  VD_EDITING_ID = '';
  var set = function(id, v) { var el = document.getElementById(id); if (el) el.value = v; };
  var ty = document.getElementById('vdType');
  if (ty) { ty.disabled = false; ty.value = 'switch'; }
  var eid = document.getElementById('vdEntityId');
  if (eid) { eid.readOnly = false; }
  set('vdEntityId', '');
  set('vdDeviceName', '');
  set('vdEntityName', '');
  set('vdIcon', '');
  var title = document.getElementById('vdFormTitle'); if (title) title.textContent = '✨ 创建虚拟设备';
  var btn = document.getElementById('vdSubmitBtn'); if (btn) btn.textContent = '✨ 立即创建';
  var hint = document.getElementById('vdHint'); if (hint) hint.textContent = '创建后无需重启 HA，立即可用';
  onVdTypeChange();
  var ic = document.getElementById('vdIcon');
  if (ic && typeof window !== 'undefined' && window.HdsIconPicker && window.HdsIconPicker.syncPreview) {
    try { window.HdsIconPicker.syncPreview(ic); } catch (e) { /* ignore */ }
  }
}

// 创建虚拟设备表单：默认隐藏，点标题栏按钮以弹窗打开/关闭
function toggleVdCreate(force) {
  var sec = document.getElementById('vdCreateSection');
  var willOpen = (force === undefined)
    ? !(typeof HdsModal !== 'undefined' && HdsModal && HdsModal.hasNode(sec))
    : !!force;
  if (willOpen) vdResetForm();
  _sectionModalToggle('vdCreateSection', 'vdCreateToggle',
    '➕ 创建虚拟设备', '✕ 收起创建', 'vdEntityId', force, 760);
}

// 编辑虚拟设备：复用创建弹窗，类型/实体 ID 只读，保存后重建并保留状态
function vdEditDevice(entityId) {
  var dev = (VD_DEVICES_CACHE || []).find(function(x) { return x.entity_id === entityId; });
  if (!dev) { showToast('未找到虚拟设备，请先点「🔄 刷新」', false); return; }
  var cfg = dev.config || {};
  VD_EDITING_ID = entityId;
  onVdTypeChange();
  _sectionModalToggle('vdCreateSection', 'vdCreateToggle',
    '➕ 创建虚拟设备', '✕ 收起创建', 'vdDeviceName', true, 760);
  var ty = document.getElementById('vdType');
  if (ty) { ty.value = dev.device_type; ty.disabled = true; }
  onVdTypeChange();
  var eid = document.getElementById('vdEntityId');
  if (eid) {
    var fullEid = String(cfg.entity_id || entityId || '');
    var suffix = fullEid.indexOf('.') >= 0 ? fullEid.split('.').slice(1).join('.') : fullEid;
    eid.value = suffix;
    eid.readOnly = true;
  }
  var set = function(id, v) { var el = document.getElementById(id); if (el && v !== undefined && v !== null) el.value = v; };
  set('vdDeviceName', dev.device_name || cfg.device_name || '');
  set('vdEntityName', cfg.entity_name || '');
  set('vdIcon', cfg.icon || dev.icon || '');
  if (cfg.init_value !== undefined && cfg.init_value !== null) {
    var iv = document.getElementById('vdInitVal');
    if (iv) iv.value = (dev.device_type === 'binary_sensor') ? (cfg.init_value ? '1' : '') : cfg.init_value;
  }
  set('vdUnit', cfg.unit);
  set('vdMin', cfg.min);
  set('vdMax', cfg.max);
  set('vdStep', cfg.step);
  if (cfg.options !== undefined && cfg.options !== null) {
    var optEl = document.getElementById('vdOptions');
    if (optEl) optEl.value = Array.isArray(cfg.options) ? cfg.options.join(',') : String(cfg.options);
  }
  if (dev.device_type === 'light') {
    var cm = document.getElementById('vdColorModes');
    if (cm && Array.isArray(cfg.supported_color_modes) && cfg.supported_color_modes.length) {
      var cmVal = cfg.supported_color_modes.join(',');
      if (!Array.prototype.some.call(cm.options, function(o) { return o.value === cmVal; })) {
        var o = document.createElement('option'); o.value = cmVal; o.textContent = cmVal; cm.appendChild(o);
      }
      cm.value = cmVal;
    }
    set('vdMinKelvin', cfg.min_color_temp_kelvin);
    set('vdMaxKelvin', cfg.max_color_temp_kelvin);
    set('vdBrightness', cfg.default_brightness);
    set('vdKelvin', cfg.default_color_temp_kelvin);
  }
  var title = document.getElementById('vdFormTitle'); if (title) title.textContent = '✏️ 编辑虚拟设备';
  var btn = document.getElementById('vdSubmitBtn'); if (btn) btn.textContent = '💾 保存修改';
  var hint = document.getElementById('vdHint'); if (hint) hint.textContent = '类型与实体 ID 不可修改；保存后重建实体并保留当前状态';
  var ic = document.getElementById('vdIcon');
  if (ic && typeof window !== 'undefined' && window.HdsIconPicker && window.HdsIconPicker.syncPreview) {
    try { window.HdsIconPicker.syncPreview(ic); } catch (e) { /* ignore */ }
  }
}

async function loadVirtualDevices() {
  var div = document.getElementById('virtualDeviceList');
  try {
    var resp = await fetch(VD_API);
    var json = await resp.json();
    var devices = json.data || [];
    VD_DEVICES_CACHE = devices;
    var hintEl = document.getElementById('vdListHint');
    if (hintEl) hintEl.textContent = '共 ' + devices.length + ' 个';
    if (!devices.length) {
      div.innerHTML = '<div class="empty" style="padding:14px">暂无虚拟设备，在下方创建。</div>';
      return;
    }
    var html = '<div class="table-wrap"><table class="auto-fit"><thead><tr>' +
      '<th style="width:56px">图标</th><th>实体 ID</th><th>类型</th><th>设备名</th><th>状态</th><th>实体数</th><th style="width:220px">操作</th>' +
      '</tr></thead><tbody>';
    devices.forEach(function(d) {
      var a = d.attributes || {};
      var stateTxt = d.state == null ? '-' : escHtml(d.state);
      if (a.brightness != null) stateTxt += ' · 亮度 ' + Math.round(a.brightness / 255 * 100) + '%';
      if (a.color_temp_kelvin != null) stateTxt += ' · ' + escHtml(a.color_temp_kelvin) + 'K';
      if (Array.isArray(a.rgb_color)) {
        stateTxt += ' · <span style="display:inline-block;width:10px;height:10px;border-radius:2px;vertical-align:-1px;border:1px solid var(--border);background:'
          + vdRgbToHex(a.rgb_color) + '"></span>';
      }
      var badge = (d.state === 'on' || d.state === 'unlocked' || d.state === 'home')
        ? 'badge-online' : (d.state === 'off' || d.state === 'locked' || d.state === 'not_home')
          ? 'badge-offline' : '';
      var iconName = d.icon || (d.config && d.config.icon) || VD_TYPE_ICON[d.device_type] || '';
      html += '<tr>' +
        '<td>' + vdIconHtml(iconName, 18) + '</td>' +
        '<td><code>' + escHtml(d.entity_id) + '</code></td>' +
        '<td style="font-size:12px">' + escHtml(d.device_type) + '</td>' +
        '<td>' + escHtml(d.device_name) + '</td>' +
        '<td><span class="badge ' + badge + '" style="font-size:10px;padding:1px 6px">' + stateTxt + '</span></td>' +
        '<td>' + d.entity_count + '</td>' +
        '<td style="white-space:nowrap">' +
          (d.device_type === 'light'
            ? '<button class="btn-accent" style="font-size:11px;padding:2px 7px;margin-right:4px" onclick="vdLightPanel(\'' + escJsAttr(d.entity_id)
              + '\',\'' + escJsAttr(d.device_name || '') + '\',event)">🎛 调光</button>'
            : '') +
          '<button class="btn-accent" style="font-size:11px;padding:2px 7px;margin-right:4px" onclick="vdEditDevice(\'' + escJsAttr(d.entity_id) + '\')">✏️ 编辑</button>' +
          '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delVirtualDevice(\'' + escJsAttr(d.entity_id) + '\')">🗑 删除</button>' +
        '</td>' +
        '</tr>';
    });
    html += '</tbody></table></div>';
    div.innerHTML = html;
  } catch(e) {
    div.innerHTML = '<div class="hint" style="color:var(--accent)">加载失败</div>';
  }
}

async function delVirtualDevice(entityId) {
  if (!await HdsDialog.confirm('确定删除虚拟设备 ' + entityId + ' ？')) return;
  try {
    var resp = await fetch(VD_API + '?entity_id=' + encodeURIComponent(entityId), { method: 'DELETE' });
    var json = await resp.json();
    showToast(json.success ? (json.message || '已删除') : ('删除失败: ' + json.error), json.success);
    if (json.success) loadVirtualDevices();
  } catch(e) { showToast('请求失败', false); }
}

// ---------- 虚拟灯光控制面板（亮度 / 色温 / 颜色） ----------
const VD_STATE_API = VD_API + '/state';
var _vdLightEntity = null;

function vdRgbToHex(rgb) {
  if (!Array.isArray(rgb) || rgb.length < 3) return '#ffd6aa';
  return '#' + rgb.slice(0, 3).map(function (x) {
    var n = Math.max(0, Math.min(255, parseInt(x, 10) || 0));
    return ('0' + n.toString(16)).slice(-2);
  }).join('');
}

function vdHexToRgb(hex) {
  var m = /^#?([0-9a-fA-F]{6})$/.exec(String(hex || ''));
  if (!m) return [255, 214, 170];
  var v = parseInt(m[1], 16);
  return [(v >> 16) & 255, (v >> 8) & 255, v & 255];
}

async function vdLightPanel(entityId, name, evt) {
  var box = document.getElementById('vdLightPanel');
  if (!box) return;
  _vdLightBindOutside();
  _vdLightEntity = entityId;
  var dev = { state: 'off', attributes: {} };
  try {
    var json = await (await fetch(VD_API)).json();
    (json.data || []).forEach(function (d) { if (d.entity_id === entityId) dev = d; });
  } catch (e) { /* 取不到就用默认值 */ }
  var a = dev.attributes || {};
  var bright = a.brightness != null ? parseInt(a.brightness, 10) : 255;
  var minK = parseInt(a.min_color_temp_kelvin, 10) || 2000;
  var maxK = parseInt(a.max_color_temp_kelvin, 10) || 6500;
  var kelvin = parseInt(a.color_temp_kelvin, 10) || 4000;
  var hex = vdRgbToHex(a.rgb_color);
  var isOn = dev.state === 'on';
  // 只有灯真正声明的能力才渲染对应控件（onoff / brightness 只能单独出现）
  var sup = Array.isArray(a.supported_color_modes)
    ? a.supported_color_modes.map(String) : ['color_temp', 'hs'];
  var canBright = sup.indexOf('onoff') < 0;
  var canTemp = sup.indexOf('color_temp') >= 0;
  var canColor = sup.indexOf('hs') >= 0 || sup.indexOf('rgb') >= 0
    || sup.indexOf('rgbw') >= 0 || sup.indexOf('rgbww') >= 0 || sup.indexOf('xy') >= 0;

  var blocks = '';
  if (canBright) {
    blocks += '<div class="vdlight-row"><label>亮度 <b><span id="vdLBrightVal">' + Math.round(bright / 255 * 100) + '%</span></b></label>' +
      '<input type="range" id="vdLBright" min="1" max="255" step="1" value="' + bright +
      '" oninput="document.getElementById(\'vdLBrightVal\').textContent=Math.round(this.value/255*100)+\'%\'"></div>';
  }
  if (canTemp) {
    blocks += '<div class="vdlight-row"><label>色温 <b><span id="vdLKelvinVal">' + kelvin + ' K</span>' +
      ' <span style="font-weight:400">(' + minK + '~' + maxK + 'K)</span></b></label>' +
      '<input type="range" id="vdLKelvin" min="' + minK + '" max="' + maxK + '" step="50" value="' + kelvin +
      '" oninput="document.getElementById(\'vdLKelvinVal\').textContent=this.value+\' K\'"></div>';
  }
  var modeOpts = '';
  if (canColor) modeOpts += '<option value="color">颜色 + 亮度</option>';
  if (canTemp) modeOpts += '<option value="kelvin">色温 + 亮度</option>';
  if (canBright) modeOpts += '<option value="brightness">仅亮度</option>';
  if (!modeOpts) modeOpts = '<option value="none">仅开 / 关</option>';

  var grid = '<div class="vdlight-grid">';
  if (canColor) {
    grid += '<div><label>颜色</label><input type="color" id="vdLColor" value="' + hex
      + '" style="width:100%;height:34px;padding:2px"></div>';
  }
  grid += '<div><label>本次发送</label><select id="vdLMode" style="width:100%">' + modeOpts + '</select></div>'
    + '</div>';

  box.style.display = '';
  box.innerHTML =
    '<div class="vdlight-head">' +
      '<h4>🎛 虚拟灯光控制</h4>' +
      '<span class="vdlight-head-actions">' +
        '<button class="btn-accent" style="font-size:11px;padding:3px 8px" onclick="vdLightToggle()">' + (isOn ? '关闭' : '开启') + '</button> ' +
        '<button class="btn-accent" style="font-size:11px;padding:3px 8px" onclick="document.getElementById(\'vdLightPanel\').style.display=\'none\'">✕ 关闭</button>' +
      '</span>' +
    '</div>' +
    '<div class="vdlight-meta"><code>' + escHtml(entityId) + '</code>'
      + (name ? ' · ' + escHtml(name) : '')
      + '<br>当前 <b>' + escHtml(dev.state == null ? '-' : dev.state) + '</b> · 能力：' + escHtml(sup.join(' / ')) + '</div>'
    + blocks + grid +
    '<div class="vdlight-foot">' +
      '<button class="btn-green" style="font-size:12px;padding:4px 14px" onclick="vdLightApply()">应用</button>' +
      '<span class="hint">颜色与色温互斥，按「本次发送」选一个；走 light.turn_on，状态/属性/自动化都联动。</span>' +
    '</div>';
  // 显示在点击处（仅在传入点击事件时更新坐标，状态刷新时保持原位），并夹在视口内
  if (evt && evt.clientX != null) {
    var w = box.offsetWidth || 440;
    var h = box.offsetHeight || 380;
    var x = Math.min(Math.max(8, evt.clientX + 8), Math.max(8, window.innerWidth - w - 8));
    var y = Math.min(Math.max(8, evt.clientY + 8), Math.max(8, window.innerHeight - h - 8));
    box.style.left = x + 'px';
    box.style.top = y + 'px';
  }
}

// 点击调光窗外部关闭（调光按钮本身除外；只绑定一次）
function _vdLightBindOutside() {
  if (window._vdLightOutsideBound) return;
  window._vdLightOutsideBound = true;
  document.addEventListener('mousedown', function(e) {
    var box = document.getElementById('vdLightPanel');
    if (!box || box.style.display === 'none') return;
    if (box.contains(e.target)) return;
    var t = e.target;
    if (t && t.closest && t.closest('[onclick*="vdLightPanel"]')) return;
    box.style.display = 'none';
  });
}

function vdLightPanelValue(id, fallback) {
  var el = document.getElementById(id);
  if (!el) return fallback;
  var num = parseInt(el.value, 10);
  return isNaN(num) ? fallback : num;
}

async function vdLightToggle() {
  if (!_vdLightEntity) return;
  var entityId = _vdLightEntity;
  await vdPostState({ entity_id: entityId, action: 'toggle' });
  await vdLightPanel(entityId, '');
}

async function vdLightApply() {
  if (!_vdLightEntity) return;
  var entityId = _vdLightEntity;
  var bright = vdLightPanelValue('vdLBright', 255);
  var kelvin = vdLightPanelValue('vdLKelvin', 4000);
  var modeEl = document.getElementById('vdLMode');
  var mode = modeEl ? modeEl.value : 'color';
  var colorEl = document.getElementById('vdLColor');
  var body = { entity_id: entityId, action: 'on', brightness: bright };
  if (mode === 'kelvin') {
    body.color_temp_kelvin = kelvin;
  } else if (mode === 'color') {
    body.rgb_color = vdHexToRgb(colorEl ? colorEl.value : '');
  }
  var json = await vdPostState(body);
  if (json && json.success) {
    await vdLightPanel(entityId, '');
  }
}

async function vdPostState(body) {
  try {
    var resp = await fetch(VD_STATE_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    var json = await resp.json();
    if (json.success) {
      var st = json.data || {};
      showToast('已应用：' + body.entity_id + ' → ' + (st.state || '-'), true);
    } else {
      showToast('应用失败: ' + (json.error || '未知错误'), false);
    }
    return json;
  } catch (e) {
    showToast('请求失败', false);
    return null;
  }
}

async function createVirtualDevice() {
  var devType = document.getElementById('vdType').value;
  var prefixEl = document.getElementById('vdEntityPrefix');
  var domain = String((prefixEl ? prefixEl.textContent : vdDomainOf(devType) + '.') || '')
    .trim().replace(/\.$/, '') || vdDomainOf(devType);
  var rawObj = document.getElementById('vdEntityId').value.trim();
  // 容错：粘贴了带前缀的整串（light.xxx）→ 只取后半段
  var objId = rawObj.indexOf('.') >= 0 ? rawObj.split('.').slice(1).join('.') : rawObj;
  var entityId = objId ? (domain + '.' + objId) : '';
  var devName = document.getElementById('vdDeviceName').value.trim();
  var entName = document.getElementById('vdEntityName').value.trim();

  if (!devType || !objId) { showToast('请选择类型并输入实体 ID 后半段', false); return; }
  if (!/^[a-z0-9_]+$/.test(objId)) {
    showToast('实体 ID 后半段只能用小写字母 / 数字 / 下划线', false);
    return;
  }

  var isEdit = !!VD_EDITING_ID;
  var body = isEdit
    ? { action: 'update', device_type: devType, entity_id: VD_EDITING_ID }
    : { device_type: devType, entity_id: entityId };
  if (devName) body.device_name = devName;
  if (entName) body.entity_name = entName;
  body.icon = String((document.getElementById('vdIcon') || {}).value || '').trim();

  if (devType === 'sensor' || devType === 'binary_sensor') {
    var iv = document.getElementById('vdInitVal');
    if (iv) body.init_value = devType === 'binary_sensor' ? (iv.value === '1') : iv.value;
  }
  if (devType === 'sensor') {
    var u = document.getElementById('vdUnit');
    if (u && u.value) body.unit = u.value.trim();
  }
  if (devType === 'number') {
    body.min = document.getElementById('vdMin').value;
    body.max = document.getElementById('vdMax').value;
    body.step = document.getElementById('vdStep').value;
    var u2 = document.getElementById('vdUnit'); if (u2 && u2.value) body.unit = u2.value.trim();
    var iv2 = document.getElementById('vdInitVal'); if (iv2) body.init_value = iv2.value;
  }
  if (devType === 'select') {
    body.options = document.getElementById('vdOptions').value;
  }
  if (devType === 'light') {
    // 调光参数（后端在 VirtualDeviceView 白名单 + _save_to_db 白名单里各存一份）
    var cm = document.getElementById('vdColorModes');
    var mk = document.getElementById('vdMinKelvin');
    var xk = document.getElementById('vdMaxKelvin');
    var bv = document.getElementById('vdBrightness');
    var cv = document.getElementById('vdKelvin');
    if (cm && cm.value) body.supported_color_modes = cm.value.split(',');
    if (mk && mk.value) body.min_color_temp_kelvin = parseInt(mk.value, 10);
    if (xk && xk.value) body.max_color_temp_kelvin = parseInt(xk.value, 10);
    if (bv && bv.value) body.default_brightness = parseInt(bv.value, 10);
    if (cv && cv.value) body.default_color_temp_kelvin = parseInt(cv.value, 10);
  }

  try {
    var resp = await fetch(VD_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    var json = await resp.json();
    if (json.success) {
      var d = json.data || {};
      showToast(isEdit ? ('✅ 已保存修改：' + (d.device_name || '')) : ('✅ 已创建 ' + (d.device_name || '') + '（' + (d.entity_count || 0) + ' 个实体）'), true);
      vdResetForm();
      loadVirtualDevices();
      hdsCloseModalFor('vdCreateSection');
    } else {
      showToast((isEdit ? '保存失败: ' : '创建失败: ') + (json.error || '未知错误'), false);
    }
  } catch(e) {
    showToast('请求失败', false);
  }
}

async function exportVirtualDevices() {
  try {
    var resp = await fetch(VD_API + '/export');
    var json = await resp.json();
    if (!json.success || !json.data) { showToast('导出失败: ' + (json.error || '未知错误'), false); return; }
    var devices = json.data.devices || [];
    if (!devices.length) { showToast('当前没有可导出的虚拟设备', false); return; }
    var blob = new Blob([JSON.stringify(json.data, null, 2)], { type: 'application/json' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    var d = new Date();
    var pad = function(n) { return n < 10 ? '0' + n : '' + n; };
    a.download = 'virtual_devices_' + d.getFullYear() + pad(d.getMonth()+1) + pad(d.getDate()) + '.json';
    document.body.appendChild(a);
    a.click();
    setTimeout(function() { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
    showToast('✅ 已导出 ' + devices.length + ' 个虚拟设备（含状态）', true);
  } catch(e) {
    showToast('导出请求失败', false);
  }
}

async function importVirtualDevices(input) {
  var file = input.files && input.files[0];
  input.value = '';  // 允许重复选择同一文件
  if (!file) return;
  var text;
  try {
    text = await file.text();
  } catch(e) { showToast('读取文件失败', false); return; }

  var payload;
  try {
    payload = JSON.parse(text);
  } catch(e) {
    showToast('文件不是合法 JSON', false);
    return;
  }
  // 兼容直接数组 / {devices:[...]} 两种格式
  var devices = Array.isArray(payload) ? payload : (payload && payload.devices);
  if (!devices || !devices.length) {
    showToast('文件中没有虚拟设备数据（需为 export 导出的 JSON）', false);
    return;
  }
  var overwrite = document.getElementById('vdImportOverwrite').checked;
  if (!await HdsDialog.confirm('确定导入 ' + devices.length + ' 个虚拟设备？\n模式：' + (overwrite ? '覆盖同名设备' : '跳过同名设备') + '\n导入后实体将自动创建/重建并恢复状态。')) return;

  var resultSpan = document.getElementById('vdImportResult');
  if (resultSpan) resultSpan.textContent = '导入中...';
  try {
    var resp = await fetch(VD_API + '/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: overwrite ? 'overwrite' : 'skip', devices: devices }),
    });
    var json = await resp.json();
    if (!json.success) {
      if (resultSpan) resultSpan.textContent = '';
      showToast('导入失败: ' + (json.error || '未知错误'), false);
      return;
    }
    var data = json.data || {};
    var msg = '导入完成：新建 ' + (data.imported || 0) + '，跳过 ' + (data.skipped || 0);
    if (data.failed && data.failed.length) {
      msg += '，失败 ' + data.failed.length + '（详见控制台）';
      console.warn('[virtual] 导入失败明细', data.failed);
    }
    if (resultSpan) resultSpan.textContent = msg;
    showToast('✅ ' + msg, !(data.failed && data.failed.length));
    // 状态回填是异步的，稍后刷新列表
    setTimeout(loadVirtualDevices, 1500);
  } catch(e) {
    if (resultSpan) resultSpan.textContent = '';
    showToast('导入请求失败', false);
  }
}

// ==============================
//  辅助元素管理（方案Y：原生 helper → 本集成自管实体）
// ==============================
const HELPER_API = '/api/ha_data_store/helper';
const HELPER_NET_TYPES = {
  net_switch: 'switch', net_number: 'number', net_select: 'select',
  net_button: 'button', net_text: 'text'
};
const HELPER_NET_ACTION_BODIES = {
  net_switch: { on: '{"state": "on"}', off: '{"state": "off"}' },
  net_number: { default: '{"value": {{ value_json }}}' },
  net_select: { default: '{"value": {{ value_json }}}' },
  net_button: { press: '{"action": "press"}' },
  net_text: { default: '{"value": {{ value_json }}}' }
};
const HELPER_TYPE_LABELS = {
  input_boolean: '开关', binary_sensor: '二元状态', input_number: '数值',
  counter: '计数器', input_select: '下拉', input_button: '按钮', input_text: '文本',
  net_switch: '网络开关', net_number: '网络数值', net_select: '网络下拉',
  net_button: '网络按钮', net_text: '网络文本'
};
const HELPER_TYPE_ICON = {
  input_boolean: 'mdi:toggle-switch', binary_sensor: 'mdi:check-circle',
  input_number: 'mdi:counter', counter: 'mdi:counter',
  input_select: 'mdi:playlist-check', input_button: 'mdi:mouse-left-click',
  input_text: 'mdi:clipboard-text',
  net_switch: 'mdi:toggle-switch', net_number: 'mdi:counter',
  net_select: 'mdi:playlist-check', net_button: 'mdi:mouse-left-click',
  net_text: 'mdi:clipboard-text',
};
let helperEditingId = '';
let helperEditingSourceType = '';
let helperEditingIsNetwork = false;
let helperModalTab = 'local';

// 目标域映射（本地 + 网络）
function helperTargetDomain(t) {
  return Object.assign({
    input_boolean: 'switch', binary_sensor: 'binary_sensor',
    input_number: 'number', counter: 'number',
    input_select: 'select', input_button: 'button',
    input_text: 'text'
  }, HELPER_NET_TYPES)[t] || t;
}

function _updateHelperEntityPrefix(which) {
  var isNet = which === 'network';
  var sel = document.getElementById(isNet ? 'helperNetType' : 'helperNewType');
  var span = document.getElementById(isNet ? 'helperNetEntityPrefix' : 'helperNewEntityPrefix');
  if (sel && span) span.textContent = helperTargetDomain(sel.value) + '.';
}

function copyHelperEntityId(which) {
  var isNet = which === 'network';
  var prefixEl = document.getElementById(isNet ? 'helperNetEntityPrefix' : 'helperNewEntityPrefix');
  var input = document.getElementById(isNet ? 'helperNetEntityId' : 'helperNewEntityId');
  var prefix = prefixEl ? String(prefixEl.textContent || '') : '';
  var suffix = input ? String(input.value || '').trim() : '';
  if (!suffix) {
    showToast('请先填写实体 ID 后段', false);
    if (input) input.focus();
    return;
  }
  var full = suffix.indexOf('.') >= 0 ? suffix : (prefix + suffix);
  var fallback = function () {
    var ta = document.createElement('textarea');
    ta.value = full;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      showToast('已复制实体 ID：' + full, true);
    } catch (e) {
      showToast('复制失败，请手动复制', false);
    } finally {
      document.body.removeChild(ta);
    }
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(full).then(
      function () { showToast('已复制实体 ID：' + full, true); }, fallback);
    return;
  }
  fallback();
}

function onHelperNewTypeChange() {
  var t = document.getElementById('helperNewType').value;
  var div = document.getElementById('helperNewExtraFields');
  _updateHelperEntityPrefix('local');
  var hint = document.getElementById('helperNewHint');
  if (hint) hint.textContent = '创建后无需重启 HA，立即可用';
  if (t === 'input_boolean' || t === 'binary_sensor') {
    div.style.display = 'block';
    div.innerHTML = '<div class="form-grid" style="margin-top:8px">' +
      '<div><label>初始状态</label><select id="helperNewState" style="width:100%"><option value="">OFF</option><option value="on">ON</option></select></div></div>';
  } else if (t === 'input_number' || t === 'counter') {
    div.style.display = 'block';
    div.innerHTML = '<div class="form-grid" style="margin-top:8px">' +
      '<div><label>最小值</label><input type="number" id="helperNewMin" value="0" style="width:100%"></div>' +
      '<div><label>最大值</label><input type="number" id="helperNewMax" value="100" style="width:100%"></div>' +
      '<div><label>步长</label><input type="number" id="helperNewStep" value="1" step="0.1" style="width:100%"></div>' +
      '<div><label>单位</label><input type="text" id="helperNewUnit" placeholder="个/%" style="width:100%"></div>' +
      '<div class="full"><label>初始值</label><input type="number" id="helperNewValue" style="width:100%"></div></div>';
  } else if (t === 'input_select') {
    div.style.display = 'block';
    div.innerHTML = '<div class="form-grid" style="margin-top:8px">' +
      '<div class="full"><label>选项（逗号分隔）</label><input type="text" id="helperNewOptions" value="选项1,选项2,选项3" style="width:100%"></div>' +
      '<div><label>默认选项</label><input type="text" id="helperNewOptionDef" style="width:100%"></div></div>';
  } else if (t === 'input_text') {
    div.style.display = 'block';
    div.innerHTML = '<div class="form-grid" style="margin-top:8px">' +
      '<div class="full"><label>初始文本</label><input type="text" id="helperNewText" style="width:100%"></div></div>';
  } else if (t === 'input_button') {
    div.style.display = 'block';
    div.innerHTML = '<div class="form-grid" style="margin-top:8px">' +
      '<div class="hint">按钮无状态，创建后可在 HA 中触发 press 事件（用于场景/自动化）。</div></div>';
  } else {
    div.style.display = 'none';
  }
}

function _setHelperModalTab(tab) {
  helperModalTab = tab === 'network' ? 'network' : 'local';
  var localPane = document.getElementById('helperTabLocal');
  var netPane = document.getElementById('helperTabNetwork');
  var btnLocal = document.getElementById('helperTabBtnLocal');
  var btnNet = document.getElementById('helperTabBtnNetwork');
  if (localPane) localPane.style.display = helperModalTab === 'local' ? '' : 'none';
  if (netPane) netPane.style.display = helperModalTab === 'network' ? '' : 'none';
  if (btnLocal) btnLocal.classList.toggle('active', helperModalTab === 'local');
  if (btnNet) btnNet.classList.toggle('active', helperModalTab === 'network');
}

function switchHelperModalTab(tab) {
  var editTab = helperEditingIsNetwork ? 'network' : 'local';
  if (helperEditingId && tab !== editTab) {
    showToast('编辑时不能切换辅助元素类型；如需更换类型请删除后重新创建', false);
    return;
  }
  _setHelperModalTab(tab);
}

function _helperSetFormMode(mode) {
  // mode: 'create' | 'edit'
  var isEdit = mode === 'edit';
  var title = document.getElementById('helperFormTitle');
  if (title) title.textContent = isEdit ? '✏ 编辑辅助元素' : '🆕 新建辅助元素';
  var hint = document.getElementById('helperFormHint');
  if (hint) {
    hint.textContent = isEdit
      ? '编辑不会重建实体，当前状态保持不变；网络辅助元素请求头中的 *** 表示保留原值。'
      : '在 HA 中即时创建一个本集成自管的辅助元素实体（RestoreEntity，重启自动恢复），无需通过原生 HA「辅助元素」再导入。';
  }
  var submit = document.getElementById('helperSubmitBtn');
  if (submit) submit.textContent = isEdit ? '💾 保存修改' : '✨ 立即创建';
  var cancel = document.getElementById('helperEditCancelBtn');
  if (cancel) cancel.style.display = isEdit ? '' : 'none';
  var newHint = document.getElementById('helperNewHint');
  if (newHint) newHint.textContent = isEdit ? '保存后立即生效，无需重启 HA' : '创建后无需重启 HA，立即可用';
}

function _netActionDefaults(type) {
  var raw = HELPER_NET_ACTION_BODIES[type] || {};
  var out = {};
  Object.keys(raw).forEach(function (k) {
    out[k] = {
      body: raw[k], send_body: true, content_type: '',
      success: { mode: 'json', node: '', field: '', equals: '' },
      state_path: '', state_source: 'json'
    };
  });
  if (type !== 'net_switch' && type !== 'net_button') out.values = {};
  return out;
}

function _netStateUiOf(entry) {
  entry = entry || {};
  var src = entry.state_source || 'json';
  if (src === 'json' && !String(entry.state_path || '').trim()) return 'none';
  return src;
}

function _netActionCardHtml(title, entry, opts) {
  opts = opts || {};
  entry = entry || {};
  var s = entry.success || {};
  var body = entry.body != null ? entry.body : '';
  var sendBody = entry.send_body !== false;
  var ct = String(entry.content_type || '');
  var ctPresets = ['', 'application/json', 'application/x-www-form-urlencoded', 'text/plain'];
  var ctIsCustom = !!(ct && ctPresets.indexOf(ct) < 0);
  var ctSel = ctIsCustom ? '__custom__' : ct;
  var successMode = s.mode || 'json';
  var successCode = (s.code != null && Number(s.code) > 0) ? String(s.code) : '';
  var successOp = s.op || 'contains';
  var successValue = s.value != null ? String(s.value) : '';
  var eq = s.equals != null ? s.equals : '';
  var stateUi = _netStateUiOf(entry);
  var statePath = entry.state_path || '';
  var testMode = opts.testMode || 'default';
  var testKey = opts.testKey || '';
  function selOption(val, label, cur) {
    return '<option value="' + escAttr(val) + '"' + (val === cur ? ' selected' : '') + '>' + label + '</option>';
  }
  var valueHtml = '';
  if (opts.showValue) {
    valueHtml = '<div class="hds-neta-value-head"><div class="hds-neta-value-field"><label>当值（精确匹配，如选项名 / 数值 / 文本）</label>' +
      '<input type="text" class="neta-value" value="' + escAttr(opts.value != null ? String(opts.value) : '') +
      '" placeholder="输入匹配值"></div></div>';
  } else if (opts.fixedValue != null) {
    valueHtml = '<input type="hidden" class="neta-value" value="' + escAttr(String(opts.fixedValue)) + '">';
  }
  return '<details class="hds-neta-card' + (opts.cls ? ' ' + opts.cls : '') + '"' + (opts.keyAttr || '') + (opts.autoOption ? ' data-auto-option="1"' : '') + ' open>' +
    '<summary class="hds-neta-card-summary">' +
      '<span class="hds-neta-action-name">' + escHtml(title) + '</span>' +
      (opts.badge ? '<span class="hds-neta-badge">' + escHtml(opts.badge) + '</span>' : '') +
    '</summary>' +
    '<div class="hds-neta-card-body">' +
      valueHtml +
      '<div class="hds-neta-proto-row">' +
        '<div class="hds-neta-proto-field"><label>Content-Type（POST 请求体类型）</label>' +
          '<select class="neta-content-type" onchange="onNetActionFieldChange(this)">' +
            selOption('', '自动（默认 JSON；全局请求头优先）', ctSel) +
            selOption('application/json', 'JSON (application/json)', ctSel) +
            selOption('application/x-www-form-urlencoded', '表单 (x-www-form-urlencoded)', ctSel) +
            selOption('text/plain', '纯文本 (text/plain)', ctSel) +
            selOption('__custom__', '自定义 MIME…', ctSel) +
          '</select></div>' +
        '<div class="hds-neta-proto-field neta-ct-custom-field" style="' + (ctIsCustom ? '' : 'display:none') + '">' +
          '<label>自定义 Content-Type</label>' +
          '<input type="text" class="neta-content-type-custom" value="' + escAttr(ctIsCustom ? ct : '') + '" placeholder="application/xml">' +
        '</div>' +
        '<label class="hds-neta-send-body-label"><input type="checkbox" class="neta-send-body"' + (sendBody ? ' checked' : '') + ' onchange="onNetActionFieldChange(this)"> 发送请求体</label>' +
      '</div>' +
      '<div class="hds-neta-part neta-body-wrap" style="' + (sendBody ? '' : 'display:none') + '">' +
        '<div class="hds-neta-part-title">① 请求体（POST 发送内容，支持 HA Jinja2 表达式）</div>' +
        '<textarea class="neta-body" rows="2" placeholder=\'{"value": {{ value_json }}}\'>' + escHtml(body) + '</textarea>' +
        '<div class="hint" style="margin:4px 0 0">可用 <code>{{ value }}</code> / <code>{{ value_json }}</code> / <code>{{ is_on }}</code> / <code>{{ now() }}</code> 与 <code>{% if %}</code> 等 Jinja2 语法；取消勾选「发送请求体」则不发送且不加 Content-Type。</div>' +
      '</div>' +
      '<div class="hds-neta-part">' +
        '<div class="hds-neta-part-title">② 响应成功判定（用返回结果判断本次是否成功）</div>' +
        '<div class="hds-neta-success-mode-row"><div><label>判定方式</label>' +
          '<select class="neta-success-mode" onchange="onNetActionFieldChange(this)">' +
            selOption('json', 'JSON 字段（节点路径 + 字段 + 期望值）', successMode) +
            selOption('http', 'HTTP 状态码（2xx / 指定状态码）', successMode) +
            selOption('text', '响应文本（等于 / 包含 / 正则）', successMode) +
          '</select></div></div>' +
        '<div class="neta-success-json" style="' + (successMode === 'json' ? '' : 'display:none') + '">' +
          '<div class="hds-neta-success-grid">' +
            '<div><label>响应节点路径（可空=根节点）</label>' +
              '<input type="text" class="neta-node" value="' + escAttr(s.node || '') + '" placeholder="如 data"></div>' +
            '<div><label>节点下的字段</label>' +
              '<input type="text" class="neta-field" value="' + escAttr(s.field || '') + '" placeholder="如 code / ok"></div>' +
            '<div><label>字段值等于（文本）</label>' +
              '<input type="text" class="neta-equals" value="' + escAttr(eq) + '" placeholder="如 0 / true / ok"></div>' +
          '</div>' +
          '<div class="hds-neta-success-example">示例：响应 <code>{"data":{"ok":true}}</code> → 节点路径 <code>data</code>、字段 <code>ok</code>、期望值 <code>true</code></div>' +
        '</div>' +
        '<div class="neta-success-http" style="' + (successMode === 'http' ? '' : 'display:none') + '">' +
          '<div class="hds-neta-success-grid hds-neta-success-grid-1">' +
            '<div><label>期望状态码（留空=任意 2xx）</label>' +
              '<input type="number" class="neta-success-code" min="100" max="599" value="' + escAttr(successCode) + '" placeholder="如 204"></div>' +
          '</div>' +
          '<div class="hds-neta-success-example">HTTP 2xx 且（若填写）状态码精确等于期望值才算成功（如 200、204）。</div>' +
        '</div>' +
        '<div class="neta-success-text" style="' + (successMode === 'text' ? '' : 'display:none') + '">' +
          '<div class="hds-neta-success-grid">' +
            '<div><label>文本判定方式</label>' +
              '<select class="neta-success-op">' +
                selOption('equals', '等于（忽略首尾空白）', successOp) +
                selOption('contains', '包含', successOp) +
                selOption('regex', '正则匹配（多行）', successOp) +
              '</select></div>' +
            '<div class="hds-neta-span2"><label>期望文本 / 正则</label>' +
              '<input type="text" class="neta-success-value" value="' + escAttr(successValue) + '" placeholder="如 OK、success、code=0"></div>' +
          '</div>' +
          '<div class="hds-neta-success-example">响应是纯文本（如 <code>OK</code>、<code>1</code>）或返回内容不是 JSON 时使用；正则可含 <code>(...)</code> 捕获组。</div>' +
        '</div>' +
      '</div>' +
      '<div class="hds-neta-part">' +
        '<div class="hds-neta-part-title">③ 操作成功后回写状态（可选）</div>' +
        '<div class="hds-neta-success-grid hds-neta-success-grid-2">' +
          '<div><label>解析方式</label>' +
            '<select class="neta-state-source" onchange="onNetActionFieldChange(this)">' +
              selOption('none', '不启用回写', stateUi) +
              selOption('json', 'JSON 路径', stateUi) +
              selOption('text', '整段响应文本（去首尾空白）', stateUi) +
              selOption('regex', '正则（第一个捕获组）', stateUi) +
            '</select></div>' +
          '<div class="neta-state-path-wrap" style="' + ((stateUi === 'json' || stateUi === 'regex') ? '' : 'display:none') + '">' +
            '<label>JSON 路径 / 正则表达式</label>' +
            '<input type="text" class="neta-state-path" value="' + escAttr(statePath) + '" placeholder="' + (stateUi === 'regex' ? '如 state=(\\w+)' : '如 data.state') + '">' +
          '</div>' +
        '</div>' +
        '<div class="hds-neta-success-example">成功判定通过后按此解析响应并更新实体状态；解析失败保留操作后的状态并记录警告。</div>' +
      '</div>' +
      '<div class="hds-neta-card-foot">' +
        '<button type="button" class="btn-accent hds-neta-test-btn" data-test-mode="' + escAttr(testMode) +
          '" data-test-key="' + escAttr(testKey) + '" onclick="testHelperNetAction(this)">📡 测试此请求</button>' +
        (opts.removable ? '<button type="button" class="btn-del hds-neta-remove-btn" onclick="this.closest(\'.hds-neta-card\').remove()">移除</button>' : '') +
        '<span class="hint neta-test-result"></span>' +
      '</div>' +
    '</div>' +
  '</details>';
}

function _netSyncCardUi(card) {
  if (!card || !card.querySelector) return;
  var ctSel = card.querySelector('.neta-content-type');
  var ctVal = ctSel ? String(ctSel.value || '') : '';
  var customField = card.querySelector('.neta-ct-custom-field');
  if (customField) customField.style.display = ctVal === '__custom__' ? '' : 'none';
  var sendEl = card.querySelector('.neta-send-body');
  var bodyWrap = card.querySelector('.neta-body-wrap');
  if (bodyWrap) bodyWrap.style.display = (!sendEl || sendEl.checked) ? '' : 'none';
  var modeSel = card.querySelector('.neta-success-mode');
  var mode = modeSel ? String(modeSel.value || 'json') : 'json';
  var j = card.querySelector('.neta-success-json'); if (j) j.style.display = mode === 'json' ? '' : 'none';
  var h = card.querySelector('.neta-success-http'); if (h) h.style.display = mode === 'http' ? '' : 'none';
  var t = card.querySelector('.neta-success-text'); if (t) t.style.display = mode === 'text' ? '' : 'none';
  var stSel = card.querySelector('.neta-state-source');
  var stUi = stSel ? String(stSel.value || 'none') : 'none';
  var stWrap = card.querySelector('.neta-state-path-wrap');
  if (stWrap) stWrap.style.display = (stUi === 'json' || stUi === 'regex') ? '' : 'none';
  var stInput = card.querySelector('.neta-state-path');
  if (stInput) stInput.placeholder = stUi === 'regex' ? '如 state=(\\w+)' : '如 data.state';
}

function onNetActionFieldChange(el) {
  var card = el && el.closest ? el.closest('.hds-neta-card') : null;
  if (card) _netSyncCardUi(card);
}

function addHelperNetValueEntry(value, entry) {
  var wrap = document.getElementById('helperNetValueEntries');
  if (!wrap) return;
  var tmp = document.createElement('div');
  tmp.innerHTML = _netActionCardHtml('特定值请求体', entry || {}, {
    showValue: true, removable: true, value: value || '',
    badge: '命中当值时优先使用此请求体', testMode: 'value'
  });
  if (tmp.firstChild) {
    wrap.appendChild(tmp.firstChild);
    _netSyncCardUi(wrap.lastChild);
  }
}

function _parseNetSelectOptions() {
  var raw = String((document.getElementById('helperNetOptions') || {}).value || '');
  return raw.replace(/，/g, ',').split(',').map(function (s) { return s.trim(); })
    .filter(function (s) { return s; });
}

function _renderNetSelectOptionCards(vals) {
  var valuesWrap = document.getElementById('helperNetValueEntries');
  if (!valuesWrap) return;
  vals = vals || {};
  var options = _parseNetSelectOptions();
  var seen = {};
  var html = '';
  options.forEach(function (opt) {
    seen[opt] = true;
    var has = Object.prototype.hasOwnProperty.call(vals, opt);
    html += _netActionCardHtml('选项「' + opt + '」', has ? vals[opt] : {}, {
      fixedValue: opt, autoOption: true,
      badge: has ? '已配置专属请求/响应' : '留空则使用默认请求体',
      testMode: 'value'
    });
  });
  Object.keys(vals).forEach(function (k) {
    if (seen[k]) return;
    html += _netActionCardHtml('选项「' + k + '」（已不在当前选项列表，保留）', vals[k] || {}, {
      fixedValue: k, autoOption: true, badge: '保留已保存配置',
      testMode: 'value', cls: 'is-off'
    });
  });
  valuesWrap.innerHTML = html;
  Array.prototype.forEach.call(valuesWrap.querySelectorAll('.hds-neta-card'), function (c) {
    _netSyncCardUi(c);
  });
}

function syncHelperNetSelectOptions() {
  var type = (document.getElementById('helperNetType') || {}).value;
  if (type !== 'net_select') return;
  var map = {};
  var vwrap = document.getElementById('helperNetValueEntries');
  if (vwrap) {
    Array.prototype.forEach.call(vwrap.querySelectorAll('.hds-neta-card'), function (card) {
      try {
        var ve = _readNetCard(card, '选项配置', {
          valueRequired: true, autoOption: true, strict: false, lenient: true
        });
        if (ve && ve._value) map[ve._value] = _cleanNetEntry(ve);
      } catch (e) { /* 改选项列表时忽略填写不完整的卡片 */ }
    });
  }
  _renderNetSelectOptionCards(map);
}

function renderHelperNetActionCards(type, actions) {
  var wrap = document.getElementById('helperNetActionCards');
  if (!wrap) return;
  actions = actions || _netActionDefaults(type);
  var valuesSection = document.getElementById('helperNetValueSection');
  var valuesWrap = document.getElementById('helperNetValueEntries');
  var titleEl = document.getElementById('helperNetValueTitle');
  var addBtn = document.getElementById('helperNetValueAddBtn');
  var html = '';
  if (type === 'net_switch') {
    var onEntry = actions.on || _netActionDefaults(type).on;
    var offEntry = actions.off || _netActionDefaults(type).off;
    html += _netActionCardHtml('开（ON）', onEntry, {
      keyAttr: ' data-action-key="on"', cls: 'is-on',
      badge: '打开开关时发送并校验', testMode: 'switch', testKey: 'on'
    });
    html += _netActionCardHtml('关（OFF）', offEntry, {
      keyAttr: ' data-action-key="off"', cls: 'is-off',
      badge: '关闭开关时发送并校验', testMode: 'switch', testKey: 'off'
    });
    if (valuesSection) valuesSection.style.display = 'none';
    if (valuesWrap) valuesWrap.innerHTML = '';
  } else if (type === 'net_button') {
    var pressEntry = actions.press || _netActionDefaults(type).press;
    html += _netActionCardHtml('按下（PRESS）', pressEntry, {
      keyAttr: ' data-action-key="press"',
      badge: '点击按钮时发送并校验', testMode: 'button', testKey: 'press'
    });
    if (valuesSection) valuesSection.style.display = 'none';
    if (valuesWrap) valuesWrap.innerHTML = '';
  } else {
    var defaults = _netActionDefaults(type);
    var defEntry = actions.default || defaults.default;
    html += _netActionCardHtml('默认请求体', defEntry, {
      keyAttr: ' data-action-key="default"',
      badge: '未命中特定值时使用', testMode: 'default'
    });
    if (valuesSection) valuesSection.style.display = '';
    if (type === 'net_select') {
      if (titleEl) titleEl.textContent = '每个选项的独立请求体与响应（可选；留空的选项使用默认请求体）';
      if (addBtn) addBtn.style.display = 'none';
      _renderNetSelectOptionCards(actions.values || {});
    } else {
      if (titleEl) titleEl.textContent = '特定值单独请求体（可选，命中当值时优先使用）';
      if (addBtn) addBtn.style.display = '';
      if (valuesWrap) {
        valuesWrap.innerHTML = '';
        var vals = actions.values || {};
        Object.keys(vals).forEach(function (k) { addHelperNetValueEntry(k, vals[k]); });
      }
    }
  }
  wrap.innerHTML = html;
  Array.prototype.forEach.call(wrap.querySelectorAll('.hds-neta-card'), function (c) {
    _netSyncCardUi(c);
  });
}

function _readNetCard(card, label, opts) {
  opts = opts || {};
  var strict = !!opts.strict;
  var body = String((card.querySelector('.neta-body') || {}).value || '').trim();
  var sendEl = card.querySelector('.neta-send-body');
  var sendBody = sendEl ? !!sendEl.checked : true;
  var ctSel = card.querySelector('.neta-content-type');
  var ctRaw = ctSel ? String(ctSel.value || '') : '';
  var contentType = ctRaw;
  if (ctRaw === '__custom__') {
    contentType = String((card.querySelector('.neta-content-type-custom') || {}).value || '').trim();
    if (!contentType && strict) throw new Error(label + '：请填写自定义 Content-Type');
    if (!contentType) contentType = '';
  }
  var mode = String((card.querySelector('.neta-success-mode') || {}).value || 'json');
  var node = String((card.querySelector('.neta-node') || {}).value || '').trim();
  var field = String((card.querySelector('.neta-field') || {}).value || '').trim();
  var equals = String((card.querySelector('.neta-equals') || {}).value || '').trim();
  var codeRaw = String((card.querySelector('.neta-success-code') || {}).value || '').trim();
  var textOp = String((card.querySelector('.neta-success-op') || {}).value || 'contains');
  var textValue = String((card.querySelector('.neta-success-value') || {}).value || '').trim();
  var stateSel = card.querySelector('.neta-state-source');
  var stateUi = stateSel ? String(stateSel.value || 'none') : 'none';
  var statePath = String((card.querySelector('.neta-state-path') || {}).value || '').trim();
  var value = '';
  if (opts.valueRequired) {
    value = String((card.querySelector('.neta-value') || {}).value || '').trim();
    if (!strict && !value) return null;
    if (!value) throw new Error('特定值请求体需填写「当值」');
  }
  var successConfigured = (mode === 'http')
    ? !!codeRaw
    : (mode === 'text' ? !!textValue : (!!node || !!field || !!equals));
  if (opts.autoOption && !body && !successConfigured && stateUi === 'none' && !ctRaw && sendBody) {
    return null;
  }
  if (sendBody && !body && !opts.lenient) {
    throw new Error(label + '请求体不能为空（不发送请取消勾选「发送请求体」）');
  }
  var success = null;
  if (mode === 'json') {
    if (field || equals) {
      if (!field) throw new Error(label + '的成功判定缺少字段');
      if (equals === '') throw new Error(label + '的成功判定缺少期望值');
      success = { node: node, field: field, equals: equals };
    } else if (strict) {
      throw new Error(label + '需填写响应成功判定（JSON 节点 / 字段 / 期望值）');
    }
  } else if (mode === 'http') {
    var code = 0;
    if (codeRaw !== '' && codeRaw !== '0') {
      if (!/^[0-9]+$/.test(codeRaw)) throw new Error(label + '：HTTP 状态码需为整数');
      code = parseInt(codeRaw, 10);
      if (code < 100 || code > 599) throw new Error(label + '：HTTP 状态码需在 100~599 之间');
    }
    success = { mode: 'http', code: code };
  } else if (mode === 'text') {
    if (!textValue) {
      if (strict) throw new Error(label + '：文本成功判定需填写期望文本');
    } else {
      if (textOp === 'regex') {
        try { new RegExp(textValue); } catch (e) { throw new Error(label + '：成功判定正则表达式非法'); }
      }
      success = { mode: 'text', op: textOp, value: textValue };
    }
  }
  if (strict && !success) throw new Error(label + '需填写响应成功判定');
  var stateSource = 'json';
  var statePathOut = '';
  if (stateUi === 'json') {
    stateSource = 'json'; statePathOut = statePath;
  } else if (stateUi === 'text') {
    stateSource = 'text'; statePathOut = '';
  } else if (stateUi === 'regex') {
    if (!statePath) {
      if (strict) throw new Error(label + '：状态回写为正则时请填写正则表达式');
    } else {
      try { new RegExp(statePath); } catch (e) { throw new Error(label + '：状态回写正则表达式非法'); }
    }
    stateSource = 'regex'; statePathOut = statePath;
  }
  return {
    body: body, send_body: sendBody, content_type: contentType,
    success: success, state_path: statePathOut, state_source: stateSource,
    _value: value
  };
}

function _cleanNetEntry(entry) {
  return {
    body: entry.body,
    send_body: entry.send_body,
    content_type: entry.content_type,
    success: entry.success,
    state_path: entry.state_path,
    state_source: entry.state_source
  };
}

function _readHelperNetActionCards(strict) {
  var type = document.getElementById('helperNetType').value;
  var wrap = document.getElementById('helperNetActionCards');
  if (!wrap) throw new Error('未找到请求体配置区域');
  var result = {};
  if (type === 'net_switch') {
    ['on', 'off'].forEach(function (k) {
      var card = wrap.querySelector('.hds-neta-card[data-action-key="' + k + '"]');
      var label = k === 'on' ? '开（on）' : '关（off）';
      if (!card) throw new Error('缺少' + label + '请求体配置');
      result[k] = _cleanNetEntry(_readNetCard(card, label, { strict: !!strict }));
    });
    return result;
  }
  if (type === 'net_button') {
    var pcard = wrap.querySelector('.hds-neta-card[data-action-key="press"]');
    if (!pcard) throw new Error('缺少按下（press）请求体配置');
    result.press = _cleanNetEntry(_readNetCard(pcard, '按下（press）', { strict: !!strict }));
    return result;
  }
  var dcard = wrap.querySelector('.hds-neta-card[data-action-key="default"]');
  if (!dcard) throw new Error('缺少默认请求体配置');
  result.default = _cleanNetEntry(_readNetCard(dcard, '默认请求体', { strict: !!strict }));
  var values = {};
  var vwrap = document.getElementById('helperNetValueEntries');
  if (vwrap) {
    Array.prototype.forEach.call(vwrap.querySelectorAll('.hds-neta-card'), function (card) {
      var autoOption = card.getAttribute('data-auto-option') === '1';
      var label = autoOption ? '选项配置' : '特定值请求体';
      var ve = _readNetCard(card, label, { valueRequired: true, autoOption: autoOption, strict: !!strict });
      if (!ve) return;
      values[ve._value] = _cleanNetEntry(ve);
    });
  }
  result.values = values;
  return result;
}

function onHelperNetTypeChange() {
  var t = document.getElementById('helperNetType').value;
  var div = document.getElementById('helperNetExtraFields');
  _updateHelperEntityPrefix('network');
  if (!div) return;
  if (t === 'net_switch') {
    div.innerHTML = '<div class="form-grid">' +
      '<div><label>初始状态</label><select id="helperNetState" style="width:100%"><option value="">OFF</option><option value="on">ON</option></select></div>' +
      '</div>';
  } else if (t === 'net_number') {
    div.innerHTML = '<div class="form-grid">' +
      '<div><label>最小值</label><input type="number" id="helperNetMin" value="0" style="width:100%"></div>' +
      '<div><label>最大值</label><input type="number" id="helperNetMax" value="100" style="width:100%"></div>' +
      '<div><label>步长</label><input type="number" id="helperNetStep" value="1" step="0.1" style="width:100%"></div>' +
      '<div><label>单位</label><input type="text" id="helperNetUnit" placeholder="个/%" style="width:100%"></div>' +
      '<div class="full"><label>初始值</label><input type="number" id="helperNetValue" style="width:100%"></div>' +
      '</div>';
  } else if (t === 'net_select') {
    div.innerHTML = '<div class="form-grid">' +
      '<div class="full"><label>选项（逗号分隔；下方会为每个选项生成独立请求/响应卡片）</label><input type="text" id="helperNetOptions" value="选项1,选项2,选项3" onchange="syncHelperNetSelectOptions()" style="width:100%"></div>' +
      '<div><label>默认选项</label><input type="text" id="helperNetOptionDef" style="width:100%"></div>' +
      '</div>';
  } else if (t === 'net_text') {
    div.innerHTML = '<div class="form-grid">' +
      '<div class="full"><label>初始文本</label><input type="text" id="helperNetText" style="width:100%"></div>' +
      '</div>';
  } else if (t === 'net_button') {
    div.innerHTML = '<div class="hint">按钮无状态，每次按下都会向动作地址发送 POST 请求。</div>';
  } else {
    div.innerHTML = '';
  }
  renderHelperNetActionCards(t, _netActionDefaults(t));
}

function onHelperNetPollSourceChange() {
  var src = (document.getElementById('helperNetPollSource') || {}).value || 'json';
  var wrap = document.getElementById('helperNetPollPathWrap');
  var inp = document.getElementById('helperNetPollPath');
  var label = document.getElementById('helperNetPollPathLabel');
  if (wrap) wrap.style.display = src === 'text' ? 'none' : '';
  if (label) label.textContent = src === 'regex' ? '状态正则表达式（取第一个捕获组）' : '状态 JSON 路径';
  if (inp) inp.placeholder = src === 'regex' ? '如 >([^<]+)< 或 state=(\\w+)' : 'data.state';
}

function resetHelperModalForCreate() {
  helperEditingId = '';
  helperEditingSourceType = '';
  helperEditingIsNetwork = false;
  _setHelperModalTab('local');
  _helperSetFormMode('create');

  ['helperTabBtnLocal', 'helperTabBtnNetwork'].forEach(function (id) {
    var b = document.getElementById(id); if (b) b.disabled = false;
  });
  var localType = document.getElementById('helperNewType');
  if (localType) { localType.disabled = false; localType.value = 'input_boolean'; }
  var localEid = document.getElementById('helperNewEntityId');
  if (localEid) { localEid.disabled = false; localEid.readOnly = false; localEid.value = ''; }
  ['helperNewName', 'helperNewIcon'].forEach(function (id) {
    var el = document.getElementById(id); if (el) el.value = '';
  });
  onHelperNewTypeChange();

  var netType = document.getElementById('helperNetType');
  if (netType) { netType.disabled = false; netType.value = 'net_switch'; }
  var netEid = document.getElementById('helperNetEntityId');
  if (netEid) { netEid.disabled = false; netEid.readOnly = false; netEid.value = ''; }
  ['helperNetName', 'helperNetIcon', 'helperNetUrl', 'helperNetHeaders',
   'helperNetPollUrl', 'helperNetPollPath'].forEach(function (id) {
    var el = document.getElementById(id); if (el) el.value = '';
  });
  var timeoutEl = document.getElementById('helperNetTimeout'); if (timeoutEl) timeoutEl.value = '10';
  var sslEl = document.getElementById('helperNetVerifySsl'); if (sslEl) sslEl.value = '1';
  var pollChk = document.getElementById('helperNetPollEnabled'); if (pollChk) pollChk.checked = false;
  var pollInt = document.getElementById('helperNetPollInterval'); if (pollInt) pollInt.value = '30';
  var pollTh = document.getElementById('helperNetPollThreshold'); if (pollTh) pollTh.value = '3';
  var pollSrc = document.getElementById('helperNetPollSource'); if (pollSrc) pollSrc.value = 'json';
  onHelperNetPollSourceChange();
  onHelperNetTypeChange();
}

async function createHelper() {
  await submitHelperForm();
}

function _helperLocalSuffixOf(entityId) {
  var s = String(entityId || '');
  var i = s.indexOf('.');
  return i >= 0 ? s.slice(i + 1) : s;
}

function _collectHelperLocalBody(entityId, sourceType) {
  var t = sourceType || document.getElementById('helperNewType').value;
  var body = {
    source_type: t,
    entity_id: entityId,
    device_name: (document.getElementById('helperNewName').value || '').trim(),
    icon: (document.getElementById('helperNewIcon').value || '').trim() || null,
  };
  if (t === 'input_boolean' || t === 'binary_sensor') {
    body.state = document.getElementById('helperNewState') ? document.getElementById('helperNewState').value : '';
  } else if (t === 'input_number' || t === 'counter') {
    body.min = parseFloat(document.getElementById('helperNewMin').value) || 0;
    body.max = parseFloat(document.getElementById('helperNewMax').value) || 100;
    body.step = parseFloat(document.getElementById('helperNewStep').value) || 1;
    body.unit = (document.getElementById('helperNewUnit').value || '').trim() || null;
    var val = parseFloat(document.getElementById('helperNewValue').value);
    if (!isNaN(val)) body.value = val;
  } else if (t === 'input_select') {
    var opts = (document.getElementById('helperNewOptions').value || '')
      .replace(/，/g, ',').split(',').map(function (s) { return s.trim(); }).filter(function (s) { return s; });
    if (!opts.length) throw new Error('请至少填写一个选项');
    body.options = opts;
    var def = (document.getElementById('helperNewOptionDef').value || '').trim();
    if (def && opts.indexOf(def) >= 0) body.current_option = def;
  } else if (t === 'input_text') {
    body.value = document.getElementById('helperNewText') ? document.getElementById('helperNewText').value : '';
  }
  return body;
}

function _collectHelperNetConfig(strict) {
  var url = (document.getElementById('helperNetUrl').value || '').trim();
  if (!url) throw new Error('请填写动作地址 URL');
  var headersRaw = (document.getElementById('helperNetHeaders').value || '').trim();
  var headers = {};
  if (headersRaw) {
    try { headers = JSON.parse(headersRaw); }
    catch (e) { throw new Error('请求头需为合法 JSON 对象'); }
    if (!headers || typeof headers !== 'object' || Array.isArray(headers)) {
      throw new Error('请求头需为 JSON 对象，例如 {"Authorization":"Bearer xxx"}');
    }
  }
  var timeout = parseFloat(document.getElementById('helperNetTimeout').value);
  if (!isFinite(timeout) || timeout <= 0) timeout = 10;
  var pollInterval = parseInt(document.getElementById('helperNetPollInterval').value, 10);
  if (!isFinite(pollInterval) || pollInterval < 10) pollInterval = 30;
  var pollThreshold = parseInt(document.getElementById('helperNetPollThreshold').value, 10);
  if (!isFinite(pollThreshold) || pollThreshold < 1) pollThreshold = 3;
  var actions = _readHelperNetActionCards(strict === true);
  return {
    url: url,
    headers: headers,
    timeout: timeout,
    verify_ssl: (document.getElementById('helperNetVerifySsl').value || '1') === '1',
    actions: actions,
    poll: {
      enabled: !!(document.getElementById('helperNetPollEnabled') || {}).checked,
      url: (document.getElementById('helperNetPollUrl').value || '').trim(),
      interval: pollInterval,
      state_path: (document.getElementById('helperNetPollPath').value || '').trim(),
      state_source: (document.getElementById('helperNetPollSource') || {}).value || 'json',
      fail_threshold: pollThreshold,
    },
  };
}

function _collectHelperNetBody(entityId, sourceType) {
  var t = sourceType || document.getElementById('helperNetType').value;
  var body = {
    source_type: t,
    entity_id: entityId,
    device_name: (document.getElementById('helperNetName').value || '').trim(),
    icon: (document.getElementById('helperNetIcon').value || '').trim() || null,
  };
  if (t === 'net_switch') {
    body.state = document.getElementById('helperNetState') ? document.getElementById('helperNetState').value : '';
  } else if (t === 'net_number') {
    body.min = parseFloat(document.getElementById('helperNetMin').value);
    if (!isFinite(body.min)) body.min = 0;
    body.max = parseFloat(document.getElementById('helperNetMax').value);
    if (!isFinite(body.max)) body.max = 100;
    body.step = parseFloat(document.getElementById('helperNetStep').value);
    if (!isFinite(body.step) || body.step <= 0) body.step = 1;
    body.unit = (document.getElementById('helperNetUnit').value || '').trim() || null;
    var numVal = parseFloat(document.getElementById('helperNetValue').value);
    if (isFinite(numVal)) body.value = numVal;
  } else if (t === 'net_select') {
    var opts = (document.getElementById('helperNetOptions').value || '')
      .replace(/，/g, ',').split(',').map(function (s) { return s.trim(); }).filter(function (s) { return s; });
    if (!opts.length) throw new Error('请至少填写一个选项');
    body.options = opts;
    var def = (document.getElementById('helperNetOptionDef').value || '').trim();
    if (def && opts.indexOf(def) >= 0) body.current_option = def;
    else body.current_option = opts[0];
  } else if (t === 'net_text') {
    body.value = document.getElementById('helperNetText') ? document.getElementById('helperNetText').value : '';
  }
  body.network = _collectHelperNetConfig(true);
  return body;
}

async function _helperSubmitRequest(body, isEdit) {
  var opts = {
    method: isEdit ? 'PUT' : 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  };
  var resp = await fetch(HELPER_API, opts);
  var json = await resp.json();
  if (!json.success) {
    showToast((isEdit ? '保存失败: ' : '创建失败: ') + (json.error || '未知错误'), false);
    return;
  }
  showToast(json.message || (isEdit ? '已更新' : '已创建'), true);
  resetHelperModalForCreate();
  hdsCloseModalFor('helperCreateSection');
  loadHelpers();
}

async function submitHelperForm() {
  var isEdit = !!helperEditingId;
  var isNet = isEdit ? helperEditingIsNetwork : (helperModalTab === 'network');
  try {
    if (isNet) {
      var t = isEdit ? helperEditingSourceType : document.getElementById('helperNetType').value;
      var entityId = isEdit ? helperEditingId : '';
      if (!isEdit) {
        var suffix = (document.getElementById('helperNetEntityId').value || '').trim();
        if (!suffix || suffix.indexOf('.') >= 0) { showToast('请填写纯后段实体 ID（不含点）', false); return; }
        if (!/^[a-z0-9_]+$/.test(suffix)) { showToast('实体 ID 后段只能包含小写字母 / 数字 / 下划线', false); return; }
        entityId = helperTargetDomain(t) + '.' + suffix;
      }
      var body = _collectHelperNetBody(entityId, t);
      await _helperSubmitRequest(body, isEdit);
    } else {
      var lt = isEdit ? helperEditingSourceType : document.getElementById('helperNewType').value;
      var leid = isEdit ? helperEditingId : '';
      if (!isEdit) {
        var lsuffix = (document.getElementById('helperNewEntityId').value || '').trim();
        if (!lsuffix || lsuffix.indexOf('.') >= 0) { showToast('请填写纯后段实体 ID（不含点）', false); return; }
        if (!/^[a-z0-9_]+$/.test(lsuffix)) { showToast('实体 ID 后段只能包含小写字母 / 数字 / 下划线', false); return; }
        leid = helperTargetDomain(lt) + '.' + lsuffix;
      }
      var lbody = _collectHelperLocalBody(leid, lt);
      await _helperSubmitRequest(lbody, isEdit);
    }
  } catch (e) {
    showToast((e && e.message) ? e.message : '请求失败', false);
  }
}

async function testHelperNetAction(btn) {
  var card = btn ? btn.closest('.hds-neta-card') : null;
  var resultEl = card ? card.querySelector('.neta-test-result') : null;
  try {
    var t = document.getElementById('helperNetType').value;
    var suffix = (document.getElementById('helperNetEntityId').value || '').trim();
    var eid = helperEditingId || (helperTargetDomain(t) + '.' + (suffix || 'test'));
    var mode = (btn && btn.dataset && btn.dataset.testMode) || 'default';
    var key = (btn && btn.dataset && btn.dataset.testKey) || '';
    var actionKey = mode === 'switch' ? key : (mode === 'button' ? 'press' : (mode === 'value' ? 'value' : 'default'));
    var actionValue = null;
    if (mode === 'value') {
      actionValue = String((card && card.querySelector('.neta-value') || {}).value || '').trim();
      if (!actionValue) throw new Error('请先填写「当值」再测试');
    }
    var network = _collectHelperNetConfig(false);
    if (actionKey === 'value' && !(network.actions && network.actions.values && network.actions.values[actionValue])) {
      throw new Error('请先填写该选项/特定值的请求体配置再测试');
    }
    var testValue = '';
    if (t === 'net_switch') {
      testValue = key || 'on';
    } else if (t === 'net_number') {
      testValue = (document.getElementById('helperNetValue') || {}).value;
      if (testValue === '' || testValue == null) testValue = 0;
    } else if (t === 'net_select') {
      var opts = (document.getElementById('helperNetOptions') || {}).value || '';
      testValue = (document.getElementById('helperNetOptionDef') || {}).value
        || opts.replace(/，/g, ',').split(',')[0] || '';
    } else if (t === 'net_text') {
      testValue = (document.getElementById('helperNetText') || {}).value || '';
    } else {
      testValue = 'press';
    }
    if (mode === 'value') testValue = actionValue;
    if (resultEl) resultEl.textContent = '发送中…';
    var resp = await fetch(HELPER_API + '/test', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        source_type: t, entity_id: eid, network: network,
        test_value: testValue, action_key: actionKey, action_value: actionValue,
      }),
    });
    var json = await resp.json();
    if (!json.success) {
      if (resultEl) resultEl.textContent = '❌ ' + (json.error || '测试失败');
      return;
    }
    var d = json.data || {};
    var preview = String(d.response || '').replace(/\s+/g, ' ').slice(0, 160);
    if (d.ok) {
      if (resultEl) resultEl.textContent = '✅ HTTP ' + d.status + ' · ' + d.elapsed_ms + 'ms' + (preview ? ' · ' + preview : '');
    } else {
      if (resultEl) resultEl.textContent = '❌ ' + (d.error || '失败') + (d.status ? ' (HTTP ' + d.status + ')' : '') + (preview ? ' · ' + preview : '');
    }
  } catch (e) {
    if (resultEl) resultEl.textContent = '❌ ' + ((e && e.message) ? e.message : '测试请求失败');
  }
}

function editHelper(entityId) {
  var items = window.__helperConfigsCache || [];
  var item = items.find(function (x) { return x.entity_id === entityId; });
  if (!item) { showToast('未找到辅助元素配置，请先刷新列表', false); return; }
  resetHelperModalForCreate();
  helperEditingId = entityId;
  helperEditingSourceType = item.source_type || '';
  helperEditingIsNetwork = !!item.is_network;
  _helperSetFormMode('edit');
  var editTab = helperEditingIsNetwork ? 'network' : 'local';
  _setHelperModalTab(editTab);
  ['helperTabBtnLocal', 'helperTabBtnNetwork'].forEach(function (id) {
    var b = document.getElementById(id); if (b) b.disabled = true;
  });
  var targetFocus = '';
  if (helperEditingIsNetwork) {
    var netType = document.getElementById('helperNetType');
    if (netType) { netType.disabled = true; netType.value = helperEditingSourceType; }
    onHelperNetTypeChange();
    var netEid = document.getElementById('helperNetEntityId');
    if (netEid) { netEid.disabled = true; netEid.value = _helperLocalSuffixOf(entityId); }
    var netName = document.getElementById('helperNetName');
    if (netName) { netName.value = item.device_name || ''; targetFocus = 'helperNetName'; }
    var netIcon = document.getElementById('helperNetIcon');
    if (netIcon) netIcon.value = item.icon || '';
    // 类型专属字段
    if (helperEditingSourceType === 'net_switch') {
      var st = document.getElementById('helperNetState'); if (st) st.value = item.initial_on ? 'on' : '';
    } else if (helperEditingSourceType === 'net_number') {
      var setN = function (id, v) { var el = document.getElementById(id); if (el && v != null) el.value = v; };
      setN('helperNetMin', item.min); setN('helperNetMax', item.max);
      setN('helperNetStep', item.step); setN('helperNetUnit', item.unit || '');
      setN('helperNetValue', item.value);
    } else if (helperEditingSourceType === 'net_select') {
      var optsEl = document.getElementById('helperNetOptions');
      if (optsEl) optsEl.value = (item.options || []).join(',');
      var defEl = document.getElementById('helperNetOptionDef');
      if (defEl) defEl.value = item.current_option || '';
    } else if (helperEditingSourceType === 'net_text') {
      var txtEl = document.getElementById('helperNetText');
      if (txtEl) txtEl.value = item.value || '';
    }
    var net = item.network || {};
    var setV = function (id, v) { var el = document.getElementById(id); if (el && v != null) el.value = v; };
    setV('helperNetUrl', net.url || '');
    var hdrEl = document.getElementById('helperNetHeaders');
    if (hdrEl) {
      var hdrs = (net.headers && typeof net.headers === 'object') ? net.headers : {};
      hdrEl.value = Object.keys(hdrs).length ? JSON.stringify(hdrs) : '';
    }
    setV('helperNetTimeout', net.timeout != null ? net.timeout : 10);
    var sslEl = document.getElementById('helperNetVerifySsl');
    if (sslEl) sslEl.value = (net.verify_ssl === false || net.verify_ssl === 0) ? '0' : '1';
    renderHelperNetActionCards(helperEditingSourceType, net.actions || _netActionDefaults(helperEditingSourceType));
    var poll = net.poll || {};
    var pollChk = document.getElementById('helperNetPollEnabled');
    if (pollChk) pollChk.checked = !!poll.enabled;
    setV('helperNetPollUrl', (poll.url && poll.url !== net.url) ? poll.url : '');
    setV('helperNetPollInterval', poll.interval != null ? poll.interval : 30);
    setV('helperNetPollPath', poll.state_path || '');
    setV('helperNetPollSource', poll.state_source || 'json');
    onHelperNetPollSourceChange();
    setV('helperNetPollThreshold', poll.fail_threshold != null ? poll.fail_threshold : 3);
    } else {
    var localType = document.getElementById('helperNewType');
    if (localType) { localType.disabled = true; localType.value = helperEditingSourceType; }
    onHelperNewTypeChange();
    var localEid = document.getElementById('helperNewEntityId');
    if (localEid) { localEid.disabled = true; localEid.value = _helperLocalSuffixOf(entityId); }
    var localName = document.getElementById('helperNewName');
    if (localName) { localName.value = item.device_name || ''; targetFocus = 'helperNewName'; }
    var localIcon = document.getElementById('helperNewIcon');
    if (localIcon) localIcon.value = item.icon || '';
    if (helperEditingSourceType === 'input_boolean' || helperEditingSourceType === 'binary_sensor') {
      var lstate = document.getElementById('helperNewState'); if (lstate) lstate.value = item.initial_on ? 'on' : '';
    } else if (helperEditingSourceType === 'input_number' || helperEditingSourceType === 'counter') {
      var setLN = function (id, v) { var el = document.getElementById(id); if (el && v != null) el.value = v; };
      setLN('helperNewMin', item.min); setLN('helperNewMax', item.max);
      setLN('helperNewStep', item.step); setLN('helperNewUnit', item.unit || '');
      setLN('helperNewValue', item.value);
    } else if (helperEditingSourceType === 'input_select') {
      var lopts = document.getElementById('helperNewOptions');
      if (lopts) lopts.value = (item.options || []).join(',');
      var ldef = document.getElementById('helperNewOptionDef');
      if (ldef) ldef.value = item.current_option || '';
    } else if (helperEditingSourceType === 'input_text') {
      var ltxt = document.getElementById('helperNewText');
      if (ltxt) ltxt.value = item.value || '';
    }
  }
  _sectionModalToggle('helperCreateSection', 'helperCreateToggle',
    '➕ 新建辅助元素', '✕ 收起新建', targetFocus, true, 880);
}

function cancelHelperEdit() {
  resetHelperModalForCreate();
  hdsCloseModalFor('helperCreateSection');
}

// 需要改为弹窗打开的新增/编辑表单 section 及宽度
const _MODAL_SECTION_WIDTHS = {
  devCreateSection: 860, devTypeSection: 920, envCreateSection: 880, esCreateSection: 820,
  exportCreateSection: 820, fileSrcCreateSection: 820, apiSrcCreateSection: 820,
  pushCreateSection: 820, bridgeConnCreateSection: 820, bridgeEntityCreateSection: 820,
  pmCreateSection: 760, pmQuerySection: 920, xiaoaiCreateSection: 760, printerCreateSection: 760,
  helperBackupSection: 820, vdBackupSection: 820,
  commDataMaint: 900, fpMaintSection: 900,
  vacuumCreateSection: 900, fpFilesSection: 900,
  pmTrashSection: 1080,
};
function _sectionModalToggle(secId, btnId, openText, closeText, focusId, force, width) {
  const sec = document.getElementById(secId);
  const btn = document.getElementById(btnId);
  if (!sec) return false;
  const show = (force === undefined) ? !HdsModal.hasNode(sec) : !!force;
  if (!show) {
    if (HdsModal.hasNode(sec)) HdsModal.close();
    sec.style.display = 'none';
    if (btn) btn.textContent = openText;
    return false;
  }
  sec.style.display = '';
  const titleEl = sec.querySelector('h3, h4');
  if (btn) btn.textContent = closeText;
  HdsModal.open({
    titleEl: titleEl,
    title: (openText || '').replace(/^[➕＋+✕]\s*/, ''),
    width: width || 780,
    nodes: [sec],
    focusId: focusId,
    onClose: function () { sec.style.display = 'none'; if (btn) btn.textContent = openText; },
  });
  return true;
}
// 通用：标题栏按钮切换下方表单区展开/收起（新增加/编辑弹窗；其它区段保持内联展开）
function toggleCreateSection(secId, btnId, openText, closeText, focusId, force) {
  const sec = document.getElementById(secId);
  if (!sec) return;
  if (Object.prototype.hasOwnProperty.call(_MODAL_SECTION_WIDTHS, secId)) {
    _sectionModalToggle(secId, btnId, openText, closeText, focusId, force, _MODAL_SECTION_WIDTHS[secId]);
    return;
  }
  const btn = document.getElementById(btnId);
  const show = (force === undefined) ? (sec.style.display === 'none') : !!force;
  sec.style.display = show ? '' : 'none';
  if (btn) btn.textContent = show ? closeText : openText;
  if (show) {
    try {
      sec.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      if (focusId) { const el = document.getElementById(focusId); if (el) el.focus(); }
    } catch (e) { /* ignore */ }
  }
}

// 新建辅助元素表单：默认隐藏，点标题栏按钮展开/收起
function toggleHelperCreate(force) {
  var sec = document.getElementById('helperCreateSection');
  var willShow = (force === undefined) ? !HdsModal.hasNode(sec) : !!force;
  if (willShow) resetHelperModalForCreate();
  _sectionModalToggle('helperCreateSection', 'helperCreateToggle',
    '➕ 新建辅助元素', '✕ 收起新建', 'helperNewEntityId', force, 880);
}

async function loadHelpers() {
  var div = document.getElementById('helperList');
  try {
    var resp = await fetch(HELPER_API);
    var json = await resp.json();
    var items = json.data || [];
    window.__helperConfigsCache = items;
    setSubTabBadge('helper', items.length);
    var hintEl = document.getElementById('helperListHint');
    if (hintEl) hintEl.textContent = '共 ' + items.length + ' 个';
    if (!items.length) {
      div.innerHTML = '<div class="empty" style="padding:14px">暂无辅助元素，可点右上角「📦 备份迁移」扫描导入原生 HA 辅助元素，或点「➕ 新建辅助元素」（支持本地 / 网络辅助元素）。</div>';
      return;
    }
    var html = '<div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">' +
      '<label style="display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer"><input type="checkbox" class="tab-all" onchange="toggleTabAll(this,\'helperTable\')"> 全选</label>' +
      '<button class="btn-del" style="font-size:11px;padding:2px 8px" onclick="batchDelHelpers()">🗑 删除选中</button>' +
      '<span class="hint" id="batchCnt-helperTable">共 ' + items.length + ' 条</span></div>' +
      '<div class="table-wrap"><table id="helperTable" class="auto-fit"><thead><tr>' +
      '<th style="width:30px"></th><th style="width:56px">图标</th><th>实体 ID</th><th>类型</th><th>名称</th><th>动作地址 / 源实体</th><th style="width:120px">操作</th>' +
      '</tr></thead><tbody>';
    items.forEach(function(d) {
      var isNet = !!d.is_network;
      var typeLabel = HELPER_TYPE_LABELS[d.source_type] || d.source_type;
      var typeCell = (isNet
        ? '<span style="display:inline-block;font-size:10px;padding:1px 5px;border-radius:999px;background:rgba(64,158,255,.18);color:var(--accent);margin-right:4px">网络</span>'
        : '') + escHtml(typeLabel);
      var targetCell = '';
      if (isNet) {
        var url = d.network_url || ((d.network && d.network.url) || '');
        var errTxt = d.last_error ? String(d.last_error) : '';
        targetCell = '<span style="font-size:11px;color:var(--text2);word-break:break-all">' + escHtml(url) + '</span>';
        if (d.available === false) {
          targetCell += ' <span style="font-size:10px;color:var(--accent)">[不可用]</span>';
        }
        if (errTxt) {
          targetCell += '<div style="font-size:10px;color:var(--accent);word-break:break-all" title="' + escAttr(errTxt) + '">' + escHtml(errTxt.length > 80 ? errTxt.slice(0, 80) + '…' : errTxt) + '</div>';
        }
      } else {
        targetCell = '<code style="font-size:11px;color:var(--text2)">' + escHtml(d.source_entity_id || '-') + '</code>';
      }
      html += '<tr>' +
        '<td><input type="checkbox" class="row-check" value="' + escAttr(d.entity_id) + '" onchange="updateBatchCnt(\'helperTable\')"></td>' +
        '<td>' + vdIconHtml(d.icon || HELPER_TYPE_ICON[d.source_type] || '', 18) + '</td>' +
        '<td><code>' + escHtml(d.entity_id) + '</code></td>' +
        '<td style="font-size:12px">' + typeCell + '</td>' +
        '<td>' + escHtml(d.device_name || '') + '</td>' +
        '<td>' + targetCell + '</td>' +
        '<td style="white-space:nowrap">' +
          '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="editHelper(\'' + escJsAttr(d.entity_id) + '\')">✏ 编辑</button> ' +
          '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delHelper(\'' + escJsAttr(d.entity_id) + '\')">🗑 删除</button>' +
        '</td>' +
        '</tr>';
    });
    html += '</tbody></table></div>';
    div.innerHTML = html;
  } catch(e) {
    div.innerHTML = '<div class="hint" style="color:var(--accent)">加载失败</div>';
  }
}

async function delHelper(entityId) {
  if (!await HdsDialog.confirm('确定删除辅助元素 ' + entityId + ' ？')) return;
  try {
    var resp = await fetch(HELPER_API + '?entity_id=' + encodeURIComponent(entityId), { method: 'DELETE' });
    var json = await resp.json();
    showToast(json.success ? (json.message || '已删除') : ('删除失败: ' + json.error), json.success);
    if (json.success) loadHelpers();
  } catch(e) { showToast('请求失败', false); }
}

async function batchDelHelpers() {
  const ids = getSelectedEntities('helperTable');
  if (!ids.length) { showToast('请先勾选要删除的辅助元素', false); return; }
  if (!await HdsDialog.confirm('确定删除选中的 ' + ids.length + ' 个辅助元素？')) return;
  let ok = 0, fail = 0;
  for (const eid of ids) {
    try {
      const resp = await fetch(HELPER_API + '?entity_id=' + encodeURIComponent(eid), { method: 'DELETE' });
      const json = await resp.json();
      if (json.success) ok++; else fail++;
    } catch(e) { fail++; }
  }
  showToast('批量删除完成：成功 ' + ok + '，失败 ' + fail, fail === 0);
  loadHelpers();
}

function downloadHelperJson(payload, prefix) {
  var blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
  var a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  var d = new Date();
  var pad = function(n) { return n < 10 ? '0' + n : '' + n; };
  a.download = prefix + '_' + d.getFullYear() + pad(d.getMonth()+1) + pad(d.getDate()) + '.json';
  document.body.appendChild(a);
  a.click();
  setTimeout(function() { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
}

async function scanNativeHelpers() {
  var resultSpan = document.getElementById('helperScanResult');
  var includeBS = document.getElementById('helperScanIncludeBS').checked;
  if (resultSpan) resultSpan.textContent = '扫描中...';
  try {
    var url = HELPER_API + '/scan' + (includeBS ? '?include_binary_sensor=1' : '');
    var resp = await fetch(url);
    var json = await resp.json();
    if (!json.success) {
      if (resultSpan) resultSpan.textContent = '';
      showToast('扫描失败: ' + (json.error || '未知错误'), false);
      return;
    }
    var items = json.data || [];
    if (!items.length) {
      if (resultSpan) resultSpan.textContent = '';
      showToast('未扫描到辅助元素实体', false);
      return;
    }
    downloadHelperJson({ schema_version: 1, items: items }, 'helper_elements');
    if (resultSpan) resultSpan.textContent = '✅ 扫描到 ' + items.length + ' 个辅助元素，已下载 JSON（可在另一台机器导入）。';
    showToast('✅ 扫描并导出 ' + items.length + ' 个辅助元素', true);
  } catch(e) {
    if (resultSpan) resultSpan.textContent = '';
    showToast('扫描请求失败', false);
  }
}

async function exportImportedHelpers() {
  try {
    var includeSecrets = !!(document.getElementById('helperExportIncludeSecrets') || {}).checked;
    if (includeSecrets) {
      var ok = await HdsDialog.confirm('导出文件将包含网络辅助元素的请求头 / Token 明文，\n请妥善保管导出文件。确定继续？');
      if (!ok) return;
    }
    var url = HELPER_API + '/export' + (includeSecrets ? '?include_secrets=1' : '');
    var resp = await fetch(url);
    var json = await resp.json();
    if (!json.success || !json.data) { showToast('导出失败: ' + (json.error || '未知错误'), false); return; }
    var items = (json.data.items) || [];
    if (!items.length) { showToast('当前没有已导入的辅助元素', false); return; }
    downloadHelperJson(json.data, 'helper_elements_exported');
    showToast('✅ 已导出 ' + items.length + ' 个辅助元素（含状态'
      + (includeSecrets ? '，含 Token/请求头' : '，未含 Token/请求头') + '）', true);
  } catch(e) { showToast('导出请求失败', false); }
}

async function importHelpers(input) {
  var file = input.files && input.files[0];
  input.value = '';  // 允许重复选择同一文件
  if (!file) return;
  var text;
  try { text = await file.text(); }
  catch(e) { showToast('读取文件失败', false); return; }

  var payload;
  try { payload = JSON.parse(text); }
  catch(e) { showToast('文件不是合法 JSON', false); return; }
  var items = Array.isArray(payload) ? payload : (payload && payload.items);
  if (!items || !items.length) {
    showToast('文件中没有辅助元素数据（需为 scan/export 导出的 JSON）', false);
    return;
  }
  var overwrite = document.getElementById('helperImportOverwrite').checked;
  if (!await HdsDialog.confirm('确定导入 ' + items.length + ' 个辅助元素？\n模式：' + (overwrite ? '覆盖同名实体' : '跳过同名实体') + '\n导入后转换为本集成实体，并恢复状态。')) return;

  var resultSpan = document.getElementById('helperImportResult');
  if (resultSpan) resultSpan.textContent = '导入中...';
  try {
    var resp = await fetch(HELPER_API + '/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: overwrite ? 'overwrite' : 'skip', items: items }),
    });
    var json = await resp.json();
    if (!json.success) {
      if (resultSpan) resultSpan.textContent = '';
      showToast('导入失败: ' + (json.error || '未知错误'), false);
      return;
    }
    var data = json.data || {};
    var msg = '导入完成：新建 ' + (data.imported || 0) + '，跳过 ' + (data.skipped || 0);
    if (data.conflicted) msg += '，冲突 ' + data.conflicted;
    if (data.failed && data.failed.length) {
      msg += '，失败 ' + data.failed.length + '（详见控制台）';
      console.warn('[helper] 导入失败明细', data.failed);
    }
    if (resultSpan) resultSpan.textContent = msg;
    showToast('✅ ' + msg, !(data.failed && data.failed.length));
    setTimeout(loadHelpers, 1500);
  } catch(e) {
    if (resultSpan) resultSpan.textContent = '';
    showToast('导入请求失败', false);
  }
}

// ==============================
//  用电计量管理
// ==============================
const POWER_API = '/api/ha_data_store/power_energy';

// 注意：本页面已在顶部安装全局 fetch 拦截器，会自动为所有 /api/ 请求追加
// key 参数（见 window.fetch 覆写）。因此这里**不要**再手动拼 key，
// 否则会出现 key 重复（?key=x&key=x）。

async function loadPowerMeters() {
  var div = document.getElementById('powerMeterList');
  try {
    var resp = await fetch(POWER_API + '?type=configs');
    var json = await resp.json();
    var items = json.data || [];
    window.__powerMetersCache = items;
    setSubTabBadge('power', items.length);
    var hintEl = document.getElementById('powerListHint');
    if (hintEl) hintEl.textContent = '共 ' + items.length + ' 条登记';
    if (!items.length) {
      // 注意：这里不可 return —— 否则会跳过下方 loadPowerArchived()，
      // 导致"全部已取消登记"时回收站永远停在"加载中..."。
      div.innerHTML = '<div class="hint">暂无生效中的登记（已取消登记的会在下方回收站中显示）。</div>';
    } else {
    var html = '<div style="display:flex;align-items:center;gap:10px;margin-bottom:8px;flex-wrap:wrap">' +
      '<label style="display:flex;align-items:center;gap:5px;font-size:13px;cursor:pointer"><input type="checkbox" class="tab-all" onchange="toggleTabAll(this,\'powerMeterTable\')"> 全选</label>' +
      '<button class="btn-del" onclick="batchDeletePowerMeters()">♻ 取消登记选中</button>' +
      '<button class="btn-blue" onclick="backfillPowerDeid()">🔧 按 ID 段纠正日用电实体</button>' +
      '<span class="hint" id="batchCnt-powerMeterTable">共 ' + items.length + ' 条</span></div>' +
      '<div class="table-wrap"><table id="powerMeterTable" class="auto-fit"><thead><tr>' +
      '<th style="width:30px"></th><th>功率实体</th><th>设备名称</th><th>房间</th><th>ID 段</th><th>单位</th>' +
      '<th>日用电量实体（自动生成）</th><th>月/年用电实体</th><th style="width:120px">操作</th></tr></thead><tbody>';
    items.forEach(function(d) {
      var s = d.id_slug || '';
      var deid = d.daily_entity_id || '';
      html += '<tr>' +
        '<td><input type="checkbox" class="row-check" value="' + escAttr(d.entity_id) + '" onchange="updateBatchCnt(\'powerMeterTable\')"></td>' +
        '<td>' + escHtml(d.entity_id) + '</td>' +
        '<td>' + escHtml(d.device_name || '') + '</td>' +
        '<td>' + escHtml(d.room || '') + '</td>' +
        '<td>' + escHtml(s) + '</td>' +
        '<td>' + escHtml(d.unit || 'W') + '</td>' +
        '<td><input type="text" value="' + escAttr(deid) + '" readonly ' +
        'title="由 ID 段自动生成，不可编辑" ' +
        'style="width:150px;font-size:11px;background:transparent;border:none;color:var(--text2)"></td>' +
        '<td style="font-size:11px;color:var(--text2)">' + escHtml('sensor.ha_data_store_' + s + '_monthly_ele') + '<br>' +
        escHtml('sensor.ha_data_store_' + s + '_yearly_ele') + '</td>' +
        '<td style="white-space:nowrap"><button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="editPowerMeter(\'' + escJsAttr(d.entity_id) + '\')">✏ 编辑</button> ' +
        '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="deletePowerMeter(\'' + escJsAttr(d.entity_id) + '\')">取消登记</button></td>' +
        '</tr>';
    });
    html += '</tbody></table></div>';
    div.innerHTML = html;
    }
  } catch(e) {
    div.innerHTML = '<div class="hint" style="color:var(--accent)">加载失败</div>';
  }
  // 无论上面是否为空都必须执行（放在最后，不在任何 return 之后）
  loadPowerArchived();
}

// 按 ID 段重新派生并纠正 daily_entity_id（配置表 + 日表历史行）
async function backfillPowerDeid() {
  if (!await HdsDialog.confirm('按「ID 段」重新生成日用电实体并纠正历史记录？\n\n日用电实体 = sensor.ha_data_store_{ID段}_daily_ele\n将统一刷写配置表与日表（含曾被手填错误的值），历史用电数据不受影响。')) return;
  try {
    var resp = await fetch(POWER_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'backfill_deid' }),
    });
    var json = await resp.json();
    showToast(json.success ? (json.message || '已纠正') : ('纠正失败: ' + json.error), json.success);
    if (json.success) loadPowerMeters();
  } catch(e) { showToast('请求失败', false); }
}

// 把某条登记的配置回填到表单（沿用历史配置重新登记，实体 ID 与日表数据不分叉）
async function editPowerMeter(entityId) {
  try {
    var resp = await fetch(POWER_API + '?type=lookup&entity_id=' + encodeURIComponent(entityId));
    var json = await resp.json();
    var d = json.data;
    if (!json.success || !d) { showToast('未找到该登记', false); return; }
    document.getElementById('pmEntityId').value = d.entity_id || '';
    document.getElementById('pmDeviceName').value = d.device_name || '';
    document.getElementById('pmRoom').value = d.room || '';
    document.getElementById('pmIdSlug').value = d.id_slug || '';
    syncPmDailyEntityId();
    var unitSel = document.getElementById('pmUnit');
    if (unitSel) unitSel.value = (d.unit || 'W');
    showToast('已带出原配置，修改后点「登记并生成实体」即可沿用历史数据', true);
    toggleCreateSection('pmCreateSection', 'pmCreateToggle',
      '➕ 登记功率实体', '✕ 收起登记', 'pmEntityId', true);
  } catch(e) { showToast('请求失败', false); }
}

// 回收站：已取消登记（enabled=0）的配置，可恢复或彻底删除
// 回收站弹窗（已取消登记 / 孤儿电表）
function pmToggleTrash(force) {
  var sec = document.getElementById('pmTrashSection');
  if (!sec) return;
  var willOpen = (force === undefined)
    ? !(typeof HdsModal !== 'undefined' && HdsModal && HdsModal.hasNode(sec))
    : !!force;
  toggleCreateSection('pmTrashSection', 'pmTrashToggle', '♻️ 回收站', '✕ 收起回收站', '', force);
  if (willOpen) loadPowerArchived();
}

async function loadPowerArchived() {
  var div = document.getElementById('powerArchivedList');
  if (!div) return;
  div.innerHTML = '<div class="hint">加载中...</div>';
  var items = [];
  var orphans = [];
  try {
    var resp = await fetch(POWER_API + '?type=archived');
    var json = await resp.json();
    if (!json.success) {
      div.innerHTML = '<div class="hint" style="color:var(--accent)">回收站查询失败：' +
        escHtml(json.error || '未知错误') + '</div>';
      return;
    }
    items = json.data || [];
  } catch(e) {
    div.innerHTML = '<div class="hint" style="color:var(--accent)">加载回收站失败：' + escHtml(String(e)) + '</div>';
    return;
  }
  // 同时查"日表有数据但配置表无登记"的孤儿电表（旧版本真删配置的遗留）
  try {
    var r2 = await fetch(POWER_API + '?type=orphans');
    var j2 = await r2.json();
    if (j2.success) orphans = j2.data || [];
  } catch(e) { /* 孤儿查询失败不影响回收站展示 */ }

  var html = '<div style="margin-bottom:8px"><button class="btn-blue" onclick="loadPowerArchived()">🔄 刷新回收站</button></div>';
  if (!items.length) {
    html += '<div class="hint">回收站为空（取消登记后的配置会出现在这里）。</div>';
  } else {
    html += '<div style="display:flex;align-items:center;gap:10px;margin-bottom:8px;flex-wrap:wrap">' +
      '<button class="btn-green" onclick="restoreAllPowerMeters()">♻️ 一键还原全部（' + items.length + '）</button>' +
      '<button class="btn-del" onclick="purgeAllPowerMeters()">🗑 清空回收站</button>' +
      '<span class="hint">共 ' + items.length + ' 条已取消登记的配置（历史用电数据仍保留在日表中）</span></div>' +
      '<div class="table-wrap"><table class="auto-fit"><thead><tr>' +
      '<th style="width:30px"></th><th>功率实体</th><th>设备名称</th><th>房间</th><th>ID 段</th>' +
      '<th>日用电量实体</th><th>取消时间</th><th style="width:150px">操作</th>' +
      '</tr></thead><tbody>';
    items.forEach(function(d) {
      html += '<tr>' +
        '<td><input type="checkbox" class="row-check" value="' + escAttr(d.entity_id) + '"></td>' +
        '<td>' + escHtml(d.entity_id) + '</td>' +
        '<td>' + escHtml(d.device_name || '') + '</td>' +
        '<td>' + escHtml(d.room || '') + '</td>' +
        '<td>' + escHtml(d.id_slug || '') + '</td>' +
        '<td style="font-size:11px;color:var(--text2)">' + escHtml(d.daily_entity_id || '') + '</td>' +
        '<td style="font-size:11px;color:var(--text2)">' + escHtml(d.updated_at || '') + '</td>' +
        '<td style="white-space:nowrap"><button class="btn-green" style="font-size:11px;padding:2px 7px" onclick="restorePowerMeter(\'' + escJsAttr(d.entity_id) + '\')">♻ 恢复</button> ' +
        '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="purgePowerMeter(\'' + escJsAttr(d.entity_id) + '\')">🗑 彻底删除</button></td>' +
        '</tr>';
    });
    html += '</tbody></table></div>';
  }

  // 孤儿电表：日表有历史数据，但配置行已不在（旧版本「取消登记」是物理删除所致）
  if (orphans.length) {
    html += '<div class="hint" style="margin-top:14px;color:var(--accent)">' +
      '⚠️ 以下 ' + orphans.length + ' 个实体在日表中仍有历史用电数据，但已无登记配置' +
      '（旧版本「取消登记」会物理删除配置）。可点「重新登记」找回，填对 ID 段即可接续历史数据。</div>' +
      '<div class="table-wrap"><table><thead><tr>' +
      '<th>功率实体</th><th>设备名称</th><th>房间</th><th>数据区间</th><th>天数</th><th>累计(kWh)</th>' +
      '<th style="width:110px">操作</th></tr></thead><tbody>';
    orphans.forEach(function(d) {
      html += '<tr>' +
        '<td>' + escHtml(d.entity_id) + '</td>' +
        '<td>' + escHtml(d.device_name || '') + '</td>' +
        '<td>' + escHtml(d.room || '') + '</td>' +
        '<td style="font-size:11px;color:var(--text2)">' + escHtml((d.first_date || '') + ' ~ ' + (d.last_date || '')) + '</td>' +
        '<td style="font-size:11px;color:var(--text2)">' + (d.day_count || 0) + '</td>' +
        '<td style="font-size:11px;color:var(--text2)">' + (d.total_kwh != null ? d.total_kwh : '') + '</td>' +
        '<td><button class="btn-green" onclick="readdPowerMeter(\'' + escJsAttr(d.entity_id) + '\',\'' + escJsAttr(d.device_name || '') + '\',\'' + escJsAttr(d.room || '') + '\')">重新登记</button></td>' +
        '</tr>';
    });
    html += '</tbody></table></div>';
  }

  div.innerHTML = html;
}

// 把孤儿电表的信息回填到登记表单，提示用户补 ID 段后登记
function readdPowerMeter(entityId, deviceName, room) {
  document.getElementById('pmEntityId').value = entityId;
  document.getElementById('pmDeviceName').value = deviceName || '';
  document.getElementById('pmRoom').value = room || '';
  document.getElementById('pmIdSlug').value = '';
  syncPmDailyEntityId();
  showToast('已带出功率实体/设备名/房间，请填写原 ID 段后点「登记并生成实体」以接续历史数据', true);
  document.getElementById('pmEntityId').scrollIntoView({ behavior: 'smooth', block: 'center' });
  document.getElementById('pmIdSlug').focus();
}

// 一键还原回收站全部登记
async function restoreAllPowerMeters() {
  if (!await HdsDialog.confirm('一键还原回收站中的全部登记？\n将重新注册对应的日/月/年用电实体，并接续历史用电数据。')) return;
  try {
    var resp = await fetch(POWER_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'restore_all' }),
    });
    var json = await resp.json();
    showToast(json.success ? (json.message || '已还原') : ('还原失败: ' + json.error), json.success);
    if (json.success) { loadPowerMeters(); loadMonitorPower(); }
  } catch(e) { showToast('请求失败', false); }
}

async function restorePowerMeter(entityId) {
  try {
    var resp = await fetch(POWER_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'restore', entity_id: entityId }),
    });
    var json = await resp.json();
    showToast(json.success ? (json.message || '已恢复') : ('恢复失败: ' + json.error), json.success);
    if (json.success) { loadPowerMeters(); loadMonitorPower(); }
  } catch(e) { showToast('请求失败', false); }
}

async function purgePowerMeter(entityId) {
  if (!await HdsDialog.confirm('彻底删除登记 ' + entityId + ' ？\n配置行将被物理删除（历史用电数据仍保留）。')) return;
  try {
    var resp = await fetch(POWER_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'purge', entity_id: entityId }),
    });
    var json = await resp.json();
    showToast(json.success ? (json.message || '已彻底删除') : ('删除失败: ' + json.error), json.success);
    if (json.success) loadPowerArchived();
  } catch(e) { showToast('请求失败', false); }
}

async function purgeAllPowerMeters() {
  if (!await HdsDialog.confirm('确定清空回收站？\n将物理删除全部已取消登记的配置行（历史用电数据仍保留）。')) return;
  try {
    var resp = await fetch(POWER_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'purge_all' }),
    });
    var json = await resp.json();
    showToast(json.success ? (json.message || '已清空') : ('清空失败: ' + json.error), json.success);
    if (json.success) loadPowerArchived();
  } catch(e) { showToast('请求失败', false); }
}

// 由 ID 段实时派生日/月/年用电量实体 ID 预览（只读，不可手填）
function syncPmDailyEntityId() {
  var slug = (document.getElementById('pmIdSlug').value || '').trim();
  var daily = slug ? ('sensor.ha_data_store_' + slug + '_daily_ele') : '';
  var monthly = slug ? ('sensor.ha_data_store_' + slug + '_monthly_ele') : '';
  var yearly = slug ? ('sensor.ha_data_store_' + slug + '_yearly_ele') : '';
  var hidden = document.getElementById('pmDailyEntityId');
  if (hidden) hidden.value = daily;
  var setTxt = function(id, text) { var el = document.getElementById(id); if (el) el.textContent = text; };
  setTxt('pmPreviewDaily', daily || '填写 ID 段后显示');
  setTxt('pmPreviewMonthly', monthly || '填写 ID 段后显示');
  setTxt('pmPreviewYearly', yearly || '填写 ID 段后显示');
}

async function createPowerMeter() {
  var entityId = (document.getElementById('pmEntityId').value || '').trim();
  var idSlug = (document.getElementById('pmIdSlug').value || '').trim();
  if (!entityId) { showToast('请填写功率实体 ID', false); return; }
  // 未填 ID 段时，优先沿用该实体的历史登记（避免实体 ID 分叉）
  if (!idSlug) {
    try {
      var lr = await fetch(POWER_API + '?type=lookup&entity_id=' + encodeURIComponent(entityId));
      var lj = await lr.json();
      if (lj.success && lj.data && lj.data.id_slug) {
        idSlug = lj.data.id_slug;
        document.getElementById('pmIdSlug').value = idSlug;
        if (!(document.getElementById('pmDeviceName').value || '').trim() && lj.data.device_name)
          document.getElementById('pmDeviceName').value = lj.data.device_name;
        if (!(document.getElementById('pmRoom').value || '').trim() && lj.data.room)
          document.getElementById('pmRoom').value = lj.data.room;
      }
    } catch(e) { /* 沿用失败则走原有校验 */ }
  }
  if (!idSlug) { showToast('请填写 ID 段（英文小写）', false); return; }
  if (!/^[a-z0-9_]+$/.test(idSlug)) { showToast('ID 段只能含小写字母/数字/下划线', false); return; }
  syncPmDailyEntityId();
  var body = {
    action: 'create',
    entity_id: entityId,
    device_name: (document.getElementById('pmDeviceName').value || '').trim(),
    room: (document.getElementById('pmRoom').value || '').trim(),
    id_slug: idSlug,
    unit: document.getElementById('pmUnit').value,
  };
  try {
    var resp = await fetch(POWER_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    var json = await resp.json();
    if (json.success) {
      showToast('✅ ' + (json.message || '已登记'), true);
      document.getElementById('pmEntityId').value = '';
      document.getElementById('pmDeviceName').value = '';
      document.getElementById('pmRoom').value = '';
      document.getElementById('pmIdSlug').value = '';
      syncPmDailyEntityId();
      loadPowerMeters();
      loadMonitorPower();
      hdsCloseModalFor('pmCreateSection');
    } else {
      showToast('登记失败: ' + (json.error || '未知错误'), false);
    }
  } catch(e) { showToast('请求失败', false); }
}

async function deletePowerMeter(entityId) {
  if (!await HdsDialog.confirm('取消登记 ' + entityId + ' ？\n\n配置将移入回收站（可随时恢复），历史用电数据保留。\n重新登记同一实体时会自动沿用原有 ID 段与历史数据。')) return;
  try {
    var resp = await fetch(POWER_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'delete', entity_id: entityId }),
    });
    var json = await resp.json();
    showToast(json.success ? (json.message || '已取消登记') : ('取消失败: ' + json.error), json.success);
    if (json.success) { loadPowerMeters(); loadMonitorPower(); }
  } catch(e) { showToast('请求失败', false); }
}

async function batchDeletePowerMeters() {
  const ids = getSelectedEntities('powerMeterTable');
  if (!ids.length) { showToast('请先勾选要取消登记的功率计量', false); return; }
  if (!await HdsDialog.confirm('确定取消登记选中的 ' + ids.length + ' 个功率计量？\n\n配置将移入回收站（可随时恢复），历史用电数据保留。')) return;
  let ok = 0, fail = 0;
  for (const eid of ids) {
    try {
      const resp = await fetch(POWER_API, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'delete', entity_id: eid }),
      });
      const json = await resp.json();
      if (json.success) ok++; else fail++;
    } catch(e) { fail++; }
  }
  showToast('批量取消登记完成：成功 ' + ok + '，失败 ' + fail, fail === 0);
  loadPowerMeters();
  loadMonitorPower();
}

var _pmQueryRows = [];
var _pmQueryKind = 'daily';
var _pmQueryView = 'detail';
var _pmQueryMeta = {};

function _pmPad2(n) { return String(n).padStart(2, '0'); }
function _pmDateStr(d) {
  return d.getFullYear() + '-' + _pmPad2(d.getMonth() + 1) + '-' + _pmPad2(d.getDate());
}
function _pmToday() { return _pmDateStr(new Date()); }
function _pmThisMonth() { var d = new Date(); return d.getFullYear() + '-' + _pmPad2(d.getMonth() + 1); }
function _pmThisYear() { return String(new Date().getFullYear()); }
function _pmAddDays(base, days) { var d = new Date(base + 'T00:00:00'); d.setDate(d.getDate() + days); return _pmDateStr(d); }

function pmRefreshQueryOptions() {
  var items = window.__powerMetersCache || [];
  var sel = document.getElementById('pmQEntity');
  if (sel) {
    var cur = sel.value || '';
    var html = '<option value="">全部设备</option>';
    items.forEach(function(d) {
      var label = (d.device_name || d.entity_id) + '（' + d.entity_id + '）'
        + (d.room ? ' · ' + d.room : '');
      html += '<option value="' + escAttr(d.entity_id) + '">' + escHtml(label) + '</option>';
    });
    sel.innerHTML = html;
    if (cur && Array.prototype.some.call(sel.options, function(o) { return o.value === cur; })) sel.value = cur;
  }
  var rooms = [];
  items.forEach(function(d) {
    var r = String(d.room || '').trim();
    if (r && rooms.indexOf(r) < 0) rooms.push(r);
  });
  var dl = document.getElementById('pmQRoomList');
  if (dl) dl.innerHTML = rooms.map(function(r) { return '<option value="' + escAttr(r) + '"></option>'; }).join('');
}

function openPowerQueryModal() {
  pmRefreshQueryOptions();
  var dateEl = document.getElementById('pmQDate');
  var monthEl = document.getElementById('pmQMonth');
  var yearEl = document.getElementById('pmQYear');
  var startEl = document.getElementById('pmQStart');
  var endEl = document.getElementById('pmQEnd');
  if (dateEl && !dateEl.value) dateEl.value = _pmToday();
  if (monthEl && !monthEl.value) monthEl.value = _pmThisMonth();
  if (yearEl && !yearEl.value) yearEl.value = _pmThisYear();
  if (startEl && !startEl.value) startEl.value = _pmAddDays(_pmToday(), -29);
  if (endEl && !endEl.value) endEl.value = _pmToday();
  onPmQKindChange();
  toggleCreateSection('pmQuerySection', 'pmQueryToggle',
    '🔍 用电量查询', '✕ 收起查询', 'pmQKind', true);
  queryPowerEnergy();
}

function onPmQKindChange() {
  var kind = (document.getElementById('pmQKind') || {}).value || 'daily';
  var show = function(id, on) { var el = document.getElementById(id); if (el) el.style.display = on ? '' : 'none'; };
  show('pmQDateWrap', kind === 'daily');
  show('pmQMonthWrap', kind === 'monthly');
  show('pmQYearWrap', kind === 'yearly');
  show('pmQRangeWrap', kind === 'range');
  var dateEl = document.getElementById('pmQDate');
  if (dateEl && !dateEl.value) dateEl.value = _pmToday();
  var monthEl = document.getElementById('pmQMonth');
  if (monthEl && !monthEl.value) monthEl.value = _pmThisMonth();
  var yearEl = document.getElementById('pmQYear');
  if (yearEl && !yearEl.value) yearEl.value = _pmThisYear();
  var startEl = document.getElementById('pmQStart');
  var endEl = document.getElementById('pmQEnd');
  if (startEl && !startEl.value) startEl.value = _pmAddDays(_pmToday(), -29);
  if (endEl && !endEl.value) endEl.value = _pmToday();
  renderPmQPresets(kind);
}

function renderPmQPresets(kind) {
  var box = document.getElementById('pmQPresets');
  if (!box) return;
  var presets = [];
  if (kind === 'daily') {
    presets = [['今天', 'today'], ['昨天', 'yesterday']];
  } else if (kind === 'monthly') {
    presets = [['本月', 'this_month'], ['上月', 'last_month']];
  } else if (kind === 'yearly') {
    presets = [['今年', 'this_year'], ['去年', 'last_year']];
  } else if (kind === 'range') {
    presets = [['近 7 天', 'last_7'], ['近 30 天', 'last_30'], ['本月', 'this_month_range']];
  }
  box.innerHTML = presets.map(function(p) {
    return '<button type="button" class="btn-blue" style="font-size:11px;padding:2px 8px" onclick="setPmQPreset(\'' + p[1] + '\')">' + p[0] + '</button>';
  }).join('');
}

function setPmQPreset(name) {
  var now = new Date();
  var setV = function(id, v) { var el = document.getElementById(id); if (el) el.value = v; };
  if (name === 'today') { setV('pmQDate', _pmToday()); }
  else if (name === 'yesterday') { setV('pmQDate', _pmAddDays(_pmToday(), -1)); }
  else if (name === 'this_month') { setV('pmQMonth', _pmThisMonth()); }
  else if (name === 'last_month') {
    var d = new Date(now.getFullYear(), now.getMonth() - 1, 1);
    setV('pmQMonth', d.getFullYear() + '-' + _pmPad2(d.getMonth() + 1));
  } else if (name === 'this_year') { setV('pmQYear', _pmThisYear()); }
  else if (name === 'last_year') { setV('pmQYear', String(now.getFullYear() - 1)); }
  else if (name === 'last_7') { setV('pmQStart', _pmAddDays(_pmToday(), -6)); setV('pmQEnd', _pmToday()); }
  else if (name === 'last_30') { setV('pmQStart', _pmAddDays(_pmToday(), -29)); setV('pmQEnd', _pmToday()); }
  else if (name === 'this_month_range') {
    setV('pmQStart', now.getFullYear() + '-' + _pmPad2(now.getMonth() + 1) + '-01');
    setV('pmQEnd', _pmToday());
  }
  queryPowerEnergy();
}

function escJsonTable(arr, kind) {
  if (!arr || !arr.length) return '<div class="empty" style="padding:16px">无数据</div>';
  var html = '<div class="table-wrap"><table class="auto-fit"><thead><tr>' +
    '<th>实体</th><th>设备名称</th><th>房间</th><th>日期</th><th style="width:110px">用电量(kWh)</th><th style="width:150px">更新时间</th>' +
    '</tr></thead><tbody>';
  arr.forEach(function(r) {
    html += '<tr><td><code style="font-size:11px">' + escHtml(r.entity_id || '') + '</code></td>' +
      '<td>' + escHtml(r.device_name || '') + '</td>' +
      '<td>' + escHtml(r.room || '') + '</td>' +
      '<td>' + escHtml(r.date || '') + '</td>' +
      '<td>' + escHtml(r.kwh != null ? r.kwh : '') + '</td>' +
      '<td style="font-size:11px;color:var(--text2)">' + escHtml(r.updated_at || '') + '</td></tr>';
  });
  html += '</tbody></table></div>';
  return html;
}

function _pmNum(v) { var n = Number(v); return isNaN(n) ? 0 : n; }

function _pmRowLabel(r) {
  return (r.device_name || r.entity_id || '-') + (r.room ? ' · ' + r.room : '');
}

function _pmQueryAgg(kind) {
  var rows = _pmQueryRows || [];
  if (kind === 'entity') {
    var map = {};
    rows.forEach(function(r) {
      var key = r.entity_id || '';
      if (!map[key]) map[key] = {
        entity_id: r.entity_id || '', device_name: r.device_name || '', room: r.room || '',
        dates: {}, total: 0, count: 0,
      };
      map[key].total += _pmNum(r.kwh);
      map[key].count += 1;
      if (r.date) map[key].dates[r.date] = true;
    });
    return Object.keys(map).map(function(k) {
      var m = map[k];
      var days = Object.keys(m.dates).length || m.count;
      return {
        entity_id: m.entity_id, device_name: m.device_name, room: m.room,
        total: m.total, count: m.count, days: days, avg: days ? m.total / days : 0,
      };
    }).sort(function(a, b) { return b.total - a.total; });
  }
  if (kind === 'date') {
    var dmap = {};
    rows.forEach(function(r) {
      var key = r.date || '';
      if (!dmap[key]) dmap[key] = { date: key, total: 0, count: 0, entities: {} };
      dmap[key].total += _pmNum(r.kwh);
      dmap[key].count += 1;
      if (r.entity_id) dmap[key].entities[r.entity_id] = true;
    });
    return Object.keys(dmap).sort().map(function(k) {
      var m = dmap[k];
      return { date: m.date, total: m.total, count: m.count, devices: Object.keys(m.entities).length };
    });
  }
  return rows;
}

function pmSetQueryView(view) {
  _pmQueryView = view || 'detail';
  ['detail', 'entity', 'date'].forEach(function(v) {
    var el = document.getElementById('pmQView' + v.charAt(0).toUpperCase() + v.slice(1));
    if (el) el.className = (_pmQueryView === v) ? 'btn-accent' : 'btn-blue';
  });
  renderPmQueryResult();
}

function renderPmQueryResult() {
  var sumEl = document.getElementById('pmQuerySummary');
  var toolEl = document.getElementById('pmQueryToolbar');
  var out = document.getElementById('pmQueryResult');
  if (!out) return;
  var rows = _pmQueryRows || [];
  if (!rows.length) {
    if (sumEl) sumEl.innerHTML = '';
    if (toolEl) toolEl.style.display = 'none';
    out.innerHTML = '<div class="empty" style="padding:18px">没有符合条件的用电记录</div>';
    return;
  }
  var total = rows.reduce(function(a, r) { return a + _pmNum(r.kwh); }, 0);
  var devices = {};
  var dates = [];
  rows.forEach(function(r) {
    if (r.entity_id) devices[r.entity_id] = true;
    if (r.date && dates.indexOf(r.date) < 0) dates.push(r.date);
  });
  dates.sort();
  var rangeText = dates.length ? (dates[0] + (dates.length > 1 ? ' ~ ' + dates[dates.length - 1] : '')) : '-';
  if (sumEl) {
    var card = function(label, val, unit, color) {
      return '<div style="border:1px solid var(--border);border-radius:8px;padding:8px 10px;background:rgba(127,127,127,.04)">'
        + '<div style="font-size:11px;color:var(--text2)">' + label + '</div>'
        + '<div style="font-size:17px;font-weight:600;color:' + (color || 'var(--accent)') + '">' + escHtml(val) + '</div>'
        + '<div style="font-size:11px;color:var(--text2)">' + unit + '</div></div>';
    };
    sumEl.innerHTML = '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin-bottom:10px">'
      + card('总用电量', total.toFixed(3), 'kWh')
      + card('记录数', rows.length, '条')
      + card('设备数', Object.keys(devices).length, '台')
      + card('日期范围', rangeText, dates.length + ' 天', 'var(--text1)')
      + '</div>';
  }
  if (toolEl) toolEl.style.display = 'flex';
  ['detail', 'entity', 'date'].forEach(function(v) {
    var el = document.getElementById('pmQView' + v.charAt(0).toUpperCase() + v.slice(1));
    if (el) el.className = (_pmQueryView === v) ? 'btn-accent' : 'btn-blue';
  });
  if (_pmQueryView === 'entity') {
    var agg = _pmQueryAgg('entity');
    var h = '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
      + '<th>实体</th><th>设备名称</th><th>房间</th><th>合计(kWh)</th><th>天数</th><th>日均(kWh)</th><th>记录数</th>'
      + '</tr></thead><tbody>';
    agg.forEach(function(x) {
      h += '<tr><td><code style="font-size:11px">' + escHtml(x.entity_id) + '</code></td>'
        + '<td>' + escHtml(x.device_name || '-') + '</td><td>' + escHtml(x.room || '-') + '</td>'
        + '<td><strong>' + x.total.toFixed(3) + '</strong></td>'
        + '<td>' + x.days + '</td><td>' + x.avg.toFixed(3) + '</td><td>' + x.count + '</td></tr>';
    });
    h += '</tbody></table></div>';
    out.innerHTML = h;
    return;
  }
  if (_pmQueryView === 'date') {
    var dagg = _pmQueryAgg('date');
    var h2 = '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
      + '<th>日期</th><th>合计(kWh)</th><th>设备数</th><th>记录数</th>'
      + '</tr></thead><tbody>';
    dagg.slice().reverse().forEach(function(x) {
      h2 += '<tr><td>' + escHtml(x.date || '-') + '</td><td><strong>' + x.total.toFixed(3) + '</strong></td>'
        + '<td>' + x.devices + '</td><td>' + x.count + '</td></tr>';
    });
    h2 += '</tbody></table></div>';
    out.innerHTML = h2;
    return;
  }
  // 明细
  var detail = escJsonTable(rows, _pmQueryKind);
  if (rows.length) {
    detail = detail.replace('</tbody></table></div>',
      '</tbody><tfoot><tr><td colspan="4" style="text-align:right;color:var(--text2)">合计</td>'
      + '<td><strong>' + total.toFixed(3) + '</strong></td><td></td></tr></tfoot></table></div>');
  }
  out.innerHTML = detail;
}

function _pmBuildQueryParams() {
  var kind = (document.getElementById('pmQKind') || {}).value || 'daily';
  var params = 'type=query&kind=' + encodeURIComponent(kind);
  var ent = (document.getElementById('pmQEntity') || {}).value || '';
  if (ent) params += '&entity_id=' + encodeURIComponent(ent);
  var room = ((document.getElementById('pmQRoom') || {}).value || '').trim();
  if (room) params += '&room=' + encodeURIComponent(room);
  var raw = function(id) { return ((document.getElementById(id) || {}).value || '').trim(); };
  if (kind === 'daily') {
    if (!raw('pmQDate')) { showToast('请选择日期', false); return null; }
    params += '&date=' + encodeURIComponent(raw('pmQDate'));
  } else if (kind === 'monthly') {
    if (!raw('pmQMonth')) { showToast('请选择月份', false); return null; }
    params += '&month=' + encodeURIComponent(raw('pmQMonth'));
  } else if (kind === 'yearly') {
    if (!raw('pmQYear')) { showToast('请输入年份', false); return null; }
    params += '&year=' + encodeURIComponent(raw('pmQYear'));
  } else if (kind === 'range') {
    var s = raw('pmQStart'), e = raw('pmQEnd');
    if (!s || !e) { showToast('请选择起止日期', false); return null; }
    if (s > e) { showToast('起始日期不能晚于结束日期', false); return null; }
    params += '&start=' + encodeURIComponent(s) + '&end=' + encodeURIComponent(e);
  }
  return { params: params, kind: kind };
}

async function queryPowerEnergy() {
  var out = document.getElementById('pmQueryResult');
  var built = _pmBuildQueryParams();
  if (!built) return;
  var loadingEl = function(t) { if (out) out.innerHTML = '<div class="hint" style="padding:10px">' + t + '</div>'; };
  var sumEl = document.getElementById('pmQuerySummary');
  var toolEl = document.getElementById('pmQueryToolbar');
  if (sumEl) sumEl.innerHTML = '';
  if (toolEl) toolEl.style.display = 'none';
  loadingEl('查询中...');
  try {
    var resp = await fetch(POWER_API + '?' + built.params);
    var json = await resp.json();
    if (!json.success) {
      if (out) out.innerHTML = '<div class="empty" style="padding:18px;color:#e74c3c">' + escHtml(json.error || '查询失败') + '</div>';
      showToast('查询失败: ' + (json.error || '未知错误'), false);
      return;
    }
    var data = json.data;
    var rows = Array.isArray(data) ? data : (data ? [data] : []);
    _pmQueryRows = rows;
    _pmQueryKind = built.kind;
    _pmQueryView = built.kind === 'daily' ? 'entity' : 'detail';
    if (built.kind === 'latest') _pmQueryView = 'detail';
    pmSetQueryView(_pmQueryView);
  } catch(e) {
    if (out) out.innerHTML = '<div class="empty" style="padding:18px;color:#e74c3c">查询请求失败</div>';
    showToast('查询请求失败', false);
  }
}

function pmExportQueryCsv() {
  var rows = _pmQueryRows || [];
  if (!rows.length) { showToast('没有可导出的数据', false); return; }
  var lines = [];
  var csvCell = function(v) {
    var s = String(v == null ? '' : v);
    return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  };
  if (_pmQueryView === 'entity') {
    lines.push(['entity_id', 'device_name', 'room', 'total_kwh', 'days', 'avg_kwh', 'count'].join(','));
    _pmQueryAgg('entity').forEach(function(x) {
      lines.push([csvCell(x.entity_id), csvCell(x.device_name), csvCell(x.room),
        x.total.toFixed(3), x.days, x.avg.toFixed(3), x.count].join(','));
    });
  } else if (_pmQueryView === 'date') {
    lines.push(['date', 'total_kwh', 'devices', 'count'].join(','));
    _pmQueryAgg('date').forEach(function(x) {
      lines.push([csvCell(x.date), x.total.toFixed(3), x.devices, x.count].join(','));
    });
  } else {
    lines.push(['entity_id', 'device_name', 'room', 'date', 'kwh', 'updated_at'].join(','));
    rows.forEach(function(r) {
      lines.push([csvCell(r.entity_id), csvCell(r.device_name), csvCell(r.room),
        csvCell(r.date), r.kwh == null ? '' : r.kwh, csvCell(r.updated_at)].join(','));
    });
  }
  try {
    var blob = new Blob(['\ufeff' + lines.join('\n')], { type: 'text/csv;charset=utf-8' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'power_query_' + _pmQueryKind + '_' + _pmToday() + '.csv';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function() { URL.revokeObjectURL(a.href); }, 2000);
  } catch(e) { showToast('导出失败', false); }
}

// ==============================
//  媒体播放列表管理
// ==============================
const MEDIA_API = '/api/ha_data_store/media/playlists';
const MEDIA_DEFAULT_USER = 'default';   // 后端 user_name 必填，前端固定用 default，用户无需感知
const MEDIA_AUDIO_EXTS = ['mp3', 'flac', 'wav', 'm4a', 'aac', 'ogg', 'ape', 'wma', 'opus'];
var _expandedPlaylistId = null;          // 当前展开歌曲详情的播放列表 ID
var _mediaPlaylistsCache = [];
var _mediaConfigDir = '';                // 目录浏览接口返回的 config 根目录（用于识别 config/media）
var _mediaNewPlaylistBrowser = null;     // 新建播放列表弹窗内嵌的文件浏览器控制器
var _mediaOwnerList = [];                // 已有播放列表归属（user_name）缓存

function _mediaEsc(s) {
  return (typeof escHtml === 'function') ? escHtml(s)
    : String(s == null ? '' : s).replace(/[&<>"']/g, function(c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
}
function _mediaEscAttr(s) {
  return (typeof escAttr === 'function') ? escAttr(s) : _mediaEsc(s);
}
function _mediaStemFromPath(absPath) {
  var base = String(absPath || '').replace(/\\/g, '/').split('/').pop() || '';
  return base.replace(/\.[^.]+$/, '');
}
function _mediaAbsToContentId(absPath) {
  var p = String(absPath || '').replace(/\\/g, '/');
  var rel = '';
  if (p.indexOf('/media/') === 0) {
    rel = p.slice('/media/'.length);
  } else if (_mediaConfigDir) {
    var cd = String(_mediaConfigDir).replace(/\\/g, '/').replace(/\/+$/, '');
    var mediaRoot = cd + '/media/';
    if (p.indexOf(mediaRoot) === 0) rel = p.slice(mediaRoot.length);
  } else if (p.indexOf('/config/media/') === 0) {
    rel = p.slice('/config/media/'.length);
  }
  if (rel) {
    var enc = rel.split('/').filter(Boolean).map(function(seg) {
      return encodeURIComponent(seg);
    }).join('/');
    return 'media-source://media_source/local/' + enc;
  }
  // 其它允许目录（如 /config/music、/share/...）：保存绝对路径，后端按允许根目录解析
  return p;
}
function _mediaItemsFromPaths(paths) {
  var list = Array.isArray(paths) ? paths : [paths];
  var items = [];
  var seen = {};
  list.forEach(function(p) {
    if (!p) return;
    var cid = _mediaAbsToContentId(p);
    if (!cid || seen[cid]) return;
    seen[cid] = true;
    items.push({ media_content_id: cid, title: _mediaStemFromPath(p) });
  });
  return items;
}

// 子选项卡角标：播放列表数（悬浮提示附带歌曲总数）
function setMediaTabBadge(playlists) {
  var songs = (playlists || []).reduce(function(a, p) { return a + (p.song_count || 0); }, 0);
  setSubTabBadge('media', (playlists || []).length);
  var el = document.getElementById('badge-media');
  if (el) el.title = '播放列表 ' + (playlists || []).length + ' 个 · 歌曲 ' + songs + ' 首';
}

// 页面加载时先取一次数量，让角标在未点开该子面板时也能显示
async function loadMediaBadge() {
  try {
    var json = await HdsBoot.fetchJSON(MEDIA_API);
    if (!json || !json.success) return;
    setMediaTabBadge((json.data || {}).playlists || []);
  } catch(e) {}
}

function _mediaTotalSongs(playlists) {
  return (playlists || []).reduce(function(a, p) { return a + (p.song_count || 0); }, 0);
}

async function loadMediaPlaylists() {
  var div = document.getElementById('mediaPlaylistContent');
  var hintEl = document.getElementById('mediaListHint');
  if (!div) return;
  try {
    var resp = await fetch(MEDIA_API);
    var json = await resp.json();
    if (!resp.ok || !json.success) {
      div.innerHTML = '<div class="empty" style="color:#e74c3c">加载失败 (HTTP ' + resp.status + '): ' + _mediaEsc(json.error || resp.statusText || '未知错误') + '</div>';
      if (hintEl) hintEl.textContent = '加载失败';
      var ss0 = document.getElementById('mediaSongsSection');
      if (ss0) ss0.style.display = 'none';
      return;
    }
    var data = json.data || {};
    var playlists = data.playlists || [];
    _mediaPlaylistsCache = playlists;
    setMediaTabBadge(playlists);
    if (hintEl) hintEl.textContent = '共 ' + playlists.length + ' 个 ' + _mediaTotalSongs(playlists) + ' 首歌曲';
    if (!playlists.length) {
      div.innerHTML = '<div class="empty" style="padding:18px">暂无播放列表，点右上角「➕ 新建播放列表」创建。</div>';
      var ssEmpty = document.getElementById('mediaSongsSection');
      if (ssEmpty) ssEmpty.style.display = 'none';
      _expandedPlaylistId = null;
      return;
    }
    var html = '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
      + '<th>播放列表</th><th style="width:140px">归属</th><th style="width:100px">歌曲</th><th style="width:170px">更新时间</th><th style="width:300px">操作</th>'
      + '</tr></thead><tbody>';
    playlists.forEach(function(p) {
      var owner = p.user_name || '-';
      html += '<tr>'
        + '<td><strong>' + _mediaEsc(p.name) + '</strong>'
        + '<div class="hint" style="margin-top:2px">ID: ' + _mediaEsc(p.id) + ' · 创建于 ' + _mediaEsc(p.created_at || '-') + '</div></td>'
        + '<td><code title="user_name = ' + _mediaEscAttr(owner) + '">' + _mediaEsc(owner) + '</code></td>'
        + '<td><span class="badge badge-online" style="font-size:11px;padding:1px 8px">' + (p.song_count || 0) + ' 首</span></td>'
        + '<td style="font-size:12px;color:var(--text2)">' + _mediaEsc(p.updated_at || '-') + '</td>'
        + '<td class="td-ops"><div class="ops-flex">'
        + '<button class="btn-blue" onclick="togglePlaylistSongs(' + p.id + ', this)">🎵 歌曲详情</button>'
        + '<button class="btn-blue" onclick="refreshMediaMeta(' + p.id + ', this)">🔄 刷新</button>'
        + '<button class="btn-blue" onclick="renameMediaPlaylist(' + p.id + ')">✏️ 重命名</button>'
        + '<button class="btn-del" onclick="delMediaPlaylist(' + p.id + ')">🗑 删除</button>'
        + '</div></td></tr>';
    });
    html += '</tbody></table></div>';
    div.innerHTML = html;
  } catch(e) {
    div.innerHTML = '<div class="empty" style="color:#e74c3c">加载失败: ' + _mediaEsc(e.message) + '</div>';
    if (hintEl) hintEl.textContent = '加载失败';
  }
}

// ---------- 通用音乐文件浏览器（可嵌入弹窗，也可套在独立弹窗里） ----------
// opts.onChange(count, paths) 在勾选变化时回调；返回 { load, getSelectedPaths, clearSelection, addFolder }
function _mediaMountBrowser(host, opts) {
  if (!host) return null;
  opts = opts || {};
  host.innerHTML = ''
    + '<div data-role="roots" class="hds-dir-roots"></div>'
    + '<div class="hds-dir-bar">'
    + '<button class="btn-accent" type="button" data-act="up">⬆ 上一级</button>'
    + '<input type="text" data-role="path" placeholder="/media 或 /config 等允许目录（回车跳转）">'
    + '<label style="display:flex;align-items:center;gap:4px;font-size:12px;white-space:nowrap;cursor:pointer">'
    + '<input type="checkbox" data-role="selall"> 全选当前目录</label>'
    + '</div>'
    + '<div data-role="list" class="hds-dir-list"></div>'
    + '<div class="hds-pw-err"></div>';
  var rootsEl = host.querySelector('[data-role="roots"]');
  var listEl = host.querySelector('[data-role="list"]');
  var pathInput = host.querySelector('[data-role="path"]');
  var errEl = host.querySelector('.hds-pw-err');
  var upBtn = host.querySelector('[data-act="up"]');
  var selAllEl = host.querySelector('[data-role="selall"]');
  var selected = {};
  var currentFiles = [];
  var currentPath = '';
  function getSelectedPaths() {
    return Object.keys(selected).filter(function(k) { return selected[k]; });
  }
  function notify() {
    if (typeof opts.onChange === 'function') opts.onChange(getSelectedPaths().length, getSelectedPaths());
  }
  function updateSelAll() {
    if (!selAllEl) return;
    selAllEl.checked = currentFiles.length > 0 && currentFiles.every(function(f) { return selected[f.path]; });
  }
  function updateVisibleCheckboxes() {
    listEl.querySelectorAll('input[type="checkbox"][data-p]').forEach(function(box) {
      box.checked = !!selected[box.getAttribute('data-p')];
    });
    updateSelAll();
    notify();
  }
  async function load(p) {
    errEl.textContent = '';
    listEl.innerHTML = '<div class="hint" style="padding:8px">加载中…</div>';
    try {
      var url = '/api/ha_data_store/backup/dirs?path=' + encodeURIComponent(p || '')
        + '&files=1&ext=' + encodeURIComponent(MEDIA_AUDIO_EXTS.join(','));
      var r = await fetch(url);
      var j = await r.json();
      if (!j.success) {
        errEl.textContent = j.error || '读取目录失败';
        listEl.innerHTML = '';
        return false;
      }
      currentPath = j.path || p || '';
      currentFiles = j.files || [];
      if (j.config_dir) _mediaConfigDir = j.config_dir;
      pathInput.value = currentPath;
      upBtn.disabled = !j.parent;
      if (rootsEl) {
        rootsEl.innerHTML = (j.roots || []).map(function(r) {
          var active = (currentPath === r || currentPath.indexOf(r.replace(/\/+$/, '') + '/') === 0);
          return '<button type="button" class="hds-dir-root' + (active ? ' active' : '')
            + '" data-root="' + _mediaEscAttr(r) + '">' + _mediaEsc(r) + '</button>';
        }).join('');
      }
      var dirRows = (j.dirs || []).map(function(d) {
        return '<div class="hds-dir-item" data-p="' + _mediaEscAttr(d.path) + '" title="' + _mediaEscAttr(d.path) + '">'
          + '<span class="ic">📁</span><span style="flex:1;overflow:hidden;text-overflow:ellipsis">' + _mediaEsc(d.name) + '</span>'
          + '<button type="button" class="btn-accent" style="flex:none;font-size:11px;padding:2px 7px" data-add-dir="' + _mediaEscAttr(d.path) + '">＋ 整夹添加</button></div>';
      }).join('');
      var fileRows = currentFiles.map(function(f) {
        var ck = selected[f.path] ? ' checked' : '';
        return '<label class="hds-dir-item" style="cursor:pointer" data-file="' + _mediaEscAttr(f.path) + '" title="' + _mediaEscAttr(f.path) + '">'
          + '<input type="checkbox" data-p="' + _mediaEscAttr(f.path) + '"' + ck + ' style="width:auto;margin:0;flex:none">'
          + '<span class="ic">🎵</span><span style="flex:1;overflow:hidden;text-overflow:ellipsis">' + _mediaEsc(f.name) + '</span></label>';
      }).join('');
      listEl.innerHTML = (dirRows + fileRows) || '<div class="hint" style="padding:10px">（无子目录或音频文件）</div>';
      updateSelAll();
      notify();
      return true;
    } catch(e) {
      errEl.textContent = '请求失败：' + e;
      listEl.innerHTML = '';
      return false;
    }
  }
  async function addFolder(folderPath) {
    errEl.textContent = '';
    try {
      var url = '/api/ha_data_store/backup/dirs?path=' + encodeURIComponent(folderPath || currentPath)
        + '&files=1&recursive=1&ext=' + encodeURIComponent(MEDIA_AUDIO_EXTS.join(','));
      var r = await fetch(url);
      var j = await r.json();
      if (!j.success) { errEl.textContent = j.error || '读取失败'; return; }
      var files = (j.files || []).map(function(f) { return f.path; });
      if (!files.length) { showToast('该文件夹内没有音频文件', false); return; }
      var added = 0;
      files.forEach(function(p) {
        if (!selected[p]) { selected[p] = true; added++; }
      });
      if (j.truncated) showToast('音频文件过多，仅取前 ' + files.length + ' 首', false);
      if (added) showToast('已添加 ' + added + ' 首到已选列表', true);
      updateVisibleCheckboxes();
    } catch(e) { errEl.textContent = '请求失败：' + e; }
  }
  listEl.addEventListener('click', function(e) {
    var addDirBtn = e.target.closest('[data-add-dir]');
    if (addDirBtn) {
      e.stopPropagation();
      addFolder(addDirBtn.getAttribute('data-add-dir'));
      return;
    }
    var row = e.target.closest('.hds-dir-item[data-p]');
    if (row) load(row.getAttribute('data-p'));
  });
  listEl.addEventListener('change', function(e) {
    var box = e.target.closest('input[type="checkbox"][data-p]');
    if (!box) return;
    selected[box.getAttribute('data-p')] = box.checked;
    updateSelAll();
    notify();
  });
  if (selAllEl) selAllEl.addEventListener('change', function() {
    currentFiles.forEach(function(f) { selected[f.path] = selAllEl.checked; });
    updateVisibleCheckboxes();
  });
  upBtn.addEventListener('click', function() {
    var cur = (pathInput.value || '').replace(/\\/g, '/');
    var parts = cur.split('/').filter(Boolean);
    if (parts.length > 1) load('/' + parts.slice(0, -1).join('/'));
  });
  pathInput.addEventListener('keydown', function(e) {
    if (e.key === 'Enter') { e.preventDefault(); load(pathInput.value.trim()); }
  });
  if (rootsEl) rootsEl.addEventListener('click', function(e) {
    var btn = e.target.closest('[data-root]');
    if (btn) load(btn.getAttribute('data-root'));
  });
  function clearSelection() {
    selected = {};
    updateVisibleCheckboxes();
  }
  load('/media').then(function(ok) { if (!ok) load(''); });
  return { load: load, getSelectedPaths: getSelectedPaths, clearSelection: clearSelection, addFolder: addFolder };
}

// 新建播放列表弹窗里的内嵌浏览器
function _mediaNewPlaylistClearSelected() {
  if (_mediaNewPlaylistBrowser) _mediaNewPlaylistBrowser.clearSelection();
}

async function _mediaLoadOwners() {
  var names = [];
  try {
    var r = await fetch(MEDIA_API + '?users=true');
    var j = await r.json();
    if (j && j.success && Array.isArray(j.data)) {
      j.data.forEach(function(x) {
        var u = x && x.user_name ? String(x.user_name) : '';
        if (u && names.indexOf(u) < 0) names.push(u);
      });
    }
  } catch(e) { /* 忽略，至少用列表缓存兜底 */ }
  (_mediaPlaylistsCache || []).forEach(function(p) {
    var u = p && p.user_name ? String(p.user_name) : '';
    if (u && names.indexOf(u) < 0) names.push(u);
  });
  _mediaOwnerList = names;
  var dl = document.getElementById('mediaPlaylistOwnerList');
  if (dl) {
    dl.innerHTML = names.map(function(n) {
      return '<option value="' + _mediaEscAttr(n) + '"></option>';
    }).join('');
  }
}

// ---------- 播放列表新建 / 重命名弹窗（新建时内嵌选歌） ----------
function openMediaPlaylistModal(editId, name) {
  var sec = document.getElementById('mediaPlaylistCreateSection');
  if (!sec) return;
  var eid = Number(editId) || 0;
  var idEl = document.getElementById('mediaPlaylistEditId');
  var nameEl = document.getElementById('mediaPlaylistName');
  var titleEl = document.getElementById('mediaPlaylistFormTitle');
  var submitEl = document.getElementById('mediaPlaylistSubmitBtn');
  var cancelEl = document.getElementById('mediaPlaylistCancelBtn');
  var pickerBlock = document.getElementById('mediaPlaylistPickerBlock');
  var ownerWrap = document.getElementById('mediaPlaylistOwnerWrap');
  var ownerEl = document.getElementById('mediaPlaylistOwner');
  if (idEl) idEl.value = eid ? String(eid) : '';
  if (nameEl) nameEl.value = eid ? (name || '') : '';
  if (titleEl) titleEl.textContent = eid ? '✏️ 重命名播放列表' : '➕ 新建播放列表';
  if (submitEl) submitEl.textContent = eid ? '保存' : '创建';
  if (cancelEl) cancelEl.style.display = eid ? '' : 'none';
  if (ownerWrap) ownerWrap.style.display = eid ? 'none' : '';
  if (!eid) {
    if (ownerEl) ownerEl.value = MEDIA_DEFAULT_USER;
    _mediaLoadOwners();
  }
  if (eid) {
    if (pickerBlock) pickerBlock.style.display = 'none';
    _mediaNewPlaylistBrowser = null;
  } else {
    if (pickerBlock) pickerBlock.style.display = '';
    var hint = document.getElementById('mediaDraftSongHint');
    if (hint) hint.textContent = '已选 0 首';
    _mediaNewPlaylistBrowser = _mediaMountBrowser(document.getElementById('mediaPlaylistPickerHost'), {
      onChange: function(n) {
        var h = document.getElementById('mediaDraftSongHint');
        if (h) h.textContent = '已选 ' + n + ' 首';
      },
    });
  }
  sec.style.display = '';
  HdsModal.open({
    titleEl: titleEl,
    width: 760,
    nodes: [sec],
    focusId: 'mediaPlaylistName',
    onClose: function () { sec.style.display = 'none'; },
  });
}

function closeMediaPlaylistModal() {
  var sec = document.getElementById('mediaPlaylistCreateSection');
  if (!sec) return;
  if (HdsModal.hasNode(sec)) HdsModal.close();
  else sec.style.display = 'none';
}

async function addMediaPlaylist() {
  var nameEl = document.getElementById('mediaPlaylistName');
  var name = nameEl ? String(nameEl.value || '').trim() : '';
  if (!name) { showToast('请输入播放列表名称', false); return; }
  var editId = parseInt((document.getElementById('mediaPlaylistEditId') || {}).value || '0', 10) || 0;
  var paths = (!editId && _mediaNewPlaylistBrowser) ? _mediaNewPlaylistBrowser.getSelectedPaths() : [];
  var items = _mediaItemsFromPaths(paths);
  var ownerEl = document.getElementById('mediaPlaylistOwner');
  var owner = ownerEl ? String(ownerEl.value || '').trim() : '';
  if (!owner) owner = MEDIA_DEFAULT_USER;
  try {
    var resp = await fetch(editId ? (MEDIA_API + '/' + editId) : MEDIA_API, {
      method: editId ? 'PUT' : 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(editId ? { name: name } : { user_name: owner, name: name }),
    });
    var json = await resp.json();
    if (!json.success) { showToast(json.message || json.error || '保存失败', false); return; }
    if (editId) {
      showToast(json.message || '已重命名', true);
      closeMediaPlaylistModal();
      loadMediaPlaylists();
      return;
    }
    var newId = json.id;
    var msg = json.message || '播放列表已创建';
    if (newId && items.length) {
      try {
        var r2 = await fetch(MEDIA_API + '/' + newId + '/songs', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ items: items }),
        });
        var j2 = await r2.json();
        if (j2 && j2.success) {
          msg = '播放列表已创建，已添加 ' + (j2.count || items.length) + ' 首歌曲';
        } else {
          showToast('播放列表已创建，但添加歌曲失败：' + ((j2 && j2.error) || '未知错误'), false);
        }
      } catch(e) {
        showToast('播放列表已创建，但添加歌曲请求失败', false);
      }
    }
    showToast(msg, true);
    closeMediaPlaylistModal();
    loadMediaPlaylists();
  } catch(e) { showToast('请求失败', false); }
}

// ---------- 批量添加歌曲到已有播放列表 ----------
async function _mediaAddSongsToPlaylist(playlistId, paths) {
  var items = _mediaItemsFromPaths(paths);
  if (!items.length) { showToast('没有可添加的音频文件', false); return; }
  try {
    var resp = await fetch(MEDIA_API + '/' + playlistId + '/songs', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ items: items }),
    });
    var json = await resp.json();
    showToast(json.message || '已添加', json.success);
    if (json.success) {
      _expandedPlaylistId = playlistId;
      loadMediaPlaylists();
      loadPlaylistSongs(playlistId);
    }
  } catch(e) { showToast('请求失败', false); }
}

// 独立弹出的选歌窗口（用于已有播放列表的「添加歌曲」）
function pickMediaFilesForPlaylist(playlistId) {
  ensurePwDialogStyle();
  var mask = document.createElement('div');
  mask.className = 'hds-pw-mask';
  mask.innerHTML = '<div class="hds-pw-dialog hds-dir-dialog" role="dialog" aria-modal="true" style="width:min(760px,94vw)">'
    + '<h4>🎵 选择音乐文件（可多选）</h4>'
    + '<div class="hds-dir-tip">勾选多个文件，或点文件夹右侧「整夹添加」；支持 mp3 / flac / wav / m4a / aac / ogg / ape / wma；可切换目录根</div>'
    + '<div data-role="picker-host"></div>'
    + '<div class="hds-dir-actions" style="align-items:center">'
    + '<span class="hint" data-role="pick-count" style="margin-right:auto">已选 0 首</span>'
    + '<button class="btn-accent" type="button" data-act="cancel">取消</button>'
    + '<button class="btn-green" type="button" data-act="ok">✅ 添加所选 (0)</button>'
    + '</div></div>';
  document.body.appendChild(mask);
  var countEl = mask.querySelector('[data-role="pick-count"]');
  var okBtn = mask.querySelector('[data-act="ok"]');
  var picker = _mediaMountBrowser(mask.querySelector('[data-role="picker-host"]'), {
    onChange: function(n) {
      if (countEl) countEl.textContent = '已选 ' + n + ' 首';
      if (okBtn) okBtn.textContent = '✅ 添加所选 (' + n + ')';
    },
  });
  function close() { mask.remove(); }
  mask.querySelector('[data-act="cancel"]').addEventListener('click', close);
  if (okBtn) okBtn.addEventListener('click', function() {
    var paths = picker ? picker.getSelectedPaths() : [];
    if (!paths.length) { showToast('请先勾选文件或添加文件夹', false); return; }
    close();
    _mediaAddSongsToPlaylist(playlistId, paths);
  });
  mask.addEventListener('click', function(e) { if (e.target === mask) close(); });
}

async function delMediaPlaylist(id) {
  if (!await HdsDialog.confirm('确定删除该播放列表及其所有歌曲？')) return;
  try {
    var resp = await fetch(MEDIA_API + '/' + id, { method: 'DELETE' });
    var json = await resp.json();
    showToast(json.message || '已删除', json.success);
    if (json.success) {
      if (_expandedPlaylistId === id) collapsePlaylistSongs();
      loadMediaPlaylists();
    }
  } catch(e) { showToast('请求失败', false); }
}

function renameMediaPlaylist(id) {
  var item = (_mediaPlaylistsCache || []).find(function(p) { return Number(p.id) === Number(id); });
  openMediaPlaylistModal(id, item ? item.name : '');
}

async function refreshMediaMeta(id, btn) {
  if (!await HdsDialog.confirm('确定刷新该播放列表所有歌曲的元数据（标签/封面/歌词）？\n需确保音乐文件可被后端访问。')) return;
  if (btn) { btn.disabled = true; btn.textContent = '⏳刷新中'; }
  try {
    var resp = await fetch(MEDIA_API + '/' + id + '?refresh_meta=1', { method: 'PUT' });
    var json = await resp.json();
    showToast(json.message || '已刷新', json.success);
    if (json.success && json.failed && json.failed.length > 0) {
      var detail = json.failed.map(function(f) {
        return 'song_id=' + f.id + '\n  media_content_id=' + f.media_content_id + '\n  原因=' + f.reason;
      }).join('\n\n');
      console.error('[media] 刷新失败的歌曲:\n' + detail);
      HdsDialog.alert('刷新失败的歌曲 (' + json.failed.length + ' 首):\n\n' + detail + '\n\n详情见浏览器控制台(F12)和 HA 日志 [media_meta]');
    }
    if (json.success) {
      loadMediaPlaylists();
      if (_expandedPlaylistId !== null) loadPlaylistSongs(_expandedPlaylistId);
    }
  } catch(e) { showToast('请求失败', false); }
  finally { if (btn) { btn.disabled = false; btn.textContent = '🔄 刷新'; } }
}

function collapsePlaylistSongs() {
  var sec = document.getElementById('mediaSongsSection');
  if (sec && HdsModal.hasNode(sec)) HdsModal.close();
  else if (sec) sec.style.display = 'none';
  _expandedPlaylistId = null;
}

// 播放列表歌曲详情：弹出窗口展示
function togglePlaylistSongs(id, btn) {
  openPlaylistSongsModal(id);
}
function openPlaylistSongsModal(id) {
  _expandedPlaylistId = id;
  loadPlaylistSongs(id);
}

async function loadPlaylistSongs(id) {
  var section = document.getElementById('mediaSongsSection');
  if (!section) return;
  var alreadyOpen = HdsModal.hasNode(section);
  try {
    var resp = await fetch(MEDIA_API + '/' + id);
    var json = await resp.json();
    if (!resp.ok || !json.success) {
      section.innerHTML = '<div class="section"><div class="empty" style="color:#e74c3c">加载失败 (HTTP ' + resp.status + '): ' + _mediaEsc(json.error || json.error || '未知错误') + '</div></div>';
      if (!alreadyOpen) {
        HdsModal.open({
          title: '🎵 播放列表歌曲', width: 1180, nodes: [section],
          onClose: function () { section.style.display = 'none'; _expandedPlaylistId = null; },
        });
      }
      return;
    }
    var d = json.data || {};
    var songs = d.songs || [];
    var title = '🎵 ' + (d.name || '') + ' · ' + songs.length + ' 首歌曲'
      + (d.user_name ? ' · 归属：' + d.user_name : '');
    var html = '<div class="section">'
      + '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px">'
      + '<span class="hint">共 ' + songs.length + ' 首歌曲' + (d.user_name ? ' · 归属：' + _mediaEsc(d.user_name) : '') + '</span>'
      + '<div style="margin-left:auto;display:flex;gap:6px;flex-wrap:wrap">'
      + '<button class="btn-green" onclick="pickMediaFilesForPlaylist(' + id + ')">➕ 添加歌曲</button>'
      + '<button class="btn-accent" onclick="refreshMediaMeta(' + id + ', this)">🔄 刷新元数据</button>'
      + '<button class="btn-accent" onclick="collapsePlaylistSongs()">✕ 关闭</button>'
      + '</div></div>';
    if (songs.length) {
      html += '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
        + '<th style="width:44px">#</th><th>标题</th><th>歌手</th><th>专辑</th><th style="width:64px">时长</th>'
        + '<th style="width:54px">封面</th><th style="width:54px">歌词</th><th>文件</th><th style="width:120px">操作</th>'
        + '</tr></thead><tbody>';
      songs.forEach(function(s) {
        var dur = s.duration ? (Math.floor(s.duration / 60) + ':' + String(Math.floor(s.duration % 60)).padStart(2, '0')) : '-';
        var mid = s.media_content_id || '';
        var shortMid = mid.length > 46 ? mid.slice(0, 24) + '…' + mid.slice(-18) : mid;
        html += '<tr>'
          + '<td style="color:var(--text2)">' + (s.sort_order || 0) + '</td>'
          + '<td><strong>' + _mediaEsc(s.title || '-') + '</strong></td>'
          + '<td>' + _mediaEsc(s.artist || '-') + '</td>'
          + '<td>' + _mediaEsc(s.album || '-') + '</td>'
          + '<td>' + dur + '</td>'
          + '<td>' + (s.has_cover ? '✅' : '❌') + '</td>'
          + '<td>' + (s.has_lyrics ? '✅' : '❌') + '</td>'
          + '<td style="max-width:260px"><code style="font-size:11px" title="' + _mediaEscAttr(mid) + '">' + _mediaEsc(shortMid) + '</code></td>'
          + '<td style="white-space:nowrap">'
          + '<button class="btn-blue" onclick="refreshMediaSong(' + s.id + ', this)">🔄</button> '
          + '<button class="btn-del" onclick="delMediaSong(' + s.id + ')">🗑</button>'
          + '</td></tr>';
      });
      html += '</tbody></table></div>';
    } else {
      html += '<div class="empty" style="padding:16px">暂无歌曲，点右上角「➕ 添加歌曲」选择文件或文件夹添加。</div>';
    }
    html += '</div>';
    section.innerHTML = html;
    if (alreadyOpen) {
      var tEl = document.querySelector('.hds-modal-title');
      if (tEl) tEl.textContent = title;
    } else {
      HdsModal.open({
        title: title,
        width: 1180,
        nodes: [section],
        onClose: function () {
          section.style.display = 'none';
          _expandedPlaylistId = null;
        },
      });
    }
  } catch(e) {
    section.innerHTML = '<div class="section"><div class="empty" style="color:#e74c3c">加载失败: ' + _mediaEsc(e.message) + '</div></div>';
    if (!alreadyOpen) {
      HdsModal.open({
        title: '🎵 播放列表歌曲', width: 1180, nodes: [section],
        onClose: function () { section.style.display = 'none'; _expandedPlaylistId = null; },
      });
    }
  }
}

async function delMediaSong(id) {
  if (!await HdsDialog.confirm('确定删除该歌曲？')) return;
  try {
    var resp = await fetch('/api/ha_data_store/media/songs/' + id, { method: 'DELETE' });
    var json = await resp.json();
    showToast(json.message || '已删除', json.success);
    if (json.success) {
      loadMediaPlaylists();
      if (_expandedPlaylistId !== null) loadPlaylistSongs(_expandedPlaylistId);
    }
  } catch(e) { showToast('请求失败', false); }
}

async function refreshMediaSong(id, btn) {
  if (btn) { btn.disabled = true; btn.textContent = '⏳'; }
  try {
    var resp = await fetch('/api/ha_data_store/media/songs/' + id + '?refresh_meta=1', { method: 'PUT' });
    var json = await resp.json();
    showToast(json.message || '已刷新', json.success);
    if (!json.success) {
      HdsDialog.alert('刷新失败: ' + (json.error || '未知错误') + '\n\n详情见 HA 日志 [media_meta]');
    }
    if (json.success && _expandedPlaylistId !== null) loadPlaylistSongs(_expandedPlaylistId);
  } catch(e) { showToast('请求失败', false); }
  finally { if (btn) { btn.disabled = false; btn.textContent = '🔄'; } }
}

// =========================================================================
// 小爱对话配置
// =========================================================================
const XIAOAI_API = '/api/ha_data_store/xiaoai/configs';

async function loadXiaoaiConfigs() {
  var div = document.getElementById('xiaoaiConfigList');
  try {
    var resp = await fetch(XIAOAI_API);
    var json = await resp.json();
    if (!json.success) { div.innerHTML = '<div class="hint">加载失败: ' + escHtml(json.error || '') + '</div>'; return; }
    var configs = json.data || [];
    setSubTabBadge('xiaoai', configs.length);
    var hintEl = document.getElementById('xiaoaiListHint');
    if (hintEl) hintEl.textContent = '共 ' + configs.length + ' 个';
    if (!configs.length) {
      div.innerHTML = '<div class="empty" style="padding:14px">暂无小爱对话配置，点右上角「➕ 添加小爱对话实体」创建。</div>';
      return;
    }
    var html = '<div class="table-wrap"><table class="auto-fit"><thead><tr>';
    html += '<th>ID</th><th>实体 ID</th><th>备注</th><th>启用</th><th>创建时间</th><th>更新时间</th><th style="width:80px">操作</th>';
    html += '</tr></thead><tbody>';
    configs.forEach(function(c) {
      var enabledHtml = c.enabled
        ? '<span class="badge badge-online" style="font-size:10px;padding:1px 6px">启用</span>'
        : '<span class="badge badge-offline" style="font-size:10px;padding:1px 6px">停用</span>';
      html += '<tr>';
      html += '<td>' + c.id + '</td>';
      html += '<td><code>' + escHtml(c.entity_id) + '</code></td>';
      html += '<td>' + escHtml(c.name || '-') + '</td>';
      html += '<td>' + enabledHtml + '</td>';
      html += '<td style="font-size:12px;color:var(--text2)">' + escHtml(c.created_at || '') + '</td>';
      html += '<td style="font-size:12px;color:var(--text2)">' + escHtml(c.updated_at || '') + '</td>';
      html += '<td><button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delXiaoaiConfig(' + c.id + ', \'' + escJsAttr(c.entity_id) + '\')">🗑 删除</button></td>';
      html += '</tr>';
    });
    html += '</tbody></table></div>';
    div.innerHTML = html;
  } catch(e) { div.innerHTML = '<div class="hint">加载失败: ' + escHtml(String(e)) + '</div>'; }
}

async function addXiaoaiConfig() {
  var entity_id = document.getElementById('xiaoaiEntityId').value.trim();
  var name = document.getElementById('xiaoaiName').value.trim();
  if (!entity_id) { showToast('请输入实体 ID', false); return; }
  try {
    var resp = await fetch(XIAOAI_API, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({entity_id: entity_id, name: name, enabled: true}),
    });
    var json = await resp.json();
    showToast(json.message || '已添加', json.success);
    if (json.success) {
      document.getElementById('xiaoaiEntityId').value = '';
      document.getElementById('xiaoaiName').value = '';
      loadXiaoaiConfigs();
      hdsCloseModalFor('xiaoaiCreateSection');
    }
  } catch(e) { showToast('请求失败', false); }
}

async function delXiaoaiConfig(id, entityId) {
  if (!await HdsDialog.confirm('确定删除小爱对话配置？\n实体: ' + entityId + '\n\n注意：仅删除配置并停止采集，历史对话记录保留。')) return;
  try {
    var resp = await fetch(XIAOAI_API + '?id=' + id, { method: 'DELETE' });
    var json = await resp.json();
    showToast(json.message || '已删除', json.success);
    if (json.success) loadXiaoaiConfigs();
  } catch(e) { showToast('请求失败', false); }
}

// =========================================================================
//  事件存储（独立模块 event_store）配置界面
// =========================================================================
const ES_API = '/api/ha_data_store/event_store';
let esEditingId = '';

async function esLoadConfigs() {
  const box = document.getElementById('esConfigList');
  if (!box) return;
  // 角标：点进本子面板时同步刷新（数量与其它子 tab 同规则：>0 才显示）
  const cached = (window.__esConfigsCache || []).length;
  setSubTabBadge('eventstore', cached);
  try {
    const r = await fetch(ES_API + '/configs');
    const j = await r.json();
    if (!j.success) {
      box.innerHTML = '<div class="empty">加载失败: ' + escHtml(j.error || '') + '</div>';
      return;
    }
    const items = j.items || [];
    window.__esConfigsCache = items;
    setSubTabBadge('eventstore', items.length);
    const hint = document.getElementById('esListHint');
    if (hint) hint.textContent = '共 ' + items.length + ' 个';
    if (!items.length) {
      box.innerHTML = '<div class="empty" style="padding:14px">暂无事件存储配置，点右上角「➕ 添加事件存储」创建。</div>';
      return;
    }
    let html = '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
      + '<th>实体 ID</th><th>名称</th><th>房间</th><th>属性路径 / 来源</th>'
      + '<th>entity_state 来源</th><th>启用</th><th style="width:140px">操作</th></tr></thead><tbody>';
    items.forEach(c => {
      const attrTxt = c.attr_path
        ? escHtml(c.attr_path) + (c.attr_source ? '<br><span class="hint">来自 ' + escHtml(c.attr_source) + '</span>' : '')
        : '<span class="hint">（不记）</span>';
      html += '<tr>'
        + '<td><code>' + escHtml(c.entity_id) + '</code></td>'
        + '<td>' + escHtml(c.name || '-') + '</td>'
        + '<td>' + escHtml(c.room || '-') + '</td>'
        + '<td style="font-size:12px">' + attrTxt + '</td>'
        + '<td style="font-size:12px">' + (c.entity_state_source ? '<code>' + escHtml(c.entity_state_source) + '</code>' : '<span class="hint">（不记）</span>') + '</td>'
        + '<td>' + (c.enabled ? '<span class="badge badge-online" style="font-size:10px;padding:1px 6px">启用</span>'
          : '<span class="badge badge-offline" style="font-size:10px;padding:1px 6px">停用</span>') + '</td>'
        + '<td style="white-space:nowrap">'
        + '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="esEdit(\'' + escJsAttr(c.entity_id) + '\')">✏ 编辑</button> '
        + '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="esDelete(\'' + escJsAttr(c.entity_id) + '\')">🗑 删除</button>'
        + '</td></tr>';
    });
    html += '</tbody></table></div>';
    box.innerHTML = html;
  } catch (e) {
    box.innerHTML = '<div class="empty">请求失败: ' + escHtml(String(e)) + '</div>';
  }
}

function _esEntityStateMode() {
  return (document.querySelector('input[name="esEntityStateMode"]:checked') || {}).value || 'raw';
}
function _esAttrSourceMode() {
  return (document.querySelector('input[name="esAttrSourceMode"]:checked') || {}).value || 'self';
}
function onEsAttrSourceModeChange() {
  const mode = _esAttrSourceMode();
  const other = mode === 'other';
  const none = mode === 'none';
  const wrap = document.getElementById('esAttrSourceWrap');
  if (wrap) wrap.style.display = other ? '' : 'none';
  const pathRow = document.getElementById('esAttrPathRow');
  if (pathRow) pathRow.style.display = none ? 'none' : '';
  const btn = document.getElementById('esLoadAttrsBtn');
  if (btn) btn.textContent = other ? '加载来源实体属性' : '加载主实体属性';
  const hint = document.getElementById('esAttrHint');
  if (hint) hint.innerHTML = other
    ? '点击「加载来源实体属性」可点选该实体的 <code>$state</code> 或属性路径。'
    : '点击「加载主实体属性」可点选 <code>$state</code> 或属性路径。';
}

async function esLoadAttrs() {
  const mode = _esAttrSourceMode();
  if (mode === 'none') { showToast('已选择「不采集」，无需加载属性', false); return; }
  const mainEid = String((document.getElementById('esEntityId') || {}).value || '').trim();
  const srcEid = String((document.getElementById('esAttrSource') || {}).value || '').trim();
  const eid = mode === 'other' ? srcEid : mainEid;
  const hint = document.getElementById('esAttrHint');
  if (!eid) { if (hint) hint.textContent = mode === 'other' ? '请先填属性来源实体 ID' : '请先填主实体 ID'; return; }
  if (hint) hint.textContent = '加载中…';
  try {
    const r = await fetch('/api/ha_data_store/entity_state?entity_id=' + encodeURIComponent(eid));
    const j = await r.json();
    if (!j || !j.success) {
      if (hint) hint.textContent = '错误: ' + ((j && j.error) || '加载失败');
      return;
    }
    const tree = (j.data && j.data.attribute_tree) || [];
    const stateTxt = String((j.data && j.data.state) != null ? j.data.state : '-');
    _renderAttrPathLinks('esAttrPath', stateTxt, tree, hint,
      mode === 'other' ? '来源实体' : '主实体', eid);
  } catch (e) {
    if (hint) hint.textContent = '加载失败：' + e;
  }
}

function esCancel() {
  esEditingId = '';
  ['esEntityId', 'esName', 'esRoom', 'esAttrPath', 'esAttrSource', 'esEntityStateSource']
    .forEach(id => { const el = document.getElementById(id); if (el) el.value = ''; });
  const rawRadio = document.querySelector('input[name="esEntityStateMode"][value="raw"]');
  if (rawRadio) rawRadio.checked = true;
  const en = document.getElementById('esEnabled');
  if (en) en.checked = true;
  const selfRadio = document.querySelector('input[name="esAttrSourceMode"][value="self"]');
  if (selfRadio) selfRadio.checked = true;
  onEsAttrSourceModeChange();
  const title = document.getElementById('esFormTitle');
  if (title) title.textContent = '➕ 添加事件存储';
  const res = document.getElementById('esFormResult');
  if (res) res.textContent = '';
  toggleCreateSection('esCreateSection', 'esCreateToggle',
    '➕ 添加事件存储', '✕ 收起添加', 'esEntityId', false);
}

function esEdit(entityId) {
  const box = document.getElementById('esCreateSection');
  const rows = (window.__esConfigsCache || []);
  const c = rows.find(x => x.entity_id === entityId);
  if (!c) { showToast('未找到配置，请先刷新', false); return; }
  esEditingId = entityId;
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v || ''; };
  set('esEntityId', c.entity_id);
  set('esName', c.name);
  set('esRoom', c.room);
  set('esAttrPath', c.attr_path);
  set('esAttrSource', c.attr_source);
  set('esEntityStateSource', c.entity_state_source);
  const modeRadio = document.querySelector('input[name="esEntityStateMode"][value="' + (c.entity_state_mode === 'delta' ? 'delta' : 'raw') + '"]');
  if (modeRadio) modeRadio.checked = true;
  const en = document.getElementById('esEnabled');
  if (en) en.checked = !!c.enabled;
  const mode = c.attr_source ? 'other' : (c.attr_path ? 'self' : 'none');
  const radio = document.querySelector('input[name="esAttrSourceMode"][value="' + mode + '"]');
  if (radio) radio.checked = true;
  onEsAttrSourceModeChange();
  const title = document.getElementById('esFormTitle');
  if (title) title.textContent = '✏ 编辑事件存储 · ' + entityId;
  const res = document.getElementById('esFormResult');
  if (res) res.textContent = '';
  toggleCreateSection('esCreateSection', 'esCreateToggle',
    '➕ 添加事件存储', '✕ 收起添加', 'esEntityId', true);
  esLoadAttrs();
}

async function esSave() {
  const v = id => String((document.getElementById(id) || {}).value || '').trim();
  const entity_id = v('esEntityId');
  if (!entity_id) { showToast('请填写主实体 ID', false); return; }
  const body = {
    entity_id,
    name: v('esName'),
    room: v('esRoom'),
    attr_path: _esAttrSourceMode() === 'none' ? '' : v('esAttrPath'),
    attr_source: _esAttrSourceMode() === 'other' ? v('esAttrSource') : '',
    entity_state_source: v('esEntityStateSource'),
    entity_state_mode: _esEntityStateMode(),
    enabled: (document.getElementById('esEnabled') || {}).checked ? 1 : 0,
  };
  try {
    const r = await fetch(ES_API + '/configs', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const j = await r.json();
    if (!j.success) { showToast('保存失败: ' + (j.error || ''), false); return; }
    showToast('✅ 已保存 ' + entity_id, true);
    esCancel();
    esLoadConfigs();
  } catch (e) { showToast('请求失败: ' + e, false); }
}

async function esDelete(entityId) {
  if (!await HdsDialog.confirm('确定删除事件存储配置 ' + entityId + ' ？\n\n已写入的历史事件不会删除。')) return;
  try {
    const r = await fetch(ES_API + '/configs?entity_id=' + encodeURIComponent(entityId), { method: 'DELETE' });
    const j = await r.json();
    showToast(j.success ? '已删除' : ('删除失败: ' + (j.error || '')), j.success);
    if (j.success) esLoadConfigs();
  } catch (e) { showToast('请求失败', false); }
}

// =========================================================================
// 打印机配置
// =========================================================================
const PRINTER_API = '/api/ha_data_store/printer/configs';

async function loadPrinterConfigs() {
  var div = document.getElementById('printerConfigList');
  try {
    var resp = await fetch(PRINTER_API);
    var json = await resp.json();
    if (!json.success) { div.innerHTML = '<div class="hint">加载失败: ' + escHtml(json.error || '') + '</div>'; return; }
    var configs = json.data || [];
    setSubTabBadge('printer', configs.length);
    var hintEl = document.getElementById('printerListHint');
    if (hintEl) hintEl.textContent = '共 ' + configs.length + ' 台';
    if (!configs.length) {
      div.innerHTML = '<div class="empty" style="padding:14px">暂无打印机配置，点右上角「➕ 添加打印机配置」创建。</div>';
      return;
    }
    var html = '<div class="table-wrap"><table class="auto-fit"><thead><tr>';
    html += '<th>ID</th><th>名称</th><th>统计数据实体</th><th>当日详细实体</th><th>启用</th><th>创建时间</th><th style="width:140px">操作</th>';
    html += '</tr></thead><tbody>';
    configs.forEach(function(c) {
      var enabledHtml = c.enabled
        ? '<span class="badge badge-online" style="font-size:10px;padding:1px 6px">启用</span>'
        : '<span class="badge badge-offline" style="font-size:10px;padding:1px 6px">停用</span>';
      html += '<tr>';
      html += '<td>' + c.id + '</td>';
      html += '<td><strong>' + escHtml(c.name || '-') + '</strong></td>';
      html += '<td>' + (c.stats_entity ? '<strong>' + escHtml(c.stats_entity) + '</strong>' : '<span style="color:var(--text2)">-</span>') + '</td>';
      html += '<td>' + (c.detail_entity ? escHtml(c.detail_entity) : '<span style="color:var(--text2)">-</span>') + '</td>';
      html += '<td>' + enabledHtml + '</td>';
      html += '<td style="font-size:12px;color:var(--text2)">' + escHtml(c.created_at || '') + '</td>';
      html += '<td>';
      html += '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="recollectPrinter(\'' + escJsAttr(c.name || '') + '\')">🔄 重采</button> ';
      html += '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delPrinterConfig(' + c.id + ', \'' + escJsAttr(c.name || '') + '\')">🗑 删除</button>';
      html += '</td>';
      html += '</tr>';
    });
    html += '</tbody></table></div>';
    div.innerHTML = html;
  } catch(e) { div.innerHTML = '<div class="hint">加载失败: ' + escHtml(String(e)) + '</div>'; }
}

async function addPrinterConfig() {
  var name = document.getElementById('printerName').value.trim();
  var stats_entity = document.getElementById('printerStatsEntity').value.trim();
  var detail_entity = document.getElementById('printerDetailEntity').value.trim();
  if (!stats_entity && !detail_entity) { showToast('至少填写一个实体（统计数据实体或当日详细实体）', false); return; }
  try {
    var resp = await fetch(PRINTER_API, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: name, stats_entity: stats_entity, detail_entity: detail_entity, enabled: true}),
    });
    var json = await resp.json();
    showToast(json.message || '已添加', json.success);
    if (json.success) {
      document.getElementById('printerName').value = '';
      document.getElementById('printerStatsEntity').value = '';
      document.getElementById('printerDetailEntity').value = '';
      loadPrinterConfigs();
      hdsCloseModalFor('printerCreateSection');
    }
  } catch(e) { showToast('请求失败', false); }
}

async function delPrinterConfig(id, name) {
  if (!await HdsDialog.confirm('确定删除打印机配置？\n' + (name || ('ID:' + id)) + '\n\n注意：仅删除配置并停止采集，历史数据保留。')) return;
  try {
    var resp = await fetch(PRINTER_API + '?id=' + id, { method: 'DELETE' });
    var json = await resp.json();
    showToast(json.message || '已删除', json.success);
    if (json.success) loadPrinterConfigs();
  } catch(e) { showToast('请求失败', false); }
}

async function recollectPrinter(name) {
  try {
    var resp = await fetch(PRINTER_API + '/recollect?name=' + encodeURIComponent(name), { method: 'POST' });
    var json = await resp.json();
    showToast(json.message || '已触发重采', json.success);
  } catch(e) { showToast('请求失败', false); }
}

// =========================================================================
const BASE_PATH = window.location.origin;
const BASE_URL = '/api/ha_data_store/query';
let apiEntitiesData = [];

async function loadApiEntitiesAndRooms() {
  try {
    const resp = await fetch('/api/ha_data_store/config');
    const json = await resp.json();
    apiEntitiesData = json.data || [];
    // 填充实体ID下拉
    const eidSel = document.getElementById('apiEntityId');
    eidSel.innerHTML = '<option value="">-- 全部 --</option>';
    const seen = new Set();
    apiEntitiesData.forEach(e => {
      if (!seen.has(e.entity_id)) {
        seen.add(e.entity_id);
        eidSel.innerHTML += '<option value="' + escAttr(e.entity_id) + '">' + escHtml(e.entity_id) + '</option>';
      }
    });
    // 填充房间下拉
    const roomSel = document.getElementById('apiRoom');
    roomSel.innerHTML = '<option value="">-- 全部 --</option>';
    const rooms = new Set();
    apiEntitiesData.forEach(e => { if (e.room) rooms.add(e.room); });
    Array.from(rooms).sort().forEach(r => {
      roomSel.innerHTML += '<option value="' + escAttr(r) + '">' + escHtml(r) + '</option>';
    });
  } catch(e) {}
}
