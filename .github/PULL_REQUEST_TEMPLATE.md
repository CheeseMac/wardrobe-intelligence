## 这个 PR 做什么

<!-- 一两句话；关联的 issue 写 `Closes #123` -->

## 改动类型

- [ ] 新功能
- [ ] 修复
- [ ] 文档
- [ ] 重构 / 格式化（不改行为）
- [ ] 测试 / CI

## 自查

- [ ] `pytest` 全绿（包括 `tests/storage/` 里在真实 PostgreSQL（PGlite）上跑的测试）
- [ ] `ruff check src tests examples` 与 `ruff format --check src tests examples` 全绿
- [ ] 新行为有测试；碰了存储层的话，单元测试和真实数据库测试都有
- [ ] 文档已同步；做过的验证已追加到 `docs/07-verification-log.md`
- [ ] 没有引入真实照片、个人数据、凭据（`git status` 已确认）
- [ ] 符合 CONTRIBUTING.md 的“设计底线”

## 没有验证的部分

<!-- 如实写：哪些路径只过了 mock、哪些环境没跑过 -->
