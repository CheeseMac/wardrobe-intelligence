# 08 | 本地 Web 应用（v0.4.0）

手机拍照 → 后台分析 → 网页审核 → 入库筛选，全部在一台机器上跑：一个进程、一个工作区、一个嵌入式数据库。**这是单用户的本地应用，不是多用户服务。**

## 启动

```bash
# 首次使用：准备一个工作区（已有工作区则跳过）
uv run wardrobe-intel --workspace wardrobe stage ./my-photos
uv run wardrobe-intel --workspace wardrobe sync --apply

# 启动界面（默认只监听 127.0.0.1:8765）
uv run wardrobe-intel --workspace wardrobe web
```

启动输出里有访问地址和**访问令牌**（也存在 `<workspace>/web-token`，权限设为仅本人可读）。浏览器打开后输入令牌即可。令牌只用于本机/私有网络内的这一个人。

手机访问：让手机和电脑在同一个**可信私有网络**里（Tailscale、WireGuard、家庭内网）。需要监听非回环地址时：

```bash
WEB_ALLOW_REMOTE=1 uv run wardrobe-intel web --host 0.0.0.0
```

默认拒绝非回环绑定，就是防止把数据库界面（以及衣物照片）暴露到公网。

## 页面

| 页面 | 做什么 |
|---|---|
| 采集 `/capture` | 一件衣服多张照片（主图 + 背面/细节/成分标/洗标），或相册批量导入（每张一件）；导入后自动进分析队列 |
| 审核 `/review` | 草稿列表：缩略图、状态、分析任务进度与失败原因 |
| 审核详情 `/review/<key>` | 照片与字段并排；品类/穿搭位/厚度/颜色/风格；**审美滑杆固定 5 档（0/25/50/75/100）+“不确定”**；保存草稿、批准；补拍证据图；重新分析（只生成待审核的新版本） |
| 衣橱 `/` | 缩略图网格；按名称、风格、温度、成熟度、硬朗度、贵气度筛选；可含已归档/待洗 |
| 详情 `/items/<id>` | 批准后的完整档案、派生温区/洗护/收纳、待确认项、修订历史、导出单件 JSON |
| 任务 `/jobs` | 队列状态；失败的可以手动重试 |
| 导出 `/export` | 下载完整备份包（见下） |

## 分析队列

- 任务存在 `<workspace>/jobs.sqlite3`，**进程重启后自动恢复**：上次中断的 `running` 任务会回到队列。
- 每个任务最多重试 3 次，最后一次的错误原因保留在任务行里（审核页和任务页都能看到）。
- 单进程单 worker：PGlite 只允许一个写者，队列就不再假装并发。
- 队列只调用现有的 `workflow.analyze` / `workflow.reanalyze`，没有第二套分析逻辑。

## 补拍与“新版本”

1. 在审核页选择角色（背面/细节/成分标/洗标）上传证据图 → 存在 `items/<key>/evidence/`，**已批准的档案不受影响**。
2. 点“重新分析”：把全部照片（含新证据）交给模型，结果写到 `profile.next.json`。
3. 在“审核新版本”页里核对、改动、批准：数据库追加一个修订（比较并交换，保留历史），本地快照同步更新，证据图并入 `photos/`。

## 备份、导出与恢复

```bash
uv run wardrobe-intel --workspace wardrobe backup ./wardrobe-backup.zip
uv run wardrobe-intel restore ./wardrobe-backup.zip --to ./wardrobe-restored
```

备份包含：`workspace.json`（身份）、全部衣物目录（照片/草稿/批准快照/证据）、数据库里的物品行、当前档案，以及**全部修订历史**。恢复只允许到空目录，且只支持单机（`pglite`）备份；接入模式的衣柜用 `migrate`/`sync` 重新同步到 Wardrowbe。网页的“导出”下载的是同一份包。

## 安全边界

- 令牌登录 + 签名会话 cookie；媒体路由只提供五个固定照片名，且必须登录。
- 不提供任意 SQL 接口；`db query` 是给本机管理员的命令行工具，不要接到 Web 上。
- 数据库只由本进程打开（页面加载快）；此时其它命令可 `PGLITE_PORT=<端口>` 附着，端口在启动输出里。
- 手机端不要把端口转发到公网；需要远程就用私有网络（Tailscale/WireGuard/SSH 隧道）。

## 尚未验收

- **真实视觉模型**：接口、配置（`AI_BASE_URL`/`AI_VISION_MODEL`/`ALLOW_REMOTE_VISION`）、用量记录都已就绪，但本次交付没有可用的模型凭据，因此**真实识别质量未验收**。配置好后用 `wardrobe-intel reanalyze <前缀>` 或网页上的“重新分析”验证。
- **真实衣物 30–50 件**：未采集；识别准确率、标签 OCR、滑杆与人工标准的一致性都需要你的真实照片后再评估。
- 多用户、并发、公网部署：不在本轮范围，也不建议把 PGlite 用作多用户生产库。