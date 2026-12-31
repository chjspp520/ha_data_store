"""ha_data_store 集成常量定义。"""
from __future__ import annotations

DOMAIN = "ha_data_store"

# 数据库文件名
DATABASE_FILENAME = "ha_data_store.db"

# 管理页面（数据库浏览器）访问路径：
#   既是 db_viewer 页面自身的 URL，也是主设备「访问」按钮（DeviceInfo.configuration_url）的地址后缀
MANAGER_PATH = "/api/ha_data_store/db_viewer"

# 数据库表名
TABLE_ENTITY_CONFIGS = "entity_configs"
TABLE_DEVICE_HISTORY = "device_history"
# 设备类型字典（大类型 parent_code='' / 小类型 parent_code=大类型 code；code 全表唯一）
TABLE_DEVICE_TYPES = "device_types"
TABLE_CUSTOM_ROUTES = "custom_routes"
TABLE_API_ENDPOINTS = "api_endpoints"
TABLE_ATTR_TYPE_DEFS = "attr_type_defs"
TABLE_ATTR_POLL_STATE = "attr_poll_state"
TABLE_EXPORT_CONFIGS = "export_configs"
TABLE_FILE_SOURCE_CONFIGS = "file_source_configs"
TABLE_API_SOURCE_CONFIGS = "api_source_configs"
TABLE_API_KEYS = "api_keys"
TABLE_API_SETTINGS = "api_settings"
TABLE_VACUUM_TYPE_DEFS = "vacuum_type_defs"
TABLE_VACUUM_CONFIGS = "vacuum_configs"
TABLE_VACUUM_HISTORY = "vacuum_history"
TABLE_PUSH_TARGETS = "push_targets"
TABLE_CONTROL_LOGS = "control_logs"
TABLE_BRIDGE_CONNECTIONS = "bridge_connections"
TABLE_BRIDGE_ENTITIES = "bridge_entities"
TABLE_HEALTH_RECORDS = "health_records"
TABLE_REPORT_ENTITIES = "report_entities"
TABLE_USER_ACTIONS = "user_actions"
TABLE_MEDIA_PLAYLISTS = "media_playlists"
TABLE_MEDIA_SONGS = "media_songs"
TABLE_MEDIA_QUEUE = "media_queue"
TABLE_MEDIA_NOW_PLAYING = "media_now_playing"
TABLE_AUTOMATIONS = "automations"
TABLE_AUTOMATION_LOGS = "automation_logs"
TABLE_POWER_METER_CONFIGS = "power_meter_configs"
TABLE_POWER_ENERGY_DAILY = "power_energy_daily"
TABLE_METRICS_CATALOG = "metrics_catalog"
TABLE_NOTIFICATIONS = "notifications"

# ── 日积月累（daily_stats.py：按实体采集每日开启/关闭与使用量）──
# 配置表 + 会话表（一行 = 一次开启到关闭；未关闭时 off_time 为空串）
TABLE_DAILY_STATS_CONFIGS = "daily_stats_configs"
TABLE_DAILY_STATS_SESSIONS = "daily_stats_sessions"
# 投影实体的固定前缀 / 设备标识（零配置时无实体、无设备）
DAILY_STATS_ENTITY_PREFIX = "hds_ds_"      # sensor.hds_ds_<stat_id>
DAILY_STATS_DEVICE_IDENT = "daily_stats"
DAILY_STATS_DEVICE_NAME = "日积月累"
DAILY_STATS_MANUFACTURER = "HA数据存储 — 日积月累"

# ── 设备控制来源（device_history.on/off_source_*）────────────────────────────
# 记录「这次状态变化是被什么控制的」，前端只看 device_history 一张表即可展示来源：
#   hds_automation  本集成内部自动化（automations 表）→ source_id = automations.id
#   ha_automation   HA 原生自动化（automations.yaml / UI）→ source_id = automation.<slug>
#   timer           定时精灵（一次性/周期） → source_id = timer_id
#   card            卡片内操作  → source_id = user_actions.id
#   external        四类之外的任何控制（HA 面板、语音、物理开关、第三方集成）→ source_id = ''
#   ''（空串）老数据 / 无记录 → 前端显示「未知」
SOURCE_TYPE_CARD = "card"
SOURCE_TYPE_HDS_AUTOMATION = "hds_automation"
SOURCE_TYPE_HA_AUTOMATION = "ha_automation"
SOURCE_TYPE_TIMER = "timer"
SOURCE_TYPE_EXTERNAL = "external"

# 历史遗留值：旧版本集成内部自动化写作 "automation"。不再写入；查询层归到 hds_automation，
# 历史数据本身不动（用户明确要求不纠正历史）。
SOURCE_TYPE_AUTOMATION_LEGACY = "automation"
# 兼容旧导入路径：外部 if 引用 SOURCE_TYPE_AUTOMATION 时指向新值，不再产出旧字符串
SOURCE_TYPE_AUTOMATION = SOURCE_TYPE_HDS_AUTOMATION

# 预留（暂不写入）：voice / scheduler / bridge / script / scene
SOURCE_TYPES_KNOWN = (
    SOURCE_TYPE_CARD,
    SOURCE_TYPE_HDS_AUTOMATION,
    SOURCE_TYPE_HA_AUTOMATION,
    SOURCE_TYPE_TIMER,
    SOURCE_TYPE_EXTERNAL,
)

# 查询层别名（只读归组，不改库）：旧 automation → hds_automation
SOURCE_TYPE_ALIASES = {
    SOURCE_TYPE_AUTOMATION_LEGACY: SOURCE_TYPE_HDS_AUTOMATION,
}

# 来源优先级：数值越大越"硬"，回填时不允许被低优先级覆盖
#   引擎侧（hds/ha automation、timer）写死；卡片回填只能覆盖 external / 空
SOURCE_PRIORITY = {
    "": 0,
    SOURCE_TYPE_EXTERNAL: 1,
    SOURCE_TYPE_CARD: 2,
    SOURCE_TYPE_HDS_AUTOMATION: 3,
    SOURCE_TYPE_HA_AUTOMATION: 3,
    SOURCE_TYPE_TIMER: 3,
    SOURCE_TYPE_AUTOMATION_LEGACY: 3,  # 老数据等同 hds_automation
}

# 传感器类：每种指标独立建表，表名前缀
ENV_TABLE_PREFIX = "env_"

# 属性提取类：每种类型独立建表，表名前缀
ATTR_TABLE_PREFIX = "attr_"

# 实体分类
CATEGORY_DEVICE = "device"
CATEGORY_ENVIRONMENT = "environment"
CATEGORY_ATTRIBUTE = "attribute"
CATEGORY_VACUUM = "vacuum_cleaner"

# 属性提取模式
ATTR_MODE_FIELDS = "fields"   # 字段快照
ATTR_MODE_LIST = "list"       # 列表展开
ATTR_MODE_MULTI = "multi"    # 混合模式：列表展开 + 附加字段
ATTR_MODE_COMM = "comm"      # 通讯数据：列表展开 + 固定通讯字段列（列名/类型不可改）

# 附加标量字段 JSON 合并列名
EXTRA_JSON_COLUMN = "extra_json"

# ── 通讯数据采集（comm 模式）──────────────────────────────────────────────
# 建议的 attr_type_defs.type_name（决定数据表名 attr_comm_records）；
# 查询 API 默认读写该类型，可通过 type_name 参数覆盖。
COMM_DEFAULT_TYPE_NAME = "comm_records"

# 通讯数据表类型名设置实体：留空 = 自动探测 attr_type_defs 中 mode=comm 的类型名
# （优先取数据表已存在者），仅在自动探测不符合预期（如同一库里有多张通讯表）时才需显式指定。
COMM_TYPE_NAME_ENTITY_ID = "text.ha_data_store_comm_type_name"
COMM_TYPE_NAME_DEFAULT = ""
# 存量/旧导入数据的默认归属人（多用户导入时由调用方显式覆盖）
DEFAULT_PERSON_KEY = "pobaby"

# 固定通讯字段定义：(目标列名, 列类型, 中文标签, 是否必填)
# 所有列在建表时全部创建，field_mapping 只决定采集时从源数据填充哪些列。
COMM_FIELDS: tuple[tuple[str, str, str, bool], ...] = (
    ("my_number",    "TEXT",    "我方号码",   False),
    ("party_number", "TEXT",    "对方号码",   False),
    ("party_place",  "TEXT",    "对方归属地", False),
    ("party_name",   "TEXT",    "对方姓名",   False),
    ("time",         "TEXT",    "通讯时间",   True),
    ("location",     "TEXT",    "通讯地点",   False),
    ("msg_type",     "TEXT",    "消息类型",   False),
    ("channel",      "TEXT",    "数据来源",   False),
    ("call_type",    "TEXT",    "呼叫类型",   False),
    ("duration",     "INTEGER", "时长(秒)",   False),
    ("cost",         "REAL",    "金额(元)",   False),
    ("traffic_usage", "REAL",   "流量(MB)",   False),
    ("traffic_type", "TEXT",    "流量类型",   False),
    ("content",      "TEXT",    "消息内容",   False),
    ("image_path",   "TEXT",    "图片路径",   False),
    ("location_coordinate", "TEXT", "我的坐标",   False),
    ("party_isp",           "TEXT", "对方运营商", False),
    ("party_coordinate",    "TEXT", "对方坐标",   False),
    # v6.5.x 追加：只加不改；location 仍是「市」，这三列是显式的省/市/区县
    ("province",            "TEXT", "我的省",     False),
    ("city",                "TEXT", "我的市",     False),
    ("district",            "TEXT", "我的区县",   False),
    # 归属人（person_key）：通讯记录的“人”；用于一生足迹按人回填，不依赖 my_number
    ("person_key",          "TEXT", "归属人",     False),
    # 外部唯一 ID：POST 上报幂等键（entity_id + external_id 唯一，空值不参与）
    ("external_id",         "TEXT", "外部ID",     False),
)

# 通讯列名白名单（顺序即建表顺序）
COMM_COLUMNS: tuple[str, ...] = tuple(f[0] for f in COMM_FIELDS)

# 通讯列名 → 列类型
COMM_COLUMN_TYPES: dict[str, str] = {f[0]: f[1] for f in COMM_FIELDS}

# 通讯列名 → 中文标签
COMM_COLUMN_LABELS: dict[str, str] = {f[0]: f[2] for f in COMM_FIELDS}

# 必填列（保存配置时校验）
COMM_REQUIRED_COLUMNS: tuple[str, ...] = tuple(f[0] for f in COMM_FIELDS if f[3])

# 通讯表附加索引：(索引后缀, 列元组)
COMM_INDEX_DEFS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("time",  ("time",)),
    ("person_time", ("person_key", "time")),
    ("party", ("party_number", "time")),
    ("name",  ("party_name", "time")),
    ("place", ("location", "time")),
)


def is_comm_column(name: str) -> bool:
    """判断给定列名是否属于通讯固定字段白名单。"""
    return name in COMM_COLUMN_TYPES

# 采集模式
COLLECT_MODE_POLL = "poll"
COLLECT_MODE_EVENT = "event"
COLLECT_MODE_DAILY = "daily"   # 每日指定时间（1~N 个 HH:MM；可选周几限制 / 启动补采）

# 传感器类指标类型 → 对应表名映射
METRIC_TEMPERATURE = "temperature"
METRIC_HUMIDITY = "humidity"
METRIC_PM25 = "pm25"
METRIC_CO2 = "co2"
METRIC_POWER = "power"
METRIC_SENSOR = "sensor"

VALID_METRICS = [
    METRIC_TEMPERATURE,
    METRIC_HUMIDITY,
    METRIC_PM25,
    METRIC_CO2,
    METRIC_POWER,
    METRIC_SENSOR,
]


def get_env_table_name(metric_type: str) -> str:
    """根据指标类型返回对应的表名，如 temperature → env_temperature。"""
    return f"{ENV_TABLE_PREFIX}{metric_type}"


def get_attr_table_name(type_name: str) -> str:
    """根据属性类型名返回对应的表名，如 electricity_daily → attr_electricity_daily。"""
    return f"{ATTR_TABLE_PREFIX}{type_name}"


# 兼容旧表名（迁移用）
TABLE_ENVIRONMENT_HISTORY = "environment_history"

# SQL 安全沙箱：禁止出现的关键字
DANGEROUS_KEYWORDS = ("DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "CREATE", "TRUNCATE", "EXEC", "EXECUTE")

# 默认时区偏移（小时），东八区
DEFAULT_TIMEZONE = 8

# 本地 JSON 缓存文件名（用于关机事件丢失恢复）
PENDING_JSON_FILENAME = "ha_data_store_pending.json"

# HA 停机判定阈值（秒）：超过此时间视为长时间停机
SHUTDOWN_THRESHOLD_SECONDS = 1800

# 简单自动化引擎参数
AUTOMATION_TICK_SECONDS = 30        # 调度器 tick 间隔（秒）
AUTOMATION_LOG_RETENTION_DAYS = 30  # 执行记录保留天数（自动清理）
AUTOMATION_LOG_CLEANUP_EVERY = 60   # 每 N 次 tick 清理一次过期执行记录

# ── 近期使用设备（传感器 all 节点 + API type=device_last_used）──
RECENT_DAYS_ENTITY_ID = "number.ha_data_store_recent_days"  # 统计窗口天数设置实体
RECENT_WINDOW_DAYS_DEFAULT = 30     # 默认窗口（天）：设置实体缺失/非法时回退
RECENT_WINDOW_DAYS_MIN = 1
RECENT_WINDOW_DAYS_MAX = 365
RECENT_EXCLUDE_SETTING_KEY = "recent_exclude_entities"  # api_settings 中的排除项键（JSON 数组）

# ── 历史今日（传感器 + 时间范围设置实体）──
# 传感器状态 = 三类数据的记录总数；属性含 comm / device / env 三个节点（各自的汇总与明细）
TODAY_IN_HISTORY_SENSOR_ID = "sensor.ha_data_store_today_in_history"
# 时间范围设置实体：写法 `<时间>,<前后分钟>`，如 "01,80"（01:00 前后 80 分钟）、
# "now,60"（此刻前后 60 分钟）；留空 = 全部数据（不限定时间范围）
TODAY_IN_HISTORY_RANGE_ENTITY_ID = "text.ha_data_store_today_in_history_set"
TODAY_IN_HISTORY_RANGE_DEFAULT = ""            # 默认留空 = 不限定
TODAY_IN_HISTORY_RANGE_EXAMPLE = "now,60"      # 供表单 / 提示展示的示例
# 排除实体（存 api_settings 键值表，JSON 数组）：被排除的 entity_id 不进入历史今日统计，
# 同时作用于「历史今日」API（/api/ha_data_store/onthisday）与传感器。
TODAY_IN_HISTORY_EXCLUDE_SETTING_KEY = "today_in_history_exclude_entities"

# ── 实体→网络（push_targets / control_logs）──
# 控制总开关在 hass.data 中的键（由 switch.py 的 HaDataStorePushControlSwitch 维护）
PUSH_CONTROL_SWITCH_KEY = "push_control_enabled"
# 每个控制 token 默认每分钟最大控制次数（0=不限）
PUSH_CONTROL_DEFAULT_RATE_LIMIT = 60

# ── 实体编组（entity groups，见 entity_group_store.py）──
# 三张表：编组壳 / 成员 / 元信息（元信息目前只存全局 version）
TABLE_ENTITY_GROUPS = "entity_groups"
TABLE_ENTITY_GROUP_MEMBERS = "entity_group_members"
TABLE_ENTITY_GROUPS_META = "entity_groups_meta"

# kind 白名单：仅作为前端默认布局提示，不参与执行判定（执行永远看成员 entity_id + extra）
ENTITY_GROUP_KINDS = (
    "lights",
    "light",
    "socket",
    "ac",
    "curtain",
    "media",
    "device",
    "mixed",
)

# 成员 extra 的参数键：会按 domain 映射拼进服务调用 data
ENTITY_GROUP_MEMBER_PARAM_KEYS = (
    "brightness_pct",
    "color_temp_kelvin",
    "rgb_color",
    "hs_color",
    "hvac_mode",
    "temperature",
    "fan_mode",
    "fan_level",
    "position",
    "volume_level",
)

# 成员 extra 的覆盖键：完全接管该成员的内置 on/off（on_service/off_service 形如 domain.service）
ENTITY_GROUP_MEMBER_OVERRIDE_KEYS = (
    "on_service",
    "on_data",
    "off_service",
    "off_data",
)

# domain → 内置 on/off 服务映射。
#   data_keys：该域允许从 options / 成员 extra 透传的参数键
#   on_state：判定"该成员处于开启状态"的口径，二选一（in / not_in）
# 未列出的域视为只读：允许进编组（展示/条件），执行 on/off 时跳过。
# 不提供 toggle：混编组"取反"语义不成立（灯要关、空调要开），只给明确 on/off。
ENTITY_GROUP_DOMAIN_SERVICE_MAP = {
    "light": {
        "on": "light.turn_on",
        "off": "light.turn_off",
        "on_state": {"in": ["on"]},
        "data_keys": ("brightness_pct", "color_temp_kelvin", "rgb_color", "hs_color"),
    },
    "switch": {
        "on": "switch.turn_on",
        "off": "switch.turn_off",
        "on_state": {"in": ["on"]},
        "data_keys": (),
    },
    "fan": {
        "on": "fan.turn_on",
        "off": "fan.turn_off",
        "on_state": {"in": ["on"]},
        "data_keys": (),
    },
    "input_boolean": {
        "on": "input_boolean.turn_on",
        "off": "input_boolean.turn_off",
        "on_state": {"in": ["on"]},
        "data_keys": (),
    },
    "humidifier": {
        "on": "humidifier.turn_on",
        "off": "humidifier.turn_off",
        "on_state": {"in": ["on"]},
        "data_keys": (),
    },
    "climate": {
        "on": "climate.turn_on",
        "off": "climate.turn_off",
        "on_state": {"not_in": ["off", "unavailable", "unknown"]},
        "data_keys": ("hvac_mode", "temperature", "fan_mode", "fan_level"),
    },
    "cover": {
        "on": "cover.open_cover",
        "off": "cover.close_cover",
        "on_state": {"in": ["open", "opening"]},
        "data_keys": ("position",),
    },
    "media_player": {
        "on": "media_player.turn_on",
        "off": "media_player.turn_off",
        "on_state": {"not_in": ["off", "standby", "unavailable", "unknown"]},
        "data_keys": ("volume_level",),
    },
    "vacuum": {
        "on": "vacuum.start",
        "off": "vacuum.return_to_base",
        "on_state": {"not_in": ["off", "idle", "docked", "unavailable", "unknown"]},
        "data_keys": (),
    },
}

# ── 信息中心（device_history 事件流）─────────────────────────────────────────
# 事件名 / sensor 固定 ID；实现见 info_center.py
INFO_CENTER_EVENT = "ha_data_store_device_event"
INFO_CENTER_SENSOR_ID = "sensor.ha_data_store_device_events"
INFO_CENTER_DELAY_SECONDS = 4  # 写死：等 user_actions 异步回填的窗口

# ── 通知中心（v6.1.0）────────────────────────────────────────────────────────
# 通道只有 HA 官方推送 notify.*：后端统一投递 + 落库，前端读 sensor / API 展示。
NOTIFICATION_LEVELS = ("info", "success", "warning", "error")
NOTIFICATION_SENSOR_ID = "sensor.ha_data_store_notifications"
NOTIFICATION_RETENTION_DAYS = 90    # 默认历史保留天数（可在「系统配置 → 通知中心」修改；0=永久保存）
NOTIFICATION_RETENTION_KEY = "notification_retention_days"  # api_settings 键：保留天数（0=永久）
NOTIFICATION_RETENTION_MAX = 2000   # 【已停用】原「历史最大条数」；保留常量供老代码引用
NOTIFICATION_LATEST_LIMIT = 20      # 【旧】sensor 属性里保留的条数（v6.2 起改用 TODAY_LATEST_MAX）
# sensor 属性里「今日」最多保留的条数（软上限）：
#   · 统计（state / by_*）始终按**今日全量**算，不受这个上限影响；
#   · 只有 latest 数组受它限制 —— 防"刷屏那天"属性 JSON 膨胀成几百 KB，跟着每次 hass 推送走。
#   · 超出部分由前端走 /notifications（since/until/offset）翻页。
NOTIFICATION_TODAY_LATEST_MAX = 50
NOTIFICATION_DETAIL_ATTR_MAX = 800  # sensor 属性里 detail 的最大长度（超出前端走单条 API 取全文）
NOTIFICATION_TITLE_MAX = 120
NOTIFICATION_MESSAGE_MAX = 500
NOTIFICATION_DETAIL_MAX = 4000
NOTIFICATION_CLEANUP_HOUR = 4       # 每天几点清理过期历史

# ── 通知附件（v6.1.1）──
#   · 附件只落库、不参与 notify.* 推送；前端通知卡片自己渲染
#   · 路径允许 config 目录内任意位置，读取走 notification_asset 代理接口
NOTIFICATION_ATTACH_MAX = 5
NOTIFICATION_ATTACH_KINDS = ("image", "video", "audio", "file")
# sensor.latest 里每条最多带几个附件（其余走单条 API，控属性体积）
NOTIFICATION_ATTACH_ATTR_MAX = 2
# 实体来源（camera/image）快照的落盘目录（相对 config 目录）
NOTIFICATION_TMP_SUBDIR = ("www", "pobaby_package", "_notify_tmp")
# 旧版内置目录（启动自动迁移用，迁移完旧目录为空即删除）
LEGACY_NOTIFICATION_TMP_SUBDIR = ("www", "chj", "_notify_tmp")
# 附件代理接口禁止访问的路径（相对 config；防 .storage / 私钥 / 数据库本体外泄）
NOTIFICATION_ASSET_DENY_DIRS = (".storage", ".cloud", "ssl")
NOTIFICATION_ASSET_DENY_FILES = ("secrets.yaml", "configuration.yaml")
NOTIFICATION_ASSET_DENY_SUFFIX = (".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")
# 附件代理白名单：内置只允许集成自己生成的临时附件目录（替代纯黑名单）
NOTIFICATION_ASSET_ALLOW_DIR = NOTIFICATION_TMP_SUBDIR
# 管理员在「系统配置 → 通知中心」配置的可信任附件目录（每项 {"dir": ..., "exts": [...]}）
NOTIFICATION_ASSET_DIRS_KEY = "notification_asset_dirs"
MAX_NOTIFICATION_ASSET_DIRS = 20

# ── 文件接收（file_inbox.py，v6.4.0）──
#   · 其他应用通过 POST 提交文件，落盘不落库
#   · 根目录与数据库 config/storage/ha_data_store.db 同级
FILE_INBOX_SUBDIR = ("storage", "ha_data_store_in_file")
# 上传总开关在 hass.data 中的键（由 switch.py 的 HaDataStoreFileUploadSwitch 维护）
FILE_UPLOAD_SWITCH_KEY = "file_upload_enabled"
# 单文件上限：HA HTTP 层硬上限 16 MiB（http/server.py MAX_CLIENT_SIZE），留 1 MiB 余量给 multipart
FILE_INBOX_MAX_BYTES = 15 * 1024 * 1024
# 收件目录总量上限（MB），0 = 不限
FILE_INBOX_MAX_TOTAL_MB = 2048
# 磁盘剩余空间低于该值（MB）时拒绝写入，避免把 HA 同一块盘写满拖垮 SQLite
FILE_INBOX_MIN_FREE_MB = 500
# 磁盘文件名里保留的原名前缀长度上限（字符，非字节）
FILE_INBOX_NAME_MAX = 80
# 上传时 ?dir= 指定的一级子目录名长度上限（字符）
FILE_INBOX_DIR_MAX = 40

# ── 一生足迹（footprint.py，v6.5.0）──
#   · 点数据：文件目录导入 / HTTP POST；文件不进库、只存前 5 列
#   · 日汇总表承担所有年/月/日统计，点表只做明细
TABLE_FOOTPRINT_CONFIGS = "footprint_configs"
TABLE_FOOTPRINT_POINTS = "footprint_points"
TABLE_FOOTPRINT_DAILY = "footprint_daily"
TABLE_FOOTPRINT_FILES = "footprint_files"
# 设备「一生足迹」与实体前缀
FOOTPRINT_DEVICE_IDENT = "footprint"
FOOTPRINT_DEVICE_NAME = "一生足迹"
FOOTPRINT_DEVICE_MANUFACTURER = "HA数据存储 — 一生足迹"
FOOTPRINT_DATE_ENTITY_ID = "date.hds_footprint_date"
FOOTPRINT_DATE_UNIQUE_ID = "hds_footprint_date"
FOOTPRINT_SENSOR_PREFIX = "hds_"          # sensor.hds_<config_id>
# dispatcher 信号（footprint.py 广播，footprint_entities.py 监听；放 const 避免循环导入）
FOOTPRINT_SIGNAL_DATA = "ha_data_store_footprint_data_updated"
FOOTPRINT_SIGNAL_DATE = "ha_data_store_footprint_date_changed"
# 速度计算（窗口 = 前后各 2 点，约 16 秒；短于此不计算）
FOOTPRINT_SPEED_WINDOW_POINTS = 5
FOOTPRINT_MIN_DT_SECONDS = 8
FOOTPRINT_GAP_SECONDS = 300          # 相邻点超过 5 分钟视为断档，不跨档合并
FOOTPRINT_MAX_ACC_M = 50             # 精度差于此的点不参与速度计算
FOOTPRINT_MAX_SPEED_KMH = 1200       # 漂移上限（民航巡航 800~900，>1200 视为 GPS 跳点）
# 交通工具分类（km/h）：<1 静止 / 1~10 步行 / 10~160 开车 / 160~350 高铁 / >350 飞机
# v6.7.0：去掉「骑行」档（6~25 km/h 归入开车），步行上限 6 → 10
FOOTPRINT_STATIC_MAX_KMH = 1.0
FOOTPRINT_WALK_MAX_KMH = 10.0
FOOTPRINT_CAR_MAX_KMH = 160.0
FOOTPRINT_HSR_MAX_KMH = 350.0
# 短于该时长的分类段并入相邻段（解决「开车途中短暂 5 km/h」这类毛刺）
# v6.9.0：改为 1.5（90 秒）。配合「5 点中位数平滑 + 段均速重分类」：
#   · 单点毛刺（30 秒）先被中位数压掉；
#   · 连续 >= 90 秒的段按「段均速」统一分类（骑车 3 分钟 → car，不会因为
#     中间一个 9 km/h 点被判成 walk）；
#   · 短于 90 秒的孤立段并入相邻更长的段。
FOOTPRINT_MIN_SEGMENT_MINUTES = 1.5
# 速度平滑窗口（点数）：滑动中位数，消除单点 GPS 抖动造成的 12 km/h 假高速
FOOTPRINT_SPEED_SMOOTH_WINDOW = 5
# 交通工具短码（存库用短码，展示时映射中文）
# v6.7.0：bike 只保留历史数据兼容，新分类不再产生
FOOTPRINT_TRANSPORT_LABELS = {
    "walk": "步行", "bike": "骑行", "car": "开车", "bus": "公交",
    "subway": "地铁", "train": "火车", "hsr": "高铁", "plane": "飞机",
    "boat": "船", "other": "其他",
}
# 文件扫描
FOOTPRINT_DEFAULT_EXTS = ".csv,.txt,.log,.dat"
FOOTPRINT_SCAN_SECONDS = 60
# 自动扫描开关（10 秒检测新文件 → 立即导入）；默认开启，用户可在设备页关闭
FOOTPRINT_AUTO_SCAN_SWITCH_KEY = "footprint_auto_scan"
# 自动计算设置（逐项独立，存 api_settings；每项取值 "1"/"0"）
FOOTPRINT_AUTO_MAINTAIN_KEY = "footprint_auto_maintain"  # 兼容旧版总开关（仅作新项默认回退）
FOOTPRINT_AUTO_FLAG_KEYS = {
    "region": "footprint_auto_region",          # 自动计算行政区（省/市/区县）
    "speed": "footprint_auto_speed",            # 自动补全速度
    "transport": "footprint_auto_transport",    # 自动补全交通工具
    "daily": "footprint_auto_daily",            # 自动重算日汇总
    "city_daily": "footprint_auto_city_daily",  # 自动重算城市日表
}
# 足迹新数据 → 延迟自动回填 健康 / 通讯 / 账单（存 api_settings，默认开 + 延迟 5 分钟）
# 触发口径：足迹点入库后（文件导入 / POST 点 / 实体监听 / 地铁补点）延迟 N 分钟回填，
# 期间再来新足迹数据会重新计时；只补空缺（健康按用户 auto_geo 开关过滤）。
FOOTPRINT_AUTO_BACKFILL_KEY = "footprint_auto_backfill"            # "1" / "0"
FOOTPRINT_AUTO_BACKFILL_DELAY_KEY = "footprint_auto_backfill_delay_min"  # 分钟
FOOTPRINT_AUTO_BACKFILL_DEFAULT_DELAY_MIN = 5
FOOTPRINT_AUTO_BACKFILL_MAX_DELAY_MIN = 120
# 各模块自己的自动刷新开关（存 api_settings，默认开启）
COMM_AUTO_DAILY_REFRESH_KEY = "comm_auto_daily_refresh"   # 通讯日表 footprint_comm_daily
BILL_AUTO_DAILY_REFRESH_KEY = "bill_auto_daily_refresh"   # 账单日表 footprint_bill_daily
FOOTPRINT_WATCH_TICK_SECONDS = 10
FOOTPRINT_DIRTY_TICK_SECONDS = 30
FOOTPRINT_DIRTY_MAX_DAYS = 60
FOOTPRINT_MAX_FILES_PER_SCAN = 20

# 系统版本号（与 manifest.json 同步）
VERSION = "7.0.3"

# ── 自动化执行引擎版本 ──
# 独立于集成版本（VERSION）：引擎能力单独演进，集成版本跟整个仓库走。
# 用途：确认「后端改动是否真的生效」—— 前端/日志里看到这个号变了，
#   说明 HA 已经重启并加载了新代码（后端目录没有 git，改了不重启是常见误判）。
# 版本规则（语义化）：主版本 = 数据结构不兼容；次版本 = 新增能力；修订 = 修 bug。
#   1.0.0  初版（定时 / 间隔触发 + state 条件 + 服务调用）
#   1.1.0  条件支持属性比较（attribute 字段）+ 布尔比较大小写修正
#   1.2.0  状态触发（trigger_type=state：from / to / for），事件驱动 + 防抖 + 防自触发 + 启动静默期
#   1.2.1  状态触发的冷却时间改为可配（trigger_config.cooldown，0 = 关闭）
#   1.2.2  修复：CRUD 入参校验漏了 state（保存状态触发规则被 400 拒绝）
#   1.2.3  修复：compute_next_run 对 state 返回 None 撞上 next_run 列的 NOT NULL 约束
#   1.2.4  状态触发增加 entity_id 后端校验（防建出永不触发的空规则）
#   1.5.1  修复：微信 ClawBot 动作的域名不再写死，改为按 HA 服务注册表探测（集成改名后
#          曾静默失效，只报 "Action ha-clawbot.send_media not found"）；缺集成时试运行也会报错
#   1.6.0  条件触发（trigger_type=condition）：「执行条件」直接作为触发源，条件由不成立变成立
#          时执行（edge）/ 成立期间按冷却重复执行（repeat）；事件驱动 + tick 兜底
#   1.6.1  repeat 的冷却完全按用户设置（去掉 30 秒下限；0 = 每次条件变化都执行）
#   1.6.2  修复：条件触发的事件回调未标 @callback，被 HA 判定成 Executor job 丢进线程池，
#          触发 "calls hass.async_create_task from a thread other than the event loop"
AUTOMATION_ENGINE_VERSION = "1.6.2"

# ── 自动化触发类型的单一事实来源 ──
# 【v6.14.83】http_api 的入参校验原先在这里和那边各手写了一份 ("time", "interval")，
#   加 state 时漏了一处连出两个 bug（400 / NOT NULL）。收口到这里，以后加新触发类型
#   只改这一行。
# 【v7.0.4.0】condition = 条件触发：「执行条件」(conditions / condition_tree) 直接作为
#   触发源，不新增第二棵条件树。老类型的 conditions 仍然只是执行前的守卫，行为不变。
AUTOMATION_TRIGGER_TYPES = ("time", "interval", "state", "condition")

# ── 条件触发（trigger_type=condition）参数 ──
# 触发方式：
#   edge   —— 条件由「不成立」变「成立」的那一刻执行一次（默认）
#   repeat —— 条件成立期间，每隔 cooldown 秒重复执行一次
AUTOMATION_CONDITION_MODES = ("edge", "repeat")
# edge 模式的默认冷却（秒）：防止「条件刚成立→执行→动作把条件打回成立」的连环触发
AUTOMATION_CONDITION_COOLDOWN = 3
# repeat 模式的默认冷却（秒）
AUTOMATION_CONDITION_REPEAT_COOLDOWN = 60
# repeat 模式的冷却下限（秒）：【v7.0.4.1】改为 0 —— 完全按用户设置执行，
#   不再强制 30 秒下限（用户反馈"30 秒太长"）。
#   注意 0 的真实含义：repeat 下冷却 0 = 条件成立期间每次求值都执行
#   （事件驱动 + 0.5 秒去抖 → 最快约 0.5 秒一次；仅 tick 兜底时 30 秒一次）。
#   想要"只执行一次"请用 edge 模式。这里保留常量是为了将来需要时能一键收紧。
AUTOMATION_CONDITION_REPEAT_MIN_COOLDOWN = 0
# 事件驱动的合并窗口（秒）：一次场景切换可能改 5 个实体，不能求值 5 次
AUTOMATION_CONDITION_DEBOUNCE = 0.5
