#!/usr/bin/env python3
"""
把 product_data/ 白皮书提取的规格合并进 data/hardware.json。

原则：
  1. 人工整理的数据优先：detailSpecs 已有非空值不覆盖，只补缺失字段。
  2. 本地未收录的产品新增条目；已有产品补充规格与来源。
  3. 白皮书原始规格完整保存在 officialSpecs，便于追溯。
  4. 写入前自动备份 hardware.json。

用法：
  python3 scripts/merge_pdf_specs.py --dry-run
  python3 scripts/merge_pdf_specs.py
"""

import argparse
import json
import os
import re
import shutil
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, 'data')
BACKUP_DIR = os.path.join(DATA_DIR, 'backups')
HARDWARE_FILE = os.path.join(DATA_DIR, 'hardware.json')
PDF_SPECS_FILE = os.path.join(DATA_DIR, 'pdf-product-specs.json')

# PDF 指标项 -> detailSpecs 字段（与 compare.js 的分组字段对应）
FIELD_MAP = {
    '形态': 'formDetail',
    'AI处理器': 'aiProcessor',
    'NPU模组': 'npuModule',
    '内存规格': 'memorySpec',
    '片上内存': 'gpuMemory',
    'CPU处理器': 'cpu',
    '内存': 'systemMemory',
    '存储': 'storage',
    'PCIe扩展槽位': 'pcieSlots',
    'PCIe接口': 'pcieInterface',
    '接口': 'interfaces',
    '端口': 'interfaces',
    '系统管理': 'management',
    '风扇': 'fan',
    '散热方式': 'cooling',
    '功耗': 'powerConsumption',
    '模组功耗': 'powerConsumption',
    '卡间互连': 'cardInterconnect',
    '网络': 'network',
    '编解码能力': 'codec',
    '温度': 'environment',
}

# 这些指标项不参与 detailSpecs 映射（原文存在表格错位或属于运维细节）
SKIP_LABELS = {'下电温度', '降频温度', '长期工作温度', 'PCIIDs', '重量（g）'}


def norm(text):
    key = re.sub(r'[\s（）()\-_/]+', '', text or '').lower()
    key = re.sub(r'^atlas', '', key)
    return re.sub(r'^a(?=\d)', '', key)


def slug(name):
    s = re.sub(r'[^a-zA-Z0-9]+', '-', name).strip('-').lower()
    return s or 'hw'


def spec_map(product):
    """把规格列表转成 {指标项: 值} 字典。"""
    out = {}
    for item in product['specs']:
        label = item['指标项']
        value = (item['指标规格'] or '').strip()
        if label in SKIP_LABELS or not value or label in out:
            continue
        out[label] = value
    return out


def extract_chip(specs):
    # 整机白皮书常把芯片型号写在「AI算力」描述里，如「单颗Ascend 950PR处理器支持…」
    text = ' '.join(specs.get(k, '') for k in ('AI处理器', 'NPU模组', 'AI算力'))
    m = re.search(r'(?:昇腾|Ascend)\s*(\d{3}\s*[A-Z]{0,4})', text)
    if m:
        return 'Ascend ' + re.sub(r'\s+', '', m.group(1))
    return ''


def extract_chip_count(specs):
    text = specs.get('AI处理器', '')
    m = re.search(r'(\d+)\s*[x×]\s*(?:昇腾|Ascend|\d{3})', text)
    if m:
        return m.group(1)
    # 整机白皮书在「NPU模组」中描述芯片数量，如「支持8个NPU模组」
    m = re.search(r'(\d+)\s*个\s*NPU\s*模组', specs.get('NPU模组', ''))
    return m.group(1) if m else '-'


def extract_perf(specs):
    """提取 FP16 / FP32 算力，整机值优先。"""
    text = specs.get('AI算力', '')
    fp16 = re.search(r'FP16/BF16\s*总算力\s*[:：]?\s*([\d.]+\s*P?FLOPS)', text)
    if not fp16:
        fp16 = re.search(r'([\d.]+)\s*TFLOPS@FP16', text)
    fp32 = re.search(r'FP32\s*总算力\s*[:：]?\s*([\d.]+\s*P?FLOPS)', text)
    if not fp32:
        fp32 = re.search(r'([\d.]+)\s*TFLOPS@FP32', text)
    return (fp16.group(1) if fp16 else ''), (fp32.group(1) if fp32 else '')


def classify(name):
    if any(k in name for k in ('加速卡', '推理卡')):
        return '加速卡'
    if any(k in name for k in ('服务器', '超节点')):
        return '中心训练硬件'
    return '中心推理硬件'


def build_product(pdf_product, existing_ids):
    name = pdf_product['name']
    specs = spec_map(pdf_product)
    hw_type = classify(name)

    base_id = slug(name)
    hw_id, i = base_id, 2
    while hw_id in existing_ids:
        hw_id = f'{base_id}-{i}'
        i += 1
    existing_ids.add(hw_id)

    fp16, fp32 = extract_perf(specs)
    detail_specs = {}
    for label, target in FIELD_MAP.items():
        value = specs.get(label)
        if value and target not in detail_specs:
            detail_specs[target] = value

    scenario_map = {
        '加速卡': '推理加速 / 训练加速',
        '中心训练硬件': '超大规模模型训练 / 集群训练',
        '中心推理硬件': '大模型推理 / 在线服务',
    }
    chip = extract_chip(specs)

    return {
        'id': hw_id,
        'name': name,
        'type': hw_type,
        'formFactor': specs.get('形态', ''),
        'chip': chip,
        'chipCount': extract_chip_count(specs),
        'fp16Perf': fp16,
        'fp32Perf': fp32,
        'memory': specs.get('片上内存', '') or specs.get('内存规格', ''),
        'interconnect': specs.get('卡间互连', '') or specs.get('NPU模组', ''),
        'scenario': scenario_map.get(hw_type, ''),
        'recommended': '',
        'features': [hw_type] + ([chip] if chip else []),
        'tags': [hw_type, '官网白皮书'],
        'detailSpecs': detail_specs,
        'officialSpecs': pdf_product['specs'],
        'officialMeta': {
            'name': name,
            'source': f"product_data/{pdf_product['source_file']}",
            'fetchedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        },
    }


def main():
    parser = argparse.ArgumentParser(description='合并白皮书规格到 hardware.json')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()

    hardware = json.load(open(HARDWARE_FILE, encoding='utf-8'))
    pdf_products = json.load(open(PDF_SPECS_FILE, encoding='utf-8'))['products']

    existing_ids = {p.get('id') for p in hardware}
    local_index = [(norm(p.get('name', '')), p) for p in hardware]

    added, updated = [], []

    for pdf_product in pdf_products:
        name = pdf_product['name']
        key = norm(name)
        # 匹配本地已有产品：同名，或本地名以白皮书产品名开头（如「Atlas 800I A2 推理服务器（32GB HCCS款）」）
        matched = [p for k, p in local_index if k == key or k.startswith(key)]

        if not matched:
            product = build_product(pdf_product, existing_ids)
            hardware.append(product)
            added.append(product)
            continue

        specs = spec_map(pdf_product)
        for product in matched:
            detail = product.setdefault('detailSpecs', {})
            applied = {}
            for label, target in FIELD_MAP.items():
                value = specs.get(label)
                if value and not detail.get(target):
                    detail[target] = value
                    applied[target] = value

            # 补齐顶层为空的关键字段
            fp16, fp32 = extract_perf(specs)
            top_filled = {}
            for field, value in (
                ('formFactor', specs.get('形态', '')),
                ('chip', extract_chip(specs)),
                ('fp16Perf', fp16),
                ('fp32Perf', fp32),
            ):
                if value and not product.get(field):
                    product[field] = value
                    top_filled[field] = value

            product['officialSpecs'] = pdf_product['specs']
            product['officialMeta'] = {
                'name': name,
                'source': f"product_data/{pdf_product['source_file']}",
                'fetchedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            }
            updated.append((product['name'], name, applied, top_filled))

    print(f'白皮书产品：{len(pdf_products)} 款')
    print(f'新增：{len(added)} 款')
    for p in added:
        print(f"  + {p['name']:<26s} [{p['type']}] {p['chip'] or '-':<14s} {p['formFactor'][:26]} | detailSpecs {len(p['detailSpecs'])} 项")
    print(f'\n补充已有产品：{len(updated)} 条')
    for local_name, pdf_name, applied, top_filled in updated:
        print(f'  ~ {local_name}  <- {pdf_name}（detail {len(applied)} 项，顶层 {len(top_filled)} 项）')
        for k, v in applied.items():
            print(f'      {k}: {v[:66]}')

    if args.dry_run:
        print('\n[dry-run] 未写入文件')
        return 0

    os.makedirs(BACKUP_DIR, exist_ok=True)
    backup = os.path.join(BACKUP_DIR, f"hardware_before_pdf_merge_{datetime.now():%Y%m%d_%H%M%S}.json")
    shutil.copy2(HARDWARE_FILE, backup)
    with open(HARDWARE_FILE, 'w', encoding='utf-8') as f:
        json.dump(hardware, f, ensure_ascii=False, indent=2)
    print(f'\n已备份 -> {backup}')
    print(f'已写入 -> {HARDWARE_FILE}（共 {len(hardware)} 款）')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
