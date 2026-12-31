# HA 数据统一存储系统 (ha_data_store)

ha_data_store 是一款 Home Assistant 自定义集成：**无需修改 `configuration.yaml`**，全部通过配置界面与内置管理页面完成，把「采集 → 存储 → 分析 → 展示 → 远程交互」串成一套家庭数据平台。

| 环节 | 能力 |
|---|---|
| **采集** | 设备开关记录（含跨午夜拆分、启动恢复、用电量核算）、传感器环境数据、实体属性提取（含**通讯数据采集**）、扫地机轨迹、健康记录、打印机用量、小爱对话 |
| **存储** | 统一落库 SQLite（WAL 模式）；支持整库备份与「排队 + 重启后原子应用」式恢复 |
| **导入导出** | 数据浏览页把 CSV / JSON 导入任意表（字段映射 + 固定值、追加 / Upsert、自动建表与补列），并把表数据或空模板导出为 CSV |
| **对外** | 完整 HTTP API（API Key 鉴权、安全沙箱下的自定义 SQL 路由）、**实体→网络（读数据 / 控制设备）**、实体→JSON 文件、文件源 / API 源 ↔ 实体映射 |
| **交互** | 远程 HA 设备桥接（WebSocket）、虚拟设备、原生辅助元素自管实体化、轻量自动化引擎、**通知中心（HA 官方推送 + 历史）** |
| **分析展示** | 内置数据库浏览器、可视化查询构造器、通用指标引擎、家庭洞察、今日家庭状态中文总结、系统健康监控传感器 |
| **安全** | 声明式资源组权限矩阵 + 接口级 API Key 授权 + 登录二次认证与验证码 + 登录熔断；控制类接口另有读写凭证分离、动作白名单、参数锁定与审计日志（详见 [安全架构](#安全架构)） |

---

## 目录

- [功能总览](#功能总览)
- [安装](#安装)
- [快速开始](#快速开始)
- [功能详解](#功能详解)
  - [0. 今日家庭状态总结](#0-今日家庭状态总结)
  - [1. 设备类数据采集](#1-设备类数据采集)
  - [2. 传感器类数据采集](#2-传感器类数据采集)
  - [3. 属性提取](#3-属性提取)
  - [4. 自定义路由](#4-自定义路由)
  - [5. 设备桥接](#5-设备桥接)
  - [6. 文件源 → 实体](#6-文件源--实体)
  - [7. API源 → 实体](#7-api源--实体)
  - [8. 虚拟设备](#8-虚拟设备)
  - [9. 实体导出为JSON](#9-实体导出为json)
  - [10. 打印机数据采集](#10-打印机数据采集)
  - [11. 用户操作记录](#11-用户操作记录)
  - [12. 辅助元素](#12-辅助元素)
  - [13. 用电计量](#13-用电计量)
  - [14. 设备清理](#14-设备清理)
  - [15. 可视化查询构造器 与 数据库新建表](#15-可视化查询构造器-与-数据库新建表)
  - [16. 接口管理（新接口 · 免重启）](#16-接口管理新接口--免重启)
  - [17. 家庭洞察（统一事件流 / 房间占用）](#17-家庭洞察统一事件流--房间占用)
  - [18. 通用指标引擎（元数据驱动 · `metrics_catalog`）](#18-通用指标引擎元数据驱动--metrics_catalog)
  - [19. 实体→网络（读数据 / 控制）](#19-实体网络读数据--控制)
  - [20. 整库备份](#20-整库备份)
  - [21. 通讯数据（采集 + 查询）](#21-通讯数据采集--查询)
  - [22. 数据导入 / 导出（CSV · JSON）](#22-数据导入--导出csv--json)
  - [23. 个人账单（查询 / 分析 / 备注）](#23-个人账单查询--分析--备注)
  - [24. 实体编组（含前端调用说明）](#24-实体编组含前端调用说明)
  - [25. 通知中心（HA 官方推送 + 历史）](#25-通知中心ha-官方推送--历史)
  - [26. 日积月累（按实体采集每日开启/关闭/使用量）](#26-日积月累按实体采集每日开启关闭使用量)
  - [27. 文件接收（上传接口）](#27-文件接收上传接口)
  - [28. 一生足迹（轨迹采集与统计）](#28-一生足迹轨迹采集与统计)
  - [29. 个人健康（多来源健康数据）](#29-个人健康多来源健康数据)
- [API 接口文档](#api-接口文档)
  - [数据查询接口](#数据查询接口)
  - [配置管理接口](#配置管理接口)
  - [实体编组接口](#实体编组接口)
  - [文件接收接口](#文件接收接口)
  - [管理接口（仅局域网）](#管理接口仅局域网)
  - [高级接口](#高级接口)
- [内置数据库浏览器](#内置数据库浏览器)
- [控制开关](#控制开关)
- [安全架构](#安全架构)
- [数据库表结构](#数据库表结构)
- [日志系统](#日志系统)
- [常见问题](#常见问题)
- [技术栈](#技术栈)
- [更新日志](#更新日志)

---

## 功能总览

| 模块 | 说明 |
|------|------|
| 📡 **设备类** | 监听实体 ON/OFF 状态变化，自动记录开关机时间、持续时长、用电量变化，支持午夜跨天拆分 |
| 🌡️ **传感器类** | 定时采集温湿度 / PM2.5 / CO2 / 功率 / 通用传感器数据，支持整分钟对齐 |
| 📊 **属性提取** | 从实体属性的数组/嵌套字段中提取数据，独立建表存储，支持字段快照、列表展开、混合三种模式 |
| 🧹 **扫地机器人** | 监听扫地机器人坐标变化，记录轨迹数据 |
| 🩺 **健康数据** | 存储血压、体温、身高、体重等健康记录，支持按人员查询 |
| 🔗 **设备桥接** | 通过 WebSocket 连接远程 HA，将远程实体的状态和控制在本地无缝映射（开关/灯光/气候/窗帘/风扇/门锁/数值/选择/传感器/二进制传感器） |
| 🖥️ **虚拟设备** | 动态创建自定义实体，支持多种设备类型和自定义属性；**虚拟灯光支持开关/亮度/色温/颜色（HS·RGB）全功能**（色温范围可配、状态可恢复，db_viewer 有「🎛 调光」面板 + `POST /virtual_device/state` 控制接口）；支持导出/导入（配置+状态）跨机迁移 |
| 🧩 **辅助元素** | 扫描原生 HA 辅助元素（input_* / counter / binary_sensor）导出，B 机导入转为本集成自管实体（switch/number/select/button/text/binary_sensor）；支持前台新建/编辑本地辅助元素与**网络辅助元素**（net_switch/net_number/net_select/net_button/net_text，按动作/选项配置独立 POST 请求体与 Content-Type + 响应成功判定（JSON 字段/HTTP 2xx/文本匹配）+ 可选状态回写/定时 GET 同步，失败回滚；URL/请求头/请求体支持 HA Jinja2 表达式；导出默认不含 Token）；汇总实体 `sensor.ha_data_store_helper` |
| ⚡ **用电计量** | 登记功率实体，10 秒采样积分自动生成日/月/年用电量实体并按天入库；汇总实体 `sensor.ha_data_store_all_power`；API 工具含查询分组 |
| 🧹 **设备清理** | 一键扫描并清理本集成下无实体的空设备（安全，不误删主设备） |
| 💾 **整库备份** | 顶部选项卡「💾 数据备份」：`VACUUM INTO` / 在线备份取一致快照，支持关闭·每小时·每天·每周计划 + 保留份数；恢复采用「校验后排队 → 重启 HA 时在数据库被打开前原子替换」，替换前自动留快照；支持备份到 NAS 挂载点（本地生成校验后再写入共享） |
| 💬 **小爱对话** | 采集小爱音箱的对话记录（用户说话 / AI 回复 / 对话时间）落库，可查询历史与统计 |
| 🖨️ **打印机数据采集** | 采集打印机统计数据与当日作业明细，支持多台、配置管理、数据查询与系统监控 |
| 📁 **文件源 → 实体** | 监听本地 JSON 文件变化，自动将数据映射为 HA 实体 |
| 🌐 **API源 → 实体** | 定时请求外部 HTTP API，将 JSON 响应解析并映射为 HA 实体 |
| 📄 **实体 → JSON 文件** | 将 HA 实体状态实时导出为 JSON 文件，供外部系统消费 |
| 🌐 **实体→网络（读 / 控制）** | 把实体映射成外部可直接调用的 HTTP 地址：**读地址**（`GET /push_data/{token}`，只读凭证）与**控制地址**（`POST /push_control/{token}`，独立写凭证；动作白名单 + 参数可锁定为固定值/限幅 + 限流 + 审计日志）；同一实体可挂多套配置，总闸为开关「实体网络控制」 |
| 🔑 **API 密钥** | API Key 鉴权，支持多密钥、独立开关、独立接口范围（按组/按接口授权）与只读判定 |
| 🛡️ **安全控制** | 8 个资源组声明式权限矩阵、可信 CIDR、登录二次认证、通知验证码、登录熔断与自建开关策略（详见 [安全架构](#安全架构)） |
| 📈 **系统监控** | `sensor.ha_data_store_info` 实时展示 6 大类健康状态（设备/环境/属性/导出/文件源/API源） |
| 📋 **内置数据库浏览器** | 管理页面直接浏览、编辑数据库，无需 SQL 工具；支持可视化「新建表」 |
| 🧩 **查询构造器** | db_viewer 内可视化定义查询接口：选表 → 动态参数（字段/时间段/LIKE/多值 IN）→ 排序/上限 → 汇总(总条数/合计) → 试运行 → 发布；定义落库随库迁移 |
| 🔗 **自定义路由** | 通过 GUI 或 API 定义自定义 HTTP 路由，绑定任意 SQL 查询；支持发布开关、来源/状态管理 |
| 🗂️ **统一泛域名动态路由** | 万能路由 `/api/ha_data_store/custom/{tail}` 运行时查库执行任意自定义 SQL |
| 🏠 **今日家庭状态总结** | 聚合历史表生成今日家庭中文总结，`sensor.today_family_status` + 按钮/服务按需触发；启动后 1 分钟生成、之后每 30 秒刷新（逐台设备含运行中/实时状态/操作用户） |
| 🤖 **简单自动化引擎** | 定时/间隔触发 + 多条件判断 + 顺序执行服务动作，执行记录落库（30 秒调度，db_viewer 管理） |
| 📊 **自动化状态传感器** | `sensor.ha_data_store_automation` 实时统计自动化总数/启停/执行结果，前端自动化管理卡片数据源 |
| 🎯 **用户操作记录** | 前端埋点上报每次操作（含完整 action_snapshot + config_id），ts 采用实体状态时间与 device_history 精确关联，`sensor.近期使用设备` 窗口聚合（`number.ha_data_store_recent_days` 可调天数）；另含 `all` 节点（device_history 全量设备最近使用）与 `device_last_used` 查询接口，API工具支持多维度查询 |
| 📊 **通用指标引擎** | 元数据驱动：新表 `metrics_catalog` 存放指标定义（源表 / 值列或 `@value` 表达式 / 聚合 / 默认分组 / 过滤），通用引擎编译成参数化 SQL 执行；内置 20+ 指标（环境/设备/用电/健康/操作/自动化/attr_*），`GET /query?type=metrics_query&metric_id=xxx` 查询，db_viewer「📊 指标管理」增删改与试运行，**新增指标免重启** |
| 🏠 **全屋用电/用时** | `whole_house_usage` 查询按 年/月/日 返回 总计→房间→设备 三级统计（时长/用电/开启次数/运行中设备/设备数量/单纯房间名列表），API 工具含查询分组；汇总传感器 `sensor.ha_data_store_all_room_usage` 输出 本年/本月/今日 三级（状态=今日用电 kWh），每分钟刷新 |
| 🗂️ **全屋实体** | 传感器 `sensor.ha_data_store_all_entities` 按 `report_entities.entity_type` 分组展示全部上报实体（支持多值逗号拆分、跨节点归属），状态值=去重实体个数，表变化才更新 |
| 🕘 **家庭洞察** | 统一事件流 `timeline`（设备/操作/自动化/扫地机/小爱/健康/打印机合并成一条时间线，设备记录展开 on/off）+ 房间占用排行 `room_occupancy`（严谨区间并集、含门户事件与日/小时分解）；均按天/日期/时间段查询、不分页 |
| 📞 **通讯数据** | 属性提取新增 `comm` 采集模式：按数组展开写入 **18 个固定字段**（我方/对方号码、归属地、姓名、通讯时间、地点、消息类型、数据来源、呼叫类型、时长、金额、流量、流量类型、内容、图片路径、我的坐标、对方运营商、对方坐标），列名与类型由系统固定，目标列可选源字段或**直接填固定值**；`2026/9/1 17:24` 自动规范化为 `2026-09-01 17:24:00`，`3分53秒` 等中文时长自动换算为秒，`1.5GB` / `512MB` 等流量自动换算为 MB；`comm.py` 提供明细/日期/排行/趋势/汇总/联系人/地点/时段 8 类查询，API 工具含专属分组 |
| 📥 **数据导入 / 导出** | 数据浏览页把 CSV / JSON 导入任意表：字段映射 + 固定值、**追加 / Upsert**（多列唯一键）、自动建表与补列、🧪 试运行、分批进度与错误明细；基础值转换（`¥1,234.5`→`1234.5`、`2026/9/1`→`2026-09-01`）；导出表数据或空模板为 CSV（UTF-8 BOM，Excel 友好） |
| 🧾 **个人账单** | 独立模块 `personal_bill.py` + 新表 `personal_bills`（支付宝 / 微信账单落库）：**42 类查询/分析**（明细、按单号/账号/多名称、多值分类汇总、数据可用性多档、分组/趋势/排行、交叉汇总、资金流向、净现金流、同比、异常、定期订阅、固定开销、金额分位数等）+ **写接口**（增 / 批 / 改 / 删）；支持**多名称**与**逗号多值**过滤、`fields` 返回字段**手动点选**、可编辑备注 `note`（`POST /bill/remark` 单独提交、`GET /bill/notes` 取候选供点击） |
| 🔔 **通知中心** | 后端统一调 HA 官方推送 `notify.*` 并把结果落库留痕：服务 `ha_data_store.send_notification` + HTTP 接口（列表/单条/收件人/标记/删除/发送/附件代理）；传感器 `sensor.ha_data_store_notifications`（state = 今日未读数，`latest` 今日最多 50 条 + 可用收件人清单）；历史默认保留 90 天，可在「系统配置 → 🔔 通知中心」修改天数或永久保存（0，不注册清理定时任务也不清理）；前端 room-elves-card 的 `notice_center` 卡片默认显示当日全部（超过 50 条自动 API 补全，日历选日期精确到当天）；与微信 ClawBot 无关 |
| 🔗 **实体编组** | 独立模块 `entity_group_store.py` / `entity_group_views.py` / `entity_group_entities.py` / `entity_group_actions.py` + 三张新表（`entity_groups` / `entity_group_members` / `entity_groups_meta`）：把一组实体当一个设备控制，**每个启用编组自动生成一个对应域的实体**——**灯光组 `light.hds_eg_*`、窗帘组 `cover.hds_eg_*`、媒体组 `media_player.hds_eg_*`、空调组 `climate.hds_eg_*`**、其余（socket / 混编 / 设备）为聚合开关 `switch.hds_eg_*`（**实体域只由「类型」决定，与成员域无关**，域平台不可用则降级为开关；成员是 switch 的灯/窗帘也能用 `turn_on/off` 兜底控制；亮度/色温/颜色、位置、音量、温度/模式/风速/摆风都直接广播给成员；state 由成员实时汇总，含 `on_count` / `partial` / `missing` / `on_entities`；单监听 + 反向索引只刷受影响实体；编组 id 可自定义、改名即换实体 id、域变化自动重建）；编组动作与 `automations.actions` 同构并支持 `$group` / `$group:light` 占位符；REST 全套 `/api/ha_data_store/entity_groups`（列表/新建/详情/全量·局部更新/删除/成员增删改排序/批量/排序/按实体反查/自检 `_diag`），db_viewer「🔗 实体编组」可视化编辑；所有编组实体挂在独立**「编组设备」**下，含两个传感器：`sensor.ha_data_store_entity_groups`（目录全量快照）、`sensor.ha_data_store_group_entities`（所有编组实体，精简投影 `entity_id`/`name`/`icon`，供前端与语音助手直接遍历） |
| 📆 **日积月累** | 独立模块 `daily_stats.py` + 两张新表（`daily_stats_configs` / `daily_stats_sessions`）：在「系统配置 → 📆 日积月累」选一个源实体，**每次「开启↔关闭」记录一段会话**（开/关时间、时长、可选使用量：会话读数差 或 固定功率），并投影成 `sensor.hds_ds_<stat_id>`（设备「日积月累」）；state 可选 今日次数 / 今日使用量 / 今日开启时长 / 当前状态，属性 `daylist` 全量（含逐段会话）、`monthlist` / `yearlist` 按需生成（实时聚合不落表）；**只在判定翻转时写库与写状态**（零轮询，仅午夜拆段），跨日自动拆段、重启自动对账；不配置则无实体、无设备；API 工具与系统监控页均已接入 |
| 📤 **文件接收（上传）** | 独立模块 `file_inbox.py`：其他应用用 `POST /api/ha_data_store/file/upload` 提交文件（multipart 字段 `file` 或 raw `application/octet-stream`，单文件 ≤15MB）。**磁盘文件名 = 上传时的原始文件名**（同名直接覆盖，本地日志写「同名覆盖，旧文件 N 字节」）；目录布局 = `dir`（一级子目录，可选）× `date_dir`（是否再按日期分子目录），四种组合任意；文件**不进数据库**、也不进整库备份；配套列表（扫描目录）/ 下载（支持 Range）/ 删除接口；总闸为开关 `switch.has_file_in_box`（默认关闭，用户操作后跨重启保留），落盘 `config/storage/ha_data_store_in_file/` |
| 👣 **一生足迹** | 独立模块 `footprint.py`：目录监控（默认 10 秒自动扫描）或 `POST` 采集轨迹点（CSV 前 5 列：`时间戳,经度,纬度,海拔,精度`，WGS-84），按人按天归档；日汇总算**路径总长**、**5 点窗口速度**、**交通工具**（按速度分类 + 10 分钟段合并）、**行政区**（`regions.csv`，省/市/区县 + STRtree）；实体 `date.hds_footprint_date`（查询日期）+ 每人一个 `sensor.hds_<id>`（当日里程 km）+ `button.hds_footprint_scan`（立即扫描）+ `switch.has_footprint_auto_scan`（自动扫描，默认开）；另含常走线路 / 常去地点 / 出行规律 / 总览 / 行政区统计 5 个分析接口 |
| ❤️ **个人健康** | 独立子包 `health/`：**多来源**健康数据（Apple 健康、华为/小米/三星健康、Garmin、Zepp 等导出的 CSV/JSON，或任意脚本直接 POST）按人/指标/天入库，表统一 `ph_*`；每人独立上报地址 `POST /ph/ingest/{token}`（**必须带全局 API Key**，token 只负责归属）；点与区间共用 `ph_samples`，日汇总 `ph_daily`；**同天重复上传不产生重复行**（可覆盖未结束区间）；内置 **49 个指标**（步数/距离/心率/HRV/睡眠/体重/血压 + 体温/血氧/血糖/腰围/BMI 等 20 个新增，见 [29.6](#296-内置指标)），支持自动注册新指标；按出生日期/性别/年龄段解析阈值并落库 `ref_status`；**49 种查询**（含 13 个 `ph_ref_*` 状态查询、**通用查询** `ph_query`、**时段明细** `ph_records`/`ph_detail`）；实体 `sensor.health_<key>` 输出 7 天紧凑快照；实体数据源支持「实体变化/间隔采集 × 实体值/差值」；坐标/省市区由「一生足迹」自动或手动回填 |

---

## 安装

### 方式一：通过 HACS 安装（推荐）

1. 确保已安装 [HACS](https://hacs.xyz/)
2. 将本仓库（https://github.com/chjspp520/ha_data_store）添加为自定义仓库
3. 搜索 "HA数据统一存储系统" 并安装
4. 重启 Home Assistant

### 方式二：手动安装

将 `ha_data_store` 文件夹复制到 Home Assistant 的 `custom_components` 目录：

```bash
# Linux / macOS
cp -r ha_data_store /path/to/config/custom_components/

# Windows
# 将 ha_data_store 文件夹复制到 %CONFIG_DIR%/custom_components/
```

重启 Home Assistant。

---

## 快速开始

### 1. 添加集成

**配置 → 设备与服务 → 添加集成 → 搜索 "HA数据统一存储系统"**

一键确认，无需任何参数。集成会自动创建所需的数据库文件。

### 2. 添加监控实体

添加集成后，点击条目下方的 **"配置"** 按钮进入管理菜单：

| 菜单项 | 功能 |
|--------|------|
| 添加设备类实体 | 添加开关/灯/空调等 ON/OFF 设备的监控 |
| 添加传感器类实体 | 添加温湿度、功率等传感器的定时采集 |
| 删除实体 | 移除不再需要的监控实体 |
| 查看实体 | 查看当前所有已配置的监控实体 |
| 时区设置 | 设置本地时区偏移（默认 UTC+8） |
| 日志保留时长 | 设置本地日志文件保留天数（默认 7 天） |
| 路由管理 | 管理自定义 HTTP 路由 |
| 设备桥接 | 管理远程 HA 设备桥接连接 |

### 3. 访问数据库浏览器

```
http://你的HA地址:8123/api/ha_data_store/db_viewer
```

默认密码：`admin`（首次使用请立即修改）

---

## 功能详解

### 0. 今日家庭状态总结

基于数据库各历史表，聚合**今日**家庭事实，渲染为精简中文段落（为 0 的项自动跳过）。

**新增实体：**
| 实体 | 类型 | 说明 |
|------|------|------|
| `sensor.today_family_status` | sensor | **状态值**=极简一句（家中有人/无人 + 开着几盏灯 + 入户门状态及时长，≤255字符）；`attributes.summary`=完整段落；`attributes.sections`=完整结构化分节；`attributes.overall`=normal/warning；`attributes.alerts`=异常提醒列表；`attributes.alert_text`=提醒文字；`attributes.offline`=离线设备数 |
| `button.ha_data_store_daily_summary` | button | 仪表盘放置按钮卡片，点击立即触发分析 |

**新增服务：** `ha_data_store.generate_daily_summary`
- 参数 `date`（可选，默认今天，格式 `yyyy-mm-dd`）
- 供自动化 / Node-RED 按需调用

**自动刷新：**
- HA 启动后 **1 分钟** 自动生成一次
- 之后每 **30 秒** 自动更新（设备 `running` / `state` / 操作用户等实时字段需时效性）
- 定时刷新**默认强制写入**（`sensor.FAMILY_STATUS_FORCE_WRITE = True`），`generated_at` / `last_updated` 每 30 秒确实刷新；置 `False` 则聚合内容未变化时跳过写入，减轻 recorder 压力
- 也可手动按钮 / 服务触发（手动触发始终强制写入）

**聚合维度与提醒阈值：**
| 节 | 数据源 | 内容 |
|----|--------|------|
| 环境 | env_temperature/humidity/pm25/co2 | 今日最高/最低/平均，房间温差≥2°C 时补充房间明细 |
| 设备 | device_history + 实时 states | 共 N 台/总时长 + 运行最久亮点 + **用电 TOP3 + 开关频次 TOP3**；完整逐台明细在 `sections.devices.devices[]`（含 `running`/`time`/`state`/`on_user`/`off_user`） |
| 用电 | env_power | 当日自增读数（最后一条 = 今日总用电，kWh）+ 昨日用电 + 环比 |
| 家庭事件 | vacuum_history / health_records / xiaoai_conversations | 扫地机次数、健康记录条数、小爱对话条数及时段 |
| 人在/门 | device_history（name=人在/入户门） | on_time 非空且 off_time 空=该房间有人/门开；否则家中无人/门关 |
| 灯光 | device_history（name 含"灯"） | 每盏灯取最新一条，on_time 非空且 off_time 空=该灯开着，统计"开着 x 盏灯" |
| 离线实体 | report_entities + 实时 states | 三态判定，unavailable 算离线、unknown 不算；有离线时 summary 末尾显示"离线设备 x 台" |

**字段说明：**
- `status_value`：极简状态值（`家中有人（客厅）、开着 5 盏灯、入户门开1小时8分钟`）
- `summary`：完整段落（不含提醒，含"离线设备 x 台"）
- `alert_text` / `alerts`：异常提醒（高温/运行超时/用电环比）
- `sections.lights`：开灯房间去重（`开着 6 盏灯（主卧、儿童房、客厅等 5 个房间）`）
- `sections.devices.times_top`：开关频次 TOP（`卫生间浴霸灯44 次`）
- `sections.devices.devices[]`：完整逐台明细；每台除 `entity_id/name/room/times/duration/energy` 外，另含实时/最近状态字段（`energy_top` / `times_top` 与 `devices` 共享同一份数据，字段同步生效）：

| 字段 | 说明 |
|------|------|
| `running` | 当日最新一条 `device_history`（`id` 最大）已开未关 = `true`（正在运行，历史口径） |
| `time` | 已关闭 = 该记录 `off_time`（最近一次关闭时间）；运行中 = `null` |
| `on_user` | 运行中 = 该记录 `on_user`（开机操作用户）；已关闭 = `""` |
| `off_user` | 已关闭 = 该记录 `off_user`（关机操作用户）；运行中 = `""` |
| `state` | HA **实时状态值**（`hass.states.get(entity_id).state`）；实体不在状态机中 = `null` |

> `state` 为实时值、`running` 为历史记录口径，两者可能短暂不一致（如实体已关但关机事件尚未落库），分别用于"看现状"与"看记录"。

**异常提醒（阈值写死）：** 高温 ≥30°C、低温 ≤5°C、单台连续运行 >6 小时、用电环比波动 >20%；存在任一提醒时 `overall=warning`，提醒文字放 `alert_text` 字段（`alerts` 为列表）；`summary` 段落末尾单独显示"离线设备 x 台"（离线不进 alerts）。

**工作原理：**

```
用户触发 ──► 聚合(查库) ──► 渲染(拼段落) ──► 刷新传感器(状态值 + attributes)

┌──────────────────────────────────────────────────────────────┐
│ 触发层                                                       │
│  按钮 button.ha_data_store_daily_summary                     │
│  服务 ha_data_store.generate_daily_summary(可选 date)        │
└───────────────────────────────┬──────────────────────────────┘
                                ▼
┌──────────────────────────────────────────────────────────────┐
│ 聚合层 build_daily_summary_sync()                            │
│  查今日数据（datetime LIKE 'yyyy-mm-dd%'）                   │
│  环境env_* / 设备device_history / 扫地vacuum_history          │
│  健康health_records / 小爱xiaoai_conversations               │
│  + 异常提醒(高温/低温/运行>6h/用电环比>20%)                    │
└───────────────────────────────┬──────────────────────────────┘
                                ▼
┌──────────────────────────────────────────────────────────────┐
│ 渲染层 render_summary()                                      │
│  精简中文段落（为 0 的项整段跳过）                            │
└───────────────────────────────┬──────────────────────────────┘
                                ▼
┌──────────────────────────────────────────────────────────────┐
│ 输出层 sensor.today_family_status                            │
│  状态值=极简一句；attributes={summary, sections, overall,     │
│          alerts, alert_text, status_value, offline,          │
│          presence, lights, date, generated_at}               │
│  自动刷新：启动后1分钟 + 每30秒（默认强制写入状态）           │
└──────────────────────────────────────────────────────────────┘
```

**核心 SQL：**
- 环境：`SELECT value, room, datetime FROM env_temperature WHERE datetime LIKE '2026-08-21%'`
- 设备（今日，含单台用电与实时状态字段）：`SELECT entity_id, name, room, duration, energy_consumed, on_power, now_kwh, on_time, off_time, on_user, off_user FROM device_history WHERE on_time LIKE '2026-08-21%'`
  - 每实体取**当日最新一条**（`id` 最大）→ `running`（`off_time` 空）／`time`（`off_time`）／`on_user`／`off_user`；`state` 另取 HA 实时状态
  - 单台用电（kWh）：已关闭直接用 `energy_consumed`；正在运行（`energy_consumed` 空且 `now_kwh` 非空）用 `now_kwh - on_power`
- 家庭总用电（今日，kWh）：`SELECT entity_id, datetime, value FROM env_power WHERE datetime LIKE '2026-08-21%'` —— `value` 为**当日自增**读数，按 `entity_id` 各取**最后一条**（当日累计 = 当日消耗）
- 家庭总用电（昨日，环比基准）：同上取 `'2026-08-20%'` 最后一条
  - 用电环比：`(今日总用电 - 昨日用电) / 昨日用电 × 100%`
- 扫地机：`SELECT DISTINCT datetime FROM vacuum_history WHERE datetime LIKE '2026-08-21%'`
- 健康记录：`SELECT name FROM health_records WHERE date_time LIKE '2026-08-21%'`
- 小爱对话：`SELECT conv_time FROM xiaoai_conversations WHERE conv_time LIKE '2026-08-21%'`
- 人在/门：`SELECT id, name, room, on_time, off_time FROM device_history WHERE name IN ('人在','入户门')` —— 人在：`on_time` 非空且 `off_time` 空=该房间有人；入户门：最新一条（id 最大）`off_time` 空=门开，否则门关

> 说明：家庭总用电取自 `env_power`（电表当日自增读数，最后一条即当日用电，**不做加法累加**）；`device_history.energy_consumed` 的单位为 **kWh**，仅用于单台设备明细，不参与总用电求和。

### 1. 设备类数据采集

监听实体 `state_changed` 事件，当状态从 ON 变为 OFF 时自动记录：

- **on_time**: 开机时间
- **off_time**: 关机时间
- **duration**: 持续时长（秒）
- **on_power**: 开机时电表读数
- **off_power**: 关机时电表读数
- **energy_consumed**: 本次用电量（off_power - on_power）
- **room**: 所属房间
- **device_type / device_subtype**: 设备类型（大类型 / 小类型，**中文名称**如「空调 / 壁挂空调」，来自 `device_types` 字典；新记录写入当时的配置快照；`entity_configs` 同名字段保存当前配置，空串 = 未分类）
- **device_icon**: 设备图标（`mdi:xxx`，前端按所选类型推荐默认 + 候选图标，可点选或用「选择图标」/手填任意 MDI；新记录写入当时的配置快照）
- **cross_day**: 是否跨天
- **on_user**: 开机操作用户（由前端操作记录 `user_actions` 按 `entity_id` + 时间关联回填）
- **off_user**: 关机操作用户（同上，关联回填）
- **icon**: 该设备对应前端卡片的图标（`device_history.entity_id = report_entities.entity_id` 时，取 `report_entities` 中该实体**最新上报**（`id` 最大）的 `icon` 写入，**原样写入、不过滤空值**；历史数据回填**不随 HA 启动执行**，由按钮 `button.ha_data_store_fill_device_icon` 按需触发，**覆盖更新**、不管原值是否为空，无上报记录的实体不动）

**设备类型（大/小类型）字典**（`features/device/device_types.py`，表 `device_types`）：

- 内置 11 个大类型：`light` 照明、`switch` 开关、`socket` 插座、`ac` 空调、`curtain` 窗帘门窗、`media` 媒体、`kitchen_bath` 厨卫、`sensor` 传感器、`security` 安防、`network` 网络设备、`other` 其它；每个大类内置若干常用小类；可在 db_viewer「📡 设备类 → 🏷 类型设置 / 回填」新增/改名/排序/启停/删除自定义类型（内置不可删，被引用不可删）。
- 接口：`GET/POST /api/ha_data_store/device/types`（列表 / create / update / delete）；`POST /api/ha_data_store/device/types/backfill`（`mode=missing|all`、`prefill_config`、`preview`）按最新配置回填历史 `device_history` 的 `device_type` / `device_subtype`。
- 数据库存**中文名称**（如 `device_type='空调'`、`device_subtype='壁挂空调'`）；`code` 仅作字典内部唯一标识（不可改）。改名会同步更新两张业务表中已保存的旧名字；启动迁移会把早期英文 code 自动换成中文名。
- 表单：设备类配置「📦 基本信息」提供大类型 / 小类型联动下拉（可留空）+ 设备图标（按类型自动推荐、显示候选图标可点选，也可用内置图标选择器或手填 `mdi:xxx`）；原「📝 批量文本」添加方式已取消。
- 回填：`POST /api/ha_data_store/device/types/backfill` 同步 `device_type` / `device_subtype` / `device_icon` 三个字段。

**支持的 domain 状态判定：**

| Domain | ON 状态 | OFF 状态 |
|--------|---------|----------|
| switch, light, fan, lock, binary_sensor, input_boolean | `on` | `off` |
| climate | `auto`, `cool`, `dry`, `heat`, `fan_only` | `off` |
| cover | `open` | `closed` |
| device_tracker | `home` | `not_home` |

**电量读取策略（优先级）：**
1. 配置中指定的 `power_entity` 传感器
2. 设备自身属性中的 `power` / `current_power` / `energy` / `meter_reading` / `energy_consumed` / `today_energy` / `total_energy`
3. 设备 state 值（若非 unavailable/unknown/on/off 等）

**配置方式**：db_viewer「📡 设备类 → ➕ 添加设备类实体」使用表单添加 / 编辑（原「📝 批量文本」方式已取消）；
接口 `POST /api/ha_data_store/config`（`category: "device"`）接受字段：`entity_id`（必填）、`room`、`device_name`、`device_type`、`device_subtype`、`power_entity` / `power_live_entity` / `power_rating`（三选一）、`on_values` / `off_values` / `state_change_mode`、`state_attr_path` 及相关来源/延迟字段；所有可选字段均可省略（更新时省略 `device_type` / `device_subtype` 会保留旧值）。

#### 午夜拆分

每天 00:00:00 自动执行：
- 检测所有未关闭的设备记录
- 将跨天记录拆分为两条：前一天记录在 23:59:59 关闭，当天 00:00:00 开启新记录
- 自动计算各段的持续时长和用电量
- 读取当前电表读数作为拆分的 off_power

#### 启动恢复机制

集成会在本地 JSON 缓存文件中记录所有未关闭的设备开关事件。当 HA 重启时：
- **停机 ≤ 30 分钟**：自动使用当前时间作为关机时间补全记录
- **停机 > 30 分钟**：自动删除异常的未关闭记录
- **设备仍然开机**：保留记录和缓存

#### 定时修正扫描

每 10 分钟扫描今日数据，检测同一设备的多条未关闭记录异常，通过 HA recorder 查询历史状态进行修正。

---

### 2. 传感器类数据采集

定时对指定实体进行轮询，将数据写入独立的指标分表。

**支持的指标类型：**

| 指标 | 表名 | 值类型 | 说明 |
|------|------|--------|------|
| `temperature` | `env_temperature` | REAL | 温度 |
| `humidity` | `env_humidity` | REAL | 湿度 |
| `pm25` | `env_pm25` | REAL | PM2.5 |
| `co2` | `env_co2` | REAL | 二氧化碳 |
| `power` | `env_power` | REAL | 功率/电量 |
| `sensor` | `env_sensor` | TEXT | 通用传感器（支持非数值，如光照度、AQI） |

**配置格式（在管理界面输入）：**

```
旧格式（每行一条）:
metric_type: room, entity_id, interval_minutes, [int|json|keep_blank]

示例:
power: 客厅, sensor.power, 10, int
sensor: 卧室, sensor.illuminance, 15

新格式（JSON）:
[
  {"entity_id": "sensor.temperature", "metric_type": "temperature", "room": "厨房", "collect_interval": 5, "round_minute": 0}
]
```

- `collect_interval`：采集间隔（分钟）
- `round_minute`：整分钟对齐模式（`int` = 在整分钟边界采集，如 10,int 在 0/10/20/30/40/50 分采集）
- `sensor` 指标的值类型为 TEXT，支持非数值 state（如 `bright`、`rainy` 等）
- 所有指标的 `value` 为 NULL 的记录也会记录，用于标记采集时间点

---

### 3. 属性提取

提取实体状态属性中的指定字段，独立建表存储。可在数据库浏览器中配置。

**三种模式：**

| 模式 | 常量 | 说明 |
|------|------|------|
| **字段快照** | `fields` | 提取实体属性的指定字段，每字段一列，定时快照记录 |
| **列表展开** | `list` | 将实体属性的某个数组展开，每个数组元素一行，可指定 key 字段做去重 |
| **混合模式** | `multi` | 列表展开 + 附加标量字段，extra_fields 做独立列，extra_json_nodes 合并到 JSON 列 |

**配置示例（在数据库浏览器中操作）：**

1. 在 `attr_type_defs` 表中定义属性类型
2. 在 `entity_configs` 表中添加对应属性实体配置
3. 系统自动为每种属性类型创建 `attr_{type_name}` 表

**总开关（v6.6.2）**：「系统配置 → 属性提取」标题栏的 **⏸ 停用自动采集 / ▶️ 启用自动采集**。停用后不再执行定时轮询与状态变化采集，**手动「⚡ 触发」仍可用**；切换立即生效（存 `api_settings.attr_enabled`，默认开启）。

调度侧同时做了三件事：轮询**防重入**（上一轮没跑完跳过本轮）、重启后按实体**错峰**（不再全部同一分钟开跑）、采集连接**超时 5 秒 / 重试 2 次**（避免一个实体把线程占住 90 秒）。采集模式、字段映射与回填逻辑不变（去重行为在 v6.6.3 有调整，见下）。

**重启后的节奏（v6.6.2）**：上次采集时间持久化在 `attr_poll_state` 表，重启后按「上次时间 + 间隔」判断是否到期，**不会立刻重采**；停机超过一个间隔则立即补采；从未采集过的配置才走 0~5 分钟错峰首采。采集失败会记 `last_ok=0`，连续失败少于 3 次时 5 分钟后重试，之后恢复常规间隔。手动「⚡ 触发」也会更新这个时间，避免紧接着又被轮询采一次。

**去重与索引（v6.6.3，避免库被长事务锁死）：**

- 每张属性表自动建 `(entity_id, key 列)` 索引（`idx_<表>_entity_<键列>`，每进程每表一次，百万行约 1~2 秒）。没有它时，列表模式命中已有 key 的 `UPDATE` 会退化成按实体扫全表——实测 67.6 万行的表 282 ms/次，一轮几百次更新就把写锁占成分钟级，其它模块全部 `database is locked`。
- 列表 / 通讯模式的去重比较**跳过 `datetime`（采集时间）**，与字段快照模式一致：数据没变就不写，不再每轮把已存在行整批 UPDATE 一遍；值真的变化时才更新并刷新 `datetime`。
- 去重键不唯一时打 WARNING（表名 / entity_id / 键列 / 窗口行数 / 重复行数 / 出现最多的键，每实体每小时一次），提示检查 `key_field`。已有重复行不会被自动删除。

---

### 4. 自定义路由

通过 GUI 或 API 定义自定义 HTTP 路由，绑定任意 SQL 查询。

**通过管理界面配置：**
- 路由路径：`/api/ha_data_store/custom/{path}`
- SQL 语句：支持参数占位符，如 `?entity_id`、`?date`
- 描述：可选的说明文字

**通过 API 配置：**

```bash
# 添加路由
curl -X POST /api/ha_data_store/routes \
  -H "Content-Type: application/json" \
  -d '{"route_path": "my_query", "sql_statement": "SELECT * FROM device_history WHERE entity_id = '?entity_id'"}'
```

**SQL 安全沙箱：** 禁止 DROP、DELETE、UPDATE、INSERT、ALTER、CREATE、TRUNCATE、EXEC、EXECUTE 等危险关键字。

**万能动态路由：** 任何没有对应静态路由的 `/api/ha_data_store/custom/{tail}` 请求都会自动查询 `custom_routes` 表并执行 SQL 返回结果。

**发布管理（v3.5.0）：**
- 每条路由带 **启用/停用** 开关，停用后外部调用返回 403；无 `LIMIT` 的手写 SQL 执行时自动套用 `max_rows` 安全上限；
- 路由列表显示来源（🧩 构造器定义 / ✍️ 手写 SQL）与状态；手写 SQL 仍是完整路由定义的一部分；
- 不想手写 SQL？用 **🧩 查询构造器**（见 [15. 可视化查询构造器](#15-可视化查询构造器-与-数据库新建表)）可视化生成并发布。

---

### 5. 设备桥接

通过 WebSocket 连接远程 HA 实例，将远程实体的状态和控制在本地无缝映射。

**支持的实体类型：**

| 类型 | 可读写 | 远程控制方式 |
|------|--------|-------------|
| switch | 可读写 | REST API 转发 turn_on/turn_off |
| light | 可读写 | REST API 转发 turn_on/turn_off + brightness |
| climate | 可读写 | REST API 转发 set_hvac_mode + set_temperature |
| cover | 可读写 | REST API 转发 open_cover/close_cover |
| fan | 可读写 | REST API 转发 turn_on/turn_off |
| lock | 可读写 | REST API 转发 lock/unlock |
| number | 可读写 | REST API 转发 set_value |
| select | 可读写 | REST API 转发 select_option |
| sensor | 只读 | WebSocket 推送状态同步 |
| binary_sensor | 只读 | WebSocket 推送状态同步 |

**配置步骤：**

1. **添加远程连接**：输入远程 HA 地址、长期访问令牌、SSL 验证选项
2. **添加桥接实体**：从连接中选择一个或多个实体 ID 进行桥接
3. 系统自动在本地创建对应的代理实体，操作和状态与远程同步

**断线重连：** 自动检测 WebSocket 断开并重连，采用指数退避（5 秒 → 5 分钟）。

**HA 设备归属：** 所有桥接实体统一挂在集成的共享设备「设备桥接」下（标识符 `(ha_data_store, bridge_group)`），HA 集成页该设备会像其他设备一样显示实体个数与实体列表。

---

### 6. 文件源 → 实体

监听本地 JSON 文件的变化，自动将数据映射为 HA 实体。

**处理流程：**
1. 每 5 秒检查文件 mtime 是否变化
2. 读取 JSON 文件内容
3. 根据 `state_field` 提取状态值
4. 创建或更新 `sensor.file_{name}` 实体
5. JSON 中的其他字段自动映射为实体属性

**配置通过 API：**

```bash
POST /api/ha_data_store/file_source
{
  "name": "weather_data",
  "file_path": "/config/data/weather.json",
  "state_field": "temperature",
  "entity_prefix": "sensor.file_",
  "poll_interval": 10
}
```

- 传 `id` 即编辑已有配置（db_viewer 列表「✏️ 编辑」复用新增表单弹窗回填；保存时重置 `last_mtime=0` 并清缓存，下一轮立即重读文件刷新实体；实体 ID / 名称变更会同步实体注册表）。
- **实体 ID**（配置字段 `entity_prefix`，UI 显示「实体 ID」）：按完整实体 ID 使用，如 `sensor.file_gas` 直接生成该实体（省略 `sensor.` 自动补全）；兼容旧前缀写法（以 `_`/`.` 结尾如 `sensor.file_` 仍拼接文件名）；留空按 `sensor.file_<文件名>` 自动生成。
- 所有文件源**共用一个 HA 设备「json文件→实体」**（型号「JSON 文件源」），每个文件源在设备下对应一个传感器实体；配置名称作为实体显示名称（`friendly_name` 与注册表 `name`）；旧版每个文件源单独的设备会自动迁移清理，删除配置只清自身实体不删共享设备。
- 状态字段支持 `$count`（数据条数）、`$json`（完整 JSON）、`<path>.$count`（如 `data.$count`）及带列表下标的路径（如 `data.0.title`）；db_viewer 可通过「👁 预览 JSON / 点选字段」直接点击字段或选择条数/完整 JSON 快捷方式。
- 支持自定义图标（`icon`，如 `mdi:fire`，省略 `mdi:` 自动补全），留空使用默认图标 `mdi:file-code`；图标写入实体注册表与状态属性。db_viewer 中可点「选择图标」从内置 MDI 图标库（`db_viewer/js/db_viewer_icons.js`，按类型分组）选取，也可手填任意 `mdi:xxx`。

---

### 7. API源 → 实体

定时请求外部 HTTP API，将 JSON 响应解析并映射为 HA 实体。

**配置通过 API：**

```bash
POST /api/ha_data_store/api_source
{
  "name": "external_weather",
  "url": "https://api.example.com/weather",
  "method": "GET",
  "headers_json": "{\"Authorization\": \"Bearer token123\"}",
  "state_field": "current.temp",
  "entity_prefix": "sensor.api_",
  "poll_interval": 60,
  "timeout": 15,
  "max_retries": 5
}
```

- 支持点号路径深度提取（如 `data.temperature.value`）
- 自动重试（失败指数退避）
- 健康状态监控（在系统信息传感器中展示失败次数）
- **独立模块 + 统一设备 + 弹窗编辑**：
  - 网络 API→实体实现位于独立模块 `features/api_source/`（不依赖「属性提取」模块，公共实体注册/路径取值下沉到 `core/utils/entity_bridge.py`）；
  - 所有 API 源**共用一个 HA 设备「网络API→实体」**（型号「网络 API 源」），每个 API 源在设备下对应一个 `sensor` 实体（首次请求失败也会提前注册为 `unavailable`，属性记录 `error` / `fail_count` / `status`）；不再每个 API 源单独创建设备，旧版单源设备会自动迁移清理；
  - `state_field` 留空时：列表响应取条数、`{"data":[...]}` 取 `data` 条数、标量取标量值；完整响应写入实体属性（列表包成 `data` + `count`），修复 `{"success":true,"data":[...]}` 实体不显示内容的问题；请求兼容 `text/json` 等非标准 Content-Type（`resp.json(content_type=None)`）；
  - **请求参数 / 请求体**：`params_json`（JSON 对象，拼接为查询参数）、`body_json` + `body_type`（`json` / `form` / `text`，仅 POST/PUT/PATCH 发送）；与轮询共用 `parse_api_request_options()` 解析；
  - **状态字段点选与快捷方式**：`$count`（数据条数：顶层列表 / `data` 数组或对象 / 对象字段数）、`$json`（完整 JSON 字符串）、`<path>.$count`（如 `data.$count`）、带列表下标的点号路径（如 `data.0.title`，顶层数组可省略下标从首元素取）；`POST /api_source` 传 `action:"preview"` 可按当前请求配置试请求并返回字段清单（不保存），db_viewer 弹窗中点击字段或快捷按钮即可填入状态字段；
  - `POST /api_source` 传 `id` 即编辑已有配置（重置失败计数并立即重新拉取）；db_viewer 列表「✏️ 编辑」复用表单弹窗回填修改，删除只清理对应实体（保留共享设备）。
  - 支持自定义图标（`icon`，如 `mdi:movie`，省略 `mdi:` 自动补全），留空使用默认图标 `mdi:api`；图标写入实体注册表与状态属性。
  - 图标设置同样内置「选择图标」选择器（MDI 图标名与 HA 一致）。

---

### 8. 虚拟设备

动态创建自定义实体，支持多种设备类型和自定义属性。

**配置通过 API：**

```bash
POST /api/ha_data_store/virtual_device
{
  "entity_id": "sensor.virtual_room_temp",
  "device_type": "sensor",
  "device_name": "虚拟房间温度",
  "entity_name": "Room Temp",
  "extra_config": {
    "unit_of_measurement": "°C",
    "icon": "mdi:thermometer"
  }
}
```

虚拟设备会持久化到 `virtual_devices` 表，HA 重启后自动恢复。

**虚拟灯光（`device_type: light`）**：支持开关 / 亮度 / 色温 / 颜色（HS·RGB）全功能。

- 建灯时可配 `supported_color_modes`（默认 `["color_temp","hs"]`；也可 `["color_temp"]` /
  `["hs"]` / `["brightness"]` / `["onoff"]`——HA 规定 onoff / brightness 不能与其它模式共存）、
  `min_color_temp_kelvin`（默认 2000）、`max_color_temp_kelvin`（默认 6500）、
  `default_brightness`（1-255，默认 255）、`default_color_temp_kelvin`（默认 4000）；
- 这些参数会存进 `virtual_devices.extra_config`，重启后仍生效；
- `supported_color_modes` 只声明灯真正支持的模式（`color_temp` + `hs` 或单独一档），
  `light.turn_on` 支持 `brightness` / `color_temp_kelvin`（兼容旧式 `color_temp` mireds）/
  `rgb_color` / `hs_color`，RGB↔HS 自动互转，超出范围自动夹取；
- 状态通过 `RestoreEntity` 持久化：重启后亮度 / 色温 / 颜色 / color_mode 全部恢复，
  导出/导入（`/virtual_device/export|import`）也带这些属性；
- db_viewer「虚拟设备」列表新增「🎛 调光」面板（亮度滑块 + 色温滑块 + 颜色选择器 + 开关），
  以及列表里的「状态」列（亮度百分比 / 色温 K / 颜色色块）；
- 控制走新接口 `POST /api/ha_data_store/virtual_device/state`
  （body `{entity_id, action: on|off|toggle, brightness?, color_temp_kelvin?, rgb_color?, hs_color?}`），
  内部调用标准服务，所以属性、自动化、历史记录都与真实灯一致。

---

### 9. 实体导出为JSON

将指定 HA 实体的状态实时导出为 JSON 文件，供外部系统消费。

**配置通过 API：**

```bash
POST /api/ha_data_store/export
{
  "entity_id": "sensor.power_meter",
  "file_name": "power_export.json"
}
```

每当实体的状态发生变化时，系统会自动写入对应的 JSON 文件。

---

### 10. 打印机数据采集

采集打印机统计数据与当日作业明细，支持多台打印机、配置管理、数据查询与系统监控。

**配置两个实体（通过"系统配置 → 打印机配置"）：**

| 实体类型 | 数据来源 | 说明 |
|---|---|---|
| **统计数据实体** | `attributes.daylist` | 每日汇总（print/scan/copy/fax/jam_printer）+ 墨量（ink_*） |
| **当日详细数据实体** | `attributes` 各类型明细数组 | 当日各类型作业明细 |

**采集时机：**
- 以实体**状态值变化**判定触发（统计实体 state 为五项累计合计、详细实体为当日作业总数，每次打印都变化）
- 当日多次打印时，每次变化都会覆盖更新当日记录（汇总 + 墨量 + 明细），保证始终为最新
- 保存配置时主动采集一次当前数据

**数据存储（单张主记录表 `printer_daily`，每天一条）：**
- `name`：打印机名称（用户设置）
- `day`：日期
- `print/scan/copy/fax/jam_printer`：当日汇总计数
- `ink_black/ink_cyan/ink_magenta/ink_yellow`：墨量
- `printer_jobs`：当日作业明细（JSON，含各类型作业数组 + total + date）

**配置接口：**
```bash
GET    /api/ha_data_store/printer/configs                     # 配置列表
POST   /api/ha_data_store/printer/configs                     # 新增/修改配置
DELETE /api/ha_data_store/printer/configs?id=xxx              # 删除配置
POST   /api/ha_data_store/printer/configs/recollect?name=xxx  # 主动重采
```

**数据查询（详见下方"数据查询接口"的 `printer_*` 类型）：**
| 查询类型 | 功能 |
|---|---|
| `printer_years` | 打印机有哪些年数据 |
| `printer_month_dates` | 指定月哪些日期有数据 |
| `printer_total` | 打印机合计数据 |
| `printer_monthly_total` | 按年月统计合计数据 |
| `printer_daily_range` | 指定日期区间数据 |
| `printer_detail` | 指定日期详细数据 |

---

### 11. 用户操作记录

前端 room-elves-card 通过埋点记录用户每次操作（开关、调值、按钮、场景、自动化等），上报后端存储，用于**分析使用习惯**和**将来还原设备控制面板**。

#### 数据存储（`user_actions` 表）

每条操作记录含：

| 字段 | 说明 |
|------|------|
| `user_name` | 当前登录用户 |
| `entity_id` | 操作实体 |
| `action` | 动作类型（toggle/set_value/press/call-service 等） |
| `name` / `icon` | 实体显示名 / 图标 |
| `room_name` | 所在房间 |
| `source` | 触发位置（head/room/standalone） |
| `card_type` | 弹窗卡片类型（预留） |
| `other` | 预留字段 |
| `state_log` | 操作前后状态变化（如 `on→off`、`cool→heat`） |
| `ts` / `ts_text` | 时间戳 / 人类可读时间 |
| `config_id` | 操作所属弹窗/选项卡/设备的 config_id（如 `diannao`），用于定位并还原完整弹窗配置 |
| `device_type` | 设备类型（如 light/socket/ac 等） |
| `action_snapshot` | 完整 tap_action 快照（JSON，用于还原设备面板） |

**时间权威源**：`ts` 取**实体状态变化时刻**（HA `last_changed`）而非前端点击时刻，前后端时间源统一，消除浏览器/服务器时钟偏差（前端 8 秒时间窗 + 最多 8 次轮询核对后覆盖）。后端 `ts_text` 由 `ts` 按秒精度本地化；`device_history.on_time/off_time` 同为实体状态时间（秒精度，毫秒自动截断），`_link_device_history_to_actions` 用 `on_time == ts_text` 精确匹配回填操作者，保证跨表时间严格一致。

#### 近期使用设备传感器

`user_actions` 写入后，`sensor.近期使用设备`（`sensor.ha_data_store_user_actions`）实时聚合**近 N 天**数据：

- **状态值** = 近 N 天有操作的不同设备面板数
- `attributes.devices` = 按 **action_snapshot 归一化聚合** 的设备列表，每项含：`entity_id / name / icon / room_name / count`（使用次数）/ `last_used` + `last_used_text`（最近使用）/ `state_log`（最近状态变化）/ `config_id` / `device_type` / `action_snapshot`（完整还原快照），按使用次数降序
- 30 秒定时刷新 + 写入后实时刷新

前端可直接订阅该 sensor，无需调 API 即可渲染"常用设备小卡片"，并凭 `action_snapshot` 还原设备控制面板。

##### `all` 节点（数据源 `device_history`）

`devices` 只覆盖**前端卡片埋点**；`all` 从 `device_history` 取**全量设备**的最近使用（含自动化、定时开关等非卡片操作），每个 `entity_id` 一条：

| 字段 | 说明 |
|------|------|
| `entity_id` / `name` / `room` / `icon` | 该实体最新一条记录的信息（`icon` 取 v3.6.8 新增的 `device_history.icon`） |
| `running` | 最新记录 `on_time` 有值且 `off_time` 为空 → `true`（正在运行） |
| `last_used_text` / `last_used` | 运行中 = **当前时刻**；否则 = 该记录 `off_time`（附毫秒时间戳） |
| `on_time` / `off_time` | 最新记录的开关时间 |
| `count` | 窗口内开关次数 |
| `duration` / `duration_hour` | 窗口内累计时长（秒 / 小时）；运行中记录按「当前时间 − `on_time`」计 |
| `energy` | 窗口内累计用电（kWh）；已关闭取 `energy_consumed`，运行中取 `now_kwh − on_power`，无来源记 0 |

- 按 `last_used` 倒序；额外属性：`total_all`（条数）、`all_range`（如"最近 30 天"）、`exclude_count`（生效排除项数）。

##### 窗口天数设置实体

`number.ha_data_store_recent_days`（**近期使用天数**）：范围 **1~365**、默认 **30**、单位「天」，
可直接在仪表盘调整；缺失/非法/超范围一律回退 30。同时作用于 `devices` 窗口、`all` 节点与
`device_last_used` 接口；**改动后立即刷新**传感器（`EVENT_STATE_CHANGED` 监听）。
设置值通过 **`RestoreEntity` 持久化**，**重启 HA 后保持**（不会回到默认 30）。

> 同类设置实体 `text.ha_data_store_ele_list`（用电计量列表条数）也已支持重启恢复。

窗口过滤作用于 `on_time`：从「今天 − (N−1) 天 00:00:00」起算（含今天共 N 个自然日）。

##### 排除项（db_viewer 配置，无字符数限制）

被排除的 `entity_id` 不进入 `all` 节点与 `device_last_used` 接口。存储于
`api_settings.recent_exclude_entities`（JSON 数组），在 db_viewer
**「系统配置 → 🕘 近期使用设备」** 子页配置：已选标签（可移除）+ 手动输入（逗号/换行）+
**实体选择器**（搜索 `entity_id / 名称 / 房间`，一键「➕ 排除」）。保存后立即刷新传感器。

| 接口 | 说明 |
|------|------|
| `GET /api/ha_data_store/recent/exclude` | 读取排除项 `{success, count, exclude[]}` |
| `POST /api/ha_data_store/recent/exclude` | 保存（Body `{"exclude":[...]}` 或 `{"text":"a,b\nc"}`） |
| `GET /api/ha_data_store/recent/entities` | `device_history` 实体唯一值 `{entity_id, name, room}`（供选择） |

#### 近期使用设备接口（`device_last_used`）

`GET /api/ha_data_store/query?type=device_last_used` —— 每个实体的最近使用情况（与 `all` 节点同源同口径），
**`entities` 为去重后的 entity_id 列表**（按最近使用倒序）：

| 参数 | 说明 |
|------|------|
| `entities` / `entity_id` | 逗号分隔实体（空 = 全部） |
| `start` / `end` | 时间段（作用 `on_time`） |
| `date` / `month` / `year` | 指定日 / 月 / 年 |
| `window_days` | 窗口天数（**仅在未传 start/end/date/month/year 时生效**；缺省读设置实体；**传 `0` = 不限窗口/全部历史**） |
| `filter` | **是否启用「排除项过滤」**，默认 `1`（启用，别名 `use_exclude`）；`0` = 不应用排除项（`exclude` 一并忽略），返回全部设备 |
| `exclude` | 逗号分隔排除实体；**不传** = 用保存的排除项，显式传空 = 不排除 |
| `running` | `1` 只返回正在运行的设备 |
| `detail` | `0` 只返回 `entities` 列表（不返回 `items` 明细），默认 1 |
| `limit` / `offset` | 分页（0 = 不限） |

时间过滤优先级：`start/end` > `date` > `month` > `year` > 窗口天数 —— 即**时间模式与窗口天数互斥**，
选了时间段/指定日/月/年后 `window_days` 自动不生效。
`filter=0` 只关闭**排除项过滤**，不影响时间/实体/运行中等其它条件；
需要「全量、不做任何过滤」时用 `?type=device_last_used&window_days=0&filter=0`。返回：

```json
{ "range": "最近 30 天", "window_days": 30, "use_exclude": true, "exclude_count": 2, "total": 42, "count": 42,
  "entities": ["light.a", "switch.b"],
  "items": [ { "entity_id": "light.a", "name": "大灯", "room": "客厅", "icon": "mdi:lightbulb",
               "running": false, "on_time": "...", "off_time": "...",
               "last_used": 1789778169240, "last_used_text": "2026-09-19 08:00:00",
               "count": 6, "duration": 3600.0, "duration_hour": 1.0, "energy": 0.5 } ] }
```

db_viewer「API 工具 → 设备类 → 🕘 近期使用设备」提供可视化参数表单：多实体 + **时间模式**
（全部时间 / **最近 N 天（窗口）** / 时间段 / 指定日 / 指定月 / 指定年）+ 是否应用排除项过滤 +
只看正在运行 + 是否返回明细。

> **时间模式与窗口天数互斥**：「最近 N 天（窗口）」是时间模式的一个选项（该选项只在本次查询接口可见，
> 切到其它接口自动隐藏并回落为「时间段」；进入本接口时默认选中），选中后出现「天数（留空 = 用设置实体）」
> 输入框；选「全部时间」则**真正不限窗口**（避免"全部时间却只返回 30 天"的歧义）。

##### 监控页展示与角标

- **系统监控** summary 新增卡片 **🕘 最近使用设备**（数字 = 统计到的设备数），点击展开对应区块，
  表格列：实体ID / 名称 / 房间 / 状态（运行中·已关闭）/ 最近使用 / 次数 / 时长(h) / 用电(kWh)，
  标题右侧显示 `统计范围 · 运行中 N · 排除项 M`；数据来自 `/monitor` 的 `recent` 节点（最多返回前 100 台）。
- **系统配置 → 🕘 近期使用设备** 子标签角标显示**排除项数量的负值**（如 `-5` 表示已排除 5 个实体），
  页面加载即显示，配置页内增删排除项即时反映。

#### 上报接口

```
POST /api/ha_data_store/action_log   Body: { actions: [ {user_name, entity_id, action, ..., action_snapshot} ] }
GET  /api/ha_data_store/action_log?days=30   查询近 N 天原始记录
```

前端本地缓冲，**操作停止 5 秒后统一上报**（防抖合并连续操作），**满 20 条立即上报**；fetch 15 秒超时（AbortController 防 pending 锁死）、失败**指数退避自动重试**（5s 起、上限 5 分钟）、上报前游标取 max 防多实例重复上报；fetch 前同步补核对（实体状态时间 + state_log 权威值）。

#### 查询（API 工具 → 🎯 用户动作查询组）

见 [数据查询接口](#数据查询接口) 的 `user_actions_*` 系列类型。

---

### 12. 辅助元素

原生 HA 辅助元素（`input_boolean/input_number/input_select/input_text/input_button/counter/binary_sensor`）的配置存于 HA `.storage`，无法由本集成直接管理。本功能把 A 机原生 helper 扫描导出为 JSON（配置 + 状态），在 B 机导入后转换为**本集成自管实体**（RestoreEntity，无需重启、状态自动回填并在重启后保持）；同时支持在 db_viewer 前台直接创建**本地辅助元素**与**网络辅助元素**。

| 源/类型 | 目标域 | 保留/说明 |
|------|------|------|
| `input_boolean` / `net_switch` | `switch` | icon/name + on/off |
| `input_number` / `counter` / `net_number` | `number` | min/max/step/unit + 当前值 |
| `input_select` / `net_select` | `select` | options + 当前选项 |
| `input_button` / `net_button` | `button` | 无状态；网络按钮每次按下发 POST |
| `input_text` / `net_text` | `text` | 文本值 |
| `binary_sensor` | `binary_sensor` | on/off |

**UI（db_viewer「系统配置 → 🧩 辅助元素」）**：
- 弹窗含「🧩 本地辅助元素 / 🌐 网络辅助元素」两个页签；本地页签沿用原生 helper 类型（扫描/导出/导入/前台新建），网络页签提供 `net_switch / net_number / net_select / net_button / net_text` 五种网络类型。
- 实体 ID 输入框固定显示随类型变化的域前缀（`switch.` / `number.` / `select.` / `button.` / `text.` / `binary_sensor.`），只需填后段，带「📋 复制」按钮一键复制完整实体 ID。
- 列表支持网络标记、动作 URL、`last_error`/不可用提示；支持新建与**编辑**（`PUT` 原地更新属性/配置，不重建实体、保留状态；编辑时锁定类型与实体 ID）。本地/网络的新建与编辑均走弹窗。

**网络辅助元素（外部动作 POST + 状态同步）**：
- **连接与请求设置**：动作地址 URL、请求头 JSON（可空；编辑时回显 `***`，保持 `***` 即沿用原值）、超时（1~120 秒，默认 10）、SSL 证书校验开关（默认校验）。**URL 与请求头值均支持 HA Jinja2 表达式**（如 `http://host/api/{{ value }}`、`"X-Token": "{{ now().timestamp() | int }}"`）。
- **请求体与响应成功判定**（每个动作/请求体独立配置，可折叠卡片）：
  - 网络开关：`开（ON）`、`关（OFF）` 两套独立请求体；网络按钮：`按下（PRESS）` 请求体；
  - 网络数值/下拉/文本：默认请求体 + 可选「特定值/选项」独立卡片（按值精确匹配，命中时优先使用，未命中用默认；数值 20 与 20.0 归一匹配）。**网络下拉（`net_select`）会按上方「选项」自动为每个选项生成一张卡片**，可分别设置该选项自己的请求体、响应成功判定与状态回写（留空则使用默认请求体；修改选项列表后自动同步并保留已保存配置）；
  - **POST 请求体**：每个动作可取消勾选「发送请求体」（如只靠 URL/请求头触发的无体 POST），不发送且不自动附加 Content-Type；内容类型 `Content-Type` 可选自动（默认 JSON；全局请求头已指定则优先用它）、`application/json`、`application/x-www-form-urlencoded`（表单，如 `power={{ value }}&x=1`）、`text/plain` 或自定义 MIME；JSON 类型会在保存前与每次发送前校验渲染结果必须为合法 JSON；
  - 请求体支持 **HA Jinja2 表达式**（直接调用 HA 模板引擎：`{{ ... }}` 与 `{% if ... %}...{% endif %}` 等全部语法，如 `{% if is_on %}{"cmd":"on"}{% else %}{"cmd":"off"}{% endif %}`、`{{ now().strftime('%Y%m%d') }}`）；可用变量：`value`（当前操作值：开关 `on`/`off`、按钮 `press`、数值为数字、下拉/文本为字符串）、`value_json`（已带引号的 JSON 值，可直写 `{"value": {{ value_json }}}`）、`is_on`（开关布尔）、`date`（YYYY-MM-DD）、`time`（HH:MM:SS）、`datetime`（YYYY-MM-DD HH:MM:SS）、`timestamp`（Unix 秒）、`timestamp_ms`（毫秒，HA 本地时区）、`entity_id`、`entity_name`、`domain`，并可使用 HA 全部模板函数/变量（`now()`、`timedelta`、`states()` 等）；不含 `{{`/`{%` 的文本原样发送；保存前会以示例值预渲染校验 URL/请求头/全部请求体模板，语法或渲染错误直接拒绝保存；
  - 每个请求体必须配置自己的**响应成功判定**，支持三种方式：**JSON 字段**（节点路径可空=根节点 + 字段 + 期望值，布尔转 `true/false`、整数去 `.0` 后文本比较）、**HTTP 状态码**（任意 2xx 或指定状态码如 204）、**响应文本**（等于忽略首尾空白 / 包含 / 正则匹配，适合纯文本 `OK`、非 JSON 响应）；POST 返回 HTTP 2xx 且满足判定才算操作成功；
  - 可选**操作成功后回写状态**：解析方式支持「JSON 路径」「整段响应文本（去首尾空白）」「正则（第一个捕获组）」；解析失败保留操作后的状态并记录警告；
  - 每张卡片带「📡 测试此请求」按钮，可单独测试该动作的 HTTP 响应与成功判定结果（编辑时自动套用原请求头）；
- **状态行为**：操作时先乐观更新实体状态并刷 HA；HTTP 非 2xx / 超时 / 连接失败 / 响应成功判定不满足均视为失败，回滚到上次确认值并写 `last_error` 属性；每实体序号保证旧请求/旧轮询结果不会覆盖或回滚新状态。
- **定时 GET 同步（可选）**：轮询地址（留空=同动作地址，同样支持 Jinja2 表达式）、间隔 ≥10 秒（默认 30）、状态解析方式（JSON 路径 / 整段响应文本 / 正则第一个捕获组）、连续失败阈值（默认 3，置 `unavailable`，成功恢复可用并同步状态）；所有网络实体共用 5 秒调度循环，不每实体单独起定时器。模板渲染失败计入同步失败次数，`last_error` 记录「同步模板渲染失败」。含模板的地址在保存时跳过静态语法检查，运行时渲染后再做出站地址安全校验。
- **出站安全**：仅允许 `http/https`，公网与私网均可用，但始终拒绝环回/链路本地/组播/保留地址与 URL 内嵌凭据；每次请求前在 executor 做 DNS 校验，关闭自动重定向，响应体限制 64KB，日志/错误信息脱敏。
- **导出/导入**：`GET /helper/export` 默认剔除网络实体请求头/Token（`?include_secrets=1` 才原样导出，导出前前端确认提示）；`/helper/import` 兼容导入，旧版单 `body_template` 配置读取时自动迁移为新版数据结构。
- **汇总实体** `sensor.ha_data_store_helper`：状态 = 辅助元素个数，attributes `entities[]` = 每个实体明细（entity_id/name/icon/source_type/source_entity_id），30s 刷新；
- **接口**：`GET/POST/PUT/DELETE /api/ha_data_store/helper`（列表/新建/编辑/删除，列表返回配置字段、网络请求头打码并附运行态状态）、`POST /api/ha_data_store/helper/test`（测试发送）、`GET /helper/scan`、`GET /helper/export?include_secrets=1`、`POST /helper/import`。

### 13. 用电计量

db_viewer「系统配置 → ⚡ 用电计量」登记**功率实体**（填功率实体 ID / 设备名 / 房间 / ID 段 / 单位 W·kW），系统 **10 秒采样积分**（功率 × 时间差）自动生成三个累计实体并按天入库：

- `sensor.ha_data_store_{id}_daily_ele`（日，今日累计）
- `sensor.ha_data_store_{id}_monthly_ele`（月，由日数据实时聚合）
- `sensor.ha_data_store_{id}_yearly_ele`（年，由日数据实时聚合）

> 这三个实体由 **ID 段自动派生**，是登记的产物，**不需要也不允许手填**。库中 `daily_entity_id` 字段即等于 `sensor.ha_data_store_{ID段}_daily_ele`，仅用于前端关联跳转查询，永远与实际注册的实体 ID 保持一致。

特性：
- 每天一条落库 `power_energy_daily`（60s 落盘 + 跨日自动分账，kwh 保留 3 位小数）；月/年不建表，实时聚合；
- 单位 W/kW 自动识别（登记优先，其次读实体 `unit_of_measurement`）；`unavailable/unknown` 不累计；采样空窗 >5 分钟丢弃（防停机误算）；
- 全部实体归入统一设备「用电计量」；重启自动恢复，卸载前自动落盘；
- **历史列表状态属性**：三个累计实体状态属性自动附带全量历史列表 —— 日用电 `daylist`（每日用电）、月用电 `monthlist`（每月用电）、年用电 `yearlist`（每年用电），元素形如 `{day|month|year, usage}`（usage 单位 kWh，保留 3 位小数）；全量不设上限、**无数据日期不占位**，**今天/本月/当年并入实时值**（与实体 state 一致），由 Manager 缓存并在 60s 落盘/跨日时重建，重启自动恢复；
- **汇总实体** `sensor.ha_data_store_all_power`：状态 = 用电实体个数，attributes 顶层 `total`（**不受 `ele_list` 条数限制**）= 合计节点 `{count, power, today, month, year, room[]}`：`power` 当前全屋功率(W，仅 ≥0 有效读数计入)，`today/month/year` 今日/本月/本年用电合计(kWh，直接对全部启用 meter 求和)，`room[]` 按房间汇总 `{room,count,power,today,month,year}`（room 为空归入「未分配」）；`entities[]` = 每个用电实体的明细（entity_id/name/icon/room/device/power_entity + `period` + 对应列表 daily→`daylist`、monthly→`monthlist`、yearly→`yearlist`，升序保留最近 N 条），30s 刷新；明细列表条数由设置实体 **`text.ha_data_store_ele_list`**（状态“日,月,年”，默认 `3,3,3`）控制，该 text 变化时立即刷新 all_power；三个用电实体自身的列表保持全量不受影响；
- **取消登记 = 软删除（回收站）**：点「取消登记」不会物理删除配置，而是把 `power_meter_configs` 行置为 `enabled=0` 归档并移入「♻️ 回收站」；历史日表 `power_energy_daily` **任何情况下都不删除**；
- **重新登记自动沿用历史数据**：对同一功率实体重新登记时，会自动沿用原有的 `id_slug` / 设备名 / 房间（表单里 ID 段留空即自动带出，或点行内「编辑」一键回填），因此实体 ID 不会分叉，历史日用电数据**无缝接续**；
- **日用电量实体自动派生**：登记时按 ID 段自动生成 `sensor.ha_data_store_{ID段}_daily_ele` 并写入 `daily_entity_id`（配置表 + 日表），表单中该项为**只读预览**、随 ID 段实时变化；启动时若发现历史值缺失或曾被手填错误，会自动按 ID 段纠正（也可点 **🔧 按 ID 段纠正日用电实体** 手动触发）；
- 回收站中可 **♻️ 一键还原全部**、单条 **♻ 恢复**（重新注册三个用电实体，历史接续）、**彻底删除**（物理删配置行，日表仍保留）、**清空回收站**；
- **接口**：`GET /api/ha_data_store/power_energy`（`type=configs` 生效中 / `type=archived` 回收站 / `type=lookup&entity_id=` 查单个含归档 / `type=query&kind=daily|monthly|yearly|range|latest`，支持 entity_id/room/date/month/year/start/end），`POST`（`action=create|delete|restore|purge|purge_all`）；API 工具含「⚡ 用电计量」查询分组；
- **多实体 × 多维度聚合**：`GET /api/ha_data_store/query?type=power_energy_multi`，参数
  `entities`（逗号分隔，空=全部）、`bucket=day|month|year`、`view=entity|date`、
  `start`/`end`/`date`/`month`/`year`（优先级 start/end > date > month > year，全不传 = 全部时间）；
  API 工具中对应「**时间模式**」下拉：全部时间 / 时间段 / 指定日 / 指定月 / 指定年
  （`device_usage_multi` 同样支持）。
  `view=entity` 返回 `entities[].series[]`（按实体），`view=date` 返回 `dates[].devices[]`（按时间）；
  两者均含 `totals.kwh` / `day_count`。API 工具「⚡ 用电计量」分组有对应可视化配置项；
- 数据浏览器中 `power_energy_daily` 为用户表（默认可见）。

### 14. 设备清理

集成运行过程中可能残留"没有实体"的空设备（例如删除实体后遗留）。db_viewer「系统配置 → 🧹 设备清理」可一键扫描并清理：

- 仅清理 **identifiers 以本集成 domain 开头**、**非 entry 主设备**、且按 entity_registry 统计**无任何实体**的空设备，安全不误删；
- `GET /api/ha_data_store/devices/cleanup` 扫描预览，`POST`（`{confirm:true}`）真删（删除前自动解除 config entry 关联，以最终是否仍在 registry 判定成功）。

---

### 15. 可视化查询构造器 与 数据库新建表

「API 工具」内新增 **🧩 查询构造器**，无需手写 SQL 即可把任意数据表发布为一个受鉴权的查询接口；「数据库浏览」工具栏同时支持可视化 **➕ 新建表**。

**构造器流程（5 步）：**

1. **① 选数据表与返回字段**：表目录按数据类别分组（环境/属性/设备历史/其它自定义）并显示行数，返回字段默认全部、可勾选精简；
2. **② 动态参数（过滤条件）**：每行 = 字段 + 比较方式 + 值来源。按字段类型提供合适操作符：
   - 文本/ID：`=` / `≠`；数值字段：`>` `≥` `<` `≤`
   - 文本还支持 **包含 LIKE / 不包含 / 多值 IN**（调用时逗号分隔，如 `rooms=客厅,卧室`）与「为空」
   - 时间/日期字段提供 **「时间段(起,止)」单行 between**（自动生成 `start_time`/`end_time` 两个参数）；可先用顶部「时间字段」下拉指定列，再点「＋ 时间段」
   - 值选“前端传参”即成动态参数（填参数名/默认值/必填/说明）；或选“固定值”写死
3. **③ 排序**：字段 + 升/降序；
4. **④ 汇总信息**：可选返回总条数 `count` 与数值列合计/平均/最大/最小；
5. **⑤ 试运行并发布**：填试运行参数值 → 执行结果表 + SQL 预览 → 保存即发布。

**发布后调用：**

```http
GET /api/ha_data_store/custom/{route_path}?key=你的Key&entity_id=sensor.a&start_time=2026-09-01 00:00:00&end_time=2026-09-04 23:59:59
```

- 响应默认：`{"success":true, "data":[...], "count":匹配总数, "summary":{合计/平均...}}`；
- 可选参数未传且无默认值时**自动跳过该过滤**（前端可只传部分条件）；必填缺失返回 400 中文错误；加 `&_debug=1` 可查看实际生成的 SQL；
- 鉴权沿用「API 访问」总开关 + API Key；路由有独立 **启用/停用** 开关；
- 定义（`query_def`）落库 `custom_routes`，复制数据库即可迁移。

**新建表：** 填表名（自附加自增主键可选）与字段（名称/类型/主键/默认值），后端白名单校验后建表；新表即刻进入“用户表”下拉与查询构造器可选范围。

---

### 16. 接口管理（新接口 · 免重启）

「API 工具」内新增 **🧩 接口管理（新接口）** 子页，用于发布**新接口**，特点是**新增 / 修改 / 启停 / 删除接口均无需重启 HA**。

**原理**：HA 的 `register_view()` 仅在集成 setup 时注册路由且无公开注销 API，故以往新增接口必须重启。本模块用一个**固定通配路由** `/api/ha_data_store/ext/{接口名}`（setup 时注册一次、此后永不变），接口**定义存库**并在运行时读取 → 变更即时生效。

**流程（不重启）：**
1. 「API 工具 → 🧩 接口管理（新接口）」→ **➕ 新建接口**：填 `name`（URL 用，字母开头）/ 显示名 / 描述 / 最大行数；
2. 粘贴 **`query_def`**（声明式定义，结构与查询构造器一致的 JSON；可在「🧩 查询构造器」里配好后复制）；
3. **▶ 试运行**（自动渲染动态参数、返回 SQL 与结果）→ **💾 保存** → 立即发布；
4. 后续 **编辑 / 启用停用 / 删除** 同样即时生效。

**调用：**

```http
GET /api/ha_data_store/ext/{接口名}?key=你的Key&参数=值
```

- 响应：`{"success":true, "endpoint":{...}, "count":总数, "columns":[...], "rows":[...], "aggs":{...}}`；加 `&_debug=1` 附带实际 SQL；
- 参数按定义中的动态参数自动收集；未传且无默认值时自动跳过该过滤；停用中的接口返回 403；
- 鉴权与现有接口**完全一致**（`api_enabled` + API Key + 局域网判断），管理操作需「管理面板登录 + 编辑开关」，**未新增任何开关**；
- 定义落库 `api_endpoints` 表，与旧 `custom_routes` 相互独立；**旧接口保持原样、不纳入本模块**。

> ⚠️ 边界：本模块解决的是"**新增/修改接口（查询与聚合定义）不重启**"。若需**新增后端计算逻辑（改 `.py`）**、自定义 URL、非 JSON 响应、定时器或事件订阅、新增实体等，仍需重启 HA。

#### 🤖 AI / 人工提示语（可直接复制使用）

> **以后为 ha_data_store 新增 API 接口，一律走 v3.6.5 起的「接口管理」模块，不要要求重启 HA。**
> 做法：接口定义存 `api_endpoints` 表（`query_def` 复用查询构造器 v2 结构），经固定通配路由 `GET/POST /api/ha_data_store/ext/{接口名}` 运行时加载执行；管理用 `/ext_manage`（列表 / 新增 / 更新 / 启停）、`/ext_manage/delete`、`/ext_manage/test`（试运行）；鉴权复用 `_check_api_enabled`（执行）与 `_check_db_edit_enabled`（管理），**不新增开关**；旧接口（`custom_routes`、`/query` 等）不纳入、保持原样。只改 `db_viewer.html`（布局/样式/脚本）也无需重启（HTML 热重载，刷新页面即可）。
> **例外（仍需重启，且需提前说明）**：新增后端计算逻辑（改 `.py`，如新的行级算法/内建函数/新视图）、自定义 URL 路径、非 JSON 响应、定时器或事件订阅、新增实体等。


---

### 17. 家庭洞察（统一事件流 / 房间占用）

「只提供数据、前端负责 UI」：两个查询接口均按 **天 / 日期 / 时间段 / 月 / 年** 为界
（`device_history` 已在午夜自动拆分，不存在跨天记录），**不分页**（返回 `count` + `truncated`）。

#### 17.1 统一事件流 `timeline`

`GET /api/ha_data_store/query?type=timeline` —— 把 7 类事件合并为一条按时间倒序的时间线：

| source | 数据表 | 事件 |
|---|---|---|
| `device` | `device_history` | **一条记录展开为 `on` / `off` 两个事件**；运行中的只有 `on` |
| `user_action` | `user_actions` | 用户操作（含 `state_log`） |
| `automation` | `automation_logs` | 自动化执行结果与耗时 |
| `vacuum` | `vacuum_history` | **仅在 `state` 变化时**产出事件（轨迹点自动折叠） |
| `xiaoai` | `xiaoai_conversations` | 小爱问答 |
| `health` | `health_records` | 健康记录 |
| `printer` | `printer_daily` | 打印机当日作业 |

| 参数 | 说明 |
|---|---|
| `date` / `start`+`end` / `month` / `year` / `today=1` | 时间窗（**默认今日**） |
| `sources` | 来源过滤（逗号分隔，空 = 全部） |
| `events` | 仅 `device`：`on` / `off`（空 = 两者） |
| `entities` / `rooms` / `users` | 实体 / 房间 / 用户过滤 |
| `keyword` | 关键词（设备名 / 操作 / 自动化 / 扫地机 ID / 小爱文本 / 健康 / 打印机） |
| `limit`（默认 500，上限 5000）/ `detail=0` | 条数上限与明细开关 |

> **来源能力收敛**：`entities` / `rooms` / `users` 属"实体维度"过滤，**不具备该维度的来源会被自动剔除**
> （如 `entities=` 会剔除 automation / health / printer），被剔除项见返回的 `skipped_sources`。

条目结构：`{ts, ts_ms, source, event, title, entity_id, name, room, icon, user, detail, extra{}}`
（`ts_ms` 便于前端排序；`extra` 按来源给出 duration/energy/state_log/… 等明细）。

#### 17.2 房间占用排行 `room_occupancy`

`GET /api/ha_data_store/query?type=room_occupancy` —— 数据源 `device_history` 中 `name='人在'` 的记录：

- **严谨口径**：同一房间的重叠区间先做**区间并集**再计时（多个"人在"实体、抖动重复上报都不会重复计时），
  同时给出 `raw_duration_hour` 作为"未并集口径"对照；
- 每房间输出：`duration(_hour)` / `count` / `segments` / `avg_hour` / `occupied` / `last_seen` / `share`；
  顶层：`total_duration_hour` / `top_room` / `occupied_rooms` / `room_count`；
- 参数：时间窗（默认今日）、`rooms`、`include_empty=1`（无数据房间也返回 0）、
  `bucket=none|day|hour`（按日序列 / 24 小时分布）、`door=0`、`detail=0`；
- **门户事件** `door`：`open_count` / `open_duration_hour` / `last_open` / `open_now` / `events[]`
  —— 可直接与 timeline 组合出"回家 / 外出"时间线。

db_viewer：「API 工具 → **家庭洞察**」分组提供上面两个接口的可视化表单（时间模式为
指定日 / 时间段 / 指定月 / 指定年，缺省今日；含来源勾选、设备事件、关键词、房间、分解粒度、
含无数据房间、门户事件等控件）。

---

### 18. 通用指标引擎（元数据驱动 · `metrics_catalog`）

以往每加一种统计就要新增一个内建 `type=` 分支；现在把「怎么查」变成**一条数据（指标定义）**：
**新增 / 修改指标无需重启 HA**（定义存库，运行时读取）。

**两层元数据**
- **schema 元数据**（不落表）：每张表的中文名 / 分组 / 时间列 / 实体列 / 房间列 / 值列 / 时间粒度（`datetime`|`date`）；`env_*`、`attr_*` 动态生成 —— 同时是引擎的**列白名单**（安全边界）。
- **指标定义**（新表 `metrics_catalog`）：`metric_id / name / category / source_table / value_col / value_expr / agg / unit / icon / group_by / group_col / filters / enabled / builtin / sort_order / remark`。

**占位符**：`@time` `@entity` `@value` `@room` `@name` `@id` —— 编译时按源表解析为真实列名，同一份定义可跨表复用。

**接口**

| 接口 | 说明 |
|---|---|
| `GET /api/ha_data_store/query?type=metrics_catalog` | 指标目录（可按 `category` / `keyword` 过滤，默认只返回启用项） |
| `GET /api/ha_data_store/query?type=metrics_query&metric_id=xxx` | 执行指定指标 |

**`metrics_query` 参数**：`metric_id`（必填）、`start/end`、`date`、`month`、`year`、`days`（最近 N 天）、
`entities`、`room`、`group_by`（none/entity/room/name/day/hour/month/year）、
`agg`（avg/sum/max/min/count/count_distinct）、`order`、`filters`（JSON 字符串）、`limit/offset`、`detail`、`sql`。

**返回**：
```json
{"metric_id":"env_temperature_avg","name":"温度均值","unit":"°C","range":"最近 7 天",
 "group_by":"day","agg":"avg","row_count":842,"count":7,
 "summary":{"rows":7,"samples":842,"total_count":842,"value":162.4,"avg":23.2,"min":17,"max":26.4},
 "rows":[{"key":"2026-09-18","value":23.2,"count":120}],
 "series":{"labels":["2026-09-18"],"values":[23.2],"counts":[120]}}
```

**示例**：`.../query?type=metrics_query&metric_id=env_temperature_avg&days=7&group_by=day`

**管理**：db_viewer「系统配置 → 📊 指标管理」可新建 / 编辑 / 复制 / 启停 / 删除指标、同步内置指标，
并**试运行**（时间模式 + 实体 + 分组/聚合覆盖，展示生成的 SQL、`summary` 与结果表）；
「API 工具」新增「📊 通用指标（元数据驱动）」分组（自动生成带 `metric_id` 的 URL）。

**内置指标**（启动时 seed，不覆盖用户改动）：环境（温度/湿度/PM2.5/CO₂/功率 × 均值·最高·最低）、
设备（开启次数·时长合计·单次均值·用电合计·运行中设备数）、用电、健康、操作（活跃用户数）、
自动化、卡片上报，以及每个 `attr_*` 类型的记录数与 REAL 列均值（每类型最多 5 列）。

---

### 19. 实体→网络（读数据 / 控制）

`API工具 → 🔗 API 地址生成器` 的「查询类型」下拉里有独立分组 **🌐 实体→网络（token 鉴权）**：

- 动态列出所有已配置目标（每个目标 1~2 项：📥 读数据 / 🎛 控制），选中即生成带真实 token 的地址
- 地址**不附加 `?key=`** —— token 本身就是密钥、URL 自鉴权
- 选中控制项时会展示多行 `curl -X POST` 示例、该 token 当前的授权动作清单，
  以及 `push_capabilities/{token}` 能力清单地址；未开启控制时提示会 404

---

### 20. 整库备份

顶部选项卡 `💾 数据备份` 提供整库备份能力：

- **备份方式**：优先 `VACUUM INTO`，回退 SQLite 在线备份 API，运行期取一致快照、不需停机
- **自动计划**：关闭 / 每小时 / 每天 / 每周，可配置执行时刻与保留份数（默认保留 10 份自动备份）
- **恢复**：不在运行期覆盖库 —— 校验后排队，**重启 HA 时在数据库被打开之前原子替换**，
  替换前自动留一份「恢复前快照」；校验失败则取消恢复并保留现有库
- **设置存放**：`api_settings` 表的 `backup_*` 键（不新增表，库损坏时模块仍可用）
- 备份目录默认 `storage/ha_data_store_backups`，可点「📂 选择目录」逐级浏览点选，也可手工填入绝对路径（如 `/media/media/备份`）；**仅限 `addon_configs` / `addons` / `backup` / `config` / `media` / `share` 及其子目录**，另拒绝协议地址（`smb://` 等）和 `www` / `.storage` / `ssl` / `secrets.yaml` 等静态/敏感目录
- 修改备份设置与排队恢复均需**管理密码 +（开启二次认证时）通知验证码**；备份文件含凭据，请妥善保管

#### 20.1 备份目录与网络共享（SMB / NFS）

**不能直接填 `smb://host/share` 这类协议地址** —— 程序只能读写文件系统路径。
填了会在 HA 配置目录里静默造出一个同名垃圾目录（备份显示"成功"但没到 NAS），
因此保存时会直接报错并给出挂载指引。正确做法是先挂载，再填挂载后的路径：

| 环境 | 挂载方式 | 填写的路径示例 |
|---|---|---|
| HA OS / Supervised | 设置 → 系统 → 存储 → 添加网络存储（用途选 media / share） | `/media/ha_backups`、`/share/backups` |
| HA Container / Core | 宿主机 `mount -t cifs //192.168.1.102/media /mnt/ha_backups -o username=用户,password=密码,uid=1000` | `/mnt/ha_backups` |

面向共享的写入做了额外加固：备份**先在本地生成并校验，再搬到共享** ——
避免 SQLite 直接在网络盘上做 journal / 依赖文件锁（官方不建议），
也避免网络中断在共享上留下半个损坏文件。挂载点需确保在 HA 启动时就已就绪。

### 21. 通讯数据（采集 + 查询）

把手机端同步过来的通讯记录（通话 / 短信 / 微信 / QQ 等）落库并查询。

#### 21.1 采集：属性提取新增「通讯数据采集」模式

「系统配置 → 📊 属性提取」的第四种模式 **通讯数据采集**（`mode=comm`）：
选实体 → 选数组路径 → 选唯一键字段（通常是 `id`）→ 把源字段对应到 16 个固定列。

**固定字段表 `attr_comm_records`：**

| 列 | 类型 | 说明 |
|---|---|---|
| `my_number` | TEXT | 我方号码（微信 / QQ 场景可留空） |
| `party_number` | TEXT | 对方号码 |
| `party_place` | TEXT | 对方号码归属地 |
| `party_name` | TEXT | 对方姓名 |
| `time` | TEXT | 通讯时间 `YYYY-MM-DD HH:MM:SS` |
| `location` | TEXT | 通讯地点 |
| `msg_type` | TEXT | 消息类型 |
| `channel` | TEXT | 数据来源（call / sms / wechat / qq …） |
| `call_type` | TEXT | 呼叫类型 |
| `duration` | INTEGER | 时长（秒） |
| `cost` | REAL | 金额（元） |
| `content` | TEXT | 消息内容 |
| `image_path` | TEXT | 图片路径（图片消息的文件路径 / URL） |
| `location_coordinate` | TEXT | 我的坐标 |
| `party_isp` | TEXT | 对方运营商 |
| `party_coordinate` | TEXT | 对方坐标 |

**列名与类型由系统固定**（不受前端勾选影响），因此 `duration` 恒为整数、`cost` 恒为数值，
聚合查询不会因列类型被勾错而失效；建表时自动创建 `time`、`(party_number,time)`、
`(party_name,time)`、`(location,time)` 四个索引。

**配置要点：**

- 每个目标列既可以**选数组里的字段名**，也可以**直接填固定值**
  （如 `channel` 填 `wechat`、`my_number` 填自己的号码）；输入框边框绿=源列 / 橙=固定值，
  也可加 `=` 前缀强制指定固定值
- `time` 为唯一必填映射项；未填写的目标列保持为空
- 值转换：`2026-09-01T17:24:33+08:00` / `2026/9/1 17:24` / 时间戳 → `YYYY-MM-DD HH:MM:SS`；
  时长支持 `27秒`、`3分53秒`、`1小时2分3秒`、`3分53`、`1小时30`、`3:53`（分:秒）、
  `1:02:03`（时:分:秒）、`233`、`27s`、`3m53s` 等写法，自动换算为**秒**
- **「对比最近条数」是去重窗口**：每次采集回查最近 N 条历史记录并按唯一键比对，
  命中则更新、未命中才插入（通讯模式默认 1000）。采集时还会自动放大到至少 2 倍本次条数，
  所以即使设小也不会重复写入本次数据

#### 21.2 查询 API（`comm.py`）

```
GET|POST /api/ha_data_store/comm?type=xxx&key=你的APIKey
```

| type | 说明 | 关键参数 |
|---|---|---|
| `records` | 明细列表 | `sort` / `order` / `limit` / `offset` / `content_len` |
| `daily_regions` | 📅 **每日通讯与地点**（与足迹 `daily_regions` 同形）：按日期返回每日通讯指标 + 省市县分层 | `start` / `end`（YYYY-MM-DD 闭区间，可留空=全部）、`level=province\|city\|district`（默认 city）、`fill=1` 补齐空缺日期 |
| `city_drilldown` | 🪜 **通讯逐级下钻**（与足迹 `city_drilldown` 同形）：全部→年→月→日→小时，每桶返回通讯指标 + 省市县分层 | `scope=all\|year\|month\|day`、`value`（year=YYYY；month=YYYY-MM；day=YYYY-MM-DD）、`level`（默认 city）、`fill=1` 补齐空桶 |
| `dates` | 哪些日期有数据（每天条数 / 时长 / 金额 / 联系人数） | 任意过滤 |
| `stats` | ★ **统计分析**：按时间粒度分组汇总，每桶含条数 / 时长 / 金额 / 去重联系人数 / 活跃天数 / 平均时长，并附 `total`（合计）与可选 `avg_per_bucket`（每桶均值） | `granularity=year\|quarter\|month\|week\|day\|hour\|weekday`、`sort=time\|value`、`order`、`by`、`limit`、`fill`、`with_total`、`with_avg` |
| `crosstab` | ★ **交叉汇总**：行维度 × 列维度 的度量矩阵（如「按消息类型汇总各联系人的条数与时长」） | `rows`（1~3 个维度，逗号分隔）、`cols`（0~1 个，留空只输出行合计）、`metric=count\|duration\|cost`、`limit` / `col_limit` |
| `onthisday` | ★ **历史上的今日**：按「月日相同」筛选历年同一天的数据，再按 `mode` 输出（详见下节） | `mode=stats\|ranking\|parties\|records\|crosstab`、`date`（基准日）、`years` / `min_year` / `max_year` / `exclude_current`、`at` / `window` / `hour` |
| `compare` | ★ **周期对比**：当前周期 vs 上一周期（环比）vs 去年同期（同比），直接返回差值与增长率 | `period=day\|week\|month\|quarter\|year`、`date`（基准日）、`compare=prev\|yoy\|both` |
| `contact` | ★ **联系人档案**：某号码 / 姓名的完整画像（总量 / 首末通讯 / 多久没联系 / 平均间隔 / 各维度分布 / 最近明细） | `party_number` 或 `party_name`（必填其一）、`recent` / `top_days` / `months` |
| `longest` | **单次 Top N**：最长通话 / 最高金额（按单条记录排序，区别于按人聚合的排行榜） | `by=duration\|cost`、`order`、`limit` / `offset` |
| `quality` | **数据质量检查**：时间为空 / 格式异常 / 时长与金额异常 / 内容为空 / 图片缺路径 + 疑似重复 + 时间覆盖 | `dup_limit` |
| `meta` | **数据概览**：表结构、总量、时间跨度、去重联系人数、维度取值清单（供前端下拉与健康检查） | 任意过滤 |
| `ranking` | 排行榜：`granularity` 指定粒度 + `period` 指定年/月/日后按维度排名；不填 `period` 即全部数据排名 | `dimension`、`by=count\|duration\|cost` |
| `trend` | 趋势序列（按时间桶统计，`fill=1` 补零） | `granularity=day\|month\|year\|hour\|weekday` |
| `summary` | 汇总统计（总量 / 首末时间 / 总时长 / 总金额 / 联系人数 / 活跃天数 + 各维度分布） | 任意过滤 |
| `parties` | 联系人清单（按对方号码聚合，含首末通讯时间） | `by`、`limit` / `offset` |
| `places` | 通讯地点清单 | `limit` / `offset` |
| `heatmap` | 星期 × 小时分布 | 任意过滤 |

**通用过滤参数**（所有 type 均支持，多值参数逗号分隔）：

| 参数 | 说明 |
|---|---|
| `date` / `month` / `year` | 单日 / 单月 / 单年 |
| `start` / `end` | 自定义区间（含边界，`YYYY-MM-DD` 或 `YYYY-MM-DD HH:MM:SS`） |
| `party_numbers` / `my_numbers` / `numbers` | 对方号码 / 我方号码 / 任一方号码（多值） |
| `party_names` / `places` / `party_places` | 姓名 / 通讯地点 / 归属地（多值，模糊匹配） |
| `channels` / `msg_types` / `call_types` | 数据来源 / 消息类型 / 呼叫类型（多值） |
| `keyword` | 消息内容模糊匹配 |
| `min_duration` / `max_duration` / `min_cost` / `max_cost` | 时长（秒）与金额（元）区间 |
| `fields` | **只返回指定列**（逗号分隔，如 `time,party_number,duration,content`）；留空 = 全部列。对 `records` / `onthisday&mode=detail` / `longest` / `contact` 的明细生效 |
| `type_name` | 数据表对应的属性类型名。**一般无需填写**——留空时自动解析（顺序见 [21.7](#217-历史今日--ha-实体)）；仅在需要明确指向某张表时才显式传参 |

**示例：**

```
# 某天某人
/api/ha_data_store/comm?type=records&date=2026-09-01&party_names=张三&key=xxx

# 指定号码在 9 月哪些日期有数据
/api/ha_data_store/comm?type=dates&month=2026-09&party_numbers=13800000000&key=xxx

# 每日通讯与地点（省市县分层）/ 通讯逐级下钻
/api/ha_data_store/comm?type=daily_regions&start=2026-12-01&end=2026-12-31&level=city&key=xxx
/api/ha_data_store/comm?type=city_drilldown&scope=all&level=province&key=xxx

# 2026-09 按姓名排行（按通话时长）
/api/ha_data_store/comm?type=ranking&granularity=month&period=2026-09&dimension=party_name&by=duration&limit=20&key=xxx

# 9 月每日趋势（缺失日期补 0）
/api/ha_data_store/comm?type=trend&granularity=day&month=2026-09&fill=1&key=xxx

# 全部数据按年汇总 / 按年月汇总
/api/ha_data_store/comm?type=stats&granularity=year&key=xxx
/api/ha_data_store/comm?type=stats&granularity=month&key=xxx

# 指定年 → 按月汇总（缺失月份补 0）
/api/ha_data_store/comm?type=stats&granularity=month&year=2026&fill=1&key=xxx

# 指定年月 → 按日汇总（并返回每桶均值）
/api/ha_data_store/comm?type=stats&granularity=day&month=2026-09&with_avg=1&key=xxx

# 指定号码 / 姓名（支持多值）按年 / 按年月 / 按年月日汇总
/api/ha_data_store/comm?type=stats&granularity=year&party_numbers=13800000000,13900000000&key=xxx
/api/ha_data_store/comm?type=stats&granularity=month&party_names=张三,李四&key=xxx
/api/ha_data_store/comm?type=stats&granularity=day&month=2026-09&party_names=张三&key=xxx

# 通讯时长最多的前 5 个月（sort=value 默认降序）
/api/ha_data_store/comm?type=stats&granularity=month&sort=value&by=duration&limit=5&key=xxx
```

**`stats` 与 `trend` 的区别**：`trend` 只给「时间桶 + 条数/时长/金额」，用于画折线；
`stats` 额外给「去重联系人数 / 活跃天数 / 平均时长」，并在响应里返回合计行与每桶均值，
`sort=value` 时可按指标（`by=count|duration|cost`）取 Top N 时间桶。
`granularity` 支持别名与中文（`年` / `月` / `日` / `季度` / `周` / `yyyy` / `ym` / `ymd`），
也支持 `period` 参数（如 `period=2026-Q3`、`period=2026-W35`）。

#### 21.3 历史上的今日（`onthisday`）

按「月日相同」筛选**历年同一天**的记录，再按 `mode` 输出五种视角：

| mode | 用途 |
|---|---|
| `stats` | 历年今日汇总：`granularity=year`（每年今日）/ `month`（每年该月）/ `day`（每年该日），默认 `year` |
| `detail` | ★ **详细明细**：返回跨年份的**逐条记录**（扁平列表），并附带 `total`（匹配总数）、`year_summaries`（各年汇总）与 `summary`（总体汇总） |
| `ranking` | 历年今日排行榜：`dimension` + `by` |
| `parties` | 历年今日联系人汇总：对方号码 / 姓名 + 条数 / 时长 / 金额 / 首末时间 |
| `records` | 历年今日明细：可用 `at` / `window` / `hour` 限定时刻，如「此刻」 |
| `crosstab` | 历年今日交叉汇总：`rows` × `cols` |

专用参数：

| 参数 | 说明 |
|---|---|
| `date` | 基准日：`09-29` 或 `2026-09-29`；留空 = 今天 |
| `years` | 只看这些年份，多值：`2024,2025` |
| `min_year` / `max_year` | 年份范围 |
| `exclude_current=1` | 排除今年，只看往年 |
| `at` | 只看某时刻：`17:24`，或 `now`（此刻） |
| `align` | 时刻**对齐**：`hour`（整点）/ `30` / `15` / `5` / `min`。`at=now&align=hour` → 现在 09:02 取 **09:00~10:00** |
| `hours` / `minutes` | 自对齐后起点向后的**跨度**：`align=hour&hours=2` → 09:00~11:00；`at=09:02&minutes=30` → 09:02~09:32 |
| `window` | 以 `at` 为中心的分钟窗口：`at=17:24&window=30` → 17:24 ± 30 分钟 |
| `hour` | 按时段筛选：`9` / `9,10` / `9-18` |
| `limit` / `offset` | `detail` 模式：明细条数与偏移（默认 100 / 0，上限 1000） |
| `sort` / `order` | `detail` 模式：明细排序字段与方向（默认 `time` / `desc`） |
| `with_years=0` / `years_limit` | `detail` 模式：不附带各年汇总 / 最多汇总年数（默认 20） |

> 注意：`month` / `start` / `end` 这类时间区间参数在「历史今日」中**不生效**（`date` 已被用作基准日），
> 请改用 `years` / `min_year` / `max_year`。其余通用过滤（号码 / 姓名 / 消息类型 / 地点 / 归属地 /
> 呼叫类型 / 关键词等）均可叠加。`type=anniversary` 与 `type=onthisday` 等价。

```
# 历年今日逐条明细（rows 即每条记录，另附各年汇总与总体汇总）
/api/ha_data_store/comm?type=onthisday&mode=detail&key=xxx

# 分页取明细，每条内容截断到 200 字
/api/ha_data_store/comm?type=onthisday&mode=detail&limit=50&offset=50&content_len=200&key=xxx

# 只看和张三有关的历年今日明细
/api/ha_data_store/comm?type=onthisday&mode=detail&party_names=张三&key=xxx

# 历年今日按年汇总（每年一条）
/api/ha_data_store/comm?type=onthisday&key=xxx

# 2025 年的今日，按日看
/api/ha_data_store/comm?type=onthisday&granularity=day&year=2025&key=xxx

# 历年今日，谁联系得最多（按通话时长）
/api/ha_data_store/comm?type=onthisday&mode=ranking&dimension=party_name&by=duration&key=xxx

# 历年今日的联系人汇总（只看张李二人）
/api/ha_data_store/comm?type=onthisday&mode=parties&party_names=张三,李四&key=xxx

# 「此刻」历年今天都在做什么
/api/ha_data_store/comm?type=onthisday&mode=records&at=now&window=60&key=xxx

# 历年今日的「本小时」（现在 09:02 → 09:00~10:00）
/api/ha_data_store/comm?type=onthisday&mode=records&at=now&align=hour&key=xxx

# 历年今日「最近 2 小时」／ 指定起点起算的 30 分钟
/api/ha_data_store/comm?type=onthisday&mode=records&at=now&align=hour&hours=2&key=xxx
/api/ha_data_store/comm?type=onthisday&mode=records&at=09:02&minutes=30&key=xxx

# 历年今日：按消息类型 × 联系人 交叉汇总通话时长
/api/ha_data_store/comm?type=onthisday&mode=crosstab&rows=msg_type&cols=party_name&metric=duration&key=xxx
```

#### 21.4 交叉汇总（`crosstab`）

不限「历史今日」，对全部（或指定范围的）数据生效，用于「按某维度汇总另一维度」：

```
/api/ha_data_store/comm?type=crosstab&rows=msg_type&cols=party_name&metric=count&key=xxx
/api/ha_data_store/comm?type=crosstab&rows=location,call_type&metric=duration&key=xxx
```

可用维度（`rows` / `cols` 通用）：`msg_type`、`location`、`party_place`、`call_type`、
`party_name`、`party_number`、`channel`、`my_number`。
`rows` 支持 1~3 个（多维度用 ` | ` 拼接为键），`cols` 最多 1 个（留空则只输出各行合计）。
返回 `row_keys` / `col_keys` / `matrix` / `row_metric` / `col_metric` / `grand_total`，可直接渲染表格。

#### 21.5 分析类接口（compare / contact / longest / quality / meta）

**周期对比 `compare`** —— 环比与同比一次拿全：

```
# 本月 vs 上月 vs 去年同期
/api/ha_data_store/comm?type=compare&period=month&key=xxx

# 指定基准日、只看同比
/api/ha_data_store/comm?type=compare&period=day&date=2026-09-29&compare=yoy&key=xxx

# 只看与张三的对比
/api/ha_data_store/comm?type=compare&period=month&party_name=张三&key=xxx
```

返回 `current` / `previous` / `yoy`（各含 `count` / `duration` / `cost` / `party_count` /
`active_days` / `label` / `start` / `end`）与 `diff`（差值与增长率 `*_pct`）。
`period=year` 时同比不适用，返回 `yoy: null`。

**联系人档案 `contact`** —— 给号码或姓名，拿完整画像：

```
/api/ha_data_store/comm?type=contact&party_number=13800000000&key=xxx
/api/ha_data_store/comm?type=contact&party_name=张三&month=2026-09&key=xxx
```

返回 `total`（总量 / 首末通讯 / 平均时长 / 活跃天数）、`days_since_last`（多久没联系）、
`span_days`、`avg_interval_days`（平均联系间隔）、`by_hour` / `by_weekday` / `by_month` /
`by_channel` / `by_msg_type` / `by_call_type`、`top_days`（联系最多的日子）与 `recent`（最近明细）。

**单次 Top N `longest`** —— 单条记录排行，区别于按人聚合的排行榜：

```
/api/ha_data_store/comm?type=longest&by=duration&limit=20&key=xxx
/api/ha_data_store/comm?type=longest&by=cost&party_name=张三&key=xxx
```

**数据质量 `quality`**：

```
/api/ha_data_store/comm?type=quality&key=xxx
```

`issues` 每项含条数与占比：时间为空、时间格式异常、既无号码也无姓名、时长为 0 / 为负 /
超 24 小时、金额为负、内容为空、图片消息缺路径；另有 `duplicates`（疑似重复：同 时间 +
号码 + 内容 出现多次）、`coverage`（活跃天数 / 跨度天数 / 覆盖率）与 `ok`（严重项是否全为 0）。

**数据概览 `meta`**：

```
/api/ha_data_store/comm?type=meta&key=xxx
```

返回表名、列清单、总量、时间跨度、`days_since_last`，以及 `values`（实际存在的渠道 /
消息类型 / 呼叫类型 / 归属地 / 地点及各自条数）与 `years` / `months` 清单——
适合给前端下拉当数据源，也能快速判断采集是否正常。

#### 21.6 历史今日（`onthisday`）· 通讯 / 设备 / 环境

「历史今日」已抽为独立模块 `onthisday.py`，一套代码同时服务三类数据源：

| source | 数据表 | 时间列 | 指标 | 维度 |
|---|---|---|---|---|
| `comm` | `attr_<type_name>` | `time` | 条数 / 通话时长 / 金额 | 对方姓名 / 号码、地点、归属地、消息类型、呼叫类型、来源、我方号码 |
| `device` | `device_history` | `on_time` | 开关次数 / 运行时长 / 用电(kWh) / 平均时长 | 实体 / 名称 / 房间 |
| `env` | `env_<metric>` | `datetime` | 采样数 / 平均值 / 最大值 / 最小值 | 实体 / 名称 / 房间 |

```
GET|POST /api/ha_data_store/onthisday?source=comm|device|env&key=你的APIKey
```

**通用参数**（三类通用）：

| 参数 | 说明 |
|---|---|
| `source` | 数据源：`comm`（默认）/ `device` / `env` |
| `date` | 基准日：`09-29` 或 `2026-09-29`；留空 = 今天 |
| `years` / `min_year` / `max_year` / `exclude_current` | 只看指定年份 / 年份范围 / 排除今年 |
| `at` / `align` / `hours` / `minutes` / `window` / `hour` | 时刻筛选（`at=now&align=hour` → 09:00~10:00） |
| `mode` | `stats`（默认）/ `detail` / `ranking` / `crosstab` |
| `limit` / `offset` / `sort` / `order` / `fields` / `content_len` | 明细分页、排序与字段筛选 |
| `drop_fields` | **黑名单**：从明细中剔除指定列（逗号分隔）。优先级低于 `fields`（两者同时给出时以 `fields` 为准）；未裁剪时默认返回全部列 |
| `env_by_room` | **仅 env 源**：`1`（默认）= 明细按「房间 × 时间点」聚合（一个房间一行、多种指标成列）；`0` = 平铺，此时每行附带 `metric` 字段。详见 21.7.1 |
| `limit` | 分页条数：**只设默认值、不设上限**。缺省 = 默认条数（明细类 100），`0` 或负数 = **不限条数**，其余按传入值返回 |
| `room_bucket` | 配合 `env_by_room`：时间聚合精度（分钟，默认 `1`）；`0` = 精确到秒不合并 |

**数据源专属**：`comm` 的类型名一般无需填写（自动解析，见 21.7）；`device` 用 `entity_ids` / `rooms` / `names`；
`env` 用 `env_metric`（`temperature` / `humidity` / `pm25` / `co2` / `power` / `sensor`；
留空 = 合并所有存在的指标表，均值按采样数加权）与 `entity_ids` / `rooms`。

> ⚠️ **`metric` 是交叉汇总的「测度」参数**（`count` / `duration` / `max_value` …），
> 与环境指标不是同一个东西——环境指标请用 `env_metric`。
> （为兼容，`metric` 的取值恰好是环境指标名时也会生效；取 `count` 之类的测度值会被忽略。）

```
# 去年今天设备开了多久、用了多少电（按日）
/api/ha_data_store/onthisday?source=device&date=2025-09-29&mode=stats&granularity=day

# 历年今日的设备排行（按用电）
/api/ha_data_store/onthisday?source=device&mode=ranking&dimension=name&by=energy

# 历年今日客厅温度的平均值与极值
/api/ha_data_store/onthisday?source=env&env_metric=temperature&room=客厅

# 「此刻」历年今日的设备开关明细（只取三列）
/api/ha_data_store/onthisday?source=device&mode=detail&at=now&align=hour&fields=on_time,name,duration
```

> **与通讯版的兼容**：`/api/ha_data_store/comm?type=onthisday&...` 仍然可用，内部会委托到
> 同一个模块（固定 `source=comm`）。旧的 `mode=records` / `mode=parties` 会自动映射为
> `detail` / `ranking`（`dimension=party_number`）。

#### 21.7 历史今日 · HA 实体

| 实体 | 说明 |
|---|---|
| `sensor.ha_data_store_today_in_history` | 状态 = 三类数据的记录总数。属性含 **`comm` / `device` / `env` 三个节点**，每个节点有 `count`（总数）、`summary`（总体汇总）、`years`（各年汇总）、`detail`（逐条明细，每类最多 10 条）、`metrics` / `dimensions`（可用指标与维度说明）。**每整点自动刷新一次**，设置实体变化时立即刷新（不参与 HA 轮询） |
| `text.ha_data_store_today_in_history_set` | 时间范围设置，写法 **`<时间>,<前后分钟>`**：`01,80` = 01:00 前后 80 分钟、`now,60` = 此刻前后 60 分钟、`09:02,30` = 09:02 前后 30 分钟；**留空 = 全部数据**。等价于接口的 `at=<时间>&window=<分钟>`。写入后传感器**立即重算三个节点**；重启后由 `RestoreEntity` 保持设置 |
| `text.ha_data_store_comm_type_name` | 通讯数据表类型名（对应表名 `attr_<类型名>`）。**留空 = 自动探测** `attr_type_defs` 中 `mode=comm` 的类型名（优先取数据表已存在者），通常无需设置；存在多张通讯表时用它明确指向其中一张。影响历史今日（`comm` 源）、传感器与通讯查询 API 的默认类型名 |

传感器直接复用本模块的查询实现（`run_onthisday_query`），因此与 API 口径完全一致。
某一类数据源的表不存在时，该节点只返回 `error`，不影响其它两类（`warnings` 会列出原因）。

**明细呈现方式**（只作用于 `detail`，`summary` / `years` 等汇总不受影响）：

| 数据源 | 排序字段 | 明细形态 |
|---|---|---|
| `comm` | `time` | 剔除 `id` / `datetime` / `extra_json` / `name` / `room` / `updated_at` 六个通用元数据列，保留全部通讯业务字段（含 `entity_id`） |
| `device` | `on_time` | 不裁剪（保留全部列） |
| `env` | `datetime` | **按「房间 × 时间点」聚合**——一个房间一行，各指标独立成列（见下） |

通讯用**排除列表**（`drop_fields`）而非白名单，因此将来表里新增列会自动保留。

#### 21.7.1 环境明细：一个房间的多种数据

环境数据分布在多张表（`env_temperature` / `env_humidity` / `env_pm25` / `env_co2` /
`env_power` / `env_sensor`）。若逐条平铺，不同指标的值会混在同一个 `value` 列里而
**无法区分指标**：

```yaml
# 平铺（API 默认）：哪个是温度、哪个是湿度看不出来
- {datetime: '2026-09-29 10:00:00', room: 客厅, value: 25.0}
- {datetime: '2026-09-29 10:00:00', room: 客厅, value: 58.0}
```

传感器改为按「房间 × 时间点」聚合，每个指标独立成列：

```yaml
env:
  count: 535          # 采样总数（与聚合前口径一致）
  group_count: 54     # 聚合后的行数（房间 × 时间点）
  room_count: 10
  rooms: [主卧, 次卧, 客厅, 厨房, ...]
  metric_names: [temperature, humidity, pm25, co2]
  summary:                        # 按指标分组——各指标量纲不同，混算没有意义
    count: 535                    # 采样总数（跨指标求和仍有意义：采了多少条）
    by_metric:
      temperature: {count: 90, avg_value: 24.5, max_value: 26.1, min_value: 19.8}
      humidity:    {count: 90, avg_value: 57.2, max_value: 68.0, min_value: 45.0}
      pm25:        {count: 90, avg_value: 35.1, max_value: 52.0, min_value: 18.0}
  years:
    - year: '2026'
      count: 400
      by_metric: {temperature: {...}, humidity: {...}, pm25: {...}}
  detail:
    - {room: 客厅, datetime: '2026-09-29 10:00:00', temperature: 25.0, humidity: 58.0, pm25: 35.0}
    - {room: 次卧, datetime: '2026-09-29 10:00:00', temperature: 24.3, humidity: 56.0, pm25: 28.0}
```

**`summary` / `years` 同样按指标分组**（无论明细是否聚合）。温度 25、湿度 58、CO₂ 800
混在一起求平均得到 46.99——这个数字不代表任何东西，所以顶层只保留 `count`（采样总数），
`avg_value` / `max_value` / `min_value` 一律放进各指标内部。comm / device 各表量纲一致，
沿用原有结构不变。

**分页与截断**：`count` 是**本页**行数，`total` 是采样总数，`group_count` 是聚合后的总行数
（房间 × 时间点）。响应含 `truncated`（是否还有未返回的行）与 `remaining`（未返回行数），
不必再靠数数判断。

> **`limit` 只设默认值、不设上限**：
> - 不传 → 用默认条数（明细类 100）
> - 传 `limit=0`（或负数）→ **不限条数，一次返回全部**
> - 传其它值 → 按该值返回，**不会被钳制**
>
> 响应里的 `limit_max` 恒为 `null`，表示无上限。数据量大时可配合 `offset` 翻页。

> ⚠️ **低频指标容易被挤出窗口**：温度湿度每批 12 条、`power` 每批只有 1 条（它是「全屋」总表）。
> 时间倒序排列时，`limit` 偏小的查询会先被高频指标占满，看起来像"power 少了"——实际是分页截断。
> 只想看某个指标时用 `env_metric` 筛选（如 `env_metric=power`），或把 `limit` 调大（上限 1000）。

**`summary.by_metric` 的键与 `tables` 一一对应**——包括**存在但当前筛选下无数据**的指标，
它们以 `{count: 0, avg_value: null, max_value: null, min_value: null}` 占位。
这样一眼就能区分"这个指标没采到数据"和"它被漏统计了"（后者曾经发生过：空指标被静默跳过）。
聚合值用 `null` 而非 `0`：没有采样 ≠ 采样值恰好是 0（温度 0℃ 是有效读数）。

按年的 `years[].by_metric` 则**只列该年有数据的指标**——年份维度上补空没有意义。

- **`room_bucket`**：时间聚合精度（分钟，默认 1）。同一房间同一分钟内的多条采样取平均，
  因此各指标表的时间戳差几秒也能对齐到同一行；设 `0` = 精确到秒不合并
- 同一房间有多个同类传感器时，该指标取这些采样的**平均值**
- `room` 为空的环境记录单独成行（房间显示为空字符串）
- `total` / `count` 仍是**采样总数**，与聚合前一致；`returned` 才是聚合行数
- 排序为「时间倒序，同一时刻按房间名正序」

**API 与传感器默认都用聚合格式**，直接请求即可：

```
/api/ha_data_store/onthisday?source=env&mode=detail&key=xxx
```

需要旧的平铺格式时传 `env_by_room=0`，此时每行会附带 **`metric`** 字段标明指标名，
否则同一条记录的 `value` 看不出是温度还是湿度：

```json
{"datetime": "...12:30:00", "room": "次卧", "value": 24.8, "metric": "temperature"}
```

`metric` 在平铺模式下**总会附带**（即使指定了 `fields` 白名单），因为缺了它就无法分辨指标。
聚合模式下 `fields` / `drop_fields` 不适用（列由数据动态决定）。

传感器的开关是类常量 `DETAIL_ENV_BY_ROOM`（默认 `True`）。

**通讯类型名的解析顺序**（见 `comm.resolve_comm_type_name`）：

1. 显式 `type_name` 参数（**一般无需填写**，需要明确指向某张表时才传）
2. `text.ha_data_store_comm_type_name` 实体的设置值
3. **自动探测**：`attr_type_defs` 中 `mode='comm'` 且**数据表已存在**的类型名（按名称排序取首个）
4. `attr_type_defs` 中 `mode='comm'` 的类型名（表尚未建，至少给出正确的名字）
5. 默认 `comm_records`

第 3 步意味着：在「属性提取」里用了自定义类型名（如 `my_phone`）也**无需任何额外配置**即可查询；
若表确实不存在，报错信息会列出已登记的通讯类型名，便于定位。

前两步由 **传感器、通讯查询 API（`/api/ha_data_store/comm`）、历史今日 API
（`/api/ha_data_store/onthisday`）共用同一实现**（`comm.read_comm_type_name_setting` 读实体、
`comm.resolve_comm_type_name` 做探测），因此三处口径必然一致——不会出现「传感器认得设置、
API 却不认」的情况。响应体里的 `type_name` 回显的是**实际生效值**（含自动探测结果）。

属性结构示例：

```yaml
state: 7                     # 三类记录总数
on_this_day: "09-29"
base_date: "2026-09-29"
range: "全天（不限定）"        # 或 "01:00 ± 80 分钟"（随设置实体变化）
at: ""                       # 设置解析出的时刻（"01:00" / "now"）
window: 0                    # 设置解析出的前后分钟数
exclude_entities: []         # 生效的排除实体（见 21.8）
exclude_count: 0
comm:
  count: 3
  summary: {count: 3, duration: 443, cost: 0, ...}
  years: [{year: "2026", count: 1, ...}, ...]
  detail: [{time: "...", party_name: "...", duration: 90, ...}, ...]
  metrics: {count: "条数", duration: "通话时长(秒)", cost: "金额(元)"}
  dimensions: [party_name, party_number, ...]
device:
  count: 2
  summary: {count: 2, duration: 7200, energy: 1.5, ...}
  detail: [...]
env:
  count: 2
  summary: {count: 2, avg_value: 25.5, max_value: 26, min_value: 25}
  detail: [...]
```

**DB 浏览器入口**：API 工具 → 查询类型新增两个分组：
- 「📞 通讯数据查询」除明细 / 日期 / 排行 / 趋势 / 汇总 / 联系人 / 地点 / 时段外，另有
  6 个统计分析入口、交叉汇总、周期对比、联系人档案、单次 Top N、数据质量、数据概览
- 「📜 历史上的今日」5 个入口（汇总 / 排行榜 / 联系人汇总 / 明细 / 交叉汇总）
- 「📜 历史今日 · 设备 / 环境」8 个入口（设备 / 环境 × 汇总 / 明细 / 排行 / 交叉汇总）

选中后参数区按类型（及预设）动态渲染，粒度与条件均可再改。

#### 21.8 排除实体（传感器与 API 共用）

在 **系统配置 → 📜 历史今日** 中维护一份**排除实体**清单
（存 `api_settings.today_in_history_exclude_entities`），被排除的 `entity_id`
不参与历史今日的**任何数据源、任何 mode** 的统计：

- 对 **API**（`/api/ha_data_store/onthisday`）与 **传感器**
  （`sensor.ha_data_store_today_in_history`）**同时生效**
- 三类数据源（`comm` / `device` / `env`）都按各自的 `entity_id` 列过滤
- `entity_id` 为空的历史记录**不受影响**（不会被误排除）

页面提供三种添加方式：手动输入（逗号 / 换行，支持一次粘贴多个）、chips 列表点 ✕ 删除、
从候选实体列表（来源为 `device_history` / `env_*` / `attr_*` 的 `entity_id` 并集）搜索后 ➕ 添加。
保存后传感器立即刷新。

单次查询还可用参数 `exclude_entities` 临时追加排除项（多值，逗号分隔），与设置取**并集**：

```
# 临时排除某实体（不改变持久化设置）
/api/ha_data_store/onthisday?source=device&exclude_entities=switch.ac&key=xxx

# 与 entity_ids 叠加：先按 entity_ids 收窄，再剔除排除项（取交集）
/api/ha_data_store/onthisday?source=device&entity_ids=switch.a,light.b&exclude_entities=light.b&key=xxx
```

配置读写接口：

```
GET|POST /api/ha_data_store/onthisday/exclude      # 读 / 写排除清单
                                                   # POST body: {"exclude":[...]} 或 {"text":"a,b"}
GET      /api/ha_data_store/onthisday/entities     # 候选实体列表（供页面选择）
```

响应体会回显 `exclude_entities` / `exclude_count`，便于确认当前口径；传感器属性同样带这两项。

---

### 22. 数据导入 / 导出（CSV · JSON）

数据浏览页工具栏：**📥 导入数据**（把外部数据写进任意数据表）、**⬇️ 导出CSV ▾**（三档：仅导出表头 / 导出当前页（含排序与筛选）/ 导出全部内容（上限 20 万行））。

#### 22.1 导入流程（5 步）

| 步骤 | 说明 |
|---|---|
| ① 数据源 | 选择 CSV / JSON 文件（自动识别 UTF-8 与 GBK）或直接粘贴文本。CSV 自动嗅探分隔符（`,` `;` `\t` `\|`）、正确处理引号内的逗号与换行、可指定「首行是表头」；JSON 支持对象数组、`{"data":[...]}`、数组的数组。**大文本自动按行分片提交，无需自己拆分文件** |
| ② 目标表 | 任选已有表；可勾选「表不存在时自动建表」（按数据推断列类型）与「缺少的列自动创建」 |
| ③ 字段映射 | 以**目标列为基准**，每行填源列名或固定值（与通讯采集同一套交互，绿=源列 / 橙=固定值）。留空的目标列不写入 |
| ④ 写入模式 | **追加** / **Upsert**（勾选唯一键列，可多列组合）+ 日期时间规范化、数值清洗开关 |
| ⑤ 执行 | 🧪 试运行（不写库，只回报将新增/更新多少行、会建哪些表列）/ ▶ 开始导入 / ⬇️ 下载目标表空模板 |

结果报告包含新增 / 更新 / 失败数、耗时、建表与补列明细，以及最多 50 条错误行（带行号）。

#### 22.2 值转换（基础层，可分别关闭）

| 输入 | 输出 |
|---|---|
| `¥1,234.50` / `12.5元` | `1234.5` / `12.5` |
| `2026/9/1 17:24` / `2026年9月1日` | `2026-09-01 17:24:00` / `2026-09-01 00:00:00` |
| 空单元格 | 可空列 → NULL；`NOT NULL` 列 → 该列的 DDL 默认值 |

> 中文时长（`3分53秒`）不在本模块的转换范围内，如需请用通讯采集模式。

#### 22.3 接口

```
POST /api/ha_data_store/import/parse       解析数据源文本（列名 + 全部行 + 前 20 行预览）
POST /api/ha_data_store/import             单批导入（支持 dry_run 试运行）
GET  /api/ha_data_store/import/template?table=xxx    下载目标表空模板 CSV
GET  /api/ha_data_store/export/csv?table=xxx&scope=header|page|all
                                                  scope 默认 all；page 模式可带 page/page_size/order_by/order_dir/filter（与数据浏览同口径）；all 上限 20 万行
```

**大文件处理**：解析只回传列名、总行数与前 20 行预览（**不回传全量数据**）；
导入时前端把文本按行切片（每片约 200 万字符、各片自带表头）分多次提交，避免超出 HA 的请求体上限（约 16 MB），
切片时不会切断引号内的跨行字段。服务端**流式解析**并按每 2000 行一批写入，内存占用与总行数无关；
整批失败时自动降级为逐行重试并记录失败行，不会因一行错误丢掉整批。

**安全**：表名 / 列名白名单校验 + 严格参数化写入；核心配置表（`api_keys`、`entity_configs`、
`attr_type_defs`、`push_targets` 等 11 张）与 `sqlite_*` 系统表禁止导入；
写操作受「数据库修改」开关约束。

---

### 23. 个人账单（查询 / 分析 / 备注）

> v5.0.0 新增，**独立模块** `personal_bill.py` + 新表 `personal_bills`。
> 把支付宝 / 微信导出的账单落库，并提供一整套**多维度查询**与**多维分析**接口
> （42 类查询 + 8 个写/辅助接口）。

#### 23.1 表结构 `personal_bills`

| 列 | 类型 | 含义 |
|---|---|---|
| `source` | TEXT | 数据来源（支付宝 / 微信支付 …） |
| `bill_time` | TEXT | 交易时间 `YYYY-MM-DD HH:MM:SS` |
| `bill_no` | TEXT | 交易单号 |
| `category` | TEXT | 交易类型 |
| `direction` | TEXT | 收支方向（收入 / 支出 / 不计收支） |
| `pay_method` | TEXT | 收/支方式 |
| `amount` | REAL | 金额 |
| `counterparty` | TEXT | 对方 |
| `counterparty_bill_no` | TEXT | 对方单号 |
| `counterparty_account` | TEXT | 对方账号 |
| `status` | TEXT | 交易状态 |
| `product` | TEXT | 商品说明 |
| `remark` | TEXT | 备注（导入来源） |
| `note` | TEXT | **备注（可编辑，支持 POST 修改）** |
| `created_at` | TEXT | 入库时间 |

> `year` / `day` / `month_day` **不单独建列**，统一从 `bill_time` 用
> `substr` / `strftime` 派生（年 / 年月 / 年月日 / 小时）。

**建表**：`ensure_tables()` 在启动时调用（幂等）：`CREATE TABLE IF NOT EXISTS`
+ 逐列 `ALTER TABLE` 补列 + 5 个索引（`bill_time`、`(source,bill_time)`、
`(category,bill_time)`、`(direction,bill_time)`、`(counterparty,bill_time)`）。

**导入账单**：用「[22. 数据导入 / 导出](#22-数据导入--导出csv--json)」把
CSV 映射到这些列即可（不在导入保护名单内）。整理账单时可直接把目标列名做成表头
（`source,bill_time,bill_no,…,note,created_at`），导入即可 1:1 映射。

#### 23.2 查询 / 分析接口（独立路径）

```
GET /api/ha_data_store/bill?type=<type>&key=你的APIKey
```

> 注意：账单查询**不走** `/api/ha_data_store/query`，而是独立路径
> `/api/ha_data_store/bill`。

**公共过滤参数**（所有类型通用）：

| 参数 | 说明 |
|---|---|
| `source` / `category` / `direction` / `pay_method` / `status` | 精确；**逗号分隔多值**（`IN`） |
| `counterparty` | 对方；**逗号分隔多值，每个各为一个条件**（OR 模糊）；`counterparty_exact=1` 精确 |
| `names` | `counterparty` 的等价别名（多名称） |
| `account` | 对方账号 / 对方单号（模糊）；`account_exact=1` 精确 |
| `bill_no` | 本单号 / 对方单号（模糊）；`bill_no_exact=1` 精确 |
| `keyword` | 商品 / 单号 / 对方 / 账号 模糊 |
| `date` / `month` / `year` / `start` / `end` | 时间维度与区间 |
| `month_day`(MM-DD) / `day_of_month`(DD) / `month_of_year`(MM) | 跨年周期过滤（如「指定月日哪些年有数据」） |
| `min_amount` / `max_amount` | 金额区间 |
| `fields` | **返回字段设置**（列白名单，逗号分隔；非法列忽略） |

**类型一览**：

| 分类 | type |
|---|---|
| 明细 / 定位 | `bill_history`、`bill_recent`、`bill_latest`、`bill_by_no`、`bill_by_account`、`bill_by_names`、`bill_split`、`bill_by_day`、`bill_daily_regions`、`bill_city_drilldown`、`bill_calendar`、`bill_periods`、`bill_options`、`bill_meta` |
| 聚合 / 分布 | `bill_summary`、`bill_group`、`bill_trend`、`bill_ranking`、`bill_top`、`bill_hour_dist`、`bill_weekday_dist`、`bill_dom_dist`、`bill_amount_dist`、`bill_status_dist`、`bill_product_top`、`bill_seasonal` |
| 对比 / 画像 | `bill_compare`、`bill_profile`、`bill_yoy`、`bill_month_day_years`、`bill_crosstab`、`bill_heatmap`、`bill_flow` |
| 深度分析 | `bill_first_last`、`bill_interval`、`bill_frequency`、`bill_netflow`、`bill_income_expense`、`bill_anomaly`、`bill_recurring`、`bill_fixed_cost`、`bill_percentile`、`bill_quality` |
| 备注 | `bill_notes` |

**`bill_periods`（数据可用性）多档返回**：`level` = `all|year|month|day`，
`mode` 控制详细程度：

| `mode` | 返回 |
|---|---|
| `minimal` 极简 | 只返回有数据的键（纯字符串数组） |
| `simple` 精简 | 键 + 笔数 |
| `normal` 一般 | 再含收入 / 支出 / 净额（默认） |
| `full` 完全 | 再含合计与首末时间 |

```bash
# 指定年月 → 哪些日有数据
GET /api/ha_data_store/bill?type=bill_periods&level=day&month=2025-10&mode=normal

# 指定月日 → 哪些年有数据（极简）
GET /api/ha_data_store/bill?type=bill_periods&level=year&month_day=10-09&mode=minimal
```

**常用示例**：

```bash
# 明细（多对方 + 只返回指定字段）
GET /api/ha_data_store/bill?type=bill_history&counterparty=美团,滴滴,京东&fields=bill_time,amount,counterparty&limit=50

# 多值分类汇总（每个输入值各一组，可带明细）
GET /api/ha_data_store/bill?type=bill_split&dim=counterparty&values=美团,滴滴,京东&detail=1&limit=20

# 指定日交易
GET /api/ha_data_store/bill?type=bill_by_day&date=2025-10-01

# 每日账单与地点（省市县分层 / 可补齐空缺日期）
GET /api/ha_data_store/bill?type=bill_daily_regions&start=2025-10-01&end=2025-10-31&level=city

# 账单逐级下钻（全部→年→月→日→小时）
GET /api/ha_data_store/bill?type=bill_city_drilldown&scope=all&level=province

# 按单号 / 账号
GET /api/ha_data_store/bill?type=bill_by_no&bill_no=2025041921001001020249316409&bill_no_exact=1
GET /api/ha_data_store/bill?type=bill_by_account&account=126.com

# 环比 / 同比（2025-10 vs 上月 / 去年同月）
GET /api/ha_data_store/bill?type=bill_compare&period=2025-10&granularity=month
GET /api/ha_data_store/bill?type=bill_compare&period=2025-10&granularity=month&yoy=1

# 交叉汇总 / 资金流向
GET /api/ha_data_store/bill?type=bill_crosstab&row_dim=category&col_dim=month
GET /api/ha_data_store/bill?type=bill_flow&from_dim=counterparty&to_dim=category

# 净现金流 / 金额分位数 / 异常大额 / 疑似订阅 / 固定开销
GET /api/ha_data_store/bill?type=bill_netflow&granularity=month
GET /api/ha_data_store/bill?type=bill_percentile
GET /api/ha_data_store/bill?type=bill_anomaly&dim=category&factor=5
GET /api/ha_data_store/bill?type=bill_recurring&dim=counterparty&min_count=6
GET /api/ha_data_store/bill?type=bill_fixed_cost&dim=counterparty&min_months=12
```

#### 23.3 写接口

```bash
# 单条 / 批量提交
POST /api/ha_data_store/bill/add     {"source":"微信支付","bill_time":"2026-09-01 12:30:00","amount":12.34,"note":"..."}
POST /api/ha_data_store/bill/batch   {"records":[ {...}, {...} ]}

# 修改（含备注）
POST /api/ha_data_store/bill/update  {"id":1,"note":"已对账"}
POST /api/ha_data_store/bill/update  {"ids":[1,2,3],"note":"报销中"}
POST /api/ha_data_store/bill/update  {"id":1,"fields":{"category":"餐饮","amount":66.6}}

# 单独提交备注（前台点开某条详单后按 id 直接写）
POST /api/ha_data_store/bill/remark  {"id":123,"note":"已对账"}
POST /api/ha_data_store/bill/remark  {"id":123,"note":"发票已上传","mode":"append"}

# 删除
DELETE /api/ha_data_store/bill/delete?id=1,2,3

# 可选值 / 备注候选
GET /api/ha_data_store/bill/types
GET /api/ha_data_store/bill/notes?note_keyword=对账&limit=50
```

**备注（`note`）**：

- `remark` = 导入来源的备注（只读语义）；`note` = 你自己的备注（可改）
- **单独提交**：`POST /bill/remark`，只带该条 `id` + `note`；支持 `ids` 批量与
  `mode=append` 追加
- **候选获取**：`GET /bill/notes` 返回去重备注 + 使用次数 + 首末时间，
  前台可渲染成**可点击的备选**（选中即用，不用手打）
- 过滤参数用 `note_keyword`；`bill_notes` 会在内部剔除通用 `keyword` 条件，
  避免把结果过滤空
- 更新接口 `POST /bill/update` 的可改列有**白名单**（除 `id` / `created_at` 外全部）

#### 23.4 前端（API 工具）

「🔗 API 地址生成器 → 查询类型」新增 4 个分组：

- **🧾 账单查询（明细 / 定位）**
- **🧾 账单分析（多维度分析）**
- **🧾 账单深度分析**
- **🧾 账单提交（写接口）**

选中后显示账单专属参数区（按类型动态渲染），其中：

- **返回字段 `fields` 为手动点选**（列复选框），无需手输列名
- `counterparty` 支持**逗号分隔多个**
- 备注相关：`bill_notes` 取候选、`bill_remark` 单独提交（提示区直接给出 POST 请求体）
- 生成的 URL 自动带选中的 API Key；写接口给出的地址 + JSON 请求体可直接复制使用

---

### 24. 实体编组（含前端调用说明）

把一组实体当成一个设备控制：编组状态按成员实时汇总，控制指令按成员所在域分派
（映射见 `const.py` 的 `ENTITY_GROUP_DOMAIN_SERVICE_MAP`）。每个启用编组投影成
**一个** HA 实体，实体域由「类型（kind）」决定，**与成员域无关**。

前端有四种用法，优先用 ①②（纯前端，不经过 HTTP）；只有需要读写编组配置时才用 ③④。

#### 24.1 实体域与 ID 规则

| 类型 kind | 实体域 | 实体 id 示例 |
|---|---|---|
| `lights` / `light` | light | `light.hds_eg_ke_ting` |
| `curtain` | cover | `cover.hds_eg_ke_ting` |
| `media` | media_player | `media_player.hds_eg_ke_ting` |
| `ac` | climate | `climate.hds_eg_ke_ting` |
| `socket` | switch | `switch.hds_eg_ke_ting` |
| `mixed`（混编）/ `device` / 未识别 | switch | `switch.hds_eg_ke_ting` |

- 编组 id 形如 `eg_ke_ting`；实体 object_id 固定为 `hds_eg_<去掉 eg_ 的后半段>`。
- **改名称 / 图标不换 entity_id；改 id 或改 kind 会删旧实体、按新域重建**。
- 该域平台不可用（软导入失败）时自动降级 `switch`。
- db_viewer 里「编组 ID」输入框只填**后半段**（`eg_` 固定显示），但 **REST 请求体里的 `id`
  必须带完整 `eg_` 前缀**。

#### 24.2 用法 ①：直接当普通实体调用（推荐）

编组实体就是标准 HA 实体，前端卡片 / 自动化 / 脚本 / 语音都按普通实体处理：

```js
// 开关类（socket / mixed / device）
await hass.callService('switch', 'turn_on', { entity_id: 'switch.hds_eg_ke_ting' });

// 灯光组：亮度 / 色温 / 颜色都会广播给成员
await hass.callService('light', 'turn_on', {
  entity_id: 'light.hds_eg_ke_ting',
  brightness_pct: 60,
  color_temp_kelvin: 4000,
});
await hass.callService('light', 'turn_off', { entity_id: 'light.hds_eg_ke_ting' });

// 窗帘组
await hass.callService('cover', 'set_cover_position', {
  entity_id: 'cover.hds_eg_ke_ting', position: 30,
});
await hass.callService('cover', 'open_cover', { entity_id: 'cover.hds_eg_ke_ting' });

// 空调组
await hass.callService('climate', 'set_temperature', {
  entity_id: 'climate.hds_eg_ke_ting', temperature: 24,
});
await hass.callService('climate', 'set_hvac_mode', {
  entity_id: 'climate.hds_eg_ke_ting', hvac_mode: 'cool',
});

// 媒体组
await hass.callService('media_player', 'volume_set', {
  entity_id: 'media_player.hds_eg_ke_ting', volume_level: 0.4,
});
```

实体属性（`hass.states['light.hds_eg_ke_ting']`）：

| 属性 | 说明 |
|---|---|
| `group_id` / `kind` / `rev` | 编组标识、类型、修订号 |
| `member_count` / `on_count` / `partial` | 成员数 / 开启数 / 是否部分开启 |
| `missing` | 成员里取不到状态的实体数 |
| `on_entities` | 当前处于开启状态的成员 entity_id 列表 |
| `domains` | 成员涉及的域（如 `["light"]`） |
| `actions` | 编组预设动作 id 列表 |
| `last_status` | 最近一次控制结果 `success` / `failed` |
| 各域专有 | light：`brightness` / `color_temp_kelvin` / `hs_color` / `color_mode` / `effect`；cover：`current_cover_position`；climate：`current_temperature` / `temperature` / `hvac_mode` / `fan_mode`；media_player：`volume_level` / `media_title` |

聚合口径：**任一成员 on → 编组 on**，`partial: true` 表示只有部分成员开着。

#### 24.3 用法 ②：读编组清单（不用请求 API）

两个传感器已经把清单放在状态属性里，前端直接读即可：

```js
// 完整目录（含 members / kind / rev / actions / options）
const s = hass.states['sensor.ha_data_store_entity_groups'];
const groups  = s.attributes.groups;    // 每个启用编组一条
const version = s.attributes.version;   // 脏检查：变了才重建 UI
const kinds   = s.attributes.kinds;     // {lights: 2, curtain: 1, ...}
const counts  = s.attributes.counts;    // {groups: 3, members: 12}

// 精简版（只留 entity_id / name / icon，适合卡片遍历与语音）
const slim = hass.states['sensor.ha_data_store_group_entities'];
const list = slim.attributes.groups;    // [{name, entity_id, icon, entities: [...]}]
```

`sensor.ha_data_store_entity_groups` 的 `groups[]` 结构：

```jsonc
{
  "id": "eg_ke_ting", "name": "客厅灯", "kind": "lights",
  "icon": null, "enabled": true, "rev": 3, "sort": 10,
  "options": {}, "actions": [],
  "members": [
    { "entity_id": "light.ke_ting_zhu_deng", "name": "主灯", "icon": null, "sort": 0, "extra": {} }
  ]
}
```

> 注意：API / 传感器返回的 group 里**没有 `entity_id` 字段**，编组实体的 id 要按 24.1
> 的规则用 kind 推导（`sensor.ha_data_store_group_entities` 那个精简版里才有现成的
> `entity_id`）。这两个属性都在 `_unrecorded_attributes` 里，不进 recorder 历史
> （避免 16 KB 上限），但 `hass.states` 里随时可读。

#### 24.4 用法 ③：REST API（读写编组配置）

基础路径 `/api/ha_data_store/entity_groups`。**完整接口清单、列表参数、请求体/返回结构、
curl 示例、错误码、成员 `extra` 可用键都在
[实体编组接口](#实体编组接口) 一节**；这里只给前端 `fetch` 写法。

鉴权简版：**所有请求都必须带** `?key=<API Key>`（或 `Authorization: Bearer`），需开「API 访问」；
不带 key 一律 403（v6.6.6 起不再有「同源免 key」旁路）；写操作另需「数据库修改」开关。

列表 + 推导实体 id：

```js
const API = '/api/ha_data_store/entity_groups';

async function listGroups() {
  const r = await fetch(`${API}?enabled=all&include_members=1`);
  const j = await r.json();
  if (!j.success) throw new Error(j.error + (j.detail ? '：' + j.detail : ''));
  return j;                        // {success, groups, total, version}
}

// kind → 域（与后端 group_entity_domain 完全一致：mixed / device → switch）
const KIND_DOMAIN = {
  ac: 'climate', climate: 'climate',
  lights: 'light', light: 'light',
  socket: 'switch', switch: 'switch',
  curtain: 'cover', cover: 'cover',
  media: 'media_player', media_player: 'media_player',
};

function groupEntityId(g) {
  const dom = KIND_DOMAIN[g.kind] || 'switch';
  return `${dom}.hds_eg_${String(g.id).replace(/^eg_/, '')}`;
}
```

新建 / 更新 / 删除：

```js
// 新建：id 可省略（后端自动生成 eg_xxxxxxxx）
const created = await fetch(API, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    id: 'eg_ke_ting',                 // 必须带 eg_ 前缀（和 db_viewer 输入框不同！）
    name: '客厅灯',
    kind: 'lights',                   // 决定实体域
    enabled: true,
    members: [
      { entity_id: 'light.ke_ting_zhu_deng', name: '主灯' },
      { entity_id: 'light.ke_ting_deng_dai', extra: { brightness_pct: 80 } },
    ],
  }),
}).then(r => r.json());               // {success, group, version, warnings}

// 局部更新（只改名字，不动成员）：带 ?rev= 做乐观锁，不匹配回 409
await fetch(`${API}/eg_ke_ting?rev=3`, {
  method: 'PATCH',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ name: '客厅主灯组' }),
});

// 全量更新（members 会整组替换）
await fetch(`${API}/eg_ke_ting`, {
  method: 'PUT',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    name: '客厅灯', kind: 'lights',
    members: [{ entity_id: 'light.a' }, { entity_id: 'light.b' }],
  }),
});

// 删除
await fetch(`${API}/eg_ke_ting`, { method: 'DELETE' });
// → {success, removed_members, version}
```

成员级操作：

```js
// 批量新增（幂等：已存在则更新 name/icon/extra）
await fetch(`${API}/eg_ke_ting/members`, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify([{ entity_id: 'light.c' }, { entity_id: 'light.d', name: '灯带' }]),
});

// 单个成员的 name/icon/extra（PATCH 对 extra 做浅合并）
await fetch(`${API}/eg_ke_ting/members?entity=light.c`, {
  method: 'PATCH',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ extra: { brightness_pct: 40 } }),
});

// 移除
await fetch(`${API}/eg_ke_ting/members?entity=light.c`, { method: 'DELETE' });
```

返回与错误：成功统一 `{"success": true, ...}`；失败 `{"success": false, "error", "detail"}`，
`error` 可能是 `invalid_param`(400) / `not_found`(404) / `conflict`(409) / `internal_error`(500，
带 `traceback` 最后几行，浏览器 Network 面板可直接看根因)。

#### 24.5 用法 ④：服务调用

```yaml
# 立即同步编组实体（正常 30 秒自动同步一次；排查「新建了编组但没生成实体」用）
service: ha_data_store.sync_entity_groups

# 执行编组预设动作，或按 command 执行内置开/关
service: ha_data_store.run_entity_group_action
data:
  group_id: eg_ke_ting
  action_id: night          # 可选：编组 actions[].id，填了则忽略 command
  command: "off"            # 可选：on / off，默认 on
```

#### 24.6 前端注意事项

1. **写接口会自动触发实体同步**（视图写完调 `notify()` → 重读快照 → 增量增删实体），
   不必手动刷新；万一没生成，调一次 `ha_data_store.sync_entity_groups`，日志会打印
   「快照 N 个编组 / 已建实体 M 个 / 回调就绪=布尔」。
2. **改 kind / 改 id 会换 entity_id**：旧实体删除、新实体重建，卡片与自动化里写死的
   `entity_id` 要同步改；只改名称和图标不受影响。
3. **`rev` 是乐观锁**：`PUT` / `PATCH` 可带 `?rev=`（或 body 里的 `rev`），不匹配 → 409，
   多个前端同时编辑时用它避免互相覆盖。
4. **`enabled=all`** 才会返回已停用的编组，默认只返回启用中的。
5. **`include_members=0`** 只取壳（更快），需要成员时再拉 `/members`。
6. **不要把 `groups` 属性塞进模板传感器**：属性体积大，recorder 单状态上限 16 KB
   （编组类属性已 `_unrecorded_attributes` 排除历史，但仍占内存）。
7. 编组实体统一挂在独立设备「**编组设备**」下，不是主集成设备。

---

### 25. 通知中心（HA 官方推送 + 历史）

> v6.1.0 新增。定位是**只做通道**：把调用方给的内容原样转发到 HA 官方推送 `notify.*`，并落库留痕；
> **内容与收件人由调用方决定**（本批是服务 / HTTP，下一批是前端自动化卡片的「HA推送」动作）。

#### 25.1 数据流

```
调用方（服务 / HTTP / 下一批的自动化动作）
      │  title / message / detail / targets / url
      ▼
NotificationManager.send()
      ├─ 规整：级别白名单、标题/正文截断、targets 校验
      ├─ 逐个调 notify.<service>（title + message + data.url）
      ├─ 落库 notifications 表（含每个目标的投递结果 status / results）
      └─ 刷新 sensor.ha_data_store_notifications（state = 未读数）
      ▼
手机通知栏：标题 = title，正文 = message
      │ 用户点击 → HA 打开 data.url
      ▼
前端通知卡片：手动打开抽屉/卡片（或点手机通知带 ?nc_open=1），显示 detail 全文
```

设计要点：**不新建 WebSocket 事件通道**。前端靠 HA 对 `sensor` 的状态推送 + 自己的实体订阅感知新通知，
停机/断链时最多是"少弹一次"，历史仍可从 API 补齐。

#### 25.2 传感器实体

`sensor.ha_data_store_notifications`（名称「通知」，entity_id 固定）：

| 项 | 说明 |
|---|---|
| `state` | **今日未读条数**（纯数字；前端用于拉手未读指示与计数） |
| `attributes.unread` / `unread_total` / `total` / `total_all` / `today` | 今日未读 / 全部未读 / 今日条数 / 全部条数 / 今日条数 |
| `attributes.by_level` | `{info: n, success: n, warning: n, error: n}` |
| `attributes.by_category` | 未读按分类计数 |
| `attributes.latest` | **今日**最近最多 **50** 条：`id / ts / level / category / title / message / detail(超长截断) / detail_truncated / targets / status / url / source_name / read / read_at`（超出 50 条的部分由前端通过列表 API 补全） |
| `attributes.targets` | **可用收件人**：`[{service: "notify.mobile_app_xxx", name: "手机"}]`（排除 `send_message` / `notify` 两个通用项） |

`latest` 与 `targets` 已加入 `_unrecorded_attributes`（不写 recorder 历史）；超过 50 条或历史日期走 API 分页（单页上限 200）。

#### 25.3 服务

```yaml
service: ha_data_store.send_notification
data:
  title: 门口有人按铃            # 可选；空则「通知」
  message: 14:32 检测到访客       # 必填 —— 手机通知栏正文（短）
  detail: 14:32:07 门口摄像头…    # 可选 —— 通知卡片里显示的详细内容（长，空则回退 message）
  targets: notify.mobile_app_ailex_de_iphone15pro   # 必填；多个用逗号
  level: warning                 # info / success / warning / error
  category: 安防                  # 可选
  url: /lovelace/0               # 可选；点击通知打开哪一页
  attachments:                   # 可选，最多 5 个；只内联到通知卡片，不随推送发出
    - {type: image, path: media/snap.jpg}
    - {type: image, entity: camera.doorbell}   # 后端拍快照后落盘
    - {type: file,  path: www/chj/report.pdf, name: 周报}
  from_config_id: all_curtain    # 可选；填了通知里出现「打开」按钮（见 25.5）
  users: ["<user_id>"]           # 可选；按 HA 用户推送（自动展开成该用户全部设备）
  level: warning                 # 可选；内置 info/success/warning/error/message/action，也可自定义
  category: 安防                  # 可选；卡片里的分类标签
  dry: false                     # true = 只校验并返回渲染结果，不推送、不落库
```

#### 25.4 HTTP 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/ha_data_store/notifications` | 列表：`limit`（默认 20，最大 200）/ `offset` / `unread_only` / `category` / `level` / `since`（毫秒，含）/ `until`（毫秒，不含，可与 since 配合精确查询某一天） |
| GET | `/api/ha_data_store/notifications/{id}` | 单条全文（`latest` 里 detail 被截断时用） |
| GET | `/api/ha_data_store/notification_targets` | 可用收件人清单 |
| GET | `/api/ha_data_store/notification_users` | **HA 用户 + 各自名下设备**：动作行「收件用户 / 通知设备」下拉的数据源 |
| GET | `/api/ha_data_store/notification_asset?path=` | **附件代理**：内置临时目录 `www/pobaby_package/_notify_tmp` + 「系统配置 → 🔔 通知中心」配置的信任目录（可逐目录限定后缀）；`realpath` 防越界 + 敏感目录/后缀黑名单，流式返回、支持 Range |
| POST | `/api/ha_data_store/notifications` | 发送一条（body 即 25.3 的字段；`?dry=1` 只预览） |
| POST | `/api/ha_data_store/notifications_mark` | 批量已读：`{"ids":[1,2]}` / `{"all":true}` / `{"read":false}` 标未读 |
| PUT | `/api/ha_data_store/notifications/{id}` | 单条已读状态：`{"read":true}` |
| DELETE | `/api/ha_data_store/notifications` | 删除：`ids=1,2` 或 `mode=read`（清已读）/ `mode=all` |
| DELETE | `/api/ha_data_store/notifications/{id}` | 单条删除 |

列表响应：`{"success":1, "total":123, "unread":3, "count":20, "items":[...]}`。
全部接口与 `action_log` 一致，用 `?key=<API Key>` 鉴权。

```bash
# 未读列表
curl "http://HA:8123/api/ha_data_store/notifications?key=KEY&unread_only=1&limit=10"

# 发一条
curl -X POST "http://HA:8123/api/ha_data_store/notifications?key=KEY" \
  -H "Content-Type: application/json" \
  -d '{"title":"测试","message":"推送正文","detail":"卡片详情","targets":["notify.mobile_app_xxx"]}'

# 全部已读
curl -X POST "http://HA:8123/api/ha_data_store/notifications_mark?key=KEY" \
  -H "Content-Type: application/json" -d '{"all":true}'
```

#### 25.5 前端 UI（room-elves-card）

**① head 模式：顶部下拉抽屉（推荐）**

```yaml
type: custom:room-elves-card
head: true
primary_text_variant: minimal
theme: input_select.theme
dark_light_theme: dark,light
```

`head: true` 的卡片顶部中央会出现一根**小拉手**（`notice_drawer: false` 可关）：

| 操作 | 效果 |
|---|---|
| 点击拉手 | 抽屉从视口顶部滑下（高度 `min(560px, 72vh)`） |
| 在拉手上向下拖 | 跟手拉出，松手按位移吸附（超过 30% 展开，否则回弹） |
| 抽屉内列表上滑 / 点遮罩 / 拖抽屉顶部把手 | 收起 |
| 有未读 | 拉手变主题色 + 呼吸提示（不显示红点） |

- 抽屉是 `shadowRoot` 级 `fixed` 层，不占卡片布局、不进页面滚动链；
- 拉手 `touch-action:none` + `touchmove` 主动 `preventDefault`，**不会触发系统下拉刷新**；
- 列表区 `overscroll-behavior: contain`，滚到底不会带动页面；
- 面板**没有头部**：只有筛选胶囊（frame/card 的 `createSegTabs`）+ 列表 + 右下角「全部已读」；
- 关闭抽屉 = 本次展示的未读**批量标记已读**（未读归零后自然不会再弹）。

**② 独立卡片 / 弹窗**

```yaml
# 独立卡片（默认显示当日全部，不需要写 limit）
- type: custom:room-elves-card
  buttons:
    - type: notice_center

# 按钮点开弹窗（action: card）
- type: custom:room-elves-card
  buttons:
    - name: 通知
      icon: mdi:bell
      tap_action:
        action: card
        card: notice_center

# popup_card 里嵌一张通知卡
      tap_action:
        action: popup_card
        card:
          type: notice_center
```

**③ 打开与已读**（与 `auto_open_entity` 无关）：

- 所有 `room-elves-card` 实例订阅 `sensor.ha_data_store_notifications`，未读数通过 hass 状态推送实时更新拉手；页面不放通知卡片也能显示拉手未读态；
- 不再因为「有未读」自动弹出；打开方式：点拉手 / 通知中心卡片入口手动打开，或点手机系统通知进入 App 时 URL 带 `nc_open=1` 自动展开抽屉；
- 关闭抽屉/弹窗 → 把本次展示的未读批量标记已读；
- 多实例由模块级单例 `NC_ALERT` / `NC_DRAWERS` 防重叠，一个页面只会开一个。

面板内支持：级别色条/图标、未读点、筛选（全部/未读/警告+错误）、点击展开详情（被截断时自动拉单条全文）、
单条已读/未读、删除、全部已读。

**列表条数与日期选择**：
- 默认显示**当日全部**通知（不再默认截断 20 条）；仅当卡片显式配置正整数 `limit` 时才按该值截断。
- 当日通知超过传感器 `latest` 的 50 条上限时，前端通过 `/notifications?limit=200&offset=...&since=&until=` 分页拉取完整当日数据，并与传感器最新数据/已读状态合并；抽屉、弹窗、独立卡片打开时自动补全。
- 日期按钮打开日历（通用 `calendar-popup-container`）选择任意一天：按 `since + until` 精确查询当天并分页取完（修复后续日期通知较多时旧日期有数据但不显示的问题）；历史日期结果会话内缓存，切换不重复请求。

**附件与关联配置**（v6.1.1）：

| 能力 | 说明 |
|---|---|
| 图片 | 折叠时 1 张缩略图（多张显示 `+N`），展开后全部显示；点击全屏预览 |
| 视频 / 音频 | `<video controls>` / `<audio controls>`，走附件代理，支持拖进度 |
| 其它文件 | 图标 + 文件名 + 大小，点击下载（新窗口） |
| 附件路径 | `/local/...` 直连；其它 config 内路径走 `notification_asset` 代理（需配 `api_base_url` + key）；**支持 jinja2**（含 `{{ }}` / `{% %}` 才渲染，配置时存原文、执行时渲染）与 `/config/...` 写法 |
| 只看我的 | 卡片配 `notice_scope: mine`（默认）只看当前登录用户收到的通知；`all` 看全部 |
| 关联配置 | 配了 `from_config_id` 时标题右侧出现「打开」按钮 → `RoomElvesStore.get(id)` 后按其 `action` / `type` 打开窗口；**点条目本体仍然是展开**（避免误触） |

#### 25.6 行为约定与边界

| 项 | 约定 |
|---|---|
| 收件人校验 | 必须是 `notify.<service>`，且 `hass.services.has_service` 命中；否则该目标失败，其它目标继续 |
| 多目标结果 | `status = ok / partial / failed`，`results` 逐目标记录 `{target, ok, error}`；失败**不影响**调用方后续动作 |
| 两套文本 | `message` 给手机通知栏（短），`detail` 给卡片（长，空则回退 `message`） |
| 模板 | `title` / `message` / `detail` 含 `{{ }}` 才渲染（Jinja2，失败降级原文）；`targets` / `url` / `level` / `category` **不渲染** |
| 保存策略 | 默认保留 **90 天**（可在「系统配置 → 🔔 通知中心 → ③ 历史保留天数」修改为 1~36500 天，或勾选「永久保存」= 0；保留天数输入框在永久保存时灰色锁定）；每天 04:00 按时间清理超过保留期的数据（不区分已读/未读）并清理不再被引用的 `_notify_tmp` 附件；永久保存时不注册清理定时任务、不清理；总条数无上限（2000 条限制已停用） |
| 长度上限 | 标题 120 字、推送正文 500 字、详情 4000 字（超出截断，`detail_truncated=true`）；附件最多 5 个 |
| 与 ClawBot 的区别 | 微信 `clawbot` 动作是单渠道直发、不留痕；通知中心是多目标 + 历史 + 已读，下一批自动化动作里会提供「HA推送」行 |
| 与 `persistent_notification` 的区别 | 本模块**不**创建 HA 侧边栏持久通知；如需网页端也能看到，自行额外调用 `persistent_notification.create` |

#### 25.7 排障

| 现象 | 排查 |
|---|---|
| 手机收不到 | 日志搜 `[notification]`；看返回值 `status` / `results[].error`（`service_not_found` = 服务名写错） |
| 有通知但页面不弹 | `sensor.ha_data_store_notifications` 的 `state` 是否为数字且 > 0；页面上是否至少有一个 `room-elves-card` |
| 弹过一次后不再弹 | 关闭弹窗会标记已读（未读归零）；新通知会重新弹 |
| 名称显示成「设备名 + 通知」 | 到「设置 → 实体」搜 `notifications`，把「名称」清空保存一次（清掉旧版残留的自定义名） |

---

### 26. 日积月累（按实体采集每日开启/关闭/使用量）

> 独立模块 `daily_stats.py`，两张表 `daily_stats_configs` / `daily_stats_sessions`。
> **一条配置 = 一个实体**：在「系统配置 → 📆 日积月累」选定源实体后，后端只在该实体
> 「开启 ↔ 关闭」判定翻转时记录一段会话，并投影成 `sensor.hds_ds_<stat_id>`（设备「日积月累」）。
> **不配置就没有实体、也没有设备**；数据全部落库，实体上的 `daylist` 等只是读取时的聚合视图。

#### 26.1 采集口径

- **只在判定翻转时动作**：`climate` 的 `cool→heat`、`cover` 的 `open→opening` 不算翻转，不写库、不写状态；
- `unavailable` / `unknown` 不判定，**会话保持原状**（离线期间继续计时，恢复后按当时状态继续）；
- 开启写一行会话，关闭回填 `off_time / duration / usage`；**每次开关机都保留一行**，不做合并；
- 跨午夜仍在开启 → 00:00 把上一段关在 `23:59:59`，并补一段 `00:00:00` 起的续接会话（`restored=1`）；
- 时间口径：本地时间字符串 `YYYY-MM-DD HH:MM:SS`（取集成时区设置，默认东八区）。

按域的开/关判定（总原则：非 `off` / 非未知 / 非离线 = 开启）：

| 域 | 视为「开启」 | 视为「关闭」 |
|---|---|---|
| `climate` | 非 `off`（`auto` / `cool` / `heat` / `dry` / `fan_only` / `heat_cool` 均算开） | `off` |
| `cover` | `open` / `opening` | `closed` / `closing` |
| `light` `switch` `fan` `input_boolean` `humidifier` `siren` … | `on` | `off` |
| `media_player` | 非 `off` / `standby` | `off` / `standby` |
| `vacuum` | `cleaning` / `returning` / `paused` | `docked` / `idle` / `off` |
| `device_tracker` / `person` | `home` | 其它 |
| `lock` | 非 `locked` | `locked` |
| `water_heater` | 非 `off` | `off` |
| `valve` | 非 `closed` / `closing` | `closed` / `closing` |
| `sensor` / `number` / `input_number` / `counter` / `proximity` | 仅字面量 `on` / `true` / `open` | 仅字面量 `off` / `false` / `closed`（其它一律不判定） |
| 其它域 | 非 `off` | `off` |

#### 26.2 使用量（可选）

| 模式 | 配置 | 计算 |
|---|---|---|
| `none` | 不采集（默认） | 属性不出现 `usage` |
| `entity` | 选一个累计读数实体 | `(关闭读数 − 开启读数) × 换算系数`；负数（表被重置）记 0；任一读数缺失 → `usage_known=0`（不参与日/月/年求和） |
| `power` | 填固定功率 W | `W ÷ 1000 × 时长(小时)`，单位固定 `kWh`，保留 3 位 |

- 跨日拆段时会**再读一次表**（昨日段的 `off_reading` = 今日段的 `on_reading`），两天用量都对得上；
- `on_reading` 随会话落库，重启后仍能算出准确差值；
- 换算系数用于单位换算（如表读数是 `Wh`、想显示 `kWh` → 填 `0.001`）。

#### 26.3 实体与属性

```text
sensor.hds_ds_<stat_id>        # unique_id: ha_data_store_dstats_<stat_id>
```

| state 选项 | 值 | 说明 |
|---|---|---|
| `count`（默认） | 整数 | 今日开关次数 |
| `usage` | 小数 + 单位 | 今日使用量（需已配置使用量） |
| `duration` | 小数（`min`） | 今日开启时长 |
| `state` | `开启` / `关闭` | 当前是否有未关闭会话 |

属性：

```json
{
  "stat_id": "ke_ting_deng",
  "source_entity": "switch.ke_ting_deng",
  "state_metric": "count",
  "usage_mode": "power",
  "unit": "",
  "sessions_total": 128,
  "today": {
    "date": "2026-11-22", "on": "08:00:00", "off": "13:00:00",
    "count": 2, "duration": 5400, "usage": 0.15,
    "sessions": [
      {"on": "08:00:00", "off": "09:30:00", "dur": 5400, "usage": 0.15}
    ]
  },
  "daylist": [
    {"date": "2026-11-21", "on": "07:30:00", "off": "13:00:00",
     "count": 2, "duration": 6300, "usage": 0.18,
     "sessions": [
       {"on": "07:30:00", "off": "08:15:00", "dur": 2700, "usage": 0.08},
       {"on": "12:00:00", "off": "13:00:00", "dur": 3600, "usage": 0.10}
     ]}
  ],
  "monthlist": [{"month": "2026-11", "count": 52, "duration": 3120, "usage": 7.8, "days": 22}],
  "yearlist":  [{"year":  "2026",    "count": 610, "duration": 38000, "usage": 92.4, "days": 250}]
}
```

- `daylist` **不裁剪**（按需求全量），`sessions` 逐段展开；
- `monthlist` / `yearlist` 由配置勾选生成，读取时按 `SUBSTR(date,1,7)` / `SUBSTR(date,1,4)` **实时聚合，不落表**；
- `daylist` / `monthlist` / `yearlist` / `today` 已登记 `_unrecorded_attributes`（不进 recorder 历史，避免 16384 字节上限），`state` 值照常记历史。

> ⚠️ **属性体积较大，建议在 recorder 里排除该实体**
>
> `daylist` 不裁剪、`sessions` 逐段展开：一个配置一年的 `daylist` 约 30~60KB，十年可达数百 KB；
> 而且**每次状态更新都会把整份属性通过 WebSocket 推给所有订阅的前端**（模块已做事件驱动 + 脏检查，正常情况下一天只推几次）。
>
> - 只想保留 `state` 曲线、不要属性历史 → **无需任何配置**，模块已用 `_unrecorded_attributes` 把四组大属性排除在 recorder 之外；
> - 连 `state` 也不想进 HA 历史库（实体多 / 历史长 / 数据库增长快）→ 在 `configuration.yaml` 里按实体前缀整类排除，需要历史时走本模块的 `daylist` 或 API：

```yaml
# configuration.yaml
recorder:
  exclude:
    entity_globs:
      - sensor.hds_ds_*      # 日积月累生成的全部实体
    # 单个实体也可以直接写 entities: [sensor.hds_ds_ke_ting_deng]
```

> 排除 recorder **不影响**本模块采集与统计：数据在 `daily_stats_sessions` 表里，`daylist` / `monthlist` / `yearlist` 与 API 照常可用。

#### 26.4 更新策略（零轮询）

| 事件 | 是否写实体 |
|---|---|
| 源实体判定翻转（开→关 / 关→开） | ✅ 写会话 + 刷状态 |
| 状态变了但判定没翻转 / 离线出现或消失 / 读数实体数值变化 | ❌ 不写库、不写状态 |
| 午夜 00:00 拆段 | ✅ |
| 保存 / 删除配置、HA 启动对账 | ✅ 各一次 |

除午夜那一个 `async_track_time_change`，模块**不注册任何定时器**；写状态前做 `state + attributes` 脏检查。
因此「今日开启时长」在会话进行中不会自行跳动 —— 要实时的用 `today.on`（本次开启时刻）自行计算。

#### 26.5 跨日、重启与新建

- **跨日**：00:00 关闭昨日段（`23:59:59`）+ 新建今日段（`00:00:00`），两段都标记 `restored=1`；
- **重启**：对账补齐停机期间漏掉的关闭/开启（优先用 `state.last_changed`，无效则用当前时间）；
  `entity` 口径在补出来的段上 `usage_known=0`（读数不可信，不参与求和）；
- **新建**：若源实体当前正处于开启状态，会立刻补一段会话（不会等到下一次「关→开」）。

#### 26.6 前台配置

「系统配置 → 📆 日积月累」：

| 字段 | 说明 |
|---|---|
| 源实体 | 要采集的实体；**建好后不可修改**（换实体请新建配置） |
| 名称 / 图标 | 实体显示名与图标 |
| 实体 ID | `sensor.hds_ds_<stat_id>`；`stat_id` 默认由源实体的 object_id 生成，可改（小写字母/数字/下划线） |
| 状态显示 | 次数 / 使用量 / 时长 / 当前状态 |
| 使用量 | 不采集 / 读数实体（会话读数差）/ 固定功率（W） |
| 使用量单位 / 换算系数 | 显示单位；读数模式可自动取实体的 `unit_of_measurement` |
| 生成月列表 / 年列表 | 是否输出 `monthlist` / `yearlist` |
| 启用 | 停用后移除实体，配置与历史保留 |

列表操作：`✎ 编辑`、`📜 明细`（按日/月/年查看，逐段会话）、`🧹 清历史`、`🗑 删除`（默认保留历史）。
保存即建实体、删除即移除，**无需重启 HA**。

#### 26.7 系统监控与 API 工具

- 「系统监控」新增汇总卡片「📆 日积月累」（数字 = 配置条数，第三行 = 今日次数/时长/用量/运行中）
  与区块（逐条列出 `stat_id / 名称 / 源实体 / 状态显示 / 使用量 / 今日三项 / 状态`，含「🔄 刷新」「⚙ 前往配置」）；
- 「API 工具」新增分组「📆 日积月累」（列表 / 日·月·年 / 会话明细 / 候选实体 / 新建·修改 / 删除 / 维护动作），
  参数区按类型动态显隐，`stat_id` 为下拉（自动拉取现有配置）。

#### 26.8 排障

| 现象 | 排查 |
|---|---|
| 配了但没有数据 | 源实体是否真的发生过「开↔关」；是否长期 `unavailable`（不判定）；日志搜 `[daily_stats]` |
| 实体没出现 | 配置是否「启用」；`sensor` 平台是否就绪（HA 启动后约 3 秒恢复，日志有「已启动：N 条配置，M 个实体」） |
| 今日时长不增长 | 设计如此（只在事件时写状态），用 `today.on` 自行计算 |
| 用量一直是 0 | 读数实体在开启/关闭时是否都能取到数值（`usage_known=0` 表示缺失）；`power` 模式检查功率是否 > 0 |
| 重启后当天数据偏小 | 停机期间的采样无法补（不接 recorder 历史）；**已落库的历史日不受影响** |
| 改源实体被拒绝 | 设计如此：源实体不可改，需删除后新建 |
| 数据库增长快 / 前端变卡 | 该实体属性较大（`daylist` 不裁剪）。属性已排除在 recorder 之外；建议按 26.3 用 `recorder.exclude.entity_globs: sensor.hds_ds_*` 把整类实体排除，历史改走 `daylist` 或 API |

---

### 27. 文件接收（上传接口）

其他应用（ESP32、手机快捷指令、脚本、其它集成）可以直接把文件 **POST** 给本集成：

- **落盘目录**：`config/storage/ha_data_store_in_file/`（与数据库 `ha_data_store.db` 同目录，便于一起管理）；
- **目录布局可组合**：`dir`（一级子目录，可选）× `date_dir`（是否再按日期分子目录），四种组合见 27.2；
- **磁盘文件名 = 上传时的原始文件名**（只把 OS 不允许的字符替换成 `_`，中文/空格原样保留）；
- **文件不进数据库**：目录本身即索引，列表 / 下载 / 删除都按相对路径（`id`）操作；
- **同名直接覆盖**（不备份、不加后缀），本地日志写一行「同名覆盖，旧文件 N 字节」。

#### 27.1 开关（默认关闭）

设备「HA数据统一存储系统」下的开关 **「文件上传接口」** = `switch.has_file_in_box`：

- 首次安装默认关闭；关闭时所有 `/api/ha_data_store/file/*` 一律 403（与查询类接口互不影响）；
- 用户操作后状态**跨重启保留**：HA `RestoreEntity` + `api_settings` 表双层持久化，断电/崩溃也不回退；
- 老版本升级时会把之前生成的拼音长 id 自动改名为 `switch.has_file_in_box`（目标 id 被占用则保留原样并在日志告警）。

#### 27.2 四个接口

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/api/ha_data_store/file/upload` | 上传（multipart 字段 `file`，或 raw body） |
| `GET` | `/api/ha_data_store/file/list` | 列表（扫描目录，按修改时间倒序） |
| `GET` | `/api/ha_data_store/file/download` | 下载（`web.FileResponse`，支持 Range 断点续传） |
| `DELETE` | `/api/ha_data_store/file/delete` | 删除（realpath 必须落在收件根目录内） |

鉴权：开关「文件上传接口」开启 **+** API Key（`?key=` 或 `Authorization: Bearer`）。

**上传参数**

| 参数 | 必填 | 说明 |
|------|------|------|
| `key` | 是 | API Key |
| `source` | 否 | 来源标识（`esp32` / `手机` / 某应用），只进日志与返回体，≤32 字 |
| `dir` | 否 | 收件根下的**一级子目录名**（如 `报告`），只取最后一段；与 `date_dir` 正交组合 |
| `name` | 否 | 覆盖原文件名（留空则用上传时的文件名） |
| `date_dir` | 否 | 默认 `1` = 在 `dir` 下再按日期分子目录；`0` / `false` / `no` / `off` = 平铺（不建日期目录） |

四种目录组合（`id` 与磁盘路径同步变化）：

| `dir` | `date_dir` | 磁盘路径 | 返回的 `id` |
|---|---|---|---|
| 不传 | `1`（默认） | `ha_data_store_in_file/20261130/a.jpg` | `20261130/a.jpg` |
| 不传 | `0` | `ha_data_store_in_file/a.jpg` | `a.jpg` |
| `报告` | `1`（默认） | `ha_data_store_in_file/报告/20261130/a.jpg` | `报告/20261130/a.jpg` |
| `报告` | `0` | `ha_data_store_in_file/报告/a.jpg` | `报告/a.jpg` |

**列表参数**：`date`（`20261130` 或 `2026-11-30`，留空=全部日期）、`q`（文件名片段，不区分大小写）、`limit`（默认 200，最大 2000）。

**下载参数**：`id`（如 `20261130/a.jpg`；不建日期目录时为 `a.jpg`）、`inline=1`（内联显示，默认附件下载）。

**删除参数**：`id`。

#### 27.3 示例

```bash
# multipart（字段名必须是 file）
curl -X POST "http://HA:8123/api/ha_data_store/file/upload?key=KEY&source=esp32" \
     -F "file=@/path/a.jpg"

# raw（请求体直接放文件字节，文件名用 name 指定）
curl -X POST "http://HA:8123/api/ha_data_store/file/upload?key=KEY&name=a.jpg" \
     -H "Content-Type: application/octet-stream" --data-binary "@/path/a.jpg"

# 不建日期目录（直接放收件根目录）
curl -X POST "http://HA:8123/api/ha_data_store/file/upload?key=KEY&date_dir=0" -F "file=@/path/a.jpg"

# 指定一级子目录：默认 报告/YYYYMMDD/；再加 date_dir=0 则 报告/ 平铺
curl -X POST "http://HA:8123/api/ha_data_store/file/upload?key=KEY&dir=报告" -F "file=@/path/a.jpg"
curl -X POST "http://HA:8123/api/ha_data_store/file/upload?key=KEY&dir=报告&date_dir=0" -F "file=@/path/a.jpg"

# 列表 / 下载 / 删除（id 里的 / 建议编码为 %2F）
curl "http://HA:8123/api/ha_data_store/file/list?key=KEY&limit=20"
curl -OJ "http://HA:8123/api/ha_data_store/file/download?key=KEY&id=20261130%2Fa.jpg"
curl -X DELETE "http://HA:8123/api/ha_data_store/file/delete?key=KEY&id=20261130%2Fa.jpg"
```

上传成功返回：

```json
{
  "success": true,
  "id": "20261130/a.jpg",
  "name": "a.jpg",
  "size": 2048,
  "mime": "image/jpeg",
  "sha256": "…",
  "source": "esp32",
  "overwritten": false,
  "dir": "",
  "date_dir": true,
  "path": "config/storage/ha_data_store_in_file/20261130/a.jpg",
  "url": "/api/ha_data_store/file/download?id=20261130%2Fa.jpg&key=…"
}
```

- `overwritten=true` 表示这次覆盖了同名旧文件；
- `date_dir` 表示本次是否落在日期子目录。

#### 27.4 限制与错误码

- **单文件 ≤ 15 MB**：HA 的 HTTP 层硬上限是 16 MiB（`MAX_CLIENT_SIZE`，不可配置），应用层再留 1MB 余量给 multipart；超过 16MB 会在进入接口前被 HA 直接返回 413（纯文本，不是 JSON）。
- **收件目录总量上限 2 GB**（`FILE_INBOX_MAX_TOTAL_MB`，改常量可调，0=不限）；磁盘剩余 < 500 MB 时拒绝写入 —— 防止把 HA 同一块盘写满拖垮 SQLite。
- **不参与整库备份**：备份只覆盖 SQLite 库与 `export_entities/`，收件目录需自行备份。
- 文件名净化：`< > : " / \ | ? *` 与控制字符 → `_`；Windows 保留名（CON / NUL / COM1…）加 `_` 前缀；原名 ≤80 字、扩展名 ≤11 字。
- 目录名净化（`dir`）：只取最后一段（`dir=a/b` → `b`，`../evil` → `evil`），同样替换非法字符与保留名加前缀，≤40 字；`dir=...` 视为未指定。
- 写入用随机隐藏 `.part` + `os.replace` 原子替换，列表 / 下载不会读到半截文件。

| HTTP | 含义 |
|------|------|
| 400 | 参数非法、文件名净化后为空、`date` 格式错误、multipart 缺 `file` 字段 |
| 403 | 开关未打开，或 API Key 缺失 / 无效 |
| 404 | 文件不存在，或 `id` 越界（含 `../`） |
| 413 | 超过 15 MB（>16MB 由 HA 层直接返回） |
| 500 | 写盘失败（目标文件被占用 / 无权限等） |
| 507 | 仅上传：目录总量或磁盘剩余空间不足 |

#### 27.5 API 工具

「API 工具 → 查询类型 → 📤 文件上传」四个选项（上传 / 列表 / 下载 / 删除）：

- 独立参数块（文件选择、`dir`、`source`、`name`、`date_dir`、`date` / `q` / `limit`、`id`）；
- **「📤 直接上传测试」**按钮：在本页真实发一次 multipart，返回 JSON 打印在下方，成功后自动回填 `id` 便于接着测下载 / 删除；
- 下方「📤 文件上传 接口说明」区随选中接口实时渲染：方法、放行条件、当前地址、参数表、curl 示例、返回体、错误码。

---

### 28. 一生足迹（轨迹采集与统计）

独立模块 `footprint.py`：把手机 / 手表 / GPSLogger 导出的轨迹文件或 `POST` 上来的点，按人、按天归档，自动算里程、速度、交通工具、行政区。

#### 28.1 数据流

```
文件（CSV，前 5 列）──┐
                      ├─→ footprint_points（明细，唯一键 user+ts+lon+lat）
POST /footprint/points ┘            │
                                    ├─→ footprint_daily（日汇总，年/月统计只查这张）
                                    │     └─ 里程 / 速度 / 交通工具 / 省市区 / regions
                                    └─→ 实体：date.hds_footprint_date + sensor.hds_<id>
```

- **点表只存明细**，一年/一月/一日的统计全部走日汇总表，不扫点表；
- **文件不进库**：解析完按配置删除 / 保留 / 移到 `done/`；
- 默认**自动扫描**：监控目录出现新文件后 **10 秒内**导入（`switch.has_footprint_auto_scan` 控制），另有 60 秒兜底扫描。

#### 28.2 文件格式

每行 5 列，逗号分隔，只取前 5 列、其余忽略：

```
时间戳(Unix 秒), 经度, 纬度, 海拔(米), 精度(米)
1795968002,109.000373,34.306824,432.323217,5.058114
```

- 时间戳支持 10 位（秒）与 13 位（毫秒），全部换算成本地日期；
- 经纬度必须是 **WGS-84**（手机 GPS 原始坐标）；高德/腾讯导出的 GCJ-02 数据需先转换，否则偏移 50~500 米；
- 单文件可跨多天，导入时自动按天拆分重算。

#### 28.3 配置（可多个）

「系统配置 → 👣 一生足迹」新建，每个配置 = 一个人。删除配置时**默认保留已采集的点位/日汇总**（确认弹窗会提示）；但会立即停止该配置的扫描与实体来源写入，并移除 `sensor.hds_<id>` / 定位实体：

| 字段 | 说明 |
|---|---|
| `id` | 小写字母/数字/下划线，决定传感器 id `sensor.hds_<id>` |
| `name` | 显示名（可中文） |
| `user` | 点归属人；文件导入恒用此值，`POST` 可覆盖 |
| `watch_dir` | 监控目录，只允许 **config 内相对路径**（如 `storage/ha_data_store_in_file/足迹`），支持一层子目录；界面可点「📂 选择」逐级浏览点选，自动换算为相对路径 |
| `watch_exts` | 扩展名白名单，如 `.csv,.txt,.log,.dat` |
| `file_mode` | `delete`（解析成功即删除，推荐）/ `keep`（原地保留）/ `move`（移到 `done/`） |
| `enabled` | 停用后不再自动扫描 |
| `allow_post` | **是否允许该 user 通过 `POST /footprint/points` 提交点**（默认允许）。关闭后该 user 的 POST 一律 `403`；未在任何配置里出现的 user 也一律 `403` |
| `subway_file` | 地铁补全数据文件，**可多个**（逗号 / 分号 / 换行分隔）；留空 = 内置 `data/西安地铁.geojson` |
| `transport_mode` | 交通工具判定：`segment`（线速度·段均速，默认）/ `point`（点速度） |
| `source_type` | 数据来源：`file`（默认）/ `post` / `entity` |
| `entity_id` | 实体数据源的实体 ID（`source_type=entity` 时必填，见 28.12） |
| `min_interval_sec` | 实体最小写入间隔（秒，默认 10） |
| `min_distance_m` | 实体最小移动距离（米，默认 100） |
| `filter_mode` | 实体节流条件：`and`（都满足，默认）/ `or`（任一满足） |

目录安全：`realpath` 必须落在 `config_dir` 内，拒绝绝对路径、`..`、`.storage` / `.cloud` / `ssl`；越界只写 `last_error`，不中断其它配置。

#### 28.4 表结构

| 表 | 作用 | 关键字段 |
|---|---|---|
| `footprint_configs` | 配置 | `id, name, user, enabled, watch_dir, watch_exts, file_mode, done_subdir, allow_post, subway_file, transport_mode, source_type, entity_id, min_interval_sec, min_distance_m, filter_mode, last_scan_at, last_error` |
| `footprint_points` | 点明细 | `user, config_id, ts, datetime, date, lon, lat, alt, acc, source, speed, transport, transport_src, province, city, district, region_checked` |
| `footprint_daily` | 日汇总 | `user, date, start_ts/end_ts, start_time/end_time, start_lon/lat, end_lon/lat, point_count, distance_m, direct_m, avg_speed_kmh, max_speed_kmh, moving_minutes, transports, regions, distance_subway_m` |
| `footprint_files` | 导入记录 / 防重复 | `config_id, rel_path, size, mtime, imported, duplicates, skipped, error, processed_at` |
| `footprint_fill_ignore` | 地铁补全忽略名单 | `user, date, reason, created_at` |
| `footprint_fill_backup` | 补全时被删的中间点备份（撤销用） | `user, date, ts, lon, lat, source, transport, transport_src, created_at` |

去重：`UNIQUE(user, ts, lon, lat)` + `INSERT OR IGNORE`；文件层用 `(config_id, rel_path, size, mtime)` 判断“变没变”，追加写会重新解析、只补新点。

#### 28.5 计算口径

| 指标 | 规则 |
|---|---|
| **里程** `distance_m` | 当日**路径总长** = 相邻点 Haversine **逐段累加**，跳过相邻间隔 >5 分钟的断档（防跨城跳跃）；不做异常点过滤 |
| `direct_m` | 当日首点 → 尾点的直线距离（“净位移”，闭环时接近 0，仅供参考） |
| **点速度** `speed` | **5 点窗口**（前后各 2 点，约 16 秒）首尾位移 ÷ 时间 × 3.6，km/h 1 位小数；窗口 <8 秒、任一点 `acc>50m`、速度 >1200 km/h → 留 `NULL`（不是 0） |
| **日平均速度** `avg_speed_kmh` | 路径总长 ÷ 总时长 × 3.6 |
| **最高速度** `max_speed_kmh` | 点速度的 **P95**（抗单帧漂移） |
| **移动时长** `moving_minutes` | 相邻点速度都 ≥1 km/h 且间隔 ≤5 分钟的累计分钟 |
| **交通工具** | 按点速度分类：`<1` 静止 / `1~10` `walk` / `10~160` `car` / `160~350` `hsr` / `>350` `plane`（v6.7.0 起去掉「骑行」，历史 `bike` 自动并入 `car`）；再按**段合并**（短于 10 分钟的段并入相邻段）消除毛刺；静止/未知段不写 |
| **行政区** | `regions.csv`（WGS-84，省/市/区县）→ 简化 100 米 → STRtree；点级存 `province/city/district` + `region_checked`；日汇总 `regions` 按省/市分组汇总（如 `陕西省 西安市(未央区,长安区)`） |

回填规则：**只回填非空值**——`POST` 提交过的 `speed` / `transport` 不会被重算覆盖（`transport_src='manual'` 永久保护）；`force=1` 才强制覆盖。

#### 28.6 行政区数据（可选）

`regions.csv` 优先级：

```
config/storage/ha_data_store_regions/regions.csv   ← 推荐（升级不覆盖）
config/data/regions.csv
custom_components/ha_data_store/data/regions.csv   ← 集成自带
```

- 格式：`id,pid,deep,name,ext_path,geo,polygon`（AreaCity `ok_geo.csv` 同款），多环用 `;` 分隔；
- 首次解析约 20 秒（2851 个区县），生成 `regions.csv.wkb` 缓存后二次加载 **<1 秒**；
- **按需加载**：只有需要归属时才加载，空闲 10 分钟自动释放内存；
- **没有该文件时跳过归属计算**（不标记 `region_checked`，不写空省市县），放好文件后调 `POST /footprint/regions/rebuild` 再重算即可补齐；
- 简化容差 100 米：紧邻边界（<150 米）的点可能归到邻区，属正常误差。

#### 28.7 实体

| 实体 | 说明 |
|---|---|
| `date.hds_footprint_date` | **查询日期**，默认今天；每天 00:00 无条件重置为今天，可选范围 2000-01-01 ~ 今天；改了它，所有数据传感器立即刷新 |
| `sensor.hds_<id>` | 每个配置一个：state = 当日里程 **km（1 位小数）**；属性含 `point_count / distance_m / direct_m / avg_speed_kmh / max_speed_kmh / moving_minutes / transports / regions / points / point_total` |
| `button.hds_footprint_scan` | **立即扫描**（手动触发一次全目录扫描，不受自动扫描开关影响） |
| `switch.has_footprint_auto_scan` | **自动扫描开关**（默认开）：开 = 10 秒检测 + 60 秒兜底 + 启动扫一次；关 = 只保留手动按钮与 API |
| `camera.hds_footprint_map` | **轨迹地图**：按「查询日期」用 Pillow + `china_city.json` 省界渲染当天轨迹；点击实体在 HA 内弹窗查看（可全屏），不跳页 |
| `device_tracker.hds_footprint_<id>` | **实时定位**：每个配置一个，坐标 = 该 user **最新点**；`gps_accuracy` 照实（属性 `accuracy_ok` 标注是否 ≤100m）；属性含 `ts / time / speed / transport / district / stale_minutes / point_total`；无新点时保持最后位置（不置 unknown），`ts` 未变不重复写 state |

`sensor` 的 `points` 属性（当天全部点，不写 recorder）：

```yaml
points:
  - time: '07:21:49'
    coord: '109.000329,34.307117,405.5'   # 经度,纬度[,海拔]
    accuracy: 14.2                         # 无精度时省略该字段
point_total: 92
```

实体 id 强制迁移：旧版生成的拼音 id（如 `sensor.yi_sheng_zu_ji_me`）会在启动时自动改成 `sensor.hds_pobaby`，目标被占用则保留原 id 并告警。

#### 28.8 自动扫描

```
每 10 秒：开关开 → 对比 footprint_files 记录（新文件 / 大小变 / mtime 变）
        → 有变化 → 立即扫描（扫描中/10 秒冷却内不重复触发）
```

`move` 模式下的 `done/` 目录不会被重复扫描；`delete` 模式解析前先改名 `*.processing`，失败回滚原名，下次重试。

#### 28.9 分析接口

| 接口 | 用途 | 关键参数 |
|---|---|---|
| `/footprint/routes` | **常走线路**：每天「起点→终点」按 500 米网格聚类 | `min_times`、`grid` |
| `/footprint/stay_points` | **常去地点**：连续点停留 ≥N 分钟记为一次驻留 | `radius`、`min_minutes`、`limit` |
| `/footprint/pattern` | **出行规律**：24 小时点数/移动分钟 + 周一~周日里程/天数 | `start`、`end` |
| `/footprint/overview` | **总览**：总点数/天数/里程、时间范围、最长一天、最常出现的省 | — |
| `/footprint/region_stats` | **行政区统计**：按省/市/区县统计点数与天数 | `scope` + `date/month/year` |

#### 28.10 性能参考

| 项 | 实测 |
|---|---|
| 单点写入（POST） | <1 ms |
| 1 万点文件导入（含按天重算） | 2~5 秒 |
| 30 万点全量回填 | 40~90 秒（含行政区首次加载 20 秒） |
| `/footprint/day`（2000 点，不抽稀） | 20~40 ms |
| 年/月统计 | 只查日汇总，<20 ms |

#### 28.11 地铁断档补全

地铁隧道里 GPS 完全失锁，出站后两点之间是直线跳变。用真实轨道几何把这段补回来。

**数据**：内置 `data/西安地铁.geojson`（14 条线真实轨道 `LineString` + 247 站 `Point`，WGS-84，来自 OpenStreetMap，ODbL）；也可在配置里用 `subway_file` 指定**一个或多个自己的文件**（逗号 / 分号 / 换行分隔），缺失时降级不补（不影响主流程）。

**自己导出任意城市**：

1. 「系统配置 → 👣 一生足迹 → 🛰️ 地铁线路数据」选城市（内置 34 个城市 bbox）→ 点「🔗 生成下载链接」；
2. 打开的 Overpass Turbo 里查询已自动带站点（`out body geom` 才有 tags）：

```
[out:json][timeout:300];
(
  relation["route"="subway"](bbox);
  node["station"="subway"](bbox);
);
out body geom;
```

3. 运行 → 「导出 → GeoJSON」；
4. 回页面填城市名 + 选文件 → 「📥 导入并转换」→ 自动转成标准格式（`kind=line` / `kind=station` + 站点 `lines` 反推 + 环线标记）并存到 `config/data/<城市>地铁.geojson`；
5. 点「🔍 检查文件」确认 `✅ 14 线 / 247 站`。

**算法**（6 步）：

| 步 | 规则 |
|---|---|
| ① 断档检测 | 从点 i 向后找第一个 j（中间点数 ≤3）：`dt >= 180s` 且 `dist >= 1000m` 且 均速 `>= 8 km/h`（排除在家静止） |
| ② 起点后移 | 断档起点推到「密集段末尾」：进站前连续点（间隔 ≤300s、位移 ≤800m）不参与补全，避免补点与真实点交叉成锯齿 |
| ③ 地铁匹配 | 前后点各找 `<= 600m` 站点，**进站 ≠ 出站**，两站线路有交集；否则不补 |
| ④ 环线选弧 | 环线（如 8 号线）任意两站之间有**两条路**：按**被删除的中间点**落在哪条弧上决定走哪条（离轨道 >500m 的噪声点不参与计数；无中间点时走短弧） |
| ⑤ 沿轨补点 | 沿选中弧每 30 秒一个点；速度按「相邻补点位移 ÷ 30 秒」计算（地铁 40~60 km/h） |
| ⑥ 后处理 | 删中间零星点（先进 `footprint_fill_backup` 备份）→ 重算日汇总（里程/点数/transports）→ 补行政区（`province/city/district`） |

**补点标记**：

| 字段 | 值 | 作用 |
|---|---|---|
| `transport` | `subway` | 日汇总「交通工具」显示地铁 |
| `source` | `interpolated` | 假点身份证：可一键删除 / 重算幂等 / 地图可分色 |
| `transport_src` | `auto` | 与手工标注区分 |

**里程口径**：日汇总保持 `distance_m`（实测）不变，补全段单独写 `distance_subway_m`（沿真实轨道长度），前端可分开显示。

**接口**：

| 接口 | 方法 | 说明 |
|---|---|---|
| `/footprint/subway/candidates` | GET | 实时检测（`user` 可选），返回待补全日期/段/站点/轨道长度 |
| `/footprint/subway/fill` | POST | `{"user":"me","dates":["2026-11-30"]}`，补全并写 `distance_subway_m` |
| `/footprint/subway/ignore` | POST | 忽略该日期，不再出现在候选列表（`footprint_fill_ignore` 表） |
| `/footprint/subway/ignore` | GET | 已忽略列表 |
| `/footprint/subway/ignore` | DELETE | **撤销补全**：删 `interpolated` 点 + 从 `footprint_fill_backup` 恢复被删中间点 + 清零补全里程 |
| `/footprint/subway/filled` | GET | 已补全列表（撤销面板用） |
| `/footprint/subway/stations` | GET | 站点列表（手动补全下拉，含所属线路） |
| `/footprint/subway/manual` | POST | **手动补全**：`{"user","date","from_station","to_station","from_time","to_time"}` |
| `/footprint/subway/check` | POST | 文件有效性检查：`{"paths":[...]}` → 存在 / `kind=line` / `kind=station` |
| `/footprint/subway/import` | POST | `{"city","data":<Overpass GeoJSON>}` → 转换 + 落盘 |

**悬浮窗**：`#fpMapModal` 工具条「🧩 地铁补全」→ 右侧面板：

- 顶部：`⚡ 全部补全` / `⛔ 全部撤销`（都带 confirm）；
- 每天三个按钮：**查看**（跳日期）/ **补全** / **忽略**；
- 底部「已补全（可撤销）」列出补点数和里程；
- 工具条另有 `✏️ 手动补全`：选起点站、终点站、时间段，沿轨道补任意一段（自动检测覆盖不到时用）。

**幂等**：每次补全前先删该天 `source='interpolated'` 的点，重复点不重复插入；撤销后中间点原样恢复。

#### 28.12 实体数据源（`source_type=entity`）

除了「文件扫描」和「POST」，配置还可以直接监听 HA 实体的坐标：

| 项 | 内容 |
|---|---|
| 支持实体 | `device_tracker` / `person` / `sensor`（必须带 `latitude` + `longitude` 属性） |
| 节流 | `min_interval_sec`（默认 10 秒）+ `min_distance_m`（默认 100 米）+ `filter_mode`（`and` / `or`） |
| 写入 | `source='entity:<entity_id>'`、`config_id=配置 id`、`acc/speed` 照存、`transport` 留空等重算 |
| 去重 | 唯一索引 `(user, ts, lon, lat)` + `INSERT OR IGNORE` |
| 多设备 | 一个配置一个实体，`user` 相同的自动合并到同一个人 |
| 安全 | 禁止选 `device_tracker.hds_footprint_*`（自我循环） |
| 生效 | 保存配置后 `async_reload()` 立即重注册监听，不用重启 |

```http
GET /api/ha_data_store/footprint/entities?q=phone
→ {"items": [{"entity_id": "device_tracker.phone_a", "name": "手机A", "gps_accuracy": 12}]}
```

#### 28.13 坐标回填（通讯 / 账单）

用一生足迹的点回填另外两张表的坐标（`footprint_geo_fill.py`）。每次回填的任务与「回填前的值」快照（撤销依据）**只保留最近 3 次**，更早的自动删除；保留的 3 次仍可点「撤销」。

**定位算法**（阶梯 + 有条件插值，9 种情况）：

| # | 情况 | 判定 | 用哪个 |
|---|---|---|---|
| ① | T 在两个点之间，**移动中** | `gap<=300s && dist>=50m && v>=1km/h` | **线性插值** |
| ② | T 在两个点之间，**静止** | `dist<50m` 或 `v<1km/h` | P（前一个点） |
| ③ | T 在两个点之间，**长断档**（>300s） | 在家 / 断电 | P（前一个点） |
| ④ | T 在**当天最后点之后** | 之后无点 | 当天最后点 |
| ⑤ | T 在**当天第一点之前**，前一天有点 | 跨天回家 / 还没出门 | **前一天最后点** |
| ⑥ | T 在**当天第一点之前**，前一天无点 | 全库首日 | 当天第一个点（兜底） |
| ⑦ | T 早于**所有**足迹 | 无历史 | 跳过 |
| ⑧ | T 恰好等于某点 | bisect 命中 | 该点 |
| ⑨ | T 在**补全地铁段内** | 补点 30 秒间隔 | **线性插值**（同 ①） |

**关键点**：

- **足迹缺天**（设备没电/在家）→ 按**日历天连续**继承“之前最近的点”，不会整段跳过；
- **不使用时间窗口**（旧版 ±5/±15 分钟在静止时找不到点就跳过，命中率只有 51%）；
- 时间统一按**本地 naive datetime** 比较，**不做时区换算**。

**写回**：

| 表 | 字段 | 值 |
|---|---|---|
| `attr_comm_records`（通讯） | `location_coordinate` | `"lon,lat"`（6 位小数） |
| | `location` | 市一级（如 `西安市`） |
| | `coord_source` | `一生足迹` |
| `personal_bills`（账单） | `lon` / `lat` | 真实经纬度 |
| | `location` | 区县（如 `未央区`） |
| | `coord_source` | `一生足迹` |

**前置条件**：`footprint_configs` 有 `enabled=1` 的配置 **且** `footprint_points` 有数据；缺一直接拒绝。

**自动触发（双向）**：
- 业务数据写入时即时回填：通讯 POST / 属性提取采集 / 账单插入 / 健康上报（`auto_geo` 用户）。
- 足迹数据到达后延迟回填：足迹新增点（文件导入 / POST / 实体监听 / 地铁补点）后延迟 N 分钟（默认 **5 分钟**，可在「一生足迹 → ⚙️ 自动计算设置 → ③ 新足迹数据 → 自动回填健康 / 通讯 / 账单」设置 1~120 分钟或关闭）自动回填受影响日期的健康 / 通讯 / 账单；期间再来新数据会重新计时，只补空缺（通讯用足迹坐标覆盖本地城市中心假坐标），并按各自开关刷新通讯/账单日表。设置接口 `GET/POST /api/ha_data_store/footprint/maintain_setting` 的 `auto_backfill: {enabled, delay_min}`。

**实测**（通讯 21,330 条 / 账单 4,455 条，足迹 31 万点 / 698 天）：

| 表 | 命中率 | 耗时 |
|---|---|---|
| 通讯 | **100%**（21,330 / 21,330） | 5.0 秒 |
| 账单 | **100%**（4,455 / 4,455） | 4.2 秒 |

**自动触发**：通讯导入完成（`comm_backfill.backfill()` 末尾）、账单批量写入完成（`_insert_rows_sync` 之后）→ **只算当天**且足迹有该天，30 秒防抖。

**接口**：

```http
POST /api/ha_data_store/footprint/backfill_coords
{"target": "both", "mode": "all", "start": "2024-12-15", "end": "2026-11-30"}
```

| 参数 | 说明 |
|---|---|
| `target` | `comm` / `bill` / `both` |
| `mode` | `missing`（只填空）/ `all`（覆盖，通讯的市中心假坐标必须用这个） |
| `start` / `end` | 留空 = 足迹表 MIN/MAX 日期 |

#### 28.14 联合查询与地图热力图

**联合查询**（某一天的足迹 + 通讯 + 账单，字段可选）：

```http
GET /api/ha_data_store/unified/day
  date=2026-11-30              必需
  user=me                      可选
  sections=footprint,comm,bill 可选（默认全部）
  footprint_fields=time,lon,lat,speed,transport,district,source
  comm_fields=time,party_number,party_name,msg_type,duration,location
  bill_fields=bill_time,amount,counterparty,category,product,location
  with_region=1                可选（三段附加 province / city / district；默认 0）
  limit=500                    每段上限（1~5000）
```

字段白名单已支持 `province` / `city` / `district`（账单的 `district` 取 `location`，与 `mix_query` 同口径）；
`with_region=1` 时自动把这三个字段追加到三段字段集末尾，不传时默认字段集与旧版完全一致（向后兼容）。

```json
{
  "success": true, "date": "2026-11-30", "user": "me",
  "footprint": {"daily": {...}, "fields": [...], "points": [...], "count": 339},
  "comm": {"table": "attr_comm_records", "fields": [...], "items": [...], "count": 12},
  "bill": {"table": "personal_bills", "fields": [...], "items": [...], "count": 3}
}
```

字段走白名单（传错/超范围自动忽略）；`time` 只返回 `HH:MM:SS`；通讯表名按 `resolve_comm_type_name()` 动态解析。

**当日事件流**（足迹 + 通讯 + 账单按时间排序）：

```http
GET /api/ha_data_store/footprint/timeline
  date=2026-11-30              必需
  user=me                      可选
  with_region=1                可选（每条事件附加 province / city / district；默认 0）
  limit / fp_limit / comm_limit / bill_limit / content_len / channels / summary 同旧参数
```

`with_region=0`（默认）输出 `items[]` 字段与旧版完全一致；`with_region=1` 后三类事件的每条 item 都带
`province` / `city` / `district`（账单 `district` 取 `location`；旧库缺列时补空串）。

**到访城市汇总**（足迹 + 通讯 + 账单，按地点并集）：

```http
GET /api/ha_data_store/footprint/cities_summary
  user=me            可选（留空 = 全部用户）
  blocks=top         可选（top / recent / both / none；到访块明细）
  block_limit=10     可选（到访块条数，1~50）
  level=district     可选（默认 city；district = 按「城市 × 区县」拆分，items 多出 district）
  with_district=1    可选（等价于 level=district 的别名；默认 0）
```

默认 `level=city` 输出与旧版完全一致；`level=district` 时每条 item 带 `province` / `city` / `district`，
足迹（来自 `footprint_city_daily` / `districts_json` 物化）、通讯发生地（`location + district`）、
账单发生地（`city + location`）三类指标按区县重新聚合；无法归属到区县的记录只保留在城市级汇总里。

**城市里程逐级下钻**（全部→年、年→月、月→日、日→小时；每桶返回行政区里程）：

```http
GET /api/ha_data_store/footprint/city_drilldown
  user=me             可选（留空 = 全部用户）
  scope=year          可选：all（按年，默认）/ year（按指定年展开到月）/ month（展开到日）/ day（展开到小时）
  value=2026-11       可选：scope=year 用 YYYY；month 用 YYYY-MM；day 用 YYYY-MM-DD（也可用 year/month/date 别名）
  level=city          可选：province / city / district（默认 city）
  fill=1              可选：补齐空时间桶（年/月按日历、小时 0~23；默认 0 只返回有数据的桶）
```

返回 `buckets[]` 每项含 `period`（`YYYY` / `YYYY-MM` / `YYYY-MM-DD` / `HH`）、`distance_m` / `distance_km`、`point_count`、`regions[]`（按所选 level 含 `province` / `city` / `district` 与对应里程/点数）。年/月/日读 `footprint_city_daily`；日→小时直接扫 `footprint_points` 现算（口径与 `_recalc_day` 一致：点按自身小时计数，同县区相邻段里程归到前一点所在小时）。

**每日里程与地点**（按日期返回每日里程 + 地点）：

```http
GET /api/ha_data_store/footprint/daily_regions
  user=me             可选（留空 = 全部用户）
  start=2026-11-01    可选（与 end 都可省略 = 全部数据）
  end=2026-11-30      可选
  level=city          可选：province / city / district（默认 city）
  fill=1              可选：补齐 start~end（或数据首末日期）之间无数据的日期；默认 0
```

返回 `items[]`：`date`、`distance_m` / `distance_km`（取 `footprint_daily` 当日总里程，与 `/footprint/distance_by_day` 同口径、不含 gap）、`point_count`、`regions_distance_m` / `regions_point_count`（各行政区归集合计）、`regions[]`（各行政区 `distance_m` / `distance_km` / `point_count`）。
注意区域里程只归集同县区相邻位移（含同县区断档），与 `distance_m` 口径不同、可能不相等。

**地图热力图**（网格聚合，输出对齐高德 / Leaflet.heat）：

```http
GET /api/ha_data_store/heatmap
  start=2024-12-15    必需
  end=2026-11-30      必需
  hour_from=0         可选（0~23，跨所有天）
  hour_to=23          可选
  grid=0.001          可选（度，0.001≈100 米）
  user=me             可选
  limit=5000          可选（按 count 截断）
```

```json
{"success": true, "grid": 0.001, "max": 10925, "cells": 57029,
 "returned": 5000, "points_total": 310086,
 "points": [{"lng": 109.0, "lat": 34.307, "count": 10925}]}
```

- 每条数据 = `{lng, lat, count}`，前端直接 `L.heatLayer(points.map(p => [p.lat, p.lng, p.count / max]))`；
- 全量两年 **31 万点 → 5.7 万格**，耗时 **516 ms**；单月 <100 ms；
- `hour_from=8&hour_to=10` 就是“通勤热力”（每人每天 8~10 点在哪）。

---

### 29. 个人健康（多来源健康数据）

独立子包 `health/`：把手机 / 手表 / 手环的健康数据按人、按指标、按天入库，供卡片、语音助手和自动化查询。**不绑定平台**——iOS（Apple 健康）、Android（华为运动健康 / 小米运动健康 / 三星健康等）、Garmin / 佳明、Zepp / 华米、Oura、Withings 等，只要能导出 CSV/JSON 或能发 HTTP `POST`，清洗成下面的样本格式就能入库。表统一 **`ph_`** 前缀，API 统一 `/api/ha_data_store/ph/...`；与旧 `health_records`（血压/体温手工记录，见「其他表」）互不影响，旧表保持不动。

#### 29.1 数据流

```
任意来源（Apple 健康 / 华为 / 小米 / 三星 / Garmin / Zepp 导出 CSV·JSON，
           或自建脚本、快捷指令、Tasker、Node-RED 直接 POST）
        │  先由外部脚本清洗时区/单位/来源/睡眠阶段/锻炼字段
        │  POST /api/ha_data_store/ph/ingest/{token}?key=<全局 API Key>
        │
        │  或：HA 实体（sensor / input_number 等）
        │  HealthSourceManager：实体变化 / 间隔轮询 × 实体值 / 差值
        ▼
ph_samples（原始样本：点与区间共用一张表）
        ├─→ ph_daily（日汇总）──→ sensor.health_<key> 的 7 天属性快照
        ├─→ ph_workouts（锻炼，起点/终点各一套位置）
        └─→ 一生足迹回填 lon/lat/province/city/district
```

- **后端不做清洗**：时区、单位、来源、睡眠阶段、百分比、锻炼字段拆分全部由外部脚本完成，进来什么存什么；平台差异（HealthKit 的 `HKQuantityTypeIdentifier…`、华为的 `步数(步)`、Garmin 的 `totalSteps`）都在这一层映射成统一的 `metric`；
- **任何能发 HTTP 的客户端都能接**：iOS 快捷指令、Android 的 Tasker / MacroDroid / Termux、Node-RED、Python 脚本、NAS 定时任务都走同一个地址；
- **原始样本永久保留**，不设保留天数（8 年约 109 万条样本、日汇总 2.5 万行，查询只扫日汇总或按索引取区间）；
- 每人独立上报地址；token 只决定归属，**写权限靠全局 API Key**，因此地址泄露也无法写库。

#### 29.2 表结构

| 表 | 作用 | 关键字段 |
|---|---|---|
| `ph_users` | 用户 | `person_key`（唯一，建后不可改）/ `name` / `gender` / `lifestage` / **`birth_date`（必填）** / `token`（上报地址）/ `auto_geo` / `enabled` / `color` / `remark` / `last_post_at` / `last_post_ip` |
| `ph_metrics` | 指标字典 | `metric_key` / `title` / `category` / `unit` / `agg`（sum·avg·min·max·count·first·last·duration·bool_sum）/ `agg_policy`（sum·max_source·priority·avg·last·merge）/ `day_rule` / `loc_rule` / `source_priority` / `aliases` / `card_enabled` / `sort_order` / **`derived` / `derived_formula`** |
| `ph_samples` | 原始样本 | `metric_key` / `start_ts` / `end_ts` / `duration_sec` / `date` / `time_str` / `value_num` / `value_text` / `unit` / `source_key` / `via_post` / `external_id` / `meta` / **`age_months` / `ref_status` / `ref_ver` / `ref_checked_at`** + 位置列。**`start_ts`/`end_ts` 是「字面墙钟当 UTC」的数值编码**（反解出来等于 `date`+`time_str`），库里不存任何时区偏移；`source_name` / `product_type` / `timezone` / `is_user_entered` / `batch_id` / `loc_ts` / `loc_gap_sec` / `loc_updated_at` / `created_at` / `updated_at` 已删除 |
| `ph_daily` | 日汇总 | `n` / `v_sum`（策略值）/ `v_sum_all`（全源相加）/ `v_max_src` / `v_avg` / `v_min` / `v_max` / `v_first` / `v_last` / `extra` / `covered_sec` / `src_json` / `policy` / `flags` / **`ref_status` / `ref_ver` / `ref_checked_at`（按天判定指标的状态）** |
| `ph_workouts` | 锻炼 | `activity_type` / `start_ts` / `end_ts` / `duration_sec` / `energy_kcal` / `distance_m` / `avg_mets` / `indoor` + `start_*` / `end_*` 两套位置 |
| `ph_metric_refs` | 正常范围阈值 | `metric_key` / `gender` / `lifestage` / `age_min` / `age_max` / `ref_kind`（range·min·max·bmi·空=不判定）/ `ref_low` / `ref_high` / `warn_low` / `warn_high` / `ref_scope` / `ref_note` |
| `ph_sources` | 实体数据源 | `person_key` / `metric_key` / `entity_id` / `collect_mode`（change·interval）/ `interval_sec` / `value_mode`（absolute·delta）/ `enabled` / `last_value` / `last_ts` / `last_poll_at` / `last_error` |

- 唯一键：`ph_samples(person_key, metric_key, source_key, start_ts, end_ts)`、`ph_daily(person_key, metric_key, date)`、`ph_metric_refs(metric_key, gender, lifestage, age_min, age_max)`、`ph_sources(person_key, metric_key)`；
- `age_months` 在入库时按「样本 `date` − 用户 `birth_date`」计算；`ref_status` 由年龄命中的 `ph_metric_refs` 计算；
- 阈值表 `ph_metric_refs` 中 `age_min <= age_years < age_max`，0–121 表示全年龄；`ref_kind` 为空表示该年龄不判定（儿童 BMI/体重当前如此，等生长百分位）；
- 点与区间共用一张表：点数据 `end_ts = start_ts`、`duration_sec = 0`；区间跨天按重叠秒数分摊到各天；
- 位置列：`lon` / `lat` / `province` / `city` / `district` / `coord_source` / `loc_status`（空 = 未处理，`ok` = 已定位，`no_footprint` = 当天无足迹；另预留 `too_far` / `error`）/ `loc_kind`（`interp`·`hold_static`·`hold_last`·`prev_day`·`first_day`）/ `loc_ts` / `loc_gap_sec` / `loc_updated_at`；
- 索引 `ix_ph_samples_*` 按 `(person_key, date)`、`(person_key, metric_key, start_ts)` 等建立，日汇总与查询都不扫全表。
- **存储瘦身（v6.6.1）**：删掉 `source_name`（恒等于 `source_key`）、`product_type` / `timezone` / `is_user_entered`（从未有值）、`batch_id`（只写不读）、`loc_ts` / `loc_gap_sec` / `loc_updated_at`（可推导或从未使用）、`created_at` / `updated_at`（无读取）以及 `tz_offset`；同时删除 `ix_ph_samples_batch` 与 `ix_ph_samples_external`（`external_id` 当前全空）。上报响应里仍会返回 `batch_id`，只是不再落库。

#### 29.3 创建用户（拿到上报地址）

「系统配置 → ❤️ 个人健康 → 用户」新建，或直接调接口（**所有调用都需 `?key=`**；管理页会自动带上）：

```http
POST /api/ha_data_store/ph/users
{"person_key":"pobaby","name":"宝宝","birth_date":"2015-06-15",
 "gender":"boy","lifestage":"child","auto_geo":true,"enabled":true}
```

| 字段 | 说明 |
|---|---|
| `person_key` | 小写字母/数字/下划线，**建后不可改**，查询参数 `person` 用它 |
| `name` | 显示名（可中文），实体名与上报返回里用它 |
| **`birth_date`** | **必填**，`YYYY-MM-DD`；用于按样本日期反推年龄、匹配年龄段阈值。老用户为空时需编辑补全 |
| `gender` | `boy` / `girl`，空 = 通用阈值；影响儿童血压、腰围等性别差异 |
| `lifestage` | `child` / `adult` / `elder`，空 = 通用；有生日时年龄段优先，此字段只作无生日老用户兜底 |
| `auto_geo` | 上报后自动补当天坐标（默认开） |
| `enabled` | 停用后上报 403、实体移除（样本保留） |
| `color` / `remark` | 仅展示 |

新建后返回 `user.token`，上报地址：

```
http://<HA 地址>/api/ha_data_store/ph/ingest/<token>?key=<全局 API Key>
```

- `/ph/post/<token>` 是同一入口的备用路径，两者完全等价；
- 地址泄露或想换：`POST /ph/users/token {"person":"pobaby"}`，旧地址立刻失效；
- 只有**创建过用户**之后该地址才有效，token 不存在返回 404。

#### 29.4 上报格式

```http
POST /api/ha_data_store/ph/ingest/<token>?key=<API Key>
Content-Type: application/json
```

单条对象、数组、或 `{"source":"…","samples":[…],"workouts":[…]}` 三种都接受：

```json
{
  "source": "iphone15pro",
  "samples": [
    {"metric": "steps", "start": "2026-12-08 16:00:33", "end": "2026-12-08 16:01:29", "value": 80, "unit": "count"},
    {"metric": "heart_rate", "start": "2026-12-08T08:12:00+08:00", "value": 62},
    {"metric": "sleep", "start": "2026-12-07 23:40:00", "end": "2026-12-08 07:20:00", "value": "in_bed", "duration": 27600}
  ],
  "workouts": [
    {"type": "Running", "start": "2026-12-08 07:00:00", "end": "2026-12-08 07:32:00",
     "energy_kcal": 310, "distance_m": 5200, "mets": 9.1, "indoor": false}
  ]
}
```

样本字段：

| 字段 | 必填 | 说明 |
|---|---|---|
| `metric` | 是 | 指标 key（`steps`）或标题/别名（`步数`）；**不认识的指标自动注册**并出现在 `auto_metrics` |
| `start` | 是（或用 `date`+`time`） | **时间点**。别名：`ts` / `start_ts` / `timestamp` / `datetime` / `at` / `time_point`；也可用 `date` + `time` 分开给（见 29.4.1）。支持 `2026-12-08`、`2026-12-08 16:00`、`2026-12-08 16:00:00`、带偏移 `+08:00`、10/13 位 epoch；**都只取字面墙钟入库，时区偏移不落库、不做换算** |
| `date` / `time` | 与 `start` 二选一 | 只有 `date` = 当天 `00:00:00`；`date` + `time`（如 `16:00`）会拼成时间点，适合快捷指令日期、时间分两个字段 |
| `end` | 否 | 区间结束；不传 = 点数据（`end = start`） |
| `duration` | 否 | 只有 `end` 缺失时才生效（秒） |
| `value` | 否 | 数字入 `value_num`，字符串入 `value_text`（睡眠阶段用 `in_bed`/`asleep`/`core`/`deep`/`rem`/`awake`） |
| `unit` | 否 | 必须与指标字典一致，否则整条 `ignored`（`unit_mismatch`） |
| `source` | 否 | 来源标识（默认取批量 `source`，再默认 `shortcut`）；同指标同天的多来源按 `agg_policy` 合并 |
| `external_id` / `uuid` / `sample_id` | 否 | 客户端样本 ID（iOS 为 HealthKit UUID，其他平台可填自己的记录 ID）；给了就按它做精确去重，重复上传永远覆盖同一行 |
| `post` / `via_post` | 否 | 客户端标记「这是实时上报」，存进 `via_post`（=1）；不带则 NULL，代表历史导入。更新时不会被清除 |
| `product_type` / `timezone` / `is_user_entered` / `meta` | 否 | 原样保存，便于追溯设备与原始字段 |

锻炼字段：`type`（或 `activity_type` / `activity`）/ `start` / `end` / `energy_kcal` / `distance_m` / `mets`（或 `avg_mets`）/ `indoor` / `source`。

返回：

```json
{"success": true, "person": "宝宝", "batch_id": "a1b2c3d4e5f6",
 "received": 3, "inserted": 2, "updated": 1, "ignored": 0, "deduped": 0,
 "ignored_details": [], "auto_metrics": [],
 "workouts_inserted": 1, "workouts_updated": 0, "workouts_ignored": 0,
 "dates_recomputed": ["2026-12-08"], "rebuild_error": ""}
```

**去重规则**（重复的计入 `deduped`，不会报错）：

1. 有 `external_id` → 按 `(person, metric, external_id)` 找旧行；
2. 否则按 `(person, metric, source_key, start_ts)` 找；
3. 找到后：**较短的新区间不收缩已有区间**（跳过）；`end`/值/单位完全没变也跳过；
4. 区间变长或值变化 → 更新**同一行**（所以「今日步数」反复上传只有一行）；
5. 重算日汇总前再按 `(source, start)` 做一次防御性去重。

`?defer_rollup=1`：只写原始样本、不重算日汇总（批量导入时先全量导入，最后统一 `POST /ph/rebuild` 快得多）。

**派生指标**：`bmi` / `pulse_pressure` / `waist_hip_ratio` 不允许上报（`derived_metric`），查询时按最新原始值计算；`age_months` 与 `ref_status` 由后端在入库时计算，不需要客户端传。

##### 29.4.1 只有「时间点 + 值」怎么传（没有 start / end）

快捷指令、Tasker、脚本常常只拿得到「某一刻 + 一个数」（例如「现在的步数」、一次心率），没有区间。**这种情况只传时间点即可，`end` 不用传**——后端按「点样本」存：`end_ts = start_ts`、`duration_sec = 0`。

时间点的字段名任选其一：`start`、`ts`、`start_ts`、`timestamp`、`datetime`、`at`、`time_point`；也支持 `date` + `time` 分开给。

下面几种写法都落到 `2026-12-08 16:00:00`（epoch 按 **UTC 墙钟**解读，所以要传 16:00Z 对应的 `1796745600`）：

| 写法 | JSON 片段 | 说明 |
|---|---|---|
| `start` | `"start":"2026-12-08 16:00:00"` | 最直观，推荐 |
| `at` | `"at":"2026-12-08T16:00:00+08:00"` | 带偏移也只看字面墙钟，存进去还是 `16:00` |
| `date` + `time` | `"date":"2026-12-08","time":"16:00"` | 快捷指令把日期、时间拆成两个变量时直接用 |
| `timestamp` | `"timestamp":1796745600` | 10 位秒 / 13 位毫秒都认；按 UTC 墙钟 → `16:00:00` |
| `ts`（字符串） | `"ts":"1796745600"` | 有些客户端会把数字变成字符串 |

一次传多条（点样本 + 只看日期 + epoch）的完整例子：

```http
POST /api/ha_data_store/ph/ingest/<token>?key=<API Key>
Content-Type: application/json
```

```json
{"source":"shortcut","samples":[
  {"metric":"steps","date":"2026-12-08","time":"16:00","value":2195},
  {"metric":"heart_rate","timestamp":1796716800,"value":62},
  {"metric":"weight","date":"2026-12-08","value":65.2}
]}
```

```json
{"success":true,"received":3,"inserted":3,"updated":0,"ignored":0,"deduped":0,
 "dates_recomputed":["2026-12-08"]}
```

规则：

- **不做任何时区换算**：你传 `2026-12-08 06:53:52`，库里就是 `date=2026-12-08`、`time_str=06:53:52`，查询返回的 `start` 也是这个字面值；`start_ts` 只是同一个墙钟的数值编码（反解等于 `date`+`time_str`），用于排序/去重；
- **带偏移的字符串也只看字面**：`2026-12-08T06:53:52+08:00` 存进去还是 `06:53:52`，偏移不落库——要换时区请在**上传前**自己算好；
- **`end` 省略 = 点样本**，查询、日汇总、实体照常工作；
- `time` 只给 `16:00` 时**必须同时给 `date`**；单独给 `time` 会判 `bad_time`；
- 只给 `date` = 当天 `00:00:00`（适合体重、体脂这类只关心哪天的数据）；
- **epoch 按 UTC 墙钟解读**：`1796716800` = `2026-12-08 08:00:00`。想存北京时间 16:00，要么用字符串，要么传 `1796745600`；`tz_offset` 字段已废弃，传了也会被忽略；
- 同一条 `samples` 里可以混用不同写法：同一时刻的 `"2026-12-08 06:53:52"`、`"2026-12-08T06:53:52+08:00"`、`1796712832` 会得到**同一个 `start_ts`**，正常去重成一行。

> ⚠️ **「当天累计值」不要每次换新时间点**
>
> - 去重键是 `(人, 指标, 来源, 开始时间)`：**同一时间点重传会覆盖同一行**，不会越传越多；
> - 但**不同时间点**是不同的点样本，而日汇总对**同一来源**是**相加**的（`max_source` 只在多个来源之间取最大）。所以「今日步数 1000 → 1500 → 2000」若各用一个新时间点上传，当天会记成 **4500**；
> - 正确做法二选一：① 累计值固定用当天同一个时间点（如 `23:59:00`），每次上传覆盖同一行；② 或上传**增量**（每段新增的步数），时间点用该段起始/结束时刻。

#### 29.5 日汇总口径

| 项 | 规则 |
|---|---|
| **按天归属** | `day_rule=start`（默认，按开始时间）或 `end`（按结束时间，睡眠用） |
| **区间分摊** | 跨天按各天重叠秒数比例分摊，入睡跨午夜也能正确落到两天 |
| **多来源合并** | 先按**来源**汇总（同一来源当天的多条点样本**相加**），再在来源之间按策略取：`sum` 全加；`max_source` 取最大的那个来源（默认，避免手机+手表重复计步）；`priority` 按 `source_priority` 顺序取；`avg` 取平均；`merge` / `last` 用于睡眠、体重 |
| **睡眠** | 只累加 `asleep/core/deep/rem` 的分钟，`in_bed/awake` 记 0；没有阶段文本、只带数值的样本（单段睡眠）按 `asleep` 计；`extra` 另存 `in_bed_min/core_min/deep_min/rem_min/awake_min` |
| **`v_sum` vs `v_sum_all`** | `v_sum` = 按策略选出的值（卡片与统计都用它）；`v_sum_all` = 全来源相加，用于核对重复计数 |
| **重算** | 上报自动重算受影响日期；也可 `POST /ph/rebuild {"person":"pobaby","start":"2025-01-01","end":"2025-12-31"}` 按区间重建 |

**正常范围状态与年龄维护（v7.19+）**

- 入库时按 `birth_date` + 样本日期计算 `age_months`，再从 `ph_metric_refs` 按「性别 + 年龄段 → 阶段 → 全年龄」选阈值，写入 `ref_status` / `ref_ver` / `ref_checked_at`；
- **口径分两种**（看阈值的 `ref_scope`）：
  - `sample`：心率、血压、体重、血氧等点测量，按**每个样本**判定，状态写 `ph_samples`；
  - `per_day`：步数、锻炼分钟、站立、活动能量、饮水、睡眠、咖啡因、纤维、钠等**按天累计**指标，单个样本只是当天的增量/片段，**不判定**，状态写在 **`ph_daily`**（`v_sum` = 按策略选出的当天合计）；
  - 好处：一天走 3000 步不会再被拆成几十条「偏低」；「零散 4 步」「192 步」这类增量样本不再出现在异常明细里；
- 状态：`normal` / `high` / `low` / `borderline_high` / `borderline_low`；无阈值/儿童 BMI 等为 `''`（未判定）；
- 改阈值或生日**不会自动重算**：管理页「数据维护」提供
  - **年龄维护**：按生日 + 样本日期回填年龄并重算状态（同时重算日汇总状态）；
  - **重算待更新**：只写 `ref_ver` 不一致的行；
  - **只补空值**：只处理 `ref_status=''`；
  - **全部重算**：逐行重算并强制写回（结果相同也写，`updated=total`、`skipped=0`）；
- 升级后的第一次启动会自动给旧库 `ph_daily.ref_status` 补空值（只补空，不覆盖已有状态）；
- 时间段可选；全量扫描 100 万行较慢，建议先用日期段。

##### 29.5.1 从 HA 实体采集（数据源）

除了外部 POST，也可以直接把 HA 实体接到某个指标；**这是“让健康数据自动来自 HA 实体”的入口**，不需要写快捷指令。

**配置步骤**

1. 系统配置 → ❤️ 个人健康 → 用户；
2. 找到目标用户，点「数据源」（或行内展开）；
3. 填：指标、实体 ID、采集方式、取值、间隔；
4. 保存后立即按当前实体值采集一次，之后按配置持续采集。

**字段**

| 字段 | 说明 |
|---|---|
| `metric_key` | 目标指标，如 `steps` / `heart_rate` / `weight`；派生指标不能配 |
| `entity_id` | HA 实体，如 `sensor.xxx` / `input_number.xxx`；实体状态必须是数字 |
| `collect_mode` | `change` 实体变化 / `interval` 间隔轮询 |
| `interval_sec` | 间隔模式秒数，最小 5，默认 300 |
| `value_mode` | `absolute` 实体值 / `delta` 本次−上次 |
| `enabled` | 停用后不再采集（历史样本保留） |

**两种采集方式**

| 方式 | 触发 | 同值处理 |
|---|---|---|
| `change` | 实体状态变化立即采集 | 同一来源近 24 小时同值跳过（避免状态抖动刷库） |
| `interval` | 每 `interval_sec` 秒轮询一次 | **每次轮询都写一条**（同值也写），时间用轮询时刻 |

**两种取值方式**

| 取值 | 样本值 | 适用 |
|---|---|---|
| `absolute` | 实体当前值 | 心率、体重、体温、血氧等点值指标 |
| `delta` | 本次实体值 − 上次实体值 | 步数、距离、活动能量、饮水等累计/增量指标 |

- `last_value` 始终保存实体绝对值，不会因 `delta` 变成差值；
- 首次采集没有上次值 → 按当前实体值作为第一条；
- 计数器清零/回绕（本次 < 上次）→ 本次值当增量；
- 间隔模式差值为 0 也会写一条 0，保证时间序列连续；日汇总不会重复累加。

**示例**

```http
POST /api/ha_data_store/ph/sources
{"id": 5, "person_key":"cs", "metric_key":"steps", "entity_id":"input_number.ce_shi_2",
 "collect_mode":"interval", "interval_sec":60, "value_mode":"delta", "enabled":true}
```

`POST` 不带 `id` 为新增，带 `id` 为修改；同一用户同一指标只能一条（重复会 400）。
`GET /ph/sources?person=cs` 查看状态：`last_value` / `last_ts` / `last_poll_at` / `last_error`；
`DELETE /ph/sources?id=5` 删除（已采集样本保留）。

**写入链路**

实体 → `HealthSourceManager` → `ingest_batch` → `ph_samples`（自动算 `age_months` / `ref_status`、更新 `ph_daily`）→ 卡片/查询/实体快照。

**注意**

- 实体不可用、状态非数字、单位无法换算时只记 `last_error`，不写样本；
- 间隔是 1 秒 tick 检查到期，实际触发可能在设定值 +1 秒左右；
- 频率过高（如 5 秒）会产生大量样本，长期使用建议 ≥30 秒或改用 `change`；
- 累加类指标务必用 `value_mode=delta`，否则每次轮询记录累计值会让日汇总重复累加。

#### 29.6 内置指标

内置 **49 个指标**（`ph_metrics.builtin=1`，字典可在「系统配置 → ❤️ 个人健康 → 指标」里改标题/单位/聚合/别名/卡片展示）。上报时 `metric` 可以写 key、标题或任一别名（大小写、空格不敏感）；**不在表里的指标会自动注册**，不会报错。

- `agg`：单条样本的聚合方式（`sum` 累加 / `avg` 平均 / `last` 取最后 / `duration` 按时长 / `first` 取首个）；
- `多源`：同一天有多个来源（手机+手表+第三方 App）时的合并策略，`max_source` = 取最大值防重复计步，`sum` = 全加，`avg` = 平均，`last` = 取最新来源，`merge` = 按阶段合并（睡眠）；
- `卡片`：`card_enabled`，是否进入实体 7 天快照与卡片首页；常用指标默认开启，其余可在字典里打开。

| `metric_key` | 名称 | 单位 | 类别 | `agg` | 多源 | 卡片 | 别名（上报时可用） |
|---|---|---|---|---|---|---|---|
| `steps` | 步数 | count | activity | sum | max_source | ✓ | 步数、步数计数、step_count、stepcount |
| `distance` | 步行+跑步距离 | km | activity | sum | max_source | ✓ | 距离、步行距离、跑步距离、distance_walking_running |
| `flights` | 爬楼层数 | count | activity | sum | max_source | ✓ | 爬楼、爬楼层数、flights_climbed |
| `active_energy` | 活动能量 | kcal | activity | sum | sum | ✓ | 活动能量、活动热量、activeenergyburned |
| `basal_energy` | 基础能量 | kcal | activity | sum | sum | ✓ | 基础能量、静息能量、basalenergyburned |
| `exercise_minutes` | 锻炼分钟 | min | activity | sum | sum | ✓ | 锻炼分钟、锻炼时间、exercise、exercise_time |
| `stand_minutes` | 站立分钟 | min | activity | sum | sum | ✓ | 站立分钟、站立时间、stand、stand_time |
| `heart_rate` | 心率 | bpm | vitals | avg | avg | ✓ | 心率、heartrate |
| `resting_hr` | 静息心率 | bpm | vitals | avg | avg | ✓ | 静息心率、resting_heart_rate |
| `hrv` | 心率变异性 | ms | vitals | avg | avg | ✓ | 心率变异性、hrv_sdnn、sdnn |
| `respiratory_rate` | 呼吸频率 | 次/分 | vitals | avg | avg | ✓ | 呼吸频率、呼吸率、respiratoryrate |
| `sleep` | 睡眠 | min | sleep | duration | merge | ✓ | 睡眠、睡眠阶段、睡眠分析、sleep_stage、sleepanalysis |
| `weight` | 体重 | kg | body | last | last | ✓ | 体重、body_mass、bodymass |
| `body_fat` | 体脂率 | % | body | last | last | ✓ | 体脂率、体脂、body_fat_percentage、bodyfatpercentage |
| `height` | 身高 | cm | body | last | last | ✓ | 身高 |
| `bp_systolic` | 收缩压 | mmHg | body | last | last | ✓ | 收缩压、高压、systolic、blood_pressure_systolic |
| `bp_diastolic` | 舒张压 | mmHg | body | last | last | ✓ | 舒张压、低压、diastolic、blood_pressure_diastolic |
| `vo2max` | 最大摄氧量 | mL/min·kg | vitals | last | last | ✓ | 最大摄氧量、vo2_max |
| `walking_speed` | 步行速度 | km/h | activity | avg | avg | — | 步行速度、walkingspeed |
| `step_length` | 步长 | cm | activity | avg | avg | — | 步长、walking_step_length、steplength |
| `double_support` | 双支撑占比 | % | activity | avg | avg | — | 双支撑、双支撑占比、walking_double_support |
| `walking_asymmetry` | 步行不对称 | % | activity | avg | avg | — | 步行不对称、walkingasymmetry |
| `walking_steadiness` | 步行稳定性 | % | activity | avg | avg | — | 步行稳定性、walkingsteadiness |
| `walking_hr_avg` | 步行心率 | bpm | vitals | avg | avg | — | 步行心率、walkingheartrateaverage |
| `lean_mass` | 去脂体重 | kg | body | last | last | — | 去脂体重、瘦体重、leanbodymass |
| `mindful` | 正念 | min | lifestyle | duration | sum | — | 正念、正念分钟、mindful_session、mindfulsession |
| `handwashing` | 洗手 | min | lifestyle | duration | sum | — | 洗手、handwashingevent |
| `env_audio` | 环境音量 | dB | audio | avg | avg | — | 环境音量、environmental_audio_exposure |
| `headphone_audio` | 耳机音量 | dB | audio | avg | avg | — | 耳机音量、headphone_audio_exposure |
| `body_temperature` | 体温 | ℃ | vitals | avg | avg | ✓ | 体温、body_temperature、temperature、bodytemp |
| `blood_oxygen` | 血氧 | % | vitals | avg | avg | ✓ | 血氧、血氧饱和度、blood_oxygen、spo2、oxygen_saturation |
| `blood_glucose` | 空腹血糖 | mmol/L | vitals | avg | avg | ✓ | 血糖、空腹血糖、blood_glucose、glucose、fasting_glucose |
| `blood_glucose_post` | 餐后2h血糖 | mmol/L | vitals | avg | avg | ✓ | 餐后血糖、餐后2h血糖、blood_glucose_post、postprandial_glucose |
| `waist` | 腰围 | cm | body | last | last | ✓ | 腰围、waist、waist_circumference |
| `hip` | 臀围 | cm | body | last | last | — | 臀围、hip、hip_circumference |
| `bmi` | BMI | — | body | last | last | ✓ | bmi、体质指数、body_mass_index（派生，不可上报） |
| `pulse_pressure` | 脉压 | mmHg | body | last | last | — | 脉压、pulse_pressure（派生，不可上报） |
| `waist_hip_ratio` | 腰臀比 | — | body | last | last | — | 腰臀比、waist_hip_ratio、whr（派生，不可上报） |
| `body_water` | 体水分 | % | body | last | last | — | 体水分、body_water、water_percentage |
| `muscle_mass` | 肌肉量 | kg | body | last | last | — | 肌肉量、muscle_mass、skeletal_muscle_mass |
| `bone_mass` | 骨量 | kg | body | last | last | — | 骨量、bone_mass |
| `visceral_fat` | 内脏脂肪等级 | 级 | body | last | last | — | 内脏脂肪、内脏脂肪等级、visceral_fat、visceral_fat_level |
| `dietary_water` | 饮水量 | ml | lifestyle | sum | sum | — | 饮水、饮水量、喝水、dietary_water、water_intake |
| `caffeine` | 咖啡因 | mg | lifestyle | sum | sum | — | 咖啡因、caffeine |
| `fiber` | 膳食纤维 | g | lifestyle | sum | sum | — | 膳食纤维、纤维、fiber、dietary_fiber |
| `protein` | 蛋白质 | g | lifestyle | sum | sum | — | 蛋白质、protein、dietary_protein |
| `carbohydrates` | 碳水 | g | lifestyle | sum | sum | — | 碳水、碳水化合物、carbohydrates、carbs |
| `fat` | 脂肪 | g | lifestyle | sum | sum | — | 脂肪、fat、dietary_fat |
| `sodium` | 钠 | mg | lifestyle | sum | sum | — | 钠、sodium、dietary_sodium |

注意：

- **单位必须与上表一致**（大小写和空格不敏感），否则整条样本 `ignored`，原因 `unit_mismatch`；不确定就干脆不传 `unit`，后端会补指标字典里的单位；
- 睡眠是**区间样本**：一条记录一个阶段（`value` 填 `in_bed` / `asleep` / `core` / `deep` / `rem` / `awake`），跨午夜由系统按重叠秒数分摊；
- 华为 / 小米等把「睡眠」导出成一整段（只有总时长）也能用：直接 `metric=sleep`、`value=<分钟数>`、`unit=min`，后端会按 `asleep` 计入，不要求阶段拆分；
- **BMI / 脉压 / 腰臀比**是派生指标，不能上报；查询 `ph_latest` 时按最新原始值现算；
- **儿童 BMI/体重**当前阈值表标记为「不判定」（需生长百分位），不会给出成人 BMI 的正常/异常结论。

#### 29.7 查询

统一入口（**所有调用都需 `?key=`**，管理页会自动带上；GET / POST 均可，POST 可把参数放 JSON body）：

```http
GET /api/ha_data_store/ph?type=ph_daily&person=pobaby&metric=steps&from=2026-12-01&to=2026-12-08&key=<API Key>
```

返回统一 `{"success": true, "type": "ph_daily", "data": {…}}`。

| type | 主要参数 | 用途 |
|---|---|---|
| `ph_users` | — | 用户列表（不含 token） |
| `ph_metrics` | `category?`、`enabled?` | 指标字典 |
| `ph_overview` | `person?`、`days`、`to?` | 7 天紧凑快照（实体同口径）；`users[]` 含 `gender` / `lifestage` / **`birth_date`** |
| `ph_daily` | `person`、`metric(s)?`、`from`、`to`、`days?`、`fill?` | 日序列（缺失日期可补 `null`/`0`） |
| `ph_trend` | `person`、`metric(s)`、`bucket=year\|month\|day\|hour`、`from/to/days?`、`year?`、`month?`、`date?`、`agg?`、`fill?`、`limit?`、`province?`/`city?`/`district?` | **趋势下钻聚合**：年→月→日→时，只回少量桶点；可按地点过滤（睡眠除外） |
| `ph_series` | `person`、`metric`、`from`、`to`、`bucket=auto\|day\|hour\|raw` | 时序；`raw` 返回逐条 start/end |
| `ph_summary` | `person`、`metric(s)?`、`from`、`to`、`compare=prev\|yoy` | 区间统计 + 环比/同比 |
| `ph_latest` | `person` | 各指标最新值 + 距今天数 + `status` / `stale` / `ref` / `age_months` |
| `ph_audit` | `person`、`date` | 单日多来源核对（`src_json` / `v_sum` / `v_sum_all`） |
| `ph_calendar` | `person`、`year`、`month?` | 日历热力 |
| `ph_hourly` | `person`、`date` | 当天 0–23 时分布 |
| `ph_weekday` | `person`、`metric(s)?`、`from`、`to` | 周几分布 |
| `ph_query` | 见下 | **通用查询**：聚合 + 分组 + 筛选 |
| `ph_records` / `ph_detail` | 见下 | **时段明细**（精确到秒） |
| `ph_status` | `person` | 上报时间、样本数、各指标覆盖、坐标覆盖率 |
| `ph_user_sources` | `person?` | 实体数据源列表（采集方式/间隔/取值模式/最后状态） |
| `ph_metric_refs` | `metric?`、`person?` | 阈值矩阵；带 `person` 时返回按年龄解析后的 `effective` |
| `ph_metric_ref` | `metric`、`person?` | 单指标阈值（等价于 `ph_metric_refs?metric=`） |
| `ph_ref_check` | `person`、`metric?`、`from`、`to` | 历史状态检查：各状态计数、待更新数、最近异常 |
| `ph_compare` | `person`、`metric`、`period=week\|month\|year` | 本期 vs 上期 |
| `ph_rank` | `metric`、`from`、`to` | 多用户排行 |
| `ph_sources` | `person`、`from`、`to` | 来源分布（核对重复来源） |
| `ph_meta` | `person?` | 数据总量、时间跨度、指标数 |
| `ph_periods` | `person`、`metric?` | 有数据的年/年月/年月日 |
| `ph_geo_summary` | `person`、`metric?`、`from`、`to`、`level=province\|city\|district`、`bucket=total\|day\|month` | 按省/市/县汇总；`metric` 留空 = 按样本数统计。每行带 `lon/lat/days/samples/last_ts` |
| `ph_geo_agg` | `person`、`metric(s)`/`categories`、`from/to/days`、`bucket=day\|week\|month\|year`、`group=region/date/weekday/metric`、`level`、`cities/provinces/districts`、`agg`、`order/limit/min_days`、`home/exclude_home/only_away` | **通用地理聚合**：多城市 × 日期/类型；行带 `sum/count/samples/avg/min/max/first/last` |
| `ph_city_stats` | `person`、`metric(s)`、`from/to/days`、`level`、`cities`、`agg` | 城市×指标汇总（对比矩阵） |
| `ph_city_series` | 同上 + `bucket` | 多城市时序（region+metric） |
| `ph_city_rank` | 同上 + `order/limit` | 城市排行 |
| `ph_city_matrix` | 同上 + `bucket` | 城市×日期矩阵（热力） |
| `ph_city_hours` | `person`、`date`、`metric(s)`、`level`、`cities`、`agg` | 某天城市×0–23 时 |
| `ph_trips` | `person`、`from/to/days`、`metric(s)`、`max_trips`、`merge_gap_hours`、`min_hours` | 行程 + 每趟指标 + `km` + `home_metrics` |
| `ph_geo_points` | `person`、`from`、`to`、`limit` | 带 `lon/lat` 的样本点（地图/散点） |
| `ph_city_timeline` | `person`、`from`、`to` | 城市时间线（连续同城合并） |
| `ph_sleep` | `person`、`from`、`to` | 睡眠会话 + 各阶段分钟 |
| `ph_workouts` | `person`、`from`、`to`、`type?` | 锻炼记录（含起终点省市区） |
| `ph_ref_summary` | `person?`、`metric?`、`from/to/days` | 状态总汇总（正常/异常/未判定/异常率 + 按用户） |
| `ph_ref_persons` | `metric?`、`from/to` | 按用户统计状态/异常率 |
| `ph_ref_metrics` | `person?`、`metric?`、`from/to` | 按指标统计状态/异常率/待更新 |
| `ph_ref_timeline` | `person?`、`metric?`、`bucket=day\|week\|month\|year`、`from/to` | 状态趋势 |
| `ph_ref_series` | `person`、`metric`、`from/to`、`limit/offset` | 单指标状态序列；`per_day` 指标返回每天合计（`daily=true`、`time` 为空） |
| `ph_ref_abnormal` | `person?`、`metric?`、`status`、`from/to`、`limit/offset` | 异常明细；`status=abnormal` 等价于排除正常/未判定；`per_day` 指标一行 = 一天（`scope=day`、`value` 为日合计），点测量指标仍按样本 |
| `ph_ref_latest` | `person`、`abnormal_only?`、`status?` | 各指标最新状态，可只看异常 |
| `ph_ref_coverage` | `person?`、`metric?`、`from/to` | 已判/未判/待更新/年龄缺失覆盖率 |
| `ph_ref_rank` | `person?`、`metric?`、`from/to`、`min_total/limit` | 指标异常率排行 |
| `ph_ref_source` | `person?`、`metric?`、`from/to` | 按来源统计状态分布 |
| `ph_ref_hour` | `person?`、`metric?`、`from/to` | 按小时统计状态分布 |
| `ph_ref_streaks` | `person?`、`metric?`、`from/to`、`limit` | 连续异常天数排行 |
| `ph_workout_stats` | `person`、`from/to`、`type?` | 运动类型/次数/总时长/能量/距离汇总 |

**健康维护接口（非查询类型）**

| 方法/路径 | 用途 |
|---|---|
| `GET/POST/DELETE /ph/users` | 用户增删改（`birth_date` 必填）、token 查看 |
| `POST /ph/users/token` | 重置某用户上报地址 |
| `GET/POST/DELETE /ph/sources` | 实体数据源列表/新增/修改（带 `id`）/删除 |
| `GET/POST /ph/metrics`、`POST /ph/metrics/create`、`DELETE /ph/metrics?metric=` | 指标字典增删改（有样本的指标只停用） |
| `GET/POST /ph/metrics/refs` | 读取/整体替换某指标的年龄段阈值矩阵 |
| `POST /ph/ref_rebuild`、`GET /ph/ref_rebuild` | 启动状态/年龄重算并查询进度（`refresh_age=true` = 年龄维护） |
| `POST /ph/rebuild`、`POST /ph/dedupe` | 重建日汇总、清理重复样本 |

**状态（`ref_status`）查询族（v7.19+）**

所有 `ph_ref_*` 都是只读查询，统一支持 `person`（部分类型可空 = 全部用户）、`metric`、`from`/`to`/`days`；返回里的状态值为 `normal` / `high` / `low` / `borderline_high` / `borderline_low` / `unchecked`（空字符串在聚合中显示为 `unchecked`）。

```bash
# 某用户最近 30 天状态汇总
GET /ph?type=ph_ref_summary&person=cm&days=30
# 所有用户异常率
GET /ph?type=ph_ref_persons&days=30
# 步数最近 30 天按日状态趋势
GET /ph?type=ph_ref_timeline&person=cm&metric=steps&days=30&bucket=day
# 步数样本级状态序列
GET /ph?type=ph_ref_series&person=cm&metric=steps&days=30&limit=500
# 只看高危/偏低异常
GET /ph?type=ph_ref_abnormal&person=cm&status=high,low&days=30
# 最新状态只看异常
GET /ph?type=ph_ref_latest&person=cm&abnormal_only=1
# 状态覆盖率（已判/未判/待更新）
GET /ph?type=ph_ref_coverage&person=cm&days=30
# 连续异常
GET /ph?type=ph_ref_streaks&person=cm&days=90
```

**地理聚合族（v6.7.0）的公共口径**

- 每天归到**当天停留最长**的城市（`day_rule=longest|last|first`），从 `ph_city_timeline` 的时间线推导；
- 指标取当天的 `ph_daily`；`count`=有值天数、`samples`=原始样本数、`avg/sum/min/max/first/last` 全给；
- 多城市用 `cities=西安市,青岛市`；省/县用 `provinces`/`districts`；`level` 决定分组粒度；
- 睡眠 0（只有卧床、没有阶段）默认不计；`sleep_zero=include` 可放开；
- `ph_trips` 的 `home` 默认样本最多城市，`km` 用 `data/china_city.json` 城市中心算。

**「最新 N 天」：所有带 `from`/`to` 的查询都支持 `days=N`**

不传 `from` 时，`days=N` 自动取截至 `to`（默认今天）的**最近 N 天**；显式 `from` 优先，
原有 `from/to` 调用完全不受影响。返回里的 `from`/`to` 是解析后的真实区间，便于核对。
URL 不带日期 ⇒ 可以固定写进 REST 传感器 / 自动化，每天自动滚动：

```bash
# 最近 30 天，步数 + 心率 + 睡眠 的按日矩阵（ph_daily 的 series 结构）
GET /ph?type=ph_daily&metrics=steps,heart_rate,sleep&days=30

# 最近 7 天，步数按日聚合（扁平 rows，适合排行/筛选）
GET /ph?type=ph_query&metrics=steps&days=7&group=day&agg=sum

# 最近 14 天的原始明细（精确到秒）
GET /ph?type=ph_records&metrics=heart_rate&days=14
```

适用类型：`ph_daily`、`ph_trend`、`ph_series`、`ph_summary`、`ph_weekday`、`ph_rank`、`ph_sources`、
`ph_query`、`ph_records`、`ph_sleep`、`ph_workouts`、`ph_geo_summary`、`ph_geo_points`、
`ph_city_timeline`。`ph_overview` 的 `days` 本来就是快照天数，语义不变。

**趋势下钻 `ph_trend`（v6.6.8）**

把 `ph_daily`（小时桶用 `ph_samples`）按桶聚合成少量点，专供趋势图「全部年份 → 年 → 月 → 日 → 时」下钻；
**不返回原始行**，十年数据也只回几十个桶点。

| 参数 | 取值 | 说明 |
|---|---|---|
| `person` | — | 只有一个用户时可省略 |
| `metric` / `metrics` | `weight` / `bp_systolic,bp_diastolic` | 逗号分隔多个；每个指标按自己的 agg |
| `bucket` | `year`（默认）/`month`/`day`/`hour` | 桶粒度 |
| `from` / `to` | 日期 | 优先于 `year/month/date`；也支持 `days=N` |
| `year` / `month` / `date` | `2026` / `5` / `2026-05-04` | 下钻定位；`hour` 用 `date` |
| `agg` | `sum/avg/min/max/count/first/last` | 覆盖指标自身口径；默认：sum→求和，duration→平均每晚，last→年末/月末值，其余平均 |
| `fill` | `0/1` | 1 = 补齐空桶为 `null`，年/月/日/时连续 |
| `limit` | 2000 | 最大点数，超出保留最近部分 |
| `province` / `city` / `district` | `陕西省` / `西安市` / `未央区` | **按地点过滤**：只统计有坐标（`loc_status=ok`）的样本；睡眠暂不支持 |

返回：

```json
{"person":"cm","bucket":"year","agg":"auto","from":"2016-01-01","to":"2026-12-31",
 "series":[{"metric":"weight","title":"体重","unit":"kg","decimals":1,"agg":"avg",
            "points":[{"key":"2016","label":"2016","value":3.55,"sum":7.1,"avg":3.55,
                       "min":3.5,"max":3.6,"n":2,"days":2,"first":"2016-10-21","last":"2016-10-22"}]}]}
```

`key` 就是下一级下钻参数：年 `"2026"`、月 `"2026-05"`、日 `"2026-05-04"`、时 `"2026-05-04 14"`。

```bash
# 全部年份（体重年平均；fill=1 补齐 2017-2019 空年）
GET /ph?type=ph_trend&person=cm&metrics=weight&bucket=year&agg=avg&fill=1
# 2026 年按月
GET /ph?type=ph_trend&person=cm&metrics=weight&agg=avg&year=2026&bucket=month&fill=1
# 2026-05 按日
GET /ph?type=ph_trend&person=cm&metrics=weight&agg=avg&year=2026&month=5&bucket=day&fill=1
# 2026-05-04 按小时（步数）
GET /ph?type=ph_trend&person=cm&metrics=steps&agg=sum&date=2026-05-04&bucket=hour&fill=1
# 只看西安市的步数（有坐标样本）
GET /ph?type=ph_trend&person=pobaby&metrics=steps&bucket=year&agg=sum&city=西安市
# 城市分布（metric 留空 = 样本数 + 经纬度，供地图）
GET /ph?type=ph_geo_summary&person=pobaby&level=city&days=90
```

**通用查询 `ph_query`**

| 参数 | 取值 | 说明 |
|---|---|---|
| `person` | — | 只有一个用户时可省略 |
| `metric` / `metrics` | `steps,heart_rate` | 逗号分隔多个；留空 = 全部启用指标 |
| `from` / `to` | `2026-12-01` 或 `2026-12-01 08:00:00` | 时间段，可精确到秒 |
| `days` | 数字 | 只在没给 `from` 时生效：最近 N 天（截至 `to`，默认今天），固定 URL 用 |
| `agg` | `sum`（默认）`avg` `min` `max` `count` `first` `last` | 聚合方式 |
| `group` | `day`（默认）`week` `month` `year` `weekday` `hour` `metric` `source` `province` `city` `district` `none` | 分组维度 |
| `source` | 来源标识 | 只看某个来源 |
| `loc` | `ok` / `missing` / `none` / `no_footprint` | 位置筛选（已定位 / 未定位 / 无坐标 / 无足迹） |
| `min_value` / `max_value` | 数字 | 单条样本数值范围 |
| `category` | `activity` / `vitals` / `body` / `sleep` / `lifestyle` / `audio` | 按指标类别收窄 |
| `dedupe` | `1`（默认）/ `0` | `1` = 同天同分组多来源只取一个（与 `ph_daily.v_sum` 同口径）；`0` = 全来源累加 |
| `order` | `value_desc` / `value_asc` / `desc` / `asc` | 默认按时间正序 |
| `limit` / `offset` | 数字 | 默认 1000 / 0 |

```bash
# 2025 年每个城市走了多少步（同天多来源只算一个）
GET /ph?type=ph_query&metric=steps&from=2025-01-01&to=2025-12-31&group=city&agg=sum&order=value_desc

# 2026-12-08 每小时步数
GET /ph?type=ph_query&metric=steps&from=2026-12-08&to=2026-12-08&group=hour&agg=sum

# 2025 年周几平均步数
GET /ph?type=ph_query&metric=steps&from=2025-01-01&to=2025-12-31&group=weekday&agg=avg

# 2026-12 合计（只给一行）
GET /ph?type=ph_query&metric=steps&from=2026-12-01&to=2026-12-31&group=none&agg=sum
```

返回 `rows` 每行：`{metric, title, unit, key, value, n, periods}`（`key` 是分组值，如日期/城市/小时；`n` 是原始样本数，`periods` 是参与聚合的天数）。

**时段明细 `ph_records`（别名 `ph_detail`）**

| 参数 | 说明 |
|---|---|
| `person` / `metric(s)` | 同上 |
| `from` / `to` | **可精确到秒**：`2026-12-08 16:00:00`；只给日期按整天 |
| `source` | 只看某来源 |
| `loc` | `ok` / `missing` / `none` / `no_footprint` |
| `min_value` / `max_value` | 单条样本数值范围 |
| `order` | `desc`（默认）/ `asc` |
| `limit` / `offset` | 默认 200，单页最多 5000 |

```bash
# 某天 16:00~17:00 的逐条步数（含起止时间、来源、位置）
GET /ph?type=ph_detail&metric=steps&from=2026-12-08 16:00&to=2026-12-08 17:00&loc=ok&order=asc
```

返回 `{from,to,total,limit,offset,stats:{sum,avg,min,max},rows:[…]}`，每行含 `start` / `end`（可读时间）、`start_ts` / `end_ts`（机器时间）、`duration_sec`、`value`、`unit`、`source`、`province/city/district`、`lon/lat`、`loc_status`。

**时间参数约定**（所有查询通用）：

- `from`/`to` 既接受 `2026-12-08`（按整天），也接受 `2026-12-08 16:00`、`2026-12-08T16:00:00`（精确到秒）；
- **时间段按字面时间比较，不做时区换算**：库里存的是 `date` + `time_str`，`from=06:00&to=07:00` 命中的就是「库里时间为 06:00~07:00」的样本，与上传时写的字面值一致；
- 所有返回样本的查询都输出可读时间（`start` / `end` / `at`，形如 `2026-12-08 16:01:32`），`start_ts` / `end_ts` 仅供机器排序/去重；
- 管理页「API 工具 → 查询类型 → ❤️ 个人健康」会按类型列出全部参数，`ph_query` / `ph_records` 用日期时间选择器。

#### 29.8 实体

设备「个人健康」（identifier `ha_data_store / personal_health`），每个启用用户一个 `sensor.health_<person_key>`：

- `state` = 最近一条样本的时间（`device_class: timestamp`）；
- 属性：`range`（最近 7 天日期）、`values`（每指标每天一个值）、`metrics`（标题/单位/聚合）、`latest`（各指标最新值 + 时间）、`location`（最新位置，含省市区与经纬度）、`cities_7d`、`counts`；其中 `range` / `values` / `metrics` / `latest` / `location` / `cities_7d` 标记为**不写 recorder**，避免撑大数据库；
- 上报后立即刷新（dispatcher），另有 5 分钟兜底刷新；删除或停用用户会移除实体，用户为 0 时连设备一起移除。
- 卡片：用户切换标签显示年龄（按 `birth_date` 计算），hero 右上角显示年龄徽标；点击异常条 chip 或状态胶囊会弹窗列出该用户最近 30 天异常值与正常范围（数据来自 `ph_ref_abnormal`）：弹窗按**异常指标分选项卡**（血压收缩/舒张合并为「血压」），步数/锻炼/饮水等按天指标显示**当天合计**（今天标「今日累计」），点遮罩关闭。

#### 29.9 坐标回填（一生足迹）

- **自动**：`auto_geo=1` 时，上报后对本次涉及的日期后台回填，不阻塞上报；
- **手动**：「一生足迹 → 维护 → 📍 回填坐标」，目标选「仅健康」或「通讯 + 账单 + 健康」，模式 `missing` 只补没补过的；
- 复用足迹的 9 种定位情况（当天插值 / 静止保持 / 最后一点 / 跨天沿用 / 首日兜底 …），按指标 `loc_rule` 取区间参考时刻（`start` / `mid` / `end`，睡眠用 `mid`）；
- 足迹匹配**不区分 user**（谁的足迹都能用来定位），写入 `lon/lat/province/city/district/coord_source/loc_kind/loc_ts`；
- 已有非空省市县不覆盖；没有足迹的日期记 `loc_status=no_footprint`，下次 `mode=missing` 不会重复扫；
- 足迹历史只覆盖有记录的时段（本机为 2024-12-15 起），更早的健康样本保持 `no_footprint`。

#### 29.10 管理页入口

| 位置 | 功能 |
|---|---|
| 系统配置 → ❤️ 个人健康 | 用户增删改（出生日期必填）、上报地址、指标字典/阈值矩阵、数据源、数据维护（年龄维护/状态重算）、测试上报、清理重复样本 |
| 系统监控 → ❤️ 个人健康 | 用户数 / 样本量 / 锻炼数 / 坐标覆盖率 / 各指标最新日期 |
| API 工具 → 查询类型 → ❤️ 个人健康 | 49 种查询的地址生成器，参数可填可选，生成后可直接复制给卡片 |

**安全与凭据（v7.19+）**

- API Key 与管理密码均以哈希落库：API Key 为 `sha256:<hash>`，管理密码为 PBKDF2-SHA256；旧 Key / 旧密码启动时自动迁移且继续可用；
- 管理页不再显示旧 Key 全文（只能看前缀），新建 Key 只显示一次；db_viewer 登录后使用一次性页面会话 Key，数据库同样只存哈希；
- 默认管理密码仍是 `admin` 时，任何能访问 db_viewer 的局域网用户都可登录并拿到页面会话 Key，请立即在「API 工具 → 修改管理员密码」改强密码；
- 健康上报必须同时具备全局 API Key + 用户 token；token 只负责归属，泄露 token 不能单独写库；
- db_viewer 数据/改单元格接口已隐藏并拒绝对 `api_keys`、`api_settings` 等内部表操作；登录页 `error` 参数已转义，`hds_auth` 会话令牌改为随机 secret + 密码哈希派生；
- 改管理密码会删除所有 `__db_viewer__` 页面会话 Key，HA 重启也会清理；旧页面/旧 cookie 随即失效；
- 「数据库浏览 → 显示全部表」必须通过后端 `POST /admin/verify` 校验管理员密码（不再只弹系统 prompt）；删除/清空表、API Key 确认统一使用自定义密码弹窗，输入显示为星号。

#### 29.11 常见问题

- **上报 403**：没带 `key`、API Key 未启用/不匹配，或用户已停用；
- **上报 404**：token 不存在（可能重置过地址）；
- **上报 400 `unit_mismatch`**：`unit` 与指标字典不一致，去掉 `unit` 或改成字典里的单位；
- **不是 iOS / 不是 Apple 健康怎么接**：只要能拿到「时间 + 指标 + 数值」，用任意脚本（Python / Node-RED / Tasker / 快捷指令 / NAS 定时任务）批量 `POST` 到同一个地址即可；`metric` 写表里的 key 或任一别名，没收录的指标会被自动注册，单位对不上就先不传 `unit`（后端按字典补）；
- **数据没进日汇总**：用了 `?defer_rollup=1`，需要再 `POST /ph/rebuild`；
- **步数比手机多**：同一天有多个来源（手机 + 手表 + 第三方 App），把该指标的 `agg_policy` 改成 `max_source`，或在 `source_priority` 里指定优先来源；
- **想看某天某小时的原始数据**：用 `ph_detail`（或等价的 `ph_records`），`from`/`to` 写到秒，`limit` 默认 200、单页最多 5000；
- **`birth_date` 必填**：老用户为空时管理页编辑补全；之后到「数据维护 → 年龄维护」回填历史样本年龄；
- **`ref_status` 为空**：可能是指标没有阈值、儿童 BMI/体重当前不判定，或样本年龄缺失；步数/锻炼/饮水等 `per_day` 指标的样本状态**本来就为空**（状态在 `ph_daily`）；用 `ph_ref_coverage` 查已判/未判；
- **改了阈值但状态没变**：先确认改的是命中的年龄段行（如 18–65），不是全年龄/旧阶段兜底；然后「重算待更新」；
- **间隔采集不产生样本**：确认采集方式=间隔、取值模式；累加类指标（步数/距离/能量）建议「差值」，点值指标（心率/体重）可用「实体值」；
- **旧 `health_records`**：两张表互不影响，旧表只留历史，后续可自行废弃。

---

## API 接口文档

所有 API 通过 `/api/ha_data_store/` 路径访问。外部访问需在 URL 或 Header 中携带 API Key。

> **鉴权（v6.6.6 起，统一强制）**：除纯静态资源（`footprint/embed.js`、`footprint/geo`、
> `ph/ui.js`）、db_viewer 页面本身与登录接口外，**所有接口都必须带有效 API Key**
> （`?key=` 或 `Authorization: Bearer`）；缺 Key / Key 停用一律 403。
> 「实体→网络」的 `push_data/{push_token}`、`push_control/{control_token}`、
> `push_capabilities/{control_token}` 用路径里的随机 token 作密钥（不是匿名）。
> db_viewer 登录后由服务端生成**一次性页面会话 Key**（数据库只存哈希，明文仅本次 HTML），
> 页面内所有请求由全局 `fetch` 包装自动附加；外部长期使用请新建 Key。
> `hds_auth` 登录会话只用于「密钥管理 / 改管理口令 / 日志」这类管理接口，
> **不作为普通数据接口的通行证**。
> **API Key 和管理密码都已哈希存储**：旧 Key/旧密码继续可用，但管理页无法再查看完整旧 Key，只能看前缀；新建 Key 只显示一次。
> 默认管理密码仍是 `admin` 的实例请立即修改，否则局域网内可登录 db_viewer 获取页面会话 Key。

### 数据查询接口

```
GET /api/ha_data_store/query?type=xxx&key=你的APIKey
```

**通用参数：**
| 参数 | 默认值 | 说明 |
|------|--------|------|
| `entity_id` | - | 实体 ID |
| `metric` | - | 指标类型（环境类查询） |
| `date` | - | 日期 `YYYY-MM-DD` |
| `month` | - | 月份 `YYYY-MM` |
| `year` | - | 年份 `YYYY` |
| `start` / `end` | - | 起止日期范围 |
| `limit` | 500 | 返回条数上限（0=不限制） |
| `offset` | 0 | 分页偏移 |
| `order_by` | - | 排序字段（如 `datetime DESC`） |
| `fields` | - | 返回字段（逗号分隔） |
| `detail` | false | 是否返回详细记录（仅汇总类查询） |
| `room` | - | 房间过滤 |
| `key` | - | API Key |

**查询类型一览：**

| type | 说明 | 必需参数 |
|------|------|---------|
| `device_history` | 设备开关记录（按日/月/年智能返回，内嵌汇总） | entity_id |
| `entity_daily_by_year` | 实体按日用电（指定年，含 totals 合计与运行中 running 标记） | entity_id, year |
| `entity_daily_all` | 实体按日用电（全部历史，含 totals 合计与运行中 running 标记） | entity_id |
| `entities_daily_flat` | 全部实体按月按日（平铺：日×设备扁平行 + totals） | month |
| `entities_daily_by_day` | 全部实体按月按日（按日分组：days[].devices + totals） | month |
| `entity_hour_dist` | 实体时段分布（几点使用/分时用电，运行中设备处理） | entity_id + 可选范围 |
| `entity_hour_dates` | 设备小时开启日期（某小时开过哪些天） | entity_id, hour + 可选范围 |
| `entities_period_agg` | 多实体按日/月/年汇聚（每实体 series + totals；view=entity\|date） | entities(可选), bucket |
| `entities_dates` | 多实体有数据日期（`group=all`(0) 合并 / `entity`(1) 按实体 / **`count`** 按日期数量 / **`both`** 日期数量+实体 / **`simple`** 极简 `list:[{date,count}]` 日期倒序） | entities(可选), start/end/date/month/year |
| `entities_hours_agg` | 多实体时段分布（group=0 合并 / 1 按实体） | entities(可选) |
| `entities_weekday_hours` | 多实体时段分布网格（dim=week\|month\|day × 小时，7/12/31×24） | entities(可选), dim |
| `device_summary` | 纯汇总（只返回统计数字，不返回记录） | entity_id, date/month/year(可选) |
| `env_history` | 环境历史记录（含最新日期、总条数等元数据） | entity_id, metric |
| `env_latest` | 环境最新一条记录 | entity_id, metric |
| `attr_history` | 属性历史 | entity_id, attr_type(可选) |
| `attr_latest` | 属性最新 | entity_id, attr_type(可选) |
| `entities` | 已配置实体列表 | 无 |
| `rooms_daily` | 按房间每日汇总 | date |
| `rooms_multi_metric` | 按房间多指标汇总 | date, room |
| `aggregate_daily` | 所有实体按日聚合 | - |
| `aggregate_monthly` | 所有实体按月聚合 | - |
| `aggregate_yearly` | 所有实体按年聚合 | - |
| `whole_house_usage` | 全屋用电/用时（总计→房间→设备 三级，含运行中设备统计与设备数量） | year(必填)；month/date 可选精确 |
| `ranking_daily` | 日排行榜 | - |
| `ranking_monthly` | 月排行榜 | - |
| `ranking_yearly` | 年排行榜 | - |
| `vacuum_history` | 扫地机器人轨迹历史 | vacuum_id(可选) |
| `electricity_standard` | 电量标准数据 | 无 |
| `health_history` | 健康数据历史 | name(可选) |
| `health_latest` | 最新健康数据 | name(可选) |
| `entity_data_dates` | 实体有数据的所有日期 | entity_id |
| `room_data_dates` | 房间指定月有数据日期（按 device/environment/attribute 多选查询） | room, month, category |
| `xiaoai_history` | 小爱对话记录 | entity_id |
| `printer_years` | 打印机有哪些年数据 | stats_entity |
| `printer_month_dates` | 打印机指定月哪些日期有数据 | stats_entity, month |
| `printer_total` | 打印机合计数据 | stats_entity |
| `printer_monthly_total` | 打印机按年月统计合计数据 | stats_entity |
| `printer_daily_range` | 打印机指定日期区间数据 | stats_entity, start/end |
| `printer_detail` | 打印机指定日期详细数据 | stats_entity, date |
| `user_actions_daily` | 用户动作·指定日期操作记录 | date |
| `user_actions_range` | 用户动作·日期段操作记录 | start/end |
| `user_actions_month_dates` | 用户动作·指定月哪些日期有数据 | month |
| `user_actions_hour_dist` | 用户动作·数据点按小时分布 | entity_id(可选) |
| `user_actions_entity_summary` | 用户动作·实体操作次数排行 | entity_id(可选) |
| `user_actions_user_summary` | 用户动作·按用户汇总 | 无 |
| `user_actions_entity_last_today` | 用户动作·实体当日最后一条记录 | entity_id |

**查询示例：**

```bash
# 查询设备开关记录
curl "http://ha:8123/api/ha_data_store/query?type=device_history&entity_id=switch.fan&date=2024-01-15&key=your_api_key"

# 查询环境历史
curl "http://ha:8123/api/ha_data_store/query?type=env_history&entity_id=sensor.temperature&metric=temperature&limit=100"

# 查询按房间的每日汇总
curl "http://ha:8123/api/ha_data_store/query?type=rooms_daily&date=2024-01-15&key=your_api_key"

# 查询月排行榜
curl "http://ha:8123/api/ha_data_store/query?type=ranking_monthly&month=2024-01&detail=true"

# 查询客厅 2025-01 哪些日期有数据
curl "http://ha:8123/api/ha_data_store/query?type=room_data_dates&room=客厅&month=2025-01&category=device&key=your_api_key"

# 用户动作：指定日期操作记录
curl "http://ha:8123/api/ha_data_store/query?type=user_actions_daily&date=2026-08-24&key=your_api_key"

# 用户动作：数据点按小时分布（指定实体）
curl "http://ha:8123/api/ha_data_store/query?type=user_actions_hour_dist&entity_id=light.living_room&key=your_api_key"

# 用户动作：实体当日最后一条记录
curl "http://ha:8123/api/ha_data_store/query?type=user_actions_entity_last_today&entity_id=light.living_room&key=your_api_key"

# 全屋用电/用时：指定年（可叠加 month/date 精确到月/日）
curl "http://ha:8123/api/ha_data_store/query?type=whole_house_usage&year=2026&month=2026-09&date=2026-09-07&key=your_api_key"
```

**`whole_house_usage`（全屋用电/用时）返回结构：**

- 三级：`total` → `rooms[]`（每个房间含 `devices[]`）→ 设备项；`year/month/date` 按最近一级精确匹配（`date > month > year`）
- 每级字段：`count`(开启次数) / `duration_hour`(小时,2位) / `energy_kwh`(kWh,4位) / `running_count`
- 顶层：`room_count`(房间数) + `room_names`(单纯房间名列表，如 `["客厅","餐厅",...]`)；`total.device_count`(设备总数)
- 每个房间：`device_count`(该房间设备数)
- 运行中设备（`on_time` 非空、`off_time` 空）纳入统计并带 `running` 标记：时长=当前时间−`on_time`；用电=有电表取 `now_kwh−on_power`，无电表但有固定功率按 `power_rating(W)/1000×时长` 折算
- 汇总传感器 `sensor.ha_data_store_all_room_usage` 直接输出 本年/本月/今日 三级（状态值=今日用电 kWh，每 1 分钟刷新）

**通讯数据查询（独立路径）：**

```
GET /api/ha_data_store/comm?type=records&date=2026-09-01&key=你的APIKey
```

`type` 可取 `records` / `dates` / `stats` / `crosstab` / `compare` / `contact` / `longest` /
`quality` / `meta` / `onthisday` / `ranking` / `trend` / `summary` / `parties` / `places` / `heatmap`；
参数与返回结构详见 [21. 通讯数据（采集 + 查询）](#21-通讯数据采集--查询)。

**个人账单接口（独立路径，不走 `/query`）：**

```
GET    /api/ha_data_store/bill?type=<bill_xxx>&...          42 类查询 / 分析
GET    /api/ha_data_store/bill/types                        可选值清单
GET    /api/ha_data_store/bill/notes?note_keyword=&limit=   备注候选清单
POST   /api/ha_data_store/bill/add                          提交单条
POST   /api/ha_data_store/bill/batch                        批量提交
POST   /api/ha_data_store/bill/update                       修改（含备注，id/ids 批量）
POST   /api/ha_data_store/bill/remark                       单独提交备注
POST|DELETE /api/ha_data_store/bill/delete?id=1,2,3         删除
```

公共过滤支持 `source`/`category`/`direction`/`pay_method`/`status`（逗号多值）、
`counterparty`（**逗号多值，每个各为一个条件**）/`names`、`account`、`bill_no`、
`keyword`、`date`/`month`/`year`/`start`/`end`、`month_day`/`day_of_month`/`month_of_year`、
`min_amount`/`max_amount`、`fields`（返回字段）；
参数与返回结构详见 [23. 个人账单（查询 / 分析 / 备注）](#23-个人账单查询--分析--备注)。

### 配置管理接口

```
GET  /api/ha_data_store/config         → 获取所有监控实体配置
POST /api/ha_data_store/config         → 新增/修改监控实体配置
```

**POST 请求体示例：**

```json
[
  {
    "entity_id": "switch.fan",
    "category": "device",
    "room": "客厅",
    "device_name": "风扇",
    "power_entity": "sensor.fan_power",
    "enabled": 1
  }
]
```

```
GET  /api/ha_data_store/routes         → 获取所有自定义路由
POST /api/ha_data_store/routes         → 新增/修改自定义路由
GET  /api/ha_data_store/attr_types     → 获取所有属性类型定义
GET  /api/ha_data_store/entity_state?entity_id=xxx → 获取实体状态+属性树
```

**打印机配置接口：**

```
GET    /api/ha_data_store/printer/configs                      → 配置列表
POST   /api/ha_data_store/printer/configs                      → 新增/修改配置
DELETE /api/ha_data_store/printer/configs?id=xxx               → 删除配置
POST   /api/ha_data_store/printer/configs/recollect?name=xxx   → 主动重采指定打印机
```

**打印机配置 POST 请求体示例：**

```json
{
  "name": "HP Printer",
  "stats_entity": "sensor.hp_printer_yong_liang_tong_ji",
  "detail_entity": "sensor.hp_printer_jin_ri_zuo_ye",
  "enabled": true
}
```

### 实体编组接口

基础路径：`/api/ha_data_store/entity_groups`

把一组实体当成一个设备控制。**建一个启用编组 = 生成一个对应域的实体**（域由 `kind` 决定，
映射与 ID 规则见 [24. 实体编组](#24-实体编组含前端调用说明)）。

**鉴权**

- **所有接口都必须带 `?key=<API Key>` 或 `Authorization: Bearer <API Key>`**（v6.6.6 起统一强制）；
  不再有「不带 key + 同源」的旁路。
- 写操作（POST / PUT / PATCH / DELETE）另需开启「数据库修改」开关。

**接口一览**

```
GET    /api/ha_data_store/entity_groups                     → 列表（参数见下）
GET    /api/ha_data_store/entity_groups/version             → 只取全局版本号（脏检查）
GET    /api/ha_data_store/entity_groups/{gid}               → 单个编组详情
POST   /api/ha_data_store/entity_groups                     → 新建（成功 201）
PUT    /api/ha_data_store/entity_groups/{gid}               → 全量更新（body 带新 id = 改名）
PATCH  /api/ha_data_store/entity_groups/{gid}               → 局部更新（不传 members 则成员不动）
DELETE /api/ha_data_store/entity_groups/{gid}               → 删除（成员级联）

GET    /api/ha_data_store/entity_groups/{gid}/members       → 成员列表（?entity= / ?domain=）
POST   /api/ha_data_store/entity_groups/{gid}/members       → 批量新增成员（幂等 upsert）
PUT    /api/ha_data_store/entity_groups/{gid}/members?entity=   → 整体替换单个成员
PATCH  /api/ha_data_store/entity_groups/{gid}/members?entity=   → 局部更新（extra 浅合并）
DELETE /api/ha_data_store/entity_groups/{gid}/members?entity=   → 移除单个成员
POST   /api/ha_data_store/entity_groups/{gid}/members/remove    → 批量移除 {"entities":[...]}
POST   /api/ha_data_store/entity_groups/{gid}/members/order     → 成员排序 {"order":[...]}

POST   /api/ha_data_store/entity_groups/batch               → 批量保存 / 整库导入
POST   /api/ha_data_store/entity_groups/order               → 编组排序
GET    /api/ha_data_store/entity_groups/by-entity/{eid}     → 反查实体属于哪些编组
GET    /api/ha_data_store/entity_groups/_diag               → 自检（逐个探测存储层方法）
```

**列表参数（GET `/entity_groups`）**

| 参数 | 说明 |
|---|---|
| `id` / `ids` | 逗号分隔的编组 id（如 `eg_a,eg_b`） |
| `kind` / `kinds` | 逗号分隔的类型（`lights,curtain`） |
| `entity` | 只看包含该成员的编组（`light.x`） |
| `q` / `keyword` | 按名称/id 模糊搜索 |
| `enabled` | `1`（默认，只返回启用）/ `0`（只返回停用）/ `all`（全部） |
| `include_members` | 默认 `1`；传 `0` 只取壳（更快） |
| `sort` | 排序方式，可选 `sort`（默认，按 sort 升序）/ `name`（按名称）/ `updated_at`（最近更新优先）；其它值按默认处理 |
| `limit` / `offset` | 分页；`limit` 不传则不限制 |

**编组对象结构**

```json
{
  "id": "eg_ke_ting",
  "name": "客厅灯",
  "kind": "lights",
  "icon": "mdi:lightbulb-group",
  "icon_on": null,
  "icon_off": null,
  "color_on": null,
  "color_off": null,
  "options": {},
  "actions": [],
  "default_on_action": null,
  "default_off_action": null,
  "sort": 10,
  "enabled": true,
  "rev": 1,
  "created_at": 1760800000000,
  "updated_at": 1760800500000,
  "members": [
    {
      "entity_id": "light.ke_ting_zhu_deng",
      "name": "主灯",
      "icon": null,
      "sort": 0,
      "extra": { "brightness_pct": 80 }
    }
  ]
}
```

> 返回里**没有 `entity_id` 字段**：编组实体的 id 按 `kind` 推导
> （`<域>.hds_eg_<id 去 eg_>`，`mixed` / `device` → `switch`）；也可直接读
> `sensor.ha_data_store_group_entities` 的 `groups[].entity_id`。

**新建**

```bash
curl -X POST "http://homeassistant:8123/api/ha_data_store/entity_groups?key=$KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "id": "eg_ke_ting",
    "name": "客厅灯",
    "kind": "lights",
    "enabled": true,
    "members": [
      { "entity_id": "light.ke_ting_zhu_deng", "name": "主灯" },
      { "entity_id": "light.ke_ting_deng_dai", "extra": { "brightness_pct": 80 } }
    ]
  }'
```

- `id` 可省略 → 后端自动生成 `eg_xxxxxxxx`（8 位随机）；自定义时**必须带 `eg_` 前缀**，
  格式 `eg_` + 2~32 位小写字母/数字/下划线且不能以 `_` 开头。
- 成功返回 **201**：`{"success": true, "group": {...}, "version": 13, "warnings": []}`；
  `warnings` 会提示「成员实体当前不存在」这类非致命问题。

**更新**

```bash
# 局部更新（只改名称，成员不动）
curl -X PATCH "http://homeassistant:8123/api/ha_data_store/entity_groups/eg_ke_ting?key=$KEY&rev=3" \
  -H "Content-Type: application/json" -d '{"name":"客厅主灯组","icon":"mdi:ceiling-light"}'

# 全量更新：members 会整组替换（顺序即 sort = index*10）
curl -X PUT "http://homeassistant:8123/api/ha_data_store/entity_groups/eg_ke_ting?key=$KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"客厅灯","kind":"lights","members":[{"entity_id":"light.a"},{"entity_id":"light.b"}]}'

# 改名（body 里带新 id）：旧实体删除，按新 id 重建
curl -X PUT "http://homeassistant:8123/api/ha_data_store/entity_groups/eg_ke_ting?key=$KEY" \
  -H "Content-Type: application/json" -d '{"id":"eg_ke_ting_deng"}'
```

- `rev` 做乐观锁：`?rev=`（或 body 里的 `rev`）与库里不一致 → **409 conflict**；
  不传则不校验。
- 改 `kind`（域变化）或改 `id` 都会**删旧实体、按新 id/域重建**。

**删除**

```bash
curl -X DELETE "http://homeassistant:8123/api/ha_data_store/entity_groups/eg_ke_ting?key=$KEY"
# → {"success": true, "removed_members": 3, "version": 14}
```

（成员行级联删除，被编组的设备本身不受影响。）

**成员接口**

```bash
# 列表（可按实体筛 / 按域筛）
curl "http://homeassistant:8123/api/ha_data_store/entity_groups/eg_ke_ting/members?key=$KEY&domain=light"

# 批量新增（幂等 upsert：已存在的按传入字段更新）
curl -X POST "http://homeassistant:8123/api/ha_data_store/entity_groups/eg_ke_ting/members?key=$KEY" \
  -H "Content-Type: application/json" \
  -d '[{"entity_id":"light.c"},{"entity_id":"light.d","name":"灯带"}]'
# → {"success": true, "added": ["light.c","light.d"], "updated": [], "skipped": [],
#    "members": [...], "version": 15}

# 单个成员局部更新（extra 浅合并）
curl -X PATCH ".../entity_groups/eg_ke_ting/members?entity=light.c&key=$KEY" \
  -H "Content-Type: application/json" -d '{"extra":{"brightness_pct":40}}'
# → {"success": true, "member": {...}, "version": 16}

# 移除单个 / 批量移除
curl -X DELETE ".../entity_groups/eg_ke_ting/members?entity=light.c&key=$KEY"
# → {"success": true, "removed": true, "member_count": 2, "version": 17}
curl -X POST ".../entity_groups/eg_ke_ting/members/remove?key=$KEY" \
  -H "Content-Type: application/json" -d '{"entities":["light.c","light.d"]}'
# → {"success": true, "removed": ["light.c","light.d"], "member_count": 0, "version": 18}

# 排序
curl -X POST ".../entity_groups/eg_ke_ting/members/order?key=$KEY" \
  -H "Content-Type: application/json" -d '{"order":["light.b","light.a"]}'
```

**成员 `extra` 可用键**（写进该成员的控制参数，优先级：设备当前值 < 编组 `options` < 成员 `extra`）

```text
brightness_pct, color_temp_kelvin, rgb_color, hs_color,
hvac_mode, temperature, fan_mode, fan_level,
position, volume_level
```

另外 `extra` 里可放 `on_service` / `on_data` / `off_service` / `off_data`
（形如 `"light.turn_on"`）**完全接管**该成员的内置开/关。

**批量保存 / 整库导入**

```bash
curl -X POST "http://homeassistant:8123/api/ha_data_store/entity_groups/batch?key=$KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "mode": "upsert",
    "groups": [ { "id": "eg_a", "name": "灯组", "kind": "lights", "members": [...] } ],
    "deleted": ["eg_old"]
  }'
```

- `mode: "upsert"`（默认）按 id 有则更新、无则新建；`mode: "replace"` 先清空整表再写入。
- 返回：`{"success": true, "groups": [...], "total": n, "version": v,
  "applied": {"created": 1, "updated": 0, "deleted": 1}, "warnings": []}`。

**排序 / 反查 / 版本**

```bash
# 编组排序（sort = index*10）
curl -X POST ".../entity_groups/order?key=$KEY" \
  -H "Content-Type: application/json" -d '{"order":["eg_a","eg_b"]}'

# 反查某实体属于哪些编组
curl ".../entity_groups/by-entity/light.ke_ting_zhu_deng?key=$KEY"
# → {"success": true, "groups": [{...}], "total": 1}

# 脏检查：只取版本号（几十字节）
curl ".../entity_groups/version?key=$KEY"
# → {"success": true, "version": 18, "count": 3, "updated_at": 1760800500000}
```

**返回与错误**

- 成功：`{"success": true, ...}`；列表额外带 `total`、`version`。
- 失败：`{"success": false, "error": "...", "detail": "..."}`

| error | HTTP | 场景 |
|---|---|---|
| `invalid_param` | 400 | JSON 不合法、kind 不在白名单、id/entity_id 格式错、`order`/`entities` 非数组 |
| `not_found` | 404 | 编组不存在；成员接口里 `member_not_found` |
| `conflict` | 409 | 新建时 id 已存在；改名目标 id 被占用；`rev` 不匹配 |
| `internal_error` | 500 | 未捕获异常，body 带 `operation` 与 `traceback`（最后几行，浏览器 Network 面板可直接看） |

**行为语义**

1. 任何写操作都会自动触发实体同步（重读快照 → 增量创建/删除编组实体），无需重启；
   若怀疑没生效：`GET .../entity_groups/_diag` 自检，或调服务
   `ha_data_store.sync_entity_groups`（日志会打印快照数/已建实体数/平台回调是否就绪）。
2. 编组实体域只由 `kind` 决定（`mixed` / `device` → `switch`），详见 24.1。
3. `enabled: false` 的编组保留配置但不投影实体。
4. 编组 id 与实体 object_id 是绑定关系：**只改 name/icon 不换 entity_id；改 id 或改 kind 会重建**。
5. 上限：单编组最多 **200** 个成员、**12** 个预设动作（单个动作最多 20 条行为），
   编组 `name` ≤ 50 字符；`id` 一旦被外部自动化引用，建议不要再改。

### 通知接口

独立路径（不走 `/query?type=`），鉴权与其它接口一致（URL 或 Header 带 `key`）。
字段、行为与排障见 [25. 通知中心](#25-通知中心ha-官方推送--历史)。

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/ha_data_store/notifications` | GET | 列表：`limit`（默认 20、最大 200）/ `offset` / `unread_only` / `category` / `level` / `since`（毫秒，含）/ `until`（毫秒，不含） |
| `/api/ha_data_store/notifications` | POST | 发送：body 为 `title` / `message` / `detail` / `targets` / `level` / `category` / `url`；`?dry=1` 只预览 |
| `/api/ha_data_store/notifications` | DELETE | 删除：`ids=1,2`，或 `mode=read` / `mode=all` |
| `/api/ha_data_store/notifications/{id}` | GET | 单条全文 |
| `/api/ha_data_store/notifications/{id}` | PUT | 已读状态：`{"read":true}` / `{"read":false}` |
| `/api/ha_data_store/notifications/{id}` | DELETE | 单条删除 |
| `/api/ha_data_store/notifications_mark` | POST | 批量已读：`{"ids":[...]}` / `{"all":true}`；`{"read":false}` 标未读 |
| `/api/ha_data_store/notification_targets` | GET | 可用收件人清单 `[{service, name}]` |
| `/api/ha_data_store/notification_asset` | GET | 附件代理：`path` 为 config 相对或绝对路径；越界/`.storage`/私钥/数据库一律 403 |

**错误码（body 的 `error` 字段）**

| error | 说明 |
|---|---|
| `no_target` | 未提供 `targets` |
| `invalid_target` | 目标不是 `notify.<service>` 形式（形如 `invalid_target:xxx`） |
| `empty_message` | `message` 为空 |
| `service_not_found` | 目标服务在 hass 里不存在（记在该目标的 `results` 上，不算整体失败） |

### 日积月累接口

独立路径（不走 `/query?type=`），鉴权与其它接口一致（URL 或 Header 带 `key`）。
口径与字段说明见 [26. 日积月累](#26-日积月累按实体采集每日开启关闭使用量)。

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/ha_data_store/daily_stats` | GET | 配置列表 + 今日摘要（每项含 `today{count,duration,usage,on,off}` / `sensor_entity_id` / `open`） |
| `/api/ha_data_store/daily_stats` | POST | 新建 / 修改配置（body：`stat_id` / `entity_id` / `name` / `icon` / `state_metric` / `usage_mode` / `usage_entity_id` / `usage_power_w` / `usage_unit` / `usage_scale` / `opt_monthlist` / `opt_yearlist` / `enabled`）；保存即建实体 |
| `/api/ha_data_store/daily_stats` | DELETE | 删除配置：`stat_id`；`keep_history=0` 一并删除历史会话 |
| `/api/ha_data_store/daily_stats/values` | GET | 日 / 月 / 年列表：`stat_id`、`group=day\|month\|year`、`days`（仅 day，0=全部） |
| `/api/ha_data_store/daily_stats/sessions` | GET | 会话明细：`stat_id`、`date`（优先）或 `start`/`end`、`limit`（默认 500） |
| `/api/ha_data_store/daily_stats/entities` | GET | 候选实体：`keyword` / `domain` / `limit`，返回 `{entity_id,name,domain,state,unit}` |
| `/api/ha_data_store/daily_stats/action` | POST | 维护动作：`{"action":"clear_history","stat_id":"..."}` / `{"action":"refresh","stat_id":"..."}` |

常见错误（body 的 `error` 字段）：`400` 参数非法（`usage_mode=entity` 缺读数实体、功率 ≤ 0、
`state_metric=usage` 但未配使用量、试图修改源实体、`stat_id` 非法）；`404` 配置不存在；`500` 内部错误。

### 文件接收接口

独立路径（不走 `/query?type=`），鉴权 = 开关 `switch.has_file_in_box`（默认关）+ API Key。
完整口径、示例与错误码见 [27. 文件接收](#27-文件接收上传接口)。

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/ha_data_store/file/upload` | POST | 上传。multipart 字段 `file`，或 raw `application/octet-stream`；参数 `source` / `dir` / `name` / `date_dir`；返回 `{id, name, size, mime, sha256, overwritten, dir, date_dir, path, url}` |
| `/api/ha_data_store/file/list` | GET | 列表。`date`（`20261130` 或 `2026-11-30`）/ `q` / `limit`；返回 `{files:[{id,name,size,mtime}], total, total_size, limit}` |
| `/api/ha_data_store/file/download` | GET | 下载。`id`、`inline=1`（内联）；`FileResponse` 支持 Range |
| `/api/ha_data_store/file/delete` | DELETE | 删除。`id`；realpath 必须落在收件根目录内 |

落盘：`config/storage/ha_data_store_in_file/<dir?>/<YYYYMMDD?>/<原始文件名>`（`dir` 与 `date_dir` 都可省略）；
磁盘文件名 = 上传时的原始文件名，**同名直接覆盖**（日志留痕），文件不进数据库。

### 一生足迹接口

独立路径（不走 `/query?type=`），鉴权 = API Key（受「API 访问」总开关控制）。
完整口径、实体与示例见 [28. 一生足迹](#28-一生足迹轨迹采集与统计)。

**写入**

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/ha_data_store/footprint/points` | POST | 提交点：单点对象或 `{"points":[…]}`（≤1000/次）；字段 `user` / `ts` / `lon` / `lat` / `alt` / `acc` / `speed` / `transport`；返回 `{inserted, duplicates, dates}`。**该 user 必须在配置里勾选「允许 POST」，否则 403** |
| `/api/ha_data_store/footprint/import` | POST | 立即扫描：`config_id`（留空=全部）；返回 `{files, imported, duplicates, skipped, errors}` |
| `/api/ha_data_store/footprint/recalc` | POST | 重算日汇总：`user` / `start` / `end` / `force=1`（覆盖非空值） |
| `/api/ha_data_store/footprint/transport` | POST | 按时间段标注交通工具：`user` / `date` / `start` / `end` / `transport`（空=清除） |

**查询**

| 接口 | 方法 | 说明 |
|------|------|------|
| `/footprint/periods` | GET | 有数据的年 / 年月（点数、里程） |
| `/footprint/month_days` | GET | 某月每天：点数 / 里程 / 首末时间 |
| `/footprint/day` | GET | 某天全部点（不抽稀）+ 日汇总；`format=geojson` 给地图直接用 |
| `/footprint/summary` | GET | 按 `scope=date\|month\|year` 合计点数/里程/活跃天数 |
| `/footprint/calendar` | GET | 日历日值（某年某月） |
| `/footprint/distance_by_day` | GET | 区间逐日里程（缺失补 0） |
| `/footprint/last` | GET | 最新一个点 |
| `/footprint/users` | GET | 用户清单 + 点数/天数/里程/关联配置 |
| `/footprint/files` | GET | 导入记录（最近 N 条） |

**分析**

| 接口 | 方法 | 说明 |
|------|------|------|
| `/footprint/routes` | GET | 常走线路（起点→终点 500 米网格聚类，`min_times` / `grid`） |
| `/footprint/stay_points` | GET | 常去地点（驻留 ≥`min_minutes`，`radius` / `limit`） |
| `/footprint/pattern` | GET | 出行规律（24 小时点数/移动分钟 + 星期里程/天数） |
| `/footprint/overview` | GET | 总览（总点数/天数/里程、时间范围、最长一天、最常出现的省） |
| `/footprint/region_stats` | GET | 行政区统计（`scope` + `date` / `month` / `year`） |

**管理**

| 接口 | 方法 | 说明 |
|------|------|------|
| `/footprint/configs` | GET / POST / DELETE | 配置列表 / 保存 / 删除（`keep_data=1` 保留已采数据） |
| `/footprint/regions/status` | GET | 行政区数据状态（文件、是否已加载、区县数、耗时） |
| `/footprint/regions/rebuild` | POST | 删缓存重建，并把「无归属」的点重置为待查 |

**地铁补全 / 实体数据源 / 坐标回填 / 联合查询**（见 28.11 ~ 28.14）

| 接口 | 方法 | 说明 |
|------|------|------|
| `/footprint/subway/candidates` | GET | 地铁断档候选（实时检测） |
| `/footprint/subway/fill` | POST | 按日期补全（写 `distance_subway_m`） |
| `/footprint/subway/filled` | GET | 已补全列表（撤销面板用） |
| `/footprint/subway/ignore` | POST / GET / DELETE | 忽略 / 忽略列表 / **撤销补全**（恢复中间点） |
| `/footprint/subway/stations` | GET | 站点列表（手动补全下拉） |
| `/footprint/subway/manual` | POST | 手动补全（起点站 / 终点站 / 时间段） |
| `/footprint/subway/check` | POST | 地铁数据文件有效性检查 |
| `/footprint/subway/import` | POST | Overpass 导出 → 标准格式 → 落盘 |
| `/footprint/entities` | GET | 可用定位实体列表（带经纬度的 tracker / person / sensor） |
| `/footprint/backfill_coords` | POST | 用足迹回填通讯 / 账单坐标（`target` / `mode` / `start` / `end`） |
| `/unified/day` | GET | **联合查询**：某天足迹 + 通讯 + 账单，字段可选（`with_region=1` 附省市县） |
| `/footprint/timeline` | GET | **当日事件流**：足迹 + 通讯 + 账单按时间排序（`with_region=1` 附省市县） |
| `/footprint/city_drilldown` | GET | **城市里程逐级下钻**：全部/年/月/日→下一层时间桶，每桶返回行政区（省市县可选）里程 |
| `/footprint/daily_regions` | GET | **每日里程与地点**：日期范围/全部，返回每日里程（footprint_daily）+ 行政区分摊（省市县可选） |
| `/heatmap` | GET | **地图热力图**：日期段 + 小时段 + 网格聚合，`{lng,lat,count}` |

### 个人健康接口

独立路径（不走 `/query?type=`），鉴权 = API Key（受「API 访问」总开关控制）。
完整字段、去重规则与示例见 [29. 个人健康](#29-个人健康多来源健康数据)。

**上报**

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/ha_data_store/ph/post/{token}` | POST | 上报样本/锻炼；**必须带 `?key=<全局 API Key>`**，token 只决定归属。body 支持单条对象、数组或 `{"source":"…","samples":[…],"workouts":[…]}`；返回 `received/inserted/updated/ignored/deduped/dates_recomputed`。`?defer_rollup=1` 跳过日汇总 |
| `/api/ha_data_store/ph/ingest/{token}` | POST | 同上（等价备用路径） |
| `/api/ha_data_store/ph/ping` | POST | 连通性自检（带 `?key=`） |

**查询**

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/ha_data_store/ph?type=ph_*` | GET / POST | 49 种查询，参数见 [29.7](#297-查询)；POST 可把参数放 JSON body |
| `/api/ha_data_store/ph/users` | GET / POST / DELETE | 用户列表（`with_token=1` 才返回 token）/ 新建或编辑 / 删除（`?person=`，样本保留） |
| `/api/ha_data_store/ph/users/token` | POST | 重置上报地址：`{"person":"pobaby"}`，旧地址立即失效 |
| `/api/ha_data_store/ph/metrics` | GET / POST | 指标字典：列表 / 更新（标题、单位、聚合、别名、排序、启用、卡片展示） |
| `/api/ha_data_store/ph/dedupe` | POST | 清理历史重复样本并重建日汇总：`{"person":"pobaby"}`（省略 = 全部用户；可带 `from`/`to` 限范围） |
| `/api/ha_data_store/ph/rebuild` | POST | 重建日汇总：`{"person":"pobaby","start":"2020-01-01","end":"2026-12-31","metric":"steps"}`（`start`/`end`/`metric` 均可省略 = 全量） |

### 管理接口（仅局域网）

以下接口仅允许局域网同网段访问，需要管理员密码登录。

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/ha_data_store/db_viewer` | GET | 管理页面 |
| `/api/ha_data_store/db_viewer/data?table=xxx` | GET | 表数据分页 |
| `/api/ha_data_store/db_viewer/update` | POST | 编辑单元格 |
| `/api/ha_data_store/db_viewer/update` | DELETE | 删除行 |
| `/api/ha_data_store/apikey` | GET | 列出所有 API Key |
| `/api/ha_data_store/apikey` | POST | 创建 API Key |
| `/api/ha_data_store/apikey` | DELETE | 删除 API Key |
| `/api/ha_data_store/apikey/settings` | POST | 修改管理员密码 |
| `/api/ha_data_store/stats` | GET | 数据统计（各行数+磁盘大小） |
| `/api/ha_data_store/logs` | GET | 本地日志文件列表 |
| `/api/ha_data_store/logs/content?date=YYYY-MM-DD` | GET | 查看日志内容 |
| `/api/ha_data_store/export` | GET/POST/DELETE | 导出配置管理 |
| `/api/ha_data_store/file_source` | GET/POST/DELETE | 文件源配置管理 |
| `/api/ha_data_store/api_source` | GET/POST/DELETE | API源配置管理（POST 带 `id` 为编辑） |
| `/api/ha_data_store/push_targets` | GET/POST/DELETE | 实体→网络 目标管理（读 + 控制配置） |
| `/api/ha_data_store/push_data/{push_token}` | GET | 外部读取实体数据（只读，token 即密钥） |
| `/api/ha_data_store/push_control/{control_token}` | POST | 外部控制实体（动作模式 / raw 模式） |
| `/api/ha_data_store/push_capabilities/{control_token}` | GET | 该控制 token 的可用动作与参数 schema |
| `/api/ha_data_store/push_entity_capabilities?entity_id=` | GET | 指定实体的可控能力（配置向导用） |
| `/api/ha_data_store/push_control_logs` | GET | 控制审计日志（limit/entity_id/success/clear） |
| `/api/ha_data_store/backup` | GET/POST/DELETE | 整库备份：状态与列表 / 立即备份·保存设置·排队恢复·取消·完整性检查·清理 / 删除 |
| `/api/ha_data_store/backup/download?name=` | GET | 下载指定备份文件 |
| `/api/ha_data_store/attr_config` | GET/POST | 属性类型配置管理 |
| `/api/ha_data_store/attr_manual_trigger` | POST | 手动触发属性采集 |
| `/api/ha_data_store/vacuum_type_defs` | GET/POST | 扫地机器人类型管理 |
| `/api/ha_data_store/vacuum_configs` | GET/POST/DELETE | 扫地机器人配置管理 |
| `/api/ha_data_store/bridge_connections` | GET/POST | 桥接连接配置管理 |
| `/api/ha_data_store/bridge_entities` | GET/POST/DELETE | 桥接实体配置管理 |
| `/api/ha_data_store/bridge_reload` | POST | 重新加载所有桥接连接 |
| `/api/ha_data_store/virtual_device` | GET/POST/DELETE | 虚拟设备管理 |
| `/api/ha_data_store/virtual_device/export` | GET | 导出全部虚拟设备（配置 + 当前状态，跨机迁移用） |
| `/api/ha_data_store/virtual_device/import` | POST | 导入虚拟设备并重建（body `{mode: skip\|overwrite, devices:[...]}`） |
| `/api/ha_data_store/helper` | GET/POST/PUT/DELETE | 辅助元素列表/新建/编辑/删除（网络实体列表字段请求头打码、附运行态状态） |
| `/api/ha_data_store/helper/scan` | GET | 扫描原生 HA helper（可 `?include_binary_sensor=1`）生成可导出 item |
| `/api/ha_data_store/helper/export` | GET | 导出已导入的辅助元素（配置 + 状态；网络请求头/Token 默认剔除，`?include_secrets=1` 才包含） |
| `/api/ha_data_store/helper/import` | POST | 导入辅助元素并转为本集成实体（body `{mode: skip\|overwrite, items:[...]}`；兼容旧版网络配置自动迁移） |
| `/api/ha_data_store/helper/test` | POST | 测试发送网络辅助元素指定请求体（`source_type/entity_id/network/action_key/action_value`；不写实体状态，返回 HTTP 与成功判定结果） |
| `/api/ha_data_store/power_energy` | GET | 用电量查询：`type=configs`（生效中）/ `type=archived`（回收站）/ `type=lookup&entity_id=`（单个含归档）/ `type=query&kind=daily\|monthly\|yearly\|range\|latest`（支持 entity_id/room/date/month/year/start/end 过滤） |
| `/api/ha_data_store/power_energy` | POST | 登记管理（body `{action: create\|delete\|restore\|restore_all\|purge\|purge_all\|backfill_deid, entity_id, ...}`；delete 为软删除归档，日表数据保留；`daily_entity_id` 不接受传入，由 `id_slug` 派生） |
| `/api/ha_data_store/query?type=power_energy_multi` | GET | **用电量多实体×多维度聚合**：`entities`（逗号分隔，空=全部）、`bucket=day\|month\|year`、`view=entity\|date`、`start/end/date/month/year`、`devices=0` 可省明细。`view=entity` → `entities[].series[]`；`view=date` → `dates[].devices[]`；均含 `totals.kwh`/`day_count` |
| `/api/ha_data_store/query?type=device_usage_multi` | GET | **设备用时/用电多实体×多维度聚合**（`device_history`）：参数同上。指标为 `count` 开启次数 / `duration_hour` 时长 / `energy_kwh` 用电量（无来源为 `null`）/ `running`。运行中记录按「当前时间 − on_time」计时。额外带 `room` |
| `/api/ha_data_store/query?type=device_usage_detail` | GET | **多实体明细（不聚合）**：`entities`、时间参数（`start`/`end` 时间段、`date` 指定日、`month` 指定月、`year` 指定年，优先级 start/end > date > month > year，全不传 = 全部）、`limit`/`offset`、`full=1`、`summary=0`。按 `on_time` 倒序，返回 `total`/`returned`/`records[]` 与 **`summary` 合计节点**（全局 `totals` + 每实体合计，含 `running_count`；**基于分页前全量记录计算，不受 `limit`/`offset` 影响**）。**API 工具中同样使用「时间模式」下拉**。**`full=1` 返回 `device_history` 全部字段**（`id`/`on_power`/`off_power`/`energy_consumed`/`duration`/`cross_day`/`state_attr`(JSON)/`now_kwh`/`on_user`/`off_user`/`on_snapshot`/`off_snapshot`/`power_entity`/`power_rating` 等）；不传 `full` 为精简字段 |
| `/api/ha_data_store/query?type=device_usage_total` | GET | **多实体合计（年/月/日/全部）**：`entities`、`scope=all\|year\|month\|date`（配 `year`/`month`/`date`，`month` 支持 `9`/`09`/`2026-09`）。返回每实体合计 + 全局 `totals` |
| `/api/ha_data_store/query?type=device_usage_history` | GET | **多实体历史同期**：`entities`、`scope=today`（历年同月同日）/ `scope=month`（历年同月），**排除今年**。返回 `history`（含 `by_year` 逐年）+ `current`（今年同期） |
| `/api/ha_data_store/query?type=device_usage_avg` | GET | **多实体平均指标**：`entities`、`start`/`end`/`date`/`month`/`year`（默认全部）。返回 `avg_daily_count` 平均每日次数 / `avg_daily_duration_hour` 平均每日时长 / `avg_per_count_hour` 平均每次时长（全局按加权计算） |
| `/api/ha_data_store/devices/cleanup` | GET/POST | 扫描空设备 / 清理空设备（POST body `{confirm:true}`） |
| `/api/ha_data_store/health_add` | POST | 添加健康记录（body 可选 `remark` 备注 / `description` 说明） |
| `/api/ha_data_store/health_types` | GET/POST/DELETE | 健康数据类型管理 |
| `/api/ha_data_store/batch_entity_state` | POST | 批量写入实体状态 |
| `/api/ha_data_store/db_maintain` | POST | 数据库维护（VACUUM/REINDEX） |
| `/api/ha_data_store/clear_table` | POST | 清空指定表并重置自增 ID（body `{table, admin_password, vacuum?}`，需管理员密码；核心表禁止） |
| `/api/ha_data_store/entity_monitor` | GET | 实体在线监控 |
| `/api/ha_data_store/automations` | GET/POST | 自动化配置列表/新增 |
| `/api/ha_data_store/automations/{id}` | PUT/DELETE | 修改/删除自动化（修改后自动重算下次运行时间） |
| `/api/ha_data_store/automations/{id}/run?force=1` | POST | 手动运行（force=1 跳过条件） |
| `/api/ha_data_store/automation_logs` | GET/DELETE | 执行记录分页查询 / 清理（?days=N 或 ?automation_id=） |
| `/api/ha_data_store/automation_lookup` | GET | 按名称查询自动化详细信息（?name= 精确 / &fuzzy=1 模糊，含配置+统计） |

### 高级接口

#### 万能动态路由

```
GET /api/ha_data_store/custom/{tail}
```

任何没有对应静态路由的路径会从 `custom_routes` 表中查找并执行 SQL。SQL 中的 `?param` 格式参数会自动从 URL 查询参数中提取。

**示例：**
- 定义路由路径：`my_custom`
- SQL 语句：`SELECT * FROM device_history WHERE entity_id = '?entity_id' AND date(on_time) = '?date'`
- 访问：`/api/ha_data_store/custom/my_custom?entity_id=switch.fan&date=2024-01-15`

**高级用法 — 无路由名时使用 `q` 参数：**

```
GET /api/ha_data_store/custom?q=SELECT...&key=xxx
```

直接传递 SQL 语句（安全沙箱限制写入操作）。

---

## 内置数据库浏览器

访问 `http://你的HA地址:8123/api/ha_data_store/db_viewer`

> 💡 **开发提示**：页面 HTML 带热重载——只修改 `db_viewer.html`（布局/CSS/JS）后**刷新浏览器页面即可生效，无需重启 HA**（建议 Ctrl+F5 强刷避开浏览器缓存）；修改任何 `.py` 文件仍需重启 HA。页面标题栏右侧会显示当前集成版本号。

**特性：**
- 表结构查看（列名、类型、约束）
- 数据分页浏览
- 在线编辑、删除行
- 按列排序
- 📥 导入数据（CSV / JSON，字段映射 + 固定值、追加 / Upsert、自动建表与补列、试运行）
- ⬇️ 导出CSV（当前表数据；另可下载目标表空模板）
- 🧹 清空表（删除全部数据并让自增 ID 从 1 重新开始，需管理员密码 + 二次确认）

**安全限制：** 默认仅限同网段访问，需要管理员密码登录（默认 `admin`）。

---

## 控制开关

集成会自动创建以下开关实体，用于控制 API 的安全访问：

| 实体 ID | 名称 | 说明 |
|---------|------|------|
| `switch.ha_data_store_api` | API 访问 | OFF 时所有 API 请求返回 403 |
| `switch.ha_data_store_db_browse` | 数据库浏览器 | OFF 时禁止查看数据内容 |
| `switch.ha_data_store_db_modify` | 数据库修改 | OFF 时禁止写入操作 |
| `switch.ha_data_store_remote_access` | 远程访问 | OFF 时仅允许同网段访问数据库浏览器；ON 时允许任意网段访问（默认关闭，重启后自动重置为关闭） |
| `switch.has_file_in_box` | 文件上传接口 | OFF 时 `/api/ha_data_store/file/*` 全部 403（**默认关闭**；用户操作后跨重启保留，RestoreEntity + `api_settings` 双层持久化） |
| `switch.has_footprint_auto_scan` | 一生足迹自动扫描 | **默认开启**：10 秒检测监控目录新文件 + 60 秒兜底扫描 + 启动扫一次；OFF 后只保留手动「立即扫描」按钮与 `/footprint/import` 接口（状态跨重启保留） |

---

## 安全架构

> 本节对应当前版本（v6.6.6+ 安全加固版）。所有 HTTP 入口统一由 `_BaseDBView` 包装鉴权，
> 权限策略集中在 `permissions.py`，验证码与登录安全集中在 `auth_code.py`。

### 1. 凭证与访问入口

| 凭证 | 用途 | 说明 |
|---|---|---|
| **API Key** | 所有 `/api/ha_data_store/*` 接口 | `?key=your_api_key` 或 `Authorization: Bearer your_api_key`；库内只存哈希 + 前 8 位前缀，可多枚、独立启用/禁用、独立受控开关、独立接口范围 |
| **管理会话 cookie** | `db_viewer` 管理页与 `auth_allow_admin` 接口 | 随机会话 ID + 服务端指纹 + 过期；改密/重置后全部撤销；仍受远程访问 CIDR 与熔断门禁约束 |
| **页面会话 Key（`__db_viewer__`）** | 管理页前端 fetch 自动附带 | 每次打开管理页现场生成一枚随机 Key（只存哈希，仅本次 HTML 注入），固定全量权限、不可在权限矩阵修改；旧 Key 在熔断/登出时删除 |
| **各自 token** | `push_data/{token}`、`push_control/{token}`、`ph/ingest/{token}`、`billhub/ingest/{token}`、`footprint/points/{token}`、`comm/ingest/{token}` | 仅用于归属/读写凭证分离，**仍必须同时携带全局 API Key**；控制类另有动作白名单、参数锁定、限流与审计日志 |

```
外部网络                                  HA 局域网 / 可信 CIDR
  │                                          │
  │  API Key + 接口级授权                     │  db_viewer（管理页登录）
  │  ✅ 数据查询/上报（api_enabled 开）        │  ⚠️ 同网段 + 管理密码
  │  ⚠️ 管理/配置类受「允许远程访问」+CIDR 约束 │     （allow_remote_access 打开后放行跨网段）
  │                                          │  密钥管理 / 权限矩阵 / 安全设置 → 管理密码 +（2FA 开时）验证码
```

### 2. 声明式资源组与启动自检

所有 `_BaseDBView` 子类（共 240 个具体 View）**必须显式声明 `perm_group`**，
`audit_perm_groups(strict=True)` 在集成启动时检查，缺声明会直接阻断加载，防止新接口静默落入最宽松组。

| `perm_group` | 默认绑定开关 | 覆盖范围 |
|---|---|---|
| `api_data` | `api_enabled` | 普通数据查询/上报、外部采集入口 |
| `bootstrap` | `db_viewer_enabled` | 管理页、bootstrap、monitor_bundle、静态资源 |
| `db_viewer` | `db_viewer_enabled` | 数据库浏览、统计、监控、日志读取、配置读取 |
| `db_edit` | `db_edit_enabled` | 建表/改表/删表/清空、数据导入、配置与凭据管理、备份 |
| `db_sql` | `db_sql_enabled` | 管理页直接执行任意 SQL（默认关闭） |
| `push_control` | `push_control_enabled` | `/push_control/*` 实体网络控制 |
| `file_upload` | `file_upload_enabled` | `/file/*` 文件接收 |
| `sensitive_config` | `db_viewer_enabled` | 安全设置、权限矩阵、API Key 管理、通知渠道、备份下载/恢复 |

鉴权求值规则：
- **API Key 分支**：同时求值视图自身 `perm_group` 与 `api_data`，再执行接口级授权 `is_api_allowed()` 与每枚 Key 的独立开关；
- **管理会话分支**：求值视图自身 `perm_group`（不叠加 `api_data` 的外部 Key 自建开关，避免管理员被锁死）；
- 带**无效 Key** 一律拒绝，仅熔断解锁所需的 `/admin/security` 与 `/db_viewer` 在有效管理会话下允许页面旧 Key 回退，并仍做同源校验与资源组求值；
- `REMOTE_GUARDED_GROUPS`（`auth_entry` / `bootstrap` / `sensitive_config`）对**所有凭证**执行「允许远程访问」开关 + 可信 CIDR 门禁。

### 3. 权限矩阵与接口级授权

管理页「🔑 密钥与授权（权限管理）」提供可视化权限矩阵，支持：

1. **内置开关矩阵**：为 8 个资源组配置默认处置（`error` 403 / `drop` 204 / `allow`）与自建开关绑定（`input_boolean.*` / `switch.*`，同组全部 on 才放行）；
2. **可信 CIDR**：仅认 `request.remote` 与规范化 CIDR，不信任 `X-Forwarded-For`；无法推断 HA 局域网时 fail-closed（默认拒绝）；
3. **API Key × 接口组**：`set_key_api_groups` / `set_key_api_items` / `set_key_apis` / `key_scopes`；受限 Key 的接口键**只由 `(method, path)` 反查目录**（`API_ROUTE_META` 23 条独立路径 + 动态目录项 `ext:<name>`、`custom/<route>`），未命中即拒绝（fail-closed）；`?type` 仅对 `/query`、`/attr_types`、`/ph` 三个参数化入口生效，method 不匹配不放行；
4. **只读判定**：按目录 `access` 与写接口清单识别写键，避免只读 Key 被授予写权限；
5. 熔断期：`LOCKDOWN_DROP_GROUPS` 以及 `api_data` 上的写/删方法一律 **204 静默丢弃**，不给未授权方反馈；熔断真相取持久化状态，不依赖可被改名的 HA 实体 ID。

### 4. 二次认证（2FA）与验证码

登录安全开关由「🛡️ 安全设置 → 登录二次认证」控制（需先配置至少一个通知渠道才能开启）：

| 场景 | 2FA 开启 | 2FA 关闭 |
|---|---|---|
| 新设备登录 `db_viewer` | 管理密码 + 6 位通知验证码（信任设备 30 天免验） | 仅需管理密码 |
| 进入「通知渠道 / 安全设置 / 通知参数 / 密钥与授权」验证身份 | 管理密码 + 6 位验证码 | **仅需管理密码（点「🔓 验证密码」）** |
| 「🔑 忘记密码」重置管理员密码 | **始终需要** 6 位通知验证码 | **始终需要** 6 位通知验证码 |
| 修改密码 / 创建 Key / 清表 / 删日志 / 备份设置与恢复 / 熔断强认证解锁 | 管理密码 + 6 位验证码 | 管理密码（部分操作另有旧密码/确认） |

**验证码机制（`auth_code.py`）：**
- `secrets.randbelow(1000000)` 生成 6 位数字，HMAC-SHA256 绑定 `secret|purpose|ip|pending_id|expires`，`hmac.compare_digest` 比对，原子消费、一次性、错 3 次作废；
- 用途隔离（`login_2fa` / `reset_password` / `sensitive_op`），绑定来源 IP 与会话，不信任 `X-Forwarded-For`；
- 「🔔 通知参数」页面在二次认证后可调整 6 个参数（保存后立即生效并清空内存限流窗口）：`CODE_TTL`（默认 300s）、`CODE_MAX_FAILS`（3）、`RATE_MIN_GAP`（60s）、`RATE_WINDOW`（600s）、`RATE_MAX`（3）、`NOTIFY_MIN_GAP`（30s）；
- 通知渠道支持 HA 通知服务、实体（`input_text.*` / `text.*`）与内置渠道；**把验证码写入实体是按设计支持的方式**，同一用途有最小通知间隔去重；
- 开启 2FA 时会作废旧解锁令牌，避免关闭期间签发的令牌在开启后绕过 2FA。

### 5. 登录安全与熔断

- 管理员密码错误按阶梯锁定并发送告警，达到阈值自动进入持久化熔断（`switch.hds_security_lockdown` 同步展示）；
- 熔断期间所有高危组与 `api_data` 写/删请求 204 静默丢弃；仅 `/admin/security` 的 `send_sensitive_code` 与 `unlock` 允许强认证（管理密码 + 2FA 码，不接受旧解锁令牌）解锁；也可通过 HA「设备与服务」关闭「登录安全熔断」开关恢复；
- 所有安全事件写入本地审计日志（`logs/YYYY-MM-DD.log`），可通过「📋 日志」查看；删除日志需管理密码 +（2FA 开时）验证码。

### 6. 边界防护与已知限制

- **HTTP 边界白名单**：只把显式字段传给业务函数，禁止透传整个 `request.query` / `request.json()`；内部 SQL 片段参数 `__extra_where` / `__extra_args` 在 HTTP 层剥离；
- **SQL / 路径 / 出站**：统一 `_safe_identifier()` + `_assert_user_table()`（内部表黑名单）、`_safe_config_path()`（路径边界，拒 `.storage`/`ssl`/`secrets.yaml`）、`_safe_outbound_url()`（仅 http(s)、禁内嵌凭据/环回/链路本地/元数据；桥接 `allow_lan=True` 仅放行 RFC1918/ULA 私网，禁重定向），Web API 与 `config_flow.py` 共用校验；
- **脱敏与前端**：bootstrap 的 token 脱敏、桥接 `access_token` 脱敏、日志/实体属性 URL 去查询串、异常统一 `_safe_error()`；前端 `innerHTML` 插值与内联 `onclick` 参数（含 HA 实体 state 与后端字段）统一经 `escHtml` / `escAttr` / `escJsAttr`，上报/复制地址一律用 `?key=<你的key>` 占位，不泄露当前页面 Key；
- **备份安全**：整库备份含 API Key 哈希、各上报 token 与 HMAC 密钥，请妥善保管；备份目录与目录选择器统一受 `ALLOWED_FS_ROOTS` 限制（内置 `addon_configs` / `addons` / `backup` / `config` / `media` / `share` 及其子目录固定不可删），可在「🛡️ 安全设置 → ④ 允许的文件根目录」额外添加自定义挂载根（最多 10 个，需管理密码 + 2FA 验证码，禁止 `/`、`/etc`、`/root` 等系统目录及 `www` / `.storage` / `ssl` / `secrets.yaml`）；另拒绝协议地址，修改备份设置与排队恢复均需管理密码 +（2FA 开时）验证码；
- **已知边界**：出站 URL 校验与 aiohttp 连接之间存在 DNS rebinding（TOCTOU）窗口；HMAC 密钥与验证码状态同库（库文件泄露时可离线枚举 6 位码）；行政区缓存使用本地固定路径的 `pickle.load`；CSV 全表导出与 raw 上传存在内存放大。生产环境建议配合网络出口策略与数据库文件权限保护。

---

## 数据库表结构

数据库文件位于 `{config_dir}/storage/ha_data_store.db`，使用 SQLite WAL 模式。

### 核心表

| 表名 | 说明 |
|------|------|
| `entity_configs` | 实体配置（联合主键 entity_id + attr_type） |
| `device_history` | 设备开关历史记录 |
| `custom_routes` | 自定义路由定义 |
| `api_keys` | API 密钥 |
| `api_settings` | API 设置（管理员密码等） |
| `personal_bills` | 个人账单明细（支付宝 / 微信账单，独立模块 `personal_bill.py`，见 [23. 个人账单](#23-个人账单查询--分析--备注)） |

### 传感器数据表

每种指标独立建表：

| 表名 | 指标 |
|------|------|
| `env_temperature` | 温度 |
| `env_humidity` | 湿度 |
| `env_pm25` | PM2.5 |
| `env_co2` | 二氧化碳 |
| `env_power` | 功率/电量 |
| `env_sensor` | 通用传感器（TEXT 类型） |

### 属性提取表

按类型动态创建：`attr_{type_name}`

通讯数据采集（`mode=comm`）使用 `attr_comm_records`，固定 16 列
（见 [21. 通讯数据（采集 + 查询）](#21-通讯数据采集--查询)），并为
`time`、`(party_number,time)`、`(party_name,time)`、`(location,time)` 建立索引。

### 个人健康表（`ph_*`）

见 [29. 个人健康](#29-个人健康多来源健康数据)。

| 表名 | 说明 |
|------|------|
| `ph_users` | 用户与上报 token（`person_key` / `name` / `gender` / `lifestage` / **`birth_date`** / `token` / `auto_geo` / `enabled` / `color` / `remark` / `last_post_at` / `last_post_ip`） |
| `ph_metrics` | 指标字典（单位 / 类别 / `agg` 聚合方式 / `agg_policy` 多源合并 / `day_rule` / `loc_rule` / 别名 / 卡片展示 / **`derived` / `derived_formula`**） |
| `ph_samples` | 原始样本（点与区间共用；唯一键 `person+metric+source+start_ts+end_ts`；含 `external_id`、`via_post`、**`age_months` / `ref_status` / `ref_ver` / `ref_checked_at`**、位置列 `lon/lat/province/city/district/loc_*` 与样本本体；`start_ts`/`end_ts` 为字面墙钟编码，**无 `tz_offset`**） |
| `ph_daily` | 日汇总（`v_sum` 策略值 / `v_sum_all` 全源相加 / `v_max_src` / `src_json` / `extra` / `covered_sec`，**`ref_status` / `ref_ver` / `ref_checked_at` 为按天判定指标的状态**），唯一键 `person+metric+date` |
| `ph_workouts` | 锻炼记录（类型 / 时长 / 能量 / 距离 / METs + 起终点两套省市区与坐标） |
| `ph_metric_refs` | 年龄段阈值矩阵（`gender` / `lifestage` / `age_min` / `age_max` / `ref_kind` / `ref_low` / `ref_high` / `warn_*` / `ref_scope` / `ref_note`） |
| `ph_sources` | 实体数据源（`entity_id` / `collect_mode` / `interval_sec` / `value_mode` / `last_*`） |

### 配置表

| 表名 | 说明 |
|------|------|
| `attr_type_defs` | 属性类型定义 |
| `export_configs` | 导出配置 |
| `file_source_configs` | 文件源配置（JSON→实体） |
| `api_source_configs` | API源配置（API→实体） |
| `push_targets` | 实体→网络 目标配置（读 token + 控制 token，同一实体可多套配置） |
| `control_logs` | 实体→网络 控制审计日志（保留 30 天） |

### 日积月累表

| 表名 | 说明 |
|------|------|
| `daily_stats_configs` | 统计配置（`stat_id` 唯一 / `entity_id` 源实体 / `state_metric` 状态指标 / `usage_mode`+`usage_entity_id`+`usage_power_w`+`usage_unit`+`usage_scale` / `opt_monthlist` / `opt_yearlist` / `enabled`），见 [26. 日积月累](#26-日积月累按实体采集每日开启关闭使用量) |
| `daily_stats_sessions` | 会话明细（**每次开关机一行**）：`stat_id` / `date` / `on_time` / `off_time`（空串 = 进行中）/ `duration`（秒）/ `usage` / `usage_known`（0 = 读数缺失，不参与求和）/ `on_reading` / `off_reading` / `restored`（1 = 跨日或重启补出来的段）；月/年不落表，读取时聚合 |

### 桥接表

| 表名 | 说明 |
|------|------|
| `bridge_connections` | 远程 HA 连接配置 |
| `bridge_entities` | 桥接实体列表 |

### 其他表

| 表名 | 说明 |
|------|------|
| `vacuum_type_defs` | 扫地机器人类型定义 |
| `vacuum_configs` | 扫地机器人配置 |
| `vacuum_history` | 扫地机器人轨迹 |
| `health_records` | 健康记录（血压/体温/体重等，含 `remark` 备注 / `description` 说明） |
| `virtual_devices` | 虚拟设备持久化 |
| `printer_configs` | 打印机配置（支持多台，name 唯一） |
| `printer_daily` | 打印机每日记录（汇总 + 墨量 + 当日明细 JSON） |
| `user_actions` | 用户操作记录（前端埋点上报，含 action_snapshot/state_log/ts_text/config_id/device_type 等；ts 采用实体状态时间，与 device_history 精确关联） |
| `automations` | 自动化配置（触发/条件/动作，30 秒调度执行） |
| `automation_logs` | 自动化执行记录（时间、条件明细、动作结果、耗时、状态，保留 30 天） |
| `helper_entities` | 辅助元素持久化（原生 helper 导入为本集成自管实体，含 source_type/source_entity_id/extra_config） |
| `power_meter_configs` | 功率→用电计量登记表（功率实体/设备名/房间/id_slug/日用电量实体/单位/启用；`enabled=0` 表示已取消登记并归档到回收站，行保留以便恢复与沿用） |
| `power_energy_daily` | 用电计量日表（每功率实体每天一条 kwh，月/年由日表实时聚合） |
| `notifications` | 通知中心（`ts` 毫秒时间戳 / `level` / `category` / `title` / `message` 推送正文 / `detail` 卡片详情 / `targets` JSON / `status` / `results` JSON / `url` / `payload` 原始入参 / `attachments` 附件 JSON（最多 5 个，只给前端渲染） / `from_config_id` 关联配置 / `user_ids` 涉及的用户 ID（供「只看我的」过滤） / `source_*` 来源 / `read` / `read_at`）；默认按时间保留 90 天（可配置 1~36500 天或 0=永久保存），无总条数上限 |

---

## 日志系统

集成内置每日滚动的本地日志系统，日志文件保存在集成目录的 `logs/` 文件夹下：

```
{ha_data_store目录}/logs/2024-01-15.log
{ha_data_store目录}/logs/2024-01-16.log
```

**特性：**
- 每个自然日一个文件，格式 `YYYY-MM-DD.log`
- 自动保留最近 N 天（默认 7 天），过期自动清理
- 线程安全，可在线程池中写入
- 日志格式：`[时间] [级别] 消息`

**查看日志：**
- 通过 API：`GET /api/ha_data_store/logs`（列表）和 `GET /api/ha_data_store/logs/content?date=YYYY-MM-DD`
- 通过管理界面：在日志保留设置中可调整保留天数

---

## 常见问题

### Q: 如何添加多个实体？

在管理界面的"添加设备类实体"或"添加传感器类实体"中，使用 JSON 格式支持一次添加多个：

```json
[
  {"entity_id": "switch.device1", "room": "客厅"},
  {"entity_id": "switch.device2", "room": "卧室"}
]
```

### Q: 外网如何访问？

推荐使用 Cloudflare Tunnel（Cloudflared Add-on）进行零配置穿透：

```
https://ha.你的域名.com/api/ha_data_store/query?type=xxx&key=你的Key
```

### Q: 如何重置管理员密码？

- **记得旧密码**：管理页 `🔐 账户与安全 → 🔐 修改密码`，输入旧密码与新密码（开启二次认证时还需验证码）。
- **忘记旧密码**：管理页 `🔐 账户与安全 → 🔑 忘记密码`，先点「📱 发送验证码」，凭已配置通知渠道收到的 6 位验证码重设密码（**无论是否开启二次认证，此流程都需要验证码**）。
- `api_settings` 是内部表，密码以哈希存储，请勿在数据库浏览器中直接编辑；先导出了整库备份时，也可通过「💾 数据备份」排队恢复并重启 HA。

### Q: 数据量大会不会影响 HA 性能？

- 所有数据库写操作在 HA 线程池（executor）中执行，不阻塞事件循环
- SQLite 使用 WAL 模式，读写不互斥
- 传感器轮询在整秒边界对齐，避免高频写入

### Q: 设备桥接支持哪些认证方式？

使用远程 HA 的**长期访问令牌**（Long-Lived Access Token）。在远程 HA 的"用户资料"→"安全"→"长期访问令牌"中生成。

### Q: 数据库文件位置？

```
{HA配置目录}/storage/ha_data_store.db
```

### Q: 如何清空数据？

1. 在 HA 中删除集成
2. 删除 `{HA配置目录}/storage/ha_data_store.db` 文件
3. 重新添加集成

---

## 技术栈

- **运行环境**: Home Assistant (Python)
- **数据库**: SQLite (WAL 模式)
- **API 框架**: Home Assistant HTTP View (aiohttp)
- **桥接协议**: WebSocket (aiohttp) + REST API
- **配置方式**: Config Flow / Options Flow / REST API

---

> **注意**：本集成是一个综合性数据平台，功能丰富但配置复杂度较高。建议先配置设备类和传感器类采集核心数据，再逐步探索属性提取、桥接等高级功能。

