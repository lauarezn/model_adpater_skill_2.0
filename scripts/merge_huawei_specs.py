#!/usr/bin/env python3
"""
把华为官网抓取的规格合并进 data/hardware.json。

原则：
  1. 人工整理的数据优先：detailSpecs 中已有非空值一律不覆盖，只补充缺失项。
  2. 额外保存官网原始规格到 officialSpecs，便于追溯与展示。
  3. 写入前自动备份 hardware.json 到 data/backups/。

用法：
  python3 scripts/merge_huawei_specs.py --dry-run   # 只预览变更，不写文件
  python3 scripts/merge_huawei_specs.py             # 实际写入（先备份）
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

# 官网规格项 -> 本地 detailSpecs 字段
FIELD_MAP = {
    '形态': 'formDetail', '基本形态': 'formDetail', '服务器形态': 'formDetail',
    'NPU 模组': 'npuModule', 'NPU模组': 'npuModule', 'AI 处理器': 'aiProcessor',
    '片上内存': 'gpuMemory', 'GPU 显存': 'gpuMemory', '内存规格': 'memorySpec',
    '内存': 'systemMemory', '系统内存': 'systemMemory',
    'CPU处理器': 'cpu', 'CPU 处理器': 'cpu', '处理器型号': 'cpu',
    'CPU核心数': 'cpuCores',
    '存储': 'storage', 'PCIe扩展槽位': 'pcieSlots', 'PCIe 扩展槽位': 'pcieSlots',
    '接口': 'interfaces', '端口': 'interfaces',
    '系统管理': 'management', '风扇': 'fan',
    '散热方式': 'cooling', '液冷可靠性': 'cooling',
    '功耗': 'powerConsumption', '整机功耗': 'powerConsumption',
    '环境条件': 'environment', '环境规格': 'environment',
}


def norm(text):
    """归一化名称：去空格/括号/连字符，去 atlas 前缀，便于跨命名匹配。

    站点对部分型号省略 Atlas 前缀并写成 A300I A2，本地写作 Atlas 300I A2，
    因此再统一去掉开头紧跟数字的 a。
    """
    key = re.sub(r'[\s（）()\-_/]+', '', text or '').lower()
    key = re.sub(r'^atlas', '', key)
    return re.sub(r'^a(?=\d)', '', key)


def load_json(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def match_spec(local_name, specs):
    """为本地产品找到对应的官网规格条目。

    优先完全同名，其次前缀匹配；站点对 A300I A2 这类型号省略了 Atlas 前缀，
    因此归一化时会去掉 atlas 再比较。
    """
    key = norm(local_name)
    candidates = []
    for item in specs:
        if not item.get('specs'):
            continue
        site_key = norm(item['name'])
        if key == site_key or key.startswith(site_key) or site_key.startswith(key):
            candidates.append(item)
    if not candidates:
        return None
    # 取匹配名称最长的，避免 "Atlas 800" 抢占 "Atlas 800T A2"
    return max(candidates, key=lambda x: len(norm(x['name'])))


def pick_value(row, local_name):
    """从一行规格中取值。

    只接受单值列。多型号并排表（如 Atlas 800I A2 的 3 个型号）原文存在
    合并单元格，按列拆分可能错位，故不自动合并，仅保留在 officialSpecs 中。
    """
    headers = list(row.keys())
    first = headers[0]
    # 两列表的表头可能是「项目 | 说明」，此时「说明」就是值列
    value_cols = [headers[1]] if len(headers) == 2 else [
        h for h in headers[1:] if h not in ('说明', '备注')]
    if len(value_cols) != 1:
        return ''
    value = (row[value_cols[0]] or '').strip()
    # 单列表中可能混入「说明：xxx」的导航文本，截断保留指标值
    value = re.split(r'\s+说明：\s*', value)[0].strip()
    return value


def build_detail_patch(spec_item, local_name):
    """把官网规格映射成 detailSpecs 的补充字段（只含非空项）。"""
    patch = {}
    for row in spec_item['specs']:
        label = (row.get(list(row.keys())[0]) or '').strip()
        # 去掉原文脚注标记（如 "AI算力 a"）
        label = re.sub(r'\s+[a-z]$', '', label)
        target = FIELD_MAP.get(label)
        if not target:
            continue
        value = pick_value(row, local_name)
        if value and value != '-' and target not in patch:
            patch[target] = value
    return patch


def main():
    parser = argparse.ArgumentParser(description='合并官网规格到 hardware.json')
    parser.add_argument('--dry-run', action='store_true', help='只预览，不写文件')
    args = parser.parse_args()

    hardware = load_json(HARDWARE_FILE)
    specs = load_json(SPECS_FILE)['products']
    fetched_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    total_added, matched = 0, 0
    report = []

    for product in hardware:
        spec_item = match_spec(product.get('name', ''), specs)
        if not spec_item:
            report.append((product.get('name', ''), None, 0))
            continue

        matched += 1
        detail = product.setdefault('detailSpecs', {})
        patch = build_detail_patch(spec_item, product.get('name', ''))
        # 人工数据优先：仅补充缺失或空值
        applied = {}
        for key, value in patch.items():
            if not detail.get(key):
                detail[key] = value
                applied[key] = value
        total_added += len(applied)

        # 保存官网原始规格，便于追溯
        product['officialSpecs'] = spec_item['specs']
        product['officialMeta'] = {
            'name': spec_item['name'],
            'doc': spec_item.get('source', {}).get('doc', ''),
            'url': spec_item.get('source', {}).get('doc_url', ''),
            'chapters': spec_item.get('source', {}).get('chapters', []),
            'fetchedAt': fetched_at,
        }
        report.append((product.get('name', ''), spec_item['name'], len(applied)))

    print(f'匹配到官网规格：{matched}/{len(hardware)} 款')
    print(f'新增 detailSpecs 字段：{total_added} 个\n')
    for local_name, site_name, added in report:
        if site_name:
            print(f'  ✓ {local_name:34s} <- {site_name}（补 {added} 项）')
        else:
            print(f'  ✗ {local_name:34s} 未匹配')

    if args.dry_run:
        print('\n[dry-run] 未写入文件')
        return 0

    os.makedirs(BACKUP_DIR, exist_ok=True)
    backup = os.path.join(BACKUP_DIR, f"hardware_before_merge_{datetime.now():%Y%m%d_%H%M%S}.json")
    shutil.copy2(HARDWARE_FILE, backup)
    with open(HARDWARE_FILE, 'w', encoding='utf-8') as f:
        json.dump(hardware, f, ensure_ascii=False, indent=2)
    print(f'\n已备份 -> {backup}')
    print(f'已写入 -> {HARDWARE_FILE}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
