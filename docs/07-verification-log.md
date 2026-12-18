# 07 | 验证记录

只记录**实际运行过**的验证：日期、环境、命令、结果，以及没有验证的部分。文档里凡是写“已验证”，都应能在这里找到对应条目。

## 2026-12-18 · 整理为开源项目 + 嵌入式数据库（PGlite）

### 环境

| 项 | 版本 |
|---|---|
| 操作系统 | Windows 10.0.26300 x64，Git Bash 终端 |
| Python | 3.12.10（项目环境，uv 0.6.8 创建）；另用 3.11.4 复跑了一遍 |
| Node.js / npm | 24.13.0 / 10.5.0 |
| 嵌入式数据库 | PGlite 0.6.3（`PostgreSQL 19.0`，WASM）+ pglite-socket 0.3.4 |
| 主要依赖 | psycopg 3.3.10、pydantic 2.14.4、httpx 0.29.0、Pillow 13.0.0 |
| 工具 | pytest 9.2.0、ruff 0.17.8 |

### 命令与结果

| 命令 | 结果 |
|---|---|
| `ruff check src tests examples` | All checks passed |
| `ruff format --check src tests examples` | 39 个文件均已格式化 |
| `WI_REQUIRE_PGLITE=1 pytest`（Python 3.12.10） | **116 passed**，71 秒 |
| `WI_REQUIRE_PGLITE=1 pytest`（Python 3.11.4） | **116 passed**，73 秒 |
| `pytest --collect-only -m pglite` | 40 个用例标记为 `pglite`（在真实 PostgreSQL 上执行），其余 76 个不依赖数据库 |
| `python examples/demo.py --workspace <临时目录>` | 退出码 0；6 个合成档案全部批准，输出穿搭排序 |
| `python examples/demo_pglite.py --workspace <临时目录>` | 退出码 0；6 件全部 `synced`，`items=6 profiles=6 revisions=6`；检索“18°C / 老钱风 ≥ 70 / 成熟 ≥ 60 / 质感 ≥ 75”命中 米白针织衫、炭灰西裤 |
| `wardrobe-intel db install`（先删掉 `node_modules`） | 退出码 0，2.7 秒；未安装时 `db status` 给出明确提示 |
| `wardrobe-intel db status` | 冷启动 4.4 秒，热启动 1.55 秒；两次之间 owner 不变（数据确实落盘） |
| `wardrobe-intel db query "create table …"` | 被只读事务拒绝：`cannot execute CREATE TABLE in a read-only transaction` |
| `uv build` | wheel 含 `storage/sql/*.sql`、`pglite_host/host.mjs`、`package.json`、`package-lock.json`、`vision_prompt.txt` 等；sdist 含 tests/docs/examples，不含 `node_modules` |
| `npm audit --omit=dev`（官方源） | found 0 vulnerabilities |
| `pip-audit`（运行时依赖） | No known vulnerabilities（见下方“升级 Pillow”） |
| 对将要提交的 78 个文件做密钥 / 本机路径 / 个人信息扫描 | 无命中 |
| 文档内 39 处相对链接（16 个 Markdown 文件） | 全部可解析 |

`WI_REQUIRE_PGLITE=1` 表示“宿主起不来就失败，而不是跳过”，所以 116 个全部真实执行。

### 存储层：原起步包里“从未真实执行过”的 SQL

以下都在 PGlite（PostgreSQL 19）上由自动化测试执行，对应 `tests/storage/`：

- 扩展 schema 原样应用：外键 `REFERENCES public.clothing_items(id) ON DELETE CASCADE`、`source_key`/`profile_hash` 正则约束、JSONB GIN 索引、`catalog` 视图。
- `ProfileStore.save()` 的幂等重放与冲突拒绝；`revise()` 的比较并交换、修订历史、重放；删除原生行后级联删除档案与历史。
- `SELECT … FOR UPDATE OF p`、事务回滚、迁移整体回滚。
- `sql/queries.sql` 的 4 条参考查询按原文（把 `:'owner'` 换成绑定参数）执行；`db catalog` 与之等价。
- 归属隔离：另一个 owner 的 `ProfileStore` 读不到任何行。

### 跨进程：`db serve` 与附着（手动，两个进程）

1. 进程 A `db serve --port 54329`：端口就绪；`.host.lock` 记录 `{"pid": <A>, "port": 54329}`。
2. 进程 B 不带 `PGLITE_PORT` → 拒绝：`PGlite data directory is already in use by process <A> on port 54329 … set PGLITE_PORT to attach to it`，退出码 1。
3. 进程 B 带 `PGLITE_PORT=54329` → 附着成功：`db query`、`db catalog` 正常；`db query --write` 归档一件后读回 `available=5 / total=6`。
4. 独立的 psycopg 连接（模拟 GUI 工具）读到 6 行。
5. 强行终止进程 A：端口约 1 秒内关闭，**没有残留的宿主进程**（宿主在管道关闭后自行退出）；`.host.lock` 残留为陈旧锁。
6. 下一条命令自动识别陈旧锁并接管，数据完好（6 条档案），结束后锁文件清除。

### 与原起步包的等价性核对

格式化工具重排了全部代码，因此做了逐函数的 AST 比对（去掉文档字符串后比较 `ast.dump`）：

- 未改动的 6 个模块（`models`、`vision`、`rules`、`staging`、`wardrowbe`、`outfit`）共 63 个语法单元，**56 个完全相同**。
- 有意改动 2 处：`WardrowbeClient.preflight`（接口文档缺路径时抛“契约不符”的 `ValueError`，原来是裸 `KeyError`）；`outfit.rank`（`[None] + xs` 改为等价的 `[None, *xs]`）。
- 其余 5 处差异只是 import 的拆分与排序。

### 验证过程中发现并修复的问题

都是跑起来才暴露的，按发现顺序：

1. **迁移守卫在空库上直接报错。** `'public.clothing_items'::regclass` 在表不存在时于规划期报错，`AND` 短路不起作用。改用 `obj_description(to_regclass(…), 'pg_class')`。
2. **`PgliteHost` 里一个方法与 `running` 属性重名**（后者覆盖前者），删除多余的方法。
3. **检索 SQL 里的 JSON 路径写进了 f-string**，花括号被当成插值表达式，运行时会 `NameError`。改为普通字符串拼接。
4. **`DuplicatePreparedStatement`**：PGlite 的 socket 层把所有客户端复用到同一后端会话，psycopg 默认第 5 次执行自动 PREPARE，换连接后撞名。新增 `connect_pglite()` 关闭自动预编译。
5. **错误路径自身崩溃**：日志缓冲是 `deque`，不能切片；只在宿主启动失败时触发，掩盖了真实错误。
6. **`db reset` 后 `create()` 误报冲突**：重置后 owner 变了，按“owner + key”推导的 id 与工作区记录的不一致。改为以唯一约束 `(user_id, upload_key)` 作为幂等依据。
7. **`preflight` 的裸 `KeyError`** 被命令行报成“缺少环境变量”，见上。
8. **Pillow 12.3.0 有 15 条已知漏洞公告**（pip-audit；全部在 13.0.0 修复）。本项目要解析用户拍的照片，于是把约束从 `>=11,<13` 改为 `>=13,<14`，重新锁定后审计干净，全量测试仍通过。

另外有 12 个失败是测试断言本身写错（排序顺序、webp 本就受支持、重新批准本就允许等），已逐条核对后修正，没有为了过测试而改产品行为。

### 升级 Pillow

| | 之前 | 之后 |
|---|---|---|
| 约束 | `Pillow>=11,<13` | `Pillow>=13,<14` |
| 解析到 | 12.3.0 | 13.0.0（`requires_python >= 3.11`，与项目一致） |
| pip-audit | 15 条公告 | No known vulnerabilities |
| 全量测试 | 116 passed | 116 passed |

### 尚未验证

- 真实视觉模型的输出（多图、洗标 OCR、JSON 合规性）——视觉接口只有 mock 测试。
- 真实 Wardrowbe 实例：上传、PATCH、附图、`upload_keys` 幂等。
- **真实 PostgreSQL 服务**上的迁移、`wi_importer` 权限、并发修订（嵌入式数据库是单连接，验证不了并发）。
- 接入模式下的迁移执行路径（`db migrate --url`）与“单机模式 → 接入模式”的 `db rebuild` 迁移演练。
- macOS：CI 矩阵只有 ubuntu 和 windows（Linux 已由 CI 覆盖，见下方“GitHub 仓库与首次 CI”），macOS 没有跑过。
- 手机采集界面、Web 审核页面（未开始）。

## 2026-12-18 · GitHub 仓库与首次 CI

### 仓库

- 公开仓库 `CheeseMac/wardrobe-intelligence`，默认分支 `main`，初始提交 `55ff627`（78 个文件）。
- 许可证：公开但**保留所有权利**，未授予使用许可（元数据 `LicenseRef-Proprietary`）；作者计划将来以服务形式提供。GitHub 识别为 “Other”。
- 描述与 topics（wardrobe、outfit-recommendation、vision-language-model、postgresql、pglite、clothing）已设置；已开启私有漏洞报告（SECURITY.md 指向的渠道）。
- 发布前关卡：Python 3.12.10 与 3.13.2 上各 **116 个测试通过**；`ruff check`、`ruff format --check` 全绿；78 个待发布文件的密钥 / 本机路径 / 个人信息扫描 0 命中；39 处相对链接全部可解析。

### CI

`.github/workflows/ci.yml`：`ubuntu-latest` 与 `windows-latest` × Python 3.11 / 3.12 / 3.13 共 6 个测试任务（含 PGlite 真进程集成测试，`WI_REQUIRE_PGLITE=1` 保证宿主缺失时失败而不是跳过），外加一个依赖审计任务（`pip-audit` + `npm audit`，允许失败、不阻塞合并）。

| 运行 | 触发 | 结果 |
|---|---|---|
| [50231437459](https://github.com/CheeseMac/wardrobe-intelligence/actions/runs/50231437459) | 初始提交 `55ff627` | 7/7 通过，约 1 分 41 秒；带一条 Node.js 20 弃用提示（Action 版本基于 node20） |
| [50233424482](https://github.com/CheeseMac/wardrobe-intelligence/actions/runs/50233424482) | `fe2ecd4` 升级 Action：checkout / setup-node / setup-python 到 v7，setup-uv 无浮动大版本标签故钉到 v10.4.2 的提交 | 7/7 通过，约 1 分 52 秒；弃用提示消失 |

### 推送过程中的网络

本机全局 git 代理指向 `127.0.0.1:7890`。代理软件未启动时，`github.com` 直连会被间歇性重置（同期 `api.github.com` 可通、普通网络正常），首个提交恰好赶上可用窗口推送成功，第二个提交等待无果后由用户启动代理完成推送（`55ff627..fe2ecd4`）。这一环境问题与代码无关，记录在此以免重复排查。

### 仍未验证
- macOS：CI 矩阵只有 ubuntu 与 windows，macOS 没有跑过。
- 上面“尚未验证”一节列出的接入模式与真实模型相关项目（不变）。

## 2026-12-17 · 起步包（v0.1.0，整理前的记录）

- Python 3.13.5；`python -m pytest -q`：12 passed in 0.31s。
- 离线演示生成 6 个合成档案及搭配候选；CLI 的 status、export CSV、sync dry-run 退出码 0。
- HTTPX mock 覆盖视觉与 Wardrowbe REST；fake store/API 覆盖初始入库中断和恢复。
- **未验证**：真实模型输出、真实 Wardrowbe HTTP、PostgreSQL schema/权限/事务（当时未安装 psycopg，未运行任何真实数据库）、真实设备/手机。
- 样例数据和排名仅为合成演示，不代表识别准确率或时尚评分基准。
