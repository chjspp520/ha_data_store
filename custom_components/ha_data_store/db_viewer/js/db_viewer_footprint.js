// ============================================================
// db_viewer_footprint.js：由 db_viewer.js 拆分出的独立功能脚本（按顺序加载，共享全局作用域）
// ============================================================
// ==============================
//  一生足迹（footprint：文件目录 + POST → 点表 / 日汇总）
// ==============================
const FP_API = '/api/ha_data_store/footprint';

// 足迹 / 热力图 / 联合查询等请求的 key 由页面顶部的全局 fetch 包装统一附加，
// 这里不再单独取 key（旧实现会把 localStorage 里的旧 key 拼上去，Key 轮换后必 403）。
let fpConfigs = [];
let fpUserStats = [];
let fpExpandedId = '';

function fpSetBadge(n) {
  // 复用统一的 sub-tab 角标逻辑：必须加 show 类才会显示（CSS 默认 display:none）
  if (typeof setSubTabBadge === 'function') {
    setSubTabBadge('footprint', n || 0);
    return;
  }
  const el = document.getElementById('badge-footprint');
  if (!el) return;
  if (n) {
    el.textContent = n;
    el.classList.add('show');
  } else {
    el.classList.remove('show');
  }
}

function fpShowEditor(cfg) {
  const box = document.getElementById('fpEditor');
  if (!box) return;
  document.getElementById('fpEditorTitle').textContent =
    cfg ? ('编辑：' + (cfg.name || cfg.id)) : '新建配置';
  const idEl = document.getElementById('fpId');
  idEl.value = cfg ? (cfg.id || '') : '';
  idEl.disabled = !!cfg;
  document.getElementById('fpName').value = cfg ? (cfg.name || '') : '';
  document.getElementById('fpUser').value = cfg ? (cfg.user || '') : '';
  document.getElementById('fpPersonKey').value = cfg ? (cfg.person_key || '') : '';
  document.getElementById('fpWatchDir').value = cfg ? (cfg.watch_dir || '') : '';
  document.getElementById('fpExts').value =
    cfg ? (cfg.watch_exts || '.csv,.txt,.log,.dat') : '.csv,.txt,.log,.dat';
  document.getElementById('fpFileMode').value = cfg ? (cfg.file_mode || 'delete') : 'delete';
  document.getElementById('fpEnabled').value = cfg ? String(cfg.enabled ? 1 : 0) : '1';
  document.getElementById('fpSubwayFile').value = cfg ? (cfg.subway_file || '') : '';
  if (typeof fpRenderSubwayFiles === 'function') fpRenderSubwayFiles();
  document.getElementById('fpTransportMode').value = cfg ? (cfg.transport_mode || 'segment') : 'segment';
  // 三种来源可同时启用：按已有字段回显勾选状态
  const src = cfg ? (cfg.source_type || 'file') : 'file';
  document.getElementById('fpSrcFile').checked = cfg ? (!!cfg.watch_dir || src === 'file') : true;
  document.getElementById('fpSrcPost').checked = cfg ? (!!cfg.allow_post || src === 'post') : false;
  document.getElementById('fpSrcEntity').checked = cfg ? (!!cfg.entity_id || src === 'entity') : false;
  document.getElementById('fpEntityId').value = cfg ? (cfg.entity_id || '') : '';
  document.getElementById('fpMinInterval').value = cfg ? (cfg.min_interval_sec != null ? cfg.min_interval_sec : 10) : 10;
  document.getElementById('fpMinDistance').value = cfg ? (cfg.min_distance_m != null ? cfg.min_distance_m : 100) : 100;
  document.getElementById('fpFilterMode').value = cfg ? (cfg.filter_mode || 'and') : 'and';
  document.getElementById('fpImportMode').value = cfg ? (cfg.import_mode || 'append') : 'append';
  fpToggleSourceFields();
  document.getElementById('fpEditorHint').textContent = '';
  const titleEl = document.getElementById('fpEditorTitle');
  box.style.display = '';
  const createBtn = document.getElementById('fpCreateToggle');
  if (createBtn) createBtn.textContent = '✕ 收起添加';
  HdsModal.open({
    titleEl: titleEl, width: 840, nodes: [box],
    onClose: function () {
      box.style.display = 'none';
      const b = document.getElementById('fpCreateToggle');
      if (b) b.textContent = '➕ 新建配置';
    },
  });
}

function fpToggleSourceFields() {
  const on = {
    file: !!((document.getElementById('fpSrcFile') || {}).checked),
    post: !!((document.getElementById('fpSrcPost') || {}).checked),
    entity: !!((document.getElementById('fpSrcEntity') || {}).checked),
  };
  document.querySelectorAll('#fpEditor [data-fp-src]').forEach(function (el) {
    el.style.display = on[el.getAttribute('data-fp-src')] ? '' : 'none';
  });
  if (on.entity) fpLoadEntityOptions();
}

let _fpEntityOptionsLoaded = false;

async function fpLoadEntityOptions() {
  if (_fpEntityOptionsLoaded) return;
  _fpEntityOptionsLoaded = true;
  const list = document.getElementById('fpEntityOptions');
  if (!list) return;
  try {
    const resp = await fetch(FP_ENTITIES_API);
    const json = await resp.json();
    if (!json.success) { _fpEntityOptionsLoaded = false; return; }
    list.innerHTML = (json.items || []).map(function (it) {
      const label = (it.name && it.name !== it.entity_id)
        ? it.name + '（' + it.entity_id + '）'
        : it.entity_id;
      return '<option value="' + escAttr(it.entity_id) + '">' + escHtml(label) + '</option>';
    }).join('');
  } catch (e) {
    _fpEntityOptionsLoaded = false;
  }
}

const FP_ENTITIES_API = '/api/ha_data_store/footprint/entities';

function fpToggleEditor() {
  const box = document.getElementById('fpEditor');
  if (box && HdsModal.hasNode(box)) { HdsModal.close(); return; }
  fpOpenEditor();
}
function fpOpenEditor() { fpShowEditor(null); }
function fpCloseEditor() {
  const box = document.getElementById('fpEditor');
  if (box && HdsModal.hasNode(box)) { HdsModal.close(); return; }
  if (box) box.style.display = 'none';
  const btn = document.getElementById('fpCreateToggle');
  if (btn) btn.textContent = '➕ 新建配置';
}
function fpEdit(id) {
  const cfg = fpConfigs.find(function (c) { return c.id === id; });
  if (cfg) fpShowEditor(cfg);
}

async function fpLoadConfigs() {
  const wrap = document.getElementById('fpListWrap');
  if (wrap) wrap.innerHTML = '<div class="hint">加载中...</div>';
  try {
    const resp = await fetch(FP_API + '/configs');
    const json = await resp.json();
    if (!json.success) {
      if (wrap) wrap.innerHTML = '<div class="hint">加载失败：' + escHtml(json.error || '') + '</div>';
      return;
    }
    fpConfigs = json.configs || [];
    fpSetBadge(fpConfigs.length);
    fpRenderList();
    const hint = document.getElementById('fpListHint');
    if (hint) {
      hint.textContent = '共 ' + fpConfigs.length + ' 个配置 · 查询日期实体当前值：'
        + (json.query_date || '-');
    }
    fpLoadUserStats();
    fpLoadBackfillPersons();
    fpLoadBackfillJobs();
    fpLoadMaintSetting();
    fpLoadRegionStatus();
    fpSwitchMaintTab('repair');
  } catch (e) {
    if (wrap) wrap.innerHTML = '<div class="hint">加载失败：' + escHtml(String(e)) + '</div>';
  }
}

async function fpLoadUserStats() {
  // 用户统计已合并进「👣 一生足迹」配置表，这里只取数据供天数/总里程列使用
  try {
    const resp = await fetch(FP_API + '/users');
    const json = await resp.json();
    if (!json.success) return;
    fpUserStats = json.items || [];
    if (fpConfigs.length) fpRenderList();
    fpLoadBackfillPersons();
  } catch (e) { /* 统计不阻断配置表 */ }
}

function fpPostUrl(c) {
  const base = window.location.origin + '/api/ha_data_store/footprint/points';
  // 与个人账单同口径：token 在路径中绑定配置与 user，另需全局 API Key
  if (c && c.post_token) return base + '/' + encodeURIComponent(c.post_token) + '?key=<你的key>';
  return base + '?user=' + encodeURIComponent((c && c.user) || '') + '&key=<你的key>';
}
async function fpRotateToken(id) {
  if (!await HdsDialog.confirm('重置该配置的 POST token？旧上报地址会立即失效。')) return;
  try {
    const resp = await fetch(FP_API + '/configs', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'rotate_token', id: id }),
    });
    const json = await resp.json();
    showToast(json.success ? 'POST token 已重置' : ('失败: ' + (json.error || '')), !!json.success);
    if (json.success) fpLoadConfigs();
  } catch (e) { showToast('请求失败', false); }
}
function fpToggleDetail(id) {
  fpExpandedId = (fpExpandedId === id) ? '' : id;
  fpRenderList();
}
function fpDetailHTML(c) {
  const id = escAttr(c.id);
  const src = c.source_type || 'file';
  const srcNames = [];
  if (c.watch_dir) srcNames.push('📂 文件扫描');
  if (c.allow_post) srcNames.push('📤 POST 上报');
  if (c.entity_id) srcNames.push('📡 实体监听');
  const user = c.user || '';
  const url = fpPostUrl(c);
  // ts 只接受秒/毫秒时间戳，日期字符串必须放 time 字段
  const sample = c.post_token
    ? '{"points":[{"time":"2026-12-25 10:00:00","lon":108.94,"lat":34.34,"alt":410,"acc":10}]}'
    : '{"points":[{"user":"' + user + '","time":"2026-12-25 10:00:00","lon":108.94,"lat":34.34,"alt":410,"acc":10}]}';
  let h = '<div class="fp-detail">'
    + '<div class="fp-detail-title">🔎 <b>' + escHtml(c.name || c.id) + '</b> <span class="hint">'
    + escHtml(c.id) + ' · user=' + escHtml(user || '-') + '</span></div>'
    + '<div class="fp-detail-grid">'
    + '<div><span>数据来源</span><b>' + (srcNames.length ? escHtml(srcNames.join(' + ')) : escHtml(src)) + '</b></div>'
    + '<div><span>POST 权限</span><b>' + (c.allow_post ? '<span class="badge badge-online">允许</span>' : '<span class="badge badge-offline">禁止</span>') + '</b></div>'
    + '<div><span>配置状态</span><b>' + (c.enabled ? '<span class="badge badge-online">启用</span>' : '<span class="badge badge-offline">停用</span>') + '</b></div>'
    + (c.watch_dir ? '<div><span>文件处理</span><b>' + escHtml(c.file_mode || 'delete') + '</b></div>' : '')
    + (c.entity_id ? '<div><span>写入条件</span><b>' + escHtml(c.filter_mode || 'and') + '</b></div>' : '')
    + '</div>';
  if (src === 'file' || c.watch_dir) {
    h += '<div class="fp-detail-line"><span>监控目录</span><code>' + escHtml(c.watch_dir || '未配置')
      + '</code> <span class="hint">扩展名 ' + escHtml(c.watch_exts || '-') + '</span></div>';
  }
  if (src === 'entity' || c.entity_id) {
    h += '<div class="fp-detail-line"><span>监听实体</span><code>' + escHtml(c.entity_id || '未配置')
      + '</code> <span class="hint">最小间隔 ' + (c.min_interval_sec || 10) + 's · 最小距离 ' + (c.min_distance_m || 100) + 'm</span></div>';
  }
  if (c.allow_post || src === 'post') {
    h += '<div class="fp-detail-line"><span>POST 提交地址</span><code>' + escHtml(url) + '</code>'
      + '<button type="button" class="btn-accent" style="font-size:11px;padding:2px 8px" '
      + 'onclick="event.stopPropagation();commCopy(\'' + escJsAttr(url) + '\')">📋 复制地址</button>'
      + '<button type="button" class="btn-accent" style="font-size:11px;padding:2px 8px" '
      + 'onclick="event.stopPropagation();fpRotateToken(\'' + id + '\')">🔄 重置 token</button></div>'
      + (c.post_token ? '<div class="fp-detail-line"><span>上报 token</span><code>'
        + escHtml(c.post_token) + '</code><button type="button" class="btn-accent" '
        + 'style="font-size:11px;padding:2px 8px" onclick="event.stopPropagation();commCopy(\''
        + escJsAttr(c.post_token) + '\')">📋 复制 token</button></div>' : '')
      + '<div class="fp-detail-line"><span>请求体示例</span><code>' + escHtml(sample) + '</code>'
      + '<button type="button" class="btn-accent" style="font-size:11px;padding:2px 8px" '
      + 'onclick="event.stopPropagation();commCopy(\'' + escJsAttr(sample) + '\')">📋 复制示例</button></div>'
      + '<div class="hint" style="margin-top:4px">把 <code>&lt;你的key&gt;</code> 替换为自己配置好权限的 API Key 即可上报；'
      + '支持单点对象或 <code>{"points":[...]}</code> 批量提交，单次 ≤1000 点。'
      + '<code>time</code>（或秒级 <code>ts</code>）、<code>lon</code>、<code>lat</code> 必填，'
      + '<code>alt</code>（海拔）、<code>acc</code>（定位误差）可选。</div>';
  }
  if (c.last_error && c.last_error !== '未配置监控目录') {
    h += '<div class="fp-detail-line" style="color:#e6a23c"><span>最近错误</span>' + escHtml(c.last_error) + '</div>';
  }
  return h + '</div>';
}
function fpRenderList() {
  const wrap = document.getElementById('fpListWrap');
  if (!wrap) return;
  if (!fpConfigs.length) {
    wrap.innerHTML = '<div class="empty">还没有配置，点「➕ 新建配置」创建（每个配置 = 一个人）</div>';
    return;
  }
  let html = '<div class="table-wrap"><table><thead><tr>'
    + '<th style="width:12%">id / 名称</th><th style="width:7%">user</th>'
    + '<th style="width:17%">数据来源 / 监控目录</th><th style="width:5%">处理</th>'
    + '<th style="width:5%">POST</th><th style="width:5%">状态</th>'
    + '<th style="width:7%">点数</th><th style="width:5%">天数</th><th style="width:8%">总里程</th>'
    + '<th style="width:7%">首日</th><th style="width:7%">末日</th>'
    + '<th style="width:8%">最近扫描</th><th style="width:11%">操作</th>'
    + '</tr></thead><tbody>';
  fpConfigs.forEach(function (c) {
    const id = escAttr(c.id);
    const srcLabels = [];
    if (c.watch_dir) srcLabels.push('📂 文件');
    if (c.allow_post) srcLabels.push('📤 POST');
    if (c.entity_id) srcLabels.push('📡 实体');
    const srcBtnLabel = srcLabels.length ? srcLabels.join(' · ') : '未配置';
    // 「未配置监控目录」只是文件来源未启用，不是错误
    const lastErr = (c.last_error && c.last_error !== '未配置监控目录') ? c.last_error : '';
    const stat = fpUserStats.find(function (u) { return u.user === c.user; });
    const days = stat ? (stat.day_count || 0) : (c.day_count || 0);
    const dist = stat ? (Number(stat.distance_km || 0).toFixed(1) + ' km') : '-';
    html += '<tr class="fp-config-row' + (fpExpandedId === c.id ? ' active' : '') + '" '
      + 'onclick="fpToggleDetail(\'' + id + '\')" title="点击展开 / 收起提交地址等细节" style="cursor:pointer">'
      + '<td><b>' + escHtml(c.name || c.id) + '</b><br><span class="hint">' + escHtml(c.id) + '</span></td>'
      + '<td>' + escHtml(c.user || '-')
      + (c.user && fpUserStats.length
        && !fpUserStats.some(function (u) { return u.user === c.user && u.point_count > 0; })
        ? '<br><span style="font-size:12px;color:#e6a23c">⚠ 无点数据</span>' : '')
      + '</td>'
      + '<td style="word-break:break-all">'
      + '<button class="btn-accent" style="padding:2px 8px;font-size:11px" '
      + 'title="展开后显示：数据来源 / 提交地址等细节" '
      + 'onclick="event.stopPropagation();fpToggleDetail(\'' + id + '\')">'
      + escHtml(srcBtnLabel) + ' ' + (fpExpandedId === c.id ? '▼' : '▲') + '</button>'
      + (c.watch_dir ? '<br><code>' + escHtml(c.watch_dir) + '</code>' : '')
      + (lastErr ? '<br><span style="color:#e6a23c;font-size:12px">' + escHtml(lastErr) + '</span>' : '')
      + '</td>'
      + '<td style="font-size:12px">' + (c.watch_dir ? escHtml(c.file_mode || 'delete') : '-') + '</td>'
      + '<td><span class="badge ' + (c.allow_post ? 'badge-online' : 'badge-offline') + '">'
      + (c.allow_post ? '允许' : '禁止') + '</span></td>'
      + '<td><span class="badge ' + (c.enabled ? 'badge-online' : 'badge-offline') + '">'
      + (c.enabled ? '启用' : '停用') + '</span></td>'
      + '<td>' + (c.point_count || 0) + '</td>'
      + '<td>' + days + '</td>'
      + '<td>' + escHtml(dist) + '</td>'
      + '<td style="font-size:12px">' + escHtml(c.first_date || '-') + '</td>'
      + '<td style="font-size:12px">' + escHtml(c.last_date || '-') + '</td>'
      + '<td style="font-size:12px">' + escHtml(c.last_scan_at || '-') + '</td>'
      + '<td onclick="event.stopPropagation()">'
      + '<button class="btn-accent" style="padding:2px 8px;font-size:12px" onclick="fpEdit(\'' + id + '\')">✎ 编辑</button> '
      + (c.watch_dir ? '<button class="btn-accent" style="padding:2px 8px;font-size:12px" onclick="fpScan(\'' + id + '\')">📥 扫描</button> ' : '')
      + '<button class="btn-accent" style="padding:2px 8px;font-size:12px;background:#c0392b;border-color:#c0392b;color:#fff" onclick="fpDelete(\'' + id + '\')">🗑 删除</button>'
      + '</td></tr>';
    if (fpExpandedId === c.id) {
      html += '<tr class="fp-detail-row"><td colspan="13">' + fpDetailHTML(c) + '</td></tr>';
    }
  });
  wrap.innerHTML = html + '</tbody></table></div>';
}

async function fpSave() {
  const hint = document.getElementById('fpEditorHint');
  const val = (id) => (document.getElementById(id) || {}).value || '';
  const srcFile = !!((document.getElementById('fpSrcFile') || {}).checked);
  const srcPost = !!((document.getElementById('fpSrcPost') || {}).checked);
  const srcEntity = !!((document.getElementById('fpSrcEntity') || {}).checked);
  const body = {
    id: val('fpId').trim(),
    name: val('fpName').trim(),
    user: val('fpUser').trim(),
    person_key: val('fpPersonKey').trim(),
    // 三种来源可同时存在：未勾选的来源字段清空，避免残留生效
    watch_dir: srcFile ? val('fpWatchDir').trim() : '',
    watch_exts: srcFile ? val('fpExts').trim() : '',
    file_mode: val('fpFileMode'),
    enabled: val('fpEnabled') === '1',
    allow_post: srcPost,
    subway_file: val('fpSubwayFile').trim(),
    transport_mode: val('fpTransportMode'),
    source_type: srcFile ? 'file' : (srcPost ? 'post' : 'entity'),
    entity_id: srcEntity ? val('fpEntityId').trim() : '',
    min_interval_sec: parseInt(val('fpMinInterval'), 10) || 10,
    min_distance_m: parseInt(val('fpMinDistance'), 10) || 100,
    filter_mode: val('fpFilterMode'),
    import_mode: val('fpImportMode'),
  };
  if (!body.id || !body.user) {
    if (hint) hint.textContent = 'id 与 user 必填';
    return;
  }
  if (hint) hint.textContent = '保存中...';
  try {
    const resp = await fetch(FP_API + '/configs', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    if (!resp.ok) {
      if (hint) hint.textContent = '保存失败：HTTP ' + resp.status;
      return;
    }
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '保存失败：' + (json.error || resp.status);
      return;
    }
    if (hint) hint.textContent = '已保存';
    fpCloseEditor();
    fpLoadConfigs();
  } catch (e) {
    if (hint) hint.textContent = '保存失败：' + e;
  }
}

async function fpDelete(id) {
  if (!await HdsDialog.confirm('删除配置 ' + id + '？（默认保留已采集的数据）')) return;
  try {
    const resp = await fetch(FP_API + '/configs?id=' + encodeURIComponent(id) + '&keep_data=1',
      { method: 'DELETE' });
    const json = await resp.json();
    if (!json.success) { HdsDialog.alert('删除失败：' + (json.error || resp.status)); return; }
    fpLoadConfigs();
  } catch (e) { HdsDialog.alert('删除失败：' + e); }
}

async function fpScan(id) {
  const hint = document.getElementById('fpListHint');
  if (hint) hint.textContent = '扫描中...';
  try {
    const body = id ? { config_id: id } : {};
    const resp = await fetch(FP_API + '/import', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const json = await resp.json();
    if (hint) {
      hint.textContent = json.success
        ? ('扫描完成：文件 ' + (json.files || 0) + ' 个，新增 ' + (json.imported || 0)
           + ' 点，重复 ' + (json.duplicates || 0) + '，跳过 ' + (json.skipped || 0)
           + (json.errors && json.errors.length ? '，错误：' + json.errors.join('; ') : ''))
        : ('扫描失败：' + (json.error || resp.status));
    }
    fpLoadConfigs();
  } catch (e) {
    if (hint) hint.textContent = '扫描失败：' + e;
  }
}

function fpScanAll() { return fpScan(null); }

function fpToggleFiles(force) {
  const sec = document.getElementById('fpFilesSection');
  if (!sec) return;
  const willOpen = (force === undefined)
    ? !(typeof HdsModal !== 'undefined' && HdsModal && HdsModal.hasNode(sec))
    : !!force;
  toggleCreateSection('fpFilesSection', 'fpFilesToggle', '📜 导入记录', '✕ 收起记录', '', force);
  if (willOpen) fpLoadFiles();
}

async function fpLoadFiles() {
  const wrap = document.getElementById('fpFilesWrap');
  if (wrap) wrap.innerHTML = '<div class="hint">加载中...</div>';
  try {
    const resp = await fetch(FP_API + '/files?limit=100');
    const json = await resp.json();
    if (!json.success) {
      if (wrap) wrap.innerHTML = '<div class="hint">加载失败：' + escHtml(json.error || '') + '</div>';
      return;
    }
    const files = json.files || [];
    if (!files.length) {
      if (wrap) wrap.innerHTML = '<div class="empty">还没有导入记录</div>';
      return;
    }
    let html = '<div class="table-wrap"><table><thead><tr>'
      + '<th style="width:10%">配置</th><th style="width:34%">文件</th>'
      + '<th style="width:8%">大小</th><th style="width:8%">新增</th>'
      + '<th style="width:8%">重复</th><th style="width:8%">跳过</th>'
      + '<th style="width:24%">处理时间 / 错误</th></tr></thead><tbody>';
    files.forEach(function (f) {
      html += '<tr><td>' + escHtml(f.config_id) + '</td>'
        + '<td style="word-break:break-all"><code>' + escHtml(f.rel_path) + '</code></td>'
        + '<td>' + (f.size || 0) + '</td><td>' + (f.imported || 0) + '</td>'
        + '<td>' + (f.duplicates || 0) + '</td><td>' + (f.skipped || 0) + '</td>'
        + '<td style="font-size:12px">' + escHtml(f.processed_at || '-')
        + (f.error ? '<br><span style="color:#e6a23c">' + escHtml(f.error) + '</span>' : '')
        + '</td></tr>';
    });
    wrap.innerHTML = html + '</tbody></table></div>';
  } catch (e) {
    if (wrap) wrap.innerHTML = '<div class="hint">加载失败：' + escHtml(String(e)) + '</div>';
  }
}

function fpCityChanged() {
  const sel = document.getElementById('fpCitySelect');
  const box = document.getElementById('fpCityBbox');
  if (!sel || !box) return;
  const opt = sel.options[sel.selectedIndex];
  const bbox = opt ? (opt.getAttribute('data-bbox') + '') : '';
  if (bbox) box.value = bbox;
}

function fpGenOverpassLink() {
  const sel = document.getElementById('fpCitySelect');
  const box = document.getElementById('fpCityBbox');
  const out = document.getElementById('fpOverpassLink');
  if (!sel || !box || !out) return;
  const city = sel.value + '';
  let bbox = (box.value + '').trim();
  if (!bbox) {
    const opt = sel.options[sel.selectedIndex];
    bbox = opt ? (opt.getAttribute('data-bbox') + '') : '';
  }
  if (!bbox) { showToast('请选择城市或填写 bbox', false); return; }
  const q = '[out:json][timeout:300];\n'
    + '(\n'
    + '  relation["route"="subway"](' + bbox + ');\n'
    + '  node["station"="subway"](' + bbox + ');\n'
    + ');\n'
    + 'out body geom;';
  const url = 'https://overpass-turbo.eu/?Q=' + encodeURIComponent(q) + '&R';
  const fname = (city ? city : '城市') + '地铁.geojson';
  out.innerHTML = '<a href="' + url + '" target="_blank" rel="noopener" style="color:var(--accent);font-weight:600">'
    + '🔗 点击打开 Overpass Turbo（运行 → 导出 → GeoJSON）</a><br>'
    + '保存为 <code>' + escHtml(fname) + '</code>，放到 <code>config/data/' + escHtml(fname) + '</code><br>'
    + '或在该配置的「地铁补全数据文件」填 <code>/config/data/' + escHtml(fname) + '</code>';
}

async function fpImportOverpass() {
  const hint = document.getElementById('fpImportHint');
  const fileEl = document.getElementById('fpOverpassFile');
  const cityEl = document.getElementById('fpImportCity');
  if (!hint || !fileEl || !cityEl) return;
  const files = fileEl.files;
  if (!files || files.length === 0) { hint.textContent = '请先选择 GeoJSON 文件'; return; }
  const file = files[0];
  if (file.size > 8 * 1024 * 1024) { hint.textContent = '文件太大（超过 8MB），请只导出需要的范围'; return; }
  hint.textContent = '解析中…';
  let fc;
  try {
    fc = JSON.parse(await file.text());
  } catch (e) {
    hint.textContent = '不是合法 JSON：' + e;
    return;
  }
  let city = (cityEl.value + '').trim();
  if (!city) city = '城市';
  hint.textContent = '转换中…';
  try {
    const resp = await fetch('/api/ha_data_store/footprint/subway/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ city: city, data: fc }),
    });
    const json = await resp.json();
    if (!json.success) { hint.textContent = '导入失败：' + (json.error || resp.status); return; }
    hint.innerHTML = '✅ 已转换：' + json.lines + ' 条线 / ' + json.stations + ' 站 / ' + json.km + ' km<br>'
      + '保存到 <code>' + escHtml(json.path) + '</code><br>'
      + '在该配置的「地铁补全数据文件」填 <code>' + escHtml(json.path) + '</code> 即可使用';
  } catch (e) {
    hint.textContent = '导入失败：' + e;
  }
}

// 地铁补全数据文件列表（隐藏输入 #fpSubwayFile 存换行分隔路径，界面展示为列表）
function fpSubwayFilesList() {
  const el = document.getElementById('fpSubwayFile');
  const raw = el ? String(el.value || '') : '';
  return raw.split(/[\n,]+/).map(function(s) { return s.trim(); }).filter(Boolean);
}

function fpRenderSubwayFiles() {
  const box = document.getElementById('fpSubwayFileList');
  if (!box) return;
  const list = fpSubwayFilesList();
  if (!list.length) {
    box.innerHTML = '<div class="hint" style="margin:0">留空 = 内置 data/西安地铁.geojson</div>';
    return;
  }
  box.innerHTML = list.map(function(p) {
    const name = p.split(/[\\/]/).pop() || p;
    return '<div class="fp-file-item">'
      + '<span class="fp-file-name" title="' + escAttr(p) + '">📄 ' + escHtml(name) + '</span>'
      + '<span class="fp-file-path" title="' + escAttr(p) + '">' + escHtml(p) + '</span>'
      + '<button type="button" class="fp-file-rm" title="移除" onclick="fpRemoveSubwayFile(\'' + escJsAttr(p) + '\')">✕</button>'
      + '</div>';
  }).join('');
}

function fpRemoveSubwayFile(path) {
  const el = document.getElementById('fpSubwayFile');
  if (!el) return;
  const left = fpSubwayFilesList().filter(function(x) { return x !== path; });
  el.value = left.join('\n');
  fpRenderSubwayFiles();
}

// 浏览选择地铁补全文件（可多选，追加到列表，隐藏输入用换行分隔）
function fpPickSubwayFiles() {
  if (typeof pickPath === 'function') {
    pickPath('fpSubwayFile', {
      mode: 'file', multi: true, exts: ['geojson', 'json'],
      onChange: fpRenderSubwayFiles,
    });
  } else {
    showToast('当前页面不支持文件浏览选择', false);
  }
}

async function fpCheckSubwayFiles() {
  const el = document.getElementById('fpSubwayFile');
  const hint = document.getElementById('fpSubwayCheckHint');
  if (!el || !hint) return;
  const raw = (el.value + '').trim();
  const paths = [];
  if (raw) {
    const parts = raw.split(/[,;\n]+/);
    for (let i = 0; i < parts.length; i++) {
      const one = parts[i].trim();
      if (one) paths.push(one);
    }
  }
  if (paths.length === 0) {
    hint.innerHTML = '留空 = 使用内置 <code>data/西安地铁.geojson</code>';
    return;
  }
  hint.textContent = '检查中…';
  try {
    const resp = await fetch('/api/ha_data_store/footprint/subway/check', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths: paths }),
    });
    const json = await resp.json();
    if (!json.success) { hint.textContent = '检查失败：' + (json.error || resp.status); return; }
    const items = json.items || [];
    const rows = [];
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      if (it.ok) {
        rows.push('✅ <code>' + escHtml(it.path) + '</code>：' + it.lines + ' 线 / ' + it.stations + ' 站');
      } else {
        rows.push('❌ <code>' + escHtml(it.path) + '</code>：' + escHtml(it.error || '不可用'));
      }
    }
    hint.innerHTML = rows.join('<br>');
  } catch (e) {
    hint.textContent = '检查失败：' + e;
  }
}

function _fpEl(id) {
  return document.getElementById(id);
}

async function fpLoadBackfillPersons() {
  const source = new Set();
  const target = new Set();
  (fpConfigs || []).forEach(c => {
    const p = String((c && (c.person_key || c.user)) || '').trim();
    if (p) { source.add(p); target.add(p); }
  });
  (fpUserStats || []).forEach(u => {
    const p = String((u && (u.person_key || u.user)) || '').trim();
    if (p) { source.add(p); target.add(p); }
  });
  try {
    const j = await HdsBoot.fetchJSON('/api/ha_data_store/ph/users');
    ((j && j.users) || []).forEach(u => {
      const p = String((u && u.person_key) || '').trim();
      if (p) target.add(p);
    });
  } catch (e) { /* 健康用户拿不到不影响回填 */ }
  const fill = (id, names) => {
    const el = _fpEl(id);
    if (!el) return;
    const selected = new Set(Array.from(el.selectedOptions || []).map(o => o.value));
    el.innerHTML = '';
    Array.from(names).sort().forEach(name => {
      const opt = document.createElement('option');
      opt.value = name;
      opt.textContent = name;
      if (selected.has(name)) opt.selected = true;
      el.appendChild(opt);
    });
  };
  fill('fpBackfillSource', source);
  fill('fpBackfillTargetPerson', target);
  _fpRenderPersonPicker('fpBackfillSource', 'fpBackfillSourcePicker');
  _fpRenderPersonPicker('fpBackfillTargetPerson', 'fpBackfillTargetPersonPicker');
  fpBackfillModeChanged();
}

function _fpRenderPersonPicker(selectId, pickerId) {
  const sel = _fpEl(selectId);
  const box = _fpEl(pickerId);
  if (!sel || !box) return;
  const selected = new Set(Array.from(sel.selectedOptions || []).map(o => o.value));
  const names = Array.from(sel.options || []).map(o => o.value);
  if (!names.length) {
    box.innerHTML = '<span class="fp-person-empty">暂无人员（不选=全部）</span>';
    return;
  }
  let html = '';
  names.forEach(name => {
    const on = selected.has(name);
    html += '<label class="fp-person-chip' + (on ? ' on' : '') + '">'
      + '<input type="checkbox" value="' + escAttr(name) + '"' + (on ? ' checked' : '') + '> '
      + escHtml(name) + '</label>';
  });
  html += '<button type="button" class="fp-person-all" '
    + 'onclick="_fpPersonClear(\'' + escJsAttr(selectId) + '\',\'' + escJsAttr(pickerId) + '\')">全部</button>';
  box.innerHTML = html;
  box.querySelectorAll('input[type="checkbox"]').forEach(cb => {
    cb.addEventListener('change', () => {
      const opt = Array.from(sel.options).find(o => o.value === cb.value);
      if (opt) opt.selected = cb.checked;
      if (cb.parentElement) cb.parentElement.classList.toggle('on', cb.checked);
    });
  });
}

function _fpPersonClear(selectId, pickerId) {
  const sel = _fpEl(selectId);
  if (!sel) return;
  Array.from(sel.options).forEach(o => { o.selected = false; });
  _fpRenderPersonPicker(selectId, pickerId);
}

function _fpSelectedValues(id) {
  const el = _fpEl(id);
  if (!el) return [];
  return Array.from(el.selectedOptions || []).map(o => o.value).filter(Boolean);
}

function fpBackfillModeChanged() {
  const any = ((_fpEl('fpBackfillMatchMode') || {}).value || '') === 'any';
  const cb = _fpEl('fpBackfillIncludeUnassigned');
  if (!cb) return;
  cb.disabled = !any;
  if (!any) cb.checked = false;
}

function _fpDateStr(d) {
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}

function fpBackfillQuickRange(preset) {
  const end = new Date();
  end.setHours(0, 0, 0, 0);
  const start = new Date(end.getTime());
  if (preset === '2d') start.setDate(start.getDate() - 1);
  else if (preset === '7d') start.setDate(start.getDate() - 6);
  else if (preset === '1m') start.setDate(start.getDate() - 29);
  else if (preset === 'month') start.setFullYear(end.getFullYear(), end.getMonth(), 1);
  else if (preset === 'year') start.setFullYear(end.getFullYear(), 0, 1);
  const sEl = _fpEl('fpBackfillStart');
  const eEl = _fpEl('fpBackfillEnd');
  if (preset === 'clear') {
    if (sEl) sEl.value = '';
    if (eEl) eEl.value = '';
    return;
  }
  if (sEl) sEl.value = _fpDateStr(start);
  if (eEl) eEl.value = _fpDateStr(end);
}

async function fpBackfillCoords(preview) {
  const hint = _fpEl('fpBackfillHint');
  const mEl = _fpEl('fpBackfillMode');
  const sEl = _fpEl('fpBackfillStart');
  const eEl = _fpEl('fpBackfillEnd');
  const mode = mEl ? mEl.value : 'missing';
  const start = sEl ? sEl.value : '';
  const end = eEl ? eEl.value : '';
  const win = 300;   // 时间窗口已废弃，保留接口默认值
  const targetTypes = [];
  if ((_fpEl('fpBackfillTypeComm') || {}).checked) targetTypes.push('comm');
  if ((_fpEl('fpBackfillTypeBill') || {}).checked) targetTypes.push('bill');
  if ((_fpEl('fpBackfillTypeHealth') || {}).checked) targetTypes.push('health');
  if (!targetTypes.length) {
    if (hint) hint.textContent = '请至少勾选一个目标类型';
    return;
  }
  const sourcePersons = _fpSelectedValues('fpBackfillSource');
  const targetPersons = _fpSelectedValues('fpBackfillTargetPerson');
  const matchMode = (_fpEl('fpBackfillMatchMode') || {}).value || 'same_first';
  const includeUnassigned = !!((_fpEl('fpBackfillIncludeUnassigned') || {}).checked);
  const target = targetTypes.length === 3 ? 'all' : 'both';
  if (!preview) {
    const summary = [
      '来源：' + (sourcePersons.length ? sourcePersons.join('、') : '全部足迹'),
      '目标：' + targetTypes.join(' / '),
      '目标人：' + (targetPersons.length ? targetPersons.join('、') : '全部'),
      '匹配：' + matchMode,
    ].join('；');
    if (!await HdsDialog.confirm('确认执行回填？\n' + summary)) return;
  }
  if (hint) hint.textContent = preview ? '预览中…' : '回填中…';
  try {
    const resp = await fetch('/api/ha_data_store/footprint/backfill_coords', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        target: target,
        target_types: targetTypes,
        mode: mode,
        start: start,
        end: end,
        window: win,
        source_persons: sourcePersons,
        target_persons: targetPersons,
        match_mode: matchMode,
        include_unassigned: includeUnassigned,
        preview: !!preview,
      }),
    });
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '失败：' + (json.error ? json.error : resp.status);
      return;
    }
    const parts = [];
    const c = json.comm ? json.comm : null;
    const b = json.bill ? json.bill : null;
    if (c && c.scanned !== undefined) {
      parts.push('通讯 ' + c.matched + '/' + c.scanned + ' 命中');
    }
    if (c && c.admin && c.admin.filled) {
      parts.push('通讯省市县 +' + c.admin.filled);
    }
    if (b && b.scanned !== undefined) {
      parts.push('账单 ' + b.matched + '/' + b.scanned + ' 命中');
    }
    if (b && b.admin && b.admin.filled) {
      parts.push('账单省市 +' + b.admin.filled);
    }
    const h = json.health ? json.health : null;
    if (h && h.scanned !== undefined) {
      parts.push('健康 ' + h.matched + '/' + h.scanned + ' 命中');
    }
    if (json.job_id) parts.push('任务 #' + json.job_id);
    if (hint) hint.textContent = (preview ? '预览：' : '✅ ') + parts.join(' · ');
    if (!preview) fpLoadBackfillJobs();
  } catch (e) {
    if (hint) hint.textContent = '失败：' + e;
  }
}

let fpBackfillJobsOpen = false;

function fpToggleBackfillJobs() {
  fpBackfillJobsOpen = !fpBackfillJobsOpen;
  const box = _fpEl('fpBackfillJobs');
  if (box) box.style.display = fpBackfillJobsOpen ? '' : 'none';
  const arrow = _fpEl('fpBackfillJobsArrow');
  if (arrow) arrow.textContent = fpBackfillJobsOpen ? '▲' : '▼';
}

async function fpLoadBackfillJobs() {
  const box = _fpEl('fpBackfillJobs');
  if (!box) return;
  const setCount = (n) => {
    const el = _fpEl('fpBackfillJobsCount');
    if (el) el.textContent = String(n);
    const arrow = _fpEl('fpBackfillJobsArrow');
    if (arrow) arrow.textContent = fpBackfillJobsOpen ? '▲' : '▼';
    box.style.display = fpBackfillJobsOpen ? '' : 'none';
  };
  try {
    const resp = await fetch('/api/ha_data_store/footprint/backfill/jobs?limit=200');
    const json = await resp.json();
    if (!json.success) {
      setCount(0);
      box.innerHTML = '<div class="hint">任务加载失败：' + escHtml(json.error || '') + '</div>';
      return;
    }
    const jobs = json.jobs || [];
    setCount(jobs.length);
    if (!jobs.length) {
      box.innerHTML = '<div class="hint">暂无回填任务</div>';
      return;
    }
    let h = '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
      + '<th>#</th><th>时间</th><th>来源</th><th>目标</th><th>模式</th><th>结果</th><th>状态</th><th>操作</th>'
      + '</tr></thead><tbody>';
    jobs.forEach(j => {
      const src = Array.isArray(j.source_persons) && j.source_persons.length ? j.source_persons.join('、') : '全部';
      const tgt = (Array.isArray(j.target_types) ? j.target_types : []).join('/')
        + (Array.isArray(j.target_persons) && j.target_persons.length ? '：' + j.target_persons.join('、') : '：全部');
      const cnt = j.counts_json || {};
      const c = cnt.comm || {};
      const b = cnt.bill || {};
      const hh = cnt.health || {};
      const result = '通讯 ' + (c.matched || 0) + ' · 账单 ' + (b.matched || 0)
        + ' · 健康 ' + (hh.matched || 0);
      const status = j.undone ? '已撤销' : (j.status || '');
      h += '<tr><td>' + j.id + '</td><td style="font-size:12px">' + escHtml(j.created_at || '')
        + '</td><td style="font-size:12px">' + escHtml(src)
        + '</td><td style="font-size:12px">' + escHtml(tgt)
        + '</td><td style="font-size:12px">' + escHtml(j.match_mode || '')
        + '</td><td style="font-size:12px">' + escHtml(result)
        + '</td><td style="font-size:12px">' + escHtml(status)
        + '</td><td><button class="btn-del" style="font-size:11px;padding:2px 8px" '
        + (j.undone ? 'disabled ' : '')
        + 'onclick="fpUndoBackfill(' + j.id + ')">撤销</button></td></tr>';
    });
    h += '</tbody></table></div>';
    box.innerHTML = h;
  } catch (e) {
    setCount(0);
    box.innerHTML = '<div class="hint">任务加载失败：' + escHtml(String(e)) + '</div>';
  }
}

async function fpUndoBackfill(jobId) {
  if (!await HdsDialog.confirm('撤销回填任务 #' + jobId + '？只会恢复仍保持本次结果的字段，已被后续修改的会跳过。')) return;
  const hint = _fpEl('fpBackfillHint');
  try {
    const resp = await fetch('/api/ha_data_store/footprint/backfill/undo', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_id: jobId }),
    });
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '撤销失败：' + (json.error || resp.status);
      return;
    }
    if (hint) hint.textContent = '已撤销 #' + jobId + '：恢复 ' + json.restored + ' 行，冲突跳过 ' + json.conflicts + ' 行';
    fpLoadBackfillJobs();
  } catch (e) {
    if (hint) hint.textContent = '撤销失败：' + e;
  }
}

function _fpSubU() {
  const el = document.getElementById('fpSubUser');
  return el ? String(el.value || '').trim() : '';
}

function _fpSubD() {
  const el = document.getElementById('fpSubDate');
  return el ? String(el.value || '').trim() : '';
}

function _fpSubHint(msg) {
  const el = document.getElementById('fpSubHint');
  if (el) el.textContent = msg;
}

async function fpSubCandidates() {
  const box = document.getElementById('fpSubList');
  const u = _fpSubU();
  _fpSubHint('检测中…');
  try {
    const resp = await fetch(FP_SUBWAY_API + '/candidates' + (u ? '?user=' + encodeURIComponent(u) : ''));
    const json = await resp.json();
    if (!json.success) { _fpSubHint('失败：' + (json.error || resp.status)); return; }
    const items = json.items || [];
    if (!items.length) {
      _fpSubHint('✅ 没有待补全的日期');
      if (box) box.innerHTML = '';
      return;
    }
    let html = '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
      + '<th>日期</th><th>段数</th><th>里程</th><th>起点 → 终点</th><th>操作</th>'
      + '</tr></thead><tbody>';
    items.forEach(function (it) {
      const day = escAttr(it.date);
      html += '<tr>'
        + '<td><b>' + escHtml(it.date) + '</b></td>'
        + '<td>' + (it.segments || 0) + '</td>'
        + '<td>' + (it.km || 0) + ' km</td>'
        + '<td style="font-size:12px">' + escHtml(it.from_station || '?')
        + ' → ' + escHtml(it.to_station || '?') + '</td>'
        + '<td><button class="btn-green" style="padding:2px 8px;font-size:12px" '
        + 'onclick="fpSubFillDay(\'' + day + '\')">补全</button> '
        + '<button class="btn-accent" style="padding:2px 8px;font-size:12px" '
        + 'onclick="fpSubIgnoreDay(\'' + day + '\')">忽略</button></td>'
        + '</tr>';
    });
    if (box) box.innerHTML = html + '</tbody></table></div>';
    _fpSubHint('共 ' + items.length + ' 天待补全');
  } catch (e) {
    _fpSubHint('失败：' + e);
  }
}

async function fpSubFillDay(day) {
  const u = _fpSubU();
  const d = day || _fpSubD();
  if (!u) { _fpSubHint('请先填 user'); return; }
  if (!d) { _fpSubHint('请先选日期'); return; }
  _fpSubHint('补全 ' + d + ' 中…');
  try {
    const resp = await fetch(FP_SUBWAY_API + '/fill', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user: u, dates: [d] }),
    });
    const json = await resp.json();
    if (!json.success) { _fpSubHint('失败：' + (json.error || resp.status)); return; }
    _fpSubHint('✅ ' + d + ' 补了 ' + (json.filled || 0) + ' 点 / ' + (json.km || 0) + ' km');
    fpSubCandidates();
  } catch (e) {
    _fpSubHint('失败：' + e);
  }
}

async function fpSubUndoDay(day) {
  const u = _fpSubU();
  const d = day || _fpSubD();
  if (!u) { _fpSubHint('请先填 user'); return; }
  if (!d) { _fpSubHint('请先选日期'); return; }
  if (!await HdsDialog.confirm('确定撤销 ' + d + ' 的地铁补全？（会删补点并恢复中间点）')) return;
  _fpSubHint('撤销 ' + d + ' 中…');
  try {
    const resp = await fetch(FP_SUBWAY_API + '/ignore', {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user: u, dates: [d] }),
    });
    const json = await resp.json();
    if (!json.success) { _fpSubHint('失败：' + (json.error || resp.status)); return; }
    _fpSubHint('✅ 撤销完成，删除 ' + (json.removed || 0) + ' 个补点');
    fpSubCandidates();
  } catch (e) {
    _fpSubHint('失败：' + e);
  }
}

async function fpSubIgnoreDay(day) {
  const u = _fpSubU();
  if (!u) { _fpSubHint('请先填 user'); return; }
  try {
    const resp = await fetch(FP_SUBWAY_API + '/ignore', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user: u, dates: [day], reason: 'manual' }),
    });
    const json = await resp.json();
    if (!json.success) { _fpSubHint('失败：' + (json.error || resp.status)); return; }
    _fpSubHint('已忽略 ' + day);
    fpSubCandidates();
  } catch (e) {
    _fpSubHint('失败：' + e);
  }
}

async function fpSubCheckFiles() {
  const paths = [];
  (fpConfigs || []).forEach(function (c) {
    const raw = String(c.subway_file || '').trim();
    if (!raw) return;
    raw.split(/[,;\n]+/).forEach(function (one) {
      const p = one.trim();
      if (p) paths.push(p);
    });
  });
  if (!paths.length) {
    _fpSubHint('所有配置都没填「地铁补全数据文件」（留空 = 内置数据，无需检查）');
    return;
  }
  _fpSubHint('检查 ' + paths.length + ' 个文件…');
  try {
    const resp = await fetch(FP_SUBWAY_API + '/check', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths: paths }),
    });
    const json = await resp.json();
    if (!json.success) { _fpSubHint('失败：' + (json.error || resp.status)); return; }
    const rows = (json.items || []).map(function (it) {
      return it.ok
        ? '✅ ' + escHtml(it.path) + '：' + escHtml(it.lines) + ' 线 / ' + escHtml(it.stations) + ' 站'
        : '❌ ' + escHtml(it.path) + '：' + escHtml(it.error || '不可用');
    });
    const box = document.getElementById('fpSubList');
    if (box) box.innerHTML = '<div class="hint" style="line-height:1.9">' + rows.join('<br>') + '</div>';
    _fpSubHint('检查完成');
  } catch (e) {
    _fpSubHint('失败：' + e);
  }
}

function fpPlacePresetChanged() {
  const sel = document.getElementById('fpPlacePreset');
  if (!sel) return;
  const v = sel.value;
  if (v === 'custom') return;
  const map = { fine: [80, 10, 2], std: [150, 20, 3], loose: [300, 30, 3] };
  const cfg = map[v] || map.std;
  const r = document.getElementById('fpPlaceRadius');
  const m = document.getElementById('fpPlaceMinMin');
  const n = document.getElementById('fpPlaceMinVisits');
  if (r) r.value = cfg[0];
  if (m) m.value = cfg[1];
  if (n) n.value = cfg[2];
}

async function fpRebuildPlaces() {
  const hint = document.getElementById('fpPlacesHint');
  const userEl = document.getElementById('fpPlaceUser');
  const daysEl = document.getElementById('fpPlaceDays');
  const user = userEl ? String(userEl.value || '').trim() : '';
  const days = daysEl ? (parseInt(daysEl.value, 10) || 180) : 180;
  const rEl = document.getElementById('fpPlaceRadius');
  const mEl = document.getElementById('fpPlaceMinMin');
  const nEl = document.getElementById('fpPlaceMinVisits');
  const radius = rEl ? (parseInt(rEl.value, 10) || 150) : 150;
  const minMin = mEl ? (parseInt(mEl.value, 10) || 20) : 20;
  const minVisits = nEl ? (parseInt(nEl.value, 10) || 3) : 3;
  if (hint) hint.textContent = '重建中…（' + days + ' 天 / ' + radius + ' 米 / '
    + minMin + ' 分 / ' + minVisits + ' 次）';
  try {
    const resp = await fetch(BASE_PATH + '/api/ha_data_store/footprint/places/rebuild', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        user: user, days: days,
        radius_m: radius, min_minutes: minMin, min_visits: minVisits,
      }),
    });
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '失败：' + (json.error || resp.status);
      return;
    }
    if (hint) hint.textContent = '✅ 已生成 ' + (json.places || 0)
      + ' 个地点（扫描 ' + (json.scanned || 0) + ' 个点）';
    fpLoadPlaces();
  } catch (e) {
    if (hint) hint.textContent = '失败：' + e;
  }
}

// 城市到访明细的下拉：从 /footprint/cities 拉一次，带「小时 · 次数」
let _fpCityOptsLoaded = false;
async function fpLoadCityOptions() {
  const sel = document.getElementById('apiFpCity');
  if (!sel || _fpCityOptsLoaded) return;
  try {
    const resp = await fetch(FP_API + '/cities');
    const json = await resp.json();
    const items = (json.items || []);
    let html = '<option value="">-- 选择城市 --</option>';
    items.forEach(function (it) {
      if (!it || !it.city) return;
      const h = Math.round(+(it.total_hours || 0));
      html += '<option value="' + escAttr(it.city) + '">'
        + escHtml(it.city) + '（' + h + ' 小时 · ' + (it.visits || 0) + ' 次）</option>';
    });
    sel.innerHTML = html;
    _fpCityOptsLoaded = true;
  } catch (e) { /* 拉不到就保持「-- 选择城市 --」 */ }
}

async function fpLoadPlaces() {
  const box = document.getElementById('fpPlacesList');
  const hint = document.getElementById('fpPlacesHint');
  const userEl = document.getElementById('fpPlaceUser');
  const user = userEl ? String(userEl.value || '').trim() : '';
  if (!box) return;
  try {
    const resp = await fetch(BASE_PATH + '/api/ha_data_store/footprint/places'
      + (user ? '?user=' + encodeURIComponent(user) : ''));
    const json = await resp.json();
    if (!json.success) {
      box.innerHTML = '<div class="hint">加载失败：' + escHtml(String(json.error || resp.status)) + '</div>';
      return;
    }
    const items = json.items || [];
    if (!items.length) {
      box.innerHTML = '<div class="hint">' + escHtml(json.hint || '暂无数据，先点「🔄 重建」') + '</div>';
      if (hint) hint.textContent = '';
      return;
    }
    let html = '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
      + '<th>名称 / 类型</th><th>坐标</th><th>区县</th><th>次数</th>'
      + '<th>总时长</th><th>平均</th><th>首次</th><th>最近</th><th>操作</th>'
      + '</tr></thead><tbody>';
    items.forEach(function (it) {
      html += '<tr>'
        + '<td><b>' + escHtml(it.name || '（未命名）') + '</b>'
        + '<br><span class="hint">' + escHtml(it.type || 'other') + '</span></td>'
        + '<td style="font-size:12px"><code>' + it.lon + ',' + it.lat + '</code></td>'
        + '<td>' + escHtml(it.district || '-') + '</td>'
        + '<td>' + (it.visits || 0) + '</td>'
        + '<td>' + (it.total_minutes || 0) + ' 分</td>'
        + '<td>' + (it.avg_minutes || 0) + ' 分</td>'
        + '<td style="font-size:12px">' + escHtml(String(it.first_seen || '').slice(0, 16)) + '</td>'
        + '<td style="font-size:12px">' + escHtml(String(it.last_seen || '').slice(0, 16)) + '</td>'
        + '<td><button class="btn-accent" style="padding:2px 8px;font-size:12px" '
        + 'onclick="fpRenamePlace(' + it.id + ',\'' + escJsAttr(it.name || '') + '\',\'' + escJsAttr(it.type || 'other') + '\')">'
        + '✎ 命名</button></td>'
        + '</tr>';
    });
    box.innerHTML = html + '</tbody></table></div>';
    if (hint) hint.textContent = '共 ' + items.length + ' 个地点';
    _fpPlaceItems = items;
    // 地图正显示常去地点时，命名后同步刷新
    if (_fpPlacesMode) {
      _fpPlacesData = items;
      if (typeof fpMapDraw === 'function') fpMapDraw();
    }
  } catch (e) {
    box.innerHTML = '<div class="hint">加载失败：' + escHtml(String(e)) + '</div>';
  }
}

let _fpPlaceItems = [];

// 已弃用：改为复用轨迹地图悬浮窗（fpMapShowPlaces），此函数不再被调用


async function fpRenamePlace(id, oldName, oldType) {
  const name = await HdsDialog.prompt('名称（如 家 / 公司）：', oldName || '');
  if (name === null) return;
  const type = await HdsDialog.prompt('类型：home / work / other', oldType || 'other');
  if (type === null) return;
  try {
    const resp = await fetch(BASE_PATH + '/api/ha_data_store/footprint/places/rename', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: id, name: name, type: type }),
    });
    const json = await resp.json();
    if (!json.success) { HdsDialog.alert('失败：' + (json.error || resp.status)); return; }
    fpLoadPlaces();
  } catch (e) {
    HdsDialog.alert('失败：' + e);
  }
}

const FP_AUTO_FIELDS = {
  region: 'fpAutoRegion',
  speed: 'fpAutoSpeed',
  transport: 'fpAutoTransport',
  daily: 'fpAutoDaily',
  city_daily: 'fpAutoCityDaily',
};
const FP_AUTO_LABELS = {
  region: '行政区', speed: '速度', transport: '交通工具', daily: '日汇总', city_daily: '城市日表',
};

function _fpApplyAutoFlags(flags) {
  Object.keys(FP_AUTO_FIELDS).forEach(function (k) {
    const el = document.getElementById(FP_AUTO_FIELDS[k]);
    if (el) el.checked = !flags || flags[k] !== false;
  });
}

function _fpApplyAutoBackfill(ab) {
  const enEl = document.getElementById('fpAutoBackfill');
  const delayEl = document.getElementById('fpAutoBackfillDelay');
  if (enEl) enEl.checked = !ab || ab.enabled !== false;
  if (delayEl) {
    let v = (ab && ab.delay_min) ? parseInt(ab.delay_min, 10) : 5;
    if (!v || v < 1) v = 5;
    if (v > 120) v = 120;
    delayEl.value = String(v);
  }
}

function _fpAutoSummary(flags, ab) {
  const on = [];
  const off = [];
  Object.keys(FP_AUTO_FIELDS).forEach(function (k) {
    if (flags && flags[k] === false) off.push(FP_AUTO_LABELS[k]);
    else on.push(FP_AUTO_LABELS[k]);
  });
  let text = '开启：' + (on.length ? on.join('、') : '无')
    + (off.length ? '；关闭：' + off.join('、') : '');
  if (ab) {
    text += (ab.enabled === false)
      ? '；新足迹自动回填：关'
      : ('；新足迹自动回填：开（延迟 ' + (ab.delay_min || 5) + ' 分钟）');
  }
  return text + '（自动计算会输出日志摘要）';
}

function fpSwitchMaintTab(name) {
  const section = document.getElementById('fpMaintSection');
  if (!section) return;
  const tabs = section.querySelectorAll('.fp-mtab-btn');
  let found = false;
  Array.prototype.forEach.call(tabs, function (btn) {
    const active = btn.getAttribute('data-fp-mtab-btn') === name;
    if (active) found = true;
    btn.classList.toggle('active', active);
  });
  if (!found) name = 'repair';
  Array.prototype.forEach.call(section.querySelectorAll('.fp-mcard[data-fp-mtab]'), function (card) {
    card.classList.toggle('fp-tab-active', card.getAttribute('data-fp-mtab') === name);
  });
}

async function fpLoadMaintSetting() {
  const hint = document.getElementById('fpMaintSettingHint');
  try {
    const resp = await fetch(FP_API + '/maintain_setting');
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '读取失败：' + (json.error || resp.status);
      return;
    }
    const flags = json.flags || {};
    const ab = json.auto_backfill || null;
    _fpApplyAutoFlags(flags);
    _fpApplyAutoBackfill(ab);
    if (hint) hint.textContent = _fpAutoSummary(flags, ab);
  } catch (e) {
    if (hint) hint.textContent = '读取失败：' + e;
  }
}

async function fpSaveMaintSetting() {
  const hint = document.getElementById('fpMaintSettingHint');
  const flags = {};
  Object.keys(FP_AUTO_FIELDS).forEach(function (k) {
    const el = document.getElementById(FP_AUTO_FIELDS[k]);
    flags[k] = !!(el && el.checked);
  });
  const bfEnEl = document.getElementById('fpAutoBackfill');
  const bfDelayEl = document.getElementById('fpAutoBackfillDelay');
  let bfDelay = parseInt((bfDelayEl && bfDelayEl.value) || '5', 10);
  if (!bfDelay || bfDelay < 1) bfDelay = 5;
  if (bfDelay > 120) bfDelay = 120;
  const autoBackfill = {
    enabled: !!(bfEnEl && bfEnEl.checked),
    delay_min: bfDelay,
  };
  try {
    const resp = await fetch(FP_API + '/maintain_setting', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ flags: flags, auto_backfill: autoBackfill }),
    });
    const json = await resp.json();
    if (json.success) {
      const saved = json.flags || flags;
      const savedAb = json.auto_backfill || autoBackfill;
      _fpApplyAutoFlags(saved);
      _fpApplyAutoBackfill(savedAb);
      if (hint) hint.textContent = json.message || _fpAutoSummary(saved, savedAb);
      if (typeof showToast === 'function') showToast('自动计算设置已保存', true);
    } else if (hint) {
      hint.textContent = '保存失败：' + (json.error || resp.status);
    }
  } catch (e) {
    if (hint) hint.textContent = '保存失败：' + e;
  }
}

async function fpLoadRegionStatus() {
  const hint = document.getElementById('fpRegionHint');
  if (hint && !hint.textContent) hint.textContent = '查询行政区状态中…';
  try {
    const resp = await fetch(FP_API + '/regions/status');
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '状态读取失败：' + (json.error || resp.status);
      return;
    }
    const parts = [];
    parts.push(json.available ? ('行政区数据：可用' + (json.loaded ? '（已加载 ' + (json.regions || 0) + ' 个区县，'
      + (json.cost || 0) + 's）' : '（未加载）')) : '行政区数据：缺失 regions.csv');
    if (json.has_shapely === false) parts.push('shapely 未安装');
    parts.push('总点 ' + (json.total_points || 0));
    parts.push('待补行政区 ' + (json.pending_points || 0) + ' 点 / ' + (json.pending_days || 0) + ' 天');
    parts.push('省市县为空 ' + (json.empty_region_points || 0) + ' 点');
    if (json.source) parts.push('文件：' + json.source);
    if (hint) hint.textContent = parts.join(' · ');
  } catch (e) {
    if (hint) hint.textContent = '状态读取失败：' + e;
  }
}

async function fpFillRegions() {
  const hint = document.getElementById('fpRegionHint');
  const body = {
    user: (document.getElementById('fpRegionUser') || {}).value || '',
    start: (document.getElementById('fpRegionStart') || {}).value || '',
    end: (document.getElementById('fpRegionEnd') || {}).value || '',
    recheck_empty: !!((document.getElementById('fpRegionRecheckEmpty') || {}).checked),
  };
  if (hint) hint.textContent = body.recheck_empty
    ? '补全行政区中（含重置省市县为空的点，可能较慢）…'
    : '补全待查行政区中…';
  try {
    const resp = await fetch(FP_API + '/regions/fill', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '补全失败：' + (json.error || resp.status);
      return;
    }
    if (hint) {
      hint.textContent = '补全完成：' + (json.days || 0) + ' 天，行政区补全 '
        + (json.regions_filled || 0) + '/' + (json.regions_checked || 0) + ' 点'
        + '，剩余待补 ' + (json.pending_left || 0) + ' 点 / ' + (json.pending_days_left || 0) + ' 天';
    }
    if (typeof showToast === 'function') showToast('行政区补全完成', true);
    fpLoadRegionStatus();
  } catch (e) {
    if (hint) hint.textContent = '补全失败：' + e;
  }
}

async function fpRebuildRegionsCache() {
  const hint = document.getElementById('fpRegionHint');
  const ok = (typeof HdsDialog !== 'undefined' && HdsDialog.confirm)
    ? await HdsDialog.confirm('重建行政区缓存？会删除缓存并重新解析 regions.csv（首次可能约 20~60 秒），随后自动补全待查/为空的点。')
    : true;
  if (!ok) return;
  if (hint) hint.textContent = '重建行政区缓存中…';
  try {
    const resp = await fetch(FP_API + '/regions/rebuild', { method: 'POST' });
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '重建失败：' + (json.error || resp.status);
      return;
    }
    if (hint) hint.textContent = '缓存已重建（区县 ' + (json.regions || 0) + ' 个，'
      + (json.cost || 0) + 's），开始补全…';
    await fpFillRegions();
  } catch (e) {
    if (hint) hint.textContent = '重建失败：' + e;
  }
}

async function fpRecalc() {
  const hint = document.getElementById('fpRecalcHint');
  const body = {
    user: document.getElementById('fpRecalcUser').value.trim(),
    start: document.getElementById('fpRecalcStart').value,
    end: document.getElementById('fpRecalcEnd').value,
    force: !!document.getElementById('fpRecalcForce').checked,
  };
  if (hint) hint.textContent = body.force
    ? '强制重算中（速度/交通重新分类 + 日汇总重建）...'
    : '重算中（重建日汇总：里程/点数/交通/行政区）...';
  try {
    const resp = await fetch(FP_API + '/recalc', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const json = await resp.json();
    if (hint) {
      const st = [];
      if (json.regions_filled) st.push('行政区 ' + json.regions_filled + ' 点');
      if (json.speed_filled) st.push('速度 ' + json.speed_filled + ' 点');
      if (json.transport_filled) st.push('交通 ' + json.transport_filled + ' 点');
      hint.textContent = json.success
        ? ('重算完成：' + (json.recalc || 0) + ' 天'
           + (st.length ? '（' + st.join('，') + '）' : ''))
        : ('重算失败：' + (json.error || resp.status));
    }
    fpLoadConfigs();
  } catch (e) {
    if (hint) hint.textContent = '重算失败：' + e;
  }
}

// 到访城市汇总：足迹距离/时长 + 通讯两类（发生地 / 号码归属地）+ 账单发生地
//   勾「先重算全部日汇总」→ 顺带重建 footprint_city_daily（历史距离）；
//   不勾 → 只刷新物化表（footprint_city_summary），几秒钟就好。
async function fpCitiesRebuild() {
  const hint = document.getElementById('fpCitySumHint');
  const userEl = document.getElementById('fpCitySumUser');
  const recalcEl = document.getElementById('fpCitySumRecalc');
  const user = userEl ? userEl.value.trim() : '';
  const recalc = recalcEl ? !!recalcEl.checked : false;
  if (hint) {
    hint.textContent = recalc
      ? '正在重算全部日汇总 + 物化城市（较慢，请稍候…）'
      : '正在物化城市汇总（约 2~4 秒）…';
  }
  try {
    const resp = await fetch(FP_API + '/cities_rebuild', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user: user, recalc: recalc })
    });
    const json = await resp.json();
    if (hint) {
      if (json.success) {
        const sm = json.summary || {};
        hint.textContent = '完成：重算 ' + (json.recalc_days || 0) + ' 天，'
          + '物化城市 ' + (sm.cities || 0) + ' 个'
          + (sm.updated_at ? '（' + sm.updated_at + '）' : '');
      } else {
        hint.textContent = '失败：' + (json.error || resp.status);
      }
    }
  } catch (e) {
    if (hint) hint.textContent = '失败：' + e;
  }
}

// 只补空值（speed / transport），已有数据不动
async function fpFillMissing() {
  const hint = document.getElementById('fpRecalcHint');
  const body = {
    user: document.getElementById('fpRecalcUser').value.trim(),
    start: document.getElementById('fpRecalcStart').value,
    end: document.getElementById('fpRecalcEnd').value,
    force: false,
  };
  if (hint) hint.textContent = '补全缺失数据中（只填空值，已有数据不动）...';
  try {
    const resp = await fetch(FP_API + '/recalc', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const json = await resp.json();
    if (hint) {
      const st = [];
      if (json.regions_filled) st.push('行政区 ' + json.regions_filled + ' 点');
      if (json.speed_filled) st.push('速度 ' + json.speed_filled + ' 点');
      if (json.transport_filled) st.push('交通 ' + json.transport_filled + ' 点');
      hint.textContent = json.success
        ? ('补全完成：处理 ' + (json.recalc || 0) + ' 天'
           + (st.length ? '（' + st.join('，') + '）' : ''))
        : ('补全失败：' + (json.error || resp.status));
    }
    fpLoadConfigs();
  } catch (e) {
    if (hint) hint.textContent = '补全失败：' + e;
  }
}

async function loadBackfillTypes() {
  const sel = document.getElementById('commBackfillType');
  if (!sel) return;
  const cur = sel.value || '';
  sel.innerHTML = '<option value="">（自动探测）</option>';
  try {
    const resp = await fetch(ATTR_TYPES_API, { credentials: 'same-origin' });
    const json = await resp.json();
    (json.data || [])
      .filter(t => String(t.mode || '') === 'comm')
      .forEach(t => {
        const v = String(t.type_name || '');
        if (!v) return;
        sel.innerHTML += '<option value="' + escAttr(v) + '"'
          + (v === cur ? ' selected' : '') + '>' + escHtml(v) + '</option>';
      });
    if (cur) sel.value = cur;
  } catch (e) { /* 读不到时保留「自动探测」即可 */ }
}

async function loadCommBackfillStatus() {
  const box = document.getElementById('commBackfillStatus');
  if (!box) return;
  box.innerHTML = '<div class="maint-metric"><div class="k">状态</div><div class="v">读取中…</div></div>';
  try {
    const _tn = _commBackfillType();
    const resp = await fetch(COMM_BACKFILL_API
      + (_tn ? '?type_name=' + encodeURIComponent(_tn) : ''), { credentials: 'same-origin' });
    const json = await resp.json();
    if (!json.success) {
      box.innerHTML = '⚠ ' + escHtml(json.error || '读取失败');
      return;
    }
    const r = json.region || {}, c = json.coords || {}, t = json.table || {};
    const metric = (k, v, s) => '<div class="maint-metric">'
      + '<div class="k">' + k + '</div><div class="v">' + v + '</div>'
      + (s ? '<div class="s">' + s + '</div>' : '') + '</div>';
    const parts = [];
    if (r.available) {
      parts.push(metric('归属地库', escHtml(r.version || '—'),
        escHtml(r.source || '') + ' · ' + (r.size_kb || 0) + ' KB'));
    } else {
      parts.push(metric('归属地库', '<span style="color:#e67e22">不可用</span>',
        '请把 phone2region.zdb 放到 data/'));
    }
    parts.push(metric('城市坐标表', (c.cities || 0) + ' 个城市', '内置坐标表'));
    if (t.success) {
      const blanks = t.blanks || {};
      const blankText = Object.keys(blanks).map(k => k + ' ' + blanks[k]).join('、');
      parts.push(metric('数据表 · ' + escHtml(t.table || ''),
        (t.pending || 0) + ' / ' + (t.total || 0) + ' 行待回填',
        blankText
          ? '<details><summary style="cursor:pointer;color:var(--accent)">各字段待填</summary>'
            + '<div style="margin-top:3px">' + escHtml(blankText) + '</div></details>'
          : ''));
      const cTotal = t.contacts_total || 0;
      parts.push(metric('通讯录', cTotal + ' 人',
        cTotal ? '用于回填对方姓名' : '点「📥 通讯录管理」导入'));
    } else {
      parts.push(metric('数据表', '<span style="color:#e67e22">⚠ 不可用</span>',
        escHtml(t.error || '通讯表不可用')));
    }
    box.innerHTML = parts.join('');
  } catch (err) {
    box.innerHTML = '⚠ 读取失败: ' + escHtml(String(err));
  }
}

// columns: 只回填指定列（如 ['party_name'] = 「按通讯录回填姓名」）；省略 = 全部
async function runCommBackfill(dry, columns) {
  if (commBackfillBusy) return;
  const onlyCols = Array.isArray(columns) ? columns : null;
  const what = onlyCols
    ? '「' + onlyCols.map(_commColLabel).join('、') + '」'
    : '「归属地 / 运营商 / 姓名 / 坐标」';
  const box = document.getElementById('commBackfillStatus');
  const overwriteEl = document.getElementById('commBackfillOverwrite');
  const limitEl = document.getElementById('commBackfillLimit');
  const limit = limitEl ? (parseInt(limitEl.value || '0', 10) || 0) : 0;
  const onlyEmpty = !(overwriteEl && overwriteEl.checked);
  if (!dry && onlyEmpty) {
    const hinted = box ? (box.textContent || '').trim() : '';
    if (!await HdsDialog.confirm('将回填' + what + '的空值（' + (onlyCols
      ? '号码取自本地通讯录、不联网'
      : '数据取自本地归属地库 / 坐标表 / 你的通讯录，不联网')
      + '，不覆盖已有内容）。\n\n' + hinted + '\n\n继续？')) return;
  }
  commBackfillBusy = true;
  if (box) box.innerHTML = dry ? '🧪 正在预览…' : '⏳ 正在回填…';
  try {
    const resp = await fetch(COMM_BACKFILL_API, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        type_name: _commBackfillType(),
        dry_run: dry, only_empty: onlyEmpty, limit,
        columns: onlyCols,
      }),
    });
    const json = await resp.json();
    if (!json.success) {
      if (box) box.innerHTML = '⚠ ' + escHtml(json.error || '执行失败');
      showToast('回填失败: ' + (json.error || ''), false);
      return;
    }
    const filled = json.filled || {};
    const detail = Object.keys(filled).length
      ? Object.keys(filled).map(k => k + ' +' + filled[k]).join('、')
      : '无字段变化';
    const summary = (dry ? '🧪 预览' : '✅ 完成') + '（' + what + '）：'
      + '扫描 ' + (json.scanned || 0) + ' 行，'
      + (dry ? '将更新 ' : '更新 ') + (json.updated || 0) + ' 行（' + detail + '）'
      + (json.no_region ? '，号码查不到归属地 ' + json.no_region + ' 条' : '')
      + (json.no_coord ? '，地名查不到坐标 ' + json.no_coord + ' 次' : '')
      + (json.no_contact ? '，通讯录里没有 ' + json.no_contact + ' 个号码'
          + ((json.missed_numbers || []).length
              ? '（如 ' + json.missed_numbers.slice(0, 5).join('、') + '）' : '') : '')
      + (json.region_ready === false ? '（归属地库不可用，未补归属地）' : '')
      + (json.coords_ready === false ? '（坐标表不可用，已跳过坐标）' : '')
      + (json.dry_run ? '' : '。新采集的数据已自动回填，这里补的是历史数据。');
    if (box) box.innerHTML = summary;
    showToast(summary, true);
    if (!dry) loadCommBackfillStatus();
  } catch (err) {
    if (box) box.innerHTML = '⚠ 执行失败: ' + escHtml(String(err));
    showToast('回填失败: ' + err, false);
  } finally {
    commBackfillBusy = false;
  }
}

// ---------- 通讯录（号码 → 姓名）----------
//   姓名无法从任何内置库推出来，只能由用户导入；存进 comm_contacts 表。
//   采集时自动用它回填 party_name，历史数据用「📇 自动填写」补。
const COMM_CONTACTS_API = '/api/ha_data_store/comm/contacts';

function openCommContacts() {
  const box = document.getElementById('commContactsBox');
  if (!box) return;
  // 再点一次收起（避免「点开就摊一大片」的观感）
  if (box.style.display === 'block') {
    box.style.display = 'none';
    return;
  }
  box.style.display = 'block';
  refreshCommContacts();
  box.scrollIntoView({ block: 'nearest' });
}

async function refreshCommContacts() {
  const box = document.getElementById('commContactsStatus');
  if (box) box.textContent = '正在读取通讯录…';
  try {
    const resp = await fetch(COMM_CONTACTS_API, { credentials: 'same-origin' });
    const json = await resp.json();
    if (!json.success) {
      if (box) box.innerHTML = '⚠ ' + escHtml(json.error || '读取失败');
      return;
    }
    const total = json.total || 0;
    const samples = json.samples || [];
    const fmt = s => escHtml(s.number) + ' → ' + escHtml(s.name);
    if (box) {
      let h = '当前共 <b>' + total + '</b> 人';
      if (total) {
        // 只铺 5 条，其余折叠 —— 20 条全铺出来会把面板撑得很长
        h += '。最近导入：' + samples.slice(0, 5).map(fmt).join('、');
        if (samples.length > 5) {
          h += '<details style="margin-top:4px">'
            + '<summary style="cursor:pointer;color:var(--accent)">展开其余 '
            + (samples.length - 5) + ' 条</summary>'
            + '<div style="margin-top:4px">' + samples.slice(5).map(fmt).join('、') + '</div>'
            + '</details>';
        }
        h += '<div class="hint" style="margin-top:4px">姓名回填对<b>新采集</b>的数据自动生效；'
          + '历史数据请点上方「📇 自动填写」补一次。</div>';
      } else {
        h += '（尚未导入）';
      }
      box.innerHTML = h;
    }
  } catch (err) {
    if (box) box.innerHTML = '⚠ 读取失败: ' + escHtml(String(err));
  }
}

function onCommContactsFile(input) {
  const file = input && input.files && input.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    const ta = document.getElementById('commContactsText');
    if (ta) ta.value = String(reader.result || '');
    showToast('已读入 ' + file.name + '（' + Math.round(file.size / 1024)
      + ' KB），确认后点「📥 导入」', true);
  };
  reader.onerror = () => showToast('读取文件失败', false);
  reader.readAsText(file, 'utf-8');
}

async function importCommContacts() {
  const ta = document.getElementById('commContactsText');
  const box = document.getElementById('commContactsStatus');
  const text = ta ? (ta.value || '') : '';
  if (!text.trim()) { showToast('请先粘贴内容或选择文件', false); return; }
  const replaceEl = document.getElementById('commContactsReplace');
  const replaceMode = !!(replaceEl && replaceEl.checked);
  if (replaceMode && !await HdsDialog.confirm('「先清空再导入」会删除现有全部通讯录，确定？')) return;
  if (box) box.textContent = '⏳ 正在导入…';
  try {
    const resp = await fetch(COMM_CONTACTS_API, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        action: 'import', text: text, mode: replaceMode ? 'replace' : 'merge',
      }),
    });
    const json = await resp.json();
    if (!json.success) {
      if (box) box.innerHTML = '⚠ ' + escHtml(json.error || '导入失败');
      showToast('导入失败: ' + (json.error || ''), false);
      return;
    }
    const warns = json.warnings || [];
    const msg = '✅ 导入完成：新增 ' + (json.inserted || 0) + '、更新 ' + (json.updated || 0)
      + '，当前共 ' + (json.total || 0) + ' 人'
      + (warns.length ? '（' + warns.join('；') + '）' : '');
    if (box) box.textContent = msg;
    showToast(msg, true);
    refreshCommContacts();
    loadCommBackfillStatus();
  } catch (err) {
    if (box) box.innerHTML = '⚠ 导入失败: ' + escHtml(String(err));
    showToast('导入失败: ' + err, false);
  }
}

async function clearCommContacts() {
  if (!await HdsDialog.confirm('确定清空全部通讯录？此操作不可恢复。')) return;
  try {
    const resp = await fetch(COMM_CONTACTS_API, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'clear' }),
    });
    const json = await resp.json();
    if (!json.success) { showToast('清空失败: ' + (json.error || ''), false); return; }
    showToast('已清空通讯录（删除 ' + (json.deleted || 0) + ' 条）', true);
    const ta = document.getElementById('commContactsText');
    if (ta) ta.value = '';
    refreshCommContacts();
    loadCommBackfillStatus();
  } catch (err) {
    showToast('清空失败: ' + err, false);
  }
}

function renderCommHint(type, preset) {
  const el = document.getElementById('apiCommHint');
  if (!el) return;
  const isOtd = (type === 'onthisday');
  // 接口版本：这里是**期望值**，与 comm.py 的 COMM_API_VERSION 对应。
  //   comm 的每个响应里都带 api_version —— 调一次就能核对服务端跑的是不是最新那份
  const verTip = '🔖 接口版本 <b>comm v' + escHtml(COMM_VIEWER_EXPECTED_VERSION)
    + '</b>（响应里的 <code>api_version</code> 应与之一致；不一致多半是改完接口后没重启 Home Assistant）';
  let html = verTip + '<br>'
    + (isOtd ? '📜 <b>历史上的今日</b>：' : '📞 <b>通讯数据查询</b>：')
    + escHtml(COMM_TYPE_HINTS[type] || '');
  if (type === 'stats') {
    if (preset && COMM_STATS_PRESET_HINTS[preset]) {
      html += '<br>💡 <b>当前预设</b>：' + escHtml(COMM_STATS_PRESET_HINTS[preset]);
    }
    html += '<br>📊 时间范围留空即「<b>全部数据</b>」；填 year / month / date 即「<b>指定年 / 年月 / 日</b>」；'
      + '再叠加 party_numbers / party_names 即「<b>指定号码 / 姓名</b>」的汇总。'
      + '返回体含 <b>total</b>（合计）与可选 <b>avg_per_bucket</b>（每桶均值）。';
  }
  if (isOtd) {
    const modeSel = document.querySelector('#apiCommParamsBox [data-name="mode"]');
    const mode = (modeSel && modeSel.value) || preset || 'stats';
    html += '<br>💡 <b>当前模式</b>：' + escHtml(COMM_OTD_MODE_LABELS[mode] || mode)
      + '（<code>mode=' + escHtml(mode) + '</code>）';
    if (mode === 'detail') {
      html += '；<b>rows</b> 是逐条记录（扁平列表，即「每一条历史今日的数据」），'
        + '另附 <b>year_summaries</b>（各年汇总）与 <b>summary</b>（总体汇总）；'
        + '用 <b>limit</b> / <b>offset</b> 分页，<b>with_years=0</b> 可关闭年度汇总，'
        + '并可按 <b>at</b> / <b>align</b> / <b>hour</b> 只看某时刻';
    }
    if (mode === 'records') {
      html += '；<b>at=now</b> 看「此刻」：'
        + '<b>align=hour</b> 取整点区间（现在 09:02 → 09:00~10:00），'
        + '<b>hours</b> / <b>minutes</b> 指定跨度（align=hour&amp;hours=2 → 09:00~11:00），'
        + '<b>window</b> 为以 at 为中心的分钟窗口，<b>hour</b> 可写 9 / 9,10 / 9-18';
    }
    html += '<br>📅 参数区里的 month / start / end（时间区间）在「历史今日」中不生效，'
      + '请改用 <b>date</b>（基准日，09-29 或 2026-09-29）与 '
      + '<b>years</b> / <b>min_year</b> / <b>max_year</b> / <b>exclude_current</b>（年份范围）。';
  }
  if (type === 'crosstab') {
    html += '<br>📊 可选维度：' + escHtml(COMM_DIMENSION_KEYS.join(' / '));
  }
  html += '<br>数据来自「系统配置 → 属性提取」中的「<b>通讯数据采集</b>」配置。'
    + '数据表类型名<b>自动探测</b>（取 attr_type_defs 中 mode=comm 且数据表已存在者），'
    + '无需在本页填写；如需明确指定，请设置 HA 实体 '
    + '<code>text.ha_data_store_comm_type_name</code>。';
  el.innerHTML = html;
}

// ---------- 历史今日 · 设备 / 环境（通用模块 onthisday.py）----------
const OTD_SOURCE_DEFS = {
  comm: {
    label: '通讯数据',
    dims: ['party_name', 'party_number', 'location', 'party_place', 'msg_type',
      'call_type', 'channel', 'my_number'],
    metrics: ['count', 'duration', 'cost'],
    hint: '数据来自属性提取的通讯数据采集（类型名自动探测，可用 text.ha_data_store_comm_type_name 指定）。',
  },
  device: {
    label: '设备开关',
    dims: ['entity_id', 'name', 'room'],
    metrics: ['count', 'duration', 'energy', 'avg_duration'],
    hint: '数据来自 device_history（设备开关记录）：一次开关一行，进行中的记录 off_time 为空。',
  },
  env: {
    label: '环境数据',
    dims: ['entity_id', 'name', 'room'],
    metrics: ['count', 'avg_value', 'max_value', 'min_value'],
    hint: '数据来自 env_<metric>（temperature / humidity / pm25 / co2 / power / sensor）；'
      + '不指定 env_metric 时会合并所有存在的指标表，均值按采样数加权。'
      + '注意：交叉汇总的「测度 metric」与环境指标不是同一个参数，环境指标请用 env_metric。',
  },
};

const OTD_METRIC_LABELS = [
  'count（条数 / 次数 / 采样数）', 'duration（时长，秒）', 'cost（金额，元）',
  'energy（用电，kWh）', 'avg_duration（平均时长，秒）',
  'avg_value（平均值）', 'max_value（最大值）', 'min_value（最小值）',
];

// detail 模式可点选的列（与各表实际列对应）
const OTD_DETAIL_COLUMNS = {
  comm: ['time', 'my_number', 'party_number', 'party_place', 'party_name', 'location',
    'msg_type', 'channel', 'call_type', 'duration', 'cost', 'content', 'image_path'],
  device: ['on_time', 'off_time', 'entity_id', 'name', 'room', 'duration',
    'energy_consumed', 'on_power', 'off_power', 'cross_day'],
  env: ['datetime', 'entity_id', 'name', 'room', 'value'],
};

function _otdFieldSpecs(source, mode) {
  const src = OTD_SOURCE_DEFS[source] || OTD_SOURCE_DEFS.device;
  const P = function (name, label, ph, def) {
    return { name: name, label: label, ph: ph || '', type: 'text', def: def || '' };
  };
  const D = function (name, label) {
    return { name: name, label: label, ph: '', type: 'date', def: '' };
  };
  const S = function (name, label, options, def) {
    return { name: name, label: label, ph: '', type: 'select', options: options, def: def || '' };
  };

  const common = [
    { name: 'mode', label: '输出模式 mode', ph: '', type: 'select', def: mode || 'stats',
      options: ['stats', 'detail', 'ranking', 'crosstab'],
      onchange: 'onOtdModeChange(this)' },
    D('date', '基准日 date（09-29 或 2026-09-29，留空 = 今天）'),
    P('years', '只看这些年份 years（逗号分隔）', '2024,2025'),
    P('min_year', '起始年份 min_year', ''),
    P('max_year', '结束年份 max_year', ''),
    S('exclude_current', '排除今年 exclude_current（只看往年）', ['0', '1'], '0'),
    P('at', '时刻 at（HH:MM 或 now = 此刻）', 'now'),
    S('align', '时刻对齐 align（hour = 整点）', ['', 'hour', '30', '15', '5'], ''),
    P('hours', '跨度 hours（自对齐起点向后 N 小时）', '1'),
    P('minutes', '跨度 minutes（自对齐起点向后 N 分钟）', '30'),
    P('window', '中心窗口 window（以 at 为中心 ± 分钟）', ''),
    P('hour', '时段 hour（9 / 9,10 / 9-18）', ''),
  ];

  const sourceFields = {
    comm: [
      P('party_numbers', '对方号码（逗号分隔多值）', ''),
      P('party_names', '对方姓名（逗号分隔，模糊）', ''),
      P('msg_types', '消息类型（逗号分隔）', ''),
      P('places', '通讯地点（逗号分隔，模糊）', ''),
      P('call_types', '呼叫类型（逗号分隔）', ''),
    ],
    device: [
      P('entity_ids', '设备实体 entity_ids（逗号分隔）', 'switch.ac'),
      P('rooms', '房间 rooms（逗号分隔）', '客厅'),
      P('names', '设备名称 names（逗号分隔，模糊）', '空调'),
    ],
    env: [
      P('env_metric', '环境指标 env_metric（留空 = 全部）', 'temperature'),
      P('entity_ids', '实体 entity_ids（逗号分隔）', 'sensor.t1'),
      P('rooms', '房间 rooms（逗号分隔）', '客厅'),
    ],
  }[source] || [];

  const statsFields = [
    S('granularity', '汇总粒度 granularity',
      ['year', 'quarter', 'month', 'week', 'day', 'hour', 'weekday'], 'year'),
    P('limit', '最大桶数 limit', '1000', '1000'),
    S('fill', '补全空缺桶 fill', ['0', '1'], '0'),
    S('with_avg', '返回每桶均值 with_avg', ['0', '1'], '0'),
  ];
  const detailFields = [
    P('limit', '明细条数 limit', '100', '100'),
    P('offset', '偏移 offset', '0'),
    S('sort', '排序字段 sort', ['', 'time', 'on_time', 'datetime', 'value'], ''),
    S('order', '排序方向 order', ['desc', 'asc'], 'desc'),
    P('content_len', '内容截断 content_len', '0=不截断'),
    { name: 'fields', label: '返回字段 fields（点选需要的列）', ph: '', type: 'fields',
      defs: [], options: ['id'].concat(OTD_DETAIL_COLUMNS[source] || []) },
    S('with_years', '附带各年汇总 with_years', ['1', '0'], '1'),
    P('years_limit', '最多汇总年数 years_limit', '30', '30'),
  ];
  const rankingFields = [
    S('dimension', '排行维度 dimension', src.dims, src.dims[0] || ''),
    S('by', '排行依据 by', src.metrics, 'count'),
    S('order', '排序方向 order', ['desc', 'asc'], 'desc'),
    P('limit', '条数 limit', '20', '20'),
    P('offset', '偏移 offset', '0'),
  ];
  const crosstabFields = [
    P('rows', '行维度 rows（1~3 个，逗号分隔）', 'room'),
    P('cols', '列维度 cols（0~1 个，留空 = 只看行合计）', 'name'),
    S('metric', '测度 metric', src.metrics, 'count'),
    P('limit', '最大行数 limit', '30', '30'),
    P('col_limit', '最大列数 col_limit', '20', '20'),
  ];

  // 只给当前模式需要的字段：同名字段（limit / order / metric）若同时出现会互相覆盖
  const modeFields = {
    stats: statsFields, detail: detailFields,
    ranking: rankingFields, crosstab: crosstabFields,
  };
  return common.concat(sourceFields, modeFields[mode] || modeFields.stats);
}

function renderOtdParams(source, mode) {
  window.__otdSource = source;
  _renderParamSpecs(document.getElementById('apiOtdParamsBox'), _otdFieldSpecs(source, mode));
  renderOtdHint(source, mode);
}

// 切换输出模式：重建参数区（各模式字段不同）
function onOtdModeChange(sel) {
  renderOtdParams(window.__otdSource || 'device', (sel && sel.value) || 'stats');
}

function renderOtdHint(source, mode) {
  const el = document.getElementById('apiOtdHint');
  if (!el) return;
  const src = OTD_SOURCE_DEFS[source] || OTD_SOURCE_DEFS.device;
  const modeSel = document.querySelector('#apiOtdParamsBox [data-name="mode"]');
  const current = (modeSel && modeSel.value) || mode || 'stats';
  el.innerHTML = '📜 <b>历史上的今日 · ' + escHtml(src.label) + '</b>：'
    + '按「月日相同」筛选历年同一天的数据，基准日由 <b>date</b> 决定（留空 = 今天）。'
    + '<br>' + escHtml(src.hint)
    + '<br>💡 当前模式 <code>mode=' + escHtml(current) + '</code>；'
    + '可用指标：' + escHtml(src.metrics.join(' / '))
    + '；可用维度：' + escHtml(src.dims.join(' / '))
    + '<br>接口：<code>/api/ha_data_store/onthisday?source=' + escHtml(source) + '</code>';
}

// 渲染 ext 接口的参数输入框（基于定义中的动态参数 params 结构）
function renderExtParams(name) {
  const box = document.getElementById('apiCustomParamsBox');
  if (!box) return;
  box.innerHTML = '';
  const list = window.__extCache || [];
  const ep = list.find(function (x) { return x.name === name; });
  if (!ep) {
    box.innerHTML = '<div style="font-size:12px;color:var(--text2);grid-column:1/-1">接口未找到（可点「🔄 刷新列表」重试）</div>';
    generateApiUrl();
    return;
  }
  const params = Array.isArray(ep.params) ? ep.params : [];
  if (!params.length) {
    box.innerHTML = '<div style="font-size:12px;color:var(--text2);grid-column:1/-1">该接口无动态参数</div>';
    generateApiUrl();
    return;
  }
  params.forEach(function (p) {
    const t = String(p.type || 'text');
    const inputType = (t === 'date' || t === 'month' || t === 'number') ? t : 'text';
    const wrapDiv = document.createElement('div');
    wrapDiv.innerHTML = '<label style="font-size:11px">' + escHtml(p.desc || p.name)
      + '（' + escHtml(p.name) + '）' + (p.required ? ' *' : '') + '</label>'
      + '<input type="' + inputType + '" data-name="' + escAttr(p.name) + '" value="' + escAttr(p.default || '') + '" '
      + 'placeholder="' + escAttr(p.desc || '') + '" oninput="generateApiUrl()" '
      + 'style="width:100%;padding:5px;font-size:12px;background:#0d1117;color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box">';
    box.appendChild(wrapDiv);
  });
  generateApiUrl();
}

async function extLoadList() {
  const wrap = document.getElementById('extListWrap');
  if (!wrap) return;
  wrap.innerHTML = '<div class="loading">加载中...</div>';
  try {
    const resp = await fetch(EXT_API);
    const json = await resp.json();
    if (!json.success) {
      wrap.innerHTML = '<div class="empty">加载失败：' + escHtml(json.error || '') + '</div>';
      extListStatus('');
      return;
    }
    const list = json.data || [];
    if (!list.length) {
      wrap.innerHTML = '<div class="empty">暂无新接口，点击「➕ 新建接口」添加（保存后无需重启）</div>';
      extListStatus('共 0 个');
      return;
    }
    let h = '<table id="extTable" style="width:100%;border-collapse:collapse">';
    h += '<tr><th>接口名</th><th>显示名</th><th>数据表</th><th>状态</th><th>最大行数</th><th>更新时间</th><th style="width:230px">操作</th></tr>';
    list.forEach(function (ep) {
      const on = !!ep.enabled;
      h += '<tr>'
        + '<td><code>' + escHtml(ep.name) + '</code></td>'
        + '<td>' + escHtml(ep.title || '-') + '</td>'
        + '<td>' + escHtml(ep.table || '-') + '</td>'
        + '<td><span class="ext-badge ' + (on ? 'on' : 'off') + '">' + (on ? '启用' : '停用') + '</span></td>'
        + '<td>' + (ep.max_rows || '-') + '</td>'
        + '<td>' + escHtml(ep.updated_at || '-') + '</td>'
        + '<td>'
        + '<button class="btn-accent" style="padding:3px 8px;font-size:11px" onclick="extEdit(\'' + escJsAttr(ep.name) + '\')">编辑</button> '
        + '<button style="padding:3px 8px;font-size:11px" onclick="extToggle(\'' + escJsAttr(ep.name) + '\',' + (on ? 0 : 1) + ')">' + (on ? '停用' : '启用') + '</button> '
        + '<button class="btn-red" style="padding:3px 8px;font-size:11px" onclick="extDelete(\'' + escJsAttr(ep.name) + '\')">删除</button>'
        + '</td></tr>';
    });
    h += '</table>';
    wrap.innerHTML = h;
    extListStatus('共 ' + list.length + ' 个接口');
  } catch (e) {
    wrap.innerHTML = '<div class="empty">加载失败：' + escHtml(e) + '</div>';
    extListStatus('');
  }
}

// ---------- 新建 / 编辑回填 ----------
function builderNew() {
  BLD_EDIT_PATH = '';
  BLD_RENDER_KEY = '';
  const tbl = bldCurrentTable();
  builderRender();
}


async function builderLoadCatalogThen(keep) {
  try {
    const resp = await fetch(CATALOG_API);
    const json = await resp.json();
    if (!json.success) { bldErr('目录加载失败：' + (json.error || '')); return; }
    BLD_CATALOG = json.data || [];
    builderRender();
    const tblEl = document.getElementById('bldTable');
    if (keep) { for (let i = 0; i < tblEl.options.length; i++) { if (tblEl.options[i].value === keep) { tblEl.selectedIndex = i; break; } } }
    bldOnTableChange();
  } catch (e) { bldErr('目录加载请求失败'); }
}

function builderTabOpen() {
  if (!BLD_CATALOG) { builderLoadCatalogThen(''); return; }
  const root = document.getElementById('bldRoot');
  const t = bldCurrentTable();
  const key = (BLD_EDIT_PATH || '*') + '|' + (t || '');
  if (root && root.childElementCount && key === BLD_RENDER_KEY) {
    // 已渲染同一份，避免用户输入丢失
    const okEl = document.getElementById('builderOk');
    if (okEl && okEl.style.display !== 'none' && BLD_EDIT_PATH) okEl.style.display = 'none';
    return;
  }
  builderRender();
  BLD_RENDER_KEY = key;
}

function bldRestoreQd(qd) {
  if (!qd) return;
  // 表
  const tbl = document.getElementById('bldTable');
  if (tbl && qd.table) {
    let hit = false;
    for (let i = 0; i < tbl.options.length; i++) { if (tbl.options[i].value === qd.table) { tbl.selectedIndex = i; hit = true; break; } }
    if (!hit) { builderLoadCatalogThen(qd.table); return; }
  }
  bldSetColumns(qd.table);
  bldRenderFields();
  bldRefreshTimeColSel();
  // 输出字段
  document.querySelectorAll('#bldFieldsBox input[type=checkbox]').forEach(function (c) {
    c.checked = (qd.select || []).indexOf(c.value) >= 0;
  });
  // 排序 & 上限
  const oc = document.getElementById('bldOrderCol');
  if (oc && qd.order) {
    let setCol = false;
    for (let i = 0; i < oc.options.length; i++) { if (oc.options[i].value === qd.order.column) { oc.selectedIndex = i; setCol = true; break; } }
    if (!setCol) oc.value = qd.order.column || '';
    const od = document.getElementById('bldOrderDir'); if (od) od.value = qd.order.dir || 'DESC';
  }
  const lim = document.getElementById('bldLimit');
  if (lim && qd.limit) lim.value = qd.limit;
  // 汇总
  const s = qd.summary || {};
  const sc = document.getElementById('bldSumCount');
  if (sc) sc.checked = s.count !== false;
  document.getElementById('bldAggRows').innerHTML = '';
  (s.aggs || []).forEach(function (a) { bldAddAggRow({ col: a.column, agg: a.agg }); });
  // filters：将旧式“同一列 gte + lte 两个动态参数”合并为单行 between
  const mergedFilt = [];
  const rawFilt = (qd.filters || []).filter(function (f) { return f && f.column; });
  const skipIdx = {};
  for (let i = 0; i < rawFilt.length; i++) {
    const fi = rawFilt[i];
    if (skipIdx[i] || fi.fixed) { mergedFilt.push(fi); continue; }
    const opLo = String(fi.op || '').toLowerCase();
    if (!(opLo === 'gte' || opLo === 'gt' || opLo === 'lte' || opLo === 'lt')) { mergedFilt.push(fi); continue; }
    // 找互补伙伴：同列，gt<->lt / gte<->lte
    const comp = (opLo === 'gte' || opLo === 'gt') ? ((opLo === 'gte') ? 'lte' : 'lt') : ((opLo === 'lte') ? 'gte' : 'gt');
    let j = -1;
    for (let k = i + 1; k < rawFilt.length; k++) {
      if (rawFilt[k].column === fi.column && String(rawFilt[k].op || '').toLowerCase() === comp && !rawFilt[k].fixed) { j = k; break; }
    }
    if (j === -1) { mergedFilt.push(fi); continue; }
    const fj = rawFilt[j];
    const lowIsStart = (opLo === 'gte' || opLo === 'gt');
    const startF = lowIsStart ? fi : fj;
    const endF = lowIsStart ? fj : fi;
    skipIdx[j] = true;
    mergedFilt.push({
      column: fi.column, op: 'between', fixed: false,
      param: startF.param || 'start_time', param2: endF.param || 'end_time',
      default: startF.default || '', default2: endF.default || '',
      required: !!(startF.required || endF.required), desc: fi.desc || '',
    });
  }
  document.getElementById('bldFiltRows').innerHTML = '';
  mergedFilt.forEach(function (f) {
    if (!f || !f.column) return;
    // 老数据若用「两个 gte/lte 行」表达时间段，升级为单行 between
    if (!f.fixed && f.op === 'between') {
      bldAddFilter({
        field: f.column, op: 'between', src: 'param',
        param: f.param, param2: f.param2, default: f.default, default2: f.default2,
        required: f.required, desc: f.desc,
      });
      return;
    }
    bldAddFilter({
      field: f.column,
      op: f.op,
      src: f.fixed ? 'fixed' : 'param',
      param: f.param,
      default: f.default,
      value: f.value,
      required: f.required,
      desc: f.desc,
    });
  });
  bldFiltEmpty();
  bldRefreshTestParams();
}

function builderEditRoute(path) {
  const routes = window.__customRoutesCache || [];
  const route = routes.find(function (r) { return r.route_path === path; });
  if (!route) { loadCustomRoutes().then(function () { builderEditRoute(path); }); return; }
  let qd = null;
  try { qd = typeof route.query_def === 'string' ? JSON.parse(route.query_def || '{}') : (route.query_def || null); } catch (e) { qd = null; }
  if (!qd || !qd.table) { showToast('该路由不是可视化定义，无法在构造器中编辑', false); return; }
  // 记录基本信息
  BLD_EDIT_PATH = route.route_path || '';
  BLD_RENDER_KEY = '';
  window.__bldBasic = { desc: route.description || '', enabled: !(route.enabled === 0), limit: route.max_rows || qd.limit || 1000, table: qd.table };
  // 切到构造器 tab 并回填
  switchApiSubTab('builder');
  const doFill = function () {
    builderRender();
    const pre = window.__bldBasic || {};
    if (pre) {
      const p = document.getElementById('bldPath'); if (p) p.value = BLD_EDIT_PATH;
      const d = document.getElementById('bldDesc'); if (d) d.value = pre.desc || '';
      const e = document.getElementById('bldEnabled'); if (e) e.checked = !!pre.enabled;
      const l = document.getElementById('bldLimit'); if (l) l.value = pre.limit || 1000;
    }
    bldRestoreQd(qd);
    const t = bldCurrentTable();
    BLD_RENDER_KEY = (BLD_EDIT_PATH || '*') + '|' + (t || '');
  };
  setTimeout(function () {
    if (!BLD_CATALOG) { builderLoadCatalogThen(qd.table); setTimeout(doFill, 150); } else doFill();
  }, 80);
}


// ==============================
//  一生足迹：轨迹地图（设备「访问」入口，db_viewer#footprint-map）
// ==============================
const FP_MAP_GEO_URL = '/api/ha_data_store/footprint/geo';
// 中国整体范围（省/市两级底图固定投影，轨迹落点才稳定）
const FP_MAP_BBOX = { minLon: 73.4, maxLon: 135.2, minLat: 3.8, maxLat: 53.6 };
let _fpMapGeo = null;
let _fpMapGeoFailed = false;

async function fpMapLoadGeo() {
  if (_fpMapGeo || _fpMapGeoFailed) return _fpMapGeo;
  try {
    const resp = await fetch(FP_MAP_GEO_URL, { cache: 'force-cache' });
    if (!resp.ok) { _fpMapGeoFailed = true; return null; }
    _fpMapGeo = await resp.json();
    return _fpMapGeo;
  } catch (e) {
    _fpMapGeoFailed = true;
    return null;
  }
}

async function fpMapOpen() {
  const modal = document.getElementById('fpMapModal');
  if (!modal) return;
  modal.style.display = 'flex';
  try {
    const resp = await fetch('/api/ha_data_store/footprint/users');
    const json = await resp.json();
    const sel = document.getElementById('fpMapUser');
    if (sel && json.success) {
      const cur = sel.value;
      sel.innerHTML = '<option value="">全部用户</option>'
        + (json.items || []).map(function (u) {
          return '<option value="' + escAttr(u.user) + '">' + escHtml(u.user)
            + '（' + (u.point_count || 0) + ' 点）</option>';
        }).join('');
      if (cur) sel.value = cur;
    }
  } catch (e) { /* 用户列表失败不影响绘图 */ }
  fpMapRender();
}

function fpMapClose() {
  // 纯地图模式（被 HA 的 iframe 悬浮窗嵌入）：通知父页面收起悬浮窗
  if (document.body.classList.contains('fp-map-only')) {
    try { parent.postMessage({ type: 'hds-fp-map-close' }, '*'); } catch (e) { /* ignore */ }
    return;
  }
  const modal = document.getElementById('fpMapModal');
  if (modal) modal.style.display = 'none';
  const panel = document.getElementById('fpSubwayPanel');
  if (panel) panel.style.display = 'none';
}

// ==============================
//  地铁补全：检测断档 → 逐个日期 查看 / 补全 / 忽略
// ==============================
const FP_SUBWAY_API = '/api/ha_data_store/footprint/subway';
// 候选列表里每个日期对应的 user（下拉选「全部用户」时用它回填）
let _fpSubwayUsers = {};
let _fpSubwayDates = [];      // 当前待补全的日期（一键补全用）
let _fpSubwayFilled = [];     // 当前已补全的记录（一键撤销用）

function _fpSubwayUser(day) {
  const picked = (document.getElementById('fpMapUser') || {}).value || '';
  if (picked) return picked;
  return (day && _fpSubwayUsers[day]) || '';
}

function fpSubwayToggle() {
  const panel = document.getElementById('fpSubwayPanel');
  if (!panel) return;
  if (panel.style.display === 'block') { panel.style.display = 'none'; return; }
  panel.style.display = 'block';
  panel.innerHTML = '<div style="padding:14px;color:var(--text2)">正在检测 GPS 断档并匹配地铁线路…</div>';
  fpSubwayLoad();
}

async function fpSubwayLoad() {
  const panel = document.getElementById('fpSubwayPanel');
  if (!panel) return;
  const user = _fpSubwayUser();
  try {
    const q = user ? '?user=' + encodeURIComponent(user) : '';
    const results = await Promise.all([
      fetch(FP_SUBWAY_API + '/candidates' + q).then(function (r) { return r.json(); }),
      fetch(FP_SUBWAY_API + '/filled' + q).then(function (r) { return r.json(); }).catch(function () { return { items: [] }; }),
    ]);
    const json = results[0];
    const filledItems = (results[1] && results[1].items) || [];
    if (!json.success) {
      panel.innerHTML = '<div style="padding:14px;color:#e74c3c">检测失败：' + escHtml(json.error || '') + '</div>';
      return;
    }
    const items = json.items || [];
    if (!items.length) {
      _fpSubwayDates = [];
      _fpSubwayFilled = filledItems;
      let empty = '<div style="padding:14px;color:var(--text2)">没有可补全的地铁断档 🎉<br>'
        + '<span style="font-size:12px">（断档需 ≥3 分钟且 ≥1km，且前后在站点 600m 内）</span>';
      if (filledItems.length) {
        empty += '<div style="margin-top:14px;border-top:1px solid var(--border);padding-top:10px;display:flex;align-items:center;gap:8px">'
          + '<b style="color:var(--accent)">已补全（可撤销）</b>'
          + '<button class="btn-accent" style="margin-left:auto;padding:2px 8px;font-size:12px;background:#c0392b;border-color:#c0392b" onclick="fpSubwayUndoAll()">⛔ 全部撤销</button>'
          + '</div>';
        filledItems.forEach(function (f) {
          empty += '<div style="display:flex;align-items:center;gap:8px;margin-top:6px">'
            + '<b>' + f.date + '</b>'
            + '<span style="font-size:12px;color:var(--text2)">' + f.points + ' 点 · ' + f.distance_subway_km + ' km</span>'
            + '<button class="btn-accent" style="margin-left:auto;padding:2px 9px;font-size:12px;background:#c0392b;border-color:#c0392b" onclick="fpSubwayUndo(\'' + f.date + '\')">撤销</button>'
            + '</div>';
        });
      }
      panel.innerHTML = empty + '</div>';
      return;
    }
    const byDate = {};
    _fpSubwayUsers = {};
    items.forEach(function (it) {
      (byDate[it.date] = byDate[it.date] || []).push(it);
      if (it.user) _fpSubwayUsers[it.date] = it.user;
    });
    const days = Object.keys(byDate).sort().reverse();
    _fpSubwayDates = days.slice();
    _fpSubwayFilled = filledItems;
    let html = '<div style="display:flex;align-items:center;gap:6px;padding:10px;border-bottom:1px solid var(--border);position:sticky;top:0;background:var(--card);z-index:2;flex-wrap:wrap">'
      + '<b style="color:var(--accent)">🧩 待补全 ' + days.length + ' 天 / ' + items.length + ' 段</b>'
      + '<button class="btn-accent" style="padding:2px 8px;font-size:12px;background:#8e44ad;border-color:#8e44ad" onclick="fpSubwayManualToggle()" title="手动指定站点与时间段补全">✏️ 手动补全</button>'
      + '<button class="btn-accent" style="padding:2px 8px;font-size:12px;background:#2d7d46;border-color:#2d7d46" onclick="fpSubwayFillAll()" title="补全全部待补全日期">⚡ 全部补全</button>'
      + (filledItems.length ? '<button class="btn-accent" style="padding:2px 8px;font-size:12px;background:#c0392b;border-color:#c0392b" onclick="fpSubwayUndoAll()" title="撤销全部已补全日期">⛔ 全部撤销</button>' : '')
      + '<button style="margin-left:auto;background:transparent;border:none;color:var(--text2);font-size:18px;cursor:pointer" onclick="fpSubwayToggle()" title="关闭">✕</button>'
      + '</div>';
    days.forEach(function (day) {
      const list = byDate[day];
      const tm = list.reduce(function (s, i) { return s + i.minutes; }, 0);
      const tk = list.reduce(function (s, i) { return s + i.distance_km; }, 0);
      html += '<div style="padding:10px;border-bottom:1px solid var(--border)">'
        + '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">'
        + '<b>' + day + '</b>'
        + '<span style="font-size:12px;color:var(--text2)">' + list.length + ' 段 · ' + Math.round(tm) + ' 分 · ' + tk.toFixed(1) + ' km</span>'
        + '<span style="margin-left:auto;display:flex;gap:6px">'
        + '<button class="btn-accent" style="padding:3px 9px;font-size:12px" onclick="fpSubwayView(\'' + day + '\')">查看</button>'
        + '<button class="btn-accent" style="padding:3px 9px;font-size:12px;background:#2d7d46;border-color:#2d7d46" onclick="fpSubwayFill(\'' + day + '\')">补全</button>'
        + '<button class="btn-accent" style="padding:3px 9px;font-size:12px;background:#c0392b;border-color:#c0392b" onclick="fpSubwayIgnore(\'' + day + '\')">忽略</button>'
        + '</span></div>'
        + '<div style="font-size:12px;color:var(--text2);margin-top:5px;line-height:1.7">'
        + list.map(function (i) {
            return i.from_time + '~' + i.to_time + ' · ' + i.distance_km + 'km · '
              + escHtml(i.from_station) + ' → ' + escHtml(i.to_station)
              + ' <span style="color:var(--text3)">(' + escHtml(i.line_name || i.line) + ' · 轨道 ' + i.segment_km + 'km)</span>';
          }).join('<br>')
        + '</div></div>';
    });
    // 已补全区（可撤销）
    if (filledItems.length) {
      html += '<div style="padding:10px;border-top:2px solid var(--border);background:rgba(255,255,255,.02)">'
        + '<b style="color:var(--accent);font-size:13px">已补全（可撤销）</b></div>';
      filledItems.forEach(function (f) {
        html += '<div style="padding:8px 10px;border-bottom:1px solid var(--border);display:flex;align-items:center;gap:8px">'
          + '<b>' + f.date + '</b>'
          + '<span style="font-size:12px;color:var(--text2)">' + f.points + ' 点 · ' + f.distance_subway_km + ' km</span>'
          + '<button class="btn-accent" style="margin-left:auto;padding:3px 9px;font-size:12px;background:#c0392b;border-color:#c0392b" onclick="fpSubwayUndo(\'' + f.date + '\')">撤销</button>'
          + '</div>';
      });
    }
    panel.innerHTML = html;
  } catch (e) {
    panel.innerHTML = '<div style="padding:14px;color:#e74c3c">检测失败：' + escHtml(String(e)) + '</div>';
  }
}

// 一键补全：把当前列表里所有待补全日期一次补完（按 user 分组提交）
async function fpSubwayFillAll() {
  const dates = _fpSubwayDates || [];
  if (!dates.length) { showToast('没有待补全的日期', false); return; }
  if (!await HdsDialog.confirm('补全全部 ' + dates.length + ' 天？\n（已补全的日期会先自动清除再重补）')) return;
  const byUser = {};
  dates.forEach(function (d) {
    const u = _fpSubwayUser(d);
    if (!u) return;
    (byUser[u] = byUser[u] || []).push(d);
  });
  const panel = document.getElementById('fpSubwayPanel');
  if (panel) panel.style.opacity = '0.6';
  let filled = 0, km = 0, failed = 0;
  for (const [user, ds] of Object.entries(byUser)) {
    try {
      const resp = await fetch(FP_SUBWAY_API + '/fill', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user: user, dates: ds }),
      });
      const json = await resp.json();
      if (json.success) {
        filled += json.filled || 0;
        km += json.km || 0;
      } else {
        failed += ds.length;
      }
    } catch (e) {
      failed += ds.length;
    }
  }
  if (panel) panel.style.opacity = '1';
  showToast('已补全 ' + filled + ' 点 / ' + Number(km).toFixed(1) + ' km'
    + (failed ? '（' + failed + ' 天失败）' : ''), filled > 0);
  fpMapRender();
  fpSubwayLoad();
}

// 一键撤销：把当前所有已补全日期一次撤销
async function fpSubwayUndoAll() {
  const filled = _fpSubwayFilled || [];
  if (!filled.length) { showToast('没有已补全的记录', false); return; }
  if (!await HdsDialog.confirm('撤销全部 ' + filled.length + ' 天的补全？\n（补点会被删除，被忽略的中间点会恢复）')) return;
  const byUser = {};
  filled.forEach(function (f) {
    const u = f.user || '';
    if (!u) return;
    (byUser[u] = byUser[u] || []).push(f.date);
  });
  const panel = document.getElementById('fpSubwayPanel');
  if (panel) panel.style.opacity = '0.6';
  let removed = 0, failed = 0;
  for (const [user, ds] of Object.entries(byUser)) {
    try {
      const resp = await fetch(FP_SUBWAY_API + '/ignore', {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user: user, dates: ds }),
      });
      const json = await resp.json();
      if (json.success) removed += json.removed || 0;
      else failed += ds.length;
    } catch (e) {
      failed += ds.length;
    }
  }
  if (panel) panel.style.opacity = '1';
  showToast('已撤销 ' + removed + ' 个补全点' + (failed ? '（' + failed + ' 天失败）' : ''), removed > 0);
  fpMapRender();
  fpSubwayLoad();
}

// ===== 手动补全 =====
let _fpSubwayStations = null;

async function fpSubwayManualToggle() {
  const form = document.getElementById('fpSubwayManualForm');
  if (!form) return;
  if (form.style.display === 'block') { form.style.display = 'none'; return; }
  form.style.display = 'block';
  const d = document.getElementById('fpManualDate');
  if (d && !d.value) {
    const cur = (document.getElementById('fpMapDate') || {}).value || '';
    d.value = cur || new Date().toISOString().slice(0, 10);
  }
  await fpSubwayLoadStations();
}

async function fpSubwayLoadStations() {
  if (_fpSubwayStations) return;
  const user = _fpSubwayUser() || '';
  try {
    const resp = await fetch(FP_SUBWAY_API + '/stations'
      + (user ? '?user=' + encodeURIComponent(user) : ''));
    const json = await resp.json();
    _fpSubwayStations = json.items || [];
    const from = document.getElementById('fpManualFrom');
    const to = document.getElementById('fpManualTo');
    const opts = _fpSubwayStations.map(function (s) {
      return '<option value="' + escAttr(s.name) + '">' + escHtml(s.name)
        + '（' + escHtml((s.lines || []).join('/')) + '）</option>';
    }).join('');
    if (from) from.innerHTML = opts;
    if (to) { to.innerHTML = opts; if (to.options.length > 1) to.selectedIndex = 1; }
  } catch (e) {
    const hint = document.getElementById('fpManualHint');
    if (hint) hint.textContent = '站点加载失败：' + e;
  }
}

async function fpSubwayManualSubmit() {
  const hint = document.getElementById('fpManualHint');
  const user = _fpSubwayUser();
  if (!user) { if (hint) hint.textContent = '请先选择用户'; return; }
  const body = {
    user: user,
    date: (document.getElementById('fpManualDate') || {}).value || '',
    from_station: (document.getElementById('fpManualFrom') || {}).value || '',
    to_station: (document.getElementById('fpManualTo') || {}).value || '',
    from_time: (document.getElementById('fpManualFromTime') || {}).value || '',
    to_time: (document.getElementById('fpManualToTime') || {}).value || '',
  };
  if (!body.date || !body.from_station || !body.to_station) {
    if (hint) hint.textContent = '请选择日期和两个站点';
    return;
  }
  if (hint) hint.textContent = '补全中...';
  try {
    const resp = await fetch(FP_SUBWAY_API + '/manual', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '补全失败：' + (json.error || resp.status);
      return;
    }
    if (hint) hint.textContent = '已补全 ' + json.filled + ' 点 / ' + json.km + ' km（'
      + json.from_station + ' → ' + json.to_station + '）';
    fpMapRender();
    fpSubwayLoad();
  } catch (e) {
    if (hint) hint.textContent = '补全失败：' + e;
  }
}

async function fpSubwayUndo(day) {
  const user = _fpSubwayUser(day);
  if (!user) { showToast('该日期没有对应用户，请在上方选择用户', false); return; }
  try {
    const resp = await fetch(FP_SUBWAY_API + '/ignore', {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user: user, dates: [day] }),
    });
    const json = await resp.json();
    if (!json.success) { showToast(json.error || '撤销失败', false); return; }
    showToast('已撤销 ' + day + '（删除 ' + (json.removed || 0) + ' 个补全点）', true);
    fpMapRender();
    fpSubwayLoad();
  } catch (e) {
    showToast('撤销失败：' + e, false);
  }
}

function fpSubwayView(day) {
  const d = document.getElementById('fpMapDate');
  if (d) { d.value = day; }
  fpMapRender();
}

async function fpSubwayFill(day) {
  const user = _fpSubwayUser();
  if (!user) { showToast('请先在上方选择用户', false); return; }
  try {
    const resp = await fetch(FP_SUBWAY_API + '/fill', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user: user, dates: [day] }),
    });
    const json = await resp.json();
    if (!json.success) { showToast(json.error || '补全失败', false); return; }
    showToast('已补全 ' + (json.filled || 0) + ' 点 / ' + (json.km || 0) + ' km', true);
    const d = document.getElementById('fpMapDate');
    if (d) { d.value = day; }
    fpMapRender();
    fpSubwayLoad();
  } catch (e) {
    showToast('补全失败：' + e, false);
  }
}

async function fpSubwayIgnore(day) {
  const user = _fpSubwayUser(day);
  if (!user) { showToast('该日期没有对应用户，请在上方选择用户', false); return; }
  try {
    const resp = await fetch(FP_SUBWAY_API + '/ignore', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user: user, dates: [day], reason: 'manual' }),
    });
    const json = await resp.json();
    if (!json.success) { showToast(json.error || '忽略失败', false); return; }
    showToast('已忽略 ' + day, true);
    fpSubwayLoad();
  } catch (e) {
    showToast('忽略失败：' + e, false);
  }
}

// ---- 轨迹地图：视窗 / 缩放 / 平移 ----
let _fpMapView = null;        // 当前视窗 {minLon,maxLon,minLat,maxLat}
let _fpMapAutoView = null;    // 自适应视窗（双击重置）
let _fpMapPoints = [];        // 当天点
let _fpMapDaily = {};
let _fpMapBound = false;

function _fpMapComputeView(points) {
  if (!points || !points.length) {
    return {
      minLon: FP_MAP_BBOX.minLon, maxLon: FP_MAP_BBOX.maxLon,
      minLat: FP_MAP_BBOX.minLat, maxLat: FP_MAP_BBOX.maxLat,
    };
  }
  let minLon = Infinity, maxLon = -Infinity, minLat = Infinity, maxLat = -Infinity;
  points.forEach(function (p) {
    const lon = Number(p.lon), lat = Number(p.lat);
    if (!isFinite(lon) || !isFinite(lat)) return;
    if (lon < minLon) minLon = lon;
    if (lon > maxLon) maxLon = lon;
    if (lat < minLat) minLat = lat;
    if (lat > maxLat) maxLat = lat;
  });
  if (!isFinite(minLon)) {
    return {
      minLon: FP_MAP_BBOX.minLon, maxLon: FP_MAP_BBOX.maxLon,
      minLat: FP_MAP_BBOX.minLat, maxLat: FP_MAP_BBOX.maxLat,
    };
  }
  const spanLon = Math.max(maxLon - minLon, 0.01);
  const spanLat = Math.max(maxLat - minLat, 0.01);
  return {
    minLon: minLon - spanLon * 0.15, maxLon: maxLon + spanLon * 0.15,
    minLat: minLat - spanLat * 0.15, maxLat: maxLat + spanLat * 0.15,
  };
}

// 把视窗扩成与 canvas 相同的宽高比（保持等比例，避免跨城市被拉伸变形）
function _fpMapFitAspect(view, W, H) {
  const spanLon = Math.max(view.maxLon - view.minLon, 1e-9);
  const spanLat = Math.max(view.maxLat - view.minLat, 1e-9);
  const centerLat = (view.minLat + view.maxLat) / 2;
  const cosLat = Math.max(0.2, Math.cos(centerLat * Math.PI / 180));
  const target = Math.max(1, W) / Math.max(1, H);   // canvas 宽高比
  const geo = (spanLon * cosLat) / spanLat;         // 视窗地理宽高比
  let newLon = spanLon;
  let newLat = spanLat;
  if (geo < target) {
    newLon = (target * spanLat) / cosLat;           // 太窄 → 横向扩展
  } else if (geo > target) {
    newLat = (spanLon * cosLat) / target;           // 太扁 → 纵向扩展
  }
  const cLon = (view.minLon + view.maxLon) / 2;
  const cLat = (view.minLat + view.maxLat) / 2;
  return {
    minLon: cLon - newLon / 2, maxLon: cLon + newLon / 2,
    minLat: cLat - newLat / 2, maxLat: cLat + newLat / 2,
  };
}

function _fpMapBind(canvas) {
  if (_fpMapBound) return;
  _fpMapBound = true;

  // 滚轮缩放：以鼠标位置为中心重算视窗后重绘（放大后依然清晰，不是拉伸位图）
  canvas.addEventListener('wheel', function (e) {
    if (!_fpMapView) return;
    e.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const mx = (e.clientX - rect.left) / Math.max(1, rect.width);
    const my = (e.clientY - rect.top) / Math.max(1, rect.height);
    const v = _fpMapView;
    const lon = v.minLon + mx * (v.maxLon - v.minLon);
    const lat = v.maxLat - my * (v.maxLat - v.minLat);
    const factor = e.deltaY < 0 ? 0.82 : 1 / 0.82;
    const newW = (v.maxLon - v.minLon) * factor;
    const newH = (v.maxLat - v.minLat) * factor;
    if (newW < 0.0008 || newH < 0.0006) return;          // 已到最大放大
    const maxSpan = Math.max(
      FP_MAP_BBOX.maxLon - FP_MAP_BBOX.minLon,
      FP_MAP_BBOX.maxLat - FP_MAP_BBOX.minLat
    ) * 3;
    if (newW > maxSpan) return;                           // 已到最大缩小
    _fpMapView = _fpMapFitAspect({
      minLon: lon - mx * newW, maxLon: lon + (1 - mx) * newW,
      minLat: lat - (1 - my) * newH, maxLat: lat + my * newH,
    }, canvas.width, canvas.height);
    fpMapDraw();
  }, { passive: false });

  // 拖动平移
  let drag = null;
  canvas.addEventListener('pointerdown', function (e) {
    if (e.button !== 0 || !_fpMapView) return;
    drag = { x: e.clientX, y: e.clientY, view: Object.assign({}, _fpMapView) };
    try { canvas.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
    canvas.style.cursor = 'grabbing';
  });
  canvas.addEventListener('pointermove', function (e) {
    if (!drag) return;
    const rect = canvas.getBoundingClientRect();
    const dx = (e.clientX - drag.x) / Math.max(1, rect.width)
      * (drag.view.maxLon - drag.view.minLon);
    const dy = (e.clientY - drag.y) / Math.max(1, rect.height)
      * (drag.view.maxLat - drag.view.minLat);
    _fpMapView = {
      minLon: drag.view.minLon - dx, maxLon: drag.view.maxLon - dx,
      minLat: drag.view.minLat + dy, maxLat: drag.view.maxLat + dy,
    };
    fpMapDraw();
  });
  const stopDrag = function () { drag = null; canvas.style.cursor = 'grab'; };
  canvas.addEventListener('pointerup', stopDrag);
  canvas.addEventListener('pointercancel', stopDrag);
  // 双击重置为自适应视图
  canvas.addEventListener('dblclick', function () {
    if (_fpMapAutoView) {
      _fpMapView = Object.assign({}, _fpMapAutoView);
      fpMapDraw();
    }
  });
  canvas.style.cursor = 'grab';

  // 窗口/容器尺寸变化时同步 canvas 像素尺寸（避免 CSS 拉伸导致模糊）
  const fit = function () { _fpMapFitCanvas(canvas); };
  if (window.ResizeObserver) {
    try { new ResizeObserver(fit).observe(canvas); } catch (err) { /* ignore */ }
  }
  window.addEventListener('resize', fit);
}

function _fpMapFitCanvas(canvas) {
  const rect = canvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const w = Math.max(320, Math.round(rect.width));
  const h = Math.max(240, Math.round(rect.height));
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
    // 画布比例变了：视窗重新适配，避免拉伸
    if (_fpMapView) _fpMapView = _fpMapFitAspect(_fpMapView, w, h);
    if (_fpMapAutoView) _fpMapAutoView = _fpMapFitAspect(_fpMapAutoView, w, h);
    fpMapDraw();
  }
}

// ------------------------------------------------------------------ //
//  到访城市：底图按「总停留时长」填色                                    //
// ------------------------------------------------------------------ //
let _fpVisitedCities = null;   // { "西安市": {total_hours, visits, days, ...} }

function fpCityFillColor(vc) {
  const h = +(vc && vc.total_hours) || 0;
  const pts = +(vc && vc.point_count) || 0;
  if (h >= 2000) return 'rgba(200,30,30,.85)';   // 常驻（>80 天）
  if (h >= 200) return 'rgba(230,120,30,.8)';    // 经常去（>8 天）
  if (h >= 20) return 'rgba(235,190,40,.75)';    // 去过几次
  if (h > 0) return 'rgba(150,200,90,.72)';      // 短暂停留
  if (pts > 0) return 'rgba(110,165,205,.55)';   // 仅路过（有轨迹点，无停留）
  return 'rgba(120,180,90,.7)';
}

async function fpMapShowCities() {
  const modal = document.getElementById('fpMapModal');
  if (!modal) return;
  const hint = document.getElementById('fpMapHint');
  if (_fpVisitedCities) {          // 再点一次关闭
    _fpVisitedCities = null;
    if (hint) hint.textContent = '';
    fpMapDraw();
    return;
  }
  modal.style.display = 'flex';
  const canvasEl = document.getElementById('fpMapCanvas');
  if (canvasEl && typeof _fpMapBind === 'function') _fpMapBind(canvasEl);
  await fpMapLoadGeo();
  if (hint) hint.textContent = '统计到访城市…';
  try {
    const userEl = document.getElementById('fpMapUser');
    const user = userEl ? String(userEl.value || '').trim() : '';
    let url = FP_API + '/cities';
    if (user) url += '?user=' + encodeURIComponent(user);
    const resp = await fetch(url);
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '失败：' + (json.error || resp.status);
      return;
    }
    const map = {};
    (json.items || []).forEach(function (it) {
      if (it && it.city) map[it.city] = it;
    });
    _fpVisitedCities = map;
    const n = Object.keys(map).length;
    if (!n) {
      if (hint) hint.textContent = '没有到访城市（先导入足迹数据）';
      return;
    }
    // 视窗切到「所有到访城市」的范围
    let minLon = Infinity, maxLon = -Infinity, minLat = Infinity, maxLat = -Infinity;
    const geo = _fpMapGeo;
    if (geo && geo.features) {
      geo.features.forEach(function (f) {
        const nm = (f && f.properties && f.properties.name) || '';
        if (!map[nm]) return;
        const g = f.geometry || {};
        const coords = g.type === 'Polygon' ? g.coordinates
          : (g.type === 'MultiPolygon' ? [].concat.apply([], g.coordinates || []) : []);
        (coords || []).forEach(function (ring) {
          (ring || []).forEach(function (pt) {
            if (!pt) return;
            minLon = Math.min(minLon, pt[0]); maxLon = Math.max(maxLon, pt[0]);
            minLat = Math.min(minLat, pt[1]); maxLat = Math.max(maxLat, pt[1]);
          });
        });
      });
    }
    if (isFinite(minLon) && canvasEl) {
      _fpMapView = _fpMapFitAspect(
        { minLon: minLon, maxLon: maxLon, minLat: minLat, maxLat: maxLat },
        canvasEl.width, canvasEl.height
      );
      if (typeof _fpMapAutoView !== 'undefined') _fpMapAutoView = _fpMapView;
    }
    fpMapDraw();
    if (hint) hint.textContent = '🏙 已到访 ' + n + ' 个城市（再点一次取消）';
  } catch (e) {
    if (hint) hint.textContent = '失败：' + e;
  }
}

// ------------------------------------------------------------------ //
//  热力图叠加层（次数 / 停留时长），跑在独立 canvas 上                  //
// ------------------------------------------------------------------ //
let _fpHeatData = null;      // {points:[{lng,lat,count}], max, weight}

function _fpMapProjector() {
  const canvas = document.getElementById('fpMapCanvas');
  if (!canvas) return null;
  const v = _fpMapView || FP_MAP_BBOX;
  const vw = Math.max(v.maxLon - v.minLon, 1e-9);
  const vh = Math.max(v.maxLat - v.minLat, 1e-9);
  const centerLat = (v.minLat + v.maxLat) / 2;
  const cosLat = Math.max(0.2, Math.cos(centerLat * Math.PI / 180));
  const W = canvas.width;
  const H = canvas.height;
  const k = Math.min(W / (vw * cosLat), H / vh);
  const offsetX = (W - vw * k * cosLat) / 2;
  const offsetY = (H - vh * k) / 2;
  return {
    W: W, H: H, spanLon: vw, spanLat: vh, k: k, cosLat: cosLat,
    px: function (lon) { return (lon - v.minLon) * k * cosLat + offsetX; },
    py: function (lat) { return (v.maxLat - lat) * k + offsetY; },
  };
}

// 256 级色阶：蓝 → 青 → 绿 → 黄 → 红
function _fpHeatPalette() {
  if (window._fpHeatPal) return window._fpHeatPal;
  const stops = [[0, 0, 255], [0, 255, 255], [0, 255, 0], [255, 255, 0], [255, 0, 0]];
  const out = [];
  for (let i = 0; i < 256; i++) {
    const t = i / 255 * (stops.length - 1);
    const k = Math.floor(t);
    const f = t - k;
    const a = stops[k];
    const b = stops[Math.min(k + 1, stops.length - 1)];
    out.push([
      a[0] + (b[0] - a[0]) * f,
      a[1] + (b[1] - a[1]) * f,
      a[2] + (b[2] - a[2]) * f,
    ]);
  }
  window._fpHeatPal = out;
  return out;
}

function fpHeatDraw(points, maxCount) {
  const mapCanvas = document.getElementById('fpMapCanvas');
  const heat = document.getElementById('fpHeatCanvas');
  if (!mapCanvas || !heat) return;
  const pr = _fpMapProjector();
  if (!pr) return;

  heat.width = pr.W;
  heat.height = pr.H;
  const ctx = heat.getContext('2d');
  ctx.clearRect(0, 0, pr.W, pr.H);
  if (!points || !points.length) return;

  const maxV = Math.max(1, +maxCount || 1);
  const gridDeg = +(_fpHeatData && _fpHeatData.grid) || 0.001;
  const gridPx = pr.W * gridDeg / Math.max(pr.spanLon || 0.01, 1e-9);
  const unit = (_fpHeatData && _fpHeatData.weight === 'dwell') ? '分钟' : '次';

  // ---- 径向渐变叠加（高德 / heatmap.js 的做法） ----
  // 半径按像素固定，随缩放只做温和变化（0.7~1.6 倍基准 30px）：
  //   缩小时半径小 → 圆密集重叠，平滑；
  //   放大时半径最多 48px → 不会像上一版 260px 那样糊成一片。
  // 每个点多画 3 层同心圆（内浓外淡），格子间距变大时也有柔和过渡，不是硬点阵。
  const tmp = document.createElement('canvas');
  tmp.width = pr.W;
  tmp.height = pr.H;
  const tctx = tmp.getContext('2d');
  const zoomFactor = Math.min(1.6, Math.max(0.7, gridPx / 10));
  const baseR = 30 * zoomFactor;
  const layers = [[1.0, 0.26], [0.72, 0.16], [0.46, 0.11]];
  points.forEach(function (p) {
    const x = pr.px(+p.lng);
    const y = pr.py(+p.lat);
    const pad = baseR + 10;
    if (x < -pad || y < -pad || x > pr.W + pad || y > pr.H + pad) return;
    const ratio = Math.sqrt(Math.max(0, +(p.count || 0)) / maxV);
    const scale = 0.6 + 0.55 * ratio;
    layers.forEach(function (L) {
      const r = baseR * L[0] * scale;
      const g = tctx.createRadialGradient(x, y, 0, x, y, r);
      g.addColorStop(0, 'rgba(0,0,0,' + L[1] + ')');
      g.addColorStop(0.5, 'rgba(0,0,0,' + (L[1] * 0.45) + ')');
      g.addColorStop(1, 'rgba(0,0,0,0)');
      tctx.fillStyle = g;
      tctx.beginPath();
      tctx.arc(x, y, r, 0, Math.PI * 2);
      tctx.fill();
    });
  });

  // 按 alpha 查色阶
  const img = tctx.getImageData(0, 0, pr.W, pr.H);
  const pal = _fpHeatPalette();
  for (let i = 0; i < img.data.length; i += 4) {
    const a = img.data[i + 3];
    if (!a) continue;
    const c = pal[a];
    img.data[i] = c[0];
    img.data[i + 1] = c[1];
    img.data[i + 2] = c[2];
    img.data[i + 3] = Math.min(255, a * 2.2);
  }
  ctx.putImageData(img, 0, 0);

  fpHeatLegend(ctx, pr, maxV, unit);
}

// 热力图图例（右下角）：峰值 + 色带
function fpHeatLegend(ctx, pr, maxV, unit) {
  ctx.font = '12px sans-serif';
  ctx.textBaseline = 'alphabetic';
  ctx.fillStyle = 'rgba(20,26,38,.8)';
  ctx.fillRect(pr.W - 176, pr.H - 56, 164, 40);
  ctx.fillStyle = 'rgba(230,237,243,.8)';
  ctx.fillText('峰值 ' + Math.round(maxV) + ' ' + unit + ' / 格', pr.W - 166, pr.H - 36);
  const grd = ctx.createLinearGradient(pr.W - 166, 0, pr.W - 26, 0);
  grd.addColorStop(0, 'rgba(0,0,255,.9)');
  grd.addColorStop(0.5, 'rgba(0,255,0,.9)');
  grd.addColorStop(1, 'rgba(255,0,0,.9)');
  ctx.fillStyle = grd;
  ctx.fillRect(pr.W - 166, pr.H - 26, 140, 6);
}

// 视窗变化（拖动 / 缩放）后重绘热力层
function fpHeatRedrawIfOn() {
  if (!_fpHeatData) return;
  try {
    fpHeatDraw(_fpHeatData.points, _fpHeatData.max);
  } catch (e) { /* 尺寸未就绪时忽略 */ }
}

// 只收起工具条（热力图层保留）
function fpHeatHide() {
  const panel = document.getElementById('fpHeatPanel');
  if (panel) panel.style.display = 'none';
}

function fpHeatToggle() {
  const panel = document.getElementById('fpHeatPanel');
  if (!panel) return;
  // 只要不是 none 就认为在显示（防止被别的代码设成 block）
  const showing = panel.style.display && panel.style.display !== 'none';
  if (showing) {
    panel.style.display = 'none';
    return;
  }
  panel.style.display = 'flex';
  // 日期留空时用地图当前日期兜底
  const dEl = document.getElementById('fpMapDate');
  const day = dEl ? String(dEl.value || '').trim() : '';
  const sEl = document.getElementById('fpHeatStart');
  const eEl = document.getElementById('fpHeatEnd');
  if (sEl && !sEl.value && day) sEl.value = day;
  if (eEl && !eEl.value && day) eEl.value = day;
}

async function fpHeatApply() {
  const hint = document.getElementById('fpHeatHint');
  const mapHint = document.getElementById('fpMapHint');
  const weight = (document.getElementById('fpHeatWeight') || {}).value || 'count';
  const sEl = document.getElementById('fpHeatStart');
  const eEl = document.getElementById('fpHeatEnd');
  const start = sEl ? String(sEl.value || '').trim() : '';
  const end = eEl ? String(eEl.value || '').trim() : '';
  if (!start || !end) {
    if (hint) hint.textContent = '请先填起止日期';
    return;
  }
  let from = parseInt((document.getElementById('fpHeatFrom') || {}).value, 10);
  let to = parseInt((document.getElementById('fpHeatTo') || {}).value, 10);
  if (!isFinite(from)) from = 0;
  if (!isFinite(to)) to = 23;
  const grid = (document.getElementById('fpHeatGrid') || {}).value || '0.001';
  const userEl = document.getElementById('fpMapUser');
  const user = userEl ? String(userEl.value || '').trim() : '';

  if (hint) hint.textContent = '计算中…';
  if (mapHint) mapHint.textContent = '热力图计算中…';
  try {
    const base = FP_API.replace('/footprint', '');
    let url = base + '/heatmap'
      + '?start=' + encodeURIComponent(start)
      + '&end=' + encodeURIComponent(end)
      + '&weight=' + encodeURIComponent(weight)
      + '&hour_from=' + from
      + '&hour_to=' + to
      + '&grid=' + encodeURIComponent(grid)
      + '&limit=8000';
    if (user) url += '&user=' + encodeURIComponent(user);
    const resp = await fetch(url);
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '失败：' + (json.error || resp.status);
      if (mapHint) mapHint.textContent = '';
      return;
    }
    _fpHeatData = {
      points: json.points || [],
      max: json.max || 0,
      weight: weight,
      grid: +grid || 0.001,   // 半径按网格尺寸换算，跟随缩放
    };
    const heat = document.getElementById('fpHeatCanvas');
    if (heat) heat.style.display = 'block';
    fpHeatDraw(_fpHeatData.points, _fpHeatData.max);
    const unit = weight === 'dwell' ? '分钟' : '点';
    if (hint) hint.textContent = (json.cells || 0) + ' 格';
    if (mapHint) {
      mapHint.textContent = '🔥 热力图：' + (json.cells || 0) + ' 格，峰值 '
        + Math.round(json.max || 0) + ' ' + unit;
    }
  } catch (e) {
    if (hint) hint.textContent = '失败：' + e;
    if (mapHint) mapHint.textContent = '';
  }
}

function fpHeatClear() {
  _fpHeatData = null;
  const heat = document.getElementById('fpHeatCanvas');
  if (heat) {
    const ctx = heat.getContext('2d');
    ctx.clearRect(0, 0, heat.width, heat.height);
    heat.style.display = 'none';
  }
  const hint = document.getElementById('fpHeatHint');
  if (hint) hint.textContent = '';
  const mapHint = document.getElementById('fpMapHint');
  if (mapHint) mapHint.textContent = '';
}

// ------------------------------------------------------------------ //
//  常去地点：复用轨迹地图悬浮窗（同一套投影 / 拖动 / 缩放）              //
// ------------------------------------------------------------------ //
let _fpPlacesMode = false;
let _fpPlacesData = [];

// 从维护区「🗺 地图」或悬浮窗工具条「📍 常去地点」进入；再点一次切回轨迹
async function fpMapShowPlaces() {
  const modal = document.getElementById('fpMapModal');
  if (!modal) return;
  const hint = document.getElementById('fpMapHint');
  if (_fpPlacesMode) {
    _fpPlacesMode = false;
    _fpPlacesData = [];
    if (hint) hint.textContent = '';
    if (typeof fpMapRender === 'function') fpMapRender();
    return;
  }
  modal.style.display = 'flex';
  // 地点模式必须自己初始化：绑定滚轮/拖动 + 加载底图
  // （这两步原来只在 fpMapRender 里做，直接进来会「不能缩放、没有底图」）
  const canvasEl = document.getElementById('fpMapCanvas');
  if (canvasEl && typeof _fpMapBind === 'function') _fpMapBind(canvasEl);
  if (hint) hint.textContent = '加载底图与常去地点…';
  await fpMapLoadGeo();
  if (hint) hint.textContent = '加载常去地点…';
  try {
    const userEl = document.getElementById('fpMapUser');
    const user = userEl ? String(userEl.value || '').trim() : '';
    const resp = await fetch(FP_API + '/places'
      + (user ? '?user=' + encodeURIComponent(user) : ''));
    const json = await resp.json();
    const items = (json.items || []).filter(function (x) {
      return x && x.lon != null && x.lat != null
        && isFinite(x.lon) && isFinite(x.lat);
    });
    if (!items.length) {
      if (hint) hint.textContent = '没有地点：先到「配置 → 维护 → 常去地点」重建';
      return;
    }
    _fpPlacesData = items;
    _fpPlacesMode = true;
    let minLon = Infinity, maxLon = -Infinity, minLat = Infinity, maxLat = -Infinity;
    items.forEach(function (p) {
      minLon = Math.min(minLon, +p.lon); maxLon = Math.max(maxLon, +p.lon);
      minLat = Math.min(minLat, +p.lat); maxLat = Math.max(maxLat, +p.lat);
    });
    const padLon = Math.max(0.002, (maxLon - minLon) * 0.15);
    const padLat = Math.max(0.002, (maxLat - minLat) * 0.15);
    const box = {
      minLon: minLon - padLon, maxLon: maxLon + padLon,
      minLat: minLat - padLat, maxLat: maxLat + padLat,
    };
    const canvas = document.getElementById('fpMapCanvas');
    _fpMapView = (typeof _fpMapFitAspect === 'function' && canvas)
      ? _fpMapFitAspect(box, canvas.width, canvas.height)
      : box;
    if (typeof _fpMapAutoView !== 'undefined') _fpMapAutoView = _fpMapView;
    fpMapDraw();
    if (hint) hint.textContent = '📍 ' + items.length + ' 个地点（再点一次恢复轨迹）';
  } catch (e) {
    if (hint) hint.textContent = '加载失败：' + e;
  }
}

function fpMapDrawPlaces(px, py, ctx) {
  const items = (_fpPlacesData || []).filter(function (p) {
    return p && p.lon != null && p.lat != null;
  });
  if (!items.length) return;
  let maxMin = 1;
  items.forEach(function (p) {
    maxMin = Math.max(maxMin, +(p.total_minutes || 0));
  });
  // 小圆先画、大圆后画，避免大圆被盖住
  items.slice().sort(function (a, b) {
    return (+(a.total_minutes || 0)) - (+(b.total_minutes || 0));
  }).forEach(function (p) {
    const x = px(+p.lon);
    const y = py(+p.lat);
    const ratio = Math.sqrt((+(p.total_minutes || 0)) / maxMin);
    const r = 7 + 22 * ratio;
    const color = p.type === 'home' ? 'rgba(76,175,80,.55)'
      : p.type === 'work' ? 'rgba(33,150,243,.55)'
        : 'rgba(255,167,38,.48)';
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.strokeStyle = 'rgba(255,255,255,.8)';
    ctx.lineWidth = 1.4;
    ctx.stroke();

    const label = (p.name && String(p.name).trim())
      ? String(p.name)
      : (p.visits || 0) + ' 次';
    ctx.fillStyle = '#e6edf3';
    ctx.font = '13px sans-serif';
    ctx.textBaseline = 'middle';
    ctx.fillText(label, x + r + 6, y - 8);
    ctx.fillStyle = 'rgba(230,237,243,.62)';
    ctx.font = '11px sans-serif';
    ctx.fillText(Math.round((+(p.total_minutes || 0)) / 60) + ' 小时',
      x + r + 6, y + 9);
  });
  ctx.fillStyle = 'rgba(230,237,243,.72)';
  ctx.font = '12px sans-serif';
  ctx.textBaseline = 'alphabetic';
  ctx.fillText('圆越大 = 总停留越久（最多 '
    + Math.round(maxMin / 60) + ' 小时）', 14, ctx.canvas.height - 16);
}

function fpMapDraw() {
  const canvas = document.getElementById('fpMapCanvas');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const W = canvas.width;
  const H = canvas.height;
  ctx.fillStyle = '#0b1220';
  ctx.fillRect(0, 0, W, H);

  const v = _fpMapView || FP_MAP_BBOX;
  const vw = Math.max(v.maxLon - v.minLon, 1e-9);
  const vh = Math.max(v.maxLat - v.minLat, 1e-9);
  // 等比例投影：纬度 1° = k 像素，经度 1° = k·cos(中心纬度) 像素。
  // 旧写法（x 按经度、y 按纬度各自拉满）在跨城市（如西安→烟台，东西 12.5°、南北 3.2°）
  // 时会把地图横向压扁，看起来“扭曲”。
  const centerLat = (v.minLat + v.maxLat) / 2;
  const cosLat = Math.max(0.2, Math.cos(centerLat * Math.PI / 180));
  const k = Math.min(W / (vw * cosLat), H / vh);
  const offsetX = (W - vw * k * cosLat) / 2;
  const offsetY = (H - vh * k) / 2;
  const px = (lon) => (lon - v.minLon) * k * cosLat + offsetX;
  const py = (lat) => (v.maxLat - lat) * k + offsetY;

  // 1) 底图：省/市边界（文件不存在则跳过，只画轨迹）
  const geo = _fpMapGeo;
  if (geo && geo.features) {
    ctx.strokeStyle = '#2f4156';
    ctx.lineWidth = 0.9;
    const drawRing = function (ring) {
      if (!ring || ring.length < 2) return;
      ctx.beginPath();
      for (let i = 0; i < ring.length; i++) {
        const x = px(ring[i][0]);
        const y = py(ring[i][1]);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.closePath();
      ctx.stroke();
    };
    geo.features.forEach(function (f) {
      const g = (f && f.geometry) || {};
      if (g.type === 'Polygon') {
        (g.coordinates || []).forEach(drawRing);
      } else if (g.type === 'MultiPolygon') {
        (g.coordinates || []).forEach(function (poly) {
          (poly || []).forEach(drawRing);
        });
      }
    });

    // 到访城市：按「总停留时长」分级填色
    if (_fpVisitedCities) {
      ctx.save();
      ctx.globalAlpha = 0.40;
      geo.features.forEach(function (f) {
        const nm = (f && f.properties && f.properties.name) || '';
        const vc = _fpVisitedCities[nm];
        if (!vc) return;
        ctx.fillStyle = fpCityFillColor(vc);
        const g = (f && f.geometry) || {};
        const polys = g.type === 'Polygon' ? [g.coordinates]
          : (g.type === 'MultiPolygon' ? (g.coordinates || []) : []);
        polys.forEach(function (poly) {
          (poly || []).forEach(function (ring) {
            if (!ring || ring.length < 3) return;
            ctx.beginPath();
            for (let i = 0; i < ring.length; i++) {
              const x = px(ring[i][0]);
              const y = py(ring[i][1]);
              if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
            }
            ctx.closePath();
            ctx.fill();
          });
        });
      });
      ctx.restore();
    }
  }

  // 常去地点模式：底图照画，轨迹换成地点圆点
  if (_fpPlacesMode) {
    fpMapDrawPlaces(px, py, ctx);
    fpHeatRedrawIfOn();
    return;
  }

  // 2) 轨迹
  const pts = _fpMapPoints;
  if (pts.length >= 2) {
    ctx.strokeStyle = '#e94560';
    ctx.lineWidth = 2.5;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.beginPath();
    pts.forEach(function (p, i) {
      const x = px(p.lon);
      const y = py(p.lat);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }
  // 3) 起点（绿）/ 终点（红）
  if (pts.length) {
    [[pts[0], '#2ecc71'], [pts[pts.length - 1], '#e74c3c']].forEach(function (item) {
      ctx.beginPath();
      ctx.arc(px(item[0].lon), py(item[0].lat), 5.5, 0, Math.PI * 2);
      ctx.fillStyle = item[1];
      ctx.fill();
      ctx.strokeStyle = '#fff';
      ctx.lineWidth = 1.5;
      ctx.stroke();
    });
  }
  // 轨迹画完：热力层跟着当前视窗重绘（拖动/缩放后保持对齐）
  fpHeatRedrawIfOn();
}

async function fpMapRender() {
  const canvas = document.getElementById('fpMapCanvas');
  const hint = document.getElementById('fpMapHint');
  if (!canvas) return;
  _fpMapBind(canvas);
  _fpMapFitCanvas(canvas);
  if (hint) hint.textContent = '加载中...';

  await fpMapLoadGeo();
  const user = (document.getElementById('fpMapUser') || {}).value || '';
  const date = (document.getElementById('fpMapDate') || {}).value || '';
  const qp = [];
  if (user) qp.push('user=' + encodeURIComponent(user));
  if (date) qp.push('date=' + encodeURIComponent(date));
  try {
    const resp = await fetch('/api/ha_data_store/footprint/day' + (qp.length ? '?' + qp.join('&') : ''));
    const json = await resp.json();
    if (!json.success) {
      if (hint) hint.textContent = '轨迹加载失败：' + (json.error || resp.status);
      return;
    }
    _fpMapPoints = json.points || [];
    _fpMapDaily = (json.daily || [])[0] || {};
    _fpMapView = _fpMapFitAspect(
      _fpMapComputeView(_fpMapPoints), canvas.width, canvas.height
    );
    _fpMapAutoView = Object.assign({}, _fpMapView);
    fpMapDraw();
    if (hint) {
      if (!_fpMapPoints.length) {
        hint.textContent = '该日期没有轨迹点' + (_fpMapGeo ? '' : '（且无底图）');
      } else {
        hint.textContent = (json.date || _fpMapDaily.date || '') + ' · '
          + _fpMapPoints.length + ' 点 · '
          + ((_fpMapDaily.distance_m || 0) / 1000).toFixed(1) + ' km'
          + (_fpMapGeo ? '' : '（无 china_city.json，仅绘制轨迹）');
      }
    }
  } catch (e) {
    if (hint) hint.textContent = '轨迹加载失败：' + e;
  }
}
