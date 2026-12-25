# -*- coding: utf-8 -*-
"""
PD 配置优化器 V3 - 预估模块（简化版）
只预估最小总卡数，不区分P和D
"""

import math
import os
import sys
import json
from typing import Dict, List, Optional

# ============================================================================
# 模型配置数据库
# ============================================================================

MODEL_CONFIGS = {
    # ===== 稠密模型（必须加载全部权重）=====
    'Qwen/Qwen3-8B': {
        'type': 'dense',
        'params': 8e9,
        'hidden_size': 4096,
        'num_layers': 36,
        'min_tp': 1,
    },
    'Qwen/Qwen3-32B': {
        'type': 'dense',
        'params': 32e9,
        'hidden_size': 6144,
        'num_layers': 64,
        'min_tp': 2,
    },
    'Qwen/Qwen3-72B': {
        'type': 'dense',
        'params': 72e9,
        'hidden_size': 8192,
        'num_layers': 80,
        'min_tp': 4,
    },
    'Qwen/Qwen3-VL-32B': {
        'type': 'dense',
        'params': 32e9,
        'hidden_size': 6144,
        'num_layers': 64,
        'min_tp': 2,
    },
    'Qwen/Qwen3-VL-32B-Instruct': {
        'type': 'dense',
        'params': 32e9,
        'hidden_size': 6144,
        'num_layers': 64,
        'min_tp': 2,
    },
    'Qwen/Qwen2.5-Math-RM-72B': {
        'type': 'dense',
        'params': 72e9,
        'hidden_size': 8192,
        'num_layers': 80,
        'min_tp': 4,
    },

    # ===== MoE模型（需加载全部权重，但激活参数少）=====
    # DeepSeek-V3 系列: 671B总参数, 37B激活, 256专家/8激活
    'deepseek-ai/DeepSeek-V3': {
        'type': 'moe',
        'total_params': 671e9,
        'active_params': 37e9,
        'hidden_size': 7168,
        'num_layers': 61,
        'num_experts': 256,
        'num_active_experts': 8,
        'min_cards': 16,
    },
    'deepseek-ai/DeepSeek-V3.1': {
        'type': 'moe',
        'total_params': 671e9,
        'active_params': 37e9,
        'hidden_size': 7168,
        'num_layers': 61,
        'num_experts': 256,
        'num_active_experts': 8,
        'min_cards': 16,
    },
    'deepseek-ai/DeepSeek-V3.2': {
        'type': 'moe',
        'total_params': 671e9,
        'active_params': 37e9,
        'hidden_size': 7168,
        'num_layers': 61,
        'num_experts': 256,
        'num_active_experts': 8,
        'min_cards': 16,
    },
    'deepseek-ai/DeepSeek-R1': {
        'type': 'moe',
        'total_params': 671e9,
        'active_params': 37e9,
        'hidden_size': 7168,
        'num_layers': 61,
        'num_experts': 256,
        'num_active_experts': 8,
        'min_cards': 16,
    },

    # Qwen3-235B-A22B 系列: 235B总参数, 22B激活, 128专家/8激活
    'Qwen/Qwen3-235B-A22B': {
        'type': 'moe',
        'total_params': 235e9,
        'active_params': 22e9,
        'hidden_size': 4096,
        'num_layers': 94,
        'num_experts': 128,
        'num_active_experts': 8,
        'min_cards': 8,
    },
    'Qwen/Qwen3-235B-A22B-Instruct': {
        'type': 'moe',
        'total_params': 235e9,
        'active_params': 22e9,
        'hidden_size': 4096,
        'num_layers': 94,
        'num_experts': 128,
        'num_active_experts': 8,
        'min_cards': 8,
    },

    # Qwen3-VL-235B-A22B 系列: 235B总参数, 22B激活（多模态MoE）
    'Qwen/Qwen3-VL-235B-A22B': {
        'type': 'moe',
        'total_params': 235e9,
        'active_params': 22e9,
        'hidden_size': 4096,
        'num_layers': 94,
        'num_experts': 128,
        'num_active_experts': 8,
        'min_cards': 8,
    },
    'Qwen/Qwen3-VL-235B-A22B-Instruct': {
        'type': 'moe',
        'total_params': 235e9,
        'active_params': 22e9,
        'hidden_size': 4096,
        'num_layers': 94,
        'num_experts': 128,
        'num_active_experts': 8,
        'min_cards': 8,
    },

    # Qwen3-30B-A3B 系列: 30B总参数, 3B激活, 128专家/4激活
    'Qwen/Qwen3-30B-A3B': {
        'type': 'moe',
        'total_params': 30e9,
        'active_params': 3e9,
        'hidden_size': 2048,
        'num_layers': 48,
        'num_experts': 128,
        'num_active_experts': 4,
        'min_cards': 2,
    },
    'Qwen/Qwen3-VL-30B-A3B': {
        'type': 'moe',
        'total_params': 30e9,
        'active_params': 3e9,
        'hidden_size': 2048,
        'num_layers': 48,
        'num_experts': 128,
        'num_active_experts': 4,
        'min_cards': 2,
    },
    'Qwen/Qwen3-VL-30B-A3B-Instruct': {
        'type': 'moe',
        'total_params': 30e9,
        'active_params': 3e9,
        'hidden_size': 2048,
        'num_layers': 48,
        'num_experts': 128,
        'num_active_experts': 4,
        'min_cards': 2,
    },
    'Qwen/Qwen3-Coder-30B-A3B': {
        'type': 'moe',
        'total_params': 30e9,
        'active_params': 3e9,
        'hidden_size': 2048,
        'num_layers': 48,
        'num_experts': 128,
        'num_active_experts': 4,
        'min_cards': 2,
    },
    'Qwen/Qwen3-Coder-30B-A3B-Instruct': {
        'type': 'moe',
        'total_params': 30e9,
        'active_params': 3e9,
        'hidden_size': 2048,
        'num_layers': 48,
        'num_experts': 128,
        'num_active_experts': 4,
        'min_cards': 2,
    },

    # Qwen3.5-397B-A17B: 397B总参数, 17B激活, 512专家/11激活（新架构）
    'Qwen/Qwen3.5-397B-A17B': {
        'type': 'moe',
        'total_params': 397e9,
        'active_params': 17e9,
        'hidden_size': 4096,
        'num_layers': 60,
        'num_experts': 512,
        'num_active_experts': 11,
        'min_cards': 16,
    },

    # Qwen3.5-27B: 稠密模型
    'Qwen/Qwen3.5-27B': {
        'type': 'dense',
        'params': 27e9,
        'hidden_size': 5120,
        'num_layers': 54,
        'min_tp': 2,
    },
    # Qwen3.5-122B: 稠密模型
    'Qwen/Qwen3.5-122B': {
        'type': 'dense',
        'params': 122e9,
        'hidden_size': 10240,
        'num_layers': 88,
        'min_tp': 4,
    },

    # ===== 新增模型（与PD混部列表对齐）=====
    # Qwen3-Coder-Next: 稠密模型
    'Qwen/Qwen3-Coder-Next': {
        'type': 'dense',
        'params': 32e9,
        'hidden_size': 6144,
        'num_layers': 64,
        'min_tp': 2,
    },
    # Qwen3-Omni-30B-A3B: MoE 30B/3B (多模态)
    'Qwen/Qwen3-Omni-30B-A3B-Thinking': {
        'type': 'moe',
        'total_params': 30e9,
        'active_params': 3e9,
        'hidden_size': 2048,
        'num_layers': 48,
        'num_experts': 128,
        'num_active_experts': 4,
        'min_cards': 2,
    },

    # GLM-5 系列: MoE模型
    'zai-org/GLM-5': {
        'type': 'moe',
        'total_params': 300e9,
        'active_params': 30e9,
        'hidden_size': 6144,
        'num_layers': 72,
        'num_experts': 128,
        'num_active_experts': 8,
        'min_cards': 8,
    },
    'zai-org/GLM-5.1': {
        'type': 'moe',
        'total_params': 330e9,
        'active_params': 32e9,
        'hidden_size': 6144,
        'num_layers': 76,
        'num_experts': 128,
        'num_active_experts': 8,
        'min_cards': 8,
    },

    # Kimi-K2 系列: MoE模型
    'moonshotai/KIMI-K2-Thinking': {
        'type': 'moe',
        'total_params': 1070e9,
        'active_params': 30e9,
        'hidden_size': 7168,
        'num_layers': 61,
        'num_experts': 384,
        'num_active_experts': 8,
        'min_cards': 24,
    },
    'moonshotai/Kimi-K2.5': {
        'type': 'moe',
        'total_params': 1100e9,
        'active_params': 32e9,
        'hidden_size': 7168,
        'num_layers': 64,
        'num_experts': 384,
        'num_active_experts': 8,
        'min_cards': 24,
    },

    # MiniMax-M2.5: MoE模型
    'MiniMaxAI/MiniMax-M2.5': {
        'type': 'moe',
        'total_params': 456e9,
        'active_params': 44e9,
        'hidden_size': 6144,
        'num_layers': 80,
        'num_experts': 160,
        'num_active_experts': 8,
        'min_cards': 16,
    },
}


def _infer_model_config(model_id: str) -> dict:
    """
    从模型ID自动推断模型配置。
    支持格式如：
      - "Qwen3-235B-A22B" → MoE, total=235B, active=22B
      - "Qwen3-72B" → Dense, 72B
      - "DeepSeek-V3" → MoE, 671B/37B
      - "Qwen3.5-397B-A17B" → MoE, total=397B, active=17B
    """
    import re

    # 检测MoE命名格式: XXX-<total>B-A<active>B 或 XXX-<total>B_A<active>B
    moe_match = re.search(r'(\d+)B-A(\d+)B', model_id, re.IGNORECASE)
    if moe_match:
        total_b = int(moe_match.group(1))
        active_b = int(moe_match.group(2))
        # MoE模型：权重必须全部加载到显存，但计算只需激活参数
        # 根据总参数量推算最小卡数
        # INT8量化下，total_b * 1 byte ≈ total_b GB 权重大小
        # 64G卡可用约54G，所以最小卡数 ≈ total_b / 54 向上取整到2的倍数
        min_cards = max(2, ((total_b + 53) // 54 + 1) // 2 * 2)
        # 特殊处理：大MoE至少8卡
        if total_b >= 200:
            min_cards = max(min_cards, 8)
        elif total_b >= 50:
            min_cards = max(min_cards, 4)

        return {
            'type': 'moe',
            'total_params': total_b * 1e9,
            'active_params': active_b * 1e9,
            'hidden_size': 4096,  # 保守估计
            'num_layers': 80,     # 保守估计
            'num_experts': 128,   # 保守估计
            'num_active_experts': 8,
            'min_cards': min_cards,
        }

    # 检测稠密模型命名格式: XXX-<params>B
    dense_match = re.search(r'-(\d+)B', model_id)
    if dense_match:
        params_b = int(dense_match.group(1))
        min_tp = 1
        if params_b >= 60:
            min_tp = 4
        elif params_b >= 20:
            min_tp = 2

        return {
            'type': 'dense',
            'params': params_b * 1e9,
            'hidden_size': min(10240, max(2048, params_b * 80)),
            'num_layers': min(100, max(32, params_b // 2)),
            'min_tp': min_tp,
        }

    # 完全无法识别，返回保守的MoE大模型配置
    return {
        'type': 'moe',
        'total_params': 70e9,
        'active_params': 13e9,
        'hidden_size': 4096,
        'num_layers': 80,
        'num_experts': 64,
        'num_active_experts': 4,
        'min_cards': 8,
    }

# 硬件配置数据库
DEVICE_CONFIGS = {
    'ATLAS_800_A2_376T_64G': {'memory_per_card': 64},
    'ATLAS_800_A2_313T_64G': {'memory_per_card': 64},
    'ATLAS_800_A2_280T_64G': {'memory_per_card': 64},
    'ATLAS_800_A2_280T_64G_PCIE': {'memory_per_card': 64},
    'ATLAS_800_A2_280T_32G_PCIE': {'memory_per_card': 32},
    'ATLAS_800_A3_752T_128G_DIE': {'memory_per_card': 128},
    'ATLAS_800_A3_560T_128G_DIE': {'memory_per_card': 128},
    'ATLAS_800_A3_560T_128G_DIE_ROCE': {'memory_per_card': 128},
    'ATLAS_350_425T_112G': {'memory_per_card': 112},
    'ATLAS_350_425T_84G': {'memory_per_card': 84},
    'ATLAS_850_486T_112G': {'memory_per_card': 112},
    'ATLAS_850_486T_128G': {'memory_per_card': 128},
    'ATLAS_850E_486T_96G': {'memory_per_card': 96},
    'ATLAS_850E_425T_96G': {'memory_per_card': 96},
    'ATLAS_850_486T_112G_ROCE': {'memory_per_card': 112},
    'ATLAS_850_486T_128G_ROCE': {'memory_per_card': 128},
    'ATLAS_850E_486T_96G_ROCE': {'memory_per_card': 96},
    'ATLAS_850E_425T_96G_ROCE': {'memory_per_card': 96},
    'ATLAS_850_486T_112G_FM16': {'memory_per_card': 112},
    'ATLAS_850_486T_128G_FM16': {'memory_per_card': 128},
    'ATLAS_850E_486T_96G_FM16': {'memory_per_card': 96},
    'ATLAS_850E_425T_96G_FM16': {'memory_per_card': 96},
    'ATLAS_950_486T_128G': {'memory_per_card': 128},
    'ATLAS_950_486T_96G': {'memory_per_card': 96},
    'ATLAS_950_486T_144G': {'memory_per_card': 144},
    'TEST_DEVICE': {'memory_per_card': 64},
}

# 量化配置（bytes = 每参数权重字节数）
QUANTIZE_CONFIGS = {
    'DISABLED': {'bytes': 2, 'name': 'FP16'},
    'FP8': {'bytes': 1, 'name': 'FP8'},
    'W8A8_DYNAMIC': {'bytes': 1, 'name': 'INT8'},
    'W8A8_STATIC': {'bytes': 1, 'name': 'INT8'},
    'W8A16_DYNAMIC': {'bytes': 1, 'name': 'W8A16'},
    'W8A16_STATIC': {'bytes': 1, 'name': 'W8A16'},
    'W4A8_DYNAMIC': {'bytes': 0.5, 'name': 'INT4'},
    'W4A8_STATIC': {'bytes': 0.5, 'name': 'INT4'},
    'MXFP4': {'bytes': 0.5, 'name': 'MXFP4'},
}


# ============================================================================
# 显存估算函数（简化版）
# ============================================================================

def get_bytes_per_param(quantize: str) -> float:
    """获取量化后的字节数"""
    config = QUANTIZE_CONFIGS.get(quantize, QUANTIZE_CONFIGS['W8A8_DYNAMIC'])
    return config['bytes']


def estimate_min_total_cards(
    model_id: str,
    device: str,
    input_length: int,
    output_length: int,
    quantize: str = 'W8A8_DYNAMIC'
) -> Dict:
    """
    预估最小总卡数（不区分P和D）

    简化公式：
        W  = 参数量 × 量化字节系数
        N₀ = ceil(W / (单卡显存 × 0.85))    ← 15% 留给 KV cache / 激活 / 框架开销
        Dense:       N = max(min_tp,        向上取2的幂(N₀))   ← TP 并行度是 2 的幂
        MoE(<200B):  N = max(查表min_cards, 向上取2的幂(N₀))
        MoE(≥200B):  N = max(查表min_cards, 向上取8卡倍数(N₀)) ← 按单台 8 卡节点成组

    Args:
        model_id: 模型ID
        device: 硬件设备
        input_length: 输入长度（保留参数，粗估公式不再使用）
        output_length: 输出长度（保留参数，粗估公式不再使用）
        quantize: 量化方式

    Returns:
        预估结果（只包含总卡数）
    """
    # 匹配模型配置（精确匹配 > 关键词匹配 > 自动推断）
    model_config = None
    match_source = 'exact'

    # 1. 精确匹配（最优先）
    if model_id in MODEL_CONFIGS:
        model_config = MODEL_CONFIGS[model_id]
        match_source = 'exact'

    # 2. 关键词匹配（次优先）
    if not model_config:
        for key, config in MODEL_CONFIGS.items():
            if key in model_id or model_id in key:
                model_config = config
                match_source = 'keyword:' + key
                break

    # 3. 自动推断（兜底）
    if not model_config:
        model_config = _infer_model_config(model_id)
        match_source = 'inferred'

    print(f"[estimate] model={model_id}, match_source={match_source}, type={model_config['type']}")
    if model_config['type'] == 'moe':
        print(f"[estimate] total_params={model_config['total_params']/1e9:.0f}B, active_params={model_config['active_params']/1e9:.0f}B")
    
    # 获取硬件配置（精确匹配优先，其次子串匹配）
    device_config = DEVICE_CONFIGS.get(device)
    if not device_config:
        for key, config in DEVICE_CONFIGS.items():
            if key in device or device in key:
                device_config = config
                break
    
    if not device_config:
        device_config = {'memory_per_card': 64}
    
    device_memory_gb = device_config['memory_per_card']
    bytes_per_param = get_bytes_per_param(quantize)

    if model_config['type'] == 'dense':
        model_weights_gb = model_config['params'] * bytes_per_param / 1e9
        table_min_cards = model_config.get('min_tp', 1)
    else:
        model_weights_gb = model_config['total_params'] * bytes_per_param / 1e9
        table_min_cards = model_config.get('min_cards', 16)

    # 理论最小卡数：只按权重装满有效显存（85%）
    usable_memory_gb = device_memory_gb * 0.85
    raw_cards = max(1, math.ceil(model_weights_gb / usable_memory_gb))

    # 按并行规格取整：大 MoE 按单台 8 卡节点成组，其余按 2 的幂（TP 规格）
    if model_config['type'] == 'moe' and model_config['total_params'] >= 200e9:
        spec_cards = ((raw_cards + 7) // 8) * 8
    else:
        spec_cards = 1 << (raw_cards - 1).bit_length()

    estimated_cards = max(table_min_cards, spec_cards)

    # 单卡占用 = 权重均摊 + 15% 预留（KV cache / 激活 / 框架开销）
    memory_per_card_gb = model_weights_gb / estimated_cards + device_memory_gb * 0.15

    return {
        'success': True,
        'estimated_cards': estimated_cards,
        'memory_per_card_gb': round(memory_per_card_gb, 2),
        'device_memory_gb': device_memory_gb,
        'utilization': round(memory_per_card_gb / device_memory_gb * 100, 1),
        'model_type': model_config['type'],
        'model': model_id,
        'quantize': quantize,
    }


# ============================================================================
# 测试代码
# ============================================================================

if __name__ == '__main__':
    import sys
    
    print("=" * 80)
    print("PD 配置优化器 V3 - 预估模块测试")
    print("=" * 80)
    
    # 测试1：稠密模型
    print("\n测试1：Qwen3-72B（稠密模型）")
    result1 = estimate_min_total_cards(
        model_id='Qwen/Qwen3-72B',
        device='ATLAS_800_A2_280T_64G',
        input_length=4000,
        output_length=2000,
        quantize='W8A8_DYNAMIC'
    )
    print(json.dumps(result1, indent=2, ensure_ascii=False))
    
    # 测试2：MoE模型
    print("\n测试2：DeepSeek-V3.2（MoE模型）")
    result2 = estimate_min_total_cards(
        model_id='deepseek-ai/DeepSeek-V3.2',
        device='ATLAS_800_A2_280T_64G',
        input_length=4000,
        output_length=2000,
        quantize='W8A8_DYNAMIC'
    )
    print(json.dumps(result2, indent=2, ensure_ascii=False))

    # 测试3：小稠密模型 FP16（min_tp 兜底）
    print("\n测试3：Qwen3-32B（稠密 FP16）")
    result3 = estimate_min_total_cards(
        model_id='Qwen/Qwen3-32B',
        device='ATLAS_800_A2_280T_64G',
        input_length=4000,
        output_length=2000,
        quantize='DISABLED'
    )
    print(json.dumps(result3, indent=2, ensure_ascii=False))

    # 测试4：小 MoE（<200B，不被 8 卡倍数顶高）
    print("\n测试4：Qwen3-30B-A3B（小 MoE）")
    result4 = estimate_min_total_cards(
        model_id='Qwen/Qwen3-30B-A3B',
        device='ATLAS_800_A2_280T_64G',
        input_length=4000,
        output_length=2000,
        quantize='W8A8_DYNAMIC'
    )
    print(json.dumps(result4, indent=2, ensure_ascii=False))

    # 测试5：查表下限生效（公式算出 8，查表 16）
    print("\n测试5：Qwen3.5-397B-A17B（查表下限）")
    result5 = estimate_min_total_cards(
        model_id='Qwen/Qwen3.5-397B-A17B',
        device='ATLAS_800_A2_280T_64G',
        input_length=4000,
        output_length=2000,
        quantize='W8A8_DYNAMIC'
    )
    print(json.dumps(result5, indent=2, ensure_ascii=False))

    # 测试6：32G 卡自动算出更多卡
    print("\n测试6：DeepSeek-V3.2（32G 卡）")
    result6 = estimate_min_total_cards(
        model_id='deepseek-ai/DeepSeek-V3.2',
        device='ATLAS_800_A2_280T_32G_PCIE',
        input_length=4000,
        output_length=2000,
        quantize='W8A8_DYNAMIC'
    )
    print(json.dumps(result6, indent=2, ensure_ascii=False))