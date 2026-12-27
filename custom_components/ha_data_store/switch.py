"""ha_data_store 开关实体平台。"""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import (
    DOMAIN,
    FILE_UPLOAD_SWITCH_KEY,
    FOOTPRINT_AUTO_SCAN_SWITCH_KEY,
    PUSH_CONTROL_SWITCH_KEY,
    TABLE_API_SETTINGS,
)
from .core.security import settings_cache as _settings_cache
from .features.bridge.bridge_entities import get_bridge_entities_for_platform, get_bridge_device_info

_LOGGER = logging.getLogger(__name__)


class HaDataStoreMasterSwitch(SwitchEntity, RestoreEntity):
    _attr_has_entity_name = True
    _INSTANCES: set = set()  # 供登录熔断运行时统一关闭对应实体
    def __init__(self, hass, device_info, key=None, translation_key=None):
        self._hass = hass
        self._key = key or getattr(self, '_key', 'unknown')
        self._attr_unique_id = f"{DOMAIN}_{self._key}"
        self._attr_device_info = device_info
        if translation_key:
            self._attr_translation_key = translation_key
        self._attr_is_on = True
    async def async_turn_on(self, **kwargs): self._attr_is_on = True; self._hass.data.setdefault(DOMAIN, {})[self._key] = True; self.async_write_ha_state()
    async def async_turn_off(self, **kwargs): self._attr_is_on = False; self._hass.data.setdefault(DOMAIN, {})[self._key] = False; self.async_write_ha_state()
    async def async_added_to_hass(self):
        HaDataStoreMasterSwitch._INSTANCES.add(self)
        await super().async_added_to_hass(); last = await self.async_get_last_state()
        if last is not None: self._attr_is_on = last.state == "on"
        # 登录熔断跨重启持久化：熔断期间强制关闭 3 个高危开关，不被 RestoreEntity 恢复
        from .core.security.auth_code import get_lockdown, LOCKDOWN_SWITCHES
        if self._key in LOCKDOWN_SWITCHES:
            db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
            if db_path and get_lockdown(db_path).get("active"):
                self._attr_is_on = False
        self._hass.data.setdefault(DOMAIN, {})[self._key] = self._attr_is_on

    async def async_will_remove_from_hass(self):
        HaDataStoreMasterSwitch._INSTANCES.discard(self)
        await super().async_will_remove_from_hass()

def _lockdown_inst(key: str):
    for i in HaDataStoreMasterSwitch._INSTANCES:
        if getattr(i, "_key", "") == key:
            return i
    return None


async def async_enter_lockdown(hass, db_path: str, *, ip: str = "-",
                               fails: int = 0, reason: str = "manual") -> dict:
    """统一进入熔断：快照 3 个高危开关状态 → 关闭 → 撤销短期凭证 → 持久化 → 通知。"""
    from .core.security.auth_code import (LOCKDOWN_SWITCHES, set_lockdown, get_lockdown,
                            async_send_security_notification,
                            clear_sec_unlocks, clear_code)
    from .const import TABLE_API_KEYS
    import sqlite3
    # 已处于熔断时不重复进入：避免以「3 开关全 OFF」覆盖原始快照或清掉在途解锁验证码
    if get_lockdown(db_path).get("active"):
        return get_lockdown(db_path)
    # 熔断后不得凭旧解锁令牌/验证码/页面会话 Key 继续操作；
    # 保留已登录的 hds_auth 会话，以便管理员仍能进入管理页完成强认证解锁。
    clear_sec_unlocks()
    clear_code(db_path)

    def _drop_page_keys() -> None:
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            conn.execute(f"DELETE FROM {TABLE_API_KEYS} WHERE name = '__db_viewer__'")
            conn.commit()
        finally:
            conn.close()
            _settings_cache.invalidate(db_path)

    try:
        await hass.async_add_executor_job(_drop_page_keys)
    except Exception:  # noqa: BLE001
        pass
    prev = {}
    for k in LOCKDOWN_SWITCHES:
        inst = _lockdown_inst(k)
        prev[k] = bool(inst._attr_is_on) if inst else bool(hass.data.get(DOMAIN, {}).get(k, False))
    st = set_lockdown(db_path, ip, fails, prev_states=prev, reason=reason)
    for k in LOCKDOWN_SWITCHES:
        inst = _lockdown_inst(k)
        if inst is not None:
            try:
                await inst.async_turn_off()
            except Exception:  # noqa: BLE001
                pass
    ent = _lockdown_inst("security_lockdown_switch")
    if ent is not None:
        ent._attr_is_on = True
        hass.data.setdefault(DOMAIN, {})["security_lockdown_switch"] = True
        ent.async_write_ha_state()
    who = "手动触发" if reason == "manual" else f"来源 {ip} 连续登录失败"
    ok, err = await async_send_security_notification(
        hass,
        "⚠️ 登录失败触发安全熔断" if reason != "manual" else "⚠️ 已手动触发安全熔断",
        f"{who}，已关闭前端执行SQL、数据库修改、实体网络控制",
        detail=(f"熔断状态已持久化，重启不会自动解除；原开关状态已保存，解除时会自动恢复。"
                f"恢复方式：在 HA「设备与服务」关闭「登录安全熔断」开关，"
                f"或在管理页「🛡️ 安全设置」点解除。时间：{st['time']}"),
        notify_type="security_lockdown", dedup_key="login_lockdown",
    )
    if not ok:
        _LOGGER.warning("[auth] 熔断通知未发出: %s", err)
    return st


async def async_exit_lockdown(hass, db_path: str) -> None:
    """统一解除熔断：清标记 + 按快照恢复开关 + 清登录失败计数。"""
    from .core.security.auth_code import (LOCKDOWN_SWITCHES, get_lockdown, clear_lockdown,
                            reset_login_fails)
    st = get_lockdown(db_path)
    prev = st.get("prev_states") or {}
    clear_lockdown(db_path)
    reset_login_fails()
    for k in LOCKDOWN_SWITCHES:
        inst = _lockdown_inst(k)
        if inst is None:
            continue
        # db_sql_enabled 设计为每次启动强制关闭，解除熔断不按快照重新打开；
        # 其余开关按快照恢复，无快照时保守保持关闭。
        want = False if k == "db_sql_enabled" else bool(prev.get(k, False))
        try:
            if want:
                await inst.async_turn_on()
            else:
                await inst.async_turn_off()
        except Exception:  # noqa: BLE001
            pass
    ent = _lockdown_inst("security_lockdown_switch")
    if ent is not None:
        ent._attr_is_on = False
        hass.data.setdefault(DOMAIN, {})["security_lockdown_switch"] = False
        ent.async_write_ha_state()


class HaDataStoreSecurityLockdownSwitch(HaDataStoreMasterSwitch):
    """登录安全熔断实体开关：ON = 熔断中，OFF = 正常。

    手动打开 = 一键熔断（快照并关闭 3 个高危开关）；
    手动关闭 = 解除熔断并按快照恢复原开关状态。
    本地 HA 实体不经过 HTTP 鉴权，是熔断后的万能恢复入口。
    """

    _key = "security_lockdown_switch"
    _attr_name = "登录安全熔断"
    _attr_suggested_object_id = "hds_security_lockdown"
    _forced_entity_id = "switch.hds_security_lockdown"
    _attr_icon = "mdi:lock-alert"

    def __init__(self, hass, device_info, key=None, translation_key=None):
        super().__init__(hass, device_info, key, translation_key)
        self._attr_is_on = False

    async def async_added_to_hass(self):
        await HaDataStoreMasterSwitch.async_added_to_hass(self)
        # 把已注册的拼音长名实体迁移到固定 ID（目标被占用时保留原样并告警）
        from .features.footprint.footprint_entities import _force_entity_id
        _force_entity_id(
            self._hass, "switch", self.unique_id, self._forced_entity_id
        )
        from .core.security.auth_code import get_lockdown
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        if db_path and get_lockdown(db_path).get("active"):
            self._attr_is_on = True
            self._hass.data.setdefault(DOMAIN, {})[self._key] = True
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs):
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        if db_path:
            await async_enter_lockdown(self._hass, db_path, reason="manual")

    async def async_turn_off(self, **kwargs):
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        if db_path:
            await async_exit_lockdown(self._hass, db_path)


class HaDataStoreApiSwitch(HaDataStoreMasterSwitch):
    _key = "api_enabled"; _attr_translation_key = "api_access"
class HaDataStoreDbViewerSwitch(HaDataStoreMasterSwitch):
    _key = "db_viewer_enabled"; _attr_translation_key = "db_viewer_access"
class HaDataStoreDbEditSwitch(HaDataStoreMasterSwitch):
    _key = "db_edit_enabled"; _attr_translation_key = "db_edit_access"
class HaDataStoreRemoteAccessSwitch(HaDataStoreMasterSwitch):
    _key = "allow_remote_access"; _attr_translation_key = "remote_access"
    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        # 每次启动/重启都强制关闭，不同步历史状态
        self._attr_is_on = False
        self._hass.data.setdefault(DOMAIN, {})[self._key] = False
        self.async_write_ha_state()

class HaDataStoreFootprintAutoScanSwitch(HaDataStoreMasterSwitch):
    """一生足迹自动扫描开关。

    开启时每 10 秒检测一次监控目录，发现新文件 / 文件变化立即导入；
    关闭后只剩 60 秒的兜底扫描（不会即时响应）。
    默认开启，状态跨重启保留（RestoreEntity）。

    注意：设备归属是「一生足迹」而不是主设备；实体 id 强制为
    `switch.has_footprint_auto_scan`（已有拼音长名会迁移）。
    """

    _key = FOOTPRINT_AUTO_SCAN_SWITCH_KEY
    _attr_name = "自动扫描"          # 设备已是「一生足迹」，实体名不用重复
    _attr_suggested_object_id = "has_footprint_auto_scan"
    _forced_entity_id = "switch.has_footprint_auto_scan"
    _attr_icon = "mdi:folder-eye"

    def __init__(self, hass, device_info, key=None, translation_key=None):
        super().__init__(hass, device_info, key, translation_key)
        # 覆盖主设备 device_info → 挂到「一生足迹」设备下
        from .features.footprint.footprint_entities import footprint_device_info
        self._attr_device_info = footprint_device_info(hass)
        self._attr_is_on = True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        from .features.footprint.footprint_entities import _force_entity_id
        _force_entity_id(
            self._hass, "switch", self._attr_unique_id, self._forced_entity_id
        )


class HaDataStorePushControlSwitch(HaDataStoreMasterSwitch):
    """实体→网络 控制总开关。

    首次安装默认关闭（无历史状态时生效），开启后状态跨重启保留。
    关闭时 /api/ha_data_store/push_control/* 一律 403，是控制能力的总闸。
    """
    _key = PUSH_CONTROL_SWITCH_KEY; _attr_name = "实体网络控制"
    def __init__(self, hass, device_info, key=None, translation_key=None):
        super().__init__(hass, device_info, key, translation_key)
        self._attr_is_on = False  # 默认关闭；有历史状态时 async_added_to_hass 会恢复


class HaDataStoreFileUploadSwitch(HaDataStoreMasterSwitch):
    """文件接收接口总开关（POST /api/ha_data_store/file/*）。

    首次安装默认关闭；用户操作后**双层持久化**，重启 HA 不会回退：
      ① HA RestoreEntity（正常重启/升级 100% 恢复，机制与其它总开关一致）
      ② api_settings 表兜底（restore_state 未落盘时——断电/崩溃/文件被删——仍能读回）
    关闭时所有文件接口一律 403。
    """

    _key = FILE_UPLOAD_SWITCH_KEY; _attr_name = "文件上传接口"
    # 强制实体 id（否则 HA 按中文名生成 switch.hashu_ju_tong_yi_cun_chu_xi_tong_wen_jian_shang_chuan_jie_kou）
    _attr_suggested_object_id = "has_file_in_box"
    _forced_entity_id = "switch.has_file_in_box"

    def __init__(self, hass, device_info, key=None, translation_key=None):
        super().__init__(hass, device_info, key, translation_key)
        self._attr_is_on = False  # 默认关闭；有历史状态/库记录时在 async_added_to_hass 覆盖

    def _async_force_entity_id(self) -> None:
        """把已注册实体 id 修正为 switch.has_file_in_box（老用户从拼音长名迁移过来）。

        `_attr_suggested_object_id` 只对“首次注册”生效；已经有注册记录的实体必须显式改名。
        目标 id 被别的实体占用时保留原样并告警，不做抢占。
        """
        try:
            registry = er.async_get(self._hass)
            current = registry.async_get_entity_id("switch", DOMAIN, self.unique_id)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[file_inbox] 读取实体注册表失败: %s", exc)
            return
        if not current or current == self._forced_entity_id:
            return
        if registry.async_get(self._forced_entity_id):
            _LOGGER.warning(
                "[file_inbox] 目标实体 id %s 已被占用，保留当前 id %s",
                self._forced_entity_id, current,
            )
            return
        try:
            registry.async_update_entity(current, new_entity_id=self._forced_entity_id)
            _LOGGER.info(
                "[file_inbox] 开关实体 id 已修正：%s → %s", current, self._forced_entity_id
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[file_inbox] 修正实体 id 失败（当前 %s）: %s", current, exc)

    # ------------------------------------------------------------------ #
    #  持久化（同步函数，统一由 executor 调用，避免阻塞事件循环）              #
    # ------------------------------------------------------------------ #
    def _db(self):
        db_path = self._hass.data.get(DOMAIN, {}).get("db_path")
        if not db_path:
            return None
        import sqlite3
        return sqlite3.connect(db_path, timeout=30)

    def _persist(self, value: bool) -> None:
        """把开关状态写入 api_settings（键与 hass.data 相同）。失败只告警，不影响开关本身。"""
        try:
            conn = self._db()
            if conn is None:
                return
            try:
                conn.execute(
                    f"CREATE TABLE IF NOT EXISTS {TABLE_API_SETTINGS} "
                    "(skey TEXT PRIMARY KEY, svalue TEXT NOT NULL DEFAULT '')"
                )
                conn.execute(
                    f"INSERT OR REPLACE INTO {TABLE_API_SETTINGS} (skey, svalue) VALUES (?, ?)",
                    (self._key, "1" if value else "0"),
                )
                conn.commit()
            finally:
                conn.close()
            _settings_cache.invalidate(self._hass.data.get(DOMAIN, {}).get("db_path", ""))
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("[file_inbox] 开关状态落库失败（不影响本次操作）: %s", exc)

    def _read_persisted(self) -> bool | None:
        """读 api_settings 里的记录；没有记录返回 None（= 走默认关）。"""
        try:
            conn = self._db()
            if conn is None:
                return None
            try:
                row = conn.execute(
                    f"SELECT svalue FROM {TABLE_API_SETTINGS} WHERE skey = ?", (self._key,)
                ).fetchone()
            finally:
                conn.close()
        except Exception:  # noqa: BLE001
            return None
        if row is None:
            return None
        return str(row[0]).strip().lower() in ("1", "true", "on", "yes")

    async def async_turn_on(self, **kwargs):
        await super().async_turn_on(**kwargs)
        await self._hass.async_add_executor_job(self._persist, True)

    async def async_turn_off(self, **kwargs):
        await super().async_turn_off(**kwargs)
        await self._hass.async_add_executor_job(self._persist, False)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._async_force_entity_id()
        last = await self.async_get_last_state()
        if last is None:
            # restore_state 里没有（首次安装 / 被清空 / 断电未落盘）→ 读库兜底
            stored = await self._hass.async_add_executor_job(self._read_persisted)
            if stored is not None:
                self._attr_is_on = stored
                self._hass.data.setdefault(DOMAIN, {})[self._key] = stored
                self.async_write_ha_state()
        else:
            # 以 restore_state 为准，顺手回写一次库（修正断电窗口内的偏差）
            await self._hass.async_add_executor_job(self._persist, self._attr_is_on)


class HaDataStoreDbSQLSwitch(HaDataStoreMasterSwitch):
    _key = "db_sql_enabled"; _attr_name = "前端执行SQL语句"
    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        # 每次启动/重启都强制关闭，不同步历史状态
        self._attr_is_on = False
        self._hass.data.setdefault(DOMAIN, {})[self._key] = False
        self.async_write_ha_state()


async def async_setup_entry(hass, entry, async_add_entities):
    # 存储回调，供虚拟设备动态创建
    hass.data.setdefault(DOMAIN, {})["async_add_switch"] = async_add_entities

    device_info = DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name="HA数据统一存储系统", manufacturer="HA数据统一存储系统",
    )

    # 实体编组：类型为 socket / mixed（混编）/ device 的编组投影成聚合 switch
    # （switch.hds_eg_<group_id 后缀>），实体统一挂在独立设备「编组设备」下。
    try:
        from .features.entity_group.entity_group_entities import async_setup_entity_group_switches
        await async_setup_entity_group_switches(hass, async_add_entities)
    except Exception as e:  # noqa: BLE001
        _LOGGER.exception("[entity_group] 编组 switch 初始化失败: %s", e)

    entities = [
        HaDataStoreApiSwitch(hass, device_info),
        HaDataStoreDbViewerSwitch(hass, device_info),
        HaDataStoreDbEditSwitch(hass, device_info),
        HaDataStoreRemoteAccessSwitch(hass, device_info),
        HaDataStoreDbSQLSwitch(hass, device_info),
        HaDataStoreSecurityLockdownSwitch(hass, device_info),
        HaDataStorePushControlSwitch(hass, device_info),
        HaDataStoreFileUploadSwitch(hass, device_info),
        HaDataStoreFootprintAutoScanSwitch(hass, device_info),
    ]

    # 桥接开关
    bdi = get_bridge_device_info(entry.entry_id)
    try:
        bridge_entities = get_bridge_entities_for_platform(hass, "switch", bdi)
    except Exception as e:
        bridge_entities = []
        _LOGGER.error("[bridge] switch 失败: %s", e)
    if bridge_entities:
        entities.extend(ent for _, ent in bridge_entities)
        reg_er = er.async_get(hass)
        for eid, ent in bridge_entities:
            reg_er.async_get_or_create(domain="switch", platform=DOMAIN, unique_id=ent.unique_id, suggested_object_id=eid.split(".", 1)[1])
        reg = hass.data.setdefault(DOMAIN, {}).setdefault("bridge_entity_instances", {})
        for eid, ent in bridge_entities: reg[eid] = ent
        _LOGGER.info("[bridge] switch 创建 %d 个实体", len(bridge_entities))

    async_add_entities(entities)
