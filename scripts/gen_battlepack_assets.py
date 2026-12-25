#!/usr/bin/env python3
"""
作战包资产生成器 —— 生成 115 项作战包索引与对应资产文件。

用途：构建知识层资产。生成结果可被业务人员直接编辑（Markdown / 脚本骨架），
无需修改服务端代码。重复执行会覆盖同名文件，但保留目录结构。

用法：
    python3 scripts/gen_battlepack_assets.py
"""

import json
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
BP_DIR = BASE_DIR / 'data' / 'battlepack'
INDEX_PATH = BASE_DIR / 'data' / 'battlepack_index.json'

# 类别定义：id / 名称 / 编号前缀 / 条目（名称, 类型, 说明）
CATEGORIES = [
    ('deploy', '部署SOP', 'SOP', '部署', [
        ('昇腾服务器上架与硬件自检', 'checklist', '机柜上架、供电、散热、板卡在位与指示灯状态检查'),
        ('BIOS与固件版本核对', 'checklist', 'BIOS/BMC/CPLD 版本与目标基线一致性核对'),
        ('驱动与固件安装', 'sop', 'Ascend HDK 驱动与固件安装、版本匹配与回退方法'),
        ('CANN Toolkit安装', 'sop', 'CANN 安装包校验、依赖安装、环境变量配置'),
        ('npu-smi健康检查', 'checklist', 'NPU 温度、功耗、显存、ECC、链路状态巡检项'),
        ('HCCN网络配置', 'sop', 'RoCE/HCCN 网卡 IP、路由、MTU 与连通性配置'),
        ('RoCE网络配置', 'guide', 'RoCE v2 无损网络参数与交换机侧配置要点'),
        ('单机8卡环境验证', 'checklist', '单机多卡设备可见性、拓扑与带宽验证'),
        ('双机直连组网', 'sop', '双机 A2/A3 直连组网与 HCCL 连通性验证'),
        ('多机跨交换机组网', 'sop', '多机跨交换机集群组网、VLAN 与路由规划'),
        ('共享存储挂载', 'sop', 'NFS/并行文件系统挂载与多机一致性验证'),
        ('Docker运行时安装', 'sop', 'Docker/containerd 安装与 Ascend 运行时配置'),
        ('昇腾容器镜像制作', 'sop', '基础镜像选择、CANN 集成、镜像瘦身与推送'),
        ('MindIE推理引擎部署', 'sop', 'MindIE LLM 安装、模型配置、服务启动与验证'),
        ('MindIE Service配置', 'guide', 'MindIE Service 多实例、端口与资源分配配置'),
        ('vLLM-Ascend部署', 'sop', 'vllm-ascend 安装、模型加载与服务发布'),
        ('SGLang-Ascend部署', 'sop', 'sglang 昇腾后端安装与推理服务启动'),
        ('MindFormers训练环境部署', 'sop', 'MindFormers 依赖、分布式训练环境准备'),
        ('MindSpeed训练加速套件部署', 'sop', 'MindSpeed-LLM/MM 安装与加速特性启用'),
        ('Kubernetes与Device Plugin', 'sop', 'K8s 集群、Ascend Device Plugin 与调度验证'),
        ('模型权重下载与校验', 'script', '权重下载、分片校验与目录规范脚本'),
        ('模型格式转换（OM）', 'sop', 'ATC 模型转换参数、动态 shape 与精度模式'),
        ('推理服务发布与网关接入', 'sop', '服务注册、网关路由、限流与鉴权接入'),
        ('集群性能基线测试', 'script', '集群算力、带宽与推理吞吐基线测试脚本'),
        ('部署验收与交付', 'template', '部署验收报告模板与交付物清单'),
    ]),
    ('migration', '模型迁移适配', 'MIG', '迁移', [
        ('迁移可行性评估', 'template', '模型来源、算子覆盖、精度预期与工作量评估'),
        ('模型代码静态分析', 'script', '模型代码算子与 API 扫描脚本'),
        ('算子兼容性排查', 'checklist', '昇腾算子支持度逐项核对清单'),
        ('自定义算子替换', 'guide', '不支持算子的等价实现与替换策略'),
        ('PyTorch模型迁移', 'sop', 'torch_npu 适配、设备替换与训练脚本改造'),
        ('精度对齐调试', 'guide', '逐层精度比对、误差定位与调优方法'),
        ('混合精度策略调整', 'guide', 'AMP/bf16/fp16 策略在昇腾上的取舍'),
        ('分布式并行改造', 'guide', '数据/张量/流水并行在昇腾集群的改造要点'),
        ('训练脚本适配', 'sop', '启动脚本、分布式环境变量与 HCCL 配置适配'),
        ('推理脚本适配', 'sop', '推理服务接口、batch 与动态 shape 适配'),
        ('数据集管道迁移', 'guide', '数据读取、预处理与多卡分片策略迁移'),
        ('迁移后性能回归', 'script', '迁移前后吞吐与时延对比测试脚本'),
        ('迁移问题知识库', 'template', '迁移问题记录、根因与解决方案沉淀模板'),
        ('迁移验收标准', 'checklist', '功能、精度、性能三类验收判据'),
        ('迁移项目复盘模板', 'template', '迁移项目复盘与经验沉淀模板'),
    ]),
    ('tuning', '性能调优', 'TUNE', '调优', [
        ('推理吞吐调优', 'guide', '并发、批处理与调度策略对吞吐的影响与调优'),
        ('首Token时延优化', 'guide', 'TTFT 影响因素：prefill、KV Cache 与调度'),
        ('显存占用优化', 'guide', '权重、KV Cache、激活值显存拆分与压缩'),
        ('KV Cache优化', 'guide', 'PagedAttention、量化 KV 与显存换出策略'),
        ('批处理参数调优', 'guide', '静态/连续批处理的 batch 与超时参数'),
        ('张量并行策略调优', 'guide', 'TP/PP 切分对通信与显存的影响'),
        ('量化精度调优', 'guide', 'W8A8/INT4 量化方案与精度损失评估'),
        ('算子融合优化', 'guide', '融合算子启用与收益评估'),
        ('通信开销优化', 'guide', 'HCCL 通信域、算法与重叠策略优化'),
        ('数据加载优化', 'guide', 'Dataloader 并行度与 IO 瓶颈定位'),
        ('训练吞吐调优', 'guide', '训练 MFU 提升路径与常见瓶颈'),
        ('集群线性度分析', 'script', '多机扩展线性度测试与瓶颈定位脚本'),
        ('性能瓶颈定位', 'guide', 'CPU/IO/通信/算力四维瓶颈定位方法'),
        ('性能测试报告模板', 'template', '性能测试方案、数据与结论报告模板'),
        ('调优checklist', 'checklist', '调优项逐项检查与收益记录清单'),
    ]),
    ('poc', 'POC与验证', 'POC', 'POC', [
        ('POC目标与范围定义', 'template', 'POC 目标、边界、成功判据定义模板'),
        ('POC环境准备清单', 'checklist', '环境、模型、数据与人员准备检查项'),
        ('POC测试用例设计', 'template', '功能与性能用例设计模板'),
        ('功能验证用例', 'checklist', '核心功能逐项验证清单'),
        ('性能测试方案', 'template', '并发、时延、吞吐测试方案模板'),
        ('精度评测方案', 'template', '评测集、指标与判定标准方案模板'),
        ('竞品对比测试方案', 'template', '昇腾与GPU对比维度与测试方案'),
        ('压力测试脚本', 'script', '并发压测与长稳测试脚本'),
        ('长稳测试方案', 'template', '7x24 长稳测试方案与观测项'),
        ('POC数据准备', 'guide', '测试数据构造、脱敏与规模要求'),
        ('POC执行记录模板', 'template', '执行过程、问题与结论记录模板'),
        ('POC问题跟踪表', 'template', '问题分级、责任人、闭环状态跟踪表'),
        ('POC结果分析', 'guide', '结果解读、偏差分析与结论提炼方法'),
        ('POC验收报告', 'template', 'POC 验收报告标准模板'),
        ('POC转商用建议', 'template', 'POC 结论到商用部署的建议书模板'),
    ]),
    ('monitor', '运维监控', 'OPS', '运维', [
        ('NPU监控指标定义', 'guide', '利用率、显存、温度、功耗、ECC 等指标定义'),
        ('Prometheus采集配置', 'sop', 'NPU Exporter 部署与抓取配置'),
        ('Grafana看板模板', 'template', '集群与单卡监控看板配置说明'),
        ('推理服务日志规范', 'guide', '日志分级、字段与脱敏规范'),
        ('日志采集与检索', 'sop', '日志采集链路与检索查询方法'),
        ('告警规则配置', 'sop', '阈值设定、分级与通知渠道配置'),
        ('日常巡检清单', 'checklist', '日/周/月巡检项与判定标准'),
        ('故障分级与响应', 'guide', '故障等级定义与响应时限'),
        ('常见故障排查手册', 'guide', '典型故障现象、原因与处置步骤'),
        ('NPU掉卡处理', 'sop', '掉卡检测、复位与替换流程'),
        ('显存泄漏排查', 'guide', '显存增长定位与复现方法'),
        ('服务重启与回滚', 'sop', '服务重启、版本回滚标准流程'),
        ('版本升级SOP', 'sop', 'CANN/驱动/模型服务升级流程与验证'),
        ('备份与恢复', 'sop', '配置、模型与数据备份恢复流程'),
        ('运维月报模板', 'template', '运行指标、事件与改进项月报模板'),
    ]),
    ('knowledge', '知识库与RAG', 'KB', '知识库', [
        ('RAG总体方案设计', 'template', '检索、生成、评测三段式方案设计模板'),
        ('文档解析与清洗', 'guide', 'PDF/Word/扫描件解析与清洗策略'),
        ('分块策略配置', 'guide', '按语义/固定长度/结构分块的取舍'),
        ('Embedding模型部署', 'sop', 'Embedding 模型昇腾推理部署流程'),
        ('Rerank模型部署', 'sop', 'Rerank 模型部署与性能配置'),
        ('向量库部署', 'sop', 'Milvus/pgvector 等向量库部署与调优'),
        ('检索效果评估', 'script', '召回率、MRR 等检索指标评估脚本'),
        ('RAG问答评测集', 'template', '问答评测集构造与标注模板'),
        ('Dify平台部署', 'sop', 'Dify 平台昇腾环境部署与模型接入'),
        ('RAGFlow平台部署', 'sop', 'RAGFlow 平台部署与知识库配置'),
    ]),
    ('general', '通用工具与模板', 'GEN', '通用', [
        ('客户需求调研问卷', 'template', '业务场景、算力、合规与时间要求调研问卷'),
        ('需求分析报告模板', 'template', '需求背景、目标、范围与约束分析模板'),
        ('技术建议书模板', 'template', '技术方案与实施计划建议书模板'),
        ('服务建议书模板', 'template', '服务范围、交付物与验收建议书模板'),
        ('报价单模板', 'template', '服务项、人天与金额报价模板'),
        ('项目实施方案模板', 'template', '实施组织、计划、风险与质量方案模板'),
        ('项目计划甘特图', 'template', '阶段任务、里程碑与依赖计划模板'),
        ('风险登记册', 'template', '风险识别、评级与应对措施登记表'),
        ('会议纪要模板', 'template', '议题、结论与待办纪要模板'),
        ('交付物清单模板', 'template', '交付物名称、形式与节点清单'),
        ('验收报告模板', 'template', '验收范围、结果与签署报告模板'),
        ('培训方案模板', 'template', '培训对象、内容与考核方案模板'),
        ('运维移交清单', 'template', '运维资料、账号与流程移交清单'),
        ('TCO测算表', 'template', '硬件、软件、服务与运维成本测算表'),
        ('竞品对比表', 'template', '关键指标横向对比表'),
        ('售前FAQ', 'template', '常见技术问题与标准答复'),
        ('案例库模板', 'template', '行业案例结构化沉淀模板'),
        ('项目复盘模板', 'template', '目标达成、问题与改进复盘模板'),
        ('变更管理流程', 'template', '变更申请、评审与实施流程'),
        ('文档规范', 'template', '命名、版本与归档规范'),
    ]),
]

# 各类型的正文骨架
TYPE_BODY = {
    'checklist': """## 检查项

| # | 检查项 | 判定标准 | 结果 |
|---|--------|----------|------|
| 1 | {n0} | 符合预期 | □ |
| 2 | 配置项与基线一致 | 无差异 | □ |
| 3 | 关键服务可正常启动 | 启动成功 | □ |
| 4 | 日志无 ERROR 级别异常 | 无异常 | □ |
| 5 | 性能指标达到基线 | ≥ 基线值 | □ |

## 异常处理

发现不符合项时，记录现象、版本与日志，按《故障排查手册》定位，修复后重新执行本清单。
""",
    'sop': """## 前置条件

- 环境已完成基础部署并通过健康检查
- 已获取对应软件版本安装包与授权
- 变更窗口已审批，回滚方案已确认

## 操作步骤

1. 备份当前配置与关键数据
2. 执行 {title} 的标准操作（详见团队知识库对应章节）
3. 逐项校验执行结果，记录关键输出
4. 异常时按回滚方案恢复，并记录问题
5. 更新配置基线与运维文档

## 验证方法

- 功能验证：核心接口调用成功
- 状态验证：npu-smi / 服务状态均为正常
- 性能验证：关键指标不低于变更前基线

## 回滚方案

保留变更前配置快照，异常时按快照恢复并重启相关服务。
""",
    'guide': """## 背景

{desc}

## 关键要点

1. 明确优化目标与衡量指标，避免无度量调优
2. 优先定位瓶颈所在层级（算力 / 显存 / 通信 / IO）
3. 每次只变更一个变量，记录前后对比数据
4. 保留基线配置，便于回退与复现

## 常见问题

- 指标波动大：确认测试负载稳定、预热充分
- 优化无收益：检查是否命中了非瓶颈层
- 精度下降：评估量化与融合策略的影响范围

## 参考实践

结合本项目的实测数据与昇腾官方调优指南交叉验证结论。
""",
    'script': """#!/usr/bin/env bash
# {title}
# 用途：{desc}
set -euo pipefail

echo "[1/4] 环境检查"
npu-smi info >/dev/null 2>&1 || {{ echo "NPU 不可用，退出"; exit 1; }}

echo "[2/4] 执行测试"
# TODO: 按项目实际模型与参数补充命令
# 示例：python3 bench.py --model <model_path> --batch 8 --seq 2048

echo "[3/4] 采集结果"
# TODO: 输出吞吐、时延、显存等指标到 result.json

echo "[4/4] 生成报告"
# TODO: 汇总为 Markdown 报告
echo "完成：请检查 result.json 与报告"
""",
    'template': """## 文档信息

- 文档名称：{title}
- 项目名称：{{{{project_name}}}}
- 客户名称：{{{{customer}}}}
- 编制人：{{{{author}}}}
- 日期：{{{{date}}}}
- 版本：V1.0

## 正文结构

### 1. 背景与目标
说明本文件的业务背景、目标与适用范围。

### 2. 主要内容
{desc}

### 3. 结论与建议
给出明确结论、待确认事项与下一步建议。

### 4. 附录
相关数据、截图与参考资料。
""",
}


def slugify(name: str) -> str:
    """把中文名称转为可读的文件名片段（保留中文，替换空白与特殊字符）。"""
    s = re.sub(r'[\\/:*?"<>|\s]+', '_', name).strip('_')
    return s


def main():
    BP_DIR.mkdir(parents=True, exist_ok=True)
    categories_out = []
    scene_index = {}
    total = 0

    for cat_id, cat_name, prefix, scene, items in CATEGORIES:
        cat_dir = BP_DIR / cat_id
        cat_dir.mkdir(parents=True, exist_ok=True)
        items_out = []
        for idx, (title, itype, desc) in enumerate(items, start=1):
            item_id = f'{prefix}-{idx:03d}'
            fname = f'{item_id}_{slugify(title)}.md'
            rel_path = f'data/battlepack/{cat_id}/{fname}'
            body = TYPE_BODY.get(itype, TYPE_BODY['guide']).format(
                title=title, desc=desc, n0=title)
            content = (
                f'# {item_id} {title}\n\n'
                f'- 类别：{cat_name}\n'
                f'- 类型：{itype}\n'
                f'- 适用场景：{scene}\n'
                f'- 说明：{desc}\n\n'
                f'{body}'
            )
            (cat_dir / fname).write_text(content, encoding='utf-8')
            items_out.append({
                'id': item_id,
                'name': title,
                'type': itype,
                'desc': desc,
                'scenes': [scene],
                'file': rel_path,
            })
            scene_index.setdefault(scene, []).append(item_id)
            total += 1
        categories_out.append({'id': cat_id, 'name': cat_name, 'items': items_out})

    # 通用资产对全部场景可用
    general_ids = [i['id'] for c in categories_out if c['id'] == 'general' for i in c['items']]
    for key in list(scene_index.keys()):
        if key != 'general':
            scene_index[key].extend(general_ids)

    index = {
        'version': '2.0',
        'updated_at': '2026-12-07',
        'categories': categories_out,
        'total_count': total,
        'scene_index': scene_index,
    }
    INDEX_PATH.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'已生成 {total} 项作战包资产 -> {BP_DIR}')
    print(f'索引已更新 -> {INDEX_PATH}')


if __name__ == '__main__':
    main()
