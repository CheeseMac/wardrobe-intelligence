---
name: 功能建议
about: 新能力、新字段、新检索方式，或改进现有行为
title: "[Feature] "
labels: ["enhancement"]
body:
  - type: textarea
    id: problem
    attributes:
      label: 想解决什么问题
      description: 先说场景，再说方案。
    validations:
      required: true
  - type: textarea
    id: proposal
    attributes:
      label: 你设想的做法
    validations:
      required: true
  - type: textarea
    id: alternatives
    attributes:
      label: 考虑过的其它做法
  - type: checkboxes
    id: principles
    attributes:
      label: 与项目底线的核对
      description: 见 CONTRIBUTING.md 的“设计底线”。
      options:
        - label: 我已阅读设计底线；这个建议不要求“未经批准的档案入库”、“让模型输出猜测的成分或洗涤指令”，也不要求绕过登记接口写原生表。
          required: true
  - type: textarea
    id: involvement
    attributes:
      label: 你是否愿意提交 PR
