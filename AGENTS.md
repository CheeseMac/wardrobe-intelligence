# 给开发 Agent 的实现指引

先读 `README.md`、`docs/01`–`docs/04`、`docs/06`，再读 `tests/`；不要先重写 Wardrowbe 或开发 VTO（虚拟试穿）。

## 必须保持的系统约束

1. **原生表只经由登记接口写入。** `public.clothing_items` 由 Wardrowbe API（单机模式下是 `LocalItems`）创建和修改；扩展信息写在本项目的 `wardrobe_intel` schema。不直接插入/修改上游表。
2. **一件衣服 ≠ 一张照片。** 多照片一件衣服；主图 hash 只是导入幂等键，不是语义身份；不自动合并疑似重复的实物。
3. **看到的、标签上写的、人工确认的严格分开。** 不要让 AI 输出猜测的百分比或明确洗涤命令。成分/洗标独立确认；`Review` 字段只属于人工，模型输出契约是 `Analysis`。
4. **审美坐标是中性位置。** 0–100 不是好坏；视觉软硬和物理挺度分开；贵气视觉和品牌/价格分开；未知不填 0；风格亲和度不要求加总为 100。
5. **每次写入都校验归属、批准快照和幂等性。** 扩展修订保留历史、用 CAS，防止无声覆盖人工数据。失败是状态，不是丢数据。
6. **不提交 secrets 和私有数据。** `.env`、真实图片、DB 连接串、`raw_ai.json`、`workspace/`、`node_modules/` 都不入 Git。默认不把照片发到远端；远端必须 HTTPS。
7. **不使用未验证的上游路径和字段。** 先固定 commit、提取 OpenAPI，再按实际 vocabulary 更新映射；mock 测试通过不等于真实联调通过。
8. **单机模式不得触碰真实 Wardrowbe 数据库。** 替身表必须带标记；迁移守卫与 `LocalItems.verify_stand_in()` 是防线，不要为了“先跑起来”去掉它们。
9. **存储代码的写法。** 连接 autocommit + 短事务；事务里不做网络调用；连 PGlite 用 `connect_pglite()`；含 `{...}` JSON 路径的 SQL 不放进 f-string。
10. **工作区是事实来源。** 数据库是可重建索引；新增“只有数据库才有”的状态前先想清楚 `db rebuild` 之后会怎样（修订历史是唯一的例外，靠备份）。单机 owner 与 workspace id 记在 `workspace.json`，数据目录旁的绑定文件决定 `db reset` 的删除许可——不要绕过、手改或跨工作区复制这两个文件；读命令不得创建 owner。
11. **任何算法或 schema 变化都补测试、更新文档。** 文档里“已验证”的说法必须能在 `docs/07-verification-log.md` 找到记录。
12. **Web 与队列的边界。** 本地 Web 只服务单用户：令牌登录、媒体白名单、默认回环；不要加任意 SQL 接口，不要把非回环绑定做成默认。分析队列保持单进程单 worker，沿用 `workflow`，不另写一套分析逻辑。审核滑杆固定 5 档（0/25/50/75/100 + 不确定）。
13. **品类与穿搭位的相容规则、未知品类不推断的规则不得放宽**，除非同步更新模型、`derive()`、搭配候选、测试与文档（`CATEGORY_SLOTS`、`docs/02`）。证据中引用的照片角色必须真实已上传。
14. **仓库保留所有权利。** 除非用户明确要求，不要给项目加上 MIT、Apache 之类的开源许可证，也不要在文档里把它称作“开源”；作者计划将来以服务形式提供，许可证由用户决定。

## 目录速查

| 要改 | 去哪 |
|---|---|
| 数据约束 / 提示词 | `src/wardrobe_intel/models.py`、`vision_prompt.txt`（`schemas/` 由模型生成，有测试守着） |
| 温度、洗护、收纳规则 | `rules.py`、`thermal_rules.json` |
| 导入流程的状态机 | `workflow.py`（用例）＋ `staging.py`（工作区） |
| 数据库相关 | `storage/`（迁移在 `storage/sql/`）；`dbtools.py`（`db` 子命令） |
| 命令行参数 | `cli.py` |
| 接 Wardrowbe | `wardrowbe.py`、`session.py` |

## 建议任务（按依赖顺序）

- T01 ✅ 已完成（2026-12-18）：CI 在 GitHub 上跑绿（ubuntu + windows × Python 3.11/3.12/3.13，含 PGlite 集成测试）。
- T02 固定 Wardrowbe release/commit，建本地测试实例，保存 OpenAPI；适配真实 `upload_keys`、ItemUpdate 和 type/颜色词表；用真实实例验证 `migrate`（单机→接入）与 `sync` 的幂等重放。
- T03 在真实 PostgreSQL 服务上验证迁移、`wi_importer` 权限、并发修订与备份恢复；演练“单机模式 → 接入模式”的 `db rebuild` 迁移。
- T04 验证一个真实视觉模型（多图、洗标 OCR），建 30–50 件人工标注集；校准 prompt 和阈值。
- T05 真实单件 + 10 件批量导入，注入网络/DB 故障；检查状态和重复重放。
- T06 开发私有移动端批次采集及审核页，采用 docs/01 的新增 API 设计，复用上游认证。
- T07 扩展 per-field provenance、人工编辑保护和补证据流程。
- T08 在原生 UI 增加扩展详情及筛选，明确两边的字段权威来源及冲突解决。
- T09 个人审美目标编辑器、规则候选 + 评分、反馈记录和排序评估。
- T10 可选 LLM Top-K 复评、个性化训练、试穿和高级分析。

## 完成标准

每完成一项给出：可重复的运行命令、测试结果、明确尚未完成之处；并把这次验证追加到 `docs/07-verification-log.md`。不要用“应该可以”描述没有实际运行过的路径。
