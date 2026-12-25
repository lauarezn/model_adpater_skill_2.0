#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导入建模实测数据到 data/modeling_perf.db。

数据源：
1. solution-agent 的 perf_data.db（含实测部署脚本）—— 默认 ../solution-agent/plateform/backend/data/perf_data.db
2. 当前工作台 data/performance.json（700 条实测性能基线）

运行：python3 scripts/import_modeling_data.py [solution_agent_perf_db]
"""

import json
import os
import re
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))

from admin.modeling import store  # noqa: E402
from admin.modeling.engine import _parse_parallel_strategy  # noqa: E402

SA_DB_DEFAULT = BASE_DIR.parent / 'solution-agent' / 'plateform' / 'backend' / 'data' / 'perf_data.db'
PERF_JSON = BASE_DIR / 'data' / 'performance.json'


def _norm_quant(q):
    if not q:
        return ''
    s = str(q).upper().strip()
    if s.startswith('W8A8'):
        return 'W8A8'
    if s.startswith('W4A8'):
        return 'W4A8'
    if 'BF16' in s:
        return 'bf16'
    if 'FP16' in s:
        return 'FP16'
    return s


def _map_hardware(raw_hw, product=''):
    text = f'{raw_hw or ""} {product or ""}'.upper().replace(' ', '')
    if 'A3' in text and ('560' in text or '575' in text):
        return 'ATLAS_800_A3_560T_128G_DIE'
    if 'A3' in text and '752' in text:
        return 'ATLAS_800_A3_752T_128G_DIE'
    if 'A2' in text and '280' in text:
        if '32G' in text:
            return 'ATLAS_800_A2_280T_32G_PCIE'
        return 'ATLAS_800_A2_280T_64G'
    if 'A2' in text and '376' in text:
        return 'ATLAS_800_A2_376T_64G'
    if 'A2' in text and '313' in text:
        return 'ATLAS_800_A2_313T_64G'
    return ''


def _parse_pd_topology(text, cards_per_node=8):
    """从 topology/product 解析 PD 分离的 P/D 卡数，返回 (pd_mode, p_cards, d_cards)。"""
    t = text or ''
    matches = re.findall(r'(\d+)\s*\*\s*(\d+)\s*([PD])', t)
    if matches:
        p_sum = sum(int(a) * int(b) * cards_per_node for a, b, role in matches if role == 'P')
        d_sum = sum(int(a) * int(b) * cards_per_node for a, b, role in matches if role == 'D')
        if p_sum > 0 and d_sum > 0:
            return 'PD分离', p_sum, d_sum
    if 'P' in t and 'D' in t and '+' in t:
        return 'PD分离', None, None
    return 'PD混部', None, None


def import_solution_agent(db_path):
    if not os.path.exists(db_path):
        print(f'[skip] solution-agent perf_data.db 不存在: {db_path}')
        return 0
    src = sqlite3.connect(str(db_path))
    src.row_factory = sqlite3.Row
    src_cols = {r[1] for r in src.execute('PRAGMA table_info(perf_records)')}
    rows = [dict(r) for r in src.execute('SELECT * FROM perf_records')]
    src.close()

    dst = store.get_perf_connection()
    dst.row_factory = sqlite3.Row
    inserted = 0
    for r in rows:
        ps = _parse_parallel_strategy(r.get('parallel_strategy') or '')

        def col(name, default=None):
            return r.get(name) if name in src_cols else default

        hw = r.get('hardware') or ''
        if not hw.startswith('ATLAS_'):
            mapped = _map_hardware(hw)
            if not mapped:
                continue
            hw = mapped
        dst.execute('''
            INSERT INTO perf_records (
                source, model_name, hardware, scene, data_format, vllm_version,
                deploy_script, parallel_strategy, pd_mode, total_cards, p_cards, d_cards,
                avg_input, avg_output, prefix_cache, max_concurrency, system_concurrency,
                ttft_avg, tpot_avg, output_tps, single_card_output_tps, e2e_tps,
                tp, dp, moe_tp, moe_ep, p_tp, p_dp, p_moe_tp, p_moe_ep,
                d_tp, d_dp, d_moe_tp, d_moe_ep, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            'solution-agent', r.get('model_name'), hw, r.get('scene') or '',
            _norm_quant(r.get('data_format')), r.get('vllm_version') or '0.23.0',
            r.get('deploy_script') or r.get('vllm_serve_raw') or '',
            r.get('parallel_strategy') or '', r.get('pd_mode') or 'PD混部',
            int(r.get('total_cards') or 0), r.get('p_cards'), r.get('d_cards'),
            int(r.get('avg_input') or 0), int(r.get('avg_output') or 0),
            float(r.get('prefix_cache') or 0),
            r.get('max_concurrency'), r.get('system_concurrency'),
            r.get('ttft_avg') or 0, r.get('tpot_avg') or 0, r.get('output_tps') or 0,
            r.get('single_card_output_tps') or 0, r.get('e2e_tps') or 0,
            col('tp') if col('tp') is not None else ps.get('tp'),
            col('dp') if col('dp') is not None else ps.get('dp'),
            col('moe_tp') if col('moe_tp') is not None else ps.get('moe_tp'),
            col('moe_ep') if col('moe_ep') is not None else ps.get('moe_ep'),
            col('p_tp') if col('p_tp') is not None else ps.get('p_tp'),
            col('p_dp') if col('p_dp') is not None else ps.get('p_dp'),
            col('p_moe_tp') if col('p_moe_tp') is not None else ps.get('p_moe_tp'),
            col('p_moe_ep') if col('p_moe_ep') is not None else ps.get('p_moe_ep'),
            col('d_tp') if col('d_tp') is not None else ps.get('d_tp'),
            col('d_dp') if col('d_dp') is not None else ps.get('d_dp'),
            col('d_moe_tp') if col('d_moe_tp') is not None else ps.get('d_moe_tp'),
            col('d_moe_ep') if col('d_moe_ep') is not None else ps.get('d_moe_ep'),
            r.get('created_at'),
        ))
        inserted += 1
    dst.commit()
    dst.close()
    print(f'[solution-agent] 导入 {inserted}/{len(rows)} 条实测记录')
    return inserted


def import_workbench_json(json_path):
    if not os.path.exists(json_path):
        print(f'[skip] performance.json 不存在: {json_path}')
        return 0
    data = json.loads(Path(json_path).read_text(encoding='utf-8'))
    items = data.get('items', [])
    dst = store.get_perf_connection()
    inserted = 0
    skipped_hw = 0
    for it in items:
        hw = _map_hardware(it.get('hardware'), it.get('product'))
        if not hw:
            skipped_hw += 1
            continue
        topology = it.get('topology') or ''
        product = it.get('product') or ''
        pd_mode, p_cards, d_cards = _parse_pd_topology(topology) if topology else ('PD混部', None, None)
        if pd_mode == 'PD混部' and (product and re.search(r'\d+\s*\*\s*\d+\s*[PD]', product)):
            pd_mode, p_cards, d_cards = _parse_pd_topology(product)
        total_cards = int(float(it.get('total_cards') or 0))

        avg_in_raw = float(it.get('avg_input') or 0)
        avg_out_raw = float(it.get('avg_output') or 0)
        # performance.json 的 avg_input/avg_output 单位是 K（如 8.0 表示 8K tokens）
        avg_input = int(round(avg_in_raw * 1000)) if avg_in_raw and avg_in_raw < 1000 else int(avg_in_raw)
        avg_output = int(round(avg_out_raw * 1000)) if avg_out_raw and avg_out_raw < 1000 else int(avg_out_raw)
        concurrency = it.get('max_concurrency') or it.get('concurrency')
        dst.execute('''
            INSERT INTO perf_records (
                source, model_name, hardware, scene, data_format, vllm_version,
                deploy_script, parallel_strategy, pd_mode, total_cards, p_cards, d_cards,
                avg_input, avg_output, prefix_cache, max_concurrency, system_concurrency,
                ttft_avg, tpot_avg, output_tps, single_card_output_tps, e2e_tps,
                tp, dp, moe_tp, moe_ep, p_tp, p_dp, p_moe_tp, p_moe_ep,
                d_tp, d_dp, d_moe_tp, d_moe_ep
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            'workbench', (it.get('model') or '').strip(), hw, it.get('scenario') or '',
            _norm_quant(it.get('data_format')), it.get('version') or '0.23.0',
            '', it.get('parallel') or '', pd_mode,
            total_cards, p_cards, d_cards,
            avg_input, avg_output, float(it.get('prefix_cache') or 0),
            concurrency, it.get('concurrency'),
            it.get('ttft_ms') or 0, it.get('tpot_ms') or 0,
            it.get('output_tps') or 0, it.get('per_card_output_tps') or 0,
            it.get('e2e_tps') or 0,
            None, None, None, None, None, None, None, None, None, None, None, None,
        ))
        inserted += 1
    dst.commit()
    dst.close()
    print(f'[workbench] 导入 {inserted}/{len(items)} 条（硬件无法映射跳过 {skipped_hw} 条）')
    return inserted


def main():
    sa_db = sys.argv[1] if len(sys.argv) > 1 else str(SA_DB_DEFAULT)
    store.PERF_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    # 重建实测库表（缓存库不动）
    if os.path.exists(str(store.PERF_DB_PATH)):
        os.remove(str(store.PERF_DB_PATH))
    store.init_db()
    store.init_cache_db()
    n1 = import_solution_agent(sa_db)
    n2 = import_workbench_json(str(PERF_JSON))
    conn = store.get_perf_connection()
    total = conn.execute('SELECT COUNT(*) FROM perf_records').fetchone()[0]
    with_script = conn.execute("SELECT COUNT(*) FROM perf_records WHERE deploy_script != ''").fetchone()[0]
    models = conn.execute('SELECT COUNT(DISTINCT model_name) FROM perf_records').fetchone()[0]
    conn.close()
    print(f'[done] 实测库共 {total} 条（含部署脚本 {with_script} 条，模型 {models} 个）')


if __name__ == '__main__':
    main()
