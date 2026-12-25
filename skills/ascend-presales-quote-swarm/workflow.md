# Workflow: 需求分析 → 方案选码 → 确定性计价 → 报价审核

## Overview

```mermaid
graph TD
  A[Leader: Pre-flight 依赖检查] --> B{依赖是否可用?}
  B -- 缺失且用户不继续 --> Z[终止并报告缺失项]
  B -- 可用 / 用户接受降级 --> C[requirement-analyst<br/>需求结构化]
  C --> G1{槽位门禁<br/>必填项有值或 UNKNOWN<br/>且有原文证据}
  G1 -- 不通过 --> C
  G1 -- 通过 --> D[solution-architect<br/>方案 + 服务编码]
  D --> G2{选码门禁<br/>编码均在目录<br/>必选项齐全}
  G2 -- 不通过 --> D
  G2 -- 通过 --> E[Leader: 确定性计价<br/>build_quote_from_codes]
  E --> G3{算术门禁<br/>金额 = 人天 × 单价<br/>合计 = 各行之和}
  G3 -- 不通过 --> E
  G3 -- 通过 --> F[quote-auditor<br/>报价审核]
  F --> G4{Verdict}
  G4 -- KICKBACK --> D
  G4 -- PASS --> H[Leader: Final Report]
```

## Detailed Steps

### Step 0 — Pre-flight：依赖检查

- **Executor**: Leader
- **Input**: [dependencies.yaml](dependencies.yaml)
- **Action**: 逐项确认 `python3` 可用、`data/quote_services.json` 存在且非空、`data/quote_config.json` 中的 LLM 连接可用。把缺失项按 `required` 分类报告给用户。
- **Output**: 预检报告（可用 / 缺失 / 降级影响）
- **Serial / Parallel**: 串行
- **Quality gate**: 用户明确同意继续或终止；Agent 不自行决定 go/no-go。缺少 LLM 配置时不得进入 Step 2。

### Step 1 — 需求结构化

- **Executor**: `requirement-analyst`
- **Input**: 客户需求原文或需求文件解析文本、客户名称（可选）
- **Action**: 按七类槽位抽取事实，每个值附原文证据；无法确认的标 `UNKNOWN`，前后矛盾的标 `CONFLICT`；同时输出一段面向客户的需求分析结论（概述 / 范围与边界 / 关键约束 / 报价风险）。
- **Output**: 需求槽位表 + 冲突与缺口 + 待确认问题 + 需求分析结论（格式见角色文件 Output Schema）
- **Serial / Parallel**: 串行，后续步骤依赖本步输出
- **Quality gate**: 七类槽位全部出现；每个有值槽位都有原文证据；待确认问题 ≤ 8 条。不满足则重派一次，仍不满足则标记 `[需求结构化不完整]` 并进入 Step 2，由方案角色显式声明未覆盖项。

### Step 2 — 方案与选码

- **Executor**: `solution-architect`
- **Input**: Step 1 槽位表、服务目录全集、可选的模型适配参考
- **Action**: 撰写五章节技术方案；从目录中选择服务编码，并为每个编码写明对应槽位与理由；检查必选项覆盖。
- **Output**: 技术方案 markdown + 服务编码表 + 候选未选列表 + 未覆盖项
- **Serial / Parallel**: 串行
- **Quality gate**: `codes` 非空；所有编码存在于目录；每个编码有槽位映射与理由；部署类需求包含 `45SC0115`，环境搭建包含 `45SC0112`，迁移评估包含 `42SC0121`；算力规模 ≥2 台（含 A2/A3/650/850 等）必须包含 `45SC0121`（2 台）或 `45SC0122`（3 台及以上/跨交换机/集群）（以目录实际内容为准）。不通过则带具体失败原因重派，最多 2 次。

### Step 3 — 确定性计价

- **Executor**: Leader（调用本地函数，不经过 LLM）
- **Input**: Step 2 的服务编码数组、`price_per_day`
- **Action**: 调用 `skills/presales-end2end/llm_client.py` 的 `build_quote_from_codes(codes, price_per_day)`，其口径与 `server.py` 的 `_build_quote_from_codes` 一致；按 `days × price_per_day` 生成明细与合计，并生成中文大写金额。
- **Output**: 计价明细 `items[]`（含 `implementation` 实施内容与 `deliverables` 交付物）、`total_days`、`total_amount`、`total_amount_cn`
- **Serial / Parallel**: 串行
- **Quality gate**: `items` 与 `codes` 一一对应；无目录外编码；每行 `amount == days × price_per_day`；`total_amount == Σ amount`；每行必须有非空 `implementation` 和至少一项 `deliverables`。任一不满足即停止流程并报错，不允许把错误数字交给审核角色。

### Step 4 — 报价审核

- **Executor**: `quote-auditor`
- **Input**: Step 2 方案与编码、Step 3 计价明细、原始需求与槽位表、服务目录
- **Action**: 按八类检查逐项核对（含重复、超范围、实施内容与交付物可验收性），输出问题分级与结论。只标记，不改稿、不重算。
- **Output**: 核对清单 + 问题列表 + `PASS` / `KICKBACK`
- **Serial / Parallel**: 串行
- **Quality gate**: 结论只能取 `PASS` 或 `KICKBACK`；任一 `BLOCKER`（含重复计费、目录外编码、算术不一致）存在时结论必须是 `KICKBACK` 并指明回退 Step 2。回退累计最多 2 次；仍为 `KICKBACK` 则转人工复核，流程不自动放行。

### Step 5 — Final：输出报价评审报告

- **Executor**: Leader
- **Input**: Step 1–4 的全部输出
- **Action**: 组装最终报告；`PASS` 时给出可直接交付的报价方案，`KICKBACK` 超限时给出并列的“方案版本 / 审核意见”并标注需人工裁决。Leader 不修改任何角色结论。
- **Output**: 报价评审报告（格式见下）

#### Final Report Format

```markdown
# 昇腾 AI 使能服务报价评审报告

## 概要
<客户、需求一句话、报价结论、合计金额>

## 需求结构化结果
<槽位表摘要 + 关键 UNKNOWN / CONFLICT>

## 技术方案
<Step 2 方案正文>

## 报价明细
| 编码 | 服务项 | 人天 | 单价(元) | 金额(元) | 实施内容 | 交付物 |
|---|---|---|---|---|---|---|
| ... | ... | ... | ... | ... | ... | ... |

合计：<total_days> 人天 / ¥<total_amount>
大写：<total_amount_cn>

## 审核结论
- Verdict: PASS | KICKBACK | HUMAN-REVIEW
- 已核对项：<核对清单摘要>
- BLOCKER：<逐条列出，若无写“无”>
- MAJOR / MINOR：<逐条列出>

## 待确认问题
<来自需求分析师的待确认问题，按对报价的影响排序>

## 分歧记录（如有）
- 方案角色主张：...
- 审核角色意见：...
- 需人工裁决的点：...
```

## Acceptance Criteria

- 三个角色均返回符合各自 `## Output Schema` 的输出，无格式错误。
- 最终报告包含概要、需求结构化结果、技术方案、报价明细、审核结论、待确认问题六个部分。
- 报价明细中不存在目录外编码，且每行金额与合计通过算术校验。
- 审核结论为 `PASS`，或明确记录回退次数并转 `HUMAN-REVIEW`，不存在“有 BLOCKER 却 PASS 放行”的情况。
- 方案与审核角色意见不一致时，分歧原样保留在报告中，未被 Leader 抹平。
