---
name: vllm-ascend-0.30.0 部署与调优 Skill
description: 面向 vllm-ascend 0.30.0(0.30.0rc1/rc2)的部署与调优 skill, 按场景自动生成性能最优、可直接复制的 vllm serve 启动脚本。含环境变量/参数表、PD分离/HIXL、KV量化、已知坑。
trigger: 用户要求"生成最优部署脚本 / 部署 vllm-ascend 模型 / vllm 调优模板 / 0.30 部署"时使用。
---

# vllm-ascend 0.30.0 部署与调优 Skill

> **目标版本**: vllm-ascend **0.30.0** (0.30.0rc1 / rc2) 
> **平台**: 华为 Atlas 800I A2 (910B) / 800I A3 (910C, RoCE) / 300I Duo (310P) / 950PR
> **引擎**: V1 默认; 新模型推荐 `VLLM_USE_V2_MODEL_RUNNER=1`
> **旗舰模型**: DeepSeek-V4.1 · GLM-5.3 · GLM-5.3-Flash · Qwen3.8-2x
> **输入**: 场景 (模型架构/量化/卡数/序列长度/混部或分离/并发-SLA)
> **输出**: 一段**可直接运行**的 `vllm serve` 启动脚本 (环境变量 + 启动参数 + additional-config)

---

## 一、如何用本 Skill 生成最优部署脚本(流程)

1. **确认场景信息**(缺项按默认推断, 并在 MANIFEST 标注"推断"):
   | 维度 | 取值示例 |
   |---|---|
   | 模型架构 | dense / MoE / MLA(DeepSeek) / 多模态(VL) / DeltaNet(混合线性) |
   | 量化 | BF16 / W8A8 / W8A8_DYNAMIC / W4A8 / C8 / FP8 |
   | 卡数 & 型号 | 8×910B(A2) / 16×A2 / 16×A3(A3 RoCE) / 310P Duo / 多机 32-64 卡 |
   | 部署形态 | 单机单实例 / DP 多实例 / PD混部 / PD分离 |
   | 序列长度 | 8k / 32k / 131k(128k) / 198k / 262k / 1M |
   | 目标 | 高吞吐 / 低时延(TTFT/TPOT) / 长上下文 |

1.5. **模型事实检索(必做, 在选基线之前)**:
    - **一次 Grep 搜索整个 `ref/` 目录**(禁止逐文件搜、禁止首个命中即停): pattern 为模型名及去版本号变体(如 `GLM-5.3-Flash` 同时搜 `GLM-5.3`、`glm53`)。`ref/` 约 830 行 / 7 个文件, 目录级 Grep 与单文件搜索同一次调用, 返回全部命中的 file:line。
    - 对**每个**命中文件, Read 命中行所在的**章节**(而非全文)。同一模型多文档命中是常态且**互补**: `perf_baseline_30` = 实测参数/运行点, `deploy_scripts` = 生产命令/KV 配置, `model_guides` = 新模型上线指南(镜像 tag/补丁/专项开关), `case_notes` = 踩坑与**模型无关约束**(如 §1 "MTP+FlashComm1 的 tp/(K+1) 整除"——凡锚点含投机解码, 此约束无条件叠加), `flags`/`envvars` = 参数语义与出处。
    - **多文档取值冲突时按权威度裁决**: `perf_baseline_30`(实测基线) > `deploy_scripts`(生产命令) > `model_guides` > 其他; 模型无关约束不参与裁决, 无条件叠加。
    - **命中** → 以实测记录为**锚点**, 以下事实**直接采用, 优先级高于名称/场景推断**: 模态(modality)、投机方法与 `num_speculative_tokens`、模型专属 flag、专用镜像 tag、tool-call/reasoning parser、实测运行点。
    - **锚点与本次场景冲突时**(如硬件/卡数/量化不同): 保留模型架构事实(模态/投机/专属 flag), 仅重算并行与资源类参数(TP/DP/卡号/运行点)。
    - **未命中** → 按名称/场景兜底推断, 并在输出 MANIFEST 中标注"**名称推断(未经实测确认)**"。

2. **选基线**: 到 `baselines/` 匹配最接近的干净模板(优先级: 形态 > 量化 > 架构)。**每个基线文件头部注释写了适用条件(含负向门控), 场景不满足时跳过该基线而非照抄**; 规则见 `baselines/README.md`。
3. **生成脚本**: 拷贝模板, 修改 `MODEL_PATH`/`TP`/`DP`/卡号(`ASCEND_RT_VISIBLE_DEVICES`)/端口/IP。**输出时必须给出完整可复制脚本, 不留 `...` 占位**(未知项用清晰注释标出)。
4. **核对 0.30 差异**: 对照 `version_notes/0.30.0.md` 与 `ref/flags.md`:
   - **内联 JSON 参数在 0.30 CLI 上已废弃**(严格镜像/310P 会直接报错), 需改点号下划线形式, 见 version_notes §三;
   - 0.23 时代的 env 开关(MLAPO/NZ/FUSED_MC2/FlashComm1)优先写 `--additional-config`;
   - `enable_mlapo` 默认 true → **非 MLA 模型必须显式 `false`**。
5. **验证 & 调优**: 启动后用 `diagnostics/` + `tuning/` 闭环(7 步调优见 `tuning/perf_tuning.md`)。

### 1.6 输出格式(固定 MANIFEST 头 + 完整脚本)

回答结构固定为四段, 顺序不可调换:

**① 场景**: 一行摘要, 形如 `模型: X | 架构: MoE | 量化: W8A8 | 硬件: 2×A2(16 卡) | 形态: PD分离 | 序列: 128k | 目标: 低 TTFT`。

**② 事实溯源(MANIFEST 表)**: 四列 `事实 | 取值 | 来源 | 类型`。
  - 类型列只允许三种值: `锚点(实测)` / `锚点(生产命令)` / `锚点(指南)` / `名称推断(未经实测确认)`。
  - 示例行: `投机方法 | dspark K=5 | ref/perf_baseline_30.md §3.1 | 锚点(实测)`
  - 示例行: `并行 | TP8+EP | ref/deploy_scripts.md §3 | 锚点(生产命令)`
  - 示例行: `gpu-memory-utilization | 0.90 | 场景推断 | 名称推断(未经实测确认)`

**③ 生成脚本**: 一段完整 bash 代码块, **不得出现 `...` 省略**; 未知项用 `# TODO:` 注释标明待填。

**④ 调参与验证**: 3~6 条要点, 至少包含一条排障方向 + 一条上线前验证(`bash diagnostics/env_check.sh`, P90 TTFT/TPOT 达标)。

> MANIFEST 里**每条非推断取值都必须写来源文件+章节**; 任何锚点事实被丢弃必须给出用户配置的具体出路。

---

## 二、基线文件索引 (baselines/)

| 文件 | 适用场景 | 核心开关 |
|---|---|---|
| `env_base.sh` | 一切部署的**通用环境变量块**(必选) | PYTORCH_NPU_ALLOC_CONF, HCCL_BUFFSIZE, TASK_QUEUE_ENABLE, HCCL_OP_EXPANSION_MODE |
| `glm53_flash_mrv2.sh` | **GLM-5.3-Flash** 单机 8 卡 W4A8, 256k, V2 model runner | `VLLM_USE_V2_MODEL_RUNNER=1`, mtp=3, jemalloc |
| `glm53_flash_2node.sh` | **GLM-5.3-Flash** 双机 2×8 卡 W8A8 (DP2×TP8) | data-parallel-address, deepseek_mtp=2, 多机网卡四件套 |
| `glm53_moe.sh` | **GLM-5.3** 大 MoE (W8A8, 多机 DP4×TP16+EP) | DYNAMIC_EPLB, enable_flashcomm1, MTP |
| `deepseek_v4_1_flash.sh` | **DeepSeek-V4.1-Flash** A2/A3, dspark 投机 + engram | 专用镜像 tag, `VLLM_ASCEND_APPLY_DSV4_PATCH`, dspark=5 |
| `deepseek_mla.sh` | DeepSeek 系 MLA 通用 (V3/V3.2/V4) | enable_expert_parallel, deepseek_mtp, MLA 优化 |
| `qwen38_dense_a2.sh` | **Qwen3.8-27B** 单机 8 卡, DP4×TP2 | qwen3_5_mtp=3, `--no-scheduler-reserve-full-isl` |
| `dense_mlm.sh` | dense 通用 (Qwen3 系列 / Llama) | FULL_DECODE_ONLY, chunked prefill |
| `moe_w8a8.sh` | MoE + W8A8 通用基线 | enable_expert_parallel, FUSED_MC2, multistream_overlap_shared_expert |
| `quant_w8a8.sh` | W8A8 单实例增强态 (NZ + KV-NZ + 权重预取) | weight_nz_mode, enable_kv_nz, weight_prefetch_config |
| `quant_w4a8.sh` | W4A8 单实例 (GLM-5.x-w4a8, 198k) | --quantization ascend, KV 预留经验 |
| `moe_w8a8c8.sh` | W8A8C8 + DSA-CP (C8 稀疏) | enable_dsa_cp, enable_sparse_sfa_c8/li_c8 |
| `kv_cache_quant.sh` | **KV Cache 量化** (C8 / FAKQuant / TurboQuant-C4) | kv_cache_quant 相关 additional-config |
| `long_seq.sh` | 长序列 128k/198k/262k/1M | max-model-len, KV pool, 显存预留 |
| `kv_offload.sh` | KV 打满 → CPU/DRAM 卸载 | OffloadingConnector |
| `pd_mixed.sh` | PD混部单进程 + 池化, **仅 prefix 命中率>0** | AscendStoreConnector |
| `pd_sep_p.sh` / `pd_sep_d.sh` | PD分离 P/D 实例 (A2, MooncakeConnectorV1) | kv_producer / kv_consumer |
| `glm53_1m_pd_p.sh` | **1M 超长上下文** PD分离 P 实例 (2 节点×16 卡, PP=2) | prefill-cp 1 / decode-cp 8, 超时放大 |
| `a3_hixl_pd.sh` | **A3 PD分离 + 0.30.0rc2 HIXL/ADXL 传输** | `ASCEND_LOCAL_COMM_RES`, `ASCEND_GLOBAL_RESOURCE_CONFIG` |
| `moe_eplb.sh` | 多机大规模 MoE 动态 EPLB | DYNAMIC_EPLB, eplb_config, W8A8 |
| `310p_duo.sh` | Atlas 300I Duo (310P) 单机部署 | 0.30 CLI 新写法, 架构必须 aarch64 镜像 |

见 `baselines/` 下每个文件顶部的"适用/为什么"注释。

---

## 三、已知坑快查 (完整版见 diagnostics/error_catalog.md)

| 错误关键字 | 根因 | 对策(0.30) |
|---|---|---|
| `unrecognized arguments` / JSON 解析失败 | **0.30 CLI 废弃内联 JSON 参数**(严格镜像/310P 必现) | 改点号下划线形式(见 version_notes §三), 勿照抄 0.23 脚本 |
| `Failed to initialize AdxlEngine, status: 503900` | rc2 底层切 HIXL/ADXL, A3 自动生成 roce 端点失败 | 配 `ASCEND_LOCAL_COMM_RES='{"version":"1.3"}'` + `ASCEND_GLOBAL_RESOURCE_CONFIG` 限定 uboe:device |
| `No available shared memory broadcast block` / 拉起失败 | 多机 Gloo 自选网卡错误 | 显式 `HCCL_IF_IP`/`GLOO_SOCKET_IFNAME`/`TP_SOCKET_IFNAME`/`HCCL_SOCKET_IFNAME` |
| `assert tp % (mtp + 1) == 0` / capture_sizes 报错 | MTP 与 FlashComm1/图捕获不匹配 | tp8→mtp 1/3, tp16→1/3/7; capture_sizes 最大档 ≥ max-num-seqs×(K+1), 开 fc1 时各档与 tp 对齐 |
| KV cache 不足 `larger than the available KV` | batched-tokens / gpu-memory-utilization 不当 | 降 `--max-num-batched-tokens` 提 util; 198k 需 ≥21G KV (batched 20480 + util 0.90) |
| `aclop operators during NPU graph capture` | NZ/A8 算子不能在 graph capture 中跑 | `torch.npu.config.allow_internal_format=False` 或 `--enforce-eager` |
| 短前缀不命中 prefix cache | 混合 KV manager + block-size 过大 | 降 `--block-size` 或调 `VLLM_PREFIX_CACHE_RETENTION_INTERVAL` |
| P90 TPOT 周期性抖动 | `apply_all_penalties_kernel` triton 重编译(快慢卡) | 统一卡型/关闭 penalty 或等 PR 修复; 见 tuning/perf_tuning.md |
| `DPEngineCoreProc should only be used for MoE` | `VLLM_ASCEND_BALANCE_SCHEDULING=1` 用于 dense | dense + DP1 必须 `=0` |
| PD分离 `ZMQError` / `ConnectError` | kv_port 区间冲突 / --host 用 0.0.0.0 | 换端口区间; 填真实网卡 IP |
| 310P 上 import 失败/段错误 | 拉到 x86 镜像或平台包不匹配 | 310P 必须 aarch64 镜像 + 对应 310P whl |
| DeepSeek-V4.1 加载 OOM | 未打 engram 补丁 / PLE 表未 offload | 用专用镜像 `deepseek-v4.1-flash-patched`, 开 PLE offload |

---

## 四、参考表 (ref/)

- `ref/envvars.md` — 环境变量表(通信/内存/调度/系统/0.30 新增五分类, 值/默认/何时用) + HCCL_BUFFSIZE 取值详解 + 0.30 env→additional-config 迁移表
- `ref/flags.md` — `vllm serve` 启动参数表 + **additional-config 全部顶层项** + compilation/speculative/kv-transfer 三张子表
- `ref/model_guides.md` — **四大旗舰模型上线指南**(GLM-5.3 / GLM-5.3-Flash / DeepSeek-V4.1 / Qwen3.8): 镜像 tag、补丁、专用开关、实测运行点
- `ref/case_notes.md` — 内网 3ms/jx 案例与调优要点(异常定位表、7 步调优闭环、投机/图模式约束、310P 升级实录)
- `ref/deploy_scripts.md` — **生产部署脚本速查**(GLM5.3-Flash 单机/双机、DS-V4-Flash A2、Qwen3.8-27B、PD分离、MemCache 池化配置)
- `ref/perf_baseline_30.md` — **0.30 性能基线实测对照表**(模型 × 硬件 × 并行 × 关键参数 × 实测指标)
- `ref/commando_2012labs.md` — 2012labs 昇腾/SOTA 专区精华(Layer Sharding、KVCache Pool、DSpark、MultiConnector、950PR Prefill)

以上 `ref/` 均为**离线可用**, 不依赖内网。

---

## 五、目录结构

```
vllm-ascend-0.30.0-skill/
  SKILL.md
  baselines/            # 可跑基线模板 (README.md: 选取门控/合并裁决/锚点豁免规则)
  diagnostics/          # env_check.sh + error_catalog.md
  ref/                  # envvars / flags / model_guides / case_notes / deploy_scripts / perf_baseline_30 / commando_2012labs
  tuning/               # perf_tuning.md(7步闭环/P90抖动) + bind_cpu.md
  version_notes/        # 0.30.0.md 相对 0.23 的差异与迁移
```

---

## 六、数据来源与版本说明

- 版本事实来源: vllm-ascend 0.30.0rc1/rc2 release notes(对齐上游 vLLM v0.30.0)、官方文档 docs.vllm.ai(参数/env 语义)、内网 3ms/jx/wiki 的 0.30 部署案例。
- 内网文档正文要点已**离线提取**到 `ref/case_notes.md` / `ref/deploy_scripts.md` / `ref/model_guides.md`, **无内网时本 skill 亦可完整使用**; 已去除内网 URL, 运行时**无需(也不应)**读取内网链接。
- 原始链接清单见工作区 `vllm-ascend-0.30.0-deployment-tuning-docs.txt`(仅供溯源)。
- 带 `[VERIFY]` 的参数请在本地 `vllm serve --help` 与 `vllm_ascend/envs.py` 核对后定稿。
- 2012labs 为 SPA 站点, 正文不可抓取, 相关条目为摘要级, 落地前需回原链接复核。
