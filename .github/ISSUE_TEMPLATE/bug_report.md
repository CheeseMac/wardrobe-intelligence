---
name: 报告问题
about: 某件事坏了、结果不对、文档与实际不符
title: "[Bug] "
labels: ["bug"]
body:
  - type: markdown
    attributes:
      value: |
        感谢反馈。**请不要粘贴照片、`.env` 内容、令牌或数据库连接串**；路径里的用户名请自行打码。
  - type: textarea
    id: what-happened
    attributes:
      label: 发生了什么
      description: 期望的结果与实际的结果。
    validations:
      required: true
  - type: textarea
    id: steps
    attributes:
      label: 复现步骤
      placeholder: |
        1. `wardrobe-intel --workspace … sync --apply`
        2. …
    validations:
      required: true
  - type: dropdown
    id: backend
    attributes:
      label: 运行模式
      options:
        - 单机模式（DB_BACKEND=pglite，默认）
        - 接入模式（DB_BACKEND=postgres + Wardrowbe）
    validations:
      required: true
  - type: textarea
    id: status
    attributes:
      label: "`wardrobe-intel db status` 的输出"
      render: shell
  - type: input
    id: python
    attributes:
      label: Python 版本
      placeholder: "3.12.10"
    validations:
      required: true
  - type: input
    id: node
    attributes:
      label: Node.js 版本（单机模式需要）
      placeholder: "24.13.0"
  - type: input
    id: os
    attributes:
      label: 操作系统
      placeholder: "Windows 11 / Ubuntu 24.04 / macOS 15"
    validations:
      required: true
  - type: input
    id: version
    attributes:
      label: 项目版本（commit 或 tag）
    validations:
      required: true
