"""🧮 批量计算服务端引擎：表达式解析转 SQL、条件/赋值构建、旧值备份与恢复。

所有标识符均经过白名单（PRAGMA table_info）校验并用双引号包裹；
所有字面量/变量值均通过 SQLite 参数绑定，不拼接用户输入到 SQL 字符串中。
"""
from __future__ import annotations

import functools
import json
import re
from typing import Any

CALC_BACKUP_TABLE = "db_viewer_calc_backups"
CALC_BACKUP_ROWS_TABLE = "db_viewer_calc_backup_rows"

# ---------------------------------------------------------------------------
#  表达式：词法 + 递归下降解析（与前端 db_viewer_calc.js 口径一致）
# ---------------------------------------------------------------------------
_BARE_FUNCS = {
    "contains", "startswith", "endswith", "lower", "upper", "trim",
    "len", "replace", "isnull", "notnull", "coalesce",
    "date", "today", "now", "datediff",
}
_MATH_FUNCS = {"round", "floor", "ceil", "abs", "min", "max"}


class CalcExprError(ValueError):
    pass


def _tokenize(src: str) -> list[dict]:
    s = str(src if src is not None else "")
    out: list[dict] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "{":
            j = s.find("}", i + 1)
            if j < 0:
                raise CalcExprError("字段引用缺少 }")
            name = s[i + 1:j].strip()
            if not name:
                raise CalcExprError("空的字段引用 {}")
            out.append({"t": "field", "v": name})
            i = j + 1
            continue
        if ch in ("'", '"'):
            quote = ch
            j = i + 1
            buf = []
            while j < n:
                if s[j] == "\\" and j + 1 < n:
                    buf.append(s[j + 1]); j += 2; continue
                if s[j] == quote:
                    break
                buf.append(s[j]); j += 1
            if j >= n:
                raise CalcExprError("字符串缺少结束引号")
            out.append({"t": "lit", "v": "".join(buf)})
            i = j + 1
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and s[i + 1].isdigit()):
            m = re.match(r"(?:\d+(?:\.\d*)?|\.\d+)", s[i:])
            if not m:
                raise CalcExprError("数字格式错误")
            txt = m.group(0)
            out.append({"t": "lit", "v": float(txt) if "." in txt else int(txt)})
            i += len(txt)
            continue
        if ch.isalpha() or ch == "_" or ord(ch) > 127:
            m = re.match(r"[A-Za-z_\u0080-\uffff][A-Za-z0-9_\u0080-\uffff]*", s[i:])
            if not m:
                raise CalcExprError("标识符格式错误")
            out.append({"t": "word", "v": m.group(0)})
            i += len(m.group(0))
            continue
        two = s[i:i + 2]
        if two in ("==", "!=", ">=", "<=", "&&", "||"):
            out.append({"t": "op", "v": two}); i += 2; continue
        if ch in "+-*/%><!.":
            out.append({"t": "op", "v": ch}); i += 1; continue
        if ch in "?:(),":
            out.append({"t": ch, "v": ch}); i += 1; continue
        raise CalcExprError(f"不支持的字符: {ch}")
    out.append({"t": "eof", "v": ""})
    return out


def parse_expr(src: str) -> dict:
    toks = _tokenize(src)
    p = 0

    def peek():
        return toks[p]

    def nxt():
        nonlocal p
        t = toks[p]; p += 1; return t

    def eat(tt):
        nonlocal p
        if toks[p]["t"] != tt:
            raise CalcExprError(f"期望 {tt}，实际 {toks[p].get('v') or toks[p]['t']}")
        t = toks[p]; p += 1; return t

    def is_op(v):
        return toks[p]["t"] == "op" and toks[p]["v"] == v

    def parse_expr():
        return parse_ternary()

    def parse_ternary():
        cond = parse_or()
        if peek()["t"] == "?":
            nxt()
            yes = parse_expr()
            eat(":")
            no = parse_ternary()
            return {"k": "tern", "cond": cond, "yes": yes, "no": no}
        return cond

    def parse_or():
        n = parse_and()
        while is_op("||"):
            nxt()
            n = {"k": "bin", "op": "||", "l": n, "r": parse_and()}
        return n

    def parse_and():
        n = parse_compare()
        while is_op("&&"):
            nxt()
            n = {"k": "bin", "op": "&&", "l": n, "r": parse_compare()}
        return n

    def parse_compare():
        n = parse_add()
        while peek()["t"] == "op" and peek()["v"] in ("==", "!=", ">", "<", ">=", "<="):
            op = nxt()["v"]
            n = {"k": "bin", "op": op, "l": n, "r": parse_add()}
        return n

    def parse_add():
        n = parse_mul()
        while peek()["t"] == "op" and peek()["v"] in ("+", "-"):
            op = nxt()["v"]
            n = {"k": "bin", "op": op, "l": n, "r": parse_mul()}
        return n

    def parse_mul():
        n = parse_unary()
        while peek()["t"] == "op" and peek()["v"] in ("*", "/", "%"):
            op = nxt()["v"]
            n = {"k": "bin", "op": op, "l": n, "r": parse_unary()}
        return n

    def parse_unary():
        if peek()["t"] == "op" and peek()["v"] in ("-", "+", "!"):
            op = nxt()["v"]
            return {"k": "un", "op": op, "v": parse_unary()}
        return parse_postfix()

    def parse_args():
        eat("(")
        args = []
        if peek()["t"] != ")":
            args.append(parse_expr())
            while peek()["t"] == ",":
                nxt()
                args.append(parse_expr())
        eat(")")
        return args

    def parse_postfix():
        n = parse_atom()
        while True:
            if peek()["t"] == "op" and peek()["v"] == ".":
                nxt()
                fn = eat("word")["v"]
                if n.get("k") != "ident" or n.get("v") != "Math":
                    raise CalcExprError("只允许 Math.xxx 形式的函数")
                if fn not in _MATH_FUNCS:
                    raise CalcExprError(f"不支持的函数: Math.{fn}")
                n = {"k": "call", "fn": "math." + fn, "args": parse_args()}
                continue
            if peek()["t"] == "(":
                if n.get("k") != "ident":
                    raise CalcExprError("不支持的函数调用")
                if n["v"] not in _BARE_FUNCS:
                    raise CalcExprError(f"不支持的函数: {n['v']}")
                n = {"k": "call", "fn": n["v"], "args": parse_args()}
                continue
            break
        return n

    def parse_atom():
        t = nxt()
        if t["t"] == "lit":
            return {"k": "lit", "v": t["v"]}
        if t["t"] == "field":
            return {"k": "field", "name": t["v"]}
        if t["t"] == "word":
            v = t["v"]
            if v in ("NULL", "null"):
                return {"k": "lit", "v": None}
            if v == "true":
                return {"k": "lit", "v": True}
            if v == "false":
                return {"k": "lit", "v": False}
            return {"k": "ident", "v": v}
        if t["t"] == "(":
            n = parse_expr()
            eat(")")
            return n
        raise CalcExprError(f"表达式不完整，遇到 {t.get('v') or t['t']}")

    ast = parse_expr()
    if peek()["t"] != "eof":
        raise CalcExprError(f"表达式尾部有多余内容: {peek()['v']}")
    return ast


def _check_fields(node: dict, allowed: set[str]) -> None:
    if not isinstance(node, dict):
        return
    if node.get("k") == "field":
        if node["name"] not in allowed:
            raise CalcExprError(f"字段不存在: {node['name']}")
        return
    for key in ("v", "l", "r", "cond", "yes", "no"):
        _check_fields(node.get(key), allowed)  # type: ignore[arg-type]
    for a in node.get("args") or []:
        _check_fields(a, allowed)


def _q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def expr_to_sql(expr_text: str, allowed_cols: set[str]) -> tuple[str, list[Any]]:
    """解析并翻译为 SQLite 表达式 + 参数列表。"""
    ast = parse_expr(expr_text)
    _check_fields(ast, allowed_cols)

    def tr(node: dict) -> tuple[str, list[Any]]:
        k = node.get("k")
        if k == "lit":
            v = node.get("v")
            if v is None:
                return "NULL", []
            if isinstance(v, bool):
                return ("1" if v else "0"), []
            return "?", [v]
        if k == "field":
            return _q(node["name"]), []
        if k == "ident":
            if node["v"] == "Math":
                raise CalcExprError("仅支持 Math.round/floor/ceil/abs/min/max")
            return "?", [node["v"]]
        if k == "un":
            s, ps = tr(node["v"])
            op = node["op"]
            if op == "!":
                return f"(NOT ({s}))", ps
            return f"({op}({s}))", ps
        if k == "bin":
            op = node["op"]
            ls, lp = tr(node["l"])
            rs, rp = tr(node["r"])
            ps = lp + rp
            if op == "&&":
                return f"(({ls}) AND ({rs}))", ps
            if op == "||":
                return f"(({ls}) OR ({rs}))", ps
            if op == "==":
                return f"(({ls}) IS ({rs}))", ps
            if op == "!=":
                return f"(({ls}) IS NOT ({rs}))", ps
            if op in (">", "<", ">=", "<="):
                return f"(({ls}) {op} ({rs}))", ps
            if op == "/":
                return f"(({ls}) * 1.0 / ({rs}))", ps
            return f"(({ls}) {op} ({rs}))", ps
        if k == "tern":
            cs, cp = tr(node["cond"])
            ys, yp = tr(node["yes"])
            ns, np_ = tr(node["no"])
            return f"(CASE WHEN {cs} THEN {ys} ELSE {ns} END)", cp + yp + np_
        if k == "call":
            fn = node["fn"]
            raw_args = node.get("args") or []

            def one(idx: int, cast_text: bool = False) -> tuple[str, list[Any]]:
                if idx >= len(raw_args):
                    raise CalcExprError(f"函数 {fn} 缺少参数")
                s, ps = tr(raw_args[idx])
                if cast_text:
                    s = f"CAST({s} AS TEXT)"
                return s, ps

            if fn.startswith("math."):
                f = fn.split(".", 1)[1]
                parts, ps = [], []
                for a in raw_args:
                    s, p = tr(a); parts.append(s); ps.extend(p)
                if f in ("min", "max") and len(parts) < 2:
                    raise CalcExprError(f"Math.{f} 至少需要两个参数")
                return f"{f}({', '.join(parts)})", ps
            if fn == "isnull":
                s, p = one(0)
                s2 = f"TRIM(CAST({s} AS TEXT))"
                return f"(({s}) IS NULL OR {s2} = '')", p * 2
            if fn == "notnull":
                s, p = one(0)
                s2 = f"TRIM(CAST({s} AS TEXT))"
                return f"(({s}) IS NOT NULL AND {s2} <> '')", p * 2
            if fn == "coalesce":
                parts, ps = [], []
                for a in raw_args:
                    s, p = tr(a); parts.append(s); ps.extend(p)
                if not parts:
                    raise CalcExprError("coalesce 至少需要 1 个参数")
                return f"COALESCE({', '.join(parts)})", ps
            if fn in ("contains", "ncontains"):
                a, ap = one(0, True); b, bp = one(1, True)
                cmp = ">" if fn == "contains" else "="
                return f"(instr({a}, {b}) {cmp} 0)", ap + bp
            if fn in ("startswith", "endswith"):
                a, ap = one(0, True); b, bp = one(1, True)
                ln = f"length({b})"
                if fn == "startswith":
                    return f"(substr({a}, 1, {ln}) = {b})", ap + bp + bp
                return f"(substr({a}, -{ln}) = {b})", ap + bp + bp
            if fn in ("lower", "upper", "trim"):
                a, ap = one(0, True)
                return f"{fn}({a})", ap
            if fn == "len":
                a, ap = one(0, True)
                return f"length({a})", ap
            if fn == "replace":
                a, ap = one(0, True); b, bp = one(1, True); c, cp = one(2, True)
                return f"replace({a}, {b}, {c})", ap + bp + cp
            if fn == "date":
                a, ap = one(0)
                return f"date({a})", ap
            if fn == "today":
                return "date('now','localtime')", []
            if fn == "now":
                return "datetime('now','localtime')", []
            if fn == "datediff":
                a, ap = one(0); b, bp = one(1)
                # SQL 里 b 在前（julianday(b) - julianday(a)），参数顺序必须同步为 bp + ap
                return f"CAST(julianday({b}) - julianday({a}) AS INTEGER)", bp + ap
            raise CalcExprError(f"不支持的函数: {fn}")
        raise CalcExprError("无法求值的表达式节点")

    sql, params = tr(ast)
    return sql, params


# ---------------------------------------------------------------------------
#  条件构建
# ---------------------------------------------------------------------------
# 正则条件安全护栏（防 ReDoS）：Python re 无超时，回溯灾难型正则会在大表上阻塞线程池。
# 规则：长度 ≤128、拒绝分组后重复量词（如 (a+)+ / (a|aa)+）、拒绝连续量词（含嵌套）。
REGEX_MAX_PATTERN_LEN = 128
_REGEX_GROUP_QUANT_RE = re.compile(r"\)\s*(?:[+*?]|\{\d+,)")
_REGEX_NESTED_QUANT_RE = re.compile(r"(?:[+*?]|\{\d+,?\d*\})\s*(?:[+*{]|\{\d+,)")


def validate_regex_pattern(pattern: Any) -> str:
    """校验用户正则是否可安全执行；返回错误文案（空串 = 通过）。"""
    s = str(pattern if pattern is not None else "")
    if len(s) > REGEX_MAX_PATTERN_LEN:
        return f"正则表达式过长（最多 {REGEX_MAX_PATTERN_LEN} 字符）"
    if _REGEX_GROUP_QUANT_RE.search(s) or _REGEX_NESTED_QUANT_RE.search(s):
        return "正则表达式不支持分组重复或嵌套量词（可能导致回溯源耗尽）"
    try:
        re.compile(s)
    except re.error as exc:
        return f"正则表达式非法: {exc}"
    return ""


@functools.lru_cache(maxsize=128)
def _compile_regex_cached(pattern: str):
    if validate_regex_pattern(pattern):
        return None
    try:
        return re.compile(pattern)
    except re.error:
        return None


def compile_safe_regex(pattern: Any):
    """返回安全的已编译正则对象；不合规或非法返回 None（缓存编译结果，避免逐行重编译）。"""
    return _compile_regex_cached(str(pattern if pattern is not None else ""))


def _num_or_str(val: Any) -> Any:
    s = str(val if val is not None else "").strip()
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        try:
            return float(s) if "." in s else int(s)
        except ValueError:
            return str(val)
    return str(val if val is not None else "")


def _split_list(val: str) -> list[str]:
    return [x.strip().strip("'\"") for x in re.split(r"[,，]", str(val or "")) if x.strip()]


def build_condition_sql(conditions: list[dict], colset: set[str], join_fallback: str = "all") -> tuple[str, list[Any]]:
    """返回 (cond_sql, params)。支持每条条件自带 conn（AND/OR，AND 优先级高于 OR）或旧版 join。"""
    if not conditions:
        return "", []
    parts: list[str] = []
    params: list[Any] = []

    def one(c: dict) -> tuple[str, list[Any]]:
        field = str(c.get("field") or "").strip()
        op = str(c.get("op") or "eq").strip()
        val = "" if c.get("val") is None else str(c.get("val"))
        if not field:
            raise CalcExprError("条件缺少字段")
        if field not in colset:
            raise CalcExprError(f"条件字段 '{field}' 不存在")
        col = _q(field)
        col_txt = f"COALESCE(CAST({col} AS TEXT), '')"
        if op == "eq":
            if val == "":
                return f"({col} IS NULL OR CAST({col} AS TEXT) = '')", []
            return f"({col} = ?)", [_num_or_str(val)]
        if op == "ne":
            if val == "":
                return f"({col} IS NOT NULL AND CAST({col} AS TEXT) <> '')", []
            return f"({col} IS NULL OR {col} <> ?)", [_num_or_str(val)]
        if op in ("gt", "ge", "lt", "le"):
            sym = {"gt": ">", "ge": ">=", "lt": "<", "le": "<="}[op]
            return f"({col} {sym} ?)", [_num_or_str(val)]
        if op == "contains":
            return f"(instr({col_txt}, ?) > 0)", [val]
        if op == "ncontains":
            return f"(instr({col_txt}, ?) = 0)", [val]
        if op == "startswith":
            return ("1=1", []) if not val else f"(substr({col_txt}, 1, ?) = ?)", [len(val), val]
        if op == "endswith":
            return ("1=1", []) if not val else f"(substr({col_txt}, ?) = ?)", [-len(val), val]
        if op == "isnull":
            return f"({col} IS NULL OR TRIM({col_txt}) = '')", []
        if op == "notnull":
            return f"({col} IS NOT NULL AND TRIM({col_txt}) <> '')", []
        if op in ("in", "nin"):
            items = _split_list(val)
            if not items:
                return ("1=0", []) if op == "in" else ("1=1", [])
            ph = ",".join(["?"] * len(items))
            vals = [_num_or_str(x) for x in items]
            if op == "in":
                return f"({col} IN ({ph}))", vals
            return f"({col} NOT IN ({ph}))", vals
        if op == "regex":
            err = validate_regex_pattern(val)
            if err:
                raise CalcExprError(err)
            return f"({col} REGEXP ?)", [val]
        if op in ("eqf", "nef", "gtf", "ltf"):
            f2 = str(c.get("field2") or "").strip()
            if not f2:
                raise CalcExprError("字段比较缺少对比字段")
            if f2 not in colset:
                raise CalcExprError(f"对比字段 '{f2}' 不存在")
            col2 = _q(f2)
            if op == "eqf":
                return f"(({col}) IS NOT NULL AND ({col2}) IS NOT NULL AND ({col}) = ({col2}))", []
            if op == "nef":
                return f"(({col}) IS NOT NULL AND ({col2}) IS NOT NULL AND ({col}) <> ({col2}))", []
            sym = ">" if op == "gtf" else "<"
            return f"(({col}) IS NOT NULL AND ({col2}) IS NOT NULL AND ({col}) {sym} ({col2}))", []
        raise CalcExprError(f"不支持的运算符: {op}")

    has_conn = any(c.get("conn") for c in conditions)
    if not has_conn:
        for c in conditions:
            p, pp = one(c)
            parts.append(p); params.extend(pp)
        joiner = " OR " if join_fallback == "any" else " AND "
        return "(" + joiner.join(parts) + ")", params

    # 每行 conn 表示与前一条的关系；AND 优先级高于 OR（与 SQL 一致）
    pieces: list[str] = []
    for i, c in enumerate(conditions):
        p, pp = one(c)
        if i == 0:
            pieces.append(p)
        else:
            conn = "OR" if str(c.get("conn") or "AND").upper() == "OR" else "AND"
            pieces.append(f" {conn} {p}")
        params.extend(pp)
    return "(" + "".join(pieces) + ")", params


# ---------------------------------------------------------------------------
#  备份表与备份/恢复/删除
# ---------------------------------------------------------------------------
def ensure_backup_tables(conn) -> None:
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {CALC_BACKUP_TABLE} ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "table_name TEXT NOT NULL,"
        "target_columns TEXT NOT NULL,"
        "affected INTEGER NOT NULL DEFAULT 0,"
        "row_count INTEGER NOT NULL DEFAULT 0,"
        "created_at TEXT NOT NULL,"
        "note TEXT NOT NULL DEFAULT '')"
    )
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {CALC_BACKUP_ROWS_TABLE} ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "backup_id INTEGER NOT NULL,"
        "rowid INTEGER NOT NULL,"
        "old_values TEXT NOT NULL)"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_calc_backup_rows_bid ON {CALC_BACKUP_ROWS_TABLE}(backup_id)"
    )


def create_backup(conn, table: str, target_cols: list[str], where_sql: str,
                  where_params: list[Any], created_at: str) -> tuple[int, int]:
    """按 where 条件抓取目标字段旧值写入备份表（不提交事务，由调用方 commit/rollback）。

    备份只保留最近 1 次（创建新备份前清空旧备份记录，避免数据库无限增长）。
    """
    ensure_backup_tables(conn)
    delete_backup(conn, None)
    sel_cols = ", ".join(_q(c) for c in target_cols)
    rows = conn.execute(
        f'SELECT rowid AS _rid, {sel_cols} FROM {_q(table)}{where_sql}',
        tuple(where_params),
    ).fetchall()
    cur = conn.execute(
        f"INSERT INTO {CALC_BACKUP_TABLE} (table_name, target_columns, affected, row_count, created_at) "
        "VALUES (?, ?, 0, ?, ?)",
        (table, json.dumps(target_cols, ensure_ascii=False), len(rows), created_at),
    )
    backup_id = int(cur.lastrowid)
    payload = []
    for r in rows:
        old = {c: r[1 + idx] for idx, c in enumerate(target_cols)}
        payload.append((backup_id, int(r[0]), json.dumps(old, ensure_ascii=False)))
    if payload:
        conn.executemany(
            f"INSERT INTO {CALC_BACKUP_ROWS_TABLE} (backup_id, rowid, old_values) VALUES (?, ?, ?)",
            payload,
        )
    return backup_id, len(rows)


def list_backups(conn) -> list[dict]:
    ensure_backup_tables(conn)
    rows = conn.execute(
        f"SELECT id, table_name, target_columns, affected, row_count, created_at, note "
        f"FROM {CALC_BACKUP_TABLE} ORDER BY id DESC LIMIT 100"
    ).fetchall()
    out = []
    for r in rows:
        try:
            cols = json.loads(r[2])
        except Exception:
            cols = []
        out.append({
            "id": int(r[0]), "table": r[1], "columns": cols,
            "affected": int(r[3] or 0), "row_count": int(r[4] or 0),
            "created_at": r[5], "note": r[6],
        })
    return out


def _assert_user_table(table: str) -> None:
    """拒绝内部/配置表（复用 security.db 的唯一真相源；兼容单测独立加载本文件）。"""
    try:
        from ...core.security.db import assert_user_table
    except ImportError:
        import sys
        from pathlib import Path
        _root = str(Path(__file__).resolve().parents[2])
        if _root not in sys.path:
            sys.path.insert(0, _root)
        from core.security.db import assert_user_table
    assert_user_table(table)


def restore_backup(conn, backup_id: int) -> int:
    ensure_backup_tables(conn)
    rec = conn.execute(
        f"SELECT table_name, target_columns FROM {CALC_BACKUP_TABLE} WHERE id = ?",
        (int(backup_id),),
    ).fetchone()
    if not rec:
        raise ValueError("备份记录不存在")
    table = rec[0]
    try:
        # 防御纵深：备份目标只允许普通数据表（禁止恢复内部/配置/密钥表）
        _assert_user_table(table)
    except ValueError as exc:
        raise ValueError(f"备份目标不可恢复: {exc}") from exc
    try:
        cols = json.loads(rec[1])
    except Exception:
        cols = []
    if not cols:
        raise ValueError("备份记录缺少列信息")
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    if table not in tables:
        raise ValueError(f"表 '{table}' 已不存在，无法恢复")
    have = {r[1] for r in conn.execute(f'PRAGMA table_info({_q(table)})')}
    for c in cols:
        if c not in have:
            raise ValueError(f"列 '{c}' 已不存在于表 '{table}'，无法恢复")
    rows = conn.execute(
        f"SELECT rowid, old_values FROM {CALC_BACKUP_ROWS_TABLE} WHERE backup_id = ?",
        (int(backup_id),),
    ).fetchall()
    set_sql = ", ".join(f"{_q(c)} = ?" for c in cols)
    stmt = f"UPDATE {_q(table)} SET {set_sql} WHERE rowid = ?"
    payload = []
    for rid, old_json in rows:
        try:
            old = json.loads(old_json)
        except Exception:
            continue
        payload.append(tuple(old.get(c) for c in cols) + (int(rid),))
    if payload:
        conn.executemany(stmt, payload)
    conn.execute(f"DELETE FROM {CALC_BACKUP_ROWS_TABLE} WHERE backup_id = ?", (int(backup_id),))
    conn.execute(f"DELETE FROM {CALC_BACKUP_TABLE} WHERE id = ?", (int(backup_id),))
    return len(payload)


def delete_backup(conn, backup_id: int | None = None) -> int:
    ensure_backup_tables(conn)
    if backup_id is None:
        n = conn.execute(f"SELECT COUNT(*) FROM {CALC_BACKUP_TABLE}").fetchone()[0]
        conn.execute(f"DELETE FROM {CALC_BACKUP_ROWS_TABLE}")
        conn.execute(f"DELETE FROM {CALC_BACKUP_TABLE}")
        return int(n)
    conn.execute(f"DELETE FROM {CALC_BACKUP_ROWS_TABLE} WHERE backup_id = ?", (int(backup_id),))
    cur = conn.execute(f"DELETE FROM {CALC_BACKUP_TABLE} WHERE id = ?", (int(backup_id),))
    return int(cur.rowcount or 0)


def render_sql(sql: str, params: list[Any] | tuple[Any, ...] | None = None) -> str:
    """把参数化 SQL 渲染为带字面量的可读 SQL（仅用于写日志展示，不用于执行）。"""
    params = list(params or [])
    parts = str(sql or "").split("?")
    if len(parts) - 1 != len(params):
        return str(sql or "") + (" -- params=" + repr(params) if params else "")

    def lit(v: Any) -> str:
        if v is None:
            return "NULL"
        if isinstance(v, bool):
            return "1" if v else "0"
        if isinstance(v, (int, float)):
            return repr(v)
        if isinstance(v, (bytes, bytearray)):
            return "X'" + v.hex().upper() + "'"
        return "'" + str(v).replace("'", "''") + "'"

    out = [parts[0]]
    for v, tail in zip(params, parts[1:]):
        out.append(lit(v))
        out.append(tail)
    return "".join(out)


def compact_sql(sql: Any) -> str:
    """把多行 SQL 压成单行（去掉注释行与多余空白），用于本地日志记录。"""
    parts = []
    for line in str(sql or "").splitlines():
        s = line.strip()
        if not s or s.startswith("--"):
            continue
        parts.append(s)
    return " ".join(parts)
