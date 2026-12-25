---
name: vllm-ascend-0.23.0 部署与调优 Skill
description: 面向 vllm-ascend 0.23.0的部署与调优 skill,按场景自动生成最优 vllm serve 启动脚本。模型基线、环境变量/参数表、调优步骤。
trigger: 用户要求"生成最优部署脚本 / 部署 vllm-ascend 模型 / vllm 调优模板"时使用。
---

# vllm-ascend 0.23.0 部署与调优 Skill

> **目标版本**: vllm-ascend **0.23.0** 
> **平台**: 华为 Atlas (910B / 910B2 / 800I A3 / 800I A2), V1 引擎 (VLLM_USE_V1=1)
> **输入**: 场景 (模型架构/量化/卡数/序列长度/混部或分离/并发-SLA)
> **输出**: 一段**可直接运行**的 `vllm serve` 启动脚本 (环境变量 + 启动参数 + 附加 config)

---

## 一、如何用本 Skill 生成最优部署脚本(流程)

1. **确认场景信息**(用户可自行填写):
   | 维度 | 取值示例 |
   |---|---|
   | 模型架构 | dense / MoE / MLA(DeepSeek) / 多模态(Qwen-VL) |
   | 量化 | 无(BF16) / W8A8 / W4A8 / W8A8C8 / FP8 / A8 |
   | 卡数 & 型号 | 8×910B2 / 16×A3(A3 RoCE) / 16×A2 / 32 卡多机 |
   | 部署形态 | 单机单实例 / PD混部 / PD分离(PP=2) |
   | 序列长度 | 8k / 32k / 64k / 131k(128k) / 198k |
   | 目标 | 高吞吐 / 低时延 / 长上下文 |

1.5. **模型事实检索(必做, 在选基线之前)**:
    - **一次 Grep 搜索整个 `ref/` 目录**(禁止逐文件搜、禁止首个命中即停): pattern 为模型名及去版本号变体(如 `Qwen3.6-27B` 同时搜 `Qwen3.6`)。`ref/` 仅 6 个文件约 1100 行, 目录级 Grep 与单文件搜索同一次调用, 返回全部命中的 file:line。
    - 对**每个**命中文件, Read 命中行所在的**章节**(而非全文)。同一模型多文档命中是常态且**互补**: `perf_baseline_26` = 实测参数/运行点, `deploy_scripts` = 生产命令/KV 配置, `case_notes` = 踩坑与**模型无关约束**(如 §20 "MTP+capture_sizes 公倍数"——凡锚点含投机解码, 此约束无条件叠加), `commando_2012labs` = 方法论, `flags`/`envvars` = 参数语义与出处。
    - **多文档取值冲突时按权威度裁决**: `perf_baseline_26`(实测基线) > `deploy_scripts`(生产命令) > 其他; 模型无关约束不参与裁决, 无条件叠加。
    - **命中** → 以实测记录为**锚点**, 以下事实**直接采用, 优先级高于名称/场景推断**: 模态(modality)、投机方法与 `num_speculative_tokens`、模型专属 flag、tool-call/reasoning parser、PP 层切分点、实测运行点。
    - **锚点与本次场景冲突时**(如硬件/卡数/量化不同): 保留模型架构事实(模态/投机/专属 flag), 仅重算并行与资源类参数(TP/DP/卡号/运行点)。
    - **未命中** → 按名称/场景兜底推断, 并在输出 MANIFEST 中标注"**名称推断(未经实测确认)**"。

2. **选基线**: 到 `baselines/` 匹配最接近的干净模板(优先级: 形态 > 量化 > 架构)。**每个基线文件的头部注释写了适用条件(含负向门控, 如 pd_mixed.sh 要求 prefix 命中率>0), 场景不满足时跳过该基线而非照抄**; 基线选取与冲突裁决规则见 `baselines/README.md`。
3. **生成脚本**: 拷贝模板, 修改 `MODEL_PATH`/`TP`/`DP`/卡号(`ASCEND_RT_VISIBLE_DEVICES`)/端口。
4. **核对 0.23 差异**: 对照 `version_notes/0.23.0.md` 与 `ref/` 表, 去掉已被 0.23 弃用的参数。
5. **验证 & 调优**: 启动后用 `diagnostics/` + `tuning/` 闭环。

---

## 二、基线文件索引 (baselines/)

| 文件 | 适用场景 | 核心开关 |
|---|---|---|
| `env_base.sh` | 一切部署的**通用环境变量块**(必选) | PYTORCH_NPU_ALLOC_CONF, HCCL_BUFFSIZE, TASK_QUEUE_ENABLE, HCCL_OP_EXPANSION_MODE, CPU_AFFINITY |
| `dense_mlm.sh` | dense 模型(如 Qwen3 系列) | FULL_DECODE_ONLY, chunked prefill |
| `moe_w8a8.sh` | MoE + W8A8 (GLM-5.x / Qwen MoE) | enable_expert_parallel, FUSED_MC2, MLAPO(**仅 MLA 架构**), multistream_overlap_shared_expert |
| `deepseek_mla.sh` | DeepSeek (MLA + MTP) | enable_expert_parallel, deepseek_mtp speculative |
| `quant_w8a8.sh` | W8A8 量化单实例 | --quantization ascend |
| `quant_w4a8.sh` | W4A8 (GLM-5.1-w4a8) | VLLM_ASCEND_ENABLE_NZ, kv cache 预留 |
| `moe_w8a8c8.sh` | W8A8C8 + DSA-CP (C8 稀疏) | enable_dsa_cp, enable_sparse_li_c8 |
| `long_seq.sh` | 长序列(64k/128k/198k) | max-model-len, KV pool, 显存预留 |
| `kv_offload.sh` | NVMe/CPU KV 卸载, KV 打满场景 | OffloadingConnector |
| `pd_mixed.sh` | PD混部单进程, **仅 prefix 命中率>0 时套用**(池化依赖前缀复用) | AscendStoreConnector (池化) |
| `pd_sep_p.sh` | PD分离 **P实例**(kv_producer) | MooncakeConnectorV1, use_ascend_direct |
| `pd_sep_d.sh` | PD分离 **D实例**(kv_consumer) | MooncakeConnectorV1, MLAPO |
| `glm51_pd_sep_p.sh` / `glm51_pd_sep_d.sh` | GLM5.1 PD分离 **PP=2 官方基线** | VLLM_PP_LAYER_PARTITION, FlashComm1, 64k |
| `glm52_1m_pd_p.sh` | GLM5.2 **1M 上下文** PD分离 P实例 | prefill-cp 1 / decode-cp 8, VLLM_RPC_TIMEOUT, HCCL_INTRA_ROCE_ENABLE |
| `moe_eplb.sh` | 多机大规模 MoE (Qwen3-MoE / DeepSeek-V3/V4) **动态 EPLB** | DYNAMIC_EPLB, eplb_config, W8A8 |
| `a3_roce_glm52.sh` | A3 服务器 **RoCE 组网** GLM5.2 双机混部 | 关 FUSED_MC2, HCCL_INTER_HCCS_DISABLE |
| `deepseek_v3_a3.sh` | DeepSeek-V3 在 A3 (FP8→BF16 转换 + 部署) | a3-openeuler 镜像, BF16 权重 |
| `deepseek_v4_dspark.sh` | DeepSeek-V4 / GLM5.x 大规模 PD 分离 **DSpark 投机调优** (64 NPU) | dspark 7-token, MooncakeHybridConnector, 4P(DP4×TP2)+4D(DP32×TP1) |
| `kimi_k2_7.sh` | Kimi-K2.7 / K2.7-Coding (W4A8) **dflash 投机 + MultiConnector** | dflash 15-token + K2.5-DFlash draft, launch_online_dp.py, 池化 |

见 `baselines/` 下每个文件顶部的"适用/为什么"注释。

---

## 三、已知坑快查 (完整版见 diagnostics/error_catalog.md)

| 错误关键字 | 根因 | 对策(0.23) |
|---|---|---|
| `acl_thread`/hostbound/不亲和 | 绑核问题 | `CPU_AFFINITY_CONF=1/2` 或自动化绑核脚本, 见 `tuning/bind_cpu.md` |
| KV cache 不足 `larger than the available KV` | max-num-batched-tokens / gpu-memory-utilization 不当 | 降低 max-num-batched-tokens 提高 util; 见 quant_w4a8.sh 的 198k 预留经验 |
| `aclop operators during NPU graph capture` | NZ/A8 算子不能在 graph capture 中跑 | 设置 `torch.npu.config.allow_internal_format=False` 或关闭会 capture 该算子的开关 |
| NVIDIA docker 镜像混用 | 误用 vllm/vllm-openai | 用 `quay.io/ascend/vllm-ascend:v0.23.0rc1` |
| VLLM_ASCEND_BALANCE_SCHEDULING 部署失败 | 0.23 该 env 语义/依赖变化 | 见 version_notes, 确认是否仍需设置 |
| `ZMQError` Receive timeout (PD分离) | P/D 实例 kv_port 端口区间占用 | 换空闲端口区间, `ss -lntp` 核对 (见 error_catalog 通信节) |
| `ConnectError` (PD分离 proxy) | --host 用了 0.0.0.0 | 填真实网卡 IP (vllm PR#7389) |
| 答非所问 (PD分离) | Mooncake transfer fail / hccn.conf 交换挂载 | 核对每机 /etc/hccn.conf 卡位正确 |
| A3 跨机 RoCE dispatch/combine 失败 | 误走 HCCS 或 fused_mc2 RoCE 不支持 | 关 `VLLM_ASCEND_ENABLE_FUSED_MC2`, 背靠背设 `HCCL_INTER_HCCS_DISABLE=TRUE` |
| MoE 高吞吐但 Qwen3.5-397B 掉速 | W4A8+mtp/FMHA 场景 Fused MC2 与 FlashComm1 冲突 | `VLLM_ASCEND_ENABLE_FUSED_MC2=0` + `VLLM_ASCEND_ENABLE_FLASHCOMM1=1`(A2 单机, 见 perf_baseline_26 §5) |

---

## 四、参考表 (ref/)

- `ref/envvars.md` — 环境变量表 (通信/内存/调度三分类, 值/默认/何时用)
- `ref/flags.md` — `vllm serve` 启动参数表
- `ref/case_notes.md` — **内网 3ms/jx 案例与调优要点提取**(FP8→BF16、A3 RoCE、投机/speculative、Guided Decoding、性能异常定位表、DSpark 等), **离线可用**
- `ref/commando_2012labs.md` — **2012labs commando 昇腾/SOTA专区精华提取**(GLM5.1 Layer Sharding 198K、KVCache pool、DeepSeek-V4 DSpark 推测解码配置、DeepSeek-V4 CSA/HCA 架构、qwen MindIE/Vllm 调优基线、MultiConnector 双通道 PD分离、vLLM-Ascend 异常定位表), **离线可用**
- `ref/deploy_scripts.md` — **生产部署脚本速查(内网 wiki 抓取汇总)**: GLM5.1/GLM5.2 PD分离 PP=2、GLM5.2 1M、W4A4C8-A5、DeepSeek-V4-Pro/Flash 真机命令、Kimi-K2.7、Qwen3.5-397B、Qwen3-32B tp4、MemCache DRAM/SSD 池化(protocol/evict/gen 键 + MultiConnector), **离线可用**
- `ref/perf_baseline_26.md` — **性能基线复现(26 篇 wiki 抓取汇总)**: Kimi-K2.6 单机混部/PD分离(dflash、BALANCE_SCHEDULING)、DS-V4 A2/A3、Qwen3.6-27B DeltaNet(`--mamba-ssm-cache-dtype bfloat16`、984K `--hf-overrides`)、Qwen3.5-397B A2(`MooncakeLayerwiseConnector`、fused_mc2=0)、MiniMax-M2.7 A3/A2(`eagle3` 投机), **离线可用**

---

## 五、目录结构

```
vllm-ascend-0.23.0-skill/
  SKILL.md
  baselines/            # 可跑基线模板 (README.md: 选取门控/合并裁决/锚点豁免规则)
  diagnostics/          # env_check.sh + error_catalog.md
  ref/                  # envvars.md + flags.md
  tuning/               # 调优步骤 + 绑核
  version_notes/        # 0.23.0.md 版本差异与迁移
```

---

## 六、数据来源与版本说明

- 基线整合自可抓取的华为 wiki 文档(0.18-era 但已验证可沿用) + 0.23.0 链接文件中的版本线索。
- 3ms.huawei.com / jx.huawei.com 内网文档的**正文要点已用 w3-search 离线提取**到 `ref/case_notes.md`(21 节)与 `ref/commando_2012labs.md`(10 节), **无内网时本 skill 亦可完整使用**; 已去除内网 URL, 无需(也不应)在运行时读取内网链接。
- 带 `[VERIFY]` 的参数请在本地 `vllm serve --help` 与 `vllm_ascend/envs.py` 核对后定稿。
