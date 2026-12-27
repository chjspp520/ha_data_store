"""统一路径安全闸门（单一真相源）。

核心规则：
- 配置期与运行期使用同一套规范化/realpath/DENY 判定；
- 全局系统/HA 敏感目录与文件 DENY 始终优先、按完整路径段判定；
- 正向白名单（roots/内置目录）必须命中，后缀规则显式化；
- 重叠信任目录保存时拒绝父子包含，运行期即使存在历史脏配置也取最具体根；
- 信任目录保存时记录规范路径（real），运行期若根目录被符号链接替换/改名
  导致 realpath 变化则拒绝（防 H3 类根替换）。
"""
from __future__ import annotations

import os
import re
import stat
from typing import Iterable

from .errors import PathDenied

# 全局系统目录 DENY（按规范化绝对路径前缀匹配；Windows 精确到系统目录，不误伤整盘）
DEFAULT_SYSTEM_DENY_ROOTS: tuple[str, ...] = (
    "/etc", "/proc", "/sys", "/dev", "/root", "/home", "/boot", "/run",
    "/usr", "/bin", "/sbin", "/lib", "/lib64", "/var/run", "/opt", "/srv", "/tmp",
    "c:/windows", "c:/program files", "c:/program files (x86)", "c:/programdata",
)
DEFAULT_DENY_FILES: tuple[str, ...] = (
    ".storage", ".cloud", "ssl", "secrets.yaml", "configuration.yaml",
)

_CTRL_RE = None


def _has_control(text: str) -> bool:
    return any(ord(ch) < 32 for ch in text)


def _norm_abs(path: str) -> str:
    """规范化为可比对的绝对路径（保留真实大小写用于 IO）。"""
    return os.path.abspath(os.path.normpath(path))


def _cmp(path: str) -> str:
    """用于比较的规范串：统一分隔符、小写（Windows 大小写不敏感）。"""
    return _norm_abs(path).replace("\\", "/").rstrip("/").lower()


def _is_under(child: str, root: str) -> bool:
    a, b = _cmp(child), _cmp(root)
    if not a or not b:
        return False
    if a == b:
        return False
    return a.startswith(b + "/")


def _is_under_or_equal(child: str, root: str) -> bool:
    a, b = _cmp(child), _cmp(root)
    return bool(a and b and (a == b or a.startswith(b + "/")))


def path_is_denied(path: str, *, deny_dirs: Iterable[str] = (),
                   deny_files: Iterable[str] = (),
                   deny_suffixes: Iterable[str] = (),
                   system_deny_roots: Iterable[str] = DEFAULT_SYSTEM_DENY_ROOTS) -> bool:
    """全局 DENY 判定：系统目录 + 敏感目录段 + 文件名 + 后缀（始终优先）。"""
    raw = str(path or "")
    if not raw or "\x00" in raw or _has_control(raw):
        return True
    low = _cmp(raw)
    if not low:
        return True
    for root in system_deny_roots or ():
        r = str(root or "").replace("\\", "/").rstrip("/").lower()
        if not r:
            continue
        if low == r or low.startswith(r + "/"):
            return True
    segments = {p for p in low.split("/") if p}
    deny_dir_set = {str(d).strip().lower() for d in (deny_dirs or ()) if str(d).strip()}
    # 目录名同时匹配“完整路径段”和路径中任意段（兼容相对表示）
    if segments & deny_dir_set:
        return True
    base = low.rsplit("/", 1)[-1]
    if base in {str(f).strip().lower() for f in (deny_files or ()) if str(f).strip()}:
        return True
    if any(base.endswith(str(s).strip().lower())
           for s in (deny_suffixes or ()) if str(s).strip()):
        return True
    return False


def validate_trusted_dir(raw_dir: str, config_dir: str, *,
                         deny_dirs: Iterable[str] = (),
                         deny_files: Iterable[str] = (),
                         deny_suffixes: Iterable[str] = (),
                         system_deny_roots: Iterable[str] = DEFAULT_SYSTEM_DENY_ROOTS
                         ) -> tuple[str, str, str]:
    """校验候选信任目录，返回 (展示/保存用 dir, 规范 real 路径, 错误)。

    dir 规则保持既有数据兼容：位于 config 内返回相对 posix 路径，否则返回绝对路径；
    同时总是返回 real 供运行期比对根是否被替换。
    """
    raw = str(raw_dir or "").strip().replace("\\", "/")
    if not raw:
        return "", "", "目录不能为空"
    if "\x00" in raw or _has_control(raw):
        return "", "", "目录包含非法字符"
    if ".." in raw.split("/"):
        return "", "", "目录不允许包含 .. 穿越"
    config_abs = os.path.abspath(config_dir)
    base = os.path.realpath(config_abs)
    src = raw if os.path.isabs(raw) else os.path.join(config_abs, raw.replace("/", os.sep))
    real = os.path.realpath(src)
    if path_is_denied(real, deny_dirs=deny_dirs, deny_files=deny_files,
                      deny_suffixes=deny_suffixes, system_deny_roots=system_deny_roots):
        return "", "", "禁止使用系统目录或静态/敏感目录"
    if _cmp(real) == _cmp(base) or os.path.dirname(real) == real:
        return "", "", "请填写具体子目录，不要填写 config 根目录或系统根目录"
    try:
        if not os.path.isdir(real):
            return "", "", "目录不存在或不可访问"
        with os.scandir(real):
            pass
    except OSError:
        return "", "", "目录不可读"
    try:
        rel = os.path.relpath(real, base)
    except ValueError:
        rel = None
    if rel is not None and not rel.startswith("..") and not os.path.isabs(rel):
        return rel.replace(os.sep, "/"), real, ""
    return real.replace(os.sep, "/"), real, ""


def resolve_trusted_root(item: dict, config_dir: str, *,
                         deny_dirs: Iterable[str] = (),
                         deny_files: Iterable[str] = (),
                         deny_suffixes: Iterable[str] = (),
                         system_deny_roots: Iterable[str] = DEFAULT_SYSTEM_DENY_ROOTS
                         ) -> str:
    """运行期解析一个信任目录的规范根；根被替换/删除/命中 DENY 抛 PathDenied。"""
    d = str((item or {}).get("dir") or "").strip()
    if not d:
        raise PathDenied("目录配置为空", status=403)
    config_abs = os.path.abspath(config_dir)
    base = os.path.realpath(config_abs)
    src = d if os.path.isabs(d) else os.path.join(config_abs, d.replace("/", os.sep))
    real = os.path.realpath(src)
    if path_is_denied(real, deny_dirs=deny_dirs, deny_files=deny_files,
                      deny_suffixes=deny_suffixes, system_deny_roots=system_deny_roots):
        raise PathDenied("该目录不允许访问", status=403)
    stored = str((item or {}).get("real") or "").strip()
    if stored:
        if _cmp(stored) != _cmp(real):
            raise PathDenied("信任目录位置已变化，已拒绝访问", status=403)
    else:
        # 历史配置未记录规范路径：根自身或其父级经符号链接变化时拒绝（fail-closed）
        if _cmp(src) != _cmp(real):
            raise PathDenied("历史信任目录包含符号链接，请重新保存配置", status=403)
    if _cmp(real) == _cmp(base) or os.path.dirname(real) == real:
        raise PathDenied("信任目录非法", status=403)
    if not os.path.isdir(real):
        raise PathDenied("信任目录不存在", status=403)
    return real


def resolve_notification_asset(config_dir: str, raw_path: str,
                               trusted_dirs: list[dict], *,
                               builtin_subdir: tuple[str, ...],
                               deny_dirs: Iterable[str] = (),
                               deny_files: Iterable[str] = (),
                               deny_suffixes: Iterable[str] = (),
                               ) -> str:
    """解析通知附件请求路径 → 返回安全规范文件路径；不合法抛 PathDenied。

    顺序：参数规范化 → realpath → 全局 DENY → 内置目录/信任目录白名单 → 后缀。
    """
    raw = str(raw_path or "").strip()
    if not raw:
        raise PathDenied("缺少 path 参数", status=400)
    if "\x00" in raw or _has_control(raw):
        raise PathDenied("路径非法", status=400)
    config_abs = os.path.abspath(config_dir)
    base = os.path.realpath(config_abs)
    try:
        candidate = raw
        if candidate.startswith("/local/"):
            candidate = os.path.join(config_abs, "www", candidate[len("/local/"):])
        elif candidate.startswith("/config/"):
            candidate = os.path.join(config_abs, candidate[len("/config/"):])
        elif not os.path.isabs(candidate):
            candidate = os.path.join(config_abs, candidate)
        real = os.path.realpath(candidate)
    except (OSError, ValueError) as exc:
        raise PathDenied("路径非法", status=400) from exc

    if path_is_denied(real, deny_dirs=deny_dirs, deny_files=deny_files,
                      deny_suffixes=deny_suffixes):
        raise PathDenied("该目录或文件不允许访问", status=403)

    # 白名单①：内置临时附件目录（按词法根比较，根被替换为符号链接时不会误放行）
    allow_root = os.path.join(base, *[str(x) for x in builtin_subdir])
    if _is_under(real, allow_root):
        return real

    # 白名单②：信任目录（根需通过运行期复核；重叠时取最具体根）
    matches: list[tuple[int, str, list[str]]] = []
    for item in trusted_dirs or []:
        if not isinstance(item, dict):
            continue
        try:
            root = resolve_trusted_root(item, config_abs, deny_dirs=deny_dirs,
                                        deny_files=deny_files,
                                        deny_suffixes=deny_suffixes)
        except PathDenied:
            continue
        if _is_under(real, root):
            exts = [str(x).lower() for x in (item.get("exts") or [])]
            matches.append((len(_cmp(root)), root, exts))
    if not matches:
        raise PathDenied("路径不允许访问", status=403)
    matches.sort(key=lambda x: x[0], reverse=True)
    _, _, exts = matches[0]
    if exts:
        suffix = os.path.splitext(real)[1].lower()
        if suffix not in exts:
            raise PathDenied("该文件后缀不允许访问", status=403)
    return real


def check_no_overlap(existing_real: str, new_real: str) -> bool:
    """两个信任目录是否重叠（相等或父子包含）；保存配置时应拒绝。"""
    return _is_under_or_equal(existing_real, new_real) or _is_under_or_equal(new_real, existing_real)


def is_regular_file(path: str) -> bool:
    try:
        return stat.S_ISREG(os.stat(path, follow_symlinks=True).st_mode)
    except OSError:
        return False


# --------------------------------------------------------------------------- #
#  config 目录内动态文件读取（file_source 等）：统一策略
# --------------------------------------------------------------------------- #
CONFIG_READ_DENY_DIRS: tuple[str, ...] = (".storage", ".cloud", "ssl", "www")
CONFIG_READ_DENY_FILES: tuple[str, ...] = ("secrets.yaml", "configuration.yaml")
CONFIG_READ_DENY_SUFFIXES: tuple[str, ...] = (
    ".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3",
)


def normalize_config_relative(config_dir: str, raw: str) -> str:
    """/config/xxx 与 config 内绝对路径归一为 config 相对路径；越界路径原样返回。"""
    s = str(raw or "").strip().replace("\\", "/")
    if s.startswith("/config/"):
        s = s[len("/config/"):]
    if os.path.isabs(s):
        base = os.path.realpath(config_dir)
        full = os.path.realpath(s)
        try:
            rel = os.path.relpath(full, base)
        except ValueError:
            return s
        if not rel.startswith("..") and not os.path.isabs(rel):
            return rel.replace(os.sep, "/")
    return s


def resolve_config_file(config_dir: str, raw: str, *, exts: tuple[str, ...] = (),
                        must_exist: bool = False,
                        allow_absolute: bool = True) -> tuple[str, str]:
    """解析并校验 config 目录内文件路径，返回 (realpath, 相对 posix 路径)。

    仅允许 config 内路径；拒绝穿越、符号链接逃逸、.storage/.cloud/ssl/www/
    secrets.yaml/configuration.yaml/数据库后缀，以及可选后缀白名单。
    allow_absolute=False 时拒绝绝对路径（旧 _safe_config_path 语义）。
    """
    raw_s = str(raw or "").strip().replace("\\", "/")
    is_abs = bool(re.match(r"^[A-Za-z]:", raw_s)) or os.path.isabs(raw_s)
    if is_abs and not allow_absolute:
        raise PathDenied("仅允许 config 目录内相对路径", status=400)
    rel = normalize_config_relative(config_dir, raw_s)
    if not rel or "\x00" in rel or _has_control(rel):
        raise PathDenied("路径不能为空或包含非法字符", status=400)
    rel_norm = rel.replace("\\", "/")
    parts = rel_norm.split("/")
    if (rel_norm.startswith("/") or os.path.isabs(rel_norm)
            or re.match(r"^[A-Za-z]:", rel_norm) or ".." in parts):
        raise PathDenied("路径越界", status=400)
    base = os.path.realpath(config_dir)
    try:
        full = os.path.realpath(os.path.join(base, rel_norm.replace("/", os.sep)))
    except (OSError, ValueError) as exc:
        raise PathDenied("路径非法", status=400) from exc
    if not _is_under(full, base):
        raise PathDenied("路径越界", status=400)
    if path_is_denied(
        full,
        deny_dirs=CONFIG_READ_DENY_DIRS,
        deny_files=CONFIG_READ_DENY_FILES,
        deny_suffixes=CONFIG_READ_DENY_SUFFIXES,
    ):
        raise PathDenied("禁止访问敏感目录/文件", status=403)
    if exts:
        if os.path.splitext(full)[1].lower() not in tuple(e.lower() for e in exts):
            raise PathDenied("文件类型不受支持", status=400)
    if must_exist and not os.path.isfile(full):
        raise PathDenied("文件不存在", status=404)
    try:
        rel_out = os.path.relpath(full, base).replace(os.sep, "/")
    except ValueError as exc:
        raise PathDenied("路径非法", status=400) from exc
    return full, rel_out


# --------------------------------------------------------------------------- #
# 固定根文件系统（媒体 / 收件箱 / 日志 / 导出 / 备份根）
# --------------------------------------------------------------------------- #
FS_ACCESS_DENY_DIRS: tuple[str, ...] = (".storage", ".cloud", "ssl", "www")
FS_ACCESS_DENY_FILES: tuple[str, ...] = ("secrets.yaml",)


def is_forbidden_fs_root(path: str) -> bool:
    """允许 FS 根（备份/目录选择器）禁止的系统目录与静态/敏感目录（统一口径）。"""
    return path_is_denied(
        path,
        deny_dirs=FS_ACCESS_DENY_DIRS,
        deny_files=FS_ACCESS_DENY_FILES,
        deny_suffixes=(),
    )


def resolve_allowed_root(path: str, allowed_roots: Iterable[str]) -> tuple[str, str]:
    """把绝对路径限制在 allowed_roots 之一及其子目录内，并拒绝静态/敏感目录。

    返回 (realpath, 错误)。用于备份目录 / 目录选择器（历史 `_safe_fs_root` 的替代）。
    """
    full = os.path.realpath(str(path or ""))
    ok = False
    for root in allowed_roots or ():
        text = str(root or "").strip()
        if not text:
            continue
        try:
            if _is_under_or_equal(full, os.path.realpath(text)):
                ok = True
                break
        except (OSError, ValueError):
            continue
    if not ok:
        return "", "路径不在允许的目录内（内置 6 个 HA 根目录或安全设置中自定义的挂载根）"
    if is_forbidden_fs_root(full):
        return "", "禁止访问静态目录或敏感目录"
    return full, ""


def _validate_relative_parts(raw: str, *, allow_hidden: bool) -> list[str]:
    raw_s = str(raw or "").strip().replace("\\", "/")
    if not raw_s or "\x00" in raw_s or _has_control(raw_s):
        raise PathDenied("路径不能为空或包含非法字符", status=400)
    if raw_s.startswith("/") or os.path.isabs(raw_s) or re.match(r"^[A-Za-z]:", raw_s):
        raise PathDenied("仅允许相对路径", status=400)
    parts = [p for p in raw_s.split("/") if p not in ("", ".")]
    if not parts:
        raise PathDenied("路径不能为空", status=400)
    if ".." in parts:
        raise PathDenied("路径越界", status=400)
    if not allow_hidden and any(p.startswith(".") for p in parts):
        raise PathDenied("路径不允许隐藏/临时文件", status=403)
    if any(":" in p for p in parts if os.name == "nt"):
        raise PathDenied("路径包含非法流名", status=400)
    return parts


def resolve_under_root(root: str, raw_rel: str, *, expect: str = "any",
                       must_exist: bool = True,
                       allow_hidden: bool = False) -> str:
    """解析 root 下相对路径，拒绝穿越/符号链接逃逸/隐藏文件（可配置）。

    expect: file | dir | any；不存在时抛 PathDenied(404)。
    """
    parts = _validate_relative_parts(raw_rel, allow_hidden=allow_hidden)
    if not str(root or "").strip():
        raise PathDenied("根目录未配置", status=500)
    base = os.path.realpath(root)
    if not os.path.isdir(base):
        raise PathDenied("根目录不存在", status=404)
    try:
        full = os.path.realpath(os.path.join(base, *parts))
    except (OSError, ValueError) as exc:
        raise PathDenied("路径非法", status=400) from exc
    if not _is_under(full, base):
        raise PathDenied("路径越界", status=400)
    if must_exist:
        if not os.path.exists(full):
            raise PathDenied("文件或目录不存在", status=404)
        if expect == "file" and not is_regular_file(full):
            raise PathDenied("文件不存在", status=404)
        if expect == "dir" and not os.path.isdir(full):
            raise PathDenied("目录不存在", status=404)
    return full


def ensure_write_path(root: str, raw_rel: str, create_parents: bool = True,
                      allow_hidden: bool = False) -> str:
    """为写入/原子替换准备 root 下的目标路径。

    - 拒绝越界、隐藏段、父级符号链接与非目录组件；
    - 可选创建父目录，创建/检查后再次确认真实父路径仍在 root 下；
    - 若目标已存在且为符号链接则拒绝（防替换指向外部）。
    """
    parts = _validate_relative_parts(raw_rel, allow_hidden=allow_hidden)
    root_text = str(root or "").strip()
    if not root_text:
        raise PathDenied("根目录未配置", status=500)
    base_raw = os.path.abspath(root_text)
    if os.path.islink(base_raw):
        raise PathDenied("根目录不允许为符号链接", status=403)
    if not os.path.isdir(base_raw):
        if not create_parents:
            raise PathDenied("根目录不存在", status=404)
        os.makedirs(base_raw, exist_ok=True)
    base = os.path.realpath(base_raw)
    cur = base
    for part in parts[:-1]:
        nxt = os.path.join(cur, part)
        if os.path.islink(nxt):
            raise PathDenied("目录不允许为符号链接", status=403)
        if os.path.exists(nxt):
            if not os.path.isdir(nxt):
                raise PathDenied("路径中的父级不是目录", status=400)
        elif create_parents:
            try:
                os.mkdir(nxt)
            except FileExistsError:
                pass
        else:
            raise PathDenied("父目录不存在", status=404)
        real_next = os.path.realpath(nxt)
        if not _is_under(real_next, base):
            raise PathDenied("路径越界", status=400)
        cur = real_next
    final = os.path.join(cur, parts[-1])
    if os.path.islink(final):
        raise PathDenied("目标文件不允许为符号链接", status=403)
    if not _is_under(final, base):
        raise PathDenied("路径越界", status=400)
    return final
