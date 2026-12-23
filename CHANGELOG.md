# 变更日志

格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循语义化版本。

## [0.4.2] - Unreleased

为单用户公网部署做准备：用户名密码登录、反向代理路径前缀、生产 WSGI 服务器。

### 新增

- **单用户登录**：`wardrobe-intel web-user set <用户名>` 把用户名和密码哈希（Werkzeug scrypt，随机盐）写入 `<workspace>/web-auth.json`（权限 0600，不保存明文）；`web-user status` / `web-user clear` 查看与移除。设置后登录页显示用户名 + 密码；访问令牌仍可作为备用登录方式（脚本、私有网络）。文件每次登录时重读，改密码无需重启。
- **反向代理路径前缀**：支持 `X-Forwarded-Prefix`（如挂在 `https://example.com/wardrobe/`），页面链接、静态资源、媒体地址和登录后的跳转都带前缀；`next` 跳转只允许本应用前缀内的路径；会话 cookie 改名为 `wardrobe_session`，避免与同源其他应用冲突；`WEB_COOKIE_SECURE=1` 让会话 cookie 只走 HTTPS。
- **未生成草稿的审核页**：已采集但分析未成功（或尚未运行）的衣物不再返回 404，而是显示照片、失败原因与“重新分析”按钮（`POST /review/<key>/analyze`）。
- **生产 WSGI 服务器**：`wardrobe-intel web` 改用 Waitress（`WEB_THREADS`，默认 4 线程），不再使用 Flask 开发服务器。
- **视觉模型未配置的明确报错**：任务错误显示“视觉模型未配置：需要环境变量 AI_BASE_URL 与 AI_VISION_MODEL…”而不是 `'AI_BASE_URL'`。

### 变更

- 版本 0.4.2；新增运行时依赖 `waitress`。

## [0.4.1] - Unreleased

稳定性修复，为真实衣物录入做准备。

### 修复

- **Web 批准后可以直接入库**：审核页支持单件“同步入库”和“同步已批准 N 件”；同步是幂等的，重复点击安全。
- **相对工作区路径的媒体 404**：工作区路径在应用启动时解析为绝对路径。
- **已批准/已入库档案受状态机保护**：草稿页对它们只读，保存会被拒绝；修改必须走“新版本”流程。
- **审核页只列出待处理物品**（待批准、待同步、新版本待审），已入库的回到衣橱页。
- **补拍/重新分析不再 404**：新版本尚未生成时显示证据上传与重新分析入口，并在任务完成后提示刷新。
- **保存不再清掉模型数据**：未修改的颜色保留 HEX、未修改的审美轴保留模型值与证据/置信度；风格的连续亲和度（0–100）不再被五档校验拒绝；模型的连续审美值通过“保留模型原值”显式保存。
- **批量上传部分失败**：损坏的照片单独报错，成功的照常入队；中断后遗留的已 stage 物品在审核页自动补入队。
- **恢复隔离**：恢复只写入目标目录的新数据库，忽略 `PGLITE_DATA_DIR`/`PGLITE_PORT`。
- **备份包含分析队列**：未完成的任务随包恢复（运行中的任务按重启规则回到待处理）。
- **Web 写保护**：所有写表单要求 CSRF 令牌，单次请求上限 64 MB（超限返回 413）。
- **私有工作区不会被提交**：默认工作区改为 `.wardrobe`，并忽略 `wardrobe/`、`*-wardrobe/`、`backups/`、`*-backup-*.zip`。

### 变更

- 版本 0.4.1；`--workspace` 默认值从 `workspace` 改为 `.wardrobe`。

## [0.4.0] - Unreleased

从“能跑的骨架”到可以实际使用的本地智能衣橱 MVP。

### 新增

- **本地 Web 应用**：`wardrobe-intel web`，令牌登录、手机优先的响应式页面——采集（单件多图 / 相册批量）、待审列表、图片与字段并排审核（审美滑杆固定 5 档 + “不确定”）、衣橱筛选、详情与修订历史、任务面板、完整导出。
- **持久化分析队列**：SQLite 存任务，逐件状态、最多 3 次重试、失败原因保留、进程重启后自动恢复；单进程单 worker，与 PGlite 的单写者一致。
- **补拍证据与新版本**：背面/细节/成分标/洗标可后补；重新分析只写 `profile.next.json`，批准后才作为新修订入库（比较并交换，保留历史），已批准快照不受影响。
- **备份与恢复**：`backup` / `restore` 覆盖身份、照片、草稿、批准快照、物品状态与**全部修订历史**；恢复只允许到空目录，拒绝跨模式与不安全路径。
- CLI 新增 `web`、`backup`、`restore`、`evidence`、`reanalyze`、`approve-next`。
- 视觉客户端记录供应商返回的 `usage`（token，若供应商返回费用也一并保留）。

### 修复

- `migrate`：预览不再写入任何状态；上传成功但扩展档案缺失时继续补写，而不是误判为已迁移；档案与批准快照不一致时拒绝。
- 重建：物品只重建回它同步时的后端（按 `target` 与本地 id 校验），不再把远端 id 当成单机 id。
- 宿主锁：先写内容再原子链接，避免读到空锁文件误判为陈旧锁。

### 变更

- 版本 0.4.0；Flask 成为运行时依赖。

### 未验收

- 真实视觉模型与真实衣物的识别质量：接口与配置已就绪，本次交付没有模型凭据与真实衣物样本，未做验收。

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
