"""设备类「UI 表单配置」扩展字段的集中管理。

兼容原有批量配置：`房间, 设备名称, 实体ID, 功率` 完全不变，
本模块只给 `entity_configs` 加可选列，老配置全部走默认值。

新增列：
  on_values         TEXT    JSON 数组，自定义 on 状态值集合（空=按域默认）
  off_values        TEXT    JSON 数组，自定义 off 状态值集合（空=按域默认）
  state_change_mode INTEGER 1=任意状态变化即记一次开关（on_time=off_time）
  state_attr_path   TEXT    点分路径，从实体属性提取此刻值写入 device_history.state_attr
  power_live_entity TEXT    实时功率实体（W），与 power_entity（累计用电量 kWh）区分
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from ...const import TABLE_ENTITY_CONFIGS

EXTRA_COLS: tuple[tuple[str, str, str], ...] = (
    ("on_values", "'[]'", "TEXT"),
    ("off_values", "'[]'", "TEXT"),
    ("state_change_mode", "0", "INTEGER"),
    ("state_attr_path", "''", "TEXT"),
    ("power_live_entity", "''", "TEXT"),
    # 勾选后：开关机记录把该次状态变化的实体 state 写入 device_history.entity_state
    ("record_entity_state", "0", "INTEGER"),
    # ── 三个记录字段各自的「来源实体 + 延迟秒」──
    #   留空 = 取设备自己的实体；三组互相独立，可以分别指向不同实体
    #   延迟：设备开关瞬间，其它实体可能还没更新 → 延迟 N 秒再取值
    ("state_attr_source_entity", "''", "TEXT"),
    ("state_attr_delay_sec", "0", "INTEGER"),
    ("on_state_source_entity", "''", "TEXT"),
    ("on_state_delay_sec", "0", "INTEGER"),
    ("off_state_source_entity", "''", "TEXT"),
    ("off_state_delay_sec", "0", "INTEGER"),
    # 设备类型（大 / 小）：code 对应 device_types 表；默认空 = 未分类
    ("device_type", "''", "TEXT"),
    ("device_subtype", "''", "TEXT"),
    # 设备图标（mdi:xxx）：前端按类型推荐/选择，可自定义；空 = 未设置
    ("device_icon", "''", "TEXT"),
    # 每日指定时间采集（collect_mode=daily）：时间列表 HH:MM（多个逗号分隔）、
    # 周几限制（0=周一..6=周日，空=每天）、启动/错过补采（0/1）
    ("collect_time", "''", "TEXT"),
    ("collect_weekdays", "''", "TEXT"),
    ("collect_on_start", "0", "INTEGER"),
)


def ensure_device_ui_cols(conn: sqlite3.Connection) -> None:
    """幂等补齐新列（老库升级不丢数据）。"""
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({TABLE_ENTITY_CONFIGS})")}
    for col, default, typ in EXTRA_COLS:
        if col not in have:
            conn.execute(
                f"ALTER TABLE {TABLE_ENTITY_CONFIGS} ADD COLUMN {col} {typ} NOT NULL DEFAULT {default}"
            )


def encode_values(v: Any) -> str:
    """把前端传来的数组/逗号字符串统一存成 JSON 数组字符串。"""
    if isinstance(v, list):
        items = [str(x).strip() for x in v if str(x).strip()]
    elif isinstance(v, str):
        s = v.strip()
        if not s:
            items = []
        elif s.startswith("["):
            try:
                parsed = json.loads(s)
                items = [str(x).strip() for x in parsed if str(x).strip()] if isinstance(parsed, list) else []
            except Exception:
                items = [x.strip() for x in s.split(",") if x.strip()]
        else:
            items = [x.strip() for x in s.split(",") if x.strip()]
    else:
        items = []
    return json.dumps(items, ensure_ascii=False)


def decode_values(v: Any) -> set[str]:
    """读回自定义状态值集合（大小写不敏感比较时统一 lower）。"""
    if isinstance(v, list):
        return {str(x).strip().lower() for x in v if str(x).strip()}
    s = str(v or "").strip()
    if not s:
        return set()
    try:
        parsed = json.loads(s)
        if isinstance(parsed, list):
            return {str(x).strip().lower() for x in parsed if str(x).strip()}
    except Exception:
        pass
    return {x.strip().lower() for x in s.split(",") if x.strip()}


def normalize_power_config(power_rating: Any, power_live_entity: Any,
                           power_entity: Any) -> tuple[float, str, str, str]:
    """用电量配置三选一归一化。

    三者语义互斥：
      · 固定功率(W)         恒定功率，按开机时长积分
      · 实时功率实体(W)     每分钟读瞬时功率积分
      · 累计用电量实体(kWh) 累计表读数，关机差值算本次用量
    同时配会打架 → 按固定优先级只保留一个：
      固定功率 > 实时功率实体 > 累计用电量实体

    返回 (power_rating, power_live_entity, power_entity, 冲突说明)
    """
    try:
        rating = float(power_rating or 0)
    except (TypeError, ValueError):
        rating = 0.0
    live = str(power_live_entity or "").strip()
    entity = str(power_entity or "").strip()

    conflict = ""
    if rating > 0 and (live or entity):
        conflict = "固定功率"
        live = ""
        entity = ""
    elif live and entity:
        conflict = "实时功率实体"
        entity = ""
    return rating, live, entity, conflict


def extract_attr_path(attrs: dict | None, path: str, state: str = "") -> str:
    """按点分路径从实体取值，序列化成 JSON 存进 state_attr。

    · path 为空 / `$state` / `state` → 取**顶层状态值**（如 off / on / 22.5）
      （state 不在 attributes 里，必须单独传进来）
    · 其它路径 → 从 attributes 里按点分路径取（支持 dict 与数组下标）
    · 取不到 → 返回空串（不写）
    """
    p = str(path or "").strip()
    if p in ("", "$state", "state", "$attr.state"):
        if state == "" or state is None:
            return ""
        try:
            return json.dumps(state, ensure_ascii=False)
        except Exception:
            return ""
    if not attrs:
        return ""
    cur: Any = attrs
    for part in p.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, (list, tuple)) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if idx < len(cur) else None
        else:
            return ""
    if cur is None:
        return ""
    try:
        return json.dumps(cur, ensure_ascii=False)
    except Exception:
        return ""
