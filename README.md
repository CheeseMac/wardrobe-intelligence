# Wardrobe Intelligence · 私人衣橱智能数据库

把衣柜里的每一件衣服变成一条**可检索、可修正、有据可查**的数据：拍照录入 → 视觉模型起草档案 → 人工审核 → 入库，之后可以按风格、审美坐标、适穿温度把衣橱当成数据库来查。

*English: a review-first wardrobe database. Photograph your garments once, let a vision model draft a strict profile (attributes, care, temperature range, neutral aesthetic coordinates), approve it, and query your wardrobe with SQL. Development runs on an embedded PostgreSQL (PGlite); production attaches to a [Wardrowbe](https://github.com/Anyesh/wardrowbe) instance.*

[![CI](https://github.com/CheeseMac/wardrobe-intelligence/actions/workflows/ci.yml/badge.svg)](https://github.com/CheeseMac/wardrobe-intelligence/actions/workflows/ci.yml)
[![License: all rights reserved](https://img.shields.io/badge/license-all%20rights%20reserved-lightgrey.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

## 为什么做这个

常见的衣橱 App 记录的是“我买过什么”；这个项目想记录的是“每件衣服到底是什么”：

| 维度 | 例子 | 由谁给出 |
|---|---|---|
| 客观属性 | 品类、版型、颜色、织法、厚度 | 视觉模型（附证据与置信度） |
| 标签转录 | 成分标、洗标、品牌、尺码 | 模型只转录，**人工核对后才算确认** |
| 功能属性 | 适穿温度、季节、洗护提醒、收纳建议 | 确定性规则（可版本化，不交给模型） |
| 审美坐标 | 成熟度、视觉软硬、贵气感、正式度 | 模型打分 + 人工校正 |
| 风格亲和度 | 老钱风、静奢、学院……（多标签，非互斥） | 模型 + 人工校正 |

审美坐标是**中性位置**，不是好坏评分：成熟度 20 和 80 都可以是好衣服，区别只在今天想穿成什么样。

设计上坚持三件事：

1. **先审核，后入库。** 模型的输出只是草稿；没有人工批准的档案不会写进数据库。
2. **看到的、标签上写的、人工确认的，严格分开。** 猜出来的成分比例和洗涤指令会被校验层直接拒绝。
3. **数据属于你。** 照片和档案留在本地工作区，可以导出、备份、迁移；换模型、换算法都不丢数据。

## 当前状态

**Alpha，开发中。** 已验证与未验证的边界：

| 能力 | 状态 |
|---|---|
| 照片分组、去重、去 EXIF、本地工作区状态机 | ✅ 有测试 |
| 严格的数据模型、规则引擎（温度/季节/洗护/收纳） | ✅ 有测试 |
| OpenAI 兼容视觉接口（Ollama、LM Studio、OpenAI、通义、硅基流动……） | ✅ 接口有 mock 测试；**未与真实模型联调** |
| 嵌入式数据库（PGlite）：建库、迁移、档案存储、修订历史、检索 | ✅ 在真实 PostgreSQL（WASM）上跑通 |
| Wardrowbe 接入（上传、PATCH、附图） | ✅ 接口有 mock 测试；**未与真实实例联调** |
| 本地 Web（采集 / 审核 / 衣橱 / 任务 / 导出） | ✅ 有端到端测试（密码/令牌登录、5 档滑杆、媒体防护、路径前缀）；v0.5.0 起为“静奢杂志风”界面，含深浅色切换与中文文案 |
| 分析队列（持久化、有限重试、重启恢复） | ✅ 有测试（含 50 件批量） |
| 补拍证据 + 重新分析生成待审新版本 | ✅ 有测试 |
| 备份与恢复（身份、照片、档案、物品状态、修订历史） | ✅ 有测试 |
| 真实视觉模型与真实衣物识别质量 | 🟡 已用 deepseek-flash 实测 3 张单品图（全部通过结构校验、中文输出）；多图、洗标 OCR 与 30–50 件基准未验收 |
| 真实 PostgreSQL 服务上的迁移与权限 | ⚠️ 代码与 SQL 已就绪，未在服务端实例验证 |
| 品类/穿搭位交叉校验、未知品类排除出搭配 | ✅ 有测试 |
| 重置/重建后的身份与修订、数据库归属绑定 | ✅ 有测试（评审复现场景已回归） |
| 单机衣橱迁移到接入模式（`migrate`） | 🧪 有 fake 级测试；**未与真实 Wardrowbe 联调** |
| 手机采集界面、Web 审核页面 | ⛔ 未开始（见路线图） |
| 自动穿搭排序 | 🧪 独立原型，有合成数据测试 |

## 快速开始

### 环境

- Python 3.11+
- Node.js 18+（只用于运行嵌入式数据库 PGlite；开发阶段不需要任何数据库服务）

### 安装

```bash
git clone https://github.com/CheeseMac/wardrobe-intelligence.git
cd wardrobe-intelligence

# 方式一：uv（推荐，下文所有 wardrobe-intel / pytest 命令加 `uv run` 前缀）
uv sync --extra dev

# 方式二：标准工具链
python -m venv .venv
source .venv/bin/activate                # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"

# 安装嵌入式数据库宿主的依赖（锁定版本，执行 npm ci）
uv run wardrobe-intel db install         # 标准工具链（已激活虚拟环境）时去掉 `uv run`
```

不需要 Wardrowbe、不需要 PostgreSQL 服务、不需要 API Key 就能跑通整条流程。

### 5 分钟体验

```bash
uv run pytest                                       # 137 个测试，含真实 PostgreSQL（PGlite）上的集成测试
uv run python examples/demo.py --workspace demo-a          # 离线：合成档案 + 穿搭排序
uv run python examples/demo_pglite.py --workspace demo-b   # 完整入库：审核 → 同步进嵌入式数据库 → 检索
```

`demo_pglite.py` 会把 6 件合成单品的数据库留在 `demo-b/pglite-data/`，可以接着玩：

```bash
wardrobe-intel --workspace demo-b db status
wardrobe-intel --workspace demo-b db catalog --style old_money --temp 18
wardrobe-intel --workspace demo-b db query "select name, type from wardrobe_intel.catalog"
wardrobe-intel --workspace demo-b db serve         # 让数据库常驻，用 DBeaver / DataGrip 连上去看
```

示例数据全是合成的色块，**不是真实衣物，也不代表任何识别准确率**。

### 启动界面（手机 + 电脑）

```bash
# 可选的单用户登录（不设置也可以，用访问令牌登录）
uv run wardrobe-intel --workspace demo-b web-user set msh
uv run wardrobe-intel --workspace demo-b web
```

设置过密码时登录页要求用户名 + 密码；否则启动输出里会打印**访问令牌**（也存在工作区的 `web-token`，令牌登录始终可用）。默认只监听 `127.0.0.1`；手机访问请放在可信私有网络里，公网部署请放在 HTTPS 反向代理后，详见 [08 Web 应用](docs/08-web-app.md)。页面包括：拍照/相册批量采集、待审列表、图片与字段并排审核（审美滑杆固定 5 档 + 不确定）、衣橱筛选、详情与修订历史、任务面板和一键导出。

### 接入真实衣物

**1. 拍照并放进 inbox。** 每件衣服一个目录；只有主图时也可以直接平铺成单文件。

```
inbox/
  0001-knit/
    main.jpg      # 必需：单品平铺、背景干净
    back.jpg      # 可选
    detail.jpg    # 可选：纹理
    label.jpg     # 可选：成分标
    care.jpg      # 可选：洗标
  0002-jeans.jpg  # 平铺的单张主图 = 一件
```

**2. 配置视觉模型**（任何 OpenAI 兼容、支持图片输入的接口）：

```bash
cp .env.example .env
```

```dotenv
# 实测可用的组合：DeepSeek 的多模态模型，直连官方或经本机 new-api 网关
AI_BASE_URL=http://127.0.0.1:3000/v1        # 官方直连填 https://api.deepseek.com
AI_VISION_MODEL=deepseek-flash              # 能看图，先“思考”再回答，单件约 15–30 秒
AI_API_KEY=sk-...
ALLOW_REMOTE_VISION=false                   # 只有明确同意把照片发到远端时才改成 true（且必须 HTTPS）
# AI_MAX_TOKENS 不要设：思考计入输出，实测单张图输出 2400–4600 token，设小会返回空正文
# 本地 Ollama 也可以：AI_BASE_URL=http://localhost:11434/v1、AI_VISION_MODEL=<支持图片的模型>
```

**3. 走流程：**

```bash
wardrobe-intel stage ./inbox
wardrobe-intel analyze                    # 调模型，生成草稿 profile.json
wardrobe-intel export review.csv          # 便于浏览的 CSV
# 逐件编辑 workspace/items/<完整SHA>/profile.json：核对品类、审美坐标；
# 只有亲眼看过标签，才把 review.composition_verified / care_label_verified 设为 true
wardrobe-intel approve <唯一SHA前缀> ...
wardrobe-intel sync                       # 预览
wardrobe-intel sync --apply               # 入库
wardrobe-intel db catalog --temp 18
```

默认后端是嵌入式数据库（`DB_BACKEND=pglite`），数据在工作区的 `pglite-data/` 目录里。要换成 Wardrowbe + 真实 PostgreSQL，见[存储与接入](docs/03-storage-and-integration.md)。

## 它能回答什么问题

入库之后，衣橱就是一个可以查询的数据库：

```bash
# 18°C、老钱风亲和度 ≥ 70、成熟度 ≥ 60、偏柔和、质感 ≥ 75、现在能穿的
wardrobe-intel db catalog --style old_money --temp 18 --maturity-min 60 --hardness-max 40 --premium-min 75

# 待核对成分或洗标的
wardrobe-intel db query "select name, document #> '{derived,review_flags}' from wardrobe_intel.catalog"
```

等价的 SQL 在 [`sql/queries.sql`](sql/queries.sql)，字段含义见[数据字典](docs/02-data-dictionary.md)。

## 命令速查

| 命令 | 作用 |
|---|---|
| `stage <目录>` | 导入照片：分组、去 EXIF、SHA-256 去重 |
| `analyze [前缀…]` | 调视觉模型起草档案（`--redo` 重做未审核的草稿） |
| `status` / `export <csv>` | 查看进度 / 导出审阅表 |
| `approve <前缀…>` | 冻结审核后的快照（品类未知需显式 `--allow-unknown`） |
| `sync [前缀…] [--apply]` | 计划 / 执行入库；中断后重跑是幂等的 |
| `prepare-revision` / `revise [--apply]` | 已入库档案的修订（CAS，保留历史） |
| `link` / `resolve-native` / `attach` / `resolve-attachment` | Wardrowbe 接入模式下的对账与补图 |
| `db install` | 安装嵌入式数据库宿主依赖 |
| `db status` / `db migrate` | 后端、迁移版本、行数 / 应用迁移 |
| `db serve` | 让嵌入式数据库常驻（默认 `127.0.0.1:54329`），供 GUI 工具连接 |
| `db query "<SQL>"` | 只读执行任意 SQL（`--write` 才提交） |
| `db catalog …` | 按风格 / 审美轴 / 温度检索 |
| `db rebuild` | 用工作区里已批准的档案重建数据库内容 |
| `db reset --yes` | 删除本工作区的嵌入式数据库（需与工作区的归属绑定一致；不动工作区文件与身份） |
| `migrate [前缀…] [--apply]` | 把单机衣橱迁移到接入模式：按原照片与批准快照重新上传，保留修订 |
| `web [--host] [--port]` | 启动 Web 应用（Waitress，默认回环；密码登录或访问令牌） |
| `web-user set <名>` / `status` / `clear` | 设置 / 查看 / 移除单用户登录（密码哈希存 `web-auth.json`） |
| `evidence <id> <角色> <照片>` | 给已入库/已 staged 的衣物补拍证据图 |
| `reanalyze <id>` | 重新分析，只生成待审核的新版本（`profile.next.json`） |
| `approve-next <id> [--apply]` | 把新版本作为修订批准（保留历史） |
| `backup <zip>` / `restore <zip> --to <目录>` | 完整备份 / 恢复到空目录 |

全局参数：`--workspace <目录>`（默认 `./.wardrobe`，该目录已被 `.gitignore` 排除）、`--db-backend {pglite,postgres}`。

## 项目结构

```
wardrobe-intelligence/
├── src/wardrobe_intel/
│   ├── models.py                 Pydantic 数据约束（严格模式，禁止多余字段）
│   ├── vision.py + vision_prompt.txt   OpenAI 兼容视觉客户端与提示词
│   ├── rules.py + thermal_rules.json   确定性规则：温度、季节、洗护、收纳
│   ├── staging.py                本地工作区：照片规范化、哈希、状态持久化
│   ├── wardrowbe.py              Wardrowbe REST 适配器与原生字段投影
│   ├── outfit.py                 穿搭排序原型
│   ├── workflow.py               用例：每件衣服的状态机
│   ├── session.py                组装根：按后端打开“连接 + 物品登记 + 档案存储”
│   ├── cli.py / dbtools.py       命令行入口 / db 子命令
│   ├── storage/
│   │   ├── pglite.py             PGlite 宿主进程管理、数据目录锁
│   │   ├── migrations.py         版本化 SQL 迁移执行器
│   │   ├── sql/                  0001 单机替身表 · 0002 扩展 schema（两种模式共用）
│   │   ├── standalone.py         单机模式的物品登记（Wardrowbe API 的本地替身）
│   │   └── profile_store.py      档案存储：归属校验、幂等、CAS 修订、检索
│   └── pglite_host/              Node.js 宿主脚本与锁定的依赖清单
├── tests/                        单元测试 + tests/storage/（真实 PostgreSQL 上的集成测试）
├── examples/                     离线 demo、入库 demo、合成示例数据
├── schemas/                      由模型生成的 JSON Schema（有测试保证与模型一致）
├── sql/queries.sql               检索示例
└── docs/                         架构、数据字典、存储与接入、路线图、开发指南、验证记录
```

## 文档

| 文档 | 内容 |
|---|---|
| [01 架构设计](docs/01-architecture.md) | 目标与边界、架构决策、状态机、识别流水线、两种运行模式 |
| [02 数据字典](docs/02-data-dictionary.md) | 字段含义、审美锚点、风格词表、标注基准 |
| [03 存储与接入](docs/03-storage-and-integration.md) | 嵌入式数据库、迁移、Wardrowbe 部署与权限、备份恢复 |
| [04 路线图与验收](docs/04-roadmap-and-tests.md) | P0–P3 计划、验证矩阵、AI 验收方法 |
| [05 参考资料](docs/05-references.md) | 上游项目、算法参考、外部规范 |
| [06 开发指南](docs/06-development-guide.md) | 环境搭建、PGlite 的工作方式与限制、测试策略、如何加字段/迁移 |
| [07 验证记录](docs/07-verification-log.md) | 每次验证做了什么、结果如何、还没验证什么 |
| [08 Web 应用](docs/08-web-app.md) | 启动方式、页面、队列、补拍与新版本、备份恢复、安全边界 |

## 数据与安全

- **照片默认不外传。** 远端模型接口默认被拒绝，需要显式设置 `ALLOW_REMOTE_VISION=true`，且必须是 HTTPS。
- **工作区是私有数据。** 照片、草稿、模型原始输出都在 `workspace/` 里，已被 `.gitignore` 排除；`.env` 同样不入库。
- **数据库不存图片。** 只存哈希、元数据和经过批准的档案。
- **不静默覆盖。** 相同快照重放是空操作；不同快照写同一件会报冲突；修订用比较并交换并保留历史。
- **凭据不出现在输出里。** 命令行的错误信息不会打印请求体、令牌、URL 或连接串。

发现安全问题请按 [SECURITY.md](SECURITY.md) 私下反馈，不要公开提 issue。

## 参与开发

先读 [CONTRIBUTING.md](CONTRIBUTING.md) 和 [开发指南](docs/06-development-guide.md)。如果你在用编码 Agent，仓库根目录的 [AGENTS.md](AGENTS.md) 列出了必须保持的系统约束。

## 许可证：公开可见，但保留所有权利

**本仓库是公开的，但不是开源软件。** 目前不授予任何使用许可（见 [LICENSE](LICENSE)）：

- 你可以阅读代码、在 GitHub 上 fork；
- 未经书面许可，不得复制、分发、修改，或把它用于商业目的——**包括用它提供服务**。

作者计划将来把它做成服务，最终许可证会另行公布。在那之前，如果你想在上述范围之外使用它（内部试用、合作、商用），请开 issue 或直接联系维护者。

## 致谢

衣橱管理底座计划采用 MIT 许可的 [Wardrowbe](https://github.com/Anyesh/wardrowbe)；嵌入式数据库基于 [PGlite](https://github.com/electric-sql/pglite)。本项目没有复制任何上游源码，只按接口约定和数据模型新写适配代码；参考过的项目列在[参考资料](docs/05-references.md)。第三方组件与依赖各自遵循其许可证。
