"""ha_data_store HTTP 视图聚合与兼容入口。

各业务域的 HTTP 视图、查询与路由实现已拆分到 `features/<域>/`：
  - 数据库浏览   features/db_viewer/api.py
  - API 和权限   features/api_access/api.py
  - 账户安全     features/account_security/api.py
  - 日志查看     features/log_viewer/api.py
  - 系统监控     features/system_monitor/api.py
  - 其余业务域（设备/传感器/属性/指标/实体编组/近期使用设备/信息中心/事件存储/
    导出/文件源/API源/推送/扫地机/桥接/虚拟设备/辅助元素/用电计量/设备清理/
    媒体/打印机/定时精灵/自动化/通知中心/通讯数据/个人健康/个人账单/日积月累/
    历史今日/小爱对话/一生足迹）见对应 features/<域>/api.py 与 queries.py。

本文件只保留 re-export，保证既有的 `from .http_api import XxxView` 导入路径继续可用。
新增接口请直接放到对应 `features/<域>/api.py`，不要再往本文件添加实现。
"""
from __future__ import annotations

from .features.db_viewer.api import (
    ClearTableView, CreateTableView, DBViewerBatchUpdateView, DBViewerCalcBackupView,
    DBViewerCalcLogSqlView, DBViewerDataView, DBViewerSQLView, DBViewerUpdateView,
    DBViewerView, DbAlterTableView, DbMaintainView, TableColumnsView,
)

from .features.api_access.api import (
    AdminPermissionsView, ApiCatalogView, ApiKeyView, ApiSettingsView, CustomRoutesListView,
    CustomRoutesView, DynamicRouterView, ExtApiDeleteView, ExtApiManageView, ExtApiTestView,
    ExtApiView, QueryCatalogView, RoutesTestView,
)

from .features.account_security.api import (
    AdminForcePasswordView, AdminLogoutView, AdminNotifyTargetView, AdminResetCodeView,
    AdminResetPasswordView, AdminSecurityView, AdminVerify2FALoginView, AdminVerifyView,
    DBViewerLoginView,
)

from .features.entity_config.api import (
    BatchEntityStateView, EntityConfigListView, EntityConfigView, EntityMonitorView,
    EntityStateView,
)

from .features.device_clean.api import DeviceCleanView

from .features.device.device_types_api import (
    DeviceTypesBackfillView, DeviceTypesView,
)

from .features.attribute.api import (
    AttrConfigView, AttrEntityMappingView, AttrManualTriggerView, AttrSwitchView, AttrTypesView,
)

from .features.metrics.api import (
    MetricsListView, MetricsSchemaView, MetricsSyncView, MetricsTestView,
)

from .features.onthisday.api import (
    OnThisDayEntitiesView, OnThisDayExcludeView,
)

from .features.export_entity.api import ExportConfigView

from .features.file_source.api import FileSourceConfigView

from .features.api_source.api import ApiSourceConfigView

from .features.push.api import (
    PushCapabilitiesView, PushControlLogsView, PushControlView, PushDataView,
    PushEntityCapabilitiesView, PushTargetsView,
)

from .features.vacuum.api import (
    VacuumConfigsView, VacuumTypeDefsView,
)

from .features.power.api import PowerEnergyView

from .features.health.legacy_api import (
    HealthAddView, HealthDeleteView, HealthTypesView,
)

from .features.notifications.api import (
    NotificationAssetView, NotificationDatesView, NotificationItemView, NotificationTargetsView,
    NotificationUsersView, NotificationsMarkView, NotificationsView,
)

from .features.automations.api import (
    AutomationItemView, AutomationLogsView, AutomationLookupView, AutomationRunView,
    AutomationStatsView, AutomationsView,
)

from .features.action_log.api_action_log import ActionLogView

from .features.bridge.api import (
    BridgeConnectionsView, BridgeEntitiesView, BridgeReloadView,
)

from .features.virtual_devices.api import (
    VirtualDeviceExportView, VirtualDeviceImportView, VirtualDeviceStateView, VirtualDeviceView,
)

from .features.helper_entities.api import (
    HelperExportView, HelperImportView, HelperScanView, HelperTestView, HelperView,
)

from .features.recent_devices.api import (
    RecentEntitiesView, RecentExcludeView,
)

from .features.log_viewer.api import LogDataView

from .features.system_monitor.api import StatsView

from .features.query.queries import (
    QueryView, compute_whole_house_usage_sync,
)

from .features.query.api_reports import (
    ReportAutoEntitiesView, ReportEntitiesView, ReportSearchView,
)

from .features.media.__init__ import (
    MediaCoverView, MediaLyricsView, MediaNowPlayingView, MediaPlaylistItemView,
    MediaPlaylistView, MediaQueueView, MediaSongItemView, MediaSongsView,
)
