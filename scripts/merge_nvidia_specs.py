#!/usr/bin/env python3
"""
将 data/nvidia-gpu-specs.json（官网抓取规格）合并进 data/nv-hardware.json。

策略：
- 人工数据优先：仅补空字段，不覆盖已有非空值；
- 官网原始规格另存 officialSpecs / officialMeta，便于追溯；
- 缺失的产品按官网数据新增。
"""

import json
import os
import re
import shutil
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, 'data')
SPEC_FILE = os.path.join(DATA_DIR, 'nvidia-gpu-specs.json')
TARGET_FILE = os.path.join(DATA_DIR, 'nv-hardware.json')
BACKUP_DIR = os.path.join(DATA_DIR, 'backups')

# 官网未公开、需按公开资料补充的型号（出口管制特供型号）
MANUAL_PRODUCTS = [
    {
        'name': 'H20',
        'source': '公开资料整理（NVIDIA 官网未公开该型号，待官方数据表核对）',
        'variants': ['H20 SXM'],
        'fetchedAt': '',
        'specs': {
            'FP64': {'H20 SXM': '1 TFLOPS'},
            'FP32': {'H20 SXM': '44 TFLOPS'},
            'TF32 Tensor Core': {'H20 SXM': '74 TFLOPS'},
            'FP16 Tensor Core': {'H20 SXM': '148 TFLOPS'},
            'BFLOAT16 Tensor Core': {'H20 SXM': '148 TFLOPS'},
            'FP8 Tensor Core': {'H20 SXM': '296 TFLOPS'},
            'INT8 Tensor Core': {'H20 SXM': '296 TOPS'},
            'GPU Memory': {'H20 SXM': '96GB HBM3'},
            'GPU Memory Bandwidth': {'H20 SXM': '4.0 TB/s'},
            'Max Thermal Design Power (TDP)': {'H20 SXM': '400W'},
            'Form Factor': {'H20 SXM': 'SXM5'},
            'Interconnect': {'H20 SXM': 'NVLink: 900 GB/s / PCIe Gen5: 128 GB/s'},
            'Multi-Instance GPUs': {'H20 SXM': 'Up to 7 MIGs'},
        },
    },
]

# 官网字段名 -> nv-hardware.detailSpecs 键
SPEC_KEY_MAP = [
    ('FP64 Tensor Core', 'fp64TensorCore'),
    ('FP64', 'fp64'),
    ('FP32', 'fp32'),
    ('Tensor Float 32 (TF32)', 'tf32'),
    ('TF32', 'tf32'),
    ('BFLOAT16', 'bf16TensorCore'),
    ('FP16', 'fp16TensorCore'),
    ('FP8/FP6', 'fp8TensorCore'),
    ('FP8', 'fp8TensorCore'),
    ('FP4', 'fp4TensorCore'),
    ('INT8', 'int8TensorCore'),
    ('GPU Memory Bandwidth', 'memoryBandwidth'),
    ('Total GPU Memory', 'gpuMemory'),
    ('GPU Memory', 'gpuMemory'),
    ('Fast Memory', 'gpuMemory'),
    ('Total Memory', 'gpuMemory'),
    ('Memory Bandwidth', 'memoryBandwidth'),
    ('GPU memory bandwidth', 'memoryBandwidth'),
    ('Max Thermal Design Power', 'maxTdp'),
    ('Max thermal design power', 'maxTdp'),
    ('Max Power Consumption', 'maxTdp'),
    ('Power Consumption', 'maxTdp'),
    ('System Power Usage', 'maxTdp'),
    ('TDP', 'maxTdp'),
    ('Form Factor', 'formDetail'),
    ('form factor', 'formDetail'),
    ('Interconnect', 'interconnectDetail'),
    ('NVLink GPU-to-GPU Bandwidth', 'interconnectDetail'),
    ('Multi-Instance GPU', 'mig'),
    ('Server Options', 'serverOptions'),
    ('NVLink', 'nvlink'),
    ('Graphics Bus', 'pcieInterface'),
    ('Thermal', 'cooling'),
    ('Display Ports', 'interfaces'),
    ('Virtual GPU', 'virtualization'),
    ('server options', 'serverOptions'),
    ('Configuration', 'systemConfig'),
    ('GPUs', 'systemConfig'),
    ('GPU', 'systemConfig'),
    ('CPU', 'cpu'),
    ('Rack Units', 'rackUnits'),
    ('Networking', 'networking'),
    ('Storage', 'storage'),
    ('Software', 'software'),
]


def slugify(name):
    s = name.lower().replace('nvidia ', '')
    s = s.replace('blackwell 服务器版', 'blackwell-server-edition')
    s = s.replace('服务器版', 'server-edition')
    s = re.sub(r'[^a-z0-9]+', '-', s).strip('-')
    return 'nvidia-' + s


def norm(name):
    s = name.lower()
    s = s.replace('nvidia', '').replace('®', '').replace('™', '')
    return re.sub(r'[^a-z0-9\u4e00-\u9fff]+', '', s)


def pick(specs, variant, *keys):
    for key in keys:
        for k, v in specs.items():
            if key.lower() in k.lower() and variant in v:
                return v[variant]
    return ''


def infer_type(name):
    if re.search(r'(DGX|NVL72|HGX)', name, re.I):
        return 'AI训练服务器'
    return 'GPU加速卡'


def infer_chip(name):
    m = re.search(r'(GB300|GB200|HGX\s*B300|HGX\s*B200|B300|B200|H200|H20|H100|A100|L40S|L4|RTX\s*PRO\s*6000|RTX\s*A5500)', name, re.I)
    return m.group(1).upper().replace('  ', ' ') if m else ''


def infer_chip_count(name, variant):
    if 'NVL72' in variant:
        return 72
    if re.search(r'(HGX|DGX)', variant, re.I):
        return 8
    return 1


def build_entry(family, variant, specs):
    gpu_mem = pick(specs, variant, 'GPU Memory', 'Total GPU Memory', 'Fast Memory', 'Total Memory', 'GPU memory')
    bw = pick(specs, variant, 'Memory Bandwidth', 'GPU Memory | Bandwidth', 'GPU memory bandwidth')
    fp16 = pick(specs, variant, 'FP16 Tensor', 'BFLOAT16', 'FP16')
    fp32 = pick(specs, variant, 'Single-Precision', 'FP32')
    form = pick(specs, variant, 'Form Factor', 'form factor')
    interconnect = pick(specs, variant, 'Interconnect', 'NVLink GPU-to-GPU Bandwidth')
    # 仅精确匹配 “Performance” 字段（DGX 整机的复合性能），避免误取 RT Core 等
    perf = ''
    for k, v in specs.items():
        if k.strip().lower() == 'performance' and variant in v:
            perf = v[variant]
            break

    detail = {}
    for key, value in specs.items():
        for pattern, target in SPEC_KEY_MAP:
            if pattern.lower() in key.lower() and variant in value:
                if target not in detail:
                    detail[target] = value[variant]
                break

    # 首行“GPU Features | NVIDIA RTX A5500”是表格标题，不是规格
    if detail.get('systemConfig', '').strip().lower() == f'nvidia {variant}'.lower():
        detail.pop('systemConfig', None)
    if not interconnect:
        interconnect = detail.get('nvlink', '')
    if perf:  # DGX 的复合性能字段
        detail.setdefault('performance', perf)
    for unit_key, unit in (('fp32', ' TFLOPS'), ('fp16TensorCore', ' TFLOPS')):
        val = detail.get(unit_key, '')
        if val and not re.search(r'[A-Za-z]', val):
            detail[unit_key] = val + unit

    name = f'NVIDIA {variant}'
    form_detail = detail.get('formDetail', '')
    if form and form.strip().lower() == (infer_chip(variant) or '').lower():
        # 首行“Form Factor | L4”是表格标题，不是规格
        form = ''
        form_detail = ''
        detail.pop('formDetail', None)
    entry = {
        'id': slugify(name),
        'name': name,
        'type': infer_type(variant),
        'formFactor': form or form_detail,
        'chip': infer_chip(variant),
        'chipCount': infer_chip_count(family, variant),
        'fp16Perf': detail.get('fp16TensorCore') or fp16,
        'fp32Perf': detail.get('fp32') or fp32,
        'memory': gpu_mem,
        'interconnect': interconnect,
        'scenario': '',
        'recommended': '',
        'features': [],
        'tags': ['NVIDIA', infer_chip(variant) or family, '数据中心'],
        'detailSpecs': detail,
    }

    # 关键规格摘要
    feats = []
    if gpu_mem:
        feats.append(f'显存 {gpu_mem}')
    if bw:
        feats.append(f'显存带宽 {bw}')
    if fp16:
        feats.append(f'FP16/BF16 {fp16}')
    if detail.get('fp8TensorCore'):
        feats.append(f'FP8 {detail["fp8TensorCore"]}')
    if detail.get('maxTdp'):
        feats.append(f'功耗 {detail["maxTdp"]}')
    entry['features'] = feats

    return entry


def main():
    specs_data = json.load(open(SPEC_FILE, encoding='utf-8'))
    known = {f['name'] for f in specs_data}
    specs_data += [m for m in MANUAL_PRODUCTS if m['name'] not in known]
    target = json.load(open(TARGET_FILE, encoding='utf-8'))

    os.makedirs(BACKUP_DIR, exist_ok=True)
    backup = os.path.join(BACKUP_DIR, f'nv-hardware_before_merge_{time.strftime("%Y%m%d_%H%M%S")}.json')
    shutil.copy2(TARGET_FILE, backup)

    index = {norm(h.get('name', '')): h for h in target}
    added, updated = [], []

    for family in specs_data:
        for variant in family['variants']:
            specs = family['specs']
            fresh = build_entry(family['name'], variant, specs)
            key = norm(fresh['name'])
            cur = index.get(key)

            if cur is None:
                fresh['officialSpecs'] = specs
                fresh['officialMeta'] = {
                    'source': family['source'],
                    'fetchedAt': family.get('fetchedAt', ''),
                }
                target.append(fresh)
                index[key] = fresh
                added.append(fresh['name'])
                continue

            # 只补空字段
            changed = False
            for field, value in fresh.items():
                if field in ('id', 'detailSpecs', 'tags', 'features'):
                    continue
                if not cur.get(field) and value:
                    cur[field] = value
                    changed = True
            for k, v in fresh['detailSpecs'].items():
                cur.setdefault('detailSpecs', {})
                if not cur['detailSpecs'].get(k) and v:
                    cur['detailSpecs'][k] = v
                    changed = True
            if not cur.get('tags'):
                cur['tags'] = fresh['tags']
                changed = True
            cur['officialSpecs'] = specs
            cur['officialMeta'] = {'source': family['source'], 'fetchedAt': family.get('fetchedAt', '')}
            if changed:
                updated.append(cur['name'])

    json.dump(target, open(TARGET_FILE, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)

    print(f'备份: {backup}')
    print(f'新增 {len(added)} 款: {added}')
    print(f'补充 {len(updated)} 款: {updated}')
    print(f'当前总数: {len(target)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
