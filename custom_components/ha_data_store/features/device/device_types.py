"""设备类型字典（大类型 / 小类型）+ 设备图标规范化 + 历史数据回填。

约定（2026-12-28 第二版）：
  · 数据库 `entity_configs` / `device_history` 的 `device_type` / `device_subtype`
    直接存 **中文名称**（如「空调」「壁挂空调」），便于直接读库。
  · 字典表 `device_types`：`code` 为内部英文标识（全表唯一，创建后不可改），
    `name` 为中文名称（也全表唯一，可改名；改名会同步更新两张业务表里的旧值），
    `parent_code=''` = 大类型，否则为所属大类型 code。
  · 接口 / 校验同时兼容旧英文 code：传入 code 会自动解析成对应中文名返回。
  · `device_icon`（mdi:xxx）单独存两张业务表，由前端按类型推荐候选并允许自定义。
  · 内置 11 个大类型 + 常用小类型种子；内置不可删，被引用或有子类时禁止删除。
  · 新产生的开关机记录写入「当时的配置快照」；旧数据需要同步时由
    backfill_device_types() 按最新配置回填（可 prefill 按实体域补未分类大类型）。
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from typing import Any

from ...const import (
    TABLE_DEVICE_HISTORY,
    TABLE_DEVICE_TYPES,
    TABLE_ENTITY_CONFIGS,
)
from ...core.security.errors import safe_error_message as _safe_error
from ...core.utils.db_util import open_db

CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
ICON_RE = re.compile(r"^mdi:[a-z0-9]+(?:-[a-z0-9]+)*$")

# 内置大类型：code, 中文名, 排序
BUILTIN_MAJOR_TYPES: tuple[tuple[str, str, int], ...] = (
    ("light", "照明", 10),
    ("switch", "开关", 20),
    ("socket", "插座", 30),
    ("ac", "空调", 40),
    ("curtain", "窗帘门窗", 50),
    ("media", "媒体", 60),
    ("kitchen_bath", "厨卫", 70),
    ("appliance", "家用电器", 75),
    ("sensor", "传感器", 80),
    ("energy_storage", "能源储能", 85),
    ("security", "安防", 90),
    ("network", "网络设备", 100),
    ("health_device", "健康设备", 105),
    ("other", "其它", 110),
)

BUILTIN_SUBTYPES: dict[str, tuple[tuple[str, str, int], ...]] = {
    "light": (
        ("ceiling_light", "吸顶灯", 10),
        ("desk_lamp", "台灯", 20),
        ("floor_lamp", "落地灯", 30),
        ("light_strip", "灯带", 40),
        ("chandelier", "吊灯", 50),
        ("night_light", "小夜灯", 60),
        ("mirror_light", "镜前灯", 70),
        ("wall_lamp", "壁灯", 80),
        ("led_light", "LED", 90),
        ("ceiling_lamp", "顶灯", 100),
        ("spotlight_lamp", "射灯", 110),
        ("downlight", "筒灯", 120),
        ("track_lamp", "轨道灯", 130),
        ("ambient_lamp", "氛围灯", 140),
        ("cabinet_lamp", "橱柜灯", 150),
        ("outdoor_lamp", "户外灯", 160),
        ("garden_lamp", "庭院灯", 170),
        ("smart_bulb", "智能灯泡", 180),
    ),
    "switch": (
        ("wall_switch", "墙壁开关", 10),
        ("smart_switch", "智能开关", 20),
        ("button_switch", "按钮开关", 30),
        ("dimmer_switch", "调光开关", 40),
        ("wireless_switch", "无线开关", 50),
        ("scene_panel", "场景面板", 60),
        ("smart_breaker", "智能断路器", 70),
    ),
    "socket": (
        ("wall_socket", "墙壁插座", 10),
        ("smart_plug", "智能插座", 20),
        ("power_strip", "插线板", 30),
        ("usb_socket", "USB插座", 40),
        ("meter_socket", "计量插座", 50),
        ("travel_adapter", "转换插头", 60),
    ),
    "ac": (
        ("wall_ac", "壁挂空调", 10),
        ("cabinet_ac", "柜机空调", 20),
        ("central_ac", "中央空调", 30),
        ("fresh_air", "新风机", 40),
        ("portable_ac", "移动空调", 50),
        ("duct_ac", "风管机", 60),
    ),
    "curtain": (
        ("electric_curtain", "窗帘", 10),
        ("blind", "百叶帘", 20),
        ("roller_shade", "卷帘", 30),
        ("garage_door", "车库门", 40),
        ("window", "窗户", 50),
        ("entry_door", "入户门", 60),
        ("sheer_curtain", "纱帘", 70),
        ("awning_shade", "遮阳篷", 80),
        ("skylight", "天窗", 90),
    ),
    "media": (
        ("tv", "电视", 10),
        ("speaker", "音箱", 20),
        ("projector", "投影仪", 30),
        ("receiver", "功放", 40),
        ("set_top_box", "机顶盒", 50),
        ("game_console", "游戏机", 60),
        ("appletv", "Apple TV", 70),
        ("soundbar", "回音壁", 80),
        ("smart_speaker", "智能音箱", 90),
        ("projection_screen", "投影幕布", 100),
        ("media_player_device", "播放器", 110),
    ),
    "kitchen_bath": (
        ("range_hood", "油烟机", 10),
        ("gas_stove", "燃气灶", 20),
        ("integrated_stove", "集成灶", 30),
        ("sterilizer_cabinet", "消毒柜", 40),
        ("water_heater", "热水器", 50),
        ("electric_water_heater", "电热水器", 60),
        ("gas_water_heater", "燃气热水器", 70),
        ("heat_pump_water_heater", "空气能热水器", 80),
        ("solar_water_heater", "太阳能热水器", 90),
        ("purifier", "净水器", 100),
        ("garbage_disposal", "垃圾处理器", 110),
        ("bath_heater", "浴霸", 120),
        ("bath_heater_appliance", "风暖浴霸", 130),
        ("exhaust_fan", "换气扇", 140),
        ("smart_toilet", "智能马桶", 150),
        ("smart_toilet_seat", "智能马桶盖", 160),
        ("towel_warmer", "电热毛巾架", 170),
    ),
    "appliance": (
        ("fridge", "冰箱", 10),
        ("freezer", "冷冻柜", 20),
        ("washer", "洗衣机", 30),
        ("front_load_washer", "滚筒洗衣机", 40),
        ("top_load_washer", "波轮洗衣机", 50),
        ("washer_dryer", "洗烘一体机", 60),
        ("dryer_appliance", "干衣机", 70),
        ("dishwasher", "洗碗机", 80),
        ("countertop_dishwasher", "台式洗碗机", 90),
        ("microwave", "微波炉", 100),
        ("oven_appliance", "烤箱", 110),
        ("steam_oven", "蒸箱", 120),
        ("induction_cooker", "电磁炉", 130),
        ("rice_cooker", "电饭煲", 140),
        ("pressure_cooker", "电压力锅", 150),
        ("stew_cooker", "电炖锅", 160),
        ("air_fryer", "空气炸锅", 170),
        ("multi_cooker", "多功能料理锅", 180),
        ("toaster_appliance", "烤面包机", 190),
        ("coffee_machine", "咖啡机", 200),
        ("soy_milk_maker", "豆浆机", 210),
        ("high_speed_blender", "破壁机", 220),
        ("juicer", "榨汁机", 230),
        ("electric_kettle", "电水壶", 240),
        ("water_dispenser", "饮水机", 250),
        ("air_purifier", "空气净化器", 260),
        ("electric_fan", "电风扇", 270),
        ("circulation_fan", "循环扇", 280),
        ("air_cooler", "空调扇", 290),
        ("humidifier_appliance", "加湿器", 300),
        ("dehumidifier", "除湿机", 310),
        ("space_heater", "取暖器", 320),
        ("fan_heater", "暖风机", 330),
        ("vacuum_cleaner", "吸尘器", 340),
        ("robot_vacuum_cleaner", "扫地机器人", 350),
        ("floor_washer", "洗地机", 360),
        ("mite_remover", "除螨仪", 370),
        ("window_cleaning_robot", "擦窗机器人", 380),
        ("shoe_washer", "洗鞋机", 390),
        ("electric_iron", "电熨斗", 400),
        ("garment_steamer", "挂烫机", 410),
        ("hairdryer", "吹风机", 420),
        ("electric_toothbrush", "电动牙刷", 430),
        ("fascia_gun", "筋膜枪", 440),
        ("massage_chair", "按摩椅", 450),
        ("foot_bath", "足浴盆", 460),
        ("electric_blanket", "电热毯", 470),
    ),
    "sensor": (
        ("temperature", "温度", 5),
        ("humidity", "湿度", 6),
        ("temp_humidity", "温湿度", 10),
        ("motion", "人体传感", 20),
        ("door_window", "门窗传感", 30),
        ("smoke", "烟雾", 40),
        ("water_leak", "水浸", 50),
        ("illuminance", "光照", 60),
        ("co2", "二氧化碳", 70),
        ("pm25", "PM2.5", 80),
        ("gas", "燃气", 90),
        ("power", "功率", 100),
        ("energy", "用电量", 110),
        ("voltage", "电压", 120),
        ("current", "电流", 130),
        ("frequency", "频率", 140),
        ("pressure", "气压", 150),
        ("weight", "重量", 160),
        ("distance", "距离", 170),
        ("water_level", "水位", 180),
        ("air_quality", "空气质量", 190),
        ("noise", "噪音", 200),
        ("uv", "紫外线", 210),
        ("wind_speed", "风速", 220),
        ("rainfall", "雨量", 230),
        ("presence_sensor", "人体存在", 240),
        ("formaldehyde", "甲醛", 250),
        ("carbon_monoxide", "一氧化碳", 260),
        ("voc", "VOC", 270),
        ("pm10", "PM10", 280),
        ("soil_moisture", "土壤湿度", 290),
    ),
    "energy_storage": (
        ("solar_panel_array", "光伏板", 10),
        ("solar_inverter", "逆变器", 20),
        ("storage_battery", "储能电池", 30),
        ("ev_charger", "充电桩", 40),
        ("electric_vehicle", "电动汽车", 50),
    ),
    "security": (
        ("camera", "摄像头", 10),
        ("door_lock", "智能门锁", 20),
        ("alarm_device", "报警器", 30),
        ("doorbell", "门铃", 40),
        ("emergency_button", "紧急按钮", 50),
        ("video_doorbell", "可视门铃", 60),
        ("door_viewer", "猫眼", 70),
    ),
    "network": (
        ("router", "路由器", 10),
        ("access_point", "AP", 20),
        ("net_switch", "交换机", 30),
        ("modem", "光猫", 40),
        ("nas_device", "NAS", 50),
        ("server_device", "服务器", 60),
        ("gateway", "网关", 70),
        ("nvr_recorder", "录像机", 80),
    ),
    "health_device": (
        ("weight_scale", "体重秤", 10),
        ("blood_pressure_monitor", "血压计", 20),
        ("thermometer_device", "体温计", 30),
        ("oximeter", "血氧仪", 40),
        ("heart_rate_monitor", "心率监测", 50),
        ("sleep_monitor", "睡眠监测", 60),
        ("glucose_meter", "血糖仪", 70),
        ("body_fat_scale", "体脂秤", 80),
    ),
    "other": (
        ("other_misc", "其它设备", 10),
    ),
}

# 已下线的内置小类（旧库若已种子则停用，保留历史数据引用）
RETIRED_BUILTIN_CODES: tuple[str, ...] = (
    "electric_fridge", "hood_appliance", "home_water_purifier",
)
# 内置小类改名的旧默认名（仅当库里仍是旧默认名时才更新，保留用户自定义改名）
_BUILTIN_OLD_NAMES: dict[str, str] = {"other_misc": "其它"}

# 回填旧配置时按实体域预选大类型（值为字典内大类型 code，取其对应当前中文名）
_DOMAIN_MAJOR_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("light", ("light.%",)),
    ("switch", ("switch.%",)),
    ("ac", ("climate.%",)),
    ("curtain", ("cover.%",)),
    ("media", ("media_player.%",)),
    ("sensor", ("sensor.%", "binary_sensor.%")),
    ("security", ("camera.%", "lock.%", "alarm_control_panel.%", "doorbell.%")),
    ("kitchen_bath", ("water_heater.%", "humidifier.%", "vacuum.%", "fan.%")),
)

# 表单「实体 ID 变化时」预选大类型用的 domain → 大类型 code
DOMAIN_TO_MAJOR: dict[str, str] = {
    "light": "light",
    "switch": "switch",
    "climate": "ac",
    "cover": "curtain",
    "media_player": "media",
    "sensor": "sensor",
    "binary_sensor": "sensor",
    "camera": "security",
    "lock": "security",
    "alarm_control_panel": "security",
    "doorbell": "security",
    "water_heater": "kitchen_bath",
    "humidifier": "kitchen_bath",
    "vacuum": "kitchen_bath",
    "fan": "kitchen_bath",
}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _norm_code(value: Any) -> str:
    return str(value or "").strip().lower()


def ensure_device_types(conn: sqlite3.Connection) -> None:
    """建表 + 补齐内置类型种子（幂等；不覆盖用户改名/排序/停用状态）。"""
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {TABLE_DEVICE_TYPES} (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            parent_code TEXT NOT NULL DEFAULT '',
            code        TEXT NOT NULL UNIQUE,
            name        TEXT NOT NULL DEFAULT '',
            sort_order  INTEGER NOT NULL DEFAULT 100,
            builtin     INTEGER NOT NULL DEFAULT 0,
            enabled     INTEGER NOT NULL DEFAULT 1,
            created_at  TEXT NOT NULL DEFAULT '',
            updated_at  TEXT NOT NULL DEFAULT ''
        )
        """
    )
    now = _now()
    for code, name, sort_order in BUILTIN_MAJOR_TYPES:
        conn.execute(
            f"INSERT OR IGNORE INTO {TABLE_DEVICE_TYPES} "
            "(parent_code, code, name, sort_order, builtin, enabled, created_at, updated_at) "
            "VALUES ('', ?, ?, ?, 1, 1, ?, ?)",
            (code, name, sort_order, now, now),
        )
    for parent, items in BUILTIN_SUBTYPES.items():
        for code, name, sort_order in items:
            conn.execute(
                f"INSERT OR IGNORE INTO {TABLE_DEVICE_TYPES} "
                "(parent_code, code, name, sort_order, builtin, enabled, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, 1, ?, ?)",
                (parent, code, name, sort_order, now, now),
            )
    # 内置归属/改名的同步（老库已有这些内置行时）：大类归属按定义修正（界面不可改归属）；
    # 中文名只在仍是旧默认名时才改成新默认名，保留用户自己改过的名字。
    for parent, items in BUILTIN_SUBTYPES.items():
        for code, name, _sort_order in items:
            old_name = _BUILTIN_OLD_NAMES.get(code, name)
            conn.execute(
                f"UPDATE {TABLE_DEVICE_TYPES} SET parent_code = ?, "
                "name = CASE WHEN name = ? THEN ? ELSE name END "
                "WHERE code = ? AND builtin = 1",
                (parent, old_name, name, code),
            )
    # 已下线的内置小类：新库不再种子；老库若已存在则停用（不删，保留历史引用）
    for code in RETIRED_BUILTIN_CODES:
        conn.execute(
            f"UPDATE {TABLE_DEVICE_TYPES} SET enabled = 0 "
            "WHERE code = ? AND builtin = 1",
            (code,),
        )


def _ensure_columns(conn: sqlite3.Connection, table: str, defs: dict[str, str]) -> None:
    try:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return
    if not cols:
        return
    for col, ddl in defs.items():
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def ensure_device_type_columns(conn: sqlite3.Connection) -> None:
    """给 entity_configs / device_history 补齐 device_type / device_subtype / device_icon。"""
    defs = {
        "device_type": "TEXT NOT NULL DEFAULT ''",
        "device_subtype": "TEXT NOT NULL DEFAULT ''",
        "device_icon": "TEXT NOT NULL DEFAULT ''",
    }
    _ensure_columns(conn, TABLE_ENTITY_CONFIGS, defs)
    _ensure_columns(conn, TABLE_DEVICE_HISTORY, defs)


def migrate_legacy_codes_to_names(conn: sqlite3.Connection) -> int:
    """一次性迁移：把两张业务表里旧的英文类型 code 换成中文名（幂等）。

    旧实现每次启动都按 device_types 中全部 code<>name 的内置类型（约 200 个）
    逐条 UPDATE entity_configs / device_history 的两列（约 800 条 SQL）；
    这两列没有索引，device_history 每条都要全表扫描（18 万行 → 每次启动白耗
    数秒且命中 0 行）。现改为先一次扫描收集业务表实际存在的值，只迁移真正
    出现的旧 code，没有旧 code 时一条 UPDATE 都不执行。
    """
    ensure_device_types(conn)
    ensure_device_type_columns(conn)
    rows = conn.execute(
        f"SELECT code, name FROM {TABLE_DEVICE_TYPES} WHERE code <> name"
    ).fetchall()
    if not rows:
        return 0
    # 先收集业务表实际出现过的类型值（每张表一次 DISTINCT 扫描）
    present: set[str] = set()
    for table in (TABLE_ENTITY_CONFIGS, TABLE_DEVICE_HISTORY):
        try:
            for dt, dst in conn.execute(
                f"SELECT DISTINCT device_type, device_subtype FROM {table}"
            ):
                if dt:
                    present.add(str(dt))
                if dst:
                    present.add(str(dst))
        except sqlite3.Error:
            continue
    if not present:
        return 0
    todo = [
        (str(code or ""), str(name or ""))
        for code, name in rows
        if str(code or "") and str(code or "") in present
    ]
    if not todo:
        return 0
    total = 0
    for table, col in (
        (TABLE_ENTITY_CONFIGS, "device_type"),
        (TABLE_ENTITY_CONFIGS, "device_subtype"),
        (TABLE_DEVICE_HISTORY, "device_type"),
        (TABLE_DEVICE_HISTORY, "device_subtype"),
    ):
        for code, name in todo:
            cur = conn.execute(
                f"UPDATE {table} SET {col} = ? WHERE {col} = ?",
                (name, code),
            )
            total += max(0, int(cur.rowcount or 0))
    return total


def normalize_device_icon(value: Any) -> str:
    """规范化 device_icon：允许空串或 mdi:xxx（省略前缀自动补 mdi:）。"""
    s = str(value or "").strip().lower()
    if not s:
        return ""
    if not s.startswith("mdi:"):
        s = "mdi:" + s
    if len(s) > 64 or not ICON_RE.fullmatch(s):
        raise ValueError("图标格式需为 mdi:xxx（小写字母/数字/短横线，如 mdi:lightbulb）")
    return s


_TYPE_COLS = (
    "id, parent_code, code, name, sort_order, builtin, enabled, created_at, updated_at"
)


def _fetch_type(conn: sqlite3.Connection, code: str) -> dict:
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        f"SELECT {_TYPE_COLS} FROM {TABLE_DEVICE_TYPES} WHERE code = ?", (code,)
    ).fetchone()
    return dict(row) if row else {}


def _resolve_type_row(
    conn: sqlite3.Connection, value: Any
) -> tuple[str, str, str] | None:
    """按中文名或英文 code 查类型行 → (code, parent_code, name)。"""
    v = str(value or "").strip()
    if not v:
        return None
    row = conn.execute(
        f"SELECT code, parent_code, name FROM {TABLE_DEVICE_TYPES} WHERE name = ?",
        (v,),
    ).fetchone()
    if row:
        return (str(row[0] or ""), str(row[1] or ""), str(row[2] or ""))
    row = conn.execute(
        f"SELECT code, parent_code, name FROM {TABLE_DEVICE_TYPES} WHERE code = ?",
        (v.lower(),),
    ).fetchone()
    if row:
        return (str(row[0] or ""), str(row[1] or ""), str(row[2] or ""))
    return None


def _reference_counts(
    conn: sqlite3.Connection, codes: set[str] | None = None
) -> tuple[dict[str, int], dict[str, int]]:
    """各类型值（中文名或 code）被多少设备配置 / 历史记录引用。"""
    cfg_counts: dict[str, int] = {}
    hist_counts: dict[str, int] = {}
    for table, bucket in ((TABLE_ENTITY_CONFIGS, cfg_counts), (TABLE_DEVICE_HISTORY, hist_counts)):
        for col in ("device_type", "device_subtype"):
            try:
                rows = conn.execute(
                    f"SELECT {col}, COUNT(*) FROM {table} "
                    f"WHERE COALESCE({col}, '') <> '' GROUP BY {col}"
                ).fetchall()
            except sqlite3.Error:
                continue
            for code, n in rows:
                key = str(code or "")
                if key:
                    bucket[key] = bucket.get(key, 0) + int(n or 0)
    return cfg_counts, hist_counts


def list_device_types(db_path: str, with_counts: bool = True) -> list[dict]:
    """返回全部类型定义（含停用；按大类型/小类型分层排序），带引用计数。"""
    conn = open_db(db_path, timeout=30)
    try:
        ensure_device_types(conn)
        ensure_device_type_columns(conn)
        conn.commit()
        conn.row_factory = sqlite3.Row
        rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT {_TYPE_COLS} FROM {TABLE_DEVICE_TYPES} "
                "ORDER BY CASE WHEN parent_code = '' THEN 0 ELSE 1 END, "
                "parent_code, sort_order, id"
            ).fetchall()
        ]
        if with_counts:
            cfg_counts, hist_counts = _reference_counts(conn)
            for r in rows:
                code = str(r.get("code") or "")
                name = str(r.get("name") or "")
                # 兼容尚未迁移的旧英文值：code 与 name 都算引用
                r["config_count"] = int(
                    cfg_counts.get(name, 0) + cfg_counts.get(code, 0)
                )
                r["history_count"] = int(
                    hist_counts.get(name, 0) + hist_counts.get(code, 0)
                )
        return rows
    finally:
        conn.close()


def create_device_type(
    db_path: str,
    parent_code: str = "",
    code: str = "",
    name: str = "",
    sort_order: Any = 100,
) -> dict:
    code = _norm_code(code)
    parent = _norm_code(parent_code)
    name = str(name or "").strip()
    if not name:
        raise ValueError("名称不能为空")
    if len(name) > 30:
        raise ValueError("名称不能超过 30 个字符")
    auto_code = not code
    if not auto_code and not CODE_RE.fullmatch(code):
        raise ValueError("编码需以小写字母开头，仅含小写字母/数字/下划线，最长 40 字符")
    try:
        sort_val = int(sort_order if sort_order not in (None, "") else 100)
    except (TypeError, ValueError):
        sort_val = 100
    conn = open_db(db_path, timeout=30)
    try:
        ensure_device_types(conn)
        ensure_device_type_columns(conn)
        if parent:
            prow = conn.execute(
                f"SELECT parent_code FROM {TABLE_DEVICE_TYPES} WHERE code = ?", (parent,)
            ).fetchone()
            if not prow or str(prow[0] or ""):
                raise ValueError(f"所属大类型不存在：{parent}")
        if auto_code:
            import secrets
            for _ in range(20):
                candidate = "custom_" + secrets.token_hex(4)
                if not conn.execute(
                    f"SELECT 1 FROM {TABLE_DEVICE_TYPES} WHERE code = ?", (candidate,)
                ).fetchone():
                    code = candidate
                    break
            else:
                raise ValueError("自动生成类型编码失败，请重试")
        if conn.execute(
            f"SELECT 1 FROM {TABLE_DEVICE_TYPES} WHERE code = ?", (code,)
        ).fetchone():
            raise ValueError(f"编码已存在：{code}")
        if conn.execute(
            f"SELECT 1 FROM {TABLE_DEVICE_TYPES} WHERE name = ?", (name,)
        ).fetchone():
            raise ValueError(f"名称已存在：{name}")
        now = _now()
        conn.execute(
            f"INSERT INTO {TABLE_DEVICE_TYPES} "
            "(parent_code, code, name, sort_order, builtin, enabled, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 0, 1, ?, ?)",
            (parent, code, name, sort_val, now, now),
        )
        conn.commit()
        return _fetch_type(conn, code)
    finally:
        conn.close()


def update_device_type(db_path: str, code: str, patch: dict) -> dict:
    """修改类型（name / sort_order / enabled；code 与归属不可改）。

    改中文名时联动更新 entity_configs / device_history 中已保存的旧名字，
    保证数据库里两列中文值同步（避免旧记录对不上新名字）。
    """
    code = _norm_code(code)
    if not code:
        raise ValueError("缺少类型编码")
    patch = patch or {}
    conn = open_db(db_path, timeout=30)
    try:
        ensure_device_types(conn)
        ensure_device_type_columns(conn)
        cur = _fetch_type(conn, code)
        if not cur:
            raise ValueError(f"类型不存在：{code}")
        old_name = str(cur.get("name") or "")
        new_name = str(patch.get("name", old_name) or "").strip()
        if not new_name:
            raise ValueError("名称不能为空")
        if len(new_name) > 30:
            raise ValueError("名称不能超过 30 个字符")
        if new_name != old_name:
            dup = conn.execute(
                f"SELECT 1 FROM {TABLE_DEVICE_TYPES} WHERE name = ? AND code <> ?",
                (new_name, code),
            ).fetchone()
            if dup:
                raise ValueError(f"名称已存在：{new_name}")
            for table, col in (
                (TABLE_ENTITY_CONFIGS, "device_type"),
                (TABLE_ENTITY_CONFIGS, "device_subtype"),
                (TABLE_DEVICE_HISTORY, "device_type"),
                (TABLE_DEVICE_HISTORY, "device_subtype"),
            ):
                conn.execute(
                    f"UPDATE {table} SET {col} = ? WHERE {col} IN (?, ?)",
                    (new_name, old_name, code),
                )
        try:
            new_sort = int(
                patch.get("sort_order", cur.get("sort_order"))
                if patch.get("sort_order") not in (None, "")
                else cur.get("sort_order")
            )
        except (TypeError, ValueError):
            new_sort = int(cur.get("sort_order") or 100)
        if "enabled" in patch:
            new_enabled = 1 if str(patch.get("enabled")).strip().lower() in (
                "1", "true", "yes", "on",
            ) else 0
        else:
            new_enabled = int(cur.get("enabled") or 0)
        conn.execute(
            f"UPDATE {TABLE_DEVICE_TYPES} SET name = ?, sort_order = ?, enabled = ?, updated_at = ? "
            "WHERE code = ?",
            (new_name, new_sort, new_enabled, _now(), code),
        )
        conn.commit()
        return _fetch_type(conn, code)
    finally:
        conn.close()


def delete_device_type(db_path: str, code: str) -> dict:
    """删除自定义类型（内置不可删；有子类型或被设备/历史引用时拒绝）。"""
    code = _norm_code(code)
    conn = open_db(db_path, timeout=30)
    try:
        ensure_device_types(conn)
        ensure_device_type_columns(conn)
        cur = _fetch_type(conn, code)
        if not cur:
            raise ValueError(f"类型不存在：{code}")
        if int(cur.get("builtin") or 0):
            raise ValueError("内置类型不可删除，可改名或停用")
        if not str(cur.get("parent_code") or ""):
            child_n = conn.execute(
                f"SELECT COUNT(*) FROM {TABLE_DEVICE_TYPES} WHERE parent_code = ?", (code,)
            ).fetchone()[0]
            if int(child_n or 0) > 0:
                raise ValueError("该大类型下还有小类型，请先删除或调整小类型")
        cfg_counts, hist_counts = _reference_counts(conn)
        name = str(cur.get("name") or "")
        cfg_n = int(cfg_counts.get(name, 0) + cfg_counts.get(code, 0))
        hist_n = int(hist_counts.get(name, 0) + hist_counts.get(code, 0))
        if cfg_n or hist_n:
            raise ValueError(
                f"仍有 {cfg_n} 台设备配置、{hist_n} 条历史记录在使用该类型，不能删除；可改为停用"
            )
        conn.execute(f"DELETE FROM {TABLE_DEVICE_TYPES} WHERE code = ?", (code,))
        conn.commit()
        return {"success": True, "deleted": code}
    finally:
        conn.close()


def validate_device_type_pair(conn: sqlite3.Connection, major: Any, sub: Any) -> tuple[str, str]:
    """校验并规范化 (大类型, 小类型)，返回**中文名称**（存库值）。

    · 空值允许；只填小类型时自动补所属大类型；
    · 入参兼容旧英文 code（自动解析为当前中文名）；
    · 大类型 / 小类型不存在或归属不匹配 → ValueError。
    """
    major_value = str(major or "").strip()
    sub_value = str(sub or "").strip()
    if not major_value and not sub_value:
        return "", ""
    ensure_device_types(conn)
    major_row = sub_row = None
    if major_value:
        major_row = _resolve_type_row(conn, major_value)
        if not major_row:
            raise ValueError(f"大类型不存在：{major_value}")
        if str(major_row[1] or ""):
            raise ValueError(f"「{major_value}」是小类型，请填到大类型字段")
    if sub_value:
        sub_row = _resolve_type_row(conn, sub_value)
        if not sub_row:
            raise ValueError(f"小类型不存在：{sub_value}")
        if not str(sub_row[1] or ""):
            raise ValueError(f"「{sub_value}」是大类型，请填到小类型字段")
        if major_row is None:
            major_row = conn.execute(
                f"SELECT code, parent_code, name FROM {TABLE_DEVICE_TYPES} WHERE code = ?",
                (str(sub_row[1]),),
            ).fetchone()
        elif str(sub_row[1]) != str(major_row[0]):
            raise ValueError("小类型不属于所选大类型")
    return (
        str(major_row[2]) if major_row else "",
        str(sub_row[2]) if sub_row else "",
    )


def backfill_device_types(
    db_path: str,
    mode: str = "missing",
    prefill_config: bool = False,
    preview: bool = False,
) -> dict:
    """按 entity_configs 最新配置回填 device_history 的类型（中文）与图标。

    mode:
      missing = 只补空白（已有值不动）
      all     = 按配置覆盖历史（配置本身为空的设备跳过，避免把历史清空）
    prefill_config=True：先把 entity_configs 中未分类的设备按实体域推导填大类型（中文名）。
    preview=True：在事务中试算后回滚，返回将要更新的数量。
    """
    mode = "all" if str(mode or "").strip().lower() == "all" else "missing"
    conn = open_db(db_path, timeout=30)
    try:
        ensure_device_types(conn)
        ensure_device_type_columns(conn)
        conn.commit()
        out: dict[str, Any] = {
            "success": True,
            "mode": mode,
            "preview": bool(preview),
            "prefill_config": bool(prefill_config),
            "configs_prefilled": 0,
            "configs_total": 0,
            "configs_with_type": 0,
            "history_matched": 0,
            "history_updated": 0,
        }
        if prefill_config:
            code_to_name: dict[str, str] = {}
            for row in conn.execute(
                f"SELECT code, name FROM {TABLE_DEVICE_TYPES} WHERE parent_code = ''"
            ).fetchall():
                code_to_name[str(row[0])] = str(row[1])
            for code, patterns in _DOMAIN_MAJOR_PATTERNS:
                name = code_to_name.get(code, "")
                if not name:
                    continue
                cond = " OR ".join("entity_id LIKE ?" for _ in patterns)
                cur = conn.execute(
                    f"UPDATE {TABLE_ENTITY_CONFIGS} SET device_type = ? "
                    f"WHERE category = 'device' AND COALESCE(device_type, '') = '' "
                    f"AND ({cond})",
                    (name, *patterns),
                )
                out["configs_prefilled"] += max(0, int(cur.rowcount or 0))
        row = conn.execute(
            f"SELECT COUNT(*) FROM {TABLE_ENTITY_CONFIGS} WHERE category = 'device'"
        ).fetchone()
        out["configs_total"] = int(row[0] or 0) if row else 0
        row = conn.execute(
            f"SELECT COUNT(*) FROM {TABLE_ENTITY_CONFIGS} WHERE category = 'device' "
            "AND (COALESCE(device_type, '') <> '' OR COALESCE(device_subtype, '') <> '')"
        ).fetchone()
        out["configs_with_type"] = int(row[0] or 0) if row else 0

        cfgs = conn.execute(
            f"SELECT entity_id, COALESCE(device_type, '') AS device_type, "
            f"COALESCE(device_subtype, '') AS device_subtype, "
            f"COALESCE(device_icon, '') AS device_icon "
            f"FROM {TABLE_ENTITY_CONFIGS} WHERE category = 'device'"
        ).fetchall()
        matched = updated = 0
        for cfg in cfgs:
            eid = str(cfg[0] or "")
            dt = str(cfg[1] or "")
            ds = str(cfg[2] or "")
            di = str(cfg[3] or "")
            if not eid or (not dt and not ds and not di):
                continue
            if mode == "missing":
                cur = conn.execute(
                    f"UPDATE {TABLE_DEVICE_HISTORY} SET "
                    "device_type = CASE WHEN COALESCE(device_type, '') = '' AND ? <> '' "
                    "  THEN ? ELSE device_type END, "
                    "device_subtype = CASE WHEN COALESCE(device_subtype, '') = '' AND ? <> '' "
                    "  THEN ? ELSE device_subtype END, "
                    "device_icon = CASE WHEN COALESCE(device_icon, '') = '' AND ? <> '' "
                    "  THEN ? ELSE device_icon END "
                    "WHERE entity_id = ? AND ("
                    "  (COALESCE(device_type, '') = '' AND ? <> '') OR "
                    "  (COALESCE(device_subtype, '') = '' AND ? <> '') OR "
                    "  (COALESCE(device_icon, '') = '' AND ? <> ''))",
                    (dt, dt, ds, ds, di, di, eid, dt, ds, di),
                )
            else:
                cur = conn.execute(
                    f"UPDATE {TABLE_DEVICE_HISTORY} SET device_type = ?, device_subtype = ?, "
                    "device_icon = CASE WHEN ? <> '' THEN ? ELSE device_icon END "
                    "WHERE entity_id = ? AND (? <> '' OR ? <> '' OR ? <> '')",
                    (dt, ds, di, di, eid, dt, ds, di),
                )
            n = max(0, int(cur.rowcount or 0))
            if n:
                matched += n
                updated += n
        out["history_matched"] = matched
        out["history_updated"] = updated
        if preview:
            conn.rollback()
        else:
            conn.commit()
        return out
    except sqlite3.Error as exc:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return {"success": False, "error": _safe_error(exc)}
    finally:
        conn.close()
