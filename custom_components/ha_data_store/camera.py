"""「一生足迹」轨迹地图（camera 平台）。

设备页直接显示当天轨迹缩略图，点击实体 → HA 内置 more-info 弹窗（可全屏放大），
不会跳转到其他页面，也不需要打开 db_viewer。

底图：集成 data/china_city.json（省/市两级 GeoJSON，可选；不存在则只画轨迹）。
"""
from __future__ import annotations

import io
import json
import logging
import math
import os
import sqlite3
from datetime import datetime, timedelta

from homeassistant.components.camera import Camera
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, TABLE_FOOTPRINT_POINTS
from .footprint_entities import _force_entity_id, footprint_device_info

_LOGGER = logging.getLogger(__name__)

# 中国整体范围（底图固定投影，轨迹点超出时按轨迹自适应）
_CHINA_BBOX = (73.4, 3.8, 135.2, 53.6)

# 底图缓存：{mtime, features}
_GEO_CACHE: dict = {"mtime": 0.0, "features": []}


def _geo_features() -> list[dict]:
    """加载 china_city.json（按 mtime 缓存）；文件不存在返回空列表。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "china_city.json")
    if not os.path.isfile(path):
        return []
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return []
    if _GEO_CACHE["mtime"] == mtime and _GEO_CACHE["features"]:
        return _GEO_CACHE["features"]
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:  # noqa: BLE001
        _LOGGER.warning("[footprint] 底图加载失败: %s", exc)
        return []
    features = data.get("features") or [] if isinstance(data, dict) else []
    _GEO_CACHE["mtime"] = mtime
    _GEO_CACHE["features"] = features
    _LOGGER.info("[footprint] 底图已加载 features=%d", len(features))
    return features


def _query_date(hass: HomeAssistant) -> str:
    value = str(hass.data.get(DOMAIN, {}).get("footprint_query_date") or "")
    if not value:
        tz = int(hass.data.get(DOMAIN, {}).get("timezone", 8))
        value = (datetime.utcnow() + timedelta(hours=tz)).date().isoformat()
    return value


def _day_points(db_path: str, day: str) -> list[tuple[float, float]]:
    """当天全部点（所有 user），按时间排序；超过 6000 点时均匀抽稀。"""
    if not db_path or not os.path.isfile(db_path):
        return []
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        rows = conn.execute(
            f"SELECT lon, lat FROM {TABLE_FOOTPRINT_POINTS} WHERE date = ? ORDER BY ts, id",
            (day,),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    points = [(float(r[0]), float(r[1])) for r in rows if r[0] is not None and r[1] is not None]
    if len(points) > 6000:
        step = max(1, len(points) // 6000)
        points = points[::step] + [points[-1]]
    return points


def _fit_view(view: tuple, width: int, height: int) -> tuple:
    """把视窗扩成与画布相同的宽高比（经度按 cos(纬度) 折算），避免跨城市被拉伸。"""
    min_lon, min_lat, max_lon, max_lat = view
    span_lon = max(max_lon - min_lon, 1e-9)
    span_lat = max(max_lat - min_lat, 1e-9)
    cos_lat = max(0.2, math.cos(math.radians((min_lat + max_lat) / 2)))
    target = max(1, width) / max(1, height)
    geo = (span_lon * cos_lat) / span_lat
    new_lon, new_lat = span_lon, span_lat
    if geo < target:
        new_lon = target * span_lat / cos_lat          # 太窄 → 横向扩展
    elif geo > target:
        new_lat = span_lon * cos_lat / target          # 太扁 → 纵向扩展
    c_lon = (min_lon + max_lon) / 2
    c_lat = (min_lat + max_lat) / 2
    return (c_lon - new_lon / 2, c_lat - new_lat / 2,
            c_lon + new_lon / 2, c_lat + new_lat / 2)


def _render_map(db_path: str, day: str, width: int, height: int) -> bytes | None:
    """渲染当天轨迹 PNG；没有点或没有 Pillow 时返回 None。"""
    try:
        from PIL import Image, ImageDraw
    except ImportError:  # pragma: no cover
        _LOGGER.warning("[footprint] Pillow 不可用，无法生成轨迹图")
        return None

    points = _day_points(db_path, day)
    if not points:
        return None

    lons = [p[0] for p in points]
    lats = [p[1] for p in points]
    min_lon, max_lon = min(lons), max(lons)
    min_lat, max_lat = min(lats), max(lats)
    # 单点/极小范围时给一个最小视窗，避免除以 0 或极度放大
    span_lon = max(max_lon - min_lon, 0.01)
    span_lat = max(max_lat - min_lat, 0.01)
    pad_lon = span_lon * 0.15
    pad_lat = span_lat * 0.15
    view = _fit_view(
        (min_lon - pad_lon, min_lat - pad_lat, max_lon + pad_lon, max_lat + pad_lat),
        width, height,
    )
    vw = view[2] - view[0]
    vh = view[3] - view[1]
    # 等比例投影：纬度 1° = k 像素，经度 1° = k·cos(中心纬度) 像素。
    # 旧写法两轴各自拉满，跨城市（西安→烟台，东西 12.5°、南北 3.2°）会横向压扁。
    cos_lat = max(0.2, math.cos(math.radians((view[1] + view[3]) / 2)))
    k = min(width / (vw * cos_lat), height / vh)
    offset_x = (width - vw * k * cos_lat) / 2
    offset_y = (height - vh * k) / 2

    def px(lon: float) -> float:
        return (lon - view[0]) * k * cos_lat + offset_x

    def py(lat: float) -> float:
        return (view[3] - lat) * k + offset_y

    img = Image.new("RGB", (width, height), (11, 18, 32))
    draw = ImageDraw.Draw(img)

    # 1) 省/市边界（只画与视窗有交集的部分由 PIL 自动裁剪）
    for feature in _geo_features():
        geom = (feature or {}).get("geometry") or {}
        gtype = geom.get("type")
        polys = []
        if gtype == "Polygon":
            polys = [geom.get("coordinates") or []]
        elif gtype == "MultiPolygon":
            polys = geom.get("coordinates") or []
        for poly in polys:
            for ring in poly or []:
                if len(ring) < 2:
                    continue
                draw.line(
                    [(px(float(p[0])), py(float(p[1]))) for p in ring],
                    fill=(47, 65, 86), width=1,
                )

    # 2) 轨迹
    if len(points) >= 2:
        draw.line([(px(lon), py(lat)) for lon, lat in points], fill=(233, 69, 96), width=3)
    # 3) 起点（绿）/ 终点（红）
    for (lon, lat), color in ((points[0], (46, 204, 113)), (points[-1], (231, 76, 60))):
        x, y = px(lon), py(lat)
        draw.ellipse([x - 6, y - 6, x + 6, y + 6], fill=color, outline=(255, 255, 255))

    # 4) 角标（避免中文字体缺失，用纯 ASCII）
    text = f"{day}  {len(points)} pts"
    draw.rectangle([8, 8, 8 + 9 * len(text) + 12, 34], fill=(0, 0, 0))
    draw.text((14, 14), text, fill=(210, 220, 235))

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


class FootprintMapCamera(Camera):
    """当天轨迹地图（点击实体 → HA 弹窗查看，可全屏放大）。"""

    _attr_has_entity_name = True
    _attr_name = "轨迹地图"
    _attr_icon = "mdi:map"
    _attr_is_streaming = False
    _attr_brand = "HA数据统一存储系统"
    _attr_unique_id = f"{DOMAIN}_footprint_map"
    _attr_suggested_object_id = "hds_footprint_map"
    _forced_entity_id = "camera.hds_footprint_map"

    def __init__(self, hass: HomeAssistant, db_path: str) -> None:
        super().__init__()
        self._hass = hass
        self._db_path = db_path
        self._attr_device_info = footprint_device_info(hass)
        self._attr_is_on = True
        self._cache: dict[tuple, bytes | None] = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        _force_entity_id(self._hass, "camera", self._attr_unique_id, self._forced_entity_id)

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        w = max(200, min(int(width or 1280), 2560))
        h = max(120, min(int(height or 720), 1600))
        day = _query_date(self._hass)
        key = (day, w, h)
        if key in self._cache:
            return self._cache[key]
        try:
            image = await self._hass.async_add_executor_job(
                _render_map, self._db_path, day, w, h
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[footprint] 轨迹图渲染失败: %s", exc)
            return None
        if len(self._cache) > 8:
            self._cache.clear()
        self._cache[key] = image
        return image


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    db_path = str(hass.data.get(DOMAIN, {}).get("db_path") or "")
    if not db_path:
        _LOGGER.warning("[footprint] camera 未就绪（缺少 db_path）")
        return
    async_add_entities([FootprintMapCamera(hass, db_path)])
