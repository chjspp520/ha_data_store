"""文件接收（收件箱）：其他应用通过 HTTP POST 提交文件到 HA。

落盘位置（相对 config 目录，与数据库 config/storage/ha_data_store.db 同目录）：
    storage/ha_data_store_in_file/<YYYYMMDD>/<上传时的原始文件名>            # 默认（date_dir=1）
    storage/ha_data_store_in_file/<上传时的原始文件名>                        # ?date_dir=0
    storage/ha_data_store_in_file/<dir>/<YYYYMMDD>/<上传时的原始文件名>       # ?dir=报告
    storage/ha_data_store_in_file/<dir>/<上传时的原始文件名>                  # ?dir=报告&date_dir=0

设计约定：
  · **文件不进数据库**：目录本身即索引，元数据取自 os.stat；
  · **磁盘文件名 = 上传时的原始文件名**（仅做 OS 非法字符净化；同名覆盖，返回体带 overwritten）；
  · 写入用随机隐藏 .part + os.replace 原子替换，避免读到半截文件；
  · **不接收客户端路径**：根目录固定，客户端只能给文件名（且被净化），id 解析后做 realpath 校验；
  · 鉴权两段：开关「文件上传接口」（默认关，RestoreEntity + api_settings 双保险）→ API Key（复用 api_keys）；
  · 单请求受 HA 硬上限 16 MiB（http/server.py MAX_CLIENT_SIZE）限制，应用层按 FILE_INBOX_MAX_BYTES 提前拒绝；
  · 日志写 logger.py 的本地日志（集成目录 logs/YYYY-MM-DD.log），不记录 key。
"""
from __future__ import annotations

import functools
import hashlib
import io
import json
import logging
import os
import re
import shutil
import time
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import quote

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import (
    DOMAIN,
    FILE_INBOX_DIR_MAX,
    FILE_INBOX_MAX_BYTES,
    FILE_INBOX_MAX_TOTAL_MB,
    FILE_INBOX_MIN_FREE_MB,
    FILE_INBOX_NAME_MAX,
    FILE_INBOX_SUBDIR,
    FILE_UPLOAD_SWITCH_KEY,
)
from ...core.api_base import _BaseDBView, _safe_error
from ...core.utils.logger import get_logger
from ...core.security import paths as _sec_paths

_LOGGER = logging.getLogger(__name__)

# 文件名里不允许出现的字符（Windows 与 POSIX 取并集 + 控制字符）
_ILLEGAL_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*\x7f]+')
# Windows 保留设备名（无论有没有扩展名都不能用）
_WIN_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {
    f"lpt{i}" for i in range(1, 10)
}
# 磁盘名的固定前缀：HHMMSS_<8位hex>_
_STORED_PREFIX = re.compile(r"^\d{6}_[0-9a-f]{8}_")
_CHUNK = 256 * 1024


# =========================================================================== #
#  工具                                                                        #
# =========================================================================== #
def _log(level: str, msg: str, *args) -> None:
    """写系统本地日志（logger.py 未初始化时静默跳过，不影响请求）。"""
    lg = get_logger()
    if lg is None:
        return
    try:
        getattr(lg, level)(msg, *args)
    except Exception:  # noqa: BLE001
        pass


def _err(msg: str, status: int = 400) -> web.Response:
    # 中文不转义，与项目其它视图（HomeAssistantView.json）输出保持一致
    return web.json_response(
        {"success": False, "error": msg},
        status=status,
        dumps=lambda obj: json.dumps(obj, ensure_ascii=False),
    )


def _root(hass: HomeAssistant) -> str:
    """收件根目录（绝对路径）。"""
    return os.path.join(hass.config.config_dir, *FILE_INBOX_SUBDIR)


def _check_switch(hass: HomeAssistant) -> web.Response | None:
    """总开关（默认关）。关闭时任何文件接口一律 403。"""
    if not hass.data.get(DOMAIN, {}).get(FILE_UPLOAD_SWITCH_KEY, False):
        return _err("文件上传接口未启用（请在设备页打开「文件上传接口」开关）", 403)
    return None


def _decode_filename(raw: str) -> str:
    """multipart 的 filename 可能被以 latin-1 直传，尝试还原成 UTF-8。"""
    text = str(raw or "")
    if not text:
        return ""
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def _safe_name(raw: str) -> str:
    """净化文件名：只保留一段名字，去掉路径/非法字符/保留名，扩展名限长。"""
    name = os.path.basename(str(raw or "").replace("\\", "/")).strip()
    name = _ILLEGAL_CHARS.sub("_", name).strip(" .")
    if not name or name in (".", ".."):
        return ""
    stem, ext = os.path.splitext(name)
    stem = stem.strip(" .")[:FILE_INBOX_NAME_MAX] or "file"
    if stem.lower() in _WIN_RESERVED:
        stem = f"_{stem}"
    ext = re.sub(r"[^0-9A-Za-z.]", "", ext)[:11]
    return f"{stem}{ext}"


def _safe_dir(raw: str) -> str:
    """净化一级目录名（?dir=）：只取最后一段，替换非法字符，禁止 . 与 ..。

    只支持一级目录：`dir=a/b` 取 `b`（与文件名的 basename 行为一致），避免客户端指定多级路径。
    """
    name = os.path.basename(str(raw or "").strip().replace("\\", "/")).strip()
    name = _ILLEGAL_CHARS.sub("_", name).strip(" .")
    if not name or name in (".", ".."):
        return ""
    if name.lower() in _WIN_RESERVED:
        name = f"_{name}"
    return name[:FILE_INBOX_DIR_MAX]


def _display_name(stored: str) -> str:
    """展示名。v6.4.0 的旧文件带 `HHMMSS_xxxxxxxx_` 前缀，这里剥掉；新文件原样返回。"""
    return _STORED_PREFIX.sub("", os.path.basename(stored))


def _target_paths(day_dir: str, safe_name: str) -> tuple[str, str]:
    """返回 (最终路径, 临时 .part 路径)。

    最终文件名 = 上传时的原始文件名（已净化），同名直接覆盖 —— 不做时间戳/随机前缀。
    临时文件用随机隐藏名，写完 os.replace 原子替换，避免列表/下载读到半截文件。
    """
    return (
        os.path.join(day_dir, safe_name),
        os.path.join(day_dir, f".upload_{uuid.uuid4().hex[:8]}.part"),
    )


def _cleanup_part(path: str) -> None:
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError as exc:
        _LOGGER.debug("file_inbox.py:158 忽略异常: %s", exc)


def _write_stream(src, part_path: str, max_bytes: int) -> tuple[int, str]:
    """把文件对象写入 part_path，返回 (字节数, sha256)；超限抛 ValueError。"""
    digest = hashlib.sha256()
    size = 0
    with open(part_path, "wb") as fh:
        while True:
            chunk = src.read(_CHUNK)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                raise ValueError(f"文件超过上限 {max_bytes // 1048576} MB")
            digest.update(chunk)
            fh.write(chunk)
    return size, digest.hexdigest()


def _dir_usage(root: str) -> tuple[int, int]:
    """递归统计收件目录，返回 (文件数, 总字节)。

    覆盖所有布局：根目录散文件、日期子目录、dir 子目录（含 dir/日期 两级组合）；
    跳过 .part 等隐藏临时文件（不该计入配额）。
    """
    count = total = 0
    for path in _iter_files(root):
        try:
            total += os.stat(path).st_size
            count += 1
        except OSError:
            continue
    return count, total


def _quota_error(root: str) -> str:
    """目录总量 / 磁盘剩余两道兜底；返回空串表示放行。"""
    if FILE_INBOX_MAX_TOTAL_MB > 0:
        _, used = _dir_usage(root)
        if used >= FILE_INBOX_MAX_TOTAL_MB * 1024 * 1024:
            return f"收件目录已达上限 {FILE_INBOX_MAX_TOTAL_MB} MB，请先清理旧文件"
    if FILE_INBOX_MIN_FREE_MB > 0:
        try:
            free = shutil.disk_usage(root).free
        except OSError:
            free = 0
        if free and free < FILE_INBOX_MIN_FREE_MB * 1024 * 1024:
            return f"磁盘剩余空间不足 {FILE_INBOX_MIN_FREE_MB} MB，已拒绝写入"
    return ""


def _resolve(root: str, file_id: str) -> str | None:
    """把 id（相对路径）解析成真实文件路径；越界/穿越/不存在返回 None。

    统一委托 security.paths（拒绝绝对路径、隐藏段、符号链接逃逸）。
    """
    try:
        return _sec_paths.resolve_under_root(
            root, str(file_id or "").strip(), expect="file", must_exist=True)
    except _sec_paths.PathDenied:
        return None


def _iter_files(base: str, depth: int = 0):
    """递归列出文件（深度 ≤ 3：根 → dir → 日期目录），跳过隐藏/临时文件与符号链接。"""
    if os.path.isfile(base):
        yield base
        return
    if depth > 2:
        return
    try:
        with os.scandir(base) as it:
            entries = list(it)
    except OSError:
        return
    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            if entry.is_file(follow_symlinks=False):
                yield entry.path
            elif entry.is_dir(follow_symlinks=False):
                yield from _iter_files(entry.path, depth + 1)
        except OSError:
            continue


def _scan_files(root: str, day: str, keyword: str, limit: int) -> dict[str, Any]:
    """扫描收件目录（可按日期目录 / 关键词过滤），按修改时间倒序。

    day 给定时同时扫描「根/<day>/」与「根/<dir>/<day>/」—— 后者是 dir 与 date_dir 的组合布局。
    """
    root = os.path.abspath(root)
    bases: list[str] = [root]
    if day:
        bases = [os.path.join(root, day)]
        try:
            with os.scandir(root) as it:
                for entry in it:
                    if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                        continue
                    candidate = os.path.join(entry.path, day)
                    if os.path.isdir(candidate):
                        bases.append(candidate)
        except OSError as exc:
            _LOGGER.debug("file_inbox.py:267 忽略异常: %s", exc)

    items: list[dict[str, Any]] = []
    total_size = 0
    for base in bases:
        for path in _iter_files(base):
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if keyword and keyword not in rel.lower():
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            total_size += st.st_size
            items.append({
                "id": rel,
                "name": _display_name(path),
                "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "_mtime": st.st_mtime,
            })
    items.sort(key=lambda item: item["_mtime"], reverse=True)
    total = len(items)
    for item in items:
        item.pop("_mtime", None)
    return {
        "files": items[:limit],
        "total": total,
        "total_size": total_size,
        "limit": limit,
    }


# =========================================================================== #
#  1. POST /api/ha_data_store/file/upload — 上传                              #
# =========================================================================== #
class FileUploadView(_BaseDBView):
    """接收文件（multipart/form-data 字段 file 或 raw application/octet-stream）。

    参数：source（来源标识，仅日志/返回用）、name（覆盖原文件名）、
          dir（收件根下的一级子目录名，可选；只取最后一段）、
          date_dir（默认 1=再按日期分子目录；0/false/no/off=平铺）、key（API Key）
    返回：{success, id, name, size, mime, sha256, source, overwritten, dir, date_dir, path, url}
    """

    url = "/api/ha_data_store/file/upload"
    perm_group = "file_upload"
    name = "api:ha_data_store:file_upload"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := _check_switch(hass)):
            return resp
        if (resp := self._check_api_enabled(request)):
            return resp

        root = _root(hass)
        try:
            await hass.async_add_executor_job(
                functools.partial(os.makedirs, root, exist_ok=True)
            )
        except OSError as exc:
            _log("error", "[file_inbox] 创建收件目录失败 %s: %s", root, exc)
            return _err(f"无法创建收件目录: {_safe_error(exc)}", 500)

        quota = await hass.async_add_executor_job(_quota_error, root)
        if quota:
            _log("warning", "[file_inbox] 拒绝上传（配额）: %s", quota)
            return _err(quota, 507)

        source = str(request.query.get("source") or "").strip()[:32]
        override = _decode_filename(request.query.get("name") or "")
        ctype = str(request.headers.get("Content-Type") or "").lower()
        remote = request.remote or "-"
        # 目录布局：dir（一级子目录，可选）× date_dir（默认按日期分子目录）正交组合
        #   dir=报告&date_dir=1 → 报告/20261130/；dir=报告&date_dir=0 → 报告/
        sub_dir = _safe_dir(request.query.get("dir") or "")
        use_date_dir = str(request.query.get("date_dir") or "").strip().lower() not in (
            "0", "false", "no", "off",
        )

        # 先看声明长度：明显超限的直接拒绝，不读 body（HA 层 16MiB 之上由 aiohttp 兜）
        try:
            declared = int(request.headers.get("Content-Length") or 0)
        except ValueError:
            declared = 0
        if declared and declared > FILE_INBOX_MAX_BYTES + 2 * 1024 * 1024:
            _log("warning", "[file_inbox] 拒绝上传（声明 %d 字节超限） from=%s", declared, remote)
            return _err(f"文件超过上限 {FILE_INBOX_MAX_BYTES // 1048576} MB", 413)

        mime = "application/octet-stream"
        src = None
        raw_name = ""
        if ctype.startswith("multipart/"):
            try:
                form = await request.post()
            except Exception as exc:  # noqa: BLE001
                _log("warning", "[file_inbox] multipart 解析失败 from=%s: %s", remote, exc)
                return _err(f"multipart 解析失败: {_safe_error(exc)}", 400)
            field = form.get("file")
            if not isinstance(field, web.FileField):
                return _err("缺少 file 字段（multipart/form-data）", 400)
            src = field.file
            raw_name = override or _decode_filename(field.filename or "file")
            mime = str(field.headers.get("Content-Type") or "").split(";")[0] or mime
        else:
            try:
                data = await request.content.read()
            except Exception as exc:  # noqa: BLE001
                _log("warning", "[file_inbox] 读取请求体失败 from=%s: %s", remote, exc)
                return _err(f"读取请求体失败（可能超过 HA 16MB 上限）: {_safe_error(exc)}", 413)
            src = io.BytesIO(data)
            raw_name = override or _decode_filename(request.query.get("filename") or "file")
            mime = ctype.split(";")[0] or mime

        safe = _safe_name(raw_name) or "file"
        day = datetime.now().strftime("%Y%m%d") if use_date_dir else ""
        dir_parts = [part for part in (sub_dir, day) if part]
        rel_final = "/".join(dir_parts + [safe])
        try:
            # 统一路径闸门：校验根内路径、拒绝符号链接父级/目标并创建父目录
            final_path = await hass.async_add_executor_job(
                _sec_paths.ensure_write_path, root, rel_final)
        except _sec_paths.PathDenied as exc:
            return _err(exc.public_message, exc.status if exc.status in (400, 403) else 403)
        except OSError as exc:
            return _err(f"无法创建目标目录: {_safe_error(exc)}", 500)
        target_dir = os.path.dirname(final_path)
        _, part_path = _target_paths(target_dir, safe)
        # 同名直接覆盖（磁盘名就是上传时的原名），只在日志里留痕
        def _prev() -> tuple[bool, int]:
            """(同名旧文件是否存在, 其大小)；磁盘 IO，放线程池。"""
            exists = os.path.isfile(final_path)
            try:
                return exists, (os.path.getsize(final_path) if exists else 0)
            except OSError:
                return exists, 0

        overwritten, prev_size = await hass.async_add_executor_job(_prev)

        started = time.time()
        try:
            size, sha256 = await hass.async_add_executor_job(
                _write_stream, src, part_path, FILE_INBOX_MAX_BYTES
            )
        except ValueError as exc:
            _cleanup_part(part_path)
            _log("warning", "[file_inbox] 拒绝上传（超限） name=%s from=%s: %s", safe, remote, exc)
            return _err(str(exc), 413)
        except OSError as exc:
            _cleanup_part(part_path)
            _log("error", "[file_inbox] 写盘失败 name=%s from=%s: %s", safe, remote, exc)
            return _err(f"写盘失败: {_safe_error(exc)}", 500)
        finally:
            try:
                src.close()
            except Exception:  # noqa: BLE001
                pass

        try:
            await hass.async_add_executor_job(os.replace, part_path, final_path)
        except OSError as exc:
            _cleanup_part(part_path)
            _log("error", "[file_inbox] 落盘失败 %s: %s", final_path, exc)
            return _err(f"落盘失败: {_safe_error(exc)}", 500)

        stored = os.path.basename(final_path)
        rel = "/".join(dir_parts + [stored]) if dir_parts else stored
        key = str(request.query.get("key") or "").strip()
        url = f"/api/ha_data_store/file/download?id={quote(rel)}"
        if key:
            url += f"&key={quote(key)}"
        _log(
            "info",
            "[file_inbox] 上传成功%s id=%s name=%s size=%d source=%s from=%s cost=%.0fms "
            "sha256=%s",
            f"（同名覆盖，旧文件 {prev_size} 字节）" if overwritten else "",
            rel, safe, size, source or "-", remote,
            (time.time() - started) * 1000, sha256[:16],
        )
        return self.json({
            "success": True,
            "id": rel,
            "name": safe,
            "size": size,
            "mime": mime,
            "sha256": sha256,
            "source": source,
            "overwritten": overwritten,
            "dir": sub_dir,
            "date_dir": bool(day),
            "path": f"config/{'/'.join(FILE_INBOX_SUBDIR)}/{rel}",
            "url": url,
        })


# =========================================================================== #
#  2. GET /api/ha_data_store/file/list — 列表                                 #
# =========================================================================== #
class FileListView(_BaseDBView):
    """扫描收件目录（不查库）。参数：date（YYYYMMDD，留空=全部）、q（关键词）、limit。"""

    url = "/api/ha_data_store/file/list"

    perm_group = "db_viewer"
    name = "api:ha_data_store:file_list"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := _check_switch(hass)):
            return resp
        if (resp := self._check_api_enabled(request)):
            return resp

        # 兼容 20261130 / 2026-11-30 / 2026/11/30 三种写法
        day = str(request.query.get("date") or "").strip().replace("-", "").replace("/", "")
        if day and not re.fullmatch(r"\d{8}", day):
            return _err("date 需为 YYYYMMDD（也接受 2026-11-30）", 400)
        keyword = str(request.query.get("q") or "").strip().lower()
        try:
            limit = max(1, min(int(request.query.get("limit") or 200), 2000))
        except ValueError:
            limit = 200

        data = await hass.async_add_executor_job(
            _scan_files, _root(hass), day, keyword, limit
        )
        return self.json({"success": True, **data})


# =========================================================================== #
#  3. GET /api/ha_data_store/file/download — 下载                             #
# =========================================================================== #
class FileDownloadView(_BaseDBView):
    """按 id 下载（web.FileResponse 自带 Range，可拖进度条）。?inline=1 内联显示。"""

    url = "/api/ha_data_store/file/download"

    perm_group = "db_viewer"
    name = "api:ha_data_store:file_download"

    async def get(self, request: web.Request) -> web.StreamResponse:
        hass: HomeAssistant = request.app["hass"]
        if (resp := _check_switch(hass)):
            return resp
        if (resp := self._check_api_enabled(request)):
            return resp

        full = await hass.async_add_executor_job(
            _resolve, _root(hass), request.query.get("id") or ""
        )
        if not full:
            return _err("文件不存在或 id 非法", 404)

        inline = str(request.query.get("inline") or "").lower() in ("1", "true", "yes")
        disposition = "inline" if inline else "attachment"
        name = quote(_display_name(full))
        return web.FileResponse(full, headers={
            # RFC 5987：中文文件名在各浏览器都能正常落盘
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{name}",
            "Cache-Control": "private, max-age=0, must-revalidate",
        })


# =========================================================================== #
#  4. DELETE /api/ha_data_store/file/delete — 删除                            #
# =========================================================================== #
class FileDeleteView(_BaseDBView):
    """按 id 删除（realpath 必须落在收件根目录内）。"""

    url = "/api/ha_data_store/file/delete"

    perm_group = "db_edit"
    name = "api:ha_data_store:file_delete"

    async def delete(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := _check_switch(hass)):
            return resp
        if (resp := self._check_api_enabled(request)):
            return resp

        root = _root(hass)
        full = await hass.async_add_executor_job(
            _resolve, root, request.query.get("id") or ""
        )
        if not full:
            return _err("文件不存在或 id 非法", 404)
        try:
            await hass.async_add_executor_job(os.remove, full)
        except OSError as exc:
            _log("error", "[file_inbox] 删除失败 %s: %s", full, exc)
            return _err(f"删除失败: {_safe_error(exc)}", 500)

        rel = os.path.relpath(full, root).replace(os.sep, "/")
        _log("info", "[file_inbox] 删除成功 id=%s from=%s", rel, request.remote or "-")
        return self.json({"success": True, "id": rel})


# =========================================================================== #
#  注册入口                                                                     #
# =========================================================================== #
def register_api_views(hass: HomeAssistant, db_path: str) -> None:
    """注册文件接收 API。由 __init__._register_api_views 调用。"""
    hass.http.register_view(FileUploadView(db_path))
    hass.http.register_view(FileListView(db_path))
    hass.http.register_view(FileDownloadView(db_path))
    hass.http.register_view(FileDeleteView(db_path))
    _LOGGER.info(
        "[file_inbox] API 已注册：/api/ha_data_store/file/{upload,list,download,delete}"
    )
