# 贡献指南

感谢你愿意改进这个项目。先读 [README](README.md) 和[开发指南](docs/06-development-guide.md)；用编码 Agent 协作的话，[AGENTS.md](AGENTS.md) 列出了必须保持的系统约束。

## 如何参与

- **报告问题**：用 issue 模板，附上复现步骤、`wardrobe-intel db status` 的输出（去掉路径里的用户名等隐私）、Python / Node 版本。**不要**贴照片、`.env`、令牌或连接串。
- **提新功能**：先开 issue 讨论再写代码，避免方向不一致。
- **提 PR**：小而聚焦，一个 PR 一件事；标题用 Conventional Commits（`feat:` / `fix:` / `docs:` / `test:` …）。

## 开发流程

```bash
uv sync --extra dev
uv run wardrobe-intel db install
uv run pytest
uv run ruff check src tests examples && uv run ruff format --check src tests examples
```

PR 需要满足：

1. 测试通过，包括 `tests/storage/` 里在真实 PostgreSQL（PGlite）上跑的集成测试。
2. 新行为有测试；碰了存储层的，单元测试和真实数据库测试都要有。
3. `ruff check` 与 `ruff format --check` 全绿。
4. 行为变化同步到文档；做过的验证追加到 [docs/07-verification-log.md](docs/07-verification-log.md)。
5. 不包含任何真实衣物照片、个人数据、凭据。

## 设计底线

PR 不应破坏这些约束（理由见 [docs/01](docs/01-architecture.md)）：

- 未经人工批准的档案不写数据库。
- 外观推断、标签转录、人工确认三者不混用；模型不能输出猜测的成分比例或洗涤指令。
- 审美坐标是中性位置，不是好坏评分。
- 不绕过登记接口直接写原生表；单机模式的替身表守卫不能去掉。
- 默认不把照片发到远端。

## 安全问题

不要公开提 issue，按 [SECURITY.md](SECURITY.md) 私下反馈。

## 许可证与贡献条款

本仓库公开可见，但**保留所有权利**，目前没有对外授予任何使用许可（见 [LICENSE](LICENSE)）：可以阅读、可以在 GitHub 上 fork，但不能复制、分发、修改或用于商业目的。作者计划将来把它做成服务，最终许可证届时再定。

正因为如此，合并外部贡献需要你先授予维护者必要的权利。提交 PR 即表示你确认：

- 贡献内容是你原创的，或你有权提交；
- 你授予项目维护者永久、不可撤销、在全球范围内免许可费的权利，可以使用、修改、再许可（包括商业利用）你的贡献——这样维护者将来更换许可证或提供服务时不会被卡住；
- 你保留自己贡献的著作权。

如果你不同意这些条款，请不要提交 PR；也欢迎先开 issue 讨论。
