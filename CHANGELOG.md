# 变更日志

格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循语义化版本。

## [0.3.0] - Unreleased

集中修复一轮评审指出的数据一致性与迁移问题。

### 修复

- **重置数据库后身份漂移（评审 P0-1）。** 重置会重建数据库并生成新的 owner，导致已入库衣物在修订时报 `owner mismatch`。现在 owner 与 workspace id 持久化在 `<workspace>/workspace.json`，重建时沿用原身份；数据库若已属于另一个 owner 会明确拒绝混用。
- **`db reset` 的识别依据太弱（评审 P0-4）。** 不再只看 `PG_VERSION`/`base/`：数据目录旁边必须有本项目的归属绑定文件（记录 workspace id），且必须与工作区身份一致才会删除；未初始化的工作区、别人的数据目录一律拒绝，并在删除前列出哪些内容无法通过 `db rebuild` 恢复。
- **单机 → 接入模式迁移缺失（评审 P0-2）。** 新增 `wardrobe-intel migrate`：预览/`--apply`、按原 `upload_keys` 幂等上传、保留批准快照与照片、迁移前备份 `state.before-migrate.json`、跳过已在上游的物品、中断后可继续。**未与真实 Wardrowbe 实例联调。**
- **跨字段不一致（评审 P1）。** 品类与穿搭位必须相容（牛仔裤不能是上衣位）；品类未知时穿搭位必须是未知，且不再推算温区、不进入搭配候选；证据中引用的照片角色必须是实际已上传的照片。
- 宿主进程锁改为“先写内容再原子链接”，避免读到空锁文件而误判为陈旧锁；释放时只删除自己的锁。

### 变更

- 工作区新增资产：`workspace.json`（身份）与 `<data-dir>.wardrobe-intelligence.json`（数据库归属）；二者随工作区一起备份。
- 只读命令（`db status`/`catalog`/`query`）不再在空库里创建 owner，身份只在 `sync`/`db rebuild` 时按工作区创建。
- 状态文件新增 `target` 字段（`pglite`/`postgres`），用于区分物品同步到了哪个后端；旧状态文件缺少该字段时按需补写。
- `db rebuild` 之后同样会补写 `target`。

### 破坏性变更

- 品类未知但穿搭位已知的旧草稿/档案现在无法通过校验：把 `slot` 改成 `unknown`（或把品类改对）后重新批准。这是有意为之——未知品类不应参与温区与搭配。

## [0.2.0] - Unreleased

把起步包整理成可以长期开发的项目，并用嵌入式数据库替换“需要先启动 PostgreSQL 服务”这一前提。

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
