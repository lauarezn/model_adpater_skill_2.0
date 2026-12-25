# -*- coding: utf-8 -*-
"""将场景化分析结果转换为 msmodeling throughput_optimizer 结果格式。

msmodeling 结果 envelope 关键字段：
- mode: aggregation / pd_ratio / disagg_prefill / disagg_decode
- input_config
- source: measured / cache / simulation
- best_config
- sweep_rows
- cross_hardware
- pd_ratio_rows / disagg_prefill / disagg_decode / pd_pairs

场景化原有字段（best/candidates/plans/recommended_plans/search_summary 等）
继续保留，便于方案选择、部署脚本生成及向后兼容。
"""


def _first(value, default=None):
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    return default if value is None else value


def _to_int(value, default=0):
    value = _first(value)
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _to_float(value, default=None):
    value = _first(value)
    if value is None or value == '':
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _parallel_str(tp, dp, pp=1, ep=0):
    parts = [f'TP{_to_int(tp, 1) or 1}', f'DP{_to_int(dp, 1) or 1}']
    pp_v = _to_int(pp, 1)
    if pp_v > 1:
        parts.append(f'PP{pp_v}')
    ep_v = _to_int(ep, 0)
    if ep_v > 0:
        parts.append(f'EP{ep_v}')
    return ' '.join(parts)


def _model_config(params, result):
    uc = result.get('user_config') or {}
    return {
        'model_id': str(uc.get('model') or params.get('model') or '').strip(),
        'hardware': str(uc.get('hardware') or params.get('hardware') or '').strip(),
        'input_length': _to_int(
            uc.get('input_length') or uc.get('inputLen')
            or params.get('inputLen') or params.get('input_length'), 0),
        'output_length': _to_int(
            uc.get('output_length') or uc.get('outputLen')
            or params.get('outputLen') or params.get('output_length'), 0),
        'prefix_cache_hit_rate': str(
            uc.get('prefix_cache') if uc.get('prefix_cache') is not None
            else (params.get('prefixCache') if params.get('prefixCache') is not None else '0')),
        'quantize_linear_action': str(
            uc.get('quantize') or params.get('quantize') or 'W8A8_DYNAMIC'),
        'quantize_attention_action': (
            uc.get('quantize_attention_action')
            or uc.get('quantizeAttentionAction')
            or params.get('quantize_attention_action')
            or params.get('quantizeAttentionAction')
            or 'DISABLED'
        ),
        'priority': uc.get('priority') or params.get('priority') or '高吞吐',
        'vllm_version': uc.get('vllm_version') or params.get('vllmVersion') or '0.23.0',
        'remote_source': uc.get('remote_source') or params.get('remote_source') or 'modelscope',
        'num_devices': _to_int(
            uc.get('num_devices') or uc.get('numDevices')
            or params.get('numDevices') or params.get('num_devices'), 0),
        'ttft_limit': _to_float(
            uc.get('ttft_limit') if uc.get('ttft_limit') is not None else params.get('ttft')),
        'tpot_limit': _to_float(
            uc.get('tpot_limit') if uc.get('tpot_limit') is not None else params.get('tpot')),
        'estimated_cards': uc.get('estimated_cards') or params.get('estimated_cards'),
    }


def _input_config(base):
    return {
        'model-id': base['model_id'],
        'device': base['hardware'],
        'input-length': base['input_length'],
        'output-length': base['output_length'],
        'prefix-cache-hit-rate': base['prefix_cache_hit_rate'],
        'quantize-linear-action': base['quantize_linear_action'],
        'quantize-attention-action': base['quantize_attention_action'],
        'num-devices': base['num_devices'],
        'ttft-limit': base['ttft_limit'],
        'tpot-limit': base['tpot_limit'],
        'priority': base['priority'],
        'vllm-version': base['vllm_version'],
        'remote-source': base['remote_source'],
    }


def _display_fields(base):
    return {
        'model_id': base['model_id'],
        'device': base['hardware'],
        'input_length': base['input_length'],
        'output_length': base['output_length'],
        'prefix_cache_hit_rate': base['prefix_cache_hit_rate'],
        'quantize_linear_action': base['quantize_linear_action'],
        'quantize_attention_action': base['quantize_attention_action'],
    }


def _agg_row(plan, rank, base, source_default):
    """把场景化候选方案转换为 msmodeling aggregation sweep row。"""
    plan = plan or {}
    throughput = _to_float(plan.get('throughput'), 0.0) or 0.0
    output_len = base['output_length'] or 1
    input_len = base['input_length'] or 1
    qps = _to_float(plan.get('qps'))
    if not qps and throughput:
        qps = throughput / output_len
    concurrency = _to_int(plan.get('concurrency') or plan.get('max_concurrency'), 0)
    num_devices = _to_int(
        plan.get('num_devices') or plan.get('total_cards') or base['num_devices'], 1) or 1
    tp = _to_int(plan.get('tp') or plan.get('bestTP'), 1) or 1
    dp = _to_int(plan.get('dp') or plan.get('bestDP'), 1) or 1
    pp = _to_int(plan.get('pp') or plan.get('bestPP'), 1) or 1
    ep = _to_int(plan.get('ep') or plan.get('bestEP') or plan.get('moe_ep'), 0)
    batch_size = _to_int(plan.get('batch_size') or plan.get('bestBatch') or concurrency, 1) or 1
    parallel = plan.get('parallel_strategy') or plan.get('parallel') or _parallel_str(tp, dp, pp, ep)
    ttft = _to_float(plan.get('ttft') if plan.get('ttft') is not None else plan.get('ttft_ms'), 0.0) or 0.0
    tpot = _to_float(plan.get('tpot') if plan.get('tpot') is not None else plan.get('tpot_ms'), 0.0) or 0.0
    input_tps = qps * input_len if qps else None
    row = {
        **_display_fields(base),
        'rank': rank,
        'source': plan.get('source') or source_default or 'simulation',
        'parallel': parallel,
        'concurrency': concurrency,
        'throughput_token_s': throughput,
        'qps': qps,
        'ttft_ms': ttft,
        'tpot_ms': tpot,
        'input_throughput_token_s': input_tps,
        'e2e_throughput_token_s': (throughput + input_tps) if input_tps is not None else None,
        'per_card_input_throughput_token_s': (input_tps / num_devices) if input_tps and num_devices else None,
        'per_card_output_throughput_token_s': (throughput / num_devices) if throughput and num_devices else None,
        'num_devices': num_devices,
        'batch_size': batch_size,
        'model_weight_size_gb': plan.get('model_weight_size_gb'),
        'kv_cache_size_gb': plan.get('kv_cache_size_gb'),
        'model_activation_size_gb': plan.get('model_activation_size_gb'),
        'device_memory_available_gb': plan.get('device_memory_available_gb'),
        'scenario_plan': dict(plan),
    }
    return row


def _pd_row_from_candidate(cand, rank, base, source_default):
    cand = cand or {}
    cfg = cand.get('config') or {}
    pre = cand.get('prefill') or {}
    dec = cand.get('decode') or {}
    p_cards = _to_int(cfg.get('p_cards'), 0)
    d_cards = _to_int(cfg.get('d_cards'), 0)
    p_inst = _to_int(cfg.get('p_instances'), 1) or 1
    d_inst = _to_int(cfg.get('d_instances'), 1) or 1
    balanced_qps = _to_float(cand.get('balanced_qps'))
    throughput = _to_float(cand.get('throughput'))
    if throughput is None and balanced_qps is not None:
        throughput = balanced_qps * (base['output_length'] or 1)
    ttft = _to_float(cand.get('ttft'))
    if ttft is None:
        ttft = _to_float(pre.get('ttft'), 0.0)
    tpot = _to_float(cand.get('tpot'))
    if tpot is None:
        tpot = _to_float(dec.get('tpot'), 0.0)
    parallel_p = _parallel_str(pre.get('tp'), pre.get('dp'), pre.get('pp'), pre.get('ep'))
    parallel_d = _parallel_str(dec.get('tp'), dec.get('dp'), dec.get('pp'), dec.get('ep'))
    row = {
        **_display_fields(base),
        'rank': rank,
        'source': cand.get('source') or source_default or 'simulation',
        'pd_ratio': _to_float(cand.get('pd_ratio')),
        'balanced_qps': balanced_qps,
        'p_qps': _to_float(cand.get('p_qps')),
        'd_qps': _to_float(cand.get('d_qps')),
        'ttft_ms': ttft,
        'tpot_ms': tpot,
        'parallel_p': parallel_p,
        'parallel_d': parallel_d,
        'p_devices_per_instance': p_cards,
        'd_devices_per_instance': d_cards,
        'p_batch_size': _to_int(pre.get('batch_size'), 0) or None,
        'd_batch_size': _to_int(dec.get('batch_size'), 0) or None,
        'p_concurrency': _to_int(pre.get('concurrency'), 0) or None,
        'd_concurrency': _to_int(dec.get('concurrency'), 0) or None,
        'p_instances': p_inst,
        'd_instances': d_inst,
        'p_cards': p_cards,
        'd_cards': d_cards,
        'p_cards_total': p_cards * p_inst,
        'd_cards_total': d_cards * d_inst,
        'total_cards': cand.get('total_cards') or (p_cards * p_inst + d_cards * d_inst),
        'throughput_token_s': throughput,
        'bottleneck': cand.get('bottleneck'),
        'constraints_satisfied': cand.get('constraints_satisfied'),
        'cost_efficiency': cand.get('cost_efficiency'),
        'warnings': cand.get('warnings') or [],
        'suggestions': cand.get('suggestions') or [],
        'scenario_plan': dict(cand),
    }
    return row


def _pd_row_from_measured(plan, rank, base, source_default):
    plan = plan or {}
    p_cards = _to_int(plan.get('p_cards'), 0)
    d_cards = _to_int(plan.get('d_cards'), 0)
    throughput = _to_float(plan.get('throughput'), 0.0) or 0.0
    output_len = base['output_length'] or 1
    balanced_qps = throughput / output_len if throughput else None
    ttft = _to_float(plan.get('ttft'), 0.0) or 0.0
    tpot = _to_float(plan.get('tpot'), 0.0) or 0.0
    p_tp = plan.get('p_tp')
    p_dp = plan.get('p_dp')
    d_tp = plan.get('d_tp')
    d_dp = plan.get('d_dp')
    scenario_plan = {
        'rank': rank,
        'config': {
            'p_cards': p_cards,
            'd_cards': d_cards,
            'p_instances': 1,
            'd_instances': 1,
        },
        'total_cards': plan.get('total_cards') or (p_cards + d_cards),
        'throughput': throughput,
        'ttft': ttft,
        'tpot': tpot,
        'concurrency': plan.get('concurrency'),
        'p_tp': p_tp,
        'p_dp': p_dp,
        'd_tp': d_tp,
        'd_dp': d_dp,
        'deploy_script': plan.get('deploy_script') or '',
        'prefill': {
            'p_cards': p_cards, 'instances': 1,
            'tp': p_tp, 'dp': p_dp,
        },
        'decode': {
            'd_cards': d_cards, 'instances': 1,
            'tp': d_tp, 'dp': d_dp,
        },
    }
    row = {
        **_display_fields(base),
        'rank': rank,
        'source': source_default or 'measured',
        'pd_ratio': None,
        'balanced_qps': balanced_qps,
        'p_qps': None,
        'd_qps': None,
        'ttft_ms': ttft,
        'tpot_ms': tpot,
        'parallel_p': _parallel_str(p_tp, p_dp) if (p_tp or p_dp) else '-',
        'parallel_d': _parallel_str(d_tp, d_dp) if (d_tp or d_dp) else '-',
        'p_devices_per_instance': p_cards,
        'd_devices_per_instance': d_cards,
        'p_batch_size': None,
        'd_batch_size': None,
        'p_concurrency': plan.get('concurrency'),
        'd_concurrency': plan.get('concurrency'),
        'p_instances': 1,
        'd_instances': 1,
        'p_cards': p_cards,
        'd_cards': d_cards,
        'p_cards_total': p_cards,
        'd_cards_total': d_cards,
        'total_cards': plan.get('total_cards') or (p_cards + d_cards),
        'throughput_token_s': throughput,
        'bottleneck': None,
        'constraints_satisfied': plan.get('latency_satisfied'),
        'deploy_script': plan.get('deploy_script') or '',
        'scenario_plan': scenario_plan,
    }
    return row


def _cross_row(base, source, best_row):
    row = {
        'device': base['hardware'],
        'source': source,
        'throughput_token_s': best_row.get('throughput_token_s'),
        'qps': best_row.get('qps'),
        'balanced_qps': best_row.get('balanced_qps'),
        'ttft_ms': best_row.get('ttft_ms'),
        'tpot_ms': best_row.get('tpot_ms'),
        'parallel': best_row.get('parallel')
        or (f"P: {best_row.get('parallel_p') or '-'} | D: {best_row.get('parallel_d') or '-'}"
            if best_row.get('parallel_p') or best_row.get('parallel_d') else '-'),
        'concurrency': best_row.get('concurrency') or best_row.get('p_concurrency'),
    }
    return row


def _format_mixed(result, params):
    base = _model_config(params, result)
    source = result.get('source') or 'simulation'
    best_old = result.get('best') or {}
    candidates = list(result.get('candidates') or [])
    if not candidates and best_old:
        candidates = [best_old]
    if best_old and candidates:
        def _key(p):
            return (
                _to_float((p or {}).get('throughput'), 0),
                _to_float((p or {}).get('ttft'), 0),
                _to_float((p or {}).get('tpot'), 0),
                _to_int((p or {}).get('tp'), 0),
                _to_int((p or {}).get('dp'), 0),
            )
        best_key = _key(best_old)
        for idx, c in enumerate(candidates):
            if _key(c) == best_key:
                if idx != 0:
                    candidates.insert(0, candidates.pop(idx))
                break
    rows = [_agg_row(c, idx + 1, base, source) for idx, c in enumerate(candidates)]
    best_row = rows[0] if rows else {}
    best_config = dict(best_row)
    best_config.pop('rank', None)
    if not best_config and best_old:
        best_config = _agg_row(best_old, 1, base, source)
        best_config.pop('rank', None)
    envelope = {
        'mode': 'aggregation',
        'input_config': _input_config(base),
        'source': source,
        'best_config': best_config,
        'sweep_rows': rows,
        'cross_hardware': [_cross_row(base, source, best_row)] if best_row else [],
        'disagg_prefill': None,
        'disagg_decode': None,
        'pd_ratio_rows': None,
        'pd_pairs': None,
    }
    out = dict(result)
    out.update(envelope)
    return out


def _format_pd_split(result, params):
    base = _model_config(params, result)
    source = result.get('source') or 'simulation'
    rows = []
    plans = list(result.get('plans') or [])
    candidates = list(result.get('candidates') or [])
    if plans:
        rows = [_pd_row_from_measured(p, idx + 1, base, source) for idx, p in enumerate(plans)]
    elif candidates:
        rec = (result.get('recommended_plans') or {}).get('best_cost_efficiency') or {}
        best_cfg = rec.get('config') or result.get('best_config') or {}

        def _cfg_key(p):
            cfg = (p or {}).get('config') or {}
            return (
                _to_int(cfg.get('p_cards'), 0),
                _to_int(cfg.get('d_cards'), 0),
                _to_int(cfg.get('p_instances'), 1),
                _to_int(cfg.get('d_instances'), 1),
            )

        best_key = _cfg_key({'config': best_cfg})
        ordered = list(candidates)
        for idx, c in enumerate(ordered):
            if _cfg_key(c) == best_key:
                if idx != 0:
                    ordered.insert(0, ordered.pop(idx))
                break
        rows = [_pd_row_from_candidate(c, idx + 1, base, source) for idx, c in enumerate(ordered)]
    best_row = rows[0] if rows else {}
    best_config = dict(best_row)
    best_config.pop('rank', None)
    # 保留旧版 best_config 配置字典，供脚本生成等兼容使用。
    old_best_config = result.get('best_config')
    if old_best_config and isinstance(old_best_config, dict) and 'config' not in best_config:
        best_config['scenario_config'] = old_best_config
    deploy_script = result.get('deploy_script') or ''
    if not deploy_script and rows:
        deploy_script = rows[0].get('deploy_script') or ''
    envelope = {
        'mode': 'pd_ratio',
        'input_config': _input_config(base),
        'source': source,
        'best_config': best_config,
        'sweep_rows': rows,
        'cross_hardware': [_cross_row(base, source, best_row)] if best_row else [],
        'disagg_prefill': None,
        'disagg_decode': None,
        'pd_ratio_rows': rows,
        'pd_pairs': None,
    }
    out = dict(result)
    out.update(envelope)
    if old_best_config is not None:
        out['scenario_best_config'] = old_best_config
    if deploy_script:
        out['deploy_script'] = deploy_script
    return out


def format_result(result, params):
    """给场景化结果补充/转换 msmodeling 结果 envelope 字段。"""
    if not isinstance(result, dict) or not result.get('success'):
        return result
    mode = result.get('mode')
    if mode == 'pd_split':
        return _format_pd_split(result, params)
    if mode == 'pd_mixed':
        return _format_mixed(result, params)
    return result
