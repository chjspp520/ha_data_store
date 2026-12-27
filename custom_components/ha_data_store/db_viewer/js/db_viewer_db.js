// ============================================================
// db_viewer_db.js：由 db_viewer.js 拆分出的独立功能脚本（按顺序加载，共享全局作用域）
// ============================================================
// ==============================
//  数据库浏览 (原有功能)
// ==============================
let currentPage = 1;
let totalPages = 1;
let allTables = [];
let currentSortCol = '';     // 当前排序列
let currentSortDir = '';     // 排序方向: ASC / DESC
let currentFilters = [];     // 当前筛选条件 [{col, op, val}]
let currentTableData = null; // 当前表数据快照（用于字段显隐的本地重渲染）
let currentAllCols = [];     // 当前表全部字段（不含 _rowid）
const HIDDEN_COLS_KEY = 'hds_dbviewer_hidden_cols_v1';  // 各表隐藏字段，按表名记录
const DB_API = '/api/ha_data_store/db_viewer/data';

const FILTER_OPS = [
  {v:'eq',  t:'等于'},
  {v:'neq', t:'不等于'},
  {v:'contains', t:'包含'},
  {v:'gt',  t:'大于'},
  {v:'lt',  t:'小于'},
  {v:'gte', t:'大于等于'},
  {v:'lte', t:'小于等于'},
  {v:'null',t:'为空'},
  {v:'notnull',t:'不为空'},
];

function isUserTable(name) {
  // 黑名单：内部/配置/系统表不视为用户数据表，其余（含自建表）均为用户表
  if (!name) return false;
  const low = name.toLowerCase();
  if (low.startsWith('sqlite_') || low.startsWith('_sqlite_')) return false;
  if (low.endsWith('_configs') || low.endsWith('_type_defs')) return false;
  const internal = {
    'api_keys': 1, 'api_settings': 1, 'custom_routes': 1,
    'health_records': 0, 'attr_poll_state': 0,
  };
  return !internal[name];
}

function populateTableSelect() {
  const sel = document.getElementById('tableSelect');
  const currentVal = sel.value;
  const tables = allTables.filter(t => isUserTable(t));
  sel.innerHTML = '<option value="">-- 选择数据表 --</option>';
  tables.forEach(t => {
    const opt = document.createElement('option');
    opt.value = t; opt.textContent = t;
    sel.appendChild(opt);
  });
  if (currentVal) {
    for (let i = 0; i < sel.options.length; i++) {
      if (sel.options[i].value === currentVal) { sel.selectedIndex = i; break; }
    }
  }
}

async function deleteSelectedTable() {
  const table = document.getElementById('tableSelect').value;
  if (!table) { showToast('请先选择要删除的表', false); return; }
  const pw = await askPassword('删除数据表', '此操作不可撤销，请输入管理员密码确认。\n表：' + table, '确认删除');
  if (!pw) return;
  if (!await HdsDialog.confirm('再次确认：确定删除表「' + table + '」？')) return;
  try {
    const resp = await fetch('/api/ha_data_store/db_maintain?table=' + encodeURIComponent(table), {
      method: 'DELETE', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({table: table, admin_password: pw})
    });
    const json = await resp.json();
    if (json.success) {
      showToast(json.message, true);
      closeDangerMenu();
      initDbViewer();
    } else {
      showToast('删除失败: ' + json.error, false);
    }
  } catch(e) { showToast('请求失败', false); }
}

// 清空当前表的全部数据，并让自增 ID 从 1 重新开始（需管理员密码）
async function clearSelectedTable() {
  const table = document.getElementById('tableSelect').value;
  if (!table) { showToast('请先选择要清空的表', false); return; }
  const pw = await askPassword('清空数据表', '将删除表「' + table + '」的全部数据，并让自增 ID 从 1 重新开始。\n此操作不可撤销。', '确认清空');
  if (!pw) return;
  if (!await HdsDialog.confirm('再次确认：确定清空表「' + table + '」的全部数据？')) return;
  try {
    const resp = await fetch('/api/ha_data_store/clear_table', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ table: table, admin_password: pw }),
    });
    const json = await resp.json();
    if (json.success) {
      showToast(json.message + '（如需回收磁盘空间，可点「🗜 压缩」）', true);
      closeDangerMenu();
      loadTable(1);
      initDbViewer();
    } else {
      showToast('清空失败: ' + json.error, false);
    }
  } catch (e) { showToast('请求失败', false); }
}

async function showUnclosedToday() {
  // 自动选择 device_history 表
  const sel = document.getElementById('tableSelect');
  if (!sel) return;
  // 查找 device_history 选项
  let found = false;
  for (const opt of sel.options) {
    if (opt.value === 'device_history') { sel.value = 'device_history'; found = true; break; }
  }
  if (!found) { showToast('未找到 device_history 表', false); return; }

  // 构造当日日期
  const now = new Date();
  const today = now.getFullYear() + '-' + String(now.getMonth()+1).padStart(2,'0') + '-' + String(now.getDate()).padStart(2,'0');

  // 设置筛选：on_time 包含当日 + off_time 为空
  currentFilters = [
    {col: 'on_time', op: 'gte', val: today + ' 00:00:00'},
    {col: 'on_time', op: 'lte', val: today + ' 23:59:59'},
    {col: 'off_time', op: 'eq', val: ''},
  ];
  currentSortCol = 'id';
  currentSortDir = 'DESC';
  updateFilterStatus();
  loadTable(1);
}

async function vacuumDatabase() {
  const btn = document.getElementById('btnVacuum');
  btn.disabled = true;
  btn.textContent = '压缩中...';
  try {
    const resp = await fetch('/api/ha_data_store/db_maintain', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const json = await resp.json();
    btn.disabled = false;
    btn.textContent = '🗜 压缩';
    if (json.success) {
      const d = json.data;
      showToast('压缩完成: ' + d.size_before + ' → ' + d.size_after + ' (节省 ' + d.saved + ', ' + d.ratio + ')', true);
    } else {
      showToast('压缩失败: ' + json.error, false);
    }
  } catch(e) { btn.disabled = false; btn.textContent = '🗜 压缩'; showToast('请求失败', false); }
}

// ==============================
//  字段管理（增加/删除字段）
// ==============================
const ALTER_API = '/api/ha_data_store/alter_table';
const COLUMNS_API = '/api/ha_data_store/table_columns';

function openAlterTablePanel() {
  const table = document.getElementById('tableSelect').value;
  if (!table) { showToast('请先选择要操作的数据表', false); return; }
  document.getElementById('alterTableName').textContent = table;
  document.getElementById('alterAddCol').value = '';
  document.getElementById('alterAddDefault').value = '';
  document.getElementById('alterAddType').value = 'TEXT';
  document.getElementById('alterAddStatus').textContent = '';
  document.getElementById('alterTableModalOverlay').style.display = 'block';
  document.getElementById('alterTableModal').style.display = 'block';
  refreshAlterColumns();
}

function closeAlterTableModal() {
  document.getElementById('alterTableModalOverlay').style.display = 'none';
  document.getElementById('alterTableModal').style.display = 'none';
}

async function refreshAlterColumns() {
  const table = document.getElementById('alterTableName').textContent;
  const box = document.getElementById('alterColumns');
  box.innerHTML = '<div class="loading">加载中...</div>';
  if (!table) { box.innerHTML = '<div class="empty">无表</div>'; return; }
  try {
    const resp = await fetch(COLUMNS_API + '?table=' + encodeURIComponent(table));
    const json = await resp.json();
    if (!json.success) { box.innerHTML = '<div class="empty">' + escHtml(json.error||'加载失败') + '</div>'; return; }
    const cols = json.data || [];
    if (!cols.length) { box.innerHTML = '<div class="empty">无字段</div>'; return; }
    let html = '<table style="width:100%;border-collapse:collapse"><thead><tr>'
      + '<th style="padding:6px 8px;text-align:left;border-bottom:1px solid var(--border);color:var(--text2);font-size:12px">字段名</th>'
      + '<th style="padding:6px 8px;text-align:left;border-bottom:1px solid var(--border);color:var(--text2);font-size:12px">类型</th>'
      + '<th style="padding:6px 8px;text-align:left;border-bottom:1px solid var(--border);color:var(--text2);font-size:12px">操作</th>'
      + '</tr></thead><tbody>';
    for (const c of cols) {
      const name = (c.name || '').toString();
      const type = (c.type || '').toString() || '-';
      html += '<tr><td style="padding:6px 8px;border-bottom:1px solid var(--border);font-family:monospace;font-size:12px">' + escHtml(name) + '</td>'
        + '<td style="padding:6px 8px;border-bottom:1px solid var(--border);font-size:12px;color:var(--text2)">' + escHtml(type) + '</td>'
        + '<td style="padding:6px 8px;border-bottom:1px solid var(--border)">'
        + '<button data-col="' + escAttr(name) + '" onclick="dropDbColumn(this.dataset.col)" style="padding:3px 10px;font-size:12px;background:#c0392b;border-color:#c0392b;color:#fff;border-radius:5px;cursor:pointer" title="删除此字段（需SQLite 3.35+）">🗑 删除</button>'
        + '</td></tr>';
    }
    html += '</tbody></table>';
    box.innerHTML = html;
  } catch(e) { box.innerHTML = '<div class="empty">请求失败</div>'; }
}

async function addDbColumn() {
  const table = document.getElementById('alterTableName').textContent;
  const col = document.getElementById('alterAddCol').value.trim();
  const type = document.getElementById('alterAddType').value;
  const def = document.getElementById('alterAddDefault').value.trim();
  if (!table || !col) { showToast('请填写字段名', false); return; }
  try {
    const body = { table: table, action: 'add', column: col, type: type };
    if (def !== '') body.default = def;
    const resp = await fetch(ALTER_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const json = await resp.json();
    if (json.success) {
      showToast(json.message, true);
      document.getElementById('alterAddCol').value = '';
      document.getElementById('alterAddDefault').value = '';
      refreshAlterColumns();
    } else {
      showToast('添加失败: ' + (json.error || '未知错误'), false);
    }
  } catch(e) { showToast('请求失败', false); }
}

async function dropDbColumn(col) {
  const table = document.getElementById('alterTableName').textContent;
  if (!table || !col) return;
  if (!await HdsDialog.confirm('确定删除字段 "' + table + '.' + col + '" 吗？此操作不可撤销！')) return;
  try {
    const resp = await fetch(ALTER_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ table: table, action: 'drop', column: col }),
    });
    const json = await resp.json();
    if (json.success) {
      showToast(json.message, true);
      refreshAlterColumns();
    } else {
      showToast('删除失败: ' + (json.error || '未知错误'), false);
    }
  } catch(e) { showToast('请求失败', false); }
}

// ==============================
//  SQL 执行
// ==============================
const SQL_API = '/api/ha_data_store/db_viewer/sql';
let sqlCurPage = 1, sqlTotalPages = 1, sqlLastResult = null;

function closeSQLModal() {
  document.getElementById('sqlModal').style.display = 'none';
  document.getElementById('sqlModalOverlay').style.display = 'none';
}

function showSQLModal() {
  document.getElementById('sqlModal').style.display = 'block';
  document.getElementById('sqlModalOverlay').style.display = 'block';
  document.getElementById('sqlInput').focus();
  // 重置分页状态
  sqlCurPage = 1; sqlTotalPages = 1; sqlLastResult = null;
  document.getElementById('sqlPagination').style.display = 'none';
}

function escHtmlSql(v) {
  if (v === null || v === undefined) return '<span style="color:#999">NULL</span>';
  const s = String(v);
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

// 秒级 epoch → 「字面墙钟」字符串（按 UTC 字段取，不做时区换算）
function fmtWallClock(ts) {
  const d = new Date(Number(ts) * 1000);
  const p = x => String(x).padStart(2, '0');
  return d.getUTCFullYear() + '-' + p(d.getUTCMonth() + 1) + '-' + p(d.getUTCDate())
    + ' ' + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes()) + ':' + p(d.getUTCSeconds());
}

// 秒级 epoch 列（*_ts）→ 可读时间。
// 个人健康表（ph_samples / ph_workouts）的 epoch 是「字面墙钟当 UTC」，按 UTC 显示；
// 其他表（footprint / device_history 等）是真实时刻，按浏览器本地时区；旧库若还有
// tz_offset 列，则按行内偏移还原（兼容迁移前的数据）。
function fmtEpochTs(col, v, row) {
  if (!/(^|_)ts$/.test(String(col))) return null;
  const n = Number(v);
  if (!isFinite(n) || n < 946684800 || n > 4102444800) return null;
  const p = x => String(x).padStart(2, '0');
  if (row && (row.metric_key !== undefined || row.activity_type !== undefined)) {
    return fmtWallClock(n);                    // 个人健康：字面墙钟
  }
  if (row && Object.prototype.hasOwnProperty.call(row, 'tz_offset')) {
    return fmtWallClock(n + (Number(row.tz_offset) || 0) * 60);
  }
  const d = new Date(n * 1000);
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
    + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}

function sqlRenderTable(result) {
  const cols = result.columns || [];
  const rows = result.rows || [];
  let html = '<div class="table-wrap"><table><thead><tr>';
  cols.forEach(c => { html += '<th>' + escHtmlSql(c) + '</th>'; });
  html += '</tr></thead><tbody>';
  if (rows.length === 0) {
    html += '<tr><td colspan="' + cols.length + '" style="text-align:center;color:var(--text2)">(空结果)</td></tr>';
  } else {
    rows.forEach(r => {
      html += '<tr>';
      cols.forEach(c => {
        const t = fmtEpochTs(c, r[c], r);
        html += '<td>' + escHtmlSql(t === null ? r[c] : t) + '</td>';
      });
      html += '</tr>';
    });
  }
  html += '</tbody></table></div>';

  if (result.affected !== undefined) {
    html += '<div style="margin-top:8px;color:var(--text2);font-size:12px">受影响行数: ' + result.affected + '</div>';
  } else {
    html += '<div style="margin-top:8px;color:var(--text2);font-size:12px">共 ' + result.total + ' 条记录，当前第 ' + result.page + '/' + result.total_pages + ' 页</div>';
  }
  return html;
}

async function execSQL() {
  const sql = document.getElementById('sqlInput').value.trim();
  if (!sql) { showToast('请输入 SQL 语句', false); return; }
  const statusEl = document.getElementById('sqlStatus');
  const resultEl = document.getElementById('sqlResult');
  statusEl.textContent = '执行中...';
  resultEl.innerHTML = '';

  try {
    const resp = await fetch(SQL_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sql, page: 1, page_size: 100 })
    });
    const json = await resp.json();
    if (!json.success) {
      statusEl.textContent = '❌ ' + (json.error || '执行失败');
      return;
    }
    statusEl.textContent = '✅ 执行成功';
    sqlLastResult = json;
    sqlCurPage = json.page || 1;
    sqlTotalPages = json.total_pages || 1;

    resultEl.innerHTML = sqlRenderTable(json);

    // 分页控件
    const pag = document.getElementById('sqlPagination');
    if (json.total_pages > 1) {
      pag.style.display = 'flex';
      document.getElementById('sqlPageInfo').textContent = '第 ' + sqlCurPage + ' / ' + sqlTotalPages + ' 页 (共 ' + json.total + ' 条)';
    } else {
      pag.style.display = 'none';
    }
  } catch(e) {
    statusEl.textContent = '❌ 请求异常: ' + e;
  }
}

async function sqlLoadPage(page) {
  if (page < 1 || page > sqlTotalPages || !sqlLastResult) return;
  const sql = document.getElementById('sqlInput').value.trim();
  if (!sql) return;
  const statusEl = document.getElementById('sqlStatus');
  const resultEl = document.getElementById('sqlResult');
  statusEl.textContent = '加载中...';

  try {
    const resp = await fetch(SQL_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sql, page, page_size: 100 })
    });
    const json = await resp.json();
    if (!json.success) {
      statusEl.textContent = '❌ ' + (json.error || '加载失败');
      return;
    }
    statusEl.textContent = '✅ 第 ' + page + ' 页';
    sqlLastResult = json;
    sqlCurPage = json.page || page;
    sqlTotalPages = json.total_pages || 1;
    resultEl.innerHTML = sqlRenderTable(json);
    document.getElementById('sqlPageInfo').textContent = '第 ' + sqlCurPage + ' / ' + sqlTotalPages + ' 页 (共 ' + json.total + ' 条)';
  } catch(e) {
    statusEl.textContent = '❌ 请求异常: ' + e;
  }
}

// ==============================
//  📥 数据导入 / 导出 CSV
// ==============================
const IMPORT_PARSE_API = '/api/ha_data_store/import/parse';
const IMPORT_API = '/api/ha_data_store/import';
const IMPORT_TEMPLATE_API = '/api/ha_data_store/import/template';
const EXPORT_CSV_API = '/api/ha_data_store/export/csv';
// 单次提交的文本片大小（字符数）。大文本按行切片后分多次提交，避免超过 HA 的
// 请求体上限（约 16 MB）；每片都会拼上表头，后端可独立解析，无需会话状态。
const IMP_CHUNK_CHARS = 2 * 1024 * 1024;

let impParsed = null;          // {columns, preview, total_rows, chunks, format, has_header}
let impTargetCols = [];        // [{name, type}]

// 把 CSV 文本按行切成若干片；「首行是表头」时每片自带表头，引号内的跨行字段不会被切断
function impSplitCsvText(text, hasHeader) {
  if (text.length <= IMP_CHUNK_CHARS) return [text];
  const lines = text.split('\n');
  if (lines.length < 2) return [text];

  const header = (hasHeader && lines.length) ? lines[0] : '';
  const startIndex = header ? 1 : 0;
  const headerChars = header ? header.length + 1 : 0;
  const chunks = [];
  let buffer = [];
  let chars = headerChars;
  let inQuote = false;

  const flush = function () {
    if (!buffer.length) return;
    chunks.push(header ? header + '\n' + buffer.join('\n') + '\n' : buffer.join('\n') + '\n');
    buffer = [];
    chars = headerChars;
  };

  for (let i = startIndex; i < lines.length; i++) {
    const line = lines[i];
    buffer.push(line);
    chars += line.length + 1;
    let odd = false;
    for (let k = 0; k < line.length; k++) {
      if (line.charCodeAt(k) === 34) odd = !odd;   // 34 = "
    }
    if (odd) inQuote = !inQuote;
    if (!inQuote && chars >= IMP_CHUNK_CHARS) flush();
  }
  flush();
  return chunks.length ? chunks : [text];
}

// 通用取值判定：命中候选字段名 → 源列；否则 → 固定值（'=' 前缀可强制固定值）
function resolveMapValue(raw, fields) {
  const text = (raw || '').trim();
  if (!text) return { src: '', kind: 'empty' };
  if (text.startsWith('=')) return { src: text, kind: 'fixed' };
  const list = fields || [];
  if (list.indexOf(text) >= 0) return { src: text, kind: 'field' };
  return { src: '=' + text, kind: 'fixed' };
}

function openImportPanel() {
  document.getElementById('importPanel').style.display = 'block';
  // 直接展开全部步骤，便于一眼看到「字段映射」在哪；映射内容在解析数据后自动填充
  ['impStepTable', 'impStepMap', 'impStepMode', 'impStepRun'].forEach(function (id) {
    document.getElementById(id).style.display = 'block';
  });
  impFillTableSelect();
  impRenderMapping();
  document.getElementById('importPanel').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function closeImportPanel() {
  document.getElementById('importPanel').style.display = 'none';
}

function impFillTableSelect() {
  const sel = document.getElementById('impTargetTable');
  if (!sel) return;
  const keep = sel.value;
  let html = '<option value="">-- 选择数据表 --</option>';
  // 导入目标可以是任意业务表，这里只排除 SQLite 系统表
  (typeof allTables !== 'undefined' && allTables ? allTables : []).forEach(function (t) {
    if (/^sqlite_/i.test(t)) return;
    html += '<option value="' + escAttr(t) + '">' + escHtml(t) + '</option>';
  });
  sel.innerHTML = html;
  const dbSel = document.getElementById('tableSelect');
  const prefer = keep || (dbSel ? dbSel.value : '');
  if (prefer) sel.value = prefer;
  impOnTableChange();
}

function impLoadFile(input) {
  const file = input.files && input.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = function (e) {
    const buf = e.target.result;
    let text = '';
    try {
      text = new TextDecoder('utf-8').decode(buf);
      // Excel 导出的 CSV 常是 GBK：出现替换字符时改用 GBK 解码
      const bad = (text.match(/\uFFFD/g) || []).length;
      if (bad > 0) {
        try {
          const alt = new TextDecoder('gbk').decode(buf);
          if ((alt.match(/\uFFFD/g) || []).length < bad) text = alt;
        } catch (err) { /* 浏览器不支持 gbk 时保持 utf-8 */ }
      }
    } catch (err) {
      showToast('文件读取失败', false);
      return;
    }
    document.getElementById('impText').value = text;
    document.getElementById('impFileInfo').textContent =
      file.name + '（' + (file.size / 1024).toFixed(1) + ' KB）';
    const isJson = /\.json$/i.test(file.name);
    document.getElementById('impJsonMode').checked = isJson;
    document.getElementById('impHasHeader').checked = !isJson;
    impReparse();
  };
  reader.readAsArrayBuffer(file);
  input.value = '';
}

async function impReparse() {
  const text = document.getElementById('impText').value;
  if (!text.trim()) { showToast('请先选择文件或粘贴数据内容', false); return; }
  const hasHeader = document.getElementById('impHasHeader').checked;
  const jsonMode = document.getElementById('impJsonMode').checked;
  const format = jsonMode ? 'json' : 'auto';
  const info = document.getElementById('impParseInfo');

  // JSON 无法按行切片（需整体解析）；CSV 切片后每片自带表头
  const chunks = jsonMode ? [text] : impSplitCsvText(text, hasHeader);

  let columns = null;
  let total = 0;
  let preview = [];
  for (let i = 0; i < chunks.length; i++) {
    info.textContent = '解析中 ' + (i + 1) + ' / ' + chunks.length + ' …';
    let json = null;
    try {
      const resp = await fetch(IMPORT_PARSE_API, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: chunks[i], format: format, has_header: hasHeader }),
      });
      json = await resp.json();
    } catch (err) {
      info.textContent = '';
      showToast('解析请求失败', false);
      return;
    }
    if (!json.success) {
      info.textContent = '';
      showToast('解析失败：' + (json.error || '未知错误'), false);
      return;
    }
    if (!columns) columns = json.columns;
    total += json.total_rows || 0;
    if (preview.length < 20) {
      preview = preview.concat(json.preview || []).slice(0, 20);
    }
  }

  impParsed = {
    columns: columns,
    preview: preview,
    total_rows: total,
    chunks: chunks,
    format: format,
    has_header: hasHeader,
  };
  info.textContent = '识别 ' + columns.length + ' 列 / ' + total + ' 行'
    + (chunks.length > 1 ? '（分 ' + chunks.length + ' 次提交）' : '');
  impRenderPreview();
  ['impStepTable', 'impStepMap', 'impStepMode', 'impStepRun'].forEach(function (id) {
    document.getElementById(id).style.display = 'block';
  });
  impFillTableSelect();
}

function impRenderPreview() {
  const wrap = document.getElementById('impPreviewWrap');
  const box = document.getElementById('impPreviewTable');
  if (!impParsed) { wrap.style.display = 'none'; return; }
  document.getElementById('impTotalRows').textContent = impParsed.total_rows;
  let html = '<table class="field-mapping-table"><thead><tr><th style="width:36px">#</th>';
  impParsed.columns.forEach(function (c) { html += '<th>' + escHtml(c) + '</th>'; });
  html += '</tr></thead><tbody>';
  (impParsed.preview || []).forEach(function (row, i) {
    html += '<tr><td style="color:var(--text2)">' + (i + 1) + '</td>';
    impParsed.columns.forEach(function (_, ci) {
      const v = row[ci];
      html += '<td>' + escHtml(v == null ? '' : String(v)) + '</td>';
    });
    html += '</tr>';
  });
  html += '</tbody></table>';
  box.innerHTML = html;
  wrap.style.display = 'block';
}

function impOnTableChange() {
  const table = document.getElementById('impTargetTable').value;
  const info = document.getElementById('impTableInfo');
  impTargetCols = [];
  if (!table) {
    info.textContent = '';
    impRenderMapping();
    return;
  }
  info.textContent = '读取列结构…';
  fetch('/api/ha_data_store/table_columns?table=' + encodeURIComponent(table))
    .then(function (r) { return r.json(); })
    .then(function (json) {
      if (!json.success) {
        info.textContent = '';
        showToast('读取列结构失败：' + (json.error || ''), false);
        return;
      }
      impTargetCols = (json.data || []).filter(function (c) { return c.name !== '_rowid'; });
      info.textContent = impTargetCols.length
        ? impTargetCols.length + ' 个目标列'
        : '表不存在或没有列（勾选「自动建表」后按数据源列名创建）';
      impRenderMapping();
    })
    .catch(function () { info.textContent = ''; });
}

function impRenderMapping() {
  const tbody = document.getElementById('impMappingBody');
  if (!tbody) return;
  const srcCols = (impParsed && impParsed.columns) ? impParsed.columns : [];
  const dl = document.getElementById('impSrcList');
  if (dl) {
    dl.innerHTML = srcCols.map(function (c) {
      return '<option value="' + escAttr(c) + '"></option>';
    }).join('');
  }

  let targets = impTargetCols.map(function (c) { return { name: c.name, type: c.type }; });
  if (!targets.length && srcCols.length) {
    // 目标表还没有列：以数据源列名作为目标列
    targets = srcCols.map(function (c) { return { name: c, type: '自动推断' }; });
  }

  const inputStyle = 'width:100%;background:var(--card);color:var(--text);'
    + 'border:1px solid var(--border);border-radius:4px;padding:4px 6px;font-size:12px;box-sizing:border-box';
  let html = '';
  targets.forEach(function (t) {
    const picked = srcCols.indexOf(t.name) >= 0 ? t.name : '';
    html += '<tr>';
    html += '<td>' + escHtml(t.name)
      + (t.type ? ' <span style="color:var(--text2);font-size:11px">' + escHtml(t.type) + '</span>' : '')
      + '</td>';
    html += '<td><input type="text" list="impSrcList" data-imp-col="' + escAttr(t.name) + '" '
      + 'value="' + escAttr(picked) + '" placeholder="源列名，或直接填固定值" '
      + 'oninput="impSrcInputChanged(this)" style="' + inputStyle + '"></td>';
    html += '<td style="color:var(--text2);font-size:11px">' + escHtml(t.type || '') + '</td>';
    html += '</tr>';
  });
  tbody.innerHTML = html
    || '<tr><td colspan="3" style="color:var(--text2)">请先解析数据源并选择目标表</td></tr>';
  tbody.querySelectorAll('input[data-imp-col]').forEach(function (inp) { impSrcInputChanged(inp); });
  impRenderKeyList();
}

function impSrcInputChanged(inp) {
  const info = resolveMapValue(inp.value, (impParsed && impParsed.columns) || []);
  if (info.kind === 'field') {
    inp.style.borderColor = 'var(--green)';
    inp.title = '数据源列：' + inp.value.trim();
  } else if (info.kind === 'fixed') {
    inp.style.borderColor = 'var(--orange)';
    inp.title = '固定值：' + info.src.slice(1);
  } else {
    inp.style.borderColor = 'var(--border)';
    inp.title = '';
  }
}

function impCurrentMode() {
  const el = document.querySelector('input[name="impMode"]:checked');
  return el ? el.value : 'append';
}

function impOnModeChange() {
  const wrap = document.getElementById('impKeyWrap');
  if (wrap) wrap.style.display = (impCurrentMode() === 'upsert') ? 'block' : 'none';
  impRenderKeyList();
}

function impRenderKeyList() {
  const box = document.getElementById('impKeyList');
  if (!box) return;
  if (impCurrentMode() !== 'upsert') { box.innerHTML = ''; return; }
  const checked = {};
  box.querySelectorAll('input[data-imp-key]:checked').forEach(function (cb) {
    checked[cb.getAttribute('data-imp-key')] = true;
  });
  const cols = impCollectMapping().targets;
  let html = '';
  cols.forEach(function (c) {
    html += '<label><input type="checkbox" data-imp-key="' + escAttr(c) + '"'
      + (checked[c] ? ' checked' : '') + '> ' + escHtml(c) + '</label>';
  });
  box.innerHTML = html || '<span style="color:var(--text2)">请先完成字段映射</span>';
}

function impCollectMapping() {
  const tbody = document.getElementById('impMappingBody');
  const mapping = {};
  const used = {};
  const targets = [];
  let duplicate = '';
  if (!tbody) return { mapping: mapping, duplicate: duplicate, targets: targets };
  const srcCols = (impParsed && impParsed.columns) ? impParsed.columns : [];
  tbody.querySelectorAll('input[data-imp-col]').forEach(function (inp) {
    const col = inp.getAttribute('data-imp-col');
    const info = resolveMapValue(inp.value, srcCols);
    if (!info.src) return;
    if (used[info.src]) {
      if (!duplicate) duplicate = info.src.charAt(0) === '=' ? info.src.slice(1) : info.src;
      return;
    }
    used[info.src] = true;
    mapping[info.src] = col;
    targets.push(col);
  });
  return { mapping: mapping, duplicate: duplicate, targets: targets };
}

async function impRun(dryRun) {
  if (!impParsed) { showToast('请先解析数据源', false); return; }
  const table = document.getElementById('impTargetTable').value;
  if (!table) { showToast('请选择目标表', false); return; }
  const mode = impCurrentMode();
  const collected = impCollectMapping();
  if (collected.duplicate) {
    showToast('取值「' + collected.duplicate + '」被多个目标列共用，请为每列填写不同的源列或固定值', false);
    return;
  }
  if (!collected.targets.length) { showToast('请至少映射一个字段', false); return; }

  const keyColumns = [];
  if (mode === 'upsert') {
    document.querySelectorAll('#impKeyList input[data-imp-key]:checked').forEach(function (cb) {
      keyColumns.push(cb.getAttribute('data-imp-key'));
    });
    if (!keyColumns.length) { showToast('Upsert 模式请勾选唯一键列', false); return; }
  }

  const base = {
    table: table,
    mode: mode,
    mapping: collected.mapping,
    key_columns: keyColumns,
    options: {
      normalize_time: document.getElementById('impNormalizeTime').checked,
      parse_number: document.getElementById('impParseNumber').checked,
    },
    format: impParsed.format,
    has_header: impParsed.has_header,
    dry_run: !!dryRun,
    create_table: document.getElementById('impCreateTable').checked,
    add_columns: document.getElementById('impAddColumns').checked,
  };

  if (!dryRun) {
    const msg = '确定把 ' + impParsed.total_rows + ' 行数据导入表「' + table + '」？\n'
      + '写入模式：' + (mode === 'upsert' ? 'Upsert（唯一键：' + keyColumns.join(' + ') + '）' : '追加')
      + '\n自动建表：' + (base.create_table ? '是' : '否')
      + '\n自动补列：' + (base.add_columns ? '是' : '否');
    if (!await HdsDialog.confirm(msg)) return;
  }
  await impSend(base, impParsed.chunks, dryRun);
}

async function impSend(base, chunks, dryRun) {
  const progress = document.getElementById('impProgress');
  const resultBox = document.getElementById('impResult');
  const total = (impParsed && impParsed.total_rows) || 0;
  const startedAt = Date.now();
  const summary = {
    inserted: 0, updated: 0, failed: 0, errors: [],
    created_table: false, created_columns: [], added_columns: [],
  };
  resultBox.innerHTML = '';
  let rowOffset = 0;   // 已处理行数偏移，用于把分片的行号还原成整体行号

  for (let i = 0; i < chunks.length; i++) {
    progress.textContent = (dryRun ? '试运行中 ' : '导入中 ')
      + (i + 1) + ' / ' + chunks.length + ' 次提交（共约 ' + total + ' 行）…';
    let json = null;
    try {
      const resp = await fetch(IMPORT_API, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(Object.assign({}, base, { text: chunks[i] })),
      });
      json = await resp.json();
    } catch (err) {
      progress.textContent = '';
      showToast('请求失败（第 ' + (i + 1) + ' 次提交）', false);
      return;
    }
    if (!json.success) {
      progress.textContent = '';
      showToast('导入失败：' + (json.error || '未知错误'), false);
      impRenderResult(dryRun, summary, total, Date.now() - startedAt);
      return;
    }
    summary.inserted += json.inserted || 0;
    summary.updated += json.updated || 0;
    summary.failed += json.failed || 0;
    (json.errors || []).forEach(function (e) {
      if (summary.errors.length < 50) {
        summary.errors.push({ row: rowOffset + (e.row || 0), reason: e.reason });
      }
    });
    rowOffset += json.total_rows || 0;
    if (json.created_table) {
      summary.created_table = true;
      summary.created_columns = json.created_columns || [];
      base.create_table = false;   // 表已建好，后续分片无需再建
    }
    if (json.added_columns && json.added_columns.length) {
      summary.added_columns = json.added_columns;
      base.add_columns = false;
    }
  }

  progress.textContent = '';
  impRenderResult(dryRun, summary, rowOffset || total, Date.now() - startedAt);
  if (!dryRun) {
    if (typeof initDbViewer === 'function') initDbViewer();
    if (typeof loadTable === 'function') loadTable(typeof currentPage === 'number' ? currentPage : 1);
  }
}

function impRenderResult(dryRun, s, total, elapsedMs) {
  const box = document.getElementById('impResult');
  let html = '<div style="padding:8px 10px;background:#0d1117;border-radius:6px">';
  html += '<b>' + (dryRun ? '🧪 试运行结果（未写入数据库）' : '✅ 导入完成') + '</b><br>';
  html += '数据行：' + total;
  html += '　新增：<span style="color:var(--green)">' + s.inserted + '</span>';
  html += '　更新：<span style="color:var(--accent)">' + s.updated + '</span>';
  if (s.failed) html += '　失败：<span style="color:#e74c3c">' + s.failed + '</span>';
  if (elapsedMs) html += '　耗时：' + (elapsedMs / 1000).toFixed(1) + 's';
  html += '</div>';
  if (s.created_table) {
    html += '<div style="margin-top:6px;color:var(--orange)">' + (dryRun ? '将创建表，列：' : '已创建表，列：')
      + s.created_columns.map(function (c) { return escHtml(c.column + '(' + c.type + ')'); }).join('、')
      + '</div>';
  }
  if (s.added_columns && s.added_columns.length) {
    html += '<div style="margin-top:4px;color:var(--orange)">' + (dryRun ? '将新增列：' : '已新增列：')
      + s.added_columns.map(function (c) { return escHtml(c.column + '(' + c.type + ')'); }).join('、')
      + '</div>';
  }
  if (s.errors && s.errors.length) {
    html += '<div style="margin-top:6px;color:#e74c3c">错误明细（最多 50 条，行号为数据源中的行序）：</div>';
    html += '<div class="table-wrap" style="max-height:180px;overflow:auto">'
      + '<table class="field-mapping-table"><thead><tr><th style="width:80px">行号</th><th>原因</th></tr></thead><tbody>';
    s.errors.forEach(function (e) {
      html += '<tr><td>' + escHtml(String(e.row)) + '</td><td>' + escHtml(e.reason || '') + '</td></tr>';
    });
    html += '</tbody></table></div>';
  }
  box.innerHTML = html;
}

async function impDownloadUrl(url, filename) {
  try {
    const resp = await fetch(url);
    if (!resp.ok) {
      let msg = 'HTTP ' + resp.status;
      try { const j = await resp.json(); msg = j.error || msg; } catch (e) { /* 非 JSON 响应 */ }
      showToast('下载失败：' + msg, false);
      return false;
    }
    // 先取回 Blob 再以 blob: URL 触发保存，避免浏览器对 HTTP 源直接下载的安全拦截
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = objUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(objUrl); }, 10000);
    return true;
  } catch (e) {
    showToast('下载失败：' + e, false);
    return false;
  }
}

function impDownloadTemplate() {
  const table = document.getElementById('impTargetTable').value;
  if (!table) { showToast('请先选择目标表', false); return; }
  impDownloadUrl(withPageKey(IMPORT_TEMPLATE_API + '?table=' + encodeURIComponent(table)), 'template_' + table + '.csv');
}

async function exportCurrentCsv(scope) {
  const sel = document.getElementById('tableSelect');
  const table = sel ? sel.value : '';
  if (!table) { showToast('请先在数据浏览中选中要导出的表', false); return; }
  const sc = scope || 'all';
  let url = EXPORT_CSV_API + '?table=' + encodeURIComponent(table) + '&scope=' + sc;
  if (sc === 'page') {
    url += '&page=' + (currentPage || 1) + '&page_size=100';
    if (currentSortCol) url += '&order_by=' + encodeURIComponent(currentSortCol)
      + '&order_dir=' + encodeURIComponent(currentSortDir || 'ASC');
    if (currentFilters && currentFilters.length) {
      url += '&filter=' + encodeURIComponent(JSON.stringify(currentFilters));
    }
  } else if (sc === 'all') {
    if (currentSortCol) url += '&order_by=' + encodeURIComponent(currentSortCol)
      + '&order_dir=' + encodeURIComponent(currentSortDir || 'ASC');
    if (currentFilters && currentFilters.length) {
      url += '&filter=' + encodeURIComponent(JSON.stringify(currentFilters));
    }
  }
  const suffix = sc === 'header' ? '_header' : (sc === 'page' ? '_p' + (currentPage || 1) : '');
  const ok = await impDownloadUrl(withPageKey(url), table + suffix + '.csv');
  if (ok) showToast(sc === 'header' ? '已导出表头' : (sc === 'page' ? '已导出当前页' : '已导出全部数据'), true);
}
function importExportMenu(btn) {
  const old = document.getElementById('importExportMenu');
  if (old) { old.remove(); return; }
  const box = document.createElement('div');
  box.id = 'importExportMenu';
  box.style.cssText = 'position:fixed;z-index:99999;min-width:210px;background:var(--card);'
    + 'border:1px solid var(--border);border-radius:8px;box-shadow:0 10px 30px rgba(0,0,0,.45);padding:6px';
  const itemHtml = function (act, label) {
    return '<button type="button" data-act="' + act + '" style="display:block;width:100%;text-align:left;'
      + 'background:none;border:none;color:var(--text);padding:8px 10px;border-radius:5px;cursor:pointer;font-size:12px">'
      + label + '</button>';
  };
  box.innerHTML = itemHtml('import', '📥 导入数据')
    + '<div style="height:1px;background:var(--border);margin:5px 4px"></div>'
    + itemHtml('header', '📋 仅导出表头')
    + itemHtml('page', '📄 导出当前页（含筛选/排序）')
    + itemHtml('all', '📦 导出全部内容（上限 20 万行）');
  const rect = btn.getBoundingClientRect();
  box.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - 230)) + 'px';
  box.style.top = (rect.bottom + 6) + 'px';
  document.body.appendChild(box);
  box.addEventListener('click', function (e) {
    const item = e.target.closest('[data-act]');
    if (!item) return;
    const act = item.getAttribute('data-act');
    box.remove();
    if (act === 'import') openImportPanel();
    else exportCurrentCsv(act);
  });
  setTimeout(function () {
    document.addEventListener('click', function handler(ev) {
      if (!box.contains(ev.target) && ev.target !== btn) { box.remove(); }
      document.removeEventListener('click', handler);
    });
  }, 0);
}

async function initDbViewer() {
  try {
    const resp = await fetch(DB_API);
    const json = await resp.json();
    if (!json.success) { HdsDialog.alert('加载失败: ' + json.error); return; }
    allTables = json.data.tables || [];
    populateTableSelect();
  } catch(e) { HdsDialog.alert('请求失败: ' + e); }
}

async function loadTable(page) {
  renderTableSelectMenu();
  // 切换/刷新表格时清空批量选择状态
  const batchBtn = document.getElementById('btnBatchDel');
  const batchInfo = document.getElementById('batchInfo');
  if (batchBtn) batchBtn.classList.add('hidden');
  if (batchInfo) batchInfo.textContent = '';
  const masterCb = document.getElementById('selectAllCb');
  if (masterCb) masterCb.checked = false;

  const table = document.getElementById('tableSelect').value;
  const content = document.getElementById('dbContent');
  if (!table) {
    content.innerHTML = '<div class="empty">请选择一个数据表</div>';
    document.getElementById('pagination').style.display = 'none';
    return;
  }
  if (page < 1) page = 1;

  // 切换到不同表时重置排序和筛选
  if (table !== currentTableName) {
    currentSortCol = '';
    currentSortDir = '';
    currentFilters = [];
    document.getElementById('filterRows').innerHTML = '';
    document.getElementById('filterStatus').textContent = '';
    closeColVisMenu();
  }

  content.innerHTML = '<div class="loading">加载中...</div>';

  try {
    // 构建查询参数（含排序+筛选）
    let url = DB_API + '?table=' + encodeURIComponent(table) + '&page=' + page;
    if (currentSortCol) { url += '&order_by=' + encodeURIComponent(currentSortCol) + '&order_dir=' + currentSortDir; }
    if (currentFilters.length > 0) { url += '&filter=' + encodeURIComponent(JSON.stringify(currentFilters)); }
    const resp = await fetch(url);
    const json = await resp.json();
    if (!json.success) { content.innerHTML = '<div class="empty">错误: ' + escHtml(json.error || '未知错误') + '</div>'; return; }
    const d = json.data;
    currentPage = d.page || 1;
    totalPages = d.total_pages || 1;

    // 同步服务端返回的排序状态
    if (d.order_by) {
      currentSortCol = d.order_by;
      currentSortDir = d.order_dir || 'DESC';
    } else {
      currentSortCol = '';
      currentSortDir = '';
    }

    // 显示条数信息（含筛选提示）
    let infoText = '共 ' + (d.total_count||0) + ' 条，' + (d.columns||[]).length + ' 列';
    if (d.filtered_count !== undefined && d.filtered_count !== d.total_count) {
      infoText += '（筛选后 ' + d.filtered_count + ' 条）';
    }
    document.getElementById('tableInfo').textContent = infoText;

    if (!renderDbTable(d)) {
      document.getElementById('pagination').style.display = 'none';
      // 筛选栏必须保持可见：0 行时用户要能清除条件重查
      return;
    }

    document.getElementById('pagination').style.display = 'flex';
    document.getElementById('pageInfo').textContent =
      '第 ' + currentPage + ' / ' + totalPages + ' 页';
    document.getElementById('btnFirst').disabled = currentPage <= 1;
    document.getElementById('btnPrev').disabled = currentPage <= 1;
    document.getElementById('btnNext').disabled = currentPage >= totalPages;
    document.getElementById('btnLast').disabled = currentPage >= totalPages;
    const gotoInp = document.getElementById('gotoPageInput');
    if (gotoInp) { gotoInp.max = totalPages; gotoInp.value = currentPage; }
  } catch(e) {
    content.innerHTML = '<div class="empty">请求失败: ' + escHtml(String(e)) + '</div>';
    document.getElementById('pagination').style.display = 'none';
    // 同样保留筛选栏，便于改条件重试
  }
}
function gotoPage() {
  const inp = document.getElementById('gotoPageInput');
  const page = parseInt((inp && inp.value) || '', 10);
  if (!isFinite(page)) { showToast('请输入有效页码', false); return; }
  const target = Math.min(Math.max(page, 1), totalPages || 1);
  if (inp) inp.value = target;
  loadTable(target);
}

// ==============================
//  数据表渲染（字段显隐时可本地重渲染，不重新请求服务端）
// ==============================
function renderDbTable(d) {
  const content = document.getElementById('dbContent');
  currentTableData = d;
  const tableName = d.table || '';

  if (!d.rows || d.rows.length === 0) {
    // 保留列信息：0 行时筛选栏仍要可编辑，否则清不掉条件、表格再也回不来
    const allCols = (d.columns || []).filter(function (c) { return c !== '_rowid'; });
    if (allCols.length) currentAllCols = orderedAllCols(tableName, allCols);
    const emptyMsg = currentFilters.length
      ? '没有符合条件的数据（可清除筛选条件后重试）'
      : '该表无数据';
    content.innerHTML = '<div class="empty">' + escHtml(emptyMsg) + '</div>';
    showFilterBar();
    bindDblClickEdit(tableName);   // 同步 currentTableName（dataTable 不存在时绑定会安全跳过）
    updateColVisButton();
    return false;
  }

  const allCols = orderedAllCols(tableName, (d.columns || Object.keys(d.rows[0])).filter(c => c !== '_rowid'));  // 隐藏 _rowid 列
  currentAllCols = allCols;
  const hidden = new Set(getHiddenCols(tableName));
  const cols = allCols.filter(c => !hidden.has(c));

  let html = '<div class="table-wrap"><table id="dataTable" onDblClick><thead><tr>';
  html += '<th class="cb-col"><input type="checkbox" id="selectAllCb" onchange="toggleSelectAllRows(this)" title="全选/取消全选"></th>';
  cols.forEach(c => {
    let cls = 'sortable resizable';
    let arrow = '';
    if (c === currentSortCol) {
      cls += currentSortDir === 'ASC' ? ' sorted-asc' : ' sorted';
      arrow = currentSortDir === 'ASC' ? ' ▲' : ' ▼';
    }
    html += '<th class="' + cls + '" data-col="' + escAttr(c) + '" onclick="sortTable(this)">' + escHtml(c) + '<span class="sort-arrow">' + arrow + '</span></th>';
  });
  html += '<th style="width:60px">操作</th></tr></thead><tbody>';
  d.rows.forEach(row => {
    const rid = row._rowid;
    html += '<tr data-rowid="' + rid + '">';
    html += '<td class="cb-col"><input type="checkbox" class="row-cb" data-rowid="' + rid + '" onchange="onRowCheckboxChange(this)"></td>';
    cols.forEach(c => {
      let v = row[c];
      let display;
      if (v === null || v === undefined) display = '<span style="color:#666">NULL</span>';
      else if (typeof v === 'number') {
        const t = fmtEpochTs(c, v, row);
        display = t ? escHtml(t) : String(v);
      }
      else display = escHtml(String(v));
      html += '<td class="editable" data-rowid="' + rid + '" data-col="' + escAttr(c) + '" data-orig="' + escAttr(v === null || v === undefined ? '__NULL__' : String(v)) + '" title="双击编辑 | ' + escAttr(String(row[c]??'')) + '">' + display + '</td>';
    });
    html += '<td><button class="btn-del" data-rowid="' + rid + '" onclick="deleteRow(event)">删除</button></td>';
    html += '</tr>';
  });
  html += '</tbody></table></div>';
  content.innerHTML = html;
  // 显示筛选栏（必须在渲染后调用）
  showFilterBar();
  // 绑定双击编辑事件
  bindDblClickEdit(tableName);
  // 绑定列宽拖拽
  initColResize();
  // 按内容自动分配各列宽度
  autoFitColWidths();
  updateColVisButton();
  return true;
}

// ==============================
//  按内容自动分配列宽
// ==============================
let _measureCanvas = null;
function measureTextWidth(text, font) {
  if (!_measureCanvas) _measureCanvas = document.createElement('canvas').getContext('2d');
  _measureCanvas.font = font;
  return _measureCanvas.measureText(text).width;
}

function autoFitColWidths() {
  const table = document.getElementById('dataTable');
  if (!table) return;
  const wrap = table.parentNode;
  const ths = Array.from(table.querySelectorAll('thead th'));
  if (!ths.length) return;
  const rows = Array.from(table.querySelectorAll('tbody tr'));

  const cs = getComputedStyle(table);
  const font = (cs.fontSize || '13px') + ' ' + (cs.fontFamily || 'sans-serif');

  const PAD = 24;        // 单元格左右 padding 合计
  const MIN_W = 70;      // 数据列最小宽度
  const MAX_W = 300;     // 数据列最大宽度（与 td 的 max-width 一致）
  const CB_W = 36;       // 复选框列
  const OP_W = 64;       // 操作列

  // 1) 逐列计算内容自然宽度（表头与所有单元格取最大值）
  const widths = ths.map((th, i) => {
    if (th.classList.contains('cb-col')) return CB_W;
    if (!th.hasAttribute('data-col')) return OP_W;
    let natural = measureTextWidth(th.textContent.replace(/[▲▼]/g, '').trim(), font) + PAD + 16;
    for (const tr of rows) {
      const td = tr.children[i];
      if (!td) continue;
      const w = measureTextWidth(td.textContent, font) + PAD;
      if (w > natural) natural = w;
    }
    return Math.max(MIN_W, Math.min(MAX_W, Math.ceil(natural)));
  });

  const flexIdx = ths.map((th, i) => i).filter(i => ths[i].hasAttribute('data-col'));
  const fixedSum = widths.reduce((a, w, i) => flexIdx.indexOf(i) >= 0 ? a : a + w, 0);
  const avail = Math.max((wrap.clientWidth || 800) - 2, 400);

  // 2) 空间富余时按比例放大，让表格铺满容器
  let dataSum = flexIdx.reduce((a, i) => a + widths[i], 0);
  if (dataSum > 0 && fixedSum + dataSum < avail) {
    const scale = (avail - fixedSum) / dataSum;
    flexIdx.forEach(i => { widths[i] = Math.min(MAX_W, Math.round(widths[i] * scale)); });
    dataSum = flexIdx.reduce((a, i) => a + widths[i], 0);
  }

  // 3) 内容超宽则以实际总宽渲染（横向滚动），否则铺满容器
  const total = fixedSum + dataSum;
  table.style.width = (total > avail ? total : avail) + 'px';
  ths.forEach((th, i) => { th.style.width = widths[i] + 'px'; });
  // 清掉拖拽残留的行内宽度，避免与自动布局冲突
  rows.forEach(tr => Array.from(tr.children).forEach(td => { td.style.width = ''; }));
}

// ==============================
//  字段显示 / 隐藏
// ==============================
function getHiddenColsMap() {
  try { return JSON.parse(localStorage.getItem(HIDDEN_COLS_KEY) || '{}') || {}; }
  catch(e) { return {}; }
}
function getHiddenCols(tableName) {
  if (!tableName) return [];
  const v = getHiddenColsMap()[tableName];
  return Array.isArray(v) ? v : [];
}
function setHiddenCols(tableName, arr) {
  const m = getHiddenColsMap();
  if (arr && arr.length) m[tableName] = arr; else delete m[tableName];
  try { localStorage.setItem(HIDDEN_COLS_KEY, JSON.stringify(m)); } catch(e) {}
}

// 字段显示顺序（按表记忆，拖动排序后保存）
const COL_ORDER_KEY = 'hds_db_col_order_v1';
function getColOrderMap() {
  try { return JSON.parse(localStorage.getItem(COL_ORDER_KEY) || '{}') || {}; } catch(e) { return {}; }
}
function getColOrder(tableName) {
  const v = getColOrderMap()[tableName];
  return Array.isArray(v) ? v : [];
}
function setColOrder(tableName, arr) {
  const m = getColOrderMap();
  if (arr && arr.length) m[tableName] = arr; else delete m[tableName];
  try { localStorage.setItem(COL_ORDER_KEY, JSON.stringify(m)); } catch(e) {}
}
function orderedAllCols(tableName, cols) {
  const order = getColOrder(tableName);
  if (!order.length) return cols.slice();
  const set = new Set(cols);
  const out = order.filter(c => set.has(c));
  cols.forEach(c => { if (out.indexOf(c) < 0) out.push(c); });
  return out;
}

function updateColVisButton() {
  const btn = document.getElementById('btnColVis');
  if (!btn) return;
  const tableName = document.getElementById('tableSelect').value;
  const n = currentAllCols.filter(c => getHiddenCols(tableName).indexOf(c) >= 0).length;
  btn.textContent = n > 0 ? '👁 显示字段 (' + n + ' 隐藏)' : '👁 显示字段';
  btn.style.background = n > 0 ? '#8e44ad' : '#34495e';
  btn.style.borderColor = n > 0 ? '#8e44ad' : '#34495e';
}

// ---- 数据表选择：自适应宽度 + 大高度下拉（#tableSelect 保留为隐藏数据源）----
function renderTableSelectMenu() {
  const sel = document.getElementById('tableSelect');
  const menu = document.getElementById('tableSelectMenu');
  const lbl = document.getElementById('tableSelectLabel');
  if (!sel || !menu) return;
  const cur = sel.options[sel.selectedIndex];
  if (lbl) lbl.textContent = cur ? cur.textContent : '-- 选择数据表 --';
  menu.innerHTML = Array.from(sel.options).map(o =>
    '<div class="ts-opt' + (o.selected ? ' active' : '') + '" data-val="' + escAttr(o.value) + '"'
    + ' onclick="pickTableSelect(this)">' + escHtml(o.textContent) + '</div>').join('');
}

function pickTableSelect(el) {
  const sel = document.getElementById('tableSelect');
  if (!sel) return;
  sel.value = el.getAttribute('data-val');
  closeTableSelectMenu();
  renderTableSelectMenu();
  if (typeof sel.onchange === 'function') sel.onchange();
  else loadTable(1);
}

function toggleTableSelectMenu(ev) {
  if (ev) ev.stopPropagation();
  const menu = document.getElementById('tableSelectMenu');
  if (!menu) return;
  const show = !menu.classList.contains('open');
  document.querySelectorAll('.ts-menu.open').forEach(m => m.classList.remove('open'));
  document.querySelectorAll('.colvis-menu.open').forEach(m => m.classList.remove('open'));
  if (show) {
    renderTableSelectMenu();
    menu.classList.add('open');
    document.addEventListener('click', onTableSelectOutside, true);
  } else {
    closeTableSelectMenu();
  }
}

function closeTableSelectMenu() {
  const menu = document.getElementById('tableSelectMenu');
  if (menu) menu.classList.remove('open');
  document.removeEventListener('click', onTableSelectOutside, true);
}

function onTableSelectOutside(e) {
  const wrap = document.getElementById('tableSelectWrap');
  if (wrap && wrap.contains(e.target)) return;
  closeTableSelectMenu();
}

function toggleColVisMenu(ev) {
  if (ev) ev.stopPropagation();
  const menu = document.getElementById('colVisMenu');
  if (!menu) return;
  if (menu.classList.contains('open')) { closeColVisMenu(); return; }
  renderColVisMenu();
  menu.classList.add('open');
  document.querySelectorAll('.ts-menu.open').forEach(m => m.classList.remove('open'));
  document.addEventListener('click', onColVisOutsideClick, true);
}

function closeColVisMenu() {
  const menu = document.getElementById('colVisMenu');
  if (menu) menu.classList.remove('open');
  document.removeEventListener('click', onColVisOutsideClick, true);
}

function onColVisOutsideClick(e) {
  const wrap = document.getElementById('colVisWrap');
  if (wrap && wrap.contains(e.target)) return;
  closeColVisMenu();
}

function renderColVisMenu() {
  const menu = document.getElementById('colVisMenu');
  if (!menu) return;
  if (!currentAllCols.length) {
    menu.innerHTML = '<div class="colvis-empty">请先选择一个有数据的数据表</div>';
    return;
  }
  const tableName = document.getElementById('tableSelect').value;
  const hidden = getHiddenCols(tableName);
  let h = '<div class="colvis-title">勾选显示字段 · 拖动 ☰ 调整列顺序（共 ' + currentAllCols.length + ' 列，已隐藏 ' + hidden.length + ' 列）</div>';
  currentAllCols.forEach(c => {
    const on = hidden.indexOf(c) < 0;
    h += '<label class="colvis-item" draggable="true" data-col="' + escAttr(c) + '"'
       + ' ondragstart="onColDragStart(event,this)" ondragover="onColDragOver(event,this)"'
       + ' ondragleave="onColDragLeave(event,this)" ondrop="onColDrop(event,this)"'
       + ' ondragend="onColDragEnd(event)">'
       + '<span class="colvis-drag" title="拖动调整列顺序">☰</span>'
       + '<input type="checkbox" value="' + escAttr(c) + '"' + (on ? ' checked' : '') +
         ' onchange="onColVisChange(this)"><span class="colvis-name" title="' + escAttr(c) + '">' + escHtml(c) + '</span></label>';
  });
  h += '<div class="colvis-actions">' +
       '<button onclick="setAllColVis(true)">全选</button>' +
       '<button onclick="setAllColVis(false)">全不选</button>' +
       '<button onclick="resetColVis()">恢复默认</button></div>';
  menu.innerHTML = h;
}

// 字段列表拖动排序
let _colDragSrc = null;
function onColDragStart(e, el) {
  _colDragSrc = el.getAttribute('data-col');
  el.classList.add('dragging');
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move';
    try { e.dataTransfer.setData('text/plain', _colDragSrc); } catch(err) {}
  }
}
function onColDragOver(e, el) {
  e.preventDefault();
  if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
  el.classList.add('drag-over');
}
function onColDragLeave(e, el) {
  el.classList.remove('drag-over');
}
function onColDrop(e, el) {
  e.preventDefault();
  el.classList.remove('drag-over');
  const target = el.getAttribute('data-col');
  if (!_colDragSrc || !target || _colDragSrc === target) return;
  const cols = currentAllCols.slice();
  const from = cols.indexOf(_colDragSrc), to = cols.indexOf(target);
  if (from < 0 || to < 0) return;
  cols.splice(from, 1);
  cols.splice(to, 0, _colDragSrc);
  const tableName = document.getElementById('tableSelect').value;
  setColOrder(tableName, cols);
  currentAllCols = cols;
  applyColVisLocal(tableName);
}
function onColDragEnd() {
  document.querySelectorAll('.colvis-item.dragging, .colvis-item.drag-over')
    .forEach(x => x.classList.remove('dragging', 'drag-over'));
  _colDragSrc = null;
}

function onColVisChange(cb) {
  const tableName = document.getElementById('tableSelect').value;
  if (!tableName) return;
  const hidden = getHiddenCols(tableName).filter(c => c !== cb.value);
  if (!cb.checked) hidden.push(cb.value);
  setHiddenCols(tableName, hidden);
  applyColVisLocal(tableName);
}

function setAllColVis(show) {
  const tableName = document.getElementById('tableSelect').value;
  if (!tableName) return;
  setHiddenCols(tableName, show ? [] : currentAllCols.slice());
  applyColVisLocal(tableName);
}

function resetColVis() {
  const tableName = document.getElementById('tableSelect').value;
  if (!tableName) return;
  setHiddenCols(tableName, []);
  setColOrder(tableName, []);
  Promise.resolve(loadTable(1)).then(() => renderColVisMenu());
}

// 用已缓存的数据本地重渲染 + 刷新下拉勾选状态
function applyColVisLocal(tableName) {
  if (currentTableData) renderDbTable(currentTableData);
  updateColVisButton();
  renderColVisMenu();
}

function escHtml(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }
function escAttr(s) { return String(s).replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;'); }
// 内联 onclick="fn('...')" 专用：先对 JS 单引号字符串转义，再做 HTML 属性转义
function escJsAttr(s) {
  return String(s == null ? '' : s)
    .replace(/\\/g, '\\\\').replace(/'/g, "\\'")
    .replace(/\r/g, '\\r').replace(/\n/g, '\\n')
    .replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029')
    .replace(/&/g, '&amp;').replace(/"/g, '&quot;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function fmtTime(ts) {
  if (!ts) return '-';
  var d = new Date(ts);
  if (!isNaN(d.getTime())) {
    return d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0')+' '+
           String(d.getHours()).padStart(2,'0')+':'+String(d.getMinutes()).padStart(2,'0')+':'+String(d.getSeconds()).padStart(2,'0');
  }
  return String(ts).substring(0,19) || '-';
}

// ==============================
//  双击编辑  &  整行删除
// ==============================
const UPDATE_API = '/api/ha_data_store/db_viewer/update';
let currentTableName = '';

async function deleteRow(ev) {
  ev.stopPropagation();
  const rowid = parseInt(ev.target.getAttribute('data-rowid'));
  if (!rowid || isNaN(rowid)) { showToast('无法获取行ID', false); return; }
  if (!await HdsDialog.confirm('确定删除该行数据？此操作不可撤销。')) return;
  try {
    const resp = await fetch(UPDATE_API + '?table=' + encodeURIComponent(currentTableName) + '&row_id=' + rowid, { method: 'DELETE' });
    const json = await resp.json();
    if (json.success) {
      showToast('已删除', true);
      // 重新加载当前页
      loadTable(currentPage);
    } else {
      showToast('删除失败: ' + json.error, false);
    }
  } catch(e) {
    showToast('请求失败: ' + e, false);
  }
}

// ==============================
//  列标题排序 (二态切换: DESC ↔ ASC)
// ==============================
function sortTable(th) {
  // 刚拖拽过列宽则忽略本次 click，避免误触排序
  if (_resizing) return;
  const col = th.getAttribute('data-col');
  if (!col) return;
  if (col === currentSortCol) {
    currentSortDir = currentSortDir === 'DESC' ? 'ASC' : 'DESC';
  } else {
    currentSortCol = col;
    currentSortDir = 'DESC';
  }
  loadTable(1);
}

// ==============================
//  .table-wrap 通用增强：表头点击排序 + 列宽按内容自适应
// ==============================
const _enhancedTables = new WeakSet();   // 已增强过的表格，避免重复处理

// 文本比较：数字比大小，其余按字典序（ISO 时间串可直接比较）
function _cmpCellText(a, b) {
  const sa = (a || '').trim(), sb = (b || '').trim();
  const na = sa === '' ? NaN : Number(sa.replace(/,/g, ''));
  const nb = sb === '' ? NaN : Number(sb.replace(/,/g, ''));
  if (!isNaN(na) && !isNaN(nb)) return na - nb;
  if (!isNaN(na) !== !isNaN(nb)) return !isNaN(na) ? -1 : 1;   // 数字排在非数字之前
  return sa.localeCompare(sb, 'zh');
}

// 点击表头：正序 → 倒序 → 恢复原始顺序
function sortTableByHeader(th) {
  const table = th.closest('table');
  const tbody = table && table.tBodies[0];
  if (!tbody) return;
  const idx = Array.prototype.indexOf.call(th.parentNode.children, th);
  // 首次点击（或表体被重新渲染）时记录原始顺序
  if (!table._origOrder || table._origOrder.some(tr => tr.parentNode !== tbody)) {
    table._origOrder = Array.from(tbody.rows);
  }

  const dir = th.dataset.sortDir === 'asc' ? 'desc' : (th.dataset.sortDir === 'desc' ? '' : 'asc');
  th.parentNode.querySelectorAll('th').forEach(x => {
    delete x.dataset.sortDir;
    x.classList.remove('sorted', 'sorted-asc');
    const a = x.querySelector('.sort-arrow');
    if (a) a.textContent = a.dataset.idle || '';
  });
  th.dataset.sortDir = dir;

  const rows = Array.from(tbody.rows);
  if (dir === '') {
    table._origOrder.forEach(tr => tbody.appendChild(tr));          // 恢复原始顺序
  } else {
    const sign = dir === 'asc' ? 1 : -1;
    rows.sort((r1, r2) => {
      const c1 = r1.cells[idx], c2 = r2.cells[idx];
      return sign * _cmpCellText(c1 ? c1.textContent : '', c2 ? c2.textContent : '');
    });
    rows.forEach(tr => tbody.appendChild(tr));
  }

  const arrow = th.querySelector('.sort-arrow');
  if (arrow) arrow.textContent = dir === 'asc' ? '▲' : (dir === 'desc' ? '▼' : (arrow.dataset.idle || ''));
  th.classList.toggle('sorted-asc', dir === 'asc');
  th.classList.toggle('sorted', dir === 'desc');
  th.title = dir === 'asc' ? '升序，点击切换倒序' : (dir === 'desc' ? '倒序，点击恢复原顺序' : '点击排序');
}

// 遍历所有 .table-wrap 里的表格：只读数据表 → 可排序 + 列宽自适应
function enhanceTableWrapTables(root) {
  (root || document).querySelectorAll('.table-wrap > table').forEach(table => {
    if (_enhancedTables.has(table)) return;
    const thead = table.tHead, tbody = table.tBodies[0];
    if (!thead || !thead.rows.length || !tbody || !tbody.rows.length) return;  // 数据未就绪，留待下次
    _enhancedTables.add(table);
    if (tbody.querySelector('td[colspan]')) return;                 // 空结果占位行
    if (table.id === 'dataTable' || thead.querySelector('th[data-col]')) return;  // 已有服务端排序 + 拖拽

    // 列宽按内容自适应
    table.classList.add('auto-fit');

    // 录入类表格（行内含文本框/下拉/文本域）不排序，避免干扰输入
    if (tbody.querySelector('input:not([type="checkbox"]):not([type="radio"]), select, textarea')) return;

    const ths = Array.from(thead.rows[0].cells);
    ths.forEach(th => {
      // 含勾选框/按钮的表头不参与排序
      if (th.querySelector('input, select, textarea, button')) return;
      th.classList.add('sortable', 'auto-sort');
      th.title = '点击排序';
      const a = document.createElement('span');
      a.className = 'sort-arrow';
      a.dataset.idle = '⇅';
      a.textContent = '⇅';
      th.appendChild(a);
      th.addEventListener('click', () => sortTableByHeader(th));
    });
  });
}

// 内容被省略号截断时，悬停显示完整内容
document.addEventListener('mouseover', e => {
  const td = e.target && e.target.closest && e.target.closest('.table-wrap td');
  if (!td || td.title) return;
  if (td.scrollWidth > td.clientWidth + 1) td.title = td.textContent.trim();
}, true);

// 表格都是 innerHTML 动态渲染的，用 MutationObserver 统一兜底增强
if (typeof MutationObserver !== 'undefined') {
  let _enhTimer = null;
  new MutationObserver(() => {
    if (_enhTimer) return;
    _enhTimer = setTimeout(() => { _enhTimer = null; enhanceTableWrapTables(document); }, 60);
  }).observe(document.body, { childList: true, subtree: true });
}

// ==============================
//  列宽拖拽
// ==============================
let _resizeTh = null;
let _resizeStartX = 0;
let _resizeStartW = 0;
let _resizing = false;

// 为数据表格所有表头绑定列宽拖拽手柄
function initColResize() {
  document.querySelectorAll('#dataTable th.resizable').forEach(th => {
    // 避免重复绑定
    if (th.querySelector('.resize-handle')) return;
    const handle = document.createElement('span');
    handle.className = 'resize-handle';
    handle.title = '拖动调整列宽';
    handle.addEventListener('mousedown', onResizeStart);
    // 阻止拖拽后的 click 冒泡到 th，避免触发表头排序
    handle.addEventListener('click', e => e.stopPropagation());
    handle.addEventListener('dblclick', e => e.stopPropagation());
    th.appendChild(handle);
  });
}

function onResizeStart(e) {
  e.preventDefault();
  e.stopPropagation();
  const th = e.target.parentNode;
  _resizeTh = th;
  _resizing = true;
  _resizeStartX = e.clientX;
  _resizeStartW = th.getBoundingClientRect().width;
  const tbl = th.closest('table');
  _resizeStartTableW = tbl ? tbl.getBoundingClientRect().width : 0;
  th.classList.add('resizing');
  document.body.classList.add('col-resizing');
  document.addEventListener('mousemove', onResizeMove);
  document.addEventListener('mouseup', onResizeEnd);
}

function onResizeMove(e) {
  if (!_resizeTh) return;
  const delta = e.clientX - _resizeStartX;
  const w = Math.max(40, _resizeStartW + delta);
  _resizeTh.style.width = w + 'px';
  // 同步该列表格首行 td 宽度（table-layout:fixed 下 th 宽度即可，这里保险同步）
  const table = _resizeTh.closest('table');
  if (table) {
    // 表格总宽同步增减，避免拖宽某一列时挤压其它列
    if (_resizeStartTableW > 0) table.style.width = Math.max(200, _resizeStartTableW + delta) + 'px';
    const idx = Array.prototype.indexOf.call(_resizeTh.parentNode.children, _resizeTh);
    const rows = table.querySelectorAll('tbody tr');
    rows.forEach(r => {
      const cell = r.children[idx];
      if (cell) cell.style.width = w + 'px';
    });
  }
}

function onResizeEnd() {
  if (!_resizeTh) return;
  _resizeTh.classList.remove('resizing');
  _resizeTh = null;
  _resizing = false;
  // 拖拽结束后延迟清除标志，避免本次 mouseup 触发的 click 被当成列点击
  setTimeout(() => { _resizing = false; }, 0);
  document.body.classList.remove('col-resizing');
  document.removeEventListener('mousemove', onResizeMove);
  document.removeEventListener('mouseup', onResizeEnd);
}

// ==============================
//  多字段筛选
// ==============================
function showFilterBar() {
  document.getElementById('filterBar').style.display = 'flex';
  if (document.getElementById('filterRows').children.length === 0) {
    addFilter();
  }
}

function addFilter() {
  const table = document.getElementById('tableSelect').value;
  if (!table) { showToast('请先选择数据表', false); return; }
  const cols = getCurrentColumns();
  if (!cols.length) { showToast('请先加载表数据', false); return; }

  const div = document.createElement('div');
  div.className = 'filter-row';
  div.innerHTML =
    '<select class="f-col">' + cols.map(c => '<option value="' + escAttr(c) + '">' + escHtml(c) + '</option>').join('') + '</select>' +
    '<select class="f-op">' + FILTER_OPS.map(o => '<option value="' + o.v + '">' + o.t + '</option>').join('') + '</select>' +
    '<input class="f-val" type="text" placeholder="值" onkeydown="if(event.key===\'Enter\')applyFilters()">' +
    '<button class="btn-rm" onclick="removeFilter(this)" title="移除">×</button>';
  document.getElementById('filterRows').appendChild(div);

  // 切换操作符时控制值输入框的显示
  div.querySelector('.f-op').onchange = function() {
    const valInput = div.querySelector('.f-val');
    if (this.value === 'null' || this.value === 'notnull') {
      valInput.style.display = 'none';
    } else {
      valInput.style.display = '';
    }
  };
}

function removeFilter(btn) {
  btn.closest('.filter-row').remove();
  updateFilterStatus();
}

function clearFilters() {
  document.getElementById('filterRows').innerHTML = '';
  currentFilters = [];
  document.getElementById('filterStatus').textContent = '';
  loadTable(1);
}

function getCurrentColumns() {
  // 优先用数据快照里的全部列：0 行时 dataTable 不存在，不能只依赖 DOM
  if (currentAllCols && currentAllCols.length) return currentAllCols.slice();
  const table = document.getElementById('dataTable');
  if (!table) return [];
  const ths = table.querySelectorAll('thead th[data-col]');
  return Array.from(ths).map(th => th.getAttribute('data-col'));
}

function applyFilters() {
  const rows = document.querySelectorAll('#filterRows .filter-row');
  currentFilters = [];
  rows.forEach(row => {
    const col = row.querySelector('.f-col').value;
    const op = row.querySelector('.f-op').value;
    const valInput = row.querySelector('.f-val');
    const val = (op === 'null' || op === 'notnull') ? '' : valInput.value;
    if (col && op) {
      currentFilters.push({col: col, op: op, val: val});
    }
  });
  updateFilterStatus();
  loadTable(1);
}

function updateFilterStatus() {
  const rows = document.querySelectorAll('#filterRows .filter-row');
  const st = document.getElementById('filterStatus');
  if (rows.length === 0) {
    st.textContent = '';
  } else {
    st.textContent = rows.length + ' 个筛选条件';
  }
}

// ==============================
//  批量选择 & 批量删除
// ==============================
function toggleSelectAllRows(masterCb) {
  const table = document.getElementById('dataTable');
  if (!table) return;
  const rowCbs = table.querySelectorAll('.row-cb');
  rowCbs.forEach(cb => { cb.checked = masterCb.checked; });
  const rows = table.querySelectorAll('tbody tr');
  rows.forEach(tr => {
    if (masterCb.checked) tr.classList.add('row-selected');
    else tr.classList.remove('row-selected');
  });
  updateBatchUI();
}

function onRowCheckboxChange(cb) {
  const table = document.getElementById('dataTable');
  if (!table) return;
  const tr = cb.closest('tr');
  if (tr) {
    if (cb.checked) tr.classList.add('row-selected');
    else tr.classList.remove('row-selected');
  }
  // 更新全选复选框状态
  const masterCb = document.getElementById('selectAllCb');
  if (masterCb) {
    const rowCbs = table.querySelectorAll('.row-cb');
    const allChecked = rowCbs.length > 0 && Array.from(rowCbs).every(c => c.checked);
    masterCb.checked = allChecked;
  }
  updateBatchUI();
}

function getSelectedRowIds() {
  const table = document.getElementById('dataTable');
  if (!table) return [];
  const cbs = table.querySelectorAll('.row-cb:checked');
  return Array.from(cbs).map(cb => parseInt(cb.getAttribute('data-rowid'))).filter(id => !isNaN(id));
}

function updateBatchUI() {
  const selected = getSelectedRowIds();
  const btn = document.getElementById('btnBatchDel');
  const info = document.getElementById('batchInfo');
  if (selected.length > 0) {
    btn.classList.remove('hidden');
    btn.textContent = '🗑 批量删除(' + selected.length + ')';
    if (info) info.textContent = '已选 ' + selected.length + ' 行';
  } else {
    btn.classList.add('hidden');
    if (info) info.textContent = '';
  }
}

async function batchDeleteRows() {
  const rowIds = getSelectedRowIds();
  if (rowIds.length === 0) { showToast('请先选择要删除的数据行', false); return; }
  if (!await HdsDialog.confirm('确定批量删除选中的 ' + rowIds.length + ' 行数据？此操作不可撤销！')) return;
  const btn = document.getElementById('btnBatchDel');
  btn.disabled = true;
  btn.textContent = '删除中...';
  try {
    const resp = await fetch(UPDATE_API + '?table=' + encodeURIComponent(currentTableName) + '&row_ids=' + rowIds.join(','), { method: 'DELETE' });
    const json = await resp.json();
    if (json.success) {
      showToast('已批量删除 ' + (json.deleted_count || rowIds.length) + ' 行', true);
      const masterCb = document.getElementById('selectAllCb');
      if (masterCb) masterCb.checked = false;
      updateBatchUI();
      loadTable(currentPage);
    } else {
      showToast('删除失败: ' + json.error, false);
    }
  } catch(e) {
    showToast('请求失败: ' + e, false);
  }
  btn.disabled = false;
  btn.textContent = '🗑 批量删除';
}

function bindDblClickEdit(tableName) {
  currentTableName = tableName;
  const table = document.getElementById('dataTable');
  if (!table) return;
  table.ondblclick = function(e) {
    const td = e.target.closest('td.editable');
    if (!td) return;
    startEdit(td);
  };
}

function startEdit(td) {
  if (td.classList.contains('editing')) return;
  td.classList.add('editing');
  const orig = td.getAttribute('data-orig');
  const displayVal = orig === '__NULL__' ? '' : orig;
  td.innerHTML = '<div class="edit-box"><input value="' + escAttr(displayVal) + '">' +
                 '<button class="btn-save" onclick="saveEdit(this.closest(\'td\'))">保存</button>' +
                 '<button class="btn-cancel" onclick="cancelEdit(this.closest(\'td\'))">取消</button></div>';
  const inp = td.querySelector('input');
  const box = td.querySelector('.edit-box');
  // 浮层若超出表格容器右边界则改为向左展开，保证按钮始终可见可点
  const wrap = td.closest('.table-wrap');
  if (box && wrap) {
    const br = box.getBoundingClientRect(), wr = wrap.getBoundingClientRect();
    if (br.right > wr.right - 2) { box.style.left = 'auto'; box.style.right = '0'; }
  }
  inp.focus();
  inp.select();
  // 回车保存, ESC 取消
  inp.onkeydown = function(ev) {
    if (ev.key === 'Enter') saveEdit(this.closest('td'));
    else if (ev.key === 'Escape') cancelEdit(this.closest('td'));
  };
}

async function saveEdit(td) {
  if (!td || !td.classList.contains('editing')) return;
  const rowid = td.getAttribute('data-rowid');
  const col = td.getAttribute('data-col');
  const inp = td.querySelector('input');
  if (!inp) return;
  let val = inp.value;
  if (val === '') val = null;

  td.innerHTML = '<span style="color:var(--text2)">保存中...</span>';
  try {
    const resp = await fetch(UPDATE_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ table: currentTableName, row_id: parseInt(rowid), column: col, value: val })
    });
    const json = await resp.json();
    if (json.success) {
      const newDisplay = val === null ? '<span style="color:#666">NULL</span>' : escHtml(String(val));
      td.innerHTML = newDisplay;
      td.setAttribute('data-orig', val === null ? '__NULL__' : String(val));
      td.classList.remove('editing');
    } else {
      showToast('保存失败: ' + json.error, false);
      cancelEdit(td);
    }
  } catch(e) {
    showToast('请求失败: ' + e, false);
    cancelEdit(td);
  }
}

function cancelEdit(td) {
  if (!td || !td.classList.contains('editing')) return;
  const orig = td.getAttribute('data-orig');
  const display = orig === '__NULL__' ? '<span style="color:#666">NULL</span>' : escHtml(String(orig));
  td.innerHTML = display;
  td.classList.remove('editing');
}

// ==============================================================================
//  🧮 批量计算（纯前端：只复用 UPDATE_API 逐行写入，不新增后端接口）
//     表达式用受限解析器求值，绝不使用 new Function / eval：
//     支持 数字/字符串/{字段}/NULL、+ - * / %、== != > < >= <=、? :、括号、
//     一元正负、Math.round/floor/ceil/abs/min/max；其余语法一律拒绝。
//     注意：字段引用用 {列名}；'=' 前缀在「导入数据」里是固定值，含义相反。
// ==============================================================================

// ---- 词法分析 ----
function calcTokenize(src) {
  const out = [];
  const s = String(src === null || src === undefined ? '' : src);
  let i = 0;
  while (i < s.length) {
    const ch = s[i];
    if (/\s/.test(ch)) { i++; continue; }

    // {字段名}
    if (ch === '{') {
      const j = s.indexOf('}', i + 1);
      if (j < 0) throw new Error('字段引用缺少 }');
      const name = s.slice(i + 1, j).trim();
      if (!name) throw new Error('空的字段引用 {}');
      out.push({ t: 'field', v: name });
      i = j + 1;
      continue;
    }

    // 字符串字面量（支持反斜杠转义）
    if (ch === "'" || ch === '"') {
      const quote = ch;
      let j = i + 1, buf = '';
      while (j < s.length) {
        if (s[j] === '\\' && j + 1 < s.length) { buf += s[j + 1]; j += 2; continue; }
        if (s[j] === quote) break;
        buf += s[j]; j++;
      }
      if (j >= s.length) throw new Error('字符串缺少结束引号');
      out.push({ t: 'lit', v: buf });
      i = j + 1;
      continue;
    }

    // 数字
    if (/[0-9]/.test(ch) || (ch === '.' && /[0-9]/.test(s[i + 1] || ''))) {
      const m = /^(?:\d+(?:\.\d*)?|\.\d+)/.exec(s.slice(i));
      out.push({ t: 'lit', v: Number(m[0]) });
      i += m[0].length;
      continue;
    }

    // 标识符 / 裸文本固定值（含中文）；NULL / Math / true / false 由语法层特殊处理
    if (/[A-Za-z_\u0080-\uFFFF]/.test(ch)) {
      const m = /^[A-Za-z_\u0080-\uFFFF][A-Za-z0-9_\u0080-\uFFFF]*/.exec(s.slice(i));
      out.push({ t: 'word', v: m[0] });
      i += m[0].length;
      continue;
    }

    // 双字符运算符必须先于单字符匹配
    const two = s.slice(i, i + 2);
    if (two === '==' || two === '!=' || two === '>=' || two === '<=') {
      out.push({ t: 'op', v: two });
      i += 2;
      continue;
    }
    if ('+-*/%><.'.indexOf(ch) >= 0) {
      out.push({ t: 'op', v: ch });
      i++;
      continue;
    }
    if ('?:(),'.indexOf(ch) >= 0) {
      out.push({ t: ch, v: ch });
      i++;
      continue;
    }
    throw new Error('不支持的字符: ' + ch);
  }
  out.push({ t: 'eof', v: '' });
  return out;
}

// ---- 语法分析（递归下降，优先级：三元 > 比较 > 加减 > 乘除 > 一元 > 后缀/原子）----
function calcParse(src) {
  const toks = calcTokenize(src);
  let p = 0;
  const peek = () => toks[p];
  const next = () => toks[p++];
  const eat = (t) => {
    if (toks[p].t !== t) throw new Error('期望 ' + t + '，实际 ' + (toks[p].v || toks[p].t));
    return toks[p++];
  };

  function parseExpr() { return parseTernary(); }

  function parseTernary() {
    const cond = parseCompare();
    if (peek().t === '?') {
      next();
      const yes = parseExpr();
      eat(':');
      const no = parseTernary();
      return { k: 'tern', cond: cond, yes: yes, no: no };
    }
    return cond;
  }

  function parseCompare() {
    let n = parseAdd();
    while (peek().t === 'op' && ['==', '!=', '>', '<', '>=', '<='].indexOf(peek().v) >= 0) {
      const op = next().v;
      n = { k: 'bin', op: op, l: n, r: parseAdd() };
    }
    return n;
  }

  function parseAdd() {
    let n = parseMul();
    while (peek().t === 'op' && (peek().v === '+' || peek().v === '-')) {
      const op = next().v;
      n = { k: 'bin', op: op, l: n, r: parseMul() };
    }
    return n;
  }

  function parseMul() {
    let n = parseUnary();
    while (peek().t === 'op' && ['*', '/', '%'].indexOf(peek().v) >= 0) {
      const op = next().v;
      n = { k: 'bin', op: op, l: n, r: parseUnary() };
    }
    return n;
  }

  function parseUnary() {
    if (peek().t === 'op' && (peek().v === '-' || peek().v === '+')) {
      const op = next().v;
      return { k: 'un', op: op, v: parseUnary() };
    }
    return parsePostfix();
  }

  function parsePostfix() {
    let n = parseAtom();
    while (peek().t === 'op' && peek().v === '.') {
      next();
      const fn = eat('word').v;
      if (n.k !== 'word' || n.v !== 'Math') throw new Error('只允许 Math.xxx 形式的函数');
      if (['round', 'floor', 'ceil', 'abs', 'min', 'max'].indexOf(fn) < 0) {
        throw new Error('不支持的函数: Math.' + fn);
      }
      eat('(');
      const args = [];
      if (peek().t !== ')') {
        args.push(parseExpr());
        while (peek().t === ',') { next(); args.push(parseExpr()); }
      }
      eat(')');
      n = { k: 'call', fn: fn, args: args };
    }
    return n;
  }

  function parseAtom() {
    const t = next();
    if (t.t === 'lit') return { k: 'lit', v: t.v };
    if (t.t === 'field') return { k: 'field', name: t.v };
    if (t.t === 'word') {
      if (t.v === 'NULL' || t.v === 'null') return { k: 'lit', v: null };
      if (t.v === 'true') return { k: 'lit', v: true };
      if (t.v === 'false') return { k: 'lit', v: false };
      if (t.v === 'Math') return { k: 'word', v: 'Math' };
      return { k: 'lit', v: t.v };   // 其余标识符视为裸文本固定值
    }
    if (t.t === '(') {
      const n = parseExpr();
      eat(')');
      return n;
    }
    throw new Error('表达式不完整，遇到 ' + (t.v || t.t));
  }

  const ast = parseExpr();
  if (peek().t !== 'eof') throw new Error('表达式尾部有多余内容: ' + peek().v);
  return ast;
}

// ---- 递归校验字段引用必须存在于当前表 ----
function calcCheckFields(node, allowed) {
  if (!node || typeof node !== 'object') return;
  if (node.k === 'field') {
    if (allowed.indexOf(node.name) < 0) throw new Error('字段不存在: ' + node.name);
    return;
  }
  ['v', 'l', 'r', 'cond', 'yes', 'no'].forEach(function (k) {
    calcCheckFields(node[k], allowed);
  });
  (node.args || []).forEach(function (a) { calcCheckFields(a, allowed); });
}

// ---- 求值：NULL 参与任何运算都传播为 NULL ----
const CALC_MATH_FNS = {
  round: Math.round, floor: Math.floor, ceil: Math.ceil,
  abs: Math.abs, min: Math.min, max: Math.max
};

function calcEval(node, row) {
  switch (node.k) {
    case 'lit':
      return node.v;
    case 'field': {
      const v = row[node.name];
      return (v === undefined || v === null) ? null : v;
    }
    case 'un': {
      const v = calcEval(node.v, row);
      if (v === null) return null;
      const n = Number(v);
      if (!Number.isFinite(n)) throw new Error('不是有效数字');
      return node.op === '-' ? -n : n;
    }
    case 'bin': {
      const l = calcEval(node.l, row);
      const r = calcEval(node.r, row);
      if (l === null || r === null) return null;
      switch (node.op) {
        case '+': return Number(l) + Number(r);
        case '-': return Number(l) - Number(r);
        case '*': return Number(l) * Number(r);
        case '/': return Number(l) / Number(r);
        case '%': return Number(l) % Number(r);
        case '==': return l == r;
        case '!=': return l != r;
        case '>': return l > r;
        case '<': return l < r;
        case '>=': return l >= r;
        case '<=': return l <= r;
        default: throw new Error('不支持的运算符: ' + node.op);
      }
    }
    case 'tern': {
      const c = calcEval(node.cond, row);
      if (c === null) return null;
      return c ? calcEval(node.yes, row) : calcEval(node.no, row);
    }
    case 'call': {
      const args = node.args.map(function (a) { return calcEval(a, row); });
      if (args.some(function (a) { return a === null; })) return null;
      const nums = args.map(Number);
      if (nums.some(function (n) { return !Number.isFinite(n); })) throw new Error('函数参数不是有效数字');
      return CALC_MATH_FNS[node.fn].apply(null, nums);
    }
    case 'word':
      throw new Error('仅支持 Math.round/floor/ceil/abs/min/max');
    default:
      throw new Error('无法求值的表达式节点');
  }
}

// ---- 结果类型归一：写库前最后一道转换 ----
function calcCoerce(v, type) {
  if (type === 'null') return null;
  if (v === null || v === undefined) return null;
  if (type === 'text') return String(v);
  if (type === 'number') {
    const n = Number(v);
    if (!Number.isFinite(n)) throw new Error('结果不是有限数字');
    return n;
  }
  // auto
  if (typeof v === 'number') {
    if (!Number.isFinite(v)) throw new Error('结果不是有限数字（除零？）');
    return v;
  }
  if (typeof v === 'boolean') return v ? 1 : 0;
  return v;
}

// ---- 弹窗与流程 ----
let calcLastPreview = null;   // {table, col, type, items:[{id, old, val, err}]}

function calcIsProtected(table) {
  if (!table) return true;
  const low = String(table).toLowerCase();
  if (low.indexOf('api_') === 0 || low.indexOf('sqlite_') === 0 || low.indexOf('_sqlite_') === 0) return true;
  if (low.slice(-8) === '_configs' || low.slice(-10) === '_type_defs') return true;
  return ['custom_routes', 'push_targets', 'entity_groups', 'entity_group_members'].indexOf(low) >= 0;
}

function calcSelectedRows() {
  const ids = getSelectedRowIds();
  const d = currentTableData;
  if (!d || !d.rows || !ids.length) return [];
  const map = new Map();
  d.rows.forEach(function (r) { map.set(Number(r._rowid), r); });
  return ids.map(function (id) { return { id: id, row: map.get(id) }; })
            .filter(function (x) { return !!x.row; });
}

function calcStatus(msg) {
  const el = document.getElementById('calcStatus');
  if (el) el.textContent = msg;
}

function calcReset(clearExpr) {
  calcLastPreview = null;
  const pv = document.getElementById('calcPreview');
  if (pv) pv.innerHTML = '';
  calcStatus('');
  if (clearExpr) {
    const ex = document.getElementById('calcExpr');
    if (ex) ex.value = '';
  }
}

function openCalcModal() {
  const table = currentTableName
    || (document.getElementById('tableSelect') || {}).value || '';
  if (!table) { showToast('请先选择数据表', false); return; }
  if (calcIsProtected(table)) { showToast('核心配置表不允许批量计算', false); return; }

  const rows = calcSelectedRows();
  const nameEl = document.getElementById('calcTableName');
  const sumEl = document.getElementById('calcSummary');
  const sel = document.getElementById('calcTargetCol');
  if (nameEl) nameEl.textContent = table;
  if (sumEl) sumEl.innerHTML = rows.length
    ? '当前表 <b>' + escHtml(table) + '</b>，已勾选 <b>' + rows.length + '</b> 行（仅当前页）'
    : '⚠️ 尚未勾选数据行。可先关闭本窗口勾选行，或在此查看表达式说明。';
  if (sel) {
    sel.innerHTML = (currentAllCols || []).map(function (c) {
      return '<option value="' + escAttr(c) + '">' + escHtml(c) + '</option>';
    }).join('');
  }
  document.getElementById('calcModalOverlay').style.display = 'block';
  document.getElementById('calcModal').style.display = 'block';
  calcReset(false);
}

function closeCalcModal() {
  document.getElementById('calcModal').style.display = 'none';
  document.getElementById('calcModalOverlay').style.display = 'none';
}

function calcPreview() {
  const table = currentTableName;
  const col = document.getElementById('calcTargetCol').value;
  const exprText = document.getElementById('calcExpr').value.trim();
  const type = document.getElementById('calcValueType').value;
  const rows = calcSelectedRows();

  calcLastPreview = null;
  if (!rows.length) { calcStatus('请先勾选要修改的数据行'); return; }
  if (!col) { calcStatus('请选择目标字段'); return; }
  if (!exprText && type !== 'null') { calcStatus('请填写值表达式'); return; }

  let ast = null;
  if (type !== 'null') {
    try {
      ast = calcParse(exprText);
      calcCheckFields(ast, currentAllCols || []);
    } catch (e) {
      calcStatus('❌ 表达式错误: ' + e.message);
      document.getElementById('calcPreview').innerHTML = '';
      return;
    }
  }

  const items = [];
  let errCount = 0;
  rows.forEach(function (x) {
    let val = null, err = '';
    try {
      val = type === 'null' ? null : calcCoerce(calcEval(ast, x.row), type);
    } catch (e) { err = e.message; errCount++; }
    items.push({ id: x.id, old: x.row[col], val: val, err: err });
  });
  calcLastPreview = { table: table, col: col, type: type, items: items };

  let html = '<div class="table-wrap"><table style="width:100%;font-size:12px;border-collapse:collapse">'
    + '<thead><tr><th style="padding:4px 8px;text-align:left">行ID</th><th style="padding:4px 8px;text-align:left">原值</th>'
    + '<th style="padding:4px 8px"></th><th style="padding:4px 8px;text-align:left">新值</th>'
    + '<th style="padding:4px 8px;text-align:left">状态</th></tr></thead><tbody>';
  items.forEach(function (it) {
    const bad = !!it.err;
    const oldS = escHtml(it.old === null || it.old === undefined ? 'NULL' : String(it.old));
    const newS = bad ? '-' : escHtml(it.val === null ? 'NULL' : String(it.val));
    html += '<tr' + (bad ? ' style="color:#e74c3c"' : '') + '>'
      + '<td style="padding:3px 8px;font-family:monospace">' + it.id + '</td>'
      + '<td style="padding:3px 8px">' + oldS + '</td>'
      + '<td style="padding:3px 8px">→</td>'
      + '<td style="padding:3px 8px">' + newS + '</td>'
      + '<td style="padding:3px 8px">' + (bad ? escHtml(it.err) : '待写入') + '</td></tr>';
  });
  html += '</tbody></table></div>';
  document.getElementById('calcPreview').innerHTML = html;
  calcStatus(errCount
    ? '⚠️ ' + errCount + ' 行表达式异常（已标红，将跳过）'
    : '✅ 预览完成，共 ' + items.length + ' 行可写入');
}

async function calcExecute() {
  const p = calcLastPreview;
  if (!p) { calcStatus('请先点「预览」，确认后再执行'); return; }
  const okItems = p.items.filter(function (it) { return !it.err; });
  if (!okItems.length) { calcStatus('没有可写入的行'); return; }
  if (!await HdsDialog.confirm('确认将 ' + okItems.length + ' 行的 ' + p.col
      + ' 字段写入新值？\n\n逐条写入、不保证整体回滚；每条都会在日志留下 [db_edit] 记录。')) return;

  let ok = 0;
  const fails = [];
  for (let i = 0; i < okItems.length; i++) {
    const it = okItems[i];
    calcStatus('写入中… ' + (i + 1) + ' / ' + okItems.length);
    try {
      const resp = await fetch(UPDATE_API, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ table: p.table, row_id: it.id, column: p.col, value: it.val })
      });
      const json = await resp.json();
      if (json.success) ok++;
      else fails.push(it.id + ':' + (json.error || '失败'));
    } catch (e) {
      fails.push(it.id + ':' + e);
    }
  }
  const tail = fails.length
    ? '，❌ 失败 ' + fails.length + ' 行（' + fails.slice(0, 5).join('; ')
      + (fails.length > 5 ? ' …' : '') + '）'
    : '';
  calcStatus('✅ 成功 ' + ok + ' 行' + tail);
  calcLastPreview = null;
  if (ok) loadTable(currentPage);
}

// ==============================
//  ➕ 新建表（可视化建表）
// ==============================
const CREATE_API = '/api/ha_data_store/create_table';
const CT_TYPES = ['TEXT', 'INTEGER', 'REAL', 'NUMERIC', 'BOOLEAN', 'BLOB', 'DATE', 'DATETIME'];

function openCreateTableModal() {
  document.getElementById('createTableName').value = '';
  document.getElementById('createAutoId').checked = true;
  document.getElementById('createTableStatus').textContent = '';
  const rows = document.getElementById('createColRows');
  rows.innerHTML = '';
  // 预置三个常用字段行（不含 id）
  [['name', 'TEXT'], ['value', 'REAL'], ['remark', 'TEXT']].forEach(function(pair) {
    createAddColRow(pair[0], pair[1]);
  });
  createAutoIdChanged();
  document.getElementById('createTableOverlay').style.display = 'block';
  document.getElementById('createTableModal').style.display = 'block';
  document.getElementById('createTableName').focus();
}

function closeCreateTableModal() {
  document.getElementById('createTableOverlay').style.display = 'none';
  document.getElementById('createTableModal').style.display = 'none';
}

function createAutoIdChanged() {
  const auto = document.getElementById('createAutoId').checked;
  document.querySelectorAll('#createColRows .ctr .col-pk').forEach(chk => {
    chk.disabled = auto;
    if (auto) chk.checked = false;
  });
}

function createAddColRow(name, type) {
  const rows = document.getElementById('createColRows');
  const row = document.createElement('div');
  row.className = 'ctr';
  row.style.cssText = 'display:grid;grid-template-columns:1fr 130px 70px 140px 40px;gap:6px;margin-bottom:6px;align-items:center';
  const inp = document.createElement('input');
  inp.className = 'col-name';
  inp.value = name || '';
  inp.placeholder = '字段名';
  inp.style.cssText = 'width:100%;padding:5px;font-size:12px;background:#0d1117;color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box;font-family:monospace';
  const tsel = document.createElement('select');
  tsel.className = 'col-type';
  CT_TYPES.forEach(t => {
    const opt = document.createElement('option');
    opt.value = t;
    opt.textContent = t;
    if (t === (type || 'TEXT')) opt.selected = true;
    tsel.appendChild(opt);
  });
  const pk = document.createElement('input');
  pk.type = 'checkbox';
  pk.className = 'col-pk';
  pk.title = '设为主键（须 INTEGER）';
  pk.disabled = document.getElementById('createAutoId').checked;
  const def = document.createElement('input');
  def.className = 'col-default';
  def.placeholder = '默认值';
  def.style.cssText = 'width:100%;padding:5px;font-size:12px;background:#0d1117;color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box';
  const del = document.createElement('button');
  del.textContent = '✕';
  del.style.cssText = 'padding:4px 6px;font-size:12px;background:#c0392b;color:#fff;border:none;border-radius:5px;cursor:pointer';
  del.onclick = function() { row.remove(); };
  row.appendChild(inp); row.appendChild(tsel);
  const pkWrap = document.createElement('div');
  pkWrap.style.cssText = 'text-align:center';
  pkWrap.appendChild(pk);
  row.appendChild(pkWrap); row.appendChild(def); row.appendChild(del);
  rows.appendChild(row);
}

async function doCreateTable() {
  const table = document.getElementById('createTableName').value.trim();
  const st = document.getElementById('createTableStatus');
  if (!st) return;
  if (!table) { st.textContent = '请填写表名'; return; }
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(table)) { st.textContent = '表名只能含字母/数字/下划线且不能以数字开头'; return; }
  const autoId = document.getElementById('createAutoId').checked;
  const columns = [];
  let empty = true;
  document.querySelectorAll('#createColRows .ctr').forEach(row => {
    const name = row.querySelector('.col-name').value.trim();
    const type = row.querySelector('.col-type').value;
    const pk = row.querySelector('.col-pk').checked;
    const def = row.querySelector('.col-default').value;
    if (!name) return;
    empty = false;
    columns.push({ name: name, type: type, pk: pk, default: def });
  });
  if (!autoId && empty) { st.textContent = '至少需要一个字段'; return; }
  st.textContent = '创建中...';
  try {
    const resp = await fetch(CREATE_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ table: table, columns: columns, auto_id: autoId }),
    });
    const json = await resp.json();
    if (!json.success) { st.textContent = '失败: ' + (json.error || ''); return; }
    showToast(json.message || '表创建成功', true);
    closeCreateTableModal();
    initDbViewer();
    // 选中新表
    setTimeout(function() {
      const sel = document.getElementById('tableSelect');
      if (sel) {
        for (let i = 0; i < sel.options.length; i++) {
          if (sel.options[i].value === table) { sel.selectedIndex = i; break; }
        }
      }
      loadTable(1);
    }, 200);
  } catch (e) { st.textContent = '请求失败'; }
}
