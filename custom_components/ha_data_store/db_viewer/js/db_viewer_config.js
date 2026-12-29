// ============================================================
// db_viewer_config.js：由 db_viewer.js 拆分出的独立功能脚本（按顺序加载，共享全局作用域）
// ============================================================
// ==============================================================================
//  属性提取：修改已有配置（纯前端，仅复用通用库接口，未新增后端接口）
//    读: GET  /api/ha_data_store/db_viewer/data    (DB_API)
//    写: POST /api/ha_data_store/db_viewer/update  (UPDATE_API，逐列更新)
//        POST /api/ha_data_store/alter_table       (ALTER_API，仅补新增目标列)
//        GET  /api/ha_data_store/table_columns     (COLUMNS_API，读现有列)
//  采集侧每轮都从数据库读取配置，改完下一轮采集即生效，无需重启 HA。
//  注意：目标列名必须为英文/数字/下划线（alter_table 的标识符校验），否则无法自动补列。
// ==============================================================================
const _AE_INPUT = 'width:100%;padding:4px 6px;font-size:12px;background:#0d1117;color:var(--text1);border:1px solid var(--border);border-radius:4px;box-sizing:border-box';
const _AE_MODE_LABELS = { fields: '字段快照', list: '列表展开', multi: '混合模式', comm: '通讯数据' };
const _AE_COL_TYPES = ['TEXT', 'INTEGER', 'REAL'];
let attrEditCtx = null;

function _aeJson(v, fallback) {
  if (v === null || v === undefined || v === '') return fallback;
  if (typeof v === 'object') return v;
  try { const p = JSON.parse(v); return (p === null || p === undefined) ? fallback : p; } catch(e) { return fallback; }
}
function _aeStable(o) {
  if (Array.isArray(o)) return '[' + o.map(_aeStable).join(',') + ']';
  if (o && typeof o === 'object') {
    return '{' + Object.keys(o).sort().map(k => JSON.stringify(k) + ':' + _aeStable(o[k])).join(',') + '}';
  }
  return JSON.stringify(o === undefined ? null : o);
}
function _aeSame(a, b) { return _aeStable(a) === _aeStable(b); }
function _aeNormCol(name) { return String(name === undefined || name === null ? '' : name).trim().replace(/\./g, '_'); }
function _aeValidCol(name) {
  const s = String(name === undefined || name === null ? '' : name);
  return /^[A-Za-z_\p{L}][A-Za-z0-9_\p{L}\p{N}]*$/u.test(s);
}
function _aeSrcForTarget(mapping, target) {
  const keys = Object.keys(mapping || {});
  for (let i = 0; i < keys.length; i++) { if (mapping[keys[i]] === target) return keys[i]; }
  return '';
}
// DB 里 extra_fields 兼容 {src:"col"} 与 {src:{target_col:"col"}} 两种格式，统一成前者
function _aeNormalizeExtras(raw) {
  const out = {};
  if (!raw || typeof raw !== 'object') return out;
  Object.keys(raw).forEach(k => {
    const v = raw[k];
    if (typeof v === 'string') out[k] = v;
    else if (v && typeof v === 'object') out[k] = v.target_col || k.replace(/\./g, '_');
  });
  return out;
}
function _aeFieldCandidates(attrs, arrayPath) {
  const out = [];
  const push = v => { if (v && out.indexOf(v) < 0) out.push(v); };
  if (arrayPath) {
    const arr = getNestedValue(attrs, arrayPath);
    if (Array.isArray(arr) && arr.length && arr[0] && typeof arr[0] === 'object') {
      // 指定了采集节点：候选就是**该节点下元素的字段**（正是要映射的对象），
      // 不再混入顶层标量，否则映射时要在无关字段里翻。
      Object.keys(arr[0]).forEach(push);
      return out;
    }
  }
  // 未指定节点（或节点下取不到元素样本）：退回实体顶层标量属性
  Object.keys(attrs || {}).forEach(k => {
    const v = attrs[k];
    if (v === null || typeof v !== 'object') push(k);
  });
  return out;
}
function _aeNodeCandidates(tree) {
  const out = [];
  (tree || []).forEach(n => {
    if (n && (n.type === 'list' || n.type === 'dict') && n.path && out.indexOf(n.path) < 0) out.push(n.path);
  });
  return out;
}
function _aeUpdateDatalists() {
  const ctx = attrEditCtx;
  if (!ctx) return;
  const fl = document.getElementById('attrEditFieldList');
  if (fl) fl.innerHTML = ctx.fieldCands.map(f => '<option value="' + escAttr(f) + '"></option>').join('');
  const nl = document.getElementById('attrEditNodeList');
  if (nl) nl.innerHTML = ctx.nodeCands.map(p => '<option value="' + escAttr(p) + '"></option>').join('');
  // 实体表格每行的「唯一键字段」用各自实体在其采集节点下的字段作候选
  (ctx.entities || []).forEach((e, i) => {
    const dl = document.getElementById('aeKeyList_' + i);
    if (!dl) return;
    const list = (ctx.entityFieldCands && ctx.entityFieldCands[e.entity_id]) || [];
    dl.innerHTML = list.map(f => '<option value="' + escAttr(f) + '"></option>').join('');
  });
}



async function _aeCellUpdate(table, rowId, column, value) {
  const resp = await fetch(UPDATE_API, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ table: table, row_id: rowId, column: column, value: value }),
  });
  const json = await resp.json();
  if (!json.success) throw new Error(column + ' → ' + (json.error || '更新失败'));
  return json;
}

// 实体行切换采集方式：poll 显示间隔，daily 显示采集时间 / 周几 / 启动补采
function aeSyncRowCollectMode(sel) {
  const tr = sel && sel.closest ? sel.closest('tr') : null;
  if (!tr) return;
  const isDaily = sel.value === 'daily';
  const intEl = tr.querySelector('input[data-role="interval"]');
  const timeEl = tr.querySelector('input[data-role="collect_time"]');
  const wdEl = tr.querySelector('input[data-role="collect_weekdays"]');
  const cosEl = tr.querySelector('input[data-role="collect_on_start"]');
  if (intEl) intEl.style.display = isDaily ? 'none' : '';
  if (timeEl) timeEl.style.display = isDaily ? '' : 'none';
  if (wdEl) wdEl.style.display = isDaily ? '' : 'none';
  if (cosEl && cosEl.parentElement) cosEl.parentElement.style.display = isDaily ? 'inline-flex' : 'none';
}

// 行 HTML 构造（fixedTarget 用于通讯模式：目标列固定，只填源字段/固定值）
function _aeMappingRowHtml(src, target, type, fixedTarget) {
  const S = _AE_INPUT;
  const ty = String(type || 'REAL').toUpperCase();
  const cell = 'padding:3px 6px;border-bottom:1px solid var(--border)';
  let h = '<tr' + (fixedTarget ? ' data-target="' + escAttr(target) + '"' : '') + '>';
  if (fixedTarget) {
    h += '<td style="' + cell + ';font-family:monospace">' + escHtml(target) + '</td>';
    h += '<td style="' + cell + '"><input data-role="src" list="attrEditFieldList" value="' + escAttr(src || '') + '" placeholder="源字段 或 固定值(=xxx)" style="' + S + '"></td>';
    h += '<td style="' + cell + ';color:var(--text2)">' + escHtml(ty) + '</td>';
  } else {
    h += '<td style="' + cell + '"><input data-role="src" list="attrEditFieldList" value="' + escAttr(src || '') + '" placeholder="源字段" style="' + S + '"></td>';
    h += '<td style="' + cell + '"><input data-role="target" value="' + escAttr(target || '') + '" placeholder="目标列名" style="' + S + '"></td>';
    h += '<td style="' + cell + '"><select data-role="type" style="' + S + '">' +
      _AE_COL_TYPES.map(t => '<option value="' + t + '"' + (t === ty ? ' selected' : '') + '>' + t + '</option>').join('') + '</select></td>';
  }
  h += '<td style="' + cell + ';text-align:center">' + (fixedTarget ? '' :
    '<button onclick="_aeRemoveRow(this)" title="删除该映射（不会删除数据表中的列）" style="background:transparent;border:none;color:var(--text2);cursor:pointer">✕</button>') + '</td>';
  h += '</tr>';
  return h;
}
function _aeExtraRowHtml(src, target, type) {
  const S = _AE_INPUT;
  const ty = String(type || 'TEXT').toUpperCase();
  const cell = 'padding:3px 6px;border-bottom:1px solid var(--border)';
  let h = '<tr>';
  h += '<td style="' + cell + '"><input data-role="src" list="attrEditNodeList" value="' + escAttr(src || '') + '" placeholder="属性路径（如 sync_date）" style="' + S + '"></td>';
  h += '<td style="' + cell + '"><input data-role="target" value="' + escAttr(target || '') + '" placeholder="目标列名" style="' + S + '"></td>';
  h += '<td style="' + cell + '"><select data-role="type" style="' + S + '">' +
    _AE_COL_TYPES.map(t => '<option value="' + t + '"' + (t === ty ? ' selected' : '') + '>' + t + '</option>').join('') + '</select></td>';
  h += '<td style="' + cell + ';text-align:center"><button onclick="_aeRemoveRow(this)" title="删除该附加字段" style="background:transparent;border:none;color:var(--text2);cursor:pointer">✕</button></td>';
  h += '</tr>';
  return h;
}
function _aeNodeRowHtml(path) {
  const S = _AE_INPUT;
  const cell = 'padding:3px 6px;border-bottom:1px solid var(--border)';
  return '<tr>' +
    '<td style="' + cell + '"><input data-role="node" list="attrEditNodeList" value="' + escAttr(path || '') + '" placeholder="节点路径（dict/list）" style="' + S + '"></td>' +
    '<td style="' + cell + ';text-align:center"><button onclick="_aeRemoveRow(this)" title="删除该节点" style="background:transparent;border:none;color:var(--text2);cursor:pointer">✕</button></td>' +
    '</tr>';
}
function _aeAddMappingRow() {
  const tbody = document.getElementById('attrEditMappingBody');
  if (tbody) tbody.insertAdjacentHTML('beforeend', _aeMappingRowHtml('', '', 'REAL', ''));
}
function _aeAddExtraRow() {
  const tbody = document.getElementById('attrEditExtraBody');
  if (tbody) tbody.insertAdjacentHTML('beforeend', _aeExtraRowHtml('', '', 'TEXT'));
}
function _aeAddNodeRow() {
  const tbody = document.getElementById('attrEditNodesBody');
  if (tbody) tbody.insertAdjacentHTML('beforeend', _aeNodeRowHtml(''));
}
function _aeRemoveRow(btn) {
  const tr = btn && btn.closest ? btn.closest('tr') : null;
  if (tr) tr.remove();
}

// 读取实体属性，重建「源字段 / 节点路径」候选（实体不可用时静默跳过）
//
// 关键：候选随「数组路径」变化而**整体重建**（不是累加）——
// 换了要采集的节点后，源字段候选必须变成**该节点下元素的字段**，旧节点的字段不应残留。
async function _aeLoadEntityFields(silent) {
  const ctx = attrEditCtx;
  if (!ctx) return 0;
  const pathEl = document.getElementById('attrEditArrayPath');
  const arrayPath = (pathEl && pathEl.value ? pathEl.value.trim() : '') || ctx.defRow.array_path || '';

  const fieldCands = [];
  const nodeCands = [];
  const entityNodes = {};       // {entity_id: [数组节点]} —— 供实体表格的「采集节点」下拉
  const entityFieldCands = {};  // {entity_id: [字段]} —— 供该行「唯一键字段」的候选
  let nodeFieldCount = 0;
  const addField = v => { if (v && fieldCands.indexOf(v) < 0) fieldCands.push(v); };
  const addNode = v => { if (v && nodeCands.indexOf(v) < 0) nodeCands.push(v); };

  let ok = 0;
  for (const e of ctx.entities) {
    if (!e.entity_id) continue;
    try {
      const resp = await fetch(ATTR_STATE_API + '?entity_id=' + encodeURIComponent(e.entity_id));
      const json = await resp.json();
      if (!json.success || !json.data) continue;
      const attrs = json.data.attributes || {};
      const tree = json.data.attribute_tree || [];
      if (!aeNodeTree.length) aeNodeTree = tree;   // 供「从实体属性选节点」面板使用
      // 每个实体各自的数组节点（各实体数据形状不同，节点也不同）
      entityNodes[e.entity_id] = tree
        .filter(n => n && n.type === 'list' && n.path)
        .map(n => ({ path: n.path, length: n.length || 0 }));
      // 该实体在其「采集节点」下的字段：唯一键字段要在这里面选
      // （唯一键是源字段名，去重时从数组元素里取值，不是数据库列名）
      const _idx = ctx.entities.indexOf(e);
      const _nodeEl = document.querySelector(
        '#attrEditEntityBody tr[data-idx="' + _idx + '"] select[data-role="array_path"]');
      const _eNode = (_nodeEl && _nodeEl.value ? _nodeEl.value.trim() : '')
        || String(e.array_path || '');
      entityFieldCands[e.entity_id] = _aeFieldCandidates(attrs, _eNode || arrayPath);
      // 该节点（数组元素）下的字段数，单独统计用于提示
      if (arrayPath) {
        const arr = getNestedValue(attrs, arrayPath);
        if (Array.isArray(arr) && arr.length && arr[0] && typeof arr[0] === 'object') {
          nodeFieldCount = Math.max(nodeFieldCount, Object.keys(arr[0]).length);
        }
      }
      _aeFieldCandidates(attrs, arrayPath).forEach(addField);
      _aeNodeCandidates(tree).forEach(addNode);
      ok++;
      // 注意：这里不能提前 break —— 每个实体的「采集节点」下拉都要各自的节点列表，
      // 少探测一个实体，那一行就只能选「继承类型级」。
    } catch(e) { /* 单个实体读取失败不影响编辑 */ }
  }

  ctx.fieldCands = fieldCands;
  ctx.nodeCands = nodeCands;
  ctx.entityNodes = entityNodes;
  ctx.entityFieldCands = entityFieldCands;
  ctx.nodeFieldCount = nodeFieldCount;

  if (silent !== true) {
    _aeUpdateDatalists();
    _aeUpdateArrayPathHint();
    _aeSyncArrayPathSelect();
    const status = document.getElementById('attrEditStatus');
    if (status) { status.style.color = ''; status.textContent = ok ? ('已读取 ' + ok + ' 个实体的字段候选') : '实体当前不可用，可手工填写字段名'; }
  }
  return ok;
}

// -------- 采集节点（数组路径）↔ 字段映射候选 的联动 --------
let aeArrayPathTimer = null;

// 数组路径变化 → 防抖后重新探测并重建源字段候选
function aeOnArrayPathChanged() {
  if (aeArrayPathTimer) clearTimeout(aeArrayPathTimer);
  aeArrayPathTimer = setTimeout(async () => {
    aeArrayPathTimer = null;
    await _aeLoadEntityFields(true);
    _aeUpdateDatalists();
    _aeUpdateArrayPathHint();
    _aeSyncArrayPathSelect();
  }, 350);
}

// 「从实体属性选节点」下拉：只列 list（数组）节点
function _aeSyncArrayPathSelect(tree) {
  const sel = document.getElementById('aeArrayPathSelect');
  if (!sel) return;
  const arrEl = document.getElementById('attrEditArrayPath');
  const cur = arrEl ? (arrEl.value || '').trim() : '';
  const nodes = (tree || aeNodeTree || []).filter(n => n && n.type === 'list' && n.path);
  nodes.sort((a, b) => String(a.path).localeCompare(String(b.path)));
  const opts = ['<option value="">-- 选择数组节点 --</option>'];
  nodes.forEach(n => {
    opts.push('<option value="' + escAttr(n.path) + '"' + (n.path === cur ? ' selected' : '') + '>'
      + escHtml(n.path) + ' [' + (n.length || 0) + ' 个元素]</option>');
  });
  sel.innerHTML = opts.join('');
  if (cur && nodes.some(n => n.path === cur)) sel.value = cur;
}



// 提示：当前节点下有多少字段进了源字段候选
function _aeUpdateArrayPathHint() {
  const el = document.getElementById('attrEditArrayPathHint');
  if (!el || !attrEditCtx) return;
  const arrEl = document.getElementById('attrEditArrayPath');
  const arrayPath = arrEl ? (arrEl.value || '').trim() : '';
  if (!arrayPath) {
    el.innerHTML = '<span class="hint">未指定节点：下方「字段映射」的源字段候选为实体的'
      + '<b>顶层标量属性</b>。指定数组节点后会改为<b>该节点下元素的字段</b>。</span>';
    return;
  }
  const n = attrEditCtx.nodeFieldCount || 0;
  el.innerHTML = '<span class="hint">节点 <code>' + escHtml(arrayPath) + '</code>'
    + (n ? ' 下共 <b>' + n + '</b> 个字段' : '（未取到元素样本）')
    + '，已并入下方「字段映射」的源字段候选（共 ' + (attrEditCtx.fieldCands || []).length
    + ' 个）；可在下拉里直接选，或点「🌳 从实体属性选择节点」查看完整属性树。</span>';
}

async function refreshAttrEditFields() {
  if (!attrEditCtx) return;
  const status = document.getElementById('attrEditStatus');
  if (status) { status.style.color = ''; status.textContent = '读取实体属性中...'; }
  const ok = await _aeLoadEntityFields(true);
  _aeUpdateDatalists();
  _aeUpdateArrayPathHint();
  _aeSyncArrayPathSelect();
  if (status) status.textContent = ok ? ('已读取 ' + ok + ' 个实体的字段候选') : '未能读取实体属性（实体不可用时可手工填写）';
  showToast(ok ? ('已读取 ' + ok + ' 个实体的字段候选') : '未能读取实体属性（实体不可用时可手工填写）', ok > 0);
}

// -------- 实体属性树 / 节点选择（编辑弹窗内） --------
// 编辑已有类型时，用实体真实属性树辅助填写 array_path 与 extra_json_nodes
let aeNodeTree = [];
let aeNodePickerOpen = false;





// 探测实体下拉：只列启用中的实体（排除待停用行）
function _aeFillNodePickerEntities() {
  const sel = document.getElementById('aeNodePickerEntity');
  if (!sel || !attrEditCtx) return;
  const list = (attrEditCtx.entities || []).filter(e => e.entity_id && !e._disabled);
  const prev = sel.value;
  sel.innerHTML = list.map(e =>
    '<option value="' + escAttr(e.entity_id) + '">' + escHtml(e.entity_id)
    + (e.room ? '（' + escHtml(e.room) + '）' : '') + '</option>').join('');
  if (prev && list.some(e => e.entity_id === prev)) sel.value = prev;
}

async function aeProbeNodes() {
  const sel = document.getElementById('aeNodePickerEntity');
  const meta = document.getElementById('aeNodePickerMeta');
  const head = document.getElementById('aeNodePickerHead');
  const body = document.getElementById('aeNodePickerBody');
  const entityId = sel ? (sel.value || '').trim() : '';
  if (!entityId) {
    if (meta) meta.textContent = '该类型下没有可用实体，请先添加实体再探测';
    return;
  }
  if (meta) meta.textContent = '读取中…';
  try {
    const resp = await fetch(ATTR_STATE_API + '?entity_id=' + encodeURIComponent(entityId));
    const json = await resp.json();
    if (!json.success) {
      aeNodeTree = [];
      if (meta) meta.textContent = '读取失败：' + (json.error || '');
      if (body) body.innerHTML = '';
      return;
    }
    const d = json.data || {};
    aeNodeTree = d.attribute_tree || [];
    if (head) {
      head.innerHTML = '实体 <code>' + escHtml(entityId) + '</code> 状态 <b>'
        + escHtml(String(d.state)) + '</b>；属性节点 ' + aeNodeTree.length + ' 个'
        + (d.last_updated ? '（更新于 ' + escHtml(d.last_updated) + '）' : '');
    }
    if (meta) meta.textContent = aeNodeTree.length ? '' : '该实体没有可用的属性节点';
    aeRenderNodePicker();
    _aeSyncArrayPathSelect(aeNodeTree);
  } catch (err) {
    aeNodeTree = [];
    if (meta) meta.textContent = '读取失败：' + err;
  }
}

function _aeNodeDepth(path) {
  return String(path || '').split('.').length - 1;
}

function aeRenderNodePicker() {
  const body = document.getElementById('aeNodePickerBody');
  if (!body) return;
  if (!aeNodeTree.length) {
    body.innerHTML = '<div class="hint">没有可用节点。可先点「🔍 探测属性树」。</div>';
    return;
  }
  const arrEl = document.getElementById('attrEditArrayPath');
  const curArray = arrEl ? (arrEl.value || '').trim() : '';
  const curNodes = new Set();
  document.querySelectorAll('#attrEditNodesBody input[data-role="node"]').forEach(inp => {
    const p = String(inp.value || '').trim();
    if (p) curNodes.add(p);
  });
  const rows = aeNodeTree.slice().sort((a, b) =>
    String(a.path).localeCompare(String(b.path)));
  body.innerHTML = rows.map(node => {
    const path = String(node.path || '');
    const type = String(node.type || '');
    const depth = _aeNodeDepth(path);
    const isList = type === 'list';
    const isDict = type === 'dict';
    const extra = isList ? ('[' + (node.length || 0) + ' 个元素]')
      : (isDict ? ('{' + ((node.keys || []).length) + ' 个键}') : '');
    let actions = '';
    if (isList) {
      actions += (curArray === path)
        ? '<span style="color:var(--green)">✔ 当前数组路径</span> '
        : '<a href="javascript:void(0)" onclick="aePickNodeAsArrayPath(\'' + escJsAttr(path)
          + '\')" style="color:var(--accent);text-decoration:none">设为数组路径</a> ';
    }
    if (isList || isDict) {
      actions += curNodes.has(path)
        ? '<span style="color:var(--green)">✔ 已在 JSON 节点</span> '
        : '<a href="javascript:void(0)" onclick="aePickNodeAsJsonNode(\'' + escJsAttr(path)
          + '\')" style="color:var(--accent);text-decoration:none">加为 JSON 节点</a> ';
    }
    actions += '<a href="javascript:void(0)" onclick="aePickNodeAsKeyField(\'' + escJsAttr(path)
      + '\')" style="color:var(--text2);text-decoration:none">设为唯一键</a> '
      + '<a href="javascript:void(0)" onclick="aeCopyNodePath(\'' + escJsAttr(path)
      + '\')" style="color:var(--text2);text-decoration:none">复制路径</a>';
    return '<div style="display:flex;align-items:center;gap:6px;padding:2px 0;'
      + 'border-bottom:1px solid var(--border)">'
      + '<span style="padding-left:' + (6 + depth * 14) + 'px;min-width:220px;'
      + 'font-family:monospace">' + escHtml(path) + '</span>'
      + '<span class="hint" style="min-width:130px">' + escHtml(type)
      + (extra ? ' ' + escHtml(extra) : '') + '</span>'
      + '<span style="flex:1">' + actions + '</span></div>';
  }).join('');
}

function aePickNodeAsArrayPath(path) {
  const el = document.getElementById('attrEditArrayPath');
  if (!el) return;
  el.value = path;
  // 触发联动：下方「字段映射」的源字段候选会重建为该节点下元素的字段
  aeOnArrayPathChanged();
  showToast('已设为采集节点：' + path + '（下方源字段候选已随之更新）', true);
  aeRenderNodePicker();
}

function aePickNodeAsKeyField(path) {
  const el = document.getElementById('attrEditKeyField');
  if (!el) return;
  el.value = path;
  showToast('已填入唯一键字段：' + path, true);
  aeRenderNodePicker();
}

function aePickNodeAsJsonNode(path) {
  const tbody = document.getElementById('attrEditNodesBody');
  if (!tbody) {
    showToast('当前模式不使用 JSON 节点', false);
    return;
  }
  const dup = Array.from(tbody.querySelectorAll('input[data-role="node"]'))
    .some(i => (i.value || '').trim() === path);
  if (dup) { showToast('该节点已在列表中', false); return; }
  tbody.insertAdjacentHTML('beforeend', _aeNodeRowHtml(path));
  showToast('已加入 JSON 节点：' + path, true);
  aeRenderNodePicker();
}

function aeCopyNodePath(path) {
  const done = () => showToast('已复制路径：' + path, true);
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(path).then(done).catch(done);
  } else {
    done();
  }
}

// 编辑弹窗最大化 / 还原：实体表格现在有 10 列，非最大化时容易看不全
let attrEditMaxed = false;

function toggleAttrEditMax() {
  const modal = document.getElementById('attrEditModal');
  const btn = document.getElementById('attrEditMaxBtn');
  if (!modal) return;
  attrEditMaxed = !attrEditMaxed;
  if (attrEditMaxed) {
    modal.style.width = '99vw';
    modal.style.maxWidth = '99vw';
    modal.style.height = '96vh';
    modal.style.maxHeight = '96vh';
    modal.style.padding = '10px 14px';
  } else {
    modal.style.width = '90%';
    modal.style.maxWidth = '1040px';
    modal.style.height = '';
    modal.style.maxHeight = '88vh';
    modal.style.padding = '16px 20px';
  }
  if (btn) btn.textContent = attrEditMaxed ? '⤡ 还原' : '⛶ 最大化';
}

function closeAttrEditModal() {
  const overlay = document.getElementById('attrEditOverlay');
  const modal = document.getElementById('attrEditModal');
  if (overlay) overlay.style.display = 'none';
  if (modal) modal.style.display = 'none';
  attrEditCtx = null;
  // 重置节点选择面板状态，避免下次打开时残留上一个类型的属性树
  aeNodePickerOpen = false;
  aeNodeTree = [];
}

async function openAttrEditModal(typeName) {
  const overlay = document.getElementById('attrEditOverlay');
  const modal = document.getElementById('attrEditModal');
  const body = document.getElementById('attrEditBody');
  const status = document.getElementById('attrEditStatus');
  if (!overlay || !modal || !body) return;
  // 弹窗原来放在「属性提取」面板里；从「通讯数据」打开时父面板 display:none，
  // fixed 定位的子元素也跟着不可见。统一挂到 body，任何 tab 都能弹。
  if (overlay.parentNode !== document.body) document.body.appendChild(overlay);
  if (modal.parentNode !== document.body) document.body.appendChild(modal);
  const nameEl = document.getElementById('attrEditTypeName');
  if (nameEl) nameEl.textContent = typeName;
  if (status) { status.style.color = ''; status.textContent = ''; }
  body.innerHTML = '<div class="loading">加载中...</div>';
  overlay.style.display = 'block';
  modal.style.display = 'flex';

  try {
    // attr_type_defs / entity_configs 属于内部表，不能走 db_viewer/data（会 403/空结果）；
    // 这里用专用 detail 接口一次取回类型定义 + 启用中的实体配置。
    const detailResp = await fetch(ATTR_TYPES_API + '?detail=1&type=' + encodeURIComponent(typeName));
    const detail = await detailResp.json();
    if (!detail.success) throw new Error(detail.error || '读取类型定义失败');
    const defRow = detail.def || {};
    if (!defRow.type_name) throw new Error('未找到类型定义「' + typeName + '」');
    const ecs = { rows: detail.entities || [] };

    let cols = null;
    try {
      const resp = await fetch(COLUMNS_API + '?table=' + encodeURIComponent('attr_' + typeName));
      const json = await resp.json();
      if (json.success) cols = (json.data || []).map(c => c.name);
    } catch(e) { cols = null; }

    const nodesRaw = _aeJson(defRow.extra_json_nodes, []);
    // 记下每行的**原始** entity_id：`_aeSyncEntityInputs()` 会把 `entity_id` 覆盖成
    // 输入框里的新值，若直接拿它和输入框比较，永远相等 → 更换实体永远不会被识别。
    (ecs.rows || []).forEach(r => {
      // detail 接口返回的是 entity_configs.id（不是通用浏览接口的 _rowid）；
      // 缺少 _rowid 会导致差异比较把所有已有实体误判为「待新增」，停用/更换实体失效。
      if (r._rowid === undefined || r._rowid === null) r._rowid = r.id;
      r._origId = r.entity_id || '';
      // collect_weekdays 后端存 0=周一..6=周日；界面统一用 1=周一..7=周日
      r._weekdaysInput = _aeWeekdaysToInput(r.collect_weekdays || '');
      // 原始值快照：saveAttrEdit 开头会先 _aeSyncEntityInputs() 把 ctx.entities 改成输入值，
      // 必须拿快照比较才知道真正改了哪些字段
      r._orig = {
        entity_id: r.entity_id || '', room: r.room || '',
        collect_mode: r.collect_mode || 'poll',
        collect_interval: r.collect_interval,
        collect_time: r.collect_time || '',
        collect_weekdays: r.collect_weekdays || '',
        collect_on_start: r.collect_on_start || 0,
        array_path: r.array_path || '', key_field: r.key_field || '',
        compare_limit: r.compare_limit, decimal_places: r.decimal_places,
        autofill: r.autofill,
      };
    });
    attrEditCtx = {
      typeName: typeName,
      defRow: defRow,
      entities: ecs.rows || [],
      fieldCands: [],
      nodeCands: [],
      mapping: _aeJson(defRow.field_mapping, {}),
      types: _aeJson(defRow.field_types, {}),
      extras: _aeNormalizeExtras(_aeJson(defRow.extra_fields, {})),
      nodes: Array.isArray(nodesRaw) ? nodesRaw.slice() : [],
      mode: defRow.mode || 'fields',
      table: 'attr_' + typeName,
      existingCols: cols,
    };
    await _aeLoadEntityFields(true);
    _aeRender();
    if (cols === null && status) {
      status.style.color = 'var(--orange)';
      status.textContent = '⚠ 未读到数据表结构，为避免误判已阻止保存';
    }
  } catch(e) {
    body.innerHTML = '<div class="empty">加载失败: ' + escHtml(e && e.message ? e.message : e) + '</div>';
  }
}

// collect_weekdays 后端内部口径 0=周一..6=周日；界面统一用 1=周一..7=周日
function _aeWeekdaysToInput(raw) {
  const s = String(raw == null ? '' : raw).trim();
  if (!s) return '';
  const parts = s.split(/[,，;；\s]+/).filter(Boolean);
  if (!parts.length) return '';
  if (!parts.every(x => /^[0-6]$/.test(x))) return s;
  return parts.map(x => String(parseInt(x, 10) + 1)).join(',');
}

function _aeRender() {
  const ctx = attrEditCtx;
  const body = document.getElementById('attrEditBody');
  if (!ctx || !body) return;
  // 重渲染前先把表格里未保存的编辑收回 ctx，避免「添加 / 删除行」时丢失输入
  if (typeof _aeSyncEntityInputs === 'function') _aeSyncEntityInputs();
  const isComm = ctx.mode === 'comm';
  const isListLike = ctx.mode === 'list' || ctx.mode === 'multi' || isComm;
  const S = _AE_INPUT;
  const cell = 'padding:3px 6px;border-bottom:1px solid var(--border)';
  const th = 'text-align:left;' + cell;
  const def = ctx.defRow;
  const num = (v, d) => (v === null || v === undefined || v === '') ? d : v;
  let h = '';

  h += '<div class="hint" style="margin-bottom:10px">保存依赖 <b>「数据库浏览」+「数据库修改」</b> 两个开关；采集侧每轮都从数据库读取配置，<b>改完立即生效（无需重启 HA）</b>。</div>';

  // ---- 采集参数 ----
  h += '<div class="step" style="margin-top:0">';
  h += '<h4>采集参数</h4>';
  h += '<div class="form-row">';
  h += '<div><label>类型名（不可改）</label><input readonly value="' + escAttr(ctx.typeName) + '" style="' + S + ';width:200px;opacity:.65"></div>';
  h += '<div><label>模式（不可改）</label><input readonly value="' + escAttr(_AE_MODE_LABELS[ctx.mode] || ctx.mode) + '" style="' + S + ';width:140px;opacity:.65"></div>';
  h += '</div>';
  // 采集节点 / 唯一键 / 去重窗口 / 小数位已下移到「实体采集参数」，每个实体各自设置
  h += '<div class="hint" style="margin-top:6px">'
    + '采集节点（数组路径）、唯一键字段、对比最近条数、小数位数都已下移到下方的'
    + '<b>「实体采集参数」</b>，<b>每个实体各自设置</b>。'
    + (isComm ? '通讯字段映射也改为点每个实体行的「编辑」按钮设置。' : '')
    + '</div>';
  h += '</div>';

  // ---- 字段映射（通讯模式不在类型级渲染：改由每个实体行的「编辑」各自设置）----
  if (!isComm) {
    h += '<div class="step" style="margin-top:12px">';
    h += '<h4>字段映射（源字段 → 目标列）</h4>';
    h += '<div class="hint">目标列名可改：<b>新列会自动补建</b>到数据表；改列名<b>不会删除旧列</b>，旧数据仍保留在旧列中。</div>';
    h += '<table style="width:100%;border-collapse:collapse;font-size:12px"><thead><tr>';
    h += '<th style="' + th + '">源字段</th><th style="' + th + '">目标列名</th><th style="' + th + ';width:110px">类型</th>';
    h += '<th style="' + th + ';width:50px"></th></tr></thead><tbody id="attrEditMappingBody"></tbody></table>';
    h += '<div style="margin-top:6px"><button class="btn-accent" onclick="_aeAddMappingRow()" style="font-size:12px">➕ 添加映射行</button></div>';
    h += '</div>';
  }

  // ---- 附加标量字段（通讯模式不使用）----
  if (!isComm) {
    h += '<div class="step" style="margin-top:12px">';
    h += '<h4>附加标量字段 — 独立列</h4>';
    h += '<div class="hint">从实体属性额外取标量值写入独立列（仅最新一条记录保留）。</div>';
    h += '<table style="width:100%;border-collapse:collapse;font-size:12px"><thead><tr>';
    h += '<th style="' + th + '">源字段路径</th><th style="' + th + '">目标列名</th><th style="' + th + ';width:110px">类型</th><th style="' + th + ';width:50px"></th>';
    h += '</tr></thead><tbody id="attrEditExtraBody"></tbody></table>';
    h += '<div style="margin-top:6px"><button class="btn-accent" onclick="_aeAddExtraRow()" style="font-size:12px">➕ 添加附加字段</button></div>';
    h += '</div>';

    h += '<div class="step" style="margin-top:12px">';
    h += '<h4>附加标量字段 — JSON 节点</h4>';
    h += '<div class="hint">整个 dict/list 节点以 JSON 存入 extra_json 列，子字段变化自动适应。</div>';
    h += '<table style="width:100%;border-collapse:collapse;font-size:12px"><thead><tr>';
    h += '<th style="' + th + '">节点路径</th><th style="' + th + ';width:50px"></th>';
    h += '</tr></thead><tbody id="attrEditNodesBody"></tbody></table>';
    h += '<div style="margin-top:6px"><button class="btn-accent" onclick="_aeAddNodeRow()" style="font-size:12px">➕ 添加 JSON 节点</button></div>';
    h += '</div>';
  }

  // ---- 实体采集参数 ----
  h += '<div class="step" style="margin-top:12px">';
  const entList = ctx.entities || [];
  const entOld = entList.filter(e => !e._isNew).length;
  const entNew = entList.filter(e => e._isNew).length;
  h += '<h4>实体采集参数（' + entOld + ' 个启用实体'
    + (entNew ? '，待新增 ' + entNew + ' 个' : '') + '）</h4>';
  h += '<div style="margin-bottom:6px;display:flex;align-items:center;gap:6px;flex-wrap:wrap">';
  h += '<button class="btn-green" onclick="aeAddEntityRow()">➕ 添加实体</button>';
  h += '<button class="btn-accent" onclick="aeBatchAddEntities()">📋 批量添加</button>';
  h += '<span class="hint">同一类型可挂多个实体；它们采集到<b>同一张表</b>，'
    + '新实体保存后从下一轮采集开始写入</span>';
  h += '</div>';
  {
    h += '<table style="width:100%;border-collapse:collapse;font-size:12px"><thead><tr>';
    h += '<th style="' + th + '">实体</th><th style="' + th + ';width:100px">房间</th>'
      + '<th style="' + th + ';width:150px">采集方式</th>'
      + '<th style="' + th + ';width:185px">间隔(分钟) / 时间</th>'
      + '<th style="' + th + ';width:185px">周几 / 补采</th>'
      + '<th style="' + th + ';width:200px">采集节点（数组路径）</th>'
      + '<th style="' + th + ';width:150px">唯一键字段</th>'
      + '<th style="' + th + ';width:110px">对比最近条数</th>'
      + '<th style="' + th + ';width:100px">小数位数</th>'
      + '<th style="' + th + ';width:96px">自动回填</th>'
      + '<th style="' + th + ';width:140px">字段映射</th>'
      + '<th style="' + th + ';width:76px">操作</th>';
    h += '</tr></thead><tbody id="attrEditEntityBody">';
    if (!entList.length) {
      h += '<tr><td colspan="12" class="hint" style="padding:8px">该类型下暂无实体，'
        + '点上方「➕ 添加实体」新增。</td></tr>';
    }
    entList.forEach((e, i) => {
      const cm = e.collect_mode || 'poll';
      h += '<tr data-idx="' + i + '"' + (e._isNew ? ' data-new="1"' : '')
        + (e._disabled ? ' style="opacity:.45"' : '') + '>';
      h += '<td style="' + cell + '"><input data-role="entity_id" value="' + escAttr(e.entity_id || '') + '" placeholder="sensor.xxx" style="' + S + ';font-family:monospace"></td>';
      h += '<td style="' + cell + '"><input data-role="room" value="' + escAttr(e.room || '') + '" style="' + S + '"></td>';
      h += '<td style="' + cell + '"><select data-role="collect_mode" style="' + S + '" onchange="aeSyncRowCollectMode(this)">' +
        '<option value="event"' + (cm === 'event' ? ' selected' : '') + '>event（状态变化）</option>' +
        '<option value="poll"' + (cm === 'poll' ? ' selected' : '') + '>poll（定时轮询）</option>' +
        '<option value="daily"' + (cm === 'daily' ? ' selected' : '') + '>daily（每日指定时间）</option></select></td>';
      const isDailyRow = (cm === 'daily');
      h += '<td style="' + cell + '">'
        + '<input data-role="interval" type="number" min="1" max="1440" value="' + escAttr(num(e.collect_interval, 30)) + '"'
        + ' style="' + S + (isDailyRow ? ';display:none' : '') + '">'
        + '<input data-role="collect_time" type="text" placeholder="06:00,18:00" value="' + escAttr(e.collect_time || '') + '"'
        + ' title="每日采集时间 HH:MM，多个用逗号分隔（最多 12 个）" style="' + S + (isDailyRow ? '' : ';display:none') + '">'
        + '</td>';
      h += '<td style="' + cell + '">'
        + '<input data-role="collect_weekdays" type="text" list="aeWeekdayList" placeholder="每天/工作日/1,3,5"'
        + ' value="' + escAttr(e._weekdaysInput !== undefined ? e._weekdaysInput : _aeWeekdaysToInput(e.collect_weekdays || '')) + '"'
        + ' title="可选：留空=每天；工作日 / 周末 / 1,3,5（1=周一..7=周日）"'
        + ' style="' + S + (isDailyRow ? '' : ';display:none') + '">'
        + '<label style="display:' + (isDailyRow ? 'inline-flex' : 'none') + ';align-items:center;gap:3px;font-size:11px;margin-left:4px;white-space:nowrap"'
        + ' title="HA 重启或错过时间点后，若今天已过的时间点尚未采集，立即补采一次">'
        + '<input type="checkbox" data-role="collect_on_start"' + (Number(e.collect_on_start) ? ' checked' : '') + '>补采</label>'
        + '</td>';
      // 采集节点（实体级 array_path）：选项来自该实体自己的属性树里的数组节点
      const nodeList = (ctx.entityNodes && ctx.entityNodes[e.entity_id]) || [];
      const curNode = String(e.array_path || '');
      let nodeOpts = '<option value="">（继承类型级' + (def.array_path ? '：' + escHtml(def.array_path) : '') + '）</option>';
      if (curNode && !nodeList.some(n => n.path === curNode)) {
        nodeOpts += '<option value="' + escAttr(curNode) + '" selected>' + escHtml(curNode) + '（当前，未探测到）</option>';
      }
      nodeList.forEach(n => {
        nodeOpts += '<option value="' + escAttr(n.path) + '"' + (n.path === curNode ? ' selected' : '')
          + '>' + escHtml(n.path) + ' [' + (n.length || 0) + ']</option>';
      });
      h += '<td style="' + cell + '"><select data-role="array_path" style="' + S + '"'
        + (isListLike ? '' : ' disabled') + ' onchange="aeOnEntityNodeChanged(this)">'
        + nodeOpts + '</select></td>';
      // 唯一键字段 / 对比最近条数 / 小数位数：同样是实体级（留空 / 0 / -2 = 继承类型级）
      // 唯一键是「源字段名」（数组元素里的字段），所以候选必须来自**该实体自己的节点**，
      // 因此每行挂一个独立 datalist（由 _aeLoadEntityFields 按各自节点填充）。
      h += '<td style="' + cell + '">'
        + '<datalist id="aeKeyList_' + i + '"></datalist>'
        + '<input data-role="key_field" list="aeKeyList_' + i + '" value="'
        + escAttr(e.key_field || '') + '" placeholder="' + (def.key_field
          ? '继承：' + escAttr(def.key_field) : '源字段名（该节点下）')
        + '" style="' + S + '"' + (isListLike ? '' : ' disabled') + '></td>';
      const eCl = Number(e.compare_limit || 0);
      h += '<td style="' + cell + '"><input data-role="compare_limit" type="number" min="0" max="200000" value="'
        + escAttr(eCl > 0 ? eCl : '') + '" placeholder="继承：' + escAttr(num(def.compare_limit, 30))
        + '" style="' + S + '"></td>';
      const eDp = (e.decimal_places === null || e.decimal_places === undefined)
        ? -2 : Number(e.decimal_places);
      h += '<td style="' + cell + '"><input data-role="decimal_places" type="number" min="-1" max="6" value="'
        + escAttr(eDp >= -1 ? eDp : '') + '" placeholder="继承：' + escAttr(num(def.decimal_places, 2))
        + '" style="' + S + '"></td>';
      // 自动回填：采集时用本地归属地库 / 坐标表 / 通讯录补全空字段（仅通讯模式有意义）
      const eAf = (e.autofill === null || e.autofill === undefined) ? 1 : Number(e.autofill);
      h += '<td style="' + cell + ';text-align:center">'
        + '<label style="display:inline-flex;align-items:center;gap:4px;cursor:pointer" title="'
        + escAttr(isComm
            ? '开启后：采集每行前用它自己的号码补「归属地/运营商/姓名」，用地名补「坐标」；只填空值，不覆盖源数据。'
            : '仅通讯数据（comm）模式生效。') + '">'
        + '<input type="checkbox" data-role="autofill"' + (eAf ? ' checked' : '')
        + (isComm ? '' : ' disabled') + '>'
        + '<span style="font-size:11px;color:var(--text2)">'
        + (isComm ? (eAf ? '开' : '<span style="color:#e67e22">关</span>') : '不适用')
        + '</span></label></td>';
      let ownMap = {};
      try { ownMap = e.field_mapping ? JSON.parse(e.field_mapping) : {}; } catch (err) { ownMap = {}; }
      const ownCnt = Object.keys(ownMap).length;
      const _pre = commPresetOf(e.entity_id);
      h += '<td style="' + cell + '">'
        + (e._isNew
            ? '<span class="hint">保存后可设置</span>'
            : (ownCnt
                ? '<span style="color:var(--accent)">自定义 ' + ownCnt + ' 项</span>'
                : (_pre
                    ? '<span style="color:var(--green)" title="按实体 ID 后缀自动套用内置映射">内置：'
                      + escHtml(_pre.label) + '</span>'
                    : '<span class="hint">继承类型级</span>'))
              + ' <a href="javascript:void(0)" onclick="aeOpenEntityMapping(' + i + ')" '
              + 'style="color:var(--accent);text-decoration:none">编辑</a>')
        + '</td>';
      const rowTag = e._isNew
        ? '<span class="hint">待新增</span> '
        : (e._disabled ? '<span style="color:var(--accent)">待停用</span> ' : '');
      h += '<td style="' + cell + '">' + rowTag
        + '<a href="javascript:void(0)" onclick="aeRemoveEntityRow(' + i + ')" '
        + 'style="color:var(--accent);text-decoration:none" title="'
        + (e._isNew ? '移除这一待新增行'
                    : (e._disabled ? '取消停用，恢复该实体的采集'
                                   : '停用该实体的本类型采集（软删，历史数据保留）'))
        + '">' + (e._disabled ? '↩ 恢复' : '🗑 删除') + '</a></td>';
      h += '</tr>';
    });
    h += '</tbody></table>';
    h += '<div class="hint">poll 模式按间隔定时采集，event 模式在实体状态变化时采集，daily 模式在每日指定时间采集（支持多个时间点 / 周几限制 / 启动补采）。'
      + '<br><b>内置预设</b>：实体 ID 末段以 <code>_calls</code> / <code>_sms</code> / '
      + '<code>_traffic</code> 结尾时，会自动套用对应的数组节点与字段映射'
      + '（如 <code>*_traffic</code> → 节点「上网会话清单」，'
      + '<code>volume_mb→traffic_usage</code>、<code>business_type→traffic_type</code>），'
      + '<b>开箱即用、无需配置</b>；优先级为「实体级配置 &gt; 内置预设 &gt; 类型级配置」，'
      + '三层是<b>整体</b>关系——命中上层就<b>完全取代</b>下层（例如流量实体走内置预设时，'
      + '不会再混入类型级里属于通话的字段）。一旦在某行手工配了就以手工的为准。'
      + '<br><b>采集节点</b>是<b>每个实体各自</b>的数组路径（如 <code>data.records</code>）：'
      + '同一类型下各实体的数据形状往往不同（如 <code>xxx_traffic</code> / <code>xxx_sms</code> / '
      + '<code>xxx_calls</code>），各自选自己的节点即可；留空 = 继承类型级（'
      + escHtml(def.array_path || '未设置') + '）。'
      + '<br><b>自动回填</b>（仅通讯模式）：勾选后，采集每写一行前会用本地库补全空字段 —— '
      + '按号码补「对方归属地 / 运营商 / 姓名」，按地名补「对方坐标 / 我的坐标」。'
      + '<b>只填空值</b>，源数据已给出的内容不会被覆盖；归属地与坐标来自集成内置库，'
      + '姓名来自你在「通讯数据查询」页导入的<b>通讯录</b>。关掉则完全不回填。'
      + '<br><b>唯一键字段 / 对比最近条数 / 小数位数</b>同样是<b>每个实体各自</b>的：'
      + '留空（或 0 / 空）即继承类型级，该行输入框的占位符会显示当前继承值。'
      + '<br><b>唯一键字段填的是「源字段名」</b>（即<b>该实体采集节点下数组元素里的字段</b>，'
      + '如 <code>call_time</code>、<code>b_when</code>），<b>不是数据库列名</b>——'
      + '去重时是拿它到数组元素里取值，再经字段映射落到目标列。'
      + '候选已按该实体的采集节点自动填充，改节点后会自动刷新。'
      + '若填了该节点下不存在的字段，采集时会自动回退到时间列并在日志里提示。'
      + '<br>「对比最近条数」= 去重窗口（按唯一键回查最近 N 条判断已存在，命中则更新、未命中才插入）；'
      + '小数位数对数值列生效' + (isComm ? '，通讯模式建议不小于<b>单次同步的最大批量</b>（通常 ≥1000）' : '') + '。'
      + '<br><b>字段映射</b>点该行的「编辑」打开：面板里的<b>源字段候选会按该实体的采集节点刷新</b>，'
      + '直接选该节点下的字段就行。通讯模式的<b>归属人 person_key</b> 也在该面板设置，'
      + '可填字段名或 <code>=pobaby</code> 固定值；留空由后端默认。'
      + '多个实体写的是<b>同一张表</b>，各映射各自的源字段。'
      + '<br><b>实体 ID 可直接修改</b>（更换被采集的实体）：保存时会校验实体是否存在；'
      + '旧数据保留在原表中不迁移，新实体从下一轮采集开始写入。'
      + '<br>「🗑 删除」把该实体的<b>本类型采集配置</b>停用（软删，不影响其它类型），保存后生效。</div>';
    // 实体级字段映射编辑区（点表格行尾「编辑」展开）
    h += '<div id="aeEntMappingBox" style="display:none;margin-top:8px;padding:8px;'
      + 'border:1px solid var(--border);border-radius:6px;background:var(--bg2)">';
    h += '<div id="aeEntMappingHead" style="margin-bottom:6px"></div>';
    h += '<table style="width:100%;border-collapse:collapse;font-size:12px"><thead><tr>';
    h += '<th style="' + th + '">目标列</th><th style="' + th + '">源字段（或 =固定值）</th>'
      + '<th style="' + th + ';width:70px">类型</th></tr></thead><tbody id="aeEntMappingBody"></tbody></table>';
    h += '<div style="margin-top:6px">'
      + '<button class="btn-green" onclick="aeSaveEntityMapping()">💾 保存该实体的映射</button> '
      + '<button class="btn-accent" onclick="aeClearEntityMapping()">↩ 清除（改回继承）</button> '
      + '<button class="btn-accent" onclick="aeCloseEntityMapping()">✕ 关闭</button></div>';
    h += '</div>';
  }
  h += '</div>';

  h += '<datalist id="attrEditFieldList"></datalist>';
  h += '<datalist id="attrEditNodeList"></datalist>';
  h += '<datalist id="aeWeekdayList"><option value="每天"></option><option value="工作日"></option>'
    + '<option value="周末"></option><option value="1,3,5"></option>'
    + '<option value="周一,周三,周五"></option></datalist>';

  body.innerHTML = h;

  const mTbody = document.getElementById('attrEditMappingBody');
  if (mTbody) {
    if (isComm) {
      COMM_FIELD_DEFS.forEach(d2 => {
        mTbody.insertAdjacentHTML('beforeend', _aeMappingRowHtml(_aeSrcForTarget(ctx.mapping, d2[0]), d2[0], d2[2], d2[0]));
      });
    } else {
      Object.keys(ctx.mapping).forEach(src => {
        const target = ctx.mapping[src];
        mTbody.insertAdjacentHTML('beforeend', _aeMappingRowHtml(src, target, ctx.types[target] || 'REAL', ''));
      });
    }
  }
  const xTbody = document.getElementById('attrEditExtraBody');
  if (xTbody) {
    Object.keys(ctx.extras).forEach(src => {
      const target = ctx.extras[src];
      xTbody.insertAdjacentHTML('beforeend', _aeExtraRowHtml(src, target, ctx.types[target] || 'TEXT'));
    });
  }
  const nTbody = document.getElementById('attrEditNodesBody');
  if (nTbody) ctx.nodes.forEach(p => nTbody.insertAdjacentHTML('beforeend', _aeNodeRowHtml(p)));

  _aeUpdateDatalists();

  // 重渲染会重建 DOM：恢复节点下拉选中值、字段提示，以及面板展开状态
  _aeSyncArrayPathSelect();
  _aeUpdateArrayPathHint();
  if (aeNodePickerOpen) {
    const picker = document.getElementById('aeNodePicker');
    if (picker) {
      picker.style.display = 'block';
      _aeFillNodePickerEntities();
      aeRenderNodePicker();
    }
  }
}

async function saveAttrEdit() {
  const ctx = attrEditCtx;
  if (!ctx) return;
  const status = document.getElementById('attrEditStatus');
  const setStatus = t => { if (status) status.textContent = t || ''; };
  if (ctx.existingCols === null) {
    showToast('未读到数据表结构，无法安全校验新增列，已阻止保存', false);
    return;
  }
  const isComm = ctx.mode === 'comm';
  const isListLike = ctx.mode === 'list' || ctx.mode === 'multi' || isComm;
  const errs = [];
  const val = (el) => (el && el.value !== undefined ? el.value : '');

  // 1) 字段映射
  const mapping = {};
  const types = {};
  document.querySelectorAll('#attrEditMappingBody tr').forEach(tr => {
    const src = val(tr.querySelector('input[data-role="src"]')).trim();
    if (isComm) {
      const target = tr.getAttribute('data-target') || '';
      if (!src) return;                                  // 留空 = 不采集该列
      if (mapping[src] !== undefined) { errs.push('通讯映射：取值「' + src + '」被多个目标列共用'); return; }
      mapping[src] = target;
      return;
    }
    const target = val(tr.querySelector('input[data-role="target"]')).trim();
    const type = val(tr.querySelector('select[data-role="type"]')) || 'REAL';
    if (!src && !target) return;                         // 空行忽略
    if (!src) { errs.push('目标列「' + target + '」缺少源字段'); return; }
    if (!target) { errs.push('源字段「' + src + '」缺少目标列名'); return; }
    if (mapping[src] !== undefined) { errs.push('源字段「' + src + '」重复'); return; }
    mapping[src] = target;
    types[target] = type;
  });

  // 2) 附加字段 / JSON 节点（通讯模式不使用）
  const extras = {};
  if (!isComm) {
    document.querySelectorAll('#attrEditExtraBody tr').forEach(tr => {
      const src = val(tr.querySelector('input[data-role="src"]')).trim();
      if (!src) return;
      const target = val(tr.querySelector('input[data-role="target"]')).trim() || src.replace(/\./g, '_');
      const type = val(tr.querySelector('select[data-role="type"]')) || 'TEXT';
      extras[src] = target;
      types[target] = type;
    });
  }
  const nodes = [];
  document.querySelectorAll('#attrEditNodesBody input[data-role="node"]').forEach(inp => {
    const p = String(inp.value || '').trim();
    if (p && nodes.indexOf(p) < 0) nodes.push(p);
  });

  // 3) 采集参数校验：这些项已全部下移到「实体采集参数」，
  //    取值优先级为「实体级 → 内置预设（按实体 ID 后缀）→ 类型级」，
  //    三者都取不到才算错（不能只看实体级，否则预设/类型级兜底时会被误报）。
  _aeSyncEntityInputs();
  (ctx.entities || []).forEach(e => {
    if (!e.entity_id || e._disabled) return;
    if ((e.collect_mode || 'poll') === 'daily' && !String(e.collect_time || '').trim()) {
      errs.push('实体「' + e.entity_id + '」为 daily 模式但未填写采集时间（HH:MM，多个用逗号分隔）');
    }
  });
  const defArrPath = String((ctx.defRow && ctx.defRow.array_path) || '').trim();
  const defKeyField = String((ctx.defRow && ctx.defRow.key_field) || '').trim();
  if (isListLike) {
    (ctx.entities || []).forEach(e => {
      if (!e.entity_id || e._disabled) return;
      const pre = commPresetOf(e.entity_id);
      if (!(String(e.array_path || '').trim() || (pre && pre.arrayPath) || defArrPath)) {
        errs.push('实体「' + e.entity_id + '」的采集节点为空'
          + '（实体级、内置预设、类型级均未设置）');
      }
      if (!(String(e.key_field || '').trim() || (pre && pre.keyField) || defKeyField)) {
        errs.push('实体「' + e.entity_id + '」的唯一键字段为空'
          + '（实体级、内置预设、类型级均未设置）');
      }
    });
  }

  // 4) 新增目标列校验（列名须能通过 alter_table 的标识符校验）
  const wanted = [];
  Object.keys(mapping).forEach(src => wanted.push({ raw: mapping[src], type: types[mapping[src]] || (isComm ? 'TEXT' : 'REAL') }));
  Object.keys(extras).forEach(src => wanted.push({ raw: extras[src], type: types[extras[src]] || 'TEXT' }));
  const addCols = [];
  wanted.forEach(w => {
    const col = _aeNormCol(w.raw);
    if (!_aeValidCol(col)) {
      errs.push('目标列名「' + w.raw + '」含非法字符：支持中文/英文字母/数字/下划线，且不能以数字开头（无法自动补列）');
      return;
    }
    if (ctx.existingCols.indexOf(col) < 0 && !addCols.some(x => x.col === col)) addCols.push({ col: col, type: w.type });
  });
  if (errs.length) {
    showToast(errs[0] + (errs.length > 1 ? '（共 ' + errs.length + ' 项，已中止保存）' : ''), false);
    setStatus('校验未通过，未写入数据库');
    return;
  }

  // 5) 差异计算
  const def = ctx.defRow;
  const defUpdates = [];
  const num = (v, d) => (v === null || v === undefined || v === '') ? d : Number(v);
  // 类型级的 array_path / key_field / compare_limit / decimal_places 已下移到实体行，
  // 此处不再改动它们（保留库中原值，继续作为实体级的兜底默认）。
  // 通讯模式的字段映射同理：已改由每个实体的「编辑」各自设置，
  // 类型级的 field_mapping 仅作兜底保留，**不能**在这里被空 mapping 覆盖掉。
  if (!isComm) {
    if (!_aeSame(_aeJson(def.field_mapping, {}), mapping)) {
      defUpdates.push(['field_mapping', JSON.stringify(mapping)]);
    }
    if (!_aeSame(_aeJson(def.field_types, {}), types)) {
      defUpdates.push(['field_types', JSON.stringify(types)]);
    }
  }
  if (!isComm && !_aeSame(_aeNormalizeExtras(_aeJson(def.extra_fields, {})), extras)) {
    defUpdates.push(['extra_fields', Object.keys(extras).length ? JSON.stringify(extras) : '']);
  }
  const oldNodes = _aeJson(def.extra_json_nodes, []);
  if (!isComm && !_aeSame(Array.isArray(oldNodes) ? oldNodes : [], nodes)) {
    defUpdates.push(['extra_json_nodes', nodes.length ? JSON.stringify(nodes) : '']);
  }

  // 6) 实体参数差异（含新增 / 更换 / 停用被采集的实体）
  const entUpdates = [];
  const entRenames = [];
  const entAdds = [];        // 待新增的实体（表格里「待新增」的行）
  const entDisables = [];    // 待停用的实体（点了「🗑 删除」但未保存）
  const seenIds = new Set();
  let entError = '';
  document.querySelectorAll('#attrEditEntityBody tr[data-idx]').forEach(tr => {
    if (entError) return;
    const idx = parseInt(tr.getAttribute('data-idx'));
    const orig = ctx.entities[idx];
    if (!orig) return;
    // 已点「删除」的已有实体：保存时只做停用（enabled=0），不再当作新增/更新
    if (orig._disabled && !orig._isNew) {
      entDisables.push({ rowId: orig._rowid, entityId: orig._origId || orig.entity_id || '' });
      return;
    }
    const newId = val(tr.querySelector('input[data-role="entity_id"]')).trim();
    if (!newId) { entError = '第 ' + (idx + 1) + ' 行的实体 ID 不能为空'; return; }
    if (seenIds.has(newId)) { entError = '实体 ID 重复：' + newId; return; }
    seenIds.add(newId);
    const room = val(tr.querySelector('input[data-role="room"]')).trim();
    const cm = val(tr.querySelector('select[data-role="collect_mode"]')) || 'poll';
    const interval = parseInt(val(tr.querySelector('input[data-role="interval"]'))) || 30;
    const timeEnt = val(tr.querySelector('input[data-role="collect_time"]')).trim();
    const wdEnt = val(tr.querySelector('input[data-role="collect_weekdays"]')).trim();
    const cosEl = tr.querySelector('input[data-role="collect_on_start"]');
    const cosEnt = cosEl ? (cosEl.checked ? 1 : 0) : 0;
    const arrPathEnt = val(tr.querySelector('select[data-role="array_path"]')).trim();
    const kfEnt = val(tr.querySelector('input[data-role="key_field"]')).trim();
    const clEnt = parseInt(val(tr.querySelector('input[data-role="compare_limit"]')) || '0', 10) || 0;
    const dpRaw = val(tr.querySelector('input[data-role="decimal_places"]')).trim();
    const dpEnt = dpRaw === '' ? -2 : (parseInt(dpRaw, 10) >= -1 ? parseInt(dpRaw, 10) : -2);
    // 自动回填开关（复选框，默认勾选）
    const afEl = tr.querySelector('input[data-role="autofill"]');
    const afEnt = afEl ? (afEl.checked ? 1 : 0) : 1;

    // 新增行：没有 _rowid（已有实体 detail 接口返回 id，已映射为 _rowid）
    if (orig._isNew || orig._rowid === undefined || orig._rowid === null || orig._rowid === '') {
      entAdds.push({ entityId: newId, room: room, collectMode: cm, interval: interval,
                     collectTime: timeEnt, collectWeekdays: wdEnt, collectOnStart: cosEnt,
                     arrayPath: arrPathEnt, keyField: kfEnt,
                     compareLimit: clEnt, decimalPlaces: dpEnt, autofill: afEnt });
      return;
    }
    // 原始快照：saveAttrEdit 开头 _aeSyncEntityInputs 已把 ctx.entities 改成输入值，
    // 直接拿 orig 比较永远相等 → 必须用打开弹窗时保存的 _orig 快照
    const o = orig._orig || orig;
    // 用 _origId 比较（entity_id 已被 _aeSyncEntityInputs 同步成新值，不能用）
    const oldId = (orig._origId !== undefined) ? orig._origId : (o.entity_id || '');
    if (oldId !== newId) {
      entRenames.push({ rowId: orig._rowid, oldId: oldId, newId: newId });
    }
    if ((o.room || '') !== room) entUpdates.push({ rowId: orig._rowid, column: 'room', value: room, ent: orig.entity_id });
    if ((o.collect_mode || 'poll') !== cm) entUpdates.push({ rowId: orig._rowid, column: 'collect_mode', value: cm, ent: orig.entity_id });
    if (String(o.collect_time || '') !== timeEnt) entUpdates.push({ rowId: orig._rowid, column: 'collect_time', value: timeEnt, ent: orig.entity_id });
    // 周几：界面用 1~7（1=周一），后端存 0~6；按界面口径比较，改动时提交界面值由后端规范化
    if (_aeWeekdaysToInput(o.collect_weekdays || '') !== wdEnt) {
      entUpdates.push({ rowId: orig._rowid, column: 'collect_weekdays', value: wdEnt, ent: orig.entity_id });
    }
    if (Number(o.collect_on_start || 0) !== cosEnt) entUpdates.push({ rowId: orig._rowid, column: 'collect_on_start', value: cosEnt, ent: orig.entity_id });
    // 采集节点等实体级参数：空串 / 哨兵值 = 清除，回退类型级
    if (String(o.array_path || '') !== arrPathEnt) {
      entUpdates.push({ rowId: orig._rowid, column: 'array_path', value: arrPathEnt, ent: orig.entity_id });
    }
    if (String(o.key_field || '') !== kfEnt) {
      entUpdates.push({ rowId: orig._rowid, column: 'key_field', value: kfEnt, ent: orig.entity_id });
    }
    if (Number(o.compare_limit || 0) !== clEnt) {
      entUpdates.push({ rowId: orig._rowid, column: 'compare_limit', value: clEnt, ent: orig.entity_id });
    }
    const dpOrig = (o.decimal_places === null || o.decimal_places === undefined)
      ? -2 : Number(o.decimal_places);
    if (dpOrig !== dpEnt) {
      entUpdates.push({ rowId: orig._rowid, column: 'decimal_places', value: dpEnt, ent: orig.entity_id });
    }
    if (Number(o.collect_interval === null || o.collect_interval === undefined ? 30 : o.collect_interval) !== interval) {
      entUpdates.push({ rowId: orig._rowid, column: 'collect_interval', value: interval, ent: orig.entity_id });
    }
    // 自动回填开关（列缺失 / 未读过时按「开」处理）
    const afOrig = (o.autofill === null || o.autofill === undefined)
      ? 1 : Number(o.autofill);
    if (afOrig !== afEnt) {
      entUpdates.push({ rowId: orig._rowid, column: 'autofill', value: afEnt, ent: orig.entity_id });
    }
  });
  if (entError) { showToast(entError, false); return; }

  // 6.0) 新增的实体同样先确认存在，避免写入无效 ID
  for (const a of entAdds) {
    try {
      const resp = await fetch(ATTR_STATE_API + '?entity_id=' + encodeURIComponent(a.entityId));
      const json = await resp.json();
      if (!json.success) {
        showToast('实体「' + a.entityId + '」不存在或不可用，未保存', false);
        return;
      }
    } catch (e) { /* 接口异常时不阻断，交由后端约束兜底 */ }
  }

  // 6.1) 更换实体：不在这里预校验、也不塞进 entUpdates。
  //   改由执行阶段调用专用接口（按 entity_id + attr_type 定位，后端校验存在性与冲突），
  //   失败时能拿到**明确的原因**，而不是被一句「实体不存在」拦下却不知所以。
  if (!defUpdates.length && !addCols.length && !entUpdates.length
      && !entAdds.length && !entDisables.length && !entRenames.length) {
    showToast('没有需要保存的改动', true);
    return;
  }

  let msg = '确定保存对「' + ctx.typeName + '」的修改？';
  if (defUpdates.length) msg += '\n\n类型定义更新：' + defUpdates.map(u => u[0]).join('、');
  if (addCols.length) msg += '\n\n数据表 ' + ctx.table + ' 新增列：' + addCols.map(c => c.col + '(' + c.type + ')').join('、');
  if (entUpdates.length) msg += '\n\n实体参数更新：' + entUpdates.length + ' 项';
  if (entAdds.length) {
    msg += '\n\n➕ 新增实体：' + entAdds.map(a => a.entityId).join('、')
      + '\n（同一类型下的多个实体采集到同一张表；新实体从下一轮采集开始写入，'
      + '字段映射默认继承类型级，保存后可在该行「编辑」里单独覆盖）';
  }
  if (entDisables.length) {
    msg += '\n\n🗑 停用实体：' + entDisables.map(d => d.entityId).join('、')
      + '\n（软删该实体的本类型采集配置：历史数据保留，再次编辑并保存可恢复）';
  }
  if (entRenames.length) {
    msg += '\n\n⚠ 更换采集实体：'
      + entRenames.map(r => r.oldId + ' → ' + r.newId).join('、')
      + '\n（旧数据保留在原表中不迁移；新实体从下一轮采集开始写入。'
      + '若新实体属性结构与原实体差异较大，记得核对「数组路径 / 唯一键字段 / 字段映射」）';
  }
  msg += '\n\n注意：改列名不会删除旧列，旧数据仍保留在旧列中；改动下一轮采集生效。';
  if (!await HdsDialog.confirm(msg)) return;

  // 7) 执行：先补列，再写配置（避免采集在“配置已改、列未建”的中间态写入失败）
  const done = [];
  setStatus('保存中...');
  try {
    for (const c of addCols) {
      const resp = await fetch(ALTER_API, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ table: ctx.table, action: 'add', column: c.col, type: c.type || 'TEXT' }),
      });
      const json = await resp.json();
      if (!json.success) throw new Error('补列 ' + c.col + ' 失败: ' + (json.error || '未知错误'));
      done.push('新增列 ' + c.col);
    }
    if (defUpdates.length) {
      const defPatch = {};
      for (const u of defUpdates) {
        let v = u[1];
        if (typeof v === 'string' && v) {
          try { v = JSON.parse(v); } catch (e) { /* 保留原值 */ }
        }
        defPatch[u[0]] = v;
      }
      const resp = await fetch(ATTR_ENTITY_MAPPING_API, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          action: 'update_type', type_name: ctx.typeName, updates: defPatch,
        }),
      });
      const json = await resp.json();
      if (!json.success) throw new Error('更新类型定义失败: ' + (json.error || '未知错误'));
      done.push('更新类型定义 ' + Object.keys(defPatch).join('/'));
    }
    // 新增实体：走 /api/ha_data_store/config 的 upsert（新建 entity_configs 行）
    for (const a of entAdds) {
      try {
        const resp = await fetch(ATTR_ENTITY_CONFIG_API, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            entity_id: a.entityId,
            attr_type: ctx.typeName,
            category: 'attribute',
            enabled: 1,
            collect_mode: a.collectMode,
            collect_interval: a.interval,
            collect_time: a.collectTime || '',
            collect_weekdays: a.collectWeekdays || '',
            collect_on_start: a.collectOnStart ? 1 : 0,
            room: a.room,
          }),
        });
        const json = await resp.json();
        if (!json.success) throw new Error(json.error || '未知错误');
        // 采集节点 / 唯一键 / 去重窗口 / 小数位是实体级配置，EntityConfigView 不管它们，
        // 建好行后单独补一次（有任一项非默认值才调）
        if (a.arrayPath || a.keyField || a.compareLimit > 0 || a.decimalPlaces >= -1
            || a.autofill === 0) {
          const mResp = await fetch(ATTR_ENTITY_MAPPING_API, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              entity_id: a.entityId, attr_type: ctx.typeName,
              array_path: a.arrayPath, key_field: a.keyField,
              compare_limit: a.compareLimit, decimal_places: a.decimalPlaces,
              autofill: a.autofill,
            }),
          });
          const mJson = await mResp.json();
          if (!mJson.success) {
            throw new Error('实体级采集参数设置失败：' + (mJson.error || '未知错误'));
          }
        }
        done.push('新增实体 ' + a.entityId
          + (a.arrayPath ? '（节点 ' + a.arrayPath + '）' : ''));
      } catch (err) {
        throw new Error('新增实体「' + a.entityId + '」失败：'
          + (err && err.message ? err.message : err)
          + '（该实体可能已在本类型下存在配置）');
      }
    }
    // 停用实体（enabled=0）与其它实体级参数更新在下方合并为 attr_entity_mapping 请求
    // （entity_configs 属内部表，通用 /db_viewer/update 不开放修改）
    // 更换实体：走专用接口，错误原因直接来自后端
    for (const r of entRenames) {
      const resp = await fetch(ATTR_ENTITY_MAPPING_API, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          action: 'rename', entity_id: r.oldId, new_entity_id: r.newId,
          attr_type: ctx.typeName,
        }),
      });
      const json = await resp.json();
      if (!json.success) {
        throw new Error('更换实体「' + r.oldId + '」→「' + r.newId + '」失败：'
          + (json.error || '未知错误'));
      }
      done.push('更换实体 ' + r.oldId + ' → ' + r.newId);
    }
    const _rowToEnt = {};
    (ctx.entities || []).forEach(en => { if (en._rowid) _rowToEnt[en._rowid] = en.entity_id; });
    const entPatchById = {};
    for (const u of entUpdates) {
      const eid = _rowToEnt[u.rowId] || u.ent;
      if (!eid) continue;
      if (!entPatchById[eid]) entPatchById[eid] = {};
      entPatchById[eid][u.column] = u.value;
    }
    for (const d of entDisables) {
      const eid = _rowToEnt[d.rowId] || d.entityId;
      if (!eid) continue;
      if (!entPatchById[eid]) entPatchById[eid] = {};
      entPatchById[eid].enabled = 0;
      done.push('停用实体 ' + eid);
    }
    for (const eid of Object.keys(entPatchById)) {
      const patch = entPatchById[eid];
      const resp = await fetch(ATTR_ENTITY_MAPPING_API, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(Object.assign({ entity_id: eid, attr_type: ctx.typeName }, patch)),
      });
      const json = await resp.json();
      if (!json.success) {
        throw new Error('更新实体「' + eid + '」失败：' + (json.error || '未知错误'));
      }
      done.push('实体 ' + eid + ' 更新 ' + Object.keys(patch).join('/'));
    }
    setStatus('');
    showToast('修改已保存（' + done.length + ' 项），下一轮采集生效', true);
    closeAttrEditModal();
    loadAttrTypes();
  } catch(e) {
    setStatus('保存中断，请重新打开核对');
    showToast('保存失败（已完成 ' + done.length + ' 项）: ' + (e && e.message ? e.message : e), false);
  }
}

// ==============================
//  属性提取：实体级字段映射（多实体共用一张表）
//    每个实体可指定自己的「源字段 → 目标列」映射；留空 = 继承类型级映射。
//    写入的始终是同一张 attr_<类型名> 表（列结构为各实体映射的并集）。
// ==============================
const ATTR_ENTITY_MAPPING_API = '/api/ha_data_store/attr_entity_mapping';

// -------- 通讯采集内置预设（与后端 comm_presets.py 保持一致） --------
// 约定：实体 ID 末段以 _calls / _sms / _traffic 结尾时，自动套用对应映射，
// 使这些实体开箱即用。优先级：实体级配置 > 内置预设 > 类型级配置。
// 注意：my_number（我方号码）不在这里，由 commPresetOf() 从实体 ID 动态叠加。
const COMM_PRESETS = [
  {
    suffix: '_calls', label: '通话记录', arrayPath: '通话流水清单', keyField: 'call_time',
    mapping: {
      phone_number: 'party_number', number_location: 'party_place', call_time: 'time',
      location: 'location',
      // 通话的 type 是 呼叫/接听（方向）→ msg_type；源字段 call_type 才是 call_type 列
      type: 'msg_type', call_type: 'call_type',
      duration: 'duration', fee: 'cost',
      location_coordinate: 'location_coordinate', number_isp: 'party_isp',
      number_location_coordinate: 'party_coordinate',
      '=语音': 'channel',
    },
  },
  {
    suffix: '_sms', label: '短信记录', arrayPath: '短信记录', keyField: 'datetime',
    mapping: {
      phone_number: 'party_number', datetime: 'time', type: 'msg_type', fee: 'cost',
      number_isp: 'party_isp', number_location_coordinate: 'party_coordinate',
      number_location: 'party_place', '=短信': 'channel',
    },
  },
  {
    suffix: '_traffic', label: '上网流量', arrayPath: '上网会话清单', keyField: 'datetime',
    mapping: {
      datetime: 'time', duration_seconds: 'duration', fee: 'cost',
      volume_mb: 'traffic_usage', business_type: 'traffic_type', '=流量': 'channel',
    },
  },
];

// 从实体 ID 末段提取电话号码（与后端 comm_presets.extract_phone 一致）
function commExtractPhone(entityId) {
  const tail = String(entityId || '').trim().split('.').pop() || '';
  const m = tail.match(/(\d{7,15})/);
  return m ? m[1] : '';
}

// 按实体 ID 末段匹配预设（避免 sensor.sms_gateway_temp 这类误命中），
// 并把 my_number（=号码）动态叠加进映射（返回副本，不污染常量）
function commPresetOf(entityId) {
  const eid = String(entityId || '').trim();
  if (!eid) return null;
  const tail = (eid.split('.').pop() || '').toLowerCase();
  const p = COMM_PRESETS.find(x => tail.endsWith(x.suffix));
  if (!p) return null;
  const mapping = Object.assign({}, p.mapping);
  const phone = commExtractPhone(eid);
  if (phone) mapping['=' + phone] = 'my_number';
  return Object.assign({}, p, { mapping: mapping, myNumber: phone });
}

// -------- 实体增删（编辑弹窗内的多实体配置） --------
// 把表格里当前输入的值同步回 ctx.entities，避免重渲染时丢失未保存的编辑
function _aeSyncEntityInputs() {
  const ctx = attrEditCtx;
  if (!ctx || !Array.isArray(ctx.entities)) return;
  document.querySelectorAll('#attrEditEntityBody tr[data-idx]').forEach(tr => {
    const idx = parseInt(tr.getAttribute('data-idx'), 10);
    const e = ctx.entities[idx];
    if (!e) return;
    const idEl = tr.querySelector('input[data-role="entity_id"]');
    const roomEl = tr.querySelector('input[data-role="room"]');
    const modeEl = tr.querySelector('select[data-role="collect_mode"]');
    const intEl = tr.querySelector('input[data-role="interval"]');
    const ctEl = tr.querySelector('input[data-role="collect_time"]');
    const cwEl = tr.querySelector('input[data-role="collect_weekdays"]');
    const cosEl = tr.querySelector('input[data-role="collect_on_start"]');
    const apEl = tr.querySelector('select[data-role="array_path"]');
    const kfEl = tr.querySelector('input[data-role="key_field"]');
    const clEl = tr.querySelector('input[data-role="compare_limit"]');
    const dpEl = tr.querySelector('input[data-role="decimal_places"]');
    const afEl = tr.querySelector('input[data-role="autofill"]');
    if (afEl) e.autofill = afEl.checked ? 1 : 0;
    if (idEl) e.entity_id = (idEl.value || '').trim();
    if (roomEl) e.room = (roomEl.value || '').trim();
    if (modeEl) e.collect_mode = modeEl.value;
    if (intEl) e.collect_interval = parseInt(intEl.value || '30', 10) || 30;
    if (ctEl) e.collect_time = (ctEl.value || '').trim();
    if (cwEl) e._weekdaysInput = (cwEl.value || '').trim();
    if (cosEl) e.collect_on_start = cosEl.checked ? 1 : 0;
    if (apEl) e.array_path = apEl.value || '';
    if (kfEl) e.key_field = (kfEl.value || '').trim();
    if (clEl) e.compare_limit = parseInt(clEl.value || '0', 10) || 0;
    if (dpEl) {
      const dv = (dpEl.value || '').trim();
      e.decimal_places = dv === '' ? -2 : (parseInt(dv, 10));
      if (Number.isNaN(e.decimal_places)) e.decimal_places = -2;
    }
  });
}

// 新增一行（沿用上一行的房间 / 采集方式 / 间隔，减少重复输入）
function aeAddEntityRow(entityId) {
  const ctx = attrEditCtx;
  if (!ctx) return;
  _aeSyncEntityInputs();
  if (!Array.isArray(ctx.entities)) ctx.entities = [];
  const last = ctx.entities[ctx.entities.length - 1] || {};
  const lastWd = (last._weekdaysInput !== undefined)
    ? last._weekdaysInput : _aeWeekdaysToInput(last.collect_weekdays || '');
  ctx.entities.push({
    _isNew: true,
    entity_id: entityId || '',
    room: last.room || '',
    collect_mode: last.collect_mode || 'poll',
    collect_interval: last.collect_interval || 30,
    collect_time: last.collect_time || '',
    collect_weekdays: last.collect_weekdays || '',
    _weekdaysInput: lastWd,
    collect_on_start: last.collect_on_start || 0,
    autofill: 1,
    field_mapping: '',
  });
  _aeRender();
  const rows = document.querySelectorAll('#attrEditEntityBody tr[data-idx]');
  const lastRow = rows[rows.length - 1];
  if (lastRow) {
    const inp = lastRow.querySelector('input[data-role="entity_id"]');
    if (inp) { inp.focus(); if (!entityId) inp.select(); }
  }
}

// 批量添加：粘贴多个 entity_id（逗号 / 换行 / 空格分隔）
async function aeBatchAddEntities() {
  const ctx = attrEditCtx;
  if (!ctx) return;
  const raw = await HdsDialog.prompt('粘贴要添加的实体 ID（可用逗号、换行或空格分隔，支持一次多个）：\n'
    + '例如：sensor.phone_a, sensor.phone_b', '');
  if (raw === null) return;
  const ids = String(raw).split(/[\s,，;；]+/).map(s => s.trim()).filter(s => s);
  if (!ids.length) { showToast('没有解析到实体 ID', false); return; }
  _aeSyncEntityInputs();
  if (!Array.isArray(ctx.entities)) ctx.entities = [];
  const exists = new Set(ctx.entities.map(e => (e.entity_id || '').trim()).filter(Boolean));
  let added = 0, skipped = 0;
  ids.forEach(id => {
    if (exists.has(id)) { skipped++; return; }
    exists.add(id);
    const last = ctx.entities[ctx.entities.length - 1] || {};
    const lastWd = (last._weekdaysInput !== undefined)
      ? last._weekdaysInput : _aeWeekdaysToInput(last.collect_weekdays || '');
    ctx.entities.push({
      _isNew: true, entity_id: id, room: last.room || '',
      collect_mode: last.collect_mode || 'poll',
      collect_interval: last.collect_interval || 30,
      collect_time: last.collect_time || '',
      collect_weekdays: last.collect_weekdays || '',
      _weekdaysInput: lastWd,
      collect_on_start: last.collect_on_start || 0,
      autofill: 1, field_mapping: '',
    });
    added++;
  });
  _aeRender();
  showToast('已添加 ' + added + ' 个' + (skipped ? '，跳过重复 ' + skipped + ' 个' : '')
    + '（点「保存」后生效）', true);
}

// 删除一行：待新增的直接移除；已存在的标记为「停用」（保存时软删，可再点一次恢复）
function aeRemoveEntityRow(idx) {
  const ctx = attrEditCtx;
  if (!ctx || !Array.isArray(ctx.entities)) return;
  _aeSyncEntityInputs();
  const e = ctx.entities[idx];
  if (!e) return;
  if (e._isNew) {
    ctx.entities.splice(idx, 1);
  } else if (e._disabled) {
    delete e._disabled;   // 恢复
  } else {
    e._disabled = true;
  }
  _aeRender();
}
let aeEntMapIdx = -1;      // 正在编辑的实体在 ctx.entities 中的下标

// 该类型可用的目标列：通讯模式用固定字段表，其它模式取类型级映射的目标列
function aeEntTargets() {
  const ctx = attrEditCtx;
  if (!ctx) return [];
  if (ctx.mode === 'comm') {
    return COMM_FIELD_DEFS.map(d => [d[0], d[2]]);
  }
  const out = [];
  const seen = new Set();
  Object.values(ctx.mapping || {}).forEach(t => {
    if (t && !seen.has(t)) { seen.add(t); out.push([t, (ctx.types && ctx.types[t]) || 'TEXT']); }
  });
  return out;
}

// 计算「生效映射」。三层优先级是**整体**关系：上层存在就完全取代下层，
// 只有上层为空时才看下一层 —— 不能写成「逐列回退」。
// （曾经写错成逐列回退：流量实体在预设里找不到 party_number 时，
//   就掉进了类型级的通话映射，面板上串出一堆不相干的源字段。）
// 返回 {map, scope}，scope 为 entity / preset / type。
function aeEffectiveMapping(own, presetMapping, typeMap) {
  if (own && Object.keys(own).length) return { map: own, scope: 'entity' };
  if (presetMapping && Object.keys(presetMapping).length) {
    return { map: presetMapping, scope: 'preset' };
  }
  return { map: typeMap || {}, scope: 'type' };
}

// 在生效映射里反向找出某目标列的源字段（同一列有多个来源时取第一个）
function aeSourceOf(target, effMap) {
  const keys = Object.keys(effMap || {});
  for (let i = 0; i < keys.length; i++) {
    if (effMap[keys[i]] === target) return keys[i];
  }
  return '';
}

async function aeOpenEntityMapping(idx) {
  const ctx = attrEditCtx;
  const e = ctx && ctx.entities ? ctx.entities[idx] : null;
  if (!e) return;
  aeEntMapIdx = idx;
  let own = {};
  try { own = e.field_mapping ? JSON.parse(e.field_mapping) : {}; } catch (err) { own = {}; }
  const typeMap = ctx.mapping || {};
  const targets = aeEntTargets();

  // 该实体的采集节点：行内下拉优先（可能刚改还没保存），其次库里读到的
  const sel = document.querySelector(
    '#attrEditEntityBody tr[data-idx="' + idx + '"] select[data-role="array_path"]');
  const nodeRaw = sel ? (sel.value || '').trim() : String(e.array_path || '');
  // 内置预设：实体级为空时用它作为展示值（真正采集时后端也会套用同一份）
  const preset = commPresetOf(e.entity_id);
  const eff = aeEffectiveMapping(own, preset ? preset.mapping : null, typeMap);
  const effMap = eff.map;
  const hasOwn = eff.scope === 'entity';
  const node = nodeRaw || (preset ? preset.arrayPath : '');

  const head = document.getElementById('aeEntMappingHead');
  if (head) {
    head.innerHTML = '实体 <code>' + escHtml(e.entity_id || '') + '</code> 的字段映射'
      + (hasOwn
          ? '（<span style="color:var(--accent)">自定义</span>）'
          : (preset
              ? '（<span style="color:var(--green)">内置预设：'
                + escHtml(preset.label) + '</span>，按实体 ID 后缀 <code>'
                + escHtml(preset.suffix) + '</code> 自动套用）'
              : '（当前<b>继承</b>类型级映射）'))
      + '<br>采集节点 <code>' + escHtml(node || '（继承类型级）') + '</code>'
      + (preset && !nodeRaw
          ? '<span class="hint">（来自内置预设）</span>' : '')
      + '<br><span class="hint">下方「源字段」候选已按该节点下的字段刷新；'
      + '留空 = 该列不写值（保留列默认值）；填 <code>=值</code> 表示写固定值。'
      + '保存后立即生效于该实体的下一轮采集。</span>';
  }
  const body = document.getElementById('aeEntMappingBody');
  if (body) {
    body.innerHTML = targets.map(([target, type]) =>
      // 只看**生效映射**（整体三层中的一层）。这里**不能**再逐列回退到类型级，
      // 否则预设与类型级会串在一起（见 aeEffectiveMapping 的说明）。
      _aeMappingRowHtml(aeSourceOf(target, effMap), target, type, target)
    ).join('');
  }
  const box = document.getElementById('aeEntMappingBox');
  if (box) { box.style.display = 'block'; box.scrollIntoView({ block: 'nearest' }); }

  // 关键：按「该实体 + 该采集节点」探测字段，作为这一份映射的源字段候选
  await aeLoadEntitySourceFields(e, node);
}

// 按「该实体的采集节点」探测字段，临时替换源字段候选（关闭映射面板时还原）
async function aeLoadEntitySourceFields(e, node) {
  const dl = document.getElementById('attrEditFieldList');
  if (!dl) return;
  if (!e || !e.entity_id) { dl.innerHTML = ''; return; }
  let cands = [];
  try {
    const resp = await fetch(ATTR_STATE_API + '?entity_id=' + encodeURIComponent(e.entity_id));
    const json = await resp.json();
    if (json.success && json.data) {
      cands = _aeFieldCandidates(json.data.attributes || {}, node || '');
    }
  } catch (err) { /* 探测失败时保留原候选 */ }
  if (cands.length) {
    dl.innerHTML = cands.map(f => '<option value="' + escAttr(f) + '"></option>').join('');
  }
  const head = document.getElementById('aeEntMappingHead');
  if (head) {
    head.insertAdjacentHTML('beforeend',
      '<br><span class="hint">源字段候选：' + (cands.length
        ? cands.length + ' 个（来自节点 ' + escHtml(node || '顶层标量') + '）'
        : '探测失败，保留原候选，可直接手工填写') + '</span>');
  }
}

function aeCloseEntityMapping() {
  aeEntMapIdx = -1;
  const box = document.getElementById('aeEntMappingBox');
  if (box) box.style.display = 'none';
  // 还原源字段候选为类型级候选（打开实体映射时被临时替换过）
  _aeUpdateDatalists();
}

// 读实体表格某行的「采集节点」下拉当前值（"" = 继承类型级）
function _aeEntityRowNode(idx) {
  const sel = document.querySelector(
    '#attrEditEntityBody tr[data-idx="' + idx + '"] select[data-role="array_path"]');
  return sel ? (sel.value || '').trim() : '';
}

// 某行的「采集节点」变了：重新探测该实体在该节点下的字段，刷新该行的字段候选
// （唯一键字段是源字段名，必须来自该实体自己的节点）
let aeEntityNodeTimer = null;

function aeOnEntityNodeChanged(sel) {
  if (!attrEditCtx) return;
  const tr = sel && sel.closest ? sel.closest('tr') : null;
  const idx = tr ? parseInt(tr.getAttribute('data-idx'), 10) : -1;
  if (idx < 0) return;
  if (aeEntityNodeTimer) clearTimeout(aeEntityNodeTimer);
  aeEntityNodeTimer = setTimeout(async () => {
    aeEntityNodeTimer = null;
    await _aeLoadEntityFields(true);
    _aeUpdateDatalists();
  }, 300);
}

// 读实体表格某行某个输入框的当前值（用于唯一键 / 去重窗口 / 小数位）
function _aeEntityRowParam(idx, role, fallback) {
  const tr = document.querySelector('#attrEditEntityBody tr[data-idx="' + idx + '"]');
  const el = tr ? tr.querySelector('[data-role="' + role + '"]') : null;
  return el ? (el.value || '') : (fallback === undefined ? '' : fallback);
}

function _aeCollectEntityMapping() {
  const out = {};
  document.querySelectorAll('#aeEntMappingBody tr[data-target]').forEach(tr => {
    const target = tr.getAttribute('data-target');
    const input = tr.querySelector('input[data-role="src"]');
    const src = input ? (input.value || '').trim() : '';
    if (src && target) out[src] = target;
  });
  return out;
}

async function aeSaveEntityMapping() {
  const ctx = attrEditCtx;
  const e = ctx && ctx.entities ? ctx.entities[aeEntMapIdx] : null;
  if (!e) { showToast('请先在实体表格中点「编辑」', false); return; }
  const row = document.querySelector('#attrEditEntityBody tr[data-idx="' + aeEntMapIdx + '"]');
  const idInput = row ? row.querySelector('input[data-role="entity_id"]') : null;
  const entityId = idInput ? (idInput.value || '').trim() : (e.entity_id || '');
  if (!entityId) { showToast('实体 ID 不能为空', false); return; }
  const mapping = _aeCollectEntityMapping();
  // 先把表格里其它输入（含「自动回填」复选框）同步进 ctx
  _aeSyncEntityInputs();
  try {
    const resp = await fetch(ATTR_ENTITY_MAPPING_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        entity_id: entityId, attr_type: ctx.typeName, field_mapping: mapping,
        array_path: _aeEntityRowNode(aeEntMapIdx),
        key_field: _aeEntityRowParam(aeEntMapIdx, 'key_field', ''),
        compare_limit: parseInt(_aeEntityRowParam(aeEntMapIdx, 'compare_limit', '0'), 10) || 0,
        decimal_places: (() => {
          const v = String(_aeEntityRowParam(aeEntMapIdx, 'decimal_places', '')).trim();
          return v === '' ? -2 : parseInt(v, 10);
        })(),
        autofill: (e.autofill === null || e.autofill === undefined) ? 1 : Number(e.autofill),
      }),
    });
    const json = await resp.json();
    if (!json.success) { showToast('保存失败: ' + (json.error || ''), false); return; }
    e.field_mapping = Object.keys(mapping).length ? JSON.stringify(mapping) : '';
    e.array_path = _aeEntityRowNode(aeEntMapIdx);
    e.key_field = _aeEntityRowParam(aeEntMapIdx, 'key_field', '');
    e.compare_limit = parseInt(_aeEntityRowParam(aeEntMapIdx, 'compare_limit', '0'), 10) || 0;
    const _dpv = String(_aeEntityRowParam(aeEntMapIdx, 'decimal_places', '')).trim();
    e.decimal_places = _dpv === '' ? -2 : parseInt(_dpv, 10);
    _aeRender();
    showToast('实体映射已保存（' + (Object.keys(mapping).length
      ? Object.keys(mapping).length + ' 项' : '继承类型级') + '）', true);
  } catch (err) {
    showToast('保存失败: ' + err, false);
  }
}

async function aeClearEntityMapping() {
  if (aeEntMapIdx < 0) { showToast('请先在实体表格中点「编辑」', false); return; }
  if (!await HdsDialog.confirm('清除该实体的自定义映射，改回「继承类型级」？')) return;
  const ctx = attrEditCtx;
  const e = ctx && ctx.entities ? ctx.entities[aeEntMapIdx] : null;
  if (!e) return;
  try {
    const resp = await fetch(ATTR_ENTITY_MAPPING_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ entity_id: e.entity_id, attr_type: ctx.typeName, field_mapping: {} }),
    });
    const json = await resp.json();
    if (!json.success) { showToast('清除失败: ' + (json.error || ''), false); return; }
    e.field_mapping = '';
    _aeRender();
    showToast('已清除自定义映射（恢复内置预设 / 继承类型级）', true);
  } catch (err) {
    showToast('清除失败: ' + err, false);
  }
}

// ---------- 加载实体状态 ----------
async function loadEntityState() {
  const entityId = document.getElementById('attrEntityId').value.trim();
  if (!entityId) { showToast('请输入实体 ID', false); return; }

  document.getElementById('attrEntityMeta').textContent = '加载中...';
  document.getElementById('attrTreeStep').style.display = 'none';
  document.getElementById('attrModeStep').style.display = 'none';
  document.getElementById('attrListConfig').style.display = 'none';
  document.getElementById('attrFieldsConfig').style.display = 'none';
  document.getElementById('attrExtraFieldsStep').style.display = 'none';
  document.getElementById('attrJsonNodesStep').style.display = 'none';
  document.getElementById('attrSaveStep').style.display = 'none';
  attrEntityState = null;
  attrCurrentMode = '';

  try {
    const resp = await fetch(ATTR_STATE_API + '?entity_id=' + encodeURIComponent(entityId));
    const json = await resp.json();
    if (!json.success) {
      document.getElementById('attrEntityMeta').textContent = '错误: ' + json.error;
      return;
    }
    attrEntityState = json.data;
    const d = attrEntityState;
    document.getElementById('attrEntityMeta').innerHTML =
      '<b>状态:</b> ' + escHtml(String(d.state)) +
      ' | <b>最后更新:</b> ' + escHtml(d.last_updated || '-');

    // 渲染属性树
    renderAttrTree(d.attribute_tree || []);
    document.getElementById('attrTreeStep').style.display = 'block';
    document.getElementById('attrModeStep').style.display = 'block';
    document.getElementById('attrSaveStep').style.display = 'block';

    // 默认选 list 模式；在「通讯数据」里打开新建表单时默认通讯模式
    const defaultMode = attrFormContext === 'comm' ? 'comm' : 'list';
    const defaultRadio = document.querySelector('input[name="attrMode"][value="' + defaultMode + '"]');
    if (defaultRadio) defaultRadio.checked = true;
    onAttrModeChange();
    if (typeof syncAttrCollectModeUi === 'function') syncAttrCollectModeUi();
  } catch(e) {
    document.getElementById('attrEntityMeta').textContent = '请求失败: ' + e;
  }
}

function renderAttrTree(tree) {
  const container = document.getElementById('attrTreeContent');

  // 顶层：实体ID根节点，默认展开
  const eid = attrEntityState ? attrEntityState.entity_id : '';
  const st = attrEntityState ? attrEntityState.state : '';
  const rootUid = 'tree_root';
  let html = '';
  html += '<div style="cursor:pointer;user-select:none" onclick="toggleTreeNode(\'' + rootUid + '\')">';
  html += '<span id="' + rootUid + '_arrow" style="display:inline-block;width:14px;text-align:center;font-size:10px;color:var(--text2)">▼</span>';
  html += '🏠 <b style="font-size:14px">' + escHtml(eid) + '</b> <span style="color:#7ec699;font-size:12px">= ' + escHtml(String(st).substring(0, 50)) + '</span>';
  html += '</div>';

  // 实体下所有顶层属性节点
  const topNodes = tree.filter(n => !n.path.includes('.'));

  html += '<div id="' + rootUid + '" style="padding-left:24px;border-left:2px solid var(--border);margin-left:7px;margin-bottom:4px">';
  topNodes.forEach(node => {
    html += renderTreeItem(node, tree);
  });
  html += '</div>';

  container.innerHTML = html || '<div class="empty">无属性</div>';

  // 同时填充数组路径下拉框
  populateArrayPathSelect(tree);
}

function renderTreeItem(node, tree) {
  const path = escHtml(node.path);
  const uid = 'tree_' + node.path.replace(/[^a-zA-Z0-9]/g, '_');
  let html = '';

  if (node.type === 'list') {
    const hasChildren = node.first_element && Object.keys(node.first_element).length > 0;
    html += '<div style="display:flex;align-items:baseline;gap:6px">';
    if (hasChildren) {
      html += '<span id="' + uid + '_arrow" style="cursor:pointer;user-select:none;font-size:10px;color:var(--text2);width:14px;text-align:center" onclick="toggleTreeNode(\'' + uid + '\')">▶</span>';
    } else {
      html += '<span style="width:14px;text-align:center;font-size:10px;color:var(--text2)">•</span>';
    }
    html += '<span class="tree-node array-node" style="cursor:pointer" onclick="selectArrayPath(\'' + escJsAttr(node.path) + '\')" title="点击选中此数组">';
    html += '📋 <b>' + path + '</b>: [<em>' + (node.length || 0) + ' 个元素</em>]';
    if (hasChildren) {
      html += ' {' + escHtml(Object.keys(node.first_element).join(', ')) + '}';
    }
    html += '</span></div>';
    if (hasChildren) {
      html += '<div id="' + uid + '" style="display:none;padding-left:24px;border-left:2px solid var(--border);margin-left:7px;margin-bottom:4px">';
      for (const [k, v] of Object.entries(node.first_element)) {
        html += '<div style="font-size:12px;padding:2px 0">🏷️ ' + escHtml(k) + ': <span style="color:var(--accent)">' + escHtml(v) + '</span></div>';
      }
      html += '</div>';
    }

  } else if (node.type === 'dict') {
    // dict 节点：找直接子节点
    const directChildren = tree.filter(n => {
      if (!n.path.startsWith(node.path + '.')) return false;
      const rest = n.path.slice(node.path.length + 1);
      return !rest.includes('.'); // 直接子节点不含更深层的.
    });
    const hasChildren = directChildren.length > 0;
    html += '<div style="display:flex;align-items:baseline;gap:6px">';
    if (hasChildren) {
      html += '<span id="' + uid + '_arrow" style="cursor:pointer;user-select:none;font-size:10px;color:var(--text2);width:14px;text-align:center" onclick="toggleTreeNode(\'' + uid + '\')">▶</span>';
    } else {
      html += '<span style="width:14px;text-align:center;font-size:10px;color:var(--text2)">•</span>';
    }
    html += '<span style="color:var(--orange)">📁 <b>' + path + '</b>: {' + escHtml((node.keys || []).join(', ')) + '}</span></div>';
    if (hasChildren) {
      html += '<div id="' + uid + '" style="display:none;padding-left:24px;border-left:2px solid var(--border);margin-left:7px;margin-bottom:4px">';
      directChildren.forEach(child => {
        html += renderTreeItem(child, tree);
      });
      html += '</div>';
    }

  } else {
    const v = node.value === null ? '<span style="color:#666">null</span>' : escHtml(String(node.value !== undefined ? node.value : ''));
    html += '<div style="display:flex;align-items:baseline;gap:6px">';
    html += '<span style="width:14px;text-align:center;font-size:10px;color:var(--text2)">•</span>';
    html += '<span style="font-size:12px">🏷️ ' + path + ': <span style="color:#7ec699">' + v + '</span> <span style="color:#666">(' + escHtml(node.type) + ')</span></span>';
    html += '</div>';
  }
  return html;
}

function toggleTreeNode(uid) {
  const el = document.getElementById(uid);
  const arrow = document.getElementById(uid + '_arrow');
  if (!el) return;
  if (el.style.display === 'none') {
    el.style.display = 'block';
    if (arrow) arrow.textContent = '▼';
  } else {
    el.style.display = 'none';
    if (arrow) arrow.textContent = '▶';
  }
}

function populateArrayPathSelect(tree) {
  const sel = document.getElementById('attrArrayPath');
  sel.innerHTML = '<option value="">-- 选择数组 --</option>';
  (tree || []).forEach(node => {
    if (node.type === 'list') {
      sel.innerHTML += '<option value="' + escAttr(node.path) + '">' + escHtml(node.path) + ' [' + (node.length || 0) + ' 个元素]</option>';
    }
  });
}

// ---------- 下拉框选择数组后触发 ----------
function onArrayPathChange() {
  const path = document.getElementById('attrArrayPath').value;
  if (!path) return;
  selectArrayPath(path);
}

// ---------- 选中数组路径后解析字段 ----------
function selectArrayPath(path) {
  // 解析第一个元素，填充字段映射和唯一键
  if (attrEntityState && attrEntityState.attributes) {
    const arr = getNestedValue(attrEntityState.attributes, path);
    if (Array.isArray(arr) && arr.length > 0 && typeof arr[0] === 'object') {
      const firstElem = arr[0];
      if (attrCurrentMode === 'comm') {
        populateCommFieldMapping(firstElem);
      } else {
        populateFieldMapping(firstElem, 'attrFieldMappingBody');
      }
      populateKeyFieldSelect(firstElem);
    }
  }
}

function getNestedValue(obj, path) {
  const parts = path.split('.');
  let val = obj;
  for (const p of parts) {
    if (val && typeof val === 'object') val = val[p];
    else return undefined;
  }
  return val;
}

// populateFieldMapping 只保留一个实现（见下方 3 参数版本，兼容旧的两参数调用）

// ---------- 通讯固定字段定义（与后端 const.py COMM_FIELDS 保持一致） ----------
const COMM_FIELD_DEFS = [
  ['my_number',    '我方号码',   'TEXT'],
  ['person_key',   '归属人',     'TEXT'],
  ['party_number', '对方号码',   'TEXT'],
  ['party_place',  '对方归属地', 'TEXT'],
  ['party_name',   '对方姓名',   'TEXT'],
  ['time',         '通讯时间',   'TEXT'],
  ['location',     '通讯地点',   'TEXT'],
  ['msg_type',     '消息类型',   'TEXT'],
  ['channel',      '数据来源',   'TEXT'],
  ['call_type',    '呼叫类型',   'TEXT'],
  ['duration',     '时长(秒)',   'INTEGER'],
  ['cost',         '金额(元)',   'REAL'],
  ['traffic_usage', '流量(MB)',  'REAL'],
  ['traffic_type', '流量类型',   'TEXT'],
  ['content',      '消息内容',   'TEXT'],
  ['image_path',   '图片路径',   'TEXT'],
  ['location_coordinate', '我的坐标',   'TEXT'],
  ['party_isp',           '对方运营商', 'TEXT'],
  ['party_coordinate',    '对方坐标',   'TEXT'],
];

// 常见源字段别名 → 自动预选，减轻手工映射负担
const COMM_SOURCE_ALIASES = {
  my_number:    ['my_number', 'myNumber', 'self_number', 'local_number', 'owner_number', 'my_phone'],
  party_number: ['party_number', 'number', 'phone', 'phone_number', 'peer_number', 'other_number', 'address', 'remote_number'],
  party_place:  ['party_place', 'place', 'area', 'attribution', 'carrier_place', 'home_place'],
  party_name:   ['party_name', 'name', 'contact_name', 'display_name', 'peer_name'],
  time:         ['time', 'datetime', 'date', 'timestamp', 'call_time', 'msg_time', 'created_at', 'create_time'],
  location:     ['location', 'local', 'place_name', 'position'],
  msg_type:     ['msg_type', 'message_type', 'type', 'content_type'],
  channel:      ['channel', 'data_type', 'source', 'platform'],
  call_type:    ['call_type', 'cell_type', 'direction', 'call_direction'],
  duration:     ['duration', 'duration_sec', 'call_duration', 'seconds', 'talk_time'],
  cost:         ['cost', 'fee', 'amount', 'price', 'money'],
  traffic_usage: ['traffic_usage', 'traffic', 'data_usage', 'flow', 'usage',
                  'total_bytes', 'data_amount', 'net_usage'],
  traffic_type: ['traffic_type', 'traffic_kind', 'net_type', 'network_type',
                 'data_network', 'net_mode', 'netmode'],
  content:      ['content', 'msg', 'message', 'text', 'body', 'snippet'],
  image_path:   ['image_path', 'image', 'img', 'img_path', 'pic', 'picture',
                 'photo', 'image_url', 'img_url', 'file_path', 'path', 'local_path'],
  location_coordinate: ['location_coordinate', 'my_coordinate', 'my_coord', 'my_location',
                        'my_position', 'coordinate', 'coord', 'lonlat', 'lnglat',
                        'gps', 'geo', 'position', 'address_coordinate', 'addr_coordinate'],
  party_isp:    ['party_isp', 'isp', 'carrier', 'operator', 'party_carrier',
                 'party_operator', 'sim_isp', 'network', 'telecom', 'province_isp'],
  party_coordinate: ['party_coordinate', 'party_coord', 'party_position', 'party_location',
                     'party_gps', 'party_geo', 'other_coordinate', 'peer_coordinate',
                     'peer_position', 'target_coordinate'],
};

// ---------- 通讯模式：固定字段映射表（支持源字段 + 直接填固定值） ----------
function populateCommFieldMapping(firstElem) {
  const tbody = document.getElementById('attrCommMappingBody');
  if (!tbody) return;
  const srcFields = Object.keys(firstElem || {});
  window.__commSrcFields = srcFields;
  // 字段名候选（datalist 可下拉选择，也可自由输入）
  const dl = document.getElementById('attrCommSrcList');
  if (dl) {
    dl.innerHTML = srcFields.map(sf => '<option value="' + escAttr(sf) + '"></option>').join('');
  }

  const inputStyle = 'width:100%;background:var(--card);color:var(--text);'
    + 'border:1px solid var(--border);border-radius:4px;padding:4px 6px;font-size:12px;box-sizing:border-box';
  let html = '';
  COMM_FIELD_DEFS.forEach(item => {
    const col = item[0], label = item[1], colType = item[2];
    const required = (col === 'time');
    // 自动匹配：优先同名字段，其次常见别名；都没有则留空由用户填写
    let picked = srcFields.includes(col) ? col : '';
    if (!picked) {
      const aliases = COMM_SOURCE_ALIASES[col] || [];
      for (const a of aliases) {
        if (srcFields.includes(a)) { picked = a; break; }
      }
    }
    html += '<tr>';
    html += '<td>' + escHtml(label) + ' <span style="color:var(--text2);font-size:11px">' + escHtml(col) + '</span>'
          + (required ? ' <span style="color:var(--orange)">*</span>' : '') + '</td>';
    html += '<td><input type="text" list="attrCommSrcList" data-comm-col="' + escAttr(col) + '" '
          + 'value="' + escAttr(picked) + '" placeholder="选择字段名，或直接填固定值" '
          + 'oninput="commSrcInputChanged(this)" style="' + inputStyle + '"></td>';
    html += '<td style="color:var(--text2);font-size:11px">' + escHtml(colType) + '</td>';
    html += '</tr>';
  });
  tbody.innerHTML = html;
  tbody.querySelectorAll('input[data-comm-col]').forEach(inp => commSrcInputChanged(inp));
}

// 判定输入内容：命名字段 → 源字段；其余 → 固定值（'=' 前缀可强制固定值）
function commResolveSource(raw) {
  return resolveMapValue(raw, window.__commSrcFields || []);
}

function commSrcInputChanged(inp) {
  const info = commResolveSource(inp.value);
  if (info.kind === 'field') {
    inp.style.borderColor = 'var(--green)';
    inp.title = '源字段：' + inp.value.trim();
  } else if (info.kind === 'fixed') {
    inp.style.borderColor = 'var(--orange)';
    inp.title = '固定值：' + info.src.slice(1);
  } else {
    inp.style.borderColor = 'var(--border)';
    inp.title = '';
  }
}

function populateKeyFieldSelect(firstElem) {
  const sel = document.getElementById('attrKeyField');
  sel.innerHTML = '<option value="">-- 选择 --</option>';
  Object.keys(firstElem).forEach(key => {
    sel.innerHTML += '<option value="' + escAttr(key) + '">' + escHtml(key) + '</option>';
  });
  // 默认选第一个
  const keys = Object.keys(firstElem);
  if (keys.length > 0) sel.value = keys[0];
}

// ---------- 模式切换 ----------
function onAttrModeChange() {
  const modeEl = document.querySelector('input[name="attrMode"]:checked');
  if (!modeEl) return;
  attrCurrentMode = modeEl.value;

  const entityId = document.getElementById('attrEntityId').value.trim();
  if (!entityId || !attrEntityState) return;

  const isComm = (attrCurrentMode === 'comm');
  const isListLike = (attrCurrentMode === 'list' || attrCurrentMode === 'multi' || isComm);

  document.getElementById('attrListConfig').style.display = isListLike ? 'block' : 'none';
  document.getElementById('attrFieldsConfig').style.display = (attrCurrentMode === 'fields') ? 'block' : 'none';
  // 通讯模式不使用附加标量字段与 JSON 节点
  document.getElementById('attrExtraFieldsStep').style.display = isComm ? 'none' : 'block';
  document.getElementById('attrJsonNodesStep').style.display = isComm ? 'none' : 'block';

  // 通讯模式：显示固定字段映射，隐藏自由映射与无意义的参数
  document.getElementById('attrListConfigTitle').textContent = isComm ? '步骤 4：通讯数据采集配置' : '步骤 4：列表展开配置';
  document.getElementById('attrFieldMappingWrap').style.display = isComm ? 'none' : 'block';
  document.getElementById('attrCommMappingWrap').style.display = isComm ? 'block' : 'none';
  // 对比最近条数 / 小数位数 各模式都需要（通讯模式也生效），不再隐藏
  document.getElementById('attrCompareLimitHint').style.display = isComm ? 'block' : 'none';
  // 通讯模式的去重窗口需覆盖单批同步量，默认给更大的值（仍可手动调整）
  const compareInput = document.getElementById('attrCompareLimit');
  if (isComm && (!compareInput.value || Number(compareInput.value) < 1000)) {
    compareInput.value = '1000';
  }
  if (isComm) {
    // 建议值；改用它名也不影响查询——查询侧会自动探测 mode=comm 的类型名
    document.getElementById('attrTypeName').value = 'comm_records';
  }

  if (isListLike) {
    // 下拉框中自动选第一个数组节点
    const sel = document.getElementById('attrArrayPath');
    const firstOpt = sel.options[1];  // 跳过 "-- 选择数组 --"
    if (firstOpt) {
      sel.value = firstOpt.value;
      selectArrayPath(firstOpt.value);
    }
    // 尝试自动填类型名
    autoSuggestTypeName(entityId);
    // 填充附加字段选择器
    populateExtraFields();
    populateJsonNodes();
  } else {
    // fields 模式：填充扁平字段
    const flatFields = attrEntityState.attribute_tree.filter(n => n.type !== 'list' && n.type !== 'dict');
    populateFieldMapping(flatFields, 'attrFieldsMappingBody', true);
    // 尝试自动填类型名
    autoSuggestTypeName(entityId);
    // 填充附加字段选择器
    populateExtraFields();
    populateJsonNodes();
  }
}

// ---------- 全选/取消复选框 ----------
function toggleAllCheckboxes(masterCb, tbodyId, attrName, attrValue) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  let selector = 'input[type="checkbox"][' + attrName + ']';
  if (attrValue) {
    selector = 'input[type="checkbox"][' + attrName + '="' + attrValue + '"]';
  }
  tbody.querySelectorAll(selector).forEach(cb => { cb.checked = masterCb.checked; });
}

// ---------- 填充附加字段选择器（独立列） ----------
function populateExtraFields() {
  const tbody = document.getElementById('attrExtraFieldsBody');
  if (!attrEntityState || !attrEntityState.attribute_tree) {
    tbody.innerHTML = '<tr><td colspan="4" style="color:var(--text2)">请先加载实体</td></tr>';
    return;
  }
  // 过滤出标量字段（包括 dict 子字段，排除顶层dict本身）
  const scalarFields = attrEntityState.attribute_tree.filter(n =>
    n.type !== 'list' && (n.type !== 'dict' || n.path.includes('.'))
  );
  let html = '';
  // 添加 $state 选项（提取实体 state 值）
  html += '<tr>';
  html += '<td><input type="checkbox" data-field="$state"></td>';
  html += '<td>$state <span style="color:var(--orange);font-size:11px">（实体 state 值）</span></td>';
  html += '<td><input type="text" value="state_value" data-field="$state"></td>';
  html += '<td><select data-field-type="$state" style="width:90px;background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:4px;padding:3px 6px;font-size:11px">';
  html += '<option value="TEXT" selected>TEXT</option></select></td>';
  html += '</tr>';
  scalarFields.forEach(node => {
    const key = node.path;
    const val = node.value;
    const typeName = typeof val === 'number' ? (Number.isInteger(val) ? 'INTEGER' : 'REAL')
      : (typeof val === 'boolean' ? 'INTEGER' : 'TEXT');
    const colName = key.replace(/\./g, '_');
    html += '<tr>';
    html += '<td><input type="checkbox" data-field="' + escAttr(key) + '"></td>';
    html += '<td>' + escHtml(key) + '</td>';
    html += '<td><input type="text" value="' + escAttr(colName) + '" data-field="' + escAttr(key) + '"></td>';
    html += '<td><select data-field-type="' + escAttr(key) + '" style="width:90px;background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:4px;padding:3px 6px;font-size:11px">';
    ['TEXT', 'INTEGER', 'REAL'].forEach(t => {
      html += '<option value="' + t + '"' + (t === typeName ? ' selected' : '') + '>' + t + '</option>';
    });
    html += '</select></td>';
    html += '</tr>';
  });
  tbody.innerHTML = html || '<tr><td colspan="4" style="color:var(--text2)">无可用标量字段</td></tr>';
}

// ---------- 填充JSON节点选择器 ----------
function populateJsonNodes() {
  const tbody = document.getElementById('attrJsonNodesBody');
  if (!attrEntityState || !attrEntityState.attribute_tree) {
    tbody.innerHTML = '<tr><td colspan="3" style="color:var(--text2)">请先加载实体</td></tr>';
    return;
  }
  // 过滤出所有 dict 和 list 节点（包括嵌套的）
  const nodes = attrEntityState.attribute_tree.filter(n => n.type === 'dict' || n.type === 'list');
  // 按层级排序：顶层在前，嵌套在后
  nodes.sort((a, b) => {
    const da = a.path.split('.').length;
    const db = b.path.split('.').length;
    return da - db || a.path.localeCompare(b.path);
  });
  let html = '';
  nodes.forEach(node => {
    const key = node.path;
    const isDict = node.type === 'dict';
    const keys = node.keys || [];
    const length = node.length || 0;
    const depth = key.split('.').length - 1;
    const indent = depth > 0 ? 'margin-left:' + (depth * 20) + 'px;' : '';
    const prefix = depth > 0 ? '└─ ' : '';
    const displayName = depth > 0 ? key.split('.').pop() : key;
    const fullPath = depth > 0 ? '<span style="color:var(--text2);font-size:10px">(' + escHtml(key) + ')</span>' : '';
    const icon = isDict ? '📁' : '📋';
    const subInfo = isDict
      ? escHtml(keys.join(', '))
      : (length + ' 个元素' + (node.first_element ? '，首项: ' + escHtml(Object.keys(node.first_element).join(', ')) : ''));
    html += '<tr>';
    html += '<td><input type="checkbox" data-node="' + escAttr(key) + '"></td>';
    html += '<td style="' + indent + '">' + icon + ' <b>' + escHtml(prefix + displayName) + '</b> ' + fullPath + '</td>';
    html += '<td style="font-size:11px;color:var(--text2)">' + subInfo + '</td>';
    html += '</tr>';
  });
  tbody.innerHTML = html || '<tr><td colspan="3" style="color:var(--text2)">无可用节点</td></tr>';
}

function populateFieldMapping(source, tbodyId, isFieldsMode) {
  const tbody = document.getElementById(tbodyId);
  let html = '';
  // fields 模式下，添加 $state 选项（提取实体 state 值）
  if (isFieldsMode && attrEntityState) {
    html += '<tr>';
    html += '<td><input type="checkbox" data-field="$state"></td>';
    html += '<td><span style="color:var(--orange)">$state</span> <span style="color:var(--text2);font-size:11px">（实体 state 值: ' + escHtml(String(attrEntityState.state || '').substring(0, 30)) + '）</span></td>';
    html += '<td><input type="text" value="state_value" data-field="$state"></td>';
    html += '<td><select data-field-type="$state" style="width:90px;background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:4px;padding:3px 6px;font-size:11px">';
    html += '<option value="TEXT" selected>TEXT</option></select></td>';
    html += '</tr>';
  }
  // 兼容旧的两参数调用（对象 + tbodyId）：等价于「非 fields 模式 + 默认勾选」
  const checked = (isFieldsMode === undefined) ? ' checked' : '';
  (isFieldsMode ? source : Object.entries(source)).forEach(entry => {
    let key, val;
    if (isFieldsMode) { key = entry.path; val = entry.value; }
    else { key = entry[0]; val = entry[1]; }
    if (!key) return;
    const typeName = typeof val === 'number' ? (Number.isInteger(val) ? 'INTEGER' : 'REAL')
      : (typeof val === 'boolean' ? 'INTEGER' : 'TEXT');
    html += '<tr>';
    html += '<td><input type="checkbox"' + checked + ' data-field="' + escAttr(key) + '"></td>';
    html += '<td>' + escHtml(key) + '</td>';
    html += '<td><input type="text" value="' + escAttr(key) + '" data-field="' + escAttr(key) + '"></td>';
    html += '<td><select data-field-type="' + escAttr(key) + '" style="width:90px;background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:4px;padding:3px 6px;font-size:11px">';
    ['TEXT', 'INTEGER', 'REAL'].forEach(t => {
      html += '<option value="' + t + '"' + (t === typeName ? ' selected' : '') + '>' + t + '</option>';
    });
    html += '</select></td>';
    html += '</tr>';
  });
  tbody.innerHTML = html;
}

function autoSuggestTypeName(entityId) {
  const input = document.getElementById('attrTypeName');
  if (attrCurrentMode === 'comm') {
    if (!input.value) input.value = 'comm_records';
    return;
  }
  const parts = entityId.replace(/^sensor\./, '').replace(/[^a-zA-Z0-9_]/g, '_');
  if (!input.value) {
    const suffix = attrCurrentMode === 'list' ? '_daily' : (attrCurrentMode === 'multi' ? '_multi' : '_snap');
    input.value = parts + suffix;
  }
}

// 新建通讯配置时 person_key 是类型级映射；*_calls/_sms/_traffic 等实体会被内置预设整体覆盖，
// 因此保存成功后把 person_key 再写进该实体的映射（复用现有 attr_entity_mapping 接口）。
async function _applyPersonKeyToEntity(entityId, typeName, personSrc, arrayPath, keyField, compareLimit, decimalPlaces) {
  if (!entityId || !typeName || !personSrc) return true;
  try {
    const qs = '?entity_id=' + encodeURIComponent(entityId) + '&attr_type=' + encodeURIComponent(typeName);
    const r = await fetch(ATTR_ENTITY_MAPPING_API + qs);
    const j = await r.json();
    if (!j.success) return false;
    let base = {};
    if (j.field_mapping && Object.keys(j.field_mapping).length) {
      base = Object.assign({}, j.field_mapping);
    } else if (j.preset && j.preset.available && j.preset.field_mapping
               && Object.keys(j.preset.field_mapping).length) {
      base = Object.assign({}, j.preset.field_mapping);
    } else {
      base = Object.assign({}, j.type_field_mapping || {});
    }
    Object.keys(base).forEach(k => { if (base[k] === 'person_key') delete base[k]; });
    base[personSrc] = 'person_key';
    const resp = await fetch(ATTR_ENTITY_MAPPING_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        entity_id: entityId,
        attr_type: typeName,
        field_mapping: base,
        array_path: arrayPath,
        key_field: keyField,
        compare_limit: compareLimit,
        decimal_places: decimalPlaces,
        autofill: 1,
      }),
    });
    const out = await resp.json();
    return !!out.success;
  } catch (e) {
    return false;
  }
}

// 新建表单：采集模式切换时显示/隐藏「每日指定时间」参数行
function syncAttrCollectModeUi() {
  const modeEl = document.getElementById('attrCollectMode');
  const row = document.getElementById('attrDailyRow');
  const intWrap = document.getElementById('attrIntervalWrap');
  const isDaily = !!(modeEl && modeEl.value === 'daily');
  if (row) row.style.display = isDaily ? '' : 'none';
  if (intWrap) intWrap.style.display = isDaily ? 'none' : '';
}

// ---------- 取消新建配置：清空并回到步骤 1 ----------
function cancelAttrConfig() {
  attrEntityState = null;
  attrCurrentMode = '';
  // 若新建表单正以弹窗打开，点「取消」一并关闭弹窗
  const _formEl = document.getElementById('attrCreateForm');
  if (_formEl && typeof HdsModal !== 'undefined' && HdsModal && HdsModal.hasNode(_formEl)) {
    HdsModal.close();
  }
  const ids = [
    'attrTreeStep', 'attrModeStep', 'attrListConfig', 'attrFieldsConfig',
    'attrExtraFieldsStep', 'attrJsonNodesStep', 'attrSaveStep',
  ];
  ids.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.style.display = 'none';
  });
  const setVal = (id, value) => {
    const el = document.getElementById(id);
    if (el) el.value = value;
  };
  setVal('attrEntityId', '');
  setVal('attrTypeName', '');
  setVal('attrRoom', '');
  setVal('attrArrayPath', '');
  setVal('attrKeyField', '');
  setVal('attrCompareLimit', '30');
  setVal('attrDecimalPlaces', '2');
  setVal('attrFieldsDecimalPlaces', '2');
  setVal('attrCollectTime', '06:00');
  setVal('attrCollectWeekdays', '');
  const _cosEl = document.getElementById('attrCollectOnStart');
  if (_cosEl) _cosEl.checked = false;
  if (typeof syncAttrCollectModeUi === 'function') syncAttrCollectModeUi();
  const tree = document.getElementById('attrTreeContent');
  if (tree) tree.innerHTML = '';
  const meta = document.getElementById('attrEntityMeta');
  if (meta) meta.textContent = '';
  ['attrFieldMappingBody', 'attrFieldsMappingBody', 'attrExtraFieldsBody',
   'attrJsonNodesBody', 'attrCommMappingBody'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = '';
  });
}

// ---------- 保存配置 ----------
async function saveAttrConfig() {
  const entityId = document.getElementById('attrEntityId').value.trim();
  const typeName = document.getElementById('attrTypeName').value.trim();
  const mode = attrCurrentMode;
  const room = document.getElementById('attrRoom').value.trim();
  const collectMode = document.getElementById('attrCollectMode').value;
  const interval = parseInt(document.getElementById('attrInterval').value) || 30;
  const collectTime = (document.getElementById('attrCollectTime').value || '').trim();
  const collectWeekdays = (document.getElementById('attrCollectWeekdays').value || '').trim();
  const collectOnStartEl = document.getElementById('attrCollectOnStart');
  const collectOnStart = collectOnStartEl && collectOnStartEl.checked ? 1 : 0;
  const compareLimit = parseInt(document.getElementById('attrCompareLimit').value) || 30;
  const decimalPlacesEl = document.getElementById(mode === 'fields' ? 'attrFieldsDecimalPlaces' : 'attrDecimalPlaces');
  const decimalPlaces = decimalPlacesEl ? parseInt(decimalPlacesEl.value) : 2;
  const arrayPath = document.getElementById('attrArrayPath').value.trim();
  const keyField = document.getElementById('attrKeyField').value;

  if (!entityId) { showToast('请输入实体 ID', false); return; }
  if (!typeName) { showToast('请输入类型名', false); return; }
  if (!/^[a-zA-Z_][a-zA-Z0-9_]*$/.test(typeName)) { showToast('类型名只能包含英文、数字和下划线，且不能以数字开头', false); return; }
  if (!mode) { showToast('请选择采集模式', false); return; }
  if (collectMode === 'daily' && !collectTime) {
    showToast('请填写每日采集时间（HH:MM，多个用逗号分隔）', false); return;
  }

  const isCommMode = (mode === 'comm');

  if (mode === 'list' || mode === 'multi' || isCommMode) {
    if (!arrayPath) { showToast('请选择数组路径', false); return; }
    if (!keyField) { showToast('请选择唯一键字段', false); return; }
  }

  // 收集字段映射
  const fieldMapping = {};
  const fieldTypes = {};
  if (isCommMode) {
    // 通讯模式：收集 源字段/固定值 → 目标列（未匹配到字段名的内容按固定值写入）
    const usedSrc = {};
    let duplicateSrc = '';
    document.querySelectorAll('#attrCommMappingBody input[data-comm-col]').forEach(inp => {
      const col = inp.getAttribute('data-comm-col');
      const info = commResolveSource(inp.value);
      if (!info.src) return;
      if (usedSrc[info.src]) {
        duplicateSrc = info.src.startsWith('=') ? info.src.slice(1) : info.src;
        return;
      }
      usedSrc[info.src] = true;
      fieldMapping[info.src] = col;
      const def = COMM_FIELD_DEFS.find(d => d[0] === col);
      fieldTypes[col] = def ? def[2] : 'TEXT';
    });
    if (duplicateSrc) {
      showToast('取值「' + duplicateSrc + '」被多个字段共用，请为每个字段填写不同的字段名或固定值', false);
      return;
    }
    if (!Object.values(fieldMapping).includes('time')) {
      showToast('「通讯时间」为必填项：请选择字段或填写固定值', false);
      return;
    }
  } else {
    const tbodyId = (mode === 'list' || mode === 'multi') ? 'attrFieldMappingBody' : 'attrFieldsMappingBody';
    const checks = document.querySelectorAll('#' + tbodyId + ' input[type="checkbox"]:checked');
    if (checks.length === 0) { showToast('请至少勾选一个字段', false); return; }
    checks.forEach(cb => {
      const src = cb.getAttribute('data-field');
      const targetInput = document.querySelector('#' + tbodyId + ' input[type="text"][data-field="' + escAttr(src) + '"]');
      const target = targetInput ? targetInput.value.trim() || src : src;
      fieldMapping[src] = target;

      const typeSelect = document.querySelector('#' + tbodyId + ' select[data-field-type="' + escAttr(src) + '"]');
      fieldTypes[target] = typeSelect ? typeSelect.value : 'REAL';
    });
  }

  // 收集附加字段 extra_fields（通讯模式不使用）
  const extraFields = {};
  const extraFieldTypes = {};
  if (!isCommMode) {
    document.querySelectorAll('#attrExtraFieldsBody input[type="checkbox"]:checked').forEach(cb => {
      const src = cb.getAttribute('data-field');
      const targetInput = document.querySelector('#attrExtraFieldsBody input[type="text"][data-field="' + escAttr(src) + '"]');
      const target = targetInput ? targetInput.value.trim() || src.replace(/\./g, '_') : src.replace(/\./g, '_');
      extraFields[src] = target;
      const typeSelect = document.querySelector('#attrExtraFieldsBody select[data-field-type="' + escAttr(src) + '"]');
      extraFieldTypes[target] = typeSelect ? typeSelect.value : 'TEXT';
    });
  }
  // 合并 fieldTypes
  Object.assign(fieldTypes, extraFieldTypes);

  // 收集JSON节点 extra_json_nodes（通讯模式不使用）
  const extraJsonNodes = [];
  if (!isCommMode) {
    document.querySelectorAll('#attrJsonNodesBody input[type="checkbox"]:checked').forEach(cb => {
      extraJsonNodes.push(cb.getAttribute('data-node'));
    });
  }

  const personSrc = isCommMode
    ? (Object.keys(fieldMapping).find(k => fieldMapping[k] === 'person_key') || '')
    : '';

  const body = {
    type_name: typeName,
    mode: mode,
    entity_id: entityId,
    array_path: (mode === 'list' || mode === 'multi' || isCommMode) ? arrayPath : '',
    key_field: (mode === 'list' || mode === 'multi' || isCommMode) ? keyField : '',
    compare_limit: compareLimit,
    field_mapping: fieldMapping,
    field_types: fieldTypes,
    extra_fields: extraFields,
    extra_json_nodes: extraJsonNodes,
    decimal_places: decimalPlaces,
    collect_interval: interval,
    collect_mode: collectMode,
    collect_time: collectTime,
    collect_weekdays: collectWeekdays,
    collect_on_start: collectOnStart,
    room: room,
  };

  try {
    const resp = await fetch(ATTR_CONFIG_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const json = await resp.json();
    if (json.success) {
      if (personSrc) {
        const keyOk = await _applyPersonKeyToEntity(
          entityId, typeName, personSrc, arrayPath, keyField, compareLimit, decimalPlaces
        );
        if (!keyOk) showToast('person_key 写入实体映射失败，请在「修改 → 该实体 → 字段映射」里补设', false);
      }
      showToast('配置已保存: ' + json.message, true);
      if (attrFormContext === 'comm') { commExpandedType = typeName; loadCommTypes(); }
      else loadAttrTypes();
      loadEntities();
      // 清理表单
      document.getElementById('attrEntityId').value = '';
      document.getElementById('attrTypeName').value = '';
      document.getElementById('attrTreeStep').style.display = 'none';
      document.getElementById('attrModeStep').style.display = 'none';
      document.getElementById('attrListConfig').style.display = 'none';
      document.getElementById('attrFieldsConfig').style.display = 'none';
      document.getElementById('attrExtraFieldsStep').style.display = 'none';
      document.getElementById('attrJsonNodesStep').style.display = 'none';
      document.getElementById('attrSaveStep').style.display = 'none';
      document.getElementById('attrEntityMeta').textContent = '';
      // 保存成功后关闭新建弹窗
      const _formEl = document.getElementById('attrCreateForm');
      if (_formEl && typeof HdsModal !== 'undefined' && HdsModal && HdsModal.hasNode(_formEl)) {
        HdsModal.close();
      }
    } else {
      showToast('保存失败: ' + json.error, false);
    }
  } catch(e) { showToast('请求失败: ' + e, false); }
}

async function manualTriggerAttrById(typeName, btn) {
  if (btn) { btn.disabled = true; btn.textContent = '...'; }
  const info = document.getElementById('attrTriggerInfo');
  info.textContent = '采集 ' + typeName + ' 中...';
  try {
    const resp = await fetch('/api/ha_data_store/attr_trigger', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ type_name: typeName }),
    });
    const json = await resp.json();
    if (json.success) {
      const d = json.data || {};
      info.textContent = '✅ ' + (d.triggered || 0) + '个实体 写入' + (d.written || 0) + '条';
      showToast(typeName + ': 写入' + (d.written || 0) + '条', true);
    } else {
      info.textContent = '❌ ' + json.error;
      showToast(typeName + ': ' + json.error, false);
    }
  } catch(e) { showToast('请求失败', false); }
  if (btn) { btn.disabled = false; btn.textContent = '⚡ 触发'; }
}

async function manualTriggerAttrAll() {
  const info = document.getElementById('attrTriggerInfo');
  info.textContent = '采集全部中...';
  try {
    const resp = await fetch('/api/ha_data_store/attr_trigger', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const json = await resp.json();
    if (json.success) {
      const d = json.data || {};
      info.textContent = '✅ ' + (d.triggered || 0) + '个实体 写入' + (d.written || 0) + '条';
      showToast('全部: 写入' + (d.written || 0) + '条', true);
    } else {
      info.textContent = '❌ ' + json.error;
      showToast('失败: ' + json.error, false);
    }
  } catch(e) { showToast('请求失败', false); }
}

// ==============================
//  实体导出
// ==============================
const EXPORT_API = '/api/ha_data_store/export_config';

async function loadExportConfigs() {
  const div = document.getElementById('exportConfigList');
  try {
    const resp = await fetch(EXPORT_API);
    const json = await resp.json();
    if (!json.success) { div.innerHTML = '<div class="empty">加载失败</div>'; return; }
    const items = json.data || [];
    setSubTabBadge('export', items.length);
    var hintEl = document.getElementById('exportListHint'); if (hintEl) hintEl.textContent = '共 ' + items.length + ' 条';
    if (items.length === 0) { div.innerHTML = '<div class="empty">暂无导出配置</div>'; return; }
    const eids = items.map(e => e.entity_id);
    const stateMap = await fetchBatchStates(eids);
    let html = '<div class="table-wrap"><table class="auto-fit"><thead><tr><th>实体ID</th><th>文件名</th><th>状态</th><th>上次更新</th><th style="width:70px">操作</th></tr></thead><tbody>';
    items.forEach(e => {
      const s = stateMap[e.entity_id] || {};
      html += '<tr><td>' + escHtml(e.entity_id) + '</td><td>' + escHtml(e.file_name) + '</td>';
      html += '<td>' + statusBadge(s.status, s.state) + '</td>';
      html += '<td style="font-size:12px;color:var(--text2)">' + fmtTime(e.updated_at) + '</td>';
      html += '<td><button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delExportConfig(\'' + escJsAttr(e.entity_id) + '\')">🗑 删除</button></td></tr>';
    });
    html += '</tbody></table></div>';
    div.innerHTML = html;
  } catch(e) { div.innerHTML = '<div class="empty">请求失败</div>'; }
}

async function addExportConfig() {
  const entityId = document.getElementById('exportEntityId').value.trim();
  const fileName = document.getElementById('exportFileName').value.trim();
  if (!entityId) { showToast('请输入实体ID', false); return; }
  try {
    const resp = await fetch(EXPORT_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ entity_id: entityId, file_name: fileName }),
    });
    const json = await resp.json();
    showToast(json.success ? json.message : ('失败: ' + json.error), json.success);
    if (json.success) { document.getElementById('exportEntityId').value = ''; document.getElementById('exportFileName').value = ''; loadExportConfigs(); hdsCloseModalFor('exportCreateSection'); }
  } catch(e) { showToast('请求失败', false); }
}

async function delExportConfig(entityId) {
  if (!await HdsDialog.confirm('确定移除导出配置？')) return;
  try {
    const resp = await fetch(EXPORT_API + '?entity_id=' + encodeURIComponent(entityId), { method: 'DELETE' });
    const json = await resp.json();
    showToast(json.success ? json.message : ('失败: ' + json.error), json.success);
    if (json.success) loadExportConfigs();
  } catch(e) { showToast('请求失败', false); }
}

// ==============================
//  文件源
// ==============================
const FILE_SRC_API = '/api/ha_data_store/file_source';
let _fileSrcEditingId = 0;

function _fileSrcSetMode(isEdit) {
  const title = document.getElementById('fileSrcFormTitle');
  if (title) title.textContent = isEdit ? '✏️ 编辑文件源' : '➕ 添加文件源';
  const submit = document.getElementById('fsSubmitBtn');
  if (submit) submit.textContent = isEdit ? '💾 保存修改' : '添加文件源';
  const cancel = document.getElementById('fsCancelEditBtn');
  if (cancel) cancel.style.display = isEdit ? '' : 'none';
}

function onFsStatePresetChange() {
  const sel = document.getElementById('fsStatePreset');
  const inp = document.getElementById('fsStateField');
  if (sel && inp && sel.value) inp.value = sel.value;
}

function resetFileSourceForm() {
  _fileSrcEditingId = 0;
  const setV = function (id, v) { const el = document.getElementById(id); if (el) el.value = v; };
  setV('fsId', '');
  setV('fsName', '');
  setV('fsIcon', '');
  setV('fsFilePath', '');
  setV('fsStateField', '');
  setV('fsStatePreset', '');
  setV('fsPrefix', '');
  setV('fsUnit', '');
  setV('fsInterval', '10');
  _fileSrcSetMode(false);
}

function toggleFileSourceForm(force) {
  const sec = document.getElementById('fileSrcCreateSection');
  if (!sec) return;
  const willShow = (force === undefined) ? !HdsModal.hasNode(sec) : !!force;
  if (willShow) {
    if (force === undefined || !_fileSrcEditingId) resetFileSourceForm();
  }
  toggleCreateSection('fileSrcCreateSection', 'fileSrcCreateToggle',
    '➕ 添加文件源', '✕ 收起添加', 'fsName', force);
}

function editFileSource(id) {
  const items = window.__fileSourcesCache || [];
  const item = items.find(function (x) { return Number(x.id) === Number(id); });
  if (!item) { showToast('未找到文件源配置，请先刷新列表', false); return; }
  resetFileSourceForm();
  _fileSrcEditingId = Number(id);
  const setV = function (fid, v) { const el = document.getElementById(fid); if (el) el.value = (v == null ? '' : v); };
  setV('fsId', String(item.id));
  setV('fsName', item.name || '');
  setV('fsIcon', item.icon || '');
  setV('fsFilePath', item.file_path || '');
  const sf = item.state_field || '';
  setV('fsStateField', sf);
  const fpreset = document.getElementById('fsStatePreset');
  if (fpreset) fpreset.value = (sf === '$count' || sf === '$json') ? sf : '';
  setV('fsPrefix', item.entity_prefix || '');
  setV('fsUnit', item.unit || '');
  setV('fsInterval', item.poll_interval || 10);
  _fileSrcSetMode(true);
  if (!HdsModal.hasNode(document.getElementById('fileSrcCreateSection'))) {
    toggleFileSourceForm(true);
  }
}

function cancelFileSourceEdit() {
  resetFileSourceForm();
  hdsCloseModalFor('fileSrcCreateSection');
}

async function loadFileSources() {
  const div = document.getElementById('fileSrcList');
  try {
    const resp = await fetch(FILE_SRC_API);
    const json = await resp.json();
    if (!json.success) { div.innerHTML = '<div class="empty">加载失败</div>'; return; }
    const items = json.data || [];
    window.__fileSourcesCache = items;
    setSubTabBadge('filesrc', items.length);
    var hintEl = document.getElementById('fileSrcListHint'); if (hintEl) hintEl.textContent = '共 ' + items.length + ' 条';
    if (items.length === 0) { div.innerHTML = '<div class="empty">暂无文件源配置</div>'; return; }
    const eids = items.map(e => e.entity_id).filter(Boolean);
    const stateMap = await fetchBatchStates(eids);
    let html = '<div class="table-wrap"><table class="auto-fit"><thead><tr><th>名称</th><th>路径</th><th>实体ID</th><th>状态字段</th><th>状态值</th><th>间隔(s)</th><th>上次更新</th><th style="width:130px">操作</th></tr></thead><tbody>';
    items.forEach(e => {
      const st = stateMap[e.entity_id] || {};
      const stVal = (st.state !== undefined && st.state !== null && st.state !== '') ? String(st.state) : '';

      html += '<tr><td><strong>' + escHtml(e.name || '-') + '</strong></td><td>' + escHtml(e.file_path) + '</td>';
      html += '<td style="font-size:12px;white-space:normal;word-break:break-all"><code>' + escHtml(e.entity_id || '-') + '</code></td>';
      html += '<td>' + escHtml(e.state_field || '-') + '</td>';
      html += '<td style="font-size:12px;max-width:240px;white-space:normal;word-break:break-all" title="' + escAttr(stVal) + '">'
        + (stVal ? escHtml(stVal) : '<span class="hint" style="margin:0">' + (st.status === 'offline' ? '离线' : '暂无') + '</span>')
        + '</td>';
      html += '<td>' + (e.poll_interval || 10) + '</td>';
      html += '<td style="font-size:12px;color:var(--text2)">' + fmtTime(e.updated_at) + '</td>';
      html += '<td style="white-space:nowrap"><button class="btn-accent" style="font-size:11px;padding:2px 7px;margin-right:4px" onclick="editFileSource(' + e.id + ')">✏️ 编辑</button>'
        + '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delFileSource(' + e.id + ')">🗑 删除</button></td></tr>';
    });
    html += '</tbody></table></div>';
    div.innerHTML = html;
  } catch(e) { div.innerHTML = '<div class="empty">请求失败</div>'; }
}

async function addFileSource() {
  const name = document.getElementById('fsName').value.trim();
  const icon = (document.getElementById('fsIcon').value || '').trim();
  const unit = (document.getElementById('fsUnit').value || '').trim();
  const filePath = document.getElementById('fsFilePath').value.trim();
  const stateField = document.getElementById('fsStateField').value.trim();
  const prefix = document.getElementById('fsPrefix').value.trim();
  const interval = parseInt(document.getElementById('fsInterval').value) || 10;
  if (!filePath) { showToast('请输入文件路径', false); return; }
  const payload = {
    name, icon, unit, file_path: filePath, state_field: stateField,
    entity_id: prefix, poll_interval: interval,
  };
  if (_fileSrcEditingId) payload.id = _fileSrcEditingId;
  try {
    const resp = await fetch(FILE_SRC_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const json = await resp.json();
    showToast(json.success ? json.message : ('失败: ' + json.error), json.success);
    if (json.success) {
      resetFileSourceForm();
      loadFileSources();
      hdsCloseModalFor('fileSrcCreateSection');
    }
  } catch(e) { showToast('请求失败', false); }
}

async function previewFsJson() {
  const inp = document.getElementById('fsFilePath');
  const path = ((inp && inp.value) || '').trim();
  if (!path) { showToast('请先选择或输入 JSON 文件路径', false); return; }
  try {
    const r = await fetch(FILE_SRC_API + '?preview=' + encodeURIComponent(path));
    const j = await r.json();
    if (!j.success) { showToast(j.error || '预览失败', false); return; }
    const p = j.preview || {};
    const fields = p.fields || [];
    ensurePwDialogStyle();
    const mask = document.createElement('div');
    mask.className = 'hds-pw-mask';
    mask.innerHTML = '<div class="hds-pw-dialog hds-json-dialog" role="dialog" aria-modal="true">'
      + '<h4>👁 JSON 预览 · ' + escHtml(p.path || path) + '</h4>'
      + (p.note ? '<div class="hds-dir-tip">' + escHtml(p.note) + '</div>' : '')
      + '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px">'
      + '<button type="button" class="btn-accent" data-act="pick" data-path="$count">📊 数据条数（$count）</button>'
      + '<button type="button" class="btn-accent" data-act="pick" data-path="$json">🧾 完整 JSON（$json）</button></div>'
      + '<div class="hds-json-fields">'
      + (fields.length ? fields.map(function (f) {
          return '<div class="hds-json-field">'
            + '<code>' + escHtml(f.path) + '</code>'
            + '<span class="hds-json-val">[' + escHtml(f.type) + '] ' + escHtml(f.preview) + '</span>'
            + '<button type="button" class="btn-green" data-act="pick" data-path="'
            + escAttr(f.path) + '">填入</button></div>';
        }).join('') : '<div class="hint" style="padding:10px">未找到可提取的字段路径</div>')
      + '</div>'
      + '<details class="hds-json-raw-wrap"><summary>查看原始 JSON</summary>'
      + '<pre class="hds-json-raw">' + escHtml(p.raw || '') + '</pre></details>'
      + (p.truncated ? '<div class="hint" style="margin-top:6px">原始内容已截断（仅前 4000 字符），字段列表最多 200 项</div>' : '')
      + '<div class="hds-dir-actions"><button class="btn-accent" type="button" data-act="close">关闭</button></div></div>';
    document.body.appendChild(mask);
    const close = function () { mask.remove(); };
    mask.addEventListener('click', function (e) {
      if (e.target === mask || e.target.closest('[data-act="close"]')) { close(); return; }
      const btn = e.target.closest('[data-act="pick"]');
      if (btn) {
        const sf = document.getElementById('fsStateField');
        const fp = btn.getAttribute('data-path') || '';
        if (sf) sf.value = fp;
        const psel = document.getElementById('fsStatePreset');
        if (psel) psel.value = (fp === '$count' || fp === '$json') ? fp : '';
        showToast('已填入状态字段：' + fp, true);
        close();
      }
    });
  } catch (e) { showToast('预览请求失败：' + e, false); }
}

async function delFileSource(id) {
  if (!await HdsDialog.confirm('确定删除？')) return;
  const resp = await fetch(FILE_SRC_API + '?id=' + id, { method: 'DELETE' });
  const json = await resp.json();
  showToast(json.success ? json.message : ('失败: ' + json.error), json.success);
  if (json.success) loadFileSources();
}

// ==============================
//  API 源
// ==============================
const API_SRC_API = '/api/ha_data_store/api_source';
let _apiSrcEditingId = 0;

function _apiSrcSetMode(isEdit) {
  const title = document.getElementById('apiSrcFormTitle');
  if (title) title.textContent = isEdit ? '✏️ 编辑 API 源' : '➕ 添加 API 源';
  const submit = document.getElementById('asSubmitBtn');
  if (submit) submit.textContent = isEdit ? '💾 保存修改' : '添加 API 源';
  const cancel = document.getElementById('asCancelEditBtn');
  if (cancel) cancel.style.display = isEdit ? '' : 'none';
}

function onApiBodyTypeChange() {
  const el = document.getElementById('asBodyType');
  const t = el ? el.value : 'json';
  const body = document.getElementById('asBody');
  const hint = document.getElementById('asBodyHint');
  if (body) {
    body.placeholder = t === 'json' ? '{"user": "me"}'
      : (t === 'form' ? 'key1=value1&key2=value2 或 {"key":"value"}' : '纯文本内容');
  }
  if (hint) {
    hint.textContent = t === 'json'
      ? 'JSON 格式：填合法 JSON（如 {"key": "value"}），按 JSON 发送。'
      : (t === 'form'
        ? '表单格式：填 JSON 对象或 a=1&b=2 原文，按 application/x-www-form-urlencoded 发送。'
        : '纯文本：原样发送，可配合请求头里的 Content-Type 使用。');
  }
}

function onApiStatePresetChange() {
  const sel = document.getElementById('asStatePreset');
  const inp = document.getElementById('asStateField');
  if (sel && inp && sel.value) inp.value = sel.value;
}

function resetApiSourceForm() {
  _apiSrcEditingId = 0;
  const setV = function (id, v) { const el = document.getElementById(id); if (el) el.value = v; };
  setV('asId', '');
  setV('asName', '');
  setV('asIcon', '');
  setV('asUnit', '');
  setV('asUrl', '');
  setV('asStateField', '');
  setV('asStatePreset', '');
  setV('asPrefix', 'sensor.api_');
  setV('asInterval', '60');
  setV('asTimeout', '15');
  setV('asRetries', '5');
  setV('asHeaders', '');
  setV('asParams', '');
  setV('asBody', '');
  setV('asBodyType', 'json');
  const m = document.getElementById('asMethod');
  if (m) m.value = 'GET';
  const st = document.getElementById('asPreviewStatus');
  if (st) { st.style.display = 'none'; st.textContent = ''; }
  onApiBodyTypeChange();
  _apiSrcSetMode(false);
}

function toggleApiSourceForm(force) {
  const sec = document.getElementById('apiSrcCreateSection');
  if (!sec) return;
  const willShow = (force === undefined) ? !HdsModal.hasNode(sec) : !!force;
  if (willShow) {
    if (force === undefined || !_apiSrcEditingId) resetApiSourceForm();
  }
  toggleCreateSection('apiSrcCreateSection', 'apiSrcCreateToggle',
    '➕ 添加 API 源', '✕ 收起添加', _apiSrcEditingId ? 'asName' : 'asUrl', force);
}

function editApiSource(id) {
  const items = window.__apiSourcesCache || [];
  const item = items.find(function (x) { return Number(x.id) === Number(id); });
  if (!item) { showToast('未找到 API 源配置，请先刷新列表', false); return; }
  resetApiSourceForm();
  _apiSrcEditingId = Number(id);
  const setV = function (fid, v) { const el = document.getElementById(fid); if (el) el.value = (v == null ? '' : v); };
  setV('asId', String(item.id));
  setV('asName', item.name || '');
  setV('asIcon', item.icon || '');
  setV('asUnit', item.unit || '');
  setV('asUrl', item.url || '');
  const methodEl = document.getElementById('asMethod');
  if (methodEl) {
    const mval = String(item.method || 'GET').toUpperCase();
    if (!Array.prototype.some.call(methodEl.options, function (o) { return o.value === mval; })) {
      const opt = document.createElement('option');
      opt.value = mval; opt.textContent = mval;
      methodEl.appendChild(opt);
    }
    methodEl.value = mval;
  }
  const sf = item.state_field || '';
  setV('asStateField', sf);
  const presetEl = document.getElementById('asStatePreset');
  if (presetEl) presetEl.value = (sf === '$count' || sf === '$json') ? sf : '';
  setV('asPrefix', item.entity_prefix || 'sensor.api_');
  setV('asInterval', item.poll_interval || 60);
  setV('asTimeout', item.timeout || 15);
  setV('asRetries', item.max_retries || 5);
  setV('asHeaders', item.headers_json || '');
  setV('asParams', item.params_json || '');
  setV('asBody', item.body_json || '');
  setV('asBodyType', item.body_type || 'json');
  onApiBodyTypeChange();
  _apiSrcSetMode(true);
  if (!HdsModal.hasNode(document.getElementById('apiSrcCreateSection'))) {
    toggleApiSourceForm(true);
  }
}

function cancelApiSourceEdit() {
  resetApiSourceForm();
  hdsCloseModalFor('apiSrcCreateSection');
}

function previewApiResponse() {
  const url = (document.getElementById('asUrl') || {}).value || '';
  const urlT = url.trim();
  if (!urlT) { showToast('请输入 API URL', false); return; }
  const payload = {
    action: 'preview',
    url: urlT,
    method: (document.getElementById('asMethod') || {}).value || 'GET',
    headers_json: ((document.getElementById('asHeaders') || {}).value || '').trim(),
    params_json: ((document.getElementById('asParams') || {}).value || '').trim(),
    body_json: ((document.getElementById('asBody') || {}).value || '').trim(),
    body_type: (document.getElementById('asBodyType') || {}).value || 'json',
    timeout: parseInt((document.getElementById('asTimeout') || {}).value) || 15,
  };
  const statusEl = document.getElementById('asPreviewStatus');
  const btn = document.getElementById('asPreviewBtn');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 请求中…'; }
  if (statusEl) { statusEl.style.display = ''; statusEl.textContent = '正在请求接口…'; }
  fetch(API_SRC_API, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }).then(function (resp) { return resp.json(); }).then(function (json) {
    if (!json.success) {
      if (statusEl) statusEl.textContent = '❌ ' + (json.error || '预览失败');
      showToast('预览失败: ' + (json.error || '未知错误'), false);
      return;
    }
    const p = json.preview || {};
    if (statusEl) {
      statusEl.textContent = '✅ HTTP ' + (p.status || 200) + ' · 已解析 ' + (p.fields || []).length + ' 个可选字段';
    }
    const fields = p.fields || [];
    ensurePwDialogStyle();
    const mask = document.createElement('div');
    mask.className = 'hds-pw-mask';
    let fhtml = '';
    if (p.note) fhtml += '<div class="hds-dir-tip">' + escHtml(p.note) + '</div>';
    fhtml += '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px">'
      + '<button type="button" class="btn-accent" data-act="pick" data-path="$count">📊 数据条数（$count）</button>'
      + '<button type="button" class="btn-accent" data-act="pick" data-path="$json">🧾 完整 JSON（$json）</button></div>';
    fhtml += '<div class="hds-json-fields">'
      + (fields.length ? fields.map(function (f) {
          return '<div class="hds-json-field">'
            + '<code>' + escHtml(f.path) + '</code>'
            + '<span class="hds-json-val">[' + escHtml(f.type) + '] ' + escHtml(f.preview) + '</span>'
            + '<button type="button" class="btn-green" data-act="pick" data-path="'
            + escAttr(f.path) + '">填入</button></div>';
        }).join('') : '<div class="hint" style="padding:10px">未找到可点选的字段（响应可能不是 JSON 对象/数组）</div>')
      + '</div>';
    fhtml += '<details class="hds-json-raw-wrap"><summary>查看原始 JSON</summary>'
      + '<pre class="hds-json-raw">' + escHtml(p.raw || '') + '</pre></details>';
    if (p.truncated) fhtml += '<div class="hint" style="margin-top:6px">原始内容已截断（仅前 4000 字符），字段列表最多 200 项</div>';
    fhtml += '<div class="hds-dir-actions"><button class="btn-accent" type="button" data-act="close">关闭</button></div>';
    mask.innerHTML = '<div class="hds-pw-dialog hds-json-dialog" role="dialog" aria-modal="true">'
      + '<h4>👁 响应预览 · 点击字段填入状态字段</h4>' + fhtml + '</div>';
    document.body.appendChild(mask);
    const close = function () { mask.remove(); };
    mask.addEventListener('click', function (e) {
      if (e.target === mask || e.target.closest('[data-act="close"]')) { close(); return; }
      const pick = e.target.closest('[data-act="pick"]');
      if (pick) {
        const pth = pick.getAttribute('data-path') || '';
        const sf = document.getElementById('asStateField');
        if (sf) sf.value = pth;
        const psel = document.getElementById('asStatePreset');
        if (psel) psel.value = (pth === '$count' || pth === '$json') ? pth : '';
        if (statusEl) statusEl.textContent = '✅ 已选择状态字段：' + pth;
        showToast('已填入状态字段：' + pth, true);
        close();
      }
    });
  }).catch(function (e) {
    if (statusEl) statusEl.textContent = '❌ 请求失败';
    showToast('预览请求失败', false);
  }).finally(function () {
    if (btn) { btn.disabled = false; btn.textContent = '🔍 预览响应 / 点选字段'; }
  });
}

async function loadApiSources() {
  const div = document.getElementById('apiSrcList');
  try {
    const resp = await fetch(API_SRC_API);
    const json = await resp.json();
    if (!json.success) { div.innerHTML = '<div class="empty">加载失败</div>'; return; }
    const items = json.data || [];
    window.__apiSourcesCache = items;
    setSubTabBadge('apisrc', items.length);
    var hintEl = document.getElementById('apiSrcListHint'); if (hintEl) hintEl.textContent = '共 ' + items.length + ' 条';
    if (items.length === 0) { div.innerHTML = '<div class="empty">暂无 API 源配置</div>'; return; }
    let html = '<div class="table-wrap"><table class="auto-fit"><thead><tr><th>名称</th><th>URL</th><th>实体ID</th><th>状态字段</th><th>状态值</th><th>间隔(s)</th><th>失败</th><th>上次更新</th><th style="width:130px">操作</th></tr></thead><tbody>';
    items.forEach(e => {
      const ent = e.entity_id || '';
      const st = e.state || '';
      const err = e.state_error || '';
      const entCell = (ent ? '<code>' + escHtml(ent) + '</code>' : '<span class="hint">未创建</span>');
      const stValCell = (st ? escHtml(st) : '<span class="hint" style="margin:0">-</span>')
        + (err ? ' <span style="color:#e57373;font-size:11px">· ' + escHtml(err) + '</span>' : '');
      html += '<tr><td><strong>' + escHtml(e.name || '-') + '</strong></td><td>' + escHtml(e.url) + '</td>';
      html += '<td style="font-size:11px;white-space:normal;word-break:break-all">' + entCell + '</td>';
      html += '<td>' + escHtml(e.state_field || '-') + '</td>';
      html += '<td style="font-size:12px;max-width:240px;white-space:normal;word-break:break-all">' + stValCell + '</td>';
      html += '<td>' + (e.poll_interval || 60) + '</td><td>' + (e.fail_count || 0) + '</td>';
      html += '<td style="font-size:12px;color:var(--text2)">' + fmtTime(e.updated_at) + '</td>';
      html += '<td style="white-space:nowrap"><button class="btn-accent" style="font-size:11px;padding:2px 7px;margin-right:4px" onclick="editApiSource(' + e.id + ')">✏️ 编辑</button>'
        + '<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="delApiSource(' + e.id + ')">🗑 删除</button></td></tr>';
    });
    html += '</tbody></table></div>';
    div.innerHTML = html;
  } catch(e) { div.innerHTML = '<div class="empty">请求失败</div>'; }
}

async function addApiSource() {
  const name = document.getElementById('asName').value.trim();
  const icon = (document.getElementById('asIcon').value || '').trim();
  const unit = (document.getElementById('asUnit').value || '').trim();
  const url = document.getElementById('asUrl').value.trim();
  const method = document.getElementById('asMethod').value;
  const stateField = document.getElementById('asStateField').value.trim();
  const prefix = document.getElementById('asPrefix').value.trim();
  const interval = parseInt(document.getElementById('asInterval').value) || 60;
  const timeout = parseInt(document.getElementById('asTimeout').value) || 15;
  const retries = parseInt(document.getElementById('asRetries').value) || 5;
  const headersRaw = document.getElementById('asHeaders').value.trim();
  const paramsRaw = (document.getElementById('asParams').value || '').trim();
  const bodyRaw = (document.getElementById('asBody').value || '').trim();
  const bodyType = (document.getElementById('asBodyType') || {}).value || 'json';
  if (!url) { showToast('请输入 URL', false); return; }
  const isEdit = !!_apiSrcEditingId;
  const payload = {
    name, icon, unit, url, method, state_field: stateField, entity_prefix: prefix,
    poll_interval: interval, timeout, max_retries: retries,
    headers_json: headersRaw, params_json: paramsRaw, body_json: bodyRaw, body_type: bodyType,
  };
  if (isEdit) payload.id = _apiSrcEditingId;
  try {
    const resp = await fetch(API_SRC_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const json = await resp.json();
    showToast(json.success ? json.message : ('失败: ' + json.error), json.success);
    if (json.success) {
      resetApiSourceForm();
      loadApiSources();
      hdsCloseModalFor('apiSrcCreateSection');
    }
  } catch(e) { showToast('请求失败', false); }
}

async function delApiSource(id) {
  if (!await HdsDialog.confirm('确定删除？')) return;
  const resp = await fetch(API_SRC_API + '?id=' + id, { method: 'DELETE' });
  const json = await resp.json();
  showToast(json.success ? json.message : ('失败: ' + json.error), json.success);
  if (json.success) loadApiSources();
}

// 扩展 switchSubTab
const origSwitchSubTab2 = switchSubTab;
switchSubTab = function(name) {
  origSwitchSubTab2(name);
  if (name === 'device') loadEntities('device');
  if (name === 'env') loadEntities('env');
  if (name === 'export') loadExportConfigs();
  if (name === 'filesrc') loadFileSources();
  if (name === 'apisrc') loadApiSources();
  if (name === 'vacuum') loadVacuumData();
  if (name === 'push') { loadPushTargets(); loadPushControlLogs(); }
  if (name === 'bridge') loadBridgeData();
  if (name === 'virtual') loadVirtualDevices();
  if (name === 'helper') loadHelpers();
  if (name === 'power') loadPowerMeters();
};
