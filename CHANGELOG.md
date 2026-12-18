# 变更日志

格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循语义化版本。

## [0.2.0] - Unreleased

把起步包整理成可以长期开发的开源项目，并用嵌入式数据库替换“需要先启动 PostgreSQL 服务”这一前提。

### 新增

- **嵌入式数据库（单机模式）**：内置 PGlite（WASM 版 PostgreSQL 19）宿主，开发阶段不需要任何数据库服务；数据落在工作区的 `pglite-data/`，版本锁定、带数据目录锁。
- **`db` 子命令**：`install`、`status`、`migrate`、`serve`（常驻供 GUI 工具连接）、`query`（默认只读）、`catalog`（按风格/审美轴/温度检索）、`rebuild`（从工作区重建数据库）、`reset --yes`。
- **版本化迁移**：`storage/sql/0001_standalone_core.sql`（单机替身表，带防误用守卫）与 `0002_wardrobe_intel.sql`（扩展 schema，两种模式共用）。
- **`LocalItems`**：Wardrowbe 物品登记的本地替身，与 `WardrowbeClient` 同一调用面，导入状态机在两种模式下共用。
- **`PGLITE_PORT` 附着**：命令可以连接正在运行的 `db serve`，而不是再起一个宿主。
- 入库示例 `examples/demo_pglite.py`。
- 文档：开发指南（06）、验证记录（07）、文档索引；CONTRIBUTING、SECURITY；GitHub Actions CI（ubuntu + windows）。

### 变更

- 目录改为 `src/` 布局：`wardrobe_intel/` 移到 `src/wardrobe_intel/`，存储层独立为 `storage/` 子包，原 `cli.py` 拆为 `workflow.py`（用例）与 `cli.py`（解析与分发）。
- `psycopg` 成为核心依赖（默认后端需要）；连接统一 autocommit + 短事务，以适配 PGlite 的单事务限制。
- `WardrowbeClient.preflight()` 在接口文档缺少路径或字段形状不对时，抛出“契约不符”的 `ValueError`，而不是裸 `KeyError`。
- `TEST_REPORT.md` 由持续追加的 `docs/07-verification-log.md` 取代。
- 代码统一经 `ruff` 格式化；新增 `ruff` 配置与 `uv.lock`。

### 许可证

- 仓库公开，但**保留所有权利**，暂不授予任何使用许可：作者计划将来以服务形式提供，最终许可证另行公布。起步包阶段拟定的 Apache-2.0 不采用。

### 安全

- Pillow 最低版本提升到 13：此前解析到的 12.3.0 有 15 条已知漏洞公告（`pip-audit`），而本项目要解析用户拍摄的照片。升级后审计干净，测试不变。

### 修复

- 起步包中从未执行过的 SQL 首次在真实 PostgreSQL 上验证（外键级联、JSONB GIN 索引、`FOR UPDATE`、`catalog` 视图、`sql/queries.sql`）。

## [0.1.0] - 2026-12-17

起步包（以 `wardrobe-intelligence-v0.1.0.zip` 形式交付，未入库 Git）。

### 新增

- Pydantic 数据约束、OpenAI 兼容视觉客户端与提示词、确定性规则（温度/季节/洗护/收纳）。
- 本地工作区：照片分组、去 EXIF、SHA-256 去重、状态机、CSV 导出。
- Wardrowbe REST 适配器（批量上传、PATCH、附图）与原生字段投影。
- PostgreSQL 扩展 schema（档案、修订历史、catalog 视图）与 `ProfileStore`。
- 穿搭排序原型 `outfit.py`；架构、数据字典、接入、路线图、参考资料五份文档。
