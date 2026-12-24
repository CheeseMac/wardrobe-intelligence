# 07 | 验证记录

只记录**实际运行过**的验证：日期、环境、命令、结果，以及没有验证的部分。文档里凡是写“已验证”，都应能在这里找到对应条目。

## 2026-12-24 · v0.5.2 模型多写字段的容错

### 起因（服务器实测）

经服务器本机 new-api 网关（`deepseek-flash`）做冒烟测试时，针织衫图片通过（10.5 秒），风衣图片验证失败：模型多返回了两个 schema 之外的字段 `category_evidence_note: null`、`aesthetics_evidence: null`，`extra="forbid"` 报错；其余声明字段全部合法。部署脚本按设计回滚了配置。

### 修复

- `VisionClient` 在 `Analysis.model_validate` 之前按 `Analysis` 的 JSON Schema 递归剪掉未声明的字段（含嵌套对象与数组元素）；声明内的类型、枚举、范围、必填项照旧严格校验。
- 测试：`test_extra_fields_invented_by_the_model_are_dropped`（复现本次两条多余字段 + 嵌套多余字段；声明字段不变）；原有 schema 违规测试仍通过。

### 结果

| 项 | 结果 |
|---|---|
| `tests/test_vision.py` | 15 passed |
| Python 3.12.10，`WI_REQUIRE_PGLITE=1 pytest` | **197 passed**，168.68 秒（v0.5.1 为 196） |
| 更新后真实复跑（官方接口，风衣图） | 10.3 秒通过：浅卡其长款腰带风衣 / `trench / outerwear / medium`，声明字段完整 |
| CI | 本提交推送后由 Actions 执行（ubuntu/windows × Python 3.11–3.14），结果以 Actions 为准 |
| 服务器启用 | 待用户重跑 `upgrade.sh --key` 后用同一张风衣图复验 |

## 2026-12-24 · v0.5.1 接入真实视觉模型（deepseek-flash）

### 内容

- `VisionClient`：可选 `AI_MAX_TOKENS`（默认不发送）；空正文 / 被 `max_tokens` 截断时报错说明原因与 `finish_reason`；容忍包住 JSON 的 Markdown 代码围栏（仍不做 eval、不在散文里搜 JSON）；JSON 不是对象时明确报错。
- 提示词要求中文输出（名称、颜色名、说明文字），标签原文照录，枚举代码不变。

### 真实模型实测（开发机 → DeepSeek 官方接口，`deepseek-flash`）

用本机 `newapi_deepseek_cache_probe/.env` 里的官方 key（未打印、未入库），直接调用项目自己的 `VisionClient.analyze()`，输入为网上检索到的 3 张无水印服装图（仅本地测试）：

| 图片 | 耗时 | 输出 token（其中思考） | 结果 |
|---|---|---|---|
| 卡其风衣平铺图 | 30.1 秒 | 4601（3180） | 通过；名称“浅卡其系带长款风衣”，`trench / outerwear / medium`，颜色“浅卡其 #B4A58E”，风格 minimalist 70、smart_casual 66、old_money 55 |
| 米白高领针织衫特写 | 15.2 秒 | 2391（1047） | 通过；“米白高领针织衫”，`sweater / midlayer / light`；证据写明“画面仅为上半身局部，未显示下摆” |
| 深灰西裤平铺图 | 15.5 秒 | 2439（1038） | 通过；“深灰褐直筒呢感西裤”，`trousers / bottom / medium`；面料只给猜测并注明“仅凭外观无法确认纤维成分” |

- 改提示词前同一条风衣图首次调用即返回合法 JSON 并通过 `Analysis` 校验，但名称与说明是英文（“Taupe Belted Long Trench Coat”）→ 因此加了中文要求。
- 风衣一次总输出 4601 token，高于 4096：若设置 `AI_MAX_TOKENS=4096` 会被截断 → 客户端默认不传，文档写明不要设。
- 三次均 `finish_reason=stop`，正文无代码围栏，`json.loads` 直接成功。

### 自动化测试

| 项 | 结果 |
|---|---|
| Python 3.12.10，`WI_REQUIRE_PGLITE=1 pytest` | **196 passed**，168.62 秒（v0.5.0 为 190） |
| `ruff check` / `ruff format --check` | 全绿 |
| `tests/test_vision.py` | 新增 3 个用例组（围栏容忍、4 种不可用回答的原因、`AI_MAX_TOKENS` 仅在设置时发送） |
| CI | 本提交推送后由 Actions 在 ubuntu/windows × Python 3.11–3.14 执行，结果以 Actions 为准 |

### 尚未验收

- 多图输入（主图 + 成分标 / 洗标）与标签 OCR、30–50 件人工标注基准、识别准确率。
- 经服务器本机 new-api 网关调用（部署脚本的冒烟测试会覆盖，结果记在 `F:/ZCodeProject/wardrobe-intel-deploy/README.md`）。

## 2026-12-23 · v0.5.0 界面重做

### 内容

- “静奢 / 杂志感”视觉：象牙纸底色、衬线标题（内置 Cormorant Garamond，OFL）、发丝线、照片优先的衣橱卡片（浅色下正片叠底）、带刻度的五档滑杆、编号分区的审核表单、采集页照片位与批量拖放区（选图预览）。
- 深 / 浅色外观：跟随系统 + 右上角手动切换并记住（`localStorage`）；手机底部标签栏。
- 中文文案层 `wardrobe_intel.web.labels`（品类 / 穿搭位 / 厚度 / 风格 / 面料 / 状态 / 任务 / 证据来源 / 照片角色）；衣橱的品类与风格筛选改为下拉。
- 修复：任务页“重试”表单缺 CSRF 令牌；“不确定”应优先于“保留模型原值”；衣橱显示与筛选改用模型品类（`catalog()` 新增 `category` 列）而非原生类型；已登录访问 `/login` 回到衣橱。

### 结果

| 项 | 结果 |
|---|---|
| Python 3.12.10，`WI_REQUIRE_PGLITE=1 pytest` | **190 passed**，191.48 秒（v0.4.2 为 182） |
| `ruff check` / `ruff format --check` | 全绿 |
| 新增测试 | `tests/test_labels.py` 6 个；Web 新增“不确定优先于保留模型值”“重试按钮带 CSRF 令牌”，既有登录用例加入“已登录访问 `/login` 跳转”；`test_profile_store` 断言 `catalog()` 返回模型品类 |
| 浏览器截图自检 | ZCode 内置浏览器，桌面 1280×860 与手机 390×844，浅色与深色：登录、衣橱、待处理、审核详情、单品详情（上下）、采集（上下）、任务、待分析逐页看过；外观切换按钮点击后 `data-theme` 与 `localStorage` 正确变化。过程中发现并修复：品类显示成原生类型（`t-shirt`/`pants`、风衣显示“大衣”）、任务表列被挤成两行、已登录仍停留登录页 |
| 本地预览数据 | 11 件（8 件在库、2 件待分析、1 件待审核），照片为网上检索到的无水印服装图，仅用于本机预览，不入仓库 |
| 部署 | v0.4.2 已于 22:19 上线 https://jenor-ai.com/wardrobe/ 并通过内外验证（台账 `F:/ZCodeProject/wardrobe-intel-deploy/README.md`）；v0.5.0 用 `update.sh` 更新，结果记入台账 |
| CI | 本提交推送后矩阵新增 Python 3.14（部署服务器版本），结果以 Actions 为准 |

### 尚未验收

- **真机走查**：截图自检用的是桌面内置浏览器的手机尺寸模拟；用户自己的手机 / 浏览器上的字体回落（iOS 宋体、Android Noto Serif CJK）、相机上传、安全区尚未实机看过。
- 真实视觉模型与真实衣物：同前，未验收；线上 new-api 目前没有视觉模型渠道。

## 2026-12-23 · v0.4.2 单用户公网部署准备

### 内容

- **单用户登录**：`wardrobe-intel web-user set <用户名>` 把用户名 + Werkzeug scrypt 哈希写入 `<workspace>/web-auth.json`（0600，无明文）；`status`/`clear`；访问令牌仍可备用登录；每次登录重读文件。
- **反向代理路径前缀**：Werkzeug `ProxyFix` 读 `X-Forwarded-Prefix`；登录前 `next` 带 `root_path`；`next` 只接受本应用前缀内路径；会话 cookie 改名 `wardrobe_session`；`WEB_COOKIE_SECURE=1` 时 cookie 仅 HTTPS。
- **未生成草稿页**：已采集但草稿未生成（排队/运行/失败）时显示照片、失败原因与“重新分析”按钮（`POST /review/<key>/analyze`），不再 404。
- **Waitress**：`wardrobe-intel web` 从 Flask 开发服务器换成 Waitress（`WEB_THREADS` 默认 4）。
- **模型未配置报错**：`VisionClient.from_env` 缺 `AI_BASE_URL`/`AI_VISION_MODEL` 时给出中文说明，不再抛 `KeyError('AI_BASE_URL')`。

### 结果

| 项 | 结果 |
|---|---|
| Python 3.12.10，`WI_REQUIRE_PGLITE=1 pytest` | **182 passed**，155.71 秒（v0.4.1 为 177） |
| `ruff check` / `ruff format --check` | 全绿 |
| 新增测试 | Web 3（单用户密码登录与令牌备用、`/wardrobe` 前缀下链接/静态/媒体/登录跳转、未生成草稿页）、CLI 2（`web-user set/status/clear`、短密码拒绝）；`test_from_env` 改为断言新的中文报错 |
| 目标服务器 Python 3.14 依赖探测 | `/usr/bin/python3` 3.14.4：flask 3.1.3、pydantic 2.14.4、Pillow 13.0.0、psycopg 3.3.11、waitress 3.0.2 均有 cp314 wheel，清华源 12.6 秒装完 |
| 服务器预演与非 root 环境 | 见 `F:/ZCodeProject/wardrobe-intel-deploy/README.md`（部署至 test_server_sz：https://jenor-ai.com/wardrobe/） |
| CI（[51340302802](https://github.com/CheeseMac/wardrobe-intelligence/actions/runs/51340302802)，提交 `ae2e7a1`） | 6 个测试任务（ubuntu/windows × 3.11/3.12/3.13）全部通过；依赖审计任务（`continue-on-error`）报上游新公告 Pillow `GHSA-rr9w-vmjp-9cg9`（ImageMath 整除/取模，影响 ≤13.0.0，暂无修复版本；本项目不用 `PIL.ImageMath`），非本提交引入 |

### 尚未验收

- 真实公网部署后的抓取验证与浏览器真机走查（部署记录见部署台账）。
- 真实视觉模型与真实衣物：同前，未验收。

## 2026-12-19 · v0.4.1 稳定性修复（评审 P0/P1）

### 修复与回归

| 评审问题 | 修复 | 回归测试 |
|---|---|---|
| 网页批准后无法入库 | 审核页单件“同步入库”、批量“同步已批准 N 件”；幂等 | `test_approve_then_sync_reaches_the_wardrobe`、`test_batch_sync_from_the_review_page` |
| 相对 workspace 媒体 404 | 应用启动时把工作区解析为绝对路径 | `test_relative_workspace_still_serves_media`（并在真实进程中复测） |
| 已批准档案仍可从旧草稿页改 | 草稿页只读 + 保存/批准在服务端按状态机拒绝，修改走“新版本” | `test_approved_items_cannot_be_edited_from_the_draft_page` |
| 私有工作区可能被提交 | 默认工作区改为 `.wardrobe`；忽略 `wardrobe/`、`*-wardrobe/`、`backups/`、`*-backup-*.zip` | `tests/test_gitignore.py`（`git check-ignore` 逐路径） |
| 恢复受现有环境变量影响 | 恢复强制使用目标目录 `pglite-data` 的新库，忽略 `PGLITE_DATA_DIR`/`PGLITE_PORT` | `test_restore_ignores_pglite_environment` |
| 保存清掉 HEX 与模型证据 | 未修改的颜色保留 hex、未修改的轴保留模型值与证据；连续风格亲和度（0–100）正常保存；模型连续审美值用“保留模型原值（63）”显式保存 | `test_saving_preserves_untouched_hex_and_evidence`、`test_five_step_axes_and_continuous_styles` |
| 补拍/重新分析 404 | 新版本未生成时显示证据上传与重新分析页（含任务状态） | `test_next_page_without_a_draft_is_not_a_404` |
| 批量上传部分失败丢结果 | 逐张处理，坏图单独报错、好图照常入队 | `test_capture_partial_failure_still_queues_the_successes` |
| 备份不含任务队列 | 用 SQLite 在线备份接口把队列快照打进包；恢复后未完成任务重新排队 | `test_backup_carries_pending_jobs` |
| Web 无写保护 | 所有写表单要求 CSRF；单次请求上限 64 MB（413） | `test_csrf_is_required_for_writes`、`test_upload_size_limit` |

### 结果

| 项 | 结果 |
|---|---|
| Python 3.12.10，`WI_REQUIRE_PGLITE=1 pytest` | **177 passed**，194.6 秒（v0.4.0 为 156） |
| `ruff check` / `ruff format --check` | 全绿 |
| 新增测试 | Web 12、备份 2、gitignore 2、其余覆盖在既有用例中调整 |
| 真实进程冒烟 | `web --workspace wardrobe`（相对路径）启动，登录后衣橱页与 `/media/<key>/main.jpg` 均 200 |
| CI | 本提交推送后由 GitHub Actions 在 ubuntu/windows × Python 3.11/3.12/3.13 执行，结果以 Actions 为准 |

### 尚未验收

- 真实浏览器/手机：仍是 test client + curl；未在真机走查响应式布局、相机上传、私有网络。
- 真实视觉模型与真实衣物：与 v0.4.0 相同，无凭据/素材，标注为待验收。
- 评审要求的“浏览器级完整链路”（含重复点击、进程重启）在测试层覆盖了幂等与恢复，但未用真实浏览器自动化跑一遍。

## 2026-12-18 · v0.4.0 本地产品 MVP

### 内容

按评审要求交付：migrate 三个边界修复、移动端响应式 Web（采集 / 审核 / 衣橱 / 详情 / 任务 / 导出）、持久化分析队列、补拍证据与新版本审批、完整备份恢复、CLI 新命令。详见[08 Web 应用](08-web-app.md)。

### 环境与结果

| 项 | 结果 |
|---|---|
| Python 3.12.10，`WI_REQUIRE_PGLITE=1 pytest` | **156 passed**，112.2 秒（v0.3.0 为 137） |
| `ruff check` / `ruff format --check` | 全绿 |
| 新增测试 | Web 3（令牌/媒体/5 档滑杆/批准/证据）、备份 2、队列 +2（含 50 任务排空）、迁移边界 3、补拍/新版本 3、跨后端重建 2、50 件批量 1 |
| 50 件合成批量（采集→批准→入库→检索） | 通过，12.9 秒；`items=50 profiles=50 revisions=50` |
| 备份恢复往返 | 1 件 2 个修订 → 恢复到新目录后档案、修订数、owner、照片一致；非空目标与 `../` 路径被拒绝 |
| Web 测试方式 | Flask test client + 真实 PGlite；未使用真实浏览器/手机 |

### migrate 三个边界（评审本轮指出）

| 问题 | 现在的行为 | 测试 |
|---|---|---|
| 预览修改状态 | 预览路径不再写任何文件；上游存在且档案齐全时只打印计划 | `test_migrate_preview_never_writes_state` |
| 上传成功、存库失败被误判已迁移 | 必须同时存在上游物品**和**数据库里的扩展档案（且哈希一致）才视为已迁移；否则续写档案并 PATCH | `test_migrate_resumes_when_upload_succeeded_but_profile_is_missing`、`test_migrate_refuses_a_diverged_profile` |
| 跨后端重建混用 id/owner | `rebuild` 只重建到物品所属的后端；单机重建还要求 item id 由本工作区推导，否则拒绝 | `test_rebuild_refuses_an_item_from_another_backend`、`test_rebuild_refuses_foreign_item_ids` |

### 尚未验证

- **真实视觉模型**：接口、配置、用量记录就绪；本次没有模型凭据，识别质量未验收。
- **真实衣物 30–50 件**：未采集；50 件为合成色块，只验证了吞吐与流程，不代表识别质量。
- **真实浏览器与手机**：Web 仅用 test client 验证；响应式布局、相机上传、私有网络访问未在真机验收。
- **CI**：本提交推送后由 GitHub Actions 在 ubuntu/windows × Python 3.11/3.12/3.13 上执行；结果以 Actions 页面为准。

## 2026-12-18 · 评审问题修复（v0.3.0）

外部评审针对 `d30f56b` 提出若干问题。逐条先复现、后修复，修复均带回归测试。

### 复现（修复前的 v0.2.0 代码）

| 评审结论 | 复现方式与结果 |
|---|---|
| 重置数据库后身份漂移，已入库衣物无法修订 | 真实命令行：录入→同步→`db reset --yes`→`db rebuild` 后，`state.json` 的 owner 仍是旧值而数据库 owner 已变；评审判断属实 |
| 品类为牛仔裤却处于上衣位可通过校验 | `Profile.model_validate` 接受；评审判断属实 |
| 未知品类 + 中层仍算出 10–22°C 温区 | `derive()` 返回 `10–22 heuristic`；评审判断属实 |
| `db reset` 仅凭 `PG_VERSION`/`base/` 判断目标 | 代码确认；普通 PostgreSQL 数据目录同样满足，评审判断属实 |
| `migrate`（单机→接入）缺失 | 确认只有文档说明，没有命令 |
| README 示例 SQL 查询 `catalog.tags`、安装命令缺 `uv run`、CHANGELOG 仍有“开源项目”措辞 | 逐处确认属实 |

### 修复

| 问题 | 修复 | 回归测试 |
|---|---|---|
| 身份漂移 | `storage/identity.py`：owner 与 workspace id 写入 `<workspace>/workspace.json`，数据库旁写归属绑定；重建沿用原身份；只读命令不再创建 owner | `test_identity_survives_reset_and_rebuild`、`tests/test_identity.py`（7 个） |
| `db reset` 依据太弱 | 必须同时满足：工作区已初始化、绑定文件的 workspace id 一致、目录确为 PGlite 数据目录；删除前列出不可恢复项 | `test_db_reset_needs_confirmation_and_a_binding`、`test_reset_refuses_a_directory_without_a_binding` |
| 单机→接入迁移缺失 | 新命令 `migrate`：预览/`--apply`、按原 `upload_keys` 幂等上传、迁移前备份状态、跳过已存在、中断可续 | `tests/test_workflow.py` 中 4 个 `migrate` 测试（fake 登记/存储） |
| 跨字段矛盾 | `CATEGORY_SLOTS` 校验品类↔穿搭位；未知品类强制 `slot=unknown`，同时 `derive()` 独立拒绝为未知品类推算温区，`rank()` 排除未知品类与未知位置 | `test_category_and_slot_must_agree`、`test_unknown_category_cannot_claim_a_slot`、`test_unidentified_garments_never_enter_an_outfit`、`test_rules_refuse_a_range_for_an_unknown_category_even_if_the_model_would` |
| 证据引用未上传的照片 | `build_doc` 逐条检查 `photo_role` 必须是已 stage 的角色 | `test_approve_rejects_evidence_from_a_photo_that_was_not_staged` |
| 宿主锁的并发窗口 | 锁内容先写临时文件再原子硬链接（无硬链接的文件系统回退到独占创建）；释放时只删自己的锁 | 原有锁测试 + `test_stale_lock_from_a_dead_process_is_replaced` |

### 环境与结果

| 项 | 结果 |
|---|---|
| Python 3.12.10，`WI_REQUIRE_PGLITE=1 pytest` | **137 passed**，82.7 秒（修复前 116） |
| Python 3.13.2，同一命令 | **137 passed**，80.9 秒 |
| `ruff check` / `ruff format --check` | 全绿 |
| 测试分布 | 新增：身份 7、迁移 4、跨字段 6、证据 1、重置归属 2、e2e 身份回归 1 |

### 尚未验证

- `migrate` 与真实 Wardrowbe 实例的联调（上传、`upload_keys` 幂等、跳过判断）——只有 fake 级测试。
- 评审建议的 `playfulness` 审美维度、补拍照片的增量分析流程：未实现，列在后续计划。
- 手机采集与 Web 审核界面：未开始。

## 2026-12-18 · 整理为公开项目 + 嵌入式数据库（PGlite）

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
