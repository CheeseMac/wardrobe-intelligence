# 02 | 数据字典与审美评分规范 v1

## 分层

数据库的每条记录描述一件具体实物。同款买两件也有不同 Wardrowbe UUID。图片 hash 是导入幂等键，不是衣物永久语义身份。

### 原生衣橱（已有）
`id` UUID、`user_id`、`image_path`/thumbnail、`type`、`subtype`、`name`、`brand`、`colors`、`primary_color`、`tags`、`favorite`、`notes`、`status`、`needs_wash`、`is_archived`、穿洗历史等。原生模型是生命周期事实来源。保留原生 `purchase_price` 语义；本包价格带 currency 存扩展，不把人民币误写进其他币种的原生价。

### 扩展关系表
| 字段 | 类型 | 说明 |
|---|---|---|
| item_id | UUID PK/FK | 对应 clothing_items.id，删除级联 |
| owner_id | UUID | 必须通过 API 身份和原生行校验 |
| source_key | text(64 hex) | 原始主图 SHA-256；owner 内唯一 |
| profile_hash | text(64 hex) | 确认后的整个 document hash，用于幂等/CAS |
| schema_version | text | 数据 schema 版本 1.0 |
| revision | integer | 初始 1，修订递增 |
| document | JSONB | profile、derived、photos、provenance、native_payload |
| approved_at | timestamptz | 最近一次入库/修订时间 |

`profile_revisions` 保存每个 revision 的完整快照与 hash。`catalog` view 关联原生状态，提取常用审美与温区字段，便于 SQL 查询。MVP 不把 AI 原始文本直接存 DB；它只在私有 workspace 的 raw_ai.json，DB 保留确认快照与模型/提示词版本。

### 单机模式的替身表（只在嵌入式数据库里）
没有 Wardrowbe 时，迁移 `0001_standalone_core.sql` 建两张精简替身，列名与上游对齐（2026-12-18 对照上游 `backend/app/models`），只保留本项目读写的列：

| 表 | 列 | 说明 |
|---|---|---|
| `public.users` | `id`、`email`、`display_name`、`created_at` | 单用户；首次使用时自动生成 owner |
| `public.clothing_items` | `id`、`user_id`、`upload_key`、`type`、`subtype`、`name`、`brand`、`tags`、`colors`、`primary_color`、`status`、`needs_wash`、`is_archived`、`favorite`、`notes`、`created_at`、`updated_at` | `upload_key` = 原始主图 SHA-256，`(user_id, upload_key)` 唯一，是幂等依据 |

两张表都带表注释 `wardrobe-intelligence standalone stand-in; not a Wardrowbe table`。迁移守卫和 `LocalItems` 都靠这条注释识别替身：真实 Wardrowbe 的表没有它，会被拒绝当成替身。`item_id` 由 `uuid5(owner, source_key)` 推导，中断后重放得到同一个 id；但归属判定以唯一约束为准，`db rebuild` 重建的行沿用 workspace 记录的原 id。

### 迁移记录
`wardrobe_intel.schema_migrations(version, name, applied_at)`。迁移文件在 `src/wardrobe_intel/storage/sql/`，按版本号顺序、整体一个事务应用；文件名含 `standalone` 的只在单机模式执行。

工作区侧的两个身份文件（见 03）：`workspace.json` 记录 workspace id 与单机 owner；`<data-dir>.wardrobe-intelligence.json` 记录该数据目录属于哪个 workspace。`state.json` 的 `target` 字段记录物品同步到了哪个后端（`pglite`/`postgres`），用于迁移时的跳过判断。

| 版本 | 文件 | 单机 | 接入 |
|---|---|---|---|
| 0001 | `0001_standalone_core.sql` | 应用 | 跳过（原生表已存在，禁止触碰） |
| 0002 | `0002_wardrobe_intel.sql` | 应用 | 应用（管理员执行 `db migrate --url`） |

### catalog 的检索语义
`db catalog` 与 `sql/queries.sql` 等价：owner 限定；默认排除已归档和待洗（`--include-unavailable` 才包含）；审美轴为 null 的单品**不会命中任何区间条件**——未评估不等于符合。风格条件要求亲和度 ≥ `--style-min`（默认 70）且该标签的证据置信度 ≥ 0.65。鞋和配饰没有温区，带温度条件的检索不会返回它们。

### Profile JSON 的主字段
| 路径（省略 analysis 前缀时为单品属性） | 类型 / 例子 | 来源与含义 |
|---|---|---|
| name | string | 用户确认的显示名称 |
| category | enum sweater/jeans/.../unknown | 物品类型；不确定保留 unknown |
| category_evidence | Evidence | 类别的置信度、证据和来源 |
| slot | top/midlayer/outerwear/bottom/onepiece/shoes/accessory/unknown | 主要穿着位置，必须与 `category` 相容（见下）；未来支持多角色 |
| colors | [{name,hex}] | 视觉估计色名和 #RRGGBB，非真实色度 |
| pattern | string/null | 纯色、条纹、格纹等，可空 |
| fit | string/null | 版型估计 regular/slim/oversized；无人体不推断合身 |
| silhouette | string/null | 外形、领型、长度等简述 |
| thickness | very_light/light/medium/heavy/very_heavy/unknown | 可见厚度级别，不是克重 |
| thickness_evidence | Evidence | 结构和细节证据 |
| lining | yes/no/unknown | 可见内衬；主图常未知 |
| material.construction | knit/woven/denim/leather_like/fleece/other/unknown | 可见构造 |
| material.fiber_guess | Fiber[] | 可能的成分，不确定可为空 |
| material.guess_evidence | Evidence | 对猜测提供依据 |
| material.label_composition | [{fiber,percent}] | 仅完整清晰主面料标签转录；总量约 100 |
| material.composition_label_text | string/null | 标签原文；不完整可只存文字 |
| brand_label / size_label | string/null | 仅标签转录，不代表真假或人体尺寸 |
| care_label_text | string/null | 洗标转录，尚未保证识别正确 |
| aesthetics | 五个 Axis 对象 | 连续审美坐标 |
| styles | [{tag,affinity,evidence}] | 多风格亲和度，0–100；未列不等于 0 |
| occasions | string[] | 可见风格推断的适合场合 |
| observations | string[] | 其他判断、异常与需复核内容 |
| review.* | Review | 人工确认开关、储位、价格/币种、原生 type override、温区和备注 |

**品类与穿搭位必须相容。** 牛仔裤/西裤/短裤/裙只能是 `bottom`；blazer/jacket/trench/coat/down_jacket 只能是 `outerwear`；连衣裙与套装是 `onepiece`；鞋是 `shoes`；包与配饰是 `accessory`；T 恤/Polo/衬衫是 `top`，毛衣/开衫/卫衣/背心可以是 `top` 或 `midlayer`；`other` 不限。**品类未知时 `slot` 必须是 `unknown`**——这类单品不推算温区、不进入搭配候选。已知品类但暂时不知道位置时 `slot` 可以留 `unknown`，同样不推算温区。

**证据必须指向真实存在的照片。** `photo_role` 只能引用本次实际 stage 过的角色（main/back/detail/label/care）；`approve` 会逐条检查，引用未上传的照片会直接拒绝。

`Evidence={source: visual|label|user|unknown, confidence: 0..1, detail: string, photo_role: main|back|detail|label|care|null}`。
`Axis={value: 0..100 的整数或 null, evidence: Evidence}`，未知 value 必须 confidence=0。置信度不是统计保证。人工修改轴时将 evidence.source 标成 user，并说明原因。审核人不要仅提高 confidence 来掩盖错误。

### 派生字段
`derived.temperature={min_c,max_c,source: heuristic|user|unknown,context}`，`seasons[]`，`care={state,instructions}`，`care_risks[]`，`storage_advice`，`review_flags[]`，`rule_version`。规则修改时产生新版本，先审核再修订，保留原有温区和规则版本。对无法识别类别，不强行算温区。

### 建议 P1 增量字段（未实装）
- `neckline, sleeve_length, rise, leg_shape, hem_length, closure, stretch, transparency, sheen, surface_texture, fabric_weight_gsm`；词典化或量化。
- `material_components[]`（shell/lining/filling/trim 分部）、`care_symbols[]`、`wash_max_c, dry_clean, tumble_dry, iron_max_c` 只有核对来源后才结构化；不明确保留 null。
- `location_id` 层级位置，`quantity` 不用于合并物品 ID，`condition_grade`（新旧与破损）、`purchase_at, currency, paid_amount, receipt_ref`。
- `availability` 由原生状态、待洗、出借、维修、归档等共同计算，不重复存 `needs_wash`。
- 独立 `playfulness`（甜美/童趣与年轻感并不完全一致）、`visual_weight`（视觉轻重）、`contrast`、`ornamentation`、`color_temperature`、`versatility`；避免一次添加过多高相关维度。

## 审美锚点

审美对象是衣服本身，不是穿着者的年龄、价值、身份或社会阶层。以下是初始 rubric，不是行业标准。0 与 100 是坐标端点，不是差与好。

| 轴 | 0 | 25 | 50 | 75 | 100 |
|---|---|---|---|---|---|
| maturity | 童趣、可爱 | 年轻休闲 | 年龄感中性 | 稳重干练 | 高度端庄 |
| visual_hardness | 轻柔、圆润、流动 | 柔和 | 混合 | 挺括、硬朗 | 强结构锐利 |
| premium_look | 非常基础随意 | 简单休闲 | 中性 | 考究克制 | 高度精致奢雅 |
| formality | 居家运动 | 休闲 | 通勤 | 商务 | 正式礼服 |
| physical_stiffness | 柔软垂坠 | 较软 | 中等 | 较挺 | 刚性结构 |

- 颜色是视觉软硬的一部分，不是硬规则：白色、奶油色常给低对比的柔和印象，但白色硬挺外套也可高硬度；深色薄针织可能柔软。
- 材质外观和版型应一起判断。牛仔、皮衣、风衣、夹克经常具结构感，但软洗牛仔和流动风衣例外。physical_stiffness 没有触摸/垂坠证据就留 null。
- premium_look 的证据：裁剪比例、针脚、表面细腻度/光泽、图案克制、辅料、状态、质感。贵品牌不自动加分，粗纹理不自动扣分。短裤、背心、毛衣都有高级和普通的设计。实际品牌、价格、真伪分别存档。
- maturity 不预测穿着者真实年龄；可爱元素和成熟轮廓可能共存，以主视觉为准。之后可将 playfulness 独立建模。

### 风格词表
`old_money` 老钱风（经典、克制、考究）；`quiet_luxury` 静奢（低调高质感）；`preppy` 学院；`minimalist` 极简；`smart_casual` 轻商务休闲；`business` 商务；`formal` 正装；`casual` 休闲；`streetwear` 街头；`workwear` 工装；`outdoor` 户外；`athleisure` 运动休闲；`gorpcore` 户外机能；`vintage` 复古；`romantic` 浪漫；`cute` 可爱。扩词须更新 schema、prompt 和版本，不依赖字符串自由增长。风格可以重叠，affinity 不是概率，总和不要求 100。

### 标注基准示例（虚构，仅用于对齐）
| 单品 | maturity | visual_hardness | premium_look | 主要风格 |
|---|---:|---:|---:|---|
| 米白绞花针织衫 | 63 | 18 | 84 | old_money, preppy |
| 深蓝直筒牛仔裤 | 42 | 77 | 50 | casual, workwear |
| 炭灰西裤 | 80 | 65 | 84 | business, old_money |
| 宽松印花 T 恤 | 20 | 40 | 30 | streetwear |
| 白色挺括西装 | 83 | 76 | 86 | business, formal |
| 简洁奶油色丝感衬衫 | 70 | 22 | 86 | quiet_luxury |

实际衣服必须按照片判断；表中的分数不应用作类别固定分数。先由你自己标注至少 30–50 件，包括反例、边界情况和你个人最喜欢的衣物，作为 few-shot 及留出测试集。对同一衣物不同照片评估轴的差异；模型升级前后比较 MAE、排名一致性和证据错误率。将你的审美坐标与“今天目标坐标”分离，个人化体现在目标和权重，也体现在你对模型标注的校正。
