#!/usr/bin/env python3
"""批量回填 docType：对现有 models.json 中所有模型按名称规则标注文档类型。

该脚本使用基于模型名关键词的规则（而非爬取页面内容），因为 GitCode/AtomGit
页面被 CloudWAF 拦截（HTTP 418），无法获取页面内容进行判断。

用法：
  python scripts/backfill_doctype.py           # 默认模式，只回填 docType 为空的模型
  python scripts/backfill_doctype.py --force   # 强制重新标注所有模型
  python scripts/backfill_doctype.py --dry-run # 仅预览，不写文件
  python scripts/backfill_doctype.py --stats   # 仅统计现有 docType 分布
"""

import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

# 复用爬虫中的函数（注意导入路径）
from scripts.crawler import _detect_doc_type
DATA_DIR = os.path.join(BASE_DIR, 'data')


def show_stats(models):
    """统计现有 docType 分布"""
    from collections import Counter
    counter = Counter()
    for m in models:
        counter[m.get('docType', '') or '(空)'] += 1
    print("当前 docType 分布:")
    for dt, cnt in counter.most_common():
        print(f"  {dt}: {cnt}")
    print(f"  总计: {len(models)}")


def backfill(force=False, dry_run=False, stats_only=False):
    models_file = os.path.join(DATA_DIR, 'models.json')
    lite_file = os.path.join(DATA_DIR, 'models-lite.json')

    if not os.path.exists(models_file):
        print(f"文件不存在: {models_file}")
        return

    with open(models_file, 'r', encoding='utf-8') as f:
        models = json.load(f)

    total = len(models)
    print(f"共 {total} 个模型")

    if stats_only:
        show_stats(models)
        return

    # 待处理模型
    to_process = []
    for m in models:
        if force or not m.get('docType'):
            to_process.append(m)

    print(f"待处理: {len(to_process)} 个")
    if not to_process:
        print("所有模型已有 docType，无需处理（使用 --force 强制重新标注）")
        return

    updated = 0
    failed = 0
    for i, m in enumerate(to_process):
        doc_url = m.get('docUrl', '')
        if not doc_url:
            m['docType'] = ''
            continue
        if not dry_run:
            print(f"  [{i+1}/{len(to_process)}] {m.get('name','')}... ", end='', flush=True)
        detected = _detect_doc_type(doc_url, timeout=10)
        old_dt = m.get('docType', '')
        if detected != old_dt:
            m['docType'] = detected or ''
            if detected:
                updated += 1
                if not dry_run:
                    print(f"{detected}")
            else:
                failed += 1
                if not dry_run:
                    print("(无法识别)")
        else:
            if not dry_run:
                print(f"(不变: {detected or '空'})")

    if dry_run:
        print(f"\n[Dry Run] 将更新 {updated} 个模型，跳过写文件")
        show_stats(models)
        return

    # 写回 models.json
    with open(models_file, 'w', encoding='utf-8') as f:
        json.dump(models, f, ensure_ascii=False, indent=2)
    print(f"\n已更新 models.json ({updated} 个模型)")

    # 同步更新 models-lite.json
    if os.path.exists(lite_file):
        with open(lite_file, 'r', encoding='utf-8') as f:
            lite_models = json.load(f)

        lite_idx = {m.get('id', ''): m for m in lite_models if m.get('id')}
        synced = 0
        for m in models:
            if m.get('docType') and m.get('id') in lite_idx:
                if lite_idx[m['id']].get('docType') != m['docType']:
                    lite_idx[m['id']]['docType'] = m['docType']
                    synced += 1

        with open(lite_file, 'w', encoding='utf-8') as f:
            json.dump(lite_models, f, ensure_ascii=False, indent=2)
        print(f"已同步 models-lite.json ({synced} 个)")

    show_stats(models)


if __name__ == '__main__':
    force = False
    dry_run = False
    stats_only = False

    for arg in sys.argv[1:]:
        if arg == '--force':
            force = True
        elif arg == '--dry-run':
            dry_run = True
        elif arg == '--stats':
            stats_only = True

    backfill(force=force, dry_run=dry_run, stats_only=stats_only)
