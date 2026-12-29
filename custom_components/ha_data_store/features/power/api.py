"""用电计量 HTTP 视图：功率→用电配置管理与用电量查询。"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

import logging
import sqlite3

from aiohttp import web
from homeassistant.core import HomeAssistant

from ...const import DOMAIN, TABLE_POWER_ENERGY_DAILY, TABLE_POWER_METER_CONFIGS
from ...core.api_base import _BaseDBView, _safe_error
from ...core.utils.logger import get_logger as _log_local

_LOGGER = logging.getLogger(__name__)


class PowerEnergyView(_BaseDBView):
    """功率→用电计量：登记配置管理 + 用电量查询。

    GET  /api/ha_data_store/power_energy
         ?type=configs                          → 已登记功率配置列表
         ?type=query&kind=daily&date=YYYY-MM-DD[&entity_id=][&room=]   → 某日各功率电量
         ?type=query&kind=monthly&month=YYYY-MM[&entity_id=][&room=]   → 某月各日汇总
         ?type=query&kind=yearly&year=YYYY[&entity_id=][&room=]        → 某年各月汇总
         ?type=query&kind=range&start=YYYY-MM-DD&end=YYYY-MM-DD[&entity_id=][&room=] → 区间逐日
         ?type=query&kind=latest[&entity_id=][&room=]                  → 最新一条日记录
    POST body:
         { action: "create", entity_id, device_name, room, id_slug, unit }   → 新增/重新登记
         { action: "delete", entity_id }                                     → 取消登记（软删除 → 回收站）
         { action: "restore", entity_id }                                    → 从回收站恢复登记
         { action: "restore_all" }                                           → 一键还原回收站全部登记
         { action: "purge", entity_id }                                      → 彻底删除登记（配置行）
         { action: "purge_all" }                                             → 清空回收站
         { action: "backfill_deid" }                                         → 按 id_slug 派生并纠正 daily_entity_id

    说明：取消登记为**软删除归档**（enabled=0），配置行保留；重新登记同一
    entity_id 时自动沿用原 id_slug/设备名/房间并接续日表历史。
    power_energy_daily 在任何情况下都不会被删除。

    daily_entity_id（日用电量实体）是**登记产物**，由 id_slug 派生为
    sensor.ha_data_store_{id_slug}_daily_ele，不接受前端传入。
    """

    url = "/api/ha_data_store/power_energy"

    perm_group = "db_viewer"
    name = "api:ha_data_store:power_energy"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check
        db_path = self._db_path
        q = request.query
        qtype = (q.get("type") or "configs").strip()

        try:
            if qtype in ("configs", "archived"):
                from .power_energy import PowerEnergyManager
                mgr = PowerEnergyManager(hass, hass.data.get(DOMAIN, {}).get("entry_id", ""))
                if qtype == "archived":
                    # 用 load_archived_configs（宽容判定 enabled），兼容历史脏值
                    archived = await self._exec_in_executor(hass, mgr.load_archived_configs)
                    # 附诊断：便于排查"回收站为空"（能看出库里 enabled 的实际值与类型）
                    diag = await self._exec_in_executor(hass, self._power_archive_diag)
                    archives = await self._exec_in_executor(hass, mgr.list_orphan_meters)
                    diag["orphan_count"] = len(archives)
                    return self.json({"success": True, "data": archived, "_diag": diag})
                configs = await self._exec_in_executor(hass, mgr.load_configs)
                return self.json({"success": True, "data": configs})

            if qtype == "orphans":
                # 日表有数据但配置表无登记的实体（旧版本 delete 物理删配置所致）
                from .power_energy import PowerEnergyManager
                mgr = PowerEnergyManager(hass, hass.data.get(DOMAIN, {}).get("entry_id", ""))
                rows = await self._exec_in_executor(hass, mgr.list_orphan_meters)
                return self.json({"success": True, "data": rows})

            if qtype == "lookup":
                # 查单个登记（含已归档）→ 供前端"重新登记自动带出原配置"
                entity_id = (q.get("entity_id") or "").strip()
                if not entity_id:
                    return self.json({"success": False, "error": "缺少 entity_id"}, status_code=400)
                from .power_energy import PowerEnergyManager
                mgr = PowerEnergyManager(hass, hass.data.get(DOMAIN, {}).get("entry_id", ""))
                row = await self._exec_in_executor(hass, mgr.find_config, entity_id)
                return self.json({"success": True, "data": row})

            if qtype == "query":
                # 兜底建表（防止数据库尚未初始化时查询报 no such table）
                from .power_energy import ensure_tables
                await self._exec_in_executor(hass, ensure_tables, db_path)

                kind = (q.get("kind") or "daily").strip()
                entity_id = (q.get("entity_id") or "").strip()
                room = (q.get("room") or "").strip()
                filters = "1=1"
                args = []
                if entity_id:
                    filters += " AND entity_id = ?"
                    args.append(entity_id)
                if room:
                    filters += " AND room = ?"
                    args.append(room)

                from .power_energy import PowerEnergyManager
                mgr = PowerEnergyManager(hass, hass.data.get(DOMAIN, {}).get("entry_id", ""))

                if kind == "daily":
                    date = (q.get("date") or "").strip()
                    if not date:
                        return self.json({"success": False, "error": "缺少 date (YYYY-MM-DD)"}, status_code=400)
                    data = await self._exec_in_executor(
                        hass, self._query_rows, db_path, date, filters, args)
                    return self.json({"success": True, "kind": "daily", "data": data})

                if kind == "monthly":
                    month = (q.get("month") or "").strip()
                    if not month:
                        return self.json({"success": False, "error": "缺少 month (YYYY-MM)"}, status_code=400)
                    prefix = month + "-"
                    data = await self._exec_in_executor(
                        hass, self._query_rows_like, db_path, prefix, filters, args)
                    return self.json({"success": True, "kind": "monthly", "month": month, "data": data})

                if kind == "yearly":
                    year = (q.get("year") or "").strip()
                    if not year:
                        return self.json({"success": False, "error": "缺少 year (YYYY)"}, status_code=400)
                    prefix = year + "-"
                    data = await self._exec_in_executor(
                        hass, self._query_rows_like, db_path, prefix, filters, args)
                    return self.json({"success": True, "kind": "yearly", "year": year, "data": data})

                if kind == "range":
                    start = (q.get("start") or "").strip()
                    end = (q.get("end") or "").strip()
                    if not start or not end:
                        return self.json({"success": False, "error": "缺少 start/end (YYYY-MM-DD)"}, status_code=400)
                    data = await self._exec_in_executor(
                        hass, self._query_rows_range, db_path, start, end, filters, args)
                    return self.json({"success": True, "kind": "range", "data": data})

                if kind == "all":
                    # 全部日记录（可选实体/房间筛选），按日期升序
                    data = await self._exec_in_executor(
                        hass, self._query_rows_range, db_path,
                        "0001-01-01", "9999-12-31", filters, args)
                    return self.json({"success": True, "kind": "all", "data": data})

                if kind == "latest":
                    data = await self._exec_in_executor(
                        hass, self._query_latest, db_path, filters, args)
                    return self.json({"success": True, "kind": "latest", "data": data})

                return self.json({"success": False, "error": f"未知 kind: {kind}"}, status_code=400)

            return self.json({"success": False, "error": f"未知 type: {qtype}"}, status_code=400)
        except Exception as exc:
            _LOGGER.exception("[power] 查询用电量失败")
            return self.json({"success": False, "error": _safe_error(exc)}, status_code=500)

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        check = self._check_api_enabled(request)
        if check is not None:
            return check
        if (resp := self._check_db_edit_enabled(hass)):
            return resp
        try:
            body = await request.json()
        except Exception:
            return self.json({"success": False, "error": "请求体需为 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return self.json({"success": False, "error": "body 必须为 JSON 对象"}, status_code=400)

        action = (body.get("action") or "").strip()
        from .power_energy import PowerEnergyManager
        # 必须使用全局 manager 实例：登记后需同步进全局 _meters，
        # 否则 tick 采样与 all_power 统计看不到新登记
        mgr = hass.data.get(DOMAIN, {}).get("power_energy_manager")
        if mgr is None:
            mgr = PowerEnergyManager(hass, hass.data.get(DOMAIN, {}).get("entry_id", ""))
            hass.data.setdefault(DOMAIN, {})["power_energy_manager"] = mgr

        if action == "create":
            entity_id = (body.get("entity_id") or "").strip()
            if not entity_id:
                return self.json({"success": False, "error": "缺少 entity_id（功率实体）"}, status_code=400)
            # 沿用历史配置：已归档（取消登记）的同一 entity_id 自动带出原
            # id_slug/设备名/房间/日用电量实体，保证实体 ID 与日表数据不分叉
            old = await self._exec_in_executor(hass, mgr.find_config, entity_id) or {}
            id_slug = (body.get("id_slug") or "").strip() or (old.get("id_slug") or "")
            if not id_slug:
                return self.json({"success": False, "error": "缺少 id_slug（英文 ID 段）"}, status_code=400)
            # 注意：不接收 daily_entity_id —— 它由 id_slug 派生
            # （sensor.ha_data_store_{id_slug}_daily_ele），即登记后自动生成的
            # 那个日用电实体，由 manager 内部写入，避免与前端输入不一致。
            cfg = {
                "entity_id": entity_id,
                "device_name": (body.get("device_name") or "").strip() or (old.get("device_name") or ""),
                "room": (body.get("room") or "").strip() or (old.get("room") or ""),
                "id_slug": id_slug,
                "unit": (body.get("unit") or "").strip() or (old.get("unit") or "W"),
                "enabled": True,
            }
            # 若功率实体当前仍在生效，先注销旧实体（保留配置行，不删日表）
            if old.get("enabled"):
                mgr.unregister_entities({"entity_id": entity_id})

            await self._exec_in_executor(hass, mgr.save_config, cfg)
            # 注意 register_entities 涉及平台 add_cb，必须在事件循环中调用
            mgr.register_entities(cfg)
            mgr.ensure_timer()  # 首次登记时启动 30s 采样（未配置时是停着的）
            _lg = _log_local()
            if _lg:
                _lg.info("[power] 登记功率计量 entity_id=%s slug=%s", entity_id, id_slug)
            msg = f"已登记功率计量 {entity_id}"
            if old and not old.get("enabled"):
                msg += "（沿用原有配置与历史用电数据）"
            return self.json({"success": True, "message": msg,
                              "data": {"entity_id": entity_id, "id_slug": id_slug}})

        if action == "delete":
            entity_id = (body.get("entity_id") or "").strip()
            if not entity_id:
                return self.json({"success": False, "error": "缺少 entity_id"}, status_code=400)
            mgr.unregister_entities({"entity_id": entity_id})
            await self._exec_in_executor(hass, mgr.archive_config, entity_id)
            _lg = _log_local()
            if _lg:
                _lg.info("[power] 取消登记（归档）entity_id=%s", entity_id)
            return self.json({
                "success": True,
                "message": f"已取消登记 {entity_id}（配置已归档，可在回收站恢复；历史用电数据已保留）",
            })

        if action == "restore":
            entity_id = (body.get("entity_id") or "").strip()
            if not entity_id:
                return self.json({"success": False, "error": "缺少 entity_id"}, status_code=400)
            ok = await self._exec_in_executor(hass, mgr.restore_config, entity_id)
            if not ok:
                return self.json({"success": False, "error": "未找到已归档的登记"}, status_code=404)
            cfg = await self._exec_in_executor(hass, mgr.find_config, entity_id)
            if cfg:
                try:
                    mgr.register_entities(cfg)
                    mgr.ensure_timer()  # 从回收站恢复后重新开始采样
                except Exception:
                    _LOGGER.exception("[power] 恢复登记时注册实体失败 %s", entity_id)
            _lg = _log_local()
            if _lg:
                _lg.info("[power] 恢复登记 entity_id=%s", entity_id)
            return self.json({"success": True, "message": f"已恢复登记 {entity_id}，历史用电数据已接续"})

        if action == "purge":
            entity_id = (body.get("entity_id") or "").strip()
            if not entity_id:
                return self.json({"success": False, "error": "缺少 entity_id"}, status_code=400)
            mgr.unregister_entities({"entity_id": entity_id})
            ok = await self._exec_in_executor(hass, mgr.purge_config, entity_id)
            _lg = _log_local()
            if _lg:
                _lg.info("[power] 彻底删除登记 entity_id=%s ok=%s", entity_id, ok)
            if not ok:
                return self.json({"success": False, "error": "未找到该登记"}, status_code=404)
            return self.json({
                "success": True,
                "message": f"已彻底删除登记 {entity_id}（历史用电数据仍保留在日表中）",
            })

        if action == "purge_all":
            n = await self._exec_in_executor(hass, mgr.purge_all_archived)
            _lg = _log_local()
            if _lg:
                _lg.info("[power] 清空回收站，删除 %s 条归档登记", n)
            return self.json({"success": True, "message": f"已清空回收站（{n} 条登记）"})

        if action == "backfill_deid":
            # 按 id_slug 派生值统一纠正配置表与日表的 daily_entity_id
            n = await self._exec_in_executor(hass, mgr.repair_daily_entity_ids)
            _lg = _log_local()
            if _lg:
                _lg.info("[power] 纠正 daily_entity_id 完成 rows=%s", n)
            return self.json({
                "success": True,
                "message": f"已按 ID 段重新生成日用电实体并纠正 {n} 处记录",
                "data": {"rows": n},
            })

        if action == "restore_all":
            # 一键还原回收站全部登记：DB 翻转在 executor，实体注册回事件循环
            restored = await self._exec_in_executor(hass, mgr.restore_all_archived)
            ok = 0
            for cfg in restored:
                try:
                    mgr.register_entities(cfg)
                    ok += 1
                except Exception:
                    _LOGGER.exception("[power] 批量恢复时注册实体失败 %s", cfg.get("entity_id"))
            if ok:
                mgr.ensure_timer()
            _lg = _log_local()
            if _lg:
                _lg.info("[power] 一键还原回收站：恢复 %s/%s 条", ok, len(restored))
            return self.json({
                "success": True,
                "message": f"已还原 {ok} 条登记"
                           + (f"（{len(restored) - ok} 条注册失败，请查看日志）" if len(restored) != ok else ""),
                "data": {"restored": ok, "total": len(restored)},
            })

        return self.json({"success": False, "error": f"未知 action: {action}"}, status_code=400)

    # ---------- 查询辅助（executor 内执行） ---------- #
    def _power_archive_diag(self) -> dict:
        """回收站诊断：返回配置表 enabled 的实际值与存储类型。

        用于排查"取消登记后回收站仍为空"——可直观看出：
          · 是否有 enabled=0 的行（archive 是否真的写进去了）
          · enabled 列的类型（TEXT 类型会导致历史 Python 真值判定失效）
        """
        import sqlite3
        out: dict = {"db_path": self._db_path, "rows": []}
        if not self._db_path:
            return out
        try:
            conn = _connect_ro(self._db_path)
            try:
                cur = conn.execute(f"PRAGMA table_info({TABLE_POWER_METER_CONFIGS})")
                out["columns"] = {r[1]: (r[2] or "") for r in cur.fetchall()}
                cur = conn.execute(
                    f"SELECT entity_id, enabled, typeof(enabled), id_slug, daily_entity_id "
                    f"FROM {TABLE_POWER_METER_CONFIGS} ORDER BY id"
                )
                for eid, en, tp, slug, deid in cur.fetchall():
                    out["rows"].append({
                        "entity_id": eid, "enabled": en, "enabled_type": tp,
                        "id_slug": slug, "daily_entity_id": deid,
                    })
                out["total"] = len(out["rows"])
                out["archived_count"] = sum(
                    1 for r in out["rows"]
                    if str(r["enabled"]).strip().lower() in ("0", "false", "no", ""))
            finally:
                conn.close()
        except Exception as exc:
            out["error"] = _safe_error(exc)
        return out

    @staticmethod
    def _query_rows(db_path: str, date: str, filters: str, args: list) -> list:
        import sqlite3
        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                f"SELECT entity_id, device_name, room, date, kwh, updated_at "
                f"FROM {TABLE_POWER_ENERGY_DAILY} WHERE {filters} AND date = ? ORDER BY kwh DESC",
                (*args, date),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @staticmethod
    def _query_rows_like(db_path: str, prefix: str, filters: str, args: list) -> list:
        import sqlite3
        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                f"SELECT entity_id, device_name, room, date, kwh, updated_at "
                f"FROM {TABLE_POWER_ENERGY_DAILY} WHERE {filters} AND date LIKE ? ORDER BY date",
                (*args, prefix + "%"),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @staticmethod
    def _query_rows_range(db_path: str, start: str, end: str, filters: str, args: list) -> list:
        import sqlite3
        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                f"SELECT entity_id, device_name, room, date, kwh, updated_at "
                f"FROM {TABLE_POWER_ENERGY_DAILY} WHERE {filters} AND date >= ? AND date <= ? ORDER BY date",
                (*args, start, end),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @staticmethod
    def _query_latest(db_path: str, filters: str, args: list) -> dict | None:
        import sqlite3
        conn = _connect_ro(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                f"SELECT entity_id, device_name, room, date, kwh, updated_at "
                f"FROM {TABLE_POWER_ENERGY_DAILY} WHERE {filters} "
                f"ORDER BY date DESC, id DESC LIMIT 1",
                args,
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()
