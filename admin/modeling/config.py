# -*- coding: utf-8 -*-
"""场景化极致性能（建模仿真）配置：硬件/模型/量化映射与路径。"""

import os
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BASE_DIR / 'data'
PERF_DB_PATH = DATA_DIR / 'modeling_perf.db'
CACHE_DB_PATH = DATA_DIR / 'modeling_cache.db'
MSMODELING_PATH = BASE_DIR / 'msmodeling'

# 硬件设备 ID（与 msmodeling --device 参数值一致，覆盖 msmodeling 全部设备型号）
HARDWARE_DEVICES = [
    'ATLAS_800_A2_376T_64G',
    'ATLAS_800_A2_313T_64G',
    'ATLAS_800_A2_280T_64G',
    'ATLAS_800_A2_280T_64G_PCIE',
    'ATLAS_800_A2_280T_32G_PCIE',
    'ATLAS_800_A3_752T_128G_DIE',
    'ATLAS_800_A3_560T_128G_DIE',
    'ATLAS_800_A3_560T_128G_DIE_ROCE',
    'ATLAS_350_425T_112G',
    'ATLAS_350_425T_84G',
    'ATLAS_850_486T_112G',
    'ATLAS_850_486T_128G',
    'ATLAS_850E_486T_96G',
    'ATLAS_850E_425T_96G',
    'ATLAS_850_486T_112G_ROCE',
    'ATLAS_850_486T_128G_ROCE',
    'ATLAS_850E_486T_96G_ROCE',
    'ATLAS_850E_425T_96G_ROCE',
    'ATLAS_850_486T_112G_FM16',
    'ATLAS_850_486T_128G_FM16',
    'ATLAS_850E_486T_96G_FM16',
    'ATLAS_850E_425T_96G_FM16',
    'ATLAS_950_486T_128G',
    'ATLAS_950_486T_96G',
    'ATLAS_950_486T_144G',
    'TEST_DEVICE',
]

HARDWARE_DISPLAY_NAMES = {
    'ATLAS_800_A2_376T_64G': 'Atlas 800I A2 376T',
    'ATLAS_800_A2_313T_64G': 'Atlas 800I A2 313T',
    'ATLAS_800_A2_280T_64G': 'Atlas 800I A2 280T',
    'ATLAS_800_A2_280T_64G_PCIE': 'Atlas 800I A2 280T (PCIe)',
    'ATLAS_800_A2_280T_32G_PCIE': 'Atlas 800I A2 280T 32G (PCIe)',
    'ATLAS_800_A3_752T_128G_DIE': 'Atlas 800I A3 752T',
    'ATLAS_800_A3_560T_128G_DIE': 'Atlas 800I A3 560T',
    'ATLAS_800_A3_560T_128G_DIE_ROCE': 'Atlas 800I A3 560T (RoCE)',
    'ATLAS_350_425T_112G': 'Atlas 350 425T 112G',
    'ATLAS_350_425T_84G': 'Atlas 350 425T 84G',
    'ATLAS_850_486T_112G': 'Atlas 850 486T 112G',
    'ATLAS_850_486T_128G': 'Atlas 850 486T 128G',
    'ATLAS_850E_486T_96G': 'Atlas 850E 486T 96G',
    'ATLAS_850E_425T_96G': 'Atlas 850E 425T 96G',
    'ATLAS_850_486T_112G_ROCE': 'Atlas 850 486T 112G (RoCE)',
    'ATLAS_850_486T_128G_ROCE': 'Atlas 850 486T 128G (RoCE)',
    'ATLAS_850E_486T_96G_ROCE': 'Atlas 850E 486T 96G (RoCE)',
    'ATLAS_850E_425T_96G_ROCE': 'Atlas 850E 425T 96G (RoCE)',
    'ATLAS_850_486T_112G_FM16': 'Atlas 850 486T 112G (FM16)',
    'ATLAS_850_486T_128G_FM16': 'Atlas 850 486T 128G (FM16)',
    'ATLAS_850E_486T_96G_FM16': 'Atlas 850E 486T 96G (FM16)',
    'ATLAS_850E_425T_96G_FM16': 'Atlas 850E 425T 96G (FM16)',
    'ATLAS_950_486T_128G': 'Atlas 950 486T 128G',
    'ATLAS_950_486T_96G': 'Atlas 950 486T 96G',
    'ATLAS_950_486T_144G': 'Atlas 950 486T 144G',
    'TEST_DEVICE': 'TEST_DEVICE（测试）',
}

HARDWARE_ID_TO_DISPLAY = dict(HARDWARE_DISPLAY_NAMES)

HARDWARE_PROFILE = {
    'ATLAS_800_A2_376T_64G':       {'series': 'A2', 'memory_gb': 64,  'tflops': 376},
    'ATLAS_800_A2_313T_64G':       {'series': 'A2', 'memory_gb': 64,  'tflops': 313},
    'ATLAS_800_A2_280T_64G':       {'series': 'A2', 'memory_gb': 64,  'tflops': 280},
    'ATLAS_800_A2_280T_64G_PCIE':  {'series': 'A2', 'memory_gb': 64,  'tflops': 280},
    'ATLAS_800_A2_280T_32G_PCIE':  {'series': 'A2', 'memory_gb': 32,  'tflops': 280},
    'ATLAS_800_A3_752T_128G_DIE':  {'series': 'A3', 'memory_gb': 128, 'tflops': 752},
    'ATLAS_800_A3_560T_128G_DIE':  {'series': 'A3', 'memory_gb': 128, 'tflops': 560},
    'ATLAS_800_A3_560T_128G_DIE_ROCE': {'series': 'A3', 'memory_gb': 128, 'tflops': 560},
    'ATLAS_350_425T_112G':         {'series': '350', 'memory_gb': 112, 'tflops': 425},
    'ATLAS_350_425T_84G':          {'series': '350', 'memory_gb': 84,  'tflops': 425},
    'ATLAS_850_486T_112G':         {'series': '850', 'memory_gb': 112, 'tflops': 486},
    'ATLAS_850_486T_128G':         {'series': '850', 'memory_gb': 128, 'tflops': 486},
    'ATLAS_850E_486T_96G':         {'series': '850E', 'memory_gb': 96, 'tflops': 486},
    'ATLAS_850E_425T_96G':         {'series': '850E', 'memory_gb': 96, 'tflops': 425},
    'ATLAS_850_486T_112G_ROCE':    {'series': '850', 'memory_gb': 112, 'tflops': 486},
    'ATLAS_850_486T_128G_ROCE':    {'series': '850', 'memory_gb': 128, 'tflops': 486},
    'ATLAS_850E_486T_96G_ROCE':    {'series': '850E', 'memory_gb': 96, 'tflops': 486},
    'ATLAS_850E_425T_96G_ROCE':    {'series': '850E', 'memory_gb': 96, 'tflops': 425},
    'ATLAS_850_486T_112G_FM16':    {'series': '850', 'memory_gb': 112, 'tflops': 486},
    'ATLAS_850_486T_128G_FM16':    {'series': '850', 'memory_gb': 128, 'tflops': 486},
    'ATLAS_850E_486T_96G_FM16':    {'series': '850E', 'memory_gb': 96, 'tflops': 486},
    'ATLAS_850E_425T_96G_FM16':    {'series': '850E', 'memory_gb': 96, 'tflops': 425},
    'ATLAS_950_486T_128G':         {'series': '950', 'memory_gb': 128, 'tflops': 486},
    'ATLAS_950_486T_96G':          {'series': '950', 'memory_gb': 96,  'tflops': 486},
    'ATLAS_950_486T_144G':         {'series': '950', 'memory_gb': 144, 'tflops': 486},
    'TEST_DEVICE':                 {'series': 'TEST', 'memory_gb': 64, 'tflops': 354},
}

HARDWARE_DISPLAY_PROFILE = {
    HARDWARE_DISPLAY_NAMES[dev]: {'series': prof['series'], 'memory_gb': prof['memory_gb']}
    for dev, prof in HARDWARE_PROFILE.items()
}

MODEL_MAP = {
    'Qwen3-32B': 'Qwen/Qwen3-32B',
    'Qwen3-VL-32B': 'Qwen/Qwen3-VL-32B-Instruct',
    'Qwen2.5-72B': 'Qwen/Qwen2.5-72B-Instruct',
    'Qwen2.5-32B': 'Qwen/Qwen2.5-32B-Instruct',
    'Qwen2.5-7B': 'Qwen/Qwen2.5-7B-Instruct',
    'Qwen3.5-122B': 'Qwen/Qwen3.5-122B-A10B',
    'Qwen3.5-27B': 'Qwen/Qwen3.5-27B',
    'Qwen3.5-397B': 'Qwen/Qwen3.5-397B-A17B',
    'Qwen3.5-397B-A17B': 'Qwen/Qwen3.5-397B-A17B',
    'Qwen3.6-27B': 'Qwen/Qwen3.6-27B',
    'DeepSeek-V3': 'deepseek-ai/DeepSeek-V3',
    'DeepSeek-V3.1-Terminus': 'deepseek-ai/DeepSeek-V3.1',
    'DeepSeek-V3.1': 'deepseek-ai/DeepSeek-V3.1',
    'DeepSeek-V3.2': 'deepseek-ai/DeepSeek-V3.2',
    'DeepSeek-V4-Flash': 'deepseek-ai/DeepSeek-V4-Flash',
    'DeepSeek-V4-Pro': 'deepseek-ai/DeepSeek-V4-Pro',
    'DeepSeek-V4.1-Flash': 'deepseek-ai/DeepSeek-V4.1-Flash',
    'DeepSeek-V4.1-Flash-1214': 'deepseek-ai/DeepSeek-V4.1-Flash-1214',
    'GLM-5.1': 'zai-org/GLM-5.1',
    'GLM-5.2': 'zai-org/GLM-5.2',
    'Kimi-K2.5': 'moonshotai/Kimi-K2.5',
    'Kimi-K2.6': 'moonshotai/Kimi-K2.6',
    'Kimi-2.7-Coding': 'moonshotai/Kimi-2.7-Coding',
    'MiniMax-M2.5': 'MiniMaxAI/MiniMax-M2.5',
    'MiniMax-M2.7': 'MiniMaxAI/MiniMax-M2.7',
    'Llama-3.1-70B': 'meta-llama/Llama-3.1-70B-Instruct',
}

MTP_CAPABLE_MODEL_PREFIXES = (
    'Qwen3.5', 'Qwen3.6', 'DeepSeek-V', 'DeepSeek-R1', 'GLM-4.5', 'GLM-5',
)

VALID_QUANTIZE_ACTIONS = {
    'W8A8_DYNAMIC', 'W8A8_STATIC', 'W8A16_DYNAMIC', 'W8A16_STATIC',
    'W4A8_DYNAMIC', 'W4A8_STATIC', 'FP8', 'MXFP4', 'DISABLED',
}

VALID_QUANTIZE_ATTENTION_ACTIONS = {'DISABLED', 'INT8', 'FP8', 'HIF8'}

QUANTIZE_ATTENTION_LABELS = {
    'DISABLED': '不量化（DISABLED）',
    'INT8': 'INT8',
    'FP8': 'FP8',
    'HIF8': 'HIF8',
}

QUANTIZE_LABELS = {
    'W8A8_DYNAMIC': 'W8A8 动态量化',
    'W8A8_STATIC': 'W8A8 静态量化',
    'W4A8_DYNAMIC': 'W4A8 动态量化',
    'W4A8_STATIC': 'W4A8 静态量化',
    'W8A16_DYNAMIC': 'W8A16 动态量化',
    'W8A16_STATIC': 'W8A16 静态量化',
    'FP8': 'FP8',
    'MXFP4': 'MXFP4',
    'DISABLED': '不量化（BF16/FP16）',
}

PD_MODE_MAP = {'PD混部': False, 'PD分离': True}

PREFIX_CACHE_RATES = [0.0, 0.5, 0.9, 0.99]

DEFAULT_TTFT_FOR_DISAGG = 5000.0
DEFAULT_TPOT_FOR_DISAGG = 80.0

VLLM_VERSIONS = ['0.23.0', '0.30.0']

# 单实例最大卡数默认搜索上限（PD分离两阶段搜索用）
MAX_PROBE_CARDS = 64


def normalize_model_key(name):
    """模型名匹配键：忽略大小写与空白字符。"""
    return re.sub(r'\s+', '', str(name or '')).strip().lower()


def forces_attention_quantize_disabled(model_name_or_id):
    """DeepSeek-V4.1-Flash 稀疏注意力配置要求 KV Cache 量化固定为 DISABLED。"""
    name = str(model_name_or_id or '').strip()
    if not name:
        return False
    name_key = normalize_model_key(name)
    for platform_name, hf_id in MODEL_MAP.items():
        if name_key in (normalize_model_key(platform_name), normalize_model_key(hf_id)):
            name = platform_name
            break
    last_segment = name.split('/')[-1]
    return 'deepseek-v4.1' in last_segment.lower()


def model_supports_mtp(model_name_or_id):
    """判断模型是否支持 MTP 寻优（兼容显示名与 HF model id 两种输入）"""
    name = str(model_name_or_id or '').strip()
    if not name:
        return False
    # DeepSeek-V4.1-Flash 不支持通用 MTP 路径（需使用原生 DSpark）
    if forces_attention_quantize_disabled(name):
        return False
    name_key = normalize_model_key(name)
    for platform_name, hf_id in MODEL_MAP.items():
        if name_key in (normalize_model_key(platform_name), normalize_model_key(hf_id)):
            name = platform_name
            break
    last_segment = name.split('/')[-1]
    return any(last_segment.startswith(p) for p in MTP_CAPABLE_MODEL_PREFIXES)


def resolve_model_id(model_name_or_id):
    """把模型显示名映射为 msmodeling 可识别的 HF model id（未命中则原样返回）。"""
    name = str(model_name_or_id or '').strip()
    if not name:
        return name
    if name in MODEL_MAP:
        return MODEL_MAP[name]
    name_key = normalize_model_key(name)
    for platform_name, hf_id in MODEL_MAP.items():
        if normalize_model_key(platform_name) == name_key or normalize_model_key(hf_id) == name_key:
            return hf_id
    # 忽略组织前缀差异（如 Eco-Tech/DeepSeek-V4.1-Flash-1214 → deepseek-ai/...）
    if '/' in name:
        last_segment_key = normalize_model_key(name.split('/')[-1])
        for platform_name, hf_id in MODEL_MAP.items():
            if last_segment_key in (
                normalize_model_key(str(platform_name).split('/')[-1]),
                normalize_model_key(str(hf_id).split('/')[-1]),
            ):
                return hf_id
    return name


def resolve_msmodeling_path():
    env_path = os.environ.get('MSMODELING_PATH')
    if env_path:
        return env_path
    return str(MSMODELING_PATH)
