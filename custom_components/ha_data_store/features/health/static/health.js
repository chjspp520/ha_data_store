/* 个人健康 — db_viewer 外部 UI（不往 db_viewer.html 里塞大段代码）
 *
 * 依赖主页面：
 *   - BASE_PATH / selectedApiKey（可用 typeof 判断）
 *   - apiHideAllParamRows() / generateApiUrl() / switchSubTab()
 *   - showToast() / escHtml()（没有则用本地兜底）
 */
(function () {
  "use strict";

  const API = "/api/ha_data_store/ph";
  // 49 个查询类型与内部分段标题已统一迁至 api_catalog.py 的 g38 组，
  // 由主页面 /api/ha_data_store/api_catalog 驱动 cascader，本文件不再重复维护清单。

  // 支持 from/to 时间段的类型（后端走 _range）
  const RANGE_TYPES = [
    "ph_daily", "ph_trend", "ph_series", "ph_summary", "ph_weekday", "ph_rank", "ph_sources",
    "ph_geo_summary", "ph_geo_points", "ph_city_timeline", "ph_sleep",
    "ph_workouts", "ph_records", "ph_query", "ph_ref_check",
    "ph_ref_summary", "ph_ref_persons", "ph_ref_metrics", "ph_ref_timeline",
    "ph_ref_series", "ph_ref_abnormal", "ph_ref_coverage", "ph_ref_rank",
    "ph_ref_source", "ph_ref_hour", "ph_ref_streaks", "ph_workout_stats",
    "ph_geo_agg", "ph_city_stats", "ph_city_series", "ph_city_rank", "ph_city_matrix",
    "ph_city_hours", "ph_trips",
  ];
  // 支持 metric / metrics 的类型
  const METRIC_TYPES = [
    "ph_daily", "ph_trend", "ph_series", "ph_summary", "ph_weekday", "ph_records",
    "ph_compare", "ph_rank", "ph_periods", "ph_geo_summary", "ph_query", "ph_metric_refs", "ph_metric_ref",
    "ph_ref_summary", "ph_ref_metrics", "ph_ref_timeline", "ph_ref_series",
    "ph_ref_abnormal", "ph_ref_coverage", "ph_ref_rank",
    "ph_ref_source", "ph_ref_hour", "ph_ref_streaks",
    "ph_geo_agg", "ph_city_stats", "ph_city_series", "ph_city_rank", "ph_city_matrix",
    "ph_city_hours", "ph_trips",
  ];

  const state = {
    mounted: false,
    users: [],
    metrics: [],
    editKey: "",
    exampleKey: "",   // 「查看示例」选中的用户（与编辑态解耦，避免误改）
    params: {},
    metricEditKey: "",
    metricPolicy: "",
    sourcePerson: "",
    sourceRows: [],
    sourceEditId: 0,
    sourceCounts: {},
    replaceRules: [],
    replacePerson: "",
    userEditorOpen: false,
    newUserOpen: false,
    openSourcePerson: "",
    sourceEditId: 0,
    rbTimer: null,
  };

  function base() {
    return (typeof BASE_PATH !== "undefined" && BASE_PATH) ? BASE_PATH : window.location.origin;
  }
  function key() {
    if (typeof selectedApiKey !== "undefined" && selectedApiKey) return selectedApiKey;
    // 页面注入的 Key（__HDS_FIRST_KEY__ / URL 的 ?key=）兜底：上报地址必须带 Key
    return (typeof getPageKey === "function") ? getPageKey() : "";
  }
  // 兜底：页面没拿到注入的 Key 时，用管理会话从 /apikey 取一枚（bootstrap 接口允许 cookie）。
  // 典型场景：db_viewer 的 Key 注入因 CRLF 失败（v6.6.7 修复前），页面请求不带 key。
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
  function postUrl(token) {
    // 备用路径 /ingest/：/post/ 在部分 HA 路由环境下会 500，管理页统一用可用的那条
    const baseUrl = `${base()}${API}/ingest/${token}`;
    const k = key();
    return k ? `${baseUrl}?key=${encodeURIComponent(k)}` : baseUrl;
  }
  // 展示/复制用的地址模板：不嵌入当前页面 Key，避免直接复制后绕过 Key 权限配置
  function postUrlTemplate(token) {
    return `${base()}${API}/ingest/${encodeURIComponent(token || '')}?key=<你的key>`;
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
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => toast("已复制", true)).catch(() => toast("复制失败", false));
    } else {
      const ta = document.createElement("textarea");
      ta.value = text; document.body.appendChild(ta); ta.select();
      document.execCommand("copy"); ta.remove(); toast("已复制", true);
    }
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
    // 写操作后失效 GET 缓存与首屏聚合的用户快照，避免新建/编辑/删除后仍显示旧列表
    if (window.HdsRequest && typeof window.HdsRequest.clear === "function") window.HdsRequest.clear();
    if (window.HdsBoot && window.HdsBoot.data) {
      delete window.HdsBoot.data.ph_users;
      delete window.HdsBoot.data.ph_status;
    }
  }
  function postJSON(url, body) {
    return api(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    }).finally(invalidateUserCache);
  }

  // ---------------------------------------------------------------- 面板
  function panelHTML() {
    return `
      <div class="section" id="phAutoSettings">
        <div class="eg-head">
          <h3>⚙️ 自动计算设置 <span class="hint">健康坐标自动回填</span></h3>
          <div class="eg-head-actions">
            <button class="btn-accent" id="phMetricsToggle" onclick="HealthUI.toggleMetrics()">📊 指标字典</button>
            <button class="btn-accent" id="phMaintToggle" onclick="HealthUI.toggleMaint()">🛠 数据维护</button>
          </div>
        </div>
        <div class="hint" style="line-height:1.75;margin-bottom:8px">
          只控制自动触发：健康数据上报后是否自动用「一生足迹」回填 <code>ph_samples</code> / <code>ph_workouts</code> 的坐标与省市区县（只补空缺，默认开启，<b>按用户独立设置</b>）。<br>
          手动历史坐标回填请到「👣 一生足迹 → 维护 → 位置回填」（目标类型选「健康」）。
        </div>
        <div id="phAutoGeoList" class="mod-auto-grid"></div>
      </div>
      <div class="section">
        <div class="eg-head">
          <h3>❤️ 个人健康用户</h3>
          <div class="eg-head-actions">
            <button class="btn-green" onclick="HealthUI.startCreate()">＋ 新增用户</button>
          </div>
        </div>
        <div class="hint">每个用户有独立上报地址；点「＋ 新增用户」直接在表格顶部加一行；出生日期必填，老用户为空请点「编辑」补全。点「编辑」「数据源」在该行下方展开，再点收起。</div>
        <div id="phUserList" style="margin-top:8px"></div>
      </div>
      <div class="section" id="phMetricSection" style="display:none">
        <div class="eg-editor-card">
          <h4 class="eg-editor-title">📊 指标字典 <span class="hint" style="font-weight:400">编辑 / 阈值矩阵 / 新增指标</span></h4>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px">
            <span class="hint" style="margin:0">点「编辑」可改标题、单位、聚合方式、阈值矩阵；有样本的指标删除时只会停用。</span>
            <button class="btn-green" style="margin-left:auto" onclick="HealthUI.startMetricCreate()">＋ 新增指标</button>
          </div>
          <div id="phMetricList"></div>
          <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <button class="btn-accent" onclick="HealthUI.dedupe()">清理重复样本</button>
            <button class="btn-accent" type="button" style="margin-left:auto" onclick="HealthUI.toggleMetrics(false)">关闭</button>
          </div>
        </div>
      </div>

      <!-- 指标新增/编辑表单（独立隐藏区，点击「＋ 新增指标 / 编辑」由 HdsModal 弹窗打开） -->
      <div id="phMetricForm" style="display:none">
        <div class="ph-msec">
          <div class="ph-msec-title">基础信息</div>
          <div class="ph-mgrid ph-mgrid-basic">
            <div class="ph-mfield"><label>key</label><input id="phMKey" placeholder="custom_metric"></div>
            <div class="ph-mfield"><label>标题</label><input id="phMTitle" placeholder="如：体重"></div>
            <div class="ph-mfield"><label>单位</label><input id="phMUnit" placeholder="kg / 次"></div>
            <div class="ph-mfield"><label>分类</label><select id="phMCategory">
              <option value="activity">活动</option><option value="vitals">体征</option>
              <option value="sleep">睡眠</option><option value="body">身体</option>
              <option value="lifestyle">生活</option><option value="custom">其它</option>
            </select></div>
          </div>
          <div class="ph-mgrid ph-mgrid-opts">
            <div class="ph-mfield"><label>聚合方式（agg）</label><select id="phMAgg">
              <option value="avg">avg · 平均</option><option value="sum">sum · 求和</option><option value="last">last · 最后一条</option>
              <option value="min">min · 最小值</option><option value="max">max · 最大值</option><option value="count">count · 计数</option>
              <option value="duration">duration · 时长</option><option value="bool_sum">bool_sum · 布尔累计</option>
            </select></div>
            <div class="ph-mfield"><label>小数位</label><input id="phMDecimals" type="number" min="0" max="4" value="0"></div>
            <div class="ph-mfield"><label>图标</label><input id="phMIcon" placeholder="mdi:chart-line" data-icon-picker="1"></div>
            <div class="ph-mfield"><label>颜色</label><input id="phMColor" type="color" value="#4CAF50"></div>
            <div class="ph-mchecks">
              <label><input type="checkbox" id="phMCard"> 首页</label>
              <label><input type="checkbox" id="phMDerived"> 派生</label>
            </div>
          </div>
        </div>
        <div class="ph-msec">
          <div class="ph-matrix-head">
            <b>阈值矩阵</b>
            <button class="btn-accent ph-maddref" onclick="HealthUI.addRefRow({})">＋ 阈值行</button>
          </div>
          <div class="ph-matrix-hint">年龄段按「年龄≥ / 年龄&lt;（岁）」匹配；0–121 表示全年龄。gender=* 通用，阶段仅给无生日老用户兜底。</div>
          <div id="phRefRows"></div>
        </div>
        <div class="ph-mfoot">
          <button class="btn-accent" onclick="HealthUI.closeMetricForm()">关闭</button>
          <button class="btn-accent" onclick="HealthUI.saveMetricRefs()">保存阈值</button>
          <button class="btn-green" onclick="HealthUI.saveMetric()">保存指标</button>
        </div>
      </div>
      <div class="section" id="phMaintSection" style="display:none">
        <div class="eg-editor-card">
        <h4 class="eg-editor-title">🛠 数据维护 <span class="hint" style="font-weight:400">年龄回填 / 状态重算</span></h4>
        <div class="hint">改阈值/出生日期不会自动重算。年龄维护会按出生日期 + 样本日期回填年龄并强制重写状态；「全部重算」逐行重写（结果相同也写），「重算待更新」只写指纹不一致的行。只更新年龄/状态列，不动原始数据。</div>
        <div class="form-grid" style="grid-template-columns:repeat(auto-fit, minmax(160px, 1fr));margin-top:10px;align-items:end">
          <div><label>开始</label><input id="phRbFrom" type="date"></div>
          <div><label>结束</label><input id="phRbTo" type="date"></div>
          <div style="grid-column:1 / -1;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <button class="btn-green" onclick="HealthUI.maintainAges()">年龄维护</button>
            <button class="btn-accent" onclick="HealthUI.rebuildStatus('stale')">重算待更新</button>
            <button class="btn-accent" onclick="HealthUI.rebuildStatus('empty')">只补空值</button>
            <button class="btn-accent" onclick="HealthUI.rebuildStatus('all')">全部重算</button>
          </div>
        </div>
        <div id="phRbStatus" class="hint" style="margin-top:6px"></div>
        <div class="bridge-form-footer" style="margin-top:12px">
          <button class="btn-green" type="button" onclick="HealthUI.rebuild()">重建日汇总</button>
          <button class="btn-accent" type="button" onclick="HealthUI.toggleMaint(false)">关闭</button>
        </div>
        </div>
      </div>
      <details class="section">
        <summary>
          <span class="eg-head">
            <span style="display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;font-size:14px;color:var(--accent)">📤 上报地址与示例 <span class="hint">POST 地址 / curl / JSON 示例</span></span>
          </span>
        </summary>
        <div id="phPostExample" class="hint">创建用户后在这里显示每人独立的 POST 地址、curl 和 JSON 示例。</div>
      </details>`;
  }

  async function loadUsers() {
    // noCache=1 绕过 HdsRequest 5 秒 GET 缓存，确保新建/编辑/删除后立刻拿到最新用户列表
    const j = await api(`${API}/users?with_token=1&noCache=1`);
    state.users = (j && j.users) || [];
    // 不再自动进入编辑模式：表单默认就是「新建用户」；
    // 要改已有用户请点列表里的「编辑」（旧逻辑会自动把 editKey 设成第一个用户，
    // 于是「新建用户」表单点保存实际改的是第一个用户，看起来就是「没法新增」）。
    if (state.editKey && !state.users.some(u => u.person_key === state.editKey)) {
      state.editKey = "";
    }
    await loadUserSourceCounts();
    renderUsers();
    renderPostExample();
    renderAutoGeoList();
    if (typeof setSubTabBadge === "function") {
      try { setSubTabBadge("health", state.users.length); } catch (e) { /* ignore */ }
    }
  }

  function renderAutoGeoList() {
    const box = document.getElementById("phAutoGeoList");
    if (!box) return;
    const users = state.users || [];
    if (!users.length) {
      box.innerHTML = '<span class="hint">暂无健康用户；创建用户后可为每个人单独设置是否自动回填坐标。</span>';
      return;
    }
    box.innerHTML = users.map((u) => {
      const pk = String(u.person_key || "");
      const name = u.name || pk;
      return `<label class="mod-auto-item" title="该用户健康上报后自动回填坐标与省市县">
        <span class="mod-auto-head"><input type="checkbox" ${u.auto_geo ? "checked" : ""} onchange="HealthUI.toggleAutoGeo('${escJs(pk)}', this.checked)">
          <span>${esc(name)}</span><span class="hint" style="margin:0;font-weight:400">（${esc(pk)}）</span>
        </span>
        <span class="mod-auto-desc">${u.auto_geo ? "已开启" : "已关闭"}：上报后自动回填 ph_samples / ph_workouts 的坐标与省市区县（仅补空缺）。</span>
      </label>`;
    }).join("");
  }

  async function toggleAutoGeo(person, enabled) {
    if (!person) return;
    try {
      await ensurePageKey();
      const j = await postJSON(`${API}/users`, { person_key: person, auto_geo: !!enabled });
      toast(j.message || (j.success ? "自动回填坐标设置已保存" : (j.error || "保存失败")), !!j.success);
      if (j.success) await loadUsers();
      else renderAutoGeoList();
    } catch (e) {
      toast("保存失败：" + e, false);
      renderAutoGeoList();
    }
  }

  async function loadMetrics() {
    const j = await api(`${API}/metrics`);
    state.metrics = (j && j.metrics) || [];
    renderMetrics();
  }

  async function loadUserSourceCounts() {
    try {
      const j = await api(`${API}/sources`);
      const map = {};
      ((j && j.sources) || []).forEach((s) => {
        const k = s.person_key;
        if (k) map[k] = (map[k] || 0) + 1;
      });
      state.sourceCounts = map;
    } catch (e) {
      state.sourceCounts = {};
    }
  }

  function sourceSummary(u) {
    const n = Number(state.sourceCounts[u.person_key] || 0);
    const open = state.openSourcePerson === u.person_key;
    return `<button class="btn-accent" style="font-size:11px;padding:2px 8px" `
      + `title="展开后显示：实体采集 + POST 上报" `
      + `onclick="event.stopPropagation();HealthUI.showSources('${escJs(u.person_key)}')">`
      + `实体 ${n} · POST ${u.token ? 1 : 0} ${open ? '▼' : '▲'}</button>`;
  }

  async function refreshSourceCounts() {
    await loadUserSourceCounts();
    state.users.forEach((u) => {
      const el = document.getElementById(`phSrcCount-${u.person_key}`);
      if (el) el.innerHTML = sourceSummary(u);
    });
  }

  function renderUsers() {
    const box = document.getElementById("phUserList");
    if (!box) return;
    let h = '<div class="table-wrap"><table><thead><tr>'
      + '<th>姓名</th><th>标识</th><th>出生日期</th><th>性别</th><th>阶段</th><th>数据源</th><th>状态</th><th>最后上报</th><th>样本数</th><th>坐标</th><th style="width:300px">操作</th>'
      + '</tr></thead><tbody>';
    state.users.forEach(u => {
      const genderText = u.gender === 'boy' ? '男' : u.gender === 'girl' ? '女' : '—';
      const stageText = u.lifestage === 'child' ? '儿童' : u.lifestage === 'adult' ? '成人' : u.lifestage === 'elder' ? '老人' : '—';
      const open = state.openSourcePerson === u.person_key;
      h += `<tr data-person="${esc(u.person_key)}" class="ph-user-row${open ? ' is-open' : ''}">`
        + `<td><b>${esc(u.name)}</b></td>`
        + `<td><code>${esc(u.person_key)}</code></td>`
        + `<td style="font-size:12px">${esc(u.birth_date || "—")}</td>`
        + `<td>${genderText}</td><td>${stageText}</td>`
        + `<td class="ph-src-cell" id="phSrcCount-${esc(u.person_key)}">${sourceSummary(u)}</td>`
        + `<td>${u.enabled ? '<span class="badge badge-online">启用</span>' : '<span class="badge badge-offline">停用</span>'}</td>`
        + `<td style="font-size:12px">${esc(u.last_post_at || "-")}</td>`
        + `<td id="phStat-${esc(u.person_key)}">-</td>`
        + `<td id="phGeo-${esc(u.person_key)}">-</td>`
        + `<td><div class="ph-actions">`
        + `<button class="btn-accent" style="font-size:12px;padding:3px 8px" onclick="HealthUI.editUser('${escJs(u.person_key)}')">编辑</button>`
        + `<button class="btn-accent" style="font-size:12px;padding:3px 8px" title="复制该用户的上报 token（不含地址前缀）" onclick="HealthUI.copyToken('${escJs(u.token)}')">复制用户token</button>`
        + `<button class="btn-del" style="font-size:12px;padding:3px 8px;color:#e74c3c;border-color:#e74c3c;background:rgba(231,76,60,.10)" onclick="HealthUI.deleteUser('${escJs(u.person_key)}')">删除</button>`
        + `</div></td></tr>`;
      // stats / geo 异步补
      api(`${API}?type=ph_status&person=${encodeURIComponent(u.person_key)}`).then(j => {
        const d = (j && j.data) || {};
        const e1 = document.getElementById(`phStat-${u.person_key}`);
        const e2 = document.getElementById(`phGeo-${u.person_key}`);
        if (e1) e1.textContent = d.samples != null ? d.samples : "-";
        if (e2) {
          const g = d.geo || {};
          e2.textContent = g.total ? `${g.ok || 0}/${g.total}` : "-";
        }
      }).catch(() => {});
    });
    if (!state.users.length) {
      h += '<tr><td colspan="11" class="empty" style="padding:14px">还没有用户，点右上角「＋ 新增用户」创建第一个。</td></tr>';
    }
    h += '</tbody></table></div>';
    box.innerHTML = h;
    // 必须在插入展开行之前完成表格增强：db_viewer 看到 tbody 里有 input/select 会跳过排序
    try {
      if (typeof enhanceTableWrapTables === "function") enhanceTableWrapTables(box);
    } catch (e) { /* ignore */ }
    // 表格重建后恢复当前展开/新增行
    if (state.newUserOpen) attachNewUserRow();
    else if (state.userEditorOpen) attachUserEditor(state.editKey);
    else if (state.openSourcePerson) attachSourceRow(state.openSourcePerson);
  }

  // ---------------- 行内展开：用户编辑 / 数据源 ----------------
  function reportUrlHTML(u) {
    if (!u || !u.token) return "";
    const sample = '[{"metric":"steps","ts":"2026-12-08 07:00:00","value":1}]';
    return `<div class="ph-report-url">
      <span class="ph-report-label">上报地址</span>
      <code>${esc(postUrlTemplate(u.token))}</code>
      <button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="HealthUI.copyUrl('${escJs(u.token)}')">📋 复制地址</button>
      <button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="HealthUI.rotateToken('${escJs(u.person_key)}')">🔄 重置 token</button>
    </div>
    <div class="ph-report-url" style="border-bottom:none;margin:-4px 0 4px;padding-bottom:4px">
      <span class="ph-report-label">请求体示例</span>
      <code>${esc(sample)}</code>
      <button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="HealthUI.copyText('${escJs(sample)}')">📋 复制示例</button>
    </div>
    <div class="hint" style="margin:0 0 8px;line-height:1.7">把 <code>&lt;你的key&gt;</code> 替换为自己配置好权限的 API Key 即可上报；支持数组批量提交，<code>metric</code>、<code>ts</code>（无时区，日期与时间用空格，如 <code>2026-12-08 07:00:00</code>）、<code>value</code> 必填，可选 <code>unit</code> / <code>source</code>。</div>`;
  }

  function userFormHTML(u) {
    const val = (x) => esc(x == null ? "" : x);
    const sel = (id, cur, opts) => {
      let s = `<select id="${id}" style="width:100%">`;
      opts.forEach(([v, t]) => { s += `<option value="${v}"${String(cur || "") === v ? " selected" : ""}>${t}</option>`; });
      return s + "</select>";
    };
    const isNew = !u;
    return `<div class="ph-inline-form">
      <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
        <b style="font-size:13px">${isNew ? "新建用户" : "编辑用户：" + esc(u.name || u.person_key)}</b>
        <span class="hint" style="margin:0">保存后自动收起</span>
      </div>
      ${isNew ? "" : reportUrlHTML(u)}
      <div class="form-row" style="display:flex;gap:8px;flex-wrap:wrap;align-items:flex-end">
        <div><label>姓名</label><input id="phName" value="${val(u && u.name)}" style="width:140px"></div>
        <div><label>标识</label><input id="phPersonKey" value="${val(u && u.person_key)}" ${isNew ? "" : "disabled"} style="width:140px"></div>
        <div><label>出生日期 *</label><input id="phBirthDate" type="date" value="${val(u && u.birth_date)}" style="width:150px"></div>
        <div><label>性别</label>${sel("phGender", u && u.gender, [["", "未设置"], ["boy", "男"], ["girl", "女"]])}</div>
        <div><label>年龄阶段</label>${sel("phLifestage", u && u.lifestage, [["", "未设置"], ["child", "儿童"], ["adult", "成人"], ["elder", "老人"]])}</div>
        <div><label>颜色</label><input id="phColor" type="color" value="${val((u && u.color) || "#4CAF50")}" style="width:56px;height:32px"></div>
        <label style="display:flex;gap:4px;align-items:center;font-size:12px"><input type="checkbox" id="phEnabled" ${!u || u.enabled ? "checked" : ""}> 启用</label>
        <label style="display:flex;gap:4px;align-items:center;font-size:12px"><input type="checkbox" id="phAutoGeo" ${!u || u.auto_geo ? "checked" : ""}> 自动回填坐标</label>
      </div>
      <div style="margin-top:6px"><label>备注</label><textarea id="phRemark" style="min-height:44px">${val(u && u.remark)}</textarea></div>
      <div style="margin-top:8px">
        <button class="btn-green" onclick="HealthUI.saveUser()">保存用户</button>
        <button class="btn-accent" onclick="HealthUI.resetForm()">取消</button>
      </div>
    </div>`;
  }

  function attachNewUserRow() {
    removeDetailRows();
    const old = document.querySelector("#phUserList tr[data-ph-new]");
    if (old) old.remove();
    const tbody = document.querySelector("#phUserList tbody");
    if (!tbody) return;
    const tr = document.createElement("tr");
    tr.dataset.phNew = "1";
    tr.className = "ph-new-row";
    tr.innerHTML = `
      <td><div style="display:flex;gap:4px;align-items:center">
        <input id="phNewName" placeholder="姓名" style="width:100%;min-width:70px">
        <input id="phNewColor" type="color" value="#4CAF50" title="头像颜色" style="width:28px;height:26px;padding:0;border:0;background:none">
      </div></td>
      <td><input id="phNewKey" placeholder="标识（可空）" style="width:100%;min-width:80px"></td>
      <td><input id="phNewBirth" type="date" required style="width:100%;min-width:120px"></td>
      <td><select id="phNewGender" style="width:100%"><option value="">—</option><option value="boy">男</option><option value="girl">女</option></select></td>
      <td><select id="phNewStage" style="width:100%"><option value="">—</option><option value="child">儿童</option><option value="adult">成人</option><option value="elder">老人</option></select></td>
      <td>—</td>
      <td style="font-size:11px;line-height:1.9">
        <label style="display:flex;gap:4px;align-items:center"><input type="checkbox" id="phNewEnabled" checked> 启用</label>
        <label style="display:flex;gap:4px;align-items:center"><input type="checkbox" id="phNewAutoGeo" checked> 自动坐标</label>
      </td>
      <td>—</td><td>—</td><td>—</td>
      <td><button class="btn-green" style="font-size:11px;padding:3px 8px" onclick="HealthUI.saveNewUser()">保存</button>
        <button class="btn-accent" style="font-size:11px;padding:3px 8px" onclick="HealthUI.cancelNewUser()">取消</button></td>`;
    tbody.prepend(tr);
    ["phNewName", "phNewKey"].forEach((id) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); saveNewUser(); }
        if (e.key === "Escape") { e.preventDefault(); cancelNewUser(); }
      });
    });
  }

  async function saveNewUser() {
    const val = (id) => (document.getElementById(id) || {}).value || "";
    const name = String(val("phNewName")).trim();
    const person_key = String(val("phNewKey")).trim();
    const birth_date = String(val("phNewBirth")).trim();
    if (!name && !person_key) { toast("请填姓名或标识", false); return; }
    if (!birth_date) { toast("出生日期必填", false); return; }
    const body = {
      name: name || person_key, person_key: person_key || name, birth_date,
      gender: val("phNewGender"), lifestage: val("phNewStage"),
      color: val("phNewColor"), remark: "",
      enabled: !!(document.getElementById("phNewEnabled") || {}).checked,
      auto_geo: !!(document.getElementById("phNewAutoGeo") || {}).checked,
    };
    await ensurePageKey();
    const j = await postJSON(`${API}/users`, body);
    toast(j.message || (j.success ? "已新增" : (j.error || "保存失败")), !!j.success);
    if (j.success) {
      state.newUserOpen = false;
      await loadUsers();
      renderPostExample();
    }
  }

  function cancelNewUser() {
    state.newUserOpen = false;
    const tr = document.querySelector("#phUserList tr[data-ph-new]");
    if (tr) tr.remove();
  }

  function detailRow(kind, person) {
    const tr = document.createElement("tr");
    tr.dataset.phDetail = kind;
    if (person) tr.dataset.person = person;
    tr.className = "ph-detail-row";
    const td = document.createElement("td");
    td.colSpan = 11;
    tr.appendChild(td);
    return { tr, td };
  }

  function userRowOf(person) {
    return document.querySelector(`#phUserList tr[data-person="${person}"]`);
  }

  function removeDetailRows() {
    document.querySelectorAll("#phUserList tr[data-ph-detail]").forEach((el) => el.remove());
    document.querySelectorAll("#phUserList tr.ph-user-row.is-open").forEach((el) => el.classList.remove("is-open"));
  }

  function attachUserEditor(person) {
    removeDetailRows();
    const tbody = document.querySelector("#phUserList tbody");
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

  function attachSourceRow(person) {
    removeDetailRows();
    state.sourceEditId = 0;
    const tbody = document.querySelector("#phUserList tbody");
    if (!tbody) return;
    const row = userRowOf(person);
    if (!row) return;
    const { tr, td } = detailRow("sources", person);
    const user = state.users.find((u) => u.person_key === person);
    td.innerHTML = `<div class="ph-inline-form">
      <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
        <b style="font-size:13px">数据源：${esc(person)}</b>
        <span class="hint" style="margin:0">实体变化：连续相同值只记一次（值变了才记录）；间隔采集：每次轮询都记录（同值也记）。步数/距离/能量等累加类指标请把「取值」设为「差值（本次−上次）」，否则日汇总会重复累加</span>
      </div>
      ${reportUrlHTML(user)}
      <div class="form-row" style="display:flex;gap:8px;flex-wrap:wrap;align-items:flex-end;margin-top:6px;margin-bottom:8px">
        <div><label>指标</label><select id="phSrcMetric" style="width:150px"></select></div>
        <div><label>实体</label><input id="phSrcEntity" list="phEntityOptions" style="width:220px" placeholder="sensor.xxx"></div>
        <div><label>采集方式</label><select id="phSrcMode" onchange="HealthUI.onSourceModeChange()">
          <option value="change">实体变化</option><option value="interval">间隔采集</option>
        </select></div>
        <div><label>取值</label><select id="phSrcValueMode">
          <option value="absolute">实体值（原值）</option><option value="delta">差值（本次−上次）</option>
        </select></div>
        <div id="phSrcIntervalWrap" style="display:none"><label>间隔秒</label><input id="phSrcInterval" type="number" min="5" value="300" style="width:85px"></div>
        <button id="phSrcSave" class="btn-green" onclick="HealthUI.saveSource()">保存数据源</button>
        <button id="phSrcCancel" class="btn-accent" style="display:none" onclick="HealthUI.cancelSourceEdit()">取消编辑</button>
      </div>
      <div id="phSourceList">加载中…</div>
      <datalist id="phEntityOptions"></datalist>
      <div style="border-top:1px solid var(--line,#444);margin-top:10px;padding-top:8px">
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap">
          <b style="font-size:13px">覆盖上传（按本批区间删旧）</b>
          <span class="hint" style="margin:0">勾选的指标：每次 POST 上传后，按本批数据的时间区间删除库中对应旧行，以本次上传为准；删前自动备份，可回滚一次。边界吸附容差默认 30 分钟。</span>
        </div>
        <div class="form-row" style="display:flex;gap:8px;flex-wrap:wrap;align-items:flex-end;margin-bottom:6px">
          <div style="flex:1;min-width:240px"><label>启用覆盖的指标（可多选）</label>
            <div id="phReplaceMetrics" style="display:flex;flex-wrap:wrap;gap:6px 12px;max-height:96px;overflow:auto;border:1px solid var(--line,#444);border-radius:4px;padding:6px"></div>
          </div>
          <div><label>容差(秒)</label><input id="phReplaceTol" type="number" min="60" max="86400" value="1800" style="width:100px"></div>
          <button class="btn-green" onclick="HealthUI.saveReplaceRules()">保存覆盖规则</button>
        </div>
        <div id="phReplaceInfo" style="font-size:12px;color:var(--text2)">加载中…</div>
      </div>
    </div>`;
    row.classList.add("is-open");
    row.after(tr);
    fillSourceMetrics();
    loadEntityOptions();
    loadSources();
    loadReplaceRules(person);
    try { tr.scrollIntoView({ block: "nearest", behavior: "smooth" }); } catch (e) { /* ignore */ }
  }

  function fillSourceMetrics() {
    const sel = document.getElementById("phSrcMetric");
    if (!sel) return;
    sel.innerHTML = state.metrics
      .filter((m) => !Number(m.derived))
      .map((m) => `<option value="${esc(m.metric_key)}">${esc(m.title || m.metric_key)}（${esc(m.metric_key)}）</option>`)
      .join("");
  }

  // 表格自动排序会重排 tbody：先摘掉展开行，排序后按 data-person 挂回
  if (!window.__phSortHook) {
    window.__phSortHook = true;
    document.addEventListener("click", (e) => {
      const th = e.target && e.target.closest ? e.target.closest('#phUserList th.sortable') : null;
      if (!th) return;
      // 正在新增用户：先不让排序打断输入（行内是输入框，排序会丢焦点）
      if (document.querySelector('#phUserList tr[data-ph-new]')) {
        e.preventDefault();
        e.stopPropagation();
        return;
      }
      const detail = document.querySelector('#phUserList tr[data-ph-detail]');
      if (!detail) return;
      const kind = detail.dataset.phDetail;
      const person = detail.dataset.person || "";
      detail.remove();
      setTimeout(() => {
        if (kind === "user") attachUserEditor(person || (state.editKey || ""));
        else if (person) attachSourceRow(person);
      }, 0);
    }, true);

    // 整行点击：展开/收起该用户的数据源（按钮/输入框不触发）
    document.addEventListener("click", (e) => {
      const box = document.getElementById("phUserList");
      if (!box || !box.contains(e.target)) return;
      const tr = e.target.closest ? e.target.closest("tr.ph-user-row") : null;
      if (!tr) return;
      if (e.target.closest("button, input, select, textarea, a, label")) return;
      const person = tr.getAttribute("data-person");
      if (person) showSources(person);
    });
  }

  function renderPostExample() {
    const box = document.getElementById("phPostExample");
    if (!box) return;
    const u = state.users.find(x => x.person_key === (state.exampleKey || state.editKey)) || state.users[0];
    if (!u) { box.textContent = "创建用户后在这里显示上报地址。"; return; }
    const url = postUrlTemplate(u.token);
    const sample = [
      { metric: "steps", start: "2026-12-08 06:53:00", end: "2026-12-08 06:53:00", value: 12, unit: "count" },
      { metric: "weight", ts: "2026-12-08 07:10:00", value: 70.2, unit: "kg" },
    ];
    box.innerHTML = `<div style="font-size:12px;line-height:1.8">`
      + `用户：<b>${esc(u.name)}</b>（${esc(u.person_key)}）<br>`
      + `上报地址：<code>${esc(url)}</code> <button class="btn-accent" style="font-size:11px;padding:1px 6px" onclick="HealthUI.copyUrl('${escJs(u.token)}')">复制</button><br>`
      + '<span style="color:#e6a23c">使用前请把 <code>&lt;你的key&gt;</code> 替换为自己配置好权限的 API Key。</span><br>'
      + `curl：<code>curl -X POST '${esc(url)}' -H 'Content-Type: application/json' -d '[{"metric":"steps","ts":"2026-12-08 07:00:00","value":1}]'</code>`
      + `</div><pre style="white-space:pre-wrap;margin:6px 0;background:#0d1117;padding:8px;border-radius:6px;font-size:11px">${esc(JSON.stringify(sample, null, 2))}</pre>`
      + `<div style="margin-top:6px"><button class="btn-green" onclick="HealthUI.testPost('${escJs(u.token)}')">测试上报</button></div>`;
  }

  function renderMetrics() {
    const box = document.getElementById("phMetricList");
    if (!box) return;
    if (!state.metrics.length) { box.innerHTML = '<div class="empty">指标字典为空</div>'; return; }
    let h = '<div class="table-wrap" style="max-height:360px"><table><thead><tr>'
      + '<th>key</th><th>标题</th><th>单位</th><th>agg</th><th>policy</th><th>定位</th><th>卡片</th><th>启用</th><th>操作</th>'
      + '</tr></thead><tbody>';
    state.metrics.forEach(m => {
      h += '<tr>'
        + `<td><code>${esc(m.metric_key)}</code></td>`
        + `<td>${esc(m.title)}</td><td>${esc(m.unit)}</td>`
        + `<td>${esc(m.agg)}</td><td>${esc(m.agg_policy)}</td><td>${esc(m.loc_rule)}</td>`
        + `<td>${m.card_enabled ? "✓" : "-"}</td><td>${m.enabled ? "✓" : "-"}</td>`
        + `<td><button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="HealthUI.editMetric('${escJs(m.metric_key)}')">编辑</button> `
        + `<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="HealthUI.deleteMetric('${escJs(m.metric_key)}')">删除/停用</button></td>`
        + '</tr>';
    });
    h += '</tbody></table></div>';
    box.innerHTML = h;
  }

  // ---------------------------------------------------------------- 用户操作
  async function saveUser() {
    const name = (document.getElementById("phName") || {}).value || "";
    const person_key = (document.getElementById("phPersonKey") || {}).value || "";
    const birth_date = (document.getElementById("phBirthDate") || {}).value || "";
    const gender = (document.getElementById("phGender") || {}).value || "";
    const lifestage = (document.getElementById("phLifestage") || {}).value || "";
    const color = (document.getElementById("phColor") || {}).value || "";
    const remark = (document.getElementById("phRemark") || {}).value || "";
    const enabled = (document.getElementById("phEnabled") || {}).checked;
    const auto_geo = (document.getElementById("phAutoGeo") || {}).checked;
    if (!name.trim() && !person_key.trim()) { toast("请填姓名或标识", false); return; }
    if (!birth_date) { toast("出生日期必填", false); return; }
    const body = { name: name.trim(), person_key: person_key.trim(), birth_date, gender, lifestage, color, remark, enabled, auto_geo };
    const isNew = !state.editKey;
    if (state.editKey) body.person_key = state.editKey;
    await ensurePageKey();
    const j = await postJSON(`${API}/users`, body);
    toast(j.message || (j.success ? "已保存" : (j.error || "保存失败")), !!j.success);
    if (j.success) {
      state.userEditorOpen = false;
      state.newUserOpen = false;
      state.openSourcePerson = "";
      state.editKey = isNew ? "" : ((j.user && j.user.person_key) || state.editKey);
      state.exampleKey = state.editKey || state.exampleKey;
      await loadUsers();
      renderPostExample();
    }
  }

  // 「＋ 新增用户」：直接在表格顶部加一行可编辑行（不再用展开面板）
  function startCreate() {
    if (state.newUserOpen) {
      const el = document.getElementById("phNewName");
      if (el) { try { el.focus(); } catch (e) { /* ignore */ } }
      return;
    }
    state.editKey = "";
    state.userEditorOpen = false;
    state.openSourcePerson = "";
    state.newUserOpen = true;
    renderUsers();
    const el = document.getElementById("phNewName");
    if (el) {
      try { el.focus({ preventScroll: true }); el.scrollIntoView({ block: "nearest", behavior: "smooth" }); } catch (e) { /* ignore */ }
    }
  }

  function resetForm() {
    state.editKey = "";
    state.userEditorOpen = false;
    state.newUserOpen = false;
    removeDetailRows();
    const nr = document.querySelector("#phUserList tr[data-ph-new]");
    if (nr) nr.remove();
  }

  function editUser(personKey) {
    const u = state.users.find(x => x.person_key === personKey);
    if (!u) return;
    state.editKey = personKey;
    state.exampleKey = personKey;
    state.userEditorOpen = true;
    state.newUserOpen = false;
    state.openSourcePerson = "";
    renderUsers();
    renderPostExample();
    const el = document.getElementById("phName");
    if (el) { try { el.focus({ preventScroll: true }); } catch (e) { /* ignore */ } }
  }

  function selectUser(personKey) {
    state.exampleKey = personKey;
    renderPostExample();
  }

  function copyUrl(token) {
    copy(postUrlTemplate(token));
  }

  // 只复制用户 token（不含地址前缀），方便自行拼接上报地址
  function copyToken(token) {
    if (!token) { toast("该用户没有可复制的 token", false); return; }
    copy(String(token));
  }

  // 复制任意文本（如请求体示例）
  function copyText(text) {
    if (!text) return;
    copy(String(text));
  }

  async function rotateToken(personKey) {
    if (!await HdsDialog.confirm(`重置「${personKey}」的上报地址？旧地址会立即失效。`)) return;
    const j = await postJSON(`${API}/users/token`, { person: personKey });
    toast(j.success ? "地址已重置" : (j.error || "重置失败"), !!j.success);
    if (j.success) await loadUsers();
  }

  async function deleteUser(personKey) {
    if (!await HdsDialog.confirm(`删除用户「${personKey}」？样本会保留，只移除用户和上报地址。`)) return;
    const j = await api(`${API}/users?person=${encodeURIComponent(personKey)}`, { method: "DELETE" });
    toast(j.success ? "已删除" : (j.error || "删除失败"), !!j.success);
    if (j.success) { invalidateUserCache(); state.editKey = ""; state.userEditorOpen = false; state.openSourcePerson = ""; await loadUsers(); }
  }

  function phLocalTs(d) {
    const p = (n) => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate())
      + " " + p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
  }

  async function testPost(token) {
    const sample = [{
      metric: "steps",
      ts: phLocalTs(new Date()),
      value: 1,
      unit: "count",
      source: "db_viewer_test",
    }];
    const j = await postJSON(postUrl(token), sample);
    toast(j.success ? `测试上报成功：${j.inserted || 0} 条` : (j.error || "测试失败"), !!j.success);
    if (j.success) loadUsers();
  }

  // ---------------------------------------------------------------- 指标
  // 📊 指标字典：整块以弹窗打开（顶部「📊 指标字典」按钮触发）
  function toggleMetrics(show) {
    const sec = document.getElementById("phMetricSection");
    const btn = document.getElementById("phMetricsToggle");
    if (!sec) return;
    if (typeof HdsModal !== "undefined" && HdsModal) {
      const willShow = (show === undefined) ? !HdsModal.hasNode(sec) : !!show;
      if (!willShow) {
        if (HdsModal.hasNode(sec)) HdsModal.close();
        else sec.style.display = "none";
        if (btn) btn.textContent = "📊 指标字典";
        return;
      }
      sec.style.display = "";
      if (btn) btn.textContent = "✕ 收起指标";
      HdsModal.open({
        title: "📊 指标字典",
        width: 1100,
        nodes: [sec],
        onClose: function () { sec.style.display = "none"; if (btn) btn.textContent = "📊 指标字典"; },
      });
      return;
    }
    const willShow = (show === undefined) ? (sec.style.display === "none") : !!show;
    sec.style.display = willShow ? "" : "none";
    if (btn) btn.textContent = willShow ? "✕ 收起指标" : "📊 指标字典";
  }

  function metricFormShow(show) {
    const box = document.getElementById("phMetricForm");
    if (!box) return;
    if (typeof HdsModal !== "undefined" && HdsModal) {
      if (!show) {
        if (HdsModal.hasNode(box)) { HdsModal.close(); return; }
        box.style.display = "none";
        return;
      }
      const myKey = state.metricEditKey;
      const title = myKey ? ("编辑指标：" + myKey) : "新增指标";
      // 若从「指标字典」弹窗里打开表单，关闭表单后自动回到指标字典弹窗
      const metricsSec = document.getElementById("phMetricSection");
      const reopenMetrics = !!(metricsSec && HdsModal.hasNode(metricsSec));
      box.style.display = "block";
      HdsModal.open({
        title: title, width: 920, nodes: [box],
        onClose: function () {
          if (state.metricEditKey === myKey) state.metricEditKey = "";
          if (reopenMetrics) { try { toggleMetrics(true); } catch (e) { /* ignore */ } }
        },
      });
      return;
    }
    box.style.display = show ? "block" : "none";
  }

  function startMetricCreate() {
    state.metricEditKey = "";
    state.metricPolicy = "";
    ["phMKey", "phMTitle", "phMUnit", "phMIcon", "phMColor"].forEach((id) => {
      const el = document.getElementById(id); if (el) el.value = id === "phMColor" ? "#4CAF50" : "";
    });
    const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
    set("phMCategory", "custom"); set("phMAgg", "avg"); set("phMDecimals", "0");
    document.getElementById("phMKey").disabled = false;
    document.getElementById("phMCard").checked = false;
    document.getElementById("phMDerived").checked = false;
    document.getElementById("phRefRows").innerHTML = "";
    addRefRow({ gender: "*", lifestage: "*", ref_kind: "range", ref_scope: "sample" });
    metricFormShow(true);
  }

  function editMetric(key) {
    const m = state.metrics.find((x) => x.metric_key === key);
    if (!m) return;
    state.metricEditKey = key;
    state.metricPolicy = m.agg_policy || m.agg || "avg";
    const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v == null ? "" : v; };
    set("phMKey", m.metric_key); set("phMTitle", m.title); set("phMUnit", m.unit);
    set("phMCategory", m.category || "custom"); set("phMAgg", m.agg || "avg");
    set("phMDecimals", m.decimals || 0); set("phMIcon", m.icon || "");
    set("phMColor", m.color || "#4CAF50");
    document.getElementById("phMKey").disabled = true;
    document.getElementById("phMCard").checked = Number(m.card_enabled) === 1;
    document.getElementById("phMDerived").checked = Number(m.derived) === 1;
    document.getElementById("phRefRows").innerHTML = "";
    metricFormShow(true);
    api(`${API}/metrics/refs?metric=${encodeURIComponent(key)}`).then((j) => {
      const rows = (j && j.refs) || [];
      if (!rows.length) addRefRow({ gender: "*", lifestage: "*", ref_kind: "range", ref_scope: "sample" });
      rows.forEach((r) => addRefRow(r));
    }).catch(() => addRefRow({ gender: "*", lifestage: "*", ref_kind: "range" }));
  }

  function closeMetricForm() {
    state.metricEditKey = "";
    metricFormShow(false);
  }

  function addRefRow(r) {
    const box = document.getElementById("phRefRows");
    if (!box) return;
    const row = document.createElement("div");
    row.className = "ph-mref-row";
    const sel = (name, opts, val) => {
      let h = `<select data-r="${name}">`;
      opts.forEach(([v, t]) => { h += `<option value="${v}"${String(v) === String(val) ? " selected" : ""}>${t}</option>`; });
      return h + "</select>";
    };
    const num = (name, val, ph) =>
      `<input data-r="${name}" type="number" step="0.01" value="${val == null ? "" : esc(val)}" placeholder="${esc(ph || "")}">`;
    row.innerHTML =
      '<div class="ph-mfield ph-c2"><label>性别</label>' + sel("gender", [["*", "* 通用"], ["boy", "男"], ["girl", "女"]], r.gender || "*") + "</div>"
      + '<div class="ph-mfield ph-c2"><label>阶段(无生日兜底)</label>' + sel("lifestage", [["*", "* 通用"], ["child", "儿童"], ["adult", "成人"], ["elder", "老人"]], r.lifestage || "*") + "</div>"
      + '<div class="ph-mfield ph-c2"><label>年龄 ≥</label>' + num("age_min", r.age_min == null ? 0 : r.age_min, "岁") + "</div>"
      + '<div class="ph-mfield ph-c2"><label>年龄 &lt;</label>' + num("age_max", (r.age_max == null || Number(r.age_max) >= 999) ? 121 : r.age_max, "岁") + "</div>"
      + '<div class="ph-mfield ph-c2"><label>类型</label>' + sel("ref_kind", [["", "不判定"], ["range", "范围"], ["min", "下限"], ["max", "上限"], ["bmi", "BMI"]], r.ref_kind == null ? "range" : r.ref_kind) + "</div>"
      + '<div class="ph-mfield ph-c2"><label>口径</label>' + sel("ref_scope", [["sample", "单值"], ["per_day", "按天"]], r.ref_scope || "sample") + "</div>"
      + '<div class="ph-mfield ph-c2"><label>正常低</label>' + num("ref_low", r.ref_low, "低") + "</div>"
      + '<div class="ph-mfield ph-c2"><label>正常高</label>' + num("ref_high", r.ref_high, "高") + "</div>"
      + '<div class="ph-mfield ph-c2"><label>异常低</label>' + num("warn_low", r.warn_low, "warn") + "</div>"
      + '<div class="ph-mfield ph-c2"><label>异常高</label>' + num("warn_high", r.warn_high, "warn") + "</div>"
      + '<div class="ph-mfield ph-c3"><label>备注</label><input data-r="ref_note" value="' + esc(r.ref_note || "") + '" placeholder="可选"></div>'
      + '<button type="button" class="btn-del ph-mref-del ph-c1" title="删除本行" onclick="this.closest(\'.ph-mref-row\').remove()">删除</button>';
    box.appendChild(row);
  }

  function collectRefRows() {
    const box = document.getElementById("phRefRows");
    if (!box) return [];
    const out = [];
    box.querySelectorAll('[data-r="gender"]').forEach((el) => {
      const row = el.parentNode.parentNode;
      const val = (name) => {
        const node = row.querySelector(`[data-r="${name}"]`);
        return node ? String(node.value || "").trim() : "";
      };
      const num = (name) => {
        const v = val(name);
        return v === "" ? null : Number(v);
      };
      out.push({
        gender: val("gender") || "*", lifestage: val("lifestage") || "*",
        age_min: num("age_min") == null ? 0 : num("age_min"),
        age_max: num("age_max") == null ? 121 : num("age_max"),
        ref_kind: val("ref_kind"), ref_low: num("ref_low"), ref_high: num("ref_high"),
        warn_low: num("warn_low"), warn_high: num("warn_high"),
        ref_scope: val("ref_scope") || "sample", ref_note: val("ref_note"),
      });
    });
    return out;
  }

  async function saveMetric() {
    const key = String((document.getElementById("phMKey") || {}).value || "").trim();
    const title = String((document.getElementById("phMTitle") || {}).value || "").trim();
    if (!key) { toast("请填 key", false); return; }
    const body = {
      metric_key: key, title: title || key,
      unit: (document.getElementById("phMUnit") || {}).value || "",
      category: (document.getElementById("phMCategory") || {}).value || "custom",
      agg: (document.getElementById("phMAgg") || {}).value || "avg",
      agg_policy: state.metricPolicy || (document.getElementById("phMAgg") || {}).value || "avg",
      decimals: Number((document.getElementById("phMDecimals") || {}).value || 0),
      icon: (document.getElementById("phMIcon") || {}).value || "mdi:chart-line",
      color: (document.getElementById("phMColor") || {}).value || "",
      card_enabled: (document.getElementById("phMCard") || {}).checked ? 1 : 0,
      derived: (document.getElementById("phMDerived") || {}).checked ? 1 : 0,
    };
    const j = state.metricEditKey
      ? await postJSON(`${API}/metrics`, body)
      : await postJSON(`${API}/metrics/create`, body);
    toast(j.success ? "指标已保存（阈值请点「保存阈值」）" : (j.error || "保存失败"), !!j.success);
    if (j.success) { state.metricEditKey = key; await loadMetrics(); }
  }

  async function saveMetricRefs() {
    const key = String((document.getElementById("phMKey") || {}).value || "").trim();
    if (!key) { toast("请先填写指标 key", false); return; }
    const j = await postJSON(`${API}/metrics/refs`, { metric_key: key, refs: collectRefRows() });
    toast(j.success ? `阈值已保存（${j.saved || 0} 行）` : (j.error || "保存失败"), !!j.success);
    if (j.success) await loadMetrics();
  }

  async function deleteMetric(key) {
    if (!await HdsDialog.confirm(`删除指标「${key}」？有样本时只会停用，不会删数据。`)) return;
    const j = await api(`${API}/metrics?metric=${encodeURIComponent(key)}`, { method: "DELETE" });
    toast(j.success ? (j.disabled ? "已停用（有样本）" : "已删除") : (j.error || "失败"), !!j.success);
    if (j.success) await loadMetrics();
  }

  // ---------------------------------------------------------------- 状态重算
  function maintainAges() {
    return rebuildStatus("all", true);
  }

  async function rebuildStatus(scope, refreshAge) {
    const from = (document.getElementById("phRbFrom") || {}).value || "";
    const to = (document.getElementById("phRbTo") || {}).value || "";
    const body = { scope, from, to, refresh_age: !!refreshAge };
    const j = await postJSON(`${API}/ref_rebuild`, body);
    if (!j.success) { toast(j.error || "启动失败", false); return; }
    toast(refreshAge ? "年龄维护已启动" : "重算任务已启动", true);
    pollRebuild();
  }

  function pollRebuild() {
    if (state.rbTimer) { clearInterval(state.rbTimer); state.rbTimer = null; }
    const tick = async () => {
      let t = {};
      try { const j = await api(`${API}/ref_rebuild`); t = (j && j.task) || {}; } catch (e) { return; }
      const box = document.getElementById("phRbStatus");
      if (box) {
        box.textContent = t.running
          ? `${t.refresh_age ? "年龄维护" : "重算"}中：${t.done || 0} / ${t.total || 0}，已更新 ${t.updated || 0}`
          : (t.finished_at
            ? `完成：扫描 ${t.total || 0}，更新 ${t.updated || 0}，跳过 ${t.skipped || 0}，年龄更新 ${t.age_updated || 0}${t.error ? "，错误：" + t.error : ""}`
            : "");
      }
      if (!t.running && state.rbTimer) {
        clearInterval(state.rbTimer); state.rbTimer = null;
        await loadUsers();
      }
    };
    tick();
    state.rbTimer = setInterval(tick, 1200);
  }

  // ---------------------------------------------------------------- 数据源
  function showSources(person) {
    if (state.openSourcePerson === person) {
      state.openSourcePerson = "";
      state.sourceEditId = 0;
      removeDetailRows();
      return;
    }
    state.sourceEditId = 0;
    state.openSourcePerson = person;
    state.sourcePerson = person;
    state.userEditorOpen = false;
    state.newUserOpen = false;
    state.editKey = "";
    renderUsers();
  }

  async function loadSources() {
    if (!state.openSourcePerson) return;
    state.sourcePerson = state.openSourcePerson;
    const j = await api(`${API}/sources?person=${encodeURIComponent(state.openSourcePerson)}`);
    renderSources((j && j.sources) || []);
  }

  function renderSources(rows) {
    state.sourceRows = rows || [];
    const box = document.getElementById("phSourceList");
    if (!box) return;
    if (!rows.length) { box.innerHTML = '<div class="empty">还没有数据源</div>'; return; }
    let h = '<div class="table-wrap"><table><thead><tr>'
      + '<th>指标</th><th>实体</th><th>方式</th><th>取值</th><th>间隔</th><th>最后值</th><th>最后时间</th><th>错误</th><th>操作</th>'
      + '</tr></thead><tbody>';
    rows.forEach((s) => {
      h += "<tr>"
        + `<td><code>${esc(s.metric_key)}</code></td><td><code>${esc(s.entity_id)}</code></td>`
        + `<td>${s.collect_mode === "interval" ? "间隔" : "变化"}</td>`
        + `<td>${s.value_mode === "delta" ? "差值" : "实体值"}</td>`
        + `<td>${s.collect_mode === "interval" ? Number(s.interval_sec || 0) + "s" : "-"}</td>`
        + `<td>${esc(s.last_value || "-")}</td><td>${esc(s.last_poll_at || "-")}</td>`
        + `<td style="color:var(--red,#c62828)">${esc(s.last_error || "")}</td>`
        + `<td><span class="ph-actions">`
        + `<button class="btn-accent" style="font-size:11px;padding:2px 7px" onclick="HealthUI.editSource(${Number(s.id)})">编辑</button>`
        + `<button class="btn-del" style="font-size:11px;padding:2px 7px" onclick="HealthUI.deleteSource(${Number(s.id)})">删除</button>`
        + `</span></td>`
        + "</tr>";
    });
    box.innerHTML = h + "</tbody></table></div>";
  }

  function onSourceModeChange() {
    const mode = (document.getElementById("phSrcMode") || {}).value;
    const wrap = document.getElementById("phSrcIntervalWrap");
    if (wrap) wrap.style.display = mode === "interval" ? "block" : "none";
  }

  function editSource(id) {
    const s = (state.sourceRows || []).find((x) => Number(x.id) === Number(id));
    if (!s) { toast("数据源不存在，请刷新", false); return; }
    state.sourceEditId = Number(id);
    const set = (elId, v) => { const el = document.getElementById(elId); if (el) el.value = v; };
    set("phSrcMetric", s.metric_key || "");
    set("phSrcEntity", s.entity_id || "");
    set("phSrcMode", s.collect_mode === "interval" ? "interval" : "change");
    set("phSrcValueMode", s.value_mode === "delta" ? "delta" : "absolute");
    set("phSrcInterval", s.interval_sec || 300);
    onSourceModeChange();
    const save = document.getElementById("phSrcSave");
    if (save) save.textContent = "更新数据源";
    const cancel = document.getElementById("phSrcCancel");
    if (cancel) cancel.style.display = "";
    const entity = document.getElementById("phSrcEntity");
    try { if (entity) { entity.focus(); entity.scrollIntoView({ block: "nearest", behavior: "smooth" }); } } catch (e) { /* ignore */ }
  }

  function cancelSourceEdit() {
    state.sourceEditId = 0;
    const set = (elId, v) => { const el = document.getElementById(elId); if (el) el.value = v; };
    set("phSrcEntity", "");
    set("phSrcInterval", 300);
    set("phSrcMode", "change");
    set("phSrcValueMode", "absolute");
    onSourceModeChange();
    const save = document.getElementById("phSrcSave");
    if (save) save.textContent = "保存数据源";
    const cancel = document.getElementById("phSrcCancel");
    if (cancel) cancel.style.display = "none";
  }

  async function saveSource() {
    if (!state.sourcePerson) { toast("请先选择用户", false); return; }
    const body = {
      person_key: state.sourcePerson,
      metric_key: (document.getElementById("phSrcMetric") || {}).value || "",
      entity_id: String((document.getElementById("phSrcEntity") || {}).value || "").trim(),
      collect_mode: (document.getElementById("phSrcMode") || {}).value || "change",
      value_mode: (document.getElementById("phSrcValueMode") || {}).value || "absolute",
      interval_sec: Number((document.getElementById("phSrcInterval") || {}).value || 300),
    };
    if (state.sourceEditId) body.id = state.sourceEditId;
    const j = await postJSON(`${API}/sources`, body);
    const wasEdit = !!state.sourceEditId;
    toast(j.success ? (wasEdit ? "数据源已更新" : "数据源已保存") : (j.error || "保存失败"), !!j.success);
    if (j.success) {
      cancelSourceEdit();
      await loadSources();
      await refreshSourceCounts();
    }
  }

  async function deleteSource(id) {
    if (!await HdsDialog.confirm("删除这条数据源？已采集的样本会保留。")) return;
    const j = await api(`${API}/sources?id=${encodeURIComponent(id)}`, { method: "DELETE" });
    toast(j.success ? "已删除" : (j.error || "失败"), !!j.success);
    if (j.success) {
      if (Number(state.sourceEditId) === Number(id)) cancelSourceEdit();
      await loadSources();
      await refreshSourceCounts();
    }
  }

  async function loadEntityOptions() {
    const list = document.getElementById("phEntityOptions");
    if (!list) return;
    const fill = (arr) => {
      list.innerHTML = arr.map((s) => `<option value="${esc(s.entity_id)}"></option>`).join("");
    };
    if (Array.isArray(state.entityOptions)) { fill(state.entityOptions); return; }
    try {
      const r = await fetch(`${base()}/api/states`, { credentials: "same-origin" });
      const arr = await r.json();
      if (!Array.isArray(arr)) return;
      state.entityOptions = arr.slice(0, 2000).map((s) => ({ entity_id: s.entity_id }));
      fill(state.entityOptions);
    } catch (e) { /* 拿不到就手填 */ }
  }

  // ---------------------------------------------------------------- 覆盖上传规则
  async function loadReplaceRules(person) {
    if (!person) return;
    let j;
    try {
      j = await api(`${API}/replace_rules?person=${encodeURIComponent(person)}`);
    } catch (e) {
      const box = document.getElementById("phReplaceInfo");
      if (box) box.textContent = "规则加载失败：" + e;
      return;
    }
    const rules = (j && j.rules) || [];
    const archived = (j && j.archived) || [];
    state.replaceRules = rules;
    state.replacePerson = person;

    // 指标复选框：已有规则的默认勾选并回填容差
    const box = document.getElementById("phReplaceMetrics");
    if (box) {
      const enabled = new Set(rules.filter((r) => Number(r.enabled)).map((r) => r.metric_key));
      const metrics = (state.metrics || []).filter((m) => !Number(m.derived));
      box.innerHTML = metrics.map((m) => {
        const k = m.metric_key;
        return `<label style="display:flex;gap:3px;align-items:center;font-size:12px;white-space:nowrap">`
          + `<input type="checkbox" class="ph-rep-metric" value="${esc(k)}"${enabled.has(k) ? " checked" : ""}>`
          + `${esc(m.title || k)}</label>`;
      }).join("") || '<span class="hint">无可用指标</span>';
    }
    const tolEl = document.getElementById("phReplaceTol");
    if (tolEl) {
      const first = rules.find((r) => Number(r.enabled));
      if (first) tolEl.value = Number(first.tolerance_sec || 1800);
    }
    renderReplaceInfo(rules, archived);
  }

  function renderReplaceInfo(rules, archived) {
    const box = document.getElementById("phReplaceInfo");
    if (!box) return;
    const enabled = rules.filter((r) => Number(r.enabled));
    if (!enabled.length) {
      box.innerHTML = '<span class="hint">未启用覆盖上传：各指标保持原有去重逻辑。</span>'
        + (archived.length ? renderArchived(archived) : "");
      return;
    }
    box.innerHTML = '<div style="margin-bottom:4px">已启用：'
      + enabled.map((r) => `<code>${esc(r.metric_key)}</code>`).join("、")
      + '</div>' + renderArchived(archived);
  }

  function renderArchived(archived) {
    if (!archived.length) return "";
    let h = '<div style="margin-top:4px;color:var(--text2)">可回滚备份（每指标最近 1 次）：</div>';
    archived.forEach((a) => {
      h += `<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:12px;margin:2px 0">`
        + `<code>${esc(a.metric_key)}</code> ${esc(a.archived_at)} · ${Number(a.n)} 行 · ${esc(a.d0 || "")}~${esc(a.d1 || "")}`
        + `<button class="btn-accent" style="font-size:11px;padding:1px 7px" `
        + `onclick="HealthUI.restoreReplace('${escJs(a.metric_key)}','${escJs(a.batch_id)}')">回滚</button>`
        + `</div>`;
    });
    return h;
  }

  async function saveReplaceRules() {
    const person = state.replacePerson;
    if (!person) { toast("请先选择用户", false); return; }
    const checked = Array.from(document.querySelectorAll(".ph-rep-metric:checked"))
      .map((el) => el.value);
    const tol = Number((document.getElementById("phReplaceTol") || {}).value || 1800);
    const prev = (state.replaceRules || []).filter((r) => Number(r.enabled));
    const prevSet = new Set(prev.map((r) => r.metric_key));
    const nextSet = new Set(checked);
    // 新增/启用：对每个勾选指标 upsert
    for (const mk of checked) {
      const j = await postJSON(`${API}/replace_rules`, {
        person_key: person, metric_key: mk, enabled: true, tolerance_sec: tol,
      });
      if (!j.success) { toast(`${mk} 保存失败：` + (j.error || "未知错误"), false); return; }
    }
    // 取消勾选：删除原规则
    for (const r of prev) {
      if (!nextSet.has(r.metric_key)) {
        await api(`${API}/replace_rules?id=${encodeURIComponent(r.id)}`, { method: "DELETE" });
      }
    }
    toast("覆盖规则已保存", true);
    await loadReplaceRules(person);
  }

  async function restoreReplace(metric, batchId) {
    const person = state.replacePerson;
    if (!person) { toast("请先选择用户", false); return; }
    if (!await HdsDialog.confirm(`回滚 ${metric} 的最近一次覆盖删除？将补回被删的旧行。`)) return;
    const j = await postJSON(`${API}/replace_restore`, {
      person, metric, batch_id: batchId || "",
    });
    toast(j.success
      ? `已恢复 ${Number(j.restored || 0)} 行` + (j.skipped ? `（跳过 ${j.skipped} 条已存在）` : "")
      : (j.error || "回滚失败"), !!j.success);
    if (j.success) await loadReplaceRules(person);
  }

  async function rebuild() {
    const person = await HdsDialog.prompt("要重建的用户标识", state.editKey || (state.users[0] && state.users[0].person_key) || "");
    if (!person) return;
    const from = await HdsDialog.prompt("开始日期（YYYY-MM-DD，可空）", "");
    const to = await HdsDialog.prompt("结束日期（YYYY-MM-DD，可空）", "");
    const j = await postJSON(`${API}/rebuild`, { person, from, to });
    toast(j.success ? `重建完成：${j.rows || 0} 行` : (j.error || "重建失败"), !!j.success);
  }

  async function dedupe() {
    const person = await HdsDialog.prompt("要清理的用户标识（留空=全部）", state.editKey || "");
    if (person === null) return;
    const from = await HdsDialog.prompt("开始日期（YYYY-MM-DD，可空）", "");
    const to = await HdsDialog.prompt("结束日期（YYYY-MM-DD，可空）", "");
    const j = await postJSON(`${API}/dedupe`, { person, from, to });
    toast(j.success
      ? `清理完成：${j.groups || 0} 组，删除 ${j.deleted || 0} 条`
      : (j.error || "清理失败"), !!j.success);
    if (j.success) loadUsers();
  }

  // ---------------------------------------------------------------- 查询类型
  function ensureRow() {
    let row = document.getElementById("apiPhRow");
    if (row) return row;
    const out = document.getElementById("apiUrlOutput");
    row = document.createElement("div");
    row.id = "apiPhRow";
    row.style.display = "none";
    row.style.gridColumn = "1 / -1";
    row.innerHTML = '<label>个人健康参数（留空表示默认）</label>'
      + '<div id="apiPhParamsBox" style="display:grid;grid-template-columns:1fr 1fr;gap:6px"></div>'
      + '<div id="apiPhHint" style="margin-top:8px;font-size:12px;color:var(--text2)"></div>';
    // 插到「⚙️ 请求参数」卡片内（.api-params），而不是「📋 生成的 API URL」那个 section。
    // 原来的做法是插到地址框容器之后 → 参数区落到了 URL 区里，
    // 表现为「请求参数」是空的、健康参数跑到 URL 下面。
    const paramsCard = document.querySelector('.api-params');
    if (paramsCard) {
      paramsCard.appendChild(row);
      return row;
    }
    // 兜底：插到「地址框所在容器」之后。原来的 out.parentNode.nextSibling 是容器的兄弟节点、
    // 不是容器的子节点，insertBefore 会抛 NotFoundError，于是参数区永远建不出来、
    // 地址也不再刷新（表现就是切换类型地址不变、所有类型都返回同一份数据）。
    const host = out ? out.parentNode : null;
    if (host && host.parentNode) host.parentNode.insertBefore(row, host.nextSibling);
    else document.body.appendChild(row);
    return row;
  }

  function personOptions() {
    return state.users.map(u => [u.person_key, `${u.name || u.person_key}（${u.person_key}）`]);
  }
  function metricOptions() {
    return state.metrics.map(m => [m.metric_key, `${m.title || m.metric_key}（${m.metric_key}）`]);
  }
  function field(label, name, type, value, ph, extra) {
    return `<div><label style="font-size:11px">${esc(label)}</label>`
      + `<input data-name="${esc(name)}" type="${esc(type || "text")}" value="${esc(value || "")}" `
      + `placeholder="${esc(ph || "")}" oninput="HealthUI.generateUrl(document.getElementById('apiQueryType').value)" `
      + `style="width:100%;padding:5px;font-size:12px;background:var(--input-bg);color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box">`
      + (extra || "") + `</div>`;
  }
  function selectField(label, name, options, value) {
    let opts = '<option value="">（全部 / 默认）</option>';
    options.forEach(([v, t]) => { opts += `<option value="${esc(v)}"${v === value ? " selected" : ""}>${esc(t)}</option>`; });
    return `<div><label style="font-size:11px">${esc(label)}</label>`
      + `<select data-name="${esc(name)}" onchange="HealthUI.generateUrl(document.getElementById('apiQueryType').value)" `
      + `style="width:100%;padding:5px;font-size:12px;background:var(--input-bg);color:var(--text1);border:1px solid var(--border);border-radius:6px">${opts}</select></div>`;
  }

  function metricField(label, value) {
    let list = "";
    state.metrics.forEach(m => {
      list += `<option value="${esc(m.metric_key)}">${esc(m.title || m.metric_key)}</option>`;
    });
    return `<div><label style="font-size:11px">${esc(label)}（可填多个，逗号分隔）</label>`
      + `<input data-name="metric" list="phMetricOptions" type="text" value="${esc(value || "")}" `
      + `placeholder="steps,heart_rate" `
      + `oninput="HealthUI.generateUrl(document.getElementById('apiQueryType').value)" `
      + `style="width:100%;padding:5px;font-size:12px;background:var(--input-bg);color:var(--text1);border:1px solid var(--border);border-radius:6px;box-sizing:border-box">`
      + `<datalist id="phMetricOptions">${list}</datalist></div>`;
  }

  function renderParams(qt) {
    const box = document.getElementById("apiPhParamsBox");
    if (!box) return;
    const P = personOptions();
    let h = "";
    const needPerson = !["ph_users", "ph_metrics", "ph_rank", "ph_ref_persons"].includes(qt);
    if (needPerson) h += selectField("用户 person（留空=唯一用户）", "person", P, state.editKey || "");
    if (qt === "ph_metrics") {
      h += selectField("类别 category", "category", [["activity", "activity 活动"], ["vitals", "vitals 体征"], ["body", "body 身体"], ["sleep", "sleep 睡眠"]], "");
      h += selectField("是否启用 enabled", "enabled", [["1", "1 仅启用"], ["0", "0 仅停用"]], "");
    }
    if (METRIC_TYPES.includes(qt)) h += metricField("指标 metric", "");
    if (RANGE_TYPES.includes(qt)) {
      const timeType = (qt === "ph_records" || qt === "ph_query") ? "datetime-local" : "date";
      h += field("开始 from", "from", timeType, "", timeType === "date" ? "2026-01-01" : "2026-01-01T00:00");
      h += field("结束 to", "to", timeType, "", timeType === "date" ? "2026-12-31" : "2026-12-31T23:59");
      h += field("最近 N 天 days", "days", "number", "",
        "留空=用 from/to；填 30 = 截至 to（默认今天）的最近 30 天");
    }
    if (["ph_audit", "ph_hourly"].includes(qt)) h += field("日期 date", "date", "date", "");
    if (qt === "ph_overview") h += field("天数 days", "days", "number", "7");
    if (qt === "ph_series") h += selectField("粒度 bucket", "bucket", [["auto", "auto"], ["day", "day"], ["hour", "hour"], ["raw", "raw"]], "auto");
    if (qt === "ph_trend") {
      h += selectField("粒度 bucket", "bucket", [
        ["year", "year 按年（默认）"], ["month", "month 按月"],
        ["day", "day 按日"], ["hour", "hour 按小时"]
      ], "year");
      h += selectField("聚合 agg（留空=指标自身）", "agg", [
        ["", "（默认按指标）"], ["sum", "sum 求和"], ["avg", "avg 平均"],
        ["last", "last 末值"], ["first", "first 首值"], ["min", "min 最小"],
        ["max", "max 最大"], ["count", "count 计数"]
      ], "");
      h += field("年 year（月/日下钻）", "year", "number", "");
      h += field("月 month（日下钻 1-12）", "month", "number", "");
      h += field("日期 date（小时下钻）", "date", "date", "");
      h += field("省 province（可选）", "province", "text", "");
      h += field("市 city（可选）", "city", "text", "");
      h += field("县 district（可选）", "district", "text", "");
      h += selectField("补空桶 fill", "fill", [["0", "0 只回有数据的桶"], ["1", "1 补齐空桶为 null"]], "0");
      h += field("最大点数 limit", "limit", "number", "2000");
      h += '<div class="hint" style="grid-column:1/-1">返回的 points[] 带 province / city / district'
        + '（该桶样本数最多的完整地点）与 locations:[{province,city,district,samples}]'
        + '（该桶全部地点，按样本数倒序）；无样本的桶为空。</div>';
    }
    if (qt === "ph_summary") h += selectField("对比 compare", "compare", [["none", "none"], ["prev", "prev 环比"], ["yoy", "yoy 同比"]], "none");
    if (qt === "ph_calendar") {
      h += field("年 year", "year", "number", new Date().getFullYear());
      h += field("月 month（1-12，可空）", "month", "number", "");
    }
    if (qt === "ph_compare") h += selectField("周期 period", "period", [["week", "week"], ["month", "month"], ["year", "year"]], "week");
    const geoTypes = ["ph_geo_agg", "ph_city_stats", "ph_city_series", "ph_city_rank", "ph_city_matrix", "ph_city_hours", "ph_trips"];
    if (geoTypes.includes(qt)) {
      h += selectField("层级 level", "level", [["city", "city 市"], ["province", "province 省"], ["district", "district 区县"]], "city");
      h += field("城市 cities（多，逗号）", "cities", "text", "", "西安市,青岛市");
      h += field("省份 provinces（多）", "provinces", "text", "", "陕西省,山东省");
      h += field("区县 districts（多）", "districts", "text", "", "未央区,市南区");
      h += selectField("聚合 agg", "agg", [["sum", "sum 合计"], ["count", "count 天数"], ["avg", "avg 平均"], ["min", "min 最小"], ["max", "max 最大"], ["first", "first 首日"], ["last", "last 末日"]], "avg");
    }
    if (qt === "ph_geo_agg") {
      h += selectField("时间桶 bucket", "bucket", [["day", "day"], ["week", "week"], ["month", "month"], ["year", "year"]], "day");
      h += field("分组 group", "group", "text", "region,metric", "region,date / region,metric / weekday");
      h += field("排序 order", "order", "text", "", "value_desc / value_asc / key_asc");
      h += field("条数 limit", "limit", "number", "");
      h += field("家 home", "home", "text", "", "留空=样本最多城市");
      h += selectField("排除家 exclude_home", "exclude_home", [["0", "0 不排除"], ["1", "1 只看在外"]], "0");
      h += selectField("只看在外 only_away", "only_away", [["0", "0"], ["1", "1"]], "0");
      h += field("最少天数 min_days", "min_days", "number", "");
    }
    if (qt === "ph_city_series" || qt === "ph_city_matrix") {
      h += selectField("时间桶 bucket", "bucket", [["day", "day"], ["week", "week"], ["month", "month"], ["year", "year"]], "day");
    }
    if (qt === "ph_city_rank") {
      h += selectField("排序 order", "order", [["value_desc", "值从大到小"], ["value_asc", "值从小到大"]], "value_desc");
      h += field("条数 limit", "limit", "number", "20");
    }
    if (qt === "ph_city_hours") h += field("日期 date", "date", "date", "");
    if (qt === "ph_trips") {
      h += field("最多行程 max_trips", "max_trips", "number", "50");
      h += field("合并间隔 merge_gap_hours", "merge_gap_hours", "number", "36");
      h += field("最短小时 min_hours", "min_hours", "number", "2");
    }
    if (qt === "ph_geo_summary") {
      h += selectField("层级 level", "level", [["province", "省"], ["city", "市"], ["district", "区县"]], "city");
      h += selectField("桶 bucket", "bucket", [["total", "合计"], ["day", "按日"], ["month", "按月"]], "total");
    }
    if (qt === "ph_workouts") h += field("类型 type（Running/Walking）", "type", "text", "");
    if (qt === "ph_geo_points") { h += field("条数 limit", "limit", "number", "2000"); }
    if (qt === "ph_sources") { /* 只按时间段 */ }
    if (qt === "ph_query") {
      h += selectField("类别 category", "category", [["activity", "activity 活动"], ["vitals", "vitals 体征"], ["body", "body 身体"], ["sleep", "sleep 睡眠"], ["lifestyle", "lifestyle 生活"], ["audio", "audio 声音"]], "");
      h += selectField("聚合 agg", "agg", [["sum", "sum 求和"], ["avg", "avg 平均"], ["min", "min 最小"], ["max", "max 最大"], ["count", "count 计数"], ["first", "first 首值"], ["last", "last 末值"]], "sum");
      h += selectField("分组 group", "group", [["day", "day 按日"], ["week", "week 按周"], ["month", "month 按月"], ["year", "year 按年"], ["weekday", "weekday 周几"], ["hour", "hour 小时"], ["metric", "metric 按指标"], ["source", "source 按来源"], ["province", "province 按省"], ["city", "city 按市"], ["district", "district 按区县"], ["none", "none 只给合计"]], "day");
      h += selectField("位置 loc", "loc", [["ok", "ok 已定位"], ["missing", "missing 未定位"], ["none", "none 无坐标"], ["no_footprint", "no_footprint 无足迹"]], "");
      h += field("来源 source", "source", "text", "", "留空=全部");
      h += field("数值下限 min_value", "min_value", "number", "");
      h += field("数值上限 max_value", "max_value", "number", "");
      h += selectField("多来源 dedupe", "dedupe", [["1", "1 同天只取一个来源（推荐）"], ["0", "0 全部来源累加"]], "1");
      h += selectField("排序 order", "order", [["value_desc", "值从大到小"], ["value_asc", "值从小到大"], ["desc", "key 降序"], ["asc", "key 升序"]], "");
      h += field("条数 limit", "limit", "number", "1000");
      h += field("偏移 offset", "offset", "number", "0");
    }
    if (["ph_ref_abnormal", "ph_ref_latest"].includes(qt)) {
      h += field("状态 status（逗号分隔；abnormal=全部异常）", "status", "text", qt === "ph_ref_abnormal" ? "abnormal" : "",
        "normal,high,low,borderline_high,borderline_low,unchecked");
    }
    if (qt === "ph_ref_timeline") h += selectField("趋势粒度 bucket", "bucket", [["day", "day"], ["week", "week"], ["month", "month"], ["year", "year"]], "day");
    if (qt === "ph_ref_series") {
      h += field("条数 limit", "limit", "number", "500");
      h += field("偏移 offset", "offset", "number", "0");
    }
    if (qt === "ph_ref_abnormal") {
      h += field("条数 limit", "limit", "number", "100");
      h += field("偏移 offset", "offset", "number", "0");
    }
    if (qt === "ph_ref_latest") h += selectField("只显示异常 abnormal_only", "abnormal_only", [["", "全部"], ["1", "只看异常"]], "");
    if (qt === "ph_ref_rank") {
      h += field("条数 limit", "limit", "number", "50");
      h += field("最少样本 min_total", "min_total", "number", "1");
    }
    if (qt === "ph_ref_streaks") h += field("条数 limit", "limit", "number", "50");
    if (qt === "ph_workout_stats") h += field("类型 type（可选）", "type", "text", "", "Running/Walking");
    if (qt === "ph_records") {
      h += selectField("位置 loc", "loc", [["ok", "ok 已定位"], ["missing", "missing 未定位"], ["none", "none 无坐标"], ["no_footprint", "no_footprint 无足迹"]], "");
      h += field("来源 source", "source", "text", "", "留空=全部");
      h += field("数值下限 min_value", "min_value", "number", "");
      h += field("数值上限 max_value", "max_value", "number", "");
      h += selectField("排序 order", "order", [["desc", "desc 时间倒序"], ["asc", "asc 时间正序"]], "desc");
      h += field("条数 limit", "limit", "number", "200");
      h += field("偏移 offset", "offset", "number", "0");
    }
    box.innerHTML = h || '<div class="hint" style="grid-column:1/-1">该查询不需要参数</div>';
    generateUrl(qt);
  }

  function onTypeChange(qt) {
    if (typeof apiHideAllParamRows === "function") apiHideAllParamRows();
    const cp = document.getElementById("apiCustomParamsRow");
    if (cp) cp.style.display = "none";
    let row = null;
    try {
      row = ensureRow();
    } catch (e) {
      row = document.getElementById("apiPhRow");
      console.error("[health] 参数区创建失败", e);
    }
    if (row) row.style.display = "block";
    // 无论参数渲染是否成功，地址都必须按当前类型刷新
    const build = () => {
      try { renderParams(qt); } catch (e) { console.error("[health] 参数渲染失败", e); }
      generateUrl(qt);
    };
    if (!state.users.length || !state.metrics.length) {
      Promise.all([
        state.users.length ? Promise.resolve() : loadUsers(),
        state.metrics.length ? Promise.resolve() : loadMetrics(),
      ]).then(build).catch(build);
    } else {
      build();
    }
  }

  function generateUrl(qt) {
    const box = document.getElementById("apiPhParamsBox");
    const qp = [];
    if (box) {
      box.querySelectorAll("[data-name]").forEach(el => {
        const k = el.getAttribute("data-name");
        const v = String(el.value || "").trim();
        if (k && v) qp.push(encodeURIComponent(k) + "=" + encodeURIComponent(v));
      });
    }
    let url = `${base()}${API}?type=${encodeURIComponent(qt)}`;
    if (qp.length) url += "&" + qp.join("&");
    if (key()) url += "&key=" + encodeURIComponent(key());
    const out = document.getElementById("apiUrlOutput");
    if (out) out.value = url;
    const hint = document.getElementById("apiPhHint");
    if (hint) hint.textContent = "返回统一 {success,type,data}；卡片可直接用这个地址。"
      + " from/to 支持 2026-12-08 或 2026-12-08 16:00:00（明细精确到秒）；"
      + " days=N = 截至 to（默认今天）的最近 N 天（显式 from 优先），例："
      + " type=ph_daily&metrics=steps,heart_rate&days=30 即最近 30 天多指标矩阵；"
      + " 趋势下钻用 type=ph_trend&metrics=weight&bucket=year&fill=1（年→月→日→时："
      + " 传 year / year+month / date，agg 可覆盖指标自身口径；"
      + " province/city/district 按地点过滤，睡眠暂不支持；"
      + " 每个点额外返回 province/city/district 与 locations[{province,city,district,samples}]"
      + "（该桶全部地点，按样本数倒序），前端可直接用，无需再请求地点接口）；"
      + " 城市分布用 type=ph_geo_summary（metric 留空 = 按样本数+经纬度，带 days/samples）；"
      + " 多城市/日期/类型汇总用 ph_geo_agg（group=region,date / region,metric），预设："
      + " ph_city_stats / ph_city_series / ph_city_rank / ph_city_matrix / ph_city_hours / ph_trips；"
      + " 原始明细也可用 type=ph_detail（与 ph_records 等价）。";
  }

  function injectHealthStyle() {
    if (document.getElementById("phHealthInlineStyle")) return;
    const st = document.createElement("style");
    st.id = "phHealthInlineStyle";
    st.textContent = [
      ".ph-detail-row>td{background:rgba(127,127,127,.07);border-top:1px solid var(--border);max-width:none!important;overflow:visible!important;white-space:normal!important;vertical-align:top;padding:10px 12px 10px 40px!important;position:relative}",
      ".ph-detail-row .ph-inline-form label{font-size:11px}",
      ".ph-detail-row .ph-inline-form{display:block;width:100%;min-width:0;max-width:none;box-sizing:border-box}",
      ".ph-detail-row .form-row{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:flex-end}",
      ".ph-detail-row .form-row>div,.ph-detail-row .form-row>label{display:flex;flex-direction:column;gap:3px;min-width:0;flex:0 1 auto}",
      ".ph-detail-row input:not([type=checkbox]):not([type=color]),.ph-detail-row select,.ph-detail-row textarea{min-width:0!important;max-width:100%;box-sizing:border-box;background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:6px;padding:5px 8px;font-size:12px}",
      ".ph-detail-row input[type=color]{min-width:0;padding:0}",
      "#phMetricForm .ph-msec{margin-bottom:14px}",
      "#phMetricForm .ph-msec-title{display:flex;align-items:center;gap:8px;margin:0 0 8px;font-size:13px;font-weight:600;color:var(--accent)}",
      "#phMetricForm .ph-mgrid{display:grid;gap:10px 12px;align-items:end}",
      "#phMetricForm .ph-mgrid-basic{grid-template-columns:1.15fr 1.15fr .75fr .9fr}",
      "#phMetricForm .ph-mgrid-opts{grid-template-columns:1fr .55fr 1.2fr 72px auto;margin-top:10px}",
      "#phMetricForm .ph-mfield{min-width:0;display:flex;flex-direction:column;gap:4px}",
      "#phMetricForm .ph-mfield>label{font-size:12px;color:var(--text2);margin:0;line-height:1.2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
      "#phMetricForm .ph-mfield input:not([type=checkbox]):not([type=color]),#phMetricForm .ph-mfield select{width:100%;min-width:0!important;min-height:34px;box-sizing:border-box;background:var(--input-bg,#0d1117);color:var(--text);border:1px solid var(--border);border-radius:6px;padding:6px 9px;font-size:13px;line-height:1.2}",
      "#phMetricForm .ph-mfield input:not([type=checkbox]):not([type=color]):focus,#phMetricForm .ph-mfield select:focus{outline:2px solid var(--accent);border-color:var(--accent)}",
      "#phMetricForm .ph-mfield input:disabled{opacity:.65;cursor:not-allowed}",
      "#phMetricForm .ph-mfield input[type=color]{width:100%;min-width:0;height:34px;box-sizing:border-box;padding:2px 3px;background:var(--input-bg,#0d1117);border:1px solid var(--border);border-radius:6px;cursor:pointer}",
      "#phMetricForm .ph-mchecks{display:flex;align-items:center;gap:12px;min-height:34px;white-space:nowrap;padding-bottom:1px}",
      "#phMetricForm .ph-mchecks label{display:inline-flex;align-items:center;gap:5px;font-size:12px;color:var(--text);cursor:pointer;margin:0}",
      "#phMetricForm .ph-mchecks input[type=checkbox]{width:14px;height:14px;margin:0;accent-color:var(--accent);flex:none}",
      "#phMetricForm .ph-matrix-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:4px}",
      "#phMetricForm .ph-matrix-head b{font-size:13px;font-weight:600;color:var(--accent)}",
      "#phMetricForm .ph-maddref{font-size:11px!important;padding:3px 9px!important}",
      "#phMetricForm .ph-matrix-hint{font-size:11px;color:var(--text2);line-height:1.55;margin:0 0 8px}",
      "#phMetricForm #phRefRows{display:flex;flex-direction:column;gap:8px;max-height:38vh;overflow:auto;padding-right:2px}",
      "#phMetricForm .ph-mref-row{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:8px;align-items:end;padding:10px;border:1px solid var(--border);border-radius:8px;background:rgba(127,127,127,.05)}",
      "#phMetricForm .ph-mref-row .ph-mfield>label{font-size:11px}",
      "#phMetricForm .ph-mref-row .ph-mfield input:not([type=color]),#phMetricForm .ph-mref-row .ph-mfield select{min-height:30px;padding:4px 7px;font-size:12px}",
      "#phMetricForm .ph-mref-row .ph-c2{grid-column:span 2}",
      "#phMetricForm .ph-mref-row .ph-c3{grid-column:span 3}",
      "#phMetricForm .ph-mref-row .ph-c1{grid-column:span 1}",
      "#phMetricForm .ph-mref-del{height:30px;padding:0 4px!important;display:inline-flex;align-items:center;justify-content:center;font-size:11px!important;white-space:nowrap}",
      "#phMetricForm .ph-mfoot{display:flex;justify-content:flex-end;align-items:center;gap:8px;margin-top:4px;padding-top:12px;border-top:1px solid var(--border)}",
      "@media (max-width:760px){#phMetricForm .ph-mgrid-basic{grid-template-columns:1fr 1fr}#phMetricForm .ph-mgrid-opts{grid-template-columns:1fr 1fr}#phMetricForm .ph-mref-row{grid-template-columns:repeat(6,minmax(0,1fr))}#phMetricForm .ph-mref-row .ph-c2{grid-column:span 2}#phMetricForm .ph-mref-row .ph-c3{grid-column:span 3}#phMetricForm .ph-mref-row .ph-c1{grid-column:span 1}}",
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

  // 🛠 数据维护：弹窗展示（年龄回填 / 状态重算）
  function toggleMaint(show) {
    const sec = document.getElementById("phMaintSection");
    const btn = document.getElementById("phMaintToggle");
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

  async function mount() {
    const panel = document.getElementById("sub-health");
    if (!panel) return;
    injectHealthStyle();
    if (!state.mounted) {
      panel.innerHTML = panelHTML();
      state.mounted = true;
    }
    try {
      await ensurePageKey();
      await loadUsers();
      await loadMetrics();
    } catch (e) {
      toast("个人健康加载失败：" + e, false);
    }
  }

  window.HealthUI = {
    mount, onTypeChange, generateUrl,
    saveUser, startCreate, resetForm, editUser, selectUser, copyUrl, copyToken, copyText, rotateToken, deleteUser, testPost,
    saveNewUser, cancelNewUser, toggleAutoGeo,
    editMetric, startMetricCreate, closeMetricForm, addRefRow, saveMetric, saveMetricRefs, deleteMetric,
    rebuildStatus, maintainAges, toggleMaint, toggleMetrics, showSources, onSourceModeChange, saveSource, deleteSource, editSource, cancelSourceEdit,
    loadReplaceRules, saveReplaceRules, restoreReplace,
    rebuild, dedupe,
  };

  // 页面加载后仅准备参数区（查询类型由 api_catalog.py 统一提供）
  function boot() {
    ensureRow();
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    setTimeout(boot, 0);
  }
})();
