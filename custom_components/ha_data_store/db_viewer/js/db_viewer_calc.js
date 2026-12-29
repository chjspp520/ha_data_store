// ==============================================================================
//  🧮 批量计算（独立模块 db_viewer_calc.js）
//     纯前端：复用 /api/ha_data_store/db_viewer/data 读取行、UPDATE_API 逐格写入。
//     表达式使用受限解析器求值，绝不使用 new Function / eval。
//     支持：数字/字符串/{字段}/NULL、+ - * / %、== != > < >= <=、&& || !、? :、
//           括号、一元正负、Math.round/floor/ceil/abs/min/max、
//           contains/startswith/endswith/lower/upper/trim/len/replace/isnull/notnull/coalesce。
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

    // 标识符 / 裸文本固定值（含中文）
    if (/[A-Za-z_\u0080-\uFFFF]/.test(ch)) {
      const m = /^[A-Za-z_\u0080-\uFFFF][A-Za-z0-9_\u0080-\uFFFF]*/.exec(s.slice(i));
      out.push({ t: 'word', v: m[0] });
      i += m[0].length;
      continue;
    }

    // 双字符运算符必须先于单字符匹配
    const two = s.slice(i, i + 2);
    if (two === '==' || two === '!=' || two === '>=' || two === '<=' ||
        two === '&&' || two === '||') {
      out.push({ t: 'op', v: two });
      i += 2;
      continue;
    }
    if ('+-*/%><.!'.indexOf(ch) >= 0) {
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

const CALC_BARE_FUNCS = [
  'contains', 'startswith', 'endswith', 'lower', 'upper', 'trim',
  'len', 'replace', 'isnull', 'notnull', 'coalesce',
  'date', 'today', 'now', 'datediff',
];
const CALC_MATH_FNS = {
  round: Math.round, floor: Math.floor, ceil: Math.ceil,
  abs: Math.abs, min: Math.min, max: Math.max,
};

// ---- 语法分析（优先级：三元 > || > && > 比较 > 加减 > 乘除 > 一元 > 后缀/原子）----
function calcParse(src) {
  const toks = calcTokenize(src);
  let p = 0;
  const peek = () => toks[p];
  const next = () => toks[p++];
  const eat = (t) => {
    if (toks[p].t !== t) throw new Error('期望 ' + t + '，实际 ' + (toks[p].v || toks[p].t));
    return toks[p++];
  };
  const isOp = (v) => toks[p].t === 'op' && toks[p].v === v;

  function parseExpr() { return parseTernary(); }

  function parseTernary() {
    const cond = parseOr();
    if (peek().t === '?') {
      next();
      const yes = parseExpr();
      eat(':');
      const no = parseTernary();
      return { k: 'tern', cond: cond, yes: yes, no: no };
    }
    return cond;
  }

  function parseOr() {
    let n = parseAnd();
    while (isOp('||')) {
      next();
      n = { k: 'bin', op: '||', l: n, r: parseAnd() };
    }
    return n;
  }

  function parseAnd() {
    let n = parseCompare();
    while (isOp('&&')) {
      next();
      n = { k: 'bin', op: '&&', l: n, r: parseCompare() };
    }
    return n;
  }

  function parseCompareBody() {
    let n = parseAdd();
    while (peek().t === 'op' && ['==', '!=', '>', '<', '>=', '<='].indexOf(peek().v) >= 0) {
      const op = next().v;
      n = { k: 'bin', op: op, l: n, r: parseAdd() };
    }
    return n;
  }
  function parseCompare() { return parseCompareBody(); }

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
    if (peek().t === 'op' && (peek().v === '-' || peek().v === '+' || peek().v === '!')) {
      const op = next().v;
      return { k: 'un', op: op, v: parseUnary() };
    }
    return parsePostfix();
  }

  function parseArgs() {
    eat('(');
    const args = [];
    if (peek().t !== ')') {
      args.push(parseExpr());
      while (peek().t === ',') { next(); args.push(parseExpr()); }
    }
    eat(')');
    return args;
  }

  function parsePostfix() {
    let n = parseAtom();
    for (;;) {
      if (peek().t === 'op' && peek().v === '.') {
        next();
        const fn = eat('word').v;
        if (n.k !== 'ident' || n.v !== 'Math') throw new Error('只允许 Math.xxx 形式的函数');
        if (['round', 'floor', 'ceil', 'abs', 'min', 'max'].indexOf(fn) < 0) {
          throw new Error('不支持的函数: Math.' + fn);
        }
        n = { k: 'call', fn: 'math.' + fn, args: parseArgs() };
        continue;
      }
      if (peek().t === '(') {
        if (n.k !== 'ident') throw new Error('不支持的函数调用');
        if (CALC_BARE_FUNCS.indexOf(n.v) < 0) throw new Error('不支持的函数: ' + n.v);
        n = { k: 'call', fn: n.v, args: parseArgs() };
        continue;
      }
      break;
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
      return { k: 'ident', v: t.v };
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

// ---- 求值 ----
function calcIsEmpty(v) {
  return v === null || v === undefined || (typeof v === 'string' && v.trim() === '');
}
function calcTruthy(v) {
  if (v === null || v === undefined || v === '' || v === false || v === 0) return false;
  return true;
}
function calcIsNumericLike(v) {
  if (v === null || v === undefined || v === '' || typeof v === 'boolean') return false;
  const n = Number(v);
  return Number.isFinite(n);
}
function calcLooseEq(a, b) {
  const ea = (a === null || a === undefined);
  const eb = (b === null || b === undefined);
  if (ea || eb) return ea && eb;
  if (calcIsNumericLike(a) && calcIsNumericLike(b)) return Number(a) === Number(b);
  return String(a) === String(b);
}

function calcFmtYmd(d) {
  const p = function (n) { return String(n).padStart(2, '0'); };
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}
function calcFmtHms(d) {
  const p = function (n) { return String(n).padStart(2, '0'); };
  return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}
function calcToDate(v) {
  if (v === null || v === undefined || v === '') return null;
  if (v instanceof Date) return isNaN(v.getTime()) ? null : v;
  const s = String(v).trim();
  // 支持 2026-12-08[ HH:mm:ss] 或带 T/Z 的 ISO 字符串
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?/.exec(s);
  if (m) {
    return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]),
      Number(m[4] || 0), Number(m[5] || 0), Number(m[6] || 0));
  }
  const d = new Date(s);
  return isNaN(d.getTime()) ? null : d;
}

function calcEval(node, row) {
  if (!node) return null;
  switch (node.k) {
    case 'lit':
      return node.v;
    case 'ident': {
      if (node.v === 'Math') throw new Error('仅支持 Math.round/floor/ceil/abs/min/max');
      return node.v;
    }
    case 'field': {
      const v = row[node.name];
      return (v === undefined || v === null) ? null : v;
    }
    case 'un': {
      const v = calcEval(node.v, row);
      if (node.op === '!') return !calcTruthy(v);
      if (v === null) return null;
      const n = Number(v);
      if (!Number.isFinite(n)) throw new Error('不是有效数字');
      return node.op === '-' ? -n : n;
    }
    case 'bin': {
      if (node.op === '&&') {
        const l = calcEval(node.l, row);
        if (!calcTruthy(l)) return l;
        return calcEval(node.r, row);
      }
      if (node.op === '||') {
        const l = calcEval(node.l, row);
        if (calcTruthy(l)) return l;
        return calcEval(node.r, row);
      }
      const l = calcEval(node.l, row);
      const r = calcEval(node.r, row);
      if (node.op === '==') return calcLooseEq(l, r);
      if (node.op === '!=') return !calcLooseEq(l, r);
      if (node.op === '>' || node.op === '<' || node.op === '>=' || node.op === '<=') {
        if (l === null || r === null) return null;
        let a = l, b = r;
        if (calcIsNumericLike(a) && calcIsNumericLike(b)) { a = Number(a); b = Number(b); }
        else { a = String(a); b = String(b); }
        if (node.op === '>') return a > b;
        if (node.op === '<') return a < b;
        if (node.op === '>=') return a >= b;
        return a <= b;
      }
      if (l === null || r === null) return null;
      switch (node.op) {
        case '+': return Number(l) + Number(r);
        case '-': return Number(l) - Number(r);
        case '*': return Number(l) * Number(r);
        case '/': return Number(l) / Number(r);
        case '%': return Number(l) % Number(r);
        default: throw new Error('不支持的运算符: ' + node.op);
      }
    }
    case 'tern': {
      const c = calcEval(node.cond, row);
      return calcTruthy(c) ? calcEval(node.yes, row) : calcEval(node.no, row);
    }
    case 'call': {
      const fn = node.fn;
      if (fn.indexOf('math.') === 0) {
        const args = node.args.map(function (a) { return calcEval(a, row); });
        if (args.some(function (a) { return a === null; })) return null;
        const nums = args.map(Number);
        if (nums.some(function (n) { return !Number.isFinite(n); })) throw new Error('函数参数不是有效数字');
        return CALC_MATH_FNS[fn.slice(5)].apply(null, nums);
      }
      const args = node.args.map(function (a) { return calcEval(a, row); });
      const a0 = args[0], a1 = args[1], a2 = args[2];
      switch (fn) {
        case 'isnull':
          return calcIsEmpty(a0);
        case 'notnull':
          return !calcIsEmpty(a0);
        case 'coalesce':
          for (let i = 0; i < args.length; i++) {
            if (!calcIsEmpty(args[i])) return args[i];
          }
          return null;
        case 'contains':
          if (a0 === null || a0 === undefined) return false;
          return String(a0).indexOf(String(a1 === null || a1 === undefined ? '' : a1)) >= 0;
        case 'startswith':
          if (a0 === null || a0 === undefined) return false;
          return String(a0).indexOf(String(a1 === null || a1 === undefined ? '' : a1)) === 0;
        case 'endswith':
          if (a0 === null || a0 === undefined) return false;
          return String(a0).slice(-String(a1 === null || a1 === undefined ? '' : a1).length) === String(a1 === null || a1 === undefined ? '' : a1);
        case 'lower':
          return a0 === null || a0 === undefined ? null : String(a0).toLowerCase();
        case 'upper':
          return a0 === null || a0 === undefined ? null : String(a0).toUpperCase();
        case 'trim':
          return a0 === null || a0 === undefined ? null : String(a0).trim();
        case 'len':
          if (a0 === null || a0 === undefined) return 0;
          return Array.isArray(a0) ? a0.length : String(a0).length;
        case 'replace':
          if (a0 === null || a0 === undefined) return null;
          return String(a0).split(String(a1 === null || a1 === undefined ? '' : a1))
            .join(String(a2 === null || a2 === undefined ? '' : a2));
        case 'date': {
          const d = calcToDate(a0);
          return d ? calcFmtYmd(d) : null;
        }
        case 'today': return calcFmtYmd(new Date());
        case 'now': return calcFmtYmd(new Date()) + ' ' + calcFmtHms(new Date());
        case 'datediff': {
          const da = calcToDate(a0), db2 = calcToDate(a1);
          if (!da || !db2) return null;
          return Math.trunc((db2.getTime() - da.getTime()) / 86400000);
        }
        default:
          throw new Error('不支持的函数: ' + fn);
      }
    }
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

function calcSameValue(a, b) {
  const ea = (a === null || a === undefined);
  const eb = (b === null || b === undefined);
  if (ea || eb) return ea && eb;
  if (typeof a === 'number' || typeof b === 'number') {
    const na = Number(a), nb = Number(b);
    if (Number.isFinite(na) && Number.isFinite(nb)) return na === nb;
  }
  return String(a) === String(b);
}

// ---- 弹窗与流程 ----
let calcLastPreview = null;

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

function calcColOptions(selected, includeEmpty) {
  let html = includeEmpty ? '<option value="">（不限定）</option>' : '';
  (currentAllCols || []).forEach(function (c) {
    html += '<option value="' + escAttr(c) + '"' + (c === selected ? ' selected' : '') + '>'
      + escHtml(c) + '</option>';
  });
  return html;
}

function calcCondOpOptions(selected) {
  const ops = [
    ['eq', '等于'],
    ['ne', '不等于'],
    ['gt', '大于'],
    ['ge', '大于等于'],
    ['lt', '小于'],
    ['le', '小于等于'],
    ['contains', '包含'],
    ['ncontains', '不包含'],
    ['startswith', '开头是'],
    ['endswith', '结尾是'],
    ['in', '在列表中（逗号分隔）'],
    ['nin', '不在列表中（逗号分隔）'],
    ['isnull', '为空（NULL 或空串）'],
    ['notnull', '非空'],
    ['regex', '正则匹配'],
    ['eqf', '等于字段'],
    ['nef', '不等于字段'],
    ['gtf', '大于字段'],
    ['ltf', '小于字段'],
  ];
  return ops.map(function (x) {
    return '<option value="' + x[0] + '"' + (x[0] === (selected || 'eq') ? ' selected' : '') + '>' + x[1] + '</option>';
  }).join('');
}

function calcCondRowHTML() {
  return '<div class="calc-cond-row">'
    + '<select class="calc-cond-conn" title="与前一个条件的关系">'
      + '<option value="AND">且</option><option value="OR">或</option></select>'
    + '<select class="calc-cond-field">' + calcColOptions('', false) + '</select>'
    + '<select class="calc-cond-op" onchange="calcCondOpChange(this)">' + calcCondOpOptions('eq') + '</select>'
    + '<input class="calc-cond-val" type="text" placeholder="比较值">'
    + '<select class="calc-cond-field2" style="display:none">' + calcColOptions('', false) + '</select>'
    + '<button type="button" class="btn-del calc-cond-rm" title="删除这个条件" onclick="calcCondRemove(this)">✕</button>'
    + '</div>';
}

function calcCondAdd() {
  const box = document.getElementById('calcCondList');
  if (!box) return;
  const wrap = document.createElement('div');
  wrap.innerHTML = calcCondRowHTML();
  box.appendChild(wrap.firstElementChild);
  calcCondUpdateJoin();
}

function calcCondRemove(btn) {
  const row = btn.closest ? btn.closest('.calc-cond-row') : null;
  if (row) row.remove();
  calcCondUpdateJoin();
}

function calcCondOpChange(sel) {
  const row = sel.closest ? sel.closest('.calc-cond-row') : null;
  if (!row) return;
  const op = sel.value;
  const val = row.querySelector('.calc-cond-val');
  const f2 = row.querySelector('.calc-cond-field2');
  const isFieldCmp = (op === 'eqf' || op === 'nef' || op === 'gtf' || op === 'ltf');
  const noVal = (op === 'isnull' || op === 'notnull' || isFieldCmp);
  if (val) {
    val.style.display = noVal ? 'none' : '';
    val.placeholder = (op === 'in' || op === 'nin') ? '多个值用逗号分隔' : '比较值';
  }
  if (f2) f2.style.display = isFieldCmp ? '' : 'none';
}

function calcCondUpdateJoin() {
  const box = document.getElementById('calcCondList');
  const hint = document.getElementById('calcCondHint');
  const head = document.getElementById('calcCondHead');
  const rows = box ? Array.prototype.slice.call(box.querySelectorAll('.calc-cond-row')) : [];
  rows.forEach(function (row, i) {
    row.classList.toggle('is-first', i === 0);
  });
  if (head) head.style.display = rows.length ? '' : 'none';
  if (hint) {
    const n = rows.length;
    hint.textContent = n === 0
      ? '未设置条件 → 处理范围内所有行都执行'
      : (n === 1 ? '满足这个条件的行才会被修改'
        : '多个条件按每行前面的「且 / 或」判断（且 优先于 或）');
  }
}

// ---- 将：可添加多个字段赋值 ----
function calcLookupTableOptions(selected) {
  const tables = (typeof allTables !== 'undefined' && Array.isArray(allTables)) ? allTables : [];
  let html = '';
  tables.forEach(function (t) {
    if (calcIsProtected(t)) return;
    html += '<option value="' + escAttr(t) + '"' + (t === selected ? ' selected' : '') + '>'
      + escHtml(t) + '</option>';
  });
  return html;
}

function calcAssignRowHTML(a) {
  a = a || {};
  const mode = a.mode || 'fixed';
  const showLookup = mode === 'lookup';
  return '<div class="calc-assign-row">'
    + '<select class="calc-assign-target" title="目标字段">' + calcColOptions(a.target || '', false) + '</select>'
    + '<select class="calc-assign-mode" title="新值怎么来" onchange="calcAssignModeChange(this)">'
      + '<option value="fixed"' + (mode === 'fixed' ? ' selected' : '') + '>固定值</option>'
      + '<option value="field"' + (mode === 'field' ? ' selected' : '') + '>另一个字段的值</option>'
      + '<option value="null"' + (mode === 'null' ? ' selected' : '') + '>空值（NULL）</option>'
      + '<option value="empty"' + (mode === 'empty' ? ' selected' : '') + '>空字符串</option>'
      + '<option value="lookup"' + (mode === 'lookup' ? ' selected' : '') + '>从另一张表按 key 取值</option>'
      + '<option value="expr"' + (mode === 'expr' ? ' selected' : '') + '>表达式（高级）</option>'
    + '</select>'
    + '<input class="calc-assign-value" type="text" placeholder="填要赋的值" value="' + escAttr(a.value || '') + '" '
      + (mode === 'fixed' ? '' : 'style="display:none"') + '>'
    + '<select class="calc-assign-srcfield" ' + (mode === 'field' ? '' : 'style="display:none"') + '>'
      + calcColOptions(a.srcField || '', false) + '</select>'
    + '<span class="calc-assign-lookup" ' + (showLookup ? '' : 'style="display:none"') + '>'
      + '<label><span>本表匹配字段</span><select class="calc-lookup-tkey">' + calcColOptions(a.lookupTargetKeyCol || '', false) + '</select></label>'
      + '<label><span>来源表</span><select class="calc-lookup-table" onchange="calcAssignLookupTableChange(this)">' + calcLookupTableOptions(a.lookupTable || '') + '</select></label>'
      + '<label><span>来源 key 字段</span><select class="calc-lookup-lkey"></select></label>'
      + '<label><span>取此字段的值</span><select class="calc-lookup-lval"></select></label>'
    + '</span>'
    + '<input class="calc-assign-expr" type="text" placeholder="例：{price} * 1.1 或 lower({name})" value="' + escAttr(a.expr || '') + '" '
      + (mode === 'expr' ? '' : 'style="display:none"') + '>'
    + '<button type="button" class="btn-del calc-assign-rm" title="删除这个字段" onclick="calcAssignRemove(this)">✕</button>'
    + '</div>';
}

function calcAssignModeChange(sel) {
  const row = sel.closest ? sel.closest('.calc-assign-row') : null;
  if (!row) return;
  const mode = sel.value;
  const el = function (cls) { return row.querySelector('.' + cls); };
  const v = el('calc-assign-value'), f = el('calc-assign-srcfield'), lk = el('calc-assign-lookup'), e = el('calc-assign-expr');
  if (v) v.style.display = mode === 'fixed' ? '' : 'none';
  if (f) f.style.display = mode === 'field' ? '' : 'none';
  if (lk) lk.style.display = mode === 'lookup' ? '' : 'none';
  if (e) e.style.display = mode === 'expr' ? '' : 'none';
  if (mode === 'lookup') calcLoadLookupCols(row, '');
}

// 跨表取值：按来源表加载列（缓存）
const CALC_LOOKUP_COLS_CACHE = {};
async function calcFetchTableCols(table) {
  if (!table) return [];
  if (CALC_LOOKUP_COLS_CACHE[table]) return CALC_LOOKUP_COLS_CACHE[table];
  try {
    const resp = await fetch('/api/ha_data_store/table_columns?table=' + encodeURIComponent(table));
    const json = await resp.json();
    const cols = (json && json.success ? (json.data || []) : []).map(function (r) { return r.name || r; });
    CALC_LOOKUP_COLS_CACHE[table] = cols;
    return cols;
  } catch (e) {
    return [];
  }
}

async function calcLoadLookupCols(row, wantKey, wantVal) {
  if (!row) return;
  const lt = row.querySelector('.calc-lookup-table');
  const lk = row.querySelector('.calc-lookup-lkey');
  const lv = row.querySelector('.calc-lookup-lval');
  if (!lt || !lk || !lv) return;
  const cols = await calcFetchTableCols(lt.value);
  const opts = cols.map(function (c) {
    return '<option value="' + escAttr(c) + '">' + escHtml(c) + '</option>';
  }).join('');
  lk.innerHTML = opts;
  lv.innerHTML = opts;
  if (wantKey && cols.indexOf(wantKey) >= 0) lk.value = wantKey;
  if (wantVal && cols.indexOf(wantVal) >= 0) lv.value = wantVal;
}

function calcAssignLookupTableChange(sel) {
  const row = sel.closest ? sel.closest('.calc-assign-row') : null;
  if (row) calcLoadLookupCols(row, '', '');
}

function calcAssignAdd(a) {
  const box = document.getElementById('calcAssignList');
  if (!box) return;
  const wrap = document.createElement('div');
  wrap.innerHTML = calcAssignRowHTML(a || {});
  const row = wrap.firstElementChild;
  box.appendChild(row);
  if (a && a.mode === 'lookup') {
    const lt = row.querySelector('.calc-lookup-table');
    if (lt) lt.value = a.lookupTable || lt.value;
    calcLoadLookupCols(row, a.lookupKeyCol || '', a.lookupValueCol || '');
  }
}

function calcAssignRemove(btn) {
  const row = btn.closest ? btn.closest('.calc-assign-row') : null;
  if (!row) return;
  const box = document.getElementById('calcAssignList');
  if (box && box.querySelectorAll('.calc-assign-row').length <= 1) {
    calcStatus('至少保留一个要修改的字段');
    return;
  }
  row.remove();
}

function calcCollectAssignments() {
  const box = document.getElementById('calcAssignList');
  const rows = box ? Array.prototype.slice.call(box.querySelectorAll('.calc-assign-row')) : [];
  const out = [];
  rows.forEach(function (row, idx) {
    const g = function (cls) { return row.querySelector('.' + cls); };
    out.push({
      idx: idx + 1,
      target: (g('calc-assign-target') || {}).value || '',
      mode: (g('calc-assign-mode') || {}).value || 'fixed',
      value: String((g('calc-assign-value') || {}).value || ''),
      srcField: (g('calc-assign-srcfield') || {}).value || '',
      expr: String((g('calc-assign-expr') || {}).value || '').trim(),
      lookupTargetKeyCol: (g('calc-lookup-tkey') || {}).value || '',
      lookupTable: (g('calc-lookup-table') || {}).value || '',
      lookupKeyCol: (g('calc-lookup-lkey') || {}).value || '',
      lookupValueCol: (g('calc-lookup-lval') || {}).value || '',
    });
  });
  return out;
}

function calcCollectConditions() {
  const box = document.getElementById('calcCondList');
  const rows = box ? Array.prototype.slice.call(box.querySelectorAll('.calc-cond-row')) : [];
  const list = [];
  rows.forEach(function (row, i) {
    const g = function (cls) { return row.querySelector('.' + cls); };
    list.push({
      field: (g('calc-cond-field') || {}).value || '',
      op: (g('calc-cond-op') || {}).value || 'eq',
      val: String((g('calc-cond-val') || {}).value || ''),
      field2: (g('calc-cond-field2') || {}).value || '',
      conn: i === 0 ? 'AND' : ((g('calc-cond-conn') || {}).value || 'AND'),
    });
  });
  return list;
}

function calcScopeChanged() {
  const info = document.getElementById('calcScopeInfo');
  if (!info) return;
  const scope = (document.getElementById('calcScope') || {}).value || 'selected';
  if (scope === 'selected') {
    const n = (typeof calcSelectedRows === 'function') ? calcSelectedRows().length : 0;
    info.textContent = '仅修改当前页勾选的行（已勾选 ' + n + ' 行）';
  } else if (scope === 'filtered') {
    const nf = (typeof currentFilters !== 'undefined' && Array.isArray(currentFilters)) ? currentFilters.length : 0;
    info.textContent = nf
      ? '按当前筛选条件（' + nf + ' 条）修改所有页匹配行'
      : '当前没有筛选条件 → 等同「整表所有行」';
  } else {
    info.textContent = '修改整张表的所有行（自动分页读取，慢于勾选行）';
  }
}

function calcReset(clearExpr) {
  calcLastPreview = null;
  window.__calcGeneratedSql = '';
  const pv = document.getElementById('calcPreview');
  if (pv) pv.innerHTML = '';
  calcStatus('');
  if (clearExpr === true) {
    const box = document.getElementById('calcCondList');
    if (box) box.innerHTML = '';
    calcCondAdd();
    const abox = document.getElementById('calcAssignList');
    if (abox) abox.innerHTML = '';
    calcAssignAdd();
    const pol = document.getElementById('calcWritePolicy');
    if (pol) pol.value = 'overwrite';
    calcCondUpdateJoin();
  }
}

function calcPopulateColSelect(sel, selected) {
  if (!sel) return;
  sel.innerHTML = calcColOptions(selected || '', false);
}

function openCalcModal() {
  const table = currentTableName
    || (document.getElementById('tableSelect') || {}).value || '';
  if (!table) { showToast('请先选择数据表', false); return; }
  if (calcIsProtected(table)) { showToast('核心配置表不允许批量计算', false); return; }

  const rows = calcSelectedRows();
  const nameEl = document.getElementById('calcTableName');
  const sumEl = document.getElementById('calcSummary');
  if (nameEl) nameEl.textContent = table;
  const _nf = (typeof currentFilters !== 'undefined' && Array.isArray(currentFilters)) ? currentFilters.length : 0;
  if (sumEl) {
    if (rows.length) {
      sumEl.innerHTML = '当前表 <b>' + escHtml(table) + '</b>，当前页已勾选 <b>' + rows.length + '</b> 行。';
    } else if (_nf) {
      sumEl.innerHTML = '尚未勾选数据行；当前有 <b>' + _nf + '</b> 个筛选条件，已默认只处理「当前筛选结果（所有页）」。';
    } else {
      sumEl.innerHTML = '尚未勾选数据行：可在「处理范围」里改为当前筛选结果或整张表。';
    }
  }
  const cbox = document.getElementById('calcCondList');
  if (cbox) cbox.innerHTML = '';
  calcCondAdd();
  const abox = document.getElementById('calcAssignList');
  if (abox) abox.innerHTML = '';
  calcAssignAdd();

  const scopeSel = document.getElementById('calcScope');
  if (scopeSel) {
    if (rows.length) scopeSel.value = 'selected';
    else if (_nf) scopeSel.value = 'filtered';
    else scopeSel.value = 'all';
  }
  const policySel = document.getElementById('calcWritePolicy');
  if (policySel) policySel.value = 'overwrite';
  CALC_LOOKUP_MAP_CACHE = {};
  calcCondUpdateJoin();
  calcScopeChanged();
  window.__calcGeneratedSql = '';
  document.getElementById('calcModalOverlay').style.display = 'block';
  document.getElementById('calcModal').style.display = 'block';
  calcReset(false);
}

function closeCalcModal() {
  document.getElementById('calcModal').style.display = 'none';
  document.getElementById('calcModalOverlay').style.display = 'none';
}

// 固定值/表达式结果自动归一：数字样式字符串按数字写，其余保持文本
function calcAutoVal(raw) {
  if (raw === null || raw === undefined) return null;
  if (typeof raw === 'number') {
    if (!Number.isFinite(raw)) throw new Error('结果不是有限数字');
    return raw;
  }
  if (typeof raw === 'boolean') return raw ? 1 : 0;
  if (typeof raw === 'string') {
    const t = raw.trim();
    if (/^-?\d+(\.\d+)?$/.test(t)) return Number(t);
    return raw;
  }
  return raw;
}

const CALC_BATCH_API = '/api/ha_data_store/db_viewer/batch_update';
const CALC_PREVIEW_ROWS = 500;

// 按范围取「预览样本」：勾选行全量；筛选/整表最多取前 500 行做预览，执行时服务端按条件一次性更新全部匹配行
async function calcFetchRows(scope) {
  const table = currentTableName;
  if (scope === 'selected') {
    const xs = calcSelectedRows();
    return {
      rows: xs.map(function (x) { return x.row; }),
      note: '仅当前页勾选行', sampled: false,
      matchedTotal: xs.length, previewed: xs.length,
    };
  }
  const useFilter = scope === 'filtered'
    && Array.isArray(currentFilters) && currentFilters.length > 0;
  let rows = [], page = 1, totalPages = 1, matchedTotal = 0;
  while (page <= totalPages && rows.length < CALC_PREVIEW_ROWS) {
    let url = DB_API + '?table=' + encodeURIComponent(table) + '&page=' + page;
    if (currentSortCol) {
      url += '&order_by=' + encodeURIComponent(currentSortCol)
        + '&order_dir=' + encodeURIComponent(currentSortDir || 'DESC');
    }
    if (useFilter) url += '&filter=' + encodeURIComponent(JSON.stringify(currentFilters));
    const resp = await fetch(url);
    const json = await resp.json();
    if (!json.success) throw new Error(json.error || '读取数据失败');
    const d = json.data || {};
    if (page === 1) {
      totalPages = d.total_pages || 1;
      matchedTotal = useFilter
        ? (d.filtered_count != null ? d.filtered_count : 0)
        : (d.total_count != null ? d.total_count : 0);
    }
    (d.rows || []).forEach(function (r) { rows.push(r); });
    page++;
    if (!d.rows || !d.rows.length) break;
    if (page > totalPages) break;
  }
  if (!matchedTotal && rows.length) matchedTotal = rows.length;
  const sampled = rows.length < matchedTotal;
  const note = (scope === 'filtered')
    ? (useFilter ? ('当前筛选条件 ' + currentFilters.length + ' 条') : '无筛选条件（整表）')
    : '整张表';
  return {
    rows: rows, note: note, sampled: sampled,
    matchedTotal: matchedTotal, previewed: rows.length,
  };
}

// 条件求值（单条）
function calcEvalCond(c, row) {
  const raw = row[c.field];
  const has = !(raw === null || raw === undefined);
  const sv = has ? String(raw) : '';
  const cv = String(c.val === null || c.val === undefined ? '' : c.val);
  const op = c.op;
  switch (op) {
    case 'isnull': return !has || sv.trim() === '';
    case 'notnull': return has && sv.trim() !== '';
    case 'eq':
      if (!has) return cv === '';
      if (calcIsNumericLike(raw) && calcIsNumericLike(cv)) return Number(raw) === Number(cv);
      return sv === cv;
    case 'ne':
      if (!has) return cv !== '';
      if (calcIsNumericLike(raw) && calcIsNumericLike(cv)) return Number(raw) !== Number(cv);
      return sv !== cv;
    case 'contains': return sv.indexOf(cv) >= 0;
    case 'ncontains': return sv.indexOf(cv) < 0;
    case 'startswith': return sv.indexOf(cv) === 0;
    case 'endswith': return cv.length === 0 || sv.slice(-cv.length) === cv;
    case 'gt': case 'ge': case 'lt': case 'le': {
      if (!has) return false;
      let a = raw, b = cv;
      if (calcIsNumericLike(a) && calcIsNumericLike(b)) { a = Number(a); b = Number(b); }
      else { a = String(a); b = String(b); }
      if (op === 'gt') return a > b;
      if (op === 'ge') return a >= b;
      if (op === 'lt') return a < b;
      return a <= b;
    }
    case 'in': case 'nin': {
      if (!has) return false;
      const items = cv.split(/[,，]/).map(function (x) { return x.trim().replace(/^['"]|['"]$/g, ''); })
        .filter(function (x) { return x !== ''; });
      if (!items.length) return op === 'nin';
      const match = items.some(function (it) {
        if (calcIsNumericLike(raw) && calcIsNumericLike(it)) return Number(raw) === Number(it);
        return sv === it;
      });
      return op === 'in' ? match : !match;
    }
    case 'regex': {
      if (!has) return false;
      try { return new RegExp(cv).test(sv); } catch (e) { return false; }
    }
    case 'eqf': case 'nef': case 'gtf': case 'ltf': {
      const raw2 = row[c.field2];
      const has2 = !(raw2 === null || raw2 === undefined);
      if (!has || !has2) return false;
      if (op === 'eqf') return calcLooseEq(raw, raw2);
      if (op === 'nef') return !calcLooseEq(raw, raw2);
      let a = raw, b = raw2;
      if (calcIsNumericLike(a) && calcIsNumericLike(b)) { a = Number(a); b = Number(b); }
      else { a = String(a); b = String(b); }
      return op === 'gtf' ? a > b : a < b;
    }
    default: return false;
  }
}

// 多条件：按每行前面的 且/或 组合，且 优先于 或（与 SQL 一致）
function calcRowMatchesConds(conds, row) {
  if (!conds || !conds.length) return true;
  let anyGroupOk = false;
  let currentGroupOk = true;
  for (let i = 0; i < conds.length; i++) {
    const ok = calcEvalCond(conds[i], row);
    const isOr = i > 0 && String(conds[i].conn || 'AND').toUpperCase() === 'OR';
    if (isOr) {
      if (currentGroupOk) anyGroupOk = true;
      currentGroupOk = ok;
    } else {
      currentGroupOk = currentGroupOk && ok;
    }
  }
  if (currentGroupOk) anyGroupOk = true;
  return anyGroupOk;
}

let CALC_LOOKUP_MAP_CACHE = {};

// 读取跨表来源的 key→值 映射（最多 50 页 / 5000 行样本；重复 key 取最小 rowid）
async function calcFetchLookupMap(table, keyCol, valCol) {
  const ck = table + '|' + keyCol + '|' + valCol;
  if (CALC_LOOKUP_MAP_CACHE[ck]) return CALC_LOOKUP_MAP_CACHE[ck];
  const map = new Map();
  let page = 1, totalPages = 1, truncated = false;
  const MAX_PAGES = 50;
  while (page <= totalPages) {
    const url = DB_API + '?table=' + encodeURIComponent(table) + '&page=' + page;
    const resp = await fetch(url);
    const json = await resp.json();
    if (!json.success) throw new Error(json.error || ('读取来源表失败: ' + table));
    const d = json.data || {};
    if (page === 1) totalPages = d.total_pages || 1;
    (d.rows || []).forEach(function (r) {
      const kv = r[keyCol];
      if (kv === null || kv === undefined) return;
      const ks = String(kv);
      const rid = Number(r._rowid || 0);
      const old = map.get(ks);
      if (!old || rid < old.rid) {
        map.set(ks, { value: (r[valCol] === undefined ? null : r[valCol]), rid: rid });
      }
    });
    if (page >= MAX_PAGES && page < totalPages) { truncated = true; break; }
    page++;
  }
  const res = { map: map, truncated: truncated, pages: Math.min(page, totalPages) };
  CALC_LOOKUP_MAP_CACHE[ck] = res;
  return res;
}

async function calcPreview() {
  const table = currentTableName;
  calcLastPreview = null;
  const pv = document.getElementById('calcPreview');
  if (!table) { calcStatus('请先选择数据表'); return; }
  const scope = (document.getElementById('calcScope') || {}).value || 'selected';
  const policy = (document.getElementById('calcWritePolicy') || {}).value || 'overwrite';

  // 1. 条件（可多条，按每行 且/或 组合）
  const conds = calcCollectConditions();
  for (let i = 0; i < conds.length; i++) {
    if (!conds[i].field) { calcStatus('❌ 第 ' + (i + 1) + ' 个条件未选择字段'); return; }
    const op = conds[i].op;
    if ((op === 'eqf' || op === 'nef' || op === 'gtf' || op === 'ltf') && !conds[i].field2) {
      calcStatus('❌ 第 ' + (i + 1) + ' 个条件未选择对比字段'); return;
    }
  }

  // 2. 赋值字段（可多个）
  const assignsRaw = calcCollectAssignments();
  if (!assignsRaw.length) { calcStatus('请至少添加一个要修改的字段'); return; }
  const compiled = [];
  for (let i = 0; i < assignsRaw.length; i++) {
    const r = assignsRaw[i];
    if (!r.target) { calcStatus('❌ 第 ' + r.idx + ' 个字段未选择目标字段'); return; }
    const a = {
      idx: r.idx, target: r.target, mode: r.mode, value: r.value, srcField: r.srcField,
      exprText: r.expr, ast: null,
      lookupTargetKeyCol: r.lookupTargetKeyCol, lookupTable: r.lookupTable,
      lookupKeyCol: r.lookupKeyCol, lookupValueCol: r.lookupValueCol,
    };
    if (r.mode === 'expr') {
      if (!r.expr) { calcStatus('❌ 第 ' + r.idx + ' 个字段未填写表达式'); return; }
      try {
        a.ast = calcParse(r.expr);
        calcCheckFields(a.ast, currentAllCols || []);
      } catch (e) {
        calcStatus('❌ 第 ' + r.idx + ' 个字段的表达式错误: ' + e.message);
        pv.innerHTML = '';
        return;
      }
    } else if (r.mode === 'field' && !r.srcField) {
      calcStatus('❌ 第 ' + r.idx + ' 个字段未选择来源字段'); return;
    } else if (r.mode === 'lookup') {
      if (!r.lookupTable || !r.lookupTargetKeyCol || !r.lookupKeyCol || !r.lookupValueCol) {
        calcStatus('❌ 第 ' + r.idx + ' 个字段的跨表取值配置不完整'); return;
      }
      if (calcIsProtected(r.lookupTable)) {
        calcStatus('❌ 第 ' + r.idx + ' 个字段的来源表受保护，不能作为跨表来源'); return;
      }
    }
    compiled.push(a);
  }

  // 3. 读取范围样本
  calcStatus('读取数据中…');
  let fetched;
  try {
    fetched = await calcFetchRows(scope);
  } catch (e) {
    calcStatus('❌ 读取失败: ' + e.message);
    return;
  }
  const rows = fetched.rows || [];
  if (!rows.length) {
    calcStatus(scope === 'selected' ? '请先勾选要修改的数据行（或在①里改处理范围）' : '处理范围内没有数据行');
    return;
  }

  // 3.1 跨表取值：预载来源表映射
  const lookupMaps = {};
  let lookupTruncated = false;
  for (let i = 0; i < compiled.length; i++) {
    const a = compiled[i];
    if (a.mode !== 'lookup') continue;
    const lk = a.lookupTable + '|' + a.lookupKeyCol + '|' + a.lookupValueCol;
    try {
      if (!lookupMaps[lk]) lookupMaps[lk] = await calcFetchLookupMap(a.lookupTable, a.lookupKeyCol, a.lookupValueCol);
      if (lookupMaps[lk].truncated) lookupTruncated = true;
    } catch (e) {
      calcStatus('❌ 读取跨表来源失败: ' + e.message);
      return;
    }
    a._lookupKey = lk;
  }

  // 4. 逐行判断条件 + 计算每个字段的新值
  const items = [];
  const counts = { writeCells: 0, writeRows: 0, skipCond: 0, skipNonEmpty: 0, skipSame: 0, err: 0 };
  rows.forEach(function (row) {
    const rowid = row._rowid;
    const hit = calcRowMatchesConds(conds, row);
    const results = [];
    let rowWillWrite = false;
    compiled.forEach(function (a) {
      const old = row[a.target];
      const res = { idx: a.idx, target: a.target, old: old, val: null, status: 'skip', reason: '' };
      if (!hit) {
        res.reason = '条件不满足'; counts.skipCond++; results.push(res); return;
      }
      if (policy === 'only_empty' && !calcIsEmpty(old)) {
        res.reason = '目标字段已有值（非空）'; counts.skipNonEmpty++; results.push(res); return;
      }
      try {
        let val;
        if (a.mode === 'null') val = null;
        else if (a.mode === 'empty') val = '';
        else if (a.mode === 'field') {
          const rv = row[a.srcField];
          val = (rv === undefined) ? null : rv;
        } else if (a.mode === 'lookup') {
          const lm = lookupMaps[a._lookupKey];
          const kraw = row[a.lookupTargetKeyCol];
          if (kraw === null || kraw === undefined || !lm) {
            val = null;
          } else {
            const ent = lm.map.get(String(kraw));
            val = ent ? ent.value : null;
          }
        } else if (a.mode === 'expr') {
          val = calcAutoVal(calcEval(a.ast, row));
        } else {
          val = calcAutoVal(a.value);
        }
        res.val = val;
        if (calcSameValue(old, val)) {
          res.status = 'same'; res.reason = '无变化'; counts.skipSame++;
        } else {
          res.status = 'write'; counts.writeCells++; rowWillWrite = true;
        }
      } catch (e) {
        res.status = 'err'; res.reason = e.message || String(e); counts.err++;
      }
      results.push(res);
    });
    if (rowWillWrite) counts.writeRows++;
    items.push({ id: rowid, results: results, willWrite: rowWillWrite });
  });

  calcLastPreview = {
    table: table, scope: scope, scopeLabel: fetched.note, policy: policy,
    assignments: compiled.map(function (a) {
      return {
        target: a.target, mode: a.mode, value: a.value, srcField: a.srcField,
        expr: a.exprText, lookupTargetKeyCol: a.lookupTargetKeyCol,
        lookupTable: a.lookupTable, lookupKeyCol: a.lookupKeyCol, lookupValueCol: a.lookupValueCol,
      };
    }),
    conditions: conds,
    sampled: !!fetched.sampled, matchedTotal: fetched.matchedTotal,
    items: items,
  };

  // 5. 预览表
  const MAX_SHOW = 300;
  let html = '<div style="padding:4px 8px;font-size:11px;color:var(--text2)">'
    + '范围：' + escHtml(fetched.note)
    + ' · 写入方式：' + (policy === 'only_empty' ? '仅空值写入' : '覆盖已有值');
  if (fetched.sampled) {
    html += ' · 共匹配约 <b>' + Number(fetched.matchedTotal) + '</b> 行，仅预览前 <b>'
      + fetched.previewed + '</b> 行；执行时由服务端一次性更新全部匹配行';
  } else {
    html += ' · 共 ' + fetched.matchedTotal + ' 行';
  }
  html += ' · 样本中将写入 <b>' + counts.writeRows + '</b> 行 / <b>' + counts.writeCells + '</b> 个字段值'
    + '（跳过条件 ' + counts.skipCond + ' / 非空 ' + counts.skipNonEmpty
    + ' / 无变化 ' + counts.skipSame + ' / 错误 ' + counts.err + '）</div>';
  if (lookupTruncated) {
    html += '<div style="padding:0 8px 6px;font-size:11px;color:#e6a23c">⚠️ 跨表来源表数据超过预览上限（5000 行），下方预览可能不完整；实际执行由服务端精确完成。</div>';
  }
  html += '<div class="table-wrap" style="margin:0;max-height:none"><table style="width:100%;font-size:12px;border-collapse:collapse"><thead><tr>'
    + '<th style="padding:4px 8px;text-align:left">行ID</th>';
  compiled.forEach(function (a) {
    html += '<th style="padding:4px 8px;text-align:left">#' + a.idx + ' ' + escHtml(a.target) + '</th>';
  });
  html += '</tr></thead><tbody>';
  items.slice(0, MAX_SHOW).forEach(function (it) {
    html += '<tr' + (it.willWrite ? '' : ' style="opacity:.65"') + '>'
      + '<td style="padding:3px 8px;font-family:monospace">' + escHtml(String(it.id)) + '</td>';
    it.results.forEach(function (r) {
      const oldS = escHtml(r.old === null || r.old === undefined ? 'NULL' : String(r.old));
      let cell;
      if (r.status === 'write') {
        cell = oldS + ' → <b style="color:var(--green)">' + escHtml(r.val === null ? 'NULL' : String(r.val)) + '</b>';
      } else if (r.status === 'same') {
        cell = oldS + ' <span style="color:var(--text2)">（无变化）</span>';
      } else if (r.status === 'err') {
        cell = '<span style="color:#e74c3c">错误：' + escHtml(r.reason) + '</span>';
      } else {
        cell = '<span style="color:var(--text2)">跳过：' + escHtml(r.reason) + '</span>';
      }
      html += '<td style="padding:3px 8px">' + cell + '</td>';
    });
    html += '</tr>';
  });
  html += '</tbody></table></div>';
  if (items.length > MAX_SHOW) {
    html += '<div style="padding:6px 8px;font-size:11px;color:var(--text2)">…仅显示前 ' + MAX_SHOW + ' 行（共 ' + items.length + ' 行；执行时会处理全部行）</div>';
  }
  pv.innerHTML = html;
  calcStatus(counts.err
    ? '⚠️ 有 ' + counts.err + ' 处异常（执行时跳过）；确认后点「执行写入」'
    : '✅ 预览完成：将写入 ' + counts.writeRows + ' 行 / ' + counts.writeCells + ' 个字段值');
}

// ==============================
//  📝 生成 SQL（适合大范围修改，不逐行读取）
// ==============================
function calcSqlIdent(name) {
  return '"' + String(name == null ? '' : name).replace(/"/g, '""') + '"';
}
function calcSqlStr(text) {
  return "'" + String(text == null ? '' : text).replace(/'/g, "''") + "'";
}
// 数字样式写裸数字（与 calcAutoVal 一致），其余加引号
function calcSqlNumOrStr(text) {
  const t = String(text == null ? '' : text).trim();
  if (/^-?\d+(\.\d+)?$/.test(t)) return t;
  return calcSqlStr(text);
}

function calcSqlCondClause(c) {
  const col = calcSqlIdent(c.field);
  const v = String(c.val == null ? '' : c.val);
  const colTxt = 'COALESCE(CAST(' + col + " AS TEXT), '')";
  switch (c.op) {
    case 'eq':
      if (v === '') return '(' + col + " IS NULL OR CAST(" + col + " AS TEXT) = '')";
      return col + ' = ' + calcSqlNumOrStr(v);
    case 'ne':
      if (v === '') return '(' + col + " IS NOT NULL AND CAST(" + col + " AS TEXT) <> '')";
      return '(' + col + ' IS NULL OR ' + col + ' <> ' + calcSqlNumOrStr(v) + ')';
    case 'gt': return col + ' > ' + calcSqlNumOrStr(v);
    case 'ge': return col + ' >= ' + calcSqlNumOrStr(v);
    case 'lt': return col + ' < ' + calcSqlNumOrStr(v);
    case 'le': return col + ' <= ' + calcSqlNumOrStr(v);
    case 'contains': return 'instr(' + colTxt + ', ' + calcSqlStr(v) + ') > 0';
    case 'ncontains': return 'instr(' + colTxt + ', ' + calcSqlStr(v) + ') = 0';
    case 'startswith':
      if (!v) return '1=1';
      return 'substr(' + colTxt + ', 1, ' + v.length + ') = ' + calcSqlStr(v);
    case 'endswith':
      if (!v) return '1=1';
      return 'substr(' + colTxt + ', -' + v.length + ') = ' + calcSqlStr(v);
    case 'isnull': return '(' + col + ' IS NULL OR TRIM(' + colTxt + ") = '')";
    case 'notnull': return '(' + col + ' IS NOT NULL AND TRIM(' + colTxt + ") <> '')";
    case 'in': case 'nin': {
      const items = v.split(/[,，]/).map(function (x) { return x.trim().replace(/^['"]|['"]$/g, ''); })
        .filter(function (x) { return x !== ''; });
      if (!items.length) return c.op === 'in' ? '1=0' : '1=1';
      const list = items.map(function (x) { return calcSqlNumOrStr(x); }).join(', ');
      return c.op === 'in' ? ('(' + col + ' IN (' + list + '))') : ('(' + col + ' NOT IN (' + list + '))');
    }
    case 'regex':
      return '(' + col + ' REGEXP ' + calcSqlStr(v) + ')';
    case 'eqf': case 'nef': case 'gtf': case 'ltf': {
      const f2 = c.field2 || '';
      if (!f2) return '1=0';
      const col2 = calcSqlIdent(f2);
      const sym = c.op === 'eqf' ? '=' : (c.op === 'nef' ? '<>' : (c.op === 'gtf' ? '>' : '<'));
      return '(' + col + ' IS NOT NULL AND ' + col2 + ' IS NOT NULL AND ' + col + ' ' + sym + ' ' + col2 + ')';
    }
    default: return '1=1';
  }
}

// 镜像「数据库浏览」当前筛选条件（与后端 /db_viewer/data 的 filter 口径一致）
function calcSqlFilterClause() {
  const out = [];
  const filters = (typeof currentFilters !== 'undefined' && Array.isArray(currentFilters)) ? currentFilters : [];
  filters.forEach(function (f) {
    if (!f || !f.col) return;
    const col = calcSqlIdent(f.col);
    const val = f.val == null ? '' : String(f.val);
    switch (f.op) {
      case 'eq': out.push(col + ' = ' + calcSqlStr(val)); break;
      case 'neq': out.push(col + ' <> ' + calcSqlStr(val)); break;
      case 'contains': out.push(col + ' LIKE ' + calcSqlStr('%' + val + '%')); break;
      case 'gt': out.push(col + ' > ' + calcSqlStr(val)); break;
      case 'lt': out.push(col + ' < ' + calcSqlStr(val)); break;
      case 'gte': out.push(col + ' >= ' + calcSqlStr(val)); break;
      case 'lte': out.push(col + ' <= ' + calcSqlStr(val)); break;
      case 'null': out.push(col + ' IS NULL'); break;
      case 'notnull': out.push(col + ' IS NOT NULL'); break;
      default: break;
    }
  });
  return out;
}

// 单个赋值字段的 SQL 右侧表达式
function calcSqlAssignExpr(a) {
  if (a.mode === 'null') return 'NULL';
  if (a.mode === 'empty') return "''";
  if (a.mode === 'field') {
    if (!a.srcField) throw new Error('字段 ' + a.idx + ' 未选择来源字段');
    return calcSqlIdent(a.srcField);
  }
  if (a.mode === 'expr') {
    throw new Error('表达式（高级）暂不支持自动生成 SQL，请直接点「执行写入」（服务端支持）或改用其他赋值方式');
  }
  if (a.mode === 'lookup') {
    if (!a.lookupTable || !a.lookupTargetKeyCol || !a.lookupKeyCol || !a.lookupValueCol) {
      throw new Error('字段 ' + a.idx + ' 的跨表取值配置不完整');
    }
    if (calcIsProtected(a.lookupTable)) throw new Error('字段 ' + a.idx + ' 的来源表受保护');
    return '(SELECT lv.' + calcSqlIdent(a.lookupValueCol) + ' FROM ' + calcSqlIdent(a.lookupTable) + ' AS lv'
      + ' WHERE lv.' + calcSqlIdent(a.lookupKeyCol) + ' = ' + calcSqlIdent(currentTableName) + '.' + calcSqlIdent(a.lookupTargetKeyCol)
      + ' ORDER BY lv.rowid LIMIT 1)';
  }
  return calcSqlNumOrStr(a.value);
}

function calcGenerateSql() {
  const table = currentTableName;
  if (!table) { calcStatus('请先选择数据表'); return; }
  const pv = document.getElementById('calcPreview');
  const scope = (document.getElementById('calcScope') || {}).value || 'selected';
  const policy = (document.getElementById('calcWritePolicy') || {}).value || 'overwrite';
  const conds = calcCollectConditions();
  for (let i = 0; i < conds.length; i++) {
    if (!conds[i].field) { calcStatus('❌ 第 ' + (i + 1) + ' 个条件未选择字段'); return; }
  }
  const assigns = calcCollectAssignments();
  if (!assigns.length) { calcStatus('请至少添加一个要修改的字段'); return; }
  const setClauses = [];
  const targets = [];
  try {
    assigns.forEach(function (a) {
      if (!a.target) throw new Error('第 ' + (a.idx) + ' 个字段未选择目标字段');
      const t = calcSqlIdent(a.target);
      const rhs = calcSqlAssignExpr(a);
      if (policy === 'only_empty') {
        setClauses.push(t + ' = CASE WHEN (' + t + " IS NULL OR TRIM(COALESCE(CAST(" + t + " AS TEXT), '')) = '') THEN " + rhs + ' ELSE ' + t + ' END');
      } else {
        setClauses.push(t + ' = ' + rhs);
      }
      if (targets.indexOf(a.target) < 0) targets.push(a.target);
    });
  } catch (e) {
    calcStatus('❌ ' + e.message);
    return;
  }

  const whereParts = [];
  let scopeDesc = '';
  if (scope === 'selected') {
    const ids = (typeof getSelectedRowIds === 'function') ? getSelectedRowIds() : [];
    if (!ids.length) { calcStatus('❌ 已勾选的行范围下没有勾选任何行；请勾选，或改用筛选结果/整表'); return; }
    whereParts.push('rowid IN (' + ids.join(',') + ')');
    scopeDesc = '已勾选的行（' + ids.length + ' 行）';
  } else if (scope === 'filtered') {
    const fs = calcSqlFilterClause();
    if (fs.length) {
      whereParts.push('(' + fs.join(' AND ') + ')');
      scopeDesc = '当前筛选结果（' + fs.length + ' 个筛选条件）';
    } else {
      scopeDesc = '当前无筛选条件（整张表）';
    }
  } else {
    scopeDesc = '整张表所有行';
  }

  if (conds.length) {
    const pieces = conds.map(function (c, i) {
      const p = '(' + calcSqlCondClause(c) + ')';
      if (i === 0) return p;
      return ' ' + (String(c.conn || 'AND').toUpperCase() === 'OR' ? 'OR' : 'AND') + ' ' + p;
    }).join('');
    whereParts.push('(' + pieces + ')');
  }

  // 仅空值写入：SQL 用 CASE WHEN 实现（每个字段各自仅在自己为空时才改），SELECT 计数按「任一目标为空」估计
  let countWhereParts = whereParts.slice();
  if (policy === 'only_empty') {
    const empties = targets.map(function (tName) {
      const t = calcSqlIdent(tName);
      return '(' + t + " IS NULL OR TRIM(COALESCE(CAST(" + t + " AS TEXT), '')) = '')";
    });
    countWhereParts.push('(' + empties.join(' OR ') + ')');
  }
  const whereSql = whereParts.length ? ('WHERE ' + whereParts.join(' AND ')) : '';
  const countWhereSql = countWhereParts.length ? ('WHERE ' + countWhereParts.join(' AND ')) : '';
  const tbl = calcSqlIdent(table);
  let sql = '-- 表：' + table + ' · 范围：' + scopeDesc + '\n'
    + '-- 由「🧮 批量计算」生成；请复制到「SQL」页签确认后执行（大范围修改无需逐行读取）。\n'
    + 'SELECT COUNT(*) AS matched_rows FROM ' + tbl
    + (countWhereSql ? '\n' + countWhereSql : '') + ';\n\n'
    + 'UPDATE ' + tbl + '\nSET ' + setClauses.join(',\n    ')
    + (whereSql ? '\n' + whereSql : '') + ';\n';
  window.__calcGeneratedSql = sql;
  // 把生成的 SQL 也写入本地日志（日志查看页可见；失败不影响界面）
  try {
    fetch('/api/ha_data_store/db_viewer/calc_log_sql', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ table: table, sql: sql }),
    }).catch(function () { /* ignore */ });
  } catch (e) { /* ignore */ }
  calcStatus('✅ 已生成 SQL（已记录到本地日志；未执行写入），可复制到「SQL」页签执行');
  if (pv) {
    pv.innerHTML = '<div style="padding:8px">'
      + '<div style="display:flex;gap:8px;align-items:center;margin-bottom:6px;flex-wrap:wrap">'
      + '<button class="btn-accent" type="button" onclick="calcCopySql()" style="padding:3px 10px;font-size:12px">📋 复制 SQL</button>'
      + '<span class="hint" style="margin:0;font-size:11px">执行前可先跑 SELECT COUNT(*) 核对影响行数</span>'
      + '</div>'
      + '<pre style="margin:0;white-space:pre-wrap;word-break:break-all;font-family:monospace;font-size:11px;line-height:1.7;background:#0d1117;padding:10px;border-radius:6px;border:1px solid var(--border)">'
      + escHtml(sql) + '</pre></div>';
  }
}

async function calcCopySql() {
  const sql = window.__calcGeneratedSql || '';
  if (!sql) { calcStatus('还没有生成 SQL'); return; }
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(sql);
      showToast('SQL 已复制', true);
      return;
    }
  } catch (e) { /* fall through */ }
  const ta = document.createElement('textarea');
  ta.value = sql;
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand('copy'); showToast('SQL 已复制', true); }
  catch (e) { showToast('复制失败，请手动选中复制', false); }
  ta.remove();
}

async function calcExecute() {
  const p = calcLastPreview;
  if (!p) { calcStatus('请先点「预览」，确认后再执行'); return; }
  const writeCells = [];
  p.items.forEach(function (it) {
    (it.results || []).forEach(function (r) {
      if (r.status === 'write') writeCells.push({ rowid: it.id, target: r.target, val: r.val });
    });
  });
  if (p.scope === 'selected' && !writeCells.length) {
    calcStatus('没有可写入的字段值（全部跳过 / 无变化）');
    return;
  }
  const backupOn = !!(document.getElementById('calcBackupOn') || {}).checked;
  const targetNames = p.assignments.map(function (a) { return a.target; }).join('、');
  const scopeLabel = p.sampled
    ? ('共匹配约 ' + p.matchedTotal + ' 行（预览前 ' + p.items.length + ' 行）')
    : ('共 ' + p.items.length + ' 行');
  const confirmMsg = '确认执行批量写入？\n\n表：' + p.table + '\n字段：' + targetNames
    + '\n范围：' + p.scopeLabel + '（' + scopeLabel + '）'
    + '\n写入方式：' + (p.policy === 'only_empty' ? '仅空值写入（字段为空才写）' : '覆盖已有值')
    + '\n执行前备份旧值：' + (backupOn ? '是（可在「🗂 备份记录」恢复/删除）' : '否')
    + '\n\n服务端将按条件一次性 UPDATE 全部匹配行（单事务），并在日志留下 [db_edit] 记录。';
  if (!await HdsDialog.confirm(confirmMsg)) return;

  calcStatus('服务端执行中…');
  try {
    const payload = {
      table: p.table,
      assignments: p.assignments.map(function (a) {
        return {
          target: a.target, value_mode: a.mode, value: a.value, value_field: a.srcField,
          expr: a.expr || '',
          lookup_target_key_col: a.lookupTargetKeyCol || '',
          lookup_table: a.lookupTable || '',
          lookup_key_col: a.lookupKeyCol || '',
          lookup_value_col: a.lookupValueCol || '',
        };
      }),
      conditions: p.conditions, policy: p.policy, scope: p.scope, backup: backupOn,
      row_ids: p.scope === 'selected'
        ? ((typeof getSelectedRowIds === 'function') ? getSelectedRowIds() : []) : [],
      filters: p.scope === 'filtered'
        ? ((typeof currentFilters !== 'undefined' && Array.isArray(currentFilters)) ? currentFilters : []) : [],
    };
    const resp = await fetch(CALC_BATCH_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const json = await resp.json();
    if (!json || !json.success) {
      calcStatus('❌ 执行失败: ' + ((json && json.error) || '未知错误'));
      return;
    }
    let msg = '✅ 已更新 ' + (json.affected || 0) + ' 行';
    if (json.backup_id) msg += '（已备份旧值：' + (json.backup_rows || 0) + ' 行，可在「🗂 备份记录」撤销/删除）';
    calcStatus(msg);
    calcLastPreview = null;
    const bb = document.getElementById('calcBackupBox');
    if (bb && bb.style.display !== 'none') calcLoadBackups();
    if (currentTableName === p.table && typeof loadTable === 'function') loadTable(currentPage || 1);
  } catch (e) {
    calcStatus('❌ 请求失败: ' + e);
  }
}

// ==============================
//  🗂 旧值备份记录：列表 / 恢复（撤销）/ 删除 / 清空
// ==============================
const CALC_BACKUP_API = '/api/ha_data_store/db_viewer/calc_backups';

function calcToggleBackups(force) {
  const box = document.getElementById('calcBackupBox');
  if (!box) return;
  const show = (force === undefined) ? (box.style.display === 'none') : !!force;
  box.style.display = show ? '' : 'none';
  if (show) calcLoadBackups();
}

async function calcLoadBackups() {
  const list = document.getElementById('calcBackupList');
  if (!list) return;
  list.innerHTML = '<div class="hint" style="margin:0">加载中…</div>';
  try {
    const resp = await fetch(CALC_BACKUP_API);
    const json = await resp.json();
    if (!json || !json.success) {
      list.innerHTML = '<div class="hint" style="margin:0;color:#e74c3c">加载失败：' + escHtml((json && json.error) || '未知错误') + '</div>';
      return;
    }
    const items = json.backups || [];
    if (!items.length) {
      list.innerHTML = '<div class="hint" style="margin:0">暂无备份记录（执行写入时勾选「执行前备份旧值」会自动生成）</div>';
      return;
    }
    let html = '<div class="table-wrap" style="margin:0;max-height:220px"><table style="width:100%;font-size:12px;border-collapse:collapse"><thead><tr>'
      + '<th style="padding:4px 8px;text-align:left">#</th><th style="padding:4px 8px;text-align:left">时间</th>'
      + '<th style="padding:4px 8px;text-align:left">表</th><th style="padding:4px 8px;text-align:left">字段</th>'
      + '<th style="padding:4px 8px;text-align:left">影响行数</th><th style="padding:4px 8px;text-align:left">备份行数</th>'
      + '<th style="padding:4px 8px;text-align:left">操作</th></tr></thead><tbody>';
    items.forEach(function (b) {
      const cols = (b.columns || []).join(', ');
      html += '<tr>'
        + '<td style="padding:3px 8px">' + escHtml(String(b.id)) + '</td>'
        + '<td style="padding:3px 8px;font-size:11px">' + escHtml(b.created_at || '-') + '</td>'
        + '<td style="padding:3px 8px"><code>' + escHtml(b.table || '-') + '</code></td>'
        + '<td style="padding:3px 8px;font-size:11px">' + escHtml(cols || '-') + '</td>'
        + '<td style="padding:3px 8px">' + escHtml(String(b.affected != null ? b.affected : '-')) + '</td>'
        + '<td style="padding:3px 8px">' + escHtml(String(b.row_count != null ? b.row_count : '-')) + '</td>'
        + '<td style="padding:3px 8px;white-space:nowrap">'
        + '<button class="btn-green" type="button" style="font-size:11px;padding:2px 8px;margin-right:4px" onclick="calcRestoreBackup(' + Number(b.id) + ')">↩ 恢复旧值</button>'
        + '<button class="btn-del" type="button" style="font-size:11px;padding:2px 8px" onclick="calcDeleteBackup(' + Number(b.id) + ')">🗑 删除</button>'
        + '</td></tr>';
    });
    html += '</tbody></table></div>';
    list.innerHTML = html;
  } catch (e) {
    list.innerHTML = '<div class="hint" style="margin:0;color:#e74c3c">加载失败：' + escHtml(String(e)) + '</div>';
  }
}

async function calcRestoreBackup(id) {
  if (!await HdsDialog.confirm('确认将备份 #' + id + ' 中记录的旧值恢复回原表？\n\n恢复后该备份记录会被移除。')) return;
  try {
    const resp = await fetch(CALC_BACKUP_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'restore', id: id }),
    });
    const json = await resp.json();
    if (!json || !json.success) { calcStatus('❌ 恢复失败: ' + ((json && json.error) || '未知错误')); return; }
    calcStatus('✅ ' + (json.message || '已恢复旧值'));
    calcLoadBackups();
    if (typeof loadTable === 'function') loadTable(currentPage || 1);
  } catch (e) { calcStatus('❌ 请求失败: ' + e); }
}

async function calcDeleteBackup(id) {
  if (!await HdsDialog.confirm('确认删除备份 #' + id + '？删除后无法再恢复旧值。')) return;
  try {
    const resp = await fetch(CALC_BACKUP_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'delete', id: id }),
    });
    const json = await resp.json();
    if (!json || !json.success) { calcStatus('❌ 删除失败: ' + ((json && json.error) || '未知错误')); return; }
    calcStatus('✅ 备份 #' + id + ' 已删除');
    calcLoadBackups();
  } catch (e) { calcStatus('❌ 请求失败: ' + e); }
}

async function calcClearBackups() {
  if (!await HdsDialog.confirm('确认清空全部备份记录？清空后无法再恢复旧值。')) return;
  try {
    const resp = await fetch(CALC_BACKUP_API, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'clear' }),
    });
    const json = await resp.json();
    if (!json || !json.success) { calcStatus('❌ 清空失败: ' + ((json && json.error) || '未知错误')); return; }
    calcStatus('✅ ' + (json.message || '已清空全部备份'));
    calcLoadBackups();
  } catch (e) { calcStatus('❌ 请求失败: ' + e); }
}
