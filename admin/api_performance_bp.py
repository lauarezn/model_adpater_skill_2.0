"""
api_performance - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, sys, time, threading, uuid
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR
from admin.api_quote_bp import load_quote_config, _extract_json_object, _cn_upper_amount

api_performance_bp = Blueprint('api_performance', __name__)

# ============ 模型性能查询 ============

PERFORMANCE_FILE = DATA_DIR / 'performance.json'
# Excel 源数据目录（A 方式：本地路径导入）
PERF_SRC_DIR = BASE_DIR / 'data_preformce_data'
# 标准化后的性能记录字段（页面展示用）
PERF_METRIC_FIELDS = [
    'ttft_ms', 'ttft_p90', 'tpot_ms', 'tpot_p90', 'e2e_s',
    'output_tps', 'per_card_output_tps', 'e2e_tps', 'per_card_e2e_tps',
    'qps', 'qpm',
]

_perf_cache = {'mtime': None, 'data': None}


def load_performance(force=False):
    """读取性能数据（带 mtime 缓存）。文件不存在时返回空结构。"""
    mtime = PERFORMANCE_FILE.stat().st_mtime if PERFORMANCE_FILE.exists() else 0
    if _perf_cache['data'] is None or force or _perf_cache['mtime'] != mtime:
        data = load_json(PERFORMANCE_FILE)
        if not isinstance(data, dict) or not isinstance(data.get('items'), list):
            data = {'source': '昇腾推理性能基线合集', 'updated_at': '', 'total': 0, 'items': []}
        _perf_cache['mtime'] = mtime
        _perf_cache['data'] = data
    return _perf_cache['data']


def save_performance(data):
    """保存性能数据并刷新缓存。"""
    save_json(PERFORMANCE_FILE, data)
    _perf_cache['mtime'] = PERFORMANCE_FILE.stat().st_mtime if PERFORMANCE_FILE.exists() else 0
    _perf_cache['data'] = data


def _perf_next_id(items):
    """生成下一个自增 id（perf-N）。"""
    mx = 0
    for it in items:
        m = re.search(r'(\d+)$', str(it.get('id', '')))
        if m:
            mx = max(mx, int(m.group(1)))
    return f'perf-{mx + 1}'


def _perf_clean_rec(rec):
    """清洗单条性能记录：只保留白名单字段、数值字段转 float/None。"""
    allowed = {'id', 'model', 'framework', 'product', 'scenario', 'hardware', 'topology',
               'total_cards', 'data_format', 'avg_input', 'avg_output', 'prefix_cache',
               'concurrency', 'max_concurrency', 'req_rate', 'version', 'parallel',
               'source_file', 'source_sheet', 'note',
               'avg_input_raw', 'avg_output_raw'}
    allowed |= set(PERF_METRIC_FIELDS)
    out = {}
    for k, v in (rec or {}).items():
        if k not in allowed:
            continue
        if k in PERF_METRIC_FIELDS or k in ('total_cards', 'avg_input', 'avg_output',
                                            'prefix_cache', 'concurrency', 'max_concurrency', 'req_rate'):
            try:
                out[k] = None if v in (None, '') else float(v)
            except (TypeError, ValueError):
                out[k] = None
        else:
            out[k] = None if v is None else str(v).strip()
    return out


@api_performance_bp.route('/admin/api/performance/sources')
def api_perf_sources():
    """后台：扫描本地 Excel 源目录，返回各文件的导入状态。"""
    sources = []
    if PERF_SRC_DIR.is_dir():
        for f in sorted(PERF_SRC_DIR.glob('*.xlsx')):
            try:
                mtime = datetime.fromtimestamp(f.stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S')
                size = f.stat().st_size
            except OSError:
                mtime, size = '', 0
            sources.append({
                'name': f.name,
                'path': str(f),
                'size': size,
                'mtime': mtime,
            })
    data = load_performance()
    # 统计每个源文件已导入的记录数
    count_by_file = {}
    for it in data.get('items', []):
        sf = it.get('source_file') or ''
        count_by_file[sf] = count_by_file.get(sf, 0) + 1
    for s in sources:
        s['imported'] = count_by_file.get(s['name'], 0)
    return jsonify({
        'sources': sources,
        'total': data.get('total', 0),
        'updated_at': data.get('updated_at', ''),
    })


@api_performance_bp.route('/admin/api/performance/import', methods=['POST'])
def api_perf_import():
    """导入性能数据。

    方式 A：request.json['path'] —— 本地 data_preformce_data 目录下的 xlsx 路径
    方式 B：multipart 上传文件字段 file —— 浏览器上传 xlsx
    """
    data = load_performance()
    items = data.get('items', [])

    # 方式 B：multipart 上传
    if 'file' in request.files:
        up = request.files['file']
        if not up or not up.filename:
            return jsonify({'error': '未选择文件'}), 400
        if not up.filename.lower().endswith('.xlsx'):
            return jsonify({'error': '仅支持 .xlsx 文件'}), 400
        tmp = DATA_DIR / ('_upload_' + up.filename)
        try:
            up.save(str(tmp))
            recs = _parse_perf_xlsx(str(tmp), up.filename)
        except Exception as e:
            return jsonify({'error': f'解析失败: {e}'}), 400
        finally:
            if tmp.exists():
                tmp.unlink()
        full = (request.form.get('mode') or '').strip().lower() == 'full'
        return _merge_perf_import(recs, up.filename, full=full)

    # 方式 A：本地路径导入
    body = request.get_json(silent=True) or {}
    path = (body.get('path') or '').strip()
    if not path:
        return jsonify({'error': '请提供本地文件路径（path）或上传文件'}), 400
    p = Path(path)
    # 允许绝对路径或相对项目根的 data_preformce_data/*.xlsx
    if not p.is_absolute():
        p = BASE_DIR / p
    if not p.exists() or not p.is_file():
        return jsonify({'error': f'文件不存在: {p}'}), 404
    if p.suffix.lower() != '.xlsx':
        return jsonify({'error': '仅支持 .xlsx 文件'}), 400
    try:
        recs = _parse_perf_xlsx(str(p), p.name)
    except Exception as e:
        return jsonify({'error': f'解析失败: {e}'}), 400
    full = (body.get('mode') or '').strip().lower() == 'full'
    return _merge_perf_import(recs, p.name, full=full)


def _parse_perf_xlsx(path, display_name):
    """调用解析脚本的核心函数，解析单个 xlsx 为标准化记录列表。"""
    # 复用 scripts/parse_performance.py 的解析逻辑（避免重复实现）
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'parse_performance_mod', str(BASE_DIR / 'scripts' / 'parse_performance.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.parse_file(Path(path))


def _merge_perf_import(recs, file_name, full=False):
    """合并导入记录到 performance.json（按关键字段去重）并返回统计。

    full=False：增量合并，已存在的记录跳过，只新增。
    full=True：全量重导，清空现有记录后用 recs 重建。
    """
    if not recs:
        return jsonify({'error': '未解析到有效数据记录'}), 422
    data = load_performance()
    items = [] if full else data.get('items', [])
    seen = set()
    for it in items:
        key = (str(it.get('model')), str(it.get('product')), str(it.get('scenario')),
               it.get('avg_input'), it.get('avg_output'), it.get('total_cards'),
               it.get('ttft_ms'), it.get('output_tps'),
               str(it.get('source_file')), str(it.get('source_sheet')))
        seen.add(key)
    added = 0
    for rec in recs:
        key = (rec['model'], rec['product'], rec['scenario'],
               rec['avg_input'], rec['avg_output'], rec.get('total_cards'),
               rec.get('ttft_ms'), rec.get('output_tps'),
               file_name, rec['source_sheet'])
        if key in seen:
            continue
        seen.add(key)
        rec['id'] = _perf_next_id(items)
        rec['source_file'] = file_name
        items.append(rec)
        added += 1
    data['items'] = items
    data['total'] = len(items)
    data['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    save_performance(data)
    return jsonify({'success': True, 'added': added, 'total': len(items)})


@api_performance_bp.route('/admin/api/performance/items')
def api_perf_items():
    """后台：性能记录列表（支持搜索与分页）。"""
    data = load_performance()
    items = data.get('items', [])
    q = (request.args.get('q') or '').strip().lower()
    page = _parse_int(request, 'page', 1, min_val=1)
    page_size = _parse_int(request, 'page_size', 20, min_val=1, max_val=200)
    if q:
        items = [it for it in items if q in str(it.get('model', '')).lower()
                 or q in str(it.get('product', '')).lower()
                 or q in str(it.get('framework', '')).lower()]
    total = len(items)
    start = (page - 1) * page_size
    return jsonify({
        'items': items[start:start + page_size],
        'total': total,
        'page': page,
        'page_size': page_size,
    })


@api_performance_bp.route('/admin/api/performance/items', methods=['POST'])
def api_perf_item_create():
    """后台：新增单条性能记录。"""
    data = load_performance()
    items = data.get('items', [])
    rec = _perf_clean_rec(request.get_json(silent=True) or {})
    if not rec.get('model'):
        return jsonify({'error': '模型名称不能为空'}), 400
    rec['id'] = _perf_next_id(items)
    rec['source_file'] = rec.get('source_file') or '手动添加'
    items.append(rec)
    data['items'] = items
    data['total'] = len(items)
    data['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    save_performance(data)
    return jsonify({'success': True, 'item': rec})


@api_performance_bp.route('/admin/api/performance/items/<perf_id>', methods=['PUT'])
def api_perf_item_update(perf_id):
    """后台：修改单条性能记录。"""
    data = load_performance()
    items = data.get('items', [])
    for it in items:
        if it.get('id') == perf_id:
            patch = _perf_clean_rec(request.get_json(silent=True) or {})
            # 保留 id / source_file / source_sheet 不被覆盖
            patch.pop('id', None)
            patch.pop('source_file', None)
            patch.pop('source_sheet', None)
            it.update(patch)
            data['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            save_performance(data)
            return jsonify({'success': True, 'item': it})
    return jsonify({'error': f'未找到记录 {perf_id}'}), 404


@api_performance_bp.route('/admin/api/performance/items/<perf_id>', methods=['DELETE'])
def api_perf_item_delete(perf_id):
    """后台：删除单条性能记录。"""
    data = load_performance()
    items = data.get('items', [])
    new_items = [it for it in items if it.get('id') != perf_id]
    if len(new_items) == len(items):
        return jsonify({'error': f'未找到记录 {perf_id}'}), 404
    data['items'] = new_items
    data['total'] = len(new_items)
    data['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    save_performance(data)
    return jsonify({'success': True})


@api_performance_bp.route('/admin/api/performance/filters')
def api_perf_filters():
    """返回筛选项可选值（模型/框架/版本/产品组合/场景/数据格式/卡数）。"""
    data = load_performance()
    items = data.get('items', [])
    def _uniq(field):
        return sorted({str(it.get(field)).strip() for it in items if it.get(field)})
    cards = sorted({int(it['total_cards']) for it in items
                    if it.get('total_cards') is not None and int(it['total_cards']) > 0})
    return jsonify({
        'models': _uniq('model'),
        'frameworks': _uniq('framework'),
        'versions': _uniq('version'),
        'products': _uniq('product'),
        'scenarios': _uniq('scenario'),
        'data_formats': _uniq('data_format'),
        'cards': cards,
    })


@api_performance_bp.route('/admin/api/performance/query')
def api_perf_query():
    """性能查询（页面使用）：按筛选条件返回匹配记录。"""
    data = load_performance()
    items = data.get('items', [])
    args = request.args

    def _match(it, field, arg_key):
        val = (args.get(arg_key) or '').strip()
        if not val:
            return True
        return str(it.get(field, '')).strip() == val

    def _num_range(it, field, arg_min, arg_max):
        v = it.get(field)
        if v is None:
            return True
        lo = args.get(arg_min)
        hi = args.get(arg_max)
        if lo not in (None, ''):
            try:
                if v < float(lo):
                    return False
            except ValueError:
                pass
        if hi not in (None, ''):
            try:
                if v > float(hi):
                    return False
            except ValueError:
                pass
        return True

    filtered = [
        it for it in items
        if _match(it, 'model', 'model')
        and _match(it, 'framework', 'framework')
        and _match(it, 'version', 'version')
        and _match(it, 'product', 'product')
        and _match(it, 'scenario', 'scenario')
        and _match(it, 'data_format', 'data_format')
        and _match(it, 'total_cards', 'cards')
        and _num_range(it, 'avg_input', 'min_in', 'max_in')
        and _num_range(it, 'avg_output', 'min_out', 'max_out')
    ]
    return jsonify({'total': len(filtered), 'items': filtered})


# ============ 售前选型：模型→推荐设备 + 业务满足度评估 ============

# 显存判定：product / 设备名中包含的关键词 → 显存标注
_MEM_32G_KEYWORDS = ('32g', '32 g', 'w8a8 32', '32gb')
_MEM_64G_KEYWORDS = ('64g', '64 g', 'w8a8 64', '64gb')
# models-lite.recommendedHardware 中的噪声默认值，不作为有效推荐
_REC_NOISE = {'Atlas 800T A3', 'Atlas 系列硬件', 'Ascend C', 'Ascend AI处理器',
              'Ascend 实测确认', 'Atlas A2', 'Ascend NPU model', 'Ascend Model Agent'}


def _perf_valid_official_hw(value):
    """判断 models-lite.recommendedHardware 是否为有效的官方推荐硬件名。

    仅接受以 Atlas 开头、且不含 GitHub 项目噪声（路径分隔符 /、Star/Fork、README 等）的干净硬件名。
    """
    v = (value or '').strip()
    if not v or not v.startswith('Atlas'):
        return False
    if v in _REC_NOISE:
        return False
    noise = ('/', 'Star', 'Fork', 'README', 'Pull', 'Issue', '代码', '项目', '仓库', '部署', '验证', '生态')
    if any(n in v for n in noise):
        return False
    # 过长或过短视为异常
    if not (3 <= len(v) <= 40):
        return False
    return True


def _perf_dev_memory(product):
    """根据产品组合字符串粗判显存（32G/64G/未知）。"""
    p = (product or '').lower()
    if any(k in p for k in _MEM_64G_KEYWORDS):
        return '64G'
    if any(k in p for k in _MEM_32G_KEYWORDS):
        return '32G'
    if '300idu' in p or '300i duo' in p:
        return '48/96G'
    return ''


def _perf_clean_dev_name(product):
    """规整产品组合名，去掉 W8A8 等格式后缀，便于展示。"""
    p = str(product or '').strip()
    for suf in (' w8a8sc', ' W8A8SC', ' w8a8', ' W8A8', ' w8a8s', ' W8A8S'):
        p = p.replace(suf, '')
    return p.strip()


def _perf_pick_representative(group):
    """从同一产品组合的多条记录中选一条代表性记录（优先典型输入输出 + 高并发）。"""
    if not group:
        return None
    # 优先 1024/1024 或 2048/2048 的典型测试点
    def score(it):
        ai = it.get('avg_input') or 0
        ao = it.get('avg_output') or 0
        s = 0
        if ai in (1024, 2048) and ao in (1024, 2048):
            s += 100
        s += (it.get('concurrency') or 0)
        return s
    return max(group, key=score)


def _perf_hw_memory(prod, hardware):
    """先从产品名关键词判定显存，再从硬件库按名称匹配兜底。"""
    mem = _perf_dev_memory(prod)
    if mem:
        return mem
    pl = (prod or '').lower()
    # 归一化：去掉空格/分隔符便于匹配硬件名
    norm = re.sub(r'[\s_\-/]+', '', pl)
    for h in hardware:
        name = re.sub(r'[\s_\-/]+', '', str(h.get('name', '')).lower())
        if not name:
            continue
        if name in norm or norm in name or norm.split('w8a8')[0] in name:
            m = str(h.get('memory') or '')
            if '64g' in m.lower() or '64 g' in m.lower():
                return '64G'
            if '32g' in m.lower() or '32 g' in m.lower():
                return '32G'
            if '48' in m or '96' in m:
                return '48/96G'
            break
    return ''


def _perf_norm_name(s):
    """归一化模型名用于模糊匹配：去大小写、空格、连字符、点、下划线。

    使 'Qwen2.5-72B-Instruct' 能匹配 'Qwen2.5-72B'，'deepseek v4 flash' 能匹配
    'DeepSeek-V4-Flash'，避免用户带精度后缀/变体输入时匹配失败导致无推荐设备。
    """
    return re.sub(r'[\s\-_.]+', '', str(s or '')).lower()


_DEVICE_ALIAS_FILE = DATA_DIR / 'device-alias.json'


def _perf_device_norm(name):
    """把实测/选型里的设备写法归一化成别名表 key。

    处理：外层引号、'NPU：.../CPU：.../OS：...' 多行写法（只取 NPU 行）、
    'Atalas' 拼写错误、空格/连字符/括号差异。
    """
    text = str(name or '').lower()
    text = text.replace('"', '').replace('“', '').replace('”', '')
    if 'npu' in text:
        text = text.split('npu', 1)[1]
    if 'cpu' in text:
        text = text.split('cpu', 1)[0]
    text = text.replace('atalas', 'atlas').replace('atlas', '')
    return re.sub(r'[^a-z0-9]+', '', text)


def load_device_alias():
    return load_json_cached(_DEVICE_ALIAS_FILE) or {}


def resolve_device(name):
    """设备写法 → 全球参数库规范机型 id（族级/推测映射会带 confidence 与 note）。"""
    key = _perf_device_norm(name)
    alias = load_device_alias()
    hit = (alias.get('aliases') or {}).get(key)
    if not hit:
        for p in alias.get('patterns') or []:
            if p.get('match') and p['match'] in key:
                hit = p
                break
    if not hit:
        return {'input': name, 'key': key, 'canonical_id': None,
                'canonical_name': '', 'confidence': '无对应', 'note': ''}
    cid = hit.get('canonical_id') or ''
    canon = (alias.get('canonical') or {}).get(cid) or {}
    return {
        'input': name,
        'key': key,
        'canonical_id': cid,
        'canonical_name': canon.get('name') or '',
        'confidence': hit.get('confidence') or '',
        'note': hit.get('note') or canon.get('note') or '',
    }


def _perf_attach_device_ref(dev):
    """给设备卡补规范机型 id/名称，供「加入对比」「参数详情」跳转。"""
    ref = resolve_device(dev.get('product') or dev.get('display') or '')
    dev['device_id'] = ref['canonical_id']
    dev['device_name'] = ref['canonical_name']
    dev['device_ref_confidence'] = ref['confidence']
    dev['device_ref_note'] = ref['note']
    return dev


def _perf_recommend_hardware(model, items, models_lite, hardware):
    """按模型聚合推荐设备（融合 performance 实测 + models-lite 官方推荐 + hardware 参数）。"""
    model_l = _perf_norm_name(model)
    if not model_l:
        return []

    # 1) performance.json 实测：按 product 聚合（归一化双向子串匹配，容忍大小写/空格/连字符/后缀差异）
    grouped = {}
    for it in items:
        m = _perf_norm_name(it.get('model'))
        if m and (model_l in m or m in model_l):
            prod = it.get('product') or '未标注产品'
            grouped.setdefault(prod, []).append(it)

    # 2) models-lite 官方推荐（仅保留有效的干净硬件名，过滤 GitHub 噪声）
    rec_hw = []
    min_hw = ''
    for x in models_lite:
        if _perf_norm_name(x.get('name')) == model_l:
            r = str(x.get('recommendedHardware') or '').strip()
            if _perf_valid_official_hw(r):
                rec_hw.append(r)
            min_hw = str(x.get('minHardware') or '').strip()

    # 3) hardware.json 参数索引（按名称关键词匹配显存/算力）
    hw_idx = {str(h.get('name', '')).lower(): h for h in hardware}

    devices = []
    for prod, group in grouped.items():
        rep = _perf_pick_representative(group)
        mem = _perf_hw_memory(prod, hardware)
        devices.append({
            'product': prod,
            'display': _perf_clean_dev_name(prod),
            'memory': mem,
            'source': '实测',
            'total_cards': rep.get('total_cards'),
            'avg_input': rep.get('avg_input'),
            'avg_output': rep.get('avg_output'),
            'concurrency': rep.get('concurrency'),
            'ttft_ms': rep.get('ttft_ms'),
            'tpot_ms': rep.get('tpot_ms'),
            'output_tps': rep.get('output_tps'),
            'per_card_output_tps': rep.get('per_card_output_tps'),
            'e2e_tps': rep.get('e2e_tps'),
            'per_card_e2e_tps': rep.get('per_card_e2e_tps'),
            'qps': rep.get('qps'),
            'records': len(group),
        })
        _perf_attach_device_ref(devices[-1])

    # 官方推荐硬件作为补充（无实测时给出候选）
    for r in rec_hw:
        rl = r.lower()
        if any(str(d['display']).lower() in rl or rl in str(d['product']).lower() for d in devices):
            continue
        mem = ''
        for name, h in hw_idx.items():
            if rl in name or name in rl:
                m = str(h.get('memory') or '')
                if '64g' in m.lower() or '64 g' in m.lower():
                    mem = '64G'
                elif '32g' in m.lower():
                    mem = '32G'
                break
        devices.append({
            'product': r, 'display': r, 'memory': mem, 'source': '官方推荐',
            'total_cards': None, 'avg_input': None, 'avg_output': None,
            'concurrency': None, 'ttft_ms': None, 'tpot_ms': None,
            'output_tps': None, 'per_card_output_tps': None,
            'e2e_tps': None, 'per_card_e2e_tps': None, 'qps': None, 'records': 0,
        })
        _perf_attach_device_ref(devices[-1])

    # 排序：有实测的优先（按单卡吞吐降序）
    def sort_key(d):
        v = d['per_card_e2e_tps'] if d.get('per_card_e2e_tps') else d['e2e_tps']
        return (1 if d['source'] == '实测' else 0, v if v else -1)
    devices.sort(key=sort_key, reverse=True)
    return devices


def _perf_satisfy(dev, biz):
    """业务满足度评估：返回 (level, reasons, advice)。level: 满足/临界/不满足/无数据。"""
    if dev.get('source') != '实测':
        return ('无数据', ['暂无该设备的实测性能数据，无法评估'], '建议联系技术团队实测评估')

    reasons = []
    advice = []
    level_bad = False
    level_warn = False

    # 输入/输出长度匹配
    need_in = biz.get('input_len')
    need_out = biz.get('output_len')
    if need_in and dev.get('avg_input') and need_in > dev['avg_input'] * 1.5:
        reasons.append(f'业务输入长度({need_in})超出实测基线({dev["avg_input"]:.0f})较多，时延/吞吐可能偏差')
        level_warn = True

    # 并发
    need_conc = biz.get('concurrency')
    rec_conc = dev.get('concurrency')
    if need_conc and rec_conc:
        if need_conc > rec_conc * 1.2:
            reasons.append(f'期望并发({need_conc:.0f})高于实测基线({rec_conc:.0f})，建议实测验证')
            level_warn = True

    # 时延上限（TTFT）
    need_ttft = biz.get('max_ttft')
    rec_ttft = dev.get('ttft_ms')
    if need_ttft and rec_ttft:
        if rec_ttft > need_ttft:
            reasons.append(f'实测首token时延({rec_ttft:.0f}ms)超过业务上限({need_ttft:.0f}ms)')
            level_bad = True
        elif rec_ttft > need_ttft * 0.85:
            reasons.append(f'首token时延({rec_ttft:.0f}ms)接近业务上限({need_ttft:.0f}ms)，偏紧')
            level_warn = True

    # QPS / 吞吐
    need_qps = biz.get('qps')
    rec_qps = dev.get('qps')
    if need_qps and rec_qps:
        if need_qps > rec_qps * 1.2:
            reasons.append(f'期望QPS({need_qps:.2f})高于实测基线({rec_qps:.2f})，建议增加卡数或换更高配设备')
            advice.append('增加总卡数 / 换 64G 大显存设备')
            level_bad = True
        elif need_qps > rec_qps:
            reasons.append(f'期望QPS({need_qps:.2f})接近实测基线({rec_qps:.2f})，偏紧')
            level_warn = True

    if level_bad:
        level = '不满足'
        if not advice:
            advice.append('建议增加总卡数 / 换 64G 大显存设备，或联系技术团队评估')
    elif level_warn:
        level = '临界'
        advice.append('建议在目标场景下实测验证后再承诺')
    else:
        level = '满足'
        advice.append('实测基线可覆盖当前业务参数')
    if not reasons:
        reasons.append('未提供业务约束，仅展示实测基线')
    return (level, reasons, advice)


@api_performance_bp.route('/admin/api/performance/models')
def api_perf_models():
    """售前选型：返回可用于推荐的模型列表（performance 实测 + models-lite 适配）。"""
    data = load_performance()
    perf_models = sorted({str(it.get('model', '')).strip() for it in data.get('items', []) if it.get('model')})
    lite = load_json_cached(DATA_DIR / 'models-lite.json') or []
    lite_models = sorted({str(x.get('name', '')).strip() for x in lite if x.get('name')})
    return jsonify({'performance_models': perf_models, 'lite_models': lite_models})


@api_performance_bp.route('/admin/api/performance/recommend')
def api_perf_recommend():
    """售前选型：按模型推荐设备 + 业务满足度评估。"""
    model = (request.args.get('model') or '').strip()
    if not model:
        return jsonify({'error': '请提供模型名称'}), 400

    data = load_performance()
    items = data.get('items', [])
    lite = load_json_cached(DATA_DIR / 'models-lite.json') or []
    hardware = load_json_cached(DATA_DIR / 'hardware.json') or []

    # 业务参数（可选）
    def _f(k):
        v = request.args.get(k)
        if v in (None, ''):
            return None
        try:
            return float(v)
        except ValueError:
            return None
    biz = {
        'input_len': _f('input_len'),
        'output_len': _f('output_len'),
        'concurrency': _f('concurrency'),
        'max_ttft': _f('max_ttft'),
        'qps': _f('qps'),
    }

    devices = _perf_recommend_hardware(model, items, lite, hardware)
    # 满足度评估
    for d in devices:
        level, reasons, advice = _perf_satisfy(d, biz)
        d['satisfy_level'] = level
        d['satisfy_reasons'] = reasons
        d['satisfy_advice'] = advice

    _mn = _perf_norm_name(model)
    matched = [it for it in items if _mn and (_mn in _perf_norm_name(it.get('model')) or _perf_norm_name(it.get('model')) in _mn)]

    # 无实测设备时，从 models-lite 按子串匹配找推荐硬件+部署文档链接
    fallback = []
    if not devices:
        for x in lite:
            xname = str(x.get('name') or '').strip()
            xnorm = _perf_norm_name(xname)
            if xnorm and (_mn in xnorm or xnorm in _mn):
                doc_url = str(x.get('docUrl') or '').strip()
                rec_hw = str(x.get('recommendedHardware') or '').strip()
                support = str(x.get('supportLevel') or '').strip()
                # 只展示有硬件推荐且已支持的条目（无部署文档=未验证，不展示）
                if rec_hw and support and '已支持' in support:
                    fallback.append({
                        'model_name': xname,
                        'recommended_hardware': rec_hw,
                        'doc_url': doc_url if doc_url.startswith('http') else '',
                        'support_level': support,
                    })
        # 去重：同 model_name 只保留第一条
        seen = set()
        unique = []
        for f in fallback:
            key = f['model_name']
            if key not in seen:
                seen.add(key)
                unique.append(f)
        fallback = unique[:10]

    return jsonify({
        'model': model,
        'matched_total': len(matched),
        'devices': devices,
        'fallback': fallback,
        'has_biz': any(v is not None for v in biz.values()),
    })


@api_performance_bp.route('/admin/api/performance/by-device')
def api_perf_by_device():
    """对比页：给定全球参数库机型 id 列表，返回各机型的实测性能聚合（来自 performance.json）。

    按 device-alias 找到每个 canonical id 对应的实测记录，标注口径为「实测」；
    无实测的机型仅返回标称参数（标志 is_measured=False）。
    """
    ids = [x.strip() for x in (request.args.get('ids') or '').split(',') if x.strip()]
    if not ids:
        return jsonify({'error': '缺少机型 id'}), 400

    data = load_performance()
    items = data.get('items', [])
    # 建立 canonical_id → 实测记录列表（通过别名表归一化每个 records 的硬件写法）
    by_id = {}
    for it in items:
        ref = resolve_device(str(it.get('hardware') or ''))
        cid = ref.get('canonical_id')
        if cid:
            by_id.setdefault(cid, []).append(it)

    result = {}
    for cid in ids:
        group = by_id.get(cid, [])
        if not group:
            result[cid] = {'is_measured': False, 'records': 0}
            continue
        # 聚合代表值：取 TTFT 中位、per_card_e2e_tps 最优、total_cards 常见值
        def _med(vals):
            vals = [v for v in vals if v not in (None, '')]
            if not vals:
                return None
            vals = sorted(vals)
            n = len(vals)
            return vals[n // 2]
        ttft = _med([it.get('ttft_ms') for it in group])
        ttft_p90 = _med([it.get('ttft_p90') for it in group])
        tpot = _med([it.get('tpot_ms') for it in group])
        e2e = _med([it.get('e2e_tps') for it in group])
        per_card_e2e = _med([it.get('per_card_e2e_tps') for it in group])
        output_tps = _med([it.get('output_tps') for it in group])
        per_card_output = _med([it.get('per_card_output_tps') for it in group])
        qps = _med([it.get('qps') for it in group])
        cards = _med([it.get('total_cards') for it in group if it.get('total_cards')])
        # 典型模型（按记录数最多的模型名）
        model_cnt = Counter(str(it.get('model') or '').strip() for it in group)
        top_model = model_cnt.most_common(1)[0][0] if model_cnt else ''
        result[cid] = {
            'is_measured': True,
            'records': len(group),
            'ttft_ms': ttft,
            'ttft_p90': ttft_p90,
            'tpot_ms': tpot,
            'e2e_tps': e2e,
            'per_card_e2e_tps': per_card_e2e,
            'output_tps': output_tps,
            'per_card_output_tps': per_card_output,
            'qps': qps,
            'total_cards': cards,
            'top_model': top_model,
            'source_file': (group[0].get('source_file') if group else None),
            'updated_at': data.get('updated_at', ''),
        }
    return jsonify({'devices': result})


def _e2e_metrics():
    """延迟加载售前指标模块（避免顶层耦合）。"""
    d = str(BASE_DIR / 'skills' / 'presales-end2end')
    if d not in sys.path:
        sys.path.insert(0, d)
    import presales_metrics
    return presales_metrics


def _call_llm_json(system_prompt, user_content, cfg, temperature=0.2, max_tokens=None,
                   timeout=240):
    """通用 LLM 调用（OpenAI 兼容接口），要求模型返回一个 JSON 对象。

    复用报价器的 LLM 配置（load_quote_config）。调用失败抛 ValueError / 网络异常。
    不限制输入输出长度：请求中不传 max_tokens，由模型服务按自身上限处理。
    max_tokens 参数仅为兼容既有调用方保留，不再生效。
    """
    llm = cfg.get('llm', {})
    base_url = (llm.get('base_url') or '').rstrip('/')
    api_key = llm.get('api_key') or ''
    model = llm.get('model') or ''
    timeout = int(llm.get('timeout') or os.environ.get('LLM_TIMEOUT') or timeout)
    if not base_url or not model:
        raise ValueError('LLM 未配置：请先在报价器页面设置 base_url 和 model')

    if base_url.endswith('/chat/completions'):
        url = base_url
    elif base_url.endswith('/v1'):
        url = base_url + '/chat/completions'
    else:
        url = base_url + '/v1/chat/completions'

    payload = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_content},
        ],
        'temperature': float(llm.get('temperature', temperature)),
        'stream': False,
    }
    headers = {}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'

    import re as _re

    def _parse(content):
        # 尝试多种方式提取 JSON
        obj = _extract_json_object(content)
        if obj is None:
            # 去掉 markdown 代码块标记后重试
            cleaned = _re.sub(r'```(?:json)?', '', content, flags=_re.I).strip()
            obj = _extract_json_object(cleaned)
        if obj is None:
            # 最后尝试用 json.loads 直接解析（如果 LLM 返回的就是纯 JSON 字符串）
            try:
                obj = json.loads(cleaned)
            except Exception:
                pass
        return obj

    def _response_text(body):
        try:
            msg = ((body.get('choices') or [{}])[0].get('message') or {})
        except Exception:
            return ''
        content = msg.get('content')
        if isinstance(content, list):
            content = ''.join(
                part.get('text', '') if isinstance(part, dict) else str(part)
                for part in content)
        if not content:
            content = msg.get('reasoning_content') or ''
        return content or ''

    started = time.time()
    try:
        body = _http_post_json(url, payload, headers=headers, timeout=timeout)
    except Exception:
        _e2e_metrics().record_llm(time.time() - started, None, error=True)
        raise
    _e2e_metrics().record_llm(time.time() - started, body.get('usage'))
    content = _response_text(body)
    obj = _parse(content)
    if obj is None:
        # 模型偶发输出非 JSON 或截断，纠正格式后重试一次
        retry_payload = dict(payload)
        retry_payload['temperature'] = 0.0
        retry_payload['messages'] = [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_content + (
                '\n\n【格式纠正】上一轮输出无法解析为合法 JSON。请严格只输出一个合法 JSON 对象：'
                '不要 Markdown 代码块、不要解释文字或前后缀，字符串使用双引号，确保大括号完整闭合。')},
        ]
        try:
            retry_body = _http_post_json(url, retry_payload, headers=headers, timeout=timeout)
            _e2e_metrics().record_llm(time.time() - started, retry_body.get('usage'))
            obj = _parse(_response_text(retry_body))
        except Exception:
            obj = None
    if obj is None:
        raise ValueError('LLM 返回内容不包含有效 JSON（已自动重试一次），请稍后重试')
    return obj


def _call_llm_text(system_prompt, user_content, cfg, temperature=0.3, max_tokens=None,
                   timeout=240):
    """通用 LLM 调用，返回纯文本（不要求 JSON 格式）。

    用于端到端流水线中需要自然语言输出的场景（如生成建议书正文）。
    不限制输入输出长度：请求中不传 max_tokens，由模型服务按自身上限处理。
    max_tokens 参数仅为兼容既有调用方保留，不再生效。
    """
    llm = cfg.get('llm', {})
    base_url = (llm.get('base_url') or '').rstrip('/')
    api_key = llm.get('api_key') or ''
    model = llm.get('model') or ''
    timeout = int(llm.get('timeout') or os.environ.get('LLM_TIMEOUT') or timeout)
    if not base_url or not model:
        raise ValueError('LLM 未配置：请先在报价器页面设置 base_url 和 model')
    if base_url.endswith('/chat/completions'):
        url = base_url
    elif base_url.endswith('/v1'):
        url = base_url + '/chat/completions'
    else:
        url = base_url + '/v1/chat/completions'
    payload = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_content},
        ],
        'temperature': float(llm.get('temperature', temperature)),
        'stream': False,
    }
    headers = {}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    # 模型偶发返回空 content，重试一次；仍为空则报错，避免把占位串写进文档
    for _ in range(2):
        started = time.time()
        try:
            body = _http_post_json(url, payload, headers=headers, timeout=timeout)
        except Exception:
            _e2e_metrics().record_llm(time.time() - started, None, error=True)
            raise
        _e2e_metrics().record_llm(time.time() - started, body.get('usage'))
        content = (body['choices'][0]['message']['content'] or '').strip()
        if content:
            return content
    raise ValueError('LLM 返回空内容，请稍后重试')


# 报价单润色校验：编码形如 45SC0115，数字含小数
_QUOTE_CODE_RE = re.compile(r'\d{2}SC\d{4}')
_QUOTE_NUM_RE = re.compile(r'\d[\d,]*(?:\.\d+)?')


def _quote_nums(text):
    """抽取数字并去掉千分位逗号，避免 ¥162,000 被拆成 162 与 000。

    先剔除服务编码，否则 45SC0115 会被解析出 45 与 0115，污染白名单。
    """
    cleaned = _QUOTE_CODE_RE.sub(' ', text or '')
    return {n.replace(',', '') for n in _QUOTE_NUM_RE.findall(cleaned)}


def _polish_quote_output(cfg, customer, requirement, items, total_days, total_amount,
                         plan, summary):
    """用 LLM 润色报价单的总结性文字，只改措辞，不改数字/编码/服务项。

    返回 (summary, plan, meta)。润色失败或校验不通过时保留原文，绝不影响出单。
    """
    plan = plan or ''
    summary = summary or ''
    if not items:
        return summary, plan, {'applied': False, 'reason': '无明细，跳过润色'}

    codes = [str(it.get('code', '')).strip() for it in items if it.get('code')]
    facts = {
        'customer': customer,
        'requirement': (requirement or '')[:1500],
        'item_count': len(items),
        'total_days': total_days,
        'total_amount': total_amount,
        'total_amount_cn': _cn_upper_amount(total_amount),
        'price_per_day': cfg.get('price_per_day', 6000),
        'items': [
            {
                'code': it.get('code', ''),
                'name': it.get('name', ''),
                'days': it.get('days', 0),
                'amount': it.get('amount', 0),
                'implementation': it.get('implementation', ''),
                'deliverables': it.get('deliverables', []),
            }
            for it in items
        ],
        'summary_draft': summary,
    }
    system_prompt = (
        '你是昇腾售前报价单的文字编辑。基于给定事实，润色报价单的总结性话语。\n'
        '只输出一个 JSON 对象：{"summary": "面向客户的一段报价总结（120字内）", '
        '"plan": "润色后的技术方案 markdown"}\n'
        '硬性规则：\n'
        '1. 只能改措辞和语序，不得新增、删除或改名任何服务项。\n'
        '2. 不得改动任何数字、服务编码、人天、金额；不得引入事实中不存在的数字。\n'
        '3. 不得新增事实之外的承诺（如响应时限、驻场天数、SLA）。\n'
        '4. plan 保持原有 markdown 章节结构，保留全部服务编码。\n'
        '5. summary 必须与明细一致，不得夸大范围；不确定就写得保守。'
    )
    try:
        obj = _call_llm_json(system_prompt, json.dumps(facts, ensure_ascii=False), cfg,
                             temperature=0.3, timeout=90)
    except Exception as exc:  # noqa: BLE001
        return summary, plan, {'applied': False, 'reason': '润色调用失败：' + str(exc)[:120]}
    if not isinstance(obj, dict):
        return summary, plan, {'applied': False, 'reason': '润色返回格式无效'}

    allowed_numbers = _quote_nums(json.dumps(facts, ensure_ascii=False)) | _quote_nums(plan)
    # 人天与金额单独取白名单，避免 item_count 之类的数字被误当成合法人天
    allowed_days = {str(it.get('days', '')) for it in items} | {str(total_days)}
    allowed_amounts = {str(it.get('amount', '')) for it in items}
    allowed_amounts |= {str(total_amount), str(cfg.get('price_per_day', 6000))}
    code_set = set(codes)
    plan_codes = set(_QUOTE_CODE_RE.findall(plan))

    def _reject_codes(text, kind):
        extra_codes = set(_QUOTE_CODE_RE.findall(text)) - code_set
        if extra_codes:
            return kind + '出现目录外编码：' + '、'.join(sorted(extra_codes))
        return ''

    meta = {'applied': False, 'summary': False, 'plan': False, 'reason': ''}
    reasons = []

    new_summary = str(obj.get('summary') or '').strip()
    if new_summary:
        err = _reject_codes(new_summary, 'summary')
        if not err:
            extra = _quote_nums(new_summary) - allowed_numbers
            if extra:
                err = 'summary 出现事实外数字：' + '、'.join(sorted(extra)[:5])
        if not err and len(new_summary) > 240:
            err = 'summary 超长（%d 字）' % len(new_summary)
        if err:
            reasons.append(err)
        elif new_summary != summary:
            summary = new_summary
            meta['summary'] = True

    new_plan = str(obj.get('plan') or '').strip()
    if new_plan and plan:
        err = _reject_codes(new_plan, 'plan')
        if not err:
            # 只拦金额级新数字，允许「6 个步骤」这类叙述性数量
            extra = {n for n in _quote_nums(new_plan)
                     if len(n) >= 4 and n not in allowed_numbers}
            if extra:
                err = 'plan 出现金额类新数字：' + '、'.join(sorted(extra)[:5])
        if not err:
            extra = {n.replace(',', '') for n in
                     re.findall(r'(\d[\d,]*)\s*人天', new_plan)} - allowed_days
            if extra:
                err = 'plan 人天与明细不一致：' + '、'.join(sorted(extra)[:5])
        if not err:
            # 只校验带货币符号/单位的金额，避免「## 2. 总体架构」这类编号被误判
            total_nums = set()
            for m in re.finditer(r'[¥￥]\s*(\d[\d,]*)|(\d[\d,]*)\s*(?:元|万元)', new_plan):
                total_nums.add((m.group(1) or m.group(2)).replace(',', ''))
            extra = total_nums - allowed_amounts
            if extra:
                err = 'plan 金额与明细不一致：' + '、'.join(sorted(extra)[:5])
        if not err and len(new_plan) > len(plan) * 1.4 + 1000:
            err = 'plan 篇幅异常膨胀'
        if not err:
            missing = plan_codes - set(_QUOTE_CODE_RE.findall(new_plan))
            if missing:
                err = 'plan 丢失服务编码：' + '、'.join(sorted(missing))
        if err:
            reasons.append(err)
        elif new_plan != plan:
            plan = new_plan
            meta['plan'] = True

    meta['applied'] = meta['summary'] or meta['plan']
    if reasons:
        meta['reason'] = '；'.join(reasons)
    return summary, plan, meta


@api_performance_bp.route('/admin/api/performance/llm-advice', methods=['POST'])
def api_perf_llm_advice():
    """售前选型：用 LLM 补充解读规则引擎结果，给出结构化选型建议。"""
    data = request.get_json(silent=True) or {}
    model = (data.get('model') or '').strip()
    devices = data.get('devices') or []
    biz = data.get('biz') or {}
    if not model:
        return jsonify({'error': '请提供模型名称'}), 400
    if not devices:
        return jsonify({'error': '暂无设备数据，请先完成选型'}), 400

    cfg = load_quote_config()
    if not cfg.get('enabled', True):
        return jsonify({'error': 'LLM 服务已停用，请在报价器页面启用'}), 400

    # 构造给 LLM 的输入：业务参数 + 规则引擎评估结果
    biz_lines = []
    labels = {
        'input_len': '输入长度',
        'output_len': '输出长度',
        'concurrency': '并发数',
        'max_ttft': '最大首token时延(ms)',
        'qps': 'QPS',
    }
    for k, label in labels.items():
        v = biz.get(k)
        if v not in (None, ''):
            biz_lines.append(f"{label}={v}")
    biz_desc = '；'.join(biz_lines) if biz_lines else '未提供（按通用场景评估）'

    dev_lines = []
    dev_names = []
    for d in devices:
        dev_name = d.get('device') or d.get('name') or d.get('display') or d.get('product') or '未知设备'
        dev_names.append(dev_name)
        dev_lines.append(
            f"- 设备 {dev_name}（显存 {d.get('memory') or '未知'}，"
            f"来源 {d.get('source') or d.get('source_label') or '未知'}）"
            f"：满足度=「{d.get('satisfy_level') or '无数据'}」"
            + (f"，理由：{d.get('satisfy_reasons')}" if d.get('satisfy_reasons') else '')
            + (f"，建议：{d.get('satisfy_advice')}" if d.get('satisfy_advice') else '')
        )
    valid_names = '、'.join(dev_names) or '（无）'

    system_prompt = (
        '你是昇腾服务器售前选型专家。系统已根据实测性能数据与业务参数，用规则引擎对每个候选设备'
        '给出了满足度评估（满足/临界/不满足/无数据）。你的任务是在此基础上，用售前视角对结果进行'
        '补充解读并给出结构化选型建议。\n'
        '只输出一个 JSON 对象，不要输出任何其他文字。JSON 格式：\n'
        '{"recommend": "首选推荐的设备名称（必须严格等于下方有效设备名之一，若认为无合适设备填 null）", '
        '"confidence": "高|中|低", '
        '"summary": "一段面向客户的自然语言选型解读（150字内，说明为什么推荐/不推荐、关键取舍）", '
        '"risk": "该选型的主要风险或注意事项（无则填空字符串）", '
        '"advice": "给售前/客户的下一步建议（如扩容、降并发、换卡等）"}\n'
        '要求：\n'
        '1. recommend 必须严格等于下方「有效设备名」列表中的某一个名称，不要加任何前缀、括号或修饰。\n'
        '2. 结合业务参数（并发、QPS、时延等）判断设备是否满足，而非只看满足度标签。\n'
        '3. 规则引擎已判为「不满足」的设备一般不应作为首选，除非它是唯一选项并给出风险提示。\n'
        '4. summary 面向客户、通俗易懂，避免过多技术堆砌。\n'
        f'有效设备名：{valid_names}'
    )
    user_content = (
        f"模型：{model}\n"
        f"业务参数：{biz_desc}\n"
        f"候选设备与规则引擎评估结果：\n" + '\n'.join(dev_lines)
    )

    try:
        result = _call_llm_json(system_prompt, user_content, cfg)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': f'调用大模型失败: {e}'}), 502

    return jsonify({
        'model': model,
        'recommend': result.get('recommend'),
        'confidence': result.get('confidence'),
        'summary': result.get('summary', ''),
        'risk': result.get('risk', ''),
        'advice': result.get('advice', ''),
    })



