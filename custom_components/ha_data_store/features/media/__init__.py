"""媒体 API：播放列表、歌曲、歌词、封面、播放队列、正在播放。

主要接口
--------
GET/POST/DELETE  /api/ha_data_store/media/playlists                  播放列表
PATCH/DELETE     /api/ha_data_store/media/playlists/{playlist_id}    单个列表
GET/POST         /api/ha_data_store/media/playlists/{playlist_id}/songs  列表内歌曲
PATCH/DELETE     /api/ha_data_store/media/songs/{song_id}            歌曲
GET              /api/ha_data_store/media/songs/{song_id}/lyrics     歌词
GET              /api/ha_data_store/media/songs/{song_id}/cover      封面
GET/POST         /api/ha_data_store/media/queue                      播放队列
GET/POST/DELETE  /api/ha_data_store/media/now_playing                正在播放

对外提供
--------
MediaPlaylistView, MediaPlaylistItemView, MediaSongsView, MediaSongItemView,
MediaLyricsView, MediaCoverView, MediaQueueView, MediaNowPlayingView

依赖
----
api_base（_BaseDBView）
const（TABLE_MEDIA_PLAYLISTS / TABLE_MEDIA_SONGS / TABLE_MEDIA_QUEUE / TABLE_MEDIA_NOW_PLAYING）
logger（_log_local）

维护提示
--------
封面/歌词读的是 `media_meta.py` 缓存的本地文件，不是实时扫描；
`MediaNowPlayingView` 的写入来自 `sensor.py` 的媒体监听，改字段要两边对齐。
"""
from __future__ import annotations

import logging

_LOGGER = logging.getLogger(__name__)

import json
import os
import sqlite3
from datetime import datetime
from urllib.parse import unquote

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...core.api_base import _BaseDBView, _safe_error
from ...const import (
    TABLE_MEDIA_NOW_PLAYING,
    TABLE_MEDIA_PLAYLISTS,
    TABLE_MEDIA_QUEUE,
    TABLE_MEDIA_SONGS,
)
from ...core.utils.logger import get_logger as _log_local


class MediaPlaylistView(_BaseDBView):
    """播放列表集合操作。
    GET    /api/ha_data_store/media/playlists?user=xxx       → 列出用户播放列表（含 songs 元数据，不含 lyrics）
    GET    /api/ha_data_store/media/playlists?users=true     → 列出所有用户
    POST   /api/ha_data_store/media/playlists               → 新建播放列表
    """

    url = "/api/ha_data_store/media/playlists"

    perm_group = "api_data"
    name = "api:ha_data_store:media_playlists"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        db_path = self._db_path
        user = request.query.get("user", "").strip()
        list_users = request.query.get("users", "").strip().lower() in ("true", "1")

        def _list_users():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                rows = conn.execute(
                    f"SELECT DISTINCT user_name FROM {TABLE_MEDIA_PLAYLISTS} ORDER BY user_name"
                ).fetchall()
                return [{"user_name": r[0]} for r in rows]
            finally:
                conn.close()

        def _list_playlists():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                if user:
                    rows = conn.execute(
                        f"SELECT * FROM {TABLE_MEDIA_PLAYLISTS} WHERE user_name = ? ORDER BY name",
                        (user,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT * FROM {TABLE_MEDIA_PLAYLISTS} ORDER BY user_name, name"
                    ).fetchall()
                playlists = []
                for r in rows:
                    d = dict(r)
                    # 查子表歌曲（不带 lyrics 列，列表轻量化）
                    songs = conn.execute(
                        f"SELECT id, playlist_id, sort_order, media_content_id, media_type, "
                        f"title, artist, album, duration, has_cover, has_lyrics, extra, "
                        f"created_at, updated_at FROM {TABLE_MEDIA_SONGS} "
                        f"WHERE playlist_id = ? ORDER BY sort_order",
                        (d["id"],),
                    ).fetchall()
                    d["songs"] = [dict(s) for s in songs]
                    d["song_count"] = len(songs)
                    playlists.append(d)
                return {"playlists": playlists, "total": len(rows)}
            finally:
                conn.close()

        try:
            if list_users:
                data = await self._exec_in_executor(hass, _list_users)
                return self.json({"success": True, "data": data})
            data = await self._exec_in_executor(hass, _list_playlists)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        db_path = self._db_path
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)

        user_name = (body.get("user_name") or "").strip()
        name = (body.get("name") or "").strip()
        if not user_name:
            return self.json({"success": False, "error": "user_name 必填"}, status_code=400)
        if not name:
            return self.json({"success": False, "error": "name 必填"}, status_code=400)

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        def _save():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                cur = conn.execute(
                    f"INSERT OR IGNORE INTO {TABLE_MEDIA_PLAYLISTS} (user_name, name, created_at, updated_at) "
                    f"VALUES (?, ?, ?, ?)",
                    (user_name, name, now, now),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return {"success": False, "error": f"播放列表 '{name}' 已存在"}
                return {"success": True, "id": cur.lastrowid, "message": f"播放列表 '{name}' 已创建"}
            except Exception as exc:
                return {"success": False, "error": _safe_error(exc)}
            finally:
                conn.close()

        result = await self._exec_in_executor(hass, _save)
        return self.json(result)


class MediaPlaylistItemView(_BaseDBView):
    """单个播放列表操作。
    GET    /api/ha_data_store/media/playlists/{playlist_id}                  → 获取单个播放列表详情
    PUT    /api/ha_data_store/media/playlists/{playlist_id}                  → 重命名（body: {name}）
    PUT    /api/ha_data_store/media/playlists/{playlist_id}?refresh_meta=1   → 整列刷新元数据
    DELETE /api/ha_data_store/media/playlists/{playlist_id}                  → 删除播放列表（级联删歌曲）
    """

    url = "/api/ha_data_store/media/playlists/{playlist_id}"

    perm_group = "api_data"
    name = "api:ha_data_store:media_playlist_item"

    async def get(self, request: web.Request, playlist_id: str = "") -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        db_path = self._db_path
        playlist_id = request.match_info["playlist_id"]

        def _get():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    f"SELECT * FROM {TABLE_MEDIA_PLAYLISTS} WHERE id = ?", (playlist_id,)
                ).fetchone()
                if not row:
                    return {"success": False, "error": "播放列表不存在"}
                d = dict(row)
                songs = conn.execute(
                    f"SELECT id, playlist_id, sort_order, media_content_id, media_type, "
                    f"title, artist, album, duration, has_cover, has_lyrics, extra, "
                    f"created_at, updated_at FROM {TABLE_MEDIA_SONGS} "
                    f"WHERE playlist_id = ? ORDER BY sort_order",
                    (playlist_id,),
                ).fetchall()
                d["songs"] = [dict(s) for s in songs]
                d["song_count"] = len(songs)
                return {"success": True, "data": d}
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(hass, _get)
            status = 404 if not result.get("success") else 200
            return self.json(result, status_code=status)
        except Exception as exc:
            _LOGGER.exception("[media] GET playlist/%s 异常", playlist_id)
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def put(self, request: web.Request, playlist_id: str = "") -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        db_path = self._db_path
        playlist_id = request.match_info["playlist_id"]
        refresh_meta = request.query.get("refresh_meta", "").strip().lower() in ("true", "1")

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if refresh_meta:
            # 整列刷新元数据
            from .media_meta import resolve_media_path, probe_media_meta

            def _refresh():
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    rows = conn.execute(
                        f"SELECT id, media_content_id FROM {TABLE_MEDIA_SONGS} "
                        f"WHERE playlist_id = ? ORDER BY sort_order",
                        (playlist_id,),
                    ).fetchall()
                    refreshed = 0
                    failed = []
                    for song_id, media_content_id in rows:
                        full = resolve_media_path(hass, media_content_id or "")
                        if not full:
                            failed.append({"id": song_id, "media_content_id": media_content_id,
                                           "reason": "路径解析失败(文件未找到)"})
                            continue
                        try:
                            meta = probe_media_meta(full)
                            conn.execute(
                                f"UPDATE {TABLE_MEDIA_SONGS} SET title=?, artist=?, album=?, duration=?, "
                                f"has_cover=?, has_lyrics=?, lyrics=?, updated_at=? WHERE id=?",
                                (meta["title"], meta["artist"], meta["album"], meta["duration"],
                                 1 if meta["has_cover"] else 0, 1 if meta["has_lyrics"] else 0,
                                 meta["lyrics"], now, song_id),
                            )
                            refreshed += 1
                        except Exception as exc:
                            failed.append({"id": song_id, "media_content_id": media_content_id,
                                           "reason": f"探测异常: {_safe_error(exc)}"})
                    conn.execute(
                        f"UPDATE {TABLE_MEDIA_PLAYLISTS} SET updated_at = ? WHERE id = ?",
                        (now, playlist_id),
                    )
                    conn.commit()
                    _LOGGER.info("[media] 刷新元数据 playlist=%s refreshed=%d failed=%d",
                                 playlist_id, refreshed, len(failed))
                    return {"success": True,
                            "message": f"已刷新 {refreshed} 首，失败 {len(failed)} 首",
                            "refreshed": refreshed, "failed_count": len(failed),
                            "failed": failed[:20]}
                finally:
                    conn.close()

            try:
                result = await self._exec_in_executor(hass, _refresh)
                return self.json(result)
            except Exception as exc:
                _LOGGER.exception("[media] PUT refresh playlist/%s 异常", playlist_id)
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        # 普通重命名
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        name = (body.get("name") or "").strip()
        if not name:
            return self.json({"success": False, "error": "缺少 name 字段"}, status_code=400)

        def _rename():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"UPDATE {TABLE_MEDIA_PLAYLISTS} SET name = ?, updated_at = ? WHERE id = ?",
                    (name, now, playlist_id),
                )
                conn.commit()
                return {"success": True, "message": f"已重命名为 '{name}'"}
            finally:
                conn.close()

        result = await self._exec_in_executor(hass, _rename)
        return self.json(result)

    async def delete(self, request: web.Request, playlist_id: str = "") -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        db_path = self._db_path
        playlist_id = request.match_info["playlist_id"]

        def _delete():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                # SQLite 默认未开启外键约束，手动删子表
                conn.execute(f"DELETE FROM {TABLE_MEDIA_SONGS} WHERE playlist_id = ?", (playlist_id,))
                conn.execute(f"DELETE FROM {TABLE_MEDIA_PLAYLISTS} WHERE id = ?", (playlist_id,))
                conn.commit()
                return {"success": True, "message": "播放列表已删除"}
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(hass, _delete)
            return self.json(result)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class MediaSongsView(_BaseDBView):
    """向播放列表添加歌曲（支持单首或批量 items/media_content_ids）。
    POST /api/ha_data_store/media/playlists/{playlist_id}/songs
    Body: { "media_content_id": "...", "media_type": "music", "sort_order": 0, "title": "..." }
      或 { "items": [{"media_content_id": "...", "title": "..."}, ...] }
      或 { "media_content_ids": ["...", "..."] }
    """

    url = "/api/ha_data_store/media/playlists/{playlist_id}/songs"

    perm_group = "api_data"
    name = "api:ha_data_store:media_songs"

    async def post(self, request: web.Request, playlist_id: str = "") -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        db_path = self._db_path
        playlist_id = request.match_info["playlist_id"]
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为 JSON 对象"}, status_code=400)

        raw_items = body.get("items")
        if isinstance(raw_items, list):
            source_items = raw_items
        elif isinstance(body.get("media_content_ids"), list):
            source_items = [{"media_content_id": x} for x in body.get("media_content_ids") or []]
        else:
            source_items = [{
                "media_content_id": body.get("media_content_id"),
                "media_type": body.get("media_type", "music"),
                "title": body.get("title", ""),
                "sort_order": body.get("sort_order"),
                "extra": body.get("extra", {}),
            }]

        items = []
        for raw in source_items:
            if isinstance(raw, str):
                raw = {"media_content_id": raw}
            if not isinstance(raw, dict):
                continue
            mid = str(raw.get("media_content_id") or "").strip()
            if not mid:
                continue
            title = str(raw.get("title") or "").strip()
            if not title:
                try:
                    base = unquote(mid.rstrip("/").split("/")[-1])
                    title = os.path.splitext(base)[0]
                except Exception:  # noqa: BLE001
                    title = ""
            extra_raw = raw.get("extra", {})
            extra = (json.dumps(extra_raw, ensure_ascii=False)
                     if isinstance(extra_raw, (dict, list)) else "{}")
            items.append({
                "media_content_id": mid,
                "media_type": str(raw.get("media_type") or "music"),
                "title": title,
                "sort_order": raw.get("sort_order"),
                "extra": extra,
            })
        if not items:
            return self.json({"success": False, "error": "media_content_id 必填"}, status_code=400)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        def _add():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                # 校验播放列表存在
                row = conn.execute(
                    f"SELECT id FROM {TABLE_MEDIA_PLAYLISTS} WHERE id = ?", (playlist_id,)
                ).fetchone()
                if not row:
                    return {"success": False, "error": "播放列表不存在"}
                max_row = conn.execute(
                    f"SELECT MAX(sort_order) FROM {TABLE_MEDIA_SONGS} WHERE playlist_id = ?",
                    (playlist_id,),
                ).fetchone()
                next_order = (max_row[0] if max_row and max_row[0] is not None else -1) + 1
                ids = []
                song_rows = []
                for item in items:
                    so = item.get("sort_order")
                    if so is None:
                        sort_order = next_order
                    else:
                        try:
                            sort_order = int(so)
                        except (TypeError, ValueError):
                            sort_order = next_order
                    next_order = max(next_order, sort_order + 1)
                    cur = conn.execute(
                        f"INSERT INTO {TABLE_MEDIA_SONGS} "
                        f"(playlist_id, sort_order, media_content_id, media_type, title, "
                        f"has_cover, has_lyrics, extra, created_at, updated_at) "
                        f"VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, ?)",
                        (playlist_id, sort_order, item["media_content_id"],
                         item["media_type"], item["title"], item["extra"], now, now),
                    )
                    ids.append(cur.lastrowid)
                    song_rows.append({"id": cur.lastrowid, "sort_order": sort_order})
                conn.commit()
                return {
                    "success": True,
                    "count": len(ids),
                    "ids": ids,
                    "songs": song_rows,
                    "id": ids[0] if len(ids) == 1 else None,
                    "sort_order": song_rows[0]["sort_order"] if song_rows else 0,
                    "message": f"已添加 {len(ids)} 首歌曲",
                }
            except Exception as exc:
                return {"success": False, "error": _safe_error(exc)}
            finally:
                conn.close()

        result = await self._exec_in_executor(hass, _add)
        status = 404 if "不存在" in str(result.get("error", "")) else 200
        return self.json(result, status_code=status)


class MediaSongItemView(_BaseDBView):
    """单首歌曲操作。
    PUT    /api/ha_data_store/media/songs/{song_id}                  → 调序（body: {sort_order}）
    PUT    /api/ha_data_store/media/songs/{song_id}?refresh_meta=1   → 单首刷新元数据
    DELETE /api/ha_data_store/media/songs/{song_id}                  → 删除单首
    """

    url = "/api/ha_data_store/media/songs/{song_id}"

    perm_group = "api_data"
    name = "api:ha_data_store:media_song_item"

    async def put(self, request: web.Request, song_id: str = "") -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        db_path = self._db_path
        song_id = request.match_info["song_id"]
        refresh_meta = request.query.get("refresh_meta", "").strip().lower() in ("true", "1")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if refresh_meta:
            from .media_meta import resolve_media_path, probe_media_meta

            def _refresh():
                conn = sqlite3.connect(db_path, timeout=30)
                try:
                    row = conn.execute(
                        f"SELECT media_content_id FROM {TABLE_MEDIA_SONGS} WHERE id = ?", (song_id,)
                    ).fetchone()
                    if not row:
                        return {"success": False, "error": "歌曲不存在"}
                    media_content_id = row[0] or ""
                    full = resolve_media_path(hass, media_content_id)
                    if not full:
                        return {"success": False,
                                "error": f"无法解析音乐文件路径: {media_content_id}（详见 HA 日志 [media_meta]）"}
                    meta = probe_media_meta(full)
                    conn.execute(
                        f"UPDATE {TABLE_MEDIA_SONGS} SET title=?, artist=?, album=?, duration=?, "
                        f"has_cover=?, has_lyrics=?, lyrics=?, updated_at=? WHERE id=?",
                        (meta["title"], meta["artist"], meta["album"], meta["duration"],
                         1 if meta["has_cover"] else 0, 1 if meta["has_lyrics"] else 0,
                         meta["lyrics"], now, song_id),
                    )
                    conn.commit()
                    return {"success": True, "message": "元数据已刷新", "meta": meta}
                finally:
                    conn.close()

            try:
                result = await self._exec_in_executor(hass, _refresh)
                status = 404 if "不存在" in str(result.get("error", "")) else 200
                return self.json(result, status_code=status)
            except Exception as exc:
                return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

        # 普通调序
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        sort_order = body.get("sort_order")
        if sort_order is None:
            return self.json({"success": False, "error": "缺少 sort_order 字段"}, status_code=400)

        def _reorder():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(
                    f"UPDATE {TABLE_MEDIA_SONGS} SET sort_order = ?, updated_at = ? WHERE id = ?",
                    (int(sort_order), now, song_id),
                )
                conn.commit()
                return {"success": True, "message": "顺序已更新"}
            finally:
                conn.close()

        result = await self._exec_in_executor(hass, _reorder)
        return self.json(result)

    async def delete(self, request: web.Request, song_id: str = "") -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        db_path = self._db_path
        song_id = request.match_info["song_id"]

        def _delete():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                conn.execute(f"DELETE FROM {TABLE_MEDIA_SONGS} WHERE id = ?", (song_id,))
                conn.commit()
                return {"success": True, "message": "歌曲已删除"}
            finally:
                conn.close()

        result = await self._exec_in_executor(hass, _delete)
        return self.json(result)


class MediaLyricsView(_BaseDBView):
    """获取单首歌词。
    GET /api/ha_data_store/media/songs/{song_id}/lyrics → { "lyrics": "...", "has_lyrics": true }
    """

    url = "/api/ha_data_store/media/songs/{song_id}/lyrics"

    perm_group = "api_data"
    name = "api:ha_data_store:media_lyrics"

    async def get(self, request: web.Request, song_id: str = "") -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        db_path = self._db_path
        song_id = request.match_info["song_id"]

        def _get():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                row = conn.execute(
                    f"SELECT lyrics, has_lyrics FROM {TABLE_MEDIA_SONGS} WHERE id = ?", (song_id,)
                ).fetchone()
                if not row:
                    return {"success": False, "error": "歌曲不存在"}
                return {"success": True, "lyrics": row[0] or "", "has_lyrics": bool(row[1])}
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(hass, _get)
            status = 404 if not result.get("success") else 200
            return self.json(result, status_code=status)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class MediaCoverView(_BaseDBView):
    """获取单首封面图（二进制）。
    GET /api/ha_data_store/media/songs/{song_id}/cover → image/jpeg|png
    """

    url = "/api/ha_data_store/media/songs/{song_id}/cover"

    perm_group = "api_data"
    name = "api:ha_data_store:media_cover"

    async def get(self, request: web.Request, song_id: str = "") -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        db_path = self._db_path
        song_id = request.match_info["song_id"]

        def _get_path():
            conn = sqlite3.connect(db_path, timeout=30)
            try:
                row = conn.execute(
                    f"SELECT media_content_id, has_cover FROM {TABLE_MEDIA_SONGS} WHERE id = ?",
                    (song_id,),
                ).fetchone()
                if not row:
                    return None, "歌曲不存在"
                if not row[1]:
                    return None, "无内嵌封面"
                return row[0], None
            finally:
                conn.close()

        try:
            media_content_id, err = await self._exec_in_executor(hass, _get_path)
            if err:
                status = 404 if "不存在" in err else 404
                return self.json({"success": False, "error": err}, status_code=status)
            # 解析路径 + 提取封面
            from .media_meta import resolve_media_path, extract_cover

            def _extract():
                full = resolve_media_path(hass, media_content_id or "")
                if not full:
                    return None
                return extract_cover(full)

            cover = await self._exec_in_executor(hass, _extract)
            if not cover:
                return self.json({"success": False, "error": "无法提取封面"}, status_code=404)
            mime, data = cover
            return web.Response(
                body=data,
                content_type=mime,
                headers={"Cache-Control": "public, max-age=86400"},
            )
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class MediaQueueView(_BaseDBView):
    """管理后端列表播放队列。
    GET    /api/ha_data_store/media/queue?entity_id=xxx&key=xxx        → 查询队列状态
    POST   /api/ha_data_store/media/queue?key=xxx                      → 设置队列
    DELETE /api/ha_data_store/media/queue?entity_id=xxx&key=xxx        → 停止队列
    """

    url = "/api/ha_data_store/media/queue"

    perm_group = "api_data"
    name = "api:ha_data_store:media_queue"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        entity_id = request.query.get("entity_id", "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "缺少 entity_id 参数"}, status_code=400)

        def _query():
            conn = sqlite3.connect(self._db_path)
            try:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    f"SELECT * FROM {TABLE_MEDIA_QUEUE} WHERE entity_id = ?",
                    (entity_id,),
                ).fetchone()
                if not row:
                    return None
                d = dict(row)
                if isinstance(d.get("tracks"), str):
                    d["tracks"] = json.loads(d["tracks"])
                return d
            finally:
                conn.close()

        try:
            data = await self._exec_in_executor(hass, _query)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "请求体需为 JSON 对象"}, status_code=400)

        entity_id = str(body.get("entity_id") or "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "entity_id 必填"}, status_code=400)
        tracks = body.get("tracks", [])
        if tracks is None:
            tracks = []
        if not isinstance(tracks, list):
            return self.json({"success": False, "error": "tracks 必须是数组"}, status_code=400)
        try:
            current_index = int(body.get("current_index", 0))
        except (TypeError, ValueError):
            return self.json({"success": False, "error": "current_index 必须是整数"}, status_code=400)
        if tracks:
            current_index = max(0, min(current_index, len(tracks) - 1))
        else:
            current_index = 0
        is_active = 1 if body.get("is_active", True) else 0

        _mq_log = _log_local()
        if _mq_log:
            _mq_log.info("[media_queue] POST 设置队列 entity=%s tracks=%d current_index=%d is_active=%d",
                     entity_id, len(tracks), current_index, is_active)

        now = __import__('datetime').datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            tracks_json = json.dumps(tracks, ensure_ascii=False)
        except (TypeError, ValueError):
            return self.json({"success": False, "error": "tracks 无法序列化为 JSON"}, status_code=400)

        def _save():
            conn = sqlite3.connect(self._db_path, timeout=30)
            try:
                conn.execute(
                    f"INSERT OR REPLACE INTO {TABLE_MEDIA_QUEUE} "
                    f"(entity_id, tracks, current_index, is_active, created_at, updated_at) "
                    f"VALUES (?, ?, ?, ?, ?, ?)",
                    (entity_id, tracks_json, current_index, is_active, now, now),
                )
                if not is_active:
                    conn.execute(
                        f"DELETE FROM {TABLE_MEDIA_NOW_PLAYING} WHERE entity_id = ?",
                        (entity_id,),
                    )
                conn.commit()
                return {"success": True, "message": "队列已设置"}
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(hass, _save)
            return self.json(result)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        entity_id = request.query.get("entity_id", "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "缺少 entity_id 参数"}, status_code=400)

        _mq_log = _log_local()
        if _mq_log:
            _mq_log.info("[media_queue] DELETE 停止队列 entity=%s", entity_id)

        def _stop():
            conn = sqlite3.connect(self._db_path, timeout=30)
            try:
                conn.execute(
                    f"UPDATE {TABLE_MEDIA_QUEUE} SET is_active = 0, updated_at = ? WHERE entity_id = ?",
                    (__import__('datetime').datetime.now().strftime("%Y-%m-%d %H:%M:%S"), entity_id),
                )
                conn.execute(
                    f"DELETE FROM {TABLE_MEDIA_NOW_PLAYING} WHERE entity_id = ?",
                    (entity_id,),
                )
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _stop)
            return self.json({"success": True, "message": "队列已停止"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)


class MediaNowPlayingView(_BaseDBView):
    """记录前端正在播放的歌曲上下文（entity_id → song_id, playlist_id, user）。
    前端点歌/切歌时 POST 上报；打开弹窗时 GET 查询恢复；停止时 DELETE 清除。
    updated_at 由后端写入，不接收前端传入。
    """

    url = "/api/ha_data_store/media/now_playing"

    perm_group = "api_data"
    name = "api:ha_data_store:media_now_playing"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        entity_id = request.query.get("entity_id", "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "缺少 entity_id 参数"}, status_code=400)

        def _query():
            conn = sqlite3.connect(self._db_path)
            try:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    f"SELECT entity_id, song_id, playlist_id, user, updated_at "
                    f"FROM {TABLE_MEDIA_NOW_PLAYING} WHERE entity_id = ?",
                    (entity_id,),
                ).fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

        try:
            data = await self._exec_in_executor(hass, _query)
            return self.json({"success": True, "data": data})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)

        entity_id = (body.get("entity_id") or "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "entity_id 必填"}, status_code=400)
        song_id = body.get("song_id")
        playlist_id = body.get("playlist_id")
        user = (body.get("user") or "").strip()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _np_log = _log_local()
        if _np_log:
            _np_log.info("[media_now_playing] POST entity=%s song_id=%s playlist_id=%s user=%s",
                     entity_id, song_id, playlist_id, user)

        def _save():
            conn = sqlite3.connect(self._db_path)
            try:
                conn.execute(
                    f"INSERT OR REPLACE INTO {TABLE_MEDIA_NOW_PLAYING} "
                    f"(entity_id, song_id, playlist_id, user, updated_at) "
                    f"VALUES (?, ?, ?, ?, ?)",
                    (entity_id, song_id, playlist_id, user, now),
                )
                conn.commit()
                return {"success": True, "message": "已记录正在播放"}
            finally:
                conn.close()

        try:
            result = await self._exec_in_executor(hass, _save)
            return self.json(result)
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def delete(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if (resp := self._check_api_enabled(request)):
            return resp
        entity_id = request.query.get("entity_id", "").strip()
        if not entity_id:
            return self.json({"success": False, "error": "缺少 entity_id 参数"}, status_code=400)

        def _delete():
            conn = sqlite3.connect(self._db_path)
            try:
                conn.execute(
                    f"DELETE FROM {TABLE_MEDIA_NOW_PLAYING} WHERE entity_id = ?",
                    (entity_id,),
                )
                conn.commit()
            finally:
                conn.close()

        try:
            await self._exec_in_executor(hass, _delete)
            return self.json({"success": True, "message": "已清除播放记录"})
        except Exception as exc:
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)
