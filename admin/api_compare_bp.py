"""
api_compare - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR
from admin.auth_bp import current_user
from admin.api_quote_bp import load_quote_config, _extract_json_object
from admin.api_performance_bp import (
    _call_llm_json, _call_llm_text, _e2e_metrics, load_performance,
    _perf_clean_dev_name, _perf_hw_memory, _perf_attach_device_ref, _perf_satisfy,
)
from admin.api_model_params_bp import load_model_params

api_compare_bp = Blueprint('api_compare', __name__)

# ============ 硬件对比 AI 解读（只陈述事实，不打分/不排名）============

_COMPARE_METRICS = [
    ('fp16', 'FP16 算力', 'TFLOPS'),
    ('bf16', 'BF16 算力', 'TFLOPS'),
    ('fp8', 'FP8 算力', 'TFLOPS'),
    ('fp4', 'FP4 算力', 'TFLOPS'),
    ('int8', 'INT8 算力', 'TOPS'),
    ('memoryGB', '显存容量', 'GB'),
    ('memoryBandwidth', '显存带宽', 'GB/s'),
    ('totalBandwidth', '单卡总带宽', 'GB/s'),
    ('d2dBandwidth', '框内 D2D 带宽', 'GB/s'),
    ('scaleUpBandwidth', 'scale-up 互联带宽', 'GB/s'),
    ('scaleOutBandwidth', 'scale-out 互联带宽', 'Gbps'),
    ('powerCard', '单卡功耗', 'W'),
    ('powerRack', '整机/柜功耗', 'KW'),
]
# 功耗字段不做单位换算：powerCard 保持 W，powerRack 保持 KW。
_COMPARE_POWER_FIELDS = {'powerCard', 'powerRack'}

_COMPARE_FORBIDDEN_WORDS = (
    '评分', '打分', '得分', '排名', '综合最优', '全面领先', '性价比最高',
    '第一名', '推荐指数', '最佳选择', '最强',
)

_COMPARE_INSIGHT_CACHE = {}
_COMPARE_INSIGHT_CACHE_LOCK = threading.Lock()
_COMPARE_INSIGHT_TTL = 1800
_COMPARE_INSIGHT_MAX = 200
_COMPARE_INSIGHT_RATE = {}
_COMPARE_INSIGHT_RATE_LOCK = threading.Lock()


def _compare_parse_num(value):
    """解析字符串指标值，兼容 44,1 / ~11 / 100? 等写法。"""
    if value is None:
        return None
    text = str(value).strip().replace(' ', '').replace('~', '').replace('?', '').replace('—', '')
    if not text or text in ('-', '/'):
        return None
    text = re.sub(r'(?<=\d),(?=\d{1,2}$)', '.', text)
    text = text.replace(',', '')
    m = re.search(r'-?\d+(?:\.\d+)?', text)
    return float(m.group()) if m else None


def _compare_fmt_num(num):
    """数值展示：去掉无意义的 .0，最多保留两位小数。"""
    if num is None:
        return ''
    try:
        value = float(num)
    except (TypeError, ValueError):
        return str(num)
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return ('%.2f' % value).rstrip('0').rstrip('.')


def _compare_remark_unit(remark, field):
    """从备注中读取某个字段的原始单位提示（如 PFLOPS / TB/s / Tb/s）。"""
    if not remark or field not in remark:
        return ''
    # 只取字段名后的一小段，避免读到后续字段的单位说明
    tail = remark.split(field, 1)[1][:20]
    for token in ('PFLOPS', 'TB/s', 'Tb/s'):
        if token in tail:
            return token
    return ''


def _compare_metric_value(item, field, base_unit):
    """返回单个产品的指标值；单位换算仅用于同指标比较，不改原始数据。"""
    num = _compare_parse_num(item.get(field))
    if num is None:
        return None
    note = ''
    if field not in _COMPARE_POWER_FIELDS:
        hint = _compare_remark_unit(item.get('remark') or '', field)
        if hint == 'PFLOPS' and base_unit == 'TFLOPS':
            num *= 1000
            note = '备注标注 PFLOPS，已按 ×1000 换算为 TFLOPS'
        elif hint == 'TB/s' and base_unit == 'GB/s':
            num *= 1024
            note = '备注标注 TB/s，已按 ×1024 换算为 GB/s'
        elif hint == 'TB/s' and base_unit == 'Gbps':
            num *= 8192
            note = '备注标注 TB/s，已按 ×8192 换算为 Gbps'
        elif hint == 'Tb/s' and base_unit == 'GB/s':
            num *= 125
            note = '备注标注 Tb/s，已按 ×125 换算为 GB/s'
        elif hint == 'Tb/s' and base_unit == 'Gbps':
            num *= 1000
            note = '备注标注 Tb/s，已按 ×1000 换算为 Gbps'
    return {'raw': str(item.get(field)), 'value': round(num, 3), 'unit': base_unit, 'note': note}


def _compare_form_class(item):
    """识别整机/整柜与单卡口径；无法判断时标为口径未知，不参与跨产品比较。"""
    remark = item.get('remark') or ''
    if any(k in remark for k in ('整柜', '整机')):
        return '聚合口径'
    if any(k in remark for k in ('单卡', '单模组', '单芯片')):
        return '单卡口径'
    form = item.get('formFactor') or ''
    if any(k in form for k in ('服务器', '超节点', '刀片')):
        return '聚合口径'
    if any(k in form for k in ('FHFL', 'HHHL', 'OAM', 'SXM')):
        return '单卡口径'
    category = item.get('category') or ''
    if category == '加速卡/模组':
        return '单卡口径'
    if category == '服务器/超节点':
        return '聚合口径'
    return '口径未知'


def _compare_quality_notes(item, missing_labels):
    notes = []
    remark = item.get('remark') or ''
    if '推测' in remark or 'TBD' in remark.upper():
        notes.append('来源标记为推测/TBD')
    if '未换算' in remark:
        notes.append('原始单位特殊，已按备注换算后比较')
    if missing_labels:
        notes.append('缺失字段：' + '、'.join(missing_labels))
    return notes


def _build_compare_facts(ids, min_count=2):
    """构造给前端/AI 的紧凑事实包，并计算同口径同指标的客观极值。"""
    items = load_json_cached(DATA_DIR / 'global-hardware.json') or []
    by_id = {str(h.get('id')): h for h in items if h.get('id')}
    selected = [by_id[i] for i in ids if i in by_id]
    if len(selected) < min_count:
        return None, '未找到足够的对比产品'

    products = []
    for h in selected:
        metrics = {}
        for field, label, unit in _COMPARE_METRICS:
            mv = _compare_metric_value(h, field, unit)
            if mv:
                metrics[field] = dict(mv, label=label)
        missing = [label for field, label, _ in _COMPARE_METRICS if field not in metrics]
        products.append({
            'id': str(h.get('id')),
            'name': h.get('name') or '',
            'vendor': h.get('vendor') or '',
            'category': h.get('category') or '',
            'form_factor': h.get('formFactor') or '',
            'form_class': _compare_form_class(h),
            'config': h.get('config') or '',
            'chip_arch': h.get('chipArch') or '',
            'size': h.get('size') or '',
            'memory_type': h.get('memoryType') or '',
            'data_formats': h.get('dataFormats') or '',
            'remark': h.get('remark') or '',
            'metrics': metrics,
            'missing': missing,
            'quality_notes': _compare_quality_notes(h, missing),
        })

    # 只在“同口径组 + 同指标”内计算极值和倍数；不生成任何评分/排名。
    groups = {}
    for p in products:
        groups.setdefault(p['form_class'], []).append(p)

    stats = []
    for form, plist in groups.items():
        if len(plist) < 2:
            continue
        for field, label, unit in _COMPARE_METRICS:
            values = [(p['id'], p['metrics'][field]['value']) for p in plist
                      if field in p['metrics']]
            if len(values) < 2:
                continue
            max_id, max_v = max(values, key=lambda x: x[1])
            min_id, min_v = min(values, key=lambda x: x[1])
            row = {
                'form': form,
                'field': field,
                'label': label,
                'unit': unit,
                'values': dict(values),
                'max': {'id': max_id, 'value': max_v},
                'min': {'id': min_id, 'value': min_v},
            }
            if min_v > 0:
                row['ratio'] = round(max_v / min_v, 2)
            stats.append(row)

    return {'products': products, 'stats': stats}, ''


def _compare_normalize_constraints(raw):
    """归一化前端传入的硬约束；只接受可核对的字段。"""
    if not isinstance(raw, dict):
        return {}
    out = {}
    form = str(raw.get('form') or '').strip()
    if form in ('聚合口径', '单卡口径'):
        out['form'] = form
    vendor = str(raw.get('vendor') or '').strip()
    if vendor and vendor != 'all':
        out['vendor'] = vendor
    for key in ('memoryMinGB', 'powerCardMaxW', 'powerRackMaxKW'):
        num = _compare_parse_num(raw.get(key))
        if num is not None and num >= 0:
            out[key] = num
    return out


def _compare_apply_constraints(products, constraints):
    """按硬约束筛选候选产品；缺失字段视为不满足，避免推断。"""
    eligible = []
    excluded = []
    for p in products:
        reasons = []
        if constraints.get('form') and p['form_class'] != constraints['form']:
            reasons.append('口径为%s，不满足%s' % (p['form_class'], constraints['form']))
        if constraints.get('vendor') and p.get('vendor') != constraints['vendor']:
            reasons.append('厂商为%s，不满足%s' % (p.get('vendor') or '未知', constraints['vendor']))

        mem_min = constraints.get('memoryMinGB')
        if mem_min is not None:
            mv = p['metrics'].get('memoryGB')
            if not mv:
                reasons.append('缺少显存容量数据')
            elif mv['value'] < mem_min:
                reasons.append('显存 %s GB < %s GB' % (_compare_fmt_num(mv['value']), _compare_fmt_num(mem_min)))

        pc_max = constraints.get('powerCardMaxW')
        if pc_max is not None:
            mv = p['metrics'].get('powerCard')
            if not mv:
                reasons.append('缺少单卡功耗数据')
            elif mv['value'] > pc_max:
                reasons.append('单卡功耗 %s W > %s W' % (_compare_fmt_num(mv['value']), _compare_fmt_num(pc_max)))

        pr_max = constraints.get('powerRackMaxKW')
        if pr_max is not None:
            mv = p['metrics'].get('powerRack')
            if not mv:
                reasons.append('缺少整机/柜功耗数据')
            elif mv['value'] > pr_max:
                reasons.append('整机/柜功耗 %s KW > %s KW' % (_compare_fmt_num(mv['value']), _compare_fmt_num(pr_max)))

        if reasons:
            excluded.append({'id': p['id'], 'name': p['name'], 'reasons': reasons})
        else:
            eligible.append(p)
    return eligible, excluded


def _compare_constraint_result(eligible, excluded):
    return {
        'eligible': [{'id': p['id'], 'name': p['name']} for p in eligible],
        'excluded': excluded,
    }


def _compare_prompt_payload(payload):
    """给模型的精简事实包：去掉逐条重复的标签、原始值，以及可由 metrics 反推的 missing。"""
    products = []
    for p in payload['products']:
        metrics = {}
        for field, mv in p['metrics'].items():
            item = {'value': mv['value'], 'unit': mv['unit']}
            if mv.get('note'):
                item['note'] = mv['note']
            metrics[field] = item
        products.append({
            'id': p['id'],
            'name': p['name'],
            'vendor': p['vendor'],
            'category': p['category'],
            'form_factor': p['form_factor'],
            'form_class': p['form_class'],
            'config': p['config'],
            'chip_arch': p['chip_arch'],
            'size': p['size'],
            'memory_type': p['memory_type'],
            'data_formats': p['data_formats'],
            'remark': (p['remark'] or '')[:80],
            'quality_notes': p['quality_notes'],
            # 保留中文缺失标签：去掉后模型会写出 scaleUpBandwidth 这类内部字段名
            'missing': p['missing'],
            'metrics': metrics,
        })
    stats = []
    for s in payload['stats']:
        row = {'form': s['form'], 'field': s['field'], 'unit': s['unit'],
               'max': s['max'], 'min': s['min']}
        if 'ratio' in s:
            row['ratio'] = s['ratio']
        stats.append(row)
    return {'products': products, 'stats': stats}


_COMPARE_METRIC_LABELS = {field: label for field, label, _ in _COMPARE_METRICS}


def _compare_unique_recommendation(product, constraints):
    """约束后仅剩一个候选时，由规则直接给出推荐与依据，不经过模型。"""
    metrics = product['metrics']
    conditions = []
    basis = []

    def add(condition, field, value, statement):
        conditions.append(condition)
        basis.append({'field': field, 'value': value, 'statement': statement})

    if constraints.get('form'):
        add('口径为%s' % constraints['form'], 'form_class', product['form_class'],
            '口径为%s，符合约束' % product['form_class'])
    if constraints.get('vendor'):
        vendor = product.get('vendor') or ''
        add('厂商为%s' % constraints['vendor'], 'vendor', vendor,
            '厂商为%s，符合约束' % (vendor or '未知'))

    mem_min = constraints.get('memoryMinGB')
    if mem_min is not None:
        mv = metrics.get('memoryGB')
        add('显存≥%s GB' % _compare_fmt_num(mem_min), 'memoryGB',
            '%s GB' % _compare_fmt_num(mv['value']) if mv else '',
            '显存满足≥%s GB 约束' % _compare_fmt_num(mem_min))

    pc_max = constraints.get('powerCardMaxW')
    if pc_max is not None:
        mv = metrics.get('powerCard')
        add('单卡功耗≤%s W' % _compare_fmt_num(pc_max), 'powerCard',
            '%s W' % _compare_fmt_num(mv['value']) if mv else '',
            '单卡功耗满足≤%s W 约束' % _compare_fmt_num(pc_max))

    pr_max = constraints.get('powerRackMaxKW')
    if pr_max is not None:
        mv = metrics.get('powerRack')
        add('整机功耗≤%s KW' % _compare_fmt_num(pr_max), 'powerRack',
            '%s KW' % _compare_fmt_num(mv['value']) if mv else '',
            '整机功耗满足≤%s KW 约束' % _compare_fmt_num(pr_max))

    facts = []
    for field in ('fp16', 'bf16', 'int8', 'memoryGB', 'powerCard', 'powerRack'):
        mv = metrics.get(field)
        if not mv:
            continue
        facts.append('%s %s %s' % (_COMPARE_METRIC_LABELS[field],
                                   _compare_fmt_num(mv['value']), mv['unit']))

    name = product['name'] or product['id']
    risks = [n for n in (product.get('quality_notes') or []) if not n.startswith('缺失字段')]
    summary = _compare_clean_str(
        '硬约束筛选后仅 %s 满足全部条件（%s），其余候选因不满足约束被排除。'
        % (name, '、'.join(conditions)), 300)

    return {
        'summary': summary,
        'tradeoffs': [],
        'product_notes': [{'id': product['id'], 'facts': facts[:6],
                           'caveats': (product.get('quality_notes') or [])[:4]}],
        'data_gaps': ['未提供 %s' % label for label in (product.get('missing') or [])][:6],
        'risks': risks[:4],
        'confidence': '高',
        'recommendation': {
            'id': product['id'],
            'name': name,
            'conditions': conditions[:6],
            'basis': basis[:6],
            'alternatives': [],
            'risks': risks[:4],
        },
        'no_match_reason': '',
    }


def _compare_cache_key(ids, scenario, lang, constraints=None):
    try:
        mtime = os.path.getmtime(DATA_DIR / 'global-hardware.json')
    except OSError:
        mtime = 0
    raw = json.dumps({'ids': sorted(ids), 'scenario': scenario, 'lang': lang,
                      'constraints': constraints or {}, 'mtime': mtime}, sort_keys=True)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _compare_cache_get(key):
    now = time.time()
    with _COMPARE_INSIGHT_CACHE_LOCK:
        hit = _COMPARE_INSIGHT_CACHE.get(key)
        if not hit:
            return None
        if now - hit[0] > _COMPARE_INSIGHT_TTL:
            _COMPARE_INSIGHT_CACHE.pop(key, None)
            return None
        return hit[1]


def _compare_cache_set(key, value):
    now = time.time()
    with _COMPARE_INSIGHT_CACHE_LOCK:
        if len(_COMPARE_INSIGHT_CACHE) >= _COMPARE_INSIGHT_MAX:
            oldest = min(_COMPARE_INSIGHT_CACHE.items(), key=lambda kv: kv[1][0])[0]
            _COMPARE_INSIGHT_CACHE.pop(oldest, None)
        _COMPARE_INSIGHT_CACHE[key] = (now, value)


def _compare_rate_ok(user_id):
    now = time.time()
    with _COMPARE_INSIGHT_RATE_LOCK:
        hits = [t for t in _COMPARE_INSIGHT_RATE.get(user_id, []) if now - t < 60]
        if len(hits) >= 10:
            _COMPARE_INSIGHT_RATE[user_id] = hits
            return False
        hits.append(now)
        _COMPARE_INSIGHT_RATE[user_id] = hits
        return True


def _compare_clean_str(value, limit):
    return str(value or '').strip()[:limit]


def _compare_bad(text):
    return any(w in str(text or '') for w in _COMPARE_FORBIDDEN_WORDS)


def _compare_replace_ids(text, name_by_id):
    """把模型文本里的产品 id 换成产品名，便于直接阅读。"""
    if not text or not name_by_id:
        return text
    out = str(text)
    for pid, name in sorted(name_by_id.items(), key=lambda kv: -len(kv[0])):
        if name and pid and pid in out:
            out = out.replace(pid, name)
    return out


def _compare_localize_ids(obj, name_by_id):
    """递归替换文本中的 id；id 字段本身保留，供前端做名称映射。"""
    if isinstance(obj, str):
        return _compare_replace_ids(obj, name_by_id)
    if isinstance(obj, list):
        return [_compare_localize_ids(x, name_by_id) for x in obj]
    if isinstance(obj, dict):
        return {k: (v if k == 'id' else _compare_localize_ids(v, name_by_id))
                for k, v in obj.items()}
    return obj


def _compare_scrub_text(value, limit):
    """命中禁用词时只剔除所在句子，避免一句违规让整份结果作废。"""
    text = _compare_clean_str(value, limit)
    if not text or not _compare_bad(text):
        return text
    parts = re.split(r'(?<=[。；;！!])', text)
    return ''.join(p for p in parts if not _compare_bad(p)).strip()


_COMPARE_BASIS_FIELDS = {field for field, _, _ in _COMPARE_METRICS} | {
    'form_class', 'vendor', 'category', 'memory_type', 'chip_arch', 'config',
}


def _compare_validate_insight(obj, valid_ids, eligible_ids=None, name_by_id=None,
                              has_constraints=False):
    """校验模型输出：只保留白名单字段，剔除打分/排名类表述。

    有硬约束时：推荐 id 必须来自 eligible_ids，basis 字段必须可核对。
    违规只丢弃对应条目，不作废整份结果。
    """
    if not isinstance(obj, dict):
        return None

    summary = _compare_scrub_text(obj.get('summary'), 300)

    tradeoffs = []
    for item in (obj.get('tradeoffs') or [])[:6]:
        if not isinstance(item, dict):
            continue
        condition = _compare_scrub_text(item.get('condition'), 60)
        observation = _compare_scrub_text(item.get('observation'), 120)
        if not condition or not observation:
            continue
        tradeoffs.append({'condition': condition, 'observation': observation})

    product_notes = []
    for item in (obj.get('product_notes') or [])[:6]:
        if not isinstance(item, dict):
            continue
        pid = _compare_clean_str(item.get('id'), 80)
        if pid not in valid_ids:
            continue
        facts = [_compare_scrub_text(x, 80) for x in (item.get('facts') or [])]
        caveats = [_compare_scrub_text(x, 80) for x in (item.get('caveats') or [])]
        facts = [x for x in facts if x][:6]
        caveats = [x for x in caveats if x][:4]
        if not facts and not caveats:
            continue
        product_notes.append({'id': pid, 'facts': facts, 'caveats': caveats})

    data_gaps = [x for x in (_compare_scrub_text(i, 80) for i in (obj.get('data_gaps') or [])) if x]
    risks = [x for x in (_compare_scrub_text(i, 80) for i in (obj.get('risks') or [])) if x]
    confidence = obj.get('confidence') if obj.get('confidence') in ('高', '中', '低') else '中'

    # 有硬约束时，只接受 eligible 内的推荐，且依据字段必须可核对。
    recommendation = None
    dropped_reason = ''
    no_match_reason = ''
    if has_constraints:
        eligible_ids = eligible_ids or set()
        rec = obj.get('recommendation')
        if rec is not None:
            if not isinstance(rec, dict):
                dropped_reason = '推荐内容格式异常，已丢弃该推荐'
            else:
                rid = _compare_clean_str(rec.get('id'), 80)
                if rid not in eligible_ids:
                    dropped_reason = '推荐对象不在满足硬约束的候选内，已丢弃该推荐'
                else:
                    basis = []
                    for b in (rec.get('basis') or [])[:6]:
                        if not isinstance(b, dict):
                            continue
                        field = _compare_clean_str(b.get('field'), 40)
                        if field not in _COMPARE_BASIS_FIELDS:
                            continue
                        statement = _compare_scrub_text(b.get('statement'), 100)
                        if not statement:
                            continue
                        basis.append({
                            'field': field,
                            'value': _compare_clean_str(b.get('value'), 40),
                            'statement': statement,
                        })
                    if not basis:
                        dropped_reason = '推荐依据无法对应到输入字段，已丢弃该推荐'
                    else:
                        alternatives = []
                        for a in (rec.get('alternatives') or [])[:3]:
                            if not isinstance(a, dict):
                                continue
                            aid = _compare_clean_str(a.get('id'), 80)
                            if aid not in eligible_ids or aid == rid:
                                continue
                            alternatives.append({'id': aid,
                                                 'when': _compare_scrub_text(a.get('when'), 120)})
                        conditions = [x for x in (_compare_scrub_text(i, 60)
                                                  for i in (rec.get('conditions') or [])) if x]
                        rec_risks = [x for x in (_compare_scrub_text(i, 80)
                                                 for i in (rec.get('risks') or [])) if x]
                        recommendation = {
                            'id': rid,
                            'name': (name_by_id or {}).get(rid, ''),
                            'conditions': conditions[:6],
                            'basis': basis,
                            'alternatives': alternatives,
                            'risks': rec_risks[:4],
                        }
        no_match_reason = _compare_scrub_text(obj.get('no_match_reason'), 200)

    cleaned = {
        'summary': summary,
        'tradeoffs': tradeoffs,
        'product_notes': product_notes,
        'data_gaps': data_gaps[:6],
        'risks': risks[:4],
        'confidence': confidence,
        'recommendation': recommendation,
        'recommendation_dropped_reason': dropped_reason,
        'no_match_reason': no_match_reason,
    }
    if not any((summary, tradeoffs, product_notes, data_gaps, risks, recommendation)):
        return None
    # 模型常在产品名位置写 id，这里统一换成产品名
    return _compare_localize_ids(cleaned, name_by_id or {})


def _compare_llm_error(exc):
    """把底层网络异常翻译成可操作提示，不把 urlopen 原文抛给用户。"""
    text = str(exc)
    lowered = text.lower()
    if 'connection refused' in lowered or 'errno 111' in lowered:
        return '模型服务连接失败（上游未启动或网络不通），请稍后重试'
    if 'timed out' in lowered or 'timeout' in lowered:
        return '模型服务响应超时，请稍后重试'
    if 'connection reset' in lowered or 'remote end closed' in lowered:
        return '模型服务连接中断，请重试'
    return '调用大模型失败: %s' % text


@api_compare_bp.route('/admin/api/compare/insight', methods=['POST'])
def api_compare_insight():
    """全球硬件对比 AI 解读：只陈述事实和条件式取舍，不评分、不排名。"""
    data = request.get_json(silent=True) or {}
    mode = (data.get('mode') or 'global').strip()
    if mode != 'global':
        return jsonify({'error': '当前仅支持全球硬件对比的 AI 解读'}), 400

    ids = [str(x).strip() for x in (data.get('ids') or []) if str(x).strip()]
    ids = list(dict.fromkeys(ids))
    if len(ids) < 2 or len(ids) > 6:
        return jsonify({'error': '请选择 2～6 个产品'}), 400

    scenario = (data.get('scenario') or 'general').strip()
    if scenario not in ('general', 'train', 'infer', 'edge'):
        scenario = 'general'
    lang = (data.get('lang') or 'zh').strip()
    if lang not in ('zh', 'en'):
        lang = 'zh'

    constraints = _compare_normalize_constraints(data.get('constraints') or {})
    has_constraints = bool(constraints)

    user = current_user()
    uid = (user or {}).get('id') or 'anon'

    payload, err = _build_compare_facts(ids)
    if err:
        return jsonify({'error': err}), 400

    eligible_products = payload['products']
    excluded = []
    eligible_ids = {p['id'] for p in eligible_products}
    if has_constraints:
        eligible_products, excluded = _compare_apply_constraints(payload['products'], constraints)
        eligible_ids = {p['id'] for p in eligible_products}
        if not eligible_products:
            reason = '没有产品满足当前全部硬约束：' + '；'.join(
                '%s（%s）' % (e['name'], '、'.join(e['reasons'])) for e in excluded)
            no_match = {
                'mode': mode,
                'ids': ids,
                'scenario': scenario,
                'fallback': False,
                'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'summary': '',
                'tradeoffs': [],
                'product_notes': [],
                'data_gaps': [],
                'risks': [],
                'confidence': '高',
                'recommendation': None,
                'no_match_reason': _compare_clean_str(reason, 300),
                'constraint_result': _compare_constraint_result([], excluded),
                'derived_by': 'rule',
            }
            no_match_key = _compare_cache_key(ids, scenario, lang, constraints)
            _compare_cache_set(no_match_key, no_match)
            return jsonify(dict(no_match, cached=False))
        # 只在满足约束的候选内重新计算事实与极值
        if len(eligible_products) < len(payload['products']):
            ordered_ids = [i for i in ids if i in eligible_ids]
            eligible_payload, _ = _build_compare_facts(ordered_ids, min_count=1)
            if eligible_payload:
                payload = eligible_payload

    cache_key = _compare_cache_key(ids, scenario, lang, constraints)

    # 约束后仅剩一个候选时，推荐由规则唯一确定，直接返回，不调用模型也不占限流
    if has_constraints and len(eligible_products) == 1:
        unique = _compare_unique_recommendation(eligible_products[0], constraints)
        response = {
            'mode': mode,
            'ids': ids,
            'scenario': scenario,
            'fallback': False,
            'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'constraints': constraints,
            'constraint_result': _compare_constraint_result(eligible_products, excluded),
            'derived_by': 'rule',
            **unique,
        }
        _compare_cache_set(cache_key, response)
        return jsonify(dict(response, cached=False))

    # 命中缓存不消耗限流额度
    cached = _compare_cache_get(cache_key)
    if cached:
        return jsonify(dict(cached, cached=True))
    constraint_result = _compare_constraint_result(eligible_products, excluded) if has_constraints else None
    name_by_id = {p['id']: p['name'] for p in payload['products']}

    if not _compare_rate_ok(uid):
        return jsonify({'error': '请求过于频繁，请稍后再试'}), 429

    cfg = load_quote_config()
    if not cfg.get('enabled', True):
        return jsonify({'error': 'LLM 服务已停用，请在报价器页面启用'}), 400

    scenario_label = {
        'general': '通用对比', 'train': '训练场景', 'infer': '推理场景', 'edge': '边缘/低功耗场景',
    }[scenario]

    system_prompt = (
        '你是硬件参数解读助手，只陈述输入数据中的事实和条件式取舍。\n'
        '必须遵守：\n'
        '1. 禁止打分、加权、综合排名、推荐指数，禁止使用“综合最优”“全面领先”“性价比最高”“最强”等结论。\n'
        '2. 不得编造未提供的参数，不得用缺失字段做推断；缺失就写进 data_gaps。\n'
        '3. 整机/整柜与单卡口径不得合并比较，按 form_class 分组陈述。\n'
        '4. FP16/BF16/FP8/FP4/INT8 是不同指标，不得互相换算或合并排序。\n'
        '5. 功耗不换算：powerCard 只与 W 比较，powerRack 只与 KW 比较，不得把 W 与 KW 放在同一维度。\n'
        '6. 带宽分层：GB/s 与 Gbps 不得互相换算或跨层比较。\n'
        '7. 每条 observation 必须能对应到输入 metrics/stats 中的字段和数值。\n'
        '8. 用“若……则……”表达场景取舍，不给唯一答案；直接用“相差 x 倍”表述，不要输出 stats/ratio 等内部字段名。\n'
        '9. 正文（summary/tradeoffs）用产品名称，不要写产品 id；data_gaps 用中文指标名，不要写 scaleUpBandwidth 这类内部字段名。\n'
        '10. 只输出一个 JSON 对象，不要输出任何其他文字。\n'
        'JSON 格式：\n'
        '{"summary":"150字内的客观差异概述",'
        '"tradeoffs":[{"condition":"若目标是训练吞吐","observation":"A 的 FP16 为 ...，B 为 ...，相差 ... 倍"}],'
        '"product_notes":[{"id":"产品id","facts":["FP16 ...","显存 ..."],"caveats":["备注/口径提示"]}],'
        '"data_gaps":["B 未提供 fp8"],'
        '"risks":["部分参数标记为推测"],'
        '"confidence":"高|中|低"}'
    )
    if has_constraints:
        system_prompt += (
            '\n本次请求包含硬约束，服务端已完成筛选。补充规则：\n'
            '11. 只能在 eligible 产品中推荐，recommendation.id 必须来自 eligible_ids，excluded 产品不得推荐。\n'
            '12. basis 必须引用候选产品的字段与数值，字段名限 metrics 中的字段或 form_class/vendor/category。\n'
            '13. 若无法基于字段给出推荐，recommendation 填 null 并说明原因。\n'
            '14. 第 8 条“不给唯一答案”仅适用于无约束场景；有约束时可给出一个有条件推荐，并列出依据与风险。\n'
            'JSON 在原有字段外增加：'
            '"recommendation":{"id":"...","conditions":["..."],'
            '"basis":[{"field":"fp16","value":"547 TFLOPS","statement":"满足算力要求"}],'
            '"alternatives":[{"id":"...","when":"若更关注显存容量"}],"risks":["..."]} 或 null，'
            '"no_match_reason":""。'
        )
    prompt_payload = _compare_prompt_payload(payload)
    user_content = json.dumps({
        'scenario': scenario_label,
        'constraints': constraints,
        'eligible_ids': sorted(eligible_ids) if has_constraints else None,
        'excluded': excluded if has_constraints else None,
        'products': prompt_payload['products'],
        'stats': prompt_payload['stats'],
    }, ensure_ascii=False)

    try:
        result = _call_llm_json(system_prompt, user_content, cfg, temperature=0.2, timeout=120)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': _compare_llm_error(e)}), 502

    cleaned = _compare_validate_insight(
        result, set(ids), eligible_ids=eligible_ids, name_by_id=name_by_id,
        has_constraints=has_constraints)
    if not cleaned:
        return jsonify({'error': 'AI 输出未通过事实校验，请稍后重试'}), 502

    response = {
        'mode': mode,
        'ids': ids,
        'scenario': scenario,
        'fallback': False,
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'constraints': constraints,
        'constraint_result': constraint_result,
        'derived_by': 'llm',
        **cleaned,
    }
    _compare_cache_set(cache_key, response)
    return jsonify(response)


# ============ 硬件对比智能体（工具编排，只读、可溯源）============
# 设计边界：模型只决定“下一步调哪个工具”，数字一律由工具计算；
# 输出的每条 claim 必须能对应到某次工具返回，否则剔除。

_AGENT_MAX_STEPS = 6
_AGENT_MAX_SECONDS = 110
_AGENT_SESSION_TTL = 1800
_AGENT_RATE_MAX = 6
_AGENT_RATE_WINDOW = 3600
_AGENT_RATE = {}
_AGENT_RATE_LOCK = threading.Lock()
_AGENT_SESSIONS = {}
_AGENT_SESSION_LOCK = threading.Lock()

_AGENT_TOOL_NAMES = ('search_products', 'get_specs', 'filter_by_constraints',
                     'build_facts', 'diff_rows')

_AGENT_SYSTEM_PROMPT = (
    '你是硬件对比编排助手。你只能通过只读工具获取事实，不能自己计算或编造数字。\n'
    '必须遵守：\n'
    '1. 禁止评分、加权、排名、推荐指数，禁止“综合最优”“全面领先”“性价比最高”“最强”等结论。\n'
    '2. 整机/整柜与单卡口径不得合并比较；FP16/BF16/FP8/FP4/INT8 不得合并；'
    '功耗 W 与 KW 不换算；GB/s 与 Gbps 不跨层比较。\n'
    '3. 每次只输出一个 JSON 动作：\n'
    '{"thought":"一句话说明","action":"工具名","args":{...}}\n'
    '信息足够时输出结束动作：\n'
    '{"thought":"...","action":"final","answer":{"summary":"150字内概述",'
    '"claims":[{"text":"Atlas350PR 112GB 显存 112 GB，满足 ≥90 GB","id":"ghw-7",'
    '"field":"memoryGB","value":112}],'
    '"recommendation":{"id":"ghw-7","conditions":["..."],'
    '"basis":[{"field":"memoryGB","value":"112 GB","statement":"满足显存下限"}],'
    '"alternatives":[{"id":"...","when":"若更关注..."}],"risks":["..."]} 或 null,'
    '"no_match_reason":""}}\n'
    '4. 最多 6 步；信息足够就 final，不要用相同参数重复调用同一工具。\n'
    '5. claims 每条必须带 id/field/value，且取自工具返回；文本中的每个数字都必须来自工具返回。\n'
    '6. 只能使用工具返回的 id；excluded 产品不得作为推荐。\n'
    '7. 只输出 JSON，不要输出任何其他文字。\n'
    '工具说明：\n'
    ' - search_products: args{query?,vendor?,category?,limit?} 按关键词检索候选\n'
    ' - get_specs: args{ids:[...]} 读取指定产品全量指标、缺失字段与质量提示\n'
    ' - filter_by_constraints: args{ids:[...],constraints{form?,vendor?,memoryMinGB?,'
    'powerCardMaxW?,powerRackMaxKW?}} 执行硬约束筛选，返回 eligible/excluded（含原因）\n'
    ' - build_facts: args{ids:[...]} 返回同口径同指标的 max/min/相差倍数\n'
    ' - diff_rows: args{ids:[...]} 返回取值不同（含缺失）的字段清单\n'
)


def _call_llm_messages(messages, cfg, temperature=0.2, timeout=120):
    """多轮 messages 调用（OpenAI 兼容），返回原始文本。"""
    llm = cfg.get('llm', {})
    base_url = (llm.get('base_url') or '').rstrip('/')
    api_key = llm.get('api_key') or ''
    model = llm.get('model') or ''
    if not base_url or not model:
        raise ValueError('LLM 未配置：请先在报价器页面设置 base_url 和 model')
    if base_url.endswith('/chat/completions'):
        url = base_url
    elif base_url.endswith('/v1'):
        url = base_url + '/chat/completions'
    else:
        url = base_url + '/v1/chat/completions'
    headers = {'Authorization': 'Bearer ' + api_key} if api_key else {}
    payload = {
        'model': model,
        'messages': messages,
        'temperature': float(llm.get('temperature', temperature)),
        'stream': False,
    }
    started = time.time()
    try:
        body = _http_post_json(url, payload, headers=headers, timeout=timeout)
    except Exception:
        _e2e_metrics().record_llm(time.time() - started, None, error=True)
        raise
    _e2e_metrics().record_llm(time.time() - started, body.get('usage'))
    return (body.get('choices') or [{}])[0].get('message', {}).get('content') or ''


def _agent_product_brief(item):
    return {
        'id': str(item.get('id')),
        'name': item.get('name') or '',
        'vendor': item.get('vendor') or '',
        'category': item.get('category') or '',
        'form_factor': item.get('formFactor') or '',
        'form_class': _compare_form_class(item),
        'fp16': item.get('fp16'),
        'memoryGB': item.get('memoryGB'),
        'powerCard': item.get('powerCard'),
    }


def _agent_clean_ids(raw):
    ids = []
    for x in (raw or []):
        sid = str(x).strip()
        if sid and sid not in ids:
            ids.append(sid)
    return ids[:6]


def _agent_tool_search(args):
    items = load_json_cached(DATA_DIR / 'global-hardware.json') or []
    query = str(args.get('query') or '').strip().lower()
    vendor = str(args.get('vendor') or '').strip()
    category = str(args.get('category') or '').strip()
    try:
        limit = int(args.get('limit') or 8)
    except (TypeError, ValueError):
        limit = 8
    limit = max(1, min(limit, 20))
    hits = []
    for item in items:
        if vendor and (item.get('vendor') or '') != vendor:
            continue
        if category and category not in (item.get('category') or ''):
            continue
        if query:
            blob = ' '.join(str(item.get(k) or '') for k in
                            ('name', 'vendor', 'category', 'chipArch',
                             'formFactor', 'config')).lower()
            if query not in blob:
                continue
        hits.append(item)
    return {'matched': len(hits),
            'products': [_agent_product_brief(item) for item in hits[:limit]]}


def _agent_tool_specs(args):
    ids = _agent_clean_ids(args.get('ids'))
    if not ids:
        return {'error': 'ids 不能为空'}
    payload, err = _build_compare_facts(ids, min_count=1)
    if err:
        return {'error': err}
    slim = _compare_prompt_payload(payload)
    return {'products': slim['products'], 'stats': slim['stats']}


def _agent_tool_filter(args):
    ids = _agent_clean_ids(args.get('ids'))
    if not ids:
        return {'error': 'ids 不能为空'}
    payload, err = _build_compare_facts(ids, min_count=1)
    if err:
        return {'error': err}
    constraints = _compare_normalize_constraints(args.get('constraints') or {})
    eligible, excluded = _compare_apply_constraints(payload['products'], constraints)
    return {
        'constraints': constraints,
        'eligible_count': len(eligible),
        'eligible': [{'id': p['id'], 'name': p['name'],
                      'form_class': p['form_class']} for p in eligible],
        'excluded': excluded,
    }


def _agent_tool_facts(args):
    ids = _agent_clean_ids(args.get('ids'))
    if not ids:
        return {'error': 'ids 不能为空'}
    payload, err = _build_compare_facts(ids, min_count=1)
    if err:
        return {'error': err}
    slim = _compare_prompt_payload(payload)
    return {
        'stats': slim['stats'],
        'products': [{'id': p['id'], 'name': p['name'], 'form_class': p['form_class'],
                      'metrics': p['metrics']} for p in slim['products']],
    }


def _agent_tool_diff(args):
    ids = _agent_clean_ids(args.get('ids'))
    if not ids:
        return {'error': 'ids 不能为空'}
    payload, err = _build_compare_facts(ids, min_count=1)
    if err:
        return {'error': err}
    products = payload['products']

    def norm(value):
        if isinstance(value, (int, float)):
            return 'n:%s' % round(float(value), 3)
        return 't:%s' % str(value).strip().lower()

    differs = []
    same = []

    def add_metric_row(field, label):
        values = {}
        keys = set()
        present = False
        for p in products:
            mv = p['metrics'].get(field)
            if not mv:
                values[p['id']] = None
                continue
            present = True
            values[p['id']] = mv['value']
            keys.add(norm(mv['value']))
        if not present:
            return
        if len(keys) > 1 or any(v is None for v in values.values()):
            differs.append({'field': field, 'label': label, 'values': values})
        else:
            same.append(field)

    for field, label, _unit in _COMPARE_METRICS:
        add_metric_row(field, label)

    for field, label in (('vendor', '厂商'), ('form_class', '口径'),
                         ('category', '形态分类'), ('memory_type', '内存类型'),
                         ('chip_arch', '核心类型'), ('config', '配置')):
        values = {p['id']: p.get(field) for p in products}
        keys = {norm(v) for v in values.values() if v}
        if not keys:
            continue
        if len(keys) > 1 or any(not v for v in values.values()):
            differs.append({'field': field, 'label': label, 'values': values})
        else:
            same.append(field)

    return {'differs': differs, 'same_fields': same}


def _agent_dispatch(name, args):
    args = args if isinstance(args, dict) else {}
    if name == 'search_products':
        return _agent_tool_search(args)
    if name == 'get_specs':
        return _agent_tool_specs(args)
    if name == 'filter_by_constraints':
        return _agent_tool_filter(args)
    if name == 'build_facts':
        return _agent_tool_facts(args)
    if name == 'diff_rows':
        return _agent_tool_diff(args)
    return {'error': '未知工具：%s' % name}


def _agent_step_args(name, args):
    args = args if isinstance(args, dict) else {}
    if name == 'search_products':
        return {k: args.get(k) for k in ('query', 'vendor', 'category', 'limit')
                if args.get(k) not in (None, '')}
    if name == 'filter_by_constraints':
        return {'ids': _agent_clean_ids(args.get('ids')),
                'constraints': _compare_normalize_constraints(args.get('constraints') or {})}
    return {'ids': _agent_clean_ids(args.get('ids'))}


def _agent_step_summary(name, result):
    if not isinstance(result, dict):
        return '完成'
    if result.get('error'):
        return '失败：%s' % result['error']
    if name == 'search_products':
        return '命中 %s 款候选' % result.get('matched', 0)
    if name == 'get_specs':
        return '读取 %d 款产品规格' % len(result.get('products') or [])
    if name == 'filter_by_constraints':
        return '满足 %s 款，排除 %d 款' % (result.get('eligible_count', 0),
                                          len(result.get('excluded') or []))
    if name == 'build_facts':
        return '生成 %d 组同口径对照' % len(result.get('stats') or [])
    if name == 'diff_rows':
        return '发现 %d 个字段取值不同' % len(result.get('differs') or [])
    return '完成'


def _agent_collect_numbers(obj, out):
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        out.append(float(obj))
    elif isinstance(obj, dict):
        for value in obj.values():
            _agent_collect_numbers(value, out)
    elif isinstance(obj, list):
        for value in obj:
            _agent_collect_numbers(value, out)


def _agent_num_match(value, numbers):
    if not numbers:
        return False
    tol = max(0.5, abs(value) * 0.005)
    return any(abs(n - value) <= tol for n in numbers)


def _agent_verify_claims(claims, tool_results, constraints):
    """claim 的 field/value 必须来自工具返回，文本中的数字也必须可溯源。"""
    field_values = {}
    numbers = []
    for tr in tool_results:
        result = tr.get('result') or {}
        _agent_collect_numbers(result, numbers)
        for p in (result.get('products') or []):
            for field, mv in (p.get('metrics') or {}).items():
                if isinstance(mv, dict) and isinstance(mv.get('value'), (int, float)):
                    field_values.setdefault(field, []).append(float(mv['value']))
            for field in ('vendor', 'form_class', 'category', 'memory_type', 'chip_arch'):
                if p.get(field):
                    field_values.setdefault(field, []).append(str(p[field]))
        for row in (result.get('stats') or []):
            for key in ('max', 'min'):
                if isinstance(row.get(key), dict) and isinstance(row[key].get('value'), (int, float)):
                    field_values.setdefault(row['field'], []).append(float(row[key]['value']))
        for key, value in (result.get('constraints') or {}).items():
            if isinstance(value, (int, float)):
                field_values.setdefault(key, []).append(float(value))
    for value in (constraints or {}).values():
        if isinstance(value, (int, float)):
            numbers.append(float(value))

    kept = []
    dropped = []
    for claim in (claims or [])[:8]:
        if not isinstance(claim, dict):
            continue
        text = _compare_clean_str(claim.get('text'), 160)
        if not text or _compare_bad(text):
            dropped.append({'text': text, 'reason': '为空或包含评分/排名类表述'})
            continue
        field = str(claim.get('field') or '').strip()
        value = claim.get('value')
        if isinstance(value, (int, float)):
            ok = _agent_num_match(float(value), field_values.get(field, []))
        else:
            ok = str(value or '').strip() in field_values.get(field, [])
        if ok:
            # 只校验带单位的数字：产品名里的 350/950/547T 不是指标，不应参与比对
            for token in re.findall(
                    r'(\d+(?:\.\d+)?)\s*(?:TFLOPS|TOPS|GB/s|Gbps|TB/s|GB|TB|KW|kW|W|倍|款|%)',
                    text):
                if not _agent_num_match(float(token), numbers):
                    ok = False
                    break
        if ok:
            kept.append({'text': text, 'field': field, 'value': value,
                         'id': _compare_clean_str(claim.get('id'), 80)})
        else:
            dropped.append({'text': text, 'reason': '数值或字段无法对应到工具返回'})
    return kept, dropped


def _agent_fallback_answer(tool_results):
    """步数/时长超限或协议失败时的确定性兜底：只陈述已完成的事实。"""
    last_filter = None
    for tr in reversed(tool_results):
        if tr.get('tool') == 'filter_by_constraints':
            last_filter = tr.get('result')
            break
    summary = '已完成的工具调用如下，未生成进一步结论。'
    if last_filter:
        summary = '约束筛选后满足 %s 款，排除 %d 款；未生成进一步结论。' % (
            last_filter.get('eligible_count', 0), len(last_filter.get('excluded') or []))
    return {
        'summary': summary,
        'tradeoffs': [],
        'product_notes': [],
        'data_gaps': [],
        'risks': ['智能体达到步数或时长上限，本次未完成完整分析'],
        'confidence': '低',
        'recommendation': None,
        'recommendation_dropped_reason': '',
        'no_match_reason': '',
        'claims': [],
        'dropped_claims': [],
    }


def _agent_rate_ok(user_id):
    now = time.time()
    with _AGENT_RATE_LOCK:
        hits = [t for t in _AGENT_RATE.get(user_id, []) if now - t < _AGENT_RATE_WINDOW]
        if len(hits) >= _AGENT_RATE_MAX:
            _AGENT_RATE[user_id] = hits
            return False
        hits.append(now)
        _AGENT_RATE[user_id] = hits
        return True


def _agent_session_get(session_id):
    if not session_id:
        return {}
    now = time.time()
    with _AGENT_SESSION_LOCK:
        entry = _AGENT_SESSIONS.get(session_id)
        if not entry:
            return {}
        if now - entry[0] > _AGENT_SESSION_TTL:
            _AGENT_SESSIONS.pop(session_id, None)
            return {}
        return dict(entry[1])


def _agent_session_save(session_id, state):
    if not session_id:
        return
    with _AGENT_SESSION_LOCK:
        if len(_AGENT_SESSIONS) >= 200:
            oldest = min(_AGENT_SESSIONS.items(), key=lambda kv: kv[1][0])[0]
            _AGENT_SESSIONS.pop(oldest, None)
        _AGENT_SESSIONS[session_id] = (time.time(), state)


def _agent_trace_write(record):
    try:
        with open(_AGENT_TRACE_FILE, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + '\n')
    except OSError:
        pass


_AGENT_TRACE_FILE = DATA_DIR / 'agent-traces.jsonl'


def _agent_run(query, ids, constraints, scenario, session, uid):
    """执行一轮 agent，逐个 yield 事件；数字全部来自工具返回。"""
    started = time.time()
    cfg = load_quote_config()
    if not cfg.get('enabled', True):
        yield {'type': 'error', 'error': 'LLM 服务已停用，请在报价器页面启用'}
        return

    context = {
        'query': query,
        'selected_ids': ids,
        'constraints': constraints,
        'scenario': scenario,
        'previous': {'constraints': (session or {}).get('constraints') or {},
                     'eligible': (session or {}).get('eligible') or []},
    }
    messages = [
        {'role': 'system', 'content': _AGENT_SYSTEM_PROMPT},
        {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)},
    ]
    steps = []
    tool_results = []
    protocol_errors = 0
    name_by_id = {}
    filter_used = False
    eligible_ids = set(ids)

    for step in range(1, _AGENT_MAX_STEPS + 1):
        if time.time() - started > _AGENT_MAX_SECONDS:
            break
        try:
            raw = _call_llm_messages(messages, cfg, temperature=0.1, timeout=90)
        except Exception as exc:  # noqa: BLE001
            yield {'type': 'error', 'error': _compare_llm_error(exc)}
            return

        action = _extract_json_object(raw)
        if not isinstance(action, dict):
            protocol_errors += 1
            messages.append({'role': 'assistant', 'content': raw[:2000]})
            messages.append({'role': 'user',
                             'content': '上一条不是合法 JSON 动作，请只输出一个 JSON 对象。'})
            if protocol_errors >= 2:
                break
            continue

        name = str(action.get('action') or '').strip()
        if name == 'final':
            answer = action.get('answer') or {}
            # 未做过硬约束筛选时，允许在工具已返回的产品内推荐
            if not filter_used:
                eligible_ids = set(name_by_id) or set(ids)
            claims, dropped = _agent_verify_claims(
                answer.get('claims'), tool_results, constraints)
            cleaned = _compare_validate_insight(
                {'summary': answer.get('summary'),
                 'recommendation': answer.get('recommendation'),
                 'no_match_reason': answer.get('no_match_reason')},
                set(ids) | set(name_by_id), eligible_ids=eligible_ids,
                name_by_id=name_by_id, has_constraints=True)
            if not cleaned:
                cleaned = {'summary': _compare_clean_str(answer.get('summary'), 300),
                           'tradeoffs': [], 'product_notes': [], 'data_gaps': [],
                           'risks': [], 'confidence': '中', 'recommendation': None,
                           'recommendation_dropped_reason': '输出未通过校验',
                           'no_match_reason': ''}
            cleaned['claims'] = _compare_localize_ids(claims, name_by_id)
            cleaned['dropped_claims'] = _compare_localize_ids(dropped, name_by_id)
            yield {'type': 'final', 'answer': cleaned, 'steps': steps,
                   'eligible_ids': sorted(eligible_ids),
                   'degraded': False, 'elapsed': round(time.time() - started, 2)}
            return

        if name not in _AGENT_TOOL_NAMES:
            protocol_errors += 1
            messages.append({'role': 'assistant', 'content': json.dumps(action, ensure_ascii=False)})
            messages.append({'role': 'user',
                             'content': 'action 必须是 %s 之一，或 final。'
                                        % ' / '.join(_AGENT_TOOL_NAMES)})
            if protocol_errors >= 2:
                break
            continue

        args = action.get('args') or {}
        result = _agent_dispatch(name, args)
        tool_results.append({'step': step, 'tool': name, 'args': args, 'result': result})
        steps.append({'step': step, 'tool': name,
                      'args': _agent_step_args(name, args),
                      'summary': _agent_step_summary(name, result)})
        yield {'type': 'tool', 'step': step, 'tool': name,
               'summary': _agent_step_summary(name, result)}

        for p in (result.get('products') or []):
            if p.get('id'):
                name_by_id[str(p['id'])] = p.get('name') or ''
        if name == 'filter_by_constraints' and not result.get('error'):
            filter_used = True
            eligible_ids = {p['id'] for p in (result.get('eligible') or [])}
            for p in (result.get('eligible') or []):
                name_by_id.setdefault(p['id'], p.get('name') or '')

        messages.append({'role': 'assistant', 'content': json.dumps(action, ensure_ascii=False)})
        messages.append({'role': 'user',
                         'content': '工具结果：' + json.dumps(result, ensure_ascii=False)[:8000]})

    fallback = _agent_fallback_answer(tool_results)
    yield {'type': 'final', 'answer': fallback, 'steps': steps,
           'eligible_ids': sorted(eligible_ids),
           'degraded': True, 'elapsed': round(time.time() - started, 2),
           'reason': '达到步数或时长上限，已返回已完成的事实'}


@api_compare_bp.route('/admin/api/compare/agent/run', methods=['POST'])
def api_compare_agent_run():
    """对比智能体：自然语言驱动，工具只读，输出逐条溯源。"""
    data = request.get_json(silent=True) or {}
    query = str(data.get('query') or '').strip()
    if not query:
        return jsonify({'error': '请输入需求描述'}), 400
    if len(query) > 500:
        return jsonify({'error': '需求描述请控制在 500 字以内'}), 400

    user = current_user()
    uid = (user or {}).get('id') or 'anon'
    if not _agent_rate_ok(uid):
        return jsonify({'error': '智能体调用过于频繁（每小时 6 次），请稍后再试'}), 429

    scenario = (data.get('scenario') or 'general').strip()
    if scenario not in ('general', 'train', 'infer', 'edge'):
        scenario = 'general'

    ids = _agent_clean_ids(data.get('ids') or [])
    session_id = str(data.get('session_id') or '').strip()
    if not session_id:
        session_id = 's-' + os.urandom(6).hex()
    session = _agent_session_get(session_id)

    constraints = _compare_normalize_constraints(data.get('constraints') or {})
    if session:
        ids = ids or list(session.get('ids') or [])
        merged = dict(session.get('constraints') or {})
        merged.update(constraints)
        constraints = merged

    run_id = 'r-' + os.urandom(6).hex()

    def generate():
        final_event = None
        try:
            yield 'data: ' + json.dumps({'type': 'session', 'run_id': run_id,
                                         'session_id': session_id,
                                         'ids': ids, 'constraints': constraints},
                                        ensure_ascii=False) + '\n\n'
            for event in _agent_run(query, ids, constraints, scenario, session, uid):
                if event.get('type') == 'final':
                    final_event = event
                yield 'data: ' + json.dumps(event, ensure_ascii=False) + '\n\n'
        except Exception as exc:  # noqa: BLE001
            yield 'data: ' + json.dumps({'type': 'error',
                                         'error': '智能体执行失败：%s' % exc},
                                        ensure_ascii=False) + '\n\n'

        eligible = (final_event or {}).get('eligible_ids') or []
        # 本轮实际生效的约束（含 agent 从自然语言推导的部分）写入会话，供下一轮增量修改
        applied = dict(constraints or {})
        for step_info in reversed((final_event or {}).get('steps') or []):
            step_args = step_info.get('args') or {}
            if step_info.get('tool') == 'filter_by_constraints' and step_args.get('constraints'):
                applied = step_args['constraints']
                break
        _agent_session_save(session_id, {
            'ids': ids,
            'constraints': applied,
            'eligible': eligible,
            'updated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        })
        _agent_trace_write({
            'run_id': run_id,
            'session_id': session_id,
            'uid': uid,
            'query': query,
            'ids': ids,
            'constraints': constraints,
            'scenario': scenario,
            'steps': (final_event or {}).get('steps') or [],
            'degraded': bool((final_event or {}).get('degraded')),
            'elapsed': (final_event or {}).get('elapsed'),
            'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        })

    return Response(stream_with_context(generate()), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


def _perf_calc_cards(dev, biz):
    """按业务参数推算所需设备（卡）数量。

    基于实测的单卡 QPS / 单卡并发 / 单卡吞吐，取各约束所需卡数的上限。
    返回 (cards, reason)；无实测数据返回 (None, 原因)。
    """
    if dev.get('source') != '实测':
        return (None, '无实测数据，无法推算设备数量')

    total_cards = dev.get('total_cards') or 1
    per_card_qps = (dev.get('qps') or 0) / total_cards if dev.get('qps') else None
    per_card_conc = (dev.get('concurrency') or 0) / total_cards if dev.get('concurrency') else None

    need = []
    qps = biz.get('qps')
    if qps and per_card_qps:
        c = max(1, int(-(-qps // per_card_qps)))  # ceil
        need.append(('QPS', c))
    conc = biz.get('concurrency')
    if conc and per_card_conc:
        c = max(1, int(-(-conc // per_card_conc)))
        need.append(('并发', c))

    if not need:
        return (None, '未提供 QPS/并发约束，无法推算设备数量')

    cards = max(c for _, c in need)
    labels = '、'.join(f"{k}需{c}卡" for k, c in need)
    # 模型部署约束：实测基线卡数即该模型在该设备上拉起服务所需的最小卡数。
    # 仅按性能推算可能给出不现实的低卡数（如超大模型推成 1 卡），须以基线卡数为下限。
    min_cards = int(total_cards) if total_cards else 1
    if cards < min_cards:
        cards = min_cards
        return (cards, f"按{labels}推算需{cards}卡，但 {total_cards} 卡为模型部署基线（最小拉起卡数），按实际部署取 {cards} 卡")
    return (cards, f"按{labels}推算，建议 {cards} 卡（{total_cards} 卡基线换算）")


def _perf_fusion_cards(model_entry, biz, repo=None, precision='int8'):
    """估算兜底：用 gpu-hardware-compare 引擎按显存三约束推卡数。

    model_entry: model-params.json 单条；biz: 业务参数 dict。
    返回 {'source': '估算', 'plan': [...], 'card_reason': str}；引擎异常时返回空估算。
    """
    try:
        import importlib.util
        hw_path = os.path.join(repo or str(BASE_DIR), 'skills', 'gpu-hardware-compare', 'hw_compare.py')
        spec = importlib.util.spec_from_file_location('_fusion_hw', hw_path)
        eng = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(eng)

        active = model_entry.get('activeParams')
        if active is None:
            active = model_entry.get('totalParams')
        if not active:
            return {'source': '估算', 'plan': [], 'card_reason': '模型参数量缺失，无法估算'}

        # 组装模型字典（有结构时用真实 KV，否则引擎走经验比例）
        model = {
            'name': model_entry.get('name') or model_entry.get('modelCode') or '',
            'active': active,
            'total': model_entry.get('totalParams') or active,
            'layers': model_entry.get('layers'),
            'kvHeads': model_entry.get('kvHeads'),
            'headDim': model_entry.get('headDim'),
        }
        in_len = biz.get('input_len') or 0
        out_len = biz.get('output_len') or 0
        qps = biz.get('qps') or 0
        result = eng.recommend_cards(model, precision, in_len, out_len, qps, repo or str(BASE_DIR))
        plans = result.get('plans', [])
        if not plans:
            return {'source': '估算', 'plan': [], 'card_reason': '估算未产出可行方案（可能超出单集群上限）'}
        best = plans[0]
        card_reason = ('估算（显存三约束）：推荐 %s × %s 卡，总显存需求约 %sGB，成本约 %s 万'
                       % (best['gpu'], best['cards'], round(result.get('total_vram_gb', 0), 1),
                          round(best['cost_cny'] / 10000, 1)))
        return {'source': '估算', 'plan': plans, 'card_reason': card_reason,
                'best': best, 'total_vram_gb': result.get('total_vram_gb')}
    except Exception as e:  # noqa: BLE001 - 估算失败不阻断
        return {'source': '估算', 'plan': [], 'card_reason': '估算引擎异常: %s' % e}


def _perf_requirement_candidates(items, biz, hardware, top_n=6, repo=None, model_params=None):
    """需求驱动的规则引擎初筛：返回满足度最好的候选模型及其最优设备。

    融合策略（方案③）：有实测用实测，无实测用 Skill 估算兜底。
    - 有实测的模型：选单卡吞吐最高的设备为代表，做满足度评估与实测卡数推算，并附加估算方案。
    - 无实测数据的模型（来自 model-params 参数库）：用 gpu-hardware-compare 引擎估算兜底。
    返回统一候选列表（每条含 device.source = 实测|估算）。
    """
    # 按模型聚合实测记录
    models = {}
    for it in items:
        m = str(it.get('model', '')).strip()
        if not m:
            continue
        models.setdefault(m, []).append(it)

    cands = []
    for m, group in models.items():
        best = None
        best_tps = -1
        for it in group:
            tps = it.get('per_card_e2e_tps') or it.get('e2e_tps') or 0
            if tps > best_tps:
                best_tps = tps
                best = it
        if best is None:
            continue
        prod = best.get('product') or '未标注产品'
        dev = {
            'product': prod,
            'display': _perf_clean_dev_name(prod),
            'memory': _perf_hw_memory(prod, hardware),
            'source': '实测',
            'total_cards': best.get('total_cards'),
            'concurrency': best.get('concurrency'),
            'ttft_ms': best.get('ttft_ms'),
            'tpot_ms': best.get('tpot_ms'),
            'output_tps': best.get('output_tps'),
            'per_card_e2e_tps': best.get('per_card_e2e_tps'),
            'e2e_tps': best.get('e2e_tps'),
            'qps': best.get('qps'),
            'avg_input': best.get('avg_input'),
            'avg_output': best.get('avg_output'),
        }
        _perf_attach_device_ref(dev)
        level, reasons, advice = _perf_satisfy(dev, biz)
        cards, card_reason = _perf_calc_cards(dev, biz)
        # 附加估算方案（融合：实测为主，估算作补充对比）
        entry = None
        if model_params:
            entry = _perf_find_model_param(model_params, m)
        fusion = _perf_fusion_cards(entry or {}, biz, repo) if model_params else None
        cands.append({
            'model': m,
            'device': dev,
            'satisfy_level': level,
            'reasons': reasons,
            'advice': advice,
            'cards': cards,
            'card_reason': card_reason,
            'fusion': fusion,
            'records': len(group),
        })

    # 估算兜底：从全球模型参数库补充「无实测但满足需求」的模型
    if model_params and len(cands) < top_n:
        cands = _perf_estimate_fallback_candidates(cands, model_params, biz, repo, top_n)

    # 排序：优先满足「需求输入长度」的模型（上下文覆盖），再满足 > 临界 > 无数据 > 不满足，同级按单卡吞吐降序。
    # 目的：让不同输入长度/场景产生不同推荐，避免始终推荐同一短对话模型。
    rank = {'满足': 0, '临界': 1, '无数据': 2, '不满足': 3}
    need_in = biz.get('input_len')
    def _tps(c):
        return (c['device'].get('per_card_e2e_tps') or c['device'].get('e2e_tps') or 0)
    def _req_key(c):
        tps = _tps(c)
        lvl = rank.get(c['satisfy_level'], 4)
        if not need_in:
            return (0.0, lvl, -tps)
        ctx = _perf_model_context(model_params, c['model'])
        if ctx:
            # 能覆盖需求长度 → gap=0；覆盖不足 → 按缺口比例惩罚
            gap = 0.0 if ctx >= need_in else min(1.0, (need_in - ctx) / need_in)
        else:
            # 上下文未知：视为无法确认覆盖，排在「明确能覆盖」之后
            gap = 0.5
        return (gap, lvl, -tps)
    cands.sort(key=_req_key)
    return cands[:top_n]


def _perf_model_context(model_params, model):
    """返回模型的最大上下文长度（tokens）；查不到或无效时返回 None。

    用于需求驱动选型时评估「该模型能否覆盖业务输入长度」，从而让长上下文
    需求优先推荐长上下文模型，避免始终推荐同一短对话模型。
    """
    if not model_params:
        return None
    entry = _perf_find_model_param(model_params, model)
    if not entry:
        return None
    ctx = entry.get('context')
    try:
        ctx = int(ctx)
    except (TypeError, ValueError):
        return None
    return ctx if ctx and ctx > 0 else None


def _perf_find_model_param(model_params, model):
    """在 model-params 数据中按 modelCode/name 匹配模型参数条目（大小写不敏感）。"""
    items = model_params.get('models', model_params) if isinstance(model_params, dict) else model_params
    target = re.sub(r'[\s\-_.]+', '', str(model or '').lower())
    for m in items or []:
        if not m:
            continue
        if re.sub(r'[\s\-_.]+', '', str(m.get('modelCode') or '').lower()) == target \
                or re.sub(r'[\s\-_.]+', '', str(m.get('name') or '').lower()) == target:
            return m
    return None


def _perf_estimate_fallback_candidates(cands, model_params, biz, repo, top_n):
    """估算兜底：当实测候选不足时，从 model-params 挑选若干模型用估算补足。

    优先选「有参数量且与业务场景规模匹配」的模型；仅附加估算方案，不做满足度判定。
    """
    items = model_params.get('models', model_params) if isinstance(model_params, dict) else model_params
    # 已覆盖的模型名
    covered = set(c['model'].lower() for c in cands)
    # 挑有参数量、且未被覆盖的模型；totalParams 单位为 B（如 40=40B），
    # 过滤掉 <1B 的 embedding/encoder 小模型（不适合做生成服务候选），
    # 优先取 1B~100B 的中小规模 LLM（估算更可信），按总参数升序补足。
    candidates = []
    for m in items or []:
        if not m:
            continue
        name = (m.get('name') or m.get('modelCode') or '').strip()
        if not name or name.lower() in covered:
            continue
        total = m.get('totalParams')
        if total is None or total < 1:
            continue
        candidates.append(m)
    # 按总参数升序取前 top_n - len(cands) 个，作为估算兜底候选
    candidates.sort(key=lambda x: x.get('totalParams') or 1e18)
    for entry in candidates[:max(0, top_n - len(cands))]:
        name = (entry.get('name') or entry.get('modelCode') or '').strip()
        fusion = _perf_fusion_cards(entry, biz, repo)
        dev = {
            'product': '（估算）',
            'display': name,
            'memory': '',
            'source': '估算',
            'total_cards': None,
            'concurrency': None,
            'ttft_ms': None,
            'tpot_ms': None,
            'output_tps': None,
            'per_card_e2e_tps': None,
            'e2e_tps': None,
            'qps': None,
            'avg_input': None,
            'avg_output': None,
        }
        cands.append({
            'model': name,
            'device': dev,
            'satisfy_level': '无数据',
            'reasons': ['暂无该模型实测性能数据，以下为估算方案，建议 POC 实测校准'],
            'advice': ['建议先实测验证估算吞吐与显存，再确定采购方案'],
            'cards': (fusion.get('best') or {}).get('cards'),
            'card_reason': fusion.get('card_reason'),
            'fusion': fusion,
            'records': 0,
        })
    return cands


@api_compare_bp.route('/admin/api/performance/recommend-by-requirement', methods=['POST'])
def api_perf_recommend_by_requirement():
    """需求驱动选型：根据业务需求推荐具体模型 + 设备 + 设备数量。

    规则引擎初筛候选（满足度 + 卡数推算），再由 LLM 做最终解读与确认。
    """
    data = request.get_json(silent=True) or {}

    def _num(k):
        v = data.get(k)
        if v in (None, ''):
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    biz = {
        'input_len': _num('input_len'),
        'output_len': _num('output_len'),
        'concurrency': _num('concurrency'),
        'qps': _num('qps'),
        'max_ttft': _num('max_ttft'),
    }
    scene = (data.get('scene') or '').strip()
    mem_pref = (data.get('memory') or '').strip()

    if not any(v is not None for v in biz.values()) and not scene:
        return jsonify({'error': '请至少提供业务参数或场景描述'}), 400

    data_perf = load_performance()
    items = data_perf.get('items', [])
    if not items:
        return jsonify({'error': '暂无性能数据，无法选型'}), 400

    hardware = load_json_cached(DATA_DIR / 'hardware.json') or []
    # 融合选型：有实测用实测，无实测用 Skill 估算兜底（传入 repo + 全球模型参数库）
    model_params = load_model_params()
    cands = _perf_requirement_candidates(items, biz, hardware, top_n=6,
                                         repo=str(BASE_DIR), model_params=model_params)
    if not cands:
        return jsonify({'error': '未找到匹配的模型数据（无实测且无法估算）'}), 404

    # 规则引擎结果 → LLM 解读
    cfg = load_quote_config()
    has_llm = bool(cfg.get('enabled', True)) and bool((cfg.get('llm') or {}).get('base_url')) and bool((cfg.get('llm') or {}).get('model'))

    if has_llm:
        cand_lines = []
        for c in cands:
            d = c['device']
            # 附上模型上下文长度，供 LLM 判断输入长度匹配（长输入需求选长上下文模型）
            ctx = _perf_model_context(model_params, c['model'])
            ctx_txt = f"，上下文≈{ctx} tokens" if ctx else "，上下文未知"
            cand_lines.append(
                f"- 模型「{c['model']}」→ 设备 {d['display'] or d['product']}"
                f"（显存 {d.get('memory') or '未知'}，{c['records']} 条实测）{ctx_txt}"
                f"：满足度=「{c['satisfy_level']}」"
                f"，推算设备数量：{c['cards'] if c['cards'] else '无法推算'}（{c['card_reason'] or ''}）"
                + (f"，理由：{'；'.join(c['reasons'])}" if c['reasons'] else '')
            )
        system_prompt = (
            '你是昇腾服务器售前选型专家。系统已根据业务需求，用规则引擎从有实测数据的模型中'
            '初筛出若干候选（含推荐设备与推算的设备数量）。你的任务是：从候选模型中挑选最适合'
            '该业务需求的具体模型，给出推荐设备与设备数量，并做售前解读。\n'
            '只输出一个 JSON 对象，不要输出任何其他文字。JSON 格式：\n'
            '{"recommend": "推荐的具体模型名称（必须严格等于下方候选模型之一，若都不合适填 null）", '
            '"device": "推荐设备名称（来自该模型对应的设备）", '
            '"cards": 建议设备数量（整数，参考规则引擎推算值，允许微调；无法确定填 null）, '
            '"confidence": "高|中|低", '
            '"scene_fit": "该模型适合在什么业务场景下使用（结合用户填写的场景说明），例如适合做多轮客服/代码补全/长文档问答等，1-2句", '
            '"rationale": "模型选型理由：为什么选这个模型而不是其他候选，重点讲模型能力与该业务需求的匹配点（如长上下文、低时延、高吞吐、显存占用等），不要只罗列性能数字，1-3句", '
            '"summary": "面向客户的选型解读（120字内：综合场景适配+选型理由+是否满足业务，一句话讲清为什么选它）", '
            '"risk": "主要风险或注意事项（无则填空字符串）", '
            '"advice": "下一步建议（如扩容、实测验证、显存选择等）"}\n'
            '要求：\n'
            '1. recommend 必须严格等于下方候选模型名称之一，不要加前后缀。\n'
            '2. 结论必须同时说明「该模型用在什么场景」和「为什么选它（选型理由）」，不要只描述性能表现。\n'
            '3. 结合业务参数（并发/QPS/时延/输入输出长度）与显存偏好判断，而非只看满足度标签。\n'
            '4. 规则引擎已判「不满足」的模型一般不应作为首选，除非它是最接近且可扩容的选项。\n'
            '5. cards 优先采用规则引擎推算值，除非你有明确依据才调整。\n'
            '6. 若业务输入长度很大，优先选「上下文」能覆盖输入长度的模型（候选行标注了上下文 tokens），'
            '不要选上下文小于输入长度的短对话模型。'
        )
        user_content = (
            f"业务需求：场景「{scene or '通用'}」；输入长度 {biz.get('input_len') or '不限'}；"
            f"输出长度 {biz.get('output_len') or '不限'}；并发 {biz.get('concurrency') or '不限'}；"
            f"QPS {biz.get('qps') or '不限'}；首token时延上限 {biz.get('max_ttft') or '不限'}ms；"
            f"显存偏好 {mem_pref or '不限'}。\n"
            f"候选模型与规则引擎初筛结果：\n" + '\n'.join(cand_lines)
        )
        try:
            llm_result = _call_llm_json(system_prompt, user_content, cfg)
        except ValueError as e:
            llm_result = None
            llm_err = str(e)
        except Exception as e:
            llm_result = None
            llm_err = f'调用大模型失败: {e}'
    else:
        llm_result = None
        llm_err = 'LLM 未配置，仅返回规则引擎结果'

    # 组装最终候选列表（含规则引擎结果）
    final_cands = []
    for c in cands:
        final_cands.append({
            'model': c['model'],
            'device': c['device']['display'] or c['device']['product'],
            'product': c['device']['product'],
            'memory': c['device']['memory'],
            'source': c['device']['source'],
            'satisfy_level': c['satisfy_level'],
            'reasons': c['reasons'],
            'advice': c['advice'],
            'cards': c['cards'],
            'card_reason': c['card_reason'],
            'total_cards_baseline': c['device']['total_cards'],
            'per_card_tps': c['device'].get('per_card_e2e_tps'),
            'e2e_tps': c['device'].get('e2e_tps'),
            'ttft_ms': c['device'].get('ttft_ms'),
            'concurrency': c['device'].get('concurrency'),
            'fusion': c.get('fusion'),
            'records': c['records'],
        })

    return jsonify({
        'candidates': final_cands,
        'llm': llm_result,
        'llm_available': has_llm,
        'llm_error': None if has_llm and llm_result else (llm_err if has_llm else None),
    })



