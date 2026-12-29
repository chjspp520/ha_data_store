"""属性提取采集引擎（前台“属性提取/属性类”）。

包含：通用辅助、动态建表（含通讯表字段/索引补齐）、核心采集、轮询、手动触发、事件触发。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

from homeassistant.core import HomeAssistant

from ...const import (
    ATTR_MODE_COMM,
    ATTR_MODE_FIELDS,
    ATTR_MODE_LIST,
    ATTR_MODE_MULTI,
    ATTR_TABLE_PREFIX,
    CATEGORY_ATTRIBUTE,
    COLLECT_MODE_DAILY,
    COLLECT_MODE_EVENT,
    COLLECT_MODE_POLL,
    COMM_FIELDS,
    COMM_INDEX_DEFS,
    DEFAULT_PERSON_KEY,
    DOMAIN,
    EXTRA_JSON_COLUMN,
    TABLE_ATTR_POLL_STATE,
    TABLE_ATTR_TYPE_DEFS,
    TABLE_ENTITY_CONFIGS,
    get_attr_table_name,
)
from ...core.utils.db_util import open_db, retry_on_locked
from ...core.utils.entity_bridge import (
    _extract_nested_value,
    _set_bridge_entity_sync,
)
from ...core.utils.db_index import ensure_entity_key_index, ensure_time_index
from ...core.utils.logger import get_logger
from ...core.utils.time_utils import _get_local_now_str, _get_timezone
from ..entity_config.service import _get_entity_info

_LOGGER = logging.getLogger(__name__)



# =========================================================================== #
#  属性提取：通用辅助函数                                                          #
# =========================================================================== #
def _resolve_field_value(source: Any, src_field: str) -> Any | None:
    """解析字段取值。

    src_field 以 '=' 开头表示固定值（不使用源数据，直接返回等号后的字面量），
    例如 '=wechat' → 'wechat'；其余按点号路径从源数据中提取。
    """
    if isinstance(src_field, str) and src_field.startswith("="):
        return src_field[1:]
    return _extract_nested_value(source, src_field)


def _infer_sqlite_type(value: Any) -> str:
    """根据 Python 值推断 SQLite 列类型。"""
    if isinstance(value, bool):
        return "INTEGER"
    if isinstance(value, int):
        return "INTEGER"
    if isinstance(value, float):
        return "REAL"
    return "TEXT"


def _safe_column_name(name: str) -> str:
    """将字段名转为安全的 SQL 列名（替换点号为下划线、转义双引号，支持中文列名）。"""
    safe = str(name if name is not None else "").replace(".", "_").replace('"', '""')
    return f'"{safe}"'


def _apply_decimal_places(row_data: dict, decimal_places: int) -> None:
    """对 row_data 中数值类型的值应用小数位数量化。decimal_places < 0 表示不限制。"""
    if decimal_places < 0:
        return
    for key, val in row_data.items():
        if isinstance(val, (int, float)) and key not in ("id", "entity_id", "name", "datetime", "room", "updated_at"):
            if decimal_places == 0:
                row_data[key] = int(round(val))
            else:
                row_data[key] = round(float(val), decimal_places)


# =========================================================================== #
#  属性提取：动态建表                                                              #
# =========================================================================== #
def _normalize_extra_fields(extra_fields: dict | None) -> dict:
    """将 extra_fields 统一为 {"src_path": {"target_col": "xxx"}} 格式。

    兼容旧格式: {"src_path": "target_col"} → {"target_col": "target_col"}。
    所有 extra_fields 条目均为独立列；JSON 节点由 extra_json_nodes 独立处理。
    """
    if not extra_fields:
        return {}
    result = {}
    for src_path, value in extra_fields.items():
        if isinstance(value, str):
            # 旧格式：值是目标列名字符串
            result[src_path] = {"target_col": value}
        elif isinstance(value, dict):
            target_col = value.get("target_col", src_path.replace(".", "_"))
            result[src_path] = {"target_col": target_col}
        else:
            result[src_path] = {"target_col": str(value)}
    return result


def _comm_column_ddl(col: str, col_type: str) -> str:
    """生成通讯固定字段的列定义片段（含 NOT NULL 默认值）。"""
    default = "''" if col_type == "TEXT" else "0"
    return f"{_safe_column_name(col)} {col_type} NOT NULL DEFAULT {default}"


def _ensure_comm_columns(conn: sqlite3.Connection, tbl: str, existing_cols: set) -> set:
    """为通讯数据表补齐固定字段列（幂等）。返回新增的列名集合。"""
    added: set = set()
    for col, col_type, _label, _required in COMM_FIELDS:
        if col in existing_cols:
            continue
        default = "''" if col_type == "TEXT" else "0"
        conn.execute(
            f'ALTER TABLE {tbl} ADD COLUMN "{col}" {col_type} NOT NULL DEFAULT {default}'
        )
        added.add(col)
    return added


def _ensure_comm_indexes(conn: sqlite3.Connection, tbl: str) -> None:
    """为通讯数据表补齐查询索引（幂等）：时间/号码/姓名/地点 + 写入时间列。"""
    for suffix, cols in COMM_INDEX_DEFS:
        col_sql = ", ".join(f'"{c}"' for c in cols)
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{tbl}_{suffix} ON {tbl} ({col_sql});"
        )
    # POST 幂等键：entity_id + external_id（空 external_id 不参与，兼容老数据）
    try:
        conn.execute(
            f'CREATE UNIQUE INDEX IF NOT EXISTS ux_{tbl}_external '
            f'ON {tbl} (entity_id, external_id) WHERE external_id <> \'\''
        )
    except sqlite3.Error:
        pass
    # datetime（采集写入时间）另建 NOCASE 独立索引：按日期前缀整表过滤时用
    ensure_time_index(conn, tbl, "datetime")


def _ensure_all_comm_tables(conn: sqlite3.Connection) -> list[str]:
    """启动时为**所有**通讯表补齐固定字段列与索引（幂等）。返回有新增列的表描述。

    识别通讯表有两条途径，缺一不可：
      1. `attr_type_defs` 中 `mode=comm` 的 type_name —— 正常配置的表；
      2. **结构符合通讯表特征**的表（含 `my_number` / `party_number` / `time` 三列）——
         即使采集配置记录已被删除，表与数据仍在，不能因此漏掉字段升级。

    此前只在 `_ensure_attr_table()` 里补列，而该函数要求 `attr_type_defs` 存在对应记录；
    配置记录丢失（或从未存库）时，表结构就永远停在旧版本——老库升级会踩到。
    """
    local_logger = get_logger()
    names: list[str] = []
    try:
        for row in conn.execute(
            f"SELECT type_name FROM {TABLE_ATTR_TYPE_DEFS} "
            "WHERE LOWER(IFNULL(mode, '')) = ?", (ATTR_MODE_COMM,)
        ).fetchall():
            name = str(row[0] or "").strip()
            if name and name not in names:
                names.append(name)
    except sqlite3.OperationalError as exc:
        _LOGGER.debug("__init__.py:2942 忽略异常: %s", exc)

    for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE ?",
        (f"{ATTR_TABLE_PREFIX}%",),
    ).fetchall():
        tbl = str(row[0] or "")
        if not tbl or tbl == TABLE_ATTR_TYPE_DEFS:
            continue
        try:
            cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{tbl}")')}
        except sqlite3.OperationalError:
            continue
        if {"my_number", "party_number", "time"} <= cols:
            name = tbl[len(ATTR_TABLE_PREFIX):]
            if name and name not in names:
                names.append(name)

    touched: list[str] = []
    for name in names:
        tbl = get_attr_table_name(name)
        try:
            cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{tbl}")')}
        except sqlite3.OperationalError:
            continue
        if not cols:
            continue
        added = _ensure_comm_columns(conn, tbl, cols)
        if "person_key" in added:
            try:
                conn.execute(
                    f'UPDATE "{tbl}" SET person_key = ? WHERE COALESCE(person_key, \'\') = \'\'',
                    (DEFAULT_PERSON_KEY,),
                )
            except sqlite3.Error as exc:
                _LOGGER.warning("[db] %s 存量归属人回填失败: %s", tbl, exc)
        _ensure_comm_indexes(conn, tbl)
        if added:
            touched.append(f"{tbl} += {','.join(sorted(added))}")
    if touched:
        conn.commit()
        if local_logger:
            local_logger.info("[db] 通讯表字段已补齐：%s", "；".join(touched))
    return touched


def _normalize_comm_time(value: Any) -> str:
    """将通讯时间规范化为 'YYYY-MM-DD HH:MM:SS'（无法识别时原样转字符串）。"""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e11:      # 毫秒时间戳
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return str(value)
    text = str(value).strip()
    if not text:
        return ""
    # 数字字符串（时间戳）
    if text.isdigit() and len(text) >= 10:
        return _normalize_comm_time(int(text))
    # 已是目标格式
    if len(text) >= 19 and text[4] == "-" and text[10] == " ":
        return text[:19]
    # ISO8601：2026-09-01T17:24:33(+08:00)
    candidate = text.replace("T", " ")
    if len(candidate) >= 19 and candidate[4] == "-" and candidate[10] == " ":
        return candidate[:19]
    # 仅日期：2026-09-01
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return f"{text} 00:00:00"
    # 其他格式交给解析器
    try:
        parsed = datetime.fromisoformat(text)
        return parsed.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text


# 通讯时长：数值 + 可选单位（顺序敏感，"小时/分钟" 必须排在 "时/分" 之前）
_COMM_DURATION_TOKEN_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(小时|时|分钟|分|h|H|m|M|s|S)?"
)

# 时长单位 → 秒
_COMM_DURATION_UNITS = {
    "小时": 3600, "时": 3600, "h": 3600,
    "分钟": 60, "分": 60, "m": 60,
    "秒": 1, "s": 1,
}


def _comm_unit_seconds(unit: str) -> int:
    """把时长单位换算为秒，无法识别返回 0。"""
    if not unit:
        return 0
    return _COMM_DURATION_UNITS.get(unit.strip().lower(), 0)


def _parse_colon_duration(text: str) -> int | None:
    """解析冒号格式时长：'3:53' → 233（分:秒），'1:02:03' → 3723（时:分:秒）。"""
    parts = [p.strip() for p in text.split(":")]
    if not 2 <= len(parts) <= 3:
        return None
    if any(not p for p in parts):
        return None
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        return int(round(nums[0] * 60 + nums[1]))
    return int(round(nums[0] * 3600 + nums[1] * 60 + nums[2]))


def _parse_comm_duration(value: Any) -> int:
    """把通讯时长解析为秒（无法识别或无值时返回 0）。

    支持的形式（中英文单位、允许空格）：
        233 / 233.5            纯数字按秒
        '27秒' / '27s'         → 27
        '3分53秒' / '3m53s'    → 233
        '1小时2分3秒' / '1h2m3s' → 3723
        '3分53'（省略"秒"）    → 233
        '1小时30'              → 5400（省略单位时按上一单位降一级推断）
        '3:53'                 → 233（分:秒）
        '1:02:03' / '00:03:53' → 3723 / 233（时:分:秒）
    """
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(round(float(value)))

    text = str(value).strip()
    if not text:
        return 0

    # 1) 冒号分隔：分:秒 或 时:分:秒
    colon_value = _parse_colon_duration(text)
    if colon_value is not None:
        return colon_value

    # 2) 单位扫描：'3分53秒' / '1小时2分3秒' / '27s'
    total = 0.0
    last_unit_sec = 0
    matched = False
    for match in _COMM_DURATION_TOKEN_RE.finditer(text):
        number = float(match.group(1))
        unit_sec = _comm_unit_seconds(match.group(2) or "")
        if unit_sec:
            last_unit_sec = unit_sec
        else:
            # 省略单位：按上一个单位降一级推断（时→分），其余按秒
            unit_sec = 60 if last_unit_sec == 3600 else 1
        total += number * unit_sec
        matched = True
    if matched:
        return int(round(total))

    # 3) 纯数字字符串
    try:
        return int(round(float(text)))
    except ValueError:
        return 0


def _comm_to_number(value: Any) -> float | int:
    """把通讯数值字段转为数值，无法识别时返回 0。"""
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        pass  # 带单位的写法（如 0.00元）交给 float 兜底，不再逐行打 DEBUG
    try:
        return float(text)
    except ValueError:
        return 0


# 流量单位 → 换算为 MB 的系数（大小写不敏感，兼容单个字母写法）
_TRAFFIC_UNITS: dict[str, float] = {
    "b": 1 / (1024 * 1024),
    "kb": 1 / 1024, "k": 1 / 1024,
    "mb": 1.0, "m": 1.0,
    "gb": 1024.0, "g": 1024.0,
    "tb": 1024.0 * 1024, "t": 1024.0 * 1024,
}


def _parse_comm_traffic(value: Any) -> float:
    """把流量解析为 MB（无法识别或无值时返回 0）。

    支持的形式（中英文单位、允许空格、大小写不敏感）：
        123 / '123.5'     纯数字按 MB
        '512MB' / '200kb' → 512 / 0.1953（MB）
        '1.5GB' / '2G'    → 1536 / 2048
        '1T' / '1TB'      → 1048576
    结果保留 4 位小数。
    """
    if value is None or value == "":
        return 0.0
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return round(float(value), 4)

    text = str(value).strip().lower()
    if not text:
        return 0.0
    match = re.match(r"^([0-9]*\.?[0-9]+)\s*([a-z]*)$", text)
    if not match:
        return 0.0
    num = float(match.group(1))
    unit = match.group(2)
    if not unit:
        return round(num, 4)
    factor = _TRAFFIC_UNITS.get(unit)
    if factor is None:
        return 0.0
    return round(num * factor, 4)


def _normalize_comm_row(row_data: dict) -> None:
    """就地规范化通讯行：时间转标准格式，时长转秒，金额/流量转数值。"""
    if "time" in row_data:
        row_data["time"] = _normalize_comm_time(row_data.get("time"))
    if "duration" in row_data:
        row_data["duration"] = _parse_comm_duration(row_data.get("duration"))
    if "cost" in row_data:
        row_data["cost"] = float(_comm_to_number(row_data.get("cost")))
    if "traffic_usage" in row_data:
        row_data["traffic_usage"] = _parse_comm_traffic(row_data.get("traffic_usage"))


def _resolve_collect_key(field_mapping: dict, key_field: str) -> tuple[str, str, bool]:
    """确定去重键在「本实体映射」下对应的源字段与目标列。

    背景：`key_field` 是**类型级**配置，而 `field_mapping` 可以被实体级覆盖。
    多实体共用一张表、各写各的源字段名时（如手机 A 用 `a_time`、手机 B 用 `b_when`
    都映射到 `time`），类型级的 `key_field` 对 B 而言根本不存在——若不处理，
    B 的数组元素会因取不到 key 而被**整批静默跳过**（一条都不写）。

    回退顺序：

      1. `key_field` 本身就在本实体映射的源字段中 → 直接用
      2. 本实体映射中有源字段指向 `time` 列 → 用该源字段（comm 模式 time 必填，必命中）
      3. 退化为映射中的第一个目标列（保证是表中真实存在的列，避免取列时抛异常）

    返回 `(源字段, 目标列, 是否发生了回退)`；第 3 种情况同样置回退标记，
    由调用方记录警告提示用户显式配置 `key_field`。
    """
    name = str(key_field or "").strip()
    if name and name in field_mapping:
        return name, field_mapping[name], False
    for src, target in field_mapping.items():
        if target == "time":
            return src, "time", True
    for src, target in field_mapping.items():
        return src, target, True
    return name, name, True


def _merge_entity_mapping(row: dict[str, Any], mode: str = "") -> dict[str, Any]:
    """把查询行里的「实体级配置」合并进 row。

    优先级：**实体级配置 → 内置预设（按实体 ID 后缀）→ 类型级配置**。

    多实体共用一张表时，各实体往往有不同的数据形状（同一类型下的
    `xxx_traffic` / `xxx_sms` / `xxx_calls` 三个实体，数组节点就各不相同），
    因此这几项都支持实体级覆盖：

    - `field_mapping`：源字段 → 目标列
    - `field_types`：目标列类型
    - `array_path`：要采集的数组节点
    - `key_field` / `compare_limit` / `decimal_places`：唯一键 / 去重窗口 / 小数位

    中间那层「内置预设」只对**通讯模式**生效（预设的映射项都是通讯固定列），
    由 `comm_presets.detect_preset(entity_id)` 按实体 ID 后缀（`_calls` / `_sms` /
    `_traffic`）匹配，让这些实体**开箱即用**；实体级一旦配了就优先于预设。
    """
    # 内置预设：仅通讯模式、且按后缀命中时才有值
    preset: dict[str, Any] = {}
    preset_fm: dict[str, str] = {}
    if mode == ATTR_MODE_COMM:
        try:
            from ..comm.comm_presets import detect_preset, preset_field_mapping  # 延迟导入
            _eid = row.get("entity_id")
            preset = detect_preset(_eid) or {}
            # 含按实体 ID 动态生成的 my_number（=号码 固定值）
            preset_fm = preset_field_mapping(_eid) if preset else {}
        except Exception:  # noqa: BLE001 - 预设不可用不应影响采集
            preset, preset_fm = {}, {}

    ec_fm = str(row.pop("ec_field_mapping", "") or "").strip()
    ec_ft = str(row.pop("ec_field_types", "") or "").strip()
    ec_ap = str(row.pop("ec_array_path", "") or "").strip()
    ec_kf = str(row.pop("ec_key_field", "") or "").strip()

    if ec_fm:
        row["field_mapping"] = ec_fm
    elif preset_fm:
        row["field_mapping"] = json.dumps(preset_fm, ensure_ascii=False)
    if ec_ft:
        row["field_types"] = ec_ft
    if ec_ap:
        row["array_path"] = ec_ap
    elif preset.get("array_path"):
        row["array_path"] = preset["array_path"]
    if ec_kf:
        row["key_field"] = ec_kf
    elif preset.get("key_field"):
        row["key_field"] = preset["key_field"]

    # 实体级「自动回填」开关：默认开（列缺失 / 未设置时按 1 处理）
    _af = row.pop("ec_autofill", 1)
    row["autofill"] = 0 if str(_af) in ("0", "False", "false") else 1

    # 数值项：用哨兵值表示「未设置」—— compare_limit 用 <=0、decimal_places 用 <-1
    # （decimal_places 的 -1 是合法值「不限小数位」，0~6 也是合法值，故哨兵取 -2）
    try:
        _cl = int(row.pop("ec_compare_limit", 0) or 0)
    except (TypeError, ValueError):
        _cl = 0
    if _cl > 0:
        row["compare_limit"] = _cl
    elif preset.get("compare_limit"):
        row["compare_limit"] = int(preset["compare_limit"])
    try:
        _dp = int(row.pop("ec_decimal_places", -2))
    except (TypeError, ValueError):
        _dp = -2
    if _dp >= -1:
        row["decimal_places"] = _dp
    return row


def _ensure_attr_table(db_path: str, type_name: str, field_mapping: dict,
                        extra_fields: dict | None = None,
                        field_types_override: dict | None = None) -> str:
    """确保 attr_{type_name} 表存在，不存在则根据 field_mapping 和 field_types 创建。

    field_mapping: {"源字段": "目标列名", ...}
    extra_fields: {"源路径": {"target_col": "目标列名"}, ...}
                   所有 extra_fields 条目均为独立列；extra_json 列始终创建（供 extra_json_nodes 使用）。
                   兼容旧格式: {"源路径": "目标列名"} → 默认 column 模式
    field_types_override: 实体级列类型。多实体共用一张表、各自映射不同时由调用方传入；
                   为空则回退 attr_type_defs 的类型级定义。
    返回表名。
    """
    tbl = get_attr_table_name(type_name)
    conn = open_db(db_path, timeout=ATTR_DB_TIMEOUT)
    try:
        # 解析 extra_fields 为统一格式
        normalized_extra = _normalize_extra_fields(extra_fields)

        # 读取类型定义（mode / field_types）：comm 模式使用固定通讯字段列
        mode = ATTR_MODE_FIELDS
        field_types: dict = {}
        try:
            type_row = conn.execute(
                f"SELECT mode, field_types FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?",
                (type_name,),
            ).fetchone()
        except sqlite3.OperationalError:
            type_row = None
        if type_row:
            mode = type_row[0] or ATTR_MODE_FIELDS
            if type_row[1]:
                try:
                    field_types = json.loads(type_row[1])
                except json.JSONDecodeError as exc:
                    _LOGGER.debug("__init__.py:3318 忽略异常: %s", exc)
        if field_types_override:
            # 实体级类型优先（多实体各写自己的列，列类型不应被类型级定义覆盖）
            field_types = dict(field_types_override)
        is_comm = mode == ATTR_MODE_COMM

        # 检查表是否已存在
        existing = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (tbl,),
            )
        ]
        if existing:
            # 表已存在：检查是否需要添加列
            existing_cols = {row[1] for row in conn.execute(f"PRAGMA table_info({tbl})")}
            if is_comm:
                existing_cols |= _ensure_comm_columns(conn, tbl, existing_cols)
            if normalized_extra:
                for src_path, info in normalized_extra.items():
                    unquoted_name = info["target_col"].replace(".", "_")
                    if unquoted_name not in existing_cols:
                        col_type = "TEXT"
                        conn.execute(
                            f'ALTER TABLE {tbl} ADD COLUMN "{unquoted_name}" {col_type} NOT NULL DEFAULT ""'
                        )
            # 确保 extra_json 列存在（供 extra_json_nodes 使用）
            if EXTRA_JSON_COLUMN not in existing_cols:
                conn.execute(
                    f'ALTER TABLE {tbl} ADD COLUMN {EXTRA_JSON_COLUMN} TEXT NOT NULL DEFAULT ""'
                )
            if is_comm:
                _ensure_comm_indexes(conn, tbl)
            # 时间列独立索引（老表升级：原先只有 (entity_id, datetime) 复合索引）
            ensure_time_index(conn, tbl, "datetime")
            conn.commit()
            return tbl

        # 构建列定义：元数据列 + 属性字段列（comm 模式使用固定通讯字段列）
        columns_defs = [
            "id INTEGER PRIMARY KEY AUTOINCREMENT",
            "entity_id TEXT NOT NULL",
            "name TEXT NOT NULL DEFAULT ''",
            "datetime TEXT NOT NULL DEFAULT ''",
            "room TEXT NOT NULL DEFAULT ''",
        ]
        valid_types = {"TEXT", "INTEGER", "REAL"}
        if is_comm:
            # 通讯模式：固定字段列（列名与类型不受用户配置影响）
            for col, col_type, _label, _required in COMM_FIELDS:
                columns_defs.append(_comm_column_ddl(col, col_type))
        else:
            for target_col in field_mapping.values():
                safe_name = _safe_column_name(target_col)
                col_type = "REAL"  # 默认
                if field_types and target_col in field_types:
                    ft = str(field_types[target_col]).upper()
                    if ft in valid_types:
                        col_type = ft
                columns_defs.append(f"{safe_name} {col_type}")

        # 附加标量字段列：所有 extra_fields 均建独立列
        if normalized_extra:
            for src_path, info in normalized_extra.items():
                safe_name = _safe_column_name(info["target_col"])
                col_type = "TEXT"  # 附加字段默认 TEXT
                if field_types and info["target_col"] in field_types:
                    ft = str(field_types[info["target_col"]]).upper()
                    if ft in valid_types:
                        col_type = ft
                columns_defs.append(f"{safe_name} {col_type}")

        # extra_json 列：始终创建（供 extra_json_nodes 使用）
        columns_defs.append(f"{EXTRA_JSON_COLUMN} TEXT NOT NULL DEFAULT ''")

        # list 模式额外列
        columns_defs.append("updated_at TEXT NOT NULL DEFAULT ''")

        create_sql = f"CREATE TABLE {tbl} (\n    " + ",\n    ".join(columns_defs) + "\n);"
        conn.execute(create_sql)

        # 建索引
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{tbl}_entity_time "
            f"ON {tbl} (entity_id, datetime);"
        )
        if is_comm:
            _ensure_comm_indexes(conn, tbl)
        # 时间列独立索引：属性表按 `datetime LIKE '日期%'` 整表过滤时用
        ensure_time_index(conn, tbl, "datetime")
        conn.commit()

        local_logger = get_logger()
        if local_logger:
            local_logger.info("[attr] 创建属性数据表 table=%s columns=%d", tbl, len(columns_defs))
        return tbl
    finally:
        conn.close()


# 进程内「去重键索引已建」缓存：(表名, 键列) —— 每进程每表只尝试一次
_ATTR_KEY_INDEX_READY: set[tuple[str, str]] = set()
# 建索引失败后的重试时间：库繁忙时不要每轮都刷警告、也不要每轮都重试
_ATTR_KEY_INDEX_RETRY_AT: dict[tuple[str, str], float] = {}
# 去重键重复告警节流：(表名, entity_id, 键列) → 上次告警时间
_ATTR_DUP_KEY_WARNED: dict[tuple[str, str, str], float] = {}


def _ensure_attr_key_index(db_path: str, tbl: str, key_col: str) -> None:
    """确保属性表有 `(entity_id, key_col)` 复合索引（每进程每表只建一次）。

    用**独立连接 + 单独提交**，并且赶在采集连接开启前完成：建索引要扫全表
    （百万行约 1~2 秒），不能让这段耗时落在采集的写事务里。失败（多为库被
    占用）10 分钟后重试，期间不再刷日志。
    """
    sig = (tbl, key_col)
    if sig in _ATTR_KEY_INDEX_READY:
        return
    now = time.time()
    if now < _ATTR_KEY_INDEX_RETRY_AT.get(sig, 0):
        return
    name = None
    try:
        conn = open_db(db_path, timeout=ATTR_DB_TIMEOUT)
        try:
            name = ensure_entity_key_index(conn, tbl, key_col)
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 —— 建索引失败不应影响采集
        _LOGGER.warning("[attr] 建去重键索引异常 table=%s key_col=%s: %s", tbl, key_col, exc)
    if name:
        _ATTR_KEY_INDEX_READY.add(sig)
        _ATTR_KEY_INDEX_RETRY_AT.pop(sig, None)
    else:
        _ATTR_KEY_INDEX_RETRY_AT[sig] = now + 600


# =========================================================================== #
#  属性提取：核心采集逻辑                                                          #
# =========================================================================== #
@retry_on_locked(attempts=2, delay=0.3)
def _attr_collect_for_entity(db_path: str, entity_id: str, cfg: dict, state_obj,
                              dt_str: str = "", force: bool = False) -> int:
    """对单个属性实体执行采集。

    cfg 包含: attr_type, mode, array_path, key_field, compare_limit, field_mapping, extra_fields, room
    dt_str: 采集时间字符串
    force: 为 True 时强制刷新。fields 模式不再与上一行比对、直接追加一条快照；
           list/multi/comm 模式仍按 key 对齐——只更新变化的值与插入新 key，
           不会产生重复 key 的行（手工「触发」不会再把整表重写一遍）。
    返回写入/更新的行数。
    """
    type_name = cfg.get("attr_type", "")
    if not type_name:
        return 0
    _comm_touched_days: set[str] = set()

    if not dt_str:
        dt_str = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

    tbl = get_attr_table_name(type_name)
    mode = cfg.get("mode", ATTR_MODE_FIELDS)
    room = cfg.get("room", "")
    name = cfg.get("friendly_name", "") or (state_obj.attributes.get("friendly_name", "") if state_obj else "")
    attrs = dict(state_obj.attributes) if state_obj else {}
    # 同时支持从 state 提取：将 state 值注入 attrs 的特殊键
    state_value = state_obj.state if state_obj else None

    # 解析 field_mapping
    field_mapping_raw = cfg.get("field_mapping", "")
    if isinstance(field_mapping_raw, str):
        try:
            field_mapping = json.loads(field_mapping_raw) if field_mapping_raw else {}
        except json.JSONDecodeError:
            return 0
    elif isinstance(field_mapping_raw, dict):
        field_mapping = field_mapping_raw
    else:
        return 0

    if not field_mapping:
        return 0

    # 列表/通讯模式的去重键：提前解析。
    # 去重、建索引、重复键告警必须用同一口径（类型级 key_field 对多实体共用一张表
    # 时可能不适用，见 _resolve_collect_key）。
    key_field = ""
    key_target_col = ""
    key_fallback = False
    if mode in (ATTR_MODE_LIST, ATTR_MODE_MULTI, ATTR_MODE_COMM):
        key_field, key_target_col, key_fallback = _resolve_collect_key(
            field_mapping, cfg.get("key_field", ""))

    # 解析 extra_fields（附加标量字段，list/multi/fields 模式下附加到每行）
    extra_fields: dict = {}
    extra_fields_raw = cfg.get("extra_fields", "")
    if isinstance(extra_fields_raw, str):
        try:
            extra_fields = json.loads(extra_fields_raw) if extra_fields_raw else {}
        except json.JSONDecodeError:
            extra_fields = {}
    elif isinstance(extra_fields_raw, dict):
        extra_fields = extra_fields_raw

    # 将 extra_fields 统一为新格式
    normalized_extra = _normalize_extra_fields(extra_fields)

    # 读取小数位数配置（实体级优先；未设置时回退类型级定义）
    decimal_places = 2
    _dp_cfg = cfg.get("decimal_places")
    if _dp_cfg is None:
        try:
            conn2 = open_db(db_path, timeout=ATTR_DB_TIMEOUT)
            row = conn2.execute(
                f"SELECT decimal_places FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?",
                (type_name,),
            ).fetchone()
            if row and row[0] is not None:
                _dp_cfg = int(row[0])
            conn2.close()
        except Exception as exc:
            _LOGGER.debug("__init__.py:3490 忽略异常: %s", exc)
    try:
        if _dp_cfg is not None:
            decimal_places = int(_dp_cfg)
    except (TypeError, ValueError):
        decimal_places = 2

    # 确保表存在（传入 extra_fields 以便建列；实体级 field_types 优先）
    # 进程内缓存：同一类型 + 同一映射只检查一次，避免每个实体每轮都跑 DDL 检查
    raw_types = cfg.get("field_types")
    if isinstance(raw_types, str):
        try:
            cfg_types = json.loads(raw_types) if raw_types else {}
        except json.JSONDecodeError:
            cfg_types = {}
    elif isinstance(raw_types, dict):
        cfg_types = raw_types
    else:
        cfg_types = {}
    extra_sig = tuple(sorted(
        (k, (v or {}).get("target_col", "")) for k, v in (normalized_extra or {}).items()
    ))
    table_sig = (
        type_name,
        tuple(sorted(field_mapping.items())),
        extra_sig,
        tuple(sorted(cfg_types.items())) if isinstance(cfg_types, dict) else (),
    )
    if table_sig not in _ATTR_TABLE_READY:
        _ensure_attr_table(db_path, type_name, field_mapping, normalized_extra or None,
                           cfg_types if isinstance(cfg_types, dict) and cfg_types else None)
        _ATTR_TABLE_READY[table_sig] = True

    # 去重键索引：(entity_id, key_col)。没有它，命中已有键的 UPDATE
    # （WHERE entity_id = ? AND key_col = ?）会退化成全表扫描——百万行表一轮
    # 几百次更新就能把写锁占成分钟级，其它模块全部 database is locked。
    if key_target_col:
        _ensure_attr_key_index(db_path, tbl, key_target_col)

    # 提取独立列附加字段的值（从父实体属性中提取）
    extra_column_values: dict = {}   # {target_col: value}
    if normalized_extra:
        for src_path, info in normalized_extra.items():
            target_col = info["target_col"]
            if src_path == "$state":
                val = state_value
            else:
                val = _extract_nested_value(attrs, src_path)
            extra_column_values[target_col] = val

    # 提取 JSON 节点的值（按节点动态采集，保留原始结构）
    extra_json_node_values: dict = {}   # {node_name: {dict/list值}}
    extra_json_nodes_raw = cfg.get("extra_json_nodes", "")
    if isinstance(extra_json_nodes_raw, str):
        try:
            extra_json_nodes_list = json.loads(extra_json_nodes_raw) if extra_json_nodes_raw else []
        except json.JSONDecodeError:
            extra_json_nodes_list = []
    elif isinstance(extra_json_nodes_raw, list):
        extra_json_nodes_list = extra_json_nodes_raw
    else:
        extra_json_nodes_list = []

    for node_path in extra_json_nodes_list:
        node_val = _extract_nested_value(attrs, node_path)
        if isinstance(node_val, (dict, list)):
            extra_json_node_values[node_path] = node_val

    local_logger = get_logger()
    written = 0

    conn = open_db(db_path, timeout=ATTR_DB_TIMEOUT)
    try:
        if mode in (ATTR_MODE_LIST, ATTR_MODE_MULTI, ATTR_MODE_COMM):
            # --- 列表展开模式（含 multi 模式的列表部分、comm 通讯模式）---
            array_path = cfg.get("array_path", "")
            compare_limit = int(cfg.get("compare_limit", 30))
            # 去重键已在函数开头按「本实体映射」解析（建索引 / 去重 / 告警共用）
            if key_fallback and local_logger:
                local_logger.warning(
                    "[attr] key_field=%r 不在实体 %s 的字段映射中，已自动改用 %r"
                    "（映射到 %s 列）；如需精确控制请在「属性提取」中调整该类型的 key_field",
                    cfg.get("key_field"), entity_id, key_field, key_target_col,
                )

            array = _extract_nested_value(attrs, array_path) if array_path else None
            if not isinstance(array, list) or not array:
                if local_logger:
                    local_logger.warning(
                        "[attr] 数组路径无效或为空 entity_id=%s type=%s array_path=%s",
                        entity_id, type_name, array_path,
                    )
                return 0

            # 查询 DB 中最近 N 条记录用于去重（避免全表加载：通讯数据会累积到数十万条）
            # 窗口至少覆盖「本次数组全部元素 + 上一次的」，防止旧键漏比对导致重复插入
            # 注：去重按 entity_id 隔离，因此不同实体的 time 相同也不会互相干扰
            conn.row_factory = sqlite3.Row
            lookup_limit = min(max(int(compare_limit), len(array) * 2, 100), 200000)
            existing_rows = conn.execute(
                f"SELECT * FROM {tbl} WHERE entity_id = ? ORDER BY id DESC LIMIT ?",
                (entity_id, lookup_limit),
            ).fetchall()

            lookup: dict[str, dict] = {}
            key_counts: dict[str, int] = {}
            for row in existing_rows:
                _k = str(row[key_target_col])
                key_counts[_k] = key_counts.get(_k, 0) + 1
                # 重复键保留 id 更大（更新）的那行，与原先「后写覆盖」一致
                lookup[_k] = dict(row)

            # 去重键不唯一时，同一 key 的历史行只能更新其中一行，其余永远匹配不上，
            # 表会静默膨胀（真实事故：单表 67 万行，只因 key 全指向同一天）。
            # 只在「窗口内重复行占比过半」或「不同键数不到数组元素数一半」时告警，
            # 且每实体每小时最多一次，避免正常的新数据增长被误报成刷屏。
            dup_rows = len(existing_rows) - len(lookup)
            if local_logger and dup_rows > 0 and (
                dup_rows * 2 >= len(existing_rows) or len(lookup) * 2 <= len(array)
            ):
                warn_sig = (tbl, entity_id, key_target_col)
                now_ts = time.time()
                if now_ts - _ATTR_DUP_KEY_WARNED.get(warn_sig, 0) >= 3600:
                    _ATTR_DUP_KEY_WARNED[warn_sig] = now_ts
                    dominant_key, dominant_n = max(key_counts.items(), key=lambda kv: kv[1])
                    local_logger.warning(
                        "[attr] 去重键疑似不唯一 table=%s entity_id=%s key_col=%s："
                        "最近 %d 行只有 %d 个不同键（重复 %d 行，最多的是 %r 出现 %d 次）。"
                        "重复行无法被去重更新、只会持续累积，请检查该类型的 key_field=%r "
                        "是否指向每条记录唯一且稳定的字段",
                        tbl, entity_id, key_target_col, len(existing_rows), len(lookup),
                        dup_rows, dominant_key, dominant_n, cfg.get("key_field", ""),
                    )

            # 首次采集：表中无数据，INSERT不带独立列，循环后仅给最新行追加
            # 后续采集：表中已有数据，INSERT/UPDATE随行写入独立列
            is_first_collect = len(lookup) == 0

            # 通讯模式：准备本地自动回填器（号码→归属地/运营商/姓名，地名→坐标），
            # 让**新进来**的数据在写入前就补齐，用户不必事后再点「自动填写」。
            # 三个数据源都带缓存，只在本次采集开始时各读一次。
            comm_filler = None
            # 实体级开关：`autofill=0` 时完全跳过自动回填（默认开）
            if mode == ATTR_MODE_COMM and int(cfg.get("autofill", 1) or 0):
                try:
                    from ..comm import comm_backfill as _cb

                    _tbl_cols = {
                        _r[1] for _r in conn.execute(f'PRAGMA table_info("{tbl}")')
                    }
                    comm_filler = _cb.build_filler(
                        db_path, only_empty=True, table_cols=_tbl_cols
                    )
                    if local_logger:
                        # 用 info：排查「为什么没补上姓名 / 归属地」时这是第一手线索
                        local_logger.info(
                            "[attr] 通讯自动回填已启用 entity_id=%s 归属地=%s 坐标=%s 通讯录=%d 条",
                            entity_id,
                            "有" if comm_filler.index is not None else "无",
                            "有" if comm_filler.coords_ready else "无",
                            len(comm_filler.contacts),
                        )
                except Exception as _exc:  # noqa: BLE001 - 回填不可用不应影响采集
                    if local_logger:
                        local_logger.warning("[attr] 通讯自动回填不可用: %s", _exc)
                    comm_filler = None

            # 遍历数组元素
            # 独立列规则：首次采集只写最新行；后续采集只随新插入行写入，UPDATE已存在行时排除独立列
            # JSON规则：永远只写最新行
            latest_key_str = None
            extra_col_keys = set(extra_column_values.keys())

            for element in array:
                if not isinstance(element, dict):
                    continue

                key_value = _extract_nested_value(element, key_field)
                if key_value is None:
                    continue
                key_str = str(key_value)

                if latest_key_str is None or key_str > latest_key_str:
                    latest_key_str = key_str

                # 构建行数据（源字段以 '=' 开头表示固定值，直接写入字面量）
                row_data = {"entity_id": entity_id, "name": name, "room": room, "datetime": dt_str}
                for src_field, target_col in field_mapping.items():
                    row_data[target_col] = _resolve_field_value(element, src_field)
                if mode == ATTR_MODE_COMM:
                    _normalize_comm_row(row_data)
                    # 归属人：类型/实体 field_mapping 可以显式给（含固定值 =pobaby），
                    # 没给时沿用存量默认，避免新通讯数据变成“未归属”。
                    if not str(row_data.get("person_key") or "").strip():
                        row_data["person_key"] = DEFAULT_PERSON_KEY
                    # 本地自动回填：只填空值，不动源数据已经给出的内容。
                    # 与「📇 自动填写」按钮走的是同一份判定逻辑（comm_backfill.CommFiller），
                    # 区别只是时机——这里在**写入前**，所以新数据一进来就是全的。
                    if comm_filler is not None:
                        row_data.update(comm_filler.fill(row_data))
                    # 收集本次写入涉及的日期（后续只刷新这些日的通讯日汇总）
                    _cday = str(row_data.get("time") or "").strip()[:10]
                    if len(_cday) == 10:
                        _comm_touched_days.add(_cday)
                _apply_decimal_places(row_data, decimal_places)

                is_new_row = key_str not in lookup

                # 独立列：仅新插入行时附带写入；UPDATE已存在行时排除
                if not is_first_collect and is_new_row:
                    row_data.update(extra_column_values)

                # --- force + 已存在 ---
                if force and not is_new_row:
                    existing = lookup[key_str]
                    changed = False
                    for target_col, new_val in row_data.items():
                        if target_col == "datetime":
                            # 采集时间每轮都不同，参与比较等于「每轮必变」，
                            # 会把整批已有行重复 UPDATE（与字段快照模式一致：跳过）
                            continue
                        old_val = existing.get(target_col)
                        if old_val is None and new_val is None:
                            continue
                        if str(old_val) != str(new_val):
                            changed = True
                            break
                    if changed:
                        # UPDATE 时排除独立列，不回填历史行
                        update_data = {k: v for k, v in row_data.items() if k not in extra_col_keys}
                        if update_data:
                            conn.execute(
                                f"UPDATE {tbl} SET {', '.join([f'{_safe_column_name(c)} = ?' for c in update_data.keys()])} "
                                f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} = ?",
                                [update_data.get(c) for c in update_data.keys()] + [entity_id, key_str],
                            )
                        written += 1

                # --- force + 新数据 ---
                elif force and is_new_row:
                    columns = list(row_data.keys())
                    conn.execute(
                        f"INSERT INTO {tbl} ({', '.join([_safe_column_name(c) for c in columns])}) "
                        f"VALUES ({', '.join(['?' for _ in columns])})",
                        [row_data.get(c) for c in columns],
                    )
                    written += 1

                # --- 非force + 新数据 ---
                elif not force and is_new_row:
                    columns = list(row_data.keys())
                    conn.execute(
                        f"INSERT INTO {tbl} ({', '.join([_safe_column_name(c) for c in columns])}) "
                        f"VALUES ({', '.join(['?' for _ in columns])})",
                        [row_data.get(c) for c in columns],
                    )
                    written += 1

                # --- 非force + 已存在 ---
                else:
                    existing = lookup[key_str]
                    changed = False
                    for target_col, new_val in row_data.items():
                        if target_col == "datetime":
                            # 采集时间每轮都不同，参与比较等于「每轮必变」，
                            # 会把整批已有行重复 UPDATE（与字段快照模式一致：跳过）
                            continue
                        old_val = existing.get(target_col)
                        if old_val is None and new_val is None:
                            continue
                        if str(old_val) != str(new_val):
                            changed = True
                            break
                    if changed:
                        # UPDATE 时排除独立列，不回填历史行
                        update_data = {k: v for k, v in row_data.items() if k not in extra_col_keys}
                        if update_data:
                            conn.execute(
                                f"UPDATE {tbl} SET {', '.join([f'{_safe_column_name(c)} = ?' for c in update_data.keys()])} "
                                f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} = ?",
                                [update_data.get(c) for c in update_data.keys()] + [entity_id, key_str],
                            )
                        written += 1

            # --- 首次采集：给最新行追加独立列 ---
            # --- 始终：给最新行追加 JSON ---
            if latest_key_str:
                try:
                    if is_first_collect and extra_column_values:
                        # 首次采集：独立列只写最新行，清空其他行
                        set_clauses = [
                            f"{_safe_column_name(c)} = ?" for c in extra_column_values.keys()
                        ]
                        conn.execute(
                            f"UPDATE {tbl} SET {', '.join(set_clauses)} "
                            f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} = ?",
                            list(extra_column_values.values()) + [entity_id, latest_key_str],
                        )
                        clear_clauses = [
                            f"{_safe_column_name(c)} = ''" for c in extra_column_values.keys()
                        ]
                        conn.execute(
                            f"UPDATE {tbl} SET {', '.join(clear_clauses)} "
                            f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} != ?",
                            (entity_id, latest_key_str),
                        )
                    if extra_json_node_values:
                        json_str = json.dumps(extra_json_node_values, ensure_ascii=False, default=str)
                        conn.execute(
                            f'UPDATE {tbl} SET {EXTRA_JSON_COLUMN} = ? '
                            f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} = ?",
                            (json_str, entity_id, latest_key_str),
                        )
                        conn.execute(
                            f"UPDATE {tbl} SET {EXTRA_JSON_COLUMN} = '' "
                            f"WHERE entity_id = ? AND {_safe_column_name(key_target_col)} != ?",
                            (entity_id, latest_key_str),
                        )
                except Exception as exc:
                    if local_logger:
                        local_logger.warning("[attr] 写入附加字段失败 entity_id=%s: %s", entity_id, exc)

        else:
            # --- 字段快照模式 ---
            # 判断是否首次采集（表中无该实体数据）
            is_first_collect_fields = True
            try:
                count = conn.execute(
                    f"SELECT COUNT(*) FROM {tbl} WHERE entity_id = ?",
                    (entity_id,),
                ).fetchone()[0]
                if count > 0:
                    is_first_collect_fields = False
            except Exception as exc:
                _LOGGER.debug("__init__.py:3768 忽略异常: %s", exc)

            row_data: dict[str, Any] = {
                "entity_id": entity_id, "name": name, "room": room, "datetime": dt_str,
            }
            for src_field, target_col in field_mapping.items():
                if src_field == "$state":
                    row_data[target_col] = state_value
                else:
                    row_data[target_col] = _resolve_field_value(attrs, src_field)
            _apply_decimal_places(row_data, decimal_places)
            # 非首次采集：独立列随新行写入
            if not is_first_collect_fields:
                row_data.update(extra_column_values)

            # 去重：与最近一条记录对比，仅对比主字段（排除独立列）
            extra_col_keys = set(extra_column_values.keys())
            if not force:
                try:
                    conn.row_factory = sqlite3.Row
                    last_row = conn.execute(
                        f"SELECT * FROM {tbl} WHERE entity_id = ? ORDER BY datetime DESC LIMIT 1",
                        (entity_id,),
                    ).fetchone()
                    if last_row:
                        last_dict = dict(last_row)
                        changed = False
                        for target_col, new_val in row_data.items():
                            if target_col == "datetime" or target_col == "id":
                                continue
                            if target_col in extra_col_keys:
                                continue  # 排除独立列
                            old_val = last_dict.get(target_col)
                            if old_val is None and new_val is None:
                                continue
                            if str(old_val) != str(new_val):
                                changed = True
                                break
                        if not changed:
                            return 0  # 无变化，跳过
                except Exception as exc:
                    if local_logger:
                        local_logger.warning("[attr] 去重比较失败，按新行继续写入 entity_id=%s: %s", entity_id, exc)
            # force 模式：跳过去重，直接写入

            columns = list(row_data.keys())
            placeholders = ", ".join(["?" for _ in columns])
            col_names = ", ".join([_safe_column_name(c) for c in columns])
            values = [row_data.get(c) for c in columns]
            conn.execute(
                f"INSERT INTO {tbl} ({col_names}) VALUES ({placeholders})",
                values,
            )
            written += 1

            # --- fields 模式下附加字段 ---
            # 首次采集：仅给最新行追加独立列+JSON
            # 后续采集：独立列已随新行写入，仅追加JSON到最新行
            if extra_column_values or extra_json_node_values:
                try:
                    last_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                    # 首次采集：独立列只写最新行
                    if is_first_collect_fields and extra_column_values:
                        set_clauses = [
                            f"{_safe_column_name(c)} = ?" for c in extra_column_values.keys()
                        ]
                        conn.execute(
                            f"UPDATE {tbl} SET {', '.join(set_clauses)} "
                            f"WHERE entity_id = ? AND id = ?",
                            list(extra_column_values.values()) + [entity_id, last_id],
                        )
                        clear_clauses = [
                            f"{_safe_column_name(c)} = ''" for c in extra_column_values.keys()
                        ]
                        conn.execute(
                            f"UPDATE {tbl} SET {', '.join(clear_clauses)} "
                            f"WHERE entity_id = ? AND id != ?",
                            (entity_id, last_id),
                        )
                    # JSON 合并附加字段：始终仅最新行
                    if extra_json_node_values:
                        json_str = json.dumps(extra_json_node_values, ensure_ascii=False, default=str)
                        conn.execute(
                            f'UPDATE {tbl} SET {EXTRA_JSON_COLUMN} = ? '
                            f"WHERE entity_id = ? AND id = ?",
                            (json_str, entity_id, last_id),
                        )
                        conn.execute(
                            f"UPDATE {tbl} SET {EXTRA_JSON_COLUMN} = '' "
                            f"WHERE entity_id = ? AND id != ?",
                            (entity_id, last_id),
                        )
                except Exception as exc:
                    if local_logger:
                        local_logger.warning("[attr] 写入附加字段失败 entity_id=%s: %s", entity_id, exc)

        conn.commit()

        # 通讯采集：先用「一生足迹」回填坐标/省市县（数据先到、足迹后到时由
        # 足迹延迟自动回填补跑），再刷新本次涉及日期的日汇总（受通讯自动刷新开关控制）
        if mode == ATTR_MODE_COMM and _comm_touched_days:
            if int(cfg.get("autofill", 1) or 0):
                try:
                    from ..footprint.footprint_geo_fill import (
                        fill_comm_coords, fill_comm_admin,
                    )
                    _days = sorted(_comm_touched_days)
                    fill_comm_coords(
                        db_path, comm_table=tbl, mode="all", days=_days,
                        match_mode="same_first",
                    )
                    fill_comm_admin(
                        db_path, comm_table=tbl, mode="missing", days=_days,
                    )
                except Exception as exc:  # noqa: BLE001 - 回填失败不阻断采集
                    _LOGGER.debug("[attr] 用一生足迹回填通讯坐标失败: %s", exc)
            try:
                from ..daily_agg.daily_agg import refresh_comm_days, get_comm_auto_refresh
                if get_comm_auto_refresh(db_path):
                    refresh_comm_days(db_path, _comm_touched_days, comm_table=f"attr_{type_name}")
                else:
                    _LOGGER.debug("[attr] 自动刷新通讯日表已关闭，跳过 %d 天", len(_comm_touched_days))
            except Exception as exc:  # noqa: BLE001 - 日汇总失败不阻断采集
                _LOGGER.debug("[attr] 刷新通讯日汇总失败: %s", exc)

        if local_logger and written > 0:
            local_logger.info(
                "[attr] 采集完成 entity_id=%s type=%s mode=%s written=%d",
                entity_id, type_name, mode, written,
            )
        return written
    except Exception as exc:
        if local_logger:
            local_logger.error("[attr] 采集异常 entity_id=%s: %s", entity_id, exc)
        return 0
    finally:
        conn.close()


# =========================================================================== #
#  属性提取：获取属性实体配置                                                       #
# =========================================================================== #
def _get_all_attr_entities(db_path: str, collect_mode: str | list | tuple | None = None) -> list[dict]:
    """获取所有启用的属性提取实体配置。

    返回包含 attr_type_defs 关联信息的列表。
    collect_mode 支持单个模式字符串或模式列表（轮询入口同时取 poll + daily）。
    """
    conn = open_db(db_path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        modes: list[str] = []
        if isinstance(collect_mode, str):
            modes = [collect_mode] if collect_mode else []
        elif isinstance(collect_mode, (list, tuple, set)):
            modes = [str(x) for x in collect_mode if str(x or "").strip()]
        where_parts = [
            "ec.enabled = 1",
            f"ec.category = '{CATEGORY_ATTRIBUTE}'",
        ]
        params: tuple = ()
        if modes:
            where_parts.append("ec.collect_mode IN (" + ",".join("?" * len(modes)) + ")")
            params = tuple(modes)
        where_clause = "WHERE " + " AND ".join(where_parts)
        query = (
            f"SELECT ec.entity_id, ec.attr_type, ec.collect_mode, ec.collect_interval, "
            f"  ec.collect_time, ec.collect_weekdays, ec.collect_on_start, "
            f"  ec.round_minute, ec.friendly_name, ec.room, "
            f"  ec.field_mapping AS ec_field_mapping, ec.field_types AS ec_field_types, "
            f"  ec.array_path AS ec_array_path, ec.key_field AS ec_key_field, "
            f"  ec.compare_limit AS ec_compare_limit, ec.decimal_places AS ec_decimal_places, "
            f"  ec.autofill AS ec_autofill, "
            f"  atd.mode, atd.array_path, atd.key_field, atd.compare_limit, atd.field_mapping, "
            f"  atd.field_types, atd.decimal_places, atd.extra_fields, atd.extra_json_nodes "
            f"FROM {TABLE_ENTITY_CONFIGS} ec "
            f"JOIN {TABLE_ATTR_TYPE_DEFS} atd ON ec.attr_type = atd.type_name "
            + where_clause
        )
        cursor = conn.execute(query, params)
        # 实体级映射非空则覆盖类型级（多实体共用一张表、各自独立映射）；
        # 通讯模式还会在两者之间插入「按实体 ID 后缀匹配的内置预设」
        out: list[dict[str, Any]] = []
        for row in cursor.fetchall():
            data = dict(row)
            out.append(_merge_entity_mapping(data, str(data.get("mode") or "")))
        return out
    except Exception:
        return []
    finally:
        conn.close()


# =========================================================================== #
#  属性提取：定时轮询                                                              #
# =========================================================================== #
# 采集连接的等待时间：宁可本轮失败下一轮再来，也不要把 executor 线程占住几十秒
ATTR_DB_TIMEOUT = 5
# 进程内「表结构已验证」缓存：同一类型 + 同一映射只 ensure 一次
_ATTR_TABLE_READY: dict[tuple, bool] = {}


def _attr_enabled(hass: HomeAssistant) -> bool:
    """属性提取总开关（系统配置 → 属性提取）。默认开启。"""
    return bool(hass.data.get(DOMAIN, {}).get("attr_enabled", True))


def _attr_phase(key: str, interval_min: int) -> int:
    """首次采集的稳定相位（0 ~ interval*60 秒），用于把一批配置打散。"""
    span = max(1, int(interval_min) * 60)
    return int(hashlib.md5(key.encode("utf-8")).hexdigest()[:8], 16) % span


def _parse_daily_times(raw: Any) -> list[tuple[int, int]]:
    """解析已规范化的每日采集时间（'HH:MM,HH:MM'）→ [(h, m), ...]（非法项忽略）。"""
    out: list[tuple[int, int]] = []
    for item in str(raw or "").split(","):
        s = item.strip()
        if ":" not in s:
            continue
        hh, _, mm = s.partition(":")
        try:
            h, m = int(hh), int(mm)
        except ValueError:
            continue
        if 0 <= h <= 23 and 0 <= m <= 59 and (h, m) not in out:
            out.append((h, m))
    return out


def _parse_weekday_set(raw: Any) -> set[int]:
    """解析已规范化的周几串（'0,1,2'，0=周一..6=周日）；空集合 = 每天。"""
    out: set[int] = set()
    for item in str(raw or "").split(","):
        s = item.strip()
        if s.isdigit():
            n = int(s)
            if 0 <= n <= 6:
                out.add(n)
    return out


def _attr_daily_due(
    now_ts: int, tz: int, times: list[tuple[int, int]], weekdays: set[int],
    last_ts: int, last_ok: int, fail_count: int, on_start: bool,
) -> bool:
    """每日指定时间（collect_mode=daily）此刻是否应当采集。

    · 正常到点：当前本地 HH:MM 命中时间点（且今天符合周几），且该分钟尚未采过；
    · 失败重试：上次失败且连续失败 < 3 次、距上次 ≥ 300s，且今天已有时间点到过；
    · 启动/错过补采（on_start）：今天符合周几、已过今天第一个时间点，且今天尚未采集过。
    """
    if not times:
        return False
    now_local = datetime.utcfromtimestamp(int(now_ts) + int(tz) * 3600)
    if weekdays and now_local.weekday() not in weekdays:
        return False
    now_hm = now_local.strftime("%H:%M")
    today = now_local.strftime("%Y-%m-%d")
    time_strs = ["%02d:%02d" % (h, m) for h, m in times]
    if now_hm in time_strs:
        return (not last_ts) or (int(now_ts) - int(last_ts)) >= 55
    first_hm = min(time_strs)
    if now_hm < first_hm:
        return False
    if last_ts:
        last_local = datetime.utcfromtimestamp(int(last_ts) + int(tz) * 3600)
        last_date = last_local.strftime("%Y-%m-%d")
    else:
        last_date = ""
    if (not int(last_ok or 0)) and int(fail_count or 0) < 3 and last_ts:
        return (int(now_ts) - int(last_ts)) >= 300
    if on_start and last_date != today:
        return True
    return False


def _attr_text_to_ts(text, tz_offset: int = 0) -> int:
    """HA 本地时间字符串 → epoch；解析失败返回 0。

    采集写入的是「UTC + tz_offset」的墙钟字符串，这里按同一口径反算，
    不能直接用 strptime().timestamp()（容器 OS 时区可能不是 HA 配置的时区）。
    """
    s = str(text or "").strip()[:19]
    if not s:
        return 0
    try:
        dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return int(dt.timestamp()) - int(tz_offset or 0) * 3600
    except ValueError:
        return 0


def _attr_state_load(db_path: str, pairs: list[tuple[str, str]], tz_offset: int = 0) -> dict:
    """读取采集状态；没有记录的用「数据表最后一条 datetime」作为上次采集时间参考。"""
    out: dict[tuple[str, str], dict] = {}
    if not pairs:
        return out
    conn = open_db(db_path, timeout=ATTR_DB_TIMEOUT)
    try:
        conn.row_factory = sqlite3.Row
        for r in conn.execute(
            f"SELECT entity_id, attr_type, last_ts, last_ok, fail_count "
            f"FROM {TABLE_ATTR_POLL_STATE}"
        ).fetchall():
            out[(r["entity_id"], r["attr_type"])] = {
                "last_ts": int(r["last_ts"] or 0),
                "last_ok": int(r["last_ok"] or 0),
                "fail_count": int(r["fail_count"] or 0),
                "seeded": False,
            }
        for eid, atype in pairs:
            key = (eid, atype)
            if key in out or not atype:
                continue
            ts = 0
            try:
                r = conn.execute(
                    f'SELECT MAX(datetime) AS t FROM "{get_attr_table_name(atype)}" '
                    "WHERE entity_id = ?",
                    (eid,),
                ).fetchone()
                if r and r["t"]:
                    ts = _attr_text_to_ts(r["t"], tz_offset)
            except sqlite3.Error:
                ts = 0  # 孤儿类型：表还没建
            out[key] = {"last_ts": ts, "last_ok": 1, "fail_count": 0, "seeded": True}
        return out
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _attr_state_save(db_path: str, updates: dict) -> None:
    """批量写入采集状态：{(entity_id, attr_type): (last_ts, ok, fail_count)}。"""
    if not updates:
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = open_db(db_path, timeout=ATTR_DB_TIMEOUT)
    try:
        conn.executemany(
            f"INSERT INTO {TABLE_ATTR_POLL_STATE} "
            "(entity_id, attr_type, last_ts, last_ok, fail_count, updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(entity_id, attr_type) DO UPDATE SET "
            "last_ts=excluded.last_ts, last_ok=excluded.last_ok, "
            "fail_count=excluded.fail_count, updated_at=excluded.updated_at",
            [
                (eid, atype, int(ts), int(ok), int(fc), now)
                for (eid, atype), (ts, ok, fc) in updates.items()
            ],
        )
        conn.commit()
    finally:
        conn.close()

def _hass_stopping(hass: HomeAssistant) -> bool:
    """HA 正在停止或集成卸载中：跳过新采集轮次，避免 executor 已关闭时报错。"""
    try:
        if getattr(hass, "is_stopping", False):
            return True
        return bool(hass.data.get(DOMAIN, {}).get("_hds_stopping", False))
    except Exception:  # noqa: BLE001
        return False


async def _async_attr_poll(hass: HomeAssistant, db_path: str, now=None) -> None:
    """每分钟入口：开关检查 + 防重入，再跑一轮采集。"""
    if _hass_stopping(hass):
        return
    if not _attr_enabled(hass):
        return
    if hass.data.get(DOMAIN, {}).get("attr_poll_running"):
        # 上一轮还没跑完（例如某个实体等锁）：直接跳过，避免多轮叠加把线程池占满
        return
    hass.data[DOMAIN]["attr_poll_running"] = True
    try:
        await _attr_poll_round(hass, db_path, now)
    finally:
        hass.data[DOMAIN]["attr_poll_running"] = False


def _attr_collect_batch(db_path: str, jobs: list[tuple[str, str, dict, object]],
                        dt_str: str) -> list[tuple[str, str, int, bool]]:
    """一轮到期属性实体在同一 executor 任务内依次采集（原每实体一次 executor 往返）。

    jobs: [(entity_id, attr_type, cfg, state_obj), ...]
    返回: [(entity_id, attr_type, written, ok), ...]
    """
    results: list[tuple[str, str, int, bool]] = []
    for entity_id, attr_type, cfg, state_obj in jobs:
        try:
            written = _attr_collect_for_entity(db_path, entity_id, cfg, state_obj, dt_str)
            results.append((entity_id, attr_type, int(written or 0), True))
        except Exception:
            lg = get_logger()
            if lg:
                lg.exception("[attr] 属性轮询写入异常 entity_id=%s", entity_id)
            results.append((entity_id, attr_type, 0, False))
    return results


async def _attr_poll_round(hass: HomeAssistant, db_path: str, now=None) -> None:
    """每分钟执行一次：检查哪些 poll 模式的属性实体到了采集时间。"""
    if _hass_stopping(hass):
        return
    now_ts = time.time()

    try:
        attr_entities = await hass.async_add_executor_job(
            _get_all_attr_entities, db_path, (COLLECT_MODE_POLL, COLLECT_MODE_DAILY),
        )
    except Exception as exc:
        if isinstance(exc, RuntimeError) and "Executor shutdown" in str(exc):
            return  # HA 正在关闭默认线程池：正常收尾，不记错误
        local_logger = get_logger()
        if local_logger:
            local_logger.exception("[attr] 获取属性实体列表失败")
        return

    if not attr_entities:
        return

    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)

    # 按类型累计本次采集写入数
    poll_stats: dict[str, int] = {}

    # 读取持久化采集状态（重启后据此延续间隔，不再立刻重采）
    try:
        state_map = await hass.async_add_executor_job(
            _attr_state_load, db_path,
            [(e["entity_id"], e.get("attr_type", "")) for e in attr_entities],
            tz,
        )
    except Exception as exc:
        if isinstance(exc, RuntimeError) and "Executor shutdown" in str(exc):
            return
        state_map = {}
    state_updates: dict[tuple[str, str], tuple[int, int, int]] = {}

    due_jobs: list[tuple[str, str, dict, object]] = []
    pending_meta: dict[tuple[str, str], dict] = {}

    for ent in attr_entities:
        entity_id = ent["entity_id"]
        attr_type = ent.get("attr_type", "")
        interval_min = int(ent.get("collect_interval", 30))
        round_minute = int(ent.get("round_minute", 0))
        dedup_key = f"{entity_id}|{attr_type}"
        key = (entity_id, attr_type)

        st = state_map.get(key) or {}
        last_ts = int(st.get("last_ts") or 0)
        last_ok = int(st.get("last_ok", 1))
        fail_count = int(st.get("fail_count", 0))
        mode = str(ent.get("collect_mode") or COLLECT_MODE_POLL)

        if mode == COLLECT_MODE_DAILY:
            # 每日指定时间：不沿用 poll 的间隔/错峰首采；只把「数据表最后一条」基准落库
            if last_ts and st.get("seeded"):
                state_updates[key] = (last_ts, 1, 0)
            due = _attr_daily_due(
                int(now_ts), int(tz),
                _parse_daily_times(ent.get("collect_time")),
                _parse_weekday_set(ent.get("collect_weekdays")),
                last_ts, last_ok, fail_count,
                bool(int(ent.get("collect_on_start") or 0)),
            )
            if not due:
                continue
        else:
            if interval_min < 1:
                interval_min = 1
            interval_sec = interval_min * 60

            if not last_ts:
                if round_minute:
                    # 整分钟采集：交给分钟对齐决定（新配置最多等一个对齐点）
                    last_ts = int(now_ts - interval_sec)
                else:
                    # 普通间隔：错峰 0~5 分钟内首采
                    last_ts = int(
                        now_ts - interval_sec + _attr_phase(dedup_key, min(interval_min, 5))
                    )
                state_updates[key] = (last_ts, 1, 0)
            elif st.get("seeded"):
                # 首次见到（升级后）：把「数据表最后一条」作为基准持久化，
                # 避免之后每一轮都去 MAX(datetime) 查一遍
                state_updates[key] = (last_ts, 1, 0)

            # 失败重试：连续失败 < 3 次时 5 分钟后再试，之后恢复常规间隔
            retry_sec = 300 if (not last_ok and fail_count < 3) else interval_sec
            if now_ts - last_ts < retry_sec:
                continue
            # 整分钟采集：仍要求分钟对齐（间隔判断已在上面做过）
            if round_minute and datetime.now().minute % interval_min != 0:
                continue

        state_obj = hass.states.get(entity_id)
        if not state_obj:
            continue

        # 收集到期实体，整轮只起一个 executor 任务（原来每个实体一次）
        due_jobs.append((entity_id, attr_type, dict(ent), state_obj))
        pending_meta[key] = {
            "fail_count": fail_count, "dedup_key": dedup_key, "attr_type": attr_type,
        }

    if due_jobs:
        try:
            results = await hass.async_add_executor_job(
                _attr_collect_batch, db_path, due_jobs, dt_str,
            )
        except Exception as exc:
            if isinstance(exc, RuntimeError) and "Executor shutdown" in str(exc):
                return
            _LOGGER.exception("[attr] 属性轮询批量任务异常 count=%d", len(due_jobs))
            results = [(eid, at, 0, False) for eid, at, _cfg, _st in due_jobs]

        local_logger = get_logger()
        for entity_id, attr_type, written, ok in results:
            key = (entity_id, attr_type)
            meta = pending_meta.get(key, {})
            fail_count = int(meta.get("fail_count", 0))
            if ok and written and attr_type:
                poll_stats[attr_type] = poll_stats.get(attr_type, 0) + written
            # 记录本次尝试（成功清零失败计数；失败累计，用于 5 分钟退避）
            state_updates[key] = (
                int(now_ts),
                1 if ok else 0,
                0 if ok else fail_count + 1,
            )
            if local_logger:
                local_logger.debug(
                    "[attr] 采集完成 %s attr_type=%s written=%s dedup_key=%s",
                    entity_id, attr_type, written, meta.get("dedup_key", ""),
                )

    if state_updates:
        try:
            await hass.async_add_executor_job(_attr_state_save, db_path, state_updates)
        except Exception as exc:
            if isinstance(exc, RuntimeError) and "Executor shutdown" in str(exc):
                return
            _LOGGER.debug("[attr] 保存采集状态失败", exc_info=True)

    # 存储本次轮询的按类型统计
    if poll_stats:
        stats = hass.data[DOMAIN].get("_attr_trigger_stats", {})
        for atype, count in poll_stats.items():
            stats[atype] = {"count": count, "time": dt_str}
        hass.data[DOMAIN]["_attr_trigger_stats"] = stats


# =========================================================================== #
#  属性提取：手动触发采集                                                          #
# =========================================================================== #
async def _async_attr_manual_trigger(hass: HomeAssistant, db_path: str,
                                     type_name: str = "") -> dict:
    """手动触发属性采集（立即执行，不受间隔限制）。

    type_name 非空时仅触发该类型下的所有实体，为空则触发全部。
    返回 {"triggered": N, "written": N}。
    """
    local_logger = get_logger()
    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)
    written_total = 0
    triggered = 0
    per_type: dict[str, int] = {}
    state_updates: dict[tuple[str, str], tuple[int, int, int]] = {}

    if local_logger:
        local_logger.info("[attr] 手动触发开始 type_name=%s", type_name or "_all")

    try:
        all_configs = await hass.async_add_executor_job(
            _get_all_attr_entities, db_path,
        )
        if type_name:
            configs = [c for c in all_configs if c.get("attr_type") == type_name]
        else:
            configs = all_configs
    except Exception:
        if local_logger:
            local_logger.exception("[attr] 手动触发获取实体列表失败")
        return {"triggered": 0, "written": 0, "error": "获取实体列表失败"}

    if local_logger:
        local_logger.info(
            "[attr] 手动触发 待处理实体数=%d type_name=%s",
            len(configs), type_name or "_all",
        )

    for cfg in configs:
        eid = cfg.get("entity_id", "")
        if not eid:
            continue
        state_obj = hass.states.get(eid)
        if not state_obj or state_obj.state in ("unavailable", "unknown", None):
            continue
        ok = True
        written = 0
        try:
            written = await hass.async_add_executor_job(
                _attr_collect_for_entity, db_path, eid, cfg, state_obj, dt_str, True,
            )
            written_total += written
            atype = str(cfg.get("attr_type") or "")
            if atype:
                per_type[atype] = per_type.get(atype, 0) + written
        except Exception:
            ok = False
            if local_logger:
                local_logger.exception("[attr] 手动触发采集异常 entity_id=%s", eid)
        # 手动触发也算一次采集，写入状态避免紧接着又被定时轮询采一次
        state_updates[(eid, str(cfg.get("attr_type") or ""))] = (
            int(time.time()), 1 if ok else 0, 0 if ok else 1,
        )
        triggered += 1

    if state_updates:
        try:
            await hass.async_add_executor_job(_attr_state_save, db_path, state_updates)
        except Exception:
            _LOGGER.debug("[attr] 保存手动触发状态失败", exc_info=True)

    # 存储上次触发统计到 hass.data（按类型分别记录，「触发全部」也能刷新各类型）
    if not hass.data.get(DOMAIN):
        hass.data[DOMAIN] = {}
    stats = hass.data[DOMAIN].get("_attr_trigger_stats", {})
    if type_name:
        stats[type_name] = {"count": written_total, "time": dt_str}
    else:
        for tn, cnt in per_type.items():
            stats[tn] = {"count": cnt, "time": dt_str}
        stats["_all"] = {"count": written_total, "time": dt_str}
    hass.data[DOMAIN]["_attr_trigger_stats"] = stats

    if local_logger:
        local_logger.info(
            "[attr] 手动触发结束 type_name=%s triggered=%d written=%d",
            type_name or "_all", triggered, written_total,
        )

    return {"triggered": triggered, "written": written_total}


# =========================================================================== #
#  属性提取：事件触发                                                              #
# =========================================================================== #
async def _async_attr_event(hass: HomeAssistant, db_path: str, entity_id: str,
                             old_state, new_state) -> None:
    """处理 event 模式属性实体的状态变化事件。"""
    if not _attr_enabled(hass):
        return
    if not new_state:
        return

    # 检查 attributes 是否有变化
    if old_state and new_state.attributes == old_state.attributes:
        return  # 无变化，跳过

    # 获取该实体配置（热路径优先内存缓存，配置变更时由 refresh_monitored 重建）
    info_cache = hass.data.get(DOMAIN, {}).get("entity_info_cache")
    if isinstance(info_cache, dict):
        info = info_cache.get(entity_id)
    else:
        try:
            info = await hass.async_add_executor_job(_get_entity_info, db_path, entity_id)
        except Exception:
            return

    if not info or not info["enabled"]:
        return

    category = info.get("category", "")
    if category != CATEGORY_ATTRIBUTE:
        return

    collect_mode = info.get("collect_mode", COLLECT_MODE_POLL)
    if collect_mode != COLLECT_MODE_EVENT:
        return  # poll 模式由定时轮询处理

    attr_type = info.get("attr_type", "")
    if not attr_type:
        return

    # 获取类型定义
    def _get_type_def() -> dict | None:
        conn = open_db(db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                f"SELECT * FROM {TABLE_ATTR_TYPE_DEFS} WHERE type_name = ?",
                (attr_type,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    type_def = await hass.async_add_executor_job(_get_type_def)
    if not type_def:
        return

    # 内置预设（仅通讯模式、按实体 ID 后缀匹配）：实体级没配的项由它兜底
    _preset: dict = {}
    _pfm: dict = {}
    if str(type_def.get("mode") or "") == ATTR_MODE_COMM:
        try:
            from ..comm.comm_presets import detect_preset, preset_field_mapping  # 延迟导入

            _preset = detect_preset(entity_id) or {}
            # 含按实体 ID 动态生成的 my_number（=号码 固定值）
            _pfm = preset_field_mapping(entity_id) if _preset else {}
        except Exception:  # noqa: BLE001 - 预设不可用不影响采集
            _preset, _pfm = {}, {}

    # 合并配置
    cfg = {
        "attr_type": attr_type,
        "mode": type_def.get("mode", ATTR_MODE_FIELDS),
        # 采集节点也支持实体级覆盖（各实体数据形状不同时用各自的节点）
        "array_path": (str(info.get("array_path") or "").strip()
                       or _preset.get("array_path")
                       or type_def.get("array_path", "")),
        # 唯一键 / 去重窗口 / 小数位同样支持实体级覆盖
        "key_field": (str(info.get("key_field") or "").strip()
                      or _preset.get("key_field")
                      or type_def.get("key_field", "")),
        "compare_limit": (int(info.get("compare_limit") or 0)
                          or int(_preset.get("compare_limit") or 0)
                          or int(type_def.get("compare_limit") or 30)),
        "decimal_places": (int(info.get("decimal_places"))
                           if info.get("decimal_places") is not None
                           and int(info.get("decimal_places")) >= -1
                           else None),
        # 实体级「自动回填」开关（默认开）
        "autofill": int(info.get("autofill", 1) or 0),
        # 实体级映射优先 → 内置预设 → 类型级
        "field_mapping": (str(info.get("field_mapping") or "").strip()
                          or (json.dumps(_pfm, ensure_ascii=False) if _pfm else "")
                          or type_def.get("field_mapping", "")),
        "field_types": (str(info.get("field_types") or "").strip()
                        or type_def.get("field_types", "")),
        "extra_fields": type_def.get("extra_fields", ""),
        "extra_json_nodes": type_def.get("extra_json_nodes", ""),
        "room": info.get("room", ""),
        "friendly_name": info.get("friendly_name", ""),
        "collect_interval": info.get("collect_interval", 30),
    }

    tz = _get_timezone(hass)
    dt_str = _get_local_now_str(tz)

    local_logger = get_logger()
    if local_logger:
        local_logger.info(
            "[attr] 事件触发 entity_id=%s type=%s mode=%s dt=%s",
            entity_id, attr_type, cfg["mode"], dt_str,
        )

    try:
        await hass.async_add_executor_job(
            _attr_collect_for_entity, db_path, entity_id, cfg, new_state, dt_str,
        )
    except Exception:
        if local_logger:
            local_logger.exception("[attr] 事件写入异常 entity_id=%s", entity_id)
