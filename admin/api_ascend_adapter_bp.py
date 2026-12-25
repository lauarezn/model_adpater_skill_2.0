"""
api_ascend_adapter - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, DATA_DIR, BASE_DIR

api_ascend_adapter_bp = Blueprint('api_ascend_adapter', __name__)

# ============ 昇腾大模型适配清单（来自 Ascend-model-search）============
ASCEND_ADAPTER_PATH = Path(os.environ.get('ASCEND_ADAPTER_JSON', ''))
if not ASCEND_ADAPTER_PATH.is_file():
    _fallback = BASE_DIR / 'data' / 'ascend_model_with_adapter.json'
    if _fallback.is_file():
        ASCEND_ADAPTER_PATH = _fallback
    else:
        _fallback2 = (BASE_DIR.parent / 'Ascend-model-search' / 'data' / 'ascend_model_with_adapter.json')
        if _fallback2.is_file():
            ASCEND_ADAPTER_PATH = _fallback2

_ascend_adapter_cache = {'data': None, 'mtime': 0}

# Admin 管理三类适配数据的字段白名单（与首页展示字段保持一致）
_ADAPTER_CATEGORIES = ('large', 'small', 'official')
_ADAPTER_EDIT_FIELDS = {
    'large': (
        'name', 'model_name', 'model_vendor', 'model_type', 'model_series',
        'adapter_status', 'adapter_hardware', 'adapter_framework',
        'training_or_inference', 'stars', 'url', 'description', 'tags',
        'last_updated', 'full_name',
    ),
    'small': (
        'name', 'model_name', 'model_vendor', 'model_type', 'model_series',
        'adapter_hardware', 'adapter_framework', 'training_or_inference',
        'category', 'sub_type', 'top_dir', 'model_dir', 'readme_path',
        'url', 'description', 'full_name',
    ),
    'official': (
        'name', 'model_name', 'model_vendor', 'model_type', 'model_series',
        'adapter_hardware', 'adapter_framework', 'training_or_inference',
        'version', 'url', 'description', 'full_name',
    ),
}


def _adapter_model_key(category, m):
    """为模型生成在对应数据集内唯一的 key（用于 Admin 编辑/删除定位）"""
    if category == 'large':
        return str(m.get('id', ''))
    if category == 'small':
        return str(m.get('url') or m.get('readme_path') or m.get('full_name') or '')
    # official 的 url/model_name 可能重复，使用 url + model_name + version 组合
    return '|'.join(str(m.get(k, '')) for k in ('url', 'model_name', 'version'))


def _adapter_with_keys(category, models):
    """复制模型并附加 _key 字段，避免污染缓存数据"""
    result = []
    for m in models:
        item = dict(m)
        item['_key'] = _adapter_model_key(category, m)
        result.append(item)
    return result


def _adapter_files(category):
    """返回某分类对应的可写数据文件路径列表"""
    if category == 'large':
        return [ASCEND_ADAPTER_PATH] if ASCEND_ADAPTER_PATH and Path(ASCEND_ADAPTER_PATH).is_file() else []
    if category == 'small':
        paths = []
        for fn in ('modelzoo_pytorch_models.json',
                   'modelzoo_gpl_models.json'):
            p = _resolve_ascend_ms_path(fn)
            if p:
                paths.append(p)
        return paths
    if category == 'official':
        p = _resolve_ascend_ms_path('ascend_all_models.json')
        return [p] if p else []
    return []


def _clear_adapter_caches():
    _ascend_adapter_cache['mtime'] = 0
    for k, v in list(globals().items()):
        if k.startswith('_cache_') and isinstance(v, dict):
            v['mtime'] = 0


def _save_adapter_payload(path, payload):
    payload['total_count'] = len(payload.get('models', []))
    save_json(path, payload)


def _find_adapter_item(category, key):
    key = str(key)
    for path in _adapter_files(category):
        payload = load_json(path) or {}
        models = payload.get('models', [])
        for idx, m in enumerate(models):
            if _adapter_model_key(category, m) == key:
                return path, payload, models, idx, m
    return None


def _load_ascend_adapter():
    path = ASCEND_ADAPTER_PATH
    try:
        mtime = path.stat().st_mtime
        if _ascend_adapter_cache['mtime'] != mtime:
            with open(path, 'r', encoding='utf-8') as f:
                raw = json.load(f)
            _ascend_adapter_cache['data'] = raw
            _ascend_adapter_cache['mtime'] = mtime
        return _ascend_adapter_cache['data']
    except Exception:
        return {'models': [], 'total_count': 0}


@api_ascend_adapter_bp.route('/admin/api/ascend-adapter')
def api_ascend_adapter():
    """昇腾大模型适配清单"""
    raw = _load_ascend_adapter()
    models = raw.get('models', [])

    search = request.args.get('search', '').lower()
    adapter_status = request.args.get('adapter_status', '')
    model_type = request.args.get('model_type', '')
    model_vendor = request.args.get('model_vendor', '')
    adapter_hardware = request.args.get('adapter_hardware', '')
    adapter_framework = request.args.get('adapter_framework', '')
    training_or_inference = request.args.get('training_or_inference', '')
    sort = request.args.get('sort', 'default')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 50)

    filtered = models

    if search:
        filtered = [m for m in filtered
                    if search in m.get('model_name', '').lower()
                    or search in m.get('name', '').lower()
                    or search in (m.get('description') or '')[:200].lower()
                    or search in m.get('model_vendor', '').lower()
                    or search in m.get('model_series', '').lower()]

    if adapter_status and adapter_status != 'all':
        filtered = [m for m in filtered if m.get('adapter_status') == adapter_status]
    if model_type and model_type != 'all':
        filtered = [m for m in filtered if m.get('model_type') == model_type]
    if model_vendor and model_vendor != 'all':
        filtered = [m for m in filtered if m.get('model_vendor') == model_vendor]
    if adapter_hardware and adapter_hardware != 'all':
        filtered = [m for m in filtered if m.get('adapter_hardware') == adapter_hardware]
    if adapter_framework and adapter_framework != 'all':
        filtered = [m for m in filtered if m.get('adapter_framework') == adapter_framework]
    if training_or_inference and training_or_inference != 'all':
        filtered = [m for m in filtered if m.get('training_or_inference') == training_or_inference]

    if sort == 'stars':
        filtered = sorted(filtered, key=lambda x: x.get('stars', 0) or 0, reverse=True)
    elif sort == 'newest':
        filtered = sorted(filtered, key=lambda x: x.get('created_at', ''), reverse=True)
    elif sort == 'updated':
        filtered = sorted(filtered, key=lambda x: x.get('last_updated', ''), reverse=True)

    page_items, total, total_pages = paginate(filtered, page, page_size)

    # 提取筛选选项
    all_types = sorted(list(set(m.get('model_type', '') for m in models if m.get('model_type'))))
    all_vendors = sorted(list(set(m.get('model_vendor', '') for m in models if m.get('model_vendor'))))
    all_hardware = sorted(list(set(m.get('adapter_hardware', '') for m in models if m.get('adapter_hardware'))))
    all_frameworks = sorted(list(set(m.get('adapter_framework', '') for m in models if m.get('adapter_framework'))))
    all_ti = sorted(list(set(m.get('training_or_inference', '') for m in models if m.get('training_or_inference'))))

    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'models': _adapter_with_keys('large', page_items),
        'collected_at': raw.get('collected_at', ''),
        'filters': {
            'model_types': all_types,
            'model_vendors': all_vendors,
            'adapter_hardware': all_hardware,
            'adapter_frameworks': all_frameworks,
            'training_or_inference': all_ti,
        }
    })


# ---------- 昇腾小模型 / 官方大模型 适配数据（来自 Ascend-model-search）----------
_ASCEND_MS_PATH_CACHE = {}

def _resolve_ascend_ms_path(filename):
    """按优先级查找数据文件：环境变量 > data/ > Ascend-model-search/data/"""
    if filename in _ASCEND_MS_PATH_CACHE:
        return _ASCEND_MS_PATH_CACHE[filename]
    env_key = filename.replace('.', '_').upper()
    path = Path(os.environ.get(env_key, ''))
    if path.is_file():
        _ASCEND_MS_PATH_CACHE[filename] = path
        return path
    p = BASE_DIR / 'data' / filename
    if p.is_file():
        _ASCEND_MS_PATH_CACHE[filename] = p
        return p
    p2 = (BASE_DIR.parent / 'Ascend-model-search' / 'data' / filename)
    if p2.is_file():
        _ASCEND_MS_PATH_CACHE[filename] = p2
        return p2
    _ASCEND_MS_PATH_CACHE[filename] = None
    return None


def _load_ascend_ms_json(filename):
    """带缓存的 JSON 加载"""
    path = _resolve_ascend_ms_path(filename)
    if not path:
        return {'models': [], 'total_count': 0}
    cache_key = f'_cache_{filename.replace(".","_")}'
    cache = globals().setdefault(cache_key, {'data': None, 'mtime': 0})
    try:
        mtime = path.stat().st_mtime
        if cache['mtime'] != mtime:
            with open(path, 'r', encoding='utf-8') as f:
                cache['data'] = json.load(f)
            cache['mtime'] = mtime
        return cache['data']
    except Exception:
        return {'models': [], 'total_count': 0}


def _api_ascend_ms_models(filename):
    """通用处理函数：小模型/官方大模型"""
    raw = _load_ascend_ms_json(filename)
    models = raw.get('models', [])

    search = request.args.get('search', '').lower()
    adapter_status = request.args.get('adapter_status', '')
    model_type = request.args.get('model_type', '')
    model_vendor = request.args.get('model_vendor', '')
    adapter_hardware = request.args.get('adapter_hardware', '')
    adapter_framework = request.args.get('adapter_framework', '')
    training_or_inference = request.args.get('training_or_inference', '')
    sort = request.args.get('sort', 'default')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 50)

    filtered = models

    if search:
        filtered = [m for m in filtered
                    if search in m.get('model_name', '').lower()
                    or search in m.get('name', '').lower()
                    or search in (m.get('description') or '')[:200].lower()
                    or search in m.get('model_vendor', '').lower()
                    or search in m.get('model_series', '').lower()]

    if adapter_status and adapter_status != 'all':
        filtered = [m for m in filtered if m.get('adapter_status') == adapter_status]
    if model_type and model_type != 'all':
        filtered = [m for m in filtered if m.get('model_type') == model_type]
    if model_vendor and model_vendor != 'all':
        filtered = [m for m in filtered if m.get('model_vendor') == model_vendor]
    if adapter_hardware and adapter_hardware != 'all':
        filtered = [m for m in filtered if m.get('adapter_hardware') == adapter_hardware]
    if adapter_framework and adapter_framework != 'all':
        filtered = [m for m in filtered if m.get('adapter_framework') == adapter_framework]
    if training_or_inference and training_or_inference != 'all':
        filtered = [m for m in filtered if m.get('training_or_inference') == training_or_inference]

    if sort == 'newest':
        filtered = sorted(filtered, key=lambda x: x.get('generated_at', x.get('processed_at', '')), reverse=True)

    page_items, total, total_pages = paginate(filtered, page, page_size)

    all_types = sorted(list(set(m.get('model_type', '') for m in models if m.get('model_type'))))
    all_vendors = sorted(list(set(m.get('model_vendor', '') for m in models if m.get('model_vendor'))))
    all_hardware = sorted(list(set(m.get('adapter_hardware', '') for m in models if m.get('adapter_hardware'))))
    all_frameworks = sorted(list(set(m.get('adapter_framework', '') for m in models if m.get('adapter_framework'))))
    all_ti = sorted(list(set(m.get('training_or_inference', '') for m in models if m.get('training_or_inference'))))

    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'models': _adapter_with_keys('official' if filename == 'ascend_all_models.json' else 'small', page_items),
        'collected_at': raw.get('generated_at', raw.get('collected_at', '')),
        'filters': {
            'model_types': all_types,
            'model_vendors': all_vendors,
            'adapter_hardware': all_hardware,
            'adapter_frameworks': all_frameworks,
            'training_or_inference': all_ti,
        }
    })


@api_ascend_adapter_bp.route('/admin/api/ascend-adapter/pytorch')
def api_ascend_adapter_pytorch():
    """昇腾小模型适配清单（ModelZoo PyTorch）"""
    return _api_ascend_ms_models('modelzoo_pytorch_models.json')


@api_ascend_adapter_bp.route('/admin/api/ascend-adapter/gpl')
def api_ascend_adapter_gpl():
    """昇腾小模型适配清单（ModelZoo GPL）"""
    return _api_ascend_ms_models('modelzoo_gpl_models.json')


@api_ascend_adapter_bp.route('/admin/api/ascend-adapter/official')
def api_ascend_adapter_official():
    """昇腾官方大模型适配清单"""
    return _api_ascend_ms_models('ascend_all_models.json')


@api_ascend_adapter_bp.route('/admin/api/ascend-adapter/small')
def api_ascend_adapter_small():
    """昇腾小模型适配清单（合并 PyTorch + GPL）"""
    raw1 = _load_ascend_ms_json('modelzoo_pytorch_models.json')
    raw2 = _load_ascend_ms_json('modelzoo_gpl_models.json')
    models = (raw1.get('models', []) or []) + (raw2.get('models', []) or [])
    collected = raw1.get('generated_at', raw1.get('collected_at', ''))

    search = request.args.get('search', '').lower()
    model_type = request.args.get('model_type', '')
    model_vendor = request.args.get('model_vendor', '')
    adapter_hardware = request.args.get('adapter_hardware', '')
    adapter_framework = request.args.get('adapter_framework', '')
    training_or_inference = request.args.get('training_or_inference', '')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 50)

    filtered = models
    if search:
        filtered = [m for m in filtered
                    if search in m.get('model_name', '').lower()
                    or search in m.get('name', '').lower()
                    or search in (m.get('description') or '')[:200].lower()
                    or search in m.get('model_vendor', '').lower()
                    or search in m.get('model_series', '').lower()]
    if model_type and model_type != 'all':
        filtered = [m for m in filtered if m.get('model_type') == model_type]
    if model_vendor and model_vendor != 'all':
        filtered = [m for m in filtered if m.get('model_vendor') == model_vendor]
    if adapter_hardware and adapter_hardware != 'all':
        filtered = [m for m in filtered if m.get('adapter_hardware') == adapter_hardware]
    if adapter_framework and adapter_framework != 'all':
        filtered = [m for m in filtered if m.get('adapter_framework') == adapter_framework]
    if training_or_inference and training_or_inference != 'all':
        filtered = [m for m in filtered if m.get('training_or_inference') == training_or_inference]

    page_items, total, total_pages = paginate(filtered, page, page_size)

    all_types = sorted(list(set(m.get('model_type', '') for m in models if m.get('model_type'))))
    all_vendors = sorted(list(set(m.get('model_vendor', '') for m in models if m.get('model_vendor'))))
    all_hardware = sorted(list(set(m.get('adapter_hardware', '') for m in models if m.get('adapter_hardware'))))
    all_frameworks = sorted(list(set(m.get('adapter_framework', '') for m in models if m.get('adapter_framework'))))
    all_ti = sorted(list(set(m.get('training_or_inference', '') for m in models if m.get('training_or_inference'))))

    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'models': _adapter_with_keys('small', page_items),
        'collected_at': collected,
        'filters': {
            'model_types': all_types,
            'model_vendors': all_vendors,
            'adapter_hardware': all_hardware,
            'adapter_frameworks': all_frameworks,
            'training_or_inference': all_ti,
        }
    })


@api_ascend_adapter_bp.route('/admin/api/ascend-adapter/<category>/item', methods=['GET', 'PUT', 'DELETE'])
def api_ascend_adapter_item(category):
    """Admin：读取/更新/删除单条适配模型（写入首页同源数据文件）"""
    if category not in _ADAPTER_CATEGORIES:
        return jsonify({'error': '未知分类'}), 404
    body = request.get_json(silent=True) or {}
    key = request.args.get('key') or body.get('_key') or body.get('key')
    if not key:
        return jsonify({'error': '缺少模型标识'}), 400

    if request.method == 'GET':
        found = _find_adapter_item(category, key)
        if not found:
            return jsonify({'error': '模型不存在'}), 404
        _, _, _, _, m = found
        item = dict(m)
        item['_key'] = _adapter_model_key(category, m)
        return jsonify({'model': item, 'category': category})

    found = _find_adapter_item(category, key)
    if not found:
        return jsonify({'error': '模型不存在'}), 404
    path, payload, models, idx, m = found

    if request.method == 'DELETE':
        models.pop(idx)
        _save_adapter_payload(path, payload)
        _clear_adapter_caches()
        remaining = sum(len((load_json(p) or {}).get('models', [])) for p in _adapter_files(category))
        return jsonify({'success': True, 'deleted': str(key), 'remaining': remaining})

    allowed = _ADAPTER_EDIT_FIELDS[category]
    for field, value in body.items():
        if field not in allowed:
            continue
        if field == 'stars':
            try:
                m[field] = int(value)
            except (TypeError, ValueError):
                pass
        elif field == 'tags':
            if isinstance(value, str):
                m[field] = [t.strip() for t in re.split(r'[，,]', value) if t.strip()]
            elif isinstance(value, list):
                m[field] = value
        else:
            m[field] = value
    models[idx] = m
    payload['models'] = models
    _save_adapter_payload(path, payload)
    _clear_adapter_caches()
    item = dict(m)
    item['_key'] = _adapter_model_key(category, m)
    return jsonify({'success': True, 'model': item})


@api_ascend_adapter_bp.route('/admin/api/ascend-adapter/<category>/batch', methods=['POST'])
def api_ascend_adapter_batch(category):
    """Admin：按分类批量删除/导出适配模型"""
    if category not in _ADAPTER_CATEGORIES:
        return jsonify({'error': '未知分类'}), 404
    data = request.get_json(silent=True) or {}
    action = data.get('action')
    keys = set(str(k) for k in (data.get('keys') or data.get('ids') or []))
    if not keys:
        return jsonify({'error': '请选择模型'}), 400

    if action == 'delete':
        deleted = 0
        for path in _adapter_files(category):
            payload = load_json(path) or {}
            models = payload.get('models', [])
            kept = [m for m in models if _adapter_model_key(category, m) not in keys]
            deleted += len(models) - len(kept)
            if len(kept) != len(models):
                payload['models'] = kept
                _save_adapter_payload(path, payload)
        _clear_adapter_caches()
        remaining = sum(len((load_json(p) or {}).get('models', [])) for p in _adapter_files(category))
        return jsonify({'success': True, 'deleted': deleted, 'remaining': remaining})

    if action == 'export':
        selected = []
        for path in _adapter_files(category):
            payload = load_json(path) or {}
            for m in payload.get('models', []):
                if _adapter_model_key(category, m) in keys:
                    item = dict(m)
                    item['_key'] = _adapter_model_key(category, m)
                    selected.append(item)
        return jsonify({'success': True, 'models': selected, 'count': len(selected)})

    return jsonify({'error': '未知操作'}), 400


@api_ascend_adapter_bp.route('/admin/api/ascend-adapter/category-info')
def api_ascend_adapter_category_info():
    """返回各分类的数据量概览"""
    def count_models(filename):
        raw = _load_ascend_ms_json(filename)
        return raw.get('total_count', len(raw.get('models', [])))
    return jsonify({
        'large': {'count': _load_ascend_adapter().get('total_count', 3547),
                  'label': '大模型'},
        'small': {'count': count_models('modelzoo_pytorch_models.json') +
                           count_models('modelzoo_gpl_models.json'),
                  'label': '小模型'},
        'official': {'count': count_models('ascend_all_models.json'),
                     'label': '官方大模型'},
    })



