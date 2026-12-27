"""查询构建器：把前端 JSON 条件编译成参数化 SQL（_bv2_* 系列）。

职责
----
- `_bv2_build` / `_bv2_execute`：解析「列 / 条件 / 排序 / 分页 / 聚合」描述 → 生成 SQL → 执行；
- `_bv2_validate` / `_bv2_check_field` / `_bv2_columns` / `_bv2_param_schema`：
  字段白名单校验（拒绝内部表）与参数模型；
- `_compile_condition` / `_compile_builder_query`：条件表达式编译（`=` `!=` `>` `<` `in` `like`…）；
- `_coerce_param_value` / `_is_named_param` / `_sql_literal`：参数值转换与字面量处理；
- `_route_sql_limit_guard` / `_collect_route_params`：动态路由的 LIMIT 保护与参数收集；
- `_builder_catalog`：可用表/字段目录（给前端「查询构建器」下拉用）。

调用方
------
`http_api.QueryView`、`CustomRoutesView`、`DynamicRouterView`、`RoutesTestView`、
`ExtApiView` / `ExtApiManageView` / `ExtApiTestView`。

依赖
----
api_base（`_is_internal_table` / `_table_columns`）、const（TABLE_DEVICE_HISTORY）

维护提示
--------
1. 所有 SQL 必须走参数化（`?` 占位）；`_sql_literal` 只用于无法参数化的标识符（表名/列名），
   它内部有引号转义，不要绕过它直接拼；
2. 改这里等于改「万能查询」核心，务必回归 `QueryView`（/api/ha_data_store/query）与动态路由。
"""
from __future__ import annotations

import json
import re
import sqlite3

from ...core.api_base import _is_internal_table, _table_columns
from ...core.security import db as _sec_db
from ...const import TABLE_DEVICE_HISTORY

# 构造器共享常量（原定义在 http_api.py，移至此避免循环导入）
_BUILDER_AGGS = {"avg", "min", "max", "sum", "count"}
_BUCKET_EXPRS = {"year": 4, "month": 7, "day": 10, "hour": 13, "minute": 16}
_CTRL_TYPE_MAP = {
    "text": "text", "number": "real", "integer": "integer", "real": "real",
    "bool": "bool", "list": "list", "like": "like", "select": "text",
    "datetime": "datetime", "date": "date", "time": "time",
}
_AGG_WHITELIST = {"sum", "avg", "max", "min", "count"}
_BV2_OPS = {
    "eq", "neq", "gt", "gte", "lt", "lte",
    "like", "not_like", "in", "between",
    "null", "notnull", "is_null", "is_not_null", "empty", "notempty",
}


def _sql_literal(value) -> str:
    """把 Python 值格式化为安全的 SQL 字面量（用于固定条件值，非用户输入拼接）。"""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return repr(value)
    text = str(value)
    return "'" + text.replace("'", "''") + "'"


def _builder_catalog(db_path: str) -> list[dict]:
    """返回可查询表目录（分组），供前端查询构造器选表。"""
    conn = _sec_db.connect_query_only(db_path, timeout=30)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        names = [r[0] for r in rows]
        groups = {
            "env": {"key": "env", "label": "🌡️ 环境传感器", "tables": []},
            "attr": {"key": "attr", "label": "📊 属性提取", "tables": []},
            "device_history": {"key": "device_history", "label": "📡 设备历史", "tables": []},
            "other": {"key": "other", "label": "🗂️ 其它/自定义数据", "tables": []},
        }
        for name in names:
            if _is_internal_table(name):
                continue
            if name.startswith("env_"):
                key = "env"
            elif name.startswith("attr_"):
                key = "attr"
            elif name == TABLE_DEVICE_HISTORY:
                key = "device_history"
            else:
                key = "other"
            try:
                cnt = conn.execute(
                    f"SELECT COUNT(*) FROM [{name}]"
                ).fetchone()[0]
            except Exception:
                cnt = 0
            # 列信息（构造器选字段用）
            try:
                col_rows = conn.execute(f'PRAGMA table_info("{name}")').fetchall()
                columns = [{"name": c[1], "type": c[2]} for c in col_rows]
            except Exception:
                columns = []
            groups[key]["tables"].append({"name": name, "count": cnt, "columns": columns})
        result = []
        for g in groups.values():
            if g["tables"]:
                result.append(g)
        return result
    finally:
        conn.close()


def _is_named_param(value) -> str | None:
    """若 value 是命名占位符(:xxx)则返回 xxx，否则返回 None。"""
    if isinstance(value, str):
        m = re.fullmatch(r"[:@$]([A-Za-z_][A-Za-z0-9_]*)", value.strip())
        if m:
            return m.group(1)
    return None


def _coerce_param_value(param_type: str, raw_value) -> str:
    """按参数类型规范化运行时传入的 URL 值。

    对 'list' 类型（IN 条件）把逗号分隔值转成 JSON 数组文本供 json_each 展开。
    """
    raw = "" if raw_value is None else str(raw_value)
    if param_type == "list":
        if raw == "":
            return "[]"
        if raw.strip().startswith("["):
            return raw
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        try:
            return json.dumps(parts, ensure_ascii=False)
        except Exception:
            return "[]"
    return raw


def _compile_condition(field: str, op: str, value) -> str:
    """把单个条件编译成 SQL 片段。

    value 若为以 ':' 开头的命名占位符（如 :entity_id）则保留占位符（运行时由 URL 绑定）；
    否则视为固定字面量，内部转义后内嵌。
    """
    op = (op or "eq").lower()
    qfield = f'"{field}"'
    if op in ("null", "is_null"):
        return f"{qfield} IS NULL"
    if op in ("notnull", "is_not_null"):
        return f"{qfield} IS NOT NULL"
    if op in ("eq", "neq", "gt", "lt", "gte", "lte"):
        if _is_named_param(value):
            placeholder = ":" + _is_named_param(value)
        else:
            placeholder = _sql_literal(value)
        op_sql = {"eq": "=", "neq": "!=", "gt": ">", "lt": "<", "gte": ">=", "lte": "<="}[op]
        return f"{qfield} {op_sql} {placeholder}"
    if op in ("like", "not_like"):
        if _is_named_param(value):
            placeholder = ":" + _is_named_param(value)
        else:
            placeholder = _sql_literal(value)
        sql_op = "LIKE" if op == "like" else "NOT LIKE"
        return f"{qfield} {sql_op} {placeholder}"
    if op == "in":
        # 命名参数：运行时绑定逗号分隔/JSON 数组，用 json_each 展开为行
        np = _is_named_param(value)
        if np:
            return f"{qfield} IN (SELECT value FROM json_each(:{np}))"
        items = value if isinstance(value, (list, tuple)) else str(value).split(",")
        parts = []
        for it in items:
            it = str(it).strip()
            parts.append(_sql_literal(it))
        if not parts:
            raise ValueError("IN 条件值不能为空")
        return f"{qfield} IN ({', '.join(parts)})"
    if op == "between":
        if not isinstance(value, (list, tuple)) or len(value) < 2:
            raise ValueError("BETWEEN 条件需要两个值")
        lo = str(value[0]).strip()
        hi = str(value[1]).strip()
        if lo.startswith(":") or hi.startswith(":"):
            raise ValueError("BETWEEN 条件暂不支持命名参数，请使用固定值")
        return f"{qfield} BETWEEN {_sql_literal(lo)} AND {_sql_literal(hi)}"
    raise ValueError(f"不支持的条件运算符 '{op}'")


def _compile_builder_query(query_def: dict, db_path: str, default_limit: int = 1000) -> str:
    """把构造器提交的 query_def 编译为参数化 SELECT SQL（只读、白名单）。

    返回的 SQL 使用 :name 占位符（供运行时 URL 绑定），无用户字符串直接拼接。
    """
    table = (query_def.get("table") or "").strip()
    if not table:
        raise ValueError("未指定数据表")
    if _is_internal_table(table):
        raise ValueError(f"表 '{table}' 为内部表，不允许通过查询构造器访问")

    columns = {c["name"]: c["type"] for c in _table_columns(db_path, table)}
    if not columns:
        raise ValueError(f"数据表 '{table}' 不存在")

    def _check_field(field: str) -> None:
        if field not in columns:
            raise ValueError(f"字段 '{field}' 不存在于表 '{table}'")

    conditions = query_def.get("conditions") or []
    where_sql = []
    for cond in conditions:
        field = (cond.get("field") or "").strip()
        if not field:
            continue
        _check_field(field)
        where_sql.append(_compile_condition(field, cond.get("op"), cond.get("value")))
    where_clause = (" WHERE " + " AND ".join(where_sql)) if where_sql else ""

    try:
        limit = int(query_def.get("limit") or default_limit)
    except (TypeError, ValueError):
        limit = default_limit
    limit = max(1, min(limit, 2000))

    mode = query_def.get("mode") or "detail"

    if mode == "aggregate":
        funcs = query_def.get("aggregate", {}).get("funcs") or []
        if not funcs:
            raise ValueError("聚合模式至少需要一个聚合函数")
        bucket = (query_def.get("aggregate", {}).get("bucket") or "").strip().lower()
        time_col = (query_def.get("aggregate", {}).get("timeColumn") or "datetime").strip()
        if bucket and bucket not in _BUCKET_EXPRS:
            raise ValueError(f"不支持的分桶粒度 '{bucket}'，可选: " + "/".join(_BUCKET_EXPRS.keys()))
        if bucket:
            _check_field(time_col)

        sel_parts = []
        group_parts = []
        if bucket:
            n = _BUCKET_EXPRS[bucket]
            expr = f"substr([{time_col}],1,{n})"
            sel_parts.append(f"{expr} AS bucket")
            group_parts.append(expr)
        for f in funcs:
            col = (f.get("col") or "").strip()
            fn = (f.get("fn") or "").strip().lower()
            if not col or not fn:
                raise ValueError("聚合函数缺少字段或函数名")
            _check_field(col)
            if fn not in _BUILDER_AGGS:
                raise ValueError(f"不支持的聚合函数 '{fn}'，可选: " + "/".join(sorted(_BUILDER_AGGS)))
            ctype = (columns.get(col) or "TEXT").upper()
            if fn in ("avg", "sum") and "INT" not in ctype and "REAL" not in ctype and "NUM" not in ctype and "BOOL" not in ctype and ctype != "DOUBLE":
                raise ValueError(f"字段 '{col}' 类型 {ctype} 不支持 {fn.upper()} 聚合，仅数值字段可用")
            alias = (f.get("alias") or f"{fn}_{col}")
            alias = re.sub(r"[^A-Za-z0-9_]", "_", alias) or "v"
            sel_parts.append(f"{fn.upper()}([{col}]) AS [{alias}]")
        # 排序
        order = ""
        order_by = query_def.get("orderBy") or []
        for ob in order_by[:1]:
            if (ob.get("field") or "").strip() == "bucket" and bucket:
                direction = "ASC" if str(ob.get("dir", "ASC")).upper() != "DESC" else "DESC"
                order = f" ORDER BY bucket {direction}"
                break
        if not order and bucket:
            order = " ORDER BY bucket ASC"
        group_sql = (f" GROUP BY {', '.join(group_parts)}") if group_parts else ""
        return f"SELECT {', '.join(sel_parts)} FROM [{table}]{where_clause}{group_sql}{order}"
    # detail 明细模式
    fields = query_def.get("fields") or []
    fields = [str(x).strip() for x in fields if str(x).strip()]
    if not fields:
        raise ValueError("明细模式至少选择一个字段")
    for f in fields:
        _check_field(f)
    sel = ", ".join(f"[{f}]" for f in fields)
    order = ""
    order_by = query_def.get("orderBy") or []
    if order_by:
        parts = []
        for ob in order_by[:2]:
            field = (ob.get("field") or "").strip()
            if not field:
                continue
            _check_field(field)
            direction = "DESC" if str(ob.get("dir", "DESC")).upper() == "DESC" else "ASC"
            parts.append(f"[{field}] {direction}")
        if parts:
            order = " ORDER BY " + ", ".join(parts)
    return f"SELECT {sel} FROM [{table}]{where_clause}{order} LIMIT {limit}"


def _collect_route_params(sql: str) -> list[str]:
    """从 SQL 提取命名占位符（:name/@name/$name），去重保序。"""
    tokens = re.findall(r"[:@$]([A-Za-z_][A-Za-z0-9_]*)", sql or "")
    names = []
    for t in tokens:
        if t not in names:
            names.append(t)
    return names


def _route_sql_limit_guard(sql: str, max_rows: int) -> str:
    """若 SQL 顶层没有 LIMIT，则追加安全上限（仅用于防御性兜底）。"""
    if not sql:
        return sql
    stripped = sql.rstrip().rstrip(";").strip()
    tail_match = re.search(r"\bLIMIT\s+\d+\s*$", stripped, re.IGNORECASE)
    if tail_match:
        return stripped + ";"
    return f"{stripped} LIMIT {max_rows};"


def _bv2_columns(db_path: str, table: str) -> dict[str, str]:
    if _is_internal_table(table):
        raise ValueError(f"表 '{table}' 为内部表，不允许访问")
    cols = {c["name"]: c["type"] for c in _table_columns(db_path, table)}
    if not cols:
        raise ValueError(f"数据表 '{table}' 不存在")
    return cols


def _bv2_check_field(cols: dict[str, str], field: str) -> str:
    if not field or field not in cols:
        raise ValueError(f"字段 '{field}' 不存在于当前数据表")
    return field


def _bv2_is_numeric_type(ctype: str) -> bool:
    up = (ctype or "").upper()
    return any(t in up for t in ("INT", "REAL", "NUM", "DOUBLE", "BOOL"))


def _bv2_resolve(values: dict, param: str, default: str, required: bool) -> str | None:
    """返回参数实际值（URL 传入 > 默认值）；None=应跳过；空且必填会由调用方报错。"""
    if param:
        raw = values.get(param)
        if raw is not None and raw != "":
            return str(raw)
    if default not in (None, ""):
        return str(default)
    if required:
        raise ValueError(f"缺少必填参数 '{param}'（未传且无默认值）")
    return None


def _bv2_build(qd: dict, db_path: str, values: dict, max_rows: int) -> dict:
    """构造 rev2 查询的全部 SQL 与绑定参数。返回:
        {main, binds, count_sql, aggs:[(label, sql)]}
    只校验与生成，不执行。
    """
    table = str(qd.get("table") or "").strip()
    if not table:
        raise ValueError("未指定数据表")
    cols = _bv2_columns(db_path, table)

    # 输出列
    select_def = qd.get("select")
    if select_def:
        sel_parts = [_bv2_check_field(cols, str(c)) for c in select_def if str(c).strip()]
        if not sel_parts:
            raise ValueError("输出字段列表为空")
        sel_sql = ", ".join(f'[{c}]' for c in sel_parts)
    else:
        sel_sql = "*"

    # 过滤
    wheres: list[str] = []
    binds: dict[str, str] = {}
    bind_idx = 0

    def _bind(raw_value: str) -> str:
        nonlocal bind_idx
        bind_idx += 1
        pn = f"p{bind_idx}"
        binds[pn] = raw_value
        return f":{pn}"

    for f in qd.get("filters") or []:
        if not isinstance(f, dict):
            continue
        col = _bv2_check_field(cols, str(f.get("column") or ""))
        qfield = f"[{col}]"
        op = str(f.get("op") or "eq").strip().lower()
        control = str(f.get("control") or "text").lower()
        fixed = bool(f.get("fixed", False))
        value = str(f.get("value") or "")

        if op in ("null", "is_null", "empty"):
            wheres.append(f"{qfield} IS NULL")
            continue
        if op in ("notnull", "is_not_null", "notempty"):
            wheres.append(f"{qfield} IS NOT NULL")
            continue

        if fixed:
            if op in ("in",):
                items = [i.strip() for i in value.split(",") if i.strip()]
                if not items:
                    continue
                wheres.append(f"{qfield} IN ({', '.join(_sql_literal(i) for i in items)})")
                continue
            if op == "between":
                parts = [p.strip() for p in value.split(",") if p.strip()]
                if len(parts) < 2:
                    continue
                wheres.append(f"{qfield} BETWEEN {_sql_literal(parts[0])} AND {_sql_literal(parts[1])}")
                continue
            if not value:
                continue
            if op in ("like", "not_like"):
                sqlop = "LIKE" if op == "like" else "NOT LIKE"
                wheres.append(f"{qfield} {sqlop} {_sql_literal(value)}")
                continue
            opr = {"eq": "=", "neq": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}.get(op)
            if opr:
                wheres.append(f"{qfield} {opr} {_sql_literal(value)}")
            continue

        # 动态传参
        param = str(f.get("param") or "").strip()
        if not param:
            continue
        if op == "between":
            p1 = _bv2_resolve(values, param, str(f.get("default") or ""), bool(f.get("required")))
            p2 = _bv2_resolve(
                values,
                str(f.get("param2") or param + "_to"),
                str(f.get("default2") or ""),
                bool(f.get("required")),
            )
            if p1 is None or p2 is None:
                continue  # 非必填缺值 → 该区间条件自动跳过
            b1, b2 = _bind(p1), _bind(p2)
            wheres.append(f"{qfield} BETWEEN {b1} AND {b2}")
            continue
        raw_v = _bv2_resolve(values, param, str(f.get("default") or ""), bool(f.get("required")))
        if raw_v is None:
            continue
        if op in ("like", "not_like"):
            sqlop = "LIKE" if op == "like" else "NOT LIKE"
            wheres.append(f"{qfield} {sqlop} {_bind(raw_v)}")
            continue
        if op == "in":
            json_list = _coerce_param_value("list", raw_v)
            wheres.append(f"{qfield} IN (SELECT value FROM json_each({_bind(json_list)}))")
            continue
        opr = {"eq": "=", "neq": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}.get(op)
        if opr:
            wheres.append(f"{qfield} {opr} {_bind(raw_v)}")
    where_sql = (" WHERE " + " AND ".join(wheres)) if wheres else ""

    # 排序
    order_sql = ""
    order_def = qd.get("order")
    if isinstance(order_def, dict) and order_def.get("column"):
        oc = _bv2_check_field(cols, str(order_def["column"]))
        odir = "DESC" if str(order_def.get("dir", "ASC")).upper() == "DESC" else "ASC"
        order_sql = f" ORDER BY [{oc}] {odir}"

    # 上限
    try:
        limit = int(qd.get("limit") or max_rows)
    except (TypeError, ValueError):
        limit = max_rows
    limit = max(1, min(limit, max_rows))

    main = f"SELECT {sel_sql} FROM [{table}]{where_sql}{order_sql} LIMIT {limit}"

    # 汇总
    summary = qd.get("summary") or {}
    count_sql = None
    aggs: list[tuple[str, str]] = []
    if summary.get("count"):
        count_sql = f"SELECT COUNT(*) FROM [{table}]{where_sql}"
    for a in summary.get("aggs") or []:
        if not isinstance(a, dict):
            continue
        agg = str(a.get("agg") or "").lower()
        col = str(a.get("column") or "")
        if agg not in _AGG_WHITELIST:
            continue
        _bv2_check_field(cols, col)
        if agg in ("sum", "avg") and not _bv2_is_numeric_type(cols[col]):
            raise ValueError(f"字段 '{col}' 非数值列，不支持 {agg.upper()}")
        label = re.sub(r"[^A-Za-z0-9_]", "_", f"{agg}_{col}") or "agg"
        aggs.append((label, f"{agg.upper()}([{col}])"))
    return {"main": main, "binds": binds, "count_sql": count_sql,
            "aggs": aggs, "where": where_sql}


def _bv2_execute(db_path: str, qd: dict, values: dict, max_rows: int = 2000) -> dict:
    """编译并执行 rev2 构造定义（executor 内调用）。返回查询结果与汇总。"""
    plan = _bv2_build(qd, db_path, values, max_rows=max_rows)
    # 统一只读 SQL 闸门：authorizer 阻止内部表/schema/写操作
    conn = _sec_db.connect_readonly(db_path, timeout=30)
    try:
        cursor = conn.execute(plan["main"], plan["binds"])
        rows = cursor.fetchall()
        columns = [d[0] for d in cursor.description] if cursor.description else []
        count = None
        agg_vals = {}
        if plan["count_sql"]:
            cnt = conn.execute(plan["count_sql"], plan["binds"]).fetchone()
            count = cnt[0] if cnt else 0
        for label, agg_sql in plan["aggs"]:
            sql = f"SELECT {agg_sql} AS v FROM [{qd['table']}]{plan['where']}"
            row = conn.execute(sql, plan["binds"]).fetchone()
            agg_vals[label] = row["v"] if row is not None else None
        return {
            "sql": plan["main"], "columns": columns,
            "rows": [dict(r) for r in rows], "count": count,
            "aggs": agg_vals,
        }
    finally:
        conn.close()


def _bv2_validate(qd: dict, db_path: str) -> None:
    """保存前严格校验 v2 定义（表/列/操作符/聚合白名单），不解析参数。"""
    table = str(qd.get("table") or "").strip()
    if not table:
        raise ValueError("未指定数据表")
    cols = _bv2_columns(db_path, table)
    for c in (qd.get("select") or []):
        if str(c).strip():
            _bv2_check_field(cols, str(c))
    for f in qd.get("filters") or []:
        if not isinstance(f, dict):
            raise ValueError("过滤条件格式错误")
        col = str(f.get("column") or "").strip()
        if not col:
            raise ValueError("过滤条件缺少字段")
        _bv2_check_field(cols, col)
        op = str(f.get("op") or "eq").lower()
        if op not in _BV2_OPS:
            raise ValueError(f"字段 '{col}' 使用了不支持的操作符 '{op}'")
        fixed = bool(f.get("fixed", False))
        if not fixed:
            param = str(f.get("param") or "").strip()
            if not param or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", param):
                raise ValueError(f"字段 '{col}' 的动态参数名非法")
            p2 = str(f.get("param2") or param + "_to").strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", p2):
                raise ValueError(f"字段 '{col}' 的区间止参数名非法")
    order_def = qd.get("order")
    if isinstance(order_def, dict) and order_def.get("column"):
        _bv2_check_field(cols, str(order_def["column"]))
    for a in (qd.get("summary") or {}).get("aggs") or []:
        if not isinstance(a, dict):
            continue
        agg = str(a.get("agg") or "").lower()
        col = str(a.get("column") or "").strip()
        if not col or not agg:
            raise ValueError("汇总指标缺少字段或聚合方式")
        if agg not in _AGG_WHITELIST:
            raise ValueError(f"不支持的聚合方式 '{agg}'")
        _bv2_check_field(cols, col)
        if agg in ("sum", "avg") and not _bv2_is_numeric_type(cols[col]):
            raise ValueError(f"字段 '{col}' 非数值列，不支持 {agg.upper()}")


def _bv2_param_schema(qd: dict) -> list[dict]:
    """从 filters 汇总调用参数描述（供 API 地址生成器渲染与运行时默认值）。"""
    out: list[dict] = []
    for f in qd.get("filters") or []:
        if not isinstance(f, dict) or f.get("fixed"):
            continue
        param = str(f.get("param") or "").strip()
        if not param:
            continue
        op = str(f.get("op") or "").lower()
        ctype = _CTRL_TYPE_MAP.get(str(f.get("control") or "text"), "text")
        desc = str(f.get("desc") or "")
        column = str(f.get("column") or "")
        if op == "between":
            out.append({
                "name": param,
                "type": ctype, "default": str(f.get("default") or ""),
                "required": 1 if f.get("required") else 0,
                "desc": (desc or column) + " 起",
            })
            out.append({
                "name": str(f.get("param2") or param + "_to"),
                "type": ctype, "default": str(f.get("default2") or ""),
                "required": 1 if f.get("required") else 0,
                "desc": (desc or column) + " 止",
            })
            continue
        out.append({
            "name": param, "type": ctype, "default": str(f.get("default") or ""),
            "required": 1 if f.get("required") else 0,
            "desc": (desc or column) + (f" [{op}]" if op not in ("eq",) else ""),
        })
    return out
