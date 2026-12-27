"""公共基础能力（不承载具体业务功能）。

目录结构：
- core/api_base.py       HTTP 视图基类与公共工具（鉴权包装 / 开关 / 时间 / JSON / 表元信息）
- core/security/         安全闸门与凭证/权限/验证码（paths / db / responses / errors / credentials / auth_code / permissions）
- core/utils/            跨功能通用工具（logger / db_util / db_index / source_registry）

feature 只允许依赖 core/ 与根级公共模块，不得反向 import 根级 http_api 或互相 deep import。
"""