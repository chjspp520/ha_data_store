// ============================================================
// db_viewer_api.js：由 db_viewer.js 拆分出的独立功能脚本（按顺序加载，共享全局作用域）
// ============================================================
// ==============================
//  填充表名/属性类型复选框
// ==============================
function populateApiTableCbs(items) {
  const container = document.getElementById('apiTableCbs');
  container.innerHTML = '';
  items.forEach(v => {
    const label = document.createElement('label');
    label.style.cssText = 'font-size:13px;display:flex;align-items:center;gap:4px;cursor:pointer';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    // 支持 {value, label} 对象格式，也兼容简单字符串
    const val = (typeof v === 'object') ? v.value : v;
    const txt = (typeof v === 'object') ? v.label : v;
    cb.value = val;
    cb.onchange = generateApiUrl;
    label.appendChild(cb);
    label.appendChild(document.createTextNode(txt));
    container.appendChild(label);
  });
}

function getSelectedApiTable() {
  const cbs = document.querySelectorAll('#apiTableCbs input[type="checkbox"]:checked');
  return Array.from(cbs).map(cb => cb.value);
}

function toggleApiTableCbs() {
  const cbs = document.querySelectorAll('#apiTableCbs input[type="checkbox"]');
  const allChecked = cbs.length > 0 && Array.from(cbs).every(c => c.checked);
  cbs.forEach(c => c.checked = !allChecked);
  generateApiUrl();
}

// 音乐媒体：隐藏所有常规表单控件
function _hideAllApiFormRows() {
  var ids = ['apiTableRow','apiAttrDailyRow','apiCategoryRow','apiMetricsRow','apiMonthRow',
    'apiRoomDataCatRow','apiYearRow','apiDateFieldRow','apiDateSingle','apiDateRange',
    'apiEleDayTableRow','apiEleMonthTableRow','apiEleYearTableRow','apiEleDayLimitRow',
    'apiEleMonthLimitRow','apiEleYearLimitRow','apiEleTranslatedFieldRow',
    'apiHealthNameRow','apiHealthTypeRow','apiMediaUserRow','apiMediaIdRow','apiMediaNameRow',
    'apiDeviceUserNameRow','apiDeviceUserDirRow',
    'apiAutoIdRow','apiAutoKeywordRow','apiAutoFuzzyRow','apiAutoStatusRow','apiAutoForceRow',
    'apiBillRow','apiPowerRow','apiInfoCenterRow','apiFileRow','apiPhRow'];
  ids.forEach(function(id) {
    var el = document.getElementById(id);
    if (el) el.style.display = 'none';
  });
  // 实体/房间/日期/分页/排序/字段等独立 div
  ['apiEntityId','apiRoom','apiDateMode','apiLimit','apiOffset','apiOrderBy','apiFields'].forEach(function(id) {
    var el = document.getElementById(id);
    if (el && el.parentNode) el.parentNode.style.display = 'none';
  });
}

// 音乐媒体：根据查询类型显示对应专用字段
function _showMediaApiRows(qt) {
  // 需要 user 的：列出播放列表
  if (qt === 'media_playlists_list') document.getElementById('apiMediaUserRow').style.display = '';
  // 需要 name 的：新建播放列表
  if (qt === 'media_playlists_create') {
    document.getElementById('apiMediaUserRow').style.display = '';
    document.getElementById('apiMediaNameRow').style.display = '';
  }
  // 需要 ID 的：详情/刷新/删除播放列表、刷新/删除歌曲、歌词、封面
  if (['media_playlist_detail','media_playlist_refresh','media_playlist_delete',
       'media_song_add','media_song_refresh','media_song_delete',
       'media_song_lyrics','media_song_cover'].indexOf(qt) !== -1) {
    document.getElementById('apiMediaIdRow').style.display = '';
    // 添加歌曲也需要 user（用于展示说明，实际只需 playlist_id）
    if (qt === 'media_song_add') document.getElementById('apiMediaUserRow').style.display = '';
  }
}

// 实体上报复合查询：添加/删除一行条件（字段 / 匹配方式 / 值 / 且或连接符）
function _addReportCondRow() {
  const list = document.getElementById('reportCondList');
  const row = document.createElement('div');
  row.className = 'rep-cond';
  row.style.margin = '3px 0';
  row.style.display = 'flex';
  row.style.alignItems = 'center';
  row.style.gap = '6px';
  row.style.flexWrap = 'wrap';
  const fields = ['entity_id','name','icon','room_name','source','rooms','entity_type','entity_device','entity_area','card_type'];
  const labels = {'entity_id':'实体ID','name':'名称','icon':'图标','room_name':'房间','source':'来源','rooms':'使用房间','entity_type':'类型','entity_device':'设备','entity_area':'区域','card_type':'卡片类型'};
  const selF = document.createElement('select');
  selF.className = 'rep-field';
  selF.style.minWidth = '130px';
  fields.forEach(f => {
    const o = document.createElement('option');
    o.value = f; o.textContent = labels[f] || f;
    selF.appendChild(o);
  });
  const selOp = document.createElement('select');
  selOp.className = 'rep-op';
  selOp.style.minWidth = '90px';
  const oE = document.createElement('option'); oE.value = 'like'; oE.textContent = '模糊 LIKE'; selOp.appendChild(oE);
  const oQ = document.createElement('option'); oQ.value = 'eq'; oQ.textContent = '精确 ='; selOp.appendChild(oQ);
  const inV = document.createElement('input');
  inV.className = 'rep-val';
  inV.type = 'text';
  inV.placeholder = '值';
  inV.style.width = '150px';
  const selC = document.createElement('select');
  selC.className = 'rep-conn';
  selC.style.minWidth = '96px';
  const oA = document.createElement('option'); oA.value = 'and'; oA.textContent = '且 AND'; selC.appendChild(oA);
  const oO = document.createElement('option'); oO.value = 'or'; oO.textContent = '或 OR'; selC.appendChild(oO);
  const del = document.createElement('button');
  del.type = 'button';
  del.className = 'apiMiniBtn';
  del.textContent = '删除';
  del.onclick = () => row.remove();
  const lbl = document.createElement('span');
  lbl.textContent = '连接:';
  lbl.style.fontSize = '12px';
  row.appendChild(selF);
  row.appendChild(selOp);
  row.appendChild(inV);
  row.appendChild(lbl);
  row.appendChild(selC);
  row.appendChild(del);
  list.appendChild(row);
}

// 简单自动化：根据查询类型显示对应专用字段
function _showAutoApiRows(qt) {
  if (['auto_update','auto_delete','auto_run'].indexOf(qt) !== -1) {
    document.getElementById('apiAutoIdRow').style.display = '';
  }
  if (qt === 'auto_logs' || qt === 'auto_logs_clear') {
    document.getElementById('apiAutoIdRow').style.display = '';
    document.getElementById('apiAutoStatusRow').style.display = (qt === 'auto_logs') ? '' : 'none';
  }
  // 名称关键词：auto_list/auto_lookup 按自动化名称，auto_logs 按执行记录中的自动化名称
  if (['auto_list','auto_lookup','auto_logs'].indexOf(qt) !== -1) document.getElementById('apiAutoKeywordRow').style.display = '';
  if (qt === 'auto_lookup') document.getElementById('apiAutoFuzzyRow').style.display = '';
  if (qt === 'auto_run') document.getElementById('apiAutoForceRow').style.display = '';
}

// 多维度聚合族（供 generateApiUrl 等其它函数复用）：
// ⚠️ 不要把这类判断写成 onApiTypeChange() 内的局部变量再跨函数引用 ——
//    它们只属于该函数作用域，在 generateApiUrl 里会抛 ReferenceError，
//    表现为"生成的 API URL"输入框为空。统一用下面的模块级函数判断。
const MULTI_BUCKET_API_TYPES = ['entities_period_agg', 'power_energy_multi', 'device_usage_multi'];
function isMultiBucketApiType(qt) {
  return MULTI_BUCKET_API_TYPES.indexOf(qt) !== -1;
}
// 多实体接口（复用"多实体 + 粒度 + 返回结构 + 时间段"表单区）
const MULTI_ENTITIES_API_TYPES = [
  'entities_period_agg', 'entities_dates', 'entities_hours_agg',
  'entities_weekday_hours', 'power_energy_multi', 'device_usage_multi',
  'device_usage_detail', 'device_usage_total', 'device_usage_history',
  'device_usage_avg', 'device_last_used', 'timeline', 'room_occupancy',
];
function isMultiEntitiesApiType(qt) {
  return MULTI_ENTITIES_API_TYPES.indexOf(qt) !== -1;
}

// 「按日期数量」两种分组方式只对 entities_dates（多实体有数据日期）有意义，
// 其它接口的 group 语义是"合并/按实体"，故按当前接口显示/隐藏对应 <option>。
// 注意：option 不支持可靠地隐藏，这里同时设置 display 与 disabled。
function syncMultiGroupOptions(qt) {
  const sel = document.getElementById('apiMultiGroup');
  if (!sel) return;
  const showCount = (qt === 'entities_dates');
  let needReset = false;
  for (const opt of sel.options) {
    const only = opt.getAttribute('data-for');
    if (only === 'entities_dates') {
      opt.hidden = !showCount;
      opt.disabled = !showCount;
      opt.style.display = showCount ? '' : 'none';
      // 切到不支持该选项的接口时，若当前选中它则回落到"合并返回"
      if (!showCount && sel.value === opt.value) needReset = true;
    }
  }
  if (needReset) {
    sel.value = '0';
    generateApiUrl();
  }
}
// 设备类扩展接口：合计(scope) / 历史同期(scope) 需要额外的 scope 下拉
const DEV_SCOPE_API_TYPES = ['device_usage_total', 'device_usage_history'];
function isDevScopeApiType(qt) {
  return DEV_SCOPE_API_TYPES.indexOf(qt) !== -1;
}
// 明细接口：需要 limit/offset 分页
const DEV_DETAIL_API_TYPES = ['device_usage_detail'];
function isDevDetailApiType(qt) {
  return DEV_DETAIL_API_TYPES.indexOf(qt) !== -1;
}

// 多维度聚合（用时/用电、用电量）的时间模式联动：
// 全部时间 / 时间段 / 指定日 / 指定月 / 指定年
function onMultiTimeModeChange() {
  const sel = document.getElementById('apiMultiTimeMode');
  if (!sel) return;
  const mode = sel.value;
  const rangeWrap = document.getElementById('apiAggRangeWrap');
  const rangeWrap2 = document.getElementById('apiAggRangeWrap2');
  const valWrap = document.getElementById('apiMultiTimeValueWrap');
  const dW = document.getElementById('apiMultiTimeDateWrap');
  const yW = document.getElementById('apiMultiTimeYearWrap');
  const mW = document.getElementById('apiMultiTimeMonthWrap');
  const wW = document.getElementById('apiMultiTimeWindowWrap');
  const showRange = (mode === 'range');
  if (rangeWrap) rangeWrap.style.display = showRange ? '' : 'none';
  if (rangeWrap2) rangeWrap2.style.display = showRange ? '' : 'none';
  if (valWrap) valWrap.style.display = (mode === 'all' || mode === 'range') ? 'none' : 'flex';
  if (dW) dW.style.display = (mode === 'date') ? '' : 'none';
  if (yW) yW.style.display = (mode === 'year' || mode === 'month') ? '' : 'none';
  if (mW) mW.style.display = (mode === 'month') ? '' : 'none';
  if (wW) wW.style.display = (mode === 'window') ? '' : 'none';
  generateApiUrl();
}

// 各接口可用的「时间模式」集合（option 无法可靠 hidden，同时设 hidden/disabled/display）：
//   device_last_used  → 含「最近 N 天（窗口）」，与窗口天数互斥（见 generateApiUrl 分支）
//   timeline / room_occupancy → 语义是"某天 / 某段 / 某月 / 某年"，不提供「全部时间」
//                              （后端缺省时间窗即"今日"）
//   其它多实体接口 → 保持原有 全部时间 / 时间段 / 指定日 / 指定月 / 指定年
const MULTI_TIME_MODE_SETS = {
  device_last_used: ['window', 'all', 'range', 'date', 'month', 'year'],
  timeline: ['date', 'range', 'month', 'year'],
  room_occupancy: ['date', 'range', 'month', 'year'],
};
const MULTI_TIME_MODE_DEFAULT = {
  device_last_used: 'window',
  timeline: 'date',
  room_occupancy: 'date',
  metrics_query: 'all',
};

function syncMultiTimeOptions(qt) {
  const sel = document.getElementById('apiMultiTimeMode');
  if (!sel) return;
  const allow = MULTI_TIME_MODE_SETS[qt] || ['all', 'range', 'date', 'month', 'year'];
  const fallback = MULTI_TIME_MODE_DEFAULT[qt] || 'range';
  let pickFallback = false;
  for (const opt of sel.options) {
    const ok = allow.indexOf(opt.value) !== -1;
    opt.hidden = !ok;
    opt.disabled = !ok;
    opt.style.display = ok ? '' : 'none';
    if (!ok && sel.value === opt.value) pickFallback = true;
  }
  if (pickFallback || allow.indexOf(sel.value) === -1) {
    sel.value = fallback;
  } else if (qt === 'device_last_used' && sel.value === 'all') {
    // 首次切到 device_last_used（默认值仍是"全部时间"）：默认「最近 N 天」，
    // 与传感器 all 节点口径一致；用户手动改选其它模式后不再干预。
    sel.value = 'window';
  }
}

// 把「时间模式」拼成 URL 查询参数（return 追加片段；全部时间返回空串）
function multiTimeQuery() {
  const sel = document.getElementById('apiMultiTimeMode');
  const mode = sel ? sel.value : 'range';   // 缺省保持"时间段"以兼容原行为
  if (mode === 'all') return '';
  if (mode === 'range') {
    let s = '';
    const sD = document.getElementById('apiAggStart').value;
    const eD = document.getElementById('apiAggEnd').value;
    if (sD) s += '&start=' + encodeURIComponent(sD);
    if (eD) s += '&end=' + encodeURIComponent(eD);
    return s;
  }
  if (mode === 'date') {
    const v = document.getElementById('apiMultiTimeDate').value;
    return v ? ('&date=' + encodeURIComponent(v)) : '';
  }
  if (mode === 'year') {
    const v = document.getElementById('apiMultiTimeYear').value.trim();
    return v ? ('&year=' + encodeURIComponent(v)) : '';
  }
  if (mode === 'month') {
    // 支持只填月（配年则拼 YYYY-MM，否则拼 MM 由后端按 MM-% 匹配）
    const y = document.getElementById('apiMultiTimeYear').value.trim();
    const m = document.getElementById('apiMultiTimeMonth').value.trim();
    if (y && m) return '&month=' + encodeURIComponent(y + '-' + String(m).padStart(2, '0'));
    if (m) return '&month=' + encodeURIComponent(m);
    return y ? ('&year=' + encodeURIComponent(y)) : '';
  }
  return '';
}

// 设备类「统计范围」联动：按 scope 显示年/月/日输入（合计接口用）
function onDevScopeChange() {
  const sel = document.getElementById('apiDevScope');
  if (!sel) return;
  const qt = document.getElementById('apiQueryType').value;
  const scope = sel.value;
  const isTotal = qt === 'device_usage_total';
  const wrap = document.getElementById('apiDevScopeTimeWrap');
  const y = document.getElementById('apiDevScopeYearWrap');
  const m = document.getElementById('apiDevScopeMonthWrap');
  const d = document.getElementById('apiDevScopeDateWrap');
  if (!wrap || !y || !m || !d) return;
  // 历史同期接口无额外时间输入
  if (!isTotal) {
    wrap.style.display = 'none';
    y.style.display = m.style.display = d.style.display = 'none';
    generateApiUrl();
    return;
  }
  wrap.style.display = (scope === 'all') ? 'none' : 'flex';
  y.style.display = (scope === 'year' || scope === 'month') ? '' : 'none';
  m.style.display = (scope === 'month') ? '' : 'none';
  d.style.display = (scope === 'date') ? '' : 'none';
  generateApiUrl();
}

// 隐藏地址生成器里所有常规参数行。
// 供「不需要任何参数输入」的接口类型复用（新接口 ext、实体→网络 push）；
// 正常查询类型的分支会各自把自己需要的行 display='' 显式恢复出来。
function apiHideAllParamRows() {
  const rows = [
    ['apiEntityId', 1], ['apiRoom', 1], ['apiTableRow', 0], ['apiLimit', 1],
    ['apiOffset', 1], ['apiOrderBy', 1], ['apiFields', 1], ['apiCategoryRow', 0],
    ['apiMetricsRow', 0], ['apiDateMode', 1], ['apiDateFieldRow', 0],
    ['apiDateSingle', 0], ['apiDateRange', 0], ['apiMonthRow', 0], ['apiYearRow', 0],
    ['apiLevelRow', 0],
    ['apiHealthNameRow', 0], ['apiHealthTypeRow', 0], ['apiMediaUserRow', 0],
    ['apiMediaIdRow', 0], ['apiMediaNameRow', 0], ['apiDeviceUserNameRow', 0],
    ['apiDeviceUserDirRow', 0], ['apiCommRow', 0], ['apiOtdRow', 0], ['apiNoticeRow', 0],
    ['apiBillRow', 0], ['apiEgRow', 0], ['apiDsRow', 0], ['apiInfoCenterRow', 0], ['apiFileRow', 0], ['apiFpRow', 0], ['apiPhRow', 0], ['apiMixRow', 0],
  ];
  rows.forEach(function (item) {
    const el = document.getElementById(item[0]);
    if (!el) return;
    (item[1] ? el.parentNode : el).style.display = 'none';
  });
}

// ---- API 查询类型：单一下拉内的两级级联（左栏分类 / 右栏查询项）----
// #apiQueryType 保留为隐藏数据源，所有现有 JS 与动态注入逻辑零改动
// 合并规则：把同源/拆分的 optgroup 平铺合并成一个分类（保持纯两级，无三级）
const API_CASCADER_MERGES = [
  { into: '设备类', label: '📡 设备类',
    members: ['设备类', '设备类（续）'], seps: ['基础查询', '扩展查询'] },
  { into: '📡 设备类', label: '📡 设备类',
    members: ['📡 设备类', '聚合查询'], seps: ['基础查询', '聚合查询'] },
  { into: '📡 设备类', label: '📡 设备类',
    members: ['📡 设备类', '房间数据日历', '排行榜查询'],
    seps: ['基础查询', '房间数据日历', '排行榜查询'] },
  { into: '👣 一生足迹 · 查询', label: '👣 一生足迹',
    members: ['👣 一生足迹 · 查询', '👣 一生足迹 · 分析', '👣 一生足迹 · 提交与维护'],
    seps: ['查询', '分析', '提交与维护'] },
  { into: '📜 历史上的今日', label: '📜 历史今日',
    members: ['📜 历史上的今日', '📜 历史今日 · 设备 / 环境'],
    seps: ['历史上的今日', '历史今日 · 设备 / 环境'] },
  { into: '⚡ 用电计量', label: '⚡ 用电计量',
    members: ['⚡ 用电计量', '⚡ 电力综合查询', '电费查询'],
    seps: ['用电计量', '电力综合查询', '电费查询'] },
  { into: '📡 设备类', label: '📡 设备类',
    members: ['📡 设备类', '按日汇总'], seps: ['基础查询', '按日汇总'] },
  { into: '🔔 通知中心', label: '🔔 通知中心',
    members: ['🔔 通知中心', '📅 事件查询', '📨 信息中心'],
    seps: ['通知中心', '事件查询', '信息中心'] },
  { into: '🔗 通讯、足迹、账单综合查询', label: '🔗 通讯、足迹、账单综合查询',
    members: ['🔗 通讯、足迹、账单综合查询', '家庭洞察'],
    seps: ['综合查询', '家庭洞察'] },
  { into: '🎯 用户动作查询', label: '🎯 用户动作查询',
    members: ['🎯 用户动作查询', '小爱对话', '🖨️ 打印数据查询'],
    seps: ['用户动作', '小爱对话', '打印数据查询'] },
  { into: '📤 文件上传', label: '📤 文件上传',
    members: ['📤 文件上传', '实体上报'],
    seps: ['文件上传', '实体上报'] },
];

// 大分组内按功能分段（保持原顺序，用 sep-title 分隔）
const API_CASCADER_SECTIONS = {
  '📞 通讯数据查询': [
    { title: '每日与逐级下钻', values: [
      'comm:daily_regions', 'comm:city_drilldown'] },
    { title: '明细查询', values: [
      'comm:records', 'comm:chat', 'comm:chat:detail'] },
    { title: '数据探索', values: [
      'comm:dates', 'comm:months', 'comm:geoflows', 'comm:calendar', 'comm:stale',
      'comm:duration_dist', 'comm:new_peers', 'comm:peak'] },
    { title: '统计与对比', values: [
      'comm:stats:year_all', 'comm:stats:month_all', 'comm:stats:month_in_year',
      'comm:stats:day_in_month', 'comm:stats:party', 'comm:stats',
      'comm:crosstab', 'comm:compare', 'comm:compare:range'] },
    { title: '档案与数据质量', values: [
      'comm:contact', 'comm:longest', 'comm:quality', 'comm:meta'] },
    { title: '排行、趋势与清单', values: [
      'comm:ranking', 'comm:trend', 'comm:summary', 'comm:parties',
      'comm:places', 'comm:heatmap'] },
  ],
  // 「👣 一生足迹」只细化「查询」21 项；「分析 / 提交与维护」保留合并时的分隔标题
  '👣 一生足迹': [
    { title: '基础查询', values: [
      'fp_periods', 'fp_month_days', 'fp_day', 'fp_summary', 'fp_distance_by_day',
      'fp_daily_regions', 'fp_city_drilldown',
      'fp_calendar', 'fp_last', 'fp_users'] },
    { title: '联合与热力', values: [
      'unified_day', 'heatmap', 'heatmap_dwell'] },
    { title: '地点与停留', values: [
      'fp_places', 'fp_compare', 'fp_entities', 'fp_dwell', 'fp_dwell_summary'] },
    { title: '事件流与交通', values: [
      'fp_timeline', 'fp_distance_by_transport'] },
    { title: '城市统计', values: [
      'fp_cities', 'fp_cities_summary', 'fp_city_stats'] },
  ],
};

// 统一接口目录缓存（权限矩阵与地址生成器共用 /api/ha_data_store/api_catalog）
window.__HDS_API_CATALOG__ = null;
window.__HDS_CATALOG_SYNCING__ = false;
async function loadApiCatalog() {
  try {
    const r = await fetch('/api/ha_data_store/api_catalog');
    const j = await r.json();
    if (!j || !j.success || !Array.isArray(j.groups)) return null;
    window.__HDS_API_CATALOG__ = j.groups;
    syncApiQueryTypeFromCatalog(j.groups);
    if (typeof initApiCategorySelect === 'function') initApiCategorySelect();
    return j.groups;
  } catch (e) { return null; }
}
// #apiQueryType 退化为「值容器」：只补齐目录里新增的 option，不删原有 8 个分隔行与外部注入项
function syncApiQueryTypeFromCatalog(groups) {
  const src = document.getElementById('apiQueryType');
  if (!src || !Array.isArray(groups)) return;
  window.__HDS_CATALOG_SYNCING__ = true;
  try {
    const existing = new Set();
    Array.from(src.options).forEach(function (o) { if (o.value) existing.add(o.value); });
    const items = [];
    groups.forEach(function (g) {
      (g.items || []).forEach(function (it) {
        if (it.generator === false || !it.value || existing.has(it.value)) return;
        existing.add(it.value);
        items.push(it);
      });
    });
    if (!items.length) return;
    let extra = src.querySelector('optgroup[data-catalog-extra="1"]');
    if (!extra) {
      extra = document.createElement('optgroup');
      extra.label = '🧩 目录补充';
      extra.setAttribute('data-catalog-extra', '1');
      src.appendChild(extra);
    }
    items.forEach(function (it) {
      const opt = document.createElement('option');
      opt.value = it.value;
      opt.textContent = it.text || it.value;
      extra.appendChild(opt);
    });
  } finally { window.__HDS_CATALOG_SYNCING__ = false; }
}

function _apiCascaderGroups() {
  const cat = window.__HDS_API_CATALOG__;
  if (Array.isArray(cat) && cat.length) {
    const sectionByVal = {};
    Object.keys(API_CASCADER_SECTIONS).forEach(function (label) {
      API_CASCADER_SECTIONS[label].forEach(function (sec) {
        sec.values.forEach(function (v) { sectionByVal[v] = sec.title; });
      });
    });
    let result = cat.map(function (g) {
      const icon = API_CAT_ICONS[g.label] || '';
      return {
        key: g.key,
        label: icon ? icon + ' ' + g.label : g.label,
        items: (g.items || []).map(function (it) {
          const isRoute = it.generator === false;
          return {value: it.value, text: it.text, disabled: false,
                  route: isRoute, method: it.method || '', path: it.path || '',
                  group: isRoute ? '独立路径 / 上传接口'
                    : (it.section || sectionByVal[it.value] || '')};
        }),
      };
    });
    // 合并外部模块动态注入且不重复的接口分组（如 health.js 的 optgroup[data-ph="1"]）
    // 同名分组按标签并入原有位置，避免「❤️ 个人健康」掉到列表末尾
    const _baseLabel = function (s) { return String(s || '').replace(/^[^\u4e00-\u9fa5A-Za-z0-9]+/, ''); };
    const known = new Set(result.reduce(function (a, g) {
      return a.concat(g.items.map(function (o) { return o.value; }));
    }, []));
    const src = document.getElementById('apiQueryType');
    if (src) {
      let extIdx = 0;
      Array.from(src.children).forEach(function (node) {
        if (node.tagName !== 'OPTGROUP' || node.getAttribute('data-catalog-extra') === '1') return;
        const dyn = Array.from(node.children).filter(function (o) {
          return o.tagName === 'OPTION' && o.value && !o.disabled && !known.has(o.value);
        });
        if (!dyn.length) return;
        const mapped = dyn.map(function (o) {
          return {value: o.value, text: o.textContent, disabled: false, group: ''};
        });
        const target = result.find(function (g) { return _baseLabel(g.label) === _baseLabel(node.label); });
        if (target) target.items = target.items.concat(mapped);
        else result.push({key: 'dyn' + (++extIdx), label: node.label || '动态接口', items: mapped});
        dyn.forEach(function (o) { known.add(o.value); });
      });
    }
    result = result.filter(function (g) { return g.items.length; });
    window.__apiCatMap = result;
    return result;
  }
  const src = document.getElementById('apiQueryType');
  if (!src) return [];
  const raw = [];
  const misc = { key: '_misc', label: '📦 其它', items: [] };
  let idx = 0;
  Array.from(src.children).forEach((node) => {
    if (node.tagName === 'OPTGROUP') {
      raw.push({
        key: 'g' + idx++, label: node.label || '未分类',
        items: Array.from(node.children).map(o => ({
          value: o.value, text: o.textContent, disabled: o.disabled,
          group: (o.dataset && o.dataset.sub) || ''
        })),
      });
    } else if (node.tagName === 'OPTION' && node.value && !(node.dataset && node.dataset.placeholder)) {
      misc.items.push({ value: node.value, text: node.textContent, disabled: node.disabled });
    }
  });
  if (misc.items.length) raw.push(misc);

  // 平铺合并：主组保留合并后的全部 items，其余成员组移除
  const groups = raw.slice();
  const mergedKeys = {};
  API_CASCADER_MERGES.forEach(rule => {
    const members = rule.members.map(lbl => groups.find(g => g.label === lbl)).filter(Boolean);
    if (members.length < 2) return;
    const main = members.find(g => g.label === rule.into) || members[0];
    main.label = rule.label;
    // 给每项打上来源子分组标记，渲染时插入分隔标题（items 仍是纯净的 option 全集）
    main.items = members.reduce((acc, m, i) =>
      acc.concat(m.items.map(o => Object.assign({}, o, {
        group: o.group || ((rule.seps && rule.seps[i]) || m.label)
      }))), []);
    members.forEach(m => { if (m !== main) mergedKeys[m.key] = 1; });
  });
  const result = groups.filter(g => !mergedKeys[g.key]);
  // 拆分「数据可用性」分组（在合并之后，目标按合并关系解析到最终分组，避免移入已被合并的旧组）
  const availSrc = result.find(g => g.label === '📅 数据可用性（有数据的年/年月/年月日）');
  if (availSrc) {
    [
      { value: 'device_data_periods', to: '📡 设备类', sep: '数据可用性' },
      { value: 'env_data_periods', to: '传感器类', sep: '数据可用性' },
    ].forEach(m => {
      const idx = availSrc.items.findIndex(o => o.value === m.value);
      if (idx < 0) return;
      const item = availSrc.items.splice(idx, 1)[0];
      const dst = result.find(g => g.label === m.to)
        || (() => {
          const rule = API_CASCADER_MERGES.find(r => r.members.includes(m.to));
          return rule ? result.find(g => g.label === (rule.label || rule.into)) : null;
        })();
      if (dst) dst.items.push(Object.assign({}, item, { group: m.sep }));
    });
    if (!availSrc.items.length) result.splice(result.indexOf(availSrc), 1);
  }
  // 大分组按功能打分隔标记（保持原顺序，复用 group 分隔标题）
  Object.keys(API_CASCADER_SECTIONS).forEach(label => {
    const g = result.find(x => x.label === label);
    if (!g) return;
    const map = {};
    API_CASCADER_SECTIONS[label].forEach(sec =>
      sec.values.forEach(v => { map[v] = sec.title; }));
    g.items.forEach(o => { if (map[o.value]) o.group = map[o.value]; });
  });
  window.__apiCatMap = result;
  return result;
}

// 左栏按功能域排序；「── 标题 ──」为分组分隔行，未列入的动态分组自动追加末尾
const API_CASCADER_ORDER = [
  '── 常用查询 ──',
  '📡 设备类', '传感器类', '属性提取', '📜 历史今日', '📊 通用指标（元数据驱动）',
  '── 统计与分析 ──',
  '⚡ 用电计量', '🔗 通讯、足迹、账单综合查询',
  '── 生活与个人数据 ──',
  '🧾 个人账单', '📞 通讯数据查询', '👣 一生足迹', '❤️ 个人健康',
  '🎵 音乐媒体',
  '── 管理与系统 ──',
  '🧩 实体编组', '📆 日积月累', '⏱ 定时精灵', '🤖 自动化',
  '🔔 通知中心', '🎯 用户动作查询',
  '📤 文件上传', '自定义路由', '🧩 新接口（ext·免重启）',
  '🌐 实体→网络（token + Key）', '📦 其它',
];

// 左栏分类图标兜底（只影响显示，不改 #apiQueryType 数据源）
const API_CAT_ICONS = {
  '传感器类': '🌡️', '属性提取': '📊', '自定义路由': '🛠️',
};

// 目录驱动模式的左栏分组顺序（按显式 group key，不再依赖 optgroup 序号）
const API_CASCADER_KEY_ORDER = [
  '── 常用查询 ──',
  'g1', 'g5', 'g6', 'g31', 'g3',
  '── 统计与分析 ──',
  'g17', 'g25',
  '── 生活与个人数据 ──',
  'g12', 'g30', 'g24', 'g38', 'g15',
  '── 管理与系统 ──',
  'g33', 'g34', 'g29', 'g19', 'g21', 'g16', 'g23', 'g35', 'g36', 'g37', '_misc',
];

function _apiCascaderOrderedGroups() {
  const groups = window.__apiCatMap || [];
  const used = {};
  const out = [];
  const byCatalog = !!window.__HDS_API_CATALOG__;
  (byCatalog ? API_CASCADER_KEY_ORDER : API_CASCADER_ORDER).forEach(entry => {
    if (entry.indexOf('── ') === 0) {
      out.push({ sep: entry.replace(/^──\s*|\s*──$/g, '') });
      return;
    }
    const g = byCatalog
      ? groups.find(x => x.key === entry && !used[x.key])
      : groups.find(x => x.label === entry && !used[x.key]);
    if (g) { used[g.key] = 1; out.push(g); }
  });
  groups.forEach(g => { if (!used[g.key]) out.push(g); });
  return out;
}

function initApiCategorySelect() {
  const groups = _apiCascaderGroups();
  const ordered = _apiCascaderOrderedGroups().filter(x => !x.sep);
  const cur = (document.getElementById('apiQueryType') || {}).value || '';
  let active = (window.__apiCatKey && groups.some(g => g.key === window.__apiCatKey))
    ? window.__apiCatKey : (ordered[0] && ordered[0].key) || '';
  const hit = groups.find(g => g.items.some(o => o.value === cur && !o.disabled));
  if (hit) active = hit.key;
  window.__apiCatKey = active;
  renderApiCascaderCats();
  renderApiCascaderItems();
  _syncApiCascaderLabel();
}

function renderApiCascaderCats() {
  const box = document.getElementById('apiCascaderCats');
  if (!box) return;
  box.innerHTML = _apiCascaderOrderedGroups().map(item => {
    if (item.sep) return '<div class="api-cascader-cat-sep">' + escHtml(item.sep) + '</div>';
    const icon = API_CAT_ICONS[item.label];
    const label = icon ? icon + ' ' + item.label : item.label;
    return '<div class="api-cascader-cat' + (item.key === window.__apiCatKey ? ' active' : '') + '" '
      + 'data-key="' + escAttr(item.key) + '" onclick="onApiCatPick(\'' + escJsAttr(item.key) + '\')" '
      + 'onmouseenter="onApiCatHover(\'' + escJsAttr(item.key) + '\')">'
      + escHtml(label) + '</div>';
  }).join('');
}

function renderApiCascaderItems() {
  const box = document.getElementById('apiCascaderItems');
  if (!box) return;
  const g = (window.__apiCatMap || []).find(x => x.key === window.__apiCatKey);
  const cur = (document.getElementById('apiQueryType') || {}).value || '';
  if (!g) { box.innerHTML = ''; return; }
  let lastGroup = null;
  box.innerHTML = g.items.map(o => {
    let html = '';
    if (o.group && o.group !== lastGroup) {
      html += '<div class="api-cascader-item sep-title">' + escHtml(o.group) + '</div>';
      lastGroup = o.group;
    }
    if (o.disabled) return html + '<div class="api-cascader-item sep-title">'
      + escHtml(o.text.replace(/^[─—-]+\s*|\s*[─—-]+$/g, '')) + '</div>';
    return html + '<div class="api-cascader-item' + (o.value === cur ? ' active' : '')
      + (o.route ? ' api-cascader-route' : '') + '" '
      + 'onclick="onApiQueryPick(\'' + escJsAttr(o.value) + '\')">' + escHtml(o.text)
      + (o.route ? ' <span class="api-cascader-route-tag">' + escHtml(o.method || 'POST') + '</span>' : '')
      + '</div>';
  }).join('');
}

function onApiCatHover(key) {
  if (window.__apiCatKey === key) return;
  window.__apiCatKey = key;
  renderApiCascaderCats();
  renderApiCascaderItems();
}

function onApiCatPick(key) { onApiCatHover(key); }

function onApiQueryPick(value) {
  const src = document.getElementById('apiQueryType');
  if (!src || !value) return;
  closeApiCascader();
  const hit = (window.__apiCatMap || []).reduce(function (acc, g) {
    return acc || (g.items || []).find(function (o) { return o.value === value; });
  }, null);
  if (hit && hit.route) {
    const cfgMap = [
      ['/billhub/', '系统配置 → 🧾 个人账单'],
      ['/comm/', '系统配置 → 📞 通讯数据'],
      ['/ph/', '系统配置 → ❤️ 个人健康'],
      ['/health/', '系统配置 → ❤️ 个人健康'],
      ['/footprint/', '系统配置 → 👣 一生足迹'],
      ['/push_', '系统配置 → 🌐 实体→网络（token + Key）'],
    ];
    const owner = (cfgMap.find(function (p) {
      return (hit.path || '').indexOf(p[0]) >= 0;
    }) || [null, '对应业务配置页'])[1];
    const msg = '独立路径接口（非 ?type= 查询）\n'
      + (hit.method || 'POST') + ' ' + (window.location.origin || '') + (hit.path || '')
      + '\n\n该接口用于外部上传 / 特殊调用，不参与「API 地址生成器」的参数拼接。'
      + '\n接口参数与调用配置请在「' + owner + '」中查看。';
    if (typeof HdsDialog !== 'undefined' && HdsDialog.alert) HdsDialog.alert(msg);
    else showToast('独立路径接口：' + (hit.method || 'POST') + ' ' + hit.path, true);
    return;
  }
  src.value = value;
  onApiTypeChange();
}

function _syncApiCascaderLabel() {
  const src = document.getElementById('apiQueryType');
  const lbl = document.getElementById('apiCascaderLabel');
  if (!lbl || !src) return;
  const opt = src.options[src.selectedIndex];
  if (!opt || !opt.value) {
    lbl.innerHTML = '<span style="color:var(--text2);font-weight:400">请选择查询类型</span>';
    return;
  }
  const g = (window.__apiCatMap || []).find(x => x.items.some(o => o.value === opt.value));
  if (g) {
    lbl.innerHTML = '<span class="api-cascader-path">' + escHtml(g.label) + ' › </span>'
      + '<span class="api-cascader-cur">' + escHtml(opt.textContent) + '</span>';
  } else {
    lbl.textContent = opt.textContent;
  }
}

function _apiCascaderShowMask(show) {
  const mask = document.getElementById('apiCascaderMask');
  if (mask) mask.style.display = show ? '' : 'none';
}

function toggleApiCascader() {
  const panel = document.getElementById('apiCascaderPanel');
  if (!panel) return;
  const show = panel.style.display === 'none';
  panel.style.display = show ? 'flex' : 'none';
  _apiCascaderShowMask(show);
  if (show) {
    initApiCategorySelect();
    _apiCascaderBindOutside();
    if (!window.__HDS_API_CATALOG__ && typeof loadApiCatalog === 'function') loadApiCatalog();
  }
}

function closeApiCascader() {
  const panel = document.getElementById('apiCascaderPanel');
  if (panel) panel.style.display = 'none';
  _apiCascaderShowMask(false);
}

// 点下拉外部关闭
function _apiCascaderBindOutside() {
  if (window.__apiCascaderOutsideBound) return;
  window.__apiCascaderOutsideBound = true;
  document.addEventListener('mousedown', function (e) {
    const root = document.getElementById('apiCascader');
    if (!root || root.contains(e.target)) return;
    closeApiCascader();
  });
}

// 外部代码直接改 #apiQueryType.value 时，同步级联面板
function _syncApiViewFromSrc() {
  if (!window.__apiCatMap) return;
  const src = document.getElementById('apiQueryType');
  const cur = src && src.value;
  if (!cur) return;
  const g = (window.__apiCatMap || []).find(x => x.items.some(o => o.value === cur && !o.disabled));
  if (g) window.__apiCatKey = g.key;
  renderApiCascaderCats();
  renderApiCascaderItems();
  _syncApiCascaderLabel();
}

function onApiTypeChange() {
  // 未选查询类型时「⚙️ 请求参数」整块隐藏，选中后才出现
  const _qt0 = (document.getElementById('apiQueryType') || {}).value || '';
  const _paramsSec = document.getElementById('apiParamsSection');
  if (_paramsSec) _paramsSec.style.display = _qt0 ? '' : 'none';
  _syncApiViewFromSrc();
  // 切换查询类型时先统一收起所有「专属参数块」（这些块 HTML 默认均为 display:none，
  // 不影响常规参数行），避免上一种类型的参数区在提前 return 的分支里残留
  [
    'apiTimerRow','apiCommRow','apiOtdRow','apiBillRow','apiEgRow','apiDsRow',
    'apiCustomParamsRow','apiFileRow','apiMixRow','apiFpRow','apiPhRow',
    'apiPowerRow','apiNoticeRow','apiInfoCenterRow','apiMetricsOptsWrap',
    'apiMetricsCatalogOptsWrap','apiEntitiesAggRow','apiWhScopeRow','apiHourRow',
    'apiReportSearchRow','apiPushHintWrap','apiFileHintWrap','apiFpHintWrap',
    'apiEventRow',
  ].forEach(function (id) {
    const el = document.getElementById(id);
    if (el) el.style.display = 'none';
  });
  const qt = document.getElementById('apiQueryType').value;
  for (const _pf in API_HANDLERS.type) {
    if (qt.startsWith(_pf)) return API_HANDLERS.type[_pf](qt);
  }
  // 个人健康：参数与 URL 全部交给外部 health.js，主文件只留一行钩子
    // ---- 文件接收（file_*）：独立参数块，命中即提前返回 ----
  const _elFileRow = document.getElementById('apiFileRow');
  if (_elFileRow) _elFileRow.style.display = 'none';
    // ---- 事件查询（event_*）：独立参数块 /api/ha_data_store/event_store/* ----
    // ---- 综合查询（mix_*）：独立参数块 ----
  const _elMixRow = document.getElementById('apiMixRow');
  if (_elMixRow) _elMixRow.style.display = 'none';
    // ---- 一生足迹（fp_*）：独立参数块 ----
  const _elFpRow = document.getElementById('apiFpRow');
  if (_elFpRow) _elFpRow.style.display = 'none';
  if (qt.startsWith('fp_') || qt === 'unified_day' || qt === 'heatmap' || qt === 'heatmap_dwell') {
    apiHideAllParamRows();
    if (_elFpRow) {
      _elFpRow.style.display = '';
      const scopeMap = {
        fp_periods: [],
        fp_month_days: ['user', 'month'],
        fp_day: ['user', 'date', 'format'],
        fp_summary: ['user', 'scope', 'date', 'month', 'year'],
        fp_distance_by_day: ['user', 'range'],
        fp_daily_regions: ['user', 'range', 'dailyregions'],
        fp_city_drilldown: ['user', 'drill'],
        fp_calendar: ['user', 'month'],
        fp_last: ['user'],
        fp_users: [],
        fp_routes: ['user', 'range', 'tuning'],
        fp_stay_points: ['user', 'range', 'tuning'],
        fp_pattern: ['user', 'range'],
        fp_overview: ['user'],
        fp_region_stats: ['user', 'scope', 'date', 'month', 'year'],
        fp_post_points: ['points'],
        fp_transport: ['user', 'date', 'transport'],
        fp_import: ['config'],
        fp_recalc: ['user', 'range', 'force'],
        unified_day: ['user', 'date', 'unified'],
        heatmap: ['user', 'range', 'heat'],
        heatmap_dwell: ['user', 'range', 'heat'],
        fp_places: ['user'],
        fp_places_rebuild: ['user'],
        fp_compare: ['user', 'range'],
        fp_entities: [],
        fp_dwell: ['user', 'range'],
        fp_dwell_summary: ['user', 'range'],
        fp_timeline: ['user', 'date', 'timeline'],
        fp_distance_by_transport: ['user', 'range'],
        fp_cities: ['user', 'range'],
        fp_cities_summary: ['user', 'blocks', 'citylevel'],   // 城市总览：全量口径 + 到访块明细（top/recent/both/none）
        fp_city_stats: ['user', 'range', 'city'],
        fp_backfill_coords: ['range'],
        fp_subway_candidates: ['user'],
        fp_subway_fill: ['user', 'date'],
        fp_subway_filled: ['user'],
        fp_subway_ignore: ['user', 'date'],
        fp_subway_stations: ['user'],
        fp_subway_manual: ['user', 'date'],
        fp_subway_check: [],
        fp_subway_import: []
      };
      const allow = scopeMap[qt] || [];
      _elFpRow.querySelectorAll('[data-fp]').forEach(function (node) {
        node.style.display = allow.indexOf(node.getAttribute('data-fp')) !== -1 ? '' : 'none';
      });
      if (qt === 'fp_summary') {
        const sc = (document.getElementById('apiFpScope') || {}).value || 'date';
        ['date', 'month', 'year'].forEach(function (key) {
          const node = _elFpRow.querySelector('[data-fp="' + key + '"]');
          if (node) node.style.display = (key === sc) ? '' : 'none';
        });
      }
      // 城市到访明细：下拉选项从 /footprint/cities 拉（避免手填）
      if (qt === 'fp_city_stats') fpLoadCityOptions();
    }
    generateApiUrl();
    return;
  }
  // ---- 信息中心（info_center_events）：独立路径 /api/ha_data_store/device_events ----
  const _elInfoCenterRow = document.getElementById('apiInfoCenterRow');
  if (_elInfoCenterRow) _elInfoCenterRow.style.display = 'none';
  if (qt === 'info_center_events') {
    apiHideAllParamRows();
    if (_elInfoCenterRow) _elInfoCenterRow.style.display = 'block';
    const hint = document.getElementById('apiInfoCenterHint');
    if (hint) hint.textContent = '只读 GET；返回 device_history 全字段。勾选「拆分 on/off 事件」后按事件返回 side/event_time，并按事件时间分页；state_attr / on_snapshot / off_snapshot 自动解析为原生 JSON。start/end 支持 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS。';
    generateApiUrl();
    return;
  }
  // ---- 通知中心（notice_*）：独立路径 /api/ha_data_store/notifications ----
  //   与 pwr_* 同一套路：参数块整块显隐，命中即提前返回（不参与后面的通用行逻辑）
  const _elNoticeRow = document.getElementById('apiNoticeRow');
  if (_elNoticeRow) _elNoticeRow.style.display = 'none';
    // 电力综合查询（pwr_*）：整块默认隐藏；命中时按 data-pw 显示对应子控件
  const _elPowerRow = document.getElementById('apiPowerRow');
  if (_elPowerRow) _elPowerRow.style.display = 'none';
  // 自定义路由：value 格式 "custom:{route_path}"
  const isCustomRoute = qt.startsWith('custom:');
  const isCustomRoutePath = isCustomRoute ? qt.slice('custom:'.length) : '';
  // 新接口（ext）：value 格式 "ext:{name}"，定义存库、免重启
  const isExt = qt.startsWith('ext:');
  const isExtPath = isExt ? qt.slice('ext:'.length) : '';
  // 实体→网络（push）：value 格式 "push:data:{id}" / "push:control:{id}"，token 即密钥
  const isPush = qt.startsWith('push:');
  // 定时精灵（timer_*）：静态分组，参数区按查询类型动态渲染
  const isTimerApi = qt.startsWith('timer_');
  // 默认隐藏定时精灵参数区；仅 timer_* 分支会重新显示
  const elTimerRow = document.getElementById('apiTimerRow');
  if (elTimerRow) elTimerRow.style.display = 'none';
  // 通讯数据查询（comm:*）：静态分组，参数区按查询类型动态渲染
  const isCommApi = qt.startsWith('comm:');
  const elCommRow = document.getElementById('apiCommRow');
  if (elCommRow) elCommRow.style.display = 'none';
  // 默认隐藏实体编组参数区；仅 eg:* 分支会重新显示
  const elEgRowDefault = document.getElementById('apiEgRow');
  if (elEgRowDefault) elEgRowDefault.style.display = 'none';
  // 默认隐藏自定义参数区；仅自定义路由分支会重新显示
  document.getElementById('apiCustomParamsRow').style.display = 'none';
  // 默认隐藏实体→网络的调用方式区；仅 push 分支会重新显示
  const elPushHintWrap = document.getElementById('apiPushHintWrap');
  if (elPushHintWrap) elPushHintWrap.style.display = 'none';
  // 默认隐藏文件上传的接口说明区；仅 file_* 分支会重新显示
  const elFileHintWrap = document.getElementById('apiFileHintWrap');
  if (elFileHintWrap) elFileHintWrap.style.display = 'none';
  // 默认隐藏全屋用电/用时范围行；仅 whole_house_usage 分支显示
  const elWhScopeRow = document.getElementById('apiWhScopeRow');
  if (elWhScopeRow) elWhScopeRow.style.display = 'none';
  // 默认隐藏小时选择行；仅 entity_hour_dates 分支显示
  const elHourRow = document.getElementById('apiHourRow');
  if (elHourRow) elHourRow.style.display = 'none';
  // 默认隐藏实体上报复合查询区；仅 report_search 分支显示
  const elReportSearch = document.getElementById('apiReportSearchRow');
  if (elReportSearch) elReportSearch.style.display = 'none';
  // 默认隐藏多实体接口区；仅相关分支显示
  const elEntitiesAgg = document.getElementById('apiEntitiesAggRow');
  if (elEntitiesAgg) elEntitiesAgg.style.display = 'none';
  // ---- 通用指标（metrics_query / metrics_catalog）专属参数区 ----
  // 必须放在下面的 if/else 接口族分支之外：这两个 type 不属于任何既有接口族，
  // 写进分支里永远不会被执行到（曾导致选它们时看不到参数）。
  const isMetricsApi = (qt === 'metrics_query');
  const isMetricsCatalog = (qt === 'metrics_catalog');
  const elMetricsOptsWrap = document.getElementById('apiMetricsOptsWrap');
  if (elMetricsOptsWrap) elMetricsOptsWrap.style.display = isMetricsApi ? 'flex' : 'none';
  const elMetricsCatWrap = document.getElementById('apiMetricsCatalogOptsWrap');
  if (elMetricsCatWrap) elMetricsCatWrap.style.display = isMetricsCatalog ? 'flex' : 'none';
  // 复用「多实体接口区」的实体输入框作为 entities 过滤（metrics_query 支持该参数）；
  // metrics_catalog 不需要实体过滤，故隐藏（下方接口族分支不会再覆盖它的 display）
  const elMeLabel = document.getElementById('apiMultiEntitiesLabel');
  if (elMeLabel) {
    elMeLabel.textContent = isMetricsApi ? '实体过滤 entities（逗号分隔）' : '实体ID(逗号分隔)';
  }
  const elMeWrap = document.getElementById('apiMultiEntitiesWrap');
  if (elMeWrap) elMeWrap.style.display = isMetricsCatalog ? 'none' : '';
  if (isMetricsApi && typeof loadApiMetricOptions === 'function') loadApiMetricOptions();
  if (isMetricsCatalog && typeof loadApiMetricCategories === 'function') loadApiMetricCategories();
  const isRoomsDaily = qt === 'rooms_daily';
  const isVacuumHistory = qt === 'vacuum_history';
  const isRoomsMultiMetric = qt === 'rooms_multi_metric';
  // 数据可用性查询（设备类 / 环境类）：有数据的 年 / 年月 / 年月日
  const isDataPeriods = qt === 'device_data_periods' || qt === 'env_data_periods';
  const isDevicePeriods = qt === 'device_data_periods';
  const isEntityDataDates = qt === 'entity_data_dates';
  const isRoomDataDates = qt === 'room_data_dates';
  const isAllRoomsDataDates = qt === 'all_rooms_data_dates';
  const isAggregateDaily = qt === 'aggregate_daily';
  const isAggregateMonthly = qt === 'aggregate_monthly';
  const isAggregateYearly = qt === 'aggregate_yearly';
  const isAggregate = isAggregateDaily || isAggregateMonthly || isAggregateYearly;
  // 实体按日用电（单实体）：指定年 / 全部历史
  const isEntityDailyByYear = qt === 'entity_daily_by_year';
  const isEntityDailyAll = qt === 'entity_daily_all';
  const isEntityDaily = isEntityDailyByYear || isEntityDailyAll;
  // 全部实体按月按日（每月一查，两种结构）
  const isEntitiesDailyFlat = qt === 'entities_daily_flat';
  const isEntitiesDailyByDay = qt === 'entities_daily_by_day';
  const isEntitiesDailyMonth = isEntitiesDailyFlat || isEntitiesDailyByDay;
  const isEntityHourDist = qt === 'entity_hour_dist';
  const isEntityHourDates = qt === 'entity_hour_dates';
  const isAggregateRoomDaily = qt === 'aggregate_room_daily';
  const isAggregateRoomMonthly = qt === 'aggregate_room_monthly';
  const isAggregateRoomYearlyDaily = qt === 'aggregate_room_yearly_daily';
  const isAggregateRoom = isAggregateRoomDaily || isAggregateRoomMonthly || isAggregateRoomYearlyDaily;
  // 全屋用电/用时（设备类，年/月/日三级汇总）
  const isWholeHouseUsage = qt === 'whole_house_usage';
  const isRanking = qt === 'ranking_daily' || qt === 'ranking_monthly' || qt === 'ranking_yearly';
  const isElectricityStandard = qt === 'electricity_standard';
  // ---- 电力综合查询（pwr_*）：独立参数块，按接口只显示需要的子控件 ----
    const isHealthHistory = qt === 'health_history';
  const isHealthLatest = qt === 'health_latest';
  const isHealth = isHealthHistory || isHealthLatest;
  const isAttrDaily = qt === 'attr_daily';
  const isXiaoaiHistory = qt === 'xiaoai_history';
  const isPrinterQuery = qt === 'printer_years' || qt === 'printer_month_dates' ||
    qt === 'printer_total' || qt === 'printer_monthly_total' ||
    qt === 'printer_daily_range' || qt === 'printer_detail';
  const isPrinterMonth = qt === 'printer_month_dates';
  const isPrinterRange = qt === 'printer_daily_range';
  const isPrinterDetail = qt === 'printer_detail';
  const isMediaApi = qt.startsWith('media_');
  // 简单自动化 RESTful API
  const isAutoApi = qt.startsWith('auto_');
  // 实体上报 RESTful API（自动化实体列表，无参数仅 key）
  const isReportAutoEntities = qt === 'report_auto_entities';
  // 实体上报复合查询 RESTful API（独立路径 /report/search）
  const isReportSearch = qt === 'report_search';
  // 多实体接口：汇聚(period_agg)/日期(dates)/时段(hours_agg)/星期网格 + 用电量聚合
  const isEntitiesAgg = qt === 'entities_period_agg';
  const isEntitiesDates = qt === 'entities_dates';
  const isEntitiesHours = qt === 'entities_hours_agg';
  const isEntitiesWeekly = qt === 'entities_weekday_hours';
  // 用电量多实体×多维度聚合（power_energy_daily）
  const isPowerMulti = qt === 'power_energy_multi';
  // 设备用时/用电 多实体×多维度聚合（device_history）
  const isDeviceMulti = qt === 'device_usage_multi';
  // 统一取模块级清单，避免与 generateApiUrl 的判断不一致
  // 注：通用指标查询（metrics_query）复用了「多实体接口区」中的时间模式控件
  // （apiMultiTimeModeWrap 嵌在 apiEntitiesAggRow 内），故此处一并放行让其时间参数可见；
  // generateApiUrl 中 metrics_query 有独立分支，不会走多实体的 URL 取值逻辑。
  // metrics_catalog 一并放行：复用该分支「隐藏通用控件（实体ID/房间/limit/日期模式…）」的逻辑，
  // 使其界面只剩自己的分类/关键字参数；它不会走多实体的 URL 取值（generateApiUrl 有独立分支）。
  const isMultiEntitiesApi = isMultiEntitiesApiType(qt) || qt === 'metrics_query'
    || qt === 'metrics_catalog';
  // 需要显示"粒度/返回结构"下拉的：汇聚接口 + 两类多维度聚合
  const isAggBucketVisible = isMultiBucketApiType(qt);
  // 多维度聚合族（返回结构文案为 实体→时间桶 / 时间桶→实体）
  const isMultiBucketApi = isMultiBucketApiType(qt);
  // 用电计量 RESTful API（独立路径 /power_energy）；
  // power_energy_joined 与 power_energy_multi 均走 /query 体系，不在此处理
  const isPowerApi = qt.startsWith('power_') && qt !== 'power_energy_joined'
    && qt !== 'power_energy_multi';
  // 用电量↔电表配置关联查询（走 /query?type=power_energy_joined）
  const isPowerEnergyJoined = qt === 'power_energy_joined';
  // 设备实体清单（走 /query?type=device_entities）
  const isDeviceEntities = qt === 'device_entities';
  // 用户动作查询组
  const isUserActionDaily = qt === 'user_actions_daily';
  const isUserActionRange = qt === 'user_actions_range';
  const isUserActionMonthDates = qt === 'user_actions_month_dates';
  const isUserActionHourDist = qt === 'user_actions_hour_dist';
  const isUserActionEntitySummary = qt === 'user_actions_entity_summary';
  const isUserActionUserSummary = qt === 'user_actions_user_summary';
  const isUserActionEntityLastToday = qt === 'user_actions_entity_last_today';
  const isUserAction = isUserActionDaily || isUserActionRange || isUserActionMonthDates ||
    isUserActionHourDist || isUserActionEntitySummary || isUserActionUserSummary ||
    isUserActionEntityLastToday;
  const isUserActionHasEntity = isUserActionHourDist;
  // 设备用户维度查询组（新增）
  const isDeviceUsersList = qt === 'device_users_list';
  const isDeviceUserHistory = qt === 'device_user_history';
  const isDeviceUserSummary = qt === 'device_user_summary';
  const isDeviceOnUserHistory = qt === 'device_on_user_history';
  const isDeviceOffUserHistory = qt === 'device_off_user_history';
  const isDeviceUserByDate = qt === 'device_user_by_date';
  const isDeviceUserByMonth = qt === 'device_user_by_month';
  const isDeviceUserMonthDates = qt === 'device_user_month_dates';
  const isDeviceUserQuery = isDeviceUsersList || isDeviceUserHistory || isDeviceUserSummary ||
    isDeviceOnUserHistory || isDeviceOffUserHistory || isDeviceUserByDate || isDeviceUserByMonth ||
    isDeviceUserMonthDates;
  // 需要用户输入框的（device_users_list / device_users_list 不需要）
  const isDeviceUserHasName = isDeviceUserHistory || isDeviceUserSummary ||
    isDeviceOnUserHistory || isDeviceOffUserHistory ||
    isDeviceUserByDate || isDeviceUserByMonth || isDeviceUserMonthDates;
  // 需要方向选择框的（仅按用户查记录）
  const isDeviceUserHasDir = isDeviceUserHistory;
  // 需要月份输入的（device_user_by_month / device_user_month_dates）
  const isDeviceUserHasMonth = isDeviceUserByMonth || isDeviceUserMonthDates;

  // 电费专属字段：默认隐藏，仅 electricity_standard 时显示
  document.getElementById('apiEleDayTableRow').style.display = isElectricityStandard ? '' : 'none';
  document.getElementById('apiEleMonthTableRow').style.display = isElectricityStandard ? '' : 'none';
  document.getElementById('apiEleYearTableRow').style.display = isElectricityStandard ? '' : 'none';
  document.getElementById('apiEleDayLimitRow').style.display = isElectricityStandard ? '' : 'none';
  document.getElementById('apiEleMonthLimitRow').style.display = isElectricityStandard ? '' : 'none';
  document.getElementById('apiEleYearLimitRow').style.display = isElectricityStandard ? '' : 'none';
  document.getElementById('apiEleTranslatedFieldRow').style.display = isElectricityStandard ? '' : 'none';
  // room_data_dates / all_rooms_data_dates 专用类别行：仅这两种模式显示
  document.getElementById('apiRoomDataCatRow').style.display = (isRoomDataDates || isAllRoomsDataDates) ? 'block' : 'none';

  document.getElementById('apiCategoryRow').style.display = isRoomsDaily ? 'block' : 'none';
  document.getElementById('apiMetricsRow').style.display = isRoomsMultiMetric ? 'block' : 'none';
  // 月份行：entity_data_dates / room_data_dates / all_rooms_data_dates 或 aggregate_daily 时显示
  document.getElementById('apiMonthRow').style.display = (isEntityDataDates || isRoomDataDates || isAllRoomsDataDates || isAggregateDaily) ? 'block' : 'none';
  // 年份行：aggregate_monthly 时显示
  document.getElementById('apiYearRow').style.display = isAggregateMonthly ? 'block' : 'none';
  // 日期字段行：entity_data_dates / room_data_dates / all_rooms_data_dates 或聚合查询时显示（恢复为下拉选择）
  if (isEntityDataDates || isRoomDataDates || isAllRoomsDataDates || isAggregate) {
    document.getElementById('apiDateFieldRow').style.display = 'block';
    restoreDateFieldSelect();
  } else {
    document.getElementById('apiDateFieldRow').style.display = 'none';
  }

  // 实体→网络（push）：token 即密钥、URL 自鉴权，不需要任何参数输入行
  if (isPush) {
    apiHideAllParamRows();
    generateApiUrl();
    return;
  }

  // 日积月累（ds:*）：独立路径 /daily_stats，参数区按接口动态显隐
    // 实体编组（eg:*）：独立路径 /entity_groups，参数区按接口动态渲染
    if (isExtPath) {
    // 新接口（ext）：隐藏所有常规输入行，只显示参数区（复用自定义参数区）
    apiHideAllParamRows();
    document.getElementById('apiCustomParamsRow').style.display = 'block';
    renderExtParams(isExtPath);
    return;
  }

  if (isTimerApi) {
    // 定时精灵：隐藏所有常规输入行，只显示定时专属参数区（按类型动态渲染）
    apiHideAllParamRows();
    const timerRow = document.getElementById('apiTimerRow');
    if (timerRow) timerRow.style.display = 'block';
    renderTimerParams(qt);
    return;
  }

  if (isCommApi) {
    // 通讯数据查询：隐藏所有常规输入行，只显示通讯专属参数区（按类型 + 预设动态渲染）
    apiHideAllParamRows();
    if (elCommRow) elCommRow.style.display = 'block';
    const commParts = qt.slice('comm:'.length).split(':');
    renderCommParams(commParts[0], commParts[1] || '');
    // 注：数据回填已移至「系统配置 → 📇 其他数据回填」，这里不再刷新它的状态
    return;
  }

      if (isCustomRoute) {
    // 自定义路由：隐藏所有常规输入行，只显示参数区
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    document.getElementById('apiMonthRow').style.display = 'none';
    document.getElementById('apiYearRow').style.display = 'none';
    document.getElementById('apiHealthNameRow').style.display = 'none';
    document.getElementById('apiHealthTypeRow').style.display = 'none';
    document.getElementById('apiMediaUserRow').style.display = 'none';
    document.getElementById('apiMediaIdRow').style.display = 'none';
    document.getElementById('apiMediaNameRow').style.display = 'none';
    document.getElementById('apiDeviceUserNameRow').style.display = 'none';
    document.getElementById('apiDeviceUserDirRow').style.display = 'none';
    // 显示自定义参数区
    document.getElementById('apiCustomParamsRow').style.display = 'block';
    // 加载该路由的参数（从 SQL 解析 :name）
    renderCustomRouteParams(isCustomRoutePath);
    return;
  }

  if (isVacuumHistory) {
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = '';
    document.getElementById('apiDateMode').parentNode.style.display = '';
    loadVacuumIdsForApi();
    onDateModeChange();
  } else if (isRoomsDaily) {
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').value = 'single';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'block';
    document.getElementById('apiMetricsRow').style.display = 'none';
    onRoomsDailyCategoryChange();
  } else if (isRoomsMultiMetric) {
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiDateMode').value = 'single';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'block';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'block';
  } else if (isDataPeriods) {
    // 数据可用性：设备类按实体（可逗号多选，留空=全部）；环境类按指标类型
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    // 环境类显示「指标类型」多选；设备类隐藏
    document.getElementById('apiMetricsRow').style.display = isDevicePeriods ? 'none' : 'block';
    const lvRow = document.getElementById('apiLevelRow');
    if (lvRow) lvRow.style.display = 'block';
    // 从别的类型切回来时，实体列表可能还没加载（环境指标是静态复选框，无需加载）
    if (isDevicePeriods && typeof loadApiEntitiesAndRooms === 'function') {
      loadApiEntitiesAndRooms();
    }
    onDataPeriodLevelChange();
  } else if (isEntityDataDates) {
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    // 从 vacuum_history 切换回来时需要重新加载实体列表
    loadApiEntitiesAndRooms();
  } else if (isRoomDataDates) {
    // 房间日期查询：只显示 room、category、month、date_field
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = '';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    loadApiEntitiesAndRooms();
  } else if (isAllRoomsDataDates) {
    // 全屋日期查询：只显示 category、month、date_field（不按房间过滤，不显示 room）
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    loadApiEntitiesAndRooms();
  } else if (isAggregate) {
    // 聚合查询：只显示 entity_id、对应时间输入、date_field
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    loadApiEntitiesAndRooms();
  } else if (isAggregateRoom) {
    // 房间聚合查询：显示 room、category 复选框、对应时间输入（month 或 year）
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = '';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiMonthRow').style.display = isAggregateRoomDaily ? 'block' : 'none';
    document.getElementById('apiYearRow').style.display = (isAggregateRoomMonthly || isAggregateRoomYearlyDaily) ? 'block' : 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    document.getElementById('apiRoomDataCatRow').style.display = 'block';
    loadApiEntitiesAndRooms();
  } else if (isRanking) {
    // 排行榜查询：只显示对应时间输入、limit
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = '';
    // 根据排行榜类型显示不同的时间输入
    if (qt === 'ranking_daily') {
      document.getElementById('apiDateSingle').style.display = 'block';
    } else {
      document.getElementById('apiDateSingle').style.display = 'none';
    }
    document.getElementById('apiMonthRow').style.display = (qt === 'ranking_monthly') ? 'block' : 'none';
    document.getElementById('apiYearRow').style.display = (qt === 'ranking_yearly') ? 'block' : 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
  } else if (isElectricityStandard) {
    // 标准电费数据：显示 entity_id、电费表名、条数限制
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    loadApiEntitiesAndRooms();
  } else if (isHealth) {
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    document.getElementById('apiMonthRow').style.display = 'none';
    document.getElementById('apiYearRow').style.display = 'none';
    document.getElementById('apiEleDayTableRow').style.display = 'none';
    document.getElementById('apiEleMonthTableRow').style.display = 'none';
    document.getElementById('apiEleYearTableRow').style.display = 'none';
    document.getElementById('apiEleDayLimitRow').style.display = 'none';
    document.getElementById('apiEleMonthLimitRow').style.display = 'none';
    document.getElementById('apiEleYearLimitRow').style.display = 'none';
    document.getElementById('apiEleTranslatedFieldRow').style.display = 'none';
    document.getElementById('apiHealthNameRow').style.display = '';
    document.getElementById('apiHealthTypeRow').style.display = isHealthHistory ? '' : 'none';
    document.getElementById('apiLimit').parentNode.style.display = isHealthHistory ? '' : 'none';
    document.getElementById('apiOffset').parentNode.style.display = isHealthHistory ? '' : 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = isHealthHistory ? '' : 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = isHealthHistory ? '' : 'none';
    if (isHealthHistory) {
      document.getElementById('apiDateMode').value = 'none';
      onDateModeChange();
    }
    loadHealthTypes();
  } else if (isXiaoaiHistory) {
    // 小爱对话：显示 entity_id（从 xiaoai_configs 加载）、日期模式、limit
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    document.getElementById('apiMonthRow').style.display = 'none';
    document.getElementById('apiYearRow').style.display = 'none';
    document.getElementById('apiEleDayTableRow').style.display = 'none';
    document.getElementById('apiEleMonthTableRow').style.display = 'none';
    document.getElementById('apiEleYearTableRow').style.display = 'none';
    document.getElementById('apiEleDayLimitRow').style.display = 'none';
    document.getElementById('apiEleMonthLimitRow').style.display = 'none';
    document.getElementById('apiEleYearLimitRow').style.display = 'none';
    document.getElementById('apiEleTranslatedFieldRow').style.display = 'none';
    document.getElementById('apiHealthNameRow').style.display = 'none';
    document.getElementById('apiHealthTypeRow').style.display = 'none';
    document.getElementById('apiAttrDailyRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = '';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = '';
    document.getElementById('apiDateMode').value = 'none';
    onDateModeChange();
    loadXiaoaiEntitiesForApi();
  } else if (isPrinterQuery) {
    // 打印数据查询：显示打印机统计实体下拉、月份(指定月)/日期模式(区间或单日期)
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    document.getElementById('apiYearRow').style.display = 'none';
    document.getElementById('apiEleDayTableRow').style.display = 'none';
    document.getElementById('apiEleMonthTableRow').style.display = 'none';
    document.getElementById('apiEleYearTableRow').style.display = 'none';
    document.getElementById('apiEleDayLimitRow').style.display = 'none';
    document.getElementById('apiEleMonthLimitRow').style.display = 'none';
    document.getElementById('apiEleYearLimitRow').style.display = 'none';
    document.getElementById('apiEleTranslatedFieldRow').style.display = 'none';
    document.getElementById('apiHealthNameRow').style.display = 'none';
    document.getElementById('apiHealthTypeRow').style.display = 'none';
    document.getElementById('apiAttrDailyRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiMonthRow').style.display = isPrinterMonth ? 'block' : 'none';
    document.getElementById('apiDateMode').parentNode.style.display =
      (isPrinterRange || isPrinterDetail) ? '' : 'none';
    if (isPrinterRange || isPrinterDetail) {
      document.getElementById('apiDateMode').value = isPrinterRange ? 'range' : 'single';
      onDateModeChange();
    }
    loadPrinterEntitiesForApi();
  } else if (isAttrDaily) {
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiAttrDailyRow').style.display = '';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    document.getElementById('apiMonthRow').style.display = '';
    document.getElementById('apiYearRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = '';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    // attr_daily 下日期字段改为文本输入框
    switchDateFieldToInput();
    loadApiEntitiesAndRooms();
    loadAttrDailyTypes();
  } else if (isMediaApi) {
    // 音乐媒体：隐藏所有常规控件，只显示对应专用字段
    _hideAllApiFormRows();
    _showMediaApiRows(qt);
  } else if (isReportSearch) {
    // 实体上报复合查询：显示动态条件区（字段/匹配方式/值/AND/OR + limit/offset/排序）
    _hideAllApiFormRows();
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiReportSearchRow').style.display = 'block';
    if (document.querySelectorAll('#reportCondList .rep-cond').length === 0) {
      _addReportCondRow();
    }
  } else if (isReportAutoEntities) {
    // 实体上报：自动化实体列表，无参数，仅 key
    _hideAllApiFormRows();
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
  } else if (isAutoApi) {
    // 简单自动化：隐藏常规控件，显示对应专用字段 + 列表类的 limit/offset
    _hideAllApiFormRows();
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    // auto_list/auto_logs：limit/offset 分页；auto_lookup：limit 限制最近执行记录条数
    const isAutoList = (qt === 'auto_list' || qt === 'auto_logs' || qt === 'auto_lookup');
    document.getElementById('apiLimit').parentNode.style.display = isAutoList ? '' : 'none';
    document.getElementById('apiOffset').parentNode.style.display = (qt === 'auto_list' || qt === 'auto_logs') ? '' : 'none';
    // 日期：auto_lookup / auto_logs 支持指定日期（过滤执行记录）
    const isAutoDate = (qt === 'auto_lookup' || qt === 'auto_logs');
    document.getElementById('apiDateMode').parentNode.style.display = isAutoDate ? '' : 'none';
    document.getElementById('apiDateMode').value = isAutoDate ? 'single' : 'none';
    onDateModeChange();
    _showAutoApiRows(qt);
  } else if (isDeviceEntities) {
    // 设备实体清单：显示 实体ID / 房间（均可选，模糊/精确过滤）
    _hideAllApiFormRows();
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = '';
  } else if (isPowerEnergyJoined) {
    // 用电量↔电表配置关联：显示 实体ID(可多值逗号) / 单日期或区间 / limit
    _hideAllApiFormRows();
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiLimit').parentNode.style.display = '';
    document.getElementById('apiDateMode').parentNode.style.display = '';
    document.getElementById('apiDateMode').value = 'none';
    onDateModeChange();
  } else if (isPowerApi) {
    // 用电计量：显示 实体ID / 房间 / 单日期（daily 填日期、monthly 填 YYYY-MM、yearly 填 YYYY、range 填起始日）
    _hideAllApiFormRows();
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = '';
    if (qt === 'power_configs') {
      // 登记列表无需实体/房间/日期
      document.getElementById('apiEntityId').parentNode.style.display = 'none';
      document.getElementById('apiRoom').parentNode.style.display = 'none';
      document.getElementById('apiDateMode').parentNode.style.display = 'none';
      onDateModeChange();
    } else {
      document.getElementById('apiDateMode').parentNode.style.display = '';
      document.getElementById('apiDateMode').value = 'single';
      onDateModeChange();
    }
  } else if (isUserAction) {
    // 用户动作查询组：显示实体/日期/月份/limit，隐藏表格/offset/orderBy/fields
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display =
      (isUserActionDaily || isUserActionRange || isUserActionEntitySummary) ? '' : 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiMonthRow').style.display = isUserActionMonthDates ? '' : 'none';
    document.getElementById('apiYearRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    // 日期模式：daily=single、range=range、其余 none
    document.getElementById('apiDateMode').parentNode.style.display =
      (isUserActionDaily || isUserActionRange) ? '' : 'none';
    document.getElementById('apiDateMode').value =
      isUserActionDaily ? 'single' : (isUserActionRange ? 'range' : 'none');
    onDateModeChange();
    // 填充用户动作查询可用的实体列表
    if (typeof loadUserActionEntitiesForApi === 'function') loadUserActionEntitiesForApi();
  } else if (isDeviceUserQuery) {
    // 设备用户维度查询组：显示 entity_id/room/日期模式/limit，用户/方向专用控件
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = '';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    document.getElementById('apiMonthRow').style.display = 'none';
    document.getElementById('apiYearRow').style.display = 'none';
    document.getElementById('apiHealthNameRow').style.display = 'none';
    document.getElementById('apiHealthTypeRow').style.display = 'none';
    document.getElementById('apiAttrDailyRow').style.display = 'none';
    document.getElementById('apiEleDayTableRow').style.display = 'none';
    document.getElementById('apiEleMonthTableRow').style.display = 'none';
    document.getElementById('apiEleYearTableRow').style.display = 'none';
    document.getElementById('apiEleDayLimitRow').style.display = 'none';
    document.getElementById('apiEleMonthLimitRow').style.display = 'none';
    document.getElementById('apiEleYearLimitRow').style.display = 'none';
    document.getElementById('apiEleTranslatedFieldRow').style.display = 'none';
    // 用户输入框：除 device_users_list 外均显示
    document.getElementById('apiDeviceUserNameRow').style.display = isDeviceUserHasName ? '' : 'none';
    // 方向选择框：仅按用户查记录时显示
    document.getElementById('apiDeviceUserDirRow').style.display = isDeviceUserHasDir ? '' : 'none';
    // 月份查询（device_user_by_month / device_user_month_dates）：显示月份输入，隐藏日期模式
    document.getElementById('apiMonthRow').style.display = isDeviceUserHasMonth ? 'block' : 'none';
    document.getElementById('apiYearRow').style.display = 'none';
    // 日期模式：device_user_by_date 强制单日期；月份查询隐藏；其余支持单日/范围/不限
    document.getElementById('apiDateMode').parentNode.style.display = isDeviceUserHasMonth ? 'none' : '';
    document.getElementById('apiDateMode').value = isDeviceUserByDate ? 'single' : 'none';
    onDateModeChange();
    loadApiEntitiesAndRooms();
  } else if (isMultiEntitiesApi) {
    // 多实体接口：显示多实体 + 时间段 区（汇聚接口另显粒度；日期/时段接口显示分组方式）
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDeviceUserNameRow').style.display = 'none';
    document.getElementById('apiDeviceUserDirRow').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    document.getElementById('apiMonthRow').style.display = 'none';
    document.getElementById('apiYearRow').style.display = 'none';
    document.getElementById('apiHourRow').style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    document.getElementById('apiEntitiesAggRow').style.display = 'block';
    document.getElementById('apiAggBucketWrap').style.display = isAggBucketVisible ? '' : 'none';
    document.getElementById('apiAggViewWrap').style.display = isAggBucketVisible ? '' : 'none';
    // 用电量聚合：返回结构文案与 entities_period_agg 不同（无 running，单位为 kWh）
    // ---- 时间模式选择：多维度聚合（用时/用电、用电量）+ 设备类明细 ----
    // 注意：这里必须调用模块级判定函数，
    // 不能引用 generateApiUrl() 里的局部变量（会 ReferenceError，
    // 导致本函数从此处起整体中断，UI 不更新）
    const isBucketMode = isMultiBucketApiType(qt);
    // 支持"全部/时间段/指定日/指定月/指定年"的接口：
    //   多维度聚合族 + 设备类明细 + entities_dates(多实体有数据日期) 等
    //   —— 后端 _fetch_usage_rows / _usage_range_params 均支持 date/month/year
    const isTimeModeApi = isBucketMode || isDevDetailApiType(qt)
      || qt === 'entities_dates' || qt === 'device_last_used'
      || qt === 'timeline' || qt === 'room_occupancy' || qt === 'metrics_query';
    const elTimeModeWrap = document.getElementById('apiMultiTimeModeWrap');
    if (elTimeModeWrap) {
      if (isTimeModeApi) {
        elTimeModeWrap.style.display = '';
        const sel = document.getElementById('apiMultiTimeMode');
        // 首次进入该模式时默认"时间段"，保持与原有交互一致
        if (sel && !sel.value) sel.value = 'range';
        // 「最近 N 天（窗口）」仅 device_last_used 可用（按接口显隐 option 并按需回落）
        syncMultiTimeOptions(qt);
        onMultiTimeModeChange();
      } else {
        elTimeModeWrap.style.display = 'none';
        const vw = document.getElementById('apiMultiTimeValueWrap');
        if (vw) vw.style.display = 'none';
        const r1 = document.getElementById('apiAggRangeWrap');
        const r2 = document.getElementById('apiAggRangeWrap2');
        if (r1) r1.style.display = '';
        if (r2) r2.style.display = '';
      }
    }

    // ---- 设备类扩展接口：scope（合计/历史同期）/ 分页（明细） ----
    const isDevScope = isDevScopeApiType(qt);
    const isDevDetail = isDevDetailApiType(qt);
    const elDevScopeWrap = document.getElementById('apiDevScopeWrap');
    const elDevScopeSel = document.getElementById('apiDevScope');
    if (elDevScopeWrap && elDevScopeSel) {
      if (isDevScope) {
        // 合计：all|year|month|date；历史同期：today|month
        const opts = (qt === 'device_usage_history')
          ? [['today', '历史今日（历年同月同日）'], ['month', '历史本月（历年同月）']]
          : [['all', '全部时间'], ['year', '指定年'], ['month', '指定月'], ['date', '指定日']];
        const cur = elDevScopeSel.value;
        elDevScopeSel.innerHTML = opts.map(function (o) {
          return '<option value="' + o[0] + '">' + o[1] + '</option>';
        }).join('');
        elDevScopeSel.value = opts.some(function (o) { return o[0] === cur; }) ? cur : opts[0][0];
        elDevScopeWrap.style.display = '';
        const elDevScopeLabel = document.getElementById('apiDevScopeLabel');
        if (elDevScopeLabel) {
          elDevScopeLabel.textContent = (qt === 'device_usage_history') ? '同期范围' : '统计范围';
        }
        onDevScopeChange();
      } else {
        elDevScopeWrap.style.display = 'none';
        const st = document.getElementById('apiDevScopeTimeWrap');
        if (st) st.style.display = 'none';
      }
    }
    const elDevLimitWrap = document.getElementById('apiDevLimitWrap');
    if (elDevLimitWrap) elDevLimitWrap.style.display = isDevDetail ? 'flex' : 'none';

    // ---- 近期使用设备（device_last_used）：过滤开关 / 只看运行中 / 返回明细 ----
    // 窗口天数已并入「时间模式 → 最近 N 天（窗口）」（见 syncMultiTimeOptions）
    const isRecentApi = (qt === 'device_last_used');
    const elRecentOptsWrap = document.getElementById('apiRecentOptsWrap');
    if (elRecentOptsWrap) elRecentOptsWrap.style.display = isRecentApi ? 'flex' : 'none';

    // ---- 家庭洞察（timeline / room_occupancy）专属参数区 ----
    const elTlWrap = document.getElementById('apiTlWrap');
    if (elTlWrap) elTlWrap.style.display = (qt === 'timeline') ? 'flex' : 'none';
    const elRoWrap = document.getElementById('apiRoWrap');
    if (elRoWrap) elRoWrap.style.display = (qt === 'room_occupancy') ? 'flex' : 'none';

    const elAggLabel = document.getElementById('apiEntitiesAggLabel');
    if (elAggLabel) {
      if (isPowerMulti) {
        elAggLabel.textContent = '用电量多实体聚合（entities 逗号分隔，留空 = 全部；power_energy_daily，单位 kWh）';
      } else if (isDeviceMulti) {
        elAggLabel.textContent = '设备用时/用电多实体聚合（entities 逗号分隔，留空 = 全部；device_history，含时长与用电）';
      } else if (qt === 'device_usage_detail') {
        elAggLabel.textContent = '多实体明细（entities 逗号分隔，留空 = 全部；不聚合，返回每条开关记录，时间模式见下方）';
      } else if (qt === 'device_usage_total') {
        elAggLabel.textContent = '多实体合计（entities 逗号分隔，留空 = 全部；按 年/月/日/全部 汇总）';
      } else if (qt === 'device_usage_history') {
        elAggLabel.textContent = '多实体历史同期（entities 逗号分隔，留空 = 全部；历史今日 / 历史本月）';
      } else if (qt === 'device_usage_avg') {
        elAggLabel.textContent = '多实体平均指标（entities 逗号分隔，留空 = 全部；平均每日次数/时长、平均每次时长）';
      } else if (qt === 'device_last_used') {
        elAggLabel.textContent = '近期使用设备（entities 逗号分隔，留空 = 全部；每实体一条，取最近一次使用时间，含次数/时长/用电）';
      } else if (qt === 'timeline') {
        elAggLabel.textContent = '统一事件流（时间模式选「指定日/时间段」；来源不勾选 = 全部；设备事件可选仅开启/仅关闭；entities 过滤实体）';
      } else if (qt === 'room_occupancy') {
        elAggLabel.textContent = '房间占用排行（数据源 name="人在"；严谨口径 = 同房间重叠区间先并集；可选按日/小时分解与门户事件）';
      } else {
        elAggLabel.textContent = '多实体接口（entities 逗号分隔，留空 = 全部；时间段可选）';
      }
    }
    const elAggView = document.getElementById('apiAggView');
    if (elAggView) {
      if (isPowerMulti) {
        elAggView.options[0].text = '实体→时间桶（每实体含 kwh 系列）';
        elAggView.options[1].text = '时间桶→实体（每桶含各实体 kwh）';
      } else if (isDeviceMulti) {
        elAggView.options[0].text = '实体→时间桶（每实体含 次数/时长/用电 系列）';
        elAggView.options[1].text = '时间桶→实体（每桶含各设备 次数/时长/用电）';
      } else {
        elAggView.options[0].text = '实体→日期（每实体含系列）';
        elAggView.options[1].text = '日期→实体（日期唯一，实体含 running）';
      }
    }
    document.getElementById('apiGridDimWrap').style.display = isEntitiesWeekly ? '' : 'none';
    document.getElementById('apiMultiGroupWrap').style.display = (isEntitiesDates || isEntitiesHours || isEntitiesWeekly) ? '' : 'none';
    // 「按日期数量」相关的两个分组方式仅对 entities_dates 有效（其余接口无此语义）
    syncMultiGroupOptions(qt);
  } else if (isEntityHourDates) {
    // 设备小时开启日期：实体ID + 小时(必填) + 可选时间范围（全部历史/年/月/指定日期/起止范围）
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDeviceUserNameRow').style.display = 'none';
    document.getElementById('apiDeviceUserDirRow').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    document.getElementById('apiMonthRow').style.display = 'block';
    document.getElementById('apiYearRow').style.display = 'block';
    document.getElementById('apiHourRow').style.display = 'block';
    document.getElementById('apiDateMode').parentNode.style.display = '';
    document.getElementById('apiDateMode').value = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    loadApiEntitiesAndRooms();
  } else if (isEntityHourDist) {
    // 实体时段分布：实体ID + 可选时间范围（全部历史/年/月/指定日期/起止范围）
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDeviceUserNameRow').style.display = 'none';
    document.getElementById('apiDeviceUserDirRow').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    document.getElementById('apiMonthRow').style.display = 'block';
    document.getElementById('apiYearRow').style.display = 'block';
    document.getElementById('apiDateMode').parentNode.style.display = '';
    document.getElementById('apiDateMode').value = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    loadApiEntitiesAndRooms();
  } else if (isEntitiesDailyMonth) {
    // 全部实体按月按日：只需 月份，隐藏其余常规参数
    document.getElementById('apiEntityId').parentNode.style.display = 'none';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDeviceUserNameRow').style.display = 'none';
    document.getElementById('apiDeviceUserDirRow').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    document.getElementById('apiMonthRow').style.display = 'block';
    document.getElementById('apiYearRow').style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    loadApiEntitiesAndRooms();
  } else if (isEntityDaily) {
    // 实体按日用电：只需 实体ID（+ 指定年时显示年份输入），隐藏其余常规参数
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = 'none';
    document.getElementById('apiTableRow').style.display = 'none';
    document.getElementById('apiLimit').parentNode.style.display = 'none';
    document.getElementById('apiOffset').parentNode.style.display = 'none';
    document.getElementById('apiOrderBy').parentNode.style.display = 'none';
    document.getElementById('apiFields').parentNode.style.display = 'none';
    document.getElementById('apiDeviceUserNameRow').style.display = 'none';
    document.getElementById('apiDeviceUserDirRow').style.display = 'none';
    document.getElementById('apiCategoryRow').style.display = 'none';
    document.getElementById('apiMetricsRow').style.display = 'none';
    document.getElementById('apiDateFieldRow').style.display = 'none';
    document.getElementById('apiMonthRow').style.display = 'none';
    document.getElementById('apiYearRow').style.display = isEntityDailyByYear ? 'block' : 'none';
    document.getElementById('apiDateMode').parentNode.style.display = 'none';
    document.getElementById('apiDateSingle').style.display = 'none';
    document.getElementById('apiDateRange').style.display = 'none';
    loadApiEntitiesAndRooms();
  } else {
    document.getElementById('apiEntityId').parentNode.style.display = '';
    document.getElementById('apiRoom').parentNode.style.display = '';
    document.getElementById('apiTableRow').style.display = '';
    document.getElementById('apiLimit').parentNode.style.display = '';
    document.getElementById('apiOffset').parentNode.style.display = '';
    document.getElementById('apiOrderBy').parentNode.style.display = '';
    document.getElementById('apiFields').parentNode.style.display = '';
    document.getElementById('apiDeviceUserNameRow').style.display = 'none';
    document.getElementById('apiDeviceUserDirRow').style.display = 'none';
    document.getElementById('apiDateMode').parentNode.style.display = '';
    document.getElementById('apiDateMode').value = 'none';
    restoreDateFieldSelect();
    onDateModeChange();
  }

  if (qt === 'attr_history' || qt === 'attr_latest') {
    loadAttrTypesForApi();
  } else if (qt === 'env_history' || qt === 'env_latest') {
    populateApiTableCbs(['temperature','humidity','pm25','co2','power','sensor']);
  }

  // 全屋用电/用时：隐藏常规控件，仅保留「范围选择 + 取值」
  if (isWholeHouseUsage) {
    if (typeof _hideAllApiFormRows === 'function') _hideAllApiFormRows();
    const whRow = document.getElementById('apiWhScopeRow');
    if (whRow) whRow.style.display = 'block';
  }

  generateApiUrl();
}

function onRoomsDailyCategoryChange() {
  const cat = document.getElementById('apiCategory').value;
  document.getElementById('apiTableCbs').innerHTML = '';
  document.getElementById('apiTableRow').style.display = cat === 'device' ? 'none' : '';
  if (cat === 'attribute') {
    loadAttrTypesForApi();
  } else if (cat === 'environment') {
    populateApiTableCbs(['temperature','humidity','pm25','co2','power','sensor']);
  }
  generateApiUrl();
}

function onDateModeChange() {
  const mode = document.getElementById('apiDateMode').value;
  document.getElementById('apiDateSingle').style.display = mode === 'single' ? 'block' : 'none';
  document.getElementById('apiDateRange').style.display = mode === 'range' ? 'block' : 'none';
  generateApiUrl();
}

// 全屋用电/用时：按 年/月/日 切换输入控件类型
function onApiWhScopeChange() {
  const scope = document.getElementById('apiWhScope').value;
  const val = document.getElementById('apiWhVal');
  if (!val) return;
  if (scope === 'year') { val.type = 'number'; val.min = 2020; val.max = 2099; val.placeholder = '2026'; }
  else if (scope === 'month') { val.type = 'month'; val.min = ''; val.max = ''; val.placeholder = '2026-01'; }
  else { val.type = 'date'; val.min = ''; val.max = ''; val.placeholder = '2026-01-01'; }
  generateApiUrl();
}

// ==============================
//  日期字段控件切换（attr_daily用文本输入，其他用下拉）
// ==============================
var _savedDateFieldSelect = null; // 保存下拉的HTML，用于恢复

function switchDateFieldToInput() {
  var container = document.getElementById('apiDateFieldRow');
  var select = document.getElementById('apiDateField');
  if (!select || select.tagName !== 'SELECT') return;
  _savedDateFieldSelect = select.outerHTML;
  var input = document.createElement('input');
  input.type = 'text';
  input.id = 'apiDateField';
  input.placeholder = 'datetime';
  input.style.width = '100%';
  input.oninput = generateApiUrl;
  select.parentNode.replaceChild(input, select);
}

function restoreDateFieldSelect() {
  var el = document.getElementById('apiDateField');
  if (!el || el.tagName === 'SELECT') return;
  if (_savedDateFieldSelect) {
    el.outerHTML = _savedDateFieldSelect;
    _savedDateFieldSelect = null;
  }
}

async function loadAttrTypesForApi() {
  try {
    const json = await HdsBoot.fetchJSON('/api/ha_data_store/attr_types');
    const names = (json.data||[]).map(t => ({value: t.type_name, label: 'attr_' + t.type_name}));
    populateApiTableCbs(names);
  } catch(e) {}
}

// 属性按日分组：加载属性类型下拉（单选）
async function loadAttrDailyTypes() {
  const sel = document.getElementById('apiAttrDailyType');
  sel.innerHTML = '<option value="">-- 请选择 --</option>';
  try {
    const json = await HdsBoot.fetchJSON('/api/ha_data_store/attr_types');
    (json.data||[]).forEach(t => {
      const v = t.type_name;
      sel.innerHTML += '<option value="' + escAttr(v) + '">attr_' + escHtml(v) + '</option>';
    });
  } catch(e) {}
}

// 属性按日分组：选中类型后刷新URL（日期字段由用户手动输入）
async function onAttrDailyTypeChange() {
  generateApiUrl();
}

async function loadVacuumIdsForApi() {
  const sel = document.getElementById('apiEntityId');
  sel.innerHTML = '<option value="">-- 全部 --</option>';
  try {
    const resp = await fetch(VACUUM_CONFIGS_API);
    const json = await resp.json();
    (json.data||[]).forEach(c => {
      sel.innerHTML += '<option value="' + escAttr(c.vacuum_id) + '">' + escHtml(c.vacuum_id) + '</option>';
    });
  } catch(e) {}
  generateApiUrl();
}

async function loadXiaoaiEntitiesForApi() {
  const sel = document.getElementById('apiEntityId');
  sel.innerHTML = '<option value="">-- 请选择 --</option>';
  try {
    const resp = await fetch(XIAOAI_API);
    const json = await resp.json();
    (json.data||[]).forEach(c => {
      const label = c.name ? c.entity_id + ' (' + c.name + ')' : c.entity_id;
      sel.innerHTML += '<option value="' + escAttr(c.entity_id) + '">' + escHtml(label) + '</option>';
    });
  } catch(e) {}
  generateApiUrl();
}

async function loadPrinterEntitiesForApi() {
  const sel = document.getElementById('apiEntityId');
  sel.innerHTML = '<option value="">-- 请选择 --</option>';
  try {
    const resp = await fetch(PRINTER_API);
    const json = await resp.json();
    (json.data||[]).forEach(c => {
      if (!c.stats_entity) return;
      const label = c.name ? c.stats_entity + ' (' + c.name + ')' : c.stats_entity;
      sel.innerHTML += '<option value="' + escAttr(c.stats_entity) + '">' + escHtml(label) + '</option>';
    });
  } catch(e) {}
  generateApiUrl();
}

// 用户动作查询：填充可查询实体列表（来自 user_actions 表实体排行接口）
async function loadUserActionEntitiesForApi() {
  const sel = document.getElementById('apiEntityId');
  const prev = sel.value;
  sel.innerHTML = '<option value="">-- 全部 --</option>';
  if (!selectedApiKey) {
    // 无 Key 时后端必然返回 403，直接提示，避免 "Unexpected end of JSON input"
    sel.innerHTML += '<option value="">（请先在"API 密钥"面板选择有效 Key）</option>';
    console.warn('[hds] 未选择 API Key，跳过实体列表加载');
    if (prev) sel.value = prev;
    generateApiUrl();
    return;
  }
  try {
    const base = '/api/ha_data_store/query';
    const sep = base.includes('?') ? '&' : '?';
    const url = BASE_PATH + base + sep + 'type=user_actions_entity_summary' +
      '&key=' + encodeURIComponent(selectedApiKey) +
      '&limit=500';
    const resp = await fetch(url);
    const json = await resp.json();
    if (!resp.ok || !json || !json.success) {
      const errMsg = (json && json.error) || ('HTTP ' + resp.status);
      sel.innerHTML += '<option value="">（加载失败：' + escHtml(String(errMsg)) + '）</option>';
      console.error('[hds] 加载用户动作实体失败：', json);
      if (prev) sel.value = prev;
      generateApiUrl();
      return;
    }
    const devices = (json.data && json.data.devices) || [];
    if (!devices.length) {
      // 表为空：提示用户，避免误以为 bug
      sel.innerHTML += '<option value="">（无操作记录，请确认前端已上报）</option>';
      console.warn('[hds] user_actions 表无实体数据，接口返回：', json);
    }
    devices.forEach(d => {
      if (!d.entity_id) return;
      const label = d.name ? d.entity_id + ' (' + d.name + ')' : d.entity_id;
      sel.innerHTML += '<option value="' + escAttr(d.entity_id) + '">' + escHtml(label) + '</option>';
    });
  } catch(e) {
    sel.innerHTML += '<option value="">（实体加载失败：' + escHtml(String(e && e.message || e)) + '）</option>';
    console.error('[hds] 加载用户动作实体失败：', e);
  }
  // 尽量保持之前选择
  if (prev) sel.value = prev;
  generateApiUrl();
}

async function loadHealthTypes() {
  const typeSel = document.getElementById('apiHealthType');
  const nameSel = document.getElementById('apiHealthName');
  typeSel.innerHTML = '<option value="">-- 全部 --</option>';
  nameSel.innerHTML = '<option value="">-- 全部 --</option>';
  try {
    const resp = await fetch('/api/ha_data_store/health/types');
    const json = await resp.json();
    const data = json.data || {};
    (data.types||[]).forEach(t => {
      typeSel.innerHTML += '<option value="' + escAttr(t) + '">' + escHtml(t) + '</option>';
    });
    (data.names||[]).forEach(n => {
      nameSel.innerHTML += '<option value="' + escAttr(n) + '">' + escHtml(n) + '</option>';
    });
  } catch(e) {}
  generateApiUrl();
}

// 文件接收：本页直接上传测试（multipart / 字段名 file）。
// ⚠️ 不要手动设 Content-Type —— 必须让浏览器自己补 multipart boundary。
async function doFileUploadTest() {
  const box = document.getElementById('apiFileResult');
  const input = document.getElementById('apiFileInput');
  if (!box || !input) return;
  box.style.display = 'block';
  if (!input.files || !input.files.length) { box.textContent = '请先选择文件'; return; }
  const url = document.getElementById('apiUrlOutput').value;
  if (!url) { box.textContent = '地址为空：请先选择「上传文件」并确认已选 API Key'; return; }
  const fd = new FormData();
  fd.append('file', input.files[0]);
  box.textContent = '上传中…（' + (input.files[0].size / 1048576).toFixed(2) + ' MB）';
  try {
    const resp = await fetch(url, { method: 'POST', body: fd });
    const text = await resp.text();
    let pretty = text;
    try { pretty = JSON.stringify(JSON.parse(text), null, 2); } catch (e) {}
    box.textContent = 'HTTP ' + resp.status + '\n' + pretty;
    // 成功则回填 id，便于接着测下载 / 删除
    try {
      const json = JSON.parse(text);
      const idEl = document.getElementById('apiFileId');
      if (json && json.id && idEl) idEl.value = json.id;
    } catch (e) {}
  } catch (e) {
    box.textContent = '上传失败：' + (e && e.message ? e.message : e);
  }
}

// ==============================
//  一生足迹 API 说明（方法 / 参数 / curl / 返回）
// ==============================
const FP_API_META = {
  fp_periods: {
    m: 'GET', d: '有数据的年 / 年月清单（带点数与里程），供级联下拉',
    p: [['user', '否', '留空 = 全部用户']],
    r: '{"success":true,"years":[{"year":"2026","points":303866,"distance_km":12345.6}],\n "months":[{"month":"2026-11","points":2095,"distance_km":97.2}]}',
  },
  fp_month_days: {
    m: 'GET', d: '某月每天的点数 / 里程 / 首末时间（日历与柱状图）',
    p: [['user', '否', ''], ['month', '是', 'YYYY-MM，缺省=本月']],
    r: '{"success":true,"days":[{"date":"2026-11-27","point_count":2095,\n "distance_km":175.7,"start_time":"00:00:00","end_time":"22:34:24"}]}',
  },
  fp_day: {
    m: 'GET', d: '指定日的全部点（不抽稀）+ 日汇总；format=geojson 给地图直接用',
    p: [['user', '否', ''], ['date', '否', 'YYYY-MM-DD，缺省=今天'], ['format', '否', 'json / geojson'], ['limit', '否', '0=全量（默认）']],
    r: '{"success":true,"daily":{...},"points":[{"ts":...,"time":"00:00:00",\n "lon":107.128074,"lat":34.643281,"alt":732.2,"acc":20.1,"speed":0,"transport":"walk","district":"兴平市"}]}',
  },
  fp_summary: {
    m: 'GET', d: '按 日 / 月 / 年 合计点数、里程、活跃天数',
    p: [['user', '否', ''], ['scope', '是', 'date / month / year'], ['date|month|year', '是', '按 scope 传对应值']],
    r: '{"success":true,"scope":"year","value":"2025","point_count":...,"distance_km":...,"active_days":...}',
  },
  fp_distance_by_day: {
    m: 'GET', d: '区间内逐日里程（缺失日期补 0），趋势图用',
    p: [['user', '否', ''], ['start', '是', 'YYYY-MM-DD'], ['end', '是', 'YYYY-MM-DD']],
    r: '{"success":true,"series":[{"date":"2026-11-01","point_count":0,"distance_km":0}]}',
  },
  fp_calendar: {
    m: 'GET', d: '某年某月的日历日值（每格点数/里程）',
    p: [['user', '否', ''], ['month', '是', 'YYYY-MM']],
    r: '{"success":true,"days":[{"date":"2026-11-27","point_count":2095,"distance_km":175.7}]}',
  },
  fp_last: {
    m: 'GET', d: '最新一个点（实时位置）',
    p: [['user', '否', '']],
    r: '{"success":true,"point":{"ts":...,"time":"2026-11-30 12:50:16","lon":...,"lat":...}}',
  },
  fp_users: {
    m: 'GET', d: '用户清单 + 点数 / 天数 / 里程 / 关联配置',
    p: [],
    r: '{"success":true,"users":["me"],"items":[{"user":"me","point_count":303866,"days":696,"distance_km":...,"config_ids":["pobaby"]}]}',
  },
  fp_routes: {
    m: 'GET', d: '常走线路：把每天「起点→终点」按 500 米网格聚类，统计走几次、平均里程/时长',
    p: [['user', '否', ''], ['start|end', '否', 'YYYY-MM-DD，缺省=全部'], ['min_times', '否', '至少出现几次（默认 2）'], ['grid', '否', '网格度（默认 0.005 ≈ 500 米）']],
    r: '{"success":true,"routes":[{"start_lon":107.12,"start_lat":34.64,"end_lon":109.0,"end_lat":34.3,\n "times":18,"avg_distance_km":175.7,"avg_minutes":642,"last_date":"2026-11-25"}]}',
  },
  fp_stay_points: {
    m: 'GET', d: '常去地点：连续点停留在 200 米内 ≥20 分钟记为一次驻留，按位置聚合',
    p: [['user', '否', ''], ['start|end', '否', ''], ['radius', '否', '米（默认 200）'], ['min_minutes', '否', '分钟（默认 20）'], ['limit', '否', '默认 30']],
    r: '{"success":true,"points":[{"lon":107.12,"lat":34.64,"visits":42,"total_minutes":3120,\n "days":30,"first_date":"2026-01-02","last_date":"2026-11-25"}]}',
  },
  fp_pattern: {
    m: 'GET', d: '出行规律：24 小时点数/移动分钟 + 周一~周日里程/天数（0=周日）',
    p: [['user', '否', ''], ['start|end', '否', '']],
    r: '{"success":true,"hours":[{"hour":8,"points":1200,"moving_minutes":45}],\n "weekdays":[{"weekday":1,"days":52,"distance_km":1234.5}]}',
  },
  fp_overview: {
    m: 'GET', d: '总览：总点数/天数/里程、时间范围、最长一天、最常出现的省',
    p: [['user', '否', '']],
    r: '{"success":true,"points":303866,"days":696,"distance_km":12345.6,\n "first_date":"2024-12-15","last_date":"2026-11-29","longest_date":"2025-07-05","longest_km":312.4,"top_province":"陕西省"}',
  },
  fp_region_stats: {
    m: 'GET', d: '按行政区（省/市/区县）统计点数与天数',
    p: [['user', '否', ''], ['scope', '是', 'date / month / year'], ['date|month|year', '是', '按 scope 传']],
    r: '{"success":true,"groups":[{"province":"陕西省","city":"西安市","district":"未央区","points":1200,"days":12}]}',
  },
  fp_timeline: {
    m: 'GET', d: '当日事件流：足迹（每 5 分钟采样 1 点）+ 通讯 + 账单，按时间排序',
    p: [['date', '是', 'YYYY-MM-DD'], ['user', '否', '留空 = 全部用户'], ['limit / fp_limit / comm_limit / bill_limit', '否', '各段条数上限（默认 1000）'], ['content_len', '否', '通讯正文截断字数，0 = 全文'], ['channels', '否', '通讯 channel 白名单（如 语音,短信）'], ['summary', '否', '1/0 是否返回分类汇总（默认 1）'], ['with_region', '否', '1 = 每条事件附加 province / city / district（默认 0，旧输出不变）']],
    r: '{"success":true,"date":"2026-11-27","items":[{"type":"footprint","time":"2026-11-27 09:40:14",\n "province":"陕西省","city":"宝鸡市","district":"千阳县",...}],"count":3}',
  },
  unified_day: {
    m: 'GET', d: '联合查询：某天足迹 + 通讯 + 账单明细（字段可选）',
    p: [['date', '是', 'YYYY-MM-DD'], ['user', '否', ''], ['sections', '否', 'footprint,comm,bill（默认全部）'], ['footprint_fields / comm_fields / bill_fields', '否', '字段白名单，可含 province / city / district'], ['with_region', '否', '1 = 三段字段集末尾追加 province / city / district（默认 0）'], ['limit', '否', '每段上限（默认 500）']],
    r: '{"success":true,"footprint":{"fields":["time","lon","lat",...,"province","city","district"],"points":[...]},\n "comm":{"items":[...]},"bill":{"items":[...]}}',
  },
  fp_cities_summary: {
    m: 'GET', d: '到访城市汇总：足迹 + 通讯 + 账单，按地点并集（默认城市级）',
    p: [['user', '否', '留空 = 全部用户'], ['blocks', '否', 'top（默认）/ recent / both / none'], ['block_limit', '否', '到访块条数（默认 10，上限 50）'], ['level', '否', 'city（默认） / district（按城市×区县拆分，items 增加 district 字段）'], ['with_district', '否', '1 = 等价于 level=district（别名，默认 0）']],
    r: '{"success":true,"level":"district","items":[{"province":"陕西省","city":"西安市",\n "district":"雁塔区","kinds":{...},"footprint":{...},"comm":{...},"bill":{...}}]}',
  },
  fp_city_drilldown: {
    m: 'GET', d: '城市里程逐级下钻：每个时间桶返回涉及的省/市/县与里程（全部→年、年→月、月→日、日→小时）',
    p: [['user', '否', '留空 = 全部用户'], ['scope', '否', 'all（按年，默认）/ year（按月）/ month（按日）/ day（按小时）'], ['value', '否', 'scope=year 用 YYYY；month 用 YYYY-MM；day 用 YYYY-MM-DD；all 可不传'], ['level', '否', 'province / city（默认）/ district'], ['fill', '否', '1 = 补齐空时间桶；默认 0 只返回有数据的桶']],
    r: '{"success":true,"scope":"year","value":"2026","level":"city","bucket_type":"month",\n "buckets":[{"period":"2026-11","distance_m":12345.6,"distance_km":12.346,"point_count":88,\n "regions":[{"province":"陕西省","city":"西安市","distance_m":12000,"distance_km":12.0,"point_count":80}]}]}',
  },
  fp_daily_regions: {
    m: 'GET', d: '按日期返回每日里程与地点（行政区级别可选省市县）',
    p: [['user', '否', '留空 = 全部用户'], ['start / end', '否', 'YYYY-MM-DD；都可省略（= 全部数据）'], ['level', '否', 'province / city（默认）/ district'], ['fill', '否', '1 = 补齐 start~end（或数据首末日期）之间无数据日期；默认 0']],
    r: '{"success":true,"level":"city","items":[{"date":"2026-11-27","distance_m":12345.6,\n "distance_km":12.346,"point_count":88,"regions_distance_m":12000,"regions_point_count":80,\n "regions":[{"province":"陕西省","city":"西安市","distance_m":12000,"distance_km":12.0,"point_count":80}]}]}',
  },
  fp_post_points: {
    m: 'POST', d: '提交点数据：单点对象或 {"points":[...]}（≤1000/次）；speed / transport 可一并提交且不会被回填覆盖',
    p: [['user', '否', '缺省用配置 user'], ['ts', '否', 'Unix 秒，缺省=当前时间'], ['lon / lat', '是', 'WGS-84'], ['alt / acc', '否', '海拔 / 精度(米)'], ['speed', '否', 'km/h'], ['transport', '否', 'walk/bike/car/...']],
    r: '{"success":true,"inserted":1,"duplicates":0,"dates":["2026-11-30"]}',
    body: () => {
      const el = document.getElementById('apiFpPoints');
      return el ? el.value.trim() : '';
    },
  },
  fp_transport: {
    m: 'POST', d: '按时间段批量标注交通工具（写 manual，重算不覆盖）；transport 留空=清除标注',
    p: [['user', '是', ''], ['date', '否', 'YYYY-MM-DD，缺省=今天'], ['start / end', '否', 'HH:MM:SS，缺省=整天'], ['transport', '是', 'walk/bike/car/subway/...']],
    r: '{"success":true,"user":"me","date":"2026-11-27","transport":"subway","updated":86}',
    body: () => {
      const t = document.getElementById('apiFpTransport');
      return JSON.stringify({
        user: document.getElementById('apiFpUser').value.trim(),
        date: document.getElementById('apiFpDate').value,
        transport: t ? t.value : '',
      });
    },
  },
  fp_import: {
    m: 'POST', d: '立即扫描监控目录（可指定 config_id）；返回文件数 / 新增点 / 重复 / 错误',
    p: [['config_id', '否', '只扫某个配置；留空=全部']],
    r: '{"success":true,"files":1,"imported":2095,"duplicates":0,"skipped":0,"errors":[]}',
    body: () => {
      const c = document.getElementById('apiFpConfigId');
      return JSON.stringify({ config_id: c ? c.value.trim() : '' });
    },
  },
  fp_recalc: {
    m: 'POST', d: '重算日汇总（里程/速度/交通/行政区）；force=1 会覆盖手工标注',
    p: [['user', '否', ''], ['start|end', '否', '缺省=2000-01-01 至今'], ['force', '否', '1 = 连非空值一起重算']],
    r: '{"success":true,"recalc":696,"dates":["2026-11-27"]}',
    body: () => {
      const f = document.getElementById('apiFpForce');
      return JSON.stringify({
        user: document.getElementById('apiFpUser').value.trim(),
        start: document.getElementById('apiFpStart').value,
        end: document.getElementById('apiFpEnd').value,
        force: !!(f && f.checked),
      });
    },
  },
};

function renderFpApiHint(qt, url) {
  const wrap = document.getElementById('apiFpHintWrap');
  const box = document.getElementById('apiFpHintBody');
  if (!wrap || !box) return;
  wrap.style.display = 'block';
  const meta = FP_API_META[qt];
  if (!meta) { box.innerHTML = '<div class="hint">该接口暂无说明</div>'; return; }
  const safeUrl = url ? escHtml(url) : '（请先选择 API Key）';
  const pre = 'margin:6px 0 0;padding:8px;background:#0d1117;color:var(--green);'
    + 'border:1px solid var(--border);border-radius:6px;font-size:12px;'
    + 'white-space:pre-wrap;word-break:break-all;font-family:Consolas,monospace';
  const tstyle = 'color:var(--accent);font-weight:600;margin:14px 0 6px';

  let html = '<div class="hint" style="margin:0"><b>方法</b> <code>' + meta.m
    + '</code>　<b>说明</b> ' + escHtml(meta.d || '') + '</div>';
  html += '<div style="' + tstyle + '">当前地址</div><pre style="' + pre + '">' + safeUrl + '</pre>';

  if (meta.p && meta.p.length) {
    html += '<div style="' + tstyle + '">参数</div>'
      + '<div class="table-wrap"><table style="font-size:12px;line-height:1.7">'
      + '<tr><th style="text-align:left">参数</th><th style="text-align:left">必填</th>'
      + '<th style="text-align:left">说明</th></tr>';
    meta.p.forEach(function (row) {
      html += '<tr><td><code>' + escHtml(row[0]) + '</code></td><td>' + escHtml(row[1])
        + '</td><td>' + escHtml(row[2]) + '</td></tr>';
    });
    html += '</table></div>';
  }

  let curl = '';
  if (meta.m === 'GET') {
    curl = 'curl "' + safeUrl + '"';
  } else {
    const body = meta.body ? meta.body() : '{}';
    curl = 'curl -X POST "' + safeUrl + '" \\\n'
      + '     -H "Content-Type: application/json" \\\n'
      + "     -d '" + escHtml(body) + "'";
  }
  html += '<div style="' + tstyle + '">调用示例</div><pre style="' + pre + '">' + curl + '</pre>';

  if (meta.r) {
    html += '<div style="' + tstyle + '">返回</div><pre style="' + pre + '">'
      + escHtml(meta.r) + '</pre>';
  }

  html += '<div class="hint" style="margin-top:12px">'
    + '• 鉴权：<code>?key=</code> 或 <code>Authorization: Bearer</code>；受「API 访问」总开关控制<br>'
    + '• 写入类（提交点 / 标注交通 / 扫描 / 重算）用同一个 Key，不需要额外开关<br>'
    + '• 分析类接口默认统计全部时间，可用 <code>start</code> / <code>end</code> 限定范围<br>'
    + '• 返回体里的里程单位是 km，时间均为本地时间（+8）'
    + '</div>';

  box.innerHTML = html;
}

// 渲染「文件上传」接口说明：方法 / 放行条件 / 参数表 / curl 示例 / 返回体 / 错误码
function renderFileApiHint(qt, url) {
  const wrap = document.getElementById('apiFileHintWrap');
  const box = document.getElementById('apiFileHintBody');
  if (!wrap || !box) return;
  wrap.style.display = 'block';

  const g = (id) => {
    const el = document.getElementById(id);
    return el ? String(el.value || '').trim() : '';
  };
  const methodMap = { file_upload: 'POST', file_list: 'GET', file_download: 'GET', file_delete: 'DELETE' };
  const method = methodMap[qt] || 'GET';
  const noDateDir = g('apiFileDateDir') === '0';
  const dirName = g('apiFileDir');
  const now = new Date();
  const stamp = String(now.getFullYear())
    + String(now.getMonth() + 1).padStart(2, '0')
    + String(now.getDate()).padStart(2, '0');
  const idParts = [];
  if (dirName) idParts.push(dirName.replace(/[\s\\/:*?"<>|]+/g, '_'));
  if (!noDateDir) idParts.push(stamp);
  const sampleIdRaw = (idParts.length ? idParts.join('/') + '/' : '') + 'a.jpg';
  const sampleId = escHtml(sampleIdRaw);
  const safeUrl = url ? escHtml(url) : '（请先在页面上方选择 API Key）';

  const preStyle = 'margin:6px 0 0;padding:8px;background:#0d1117;color:var(--green);'
    + 'border:1px solid var(--border);border-radius:6px;font-size:12px;'
    + 'white-space:pre-wrap;word-break:break-all;font-family:Consolas,monospace';
  const titleStyle = 'color:var(--accent);font-weight:600;margin:14px 0 6px';

  const params = {
    file_upload: [
      ['key', '是', 'API Key。也可用 <code>Authorization: Bearer</code>，但 query 方式不触发跨域预检'],
      ['dir', '否', '收件根下的一级子目录名（如 <code>报告</code>），只取最后一段；'
        + '与 <code>date_dir</code> 正交组合'],
      ['source', '否', '来源标识（esp32 / 手机 / 某应用），只进日志与返回体，≤32 字'],
      ['name', '否', '覆盖原文件名；留空则用上传时的文件名'],
      ['date_dir', '否', '默认 <code>1</code> = 在 dir 下再按日期分子目录；<code>0</code> = 平铺（不建日期目录）']
    ],
    file_list: [
      ['key', '是', 'API Key'],
      ['date', '否', '<code>20261130</code> 或 <code>2026-11-30</code>；留空 = 全部日期'],
      ['q', '否', '文件名片段，不区分大小写'],
      ['limit', '否', '返回条数，默认 200，最大 2000']
    ],
    file_download: [
      ['key', '是', 'API Key'],
      ['id', '是', '上传/列表返回的 id（如 <code>' + sampleId + '</code>；无日期目录时形如 <code>a.jpg</code>）。'
        + '带日期目录时含 <code>/</code>，URL 里建议编码为 <code>%2F</code>'],
      ['inline', '否', '<code>1</code> = 内联显示（图片直接看）；默认 attachment 下载']
    ],
    file_delete: [
      ['key', '是', 'API Key'],
      ['id', '是', '要删除的文件 id；含日期目录时带 <code>/</code>，URL 里需编码为 <code>%2F</code>']
    ]
  };

  let html = '<div class="hint" style="margin:0">'
    + '<b>方法</b> <code>' + escHtml(method) + '</code>　'
    + '<b>放行条件</b> 设备页开关「文件上传接口」已打开（默认关闭）<b>且</b> API Key 有效；'
    + '开关关闭时所有文件接口一律 403'
    + '</div>';

  html += '<div style="' + titleStyle + '">当前地址</div>'
    + '<pre style="' + preStyle + '">' + safeUrl + '</pre>';

  html += '<div style="' + titleStyle + '">参数</div>'
    + '<div class="table-wrap"><table style="font-size:12px;line-height:1.7">'
    + '<tr><th style="text-align:left">参数</th><th style="text-align:left">必填</th>'
    + '<th style="text-align:left">说明</th></tr>';
  (params[qt] || []).forEach(function (row) {
    html += '<tr><td><code>' + escHtml(row[0]) + '</code></td><td>' + row[1]
      + '</td><td>' + row[2] + '</td></tr>';
  });
  html += '</table></div>';

  let curl = '';
  if (qt === 'file_upload') {
    curl = '# multipart（字段名必须是 file）\n'
      + 'curl -X POST "' + safeUrl + '" -F "file=@C:\\path\\a.jpg"\n\n'
      + '# raw（请求体直接放文件字节；文件名用 name 参数指定）\n'
      + 'curl -X POST "' + safeUrl + '" \\\n'
      + '     -H "Content-Type: application/octet-stream" --data-binary "@C:\\path\\a.jpg"';
  } else if (qt === 'file_list') {
    curl = 'curl "' + safeUrl + '"';
  } else if (qt === 'file_download') {
    curl = '# -OJ 用服务端返回的文件名落盘（中文名按 RFC 5987 处理）\n'
      + 'curl -OJ "' + safeUrl + '"';
  } else {
    curl = '# 浏览器「打开」按钮是 GET，删除必须显式用 DELETE\n'
      + 'curl -X DELETE "' + safeUrl + '"';
  }
  html += '<div style="' + titleStyle + '">调用示例</div><pre style="' + preStyle + '">' + curl + '</pre>';

  let resp = '';
  if (qt === 'file_upload') {
    resp = '{\n'
      + '  "success": true,\n'
      + '  "id": "' + sampleId + '",\n'
      + '  "name": "a.jpg",\n'
      + '  "size": 2048,\n'
      + '  "mime": "image/jpeg",\n'
      + '  "sha256": "…",\n'
      + '  "source": "esp32",\n'
      + '  "overwritten": false,\n'
      + '  "dir": "' + (dirName ? escHtml(dirName) : '') + '",\n'
      + '  "date_dir": ' + (noDateDir ? 'false' : 'true') + ',\n'
      + '  "path": "config/storage/ha_data_store_in_file/' + sampleId + '",\n'
      + '  "url": "/api/ha_data_store/file/download?id=' + encodeURIComponent(sampleIdRaw) + '&amp;key=…"\n'
      + '}';
  } else if (qt === 'file_list') {
    resp = '{\n  "success": true,\n  "files": [\n'
      + '    {"id": "' + sampleId + '", "name": "a.jpg", "size": 2048, "mtime": "2026-11-30 15:30:12"}\n'
      + '  ],\n  "total": 1,\n  "total_size": 2048,\n  "limit": 200\n}';
  } else if (qt === 'file_download') {
    resp = '（二进制流，不是 JSON）\n'
      + 'Content-Type: 按文件扩展名探测\n'
      + "Content-Disposition: attachment; filename*=UTF-8''a.jpg\n"
      + 'Accept-Ranges: bytes   ← 支持断点续传 / 视频拖进度条';
  } else {
    resp = '{\n  "success": true,\n  "id": "' + sampleId + '"\n}';
  }
  html += '<div style="' + titleStyle + '">返回</div><pre style="' + preStyle + '">' + resp + '</pre>';

  html += '<div style="' + titleStyle + '">错误码</div>'
    + '<div class="table-wrap"><table style="font-size:12px;line-height:1.7">'
    + '<tr><th style="text-align:left">HTTP</th><th style="text-align:left">含义</th></tr>'
    + '<tr><td>400</td><td>参数非法、文件名净化后为空、date 格式错误、multipart 缺 file 字段</td></tr>'
    + '<tr><td>403</td><td>开关「文件上传接口」未打开，或 API Key 缺失 / 无效</td></tr>'
    + '<tr><td>404</td><td>文件不存在，或 id 越界（含 <code>../</code>）</td></tr>'
    + '<tr><td>413</td><td>超过 15MB；超过 16MB 时 HA 在进入接口前就返回（纯文本，不是 JSON）</td></tr>'
    + '<tr><td>500</td><td>写盘失败（目标文件被占用 / 无权限等）</td></tr>'
    + '<tr><td>507</td><td>仅上传：收件目录总量或磁盘剩余空间不足</td></tr>'
    + '</table></div>';

  html += '<div class="hint" style="margin-top:12px">'
    + '• 磁盘文件名 = 上传时的原始文件名（只替换 OS 不允许的字符），<b>同名直接覆盖</b>，'
    + '本地日志会写「同名覆盖，旧文件 N 字节」<br>'
    + '• 目录布局 = <code>{dir?}/</code> + <code>{YYYYMMDD?}/</code>：不传 dir + date_dir=1 → '
    + '<code>YYYYMMDD/</code>；<code>dir=报告</code> → <code>报告/YYYYMMDD/</code>；'
    + '再加 <code>date_dir=0</code> → <code>报告/</code>（平铺）；都不传 → 收件根目录<br>'
    + '• 文件不进数据库，也不进整库备份；列表靠扫描目录（不查库）<br>'
    + '• 单文件上限 15MB（HA 的 HTTP 层硬上限 16MB，不可配置）'
    + '</div>';

  box.innerHTML = html;
}

function toggleMixRebuildDays() {
  const mode = document.getElementById('mixRebuildMode');
  const r = document.getElementById('mixRebuildRangeRow');
  const d = document.getElementById('mixRebuildDaysRow');
  if (r) r.style.display = (mode && mode.value === 'range') ? 'flex' : 'none';
  if (d) d.style.display = (mode && mode.value === 'days') ? '' : 'none';
}

async function loadCommAutoSetting() {
  const chk = document.getElementById('commAutoDaily');
  const hint = document.getElementById('commAutoHint');
  if (!chk) return;
  try {
    const resp = await fetch(BASE_PATH + '/api/ha_data_store/comm/settings');
    const j = await resp.json();
    if (!j || !j.success) { if (hint) hint.textContent = '读取失败：' + ((j && j.error) || resp.status); return; }
    chk.checked = !!j.auto_daily_refresh;
    if (hint) hint.textContent = j.auto_daily_refresh
      ? '当前：开启（通讯写入后自动刷新日表）'
      : '当前：关闭（新数据仅写源表，需手动回填）';
  } catch (e) {
    if (hint) hint.textContent = '读取失败：' + e;
  }
}

async function saveCommAutoSetting() {
  const chk = document.getElementById('commAutoDaily');
  const hint = document.getElementById('commAutoHint');
  const enabled = !!(chk && chk.checked);
  try {
    const resp = await fetch(BASE_PATH + '/api/ha_data_store/comm/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ auto_daily_refresh: enabled }),
    });
    const j = await resp.json();
    if (j && j.success) {
      if (hint) hint.textContent = j.message || (enabled ? '已开启自动刷新' : '已关闭自动刷新');
      if (typeof showToast === 'function') showToast(j.message || '已保存', true);
    } else if (hint) {
      hint.textContent = '保存失败：' + ((j && j.error) || resp.status);
    }
  } catch (e) {
    if (hint) hint.textContent = '保存失败：' + e;
  }
}

async function mixRebuildDaily() {
  const v = (id) => { const e = document.getElementById(id); return e ? String(e.value || '').trim() : ''; };
  const out = document.getElementById('mixRebuildResult');
  const srcEl = document.getElementById('mixRebuildSource');
  const body = { source: srcEl ? (srcEl.value || 'comm') : 'comm' };
  const mode = v('mixRebuildMode');
  if (mode === 'range') { body.start = v('mixRebuildStart'); body.end = v('mixRebuildEnd'); }
  if (mode === 'days') { body.days = v('mixRebuildDays'); }
  if (selectedApiKey) body.key = selectedApiKey;
  if (out) out.textContent = '回填中…';
  try {
    const resp = await fetch(BASE_PATH + '/api/ha_data_store/mix/rebuild', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const j = await resp.json();
    if (out) {
      if (j && j.success) {
        const c = j.comm ? `${j.comm.days}天/${j.comm.rows}行` : '';
        const b = j.bill ? `${j.bill.days}天/${j.bill.rows}行` : '';
        out.textContent = `✅ 完成：通讯 ${c || '跳过'} · 账单 ${b || '跳过'}`;
      } else {
        out.textContent = '❌ ' + ((j && j.error) || '回填失败');
      }
    }
  } catch (e) {
    if (out) out.textContent = '❌ 请求失败：' + e;
  }
}

// ---- 城市汇总（mix/city）：level → 下级展开层 联动（顶层，供内联 onchange 调用） ----
const MIX_SUB_LEVELS = {
  province: [['city', '逐级展开到市（省→市）'], ['district', '逐级展开到县（省→市→县）']],
  city: [['district', '逐级展开到县（市→县）']],
  district: [],
};
function onApiMixCityLevelChange() {
  const lv = document.getElementById('apiMixCityLevel');
  const sub = document.getElementById('apiMixCitySubLevel');
  const hint = document.getElementById('apiMixCitySubHint');
  if (!lv || !sub) { generateApiUrl(); return; }
  const opts = MIX_SUB_LEVELS[lv.value] || [];
  const prev = sub.value;
  if (!opts.length) {
    // 县为最末级 → 禁用并置灰
    sub.innerHTML = '<option value="">无下级（县为最末级）</option>';
    sub.value = '';
    sub.disabled = true;
  } else {
    sub.disabled = false;
    sub.innerHTML = '<option value="">不展开下级（仅当前级）</option>'
      + opts.map(([v, t]) => `<option value="${v}">${t}</option>`).join('');
    sub.value = opts.some(([v]) => v === prev) ? prev : '';
  }
  if (hint) {
    hint.textContent = opts.length
      ? '按省/市/县逐级上卷，父级 = 下级之和'
      : '「县」已是最小行政区，无下级可展开';
  }
  generateApiUrl();
}

// API 类型分派注册表（渐进迁移：已登记前缀由独立 handler 处理，其余仍走原分支链）
const API_HANDLERS = {
  url: {
  'ph_': _apiUrl_ph,
  'file_': _apiUrl_file,
  'event_': _apiUrl_event,
  'mix_': _apiUrl_mix,
  'notice_': _apiUrl_notice,
  'pwr_': _apiUrl_pwr,
  'ds:': _apiUrl_ds,
  'eg:': _apiUrl_eg,
  'otd:': _apiUrl_otd,
  'bill_': _apiUrl_bill,
  },
  type: {
  'ph_': _apiType_ph,
  'file_': _apiType_file,
  'event_': _apiType_event,
  'mix_': _apiType_mix,
  'notice_': _apiType_notice,
  'pwr_': _apiType_pwr,
  'ds:': _apiType_ds,
  'eg:': _apiType_eg,
  'otd:': _apiType_otd,
  'bill_': _apiType_bill,
  },
};

function _apiUrl_ph(qt) {
  if (window.HealthUI) window.HealthUI.generateUrl(qt);
  return;
}

function _apiType_ph(qt) {
  if (window.HealthUI) window.HealthUI.onTypeChange(qt);
  return;
}

function _apiUrl_file(qt) {
  const fEl = (id) => document.getElementById(id);
  const fVal = (id) => (fEl(id) ? String(fEl(id).value || '').trim() : '');
  const fqp = [];
  if (selectedApiKey) fqp.push('key=' + encodeURIComponent(selectedApiKey));
  const fpush = (k, v) => {
    if (v !== '' && v !== null && v !== undefined) {
      fqp.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
    }
  };
  let furl = BASE_PATH + '/api/ha_data_store/file/';
  if (qt === 'file_upload') {
    fpush('source', fVal('apiFileSource'));
    fpush('dir', fVal('apiFileDir'));
    fpush('name', fVal('apiFileName'));
    // date_dir 默认 1（按日期分子目录）；只有选「不使用」时才带 0，地址更简洁
    if (fVal('apiFileDateDir') === '0') fpush('date_dir', '0');
    furl += 'upload';
  } else if (qt === 'file_list') {
    fpush('date', fVal('apiFileDate'));
    fpush('q', fVal('apiFileQ'));
    fpush('limit', fVal('apiFileLimit'));
    furl += 'list';
  } else if (qt === 'file_download') {
    fpush('id', fVal('apiFileId'));
    furl += 'download';
  } else {
    fpush('id', fVal('apiFileId'));
    furl += 'delete';
  }
  const fullUrl = furl + (fqp.length ? '?' + fqp.join('&') : '');
  const out = document.getElementById('apiUrlOutput');
  if (out) out.value = fullUrl;
  renderFileApiHint(qt, fullUrl);
  return;
}

function _apiType_file(qt) {
  const _elFileRow = document.getElementById('apiFileRow');
  apiHideAllParamRows();
  if (_elFileRow) {
    _elFileRow.style.display = '';
    _elFileRow.querySelectorAll('[data-fx]').forEach(function (node) {
      const allow = String(node.getAttribute('data-fx') || '').split(/\s+/);
      node.style.display = allow.indexOf(qt) !== -1 ? '' : 'none';
    });
  }
  const fh = document.getElementById('apiFileHint');
  if (fh) {
    const methodMap = { file_upload: 'POST', file_list: 'GET', file_download: 'GET', file_delete: 'DELETE' };
    const tips = {
      file_upload: '单文件 ≤ 15MB（HA 硬上限 16MB）。multipart 字段名必须是 file；也可 raw 上传：POST 地址 + ?name=xxx，请求体直接放文件字节。磁盘文件名 = 上传时的原始文件名（同名覆盖，返回体 overwritten 标注）。目录布局 = dir（可选的一级子目录）+ date_dir（默认 1，在其下再按日期分子目录）：不传 dir → YYYYMMDD/；dir=报告 → 报告/YYYYMMDD/；再加 date_dir=0 → 报告/ 平铺。需先在设备页打开「文件上传接口」开关（默认关）。',
      file_list: '扫描目录（不查库），按修改时间倒序；date 留空 = 全部日期（会给根下 <day>/ 与 <dir>/<day>/ 都匹配）。',
      file_download: 'id 来自上传返回或列表结果（形如 20261130/153012_ab12cd34_a.jpg）。加 &inline=1 可内联显示（图片直接看）。',
      file_delete: 'DELETE 方法；用「复制」拿到地址后 curl -X DELETE 执行（浏览器「打开」按钮是 GET，删不掉）。'
    };
    fh.textContent = (tips[qt] || '') + '　当前方法：' + (methodMap[qt] || 'GET');
  }
  generateApiUrl();
  return;
}

function _apiUrl_event(qt) {
  const evVal = (id) => { const el = document.getElementById(id); return el ? String(el.value || '').trim() : ''; };
  const qp = [];
  if (selectedApiKey) qp.push('key=' + encodeURIComponent(selectedApiKey));
  const epush = (k, v) => { if (v !== '' && v !== null && v !== undefined) qp.push(encodeURIComponent(k) + '=' + encodeURIComponent(v)); };
  epush('entities', evVal('apiEventEntities'));
  epush('year', evVal('apiEventYear'));
  epush('month', evVal('apiEventMonth'));
  epush('date', evVal('apiEventDate'));
  epush('start', evVal('apiEventStart'));
  epush('end', evVal('apiEventEnd'));
  epush('state', evVal('apiEventState'));
  epush('entity_state', evVal('apiEventEntityState'));
  if (qt === 'event_summary') {
    epush('group_by', evVal('apiEventGroupBy'));
    epush('metrics', evVal('apiEventMetrics'));
  } else if (qt === 'event_query') {
    epush('size', evVal('apiEventSize'));
    epush('page', evVal('apiEventPage'));
    epush('order', evVal('apiEventOrder'));
  }
  const epath = qt === 'event_periods' ? 'periods'
              : (qt === 'event_summary' ? 'summary' : 'events');
  const out = document.getElementById('apiUrlOutput');
  if (out) out.value = BASE_PATH + '/api/ha_data_store/event_store/' + epath
    + (qp.length ? '?' + qp.join('&') : '');
  return;
}

function _apiType_event(qt) {
  apiHideAllParamRows();
  const row = document.getElementById('apiEventRow');
  if (row) {
    row.style.display = '';
    const which = qt === 'event_periods' ? 'periods'
                : (qt === 'event_summary' ? 'summary' : 'query');
    row.querySelectorAll('[data-ev]').forEach(function (node) {
      const scopes = String(node.getAttribute('data-ev') || '').split(/\s+/);
      node.style.display = scopes.indexOf(which) !== -1 ? '' : 'none';
    });
  }
  generateApiUrl();
  return;
}


function _apiUrl_mix(qt) {
  const mVal = (id) => {
    const el = document.getElementById(id);
    return el ? String(el.value || '').trim() : '';
  };
  const qp = [];
  if (selectedApiKey) qp.push('key=' + encodeURIComponent(selectedApiKey));
  const mpush = (k, v) => {
    if (v !== '' && v !== null && v !== undefined) qp.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
  };
  const which = qt.slice(4);
  mpush('user', mVal('apiMixUser'));
  if (which === 'overview') {
    const ovLevel = mVal('apiMixLevel') || 'day';
    mpush('level', ovLevel);
    if (ovLevel === 'day') mpush('date', mVal('apiMixDate'));
    else if (ovLevel === 'year') mpush('year', mVal('apiMixYear'));
    else if (ovLevel === 'month') mpush('month', mVal('apiMixMonth'));
  } else if (which === 'drill') {
    const dlLevel = mVal('apiMixLevel') || 'all';
    mpush('level', dlLevel);
    if (dlLevel === 'year') {
      mpush('year', mVal('apiMixYear'));
    } else if (dlLevel === 'month') {
      mpush('month', mVal('apiMixMonth'));
    } else if (dlLevel === 'day') {
      mpush('date', mVal('apiMixDrillDate'));
    } else if (dlLevel === 'hour') {
      // hour 输入格式 YYYY-MM-DD HH：拆成 date + hour 两个接口参数（指定日期的指定小时）
      const hv = mVal('apiMixHour');
      const hm = hv.match(/^(\d{4}-\d{2}-\d{2})[ T](\d{1,2})$/);
      if (hm) {
        mpush('date', hm[1]);
        mpush('hour', hm[2].padStart(2, '0'));
      } else if (hv) {
        mpush('hour', hv);
      }
    }
    // start/end 闭区间：可与 year/month/date 叠加（all 忽略时间参数、hour 用 date+hour）
    if (dlLevel === 'year' || dlLevel === 'month' || dlLevel === 'day') {
      mpush('start', mVal('apiMixDrillStart'));
      mpush('end', mVal('apiMixDrillEnd'));
    }
  } else if (which === 'periods') {
    mpush('level', mVal('apiMixLevel') || 'year');
    const periodRange = mVal('apiMixPeriodsRange') || 'all';
    if (periodRange === 'custom') {
      mpush('start', mVal('apiMixStart'));
      mpush('end', mVal('apiMixEnd'));
    }
  } else if (which === 'city') {
    mpush('level', mVal('apiMixCityLevel') || 'city');
    mpush('sub_level', mVal('apiMixCitySubLevel'));
    mpush('city', mVal('apiMixCity'));
    mpush('date', mVal('apiMixCityDate'));
    mpush('start', mVal('apiMixCityStart'));
    mpush('end', mVal('apiMixCityEnd'));
  }
  const out = document.getElementById('apiUrlOutput');
  if (out) out.value = BASE_PATH + '/api/ha_data_store/mix/' + which + (qp.length ? '?' + qp.join('&') : '');
  return;
}

function _apiUrl_notice(qt) {
  const el = (id) => document.getElementById(id);
  const val = (id) => (el(id) ? String(el(id).value || '').trim() : '');
  const qp = [];
  const push = (k, v) => {
    if (v !== '' && v !== null && v !== undefined) {
      qp.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
    }
  };
  if (selectedApiKey) qp.push('key=' + encodeURIComponent(selectedApiKey));

  const base = BASE_PATH + '/api/ha_data_store';
  const withQs = (path) => base + path + (qp.length ? '?' + qp.join('&') : '');
  let url = '';

  if (qt === 'notice_item') {
    url = withQs('/notifications/' + encodeURIComponent(val('apiNoticeId') || '1'));
  } else if (qt === 'notice_dates') {
    // month 留空 = 返回「哪些年月有数据」；填 2026-11 = 返回该月「哪些日有数据」
    push('month', val('apiNoticeMonth'));
    url = withQs('/notification_dates');
  } else if (qt === 'notice_targets') {
    url = withQs('/notification_targets');
  } else if (qt === 'notice_mark') {
    url = withQs('/notifications_mark');
  } else if (qt === 'notice_delete') {
    if (val('apiNoticeIds')) push('ids', val('apiNoticeIds'));
    if (val('apiNoticeMode')) push('mode', val('apiNoticeMode'));
    url = withQs('/notifications');
  } else if (qt === 'notice_send') {
    url = withQs('/notifications');
  } else {
    // notice_list
    push('limit', val('apiNoticeLimit') || '20');
    push('offset', val('apiNoticeOffset'));
    push('category', val('apiNoticeCategory'));
    push('level', val('apiNoticeLevel'));
    push('since', val('apiNoticeSince'));
    if (el('apiNoticeUnreadOnly') && el('apiNoticeUnreadOnly').checked) qp.push('unread_only=1');
    url = withQs('/notifications');
  }
  document.getElementById('apiUrlOutput').value = url;
  return;
}

function _apiUrl_pwr(qt) {
  const el = (id) => document.getElementById(id);
  const val = (id) => (el(id) ? String(el(id).value || '').trim() : '');
  const qp = [];
  const push = (k, v) => {
    if (v !== '' && v !== null && v !== undefined) qp.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
  };
  if (selectedApiKey) qp.push('key=' + encodeURIComponent(selectedApiKey));

  const level = val('apiPowerLevel') || 'day';
  const year = val('apiPowerYear');
  const month = val('apiPowerMonth');
  const dateV = val('apiPowerDate');
  const room = val('apiPowerRoom');
  const entity = val('apiPowerEntity');
  const source = val('apiPowerSource') || 'auto';
  const top = val('apiPowerTop');
  const groupBy = val('apiPowerGroupBy') || 'room';
  const dayTable = val('apiPowerDayTable');
  const monthTable = val('apiPowerMonthTable');
  const yearTable = val('apiPowerYearTable');
  const envEntity = val('apiPowerEnvEntity');

  if (qt === 'pwr_query') {
    push('keyword', val('apiPowerKeyword'));
    push('start', val('apiPowerStart'));
    push('end', val('apiPowerEnd'));
    push('room', room);
    push('entity_id', entity);
    push('limit', top);
  } else if (qt === 'pwr_calendar') {
    push('month', month);
  } else if (qt === 'pwr_reconcile') {
    // 默认最近 30 天；需要自定义区间可手改 URL（start/end）
  } else {
    push('level', level);
    if (level !== 'day') push('year', year);
    if (level === 'month') push('month', month);
    if (level === 'day') push('date', dateV);
  }

  if (qt === 'pwr_breakdown') push('group_by', groupBy);
  if (qt === 'pwr_dashboard' || qt === 'pwr_breakdown' || qt === 'pwr_meta') {
    push('room', room);
    push('entity_id', entity);
  }
  if (qt === 'pwr_dashboard') {
    push('source', source);
    push('top', top);
  }
  if (dayTable) push('day_table', dayTable);
  if (qt === 'pwr_meta' || qt === 'pwr_dashboard' || qt === 'pwr_breakdown' || qt === 'pwr_reconcile') {
    push('month_table', monthTable);
    push('year_table', yearTable);
  }
  if (envEntity) push('env_entity', envEntity);
  if (qt === 'pwr_calendar' && el('apiPowerInclDevice') && !el('apiPowerInclDevice').checked) {
    qp.push('include_device=0');
  }

  document.getElementById('apiUrlOutput').value =
    BASE_PATH + BASE_URL + '?type=' + qt + (qp.length ? '&' + qp.join('&') : '');
  return;
}

function _apiUrl_ds(qt) {
  const dv = (id) => {
    const el = document.getElementById(id);
    return el ? String(el.value || '').trim() : '';
  };
  const dsBase = BASE_PATH + '/api/ha_data_store/daily_stats';
  const qp = [];
  if (selectedApiKey) qp.push('key=' + encodeURIComponent(selectedApiKey));
  const push = (k, val) => {
    if (val !== '' && val !== null && val !== undefined) {
      qp.push(encodeURIComponent(k) + '=' + encodeURIComponent(val));
    }
  };
  let dsUrl = dsBase;
  if (qt === 'ds:values') {
    dsUrl += '/values';
    push('stat_id', dv('apiDsStatId'));
    push('group', dv('apiDsGroup') || 'day');
    if (dv('apiDsDays') && dv('apiDsDays') !== '0') push('days', dv('apiDsDays'));
  } else if (qt === 'ds:sessions') {
    dsUrl += '/sessions';
    push('stat_id', dv('apiDsStatId'));
    push('date', dv('apiDsDate'));
    push('start', dv('apiDsStart'));
    push('end', dv('apiDsEnd'));
    push('limit', dv('apiDsLimit'));
  } else if (qt === 'ds:entities') {
    dsUrl += '/entities';
    push('keyword', dv('apiDsKeyword'));
    push('domain', dv('apiDsDomain'));
    push('limit', dv('apiDsLimit'));
  } else if (qt === 'ds:delete') {
    push('stat_id', dv('apiDsStatId'));
    push('keep_history', dv('apiDsKeepHistory'));
  }
  const dsFull = dsUrl + (qp.length ? '?' + qp.join('&') : '');
  document.getElementById('apiUrlOutput').value = dsFull;
  renderDsApiHint(qt, dsFull);
  return;
}

function _apiUrl_eg(qt) {
  const egValues = _egValues();
  let egUrl = BASE_PATH + '/api/ha_data_store/entity_groups' + _egPath(qt, egValues);
  const qp = [];
  if (selectedApiKey) qp.push('key=' + encodeURIComponent(selectedApiKey));
  const egExtra = _egQueryParams(qt, egValues);
  Object.keys(egExtra).forEach(function (k) {
    qp.push(encodeURIComponent(k) + '=' + encodeURIComponent(egExtra[k]));
  });
  if (qp.length) egUrl += '?' + qp.join('&');
  document.getElementById('apiUrlOutput').value = egUrl;
  renderEgApiHint(qt, egUrl, egValues);
  return;
}

function _apiUrl_otd(qt) {
  const otdParts = qt.slice('otd:'.length).split(':');
  const otdSource = otdParts[0];
  const otdMode = otdParts[1] || 'stats';
  let otdUrl = BASE_PATH + '/api/ha_data_store/onthisday?source=' + encodeURIComponent(otdSource);
  if (selectedApiKey) otdUrl += '&key=' + encodeURIComponent(selectedApiKey);
  document.querySelectorAll('#apiOtdParamsBox [data-name]').forEach(inp => {
    const key = inp.getAttribute('data-name');
    const val = (inp.value || '').trim();
    if (key && val !== '') otdUrl += '&' + encodeURIComponent(key) + '=' + encodeURIComponent(val);
  });
  const pickedOtdFields = [];
  document.querySelectorAll('#apiOtdParamsBox input[data-field-check]:checked').forEach(cb => {
    pickedOtdFields.push(cb.getAttribute('data-field-check'));
  });
  if (pickedOtdFields.length) otdUrl += '&fields=' + encodeURIComponent(pickedOtdFields.join(','));
  document.getElementById('apiUrlOutput').value = otdUrl;
  renderOtdHint(otdSource, otdMode);
  return;
}

function _apiUrl_bill(qt) {
  let billUrl = '';
  if (qt === 'bill_add') {
    billUrl = BASE_PATH + '/api/ha_data_store/bill/add'
      + (selectedApiKey ? ('?key=' + encodeURIComponent(selectedApiKey)) : '');
  } else if (qt === 'bill_batch') {
    billUrl = BASE_PATH + '/api/ha_data_store/bill/batch'
      + (selectedApiKey ? ('?key=' + encodeURIComponent(selectedApiKey)) : '');
  } else if (qt === 'bill_update') {
    billUrl = BASE_PATH + '/api/ha_data_store/bill/update'
      + (selectedApiKey ? ('?key=' + encodeURIComponent(selectedApiKey)) : '');
  } else if (qt === 'bill_delete') {
    const delEl = document.querySelector('#apiBillParamsBox [data-name="id"]');
    const delId = delEl ? String(delEl.value || '').trim() : '';
    const qp = [];
    if (delId) qp.push('id=' + encodeURIComponent(delId));
    if (selectedApiKey) qp.push('key=' + encodeURIComponent(selectedApiKey));
    billUrl = BASE_PATH + '/api/ha_data_store/bill/delete' + (qp.length ? ('?' + qp.join('&')) : '');
  } else if (qt === 'bill_remark') {
    billUrl = BASE_PATH + '/api/ha_data_store/bill/remark'
      + (selectedApiKey ? ('?key=' + encodeURIComponent(selectedApiKey)) : '');
  } else if (qt === 'bill_options') {
    billUrl = BASE_PATH + '/api/ha_data_store/bill/types'
      + (selectedApiKey ? ('?key=' + encodeURIComponent(selectedApiKey)) : '');
  } else if (qt === 'bill_notes') {
    const kwEl = document.querySelector('#apiBillParamsBox [data-name="note_keyword"]');
    const limEl = document.querySelector('#apiBillParamsBox [data-name="limit"]');
    const qp = [];
    if (selectedApiKey) qp.push('key=' + encodeURIComponent(selectedApiKey));
    if (kwEl && String(kwEl.value || '').trim()) {
      qp.push('keyword=' + encodeURIComponent(String(kwEl.value).trim()));
    }
    if (limEl && String(limEl.value || '').trim()) {
      qp.push('limit=' + encodeURIComponent(String(limEl.value).trim()));
    }
    billUrl = BASE_PATH + '/api/ha_data_store/bill/notes' + (qp.length ? ('?' + qp.join('&')) : '');
  } else {
    billUrl = BASE_PATH + '/api/ha_data_store/bill?type=' + encodeURIComponent(qt);
    if (selectedApiKey) billUrl += '&key=' + encodeURIComponent(selectedApiKey);
    document.querySelectorAll('#apiBillParamsBox [data-name]').forEach(function (inp) {
      const key = inp.getAttribute('data-name');
      const val = String(inp.value || '').trim();
      if (key && val !== '') billUrl += '&' + encodeURIComponent(key) + '=' + encodeURIComponent(val);
    });
    // 返回字段：手动点选的列
    const pickedBillFields = _billPickedFields();
    if (pickedBillFields.length) {
      billUrl += '&fields=' + encodeURIComponent(pickedBillFields.join(','));
    }
  }
  document.getElementById('apiUrlOutput').value = billUrl;
  renderBillHint(qt, billUrl);
  return;
}

function _apiMixSyncLevelOptions(which) {
  const sel = document.getElementById('apiMixLevel');
  if (!sel) return;
  const allowed = which === 'drill' ? ['all', 'year', 'month', 'day', 'hour']
    : (which === 'overview' ? ['all', 'day', 'month', 'year'] : ['year', 'month', 'day']);
  Array.prototype.forEach.call(sel.options, function (opt) {
    const ok = allowed.indexOf(opt.value) >= 0;
    opt.hidden = !ok;
    opt.disabled = !ok;
  });
  if (allowed.indexOf(sel.value) < 0) {
    sel.value = which === 'periods' ? 'year' : (which === 'drill' ? 'all' : 'day');
  }
}

function _apiMixSyncFieldVisibility(which) {
  const lv = ((document.getElementById('apiMixLevel') || {}).value) || 'day';
  const vis = {
    apiMixDate: false, apiMixYear: false, apiMixMonth: false,
    apiMixDrillDate: false, apiMixHour: false,
    apiMixDrillStart: false, apiMixDrillEnd: false,
    apiMixStart: false, apiMixEnd: false
  };
  if (which === 'drill') {
    // 每一级只显示自己的选择框：all 无 / year 年 / month 月（YYYY-MM 已含年）/ day 日 / hour 时
    vis.apiMixYear = lv === 'year';
    vis.apiMixMonth = lv === 'month';
    vis.apiMixDrillDate = lv === 'day';
    vis.apiMixHour = lv === 'hour';
    // start/end 闭区间：year/month/day 可叠加（all 忽略时间、hour 用 date+hour）
    vis.apiMixDrillStart = lv === 'year' || lv === 'month' || lv === 'day';
    vis.apiMixDrillEnd = vis.apiMixDrillStart;
  } else if (which === 'overview') {
    vis.apiMixDate = lv === 'day';
    vis.apiMixYear = lv === 'year';
    vis.apiMixMonth = lv === 'month';
  } else if (which === 'periods') {
    const rm = ((document.getElementById('apiMixPeriodsRange') || {}).value) || 'all';
    vis.apiMixStart = rm === 'custom';
    vis.apiMixEnd = rm === 'custom';
  }
  Object.keys(vis).forEach(function (id) {
    const inp = document.getElementById(id);
    if (!inp) return;
    const wrap = inp.closest('[data-mix]') || inp.parentElement;
    if (wrap) wrap.style.display = vis[id] ? '' : 'none';
  });
}

function onApiMixLevelChange() {
  const qt = (document.getElementById('apiQueryType') || {}).value || '';
  const which = qt.indexOf('mix_') === 0 ? qt.slice(4) : '';
  if (which === 'overview' || which === 'drill' || which === 'periods') {
    _apiMixSyncFieldVisibility(which);
  }
  generateApiUrl();
}

function _apiType_mix(qt) {
const _elMixRow = document.getElementById('apiMixRow');
  apiHideAllParamRows();
  if (_elMixRow) {
    _elMixRow.style.display = '';
    const which = qt.slice(4); // overview / drill / periods / city
    _elMixRow.querySelectorAll('[data-mix]').forEach(function (node) {
      const scopes = String(node.getAttribute('data-mix') || '').split(',');
      node.style.display = (scopes.indexOf(which) >= 0 || scopes.indexOf('all') >= 0) ? '' : 'none';
    });
    if (which === 'overview' || which === 'drill' || which === 'periods') {
      _apiMixSyncLevelOptions(which);
      _apiMixSyncFieldVisibility(which);
    }
  }
  generateApiUrl();
  return;
}

function _apiType_notice(qt) {
  const _elNoticeRow = document.getElementById('apiNoticeRow');
  apiHideAllParamRows();
  if (_elNoticeRow) _elNoticeRow.style.display = 'block';
  const hint = document.getElementById('apiNoticeHint');
  if (hint) {
    if (qt === 'notice_send') {
      hint.textContent = 'POST body 示例：{"title":"标题","message":"推送正文","detail":"卡片详情","targets":["notify.mobile_app_xxx"],"level":"info","url":"/lovelace/0"}';
    } else if (qt === 'notice_mark') {
      hint.textContent = 'POST body 示例：{"ids":[1,2]}；{"all":true} 表示全部；{"read":false} 表示标为未读。';
    } else if (qt === 'notice_delete') {
      hint.textContent = 'DELETE 调用：按 ids 删单条/多条；mode=read 清已读，mode=all 清全部（此时忽略 ids）。';
    } else if (qt === 'notice_targets') {
      hint.textContent = '返回 hass 里注册的 notify.* 服务清单，可直接把 service 名填到 targets。';
    } else if (qt === 'notice_dates') {
      hint.textContent = 'month 留空 → {months:["2026-11",...],count}；填 2026-11 → {month, dates:["2026-11-17",...], count}。日期字符串数组（升序），按本地时区归组。';
    } else {
      hint.textContent = '按时间倒序返回；unread_only=1 只看未读；since 为毫秒时间戳。';
    }
  }
  generateApiUrl();
  return;
}

function _apiType_pwr(qt) {
  const elPR = document.getElementById('apiPowerRow');
  if (elPR) {
    elPR.style.display = '';
    const scopeMap = {
      pwr_meta: ['tables', 'room', 'entity'],
      pwr_dashboard: ['level', 'year', 'month', 'date', 'room', 'entity', 'source', 'tables', 'top'],
      pwr_breakdown: ['group', 'level', 'year', 'month', 'date', 'room', 'entity', 'tables'],
      pwr_reconcile: ['tables'],
      pwr_periods: ['level', 'year', 'month'],
      pwr_calendar: ['month', 'room', 'tables', 'calendar'],
      pwr_query: ['query', 'room', 'entity', 'tables']
    };
    const allow = scopeMap[qt] || [];
    elPR.querySelectorAll('[data-pw]').forEach(function (node) {
      node.style.display = allow.indexOf(node.getAttribute('data-pw')) !== -1 ? '' : 'none';
    });
  }
  // 让通用行（实体/房间/日期/分页…）全部让位，避免和电力参数块重复
  apiHideAllParamRows();
  generateApiUrl();
  return;
}

function _apiType_ds(qt) {
  apiHideAllParamRows();
  const dsRow = document.getElementById('apiDsRow');
  if (dsRow) dsRow.style.display = 'block';
  renderDsParams(qt);
  return;
}

function _apiType_eg(qt) {
  apiHideAllParamRows();
  const egRow = document.getElementById('apiEgRow');
  if (egRow) egRow.style.display = 'block';
  renderEgParams(qt);
  return;
}

function _apiType_otd(qt) {
  // 历史今日（设备 / 环境）：独立接口 /onthisday，参数区按数据源渲染
  apiHideAllParamRows();
  const elOtdRow = document.getElementById('apiOtdRow');
  if (elOtdRow) elOtdRow.style.display = 'block';
  const otdParts = qt.slice('otd:'.length).split(':');
  renderOtdParams(otdParts[0], otdParts[1] || 'stats');
  return;
}

function _apiType_bill(qt) {
  // 个人账单：隐藏所有常规输入行，只显示账单专属参数区（按查询/提交类型动态渲染）
  apiHideAllParamRows();
  const elBillRow = document.getElementById('apiBillRow');
  if (elBillRow) elBillRow.style.display = 'block';
  renderBillParams(qt);
  return;
}


function generateApiUrl() {
  const qt = document.getElementById('apiQueryType').value;
  for (const _pf in API_HANDLERS.url) {
    if (qt.startsWith(_pf)) return API_HANDLERS.url[_pf](qt);
  }
  if (!qt) {
    const out = document.getElementById('apiUrlOutput');
    if (out) out.value = '';
    return;
  }
  // 个人健康：URL 由外部 health.js 生成
    // ---- 文件接收（file_*）：/api/ha_data_store/file/{upload|list|download|delete} ----
    // ---- 事件查询（event_*）：/api/ha_data_store/event_store/{periods|events|summary} ----
    // ---- 综合查询（mix_*）：/api/ha_data_store/mix/* ----
    // ---- 一生足迹（fp_*）：/api/ha_data_store/footprint/* ----
  if (qt.startsWith('fp_') || qt === 'unified_day' || qt === 'heatmap' || qt === 'heatmap_dwell') {
    const fEl = (id) => document.getElementById(id);
    const fVal = (id) => (fEl(id) ? String(fEl(id).value || '').trim() : '');
    const qp = [];
    if (selectedApiKey) qp.push('key=' + encodeURIComponent(selectedApiKey));
    const fpush = (k, v) => {
      if (v !== '' && v !== null && v !== undefined) {
        qp.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
      }
    };
    let furl = BASE_PATH + '/api/ha_data_store/footprint/';
    if (qt === 'fp_cities') {
      fpush('user', fVal('apiFpUser'));
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/cities';
    } else if (qt === 'fp_cities_summary') {
      // 到访城市汇总：足迹 + 通讯 + 账单，**全量口径**（不接 start/end —— 停留时长
      // 必须全量物化才有意义，见 footprint_cities.py 的说明）。
      // 账单只统计 personal_bills.city 已回填的行（未回填的没有城市，进不了汇总）。
      fpush('user', fVal('apiFpUser'));
      const bmode = fVal('apiFpCityBlocks') || 'top';
      fpush('blocks', bmode);
      if (bmode !== 'none') fpush('block_limit', fVal('apiFpCityBlockLimit') || 10);
      const byDistEl = document.getElementById('apiFpCityByDistrict');
      if (byDistEl && byDistEl.checked) fpush('level', 'district');
      furl = BASE_PATH + '/api/ha_data_store/footprint/cities_summary';
    } else if (qt === 'fp_city_stats') {
      fpush('user', fVal('apiFpUser'));
      fpush('city', fVal('apiFpCity'));
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      fpush('bucket', fVal('apiFpCityBucket') || 'month');
      furl = BASE_PATH + '/api/ha_data_store/footprint/city_stats';
    } else if (qt === 'fp_dwell') {
      fpush('user', fVal('apiFpUser'));
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/dwell';
    } else if (qt === 'fp_dwell_summary') {
      fpush('user', fVal('apiFpUser'));
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/dwell/summary';
    } else if (qt === 'fp_daily_regions') {
      // 每日里程与地点：start/end 都可留空（=全部数据）
      fpush('user', fVal('apiFpUser'));
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      fpush('level', fVal('apiFpDailyLevel') || 'city');
      const drFill = document.getElementById('apiFpDailyFill');
      if (drFill && drFill.checked) fpush('fill', '1');
      furl = BASE_PATH + '/api/ha_data_store/footprint/daily_regions';
    } else if (qt === 'fp_city_drilldown') {
      // 城市里程逐级下钻：全部/年/月/日 下钻到下一层时间桶
      fpush('user', fVal('apiFpUser'));
      const dscope = fVal('apiFpDrillScope') || 'all';
      fpush('scope', dscope);
      if (dscope !== 'all') fpush('value', fVal('apiFpDrillValue'));
      fpush('level', fVal('apiFpDrillLevel') || 'city');
      const ddFill = document.getElementById('apiFpDrillFill');
      if (ddFill && ddFill.checked) fpush('fill', '1');
      furl = BASE_PATH + '/api/ha_data_store/footprint/city_drilldown';
    } else if (qt === 'fp_timeline') {
      fpush('user', fVal('apiFpUser'));
      fpush('date', fVal('apiFpDate'));
      fpush('limit', fVal('apiFpTlLimit'));
      fpush('fp_limit', fVal('apiFpTlFpLimit'));
      fpush('comm_limit', fVal('apiFpTlCommLimit'));
      fpush('bill_limit', fVal('apiFpTlBillLimit'));
      fpush('content_len', fVal('apiFpTlContentLen'));
      const tlWr = document.getElementById('apiFpTlWithRegion');
      if (tlWr && tlWr.checked) fpush('with_region', '1');
      furl = BASE_PATH + '/api/ha_data_store/footprint/timeline';
    } else if (qt === 'fp_distance_by_transport') {
      fpush('user', fVal('apiFpUser'));
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      fpush('bucket', 'month');
      furl = BASE_PATH + '/api/ha_data_store/footprint/distance_by_transport';
    } else if (qt === 'fp_places') {
      fpush('user', fVal('apiFpUser'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/places';
    } else if (qt === 'fp_places_rebuild') {
      fpush('user', fVal('apiFpUser'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/places/rebuild';
    } else if (qt === 'fp_compare') {
      fpush('user', fVal('apiFpUser'));
      fpush('scope', 'month');
      fpush('base', fVal('apiFpStart'));
      fpush('target', fVal('apiFpEnd'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/compare';
    } else if (qt === 'fp_entities') {
      furl = BASE_PATH + '/api/ha_data_store/footprint/entities';
    } else if (qt === 'fp_backfill_coords') {
      fpush('target', 'both');
      fpush('mode', 'all');
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/backfill_coords';
    } else if (qt === 'fp_subway_candidates') {
      fpush('user', fVal('apiFpUser'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/subway/candidates';
    } else if (qt === 'fp_subway_fill') {
      fpush('user', fVal('apiFpUser'));
      fpush('dates', fVal('apiFpDate'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/subway/fill';
    } else if (qt === 'fp_subway_filled') {
      fpush('user', fVal('apiFpUser'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/subway/filled';
    } else if (qt === 'fp_subway_ignore') {
      fpush('user', fVal('apiFpUser'));
      fpush('date', fVal('apiFpDate'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/subway/ignore';
    } else if (qt === 'fp_subway_stations') {
      fpush('user', fVal('apiFpUser'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/subway/stations';
    } else if (qt === 'fp_subway_manual') {
      fpush('user', fVal('apiFpUser'));
      fpush('date', fVal('apiFpDate'));
      furl = BASE_PATH + '/api/ha_data_store/footprint/subway/manual';
    } else if (qt === 'fp_subway_check') {
      furl = BASE_PATH + '/api/ha_data_store/footprint/subway/check';
    } else if (qt === 'fp_subway_import') {
      furl = BASE_PATH + '/api/ha_data_store/footprint/subway/import';
    } else if (qt === 'fp_periods') {
      fpush('user', fVal('apiFpUser'));
      furl += 'periods';
    } else if (qt === 'unified_day') {
      fpush('date', fVal('apiFpDate'));
      fpush('user', fVal('apiFpUser'));
      const secs = [];
      document.querySelectorAll('.apiUnifiedSec').forEach(function (cb) {
        if (cb.checked) secs.push(cb.value);
      });
      if (secs.length) fpush('sections', secs.join(','));
      const fpf = [];
      document.querySelectorAll('.apiUnifiedFpField').forEach(function (cb) {
        if (cb.checked) fpf.push(cb.value);
      });
      if (fpf.length) fpush('footprint_fields', fpf.join(','));
      const cmf = [];
      document.querySelectorAll('.apiUnifiedCommField').forEach(function (cb) {
        if (cb.checked) cmf.push(cb.value);
      });
      if (cmf.length) fpush('comm_fields', cmf.join(','));
      const blf = [];
      document.querySelectorAll('.apiUnifiedBillField').forEach(function (cb) {
        if (cb.checked) blf.push(cb.value);
      });
      if (blf.length) fpush('bill_fields', blf.join(','));
      fpush('limit', fVal('apiUnifiedLimit'));
      const udWr = document.getElementById('apiUnifiedWithRegion');
      if (udWr && udWr.checked) fpush('with_region', '1');
      furl = BASE_PATH + '/api/ha_data_store/unified/day';
    } else if (qt === 'heatmap') {
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      fpush('user', fVal('apiFpUser'));
      fpush('hour_from', fVal('apiHeatHourFrom'));
      fpush('hour_to', fVal('apiHeatHourTo'));
      fpush('grid', fVal('apiHeatGrid'));
      fpush('limit', fVal('apiHeatLimit'));
      furl = BASE_PATH + '/api/ha_data_store/heatmap';
    } else if (qt === 'heatmap_dwell') {
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      fpush('user', fVal('apiFpUser'));
      fpush('hour_from', fVal('apiHeatHourFrom'));
      fpush('hour_to', fVal('apiHeatHourTo'));
      fpush('grid', fVal('apiHeatGrid'));
      fpush('limit', fVal('apiHeatLimit'));
      fpush('weight', 'dwell');
      furl = BASE_PATH + '/api/ha_data_store/heatmap';
    } else if (qt === 'fp_month_days') {
      fpush('user', fVal('apiFpUser'));
      fpush('month', fVal('apiFpMonth'));
      furl += 'month_days';
    } else if (qt === 'fp_day') {
      fpush('user', fVal('apiFpUser'));
      fpush('date', fVal('apiFpDate'));
      if (fVal('apiFpFormat') === 'geojson') fpush('format', 'geojson');
      furl += 'day';
    } else if (qt === 'fp_summary') {
      const scope = fVal('apiFpScope') || 'date';
      fpush('user', fVal('apiFpUser'));
      fpush('scope', scope);
      if (scope === 'date') fpush('date', fVal('apiFpDate'));
      else if (scope === 'month') fpush('month', fVal('apiFpMonth'));
      else fpush('year', fVal('apiFpYear'));
      furl += 'summary';
    } else if (qt === 'fp_distance_by_day') {
      fpush('user', fVal('apiFpUser'));
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      furl += 'distance_by_day';
    } else if (qt === 'fp_calendar') {
      fpush('user', fVal('apiFpUser'));
      fpush('month', fVal('apiFpMonth'));
      furl += 'calendar';
    } else if (qt === 'fp_last') {
      fpush('user', fVal('apiFpUser'));
      furl += 'last';
    } else if (qt === 'fp_users') {
      furl += 'users';
    } else if (qt === 'fp_routes') {
      fpush('user', fVal('apiFpUser'));
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      fpush('min_times', fVal('apiFpMinTimes'));
      fpush('grid', fVal('apiFpGrid'));
      furl += 'routes';
    } else if (qt === 'fp_stay_points') {
      fpush('user', fVal('apiFpUser'));
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      fpush('radius', fVal('apiFpRadius'));
      fpush('min_minutes', fVal('apiFpMinMinutes'));
      fpush('limit', fVal('apiFpLimit'));
      furl += 'stay_points';
    } else if (qt === 'fp_pattern') {
      fpush('user', fVal('apiFpUser'));
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      furl += 'pattern';
    } else if (qt === 'fp_overview') {
      fpush('user', fVal('apiFpUser'));
      furl += 'overview';
    } else if (qt === 'fp_region_stats') {
      const rscope = fVal('apiFpScope') || 'year';
      fpush('user', fVal('apiFpUser'));
      fpush('scope', rscope);
      if (rscope === 'date') fpush('date', fVal('apiFpDate'));
      else if (rscope === 'month') fpush('month', fVal('apiFpMonth'));
      else fpush('year', fVal('apiFpYear'));
      furl += 'region_stats';
    } else if (qt === 'fp_post_points') {
      furl += 'points';
    } else if (qt === 'fp_transport') {
      fpush('user', fVal('apiFpUser'));
      fpush('date', fVal('apiFpDate'));
      furl += 'transport';
    } else if (qt === 'fp_import') {
      fpush('config_id', fVal('apiFpConfigId'));
      furl += 'import';
    } else if (qt === 'fp_recalc') {
      fpush('user', fVal('apiFpUser'));
      fpush('start', fVal('apiFpStart'));
      fpush('end', fVal('apiFpEnd'));
      const forceEl = document.getElementById('apiFpForce');
      if (forceEl && forceEl.checked) fpush('force', '1');
      furl += 'recalc';
    } else {
      furl = '';
    }
    const fullFpUrl = furl + (qp.length ? '?' + qp.join('&') : '');
    const outFp = document.getElementById('apiUrlOutput');
    if (outFp) outFp.value = fullFpUrl;
    renderFpApiHint(qt, fullFpUrl);
    return;
  }
  // ---- 信息中心（info_center_events）：独立路径 /api/ha_data_store/device_events ----
  if (qt === 'info_center_events') {
    const el = (id) => document.getElementById(id);
    const val = (id) => (el(id) ? String(el(id).value || '').trim() : '');
    const qp = [];
    if (selectedApiKey) qp.push('key=' + encodeURIComponent(selectedApiKey));
    const push = (k, v) => {
      if (v !== '' && v !== null && v !== undefined) {
        qp.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
      }
    };
    const timeVal = (id) => val(id).replace('T', ' ');
    push('entity_id', val('apiInfoCenterEntity'));
    push('user_name', val('apiInfoCenterUser'));
    push('action', val('apiInfoCenterAction'));
    push('source_type', val('apiInfoCenterSource'));
    push('room', val('apiInfoCenterRoom'));
    push('start', timeVal('apiInfoCenterStart'));
    push('end', timeVal('apiInfoCenterEnd'));
    push('limit', val('apiInfoCenterLimit'));
    push('offset', val('apiInfoCenterOffset'));
    if (el('apiInfoCenterSplit') && el('apiInfoCenterSplit').checked) qp.push('split=1');
    document.getElementById('apiUrlOutput').value = BASE_PATH + '/api/ha_data_store/device_events'
      + (qp.length ? '?' + qp.join('&') : '');
    return;
  }
  // ---- 通知中心（notice_*）：独立路径 /api/ha_data_store/notifications ----
    // ---- 电力综合查询（pwr_*）：参数全部来自独立参数块，不复用通用行 ----
    const selected = getSelectedApiTable();
  const tables = selected.join(',');
  const entityId = document.getElementById('apiEntityId').value;
  const dateMode = document.getElementById('apiDateMode').value;
  const limit = document.getElementById('apiLimit').value;
  const offset = document.getElementById('apiOffset').value;
  const orderBy = document.getElementById('apiOrderBy').value.trim();
  const fields = document.getElementById('apiFields').value.trim();
  const room = document.getElementById('apiRoom').value;

  let url = BASE_PATH + BASE_URL + '?type=' + qt;
  if (selectedApiKey) url += '&key=' + encodeURIComponent(selectedApiKey);

  // 设备实体清单（device_entities）：entity_id/room 可选
  if (qt === 'device_entities') {
    let deUrl = BASE_PATH + '/api/ha_data_store/query?type=device_entities';
    if (selectedApiKey) deUrl += '&key=' + encodeURIComponent(selectedApiKey);
    if (entityId) deUrl += '&entity_id=' + encodeURIComponent(entityId);
    if (room) deUrl += '&room=' + encodeURIComponent(room);
    document.getElementById('apiUrlOutput').value = deUrl;
    return;
  }

  // 用电量↔电表配置关联（power_energy_joined）
  if (qt === 'power_energy_joined') {
    let peUrl = BASE_PATH + '/api/ha_data_store/query?type=power_energy_joined';
    if (selectedApiKey) peUrl += '&key=' + encodeURIComponent(selectedApiKey);
    if (entityId) peUrl += '&entity_id=' + encodeURIComponent(entityId);
    if (dateMode === 'single') {
      const d = document.getElementById('apiDate').value;
      if (d) peUrl += '&date=' + encodeURIComponent(d);
    } else if (dateMode === 'range') {
      const s = document.getElementById('apiDateStart').value;
      const e = document.getElementById('apiDateEnd').value;
      if (s) peUrl += '&start=' + encodeURIComponent(s);
      if (e) peUrl += '&end=' + encodeURIComponent(e);
    }
    if (limit) peUrl += '&limit=' + encodeURIComponent(limit);
    document.getElementById('apiUrlOutput').value = peUrl;
    return;
  }

  // 实体→网络（push）：独立 RESTful 路径 /push_data/{token} 与 /push_control/{token}。
  // token 本身就是密钥，URL 自鉴权，因此这里刻意不附加 ?key= 参数。
  if (qt.startsWith('push:')) {
    const seg = qt.split(':');
    const kind = seg[1] === 'control' ? 'control' : 'data';
    const id = seg[2];
    const target = (window.__pushCache || []).find(function (x) { return String(x.id) === String(id); });
    const token = target ? (kind === 'control' ? target.control_token : target.push_token) : '';
    const url = token
      ? BASE_PATH + '/api/ha_data_store/push_' + (kind === 'control' ? 'control' : 'data')
        + '/' + encodeURIComponent(token) + '?key=<你的key>'
      : '';
    document.getElementById('apiUrlOutput').value = url;
    renderPushApiHint(kind, target, url);
    return;
  }

  // 日积月累：/api/ha_data_store/daily_stats[/values|/sessions|/entities]
  // 读接口用 query 传参；写接口（save / action）地址只带 key，参数放 JSON body
    // 实体编组：独立路径 /api/ha_data_store/entity_groups[…]
  // 读接口用 query 传参；写接口路径带编组 id，body 示例见提示区
    // 定时精灵：读接口 GET /timer[/tasks|/history|/summary]；写接口 POST /timer[/update|/cancel]
  if (qt.startsWith('timer_')) {
    const timerBase = BASE_PATH + '/api/ha_data_store/timer';
    const tValues = _timerValues();
    let timerUrl = timerBase;
    if (qt === 'timer_tasks') timerUrl += '/tasks';
    else if (qt === 'timer_history') timerUrl += '/history';
    else if (qt === 'timer_entity_tasks') timerUrl += '/entity_tasks';
    else if (qt === 'timer_entity_daily') timerUrl += '/entity_daily';
    else if (qt === 'timer_month_dates') timerUrl += '/month_dates';
    else if (qt === 'timer_summary') timerUrl += '/summary';
    else if (qt === 'timer_update') timerUrl += '/update';
    else if (qt === 'timer_cancel') timerUrl += '/cancel';
    const isTimerWrite = (qt === 'timer_create' || qt === 'timer_update' || qt === 'timer_cancel');
    if (isTimerWrite) {
      // 写接口：地址只带 key，参数放在 POST 的 JSON body（调用示例见下方提示区）
      if (selectedApiKey) timerUrl += '?key=' + encodeURIComponent(selectedApiKey);
    } else {
      const qp = [];
      if (selectedApiKey) qp.push('key=' + encodeURIComponent(selectedApiKey));
      Object.keys(tValues).forEach(function (k) {
        const val = tValues[k];
        if (val !== '' && val !== null && val !== undefined) {
          qp.push(encodeURIComponent(k) + '=' + encodeURIComponent(val));
        }
      });
      if (qp.length) timerUrl += '?' + qp.join('&');
    }
    document.getElementById('apiUrlOutput').value = timerUrl;
    renderTimerApiHint(qt, timerUrl, tValues);
    return;
  }

  // 通讯数据查询：独立路径 /comm，参数从 apiCommParamsBox 读取
  if (qt.startsWith('comm:')) {
    // 查询类型形如 comm:stats:month_in_year，第二段是预设（只决定参数默认值）
    const commParts = qt.slice('comm:'.length).split(':');
    const commType = commParts[0];
    const commPreset = commParts[1] || '';
    let commUrl = BASE_PATH + '/api/ha_data_store/comm?type=' + encodeURIComponent(commType);
    if (selectedApiKey) commUrl += '&key=' + encodeURIComponent(selectedApiKey);
    document.querySelectorAll('#apiCommParamsBox [data-name]').forEach(inp => {
      const key = inp.getAttribute('data-name');
      const val = (inp.value || '').trim();
      if (key && val !== '') commUrl += '&' + encodeURIComponent(key) + '=' + encodeURIComponent(val);
    });
    // 返回字段多选（全不勾选则不带 fields，后端返回全部列）
    const pickedFields = [];
    document.querySelectorAll('#apiCommParamsBox input[data-field-check]:checked').forEach(cb => {
      pickedFields.push(cb.getAttribute('data-field-check'));
    });
    if (pickedFields.length) commUrl += '&fields=' + encodeURIComponent(pickedFields.join(','));
    document.getElementById('apiUrlOutput').value = commUrl;
    renderCommHint(commType, commPreset);
    return;
  }

  // 历史今日（设备 / 环境）：独立路径 /onthisday，参数从 apiOtdParamsBox 读取
    // 个人账单：查询走 /query?type=bill_*；提交/删除走独立 RESTful 路径 /bill/*
    // 新接口（ext）：独立 RESTful 路径 /ext/{name}，参数从 apiCustomParamsBox 读取
  if (qt.startsWith('ext:')) {
    const extName = qt.slice('ext:'.length);
    let extUrl = BASE_PATH + '/api/ha_data_store/ext/' + encodeURIComponent(extName);
    if (selectedApiKey) extUrl += '?key=' + encodeURIComponent(selectedApiKey);
    const params = {};
    document.querySelectorAll('#apiCustomParamsBox input').forEach(inp => {
      const key = inp.getAttribute('data-name');
      const val = inp.value;
      if (key && val !== '') params[key] = val;
    });
    const keys = Object.keys(params).sort();
    let sep = selectedApiKey ? '&' : '?';
    for (const k of keys) {
      extUrl += sep + encodeURIComponent(k) + '=' + encodeURIComponent(params[k]);
      sep = '&';
    }
    document.getElementById('apiUrlOutput').value = extUrl;
    return;
  }

  // 自定义路由：独立 RESTful 路径，参数从 apiCustomParamsBox 读取，按字母序拼接
  if (qt.startsWith('custom:')) {
    const routePath = qt.slice('custom:'.length);
    let customUrl = BASE_PATH + '/api/ha_data_store/custom/' + encodeURIComponent(routePath);
    if (selectedApiKey) customUrl += '?key=' + encodeURIComponent(selectedApiKey);
    const params = {};
    document.querySelectorAll('#apiCustomParamsBox input').forEach(inp => {
      const key = inp.getAttribute('data-name');
      const val = inp.value;
      if (key && val !== '') params[key] = val;
    });
    const keys = Object.keys(params).sort();
    let sep = selectedApiKey ? '&' : '?';
    for (const k of keys) {
      customUrl += sep + encodeURIComponent(k) + '=' + encodeURIComponent(params[k]);
      sep = '&';
    }
    document.getElementById('apiUrlOutput').value = customUrl;
    return;
  }

  // 音乐媒体 API 特殊处理（独立 RESTful 路径，不走 /query）
  if (qt.startsWith('media_')) {
    var base = BASE_PATH + '/api/ha_data_store/media';
    var mediaId = document.getElementById('apiMediaId').value;
    var mediaUser = document.getElementById('apiMediaUser').value;
    var mediaName = document.getElementById('apiMediaName').value;
    var keyParam = selectedApiKey ? ('&key=' + encodeURIComponent(selectedApiKey)) : '';
    var mediaUrl = '';
    switch (qt) {
      case 'media_playlists_list':
        mediaUrl = base + '/playlists';
        if (mediaUser) mediaUrl += '?user=' + encodeURIComponent(mediaUser) + keyParam;
        else if (keyParam) mediaUrl += '?' + keyParam.slice(1);
        break;
      case 'media_playlists_users':
        mediaUrl = base + '/playlists?users=true' + keyParam;
        break;
      case 'media_playlists_create':
        mediaUrl = base + '/playlists' + (keyParam ? ('?' + keyParam.slice(1)) : '');
        if (mediaUrl.indexOf('?') === -1) mediaUrl += '?';
        else mediaUrl += '&';
        mediaUrl += '_method=POST&_body=' + encodeURIComponent(JSON.stringify({user_name: mediaUser, name: mediaName}));
        break;
      case 'media_playlist_detail':
        mediaUrl = base + '/playlists/' + encodeURIComponent(mediaId) + (keyParam ? ('?' + keyParam.slice(1)) : '');
        break;
      case 'media_playlist_refresh':
        mediaUrl = base + '/playlists/' + encodeURIComponent(mediaId) + '?refresh_meta=1' + keyParam + '&_method=PUT';
        break;
      case 'media_playlist_delete':
        mediaUrl = base + '/playlists/' + encodeURIComponent(mediaId) + (keyParam ? ('?' + keyParam.slice(1) + '&_method=DELETE') : '?_method=DELETE');
        break;
      case 'media_song_add':
        mediaUrl = base + '/playlists/' + encodeURIComponent(mediaId) + '/songs' + (keyParam ? ('?' + keyParam.slice(1) + '&_method=POST') : '?_method=POST');
        break;
      case 'media_song_refresh':
        mediaUrl = base + '/songs/' + encodeURIComponent(mediaId) + '?refresh_meta=1' + keyParam + '&_method=PUT';
        break;
      case 'media_song_delete':
        mediaUrl = base + '/songs/' + encodeURIComponent(mediaId) + (keyParam ? ('?' + keyParam.slice(1) + '&_method=DELETE') : '?_method=DELETE');
        break;
      case 'media_song_lyrics':
        mediaUrl = base + '/songs/' + encodeURIComponent(mediaId) + '/lyrics' + (keyParam ? ('?' + keyParam.slice(1)) : '');
        break;
      case 'media_song_cover':
        mediaUrl = base + '/songs/' + encodeURIComponent(mediaId) + '/cover' + (keyParam ? ('?' + keyParam.slice(1)) : '');
        break;
    }
    document.getElementById('apiUrlOutput').value = mediaUrl;
    return;
  }

  // 简单自动化 API 特殊处理（独立 RESTful 路径，不走 /query）
  if (qt.startsWith('auto_')) {
    const autoBase = BASE_PATH + '/api/ha_data_store/automations';
    const autoId = document.getElementById('apiAutoId').value.trim();
    const autoKeyword = document.getElementById('apiAutoKeyword').value.trim();
    const autoStatus = document.getElementById('apiAutoStatus').value;
    const autoForce = document.getElementById('apiAutoForce').checked;
    const autoKey = selectedApiKey ? ('&key=' + encodeURIComponent(selectedApiKey)) : '';
    function autoJoin(params) {
      let u = autoBase + (autoKey ? ('?' + autoKey.slice(1)) : '');
      let sep = autoKey ? '&' : '?';
      params.forEach(kv => { u += sep + kv; sep = '&'; });
      return u;
    }
    let autoUrl = '';
    switch (qt) {
      case 'auto_list': {
        const p = [];
        if (autoKeyword) p.push('keyword=' + encodeURIComponent(autoKeyword));
        if (limit) p.push('limit=' + encodeURIComponent(limit));
        if (offset) p.push('offset=' + encodeURIComponent(offset));
        autoUrl = autoJoin(p);
        break;
      }
      case 'auto_lookup': {
        const p = [];
        if (autoKeyword) p.push('name=' + encodeURIComponent(autoKeyword));
        if (document.getElementById('apiAutoFuzzy').checked) p.push('fuzzy=1');
        const d = document.getElementById('apiDate').value;
        if (d) p.push('date=' + encodeURIComponent(d));
        if (limit) p.push('limit=' + encodeURIComponent(limit));
        autoUrl = autoJoin(p).replace('/automations', '/automation_lookup');
        break;
      }
      case 'auto_logs': {
        const p = [];
        if (autoId) p.push('automation_id=' + encodeURIComponent(autoId));
        if (autoKeyword) p.push('keyword=' + encodeURIComponent(autoKeyword));
        if (autoStatus) p.push('status=' + encodeURIComponent(autoStatus));
        const d = document.getElementById('apiDate').value;
        if (d) p.push('date=' + encodeURIComponent(d));
        if (limit) p.push('limit=' + encodeURIComponent(limit));
        if (offset) p.push('offset=' + encodeURIComponent(offset));
        autoUrl = autoJoin(p).replace('/automations', '/automation_logs');
        break;
      }
      case 'auto_stats':
        autoUrl = autoJoin([]).replace('/automations', '/automation_stats');
        break;
      case 'auto_create':
        autoUrl = autoJoin(['_method=POST']);
        break;
      case 'auto_update':
        autoUrl = autoJoin(['_method=PUT']).replace('/automations', '/automations/' + encodeURIComponent(autoId));
        break;
      case 'auto_delete':
        autoUrl = autoJoin(['_method=DELETE']).replace('/automations', '/automations/' + encodeURIComponent(autoId));
        break;
      case 'auto_run': {
        const p = ['_method=POST'];
        if (autoForce) p.push('force=1');
        autoUrl = autoJoin(p).replace('/automations', '/automations/' + encodeURIComponent(autoId) + '/run');
        break;
      }
      case 'auto_logs_clear': {
        const p = ['_method=DELETE'];
        if (autoId) p.push('automation_id=' + encodeURIComponent(autoId));
        if (limit) p.push('days=' + encodeURIComponent(limit));
        autoUrl = autoJoin(p).replace('/automations', '/automation_logs');
        break;
      }
    }
    document.getElementById('apiUrlOutput').value = autoUrl;
    return;
  }

  // 实体上报 API 特殊处理（独立 RESTful 路径，不走 /query）
  if (qt === 'report_auto_entities') {
    let reUrl = BASE_PATH + '/api/ha_data_store/report/auto_entities';
    if (selectedApiKey) reUrl += '?key=' + encodeURIComponent(selectedApiKey);
    document.getElementById('apiUrlOutput').value = reUrl;
    return;
  }

  // 实体上报复合查询（独立 RESTful 路径 /api/ha_data_store/report/search）
  if (qt === 'report_search') {
    let rsUrl = BASE_PATH + '/api/ha_data_store/report/search';
    if (selectedApiKey) rsUrl += '?key=' + encodeURIComponent(selectedApiKey);
    const rows = document.querySelectorAll('#reportCondList .rep-cond');
    let condCount = 0;
    rows.forEach(row => {
      const f = (row.querySelector('.rep-field') ? row.querySelector('.rep-field').value : '');
      const op = (row.querySelector('.rep-op') ? row.querySelector('.rep-op').value : 'eq');
      const v = (row.querySelector('.rep-val') ? row.querySelector('.rep-val').value : '').trim();
      if (!f || !v) return;
      const c = (row.querySelector('.rep-conn') ? row.querySelector('.rep-conn').value : 'and');
      const sep = (rsUrl.indexOf('?') === -1) ? '?' : '&';
      rsUrl += sep + 'f=' + encodeURIComponent(f) + '&op=' + encodeURIComponent(op)
             + '&v=' + encodeURIComponent(v) + '&c=' + encodeURIComponent(c);
      condCount++;
    });
    const limit = document.getElementById('reportLimit').value;
    const offset = document.getElementById('reportOffset').value;
    const of = document.getElementById('reportOrderField').value;
    const od = document.getElementById('reportOrderDir').value;
    if (limit !== '') rsUrl += (rsUrl.indexOf('?') === -1 ? '?' : '&') + 'limit=' + encodeURIComponent(limit);
    if (offset && offset !== '0') rsUrl += (rsUrl.indexOf('?') === -1 ? '?' : '&') + 'offset=' + encodeURIComponent(offset);
    if (of) rsUrl += (rsUrl.indexOf('?') === -1 ? '?' : '&') + 'order_by=' + encodeURIComponent(of)
                   + '&order=' + encodeURIComponent(od);
    if (condCount === 0) rsUrl += (rsUrl.indexOf('?') === -1 ? '?' : '&') + '_all=1';
    document.getElementById('apiUrlOutput').value = rsUrl;
    return;
  }


  // 用电计量 API（独立 RESTful 路径 /api/ha_data_store/power_energy）
  // 注：power_energy_joined / power_energy_multi 走通用 /query?type= 体系，
  //     分别见下方 power_energy_joined 分支与 isMultiEntitiesApi 分支
  if (qt.startsWith('power_') && qt !== 'power_energy_joined'
      && qt !== 'power_energy_multi') {
    const pBase = BASE_PATH + '/api/ha_data_store/power_energy';
    const room = (document.getElementById('apiRoom') ? document.getElementById('apiRoom').value : '').trim();
    const srcEntity = (document.getElementById('apiEntityId') ? document.getElementById('apiEntityId').value : '').trim();
    const d = (document.getElementById('apiDateSingle') ? document.getElementById('apiDateSingle').value : '')
      || (document.getElementById('apiDate') ? document.getElementById('apiDate').value : '');
    let qs = '';
    if (qt === 'power_configs') {
      qs = 'type=configs';
    } else {
      qs = 'type=query&kind=' + (qt === 'power_latest' ? 'latest' :
        qt === 'power_daily' ? 'daily' : qt === 'power_monthly' ? 'monthly' :
        qt === 'power_yearly' ? 'yearly' : 'range');
      if (srcEntity) qs += '&entity_id=' + encodeURIComponent(srcEntity);
      if (room) qs += '&room=' + encodeURIComponent(room);
      if (qt === 'power_latest') { /* latest 无需日期 */ }
      else if (qt === 'power_daily') { if (d) qs += '&date=' + encodeURIComponent(d); }
      else if (qt === 'power_monthly') { if (d) qs += '&month=' + encodeURIComponent(d); }
      else if (qt === 'power_yearly') { if (d) qs += '&year=' + encodeURIComponent(d); }
      else if (qt === 'power_range') {
        if (d) {
          qs += '&start=' + encodeURIComponent(d);
          const eDt = new Date(d + 'T00:00:00');
          eDt.setDate(eDt.getDate() + 30);
          const e = eDt.getFullYear() + '-' + String(eDt.getMonth()+1).padStart(2,'0') + '-' + String(eDt.getDate()).padStart(2,'0');
          qs += '&end=' + encodeURIComponent(e);
        }
      }
    }
    let pUrl = pBase + '?' + qs;
    if (selectedApiKey) pUrl += '&key=' + encodeURIComponent(selectedApiKey);
    document.getElementById('apiUrlOutput').value = pUrl;
    return;
  }

  // ---- 通用指标引擎（metrics_query / metrics_catalog）----
  // 必须放在「按接口族分支」之外：这两个 type 不属于任何既有接口族，
  // 写在族分支内部永远执行不到（曾导致参数拼不进 URL）。
  if (qt === 'metrics_catalog') {
    const elCat = document.getElementById('apiMetricCat');
    if (elCat && elCat.value) url += '&category=' + encodeURIComponent(elCat.value);
    const elKw = document.getElementById('apiMetricKw');
    if (elKw && elKw.value.trim()) url += '&keyword=' + encodeURIComponent(elKw.value.trim());
    const elDis = document.getElementById('apiMetricIncludeDisabled');
    if (elDis && elDis.checked) url += '&enabled_only=0';
    document.getElementById('apiUrlOutput').value = url;
    return;
  }
  if (qt === 'metrics_query') {
    const elMid = document.getElementById('apiMetricId');
    if (elMid && elMid.value) url += '&metric_id=' + encodeURIComponent(elMid.value);
    url += multiTimeQuery();
    // 复用「多实体接口区」的实体输入框（metrics_query 支持 entities 过滤）
    const elMe = document.getElementById('apiMultiEntities');
    if (elMe && elMe.value.trim()) {
      url += '&entities=' + encodeURIComponent(elMe.value.trim());
    }
    const elGb = document.getElementById('apiMetricGroupBy');
    if (elGb && elGb.value) url += '&group_by=' + encodeURIComponent(elGb.value);
    const elAg = document.getElementById('apiMetricAgg');
    if (elAg && elAg.value) url += '&agg=' + encodeURIComponent(elAg.value);
    const elOd = document.getElementById('apiMetricOrder');
    if (elOd && elOd.value) url += '&order=' + encodeURIComponent(elOd.value);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // vacuum_history 模式特殊处理
  if (qt === 'vacuum_history') {
    if (entityId) url += '&vacuum_id=' + encodeURIComponent(entityId);
    const d = document.getElementById('apiDate').value;
    if (d) url += '&date=' + encodeURIComponent(d);
    if (limit) url += '&limit=' + encodeURIComponent(limit);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // rooms_daily 模式特殊处理
  if (qt === 'rooms_daily') {
    const cat = document.getElementById('apiCategory').value;
    url += '&category=' + encodeURIComponent(cat);
    const d = document.getElementById('apiDate').value;
    if (d) url += '&date=' + encodeURIComponent(d);
    if (cat === 'attribute' && tables) url += '&attr_type=' + encodeURIComponent(tables);
    if (cat === 'environment' && tables) url += '&metric=' + encodeURIComponent(tables);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // rooms_multi_metric 模式特殊处理
  if (qt === 'rooms_multi_metric') {
    const d = document.getElementById('apiDate').value;
    if (d) url += '&date=' + encodeURIComponent(d);
    const cbs = document.querySelectorAll('#apiMetricsCbs input[type="checkbox"]:checked');
    if (cbs.length > 0) {
      const metrics = Array.from(cbs).map(cb => cb.value).join(',');
      url += '&metrics=' + encodeURIComponent(metrics);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // entity_data_dates 模式特殊处理
  if (qt === 'entity_data_dates') {
    if (entityId) url += '&entity_id=' + encodeURIComponent(entityId);
    const month = document.getElementById('apiMonth').value;
    if (month) url += '&month=' + encodeURIComponent(month);
    const dateField = document.getElementById('apiDateField').value;
    if (dateField) url += '&date_field=' + encodeURIComponent(dateField);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // room_data_dates 模式特殊处理
  if (qt === 'room_data_dates') {
    if (room) url += '&room=' + encodeURIComponent(room);
    const catCbs = document.querySelectorAll('#apiRoomDataCatCbs input[type="checkbox"]:checked');
    if (catCbs.length > 0) {
      const cats = Array.from(catCbs).map(cb => cb.value).join(',');
      url += '&category=' + encodeURIComponent(cats);
    }
    const month = document.getElementById('apiMonth').value;
    if (month) url += '&month=' + encodeURIComponent(month);
    const dateField = document.getElementById('apiDateField').value;
    if (dateField) url += '&date_field=' + encodeURIComponent(dateField);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // all_rooms_data_dates 模式特殊处理（全屋，不传 room）
  if (qt === 'all_rooms_data_dates') {
    const catCbs = document.querySelectorAll('#apiRoomDataCatCbs input[type="checkbox"]:checked');
    if (catCbs.length > 0) {
      const cats = Array.from(catCbs).map(cb => cb.value).join(',');
      url += '&category=' + encodeURIComponent(cats);
    }
    const month = document.getElementById('apiMonth').value;
    if (month) url += '&month=' + encodeURIComponent(month);
    const dateField = document.getElementById('apiDateField').value;
    if (dateField) url += '&date_field=' + encodeURIComponent(dateField);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // aggregate_daily 模式特殊处理
  if (qt === 'aggregate_daily') {
    if (entityId) url += '&entity_id=' + encodeURIComponent(entityId);
    const month = document.getElementById('apiMonth').value;
    if (month) url += '&month=' + encodeURIComponent(month);
    const dateField = document.getElementById('apiDateField').value;
    if (dateField) url += '&date_field=' + encodeURIComponent(dateField);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // aggregate_monthly 模式特殊处理
  if (qt === 'aggregate_monthly') {
    if (entityId) url += '&entity_id=' + encodeURIComponent(entityId);
    const year = document.getElementById('apiYear').value;
    if (year) url += '&year=' + encodeURIComponent(year);
    const dateField = document.getElementById('apiDateField').value;
    if (dateField) url += '&date_field=' + encodeURIComponent(dateField);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // aggregate_yearly 模式特殊处理
  if (qt === 'aggregate_yearly') {
    if (entityId) url += '&entity_id=' + encodeURIComponent(entityId);
    const dateField = document.getElementById('apiDateField').value;
    if (dateField) url += '&date_field=' + encodeURIComponent(dateField);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // 实体按日用电模式特殊处理（单实体：指定年 / 全部历史）
  if (qt === 'entity_daily_by_year' || qt === 'entity_daily_all') {
    if (!entityId) {
      document.getElementById('apiUrlOutput').value = url + '（请先选择实体 ID）';
      return;
    }
    url += '&entity_id=' + encodeURIComponent(entityId);
    if (qt === 'entity_daily_by_year') {
      const year = document.getElementById('apiYear').value;
      if (!year) {
        document.getElementById('apiUrlOutput').value = url + '（请先填写年份）';
        return;
      }
      url += '&year=' + encodeURIComponent(year);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // 全部实体按月按日模式特殊处理（平铺 rows / 按日分组 days，只需月份）
  if (qt === 'entities_daily_flat' || qt === 'entities_daily_by_day') {
    const month = document.getElementById('apiMonth').value;
    if (!month) {
      document.getElementById('apiUrlOutput').value = url + '（请先选择月份）';
      return;
    }
    url += '&month=' + encodeURIComponent(month);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // 实体时段分布（几点使用/分时用电）：实体ID + 可选时间范围
  if (qt === 'entity_hour_dist') {
    if (!entityId) {
      document.getElementById('apiUrlOutput').value = url + '（请先选择实体 ID）';
      return;
    }
    url += '&entity_id=' + encodeURIComponent(entityId);
    const dm = document.getElementById('apiDateMode').value;
    if (dm === 'single') {
      const d = document.getElementById('apiDate').value;
      if (d) url += '&date=' + encodeURIComponent(d);
    } else if (dm === 'range') {
      const s = document.getElementById('apiDateStart').value;
      const e = document.getElementById('apiDateEnd').value;
      if (s) url += '&start=' + encodeURIComponent(s);
      if (e) url += '&end=' + encodeURIComponent(e);
    } else {
      // 全部历史：如填了月份则按月份，否则按年份（二者取其一）
      const m = document.getElementById('apiMonth').value;
      const y = document.getElementById('apiYear').value;
      if (m) url += '&month=' + encodeURIComponent(m);
      else if (y) url += '&year=' + encodeURIComponent(y);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // 设备小时开启日期（几点开过）：实体ID + hour(必填) + 可选时间范围
  if (qt === 'entity_hour_dates') {
    if (!entityId) {
      document.getElementById('apiUrlOutput').value = url + '（请先选择实体 ID）';
      return;
    }
    const hour = document.getElementById('apiHour').value;
    if (!hour) {
      document.getElementById('apiUrlOutput').value = url + '（请先选择小时）';
      return;
    }
    url += '&entity_id=' + encodeURIComponent(entityId) + '&hour=' + encodeURIComponent(hour);
    const dm = document.getElementById('apiDateMode').value;
    if (dm === 'single') {
      const d = document.getElementById('apiDate').value;
      if (d) url += '&date=' + encodeURIComponent(d);
    } else if (dm === 'range') {
      const s = document.getElementById('apiDateStart').value;
      const e = document.getElementById('apiDateEnd').value;
      if (s) url += '&start=' + encodeURIComponent(s);
      if (e) url += '&end=' + encodeURIComponent(e);
    } else {
      const m = document.getElementById('apiMonth').value;
      const y = document.getElementById('apiYear').value;
      if (m) url += '&month=' + encodeURIComponent(m);
      else if (y) url += '&year=' + encodeURIComponent(y);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // 多实体接口：汇聚 / 日期 / 时段 / 星期网格 / 用电量与设备用时聚合
  // （entities 逗号分隔，留空=全部；可选时间段）
  //
  // 注意：必须用模块级 isMultiBucketApiType()/isMultiEntitiesApiType() 判断，
  // 不能引用 onApiTypeChange() 里的局部变量（isMultiBucketApi 等只属于那个作用域，
  // 在此引用会抛 ReferenceError，表现为"生成的 API URL"为空）
  const isBucketApiMode = isMultiBucketApiType(qt);
  if (isMultiEntitiesApiType(qt)) {
    const ents = document.getElementById('apiMultiEntities').value.trim();
    if (ents) url += '&entities=' + encodeURIComponent(ents);
    const sD = document.getElementById('apiAggStart').value;
    const eD = document.getElementById('apiAggEnd').value;

    // ---- 设备类·历史同期：只带 scope（无时间参数）----
    if (qt === 'device_usage_history') {
      url += '&scope=' + encodeURIComponent(
        document.getElementById('apiDevScope').value || 'today');
      document.getElementById('apiUrlOutput').value = url;
      return;
    }
    // ---- 设备类·合计：scope + 年/月/日 ----
    if (qt === 'device_usage_total') {
      const scope = document.getElementById('apiDevScope').value || 'all';
      url += '&scope=' + encodeURIComponent(scope);
      const vy = document.getElementById('apiDevScopeYear').value.trim();
      const vm = document.getElementById('apiDevScopeMonth').value.trim();
      const vd = document.getElementById('apiDevScopeDate').value;
      if (scope === 'year' && vy) url += '&year=' + encodeURIComponent(vy);
      if (scope === 'month') {
        if (vy) url += '&year=' + encodeURIComponent(vy);
        if (vm) url += '&month=' + encodeURIComponent(vm);
      }
      if (scope === 'date' && vd) url += '&date=' + encodeURIComponent(vd);
      document.getElementById('apiUrlOutput').value = url;
      return;
    }
    // ---- 设备类·明细：时间模式（全部/时间段/指定日/指定月/指定年）+ 分页 ----
    if (isDevDetailApiType(qt)) {
      url += multiTimeQuery();
      const lim = document.getElementById('apiDevLimit').value.trim();
      const off = document.getElementById('apiDevOffset').value.trim();
      if (lim) url += '&limit=' + encodeURIComponent(lim);
      if (off) url += '&offset=' + encodeURIComponent(off);
      const elFull = document.getElementById('apiDevFull');
      if (elFull && elFull.checked) url += '&full=1';
      // 合计节点默认返回；取消勾选时显式传 summary=0
      const elSum = document.getElementById('apiDevSummary');
      if (elSum && !elSum.checked) url += '&summary=0';
      document.getElementById('apiUrlOutput').value = url;
      return;
    }

    // ---- device_last_used（近期使用设备）：时间模式与窗口天数互斥 + 过滤/运行中/明细 ----
    // 全部时间     → window_days=0（不限窗口，真正全量）
    // 最近 N 天    → window_days=N（留空 = 用设置实体 number.ha_data_store_recent_days）
    // 时间段/指定日/月/年 → multiTimeQuery()（不带 window_days，后端按 on_time 过滤）
    if (qt === 'device_last_used') {
      const tmode = (document.getElementById('apiMultiTimeMode') || { value: 'window' }).value;
      if (tmode === 'all') {
        url += '&window_days=0';
      } else if (tmode === 'window') {
        const elWinDays = document.getElementById('apiMultiTimeWindowDays');
        const wd = elWinDays ? (elWinDays.value || '').trim() : '';
        if (wd) url += '&window_days=' + encodeURIComponent(wd);
      } else {
        url += multiTimeQuery();
      }
      const elFilter = document.getElementById('apiRecentExcludeFilter');
      if (elFilter && !elFilter.checked) url += '&filter=0';
      const elRunning = document.getElementById('apiRecentRunning');
      if (elRunning && elRunning.checked) url += '&running=1';
      const elDetail = document.getElementById('apiRecentDetail');
      if (elDetail && !elDetail.checked) url += '&detail=0';
      const elDevLimit2 = document.getElementById('apiDevLimit');
      if (elDevLimit2 && elDevLimit2.value.trim()) {
        url += '&limit=' + encodeURIComponent(elDevLimit2.value.trim());
      }
      document.getElementById('apiUrlOutput').value = url;
      return;
    }

    // ---- timeline / room_occupancy（家庭洞察）：时间模式 + 各自专属参数 ----
    if (qt === 'timeline' || qt === 'room_occupancy') {
      url += multiTimeQuery();
      if (qt === 'timeline') {
        const allSrc = ['device', 'user_action', 'automation', 'vacuum', 'xiaoai', 'health', 'printer'];
        const srcs = Array.from(document.querySelectorAll('#apiTlSources input[type="checkbox"]:checked'))
          .map(cb => cb.value);
        if (srcs.length && srcs.length < allSrc.length) {
          url += '&sources=' + encodeURIComponent(srcs.join(','));
        }
        const tlEv = document.getElementById('apiTlEvents').value;
        if (tlEv) url += '&events=' + encodeURIComponent(tlEv);
        const tlKw = document.getElementById('apiTlKeyword').value.trim();
        if (tlKw) url += '&keyword=' + encodeURIComponent(tlKw);
        const tlLimit = document.getElementById('apiTlLimit').value.trim();
        if (tlLimit) url += '&limit=' + encodeURIComponent(tlLimit);
      } else {
        const roRooms = document.getElementById('apiRoRooms').value.trim();
        if (roRooms) url += '&rooms=' + encodeURIComponent(roRooms);
        const roBucket = document.getElementById('apiRoBucket').value;
        if (roBucket && roBucket !== 'none') url += '&bucket=' + encodeURIComponent(roBucket);
        if (document.getElementById('apiRoIncludeEmpty').checked) url += '&include_empty=1';
        if (!document.getElementById('apiRoDoor').checked) url += '&door=0';
      }
      document.getElementById('apiUrlOutput').value = url;
      return;
    }

    // ---- entities_dates（多实体有数据日期）：时间模式 + 分组方式 ----
    if (qt === 'entities_dates') {
      url += multiTimeQuery();
      url += '&group=' + encodeURIComponent(document.getElementById('apiMultiGroup').value);
      document.getElementById('apiUrlOutput').value = url;
      return;
    }

    if (isBucketApiMode) {
      // 时间模式：全部 / 时间段(start,end) / 指定日(date) / 指定月(month) / 指定年(year)
      url += multiTimeQuery();
      // bucket=day|month|year；view=entity(实体→时间桶) | date(时间桶→实体)
      url += '&bucket=' + encodeURIComponent(document.getElementById('apiAggBucket').value)
           + '&view=' + encodeURIComponent(document.getElementById('apiAggView').value);
      document.getElementById('apiUrlOutput').value = url;
      return;
    }
    if (sD) url += '&start=' + encodeURIComponent(sD);
    if (eD) url += '&end=' + encodeURIComponent(eD);
    if (qt === 'entities_weekday_hours') {
      url += '&dim=' + encodeURIComponent(document.getElementById('apiGridDim').value)
           + '&group=' + encodeURIComponent(document.getElementById('apiMultiGroup').value);
    } else {
      url += '&group=' + encodeURIComponent(document.getElementById('apiMultiGroup').value);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // aggregate_room_daily 模式特殊处理（房间+月→每日，多类别）
  if (qt === 'aggregate_room_daily') {
    if (room) url += '&room=' + encodeURIComponent(room);
    const month = document.getElementById('apiMonth').value;
    if (month) url += '&month=' + encodeURIComponent(month);
    const catCbs = document.querySelectorAll('#apiRoomDataCatCbs input[type="checkbox"]:checked');
    if (catCbs.length > 0) {
      const cats = Array.from(catCbs).map(cb => cb.value).join(',');
      url += '&category=' + encodeURIComponent(cats);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // aggregate_room_monthly 模式特殊处理（房间+年→每月，多类别）
  if (qt === 'aggregate_room_monthly') {
    if (room) url += '&room=' + encodeURIComponent(room);
    const year = document.getElementById('apiYear').value;
    if (year) url += '&year=' + encodeURIComponent(year);
    const catCbs = document.querySelectorAll('#apiRoomDataCatCbs input[type="checkbox"]:checked');
    if (catCbs.length > 0) {
      const cats = Array.from(catCbs).map(cb => cb.value).join(',');
      url += '&category=' + encodeURIComponent(cats);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // aggregate_room_yearly_daily 模式特殊处理（房间+年→每日，多类别）
  if (qt === 'aggregate_room_yearly_daily') {
    if (room) url += '&room=' + encodeURIComponent(room);
    const year = document.getElementById('apiYear').value;
    if (year) url += '&year=' + encodeURIComponent(year);
    const catCbs = document.querySelectorAll('#apiRoomDataCatCbs input[type="checkbox"]:checked');
    if (catCbs.length > 0) {
      const cats = Array.from(catCbs).map(cb => cb.value).join(',');
      url += '&category=' + encodeURIComponent(cats);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // 全屋用电/用时模式特殊处理（年/月/日）
  if (qt === 'whole_house_usage') {
    const whScope = document.getElementById('apiWhScope').value;
    const whVal = (document.getElementById('apiWhVal').value || '').trim();
    if (!whVal) {
      document.getElementById('apiUrlOutput').value = url + '（请先选择统计范围并输入年/月/日）';
      return;
    }
    if (whScope === 'year') {
      url += '&year=' + encodeURIComponent(whVal);
    } else if (whScope === 'month') {
      const m = whVal.slice(0, 7);
      if (m) url += '&year=' + encodeURIComponent(m.slice(0, 4)) + '&month=' + encodeURIComponent(m);
    } else {
      const d = whVal.slice(0, 10);
      if (d) url += '&year=' + encodeURIComponent(d.slice(0, 4)) + '&date=' + encodeURIComponent(d);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // 排行榜模式特殊处理
  if (qt === 'ranking_daily') {
    const d = document.getElementById('apiDate').value;
    if (d) url += '&date=' + encodeURIComponent(d);
    if (limit) url += '&limit=' + encodeURIComponent(limit);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }
  if (qt === 'ranking_monthly') {
    const month = document.getElementById('apiMonth').value;
    if (month) url += '&month=' + encodeURIComponent(month);
    if (limit) url += '&limit=' + encodeURIComponent(limit);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }
  if (qt === 'ranking_yearly') {
    const year = document.getElementById('apiYear').value;
    if (year) url += '&year=' + encodeURIComponent(year);
    if (limit) url += '&limit=' + encodeURIComponent(limit);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // 健康记录模式特殊处理
  if (qt === 'health_history' || qt === 'health_latest') {
    const name = document.getElementById('apiHealthName').value;
    if (name) url += '&name=' + encodeURIComponent(name);
    if (qt === 'health_history') {
      const healthType = document.getElementById('apiHealthType').value;
      if (healthType) url += '&health_type=' + encodeURIComponent(healthType);
      if (limit) url += '&limit=' + encodeURIComponent(limit);
      if (offset && Number(offset) > 0) url += '&offset=' + encodeURIComponent(offset);
      if (orderBy) url += '&order_by=' + encodeURIComponent(orderBy);
      if (dateMode === 'single') {
        const d = document.getElementById('apiDate').value;
        if (d) url += '&start=' + encodeURIComponent(d);
      } else if (dateMode === 'range') {
        const ds = document.getElementById('apiDateStart').value;
        const de = document.getElementById('apiDateEnd').value;
        if (ds) url += '&start=' + encodeURIComponent(ds);
        if (de) url += '&end=' + encodeURIComponent(de);
      }
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // 小爱对话记录模式特殊处理
  if (qt === 'xiaoai_history') {
    if (entityId) url += '&entity_id=' + encodeURIComponent(entityId);
    if (dateMode === 'single') {
      const d = document.getElementById('apiDate').value;
      if (d) url += '&start=' + encodeURIComponent(d);
    } else if (dateMode === 'range') {
      const ds = document.getElementById('apiDateStart').value;
      const de = document.getElementById('apiDateEnd').value;
      if (ds) url += '&start=' + encodeURIComponent(ds);
      if (de) url += '&end=' + encodeURIComponent(de);
    }
    if (limit) url += '&limit=' + encodeURIComponent(limit);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // 打印数据查询模式特殊处理
  if (qt === 'printer_years' || qt === 'printer_month_dates' || qt === 'printer_total' ||
      qt === 'printer_monthly_total' ||
      qt === 'printer_daily_range' || qt === 'printer_detail') {
    if (entityId) url += '&stats_entity=' + encodeURIComponent(entityId);
    if (qt === 'printer_month_dates') {
      const m = document.getElementById('apiMonth').value;
      if (m) url += '&month=' + encodeURIComponent(m);
    } else if (qt === 'printer_daily_range') {
      const ds = document.getElementById('apiDateStart').value;
      const de = document.getElementById('apiDateEnd').value;
      if (ds) url += '&start=' + encodeURIComponent(ds);
      if (de) url += '&end=' + encodeURIComponent(de);
    } else if (qt === 'printer_detail') {
      const d = document.getElementById('apiDate').value;
      if (d) url += '&date=' + encodeURIComponent(d);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // electricity_standard 模式特殊处理
  if (qt === 'electricity_standard') {
    if (entityId) url += '&entity_id=' + encodeURIComponent(entityId);
    const dayTable = document.getElementById('apiEleDayTable').value.trim();
    const monthTable = document.getElementById('apiEleMonthTable').value.trim();
    const yearTable = document.getElementById('apiEleYearTable').value.trim();
    if (dayTable && dayTable !== 'attr_ele_day') url += '&day_table=' + encodeURIComponent(dayTable);
    if (monthTable && monthTable !== 'attr_ele_month') url += '&month_table=' + encodeURIComponent(monthTable);
    if (yearTable && yearTable !== 'attr_ele_year') url += '&year_table=' + encodeURIComponent(yearTable);
    const dayLimit = document.getElementById('apiEleDayLimit').value;
    const monthLimit = document.getElementById('apiEleMonthLimit').value;
    const yearLimit = document.getElementById('apiEleYearLimit').value;
    if (dayLimit && Number(dayLimit) > 0) url += '&day_limit=' + encodeURIComponent(dayLimit);
    if (monthLimit && Number(monthLimit) > 0) url += '&month_limit=' + encodeURIComponent(monthLimit);
    if (yearLimit && Number(yearLimit) > 0) url += '&year_limit=' + encodeURIComponent(yearLimit);
    const translatedField = document.getElementById('apiEleTranslatedField').value;
    if (translatedField !== undefined && translatedField !== 'dayEleCost') {
      // 非默认值才传递，保持向后兼容
      url += '&translated_field=' + encodeURIComponent(translatedField);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // attr_daily 模式特殊处理（仅单表）
  if (qt === 'attr_daily') {
    const attrType = document.getElementById('apiAttrDailyType').value;
    if (attrType) url += '&attr_type=' + encodeURIComponent(attrType);
    if (entityId) url += '&entity_id=' + encodeURIComponent(entityId);
    const month = document.getElementById('apiMonth').value;
    if (month) url += '&month=' + encodeURIComponent(month);
    const dateField = document.getElementById('apiDateField').value;
    if (dateField) url += '&date_field=' + encodeURIComponent(dateField);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  if (qt.startsWith('attr_')) { if (tables) url += '&attr_type=' + encodeURIComponent(tables); }

  // 设备用户维度查询组专用（device_history 的 on_user/off_user 字段）
  if (qt === 'device_users_list' || qt === 'device_user_history' || qt === 'device_user_summary' ||
      qt === 'device_on_user_history' || qt === 'device_off_user_history' || qt === 'device_user_by_date' ||
      qt === 'device_user_by_month' || qt === 'device_user_month_dates') {
    const userName = document.getElementById('apiDeviceUserName').value.trim();
    const dir = document.getElementById('apiDeviceUserDir').value;
    // 用户过滤：device_user_history / device_user_summary 均支持可选 user_name；
    // on/off 查询同样支持（可选）
    if (userName) url += '&user_name=' + encodeURIComponent(userName);
    // 方向：仅 device_user_history 使用 direction 参数
    if (qt === 'device_user_history' && dir && dir !== 'both') {
      url += '&direction=' + encodeURIComponent(dir);
    }
    if (entityId) url += '&entity_id=' + encodeURIComponent(entityId);
    if (room) url += '&room=' + encodeURIComponent(room);
    // 月份模式（device_user_by_month / device_user_month_dates）
    if (qt === 'device_user_by_month' || qt === 'device_user_month_dates') {
      const m = document.getElementById('apiMonth').value;
      if (m) url += '&month=' + encodeURIComponent(m);
    }
    // 日期模式
    else if (dateMode === 'single') {
      const d = document.getElementById('apiDate').value;
      if (d) url += '&date=' + encodeURIComponent(d);
    } else if (dateMode === 'range') {
      const ds = document.getElementById('apiDateStart').value;
      const de = document.getElementById('apiDateEnd').value;
      if (ds) url += '&start=' + encodeURIComponent(ds);
      if (de) url += '&end=' + encodeURIComponent(de);
    }
    if (limit) url += '&limit=' + encodeURIComponent(limit);
    document.getElementById('apiUrlOutput').value = url;
    return;
  }

  // 用户动作查询组专用
  if (qt.startsWith('user_actions_')) {
    if (entityId) url += '&entity_id=' + encodeURIComponent(entityId);
    if (qt === 'user_actions_daily') {
      const d = document.getElementById('apiDate').value;
      if (d) url += '&date=' + encodeURIComponent(d);
    } else if (qt === 'user_actions_range') {
      const ds = document.getElementById('apiDateStart').value;
      const de = document.getElementById('apiDateEnd').value;
      if (ds) url += '&start=' + encodeURIComponent(ds);
      if (de) url += '&end=' + encodeURIComponent(de);
    } else if (qt === 'user_actions_month_dates') {
      const m = document.getElementById('apiMonth').value;
      if (m) url += '&month=' + encodeURIComponent(m);
    }
    if (limit && (qt === 'user_actions_daily' || qt === 'user_actions_range' || qt === 'user_actions_entity_summary')) {
      url += '&limit=' + encodeURIComponent(limit);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }
  // 数据可用性（有数据的 年 / 年月 / 年月日）：
  //   设备类按实体（entity_id 可逗号多选，留空=全部）；环境类按指标类型（tables 即勾选的 metric）
  else if (qt === 'device_data_periods' || qt === 'env_data_periods') {
    if (qt === 'env_data_periods') {
      // 环境指标取「指标（可多选）」复选框（apiMetricsCbs），不是表名复选框
      const mCbs = document.querySelectorAll('#apiMetricsCbs input[type="checkbox"]:checked');
      if (mCbs.length > 0) {
        url += '&metric=' + encodeURIComponent(
          Array.from(mCbs).map(cb => cb.value).join(','));
      }
    }
    if (entityId) url += '&entity_id=' + encodeURIComponent(entityId);
    const lvEl = document.getElementById('apiLevel');
    const lv = (lvEl && lvEl.value) || 'year';
    url += '&level=' + encodeURIComponent(lv);
    if (lv !== 'year') {
      const y = document.getElementById('apiYear').value;
      if (y) url += '&year=' + encodeURIComponent(y);
    }
    if (lv === 'day') {
      const m = document.getElementById('apiMonth').value;
      if (m) url += '&month=' + encodeURIComponent(m);
    }
    document.getElementById('apiUrlOutput').value = url;
    return;
  }
  else if (qt.startsWith('env_')) { if (tables) url += '&metric=' + encodeURIComponent(tables); }
  if (entityId) url += '&entity_id=' + encodeURIComponent(entityId);
  if (dateMode === 'single') {
    const d = document.getElementById('apiDate').value;
    if (d) url += '&date=' + encodeURIComponent(d);
  } else if (dateMode === 'range') {
    const ds = document.getElementById('apiDateStart').value;
    const de = document.getElementById('apiDateEnd').value;
    if (ds) url += '&start=' + encodeURIComponent(ds);
    if (de) url += '&end=' + encodeURIComponent(de);
  }
  if (limit && qt !== 'entities') url += '&limit=' + encodeURIComponent(limit);
  if (offset && Number(offset) > 0) url += '&offset=' + encodeURIComponent(offset);
  if (orderBy) url += '&order_by=' + encodeURIComponent(orderBy);
  if (fields) url += '&fields=' + encodeURIComponent(fields);
  if (room) url += '&room=' + encodeURIComponent(room);

  document.getElementById('apiUrlOutput').value = url;
}

// 数据可用性查询：按「数据粒度」决定年 / 月过滤行是否出现，并刷新 URL
//   year  → 两个都不需要
//   month → 需要年（可选，用于收窄）
//   day   → 需要年与月（可选）
function onDataPeriodLevelChange() {
  const qt = (document.getElementById('apiQueryType') || {}).value || '';
  if (qt !== 'device_data_periods' && qt !== 'env_data_periods') return;
  const lvEl = document.getElementById('apiLevel');
  const lv = (lvEl && lvEl.value) || 'year';
  const yRow = document.getElementById('apiYearRow');
  const mEl = document.getElementById('apiMonth');
  const mRow = document.getElementById('apiMonthRow');
  if (yRow) yRow.style.display = (lv === 'month' || lv === 'day') ? 'block' : 'none';
  if (mRow) mRow.style.display = (lv === 'day') ? 'block' : 'none';
  // 只在 day 粒度才用得上「月」，其余情况自动收起输入提示
  if (mEl) mEl.placeholder = (lv === 'day') ? '2026-10' : '';
  generateApiUrl();
}

function toggleApiMetrics() {
  const cbs = document.querySelectorAll('#apiMetricsCbs input[type="checkbox"]');
  const allChecked = cbs.length > 0 && Array.from(cbs).every(c => c.checked);
  cbs.forEach(c => c.checked = !allChecked);
  generateApiUrl();
}

function toggleApiRoomDataCat() {
  const cbs = document.querySelectorAll('#apiRoomDataCatCbs input[type="checkbox"]');
  const allChecked = cbs.length > 0 && Array.from(cbs).every(c => c.checked);
  cbs.forEach(c => c.checked = !allChecked);
  generateApiUrl();
}

function copyApiUrl() {
  const inp = document.getElementById('apiUrlOutput');
  inp.select();
  document.execCommand('copy');
  showToast('URL 已复制到剪贴板', true);
}

function openApiUrl() {
  const url = document.getElementById('apiUrlOutput').value;
  if (url) window.open(url, '_blank');
}

// load on first visit
