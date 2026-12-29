# db_viewer 模块复用指南

> 位置：`y:\custom_components\ha_data_store\db_viewer\REUSE_GUIDE.md`
> 用途：新增功能 / 新接口 / 新子模块时，优先复用哪些现成能力，避免重复造轮子与踩已知坑。
> 最近校订：2026-12-27（模块化拆分 + 前端 JS 拆分到 `db_viewer/js/` 后更新）

---

## 一、当前结构

| 文件 | 职责 |
|---|---|
| `db_viewer/index.html` | **唯一 HTML 入口**（`features/db_viewer/api.py` 的 `_load_db_viewer_html()` / `DBViewerView` 读取；第 4 行空 `<script></script>` 为 API Key 注入锚点） |
| `db_viewer/db_viewer.css` | 全站样式（`DbViewerCssView`，`/api/ha_data_store/db_viewer_static/db_viewer.css`） |
| `db_viewer/js/db_viewer.js` | 前端核心：API Key/版本、`HdsRequest`/`HdsBoot`、`HdsDialog`、`getPageKey`/`withPageKey`、Tab 基础、DOMContentLoaded |
| `db_viewer/js/db_viewer_db.js` | 数据库浏览/字段管理/SQL 执行/导入导出/表渲染与批量计算/新建表；含 `escHtml/escAttr/escJsAttr` |
| `db_viewer/js/db_viewer_monitor.js` | 日志查看/实体监控/定时精灵/实体编组/日积月累/实体管理/指标管理/通讯数据/信息中心/近期设备/历史今日；含 `showToast`、`switchSubTab` |
| `db_viewer/js/db_viewer_config.js` | 设备/传感器/属性配置界面、属性提取实体映射、导出/文件源/API 源配置；含 `switchSubTab` 扩展包装 |
| `db_viewer/js/db_viewer_devices.js` | 数据备份、实体→网络推送、扫地机、桥接、虚拟设备、辅助元素、用电计量、媒体播放列表、小爱、打印机、事件存储 |
| `db_viewer/js/db_viewer_api.js` | API 地址生成器与全部查询类型参数/URL 生成（`generateApiUrl`、`API_HANDLERS` 等） |
| `db_viewer/js/db_viewer_security.js` | API Key、2FA/改密/找回密码、安全设置、通知渠道、通知附件信任目录 |
| `db_viewer/js/db_viewer_admin.js` | 权限矩阵/可信 CIDR/Key 授权、简单自动化管理；含 `switchTab` 包装 |
| `db_viewer/js/db_viewer_query_tools.js` | 查询构造器 v2、接口管理（ext） |
| `db_viewer/js/db_viewer_comm_bill.js` | 个人账单参数区、通讯回填辅助 |
| `db_viewer/js/db_viewer_footprint.js` | 一生足迹配置/查询、轨迹地图、地铁补全 |
| `db_viewer/js/db_viewer_init.js` | 末位初始化：`initAutoDaysWrap()`、`switchTab` 最终包装、`loadMonitor()`、gzip 开关包装 |
| `features/api_catalog/api_catalog.py` | **唯一接口目录源**：静态接口分组 + 动态自定义路由/ext 接口 + 独立路径元数据 `API_ROUTE_META` + `generator` 过滤标记 + 路由自检 |
| `core/security/permissions.py` | 权限策略：内置开关、可信 CIDR、Key × 接口明细授权、按组/仅读折算、请求鉴权 |
| `features/api_bootstrap/api_bootstrap.py` | 首屏聚合 + 监控聚合 + 静态资源路由（`DbViewerBootstrapView` / `DbViewerMonitorBundleView` / 静态资源 View） |
| `features/db_viewer/api.py` | 数据库浏览页（`DBViewerView`、`_load_db_viewer_html`、数据/更新/SQL/建表改表清空/维护视图） |
| `features/api_access/api.py` | API Key/权限矩阵/自定义路由/查询构造器试运行/接口管理（ext）视图 |
| `features/account_security/api.py` | 登录/2FA/改密/忘记密码/安全设置/通知渠道视图 |
| `core/api_base.py` | `_BaseDBView` 基类、鉴权/开关/异常包装与公共工具 |
| `core/security/credentials.py`、`http_auth.py` | 管理口令校验、失败阶梯/锁定、解锁令牌、HTTP 认证辅助 |
| `tests/test_security_frontend.py` | 仓库内前端安全静态回归（汇总检查 `db_viewer/js/*.js`） |

**加载顺序**（`db_viewer/index.html` 底部，顺序不可随意调换）：
```
第 4 行 <script></script>          ← 后端 API Key 注入锚点（features/db_viewer/api.py，按第一个 <script> 后插入）
db_viewer/js/db_viewer.js
db_viewer/js/db_viewer_db.js
db_viewer/js/db_viewer_monitor.js
db_viewer/js/db_viewer_config.js
db_viewer/js/db_viewer_devices.js
db_viewer/js/db_viewer_api.js
db_viewer/js/db_viewer_security.js
db_viewer/js/db_viewer_admin.js
db_viewer/js/db_viewer_query_tools.js
db_viewer/js/db_viewer_comm_bill.js
db_viewer/js/db_viewer_footprint.js
db_viewer/js/db_viewer_init.js   ← 必须最后（执行初始化、包装 switchTab/generateApiUrl）
ph/ui.js                          ← 依赖 HdsBoot / HdsRequest，必须在全部 db_viewer 脚本之后
billhub/ui.js                     ← 依赖 HdsBoot / HdsRequest
```
静态资源版本号 `__HDS_ASSET_VER__` 由 `features/db_viewer/api.py` 的 `DBViewerView.get()` 统计 `db_viewer/` 下全部 `.js`/`.css`（含 `js/` 子目录）的 `mtime_ns` 与文件数生成；带 `?v=` 时静态路由返回 `immutable` 强缓存，改任意 JS/CSS 即换 URL。页面本身强制不缓存，改 HTML 刷新即生效。

静态资源路由（`features/api_bootstrap/api_bootstrap.py`）：
- CSS：`GET /api/ha_data_store/db_viewer_static/db_viewer.css`（`DbViewerCssView`）
- JS：`GET /api/ha_data_store/db_viewer_static/js/{filename}`（`DbViewerJsAssetView`，只允许 `db_viewer/js/` 下 `[A-Za-z0-9_]+.(js|css)` 文件名）
- 兼容旧地址：`/api/ha_data_store/db_viewer_static/db_viewer.js` 与旧 `/db_viewer_static/{filename}`（JS 自动回退 `js/` 子目录）

---

## 二、可复用的前端能力

### 1. 统一数据请求层 `HdsRequest`（所有 `fetch` 的网关）
定义在 `db_viewer/js/db_viewer.js` 开头的 `__HDS_FETCH_WRAP__` IIFE，替换了 `window.fetch`：
- **自动带 API Key**（`getPageKey()`，优先 `Authorization: Bearer`，同源 `/api/ha_data_store/`）
- **在途合并**：同一 GET 正在进行中时复用同一个请求，各自拿独立 `Response.clone()`
- **短时缓存**：GET 成功响应缓存 5 秒（仅缓存 `resp.ok`）
- **写操作自动清缓存**：非 GET 发起时清空 GET 缓存
- **调试/绕过**：URL 带 `noCache=1` 或 `init.cache === 'no-store'` 跳过缓存
- **API**：`HdsRequest.clear()` 手动清空、`HdsRequest.stats` 查看 `{cache, inflight}`

**新增代码直接写 `fetch(...)` 即可，不要另造请求包装，也不要绕过 `window.fetch`。**

### 2. 首屏聚合缓存 `HdsBoot`
- `HdsBoot.load(path, tag)`：聚合请求（同 path 复用 in-flight Promise）
- `HdsBoot.fetchJSON(url)`：与 `fetch(url).then(r=>r.json())` 结构等价；
  命中 `HdsBoot.MAP`（URL→字段）或 `ph_status&person=` 动态字典时直接返回缓存，否则等待进行中的聚合请求后再回退 `fetch`。
- 新增首屏数据时：**后端加到 `features/api_bootstrap/api_bootstrap.py` 的 `BOOTSTRAP_FIELDS` / `MONITOR_FIELDS`，前端加 `HdsBoot.MAP`**，再把对应 `fetch` 换成 `HdsBoot.fetchJSON`，保留原接口 fallback。

### 3. 统一接口目录驱动的级联面板
- `loadApiCatalog()` 启动拉取 `/api/ha_data_store/api_catalog` 存入 `window.__HDS_API_CATALOG__`，
  **权限矩阵与地址生成器 cascader 共用这一份目录**（含组、接口、分段标题 `API_ITEM_SECTIONS`、`method/path/access/generator`）。
- `generator: false` 表示独立路径上传 / token 接口：cascader 中照样展示（带 `POST` 标签与「独立路径 / 上传接口」分隔），
  但点击只弹出 method + URL 说明，不会写进 `#apiQueryType` 生成错误的 `?type=` 地址；`syncApiQueryTypeFromCatalog()` 也只补 `generator: true` 的 option。
- `#apiQueryType` 保留为**兼容值容器**（`onApiQueryPick` / `onApiTypeChange` / `generateApiUrl` 读它的 `.value`），
  `syncApiQueryTypeFromCatalog()` 只补齐缺失 option，**不删原有分隔行**；
  回填期间用 `window.__HDS_CATALOG_SYNCING__` 抑制 MutationObserver 递归。
- `API_CASCADER_KEY_ORDER` 按显式 group key 排左栏（不再依赖 optgroup 序号）；
  `API_CAT_ICONS` 仅作图标兜底，`API_CASCADER_SECTIONS` 仅作动态接口分段兜底；
  `API_CASCADER_MERGES` 仅作目录未就绪时的 DOM 兜底。
- 个人健康查询类型与分段标题已迁入 `features/api_catalog/api_catalog.py`，`features/health/static/health.js` 不再重复注入 `optgroup`。

### 4. 查询类型分派注册表 `API_HANDLERS`（`db_viewer/js/db_viewer_api.js`）
```js
const API_HANDLERS = {
  url:  { 'ph_': _apiUrl_ph, 'file_': _apiUrl_file, ... },   // generateApiUrl
  type: { 'ph_': _apiType_ph, 'file_': _apiType_file, ... }, // onApiTypeChange
};
```
**新增这类接口**：写独立 handler 并注册，不要再往 `generateApiUrl` / `onApiTypeChange` 的 if 链里加分支；
handler 必须自包含（有 `return`）且调用 `apiHideAllParamRows()`。

### 5. 通用 UI / 工具函数（均为全局函数，按加载顺序可用）
| 函数 | 用途/位置 |
|---|---|
| `apiHideAllParamRows()` | 隐藏全部专属参数块（新增参数块必须把对应 row id 加进它的清单，位于 `db_viewer_api.js`） |
| `escHtml()` / `escAttr()` / `escJsAttr()` | HTML/属性/内联 JS 转义（定义在 `db_viewer_db.js`；所有 innerHTML 拼接必须使用） |
| `showToast(msg, ok)` / `HdsDialog.alert/confirm/prompt` | 提示与弹窗（`showToast` 在 `db_viewer_monitor.js`；`HdsDialog` 在核心 `db_viewer.js`） |
| `withPageKey(url)` / `getPageKey()` | 下载链接 / `window.open` 补 key（核心） |
| `setSubTabBadge(key, n)` | 子标签角标 |
| `dsFetchJSON(url)` / `egFetchJSON(url, opts)` | 已接入 `HdsBoot.fetchJSON` 的模块级包装 |
| `toggleCreateSection(...)` | 通用「展开/收起新建区 + 滚动 + 聚焦」 |

---

## 三、可复用的后端能力

| 能力 | 位置 | 说明 |
|---|---|---|
| `_BaseDBView` | `core/api_base.py` | 自动套鉴权/异常包装、压缩、开关检查；新 View 一律继承它并声明 `perm_group` |
| `REGISTERED_VIEW_URLS` / `audit_route_catalog()` | `core/api_base.py` / `features/api_catalog/api_catalog.py` | 视图注册时自动收集 `url`，启动时自检目录路径是否仍存在 |
| `api_catalog` | `features/api_catalog/api_catalog.py` | **唯一接口目录**：`API_GROUPS`、`API_ROUTE_META`、`API_WRITE_VALUES`、`get_api_catalog(db_path)`、`api_key_by_route(method, path)`、`is_write_item()`、`audit_route_catalog()` |
| `permissions` | `core/security/permissions.py` | `evaluate()`、`is_api_allowed()`（受限 Key fail-closed，`?type` 仅对 `_TYPE_DRIVEN_PATHS` 生效）、`set_key_api_groups()`、`set_key_apis()`、`is_key_read_only()`、`is_key_switch_on()` |
| `DbViewerBootstrapView` | `features/api_bootstrap/api_bootstrap.py` | `GET /db_viewer/bootstrap`，首屏元数据聚合 |
| `DbViewerMonitorBundleView` | `features/api_bootstrap/api_bootstrap.py` | `GET /db_viewer/monitor_bundle`，监控页分区数据聚合 |
| `_BOOT_CACHE` | `features/api_bootstrap/api_bootstrap.py` | 短时缓存，缓存键含 db + `-wal` 指纹，WAL 写入自动失效 |
| `_DbViewerStaticBase` | `features/api_bootstrap/api_bootstrap.py` | 静态资源 View 模板；`DbViewerCssView`（CSS）、`DbViewerJsAssetView`（`/db_viewer_static/js/{filename}`）、`DbViewerAssetView`/`DbViewerJsView`（旧路径兼容） |
| `register_api_views(hass, db_path)` | `features/api_bootstrap/api_bootstrap.py` | 独立模块注册入口；根 `__init__.py` 的 `_register_api_views` 调用 |
| 管理/认证/权限视图 | `features/api_access/api.py`、`features/account_security/api.py` | 权限矩阵、API Key、安全设置、登录/2FA/改密等视图 |
| 数据库浏览/页面 | `features/db_viewer/api.py` | `DBViewerView`（页面壳、API Key 注入、静态资源版本号）、数据/SQL/维护视图 |

---

## 四、以后新增 API 的标准方法（必读）

按接口形态选路线，**所有路线都要保证「接口目录 ↔ 权限矩阵 ↔ 实际鉴权」三者一致**。

### 路线 A：免重启查询 / 聚合接口（首选，不用改 .py）
适合：纯查询、聚合定义类接口。
1. 在管理页「API工具 → 🧩 接口管理（新接口）」新增，定义存 `api_endpoints` 表（`name/title/description/query_def/enabled/max_rows`）。
2. 通过固定通配路由 `GET|POST /api/ha_data_store/ext/{name}` 运行时加载执行，query_def 复用查询构造器 v2（`features/query/query_builder.py` 的 `_bv2_validate` / `_bv2_execute`）。
3. 管理接口：`/ext_manage`、`/ext_manage/delete`、`/ext_manage/test`（在 `features/api_access/api.py`）。
4. 无需重启 HA，自动并入 `features/api_catalog/api_catalog.py` 的 ext 分组，权限矩阵可见可勾选。
5. 鉴权复用 `_check_api_enabled` 与 `_check_db_edit_enabled`，**不新增开关**。

> 边界：仅「查询/聚合定义类」免重启；新增后端计算逻辑、自定义 URL、非 JSON 响应、定时器/事件订阅、新增实体，走路线 B 或 C（需重启 HA）。

### 路线 B：查询类型接口（出现在「API 地址生成器」下拉 + 权限矩阵）
适合：走 `?type=xxx` 分发的查询或提交接口，或仅需挂到现有分组的扩展。
1. `features/api_catalog/api_catalog.py` → `API_GROUPS` 对应分组追加 `('type_value', '说明文字')`；写入类接口在说明里带 `（POST）` 或把键加入 `API_WRITE_VALUES`，这样「仅读」授权会自动排除它。未登记进 `API_ROUTE_META` 的项自动 `generator: true`，同时出现在地址生成器与权限矩阵中。
2. 后端在对应业务域实现 `type_value` 分发（优先复用该模块已有纯函数，不要改 `http_api.py` 的现有 View；`features/query/queries.py` 的 `QueryView` 通过各域 `queries.py` Mixin 组合）。
3. 前端「API 地址生成器」按类型补参数块：新增 `apiXxxRow` → 加进 `apiHideAllParamRows()` 清单；若需要自定义 URL / 参数联动，写独立 handler 并注册到 `db_viewer_api.js` 的 `API_HANDLERS.url` / `API_HANDLERS.type`。
4. 权限：`is_api_allowed()` 自动按 `?type=`（仅 `_TYPE_DRIVEN_PATHS`）或方法+路径校验 `perm_key_apis`，无需额外改动。

### 路线 C：独立路径业务 View（上传 / POST / 特殊 URL）
适合：如 `/api/ha_data_store/xxx/ingest/{token}`、`/api/ha_data_store/health/add` 这类不走 `?type=` 的接口。**最容易漏登记目录，务必按清单逐项做**。
1. 后端：继承 `_BaseDBView`，声明 `url` / `name` / `perm_group`；若 token 本身就是凭证（如推送读 URL），设 `auth_public = True` 并自行校验 token；否则自动受 `_check_request_auth` 统一鉴权。
2. 在对应 `features/<域>/api.py` 的 `register_api_views(hass, db_path)` 注册，根 `__init__.py` 的 `_register_api_views` 调用（参考 `features/api_bootstrap/api_bootstrap.py`、`features/comm/comm_post.py`、`features/health/api.py`）。
3. **登记目录（三步不可少）**：
   - `features/api_catalog/api_catalog.py` → `API_GROUPS` 对应组（或新建组）追加 `('my:api', '说明')`；
   - `API_ROUTE_META['my:api'] = {'method': 'POST', 'path': '/api/ha_data_store/xxx', 'access': 'write'}`（支持 `{token}` 路径模板，`access` 取 `read` / `write`；登记后自动 `generator: false`，进权限矩阵、在 cascader 中以 `POST` 标签展示但不生成 `?type=` 地址）；
   - 启动自检 `audit_route_catalog(REGISTERED_VIEW_URLS, _LOGGER)` 校验目录路径是否真实注册。
4. 权限自动生效：`is_api_allowed()` 在无 `?type=` 时按 `method + path` 经 `api_key_by_route()` 反查目录键，再校验 `perm_key_apis`；**受限 Key 对未登记路径 fail-closed 拒绝**（所以必须登记）。
5. 前端调用：直接 `fetch(...)` 走 `HdsRequest`；若是首屏数据，再按 `HdsBoot` 规则加聚合字段。

### 路线 D：权限 / 管理类后端逻辑
认证、2FA、熔断、CIDR、Key 管理、接口目录与授权动作等管理面逻辑集中在：
- `features/api_access/api.py`（`AdminPermissionsView` / `ApiKeyView` / `ApiSettingsView` 等）；
- `features/account_security/api.py`（登录/2FA/改密/找回/安全设置等）；
- `core/security/permissions.py`、`core/security/credentials.py`、`core/security/auth_code.py`、`core/security/http_auth.py`；
- `features/api_catalog/api_catalog.py`。
改动时同步更新 `db_viewer/js/` 对应脚本与 `tests/test_security_frontend.py` / `tests/test_security_*.py` 断言，并**先备份**。

### 权限矩阵联动速查（改目录/授权时对照）
| 环节 | 位置 | 说明 |
|---|---|---|
| 唯一目录源 | `features/api_catalog/api_catalog.py` `API_GROUPS` / `API_ROUTE_META` | 矩阵行、地址生成器、鉴权反查都取自这里 |
| 存储 | `core/security/permissions.py` `perm_key_apis` | 存**具体接口键**列表；`None` = 全量不限制 |
| 组勾选 / 明细勾选 | `/admin/permissions` POST `set_key_api_groups` / `set_key_api_items` | 组勾选展开组内全部键；明细保存写具体键；`read_only` 排除 `access=write` |
| 回显 | `/admin/permissions` GET | `key_apis`（明细）、`key_api_groups`（折算组）、`key_read_only`、`api_catalog` |
| 请求鉴权 | `core/security/permissions.py:is_api_allowed()` | `?type/query_type/q`（仅 `_TYPE_DRIVEN_PATHS`）或 `method + path` 反查；受限 Key 未登记路径拒绝 |
| 每枚 Key 总闸 | `is_key_switch_on()` + `key_effects` | 开关关闭返回 403 或 204，作用于该 Key 全部授权 |

---

## 五、新增模块标准清单

1. **后端**：按第四节选路线 → 继承 `core/api_base.py:_BaseDBView` → 定义 `url` / `name` / `perm_group` → 复用纯函数或短 SQL → 在对应 `features/<域>/api.py` 的 `register_api_views` 注册；**独立路径必须同步登记 `features/api_catalog/api_catalog.py` 的 `API_GROUPS` + `API_ROUTE_META`**。
2. **前端可见性**：若是首屏数据，加进 `features/api_bootstrap/api_bootstrap.py` 的 `BOOTSTRAP_FIELDS` 或 `MONITOR_FIELDS` + 对应 JS 的 `HdsBoot.MAP`。
3. **前端参数区**：新增专属参数块 → 加进 `apiHideAllParamRows()` 清单 + `onApiTypeChange` 的显示分支（或注册 `API_HANDLERS`）。
4. **脚本加载**：新 JS 放 `db_viewer/js/db_viewer_<域>.js`，在 `db_viewer/index.html` 按 `db_viewer_init.js` **之前**加载（`ph/ui.js` / `billhub/ui.js` 在所有 db_viewer 脚本之后）；静态路由由 `DbViewerJsAssetView` 统一提供，无需新增后端 View；若依赖新顶层包装逻辑，放进 `db_viewer_init.js` 并放最后。
5. **回归**：
   - 改 JS：`node --check db_viewer/js/*.js`；
   - 改后端：`python -m py_compile <改动文件>`；
   - 总入口：`python tests/run_all.py`（23 项 unittest + `tools/static_guard.py --check`）；
   - 若仍使用外部前端基线（如 `C:/HA/tests/db_viewer/baseline.cjs`、`security_boundary.cjs`），同步更新并运行。

---

## 六、禁止事项与已知坑

1. **不要删第 4 行空 `<script></script>`**：`features/db_viewer/api.py` 用 `html.find("<script>")` 注入 API Key，删掉会出现全站 403；注释里也不要出现 `<script>` 字面量（不能依赖固定换行）。
2. **不要给 `db_viewer/js/db_viewer*.js` 加 `defer` 或打乱顺序**：核心/功能块必须早于 `ph/ui.js`、`billhub/ui.js` 执行，`db_viewer_init.js` 必须最后；那些外部模块拿不到 `HdsBoot` / `HdsRequest` 会回退原请求。
3. **不要直接调原生 `fetch` 绕过 `window.fetch`**：统一请求层的去重/缓存/带 Key 都挂在它上面。
4. **写操作后不要依赖旧缓存**：`HdsRequest` 在非 GET 发起时会清空 GET 缓存；若用新的异步通道，务必同步失效。
5. **不要硬复刻复杂业务 SQL**：优先复用各模块已暴露的纯同步函数与 store 方法；不确定时宁可让前端回退原接口，也不要返回结构不一致的数据。
6. **静态资源目录约定**：
   - CSS 放 `db_viewer/`，JS 统一放 `db_viewer/js/`；
   - JS 由 `DbViewerJsAssetView`（`/api/ha_data_store/db_viewer_static/js/{filename}`）按白名单正则提供，旧 `/db_viewer_static/db_viewer.js` 与旧通用路径兼容；
   - 移动/新增目录要同步 `features/api_bootstrap/api_bootstrap.py` 的 `_SPLIT_DIR`/视图路由与 `features/db_viewer/api.py` 的版本号扫描（递归统计 `.js/.css`），否则会 404 或缓存不更新；
   - 不要为静态文件自写任意文件读取路由或放开路径校验。
7. **新增独立路径接口别忘登记 `API_ROUTE_META`**：否则权限矩阵看不到、无法按组授权，受限 Key 会 fail-closed 拒绝。同理 `API_WRITE_VALUES` / 标签里的 `（POST）` 决定「仅读」是否排除该接口。
8. **按组授权的 Key 在目录扩充后需重存一次**：原有 `perm_key_apis` 只含旧接口键，新增上传接口会被 403 拦截；进「⚙️ 权限管理」重新保存即可自动补齐（「全量」Key 不受影响）。
9. **换行符**：拆分后 `db_viewer/js/*.js` 与 `index.html` 均以 LF 写入；编辑时保持现有换行，勿无故整文件转换。
10. **不要删 `#apiQueryType` 与原有 `<option disabled>` 分隔行**：它是 `onApiQueryPick` / `onApiTypeChange` / `generateApiUrl` 的值容器，目录同步只补不删，并用 `__HDS_CATALOG_SYNCING__` 避免 observer 递归。
11. **独立路径接口别漏 `generator: false`**：凡进 `API_ROUTE_META` 的项由 `get_api_catalog()` 自动打 `generator: false`；若手工伪造目录项漏了此标记，点击上传接口会误写 `#apiQueryType` 并生成错误的 `?type=` URL。
12. **安全约定（审计加固，继续有效）**：
    - 内联 `onclick="fn('...')"` 的动态字符串一律用 `escJsAttr()`（不能只靠 `escHtml()`，它不转义单引号）；
    - 受限 Key 的 `is_api_allowed()` 为 fail-closed：只按 `(method, path)` 反查目录，`?type` 仅对 `_TYPE_DRIVEN_PATHS`（`/query`、`/attr_types`、`/ph`）生效；新接口如需对按组 Key 开放，必须登记 `API_ROUTE_META` 或动态目录项；
    - 管理/高危 View 必须显式声明 `perm_group`（`api_data` / `db_viewer` / `db_edit` / `db_sql` / `push_control` / `file_upload` / `sensitive_config` / `bootstrap`）；`audit_perm_groups(strict=True)` 启动时检查，缺声明阻断加载；
    - 出站 URL 用 `core/api_base.py:_safe_outbound_url()`；本地文件路径优先走 `core/security/paths.py`（`resolve_config_file` / `resolve_under_root` / `ensure_write_path`），旧 `_safe_config_path()` 仅兼容 adapter，新增代码不要再调用；
    - SQL 标识符/表白名单统一 `core/api_base.py` 的 `_safe_identifier()`、`_assert_user_table()` / `core/security/db.py` 网关；凭据脱敏 `_mask_secret()`；对外错误统一 `_safe_error()`；
    - 展示/复制的上报地址一律用 `?key=<你的key>` 占位，不嵌入当前页面 Key；bootstrap 不返回 token 明文；
    - 熔断期 `LOCKDOWN_DROP_GROUPS` 与 `api_data` 上的写/删方法按策略静默丢弃；`/admin/security` 等敏感 POST 走 `core/security/credentials.py` 的 action 级判断；
    - **HTTP 边界白名单**：handler 只把显式字段传给业务函数，禁止透传 `request.query` / `request.json()` 整体；内部复用参数（如 `__extra_*`）必须在 HTTP 层剥离；
    - **不可信数据**：所有 `innerHTML` 插值与属性拼接默认不可信（含 HA 实体 state/属性、后端返回字段）；正文用 `escHtml()`，属性用 `escAttr()`，内联 JS 串用 `escJsAttr()`。

---

## 七、回滚与备份

所有改动前按约定完整备份到：
`D:\14_Home Assistant\0自己编写的卡片、集成、AppDaemon等\02_集成\备份ha_data_store\`
命名：`ha_data_store - <序号> - <说明>，前备份（<YYYYMMDD_HHMM>）`。

近期相关备份（均由本轮拆分产生）：
- 后端模块化 / 根目录 shim 清理：`#37` ～ `#40`
- `core/` 与 `features/` 拆分：`#41` ～ `#50`
- 数据库浏览/API和权限/账户安全/日志/系统监控视图迁出 `http_api.py`：`#51` ～ `#55`
- `http_api.py` 整理为兼容聚合层：`#56`
- `docs/` 清理与中文重命名：`#57` ～ `#58`
- `db_viewer_split/` 改名为 `db_viewer/`：`#59`
- `db_viewer.js` 拆成 12 个功能脚本：`#60`
- JS 迁入 `db_viewer/js/` 子目录：`#61`
