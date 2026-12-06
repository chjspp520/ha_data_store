# 「一生足迹」模块 计划书（v0.2 讨论稿）

> 状态：**仅设计，未写实现**
> 目标版本：6.5.0（新模块，可调）
> 关联：`file_inbox.py`（文件来源的上游）、`daily_stats.py`（配置型模块 + 投影实体的模板）

---

## 0. 一句话

把「人 + 时间 + 坐标」的点数据收进本集成：支持**文件目录自动导入**与**HTTP POST 直传**两条入口，
按天汇总里程/点数/首尾点，投影成设备「一生足迹」下的 **1 个日期实体 + 每人 1 个数据传感器**，
并对外提供「哪些年月有数据 / 某月哪些日 / 某日轨迹 / 年·月·日合计」等查询接口。

---

## 1. 已定决策（来自讨论）

| # | 决策 | 备注 |
|---|---|---|
| 1 | `user`：配置里填默认值，POST 带 `user` 则覆盖 | 文件导入一律用配置的 `user` |
| 2 | 监控目录：**只允许 config 目录内** | 绝对路径直接拒绝（400） |
| 3 | 异常点：**先不过滤** | 隧道/无信号导致的稀疏点也参与里程，数字可能偏低/偏高，接受 |
| 4 | 日汇总的起始/终止坐标：**原始首尾点** | 按 `ts` 排序的第一条/最后一条，不做有效点判断 |
| 4b | 日「里程」= **起点→终点直线距离**（只算一次） | 不是相邻点逐段累加；来回/绕圈不重复计入（v0.3 修正） |
| 5 | 文件列：取前 5 列 | `时间戳, 经度, 纬度, 海拔, 精度(米)`；第 6 列起丢弃 |
| 6 | 实体：设备「一生足迹」+ 1 个日期实体 + 每人 1 个 `sensor.hds_<id>` | 日期实体变化 → 所有数据实体立即刷新；默认今日 |

### 1.1 已确认（v0.2 更新）

| # | 结论 |
|---|---|
| A | **文件处理完直接删除**（配置项保留 `file_mode` 三选一，默认 `delete`；`keep`/`move` 留给调试） |
| B | **只取前 5 列**：`时间戳, 经度, 纬度, 海拔, 精度(米)`；`datetime`/`date` 全部由时间戳换算（不读文件里的时间列） |
| C | 日期实体**每天 00:00:00 无条件重置为今天**（不看用户是否手动选过历史日期） |
| D | 日期实体 `date.hds_footprint_date` |
| E | 传感器 state = 当日里程 **km，1 位小数**；点数/首尾坐标/时间进属性 |
| F | 配置 `id` 仅小写字母/数字/下划线；中文只放 `name` |
| G | **轨迹不抽稀**（上传的数据本身已抽稀过）：`/footprint/day` 返回全部点 |

### 1.2 待确认（v0.2 新增，影响实现细节）

| # | 问题 | 建议 |
|---|---|---|
| H | 足迹扫描目录是否允许 **1 层子目录** | 建议允许（`watch_dir/*.csv` + `watch_dir/*/*.csv`）。原因：`file_inbox` 默认按日期分子目录（`足迹/20261130/a.csv`），只扫一层会漏；删除后顺手清理空目录 |
| I | 点唯一键用 `(user, ts)` 还是 `(user, ts, lon, lat)` | 建议 `(user, ts, lon, lat)`：同一秒不同坐标的真实点不丢；重复导入同一文件时坐标逐字节相同，仍能去重 |
| J | 是否要一个「全部用户合计」传感器 | 建议不要（多人里程相加意义有限），需要时用 `/summary?user=all` |
| K | 写入接口是否要独立开关 | 建议不要：仅受「API 访问」总开关 + Key 控制（数据伪造风险低于设备控制） |
| L | 删除文件的失败保护 | 建议：先改名为 `*.processing` → 解析 → 成功后删除；解析抛异常则改回原名并写 `last_error`，下次重试（避免读到半个文件或误删） |

---

## 2. 数据模型（4 张表）

> 为什么不是 2 张：配置要支持多个（1 张）、点（1 张）、日汇总（1 张）、
> **防重复导入必须落库**（1 张，否则重启后重复解析 / 永远漏掉追加内容）。

### 2.1 `footprint_configs` — 配置

```sql
CREATE TABLE IF NOT EXISTS footprint_configs (
    id            TEXT PRIMARY KEY,            -- 配置标识，同时是 sensor.hds_<id> 的后缀
    name          TEXT NOT NULL DEFAULT '',    -- 显示名（中文）
    user          TEXT NOT NULL DEFAULT '',    -- 点归属人（POST 可覆盖）
    enabled       INTEGER NOT NULL DEFAULT 1,
    watch_dir     TEXT NOT NULL DEFAULT '',    -- config 相对路径；空=不监控
    watch_exts    TEXT NOT NULL DEFAULT '.csv,.txt,.log,.dat',
    file_mode     TEXT NOT NULL DEFAULT 'delete', -- delete（默认）/ keep / move
    done_subdir   TEXT NOT NULL DEFAULT 'done',   -- 仅 file_mode=move 时使用
    last_scan_at  TEXT NOT NULL DEFAULT '',
    last_error    TEXT NOT NULL DEFAULT '',    -- 最近一次扫描/解析错误（页面显示）
    created_at    TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL DEFAULT ''
);
```

- `watch_dir` 解析：`realpath(config_dir/<watch_dir>)` 必须仍在 `config_dir` 内，且不以 `.storage` / `.cloud` / `ssl` 开头；否则该配置标记 `last_error` 并跳过（不影响其他配置）。
- 允许直接指向 `storage/ha_data_store_in_file/足迹`（配合文件接收接口 `?dir=足迹&date_dir=0`）。

### 2.2 `footprint_points` — 原始点（只存前 5 列 + user/time）

```sql
CREATE TABLE IF NOT EXISTS footprint_points (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user       TEXT    NOT NULL,
    config_id  TEXT    NOT NULL DEFAULT '',    -- 哪条配置导入（POST 为空）
    ts         INTEGER NOT NULL,               -- Unix 秒（13 位毫秒自动折算）
    datetime   TEXT    NOT NULL,               -- 本地时间 'YYYY-MM-DD HH:MM:SS'
    date       TEXT    NOT NULL,               -- 本地日期 'YYYY-MM-DD'（按 HA 时区）
    lon        REAL    NOT NULL,
    lat        REAL    NOT NULL,
    alt        REAL,
    acc        REAL,                           -- 精度（米）
    source     TEXT    NOT NULL DEFAULT '',    -- 'file:<文件名>' / 'post' / 'api'
    created_at TEXT    NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_fp_points_key ON footprint_points(user, ts, lon, lat);
CREATE INDEX IF NOT EXISTS ix_fp_points_user_date   ON footprint_points(user, date, ts);
```

- 去重：`INSERT OR IGNORE` + `UNIQUE(user, ts, lon, lat)` ——
  同一秒不同坐标的真实点不丢；重复导入同一文件时坐标逐字节相同，仍被挡掉（计入 `duplicates`）。
- 不存原始行、不存后 8 列（用户明确不要）。
- 数据量：10 秒/点 ≈ 8640 点/天/人 ≈ 315 万/年/人；查询**只走日期索引**，年/月统计一律读日汇总表。

### 2.3 `footprint_daily` — 日汇总

```sql
CREATE TABLE IF NOT EXISTS footprint_daily (
    user         TEXT    NOT NULL,
    date         TEXT    NOT NULL,
    start_ts     INTEGER NOT NULL DEFAULT 0,
    end_ts       INTEGER NOT NULL DEFAULT 0,
    start_time   TEXT    NOT NULL DEFAULT '',
    end_time     TEXT    NOT NULL DEFAULT '',
    start_lon    REAL, start_lat REAL,        -- ts 最小的原始点
    end_lon      REAL, end_lat REAL,          -- ts 最大的原始点
    point_count  INTEGER NOT NULL DEFAULT 0,
    distance_m   REAL    NOT NULL DEFAULT 0,  -- Haversine 逐段累加（不过滤）
    updated_at   TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (user, date)
);
CREATE INDEX IF NOT EXISTS ix_fp_daily_date ON footprint_daily(date);
```

### 2.4 `footprint_files` — 导入记录 / 防重复

```sql
CREATE TABLE IF NOT EXISTS footprint_files (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    config_id    TEXT    NOT NULL,
    rel_path     TEXT    NOT NULL,            -- config 相对路径
    size         INTEGER NOT NULL DEFAULT 0,
    mtime        REAL    NOT NULL DEFAULT 0,
    imported     INTEGER NOT NULL DEFAULT 0,  -- 本次新增点数
    duplicates   INTEGER NOT NULL DEFAULT 0,  -- 被唯一索引挡掉的点数
    skipped      INTEGER NOT NULL DEFAULT 0,  -- 坏行/列不足
    error        TEXT    NOT NULL DEFAULT '',
    processed_at TEXT    NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_fp_files_key ON footprint_files(config_id, rel_path);
```

- UPSERT：同一文件 `mtime/size` 变化 → 重新解析（追加写场景），点层去重兜底；`error` 非空也记录，便于页面排障。
- 判重键：`(config_id, rel_path, size, mtime)` 完全一致 → 跳过不解析。

---

## 3. 文件解析规则

| 项 | 规则 |
|---|---|
| 目录扫描 | `watch_dir` 下的文件 + **一层子目录**里的文件（`watch_dir/*` + `watch_dir/*/*`）；跳过隐藏文件与更深层目录。理由：`file_inbox` 默认按日期分子目录（`足迹/20261130/a.csv`） |
| 扩展名 | `watch_exts` 白名单，默认 `.csv,.txt,.log,.dat` |
| 编码 | UTF-8（含 BOM）优先，失败退 GBK；逐行 `line.decode` 兜底 |
| 行解析 | `line.split(',')`，`len < 5` 记 `skipped`；`#` 开头与空行跳过 |
| 字段 | `[0] ts`、`[1] lon`、`[2] lat`、`[3] alt`、`[4] acc`；非数字行跳过 |
| 时间戳 | 10 位 = 秒；≥ 13 位 = 毫秒（`/1000`）；`< 2000-01-01` 或 `> 现在+1天` 视为异常行跳过 |
| 坐标 | 经度 [-180,180]、纬度 [-90,90] 之外跳过（防脏数据把里程算炸） |
| 写入 | 每 500 行一个事务 `executemany(INSERT OR IGNORE)`，流式读不整文件进内存 |
| 计数 | 返回 `imported / duplicates / skipped / error`，写 `footprint_files` |
| 收尾 | `file_mode`（默认 `delete`）：keep 不动 / move 移到 `watch_dir/done/` / **delete 删除**。删除前先改名 `*.processing`，解析成功才删；解析抛异常则改回原名、写 `last_error`、下次重试（防读到半个文件 + 防误删） |

> 说明：同一天可能有多个文件（GPSLogger 按小时切），`UNIQUE(user, ts, lon, lat)` 保证跨文件也不重复。
> 目录被清空后顺手删除空子目录（`file_inbox` 的日期目录）。

---

## 4. 里程与日汇总

### 4.1 里程（v0.3 修正）

- **口径：当日「里程」= 起点 → 终点的球面直线距离，只算一次**；
  **不是**相邻点逐段累加 —— 来回/绕圈会把路径长度重复计入，得到的是"环长"（实测 92 点会算成 40 km，实际首尾只有 14.9 km）；
- 起点 / 终点 = 当日 `ts` 最小 / 最大的原始点（不做有效性过滤）；
- 只有一个点 → 0；出去又回到原地（首尾相同）→ 0；
- 不做异常点过滤（已定）；`recalc` 可随时重算（改口径后历史数据需要重算一次）；
- 输出米（`distance_m`），API 同时给 `distance_km`（3 位小数）。

### 4.2 重算策略

| 场景 | 行为 |
|---|---|
| 文件导入 | 解析任务内**按天分组同步重算**（补历史时可能横跨上百天，数据已在游标里，成本最低）；算不完/异常残留才进脏日集合 |
| POST 单点 | 只入脏日集合，不即时重算整天 |
| 定时 | 每 30 秒 tick 处理脏日集合（`INSERT OR REPLACE`），单次最多 60 天，并广播刷新 |
| 手动 | `POST /footprint/recalc`（可指定 user / 日期范围）；db_viewer 有「🔁 重算」按钮 |
| 启动 | 补一次全量脏日（可选：只重算最近 7 天，避免大库启动慢） |

### 4.3 传感器刷新联动

- 日期实体 `async_set_value` → `async_dispatcher_send(SIGNAL_FP_DATE_CHANGED, new_date)` → 所有数据实体刷新；
- 脏日重算完成 → `async_dispatcher_send(SIGNAL_FP_DATA_CHANGED, {user: [dates]})` → 若包含当前查看日期则刷新对应实体；
- 每天 00:00:00 tick → 按 1.1-C 规则更新日期实体 → 广播。

---

## 5. 实体设计

### 5.1 设备

```python
DeviceInfo(identifiers={(DOMAIN, "footprint")},
           name="一生足迹", manufacturer="HA数据存储 — 一生足迹")
```

### 5.2 日期实体（全局一个）

| 项 | 值 |
|---|---|
| entity_id | `date.hds_footprint_date`（`_attr_suggested_object_id` + registry 旧 id 迁移） |
| name | 查询日期 |
| 值 | `datetime.date`，默认今日 |
| 可写 | `async_set_value(date)` → 持久化（`RestoreEntity`）→ 广播 |
| 跨日 | **每天 00:00:00 无条件重置为今天**（用户手动选的历史日期也会被重置，已确认） |

### 5.3 数据实体（每个配置一个）

| 项 | 值 |
|---|---|
| entity_id | `sensor.hds_<config.id>`（`_attr_suggested_object_id = f"hds_{id}"`） |
| name | 配置 `name` |
| state | 当日里程 **km，1 位小数**（`round(distance_m/1000, 1)`）；无数据 = `0.0` |
| 单位 | `km`，`state_class=measurement`，`icon=mdi:map-marker-path` |
| 属性 | `date`、`distance_m`、`point_count`、`start_time`、`end_time`、`start_lon/start_lat`、`end_lon/end_lat`、`has_data`、`updated_at` |
| 刷新 | 日期实体变化 / 当前日期数据重算 / 跨日 / 启动恢复 |
| 停用配置 | 移除实体（数据保留），同「日积月累」 |

> 两个配置同一 `user` 时会出现两个读数相同的传感器（各自配置名）；这是预期行为，UI 上提示即可。

---

## 6. 文件监控

- `async_track_time_interval(60s)` + 启动即扫一次；`asyncio.Lock` 防重入；
- 每次：读启用且 `watch_dir` 非空的配置 → `os.scandir`（executor）→ 逐个比对 `footprint_files` → 需要解析的交给 executor；
- 单文件解析失败只写 `error`，不中断其他文件；
- 目录不存在/越界/无权限 → `last_error`，页面黄字显示，日志只记一次（避免刷屏）；
- 大量文件首次接入：单次最多处理 N 个文件（默认 20），剩下的下一次 tick 继续（防一次卡死）。

---

## 7. API 清单

统一前缀 `/api/ha_data_store/footprint`。
**写入/查询**：`api_enabled` + API Key（同现有外部接口）。
**配置管理**：`db_viewer` 会话 + `db_edit_enabled`（同日积月累）。

### 7.1 写入

| 方法 | 路径 | 参数 / body | 返回 |
|---|---|---|---|
| POST | `/footprint/points` | `{user, ts?, lon, lat, alt?, acc?}` 或 `{points:[...]}`（≤1000 点） | `{success, inserted, duplicates, affected_dates}` |
| POST | `/footprint/import` | `config_id?`（缺省=全部启用配置）、`path?`（单文件试导） | `{success, files, imported, duplicates, skipped, errors}` |
| POST | `/footprint/recalc` | `user?`、`start?`/`end?`（缺省=全部脏日） | `{success, dates, elapsed_ms}` |
| GET | `/footprint/configs` | — | 配置列表（含最近扫描状态/点数） |
| POST | `/footprint/configs` | 配置字段 | 保存（新建/修改） |
| DELETE | `/footprint/configs` | `id`、`keep_data=1` | 删除配置 |
| GET | `/footprint/files` | `config_id?`、`limit=100` | 导入记录分页 |
| DELETE | `/footprint/points` | `user`、`date` 或 `start,end` | 删除数据（需 `confirm=1`） |

### 7.2 查询（用户指定 + 补充）

| 方法 | 路径 | 参数 | 返回要点 |
|---|---|---|---|
| GET | `/footprint/periods` | `user?` | `years:[{year, point_count, distance_m, days}]`、`months:[{year, month, ...}]` |
| GET | `/footprint/month_days` | `user?`、`month=2026-11` | `days:[{date, point_count, distance_m, start_time, end_time}]` |
| GET | `/footprint/day` | `user?`、`date`、`format=json\|geojson`、`limit=0`（0=全量） | `summary{...}` + `points:[{ts,time,lon,lat,alt,acc}]`；**不抽稀** |
| GET | `/footprint/summary` | `user?`、`scope=date\|month\|year` + `date`/`month`/`year`、`user=all` | `{point_count, distance_m, active_days, first_time, last_time}` |
| GET | `/footprint/calendar` | `user?`、`year`（或 `month`） | 日历格子 `{date, distance_m, point_count}` |
| GET | `/footprint/distance_by_day` | `user?`、`start`、`end` | `series:[{date, distance_m, point_count}]`（补零） |
| GET | `/footprint/last` | `user?` | 最新一个点（实时位置） |
| GET | `/footprint/users` | — | 有数据的 user 清单（含配置里的 user） |

**不抽稀**：上传的数据本身已经抽稀过，`/day` 默认返回全部点（`limit=0`）。
体积参考：8000 点 JSON ≈ 0.6 MB、GeoJSON ≈ 0.7 MB；前端只在"看某天"时拉取，不要一次拉整月。
`format=geojson` 返回 `FeatureCollection`（一条 `LineString` + 首尾 `Point`），可直接喂 Leaflet / 高德。

---

## 8. db_viewer 前端

### 8.1 系统配置 → 👣 一生足迹（新子选项卡）

- `switchSubTab('footprint')` + `#sub-footprint` + `loadFootprintConfigs()`；
- 配置列表：`名称 / user / 目录 / 启用 / 点数 / 最近扫描 / 错误 / 操作`；
- 新建·编辑表单：`id`（小写字母数字下划线）、`name`、`user`、`enabled`、`watch_dir`（提示只接受 config 相对路径，可填 `storage/ha_data_store_in_file/足迹`）、`watch_exts`、`file_mode`、`done_subdir`；
- 操作按钮：**📥 立即扫描**、**📜 导入记录**、**🔁 重算日汇总**、🗑 删除（可选保留数据）；
- POST 示例块（可直接复制的 curl，含日期实体说明）。

### 8.2 API 工具 → 新分组「👣 一生足迹」

`periods / month_days / day / summary / calendar / last / distance_by_day`，
参数块 + 地址生成 + 说明区（复用 `renderFileApiHint` 那套：参数表 / curl / 返回体 / 错误码）。

### 8.3 系统监控（可选）

汇总卡片「👣 一生足迹」：配置条数 + 今日总点数 / 今日总里程 / 最近导入时间。

---

## 9. 代码落点与改动清单

| 文件 | 改动 |
|---|---|
| `footprint.py`（新） | 建表 / 解析 / Haversine / 日汇总 / `FootprintManager`（scan tick + 脏日 tick + 广播）/ 全部 View / `register_api_views` |
| `footprint_entities.py`（新）或并入上文件 | `FootprintDateEntity`、`FootprintDaySensor`、设备常量 |
| `date.py`（新平台入口） | HA 要求平台入口在集成根目录：`from .footprint_entities import async_setup_entry as async_setup_footprint_date`（参考 `sensor.py` 的写法） |
| `sensor.py` | 增加数据传感器（或用独立 `sensor` 平台内注册，避免与其他传感器冲突） |
| `const.py` | 4 个表名 + 设备/实体常量 + 默认扩展名/上限；VERSION → 6.5.0 |
| `__init__.py` | PLATFORMS 增加 `date`、建表、启动 `FootprintManager`、注册 API（3 行接入） |
| `manifest.json` | 6.5.0 |
| `db_viewer.html` | 子选项卡 + 配置页 JS + API 工具分组 +（可选）监控卡片 |
| `README.md` | 功能总览 + 新章节（28）+ API 文档 + 控制开关（如需）+ 更新日志 |
| `docs/footprint-plan.md` | 本文件 |

> 平台入口注意：项目里 `date.py` 目前不存在；HA 的平台加载要求 `custom_components/ha_data_store/date.py` 存在（与 `sensor.py` 同级），内部再 import `footprint_entities`。

---

## 10. 性能与容量

| 项 | 估算 |
|---|---|
| 点/天/人 | 8640（10 秒间隔）；示例数据 10~30 秒间隔 → 3000~8000 |
| 年增量 | ≈ 315 万点 / 人 · 约 250~350 MB（含 3 个索引） |
| 10 年 | ≈ 3000 万点 · 2~3 GB —— 与现有库共存需留意磁盘 |
| 查询 | 日查询走 `(user,date)` 索引；月/年统计只读 `footprint_daily`（O(天数)） |
| 写入 | 批量事务 500 行/次；`INSERT OR IGNORE` 依赖唯一索引 |
| 风险 | 点表是全库最大表；后续可加"超过 N 年按 1 分钟抽稀"的归档任务（P4，未纳入） |

---

## 11. 实施顺序与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| P0 | 建表 + 解析器 + Haversine + 日汇总 + `/points` `/import` `/recalc` | 用示例 9 行造 CSV（先设 `file_mode=keep` 做重复导入测试）：点数=9、里程与手工 Haversine 一致（±0.5 m）；再次扫描 → `duplicates=9`；追加 2 行 → `inserted=2`；切回 `delete` 后文件被删、点仍在 |
| P1 | 查询接口 8 个 + GeoJSON | `periods`/`month_days`/`day`/`summary` 与点表逐日累加一致；`/day` 点数与点表完全一致（不抽稀）；首尾点与日汇总一致 |
| P2 | 实体：设备 + 日期实体 + 每人传感器 + 跨日/联动 | 改日期实体 → 所有传感器立即变；00:00:00 后默认跟随当天；重启后日期与传感器恢复 |
| P3 | 文件监控 tick + `footprint_files` + 错误状态 | 新增文件 60 秒内入库；改 mtime 只补新点；越界目录被拒并显示 `last_error` |
| P4 | db_viewer 子页 + API 工具分组 + README | 新建/编辑/立即扫描/导入记录/重算可用；文档同步 |

> 每阶段单独可验证，P0/P1 用 curl 就能验收，不必等前端。

---

## 12. 风险与开放问题

| 风险 | 处理 |
|---|---|
| 不过滤异常点导致里程虚高/偏低 | 已接受；保留 `recalc`，将来加过滤可一键重算 |
| 同一秒多个点被去重 | `duplicates` 计数可见；1Hz 设备不受影响 |
| 手机时钟不准 / 时区差异 | 以 `ts` 为准，按 HA 时区折算日期；异常时间戳行跳过并计入 `skipped` |
| 配置目录写错指向大目录 | 只扫一层 + 扩展名白名单 + 单次最多 20 个文件 |
| 点表膨胀 | 日汇总表承担统计；P4 可加"超 N 年按 1 分钟归档"（只删点、不动日汇总，里程已固化） |
| 两个配置同 user | 两个传感器读数相同，UI 提示 |
| `sensor.hds_<id>` 与用户已有实体重名 | 注册失败/被占用时保留原名并告警（同 file_inbox 开关的处理） |
| 列数理解偏差（5 vs 6） | 见 1.1-B，需确认后写死 |

---

## 附：示例数据的解析结果（前 5 列）

```
1795968002,109.000373,34.306824,432.323217,5.058114   → ts=1795968002 lon=109.000373 lat=34.306824 alt=432.32 acc=5.06
1795994235,109.000231,34.307578,408.970061,35.877666  → ...
```

- `ts` → `2026-11-30 ...`（按 `Asia/Shanghai`）；
- 9 行示例的相邻点距离约 10~100 m，单日里程预计 0.2~0.5 km（用于 P0 断言基线）。
