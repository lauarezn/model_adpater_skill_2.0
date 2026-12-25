# kv-calculator — 昇腾 NPU KV Cache 容量计算器（工具化封装）

把 `app/` 网页计算器封装成以下几种可直接使用的形态：

| 形态 | 入口 | 用途 |
|---|---|---|
| 网页 | `app/index.html` | 交互式计算器：单卡 KV Cache/最大并发 + 部署规划 3 个 Tab |
| 单点命令行 | `tools/kv_estimate.mjs` | 一次算一个配置，出 Markdown / JSON |
| 部署规划命令行 | `tools/kv_plan.mjs` | 求最小卡数 / 给定卡数可行性 / 固定并发总 KV |
| MCP 服务 | `tools/mcp-server.mjs` | 给任意 MCP 客户端（IDE / Agent）当工具用 |
| 浏览器扩展 | `extension/` | Chrome 侧边栏常驻 |
| 平台注册源 | `query/kv_cache_headless.js` | 注册到 `PA.query` 的 `kv_cache` 源 |

以上形态共用同一套计算引擎（`app/js/engine/`），口径为 vLLM-Ascend
结构推导，**不是经验公式**，数值与网页逐字段一致。

## 环境要求

- Node.js ≥ 18（用到全局 `fetch`）
- 零依赖，不需要 `npm install`

## 快速开始

```bash
node tools/kv_estimate.mjs --list-models                    # 88 个模型 / 12 个厂商
node tools/kv_estimate.mjs --model DeepSeek-V4-Flash-0731   # 按模型参考部署算
node tools/kv_estimate.mjs --model Qwen3-32B --device A2 --tp 2 --dp 2 --json
```

部署规划（三种模式，详见下文「部署规划」）：

```bash
node tools/kv_plan.mjs --mode min_cards --model Qwen3-32B --vendor Qwen --device A2 --max-cards 8 --max-model-len 32768 --offline-weight
node tools/kv_plan.mjs --mode judge_given --model Qwen3-235B-A22B --vendor Qwen --device A3 --cards 4 --max-model-len 32768
node tools/kv_plan.mjs --mode fixed_concurrency --model Qwen3.6-35B-A3B --vendor Qwen --device 950DT --cards 4 --concurrency 16 --max-model-len 32768
```

输出示例：

```
**DeepSeek-V4-Flash** · 权重 `Eco-Tech/DeepSeek-V4-Flash-0731-w8a8` (w8a8) · 950DT / DP1TP8EP8
每卡权重 39.5986 GiB(checkpoint_actual, 118 个模块) · 输入 16,467 / 输出 1,024 tokens

| 指标 | 数值 |
|---|---|
| KV Cache Memory(每卡) | 41.0018 GiB |
| KV Cache Size | 3,573,616 tokens |
| Per Token Size | 18,500 B(18.07 KiB) |
| Max Concurrency(有效) | 64 |
| 并发扫描(纯 prefill / 纯 decode) | 305 / 315 |
| KV Cache 块数 | 18,591(block 128, 2,368,000 B/块) |
| 可容纳最长 token | 1,048,576 |

显存预算链(每卡):HBM 96.0000 − OS 4.2500 × util 0.9 = 82.5750 − 权重 39.5986 − non-torch 1.6621
 − NPU graph 0.2515 − 峰值激活 0.3125 = **41.0018 GiB**
```

## 命令行

```bash
node tools/kv_estimate.mjs --help
```

| 参数 | 说明 |
|---|---|
| `--model <名称>` | 模型名，支持模糊匹配；不在目录会列出候选 |
| `--weights <owner/repo>` | 权重仓库，决定量化格式；缺省按模型参考量化 |
| `--device <950DT\|950PR\|A2\|A3>` | 芯片；FP8/FP4 仅 950PR/950DT 支持，A2/A3 会回退 `w8a8` |
| `--tp / --dp / --ep <N>` | 并行策略；`--ep` 缺省 = TP×DP，三者互不自动反推 |
| `--num-npus <N>` | 卡数，缺省由 `DP×TP ÷ 每卡 die 数` 推导（A3 每卡 2 die） |
| `--input-len / --output-len <N>` | 负载长度（token） |
| `--max-model-len <N>` | 缺省取 config.json 的 `max_position_embeddings` |
| `--max-num-seqs / --max-num-batched-tokens <N>` | 服务参数；`max_num_seqs` 缺省 64（每 DP engine 槽位），网页端「服务参数」同样可填 |
| `--async-scheduling <on\|off>` | 异步调度开关，缺省按模型参考（开）；网页端「服务参数」同样可切 |
| `--util <0-1>` | `gpu_memory_utilization`，缺省 0.9 |
| `--spec <none\|mtp\|dspark>` `--spec-tokens <N>` | 投机解码；权重里没有 draft 权重时只能用 `none` |
| `--block-size <N>` | KV 块大小，缺省取模型参考部署 |
| `--quant <bf16\|w8a8\|fp8\|w4a8\|fp4>` | 覆盖量化格式（一般由权重仓库决定，不用手填） |
| `--kv-cache-memory <GiB>` | 手动指定每卡 KV 预算，跳过预算链（等价 vLLM `--kv-cache-memory`） |
| `--chat <chat\|none>` `--thinking <on\|off>` | 请求方式；DSV4 模板增量 +83 / +4 / 0 |
| `--weight-gb <GiB>` | 直接给定每卡权重，跳过 ModelScope 实读（离线可用） |
| `--json` | 输出 JSON（默认 Markdown 表格） |

### 每卡权重从哪来

默认从 ModelScope 读 safetensors header 求和——只按 Range 取 64 KiB 文件头，不下载权重本体，
约 3–5 秒，需要联网。ModelScope 偶发瞬时失败时自动退避重试 4 次；仍失败会报错并提示用
`--weight-gb`。要复现历史结论或离线跑，直接给 `--weight-gb`。

## 部署规划（kv_plan）

`tools/kv_plan.mjs` 复用同一套引擎，按物理卡枚举 TP/DP/EP 策略并逐组合走预算链与块池并发求解，
回答三类部署问题（缺省从 ModelScope 实读 checkpoint 权重；离线加 `--offline-weight`）：

| 模式 | 问题 | 关键参数 |
|---|---|---|
| `min_cards` | 最少几张卡能部署？ | `--max-cards`（默认 64） |
| `judge_given` | 现有 N 张卡放得下吗？ | `--cards`（必填） |
| `fixed_concurrency` | 支撑 N 并发需要多少卡 / 总 KV 多大？ | `--concurrency`（必填），`--cards` 可选（留空=搜索最小卡数） |

常用参数：

| 参数 | 说明 |
|---|---|
| `--model / --vendor / --weights` | 厂商 → 模型 → 权重仓库三级选择；不传 `--vendor` 时模型名精确匹配优先、模糊匹配唯一才接受 |
| `--quant <bf16\|w8a8\|fp8\|w4a8\|fp4>` | 手动精度；缺省自动跟随权重仓库量化 |
| `--device <950DT\|950PR\|A2\|A3>` `--hbm <GiB>` | 芯片与单 die HBM；缺省按芯片表自动匹配 |
| `--max-model-len` / `--input-len` / `--output-len` | 上下文与负载；input/output 都省略时按满上下文单请求评估 |
| `--util / --spec / --spec-tokens / --block-size` | 透传引擎参数 |
| `--offline-weight` / `--weight-full-gb <GiB>` | 离线权重估算（目录 `weightBytes` / 结构估算 / 手动总量），无网络时使用 |
| `--no-ep` | MoE 关闭专家并行（EP=0） |
| `--json` | 输出 JSON（默认 Markdown + 策略表） |

输出包含：可行/不可行结论、最佳策略（TP/DP/EP 与物理卡/die 数）、预算链（每卡：`HBM − OS × util − 权重 − 峰值激活 − non-torch = 可用 KV`）、
每请求 KV、块数、有效并发（总/每 rank）、Top 候选策略表、权重来源（`checkpoint_actual` / `offline_estimate`），
不可行时给出原因与最小可行卡数提示；固定并发模式额外给出每卡需求/容量/富余与部署总 KV/总容量/富余。

目录查询：`--list-vendors`、`--list-models [--vendor X] [--query Y]`、`--list-weights --model M`、`--list-devices`。

> 说明：规划失败时若单卡权重/激活/non-torch 超出预算，会直接标不可行；候选策略按
> 「可行优先 → `DP × min(每 rank 有效并发, 20)` 降序 → TP 降序 → 卡数少」排序。

## MCP 服务

零依赖 stdio JSON-RPC，工具列表：

**单点估算**

- `kv_estimate` — 参数与 CLI 同名（`model` / `device_type` / `tp` / `dp` / `ep` / `input_len` / `max_num_seqs` / `async_scheduling` / `kv_cache_memory_gb` / `weight_gb` …）
- `kv_list_models` — 目录（可按 `family` 或 `query` 过滤）

**部署规划（与 `tools/kv_plan.mjs` 同口径）**

- `kv_plan_min_cards` — 必填 `model`；返回 `min_cards`、`best_strategy`、`candidates`、`evaluated_strategies`
- `kv_plan_judge_given` — 必填 `model`、`cards`；返回 `feasible`、可行策略、`infeasible_reason`、`min_cards_hint`
- `kv_plan_fixed_concurrency` — 必填 `model`、`concurrency`；`cards` 可选；返回 `total_kv`（每卡需求/容量/富余、全卡总 KV/总容量）
- 目录：`kv_plan_list_vendors`、`kv_plan_list_models`、`kv_plan_list_weights`、`kv_plan_list_devices`

规划参数：`vendor` / `weights` / `quant` / `device_type` / `hbm` / `cards` / `max_cards` / `concurrency` /
`max_model_len` / `input_len` / `output_len` / `util` / `spec` / `spec_tokens` / `chat` / `thinking` / `block_size` /
`async_scheduling` / `kv_cache_dtype` / `expert_dtype` / `no_ep` / `offline_weight` / `weight_full_gb` 等。
无外网时务必传 `"offline_weight": true`（或 `"weight_full_gb"`）。

### 方式一：先 clone 一次（推荐）

```bash
git clone --depth 1 https://gitcode.com/lauare/agent_skill.git ~/agent-skill
```

```json
{
  "mcpServers": {
    "kv-cache-calculator": {
      "command": "node",
      "args": ["/Users/you/agent-skill/kv-calculator/tools/mcp-server.mjs"]
    }
  }
}
```

### 方式二：配置里只写仓库链接，首次启动自动拉取

不必手动 clone，把仓库地址写进配置即可（clone 到 `${XDG_CACHE_HOME:-$HOME/.cache}/agent-skill`，
已存在则跳过；clone 输出重定向到 `/dev/null`，不会污染 MCP 的 stdout 协议通道）：

```json
{
  "mcpServers": {
    "kv-cache-calculator": {
      "command": "sh",
      "args": [
        "-c",
        "d=\"${XDG_CACHE_HOME:-$HOME/.cache}/agent-skill\"; [ -d \"$d/kv-calculator\" ] || git clone --depth 1 https://gitcode.com/lauare/agent_skill.git \"$d\" >/dev/null 2>&1; exec node \"$d/kv-calculator/tools/mcp-server.mjs\""
      ]
    }
  }
}
```

实测启动耗时：冷启动（含 clone 1.9 MB）842 ms，热启动 93 ms。
Windows 下 `command` 改 `cmd`、`-c` 改 `/c`。

### 客户端配置文件位置

| 客户端 | 配置文件 |
|---|---|
| Claude Desktop | macOS `~/Library/Application Support/Claude/claude_desktop_config.json`；Windows `%APPDATA%\Claude\claude_desktop_config.json` |
| Cursor | `~/.cursor/mcp.json` |
| VS Code + Continue | `~/.continue/config.json` 的 `mcpServers` 段 |

改完重启（或重载）客户端，工具列表里即可看到上述估算与规划工具。

### 调用示例

`kv_estimate` 的 arguments 与 CLI 同名：

```json
{ "model": "DeepSeek-V4-Flash-0731", "device_type": "950DT", "tp": 8, "dp": 1, "ep": 8 }
```

```json
{ "model": "Qwen3-32B", "device_type": "A2", "tp": 2, "dp": 2, "weight_gb": 16.5651 }
```

返回 `KV Cache Memory(每卡)`、`KV Cache Size`、`Per Token Size`、有效并发与
prefill/decode 并发、KV 块数、可容纳最长 token，以及每卡显存预算链。

规划工具示例：

```json
{ "model": "Qwen3-32B", "vendor": "Qwen", "device_type": "A2", "max_cards": 8, "max_model_len": 32768, "offline_weight": true }
```

```json
{ "model": "Qwen3-235B-A22B", "vendor": "Qwen", "device_type": "A3", "cards": 4, "max_model_len": 32768 }
```

### 注意

- 需要本机 **Node ≥ 18**；这是本地进程（stdio），不能把仓库 URL 直接当 `command`。
- GitCode 只做静态托管，**跑不了服务**；要「纯 URL 调用」得自己部署 HTTP/SSE 版 MCP。
- 公开仓库，clone 不需要 token（推送令牌不要写进 MCP 配置）。
- 权重默认联网读 ModelScope；离线时传 `weight_gb`。

## 浏览器扩展

**直接用现成的包**（不必自己打）：`dist/kv-calculator-extension-1.0.0.zip`

```bash
unzip dist/kv-calculator-extension-1.0.0.zip -d kv-calculator-extension
```

打开 `chrome://extensions` → 开启开发者模式 → 「加载已解压的扩展程序」→ 选
`kv-calculator-extension/`（zip 内 `manifest.json` 在根目录）。

**从源码重新打包**：

```bash
node extension/pack.mjs      # 产物在 extension/build/
```

之后同样加载 `extension/build/`（或直接选 `extension/`，它通过符号链接引用 `app/` 和 `query/`）。
工具栏图标点击即开侧边栏，界面跟随系统深浅色。

包内只有运行必需文件：`manifest.json`、`background.js`、`sidepanel.html/js`、`app/`（页面 + 引擎）、
`query/kv_calculator.js`。扩展只申请 `sidePanel` 权限与 ModelScope 域名（权重实读用），
不读取任何页面数据。

> 这不是 `.crx`：Chrome 的 `.crx` 需在 `chrome://extensions` 里「打包扩展程序」由 Chrome 签发
> `.pem` 密钥才能生成。分发源码用 zip 即可；要给非开发者分发时再自行打 `.crx`。

## 网页

`app/index.html` 末尾引了 `../query/kv_calculator.js`，所以静态服务根要指到 `kv-calculator/`：

```bash
python3 -m http.server 8765 --bind 127.0.0.1
# http://127.0.0.1:8765/app/index.html
# 嵌入模式：?embed=1&theme=light|dark
```

### 视图 Tab（单卡估算 / 部署规划）

结果区顶部有 4 个可切换 Tab：

| Tab | 用途 | 输入 |
|---|---|---|
| 单卡 KV Cache / 最大并发 | 原有单配置估算、显存构成与并发视图 | 左侧表单全部参数 |
| 求最小卡数 | 从 1 卡起枚举 TP/DP/EP，找最小可行配置 | 最大搜索卡数（默认 32） |
| 给定卡数可行性 | 判定 N 卡是否放得下并给可行策略/最小卡数提示 | 卡数 |
| 固定并发总 KV | 固定并发下每卡/全卡 KV 需求与容量 | 并发数；卡数可选（留空=搜索最小） |

- 规划 Tab 复用左侧选择的模型、权重仓库、芯片、量化、上下文与服务参数；**并行字段 TP/DP/EP 由规划工具自动枚举**
  （TP 需整除 world 与 attention_heads，EP 默认 TP×DP），可勾选「关闭专家并行（EP=0）」；不提供 PP。
- 权重默认从 ModelScope checkpoint 实读；规划结果给出结论、最佳策略、预算链、权重来源、KV/并发指标、
  Top5 候选策略表和警告，不可行时给出原因与最小可行卡数提示。
- 规划与 `tools/kv_plan.mjs` 同口径（`js/views/planner.js` 负责浏览器端计算与渲染）。

## 平台注册源

`query/kv_cache_headless.js` 按仓库既有的 `PA.query.register` 约定，注册 id 为
`kv_cache`（不覆盖页面已有的 `memory`），**不依赖计算器页面是否打开**：

```js
PA.query.get('kv_cache').get_context();          // { ready, models, families }
PA.query.get('kv_cache').list_models();          // 目录
await PA.query.get('kv_cache').estimate({ model: 'DeepSeek-V4-Flash-0731', tp: 8, dp: 1, ep: 8 });
```

`estimate` 返回 Promise；其余为同步。要求先载入 `query/core.js`（`PA.query` 总线）。

## 目录结构

```
app/                      index.html + assets + js（引擎零 DOM，Node 可直接 require；js/views/planner.js 为网页规划 Tab）
query/                    core.js（PA.query 总线）、kv_calculator.js（slim 契约）、kv_cache_headless.js
tools/kv_core.mjs         计算内核：目录解析、权重实读、评估
tools/kv_estimate.mjs     单点估算 CLI
tools/kv_plan.mjs         部署规划 CLI（min_cards / judge_given / fixed_concurrency）
tools/kv_plan_core.mjs    部署规划内核（与网页 planner.js 同口径）
tools/mcp-server.mjs      MCP stdio 服务（估算 + 规划工具）
tools/embed-demo.html     iframe 嵌入 + postMessage 联动示例
extension/                MV3 扩展壳 + pack.mjs
dist/                     预打包的扩展 zip（可直接解压加载）
SKILL.md                  Agent 技能说明（调用口径与回答规范）
```

## 口径与注意事项

- 容量按 GiB（2^30）计；量化字节口径 `bf16=2`、`w8a8/fp8=1`、`w4a8/fp4=0.5`。
- 并发有三组数：**有效并发**（受 `max_num_seqs` 封顶）、**纯 prefill**、**纯 decode**；DP>1 时按 `Σ DP` 展示。
- 名义预算链与 vLLM 实测通常差约 1%，这是**容量估算**，最终以启动日志为准。
- FP8/FP4 在 A2/A3 上不生效（引擎会拒绝，CLI 侧回退 `w8a8`）。
- 不提供 PP（固定 1）；TP/DP/EP 三个字段互相独立，不自动联动。
- 部署规划（`kv_plan.mjs` / 网页规划 Tab）与单点估算共用引擎与 GiB 口径；规划时 TP/DP/EP 由工具枚举，
  权重默认 checkpoint 实读，离线用 `--offline-weight` / `--weight-full-gb`（网页端当前仅实读）。

## 上游与同步

`app/` 与 `query/` 来自同一套计算引擎的网页端代码。上游更新后需要重新同步这两个目录。

本仓库在上游基础上追加了**网页版部署规划 Tab**（`app/js/views/planner.js`，以及 `index.html` / `assets/style.css` / `js/app.js` 的 Tab 接入）
与**部署规划 CLI/MCP**（`tools/kv_plan.mjs` / `tools/kv_plan_core.mjs` 及 `tools/kv_core.mjs`、`tools/mcp-server.mjs` 的规划支持）；
从上游同步时注意保留这些追加文件与接入代码。

上游维护纪律：**改任何公式必须重跑 `node ../../test/kv-calculator/golden.mjs` 对拍**
（需要 `kv-cache-analyse` Python 源仓库）。本仓库只做封装，不改引擎公式。
