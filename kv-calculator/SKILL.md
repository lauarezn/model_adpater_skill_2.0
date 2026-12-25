---
name: kv-cache-calculator
description: 计算昇腾 NPU 上的 KV Cache 容量、最大并发与显存构成。当用户询问某个大模型（DeepSeek / Qwen / GLM / Kimi / MiniMax 等）在特定芯片与并行策略（TP/DP/EP）下的 KV Cache Memory、每 token 字节数、可支撑并发数、能否放下某长度的上下文，或需要对比不同并行/量化/芯片方案时调用本技能。数据与前端计算器同源（vLLM-Ascend 口径，非经验估算）。
---

# KV Cache 容量计算器（昇腾 NPU）

调用 kv-calculator 的无头 CLI，直接给出 KV Cache Memory / KV Cache Size / Per Token Size / 最大并发 / 显存构成。

计算引擎与网页版（`app/`）是同一份代码，口径为 vLLM-Ascend 结构推导，结果与页面逐字段一致。

## 路径

工具在仓库根的 `tools/`，页面与引擎在 `app/`（两者必须同级）。在仓库根直接执行即可：

```bash
node tools/kv_estimate.mjs --help
```

从别处调用时先指向仓库根：

```bash
export KV_CALC_ROOT=<仓库根>            # 含 tools/ 与 app/ 的目录
node "$KV_CALC_ROOT/tools/kv_estimate.mjs" --model DeepSeek-V4-Flash-0731
```

需要 Node ≥ 18，无需 npm install（零依赖）。

## 用法

```bash
# 1) 看有哪些模型（10 厂商 / 96 模型，含默认量化与权重仓库）
node "$KV_CALC_ROOT/tools/kv_estimate.mjs" --list-models

# 2) 按模型参考部署直接算（缺省 = 该模型官方参考配置）
node "$KV_CALC_ROOT/tools/kv_estimate.mjs" --model DeepSeek-V4-Flash-0731

# 3) 指定芯片与并行策略
node "$KV_CALC_ROOT/tools/kv_estimate.mjs" --model Qwen3-32B --device A2 --tp 2 --dp 2

# 4) 指定上下文长度与并发槽位
node "$KV_CALC_ROOT/tools/kv_estimate.mjs" --model DeepSeek-V4-Pro --tp 8 --input-len 65536 --max-num-seqs 128

# 5) 手动指定每卡 KV 预算（等价 vLLM --kv-cache-memory），跳过预算链
node "$KV_CALC_ROOT/tools/kv_estimate.mjs" --model DeepSeek-V4-Flash --kv-cache-memory 20

# 6) 结构化输出（给脚本或其他 agent 消费）
node "$KV_CALC_ROOT/tools/kv_estimate.mjs" --model Kimi-K2 --json
```

## 参数要点

| 参数 | 说明 |
|---|---|
| `--model` | 模型名，支持模糊匹配；不在目录会列出可选值 |
| `--weights` | 权重仓库 `owner/repo`，决定量化格式（缺省按模型参考量化） |
| `--device` | `950DT` / `950PR` / `A2` / `A3`；FP8/FP4 仅 950PR/950DT 支持 |
| `--tp/--dp/--ep` | 并行策略；`--ep` 缺省 = TP×DP，改 TP/DP 不会自动反推 |
| `--num-npus` | 卡数，缺省由 `DP×TP ÷ 每卡 die 数` 推导（A3 每卡 2 die） |
| `--input-len/--output-len` | 负载长度；`--chat/--thinking` 控制模板 token 增量（DSV4 +83 / +4 / 0） |
| `--spec` `--spec-tokens` | MTP / DSpark 投机；权重里没有 draft 权重时只能用 `none` |
| `--kv-cache-memory` | 手动 KV 预算（GiB），跳过 `(HBM−OS)×util − 权重 − 激活 − non-torch` 推导 |
| `--weight-gb` | 离线直接给定每卡权重，跳过 ModelScope 实读 |
| `--json` | 输出 JSON（默认 Markdown 表格） |

## 每卡权重从哪来

默认从 ModelScope 读 safetensors header 求和（仅 Range 取 header，不下载权重本体，约 3–5 秒）。
ModelScope 偶发瞬时失败时 CLI 会自动退避重试（4 次）；仍失败则报错并建议 `--weight-gb`。
不联网或需要复现历史结论时，用 `--weight-gb <GiB>` 直接给定。

## 回答用户时

- 先给 **KV Cache Memory（每卡）**、**KV Cache Size**、**Per Token Size**、**最大并发**，再按需展开显存预算链。
- 并发要说明口径：`有效并发`（受 `max_num_seqs` 封顶）、`纯 prefill`、`纯 decode` 三个数不同；DP>1 时按 `Σ DP` 展示。
- 量化格式由权重仓库决定，不要手填：`bf16=2`、`w8a8/fp8=1`、`w4a8/fp4=0.5`。
- 结果按 GiB(=2^30) 计；名义预算链与 vLLM 实测通常差约 1%，要如实说明这是容量估算，最终以启动日志为准。
- 用户问「放不放得下」时，对照 `可容纳最长 token` 与 `KV Cache Memory`，并指出是否需要改 `--kv-cache-memory` 或调低 `max_model_len`。

## 对比方案

对每个候选配置各跑一次 CLI（换 `--device` / `--tp` / `--weights` / `--kv-cache-memory`），把 `KV Cache Memory`、`最大并发`、`每卡权重` 汇成一张表对比。勾选多个 TP 组合时依次执行即可。

## 不要做

- 不要凭经验公式自己算 KV Cache —— 一律走 CLI。
- 不要假设 FP8/FP4 在 A2/A3 可用（引擎会拒绝）。
- 不要手工改引擎源码里的公式；改公式必须重跑 `node $KV_CALC_ROOT/test/kv-calculator/golden.mjs` 对拍。
