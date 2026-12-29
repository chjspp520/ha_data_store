/* 个人账单采集配置（界面与个人健康 personal health 完全一致：
   用户表格 → 行内展开「编辑 / 数据源」→ 上报地址带 key → 复制 / 重置。
   差异：账单没有「指标」，数据源直接做「源字段 → personal_bills 表字段」的逐字段映射。 */
(function () {
  const API = "/api/ha_data_store/billhub";
  const state = {
    users: [],
    sources: [],
    columns: [],
    defaultMap: {},
    newUserOpen: false,
    editKey: "",
    userEditorOpen: false,
    openSourcePerson: "",
    sourceEditId: 0,
  };

  function base() {
    return (typeof BASE_PATH !== "undefined" && BASE_PATH) ? BASE_PATH : window.location.origin;
  }
  function key() {
    if (typeof selectedApiKey !== "undefined" && selectedApiKey) return selectedApiKey;
    // 页面注入的 Key（__HDS_FIRST_KEY__ / URL 的 ?key=）兜底：上报地址必须带 Key
    return (typeof getPageKey === "function") ? getPageKey() : "";
  }
  function esc(s) {
    if (typeof escHtml === "function") return escHtml(String(s == null ? "" : s));
    return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }
  // 内联 onclick="fn('...')" 专用：转义 JS 单引号串 + HTML 属性
  function escJs(s) {
    if (typeof escJsAttr === "function") return escJsAttr(s);
    return String(s == null ? "" : s)
      .replace(/\\/g, "\\\\").replace(/'/g, "\\'")
      .replace(/&/g, "&amp;").replace(/"/g, "&quot;")
      .replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }
  async function toast(msg, ok) {
    if (typeof showToast === "function") showToast(msg, ok !== false);
    else if (typeof HdsDialog !== "undefined") HdsDialog.alert(msg);
    else console.warn(msg);
  }
  function copy(text) {
    const t = String(text || "");
    if (!t) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(t).then(() => toast("已复制"), () => fallbackCopy(t));
    } else fallbackCopy(t);
  }
  function fallbackCopy(text) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); toast("已复制"); } catch (e) { toast("复制失败", false); }
    document.body.removeChild(ta);
  }
  async function api(url, opts) {
    // 首屏聚合缓存命中则直接返回（仅 GET / 无 opts）；未命中自动回退原请求
    if (!opts && window.HdsBoot && typeof window.HdsBoot.fetchJSON === 'function') {
      return window.HdsBoot.fetchJSON(url);
    }
    const r = await fetch(url, Object.assign({ credentials: "same-origin" }, opts || {}));
    return r.json();
  }
  function invalidateUserCache() {
    // 写操作后失效 GET 缓存与首屏聚合的用户/数据源/字段快照
    if (window.HdsRequest && typeof window.HdsRequest.clear === "function") window.HdsRequest.clear();
    if (window.HdsBoot && window.HdsBoot.data) {
      delete window.HdsBoot.data.billhub_users;
      delete window.HdsBoot.data.billhub_sources;
      delete window.HdsBoot.data.billhub_columns;
    }
  }
  function postJSON(url, body) {
    return api(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    }).finally(invalidateUserCache);
  }

  // 上报地址：必须带 key（key 才是写凭证，token 只管归属）
  function postUrl(token) {
    const baseUrl = `${base()}${API}/ingest/${token}`;
    const k = key();
    return k ? `${baseUrl}?key=${encodeURIComponent(k)}` : baseUrl;
  }
  // 展示/复制用的地址模板：不嵌入当前页面 Key，避免直接复制后绕过 Key 权限配置
  function postUrlTemplate(token) {
    return `${base()}${API}/ingest/${encodeURIComponent(token || '')}?key=<你的key>`;
  }

  async function loadUsers() {
    // noCache=1 绕过 HdsBoot 首屏聚合缓存与 HdsRequest 5 秒 GET 缓存
    try {
      const j = await api(`${API}/users?noCache=1`);
      state.users = (j && j.items) || [];
      const s = await api(`${API}/sources?noCache=1`);
      state.sources = (s && s.items) || [];
      const c = await api(`${API}/columns?noCache=1`);
      state.columns = (c && c.columns) || [];
      state.defaultMap = (c && c.default_map) || {};
    } catch (e) { state.users = []; state.sources = []; }
    renderUsers();
    renderPostExample();
    if (typeof setSubTabBadge === "function") {
      try { setSubTabBadge("billhub", state.users.length); } catch (e) { /* ignore */ }
    }
  }

  function sourceSummary(u) {
    const n = state.sources.filter((s) => s.person_key === u.person_key).length;
    const open = state.openSourcePerson === u.person_key;
    return `<button class="btn-accent" style="font-size:11px;padding:2px 8px" `
      + `title="展开后显示：实体采集 + POST 上报" `
      + `onclick="event.stopPropagation();BillHubUI.showSources('${escJs(u.person_key)}')">`
      + `实体 ${n} · POST ${u.token ? 1 : 0} ${open ? '▼' : '▲'}</button>`;
  }

  // ---------------- 用户表格 ----------------
  function renderUsers() {
    const box = document.getElementById("bhUserList");
    if (!box) return;
    let h = '<div class="table-wrap"><table class="auto-fit"><thead><tr>'
      + '<th class="sortable auto-sort" title="点击排序">姓名<span class="sort-arrow" data-idle="⇅">⇅</span></th>'
      + '<th class="sortable auto-sort" title="点击排序">标识<span class="sort-arrow" data-idle="⇅">⇅</span></th>'
      + '<th class="sortable auto-sort" title="点击排序">数据源<span class="sort-arrow" data-idle="⇅">⇅</span></th>'
      + '<th class="sortable auto-sort" title="点击排序">状态<span class="sort-arrow" data-idle="⇅">⇅</span></th>'
      + '<th class="sortable auto-sort" title="点击排序">最后上报<span class="sort-arrow" data-idle="⇅">⇅</span></th>'
      + '<th class="sortable auto-sort" title="点击排序">最后一条数据<span class="sort-arrow" data-idle="⇅">⇅</span></th>'
      + '<th class="sortable auto-sort" title="点击排序">记录数<span class="sort-arrow" data-idle="⇅">⇅</span></th>'
      + '<th style="width:300px" class="sortable auto-sort" title="点击排序">操作<span class="sort-arrow" data-idle="⇅">⇅</span></th>'
      + '</tr></thead><tbody>';
    state.users.forEach(u => {
      const open = state.openSourcePerson === u.person_key;
      h += `<tr data-person="${esc(u.person_key)}" class="ph-user-row${open ? ' is-open' : ''}">`
        + `<td><b>${esc(u.name || u.person_key)}</b></td>`
        + `<td><code>${esc(u.person_key)}</code></td>`
        + `<td class="ph-src-cell" id="bhSrcCount-${esc(u.person_key)}">${sourceSummary(u)}</td>`
        + `<td>${u.enabled ? '<span class="badge badge-online">启用</span>' : '<span class="badge badge-offline">停用</span>'}</td>`
        + `<td style="font-size:12px">${esc(u.last_post_at || "-")}</td>`
        + `<td style="font-size:12px">${esc(u.last_bill_time || "-")}</td>`
        + `<td>${esc(u.bill_count != null ? u.bill_count : "-")}</td>`
        + `<td><div class="ph-actions">`
        + `<button class="btn-accent" style="font-size:12px;padding:3px 8px" onclick="BillHubUI.editUser('${escJs(u.person_key)}')">编辑</button>`
        + `<button class="btn-accent" style="font-size:12px;padding:3px 8px" title="复制该用户的上报 token（不含地址前缀）" onclick="BillHubUI.copyToken('${escJs(u.token || '')}')">复制用户token</button>`
        + `<button class="btn-del" style="font-size:12px;padding:3px 8px;color:#e74c3c;border-color:#e74c3c;background:rgba(231,76,60,.10)" onclick="BillHubUI.deleteUser('${escJs(u.person_key)}')">删除</button>`
        + `</div></td></tr>`;
    });
    if (!state.users.length) {
      h += '<tr><td colspan="8" class="empty" style="padding:14px">还没有用户，点右上角「＋ 新增用户」创建第一个。</td></tr>';
    }
    h += '</tbody></table></div>';
    box.innerHTML = h;
    try {
      if (typeof enhanceTableWrapTables === "function") enhanceTableWrapTables(box);
    } catch (e) { /* ignore */ }
    if (state.newUserOpen) attachNewUserRow();
    else if (state.userEditorOpen) attachUserEditor(state.editKey);
    else if (state.openSourcePerson) attachSourceRow(state.openSourcePerson);
  }

  // ---------------- 行内展开：新增用户 / 编辑用户 / 数据源 ----------------
  function detailRow(kind, person) {
    const tr = document.createElement("tr");
    tr.dataset.bhDetail = kind;
    if (person) tr.dataset.person = person;
    tr.className = "ph-detail-row";
    const td = document.createElement("td");
    td.colSpan = 8;
    tr.appendChild(td);
    return { tr, td };
  }
  function userRowOf(person) {
    return document.querySelector(`#bhUserList tr[data-person="${person}"]`);
  }
  function removeDetailRows() {
    document.querySelectorAll("#bhUserList tr[data-bh-detail]").forEach((el) => el.remove());
    document.querySelectorAll("#bhUserList tr.ph-user-row.is-open").forEach((el) => el.classList.remove("is-open"));
  }

  function attachNewUserRow() {
    removeDetailRows();
    const old = document.querySelector("#bhUserList tr[data-bh-new]");
    if (old) old.remove();
    const tbody = document.querySelector("#bhUserList tbody");
    if (!tbody) return;
    const tr = document.createElement("tr");
    tr.dataset.bhNew = "1";
    tr.className = "ph-new-row";
    tr.innerHTML = `
      <td><input id="bhNewName" placeholder="姓名" style="width:100%;min-width:70px"></td>
      <td><input id="bhNewKey" placeholder="标识（可空）" style="width:100%;min-width:80px"></td>
      <td>—</td>
      <td style="font-size:11px;line-height:1.9">
        <label style="display:flex;gap:4px;align-items:center"><input type="checkbox" id="bhNewEnabled" checked> 启用</label>
      </td>
      <td>—</td>
      <td>—</td>
      <td style="white-space:nowrap">
        <button class="btn-green" style="font-size:12px;padding:3px 8px" onclick="BillHubUI.saveNewUser()">保存</button>
        <button class="btn-accent" style="font-size:12px;padding:3px 8px" onclick="BillHubUI.resetForm()">取消</button>
      </td>`;
    tbody.prepend(tr);
    const el = document.getElementById("bhNewName");
    if (el) { try { el.focus(); } catch (e) { /* ignore */ } }
  }

  function userFormHTML(user) {
    return `<div class="ph-inline-form">
      <div class="form-row" style="display:flex;gap:8px;flex-wrap:wrap;align-items:flex-end">
        <div><label>姓名</label><input id="bhEdName" value="${esc(user ? user.name : '')}" style="width:140px"></div>
        <div><label>标识 person_key</label><input id="bhEdKey" value="${esc(user ? user.person_key : '')}" style="width:140px" ${user ? 'readonly' : ''}></div>
        <div><label>上报 token（留空=自动生成）</label><input id="bhEdToken" value="${esc(user ? user.token : '')}" style="width:220px"></div>
        <div><label>状态</label><select id="bhEdEnabled" style="width:90px">
          <option value="1" ${!user || user.enabled ? 'selected' : ''}>启用</option>
          <option value="0" ${user && !user.enabled ? 'selected' : ''}>停用</option></select></div>
        <div><label>备注</label><input id="bhEdRemark" value="${esc(user ? user.remark : '')}" style="width:140px"></div>
        <button class="btn-green" onclick="BillHubUI.saveUser('${escJs(user ? user.person_key : '')}')">保存</button>
        <button class="btn-accent" onclick="BillHubUI.resetForm()">取消</button>
      </div>
    </div>`;
  }

  function attachUserEditor(person) {
    removeDetailRows();
    const tbody = document.querySelector("#bhUserList tbody");
    if (!tbody) return;
    const user = person ? state.users.find((u) => u.person_key === person) : null;
    const { tr, td } = detailRow("user", user ? user.person_key : "");
    td.innerHTML = userFormHTML(user);
    if (user) {
      const row = userRowOf(user.person_key);
      if (row) { row.classList.add("is-open"); row.after(tr); } else tbody.prepend(tr);
    } else {
      tbody.prepend(tr);
    }
    try { tr.scrollIntoView({ block: "nearest", behavior: "smooth" }); } catch (e) { /* ignore */ }
  }

  function reportUrlHTML(u) {
    if (!u || !u.token) return "";
    const url = postUrlTemplate(u.token);
    const sample = '[{"bill_time":"2026-12-22 10:00:00","amount":28.5,"direction":"支出","bill_no":"4200001234"}]';
    return `<div class="ph-report-url">
      <span class="ph-report-label">上报地址</span>
      <code>${esc(url)}</code>
      <button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="BillHubUI.copyUrl('${escJs(u.token)}')">📋 复制地址</button>
      <button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="BillHubUI.rotateToken('${escJs(u.person_key)}')">🔄 重置 token</button>
    </div>
    <div class="ph-report-url" style="border-bottom:none;margin:-4px 0 4px;padding-bottom:4px">
      <span class="ph-report-label">请求体示例</span>
      <code>${esc(sample)}</code>
      <button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="BillHubUI.copyText('${escJs(sample)}')">📋 复制示例</button>
    </div>
    <div class="hint" style="margin:0 0 8px;line-height:1.7">把 <code>&lt;你的key&gt;</code> 替换为自己配置好权限的 API Key 即可上报；支持数组批量提交，<code>bill_time</code>（无时区，日期与时间用空格，如 <code>2026-12-22 10:00:00</code>）、<code>amount</code>、<code>direction</code> 必填。</div>`;
  }

  function mapRowsHTML(sid, map, srcFields) {
    const keys = new Set(Object.keys(map || {}));
    (srcFields || []).forEach((p) => keys.add(p));
    if (!keys.size) {
      return '<tr><td colspan="3" style="color:var(--text2);padding:8px">点「加载实体字段」读取该实体的属性字段</td></tr>';
    }
    let html = '';
    keys.forEach((k) => {
      const cur = (map || {})[k] || "";
      const guess = cur || state.defaultMap[k] || "";
      const opts = ['<option value="">（不提取）</option>']
        .concat(state.columns.map((c) => `<option value="${esc(c)}"${c === guess ? ' selected' : ''}>${esc(c)}</option>`))
        .join('');
      html += `<tr>
        <td><input type="checkbox" data-map="${esc(k)}"${guess ? ' checked' : ''}></td>
        <td><code>${esc(k)}</code></td>
        <td><select data-map-target="${esc(k)}" style="width:100%;background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:4px;padding:3px 6px;font-size:11px">${opts}</select></td>
      </tr>`;
    });
    return html;
  }

  function sourceFormHTML(sid) {
    const s = state.sources.find((x) => x.id === sid) || {};
    const map = s.field_mapping || {};
    const src = s.__tree || [];
    const isInterval = s.collect_mode === 'interval';
    return `<div class="form-row" style="display:flex;gap:8px;flex-wrap:wrap;align-items:flex-end;margin-top:6px;margin-bottom:8px">
        <div><label>名称</label><input id="bhSrcName_${sid}" value="${esc(s.name || '')}" style="width:120px" placeholder="微信账单"></div>
        <div><label>实体</label><input id="bhSrcEntity_${sid}" list="bhEntityOptions" value="${esc(s.entity_id || '')}" style="width:200px" placeholder="sensor.xxx"></div>
        <div><label>数组路径</label><input id="bhSrcPath_${sid}" value="${esc(s.attr_path || '')}" style="width:130px" placeholder="留空=自动"></div>
        <div><label>采集方式</label><select id="bhSrcMode_${sid}" onchange="BillHubUI.onSourceModeChange(${sid})" style="width:120px">
          <option value="change"${(s.collect_mode || 'change') === 'change' ? ' selected' : ''}>实体变化</option>
          <option value="interval"${isInterval ? ' selected' : ''}>间隔采集</option>
        </select></div>
        <div id="bhSrcIntervalWrap_${sid}" style="${isInterval ? '' : 'display:none'}"><label>间隔秒</label>
          <input id="bhSrcInterval_${sid}" type="number" min="30" value="${s.interval_sec || 300}" style="width:80px"></div>
        <div><label>唯一字段（去重用）</label>
          <input id="bhSrcUnique_${sid}" value="${esc(s.unique_fields || 'person_key,bill_no')}" style="width:180px" placeholder="person_key,bill_no"></div>
        <div><label>去重窗口（最近 N 条）</label>
          <input id="bhSrcDedup_${sid}" type="number" min="50" max="20000" value="${s.dedup_window || 1000}" style="width:110px"></div>
        <div><label>状态</label><select id="bhSrcEnabled_${sid}" style="width:80px">
          <option value="1"${s.enabled !== 0 ? 'selected' : ''}>启用</option>
          <option value="0"${s.enabled === 0 ? 'selected' : ''}>停用</option></select></div>
        <button class="btn-green" onclick="BillHubUI.saveSource(${sid})">保存数据源</button>
        <button class="btn-accent" onclick="BillHubUI.cancelSourceEdit()">取消编辑</button>
      </div>
      <div style="border-top:1px solid var(--line,#444);margin-top:8px;padding-top:8px">
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap">
          <b style="font-size:13px">字段映射（源字段 → 表字段）</b>
          <span class="hint" style="margin:0">勾选要提取的源字段，右侧选对应的 personal_bills 列；不勾选的不写入。</span>
          <button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="BillHubUI.loadTree(${sid})">加载实体字段</button>
        </div>
        <div class="table-wrap"><table class="auto-fit">
          <thead><tr><th style="width:40px"><input type="checkbox" title="全选/取消" onchange="BillHubUI.toggleAllMap(${sid}, this)"><br><small>提取</small></th><th>源字段</th><th style="width:220px">表字段</th></tr></thead>
          <tbody id="bhMapBody_${sid}">${mapRowsHTML(sid, map, src)}</tbody>
        </table></div>
      </div>`;
  }


  function sourceListHTML(personKey) {
    const list = state.sources.filter((s) => s.person_key === personKey);
    if (!list.length) {
      return '<tr><td colspan="8" class="empty" style="padding:10px">该用户还没有数据源，用上面的表单新增一条。</td></tr>';
    }
    let h = '';
    list.forEach((s) => {
      const n = Object.keys(s.field_mapping || {}).length;
      const isInterval = s.collect_mode === 'interval';
      h += `<tr>
        <td>${esc(s.name || "-")}</td>
        <td><code>${esc(s.entity_id || "-")}</code></td>
        <td><code>${esc(s.attr_path || "自动")}</code></td>
        <td>${isInterval ? `间隔 ${s.interval_sec || 300}s` : "实体变化"}</td>
        <td><code style="font-size:11px">${esc(s.unique_fields || "person_key,bill_no")}</code></td>
        <td>${n} 个字段</td>
        <td style="font-size:12px">${esc(s.last_at || "-")} ${s.last_count ? `(${s.last_count} 条)` : ""}</td>
        <td><span class="ph-actions">
          <button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="BillHubUI.editSource(${s.id})">编辑</button>
          <button class="btn-del" style="font-size:11px;padding:2px 7px;color:#e74c3c;border-color:#e74c3c;background:rgba(231,76,60,.10)" onclick="BillHubUI.deleteSource(${s.id})">删除</button>
        </span></td></tr>`;
    });
    return h;
  }

  function attachSourceRow(person) {
    removeDetailRows();
    state.sourceEditId = 0;
    const tbody = document.querySelector("#bhUserList tbody");
    if (!tbody) return;
    const row = userRowOf(person);
    if (!row) return;
    const { tr, td } = detailRow("sources", person);
    const user = state.users.find((u) => u.person_key === person);
    td.innerHTML = `<div class="ph-inline-form">
      <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
        <b style="font-size:13px">数据源：${esc(person)}</b>
        <span class="hint" style="margin:0">一条数据源 = 一个 HA 实体 + 账单数组路径 + 逐字段映射；实体采集与 POST 上报都按此配置写入该用户的账单。</span>
      </div>
      ${reportUrlHTML(user)}
      <div id="bhSrcFormHost" style="margin-top:6px">
        ${sourceFormHTML(0)}
      </div>
      <div class="table-wrap" style="margin-top:8px"><table class="auto-fit">
        <thead><tr><th>名称</th><th>实体</th><th>数组路径</th><th>采集方式</th><th>唯一字段</th><th>映射</th><th>最后采集</th><th>操作</th></tr></thead>
        <tbody id="bhSourceList">${sourceListHTML(person)}</tbody>
      </table></div>
    </div>`;
    row.classList.add("is-open");
    row.after(tr);
    try { tr.scrollIntoView({ block: "nearest", behavior: "smooth" }); } catch (e) { /* ignore */ }
  }

  // ---------------- 操作 ----------------
  async function loadTree(sid) {
    const eid = String((document.getElementById('bhSrcEntity_' + sid) || {}).value || '').trim();
    if (!eid) { toast("请先填实体 ID", false); return; }
    try {
      const k = key();
      const url = '/api/ha_data_store/entity_state?entity_id=' + encodeURIComponent(eid) + (k ? '&key=' + encodeURIComponent(k) : '');
      const j = await api(url);
      if (!j || !j.success) { toast("加载失败：" + ((j && j.error) || ""), false); return; }
      const tree = (j.data && j.data.attribute_tree) || [];
      const fields = tree.map((n) => n.path);
      const body = document.getElementById('bhMapBody_' + sid);
      const s = state.sources.find((x) => x.id === sid) || {};
      if (body) body.innerHTML = mapRowsHTML(sid, s.field_mapping || {}, fields);
      if (!fields.length) toast("该实体没有属性字段");
    } catch (e) { toast("加载失败：" + e, false); }
  }

  async function ensurePageKey() {
    if (key()) return key();
    try {
      const r = await fetch("/api/ha_data_store/apikey");
      const j = await r.json();
      const list = (j && (j.data || j.keys || j.items)) || [];
      const hit = list.find(x => x && x.key && x.enabled !== 0);
      if (hit) window.__HDS_RUNTIME_KEY__ = hit.key;
    } catch (e) { /* ignore */ }
    return key();
  }

  // 注入与个人健康同款行内展开基础样式（使用独立 id，避免与个人健康各自的扩展样式互相跳过）
  function injectSharedStyle() {
    if (document.getElementById("billhubInlineStyle")) return;
    const st = document.createElement("style");
    st.id = "billhubInlineStyle";
    st.textContent = [
      ".ph-detail-row>td{background:rgba(127,127,127,.07);border-top:1px solid var(--border);max-width:none!important;overflow:visible!important;white-space:normal!important;vertical-align:top;padding:10px 12px 10px 40px!important;position:relative}",
      ".ph-detail-row .ph-inline-form label{font-size:11px}",
      ".ph-detail-row .ph-inline-form{display:block;width:100%;min-width:0;max-width:none;box-sizing:border-box}",
      ".ph-detail-row .form-row{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:flex-end}",
      ".ph-detail-row .form-row>div,.ph-detail-row .form-row>label{display:flex;flex-direction:column;gap:3px;min-width:0;flex:0 1 auto}",
      ".ph-detail-row input:not([type=checkbox]):not([type=color]),.ph-detail-row select,.ph-detail-row textarea{min-width:0!important;max-width:100%;box-sizing:border-box;background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:6px;padding:5px 8px;font-size:12px}",
      ".ph-report-url{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:0 0 10px;padding:0 0 9px;border-bottom:1px solid var(--border);font-size:11px}",
      ".ph-report-url code{max-width:100%;overflow-wrap:anywhere;white-space:normal}",
      ".ph-report-label{color:var(--text2)}",
      ".ph-user-row.is-open>td{background:var(--accent-soft,rgba(64,158,255,.10))}",
      ".ph-detail-row .table-wrap{max-height:260px}",
      ".ph-user-row{cursor:pointer}",
      ".ph-actions{display:inline-flex;flex-wrap:wrap;gap:4px;white-space:normal}",
      ".ph-user-row>td:last-child{white-space:normal}",
      ".ph-detail-row>td::before{content:'';position:absolute;left:16px;top:10px;bottom:10px;border-left:2px solid var(--accent);opacity:.35}",
      ".ph-src-cell{white-space:nowrap;font-size:11px}",
      ".ph-src-badge{display:inline-block;padding:1px 5px;margin-right:4px;border-radius:999px;background:var(--accent-soft,rgba(64,158,255,.12));color:var(--text1);font-size:10px;line-height:1.6}",
      ".ph-src-badge.ph-src-entity{background:rgba(76,175,80,.14)}",
    ].join("");
    document.head.appendChild(st);
  }

  // ---------------- POST 上报示例 ----------------
  const POST_FIELDS = [
    ["bill_time", "交易时间", "必填", "YYYY-MM-DD HH:MM:SS"],
    ["amount", "金额", "必填", "数字，支出写正数"],
    ["direction", "收支方向", "选填", "支出 / 收入 / 不计收支"],
    ["bill_no", "交易单号", "选填", "默认唯一键之一，配合 person_key 去重"],
    ["source", "数据来源", "选填", "如 微信支付 / 支付宝"],
    ["category", "交易类型", "选填", "如 餐饮 / 购物 / 工资"],
    ["pay_method", "收/支方式", "选填", "如 零钱 / 银行卡"],
    ["counterparty", "对方", "选填", "商户名或收款方"],
    ["product", "商品说明", "选填", "商品名称"],
    ["status", "交易状态", "选填", "如 支付成功"],
    ["remark", "备注（来源）", "选填", "导入来源说明"],
    ["note", "备注（可编辑）", "选填", "可通过 POST 修改"],
  ];

  function renderPostExample() {
    const box = document.getElementById("bhPostExample");
    if (!box) return;
    const u = state.users.find((x) => x.person_key === (state.exampleKey || state.editKey)) || state.users[0];
    if (!u) { box.textContent = "创建用户后在这里显示上报地址。"; return; }
    const url = postUrlTemplate(u.token);
    const sample = [{
      bill_time: "2026-12-22 10:00:00", amount: 28.5, direction: "支出",
      bill_no: "4200001234202612221234", source: "微信支付", category: "餐饮",
      pay_method: "零钱", counterparty: "某便利店", product: "咖啡",
      status: "支付成功", remark: "手机上报",
    }];
    box.innerHTML = `<div style="font-size:12px;line-height:1.8">
      用户：<b>${esc(u.name || u.person_key)}</b>（${esc(u.person_key)}）<br>
      上报地址：<code>${esc(url)}</code>
      <button class="btn-accent" style="font-size:11px;padding:1px 6px" onclick="BillHubUI.copyUrl('${escJs(u.token)}')">复制</button><br>
      <span style="color:#e6a23c">使用前请把 <code>&lt;你的key&gt;</code> 替换为自己配置好权限的 API Key。</span><br>
      <b>说明</b>：地址里的 <code>?key=</code> 是<b>全局 API Key</b>（写凭证，必填）；
      路径末尾的 token 只用于<b>定位归属用户</b>。归属人由 token 决定，请求体里不用传 person_key。<br>
      <b>两者别搞混</b>：token 是 32 位 base64url（形如 <code>Ab3-xYz_...</code>，含 <code>-</code> <code>_</code>），
      Key 是 32 位纯十六进制（形如 <code>dabc10b373a91aefffc2398aabd256d0</code>）。<br>
      <b>curl</b>：<code style="word-break:break-all">curl -X POST '${esc(url)}' -H 'Content-Type: application/json' -d '[{"bill_time":"2026-12-22 10:00:00","amount":28.5,"direction":"支出","bill_no":"4200001234"}]'</code>
      </div>
      <pre style="white-space:pre-wrap;margin:8px 0;background:#0d1117;padding:8px;border-radius:6px;font-size:11px">${esc(JSON.stringify(sample, null, 2))}</pre>
      <div style="font-size:12px;line-height:1.8;margin-top:4px">
        <b>可上报字段</b>（字段名 → 含义）：
        <table class="auto-fit" style="margin-top:4px">
          <thead><tr><th>字段</th><th>含义</th><th>必填</th><th>说明/取值</th></tr></thead>
          <tbody>${POST_FIELDS.map(([f, cn, req, tip]) =>
            `<tr><td><code>${esc(f)}</code></td><td>${esc(cn)}</td><td>${req === '必填' ? '✅' : ''}</td><td style="font-size:11px">${esc(tip)}</td></tr>`).join('')}</tbody>
        </table>
        <div style="margin-top:6px">
          也支持直接提交<b>单个对象</b>（不是数组）；批量最多 1000 条。
          字段名可与上面不同——会按「数据源」的<b>字段映射</b>转换；
          未映射且无法自动识别的字段会被丢弃。
        </div>
      </div>
      <div style="margin-top:8px"><button class="btn-green" onclick="BillHubUI.testPost('${escJs(u.token)}')">测试上报</button></div>`;
  }

  function bhLocalTs(d) {
    const p = (n) => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate())
      + " " + p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
  }

  async function testPost(token) {
    const sample = [{
      bill_time: bhLocalTs(new Date()),
      amount: 1.23, direction: "支出", bill_no: "test_" + Date.now(),
      source: "db_viewer_test", remark: "界面测试",
    }];
    const j = await postJSON(postUrl(token), sample);
    toast(j.success ? `测试上报成功：${j.inserted || 0} 条` : (j.error || "测试失败"), !!j.success);
    if (j.success) await loadUsers();
  }

  // 🛠 数据维护：弹窗展示（日汇总表回填）
  function toggleMaint(show) {
    const sec = document.getElementById("bhMaintSection");
    const btn = document.getElementById("bhMaintToggle");
    if (!sec) return;
    const openLabel = "🛠 数据维护";
    const closeLabel = "✕ 收起维护";
    if (typeof HdsModal !== "undefined" && HdsModal) {
      const willShow = (show === undefined) ? !HdsModal.hasNode(sec) : !!show;
      if (!willShow) {
        if (HdsModal.hasNode(sec)) HdsModal.close();
        else sec.style.display = "none";
        if (btn) btn.textContent = openLabel;
        return;
      }
      sec.style.display = "";
      if (btn) btn.textContent = closeLabel;
      HdsModal.open({
        title: "🛠 数据维护",
        width: 900,
        nodes: [sec],
        onClose: function () { sec.style.display = "none"; if (btn) btn.textContent = openLabel; },
      });
      return;
    }
    const willShow = (show === undefined) ? (sec.style.display === "none") : !!show;
    sec.style.display = willShow ? "" : "none";
    if (btn) btn.textContent = willShow ? closeLabel : openLabel;
  }

  const BillHubUI = {
    renderPostExample,
    testPost,
    toggleMaint,
    mount: async function () {
      const panel = document.getElementById("sub-billhub");
      if (!panel) return;
      injectSharedStyle();
      if (!state.mounted) {
        panel.innerHTML = panelHTML();
        state.mounted = true;
      }
      // 整行点击：展开/收起该用户的数据源（与「个人健康」同款；按钮/输入框不触发）
      if (!state.rowClickBound) {
        document.addEventListener("click", (e) => {
          const box = document.getElementById("bhUserList");
          if (!box || !box.contains(e.target)) return;
          const tr = e.target.closest ? e.target.closest("tr.ph-user-row") : null;
          if (!tr) return;
          if (e.target.closest("button, input, select, textarea, a, label")) return;
          const person = tr.getAttribute("data-person");
          if (person) BillHubUI.showSources(person);
        });
        state.rowClickBound = true;
      }
    try {
      await ensurePageKey();
      await loadUsers();
      try { await BillHubUI.loadAutoSettings(); } catch (e) { /* ignore */ }
      renderPostExample();
    } catch (e) {
      toast("个人账单加载失败：" + e, false);
    }
    },
    load: async function () {
      await loadUsers();
      try { await BillHubUI.loadAutoSettings(); } catch (e) { /* ignore */ }
    },
    loadTree,
    startCreate() {
      if (state.newUserOpen) {
        const el = document.getElementById("bhNewName");
        if (el) { try { el.focus(); } catch (e) { /* ignore */ } }
        return;
      }
      state.editKey = ""; state.userEditorOpen = false; state.openSourcePerson = "";
      state.newUserOpen = true;
      renderUsers();
      const el = document.getElementById("bhNewName");
      if (el) { try { el.focus({ preventScroll: true }); } catch (e) { /* ignore */ } }
    },
    resetForm() {
      state.editKey = ""; state.userEditorOpen = false; state.newUserOpen = false;
      removeDetailRows();
      const nr = document.querySelector("#bhUserList tr[data-bh-new]");
      if (nr) nr.remove();
      renderUsers();
    },
    editUser(pk) {
      const u = state.users.find((x) => x.person_key === pk);
      if (!u) return;
      state.newUserOpen = false; state.openSourcePerson = "";
      state.editKey = pk; state.userEditorOpen = true;
      renderUsers();
    },
    showSources(pk) {
      state.newUserOpen = false; state.userEditorOpen = false; state.editKey = "";
      state.openSourcePerson = (state.openSourcePerson === pk) ? "" : pk;
      renderUsers();
    },
    async saveNewUser() {
      const v = (id) => { const e = document.getElementById(id); return e ? String(e.value || '').trim() : ''; };
      const body = {
        person_key: v('bhNewKey'), name: v('bhNewName'),
        enabled: (document.getElementById('bhNewEnabled') || {}).checked ? 1 : 0,
      };
      const j = await postJSON(`${API}/users`, body);
      if (j && j.success) { state.newUserOpen = false; await loadUsers(); }
      else toast((j && j.error) || "保存失败", false);
    },
    async saveUser(pk) {
      const v = (id) => { const e = document.getElementById(id); return e ? String(e.value || '').trim() : ''; };
      const body = {
        person_key: pk || v('bhEdKey'), name: v('bhEdName'), token: v('bhEdToken'),
        remark: v('bhEdRemark'), enabled: v('bhEdEnabled'),
      };
      const j = await postJSON(`${API}/users`, body);
      if (j && j.success) { state.editKey = ""; state.userEditorOpen = false; await loadUsers(); }
      else toast((j && j.error) || "保存失败", false);
    },
    async rotateToken(personKey) {
      if (!await HdsDialog.confirm(`重置「${personKey}」的上报地址？旧地址会立即失效。`)) return;
      const j = await postJSON(`${API}/users/token`, { person: personKey });
      toast(j.success ? "地址已重置" : (j.error || "重置失败"), !!j.success);
      if (j.success) await loadUsers();
    },
    async deleteUser(personKey) {
      if (!await HdsDialog.confirm(`删除用户「${personKey}」？账单记录会保留，只移除用户和上报地址。`)) return;
      const j = await api(`${API}/users?person_key=${encodeURIComponent(personKey)}`, { method: "DELETE" });
      toast(j.success ? "已删除" : (j.error || "删除失败"), !!j.success);
      if (j.success) { invalidateUserCache(); state.editKey = ""; state.userEditorOpen = false; state.openSourcePerson = ""; await loadUsers(); }
    },
    copyUrl(token) { copy(postUrlTemplate(token)); },
    copyToken(token) {
      if (!token) { toast("该用户没有可复制的 token", false); return; }
      copy(String(token));
    },
    copyText(text) {
      if (!text) return;
      copy(String(text));
    },
    editSource(sid) {
      state.sourceEditId = sid;
      const s = state.sources.find((x) => x.id === sid) || {};
      const host = document.getElementById("bhSrcFormHost");
      if (host) host.innerHTML = sourceFormHTML(sid);
      const body = document.getElementById('bhMapBody_' + sid);
      if (body) body.innerHTML = mapRowsHTML(sid, s.field_mapping || {}, s.__tree || []);
    },
    cancelSourceEdit() {
      state.sourceEditId = 0;
      const host = document.getElementById("bhSrcFormHost");
      if (host) host.innerHTML = sourceFormHTML(0);
    },
    onSourceModeChange(sid) {
      // 间隔秒只在「间隔采集」时显示（与个人健康一致）
      const sel = document.getElementById('bhSrcMode_' + sid);
      const wrap = document.getElementById('bhSrcIntervalWrap_' + sid);
      if (sel && wrap) wrap.style.display = (sel.value === 'interval') ? '' : 'none';
    },
    async saveSource(sid) {
      const person = state.openSourcePerson;
      const v = (id) => { const e = document.getElementById(id); return e ? String(e.value || '').trim() : ''; };
      const mapping = {};
      document.querySelectorAll(`#bhMapBody_${sid} tr`).forEach((tr) => {
        const cb = tr.querySelector('input[data-map]');
        const sel = tr.querySelector('select[data-map-target]');
        if (cb && sel && cb.checked && sel.value) mapping[cb.getAttribute('data-map')] = sel.value;
      });
      const body = {
        id: sid || 0, person_key: person, name: v('bhSrcName_' + sid),
        entity_id: v('bhSrcEntity_' + sid), attr_path: v('bhSrcPath_' + sid),
        collect_mode: v('bhSrcMode_' + sid) || 'change',
        interval_sec: parseInt(v('bhSrcInterval_' + sid) || '300', 10) || 300,
        unique_fields: v('bhSrcUnique_' + sid) || 'person_key,bill_no',
        dedup_window: parseInt(v('bhSrcDedup_' + sid) || '1000', 10) || 1000,
        enabled: v('bhSrcEnabled_' + sid), field_mapping: mapping,
      };
      const j = await postJSON(`${API}/sources`, body);
      if (j && j.success) {
        state.sourceEditId = 0;
        await loadUsers();
        state.openSourcePerson = person;
        renderUsers();
      } else toast((j && j.error) || "保存失败", false);
    },
    async deleteSource(sid) {
      if (!await HdsDialog.confirm("删除该数据源？")) return;
      const j = await api(`${API}/sources?id=${sid}`, { method: "DELETE" });
      toast(j.success ? "已删除" : (j.error || "删除失败"), !!j.success);
      if (j.success) { invalidateUserCache(); await loadUsers(); state.openSourcePerson = state.openSourcePerson; renderUsers(); }
    },
    toggleAllMap(sid, box) {
      document.querySelectorAll(`#bhMapBody_${sid} input[data-map]`).forEach((cb) => { cb.checked = box.checked; });
    },
  };

  window.BillHubUI = BillHubUI;

  // 面板容器（与个人健康同样的结构与说明文案风格）
  function panelHTML() {
    return `
      <div class="section" id="bhAutoSettingsBox">
        <div class="eg-head">
          <h3>⚙️ 自动计算设置 <span class="hint">账单日表自动刷新</span></h3>
          <div class="eg-head-actions">
            <button class="btn-accent" id="bhMaintToggle" onclick="BillHubUI.toggleMaint()">🛠 数据维护</button>
          </div>
        </div>
        <div class="hint" style="line-height:1.75;margin-bottom:8px">
          只控制自动触发：账单写入/更新后是否自动刷新 <code>footprint_bill_daily</code>。<br>
          手动「立即回填」以及一生足迹回填坐标后的刷新不受此开关限制；关闭后新数据只写源表，需点「🛠 数据维护」手动回填。
        </div>
        <div class="mod-auto-grid">
          <label class="mod-auto-item" title="账单写入/更新后自动刷新 footprint_bill_daily">
            <span class="mod-auto-head"><input type="checkbox" id="bhAutoDaily" checked> 自动刷新账单日表 footprint_bill_daily</span>
            <span class="mod-auto-desc">账单写入/更新后自动按日刷新账单日表；关闭后新数据只写源表，需点「🛠 数据维护」手动回填。</span>
          </label>
        </div>
        <div class="mod-auto-actions">
          <button class="btn-green" onclick="BillHubUI.saveAutoSettings()">💾 保存设置</button>
          <span id="bhAutoHint" class="hint"></span>
        </div>
      </div>
      <div class="section">
        <div class="eg-head">
          <h3>🧾 个人账单用户</h3>
          <div class="eg-head-actions">
            <button class="btn-green" onclick="BillHubUI.startCreate()">＋ 新增用户</button>
          </div>
        </div>
        <div class="hint">每个用户有独立上报地址（<b>必须带 API Key</b>，Key 才是写凭证、token 只负责归属）；点「＋ 新增用户」直接在表格顶部加一行；点「编辑」「数据源」或<b>行内空白区域</b>在该行下方展开，再点收起。</div>
        <div id="bhUserList" style="margin-top:8px"></div>
      </div>
      <details class="section" id="bhPostExampleBox">
        <summary>
          <span class="eg-head">
            <span style="display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;font-size:14px;color:var(--accent)">📤 POST 上报示例 <span class="hint">上报地址 / curl / JSON / 字段说明</span></span>
            <span class="eg-head-actions">
              <button class="btn-accent" style="font-size:11px;padding:2px 8px" onclick="event.stopPropagation();BillHubUI.renderPostExample()">🔄 刷新示例</button>
            </span>
          </span>
        </summary>
        <div id="bhPostExample" class="hint" style="margin-top:8px">创建用户后在这里显示每人独立的上报地址、curl 命令和完整 JSON 示例。</div>
      </details>
      <div class="section" id="bhMaintSection" style="display:none">
        <div class="eg-editor-card">
        <h4 class="eg-editor-title">🛠 数据维护 <span class="hint" style="font-weight:400">日汇总表回填</span></h4>
        <div class="hint">账单写入时已按日自动增量更新 <code>footprint_bill_daily</code> 日汇总表；若历史数据或坐标回填后有偏差，可按日期手动回填。</div>
        <div class="form-grid" style="grid-template-columns:repeat(auto-fit, minmax(190px, 1fr));margin-top:10px;align-items:end">
          <div><label>开始日期（留空=全部）</label><input type="date" id="bhStart"></div>
          <div><label>结束日期</label><input type="date" id="bhEnd"></div>
          <div><label>指定日期（逗号分隔，优先）</label><input type="text" id="bhDays" placeholder="2026-11-25,2026-11-26"></div>
          <div style="display:flex;align-items:flex-end;gap:8px">
            <button class="btn-green" onclick="BillHubUI.rebuild()">🔄 立即回填</button>
            <button class="btn-accent" onclick="BillHubUI.load()">🔄 刷新</button>
            <span id="bhRebuildResult" style="font-size:12px;color:var(--text2)"></span>
          </div>
        </div>
        <div class="bridge-form-footer" style="margin-top:12px">
          <button class="btn-accent" type="button" onclick="BillHubUI.toggleMaint(false)">关闭</button>
        </div>
        </div>
      </div>`;
  }

  // 数据维护回填
  BillHubUI.loadAutoSettings = async function () {
    const chk = document.getElementById('bhAutoDaily');
    const hint = document.getElementById('bhAutoHint');
    if (!chk) return;
    try {
      const j = await api(`${API}/settings?noCache=1`);
      if (!j || !j.success) { if (hint) hint.textContent = '读取失败：' + ((j && j.error) || ''); return; }
      chk.checked = !!j.auto_daily_refresh;
      if (hint) hint.textContent = j.auto_daily_refresh
        ? '当前：开启（账单写入后自动刷新日表）'
        : '当前：关闭（新数据仅写源表，需手动回填）';
    } catch (e) {
      if (hint) hint.textContent = '读取失败：' + e;
    }
  };

  BillHubUI.saveAutoSettings = async function () {
    const chk = document.getElementById('bhAutoDaily');
    const hint = document.getElementById('bhAutoHint');
    const enabled = !!(chk && chk.checked);
    try {
      const j = await postJSON(`${API}/settings`, { auto_daily_refresh: enabled });
      if (j && j.success) {
        if (hint) hint.textContent = j.message || (enabled ? '已开启' : '已关闭');
        toast(j.message || '已保存', true);
      } else if (hint) {
        hint.textContent = '保存失败：' + ((j && j.error) || '');
      }
    } catch (e) {
      if (hint) hint.textContent = '保存失败：' + e;
    }
  };

  BillHubUI.rebuild = async function () {
    const v = (k) => { const e = document.getElementById(k); return e ? String(e.value || '').trim() : ''; };
    const out = document.getElementById('bhRebuildResult');
    if (out) out.textContent = '回填中…';
    const j = await postJSON(`${API}/rebuild`, { start: v('bhStart'), end: v('bhEnd'), days: v('bhDays') });
    if (out) out.textContent = (j && j.success)
      ? `✅ 完成：${j.bill ? j.bill.days + '天/' + j.bill.rows + '行' : 'OK'}`
      : '❌ ' + ((j && j.error) || '回填失败');
  };

  // 与个人健康一致：主页面切到该子标签时调 BillHubUI.mount()；
  // 这里保留一次性兜底（页面已就绪时直接 mount）。
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () {
      setTimeout(function () { BillHubUI.mount(); }, 0);
    });
  } else {
    setTimeout(function () { BillHubUI.mount(); }, 0);
  }
})();
