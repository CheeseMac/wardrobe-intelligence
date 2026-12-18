# 03 | 存储、Wardrowbe 接入、部署与数据维护

本文分两部分：先讲两种模式共用的存储层和嵌入式数据库（单机模式），再讲接入 Wardrowbe（接入模式）的契约、部署、权限与备份。两种模式的取舍见[架构设计](01-architecture.md#运行模式与存储后端)。

## 一、存储层总览

| 组成 | 位置 | 说明 |
|---|---|---|
| 迁移文件 | `src/wardrobe_intel/storage/sql/` | `0001` 单机替身表（仅单机模式）；`0002` 扩展 schema（两种模式共用） |
| 迁移执行器 | `storage/migrations.py` | 按版本顺序、整体一个事务应用，记录在 `wardrobe_intel.schema_migrations` |
| 档案存储 | `storage/profile_store.py` | `ProfileStore`：归属校验、幂等写入、CAS 修订、检索 |
| 物品登记 | `storage/standalone.py` / `wardrowbe.py` | 单机替身 `LocalItems` / 原生 `WardrowbeClient`，调用面相同 |
| 连接入口 | `storage/__init__.py` | `connect(config)`：按后端启动/附着宿主或直连 PostgreSQL，产出 autocommit 连接 |
| 工作区身份 | `storage/identity.py` | 单机 owner 与 workspace id、数据库归属绑定；删除前的归属校验 |
| 组装根 | `session.py` | `open_session(config, workspace=…)`：一次打开“连接 + 物品登记 + 档案存储” |

**连接约定（两种模式一致）。** 连接一律 autocommit；写操作放在显式的短事务里（`with db.transaction()`），事务结束连接即回到空闲状态。原因是 PGlite 同一时刻只允许一个事务：一个连接挂着事务，其他连接就只能等待。

**不隐式迁移。** 单机模式下打开数据库时自动应用待执行的迁移（数据库完全属于本工具）。接入模式从不自动迁移——那需要 DDL 权限，而导入用的账号应当只有读写权限；有未应用的迁移时会报错并提示用管理员连接串执行 `db migrate`。

## 二、嵌入式数据库（单机模式）

### 它是什么
[PGlite](https://github.com/electric-sql/pglite) 是编译成 WebAssembly 的 PostgreSQL（当前锁定 0.6.3，报 `PostgreSQL 19.0`）。仓库自带一个很小的 Node.js 宿主 `src/wardrobe_intel/pglite_host/host.mjs`，把一个 PGlite 实例放在回环地址的 TCP 端口上，用 PostgreSQL 线协议提供服务。于是 Python 这边用普通的 psycopg 连接，和生产环境没有任何差别。

- **数据目录**：默认 `<workspace>/pglite-data/`，可用 `PGLITE_DATA_DIR` 覆盖。就是一个标准的 PostgreSQL 数据目录（`PG_VERSION`、`base/`……）。
- **端口**：默认每次命令让操作系统分配空闲端口（`PGLITE_PORT=0`），命令结束宿主随即退出。
- **凭据**：固定 `postgres / postgres`，只监听 `127.0.0.1`，连接串形如 `postgresql://postgres:postgres@127.0.0.1:<端口>/postgres?sslmode=disable`。
- **启停**：Python 侧关闭宿主的 stdin 即请求优雅关闭（宿主关闭数据库后退出）；父进程意外终止时管道关闭，宿主同样自行退出，不会留下孤儿进程。
- **依赖安装**：`wardrobe-intel db install` 在宿主目录执行 `npm ci`，版本由 `package.json` / `package-lock.json` 锁定；`node_modules/` 不入库。

### 让数据库常驻，用 GUI 工具看
```bash
wardrobe-intel db serve            # 默认 127.0.0.1:54329，Ctrl+C 停止
```
DBeaver、DataGrip、pgAdmin、psql 都能直接连（主机 `127.0.0.1`，端口 `54329`，库/用户/密码均为 `postgres`，关闭 SSL）。常驻期间其它命令需要显式附着：

```bash
PGLITE_PORT=54329 wardrobe-intel sync --apply       # 附着到常驻的宿主，而不是再起一个
```

没有设置 `PGLITE_PORT` 时，命令会尝试自己启动一个宿主，因数据目录被占用而拒绝，并提示该怎么做。这是刻意的保护：同一数据目录同一时间只能被一个进程打开（数据目录里的 `.host.lock` 记录持有进程与端口）。

### 身份、归属与重建
工作区里有两样东西决定“数据库属于谁”：

- `<workspace>/workspace.json`：workspace id 与单机 owner。它随工作区保存，**`db reset` 不会删它**，所以重建后 owner 和 item id 不变，已入库衣物仍可修订。
- `<data-dir>.wardrobe-intelligence.json`：数据目录旁边的归属绑定，记录它属于哪个 workspace。

```
衣物录入（sync）→ 写 workspace.json + 绑定文件
db reset        → 校验绑定与工作区一致，删除数据目录与绑定；身份保留
db rebuild      → 用保留的 owner 重建物品行与档案（修订历史不重建）
```

工作区里的 `approved.json` 是事实来源，数据库可以随时重建：

```bash
wardrobe-intel db status            # 有“linked item(s) have no profile”说明库落后于工作区
wardrobe-intel db rebuild           # 按工作区重建：单机模式重建替身行并重放投影；接入模式只重存扩展档案
wardrobe-intel db reset --yes       # 删除本工作区的嵌入式数据库；工作区文件与身份不动
```

`reset` 只在显式 `--yes` 时执行，并且要同时满足：工作区已初始化（有 `workspace.json`）、数据目录旁有匹配的绑定文件、目录确实是 PGlite 数据目录（`PG_VERSION` 与 `base/`）。任何一条不满足都拒绝删除。删除后会明示**无法恢复**的内容：修订历史、原生物品状态（归档/待洗/收藏）、通过 SQL 或 `db query --write` 直改的数据。重建出来的档案都是修订 1。

### 从单机迁移到接入模式（`migrate`）
单机的 item id 在上游没有意义，所以迁移按“重新上传 + 保留批准档案”的方式做：

```bash
# 预览：哪些物品会重新上传、哪些已经在上游、哪些还没批准
DB_BACKEND=postgres wardrobe-intel migrate
# 执行（可指定前缀；中断后重跑会继续）
DB_BACKEND=postgres wardrobe-intel migrate --apply
```

- 每个物品用原来的幂等键（原始主图 SHA-256）上传，保留 `approved.json`、照片与修订记录；失败按物品报告，不影响其它物品。
- 迁移前把状态复制为 `state.before-migrate.json`；写入 `target=postgres`，重跑时跳过。
- 已在上游存在（记录的 id 可读且属于自己）的物品只标记，不重复上传。
- **不删除**单机数据库与工作区文件；确认无误后可以自行 `db reset`。
- 这条路径目前只有 fake 级测试（`tests/test_workflow.py`），**尚未与真实 Wardrowbe 实例联调**。

> 与 `db migrate` 的区别：`db migrate` 应用数据库 schema 迁移；`migrate` 搬物品数据。

### 备份与迁移到真实数据库
- **备份**：停掉常驻宿主后复制整个 `pglite-data/` 目录即可（标准 PostgreSQL 数据目录）。连同 `workspace/` 一起备份。
- **迁移到 Wardrowbe / 真实 PostgreSQL**：工作区是事实来源，所以路径是“部署好接入模式 → `DB_BACKEND=postgres wardrobe-intel db rebuild`”。单机模式的 item_id 在接入模式里没有对应的原生衣物，`rebuild` 会对找不到的原生 item 报错并跳过；此时应把这些衣物当作新导入（新工作区或清除 `state.json` 里的 `item_id` / `phase` 后重新 `sync`）。这条迁移路径**尚未实际演练**，列入[路线图](04-roadmap-and-tests.md)。

### 限制
| 限制 | 表现 | 本项目的应对 |
|---|---|---|
| 单连接数据库 | 一个连接开着事务时，其他连接等待直到超时 | 连接 autocommit + 短事务，绝不在事务里做网络调用 |
| 所有客户端复用同一后端会话 | psycopg 默认第 5 次执行同一语句会自动 PREPARE，换一个连接再 PREPARE 同名语句会报 `DuplicatePreparedStatement` | `connect_pglite()` 关闭自动预编译（`prepare_threshold=None`） |
| 单进程打开数据目录 | 第二个进程可能损坏数据 | 数据目录锁文件；`db serve` 与附着机制 |
| 不支持语句取消 | Ctrl+C / 语句超时对正在执行的语句无效 | 语句都很短；`db query` 在只读事务里执行 |
| 不适合并发服务 | 没有多用户、没有真正的并行 | 只作开发与单机数据库；服务化时换真实 PostgreSQL |
| 版本差异 | 内置 PostgreSQL 19，生产实例可能是 15–17 | 只用两者都支持的通用特性；接入前在目标版本上跑迁移 |

## 三、接入模式：Wardrowbe 上游契约（源码研究，未实际联调）

参考日期 2026-12-17，查阅上游 GitHub main 的页面快照。页面缓存、分支变化和你的实际部署版本都可能不同；不能把 main 当发布版锁定值。先运行 `git rev-parse HEAD`、记下镜像版本和 OpenAPI 快照，固定在你的集成文档。

已查阅原生接口：
| 方法 | 路径 | 用途 |
|---|---|---|
| GET | /api/v1/users/me | 确认当前认证用户 UUID |
| POST | /api/v1/items/bulk | multipart images、skip_ai、可选逐文件 upload_keys（本包要求） |
| GET | /api/v1/items/{item_id} | 所有权和状态检查 |
| PATCH | /api/v1/items/{item_id} | ItemUpdate：名称、类型、颜色、标签等 |
| POST | /api/v1/items/{item_id}/images | 原生追加图片；实际版本检查字段 `image` |
| POST | /api/v1/items/bulk/analyze | 上游已有异步分析，不在本流程自动触发 |

上游 schema 具有 `ItemTags`，包含 material、pattern、style、season、formality、fit、size、care_instructions 等已知字段。未知自定义 JSON 键可能被 schema 丢弃；部分 tag 还有镜像列。因此不要直接对 `clothing_items.tags` 做 SQL JSON 合并，也不要绕开原生服务写主表。本包只写自己的 schema，通过 PATCH 投影受支持字段。

Native type、style、color、formality 的规范词表随版本可能变化。`native_mapping.json` 是映射候选，不是已验证全量上游枚举。首件用已知 `sweater`/`shirt` 等类型 smoke test，若不兼容在批准前修改映射或 `review.native_type`。完整自定义字段始终保留在扩展表，原生投影不应损坏客观事实。修订与原生 UI 的双向冲突解决需要 P1 实现。

2026-12-18 复核上游 `backend/app/models/item.py` 与 `user.py`：`clothing_items` 含 `id`、`user_id`、`upload_key`（逐文件幂等令牌，按用户唯一）、`type`（必填）、`subtype`、`tags`（JSONB）及镜像列、`status`、`needs_wash`、`is_archived`、`name`、`brand`、时间戳等；`users` 含 `id`、`email`（唯一、非空）、`display_name` 等。单机替身表的列名即据此对齐，长度与其余列从略。

## 四、接入模式：部署步骤

1. 在测试机器自行克隆上游。README 提供 Docker Compose 的示例：
   ```
   git clone https://github.com/Anyesh/wardrowbe.git
   cd wardrowbe
   cp .env.example .env
   # 按所选 release 的 README 配置认证、AI、SECRET_KEY 等
   docker compose pull
   docker compose up -d
   docker compose exec backend alembic upgrade head
   ```
   以实际仓库/固定 release 为准；不要使用无密码开发模式暴露在公网。先建立自己测试账号。
2. 通过你的实例官方认证方式获得用于 REST API 的授权 bearer token，以及 `/api/v1/users/me` 返回的 UUID。token 只放本机 `.env`，不提交 Git、不贴到聊天或日志。
3. 用数据库管理员在**同一个 Wardrowbe PostgreSQL 数据库**中应用扩展 schema。推荐先做数据库和上传照片卷备份。服务名可能不同，先 `docker compose ps`。在本项目目录执行（连接串为管理员凭据，只出现在本机，不要写进文档；此时 `.env` 通常还是默认的单机模式，所以要显式指定后端）：
   ```
   wardrobe-intel --db-backend postgres db migrate --url "<管理员 DSN>"
   ```
   执行器会先确认 `public.clothing_items` 与 `public.users` 存在（不是 Wardrowbe 数据库就拒绝），再应用 `0002` 并记录到 `schema_migrations`。若数据库只在 Docker 私网，可通过 `docker compose exec -T postgres ... < src/wardrobe_intel/storage/sql/0002_wardrobe_intel.sql` 执行（以实际 service、用户名为准；这种方式不写迁移记录，之后需手工补一条 `version=2`），或通过仅本机绑定 / SSH tunnel 连接。不需要开放 5432 公网。
4. 为本工具建立专门的数据库登录 role，凭据在安全位置保存。以下权限是示意，需由管理员按实例验证（`wi_importer` 为预先创建的专用 role；密码用安全管理流程设置，勿明文写文件）：
   ```
   GRANT USAGE ON SCHEMA public, wardrobe_intel TO wi_importer;
   GRANT SELECT (id) ON public.users TO wi_importer;
   GRANT SELECT (id,user_id) ON public.clothing_items TO wi_importer;
   GRANT SELECT,INSERT,UPDATE ON wardrobe_intel.profiles TO wi_importer;
   GRANT SELECT,INSERT ON wardrobe_intel.profile_revisions TO wi_importer;
   GRANT SELECT ON wardrobe_intel.schema_migrations TO wi_importer;
   GRANT SELECT ON wardrobe_intel.catalog TO wi_importer;
   ```
   `catalog` view 的权限需要审查：它包含所有 owner 数据，MVP 仅可信单用户管理员使用。多用户服务需 RLS/按认证用户限定的视图或服务层，不给前端共享 DB 登录。不要给 importer 原生表写权限、超级用户权限或 DDL 权限。
5. 将 `.env` 中 `DB_BACKEND` 设为 `postgres`；`WARDROWBE_BASE_URL` 指向 backend API 根（不是网页 `/api/v1` 后缀）；`WARDROWBE_TOKEN`、`WARDROWBE_USER_ID`、`DATABASE_URL` 使用测试账号及同库 DSN。Psycopg DSN 是 `postgresql://...`，不是 SQLAlchemy `postgresql+asyncpg://...`。非 loopback Wardrowbe URL 需 HTTPS。`.env.example` 不会自动生成密码或获取 token。
6. 单件烟雾测试：`stage` → `analyze` → 审核 → `approve` → `sync`（dry run）→ `sync --apply`。检查原生列表/图片、metadata、扩展 catalog 和 history。测试重复提交同件，不应增加新行。再放大到 10、50 件。
7. 在 `/openapi.json` 可用的测试环境执行 preflight：验证 bulk multipart 属性有 `upload_keys` 与 `skip_ai`、单项 GET/PATCH。生产关闭 schema 时，手动核对并记录契约后方可 `--trust-api-contract`；绝不要仅为了通过而关闭检查。对比 DB `clothing_items` 是否有 `id,user_id,is_archived,needs_wash,name,type`。
8. 实际模型验证：检查 provider 是否支持多图，AI 响应是纯 JSON，对清晰标签逐字人工对比，失败不导入。为批量制定 API 预算、配额和上传计划。若想纯本地，使用 localhost 上的合适视觉模型；模型体积和显存由你实际选型。

## 五、持久化与原生同步的语义

- 初始入库：先原生 id，再扩展 snapshot（事务内 initial revision），最后 PATCH 已审核投影。已有数据不会被 AI 自动打标覆盖，因为上传显式 `skip_ai=true`。后续用户在原生 UI 触发重分析仍可能更改原生标签；扩展独立 schema 不被上游 worker 直接操作。
- 扩展数据库是审核后丰富属性的权威来源；原生表是图片、生命周期、穿洗状态的权威来源。重命名或公共字段变动的对账在 P1 设计，不是双向同步成品。
- 上传同一 source_key 可重复提交；若部署版本不支持 upload_keys 就不能保证 API 层幂等。本工具 preflight 默认失败关闭（接口文档缺少路径或字段形状不对时，同样按“契约不符”拒绝，而不是抛出内部错误）。
- pHash 疑似重复不是同件实物的绝对证明。不要自动 merge；人工核对后 link 原生 UUID。
- `save()` 只允许新行或相同 hash 的重放，冲突阻止。`revise()` 对上一版 hash 做 CAS，写新 JSONB 和历史同一个 DB 事务。修订不 PATCH 原生，避免无声覆盖用户在原生 UI 的修改。照片清单不允许直接篡改；后续增加证据图需正式的 add-evidence 流程。
- `link` 只绑定已审核档案，且 API/DB 所有权相符。默认不 PATCH 已有衣物，避免覆盖已维护数据；显式指定 `--patch-existing` 单件才修改。
- `catalog` 不将 AI 猜测作为真值。SQL 查询应筛掉 null、归档和待洗（看需求）；用 `source` / review flag 区分已确认数据。
- 单机模式没有 Wardrowbe API：`attach`（上传证据图）会被拒绝，证据图留在工作区；`--resume-native`、`--patch-existing` 等对账参数照常可用，但作用对象是本地替身行。

## 六、失败恢复和备份
| 症状 | 行动 |
|---|---|
| `Node.js was not found` / `Node.js >= 18 is required` | 安装 Node.js 18+ 并确保 `node` 在 PATH 上 |
| `PGlite host dependencies are missing` | 执行 `wardrobe-intel db install` |
| `PGlite data directory is already in use by process N` | 已有 `db serve` 或另一条命令占着数据目录：等待它结束，或按提示设置 `PGLITE_PORT` 附着 |
| `listen EADDRINUSE` | 指定的 `PGLITE_PORT` 被占用：换端口或不指定 |
| `db status` 提示 `linked item(s) have no profile` | 数据库落后于工作区（例如重置过）：`db rebuild` |
| `this workspace was never initialised` | 工作区没有 `workspace.json`：先 `db status` 绑定已有数据库，或直接开始 `sync` |
| `bound to another workspace` | 数据目录属于别的工作区：换 `PGLITE_DATA_DIR`，或在它自己的工作区里操作 |
| `database already belongs to owner …` | 工作区身份与数据库 owner 不一致：`db reset` 后 `db rebuild` 采用工作区身份 |
| `N extension migration(s) pending`（接入模式） | 管理员执行 `wardrobe-intel --db-backend postgres db migrate --url ...` |
| `this database is not a Wardrowbe database` | 连错了库，或该用单机模式（`DB_BACKEND=pglite`） |
| JWT 401/403 | 更新本人合法 token，校验 owner；不重试到账号被限 |
| provider 429 / quota | 检查配额和 Retry-After；本 MVP 手动重试 |
| 无效 JSON | 检查私有日志/换模型/修 prompt；未批准不会同步 |
| 409/pHash duplicate | 检查是否同一件实物；显式 link 或重新拍照 |
| 原生上传响应中断 | 同 source_key 重放；服务端必须支持 upload_keys |
| DB 保存失败 | 原生 UUID 已记录，修复 DB 后续写或 `db rebuild`；不自动删除原生记录 |
| native_patch_pending | 检查原生状态；必要时 `--resume-native` 或手工 reconcile |
| 附图请求结果不明 | 检查原生图；`resolve-attachment` 后再试 |
| revision conflict | 比较本地/DB history，人工合并后产生新修订，禁止覆盖 |
| .write-lock 残留 | 确认没有进程执行后人工移除锁；保留所有状态文件 |
| .host.lock 残留 | 持有进程已不在时下一次启动会自动清理；仍被拒绝说明进程还活着，不要手删 |

备份至少包括：数据库（单机模式是整个 `pglite-data/` 目录；接入模式是含 `wardrobe_intel` schema 的原生 PostgreSQL）、原生上传卷、workspace 及原始图片目录、模型/规则配置和版本锁。备份应加密、访问受限；测试恢复到独立数据库，并检查 native UUID 与扩展 FK 匹配。不要把真实照片和 `.env` 提交到公开 Git。物理删除需处理 workspace 原图及备份留存策略；删除原生衣物会级联删除扩展行和历史，归档更可逆。

## 七、本地 Web 服务与备份

- **Web 服务**：`wardrobe-intel web` 在一个进程里持有数据库宿主，页面直接读写同一个工作区；令牌登录、媒体路由白名单、默认只监听回环。详见[08 Web 应用](08-web-app.md)。Web 运行期间，其它命令用 `PGLITE_PORT=<启动输出里的端口>` 附着。
- **备份**：`wardrobe-intel backup <zip>` 打包身份、照片、草稿、批准快照、物品行、档案与全部修订历史；`restore <zip> --to <新目录>` 恢复到空目录（仅单机模式）。网页“导出”下载同一份包。跨模式（接入→单机）不恢复，改为重新 `migrate`/`sync`。

## 八、数据库读取
`sql/queries.sql` 给出检索、待复核、收纳和历史的参数化 SQL（psql 风格，`:'owner'` 替换为自己的 owner UUID）；`wardrobe-intel db catalog` 提供同样的检索条件，`db query` 可直接执行只读 SQL。这些查询已在嵌入式数据库上实际执行过（见测试 `test_sql_examples_execute`）。生产读取必须通过认证 owner 条件；未来独立 API 才暴露这些查询。
