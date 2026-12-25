# -*- coding: utf-8 -*-
"""寻优引擎：实测查询 → 缓存查询 → msmodeling 仿真（PD混部 / PD分离）。

移植自 solution-agent plateform/backend/app.py 的性能分析核心逻辑，
返回纯 dict（不再依赖 Flask jsonify），支持任务取消与超时。
"""

import os
import re
import subprocess
import sys
import time

from admin.modeling import store
from admin.modeling.config import (
    VALID_QUANTIZE_ACTIONS, VALID_QUANTIZE_ATTENTION_ACTIONS, PREFIX_CACHE_RATES,
    model_supports_mtp, forces_attention_quantize_disabled,
    resolve_model_id, resolve_msmodeling_path, MAX_PROBE_CARDS,
    DEFAULT_TTFT_FOR_DISAGG, DEFAULT_TPOT_FOR_DISAGG,
)
from admin.modeling.pd_estimator import estimate_min_total_cards

_ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')


class AnalysisCancelledError(Exception):
    """用户取消分析任务。"""


def _strip_ansi(text):
    return _ANSI_RE.sub('', text or '')


def _next_power_of_2(n):
    if n <= 0:
        return 1
    p = 1
    while p < n:
        p *= 2
    return p


# ============ 命令行构建 ============

def build_optimizer_command(params, for_prefill=False, for_decode=False, vllm_version='0.23.0'):
    """构建 msmodeling throughput_optimizer 命令行。"""
    model_id = resolve_model_id(params['model'])

    device = params.get('hardware', 'ATLAS_800_A2_280T_64G')
    quantize = params.get('quantize', 'W8A8_DYNAMIC')
    if quantize not in VALID_QUANTIZE_ACTIONS:
        quantize = 'W8A8_DYNAMIC'
    attention_quantize = str(
        params.get('quantize_attention_action')
        or params.get('quantizeAttentionAction')
        or 'DISABLED'
    ).strip().upper()
    if attention_quantize not in VALID_QUANTIZE_ATTENTION_ACTIONS:
        attention_quantize = 'DISABLED'
    if forces_attention_quantize_disabled(model_id):
        attention_quantize = 'DISABLED'
    remote_source = str(params.get('remote_source') or params.get('remoteSource') or 'modelscope').strip().lower()
    if remote_source not in ('huggingface', 'modelscope'):
        remote_source = 'modelscope'

    if for_prefill:
        num_devices = int(params.get('pCards', 8))
    elif for_decode:
        num_devices = int(params.get('dCards', 8))
    else:
        num_devices = int(params.get('numDevices', 8))

    prefix_cache_raw = params.get('prefixCache', 0)
    if prefix_cache_raw in ('是', '否', '', None):
        prefix_cache_rate = 0.5 if prefix_cache_raw == '是' else 0.0
    else:
        try:
            prefix_cache_rate = float(prefix_cache_raw)
        except (ValueError, TypeError):
            prefix_cache_rate = 0.0

    msm_python = os.environ.get('MSMODELING_PYTHON') or ''
    if not msm_python:
        venv_py = '/app/.venv/bin/python3'
        msm_python = venv_py if os.path.exists(venv_py) and os.access(venv_py, os.X_OK) else sys.executable
    cmd = [
        msm_python, '-m', 'cli.inference.throughput_optimizer',
        model_id,
        '--device', device,
        '--num-devices', str(num_devices),
        '--input-length', str(int(params['inputLen'])),
        '--output-length', str(int(params['outputLen'])),
        '--quantize-linear-action', quantize,
        '--quantize-attention-action', attention_quantize,
        '--remote-source', remote_source,
    ]

    tp_sizes = []
    tp = 1
    while tp <= num_devices:
        tp_sizes.append(tp)
        tp *= 2
    cmd.extend(['--tp-sizes', *map(str, tp_sizes)])

    dp = params.get('dp', '')
    if dp and int(dp) > 1:
        cmd.extend(['--moe-dp-sizes', str(int(dp))])

    priority = params.get('priority', '')
    disagg = params.get('pdMode') == 'PD分离'

    if disagg:
        cmd.append('--disagg')
        if for_prefill:
            ttft = params.get('ttft')
            cmd.extend(['--ttft-limit', str(int(float(ttft))) if ttft and float(ttft) > 0
                        else str(int(DEFAULT_TTFT_FOR_DISAGG))])
        elif for_decode:
            tpot = params.get('tpot')
            cmd.extend(['--tpot-limit', str(float(tpot)) if tpot and float(tpot) > 0
                        else str(DEFAULT_TPOT_FOR_DISAGG)])
    else:
        ttft = params.get('ttft')
        tpot = params.get('tpot')
        if ttft and float(ttft) > 0:
            cmd.extend(['--ttft-limit', str(int(float(ttft)))])
        if tpot and float(tpot) > 0:
            cmd.extend(['--tpot-limit', str(float(tpot))])

    if prefix_cache_rate > 0 and not for_decode:
        cmd.extend(['--prefix-cache-hit-rate', str(prefix_cache_rate)])

    if not for_prefill and model_supports_mtp(model_id):
        cmd.extend(['--speculative-method', 'mtp', '--num-speculative-tokens', '1', '2', '3'])

    cmd.extend(['--jobs', '8'])
    cmd.extend(['--log-level', 'error'])
    return cmd


# ============ 输出解析 ============

def _parse_parallel_str(parallel_str):
    """解析 msmodeling 表格中的 parallel 字段，返回 tp/dp/pp/ep/moe_tp/moe_dp/mtp。"""
    result = {'tp': 1, 'dp': 1, 'pp': 1, 'ep': 0, 'moe_tp': 0, 'moe_dp': 0, 'mtp': 0}
    if not parallel_str:
        return result
    s = str(parallel_str).upper()
    m = re.search(r'TP[=:]?(\d+)', s)
    if m:
        result['tp'] = int(m.group(1))
    m = re.search(r'DP[=:]?(\d+)', s)
    if m:
        result['dp'] = int(m.group(1))
    m = re.search(r'PP[=:]?(\d+)', s)
    if m:
        result['pp'] = int(m.group(1))
    m = re.search(r'EP[=:]?(\d+)', s)
    if m:
        result['ep'] = int(m.group(1))
    m = re.search(r'MOE[_-]?TP[=:]?(\d+)', s)
    if m:
        result['moe_tp'] = int(m.group(1))
    m = re.search(r'MOE[_-]?DP[=:]?(\d+)', s)
    if m:
        result['moe_dp'] = int(m.group(1))
    m = re.search(r'MTP[=:]?(\d+)', s)
    if m:
        result['mtp'] = int(m.group(1))
    return result


def _parse_optimizer_table_rows(clean_output):
    """按表头与边框列位置解析 optimizer 汇总表格，产出 (headers, cells)。

    parallel 等单元格本身可能包含 "|"（如 "TP=1 | PP=1 | DP=1"），
    因此按 prettytable 边框 "+" 的列位置切片，而不是按 "|" 切分。
    """
    headers = None
    seps = None
    for raw_line in clean_output.splitlines():
        line = raw_line.strip()
        if line.startswith('+') and line.endswith('+') and '---' in line:
            candidate = [i for i, ch in enumerate(line) if ch == '+']
            if len(candidate) >= 3:
                seps = candidate
            continue
        if not line.startswith('|') or not seps or len(seps) < 3:
            continue
        if len(line) > seps[-1]:
            cells = [line[seps[i] + 1:seps[i + 1]].strip() for i in range(len(seps) - 1)]
        else:
            cells = [c.strip() for c in line.strip('|').split('|')]
        if not cells:
            continue
        if cells[0] == 'Top' and any('Throughput' in c for c in cells):
            headers = cells
            continue
        if not headers or len(cells) != len(headers):
            continue
        if not re.fullmatch(r'\d+', cells[0] or ''):
            continue
        yield headers, cells


def parse_optimizer_output(output):
    result = {
        'throughput': 0, 'qps': 0, 'ttft': 0, 'tpot': 0, 'concurrency': 0,
        'bestTP': 1, 'bestPP': 1, 'bestDP': 1, 'bestEP': 0,
        'bestMOE_TP': 0, 'bestMOE_DP': 0, 'bestMTP': 0, 'bestBatch': 1,
        'model_weight_size_gb': None, 'kv_cache_size_gb': None,
        'model_activation_size_gb': None, 'device_memory_available_gb': None,
        'alternatives': [], 'raw_output': output,
    }
    clean_output = _strip_ansi(output)

    m = re.search(r'Best Throughput:\s*(\d+(?:\.\d+)?)\s*tokens?/s', clean_output, re.IGNORECASE)
    if m:
        result['throughput'] = float(m.group(1))

    def _memory_value(token):
        token = (token or '').strip()
        if not token or token == '-':
            return None
        try:
            return float(token)
        except ValueError:
            return None

    def _float_value(token, default=0.0):
        try:
            return float((token or '').strip())
        except (TypeError, ValueError):
            return default

    def _int_value(token, default=0):
        try:
            return int(float((token or '').strip()))
        except (TypeError, ValueError):
            return default

    best_found = False
    for headers, cells in _parse_optimizer_table_rows(clean_output):
        def _col(pred):
            for i, h in enumerate(headers):
                if pred(h):
                    return i
            return None

        idx_throughput = _col(lambda h: 'Throughput' in h)
        if idx_throughput is None:
            continue
        idx_ttft = _col(lambda h: h.upper().startswith('TTFT'))
        idx_tpot = _col(lambda h: h.upper().startswith('TPOT'))
        idx_qps = _col(lambda h: h.upper().startswith('QPS'))
        idx_concurrency = _col(lambda h: h.lower() == 'concurrency')
        idx_num_devices = _col(lambda h: h.lower() == 'num_devices')
        idx_parallel = _col(lambda h: h.lower() == 'parallel')
        idx_batch = _col(lambda h: h.lower() == 'batch_size')
        idx_memory = {
            'model_weight_size_gb': _col(lambda h: h == 'weight_GB'),
            'kv_cache_size_gb': _col(lambda h: h == 'kv_cache_GB'),
            'model_activation_size_gb': _col(lambda h: h == 'activation_GB'),
            'device_memory_available_gb': _col(lambda h: h == 'avail_GB'),
        }

        rank = _int_value(cells[0], 0)
        if rank <= 0:
            continue
        throughput = _float_value(cells[idx_throughput], 0.0)
        concurrency = _int_value(cells[idx_concurrency], 0) if idx_concurrency is not None else 0
        num_devices = _int_value(cells[idx_num_devices], 0) if idx_num_devices is not None else 0
        parallel_str = cells[idx_parallel] if idx_parallel is not None else ''
        batch_size = _int_value(cells[idx_batch], 1) if idx_batch is not None else 1
        memory = {
            key: _memory_value(cells[i]) if i is not None and i < len(cells) else None
            for key, i in idx_memory.items()
        }
        parallel = _parse_parallel_str(parallel_str)
        row_data = {
            'rank': rank, 'throughput': throughput,
            'qps': _float_value(cells[idx_qps], 0.0) if idx_qps is not None else 0.0,
            'ttft': _float_value(cells[idx_ttft], 0.0) if idx_ttft is not None else 0.0,
            'tpot': _float_value(cells[idx_tpot], 0.0) if idx_tpot is not None else 0.0,
            'concurrency': concurrency, 'num_devices': num_devices,
            'batch_size': batch_size, 'mtp': parallel.get('mtp', 0) or 0,
            **memory,
        }
        row_data.update(parallel)

        if rank == 1 and not best_found:
            best_found = True
            result['throughput'] = throughput
            result['concurrency'] = concurrency
            result['bestBatch'] = batch_size
            result['num_devices'] = num_devices
            result['qps'] = row_data['qps']
            result['ttft'] = row_data['ttft']
            result['tpot'] = row_data['tpot']
            result['bestTP'] = parallel.get('tp', 1)
            result['bestPP'] = parallel.get('pp', 1)
            result['bestDP'] = parallel.get('dp', 1)
            result['bestEP'] = parallel.get('ep', 0)
            result['bestMOE_TP'] = parallel.get('moe_tp', 0)
            result['bestMOE_DP'] = parallel.get('moe_dp', 0)
            result['bestMTP'] = parallel.get('mtp', 0) or 0
            result.update(memory)
        else:
            result['alternatives'].append(row_data)

    return result


def _run_cancellable_subprocess(cmd, cwd, env, timeout, cancel_check=None):
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    started = time.time()
    while True:
        if cancel_check and cancel_check():
            proc.kill()
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
            raise AnalysisCancelledError()
        try:
            stdout_text, stderr_text = proc.communicate(timeout=0.5)
            return proc, stdout_text, stderr_text
        except subprocess.TimeoutExpired:
            if time.time() - started > timeout:
                proc.kill()
                try:
                    proc.communicate(timeout=5)
                except Exception:
                    pass
                raise subprocess.TimeoutExpired(cmd, timeout)
            continue


def run_msmodeling_command(cmd, msmodeling_path, timeout=600, cancel_check=None):
    try:
        env = {**os.environ, 'PYTHONPATH': msmodeling_path}
        if not env.get('HF_ENDPOINT'):
            env['HF_ENDPOINT'] = 'https://hf-mirror.com'
        print(f"[msmodeling CMD] {' '.join(cmd)} (cwd={msmodeling_path})", flush=True)
        proc, stdout_text, stderr_text = _run_cancellable_subprocess(
            cmd, cwd=msmodeling_path, env=env, timeout=timeout, cancel_check=cancel_check
        )
        output = stdout_text + stderr_text
        if proc.returncode != 0:
            return (False, f'msmodeling 执行失败 (返回码: {proc.returncode})', output[:3000])
        parsed = parse_optimizer_output(output)
        if parsed.get('throughput', 0) == 0:
            failed_model = re.search(r"Failed to build model '([^']+)'", output)
            if failed_model:
                return (False, f'msmodeling 无法加载模型 {failed_model.group(1)}（远端模型不存在或无法访问，请检查模型名称与远程来源）', output[:3000])
            if 'NotExistError' in output or 'record not found' in output or '404' in output:
                return (False, 'msmodeling 无法从远端获取模型（404），请检查模型名称与远程来源', output[:3000])
            return (False, 'msmodeling 未能返回有效结果', output[:2000])
        best_plan = {
            'rank': 1,
            'throughput': parsed.get('throughput', 0),
            'qps': parsed.get('qps', 0),
            'ttft': parsed.get('ttft', 0),
            'tpot': parsed.get('tpot', 0),
            'concurrency': parsed.get('concurrency', 0),
            'num_devices': parsed.get('num_devices', 8),
            'tp': parsed.get('bestTP', 1),
            'pp': parsed.get('bestPP', 1),
            'dp': parsed.get('bestDP', 1),
            'ep': parsed.get('bestEP', 0),
            'moe_tp': parsed.get('bestMOE_TP', 0),
            'moe_dp': parsed.get('bestMOE_DP', 0),
            'mtp': parsed.get('bestMTP', 0),
            'batch_size': parsed.get('bestBatch', 1),
            'model_weight_size_gb': parsed.get('model_weight_size_gb'),
            'kv_cache_size_gb': parsed.get('kv_cache_size_gb'),
            'model_activation_size_gb': parsed.get('model_activation_size_gb'),
            'device_memory_available_gb': parsed.get('device_memory_available_gb'),
        }
        parsed['candidates'] = [best_plan] + parsed.get('alternatives', [])
        return (True, parsed, output[:5000])
    except AnalysisCancelledError:
        raise
    except subprocess.TimeoutExpired:
        return (False, 'msmodeling 执行超时（超过10分钟）', '')
    except FileNotFoundError as e:
        return (False, f'msmodeling 未正确安装: {e}', '')
    except Exception as e:
        return (False, f'msmodeling 执行异常: {e}', '')


# ============ 方案选择 ============

def extract_phase_strategies(phase_data, phase, input_length, output_length, ttft_limit, tpot_limit):
    strategies = []
    result = phase_data.get('result', {})
    for row in result.get('candidates', []):
        tp = row.get('tp', 0)
        if not tp or tp < 1:
            continue
        throughput = row.get('throughput', 0) or 0
        concurrency = row.get('concurrency', 0) or 0
        if phase == 'prefill':
            latency = row.get('ttft', 0) or 0
            qps = (row.get('qps', 0)
                   or (concurrency / latency * 1000 if latency > 0 else 0)
                   or (throughput / max(input_length, 1)))
            satisfied = not ttft_limit or latency <= ttft_limit
        else:
            latency = row.get('tpot', 0) or 0
            qps = (row.get('qps', 0)
                   or (concurrency / (latency * max(output_length - 1, 1)) * 1000 if latency > 0 else 0)
                   or (throughput / max(output_length, 1)))
            satisfied = not tpot_limit or latency <= tpot_limit
        if qps <= 0:
            continue
        strategies.append({
            'rank': row.get('rank', 1), 'tp': tp,
            'dp': row.get('dp', 1) or 1, 'pp': row.get('pp', 1) or 1,
            'ep': row.get('ep', 0) or 0, 'moe_tp': row.get('moe_tp', 0) or 0,
            'moe_dp': row.get('moe_dp', 0) or 0, 'mtp': row.get('mtp', 0) or 0,
            'qps': qps, 'throughput': throughput, 'concurrency': concurrency,
            'latency': latency, 'batch_size': row.get('batch_size', 1) or 1,
            'satisfied': satisfied,
            'model_weight_size_gb': row.get('model_weight_size_gb'),
            'kv_cache_size_gb': row.get('kv_cache_size_gb'),
            'model_activation_size_gb': row.get('model_activation_size_gb'),
            'device_memory_available_gb': row.get('device_memory_available_gb'),
        })
    strategies.sort(key=lambda s: s['rank'])
    return strategies


def calculate_violation_score(plan, ttft_limit, tpot_limit):
    score = 0.0
    if ttft_limit is not None:
        score += max(0, plan.get('ttft', 0) - ttft_limit) / ttft_limit
    if tpot_limit is not None:
        score += max(0, plan.get('tpot', 0) - tpot_limit) / tpot_limit
    return score


def calculate_composite_latency(plan, output_length):
    return plan.get('ttft', 0) + output_length * plan.get('tpot', 0)


def select_best_plan(candidates, priority, ttft_limit, tpot_limit, output_length):
    if not candidates:
        return {'selected_plan': None, 'reason': '无候选方案', 'warning': None}

    filtered = [
        p for p in candidates
        if (ttft_limit is None or p.get('ttft', 0) <= ttft_limit)
        and (tpot_limit is None or p.get('tpot', 0) <= tpot_limit)
    ]

    if filtered:
        warning = None
        if priority == '高吞吐':
            sorted_candidates = sorted(filtered, key=lambda x: x.get('concurrency', 0), reverse=True)
            reason = f'高吞吐模式下，选择满足约束的并发最大方案（并发={sorted_candidates[0].get("concurrency", 0)}）'
        else:
            if ttft_limit is not None and tpot_limit is not None:
                sorted_candidates = sorted(filtered, key=lambda x: calculate_composite_latency(x, output_length))
                best_composite = calculate_composite_latency(sorted_candidates[0], output_length)
                reason = f'低时延模式下（双约束），选择满足约束的综合时延最低方案（综合时延={best_composite:.1f}ms）'
            elif ttft_limit is not None:
                sorted_candidates = sorted(filtered, key=lambda x: x.get('ttft', 0))
                reason = f'低时延模式下（TTFT约束），选择满足约束的TTFT最低方案（TTFT={sorted_candidates[0].get("ttft", 0):.1f}ms）'
            else:
                sorted_candidates = sorted(filtered, key=lambda x: x.get('tpot', 0))
                reason = f'低时延模式下（TPOT约束），选择满足约束的TPOT最低方案（TPOT={sorted_candidates[0].get("tpot", 0):.1f}ms）'
    else:
        warning = '⚠ 未找到完全满足时延约束的方案，选择约束违反程度最小的方案'
        sorted_candidates = sorted(candidates, key=lambda x: calculate_violation_score(x, ttft_limit, tpot_limit))
        violation_score = calculate_violation_score(sorted_candidates[0], ttft_limit, tpot_limit)
        reason = f'{priority}模式下，无满足约束方案，选择违反程度最小的方案（违反程度={violation_score:.2f}）'

    selected_plan = sorted_candidates[0]
    result_plan = {
        'type': 'best' if selected_plan.get('rank') == 1 else 'alternative',
        'rank': selected_plan.get('rank', 1),
        'throughput': selected_plan.get('throughput', 0),
        'ttft': selected_plan.get('ttft', 0),
        'tpot': selected_plan.get('tpot', 0),
        'concurrency': selected_plan.get('concurrency', 0),
        'num_devices': selected_plan.get('num_devices', 8),
        'tp': selected_plan.get('tp', 1),
        'pp': selected_plan.get('pp', 1),
        'dp': selected_plan.get('dp', 1),
        'batch_size': selected_plan.get('batch_size', 1),
    }
    return {'selected_plan': result_plan, 'reason': reason, 'warning': warning}


def _parse_strategy_segment(segment):
    dp = tp = moe_ep = moe_tp = None
    for part in segment.split(';'):
        part = part.strip()
        if not part:
            continue
        upper = part.upper()
        m_tp = re.findall(r'TP(\d+)', upper)
        if 'MOE' in upper:
            m_ep = re.findall(r'EP(\d+)', upper)
            if m_ep:
                moe_ep = int(m_ep[0])
            if m_tp:
                moe_tp = int(m_tp[0])
        else:
            m_dp = re.findall(r'DP(\d+)', upper)
            if m_dp and (dp is None or 'MLA' in upper):
                dp = int(m_dp[0])
            if m_tp and (tp is None or 'MLA' in upper):
                tp = int(m_tp[0])
    if dp is None and moe_ep is not None:
        dp = moe_ep
    if tp is None and moe_tp is not None:
        tp = moe_tp
    return dp, tp, moe_ep, moe_tp


def _parse_parallel_strategy(strategy):
    result = {
        'tp': None, 'dp': None, 'moe_ep': None, 'moe_tp': None,
        'p_tp': None, 'p_dp': None, 'p_moe_ep': None, 'p_moe_tp': None,
        'd_tp': None, 'd_dp': None, 'd_moe_ep': None, 'd_moe_tp': None,
    }
    if not strategy:
        return result
    text = str(strategy)
    for a, b in (('：', ':'), ('；', ';'), ('，', ',')):
        text = text.replace(a, b)
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        head = ln[:2].upper()
        if head in ('P:', 'D:'):
            dp, tp, moe_ep, moe_tp = _parse_strategy_segment(ln[2:].strip())
            if head == 'P:':
                result['p_tp'], result['p_dp'] = tp, dp
                result['p_moe_ep'], result['p_moe_tp'] = moe_ep, moe_tp
            else:
                result['d_tp'], result['d_dp'] = tp, dp
                result['d_moe_ep'], result['d_moe_tp'] = moe_ep, moe_tp
        else:
            dp, tp, moe_ep, moe_tp = _parse_strategy_segment(ln)
            result['dp'], result['tp'] = dp, tp
            result['moe_ep'], result['moe_tp'] = moe_ep, moe_tp
    return result


def _load_cached_candidates(cache_result):
    try:
        return __import__('json').loads(cache_result.get('candidates_json') or '[]')
    except (TypeError, ValueError):
        return []


def _cached_best_mtp(cache_result):
    for c in _load_cached_candidates(cache_result):
        if int(c.get('rank') or 0) == 1:
            return int(c.get('mtp') or 0)
    return 0


def _normalize_params(params):
    params = dict(params or {})
    if params.get('model'):
        params['model'] = str(params['model']).strip()
    remote_source = str(params.get('remote_source') or params.get('remoteSource') or 'modelscope').strip().lower()
    params['remote_source'] = remote_source if remote_source in ('huggingface', 'modelscope') else 'modelscope'
    if not params.get('dp'):
        params['dp'] = '1'
    attention_quantize = str(
        params.get('quantize_attention_action')
        or params.get('quantizeAttentionAction')
        or 'DISABLED'
    ).strip().upper()
    if attention_quantize not in VALID_QUANTIZE_ATTENTION_ACTIONS:
        attention_quantize = 'DISABLED'
    if forces_attention_quantize_disabled(params.get('model')):
        attention_quantize = 'DISABLED'
    params['quantize_attention_action'] = attention_quantize
    if not params.get('prefixCache'):
        params['prefixCache'] = '0'
    if not params.get('streaming'):
        params['streaming'] = '否'
    return params


# ============ PD混部 分析 ============

def analyze_mixed(params, cancel_check=None, progress=None):
    def _p(msg):
        if progress:
            progress(msg)
    _p('校验参数')
    params = _normalize_params(params)
    pd_mode = params.get('pdMode', 'PD混部')
    vllm_version = params.get('vllmVersion') or '0.23.0'

    base_required = ['model', 'hardware', 'pdMode', 'quantize', 'inputLen', 'outputLen', 'priority']
    missing = [f for f in base_required if not params.get(f)]
    if not params.get('numDevices'):
        missing.append('卡数')
    if missing:
        return {'success': False, 'error': f'缺少必填参数: {", ".join(missing)}'}
    if params.get('quantize') not in VALID_QUANTIZE_ACTIONS:
        return {'success': False, 'error': f'不支持的量化类型: {params.get("quantize")}'}

    user_config = {
        'model': params['model'],
        'hardware': params['hardware'],
        'pd_mode': pd_mode,
        'quantize': params['quantize'],
        'quantize_attention_action': params['quantize_attention_action'],
        'input_length': int(params['inputLen']),
        'output_length': int(params['outputLen']),
        'prefix_cache': params.get('prefixCache', '0'),
        'streaming': params.get('streaming', '否'),
        'priority': params.get('priority', ''),
        'vllm_version': vllm_version,
        'ttft_limit': float(params['ttft']) if params.get('ttft') else None,
        'tpot_limit': float(params['tpot']) if params.get('tpot') else None,
        'num_devices': int(params.get('numDevices', 8)),
        'remote_source': params.get('remote_source', 'modelscope'),
    }

    def _resp(source, candidates, best, deploy_script='', record_id=None, reason='', warning=None, extra=None):
        resp = {
            'success': True,
            'mode': 'pd_mixed',
            'source': source,
            'user_config': user_config,
            'candidates': candidates,
            'best': best,
            'selected_reason': reason,
            'constraint_warning': warning,
            'performance': {
                'throughput': best.get('throughput', 0),
                'ttft': best.get('ttft', 0),
                'tpot': best.get('tpot', 0),
                'concurrency': best.get('concurrency', 0),
                'tp': best.get('tp', 1),
                'dp': best.get('dp', 1),
                'pp': best.get('pp', 1),
                'moe_tp': best.get('moe_tp', 0),
                'moe_ep': best.get('moe_ep', 0),
                'mtp': best.get('mtp', 0),
                'batch_size': best.get('batch_size', 1),
            },
            'deploy_script': deploy_script or '',
        }
        if record_id is not None:
            resp['record_id'] = record_id
        if extra:
            resp.update(extra)
        return resp

    attention_quantize = params['quantize_attention_action']
    # 1. 实测库（实测数据未记录 KV Cache 量化，非 DISABLED 时跳过）
    _p('查询实测数据库')
    if vllm_version != '0.30.0' and attention_quantize == 'DISABLED':
        db_result = store.query_database(params)
        if db_result:
            parsed = _parse_parallel_strategy(db_result.get('parallel_strategy', ''))
            throughput = db_result.get('output_tps', 0) or db_result.get('single_card_output_tps', 0)
            ttft = db_result.get('ttft_avg', 0) or 0
            tpot = db_result.get('tpot_avg', 0) or 0
            concurrency = db_result.get('max_concurrency', 0) or db_result.get('system_concurrency', 0) or 0
            best = {
                'rank': 1,
                'throughput': throughput,
                'ttft': ttft,
                'tpot': tpot,
                'concurrency': concurrency,
                'tp': parsed.get('tp'),
                'dp': parsed.get('dp'),
                'pp': 1,
                'moe_tp': parsed.get('moe_tp'),
                'moe_ep': parsed.get('moe_ep'),
                'mtp': 0,
                'batch_size': concurrency,
                'num_devices': user_config['num_devices'],
                'parallel_strategy': db_result.get('parallel_strategy', '') or '',
                'source': 'measured',
            }
            return _resp('measured', [best], best,
                         deploy_script=db_result.get('deploy_script', '') or '',
                         record_id=db_result.get('id'),
                         reason='命中实测数据库记录（实测优先，跳过仿真寻优）')

    # 2. 缓存库
    _p('查询寻优缓存')
    cache_result = (None if (vllm_version == '0.30.0' or attention_quantize != 'DISABLED')
                    else store.query_cache_database(params))
    if cache_result:
        ttft_limit = user_config['ttft_limit']
        tpot_limit = user_config['tpot_limit']
        actual_ttft = cache_result.get('ttft', 0) or 0
        actual_tpot = cache_result.get('tpot', 0) or 0
        meets = ((ttft_limit is None or actual_ttft <= ttft_limit)
                 and (tpot_limit is None or actual_tpot <= tpot_limit))
        if meets:
            cached_candidates = _load_cached_candidates(cache_result)
            best = {
                'rank': 1,
                'throughput': cache_result.get('throughput', 0),
                'ttft': actual_ttft,
                'tpot': actual_tpot,
                'concurrency': cache_result.get('concurrency', 0),
                'tp': cache_result.get('tp', 1),
                'dp': cache_result.get('dp_result', 1),
                'pp': cache_result.get('pp', 1),
                'moe_tp': 0, 'moe_ep': 0,
                'mtp': _cached_best_mtp(cache_result),
                'batch_size': cache_result.get('batch_size', 1),
                'num_devices': user_config['num_devices'],
                'source': 'cache',
            }
            if not cached_candidates:
                cached_candidates = [best]
            return _resp('cache', cached_candidates, best,
                         deploy_script=cache_result.get('vllm_param_config', '') or '',
                         reason='命中寻优缓存（未重新执行 msmodeling 搜索）')

    # 3. msmodeling 仿真
    msmodeling_path = resolve_msmodeling_path()
    if not os.path.exists(msmodeling_path):
        return {'success': False, 'error': 'msmodeling 未安装，无法进行性能仿真'}

    _p('调用 msmodeling 仿真寻优（约 5-15 分钟）')
    cmd = build_optimizer_command(params)
    ok, result, raw = run_msmodeling_command(cmd, msmodeling_path, cancel_check=cancel_check)
    if not ok:
        return {'success': False, 'error': result, 'raw_output': raw}

    candidates = result.get('candidates', [])
    selection = select_best_plan(
        candidates, params.get('priority', '高吞吐'),
        user_config['ttft_limit'], user_config['tpot_limit'], user_config['output_length']
    )
    selected = selection.get('selected_plan') or (candidates[0] if candidates else {})
    best = dict(selected)
    best['source'] = 'simulation'
    if 'parallel_strategy' not in best:
        best['parallel_strategy'] = (
            f"TP{best.get('tp', 1)}+DP{best.get('dp', 1)}"
            + (f" + EP{best.get('ep', 0)}" if best.get('ep') else '')
        )

    if attention_quantize == 'DISABLED':
        try:
            store.save_to_cache(
                params,
                {'performance_data': {'best': best, 'candidates': candidates}},
                vllm_param_config='', is_disagg=False,
            )
        except Exception as e:
            print(f"[modeling] 保存缓存失败: {e}", flush=True)

    return _resp('simulation', candidates, best,
                 reason=selection.get('reason', ''),
                 warning=selection.get('warning'),
                 extra={'raw_output': raw})


def analyze_pd_split(params, cancel_check=None, progress=None):
    """PD分离两阶段搜索（瓶颈驱动）：实测库 → 缓存 → msmodeling → Pareto 过滤。"""
    def _p(msg):
        if progress:
            progress(msg)
    _p('校验参数与预估卡数')
    required_fields = ['model', 'hardware', 'input_length', 'output_length']
    for field in required_fields:
        if field in ('input_length', 'output_length'):
            if params.get(field) is None and params.get('inputLen' if field == 'input_length' else 'outputLen') is None:
                return {'success': False, 'error': f'缺少必填参数: {field}'}
        elif not params.get(field):
            return {'success': False, 'error': f'缺少必填参数: {field}'}

    input_length = int(params.get('input_length', params.get('inputLen')) or 0)
    output_length = int(params.get('output_length', params.get('outputLen')) or 0)
    ttft_limit = float(params.get('ttft_limit') or params.get('ttft') or DEFAULT_TTFT_FOR_DISAGG)
    tpot_limit = float(params.get('tpot_limit') or params.get('tpot') or DEFAULT_TPOT_FOR_DISAGG)
    model_name = str(params.get('model') or '').strip()
    model_id = resolve_model_id(model_name)
    device = params['hardware']
    quantize = params.get('quantize', 'W8A8_DYNAMIC')
    attention_quantize = str(
        params.get('quantize_attention_action')
        or params.get('quantizeAttentionAction')
        or 'DISABLED'
    ).strip().upper()
    if attention_quantize not in VALID_QUANTIZE_ATTENTION_ACTIONS:
        attention_quantize = 'DISABLED'
    if forces_attention_quantize_disabled(model_name) or forces_attention_quantize_disabled(model_id):
        attention_quantize = 'DISABLED'
    vllm_version = params.get('vllmVersion') or '0.23.0'
    remote_source = str(params.get('remote_source') or params.get('remoteSource') or 'modelscope').strip().lower()
    if remote_source not in ('huggingface', 'modelscope'):
        remote_source = 'modelscope'

    estimated_cards = params.get('estimated_cards') or params.get('estimatedCards')
    if not estimated_cards:
        est = estimate_min_total_cards(model_id, device, input_length, output_length, quantize)
        estimated_cards = est.get('estimated_cards', 16)
    estimated_cards = _next_power_of_2(int(estimated_cards))

    max_per_instance = 0
    try:
        max_per_instance = int(params.get('max_cards_per_instance') or 0)
    except (TypeError, ValueError):
        max_per_instance = 0
    if max_per_instance > 0:
        max_per_instance = max(max_per_instance, estimated_cards)

    norm_params = {
        'model': model_name, 'hardware': device, 'quantize': quantize,
        'quantize_attention_action': attention_quantize,
        'input_length': input_length, 'output_length': output_length,
        'estimated_cards': estimated_cards, 'ttft_limit': ttft_limit, 'tpot_limit': tpot_limit,
        'inputLen': input_length, 'outputLen': output_length,
        'ttft': ttft_limit, 'tpot': tpot_limit,
        'pdMode': 'PD分离', 'priority': '高吞吐',
        'vllmVersion': vllm_version, 'remote_source': remote_source,
    }

    user_config = {
        'model': model_name, 'hardware': device, 'pd_mode': 'PD分离',
        'quantize': quantize, 'quantize_attention_action': attention_quantize,
        'input_length': input_length, 'output_length': output_length,
        'estimated_cards': estimated_cards, 'ttft_limit': ttft_limit, 'tpot_limit': tpot_limit,
        'vllm_version': vllm_version,
        'priority': params.get('priority') or '高吞吐',
        'prefix_cache': params.get('prefixCache', '0'),
        'remote_source': remote_source,
    }

    def _attach_meta(resp, source):
        resp['mode'] = 'pd_split'
        resp['source'] = source
        resp['user_config'] = user_config
        return resp

    # 1. 实测数据（实测数据未记录 KV Cache 量化，非 DISABLED 时跳过）
    _p('查询实测数据库')
    if vllm_version != '0.30.0' and attention_quantize == 'DISABLED':
        try:
            db_plans = store.query_pd_split_perf_plans({
                'model': model_name, 'hardware': device, 'quantize': quantize,
                'inputLen': input_length, 'outputLen': output_length,
                'ttft': ttft_limit, 'tpot': tpot_limit,
            })
            if db_plans:
                for p in db_plans:
                    if p.get('p_tp') and p.get('p_dp') and p.get('d_tp') and p.get('d_dp'):
                        continue
                    ps = _parse_parallel_strategy(p.get('strategy') or '')
                    p['p_tp'] = p.get('p_tp') or ps.get('p_tp')
                    p['p_dp'] = p.get('p_dp') or ps.get('p_dp')
                    p['d_tp'] = p.get('d_tp') or ps.get('d_tp')
                    p['d_dp'] = p.get('d_dp') or ps.get('d_dp')
                if max_per_instance > 0:
                    db_plans = [p for p in db_plans
                                if p.get('p_cards', 0) <= max_per_instance
                                and p.get('d_cards', 0) <= max_per_instance]
                if db_plans:
                    return _attach_meta({
                        'success': True,
                        'plans': db_plans,
                        'message': f'命中实测数据库 PD 分离方案 {len(db_plans)} 条（实测优先）',
                    }, 'measured')
        except Exception as e:
            print(f"[modeling pd-split] 实测库查询失败: {e}", flush=True)

    # 2. 缓存
    _p('查询寻优缓存')
    cached = None
    if vllm_version != '0.30.0' and attention_quantize == 'DISABLED':
        try:
            cached = store.query_pd_split_cache(norm_params)
        except Exception as e:
            print(f"[modeling pd-split] 缓存查询失败: {e}", flush=True)
    if cached:
        response = dict(cached['result'])
        if max_per_instance > 0:
            cands = [c for c in (response.get('candidates') or [])
                     if (c.get('config') or {}).get('p_cards', 0) <= max_per_instance
                     and (c.get('config') or {}).get('d_cards', 0) <= max_per_instance]
            if cands:
                response['candidates'] = cands
                if response.get('recommended_plans'):
                    filtered_plans = {
                        name: p for name, p in response['recommended_plans'].items()
                        if isinstance(p, dict)
                        and (p.get('config') or {}).get('p_cards', 0) <= max_per_instance
                        and (p.get('config') or {}).get('d_cards', 0) <= max_per_instance
                    }
                    if filtered_plans:
                        response['recommended_plans'] = filtered_plans
            else:
                cached = None
        if cached and response.get('candidates'):
            response['success'] = True
            response['source'] = 'cache'
            response['plans'] = cached['plans']
            return _attach_meta(response, 'cache')

    # 3. msmodeling 两阶段搜索
    msmodeling_path = resolve_msmodeling_path()
    if not os.path.exists(msmodeling_path):
        return {'success': False, 'error': 'msmodeling 未安装，无法进行性能仿真'}

    _p(f'调用 msmodeling 两阶段搜索（预估 {estimated_cards} 卡，约 15-30 分钟）')
    if estimated_cards <= 8:
        step = 2
    elif estimated_cards <= 16:
        step = 4
    elif estimated_cards <= 32:
        step = 8
    else:
        step = 16

    prefill_results = {}
    prefill_failures = {}
    decode_results = {}
    decode_failures = {}

    prefill_params = {
        'model': model_name, 'hardware': device,
        'pCards': estimated_cards, 'inputLen': input_length, 'outputLen': output_length,
        'quantize': quantize, 'quantize_attention_action': attention_quantize,
        'pdMode': 'PD分离', 'ttft': ttft_limit, 'priority': '高吞吐',
        'remote_source': remote_source,
    }
    decode_params = {
        'model': model_name, 'hardware': device,
        'dCards': estimated_cards, 'inputLen': input_length, 'outputLen': output_length,
        'quantize': quantize, 'quantize_attention_action': attention_quantize,
        'pdMode': 'PD分离', 'tpot': tpot_limit, 'priority': '高吞吐',
        'remote_source': remote_source,
    }

    def _probe_prefill(p_cards):
        probe_params = dict(prefill_params)
        probe_params['pCards'] = p_cards
        p_ok, p_res, p_raw = run_msmodeling_command(
            build_optimizer_command(probe_params, for_prefill=True), msmodeling_path,
            timeout=600, cancel_check=cancel_check)
        if p_ok:
            actual_ttft = p_res.get('ttft', 0)
            ttft_ok = ttft_limit <= 0 or actual_ttft <= ttft_limit
            prefill_results[p_cards] = {
                'result': p_res, 'raw': p_raw, 'ttft_satisfied': ttft_ok,
                'qps': p_res.get('qps', 0), 'throughput': p_res.get('throughput', 0),
                'concurrency': p_res.get('concurrency', 0), 'ttft': actual_ttft,
            }
            return True
        probe_r = dict(probe_params)
        probe_r['ttft'] = None
        p_ok2, p_res2, p_raw2 = run_msmodeling_command(
            build_optimizer_command(probe_r, for_prefill=True), msmodeling_path,
            timeout=600, cancel_check=cancel_check)
        if p_ok2:
            actual_ttft = p_res2.get('ttft', 0)
            p_res2['constraint_relaxed'] = True
            prefill_results[p_cards] = {
                'result': p_res2, 'raw': p_raw2, 'ttft_satisfied': False,
                'qps': p_res2.get('qps', 0), 'throughput': p_res2.get('throughput', 0),
                'concurrency': p_res2.get('concurrency', 0), 'ttft': actual_ttft,
            }
            return True
        prefill_failures[p_cards] = p_res if isinstance(p_res, str) else '模型无法在此卡数下运行'
        return False

    def _probe_decode(d_cards):
        probe_params = dict(decode_params)
        probe_params['dCards'] = d_cards
        d_ok, d_res, d_raw = run_msmodeling_command(
            build_optimizer_command(probe_params, for_decode=True), msmodeling_path,
            timeout=600, cancel_check=cancel_check)
        if d_ok:
            actual_tpot = d_res.get('tpot', 0)
            tpot_ok = tpot_limit <= 0 or actual_tpot <= tpot_limit
            decode_results[d_cards] = {
                'result': d_res, 'raw': d_raw, 'tpot_satisfied': tpot_ok,
                'qps': d_res.get('qps', 0), 'throughput': d_res.get('throughput', 0),
                'concurrency': d_res.get('concurrency', 0), 'tpot': actual_tpot,
            }
            return True
        probe_r = dict(probe_params)
        probe_r['tpot'] = None
        d_ok2, d_res2, d_raw2 = run_msmodeling_command(
            build_optimizer_command(probe_r, for_decode=True), msmodeling_path,
            timeout=600, cancel_check=cancel_check)
        if d_ok2:
            actual_tpot = d_res2.get('tpot', 0)
            d_res2['constraint_relaxed'] = True
            decode_results[d_cards] = {
                'result': d_res2, 'raw': d_raw2, 'tpot_satisfied': False,
                'qps': d_res2.get('qps', 0), 'throughput': d_res2.get('throughput', 0),
                'concurrency': d_res2.get('concurrency', 0), 'tpot': actual_tpot,
            }
            return True
        decode_failures[d_cards] = d_res if isinstance(d_res, str) else '模型无法在此卡数下运行'
        return False

    def _prefill_qps(p_cards):
        if p_cards not in prefill_results:
            return 0
        p_data = prefill_results[p_cards]
        p_thr = p_data.get('throughput', 0) or p_data['result'].get('throughput', 0)
        return (p_data.get('qps', 0)
                or (p_data['result'].get('concurrency', 0) / p_data['result'].get('ttft', 1) * 1000
                    if p_data['result'].get('ttft', 0) > 0 else 0)
                or (p_thr / max(input_length, 1)))

    def _decode_qps(d_cards):
        if d_cards not in decode_results:
            return 0
        d_data = decode_results[d_cards]
        d_thr = d_data.get('throughput', 0) or d_data['result'].get('throughput', 0)
        return (d_data.get('qps', 0)
                or (d_data['result'].get('concurrency', 0)
                    / (d_data['result'].get('tpot', 1) * max(output_length - 1, 1)) * 1000
                    if d_data['result'].get('tpot', 0) > 0 else 0)
                or (d_thr / max(output_length, 1)))

    _p('Step 1/4 双端快速探测')
    p_cards_probe = estimated_cards
    d_cards_probe = estimated_cards
    _probe_prefill(p_cards_probe)
    _probe_decode(d_cards_probe)

    p_qps_base = _prefill_qps(p_cards_probe)
    d_qps_base = _decode_qps(d_cards_probe)

    original_estimated_cards = estimated_cards
    escalated = False
    while p_qps_base <= 0 and d_qps_base <= 0 and p_cards_probe < MAX_PROBE_CARDS:
        next_cards = p_cards_probe * 2
        p_cards_probe = next_cards
        d_cards_probe = next_cards
        escalated = True
        _probe_prefill(p_cards_probe)
        _probe_decode(d_cards_probe)
        p_qps_base = _prefill_qps(p_cards_probe)
        d_qps_base = _decode_qps(d_cards_probe)

    if p_qps_base <= 0 and d_qps_base <= 0:
        return {
            'success': False,
            'error': (f'基准探测失败：预估{estimated_cards}卡（已尝试升卡至{MAX_PROBE_CARDS}卡）下 P 和 D 均无法运行。'
                      '可能模型不支持或所需卡数超过上限。'),
            'details': {
                'p_failures': [f"P{k}卡: {str(v)[:60]}" for k, v in sorted(prefill_failures.items())][:8],
                'd_failures': [f"D{k}卡: {str(v)[:60]}" for k, v in sorted(decode_failures.items())][:8],
            },
        }

    if escalated:
        estimated_cards = p_cards_probe

    _p('Step 2/4 瓶颈识别')
    bottleneck = 'balanced'
    bottleneck_ratio = 1.0
    if p_qps_base > 0 and d_qps_base > 0:
        bottleneck_ratio = d_qps_base / p_qps_base
        if bottleneck_ratio < 0.7:
            bottleneck = 'decode'
        elif bottleneck_ratio > 1.4:
            bottleneck = 'prefill'

    def _power_of_2_candidates(low, high):
        candidates = []
        p = 1
        while p <= high:
            if p >= low:
                candidates.append(p)
            p *= 2
        return candidates

    p_low = max(1, estimated_cards)
    p_high = max_per_instance if max_per_instance > 0 else MAX_PROBE_CARDS
    p_card_candidates = set(_power_of_2_candidates(p_low, p_high))
    p_card_candidates.add(estimated_cards)
    p_card_candidates -= set(prefill_results.keys()) | set(prefill_failures.keys())
    p_card_candidates = sorted(p_card_candidates)

    d_low = max(1, estimated_cards)
    d_high = max_per_instance if max_per_instance > 0 else MAX_PROBE_CARDS
    d_card_candidates = set(_power_of_2_candidates(d_low, d_high))
    d_card_candidates.add(estimated_cards)
    d_card_candidates -= set(decode_results.keys()) | set(decode_failures.keys())
    d_card_candidates = sorted(d_card_candidates)

    p_priority, p_optional, d_priority, d_optional = [], [], [], []
    for c in p_card_candidates:
        if bottleneck in ('prefill', 'balanced') and c > estimated_cards:
            p_priority.append(c)
        elif bottleneck == 'decode' and c < estimated_cards:
            p_priority.append(c)
        else:
            p_optional.append(c)
    for c in d_card_candidates:
        if bottleneck in ('decode', 'balanced') and c > estimated_cards:
            d_priority.append(c)
        elif bottleneck == 'prefill' and c < estimated_cards:
            d_priority.append(c)
        else:
            d_optional.append(c)

    p_to_test = (p_priority + p_optional)[:6]
    d_to_test = (d_priority + d_optional)[:6]
    for must_have in [min(p_card_candidates) if p_card_candidates else None, estimated_cards]:
        if (must_have and must_have not in p_to_test
                and must_have not in prefill_failures and must_have not in prefill_results):
            p_to_test.insert(0, must_have)
    for must_have in [min(d_card_candidates) if d_card_candidates else None, estimated_cards]:
        if (must_have and must_have not in d_to_test
                and must_have not in decode_failures and must_have not in decode_results):
            d_to_test.insert(0, must_have)

    for p_cards in sorted(p_to_test):
        p_params = dict(prefill_params)
        p_params['pCards'] = p_cards
        p_ok, p_res, p_raw = run_msmodeling_command(
            build_optimizer_command(p_params, for_prefill=True), msmodeling_path,
            timeout=600, cancel_check=cancel_check)
        if p_ok:
            actual_ttft = p_res.get('ttft', 0)
            prefill_results[p_cards] = {
                'result': p_res, 'raw': p_raw,
                'ttft_satisfied': ttft_limit <= 0 or actual_ttft <= ttft_limit,
                'qps': p_res.get('qps', 0), 'throughput': p_res.get('throughput', 0),
                'concurrency': p_res.get('concurrency', 0), 'ttft': actual_ttft,
            }
        else:
            p_r = dict(p_params)
            p_r['ttft'] = None
            p_ok2, p_res2, p_raw2 = run_msmodeling_command(
                build_optimizer_command(p_r, for_prefill=True), msmodeling_path,
                timeout=600, cancel_check=cancel_check)
            if p_ok2:
                p_res2['constraint_relaxed'] = True
                prefill_results[p_cards] = {
                    'result': p_res2, 'raw': p_raw2, 'ttft_satisfied': False,
                    'qps': p_res2.get('qps', 0), 'throughput': p_res2.get('throughput', 0),
                    'concurrency': p_res2.get('concurrency', 0),
                    'ttft': p_res2.get('ttft', 0),
                }
            else:
                prefill_failures[p_cards] = p_res if isinstance(p_res, str) else '模型无法在此卡数下运行'

    for d_cards in sorted(d_to_test):
        d_params = dict(decode_params)
        d_params['dCards'] = d_cards
        d_ok, d_res, d_raw = run_msmodeling_command(
            build_optimizer_command(d_params, for_decode=True), msmodeling_path,
            timeout=600, cancel_check=cancel_check)
        if d_ok:
            actual_tpot = d_res.get('tpot', 0)
            decode_results[d_cards] = {
                'result': d_res, 'raw': d_raw,
                'tpot_satisfied': tpot_limit <= 0 or actual_tpot <= tpot_limit,
                'qps': d_res.get('qps', 0), 'throughput': d_res.get('throughput', 0),
                'concurrency': d_res.get('concurrency', 0), 'tpot': actual_tpot,
            }
        else:
            d_r = dict(d_params)
            d_r['tpot'] = None
            d_ok2, d_res2, d_raw2 = run_msmodeling_command(
                build_optimizer_command(d_r, for_decode=True), msmodeling_path,
                timeout=600, cancel_check=cancel_check)
            if d_ok2:
                d_res2['constraint_relaxed'] = True
                decode_results[d_cards] = {
                    'result': d_res2, 'raw': d_raw2, 'tpot_satisfied': False,
                    'qps': d_res2.get('qps', 0), 'throughput': d_res2.get('throughput', 0),
                    'concurrency': d_res2.get('concurrency', 0),
                    'tpot': d_res2.get('tpot', 0),
                }
            else:
                decode_failures[d_cards] = d_res if isinstance(d_res, str) else '模型无法在此卡数下运行'

    if not prefill_results and not decode_results:
        return {
            'success': False,
            'error': '无法找到有效配置: 所有 P/D 卡数均测试失败',
            'details': {
                'p_failures': [f"P{k}卡: {str(v)[:60]}" for k, v in prefill_failures.items()][:5],
                'd_failures': [f"D{k}卡: {str(v)[:60]}" for k, v in decode_failures.items()][:5],
            },
        }
    if not prefill_results:
        return {
            'success': False,
            'error': '无法找到有效配置: Prefill 所有卡数均测试失败',
            'details': {
                'p_failures': [f"P{k}卡: {str(v)[:60]}" for k, v in prefill_failures.items()][:5],
                'decode_ok': len(decode_results) > 0,
            },
        }
    if not decode_results:
        return {
            'success': False,
            'error': '无法找到有效配置: Decode 所有卡数均测试失败',
            'details': {
                'd_failures': [f"D{k}卡: {str(v)[:60]}" for k, v in decode_failures.items()][:5],
                'prefill_ok': len(prefill_results) > 0,
            },
        }

    _p('Step 4/4 实例缩放与 Pareto 过滤')
    search_summary = {
        'estimated_cards': estimated_cards,
        'bottleneck': bottleneck,
        'bottleneck_ratio': round(bottleneck_ratio, 2),
        'p_qps_base': round(p_qps_base, 2),
        'd_qps_base': round(d_qps_base, 2),
        'p_candidates_tested': sorted(prefill_results.keys()),
        'd_candidates_tested': sorted(decode_results.keys()),
        'prefill_search_results': [
            {
                'cards': k, 'ttft': v['ttft'], 'qps': v['qps'],
                'throughput': v['throughput'], 'concurrency': v['concurrency'],
                'ttft_satisfied': v['ttft_satisfied'],
                'tp': v['result'].get('bestTP', 1), 'dp': v['result'].get('bestDP', 1),
                'ep': v['result'].get('bestEP', 0),
                'strategies': extract_phase_strategies(v, 'prefill', input_length, output_length, ttft_limit, tpot_limit),
            }
            for k, v in sorted(prefill_results.items())
        ],
        'prefill_failures': {str(k): str(v) for k, v in prefill_failures.items()},
        'decode_search_results': [
            {
                'cards': k, 'tpot': v['tpot'], 'qps': v['qps'],
                'throughput': v['throughput'], 'concurrency': v['concurrency'],
                'tpot_satisfied': v['tpot_satisfied'],
                'tp': v['result'].get('bestTP', 1), 'dp': v['result'].get('bestDP', 1),
                'ep': v['result'].get('bestEP', 0),
                'mtp': v['result'].get('bestMTP', 0),
                'strategies': extract_phase_strategies(v, 'decode', input_length, output_length, ttft_limit, tpot_limit),
            }
            for k, v in sorted(decode_results.items())
        ],
        'decode_failures': {str(k): str(v) for k, v in decode_failures.items()},
    }

    _p('Step 3/4 卡数探索与策略配对')
    all_results = []
    _skipped_pairs = []
    PD_RATIO_TIERS = [
        (10, 1), (5, 1), (3, 1), (2, 1), (3, 2),
        (1, 1), (2, 3), (1, 2), (1, 3), (1, 5), (1, 10),
    ]
    PD_RATIO_BOUNDS = [0.15, 0.25, 0.4, 0.6, 0.8, 1.25, 10 / 6, 2.5, 4.0, 10 / 1.5]

    def _pd_ratio_tier(p_q, d_q):
        ratio = p_q / d_q if d_q > 0 else float('inf')
        idx = len(PD_RATIO_BOUNDS)
        for i, upper in enumerate(PD_RATIO_BOUNDS):
            if ratio < upper:
                idx = i
                break
        return idx, ratio

    for p_cards, p_data in sorted(prefill_results.items()):
        p_strats = extract_phase_strategies(p_data, 'prefill', input_length, output_length, ttft_limit, tpot_limit)
        for d_cards, d_data in sorted(decode_results.items()):
            d_strats = extract_phase_strategies(d_data, 'decode', input_length, output_length, ttft_limit, tpot_limit)
            feasible_pairs = [
                (ps, ds) for ps in p_strats for ds in d_strats
                if ps['tp'] % ds['tp'] == 0
            ]
            if not feasible_pairs:
                _skipped_pairs.append((p_cards, d_cards, 'TP约束不满足（P端TP需为D端TP整数倍）'))
                continue

            p_strat, d_strat = max(
                feasible_pairs,
                key=lambda pair: (min(pair[0]['qps'], pair[1]['qps']), -pair[1]['rank'], -pair[0]['rank'])
            )

            p_result = dict(p_data['result'])
            p_result.update({
                'bestTP': p_strat['tp'], 'bestDP': p_strat['dp'], 'bestPP': p_strat['pp'],
                'bestEP': p_strat['ep'], 'bestMOE_TP': p_strat['moe_tp'], 'bestMOE_DP': p_strat['moe_dp'],
                'bestMTP': p_strat.get('mtp', 0), 'bestBatch': p_strat['batch_size'],
                'qps': p_strat['qps'], 'throughput': p_strat['throughput'],
                'ttft': p_strat['latency'], 'concurrency': p_strat['concurrency'],
                'model_weight_size_gb': p_strat.get('model_weight_size_gb'),
                'kv_cache_size_gb': p_strat.get('kv_cache_size_gb'),
                'model_activation_size_gb': p_strat.get('model_activation_size_gb'),
                'device_memory_available_gb': p_strat.get('device_memory_available_gb'),
            })
            d_result = dict(d_data['result'])
            d_result.update({
                'bestTP': d_strat['tp'], 'bestDP': d_strat['dp'], 'bestPP': d_strat['pp'],
                'bestEP': d_strat['ep'], 'bestMOE_TP': d_strat['moe_tp'], 'bestMOE_DP': d_strat['moe_dp'],
                'bestMTP': d_strat.get('mtp', 0), 'bestBatch': d_strat['batch_size'],
                'qps': d_strat['qps'], 'throughput': d_strat['throughput'],
                'tpot': d_strat['latency'], 'concurrency': d_strat['concurrency'],
                'model_weight_size_gb': d_strat.get('model_weight_size_gb'),
                'kv_cache_size_gb': d_strat.get('kv_cache_size_gb'),
                'model_activation_size_gb': d_strat.get('model_activation_size_gb'),
                'device_memory_available_gb': d_strat.get('device_memory_available_gb'),
            })

            p_ttft = p_strat['latency']
            d_tpot = d_strat['latency']
            p_qps = p_strat['qps']
            d_qps = d_strat['qps']
            ttft_satisfied = p_strat['satisfied']
            tpot_satisfied = d_strat['satisfied']

            if p_qps <= 0 or d_qps <= 0:
                _skipped_pairs.append((p_cards, d_cards, f'p_qps={p_qps:.4f}, d_qps={d_qps:.4f}'))
                continue

            strategy_meta = {
                'p': {'rank': p_strat['rank'], 'tp': p_strat['tp'], 'dp': p_strat['dp'], 'is_best': p_strat['rank'] == 1},
                'd': {'rank': d_strat['rank'], 'tp': d_strat['tp'], 'dp': d_strat['dp'], 'is_best': d_strat['rank'] == 1},
            }

            main_idx, _inst_ratio = _pd_ratio_tier(p_qps, d_qps)
            configs_to_try = []
            seen_inst_pairs = set()
            for tier_idx in (main_idx - 1, main_idx, main_idx + 1):
                if tier_idx < 0 or tier_idx >= len(PD_RATIO_TIERS):
                    continue
                p_inst, d_inst = PD_RATIO_TIERS[tier_idx]
                if (p_inst, d_inst) in seen_inst_pairs:
                    continue
                seen_inst_pairs.add((p_inst, d_inst))
                configs_to_try.append({
                    'p_cards': p_cards, 'd_cards': d_cards,
                    'p_instances': p_inst, 'd_instances': d_inst,
                })

            for cfg in configs_to_try:
                total_p_qps = p_qps * cfg['p_instances']
                total_d_qps = d_qps * cfg['d_instances']
                balanced_qps = min(total_p_qps, total_d_qps)
                combined_throughput = balanced_qps * output_length
                pd_ratio = total_d_qps / total_p_qps if total_p_qps > 0 else 0
                imbalance = abs(total_p_qps - total_d_qps) / max(total_p_qps, total_d_qps, 1)
                bottleneck_label = 'balanced' if imbalance < 0.1 else (
                    'prefill' if total_p_qps < total_d_qps else 'decode')

                warnings = []
                suggestions = []
                if not ttft_satisfied:
                    warnings.append(f'TTFT={p_ttft:.1f}ms 超出约束{ttft_limit}ms')
                if not tpot_satisfied:
                    warnings.append(f'TPOT={d_tpot:.1f}ms 超出约束{tpot_limit}ms')
                if bottleneck_label == 'prefill':
                    suggestions.append(f'P端瓶颈（增P实例可提升）')
                elif bottleneck_label == 'decode':
                    suggestions.append(f'D端瓶颈（增D实例可提升）')
                else:
                    suggestions.append(f'P/D均衡 (QPS≈{total_p_qps:.2f})')

                total_cards = cfg['p_cards'] * cfg['p_instances'] + cfg['d_cards'] * cfg['d_instances']
                all_results.append({
                    'config': cfg,
                    'prefill': p_result,
                    'decode': d_result,
                    'strategy_meta': strategy_meta,
                    'combined_throughput': combined_throughput,
                    'p_qps': p_qps, 'd_qps': d_qps,
                    'total_p_qps': total_p_qps, 'total_d_qps': total_d_qps,
                    'balanced_qps': balanced_qps,
                    'pd_ratio': pd_ratio,
                    'bottleneck': bottleneck_label,
                    'total_cards': total_cards,
                    'is_minimal': False,
                    'warnings': warnings,
                    'suggestions': suggestions,
                    'constraints_satisfied': ttft_satisfied and tpot_satisfied,
                })

    if not all_results:
        return {'success': False, 'error': '所有 P/D 卡数组合均无法生成有效配置'}

    min_cards_result_before_filter = min(all_results, key=lambda x: x['total_cards'])

    seen = {}
    for r in all_results:
        key = (r['config']['p_cards'], r['config']['d_cards'],
               r['config']['p_instances'], r['config']['d_instances'])
        if key not in seen or r['balanced_qps'] > seen[key]['balanced_qps']:
            seen[key] = r
    all_results = list(seen.values())

    _p_strat_usage = {}
    _d_strat_usage = {}
    for r in all_results:
        sm = r.get('strategy_meta') or {}
        if sm.get('p'):
            _p_strat_usage.setdefault(r['config']['p_cards'], set()).add(
                (sm['p']['tp'], sm['p']['dp'], sm['p']['rank']))
        if sm.get('d'):
            _d_strat_usage.setdefault(r['config']['d_cards'], set()).add(
                (sm['d']['tp'], sm['d']['dp'], sm['d']['rank']))

    def _fill_pairing_info(rows, usage):
        for row in rows:
            cards = row['cards']
            used = usage.get(cards)
            row['tp_pairable'] = bool(used)
            if not used:
                continue
            row['best_strategy_pairable'] = any(rank == 1 for _, _, rank in used)
            strats = sorted(used, key=lambda x: x[2])
            row['used_strategies'] = [f'TP={tp}|DP={dp}' for tp, dp, _ in strats]

    _fill_pairing_info(search_summary['prefill_search_results'], _p_strat_usage)
    _fill_pairing_info(search_summary['decode_search_results'], _d_strat_usage)

    for r in all_results:
        ttft_ms = r['prefill'].get('ttft', 0) or 0
        tpot_ms = r['decode'].get('tpot', 0) or 0
        residence_s = (ttft_ms + tpot_ms * max(output_length - 1, 1)) / 1000.0
        r['system_concurrency'] = round(r['balanced_qps'] * residence_s, 1)

    def _pareto_filter(results, max_count=25, must_include=None):
        if len(results) <= max_count:
            return results
        n = len(results)
        dominated_count = [0] * n
        dominates_list = [[] for _ in range(n)]
        for i in range(n):
            ri_cards = results[i]['total_cards']
            ri_throughput = results[i]['combined_throughput']
            ri_efficiency = ri_throughput / ri_cards if ri_cards > 0 else 0
            ri_satisfied = results[i].get('constraints_satisfied', True)
            for j in range(i + 1, n):
                rj_cards = results[j]['total_cards']
                rj_throughput = results[j]['combined_throughput']
                rj_efficiency = rj_throughput / rj_cards if rj_cards > 0 else 0
                rj_satisfied = results[j].get('constraints_satisfied', True)
                if ri_satisfied and not rj_satisfied:
                    dominated_count[j] += 1
                    dominates_list[i].append(j)
                    continue
                if rj_satisfied and not ri_satisfied:
                    dominated_count[i] += 1
                    dominates_list[j].append(i)
                    continue
                i_dom = (ri_cards <= rj_cards and ri_throughput >= rj_throughput
                         and ri_efficiency >= rj_efficiency
                         and (ri_cards < rj_cards or ri_throughput > rj_throughput or ri_efficiency > rj_efficiency))
                j_dom = (rj_cards <= ri_cards and rj_throughput >= ri_throughput
                         and rj_efficiency >= ri_efficiency
                         and (rj_cards < ri_cards or rj_throughput > ri_throughput or rj_efficiency > ri_efficiency))
                if i_dom:
                    dominated_count[j] += 1
                    dominates_list[i].append(j)
                elif j_dom:
                    dominated_count[i] += 1
                    dominates_list[j].append(i)

        front_indices = []
        remaining = set(range(n))
        temp_dominated = list(dominated_count)
        while remaining and len(front_indices) < max_count:
            current_front = [i for i in remaining if temp_dominated[i] == 0]
            if not current_front:
                break
            front_indices.extend(current_front)
            remaining -= set(current_front)
            for i in current_front:
                for j in dominates_list[i]:
                    if j in remaining:
                        temp_dominated[j] -= 1

        satisfied_for_ce = [r for r in results if r.get('constraints_satisfied', True)]
        pool = satisfied_for_ce or results
        ce_idx = results.index(max(pool, key=lambda x: (
            x['combined_throughput'] / x['total_cards'] if x['total_cards'] > 0 else 0,
            -x['total_cards'])))
        mc_idx = results.index(min(results, key=lambda x: x['total_cards']))
        special = set(front_indices)
        special.add(ce_idx)
        special.add(mc_idx)
        if must_include is not None:
            try:
                special.add(results.index(must_include))
            except ValueError:
                pass

        selected_indices = list(special)
        must_idx = None
        if must_include is not None:
            try:
                must_idx = results.index(must_include)
            except ValueError:
                pass
        if len(selected_indices) > max_count:
            def _score(idx):
                r = results[idx]
                bonus = 1000 if r.get('constraints_satisfied', True) else 0
                eff = r['combined_throughput'] / r['total_cards'] if r['total_cards'] > 0 else 0
                return bonus + eff
            selected_indices.sort(key=_score, reverse=True)
            selected_indices = selected_indices[:max_count]
            if must_idx is not None and must_idx not in selected_indices:
                selected_indices.append(must_idx)

        return [results[i] for i in sorted(selected_indices, key=lambda idx: (
            -results[idx].get('constraints_satisfied', True),
            results[idx]['total_cards'],
            -results[idx]['combined_throughput']))]

    all_results = _pareto_filter(all_results, max_count=25, must_include=min_cards_result_before_filter)

    satisfied_results = [r for r in all_results if r['constraints_satisfied']]
    if satisfied_results:
        best_result = max(satisfied_results, key=lambda x: x['balanced_qps'])
    else:
        best_result = max(all_results, key=lambda x: x['balanced_qps'])
    min_cards_result = min(all_results, key=lambda x: x['total_cards'])

    def _build_perf_detail(phase_result):
        return {
            'throughput': phase_result.get('throughput', 0),
            'qps': phase_result.get('qps', 0),
            'ttft': phase_result.get('ttft', 0),
            'tpot': phase_result.get('tpot', 0),
            'concurrency': phase_result.get('concurrency', 0),
            'tp': phase_result.get('bestTP', 1),
            'pp': phase_result.get('bestPP', 1),
            'dp': phase_result.get('bestDP', 1),
            'ep': phase_result.get('bestEP', 0),
            'moe_tp': phase_result.get('bestMOE_TP', 0),
            'moe_dp': phase_result.get('bestMOE_DP', 0),
            'mtp': phase_result.get('bestMTP', 0),
            'batch_size': phase_result.get('bestBatch', 1),
            'model_weight_size_gb': phase_result.get('model_weight_size_gb'),
            'kv_cache_size_gb': phase_result.get('kv_cache_size_gb'),
            'model_activation_size_gb': phase_result.get('model_activation_size_gb'),
            'device_memory_available_gb': phase_result.get('device_memory_available_gb'),
            'alternatives': phase_result.get('alternatives', []),
        }

    def _build_candidate(r, plan_type=''):
        return {
            'config': r['config'],
            'throughput': r['combined_throughput'],
            'balanced_qps': r['balanced_qps'],
            'pd_ratio': r['pd_ratio'],
            'bottleneck': r['bottleneck'],
            'p_qps': r['p_qps'], 'd_qps': r['d_qps'],
            'total_p_qps': r['total_p_qps'], 'total_d_qps': r['total_d_qps'],
            'total_cards': r['total_cards'],
            'cost_efficiency': round(r['balanced_qps'] / r['total_cards'], 4) if r['total_cards'] > 0 else 0,
            'is_minimal': r.get('is_minimal', False),
            'ttft': r['prefill'].get('ttft', 0),
            'tpot': r['decode'].get('tpot', 0),
            'system_concurrency': r.get('system_concurrency', 0),
            'constraints_satisfied': r.get('constraints_satisfied', True),
            'warnings': r.get('warnings', []),
            'suggestions': r.get('suggestions', []),
            'plan_type': plan_type,
            'strategy_meta': r.get('strategy_meta'),
            'prefill': _build_perf_detail(r['prefill']),
            'decode': _build_perf_detail(r['decode']),
        }

    min_plan = _build_candidate(min_cards_result, 'min_cards')

    def _ce_key(x):
        eff = x['combined_throughput'] / x['total_cards'] if x['total_cards'] > 0 else 0
        return (eff, -x['total_cards'])

    if satisfied_results:
        cost_efficiency_result = max(satisfied_results, key=_ce_key)
    else:
        cost_efficiency_result = max(all_results, key=_ce_key)
    cost_efficiency_plan = _build_candidate(cost_efficiency_result, 'best_cost_efficiency')

    plan_types = {}
    for p in [min_plan, cost_efficiency_plan]:
        key = (p['config']['p_cards'], p['config']['d_cards'],
               p['config']['p_instances'], p['config']['d_instances'])
        plan_types.setdefault(key, []).append(p['plan_type'])
    for p in [min_plan, cost_efficiency_plan]:
        key = (p['config']['p_cards'], p['config']['d_cards'],
               p['config']['p_instances'], p['config']['d_instances'])
        if len(plan_types[key]) > 1:
            p['plan_type'] = '+'.join(plan_types[key])

    display_result = cost_efficiency_result
    suggestions = []
    min_throughput = min_cards_result['combined_throughput']
    ce_throughput = cost_efficiency_result['combined_throughput']
    ce_per_card = ce_throughput / cost_efficiency_result['total_cards'] if cost_efficiency_result['total_cards'] > 0 else 0
    min_per_card = min_throughput / min_cards_result['total_cards'] if min_cards_result['total_cards'] > 0 else 0
    if min_plan['total_cards'] == cost_efficiency_plan['total_cards'] and min_plan['config'] == cost_efficiency_plan['config']:
        suggestions.append(f'✅ 最小卡数与性价比方案一致: {min_plan["total_cards"]}卡, 吞吐={min_throughput:.0f} tok/s')
    else:
        min_label = f'🟢 最小卡数: {min_plan["total_cards"]}卡, 吞吐={min_throughput:.0f} tok/s, 单卡={min_per_card:.1f} tok/s'
        if not min_cards_result.get('constraints_satisfied', True):
            min_label += ' ⚠️不满足时延约束'
        suggestions.append(min_label)
        suggestions.append(f'🥇 性价比最优(推荐): {cost_efficiency_plan["total_cards"]}卡, 吞吐={ce_throughput:.0f} tok/s, 单卡={ce_per_card:.1f} tok/s')
        if cost_efficiency_plan['total_cards'] > min_plan['total_cards']:
            extra = cost_efficiency_plan['total_cards'] - min_plan['total_cards']
            gain = ce_throughput - min_throughput
            suggestions.append(f'💡 性价比方案多用{extra}卡，吞吐提升{gain:.0f} tok/s（+{gain / max(min_throughput, 1) * 100:.1f}%），单卡效率更高')

    response = {
        'success': True,
        'search_summary': search_summary,
        'best_config': display_result['config'],
        'performance': {
            'throughput': display_result['combined_throughput'],
            'balanced_qps': display_result['balanced_qps'],
            'pd_ratio': display_result['pd_ratio'],
            'bottleneck': display_result['bottleneck'],
            'p_qps': display_result['p_qps'],
            'd_qps': display_result['d_qps'],
            'total_p_qps': display_result['total_p_qps'],
            'total_d_qps': display_result['total_d_qps'],
            'ttft': display_result['prefill'].get('ttft', 0),
            'tpot': display_result['decode'].get('tpot', 0),
            'qps': display_result['balanced_qps'],
            'concurrency': display_result['prefill'].get('concurrency', 0),
            'system_concurrency': display_result.get('system_concurrency', 0),
            'cost_efficiency': round(display_result['combined_throughput'] / display_result['total_cards'], 2)
            if display_result['total_cards'] > 0 else 0,
            'throughput_per_card': round(display_result['combined_throughput'] / display_result['total_cards'], 2)
            if display_result['total_cards'] > 0 else 0,
        },
        'prefill': _build_perf_detail(display_result['prefill']),
        'decode': _build_perf_detail(display_result['decode']),
        'strategy_meta': display_result.get('strategy_meta'),
        'warnings': display_result.get('warnings', []),
        'suggestions': suggestions,
        'constraints_satisfied': display_result.get('constraints_satisfied', True),
        'is_minimal_config': (min_cards_result == cost_efficiency_result),
        'recommended_plans': {
            'best_cost_efficiency': cost_efficiency_plan,
            'min_cards': min_plan,
        },
        'candidates': [
            _build_candidate(r)
            for r in sorted(all_results, key=lambda x: (
                -x['constraints_satisfied'],
                -(x['combined_throughput'] / x['total_cards'] if x['total_cards'] > 0 else 0),
                x['total_cards']))
        ],
    }

    if attention_quantize == 'DISABLED':
        try:
            store.save_pd_split_cache(norm_params, response)
        except Exception as e:
            print(f"[modeling pd-split] 缓存写入失败: {e}", flush=True)

    return _attach_meta(response, 'simulation')
