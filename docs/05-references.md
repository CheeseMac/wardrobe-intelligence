# 05 | 参考项目与上游源码定位

核对日期：2026-12-17。以下为网页/源码查阅，不表示已运行这些项目。main 分支会变化，实际开发必须 pin release/commit。

## 主依赖：Wardrowbe
- 项目：https://github.com/Anyesh/wardrowbe
- 架构、Compose、AI 配置：https://github.com/Anyesh/wardrowbe/blob/main/README.md
- 批量上传接口（`bulk_create_items` / `upload_keys` / `skip_ai`）：https://github.com/Anyesh/wardrowbe/blob/main/backend/app/api/items.py
- 衣物标签 schema（`ItemTags`, `ItemUpdate`, `ItemResponse`）：https://github.com/Anyesh/wardrowbe/blob/main/backend/app/schemas/item.py
- ORM（`ClothingItem`, `ItemImage`）：https://github.com/Anyesh/wardrowbe/blob/main/backend/app/models/item.py
- 原生服务（`ItemService`, duplicate, update）：https://github.com/Anyesh/wardrowbe/blob/main/backend/app/services/item_service.py
- 用户信息：https://github.com/Anyesh/wardrowbe/blob/main/backend/app/api/users.py
- 搭配基础 slot 逻辑：https://github.com/Anyesh/wardrowbe/blob/main/backend/app/utils/clothing.py
- 参考源码索引（第三方生成说明，仅辅助定位、以实际源码/OpenAPI 为准）：https://deepwiki.com/Anyesh/wardrowbe/7.1-items-api
- 推荐架构源码索引：https://deepwiki.com/Anyesh/wardrowbe/5.3-outfit-generation-logic

Wardrowbe 核心代码仓库显示 MIT License。本文包没有复制上游源码，只按接口约定和模型设计新写适配代码。如果后续 fork 上游，保留其许可及版权声明。

2026-12-18 复核：`backend/app/models/item.py`（`ClothingItem`、`ItemImage`）与 `backend/app/models/user.py`（`User`）的列定义，用于对齐单机模式替身表的列名，见文档 02。

## 嵌入式数据库：PGlite
- 项目：https://github.com/electric-sql/pglite （MIT License）
- 文档：https://pglite.dev/docs/
- 线协议 socket 层：https://github.com/electric-sql/pglite/tree/main/packages/pglite-socket
- 本项目锁定 `@electric-sql/pglite` 0.6.3（内置 PostgreSQL 19.0）与 `@electric-sql/pglite-socket` 0.3.4，见 `src/wardrobe_intel/pglite_host/package.json`。

**为什么不用 `py-pglite`。** 评估过 Python 封装 [wey-gu/py-pglite](https://github.com/wey-gu/py-pglite)（0.5.3），读源码后放弃，原因：
1. 数据库只在内存里（`new PGlite()` 不带数据目录），进程退出即丢，不能当开发数据库；
2. 生成的 `package.json` 用 `^0.3.0` 这样的浮动范围，装不到当前版本，也无法锁定；
3. 清理逻辑会按进程名**全局**终止所有 `pglite_manager.js` 进程，多个会话同时使用时会误杀；
4. 启动时会 `chdir` 到工作目录并从那里解析依赖。

于是改为仓库自带 80 行的宿主脚本与 Python 侧的进程管理（`storage/pglite.py`），版本锁定、数据落盘、只管理自己启动的进程。若日后 `py-pglite` 补齐这些能力，可以把宿主实现换掉而不影响其它代码（存储层只依赖 `connect()` 产出的 psycopg 连接）。

## 后续搭配算法
- 爱搭衣：https://github.com/Cb1019-mb/ai-da-yi — 规则过滤、加权多维评分、HSV 配色、知识库；仓库显示 MIT，若移植实现应保留版权/许可。本文包只借鉴架构思想。
- wardrobe-ai：https://github.com/Huilin-Feng/wardrobe-ai — 先确定性候选排名再 LLM 解释、温度/场合/颜色分项。其公开 README 解释了短名单策略。未确认可复用的开源许可，因此仅作思想参考，不复制代码。
- OutfitDB：https://github.com/chentzuyuan/OutfitDB — 根据用户数据学习温度、场合及审美倾向的路线；此处仅作为后续研究参考，复用前查清许可和模型适用范围。

## 外部规范
- 实际衣物标签与制造商护理说明是洗护事实来源；规则仅作保守的风险/收纳提醒。不同国家或地区的标签符号可能不同。若要扩展为洗标符号识别器，应选定规范与授权（例如 GINETEX）并做实物标注验证。
- Pydantic：https://docs.pydantic.dev/latest/
- HTTPX：https://www.python-httpx.org/
- PostgreSQL JSON 类型：https://www.postgresql.org/docs/current/datatype-json.html
- Psycopg：https://www.psycopg.org/psycopg3/docs/
