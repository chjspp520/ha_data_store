"""接口目录管理模块（唯一接口清单来源）。

由 db_viewer/index.html 的 api-cascader-panel 选项整理生成（22 组 / 301 个静态接口）。
权限矩阵（Key × 接口组）、API 工具分组与以后新增接口均以此模块为准：
- 静态接口：在 API_GROUPS 中登记 key/label/items；
- 动态接口：custom_routes 与 ext 免重启接口在 get_api_catalog() 中自动并入对应分组。
"""
from __future__ import annotations

from ...core.security.db import connect_query_only as _connect_ro

API_GROUPS: list[dict] = [
    {"key": 'g1', "label": '📡 设备类', "items": [
        ('device_history', '设备开关记录'),
        ('device_entities', '🗂 设备实体清单（entity_id/name/room）'),
        ('device_last_used', '🕘 近期使用设备（每个实体最近一次使用）'),
        ('entity_daily_by_year', '📈 实体按日用电（指定年）'),
        ('entity_daily_all', '📈 实体按日用电（全部）'),
        ('entities_daily_flat', '📈 全部实体按月按日（平铺）'),
        ('entities_daily_by_day', '📈 全部实体按月按日（按日分组）'),
        ('entity_hour_dist', '📊 实体时段分布（几点使用/分时用电）'),
        ('entity_hour_dates', '📅 设备小时开启日期（几点开过）'),
        ('entities_period_agg', '📈 多实体按日/月/年汇聚（时长/用电/条数）'),
        ('entities_dates', ' 1️⃣ 多实体有数据日期'),
        ('entities_hours_agg', '🕐 多实体时段分布（分时用电）'),
        ('entities_weekday_hours', '📊 多实体时段分布（周几/月/几号 × 小时）'),
        ('device_summary', '设备汇总'),
        ('device_users_list', '👥 设备操作用户列表'),
        ('device_user_history', '👤 按用户查设备记录'),
        ('device_user_summary', '📊 按用户设备汇总'),
        ('device_on_user_history', '🔛 按开启用户查设备记录'),
        ('device_off_user_history', '🔚 按关闭用户查设备记录'),
        ('device_user_by_date', '📅 指定实体指定日期用户操作记录'),
        ('device_user_by_month', '🗓 指定实体指定月份用户操作记录'),
        ('device_user_month_dates', '📅 指定实体指定月份有用户操作的日期'),
        ('whole_house_usage', '🏠 全屋用电/用时（年/月/日）'),
        ('device_usage_multi', '📊 多实体×多维度聚合（用时/用电，年/月/日，按实体或按时间）'),
        ('device_usage_detail', '📋 多实体明细（不聚合，全部/时间段/指定日/指定月/指定年，支持分页）'),
        ('device_usage_total', 'Σ 多实体合计（年/月/日/全部）'),
        ('device_usage_history', '🕰 多实体历史同期（历史今日/历史本月）'),
        ('device_usage_avg', '📈 多实体平均指标（平均每日次数/时长、平均每次时长）'),
        ('entity_data_dates', '设备有数据的月份查询'),
        ('aggregate_daily', '指定月每日汇总'),
        ('aggregate_monthly', '指定年每月汇总'),
        ('aggregate_yearly', '所有年年度汇总'),
        ('aggregate_room_daily', '🏠 房间指定月每日汇总'),
        ('aggregate_room_monthly', '🏠 房间指定年每月汇总'),
        ('aggregate_room_yearly_daily', '🏠 房间指定年每日汇总'),
        ('room_data_dates', '📅 房间指定月有数据日期'),
        ('all_rooms_data_dates', '📅 全屋指定月有数据日期'),
        ('ranking_daily', '日排行榜'),
        ('ranking_monthly', '月排行榜'),
        ('ranking_yearly', '年排行榜'),
        ('rooms_daily', '全部房间（按日）'),
        ('rooms_multi_metric', '多指标按日汇总'),
        ('device_data_periods', '📡 设备类：指定/多个/全部实体 有数据的年·年月·年月日'),
    ]},
    {"key": 'g3', "label": '📊 通用指标（元数据驱动）', "items": [
        ('metrics_catalog', '📊 指标目录（可用 metric_id 清单）'),
        ('metrics_query', '📊 通用指标查询（按 metric_id 执行）'),
    ]},
    {"key": 'g5', "label": '传感器类', "items": [
        ('env_history', '环境历史'),
        ('env_latest', '环境最新'),
        ('env_data_periods', '🌡️ 传感器类：指定/多个/全部类型 有数据的年·年月·年月日'),
    ]},
    {"key": 'g6', "label": '属性提取', "items": [
        ('attr_history', '属性历史'),
        ('attr_daily', '📅 属性按日分组'),
        ('attr_latest', '属性最新'),
    ]},
    {"key": 'g12', "label": '🧾 个人账单', "items": [
        ('bill_dashboard', '🏠 账单仪表盘（总计 + 收支占比 + 年度收支 + 最近 N 日小计/明细）'),
        ('bill_history', '📄 账单明细（多维度过滤 · 分页）'),
        ('bill_recent', '🕘 最近 N 条明细'),
        ('bill_latest', '🕘 最新一条账单'),
        ('bill_by_no', '#️⃣ 按单号查询（本单号 / 对方单号）'),
        ('bill_by_account', '🏦 按对方账号 / 对方查询'),
        ('bill_by_names', '👥 多名称查询（按名称分组 + 可选明细）'),
        ('bill_by_day', '📅 指定日交易（汇总+小时+明细）'),
        ('bill_onthisday', '📆 历史今日（指定月日 / 几号在往年各天的明细）'),
        ('bill_calendar', '🗓 活跃日历（指定月每天是否有数据）'),
        ('bill_periods', '📅 数据可用性（有数据的 年/年月/年月日 · 多档）'),
        ('bill_options', '📋 可选值清单（来源/类型/方向/方式/状态）'),
        ('bill_meta', '🗂 数据概览（总量/跨度/维度清单）'),
        ('bill_notes', '📝 备注候选清单（去重+次数，供点击选择）'),
        ('bill_summary', 'Σ 汇总统计（收入/支出/净额/笔数）'),
        ('bill_group', '📊 分组汇总（来源/类型/方向/方式/对方/年/月/日/时）'),
        ('bill_trend', '📈 趋势序列（年/月/日/小时）'),
        ('bill_ranking', '🏆 排行榜（按金额 / 笔数）'),
        ('bill_top', '🔝 单笔 Top N（最大 / 最小金额）'),
        ('bill_hour_dist', '⏰ 小时分布（几点花钱）'),
        ('bill_weekday_dist', '📆 星期分布（周几消费多）'),
        ('bill_dom_dist', '🔢 月内几号分布'),
        ('bill_amount_dist', '💰 金额区间分布'),
        ('bill_status_dist', '✅ 交易状态分布（成功/关闭/退款）'),
        ('bill_product_top', '🛒 商品 / 说明 Top N'),
        ('bill_seasonal', '🍂 季节性（1-12 月跨年汇总）'),
        ('bill_compare', '⚖️ 周期对比（环比 / 同比 / 任意两段）'),
        ('bill_yoy', '📊 逐年同月对比（同比矩阵）'),
        ('bill_profile', '🧑 对方 / 账号画像'),
        ('bill_month_day_years', '📅 指定月日 / 几号 → 各年汇总'),
        ('bill_crosstab', '🔀 交叉汇总（行维度 × 列维度）'),
        ('bill_heatmap', '🔥 时段热力图（星期 × 小时）'),
        ('bill_flow', '🌊 资金流向（两维度流量 · 桑基图）'),
        ('bill_netflow', '💵 净现金流（含累计净额）'),
        ('bill_income_expense', '⚖️ 收支对比（比例 + 趋势）'),
        ('bill_percentile', '📐 金额分位数（P25~P99）'),
        ('bill_first_last', '🕒 首末交易（每个维度的首次/最近）'),
        ('bill_frequency', '🔁 交易频率排行（笔数/跨期/日均）'),
        ('bill_interval', '⏱ 交易间隔分析（相邻交易间隔天数）'),
        ('bill_recurring', '🔂 疑似定期 / 订阅支出'),
        ('bill_fixed_cost', '📌 固定开销（多月份都出现）'),
        ('bill_anomaly', '🚨 异常 / 大额交易（组内均值倍数）'),
        ('bill_quality', '🩺 数据质量检查（空值/异常/重复）'),
        ('bill_add', '➕ 提交单条账单（POST）'),
        ('bill_batch', '➕ 批量提交账单（POST）'),
        ('bill_update', '✏️ 修改账单 / 备注（POST）'),
        ('bill_remark', '📝 单独提交备注（POST · 单条/多条）'),
        ('bill_delete', '🗑 删除账单（DELETE）'),
        ('billhub:ingest', '📥 账单上报（POST · token + API Key）'),
        ('billhub:users', '👥 账单上报用户列表'),
        ('billhub:sources', '📋 账单上报数据源'),
        ('billhub:rebuild', '🔁 重建账单汇总（POST）'),
    ]},
    {"key": 'g15', "label": '🎵 音乐媒体', "items": [
        ('media_playlists_list', '列出播放列表'),
        ('media_playlists_users', '列出所有用户'),
        ('media_playlists_create', '新建播放列表'),
        ('media_playlist_detail', '获取播放列表详情'),
        ('media_playlist_refresh', '刷新列表元数据'),
        ('media_playlist_delete', '删除播放列表'),
        ('media_song_add', '添加歌曲'),
        ('media_song_refresh', '刷新单首元数据'),
        ('media_song_delete', '删除歌曲'),
        ('media_song_lyrics', '获取歌词'),
        ('media_song_cover', '获取封面'),
    ]},
    {"key": 'g16', "label": '🎯 用户动作查询', "items": [
        ('user_actions_daily', '📅 指定日期操作记录'),
        ('user_actions_range', '📆 指定日期段操作记录'),
        ('user_actions_month_dates', '🗓 指定月有数据的日期'),
        ('user_actions_hour_dist', '⏰ 数据点按小时分布（可指定实体）'),
        ('user_actions_entity_summary', '🏆 实体操作次数排行'),
        ('user_actions_user_summary', '👤 按用户汇总'),
        ('user_actions_entity_last_today', '⚡ 实体当日最后一条记录'),
        ('xiaoai_history', '小爱对话记录'),
        ('printer_years', '打印机有哪些年数据'),
        ('printer_month_dates', '指定月哪些日期有数据'),
        ('printer_total', '打印机合计数据'),
        ('printer_monthly_total', '📅 按年月统计合计数据'),
        ('printer_daily_range', '指定日期区间数据'),
        ('printer_detail', '指定日期详细数据'),
    ]},
    {"key": 'g17', "label": '⚡ 用电计量', "items": [
        ('power_configs', '登记列表'),
        ('power_latest', '最新日记录'),
        ('power_daily', '某日用电量'),
        ('power_monthly', '某月用电量'),
        ('power_yearly', '某年用电量'),
        ('power_range', '日期段用电量'),
        ('power_energy_joined', '🔗 用电量=电表配置关联（含 id_slug）'),
        ('power_energy_multi', '📊 多实体×多维度聚合（年/月/日，按实体或按时间）'),
        ('pwr_meta', '🔌 数据源与可用范围（表/实体/年月清单/最新结算日）'),
        ('pwr_dashboard', '📈 下钻主查询（totals + 趋势 + 房间/设备分解）'),
        ('pwr_breakdown', '🧩 维度明细（房间 / 设备 / 房间→设备 / 单设备趋势）'),
        ('pwr_reconcile', '⚖️ 三源逐日对账（电网 / 实时 / 设备 + 差异）'),
        ('pwr_periods', '📅 数据可用性（哪些年 / 年月 / 日期有数据）'),
        ('pwr_calendar', '🗓 日历日值（指定年月 · 电网优先 · 实时兜底标记）'),
        ('pwr_query', '🔍 查询（实体 id/名称模糊 + 日期范围 + 设备趋势）'),
        ('electricity_standard', '标准电费数据'),
    ]},
    {"key": 'g19', "label": '🤖 自动化', "items": [
        ('auto_list', '自动化列表'),
        ('auto_lookup', '🔍 按名称查详情（日期/条数）'),
        ('auto_logs', '执行结果查询（名称/日期/条数）'),
        ('auto_stats', '📊 运行统计汇总（今日/全部/排行）'),
        ('auto_run', '手动运行（可跳过条件）'),
        ('auto_create', '新增自动化'),
        ('auto_update', '更新自动化'),
        ('auto_delete', '删除自动化'),
        ('auto_logs_clear', '清理执行记录'),
    ]},
    {"key": 'g21', "label": '🔔 通知中心', "items": [
        ('notice_list', '📋 通知列表（分页 / 仅未读 / 分类 / 级别 / 起始时间）'),
        ('notice_item', '📄 单条通知详情（含完整 detail）'),
        ('notice_dates', '🗓 哪些日期有数据（年月清单 / 某月日期清单）'),
        ('notice_targets', '📮 可用收件人（hass 里注册的 notify.* 服务）'),
        ('notice_mark', '✅ 批量标记已读 / 未读（POST）'),
        ('notice_delete', '🗑 删除通知（DELETE · 支持批量清理）'),
        ('notice_send', '📤 发送通知（POST · 复用后端投递通道）'),
        ('event_periods', '📅 有数据的年 / 月 / 日（返回 JSON）'),
        ('event_query', '📋 多实体 + 时间段明细查询'),
        ('event_summary', '📊 通用汇总（按实体/日期/状态等分组 + state 分布）'),
        ('info_center_events', '📨 设备开关事件流（历史查询 · 独立路径）'),
    ]},
    {"key": 'g23', "label": '📤 文件上传', "items": [
        ('file_upload', '📤 上传文件（POST · multipart 或 raw）'),
        ('file_list', '📋 文件列表（GET · 日期目录 / 关键词）'),
        ('file_download', '⬇️ 下载文件（GET · 按 id）'),
        ('file_delete', '🗑 删除文件（DELETE · 按 id）'),
        ('report_auto_entities', '🤖 自动化实体列表'),
        ('report_search', '🔎 实体上报复合查询'),
    ]},
    {"key": 'g24', "label": '👣 一生足迹', "items": [
        ('fp_periods', '📅 哪些年月有数据（点数/里程）'),
        ('fp_month_days', '🗓 指定月哪些日有数据（点数/里程）'),
        ('fp_day', '📍 指定日的点数据 + 当日里程（json/geojson）'),
        ('fp_summary', 'Σ 合计（年 / 月 / 日）'),
        ('fp_distance_by_day', '📈 逐日里程（区间，缺失补 0）'),
        ('fp_calendar', '🗓 日历日值（某年某月）'),
        ('fp_last', '📍 最新位置（实时）'),
        ('fp_users', '👤 用户清单'),
        ('unified_day', '🧩 联合查询（足迹+通讯+账单，字段可选）'),
        ('heatmap', '🔥 地图热力图（网格聚合，对齐高德）'),
        ('heatmap_dwell', '🔥 停留时长热力图（分钟权重 · 待得越久越热）'),
        ('fp_places', '📍 常去地点（家/公司识别 · 访问次数/时长）'),
        ('fp_compare', '⚖️ 同比环比（里程/点数/交通方式差异）'),
        ('fp_entities', '📡 定位实体列表（实体数据源候选）'),
        ('fp_dwell', '⏱ 停留明细（哪里待了多久）'),
        ('fp_dwell_summary', '⏱ 停留排行（最常待的地方 · 时长/次数）'),
        ('fp_timeline', '🕘 当日事件流（足迹+通讯+账单按时间排序）'),
        ('fp_distance_by_transport', '🚗 分交通方式里程（日/月/年）'),
        ('fp_cities', '🏙 到访城市列表（总时长 / 次数 / 天数）'),
        ('fp_cities_summary', '🌆 到访城市汇总（足迹+通讯+账单 · 距离/点/时长 + 话量/短信/流量）'),
        ('fp_city_stats', '🏙 城市到访明细（按日/月/年 · 时长/次数）'),
        ('fp_routes', '🛣 常走线路（起点→终点聚类）'),
        ('fp_stay_points', '📍 常去地点（驻留点聚类）'),
        ('fp_pattern', '🕐 出行规律（按小时 / 星期）'),
        ('fp_overview', '📊 总览（天数 / 里程 / 最长一天）'),
        ('fp_region_stats', '🗺 行政区统计（省 / 市 / 区县）'),
        ('fp_post_points', '📥 提交点数据（POST · JSON）'),
        ('fp_transport', '🚗 标注交通工具（POST · 时间段）'),
        ('fp_import', '📂 立即扫描文件（POST）'),
        ('fp_recalc', '🔁 重算日汇总（POST）'),
        ('fp_places_rebuild', '📍 重建常去地点（POST）'),
        ('fp_backfill_coords', '📍 回填通讯/账单坐标 + 账单省市（POST）'),
        ('fp_subway_candidates', '🧩 地铁补全候选（GET）'),
        ('fp_subway_fill', '🧩 地铁补全（POST）'),
        ('fp_subway_filled', '🧩 已补全列表（GET）'),
        ('fp_subway_ignore', '🧩 忽略 / 撤销补全（POST / DELETE）'),
        ('fp_subway_stations', '🧩 地铁站点列表（GET）'),
        ('fp_subway_manual', '🧩 手动补全（POST）'),
        ('fp_subway_check', '🧩 检查地铁文件（POST）'),
        ('fp_subway_import', '🧩 导入 Overpass 数据（POST）'),
        ('fp:points', '📍 提交定位点（POST · 单点/批量）'),
        ('fp:points_token', '📍 提交定位点（POST · token + Key）'),
        ('fp:files', '📂 足迹文件列表 / 上传'),
        ('fp:import', '📥 立即扫描导入文件（POST）'),
        ('fp:recalc', '🔁 重算日汇总（POST）'),
        ('fp:transport', '🚗 标注交通工具（POST）'),
        ('fp:backfill_coords', '📍 回填通讯/账单坐标（POST）'),
    ]},
    {"key": 'g25', "label": '🔗 通讯、足迹、账单综合查询', "items": [
        ('mix_overview', '📊 概览（全部/单日全量：里程/时长/城市/通讯/账单/流量/小时/交通）'),
        ('mix_drill', '📈 下钻（全部/年/月/日/时 · 各类合计 + 地点）'),
        ('mix_periods', '🗓 有数据日期（年/月/日 · 有无足迹/通讯/账单 + 合计 · 支持自定义时间段）'),
        ('mix_city', '🏙 城市汇总（省/市/县 · 三类数据 · 可筛选指定城市）'),
        ('timeline', '🕘 统一事件流（设备/操作/自动化…合并时间线）'),
        ('room_occupancy', '🏠 房间占用排行（有人时长 + 门户事件）'),
    ]},
    {"key": 'g29', "label": '⏱ 定时精灵', "items": [
        ('timer_overview', '任务概览（活跃定时器 + 周期任务 + 统计）'),
        ('timer_summary', '统计摘要'),
        ('timer_tasks', '任务列表（按实体/状态过滤）'),
        ('timer_history', '历史记录（分页 + 时间/实体过滤）'),
        ('timer_entity_tasks', '指定实体/多实体的定时任务'),
        ('timer_entity_daily', '指定实体/多实体在某天的定时任务'),
        ('timer_month_dates', '指定月哪些日期有定时数据'),
        ('timer_create', '创建任务（POST · 定时/周期/空调/窗帘）'),
        ('timer_update', '修改任务（POST · 时长/动作/周期）'),
        ('timer_cancel', '取消任务（POST / DELETE）'),
    ]},
    {"key": 'g30', "label": '📞 通讯数据查询', "items": [
        ('comm:records', '通讯记录明细（多条件 / 多号码 / 时间段）'),
        ('comm:chat', '聊天记录（指定人员 / 号码 · 各维度汇总 · 支持起止时间）'),
        ('comm:chat:detail', '聊天记录明细（逐条聊天内容 · 指定人员 / 号码 / 时间段）'),
        ('comm:dates', '哪些日期有数据（指定月份 / 号码 / 姓名）'),
        ('comm:months', '哪些年月有数据（全部数据 · 逐月清单 · 可叠加人员/渠道）'),
        ('comm:geoflows', '📍 地点坐标流向（迁徙图数据 · 可叠加渠道/人员/时间）'),
        ('comm:calendar', '活跃日历（指定人员指定月份 · 每天是否有数据）'),
        ('comm:stale', '失联名单（超过 N 天没联系的联系人）'),
        ('comm:duration_dist', '通话时长分布（各时长段的条数 / 占比）'),
        ('comm:new_peers', '新联系人（全库首次联系落在指定范围内）'),
        ('comm:peak', '最忙的时段 / 日子（按时间维度排 Top N）'),
        ('comm:stats:year_all', '统计分析 · 全部数据按年汇总'),
        ('comm:stats:month_all', '统计分析 · 全部数据按年月汇总'),
        ('comm:stats:month_in_year', '统计分析 · 指定年 → 按月汇总'),
        ('comm:stats:day_in_month', '统计分析 · 指定年月 → 按日汇总'),
        ('comm:stats:party', '统计分析 · 指定号码/姓名 → 按年/年月/年月日汇总'),
        ('comm:stats', '统计分析 · 自定义（任选粒度 year/quarter/month/week/day/hour）'),
        ('comm:crosstab', '交叉汇总（行维度 × 列维度 · 类型 / 地点 / 号码 / 姓名）'),
        ('comm:compare', '周期对比（环比 / 同比 · 日 / 周 / 月 / 季 / 年）'),
        ('comm:compare:range', '区间对比（任意两个时间段 · A vs B）'),
        ('comm:contact', '联系人档案（某号码 / 姓名的完整画像）'),
        ('comm:longest', '单次 Top N（最长通话 / 最高金额）'),
        ('comm:quality', '数据质量检查（空值 / 异常值 / 疑似重复）'),
        ('comm:meta', '数据概览（总量 / 时间跨度 / 维度取值清单）'),
        ('comm:ranking', '排行榜（指定年 / 月 / 日 · 按人 / 地点 / 号码）'),
        ('comm:trend', '趋势序列（日 / 月 / 年 / 小时）'),
        ('comm:summary', '汇总统计（总量 / 时长 / 金额 / 分布）'),
        ('comm:parties', '联系人清单（按对方号码聚合）'),
        ('comm:places', '通讯地点清单'),
        ('comm:heatmap', '时段分布（星期 × 小时）'),
        ('comm:ingest', '📥 通讯数据上报（POST · token + API Key）'),
        ('comm:tokens', '🔑 通讯上报令牌管理'),
    ]},
    {"key": 'g31', "label": '📜 历史今日', "items": [
        ('comm:onthisday:stats', '历年今日 · 汇总（按年 / 年月 / 年月日）'),
        ('comm:onthisday:ranking', '历年今日 · 排行榜（按人 / 地点 / 号码）'),
        ('comm:onthisday:parties', '历年今日 · 联系人汇总（号码 / 姓名 + 条数 / 时长）'),
        ('comm:onthisday:records', '历年今日 · 明细（可指定「此刻」与筛选条件）'),
        ('comm:onthisday:detail', '历年今日 · 详细明细（逐条记录 + 各年汇总对比）'),
        ('comm:onthisday:crosstab', '历年今日 · 交叉汇总（类型 / 地点 / 号码 / 姓名）'),
        ('otd:device:stats', '设备 · 历年今日汇总（次数 / 运行时长 / 用电）'),
        ('otd:device:detail', '设备 · 历年今日明细（逐条开关记录）'),
        ('otd:device:ranking', '设备 · 历年今日排行（按设备 / 房间）'),
        ('otd:device:crosstab', '设备 · 历年今日交叉汇总（房间 × 设备）'),
        ('otd:env:stats', '环境 · 历年今日汇总（采样数 / 均值 / 极值）'),
        ('otd:env:detail', '环境 · 历年今日明细（逐条采样记录）'),
        ('otd:env:ranking', '环境 · 历年今日排行（按实体 / 房间）'),
        ('otd:env:crosstab', '环境 · 历年今日交叉汇总（房间 × 实体）'),
    ]},
    {"key": 'g33', "label": '🧩 实体编组', "items": [
        ('eg:list', '📋 编组列表（含成员 · enabled/kind/entity/keyword/分页）'),
        ('eg:version', '🔢 编组版本号（脏检查用）'),
        ('eg:by_entity', '🔎 按实体反查所属编组'),
        ('eg:detail', '📄 编组详情（按编组 id）'),
        ('eg:members', '👥 编组成员列表（可 ?entity= 查单个 / ?domain= 过滤）'),
        ('eg:diag', '🩺 编组自检（逐方法探测，排查 500）'),
        ('eg:create', '➕ 新建编组（POST）'),
        ('eg:batch', '📦 批量新建 / 整库导入（POST）'),
        ('eg:order', '↕ 编组排序（POST）'),
        ('eg:update', '✏️ 全量更新编组（PUT · 可改名换实体 id）'),
        ('eg:patch', '🩹 局部更新编组（PATCH · 成员不动）'),
        ('eg:delete', '🗑 删除编组（DELETE · 成员级联）'),
        ('eg:members_add', '➕ 批量新增成员（POST · 幂等 upsert）'),
        ('eg:member_put', '✏️ 整体替换单个成员（PUT）'),
        ('eg:member_patch', '🩹 局部更新单个成员（PATCH · extra 浅合并）'),
        ('eg:member_delete', '🗑 移除单个成员（DELETE）'),
        ('eg:members_remove', '🧹 批量移除成员（POST）'),
        ('eg:members_order', '↕ 成员排序（POST）'),
    ]},
    {"key": 'g34', "label": '📆 日积月累', "items": [
        ('ds:list', '📋 统计配置列表（含今日次数/时长/用量）'),
        ('ds:values', '📈 日/月/年列表（按 stat_id · 实时聚合）'),
        ('ds:sessions', '📜 会话明细（每次开关机 · 可指定日期/区间）'),
        ('ds:entities', '🔎 候选实体列表（选源实体 / 读数实体用）'),
        ('ds:save', '➕ 新建 / 修改统计配置（POST）'),
        ('ds:delete', '🗑 删除统计配置（DELETE）'),
        ('ds:action', '🧹 维护动作：清空历史 / 重算刷新（POST）'),
    ]},
    {"key": 'g35', "label": '自定义路由', "items": [
    ]},
    {"key": 'g36', "label": '🧩 新接口（ext·免重启）', "items": [
    ]},
    {"key": 'g37', "label": '🌐 实体→网络（token + Key）', "items": [
        ('push:data', '📡 实体数据读 URL（token 鉴权）'),
        ('push:control', '🎛 实体控制写 URL（token 鉴权）'),
        ('push:capabilities', '🧩 控制能力清单（token 鉴权）'),
    ]},
    {"key": 'g38', "label": '❤️ 个人健康', "items": [
        ('ph_users', '👥 用户列表'),
        ('ph_metrics', '📊 指标字典'),
        ('ph_overview', '🏠 7 天总览（卡片首页）'),
        ('ph_daily', '📅 日汇总（多指标 · 最近 N 天）'),
        ('ph_trend', '📈 趋势下钻（年/月/日/时聚合）'),
        ('ph_series', '📈 时序序列（日/时/原始）'),
        ('ph_summary', 'Σ 区间统计（含环比）'),
        ('ph_latest', '🕘 最新值'),
        ('ph_audit', '🔍 单日来源核对'),
        ('ph_calendar', '🗓 日历热力'),
        ('ph_hourly', '⏰ 当日分时'),
        ('ph_weekday', '📆 周几分布'),
        ('ph_query', '🧮 通用查询（聚合/分组/筛选 · 最近 N 天）'),
        ('ph_records', '📋 原始明细（时间段·分页）'),
        ('ph_status', '📡 上报状态/缺口'),
        ('ph_compare', '⚖️ 环比/同比'),
        ('ph_rank', '🏆 多用户排行'),
        ('ph_sources', '📶 来源分布'),
        ('ph_user_sources', '🔌 用户实体数据源'),
        ('ph_metric_refs', '🎯 指标阈值矩阵'),
        ('ph_ref_check', '✅ 历史状态检查'),
        ('ph_ref_summary', '📊 状态汇总'),
        ('ph_ref_persons', '👥 按用户状态'),
        ('ph_ref_metrics', '🎯 按指标状态'),
        ('ph_ref_timeline', '📈 状态趋势'),
        ('ph_ref_series', '🧵 单指标状态序列'),
        ('ph_ref_abnormal', '🚨 异常明细'),
        ('ph_ref_latest', '🕘 最新状态'),
        ('ph_ref_coverage', '🧮 状态覆盖率'),
        ('ph_ref_rank', '🏆 异常率排行'),
        ('ph_ref_source', '📶 来源状态分布'),
        ('ph_ref_hour', '⏰ 状态分时'),
        ('ph_ref_streaks', '🔥 连续异常'),
        ('ph_workout_stats', '🏃 运动统计'),
        ('ph_metric_ref', '🎯 单指标阈值'),
        ('ph_meta', '🗂 数据概览'),
        ('ph_periods', '📅 有数据的年/月/日'),
        ('ph_geo_summary', '🗺 按省/市/县汇总'),
        ('ph_geo_points', '📍 带坐标的样本点'),
        ('ph_city_timeline', '🧭 城市时间线'),
        ('ph_geo_agg', '🏙 地理聚合（多城市/日期/指标）'),
        ('ph_city_stats', '🏙 城市汇总（矩阵）'),
        ('ph_city_series', '📈 城市时序（多城市）'),
        ('ph_city_rank', '🏆 城市排行'),
        ('ph_city_matrix', '🧮 城市×日期矩阵'),
        ('ph_city_hours', '⏰ 城市分时'),
        ('ph_trips', '🧳 行程汇总'),
        ('ph_sleep', '😴 睡眠阶段'),
        ('ph_workouts', '🏃 锻炼记录'),
        ('ph:post', '📥 健康数据上报（POST · token + API Key）'),
        ('ph:ingest', '📥 健康数据上报（备用路径 POST）'),
        ('ph:users', '👥 健康上报用户列表'),
        ('ph:metrics', '📊 健康指标配置'),
        ('health:add', '➕ 手动提交健康记录（POST）'),
        ('health:types', '🏷 健康记录类型（GET/POST）'),
        ('health:delete', '🗑 删除健康记录（DELETE）'),
    ]},
    {"key": 'g39', "label": '🧮 数据库批量计算与设备类型', "items": [
        ('db_viewer:batch_update', '🧮 批量计算：按条件一次性 UPDATE（POST）'),
        ('db_viewer:calc_backups', '🗂 批量计算旧值备份：列表 / 恢复 / 删除 / 清空（GET/POST）'),
        ('db_viewer:calc_log_sql', '📝 批量计算生成 SQL 写入本地日志（POST）'),
        ('device:types', '🏷 设备类型字典：列表 / 新增 / 修改 / 删除（GET/POST）'),
        ('device:types_backfill', '🧱 设备类型历史回填（POST）'),
    ]},
    {"key": '_misc', "label": '📦 其它', "items": [
        ('vacuum_history', '扫地机器人轨迹'),
        ('entities', '实体列表'),
    ]},
]

API_GROUP_BY_KEY: dict[str, dict] = {g["key"]: g for g in API_GROUPS}
API_ITEM_GROUP: dict[str, str] = {v: g["key"] for g in API_GROUPS for v, _ in g["items"]}
ALL_API_VALUES: frozenset[str] = frozenset(API_ITEM_GROUP)

# 独立路径接口的目录元数据：catalog_key -> {method, path, access}
# 供权限矩阵按 method + path 反查授权键；access=write 表示上传 / 写入类接口。
API_ROUTE_META: dict[str, dict] = {
    'billhub:ingest': {'method': 'POST', 'path': '/api/ha_data_store/billhub/ingest/{token}', 'access': 'write'},
    'billhub:users': {'method': 'GET', 'path': '/api/ha_data_store/billhub/users', 'access': 'read'},
    'billhub:sources': {'method': 'GET', 'path': '/api/ha_data_store/billhub/sources', 'access': 'read'},
    'billhub:rebuild': {'method': 'POST', 'path': '/api/ha_data_store/billhub/rebuild', 'access': 'write'},
    'fp:points': {'method': 'POST', 'path': '/api/ha_data_store/footprint/points', 'access': 'write'},
    'fp:points_token': {'method': 'POST', 'path': '/api/ha_data_store/footprint/points/{token}', 'access': 'write'},
    'fp:files': {'method': 'GET,POST', 'path': '/api/ha_data_store/footprint/files', 'access': 'write'},
    'fp:import': {'method': 'POST', 'path': '/api/ha_data_store/footprint/import', 'access': 'write'},
    'fp:recalc': {'method': 'POST', 'path': '/api/ha_data_store/footprint/recalc', 'access': 'write'},
    'fp:transport': {'method': 'POST', 'path': '/api/ha_data_store/footprint/transport', 'access': 'write'},
    'fp:backfill_coords': {'method': 'POST', 'path': '/api/ha_data_store/footprint/backfill_coords', 'access': 'write'},
    'comm:ingest': {'method': 'POST', 'path': '/api/ha_data_store/comm/ingest/{token}', 'access': 'write'},
    'comm:tokens': {'method': 'GET,POST', 'path': '/api/ha_data_store/comm/tokens', 'access': 'write'},
    'ph:post': {'method': 'POST', 'path': '/api/ha_data_store/ph/post/{token}', 'access': 'write'},
    'ph:ingest': {'method': 'POST', 'path': '/api/ha_data_store/ph/ingest/{token}', 'access': 'write'},
    'ph:users': {'method': 'GET', 'path': '/api/ha_data_store/ph/users', 'access': 'read'},
    'ph:metrics': {'method': 'GET', 'path': '/api/ha_data_store/ph/metrics', 'access': 'read'},
    'health:add': {'method': 'POST', 'path': '/api/ha_data_store/health/add', 'access': 'write'},
    'health:types': {'method': 'GET,POST', 'path': '/api/ha_data_store/health/types', 'access': 'write'},
    'health:delete': {'method': 'DELETE', 'path': '/api/ha_data_store/health/delete', 'access': 'write'},
    'push:data': {'method': 'GET', 'path': '/api/ha_data_store/push_data/{push_token}', 'access': 'read'},
    'push:control': {'method': 'POST', 'path': '/api/ha_data_store/push_control/{control_token}', 'access': 'write'},
    'push:capabilities': {'method': 'GET', 'path': '/api/ha_data_store/push_capabilities/{control_token}', 'access': 'read'},
    'db_viewer:batch_update': {'method': 'POST', 'path': '/api/ha_data_store/db_viewer/batch_update', 'access': 'write'},
    'db_viewer:calc_backups': {'method': 'GET,POST', 'path': '/api/ha_data_store/db_viewer/calc_backups', 'access': 'write'},
    'db_viewer:calc_log_sql': {'method': 'POST', 'path': '/api/ha_data_store/db_viewer/calc_log_sql', 'access': 'write'},
    'device:types': {'method': 'GET,POST', 'path': '/api/ha_data_store/device/types', 'access': 'write'},
    'device:types_backfill': {'method': 'POST', 'path': '/api/ha_data_store/device/types/backfill', 'access': 'write'},
}

# 查询类型形式的写入接口（无显式 method/path，按目录键标记）
API_WRITE_VALUES: frozenset[str] = frozenset({
    'auto_run', 'auto_create', 'auto_update', 'auto_delete', 'auto_logs_clear',
    'media_playlists_create', 'media_playlist_delete', 'media_playlist_refresh',
    'media_song_add', 'media_song_delete', 'media_song_refresh',
    'ds:save', 'ds:delete', 'ds:action',
    'file_upload', 'file_delete',
})

# 级联面板组内小标题（原 DOM 模式 <option disabled> 分隔行，现统一在目录维护）
API_ITEM_SECTIONS: dict[str, str] = {
    'device_history': '基础查询',
    'device_entities': '基础查询',
    'device_last_used': '基础查询',
    'entity_daily_by_year': '扩展查询',
    'entity_daily_all': '扩展查询',
    'entities_daily_flat': '扩展查询',
    'entities_daily_by_day': '扩展查询',
    'entity_hour_dist': '扩展查询',
    'entity_hour_dates': '扩展查询',
    'entities_period_agg': '扩展查询',
    'entities_dates': '扩展查询',
    'entities_hours_agg': '扩展查询',
    'entities_weekday_hours': '扩展查询',
    'device_summary': '扩展查询',
    'device_users_list': '扩展查询',
    'device_user_history': '扩展查询',
    'device_user_summary': '扩展查询',
    'device_on_user_history': '扩展查询',
    'device_off_user_history': '扩展查询',
    'device_user_by_date': '扩展查询',
    'device_user_by_month': '扩展查询',
    'device_user_month_dates': '扩展查询',
    'whole_house_usage': '扩展查询',
    'device_usage_multi': '扩展查询',
    'device_usage_detail': '扩展查询',
    'device_usage_total': '扩展查询',
    'device_usage_history': '扩展查询',
    'device_usage_avg': '扩展查询',
    'entity_data_dates': '聚合查询',
    'aggregate_daily': '聚合查询',
    'aggregate_monthly': '聚合查询',
    'aggregate_yearly': '聚合查询',
    'aggregate_room_daily': '聚合查询',
    'aggregate_room_monthly': '聚合查询',
    'aggregate_room_yearly_daily': '聚合查询',
    'room_data_dates': '房间数据日历',
    'all_rooms_data_dates': '房间数据日历',
    'ranking_daily': '排行榜查询',
    'ranking_monthly': '排行榜查询',
    'ranking_yearly': '排行榜查询',
    'rooms_daily': '按日汇总',
    'rooms_multi_metric': '按日汇总',
    'device_data_periods': '数据可用性',
    'env_data_periods': '数据可用性',
    'user_actions_daily': '用户动作',
    'user_actions_range': '用户动作',
    'user_actions_month_dates': '用户动作',
    'user_actions_hour_dist': '用户动作',
    'user_actions_entity_summary': '用户动作',
    'user_actions_user_summary': '用户动作',
    'user_actions_entity_last_today': '用户动作',
    'xiaoai_history': '小爱对话',
    'printer_years': '打印数据查询',
    'printer_month_dates': '打印数据查询',
    'printer_total': '打印数据查询',
    'printer_monthly_total': '打印数据查询',
    'printer_daily_range': '打印数据查询',
    'printer_detail': '打印数据查询',
    'power_configs': '用电计量',
    'power_latest': '用电计量',
    'power_daily': '用电计量',
    'power_monthly': '用电计量',
    'power_yearly': '用电计量',
    'power_range': '用电计量',
    'power_energy_joined': '用电计量',
    'power_energy_multi': '用电计量',
    'pwr_meta': '电力综合查询',
    'pwr_dashboard': '电力综合查询',
    'pwr_breakdown': '电力综合查询',
    'pwr_reconcile': '电力综合查询',
    'pwr_periods': '电力综合查询',
    'pwr_calendar': '电力综合查询',
    'pwr_query': '电力综合查询',
    'electricity_standard': '电费查询',
    'notice_list': '通知中心',
    'notice_item': '通知中心',
    'notice_dates': '通知中心',
    'notice_targets': '通知中心',
    'notice_mark': '通知中心',
    'notice_delete': '通知中心',
    'notice_send': '通知中心',
    'event_periods': '事件查询',
    'event_query': '事件查询',
    'event_summary': '事件查询',
    'info_center_events': '信息中心',
    'file_upload': '文件上传',
    'file_list': '文件上传',
    'file_download': '文件上传',
    'file_delete': '文件上传',
    'report_auto_entities': '实体上报',
    'report_search': '实体上报',
    'fp_periods': '基础查询',
    'fp_month_days': '基础查询',
    'fp_day': '基础查询',
    'fp_summary': '基础查询',
    'fp_distance_by_day': '基础查询',
    'fp_calendar': '基础查询',
    'fp_last': '基础查询',
    'fp_users': '基础查询',
    'unified_day': '联合与热力',
    'heatmap': '联合与热力',
    'heatmap_dwell': '联合与热力',
    'fp_places': '地点与停留',
    'fp_compare': '地点与停留',
    'fp_entities': '地点与停留',
    'fp_dwell': '地点与停留',
    'fp_dwell_summary': '地点与停留',
    'fp_timeline': '事件流与交通',
    'fp_distance_by_transport': '事件流与交通',
    'fp_cities': '城市统计',
    'fp_cities_summary': '城市统计',
    'fp_city_stats': '城市统计',
    'fp_routes': '分析',
    'fp_stay_points': '分析',
    'fp_pattern': '分析',
    'fp_overview': '分析',
    'fp_region_stats': '分析',
    'fp_post_points': '提交与维护',
    'fp_transport': '提交与维护',
    'fp_import': '提交与维护',
    'fp_recalc': '提交与维护',
    'fp_places_rebuild': '提交与维护',
    'fp_backfill_coords': '提交与维护',
    'fp_subway_candidates': '提交与维护',
    'fp_subway_fill': '提交与维护',
    'fp_subway_filled': '提交与维护',
    'fp_subway_ignore': '提交与维护',
    'fp_subway_stations': '提交与维护',
    'fp_subway_manual': '提交与维护',
    'fp_subway_check': '提交与维护',
    'fp_subway_import': '提交与维护',
    'mix_overview': '综合查询',
    'mix_drill': '综合查询',
    'mix_periods': '综合查询',
    'mix_city': '综合查询',
    'timeline': '家庭洞察',
    'room_occupancy': '家庭洞察',
    'comm:records': '明细查询',
    'comm:chat': '明细查询',
    'comm:chat:detail': '明细查询',
    'comm:dates': '数据探索',
    'comm:months': '数据探索',
    'comm:geoflows': '数据探索',
    'comm:calendar': '数据探索',
    'comm:stale': '数据探索',
    'comm:duration_dist': '数据探索',
    'comm:new_peers': '数据探索',
    'comm:peak': '数据探索',
    'comm:stats:year_all': '统计与对比',
    'comm:stats:month_all': '统计与对比',
    'comm:stats:month_in_year': '统计与对比',
    'comm:stats:day_in_month': '统计与对比',
    'comm:stats:party': '统计与对比',
    'comm:stats': '统计与对比',
    'comm:crosstab': '统计与对比',
    'comm:compare': '统计与对比',
    'comm:compare:range': '统计与对比',
    'comm:contact': '档案与数据质量',
    'comm:longest': '档案与数据质量',
    'comm:quality': '档案与数据质量',
    'comm:meta': '档案与数据质量',
    'comm:ranking': '排行、趋势与清单',
    'comm:trend': '排行、趋势与清单',
    'comm:summary': '排行、趋势与清单',
    'comm:parties': '排行、趋势与清单',
    'comm:places': '排行、趋势与清单',
    'comm:heatmap': '排行、趋势与清单',
    'comm:onthisday:stats': '历史上的今日',
    'comm:onthisday:ranking': '历史上的今日',
    'comm:onthisday:parties': '历史上的今日',
    'comm:onthisday:records': '历史上的今日',
    'comm:onthisday:detail': '历史上的今日',
    'comm:onthisday:crosstab': '历史上的今日',
    'otd:device:stats': '历史今日 · 设备 / 环境',
    'otd:device:detail': '历史今日 · 设备 / 环境',
    'otd:device:ranking': '历史今日 · 设备 / 环境',
    'otd:device:crosstab': '历史今日 · 设备 / 环境',
    'otd:env:stats': '历史今日 · 设备 / 环境',
    'otd:env:detail': '历史今日 · 设备 / 环境',
    'otd:env:ranking': '历史今日 · 设备 / 环境',
    'otd:env:crosstab': '历史今日 · 设备 / 环境',
    'ph_users': '基础字典与概览',
    'ph_metrics': '基础字典与概览',
    'ph_overview': '基础字典与概览',
    'ph_daily': '指标查询',
    'ph_trend': '指标查询',
    'ph_series': '指标查询',
    'ph_summary': '指标查询',
    'ph_latest': '指标查询',
    'ph_audit': '指标查询',
    'ph_calendar': '指标查询',
    'ph_hourly': '指标查询',
    'ph_weekday': '指标查询',
    'ph_query': '指标查询',
    'ph_records': '指标查询',
    'ph_status': '状态与对比',
    'ph_compare': '状态与对比',
    'ph_rank': '状态与对比',
    'ph_sources': '状态与对比',
    'ph_user_sources': '状态与对比',
    'ph_metric_refs': '阈值与状态检查',
    'ph_ref_check': '阈值与状态检查',
    'ph_ref_summary': '阈值与状态检查',
    'ph_ref_persons': '阈值与状态检查',
    'ph_ref_metrics': '阈值与状态检查',
    'ph_ref_timeline': '阈值与状态检查',
    'ph_ref_series': '阈值与状态检查',
    'ph_ref_abnormal': '阈值与状态检查',
    'ph_ref_latest': '阈值与状态检查',
    'ph_ref_coverage': '阈值与状态检查',
    'ph_ref_rank': '阈值与状态检查',
    'ph_ref_source': '阈值与状态检查',
    'ph_ref_hour': '阈值与状态检查',
    'ph_ref_streaks': '阈值与状态检查',
    'ph_workout_stats': '阈值与状态检查',
    'ph_metric_ref': '阈值与状态检查',
    'ph_meta': '数据概览',
    'ph_periods': '数据概览',
    'ph_geo_summary': '地理与城市',
    'ph_geo_points': '地理与城市',
    'ph_city_timeline': '地理与城市',
    'ph_geo_agg': '地理与城市',
    'ph_city_stats': '地理与城市',
    'ph_city_series': '地理与城市',
    'ph_city_rank': '地理与城市',
    'ph_city_matrix': '地理与城市',
    'ph_city_hours': '地理与城市',
    'ph_trips': '地理与城市',
    'ph_sleep': '睡眠与运动',
    'ph_workouts': '睡眠与运动',
}


def _norm_path(path: str) -> list[str]:
    """把 URL 拆成标准化段（忽略末尾斜杠）。"""
    return [p for p in str(path or '').rstrip('/').split('/')]


def _path_matches(template: str, path: str) -> bool:
    """路径匹配：模板中的 {token} 等段可匹配任意实际值。"""
    t, p = _norm_path(template), _norm_path(path)
    if len(t) != len(p):
        return False
    return all((tp.startswith('{') and tp.endswith('}')) or tp == pp for tp, pp in zip(t, p))


def item_meta(value: str) -> dict:
    """返回独立路径接口元数据（无则空字典）。"""
    return API_ROUTE_META.get(value, {})


def is_write_item(value: str, text: str = "") -> bool:
    """判断目录项是否属于写入 / 上传类接口。"""
    meta = API_ROUTE_META.get(value)
    if meta:
        return meta.get("access") == "write"
    label = str(text or "").upper()
    if any(k in label for k in ("(POST", "（POST", "(DELETE", "（DELETE", "(PUT", "（PUT")):
        return True
    return value in API_WRITE_VALUES


def api_key_by_route(method: str, path: str) -> str:
    """按请求 method + path 反查目录键；命中 {token} 模板也算匹配。"""
    m_up = str(method or "GET").upper()
    for key, meta in API_ROUTE_META.items():
        if not _path_matches(meta["path"], path):
            continue
        methods = [x.strip().upper() for x in str(meta.get("method", "GET")).split(",")]
        # method 不在目录白名单时按路径匹配视为未授权（fail-closed），避免只读键触达写方法
        if m_up in methods:
            return key
        return ""
    return ""


def audit_route_catalog(registered_urls, log=None) -> list[str]:
    """启动自检：目录里登记的独立路径是否都真实注册（只告警不阻断）。"""
    reg = {str(u).rstrip("/") for u in (registered_urls or [])}
    missing = [m["path"] for m in API_ROUTE_META.values()
               if m["path"].rstrip("/") not in reg]
    if missing and log is not None:
        log.warning("[ha_data_store] 接口目录有 %d 条未注册的 path: %s",
                    len(missing), ", ".join(missing))
    return missing


def group_values(group_key: str) -> list[str]:
    """返回指定接口组的全部接口键。"""
    g = API_GROUP_BY_KEY.get(group_key)
    return [v for v, _ in g["items"]] if g else []


def get_api_catalog(db_path: str = "") -> list[dict]:
    """返回完整接口目录（静态 + 动态自定义路由 / ext 免重启接口）。"""
    out = []
    for g in API_GROUPS:
        items = []
        for v, t in g["items"]:
            it = {"value": v, "text": t,
                  "access": "write" if is_write_item(v, t) else "read",
                  # 独立路径接口（POST 上传 / token 鉴权）不能当 ?type= 用，仅展示 + 提示
                  "generator": v not in API_ROUTE_META,
                  "section": API_ITEM_SECTIONS.get(v, "")}
            meta = API_ROUTE_META.get(v)
            if meta:
                it["method"] = meta["method"]
                it["path"] = meta["path"]
            items.append(it)
        out.append({"key": g["key"], "label": g["label"], "items": items})
    by_key = {g["key"]: g for g in out}
    if not db_path:
        return out
    import sqlite3
    try:
        conn = _connect_ro(db_path, timeout=30)
        try:
            for gkey, sql in (
                ("g35", "SELECT route_path, name FROM custom_routes ORDER BY route_path"),
                ("g36", "SELECT name, title FROM api_endpoints ORDER BY name"),
            ):
                if gkey not in by_key:
                    continue
                try:
                    rows = conn.execute(sql).fetchall()
                except sqlite3.Error:
                    continue
                existing = {it["value"] for it in by_key[gkey]["items"]}
                for v, t in rows:
                    if v and v not in existing:
                        val = ("ext:" + str(v)) if gkey == "g36" else str(v)
                        by_key[gkey]["items"].append({"value": val, "text": str(t or v),
                                                      "access": "read", "generator": True, "section": ""})
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        pass
    return out


def all_api_values(db_path: str = "") -> set[str]:
    """返回目录中全部合法接口键。"""
    return {it["value"] for g in get_api_catalog(db_path) for it in g["items"]}


def generator_api_values(db_path: str = "") -> set[str]:
    """返回地址生成器可用接口键（过滤独立路径上传 / token 接口）。"""
    return {it["value"] for g in get_api_catalog(db_path) for it in g["items"]
            if it.get("generator", True)}
