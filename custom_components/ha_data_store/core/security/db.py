"""统一 SQLite 访问闸门：表分类 + 只读 authorizer。

关键原则：
- 内部/配置/密钥表的判定只有这一份（api_base._is_internal_table 委托到此）；
- 动态 SQL 只允许通过 connect_readonly() 执行，安全边界由 SQLite
  authorizer 强制执行，不依赖字符串/正则去“猜” SQL 语义；
- check_sql_internal_tables() 仍保留为早期提示/兼容入口，但采用严格
  token 扫描（引号包裹的标识符也会被识别）。
"""
from __future__ import annotations

import re
import sqlite3

# 内部/配置/密钥表（禁止动态 SQL 与普通数据接口访问）
# 命名约定：*_configs / *_type_defs 也由 is_internal_table() 统一拦截。
INTERNAL_TABLES = frozenset({
    "entity_configs",
    "entity_groups",
    "entity_group_members",
    "entity_groups_meta",
    "device_types",
    "custom_routes",
    "api_endpoints",
    "attr_type_defs",
    "attr_poll_state",
    "export_configs",
    "file_source_configs",
    "api_source_configs",
    "api_keys",
    "api_settings",
    "daily_stats_configs",
    "event_store_configs",
    "footprint_configs",
    "comm_tokens",
    "push_targets",
    "bridge_connections",
    "bridge_entities",
    "ph_users",
    "ph_ingest_rules",
    "ph_metrics",
    "ph_metric_refs",
    "ph_sources",
    "bill_hub_users",
    "bill_hub_sources",
    "trusted_devices",
    "security_unlocks",
    "vacuum_type_defs",
    "vacuum_configs",
    "power_meter_configs",
    "xiaoai_configs",
    "printer_configs",
    "helper_entities",
    "virtual_devices",
    "metrics_catalog",
    "db_viewer_calc_backups",
    "db_viewer_calc_backup_rows",
})

# 动态 SQL 里连 schema 元数据也不开放（由网关提供目录/元数据接口）
SCHEMA_TABLES = frozenset({
    "sqlite_master", "sqlite_schema", "sqlite_temp_master",
    "sqlite_temp_schema", "sqlite_sequence",
})

_BLOCKED_FUNCTIONS = frozenset({
    "load_extension", "writefile", "readfile", "edit", "fts3_tokenizer",
    "zipfile", "sqlar_compress", "sqlar_uncompress",
})

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def is_internal_table(name: str) -> bool:
    """判断是否为内部/配置表（大小写不敏感，目录/构造器/所有读写入口共用）。"""
    if not name:
        return True
    low = str(name).strip().lower()
    if low.startswith("sqlite_") or low.startswith("_sqlite_"):
        return True
    if low.endswith("_configs") or low.endswith("_type_defs"):
        return True
    return low in INTERNAL_TABLES


def assert_user_table(name: str) -> str:
    """统一内部表门禁：所有 SQL/DDL/CSV/路由/指标入口必须调用。"""
    s = str(name or "").strip()
    if not s or is_internal_table(s):
        raise ValueError(f"禁止访问内部表 '{s[:60]}'")
    return s


def check_sql_internal_tables(sql: str) -> None:
    """裸 SQL 的早期拒绝：任何内部表名（含引号包裹）一律拒绝。

    注意：这是友好预检，不是唯一安全边界；真正边界由 authorizer 强制。
    不再剥除引号内容——SQLite 把双引号/反引号/方括号以及表名位置的
    单引号都当作标识符，旧的正则会放行 `SELECT * FROM "api_keys"`。
    """
    for token in _TOKEN_RE.findall(str(sql or "")):
        if is_internal_table(token):
            raise ValueError(f"禁止访问内部表 '{token}'")


def _is_denied_read_table(table: str) -> bool:
    low = str(table or "").strip().lower()
    if not low:
        return False
    return is_internal_table(low) or low in SCHEMA_TABLES


def _authorizer(action: int, arg1, arg2, dbname, source):  # noqa: ANN001
    """只读连接 authorizer：仅允许 SELECT/READ/安全函数/递归。

    任何写动作、PRAGMA、ATTACH/DETACH、内部表与 sqlite schema 读取均拒绝。
    """
    ok = sqlite3.SQLITE_OK
    deny = sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_READ:
        return deny if _is_denied_read_table(str(arg1 or "")) else ok
    if action == sqlite3.SQLITE_FUNCTION:
        fn = str(arg2 or "").strip().lower()
        return deny if fn in _BLOCKED_FUNCTIONS else ok
    if action in (
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_RECURSIVE,
    ):
        return ok
    # 其他一切动作（写、DDL、PRAGMA、ATTACH/DETACH、事务等）在只读网关中拒绝
    return deny


def connect_readonly(db_path: str, *, timeout: float = 30.0) -> sqlite3.Connection:
    """创建一个启用内部表拦截的只读连接。

    调用方负责 close；row_factory 默认 sqlite3.Row（与既有 SQL 入口一致）。
    """
    conn = sqlite3.connect(db_path, timeout=timeout)
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.row_factory = sqlite3.Row
        conn.set_authorizer(_authorizer)
        return conn
    except Exception:
        conn.close()
        raise


def connect_query_only(db_path: str, *, timeout: float = 30.0) -> sqlite3.Connection:
    """只读兜底连接：启用 `PRAGMA query_only=ON`（允许读取内部元数据表）。

    仅用于既有静态 SQL 的只读路径（G2 存量收敛）：任何写操作被 SQLite 层拒绝；
    但它**不启用内部表 authorizer**（旧只读模块需要读 entity_configs 等元数据表），
    因此绝不允许用于「表名/列名来自请求」的动态 SQL——动态 SQL 仍必须走
    `connect_readonly()` 或先做表名/列名白名单校验。
    """
    conn = sqlite3.connect(db_path, timeout=timeout)
    try:
        conn.execute("PRAGMA query_only=ON")
        return conn
    except Exception:
        conn.close()
        raise


def connect_app(db_path: str, *, timeout: float = 30.0) -> sqlite3.Connection:
    """应用写连接：仅允许写 USER_DATA 表，内部表读写一律拒绝。

    目前用于未来迁移；已启用 authorizer 防误写内部表，但仍需业务权限层控制。
    """
    conn = sqlite3.connect(db_path, timeout=timeout)
    try:
        conn.row_factory = sqlite3.Row

        def _auth(action, arg1, arg2, dbname, source):  # noqa: ANN001
            if action in (sqlite3.SQLITE_READ, sqlite3.SQLITE_INSERT,
                          sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                table = str(arg1 or "")
                low = table.strip().lower()
                if low in SCHEMA_TABLES or is_internal_table(low) or low == "sqlite_sequence":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_FUNCTION:
                return (sqlite3.SQLITE_DENY
                        if str(arg2 or "").strip().lower() in _BLOCKED_FUNCTIONS
                        else sqlite3.SQLITE_OK)
            if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE,
                          sqlite3.SQLITE_TRANSACTION):
                return sqlite3.SQLITE_OK
            # DDL / PRAGMA / ATTACH 等仍拒绝
            return sqlite3.SQLITE_DENY

        conn.set_authorizer(_auth)
        return conn
    except Exception:
        conn.close()
        raise


def list_allowed_tables(conn: sqlite3.Connection) -> list[str]:
    """网关元数据接口：列出可被动态 SQL 访问的表（不含内部/schema）。"""
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
    except sqlite3.Error:
        return []
    return [str(r[0]) for r in rows if not is_internal_table(r[0])]
