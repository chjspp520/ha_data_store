// ============================================================
// db_viewer_init.js：最后加载（所有功能脚本定义完成后执行初始化与全局包装）
// ============================================================

initAutoDaysWrap();

// ==============================
//  初始化
// ==============================
const origSwitchTabAuto = switchTab;
switchTab = function(name) {
  origSwitchTabAuto(name);
  // 首次进入「数据库浏览」时懒加载表列表（替代首屏无条件 initDbViewer）
  if (name === 'db' && typeof initDbViewer === 'function' && (!allTables || !allTables.length)) initDbViewer();
  if (name === 'automation' && !autoTabVisited) {
    autoTabVisited = true;
    loadAutomations(1);
  }
};

// initDbViewer 改为进入「数据库浏览」tab 时懒加载，避免首屏多打一次 /db_viewer/data
loadMonitor();


// ============================================================
// 通用 gzip 开关（#apiGzip）
// ------------------------------------------------------------
// 为什么是「包装 generateApiUrl」而不是在每个分支里 push 参数：
//   generateApiUrl 有 30+ 个 if/else 分支，每个分支各自直接写 apiUrlOutput，
//   逐处注入必然漏（历史上每加一个接口都要在各分支补 fpush 才维持得住）。
//   这里在函数出口统一处理：所有接口（含以后新增的）自动继承，一处生效。
// 必须在 generateApiUrl 定义之后执行（本脚本块位于文档末尾）。
// ============================================================
(function () {
  if (typeof generateApiUrl !== 'function') return;
  const _apiUrlBase = generateApiUrl;
  generateApiUrl = function () {
    _apiUrlBase.apply(this, arguments);
    try {
      const out = document.getElementById('apiUrlOutput');
      const gz = document.getElementById('apiGzip');
      if (!out || !gz || !out.value) return;
      if (gz.checked) return;                        // 默认勾选 = 保持原 URL（浏览器自动 gzip）
      if (/[?&]compress=/.test(out.value)) return;   // 防重复注入
      out.value += (out.value.indexOf('?') === -1 ? '?' : '&') + 'compress=0';
    } catch (e) { /* 兜底：开关异常绝不能影响 URL 生成 */ }
  };
})();
