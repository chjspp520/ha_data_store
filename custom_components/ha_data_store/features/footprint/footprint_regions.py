"""行政区归属：regions.csv（WGS-84）→ 简化 → STRtree → 点定位。

设计：
  · **按需加载**：只有需要归属时才 `ensure_loaded()`；空闲 10 分钟由 Manager 调 `release_all()` 释放，
    不计算时不占内存；
  · **缓存**：首次解析 CSV（约 3200 个区县、800 万顶点）后写 `regions.csv.cache.json`
    （JSON + base64 WKB：元数据 + 简化几何），二次加载只反序列化 + 重建 STRtree（3~6 秒 vs 首次 30~60 秒）；
    不使用 pickle（避免反序列化可执行代码，旧 `.wkb` pickle 缓存会被忽略并重建）；
  · **只取区县（deep=2）**：省/市可由 `ext_path` 带出，减少一半几何；
  · **多环**：CSV 的 polygon 用 `;` 分环（舟山 262 环），每环一个 Polygon 组成 MultiPolygon；
  · **坐标系**：文件已由使用方转为 WGS-84（与 GPS 点一致），这里不再做转换。
"""
from __future__ import annotations

import base64
import csv
import json
import logging
import os
import threading
import time

from ...core.utils.logger import get_logger

_LOGGER = logging.getLogger(__name__)

try:
    from shapely import from_wkb, to_wkb
    from shapely.geometry import MultiPolygon, Point, Polygon
    from shapely.ops import unary_union
    from shapely.strtree import STRtree

    HAS_SHAPELY = True
except ImportError:  # pragma: no cover - 未安装依赖时静默降级
    HAS_SHAPELY = False

REGIONS_FILENAME = "regions.csv"
# 读取优先级：config/storage（升级不覆盖） → config/data → 集成自带 data/
STORAGE_SUBDIR = ("storage", "ha_data_store_regions")
DATA_SUBDIRS = (("data",), ("data",))
SIMPLIFY_TOLERANCE = 0.001   # 度，约 100 米；0 = 不简化
CACHE_VERSION = 2            # v2：JSON + base64 WKB（v1 为 pickle .wkb，已废弃）
CACHE_SUFFIX = ".cache.json"
LEGACY_CACHE_SUFFIX = ".wkb"
CACHE_MAGIC = "hds-regions-cache"
IDLE_SECONDS = 600           # 空闲释放阈值（秒）


def _log(level: str, msg: str, *args) -> None:
    lg = get_logger()
    if lg is None:
        return
    try:
        getattr(lg, level)(msg, *args)
    except Exception:  # noqa: BLE001
        pass


def _parse_meta(row: list[str]) -> dict | None:
    """id,pid,deep,name,ext_path,geo,polygon → {id,name,province,city,district}。"""
    try:
        adcode = str(row[0]).strip()
        name = str(row[3]).strip()
        ext = str(row[4]).strip()
    except (IndexError, TypeError):
        return None
    if not adcode or not name:
        return None
    parts = [part for part in ext.split(" ") if part]
    if len(parts) < 2:
        return None
    return {
        "id": adcode,
        "name": name,
        "level": 2,
        "province": parts[0],
        "city": parts[1] if len(parts) > 1 else "",
        "district": name,
    }


def _parse_polygon(text: str):
    """`lng lat,lng lat;...` → Polygon / MultiPolygon（环之间用 ; 分隔）。"""
    rings = []
    for ring in str(text or "").split(";"):
        coords = []
        for seg in ring.split(","):
            xy = seg.strip().split(" ")
            if len(xy) >= 2:
                try:
                    coords.append((float(xy[0]), float(xy[1])))
                except ValueError:
                    continue
        if len(coords) < 3:
            continue
        if coords[0] != coords[-1]:
            coords.append(coords[0])
        poly = Polygon(coords)
        if poly.is_empty:
            continue
        if not poly.is_valid:
            # 自相交的环先修复，修不好才丢弃
            poly = poly.buffer(0)
            if poly.is_empty:
                continue
        rings.append(poly)
    if not rings:
        return None
    if len(rings) == 1:
        return rings[0]
    try:
        return MultiPolygon(rings)
    except Exception:  # noqa: BLE001 - 环重叠/包含时合并
        try:
            merged = unary_union(rings)
            return merged if not merged.is_empty else None
        except Exception:  # noqa: BLE001
            return None


class RegionResolver:
    """行政区解析器（懒加载 + 空闲释放）。"""

    def __init__(self, config_dir: str) -> None:
        self._config_dir = config_dir
        self._meta: list[dict] = []
        self._geoms = []
        self._by_id: dict[str, object] = {}
        self._tree = None
        self._last_used = 0.0
        self._stats: dict = {
            "loaded": False, "cost": 0.0, "regions": 0, "source": "", "cache": "",
        }

    # ------------------------------------------------------------------ #
    #  路径                                                               #
    # ------------------------------------------------------------------ #
    def source_path(self) -> str | None:
        # 集成根目录（features/footprint/footprint_regions.py → 上三级）
        pkg_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        here = os.path.dirname(os.path.abspath(__file__))
        candidates = [
            os.path.join(self._config_dir, *STORAGE_SUBDIR, REGIONS_FILENAME),
            os.path.join(self._config_dir, *DATA_SUBDIRS[0], REGIONS_FILENAME),
            os.path.join(pkg_root, *DATA_SUBDIRS[1], REGIONS_FILENAME),
            os.path.join(here, *DATA_SUBDIRS[1], REGIONS_FILENAME),
        ]
        for path in candidates:
            if os.path.isfile(path):
                return path
        return None

    def stats(self) -> dict:
        src = self.source_path()
        return {
            **self._stats,
            "source": src or "",
            "available": bool(src),
            "has_shapely": HAS_SHAPELY,
        }

    def touch(self) -> None:
        self._last_used = time.time()

    def should_release(self, idle_seconds: int = IDLE_SECONDS) -> bool:
        return self._tree is not None and (time.time() - self._last_used) > idle_seconds

    # ------------------------------------------------------------------ #
    #  加载 / 释放                                                        #
    # ------------------------------------------------------------------ #
    def ensure_loaded(self) -> bool:
        if not HAS_SHAPELY:
            return False
        if self._tree is not None:
            self.touch()
            return True
        src = self.source_path()
        if not src:
            return False
        started = time.time()
        cache = src + CACHE_SUFFIX
        legacy_cache = src + LEGACY_CACHE_SUFFIX
        try:
            loaded_from_cache = False
            if os.path.exists(cache) and os.path.getmtime(cache) >= os.path.getmtime(src):
                try:
                    self._load_cache(cache)
                    loaded_from_cache = True
                except Exception as exc:  # noqa: BLE001
                    _log("warning", "[footprint] 行政区缓存不可用（%s），重新解析", exc)
            if not loaded_from_cache:
                self._build_from_csv(src)
                self._save_cache(cache)
            # 旧版 pickle 缓存（.wkb）不再读取，存在即清理
            if os.path.exists(legacy_cache):
                try:
                    os.remove(legacy_cache)
                except OSError:
                    pass
            if not self._geoms:
                return False
            self._tree = STRtree(self._geoms)
        except Exception as exc:  # noqa: BLE001
            _log("error", "[footprint] 行政区数据加载失败 %s: %s", src, exc)
            self._meta, self._geoms, self._by_id, self._tree = [], [], {}, None
            return False
        cost = time.time() - started
        self._last_used = time.time()
        self._stats.update(
            loaded=True, cost=round(cost, 1), regions=len(self._geoms), cache=cache
        )
        _log(
            "info", "[footprint] 行政区数据已加载 regions=%d cost=%.1fs source=%s",
            len(self._geoms), cost, src,
        )
        return True

    def release(self) -> None:
        if self._tree is None:
            return
        self._meta, self._geoms, self._by_id, self._tree = [], [], {}, None
        self._stats["loaded"] = False
        _log("info", "[footprint] 行政区数据已释放（空闲超时）")

    # ------------------------------------------------------------------ #
    #  解析 / 缓存                                                        #
    # ------------------------------------------------------------------ #
    def _build_from_csv(self, path: str) -> None:
        csv.field_size_limit(10_000_000)
        metas: list[dict] = []
        geoms: list = []
        skipped = 0
        with open(path, encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            next(reader, None)
            for row in reader:
                if len(row) < 7 or str(row[2]).strip() != "2":
                    continue  # 只取区县
                meta = _parse_meta(row)
                if not meta:
                    skipped += 1
                    continue
                geom = _parse_polygon(row[6])
                if geom is None:
                    skipped += 1
                    continue
                if SIMPLIFY_TOLERANCE > 0:
                    geom = geom.simplify(SIMPLIFY_TOLERANCE, preserve_topology=True)
                if geom.is_empty:
                    skipped += 1
                    continue
                if not geom.is_valid:
                    geom = geom.buffer(0)
                    if geom.is_empty:
                        skipped += 1
                        continue
                metas.append(meta)
                geoms.append(geom)
        self._meta, self._geoms = metas, geoms
        self._by_id = {meta["id"]: geom for meta, geom in zip(metas, geoms)}
        if skipped:
            _log("warning", "[footprint] 行政区解析跳过 %d 条（几何无效）", skipped)

    def _save_cache(self, path: str) -> None:
        payload = {
            "format": CACHE_MAGIC,
            "version": CACHE_VERSION,
            "tolerance": SIMPLIFY_TOLERANCE,
            "meta": self._meta,
            "wkb": [
                base64.b64encode(to_wkb(geom)).decode("ascii")
                for geom in self._geoms
            ],
        }
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(tmp, path)

    def _load_cache(self, path: str) -> None:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict) or payload.get("format") != CACHE_MAGIC:
            raise ValueError("缓存格式不符，需重建")
        if payload.get("version") != CACHE_VERSION:
            raise ValueError("缓存版本不符，需重建")
        if payload.get("tolerance") != SIMPLIFY_TOLERANCE:
            raise ValueError("简化参数已变，需重建")
        meta = payload.get("meta")
        wkb_list = payload.get("wkb")
        if (not isinstance(meta, list) or not isinstance(wkb_list, list)
                or len(meta) != len(wkb_list)):
            raise ValueError("缓存内容损坏，需重建")
        self._meta = meta
        self._geoms = [from_wkb(base64.b64decode(raw)) for raw in wkb_list]
        self._by_id = {meta["id"]: geom for meta, geom in zip(self._meta, self._geoms)}

    # ------------------------------------------------------------------ #
    #  查询                                                               #
    # ------------------------------------------------------------------ #
    def lookup(self, lon: float, lat: float) -> dict | None:
        if self._tree is None and not self.ensure_loaded():
            return None
        self.touch()
        point = Point(lon, lat)
        try:
            indexes = self._tree.query(point)
        except Exception:  # noqa: BLE001
            return None
        # 简化后相邻区县可能小幅重叠（如江面），多个命中时取面积最小（更具体的区县）
        hits = [int(index) for index in indexes if self._geoms[int(index)].covers(point)]
        if not hits:
            return None
        if len(hits) == 1:
            return self._meta[hits[0]]
        best = min(hits, key=lambda idx: self._geoms[idx].area)
        return self._meta[best]

    def lookup_many(self, coords: list[tuple[float, float]]) -> list[dict | None] | None:
        """批量归属：同一天连续点先用上一个区县的 bbox 短路（通常只做 1~3 次精确查询）。

        返回值两种：
          · list —— 正常结果，元素为 None 表示该点确实没有归属（海上/国外）；
          · None —— 行政区数据不可用（regions.csv 缺失 / 加载失败），
            调用方**不要**把这些点标记为「已查」，等数据就绪后重算即可补上。
        """
        if not coords:
            return []
        if self._tree is None and not self.ensure_loaded():
            return None
        out: list[dict | None] = []
        last_meta: dict | None = None
        last_bounds = None
        for lon, lat in coords:
            if (last_bounds is not None
                    and last_bounds[0] <= lon <= last_bounds[2]
                    and last_bounds[1] <= lat <= last_bounds[3]):
                out.append(last_meta)
                continue
            meta = self.lookup(lon, lat)
            out.append(meta)
            if meta:
                last_meta = meta
                last_bounds = self._by_id[meta["id"]].bounds
            else:
                last_meta = None
                last_bounds = None
        return out


# =========================================================================== #
#  单例（按 config_dir 缓存；executor 多线程访问加锁）                           #
# =========================================================================== #
_RESOLVERS: dict[str, RegionResolver] = {}
_RESOLVER_LOCK = threading.Lock()


def get_resolver(config_dir: str) -> RegionResolver:
    with _RESOLVER_LOCK:
        resolver = _RESOLVERS.get(config_dir)
        if resolver is None:
            resolver = RegionResolver(config_dir)
            _RESOLVERS[config_dir] = resolver
        return resolver


def release_all(idle_seconds: int = IDLE_SECONDS) -> int:
    """释放空闲超过 idle_seconds 的解析器；返回释放数量。"""
    released = 0
    with _RESOLVER_LOCK:
        for resolver in _RESOLVERS.values():
            if resolver.should_release(idle_seconds):
                resolver.release()
                released += 1
    return released


def resolver_stats(config_dir: str) -> dict:
    return get_resolver(config_dir).stats()
