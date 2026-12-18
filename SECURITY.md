# 安全策略

## 支持范围

项目处于 Alpha，只对 `main` 分支的最新提交提供修复。

## 这个项目里什么属于敏感信息

| 信息 | 位置 | 泄露后果 |
|---|---|---|
| 衣物照片、成分标/洗标照片 | 工作区（默认 `./workspace`） | 暴露个人物品、尺码、居住线索 |
| 衣物档案、购买价格、存放位置 | 工作区与数据库（默认 `./workspace/pglite-data`） | 个人消费与生活习惯 |
| 模型原始输出 | 工作区的 `raw_ai.json` | 可能包含照片中的文字 |
| AI 服务密钥 | `.env` 的 `AI_API_KEY` | 被盗刷 |
| Wardrowbe 令牌、owner UUID | `.env` 的 `WARDROWBE_TOKEN` / `WARDROWBE_USER_ID` | 以你的身份操作衣橱 |
| 数据库连接串 | `.env` 的 `DATABASE_URL`、`db migrate --url` 的参数 | 数据库被访问 |

这些都已被 `.gitignore` 排除（`.env*`、`workspace/`、`pglite-data/`），但**忽略规则不是防线**：提交前请自己确认 `git status` 里没有上述内容。出现密钥时先吊销再清理历史。

## 内置的防护

- 远端视觉接口默认关闭：`ALLOW_REMOTE_VISION` 未显式为 `true` 时拒绝非回环地址；远端地址必须是 HTTPS。
- 命令行错误输出不打印请求体、响应体、令牌、URL、连接串。
- 嵌入式数据库只监听 `127.0.0.1`，固定凭据 `postgres/postgres`——**不要**把端口转发或暴露到不可信网络。
- `db reset` 需要显式 `--yes`，且只删除能确认为 PGlite 数据目录的路径。
- 单机模式的替身表带标记，不会把真实的 Wardrowbe 数据库误当成单机数据库。

## 报告漏洞

请**私下**反馈，不要公开提 issue：

1. 优先使用 GitHub 的 *Report a vulnerability*（仓库 Settings → Code security → Private vulnerability reporting 开启后可用）；
2. 或通过维护者的 GitHub 主页所列的联系方式。

请包含：受影响的版本或 commit、复现步骤、影响评估。会在 3 天内确认收到，7 天内给出处理计划。请不要在实际用户的衣橱数据上做破坏性验证。

## 范围之外

- 使用者自行把 `db serve` 或开发端口暴露到公网。
- 第三方模型服务如何处理你发送的照片（见各自的服务条款）；本项目默认不发照片到远端。
- Wardrowbe 自身的安全问题请向其仓库反馈。
