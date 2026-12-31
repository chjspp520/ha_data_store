// ============================================================
// db_viewer_query_tools.js：由 db_viewer.js 拆分出的独立功能脚本（按顺序加载，共享全局作用域）
// ============================================================
// ==============================
//  🧩 查询构造器 v2 —— 直观版
// ==============================
const CATALOG_API = '/api/ha_data_store/query_catalog';
const TEST_API = '/api/ha_data_store/routes/test';
let BLD_CATALOG = null;      // 表目录
let BLD_COLUMNS = [];        // 当前表列 [{name,type}]
let BLD_COLS_INFO = {};      // name->type
let BLD_EDIT_PATH = '';      // 正在编辑的路由（空=新建）
let BLD_TEST_VALS = {};      // 试运行参数值 name->value

function bxEsc(s) {
  return String(s === undefined || s === null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function bldCard(title, hint, bodyHtml) {
  return '<div class="es-field-card">'
    + '<div class="es-field-title">' + title + (hint ? ' <span>' + hint + '</span>' : '') + '</div>'
    + bodyHtml + '</div>';
}
function bxFieldTypeOf(colName) { return (BLD_COLS_INFO[colName] || '').toUpperCase(); }
function bxIsNum(colName) { const t = bxFieldTypeOf(colName); return /INT|REAL|NUM|DOUBLE|BOOL/.test(t); }
function bxIsTime(colName) {
  // 类型为日期/时间，或列名含 time/date，或整列名恰为 day/month/year/日期字段
  const t = bxFieldTypeOf(colName);
  if (/TIME|DATE/.test(t)) return true;
  if (/time|date/i.test(colName)) return true;
  return /^(on_|off_)?(time|date|datetime|day|month|year)$/i.test(colName)
      || /(time|date|datetime)$/i.test(colName);
}
function bxFirstCol(pred) { const c = (BLD_COLUMNS || []).find(pred); return c ? c.name : ''; }

function bldErr(msg) {
  const eb = document.getElementById('builderErr');
  const ok = document.getElementById('builderOk');
  if (eb) { eb.textContent = msg || ''; eb.style.display = msg ? 'block' : 'none'; }
  if (ok) { ok.textContent = ''; ok.style.display = 'none'; }
}
function bldOk(msg) {
  const eb = document.getElementById('builderErr');
  const ok = document.getElementById('builderOk');
  if (eb) { eb.textContent = ''; eb.style.display = 'none'; }
  if (ok) { ok.textContent = msg || ''; ok.style.display = msg ? 'block' : 'none'; }
}

function bldState() {
  const path = document.getElementById('bldPath').value.trim();
  const desc = document.getElementById('bldDesc').value.trim();
  const limit = Math.max(1, Math.min(parseInt(document.getElementById('bldLimit').value) || 1000, 2000));
  const enabled = document.getElementById('bldEnabled').checked ? 1 : 0;
  return { path: path, desc: desc, limit: limit, enabled: enabled };
}

// ---------- 基础渲染 ----------
function bldOptionHtml(sel, selVal, prefix) {
  let h = '<option value="">' + (prefix || '-- 选择 --') + '</option>';
  (BLD_COLUMNS || []).forEach(function (c) {
    h += '<option value="' + bxEsc(c.name) + '"' + (c.name === selVal ? ' selected' : '') + '>' + bxEsc(c.name) + ' (' + bxEsc(c.type || '') + ')</option>';
  });
  return h;
}
function bldFieldOptions(selVal) {
  let h = '';
  (BLD_COLUMNS || []).forEach(function (c) {
    h += '<option value="' + bxEsc(c.name) + '"' + (c.name === selVal ? ' selected' : '') + '>' + bxEsc(c.name) + ' (' + bxEsc(c.type || '') + ')</option>';
  });
  return h;
}

function bldOpsFor(colName) {
  if (!colName) return [];
  if (bxIsNum(colName)) return [['eq', '='], ['neq', '≠'], ['gt', '>'], ['gte', '≥'], ['lt', '<'], ['lte', '≤'], ['null', '为空']];
  if (bxIsTime(colName)) return [['between', '🕐 时间段(起,止)'], ['eq', '='], ['neq', '≠'], ['gt', '>'], ['gte', '≥'], ['lt', '<'], ['lte', '≤'], ['null', '为空']];
  return [['eq', '='], ['neq', '≠'], ['like', '包含 LIKE'], ['not_like', '不包含'], ['in', '多值 IN'], ['null', '为空']];
}
function bldParamTypeHint(colName, op) {
  if (op === 'like' || op === 'not_like') return 'like';
  if (op === 'in') return 'list';
  if (bxIsNum(colName)) {
    const t = bxFieldTypeOf(colName);
    return /BOOL/.test(t) ? 'bool' : (/INT/.test(t) ? 'integer' : 'real');
  }
  if (bxIsTime(colName)) return 'datetime';
  return 'text';
}
function bldPlaceholderForType(pt) {
  return { text: '如 sensor.abc', like: '如 %客厅%', list: '如 a,b', integer: '如 1', real: '如 25.5',
    bool: '1/0', datetime: '2026-09-01 00:00:00', date: '2026-09-01', time: '21:00' }[pt] || '';
}

let BLD_RENDER_KEY = '';

function builderRender() {
  const root = document.getElementById('bldRoot');
  if (!root) return;
  // 尽量保留已在输入的值（再次渲染时）
  const hadPath = !!document.getElementById('bldPath');
  const st = hadPath ? bldState() : { path: '', desc: '', limit: 1000, enabled: 1 };
  let h = '';
  h += '<div class="eg-head">'
    + '<h3>🧩 查询构造器（可视化）' + (BLD_EDIT_PATH ? ' <span class="hint">编辑定义：<code>' + bxEsc(BLD_EDIT_PATH) + '</code></span>' : '') + '</h3>'
    + '<div class="eg-head-actions"><button class="btn-accent" onclick="builderNew()">🆕 新建定义</button></div>'
    + '</div>'
    + '<details class="eg-doc">'
    + '<summary>说明 · 发布流程与参数口径</summary>'
    + '<div class="hint" style="line-height:1.8">流程：<b>① 选表 → ② 配置动态参数（前端通过 URL 传值的过滤条件）→ ③ 排序/返回上限 → ④ 汇总信息 → ⑤ 试运行并发布</b>。'
    + '发布后用 <code>GET /api/ha_data_store/custom/{path}?key=xx&amp;参数=值</code> 调用；未传且未填默认值的可选参数会自动跳过该过滤。定义存 <code>custom_routes</code> 表，随数据库迁移。</div>'
    + '</details>';

  // 0 基本信息
  h += bldCard('⓪ 接口基本信息', '', ''
    + '<div class="form-grid" style="grid-template-columns:1fr 1fr 130px 100px;gap:8px;align-items:end">'
    + '<div><label>接口路径 route_path *</label><input id="bldPath" value="' + bxEsc(st.path) + '" placeholder="如 room_temp_history" style="font-family:monospace"></div>'
    + '<div><label>名称 / 描述</label><input id="bldDesc" value="' + bxEsc(st.desc) + '" placeholder="接口用途说明"></div>'
    + '<div><label>返回上限</label><input id="bldLimit" type="number" value="' + st.limit + '" min="1" max="2000"></div>'
    + '<label style="display:flex;gap:6px;align-items:center;cursor:pointer"><input type="checkbox" id="bldEnabled"' + (st.enabled ? ' checked' : '') + '> 启用发布</label>'
    + '</div>');

  // ① 数据表 + 输出字段
  h += bldCard('① 数据表与返回字段', '选择要查询的表；返回字段默认全部，也可按需勾选。',
    '<div class="form-grid"><div><label>数据表 *</label><select id="bldTable" onchange="bldOnTableChange()">' + bldTablesHtml() + '</select></div>'
    + '<div><label>返回字段（不勾选 = 返回全部）</label>'
    + '<div style="display:flex;flex-wrap:wrap;gap:4px 16px;border:1px solid var(--border);border-radius:6px;padding:8px;max-height:150px;overflow:auto;margin-top:6px" id="bldFieldsBox"></div></div></div>');

  // ② 动态参数
  h += bldCard('② 动态参数（运行时可传值的过滤条件）',
    '每行是一个“过滤条件 + 参数”：选择字段与比较方式后，值来源选<b>“前端传参”</b>即为动态参数（发布后前端用 <code>?参数名=值</code> 传入，未传且无默认值时该条件自动跳过）；选“固定值”则写死。',
    '<div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-bottom:8px">'
    + '<button class="btn-green" onclick="bldAddFilter(false)" style="font-size:12px">＋ 添加过滤/参数</button>'
    + '<button class="btn-green" onclick="bldAddTimeRange()" style="font-size:12px">＋ 时间段（起止）</button>'
    + '<label style="display:flex;gap:5px;align-items:center;font-size:12px;color:var(--text2)">时间字段'
    + '<select id="bldTimeColSel" style="min-width:130px;padding:4px 6px;font-size:12px;background:#0d1117;color:var(--text1);border:1px solid var(--border);border-radius:6px"></select></label>'
    + '</div>'
    + '<div style="font-size:11px;color:var(--text2);margin-bottom:6px">点「时间段」会用上面选中的<b>时间字段</b>生成一个 between 条件；列表已优先排时间/日期型字段。</div>'
    + '<div id="bldFiltRows"></div>'
    + '<div id="bldFiltEmpty" style="font-size:12px;color:var(--text2);padding:2px 0">（暂无过滤条件）</div>');

  // ③ 排序 / 上限
  h += bldCard('③ 排序', '返回条数上限在 ⓪ 基本信息中设置。', ''
    + '<div class="form-grid" style="grid-template-columns:1fr 110px;gap:8px;align-items:end">'
    + '<div><label>排序字段（可选）</label><select id="bldOrderCol">' + bldOptionHtml('', st.orderCol || '') + '</select></div>'
    + '<div><label>方向</label><select id="bldOrderDir"><option value="DESC"' + (st.orderDir === 'DESC' ? ' selected' : '') + '>降序</option><option value="ASC"' + (st.orderDir === 'ASC' ? ' selected' : '') + '>升序</option></select></div>'
    + '</div>');

  // ④ 汇总
  h += bldCard('④ 汇总信息（附加在返回结果中）', '勾选“总条数”后，接口会额外返回匹配总数；合计/平均等对数值字段生效。',
    '<div class="form-grid">'
    + '<div class="full" style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">'
    + '<label style="display:flex;gap:6px;align-items:center;cursor:pointer;margin:0"><input type="checkbox" id="bldSumCount" checked> 返回总条数 count</label>'
    + '<div style="display:flex;gap:6px;align-items:center"><span class="hint">数值汇总</span>'
    + '<button class="btn-green" onclick="bldAddAggRow()" style="font-size:12px;padding:4px 10px">＋ 添加</button></div>'
    + '</div>'
    + '<div class="full" id="bldAggRows"></div>'
    + '</div>');

  // ⑤ 试运行 / 发布
  h += bldCard('⑤ 试运行并发布', '动态参数的试运行值自动取自“默认值”，可在此临时覆盖后再执行。',
    '<div id="bldTestParams"></div>'
    + '<div class="form-actions" style="justify-content:flex-start;margin:8px 0">'
    + '<button class="btn-green" onclick="builderRunTest()" style="padding:7px 18px">▶ 试运行</button>'
    + '<button class="btn-green" onclick="builderSave()" style="padding:7px 20px">💾 发布保存</button>'
    + '<span style="font-size:12px;color:var(--text2)" id="bldStatus"></span></div>'
    + '<div style="margin-bottom:6px"><label>生成的 SQL（试运行后自动更新，只读）</label>'
    + '<textarea id="bldSqlPreview" readonly style="width:100%;height:56px;padding:6px;font-family:monospace;font-size:12px;background:#0d1117;color:var(--green);border:1px solid var(--border);border-radius:6px;resize:vertical;box-sizing:border-box;margin-top:4px"></textarea></div>'
    + '<div id="bldTestResult" style="max-height:280px;overflow:auto"></div>');

  root.innerHTML = h;
  // 数据表
  const tbl = document.getElementById('bldTable');
  if (tbl.value === '') tbl.value = st.table || '';
  // 输出字段
  bldRenderFields();
  // 已保存数据回填
  if (BLD_EDIT_PATH && st.qd) bldRestoreQd(st.qd);
  if (!tbl.value) bldOnTableChange();
}

function bldTablesHtml() {
  if (!BLD_CATALOG || !BLD_CATALOG.length) return '<option value="">（先加载目录…）</option>';
  let h = '<option value="">-- 选择数据表 --</option>';
  (BLD_CATALOG || []).forEach(function (g) {
    h += '<optgroup label="' + bxEsc(g.label || g.key) + '">';
    (g.tables || []).forEach(function (t) {
      h += '<option value="' + bxEsc(t.name) + '">' + bxEsc(t.name) + '（' + (t.count || 0) + ' 条）</option>';
    });
    h += '</optgroup>';
  });
  return h;
}

function bldCurrentTable() { const t = document.getElementById('bldTable'); return t ? t.value : ''; }

function bldSetColumns(table) {
  BLD_COLUMNS = [];
  BLD_COLS_INFO = {};
  if (!table) return;
  (BLD_CATALOG || []).forEach(function (g) {
    const t = (g.tables || []).find(function (x) { return x.name === table; });
    if (t) {
      BLD_COLUMNS = t.columns || [];
      (BLD_COLUMNS || []).forEach(function (c) { BLD_COLS_INFO[c.name] = c.type; });
    }
  });
}

function bldRenderFields() {
  const box = document.getElementById('bldFieldsBox');
  if (!box) return;
  box.innerHTML = '';
  if (!BLD_COLUMNS.length) { box.innerHTML = '<span style="font-size:12px;color:var(--text2)">请先选择数据表</span>'; return; }
  (BLD_COLUMNS || []).forEach(function (c) {
    const l = document.createElement('label');
    l.style.cssText = 'display:inline-flex;gap:5px;align-items:center;font-size:12px;cursor:pointer;white-space:nowrap';
    const chk = document.createElement('input');
    chk.type = 'checkbox';
    chk.className = 'bld-selcol';
    chk.value = c.name;
    chk.checked = false;
    l.appendChild(chk);
    l.appendChild(document.createTextNode(c.name + ' · ' + (c.type || '')));
    box.appendChild(l);
  });
}

function bldOnTableChange() {
  const tbl = bldCurrentTable();
  bldSetColumns(tbl);
  bldRenderFields();
  document.getElementById('bldFiltRows').innerHTML = '';
  bldFiltEmpty();
  // 排序字段重列
  const oc = document.getElementById('bldOrderCol');
  if (oc) oc.innerHTML = bldOptionHtml('', oc.value);
  // 重置聚合默认
  document.getElementById('bldAggRows').innerHTML = '';
  // 重建参数行里的字段下拉
  bldRefreshFilterFields();
  // 时间段“时间字段”下拉
  bldRefreshTimeColSel();
}

// 时间段所用的时间字段下拉：时间/日期型列优先并默认选中，否则全部列出让用户手动挑
function bldRefreshTimeColSel() {
  const sel = document.getElementById('bldTimeColSel');
  if (!sel) return;
  const cols = (BLD_COLUMNS || []);
  if (!cols.length) { sel.innerHTML = '<option value="">（无字段）</option>'; return; }
  const timeCols = cols.filter(function (c) { return bxIsTime(c.name); });
  const others = cols.filter(function (c) { return !bxIsTime(c.name); });
  const ordered = timeCols.concat(others);
  let h = '';
  ordered.forEach(function (c) {
    h += '<option value="' + bxEsc(c.name) + '">' + bxEsc(c.name) + (bxIsTime(c.name) ? '（时间/日期）' : '') + '</option>';
  });
  sel.innerHTML = h;
  // 默认选第一个时间型字段（无则第一个非 id 字段，允许用户再改）
  let prefer = timeCols.length ? timeCols[0].name
    : (others.find(function (c) { return c.name !== 'id'; }) || others[0] || {}).name;
  if (prefer) sel.value = prefer;
}

function bldFiltEmpty() {
  const box = document.getElementById('bldFiltRows');
  const e = document.getElementById('bldFiltEmpty');
  if (e) e.style.display = box && box.childElementCount ? 'none' : 'block';
}

function bldFilterBlockHtml() {
  return '<div class="frow" style="border:1px solid var(--border);border-radius:8px;padding:8px 10px;margin-bottom:8px;background:rgba(255,255,255,.015)">'
    + '<div class="bld-row" style="margin-bottom:6px">'
    + '<select class="f-field bld-sel" onchange="bldOnFiltFieldChange(this)"></select>'
    + '<select class="f-op bld-op" onchange="bldOnFiltOpChange(this)"></select>'
    + '<select class="f-src" style="flex:0 0 110px" onchange="bldOnFiltSrcChange(this)">'
    + '<option value="param">📥 前端传参（动态）</option><option value="fixed">🔒 固定值</option></select>'
    + '<button type="button" class="bld-del" onclick="bldDelFilter(this)" title="删除该条件" style="padding:3px 6px;font-size:12px;background:#c0392b;color:#fff;border:none;border-radius:5px;cursor:pointer">✕</button>'
    + '</div>'
    + '<div class="f-paramrow bld-row">'
    + '<input class="f-param bld-pn" placeholder="参数名(URL ?参数=) 如 entity_id" style="font-family:monospace" title="前端调用时 ?参数=值">'
    + '<input class="f-default bld-pd" placeholder="默认值(可空)" style="font-family:monospace">'
    + '<span class="b-between-sep" style="display:none;font-size:12px;color:var(--text2)">至</span>'
    + '<input class="f-param2 bld-pn" placeholder="止参数名" style="font-family:monospace;display:none" title="结束时间参数名（?止参数=值）">'
    + '<input class="f-default2 bld-pd" placeholder="默认止值" style="font-family:monospace;display:none">'
    + '<label class="bld-pr" style="display:flex;gap:4px;align-items:center;white-space:nowrap;font-size:12px;color:var(--text2)"><input type="checkbox" class="f-req"> 必填</label>'
    + '<input class="f-desc bld-ps" placeholder="说明（显示在调用页）">'
    + '</div>'
    + '<div class="f-fixedrow bld-row" style="display:none">'
    + '<input class="f-value bld-val2" placeholder="固定值（时间段用 起,止 分隔）">'
    + '</div></div>';
}

function bldOnFiltFieldChange(sel) {
  const row = sel.closest('.frow');
  bldFillOps(row);
  bldRefreshHints(row);
}
function bldOnFiltOpChange(sel) { bldRefreshHints(sel.closest('.frow')); }
function bldOnFiltSrcChange(sel) {
  const row = sel.closest('.frow');
  const isParam = sel.value === 'param';
  row.querySelector('.f-paramrow').style.display = isParam ? '' : 'none';
  row.querySelector('.f-fixedrow').style.display = isParam ? 'none' : '';
  bldRefreshHints(row);
}
function bldFillOps(row) {
  const field = row.querySelector('.f-field').value;
  const ops = bldOpsFor(field);
  const os = row.querySelector('.f-op');
  const cur = os.value;
  os.innerHTML = '';
  ops.forEach(function (o) {
    const op = document.createElement('option');
    op.value = o[0]; op.textContent = o[1];
    if (o[0] === cur || (!cur && o[0] === 'eq')) op.selected = true;
    os.appendChild(op);
  });
}
function bldRefreshHints(row) {
  const field = row.querySelector('.f-field').value;
  const op = row.querySelector('.f-op').value;
  const isParam = row.querySelector('.f-src').value === 'param';
  const isBetween = op === 'between';
  const paramInput = row.querySelector('.f-param');
  if (!field) return;
  // 自动补参数名（以字段名为基础）
  if (!paramInput.value) paramInput.value = field;
  // 时间段：自动给出起/止两个参数名（start_time -> end_time）
  if (isBetween) {
    const p1 = (paramInput.value || '').trim();
    const p2i = row.querySelector('.f-param2');
    if (!p2i.value) {
      if (p1 === 'start_time') p2i.value = 'end_time';
      else if (/^(from|begin|start|_from|_start)$/i.test(p1)) p2i.value = p1 + '_end';
      else if (/_from$/.test(p1)) p2i.value = p1.replace(/_from$/, '_to');
      else if (/_start$/.test(p1)) p2i.value = p1.replace(/_start$/, '_end');
      else p2i.value = p1 + '_to';
    }
  }
  const ph = bldPlaceholderForType(bldParamTypeHint(field, op));
  row.querySelector('.f-default').placeholder = isBetween ? '起始默认值 ' + ph : '默认值 ' + ph + '（空=无）';
  row.querySelector('.f-default2').placeholder = '结束默认值 ' + ph;
  row.querySelector('.f-value').placeholder = isBetween ? '固定值（起,止 逗号分隔）' : '固定值（' + ph + '；IN 用逗号分隔）';
  row.querySelector('.f-param').placeholder = isBetween ? '起始参数名（URL ?起参数=）' : '参数名(URL ?参数=) 如 ' + field;
  // 时间段 + 前端传参 → 显示止参数/止默认值
  const showPair = isBetween && isParam;
  row.querySelector('.b-between-sep').style.display = showPair ? '' : 'none';
  row.querySelector('.f-param2').style.display = showPair ? '' : 'none';
  row.querySelector('.f-default2').style.display = showPair ? '' : 'none';
  row.querySelector('.f-desc').placeholder = isBetween ? '说明（显示在调用页）' : '说明（显示在调用页）';
}

function bldAddFilter(pre) {
  pre = pre || {};
  const box = document.getElementById('bldFiltRows');
  if (!box) return;
  const tmp = document.createElement('div');
  tmp.innerHTML = bldFilterBlockHtml();
  const row = tmp.firstChild;
  const fieldSel = row.querySelector('.f-field');
  const firstCol = pre.field || bxFirstCol(function () { return true; });
  fieldSel.innerHTML = bldFieldOptions(firstCol);
  if (firstCol) fieldSel.value = firstCol;
  bldFillOps(row);
  if (pre.op) row.querySelector('.f-op').value = pre.op;
  if (pre.src === 'fixed') row.querySelector('.f-src').value = 'fixed';
  bldOnFiltSrcChange(row.querySelector('.f-src'));
  const param = row.querySelector('.f-param');
  if (pre.param) param.value = pre.param;
  if (pre.default !== undefined) row.querySelector('.f-default').value = pre.default;
  if (pre.param2) row.querySelector('.f-param2').value = pre.param2;
  if (pre.default2 !== undefined) row.querySelector('.f-default2').value = pre.default2;
  if (pre.value) row.querySelector('.f-value').value = pre.value;
  if (pre.required) row.querySelector('.f-req').checked = true;
  if (pre.desc) row.querySelector('.f-desc').value = pre.desc;
  box.appendChild(row);
  bldFiltEmpty();
  bldRefreshHints(row);
  bldRefreshTestParams();
  return row;
}
function bldDelFilter(btn) {
  const row = btn.closest('.frow');
  if (row) row.remove();
  bldFiltEmpty();
  bldRefreshTestParams();
}
function bldRefreshFilterFields() {
  const rows = document.querySelectorAll('#bldFiltRows .frow');
  rows.forEach(function (r) {
    const cur = r.querySelector('.f-field').value;
    r.querySelector('.f-field').innerHTML = bldFieldOptions('');
    r.querySelector('.f-field').value = cur;
    bldFillOps(r);
  });
}

async function bldAddTimeRange() {
  const box = document.getElementById('bldFiltRows');
  if (!box) return;
  const cols = (BLD_COLUMNS || []);
  // 优先用“时间字段”下拉的选择
  const sel = document.getElementById('bldTimeColSel');
  let col = sel && sel.value ? sel.value : '';
  const timeAuto = bxFirstCol(bxIsTime);
  if (!col) col = timeAuto;
  if (!col) {
    bldErr('无法确定时间字段：请在 ② 顶部的“时间字段”下拉里手动选择后再点「＋ 时间段」');
    return;
  }
  if (!cols.some(function (c) { return c.name === col; })) {
    bldErr('所选时间字段「' + col + '」不存在，请重新选择');
    return;
  }
  const isTime = bxIsTime(col);
  if (!isTime) {
    if (!await HdsDialog.confirm('「' + col + '」看起来不是时间/日期字段，仍要用它做时间段条件吗？')) return;
  }
  // 若已存在同列的时间段/起止条件则不重复添加
  let dup = false;
  document.querySelectorAll('#bldFiltRows .frow').forEach(function (r) {
    const f = r.querySelector('.f-field').value;
    const op = r.querySelector('.f-op').value;
    const p1 = (r.querySelector('.f-param').value || '').trim();
    if (f === col && (op === 'between' || p1 === 'start_time' || p1 === 'start_' + col)) dup = true;
  });
  if (dup) { bldOk('该表已有「' + col + '」时间段条件，可直接修改'); return; }
  // 单行「时间段」：BETWEEN 起始参数 ~ 结束参数
  bldAddFilter({ field: col, op: 'between', src: 'param', param: 'start_time', param2: 'end_time', default: '', default2: '', desc: (isTime ? '时间范围' : '[' + col + '] 时间范围'), required: false });
  bldOk('已添加「' + col + ' 时间段」条件：调用 ?start_time=…&end_time=…（两参数均可选，缺省则跳过该边界）');
}

// ---------- 试运行参数 ----------
function bldRefreshTestParams() {
  const box = document.getElementById('bldTestParams');
  if (!box) return;
  const list = [];
  document.querySelectorAll('#bldFiltRows .frow').forEach(function (r) {
    if (r.querySelector('.f-src').value !== 'param') return;
    const field = r.querySelector('.f-field').value;
    const op = r.querySelector('.f-op').value;
    const ptype = bldParamTypeHint(field, op);
    const p = (r.querySelector('.f-param').value || '').trim();
    if (p && !list.find(function (x) { return x.name === p; })) list.push({ name: p, type: ptype });
    if (op === 'between') {
      const p2 = (r.querySelector('.f-param2').value || '').trim();
      if (p2 && !list.find(function (x) { return x.name === p2; })) list.push({ name: p2, type: ptype });
    }
  });
  if (!list.length) { box.innerHTML = '<div style="font-size:12px;color:var(--text2)">（无动态参数，试运行时将直接执行固定条件）</div>'; return; }
  let h = '<label style="font-size:12px">试运行参数值（默认取各参数的默认值）：</label>';
  h += '<div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:6px">';
  list.forEach(function (p) {
    h += '<div style="flex:0 1 220px"><label style="font-size:11px;color:var(--text2)">' + bxEsc(p.name) + ' (' + bxEsc(p.type) + ')</label>'
      + '<input class="tp' + ' bld-val2" data-name="' + bxEsc(p.name) + '" placeholder="' + bxEsc(bldPlaceholderForType(p.type)) + '" style="width:100%;padding:5px;font-size:12px;background:#0d1117;color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box"></div>';
  });
  h += '</div>';
  box.innerHTML = h;
}

// ---------- 聚合汇总行 ----------
function bldAddAggRow(pre) {
  pre = pre || {};
  const box = document.getElementById('bldAggRows');
  if (!box) return;
  const tmp = document.createElement('div');
  tmp.innerHTML = '<div class="bld-row form-grid" style="grid-template-columns:1fr 160px 34px;gap:8px;align-items:end;margin-bottom:8px">'
    + '<div><label>数值字段</label><select class="a-col">' + bldAggColOptions(pre.col) + '</select></div>'
    + '<div><label>汇总方式</label><select class="a-agg">'
    + aggHtml(pre.agg)
    + '</select></div>'
    + '<button type="button" class="btn-del" onclick="bldDelAgg(this)" title="删除此汇总">✕</button></div>';
  box.appendChild(tmp.firstChild);
}
function aggHtml(cur) {
  const defs = [['sum', '合计'], ['avg', '平均'], ['max', '最大'], ['min', '最小'], ['count', '条数']];
  return defs.map(function (d) { return '<option value="' + d[0] + '"' + (d[0] === cur ? ' selected' : '') + '>' + d[1] + '</option>'; }).join('');
}
function bldAggColOptions(cur) {
  let h = '<option value="">-- 数值字段 --</option>';
  (BLD_COLUMNS || []).forEach(function (c) {
    if (bxIsNum(c.name)) {
      h += '<option value="' + bxEsc(c.name) + '"' + (c.name === cur ? ' selected' : '') + '>' + bxEsc(c.name) + '</option>';
    }
  });
  return h;
}
function bldDelAgg(btn) { const row = btn.closest('.bld-row'); if (row) row.remove(); }

// ---------- 收集 ----------
function bldCollect() {
  const st = bldState();
  const table = bldCurrentTable();
  if (!table) { bldErr('请先在 ① 选择数据表'); return null; }
  const qd = { rev: 2, table: table, select: [], filters: [], order: null, limit: st.limit, summary: { count: true, aggs: [] } };
  // 输出字段
  const selCols = [];
  document.querySelectorAll('#bldFieldsBox input[type=checkbox]:checked').forEach(function (c) { selCols.push(c.value); });
  qd.select = selCols;
  // filters
  let ok = true;
  document.querySelectorAll('#bldFiltRows .frow').forEach(function (r) {
    const field = r.querySelector('.f-field').value;
    const op = r.querySelector('.f-op').value;
    if (!field) return;
    const isParam = r.querySelector('.f-src').value === 'param';
    const param = (r.querySelector('.f-param').value || '').trim();
    const defaultVal = r.querySelector('.f-default').value;
    const required = r.querySelector('.f-req').checked;
    const desc = r.querySelector('.f-desc').value;
    const control = bldParamTypeHint(field, op);
    const f = { column: field, op: op, control: control };
    if (isParam) {
      if (!param) { bldErr('字段 ' + field + ' 缺少参数名'); ok = false; return; }
      f.fixed = false; f.param = param;
      if (op === 'between') {
        const param2 = (r.querySelector('.f-param2').value || '').trim();
        if (!param2) { bldErr('字段 ' + field + ' 的时间段条件缺少“止参数名”'); ok = false; return; }
        f.param2 = param2;
        f.default2 = r.querySelector('.f-default2').value;
      }
      f.default = defaultVal; f.required = required; f.desc = desc;
      qd.filters.push(f);
    } else {
      f.fixed = true; f.value = r.querySelector('.f-value').value;
      qd.filters.push(f);
    }
  });
  if (!ok) return null;
  // order
  const oc = document.getElementById('bldOrderCol');
  if (oc && oc.value) qd.order = { column: oc.value, dir: document.getElementById('bldOrderDir').value };
  // summary
  qd.summary.count = !!document.getElementById('bldSumCount').checked;
  document.querySelectorAll('#bldAggRows .bld-row').forEach(function (r) {
    const col = r.querySelector('.a-col').value;
    const agg = r.querySelector('.a-agg').value;
    if (col) qd.summary.aggs.push({ column: col, agg: agg });
  });
  return qd;
}

function bldTestValues() {
  const v = {};
  document.querySelectorAll('#bldTestParams input.tp').forEach(function (inp) {
    if (inp.value !== '') v[inp.getAttribute('data-name')] = inp.value;
  });
  return v;
}

// ---------- 试运行 ----------
async function builderRunTest() {
  const qd = bldCollect();
  if (!qd) return;
  const statusEl = document.getElementById('bldStatus');
  if (statusEl) statusEl.textContent = '试运行中…';
  try {
    const resp = await fetch(TEST_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query_def: qd, params: bldTestValues() }),
    });
    const json = await resp.json();
    if (!json.success) { bldErr('试运行失败：' + (json.error || '')); if (statusEl) statusEl.textContent = ''; return; }
    document.getElementById('bldSqlPreview').value = json.sql || '';
    const out = document.getElementById('bldTestResult');
    const cols = json.columns || [];
    const rows = json.rows || [];
    let summaryTxt = '共返回 ' + rows.length + ' 行';
    if (json.count !== null && json.count !== undefined) summaryTxt += '，匹配总数 ' + json.count;
    if (json.aggs) { Object.keys(json.aggs).forEach(function (k) { if (json.aggs[k] !== null) summaryTxt += '，' + k + '=' + json.aggs[k]; }); }
    var summaryHtml = escHtml(summaryTxt);
    if (!cols.length) { out.innerHTML = '<div class="empty">（无返回列）</div><div style="font-size:12px;color:var(--text2)">' + summaryHtml + '</div>'; }
    else {
      let h = '<div class="table-wrap" style="max-height:240px;overflow:auto"><table><thead><tr>';
      cols.forEach(function (c) { h += '<th>' + bxEsc(String(c)) + '</th>'; });
      h += '</tr></thead><tbody>';
      rows.slice(0, 200).forEach(function (r) {
        h += '<tr>';
        cols.forEach(function (c) { h += '<td style="font-size:12px">' + bxEsc(r[c] === null || r[c] === undefined ? '' : String(r[c])) + '</td>'; });
        h += '</tr>';
      });
      h += '</tbody></table></div>';
      h += '<div style="font-size:12px;color:var(--text2);margin-top:4px">' + summaryHtml + '</div>';
      out.innerHTML = h;
    }
    bldOk('试运行成功：' + summaryTxt);
    if (statusEl) statusEl.textContent = '';
  } catch (e) { bldErr('试运行请求失败：' + e); if (statusEl) statusEl.textContent = ''; }
}

// ---------- 保存 ----------
async function builderSave() {
  const qd = bldCollect();
  if (!qd) return;
  const st = bldState();
  if (!st.path) { bldErr('请填写接口路径 route_path'); return; }
  if (!/^[A-Za-z0-9_\-]{1,64}$/.test(st.path)) { bldErr('route_path 只能含字母/数字/下划线/中划线，长度≤64'); return; }
  try {
    const resp = await fetch(ROUTES_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        route_path: st.path,
        description: st.desc,
        source: 'builder',
        enabled: st.enabled,
        max_rows: st.limit,
        query_def: qd,
      }),
    });
    const json = await resp.json();
    if (!json.success) { bldErr('保存失败：' + (json.error || '')); return; }
    BLD_EDIT_PATH = st.path;
    bldOk('已发布：GET /api/ha_data_store/custom/' + st.path + '?key=你的Key' + (qd.filters.length ? '&' + qd.filters.map(function (f) { return f.param || ''; }).filter(Boolean).join('=&') + '=' : ''));
    loadCustomRoutes();
    if (typeof loadCustomRoutesIntoApi === 'function') loadCustomRoutesIntoApi();
  } catch (e) { bldErr('保存请求失败：' + e); }
}

// ============================================================
//  接口管理（新接口）— ext 模块
//  新增/修改/启停接口即时生效，无需重启 HA（改 .py 仍需重启）
// ============================================================
const EXT_API = '/api/ha_data_store/ext_manage';
const EXT_API_DELETE = '/api/ha_data_store/ext_manage/delete';
const EXT_API_TEST = '/api/ha_data_store/ext_manage/test';

function extTabOpen() { extLoadList(); }

function _setExtToggle(text) {
  const b = document.getElementById('extCreateToggle');
  if (b) b.textContent = text;
}

function extNewForm() {
  const wrap = document.getElementById('extFormWrap');
  // 再次点击「➕ 新建接口」时收起表单（与其它模块一致）
  if (wrap && wrap.style.display !== 'none') {
    extCancelForm();
    return;
  }
  document.getElementById('extName').value = '';
  document.getElementById('extName').disabled = false;
  document.getElementById('extTitle').value = '';
  document.getElementById('extDesc').value = '';
  document.getElementById('extMaxRows').value = 1000;
  document.getElementById('extQueryDef').value = '';
  document.getElementById('extParamsWrap').innerHTML = '';
  document.getElementById('extTestResult').style.display = 'none';
  wrap.style.display = '';
  _setExtToggle('✕ 收起添加');
  document.getElementById('extFormStatus').textContent = '';
}
function extCancelForm() {
  document.getElementById('extFormWrap').style.display = 'none';
  _setExtToggle('➕ 新建接口');
  document.getElementById('extFormStatus').textContent = '';
}
function extStatus(msg, ok) {
  const el = document.getElementById('extFormStatus');
  if (el) { el.textContent = msg; el.style.color = ok ? 'var(--green)' : 'var(--red)'; }
}
function extListStatus(msg) {
  const el = document.getElementById('extListStatus');
  if (el) el.textContent = msg;
}

// 当前表单中的定义（解析失败返回 null）
function extCurrentDef() {
  const raw = document.getElementById('extQueryDef').value.trim();
  if (!raw) { extStatus('请填写接口定义 query_def', false); return null; }
  try {
    const qd = JSON.parse(raw);
    if (!qd || typeof qd !== 'object') throw new Error('定义必须是 JSON 对象');
    return qd;
  } catch (e) {
    extStatus('query_def 不是合法 JSON：' + e.message, false);
    return null;
  }
}

async function extSave() {
  const name = document.getElementById('extName').value.trim();
  if (!name) { extStatus('请填写接口名 name', false); return; }
  if (!/^[A-Za-z][A-Za-z0-9_\-]{0,63}$/.test(name)) {
    extStatus('name 需字母开头，仅含字母/数字/下划线/中划线，长度≤64', false); return;
  }
  const qd = extCurrentDef();
  if (!qd) return;
  const payload = {
    name: name,
    title: document.getElementById('extTitle').value.trim(),
    description: document.getElementById('extDesc').value.trim(),
    max_rows: parseInt(document.getElementById('extMaxRows').value || '1000', 10),
    query_def: qd,
  };
  try {
    const resp = await fetch(EXT_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const json = await resp.json();
    if (!json.success) { extStatus('保存失败：' + (json.error || ''), false); return; }
    extStatus('已保存并立即生效：/api/ha_data_store/ext/' + name, true);
    extLoadList();
    if (typeof extLoadIntoApi === 'function') extLoadIntoApi();
  } catch (e) { extStatus('保存请求失败：' + e, false); }
}

// 试运行：按定义中的动态参数渲染输入框，执行后展示结果
function extRenderParams(qd) {
  const wrap = document.getElementById('extParamsWrap');
  if (!wrap) return;
  wrap.innerHTML = '';
  const filters = (qd && qd.filters) ? qd.filters : [];
  // 从 filters 推导动态参数（与后端 _bv2_param_schema 同口径）：
  // 跳过 fixed；op=between 额外产生一个 "_to" 参数
  const dyn = [];
  filters.forEach(function (f) {
    if (!f || f.fixed) return;
    const param = String(f.param || '').trim();
    if (!param) return;
    const base = String(f.desc || f.column || param);
    dyn.push({ name: param, desc: base, def: f.default || '' });
    if (String(f.op || '').toLowerCase() === 'between') {
      dyn.push({ name: String(f.param2 || (param + '_to')), desc: base + ' 止', def: f.default2 || '' });
    }
  });
  if (!dyn.length) { wrap.innerHTML = '<div style="font-size:12px;color:var(--text2)">（该接口无动态参数）</div>'; return; }
  let html = '<label>试运行参数</label><div style="display:flex;gap:8px;flex-wrap:wrap">';
  dyn.forEach(function (p) {
    html += '<div style="min-width:150px"><label style="font-size:11px">' + escHtml(p.desc)
         + '（' + escHtml(p.name) + '）</label>'
         + '<input type="text" class="ext-param" data-param="' + escAttr(p.name) + '" value="' + escAttr(p.def || '') + '" '
         + 'style="width:100%;padding:5px;font-size:12px;background:#0d1117;color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box"></div>';
  });
  html += '</div>';
  wrap.innerHTML = html;
}

async function extTest() {
  const qd = extCurrentDef();
  if (!qd) return;
  extRenderParams(qd);
  const values = {};
  document.querySelectorAll('#extParamsWrap .ext-param').forEach(function (inp) {
    const k = inp.getAttribute('data-param');
    const v = (inp.value || '').trim();
    if (k && v !== '') values[k] = v;
  });
  const box = document.getElementById('extTestResult');
  box.style.display = '';
  box.innerHTML = '<div class="loading">试运行中...</div>';
  try {
    const resp = await fetch(EXT_API_TEST, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query_def: qd, values: values, max_rows: 50 }),
    });
    const json = await resp.json();
    if (!json.success) { box.innerHTML = '<div class="empty">试运行失败：' + escHtml(json.error || '') + '</div>'; return; }
    const cols = json.columns || [];
    const rows = json.rows || [];
    let h = '<div style="font-size:12px;color:var(--text2);margin-bottom:6px">返回 ' + (json.count != null ? json.count : rows.length) + ' 行</div>';
    if (json.sql) {
      h += '<div style="font-size:11px;color:var(--text2);margin-bottom:6px;word-break:break-all"><b>SQL：</b>' + escHtml(json.sql) + '</div>';
    }
    if (!rows.length) { h += '<div class="empty">无数据</div>'; }
    else {
      h += '<div style="overflow:auto;max-height:260px;border:1px solid var(--border);border-radius:6px"><table style="width:100%;border-collapse:collapse;font-size:12px">';
      h += '<tr>' + cols.map(function (c) { return '<th style="padding:4px 6px;border-bottom:1px solid var(--border);text-align:left">' + escHtml(c) + '</th>'; }).join('') + '</tr>';
      rows.slice(0, 50).forEach(function (r) {
        h += '<tr>' + cols.map(function (c) { return '<td style="padding:4px 6px;border-bottom:1px solid var(--border)">' + escHtml(r[c]) + '</td>'; }).join('') + '</tr>';
      });
      h += '</table></div>';
    }
    box.innerHTML = h;
  } catch (e) {
    box.innerHTML = '<div class="empty">试运行请求失败：' + escHtml(e) + '</div>';
  }
}

async function extToggle(name, enabled) {
  try {
    const resp = await fetch(EXT_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name, enabled: enabled ? 1 : 0 }),
    });
    const json = await resp.json();
    if (!json.success) { HdsDialog.alert('操作失败：' + (json.error || '')); return; }
    extLoadList();
    if (typeof extLoadIntoApi === 'function') extLoadIntoApi();
  } catch (e) { HdsDialog.alert('操作请求失败：' + e); }
}

async function extDelete(name) {
  if (!await HdsDialog.confirm('确定删除接口「' + name + '」？此操作不可恢复。')) return;
  try {
    const resp = await fetch(EXT_API_DELETE, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name }),
    });
    const json = await resp.json();
    if (!json.success) { HdsDialog.alert('删除失败：' + (json.error || '')); return; }
    extLoadList();
    if (typeof extLoadIntoApi === 'function') extLoadIntoApi();
  } catch (e) { HdsDialog.alert('删除请求失败：' + e); }
}

async function extEdit(name) {
  try {
    const resp = await fetch(EXT_API);
    const json = await resp.json();
    if (!json.success) { HdsDialog.alert('读取失败：' + (json.error || '')); return; }
    const list = json.data || [];
    const ep = list.find(function (x) { return x.name === name; });
    if (!ep) { HdsDialog.alert('接口不存在：' + name); return; }
    extNewForm();
    document.getElementById('extName').value = ep.name || '';
    document.getElementById('extName').disabled = true;   // 名称为主键，编辑时不可改
    document.getElementById('extTitle').value = ep.title || '';
    document.getElementById('extDesc').value = ep.description || '';
    document.getElementById('extMaxRows').value = ep.max_rows || 1000;
    // 列表接口已返回 query_def 原文（JSON 字符串）
    let qdText = ep.query_def || '';
    try {
      if (qdText) qdText = JSON.stringify(JSON.parse(qdText), null, 2);
    } catch (e) { /* 保持原样 */ }
    document.getElementById('extQueryDef').value = qdText;
    document.getElementById('extFormWrap').style.display = '';
    _setExtToggle('✕ 收起添加');
    extStatus('编辑接口「' + name + '」，保存后立即生效', true);
  } catch (e) { HdsDialog.alert('读取接口失败：' + e); }
}

// 把「实体→网络」的读 / 控制地址填充到「API 地址生成器」的查询类型下拉（push 分组）。
// 每个已配置目标生成 1~2 个选项（有 control_token 才有控制项），选中后地址里直接带真实 token。
// 会尽量保留当前选中项，因此可以安全地反复刷新。
async function pushLoadIntoApi() {
  const group = document.getElementById('apiPushGroup');
  if (!group) return;
  const prev = document.getElementById('apiQueryType').value;
  try {
    const json = await HdsBoot.fetchJSON(PUSH_API);
    const list = (json && json.success) ? (json.data || []) : [];
    window.__pushCache = list;
    group.innerHTML = '';
    if (!list.length) {
      group.innerHTML = '<option value="" disabled>暂无「实体→网络」配置</option>';
      return;
    }
    list.forEach(function (t) {
      const label = t.entity_id +
        (t.name && t.name !== t.entity_id ? '（' + t.name + '）' : '');
      if (t.push_token) {
        const opt = document.createElement('option');
        opt.value = 'push:data:' + t.id;
        opt.textContent = '📥 读数据 · ' + label;
        group.appendChild(opt);
      }
      if (t.control_token) {
        const opt = document.createElement('option');
        opt.value = 'push:control:' + t.id;
        opt.textContent = '🎛 控制 · ' + label + (t.control_enabled ? '' : '（未开启控制）');
        group.appendChild(opt);
      }
    });
    if (!group.children.length) {
      group.innerHTML = '<option value="" disabled>没有可用的 token</option>';
    }
  } catch (e) {
    group.innerHTML = '<option value="" disabled>加载失败</option>';
    return;
  }
  // 保留原选中项（若仍存在）
  if (prev && prev.indexOf('push:') === 0) {
    document.getElementById('apiQueryType').value = prev;
    if (document.getElementById('apiQueryType').value !== prev) {
      // 选中项已不存在（配置被删/停用），回到默认
      document.getElementById('apiQueryType').selectedIndex = 0;
      onApiTypeChange();
    } else {
      generateApiUrl();
    }
  }
}

// 渲染「实体→网络」调用方式：curl 示例 + 放行条件 + 当前授权动作
function renderPushApiHint(kind, target, url) {
  const wrap = document.getElementById('apiPushHintWrap');
  const box = document.getElementById('apiPushHint');
  if (!wrap || !box) return;
  wrap.style.display = 'block';

  if (!target || !url) {
    box.innerHTML = '<div class="hint" style="margin:0">未找到该配置（可能已被删除或停用），'
      + '请刷新页面后重试。</div>';
    return;
  }

  let html = '<div class="hint" style="margin:0 0 8px">实体 <code>' + escHtml(target.entity_id) + '</code>'
    + (target.name && target.name !== target.entity_id ? '（' + escHtml(target.name) + '）' : '')
    + ' ｜ 配置 #' + target.id
    + ' ｜ 类型 <b>' + (kind === 'control' ? '控制（POST）' : '只读（GET）') + '</b></div>';

  if (kind === 'data') {
    html += '<div class="push-guide-code">curl "' + escHtml(url) + '"</div>';
    html += '<div class="hint" style="margin-top:8px">GET 即可取数，返回内容取决于该配置的'
      + '「返回数据范围」（完整 / 紧凑 / 自选字段）。'
      + '鉴权为 <b>token + 全局 API Key</b> 双凭证：请把 <code>&lt;你的key&gt;</code> 替换为自己配置好权限的 API Key；'
      + '受 HA 开关「API 访问」控制。</div>';
  } else {
    const acts = Array.isArray(target.allowed_actions) ? target.allowed_actions : [];
    const isAll = acts.indexOf('*') >= 0;
    const sample = isAll ? 'turn_on' : (acts[0] || 'turn_on');
    html += '<div class="push-guide-code">curl -X POST "'
      + escHtml(url) + '" \\\n  -H "Content-Type: application/json" \\\n'
      + "  -d '{\"action\":\"" + escHtml(sample) + "\",\"params\":{}}'</div>";
    html += '<div class="hint" style="margin-top:8px">控制接口<b>只接受 POST</b>'
      + '（GET 会被浏览器预取/日志重放触发，故刻意不支持）。当前授权动作：'
      + (isAll
        ? '<b>全部</b>'
        : (acts.length
          ? acts.map(function (a) { return '<code>' + escHtml(a) + '</code>'; }).join(' ')
          : '<b style="color:#e6a23c">无 —— 该 token 不能控制任何动作</b>'))
      + '</div>';
    if (!target.control_enabled) {
      html += '<div class="hint" style="margin:8px 0 0;color:#e6a23c">⚠ 该配置当前'
        + '<b>未开启控制</b>，此地址会返回 404。请到「系统配置 → 🌐 实体→网络」勾选「启用控制」。</div>';
    }
    html += '<div class="hint" style="margin:8px 0 0">还需 HA 开关「<b>实体网络控制</b>」处于打开状态，'
      + '否则一律 403。可先拉能力清单确认可用动作与参数：</div>';
    html += '<div class="push-guide-code" style="margin-top:6px">curl "' + escHtml(BASE_PATH)
      + '/api/ha_data_store/push_capabilities/' + escHtml(target.control_token || '')
      + '?key=<你的key>"</div>';
  }
  box.innerHTML = html;
}

// 把新接口填充到「API 地址生成器」的查询类型下拉（ext 分组）
async function extLoadIntoApi() {
  const group = document.getElementById('apiExtGroup');
  if (!group) return;
  try {
    const json = await HdsBoot.fetchJSON(EXT_API);
    const list = (json && json.success) ? (json.data || []) : [];
    window.__extCache = list;
    group.innerHTML = '';
    const enabled = list.filter(function (x) { return x.enabled; });
    if (!enabled.length) {
      group.innerHTML = '<option value="" disabled>暂无新接口</option>';
      return;
    }
    enabled.forEach(function (ep) {
      const opt = document.createElement('option');
      opt.value = 'ext:' + ep.name;
      opt.textContent = '🧩 ' + (ep.title || ep.description || ep.name);
      group.appendChild(opt);
    });
    // 免重启接口增删/启停后，统一接口目录也需刷新（cascader 与权限矩阵共用）
    if (window.HdsRequest) window.HdsRequest.clear();
    if (typeof loadApiCatalog === 'function') loadApiCatalog();
  } catch (e) { /* 忽略 */ }
}

// ---------- 通讯数据查询（comm:*）：参数规格 + 动态渲染 ----------
// 页面对应的**服务端接口版本**：与 comm.py 的 COMM_API_VERSION 对应。
//   comm 接口每个响应都会带 api_version，这里拿回来跟期望值比 ——
//   不一致基本就是"接口更新了但 Home Assistant 没重启"，比人肉排查省事。
//   comm.py 改了接口行为时，把它和 COMM_API_VERSION 一起改。
const COMM_VIEWER_EXPECTED_VERSION = '1.4.0';

// 与后端 comm.py 的过滤/统计参数保持一致
const COMM_TYPE_HINTS = {
  records: '明细列表：返回符合条件的通讯记录，支持排序、分页与内容截断。',
  daily_regions: '每日通讯与地点（与足迹 daily_regions 同形）：按日期返回每日通讯指标与地点分层。'
    + 'start / end 为 YYYY-MM-DD 闭区间（可留空=全部）；level=province|city|district（默认 city）；'
    + 'fill=1 补齐空缺日期。每项含 date + count/traffic_mb/sms_count/wechat_count/call_count/'
    + 'call_duration_sec/cost + regions[]（按省市县分层）。',
  city_drilldown: '通讯逐级下钻（与足迹 city_drilldown 同形）：全部→年→月→日→小时。'
    + 'scope=all/year/month/day + value（year=YYYY；month=YYYY-MM；day=YYYY-MM-DD）；'
    + 'level=province|city|district（默认 city）；fill=1 补齐空桶。'
    + '每个桶含 period + count/traffic_mb/sms_count/wechat_count/call_count/'
    + 'call_duration_sec/cost + regions[]（按省市县分层）。',
  chat: '聊天记录：以**对端**为中心的一整段对话（含正文）。必须填「对方号码 party_numbers」或「对方姓名 party_names」；'
    + '一次返回合计 / 分渠道 / 分消息类型 / 分天 —— 做「聊天窗口」只要这一个请求。'
    + '默认时间正序（对话从上往下读，可改 order=desc）；'
    + '起止时间 start / end 支持到时分秒，end 是**包含**语义（优先级 start/end > date > month > year）。'
    + '**mode** 决定回什么：both（默认，汇总 + 明细）/ detail（**只要逐条聊天内容**）/ summary（只要汇总）。'
    + '只想要一条条聊天记录，用下面的「聊天记录明细」入口更直接（它把 mode 固定成 detail，'
    + '响应里没有 by_* 那些汇总块，rows 就是本体）。'
    + '**empty_content**（默认 1）控制「内容（content）为空的记录是否显示」：传 0 只留有正文的 —— '
    + '语音 / 短信的绝大多数没有正文，看聊天内容时它们只是噪音。注意它作用在**共用条件**上，'
    + '所以汇总（total / by_*）会跟着一起收窄。',
  dates: '哪些日期有数据：按月/年或自定义区间，返回每天的条数、时长、金额、流量与联系人数（可用于日历打点）。'
    + '注意它只返回**有数据的那几天**；要完整月份的格子（缺的天补 0）用 calendar。',
  months: '哪些年月有数据：不填任何条件就是**全库**，返回这段数据横跨的年月清单。'
    + '返回里 **months** 是纯清单（`["2019-08", "2019-09", …]`）—— 只要"哪些年月"直接取它；'
    + '**years** 是按年归拢（每年带自己的月份数组与合计），**rows** 是每月一行'
    + '（count / duration / cost / traffic_usage / party_count / active_days），'
    + '另有 span（首末年月）与 total_records。按 order 排序（默认 asc）。'
    + '过滤条件与 dates 完全一致 —— 想查"某人哪些年月有数据"，叠加 party_numbers / party_names 即可。'
    + '用途：前端可以拿它把月份选择器的范围收敛到真的有数据的那一段。',
  calendar: '活跃日历：某个月**每一天**的汇总，**缺的天补 0**（dates 只给有数据的天，画日历需要完整格子）。'
    + '填「指定月份 month」（如 2025-09）+「对方号码 / 姓名」即可，也可用 start 推断月份。'
    + '每行含 date / day / weekday / weekday_sun0 / has_data / 条数 / 时长 / 金额 / 流量 / 联系人数；'
    + '顶层附 first_weekday（该月 1 号是周几，0=周日）、active_days、rest_days 与月度合计 total。',
  stale: '失联名单：**超过 N 天没联系**的联系人，按失联天数从久到近。'
    + 'days=阈值天数（默认 30）；min_count=历史最少条数（默认 1，用来滤掉只出现过一次的陌生号）；'
    + 'by=days（默认，按失联天数）| count | duration。'
    + '每行含 party_number / party_name / last_time / **days_since_last** / count / duration / cost / first_time。'
    + '注意：它排的是"最久没联系的人"，和 parties（最常联系的人）正好互补。',
  duration_dist: '通话时长分布：按**时长**分桶，给直方图用 —— 一眼看出是"多而短"还是"少而长"。'
    + 'buckets=自定义边界（逗号分隔的秒数，默认 10,60,300,1800,7200 → '
    + '<10秒 / 10秒-1分 / 1-5分 / 5-30分 / 30分-2小时 / ≥2小时）；'
    + 'only_positive=1（默认）时只统计 duration>0 的记录 —— 短信 / 微信的时长恒为 0，'
    + '不排掉会全落进第一个桶。每行含 key（人话标签）/ min / max / count / duration / cost / **pct**。',
  new_peers: '新联系人：**全库首次联系时间**落在指定范围内的号码（判据是 MIN(time) 在范围内，'
    + '而不是"范围内有记录"—— 后者会把老朋友也算进来）。必须给时间范围（start/end 或 month/year）。'
    + 'min_count=最少条数（默认 1）。注意统计的是该号码的**全部**记录，不是范围内那部分。',
  peak: '最忙的时段 / 日子：按**时间维度**排 Top N。'
    + 'dim=date（默认，具体某天）| hour（一天里第几小时）| weekday（周几）| month | year | day（月内第几天）；'
    + 'by=count（默认）| duration | cost | traffic_usage。'
    + '每行含 rank / key / label（人话，如「09 时」「周一」）/ count / duration / cost / traffic_usage。'
    + 'ranking 排的是"人 / 地点 / 类型"，peak 排的是"时间本身"。',
  stats: '统计分析：按时间粒度分组汇总，每桶返回条数 / 时长 / 金额 / 去重联系人数 / 活跃天数 / 平均时长，'
    + '并附合计行（total）与可选的每桶均值（avg_per_bucket）。'
    + '时间范围留空 = 全部数据；填 year=2026 或 month=2026-09 即「指定年 / 指定年月」；'
    + '再叠加 party_numbers / party_names 就是「指定号码 / 姓名」的汇总。',
  ranking: '排行榜：用「时间粒度 + 周期 period」限定年/月/日后再按维度排名，不填 period 则统计全部；排序依据可选 次数/时长/金额。',
  trend: '趋势序列：按 日/月/年/小时/星期 分桶统计；fill=1 时用 0 补全空缺的日期或月份。',
  summary: '汇总统计：总量、首末时间、总时长、总金额、联系人数、活跃天数，以及来源/消息类型/呼叫类型分布。',
  parties: '联系人清单：按对方号码聚合，含姓名、条数、时长、金额与首末通讯时间。',
  places: '地点清单：按通讯地点聚合。',
  heatmap: '时段分布：星期 × 小时 的记录数量分布，可用于绘制热力图。',
  crosstab: '交叉汇总：行维度 × 列维度 的度量矩阵，用于「按消息类型 / 地点 / 呼叫类型汇总某人或某号码的条数、时长」这类分析。'
    + 'rows 支持 1~3 个维度（逗号分隔），cols 最多 1 个（留空则只输出各行合计）。',
  compare: '周期对比：当前周期 vs 上一周期（环比）vs 去年同期（同比），直接返回差值与增长率。'
    + 'period=day|week|month（默认）|quarter|year；date 为基准日（默认今天）；compare=prev|yoy|both。'
    + '另支持 **compare=range**：改用 a_start/a_end 与 b_start/b_end 给**任意两个区间**做对比'
    + '（选下拉里的「区间对比」会自动填好），返回 a / b 各自的指标与 diff（diff = a − b，增长率以 b 为基准）。',
  contact: '联系人档案：以 party_number 或 party_name 为身份，一次拿到总量、首末通讯、多久没联系、'
    + '平均间隔、按小时 / 星期 / 月份 / 来源分布、联系最多的日子与最近明细。',
  longest: '单次 Top N：按单条记录的时长（by=duration）或金额（by=cost）取前 N 条，'
    + '区别于按人聚合的排行榜。',
  quality: '数据质量检查：时间为空 / 时间格式异常 / 时长与金额异常 / 内容为空 / 图片消息缺路径，'
    + '并列出疑似重复记录（同时间 + 号码 + 内容）与时间覆盖情况。',
  meta: '数据概览：表结构、总量、时间跨度、去重联系人数，以及实际存在的渠道 / 消息类型 / 呼叫类型 / '
    + '归属地 / 地点 / 年份 / 月份清单——可用于填充下拉、判断采集是否正常。',
  onthisday: '历史上的今日：按「月日相同」筛选历年同一天的数据。'
    + 'date 可填 09-29 或 2026-09-29（留空 = 今天）；years / min_year / max_year / exclude_current 限定年份范围。'
    + 'mode=detail 详细明细（逐条记录 + 各年汇总）；'
    + 'stats 按年 / 年月 / 年月日汇总；ranking 排行榜；parties 对方号码 / 姓名汇总；'
    + 'records 明细（at=now 即「此刻」）；crosstab 交叉汇总。',
};

// 交叉汇总 / 分组可用的维度（与后端 _RANK_DIMENSIONS 保持一致）
const COMM_DIMENSION_KEYS = ['msg_type', 'location', 'party_place', 'call_type',
  'party_name', 'party_number', 'channel', 'my_number', 'traffic_type'];

// 「历史上的今日」模式（下拉选项第二段 → mode）
const COMM_OTD_MODE_LABELS = {
  stats: '历年今日汇总',
  detail: '历年今日详细明细',
  ranking: '历年今日排行榜',
  parties: '历年今日联系人汇总',
  records: '历年今日明细',
  crosstab: '历年今日交叉汇总',
};

// 统计分析预设入口（下拉选项 → 默认粒度）；参数区仍可自由修改
const COMM_STATS_PRESETS = {
  year_all: 'year',
  month_all: 'month',
  month_in_year: 'month',
  day_in_month: 'day',
  party: 'month',
};

const COMM_STATS_PRESET_HINTS = {
  year_all: '全部数据 → 按年汇总：时间范围留空即可，粒度已设为 year。',
  month_all: '全部数据 → 按年月汇总：时间范围留空即可，粒度已设为 month。',
  month_in_year: '指定年 → 按月汇总：在「指定年 year」填 2026（月份 / 日期留空），粒度 month。',
  day_in_month: '指定年月 → 按日汇总：在「指定年月 month」填 2026-09（年份 / 日期留空），粒度 day。',
  party: '指定号码 / 姓名 → 按年 / 年月 / 年月日汇总：填「对方号码」或「对方姓名」（支持逗号分隔多值），'
    + '再用「统计粒度 granularity」选 year / month / day；可叠加月份或时间区间收窄范围。',
};

function _commFieldSpecs(type, preset) {
  const P = function (name, label, ph, def) {
    return { name: name, label: label, ph: ph || '', type: 'text', def: def || '' };
  };
  const D = function (name, label) {
    return { name: name, label: label, ph: '', type: 'date', def: '' };
  };
  const M = function (name, label) {
    return { name: name, label: label, ph: '', type: 'month', def: '' };
  };
  const S = function (name, label, options, def) {
    return { name: name, label: label, ph: '', type: 'select', options: options, def: def || '' };
  };
  // F：返回字段多选（点选列名；全不勾选 = 全部字段）
  const F = function (name, label) {
    return {
      name: name, label: label, ph: '', type: 'fields', defs: [],
      options: ['id'].concat(COMM_FIELD_DEFS.map(function (d) { return d[0]; })),
    };
  };

  const common = [
    D('date', '指定日期 date'),
    M('month', '指定月份 month'),
    P('year', '指定年份 year', '2026'),
    P('start', '开始时间 start', '2026-09-01 00:00:00'),
    P('end', '结束时间 end', '2026-09-30 23:59:59'),
    P('party_numbers', '对方号码（逗号分隔多值）', '13800000000,13900000000'),
    P('my_numbers', '我方号码（逗号分隔多值）', '13800000000'),
    P('numbers', '任一方号码（逗号分隔多值）', '13800000000'),
    P('party_names', '对方姓名（逗号分隔，模糊匹配）', '张三,李四'),
    P('places', '通讯地点（逗号分隔，模糊匹配）', '北京,上海'),
    P('party_places', '归属地（逗号分隔，模糊匹配）', '广东'),
    P('channels', '数据来源（逗号分隔）', 'call,sms,wechat,qq'),
    P('msg_types', '消息类型（逗号分隔）', 'text,image,voice'),
    P('call_types', '呼叫类型（逗号分隔）', 'in,out,missed'),
    P('keyword', '消息内容关键词 keyword', '关键词'),
    P('min_duration', '最小时长（秒）', ''),
    P('max_duration', '最大时长（秒）', ''),
    P('min_cost', '最小金额（元）', ''),
    P('max_cost', '最大金额（元）', ''),
  ];

  if (type === 'records') {
    return common.concat([
      S('sort', '排序字段 sort', ['', 'time', 'duration', 'cost', 'party_name', 'party_number', 'id'], 'time'),
      S('order', '排序方向 order', ['desc', 'asc'], 'desc'),
      P('limit', '条数 limit', '100', '100'),
      P('offset', '偏移 offset', '0'),
      P('content_len', '内容截断长度 content_len', '0=不截断'),
      F('fields', '返回字段 fields（点选需要的列）'),
    ]);
  }
  if (type === 'chat') {
    // 聊天记录：对端必填；时间给「起止」为主（支持到时分秒），month 是省事的备选
    if (preset === 'detail') {
      // 只要逐条聊天内容：mode 固定 detail（响应里没有 by_* 汇总块，rows 就是本体）
      return [
        S('mode', '返回模式 mode（本入口固定 detail）', ['detail'], 'detail'),
        P('party_numbers', '对方号码 party_numbers（逗号分隔多值）', '13800000000'),
        P('party_names', '对方姓名 party_names（逗号分隔，模糊匹配）', '张三'),
        P('start', '开始时间 start（可到时分秒）', '2025-09-01 00:00:00'),
        P('end', '结束时间 end（**包含** · 可到时分秒）', '2025-09-30 23:59:59'),
        M('month', '指定年月 month（不想写起止时间时用）'),
        P('channels', '渠道 channels（逗号分隔）', '微信,短信'),
        P('msg_types', '消息类型 msg_types（逗号分隔）', '发送,接收'),
        P('keyword', '正文关键词 keyword', ''),
        P('content_len', '正文截断长度 content_len', '0=不截断'),
        S('empty_content', '内容为空的记录是否显示 empty_content（0 = 只留有正文的）', ['1', '0'], '1'),
        S('order', '排序方向 order（asc=从上往下读）', ['asc', 'desc'], 'asc'),
        P('limit', '条数 limit（0=不限）', '200', '200'),
        P('offset', '偏移 offset', '0'),
        F('fields', '返回字段 fields（点选需要的列）'),
      ];
    }
    return [
      S('mode', '返回模式 mode（detail = 只要逐条内容）', ['both', 'detail', 'summary'], 'both'),
      P('party_numbers', '对方号码 party_numbers（逗号分隔多值）', '13800000000'),
      P('party_names', '对方姓名 party_names（逗号分隔，模糊匹配）', '张三'),
      P('start', '开始时间 start（可到时分秒）', '2025-09-01 00:00:00'),
      P('end', '结束时间 end（**包含** · 可到时分秒）', '2025-09-30 23:59:59'),
      M('month', '指定年月 month（不想写起止时间时用；优先级低于 start/end）'),
      P('channels', '渠道 channels（逗号分隔）', '微信,短信,语音,流量'),
      P('msg_types', '消息类型 msg_types（逗号分隔）', '发送,接收'),
      P('keyword', '正文关键词 keyword', ''),
      P('content_len', '正文截断长度 content_len', '0=不截断'),
      S('empty_content', '内容为空的记录是否显示 empty_content（0 = 只留有正文的）', ['1', '0'], '1'),
      S('order', '排序方向 order（asc=从上往下读）', ['asc', 'desc'], 'asc'),
      P('limit', '条数 limit（0=不限）', '200', '200'),
      P('offset', '偏移 offset', '0'),
      F('fields', '返回字段 fields（点选需要的列）'),
    ];
  }
  if (type === 'calendar') {
    // 活跃日历：月份必填 + 对端；输出已经把缺的天补成 0
    return [
      M('month', '指定月份 month（必填，如 2025-09）'),
      P('party_numbers', '对方号码 party_numbers（逗号分隔多值）', '13800000000'),
      P('party_names', '对方姓名 party_names（逗号分隔，模糊匹配）', '张三'),
      P('channels', '渠道 channels（逗号分隔）', '微信,短信,语音,流量'),
      P('msg_types', '消息类型 msg_types（逗号分隔）', ''),
      P('keyword', '正文关键词 keyword', ''),
    ];
  }
  if (type === 'stale') {
    // 失联名单：阈值天数 + 过滤掉"只出现一次的陌生号"
    return [
      P('days', '阈值天数 days（超过这么多天没联系）', '30', '30'),
      P('min_count', '历史最少条数 min_count（滤掉只出现过一次的陌生号）', '1', '1'),
      P('max_count', '历史最多条数 max_count（0=不限）', '0'),
      S('by', '排序依据 by', ['days', 'count', 'duration'], 'days'),
      P('limit', '条数 limit', '50', '50'),
      P('offset', '偏移 offset', '0'),
      P('party_numbers', '只看这些号码（逗号分隔，可留空）', ''),
      P('my_numbers', '我方号码（逗号分隔多值）', ''),
      P('channels', '渠道 channels（逗号分隔）', ''),
    ];
  }
  if (type === 'duration_dist') {
    return [
      P('buckets', '分桶边界 buckets（逗号分隔的秒数）', '10,60,300,1800,7200'),
      S('only_positive', '只统计 duration>0 的记录 only_positive', ['1', '0'], '1'),
      D('date', '指定日期 date'),
      M('month', '指定月份 month'),
      P('year', '指定年份 year', '2026'),
      P('start', '开始时间 start', ''),
      P('end', '结束时间 end', ''),
      P('party_numbers', '对方号码（逗号分隔多值）', ''),
      P('party_names', '对方姓名（逗号分隔，模糊匹配）', ''),
      P('my_numbers', '我方号码（逗号分隔多值）', ''),
      P('channels', '渠道 channels（逗号分隔）', '语音'),
      P('call_types', '呼叫类型（逗号分隔）', ''),
    ];
  }
  if (type === 'new_peers') {
    return [
      P('start', '开始时间 start（**时间范围必填**）', '2025-09-01'),
      P('end', '结束时间 end（包含）', '2025-09-30'),
      M('month', '或直接给指定月份 month'),
      P('year', '或指定年份 year', ''),
      P('min_count', '最少条数 min_count', '1', '1'),
      P('limit', '条数 limit', '100', '100'),
      P('offset', '偏移 offset', '0'),
      P('my_numbers', '我方号码（逗号分隔多值）', ''),
      P('channels', '渠道 channels（逗号分隔）', ''),
    ];
  }
  if (type === 'peak') {
    return [
      S('dim', '时间维度 dim', ['date', 'hour', 'weekday', 'month', 'year', 'day'], 'date'),
      S('by', '排序依据 by', ['count', 'duration', 'cost', 'traffic_usage'], 'count'),
      P('limit', '取前 N 条 limit', '10', '10'),
      D('date', '限定日期 date'),
      M('month', '限定月份 month'),
      P('year', '限定年份 year', ''),
      P('start', '开始时间 start', ''),
      P('end', '结束时间 end', ''),
      P('party_numbers', '对方号码（逗号分隔多值）', ''),
      P('party_names', '对方姓名（逗号分隔，模糊匹配）', ''),
      P('my_numbers', '我方号码（逗号分隔多值）', ''),
      P('channels', '渠道 channels（逗号分隔）', ''),
      P('msg_types', '消息类型（逗号分隔）', ''),
    ];
  }
  if (type === 'daily_regions') {
    return [
      D('start', '开始日期 start（YYYY-MM-DD，可留空=全部）'),
      D('end', '结束日期 end（YYYY-MM-DD，可留空=全部）'),
      S('level', '行政层级 level（省 / 市 / 区县）', ['province', 'city', 'district'], 'city'),
      S('fill', '补齐空缺日期 fill（1=补齐）', ['0', '1'], '0'),
    ];
  }
  if (type === 'city_drilldown') {
    return [
      S('scope', '下钻层级 scope（all→年 / year→月 / month→日 / day→时）',
        ['all', 'year', 'month', 'day'], 'all'),
      P('value', '时间值 value（year=YYYY；month=YYYY-MM；day=YYYY-MM-DD）',
        '2026 / 2026-12 / 2026-12-01'),
      S('level', '行政层级 level（省 / 市 / 区县）', ['province', 'city', 'district'], 'city'),
      S('fill', '补齐空桶 fill（1=补齐）', ['0', '1'], '0'),
    ];
  }
  if (type === 'dates') {
    return common.concat([P('limit', '最大天数 limit', '400', '400')]);
  }
  if (type === 'months') {
    // 哪些年月有数据：与 dates 同一套过滤条件，只是粒度从「日」换成「月」。
    //   不给 fields（返回的是聚合结果，不是表里的列）
    return common.concat([
      S('order', '排序方向 order', ['asc', 'desc'], 'asc'),
      P('limit', '最大月数 limit（0=不限）', '1200', '1200'),
    ]);
  }
  if (type === 'geoflows') {
    // 地点坐标流向：通用过滤全可用（channels / start / end / party_names / places …）
    //   返回值与前端 `_commGeoGraph()` 同形，可直接喂给迁徙图
    return common.concat([
      P('md', '只要某个「月日」md（MM-DD，供「历史今日」那类视图给地图取数）', '10-03', ''),
      P('min_count', '流向最少次数 min_count（滤掉只通了一次的噪音）', '1', '1'),
      S('by', '排序依据 by', ['count', 'duration', 'cost', 'traffic_usage'], 'count'),
      S('order', '排序方向 order', ['desc', 'asc'], 'desc'),
      P('limit', '流向数上限 limit（0=不限）', '200', '200'),
      P('nodes_limit', '地点数上限 nodes_limit（0=不限）', '0', '0'),
      S('resolve', '缺坐标时用本地坐标表现算 resolve', ['1', '0'], '1'),
    ]);
  }
  if (type === 'stats') {
    // 统计分析：过滤条件 + 粒度 + 汇总开关（granularity 默认值由预设决定）
    const granDefault = COMM_STATS_PRESETS[preset] || 'month';
    return [
      P('year', '指定年 year（留空=全部数据）', '2026'),
      M('month', '指定年月 month'),
      D('date', '指定日期 date'),
      P('start', '开始时间 start', '2026-09-01'),
      P('end', '结束时间 end', '2026-09-30'),
      P('party_numbers', '对方号码（逗号分隔多值）', '13800000000,13900000000'),
      P('party_names', '对方姓名（逗号分隔，模糊匹配）', '张三,李四'),
      P('my_numbers', '我方号码（逗号分隔多值）', ''),
      P('numbers', '任一方号码（逗号分隔多值）', ''),
      P('places', '通讯地点（逗号分隔，模糊匹配）', ''),
      P('party_places', '归属地（逗号分隔，模糊匹配）', ''),
      P('channels', '数据来源（逗号分隔）', ''),
      P('msg_types', '消息类型（逗号分隔）', ''),
      P('call_types', '呼叫类型（逗号分隔）', ''),
      P('keyword', '消息内容关键词 keyword', ''),
      P('min_duration', '最小时长（秒）', ''),
      P('max_duration', '最大时长（秒）', ''),
      P('min_cost', '最小金额（元）', ''),
      P('max_cost', '最大金额（元）', ''),
      S('granularity', '统计粒度 granularity',
        ['year', 'quarter', 'month', 'week', 'day', 'hour', 'weekday'], granDefault),
      S('sort', '排序方式 sort', ['time', 'value'], 'time'),
      S('order', '排序方向 order（留空=按 sort 自动）', ['', 'desc', 'asc'], ''),
      S('by', '排序依据 by（sort=value 时生效）', ['count', 'duration', 'cost'], 'count'),
      P('limit', '最大桶数 limit', '1000', '1000'),
      S('fill', '补全空缺时间桶 fill', ['0', '1'], '0'),
      S('with_total', '返回合计行 with_total', ['1', '0'], '1'),
      S('with_avg', '返回每桶均值 with_avg', ['0', '1'], '0'),
    ];
  }
  if (type === 'onthisday') {
    // 历史上的今日：输出模式由下拉选项的第二段预设决定（preset = mode）
    const otdMode = preset || 'stats';
    const otdCommon = [
      // 输出模式：默认值来自下拉选项的预设，也可在此直接切换（切换会重建参数区）
      { name: 'mode', label: '输出模式 mode', ph: '', type: 'select', def: otdMode,
        options: ['stats', 'detail', 'ranking', 'parties', 'records', 'crosstab'],
        onchange: 'onCommModeChange(this)' },
      P('date', '基准日 date（09-29 或 2026-09-29，留空 = 今天）', '留空 = 今天'),
      P('years', '只看这些年份 years（逗号分隔）', '2024,2025'),
      P('min_year', '起始年份 min_year', '2020'),
      P('max_year', '结束年份 max_year', '2026'),
      S('exclude_current', '排除今年 exclude_current（只看往年）', ['0', '1'], '0'),
      P('party_numbers', '对方号码（逗号分隔多值）', '13800000000'),
      P('party_names', '对方姓名（逗号分隔，模糊匹配）', '张三,李四'),
      P('msg_types', '消息类型（逗号分隔）', 'text,call'),
      P('places', '通讯地点（逗号分隔，模糊匹配）', '北京'),
      P('party_places', '归属地（逗号分隔，模糊匹配）', ''),
      P('call_types', '呼叫类型（逗号分隔）', 'in,out'),
      P('channels', '数据来源（逗号分隔）', ''),
      P('keyword', '消息内容关键词 keyword', ''),
    ];
    if (otdMode === 'ranking') {
      return otdCommon.concat([
        S('dimension', '排行维度 dimension', COMM_DIMENSION_KEYS, 'party_name'),
        S('by', '排行依据 by', ['count', 'duration', 'cost'], 'count'),
        P('limit', '条数 limit', '20', '20'),
        P('offset', '偏移 offset', '0'),
      ]);
    }
    if (otdMode === 'parties') {
      return otdCommon.concat([
        S('by', '排序依据 by', ['count', 'duration', 'cost'], 'count'),
        P('limit', '条数 limit', '50', '50'),
        P('offset', '偏移 offset', '0'),
      ]);
    }
    if (otdMode === 'records') {
      return otdCommon.concat([
        P('at', '时刻 at（HH:MM，或 now = 此刻）', 'now'),
        S('align', '时刻对齐 align（hour = 整点）', ['', 'hour', '30', '15', '5'], ''),
        P('hours', '跨度 hours（自对齐起点向后 N 小时）', '1'),
        P('minutes', '跨度 minutes（自对齐起点向后 N 分钟）', '30'),
        P('window', '中心窗口 window（以 at 为中心 ± 分钟）', '30'),
        P('hour', '时段 hour（9 / 9,10 / 9-18）', ''),
        S('sort', '排序字段 sort', ['time', 'duration', 'cost', 'party_name', 'party_number', 'id'], 'time'),
        S('order', '排序方向 order', ['desc', 'asc'], 'desc'),
        P('limit', '条数 limit', '100', '100'),
        P('offset', '偏移 offset', '0'),
        P('content_len', '内容截断长度 content_len', '0=不截断'),
        F('fields', '返回字段 fields（点选需要的列）'),
      ]);
    }
    if (otdMode === 'detail') {
      // 详细明细：逐条记录（扁平列表）+ 各年汇总
      return otdCommon.concat([
        P('limit', '明细条数 limit', '100', '100'),
        P('offset', '偏移 offset', '0'),
        S('sort', '排序字段 sort', ['time', 'duration', 'cost', 'party_name', 'party_number', 'id'], 'time'),
        S('order', '排序方向 order', ['desc', 'asc'], 'desc'),
        P('content_len', '内容截断长度 content_len', '0=不截断'),
        F('fields', '返回字段 fields（点选需要的列）'),
        S('with_years', '附带各年汇总 with_years', ['1', '0'], '1'),
        P('years_limit', '最多汇总年数 years_limit', '20', '20'),
        P('at', '时刻 at（HH:MM 或 now，留空 = 整天）', 'now'),
        S('align', '时刻对齐 align（hour = 整点）', ['', 'hour', '30', '15', '5'], ''),
        P('hours', '跨度 hours（自对齐起点向后 N 小时）', '1'),
        P('minutes', '跨度 minutes', '30'),
        P('hour', '时段 hour（9 / 9,10 / 9-18）', ''),
      ]);
    }
    if (otdMode === 'crosstab') {
      return otdCommon.concat([
        P('rows', '行维度 rows（1~3 个，逗号分隔）', 'msg_type'),
        P('cols', '列维度 cols（0~1 个，留空 = 只看行合计）', 'party_name'),
        S('metric', '测度 metric', ['count', 'duration', 'cost', 'traffic_usage'], 'count'),
        P('limit', '最大行数 limit', '30', '30'),
        P('col_limit', '最大列数 col_limit', '20', '20'),
      ]);
    }
    // stats（默认）
    return otdCommon.concat([
      S('granularity', '汇总粒度 granularity', ['year', 'month', 'day'], 'year'),
      S('with_total', '返回合计行 with_total', ['1', '0'], '1'),
      S('with_avg', '返回每桶均值 with_avg', ['0', '1'], '0'),
      P('limit', '最大桶数 limit', '200', '200'),
    ]);
  }
  if (type === 'crosstab') {
    return [
      D('date', '指定日期 date'),
      M('month', '指定月份 month'),
      P('year', '指定年份 year', '2026'),
      P('start', '开始时间 start', '2026-09-01'),
      P('end', '结束时间 end', '2026-09-30'),
      P('rows', '行维度 rows（1~3 个，逗号分隔）', 'msg_type'),
      P('cols', '列维度 cols（0~1 个，留空 = 只看行合计）', 'party_name'),
      S('metric', '测度 metric', ['count', 'duration', 'cost', 'traffic_usage'], 'count'),
      P('party_numbers', '对方号码（逗号分隔多值）', ''),
      P('party_names', '对方姓名（逗号分隔，模糊匹配）', ''),
      P('my_numbers', '我方号码（逗号分隔多值）', ''),
      P('msg_types', '消息类型（逗号分隔）', 'text,call'),
      P('places', '通讯地点（逗号分隔，模糊匹配）', ''),
      P('party_places', '归属地（逗号分隔，模糊匹配）', ''),
      P('call_types', '呼叫类型（逗号分隔）', ''),
      P('channels', '数据来源（逗号分隔）', ''),
      P('keyword', '消息内容关键词 keyword', ''),
      P('limit', '最大行数 limit', '30', '30'),
      P('col_limit', '最大列数 col_limit', '20', '20'),
    ];
  }
  if (type === 'compare') {
    if (preset === 'range') {
      // 任意两区间对比：不走「当前周期」，直接给 A / B 两段。
      //   compare 字段必须在参数里显式带上（下拉选项带不了请求参数），所以这里放一个
      //   只有 range 一项的下拉 —— 它同时起到"告诉用户当前是哪种模式"的作用
      return [
        S('compare', '对比模式 compare（本入口固定 range）', ['range'], 'range'),
        P('a_start', '区间 A · 开始 a_start', '2023-09-01'),
        P('a_end', '区间 A · 结束 a_end（**包含**）', '2023-09-30'),
        P('b_start', '区间 B · 开始 b_start（作为基准）', '2025-09-01'),
        P('b_end', '区间 B · 结束 b_end（**包含**）', '2025-09-30'),
        P('party_numbers', '对方号码（逗号分隔多值）', ''),
        P('party_names', '对方姓名（逗号分隔，模糊匹配）', ''),
        P('my_numbers', '我方号码（逗号分隔多值）', ''),
        P('places', '通讯地点（逗号分隔，模糊匹配）', ''),
        P('party_places', '归属地（逗号分隔，模糊匹配）', ''),
        P('channels', '数据来源（逗号分隔）', ''),
        P('msg_types', '消息类型（逗号分隔）', ''),
        P('call_types', '呼叫类型（逗号分隔）', ''),
        P('keyword', '消息内容关键词 keyword', ''),
        P('min_duration', '最小时长（秒）', ''),
        P('min_cost', '最小金额（元）', ''),
      ];
    }
    return [
      D('date', '基准日 date（决定「当前周期」，留空 = 今天）'),
      S('period', '对比周期 period', ['day', 'week', 'month', 'quarter', 'year'], 'month'),
      S('compare', '对比项 compare', ['both', 'prev', 'yoy'], 'both'),
      P('party_numbers', '对方号码（逗号分隔多值）', ''),
      P('party_names', '对方姓名（逗号分隔，模糊匹配）', ''),
      P('my_numbers', '我方号码（逗号分隔多值）', ''),
      P('places', '通讯地点（逗号分隔，模糊匹配）', ''),
      P('party_places', '归属地（逗号分隔，模糊匹配）', ''),
      P('channels', '数据来源（逗号分隔）', ''),
      P('msg_types', '消息类型（逗号分隔）', ''),
      P('call_types', '呼叫类型（逗号分隔）', ''),
      P('keyword', '消息内容关键词 keyword', ''),
      P('min_duration', '最小时长（秒）', ''),
      P('min_cost', '最小金额（元）', ''),
    ];
  }
  if (type === 'contact') {
    return [
      P('party_number', '对方号码 party_number', '13800000000'),
      P('party_name', '对方姓名 party_name（单个，支持模糊）', '张三'),
      D('date', '限定日期 date'),
      M('month', '限定月份 month'),
      P('year', '限定年份 year', ''),
      P('start', '开始时间 start', ''),
      P('end', '结束时间 end', ''),
      P('recent', '最近明细条数 recent', '20', '20'),
      P('top_days', '联系最多日子 top_days', '10', '10'),
      P('months', '按月分布条数 months', '24', '24'),
      P('content_len', '明细内容截断 content_len', '80'),
      P('channels', '限定来源（逗号分隔）', ''),
      P('msg_types', '限定消息类型（逗号分隔）', ''),
      P('call_types', '限定呼叫类型（逗号分隔）', ''),
      P('keyword', '消息内容关键词 keyword', ''),
    ];
  }
  if (type === 'longest') {
    return common.concat([
      S('by', '排序依据 by', ['duration', 'cost'], 'duration'),
      S('order', '排序方向 order', ['desc', 'asc'], 'desc'),
      P('limit', '条数 limit', '20', '20'),
      P('offset', '偏移 offset', '0'),
      P('content_len', '内容截断长度 content_len', '0=不截断'),
      F('fields', '返回字段 fields（点选需要的列）'),
    ]);
  }
  if (type === 'quality') {
    return common.concat([P('dup_limit', '重复样例条数 dup_limit', '10', '10')]);
  }
  if (type === 'meta') {
    return common;
  }
  if (type === 'ranking') {
    return common.concat([
      S('granularity', '时间粒度 granularity', ['', 'day', 'month', 'year'], ''),
      P('period', '周期 period', '2026 / 2026-09 / 2026-09-01'),
      S('dimension', '排行维度 dimension',
        ['party_number', 'party_name', 'location', 'party_place', 'my_number', 'channel', 'msg_type', 'call_type'],
        'party_name'),
      S('by', '排行依据 by', ['count', 'duration', 'cost'], 'count'),
      P('limit', '条数 limit', '20', '20'),
      P('offset', '偏移 offset', '0'),
    ]);
  }
  if (type === 'trend') {
    return common.concat([
      S('granularity', '时间粒度 granularity', ['day', 'month', 'year', 'hour', 'weekday'], 'day'),
      S('fill', '补全空缺桶 fill', ['0', '1'], '0'),
      P('limit', '最大桶数 limit', '1000', '1000'),
    ]);
  }
  if (type === 'parties') {
    return common.concat([
      S('by', '排序依据 by', ['count', 'duration', 'cost'], 'count'),
      P('limit', '条数 limit', '100', '100'),
      P('offset', '偏移 offset', '0'),
    ]);
  }
  if (type === 'places') {
    return common.concat([
      P('limit', '条数 limit', '100', '100'),
      P('offset', '偏移 offset', '0'),
    ]);
  }
  return common;
}

// 通用参数区渲染（通讯查询与历史今日共用）
function _renderParamSpecs(box, specs) {
  if (!box) return;
  const inputStyle = 'width:100%;padding:5px;font-size:12px;background:#0d1117;'
    + 'color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box';
  let html = '';
  specs.forEach(function (sp) {
    // 字段多选：点选需要返回的列（全不勾选 = 返回全部字段）
    if (sp.type === 'fields') {
      html += '<div style="grid-column:1/-1">';
      html += '<label style="font-size:11px">' + escHtml(sp.label) + '</label>';
      html += '<div style="display:flex;flex-wrap:wrap;gap:4px 12px;padding:4px 2px">';
      (sp.options || []).forEach(function (op) {
        const checked = (sp.defs || []).indexOf(op) >= 0 ? ' checked' : '';
        html += '<label style="font-size:11px;display:inline-flex;align-items:center;gap:3px;cursor:pointer">'
          + '<input type="checkbox" data-field-check="' + escAttr(op) + '"' + checked
          + ' onchange="generateApiUrl()">' + escHtml(op) + '</label>';
      });
      html += '</div>';
      html += '<div style="font-size:11px;color:var(--text2)">全不勾选 = 返回全部字段</div>';
      html += '</div>';
      return;
    }
    html += '<div>';
    html += '<label style="font-size:11px">' + escHtml(sp.label) + '</label>';
    if (sp.type === 'select') {
      html += '<select data-name="' + escAttr(sp.name) + '" onchange="'
        + escAttr(sp.onchange || 'generateApiUrl()') + '" style="' + inputStyle + '">';
      (sp.options || []).forEach(function (op) {
        const label = (op === '') ? '（全部 / 不限）' : op;
        html += '<option value="' + escAttr(op) + '"' + (op === sp.def ? ' selected' : '') + '>'
          + escHtml(label) + '</option>';
      });
      html += '</select>';
    } else {
      html += '<input type="' + escAttr(sp.type) + '" data-name="' + escAttr(sp.name) + '" '
        + 'value="' + escAttr(sp.def) + '" placeholder="' + escAttr(sp.ph) + '" '
        + 'oninput="generateApiUrl()" style="' + inputStyle + '">';
    }
    html += '</div>';
  });
  box.innerHTML = html;
  generateApiUrl();
}

function renderCommParams(type, preset) {
  _renderParamSpecs(document.getElementById('apiCommParamsBox'),
    _commFieldSpecs(type, preset || ''));
}
