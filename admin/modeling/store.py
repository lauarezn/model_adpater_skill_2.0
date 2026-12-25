# -*- coding: utf-8 -*-
"""建模性能数据存储层：实测库（modeling_perf.db）+ 寻优缓存（modeling_cache.db）。

移植自 solution-agent plateform/backend/database.py 的性能查询与缓存部分，
适配售前选型工作台的路径与硬件命名口径（硬件统一使用 msmodeling 设备 ID）。
"""

import json
import os
import sqlite3

from admin.modeling.config import (
    PERF_DB_PATH, CACHE_DB_PATH, HARDWARE_PROFILE, HARDWARE_DISPLAY_PROFILE,
    HARDWARE_ID_TO_DISPLAY, normalize_model_key,
)

K_UNIT = 1000
LENGTH_TOLERANCE_PCT = 0.10


def normalize_quantize(quantize):
    """量化方式归一化（用于数据库匹配）。"""
    if not quantize:
        return quantize
    q = str(quantize).upper()
    if q.startswith('W8A8'):
        return 'W8A8'
    if q.startswith('W4A8'):
        return 'W4A8'
    return quantize


def length_tolerance(tokens):
    return int(float(tokens) * LENGTH_TOLERANCE_PCT)


def k_to_tokens(k):
    return int(round(float(k) * K_UNIT))


def tokens_to_k(tokens):
    return round(float(tokens) / K_UNIT / 0.5) * 0.5


def get_perf_connection():
    conn = sqlite3.connect(str(PERF_DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def get_cache_connection():
    conn = sqlite3.connect(str(CACHE_DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def get_connection():
    return get_perf_connection()


def _has_column(conn, table, column):
    cursor = conn.execute('PRAGMA table_info(%s)' % table)
    return any(row[1] == column for row in cursor.fetchall())


def init_db():
    os.makedirs(os.path.dirname(str(PERF_DB_PATH)), exist_ok=True)
    conn = get_connection()
    conn.execute('''
        CREATE TABLE IF NOT EXISTS perf_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT DEFAULT '',
            model_name TEXT NOT NULL,
            hardware TEXT NOT NULL,
            scene TEXT DEFAULT '',
            data_format TEXT DEFAULT '',
            vllm_version TEXT DEFAULT '0.23.0',
            deploy_script TEXT DEFAULT '',
            parallel_strategy TEXT DEFAULT '',
            pd_mode TEXT NOT NULL DEFAULT 'PD混部',
            total_cards INTEGER DEFAULT 0,
            p_cards INTEGER,
            d_cards INTEGER,
            avg_input INTEGER DEFAULT 0,
            avg_output INTEGER DEFAULT 0,
            prefix_cache REAL DEFAULT 0,
            max_concurrency INTEGER,
            system_concurrency REAL,
            ttft_avg REAL DEFAULT 0,
            tpot_avg REAL DEFAULT 0,
            output_tps REAL DEFAULT 0,
            single_card_output_tps REAL DEFAULT 0,
            e2e_tps REAL DEFAULT 0,
            tp INTEGER,
            dp INTEGER,
            moe_tp INTEGER,
            moe_ep INTEGER,
            p_tp INTEGER,
            p_dp INTEGER,
            p_moe_tp INTEGER,
            p_moe_ep INTEGER,
            d_tp INTEGER,
            d_dp INTEGER,
            d_moe_tp INTEGER,
            d_moe_ep INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_mp_model ON perf_records(model_name)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_mp_hardware ON perf_records(hardware)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_mp_pd_mode ON perf_records(pd_mode)')
    conn.commit()
    conn.close()


def init_cache_db():
    os.makedirs(os.path.dirname(str(CACHE_DB_PATH)), exist_ok=True)
    conn = get_cache_connection()
    conn.execute('''
        CREATE TABLE IF NOT EXISTS modeling_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            model_name TEXT NOT NULL,
            hardware TEXT NOT NULL,
            pd_mode TEXT NOT NULL,
            quantize TEXT NOT NULL,
            input_length INTEGER NOT NULL,
            output_length INTEGER NOT NULL,
            num_devices INTEGER,
            p_cards INTEGER,
            d_cards INTEGER,
            priority TEXT NOT NULL,
            ttft_limit REAL,
            tpot_limit REAL,
            prefix_cache TEXT,
            dp_param TEXT,
            throughput REAL NOT NULL,
            ttft REAL NOT NULL,
            tpot REAL NOT NULL,
            concurrency INTEGER NOT NULL,
            tp INTEGER NOT NULL,
            dp_result INTEGER NOT NULL,
            pp INTEGER NOT NULL,
            batch_size INTEGER NOT NULL,
            candidates_json TEXT,
            vllm_param_config TEXT NOT NULL,
            scene TEXT,
            data_format TEXT,
            context_length INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_mc_model ON modeling_cache(model_name)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_mc_hardware ON modeling_cache(hardware)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_mc_pd_mode ON modeling_cache(pd_mode)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_mc_quantize ON modeling_cache(quantize)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_mc_priority ON modeling_cache(priority)')
    conn.commit()
    conn.close()
    init_pd_split_cache()


def init_pd_split_cache():
    conn = get_cache_connection()
    conn.execute('''
        CREATE TABLE IF NOT EXISTS pd_split_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            model_name TEXT NOT NULL,
            hardware TEXT NOT NULL,
            quantize TEXT NOT NULL,
            input_length INTEGER NOT NULL,
            output_length INTEGER NOT NULL,
            estimated_cards INTEGER NOT NULL,
            ttft_limit REAL NOT NULL,
            tpot_limit REAL NOT NULL,
            result_json TEXT NOT NULL,
            plans_json TEXT
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_pds_model ON pd_split_cache(model_name)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_pds_hardware ON pd_split_cache(hardware)')
    conn.commit()
    conn.close()


def _hardware_series_memory(hardware):
    """把硬件 ID 或显示名归一为 (series, memory_gb)；未知返回 None。"""
    if not hardware:
        return None
    hw = str(hardware)
    if hw in HARDWARE_PROFILE:
        p = HARDWARE_PROFILE[hw]
        return (p['series'], p['memory_gb'])
    if hw in HARDWARE_DISPLAY_PROFILE:
        p = HARDWARE_DISPLAY_PROFILE[hw]
        return (p['series'], p['memory_gb'])
    # 兼容工作台显示名写法（系列 + 显存信息）
    up = hw.upper()
    if '850E' in up:
        series = '850E'
    elif '850' in up:
        series = '850'
    elif '950' in up:
        series = '950'
    elif '350' in up:
        series = '350'
    elif 'A3' in up:
        series = 'A3'
    elif 'A2' in up:
        series = 'A2'
    elif 'TEST' in up:
        series = 'TEST'
    else:
        return None
    mem = 64
    if '32G' in up or '32GB' in up:
        mem = 32
    elif '128G' in up or '128GB' in up:
        mem = 128
    elif '144G' in up or '144GB' in up:
        mem = 144
    elif '112G' in up or '112GB' in up:
        mem = 112
    elif '96G' in up or '96GB' in up:
        mem = 96
    elif '84G' in up or '84GB' in up:
        mem = 84
    return (series, mem)


def _hardware_match_values(hardware):
    """返回与硬件系列+显存口径一致的所有库内存法（显示名 + 设备 ID）。"""
    prof = _hardware_series_memory(hardware)
    if not prof:
        return None
    series, memory = prof
    displays = [d for d, p in HARDWARE_DISPLAY_PROFILE.items()
                if p['series'] == series and p['memory_gb'] == memory]
    ids = [dev_id for dev_id, disp in HARDWARE_ID_TO_DISPLAY.items()
           if disp in displays]
    return displays + ids


_MODEL_SQL_NORM = "LOWER(REPLACE(REPLACE(model_name, ' ', ''), char(9), ''))"


def _model_short_name(model_name):
    s = str(model_name or '').strip()
    if '/' in s:
        return s.split('/')[-1]
    return s


def _model_query_key(model_name):
    """模型名匹配键：取短名并忽略大小写与空白。"""
    return normalize_model_key(_model_short_name(model_name))


def query_database(params):
    """查询实测库，返回匹配的最佳记录 dict 或 None。

    优先级/约束软排序：满足时延约束的排前，其次按优化目标（高吞吐看并发，低时延看吞吐）。
    """
    conn = get_connection()
    cursor = conn.cursor()

    has_data_format = _has_column(conn, 'perf_records', 'data_format')

    conditions = []
    values = []

    model_name = _model_query_key(params.get('model', '') or '')
    if model_name:
        conditions.append(f'{_MODEL_SQL_NORM} LIKE ?')
        values.append(f'%{model_name}%')

    hardware = params.get('hardware', '')
    if hardware:
        matched = _hardware_match_values(hardware)
        if matched is None:
            conn.close()
            return None
        if matched:
            placeholders = ','.join('?' * len(matched))
            conditions.append('hardware IN (%s)' % placeholders)
            values.extend(matched)
        else:
            conn.close()
            return None

    pd_mode = params.get('pdMode', '')
    if pd_mode:
        conditions.append('pd_mode = ?')
        values.append(pd_mode)

    quantize = params.get('quantize', '')
    if quantize:
        quantize_norm = normalize_quantize(quantize)
        if not has_data_format:
            pass
        elif quantize_norm == 'DISABLED':
            conditions.append('(data_format LIKE ? OR data_format LIKE ? OR data_format = "")')
            values.extend(['%FP16%', '%bf16%'])
        elif quantize_norm in ('W8A8', 'W4A8'):
            conditions.append('data_format = ?')
            values.append(quantize_norm)
        else:
            conn.close()
            return None

    input_length = params.get('inputLen', 0)
    if input_length:
        input_len_val = int(input_length)
        conditions.append('ABS(avg_input - ?) <= ?')
        values.extend([input_len_val, length_tolerance(input_len_val)])

    output_length = params.get('outputLen', 0)
    if output_length:
        output_len_val = int(output_length)
        conditions.append('ABS(avg_output - ?) <= ?')
        values.extend([output_len_val, length_tolerance(output_len_val)])

    is_disagg = pd_mode == 'PD分离'
    if is_disagg:
        p_cards = params.get('pCards', '')
        if p_cards:
            conditions.append('ABS(COALESCE(p_cards, 0) - ?) <= 2')
            values.append(int(p_cards))
        d_cards = params.get('dCards', '')
        if d_cards:
            conditions.append('ABS(COALESCE(d_cards, 0) - ?) <= 2')
            values.append(int(d_cards))
    else:
        num_devices = params.get('numDevices', '')
        if num_devices:
            conditions.append('total_cards = ?')
            values.append(int(num_devices))

    prefix_cache = params.get('prefixCache', '')
    if prefix_cache and str(prefix_cache) in ('是', 'True', 'true'):
        conditions.append('(typeof(prefix_cache) IN ("integer", "real") AND prefix_cache > 0)')

    if not conditions:
        conn.close()
        return None

    base_query = 'SELECT * FROM perf_records WHERE ' + ' AND '.join(conditions)
    try:
        cursor.execute(base_query, values)
        all_candidates = cursor.fetchall()
    finally:
        conn.close()

    if not all_candidates:
        return None

    priority = params.get('priority', '')
    ttft = params.get('ttft')
    tpot = params.get('tpot')
    has_ttft_constraint = bool(ttft) and float(ttft) > 0
    has_tpot_constraint = bool(tpot) and float(tpot) > 0

    candidates = [dict(row) for row in all_candidates]

    def _sort_key(row):
        ttft_ok = (not has_ttft_constraint) or (row['ttft_avg'] or 0) <= float(ttft)
        tpot_ok = (not has_tpot_constraint) or (row['tpot_avg'] or 0) <= float(tpot)
        satisfied = ttft_ok and tpot_ok
        if priority == '高吞吐':
            metric = row.get('max_concurrency', 0) or row.get('system_concurrency', 0) or 0
        else:
            metric = row.get('output_tps', 0) or 0
        return (satisfied, metric)

    return max(candidates, key=_sort_key)


def query_pd_split_perf_plans(params):
    """查询实测库中 PD 分离记录，返回该场景下全部可用卡数方案（按 P/D 卡数去重）。"""
    conn = get_connection()
    cursor = conn.cursor()
    has_data_format = _has_column(conn, 'perf_records', 'data_format')

    conditions = ["pd_mode = 'PD分离'"]
    values = []

    model_name = _model_query_key(params.get('model', '') or '')
    if not model_name:
        conn.close()
        return None
    conditions.append(f'{_MODEL_SQL_NORM} LIKE ?')
    values.append(f'%{model_name}%')

    hardware = params.get('hardware', '')
    if hardware:
        matched = _hardware_match_values(hardware)
        if not matched:
            conn.close()
            return None
        placeholders = ','.join('?' * len(matched))
        conditions.append('hardware IN (%s)' % placeholders)
        values.extend(matched)

    quantize = params.get('quantize', '')
    if quantize:
        quantize_norm = normalize_quantize(quantize)
        if has_data_format:
            if quantize_norm == 'DISABLED':
                conditions.append('(data_format LIKE ? OR data_format LIKE ? OR data_format = "")')
                values.extend(['%FP16%', '%bf16%'])
            elif quantize_norm in ('W8A8', 'W4A8'):
                conditions.append('data_format = ?')
                values.append(quantize_norm)
            else:
                conn.close()
                return None

    input_length = params.get('inputLen', 0)
    if input_length:
        input_len_val = int(input_length)
        conditions.append('ABS(avg_input - ?) <= ?')
        values.extend([input_len_val, length_tolerance(input_len_val)])

    output_length = params.get('outputLen', 0)
    if output_length:
        output_len_val = int(output_length)
        conditions.append('ABS(avg_output - ?) <= ?')
        values.extend([output_len_val, length_tolerance(output_len_val)])

    try:
        cursor.execute('SELECT * FROM perf_records WHERE ' + ' AND '.join(conditions), values)
        rows = [dict(r) for r in cursor.fetchall()]
    finally:
        conn.close()
    if not rows:
        return None

    ttft = params.get('ttft')
    tpot = params.get('tpot')
    has_ttft_constraint = bool(ttft) and float(ttft) > 0
    has_tpot_constraint = bool(tpot) and float(tpot) > 0

    best_by_combo = {}
    for row in rows:
        p_c = row.get('p_cards') or 0
        d_c = row.get('d_cards') or 0
        key = (p_c, d_c)
        ttft_ok = (not has_ttft_constraint) or (row.get('ttft_avg') or 0) <= float(ttft)
        tpot_ok = (not has_tpot_constraint) or (row.get('tpot_avg') or 0) <= float(tpot)
        satisfied = ttft_ok and tpot_ok
        metric = row.get('output_tps') or 0
        cur = best_by_combo.get(key)
        if cur is None or (satisfied, metric) > (cur[0], cur[1]):
            best_by_combo[key] = (satisfied, metric, row)

    plans = []
    for (p_c, d_c), (satisfied, _metric, row) in best_by_combo.items():
        plans.append({
            'record_id': row.get('id'),
            'p_cards': p_c,
            'd_cards': d_c,
            'total_cards': p_c + d_c,
            'throughput': row.get('output_tps'),
            'ttft': row.get('ttft_avg'),
            'tpot': row.get('tpot_avg'),
            'concurrency': row.get('max_concurrency') or row.get('system_concurrency'),
            'p_tp': row.get('p_tp'),
            'p_dp': row.get('p_dp'),
            'd_tp': row.get('d_tp'),
            'd_dp': row.get('d_dp'),
            'strategy': row.get('parallel_strategy') or '',
            'deploy_script': row.get('deploy_script') or '',
            'latency_satisfied': satisfied,
        })
    plans.sort(key=lambda p: (not p['latency_satisfied'], p['total_cards']))
    return plans


# ============ 缓存库（PD混部） ============

def query_cache_database(params, return_multi=False):
    conn = get_cache_connection()
    cursor = conn.cursor()

    conditions = []
    values = []

    model_name = _model_query_key(params.get('model', '') or '')
    if model_name:
        conditions.append(f'{_MODEL_SQL_NORM} = ?')
        values.append(model_name)

    hardware = params.get('hardware', '')
    if hardware:
        prof = _hardware_series_memory(hardware)
        if not prof:
            conn.close()
            return None
        series, memory = prof
        matched_displays = [d for d, p in HARDWARE_DISPLAY_PROFILE.items()
                            if p['series'] == series and p['memory_gb'] == memory]
        if matched_displays:
            placeholders = ','.join('?' * len(matched_displays))
            conditions.append('hardware IN (%s)' % placeholders)
            values.extend(matched_displays)
        else:
            conn.close()
            return None

    pd_mode = params.get('pdMode', '')
    if pd_mode:
        conditions.append('pd_mode = ?')
        values.append(pd_mode)

    quantize = params.get('quantize', '')
    if quantize:
        conditions.append('quantize = ?')
        values.append(quantize)

    priority = params.get('priority', '')
    if priority:
        conditions.append('priority = ?')
        values.append(priority)

    ttft_limit = params.get('ttft')
    if ttft_limit and float(ttft_limit) > 0:
        conditions.append('(ttft_limit IS NULL OR ttft_limit <= ?)')
        values.append(float(ttft_limit))
    else:
        conditions.append('ttft_limit IS NULL')

    tpot_limit = params.get('tpot')
    if tpot_limit and float(tpot_limit) > 0:
        conditions.append('(tpot_limit IS NULL OR tpot_limit <= ?)')
        values.append(float(tpot_limit))
    else:
        conditions.append('tpot_limit IS NULL')

    input_length = params.get('inputLen', 0)
    if input_length:
        input_len_val = int(input_length)
        conditions.append('ABS(input_length - ?) <= ?')
        values.extend([input_len_val, length_tolerance(input_len_val)])

    output_length = params.get('outputLen', 0)
    if output_length:
        output_len_val = int(output_length)
        conditions.append('ABS(output_length - ?) <= ?')
        values.extend([output_len_val, length_tolerance(output_len_val)])

    is_disagg = pd_mode == 'PD分离'
    if is_disagg:
        p_cards = params.get('pCards', '')
        if p_cards:
            conditions.append('p_cards = ?')
            values.append(int(p_cards))
        d_cards = params.get('dCards', '')
        if d_cards:
            conditions.append('d_cards = ?')
            values.append(int(d_cards))
    else:
        num_devices = params.get('numDevices', '')
        if num_devices:
            conditions.append('num_devices = ?')
            values.append(int(num_devices))

    prefix_cache = params.get('prefixCache', '')
    if prefix_cache:
        conditions.append('prefix_cache = ?')
        values.append(prefix_cache)

    if not conditions:
        conn.close()
        return None

    base_query = 'SELECT * FROM modeling_cache WHERE ' + ' AND '.join(conditions)

    if return_multi:
        if pd_mode == 'PD分离':
            order = 'ORDER BY (p_cards + d_cards) ASC, throughput DESC'
        else:
            order = 'ORDER BY num_devices ASC, throughput DESC'
        cursor.execute(base_query + ' ' + order, values)
        rows = cursor.fetchall()
        conn.close()
        return [dict(r) for r in rows] if rows else None

    if priority == '高吞吐':
        order_by = 'concurrency DESC'
    elif priority == '低时延':
        order_by = 'ttft ASC'
    else:
        order_by = 'throughput DESC'

    cursor.execute(base_query + f' ORDER BY {order_by} LIMIT 1', values)
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def _build_cache_match_conditions(params, is_disagg=False):
    conditions = []
    values = []

    model_name = _model_query_key(params.get('model', '') or '')
    if model_name:
        conditions.append(f'{_MODEL_SQL_NORM} = ?')
        values.append(model_name)

    hardware_id = params.get('hardware', '')
    hardware = HARDWARE_ID_TO_DISPLAY.get(hardware_id, hardware_id)
    if hardware:
        conditions.append('hardware = ?')
        values.append(hardware)

    pd_mode = params.get('pdMode', '')
    if pd_mode:
        conditions.append('pd_mode = ?')
        values.append(pd_mode)

    quantize = params.get('quantize', '')
    if quantize:
        conditions.append('quantize = ?')
        values.append(quantize)

    priority = params.get('priority', '')
    if priority:
        conditions.append('priority = ?')
        values.append(priority)

    ttft_limit = params.get('ttft')
    if ttft_limit and float(ttft_limit) > 0:
        conditions.append('ttft_limit = ?')
        values.append(float(ttft_limit))
    else:
        conditions.append('ttft_limit IS NULL')

    tpot_limit = params.get('tpot')
    if tpot_limit and float(tpot_limit) > 0:
        conditions.append('tpot_limit = ?')
        values.append(float(tpot_limit))
    else:
        conditions.append('tpot_limit IS NULL')

    input_length = params.get('inputLen', 0)
    if input_length:
        conditions.append('input_length = ?')
        values.append(int(input_length))

    output_length = params.get('outputLen', 0)
    if output_length:
        conditions.append('output_length = ?')
        values.append(int(output_length))

    if is_disagg:
        p_cards = params.get('pCards', '')
        if p_cards:
            conditions.append('p_cards = ?')
            values.append(int(p_cards))
        d_cards = params.get('dCards', '')
        if d_cards:
            conditions.append('d_cards = ?')
            values.append(int(d_cards))
    else:
        num_devices = params.get('numDevices', '')
        if num_devices:
            conditions.append('num_devices = ?')
            values.append(int(num_devices))

    prefix_cache = params.get('prefixCache', '')
    if prefix_cache:
        conditions.append('prefix_cache = ?')
        values.append(prefix_cache)

    return conditions, values


def save_to_cache(params, agent_result, vllm_param_config='', is_disagg=False):
    conn = get_cache_connection()
    cursor = conn.cursor()

    model_name = _model_query_key(params.get('model', '') or '')
    hardware_id = params.get('hardware', '')
    hardware = HARDWARE_ID_TO_DISPLAY.get(hardware_id, hardware_id)
    pd_mode = params.get('pdMode', '')
    quantize = params.get('quantize', '')
    input_length = int(params.get('inputLen', 0) or 0)
    output_length = int(params.get('outputLen', 0) or 0)
    priority = params.get('priority', '')
    ttft_limit = params.get('ttft')
    tpot_limit = params.get('tpot')
    prefix_cache = params.get('prefixCache', '')
    dp = params.get('dp', '')

    p_cards = params.get('pCards') if is_disagg else None
    d_cards = params.get('dCards') if is_disagg else None
    num_devices = params.get('numDevices') if not is_disagg else None

    performance_data = (agent_result or {}).get('performance_data', {})
    best = performance_data.get('best', {}) or {}

    if is_disagg:
        throughput = best.get('throughput', 0) or 0
        ttft = best.get('ttft', 0) or 0
        tpot = best.get('tpot', 0) or 0
        concurrency = best.get('concurrency', 0) or 0
        tp = best.get('p_tp', 1) or best.get('tp', 1) or 1
        dp_val = best.get('p_dp', 1) or best.get('dp', 1) or 1
        pp = 1
        batch_size = best.get('p_batch_size', 1) or best.get('batch_size', 1) or 1
    else:
        throughput = best.get('throughput', 0) or 0
        ttft = best.get('ttft', 0) or 0
        tpot = best.get('tpot', 0) or 0
        concurrency = best.get('concurrency', 0) or 0
        tp = best.get('tp', 1) or 1
        dp_val = best.get('dp', 1) or 1
        pp = best.get('pp', 1) or 1
        batch_size = best.get('batch_size', 1) or 1

    candidates = performance_data.get('candidates', []) or []
    candidates_json = json.dumps(candidates, ensure_ascii=False) if candidates else None

    conditions, values = _build_cache_match_conditions(params, is_disagg)
    if conditions:
        cursor.execute('SELECT id, vllm_param_config FROM modeling_cache WHERE '
                       + ' AND '.join(conditions) + ' ORDER BY id ASC', values)
        existing = cursor.fetchall()
    else:
        existing = []

    if existing:
        no_script_rows = [r for r in existing if not r['vllm_param_config']]
        if no_script_rows:
            latest_id = no_script_rows[-1]['id']
            cursor.execute('''
                UPDATE modeling_cache SET
                    ttft_limit = ?, tpot_limit = ?, prefix_cache = ?, dp_param = ?,
                    throughput = ?, ttft = ?, tpot = ?, concurrency = ?,
                    tp = ?, dp_result = ?, pp = ?, batch_size = ?,
                    candidates_json = COALESCE(?, candidates_json)
                WHERE id = ?
            ''', (
                float(ttft_limit) if ttft_limit else None,
                float(tpot_limit) if tpot_limit else None,
                prefix_cache, dp,
                throughput, ttft, tpot, concurrency, tp, dp_val, pp, batch_size,
                candidates_json, latest_id,
            ))
            other_ids = [r['id'] for r in no_script_rows if r['id'] != latest_id]
            if other_ids:
                placeholders = ','.join('?' * len(other_ids))
                cursor.execute(f'DELETE FROM modeling_cache WHERE id IN ({placeholders})', other_ids)
            conn.commit()
            conn.close()
            return

    cursor.execute('''
        INSERT INTO modeling_cache (
            model_name, hardware, pd_mode, quantize, input_length, output_length,
            num_devices, p_cards, d_cards, priority, ttft_limit, tpot_limit,
            prefix_cache, dp_param,
            throughput, ttft, tpot, concurrency, tp, dp_result, pp, batch_size,
            candidates_json, vllm_param_config
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (
        model_name, hardware, pd_mode, quantize, input_length, output_length,
        num_devices, p_cards, d_cards, priority,
        float(ttft_limit) if ttft_limit else None,
        float(tpot_limit) if tpot_limit else None,
        prefix_cache, dp,
        throughput, ttft, tpot, concurrency, tp, dp_val, pp, batch_size,
        candidates_json, vllm_param_config,
    ))
    conn.commit()
    conn.close()


def save_script_to_cache(params, vllm_param_config, performance_data):
    if not vllm_param_config or not params:
        return False
    model_name = _model_short_name(params.get('model', '') or '')
    hardware_id = params.get('hardware', '')
    hardware = HARDWARE_ID_TO_DISPLAY.get(hardware_id, hardware_id)
    pd_mode = params.get('pdMode', '')
    is_disagg = pd_mode == 'PD分离'

    best = (performance_data or {}).get('best', {}) or {}
    throughput = best.get('throughput', 0) or 0
    ttft = best.get('ttft', 0) or 0
    tpot = best.get('tpot', 0) or 0
    concurrency = best.get('concurrency', 0) or 0
    tp = best.get('tp', 1) or 1
    dp_val = best.get('dp', 1) or 1
    pp = best.get('pp', 1) or 1
    batch_size = best.get('batch_size', 1) or 1

    conditions, values = _build_cache_match_conditions(params, is_disagg)
    conn = get_cache_connection()
    cursor = conn.cursor()
    if conditions:
        cursor.execute(
            'SELECT id, vllm_param_config, throughput, ttft, tpot, concurrency, '
            'tp, dp_result, pp, batch_size FROM modeling_cache WHERE '
            + ' AND '.join(conditions) + ' ORDER BY id ASC', values)
        rows = cursor.fetchall()
    else:
        rows = []

    if rows:
        no_script_rows = [r for r in rows if not r['vllm_param_config']]
        target = no_script_rows[-1] if no_script_rows else rows[-1]

        def _merge_perf(new_val, old_val, default):
            if new_val not in (None, 0, ''):
                return new_val
            if old_val not in (None, 0, ''):
                return old_val
            return default

        throughput = _merge_perf(throughput, target['throughput'], 0)
        ttft = _merge_perf(ttft, target['ttft'], 0)
        tpot = _merge_perf(tpot, target['tpot'], 0)
        concurrency = _merge_perf(concurrency, target['concurrency'], 0)
        tp = _merge_perf(tp, target['tp'], 1)
        dp_val = _merge_perf(dp_val, target['dp_result'], 1)
        pp = _merge_perf(pp, target['pp'], 1)
        batch_size = _merge_perf(batch_size, target['batch_size'], 1)

        cursor.execute('''
            UPDATE modeling_cache SET
                vllm_param_config = ?,
                throughput = ?, ttft = ?, tpot = ?, concurrency = ?,
                tp = ?, dp_result = ?, pp = ?, batch_size = ?
            WHERE id = ?
        ''', (vllm_param_config, throughput, ttft, tpot, concurrency, tp, dp_val, pp, batch_size, target['id']))
        other_ids = [r['id'] for r in no_script_rows if r['id'] != target['id']]
        if other_ids:
            placeholders = ','.join('?' * len(other_ids))
            cursor.execute(f'DELETE FROM modeling_cache WHERE id IN ({placeholders})', other_ids)
        conn.commit()
        conn.close()
        return True

    conn.close()
    save_to_cache(params, {'performance_data': performance_data or {}}, vllm_param_config, is_disagg=is_disagg)
    return True


# ============ 缓存库（PD分离） ============

def _next_power_of_2(n):
    if n <= 0:
        return 1
    p = 1
    while p < n:
        p *= 2
    return p


def _pd_split_scene(params):
    def _get_int(*keys):
        for k in keys:
            v = params.get(k)
            if v is not None and v != '':
                try:
                    return int(v)
                except (TypeError, ValueError):
                    pass
        return 0

    def _get_float(*keys):
        for k in keys:
            v = params.get(k)
            if v is not None and v != '':
                try:
                    return float(v)
                except (TypeError, ValueError):
                    pass
        return 0.0

    model_name = _model_query_key(params.get('model', '') or '')

    return {
        'model_name': model_name,
        'hardware': params.get('hardware', '') or '',
        'quantize': params.get('quantize', '') or 'W8A8_DYNAMIC',
        'input_length': _get_int('input_length', 'inputLen'),
        'output_length': _get_int('output_length', 'outputLen'),
        'estimated_cards': _next_power_of_2(_get_int('estimated_cards', 'estimatedCards')),
        'ttft_limit': _get_float('ttft_limit', 'ttftLimit'),
        'tpot_limit': _get_float('tpot_limit', 'tpotLimit'),
    }


def query_pd_split_cache(params):
    scene = _pd_split_scene(params)
    if not scene['model_name'] or not scene['input_length'] or not scene['output_length']:
        return None
    conn = get_cache_connection()
    cursor = conn.cursor()
    cursor.execute(
        f'SELECT * FROM pd_split_cache WHERE {_MODEL_SQL_NORM}=? AND hardware=? AND quantize=? '
        'AND input_length=? AND output_length=? AND estimated_cards=? AND ttft_limit=? AND tpot_limit=? '
        'ORDER BY id DESC LIMIT 1',
        (scene['model_name'], scene['hardware'], scene['quantize'],
         scene['input_length'], scene['output_length'], scene['estimated_cards'],
         scene['ttft_limit'], scene['tpot_limit']))
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None
    try:
        result = json.loads(row['result_json'])
    except (TypeError, ValueError):
        return None
    try:
        plans = json.loads(row['plans_json'] or '{}')
    except (TypeError, ValueError):
        plans = {}
    return {'result': result, 'plans': plans if isinstance(plans, dict) else {}}


def save_pd_split_cache(params, result):
    if not params or not result:
        return False
    scene = _pd_split_scene(params)
    if not scene['model_name'] or not scene['input_length'] or not scene['output_length']:
        return False
    conn = get_cache_connection()
    cursor = conn.cursor()
    cursor.execute(
        f'SELECT id FROM pd_split_cache WHERE {_MODEL_SQL_NORM}=? AND hardware=? AND quantize=? '
        'AND input_length=? AND output_length=? AND estimated_cards=? AND ttft_limit=? AND tpot_limit=? '
        'ORDER BY id DESC LIMIT 1',
        (scene['model_name'], scene['hardware'], scene['quantize'],
         scene['input_length'], scene['output_length'], scene['estimated_cards'],
         scene['ttft_limit'], scene['tpot_limit']))
    if cursor.fetchone():
        conn.close()
        return True
    cursor.execute(
        'INSERT INTO pd_split_cache (model_name, hardware, quantize, input_length, output_length, '
        'estimated_cards, ttft_limit, tpot_limit, result_json, plans_json) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (scene['model_name'], scene['hardware'], scene['quantize'],
         scene['input_length'], scene['output_length'], scene['estimated_cards'],
         scene['ttft_limit'], scene['tpot_limit'],
         json.dumps(result, ensure_ascii=False), '{}'))
    conn.commit()
    conn.close()
    return True


def update_pd_split_plan(params, plan_key, plan_updates):
    if not params or not plan_key or not plan_updates:
        return False
    scene = _pd_split_scene(params)
    if not scene['model_name'] or not scene['input_length'] or not scene['output_length']:
        return False
    conn = get_cache_connection()
    cursor = conn.cursor()
    cursor.execute(
        f'SELECT id, plans_json FROM pd_split_cache WHERE {_MODEL_SQL_NORM}=? AND hardware=? AND quantize=? '
        'AND input_length=? AND output_length=? AND estimated_cards=? AND ttft_limit=? AND tpot_limit=? '
        'ORDER BY id DESC LIMIT 1',
        (scene['model_name'], scene['hardware'], scene['quantize'],
         scene['input_length'], scene['output_length'], scene['estimated_cards'],
         scene['ttft_limit'], scene['tpot_limit']))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return False
    try:
        plans = json.loads(row['plans_json'] or '{}')
    except (TypeError, ValueError):
        plans = {}
    if not isinstance(plans, dict):
        plans = {}
    plans[plan_key] = dict(plans.get(plan_key) or {}, **plan_updates)
    cursor.execute('UPDATE pd_split_cache SET plans_json = ? WHERE id = ?',
                   (json.dumps(plans, ensure_ascii=False), row['id']))
    conn.commit()
    conn.close()
    return True
