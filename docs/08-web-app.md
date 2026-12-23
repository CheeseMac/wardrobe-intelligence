# 08 | Web 应用（v0.5.0）

手机拍照 → 后台分析 → 网页审核 → 入库筛选，全部在一台机器上跑：一个进程、一个工作区、一个嵌入式数据库。**这是单用户的个人应用，不是多用户服务。**

## 启动

```bash
# 首次使用：准备一个工作区（已有工作区则跳过）。.wardrobe 已被 .gitignore 排除。
uv run wardrobe-intel --workspace .wardrobe stage ./my-photos
uv run wardrobe-intel --workspace .wardrobe sync --apply

# 可选的单用户登录：设置后登录页要求用户名 + 密码（密码哈希写入 web-auth.json）
uv run wardrobe-intel --workspace .wardrobe web-user set msh

# 启动界面（Waitress，默认只监听 127.0.0.1:8765）
uv run wardrobe-intel --workspace .wardrobe web
```

- **密码登录**：`web-user set <用户名>` 交互输入两次密码（至少 8 位），只保存 Werkzeug scrypt 哈希（`<workspace>/web-auth.json`，权限 0600），不保存明文；每次登录时重读该文件，改密码或 `web-user clear` 立即生效、无需重启。`web-user status` 查看当前设置。脚本里可用 `web-user set msh --password-stdin`。
- **访问令牌（备用）**：没有设置密码时登录页只要求访问令牌（启动输出里打印，也存在 `<workspace>/web-token`）；设置了密码后，令牌仍可在登录页的“使用访问令牌登录”里使用。两者都是这一个人的凭据。
- 启动输出在设置了密码后不再打印令牌（可用 `web-token` 文件查看）。

手机访问：让手机和电脑在同一个**可信私有网络**里（Tailscale、WireGuard、家庭内网）。需要监听非回环地址时：

```bash
WEB_ALLOW_REMOTE=1 uv run wardrobe-intel web --host 0.0.0.0
```

默认拒绝非回环绑定；公网访问请走下面的 HTTPS 反向代理，不要把 8765 端口直接暴露出去。

## 公网 / 反向代理部署（单用户）

应用保持只监听回环地址，由 nginx 提供 HTTPS 并转发。可以挂在子域名（`https://wardrobe.example.com/`），也可以挂在同源其它服务的路径前缀下（如 `https://example.com/wardrobe/`）——后者不需要新证书，只需要给应用传 `X-Forwarded-Prefix`：

```nginx
location = /wardrobe { return 301 /wardrobe/; }
location /wardrobe/ {
    proxy_pass http://127.0.0.1:8765/;   # 末尾的 / 会去掉前缀，应用靠下面的头重建 URL
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Prefix /wardrobe;
}
```

- 应用用 Werkzeug `ProxyFix` 读取 `X-Forwarded-Prefix`；页面链接、静态样式、照片地址、登录后的跳转都会自动带上前缀。
- 会话 cookie 名为 `wardrobe_session`（同源多应用不冲突）；HTTPS 下设置 `WEB_COOKIE_SECURE=1` 让 cookie 只走 HTTPS。
- 反向代理模式下的 systemd 环境变量示例：`DB_BACKEND=pglite`、`PGLITE_PORT=54329`（固定回环端口，便于其它命令附着备份）、`WEB_COOKIE_SECURE=1`、`WEB_THREADS=4`。
- 管理命令（如更换密码）要与服务工作区一致：`runuser -u <服务用户> -- <venv>/bin/wardrobe-intel --workspace <工作区> web-user set <名>`。
- 备份：网页“导出”随时可下；命令行 `backup` 在服务运行时需带与服务相同的 `PGLITE_PORT`（附着到常驻数据库宿主）再执行。

## 页面

| 页面 | 做什么 |
|---|---|
| 采集 `/capture` | 一件衣服多张照片（主图 + 背面/纹理/成分标/洗标，选图后即时预览），或相册批量导入（每张一件）；导入后自动进分析队列 |
| 审核 `/review` | 只列出真正待处理的物品（待批准、待同步、新版本待审）；顶部三项计数；卡片带状态标签、任务进度与失败原因；单件或批量“同步入库” |
| 审核详情 `/review/<key>` | 左侧照片（可点缩略图切换），右侧编号分区：基本信息 / 审美坐标 / 标签核对 / 模型识别依据；**审美滑杆固定 5 档（0/25/50/75/100）+“不确定”**，模型的连续值（如 63）通过“保留模型原值”原样保留；补拍证据图；重新分析；已批准/已入库的档案只读；草稿未生成时显示进度、失败原因与“重新分析” |
| 衣橱 `/` | 照片优先的卡片网格；按名称、**品类（下拉）**、**风格（下拉）**、温度、成熟度、硬朗度、贵气度筛选，条件可折叠；可含已归档/待洗 |
| 详情 `/items/<id>` | 大图、适穿温度、风格标签、带色块的颜色、审美坐标刻度条、洗护与收纳、待确认项、修订历史、导出单件 JSON |
| 任务 `/jobs` | 队列状态；失败的可以手动重试 |
| 导出 `/export` | 下载完整备份包（见下） |

## 界面设计

- **风格**：“静奢 / 杂志感”——象牙纸底色、高反差衬线标题、发丝线、大图优先。标题字体是内置的 Cormorant Garamond（SIL OFL 1.1，许可文件在 `src/wardrobe_intel/web/static/fonts/OFL.txt`），中文回落到系统宋体（iOS 的 Songti SC、Android 的 Noto Serif CJK、Windows 的华文宋体/中宋），正文用系统黑体。不依赖任何外部字体或 CDN，离线可用。
- **深色 / 浅色**：默认跟随系统；右上角按钮可手动切换，选择记在浏览器 `localStorage`（`wi-theme`）。两套颜色来自同一组设计令牌（`light-dark()`），旧浏览器不支持时固定为浅色。浅色下衣橱缩略图使用正片叠底，让白底平铺图融进纸色；深色下不叠底，避免压暗照片。
- **中文文案**：`wardrobe_intel.web.labels` 把品类、穿搭位、厚度、风格、面料、状态、任务、证据来源等代码翻译成中文（Jinja 过滤器 `zh`、`pct`、`photo_role`，函数 `phase_label`、`style_names`、`temp_range`）。未登记的新代码原样显示（下划线换空格），不会让页面出错。新增代码时在 `labels.LABELS` 补一行即可。
- **手机**：宽度 ≤ 760px 时导航变为底部标签栏（衣橱 / 采集 / 审核 / 任务 / 导出），适配刘海屏安全区；卡片两列，表单单列。
- **渐进增强**：`static/app.js` 只负责图片预览、详情大图切换和外观切换；禁用 JavaScript 时所有表单照常可用。

## 分析队列

- 任务存在 `<workspace>/jobs.sqlite3`，**进程重启后自动恢复**：上次中断的 `running` 任务会回到队列。
- 每个任务最多重试 3 次，最后一次的错误原因保留在任务行里（审核页和任务页都能看到）。
- 单进程单 worker：PGlite 只允许一个写者，队列就不再假装并发。
- 队列只调用现有的 `workflow.analyze` / `workflow.reanalyze`，没有第二套分析逻辑。
- 视觉模型未配置时任务错误会明确提示缺少 `AI_BASE_URL` / `AI_VISION_MODEL`；在环境（或 `.env`）配置后重启服务，再点“重新分析”。

## 补拍与“新版本”

1. 在审核页选择角色（背面/细节/成分标/洗标）上传证据图 → 存在 `items/<key>/evidence/`，**已批准的档案不受影响**。
2. 点“重新分析”：把全部照片（含新证据）交给模型，结果写到 `profile.next.json`。
3. 在“审核新版本”页里核对、改动、批准：数据库追加一个修订（比较并交换，保留历史），本地快照同步更新，证据图并入 `photos/`。

## 备份、导出与恢复

```bash
uv run wardrobe-intel --workspace .wardrobe backup ./wardrobe-backup.zip
uv run wardrobe-intel restore ./wardrobe-backup.zip --to ./wardrobe-restored
```

备份包含：`workspace.json`（身份）、全部衣物目录（照片/草稿/批准快照/证据）、数据库里的物品行、当前档案、**全部修订历史**，以及分析队列里尚未完成的任务。恢复只允许到空目录，且只支持单机（`pglite`）备份；恢复使用目标目录自己的新数据库，**不会读取 `PGLITE_DATA_DIR`/`PGLITE_PORT`**。接入模式的衣柜用 `migrate`/`sync` 重新同步到 Wardrowbe。网页的“导出”下载的是同一份包。

## 门槛与写保护

- 所有写操作要求会话内的 CSRF 令牌；单次请求上限 64 MB。
- 已批准、已入库的档案不能在旧草稿页修改；要做修改请走“新版本”。
- 页面同步（单件/批量）直接写入数据库，重复点击是幂等的。

## 安全边界

- 单用户登录（密码哈希或访问令牌）+ 签名会话 cookie（HttpOnly、SameSite=Lax，HTTPS 下可 Secure-only）；媒体路由只提供五个固定照片名，且必须登录。
- 不提供任意 SQL 接口；`db query` 是给本机管理员的命令行工具，不要接到 Web 上。
- 数据库只由本进程打开（页面加载快）；此时其它命令可 `PGLITE_PORT=<端口>` 附着，端口在启动输出里。
- 公网部署：只通过 HTTPS 反向代理访问，应用本身只监听 `127.0.0.1`；不要把 8765 端口或 PGlite 端口暴露到公网，也不要接多用户。

## 尚未验收

- **真实视觉模型**：2026-12-24 用 deepseek-flash（DeepSeek 官方接口，开发机直连）实测 3 张单品图全部通过结构校验，输出为中文，单件 15–30 秒。**未验收**：多图（主图 + 成分标 / 洗标）与标签 OCR、30–50 件人工标注基准、识别准确率。经服务器本机 new-api 网关调用同一模型由部署脚本做冒烟测试，结果记在部署台账。
- 模型不设 `AI_MAX_TOKENS`：它的“思考”计入输出，实测单张图输出 2400–4600 token，设小会返回空正文（此时任务错误会直接说明原因）。
- **真实衣物 30–50 件**：未采集；识别准确率、标签 OCR、滑杆与人工标准的一致性都需要你的真实照片后再评估。
- 多用户、并发：不在范围内，也不建议把 PGlite 用作多用户生产库。
