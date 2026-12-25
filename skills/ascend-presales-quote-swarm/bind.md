# Execution Guardrails

## Resource Constraints

| Item | Limit | Reason |
|---|---|---|
| `max_parallel_teammates` | 1 | Pattern C 串行流水线，同一时刻只有一个角色在工作 |
| `total_wall_clock_budget` | 8 min | 覆盖需求分析、方案生成、最多两轮审核回退与计价 |
| `total_token_budget` | 120k tokens | 三角色加两轮回退的上限，防止单角色耗尽上下文 |
| `per_role_token_budget` | 40k per role | 方案角色输出最长，其余角色按同一上限约束 |
| `audit_rounds` | 2 | 审核回退次数上限，超过转人工复核 |

## Behavioral Constraints

- **Leader 只做编排与确定性计算**：Leader 负责预检、派发、调用计价函数、汇总报告；不撰写方案、不挑选服务编码、不替审核角色下结论。
- **阶段隔离**：每个阶段只能读取上游输出，不得修改上游产物。方案角色对槽位表有异议时，只能在“未覆盖项”中注明，不能回写。
- **金额唯一来源**：所有金额来自 `build_quote_from_codes`，任何角色输出中的金额数字都不具备权威性；审核角色只校验、不重算覆盖。
- **审核独立性**：审核角色不参与方案生成，不得因“方案整体合理”降低 `BLOCKER` 标准。
- **分歧处理**：方案角色与审核角色意见冲突时，Leader 在报告中并列呈现双方原文与证据，不裁决、不平均、不删改。
- **数据边界**：客户需求与报价数据仅在本地处理，不发送到未配置的外部服务；LLM 连接仅使用 `data/quote_config.json` 中配置的地址。
- **禁止编造**：任何角色都不得输出目录中不存在的服务编码、服务名或金额。

## Failure Handling

### (a) Teammate failure

| Failure mode | Response |
|---|---|
| 角色超时 | 原样重派一次；第二次仍超时，在报告中标记 `[ROLE MISSING — 超时]` 并把流程转 `HUMAN-REVIEW`，不得跳过审核直接交付 |
| 输出不符合 Output Schema | 附上 schema 与“上次输出格式不合法”的说明重派一次；第二次仍不合法，标记 `[ROLE MISSING — 格式错误]` 并转人工 |
| 审核角色拒绝给结论 | 重派时重申 Boundary 中的 Mandatory 规则；仍拒绝则标记 `[AUDIT INCONCLUSIVE]`，报告中标为 `HUMAN-REVIEW` |
| 方案角色返回空 codes | 视为选码门禁失败，带“未匹配到任何服务”重派一次；仍为空则终止并提示补充需求信息 |

### (b) Input over-scale degradation

| Trigger condition | Degraded mode |
|---|---|
| 需求原文超过 12,000 字 | 先由需求分析师分段提炼再合并槽位表；若仍超限，只保留与模型、算力、部署、配套需求相关的段落，并在报告注明截断范围 |
| 服务目录为空或文件缺失 | 流程阻塞：Leader 必须停止并报告，不得用记忆中的编码替代 |
| LLM 配置缺失或不可用 | 流程阻塞：只能输出需求结构化结果与人工报价建议，不得伪造方案与金额 |
| 依赖 `ascend-presales-recommend` 不可用 | 降级运行：方案角色跳过模型适配交叉验证，在报告中标注“模型适配未经清单校验” |
| 审核回退达到 2 次仍 KICKBACK | 转 `HUMAN-REVIEW`，并列输出方案版本与审核意见，不自动放行 |

### Escalation rules

- 任一 `BLOCKER` 未闭环且回退次数用尽，报告标题标记 `HUMAN-REVIEW`，不得标记 `PASS`。
- 超过 `total_wall_clock_budget` 时停止新派发，输出已有部分结果并标记 `INCOMPLETE: 超出时间预算`。
- 超过 `total_token_budget` 时停止新派发，等待在途角色返回后输出部分结果并标记 `INCOMPLETE: 超出 token 预算`。
- 计价函数报错（目录缺失、编码全不匹配）时立即终止，不进入审核阶段。
