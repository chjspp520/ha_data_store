// ============================================================
// db_viewer.js：由 db_viewer.js 拆分出的独立功能脚本（按顺序加载，共享全局作用域）
// ============================================================
// ==============================
//  API Key 自动注入
// ==============================
// 右上角显示集成版本号（服务端注入 window.__HDS_VERSION__）
(function () {
  var v = window.__HDS_VERSION__ || '';
  var el = document.getElementById('hdsVersion');
  if (el && v) el.textContent = 'v' + v;
})();

function getPageKey() {
  return window.__HDS_RUNTIME_KEY__
    || new URLSearchParams(window.location.search).get('key')
    || window.__HDS_FIRST_KEY__ || '';
}
// 下载链接（<a>/window.open 不能加请求头）用 query 传 key；仅同源注入
function withPageKey(url) {
  const k = (typeof getPageKey === 'function') ? getPageKey() : '';
  if (!k || !url) return url;
  try {
    const u = new URL(String(url), window.location.href);
    if (u.origin !== window.location.origin) return url;
    u.searchParams.set('key', k);
    return u.pathname + u.search + u.hash;
  } catch (e) { return url; }
}
// ==============================
//  统一数据请求层 HdsRequest
// ==============================
// 所有 window.fetch 都经此网关（包括 health.js / billhub.js / 后续新模块）：
//   · 自动带 API Key（同源 /api/ha_data_store/）
//   · 在途合并：同一 GET 进行中时复用请求，各自拿独立 Response.clone()
//   · 短时缓存：GET 成功响应缓存 5 秒（仅 resp.ok）
//   · 写操作（非 GET）发起时清空 GET 缓存
//   · 绕过：URL 带 noCache=1 或 init.cache === 'no-store'
// 调试：HdsRequest.stats → {cache, inflight}；HdsRequest.clear() 手动清空。
const HdsRequest = (function () {
  if (window.__HDS_FETCH_WRAP__) return window.HdsRequest;
  window.__HDS_FETCH_WRAP__ = true;
  const origFetch = window.fetch.bind(window);
  const TTL = 5000;
  const cache = new Map();     // ckey -> {ts, resp}
  const inflight = new Map();  // ckey -> Promise<Response>

  function normalize(url, init) {
    let out = url;
    let nextInit = init;
    try {
      if (typeof out === 'string' && out.indexOf('/api/ha_data_store/') >= 0) {
        const u = new URL(out, window.location.href);
        // 只处理同源；优先用 Authorization: Bearer，避免 API Key 落在 URL/访问日志/Referer
        if (u.origin === window.location.origin && !u.searchParams.get('key')) {
          const k = getPageKey();
          if (k) {
            const headers = new Headers((init && init.headers) || {});
            if (!headers.has('Authorization')) headers.set('Authorization', 'Bearer ' + k);
            nextInit = Object.assign({}, init || {}, {headers: headers});
          }
        }
      }
    } catch (e) { /* 包装失败就按原样发 */ }
    let ckey = '';
    try {
      const u = new URL(out, window.location.href);
      u.searchParams.delete('key');
      u.searchParams.delete('noCache');
      const method = ((init && init.method) || 'GET').toUpperCase();
      ckey = method + ' ' + u.pathname + u.search;
    } catch (e) {}
    return { url: out, ckey, init: nextInit };
  }

  function request(input, init) {
    // 非字符串 input（Request 对象）保持原行为，仅做 key 注入
    if (typeof input !== 'string') {
      const n = normalize(String((input && input.url) || ''), init);
      return origFetch(n.url && n.url !== 'undefined' ? n.url : input, n.init);
    }
    const n = normalize(input, init);
    const method = ((init && init.method) || 'GET').toUpperCase();
    const bypass = input.indexOf('noCache=1') >= 0
      || (init && init.cache === 'no-store')
      || (init && init.headers && init.headers['X-HDS-NoCache']);
    const canCache = method === 'GET' && !(init && init.body) && !bypass && !!n.ckey;

    if (method !== 'GET') { cache.clear(); inflight.clear(); }
    if (canCache) {
      const hit = cache.get(n.ckey);
      if (hit && Date.now() - hit.ts < TTL) return Promise.resolve(hit.resp.clone());
      const fly = inflight.get(n.ckey);
      if (fly) return fly.then(r => r.clone());
    }
    const p = origFetch(n.url, n.init).then(resp => {
      if (canCache && resp.ok) cache.set(n.ckey, { ts: Date.now(), resp: resp.clone() });
      return resp;
    }).finally(() => { if (canCache) inflight.delete(n.ckey); });
    if (canCache) inflight.set(n.ckey, p);
    return canCache ? p.then(r => r.clone()) : p;
  }

  return {
    fetch: request,
    clear() { cache.clear(); inflight.clear(); },
    stats() { return { cache: cache.size, inflight: inflight.size }; },
  };
})();
window.HdsRequest = HdsRequest;
window.fetch = HdsRequest.fetch;

// 首屏聚合数据缓存（独立模块 api_bootstrap.py：/db_viewer/bootstrap + /db_viewer/monitor_bundle）
// 只读轻量请求优先命中缓存；任何字段缺失或接口未就绪时自动回退原单请求，零回归。
const HdsBoot = {
  data: Object.create(null),
  errors: Object.create(null),
  ready: false,
  _pending: Object.create(null),
  MAP: {
    '/api/ha_data_store/recent/exclude': 'recent_exclude',
    '/api/ha_data_store/onthisday/exclude': 'onthisday_exclude',
    '/api/ha_data_store/attr_types': 'attr_types',
    '/api/ha_data_store/metrics': 'metrics',
    '/api/ha_data_store/metrics?enabled_only=0': 'metrics',
    '/api/ha_data_store/daily_stats': 'daily_stats',
    '/api/ha_data_store/ph/users': 'ph_users',
    '/api/ha_data_store/billhub/users': 'billhub_users',
    '/api/ha_data_store/billhub/sources': 'billhub_sources',
    '/api/ha_data_store/billhub/columns': 'billhub_columns',
    '/api/ha_data_store/routes': 'routes',
    '/api/ha_data_store/ext_manage': 'ext_manage',
    '/api/ha_data_store/push_targets': 'push_targets',
    '/api/ha_data_store/comm/tokens': 'comm_tokens',
    '/api/ha_data_store/stats': 'stats',
    '/api/ha_data_store/media/playlists': 'media_playlists',
    '/api/ha_data_store/power_energy?type=configs': 'power_energy_configs',
    '/api/ha_data_store/footprint/overview': 'footprint_overview',
    '/api/ha_data_store/footprint/users': 'footprint_users',
    '/api/ha_data_store/event_store/configs': 'event_store_configs',
    '/api/ha_data_store/event_store/periods': 'event_store_periods',
    '/api/ha_data_store/event_store/events?size=1': 'event_store_latest',
    '/api/ha_data_store/bridge/connections': 'bridge_connections',
    '/api/ha_data_store/bridge/entities': 'bridge_entities',
    '/api/ha_data_store/virtual_device': 'virtual_devices',
    '/api/ha_data_store/automations?page=1&size=200': 'automations',
    '/api/ha_data_store/helper': 'helper',
    '/api/ha_data_store/ph?type=ph_meta': 'ph_meta',
    '/api/ha_data_store/timer': 'timer',
    '/api/ha_data_store/timer/history?limit=20': 'timer_history',
    '/api/ha_data_store/entity_groups?enabled=all&include_members=1': 'entity_groups',
  },
  async load(path, tag) {
    // 同一 path 只发一次；后续调用复用 in-flight Promise
    if (this._pending[path]) return this._pending[path];
    const p = (async () => {
      try {
        const r = await fetch(path);
        const j = await r.json();
        if (j && j.success && j.data) {
          Object.assign(this.data, j.data);
          this.ready = true;
          if (j.errors) Object.assign(this.errors, j.errors);
        }
        return j;
      } catch (e) {
        this.errors[tag || path] = String(e);
        return null;
      }
    })();
    this._pending[path] = p;
    return p;
  },
  _key(url) {
    try {
      const u = new URL(url, window.location.href);
      if (u.origin !== window.location.origin) return '';
      u.searchParams.delete('key');
      return u.pathname + (u.search || '');
    } catch (e) { return String(url || '').split('?key=')[0]; }
  },
  // 与 fetch(url).then(r => r.json()) 结构等价；命中缓存直接返回 Promise.resolve
  // 若聚合请求正在进行中则先等待，避免 ui.js 抢跑导致重复请求
  async fetchJSON(url) {
    const k = this._key(url);
    const field = this.MAP[k];
    if (field) {
      const pending = Object.values(this._pending);
      if (pending.length) await Promise.all(pending);
      if (Object.prototype.hasOwnProperty.call(this.data, field)) {
        const out = Object.assign({ success: true }, this.data[field]);
        // 兼容旧版 bootstrap 中未包 data 的字段（stats / media_playlists）
        if (!out.data && (out.db_size || out.playlists)) {
          out.data = out;
        }
        return out;
      }
    } else if (k && k.indexOf('/api/ha_data_store/ph?type=ph_status&person=') === 0) {
      // 动态用户列表：先等待聚合请求就绪，再按 person_key 命中 ph_status 字典
      const pending = Object.values(this._pending);
      if (pending.length) await Promise.all(pending);
      const st = this.data.ph_status;
      if (st) {
        const person = decodeURIComponent(k.split('person=')[1] || '');
        if (Object.prototype.hasOwnProperty.call(st, person)) {
          return Object.assign({ success: true }, st[person]);
        }
      }
    }
    return fetch(url).then(r => r.json());
  },
};
window.HdsBoot = HdsBoot;

// ==============================
//  总开关状态提示条（读取权限接口的 switches，关闭时在页面顶部提示并可跳转）
// ==============================
const HdsSwitchBar = (function () {
  let _cache = null;
  let _ts = 0;
  let _loading = null;
  function _esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  async function load(force) {
    if (!force && _cache && Date.now() - _ts < 8000) return _cache;
    if (_loading) return _loading;
    _loading = (async function () {
      try {
        const r = await fetch('/api/ha_data_store/admin/permissions?noCache=1');
        const j = await r.json();
        if (j && j.success && Array.isArray(j.switches)) {
          const m = {};
          j.switches.forEach(function (s) { if (s && s.key) m[s.key] = s; });
          _cache = m;
          _ts = Date.now();
          return m;
        }
      } catch (e) { /* 无管理会话等情况下静默隐藏提示条 */ }
      return _cache;
    })();
    try { return await _loading; } finally { _loading = null; }
  }
  function goPermissions() {
    try {
      if (typeof switchTab === 'function') switchTab('api');
      if (typeof switchApiSubTab === 'function') switchApiSubTab('keys');
      setTimeout(function () {
        const el = document.getElementById('permSwitches');
        if (el && el.scrollIntoView) el.scrollIntoView({ block: 'center', behavior: 'smooth' });
      }, 120);
    } catch (e) {}
  }
  async function refresh(tab, sub) {
    const box = document.getElementById('hdsGlobalSwitchBanner');
    if (!box) return;
    let keys = [];
    if (tab === 'manage') keys = ['api_enabled', 'db_edit_enabled'];
    else if (tab === 'monitor' || tab === 'api') keys = ['api_enabled'];
    else if (tab === 'backup') keys = ['api_enabled', 'db_edit_enabled'];
    if (tab === 'manage' && sub === 'push') keys = ['api_enabled', 'db_edit_enabled', 'push_control_enabled'];
    if (!keys.length) { box.style.display = 'none'; box.innerHTML = ''; return; }
    const map = await load(false);
    if (!map) { box.style.display = 'none'; return; }
    const off = keys.filter(function (k) { return map[k] && map[k].state === false; });
    if (!off.length) { box.style.display = 'none'; box.innerHTML = ''; return; }
    box.style.display = '';
    box.innerHTML = '⚠ 以下总开关未开启：<b>'
      + off.map(function (k) { return _esc(map[k].name || k); }).join('、')
      + '</b><span class="hds-switch-banner-note">关闭时相关读写接口会返回 403 / 被拒绝</span>'
      + '<button type="button" class="btn-accent hds-switch-banner-btn" onclick="HdsSwitchBar.goPermissions()">去开启</button>';
  }
  return {
    load: load,
    refresh: refresh,
    goPermissions: goPermissions,
    clear: function () { _cache = null; _ts = 0; },
  };
})();
// 首屏默认 tab 是系统监控；等其它脚本就绪后再刷新一次总开关提示条
(function () {
  const run = function () {
    setTimeout(function () {
      try {
        const active = document.querySelector('.tab-btn.active');
        const m = active && /switchTab\('([^']+)'\)/.exec(active.getAttribute('onclick') || '');
        HdsSwitchBar.refresh(m ? m[1] : 'monitor', window.__HDS_CURRENT_SUBTAB__ || '');
      } catch (e) {}
    }, 400);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', run);
  else run();
})();

// ==============================
//  Tab 切换
// ==============================
function switchTab(name) {
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
  document.querySelector(`.tab-btn[onclick="switchTab('${name}')"]`).classList.add('active');
  document.getElementById('tab-' + name).classList.add('active');
  if (name === 'log' && logDates.length === 0) initLogViewer();
  if (name === 'monitor' && !monitorLoaded) loadMonitor();
  if (name === 'manage' && !manageLoaded) loadEntities();
  // 切到「系统配置」时刷新一生足迹角标（配置数），保证子标签有数字
  if (name === 'manage' && typeof fpLoadConfigs === 'function') fpLoadConfigs();
  // 切到「系统配置」时刷新个人健康角标（用户数），否则要点进子标签才有数字
  if (name === 'manage' && typeof loadHealthBadge === 'function') loadHealthBadge();
  if (name === 'manage' && typeof loadBillHubBadge === 'function') loadBillHubBadge();
  if (name === 'manage' && typeof loadAutomationBadge === 'function') loadAutomationBadge();
  if (name === 'backup') bkLoad();
  // 打开 API 工具时刷新「实体→网络」分组（新增/删除目标后无需重载页面）
  if (name === 'api' && typeof pushLoadIntoApi === 'function') pushLoadIntoApi();
  if (window.HdsSwitchBar) {
    try { HdsSwitchBar.refresh(name, window.__HDS_CURRENT_SUBTAB__ || ''); } catch (e) {}
  }
}

// ==============================
//  管理员密码自定义弹窗（密码显示为星号，不使用系统 prompt）
// ==============================
// ============================================================
//  通用内部弹窗（替代原生 alert / confirm / prompt）
//  复用 .hds-pw-mask / .hds-pw-dialog 风格，返回 Promise
// ============================================================
function ensureHdsDialogStyle() {
  if (document.getElementById('hdsDialogStyle')) return;
  const st = document.createElement('style');
  st.id = 'hdsDialogStyle';
  st.textContent = [
    '.hds-dlg-mask{position:fixed;inset:0;background:rgba(0,0,0,.58);z-index:100001;display:flex;align-items:center;justify-content:center;padding:16px}',
    '.hds-dlg-box{width:min(460px,94vw);max-height:86vh;overflow:auto;background:var(--card);border:1px solid var(--border);border-radius:12px;padding:18px 20px;box-shadow:0 18px 60px rgba(0,0,0,.5)}',
    '.hds-dlg-title{margin:0 0 8px;font-size:15px;font-weight:600;color:var(--text);display:flex;align-items:center;gap:8px}',
    '.hds-dlg-icon{font-size:16px;line-height:1}',
    '.hds-dlg-msg{font-size:13px;line-height:1.7;color:var(--text2);white-space:pre-wrap;word-break:break-word;margin-bottom:14px}',
    '.hds-dlg-box input{width:100%;box-sizing:border-box;background:var(--input-bg,#0d1117);color:var(--text);border:1px solid var(--border);border-radius:7px;padding:9px 11px;font-size:13px;margin-bottom:12px}',
    '.hds-dlg-box input:focus{outline:2px solid var(--accent)}',
    '.hds-dlg-actions{display:flex;justify-content:flex-end;gap:8px}',
    '.hds-dlg-actions button{min-width:64px}',
  ].join('');
  document.head.appendChild(st);
}

const HdsDialog = (() => {
  function open(opts) {
    ensureHdsDialogStyle();
    const type = opts.type || 'alert';
    return new Promise((resolve) => {
      const mask = document.createElement('div');
      mask.className = 'hds-dlg-mask';
      const icon = type === 'confirm' ? '⚠️' : (type === 'prompt' ? '✏️' : 'ℹ️');
      mask.innerHTML = '<div class="hds-dlg-box" role="dialog" aria-modal="true">'
        + '<h4 class="hds-dlg-title"><span class="hds-dlg-icon"></span><span class="hds-dlg-title-text"></span></h4>'
        + '<div class="hds-dlg-msg"></div>'
        + (type === 'prompt' ? '<input type="text">' : '')
        + '<div class="hds-dlg-actions">'
        + (type === 'alert' ? '' : '<button class="btn-accent" type="button" data-act="cancel">取消</button>')
        + '<button class="btn-green" type="button" data-act="ok"></button></div></div>';
      mask.querySelector('.hds-dlg-icon').textContent = icon;
      mask.querySelector('.hds-dlg-title-text').textContent = String(opts.title || '提示');
      mask.querySelector('.hds-dlg-msg').textContent = String(opts.message == null ? '' : opts.message);
      const ok = mask.querySelector('[data-act="ok"]');
      ok.textContent = String(opts.okText || '确定');
      const input = mask.querySelector('input');
      if (input) input.value = opts.defaultValue == null ? '' : String(opts.defaultValue);
      const done = (value) => { try { mask.remove(); } catch (e) {} resolve(value); };
      const cancelBtn = mask.querySelector('[data-act="cancel"]');
      if (cancelBtn) cancelBtn.addEventListener('click', () => done(type === 'confirm' ? false : null));
      ok.addEventListener('click', () => done(type === 'prompt' ? (input ? input.value : '') : true));
      mask.addEventListener('mousedown', (e) => {
        if (e.target === mask) done(type === 'confirm' ? false : null);
      });
      mask.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { e.preventDefault(); done(type === 'confirm' ? false : null); }
        if (e.key === 'Enter') { e.preventDefault(); ok.click(); }
      });
      document.body.appendChild(mask);
      if (input) { try { input.focus(); input.select(); } catch (e) {} }
      else { try { ok.focus(); } catch (e) {} }
    });
  }
  return {
    alert: (msg, title) => open({ type: 'alert', message: msg, title: title || '提示' }),
    confirm: (msg, title, okText) => open({ type: 'confirm', message: msg, title: title || '确认', okText }),
    prompt: (msg, defaultValue, title) => open({
      type: 'prompt', message: msg, defaultValue, title: title || '输入',
    }),
  };
})();

// ============================================================
//  通用内容弹窗（表单/编辑面板复用）
//  - 打开时把现有 DOM 节点临时移入弹窗内容区，关闭时还原原位并隐藏；
//  - 保留原节点 id 与内联事件，原表单的取值/提交/校验逻辑无需改写。
// ============================================================
const HdsModal = (() => {
  let _state = null;
  function ensureStyle() {
    if (document.getElementById('hdsModalStyle')) return;
    const st = document.createElement('style');
    st.id = 'hdsModalStyle';
    st.textContent = [
      '.hds-modal-mask{position:fixed;inset:0;z-index:2000;background:rgba(0,0,0,.58);display:flex;align-items:center;justify-content:center;padding:16px}',
      '.hds-modal-box{background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:12px;box-shadow:0 18px 60px rgba(0,0,0,.55);max-height:92vh;width:min(780px,94vw);display:flex;flex-direction:column;overflow:hidden}',
      '.hds-modal-head{display:flex;align-items:center;gap:10px;padding:13px 18px;border-bottom:1px solid var(--border);flex:0 0 auto}',
      '.hds-modal-title{margin:0;font-size:16px;font-weight:600;color:var(--text);flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.hds-modal-x{background:transparent;border:none;color:var(--text2);font-size:18px;line-height:1;cursor:pointer;padding:2px 8px;border-radius:6px}',
      '.hds-modal-x:hover{background:var(--hover);color:var(--text)}',
      '.hds-modal-body{padding:14px 18px 18px;overflow:auto;flex:1 1 auto;min-height:0}',
      '.hds-modal-body > *{display:block}',
      '.hds-modal-body > * + *{margin-top:12px}',
      '.hds-modal-body .section{border:none;background:transparent;margin:0;padding:0;box-shadow:none}',
      '.hds-modal-body .hds-modal-orig-title{display:none!important}',
    ].join('');
    document.head.appendChild(st);
  }
  function cleanup(silent) {
    if (!_state) return;
    const st = _state;
    _state = null;
    try { document.removeEventListener('keydown', st.onKey, true); } catch (e) {}
    try { if (st.obs) st.obs.disconnect(); } catch (e) {}
    try { if (st.titleEl) st.titleEl.classList.remove('hds-modal-orig-title'); } catch (e) {}
    (st.entries || []).slice().reverse().forEach(function (ent) {
      try {
        ent.node.style.display = 'none';
        if (ent.parent) {
          if (ent.next && ent.next.parentNode === ent.parent) ent.parent.insertBefore(ent.node, ent.next);
          else ent.parent.appendChild(ent.node);
        }
      } catch (e) {}
    });
    try { st.mask.remove(); } catch (e) {}
    try { document.body.style.overflow = st.prevOverflow || ''; } catch (e) {}
    if (!silent && typeof st.onClose === 'function') {
      try { st.onClose(); } catch (e) {}
    }
  }
  function open(opts) {
    ensureStyle();
    cleanup(false);
    const nodes = (opts && opts.nodes) || [];
    if (!nodes.length) return null;
    const width = Number((opts && opts.width) || 780);
    const mask = document.createElement('div');
    mask.className = 'hds-modal-mask';
    mask.innerHTML = '<div class="hds-modal-box" role="dialog" aria-modal="true">'
      + '<div class="hds-modal-head"><h4 class="hds-modal-title"></h4>'
      + '<button type="button" class="hds-modal-x" aria-label="关闭">✕</button></div>'
      + '<div class="hds-modal-body"></div></div>';
    const box = mask.querySelector('.hds-modal-box');
    box.style.width = 'min(' + width + 'px, 94vw)';
    const titleElOut = mask.querySelector('.hds-modal-title');
    const body = mask.querySelector('.hds-modal-body');
    const entries = [];
    nodes.forEach(function (node) {
      if (!node) return;
      entries.push({ node: node, parent: node.parentNode, next: node.nextSibling });
      try { node.style.display = ''; } catch (e) {}
      body.appendChild(node);
    });
    if (!entries.length) return null;
    let srcTitle = null;
    if (opts && opts.titleEl && opts.titleEl.parentNode) {
      srcTitle = opts.titleEl;
      srcTitle.classList.add('hds-modal-orig-title');
      titleElOut.textContent = String(srcTitle.textContent || '').trim();
    } else if (opts && opts.title) {
      titleElOut.textContent = String(opts.title);
    } else {
      const h = body.querySelector('h3, h4');
      if (h) {
        srcTitle = h;
        h.classList.add('hds-modal-orig-title');
        titleElOut.textContent = String(h.textContent || '').trim();
      }
    }
    if (!titleElOut.textContent) titleElOut.textContent = '';
    let obs = null;
    if (srcTitle && typeof MutationObserver !== 'undefined') {
      try {
        obs = new MutationObserver(function () {
          titleElOut.textContent = String(srcTitle.textContent || '').trim();
        });
        obs.observe(srcTitle, { childList: true, subtree: true, characterData: true });
      } catch (e) { obs = null; }
    }
    const onKey = function (e) {
      if (e.key !== 'Escape') return;
      if (document.querySelector('.hds-dlg-mask')) return;  // 让 HdsDialog 自己处理 Esc
      if (document.querySelector('.hds-ipick-mask')) return;  // 图标选择器优先处理 Esc
      e.preventDefault();
      e.stopPropagation();
      close();
    };
    mask.addEventListener('mousedown', function (e) { if (e.target === mask) close(); });
    mask.querySelector('.hds-modal-x').addEventListener('click', function () { close(); });
    document.addEventListener('keydown', onKey, true);
    _state = {
      mask: mask, entries: entries, titleEl: srcTitle, obs: obs, onKey: onKey,
      onClose: opts && opts.onClose,
      prevOverflow: document.body.style.overflow,
    };
    document.body.style.overflow = 'hidden';
    document.body.appendChild(mask);
    setTimeout(function () {
      try {
        const focusId = opts && opts.focusId;
        let el = focusId ? document.getElementById(focusId) : null;
        if (!el || !body.contains(el)) {
          el = body.querySelector('input:not([type=hidden]):not([disabled]), select:not([disabled]), textarea:not([disabled])');
        }
        if (el) el.focus();
        else box.querySelector('.hds-modal-x').focus();
      } catch (e) {}
    }, 20);
    return mask;
  }
  function close(silent) { cleanup(silent === true); }
  return {
    open: open,
    close: close,
    isOpen: function () { return !!_state; },
    hasNode: function (node) {
      if (!_state || !node) return false;
      return (_state.entries || []).some(function (ent) { return ent.node === node; });
    },
  };
})();

// 关闭指定节点所在的弹窗（仅当该节点正被 HdsModal 承载时生效）
function hdsCloseModalFor(secId) {
  const sec = document.getElementById(secId);
  if (sec && typeof HdsModal !== 'undefined' && HdsModal.hasNode(sec)) HdsModal.close();
}

function ensurePwDialogStyle() {
  if (document.getElementById('hdsPwDialogStyle')) return;
  const st = document.createElement('style');
  st.id = 'hdsPwDialogStyle';
  st.textContent = [
    '.hds-pw-mask{position:fixed;inset:0;background:rgba(0,0,0,.58);z-index:100000;display:flex;align-items:center;justify-content:center;padding:16px}',
    '.hds-pw-dialog{width:min(390px,94vw);background:var(--card);border:1px solid var(--border);border-radius:12px;padding:18px 20px;box-shadow:0 18px 60px rgba(0,0,0,.5)}',
    '.hds-pw-dialog h4{margin:0 0 6px;font-size:15px;color:var(--text)}',
    '.hds-pw-dialog .hds-pw-msg{font-size:12px;line-height:1.6;color:var(--text2);margin-bottom:12px;white-space:pre-wrap}',
    '.hds-pw-dialog input{width:100%;box-sizing:border-box;background:var(--input-bg,#0d1117);color:var(--text);border:1px solid var(--border);border-radius:7px;padding:9px 11px;font-size:14px}',
    '.hds-pw-dialog input:focus{outline:2px solid var(--accent)}',
    '.hds-pw-dialog .hds-pw-err{min-height:16px;margin-top:6px;font-size:11px;color:#e94560}',
    '.hds-pw-dialog .hds-pw-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:8px}',
  ].join('');
  document.head.appendChild(st);
}

function askPassword(title, message, okText) {
  ensurePwDialogStyle();
  return new Promise((resolve) => {
    const mask = document.createElement('div');
    mask.className = 'hds-pw-mask';
    mask.innerHTML = '<div class="hds-pw-dialog" role="dialog" aria-modal="true">'
      + '<h4></h4><div class="hds-pw-msg"></div>'
      + '<input type="password" autocomplete="current-password" placeholder="请输入管理员密码">'
      + '<div class="hds-pw-err"></div>'
      + '<div class="hds-pw-actions"><button class="btn-accent" type="button" data-act="cancel">取消</button>'
      + '<button class="btn-green" type="button" data-act="ok"></button></div></div>';
    mask.querySelector('h4').textContent = String(title || '管理员密码');
    mask.querySelector('.hds-pw-msg').textContent = String(message || '');
    const ok = mask.querySelector('[data-act="ok"]');
    ok.textContent = String(okText || '确定');
    const input = mask.querySelector('input');
    const err = mask.querySelector('.hds-pw-err');
    const done = (value) => { try { mask.remove(); } catch (e) {} resolve(value); };
    mask.querySelector('[data-act="cancel"]').addEventListener('click', () => done(null));
    ok.addEventListener('click', () => {
      const v = String(input.value || '').trim();
      if (!v) { err.textContent = '请输入密码'; input.focus(); return; }
      done(v);
    });
    mask.addEventListener('mousedown', (e) => { if (e.target === mask) done(null); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); ok.click(); }
      if (e.key === 'Escape') { e.preventDefault(); done(null); }
    });
    document.body.appendChild(mask);
    setTimeout(() => { try { input.focus(); input.select(); } catch (e) {} }, 20);
  });
}

// 2FA 开启时的敏感操作弹窗：管理员密码 + 一次性通知验证码
async function askPasswordAndCode(title, message, okText) {
  ensurePwDialogStyle();
  return new Promise((resolve) => {
    const mask = document.createElement('div');
    mask.className = 'hds-pw-mask';
    mask.innerHTML = '<div class="hds-pw-dialog" role="dialog" aria-modal="true">'
      + '<h4></h4><div class="hds-pw-msg"></div>'
      + '<input type="password" autocomplete="current-password" placeholder="请输入管理员密码">'
      + '<div style="display:flex;gap:8px;margin-top:8px">'
      + '<input type="text" data-role="code" maxlength="6" placeholder="6 位验证码" style="flex:1">'
      + '<button class="btn-accent" type="button" data-act="send" style="white-space:nowrap">📱 发送验证码</button></div>'
      + '<div class="hds-pw-err"></div>'
      + '<div class="hds-pw-actions"><button class="btn-accent" type="button" data-act="cancel">取消</button>'
      + '<button class="btn-green" type="button" data-act="ok"></button></div></div>';
    mask.querySelector('h4').textContent = String(title || '安全检查');
    mask.querySelector('.hds-pw-msg').textContent = String(message || '');
    mask.querySelector('[data-act="ok"]').textContent = String(okText || '确定');
    const input = mask.querySelector('input[type="password"]');
    const codeInput = mask.querySelector('[data-role="code"]');
    const err = mask.querySelector('.hds-pw-err');
    const done = (v) => { try { mask.remove(); } catch (e) {} resolve(v); };
    mask.querySelector('[data-act="cancel"]').addEventListener('click', () => done(null));
    mask.querySelector('[data-act="send"]').addEventListener('click', async () => {
      err.style.color = 'var(--green)';
      try {
        const r = await fetch('/api/ha_data_store/admin/security', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({action: 'send_sensitive_code', admin_password: input.value})
        });
        const j = await r.json();
        err.style.color = j.success ? 'var(--green)' : 'var(--red)';
        err.textContent = j.success ? (j.message || '验证码已发送') : (j.error || '发送失败');
      } catch (e) { err.style.color = 'var(--red)'; err.textContent = '请求失败：' + e; }
    });
    mask.querySelector('[data-act="ok"]').addEventListener('click', () => {
      const v = String(input.value || '').trim();
      const c = String(codeInput.value || '').trim();
      if (!v) { err.style.color = 'var(--red)'; err.textContent = '请输入密码'; input.focus(); return; }
      if (!/^\d{6}$/.test(c)) { err.style.color = 'var(--red)'; err.textContent = '请输入 6 位验证码'; codeInput.focus(); return; }
      done({password: v, code: c});
    });
    mask.addEventListener('mousedown', (e) => { if (e.target === mask) done(null); });
    input.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.preventDefault(); done(null); } });
    document.body.appendChild(mask);
    setTimeout(() => { try { input.focus(); } catch (e) {} }, 20);
  });
}

async function verifyAdminPassword(pw) {
  try {
    const resp = await fetch('/api/ha_data_store/admin/verify', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: pw }),
    });
    const json = await resp.json();
    return !!(json && json.success);
  } catch (e) { return false; }
}



function closeDangerMenu() {
  const m = document.getElementById('dangerMenu');
  const b = document.querySelector('.danger-toggle');
  if (m) m.classList.remove('open');
  if (b) b.setAttribute('aria-expanded', 'false');
}

function toggleDangerMenu(e) {
  if (e) { e.preventDefault(); e.stopPropagation(); }
  const m = document.getElementById('dangerMenu');
  const b = document.querySelector('.danger-toggle');
  if (!m) return;
  const open = m.classList.toggle('open');
  if (b) b.setAttribute('aria-expanded', open ? 'true' : 'false');
}

if (!window.__hdsDangerOutside) {
  window.__hdsDangerOutside = true;
  document.addEventListener('click', function (e) {
    if (e.target && e.target.closest && e.target.closest('.danger-wrap')) return;
    closeDangerMenu();
  });
}

// ==============================
//  自定义路由管理
// ==============================
const ROUTES_API = '/api/ha_data_store/routes';

async function loadCustomRoutes() {
  const wrap = document.getElementById('routeListWrap');
  const st = document.getElementById('routeListStatus');
  if (!wrap) return;
  wrap.innerHTML = '<div class="loading">加载中...</div>';
  if (st) st.textContent = '';
  try {
    const resp = await fetch(ROUTES_API);
    const json = await resp.json();
    if (!json.success) { wrap.innerHTML = '<div class="empty">' + escHtml(json.error||'加载失败') + '</div>'; return; }
    const routes = json.data || [];
    const isFull = json.full !== false;
    window.__customRoutesCache = routes;
    if (!routes.length) { wrap.innerHTML = '<div class="empty">暂无自定义路由，可用「🧩 查询构造器」可视化创建，或「➕ 新建路由」手写 SQL</div>'; return; }
    let html = '<table style="width:100%;border-collapse:collapse"><thead><tr>'
      + '<th style="padding:6px 8px;text-align:left;border-bottom:1px solid var(--border);color:var(--text2);font-size:12px">接口路径</th>'
      + '<th style="padding:6px 8px;text-align:left;border-bottom:1px solid var(--border);color:var(--text2);font-size:12px">描述</th>'
      + '<th style="padding:6px 8px;text-align:left;border-bottom:1px solid var(--border);color:var(--text2);font-size:12px">来源</th>'
      + '<th style="padding:6px 8px;text-align:left;border-bottom:1px solid var(--border);color:var(--text2);font-size:12px">状态</th>'
      + '<th style="padding:6px 8px;text-align:left;border-bottom:1px solid var(--border);color:var(--text2);font-size:12px">SQL</th>'
      + '<th style="padding:6px 8px;text-align:left;border-bottom:1px solid var(--border);color:var(--text2);font-size:12px">调用地址</th>'
      + '<th style="padding:6px 8px;text-align:left;border-bottom:1px solid var(--border);color:var(--text2);font-size:12px">操作</th>'
      + '</tr></thead><tbody>';
    for (const r of routes) {
      const path = (r.route_path || '').toString();
      const desc = (r.description || '').toString();
      const isBuilder = (r.source === 'builder');
      const sourceLabel = isBuilder ? '<span style="color:var(--accent)">🧩 构造器</span>' : '<span style="color:var(--text2)">✍️ 手写</span>';
      const on = r.enabled === 1 || r.enabled === true || r.enabled === undefined;
      const stateLabel = on
        ? '<span style="color:#3fb950;cursor:pointer" onclick="toggleCustomRoute(\'' + escJsAttr(path) + '\',0)" title="点击停用">● 启用</span>'
        : '<span style="color:#f85149;cursor:pointer" onclick="toggleCustomRoute(\'' + escJsAttr(path) + '\',1)" title="点击启用">○ 停用</span>';
      const sql = (r.sql_statement || '').toString();
      // SQL 片段属自由文本，进 innerHTML 前必须转义（span 提示语是固定标记，保持原样）
      const sqlText = sql.length > 40 ? sql.slice(0, 37) + '...' : sql;
      const sqlShow = isFull ? (isBuilder && !sql ? '<span style="color:var(--text2);font-style:italic">运行时动态生成</span>' : escHtml(sqlText))
        : '<span style="color:var(--text2)">—</span>';
      const callUrl = '/api/ha_data_store/custom/' + path;
      const editBtn = isBuilder
        ? '<button onclick="builderEditRoute(\'' + escJsAttr(path) + '\')" style="padding:3px 10px;font-size:12px;background:#7d5fff;border-color:#7d5fff;color:#fff;border-radius:5px;cursor:pointer;margin-right:4px">🧩 构造器编辑</button>'
        : '<button onclick="editRouteForm(\'' + escJsAttr(path) + '\')" style="padding:3px 10px;font-size:12px;background:#2980b9;border-color:#2980b9;color:#fff;border-radius:5px;cursor:pointer;margin-right:4px">✏️ 编辑</button>';
      html += '<tr>'
        + '<td style="padding:6px 8px;border-bottom:1px solid var(--border);font-family:monospace;font-size:12px;color:var(--green)">' + escHtml(path) + '</td>'
        + '<td style="padding:6px 8px;border-bottom:1px solid var(--border);font-size:12px">' + escHtml(desc) + '</td>'
        + '<td style="padding:6px 8px;border-bottom:1px solid var(--border);font-size:12px">' + sourceLabel + '</td>'
        + '<td style="padding:6px 8px;border-bottom:1px solid var(--border);font-size:12px">' + stateLabel + '</td>'
        + '<td style="padding:6px 8px;border-bottom:1px solid var(--border);font-family:monospace;font-size:11px;color:var(--text2)">' + sqlShow + '</td>'
        + '<td style="padding:6px 8px;border-bottom:1px solid var(--border);font-family:monospace;font-size:11px;color:var(--text2)">' + escHtml(callUrl) + '</td>'
        + '<td style="padding:6px 8px;border-bottom:1px solid var(--border);white-space:nowrap">'
        + editBtn
        + '<button onclick="deleteCustomRoute(\'' + escJsAttr(path) + '\')" style="padding:3px 10px;font-size:12px;background:#c0392b;border-color:#c0392b;color:#fff;border-radius:5px;cursor:pointer;margin-left:4px">🗑 删除</button>'
        + '</td></tr>';
    }
    html += '</tbody></table>';
    wrap.innerHTML = html;
    if (st) st.textContent = '共 ' + routes.length + ' 条';
  } catch(e) { wrap.innerHTML = '<div class="empty">请求失败</div>'; }
}

async function toggleCustomRoute(path, enable) {
  if (!path) return;
  try {
    const resp = await fetch(ROUTES_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ route_path: path, enabled: enable ? 1 : 0 }),
    });
    const json = await resp.json();
    if (json.success) {
      showToast(json.message || (enable ? '已启用' : '已停用'), true);
      loadCustomRoutes();
      if (typeof loadCustomRoutesIntoApi === 'function') loadCustomRoutesIntoApi();
    } else {
      showToast('操作失败: ' + (json.error || '未知错误'), false);
    }
  } catch(e) { showToast('请求失败', false); }
}

function _setRouteToggle(text) {
  const b = document.getElementById('routeCreateToggle');
  if (b) b.textContent = text;
}

function newRouteForm() {
  const wrap = document.getElementById('routeFormWrap');
  // 再次点击「➕ 新建路由」时收起表单（与其它模块一致）
  if (wrap && wrap.style.display !== 'none') {
    cancelRouteForm();
    return;
  }
  wrap.style.display = 'block';
  _setRouteToggle('✕ 收起添加');
  document.getElementById('routePath').value = '';
  document.getElementById('routeDesc').value = '';
  document.getElementById('routeSql').value = '';
  document.getElementById('routeFormStatus').textContent = '';
  document.getElementById('routePath').focus();
}

function editRouteForm(path) {
  // 若无缓存先加载，再回填表单
  const doEdit = () => {
    const routes = (window.__customRoutesCache || []).find(r => r.route_path === path);
    // 构造器来源的路由 → 交给可视化构造器编辑
    if (routes && routes.source === 'builder') {
      builderEditRoute(path);
      return;
    }
    document.getElementById('routeFormWrap').style.display = 'block';
    _setRouteToggle('✕ 收起添加');
    if (routes) {
      document.getElementById('routePath').value = routes.route_path;
      document.getElementById('routeDesc').value = routes.description || '';
      document.getElementById('routeSql').value = routes.sql_statement || '';
    } else {
      document.getElementById('routePath').value = path;
      document.getElementById('routeDesc').value = '';
      document.getElementById('routeSql').value = '';
    }
    document.getElementById('routeFormStatus').textContent = '';
  };
  if (window.__customRoutesCache) {
    doEdit();
  } else {
    loadCustomRoutes().then(doEdit);
  }
}

function cancelRouteForm() {
  document.getElementById('routeFormWrap').style.display = 'none';
  _setRouteToggle('➕ 新建路由');
}

async function saveCustomRoute() {
  const path = document.getElementById('routePath').value.trim();
  const sql = document.getElementById('routeSql').value.trim();
  const desc = document.getElementById('routeDesc').value.trim();
  if (!path) { showToast('请填写接口路径', false); return; }
  if (!sql) { showToast('请填写 SQL 语句', false); return; }
  try {
    const resp = await fetch(ROUTES_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ route_path: path, sql_statement: sql, description: desc }),
    });
    const json = await resp.json();
    if (json.success) {
      showToast('路由已保存', true);
      cancelRouteForm();
      loadCustomRoutes();
      if (typeof loadCustomRoutesIntoApi === 'function') loadCustomRoutesIntoApi();
    } else {
      showToast('保存失败: ' + (json.error || '未知错误'), false);
    }
  } catch(e) { showToast('请求失败', false); }
}

async function deleteCustomRoute(path) {
  if (!path) return;
  if (!await HdsDialog.confirm('确定删除自定义路由 "' + path + '" 吗？此操作不可撤销！')) return;
  try {
    const resp = await fetch(ROUTES_API + '?route_path=' + encodeURIComponent(path), {
      method: 'DELETE',
    });
    const json = await resp.json();
    if (json.success) {
      showToast('路由已删除', true);
      loadCustomRoutes();
      if (typeof loadCustomRoutesIntoApi === 'function') loadCustomRoutesIntoApi();
    } else {
      showToast('删除失败: ' + (json.error || '未知错误'), false);
    }
  } catch(e) { showToast('请求失败', false); }
}

// 把自定义路由填充到 API 地址生成器的"自定义路由"分组
async function loadCustomRoutesIntoApi() {
  const group = document.getElementById('apiCustomRoutesGroup');
  if (!group) return;
  try {
    const json = await HdsBoot.fetchJSON(ROUTES_API);
    const routes = (json && json.success) ? (json.data || []) : [];
    window.__customRoutesCache = routes;
    group.innerHTML = '';
    if (!routes.length) {
      group.innerHTML = '<option value="" disabled>暂无自定义路由</option>';
      return;
    }
    for (const r of routes) {
      const opt = document.createElement('option');
      opt.value = 'custom:' + (r.route_path || '');
      opt.textContent = '⚡ ' + (r.description || r.route_path);
      group.appendChild(opt);
    }
  } catch(e) { /* 忽略 */ }
}

// 解析自定义路由 SQL 中的 :name 占位符，生成参数输入框
function renderCustomRouteParams(path) {
  const box = document.getElementById('apiCustomParamsBox');
  if (!box) return;
  box.innerHTML = '';
  const routes = window.__customRoutesCache || [];
  const route = routes.find(r => r.route_path === path);
  if (!route) {
    box.innerHTML = '<div style="font-size:12px;color:var(--text2);grid-column:1/-1">路由未找到</div>';
    generateApiUrl();
    return;
  }
  const sql = route.sql_statement || '';
  // 优先用 param_schema（构造器发布：带默认值/说明/必填），否则从 SQL :name 提取
  let schema = null;
  try { schema = (route.param_schema && typeof route.param_schema === 'string') ? JSON.parse(route.param_schema) : null; }
  catch (e) { schema = null; }
  if (schema && Array.isArray(schema) && schema.length) {
    for (const p of schema) {
      const nm = String(p.name || '').trim();
      if (!nm) continue;
      const wrap = document.createElement('div');
      const label = document.createElement('div');
      const req = p.required ? '<span style="color:#f85149"> *</span>' : '';
      const typeLabel = p.type ? ' <span style="color:var(--text2);opacity:.7">(' + escHtml(p.type) + ')</span>' : '';
      label.style.cssText = 'font-size:11px;color:var(--text2);margin-bottom:2px';
      label.innerHTML = escHtml(nm) + req + typeLabel + (p.desc ? ' — ' + escHtml(p.desc) : '');
      const input = document.createElement('input');
      input.setAttribute('data-name', nm);
      input.placeholder = p.desc || nm;
      input.value = (p.default !== undefined && p.default !== '') ? p.default : '';
      input.style.cssText = 'width:100%;padding:6px;font-size:12px;background:#0d1117;color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box';
      input.oninput = generateApiUrl;
      wrap.appendChild(label);
      wrap.appendChild(input);
      box.appendChild(wrap);
    }
    generateApiUrl();
    return;
  }
  const m = sql.match(/[:@$]([A-Za-z_][A-Za-z0-9_]*)/g);
  if (!m) {
    box.innerHTML = '<div style="font-size:12px;color:var(--orange);grid-column:1/-1">该 SQL 未使用命名占位符（:name），无法自动生成参数框。请改用 :name 写法或直接手写 URL。</div>';
    generateApiUrl();
    return;
  }
  // 去重保序
  const names = [];
  for (const token of m) {
    const nm = token.slice(1);
    if (!names.includes(nm)) names.push(nm);
  }
  for (const nm of names) {
    const wrap = document.createElement('div');
    const label = document.createElement('div');
    label.style.cssText = 'font-size:11px;color:var(--text2);margin-bottom:2px';
    label.textContent = nm;
    const input = document.createElement('input');
    input.setAttribute('data-name', nm);
    input.placeholder = nm;
    input.style.cssText = 'width:100%;padding:6px;font-size:12px;background:#0d1117;color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box';
    input.oninput = generateApiUrl;
    wrap.appendChild(label);
    wrap.appendChild(input);
    box.appendChild(wrap);
  }
  generateApiUrl();
}

// ============================================================
//  定时精灵 API：地址生成器的参数区 / 调用示例
//  读接口为 GET /api/ha_data_store/timer[...]；写接口为 POST（创建/修改/取消）
// ============================================================
function _timerFieldSpecs(qt) {
  function T(name, label, ph, def) { return { name: name, label: label, ph: ph || '', def: def === undefined ? '' : def }; }
  function S(name, label, options, def) { return { name: name, label: label, options: options, def: (def === undefined ? options[0] : def) }; }
  if (qt === 'timer_tasks') {
    return [
      T('task_id', '任务 ID（填了只取单个）', '留空则返回任务列表'),
      T('entity_id', '实体 ID 过滤', '如 climate.ceshi'),
      T('status', '状态过滤', 'active / completed / failed / cancelled'),
      T('active', '仅活跃任务', '填 1 表示只看 active'),
    ];
  }
  if (qt === 'timer_history') {
    return [
      T('limit', '每页条数 limit', '默认 50，最大 500', '50'),
      T('offset', '偏移 offset', '分页用', '0'),
      T('entity_id', '实体 ID 过滤', '如 climate.ceshi'),
      T('status', '状态过滤', '如 completed / cancelled'),
      T('start', '起始时间 start', 'YYYY-MM-DD 或完整时间'),
      T('end', '结束时间 end', 'YYYY-MM-DD（自动补到当天 23:59:59）'),
      T('with_data', '含完整任务数据', '填 1 时附带 data 字段'),
    ];
  }
  if (qt === 'timer_entity_tasks') {
    return [
      T('entities', '实体 ID（可多个，逗号分隔）', '如 climate.ceshi,light.keting'),
      T('include_history', '含历史任务', '填 1 时把已完成/失败/取消一并返回'),
      T('active', '仅活跃任务', '填 1 表示只看 active'),
      T('is_recurring', '任务类型', '1=仅周期任务，0=仅一次性定时器'),
      T('limit', '条数上限', '默认 500，最大 2000', '500'),
    ];
  }
  if (qt === 'timer_entity_daily') {
    return [
      T('date', '日期（必填）', 'YYYY-MM-DD，如 2026-09-26'),
      T('entities', '实体 ID（可多个，逗号分隔）', '留空 = 全部实体'),
      S('basis', '日期口径 basis', ['created', 'executed'], 'created'),
      T('status', '状态过滤', 'active / completed / failed / cancelled'),
      T('limit', '条数上限', '默认 500，最大 2000', '500'),
    ];
  }
  if (qt === 'timer_month_dates') {
    return [
      T('month', '月份（必填）', 'YYYY-MM，如 2026-09'),
      T('entities', '实体 ID（可多个，逗号分隔）', '留空 = 全部实体'),
      S('basis', '统计口径 basis', ['created', 'executed'], 'created'),
    ];
  }
  if (qt === 'timer_create') {
    return [
      S('kind', '任务类型 kind', ['timer', 'climate', 'cover', 'schedule'], 'timer'),
      T('entity_id', '实体 ID（必填）', '如 light.ceshi / climate.ceshi'),
      T('duration', '时长 duration', 'HH:MM:SS（timer / cover 用）', '00:30:00'),
      T('action_type', '动作 action_type', '如 cool / turn_off / set_hvac_mode / auto'),
      T('temperature', '温度 temperature', '空调用，如 23'),
      T('hvac_mode', '运行模式 hvac_mode', 'cool / heat / dry / fan_only / off'),
      S('repeat_type', '重复 repeat_type', ['none', 'daily', 'weekly', 'monthly'], 'none'),
      T('schedule_time', '执行时刻 schedule_time', '周期任务必填，如 08:00:00'),
      T('weekdays', '星期 weekdays（weekly）', '逗号分隔，1=周一 … 7=周日，如 1,3,5'),
      T('month_days', '日期 month_days（monthly）', '逗号分隔，如 1,15'),
    ];
  }
  if (qt === 'timer_update') {
    return [
      T('task_id', '任务 ID（必填）', '待修改的活跃任务 ID'),
      T('duration', '新时长 duration', '一次性定时器：从此刻起重新计时'),
      T('action_type', '新动作 action_type', '如 cool / turn_off / set_hvac_mode'),
      T('temperature', '温度 temperature', '空调用'),
      T('hvac_mode', '运行模式 hvac_mode', 'cool / heat / dry / fan_only'),
      T('schedule_time', '执行时刻 schedule_time', '周期任务：HH:MM:SS'),
      S('repeat_type', '重复 repeat_type', ['', 'daily', 'weekly', 'monthly'], ''),
    ];
  }
  if (qt === 'timer_cancel') {
    return [
      T('task_id', '任务 ID', '取消单个任务（推荐）'),
      T('schedule_id', '周期任务 ID', '与 task_id 等价，填一个即可'),
      T('entity_id', '实体 ID', '取消该实体的全部任务'),
    ];
  }
  return [];
}

function _timerValues() {
  const out = {};
  document.querySelectorAll('#apiTimerBox [data-name]').forEach(function (el) {
    const key = el.getAttribute('data-name');
    if (!key) return;
    out[key] = (el.type === 'checkbox') ? (el.checked ? '1' : '') : el.value;
  });
  return out;
}

function _timerRequestBody(qt, v) {
  function num(x) { const n = parseFloat(x); return isNaN(n) ? x : n; }
  function numArr(x) {
    return String(x).split(',').map(function (s) { return s.trim(); }).filter(Boolean).map(function (s) {
      const n = parseInt(s, 10);
      return isNaN(n) ? s : n;
    });
  }
  if (qt === 'timer_create') {
    const body = { kind: v.kind || 'timer', entity_id: v.entity_id || '' };
    if (v.duration) body.duration = v.duration;
    if (v.action_type) body.action_type = v.action_type;
    if (v.temperature) body.temperature = num(v.temperature);
    if (v.hvac_mode) body.hvac_mode = v.hvac_mode;
    if (v.repeat_type && v.repeat_type !== 'none') body.repeat_type = v.repeat_type;
    if (v.schedule_time) body.schedule_time = v.schedule_time;
    if (v.weekdays) body.weekdays = numArr(v.weekdays);
    if (v.month_days) body.month_days = numArr(v.month_days);
    return body;
  }
  if (qt === 'timer_update') {
    const patch = {};
    ['duration', 'action_type', 'temperature', 'hvac_mode', 'schedule_time', 'repeat_type'].forEach(function (k) {
      if (v[k]) patch[k] = (k === 'temperature') ? num(v[k]) : v[k];
    });
    return { task_id: v.task_id || '', patch: patch };
  }
  const cancel = {};
  if (v.task_id) cancel.task_id = v.task_id;
  else if (v.schedule_id) cancel.schedule_id = v.schedule_id;
  else if (v.entity_id) cancel.entity_id = v.entity_id;
  return cancel;
}

function renderTimerParams(qt) {
  const box = document.getElementById('apiTimerBox');
  if (!box) return;
  const specs = _timerFieldSpecs(qt);
  box.innerHTML = '';
  if (!specs.length) {
    box.innerHTML = '<div class="hint" style="grid-column:1/-1">该接口无需参数，直接用生成的地址（可选填 API Key）。</div>';
    generateApiUrl();
    return;
  }
  specs.forEach(function (sp) {
    const wrap = document.createElement('div');
    const label = document.createElement('div');
    label.style.cssText = 'font-size:11px;color:var(--text2);margin-bottom:2px';
    label.textContent = sp.label;
    let el;
    if (sp.options) {
      el = document.createElement('select');
      sp.options.forEach(function (o) {
        const opt = document.createElement('option');
        opt.value = o;
        opt.textContent = o === '' ? '（不修改）' : o;
        el.appendChild(opt);
      });
      el.value = sp.def;
      el.onchange = generateApiUrl;
    } else {
      el = document.createElement('input');
      el.type = 'text';
      el.placeholder = sp.ph || '';
      el.value = sp.def || '';
      el.oninput = generateApiUrl;
    }
    el.setAttribute('data-name', sp.name);
    el.style.cssText = 'width:100%;padding:6px;font-size:12px;background:#0d1117;color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box';
    wrap.appendChild(label);
    wrap.appendChild(el);
    box.appendChild(wrap);
  });
  generateApiUrl();
}

function renderTimerApiHint(qt, url, values) {
  const box = document.getElementById('apiTimerHint');
  if (!box) return;
  const isWrite = (qt === 'timer_create' || qt === 'timer_update' || qt === 'timer_cancel');
  if (!isWrite) {
    box.innerHTML = '<div class="hint">该接口为 <b>GET</b>，直接用上面的地址即可'
      + '（需先开启「API 访问」并选中 API Key）。</div>';
    return;
  }
  const body = _timerRequestBody(qt, values);
  const curl = 'curl -X POST "' + url + '" \\\n'
    + '  -H "Content-Type: application/json" \\\n'
    + "  -d '" + JSON.stringify(body, null, 2) + "'";
  let extra = '';
  if (qt === 'timer_cancel') {
    const base = BASE_PATH + '/api/ha_data_store/timer';
    const k = selectedApiKey ? ('?key=' + encodeURIComponent(selectedApiKey) + '&') : '?';
    extra = '<div class="hint" style="margin-top:6px">DELETE 等价形式（query 传 id）：'
      + '<br><code>curl -X DELETE "' + escHtml(base + k + 'id=&lt;任务ID&gt;') + '"</code></div>';
  }
  box.innerHTML = '<div style="color:var(--accent);font-weight:600;margin-bottom:4px">调用方式：POST（JSON body）</div>'
    + '<div class="push-guide-code" style="white-space:pre-wrap">' + escHtml(curl) + '</div>' + extra
    + '<div class="hint" style="margin-top:6px">写接口需「API 访问」与「数据库修改」两个开关都开启。</div>';
}

// ============================================================
//  实体编组 API：地址生成器的参数区 / 调用示例
//  接口根：/api/ha_data_store/entity_groups
//  读：GET  list / version / by-entity / {id} / {id}/members / _diag
//  写：POST create / batch / order / {id}/members[/remove|/order]
//      PUT|PATCH {id}、PUT|PATCH|DELETE {id}/members?entity=
//      DELETE {id}
// ============================================================
function _egFieldSpecs(qt) {
  function T(name, label, ph, def) {
    return { name: name, label: label, ph: ph || '', def: (def === undefined ? '' : def) };
  }
  function S(name, label, options, def) {
    return { name: name, label: label, options: options, def: (def === undefined ? options[0] : def) };
  }
  function A(name, label, ph, def) {
    return { name: name, label: label, ph: ph || '', def: (def === undefined ? '' : def), multiline: true };
  }
  function gid(ph) { return T('gid', '编组 ID（必填，eg_xxx）', ph || '如 eg_ke_ting'); }
  function entity(label, ph) { return T('entity', label || '实体 ID（必填）', ph || '如 light.ke_ting'); }
  function members(label) { return T('members', label || '成员实体（逗号分隔）', 'light.ke_ting,switch.cha_zuo'); }
  function shell(extra) {
    return [
      T('name', '名称 name', '如 客厅灯'),
      S('kind', '类型 kind', ['mixed', 'lights', 'socket', 'ac', 'curtain', 'media', 'device'], 'mixed'),
      T('icon', '图标 icon', '如 mdi:lightbulb-group'),
      S('enabled', '启用 enabled', ['1', '0'], '1'),
    ].concat(extra || []);
  }

  switch (qt) {
    case 'eg:list':
      return [
        S('enabled', '启用过滤 enabled', ['all', '1', '0'], 'all'),
        T('kind', '类型 kind', '如 lights'),
        T('entity', '包含该实体 entity', '如 light.ke_ting'),
        T('keyword', '名称关键词 keyword', '按编组名模糊匹配'),
        S('include_members', '返回成员 include_members', ['1', '0'], '1'),
        T('limit', '每页条数 limit', '留空=全部'),
        T('offset', '偏移 offset', '默认 0'),
      ];
    case 'eg:version':
    case 'eg:diag':
      return [];
    case 'eg:by_entity':
      return [entity('实体 ID（必填）')];
    case 'eg:detail':
      return [gid(), S('include_members', '返回成员 include_members', ['1', '0'], '1')];
    case 'eg:members':
      return [gid(), T('entity', '只看某个成员 entity', '留空=全部成员'), T('domain', '按域过滤 domain', '如 light')];
    case 'eg:create':
      return [T('gid', '编组 ID（可留空自动生成 eg_xxxx）', '如 eg_ke_ting')].concat(shell([members()]));
    case 'eg:batch':
      return [
        A('groups', '编组数组 groups（JSON 数组 · 留空用示例）',
          '[{"name":"客厅","kind":"lights","members":[{"entity_id":"light.ke_ting"}]}]'),
        S('mode', '模式 mode', ['upsert', 'replace'], 'upsert'),
        T('deleted', '要删除的编组 id（逗号分隔，可选）', 'eg_old1,eg_old2'),
      ];
    case 'eg:order':
      return [T('order', '编组顺序 order（逗号分隔 id）', 'eg_a,eg_b,eg_c')];
    case 'eg:update':
    case 'eg:patch':
      return [gid()].concat(shell([
        members(),
        T('new_id', '改名后的新 ID（可选，会重建 switch 实体）', '如 eg_ke_ting_2'),
        T('rev', '版本 rev（可选，冲突校验）', '如 2'),
      ]));
    case 'eg:delete':
      return [gid(), T('rev', '版本 rev（可选，冲突校验）', '如 2')];
    case 'eg:members_add':
      return [gid(), members()];
    case 'eg:member_put':
    case 'eg:member_patch':
      return [gid(), entity(), T('name', '成员名称 name', '留空不改'), T('icon', '成员图标 icon', '如 mdi:lightbulb')];
    case 'eg:member_delete':
      return [gid(), entity()];
    case 'eg:members_remove':
      return [gid(), members('要移除的实体（逗号分隔）')];
    case 'eg:members_order':
      return [gid(), T('order', '成员顺序 order（逗号分隔实体）', 'light.a,light.b')];
  }
  return [];
}

function _egValues() {
  const out = {};
  document.querySelectorAll('#apiEgParamsBox [data-name]').forEach(function (el) {
    const key = el.getAttribute('data-name');
    if (!key) return;
    out[key] = (el.value || '').trim();
  });
  return out;
}

function _egMethod(qt) {
  if (qt === 'eg:create' || qt === 'eg:batch' || qt === 'eg:order' ||
      qt === 'eg:members_add' || qt === 'eg:members_remove' || qt === 'eg:members_order') return 'POST';
  if (qt === 'eg:update' || qt === 'eg:member_put') return 'PUT';
  if (qt === 'eg:patch' || qt === 'eg:member_patch') return 'PATCH';
  if (qt === 'eg:delete' || qt === 'eg:member_delete') return 'DELETE';
  return 'GET';
}

function _egPath(qt, v) {
  const gid = encodeURIComponent(v.gid || '');
  switch (qt) {
    case 'eg:list':
    case 'eg:create':
      return '';
    case 'eg:version':
      return '/version';
    case 'eg:diag':
      return '/_diag';
    case 'eg:by_entity':
      return '/by-entity/' + encodeURIComponent(v.entity || '');
    case 'eg:batch':
      return '/batch';
    case 'eg:order':
      return '/order';
    case 'eg:detail':
    case 'eg:update':
    case 'eg:patch':
    case 'eg:delete':
      return '/' + gid;
    case 'eg:members':
    case 'eg:members_add':
      return '/' + gid + '/members';
    case 'eg:members_remove':
      return '/' + gid + '/members/remove';
    case 'eg:members_order':
      return '/' + gid + '/members/order';
    case 'eg:member_put':
    case 'eg:member_patch':
    case 'eg:member_delete':
      return '/' + gid + '/members';
  }
  return '';
}

// 查询串参数（写接口也用 query 传 entity / rev）
function _egQueryParams(qt, v) {
  const q = {};
  if (qt === 'eg:list') {
    if (v.enabled && v.enabled !== 'all') q.enabled = v.enabled;
    if (v.kind) q.kind = v.kind;
    if (v.entity) q.entity = v.entity;
    if (v.keyword) q.keyword = v.keyword;
    if (v.include_members) q.include_members = v.include_members;
    if (v.limit) q.limit = v.limit;
    if (v.offset) q.offset = v.offset;
  } else if (qt === 'eg:detail') {
    if (v.include_members) q.include_members = v.include_members;
  } else if (qt === 'eg:members') {
    if (v.entity) q.entity = v.entity;
    if (v.domain) q.domain = v.domain;
  } else if (qt === 'eg:member_put' || qt === 'eg:member_patch' || qt === 'eg:member_delete') {
    if (v.entity) q.entity = v.entity;
  }
  if ((qt === 'eg:update' || qt === 'eg:patch' || qt === 'eg:delete') && v.rev) q.rev = v.rev;
  return q;
}

// 写接口的 JSON body；GET / DELETE 返回 null
function _egBody(qt, v) {
  function list(x) {
    return String(x || '').split(',').map(function (s) { return s.trim(); }).filter(Boolean);
  }
  function memberObjs(x) {
    return list(x).map(function (e) { return { entity_id: e }; });
  }
  function shellPayload() {
    const body = {};
    if (v.name) body.name = v.name;
    if (v.kind) body.kind = v.kind;
    if (v.icon) body.icon = v.icon;
    if (v.enabled !== '' && v.enabled !== undefined) body.enabled = (v.enabled !== '0');
    if (v.new_id) body.id = v.new_id;
    const ms = memberObjs(v.members);
    if (ms.length) body.members = ms;
    return body;
  }
  switch (qt) {
    case 'eg:create': {
      const body = shellPayload();
      if (v.gid) body.id = v.gid;
      return body;
    }
    case 'eg:batch': {
      let arr = null;
      try { arr = JSON.parse(v.groups || '[]'); } catch (e) { arr = null; }
      const body = {
        mode: v.mode || 'upsert',
        groups: (Array.isArray(arr) && arr.length)
          ? arr
          : [{ name: '客厅', kind: 'lights', members: [{ entity_id: 'light.ke_ting' }] }],
      };
      const del = list(v.deleted);
      if (del.length) body.deleted = del;
      return body;
    }
    case 'eg:update':
    case 'eg:patch':
      return shellPayload();
    case 'eg:order':
      return { order: list(v.order) };
    case 'eg:members_add':
      return memberObjs(v.members);
    case 'eg:member_put':
    case 'eg:member_patch': {
      const body = {};
      if (v.name) body.name = v.name;
      if (v.icon) body.icon = v.icon;
      return body;
    }
    case 'eg:members_remove':
      return { entities: list(v.members) };
    case 'eg:members_order':
      return { order: list(v.order) };
  }
  return null;
}

// ---------- 日积月累（ds:*）地址生成器辅助 ----------
function renderDsParams(qt) {
  const scope = ({
    'ds:list': 'list',
    'ds:values': 'values',
    'ds:sessions': 'sessions',
    'ds:entities': 'entities',
    'ds:save': 'save',
    'ds:delete': 'delete',
    'ds:action': 'action',
  })[qt] || 'list';
  document.querySelectorAll('#apiDsRow [data-ds]').forEach(function (el) {
    const scopes = String(el.getAttribute('data-ds') || '').split(/\s+/);
    el.style.display = scopes.indexOf(scope) >= 0 ? '' : 'none';
  });
  loadApiDsStatIds();
  generateApiUrl();
}

async function loadApiDsStatIds() {
  const sel = document.getElementById('apiDsStatId');
  if (!sel) return;
  if (sel.dataset.loaded === '1') return;
  try {
    const j = await HdsBoot.fetchJSON('/api/ha_data_store/daily_stats');
    if (!j.success) return;
    const cur = sel.value;
    const items = j.items || [];
    sel.innerHTML = '<option value="">-- 请选择 --</option>' + items.map(function (it) {
      return '<option value="' + escAttr(it.stat_id) + '">' + escHtml(it.stat_id)
        + (it.name ? ' · ' + escHtml(it.name) : '') + '</option>';
    }).join('');
    if (cur) sel.value = cur;
    sel.dataset.loaded = '1';
    generateApiUrl();
  } catch (e) { /* 下拉加载失败不影响地址生成 */ }
}

function renderDsApiHint(qt) {
  const box = document.getElementById('apiDsHint');
  if (!box) return;
  const head = '<div style="color:var(--accent);font-weight:600;margin-bottom:4px">';
  const auth = '<div class="hint" style="margin-top:6px">鉴权：<code>?key=</code> 传 API Key；'
    + '写接口还需 HA 开关「API 访问」与「数据库修改」都开启。</div>';
  let html = '';
  if (qt === 'ds:list') {
    html = head + '调用方式：GET（直接访问地址）</div>'
      + '返回 <code>{success, count, items[]}</code>；每项含配置字段、'
      + '<code>today{count,duration,usage,on,off}</code> 今日摘要、'
      + '<code>sensor_entity_id</code>、<code>open</code>（是否有未关闭会话）。';
  } else if (qt === 'ds:values') {
    html = head + '调用方式：GET</div>'
      + '按日：<code>{date,on,off,count,duration,usage,sessions[]}</code>；'
      + '<code>group=month</code> → <code>{month,count,duration,usage,days}</code>，'
      + '<code>group=year</code> → <code>{year,...}</code>（月/年由日数据实时聚合，不落表）。<br>'
      + '<code>days=N</code> 只保留最近 N 天（仅 day 生效，0 = 全部）。';
  } else if (qt === 'ds:sessions') {
    html = head + '调用方式：GET</div>'
      + '每次开关机一行：<code>{date,on_time,off_time,duration,usage,usage_known,restored}</code>；'
      + '<code>off_time</code> 为空串表示会话进行中，<code>usage_known=0</code> 表示读数缺失（不参与用量求和）。<br>'
      + '<code>date</code> 优先于 <code>start/end</code>；都不填则取最近 <code>limit</code> 条。';
  } else if (qt === 'ds:entities') {
    html = head + '调用方式：GET</div>'
      + '返回 <code>{entity_id,name,domain,state,unit}</code>；'
      + '<code>entity_id</code> 可直接当源实体，<code>unit</code> 可作为使用量单位参考。';
  } else if (qt === 'ds:save') {
    html = head + '调用方式：POST（JSON body）</div>'
      + '<pre style="white-space:pre-wrap;margin:0;font-size:11px">'
      + escHtml('{\n  "stat_id": "ke_ting_deng",\n  "entity_id": "switch.ke_ting_deng",\n'
        + '  "name": "客厅灯使用统计",\n  "state_metric": "count",\n'
        + '  "usage_mode": "power",\n  "usage_power_w": 100,\n  "usage_unit": "kWh",\n'
        + '  "usage_scale": 1,\n  "opt_monthlist": 1,\n  "opt_yearlist": 0,\n  "enabled": 1\n}')
      + '</pre>'
      + '<div class="hint" style="margin-top:6px">'
      + '<code>stat_id</code> 留空会自动由源实体生成；<code>usage_mode</code> = none / entity / power；'
      + '<code>state_metric</code> = count / usage / duration / state。'
      + '保存后实体立即出现，无需重启；源实体建好后不可修改。</div>';
  } else if (qt === 'ds:delete') {
    html = head + '调用方式：DELETE</div>'
      + '删除配置会同时移除实体 <code>sensor.hds_ds_&lt;stat_id&gt;</code>；'
      + '<code>keep_history=1</code>（默认）保留历史会话，<code>0</code> 一并删除。';
  } else if (qt === 'ds:action') {
    html = head + '调用方式：POST（JSON body）</div>'
      + '<pre style="white-space:pre-wrap;margin:0;font-size:11px">'
      + escHtml('{"action": "clear_history", "stat_id": "ke_ting_deng"}')
      + '</pre>'
      + '<div class="hint" style="margin-top:6px">'
      + '<code>action</code>：<code>clear_history</code> 清空该配置全部会话；'
      + '<code>refresh</code> 重算日缓存并立即刷新实体状态。</div>';
  }
  box.innerHTML = html + auth;
}

function renderEgParams(qt) {
  const box = document.getElementById('apiEgParamsBox');
  if (!box) return;
  const specs = _egFieldSpecs(qt);
  box.innerHTML = '';
  if (!specs.length) {
    box.innerHTML = '<div class="hint" style="grid-column:1/-1">该接口无需参数，直接用生成的地址（可选填 API Key）。</div>';
    generateApiUrl();
    return;
  }
  specs.forEach(function (sp) {
    const wrap = document.createElement('div');
    if (sp.multiline) wrap.style.gridColumn = '1/-1';
    const label = document.createElement('div');
    label.style.cssText = 'font-size:11px;color:var(--text2);margin-bottom:2px';
    label.textContent = sp.label;
    let el;
    if (sp.options) {
      el = document.createElement('select');
      sp.options.forEach(function (o) {
        const opt = document.createElement('option');
        opt.value = o;
        opt.textContent = o === '' ? '（默认）' : o;
        el.appendChild(opt);
      });
      el.value = sp.def;
      el.onchange = generateApiUrl;
    } else if (sp.multiline) {
      el = document.createElement('textarea');
      el.rows = 4;
      el.placeholder = sp.ph || '';
      el.value = sp.def || '';
      el.oninput = generateApiUrl;
    } else {
      el = document.createElement('input');
      el.type = 'text';
      el.placeholder = sp.ph || '';
      el.value = sp.def || '';
      el.oninput = generateApiUrl;
    }
    el.setAttribute('data-name', sp.name);
    if (sp.name === 'icon') el.setAttribute('data-icon-picker', '1');
    el.style.cssText = 'width:100%;padding:6px;font-size:12px;background:#0d1117;'
      + 'color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box;font-family:inherit';
    wrap.appendChild(label);
    wrap.appendChild(el);
    box.appendChild(wrap);
  });
  if (window.HdsIconPicker) window.HdsIconPicker.enhance(box);
  generateApiUrl();
}

function renderEgApiHint(qt, url, v) {
  const box = document.getElementById('apiEgHint');
  if (!box) return;
  const method = _egMethod(qt);
  const head = '<div style="color:var(--accent);font-weight:600;margin-bottom:4px">调用方式：'
    + method + (method === 'GET' ? '（直接访问地址）' : '（JSON body）') + '</div>';
  const auth = '<div class="hint" style="margin-top:6px">鉴权：<code>?key=</code> 传 API Key（与其它接口一致）；'
    + '不带 key 时按管理页惯例只校验「API 访问」总开关。</div>';
  if (method === 'GET') {
    box.innerHTML = head
      + '<div class="push-guide-code" style="white-space:pre-wrap">' + escHtml('curl "' + url + '"') + '</div>'
      + auth;
    return;
  }
  const body = _egBody(qt, v);
  const curl = 'curl -X ' + method + ' "' + url + '"'
    + (body === null ? '' : ' \\\n  -H "Content-Type: application/json" \\\n  -d \''
      + JSON.stringify(body, null, 2) + '\'');
  box.innerHTML = head
    + '<div class="push-guide-code" style="white-space:pre-wrap">' + escHtml(curl) + '</div>' + auth
    + '<div class="hint" style="margin-top:6px">写接口需「API 访问」与「数据库修改」两个开关都开启；'
    + '改 / 删编组可用 <code>rev</code> 做冲突校验（不匹配回 409）。</div>';
}

// 日志工具栏吸顶偏移：与顶部 .header-bar 实际高度同步，避免缩放/换行时遮挡或露缝
function _syncTopbarHeight() {
  const bar = document.querySelector('.header-bar');
  if (bar) document.documentElement.style.setProperty('--topbar-h', bar.offsetHeight + 'px');
}
// 初始化时加载路由列表 + 新接口列表 + 填充地址生成器下拉
document.addEventListener('DOMContentLoaded', () => {
  _syncTopbarHeight();
  window.addEventListener('resize', _syncTopbarHeight);
  if (typeof initSubTabsCollapse === 'function') initSubTabsCollapse();
  if (typeof initApiCategorySelect === 'function') {
    initApiCategorySelect();
    const _src = document.getElementById('apiQueryType');
    if (_src && window.MutationObserver) {
      new MutationObserver(function () {
        if (window.__HDS_CATALOG_SYNCING__) return;
        initApiCategorySelect();
      }).observe(_src, { childList: true, subtree: true });
    }
  }
  if (typeof loadApiCatalog === 'function') loadApiCatalog();
  if (typeof renderTableSelectMenu === 'function') {
    renderTableSelectMenu();
    const _ts = document.getElementById('tableSelect');
    if (_ts && window.MutationObserver) {
      new MutationObserver(() => renderTableSelectMenu()).observe(_ts, { childList: true });
    }
  }
  // 首屏聚合请求（1 次替代 ~10 个 badge/元数据请求 + 重复请求）；失败时各 loadXXX 自动回退单请求
  // 静态表格也做一次增强（动态表格由 MutationObserver 兜底）
  if (typeof enhanceTableWrapTables === 'function') enhanceTableWrapTables(document);
  HdsBoot.load('/api/ha_data_store/db_viewer/bootstrap', 'bootstrap').then(() => {
    setTimeout(() => {
      if (typeof loadCustomRoutes === 'function') loadCustomRoutes();
      if (typeof loadCustomRoutesIntoApi === 'function') loadCustomRoutesIntoApi();
      // 新接口（ext）：填充地址生成器的 ext 分组
      if (typeof extLoadIntoApi === 'function') extLoadIntoApi();
      // 实体→网络：填充地址生成器的 push 分组
      // 注意：gen 是默认激活的子选项卡，不会触发 switchApiSubTab，
      // 因此这里必须主动调用一次，否则该分组永远是空的。
      if (typeof pushLoadIntoApi === 'function') pushLoadIntoApi();
    }, 500);
    // 媒体播放列表角标：不打开子面板也要有数量
    if (typeof loadMediaBadge === 'function') loadMediaBadge();
    // 「🕘 近期使用设备」角标：显示排除项数量（负值），无需点开子面板
    if (typeof loadRecentBadge === 'function') loadRecentBadge();
    if (typeof loadOtdBadge === 'function') loadOtdBadge();
    if (typeof loadAttrBadges === 'function') loadAttrBadges();
    // 「📊 指标管理」角标：显示指标总数，无需点开子面板
    if (typeof loadMetricsBadge === 'function') loadMetricsBadge();
    // 「📆 日积月累」角标：显示统计配置数
    if (typeof loadDailyStatsBadge === 'function') loadDailyStatsBadge();
    // 「❤️ 个人健康」角标：显示用户数，无需点开子面板
    if (typeof loadHealthBadge === 'function') loadHealthBadge();
    if (typeof loadBillHubBadge === 'function') loadBillHubBadge();
  });
  // 设备「一生足迹 → 访问」打开的就是本页 + #footprint-map，自动弹出轨迹地图
  // 设备「一生足迹 → 访问」：嵌在 HA 的 iframe 悬浮窗里，带 ?fp_map_only=1
  const fpMapOnly = new URLSearchParams(location.search).has('fp_map_only');
  if (fpMapOnly) document.body.classList.add('fp-map-only');
  if ((location.hash === '#footprint-map' || fpMapOnly) && typeof fpMapOpen === 'function') fpMapOpen();
  // 初始上下文：属性提取表单里不显示“通讯数据采集”模式
  if (typeof _moveAttrCreateForm === 'function') _moveAttrCreateForm('attr');
});
