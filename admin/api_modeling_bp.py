# -*- coding: utf-8 -*-
"""场景化极致性能（建模仿真）API：实测优先 → 缓存 → msmodeling 仿真 + LLM 部署脚本。"""

import threading
import time
import uuid

from flask import Blueprint, jsonify, request

from admin.modeling import store, engine, script_gen
from admin.modeling.result_format import format_result
from admin.modeling.config import (
    HARDWARE_DEVICES, HARDWARE_DISPLAY_NAMES, VALID_QUANTIZE_ACTIONS,
    VALID_QUANTIZE_ATTENTION_ACTIONS, QUANTIZE_LABELS, QUANTIZE_ATTENTION_LABELS,
    PREFIX_CACHE_RATES, VLLM_VERSIONS, MODEL_MAP,
    DEFAULT_TTFT_FOR_DISAGG, DEFAULT_TPOT_FOR_DISAGG,
)

api_modeling_bp = Blueprint('api_modeling', __name__)

_tasks = {}
_tasks_lock = threading.Lock()
_TASK_TTL = 3600


def _cleanup_tasks():
    now = time.time()
    with _tasks_lock:
        for tid in list(_tasks.keys()):
            t = _tasks[tid]
            if t['status'] in ('success', 'error', 'cancelled') and now - t.get('finished', now) > _TASK_TTL:
                _tasks.pop(tid, None)


def _new_task(kind):
    _cleanup_tasks()
    tid = uuid.uuid4().hex
    task = {
        'task_id': tid, 'kind': kind, 'status': 'queued', 'message': '排队中',
        'created': time.time(), 'finished': None,
        'cancel': threading.Event(), 'result': None, 'error': None,
    }
    with _tasks_lock:
        _tasks[tid] = task
    return task


def _run_task(task, fn):
    def _worker():
        task['status'] = 'running'
        task['started'] = time.time()
        task['message'] = '开始执行'
        try:
            result = fn(task)
            if task['cancel'].is_set():
                task['status'] = 'cancelled'
                task['message'] = '已停止（用户取消）'
            else:
                task['status'] = 'success'
                task['message'] = '完成'
                task['result'] = result
        except engine.AnalysisCancelledError:
            task['status'] = 'cancelled'
            task['message'] = '已停止（用户取消）'
        except Exception as e:
            task['status'] = 'error'
            task['error'] = str(e)
            task['message'] = '执行失败'
        finally:
            task['finished'] = time.time()

    threading.Thread(target=_worker, daemon=True).start()


def _task_public(task):
    now = time.time()
    end = task.get('finished') or now
    return {
        'task_id': task['task_id'],
        'kind': task['kind'],
        'status': task['status'],
        'message': task['message'],
        'elapsed': round(end - task.get('started', task['created']), 1),
        'result': task.get('result'),
        'error': task.get('error'),
    }


def _get_task(task_id):
    with _tasks_lock:
        return _tasks.get(task_id)


@api_modeling_bp.route('/admin/api/modeling/options', methods=['GET'])
@api_modeling_bp.route('/msmodeling/api/perf/options', methods=['GET'])
def api_modeling_options():
    models = []
    try:
        conn = store.get_perf_connection()
        rows = conn.execute(
            'SELECT model_name, COUNT(*) as cnt FROM perf_records '
            'WHERE model_name != "" GROUP BY model_name ORDER BY cnt DESC').fetchall()
        conn.close()
        for r in rows:
            name = r['model_name']
            models.append({
                'name': name,
                'hf_id': MODEL_MAP.get(name, name),
                'measured_count': r['cnt'],
                'in_sim_registry': name in MODEL_MAP,
            })
    except Exception:
        pass
    # 补充 msmodeling 可仿真但实测库没有的模型，并按 hf_id 去重（实测条目优先）
    known_names = {m['name'] for m in models}
    merged = {}
    for m in models:
        key = m['hf_id'] or m['name']
        if key not in merged or m['measured_count'] > merged[key]['measured_count']:
            merged[key] = m
    for name, hf_id in MODEL_MAP.items():
        if name in known_names:
            continue
        key = hf_id or name
        if key not in merged:
            merged[key] = {'name': name, 'hf_id': hf_id, 'measured_count': 0, 'in_sim_registry': True}
    models = sorted(merged.values(), key=lambda x: (-x['measured_count'], x['name']))

    return jsonify({
        'success': True,
        'models': models,
        'hardware': [
            {'id': dev, 'name': HARDWARE_DISPLAY_NAMES.get(dev, dev)}
            for dev in HARDWARE_DEVICES
        ],
        'quantize': [
            {'value': q, 'label': QUANTIZE_LABELS.get(q, q)}
            for q in ['W8A8_DYNAMIC', 'W8A8_STATIC', 'W4A8_DYNAMIC', 'W4A8_STATIC',
                      'W8A16_DYNAMIC', 'FP8', 'MXFP4', 'DISABLED']
            if q in VALID_QUANTIZE_ACTIONS
        ],
        'quantize_attention': [
            {'value': q, 'label': QUANTIZE_ATTENTION_LABELS.get(q, q)}
            for q in ['DISABLED', 'INT8', 'FP8', 'HIF8']
            if q in VALID_QUANTIZE_ATTENTION_ACTIONS
        ],
        'priorities': ['高吞吐', '低时延'],
        'pd_modes': ['PD混部', 'PD分离'],
        'prefix_cache_rates': PREFIX_CACHE_RATES,
        'vllm_versions': VLLM_VERSIONS,
        'default_ttft': DEFAULT_TTFT_FOR_DISAGG,
        'default_tpot': DEFAULT_TPOT_FOR_DISAGG,
    })


@api_modeling_bp.route('/admin/api/modeling/analyze', methods=['POST'])
@api_modeling_bp.route('/msmodeling/api/perf/analyze', methods=['POST'])
def api_modeling_analyze():
    params = request.get_json(silent=True) or {}
    raw_hardware = params.get('hardware')
    if isinstance(raw_hardware, list):
        hardware_list = [str(h).strip() for h in raw_hardware if str(h).strip()]
        if not hardware_list:
            return jsonify({'success': False, 'error': '请至少选择一个昇腾产品型号'}), 400
    else:
        hardware_list = [str(raw_hardware).strip()] if raw_hardware else []
    pd_mode = params.get('pdMode') or params.get('pd_mode') or 'PD混部'
    is_disagg = pd_mode == 'PD分离'
    task = _new_task('pd_split' if is_disagg else 'mixed')

    def _progress(msg):
        task['message'] = msg

    def _run_one(t, sub_params, progress):
        if is_disagg:
            raw = engine.analyze_pd_split(sub_params, cancel_check=t['cancel'].is_set, progress=progress)
        else:
            raw = engine.analyze_mixed(sub_params, cancel_check=t['cancel'].is_set, progress=progress)
        return format_result(raw, sub_params)

    def _fn(t):
        if len(hardware_list) <= 1:
            sub_params = dict(params)
            if hardware_list:
                sub_params['hardware'] = hardware_list[0]
            return _run_one(t, sub_params, _progress)
        total = len(hardware_list)
        items = []
        for idx, hardware in enumerate(hardware_list):
            if t['cancel'].is_set():
                raise engine.AnalysisCancelledError()
            sub_params = dict(params)
            sub_params['hardware'] = hardware
            label = HARDWARE_DISPLAY_NAMES.get(hardware, hardware)
            def _sub_progress(msg, _i=idx, _label=label):
                task['message'] = f'[{_i + 1}/{total}] {_label} · {msg}'
            result = _run_one(t, sub_params, _sub_progress)
            items.append({
                'hardware': hardware,
                'hardware_name': label,
                'result': result,
            })
        cases = []
        for item in items:
            res = dict(item.get('result') or {})
            res['case_config'] = {
                'device': item['hardware'],
                'hardware_name': item['hardware_name'],
            }
            res['case_hash'] = None
            cases.append(res)
        return {
            'success': True,
            'multi_hardware': True,
            'multi_case': True,
            'mode': 'throughput_optimization',
            'input_config': (items[0].get('result') or {}).get('input_config', {}) if items else {},
            'cases': cases,
            'items': items,
        }

    _run_task(task, _fn)
    return jsonify({'success': True, 'submitted': True, 'task_id': task['task_id']})


@api_modeling_bp.route('/admin/api/modeling/task/<task_id>', methods=['GET'])
@api_modeling_bp.route('/msmodeling/api/perf/task/<task_id>', methods=['GET'])
def api_modeling_task(task_id):
    task = _get_task(task_id)
    if not task:
        return jsonify({'success': False, 'error': '任务不存在或已过期'}), 404
    return jsonify({'success': True, **_task_public(task)})


@api_modeling_bp.route('/admin/api/modeling/cancel', methods=['POST'])
@api_modeling_bp.route('/msmodeling/api/perf/cancel', methods=['POST'])
def api_modeling_cancel():
    data = request.get_json(silent=True) or {}
    task_id = data.get('task_id')
    task = _get_task(task_id)
    if not task:
        return jsonify({'success': False, 'error': '任务不存在或已过期'}), 404
    task['cancel'].set()
    if task['status'] == 'queued':
        task['status'] = 'cancelled'
        task['message'] = '已停止（用户取消）'
        task['finished'] = time.time()
    return jsonify({'success': True, 'task_id': task_id})


def _user_config_to_params(user_config):
    uc = user_config or {}
    params = {
        'model': uc.get('model'),
        'hardware': uc.get('hardware'),
        'pdMode': uc.get('pd_mode') or uc.get('pdMode'),
        'quantize': uc.get('quantize'),
        'inputLen': uc.get('input_length') or uc.get('inputLen'),
        'outputLen': uc.get('output_length') or uc.get('outputLen'),
        'priority': uc.get('priority') or '高吞吐',
        'vllmVersion': uc.get('vllm_version') or uc.get('vllmVersion') or '0.23.0',
        'prefixCache': uc.get('prefix_cache') or uc.get('prefixCache') or '0',
        'ttft': uc.get('ttft_limit') or uc.get('ttft'),
        'tpot': uc.get('tpot_limit') or uc.get('tpot'),
        'remote_source': uc.get('remote_source') or uc.get('remoteSource') or 'modelscope',
    }
    if uc.get('num_devices') or uc.get('numDevices'):
        params['numDevices'] = uc.get('num_devices') or uc.get('numDevices')
    if uc.get('p_cards') or uc.get('pCards'):
        params['pCards'] = uc.get('p_cards') or uc.get('pCards')
    if uc.get('d_cards') or uc.get('dCards'):
        params['dCards'] = uc.get('d_cards') or uc.get('dCards')
    if uc.get('estimated_cards'):
        params['estimated_cards'] = uc.get('estimated_cards')
    return params


@api_modeling_bp.route('/admin/api/modeling/generate-script', methods=['POST'])
@api_modeling_bp.route('/msmodeling/api/perf/generate-script', methods=['POST'])
def api_modeling_generate_script():
    data = request.get_json(silent=True) or {}
    user_config = data.get('user_config') or {}
    analysis_result = data.get('analysis_result') or {}
    selected_plan = data.get('selected_plan')
    if not user_config:
        return jsonify({'success': False, 'error': '缺少 user_config'}), 400

    task = _new_task('script')

    def _fn(t):
        if t['cancel'].is_set():
            raise engine.AnalysisCancelledError()
        t['message'] = '调用大模型生成部署脚本（约 1-3 分钟）'
        uc = dict(user_config)
        cfg = ((selected_plan or {}).get('config') or {}) if isinstance(selected_plan, dict) else {}
        if uc.get('pd_mode') == 'PD分离' and cfg:
            uc['p_cards'] = cfg.get('p_cards', uc.get('p_cards'))
            uc['d_cards'] = cfg.get('d_cards', uc.get('d_cards'))
            uc['p_instances'] = cfg.get('p_instances', uc.get('p_instances') or 1)
            uc['d_instances'] = cfg.get('d_instances', uc.get('d_instances') or 1)
        out = script_gen.generate_deploy_script(uc, analysis_result, selected_plan)
        if not out.get('success'):
            return {'success': False, 'error': out.get('error'), 'raw': out.get('raw')}
        script = out['deploy_script']
        params = _user_config_to_params(user_config)
        plan = selected_plan or (analysis_result.get('best') if isinstance(analysis_result, dict) else None) or {}
        cache_saved = False
        try:
            if user_config.get('pd_mode') == 'PD分离':
                cfg = (plan or {}).get('config') or {}
                plan_key = f"{cfg.get('p_cards')}x{cfg.get('p_instances')}_{cfg.get('d_cards')}x{cfg.get('d_instances')}"
                norm = dict(params)
                norm['input_length'] = params.get('inputLen')
                norm['output_length'] = params.get('outputLen')
                norm['ttft_limit'] = params.get('ttft') or 0
                norm['tpot_limit'] = params.get('tpot') or 0
                if not norm.get('estimated_cards'):
                    norm['estimated_cards'] = user_config.get('estimated_cards') or 16
                cache_saved = store.update_pd_split_plan(norm, plan_key, {'vllm_param_config': script})
            else:
                cache_saved = store.save_script_to_cache(params, script, {'best': plan})
        except Exception as e:
            print(f"[modeling] 脚本回写缓存失败: {e}", flush=True)
        return {'success': True, 'deploy_script': script, 'base_record_id': out.get('base_record_id'),
                'cache_saved': bool(cache_saved)}

    _run_task(task, _fn)
    return jsonify({'success': True, 'submitted': True, 'task_id': task['task_id']})
