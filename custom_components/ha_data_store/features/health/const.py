"""个人健康模块的常量与内置指标种子。

本模块不 import Home Assistant，可直接被测试脚本引用。
"""
from __future__ import annotations

# 表名统一 ph_ 前缀（personal health）
TABLE_PH_USERS = "ph_users"
TABLE_PH_METRICS = "ph_metrics"
TABLE_PH_METRIC_REFS = "ph_metric_refs"
TABLE_PH_SOURCES = "ph_sources"
TABLE_PH_SAMPLES = "ph_samples"
TABLE_PH_DAILY = "ph_daily"
TABLE_PH_WORKOUTS = "ph_workouts"
TABLE_PH_INGEST_RULES = "ph_ingest_rules"       # 按用户+指标配置的「覆盖上传」规则
TABLE_PH_SAMPLES_ARCHIVE = "ph_samples_archive"  # 覆盖删除前的备份（保留 1 次）

TABLE_PH_ALL = (
    TABLE_PH_USERS,
    TABLE_PH_METRICS,
    TABLE_PH_METRIC_REFS,
    TABLE_PH_SOURCES,
    TABLE_PH_SAMPLES,
    TABLE_PH_DAILY,
    TABLE_PH_WORKOUTS,
    TABLE_PH_INGEST_RULES,
    TABLE_PH_SAMPLES_ARCHIVE,
)

DEFAULT_SOURCE = "shortcut"
COORD_SOURCE = "一生足迹"

# loc_status
LOC_PENDING = ""
LOC_OK = "ok"
LOC_NO_FOOTPRINT = "no_footprint"
LOC_TOO_FAR = "too_far"
LOC_ERROR = "error"

# 日汇总 / 查询类型
QUERY_TYPES = (
    "ph_users", "ph_metrics", "ph_overview", "ph_daily", "ph_series",
    "ph_summary", "ph_latest", "ph_user_sources", "ph_metric_refs", "ph_metric_ref", "ph_ref_check", "ph_ref_summary", "ph_ref_persons", "ph_ref_metrics", "ph_ref_timeline", "ph_ref_series", "ph_ref_abnormal", "ph_ref_latest", "ph_ref_coverage", "ph_ref_rank", "ph_ref_source", "ph_ref_hour", "ph_ref_streaks", "ph_workout_stats", "ph_audit", "ph_calendar", "ph_hourly",
    "ph_weekday", "ph_records", "ph_status", "ph_compare", "ph_rank",
    "ph_sources", "ph_meta", "ph_periods", "ph_geo_summary", "ph_geo_points",
    "ph_city_timeline", "ph_sleep", "ph_workouts",
)

AGG_SUM = "sum"
AGG_AVG = "avg"
AGG_MIN = "min"
AGG_MAX = "max"
AGG_LAST = "last"
AGG_FIRST = "first"
AGG_COUNT = "count"
AGG_DURATION = "duration"
AGG_BOOL_SUM = "bool_sum"

AGG_POLICY_SUM = "sum"
AGG_POLICY_MAX_SOURCE = "max_source"
AGG_POLICY_PRIORITY = "priority"
AGG_POLICY_AVG = "avg"
AGG_POLICY_LAST = "last"
AGG_POLICY_MERGE = "merge"
AGG_POLICY_NONE = "none"


def _m(
    metric_key: str,
    title: str,
    category: str,
    unit: str,
    agg: str,
    policy: str,
    *,
    value_type: str = "num",
    day_rule: str = "start",
    loc_rule: str = "start",
    decimals: int = 0,
    icon: str = "mdi:heart-pulse",
    color: str = "",
    aliases: str = "",
    card_enabled: int = 1,
    sort_order: int = 100,
    enabled: int = 1,
    derived: int = 0,
    derived_formula: str = "",
    remark: str = "",
) -> dict:
    return {
        "metric_key": metric_key,
        "title": title,
        "category": category,
        "unit": unit,
        "value_type": value_type,
        "agg": agg,
        "agg_policy": policy,
        "day_rule": day_rule,
        "loc_rule": loc_rule,
        "decimals": decimals,
        "icon": icon,
        "color": color,
        "aliases": aliases,
        "card_enabled": card_enabled,
        "sort_order": sort_order,
        "enabled": enabled,
        "derived": derived,
        "derived_formula": derived_formula,
        "builtin": 1,
        "remark": remark,
    }


# P0 核心 + P1 有用 + P2 可选（P2 默认 card_enabled=0）
BUILTIN_METRICS: tuple[dict, ...] = (
    _m("steps", "步数", "activity", "count", AGG_SUM, AGG_POLICY_MAX_SOURCE,
       icon="mdi:walk", color="#4CAF50", aliases="步数,步数计数,steps,step_count,stepcount",
       sort_order=10, remark="P0；多设备时取单源最大值"),
    _m("distance", "步行+跑步距离", "activity", "km", AGG_SUM, AGG_POLICY_MAX_SOURCE,
       decimals=2, icon="mdi:map-marker-distance", color="#2196F3",
       aliases="距离,步行距离,跑步距离,distance,distance_walking_running", sort_order=20),
    _m("flights", "爬楼层数", "activity", "count", AGG_SUM, AGG_POLICY_MAX_SOURCE,
       icon="mdi:stairs", color="#795548", aliases="爬楼,爬楼层数,flights,flights_climbed",
       sort_order=30),
    _m("active_energy", "活动能量", "activity", "kcal", AGG_SUM, AGG_POLICY_SUM,
       decimals=1, icon="mdi:fire", color="#FF5722",
       aliases="活动能量,活动热量,active_energy,activeenergyburned", sort_order=40),
    _m("basal_energy", "基础能量", "activity", "kcal", AGG_SUM, AGG_POLICY_SUM,
       decimals=1, icon="mdi:fire-circle", color="#FF9800",
       aliases="基础能量,静息能量,basal_energy,basalenergyburned", sort_order=50),
    _m("exercise_minutes", "锻炼分钟", "activity", "min", AGG_SUM, AGG_POLICY_SUM,
       icon="mdi:run", color="#009688", aliases="锻炼分钟,锻炼时间,exercise,exercise_time",
       sort_order=60),
    _m("stand_minutes", "站立分钟", "activity", "min", AGG_SUM, AGG_POLICY_SUM,
       icon="mdi:human-handsup", color="#03A9F4",
       aliases="站立分钟,站立时间,stand,stand_time", sort_order=70),
    _m("heart_rate", "心率", "vitals", "bpm", AGG_AVG, AGG_POLICY_AVG,
       icon="mdi:heart-pulse", color="#E91E63",
       aliases="心率,heart_rate,heartrate", sort_order=100),
    _m("resting_hr", "静息心率", "vitals", "bpm", AGG_AVG, AGG_POLICY_AVG,
       icon="mdi:heart-outline", color="#F06292",
       aliases="静息心率,resting_hr,resting_heart_rate", sort_order=110),
    _m("hrv", "心率变异性", "vitals", "ms", AGG_AVG, AGG_POLICY_AVG, decimals=1,
       icon="mdi:heart-flash", color="#9C27B0",
       aliases="心率变异性,hrv,hrv_sdnn,sdnn", sort_order=120),
    _m("respiratory_rate", "呼吸频率", "vitals", "次/分", AGG_AVG, AGG_POLICY_AVG,
       decimals=1, icon="mdi:lungs", color="#00BCD4",
       aliases="呼吸频率,呼吸率,respiratory_rate,respiratoryrate", sort_order=130),
    _m("sleep", "睡眠", "sleep", "min", AGG_DURATION, AGG_POLICY_MERGE,
       value_type="text", day_rule="end", loc_rule="mid",
       icon="mdi:sleep", color="#3F51B5",
       aliases="睡眠,睡眠阶段,睡眠分析,sleep,sleep_stage,sleepanalysis", sort_order=200,
       remark="区间；in_bed/asleep/core/deep/rem/awake"),
    _m("weight", "体重", "body", "kg", AGG_LAST, AGG_POLICY_LAST, decimals=1,
       icon="mdi:scale-bathroom", color="#607D8B",
       aliases="体重,body_mass,bodymass,weight", sort_order=300),
    _m("body_fat", "体脂率", "body", "%", AGG_LAST, AGG_POLICY_LAST, decimals=1,
       icon="mdi:percent", color="#FF7043",
       aliases="体脂率,体脂,body_fat,body_fat_percentage,bodyfatpercentage", sort_order=310),
    _m("height", "身高", "body", "cm", AGG_LAST, AGG_POLICY_LAST, decimals=1,
       icon="mdi:human-male-height", color="#8BC34A",
       aliases="身高,height", sort_order=320),
    _m("bp_systolic", "收缩压", "body", "mmHg", AGG_LAST, AGG_POLICY_LAST,
       icon="mdi:water", color="#F44336",
       aliases="收缩压,高压,systolic,bp_systolic,blood_pressure_systolic", sort_order=330),
    _m("bp_diastolic", "舒张压", "body", "mmHg", AGG_LAST, AGG_POLICY_LAST,
       icon="mdi:water-outline", color="#2196F3",
       aliases="舒张压,低压,diastolic,bp_diastolic,blood_pressure_diastolic", sort_order=340),
    _m("vo2max", "最大摄氧量", "vitals", "mL/min·kg", AGG_LAST, AGG_POLICY_LAST,
       decimals=1, icon="mdi:lung", color="#673AB7",
       aliases="最大摄氧量,vo2max,vo2_max", sort_order=150),

    # P1
    _m("walking_speed", "步行速度", "activity", "km/h", AGG_AVG, AGG_POLICY_AVG,
       decimals=2, icon="mdi:walk", color="#009688",
       aliases="步行速度,walking_speed,walkingspeed", card_enabled=0, sort_order=400),
    _m("step_length", "步长", "activity", "cm", AGG_AVG, AGG_POLICY_AVG,
       decimals=1, icon="mdi:ruler", color="#009688",
       aliases="步长,walking_step_length,step_length,steplength", card_enabled=0, sort_order=410),
    _m("double_support", "双支撑占比", "activity", "%", AGG_AVG, AGG_POLICY_AVG,
       decimals=1, icon="mdi:walk", color="#009688",
       aliases="双支撑,双支撑占比,walking_double_support,double_support",
       card_enabled=0, sort_order=420),
    _m("walking_asymmetry", "步行不对称", "activity", "%", AGG_AVG, AGG_POLICY_AVG,
       decimals=1, icon="mdi:walk", color="#009688",
       aliases="步行不对称,walking_asymmetry,walkingasymmetry", card_enabled=0, sort_order=430),
    _m("walking_steadiness", "步行稳定性", "activity", "%", AGG_AVG, AGG_POLICY_AVG,
       decimals=1, icon="mdi:walk", color="#009688",
       aliases="步行稳定性,walking_steadiness,walkingsteadiness", card_enabled=0, sort_order=440),
    _m("walking_hr_avg", "步行心率", "vitals", "bpm", AGG_AVG, AGG_POLICY_AVG,
       icon="mdi:heart-pulse", color="#E91E63",
       aliases="步行心率,walking_hr_avg,walkingheartrateaverage", card_enabled=0, sort_order=450),
    _m("lean_mass", "去脂体重", "body", "kg", AGG_LAST, AGG_POLICY_LAST, decimals=1,
       icon="mdi:scale-bathroom", color="#607D8B",
       aliases="去脂体重,瘦体重,lean_mass,leanbodymass", card_enabled=0, sort_order=460),
    _m("mindful", "正念", "lifestyle", "min", AGG_DURATION, AGG_POLICY_SUM,
       icon="mdi:meditation", color="#9C27B0",
       aliases="正念,正念分钟,mindful,mindful_session,mindfulsession",
       card_enabled=0, sort_order=500),
    _m("handwashing", "洗手", "lifestyle", "min", AGG_DURATION, AGG_POLICY_SUM,
       decimals=1, icon="mdi:hand-wash", color="#00BCD4",
       aliases="洗手,handwashing,handwashingevent", card_enabled=0, sort_order=510),

    # P2 可选
    _m("env_audio", "环境音量", "audio", "dB", AGG_AVG, AGG_POLICY_AVG, decimals=1,
       icon="mdi:volume-high", color="#607D8B",
       aliases="环境音量,env_audio,environmental_audio_exposure",
       card_enabled=0, sort_order=600),
    _m("headphone_audio", "耳机音量", "audio", "dB", AGG_AVG, AGG_POLICY_AVG, decimals=1,
       icon="mdi:headphones", color="#607D8B",
       aliases="耳机音量,headphone_audio,headphone_audio_exposure",
       card_enabled=0, sort_order=610),

    # ---- 2026-12 新增：体征 / 体检 / 体成分 / 饮食 ----
    _m("body_temperature", "体温", "vitals", "℃", AGG_AVG, AGG_POLICY_AVG, decimals=1,
       icon="mdi:thermometer", color="#FF7043",
       aliases="体温,body_temperature,temperature,bodytemp", sort_order=140,
       remark="腋温口径"),
    _m("blood_oxygen", "血氧", "vitals", "%", AGG_AVG, AGG_POLICY_AVG,
       icon="mdi:water-percent", color="#29B6F6",
       aliases="血氧,血氧饱和度,blood_oxygen,spo2,oxygen_saturation", sort_order=141),
    _m("blood_glucose", "空腹血糖", "vitals", "mmol/L", AGG_AVG, AGG_POLICY_AVG, decimals=1,
       icon="mdi:water-outline", color="#7E57C2",
       aliases="血糖,空腹血糖,blood_glucose,glucose,fasting_glucose", sort_order=142,
       remark="空腹 8–12h"),
    _m("blood_glucose_post", "餐后2h血糖", "vitals", "mmol/L", AGG_AVG, AGG_POLICY_AVG, decimals=1,
       icon="mdi:water", color="#9575CD",
       aliases="餐后血糖,餐后2h血糖,blood_glucose_post,postprandial_glucose", sort_order=143),
    _m("waist", "腰围", "body", "cm", AGG_LAST, AGG_POLICY_LAST, decimals=1,
       icon="mdi:human-male-height", color="#8D6E63",
       aliases="腰围,waist,waist_circumference", sort_order=350),
    _m("hip", "臀围", "body", "cm", AGG_LAST, AGG_POLICY_LAST, decimals=1,
       icon="mdi:human-female", color="#A1887F",
       aliases="臀围,hip,hip_circumference", card_enabled=0, sort_order=351),
    _m("bmi", "BMI", "body", "", AGG_LAST, AGG_POLICY_LAST, decimals=1,
       icon="mdi:scale-bathroom", color="#607D8B",
       aliases="bmi,体质指数,body_mass_index", sort_order=352,
       derived=1, derived_formula="bmi", remark="由身高+体重计算，不允许上报"),
    _m("pulse_pressure", "脉压", "body", "mmHg", AGG_LAST, AGG_POLICY_LAST,
       icon="mdi:water-pulse", color="#EF5350",
       aliases="脉压,pulse_pressure", card_enabled=0, sort_order=353,
       derived=1, derived_formula="pulse_pressure"),
    _m("waist_hip_ratio", "腰臀比", "body", "", AGG_LAST, AGG_POLICY_LAST, decimals=2,
       icon="mdi:human", color="#8D6E63",
       aliases="腰臀比,waist_hip_ratio,whr", card_enabled=0, sort_order=354,
       derived=1, derived_formula="waist_hip"),
    _m("body_water", "体水分", "body", "%", AGG_LAST, AGG_POLICY_LAST, decimals=1,
       icon="mdi:water", color="#4FC3F7",
       aliases="体水分,body_water,water_percentage", card_enabled=0, sort_order=360),
    _m("muscle_mass", "肌肉量", "body", "kg", AGG_LAST, AGG_POLICY_LAST, decimals=1,
       icon="mdi:arm-flex", color="#FF8A65",
       aliases="肌肉量,muscle_mass,skeletal_muscle_mass", card_enabled=0, sort_order=361),
    _m("bone_mass", "骨量", "body", "kg", AGG_LAST, AGG_POLICY_LAST, decimals=2,
       icon="mdi:bone", color="#BCAAA4",
       aliases="骨量,bone_mass", card_enabled=0, sort_order=362),
    _m("visceral_fat", "内脏脂肪等级", "body", "级", AGG_LAST, AGG_POLICY_LAST,
       icon="mdi:stomach", color="#FF7043",
       aliases="内脏脂肪,内脏脂肪等级,visceral_fat,visceral_fat_level", card_enabled=0, sort_order=363),
    _m("dietary_water", "饮水量", "lifestyle", "ml", AGG_SUM, AGG_POLICY_SUM,
       icon="mdi:cup-water", color="#29B6F6",
       aliases="饮水,饮水量,喝水,dietary_water,water_intake", card_enabled=0, sort_order=520),
    _m("caffeine", "咖啡因", "lifestyle", "mg", AGG_SUM, AGG_POLICY_SUM,
       icon="mdi:coffee", color="#795548",
       aliases="咖啡因,caffeine", card_enabled=0, sort_order=521),
    _m("fiber", "膳食纤维", "lifestyle", "g", AGG_SUM, AGG_POLICY_SUM, decimals=1,
       icon="mdi:leaf", color="#66BB6A",
       aliases="膳食纤维,纤维,fiber,dietary_fiber", card_enabled=0, sort_order=522),
    _m("protein", "蛋白质", "lifestyle", "g", AGG_SUM, AGG_POLICY_SUM, decimals=1,
       icon="mdi:food-steak", color="#EF5350",
       aliases="蛋白质,protein,dietary_protein", card_enabled=0, sort_order=523),
    _m("carbohydrates", "碳水", "lifestyle", "g", AGG_SUM, AGG_POLICY_SUM, decimals=1,
       icon="mdi:bread-slice", color="#FFB300",
       aliases="碳水,碳水化合物,carbohydrates,carbs", card_enabled=0, sort_order=524),
    _m("fat", "脂肪", "lifestyle", "g", AGG_SUM, AGG_POLICY_SUM, decimals=1,
       icon="mdi:food-drumstick", color="#FFA726",
       aliases="脂肪,fat,dietary_fat", card_enabled=0, sort_order=525),
    _m("sodium", "钠", "lifestyle", "mg", AGG_SUM, AGG_POLICY_SUM,
       icon="mdi:shaker", color="#90A4AE",
       aliases="钠,sodium,dietary_sodium", card_enabled=0, sort_order=526),
)

# ---------------------------------------------------------------------------
# 指标正常范围（成人通用；gender/lifestage 为 '*' 表示兜底）
#
# 字段语义：
#   ref_low/ref_high   = 正常区间（低含高不含）
#   warn_low/warn_high = 异常阈值；正常区间与异常阈值之间为「临界」警戒带
#   ref_scope          = sample（单值/均值）| per_day（按天累计才有意义）
#
# 儿童/老人只写与成人不同的覆盖行（P4），这里先给成人基准。
# 血压按诊室口径：正常 <120/80，临界 120–139/80–89，偏高 ≥140/90，偏低 <90/60。
# ---------------------------------------------------------------------------
def _ref(kind, low=None, high=None, warn_low=None, warn_high=None,
         scope="sample", note=""):
    return {
        "ref_kind": kind,
        "ref_low": low,
        "ref_high": high,
        "warn_low": warn_low,
        "warn_high": warn_high,
        "ref_scope": scope,
        "ref_note": note,
    }


DEFAULT_METRIC_REFS: dict[str, dict] = {
    "bp_systolic": _ref("range", 90, 119, 90, 139, note="正常 90–119 mmHg，临界 120–139，偏高 ≥140"),
    "bp_diastolic": _ref("range", 60, 79, 60, 89, note="正常 60–79 mmHg，临界 80–89，偏高 ≥90"),
    "heart_rate": _ref("range", 60, 100, 55, 110, note="正常 60–100 bpm"),
    "resting_hr": _ref("range", 50, 90, 45, 100, note="正常 50–90 bpm"),
    "hrv": _ref("min", 20, None, 15, None, note="建议 ≥20 ms（个体差异大）"),
    "respiratory_rate": _ref("range", 12, 20, 10, 24, note="正常 12–20 次/分"),
    "sleep": _ref("range", 420, 540, 360, 600, scope="per_day", note="建议 7–9 小时/晚"),
    "steps": _ref("min", 8000, None, 7200, None, scope="per_day", note="目标 ≥8000 步/日"),
    "exercise_minutes": _ref("min", 30, None, 20, None, scope="per_day", note="目标 ≥30 分钟/日"),
    "stand_minutes": _ref("min", 60, None, 40, None, scope="per_day", note="目标 ≥60 分钟/日"),
    "active_energy": _ref("min", 300, None, 200, None, scope="per_day", note="目标 ≥300 kcal/日"),
    "weight": _ref("bmi", 18.5, 23.9, 17.0, 27.9, note="按 BMI 判定：18.5–23.9 正常"),
    "body_fat": _ref("range", 10, 28, 8, 32, note="正常 10–28%"),
    # 新增指标
    "body_temperature": _ref("range", 36.0, 37.2, 35.5, 37.7, note="腋温 36.0–37.2 ℃"),
    "blood_oxygen": _ref("range", 95, 100, 93, None, note="正常 95–100%"),
    "blood_glucose": _ref("range", 3.9, 6.1, 3.3, 7.0, note="空腹 3.9–6.1 mmol/L"),
    "blood_glucose_post": _ref("range", 3.9, 7.8, 3.3, 11.1, note="餐后2h <7.8 mmol/L"),
    "waist": _ref("max", None, 90, None, 95, note="男性 <90 cm（女性 <85）"),
    "bmi": _ref("range", 18.5, 23.9, 17.0, 27.9, note="BMI 18.5–23.9"),
    "pulse_pressure": _ref("range", 30, 50, 25, 60, note="脉压 30–50 mmHg"),
    "waist_hip_ratio": _ref("max", None, 0.9, None, 0.95, note="男性 <0.90（女性 <0.85）"),
    "body_water": _ref("range", 50, 65, 45, 70, note="体水分 50–65%"),
    "visceral_fat": _ref("range", 1, 9, None, 12, note="内脏脂肪等级 1–9"),
    "dietary_water": _ref("min", 1500, None, 1200, None, scope="per_day", note="目标 ≥1500 ml/日"),
    "caffeine": _ref("max", None, 400, None, 500, scope="per_day", note="≤400 mg/日"),
    "fiber": _ref("min", 25, None, 20, None, scope="per_day", note="目标 ≥25 g/日"),
    "sodium": _ref("max", None, 2000, None, 2400, scope="per_day", note="≤2000 mg/日"),
}

# 儿童 / 老人 / 性别覆盖：只写与成人不同的组合，其余继承 DEFAULT_METRIC_REFS
# key = (metric_key, gender, lifestage)；空白组合走 '*' 兜底。
DEFAULT_PROFILE_REFS: dict[tuple[str, str, str], dict] = {
    # 儿童：学龄期近似（6–12 岁）
    ("heart_rate", "*", "child"): _ref("range", 70, 120, 65, 130, note="儿童（学龄期）70–120 bpm"),
    ("resting_hr", "*", "child"): _ref("range", 70, 110, 65, 120, note="儿童（学龄期）70–110 bpm"),
    ("respiratory_rate", "*", "child"): _ref("range", 18, 30, 16, 34, note="儿童（学龄期）18–30 次/分"),
    ("sleep", "*", "child"): _ref("range", 540, 720, 480, 780, scope="per_day", note="儿童 9–12 小时/晚"),
    ("steps", "*", "child"): _ref("min", 10000, None, 8000, None, scope="per_day", note="儿童目标 ≥10000 步/日"),
    ("exercise_minutes", "*", "child"): _ref("min", 60, None, 40, None, scope="per_day", note="儿童目标 ≥60 分钟/日"),
    ("dietary_water", "*", "child"): _ref("min", 1200, None, 1000, None, scope="per_day", note="儿童 ≥1200 ml/日"),
    ("sodium", "*", "child"): _ref("max", None, 1500, None, 1800, scope="per_day", note="儿童 ≤1500 mg/日"),
    ("bp_systolic", "boy", "child"): _ref("range", 90, 110, 90, 120, note="男孩（学龄期）90–110，临界至 120"),
    ("bp_systolic", "girl", "child"): _ref("range", 88, 108, 88, 118, note="女孩（学龄期）88–108，临界至 118"),
    ("bp_diastolic", "boy", "child"): _ref("range", 60, 75, 60, 80, note="男孩（学龄期）60–75，临界至 80"),
    ("bp_diastolic", "girl", "child"): _ref("range", 58, 73, 58, 78, note="女孩（学龄期）58–73，临界至 78"),
    # 老人：65+，血压按诊室目标 <140/90（80+ 可按 150/90 放宽）
    ("bp_systolic", "*", "elder"): _ref("range", 90, 139, 90, 149, note="老人 90–139，临界 140–149"),
    ("bp_diastolic", "*", "elder"): _ref("range", 60, 89, 60, 94, note="老人 60–89，临界 90–94"),
    ("heart_rate", "*", "elder"): _ref("range", 55, 90, 50, 100, note="老人 55–90 bpm"),
    ("sleep", "*", "elder"): _ref("range", 420, 480, 360, 540, scope="per_day", note="老人 7–8 小时/晚"),
    ("steps", "*", "elder"): _ref("min", 6000, None, 5000, None, scope="per_day", note="老人目标 ≥6000 步/日"),
    ("bmi", "*", "elder"): _ref("range", 20.0, 26.9, 18.5, 28.0, note="老人 BMI 20.0–26.9"),
    ("body_temperature", "*", "elder"): _ref("range", 35.8, 37.2, 35.5, 37.5, note="老人腋温 35.8–37.2 ℃"),
    # 腰围 / 腰臀比：性别差异
    ("waist", "boy", "adult"): _ref("max", None, 90, None, 95, note="男性 <90 cm"),
    ("waist", "girl", "adult"): _ref("max", None, 85, None, 90, note="女性 <85 cm"),
    ("waist", "boy", "elder"): _ref("max", None, 90, None, 95, note="男性 <90 cm"),
    ("waist", "girl", "elder"): _ref("max", None, 85, None, 90, note="女性 <85 cm"),
    ("waist_hip_ratio", "boy", "*"): _ref("max", None, 0.9, None, 0.95, note="男性 <0.90"),
    ("waist_hip_ratio", "girl", "*"): _ref("max", None, 0.85, None, 0.9, note="女性 <0.85"),
}


# ---------------------------------------------------------------------------
# 年龄段阈值（age_min <= age_years < age_max；0/999 为全年龄兜底）
# 出生日期已必填，解析时优先按年龄命中；没有生日的老用户才退回 lifestage。
# 儿童 BMI/体重暂不判状态（ref_kind=''），避免用成人 BMI 误判。
# ---------------------------------------------------------------------------
def _age_ref(metric_key, gender, age_min, age_max, kind, low=None, high=None,
             warn_low=None, warn_high=None, scope="sample", note=""):
    d = _ref(kind, low, high, warn_low, warn_high, scope, note)
    d.update({
        "metric_key": metric_key, "gender": gender or "*",
        "age_min": age_min, "age_max": age_max,
    })
    return d


DEFAULT_AGE_REFS: list[dict] = [
    # 血压（诊室口径，儿童为学龄期近似）
    _age_ref("bp_systolic", "*", 0, 3, "range", 80, 110, 80, 120, note="婴幼儿 80–110，临界至 120"),
    _age_ref("bp_systolic", "*", 3, 6, "range", 85, 110, 85, 120, note="学龄前 85–110，临界至 120"),
    _age_ref("bp_systolic", "boy", 6, 13, "range", 90, 110, 90, 120, note="男孩 6–12 岁 90–110，临界至 120"),
    _age_ref("bp_systolic", "girl", 6, 13, "range", 88, 108, 88, 118, note="女孩 6–12 岁 88–108，临界至 118"),
    _age_ref("bp_systolic", "*", 6, 13, "range", 89, 109, 89, 119, note="6–12 岁 89–109，临界至 119（未填性别）"),
    _age_ref("bp_systolic", "boy", 13, 18, "range", 90, 120, 90, 130, note="男孩 13–17 岁 90–120，临界至 130"),
    _age_ref("bp_systolic", "girl", 13, 18, "range", 88, 118, 88, 128, note="女孩 13–17 岁 88–118，临界至 128"),
    _age_ref("bp_systolic", "*", 13, 18, "range", 89, 119, 89, 129, note="13–17 岁 89–119，临界至 129（未填性别）"),
    _age_ref("bp_systolic", "*", 18, 40, "range", 90, 119, 90, 139, note="成人 90–119，临界 120–139"),
    _age_ref("bp_systolic", "*", 40, 65, "range", 90, 129, 90, 139, note="中年 90–129，临界 130–139"),
    _age_ref("bp_systolic", "*", 65, 80, "range", 90, 139, 90, 149, note="65–79 岁 90–139，临界 140–149"),
    _age_ref("bp_systolic", "*", 80, 121, "range", 90, 149, 90, 159, note="80+ 90–149，临界 150–159"),
    _age_ref("bp_diastolic", "*", 0, 3, "range", 50, 70, 50, 75, note="婴幼儿 50–70"),
    _age_ref("bp_diastolic", "*", 3, 6, "range", 50, 75, 50, 80, note="学龄前 50–75"),
    _age_ref("bp_diastolic", "boy", 6, 13, "range", 60, 75, 60, 80, note="男孩 6–12 岁 60–75"),
    _age_ref("bp_diastolic", "girl", 6, 13, "range", 58, 73, 58, 78, note="女孩 6–12 岁 58–73"),
    _age_ref("bp_diastolic", "*", 6, 13, "range", 59, 74, 59, 79, note="6–12 岁 59–74（未填性别）"),
    _age_ref("bp_diastolic", "boy", 13, 18, "range", 60, 80, 60, 85, note="男孩 13–17 岁 60–80"),
    _age_ref("bp_diastolic", "girl", 13, 18, "range", 58, 78, 58, 83, note="女孩 13–17 岁 58–78"),
    _age_ref("bp_diastolic", "*", 13, 18, "range", 59, 79, 59, 84, note="13–17 岁 59–79（未填性别）"),
    _age_ref("bp_diastolic", "*", 18, 40, "range", 60, 79, 60, 89, note="成人 60–79，临界 80–89"),
    _age_ref("bp_diastolic", "*", 40, 65, "range", 60, 84, 60, 89, note="中年 60–84，临界 85–89"),
    _age_ref("bp_diastolic", "*", 65, 80, "range", 60, 89, 60, 94, note="65–79 岁 60–89，临界 90–94"),
    _age_ref("bp_diastolic", "*", 80, 121, "range", 60, 94, 60, 99, note="80+ 60–94，临界 95–99"),
    # 心率 / 静息心率
    _age_ref("heart_rate", "*", 0, 3, "range", 100, 160, 90, 170, note="婴幼儿 100–160 bpm"),
    _age_ref("heart_rate", "*", 3, 6, "range", 80, 140, 75, 150, note="学龄前 80–140 bpm"),
    _age_ref("heart_rate", "*", 6, 13, "range", 70, 120, 65, 130, note="学龄期 70–120 bpm"),
    _age_ref("heart_rate", "*", 13, 18, "range", 60, 100, 55, 110, note="青少年 60–100 bpm"),
    _age_ref("heart_rate", "*", 18, 65, "range", 60, 100, 55, 110, note="成人 60–100 bpm"),
    _age_ref("heart_rate", "*", 65, 80, "range", 55, 90, 50, 100, note="65–79 岁 55–90 bpm"),
    _age_ref("heart_rate", "*", 80, 121, "range", 55, 90, 50, 100, note="80+ 55–90 bpm"),
    _age_ref("resting_hr", "*", 0, 3, "range", 80, 130, 75, 140, note="婴幼儿 80–130 bpm"),
    _age_ref("resting_hr", "*", 3, 6, "range", 70, 110, 65, 120, note="学龄前 70–110 bpm"),
    _age_ref("resting_hr", "*", 6, 13, "range", 60, 100, 55, 110, note="学龄期 60–100 bpm"),
    _age_ref("resting_hr", "*", 13, 18, "range", 55, 90, 50, 100, note="青少年 55–90 bpm"),
    _age_ref("resting_hr", "*", 18, 65, "range", 50, 90, 45, 100, note="成人 50–90 bpm"),
    _age_ref("resting_hr", "*", 65, 80, "range", 50, 90, 45, 100, note="65–79 岁 50–90 bpm"),
    _age_ref("resting_hr", "*", 80, 121, "range", 50, 90, 45, 100, note="80+ 50–90 bpm"),
    # 呼吸频率
    _age_ref("respiratory_rate", "*", 0, 3, "range", 24, 40, 20, 45, note="婴幼儿 24–40 次/分"),
    _age_ref("respiratory_rate", "*", 3, 6, "range", 20, 30, 18, 34, note="学龄前 20–30 次/分"),
    _age_ref("respiratory_rate", "*", 6, 13, "range", 18, 30, 16, 34, note="学龄期 18–30 次/分"),
    _age_ref("respiratory_rate", "*", 13, 18, "range", 12, 20, 10, 24, note="青少年 12–20 次/分"),
    _age_ref("respiratory_rate", "*", 18, 65, "range", 12, 20, 10, 24, note="成人 12–20 次/分"),
    _age_ref("respiratory_rate", "*", 65, 121, "range", 12, 20, 10, 24, note="老人 12–20 次/分"),
    # 睡眠（分钟/天）
    _age_ref("sleep", "*", 0, 3, "range", 660, 960, 600, 1020, scope="per_day", note="婴幼儿 11–16 小时"),
    _age_ref("sleep", "*", 3, 6, "range", 600, 780, 540, 840, scope="per_day", note="学龄前 10–13 小时"),
    _age_ref("sleep", "*", 6, 13, "range", 540, 720, 480, 780, scope="per_day", note="学龄期 9–12 小时"),
    _age_ref("sleep", "*", 13, 18, "range", 480, 600, 420, 660, scope="per_day", note="青少年 8–10 小时"),
    _age_ref("sleep", "*", 18, 40, "range", 420, 540, 360, 600, scope="per_day", note="成人 7–9 小时"),
    _age_ref("sleep", "*", 40, 65, "range", 420, 540, 360, 600, scope="per_day", note="中年 7–9 小时"),
    _age_ref("sleep", "*", 65, 80, "range", 420, 480, 360, 540, scope="per_day", note="65–79 岁 7–8 小时"),
    _age_ref("sleep", "*", 80, 121, "range", 420, 480, 360, 540, scope="per_day", note="80+ 7–8 小时"),
    # 步数
    _age_ref("steps", "*", 3, 6, "min", 6000, None, 5000, None, scope="per_day", note="学龄前 ≥6000 步/日"),
    _age_ref("steps", "*", 6, 13, "min", 10000, None, 8000, None, scope="per_day", note="学龄期 ≥10000 步/日"),
    _age_ref("steps", "*", 13, 18, "min", 10000, None, 8000, None, scope="per_day", note="青少年 ≥10000 步/日"),
    _age_ref("steps", "*", 18, 65, "min", 8000, None, 7200, None, scope="per_day", note="成人 ≥8000 步/日"),
    _age_ref("steps", "*", 65, 80, "min", 6000, None, 5000, None, scope="per_day", note="65–79 岁 ≥6000 步/日"),
    _age_ref("steps", "*", 80, 121, "min", 4000, None, 3000, None, scope="per_day", note="80+ ≥4000 步/日"),
    # 锻炼 / 饮水 / 钠
    _age_ref("exercise_minutes", "*", 3, 18, "min", 60, None, 40, None, scope="per_day", note="儿童青少年 ≥60 分钟/日"),
    _age_ref("exercise_minutes", "*", 18, 65, "min", 30, None, 20, None, scope="per_day", note="成人 ≥30 分钟/日"),
    _age_ref("exercise_minutes", "*", 65, 121, "min", 20, None, 10, None, scope="per_day", note="老人 ≥20 分钟/日"),
    _age_ref("dietary_water", "*", 0, 3, "min", 900, None, 700, None, scope="per_day", note="幼儿 ≥900 ml/日"),
    _age_ref("dietary_water", "*", 3, 13, "min", 1200, None, 1000, None, scope="per_day", note="儿童 ≥1200 ml/日"),
    _age_ref("dietary_water", "*", 13, 18, "min", 1500, None, 1200, None, scope="per_day", note="青少年 ≥1500 ml/日"),
    _age_ref("dietary_water", "*", 18, 65, "min", 1500, None, 1200, None, scope="per_day", note="成人 ≥1500 ml/日"),
    _age_ref("dietary_water", "*", 65, 121, "min", 1500, None, 1200, scope="per_day", note="老人 ≥1500 ml/日"),
    _age_ref("sodium", "*", 0, 3, "max", None, 1000, None, 1200, scope="per_day", note="幼儿 ≤1000 mg/日"),
    _age_ref("sodium", "*", 3, 18, "max", None, 1500, None, 1800, scope="per_day", note="儿童 ≤1500 mg/日"),
    _age_ref("sodium", "*", 18, 121, "max", None, 2000, None, 2400, scope="per_day", note="成人 ≤2000 mg/日"),
    # BMI / 体重
    _age_ref("bmi", "*", 0, 18, "", None, None, None, None, note="儿童/青少年需生长百分位，暂不判状态"),
    _age_ref("bmi", "*", 18, 40, "range", 18.5, 23.9, 17.0, 27.9, note="成人 BMI 18.5–23.9"),
    _age_ref("bmi", "*", 40, 65, "range", 18.5, 23.9, 17.0, 27.9, note="中年 BMI 18.5–23.9"),
    _age_ref("bmi", "*", 65, 80, "range", 20.0, 26.9, 18.5, 28.0, note="65–79 岁 BMI 20.0–26.9"),
    _age_ref("bmi", "*", 80, 121, "range", 20.0, 26.9, 18.5, 28.0, note="80+ BMI 20.0–26.9"),
    _age_ref("weight", "*", 0, 18, "", None, None, None, None, note="儿童/青少年需生长百分位，暂不判状态"),
    _age_ref("weight", "*", 18, 40, "bmi", 18.5, 23.9, 17.0, 27.9, note="按 BMI：18.5–23.9"),
    _age_ref("weight", "*", 40, 65, "bmi", 18.5, 23.9, 17.0, 27.9, note="按 BMI：18.5–23.9"),
    _age_ref("weight", "*", 65, 80, "bmi", 20.0, 26.9, 18.5, 28.0, note="按 BMI：65–79 岁 20.0–26.9"),
    _age_ref("weight", "*", 80, 121, "bmi", 20.0, 26.9, 18.5, 28.0, note="按 BMI：80+ 20.0–26.9"),
    # 腰围（性别）
    _age_ref("waist", "boy", 18, 65, "max", None, 90, None, 95, note="男性 <90 cm"),
    _age_ref("waist", "girl", 18, 65, "max", None, 85, None, 90, note="女性 <85 cm"),
    _age_ref("waist", "boy", 65, 121, "max", None, 90, None, 95, note="男性 <90 cm"),
    _age_ref("waist", "girl", 65, 121, "max", None, 85, None, 90, note="女性 <85 cm"),
    # 体温（老人）
    _age_ref("body_temperature", "*", 65, 121, "range", 35.8, 37.2, 35.5, 37.5, note="老人腋温 35.8–37.2 ℃"),
]

# 指标别名索引在 store 里构建
__all__ = [
    "TABLE_PH_USERS", "TABLE_PH_METRICS", "TABLE_PH_METRIC_REFS", "TABLE_PH_SOURCES",
    "TABLE_PH_SAMPLES", "TABLE_PH_DAILY", "TABLE_PH_WORKOUTS",
    "TABLE_PH_INGEST_RULES", "TABLE_PH_SAMPLES_ARCHIVE", "TABLE_PH_ALL",
    "DEFAULT_SOURCE", "COORD_SOURCE", "LOC_PENDING", "LOC_OK",
    "LOC_NO_FOOTPRINT", "LOC_TOO_FAR", "LOC_ERROR",
    "QUERY_TYPES", "BUILTIN_METRICS", "DEFAULT_METRIC_REFS", "DEFAULT_PROFILE_REFS", "DEFAULT_AGE_REFS",
]
