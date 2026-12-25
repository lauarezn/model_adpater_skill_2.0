---
name: ascend-presales-quote-swarm
description: |
  3-role sequential pipeline (requirement analyst → solution architect → quote auditor) that turns a customer requirement into an auditable Ascend AI enablement service quote.
  Use when a presales engineer needs a service quote with a technical plan, defensible service-code selection, and compliance review before customer delivery.
  Do NOT use for pure model or hardware selection without pricing, or for editing the layout of an existing quote.
version: "0.1"
kind: swarm-skill
roles:
  - id: requirement-analyst
    kind: ai_agent
    purpose: 把客户需求原文抽成可核对的结构化槽位，标注证据与缺口，不做选型也不做报价。
    skills: []
    tools: []
  - id: solution-architect
    kind: ai_agent
    purpose: 基于需求槽位撰写技术方案，并只从服务目录中挑选服务编码，不计算金额。
    skills: [ascend-presales-recommend]
    tools: []
  - id: quote-auditor
    kind: ai_agent
    purpose: 审核服务编码、必选项、人天与金额一致性，给出 PASS 或 KICKBACK，不重算也不改稿。
    skills: []
    tools: []
---

# 昇腾 AI 使能服务报价评审团队

这是一个 Pattern C 串行流水线：需求分析 → 方案与选码 → 确定性计价 → 报价审核。它解决单 Agent 一次性产出时最容易出现的三类问题：漏掉必选评估项、编造目录外服务编码、以及让模型自己算金额导致数字不可复核。

## Workflow

0. **Pre-flight：依赖检查** — 读 [dependencies.yaml](dependencies.yaml)，逐项确认 `python3`、服务目录文件 `data/quote_services.json`、LLM 配置 `data/quote_config.json` 是否可用。把缺失项按 `required` 分类报告给用户，由用户决定是否继续；Agent 不自行决定 go/no-go。

1. **需求结构化** — 由 `requirement-analyst` 执行。输入客户需求原文（或需求文件解析后的文本），输出结构化槽位表、原文证据、冲突与缺口、待确认问题。此阶段不出现任何服务编码、人天或金额。质量门禁：必填槽位（业务场景、目标模型、算力规模、部署环境、配套需求）要么有值，要么显式标为 `UNKNOWN`；任何槽位都必须附原文证据。

2. **方案与选码** — 由 `solution-architect` 执行。输入第 1 步槽位表与服务目录全集，输出技术方案 markdown 与服务编码数组。质量门禁：`codes` 非空、全部存在于目录、每个编码都有选择理由并映射回槽位；涉及模型部署或环境搭建时必须包含对应必选项。不通过则带具体原因重派一次。

3. **确定性计价** — 由 Leader 执行，不经过任何 LLM。调用 `skills/presales-end2end/llm_client.py` 的 `build_quote_from_codes(codes, price_per_day)`（其口径与 `server.py` 的 `_build_quote_from_codes` 一致），按 `days × price_per_day` 生成明细与合计。质量门禁：`items` 与 `codes` 一一对应、无目录外编码、每行 `amount == days × price_per_day`、合计等于各行之和。

4. **报价审核** — 由 `quote-auditor` 执行。输入方案、编码、计价明细、原始需求与槽位表，输出逐项核对清单、问题列表与结论。质量门禁：结论只能是 `PASS` 或 `KICKBACK`；`KICKBACK` 必须列出至少一条 `BLOCKER` 级问题并指明回退到第 2 步。同一轮最多回退 2 次，仍不通过则转人工复核。

5. **最终报告** — 由 Leader 汇总。输出技术方案、报价明细、合计金额与中文大写、审核结论与遗留问题。审核角色与方案角色意见不一致时，Leader 原样并列呈现，不自行裁决。

## Roles

| id | Purpose | When dispatched | Input | Key dependencies | Role file |
|---|---|---|---|---|---|
| requirement-analyst | 需求结构化 | 每次运行，第一步 | 客户需求原文 / 文件解析文本 | 无 | [roles/requirement-analyst.md](roles/requirement-analyst.md) |
| solution-architect | 方案与选码 | 第 1 步通过后；审核回退时重派 | 槽位表 + 服务目录 | `ascend-presales-recommend`（可选） | [roles/solution-architect.md](roles/solution-architect.md) |
| quote-auditor | 报价审核 | 计价完成后；不参与选码 | 方案 + 编码 + 计价明细 + 原始需求 | 无 | [roles/quote-auditor.md](roles/quote-auditor.md) |

> 派发每个 teammate 前，先读取对应角色文件并提取 `## Inline Persona for Teammate` 段落，原样粘贴进派发提示词。多数宿主不会为 teammate 自动加载角色文件。

## Files

| File | What it contains | When to read |
|---|---|---|
| [workflow.md](workflow.md) | Mermaid 流程图、分步协议、门禁规则、最终报告格式 | 首次派发前 |
| [bind.md](bind.md) | 资源上限、团队级行为约束、失败与降级处理 | 触达限制或处理失败时 |
| [roles/\*.md](roles/) | 各角色身份、成功标准、输出契约、内联 Persona | 派发对应 teammate 前 |
| [dependencies.yaml](dependencies.yaml) | 启动依赖与降级说明 | 启动时 Step 0 |
| [scripts/workflow.py](scripts/workflow.py) | 可执行 SwarmFlow 编排：四个门禁、审核回退、确定性计价 | 以 SwarmFlow 模式运行时 |
