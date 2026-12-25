#!/usr/bin/env python3
"""
把官网抓取、但本地 hardware.json 尚未收录的昇腾产品导入首页产品列表。

流程：
  1. 读取 data/huawei-ascend-specs.json 与 data/hardware.json
  2. 跳过已能匹配到本地产品的条目（避免重复）
  3. 为剩余产品生成 hardware.json 结构（字段尽量从官网规格映射，缺失留空）
  4. 备份后追加写入

用法：
  python3 scripts/import_huawei_products.py --dry-run
  python3 scripts/import_huawei_products.py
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
SPECS_FILE = os.path.join(DATA_DIR, 'huawei-ascend-specs.json')

# 官网规格项 -> detailSpecs 字段（与 compare.js 的分组字段保持一致）
FIELD_MAP = {
    '形态': 'formDetail', '服务器形态': 'formDetail', '基本形态': 'formDetail',
    'NPU 模组': 'npuModule', 'NPU模组': 'npuModule',
    'AI处理器': 'aiProcessor', 'AI 处理器': 'aiProcessor',
    '片上内存': 'gpuMemory', '内存规格': 'memorySpec', '处理器内存规格': 'memorySpec',
    '内存': 'systemMemory', '系统内存': 'systemMemory',
    'CPU处理器': 'cpu', '处理器型号': 'cpu', 'CPU': 'cpu',
    '存储': 'storage', 'PCIe扩展槽位': 'pcieSlots', 'PCIe接口': 'pcieInterface',
    '接口': 'interfaces', '端口': 'interfaces',
    '系统管理': 'management', '风扇': 'fan',
    '散热方式': 'cooling', '液冷可靠性': 'cooling',
    '功耗': 'powerConsumption', '整机功耗': 'powerConsumption',
    '环境条件': 'environment', '环境规格': 'environment',
}


def norm(text):
    key = re.sub(r'[\s（）()\-_/]+', '', text or '').lower()
    key = re.sub(r'^atlas', '', key)
    return re.sub(r'^a(?=\d)', '', key)


def slug(name):
    s = re.sub(r'[^a-zA-Z0-9]+', '-', name).strip('-').lower()
    return s or 'hw'


def first_value(row):
    """取一行的规格值：跳过第一列（指标项）。

    注意部分文档表头是「项目 | 说明」，此时「说明」就是值列，
    因此两列表直接取第二列，三列及以上才排除「说明 / 备注」。
    """
    headers = list(row.keys())
    if len(headers) == 2:
        values = [row[headers[1]]]
    else:
        values = [row[h] for h in headers[1:] if h not in ('说明', '备注')]
    if len(values) != 1:
        return ''
    return re.split(r'\s+说明：\s*', (values[0] or '').strip())[0].strip()


def spec_dict(spec_item):
    """把 [{指标项: x, 值: y}] 转成 {指标项: 值} 字典（仅单值行）。"""
    out = {}
    for row in spec_item['specs']:
        label = re.sub(r'\s+[a-z]$', '', (row.get(list(row.keys())[0]) or '').strip())
        value = first_value(row)
        if label and value and value != '-' and label not in out:
            out[label] = value
    return out


def classify(name, doc_title):
    text = f'{name} {doc_title}'
    # 卡类
    if any(k in text for k in ('推理卡', '训练卡', '加速卡', '视频解析卡')):
        return '加速卡'
    # 模组：S920 系列为服务器模组，其余为 AI 加速模块
    if re.match(r'^S9\d{2}', name) or any(k in text for k in ('模组', '模块', '异构组件')):
        return 'AI模组'
    # 边缘 / 异构子框
    if any(k in text for k in ('智能小站', '智能边缘', '异构子框', '边缘', 'Box16')):
        return '边缘设备'
    # 集群 / 超节点按训练硬件归类
    if any(k in text for k in ('PoD', 'SuperPoD', '超节点', '训练')):
        return '中心训练硬件'
    return '中心推理硬件'


def extract_chip(specs):
    parts = [specs.get(k, '') for k in
             ('AI处理器', 'AI 处理器', '处理器型号', '计算节点', 'NPU 模组', 'NPU模组')]
    text = ' '.join(p for p in parts if p)
    # 排除鲲鹏 CPU 型号（如「4x 鲲鹏920处理器」），它不是 AI 芯片
    text = re.sub(r'鲲鹏\s*\d+[A-Za-z]*', '', text)
    # 中文紧邻数字时 \b 不成立，改用前后非数字断言
    m = re.search(r'(?<!\d)(3\d{2}|9\d{2})(?!\d)', text)
    if not m:
        return ''
    num = m.group(1)
    suffix = ' B' if '910B' in text else ''
    return f'Ascend {num}{suffix}'.strip()


def extract_perf(specs):
    """从 AI算力 文本中拆出 FP16 / FP32 算力。"""
    text = specs.get('AI算力', '') or specs.get('AI算力（概要）', '')
    fp16 = re.search(r'(?:FP16|半精度)[^0-9]{0,12}([\d.]+\s*(?:PFLOPS|TFLOPS))', text, re.I)
    fp32 = re.search(r'(?:FP32|单精度)[^0-9]{0,12}([\d.]+\s*(?:PFLOPS|TFLOPS))', text, re.I)
    return (fp16.group(1) if fp16 else ''), (fp32.group(1) if fp32 else '')


def extract_chip_count(specs):
    """从 AI处理器 描述中提取芯片数量，如「1 x 310系列」「支持8个910」。"""
    text = ' '.join(specs.get(k, '') for k in ('AI处理器', 'AI 处理器', 'NPU 模组', 'NPU模组'))
    m = re.search(r'(\d+)\s*(?:[x×*]|路|个)\s*(?:华为自研)?\s*(?:昇腾)?\s*(?:310|910)', text)
    if m:
        return m.group(1)
    # 规格未写数量时，单卡默认为 1
    return '1' if re.search(r'(?<!\d)(?:310|910)(?!\d)', text) else '-'


def build_product(spec_item, existing_ids):
    name = spec_item['name']
    specs = spec_dict(spec_item)
    doc = spec_item.get('source', {}).get('doc', '')
    hw_type = classify(name, doc)

    base_id = slug(name)
    hw_id, i = base_id, 2
    while hw_id in existing_ids:
        hw_id = f'{base_id}-{i}'
        i += 1
    existing_ids.add(hw_id)

    fp16, fp32 = extract_perf(specs)
    form = specs.get('形态', '') or specs.get('服务器形态', '')
    memory = specs.get('内存规格', '') or specs.get('片上内存', '') or specs.get('处理器内存规格', '') or specs.get('内存', '')
    interconnect = specs.get('卡间互联', '') or specs.get('PCIe接口', '') or specs.get('网络', '')
    scenario_map = {
        '加速卡': '推理加速 / 训练加速',
        'AI模组': '边缘推理 / 嵌入式计算',
        '边缘设备': '边缘推理 / 智能分析',
        '中心训练硬件': '大模型训练 / 集群训练',
        '中心推理硬件': '大模型推理 / 在线服务',
    }

    detail_specs = {}
    for label, target in FIELD_MAP.items():
        value = specs.get(label)
        if value and target not in detail_specs:
            detail_specs[target] = value

    return {
        'id': hw_id,
        'name': name,
        'type': hw_type,
        'formFactor': form,
        'chip': extract_chip(specs),
        'chipCount': extract_chip_count(specs),
        'fp16Perf': fp16,
        'fp32Perf': fp32,
        'memory': memory,
        'interconnect': interconnect,
        'scenario': scenario_map.get(hw_type, ''),
        'recommended': '',
        'features': [hw_type, specs.get('AI处理器', '')[:24]] if specs.get('AI处理器') else [hw_type],
        'tags': [hw_type],
        'detailSpecs': detail_specs,
        'officialSpecs': spec_item['specs'],
        'officialMeta': {
            'name': name,
            'doc': doc,
            'url': spec_item.get('source', {}).get('doc_url', ''),
            'chapters': spec_item.get('source', {}).get('chapters', []),
            'fetchedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        },
    }


def main():
    parser = argparse.ArgumentParser(description='导入官网上未收录的昇腾产品')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()

    hardware = json.load(open(HARDWARE_FILE, encoding='utf-8'))
    specs = [x for x in json.load(open(SPECS_FILE, encoding='utf-8'))['products'] if x.get('specs')]

    local_keys = [norm(p.get('name', '')) for p in hardware]
    existing_ids = {p.get('id') for p in hardware}

    new_items, skipped = [], []
    for item in specs:
        site_key = norm(item['name'])
        # 已能匹配到本地产品（含 A300I A2 ↔ Atlas 300I A2 这类别名）则跳过
        if any(k == site_key or k.startswith(site_key) or site_key.startswith(k) for k in local_keys):
            skipped.append(item['name'])
            continue
        new_items.append(build_product(item, existing_ids))

    print(f'官网抓取产品：{len(specs)} 款')
    print(f'已存在于本地：{len(skipped)} 款 -> {", ".join(skipped)}')
    print(f'待新增：{len(new_items)} 款\n')
    for p in new_items:
        print(f"  + {p['name']:<28s} [{p['type']:<6s}] {p['chip'] or '-':<12s} {p['formFactor'][:30]}")

    if args.dry_run:
        print('\n[dry-run] 未写入文件')
        return 0

    os.makedirs(BACKUP_DIR, exist_ok=True)
    backup = os.path.join(BACKUP_DIR, f"hardware_before_import_{datetime.now():%Y%m%d_%H%M%S}.json")
    shutil.copy2(HARDWARE_FILE, backup)
    hardware.extend(new_items)
    with open(HARDWARE_FILE, 'w', encoding='utf-8') as f:
        json.dump(hardware, f, ensure_ascii=False, indent=2)
    print(f'\n已备份 -> {backup}')
    print(f'已写入 -> {HARDWARE_FILE}（共 {len(hardware)} 款）')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
