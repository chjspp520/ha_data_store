/*!
 * 一生足迹 —— Home Assistant 前端悬浮窗模块
 *
 * 通过 homeassistant.components.frontend.add_extra_js_url 注入到 HA 前端。
 *
 * 设备页「访问」的链接形如：
 *   http://<HA>:8123/api/ha_data_store/db_viewer?fp_map_only=1
 * 本模块拦截这类链接的点击（ha-button 的 <a> 在 Shadow DOM 里，用 composedPath 穿透），
 * 阻止整页跳转，改为在 HA 页面内弹出可拖动 / 可缩放的 iframe 悬浮窗，
 * 窗内只显示轨迹地图（页面带 fp_map_only=1 时隐藏 db_viewer 的其余部分）。
 *
 * 纯原生 JS，不依赖 HA 前端任何内部实现。
 */
(() => {
  "use strict";

  const HOST_ID = "hds-fp-float-host";
  const WINDOW_ID = "hds-fp-float-window";
  const TITLE = "一生足迹 · 轨迹地图";

  const CSS = `
    #${WINDOW_ID} {
      position: fixed;
      z-index: 1;
      display: none;
      flex-direction: column;
      min-width: 360px;
      min-height: 300px;
      background: #11151c;
      border: 1px solid #2f3c4e;
      border-radius: 12px;
      box-shadow: 0 14px 48px rgba(0, 0, 0, .55);
      overflow: hidden;
      resize: both;
      pointer-events: auto;
    }
    #${WINDOW_ID}.show { display: flex; }
    #${WINDOW_ID}.fp-flash { animation: fp-pop .32s ease; }
    @keyframes fp-pop {
      0% { transform: scale(.97); }
      60% { transform: scale(1.012); }
      100% { transform: scale(1); }
    }
    #${WINDOW_ID} .fp-head {
      display: flex;
      align-items: center;
      gap: 8px;
      height: 42px;
      padding: 0 10px;
      background: #1b222d;
      border-bottom: 1px solid #2f3c4e;
      cursor: move;
      touch-action: none;
      color: #e7edf5;
      flex: 0 0 auto;
      user-select: none;
    }
    #${WINDOW_ID} .fp-grip { color: #6b7787; font-size: 14px; letter-spacing: -2px; }
    #${WINDOW_ID} .fp-title { font-size: 13.5px; font-weight: 600; white-space: nowrap;
      overflow: hidden; text-overflow: ellipsis; }
    #${WINDOW_ID} .fp-spacer { flex: 1; }
    #${WINDOW_ID} .fp-btn {
      appearance: none;
      border: 1px solid #2f3c4e;
      background: #202a38;
      color: #e7edf5;
      border-radius: 7px;
      width: 30px;
      height: 28px;
      font-size: 15px;
      line-height: 1;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      text-decoration: none;
      padding: 0;
    }
    #${WINDOW_ID} .fp-btn:hover { background: #2a3646; border-color: #2f9bff; }
    #${WINDOW_ID} .fp-x:hover { background: #5a2327; border-color: #f0564a; }
    #${WINDOW_ID} .fp-body { flex: 1 1 auto; position: relative; background: #0b1220; }
    #${WINDOW_ID} .fp-body iframe { position: absolute; inset: 0; width: 100%; height: 100%;
      border: 0; background: #0b1220; }
  `;

  // 设备页的「访问」渲染为 <ha-button href>，其内部 <a> 在 Shadow DOM 中，
  // 普通 closest("a") 穿不过 shadow 边界，必须走 composedPath()。
  function linkFromEvent(e) {
    let path = null;
    try { path = typeof e.composedPath === "function" ? e.composedPath() : null; }
    catch (_) { path = null; }
    if (!path || !path.length) {
      path = [];
      let n = e.target;
      while (n) {
        path.push(n);
        const root = n.getRootNode ? n.getRootNode() : null;
        n = n.parentNode || (root && root.host) || null;
      }
    }
    for (const node of path) {
      if (!node || node.nodeType !== 1) { continue; }
      let href = null;
      if (node.tagName === "A") { href = node.href; }
      if (!href && typeof node.getAttribute === "function") {
        href = node.getAttribute("href");
      }
      if (href) { return href; }
    }
    return null;
  }

  function buildShell() {
    let host = document.getElementById(HOST_ID);
    if (!host) {
      host = document.createElement("div");
      host.id = HOST_ID;
      document.body.appendChild(host);
    }
    if (!document.getElementById("hds-fp-float-style")) {
      const style = document.createElement("style");
      style.id = "hds-fp-float-style";
      style.textContent = CSS;
      document.head.appendChild(style);
    }
    let win = document.getElementById(WINDOW_ID);
    if (!win) {
      win = document.createElement("div");
      win.id = WINDOW_ID;
      win.innerHTML =
        '<div class="fp-head">' +
          '<span class="fp-grip">⣿</span>' +
          '<span class="fp-title">' + TITLE + "</span>" +
          '<span class="fp-spacer"></span>' +
          '<button class="fp-btn fp-reload" type="button" title="刷新">↻</button>' +
          '<button class="fp-btn fp-x" type="button" title="关闭">✕</button>' +
        "</div>" +
        '<div class="fp-body"><iframe title="' + TITLE + '"></iframe></div>';
      host.appendChild(win);

      const body = win.querySelector(".fp-body");
      const iframe = win.querySelector("iframe");
      win.querySelector(".fp-x").addEventListener("click", closeFloat);
      win.querySelector(".fp-reload").addEventListener("click", () => {
        try { iframe.contentWindow.location.reload(); }
        catch (_) { iframe.src = iframe.src; }
      });
      enableDrag(win, win.querySelector(".fp-head"));
      iframe.addEventListener("load", () => { iframe.style.opacity = "1"; });
    }
    return win;
  }

  function enableDrag(win, head) {
    let dragging = false;
    let startX = 0;
    let startY = 0;
    let origLeft = 0;
    let origTop = 0;
    head.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) { return; }
      if (e.target && e.target.closest && e.target.closest("button")) { return; }
      dragging = true;
      const rect = win.getBoundingClientRect();
      win.style.left = rect.left + "px";
      win.style.top = rect.top + "px";
      win.style.right = "auto";
      win.style.bottom = "auto";
      startX = e.clientX;
      startY = e.clientY;
      origLeft = rect.left;
      origTop = rect.top;
      try { head.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
      e.preventDefault();
    });
    head.addEventListener("pointermove", (e) => {
      if (!dragging) { return; }
      const nextLeft = origLeft + (e.clientX - startX);
      const nextTop = origTop + (e.clientY - startY);
      const maxLeft = Math.max(0, window.innerWidth - win.offsetWidth);
      const maxTop = Math.max(0, window.innerHeight - win.offsetHeight);
      win.style.left = Math.min(Math.max(0, nextLeft), maxLeft) + "px";
      win.style.top = Math.min(Math.max(0, nextTop), maxTop) + "px";
    });
    const stop = () => { dragging = false; };
    head.addEventListener("pointerup", stop);
    head.addEventListener("pointercancel", stop);
  }

  function openFloat(url) {
    const win = buildShell();
    const iframe = win.querySelector("iframe");
    iframe.src = url;
    if (!win.classList.contains("show")) {
      const w = Math.min(1120, Math.max(480, window.innerWidth - 80));
      const h = Math.min(760, Math.max(360, window.innerHeight - 120));
      win.style.width = w + "px";
      win.style.height = h + "px";
      win.style.left = Math.max(12, Math.round((window.innerWidth - w) / 2)) + "px";
      win.style.top = Math.max(12, Math.round((window.innerHeight - h) / 2)) + "px";
      win.classList.add("show");
    }
    win.classList.remove("fp-flash");
    void win.offsetWidth;
    win.classList.add("fp-flash");
  }

  function closeFloat() {
    const win = document.getElementById(WINDOW_ID);
    if (!win) { return; }
    win.classList.remove("show");
    const iframe = win.querySelector("iframe");
    if (iframe) { iframe.src = "about:blank"; }
  }

  document.addEventListener("click", (e) => {
    const href = linkFromEvent(e);
    if (!href) { return; }
    let u;
    try { u = new URL(href, location.href); } catch (_) { return; }
    // 只拦截「足迹地图」入口（带 fp_map_only=1 的 db_viewer 链接）
    if (!u.pathname.endsWith("/api/ha_data_store/db_viewer")) { return; }
    if (!u.searchParams.has("fp_map_only")) { return; }
    try {
      e.preventDefault();
      e.stopPropagation();
      if (e.stopImmediatePropagation) { e.stopImmediatePropagation(); }
    } catch (_) { /* ignore */ }
    // host 一律用浏览器当前地址栏（端口映射 / 反代 / 换 IP 后设备链接里的 host 可能不可达）
    openFloat(new URL(u.pathname + u.search, window.location.origin).href);
  }, true);

  // 窗内页面（db_viewer 的 fp_map_only 模式）点「关闭」→ 通知父页面收起悬浮窗
  window.addEventListener("message", (ev) => {
    if (ev && ev.data && ev.data.type === "hds-fp-map-close") { closeFloat(); }
  });

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { closeFloat(); }
  });
})();
