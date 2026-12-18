# 01 | 总体技术设计

## 目标与边界

产品首先是长期维护的个人服装资产目录。一次采集，能够通过衣物照片、客观属性、季节温区、洗护信息、审美坐标和历史反馈支持之后的查找、整理、搭配、购物前查重。Wardrowbe 已经提供衣物上传、列表、照片、穿洗记录、基础分类、归档、推荐等功能，不重写它。开发的是数据增量层，而非第二套衣物主数据库。

### P0 用户故事
1. 用户连续拍摄 50–300 件衣物，按实物而非按照片创建候选档案，错误只影响该件。
2. AI 生成初稿，用户只处理明显错误与重要低置信字段；逐件或多选审核。
3. 上传后，原生衣橱仍可正常查看、记录穿洗与归档；扩展数据可独立 SQL 查询。
4. 数据可纠正、重分析可追溯，未来更换模型无需破坏旧记录。
5. 用一条检索找出“18°C、老钱风、成熟度 60 以上、偏柔和、质感 75 以上、可穿的衣服”。

### 不做的事
P0 不训练大模型、不从照片推断真实羊绒纯度、不认证品牌、不确定真实售价、不代替洗标、不宣称精确适穿温度，不生成虚构衣物。VTO、穿搭图生成、购买建议、体型识别均不阻塞初次入库。

## 架构决策 ADR

| 决策 | 采用 | 原因 / 代价 |
|---|---|---|
| 基础 UI/服务 | Wardrowbe 原生 | 保留上游成熟功能；扩展字段需另加页面 |
| 扩展持久化 | 同一 PostgreSQL 的 `wardrobe_intel` schema | 用 UUID 连接原生衣物；不在 `tags` 塞未知结构；需 DB 管理权限与迁移 |
| 导入协议 | 受认证的原生 REST API | 复用照片处理、所有权和哈希去重，不直接写原生行 |
| 主表 | `public.clothing_items` | 原生衣物生命周期唯一来源 |
| 扩展档案 | JSONB document + 关系键 + revision | 字段迭代快，可审计；热点检索后续加表达式索引/typed column |
| P0 任务 | 私有本地 workspace + 顺序 CLI | 可读、可调试、可重放；不承诺并发高吞吐 |
| P1 任务 | Wardrowbe Redis/arq 独立队列，Postgres jobs/outbox | 持久状态、重试、可恢复；不能挤占上游默认 AI worker |
| AI | OpenAI-compatible 多模态，模型由环境变量选择 | 无厂商绑定；实际 provider schema 需验收 |
| 规则 | 版本化确定性代码/JSON | 洗护和温区不交给 LLM 自由生成 |
| 评分 | 单品连续审美属性 + 穿搭场景函数 | 审美属性不是高低优劣；人群、风格可调整 |
| 数据源冲突 | 人工确认 > 有证据标签 > AI 视觉推断 > 未知 | 后续重新识别不能无声覆盖人工数据 |
| 开发数据库 | 嵌入式 PGlite（WASM 版 PostgreSQL）+ 仓库自带的 Node 宿主 | 不需要任何数据库服务；SQL 与 psycopg 代码和生产完全相同。代价：单连接、单进程，不能当生产库 |
| 物品登记抽象 | 工作流只依赖 `owner / verify_owner / preflight / get / create / patch` | Wardrowbe API 与本地替身可以互换，状态机和归属校验两种模式共用 |
| 数据权威 | workspace 的已批准快照是事实来源，数据库是可重建的索引 | 换库、重置、迁移都是 `db reset` + `db rebuild`；代价：修订历史无法重建，需要历史就备份数据库 |
| 单机身份 | 工作区保存 owner 与 workspace id，数据库旁保存归属绑定 | 重置/重建后 owner 与 item id 不变，已入库衣物仍可修订；指错数据目录会被拒绝而不是混用 |
| 交叉校验 | 品类↔穿搭位必须相容；未知品类不推断温区、不进搭配；证据引用的照片必须已上传 | “未知”真的退出自动化流程，而不是被猜成确定事实 |

不要把图片二进制塞进 PostgreSQL JSONB：原生 Wardrowbe 管理主图文件与缩略图，扩展只保存哈希、语义元数据。可选用原生附图接口保管证据图；否则必须备份私有工作区。

## 运行模式与存储后端

同一套 schema、同一套 psycopg 代码，两种后端：

| | 单机模式（standalone） | 接入模式（attached） |
|---|---|---|
| 触发 | `DB_BACKEND=pglite`（默认） | `DB_BACKEND=postgres` |
| 数据库 | 工作区里的嵌入式 PGlite：`<workspace>/pglite-data` | Wardrowbe 自带的 PostgreSQL |
| 物品登记 | `LocalItems`：`public.clothing_items` 的精简替身（迁移 0001） | `WardrowbeClient`：原生 REST API |
| 归属 | 单用户；首次使用时生成的本地 owner | 真实账号：token 与 owner UUID 双重校验 |
| 迁移 | 打开数据库时自动应用 | 从不隐式迁移；管理员执行 `db migrate --url` |
| 外部依赖 | Node.js 18+（宿主进程） | Wardrowbe 实例，且数据库网络可达 |
| 适用 | 开发、试用、单机使用 | 生产；需要原生界面与穿洗记录时 |

**为什么替身表放在 `public`。** 扩展表 `wardrobe_intel.profiles` 用外键指向 `public.clothing_items`，`catalog` 视图也关联它。没有 Wardrowbe 时，迁移 0001 在同样的位置建两张**带标记**（表注释）的精简替身表，列名与上游一致，于是扩展 schema（0002）一个字都不用改，开发时跑的就是将来上生产的那份 SQL。

**标记的作用是防误用。** 如果 `public.clothing_items` 已存在却不是本项目建的（即真实的 Wardrowbe 数据库），迁移 0001 的守卫会中止整个迁移，`LocalItems` 也会拒绝把它当替身使用。反过来，在接入模式下迁移执行器先确认原生表存在，绝不会去创建。

**事实来源与可重建性。** 每件衣服的 `approved.json` 留在 workspace；数据库只是由它派生的索引。`db reset` 删除嵌入式数据库后，`db rebuild` 按 workspace 重建：单机模式用原先的 item_id 重建替身行并重放原生投影；接入模式只重存扩展档案，不碰原生物品。重建出来的档案都是修订 1——**修订历史不能重建**，需要历史就备份数据库。

**身份与归属。** 单机模式的 owner 不是每次随机生成的：它随工作区保存（`<workspace>/workspace.json`），数据库旁边另有一份归属绑定（`<data-dir>.wardrobe-intelligence.json`，记录 workspace id）。因此 `db reset` 之后 `db rebuild` 会沿用同一 owner 与 item id，已入库衣物仍可修订；把另一个工作区的数据目录指过来会被拒绝，而不是悄悄混用。`db reset` 要求这层绑定与工作区身份一致才允许删除，并会列出哪些内容无法通过 `db rebuild` 恢复（修订历史、原生物品状态、SQL 直改）。只读命令（`db status`/`catalog`/`query`）不会在空库里创建 owner——身份只由写入路径按工作区创建。

**PGlite 的限制（仅单机模式）。** 详见[开发指南](06-development-guide.md#pglite-的工作方式与限制)。要点：单连接（一个连接开着事务，其他连接就等待）；socket 层把所有客户端复用到同一个后端会话；同一数据目录同一时间只能被一个进程打开；不支持语句取消。

## 数据流与状态机

```
camera/inbox (每件目录, main+detail+label+care)
  -> stage (EXIF orientation, resize, remove EXIF, SHA-256, local atomic manifest)
  -> analyze (multimodal prompt + typed validation, raw response stored privately)
  -> draft (profile.json)
  -> review (人工看图/修正/确认洗标)
  -> approved (derived rules + immutable approved.json hash)
  -> uploading (native upload_keys; skip_ai)
  -> uploaded (record native UUID immediately)
  -> profile_saved (Postgres tx + initial revision)
  -> native_patch_pending (persist BEFORE network write)
  -> synced
  -> prepare-revision -> revise (CAS hash + append history)
```

状态机里的“原生”在两种模式下指向同一个调用面：接入模式是 Wardrowbe REST API，单机模式是本地替身 `LocalItems`。状态机、幂等键（原始主图 SHA-256）和归属校验本身不因模式而异。

错误是状态而不是丢数据。HTTP timeout 可能代表请求未到，也可能代表服务器已提交。上传复用原生 upload_key；附图和 PATCH 无明确幂等键，记录 pending 并要求对账。DB 与 API 无法共用事务，采用 saga：不因失败自动删衣物，不虚构跨系统原子性。P1 job/outbox 应记录 retry_count、next_attempt_at、last_error_code、lease_token、lease_until、external_item_id、payload_hash；上传只能用已持久化的 idempotency_key；429 按 Retry-After，5xx 网络退避+jitter，401/403/422 等需人工处理。区分 transient、validation、duplicate、quota。

## 识别流水线

1. **采集**：同件主图 + 背面（版型）+ 纹理细节（针织、梭织、绒面）+ 成分标签 + 洗标。自然色光、固定曝光；避免同框多件、折叠遮挡、反光。批量文件命名按 README。保留原图以便复核。
2. **图像预处理**：方向纠正、压缩到合适分辨率，标签/细节保留更高分辨率，去 EXIF，文件大小及像素上限。当前不做抠图；让 Wardrowbe 处理显示，避免抠图丢掉洗标和边缘。P1 可选择本地分割用于颜色提取，仍保留原图作证据。
3. **可见事实**：category、slot、color、pattern、silhouette、fit、construction、thickness；每个高影响字段附来源、证据文本与置信度。MVP 对 category、thickness、material guess、轴与标签细分证据，其他可见字段使用共用 observations；P1 进一步逐字段证据。
4. **标签识别**：OCR/视觉模型只转录明确文字或符号，分主面料、里料、填充物。MVP 仅对完整主面料配比结构化，其余保留原文字；P1 可增加多部位 composition records。不要把织法 denim/knit 当成纤维 cotton/wool。品牌、尺码与真伪分开。
5. **审美识别**：用固定 0/25/50/75/100 锚点、同一套 few-shot 基准及 rubrics，模型输出连续整数 + 原因。可用两个 pass（便宜事实识别 → 审美专用 prompt），MVP 合成一次多图调用，方便测试。
6. **约束**：JSON schema + Pydantic，禁止额外字段；枚举、范围、比例、跨字段验证。模型 JSON 解析失败不写入数据库。P1 有限重试一次修复格式，仍失败进人工队列；不要无限重试。
7. **派生**：rules.py，不将 AI 生成的自由文本作为机洗或烘干指令。温区与季节是可校准假设。
8. **审核**：展示原图、字段、证据、置信度、冲突和修改按钮；保留未知项。置信度是模型自报，不等于统计校准概率。低于 .65 的轴提示审核，品类低于 .75 提醒核对，成分和洗标始终独立确认。阈值是初值，用真实人工标注评估后调整。
9. **持久化**：上游原生字段只作方便列表的投影，扩展 profile 为丰富数据的权威来源。标签 `old_money` 在扩展表保持稳定 slug；原生风格字符串可能因版本显示不同。

## 洗护、收纳与温区

- 洗标/制造商具体护理说明优先。看不清、混纺、特殊内衬、染色、装饰、皮革及填充物冲突时进入人工复核，不自动建议温度或洗涤程序。AI 转录符号也会错，用户需确认。
- 规则区分 care_state=check_label / verified_label；只有人工确认的洗护文本才投影到原生 `tags.care_instructions`。规则提供风险提示和收纳建议，不直接执行家电。
- 针织偏折叠防拉伸；需支撑的西装外套可用合适衣架，重衣/易拉伸材料另查。实际存放位置是用户数据，例如 `卧室衣柜/左区/第2层`，不能让 AI 猜。
- 温区使用摄氏度，按角色+可见厚度先产生经验范围，使用普通伴随层、干燥低风、步行为假设。温度、风、湿、日晒、个人耐寒耐热和活动都影响穿衣。禁止用于严寒/高温安全保证。季节标签是与默认温区带相交的便利索引，不是固定全球季节。
- P1 加入实测克重（g/m²，仅人工提供）、厚度、填充量、透气性、雨风防护、叠穿组合记录；从用户穿着时的冷热反馈校准，不把单衣温区简单叠加。

## 后续前端与服务设计（尚未实现）

推荐先独立 `/intel` 页面或 Next.js 插件，再逐渐集成原生 UI。移动端以批次为单位：创建批次 -> 拍主图 -> 可选拍洗标/纹理 -> 上传进度 -> 待审核 -> 确认写入。每张照片可重新指定衣物，避免把背面建成新衣物。

建议接口（新增命名空间，不是 Wardrowbe 已有端点）：
- `POST /api/intel/batches` → batch_id
- `POST /api/intel/batches/{id}/items` → draft_id + 幂等键 + role；上传流、MIME 验证、限制。
- `GET /api/intel/batches/{id}` → item 状态、成功/失败数；分页或 SSE。
- `POST /api/intel/drafts/{id}/analyze` → job_id；不允许覆盖已审核。
- `GET /api/intel/drafts/{id}` → 图片签名 URL、字段证据、revision。
- `PATCH /api/intel/drafts/{id}` → 只允许白名单字段、If-Match/版本冲突 409。
- `POST /api/intel/drafts/{id}/approve` → 确认快照；`POST .../sync` → 作业。
- `GET /api/intel/items?style=old_money&maturity_min=60&hardness_max=40&premium_min=75&temp_c=18` → 关联原生可用状态、分页。
- `PATCH /api/intel/items/{uuid}/profile` → 修订、历史、冲突保护。
- `GET /api/intel/items/{uuid}/revisions` → 审计与回滚准备。
- `POST /api/intel/outfits/rank` → IDs + components + evidence coverage，候选评分而非自动穿衣命令。

新 API 必须复用上游授权依赖或可信后端会话，不信任客户端传入 owner_id；每条查询都以认证身份限制数据。Postgres role 对扩展表最小权限，必要时 RLS，不能直接向前端提供 DB 凭据。多用户共享/家庭衣橱要先确定本人衣物与共享权；MVP 仅处理本人所有者。

### 界面验收
- 录入：缩略图网格、主图/证据图分组、单件或多选审阅、异常状态和重试入口。
- 详情：客观属性 / 功能 / 审美 / 使用记录 四个 tab；滑杆 0–100、有“不确定”状态、证据来源可展开；保存必须区分已核对标签和 AI 估计。
- 筛选：品类、颜色、季节、可穿状态、储位、风格亲和度、审美范围、温区；默认不要按“贵气”把低分衣服贬值。
- 数据导出：完整 JSON（含版本和 provenance）+ CSV；访问控制、下载过期、删除策略。
- 生产可靠性：增量重分析保留人工 overrides；备份 DB 和照片；模型更换先对同一基准集评估。

## 代码地图

`src/wardrobe_intel/`，依赖方向自上而下：命令行 → 工作流 → 领域对象与存储。

| 模块 | 职责 | 不做什么 |
|---|---|---|
| `cli.py` | 参数解析与分发；错误统一成一行输出 | 不含业务逻辑 |
| `dbtools.py` | `db` 子命令：状态、迁移、常驻、查询、检索、重建、重置 | 不绕过 schema 读写 |
| `workflow.py` | 用例：每件衣服的状态机（stage → analyze → approve → sync → revise） | 不直接打开连接，只使用传入的登记与存储对象 |
| `session.py` | 组装根：按后端打开“连接 + 物品登记 + 档案存储” | 不含用例 |
| `models.py` | Pydantic 数据约束；`Analysis` 是模型输出契约，`Review` 只属于人工 | 不做推断 |
| `vision.py` + `vision_prompt.txt` | OpenAI 兼容的多图调用、严格 JSON 校验 | 不做字符串截取、不猜结构 |
| `rules.py` + `thermal_rules.json` | 确定性派生：温区、季节、洗护状态、收纳建议、待审标记 | 不调用模型，不生成洗涤指令 |
| `staging.py` | 照片发现与规范化、SHA-256、原子写入、工作区锁 | 不合并疑似重复的实物 |
| `wardrowbe.py` | Wardrowbe REST 适配器与原生字段投影 | 不直接写上游表 |
| `outfit.py` | 穿搭候选生成与多维评分原型 | 不写入正式穿搭记录 |
| `storage/pglite.py` | 宿主进程的启停、就绪探测、数据目录锁（内容先写后原子链接）、附着到常驻宿主 | 不含 SQL |
| `storage/identity.py` | 工作区身份（owner、workspace id）与数据库归属绑定；删除前的归属校验 | 不碰物品数据 |
| `storage/migrations.py` | 版本化 SQL 迁移；单机/接入模式的取舍；原生表检查 | 不在接入模式隐式执行 |
| `storage/standalone.py` | `LocalItems`：本地物品登记，与 `WardrowbeClient` 同一调用面 | 不提供上传图片的 API |
| `storage/profile_store.py` | `ProfileStore`：归属校验、幂等写入、CAS 修订、检索 | 不删除物品、不修改原生行 |
