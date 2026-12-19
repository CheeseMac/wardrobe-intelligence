# 06 | 开发指南

面向要改这个仓库的人。想先了解整体设计，读 [01 架构设计](01-architecture.md)。

## 1. 环境搭建

需要：

- Python 3.11+
- Node.js 18+（只用来跑嵌入式数据库 PGlite；`node` 和 `npm` 都要在 PATH 上）
- 可选：[uv](https://docs.astral.sh/uv/)（推荐，仓库带 `uv.lock`）

```bash
git clone https://github.com/CheeseMac/wardrobe-intelligence.git
cd wardrobe-intelligence

uv sync --extra dev                       # 或：python -m venv .venv && .venv/bin/pip install -e ".[dev]"
uv run wardrobe-intel db install          # 或：wardrobe-intel db install —— 安装 PGlite 宿主依赖（npm ci）

uv run pytest                             # 或：pytest
uv run ruff check src tests examples      # 或：ruff check ...
uv run ruff format --check src tests examples
```

不需要 `.env`、不需要任何数据库服务、不需要 API Key。`.env` 只在接入真实视觉模型或 Wardrowbe 时才需要（从 `.env.example` 复制）。

Windows 提示：Git Bash 和 PowerShell 都可以；激活虚拟环境用 `.venv\Scripts\Activate.ps1`（执行策略受限时改用 `.venv\Scripts\activate.bat` 或直接调 `.venv\Scripts\wardrobe-intel.exe`）。

## 2. 日常命令

```bash
pytest                                   # 全部（含需要 PGlite 的集成测试）
pytest -m "not pglite"                   # 只跑不需要数据库的测试
WI_REQUIRE_PGLITE=1 pytest               # 宿主起不来时让测试失败而不是跳过（CI 用这个）
pytest tests/storage                     # 只跑存储层
ruff check src tests examples            # lint
ruff format src tests examples           # 格式化
python -m wardrobe_intel.cli --help      # 不安装入口点也能跑命令行
python examples/demo_pglite.py --workspace /tmp/wi-demo   # 入库 demo（默认工作区是 .wardrobe，已被忽略）
```

开发时想让数据库常驻（方便用 GUI 工具看数据），或直接跑产品界面：

```bash
uv run wardrobe-intel --workspace <ws> web        # 界面 + 数据库宿主，令牌在启动输出里
```

Web 相关约定见 [08 Web 应用](08-web-app.md)：一个进程、一个工作区；队列单 worker；审美滑杆只有 5 档（0/25/50/75/100），不要在表单里加连续档位。

```bash
wardrobe-intel --workspace <ws> db serve                 # 终端 1：127.0.0.1:54329
PGLITE_PORT=54329 wardrobe-intel --workspace <ws> db catalog   # 终端 2：附着到它
```

## 3. PGlite 的工作方式与限制

### 它怎么跑起来的

```
Python 进程                                   Node 宿主 (pglite_host/host.mjs)
──────────────                                ───────────────────────────────
PgliteHost.start()
  ├─ 检查 node ≥ 18、node_modules 已安装
  ├─ 给数据目录上锁 .host.lock {pid, port}
  ├─ 启动 `node host.mjs --data-dir … --port N`
  │        等 stdout 的一行 JSON ─────────────▶  PGlite.create(dataDir)  → PostgreSQL 19 (WASM)
  │        {"event":"ready","port":N,…}  ◀─────  PGLiteSocketServer 监听 127.0.0.1:N
  └─ psycopg.connect(postgresql://postgres:postgres@127.0.0.1:N/postgres)
… 业务 …
PgliteHost.stop()
  ├─ 关闭宿主的 stdin ───────────────────────▶  收到 EOF：server.stop() → db.close() → exit 0
  └─ 释放 .host.lock
```

- 父进程意外消失时 stdin 管道随之关闭，宿主自己优雅退出，不会留下孤儿进程。
- 数据目录是标准 PostgreSQL 数据目录。宿主自身：热启动约 0.5 秒，首次建库约 3.5 秒；一条命令的总耗时还要加上 Python 启动与迁移检查（实测 `db status` 冷 4.4 秒、热 1.6 秒）。
- 依赖版本锁在 `pglite_host/package.json` 与 `package-lock.json`（指向官方 npm 源；镜像源可用 npm 的 registry 替换机制）。

### 限制与写代码时的规矩

| PGlite 的特性 | 你要遵守的规矩 |
|---|---|
| 同一时刻只有一个事务 | 连接一律 autocommit；写操作放进 `with db.transaction():`，越短越好；**事务里不做网络调用、不调模型、不等用户输入** |
| 所有客户端复用同一个后端会话 | 连 PGlite 用 `wardrobe_intel.storage.connect_pglite()`（已关闭 psycopg 自动预编译），不要自己 `psycopg.connect(dsn)` |
| 一个数据目录只能被一个进程打开 | 不要绕过 `PgliteHost` 直接起宿主；`db serve` 运行时用 `PGLITE_PORT` 附着 |
| 不支持语句取消 | 避免长语句；`db query` 在只读事务里执行 |
| 不是生产数据库 | 任何“生产”路径（Wardrowbe、真实 PostgreSQL）的代码都必须在两种后端上行为一致，别为 PGlite 写特例 |

### 踩过的坑（都是真跑起来才发现的）

1. **f-string 里的 SQL JSON 路径。** `f"... #> '{profile,analysis,styles}'"` 里的花括号会被当成插值表达式，运行时 `NameError`。含 `{...}` 的 SQL 用普通字符串拼接（见 `ProfileStore.catalog`）。
2. **预编译语句撞名。** psycopg 默认在第 5 次执行同一语句时自动 `PREPARE`，名字形如 `_pg3_0`；PGlite 的 socket 层把新连接接到同一个后端会话上，于是“已存在”。`connect_pglite()` 关闭了它。
3. **守卫里的 `::regclass`。** `obj_description('public.clothing_items'::regclass)` 在表不存在时于规划期就报错，`AND` 短路救不了。用 `obj_description(to_regclass('…'), 'pg_class')`，表不存在时返回 NULL。
4. **端口探测竞态。** 测试里“先 bind 0 拿端口再让宿主绑定”会偶发 `EADDRINUSE`；让宿主自己取端口再读 `host.port`。
5. **只读命令顺手创建 owner。** `db status` 曾在空库里创建随机 owner，导致随后 `db rebuild` 无法采用工作区身份。读路径一律用 `LocalItems.existing_owner()`。
6. **重置后的身份。** 只修“重建数据”不够：owner 与 item id 必须来自工作区，否则修订会报 `owner mismatch`（评审复现过）。回归测试：`tests/storage/test_end_to_end.py::test_identity_survives_reset_and_rebuild`。

## 3.5 身份、归属与只读命令

- 单机 owner 记在 `<workspace>/workspace.json`，数据目录旁有 `<data-dir>.wardrobe-intelligence.json` 绑定 workspace。**不要手改、删除或复制这两个文件到别的工作区**：前者决定已入库衣物还能不能被修订，后者是 `db reset` 的删除许可。
- 只读命令（`db status`/`catalog`/`query`）**不会**在空库里创建 owner；身份只在 `sync`/`db rebuild`（`session.open_session`）时按工作区创建。写新的命令时保持这个分工：读路径 `LocalItems.existing_owner()`，写路径 `LocalItems.connect(db, preferred_owner=…)`。

## 4. 测试策略

| 目录 | 测什么 | 依赖 |
|---|---|---|
| `tests/test_*.py` | 模型、规则、staging、视觉客户端（mock）、Wardrowbe 适配器（mock）、工作流（fake 登记与存储）、命令行、示例脚本 | 无 |
| `tests/storage/` | 宿主进程、迁移、档案存储、替身表、端到端 —— 在**真实的 PostgreSQL**（PGlite）上执行 | Node.js + `db install`，标记 `pglite` |

- `tests/conftest.py`：示例数据、合成照片、已 stage 的物品；**自动隔离环境**（去掉 `DB_*`、`AI_*`、`WARDROWBE_*`，禁用 `.env` 加载），所以本机的真实配置不会影响测试。
- `pglite_host`（session 级）：一个内存 PGlite 共享给整个测试会话；装不了就跳过并给出原因，`WI_REQUIRE_PGLITE=1` 时改为失败。
- `db`（函数级）：每个测试前后把 schema 清空的连接；`wardrobe`：已迁移好的 `(LocalItems, ProfileStore)`。
- `tests/storage/helpers.py`：`approved_document()` 构造与 `approve` 同形的档案，`seed()` 批量写入示例衣橱。
- 需要跨进程持久化的测试（重启、reset/rebuild、附着）在 `tmp_path` 里各自起一个落盘宿主，每个大约 1–4 秒——所以这类测试要克制，能用共享的内存实例就用它。

**新功能的测试要求**：碰了存储层的，既要有单元测试，也要有 `tests/storage/` 里在真实数据库上跑的测试；不要用 mock 测试声称真实联调通过。

## 5. 如何改东西

### 加一个档案字段（可选、向后兼容）
1. `models.py`：给对应模型加字段（`extra="forbid"`，所以模型和提示词必须同步）。
2. `vision_prompt.txt`：写清楚这个字段怎么判断、什么情况下留空。
3. `schemas/*.json` 有测试保证与模型一致，模型改了它会失败：用 `python -c "import json; from wardrobe_intel.models import Profile; print(json.dumps(Profile.model_json_schema(), ensure_ascii=False, indent=2))" > schemas/profile.schema.json` 重新生成（`Analysis` 同理）。
4. `docs/02-data-dictionary.md` 加一行；必要时在 `rules.py` 用上它并补测试。
5. 旧档案没有这个字段也要能通过校验（给默认值），`schema_version` 暂时不用动；破坏性变更才升版本并写迁移说明。

### 加一条审美轴或风格词
`models.py` 的枚举 → `vision_prompt.txt` 的锚点 → `docs/02` 的锚点表/词表 → 若影响评分则改 `outfit.py` 和 `catalog` 检索。

### 改温度/洗护规则
改 `thermal_rules.json`（数据）或 `rules.py`（逻辑），**同时改 `version` 字段**，补 `tests/test_rules.py`。规则是版本化的：已入库档案的 `derived.rule_version` 记录了当时用的是哪一版。

### 加一个数据库迁移
1. 在 `src/wardrobe_intel/storage/sql/` 新建 `0003_<名字>.sql`（纯 SQL，不含 `BEGIN/COMMIT`，执行器会包事务并要求可重入）。
2. 只该在单机模式执行的，文件名里带 `standalone`。
3. `tests/storage/test_migrations.py`：更新版本清单断言，加“全新库”“已应用旧版本”“失败回滚”的用例。
4. `docs/02` 的迁移表和 `docs/03` 同步。

### 加或改一个命令
用例写在 `workflow.py`（导入流程）或 `dbtools.py`（数据库相关），`cli.py` 只做参数解析与分发；错误统一由 `info_error()` 变成一行，别在用例里 `print` 异常细节。在 `tests/test_cli.py` 加一条通过 `main([...])` 调用的测试。

### 升级 PGlite
改 `pglite_host/package.json` 的精确版本 → `npm install --package-lock-only --registry=https://registry.npmjs.org` 更新锁文件 → `npm ci` → 跑 `pytest tests/storage` → 更新 `docs/03`、`docs/05` 里写的版本号。

## 6. 提交、版本与发布

- 提交信息用 [Conventional Commits](https://www.conventionalcommits.org/)（`feat:`、`fix:`、`docs:`、`test:`、`refactor:`、`chore:`），破坏性变更标 `!`。
- 版本号在 `pyproject.toml` 与 `src/wardrobe_intel/__init__.py`（宿主的 `package.json` 跟着走）；每个版本在 `CHANGELOG.md` 记一段。
- 做了一次有结论的验证（联调、基准、故障演练），就在 `docs/07-verification-log.md` 追加一条：日期、环境、命令、结果、未验证项。
- 许可证：仓库当前**保留所有权利**，不授予使用许可。更换许可证时要同步四处：`LICENSE`、`pyproject.toml` 的 `license` 字段（当前为 `LicenseRef-Proprietary`，需重新 `uv lock`）、`README.md` 的徽章与“许可证”一节、`CONTRIBUTING.md` 的贡献条款。

## 7. 排错

先看 [03 的“失败恢复和备份”](03-storage-and-integration.md#六失败恢复和备份)。常见的几条：

| 现象 | 处理 |
|---|---|
| `PGlite host dependencies are missing` | `wardrobe-intel db install` |
| 测试里 pglite 用例被跳过 | 看 skip 原因；通常是没装 Node 或没执行 `db install` |
| `PGlite data directory is already in use` | 有 `db serve` 或另一条命令在用；等它结束或 `PGLITE_PORT` 附着 |
| `DuplicatePreparedStatement` | 你绕过了 `connect_pglite()`；改用它 |
| 命令行中文乱码 | Windows 终端设 `PYTHONIOENCODING=utf-8` 或用 Windows Terminal |
