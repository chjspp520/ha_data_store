"""业务功能子包（按领域集中实现、接口、采集与 API）。

约定：
- feature 只依赖 core/（含 core/security、core/utils）与根级公共模块（const / http_api 仅根级使用），不反向 import 根级 http_api；
- 跨 feature 协作通过显式函数调用或 core 服务，禁止互相 deep import；
- 每个 feature 的 __init__.py 负责导出稳定公共接口（__all__）。
"""
