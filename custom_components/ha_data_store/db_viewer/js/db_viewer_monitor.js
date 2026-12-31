// ============================================================
// db_viewer_monitor.js：由 db_viewer.js 拆分出的独立功能脚本（按顺序加载，共享全局作用域）
// ============================================================
// ==============================
//  日志查看
// ==============================
const LOG_API = '/api/ha_data_store/logs/data';
let logDates = [];
let logRawContent = '';
let autoRefreshTimer = null;
let autoRefreshOn = false;

async function initLogViewer() {
  try {
    const resp = await fetch(LOG_API);
    const json = await resp.json();
    if (!json.success) { HdsDialog.alert('加载日志列表失败: ' + json.error); return; }
    logDates = (json.data.files || []).map(f => f.date);
    const sel = document.getElementById('logDateSelect');
    sel.innerHTML = '<option value="">-- 选择日志日期 --</option>';
    (json.data.files || []).forEach(f => {
      const opt = document.createElement('option');
      opt.value = f.date;
      opt.textContent = f.date + '  (' + f.size_str + ')';
      sel.appendChild(opt);
    });
    // auto-select latest
    if (logDates.length > 0) {
      sel.value = logDates[0];
      loadLog();
    }
  } catch(e) { HdsDialog.alert('加载日志列表失败: ' + e); }
}

async function loadLog() {
  const date = document.getElementById('logDateSelect').value;
  const contentDiv = document.getElementById('logContent');
  const emptyDiv = document.getElementById('logEmpty');

  if (!date) {
    contentDiv.style.display = 'none';
    emptyDiv.style.display = 'block';
    emptyDiv.textContent = '请选择日期查看日志';
    document.getElementById('logInfo').textContent = '';
    return;
  }

  contentDiv.style.display = 'block';
  emptyDiv.style.display = 'none';
  contentDiv.innerHTML = '<div class="loading">加载中...</div>';

  try {
    const resp = await fetch(LOG_API + '?date=' + encodeURIComponent(date));
    const json = await resp.json();
    if (!json.success) {
      contentDiv.innerHTML = '<div class="empty">错误: ' + escHtml(json.error) + '</div>';
      return;
    }
    logRawContent = json.data.content || '';
    const lines = logRawContent.split('\n').length;
    document.getElementById('logInfo').textContent = date + '  共 ' + lines + ' 行';
    applyLogFilter();
  } catch(e) {
    contentDiv.innerHTML = '<div class="empty">请求失败: ' + escHtml(String(e)) + '</div>';
  }
}

function applyLogFilter() {
  const search = (document.getElementById('logSearch').value || '').trim().toLowerCase();
  const contentDiv = document.getElementById('logContent');
  if (!logRawContent) { contentDiv.innerHTML = '<div class="empty">无日志内容</div>'; return; }

  let lines = logRawContent.split('\n');
  if (search) {
    lines = lines.filter(l => l.toLowerCase().includes(search));
  }
  lines.reverse(); // 倒序：最新日志在最上面

  let html = '';
  lines.forEach(line => {
    let cssClass = '';
    if (line.includes('[INFO')) cssClass = 'lvl-INFO';
    else if (line.includes('[WARNING')) cssClass = 'lvl-WARNING';
    else if (line.includes('[ERROR')) cssClass = 'lvl-ERROR';
    else if (line.includes('[DEBUG')) cssClass = 'lvl-DEBUG';
    html += '<span class="' + cssClass + '">' + escHtml(line) + '</span>\n';
  });

  if (html === '') {
    if (search) {
      contentDiv.innerHTML = '<div class="empty">未找到匹配 "' + escHtml(search) + '" 的内容</div>';
    } else {
      contentDiv.innerHTML = '<div class="empty">无日志内容</div>';
    }
  } else {
    contentDiv.innerHTML = html;
  }
}

function toggleAutoRefresh() {
  autoRefreshOn = !autoRefreshOn;
  const btn = document.getElementById('btnAutoRefresh');
  if (autoRefreshOn) {
    btn.textContent = '自动刷新: 开';
    btn.style.background = 'var(--orange)';
    btn.style.borderColor = 'var(--orange)';
    autoRefreshTimer = setInterval(() => {
      // P3：后台标签页暂停轮询（看不见的页面没必要每 10 秒拉一次整份日志）
      if (document.hidden) return;
      const date = document.getElementById('logDateSelect').value;
      if (date) loadLog();
    }, 15000);
  } else {
    btn.textContent = '自动刷新: 关';
    btn.style.background = '';
    btn.style.borderColor = '';
    if (autoRefreshTimer) { clearInterval(autoRefreshTimer); autoRefreshTimer = null; }
  }
}

async function clearAllLogs() {
  if (!await HdsDialog.confirm('确定删除全部日志文件？此操作不可撤销！')) return;
  const use2fa = !!window.__HDS_2FA_ENABLED__;
  const ans = use2fa
    ? await askPasswordAndCode('清除全部日志', '需管理员密码 + 通知验证码确认清除日志。', '清除')
    : await askPassword('清除全部日志', '请输入管理员密码确认清除日志。', '清除');
  if (!ans) return;
  try {
    const resp = await fetch(LOG_API, {
      method: 'DELETE', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ admin_password: use2fa ? ans.password : ans, code: use2fa ? ans.code : '' }),
    });
    const json = await resp.json();
    if (json.success) {
      showToast(json.message, true);
      logDates = [];
      logRawContent = '';
      document.getElementById('logDateSelect').innerHTML = '<option value="">-- 选择日志日期 --</option>';
      document.getElementById('logContent').style.display = 'none';
      document.getElementById('logEmpty').style.display = 'block';
      document.getElementById('logEmpty').textContent = '所有日志已删除';
      document.getElementById('logInfo').textContent = '';
      initLogViewer();
    } else {
      showToast('删除失败: ' + json.error, false);
    }
  } catch(e) {
    showToast('请求失败: ' + e, false);
  }
}

// ==============================
//  日志查看
// ==============================

// ==============================
//  实体监控
// ==============================
const MONITOR_API = '/api/ha_data_store/monitor';
let monitorLoaded = false;
let monitorAutoTimer = null;
let monitorAutoOn = false;

function healthBadge(h) {
  const map = {good:['正常','badge-online'], warn:['注意','badge-offline'], bad:['异常','badge-unavail']};
  const m = map[h] || map.bad;
  return '<span class="badge ' + m[1] + '" style="font-size:11px;padding:1px 8px">' + m[0] + '</span>';
}

function statusBadge(status, stateLabel) {
  const map = {
    online: ['badge-online', stateLabel || '在线'],
    unavailable: ['badge-unavail', '不可用'],
    offline: ['badge-offline', '离线'],
  };
  const m = map[status] || ['badge-offline', status || '-'];
  return '<span class="badge ' + m[0] + '" style="font-size:11px;padding:1px 8px">' + escHtml(m[1]) + '</span>';
}

// 子选项卡角标：支持负值（如 -5 表示"排除 5 个"，供「🕘 近期使用设备」显示排除项数量）
function setSubTabBadge(id, count, force) {
  const el = document.getElementById('badge-' + id);
  if (!el) return;
  if (count || force) {
    el.textContent = count || 0;
    el.classList.add('show');
  } else {
    el.classList.remove('show');
  }
}

// 页面加载即算出「属性提取 / 通讯数据」两个角标，不必先点一次通讯 tab
async function loadAttrBadges() {
  try {
    const json = await HdsBoot.fetchJSON('/api/ha_data_store/attr_types');
    if (!json.success) return;
    const all = json.data || [];
    const comm = all.filter(t => String(t.mode || '') === 'comm').length;
    setSubTabBadge('comm', comm);
    setSubTabBadge('attr', Math.max(0, all.length - comm));
  } catch (e) { /* 角标不阻断页面 */ }
}

// 「❤️ 个人健康」角标：显示用户数，无需点开子面板
async function loadHealthBadge() {
  try {
    const json = await HdsBoot.fetchJSON('/api/ha_data_store/ph/users');
    if (json.success) setSubTabBadge('health', (json.users || []).length);
  } catch (e) { /* 健康模块未启用时忽略 */ }
}

// 「🤖 自动化」角标：显示自动化总数，无需点开子面板
async function loadAutomationBadge() {
  try {
    const r = await fetch('/api/ha_data_store/automations?page=1&size=1');
    const d = await r.json();
    if (d && d.success) setSubTabBadge('automation', d.total || 0);
  } catch (e) { /* 忽略 */ }
}

// 「🧾 个人账单」角标：显示用户数，无需点开子面板
async function loadBillHubBadge() {
  try {
    const json = await HdsBoot.fetchJSON('/api/ha_data_store/billhub/users');
    if (json.success) setSubTabBadge('billhub', (json.items || []).length);
  } catch (e) { /* 账单模块未启用时忽略 */ }
}

async function fetchBatchStates(entityIds) {
  const unique = [...new Set(entityIds.filter(Boolean))];
  if (!unique.length) return {};
  try {
    const resp = await fetch('/api/ha_data_store/batch_states', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ entity_ids: unique }),
    });
    const json = await resp.json();
    return json.success ? (json.data || {}) : {};
  } catch(e) { return {}; }
}

// summary 卡片 key → 监控区块标题（点击卡片定位下方对应区块用）
const MONITOR_SEC_LABELS = {
  device: '📡 设备类', environment: '🌡️ 传感器类', attribute: '📊 属性提取',
  comm: '📞 通讯数据',
  export: '📁 实体→json', file_source: '📄 json→实体', api_source: '🌐 API→实体',
  push_target: '🌐 实体→网络', xiaoai: '💬 小爱对话', bridge: '🌉 设备桥接',
  virtual: '🔮 虚拟设备', helper: '🧩 辅助元素',   power: '⚡ 用电计量', printer: '🖨️ 打印机',
  media: '🎵 媒体播放列表', recent: '🕘 最近使用设备', metrics: '📊 指标管理',
  automation: '🤖 自动化',
  timer: '⏱ 定时精灵',
  groups: '🧩 实体编组',
  dailystats: '📆 日积月累',
  health: '❤️ 个人健康',
  billhub: '🧾 个人账单',
  eventstore: '📅 事件存储',
};

// 给区块标题标注 data-sec（按标题文字匹配，忽略图标/角标/统计数字的差异）
function _monitorSecKey(head) {
  if (!head) return '';
  const cached = head.getAttribute('data-sec');
  if (cached) return cached;
  const norm = s => (s || '').replace(/[^\u4e00-\u9fa5A-Za-z0-9→]/g, '');
  const txt = norm(head.textContent);
  for (const k in MONITOR_SEC_LABELS) {
    if (txt.startsWith(norm(MONITOR_SEC_LABELS[k]))) { head.setAttribute('data-sec', k); return k; }
  }
  return '';
}

// 折叠所有已展开的区块（except 之外的都折叠）
function _collapseMonitorSections(except) {
  const content = document.getElementById('monitorContent');
  if (!content) return;
  content.querySelectorAll('.section-head').forEach(h => {
    if (except && h === except) return;
    const b = h.nextElementSibling;
    if (b && b.classList.contains('section-content') && !b.classList.contains('collapsed')) {
      b.classList.add('collapsed');
      h.classList.remove('expanded');
    }
  });
}

// 取某 key 对应的区块内容容器（section-content），未渲染/不存在返回 null
function _monitorSectionBody(key) {
  const content = document.getElementById('monitorContent');
  if (!content || !key) return null;
  let head = content.querySelector('.section-head[data-sec="' + key + '"]');
  if (!head) head = Array.from(content.querySelectorAll('.section-head')).find(h => _monitorSecKey(h) === key);
  const b = head && head.nextElementSibling;
  return (b && b.classList.contains('section-content')) ? b : null;
}

// 按区块展开状态同步 summary 卡片的高亮（.sec-open）
function syncSummaryCardState() {
  const summary = document.getElementById('monitorSummary');
  if (!summary) return;
  summary.querySelectorAll('.summary-card').forEach(card => {
    const b = _monitorSectionBody(card.getAttribute('data-target'));
    card.classList.toggle('sec-open', !!b && !b.classList.contains('collapsed'));
  });
}

// 点击 summary 卡片 → 展开下方 monitorContent 中对应区块并滚动定位；
// 再次点击已展开的卡片 → 折叠；切换到其它卡片时自动折叠上一个（同时只展开一个）
function expandMonitorSection(key, retried) {
  closeIssueBubble();
  const content = document.getElementById('monitorContent');
  if (!content) return;
  let head = content.querySelector('.section-head[data-sec="' + key + '"]');
  if (!head) {
    content.querySelectorAll('.section-head').forEach(h => { if (!head && _monitorSecKey(h) === key) head = h; });
  }
  if (!head) {
    // 监控数据可能还在加载，稍后重试一次
    if (!retried) setTimeout(() => expandMonitorSection(key, true), 800);
    return;
  }
  const body = head.nextElementSibling;
  const isSection = !!(body && body.classList.contains('section-content'));
  const wasOpen = isSection && !body.classList.contains('collapsed');
  // 先折叠其它已展开的区块（保证同时只开一个）
  _collapseMonitorSections(head);
  if (wasOpen) {
    // 再次点击同一个卡片 → 折叠，不再滚动
    body.classList.add('collapsed');
    head.classList.remove('expanded');
    if (window._secFlashHead) window._secFlashHead.classList.remove('flash');
    window._secFlashHead = null;
    clearTimeout(window._secFlashTimer);
    syncSummaryCardState();
    return;
  }
  if (isSection) {
    body.classList.remove('collapsed');
    head.classList.add('expanded');
  }
  syncSummaryCardState();
  // 高亮提示当前展开的区块
  if (window._secFlashHead) window._secFlashHead.classList.remove('flash');
  window._secFlashHead = head;
  head.classList.add('flash');
  clearTimeout(window._secFlashTimer);
  window._secFlashTimer = setTimeout(() => {
    if (window._secFlashHead) window._secFlashHead.classList.remove('flash');
  }, 1300);
  // 滚动到区块（留出顶部 sticky 头部的空间）
  const top = head.getBoundingClientRect().top + window.scrollY - 96;
  window.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
}

// 把区块标题（section-head）右侧的健康徽标 + 统计数字，同步到 summary 卡片的第三行（lbl 下方）
function syncSummarySub(key, head) {
  const card = document.querySelector('#monitorSummary .summary-card[data-target="' + key + '"]');
  if (!card) return;
  const holder = card.querySelector('.card-sub');
  if (!holder) return;
  if (!head) {
    const content = document.getElementById('monitorContent');
    if (!content) return;
    head = content.querySelector('.section-head[data-sec="' + key + '"]');
    if (!head) head = Array.from(content.querySelectorAll('.section-head')).find(h => _monitorSecKey(h) === key);
  }
  if (!head) return;
  holder.innerHTML = '';
  Array.from(head.children).forEach(el => {
    const c = el.cloneNode(true);
    c.removeAttribute('id');       // 避免与区块标题里的元素 id 重复
    c.style.fontSize = '10px';     // 适配卡片宽度（覆盖标题行的内联字号）
    if (c.classList.contains('badge')) c.style.padding = '0 5px';
    holder.appendChild(c);
  });
  holder.style.display = holder.children.length ? '' : 'none';
}

// 从监控页「📊 指标管理」区块跳转到「系统配置 → 📊 指标管理」子页
function gotoMetricsManage() {
  if (typeof switchTab === 'function') switchTab('manage');
  const btn = document.querySelector('.sub-tab-btn[onclick*="\'metrics\'"]');
  if (btn) btn.click();
  else if (typeof switchSubTab === 'function') switchSubTab('metrics');
}

async function loadMonitor() {
  // 两个聚合接口都就绪后再渲染 15 个监控分区，避免 bootstrap 未返回就回退单请求
  await Promise.all([
    HdsBoot.load('/api/ha_data_store/db_viewer/bootstrap', 'bootstrap'),
    HdsBoot.load('/api/ha_data_store/db_viewer/monitor_bundle', 'monitor_bundle'),
  ]);
  const content = document.getElementById('monitorContent');
  content.innerHTML = '<div class="loading">加载中...</div>';

  try {
    const resp = await fetch(MONITOR_API);
    const json = await resp.json();
    if (!json.success) {
      content.innerHTML = '<div class="empty">加载失败: ' + escHtml(json.error) + '</div>';
      return;
    }
    monitorLoaded = true;
    const d = json.data;
    const ents = d.entities || [];
    const sum = d.summary || {};
    const exports = d.exports || [];
    const fileSrc = d.file_sources || [];
    const apiSrc = d.api_sources || [];
    const types = d.types || {};

    // 通讯数据从属性提取里拆出来：按 attr_type_defs.mode=comm 识别
    let allAttrTypes = [];
    try {
      const tj = await HdsBoot.fetchJSON('/api/ha_data_store/attr_types');
      if (tj && tj.success) allAttrTypes = tj.data || [];
    } catch (e) { allAttrTypes = []; }
    const commTypeNames = new Set(
      allAttrTypes.filter(t => String(t.mode || '') === 'comm')
        .map(t => String(t.type_name || ''))
        .filter(Boolean)
    );
    let commTokens = [];
    try {
      // /comm/tokens 在首屏聚合里是脱敏的（token=***），此处必须直连原接口取明文
      const kj = await fetch('/api/ha_data_store/comm/tokens?noCache=1').then(r => r.json());
      if (kj && kj.success) {
        commTokens = (kj.tokens || []).filter(x => commTypeNames.has(String(x.type_name || '')));
      }
    } catch (e) { commTokens = []; }
    const commTypeCount = commTypeNames.size;
    const attrTypeCount = allAttrTypes.length
      ? Math.max(0, allAttrTypes.length - commTypeCount)
      : ((types.attribute || {}).count || 0);
    const cEnts = ents.filter(e => e.category === 'attribute'
      && commTypeNames.has(String(e.attr_type || '')));
    const aEnts = ents.filter(e => e.category === 'attribute'
      && !commTypeNames.has(String(e.attr_type || '')));
    const commUnavailable = cEnts.filter(e => e.status === 'unavailable').length;
    const commOnline = cEnts.filter(e => e.status === 'online').length;
    const attrUnavailable = aEnts.filter(e => e.status === 'unavailable').length;
    const attrOnline = aEnts.filter(e => e.status === 'online').length;

    // 卡片计数：属性提取 = 非通讯类型；通讯数据 = 通讯类型
    types.attribute = Object.assign({}, types.attribute || {}, { count: attrTypeCount });
    types.comm = { count: commTypeCount, online: commOnline, unavailable: commUnavailable };

    // 各分类的问题数（与后端 health 判定口径一致）
    const issues = [
      ['📡 设备类', (types.device||{}).unavailable||0],
      ['🌡️ 传感器类', (types.environment||{}).unavailable||0],
      ['📊 属性提取', attrUnavailable],
      ['📞 通讯数据', commUnavailable],
      ['📁 实体→json', (types.export||{}).bad||0],
      ['📄 json→实体', (types.file_source||{}).bad||0],
      ['🌐 API→实体', (types.api_source||{}).bad||0],
      ['🌐 实体→网络', (types.push_target||{}).bad||0],
      ['💬 小爱对话', (types.xiaoai||{}).bad||0],
      ['🖨️ 打印机', (types.printer||{}).bad||0],
    ];
    const issueMap = {};
    issues.forEach(x => { issueMap[x[0]] = x[1]; });

    // 异常明细（点击角标气泡展示）
    window._issueDetails = buildIssueDetails(d, commTypeNames);

    // summary cards：有问题的分类在卡片右上角显示问题数徽标，无问题不显示
    // 卡片整体点击 → 直接展开下方 monitorContent 中对应的区块并滚动定位（右上角角标仍为异常明细气泡）
    function makeCard(key, label, id) {
      const n = issueMap[label] || 0;
      const pill = n > 0 ? '<span class="issue-pill bad" title="点击查看异常明细" data-issue="' + escAttr(key) +
                            '" data-issue-label="' + escAttr(label) + '" onclick="showIssueBubble(event, this)">' + n + '</span>' : '';
      return '<div class="summary-card c-online" data-target="' + escAttr(key) + '" title="点击展开下方对应内容"' +
             ' onclick="expandMonitorSection(\'' + escJsAttr(key) + '\')"' + (id ? ' id="' + id + '"' : '') + '>' + pill +
             '<div class="num">' + ((types[key]||{}).count||0) + '</div><div class="lbl">' + label + '</div>' +
             '<div class="card-sub"></div></div>';
    }
    document.getElementById('monitorSummary').innerHTML =
      makeCard('device','📡 设备类') + makeCard('environment','🌡️ 传感器类') +
      makeCard('attribute','📊 属性提取') + makeCard('comm','📞 通讯数据') + makeCard('export','📁 实体→json') +
      makeCard('file_source','📄 json→实体') + makeCard('api_source','🌐 API→实体') +
      makeCard('push_target','🌐 实体→网络') +
      '<div class="summary-card c-online" id="bridgeCard" data-target="bridge" title="点击展开下方对应内容" onclick="expandMonitorSection(\'bridge\')"><div class="num">--</div><div class="lbl">🌉 设备桥接</div><div class="card-sub"></div></div>' +
      '<div class="summary-card c-online" id="virtualCard" data-target="virtual" title="点击展开下方对应内容" onclick="expandMonitorSection(\'virtual\')"><div class="num">--</div><div class="lbl">🔮 虚拟设备</div><div class="card-sub"></div></div>' +
      '<div class="summary-card c-online" id="helperCard" data-target="helper" title="点击展开下方对应内容" onclick="expandMonitorSection(\'helper\')"><div class="num">--</div><div class="lbl">🧩 辅助元素</div><div class="card-sub"></div></div>' +
      '<div class="summary-card c-online" id="powerCard" data-target="power" title="点击展开下方对应内容" onclick="expandMonitorSection(\'power\')"><div class="num">--</div><div class="lbl">⚡ 用电计量</div><div class="card-sub"></div></div>' +
      '<div class="summary-card c-online" id="groupCard" data-target="groups" title="点击展开下方对应内容" onclick="expandMonitorSection(\'groups\')"><div class="num">--</div><div class="lbl">🧩 实体编组</div><div class="card-sub"></div></div>' +
      '<div class="summary-card c-online" id="dailyStatsCard" data-target="dailystats" title="点击展开下方对应内容" onclick="expandMonitorSection(\'dailystats\')"><div class="num">--</div><div class="lbl">📆 日积月累</div><div class="card-sub"></div></div>' +
      '<div class="summary-card c-online" id="footprintCard" data-target="footprint" title="点击展开下方对应内容" onclick="expandMonitorSection(\'footprint\')"><div class="num">--</div><div class="lbl">👣 一生足迹</div><div class="card-sub"></div></div>' +
      '<div class="summary-card c-online" id="healthCard" data-target="health" title="点击展开下方对应内容" onclick="expandMonitorSection(\'health\')"><div class="num">--</div><div class="lbl">❤️ 个人健康</div><div class="card-sub"></div></div>' +
      '<div class="summary-card c-online" id="billhubCard" data-target="billhub" title="点击展开下方对应内容" onclick="expandMonitorSection(\'billhub\')"><div class="num">--</div><div class="lbl">🧾 个人账单</div><div class="card-sub"></div></div>' +
      '<div class="summary-card c-online" id="eventStoreCard" data-target="eventstore" title="点击展开下方对应内容" onclick="expandMonitorSection(\'eventstore\')"><div class="num">--</div><div class="lbl">📅 事件存储</div><div class="card-sub"></div></div>' +
      makeCard('xiaoai','💬 小爱对话','xiaoaiCard') +
      makeCard('printer','🖨️ 打印机','printerCard') +
      makeCard('recent','🕘 最近使用设备','recentCard') +
      makeCard('metrics','📊 指标管理','metricsCard') +
      '<div class="summary-card c-online" id="mediaCard" data-target="media" title="点击展开下方对应内容" onclick="expandMonitorSection(\'media\')"><div class="num">--</div><div class="lbl">🎵 媒体播放列表</div><div class="card-sub"></div></div>' +
      '<div class="summary-card c-online" id="automationCard" data-target="automation" title="点击展开下方对应内容" onclick="expandMonitorSection(\'automation\')"><div class="num">--</div><div class="lbl">🤖 自动化</div><div class="card-sub"></div></div>' +
      '<div class="summary-card c-online" id="timerCard" data-target="timer" title="点击展开下方对应内容" onclick="expandMonitorSection(\'timer\')"><div class="num">--</div><div class="lbl">⏱ 定时精灵</div><div class="card-sub"></div></div>';

    // 更新 sub-tab 角标
    setSubTabBadge('device', (types.device||{}).count||0);
    setSubTabBadge('env', (types.environment||{}).count||0);
    setSubTabBadge('attr', (types.attribute||{}).count||0);
    setSubTabBadge('comm', (types.comm||{}).count||0);
    setSubTabBadge('export', exports.length);
    setSubTabBadge('filesrc', (types.file_source||{}).count||0);
    setSubTabBadge('apisrc', (types.api_source||{}).count||0);
    setSubTabBadge('push', (types.push_target||{}).count||0);
    setSubTabBadge('xiaoai', (types.xiaoai||{}).count||0);
    setSubTabBadge('printer', (types.printer||{}).count||0);
    // 「🕘 近期使用设备」角标 = 排除项数量的负值（如 -5 表示排除 5 个；0 时不显示）
    setSubTabBadge('recent', -((types.recent||{}).exclude_count||0));
    // 「📊 指标管理」角标 = 指标总数
    setSubTabBadge('metrics', (types.metrics||{}).count||0);

    document.getElementById('monitorInfo').textContent = '刷新: ' + new Date().toLocaleTimeString();

    // 异步加载 DB 大小
    HdsBoot.fetchJSON('/api/ha_data_store/stats').then(j => {
      if (j.success && j.data.db_size) {
        document.getElementById('monitorDbSize').textContent = j.data.db_size;
      }
    }).catch(() => {});

    let html = '';
    const tc = {good:'title-good', warn:'title-warn', bad:'title-bad'};

    function sectionContent(htmlContent) {
      return '<div class="section-content collapsed">' + htmlContent + '</div>';
    }

    // -- 设备类 --
    let dh = (types.device||{}).health||'good';
    html += '<h4 class="section-head ' + (tc[dh]||'title-good') + '">📡 设备类 ' + healthBadge(dh) + '<span style="font-weight:400;font-size:11px;color:var(--text2)"><span class="stat-dot green"></span>'+(types.device?types.device.online:0)+' <span class="stat-dot orange"></span>'+(types.device?types.device.offline:0)+' <span class="stat-dot red"></span>'+(types.device?types.device.unavailable:0)+'</span></h4>';
    let dEnts = ents.filter(e => e.category === 'device');
    html += sectionContent(dEnts.length === 0 ? '<div class="empty" style="padding:8px">暂无</div>' : buildEntityTable(dEnts));

    // -- 传感器类 --
    let eh = (types.environment||{}).health||'good';
    html += '<h4 class="section-head ' + (tc[eh]||'title-good') + '">🌡️ 传感器类 ' + healthBadge(eh) + '<span style="font-weight:400;font-size:11px;color:var(--text2)"><span class="stat-dot green"></span>'+(types.environment?types.environment.online:0)+' <span class="stat-dot red"></span>'+(types.environment?types.environment.unavailable:0)+'</span></h4>';
    let eEnts = ents.filter(e => e.category === 'environment');
    html += sectionContent(eEnts.length === 0 ? '<div class="empty" style="padding:8px">暂无</div>' : buildEntityTable(eEnts));

    // -- 属性提取（不含通讯） --
    let ah = attrUnavailable > 0 ? 'bad' : 'good';
    html += '<h4 class="section-head ' + (tc[ah]||'title-good') + '">📊 属性提取 ' + healthBadge(ah) + '<span style="font-weight:400;font-size:11px;color:var(--text2)"><span class="stat-dot green"></span>' + attrOnline + ' <span class="stat-dot red"></span>' + attrUnavailable + '</span></h4>';
    html += sectionContent(aEnts.length === 0 ? '<div class="empty" style="padding:8px">暂无</div>' : buildAttrEntityTable(aEnts));

    // -- 通讯数据（mode=comm） --
    let ch = commUnavailable > 0 ? 'bad' : 'good';
    html += '<h4 class="section-head ' + (tc[ch]||'title-good') + '">📞 通讯数据 ' + healthBadge(ch) + '<span style="font-weight:400;font-size:11px;color:var(--text2)"><span class="stat-dot green"></span>' + commOnline + ' <span class="stat-dot red"></span>' + commUnavailable + '</span>'
      + '<span style="font-weight:400;font-size:11px;color:var(--text2);margin-left:8px">POST ' + commTokens.length + '</span></h4>';
    let commHtml = cEnts.length === 0
      ? '<div class="empty" style="padding:8px">暂无通讯实体采集</div>'
      : buildAttrEntityTable(cEnts);
    commHtml += '<div style="margin-top:12px;font-weight:600;font-size:12px">POST 数据源 <span class="hint" style="font-weight:400">（token 绑定通讯类型/表）</span></div>';
    if (commTokens.length === 0) {
      commHtml += '<div class="empty" style="padding:8px">暂无 POST 数据源</div>';
    } else {
      commHtml += '<div class="table-wrap"><table><thead><tr>'
        + '<th style="width:14%">归属人</th><th style="width:16%">类型</th><th style="width:12%">号码</th>'
        + '<th style="width:20%">Token</th><th style="width:16%">最近上报</th><th style="width:12%">IP</th><th style="width:10%">状态</th>'
        + '</tr></thead><tbody>';
      commTokens.forEach(x => {
        const token = String(x.token || '');
        commHtml += '<tr>'
          + '<td>' + escHtml(x.person_key || '-') + '</td>'
          + '<td><code style="font-size:11px">attr_' + escHtml(x.type_name || '') + '</code></td>'
          + '<td style="font-size:12px">' + escHtml(x.my_number || '-') + '</td>'
          + '<td><code style="font-size:11px" title="' + escAttr(token) + '">' + escHtml(token.substring(0, 12)) + '…</code></td>'
          + '<td style="font-size:12px;color:var(--text2)">' + escHtml(x.last_post_at || '未上报') + '</td>'
          + '<td style="font-size:12px;color:var(--text2)">' + escHtml(x.last_post_ip || '-') + '</td>'
          + '<td><span class="badge ' + (x.enabled ? 'badge-online' : 'badge-offline') + '">' + (x.enabled ? '启用' : '停用') + '</span></td>'
          + '</tr>';
      });
      commHtml += '</tbody></table></div>';
    }
    html += sectionContent(commHtml);

    // -- 实体导出 --
    let xh = (types.export||{}).health||'good';
    html += '<h4 class="section-head ' + (tc[xh]||'title-good') + '">📁 实体→json ' + healthBadge(xh) + '<span style="font-weight:400;font-size:11px;color:var(--text2)"><span class="stat-dot green"></span>'+(types.export?types.export.ok:0)+' <span class="stat-dot red"></span>'+(types.export?types.export.bad:0)+'</span></h4>';
    html += '<div class="section-content collapsed">';
    if (exports.length === 0) { html += '<div class="empty" style="padding:8px">暂无</div>'; }
    else {
      html += '<div class="table-wrap"><table><thead><tr><th style="width:30%">实体ID</th><th style="width:35%">文件名</th><th style="width:15%">状态</th><th style="width:20%">上次更新</th></tr></thead><tbody>';
      exports.forEach(e => {
        html += '<tr><td>' + escHtml(e.entity_id) + '</td><td>' + escHtml(e.file_name) + '</td>';
        html += '<td><span class="badge ' + (e.status==='在线'?'badge-online':'badge-unavail') + '">' + e.status + '</span></td>';
        html += '<td style="font-size:12px;color:var(--text2)">' + fmtTime(e.updated_at) + '</td></tr>';
      });
      html += '</tbody></table></div>';
    }
    html += '</div>';

    // -- 文件源 --
    let fh = (types.file_source||{}).health||'good';
    var fsCount = (types.file_source||{}).count||0, fsBad = (types.file_source||{}).bad||0;
    html += '<h4 class="section-head ' + (tc[fh]||'title-good') + '">📄 json→实体 ' + healthBadge(fh) + '<span style="font-weight:400;font-size:11px;color:var(--text2)"><span class="stat-dot green"></span>'+(fsCount-fsBad)+' <span class="stat-dot red"></span>'+fsBad+'</span></h4>';
    html += '<div class="section-content collapsed">';
    if (fileSrc.length === 0) { html += '<div class="empty" style="padding:8px">暂无</div>'; }
    else {
      html += '<div class="table-wrap"><table><thead><tr><th style="width:10%">名称</th><th style="width:28%">路径</th><th style="width:6%">文件</th><th style="width:8%">实体</th><th style="width:16%">前缀</th><th style="width:6%">间隔</th><th style="width:26%">上次更新</th></tr></thead><tbody>';
      let fi = (types.file_source||{}).files||[];
      fileSrc.forEach((e,i) => {
        let fstatus = fi[i] ? (fi[i].exists ? '✅' : '❌') : '-';
        let estatus = fi[i] ? (fi[i].ent_ok ? '✅' : '❌不可用') : '-';
        html += '<tr><td>' + escHtml(e.name||'-') + '</td><td>' + escHtml(e.file_path) + '</td><td>' + fstatus + '</td><td>' + estatus + '</td>';
        html += '<td>' + escHtml(e.entity_prefix) + '</td><td>' + (e.poll_interval||10) + '</td>';
        html += '<td style="font-size:12px;color:var(--text2)">' + fmtTime(e.updated_at) + '</td></tr>';
      });
      html += '</tbody></table></div>';
    }
    html += '</div>';

    // -- API 源 --
    let sh = (types.api_source||{}).health||'good';
    html += '<h4 class="section-head ' + (tc[sh]||'title-good') + '">🌐 API→实体 ' + healthBadge(sh) + '<span style="font-weight:400;font-size:11px;color:var(--text2)"><span class="stat-dot green"></span>'+((types.api_source||{}).ok||0)+' <span class="stat-dot red"></span>'+((types.api_source||{}).bad||0)+'</span></h4>';
    html += '<div class="section-content collapsed">';
    if (apiSrc.length === 0) { html += '<div class="empty" style="padding:8px">暂无</div>'; }
    else {
      html += '<div class="table-wrap"><table><thead><tr><th style="width:10%">名称</th><th style="width:24%">URL</th><th style="width:12%">API请求</th><th style="width:8%">实体</th><th style="width:16%">前缀</th><th style="width:6%">间隔</th><th style="width:24%">上次更新</th></tr></thead><tbody>';
      let asi = (types.api_source||{}).sources||[];
      apiSrc.forEach((e,i) => {
        let areq = e.fail_count>0 ? '<span style="color:var(--accent)">❌ ' + e.fail_count + '次失败</span>' : '<span style="color:var(--green)">✅</span>';
        let est = asi[i] ? (asi[i].ent_ok ? '✅' : '❌不可用') : '-';
        html += '<tr><td>' + escHtml(e.name||'-') + '</td><td>' + escHtml(e.url) + '</td><td>' + areq + '</td><td>' + est + '</td>';
        html += '<td>' + escHtml(e.entity_prefix) + '</td><td>' + (e.poll_interval||60) + '</td>';
        html += '<td style="font-size:12px;color:var(--text2)">' + fmtTime(e.updated_at) + '</td></tr>';
      });
      html += '</tbody></table></div>';
    }
    html += '</div>';

    // -- 实体→网络 --
    let pushTargets = d.push_targets || [];
    let pth = (types.push_target||{}).health||'good';
    html += '<h4 class="section-head ' + (tc[pth]||'title-good') + '">🌐 实体→网络 ' + healthBadge(pth) + '<span style="font-weight:400;font-size:11px;color:var(--text2)"><span class="stat-dot green"></span>'+((types.push_target||{}).ok||0)+' <span class="stat-dot red"></span>'+((types.push_target||{}).bad||0)+'</span></h4>';
    html += '<div class="section-content collapsed">';
    if (pushTargets.length === 0) { html += '<div class="empty" style="padding:8px">暂无</div>'; }
    else {
      html += '<div class="table-wrap"><table><thead><tr><th style="width:16%">实体ID</th><th style="width:12%">名称</th><th style="width:9%">实体状态</th><th style="width:7%">模式</th><th style="width:10%">控制</th><th style="width:22%">访问Token</th><th style="width:8%">操作</th><th style="width:16%">上次更新</th></tr></thead><tbody>';
      pushTargets.forEach((p, i) => {
        let scls = p.status==='在线'?'badge-online':'badge-unavail';
        let shown = window._shownPushTokens && window._shownPushTokens[i];
        let displayToken = shown ? '<code style="font-size:10px;color:var(--green);word-break:break-all">' + escHtml(p.push_token||'') + '</code>'
          : '<code style="font-size:10px;color:var(--text2)">' + (p.push_token ? p.push_token.substring(0,8) + 'xxxxxxxxxxxxxxxxxxxxxxxx' : '') + '</code>';
        const acts = Array.isArray(p.allowed_actions) ? p.allowed_actions : [];
        let ctrlCell;
        if (!p.control_enabled) ctrlCell = '<span class="badge" style="opacity:.55">未开启</span>';
        else if (!acts.length) ctrlCell = '<span class="badge" style="color:#e6a23c">无动作</span>';
        else ctrlCell = '<span class="badge" style="color:var(--green)">' + (acts.indexOf('*')>=0 ? '全部' : acts.length+' 动作') + '</span>';
        html += '<tr><td>' + escHtml(p.entity_id) + '</td><td>' + escHtml(p.name||p.entity_id) + '</td>';
        html += '<td><span class="badge ' + scls + '">' + escHtml(p.state||'N/A') + '</span></td>';
        html += '<td>' + escHtml(p.body_mode||'full') + '</td>';
        html += '<td>' + ctrlCell + '</td>';
        html += '<td>' + displayToken + '</td>';
        html += '<td><button class="btn-del" onclick="togglePushTokenShow(' + i + ')">' + (shown ? '隐藏' : '显示') + '</button></td>';
        html += '<td style="font-size:12px;color:var(--text2)">' + fmtTime(p.updated_at) + '</td></tr>';
      });
      html += '</tbody></table></div>';
    }
    html += '</div>';

    // -- 小爱对话 --
    let xiaoaiList = d.xiaoai || [];
    let xiaoaiH = (types.xiaoai||{}).health||'good';
    html += '<h4 class="section-head ' + (tc[xiaoaiH]||'title-good') + '">💬 小爱对话 ' + healthBadge(xiaoaiH) + '<span style="font-weight:400;font-size:11px;color:var(--text2)"><span class="stat-dot green"></span>'+((types.xiaoai||{}).ok||0)+' <span class="stat-dot red"></span>'+((types.xiaoai||{}).bad||0)+'</span></h4>';
    html += '<div class="section-content collapsed">';
    if (xiaoaiList.length === 0) { html += '<div class="empty" style="padding:8px">暂无配置</div>'; }
    else {
      html += '<div class="table-wrap"><table><thead><tr><th style="width:30%">实体ID</th><th style="width:12%">备注</th><th style="width:10%">状态</th><th style="width:14%">当前state</th><th style="width:8%">对话数</th><th style="width:26%">最新对话</th></tr></thead><tbody>';
      xiaoaiList.forEach(x => {
        let scls = x.status==='在线'?'badge-online':'badge-unavail';
        html += '<tr><td>' + escHtml(x.entity_id) + '</td><td>' + escHtml(x.name||'-') + '</td>';
        html += '<td><span class="badge ' + scls + '">' + x.status + '</span></td>';
        html += '<td style="font-size:12px">' + escHtml(x.state) + '</td>';
        html += '<td>' + (x.conv_count||0) + '</td>';
        html += '<td style="font-size:12px;color:var(--text2)">' + escHtml(x.last_conv||'-') + '</td></tr>';
      });
      html += '</tbody></table></div>';
    }
    html += '</div>';

    // -- 桥接设备 --
    html += '<h4 class="section-head title-good">🌉 设备桥接 <span style="font-weight:400;font-size:11px;color:var(--text2)" id="bridgeStat">加载中...</span></h4>';
    html += '<div class="section-content collapsed"><div id="bridgeTbl" style="padding:8px;color:var(--text2)">加载中...</div></div>';

    // -- 虚拟设备 --
    html += '<h4 class="section-head title-good">🔮 虚拟设备 <span style="font-weight:400;font-size:11px;color:var(--text2)" id="virtualStat">加载中...</span></h4>';
    html += '<div class="section-content collapsed"><div id="virtualTbl" style="padding:8px;color:var(--text2)">加载中...</div></div>';

    // -- 辅助元素 --
    html += '<h4 class="section-head title-good">🧩 辅助元素 <span style="font-weight:400;font-size:11px;color:var(--text2)" id="helperStat">加载中...</span></h4>';
    html += '<div class="section-content collapsed"><div id="helperTbl" style="padding:8px;color:var(--text2)">加载中...</div></div>';

    // -- 用电计量 --
    html += '<h4 class="section-head title-good">⚡ 用电计量 <span style="font-weight:400;font-size:11px;color:var(--text2)" id="powerStat">加载中...</span></h4>';
    html += '<div class="section-content collapsed"><div id="powerTbl" style="padding:8px;color:var(--text2)">加载中...</div></div>';

    // -- 打印机监控 --
    let printerList = d.printer || [];
    let printerH = (types.printer||{}).health||'good';
    html += '<h4 class="section-head ' + (tc[printerH]||'title-good') + '">🖨️ 打印机监控 ' + healthBadge(printerH) +
      '<span style="font-weight:400;font-size:11px;color:var(--text2)"><span class="stat-dot green"></span>'+((types.printer||{}).ok||0)+' <span class="stat-dot red"></span>'+((types.printer||{}).bad||0)+'</span></h4>';
    html += '<div class="section-content collapsed">';
    if (printerList.length === 0) { html += '<div class="empty" style="padding:8px">暂无打印机配置</div>'; }
    else {
      html += '<div class="table-wrap"><table><thead><tr>';
      html += '<th>名称</th><th>状态</th><th>墨量(K/C/M/Y)</th><th>当日(P/S/C/F/J)</th><th>累计(P/S/C/F/J)</th><th>统计实体</th><th>详细实体</th>';
      html += '</tr></thead><tbody>';
      printerList.forEach(p => {
        let scls = p.status==='在线'?'badge-online':'badge-unavail';
        html += '<tr>';
        html += '<td><strong>' + escHtml(p.name||'-') + '</strong></td>';
        html += '<td><span class="badge ' + scls + '">' + p.status + '</span></td>';
        html += '<td style="font-size:12px">' + escHtml(p.ink_black||'-') + ' / ' + escHtml(p.ink_cyan||'-') + ' / ' + escHtml(p.ink_magenta||'-') + ' / ' + escHtml(p.ink_yellow||'-') + '</td>';
        html += '<td style="font-size:12px">' + (p.day_print||0) + ' / ' + (p.day_scan||0) + ' / ' + (p.day_copy||0) + ' / ' + (p.day_fax||0) + ' / ' + (p.day_jam||0) + '</td>';
        html += '<td style="font-size:12px">' + (p.total_print||0) + ' / ' + (p.total_scan||0) + ' / ' + (p.total_copy||0) + ' / ' + (p.total_fax||0) + ' / ' + (p.total_jam||0) + '</td>';
        html += '<td style="font-size:12px;color:var(--text2)">' + escHtml(p.stats_entity||'-') + '</td>';
        html += '<td style="font-size:12px;color:var(--text2)">' + escHtml(p.detail_entity||'-') + '</td>';
        html += '</tr>';
      });
      html += '</tbody></table></div>';
    }
    html += '</div>';

    // -- 媒体播放列表 --
    html += '<h4 class="section-head title-good">🎵 媒体播放列表 <span style="font-weight:400;font-size:11px;color:var(--text2)" id="mediaStat">加载中...</span></h4>';
    html += '<div class="section-content collapsed"><div id="mediaTbl" style="padding:8px;color:var(--text2)">加载中...</div></div>';

    // -- 最近使用设备（device_history 全量：每个 entity_id 一条）--
    const recentInfo = d.recent || {};
    const recentItems = recentInfo.items || [];
    const recentH = (types.recent||{}).health||'good';
    html += '<h4 class="section-head ' + (tc[recentH]||'title-good') + '">🕘 最近使用设备 ' + healthBadge(recentH) +
      '<span style="font-weight:400;font-size:11px;color:var(--text2)">' +
      escHtml(recentInfo.range||'') + ' · 运行中 ' + (recentInfo.running||0) +
      ' · 排除项 ' + (recentInfo.exclude_count||0) + '</span></h4>';
    html += '<div class="section-content collapsed">';
    if (!recentItems.length) {
      html += '<div class="empty" style="padding:8px">暂无数据</div>';
    } else {
      html += '<div class="table-wrap"><table><thead><tr>';
      html += '<th style="width:26%">实体ID</th><th style="width:12%">名称</th><th style="width:10%">房间</th>'
           +  '<th style="width:10%">状态</th><th style="width:18%">最近使用</th>'
           +  '<th style="width:8%">次数</th><th style="width:8%">时长(h)</th><th style="width:8%">用电(kWh)</th>';
      html += '</tr></thead><tbody>';
      recentItems.forEach(it => {
        html += '<tr><td>' + escHtml(it.entity_id||'') + '</td>';
        html += '<td>' + escHtml(it.name||'-') + '</td>';
        html += '<td>' + escHtml(it.room||'-') + '</td>';
        html += '<td><span class="badge ' + (it.running ? 'badge-online' : 'badge-offline') + '">'
             +  (it.running ? '运行中' : '已关闭') + '</span></td>';
        html += '<td style="font-size:12px;color:var(--text2)">' + escHtml(it.last_used_text||'-') + '</td>';
        html += '<td>' + (it.count||0) + '</td>';
        html += '<td>' + (it.duration_hour||0) + '</td>';
        html += '<td>' + (it.energy||0) + '</td></tr>';
      });
      html += '</tbody></table></div>';
      if ((recentInfo.total||0) > recentItems.length) {
        html += '<div class="hint" style="padding:6px 8px">仅显示前 ' + recentItems.length +
                ' 台（共 ' + recentInfo.total + ' 台，可用 API 工具「🕘 近期使用设备」查看全部）</div>';
      }
    }
    html += '</div>';

    // -- 指标管理（metrics_catalog：元数据 + 通用指标引擎）--
    const metricsInfo = d.metrics || {};
    const metricItems = metricsInfo.items || [];
    const metricsH = (types.metrics||{}).health||'good';
    html += '<h4 class="section-head ' + (tc[metricsH]||'title-good') + '">📊 指标管理 ' + healthBadge(metricsH) +
      '<span style="font-weight:400;font-size:11px;color:var(--text2)">' +
      '启用 ' + (metricsInfo.enabled||0) + ' · 停用 ' + (metricsInfo.disabled||0) +
      ' · 内置 ' + (metricsInfo.builtin||0) + ' · 自定义 ' + (metricsInfo.custom||0) + '</span></h4>';
    html += '<div class="section-content collapsed">';
    html += '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px">'
      + '<button class="btn-accent" onclick="gotoMetricsManage()">⚙️ 前往「系统配置 → 📊 指标管理」</button>'
      + '<span class="hint">指标定义存库，新增/修改<b>无需重启 HA</b>；对外调用 '
      + '<code>/query?type=metrics_query&amp;metric_id=...</code></span></div>';
    const mCats = metricsInfo.categories || {};
    const mCatKeys = Object.keys(mCats);
    if (mCatKeys.length) {
      html += '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">';
      mCatKeys.forEach(k => {
        html += '<span class="issue-pill" title="该分类下的指标数">' + escHtml(k) + ' · ' + mCats[k] + '</span>';
      });
      html += '</div>';
    }
    if (!metricItems.length) {
      html += '<div class="empty" style="padding:8px">暂无指标（可在「系统配置 → 📊 指标管理」点「🔄 同步内置指标」生成）</div>';
    } else {
      html += '<div class="table-wrap"><table><thead><tr>'
        + '<th style="width:22%">metric_id</th><th style="width:14%">名称</th><th style="width:9%">分类</th>'
        + '<th style="width:15%">源表</th><th style="width:14%">值列/表达式</th>'
        + '<th style="width:7%">聚合</th><th style="width:9%">默认分组</th>'
        + '<th style="width:5%">单位</th><th style="width:7%">状态</th></tr></thead><tbody>';
      metricItems.forEach(m => {
        html += '<tr><td><code>' + escHtml(m.metric_id||'') + '</code></td>'
          + '<td>' + escHtml(m.name||'-') + '</td>'
          + '<td>' + escHtml(m.category||'-') + (m.builtin ? ' <span style="color:#3498db">内置</span>' : '') + '</td>'
          + '<td><code>' + escHtml(m.source_table||'-') + '</code></td>'
          + '<td>' + escHtml(m.value_expr || m.value_col || '-') + '</td>'
          + '<td>' + escHtml(m.agg||'-') + '</td>'
          + '<td>' + escHtml(m.group_by||'-') + '</td>'
          + '<td>' + escHtml(m.unit||'-') + '</td>'
          + '<td><span class="badge ' + (m.enabled ? 'badge-online' : 'badge-offline') + '">'
          + (m.enabled ? '启用' : '停用') + '</span></td></tr>';
      });
      html += '</tbody></table></div>';
      if ((metricsInfo.total||0) > metricItems.length) {
        html += '<div class="hint" style="padding:6px 8px">仅显示前 ' + metricItems.length
          + ' 条（共 ' + metricsInfo.total + ' 条，完整列表见「系统配置 → 📊 指标管理」）</div>';
      }
    }
    html += '</div>';

    // -- 自动化（ha_data_store 自建自动化；数据取自「自动化」选项卡接口）--
    html += '<h4 class="section-head title-good">🤖 自动化 <span style="font-weight:400;font-size:11px;color:var(--text2)" id="autoMonitorStat">加载中...</span></h4>';
    html += '<div class="section-content collapsed"><div id="autoMonitorTbl" style="padding:8px;color:var(--text2)">加载中...</div></div>';

    // -- 定时精灵（设备倒计时/周期任务；数据取自 /api/ha_data_store/timer）--
    html += '<h4 class="section-head title-good">⏱ 定时精灵 <span style="font-weight:400;font-size:11px;color:var(--text2)" id="timerStat">加载中...</span></h4>';
    html += '<div class="section-content collapsed"><div id="timerTbl" style="padding:8px;color:var(--text2)">加载中...</div></div>';

    // -- 实体编组（数据取自 /api/ha_data_store/entity_groups，只含启用的编组）--
    html += groupMonitorSectionHtml();

    // -- 日积月累（按实体采集每日开启/关闭/使用量；数据取自 /api/ha_data_store/daily_stats）--
    html += dailyStatsMonitorSectionHtml();

    // -- 一生足迹（数据取自 /api/ha_data_store/footprint/overview + /users）--
    html += '<h4 class="section-head title-good" data-sec="footprint">👣 一生足迹 <span style="font-weight:400;font-size:11px;color:var(--text2)" id="fpMonitorStat">加载中...</span></h4>';
    html += '<div class="section-content collapsed"><div id="fpMonitorBody" style="padding:8px;color:var(--text2)">加载中...</div></div>';

    // -- 个人健康（数据取自 /api/ha_data_store/ph/users + ph?type=ph_meta/ph_status）--
    html += '<h4 class="section-head title-good" data-sec="health">❤️ 个人健康 <span style="font-weight:400;font-size:11px;color:var(--text2)" id="phMonitorStat">加载中...</span></h4>';
    html += '<div class="section-content collapsed"><div id="phMonitorBody" style="padding:8px;color:var(--text2)">加载中...</div></div>';

    // -- 个人账单（数据取自 /api/ha_data_store/billhub/users + /sources）--
    html += '<h4 class="section-head title-good" data-sec="billhub">🧾 个人账单 <span style="font-weight:400;font-size:11px;color:var(--text2)" id="bhMonitorStat">加载中...</span></h4>';
    html += '<div class="section-content collapsed"><div id="bhMonitorBody" style="padding:8px;color:var(--text2)">加载中...</div></div>';

    // -- 事件存储（数据取自 /api/ha_data_store/event_store/*）--
    html += '<h4 class="section-head title-good" data-sec="eventstore">📅 事件存储 <span style="font-weight:400;font-size:11px;color:var(--text2)" id="esMonitorStat">加载中...</span></h4>';
    html += '<div class="section-content collapsed"><div id="esMonitorBody" style="padding:8px;color:var(--text2)">加载中...</div></div>';

    content.innerHTML = html;

    // 绑定 section-head 点击展开/折叠（同时标注 data-sec，供 summary 卡片定位）
    content.querySelectorAll('.section-head').forEach(el => {
      const secKey = _monitorSecKey(el);
      if (secKey) syncSummarySub(secKey, el);   // 标题右侧的状态/统计 → 卡片第三行
      el.addEventListener('click', function() {
        const sib = this.nextElementSibling;
        if (sib && sib.classList.contains('section-content')) {
          sib.classList.toggle('collapsed');
          this.classList.toggle('expanded');
          syncSummaryCardState();   // 手动折叠/展开后同步卡片高亮
        }
      });
    });

    // 异步加载桥接/虚拟设备/辅助元素/用电计量/媒体播放列表/自动化/定时精灵数据
    loadMonitorBridge();
    loadMonitorVirtual();
    loadMonitorHelper();
    loadMonitorPower();
    loadMonitorMedia();
    loadMonitorAutomation();
    loadMonitorTimer();
    loadMonitorGroups();
    loadMonitorDailyStats();
    loadMonitorFootprint();
    loadMonitorHealth();
    loadMonitorBillHub();
    loadMonitorEventStore();
  } catch(e) {
    content.innerHTML = '<div class="empty">请求失败: ' + escHtml(String(e)) + '</div>';
    document.getElementById('pagination').style.display = 'none';
    document.getElementById('filterBar').style.display = 'none';
  }
}

// 系统监控 · 一生足迹：总览 + 用户表（数据取自 /footprint/overview + /users）
async function loadMonitorFootprint() {
  const body = document.getElementById('fpMonitorBody');
  const stat = document.getElementById('fpMonitorStat');
  if (!body) return;
  const base = '/api/ha_data_store/footprint';
  try {
    const results = await Promise.all([
      HdsBoot.fetchJSON(base + '/overview').catch(function () { return {}; }),
      HdsBoot.fetchJSON(base + '/users').catch(function () { return {}; }),
    ]);
    const ov = results[0] || {};
    const us = results[1] || {};
    if (!ov.success) {
      body.innerHTML = '<span style="color:var(--text2)">'
        + escHtml(ov.error || '加载失败（接口未启用或 Key 无效）') + '</span>';
      if (stat) stat.textContent = '加载失败';
      return;
    }
    const items = (us && us.items) || [];
    if (stat) {
      stat.textContent = (ov.days || 0) + ' 天 · ' + (ov.distance_km || 0) + ' km · '
        + items.length + ' 人';
      // 异步更新后要把标题右侧统计重新同步到卡片第三行（首次渲染时还是「加载中...」）
      const head = stat.closest('.section-head');
      if (head) syncSummarySub('footprint', head);
    }
    const numEl = document.querySelector('#footprintCard .num');
    if (numEl) numEl.textContent = items.length || 0;

    let html = '<div class="table-wrap"><table><thead><tr>'
      + '<th style="width:12%">user</th><th style="width:8%">点数</th><th style="width:8%">天数</th>'
      + '<th style="width:11%">总里程</th><th style="width:12%">首次</th><th style="width:12%">最近</th>'
      + '<th style="width:9%">首日</th><th style="width:9%">末日</th>'
      + '<th style="width:18%">关联配置</th></tr></thead><tbody>';
    if (!items.length) {
      html += '<tr><td colspan="7" class="empty">暂无数据（上传文件或 POST 点后自动出现）</td></tr>';
    }
    items.forEach(function (u) {
      html += '<tr><td><b>' + escHtml(u.user) + '</b>'
        + (u.matched ? '' : '<br><span style="font-size:12px;color:#e6a23c">⚠ 无关联配置</span>')
        + '</td><td>' + (u.point_count || 0) + '</td><td>' + (u.day_count || 0) + '</td>'
        + '<td>' + (u.distance_km || 0) + ' km</td>'
        + '<td style="font-size:12px">' + escHtml(u.first_time || '-') + '</td>'
        + '<td style="font-size:12px">' + escHtml(u.last_time || '-') + '</td>'
        + '<td style="font-size:12px">' + escHtml(u.first_date || '-') + '</td>'
        + '<td style="font-size:12px">' + escHtml(u.last_date || '-') + '</td>'
        + '<td>' + ((u.config_ids || []).length
          ? (u.config_ids || []).map(function (i) { return '<code>' + escHtml(i) + '</code>'; }).join(' ')
          : '<span class="hint">-</span>')
        + '</td></tr>';
    });
    html += '</tbody></table></div>';
    html += '<div class="hint" style="margin-top:6px">总览：' + (ov.points || 0) + ' 点 · '
      + (ov.days || 0) + ' 天 · ' + (ov.distance_km || 0) + ' km · '
      + escHtml(ov.first_date || '-') + ' ~ ' + escHtml(ov.last_date || '-')
      + ' · 最长一天 ' + escHtml(ov.longest_date || '-') + '（' + (ov.longest_km || 0) + ' km）'
      + (ov.top_province ? ' · 常驻 ' + escHtml(ov.top_province) : '')
      + '</div>';
    body.innerHTML = html;
  } catch (e) {
    body.innerHTML = '<span style="color:var(--text2)">加载失败：' + escHtml(String(e)) + '</span>';
  }
}

// 系统监控 · 个人健康：用户 + 样本/锻炼/坐标覆盖（数据取自 /ph/users + /ph?type=ph_meta/ph_status）
async function loadMonitorHealth() {
  const body = document.getElementById('phMonitorBody');
  const stat = document.getElementById('phMonitorStat');
  if (!body) return;
  const PH = '/api/ha_data_store/ph';
  try {
    const results = await Promise.all([
      HdsBoot.fetchJSON(PH + '/users').catch(function () { return {}; }),
      HdsBoot.fetchJSON(PH + '?type=ph_meta').catch(function () { return {}; }),
    ]);
    const usersResp = results[0] || {};
    const metaResp = results[1] || {};
    const users = usersResp.users || [];
    const meta = metaResp.data || {};

    const statuses = await Promise.all(users.map(function (u) {
      return HdsBoot.fetchJSON(PH + '?type=ph_status&person=' + encodeURIComponent(u.person_key))
        .catch(function () { return {}; })
        .then(function (j) { return { user: u, s: (j && j.data) || {} }; });
    }));

    let geoOk = 0, geoTotal = 0, lastTs = 0;
    statuses.forEach(function (x) {
      const s = x.s || {};
      geoOk += (s.geo && s.geo.ok) || 0;
      geoTotal += (s.geo && s.geo.total) || 0;
      if (s.last_sample_ts && s.last_sample_ts > lastTs) lastTs = s.last_sample_ts;
    });
    const lastPost = users.map(function (u) { return u.last_post_at || ''; })
      .filter(Boolean).sort().pop() || '-';
    const lastSample = lastTs ? new Date(lastTs * 1000).toLocaleString() : '-';

    if (stat) {
      stat.textContent = users.length + ' 人 · '
        + Number(meta.samples || 0).toLocaleString() + ' 样本 · '
        + (meta.workouts || 0) + ' 锻炼';
      const head = stat.closest('.section-head');
      if (head) syncSummarySub('health', head);
    }
    const numEl = document.querySelector('#healthCard .num');
    if (numEl) numEl.textContent = users.length || 0;

    let html = '<div style="display:flex;gap:14px;flex-wrap:wrap;margin-bottom:8px;font-size:12px">'
      + '<span>样本 <b>' + Number(meta.samples || 0).toLocaleString() + '</b></span>'
      + '<span>锻炼 <b>' + (meta.workouts || 0) + '</b></span>'
      + '<span>指标 <b>' + (meta.metrics || 0) + '</b></span>'
      + '<span>范围 <b>' + escHtml(meta.from || '-') + ' ~ ' + escHtml(meta.to || '-') + '</b></span>'
      + '<span>最后上报 <b>' + escHtml(lastPost) + '</b></span>'
      + '<span>最后样本 <b>' + escHtml(lastSample) + '</b></span>'
      + '<span>坐标 <b>' + geoOk + '/' + geoTotal + '</b></span>'
      + '</div>';

    if (!users.length) {
      html += '<div class="empty" style="padding:8px">尚未创建个人健康用户。'
        + '<button class="btn-accent" style="margin-left:8px" onclick="switchTab(\'manage\');switchSubTab(\'health\')">前往创建</button></div>';
    } else {
      html += '<div class="table-wrap"><table><thead><tr>'
        + '<th style="width:14%">姓名</th><th style="width:14%">标识</th><th style="width:8%">启用</th>'
        + '<th style="width:10%">样本</th><th style="width:18%">最后上报</th>'
        + '<th style="width:18%">最后样本</th><th style="width:10%">坐标覆盖</th>'
        + '</tr></thead><tbody>';
      statuses.forEach(function (x) {
        const u = x.user || {};
        const s = x.s || {};
        const g = s.geo || {};
        const sampleAt = s.last_sample_ts ? fmtWallClock(s.last_sample_ts) : '-';
        html += '<tr>'
          + '<td><b>' + escHtml(u.name || u.person_key || '-') + '</b></td>'
          + '<td><code>' + escHtml(u.person_key || '-') + '</code></td>'
          + '<td>' + (u.enabled ? '<span class="badge badge-online">启用</span>' : '<span class="badge badge-offline">停用</span>') + '</td>'
          + '<td>' + Number(s.samples || 0).toLocaleString() + '</td>'
          + '<td style="font-size:12px">' + escHtml(u.last_post_at || '-') + '</td>'
          + '<td style="font-size:12px">' + escHtml(sampleAt) + '</td>'
          + '<td>' + ((g.total || 0) ? ((g.ok || 0) + '/' + g.total) : '-') + '</td>'
          + '</tr>';
      });
      html += '</tbody></table></div>';
      if (!Number(meta.samples || 0)) {
        html += '<div class="hint" style="margin-top:6px">样本为 0：可以运行导入脚本，或用 iOS 快捷指令 POST 到该用户地址。</div>';
      }
    }
    body.innerHTML = html;
  } catch (e) {
    body.innerHTML = '<span style="color:var(--text2)">加载失败：' + escHtml(String(e)) + '</span>';
    if (stat) stat.textContent = '加载失败';
  }
}

// 汇总各分类的异常明细（口径与后端 health 判定一致），供点击角标气泡展示
function buildIssueDetails(d, commTypeNames) {
  const out = {};
  function add(key, item) { (out[key] = out[key] || []).push(item); }
  const types = d.types || {};
  const CAT_KEY = { device: 'device', environment: 'environment', attribute: 'attribute' };
  const commSet = commTypeNames || new Set();

  // 设备类 / 传感器类 / 属性提取：仅 status = unavailable 计入异常
  (d.entities || []).forEach(e => {
    let key = CAT_KEY[e.category];
    if (e.category === 'attribute' && commSet.has(String(e.attr_type || ''))) key = 'comm';
    if (!key || e.status !== 'unavailable') return;
    add(key, {
      title: e.entity_id,
      sub: [e.name, e.room].filter(Boolean).join(' · '),
      reason: '实体状态: ' + (e.state || 'unavailable'),
      time: e.last_updated || '',
    });
  });

  // 实体→json：实体不可用 或 导出文件不存在（updated_at 为空视为文件未生成）
  (d.exports || []).forEach(e => {
    const reasons = [];
    if (e.status !== '在线') reasons.push('实体状态: ' + (e.state || 'unavailable'));
    if (!e.updated_at) reasons.push('导出文件不存在或尚未生成');
    if (!reasons.length) return;
    add('export', { title: e.entity_id, sub: '文件: ' + (e.file_name || '-'),
                    reason: reasons.join('；'), time: e.updated_at || '' });
  });

  // json→实体：文件不存在 / 生成实体不可用
  const fsInfo = (types.file_source || {}).files || [];
  (d.file_sources || []).forEach((e, i) => {
    const info = fsInfo[i] || {};
    const reasons = [];
    if (info.exists === false) reasons.push('文件不存在');
    if (info.ent_ok === false) reasons.push('生成实体不可用');
    if (!reasons.length) return;
    add('file_source', { title: e.name || ('#' + e.id), sub: '路径: ' + (e.file_path || '-'),
                         reason: reasons.join('；'), time: e.updated_at || '' });
  });

  // API→实体：请求失败 / 生成实体不可用
  const asInfo = (types.api_source || {}).sources || [];
  (d.api_sources || []).forEach((e, i) => {
    const info = asInfo[i] || {};
    const reasons = [];
    if ((e.fail_count || 0) > 0) reasons.push('API 请求失败 ' + e.fail_count + ' 次');
    if (info.ent_ok === false) reasons.push('生成实体不可用');
    if (!reasons.length) return;
    add('api_source', { title: e.name || ('#' + e.id), sub: 'URL: ' + (e.url || '-'),
                        reason: reasons.join('；'), time: e.updated_at || '' });
  });

  // 实体→网络 / 小爱对话 / 打印机：配置实体状态不可用
  (d.push_targets || []).forEach(p => {
    if (p.status === '在线') return;
    add('push_target', { title: p.entity_id, sub: p.name || '',
                         reason: '实体状态: ' + (p.state || 'unavailable'), time: p.updated_at || '' });
  });
  (d.xiaoai || []).forEach(x => {
    if (x.status === '在线') return;
    add('xiaoai', { title: x.entity_id, sub: x.name || '',
                    reason: '实体状态: ' + (x.state || 'unavailable'), time: x.updated_at || '' });
  });
  (d.printer || []).forEach(p => {
    if (p.status === '在线') return;
    add('printer', { title: p.name || '-',
                     sub: '统计: ' + (p.stats_entity || '-') + ' · 详细: ' + (p.detail_entity || '-'),
                     reason: '统计实体状态: ' + (p.stats_state || 'unavailable'), time: p.updated_at || '' });
  });

  return out;
}

// 点击卡片右上角异常角标 → 弹出气泡显示该分类的具体异常项
function showIssueBubble(ev, el) {
  if (ev && ev.stopPropagation) ev.stopPropagation();
  const key = el.getAttribute('data-issue') || '';
  const label = el.getAttribute('data-issue-label') || key;
  const list = (window._issueDetails || {})[key] || [];
  const prev = document.getElementById('issueBubble');
  const samePill = prev && prev.getAttribute('data-key') === key;
  closeIssueBubble();
  if (samePill) return;  // 再次点击同一角标 = 关闭

  let body = '';
  if (list.length) {
    list.forEach(it => {
      body += '<div class="ib-item"><div class="ib-entity">' + escHtml(it.title || '-');
      if (it.sub) body += '<span class="ib-sub">' + escHtml(it.sub) + '</span>';
      body += '</div>';
      if (it.reason) body += '<div class="ib-reason">' + escHtml(it.reason) + '</div>';
      if (it.time) body += '<div class="ib-time">最后更新: ' + escHtml(it.time) + '</div>';
      body += '</div>';
    });
  } else {
    body = '<div class="ib-empty">该分类暂无异常明细</div>';
  }

  const b = document.createElement('div');
  b.id = 'issueBubble';
  b.setAttribute('data-key', key);
  b.innerHTML = '<div class="ib-head"><span>' + escHtml(label) + ' · 异常 ' +
                (list.length || el.textContent.trim()) + ' 个</span>' +
                '<button class="ib-x" title="关闭">✕</button></div>' +
                '<div class="ib-body">' + body + '</div>';
  b.querySelector('.ib-x').addEventListener('click', closeIssueBubble);
  b.addEventListener('click', function(e) { e.stopPropagation(); });
  document.body.appendChild(b);

  // 贴在角标下方；下方空间不足则显示在角标上方
  const r = el.getBoundingClientRect();
  const bw = b.offsetWidth, bh = b.offsetHeight;
  const left = Math.max(8, Math.min(r.right - bw, window.innerWidth - bw - 8));
  let top = r.bottom + 6;
  if (top + bh > window.innerHeight - 8) top = Math.max(8, r.top - bh - 6);
  b.style.left = left + 'px';
  b.style.top = top + 'px';

  if (!window._issueBubbleBound) {
    window._issueBubbleBound = true;
    document.addEventListener('click', closeIssueBubble);
    document.addEventListener('keydown', function(e) { if (e.key === 'Escape') closeIssueBubble(); });
    window.addEventListener('resize', closeIssueBubble);
    // 气泡自身内部滚动不关闭
    window.addEventListener('scroll', function(e) {
      const b = document.getElementById('issueBubble');
      if (b && e.target && e.target !== document && b.contains(e.target)) return;
      closeIssueBubble();
    }, true);
  }
}

function closeIssueBubble() {
  const b = document.getElementById('issueBubble');
  if (b) b.remove();
}

// 系统监控 · 个人账单：用户与账单统计（数据取自 /api/ha_data_store/billhub/users + /sources）
async function loadMonitorBillHub() {
  const body = document.getElementById('bhMonitorBody');
  const stat = document.getElementById('bhMonitorStat');
  if (!body) return;
  const API = '/api/ha_data_store';
  try {
    const results = await Promise.all([
      HdsBoot.fetchJSON(API + '/billhub/users').catch(function () { return {}; }),
      HdsBoot.fetchJSON(API + '/billhub/sources').catch(function () { return {}; }),
    ]);
    const users = (results[0] && results[0].items) || [];
    const sources = (results[1] && results[1].items) || [];
    const enabled = users.filter(function (u) { return u.enabled; }).length;
    const billCount = users.reduce(function (s, u) { return s + (Number(u.bill_count) || 0); }, 0);
    const lastPost = users.map(function (u) { return u.last_post_at || ''; })
      .filter(Boolean).sort().pop() || '-';
    const lastBill = users.map(function (u) { return u.last_bill_time || ''; })
      .filter(Boolean).sort().pop() || '-';

    // 摘要卡片数字 + 第三行统计
    const numEl = document.querySelector('#billhubCard .num');
    if (numEl) numEl.textContent = users.length || 0;
    if (stat) {
      stat.textContent = users.length + ' 人 · ' + billCount.toLocaleString() + ' 条账单 · ' + sources.length + ' 数据源';
      const head = stat.closest('.section-head');
      if (head) syncSummarySub('billhub', head);
    }

    let html = '<div style="display:flex;gap:14px;flex-wrap:wrap;margin-bottom:8px;font-size:12px">'
      + '<span>用户 <b>' + users.length + '</b>（启用 ' + enabled + '）</span>'
      + '<span>账单 <b>' + billCount.toLocaleString() + '</b> 条</span>'
      + '<span>数据源 <b>' + sources.length + '</b></span>'
      + '<span>最后上报 <b>' + escHtml(lastPost) + '</b></span>'
      + '<span>最后账单 <b>' + escHtml(lastBill) + '</b></span>'
      + '</div>';

    if (!users.length) {
      html += '<div class="empty" style="padding:8px">尚未创建个人账单用户。'
        + '<button class="btn-accent" style="margin-left:8px" onclick="switchTab(\'manage\');switchSubTab(\'billhub\')">前往创建</button></div>';
    } else {
      html += '<div class="table-wrap"><table><thead><tr>'
        + '<th style="width:16%">姓名</th><th style="width:18%">标识</th><th style="width:8%">启用</th>'
        + '<th style="width:12%">账单数</th><th style="width:20%">最后上报</th><th style="width:20%">最后账单</th>'
        + '<th style="width:90px">操作</th></tr></thead><tbody>';
      users.forEach(function (u) {
        html += '<tr>'
          + '<td>' + escHtml(u.name || u.person_key || '') + '</td>'
          + '<td><code>' + escHtml(u.person_key || '') + '</code></td>'
          + '<td>' + (u.enabled ? '<span class="badge badge-online">启用</span>' : '<span class="badge badge-offline">停用</span>') + '</td>'
          + '<td>' + (Number(u.bill_count) || 0).toLocaleString() + '</td>'
          + '<td style="font-size:12px">' + escHtml(u.last_post_at || '-') + '</td>'
          + '<td style="font-size:12px">' + escHtml(u.last_bill_time || '-') + '</td>'
          + '<td><button class="btn-accent" style="font-size:11px;padding:2px 7px" '
          + 'onclick="switchTab(\'manage\');switchSubTab(\'billhub\')">管理</button></td>'
          + '</tr>';
      });
      html += '</tbody></table></div>';
    }
    body.innerHTML = html;
  } catch (err) {
    body.innerHTML = '<div class="empty">个人账单加载失败：' + escHtml(String(err)) + '</div>';
  }
}

// 系统监控 · 事件存储：配置与事件总览（数据取自 /api/ha_data_store/event_store/*）
async function loadMonitorEventStore() {
  const body = document.getElementById('esMonitorBody');
  const stat = document.getElementById('esMonitorStat');
  if (!body) return;
  const API = '/api/ha_data_store/event_store';
  try {
    const results = await Promise.all([
      HdsBoot.fetchJSON(API + '/configs').catch(function () { return {}; }),
      HdsBoot.fetchJSON(API + '/events?size=1').catch(function () { return {}; }),
      HdsBoot.fetchJSON(API + '/periods').catch(function () { return {}; }),
    ]);
    const configs = (results[0] && results[0].items) || [];
    const total = (results[1] && results[1].total) || 0;
    const years = (results[2] && results[2].items) || [];
    const enabled = configs.filter(function (c) { return c.enabled; }).length;
    const latest = ((results[1] && results[1].items) || [])[0];
    const lastTime = latest ? (latest.time || '') : '-';

    // 与其它子 tab 一致：监控页加载时统一刷新角标
    setSubTabBadge('eventstore', configs.length);

    const numEl = document.querySelector('#eventStoreCard .num');
    if (numEl) numEl.textContent = configs.length || 0;
    if (stat) {
      stat.textContent = configs.length + ' 个配置 · ' + Number(total).toLocaleString() + ' 条事件';
      const head = stat.closest('.section-head');
      if (head) syncSummarySub('eventstore', head);
    }

    let html = '<div style="display:flex;gap:14px;flex-wrap:wrap;margin-bottom:8px;font-size:12px">'
      + '<span>启用配置 <b>' + enabled + '</b> / ' + configs.length + '</span>'
      + '<span>事件总数 <b>' + Number(total).toLocaleString() + '</b></span>'
      + '<span>覆盖年份 <b>' + years.map(function (y) { return y.year; }).join(', ') + '</b></span>'
      + '<span>最新事件 <b>' + escHtml(lastTime) + '</b></span>'
      + '</div>';

    if (!configs.length) {
      html += '<div class="empty" style="padding:8px">尚未创建事件存储配置。'
        + '<button class="btn-accent" style="margin-left:8px" onclick="switchTab(\'manage\');switchSubTab(\'eventstore\')">前往创建</button></div>';
    } else {
      html += '<div class="table-wrap"><table><thead><tr>'
        + '<th style="width:22%">主实体</th><th style="width:14%">名称 / 房间</th>'
        + '<th style="width:24%">state_attr 来源</th><th style="width:20%">entity_state 来源</th>'
        + '<th style="width:8%">启用</th><th style="width:12%">操作</th></tr></thead><tbody>';
      configs.forEach(function (c) {
        const attrTxt = c.attr_path
          ? escHtml(c.attr_path) + (c.attr_source ? '<br><span class="hint">' + escHtml(c.attr_source) + '</span>' : '')
          : '<span class="hint">（不记）</span>';
        html += '<tr>'
          + '<td><code>' + escHtml(c.entity_id) + '</code></td>'
          + '<td>' + escHtml(c.name || '-') + (c.room ? '<br><span class="hint">' + escHtml(c.room) + '</span>' : '') + '</td>'
          + '<td style="font-size:12px">' + attrTxt + '</td>'
          + '<td style="font-size:12px">' + (c.entity_state_source ? '<code>' + escHtml(c.entity_state_source) + '</code>' : '<span class="hint">（不记）</span>') + '</td>'
          + '<td><span class="badge ' + (c.enabled ? 'badge-online' : 'badge-offline') + '" style="font-size:10px;padding:1px 6px">'
          + (c.enabled ? '启用' : '停用') + '</span></td>'
          + '<td><button class="btn-accent" style="font-size:11px;padding:2px 7px" '
          + 'onclick="switchTab(\'manage\');switchSubTab(\'eventstore\')">配置</button></td>'
          + '</tr>';
      });
      html += '</tbody></table></div>';
    }
    body.innerHTML = html;
  } catch (err) {
    body.innerHTML = '<div class="empty">事件存储加载失败：' + escHtml(String(err)) + '</div>';
  }
}

async function loadMonitorBridge() {
  try {
    var cj = await HdsBoot.fetchJSON(BRIDGE_CONN_API);
    var ej = await HdsBoot.fetchJSON(BRIDGE_ENT_API);
    var conns = cj.data || [];
    var ents = ej.data || [];

    var card = document.getElementById('bridgeCard');
    if (card) card.querySelector('.num').textContent = conns.length;

    var stat = document.getElementById('bridgeStat');
    if (stat) stat.textContent = conns.length + ' 连接, ' + ents.length + ' 实体';
    syncSummarySub('bridge');   // 同步到卡片第三行

    setSubTabBadge('bridge', conns.length);

    var tbl = document.getElementById('bridgeTbl');
    if (!tbl) return;
    if (!conns.length) { tbl.innerHTML = '<div class="empty">暂无桥接连接</div>'; return; }

    var html = '<div class="table-wrap"><table><thead><tr><th>ID</th><th>名称</th><th>远程地址</th><th>SSL</th><th>桥接实体数</th></tr></thead><tbody>';
    conns.forEach(function(c) {
      var cnt = ents.filter(function(e) { return e.connection_id === c.id; }).length;
      html += '<tr><td>' + c.id + '</td><td>' + escHtml(c.name||c.remote_url) + '</td>' +
        '<td>' + escHtml(c.remote_url) + '</td><td>' + (c.verify_ssl ? '✅' : '❌') + '</td>' +
        '<td>' + cnt + '</td></tr>';
    });
    html += '</tbody></table></div>';
    tbl.innerHTML = html;
  } catch(e) { /* silent */ }
}

async function loadMonitorVirtual() {
  try {
    var json = await HdsBoot.fetchJSON(VD_API);
    var devices = json.data || [];

    var card = document.getElementById('virtualCard');
    if (card) card.querySelector('.num').textContent = devices.length;

    var stat = document.getElementById('virtualStat');
    if (stat) stat.textContent = devices.length + ' 个虚拟设备';
    syncSummarySub('virtual');   // 同步到卡片第三行

    setSubTabBadge('virtual', devices.length);

    var tbl = document.getElementById('virtualTbl');
    if (!tbl) return;
    if (!devices.length) { tbl.innerHTML = '<div class="empty">暂无虚拟设备</div>'; return; }

    var html = '<div class="table-wrap"><table><thead><tr><th>实体 ID</th><th>类型</th><th>设备名</th><th>实体数</th></tr></thead><tbody>';
    devices.forEach(function(d) {
      html += '<tr><td>' + escHtml(d.entity_id) + '</td><td>' + escHtml(d.device_type) + '</td>' +
        '<td>' + escHtml(d.device_name) + '</td><td>' + d.entity_count + '</td></tr>';
    });
    html += '</tbody></table></div>';
    tbl.innerHTML = html;
  } catch(e) { /* silent */ }
}

// 辅助元素类型显示名
var HELPER_TYPE_LABEL = {
  input_boolean: '开关', binary_sensor: '二元状态', input_number: '数值',
  counter: '计数器', input_select: '下拉', input_button: '按钮', input_text: '文本',
  net_switch: '网络开关', net_number: '网络数值', net_select: '网络下拉',
  net_button: '网络按钮', net_text: '网络文本'
};

async function loadMonitorHelper() {
  try {
    var json = await HdsBoot.fetchJSON(HELPER_API);
    var helpers = json.data || [];

    var card = document.getElementById('helperCard');
    if (card) card.querySelector('.num').textContent = helpers.length;

    var stat = document.getElementById('helperStat');
    if (stat) stat.textContent = helpers.length + ' 个辅助元素';
    syncSummarySub('helper');   // 同步到卡片第三行

    setSubTabBadge('helper', helpers.length);

    var tbl = document.getElementById('helperTbl');
    if (!tbl) return;
    if (!helpers.length) { tbl.innerHTML = '<div class="empty">暂无辅助元素</div>'; return; }

    var html = '<div class="table-wrap"><table><thead><tr><th>实体 ID</th><th>类型</th><th>名称</th><th>源实体</th></tr></thead><tbody>';
    helpers.forEach(function(d) {
      var typeLbl = HELPER_TYPE_LABEL[d.source_type] || d.source_type;
      html += '<tr><td>' + escHtml(d.entity_id) + '</td><td>' + escHtml(typeLbl) + '</td>' +
        '<td>' + escHtml(d.device_name) + '</td><td style="color:var(--text2)">' + escHtml(d.source_entity_id || '-') + '</td></tr>';
    });
    html += '</tbody></table></div>';
    tbl.innerHTML = html;
  } catch(e) { /* silent */ }
}

async function loadMonitorPower() {
  try {
    var json = await HdsBoot.fetchJSON(POWER_API + '?type=configs');
    var meters = json.data || [];

    var card = document.getElementById('powerCard');
    if (card) card.querySelector('.num').textContent = meters.length;

    var stat = document.getElementById('powerStat');
    if (stat) stat.textContent = meters.length + ' 个功率计量';
    syncSummarySub('power');   // 同步到卡片第三行

    setSubTabBadge('power', meters.length);

    var tbl = document.getElementById('powerTbl');
    if (!tbl) return;
    if (!meters.length) { tbl.innerHTML = '<div class="empty">暂无功率计量</div>'; return; }

    var html = '<div class="table-wrap"><table><thead><tr><th>功率实体</th><th>设备名称</th><th>房间</th><th>ID段</th><th>单位</th></tr></thead><tbody>';
    meters.forEach(function(d) {
      html += '<tr><td>' + escHtml(d.entity_id) + '</td><td>' + escHtml(d.device_name || '') + '</td>' +
        '<td>' + escHtml(d.room || '') + '</td><td>' + escHtml(d.id_slug || '') + '</td>' +
        '<td>' + escHtml(d.unit || 'W') + '</td></tr>';
    });
    html += '</tbody></table></div>';
    tbl.innerHTML = html;
  } catch(e) { /* silent */ }
}

async function loadMonitorMedia() {
  try {
    var json = await HdsBoot.fetchJSON(MEDIA_API);
    var playlists = (json.data || {}).playlists || [];
    var songs = playlists.reduce(function(a, p) { return a + (p.song_count || 0); }, 0);

    var card = document.getElementById('mediaCard');
    if (card) card.querySelector('.num').textContent = playlists.length;

    var stat = document.getElementById('mediaStat');
    if (stat) stat.textContent = playlists.length + ' 个播放列表, ' + songs + ' 首歌';
    syncSummarySub('media');   // 同步到卡片第三行

    if (typeof setMediaTabBadge === 'function') setMediaTabBadge(playlists);   // 顺带刷新管理页子选项卡角标

    var tbl = document.getElementById('mediaTbl');
    if (!tbl) return;
    if (!playlists.length) { tbl.innerHTML = '<div class="empty">暂无媒体播放列表</div>'; return; }

    var html = '<div class="table-wrap"><table><thead><tr><th>ID</th><th>播放列表名称</th><th>歌曲数</th><th>创建时间</th><th>更新时间</th></tr></thead><tbody>';
    playlists.forEach(function(p) {
      html += '<tr><td>' + p.id + '</td><td>' + escHtml(p.name || '') + '</td><td>' + (p.song_count || 0) +
        '</td><td>' + escHtml(p.created_at || '') + '</td><td>' + escHtml(p.updated_at || '') + '</td></tr>';
    });
    html += '</tbody></table></div>';
    tbl.innerHTML = html;
  } catch(e) { /* silent */ }
}

// 「🤖 自动化」监控区块：数据取自「自动化」选项卡接口 /api/ha_data_store/automations
async function loadMonitorAutomation() {
  try {
    var json = await HdsBoot.fetchJSON('/api/ha_data_store/automations?page=1&size=200');
    var items = (json.success && json.items) ? json.items : [];
    var total = json.total || items.length;
    var on = items.filter(function(a) { return a.enabled; }).length;
    var off = items.length - on;

    var card = document.getElementById('automationCard');
    if (card) card.querySelector('.num').textContent = total;

    var stat = document.getElementById('autoMonitorStat');
    if (stat) stat.textContent = total + ' 条 · 启用 ' + on + ' · 停用 ' + off;
    syncSummarySub('automation');   // 同步到卡片第三行

    var tbl = document.getElementById('autoMonitorTbl');
    if (!tbl) return;

    var cnt = function(arr) { return Array.isArray(arr) ? arr.length : 0; };
    var head = '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px">'
      + '<button class="btn-accent" onclick="gotoAutoManage()">⚙️ 前往「自动化」选项卡</button>'
      + '<span class="hint">ha_data_store 自建自动化（定时/条件/动作），执行记录见「自动化 → 📋 执行记录」</span></div>';
    if (!items.length) { tbl.innerHTML = head + '<div class="empty">暂无自动化</div>'; return; }

    var html = head + '<div class="table-wrap"><table><thead><tr>'
      + '<th style="width:6%">ID</th><th style="width:26%">名称</th><th style="width:18%">触发</th>'
      + '<th style="width:10%">条件/动作</th><th style="width:9%">启用</th>'
      + '<th style="width:16%">上次运行</th><th style="width:15%">上次结果</th></tr></thead><tbody>';
    items.forEach(function(a) {
      html += '<tr><td>' + a.id + '</td>'
        + '<td>' + escHtml(String(a.name || '')) + '</td>'
        + '<td style="font-size:12px">' + escHtml(describeAutoTrigger(a)) + '</td>'
        + '<td style="font-size:12px">' + cnt(a.conditions) + ' / ' + cnt(a.actions) + '</td>'
        + '<td><span class="badge ' + (a.enabled ? 'badge-online' : 'badge-offline') + '">'
        + (a.enabled ? '启用' : '停用') + '</span></td>'
        + '<td style="font-size:12px;color:var(--text2)">' + escHtml(a.last_run || '-') + '</td>'
        + '<td style="font-size:12px">' + (a.last_result ? escHtml(AUTO_STAT_MAP[a.last_result] || a.last_result) : '-') + '</td></tr>';
    });
    html += '</tbody></table></div>';
    if (total > items.length) {
      html += '<div class="hint" style="padding:6px 8px">仅显示前 ' + items.length +
              ' 条（共 ' + total + ' 条，完整列表见「自动化」选项卡）</div>';
    }
    tbl.innerHTML = html;
  } catch(e) { /* silent */ }
}

// ============================================================
//  定时精灵管理（一期：任务列表 / 修改时长或触发时间 / 取消）
//  复用 /api/ha_data_store/timer[/tasks|/update|/cancel]
// ============================================================
const TimerElvesUI = (() => {
  let tasks = [];
  let editing = null;   // { id, field: 'duration'|'schedule_time' }

  const VAL = (id) => {
    const el = document.getElementById(id);
    return el ? String(el.value || '').trim() : '';
  };
  const BASE = () => '/api/ha_data_store/timer';
  const keyQ = () => {
    const k = (typeof getPageKey === 'function') ? (getPageKey() || '') : '';
    return k ? 'key=' + encodeURIComponent(k) : '';
  };
  const esc = (s) => (typeof escHtml === 'function' ? escHtml(s)
    : String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));

  const STATUS = {
    active: ['badge-online', '进行中'],
    completed: ['badge-online', '已完成'],
    cancelled: ['badge-offline', '已取消'],
    failed: ['badge-offline', '失败'],
    error: ['badge-offline', '异常'],
    expired: ['badge-offline', '已过期'],
  };

  async function load() {
    const hint = document.getElementById('teHint');
    const body = document.getElementById('teBody');
    const stat = document.getElementById('teStat');
    const q = keyQ();
    if (!q) {
      if (hint) hint.textContent = '需要先在「🔑 API 访问」创建 Key，再用带 key 的地址打开本页。';
      if (body) body.innerHTML = '<tr><td colspan="7" class="empty" style="padding:14px">缺少 API Key</td></tr>';
      return;
    }
    if (hint) hint.textContent = '加载中…';
    const params = [];
    if (VAL('teStatus')) params.push('status=' + encodeURIComponent(VAL('teStatus')));
    if (VAL('teEntity')) params.push('entity_id=' + encodeURIComponent(VAL('teEntity')));
    const url = BASE() + '/tasks?' + q + (params.length ? '&' + params.join('&') : '');
    try {
      const r = await fetch(url);
      const j = await r.json();
      if (!j || !j.success) {
        if (hint) hint.textContent = '❌ ' + ((j && j.error) || '加载失败');
        return;
      }
      tasks = j.tasks || [];
      if (hint) hint.textContent = '';
      if (stat) stat.textContent = '共 ' + (j.count != null ? j.count : tasks.length) + ' 条任务';
      render();
      // 同步角标：活跃任务数
      try {
        const r2 = await fetch(BASE() + '?' + q);
        const j2 = await r2.json();
        if (j2 && j2.success) {
          if (typeof setSubTabBadge === 'function') setSubTabBadge('timer', j2.active_tasks || 0);
        }
      } catch (e2) { /* 角标不阻断 */ }
    } catch (e) {
      if (hint) hint.textContent = '❌ 请求失败：' + e;
    }
  }

  function render() {
    const body = document.getElementById('teBody');
    if (!body) return;
    if (!tasks.length) {
      body.innerHTML = '<tr><td colspan="7" class="empty" style="padding:14px">没有符合条件的任务</td></tr>';
      return;
    }
    let h = '';
    tasks.forEach((t) => {
      const id = t.task_id || t.id || '';
      const m = STATUS[t.status] || ['', t.status || '-'];
      const isRecurring = t.repeat_type && t.repeat_type !== 'none';
      const timing = isRecurring
        ? (t.schedule_time || '-') + (t.repeat_type ? ' (' + esc(t.repeat_type) + ')' : '')
        : (t.duration || '-');
      const canEdit = t.status === 'active' && !!id;
      const canCancel = t.status === 'active' && !!id;
      h += '<tr>'
        + '<td><b>' + esc(t.entity_name || '-') + '</b><br><code style="font-size:11px;color:var(--text2)">' + esc(t.entity_id || '') + '</code></td>'
        + '<td>' + esc(t.task_type || (isRecurring ? '周期' : '倒计时')) + '</td>'
        + '<td><span class="badge ' + m[0] + '" style="font-size:11px;padding:1px 8px">' + esc(m[1]) + '</span></td>'
        + '<td>' + esc(timing) + (t.next_execution ? '<br><span style="font-size:11px;color:var(--text2)">下次 ' + esc(t.next_execution) + '</span>' : '') + '</td>'
        + '<td style="max-width:220px;overflow:hidden;text-overflow:ellipsis" title="' + esc(t.action_desc || '') + '">' + esc(t.action_desc || '-') + '</td>'
        + '<td style="font-size:12px;color:var(--text2)">' + esc(t.created_at || '-') + '</td>'
        + '<td style="white-space:nowrap">'
        + (canEdit ? '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="TimerElvesUI.openEdit(\'' + esc(id) + '\')">修改</button> ' : '')
        + (canCancel ? '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="TimerElvesUI.cancelTask(\'' + esc(id) + '\')">取消</button>' : '')
        + '</td></tr>';
    });
    body.innerHTML = h;
  }

  function openEdit(id) {
    const t = tasks.find(x => (x.task_id || x.id) === id);
    if (!t) return;
    const isRecurring = t.repeat_type && t.repeat_type !== 'none';
    editing = { id, field: isRecurring ? 'schedule_time' : 'duration' };
    const box = document.getElementById('teEditBox');
    const label = document.getElementById('teEditFieldLabel');
    if (label) label.textContent = isRecurring ? '触发时间（HH:MM:SS）' : '时长（HH:MM:SS 或 MM:SS）';
    const val = document.getElementById('teEditValue');
    if (val) val.value = isRecurring ? (t.schedule_time || '') : (t.duration || '');
    const tid = document.getElementById('teEditTaskId');
    if (tid) tid.textContent = id;
    if (box) box.style.display = '';
    if (val) { try { val.focus(); } catch (e) { /* ignore */ } }
  }

  function closeEdit() {
    editing = null;
    const box = document.getElementById('teEditBox');
    if (box) box.style.display = 'none';
  }

  async function saveEdit() {
    if (!editing) return;
    const value = VAL('teEditValue');
    if (!value) { showToast('请填写值', false); return; }
    const q = keyQ();
    if (!q) { showToast('缺少 API Key', false); return; }
    try {
      const r = await fetch(BASE() + '/update?' + q, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ task_id: editing.id, patch: { [editing.field]: value } }),
      });
      const j = await r.json();
      if (j && j.success) {
        showToast('✅ 任务已更新', true);
        closeEdit();
        load();
      } else {
        showToast('❌ ' + ((j && j.error) || '更新失败'), false);
      }
    } catch (e) {
      showToast('❌ 请求失败：' + e, false);
    }
  }

  async function cancelTask(id) {
    if (!id || !await HdsDialog.confirm('确定取消该定时任务？')) return;
    const q = keyQ();
    if (!q) { showToast('缺少 API Key', false); return; }
    try {
      const r = await fetch(BASE() + '/cancel?' + q, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ task_id: id }),
      });
      const j = await r.json();
      if (j && j.success) {
        showToast('✅ 任务已取消', true);
        load();
      } else {
        showToast('❌ ' + ((j && j.error) || '取消失败'), false);
      }
    } catch (e) {
      showToast('❌ 请求失败：' + e, false);
    }
  }

  async function loadSettings() {
    const inp = document.getElementById('teRetentionDays');
    const hint = document.getElementById('teSettingsHint');
    if (!inp) return;
    try {
      const r = await fetch(BASE() + '/settings?noCache=1');
      const j = await r.json();
      if (!j || !j.success) {
        if (hint) hint.textContent = '读取失败：' + ((j && j.error) || r.status);
        return;
      }
      inp.value = j.retention_days;
      if (hint) hint.textContent = '当前：' + j.retention_days + ' 天';
    } catch (e) {
      if (hint) hint.textContent = '读取失败：' + e;
    }
  }

  async function saveSettings() {
    const inp = document.getElementById('teRetentionDays');
    const hint = document.getElementById('teSettingsHint');
    const raw = inp ? String(inp.value || '').trim() : '';
    if (raw === '' || !/^\d+$/.test(raw)) { showToast('请输入 0~3650 的整数', false); return; }
    const days = parseInt(raw, 10);
    if (isNaN(days) || days < 0 || days > 3650) { showToast('请输入 0~3650 的整数', false); return; }
    try {
      const r = await fetch(BASE() + '/settings', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ retention_days: days }),
      });
      const j = await r.json();
      if (j && j.success) {
        if (inp) inp.value = j.retention_days;
        if (hint) hint.textContent = '当前：' + j.retention_days + ' 天';
        showToast(j.message || '已保存', true);
      } else {
        showToast('❌ ' + ((j && j.error) || '保存失败'), false);
      }
    } catch (e) {
      showToast('❌ 请求失败：' + e, false);
    }
  }

  function mount() { loadSettings(); load(); }

  return { mount, load, openEdit, closeEdit, saveEdit, cancelTask, loadSettings, saveSettings };
})();

// 「⏱ 定时精灵」监控区块：数据取自 /api/ha_data_store/timer（概览 + 活跃任务）
// 与 /api/ha_data_store/timer/history（最近历史）；两个接口只受「API 访问」主开关约束，无需 key。
async function loadMonitorTimer() {
  try {
    // 定时接口强制校验 API Key：页面用 getPageKey() 取（URL 的 key 或后端注入的首枚 key）
    var pageKey = (typeof getPageKey === 'function') ? (getPageKey() || '') : '';
    var tblEl = document.getElementById('timerTbl');
    if (!pageKey) {
      if (tblEl) {
        tblEl.innerHTML = '<div class="hint" style="padding:6px 0">定时精灵接口需要 API Key：'
          + '请先在「系统配置 → 🔑 API 访问」创建 Key，再用带 key 的地址打开本页 '
          + '（或在「API 工具」里生成带 key 的地址）</div>';
      }
      return;
    }
    var keyQ = 'key=' + encodeURIComponent(pageKey);

    var ov = {};
    try {
      var j1 = await HdsBoot.fetchJSON('/api/ha_data_store/timer?' + keyQ);
      if (j1 && j1.success) ov = j1;
    } catch (e1) { /* silent */ }

    var hist = [];
    var histTotal = 0;
    try {
      var j2 = await HdsBoot.fetchJSON('/api/ha_data_store/timer/history?limit=20&' + keyQ);
      if (j2 && j2.success) {
        hist = j2.items || [];
        histTotal = j2.total || hist.length;
      }
    } catch (e2) { /* silent */ }

    var active = ov.active_tasks || 0;
    var card = document.getElementById('timerCard');
    if (card) card.querySelector('.num').textContent = active;

    var stat = document.getElementById('timerStat');
    if (stat) {
      stat.textContent = '活跃 ' + active + '（定时 ' + (ov.active_timers || 0)
        + ' · 周期 ' + (ov.active_schedules || 0) + '） · 今日 ' + (ov.today_task || 0)
        + ' · 成功 ' + (ov.successful_task || 0) + ' / 失败 ' + (ov.failed_task || 0);
    }
    syncSummarySub('timer');   // 同步到卡片第三行

    var tbl = document.getElementById('timerTbl');
    if (!tbl) return;

    var stateMap = {
      active: '进行中', completed: '已完成', failed: '失败', error: '异常',
      cancelled: '已取消', expired: '已过期',
    };
    var resultMap = {
      success: '成功', completed: '成功', failed: '失败', cancelled: '取消', unknown: '未知',
    };
    var activeItems = [].concat(
      Array.isArray(ov.timers) ? ov.timers : [],
      Array.isArray(ov.schedules) ? ov.schedules : []
    );

    var html = '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px">'
      + '<span class="hint">时区 ' + escHtml(ov.time_zone || '-')
      + ' · 内存任务 ' + (ov.total_tasks || 0) + ' 条'
      + ' · 增删改与完整历史见「API 工具 → ⏱ 定时精灵」</span></div>';

    if (activeItems.length) {
      html += '<div class="table-wrap"><table><thead><tr>'
        + '<th style="width:26%">实体</th><th style="width:8%">类型</th><th style="width:26%">到点动作</th>'
        + '<th style="width:12%">时长</th><th style="width:20%">结束 / 下次执行</th><th style="width:8%">状态</th>'
        + '</tr></thead><tbody>';
      activeItems.forEach(function(t) {
        var act = (t.action && (t.action.description || t.action.service)) || t.task_action || '';
        html += '<tr><td>' + escHtml(String(t.entity_name || t.entity_id || '-')) + '</td>'
          + '<td style="font-size:12px">' + (t.is_recurring ? '周期' : '定时') + '</td>'
          + '<td style="font-size:12px;color:var(--text2)">' + escHtml(String(act)) + '</td>'
          + '<td style="font-size:12px">' + escHtml(String(t.duration || '-')) + '</td>'
          + '<td style="font-size:12px;color:var(--text2)">'
          + escHtml(String(t.is_recurring ? (t.next_execution || '-') : (t.end_time || '-'))) + '</td>'
          + '<td><span class="badge badge-online">'
          + escHtml(stateMap[t.status] || String(t.status || '-')) + '</span></td></tr>';
      });
      html += '</tbody></table></div>';
    } else {
      html += '<div class="hint" style="padding:6px 0">当前没有正在计时的任务</div>';
    }

    html += '<div style="margin:12px 0 6px;color:var(--accent);font-weight:600">最近历史'
      + (histTotal > hist.length
          ? '（共 ' + histTotal + ' 条，显示最近 ' + hist.length + ' 条）' : '')
      + '</div>';
    if (!hist.length) {
      html += '<div class="empty">暂无历史记录</div>';
    } else {
      html += '<div class="table-wrap"><table><thead><tr>'
        + '<th style="width:24%">实体</th><th style="width:8%">类型</th><th style="width:24%">动作</th>'
        + '<th style="width:12%">结果</th><th style="width:32%">执行时间</th></tr></thead><tbody>';
      hist.forEach(function(h) {
        var res = String(h.execution_result || h.status || '');
        var ok = (res === 'success' || res === 'completed');
        html += '<tr><td>' + escHtml(String(h.entity_name || h.entity_id || '-')) + '</td>'
          + '<td style="font-size:12px">' + escHtml(String(h.task_type || '-')) + '</td>'
          + '<td style="font-size:12px;color:var(--text2)">' + escHtml(String(h.action_desc || '-')) + '</td>'
          + '<td><span class="badge ' + (ok ? 'badge-online' : 'badge-offline') + '">'
          + escHtml(resultMap[res] || res || '-') + '</span></td>'
          + '<td style="font-size:12px;color:var(--text2)">'
          + escHtml(String(h.executed_at || h.created_at || '-')) + '</td></tr>';
      });
      html += '</tbody></table></div>';
    }
    tbl.innerHTML = html;
  } catch (e) { /* silent */ }
}

// ==============================
//  🧩 实体编组（entity_groups）
//  后端：entity_group_views.py / entity_group_store.py
//  - 列表 GET  /entity_groups?enabled=all&include_members=1
//  - 新建 POST /entity_groups
//  - 更新 PUT  /entity_groups/{id}      （传 members 即整组替换）
//  - 删除 DELETE /entity_groups/{id}    （成员级联）
//  - 排序 POST /entity_groups/order     （sort = index*10）
//  注：页面已对 /api/* 自动补 key（见 getPageKey 附近的 fetch 猴补丁），这里不用手动拼。
// ==============================
const ENTITY_GROUPS_API = '/api/ha_data_store/entity_groups';
let egGroups = [];       // 最近一次列表（按 sort 顺序）
let egVersion = 0;       // 全局 version（脏检查用）
let egEditingId = '';    // 当前编辑中的编组 id；空 = 新建
let egOriginalMembers = [];   // 编辑前的成员（保存时保留 extra/icon，避免文本框覆盖丢掉参数）

async function egFetchJSON(url, opts) {
  try {
    if (!opts && typeof HdsBoot !== 'undefined') return HdsBoot.fetchJSON(url);
    const resp = await fetch(url, Object.assign({ credentials: 'same-origin' }, opts || {}));
    let json;
    try { json = await resp.json(); } catch (e2) { json = { success: false, error: 'HTTP ' + resp.status }; }
    if (!json || typeof json !== 'object') json = { success: false, error: '响应不是 JSON' };
    if (!json.success) json.error = json.error || ('HTTP ' + resp.status);
    return json;
  } catch (e) {
    return { success: false, error: String(e) };
  }
}

// 编组 id + kind → 编组实体 id（与后端 group_entity_domain() 完全同一规则）
//   ac → climate、lights/light → light、curtain → cover、
//   media → media_player、socket → switch、
//   mixed（混编）/ device / 未知 → switch
//   后端只看 kind、不看成员域，所以这里的预览就是最终实体前缀。
// 编组 ID 的 `eg_` 前缀已固定在输入框左侧，输入框里只填后半段（完整 id = 'eg_' + 后半段）。
// 后半段：2~32 位小写字母/数字/下划线，且不能以 _ 开头 → 拼出来一定是合法 entity object_id。
const EG_SLUG_RE = /^[a-z0-9][a-z0-9_]{1,31}$/;
const EG_KIND_DOMAIN = {
  ac: 'climate', climate: 'climate',
  lights: 'light', light: 'light',
  socket: 'switch', switch: 'switch',
  curtain: 'cover', cover: 'cover',
  media: 'media_player', media_player: 'media_player',
};

function egDomainOf(kind) {
  const k = String(kind || '').trim().toLowerCase();
  return EG_KIND_DOMAIN[k] || 'switch';
}

const EG_DOMAIN_NOTE = {
  climate: '（空调编组 → climate 实体，可用空调卡片控制温度/模式）',
  light: '（灯光编组 → light 实体，可用灯光卡片调亮度/色温/颜色）',
  cover: '（窗帘编组 → cover 实体，可用窗帘卡片开合/设位置）',
  media_player: '（媒体编组 → media_player 实体，可用媒体卡片播放/音量）',
  switch: '（socket / 混编 / 设备 → 聚合开关 switch 实体）',
};

function egEntityIdOf(groupId, kind) {
  return egDomainOf(kind) + '.hds_eg_' + String(groupId || '').replace(/^eg_/, '');
}

// 编组 ID 输入框里只有后半段（`eg_` 前缀固定显示在输入框左侧）
function egSlugOfInput() {
  const el = document.getElementById('egGroupId');
  return el ? String(el.value || '').trim().replace(/^eg_/i, '') : '';
}

function egPreviewEntityId() {
  const el = document.getElementById('egGroupId');
  const hint = document.getElementById('egIdHint');
  if (!el || !hint) return;
  // 前缀已固定：粘贴进来的 eg_ 自动剥掉，避免出现 eg_eg_xxx
  const cleaned = String(el.value || '').replace(/^\s*eg_/i, '');
  if (cleaned !== el.value) el.value = cleaned;
  const slug = cleaned.trim();
  const kindEl = document.getElementById('egKind');
  const kind = kindEl ? kindEl.value : '';
  const dom = egDomainOf(kind);
  if (!slug) {
    hint.innerHTML = 'entity_id：<code>' + dom + '.hds_eg_&lt;自动生成&gt;</code>（也可留空，保存后仍可改）';
    return;
  }
  if (!EG_SLUG_RE.test(slug)) {
    hint.innerHTML = '<span style="color:#e05252">后半段格式不对：2~32 位小写字母/数字/下划线，'
      + '且不能以 <code>_</code> 开头（前缀 <code>eg_</code> 已自动带上）</span>';
    return;
  }
  const raw = 'eg_' + slug;
  const changed = egEditingId && raw !== egEditingId;
  // 填了已存在的 id：提前告警（否则保存只会得到一句「编组已存在」）
  const owner = egGroups.find(function(g) { return g.id === raw; });
  if (owner && !(egEditingId && raw === egEditingId)) {
    hint.innerHTML = '<span style="color:#e05252">该 ID 已被「' + escHtml(owner.name || raw)
      + '」占用' + (egEditingId ? '，改 ID 会冲突，请换一个。'
        : '；保存时会询问是否改为更新它。想新建请换一个 ID。') + '</span>'
      + '<br>entity_id：<code>' + escHtml(egEntityIdOf(raw, kind)) + '</code>'
      + (EG_DOMAIN_NOTE[dom] ? '<span style="color:var(--text2)">' + EG_DOMAIN_NOTE[dom] + '</span>' : '');
    return;
  }
  hint.innerHTML = 'entity_id：<code>' + escHtml(egEntityIdOf(raw, kind)) + '</code>'
    + (changed ? '<span style="color:#e0a052">（改 id 会删除旧实体并按新 id 重建）</span>' : '')
    + (EG_DOMAIN_NOTE[dom] ? '<span style="color:var(--text2)">' + EG_DOMAIN_NOTE[dom] + '</span>' : '');
}

const EG_KIND_ICON = {
  mixed: 'mdi:home-group', lights: 'mdi:lightbulb-group', light: 'mdi:lightbulb',
  socket: 'mdi:power-socket', ac: 'mdi:air-conditioner', curtain: 'mdi:curtains',
  media: 'mdi:television', device: 'mdi:devices',
};
function egIconHtml(g) {
  var icon = (g && (g.icon || EG_KIND_ICON[g.kind])) || '';
  if (!icon) return '<span style="color:var(--text2)">-</span>';
  try {
    if (typeof window !== 'undefined' && window.HdsIconPicker && window.HdsIconPicker.svg) {
      var svg = window.HdsIconPicker.svg(icon, 18);
      if (svg) return '<span title="' + escAttr(icon) + '" style="display:inline-flex;vertical-align:-4px">' + svg + '</span>';
    }
  } catch (e) { /* ignore */ }
  return '<code style="font-size:11px">' + escHtml(icon) + '</code>';
}

function egKindLabel(kind) {
  const map = {
    mixed: '混编', lights: '灯光组', light: '单灯', socket: '插座', ac: '空调',
    curtain: '窗帘', media: '媒体', device: '设备',
  };
  return map[kind] || kind || '-';
}

// ── 系统监控区块 ──────────────────────────────────────────────
function groupMonitorSectionHtml() {
  return '<h4 class="section-head title-good">🧩 实体编组 '
    + '<span style="font-weight:400;font-size:11px;color:var(--text2)" id="groupStat">加载中...</span></h4>'
    + '<div class="section-content collapsed"><div id="groupMonitorTbl" '
    + 'style="padding:8px;color:var(--text2)">加载中...</div></div>';
}

async function loadMonitorGroups() {
  try {
    const json = await egFetchJSON(ENTITY_GROUPS_API + '?enabled=all&include_members=1');
    const stat = document.getElementById('groupStat');
    const tbl = document.getElementById('groupMonitorTbl');
    const card = document.getElementById('groupCard');
    if (!json.success) {
      if (stat) stat.textContent = '加载失败';
      if (card) card.querySelector('.num').textContent = '--';
      if (tbl) tbl.innerHTML = '<div class="hint" style="padding:6px 0">编组加载失败：' + escHtml(json.error || '') + '</div>';
      return;
    }
    const groups = Array.isArray(json.groups) ? json.groups : [];
    let memberTotal = 0;
    let enabledCount = 0;
    groups.forEach(function(g) {
      memberTotal += (g.members || []).length;
      if (g.enabled) enabledCount += 1;
    });
    if (stat) {
      stat.textContent = '共 ' + groups.length + ' 个（启用 ' + enabledCount + '） · 成员 '
        + memberTotal + ' · 版本 v' + (json.version || 0);
    }
    if (card) card.querySelector('.num').textContent = groups.length;
    syncSummarySub('groups');   // 标题行（启用数/成员数/版本）→ 卡片第三行
    setSubTabBadge('groups', groups.length);
    if (!tbl) return;
    if (!groups.length) {
      tbl.innerHTML = '<div class="hint" style="padding:6px 0">还没有编组，'
        + '<a href="javascript:void(0)" onclick="gotoEntityGroupManage()" style="color:var(--accent)">前往配置新建</a></div>';
      return;
    }
    let html = '<div style="display:flex;justify-content:space-between;align-items:center;'
      + 'gap:8px;flex-wrap:wrap;margin-bottom:8px">'
      + '<span class="hint">编组实体按域投影：light / cover / media_player / climate / switch · 目录传感器 sensor.ha_data_store_entity_groups</span>'
      + '<button class="btn-accent" style="font-size:12px;padding:4px 10px" '
      + 'onclick="gotoEntityGroupManage()">⚙ 前往配置</button></div>'
      + '<div class="table-wrap"><table><thead><tr>'
      + '<th style="width:56px">图标</th><th style="width:24%">编组</th><th style="width:9%">类型</th><th style="width:8%">成员</th>'
      + '<th style="width:9%">启用</th><th style="width:32%">成员（前 4 个）</th>'
      + '<th style="width:18%">更新</th></tr></thead><tbody>';
    groups.forEach(function(g) {
      const members = Array.isArray(g.members) ? g.members : [];
      const sample = members.slice(0, 4).map(function(m) {
        return escHtml(m.name ? (m.name + ' · ' + m.entity_id) : m.entity_id);
      }).join('<br>')
        + (members.length > 4 ? '<br><span class="hint">…还有 ' + (members.length - 4) + ' 个</span>' : '');
      html += '<tr>'
        + '<td>' + egIconHtml(g) + '</td>'
        + '<td><b>' + escHtml(g.name || '-') + '</b><br>'
        + '<span class="hint">' + escHtml(g.id || '') + '</span><br>'
        + '<span class="hint" style="opacity:.75">' + escHtml(egEntityIdOf(g.id, g.kind)) + '</span></td>'
        + '<td style="font-size:12px">' + escHtml(egKindLabel(g.kind)) + '</td>'
        + '<td>' + members.length + '</td>'
        + '<td><span class="badge ' + (g.enabled ? 'badge-online' : 'badge-offline') + '">'
        + (g.enabled ? '启用' : '停用') + '</span></td>'
        + '<td style="font-size:12px;color:var(--text2)">'
        + (sample || '<span class="hint">（无成员）</span>') + '</td>'
        + '<td style="font-size:12px;color:var(--text2)">' + escHtml(fmtTime(g.updated_at)) + '</td>'
        + '</tr>';
    });
    html += '</tbody></table></div>';
    tbl.innerHTML = html;
  } catch (e) { /* silent */ }
}

function gotoEntityGroupManage() {
  if (typeof switchTab === 'function') switchTab('manage');
  if (typeof switchSubTab === 'function') switchSubTab('groups');
}

// ==============================
//  📆 日积月累（系统监控区块）
//  数据源：GET /api/ha_data_store/daily_stats（含 today 今日摘要）
// ==============================
function dailyStatsMonitorSectionHtml() {
  return '<h4 class="section-head title-good">📆 日积月累 '
    + '<span style="font-weight:400;font-size:11px;color:var(--text2)" id="dailyStatsStat">加载中...</span></h4>'
    + '<div class="section-content collapsed"><div id="dailyStatsTbl" '
    + 'style="padding:8px;color:var(--text2)">加载中...</div></div>';
}

// 从监控页跳到「系统配置 → 📆 日积月累」子页
function gotoDailyStatsManage() {
  if (typeof switchTab === 'function') switchTab('manage');
  const btn = document.querySelector('.sub-tab-btn[onclick*="\'dailystats\'"]');
  if (btn) btn.click();
  else if (typeof switchSubTab === 'function') switchSubTab('dailystats');
}

async function loadMonitorDailyStats() {
  const stat = document.getElementById('dailyStatsStat');
  const tbl = document.getElementById('dailyStatsTbl');
  const card = document.getElementById('dailyStatsCard');
  try {
    const json = await HdsBoot.fetchJSON('/api/ha_data_store/daily_stats');
    if (!json.success) {
      if (stat) stat.textContent = '加载失败';
      if (card) card.querySelector('.num').textContent = '--';
      if (tbl) {
        tbl.innerHTML = '<div class="hint" style="padding:6px 0">加载失败：'
          + escHtml(json.error || '') + '</div>';
      }
      return;
    }
    const items = json.items || [];
    let enabledCount = 0, running = 0, dayCount = 0, dayDur = 0, dayUse = 0;
    items.forEach(function(it) {
      if (it.enabled) enabledCount += 1;
      if (it.open) running += 1;
      const t = it.today || {};
      dayCount += Number(t.count || 0);
      dayDur += Number(t.duration || 0);
      dayUse += Number(t.usage || 0);
    });
    if (stat) {
      stat.textContent = '共 ' + items.length + ' 条（启用 ' + enabledCount + '）'
        + ' · 今日次数 ' + dayCount
        + ' · 时长 ' + dsFmtDur(dayDur)
        + (dayUse > 0 ? ' · 用量 ' + (Math.round(dayUse * 1000) / 1000) : '')
        + (running ? ' · 运行中 ' + running : '');
    }
    if (card) card.querySelector('.num').textContent = items.length;
    setSubTabBadge('dailystats', items.length);
    syncSummarySub('dailystats');
    if (!tbl) return;
    if (!items.length) {
      tbl.innerHTML = '<div class="hint" style="padding:6px 0">还没有统计配置，'
        + '<a href="javascript:void(0)" onclick="gotoDailyStatsManage()" style="color:var(--accent)">前往配置新建</a>'
        + '（配置一个源实体即生成 <code>sensor.hds_ds_&lt;stat_id&gt;</code>）</div>';
      return;
    }
    let html = '<div style="display:flex;justify-content:space-between;align-items:center;'
      + 'gap:8px;flex-wrap:wrap;margin-bottom:8px">'
      + '<span class="hint">只在该实体「开启↔关闭」判定翻转时记录；会话明细落库表 <code>daily_stats_sessions</code>，'
      + 'daylist / monthlist / yearlist 在实体属性里</span>'
      + '<span style="display:flex;gap:6px">'
      + '<button class="btn-accent" style="font-size:12px;padding:4px 10px" '
      + 'onclick="loadMonitorDailyStats()">🔄 刷新</button>'
      + '<button class="btn-accent" style="font-size:12px;padding:4px 10px" '
      + 'onclick="gotoDailyStatsManage()">⚙ 前往配置</button>'
      + '</span></div>'
      + '<div class="table-wrap"><table><thead><tr>'
      + '<th style="width:22%">stat_id</th><th style="width:12%">名称</th>'
      + '<th style="width:20%">源实体</th><th style="width:8%">状态显示</th>'
      + '<th style="width:11%">使用量</th><th style="width:7%">今日次数</th>'
      + '<th style="width:7%">今日时长</th><th style="width:7%">今日用量</th>'
      + '<th style="width:6%">状态</th></tr></thead><tbody>';
    items.forEach(function(it) {
      const t = it.today || {};
      const usageSrc = (it.usage_mode === 'none') ? '-'
        : (it.usage_mode === 'power'
          ? (Number(it.usage_power_w) || 0) + ' W'
          : '<code>' + escHtml(it.usage_entity_id || '') + '</code>');
      const unit = it.usage_unit || (it.usage_mode === 'power' ? 'kWh' : '');
      const badge = !it.enabled
        ? '<span class="badge badge-offline">停用</span>'
        : (it.open ? '<span class="badge badge-online">开启中</span>'
                   : '<span class="badge badge-offline">已关闭</span>');
      html += '<tr>'
        + '<td><code>' + escHtml(it.stat_id || '') + '</code><br>'
        + '<span class="hint">' + escHtml(it.sensor_entity_id || '') + '</span></td>'
        + '<td>' + escHtml(it.name || '-') + '</td>'
        + '<td><code>' + escHtml(it.entity_id || '') + '</code></td>'
        + '<td style="font-size:12px">' + escHtml(dsMetricLabel(it.state_metric)) + '</td>'
        + '<td style="font-size:12px">' + usageSrc + '</td>'
        + '<td>' + (t.count || 0) + '</td>'
        + '<td>' + dsFmtDur(t.duration) + '</td>'
        + '<td>' + ((it.usage_mode === 'none') ? '-'
          : ((t.usage || 0) + ' ' + escHtml(unit))) + '</td>'
        + '<td>' + badge + '</td></tr>';
    });
    html += '</tbody></table></div>';
    tbl.innerHTML = html;
  } catch (e) { /* 单区块失败不影响整页监控 */ }
}

// ── 系统配置子选项卡 ──────────────────────────────────────────
async function loadEntityGroups() {
  const wrap = document.getElementById('egListWrap');
  if (wrap) wrap.innerHTML = '<div class="hint">加载中...</div>';
  const json = await egFetchJSON(ENTITY_GROUPS_API + '?enabled=all&include_members=1');
  if (!json.success) {
    if (wrap) wrap.innerHTML = '<div class="hint">加载失败：' + escHtml(json.error || '') + '</div>';
    return;
  }
  egGroups = Array.isArray(json.groups) ? json.groups : [];
  egVersion = json.version || 0;
  renderEntityGroupList();
  setSubTabBadge('groups', egGroups.length);
}

function renderEntityGroupList() {
  const wrap = document.getElementById('egListWrap');
  const hint = document.getElementById('egListHint');
  if (!wrap) return;
  if (hint) {
    hint.textContent = '共 ' + egGroups.length + ' 个 · 版本 v' + egVersion
      + '（保存后即时生效，无需重启 HA）';
  }
  if (!egGroups.length) {
    wrap.innerHTML = '<div class="empty">还没有编组，点「➕ 新建编组」创建</div>';
    return;
  }
  let html = '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
    + '<th style="width:56px">图标</th><th style="width:22%">名称 / 实体 ID</th><th style="width:9%">类型</th><th style="width:6%">成员</th>'
    + '<th style="width:8%">启用</th><th style="width:25%">成员（前 3 个）</th>'
    + '<th style="width:12%">更新时间</th><th style="width:18%">操作</th>'
    + '</tr></thead><tbody>';
  egGroups.forEach(function(g, idx) {
    const members = Array.isArray(g.members) ? g.members : [];
    const sample = members.slice(0, 3).map(function(m) {
      return escHtml(m.name ? (m.name + ' · ' + m.entity_id) : m.entity_id);
    }).join('<br>')
      + (members.length > 3 ? '<br><span class="hint">…还有 ' + (members.length - 3) + ' 个</span>' : '');
    const gid = escAttr(g.id);
    html += '<tr>'
      + '<td>' + egIconHtml(g) + '</td>'
      + '<td><b>' + escHtml(g.name || '-') + '</b><br>'
      + '<span class="hint">' + escHtml(g.id || '') + '</span><br>'
      + '<span class="hint" style="opacity:.75">' + escHtml(egEntityIdOf(g.id, g.kind)) + '</span></td>'
      + '<td style="font-size:12px">' + escHtml(egKindLabel(g.kind)) + '</td>'
      + '<td>' + members.length + '</td>'
      + '<td><span class="badge ' + (g.enabled ? 'badge-online' : 'badge-offline') + '">'
      + (g.enabled ? '启用' : '停用') + '</span></td>'
      + '<td style="font-size:12px;color:var(--text2)">'
      + (sample || '<span class="hint">（无成员）</span>') + '</td>'
      + '<td style="font-size:12px;color:var(--text2)">' + escHtml(fmtTime(g.updated_at)) + '</td>'
      + '<td><div style="display:flex;gap:4px;flex-wrap:wrap;align-items:center">'
      + '<button class="btn-accent" style="font-size:11px;padding:2px 8px" '
      + 'onclick="egEdit(\'' + gid + '\')">✏ 编辑</button>'
      + '<span style="display:inline-flex;gap:2px">'
      + '<button class="btn-accent" style="font-size:11px;padding:2px 6px" '
      + 'onclick="egMove(\'' + gid + '\',-1)"' + (idx === 0 ? ' disabled' : '') + '>↑</button>'
      + '<button class="btn-accent" style="font-size:11px;padding:2px 6px" '
      + 'onclick="egMove(\'' + gid + '\',1)"' + (idx === egGroups.length - 1 ? ' disabled' : '') + '>↓</button>'
      + '</span>'
      + '<button class="btn-del" style="font-size:11px;padding:2px 8px" '
      + 'onclick="egDelete(\'' + gid + '\')">🗑 删除</button>'
      + '</div></td></tr>';
  });
  html += '</tbody></table></div>';
  wrap.innerHTML = html;
}

function _egModalCleanup() {
  egEditingId = '';
  egOriginalMembers = [];
  const box = document.getElementById('egEditor');
  if (box) box.style.display = 'none';
  const b = document.getElementById('egCreateToggle');
  if (b) b.textContent = '➕ 新建编组';
}
function _openEgModal() {
  const box = document.getElementById('egEditor');
  if (!box) return;
  box.style.display = '';
  const titleEl = document.getElementById('egEditorTitle');
  const b = document.getElementById('egCreateToggle');
  if (b) b.textContent = '✕ 收起添加';
  HdsModal.open({ titleEl: titleEl, width: 880, nodes: [box], onClose: _egModalCleanup });
}
function egNew() {
  egEditingId = '';
  egOriginalMembers = [];
  const box = document.getElementById('egEditor');
  if (!box) return;
  document.getElementById('egEditorTitle').textContent = '新建编组';
  document.getElementById('egGroupId').value = '';
  document.getElementById('egName').value = '';
  document.getElementById('egKind').value = 'mixed';
  egPreviewEntityId();   // 必须在 kind 设好之后，才能显示正确的实体域（switch / climate）
  document.getElementById('egIcon').value = '';
  document.getElementById('egEnabled').checked = true;
  document.getElementById('egMembers').value = '';
  document.getElementById('egEditorHint').textContent = '';
  _openEgModal();
}

function egEdit(gid) {
  const g = egGroups.find(function(x) { return x.id === gid; });
  if (!g) {
    showToast('本地列表里没有 ' + gid + '，请先点「🔄 刷新」再编辑', false);
    return;
  }
  egEditingId = gid;
  egOriginalMembers = Array.isArray(g.members) ? g.members : [];
  const box = document.getElementById('egEditor');
  if (!box) return;
  document.getElementById('egEditorTitle').textContent = '编辑编组 · ' + (g.name || gid);
  document.getElementById('egGroupId').value = (g.id || '').replace(/^eg_/, '');
  document.getElementById('egName').value = g.name || '';
  document.getElementById('egKind').value = g.kind || 'mixed';
  egPreviewEntityId();   // 同上：kind 设好后再刷新 entity_id 预览
  document.getElementById('egIcon').value = g.icon || '';
  document.getElementById('egEnabled').checked = !!g.enabled;
  document.getElementById('egMembers').value = (g.members || []).map(function(m) {
    return m.name ? (m.entity_id + ', ' + m.name) : m.entity_id;
  }).join('\n');
  document.getElementById('egEditorHint').textContent = 'id=' + gid + ' · rev=' + (g.rev || 1);
  _openEgModal();
}

function egCloseEditor() {
  const box = document.getElementById('egEditor');
  if (box && HdsModal.hasNode(box)) { HdsModal.close(); return; }
  _egModalCleanup();
}

// 「entity_id」或「entity_id, 显示名」→ 成员数组（顺序即输入顺序）
function egParseMembers(text) {
  const out = [];
  const seen = {};
  String(text || '').split(/\r?\n/).forEach(function(line) {
    let s = line.trim();
    if (!s) return;
    let eid = s;
    let name = '';
    const idx = s.indexOf(',');
    if (idx >= 0) {
      eid = s.slice(0, idx).trim();
      name = s.slice(idx + 1).trim();
    }
    if (!eid || eid.indexOf('.') < 0) return;   // 无域名的行直接跳过
    if (seen[eid]) return;
    seen[eid] = 1;
    out.push(name ? { entity_id: eid, name: name } : { entity_id: eid });
  });
  return out;
}

async function egSave() {
  const hint = document.getElementById('egEditorHint');
  const name = (document.getElementById('egName').value || '').trim();
  if (!name) { showToast('请填写编组名称', false); return; }
  // 输入框只有后半段，eg_ 前缀由程序补上（前缀已固定显示在输入框左侧）
  const rawSlug = egSlugOfInput();
  if (rawSlug && !EG_SLUG_RE.test(rawSlug)) {
    showToast('编组 ID 格式不对：后半段需 2~32 位小写字母/数字/下划线，且不能以 _ 开头', false);
    return;
  }
  const rawId = rawSlug ? ('eg_' + rawSlug) : '';
  // 文本框只承载 entity_id / 显示名；编辑既有编组时把原有 extra、icon 带回去，
  // 否则 PUT 整组替换会把这些参数清空。
  const members = egParseMembers(document.getElementById('egMembers').value).map(function(m) {
    const old = egOriginalMembers.find(function(o) { return o.entity_id === m.entity_id; });
    if (!old) return m;
    const merged = { entity_id: m.entity_id };
    if (m.name) merged.name = m.name;
    if (old.icon) merged.icon = old.icon;
    if (old.extra && Object.keys(old.extra).length) merged.extra = old.extra;
    return merged;   // 不继承 sort：顺序以文本框为准，服务端按 index*10 重排
  });
  const body = {
    name: name,
    kind: document.getElementById('egKind').value,
    icon: (document.getElementById('egIcon').value || '').trim() || null,
    enabled: document.getElementById('egEnabled').checked,
    members: members,
  };
  if (rawId) body.id = rawId;   // 留空 → 后端自动生成；与当前 id 不同 → 后端改名（换实体 id）
  // 实际要「更新」的编组 id；空 = 新建。
  let targetId = egEditingId;
  // 新建时填了已存在的 id：后端只会回 409「编组已存在」，这里先问一句，
  // 允许直接转成更新（常见场景：想把已有编组改成别的类型/成员）。
  if (!targetId && rawId) {
    const taken = egGroups.find(function(g) { return g.id === rawId; });
    if (taken) {
      const ok = await HdsDialog.confirm('编组 ID「' + rawId + '」已存在（' + (taken.name || rawId) + '）。\n\n'
        + '确定 = 改为更新它（用当前表单覆盖名称/类型/成员）\n'
        + '取消 = 返回换一个 ID');
      if (!ok) { if (hint) hint.textContent = '请换一个编组 ID'; return; }
      targetId = rawId;
    }
  }
  if (hint) hint.textContent = '保存中...';
  const send = function(updateId) {
    const isUpdate = !!updateId;
    return egFetchJSON(
      isUpdate ? (ENTITY_GROUPS_API + '/' + encodeURIComponent(updateId)) : ENTITY_GROUPS_API,
      {
        method: isUpdate ? 'PUT' : 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
  };
  let json = await send(targetId);
  // 兜底：列表没刷新（本地 egGroups 过旧）时后端仍会回 409，同样允许一键改更新。
  if (!json.success && !targetId && rawId && json.error === 'conflict'
      && await HdsDialog.confirm('编组 ID「' + rawId + '」已存在。\n\n改为更新这个已有编组？')) {
    targetId = rawId;
    if (hint) hint.textContent = '保存中（改为更新）...';
    json = await send(targetId);
  }
  if (!json.success) {
    const msg = (json.error || '') + (json.detail ? ('：' + json.detail) : '');
    if (hint) hint.textContent = '保存失败：' + msg;
    showToast('保存失败：' + msg, false);
    if (json.traceback) {
      console.error('[entity_group] 服务端异常（' + (json.operation || '') + '）',
                    Array.isArray(json.traceback) ? json.traceback.join('\n') : json.traceback);
    }
    return;
  }
  const warns = Array.isArray(json.warnings) ? json.warnings : [];
  if (hint) hint.textContent = '已保存';
  showToast('已保存「' + name + '」' + (warns.length ? '（有 ' + warns.length + ' 条提示）' : ''), true);
  if (warns.length) console.warn('[entity_group] warnings:', warns);
  egCloseEditor();
  await loadEntityGroups();
  if (typeof loadMonitorGroups === 'function') loadMonitorGroups();
}

async function egDelete(gid) {
  const g = egGroups.find(function(x) { return x.id === gid; });
  const label = g ? (g.name || gid) : gid;
  if (!await HdsDialog.confirm('确定删除编组「' + label + '」？\n成员关系会一并删除，设备本身不受影响。')) return;
  const json = await egFetchJSON(ENTITY_GROUPS_API + '/' + encodeURIComponent(gid), { method: 'DELETE' });
  if (!json.success) {
    showToast('删除失败：' + (json.error || '') + (json.detail ? ('：' + json.detail) : ''), false);
    return;
  }
  showToast('已删除「' + label + '」（移除成员 ' + (json.removed_members || 0) + ' 个）', true);
  if (egEditingId === gid) egCloseEditor();
  await loadEntityGroups();
  if (typeof loadMonitorGroups === 'function') loadMonitorGroups();
}

// 上移/下移：本地换位后整表提交顺序（服务端 sort = index*10）
async function egMove(gid, dir) {
  const idx = egGroups.findIndex(function(x) { return x.id === gid; });
  const target = idx + dir;
  if (idx < 0 || target < 0 || target >= egGroups.length) return;
  const order = egGroups.map(function(x) { return x.id; });
  const tmp = order[idx];
  order[idx] = order[target];
  order[target] = tmp;
  const json = await egFetchJSON(ENTITY_GROUPS_API + '/order', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ order: order }),
  });
  if (!json.success) {
    showToast('排序失败：' + (json.error || ''), false);
    return;
  }
  await loadEntityGroups();
  if (typeof loadMonitorGroups === 'function') loadMonitorGroups();
}

// 从监控页「🤖 自动化」区块跳转到「系统配置 → 自动化」
function gotoAutoManage() {
  if (typeof switchTab === 'function') switchTab('manage');
  if (typeof switchSubTab === 'function') switchSubTab('automation');
  if (typeof switchAutoSubTab === 'function') switchAutoSubTab('list');
}

async function scanEmptyDevices() {
  var out = document.getElementById('emptyDeviceList');
  out.textContent = '扫描中...';
  try {
    var resp = await fetch('/api/ha_data_store/devices/cleanup');
    var json = await resp.json();
    if (!json.success) { out.textContent = ''; showToast('扫描失败: ' + (json.error || '未知错误'), false); return; }
    var arr = json.data || [];
    if (!arr.length) { out.textContent = '✓ 没有空设备，无需清理'; return; }
    var html = '<div class="hint" style="margin-bottom:6px">发现 <b style="color:var(--accent)">' + arr.length + '</b> 个空设备：</div>' +
      '<div class="table-wrap"><table><thead><tr><th>设备名</th><th>标识符</th><th>已禁用</th></tr></thead><tbody>';
    arr.forEach(function(d) {
      var idents = (d.identifiers || []).map(function(i) { return i.join(':') }).join(', ');
      html += '<tr><td>' + escHtml(d.name) + '</td>' +
        '<td style="font-size:12px;color:var(--text2)">' + escHtml(idents) + '</td>' +
        '<td>' + (d.disabled ? '是' : '否') + '</td></tr>';
    });
    html += '</tbody></table></div>';
    out.innerHTML = html;
  } catch(e) { out.textContent = ''; showToast('请求失败', false); }
}

async function cleanupEmptyDevices() {
  var out = document.getElementById('emptyDeviceResult');
  // 先扫描（GET）获取当前空设备列表用于确认
  try {
    var resp = await fetch('/api/ha_data_store/devices/cleanup');
    var json = await resp.json();
    if (!json.success || !json.data || !json.data.length) {
      showToast('没有空设备，无需清理', true);
      return;
    }
    if (!await HdsDialog.confirm('确认清理 ' + json.data.length + ' 个空设备？\n（仅清理本集成下无实体的设备）')) return;
    var r2 = await fetch('/api/ha_data_store/devices/cleanup', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirm: true }),
    });
    var j2 = await r2.json();
    if (j2.success) {
      showToast('✅ ' + (j2.message || ('已清理 ' + j2.count + ' 个')), true);
      scanEmptyDevices();
    } else {
      showToast('清理失败: ' + (j2.error || '未知错误'), false);
    }
  } catch(e) { showToast('请求失败', false); }
}

function buildEntityTable(ents) {
  let h = '<div class="table-wrap"><table><thead><tr>';
  h += '<th style="width:22%">实体ID</th><th style="width:20%">名称</th><th style="width:10%">房间</th><th style="width:12%">指标</th><th style="width:14%">状态</th><th style="width:22%">最后更新</th>';
  h += '</tr></thead><tbody>';
  ents.forEach(e => {
    let cls = 'badge-unavail', lbl = '不可用';
    if (e.status === 'online') { cls = 'badge-online'; lbl = e.state_label; }
    else if (e.status === 'offline') { cls = 'badge-offline'; lbl = e.state_label; }
    h += '<tr>';
    h += '<td>' + escHtml(e.entity_id) + '</td>';
    h += '<td>' + escHtml(e.name || 'N/A') + '</td>';
    h += '<td>' + escHtml(e.room || '-') + '</td>';
    h += '<td>' + (e.metric_type ? escHtml(e.metric_type) : (e.power_entity ? '电量' : (e.power_rating > 0 ? e.power_rating + 'W' : '-'))) + '</td>';
    h += '<td><span class="badge ' + cls + '">' + escHtml(lbl) + '</span></td>';
    h += '<td>' + escHtml(e.last_updated || '-') + '</td>';
    h += '</tr>';
  });
  h += '</tbody></table></div>';
  return h;
}

function attrCollectMethodLabel(mode, interval, time, weekdays, onStart) {
  if (mode === 'event') return '事件触发';
  if (mode === 'daily') {
    const t = String(time || '').trim();
    let s = '每日 ' + (t || '未设时间');
    const wdRaw = String(weekdays || '').trim();
    if (wdRaw) {
      const names = '一二三四五六日';
      const days = wdRaw.split(',').map(x => parseInt(x, 10)).filter(n => n >= 0 && n <= 6);
      const uniq = days.filter((v, i, a) => a.indexOf(v) === i).sort((a, b) => a - b);
      if (uniq.length === 5 && uniq.join(',') === '0,1,2,3,4') s += '（工作日）';
      else if (uniq.length === 2 && uniq.join(',') === '5,6') s += '（周末）';
      else if (uniq.length) s += '（周' + uniq.map(n => names[n]).join('') + '）';
    }
    if (Number(onStart || 0)) s += '·补采';
    return s;
  }
  return '每' + (interval || 30) + '分钟';
}

function buildAttrEntityTable(ents) {
  let h = '<div class="table-wrap"><table><thead><tr>';
  h += '<th style="width:15%">实体ID</th><th style="width:11%">名称</th><th style="width:5%">房间</th><th style="width:7%">类型</th><th style="width:6%">路径</th><th style="width:6%">唯一键</th><th style="width:8%">更新方式</th><th style="width:6%">对比</th><th style="width:15%">状态</th><th style="width:21%">最后更新</th>';
  h += '</tr></thead><tbody>';
  ents.forEach(e => {
    let cls = 'badge-unavail', lbl = '不可用';
    if (e.status === 'online') { cls = 'badge-online'; lbl = e.state_label; }
    else if (e.status === 'offline') { cls = 'badge-offline'; lbl = e.state_label; }
    let updMethod = attrCollectMethodLabel(e.collect_mode, e.collect_interval, e.collect_time, e.collect_weekdays, e.collect_on_start);
    h += '<tr>';
    h += '<td>' + escHtml(e.entity_id) + '</td>';
    h += '<td>' + escHtml(e.name || 'N/A') + '</td>';
    h += '<td>' + escHtml(e.room || '-') + '</td>';
    h += '<td>' + escHtml(e.attr_type || '-') + '</td>';
    h += '<td>' + escHtml(e.array_path || '-') + '</td>';
    h += '<td>' + escHtml(e.key_field || '-') + '</td>';
    h += '<td>' + updMethod + '</td>';
    h += '<td>' + (e.compare_limit || 30) + '</td>';
    h += '<td><span class="badge ' + cls + '">' + escHtml(lbl) + '</span></td>';
    h += '<td>' + escHtml(e.last_updated || '-') + '</td>';
    h += '</tr>';
  });
  h += '</tbody></table></div>';
  return h;
}

let dbStatsCache = null;

async function toggleDbStats() {
  const pop = document.getElementById('dbStatsPopover');
  const ov = document.getElementById('dbStatsOverlay');
  if (pop.style.display === 'block') {
    pop.style.display = 'none';
    ov.style.display = 'none';
    return;
  }
  pop.style.display = 'block';
  ov.style.display = 'block';
  if (!dbStatsCache) {
    document.getElementById('dbStatsContent').innerHTML = '<div class="loading">加载中...</div>';
    try {
      const r = await fetch('/api/ha_data_store/stats');
      const j = await r.json();
      if (j.success) dbStatsCache = j.data;
    } catch(e) {}
  }
  if (dbStatsCache) {
    const s = dbStatsCache;
    let h = '<div style="color:var(--text2);font-size:12px;margin-bottom:8px">DB大小: <b style="color:var(--green)">' + s.db_size + '</b> · 总行数: <b>' + s.total_rows + '</b></div>';
    h += '<div class="table-wrap" style="max-height:400px"><table><thead><tr><th style="width:50%">表名</th><th style="width:22%">行数</th><th style="width:28%">最后写入</th></tr></thead><tbody>';
    s.tables.forEach(t => {
      h += '<tr><td>' + escHtml(t.name) + '</td><td>' + t.rows + '</td><td>' + escHtml(t.last_datetime||'-') + '</td></tr>';
    });
    h += '</tbody></table></div>';
    document.getElementById('dbStatsContent').innerHTML = h;
  }
}

function togglePushTokenShow(idx) {
  if (!window._shownPushTokens) window._shownPushTokens = {};
  window._shownPushTokens[idx] = !window._shownPushTokens[idx];
  loadMonitor();
}

function toggleMonitorAuto() {
  monitorAutoOn = !monitorAutoOn;
  const btn = document.getElementById('btnMonitorAuto');
  if (monitorAutoOn) {
    btn.textContent = '自动刷新: 开';
    btn.style.background = 'var(--orange)';
    btn.style.borderColor = 'var(--orange)';
    // P3：监控页一轮要打约 10 个后端接口（每个都新建 SQLite 连接并做全量遍历），
    // 间隔由 15s 放宽到 30s，并在后台标签页暂停轮询。
    monitorAutoTimer = setInterval(() => {
      if (document.hidden) return;
      loadMonitor();
    }, 30000);
  } else {
    btn.textContent = '自动刷新: 关';
    btn.style.background = '';
    btn.style.borderColor = '';
    if (monitorAutoTimer) { clearInterval(monitorAutoTimer); monitorAutoTimer = null; }
  }
}

// ==============================
//  实体管理 (添加/删除)
// ==============================
const CONFIG_API = '/api/ha_data_store/config';
let manageLoaded = false;
let manageEntities = [];
// 设备类配置缓存（点「编辑」时回填表单用）
let DEVICE_ENTS_CACHE = [];
// 传感器类配置缓存（点「编辑」时回填表单用）
let ENV_ENTS_CACHE = [];
// 正在编辑的传感器实体（空 = 新增模式）
let ENV_EDITING = '';
// 正在编辑的设备实体（空 = 新增模式）
let DEVICE_EDITING = '';
const DEVICE_TYPES_API = '/api/ha_data_store/device/types';
const DEVICE_TYPES_BACKFILL_API = '/api/ha_data_store/device/types/backfill';
let DT_TYPES = [];
let DT_SELECTED_MAJOR = '';
let DT_EDITING = null; // {scope:'major'|'minor', code}

function showToast(msg, ok) {
  const t = document.createElement('div');
  t.className = 'toast ' + (ok ? 'toast-ok' : 'toast-err');
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), 3100);
}

async function loadEntities(cat) {
  const suffix = cat === 'device' ? 'Device' : (cat === 'env' ? 'Env' : '');
  const listDiv = document.getElementById('manageList' + suffix);
  if (!listDiv) return;
  listDiv.innerHTML = '<div class="loading">加载中...</div>';

  try {
    const resp = await fetch(CONFIG_API);
    const json = await resp.json();
    if (!json.success) {
      listDiv.innerHTML = '<div class="empty">加载失败: ' + escHtml(json.error) + '</div>';
      return;
    }
    manageLoaded = true;
    const allRows = json.data || [];
    // 角标与列表同步：新增/删除设备类、传感器类后立即更新两个子标签角标
    setSubTabBadge('device', allRows.filter(e => e.enabled !== 0 && e.category === 'device').length);
    setSubTabBadge('env', allRows.filter(e => e.enabled !== 0 && e.category === 'environment').length);
    // 只显示设置表（entity_configs）中启用中的配置；停用/已移除（enabled=0）的不列出
    let ents = allRows.filter(e => e.enabled !== 0);
    if (cat === 'device') ents = ents.filter(e => e.category === 'device');
    if (cat === 'env') ents = ents.filter(e => e.category === 'environment');
    // 设备类配置缓存：点「编辑」时用它回填表单
    if (cat === 'device') {
      DEVICE_ENTS_CACHE = ents.slice();
      await dtEnsureTypes();
    }
    if (cat === 'env') {
      ENV_ENTS_CACHE = ents.slice();
    }

    if (ents.length === 0) {
      listDiv.innerHTML = '<div class="empty">暂无已配置的监控实体，请使用下方表单添加</div>';
      return;
    }

    const catArg = cat || 'device';
    let html = '<div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">' +
      '<label style="display:flex;align-items:center;gap:5px;font-size:13px;cursor:pointer"><input type="checkbox" class="tab-all" onchange="toggleTabAll(this,\'list-' + catArg + '\')"> 全选</label>' +
      '<button class="btn-del" onclick="batchDelEntities(\'' + catArg + '\')">🗑 删除选中</button>' +
      '<span class="hint" id="batchCnt-list-' + catArg + '">共 ' + ents.length + ' 条</span></div>';
    html += '<div class="table-wrap"><table id="list-' + catArg + '"><thead><tr>';
    html += '<th style="width:30px"><input type="checkbox" onclick="toggleTabAll(this,\'list-' + catArg + '\')"></th>';
    // 设备类与传感器类的列不同：设备类没有「类别/启用/频率」（对设备恒定、无信息量），
    // 改成「用电量配置 + 可选配置」，与新的表单配置一一对应
    const HEAD_COLS = (catArg === 'device')
      ? ['实体ID', '名称', '房间', '类型', '用电量配置', '可选配置', '状态', '上次更新', '操作']
      : ['实体ID', '名称', '类别', '指标', '房间', '状态', '启用', '频率(分钟)', '上次更新', '操作'];
    HEAD_COLS.forEach(h => {
      html += '<th>' + h + '</th>';
    });
    html += '</tr></thead><tbody>';

    ents.forEach(e => {
      html += '<tr>';
      html += '<td><input type="checkbox" class="row-check" value="' + escAttr(e.entity_id) + '" onchange="updateBatchCnt(\'list-' + catArg + '\')"></td>';
      html += '<td style="max-width:260px;overflow:hidden;text-overflow:ellipsis" title="' + escAttr(e.entity_id) + '">' + escHtml(e.entity_id) + '</td>';
      html += '<td>' + escHtml(e.device_name || e.friendly_name || '-') + '</td>';
      if (catArg === 'device') {
        // 用电量配置（三选一）：固定功率 / 实时功率实体 / 累计用电量实体
        const rating = parseFloat(e.power_rating) || 0;
        let power = '-';
        if (rating > 0) power = rating + 'W（固定）';
        else if (e.power_live_entity) power = escHtml(e.power_live_entity) + '（实时）';
        else if (e.power_entity) power = escHtml(e.power_entity) + '（累计）';
        html += '<td>' + escHtml(e.room || '-') + '</td>';
        const _tm = dtTypeByValue(e.device_type), _ts = dtTypeByValue(e.device_subtype);
        let _typeTxt = '未分类';
        if (_tm || _ts || e.device_type || e.device_subtype) {
          _typeTxt = (_tm ? _tm.name : (e.device_type || ''))
            + (_ts ? ' / ' + _ts.name : (e.device_subtype ? ' / ' + e.device_subtype : ''));
        }
        const _iconSvg = (e.device_icon && typeof window !== 'undefined' && window.HdsIconPicker && window.HdsIconPicker.svg)
          ? window.HdsIconPicker.svg(e.device_icon, 16) : '';
        html += '<td style="white-space:nowrap;font-size:12px" title="' + escAttr(_typeTxt) + '">'
          + (_iconSvg ? '<span style="display:inline-flex;vertical-align:-3px;margin-right:4px">' + _iconSvg + '</span>' : '')
          + escHtml(_typeTxt) + '</td>';
        html += '<td style="font-size:12px;max-width:220px;overflow:hidden;text-overflow:ellipsis" title="' + escAttr(power) + '">' + power + '</td>';
        // 可选配置：状态判定 + 状态记录，用小徽章标出配了哪些
        const badges = [];
        const onVals = _fpParseJsonArr(e.on_values), offVals = _fpParseJsonArr(e.off_values);
        if (Number(e.state_change_mode) === 1) badges.push('<span class="fp-cfg-badge" title="任意状态变化即记一次开关">变化即开关</span>');
        else if (onVals.length || offVals.length) badges.push('<span class="fp-cfg-badge" title="自定义 on/off 状态值">自定义状态值</span>');
        if (e.state_attr_path) badges.push('<span class="fp-cfg-badge" title="记录此刻属性快照到 state_attr">属性快照</span>');
        if (Number(e.record_entity_state) === 1) badges.push('<span class="fp-cfg-badge" title="记录开机/关机时的实体值">实体值</span>');
        const srcInfo = (label, ent, delay) => (ent
          ? '<span class="fp-cfg-badge" title="' + label + '取自 ' + escAttr(ent) + (Number(delay) > 0 ? '（延迟 ' + Number(delay) + 's）' : '') + '">'
            + label + ':' + escHtml(ent) + (Number(delay) > 0 ? '(' + delay + 's)' : '') + '</span>' : '');
        badges.push(srcInfo('快照', e.state_attr_source_entity, e.state_attr_delay_sec));
        badges.push(srcInfo('开机', e.on_state_source_entity, e.on_state_delay_sec));
        badges.push(srcInfo('关机', e.off_state_source_entity, e.off_state_delay_sec));
        html += '<td style="white-space:nowrap;width:1px">' + (badges.length ? badges.join('') : '<span style="color:var(--text2)">—</span>') + '</td>';
        html += '<td>' + statusBadge(e.status, e.state_label) + '</td>';
        html += '<td style="font-size:12px;color:var(--text2)">' + fmtTime(e.last_data_time) + '</td>';
        html += '<td style="white-space:nowrap">'
          + '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="editDeviceEntity(\'' + escJsAttr(e.entity_id) + '\')">编辑</button> '
          + '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delEntity(\'' + escJsAttr(e.entity_id) + '\',\'' + escJsAttr(catArg) + '\')">删除</button>'
          + '</td>';
        html += '</tr>';
        return;
      }
      // 传感器/属性类：沿用原列
      const catLabel = e.category === 'device' ? '设备' : (e.category === 'attribute' ? '属性' : '环境');
      let metric = e.metric_type || '';
      if (!metric) {
        const r2 = parseFloat(e.power_rating) || 0;
        if (e.power_entity) metric = e.power_entity;
        if (r2 > 0) metric = metric ? (metric + ' · ' + r2 + 'W') : (r2 + 'W');
        if (!metric) metric = '-';
      }
      html += '<td>' + escHtml(catLabel) + '</td>';
      html += '<td>' + escHtml(metric) + '</td>';
      html += '<td>' + escHtml(e.room || '-') + '</td>';
      html += '<td>' + statusBadge(e.status, e.state_label) + '</td>';
      html += '<td style="color:' + (e.enabled ? 'var(--green)' : 'var(--accent)') + '">' + (e.enabled ? '是' : '否') + '</td>';
      if (e.collect_mode === 'daily') {
        html += '<td>' + escHtml(attrCollectMethodLabel('daily', e.collect_interval, e.collect_time, e.collect_weekdays, e.collect_on_start)) + '</td>';
      } else {
        html += '<td>' + (e.collect_interval || 30) + '分钟'
          + (Number(e.round_minute) === 1
            ? ' <span title="按整分钟采集（int）" style="font-size:10px;color:var(--accent)">整分钟</span>'
            : '')
          + (Number(e.decimal_places) >= 0
            ? ' <span title="小数位数" style="font-size:10px;color:var(--text2)">· ' + Number(e.decimal_places) + '位小数</span>'
            : '') + '</td>';
      }
      html += '<td style="font-size:12px;color:var(--text2)">' + fmtTime(e.last_data_time) + '</td>';
      html += '<td><button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="editEnvEntity(\'' + escJsAttr(e.entity_id) + '\')">编辑</button> ' +
        '<button class="btn-del" onclick="delEntity(\'' + escJsAttr(e.entity_id) + '\',\'' + escJsAttr(catArg) + '\')">删除</button></td>';
      html += '</tr>';
    });

    html += '</tbody></table></div>';
    listDiv.innerHTML = html;
  } catch(e) {
    listDiv.innerHTML = '<div class="empty">请求失败: ' + escHtml(String(e)) + '</div>';
  }
}



// 表内全选（作用于指定表格的所有行选框）
function toggleTabAll(cb, tableId) {
  const tbl = tableId ? document.getElementById(tableId) : null;
  const rows = tbl ? tbl.querySelectorAll('.row-check') : document.querySelectorAll('.row-check');
  rows.forEach(c => c.checked = cb.checked);
  updateBatchCnt(tableId);
}

function getSelectedEntities(tableId) {
  const out = [];
  const tbl = tableId ? document.getElementById(tableId) : null;
  const boxes = tbl ? tbl.querySelectorAll('.row-check') : document.querySelectorAll('.row-check');
  boxes.forEach(c => { if (c.checked && c.value) out.push(c.value); });
  return out;
}

function updateBatchCnt(tableId) {
  if (tableId) {
    const n = getSelectedEntities(tableId).length;
    const span = document.getElementById('batchCnt-' + tableId);
    if (span) span.textContent = '已选 ' + n + ' 条';
  }
}

async function batchDelEntities(cat) {
  const ids = getSelectedEntities('list-' + cat);
  if (!ids.length) { showToast('请先勾选要删除的实体', false); return; }
  if (!await HdsDialog.confirm('确定删除选中的 ' + ids.length + ' 个' + (cat === 'device' ? '设备' : '传感器') + '实体？')) return;
  let ok = 0, fail = 0;
  for (const eid of ids) {
    try {
      const resp = await fetch(CONFIG_API + '?entity_id=' + encodeURIComponent(eid), { method: 'DELETE' });
      const json = await resp.json();
      if (json.success) ok++; else fail++;
    } catch(e) { fail++; }
  }
  showToast('批量删除完成：成功 ' + ok + '，失败 ' + fail, fail === 0);
  loadEntities(cat);
}

async function delEntity(entityId, cat) {
  if (!await HdsDialog.confirm('确定删除实体 ' + entityId + ' ？')) return;
  try {
    const resp = await fetch(CONFIG_API + '?entity_id=' + encodeURIComponent(entityId), { method: 'DELETE' });
    const json = await resp.json();
    showToast(json.success ? '已删除' : ('失败: ' + json.error), json.success);
    if (json.success) loadEntities(cat);
  } catch(e) { showToast('请求失败', false); }
}

/** 解析可能是 JSON 数组字符串的字段（on_values / off_values） */
function _fpParseJsonArr(v) {
  if (Array.isArray(v)) return v;
  const s = String(v || '').trim();
  if (!s) return [];
  try {
    const a = JSON.parse(s);
    return Array.isArray(a) ? a : [];
  } catch (e) {
    return s.split(',').map(x => x.trim()).filter(Boolean);
  }
}

// ==============================
//  设备类型（大 / 小类型）字典 + 历史回填
// ==============================
const DT_DOMAIN_MAJOR = {
  light: 'light', switch: 'switch', climate: 'ac', cover: 'curtain',
  media_player: 'media', sensor: 'sensor', binary_sensor: 'sensor',
  camera: 'security', lock: 'security', alarm_control_panel: 'security', doorbell: 'security',
  water_heater: 'kitchen_bath', humidifier: 'kitchen_bath', vacuum: 'kitchen_bath', fan: 'kitchen_bath',
};

// 类型（内部 code）→ 推荐图标 / 候选图标；图标名必须在 db_viewer_icons.js 内置清单中
const DT_ICON_DEFAULTS = {
  light: 'mdi:lightbulb', switch: 'mdi:light-switch', socket: 'mdi:power-socket',
  ac: 'mdi:air-conditioner', curtain: 'mdi:curtains', media: 'mdi:television',
  kitchen_bath: 'mdi:fridge', appliance: 'mdi:fridge-outline', sensor: 'mdi:motion-sensor',
  energy_storage: 'mdi:solar-panel', security: 'mdi:cctv', network: 'mdi:router',
  health_device: 'mdi:heart-pulse', other: 'mdi:tag',
};
const DT_ICON_CANDIDATES = {
  light: ['mdi:lightbulb', 'mdi:ceiling-light', 'mdi:desk-lamp', 'mdi:floor-lamp', 'mdi:led-strip-variant', 'mdi:chandelier', 'mdi:wall-sconce', 'mdi:lamp', 'mdi:dome-light', 'mdi:bulkhead-light', 'mdi:spotlight', 'mdi:flashlight', 'mdi:led-on', 'mdi:floor-lamp-dual'],
  switch: ['mdi:light-switch', 'mdi:toggle-switch', 'mdi:toggle-switch-off', 'mdi:power', 'mdi:power-cycle', 'mdi:power-off', 'mdi:toggle-switch-variant', 'mdi:electric-switch', 'mdi:home-switch'],
  socket: ['mdi:power-socket', 'mdi:power-plug', 'mdi:power-socket-eu', 'mdi:power-plug-outline', 'mdi:power-socket-uk', 'mdi:power-socket-us', 'mdi:power-plug-battery', 'mdi:power-socket-ch', 'mdi:power-plug-off-outline'],
  ac: ['mdi:air-conditioner', 'mdi:thermostat', 'mdi:fan', 'mdi:snowflake', 'mdi:heat-wave', 'mdi:radiator', 'mdi:water-boiler', 'mdi:hvac', 'mdi:fan-speed-1', 'mdi:fan-speed-2', 'mdi:fan-speed-3', 'mdi:water-boiler-off', 'mdi:fire-alert', 'mdi:snowflake-check'],
  curtain: ['mdi:curtains', 'mdi:blinds', 'mdi:roller-shade', 'mdi:window-shutter', 'mdi:window-open', 'mdi:garage', 'mdi:gate', 'mdi:awning', 'mdi:garage-variant', 'mdi:blinds-horizontal-closed', 'mdi:window-shutter-cog'],
  media: ['mdi:television', 'mdi:speaker', 'mdi:projector', 'mdi:cast', 'mdi:music', 'mdi:video', 'mdi:radio', 'mdi:playlist-music', 'mdi:speaker-off', 'mdi:surround-sound', 'mdi:headset', 'mdi:radio-fm', 'mdi:volume-medium', 'mdi:atv'],
  kitchen_bath: ['mdi:fridge', 'mdi:washing-machine', 'mdi:dishwasher', 'mdi:microwave', 'mdi:stove', 'mdi:kettle', 'mdi:shower', 'mdi:water-boiler', 'mdi:robot-vacuum', 'mdi:thermometer', 'mdi:fridge-outline', 'mdi:toaster-oven', 'mdi:coffee-maker-outline', 'mdi:shower-head', 'mdi:sofa', 'mdi:bed-double'],
  kitchen_bath: ['mdi:fan', 'mdi:stove', 'mdi:water-boiler', 'mdi:water', 'mdi:shower', 'mdi:radiator', 'mdi:bathtub', 'mdi:solar-power', 'mdi:delete', 'mdi:fire', 'mdi:shower-head'],
  appliance: ['mdi:fridge-outline', 'mdi:fridge', 'mdi:washing-machine', 'mdi:dishwasher', 'mdi:microwave', 'mdi:stove', 'mdi:kettle', 'mdi:coffee-maker', 'mdi:robot-vacuum', 'mdi:air-purifier', 'mdi:vacuum', 'mdi:sofa', 'mdi:toaster-oven', 'mdi:fan', 'mdi:water-boiler', 'mdi:shower'],
  energy_storage: ['mdi:solar-panel', 'mdi:solar-power', 'mdi:solar-power-variant', 'mdi:battery', 'mdi:battery-charging', 'mdi:battery-charging-wireless', 'mdi:battery-heart', 'mdi:transmission-tower', 'mdi:ev-station', 'mdi:car-electric', 'mdi:flash', 'mdi:home-battery', 'mdi:lightning-bolt', 'mdi:current-ac'],
  health_device: ['mdi:heart-pulse', 'mdi:heart', 'mdi:heart-outline', 'mdi:stethoscope', 'mdi:scale-bathroom', 'mdi:thermometer', 'mdi:bed', 'mdi:gauge', 'mdi:water-percent', 'mdi:human', 'mdi:hand-heart', 'mdi:medical-bag', 'mdi:blood-bag', 'mdi:bed-double'],
  sensor: ['mdi:motion-sensor', 'mdi:thermometer', 'mdi:water', 'mdi:water-percent', 'mdi:smoke-detector', 'mdi:brightness-6', 'mdi:molecule-co-2', 'mdi:gauge', 'mdi:air-filter', 'mdi:eye-off', 'mdi:water-alert', 'mdi:gauge-low', 'mdi:motion-outline', 'mdi:smoke-detector-alert', 'mdi:brightness-3'],
  security: ['mdi:cctv', 'mdi:lock', 'mdi:shield-home', 'mdi:doorbell', 'mdi:alarm', 'mdi:fire', 'mdi:gate', 'mdi:account', 'mdi:shield-alert', 'mdi:lock-off', 'mdi:cctv-off', 'mdi:bell-alert', 'mdi:fingerprint-off', 'mdi:doorbell-video'],
  network: ['mdi:router', 'mdi:access-point', 'mdi:server', 'mdi:nas', 'mdi:lan', 'mdi:wifi', 'mdi:monitor', 'mdi:desktop-tower', 'mdi:router-wireless', 'mdi:access-point-network', 'mdi:server-off', 'mdi:ethernet-cable', 'mdi:cloud-alert', 'mdi:dns'],
  other: ['mdi:tag', 'mdi:devices', 'mdi:home', 'mdi:star', 'mdi:cog', 'mdi:tools', 'mdi:shape', 'mdi:palette', 'mdi:pencil', 'mdi:alert', 'mdi:check'],
};
const DT_SUBTYPE_ICONS = {
  ceiling_light: 'mdi:ceiling-light', desk_lamp: 'mdi:desk-lamp', floor_lamp: 'mdi:floor-lamp',
  light_strip: 'mdi:led-strip-variant', chandelier: 'mdi:chandelier', night_light: 'mdi:lightbulb-outline',
  mirror_light: 'mdi:mirror',
  wall_lamp: 'mdi:wall-sconce', led_light: 'mdi:led-strip-variant', ceiling_lamp: 'mdi:ceiling-light',
  wall_switch: 'mdi:light-switch', smart_switch: 'mdi:toggle-switch', button_switch: 'mdi:toggle-switch-off',
  wall_socket: 'mdi:power-socket', smart_plug: 'mdi:power-plug', power_strip: 'mdi:power-plug-outline',
  wall_ac: 'mdi:air-conditioner', cabinet_ac: 'mdi:air-conditioner', central_ac: 'mdi:hvac', fresh_air: 'mdi:air-filter',
  electric_curtain: 'mdi:curtains', blind: 'mdi:blinds', roller_shade: 'mdi:roller-shade',
  garage_door: 'mdi:garage', window: 'mdi:window-closed',
  tv: 'mdi:television', speaker: 'mdi:speaker', projector: 'mdi:projector', receiver: 'mdi:speaker-multiple',
  set_top_box: 'mdi:cast', game_console: 'mdi:gamepad',
  fridge: 'mdi:fridge', washer: 'mdi:washing-machine', dishwasher: 'mdi:dishwasher',
  microwave: 'mdi:microwave', range_hood: 'mdi:fan', water_heater: 'mdi:water-boiler',
  purifier: 'mdi:water', bath_heater: 'mdi:shower', exhaust_fan: 'mdi:fan',
  temp_humidity: 'mdi:thermometer', motion: 'mdi:motion-sensor', door_window: 'mdi:window-closed',
  smoke: 'mdi:smoke-detector', water_leak: 'mdi:water', illuminance: 'mdi:brightness-6',
  co2: 'mdi:molecule-co-2', pm25: 'mdi:air-filter', gas: 'mdi:fire',
  temperature: 'mdi:thermometer', humidity: 'mdi:water-percent',
  power: 'mdi:flash', energy: 'mdi:meter-electric', voltage: 'mdi:flash-outline',
  current: 'mdi:current-ac', frequency: 'mdi:sine-wave', pressure: 'mdi:gauge',
  weight: 'mdi:gauge-low', distance: 'mdi:ruler', water_level: 'mdi:water',
  air_quality: 'mdi:air-filter', noise: 'mdi:microphone', uv: 'mdi:brightness-6',
  wind_speed: 'mdi:weather-windy', rainfall: 'mdi:water',
  camera: 'mdi:cctv', door_lock: 'mdi:lock', alarm_device: 'mdi:alarm', doorbell: 'mdi:doorbell',
  router: 'mdi:router', access_point: 'mdi:access-point', net_switch: 'mdi:lan',
  modem: 'mdi:server-network', nas_device: 'mdi:nas', server_device: 'mdi:server',
  other_misc: 'mdi:tag',
  spotlight_lamp: 'mdi:spotlight', entry_door: 'mdi:door', appletv: 'mdi:apple',
  electric_fridge: 'mdi:fridge-outline', freezer: 'mdi:fridge',
  front_load_washer: 'mdi:washing-machine', top_load_washer: 'mdi:washing-machine',
  washer_dryer: 'mdi:washing-machine', dryer_appliance: 'mdi:washing-machine-alert',
  sterilizer_cabinet: 'mdi:microwave', integrated_stove: 'mdi:stove', gas_stove: 'mdi:stove',
  induction_cooker: 'mdi:stove', rice_cooker: 'mdi:rice', pressure_cooker: 'mdi:pot-steam',
  stew_cooker: 'mdi:pot-steam', oven_appliance: 'mdi:stove', steam_oven: 'mdi:stove',
  countertop_dishwasher: 'mdi:dishwasher', hood_appliance: 'mdi:fan',
  electric_water_heater: 'mdi:water-boiler', gas_water_heater: 'mdi:water-boiler',
  heat_pump_water_heater: 'mdi:water-boiler', solar_water_heater: 'mdi:solar-power',
  water_dispenser: 'mdi:water', home_water_purifier: 'mdi:water',
  air_purifier: 'mdi:air-purifier', electric_fan: 'mdi:fan', circulation_fan: 'mdi:fan',
  humidifier_appliance: 'mdi:air-humidifier', dehumidifier: 'mdi:water-percent',
  space_heater: 'mdi:radiator', bath_heater_appliance: 'mdi:shower',
  vacuum_cleaner: 'mdi:vacuum', robot_vacuum_cleaner: 'mdi:robot-vacuum',
  floor_washer: 'mdi:vacuum', electric_iron: 'mdi:iron', garment_steamer: 'mdi:iron',
  hairdryer: 'mdi:hair-dryer', electric_toothbrush: 'mdi:human', fascia_gun: 'mdi:human',
  massage_chair: 'mdi:sofa', foot_bath: 'mdi:bathtub', electric_blanket: 'mdi:bed-double',
  electric_kettle: 'mdi:kettle', coffee_machine: 'mdi:coffee-maker',
  soy_milk_maker: 'mdi:blender', high_speed_blender: 'mdi:blender', juicer: 'mdi:blender',
  air_fryer: 'mdi:stove', multi_cooker: 'mdi:pot-steam', toaster_appliance: 'mdi:toaster',
  mite_remover: 'mdi:robot-vacuum', window_cleaning_robot: 'mdi:robot-vacuum',
  smart_toilet: 'mdi:bathtub', smart_toilet_seat: 'mdi:bathtub',
  towel_warmer: 'mdi:radiator', shoe_washer: 'mdi:washing-machine', fan_heater: 'mdi:fan',

  downlight: 'mdi:ceiling-light', track_lamp: 'mdi:track-light', ambient_lamp: 'mdi:led-strip-variant',
  cabinet_lamp: 'mdi:led-strip', outdoor_lamp: 'mdi:outdoor-lamp', garden_lamp: 'mdi:lamp-outline',
  smart_bulb: 'mdi:lightbulb',
  dimmer_switch: 'mdi:light-switch', wireless_switch: 'mdi:toggle-switch-outline',
  scene_panel: 'mdi:light-switch', smart_breaker: 'mdi:electric-switch',
  usb_socket: 'mdi:usb-port', meter_socket: 'mdi:meter-electric', travel_adapter: 'mdi:power-plug',
  portable_ac: 'mdi:air-conditioner', duct_ac: 'mdi:hvac',
  sheer_curtain: 'mdi:curtains', awning_shade: 'mdi:awning', skylight: 'mdi:window-open',
  soundbar: 'mdi:speaker', smart_speaker: 'mdi:speaker-wireless',
  projection_screen: 'mdi:projector-screen', media_player_device: 'mdi:play',
  garbage_disposal: 'mdi:delete', air_cooler: 'mdi:air-conditioner',
  presence_sensor: 'mdi:account', formaldehyde: 'mdi:molecule-co-2',
  carbon_monoxide: 'mdi:molecule-co', voc: 'mdi:air-filter', pm10: 'mdi:air-filter',
  soil_moisture: 'mdi:water',
  solar_panel_array: 'mdi:solar-panel', solar_inverter: 'mdi:solar-power',
  storage_battery: 'mdi:battery', ev_charger: 'mdi:ev-station', electric_vehicle: 'mdi:car-electric',
  emergency_button: 'mdi:alarm', video_doorbell: 'mdi:doorbell-video', door_viewer: 'mdi:doorbell',
  gateway: 'mdi:router-wireless', nvr_recorder: 'mdi:cctv',
  weight_scale: 'mdi:scale-bathroom', blood_pressure_monitor: 'mdi:heart-pulse',
  thermometer_device: 'mdi:thermometer', oximeter: 'mdi:heart-pulse',
  heart_rate_monitor: 'mdi:heart', sleep_monitor: 'mdi:bed',
  glucose_meter: 'mdi:water', body_fat_scale: 'mdi:gauge',
};
let DT_ICON_AUTO = '';
let DT_ICON_RECOMMENDED = '';

function dtTypeByCode(code) {
  const c = String(code || '').trim().toLowerCase();
  return DT_TYPES.find(t => String(t.code || '') === c) || null;
}
function dtTypeByValue(value) {
  const v = String(value || '').trim();
  if (!v) return null;
  return DT_TYPES.find(t => String(t.name || '') === v)
    || DT_TYPES.find(t => String(t.code || '') === v.toLowerCase()) || null;
}
function dtMajors() {
  return DT_TYPES.filter(t => String(t.parent_code || '') === '');
}
function dtSubtypesOf(majorValue) {
  const m = dtTypeByValue(majorValue);
  if (!m || String(m.parent_code || '')) return [];
  return DT_TYPES.filter(t => String(t.parent_code || '') === String(m.code || ''));
}
async function dtEnsureTypes(force) {
  if (!force && DT_TYPES.length) { dtFillFormTypeSelects(); return DT_TYPES; }
  try {
    const resp = await fetch(DEVICE_TYPES_API);
    const j = await resp.json();
    if (j && j.success && Array.isArray(j.types)) DT_TYPES = j.types;
  } catch (e) { /* 字典不可用时表单退化为未分类 */ }
  dtFillFormTypeSelects();
  return DT_TYPES;
}
function dtFillMajorSelect(selected) {
  const sel = document.getElementById('devType');
  if (!sel) return;
  const curRaw = selected !== undefined ? String(selected || '').trim() : sel.value;
  const curRow = dtTypeByValue(curRaw);
  const curName = (curRow && !curRow.parent_code) ? curRow.name : '';
  const majors = dtMajors().filter(t => Number(t.enabled || 0) !== 0 || t.name === curName);
  let h = '<option value="">（未分类）</option>';
  majors.forEach(t => { h += '<option value="' + escAttr(t.name) + '">' + escHtml(t.name) + '</option>'; });
  sel.innerHTML = h;
  sel.value = majors.some(t => t.name === curName) ? curName : '';
}
function dtFillSubtypeSelect(majorValue, selected) {
  const sel = document.getElementById('devSubtype');
  if (!sel) return;
  const mRow = dtTypeByValue(majorValue);
  const major = (mRow && !mRow.parent_code) ? mRow : null;
  const curRaw = selected !== undefined ? String(selected || '').trim() : sel.value;
  const curRow = dtTypeByValue(curRaw);
  const curName = (curRow && major && curRow.parent_code === major.code) ? curRow.name : '';
  const subs = major
    ? dtSubtypesOf(major.name).filter(t => Number(t.enabled || 0) !== 0 || t.name === curName)
    : [];
  let h = '<option value="">（未分类）</option>';
  subs.forEach(t => { h += '<option value="' + escAttr(t.name) + '">' + escHtml(t.name) + '</option>'; });
  sel.innerHTML = h;
  sel.value = subs.some(t => t.name === curName) ? curName : '';
  sel.disabled = !major || !subs.length;
}
function dtFillFormTypeSelects() {
  const mSel = document.getElementById('devType');
  const sSel = document.getElementById('devSubtype');
  if (!mSel || !sSel) return;
  const m = mSel.value || '';
  const s = sSel.value || '';
  dtFillMajorSelect(m);
  dtFillSubtypeSelect(mSel.value || '', s);
  dtSyncIconForType(false);
}
function dtApplyFormTypes(major, sub) {
  const mSel = document.getElementById('devType');
  if (!mSel) return;
  const mRow = dtTypeByValue(major);
  const majorName = (mRow && !mRow.parent_code) ? mRow.name : '';
  dtFillMajorSelect(majorName);
  const sRow = dtTypeByValue(sub);
  const mNow = dtTypeByValue(mSel.value || '');
  const subName = (sRow && mNow && sRow.parent_code === mNow.code) ? sRow.name : '';
  dtFillSubtypeSelect(mSel.value || '', subName);
  dtSyncIconForType(true);
}
function onDevTypeChange() {
  const mSel = document.getElementById('devType');
  dtFillSubtypeSelect(mSel ? mSel.value : '', '');
  dtSyncIconForType(true);
}
function onDevSubtypeChange() {
  dtSyncIconForType(true);
}
function dtIconContext() {
  const mSel = document.getElementById('devType');
  const sSel = document.getElementById('devSubtype');
  const mRow = mSel ? dtTypeByValue(mSel.value) : null;
  const majorOk = (mRow && !mRow.parent_code) ? mRow : null;
  const majorCode = majorOk ? String(majorOk.code || '') : '';
  const sRow = sSel ? dtTypeByValue(sSel.value) : null;
  const subOk = (sRow && sRow.parent_code && sRow.parent_code === majorCode) ? sRow : null;
  const subCode = subOk ? String(subOk.code || '') : '';
  const subIcon = subCode ? (DT_SUBTYPE_ICONS[subCode] || '') : '';
  const majorDefault = majorCode ? (DT_ICON_DEFAULTS[majorCode] || '') : '';
  const majorCands = (majorCode && DT_ICON_CANDIDATES[majorCode]) ? DT_ICON_CANDIDATES[majorCode] : (DT_ICON_CANDIDATES.other || []);
  const candidates = [];
  [subIcon, majorDefault].concat(majorCands, DT_ICON_CANDIDATES.other || []).forEach(function (ic) {
    if (ic && candidates.indexOf(ic) < 0) candidates.push(ic);
  });
  return {
    majorCode: majorCode, subCode: subCode, majorDefault: majorDefault, subIcon: subIcon,
    recommended: subIcon || majorDefault || '', candidates: candidates.slice(0, 14),
  };
}
function dtRenderIconCandidates() {
  const box = document.getElementById('devIconCandidates');
  if (!box) return;
  const input = document.getElementById('devDeviceIcon');
  const ctx = dtIconContext();
  DT_ICON_RECOMMENDED = ctx.recommended || '';
  const cur = input ? String(input.value || '').trim().toLowerCase() : '';
  const svgFn = (typeof window !== 'undefined' && window.HdsIconPicker && window.HdsIconPicker.svg)
    ? window.HdsIconPicker.svg : null;
  let h = '';
  ctx.candidates.forEach(function (ic) {
    const svg = svgFn ? svgFn(ic, 20) : '';
    h += '<button type="button" class="dt-icon-cand' + (cur === ic ? ' on' : '') + '"'
      + ' data-icon="' + escAttr(ic) + '" title="' + escAttr(ic) + '"'
      + ' onclick="dtPickIcon(this.getAttribute(\'data-icon\'))">'
      + (svg || '<span style="font-size:10px">' + escHtml(ic.replace(/^mdi:/, '')) + '</span>')
      + '</button>';
  });
  box.innerHTML = h;
}
function dtSyncIconForType(autoFill) {
  const input = document.getElementById('devDeviceIcon');
  const ctx = dtIconContext();
  DT_ICON_RECOMMENDED = ctx.recommended || '';
  if (autoFill && input) {
    const cur = String(input.value || '').trim().toLowerCase();
    if (!cur || cur === String(DT_ICON_AUTO || '').toLowerCase()) {
      const next = ctx.recommended || '';
      if (next) {
        input.value = next;
        DT_ICON_AUTO = next;
        if (typeof window !== 'undefined' && window.HdsIconPicker && window.HdsIconPicker.syncPreview) {
          window.HdsIconPicker.syncPreview(input);
        }
      }
    }
  }
  dtRenderIconCandidates();
}
function dtPickIcon(icon) {
  const input = document.getElementById('devDeviceIcon');
  if (!input || !icon) return;
  input.value = String(icon);
  DT_ICON_AUTO = '';
  if (typeof window !== 'undefined' && window.HdsIconPicker && window.HdsIconPicker.syncPreview) {
    window.HdsIconPicker.syncPreview(input);
  }
  dtRenderIconCandidates();
}
function onDevIconInput() {
  DT_ICON_AUTO = '';
  dtRenderIconCandidates();
}
function dtResetFormTypeAndIcon() {
  const input = document.getElementById('devDeviceIcon');
  if (input) {
    input.value = '';
    if (typeof window !== 'undefined' && window.HdsIconPicker && window.HdsIconPicker.syncPreview) {
      window.HdsIconPicker.syncPreview(input);
    }
  }
  DT_ICON_AUTO = '';
  const mSel = document.getElementById('devType');
  if (mSel) dtFillMajorSelect('');
  dtFillSubtypeSelect('', '');
  dtSyncIconForType(false);
}
async function openDeviceCreateForm() {
  if (!DEVICE_EDITING) await dtEnsureTypes();
  toggleCreateSection('devCreateSection', 'devCreateToggle',
    '➕ 添加设备类实体', '✕ 收起添加', 'devEntity');
  dtRenderIconCandidates();
}

function _dtSelectedMajor() {
  const sel = document.getElementById('dtParentSel');
  return String(DT_SELECTED_MAJOR || (sel && sel.value) || '').trim();
}
function openDeviceTypeModal() {
  const sec = document.getElementById('devTypeSection');
  if (!sec) return;
  if (typeof HdsModal !== 'undefined' && HdsModal.hasNode(sec)) { HdsModal.close(); return; }
  dtCancelEdit();
  HdsModal.open({
    nodes: [sec], width: 920, focusId: 'dtCode',
    titleEl: sec.querySelector('.eg-editor-title'),
  });
  switchDevTypeTab('dict');
  const resEl = document.getElementById('dtBackfillResult');
  if (resEl) resEl.textContent = '';
  dtLoadModalTypes();
}
async function dtLoadModalTypes() {
  const majorList = document.getElementById('dtMajorList');
  if (majorList) majorList.innerHTML = '<div class="dt-empty">加载中…</div>';
  await dtEnsureTypes(true);
  if (!DT_SELECTED_MAJOR) {
    const first = dtMajors()[0];
    DT_SELECTED_MAJOR = first ? String(first.code || '') : '';
  }
  dtRenderModal();
}
function switchDevTypeTab(tab) {
  const isBf = tab === 'backfill';
  const dictBox = document.getElementById('devTypeDictBox');
  const bfBox = document.getElementById('devTypeBackfillBox');
  if (dictBox) dictBox.style.display = isBf ? 'none' : '';
  if (bfBox) bfBox.style.display = isBf ? '' : 'none';
  const t1 = document.getElementById('devTypeTabDict');
  const t2 = document.getElementById('devTypeTabBackfill');
  if (t1) t1.classList.toggle('active', !isBf);
  if (t2) t2.classList.toggle('active', isBf);
}
function dtRenderModal() {
  const majors = dtMajors();
  if (!DT_SELECTED_MAJOR || !majors.some(t => String(t.code) === DT_SELECTED_MAJOR)) {
    DT_SELECTED_MAJOR = majors[0] ? String(majors[0].code || '') : '';
  }
  dtRenderMajorList();
  const psel = document.getElementById('dtParentSel');
  if (psel) {
    psel.innerHTML = majors.map(t =>
      '<option value="' + escAttr(t.code) + '">' + escHtml(t.name) + '（' + escHtml(t.code) + '）</option>'
    ).join('');
    psel.value = DT_SELECTED_MAJOR || '';
  }
  dtRenderMinorList();
}
function _dtBadges(t) {
  const out = [];
  if (Number(t.builtin || 0) === 1) out.push('<span class="dt-badge builtin">内置</span>');
  if (Number(t.enabled || 0) === 0) out.push('<span class="dt-badge off">已停用</span>');
  const cfg = Number(t.config_count || 0), hist = Number(t.history_count || 0);
  if (cfg || hist) out.push('<span class="dt-badge" title="设备配置 / 历史记录引用数">用 ' + cfg + ' / 史 ' + hist + '</span>');
  return out.join('');
}
function _dtRowHtml(t, scope) {
  const code = String(t.code || '');
  const isBuiltin = Number(t.builtin || 0) === 1;
  const enabled = Number(t.enabled || 0) !== 0;
  const isMajor = scope === 'major';
  const active = isMajor && code === String(DT_SELECTED_MAJOR || '');
  return '<div class="dt-row' + (isMajor ? ' clickable' : '') + (active ? ' active' : '') + '"'
    + (isMajor ? ' onclick="dtSelectMajor(\'' + escJsAttr(code) + '\')" title="点击查看该大类型下的小类型"' : '')
    + '><div class="dt-row-main"><span class="dt-row-name">' + escHtml(t.name || code) + '</span>'
    + _dtBadges(t) + '</div>'
    + '<div class="dt-row-actions">'
    + '<button class="btn-accent" onclick="event.stopPropagation();dtStartEdit(\'' + escJsAttr(scope) + '\',\'' + escJsAttr(code) + '\')">编辑</button>'
    + '<button class="btn-accent" onclick="event.stopPropagation();dtToggleEnabled(\'' + escJsAttr(code) + '\',' + (enabled ? 'false' : 'true') + ')">' + (enabled ? '停用' : '启用') + '</button>'
    + (isBuiltin ? '' : '<button class="btn-del" onclick="event.stopPropagation();dtDeleteType(\'' + escJsAttr(code) + '\')">删除</button>')
    + '</div></div>';
}
function dtRenderMajorList() {
  const box = document.getElementById('dtMajorList');
  if (!box) return;
  const majors = dtMajors();
  box.innerHTML = majors.length ? majors.map(t => _dtRowHtml(t, 'major')).join('')
    : '<div class="dt-empty">暂无大类型</div>';
}
function dtRenderMinorList() {
  const box = document.getElementById('dtMinorList');
  if (!box) return;
  const list = dtSubtypesOf(DT_SELECTED_MAJOR);
  box.innerHTML = list.length ? list.map(t => _dtRowHtml(t, 'minor')).join('')
    : '<div class="dt-empty">该大类型下暂无小类型</div>';
}
function dtSelectMajor(code) {
  const next = String(code || '');
  if (!next) return;
  DT_SELECTED_MAJOR = next;
  dtCancelEdit();
  const psel = document.getElementById('dtParentSel');
  if (psel && psel.value !== next) psel.value = next;
  dtRenderMajorList();
  dtRenderMinorList();
}
function dtCancelEdit() {
  DT_EDITING = null;
  ['dtCode', 'dtName', 'dtSubCode', 'dtSubName'].forEach(function (id) {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
  const s1 = document.getElementById('dtSort'); if (s1) s1.value = '100';
  const s2 = document.getElementById('dtSubSort'); if (s2) s2.value = '100';
  const c1 = document.getElementById('dtCode'); if (c1) c1.disabled = false;
  const c2 = document.getElementById('dtSubCode'); if (c2) c2.disabled = false;
  const b1 = document.getElementById('dtSaveBtn'); if (b1) b1.textContent = '＋ 新增';
  const b2 = document.getElementById('dtSubSaveBtn'); if (b2) b2.textContent = '＋ 新增';
  const x1 = document.getElementById('dtCancelBtn'); if (x1) x1.style.display = 'none';
  const x2 = document.getElementById('dtSubCancelBtn'); if (x2) x2.style.display = 'none';
}
function dtStartEdit(scope, code) {
  const t = dtTypeByCode(code);
  if (!t) return;
  dtCancelEdit();
  DT_EDITING = { scope: scope, code: code };
  const isMajor = scope === 'major';
  const nameEl = document.getElementById(isMajor ? 'dtName' : 'dtSubName');
  const sortEl = document.getElementById(isMajor ? 'dtSort' : 'dtSubSort');
  const codeEl = document.getElementById(isMajor ? 'dtCode' : 'dtSubCode');
  if (nameEl) nameEl.value = t.name || '';
  if (sortEl) sortEl.value = (t.sort_order !== undefined && t.sort_order !== null) ? t.sort_order : 100;
  if (codeEl) { codeEl.value = code; codeEl.disabled = true; }
  const saveBtn = document.getElementById(isMajor ? 'dtSaveBtn' : 'dtSubSaveBtn');
  if (saveBtn) saveBtn.textContent = '💾 保存修改';
  const cancelBtn = document.getElementById(isMajor ? 'dtCancelBtn' : 'dtSubCancelBtn');
  if (cancelBtn) cancelBtn.style.display = '';
  DT_SELECTED_MAJOR = isMajor ? code : String(t.parent_code || DT_SELECTED_MAJOR || '');
  const psel = document.getElementById('dtParentSel');
  if (psel) psel.value = DT_SELECTED_MAJOR;
  dtRenderMajorList();
  dtRenderMinorList();
}
async function dtPostAction(payload, okMsg) {
  try {
    const resp = await fetch(DEVICE_TYPES_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const j = await resp.json();
    if (!j || !j.success) {
      const msg = (j && j.error) || ('操作失败（' + resp.status + '）');
      showToast(msg, false);
      await HdsDialog.alert('操作失败：' + msg);
      return null;
    }
    if (Array.isArray(j.types)) DT_TYPES = j.types;
    if (okMsg) showToast(okMsg, true);
    return j;
  } catch (e) {
    showToast('请求失败：' + e, false);
    return null;
  }
}
async function dtSaveMajor() {
  const name = ((document.getElementById('dtName') || {}).value || '').trim();
  const editing = (DT_EDITING && DT_EDITING.scope === 'major') ? DT_EDITING.code : '';
  if (!name) { showToast('请填写名称', false); return; }
  // 编码不在界面显示（后端自动生成内部标识）；排序值也不显示（新建默认 100，编辑保留原值）
  const payload = editing
    ? { action: 'update', code: editing, name: name }
    : { action: 'create', parent_code: '', name: name };
  const j = await dtPostAction(payload, editing ? '已保存大类型' : '已新增大类型');
  if (!j) return;
  if (!editing && j.data && j.data.code) DT_SELECTED_MAJOR = String(j.data.code);
  dtCancelEdit();
  dtRenderModal();
  dtFillFormTypeSelects();
}
async function dtSaveMinor() {
  const parent = _dtSelectedMajor();
  const name = ((document.getElementById('dtSubName') || {}).value || '').trim();
  const editing = (DT_EDITING && DT_EDITING.scope === 'minor') ? DT_EDITING.code : '';
  if (!editing && !parent) { showToast('请先选择所属大类型', false); return; }
  if (!name) { showToast('请填写名称', false); return; }
  // 编码不在界面显示（后端自动生成内部标识）；排序值也不显示（新建默认 100，编辑保留原值）
  const payload = editing
    ? { action: 'update', code: editing, name: name }
    : { action: 'create', parent_code: parent, name: name };
  const j = await dtPostAction(payload, editing ? '已保存小类型' : '已新增小类型');
  if (!j) return;
  dtCancelEdit();
  dtRenderModal();
  dtFillFormTypeSelects();
}
async function dtToggleEnabled(code, enabled) {
  const j = await dtPostAction({ action: 'update', code: code, enabled: !!enabled }, enabled ? '已启用' : '已停用');
  if (!j) return;
  dtRenderModal();
  dtFillFormTypeSelects();
}
async function dtDeleteType(code) {
  if (!await HdsDialog.confirm('确定删除自定义类型 ' + code + ' ？（内置类型不可删；被设备或历史引用时会被后端拒绝）')) return;
  const j = await dtPostAction({ action: 'delete', code: code }, '已删除类型');
  if (!j) return;
  if (DT_EDITING && DT_EDITING.code === code) dtCancelEdit();
  dtRenderModal();
  dtFillFormTypeSelects();
}
async function dtRunBackfill(preview) {
  const modeEl = document.querySelector('input[name="dtBfMode"]:checked');
  const mode = modeEl ? modeEl.value : 'missing';
  const prefill = !!(document.getElementById('dtBfPrefill') || {}).checked;
  const resEl = document.getElementById('dtBackfillResult');
  if (!preview) {
    const ok = await HdsDialog.confirm(
      '按最新设备配置回填 device_history 类型：\n模式：' + (mode === 'all' ? '全部按最新配置覆盖' : '仅补空白')
      + (prefill ? '\n同时按实体域预填未分类设备配置' : '') + '\n\n继续？');
    if (!ok) return;
  }
  if (resEl) resEl.textContent = preview ? '预览中…' : '回填中…';
  try {
    const resp = await fetch(DEVICE_TYPES_BACKFILL_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: mode, prefill_config: prefill, preview: !!preview }),
    });
    const j = await resp.json();
    if (!j || !j.success) {
      const msg = (j && j.error) || ('回填失败（' + resp.status + '）');
      if (resEl) resEl.textContent = '失败：' + msg;
      showToast(msg, false);
      return;
    }
    const txt = (preview ? '🔍 预览（未写入）：' : '✅ 回填完成：')
      + '设备配置 ' + (j.configs_with_type || 0) + '/' + (j.configs_total || 0) + ' 台有类型'
      + (j.configs_prefilled ? '（' + (preview ? '将' : '已') + '预填 ' + j.configs_prefilled + ' 台）' : '')
      + '，历史记录 ' + (preview ? '将更新 ' : '更新 ') + (j.history_updated || 0) + ' 行';
    if (resEl) resEl.textContent = txt;
    showToast(txt, true);
    if (!preview) {
      await dtEnsureTypes(true);
      dtRenderModal();
      dtFillFormTypeSelects();
      loadEntities('device');
    }
  } catch (e) {
    if (resEl) resEl.textContent = '请求失败：' + e;
  }
}

/** 点击设备表「编辑」→ 打开「🧩 表单添加」并回填该设备的现有配置 */
async function editDeviceEntity(entityId) {
  const e = DEVICE_ENTS_CACHE.find(x => x.entity_id === entityId);
  if (!e) { showToast('未找到该设备的配置', false); return; }
  DEVICE_EDITING = entityId;
  // 确保添加/编辑表单区已展开（默认隐藏）
  toggleCreateSection('devCreateSection', 'devCreateToggle',
    '➕ 添加设备类实体', '✕ 收起添加', 'devEntity', true);
  await dtEnsureTypes();
  // 回填
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
  set('devRoom', e.room || '');
  set('devName', e.device_name || e.friendly_name || '');
  set('devEntity', e.entity_id || '');
  dtApplyFormTypes(e.device_type || '', e.device_subtype || '');
  const _devIconEl = document.getElementById('devDeviceIcon');
  if (_devIconEl) {
    if (e.device_icon) _devIconEl.value = e.device_icon;
    if (typeof window !== 'undefined' && window.HdsIconPicker && window.HdsIconPicker.syncPreview) {
      window.HdsIconPicker.syncPreview(_devIconEl);
    }
  }
  dtRenderIconCandidates();
  const onVals = _fpParseJsonArr(e.on_values);
  const offVals = _fpParseJsonArr(e.off_values);
  let mode = 'default';
  if (Number(e.state_change_mode) === 1) mode = 'change';
  else if (onVals.length || offVals.length) mode = 'custom';
  set('devStateMode', mode);
  set('devOnVals', onVals.join(', '));
  set('devOffVals', offVals.join(', '));
  // 属性快照三态：有来源实体=other；否则有路径=self；都没有=off
  const attrMode = e.state_attr_source_entity ? 'other' : (e.state_attr_path ? 'self' : 'off');
  set('devAttrPathSelf', attrMode === 'self' ? (e.state_attr_path || '') : '');
  set('devAttrPath', attrMode === 'other' ? (e.state_attr_path || '') : '');
  set('devAttrSource', e.state_attr_source_entity || '');
  set('devAttrDelay', Number(e.state_attr_delay_sec) > 0 ? e.state_attr_delay_sec : '');
  const attrRadio = document.querySelector('input[name="devAttrMode"][value="' + attrMode + '"]');
  if (attrRadio) attrRadio.checked = true;
  // 实体值三态：有 on/off 来源=other；否则 record_entity_state=self；否则 0
  const esMode = (e.on_state_source_entity || e.off_state_source_entity) ? 'other'
               : (Number(e.record_entity_state) === 1 ? 'self' : '0');
  set('devOnSource', e.on_state_source_entity || '');
  set('devOnDelay', Number(e.on_state_delay_sec) > 0 ? e.on_state_delay_sec : '');
  set('devOffSource', e.off_state_source_entity || '');
  set('devOffDelay', Number(e.off_state_delay_sec) > 0 ? e.off_state_delay_sec : '');
  const esRadio = document.querySelector('input[name="devEntityState"][value="' + esMode + '"]');
  if (esRadio) esRadio.checked = true;
  onDevEntityChange();
  onDevEntityStateChange();
  // 用电量三选一
  set('devPowerRating', Number(e.power_rating) > 0 ? e.power_rating : '');
  set('devPowerLiveEntity', e.power_live_entity || '');
  set('devPowerEntity', e.power_entity || '');
  // 编辑态提示条
  const bar = document.getElementById('devEditBar');
  if (bar) {
    bar.style.display = 'flex';
    const t = document.getElementById('devEditName');
    if (t) t.textContent = e.entity_id + (e.device_name ? '（' + e.device_name + '）' : '');
  }
  const title = document.getElementById('devFormTitle');
  if (title) title.textContent = '编辑设备配置';
  // 滚到表单
  const box = document.getElementById('deviceFormBox');
  if (box) {
    try { box.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (err) { /* ignore */ }
  }
}

/** 取消编辑 → 回到「新增」状态并清空表单 */
function cancelEditDevice() {
  DEVICE_EDITING = '';
  ['devRoom', 'devName', 'devEntity', 'devOnVals', 'devOffVals',
   'devAttrPathSelf', 'devAttrPath', 'devAttrSource', 'devAttrDelay',
   'devOnSource', 'devOnDelay', 'devOffSource', 'devOffDelay',
   'devPowerRating', 'devPowerLiveEntity', 'devPowerEntity'].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
  const sm = document.getElementById('devStateMode');
  if (sm) sm.value = 'default';
  onDevStateModeChange();
  const a0 = document.querySelector('input[name="devAttrMode"][value="off"]');
  if (a0) a0.checked = true;
  const r0 = document.querySelector('input[name="devEntityState"][value="0"]');
  if (r0) r0.checked = true;
  dtResetFormTypeAndIcon();
  onDevEntityChange();
  onDevEntityStateChange();
  const bar = document.getElementById('devEditBar');
  if (bar) bar.style.display = 'none';
  const title = document.getElementById('devFormTitle');
  if (title) title.textContent = '添加设备类实体';
}

/** 空调实体(climate.*)专用限制：禁用并强制「状态判定=默认」「属性快照=不记录」 */
function onDevEntityChange() {
  const eid = String((document.getElementById('devEntity') || {}).value || '').trim().toLowerCase();
  const isClimate = eid.startsWith('climate.');
  const sm = document.getElementById('devStateMode');
  if (sm) {
    sm.disabled = isClimate;
    if (isClimate) sm.value = 'default';
  }
  document.querySelectorAll('input[name="devAttrMode"]').forEach(function (r) {
    r.disabled = isClimate && r.value !== 'off';
  });
  if (isClimate) {
    const off = document.querySelector('input[name="devAttrMode"][value="off"]');
    if (off) off.checked = true;
  }
  const hint = document.getElementById('devClimateHint');
  if (hint) hint.style.display = isClimate ? '' : 'none';
  // 新建时按实体域自动预选大类型（用户已选则不覆盖；小类型保持未选）
  if (!DEVICE_EDITING) {
    const mSel = document.getElementById('devType');
    if (mSel && !mSel.value && eid.indexOf('.') > 0) {
      const dom = eid.split('.')[0];
      const guess = DT_DOMAIN_MAJOR[dom] || '';
      const guessRow = guess ? dtTypeByValue(guess) : null;
      if (guessRow) dtApplyFormTypes(guessRow.name, '');
    }
  }
  onDevStateModeChange();
  onDevAttrModeChange();
}

function onDevStateModeChange() {
  const m = document.getElementById('devStateMode');
  const custom = m && m.value === 'custom';
  const onR = document.getElementById('devOnValsRow');
  const offR = document.getElementById('devOffValsRow');
  if (onR) onR.style.display = custom ? '' : 'none';
  if (offR) offR.style.display = custom ? '' : 'none';
}

// 属性树路径渲染：全部用 DOM 节点与 textContent，杜绝属性键注入 HTML/内联事件
function _renderAttrPathLinks(targetId, stateTxt, tree, hint, whoLabel, whoEid) {
  if (!hint) return;
  const mkLink = (label, value) => {
    const a = document.createElement('a');
    a.className = 'dev-attr-link';
    a.setAttribute('href', 'javascript:void(0)');
    a.textContent = label;
    a.addEventListener('click', function () {
      const el = document.getElementById(targetId);
      if (el) el.value = value;
    });
    return a;
  };
  hint.textContent = '';
  hint.appendChild(document.createTextNode('加载自：' + whoLabel + ' '));
  const b = document.createElement('b');
  b.textContent = whoEid;
  hint.appendChild(b);
  hint.appendChild(document.createElement('br'));
  hint.appendChild(document.createTextNode('当前状态: ' + stateTxt));
  hint.appendChild(document.createElement('br'));
  hint.appendChild(document.createTextNode('点击填入路径：'));
  hint.appendChild(mkLink('$state（顶层状态值：' + stateTxt + '）', '$state'));
  (tree || []).forEach(function (n) {
    const p = String((n && n.path) || '');
    hint.appendChild(document.createTextNode(' · '));
    hint.appendChild(mkLink(p, p));
  });
}

async function devLoadAttrs(which) {
  // which='self' → 加载本设备实体，点填 devAttrPathSelf
  // which='other' → 加载来源实体，点填 devAttrPath
  const isSelf = which === 'self';
  const srcEid = String((document.getElementById('devAttrSource') || {}).value || '').trim();
  const devEid = String((document.getElementById('devEntity') || {}).value || '').trim();
  const eid = isSelf ? devEid : (srcEid || devEid);
  const targetId = isSelf ? 'devAttrPathSelf' : 'devAttrPath';
  const hint = document.getElementById(isSelf ? 'devAttrHintSelf' : 'devAttrHint');
  if (!eid) { if (hint) hint.textContent = '请先填实体 ID'; return; }
  if (hint) hint.textContent = '加载中…';
  try {
    const key = window.selectedApiKey ? '&key=' + encodeURIComponent(window.selectedApiKey) : '';
    const resp = await fetch('/api/ha_data_store/entity_state?entity_id=' + encodeURIComponent(eid) + key);
    const j = await resp.json();
    if (!j || !j.success) {
      if (hint) hint.textContent = '错误: ' + ((j && j.error) || '加载失败');
      return;
    }
    const tree = (j.data && j.data.attribute_tree) || [];
    const stateTxt = String((j.data && j.data.state) != null ? j.data.state : '-');
    // 顶层状态值单独列出（state 不在 attributes 里，属性树里也没有）
    _renderAttrPathLinks(targetId, stateTxt, tree, hint,
      (isSelf || !srcEid) ? '本设备' : '来源实体',
      (isSelf || !srcEid) ? devEid : srcEid);
  } catch (e) {
    if (hint) hint.textContent = '加载失败：' + e;
  }
}

const DEV_POWER_FIELDS = ['devPowerRating', 'devPowerLiveEntity', 'devPowerEntity'];

function devPowerExclusive(currentId) {
  // 用电量配置三选一：任一项有值时，自动清空另外两项（后端也做同样归一化兜底）
  const cur = document.getElementById(currentId);
  if (!cur || !String(cur.value || '').trim()) return;
  DEV_POWER_FIELDS.forEach((id) => {
    if (id === currentId) return;
    const el = document.getElementById(id);
    if (el && String(el.value || '').trim()) el.value = '';
  });
}

/** 属性快照三态单选：不记录 / 记录本设备属性 / 从其它实体获取 */
function onDevAttrModeChange() {
  const mode = (document.querySelector('input[name="devAttrMode"]:checked') || {}).value || 'off';
  const selfRow = document.getElementById('devAttrSelfRow');
  const otherRow = document.getElementById('devAttrOtherRow');
  if (selfRow) selfRow.style.display = mode === 'self' ? '' : 'none';
  if (otherRow) otherRow.style.display = mode === 'other' ? '' : 'none';
}

function onDevEntityStateChange() {
  // 实体值三态单选：不记录 / 记录本设备状态 / 从其它实体获取
  const mode = (document.querySelector('input[name="devEntityState"]:checked') || {}).value || '0';
  const otherRow = document.getElementById('devEntityOtherRow');
  if (otherRow) otherRow.style.display = mode === 'other' ? '' : 'none';
  const hint = document.getElementById('devEntityStateHint');
  if (hint) {
    hint.textContent = mode === 'other'
      ? '开机值与关机值分两列记录（on_entity_state / off_entity_state），各自可指定来源实体与延迟秒。'
      : (mode === 'self'
        ? '已启用：开机/关机时把本设备实体当时的状态分别写进 on_entity_state / off_entity_state。'
        : '不记录：device_history 的「实体值」两列保持为空。');
  }
}

async function saveDeviceForm() {
  const v = (id) => { const e = document.getElementById(id); return e ? String(e.value || '').trim() : ''; };
  const out = document.getElementById('devFormResult');
  const entity_id = v('devEntity');
  if (!entity_id) { showToast('请填写实体 ID', false); return; }
  const isClimate = entity_id.toLowerCase().startsWith('climate.');
  const mode = isClimate ? 'default' : (v('devStateMode') || 'default');
  const attrMode = isClimate ? 'off'
    : ((document.querySelector('input[name="devAttrMode"]:checked') || {}).value || 'off');
  const esMode = (document.querySelector('input[name="devEntityState"]:checked') || {}).value || '0';
  const body = {
    entity_id, category: 'device', room: v('devRoom'), device_name: v('devName'),
    device_type: v('devType'), device_subtype: v('devSubtype'),
    device_icon: v('devDeviceIcon'),
    // ★ 用电量配置三选一：前端已互斥清空，后端再按同样优先级归一化兜底
    power_rating: parseFloat(v('devPowerRating')) || 0,
    power_live_entity: v('devPowerLiveEntity'),
    power_entity: v('devPowerEntity'),
    // 属性快照：不记录 / 本设备属性 / 其它实体属性
    state_attr_path: attrMode === 'self' ? v('devAttrPathSelf')
                   : (attrMode === 'other' ? v('devAttrPath') : ''),
    state_attr_source_entity: attrMode === 'other' ? v('devAttrSource') : '',
    state_attr_delay_sec: attrMode === 'other' ? (parseInt(v('devAttrDelay') || '0', 10) || 0) : 0,
    // 实体值：不记录 / 本设备状态 / 其它实体（开机、关机各自独立）
    record_entity_state: esMode === '0' ? 0 : 1,
    on_state_source_entity: esMode === 'other' ? v('devOnSource') : '',
    on_state_delay_sec: esMode === 'other' ? (parseInt(v('devOnDelay') || '0', 10) || 0) : 0,
    off_state_source_entity: esMode === 'other' ? v('devOffSource') : '',
    off_state_delay_sec: esMode === 'other' ? (parseInt(v('devOffDelay') || '0', 10) || 0) : 0,
    state_change_mode: mode === 'change' ? 1 : 0,
    on_values: mode === 'custom' ? v('devOnVals') : '[]',
    off_values: mode === 'custom' ? v('devOffVals') : '[]',
  };
  if (out) out.textContent = '保存中…';
  const wasEditing = !!DEVICE_EDITING;
  try {
    const resp = await fetch(CONFIG_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const j = await resp.json();
    if (j && j.success) {
      let msg = (wasEditing ? '✅ 已更新 ' : '✅ 已保存 ') + entity_id;
      if (j.power_normalized) {
        msg += '（用电量配置只能三选一，已保留「' + j.power_normalized + '」）';
      }
      if (out) out.textContent = msg;
      showToast(msg, true);
      if (wasEditing) {
        // 退出编辑态，标题恢复
        DEVICE_EDITING = '';
        const title = document.getElementById('devFormTitle');
        if (title) title.textContent = '添加设备类实体';
        const bar = document.getElementById('devEditBar');
        if (bar) bar.style.display = 'none';
        ['devRoom', 'devName', 'devEntity', 'devOnVals', 'devOffVals',
         'devAttrPathSelf', 'devAttrPath', 'devAttrSource', 'devAttrDelay',
         'devOnSource', 'devOnDelay', 'devOffSource', 'devOffDelay',
         'devPowerRating', 'devPowerLiveEntity', 'devPowerEntity'].forEach((id) => {
          const el = document.getElementById(id);
          if (el) el.value = '';
        });
        const sm0 = document.getElementById('devStateMode');
        if (sm0) sm0.value = 'default';
        const a0 = document.querySelector('input[name="devAttrMode"][value="off"]');
        if (a0) a0.checked = true;
        const r0 = document.querySelector('input[name="devEntityState"][value="0"]');
        if (r0) r0.checked = true;
        dtResetFormTypeAndIcon();
        onDevStateModeChange();
        onDevAttrModeChange();
        onDevEntityStateChange();
      }
      loadEntities('device');
      hdsCloseModalFor('devCreateSection');
    } else {
      if (out) out.textContent = '❌ ' + ((j && j.error) || '保存失败');
    }
  } catch (e) {
    if (out) out.textContent = '❌ 请求失败：' + e;
  }
}

async function addEnvEntities() {
  const raw = document.getElementById('txtEnv').value.trim();
  if (!raw) { showToast('请输入传感器配置', false); return; }

  const validMetrics = ['temperature', 'humidity', 'pm25', 'co2', 'power', 'sensor'];
  const lines = raw.split('\n').filter(l => l.trim());
  let added = 0, fail = 0;

  for (const line of lines) {
    const colonIdx = line.indexOf(':');
    if (colonIdx < 0) { fail++; continue; }
    const metric = line.substring(0, colonIdx).trim().toLowerCase();
    if (!validMetrics.includes(metric)) { fail++; continue; }

    const rest = line.substring(colonIdx + 1).trim();
    const parts = rest.split(',').map(p => p.trim());

    let room = '', entity_id = '', interval = 30;
    let roundMinute = 0;

    // 检测是否有 int 标志
    const intIdx = parts.findIndex(p => p.toLowerCase() === 'int');
    if (intIdx >= 0) { roundMinute = 1; parts.splice(intIdx, 1); }

    if (parts[0] && parts[0].includes('.')) {
      entity_id = parts[0];
      if (parts.length >= 2) interval = parseInt(parts[1]) || 30;
    } else {
      if (parts[0]) room = parts[0];
      if (parts.length < 2 || !parts[1]) { fail++; continue; }
      entity_id = parts[1];
      if (parts.length >= 3) interval = parseInt(parts[2]) || 30;
    }
    if (!entity_id) { fail++; continue; }
    if (interval < 1) interval = 1;

    try {
      const resp = await fetch(CONFIG_API, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ entity_id, category: 'environment', metric_type: metric, room, collect_interval: interval, round_minute: roundMinute })
      });
      const json = await resp.json();
      json.success ? added++ : fail++;
    } catch(e) { fail++; }
  }
  showToast('传感器添加完成: ' + added + ' 成功, ' + fail + ' 失败', fail === 0);
  if (added > 0) { document.getElementById('txtEnv').value = ''; loadEntities('env'); }
}
// 传感器类「添加/编辑」表单：新建时重置并打开弹窗
function toggleEnvCreate(force) {
  const sec = document.getElementById('envCreateSection');
  if (!sec) return;
  const willOpen = (force === undefined)
    ? !(typeof HdsModal !== 'undefined' && HdsModal && HdsModal.hasNode(sec))
    : !!force;
  if (willOpen) resetEnvForm();
  toggleCreateSection('envCreateSection', 'envCreateToggle',
    '➕ 添加传感器类实体', '✕ 收起添加', 'envEntity', force);
}

function resetEnvForm() {
  ENV_EDITING = '';
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
  set('envEntity', '');
  set('envRoom', '');
  set('envInterval', '30');
  const mt = document.getElementById('envMetricType'); if (mt) mt.value = 'temperature';
  const rm = document.getElementById('envRoundMinute'); if (rm) rm.checked = false;
  const dp = document.getElementById('envDecimalPlaces'); if (dp) dp.value = '';
  const en = document.getElementById('envEnabled'); if (en) en.checked = true;
  const eid = document.getElementById('envEntity'); if (eid) eid.readOnly = false;
  const tabs = document.getElementById('envAddModeTabs'); if (tabs) tabs.style.display = 'flex';
  const title = document.getElementById('envFormTitle'); if (title) title.textContent = '添加传感器类实体';
  const out = document.getElementById('envFormResult');
  if (out) { out.textContent = ''; out.style.color = 'var(--text2)'; }
  try { switchEnvAddMode('form'); } catch (e) { /* ignore */ }
}

// 传感器类列表「编辑」：复用新建弹窗并回填当前配置
function editEnvEntity(entityId) {
  const e = ENV_ENTS_CACHE.find(x => x.entity_id === entityId);
  if (!e) { showToast('未找到该传感器配置，请先点「🔄 刷新」', false); return; }
  ENV_EDITING = entityId;
  toggleCreateSection('envCreateSection', 'envCreateToggle',
    '➕ 添加传感器类实体', '✕ 收起添加', 'envEntity', true);
  try { switchEnvAddMode('form'); } catch (err) { /* ignore */ }
  const tabs = document.getElementById('envAddModeTabs'); if (tabs) tabs.style.display = 'none';
  const title = document.getElementById('envFormTitle'); if (title) title.textContent = '✏️ 编辑传感器配置';
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
  set('envEntity', e.entity_id || '');
  const eid = document.getElementById('envEntity'); if (eid) eid.readOnly = true;
  set('envRoom', e.room || '');
  set('envInterval', String(e.collect_interval || 30));
  const mt = document.getElementById('envMetricType');
  if (mt) {
    const m = String(e.metric_type || 'temperature');
    if (!Array.prototype.some.call(mt.options, o => o.value === m)) {
      const opt = document.createElement('option');
      opt.value = m; opt.textContent = m;
      mt.appendChild(opt);
    }
    mt.value = m;
  }
  const rm = document.getElementById('envRoundMinute');
  if (rm) rm.checked = Number(e.round_minute) === 1;
  const dpEl = document.getElementById('envDecimalPlaces');
  if (dpEl) {
    const d = Number(e.decimal_places);
    dpEl.value = (Number.isFinite(d) && d >= 0 && d <= 6) ? String(d) : '';
  }
  const en = document.getElementById('envEnabled');
  if (en) en.checked = Number(e.enabled) !== 0;
  const out = document.getElementById('envFormResult');
  if (out) { out.textContent = ''; out.style.color = 'var(--text2)'; }
}

function switchEnvAddMode(mode) {
  const b = document.getElementById('envBatchBox');
  const f = document.getElementById('envFormBox');
  const bb = document.getElementById('envModeBtnBatch');
  const bf = document.getElementById('envModeBtnForm');
  if (b) b.style.display = mode === 'batch' ? '' : 'none';
  if (f) f.style.display = mode === 'form' ? '' : 'none';
  if (bb) bb.classList.toggle('active', mode === 'batch');
  if (bf) bf.classList.toggle('active', mode === 'form');
}
async function saveEnvForm() {
  const v = (id) => { const e = document.getElementById(id); return e ? String(e.value || '').trim() : ''; };
  const entity_id = v('envEntity');
  if (!entity_id) { showToast('请填写实体 ID', false); return; }
  const metric_type = v('envMetricType') || 'temperature';
  const interval = Math.max(1, parseInt(v('envInterval') || '30', 10) || 30);
  const roundEl = document.getElementById('envRoundMinute');
  const enabledEl = document.getElementById('envEnabled');
  const dpRaw = v('envDecimalPlaces');
  let dpVal = -2;
  if (dpRaw !== '') {
    const _dp = parseInt(dpRaw, 10);
    if (Number.isFinite(_dp) && _dp >= 0 && _dp <= 6) dpVal = _dp;
  }
  const body = {
    entity_id, category: 'environment', metric_type, room: v('envRoom'),
    collect_interval: interval, round_minute: (roundEl && roundEl.checked) ? 1 : 0,
    enabled: (enabledEl && !enabledEl.checked) ? 0 : 1,
    decimal_places: dpVal,
  };
  const out = document.getElementById('envFormResult');
  if (out) { out.textContent = '保存中…'; out.style.color = 'var(--text2)'; }
  try {
    const resp = await fetch(CONFIG_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const j = await resp.json();
    if (j && j.success) {
      showToast(ENV_EDITING ? '传感器配置已更新' : '传感器已保存', true);
      resetEnvForm();
      loadEntities('env');
      hdsCloseModalFor('envCreateSection');
    } else {
      const err = (j && j.error) || '保存失败';
      if (out) { out.textContent = '❌ ' + err; out.style.color = 'var(--accent)'; }
      showToast(err, false);
    }
  } catch (e) {
    if (out) { out.textContent = '❌ 请求失败：' + e; out.style.color = 'var(--accent)'; }
    showToast('请求失败', false);
  }
}

// ==============================
//  属性提取配置 UI
// ==============================
const ATTR_STATE_API = '/api/ha_data_store/entity_state';
const ATTR_TYPES_API = '/api/ha_data_store/attr_types';
const ATTR_CONFIG_API = '/api/ha_data_store/attr_config';
// 实体配置 upsert（EntityConfigView）：新增「某实体挂到某类型」用它，不需要 field_mapping
const ATTR_ENTITY_CONFIG_API = '/api/ha_data_store/config';
let attrEntityState = null;
let attrCurrentMode = '';
let attrFormContext = 'attr';   // attr / comm：同一个新建表单在两个 tab 间搬动

// ==============================
//  近期使用设备：窗口天数 / 排除项
// ==============================
const RECENT_EXCLUDE_API = '/api/ha_data_store/recent/exclude';
const RECENT_ENTITIES_API = '/api/ha_data_store/recent/entities';
let recentExclude = [];      // 已保存的排除项（待保存的改动保存在输入框中）
let recentEntRows = [];      // device_history 实体唯一值 [{entity_id,name,room}]
let recentEntLoaded = false;

// 页面加载时先取一次排除项数量，让「🕘 近期使用设备」角标在未点开该子面板时也显示（-N）
async function loadRecentBadge() {
  try {
    const json = await HdsBoot.fetchJSON(RECENT_EXCLUDE_API);
    setSubTabBadge('recent', -((json.exclude || []).length));
  } catch (e) { /* 忽略：角标不阻断页面 */ }
}

async function loadRecentExclude() {
  try {
    const resp = await fetch(RECENT_EXCLUDE_API, { credentials: 'same-origin' });
    const json = await resp.json();
    recentExclude = (json.exclude || []).slice();
  } catch (e) {
    recentExclude = [];
  }
  document.getElementById('recentExcludeText').value = recentExclude.join(', ');
  renderRecentExcludeList();
  setSubTabBadge('recent', -recentExclude.length);   // 角标：排除项数的负值
  if (!recentEntLoaded) { loadRecentEntityPicker(); } else { renderRecentEntityPicker(); }
}

function renderRecentExcludeList() {
  const box = document.getElementById('recentExcludeList');
  if (!recentExclude.length) {
    box.innerHTML = '<div class="hint">（暂无排除项）</div>';
    return;
  }
  box.innerHTML = recentExclude.map(e =>
    '<span style="display:inline-flex;align-items:center;gap:6px;margin:0 6px 6px 0;padding:3px 8px;'
    + 'border:1px solid var(--border);border-radius:12px;background:var(--bg2)">'
    + '<code>' + escHtml(e) + '</code>'
    + '<a href="javascript:void(0)" onclick="removeRecentExclude(\'' + escJsAttr(e) + '\')" '
    + 'style="color:var(--accent);text-decoration:none">✕</a></span>').join('');
}

function addRecentExclude(eid) {
  if (!recentExclude.includes(eid)) recentExclude.push(eid);
  syncRecentExcludeInput();
}

function removeRecentExclude(eid) {
  recentExclude = recentExclude.filter(x => x !== eid);
  syncRecentExcludeInput();
}

function syncRecentExcludeInput() {
  document.getElementById('recentExcludeText').value = recentExclude.join(', ');
  renderRecentExcludeList();
  setSubTabBadge('recent', -recentExclude.length);   // 角标：排除项数的负值（本地改动即时反映）
  renderRecentEntityPicker();
}

async function saveRecentExclude() {
  const raw = document.getElementById('recentExcludeText').value || '';
  const list = raw.replace(/，/g, ',').split(/[\n,]/).map(s => s.trim()).filter(s => s);
  try {
    const resp = await fetch(RECENT_EXCLUDE_API, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ exclude: list }),
    });
    const json = await resp.json();
    if (!json.success) { showToast('保存失败: ' + (json.error || ''), false); return; }
    recentExclude = (json.exclude || []).slice();
    syncRecentExcludeInput();
    showToast('排除项已保存（' + recentExclude.length + ' 个），传感器已刷新', true);
  } catch (e) {
    showToast('保存失败: ' + e, false);
  }
}

async function loadRecentEntityPicker() {
  const box = document.getElementById('recentEntityPicker');
  box.innerHTML = '加载中...';
  try {
    const resp = await fetch(RECENT_ENTITIES_API, { credentials: 'same-origin' });
    const json = await resp.json();
    recentEntRows = json.rows || [];
    recentEntLoaded = true;
  } catch (e) {
    recentEntRows = [];
    recentEntLoaded = true;
    box.innerHTML = '加载失败: ' + escHtml(String(e)) ;
    return;
  }
  renderRecentEntityPicker();
}

function renderRecentEntityPicker() {
  const box = document.getElementById('recentEntityPicker');
  const kw = (document.getElementById('recentEntitySearch').value || '').trim().toLowerCase();
  const rows = recentEntRows.filter(r => {
    if (!kw) return true;
    return (r.entity_id || '').toLowerCase().includes(kw)
      || (r.name || '').toLowerCase().includes(kw)
      || (r.room || '').toLowerCase().includes(kw);
  });
  if (!rows.length) { box.innerHTML = '<div class="empty" style="padding:14px">没有匹配的实体</div>'; return; }
  let html = '<div class="table-wrap" style="max-height:none;overflow:visible"><table class="auto-fit"><thead><tr>'
    + '<th style="width:40%">实体 ID</th><th style="width:20%">名称</th><th style="width:14%">房间</th>'
    + '<th style="width:120px">操作</th></tr></thead><tbody>';
  rows.forEach(r => {
    const excluded = recentExclude.includes(r.entity_id);
    html += '<tr>'
      + '<td><code>' + escHtml(r.entity_id) + '</code></td>'
      + '<td>' + escHtml(r.name || '(未命名)') + '</td>'
      + '<td>' + escHtml(r.room || '-') + '</td>'
      + '<td style="white-space:nowrap">'
      + (excluded
        ? '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="removeRecentExclude(\'' + escJsAttr(r.entity_id) + '\')">✔ 已排除</button>'
        : '<button class="btn-green" style="font-size:11px;padding:2px 7px" onclick="addRecentExclude(\'' + escJsAttr(r.entity_id) + '\')">➕ 排除</button>')
      + '</td></tr>';
  });
  html += '</tbody></table></div>';
  html += '<div class="hint" style="margin-top:6px">共 ' + rows.length + ' 个实体'
    + (recentExclude.length ? '，已排除 ' + recentExclude.length + ' 个' : '') + '</div>';
  box.innerHTML = html;
}

// ==============================
//  历史今日：排除实体（同时作用于 /onthisday API 与传感器）
// ==============================
const OTD_EXCLUDE_API = '/api/ha_data_store/onthisday/exclude';
const OTD_ENTITIES_API = '/api/ha_data_store/onthisday/entities';
let otdExclude = [];         // 已保存的排除项（待保存的改动保存在输入框中）
let otdEntRows = [];         // 候选实体 [{entity_id,name,room,table}]
let otdEntLoaded = false;

// 页面加载时先取一次数量，让「📜 历史今日」角标在未点开该子面板时也显示（-N）
async function loadOtdBadge() {
  try {
    const json = await HdsBoot.fetchJSON(OTD_EXCLUDE_API);
    setSubTabBadge('onthisday', -((json.exclude || []).length));
  } catch (e) { /* 忽略：角标不阻断页面 */ }
}

async function loadOtdExclude() {
  try {
    const resp = await fetch(OTD_EXCLUDE_API, { credentials: 'same-origin' });
    const json = await resp.json();
    otdExclude = (json.exclude || []).slice();
  } catch (e) {
    otdExclude = [];
  }
  document.getElementById('otdExcludeText').value = otdExclude.join(', ');
  renderOtdExcludeList();
  setSubTabBadge('onthisday', -otdExclude.length);
  if (!otdEntLoaded) { loadOtdEntityPicker(); } else { renderOtdEntityPicker(); }
}

function renderOtdExcludeList() {
  const box = document.getElementById('otdExcludeList');
  if (!otdExclude.length) {
    box.innerHTML = '<div class="hint">（暂无排除实体）</div>';
    return;
  }
  box.innerHTML = otdExclude.map(e =>
    '<span style="display:inline-flex;align-items:center;gap:6px;margin:0 6px 6px 0;padding:3px 8px;'
    + 'border:1px solid var(--border);border-radius:12px;background:var(--bg2)">'
    + '<code>' + escHtml(e) + '</code>'
    + '<a href="javascript:void(0)" onclick="removeOtdExclude(\'' + escJsAttr(e) + '\')" '
    + 'style="color:var(--accent);text-decoration:none">✕</a></span>').join('');
}

function addOtdExclude(eid) {
  if (!otdExclude.includes(eid)) otdExclude.push(eid);
  syncOtdExcludeInput();
}

function removeOtdExclude(eid) {
  otdExclude = otdExclude.filter(x => x !== eid);
  syncOtdExcludeInput();
}

function syncOtdExcludeInput() {
  document.getElementById('otdExcludeText').value = otdExclude.join(', ');
  renderOtdExcludeList();
  setSubTabBadge('onthisday', -otdExclude.length);
  renderOtdEntityPicker();
}

async function saveOtdExclude() {
  const raw = document.getElementById('otdExcludeText').value || '';
  const list = raw.replace(/，/g, ',').split(/[\n,]/).map(s => s.trim()).filter(s => s);
  try {
    const resp = await fetch(OTD_EXCLUDE_API, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ exclude: list }),
    });
    const json = await resp.json();
    if (!json.success) { showToast('保存失败: ' + (json.error || ''), false); return; }
    otdExclude = (json.exclude || []).slice();
    syncOtdExcludeInput();
    showToast('排除实体已保存（' + otdExclude.length + ' 个），传感器已刷新', true);
  } catch (e) {
    showToast('保存失败: ' + e, false);
  }
}

async function loadOtdEntityPicker() {
  const box = document.getElementById('otdEntityPicker');
  box.innerHTML = '加载中...';
  try {
    const resp = await fetch(OTD_ENTITIES_API, { credentials: 'same-origin' });
    const json = await resp.json();
    otdEntRows = json.rows || [];
    otdEntLoaded = true;
  } catch (e) {
    otdEntRows = [];
    otdEntLoaded = true;
    box.innerHTML = '加载失败: ' + escHtml(String(e)) ;
    return;
  }
  renderOtdEntityPicker();
}

function renderOtdEntityPicker() {
  const box = document.getElementById('otdEntityPicker');
  const kw = (document.getElementById('otdEntitySearch').value || '').trim().toLowerCase();
  const rows = otdEntRows.filter(r => {
    if (!kw) return true;
    return (r.entity_id || '').toLowerCase().includes(kw)
      || (r.name || '').toLowerCase().includes(kw)
      || (r.room || '').toLowerCase().includes(kw)
      || (r.table || '').toLowerCase().includes(kw);
  });
  if (!rows.length) { box.innerHTML = '<div class="empty" style="padding:14px">没有匹配的实体</div>'; return; }
  let html = '<div class="table-wrap" style="max-height:none;overflow:visible"><table class="auto-fit"><thead><tr>'
    + '<th style="width:34%">实体 ID</th><th style="width:18%">名称</th><th style="width:12%">房间</th>'
    + '<th style="width:16%">数据源</th><th style="width:120px">操作</th></tr></thead><tbody>';
  rows.forEach(r => {
    const excluded = otdExclude.includes(r.entity_id);
    html += '<tr>'
      + '<td><code>' + escHtml(r.entity_id) + '</code></td>'
      + '<td>' + escHtml(r.name || '(未命名)') + '</td>'
      + '<td>' + escHtml(r.room || '-') + '</td>'
      + '<td>' + (r.table ? '<span class="hint">[' + escHtml(r.table) + ']</span>' : '-') + '</td>'
      + '<td style="white-space:nowrap">'
      + (excluded
        ? '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="removeOtdExclude(\'' + escJsAttr(r.entity_id) + '\')">✔ 已排除</button>'
        : '<button class="btn-green" style="font-size:11px;padding:2px 7px" onclick="addOtdExclude(\'' + escJsAttr(r.entity_id) + '\')">➕ 排除</button>')
      + '</td></tr>';
  });
  html += '</tbody></table></div>';
  html += '<div class="hint" style="margin-top:6px">共 ' + rows.length + ' 个实体'
    + (otdExclude.length ? '，已排除 ' + otdExclude.length + ' 个' : '') + '</div>';
  box.innerHTML = html;
}

// ==============================
//  信息中心（device_history 被动事件流配置）
// ==============================
const INFO_CENTER_SETTINGS_API = '/api/ha_data_store/info_center_settings';

async function loadInfoCenterSettings() {
  const status = document.getElementById('icStatus');
  if (status) status.textContent = '正在读取配置…';
  try {
    const resp = await fetch(INFO_CENTER_SETTINGS_API, { credentials: 'same-origin' });
    const json = await resp.json();
    if (!json.success) throw new Error(json.error || '读取失败');
    const enabledEl = document.getElementById('icEnabled');
    const limitEl = document.getElementById('icAttrLimit');
    const excludeEl = document.getElementById('icExclude');
    if (enabledEl) enabledEl.checked = !!json.enabled;
    if (limitEl) limitEl.value = Number(json.attr_limit ?? 10);
    if (excludeEl) excludeEl.value = (json.exclude || []).join('\n');
    if (status) status.textContent = '已读取：' + ((json.exclude || []).length) + ' 个排除实体';
  } catch (e) {
    if (status) status.textContent = '读取失败：' + (e && e.message ? e.message : e);
  }
}

async function saveInfoCenterSettings() {
  const status = document.getElementById('icStatus');
  const enabledEl = document.getElementById('icEnabled');
  const limitEl = document.getElementById('icAttrLimit');
  const excludeEl = document.getElementById('icExclude');
  if (!enabledEl || !limitEl || !excludeEl) return;
  const exclude = (excludeEl.value || '')
    .replace(/，/g, ',')
    .split(/[\n,]/)
    .map(s => s.trim())
    .filter(Boolean);
  const attrLimit = parseInt(limitEl.value, 10);
  if (status) status.textContent = '正在保存…';
  try {
    const resp = await fetch(INFO_CENTER_SETTINGS_API, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        enabled: !!enabledEl.checked,
        exclude: exclude,
        attr_limit: Number.isFinite(attrLimit) ? attrLimit : 10,
      }),
    });
    const json = await resp.json();
    if (!json.success) throw new Error(json.error || '保存失败');
    if (status) status.textContent = '已保存：' + ((json.exclude || []).length) + ' 个排除实体，配置立即生效';
    showToast('信息中心配置已保存', true);
  } catch (e) {
    const msg = e && e.message ? e.message : e;
    if (status) status.textContent = '保存失败：' + msg;
    showToast('保存失败: ' + msg, false);
  }
}

function _moveAttrCreateForm(context) {
  const form = document.getElementById('attrCreateForm');
  if (!form) return;
  const host = context === 'comm'
    ? document.getElementById('commCreateHost')
    : document.getElementById('sub-attr');
  const canModal = (typeof HdsModal !== 'undefined' && HdsModal);
  // 弹窗模式下不要把表单从弹窗 body 搬回宿主容器（无 HdsModal 时才走内联兜底）
  if (!canModal && host && form.parentNode !== host) host.appendChild(form);
  attrFormContext = context === 'comm' ? 'comm' : 'attr';
  const title = document.getElementById('attrCreateTitle');
  if (title) {
    title.textContent = attrFormContext === 'comm' ? '添加通讯数据采集' : '添加属性提取配置';
  }
  document.querySelectorAll('input[name="attrMode"]').forEach(el => {
    const label = el.closest ? el.closest('label') : null;
    const isComm = el.value === 'comm';
    if (label) {
      if (attrFormContext === 'comm') label.style.display = isComm ? '' : 'none';
      else label.style.display = isComm ? 'none' : '';
    }
  });
  const commHint = document.getElementById('attrCommModeHint');
  if (commHint) commHint.style.display = attrFormContext === 'comm' ? '' : 'none';
  if (attrEntityState) {
    const want = attrFormContext === 'comm' ? 'comm' : 'list';
    const radio = document.querySelector('input[name="attrMode"][value="' + want + '"]');
    if (radio && !radio.checked) {
      radio.checked = true;
      try { onAttrModeChange(); } catch (e) { /* ignore */ }
    }
  }
}

// 系统配置导航容器折叠（记住状态）
function toggleSubTabs(ev) {
  if (ev && ev.stopPropagation) ev.stopPropagation();
  const body = document.getElementById('subTabsBody');
  const btn = document.getElementById('subTabsToggle');
  const head = document.getElementById('subTabsHead');
  if (!body || !btn) return;
  const collapsed = body.classList.toggle('collapsed');
  if (head) head.classList.toggle('collapsed', collapsed);
  btn.textContent = collapsed ? '展开 ▼' : '收起 ▲';
  try { localStorage.setItem('hds_subtabs_collapsed', collapsed ? '1' : '0'); } catch (e) { /* ignore */ }
}
function initSubTabsCollapse() {
  const body = document.getElementById('subTabsBody');
  const btn = document.getElementById('subTabsToggle');
  const head = document.getElementById('subTabsHead');
  let collapsed = false;
  try { collapsed = localStorage.getItem('hds_subtabs_collapsed') === '1'; } catch (e) { /* ignore */ }
  if (collapsed) {
    if (body) body.classList.add('collapsed');
    if (head) head.classList.add('collapsed');
    if (btn) btn.textContent = '展开 ▼';
  }
}

function switchSubTab(name) {
  window.__HDS_CURRENT_SUBTAB__ = name;
  document.querySelectorAll('.sub-tab-btn').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('.sub-panel').forEach(p => p.classList.remove('active'));
  const btn = document.querySelector(`.sub-tab-btn[onclick*="'${name}'"]`);
  if (btn) btn.classList.add('active');
  const panel = document.getElementById('sub-' + name);
  if (panel) panel.classList.add('active');

  if (name === 'device' && !manageLoaded) { loadEntities(); }
  if (name === 'env' && !manageLoaded) { loadEntities(); }
  if (name === 'eventstore') { esLoadConfigs(); }
  if (name === 'attr') { loadAttrTypes(); }
  if (name === 'comm') { loadCommData(); loadBackfillTypes(); loadCommBackfillStatus(); loadCommAutoSetting(); }
  _moveAttrCreateForm(name === 'comm' ? 'comm' : 'attr');
  if (name === 'xiaoai') { loadXiaoaiConfigs(); }
  if (name === 'media') { loadMediaPlaylists(); }
  if (name === 'printer') { loadPrinterConfigs(); }
  if (name === 'power') { loadPowerMeters(); }
  if (name === 'recent') { loadRecentExclude(); }
  if (name === 'onthisday') { loadOtdExclude(); }
  if (name === 'metrics') { loadMetrics(); }
  if (name === 'dailystats') { loadDailyStats(); }
  if (name === 'groups') { loadEntityGroups(); }
  if (name === 'footprint') { fpLoadConfigs(); }
  if (name === 'infocenter') { loadInfoCenterSettings(); }
  if (name === 'notifyasset') { ncLoadAssetDirs(); }
  if (name === 'timer') { TimerElvesUI.mount(); }
  if (name === 'automation') { switchAutoSubTab('list'); }
  if (name === 'health') { if (window.HealthUI) window.HealthUI.mount(); }
  if (name === 'billhub') { if (window.BillHubUI) window.BillHubUI.mount(); }
  if (window.HdsSwitchBar) {
    try { HdsSwitchBar.refresh('manage', name); } catch (e) {}
  }
}

// ==============================
//  指标管理（metrics_catalog：元数据 + 通用指标引擎）
// ==============================
const METRICS_API = '/api/ha_data_store/metrics';
const METRICS_SCHEMA_API = '/api/ha_data_store/metrics_schema';
const METRICS_TEST_API = '/api/ha_data_store/metrics_test';
const METRICS_SYNC_API = '/api/ha_data_store/metrics_sync';
let metricRows = [];        // 指标列表
let metricSchema = [];      // [{key,label,tables:[{table,label,category,columns:[{name,type}]...}]}]
let metricEditId = '';      // '' = 新建

// 未打开子面板时也加载角标（指标总数）
async function loadMetricsBadge() {
  try {
    const j = await HdsBoot.fetchJSON(METRICS_API + '?enabled_only=0');
    setSubTabBadge('metrics', (j.metrics || []).length);
  } catch (e) { /* 角标不阻断页面 */ }
}

// API 工具「📊 通用指标查询」：把指标目录加载进 metric_id 下拉（按分类分组）
// 缓存由 apiMetricsLoaded 控制；在「📊 指标管理」里增删改/同步后会被置为 false，下次自动重拉。
let apiMetricsLoaded = false;
let apiMetricRows = [];
async function loadApiMetricOptions(force) {
  const sel = document.getElementById('apiMetricId');
  if (!sel) return;
  if (!force && apiMetricsLoaded && sel.options.length) { updateApiMetricInfo(); generateApiUrl(); return; }
  sel.innerHTML = '<option value="">加载中...</option>';
  try {
    const r = await fetch(METRICS_API + '?enabled_only=1', { credentials: 'same-origin' });
    const j = await r.json();
    const items = j.metrics || [];
    apiMetricRows = items;
    if (!items.length) { sel.innerHTML = '<option value="">（无可用指标，请先到「📊 指标管理」同步）</option>'; return; }
    const groups = {};
    items.forEach(m => { (groups[m.category] = groups[m.category] || []).push(m); });
    sel.innerHTML = Object.keys(groups).map(cat =>
      '<optgroup label="' + escAttr(cat) + '">' + groups[cat].map(m =>
        '<option value="' + escAttr(m.metric_id) + '">' + escHtml((m.name || m.metric_id) + ' · ' + m.metric_id)
        + '</option>').join('') + '</optgroup>').join('');
    apiMetricsLoaded = true;
  } catch (e) {
    sel.innerHTML = '<option value="">（指标目录加载失败）</option>';
  }
  updateApiMetricInfo();
  generateApiUrl();
}

function refreshApiMetricOptions() { loadApiMetricOptions(true); }

// 「📊 指标目录」参数：分类下拉（从指标目录提取去重）
async function loadApiMetricCategories() {
  const sel = document.getElementById('apiMetricCat');
  if (!sel) { generateApiUrl(); return; }
  if (sel.options.length > 1) { generateApiUrl(); return; }
  try {
    const r = await fetch(METRICS_API + '?enabled_only=0', { credentials: 'same-origin' });
    const j = await r.json();
    const cats = [];
    (j.metrics || []).forEach(m => {
      if (m.category && cats.indexOf(m.category) < 0) cats.push(m.category);
    });
    sel.innerHTML = '<option value="">（全部）</option>'
      + cats.map(c => '<option value="' + escAttr(c) + '">' + escHtml(c) + '</option>').join('');
  } catch (e) { /* 分类下拉加载失败不影响 URL 生成 */ }
  generateApiUrl();
}

function onApiMetricChange() { updateApiMetricInfo(); generateApiUrl(); }

// 选中指标后显示其定义摘要（源表 / 默认分组 / 聚合 / 单位），便于确认口径
function updateApiMetricInfo() {
  const el = document.getElementById('apiMetricInfo');
  const sel = document.getElementById('apiMetricId');
  if (!el || !sel) return;
  const m = apiMetricRows.find(x => x.metric_id === sel.value);
  if (!m) { el.textContent = ''; return; }
  const val = m.value_expr || m.value_col || '-';
  el.textContent = '源表 ' + m.source_table + ' · 值 ' + val + ' · 默认分组 ' + m.group_by
    + ' · 聚合 ' + m.agg + (m.unit ? ' · 单位 ' + m.unit : '') + (m.remark ? ' · ' + m.remark : '');
}

async function loadMetricSchema() {
  try {
    const r = await fetch(METRICS_SCHEMA_API, { credentials: 'same-origin' });
    const j = await r.json();
    metricSchema = j.groups || [];
  } catch (e) { metricSchema = []; }
  fillMetricCategories();
  fillMetricTables();
}

function fillMetricCategories() {
  const cats = metricSchema.map(g => ({ k: g.key, l: g.label }));
  if (!cats.length) return;
  const cur = (document.getElementById('metricFilterCat') || {}).value || '';
  const sel = document.getElementById('metricFilterCat');
  sel.innerHTML = '<option value="">全部分类</option>'
    + cats.map(c => '<option value="' + escAttr(c.k) + '">' + escHtml(c.l) + '</option>').join('');
  sel.value = cur;
  const mcat = document.getElementById('mCategory');
  const cur2 = mcat.value;
  mcat.innerHTML = cats.map(c => '<option value="' + escAttr(c.k) + '">' + escHtml(c.l) + '</option>').join('');
  if (cur2) mcat.value = cur2;
}

function allMetricTables() {
  const out = [];
  metricSchema.forEach(g => (g.tables || []).forEach(t => out.push({ ...t, group: g.label })));
  return out;
}

function fillMetricTables() {
  const sel = document.getElementById('mTable');
  if (!sel) return;
  const cur = sel.value;
  const tables = allMetricTables();
  sel.innerHTML = tables.map(t =>
    '<option value="' + escAttr(t.table) + '">' + escHtml(t.group + ' / ' + t.label) + '</option>').join('');
  if (cur) sel.value = cur;
  onMetricTableChange();
}

function onMetricTableChange() {
  const tname = (document.getElementById('mTable') || {}).value || '';
  const t = allMetricTables().find(x => x.table === tname);
  const cols = (t && t.columns) ? t.columns : [];
  const opts = ['<option value="">（不指定）</option>']
    .concat(['@value', '@entity', '@time', '@room', '@name', '@id'].map(p =>
      '<option value="' + p + '">' + p + '（占位符）</option>'))
    .concat(cols.map(c => '<option value="' + escAttr(c.name) + '">' + escHtml(c.name + ' · ' + c.type) + '</option>'));
  ['mValueCol', 'mGroupCol'].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    const cur = el.value;
    el.innerHTML = opts.join('');
    if (cur) el.value = cur;
  });
}

function onMetricGroupChange() {
  const gb = (document.getElementById('mGroupBy') || {}).value || '';
  const wrap = document.getElementById('mGroupColWrap');
  if (wrap) wrap.style.display = (gb === 'type') ? '' : 'none';
}

function onMetricTestModeChange() {
  const mode = (document.getElementById('mtMode') || {}).value || '';
  const show = (id, on) => { const el = document.getElementById(id); if (el) el.style.display = on ? '' : 'none'; };
  show('mtDaysWrap', mode === 'days');
  show('mtRangeWrap', mode === 'range');
  show('mtSingleWrap', ['date', 'month', 'year'].indexOf(mode) >= 0);
}

async function loadMetrics() {
  const cat = (document.getElementById('metricFilterCat') || {}).value || '';
  const kw = (document.getElementById('metricFilterKw') || {}).value || '';
  const qs = new URLSearchParams({ category: cat, keyword: kw, enabled_only: '0' });
  try {
    const r = await fetch(METRICS_API + '?' + qs.toString(), { credentials: 'same-origin' });
    const j = await r.json();
    metricRows = j.metrics || [];
  } catch (e) { metricRows = []; }
  renderMetrics();
  setSubTabBadge('metrics', metricRows.length);
  if (!metricSchema.length) loadMetricSchema();
}

function renderMetrics() {
  const box = document.getElementById('metricListWrap');
  if (!box) return;
  if (!metricRows.length) {
    box.innerHTML = '<div class="hint">（暂无指标 —— 点「🔄 同步内置指标」生成内置指标，或「➕ 新建指标」自定义）</div>';
    return;
  }
  let html = '<div class="table-wrap"><table class="auto-fit"><thead><tr><th>状态</th><th>分类</th><th>metric_id</th>'
    + '<th>名称</th><th>源表</th><th>值列/表达式</th><th>聚合</th><th>单位</th><th>默认分组</th>'
    + '<th>说明</th><th style="width:210px">操作</th></tr></thead><tbody>';
  metricRows.forEach(m => {
    const val = m.value_expr || m.value_col || '-';
    html += '<tr>'
      + '<td><span class="badge ' + (m.enabled ? 'badge-online' : 'badge-offline') + '" style="font-size:10px;padding:1px 6px">'
      + (m.enabled ? '启用' : '停用') + '</span></td>'
      + '<td style="font-size:12px">' + escHtml(m.category || '') + (m.builtin ? ' <span style="color:#3498db;font-size:10px">内置</span>' : '') + '</td>'
      + '<td><code>' + escHtml(m.metric_id) + '</code></td>'
      + '<td>' + escHtml(m.name || '') + '</td>'
      + '<td><code style="font-size:11px">' + escHtml(m.source_table || '') + '</code></td>'
      + '<td style="font-size:12px;color:var(--text2)">' + escHtml(val) + '</td>'
      + '<td style="font-size:12px">' + escHtml(m.agg || '') + '</td>'
      + '<td style="font-size:12px">' + escHtml(m.unit || '') + '</td>'
      + '<td style="font-size:12px">' + escHtml(m.group_by || '') + '</td>'
      + '<td style="color:var(--text2);font-size:12px">' + escHtml(m.remark || '') + '</td>'
      + '<td style="white-space:nowrap">'
      + '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="editMetric(\'' + escJsAttr(m.metric_id) + '\')">✎ 编辑</button> '
      + '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="toggleMetric(\'' + escJsAttr(m.metric_id) + '\','
      + (m.enabled ? 0 : 1) + ')">' + (m.enabled ? '⏸ 停用' : '▶ 启用') + '</button> '
      + '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="copyMetric(\'' + escJsAttr(m.metric_id) + '\')">⧉ 复制</button> '
      + (m.builtin ? '' : '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="deleteMetric(\'' + escJsAttr(m.metric_id)
        + '\')">🗑 删除</button>')
      + '</td></tr>';
  });
  html += '</tbody></table></div>';
  box.innerHTML = html;
}

async function syncMetrics(reset) {
  const tip = reset ? '将按最新定义覆盖所有内置指标的参数，继续？' : '将补齐缺失的内置指标（不覆盖已有改动），继续？';
  if (!await HdsDialog.confirm(tip)) return;
  try {
    const r = await fetch(METRICS_SYNC_API, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reset: !!reset }),
    });
    const j = await r.json();
    if (!j.success) { HdsDialog.alert('同步失败：' + (j.error || '未知错误')); return; }
    apiMetricsLoaded = false;
    loadMetrics();
  } catch (e) { HdsDialog.alert('同步失败：' + e); }
}

function _metricModalCleanup() {
  const w1 = document.getElementById('metricEditWrap');
  const w2 = document.getElementById('metricTestWrap');
  if (w1) w1.style.display = 'none';
  if (w2) w2.style.display = 'none';
  const tr = document.getElementById('metricTestResult');
  if (tr) tr.innerHTML = '';
  const b = document.getElementById('metricCreateToggle');
  if (b) b.textContent = '➕ 新建指标';
}
function _openMetricModal() {
  const w1 = document.getElementById('metricEditWrap');
  const w2 = document.getElementById('metricTestWrap');
  if (!w1) return;
  w1.style.display = '';
  if (w2) w2.style.display = '';
  const titleEl = document.getElementById('metricEditTitle');
  const b = document.getElementById('metricCreateToggle');
  if (b) b.textContent = '✕ 收起添加';
  HdsModal.open({
    titleEl: titleEl, width: 920, nodes: w2 ? [w1, w2] : [w1],
    onClose: _metricModalCleanup,
  });
}
function newMetric() {
  metricEditId = '';
  document.getElementById('metricEditTitle').textContent = '新建指标';
  document.getElementById('metricEditHint').textContent = '';
  ['mMetricId', 'mName', 'mValueExpr', 'mFilters', 'mUnit', 'mIcon', 'mRemark'].forEach(id => {
    document.getElementById(id).value = '';
  });
  document.getElementById('mMetricId').disabled = false;
  document.getElementById('mSort').value = 100;
  document.getElementById('mEnabled').checked = true;
  document.getElementById('mAgg').value = 'avg';
  document.getElementById('mGroupBy').value = 'day';
  onMetricGroupChange();
  if (!metricSchema.length) { loadMetricSchema().then(() => { fillMetricTables(); }); }
  else { fillMetricTables(); }
  _openMetricModal();
  document.getElementById('mTable').focus();
}

function editMetric(id) {
  const m = metricRows.find(x => x.metric_id === id);
  if (!m) return;
  metricEditId = id;
  document.getElementById('metricEditTitle').textContent = '编辑指标：' + id + (m.builtin ? '（内置，不可删除）' : '');
  document.getElementById('metricEditHint').textContent = '';
  _openMetricModal();
  document.getElementById('mMetricId').value = m.metric_id || '';
  document.getElementById('mMetricId').disabled = true;   // 编辑时不允许改 ID
  document.getElementById('mName').value = m.name || '';
  document.getElementById('mValueExpr').value = m.value_expr || '';
  document.getElementById('mFilters').value = m.filters_text || '';
  document.getElementById('mUnit').value = m.unit || '';
  document.getElementById('mIcon').value = m.icon || '';
  document.getElementById('mRemark').value = m.remark || '';
  document.getElementById('mSort').value = m.sort_order || 100;
  document.getElementById('mEnabled').checked = !!m.enabled;
  document.getElementById('mAgg').value = m.agg || 'avg';
  document.getElementById('mGroupBy').value = m.group_by || 'day';
  onMetricGroupChange();
  const apply = () => {
    document.getElementById('mTable').value = m.source_table || '';
    onMetricTableChange();
    document.getElementById('mValueCol').value = m.value_col || '';
    document.getElementById('mGroupCol').value = m.group_col || '';
    document.getElementById('mCategory').value = m.category || 'custom';
  };
  if (!metricSchema.length) { loadMetricSchema().then(apply); } else { apply(); }
}

async function copyMetric(id) {
  const m = metricRows.find(x => x.metric_id === id);
  if (!m) return;
  const nid = await HdsDialog.prompt('复制为新的 metric_id（小写字母/数字/下划线）：', m.metric_id + '_copy');
  if (!nid) return;
  fetch(METRICS_API, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...m, metric_id: nid.trim(), builtin: 0 }),
  }).then(r => r.json()).then(async j => {
    if (!j.success) { HdsDialog.alert('复制失败：' + (j.error || '')); return; }
    apiMetricsLoaded = false;
    loadMetrics();
  }).catch(async e => HdsDialog.alert('复制失败：' + e));
}

function closeMetricEdit() {
  const w1 = document.getElementById('metricEditWrap');
  if (w1 && HdsModal.hasNode(w1)) { HdsModal.close(); return; }
  _metricModalCleanup();
}

function buildMetricPayload() {
  const filtersRaw = (document.getElementById('mFilters').value || '').trim();
  let filters = {};
  if (filtersRaw) {
    try { filters = JSON.parse(filtersRaw); } catch (e) { throw new Error('默认过滤需为合法 JSON'); }
    if (!filters || typeof filters !== 'object' || Array.isArray(filters)) {
      throw new Error('默认过滤需为 JSON 对象，如 {"off_time": ""}');
    }
  }
  return {
    metric_id: (document.getElementById('mMetricId').value || '').trim(),
    name: (document.getElementById('mName').value || '').trim(),
    category: document.getElementById('mCategory').value || 'custom',
    source_table: document.getElementById('mTable').value || '',
    value_col: document.getElementById('mValueCol').value || '',
    value_expr: (document.getElementById('mValueExpr').value || '').trim(),
    agg: document.getElementById('mAgg').value || 'avg',
    unit: (document.getElementById('mUnit').value || '').trim(),
    icon: (document.getElementById('mIcon').value || '').trim(),
    group_by: document.getElementById('mGroupBy').value || 'day',
    group_col: document.getElementById('mGroupCol').value || '',
    filters: filters,
    sort_order: parseInt(document.getElementById('mSort').value || '100', 10) || 100,
    remark: (document.getElementById('mRemark').value || '').trim(),
    enabled: document.getElementById('mEnabled').checked ? 1 : 0,
  };
}

async function saveMetric() {
  let payload;
  try { payload = buildMetricPayload(); } catch (e) { HdsDialog.alert(e.message); return; }
  if (!payload.metric_id) { HdsDialog.alert('请填写 metric_id'); return; }
  try {
    const r = await fetch(METRICS_API, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const j = await r.json();
    if (!j.success) { HdsDialog.alert('保存失败：' + (j.error || '')); return; }
    document.getElementById('metricEditHint').textContent = '已保存 ' + payload.metric_id;
    metricEditId = payload.metric_id;
    apiMetricsLoaded = false;   // 让 API 工具的指标下拉下次自动重拉
    loadMetrics();
  } catch (e) { HdsDialog.alert('保存失败：' + e); }
}

async function toggleMetric(id, enabled) {
  const m = metricRows.find(x => x.metric_id === id);
  if (!m) return;
  try {
    const r = await fetch(METRICS_API, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...m, enabled: enabled ? 1 : 0 }),
    });
    const j = await r.json();
    if (!j.success) { HdsDialog.alert('操作失败：' + (j.error || '')); return; }
    apiMetricsLoaded = false;
    loadMetrics();
  } catch (e) { HdsDialog.alert('操作失败：' + e); }
}

async function deleteMetric(id) {
  if (!await HdsDialog.confirm('确认删除指标 ' + id + '？')) return;
  try {
    const r = await fetch(METRICS_API + '?metric_id=' + encodeURIComponent(id), {
      method: 'DELETE', credentials: 'same-origin',
    });
    const j = await r.json();
    if (!j.success) { HdsDialog.alert('删除失败：' + (j.error || '')); return; }
    if (metricEditId === id) closeMetricEdit();
    apiMetricsLoaded = false;
    loadMetrics();
  } catch (e) { HdsDialog.alert('删除失败：' + e); }
}

async function runMetricTest() {
  let payload;
  try { payload = buildMetricPayload(); } catch (e) { HdsDialog.alert(e.message); return; }
  const body = { metric: payload };
  const mode = (document.getElementById('mtMode') || {}).value || '';
  if (mode === 'days') body.days = parseInt(document.getElementById('mtDays').value || '7', 10) || 7;
  else if (mode === 'range') {
    body.start = (document.getElementById('mtStart').value || '').trim();
    body.end = (document.getElementById('mtEnd').value || '').trim();
  } else if (mode) body[mode] = (document.getElementById('mtSingle').value || '').trim();
  body.entities = (document.getElementById('mtEntities').value || '')
    .replace(/，/g, ',').split(',').map(s => s.trim()).filter(s => s);
  body.group_by = (document.getElementById('mtGroupBy').value || '').trim();
  body.agg = (document.getElementById('mtAgg').value || '').trim();
  body.limit = parseInt(document.getElementById('mtLimit').value || '0', 10) || 0;

  const hint = document.getElementById('metricTestHint');
  const box = document.getElementById('metricTestResult');
  hint.textContent = '执行中...';
  try {
    const r = await fetch(METRICS_TEST_API, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const j = await r.json();
    if (!j.success) { hint.textContent = ''; box.innerHTML = '<div class="hint" style="color:#c0392b">'
      + escHtml(j.error || '执行失败') + '</div>'; return; }
    renderMetricTestResult(j.result);
    hint.textContent = '完成';
  } catch (e) {
    hint.textContent = '';
    box.innerHTML = '<div class="hint" style="color:#c0392b">' + escHtml(String(e)) + '</div>';
  }
}

function renderMetricTestResult(res) {
  const box = document.getElementById('metricTestResult');
  const s = res.summary || {};
  const rows = res.rows || [];
  let html = '<div class="hint">'
    + '范围 <b>' + escHtml(res.range || '-') + '</b> · 分组 <code>' + escHtml(res.group_by || '-')
    + '</code> · 聚合 <code>' + escHtml(res.agg || '-') + '</code> · 原始记录 <b>' + (res.row_count || 0)
    + '</b> 条 · 结果 <b>' + (res.count || 0) + '</b> 行'
    + (res.unit ? ' · 单位 ' + escHtml(res.unit) : '')
    + ' · 合计 ' + (s.value !== undefined ? s.value : '-')
    + ' / 均值 ' + (s.avg !== undefined ? s.avg : '-')
    + ' / 最小 ' + (s.min !== undefined ? s.min : '-')
    + ' / 最大 ' + (s.max !== undefined ? s.max : '-')
    + '</div>';
  if (res.sql) {
    html += '<div style="margin:6px 0"><code style="word-break:break-all;color:var(--text2)">'
      + escHtml(res.sql) + '</code></div>';
  }
  if (!rows.length) {
    html += '<div class="hint">（该条件下没有数据）</div>';
  } else {
    const extra = Object.keys(rows[0]).filter(k => ['key', 'value', 'count'].indexOf(k) < 0);
    html += '<div class="table-wrap"><table><thead><tr><th>分组键</th>'
      + extra.map(k => '<th>' + escHtml(k) + '</th>').join('')
      + '<th>值</th><th>样本数</th></tr></thead><tbody>';
    rows.forEach(r => {
      html += '<tr><td><code>' + escHtml(r.key === '' ? '(整体)' : r.key) + '</code></td>'
        + extra.map(k => '<td>' + escHtml(r[k] || '') + '</td>').join('')
        + '<td>' + escHtml(r.value === null || r.value === undefined ? '-' : r.value) + '</td>'
        + '<td>' + escHtml(r.count) + '</td></tr>';
    });
    html += '</tbody></table></div>';
  }
  box.innerHTML = html;
  if (typeof enhanceTableWrapTables === 'function') enhanceTableWrapTables(box);
}

// API 工具子选项卡：gen=API 地址生成器，routes=自定义路由管理
function switchApiSubTab(name) {
  document.querySelectorAll('.api-sub-tab-btn').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('.api-sub-panel').forEach(p => p.classList.remove('active'));
  const btn = document.querySelector(`.api-sub-tab-btn[onclick*="'${name}'"]`);
  if (btn) btn.classList.add('active');
  const panel = document.getElementById('apisub-' + name);
  if (panel) panel.classList.add('active');
  // 切换到路由管理时刷新列表
  if (name === 'routes' && typeof loadCustomRoutes === 'function') {
    loadCustomRoutes();
  }
  // 切回地址生成器时刷新「实体→网络」分组（新增/删除目标后无需重载页面）
  if (name === 'gen' && typeof pushLoadIntoApi === 'function') {
    pushLoadIntoApi();
  }
  if (name === 'builder' && typeof builderTabOpen === 'function') {
    builderTabOpen();
  }
  // 切到「接口管理（新接口）」时刷新列表
  if (name === 'ext' && typeof extTabOpen === 'function') {
    extTabOpen();
  }
  // 「密钥与授权」子页：进出都复位权限解锁态，进入时刷新 Key 列表与权限矩阵
  if (typeof permResetUnlock === 'function') permResetUnlock();
  if (name === 'keys') {
    if (typeof loadApiKeys === 'function') loadApiKeys();
    if (typeof loadPermMatrix === 'function') loadPermMatrix();
  }
}

async function loadAttrTypes() {
  const listDiv = document.getElementById('attrTypesList');
  listDiv.innerHTML = '<div class="loading">加载中...</div>';

  try {
    const resp = await fetch(ATTR_TYPES_API + '?noCache=1');
    const json = await resp.json();
    if (!json.success) { listDiv.innerHTML = '<div class="empty">加载失败: ' + escHtml(json.error) + '</div>'; return; }
    const allTypes = json.data || [];
    const types = allTypes.filter(t => String(t.mode || '') !== 'comm');
    setSubTabBadge('attr', types.length);
    setSubTabBadge('comm', allTypes.length - types.length);
    const headHtml = '<div class="eg-head"><h3>📊 属性提取</h3>' +
      '<div class="eg-head-actions">' +
      '<button id="attrEnableBtn" class="btn-green" onclick="toggleAttrEnabled()" title="停用后不再定时/事件自动采集；手动「⚡ 触发」仍可用">⏸ 停用自动采集</button>' +
      '<button class="btn-accent" onclick="manualTriggerAttrAll()" title="立即触发全部属性类型采集" style="background:var(--orange);border-color:var(--orange)">⚡ 触发全部</button>' +
      '<button class="btn-green" onclick="openAttrCreateModal(\'attr\')">➕ 添加属性提取配置</button>' +
      '</div></div>' +
      '<div class="hint" style="margin-top:6px;line-height:1.7' + (types.length ? '' : ';display:none') + '">' +
      '按实体属性字段定时 / 事件采集（字段快照 · 列表展开 · 混合模式；通讯数据采集中通讯类型），写入独立 <code>attr_*</code> 表。' +
      '<span id="attrEnableInfo"></span> <span id="attrTriggerInfo"></span></div>';
    if (types.length === 0) {
      listDiv.innerHTML = '<div class="section">' + headHtml + '<div class="empty">暂无属性提取配置</div></div>';
      loadAttrSwitchState();
      return;
    }

    let html = '<div class="section">' + headHtml;
    html += '<div class="table-wrap"><table><thead><tr>';
    html += '<th>采集实体</th><th>类型名</th><th>模式</th><th>更新方式</th><th>数组路径</th><th>唯一键</th><th>对比</th><th>字段数</th><th>实体数</th><th>实体状态</th><th>本次更新</th><th>上次更新</th><th>操作</th>';
    html += '</tr></thead><tbody>';

    // 收集所有 entity_id 并批量获取状态
    const allEntityIds = [];
    types.forEach(t => { if (t.entity_ids) allEntityIds.push(...t.entity_ids); });
    const stateMap = await fetchBatchStates(allEntityIds);

    types.forEach(t => {
      const fm = typeof t.field_mapping === 'object' ? t.field_mapping : {};
      const fieldCount = Object.keys(fm).length;
      // 聚合该类型下所有实体的状态
      const eids = t.entity_ids || [];
      let statusHtml = '<span style="color:var(--text2);font-size:11px">-</span>';
      if (eids.length > 0) {
        statusHtml = eids.map(eid => {
          const s = stateMap[eid] || {};
          return statusBadge(s.status, s.state);
        }).join(' ');
      }
      let updMethod = attrCollectMethodLabel(t.collect_mode, t.collect_interval, t.collect_time, t.collect_weekdays, t.collect_on_start);
      html += '<tr>';
      html += '<td style="white-space:normal;overflow:visible;text-overflow:clip;max-width:360px;font-size:11px;line-height:1.7">'
        + (eids.length
          ? '<div class="entity-id-stack">' + eids.map(id => '<code style="font-size:11px;word-break:break-all">' + escHtml(id) + '</code>').join('') + '</div>'
          : '<span style="color:var(--text2)">-</span>')
        + '</td>';
      html += '<td><strong>' + escHtml(t.type_name) + '</strong></td>';
      const modeLabel = (t.mode === 'comm') ? '通讯数据'
        : (t.mode === 'list' ? '列表展开' : (t.mode === 'multi' ? '混合模式' : '字段快照'));
      html += '<td>' + modeLabel + '</td>';
      html += '<td>' + updMethod + '</td>';
      html += '<td>' + escHtml(t.array_path || '-') + '</td>';
      html += '<td>' + escHtml(t.key_field || '-') + '</td>';
      html += '<td>' + (t.compare_limit || 30) + '</td>';
      const ef = typeof t.extra_fields === 'object' ? t.extra_fields : {};
      const efCount = Object.keys(ef).length;
      html += '<td>' + fieldCount + (efCount > 0 ? '<span style="color:var(--orange);font-size:11px"> +' + efCount + '附加</span>' : '') + '</td>';
      html += '<td>' + (t.entity_count || 0) + '</td>';
      html += '<td>' + statusHtml + '</td>';
      html += '<td style="color:var(--green);font-weight:500">' + (t.last_trigger_count > 0 ? '+' + t.last_trigger_count + ' 条' : '<span style="color:var(--text2)">-</span>') + '</td>';
      html += '<td style="font-size:12px;color:var(--text2)" title="配置更新于 ' + escAttr(t.updated_at || '-') + '">' + fmtTime(t.last_trigger_time || t.last_data_time) + '</td>';
      html += '<td><button onclick="manualTriggerAttrById(\'' + escJsAttr(t.type_name) + '\', this)" style="background:var(--green);color:#fff;border:none;padding:3px 10px;border-radius:4px;cursor:pointer;font-size:11px">⚡ 触发</button>' +
          ' <button onclick="openAttrEditModal(\'' + escJsAttr(t.type_name) + '\')" style="background:#2980b9;color:#fff;border:none;padding:3px 10px;border-radius:4px;cursor:pointer;font-size:11px">✏️ 修改</button>' +
          ' <button class="btn-del" onclick="deleteAttrType(\'' + escJsAttr(t.type_name) + '\')">删除</button></td>';
      html += '</tr>';
    });

    html += '</tbody></table></div></div>';
    listDiv.innerHTML = html;
    loadAttrSwitchState();
  } catch(e) { listDiv.innerHTML = '<div class="empty">请求失败: ' + escHtml(String(e)) + '</div>'; }
}

// ==============================
//  通讯数据（按类型展示实体 + POST 数据源）
// ==============================
let commTypesCache = [];
let commTokensCache = [];

let commExpandedType = '';
let commTokenFormOpenType = '';
let commStateMap = {};

async function loadCommData() {
  const box = document.getElementById('commTypesList');
  if (!box) return;
  box.innerHTML = '<div class="loading">加载中...</div>';
  let types = [];
  let tokens = [];
  try {
    const [tr, kr] = await Promise.all([
      // 必须直连原接口取实时完整数据（首屏聚合的 attr_types 是精简缓存，
      // 缺 entity_ids/collect_time 且不会随配置保存刷新）
      fetch(ATTR_TYPES_API + '?noCache=1').then(r => r.json()),
      // 首屏聚合的 comm_tokens 已脱敏（***），配置面板必须用真实 token
      fetch('/api/ha_data_store/comm/tokens?noCache=1').then(r => r.json()),
    ]);
    const [tj, kj] = await Promise.all([tr, kr]);
    types = (tj && tj.success ? (tj.data || []) : [])
      .filter(t => String(t.mode || '') === 'comm');
    tokens = (kj && kj.success ? (kj.tokens || []) : []);
  } catch (e) {
    const _hint = document.getElementById('commTypesHint');
    if (_hint) _hint.style.display = 'none';
    box.innerHTML = '<div class="empty">加载失败: ' + escHtml(String(e)) + '</div>';
    return;
  }
  commTypesCache = types;
  commTokensCache = tokens;
  // 批量获取实体状态（与「📊 属性提取」表格同款展示）
  const allEids = [];
  types.forEach(t => { (t.entity_ids || []).forEach(e => allEids.push(e)); });
  try { commStateMap = await fetchBatchStates(allEids); } catch (e) { commStateMap = {}; }
  setSubTabBadge('comm', commTypesCache.length);
  renderCommTypes();
}

function loadCommTypes() { return loadCommData(); }


function commToggleSources(typeName) {
  commExpandedType = (commExpandedType === typeName) ? '' : typeName;
  renderCommTypes();
}

function commRowClick(ev, typeName) {
  const t = ev && ev.target;
  // 行内按钮/链接/输入控件不触发展开，交给它们自己的 onclick
  if (t && t.closest && t.closest('button, a, input, select, textarea, label')) return;
  commToggleSources(typeName);
}

function renderCommTypes() {
  const box = document.getElementById('commTypesList');
  if (!box) return;
  // 无数据时只显示 empty 提示，隐藏说明文字
  const hint = document.getElementById('commTypesHint');
  if (hint) hint.style.display = commTypesCache.length ? '' : 'none';
  if (!commTypesCache.length) {
    box.innerHTML = '<div class="empty">暂无通讯采集；点「＋ 新增采集」创建实体采集类型。</div>';
    return;
  }
  let h = '<div class="table-wrap"><table class="auto-fit comm-table"><thead><tr>'
    + '<th>采集实体</th><th>类型名</th><th>模式</th><th>更新方式</th>'
    + '<th>数组路径</th><th>唯一键</th><th>对比</th><th>字段数</th>'
    + '<th>实体数</th><th>实体状态</th><th>POST 上报</th><th>数据源</th>'
    + '<th>本次更新</th><th>上次更新</th><th class="comm-ops-head">操作</th>'
    + '</tr></thead><tbody>';
  commTypesCache.forEach(t => {
    const name = String(t.type_name || '');
    const eids = t.entity_ids || [];
    const tokens = commTokensCache.filter(x => String(x.type_name || '') === name);
    const expanded = commExpandedType === name;
    const fm = (t.field_mapping && typeof t.field_mapping === 'object') ? t.field_mapping : {};
    const fieldCount = Object.keys(fm).length;
    const ef = (t.extra_fields && typeof t.extra_fields === 'object') ? t.extra_fields : {};
    const efCount = Object.keys(ef).length;
    const enabledTokens = tokens.filter(x => Number(x.enabled || 0));
    const lastPost = tokens.reduce((m, x) => {
      const v = String(x.last_post_at || '');
      return v > m ? v : m;
    }, '');
    const persons = Array.from(new Set(tokens.map(x => String(x.person_key || '').trim()).filter(Boolean)));
    const stateHtml = eids.length
      ? '<div class="comm-status-stack">' + eids.map(eid => {
          const s = commStateMap[eid] || {};
          return statusBadge(s.status, s.state);
        }).join('') + '</div>'
      : '<span style="color:var(--text2);font-size:11px">-</span>';
    const updMethod = attrCollectMethodLabel(t.collect_mode, t.collect_interval, t.collect_time, t.collect_weekdays, t.collect_on_start);
    const triggerCnt = Number(t.last_trigger_count || 0);
    const lastTime = fmtTime(t.last_trigger_time || t.last_data_time) || '-';
    let postCell;
    if (tokens.length) {
      postCell = '<button class="btn-accent" style="font-size:11px;padding:2px 8px" title="展开查看 POST 数据源详情" '
        + 'onclick="commToggleSources(\'' + escJsAttr(name) + '\')">'
        + 'POST ' + tokens.length + '（启用 ' + enabledTokens.length + '）' + (expanded ? ' ▲' : ' ▼')
        + '</button>'
        + (persons.length
            ? '<div class="comm-detail-hint" style="margin-top:3px">归属人：' + escHtml(persons.join('、')) + '</div>'
            : '')
        + '<div class="comm-detail-hint" style="margin-top:2px">最近上报：'
        + escHtml(lastPost ? fmtTime(lastPost) : '未上报') + '</div>';
    } else {
      postCell = '<span class="comm-detail-hint">无 POST</span>';
    }
    h += '<tr data-comm-type="' + escAttr(name) + '" style="cursor:pointer" '
      + 'onclick="commRowClick(event, \'' + escJsAttr(name) + '\')">'
      + '<td style="white-space:normal;overflow:visible;text-overflow:clip;max-width:320px;font-size:11px;line-height:1.7">'
      + (eids.length
          ? '<div class="entity-id-stack">' + eids.map(id => '<code style="font-size:11px;word-break:break-all">' + escHtml(id) + '</code>').join('') + '</div>'
          : '<span style="color:var(--text2)">-</span>')
      + '</td>'
      + '<td><strong>' + escHtml(name) + '</strong></td>'
      + '<td>通讯数据</td>'
      + '<td>' + escHtml(updMethod) + '</td>'
      + '<td>' + escHtml(t.array_path || '-') + '</td>'
      + '<td>' + escHtml(t.key_field || '-') + '</td>'
      + '<td>' + (t.compare_limit || 30) + '</td>'
      + '<td>' + fieldCount + (efCount > 0 ? '<span style="color:var(--orange);font-size:11px"> +' + efCount + '附加</span>' : '') + '</td>'
      + '<td>' + (t.entity_count || eids.length || 0) + '</td>'
      + '<td>' + stateHtml + '</td>'
      + '<td>' + postCell + '</td>'
      + '<td><button class="btn-accent" style="font-size:11px;padding:2px 8px" '
      + 'title="展开后显示：实体采集 + POST 上报" '
      + 'onclick="commToggleSources(\'' + escJsAttr(name) + '\')">'
      + '实体 ' + eids.length + ' · POST ' + tokens.length + (expanded ? ' ▲' : ' ▼')
      + '</button>'
      + '<div class="comm-detail-hint" style="margin-top:3px;white-space:normal">'
      + (expanded ? '点击收起数据源' : '点击展开查看多个数据源')
      + '</div></td>'
      + '<td style="color:var(--green);font-weight:500">'
      + (triggerCnt > 0 ? '+' + triggerCnt + ' 条' : '<span style="color:var(--text2)">-</span>') + '</td>'
      + '<td style="font-size:12px;color:var(--text2)" title="配置更新于 ' + escAttr(t.updated_at || '-') + '">' + escHtml(lastTime) + '</td>'
      + '<td class="comm-ops-cell"><div class="comm-ops">'
      + '<button class="comm-op comm-op-trigger" onclick="manualTriggerAttrById(\'' + escJsAttr(name) + '\', this)">⚡ 触发</button>'
      + '<button class="comm-op comm-op-edit" onclick="openAttrEditModal(\'' + escJsAttr(name) + '\')">✏️ 修改</button>'
      + '<button class="comm-op comm-op-del" onclick="deleteAttrType(\'' + escJsAttr(name) + '\')">删除</button>'
      + '</div></td></tr>';
    if (expanded) {
      h += '<tr class="comm-detail-row"><td colspan="15" class="comm-detail-cell">'
        + '<div class="comm-src-stack">'
        + '<div class="comm-src-card">'
        + '<div class="comm-src-title">实体采集 <span class="comm-detail-hint">'
        + eids.length + ' 个</span>'
        + '<button class="btn-accent" style="font-size:11px;padding:2px 8px;margin-left:auto" '
        + 'onclick="openAttrEditModal(\'' + escJsAttr(name) + '\')">编辑实体 / 字段映射</button>'
        + '</div>'
        + '<div style="font-size:12px;line-height:1.9">'
        + (eids.length
            ? eids.map(e => '<code style="font-size:11px">' + escHtml(e) + '</code>').join(' ')
            : '<span class="hint">暂无实体</span>')
        + '</div>'
        + '</div>'
        + '<div class="comm-src-card">'
        + '<div class="comm-src-title">POST 上报 <span class="comm-detail-hint">'
        + tokens.length + ' 个</span>'
        + '<button class="btn-green" style="font-size:11px;padding:2px 8px;margin-left:auto" '
        + 'onclick="commOpenTokenForm(\'' + escJsAttr(name) + '\')">'
        + (commTokenFormOpenType === name ? '✕ 取消' : '＋ 新建 POST') + '</button>'
        + '</div>'
        + '<div>';
      if (!tokens.length) {
        h += '<span class="hint">暂无 POST token</span>';
      } else {
        tokens.forEach(x => {
          const id = Number(x.id);
          const token = String(x.token || '');
          const url = commIngestUrl(token);
          h += '<div class="comm-token-row">'
            + '<div class="comm-token-meta">'
            + '<b>' + escHtml(x.person_key || '') + '</b>'
            + '<span class="hint">' + escHtml(x.my_number || '-') + '</span>'
            + '<code style="font-size:11px" title="' + escAttr(token) + '">' + escHtml(token.substring(0, 10)) + '…</code>'
            + '<span class="hint">' + escHtml(x.last_post_at || '未上报') + '</span>'
            + '<span class="badge ' + (x.enabled ? 'badge-online' : 'badge-offline') + '">' + (x.enabled ? '启用' : '停用') + '</span>'
            + '</div>'
            + '<div class="comm-token-actions">'
            + '<button class="btn-accent" style="font-size:11px;padding:2px 8px" onclick="commCopy(\'' + escJsAttr(url) + '\')">复制地址</button>'
            + '<button class="btn-accent" style="font-size:11px;padding:2px 8px" onclick="commCopy(\'' + escJsAttr(token) + '\')">复制 token</button>'
            + '<button class="btn-accent" style="font-size:11px;padding:2px 8px" onclick="commRotateToken(' + id + ')">重置</button>'
            + '<button class="btn-accent" style="font-size:11px;padding:2px 8px" onclick="commToggleToken(' + id + ',' + (x.enabled ? 'false' : 'true') + ')">' + (x.enabled ? '停用' : '启用') + '</button>'
            + '<button class="btn-del" style="font-size:11px;padding:2px 8px" onclick="commDeleteToken(' + id + ')">删除</button>'
            + '</div></div>';
        });
      }
      h += '</div>';
      if (commTokenFormOpenType === name) {
        h += '<div class="comm-token-form">'
          + '<div class="comm-token-form-head">'
          + '<span>新建 POST 数据源</span>'
          + '<span class="comm-detail-hint">写入 <code>attr_' + escHtml(name) + '</code>（固定）</span>'
          + '</div>'
          + '<div class="comm-token-form-grid">'
          + '<label>归属人 person_key<input id="commTokenPerson" value="pobaby"></label>'
          + '<label>本机号码（可选）<input id="commTokenMyNumber" placeholder="133..."></label>'
          + '<label>名称<input id="commTokenName" placeholder="通讯 POST 上报"></label>'
          + '</div>'
          + '<div class="comm-token-form-target">token 只写入当前类型的表 <code>attr_' + escHtml(name) + '</code>，不可更改。</div>'
          + '<div class="comm-token-form-actions">'
          + '<button class="btn-green" onclick="commCreateToken(\'' + escJsAttr(name) + '\')">创建 POST</button>'
          + '<button class="btn-accent" onclick="commCloseTokenForm()">取消</button>'
          + '</div>'
          + '</div>';
      }
      h += '</div></div></td></tr>';
    }
  });
  h += '</tbody></table></div>';
  box.innerHTML = h;
}

// 属性提取 / 通讯数据「新增配置」统一走弹窗（同一个表单，按 context 切换标题与可选模式）
function openAttrCreateModal(context) {
  const ctx = context === 'comm' ? 'comm' : 'attr';
  _moveAttrCreateForm(ctx);
  if (typeof cancelAttrConfig === 'function') cancelAttrConfig();
  const form = document.getElementById('attrCreateForm');
  if (!form) return;
  const titleEl = document.getElementById('attrCreateTitle');
  const modalTitle = ctx === 'comm' ? '添加通讯数据采集' : '添加属性提取配置';
  if (typeof HdsModal !== 'undefined' && HdsModal) {
    form.style.display = '';
    HdsModal.open({
      titleEl: titleEl,
      title: modalTitle,
      width: 940,
      nodes: [form],
      focusId: 'attrEntityId',
    });
    return;
  }
  const host = ctx === 'comm'
    ? document.getElementById('commCreateHost')
    : document.getElementById('sub-attr');
  if (host) {
    host.style.display = '';
    if (form.parentNode !== host) host.appendChild(form);
  }
  form.style.display = '';
  if (form.scrollIntoView) {
    try { form.scrollIntoView({ block: 'start', behavior: 'smooth' }); } catch (e) { /* ignore */ }
  }
}

function commOpenCreateForm() {
  if (typeof openAttrCreateModal === 'function') { openAttrCreateModal('comm'); return; }
  _moveAttrCreateForm('comm');
  if (typeof cancelAttrConfig === 'function') cancelAttrConfig();
  const host = document.getElementById('commCreateHost');
  if (host) host.style.display = '';
  const form = document.getElementById('attrCreateForm');
  if (form && form.scrollIntoView) {
    try { form.scrollIntoView({ block: 'start', behavior: 'smooth' }); } catch (e) { /* ignore */ }
  }
}

function commOpenTokenForm(typeName) {
  if (commTokenFormOpenType === typeName) { commCloseTokenForm(); return; }
  commTokenFormOpenType = typeName;
  commExpandedType = typeName;
  renderCommTypes();
}

function commCloseTokenForm() {
  if (!commTokenFormOpenType) return;
  commTokenFormOpenType = '';
  renderCommTypes();
}

function commIngestUrl(token) {
  // 展示/复制的上报地址不嵌入当前页面 Key：避免直接复制后绕过 Key 权限配置
  return location.origin + '/api/ha_data_store/comm/ingest/' + encodeURIComponent(token)
    + '?key=<你的key>';
}

function commCopy(text) {
  const value = String(text || '');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(value).then(
      () => showToast('已复制', true),
      () => showToast('复制失败', false)
    );
    return;
  }
  const ta = document.createElement('textarea');
  ta.value = value;
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand('copy'); showToast('已复制', true); }
  catch (e) { showToast('复制失败', false); }
  ta.remove();
}

async function commCreateToken(boundType) {
  const person = String((document.getElementById('commTokenPerson') || {}).value || '').trim() || 'pobaby';
  const typeName = String(boundType || '').trim();
  const myNumber = String((document.getElementById('commTokenMyNumber') || {}).value || '').trim();
  const name = String((document.getElementById('commTokenName') || {}).value || '').trim();
  if (!typeName || !commTypesCache.some(t => String(t.type_name || '') === typeName)) {
    showToast('目标表无效，请重新打开该类型的 POST 新建', false);
    return;
  }
  try {
    const resp = await fetch('/api/ha_data_store/comm/tokens', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'create', person_key: person, type_name: typeName, my_number: myNumber, name: name }),
    });
    const json = await resp.json();
    if (!json.success) { showToast(json.error || '创建失败', false); return; }
    showToast('POST 数据源已创建', true);
    commTokenFormOpenType = '';
    commExpandedType = typeName;
    await loadCommData();
  } catch (e) {
    showToast('创建失败：' + e, false);
  }
}

async function commRotateToken(id) {
  if (!await HdsDialog.confirm('重置这个 token？旧地址会立即失效。')) return;
  await commTokenAction('rotate', id, {});
}

async function commToggleToken(id, enabled) {
  await commTokenAction('toggle', id, { enabled: !!enabled });
}

async function commDeleteToken(id) {
  if (!await HdsDialog.confirm('删除这个 POST token？')) return;
  await commTokenAction('delete', id, {});
}

async function commTokenAction(action, id, extra) {
  try {
    const body = Object.assign({ action: action, id: id }, extra || {});
    const resp = await fetch('/api/ha_data_store/comm/tokens', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const json = await resp.json();
    if (!json.success) { showToast(json.error || '操作失败', false); return; }
    showToast('已更新', true);
    await loadCommData();
  } catch (e) {
    showToast('操作失败：' + e, false);
  }
}

// 属性提取总开关：停用只跳过自动采集（定时/事件），手动触发仍可用
let attrEnabledCache = null;

async function loadAttrSwitchState() {
  const btn = document.getElementById('attrEnableBtn');
  if (!btn) return;
  try {
    const resp = await fetch('/api/ha_data_store/attr_switch');
    const json = await resp.json();
    attrEnabledCache = json.success ? !!json.enabled : null;
  } catch (e) {
    attrEnabledCache = null;
  }
  renderAttrSwitchState();
}

function renderAttrSwitchState() {
  const btn = document.getElementById('attrEnableBtn');
  const info = document.getElementById('attrEnableInfo');
  if (!btn) return;
  if (attrEnabledCache === null) {
    btn.textContent = '⚙ 状态未知';
    btn.style.background = 'var(--text2)';
    btn.style.borderColor = 'var(--text2)';
    if (info) info.textContent = '';
    return;
  }
  if (attrEnabledCache) {
    btn.textContent = '⏸ 停用自动采集';
    btn.style.background = 'var(--green)';
    btn.style.borderColor = 'var(--green)';
    if (info) info.textContent = '自动采集运行中';
  } else {
    btn.textContent = '▶️ 启用自动采集';
    btn.style.background = 'var(--orange)';
    btn.style.borderColor = 'var(--orange)';
    if (info) info.textContent = '已停用：不再定时/事件采集';
  }
}

async function toggleAttrEnabled() {
  const btn = document.getElementById('attrEnableBtn');
  const target = !(attrEnabledCache === true);
  if (btn) { btn.disabled = true; btn.textContent = '...'; }
  try {
    const resp = await fetch('/api/ha_data_store/attr_switch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: target }),
    });
    const json = await resp.json();
    if (json.success) {
      attrEnabledCache = !!json.enabled;
      showToast(attrEnabledCache ? '属性提取已启用' : '属性提取已停用（手动触发仍可用）', true);
    } else {
      showToast('设置失败: ' + (json.error || '未知错误'), false);
    }
  } catch (e) {
    showToast('请求失败: ' + e, false);
  }
  if (btn) btn.disabled = false;
  renderAttrSwitchState();
}

async function deleteAttrType(typeName) {
  if (!await HdsDialog.confirm('确定删除属性类型 "' + typeName + '" 及其所有关联实体配置？\n（历史数据表不会被删除）')) return;
  try {
    const resp = await fetch(ATTR_CONFIG_API + '?type_name=' + encodeURIComponent(typeName), { method: 'DELETE' });
    const json = await resp.json();
    showToast(json.success ? json.message : ('删除失败: ' + json.error), json.success);
    if (json.success) { loadAttrTypes(); loadEntities(); }
  } catch(e) { showToast('请求失败: ' + e, false); }
}

// ==============================
//  📆 日积月累（daily_stats）
//  后端：daily_stats.py
//  - 列表 GET  /api/ha_data_store/daily_stats
//  - 保存 POST /api/ha_data_store/daily_stats
//  - 删除 DELETE /api/ha_data_store/daily_stats?stat_id=
//  - 历史 GET  /api/ha_data_store/daily_stats/values?stat_id=&group=day|month|year
//  - 动作 POST /api/ha_data_store/daily_stats/action {action, stat_id}
// ==============================
const DS_API = '/api/ha_data_store/daily_stats';
const DS_VALUES_API = DS_API + '/values';
const DS_ENTITIES_API = DS_API + '/entities';
const DS_ACTION_API = DS_API + '/action';
let dsRows = [];
let dsEditId = '';           // '' = 新建
let dsEntitiesLoaded = false;
let dsDetailId = '';

async function dsFetchJSON(url, opts) {
  if (!opts && typeof HdsBoot !== 'undefined') return HdsBoot.fetchJSON(url);
  try {
    const r = await fetch(url, Object.assign({ credentials: 'same-origin' }, opts || {}));
    return await r.json();
  } catch (e) {
    return { success: false, error: 'HTTP/解析失败：' + e };
  }
}

async function loadDailyStatsBadge() {
  const j = await dsFetchJSON(DS_API);
  if (j.success) setSubTabBadge('dailystats', (j.items || []).length);
}

async function dsLoadEntities(force) {
  if (dsEntitiesLoaded && !force) return;
  const j = await dsFetchJSON(DS_ENTITIES_API + '?limit=2000');
  if (!j.success) return;
  const dl = document.getElementById('dsEntityList');
  if (!dl) return;
  dl.innerHTML = (j.items || []).map(it =>
    '<option value="' + escAttr(it.entity_id) + '">' + escHtml(it.name)
    + (it.unit ? ' (' + escHtml(it.unit) + ')' : '') + '</option>').join('');
  dsEntitiesLoaded = true;
}

function dsMetricLabel(m) {
  return ({
    count: '今日次数', usage: '今日使用量',
    duration: '今日时长', state: '当前状态',
  })[m] || m || '今日次数';
}

function dsFmtDur(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  if (h > 0) return h + '时' + m + '分';
  if (m > 0) return m + '分';
  return s + '秒';
}

async function loadDailyStats() {
  const box = document.getElementById('dsListWrap');
  if (box) box.innerHTML = '<div class="hint">加载中...</div>';
  dsLoadEntities(false);
  const j = await dsFetchJSON(DS_API);
  if (!j.success) {
    if (box) box.innerHTML = '<div class="hint">加载失败：' + escHtml(j.error || '') + '</div>';
    return;
  }
  dsRows = j.items || [];
  renderDailyStats();
  setSubTabBadge('dailystats', dsRows.length);
}

function renderDailyStats() {
  const box = document.getElementById('dsListWrap');
  if (!box) return;
  if (!dsRows.length) {
    box.innerHTML = '<div class="hint">（暂无统计 —— 点「➕ 新建统计」选择要采集的实体）</div>';
    return;
  }
  let html = '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
    + '<th style="width:56px">状态</th><th style="width:22%">名称 / stat_id</th><th style="width:20%">源实体</th>'
    + '<th style="width:15%">采集配置</th><th style="width:18%">今日</th>'
    + '<th style="width:76px">月/年</th><th style="width:250px">操作</th></tr></thead><tbody>';
  dsRows.forEach(r => {
    const t = r.today || {};
    const usageSrc = (r.usage_mode === 'none') ? '无'
      : (r.usage_mode === 'power'
        ? (Number(r.usage_power_w) || 0) + ' W'
        : '<code>' + escHtml(r.usage_entity_id || '') + '</code>');
    const my = [r.opt_monthlist ? '月' : '', r.opt_yearlist ? '年' : ''].filter(Boolean).join(' / ') || '-';
    const todayCnt = (t.count || 0) + (r.open ? ' <span style="color:#27ae60">开启中</span>' : '');
    const todayUsage = (r.usage_mode === 'none') ? '-' : ((t.usage || 0) + ' ' + escHtml(r.usage_unit || ''));
    const sensorId = escHtml(r.sensor_entity_id || ('sensor.hds_ds_' + (r.stat_id || '')));
    const todayLines = ['次数 ' + todayCnt, '时长 ' + dsFmtDur(t.duration)];
    if (r.usage_mode !== 'none') todayLines.push('用量 ' + todayUsage);
    html += '<tr>'
      + '<td style="color:' + (r.enabled ? '#27ae60' : '#999') + ';white-space:nowrap">'
      + (r.enabled ? '启用' : '停用') + '</td>'
      + '<td><b>' + escHtml(r.name || '') + '</b><br>'
      + '<span class="hint"><code>' + escHtml(r.stat_id) + '</code></span></td>'
      + '<td><code style="font-size:11px;word-break:break-all">' + escHtml(r.entity_id || '') + '</code>'
      + '<br><span class="hint" style="font-size:11px">' + sensorId + '</span></td>'
      + '<td style="font-size:12px;line-height:1.6">状态：' + escHtml(dsMetricLabel(r.state_metric))
      + (r.usage_mode === 'none' ? '' : '<br><span class="hint">用量：' + usageSrc + '</span>') + '</td>'
      + '<td style="font-size:12px;line-height:1.6">' + todayLines.join('<br>') + '</td>'
      + '<td style="font-size:12px;white-space:nowrap">' + my + '</td>'
      + '<td style="white-space:nowrap">'
      + '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="dsEdit(\'' + escJsAttr(r.stat_id) + '\')">✎ 编辑</button> '
      + '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="dsShowDetail(\'' + escJsAttr(r.stat_id) + '\', \'day\')">📜 明细</button> '
      + '<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="dsClearHistory(\'' + escJsAttr(r.stat_id) + '\')">🧹 清历史</button> '
      + '<button class="btn-accent" style="font-size:11px;padding:2px 7px;background:#c0392b;border-color:#c0392b" onclick="dsDelete(\'' + escJsAttr(r.stat_id) + '\')">🗑 删除</button>'
      + '</td></tr>';
  });
  html += '</tbody></table></div>';
  html += '<div class="hint" style="margin-top:8px">「今日」为实时值；完整逐段历史点「📜 明细」查看。</div>';
  box.innerHTML = html;
}

function dsOnUsageModeChange() {
  const mode = (document.getElementById('dsUsageMode') || {}).value || 'none';
  const entWrap = document.getElementById('dsUsageEntityWrap');
  const powWrap = document.getElementById('dsUsagePowerWrap');
  if (entWrap) entWrap.style.display = (mode === 'entity') ? '' : 'none';
  if (powWrap) powWrap.style.display = (mode === 'power') ? '' : 'none';
}

function dsOnEntityInput() {
  const eid = (document.getElementById('dsEntity') || {}).value || '';
  const sid = document.getElementById('dsStatId');
  if (!sid || sid.dataset.touched === '1' || dsEditId) return;
  const obj = eid.indexOf('.') >= 0 ? eid.split('.')[1] : eid;
  sid.value = (obj || '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 40);
}

function _dsModalCleanup() {
  const wrap = document.getElementById('dsEditWrap');
  if (wrap) wrap.style.display = 'none';
  const b = document.getElementById('dsCreateToggle');
  if (b) b.textContent = '➕ 新建统计';
  dsEditId = '';
}
function _openDsModal() {
  const wrap = document.getElementById('dsEditWrap');
  if (!wrap) return;
  wrap.style.display = '';
  const titleEl = document.getElementById('dsEditTitle');
  const b = document.getElementById('dsCreateToggle');
  if (b) b.textContent = '✕ 收起添加';
  HdsModal.open({ titleEl: titleEl, width: 820, nodes: [wrap], onClose: _dsModalCleanup });
}
function dsNew() {
  dsEditId = '';
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
  set('dsEntity', ''); set('dsName', ''); set('dsIcon', 'mdi:calendar-clock');
  set('dsStatId', ''); set('dsUsageEntity', ''); set('dsUsagePower', '');
  set('dsUsageUnit', ''); set('dsUsageScale', '1');
  const sid = document.getElementById('dsStatId');
  if (sid) { sid.disabled = false; sid.dataset.touched = ''; }
  const eid = document.getElementById('dsEntity');
  if (eid) eid.disabled = false;
  document.getElementById('dsStateMetric').value = 'count';
  document.getElementById('dsUsageMode').value = 'none';
  document.getElementById('dsOptMonth').checked = false;
  document.getElementById('dsOptYear').checked = false;
  document.getElementById('dsEnabled').checked = true;
  document.getElementById('dsEditTitle').textContent = '新建统计';
  document.getElementById('dsEditHint').textContent = '';
  _openDsModal();
  dsOnUsageModeChange();
  dsLoadEntities(false);
}

function dsEdit(statId) {
  const row = dsRows.find(r => r.stat_id === statId);
  if (!row) return;
  dsEditId = statId;
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = (v === null || v === undefined) ? '' : v; };
  set('dsEntity', row.entity_id || '');
  set('dsName', row.name || '');
  set('dsIcon', row.icon || '');
  set('dsStatId', row.stat_id || '');
  set('dsStateMetric', row.state_metric || 'count');
  set('dsUsageMode', row.usage_mode || 'none');
  set('dsUsageEntity', row.usage_entity_id || '');
  set('dsUsagePower', row.usage_power_w || '');
  set('dsUsageUnit', row.usage_unit || '');
  set('dsUsageScale', row.usage_scale || 1);
  const sid = document.getElementById('dsStatId');
  if (sid) { sid.disabled = true; sid.dataset.touched = '1'; }
  const eid = document.getElementById('dsEntity');
  if (eid) eid.disabled = true;
  document.getElementById('dsOptMonth').checked = !!row.opt_monthlist;
  document.getElementById('dsOptYear').checked = !!row.opt_yearlist;
  document.getElementById('dsEnabled').checked = !!row.enabled;
  document.getElementById('dsEditTitle').textContent = '编辑统计：' + statId;
  document.getElementById('dsEditHint').textContent = '';
  _openDsModal();
  dsOnUsageModeChange();
}

function dsCloseEdit() {
  const wrap = document.getElementById('dsEditWrap');
  if (wrap && HdsModal.hasNode(wrap)) { HdsModal.close(); return; }
  _dsModalCleanup();
}

function dsBuildPayload() {
  const val = id => (document.getElementById(id) || {}).value || '';
  const chk = id => !!(document.getElementById(id) || {}).checked;
  const entityId = val('dsEntity').trim();
  if (!entityId || entityId.indexOf('.') < 0) throw new Error('请填写源实体（形如 switch.xxx）');
  const usageMode = val('dsUsageMode') || 'none';
  const stateMetric = val('dsStateMetric') || 'count';
  const payload = {
    stat_id: val('dsStatId').trim().toLowerCase(),
    entity_id: entityId,
    name: val('dsName').trim(),
    icon: val('dsIcon').trim(),
    state_metric: stateMetric,
    usage_mode: usageMode,
    usage_entity_id: val('dsUsageEntity').trim(),
    usage_unit: val('dsUsageUnit').trim(),
    usage_scale: parseFloat(val('dsUsageScale') || '1') || 1,
    opt_monthlist: chk('dsOptMonth') ? 1 : 0,
    opt_yearlist: chk('dsOptYear') ? 1 : 0,
    enabled: chk('dsEnabled') ? 1 : 0,
  };
  if (usageMode === 'entity' && payload.usage_entity_id.indexOf('.') < 0) {
    throw new Error('使用量模式为「读数实体」时必须填写用电量实体');
  }
  if (usageMode === 'power') {
    const p = parseFloat(val('dsUsagePower'));
    if (!(p > 0)) throw new Error('固定功率必须是大于 0 的数字（W）');
    payload.usage_power_w = p;
  }
  if (stateMetric === 'usage' && usageMode === 'none') {
    throw new Error('状态显示选「今日使用量」时必须配置使用量');
  }
  return payload;
}

async function dsSave() {
  let payload;
  try { payload = dsBuildPayload(); } catch (e) {
    const hint = document.getElementById('dsEditHint');
    if (hint) hint.textContent = e.message;
    return;
  }
  const hint = document.getElementById('dsEditHint');
  if (hint) hint.textContent = '保存中...';
  const j = await dsFetchJSON(DS_API, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!j.success) {
    if (hint) hint.textContent = '保存失败：' + (j.error || '');
    return;
  }
  showToast('已保存，实体已同步', true);
  dsCloseEdit();
  await loadDailyStats();
}

async function dsDelete(statId) {
  if (!await HdsDialog.confirm('确认删除统计 ' + statId + '？\n将移除实体 sensor.hds_ds_' + statId
    + '（历史数据默认保留）')) return;
  const j = await dsFetchJSON(DS_API + '?stat_id=' + encodeURIComponent(statId), { method: 'DELETE' });
  if (!j.success) { showToast('删除失败：' + (j.error || ''), false); return; }
  showToast('已删除', true);
  if (dsEditId === statId) dsCloseEdit();
  if (dsDetailId === statId) dsCloseDetail();
  await loadDailyStats();
}

async function dsClearHistory(statId) {
  if (!await HdsDialog.confirm('清空 ' + statId + ' 的全部历史会话？\n（配置与实体保留，daylist 会变空）')) return;
  const j = await dsFetchJSON(DS_ACTION_API, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'clear_history', stat_id: statId }),
  });
  if (!j.success) { showToast('清空失败：' + (j.error || ''), false); return; }
  showToast('已清空 ' + (j.removed || 0) + ' 条会话', true);
  await loadDailyStats();
}

async function dsShowDetail(statId, group) {
  dsDetailId = statId;
  const wrap = document.getElementById('dsDetailWrap');
  const title = document.getElementById('dsDetailTitle');
  const body = document.getElementById('dsDetailBody');
  if (wrap) wrap.style.display = '';
  if (title) title.textContent = statId + ' · ' + ({ day: '按日', month: '按月', year: '按年' }[group] || '按日');
  if (body) body.innerHTML = '<div class="hint">加载中...</div>';
  const j = await dsFetchJSON(DS_VALUES_API + '?stat_id=' + encodeURIComponent(statId)
    + '&group=' + encodeURIComponent(group || 'day'));
  if (!j.success) {
    if (body) body.innerHTML = '<div class="hint">加载失败：' + escHtml(j.error || '') + '</div>';
    return;
  }
  const items = j.items || [];
  if (!items.length) {
    if (body) body.innerHTML = '<div class="hint">暂无数据</div>';
    return;
  }
  let html = '<div class="table-wrap"><table><thead><tr>';
  if (group === 'day') {
    html += '<th>日期</th><th>次数</th><th>首次开启</th><th>最后关闭</th><th>时长</th><th>用量</th><th>时段</th>';
  } else {
    html += '<th>' + (group === 'month' ? '月份' : '年份') + '</th><th>天数</th><th>次数</th><th>时长</th><th>用量</th>';
  }
  html += '</tr></thead><tbody>';
  items.forEach(it => {
    if (group === 'day') {
      const sessions = (it.sessions || []).map(s =>
        (s.on || '?') + '→' + (s.off || '进行中')
        + (s.dur ? '（' + dsFmtDur(s.dur) + '）' : '')).join('，');
      html += '<tr><td><code>' + escHtml(it.date || '') + '</code></td>'
        + '<td>' + (it.count || 0) + '</td>'
        + '<td>' + escHtml(it.on || '') + '</td>'
        + '<td>' + escHtml(it.off || '') + '</td>'
        + '<td>' + dsFmtDur(it.duration) + '</td>'
        + '<td>' + (it.usage || 0) + '</td>'
        + '<td style="font-size:12px;color:var(--text2)">' + escHtml(sessions || '-') + '</td></tr>';
    } else {
      html += '<tr><td><code>' + escHtml(it[group] || '') + '</code></td>'
        + '<td>' + (it.days || 0) + '</td>'
        + '<td>' + (it.count || 0) + '</td>'
        + '<td>' + dsFmtDur(it.duration) + '</td>'
        + '<td>' + (it.usage || 0) + '</td></tr>';
    }
  });
  html += '</tbody></table></div>';
  if (body) body.innerHTML = html;
}

function dsCloseDetail() {
  const wrap = document.getElementById('dsDetailWrap');
  if (wrap) wrap.style.display = 'none';
  dsDetailId = '';
}
