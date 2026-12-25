#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把文档新增厂商（Apple/Intel/Google/AWS）导入 data/global-hardware.json。

用户已确认的规则：
  - 跳过 3 条汇总条目（只有 4-6 个键值对，无具体数值）
  - category 按用途：数据中心 / 工作站 / 移动端 / 消费级 / 边缘
  - 口径不做归一：单芯片就标单芯片，单位不换算（PFLOPS 保持原值 + remark 注明）
  - 非数值（待官方公布）与多配置值：字段留空，写 remark
用法：
  /usr/bin/python3.11 scripts/import_new_vendors.py --dry-run   # 只打印将要写入的内容
  /usr/bin/python3.11 scripts/import_new_vendors.py             # 备份后写入
"""
import argparse
import json
import re
import shutil
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_new_vendors import (  # noqa: E402
    DEFAULT_DOCX, NEW_VENDORS, classify, map_field, norm_name,
)
from dryrun_global_hw_gap import load_sections, section_pairs  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / 'data/global-hardware.json'
BACKUP_DIR = ROOT / 'data/backups'
SCHEMA_KEYS = [
    'id', 'name', 'vendor', 'category', 'config', 'chipArch', 'dataFormats',
    'fp64', 'fp32', 'fp16', 'bf16', 'fp8', 'fp4', 'int8', 'memoryType',
    'memoryGB', 'memoryBandwidth', 'powerCard', 'powerRack', 'totalBandwidth',
    'intraInterconnect', 'd2dBandwidth', 'scaleUp', 'scaleUpBandwidth',
    'scaleOut', 'scaleOutBandwidth', 'confidential', 'virtualization',
    'vmInstances', 'decoder', 'encoder', 'jpegDecoder', 'hostInterface',
    'hostBandwidth', 'formFactor', 'size', 'docUrl', 'remark',
]
NOT_NUMERIC_RE = re.compile(r'^(待|未|暂无|N/?A|TBD|待定)', re.I)
NUM_RE = re.compile(r'(\d[\d,.]*)')

# 只有这些字段按数值处理，文本字段一律保留原文
UNIT_OF_FIELD = {
    'fp64': 'TFLOPS', 'fp32': 'TFLOPS', 'fp16': 'TFLOPS', 'bf16': 'TFLOPS',
    'fp8': 'TFLOPS', 'fp4': 'TFLOPS', 'int8': 'TOPS', 'memoryGB': 'GB',
    'memoryBandwidth': 'GB/s', 'd2dBandwidth': 'GB/s', 'hostBandwidth': 'GB/s',
    'totalBandwidth': 'GB/s', 'scaleUpBandwidth': 'GB/s',
    'scaleOutBandwidth': 'GB/s', 'powerCard': 'W', 'powerRack': 'kW',
}
UNIT_TOKEN_RE = re.compile(r'(PFLOPS|TFLOPS|TOPS|TB/s|GB/s|Tb/s|Gb/s|kW|MB|GB|TB|W)',
                           re.I)


def detect_unit(value):
    m = UNIT_TOKEN_RE.search(value)
    return m.group(1) if m else ''


def field_for(key, value):
    """机柜/整机功耗归 powerRack，其余走通用映射。"""
    nk = re.sub(r'[（(][^（()）]*[)）]', '', key)
    if re.search(r'机柜|整机|系统|Rack', nk + key, re.I) and re.search(r'TDP|功耗|power', nk + key, re.I):
        return 'powerRack'
    return map_field(key)


NUMERIC_FIELDS = {
    'fp64', 'fp32', 'fp16', 'bf16', 'fp8', 'fp4', 'int8', 'memoryGB',
    'memoryBandwidth', 'powerCard', 'powerRack', 'totalBandwidth',
    'd2dBandwidth', 'scaleUpBandwidth', 'scaleOutBandwidth', 'hostBandwidth',
    'vmInstances',
}


def clean_value(v, field):
    """返回 (字段值, 备注片段)。数值字段提取数字，文本字段保留原文。"""
    s = re.sub(r'\s+', ' ', v).strip()
    if not s:
        return '', ''
    if field not in NUMERIC_FIELDS:
        return s, ''
    if NOT_NUMERIC_RE.match(s):
        return '', s
    nums = NUM_RE.findall(s)
    if not nums:
        return '', s
    # 「8× HBM3e 12层」这类是描述，不是容量
    if re.match(r'^[\s~约]*\d+\s*[×xX]', s):
        return '', f'描述性值：{s}'
    # 多配置：只认「数字+容量单位 / 数字」这种并列，避免把 TB/s 里的斜杠误判
    if re.search(r'\d\s*(?:GB|TB|G|T)\s*[/、]\s*\d', s):
        return '', f'多配置：{s}'
    return nums[0].replace(',', ''), ''


def build_records(dry_run=False):
    sections = load_sections(Path(DEFAULT_DOCX))
    records, skipped = [], []

    for s in sections:
        title = s['title']
        if '卡价库' in title:
            continue
        vendor = ''
        for v, aliases in NEW_VENDORS.items():
            if any(title.lower().startswith(a) for a in aliases):
                vendor = v
                break
        if not vendor:
            continue

        pairs, _sum = section_pairs(s)
        name, remark_extra, _kinds = norm_name(title, vendor)
        category, scope = classify(title)
        is_summary = len(pairs) <= 6 or re.search(r'(系列|M-Series|Max Series)', title, re.I)
        if is_summary:
            skipped.append(title)
            continue

        rec = {k: '' for k in SCHEMA_KEYS}
        rec['name'] = name
        rec['vendor'] = vendor
        rec['category'] = scope
        notes = []
        if remark_extra:
            notes.append(remark_extra)

        unit_notes = []
        for k, v, _src in pairs:
            field = field_for(k, v)
            if not field or field in ('id', 'name', 'vendor', 'category', 'remark'):
                continue
            val, note = clean_value(v, field)
            if field in rec and not rec[field]:
                rec[field] = val
            if note:
                notes.append(f'{k}：{note}')
            # 单位与字段默认单位不一致时记录，值本身不换算
            u = detect_unit(v)
            if u and field in UNIT_OF_FIELD:
                want = UNIT_OF_FIELD[field]
                if u.upper() not in (want.upper(), want.replace('/s', 'b/s').upper()):
                    unit_notes.append(f'{field} 原值单位 {u}')

        # 口径标注
        low = title.lower()
        if 'jaguar shores' in low:
            notes.append('机柜级系统参数，非单卡')
        elif scope == '数据中心':
            notes.append('单芯片参数')
        elif scope == '工作站':
            notes.append('工作站级 SoC 参数')
        else:
            notes.append('端侧设备参数')
        if unit_notes:
            notes.append(f'{"；".join(dict.fromkeys(unit_notes))}（未换算）')

        rec['remark'] = '；'.join(dict.fromkeys(notes))
        records.append(rec)

    return records, skipped


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    data = json.load(open(DATA, encoding='utf-8'))
    records, skipped = build_records()

    start = max(int(r['id'].split('-')[1]) for r in data) + 1
    for i, r in enumerate(records):
        r['id'] = f'ghw-{start + i}'

    # 全局唯一性校验
    existing = {(r['vendor'], r['name']) for r in data}
    dup = [(r['vendor'], r['name']) for r in records if (r['vendor'], r['name']) in existing]
    if dup:
        raise SystemExit(f'与现有数据重名：{dup}')

    print(f'新增 {len(records)} 条，跳过汇总 {len(skipped)} 条')
    for t in skipped:
        print('  SKIP:', t)
    print('分类分布:', dict(Counter(r['category'] for r in records)))
    print('厂商分布:', dict(Counter(r['vendor'] for r in records)))
    print('样例:')
    for r in records[:3]:
        print(' ', r['id'], r['name'], '|', r['category'], '|', r['remark'])

    if args.dry_run:
        print('dry-run，未写入')
        return

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    backup = BACKUP_DIR / f'{stamp}_global-hardware.json'
    shutil.copy2(DATA, backup)
    print('backup:', backup)

    merged = data + records
    DATA.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding='utf-8')
    print('written:', len(merged), '条')


if __name__ == '__main__':
    main()
