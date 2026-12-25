"""
api_train_models - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, DATA_DIR
from admin.crawler_bp import load_crawler_sources
from admin.api_model_params_bp import enrich_train_model

api_train_models_bp = Blueprint('api_train_models', __name__)

# ============ 训练模型管理（后台 CRUD）============

MODEL_TRAIN_FILE = DATA_DIR / 'train-models.json'


def _load_train_file():
    """读取训练模型清单文件，返回顶层 dict 与 models 列表。"""
    train = load_json(MODEL_TRAIN_FILE) or {}
    if not isinstance(train, dict):
        train = {'models': train if isinstance(train, list) else []}
    train.setdefault('models', [])
    return train


def _save_train_file(train):
    """保存训练模型清单文件，并同步 total 计数。"""
    train['total'] = len(train.get('models', []))
    save_json(MODEL_TRAIN_FILE, train)


@api_train_models_bp.route('/admin/api/train-models')
def api_train_models():
    """后台训练模型列表（支持搜索/筛选/分页）。"""
    train = _load_train_file()
    models = train.get('models', [])
    search = request.args.get('search', '').lower()
    framework = request.args.get('framework', '')
    category = request.args.get('category', '')
    status = request.args.get('status', '')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 50)

    filtered = models
    if search:
        filtered = [m for m in filtered if search in m.get('name', '').lower()
                    or search in m.get('framework', '').lower()
                    or search in m.get('task', '').lower()]
    if framework and framework != 'all':
        filtered = [m for m in filtered if m.get('framework') == framework]
    if category and category != 'all':
        filtered = [m for m in filtered if m.get('category') == category]
    if status and status != 'all':
        filtered = [m for m in filtered if m.get('status') == status]

    page_items, total, total_pages = paginate(filtered, page, page_size)
    page_items = [enrich_train_model(m) for m in page_items]

    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'models': page_items,
        'frameworks': sorted(list(set(m.get('framework', '') for m in models if m.get('framework')))),
        'categories': sorted(list(set(m.get('category', '') for m in models if m.get('category')))),
        'statuses': sorted(list(set(m.get('status', '') for m in models if m.get('status')))),
    })


@api_train_models_bp.route('/admin/api/train-models', methods=['POST'])
def api_train_models_add():
    """新增训练模型。"""
    data = request.json or {}
    name = str(data.get('name', '')).strip()
    if not name:
        return jsonify({'error': '模型名称不能为空'}), 400
    train = _load_train_file()
    models = train.get('models', [])
    if any(m.get('name', '').strip().lower() == name.lower() for m in models):
        return jsonify({'error': '模型已存在：' + name}), 400
    fields = ('name', 'params', 'task', 'cluster', 'precision', 'framework', 'status', 'category', 'desc', 'source')
    model = {k: data.get(k) for k in fields if data.get(k) is not None and data.get(k) != ''}
    models.append(model)
    _save_train_file(train)
    return jsonify({'success': True, 'model': model})


@api_train_models_bp.route('/admin/api/train-models/<name>', methods=['GET', 'PUT'])
def api_train_models_update(name):
    """读取/更新训练模型（按 name 定位）。"""
    if request.method == 'GET':
        train = _load_train_file()
        for m in train.get('models', []):
            if m.get('name', '') == name:
                return jsonify({'model': m})
        return jsonify({'error': '模型不存在：' + name}), 404
    data = request.json or {}
    train = _load_train_file()
    models = train.get('models', [])
    for m in models:
        if m.get('name', '') == name:
            fields = ('name', 'params', 'task', 'cluster', 'precision', 'framework', 'status', 'category', 'desc', 'source')
            for k in fields:
                if k in data:
                    m[k] = data[k]
            _save_train_file(train)
            return jsonify({'success': True, 'model': m})
    return jsonify({'error': '模型不存在：' + name}), 404


@api_train_models_bp.route('/admin/api/train-models/<name>', methods=['DELETE'])
def api_train_models_delete(name):
    """删除训练模型（按 name 定位）。"""
    train = _load_train_file()
    models = train.get('models', [])
    new_models = [m for m in models if m.get('name', '') != name]
    if len(new_models) == len(models):
        return jsonify({'error': '模型不存在：' + name}), 404
    train['models'] = new_models
    _save_train_file(train)
    return jsonify({'success': True, 'deleted': name})


# 数据来源统计直接复用爬虫配置中的数据源名称与 URL
@api_train_models_bp.route('/admin/api/sources')
def api_sources():
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    train = load_json_cached(DATA_DIR / 'train-models.json') or {}
    train_models = train.get('models', [])

    # 统计各来源的模型数据（含推理模型和训练模型）
    stats = {}
    for m in models:
        src = m.get('source', '未知')
        if src not in stats:
            stats[src] = {'count': 0, 'supported': 0, 'experimental': 0}
        stats[src]['count'] += 1
        if m.get('supportLevel') == '✅ 已支持':
            stats[src]['supported'] += 1
        elif m.get('supportLevel') == '🔵 实验性':
            stats[src]['experimental'] += 1

    for m in train_models:
        src = m.get('source', '未知')
        if src not in stats:
            stats[src] = {'count': 0, 'supported': 0, 'experimental': 0}
        stats[src]['count'] += 1
        if m.get('status') == '已支持':
            stats[src]['supported'] += 1

    # 合并数据源配置（确保所有数据源都展示，包括暂无模型数据的）
    result = {}
    for src in load_crawler_sources():
        name = src.get('name') or src.get('key')
        s = stats.get(name, {'count': 0, 'supported': 0, 'experimental': 0})
        s['url'] = src.get('url', '')
        result[name] = s

    # 补充不在配置列表中的其他来源
    for name, s in stats.items():
        if name not in result:
            result[name] = s

    return jsonify(result)


# 小模型部署链接映射（基于 GitCode ModelZoo-PyTorch 仓库路径）
ACL_MODEL_BASE_URL = 'https://gitcode.com/Ascend/ModelZoo-PyTorch/tree/master'

# ACL_PyTorch 分类 → 子目录映射（built-in）
ACL_BUILTIN_CATEGORY_DIRS = {
    '语音': 'audio',
    '计算机视觉': 'cv',
    '嵌入': 'embedding',
    '具身智能': 'embodied_ai',
    '基础模型': 'foundation_models',
    'NLP': 'nlp',
    'OCR': 'ocr',
}

# ACL_PyTorch 分类 → 子目录映射（contrib）
ACL_CONTRIB_CATEGORY_DIRS = {
    '语音': 'audio',
    '计算机视觉': 'cv',
    '知识图谱': 'knowledge',
    'NLP': 'nlp',
    '强化学习': 'rl',
}

# PyTorch 分类 → 子目录映射（built-in）
PYTORCH_BUILTIN_CATEGORY_DIRS = {
    '语音': 'audio',
    '计算机视觉': 'cv',
    '自动驾驶': 'autonoumous_driving',
    '扩散模型': 'diffusion',
    '基础模型': 'foundation',
    'NLP': 'nlp',
    '多模态': 'multimodal',
    '强化学习': 'rl',
}

# PyTorch 分类 → 子目录映射（contrib）
PYTORCH_CONTRIB_CATEGORY_DIRS = {
    '语音': 'audio',
    '计算机视觉': 'cv',
    '自动驾驶': 'autonoumous_driving',
    '扩散模型': 'diffusion',
    '基础模型': 'foundation',
    'NLP': 'nlp',
    '多模态': 'multimodal',
    '强化学习': 'rl',
}


def enrich_acl_model(m):
    """为小模型补充部署链接"""
    m = dict(m)  # 不修改原始数据
    data_dir = m.get('data_dir', '')
    folder = m.get('folder', '')
    source = m.get('source', '')
    category = m.get('category', '')

    if data_dir == 'ACL_PyTorch' and folder:
        # ACL_PyTorch: {source}/{category_en}/{folder}/README.md
        sub_dir_map = ACL_BUILTIN_CATEGORY_DIRS if source == 'built-in' else ACL_CONTRIB_CATEGORY_DIRS
        sub_dir = sub_dir_map.get(category, '')
        if sub_dir:
            m['model_url'] = f'{ACL_MODEL_BASE_URL}/{data_dir}/{source}/{sub_dir}/{folder}/README.md'
        else:
            m['model_url'] = f'{ACL_MODEL_BASE_URL}/{data_dir}/ModeList.md'
    elif data_dir == 'PyTorch' and folder:
        # PyTorch: {source}/{category_en}/{folder}/README.md
        sub_dir_map = PYTORCH_BUILTIN_CATEGORY_DIRS if source == 'built-in' else PYTORCH_CONTRIB_CATEGORY_DIRS
        sub_dir = sub_dir_map.get(category, '')
        if sub_dir:
            m['model_url'] = f'{ACL_MODEL_BASE_URL}/{data_dir}/{source}/{sub_dir}/{folder}/README.md'
        else:
            m['model_url'] = f'{ACL_MODEL_BASE_URL}/{data_dir}'
    return m


@api_train_models_bp.route('/admin/api/acl-models')
def api_acl_models():
    """小模型数据（合并 ACL_PyTorch + PyTorch 两个目录）"""
    acl_models = load_json_cached(DATA_DIR / 'acl-pytorch-models.json') or []
    pytorch_models = load_json_cached(DATA_DIR / 'pytorch-models.json') or []

    # 为每个模型标记数据源目录
    for m in acl_models:
        m['data_dir'] = 'ACL_PyTorch'
    for m in pytorch_models:
        m['data_dir'] = 'PyTorch'

    models = acl_models + pytorch_models

    search = request.args.get('search', '').lower()
    category = request.args.get('category', '')
    source = request.args.get('source', '')
    data_dir = request.args.get('data_dir', '')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 50)

    filtered = models
    if search:
        filtered = [m for m in filtered if search in m.get('name', '').lower()
                    or search in m.get('folder', '').lower()
                    or search in m.get('description', '').lower()]
    if category and category != 'all':
        filtered = [m for m in filtered if m.get('category') == category]
    if source and source != 'all':
        filtered = [m for m in filtered if m.get('source') == source]
    if data_dir and data_dir != 'all':
        filtered = [m for m in filtered if m.get('data_dir') == data_dir]

    page_items, total, total_pages = paginate(filtered, page, page_size)

    # 为每个模型补充部署链接
    page_items = [enrich_acl_model(m) for m in page_items]

    categories = sorted(list(set(m.get('category', '') for m in models if m.get('category'))))
    sources = sorted(list(set(m.get('source', '') for m in models if m.get('source'))))
    data_dirs = sorted(list(set(m.get('data_dir', '') for m in models if m.get('data_dir'))))

    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'models': page_items,
        'categories': categories,
        'sources': sources,
        'data_dirs': data_dirs,
        'acl_total': len(acl_models),
        'pytorch_total': len(pytorch_models)
    })


def enrich_mindie_model(m):
    """为 MindIE 模型补充部署链接"""
    m = dict(m)  # 不修改原始数据
    data_dir = m.get('data_dir', '')
    folder = m.get('folder', '')
    if data_dir and folder:
        m['model_url'] = f'{ACL_MODEL_BASE_URL}/{data_dir}/{folder}/README.md'
    return m


@api_train_models_bp.route('/admin/api/mindie-models')
def api_mindie_models():
    """MindIE 模型数据"""
    mindie_models = load_json_cached(DATA_DIR / 'mindie-models.json') or []

    search = request.args.get('search', '').lower()
    category = request.args.get('category', '')
    source = request.args.get('source', '')
    data_dir = request.args.get('data_dir', '')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 50)

    filtered = mindie_models
    if search:
        filtered = [m for m in filtered if search in m.get('name', '').lower()
                    or search in m.get('folder', '').lower()
                    or search in m.get('description', '').lower()]
    if category and category != 'all':
        filtered = [m for m in filtered if m.get('category') == category]
    if source and source != 'all':
        filtered = [m for m in filtered if m.get('source') == source]
    if data_dir and data_dir != 'all':
        filtered = [m for m in filtered if m.get('data_dir') == data_dir]

    page_items, total, total_pages = paginate(filtered, page, page_size)

    # 为每个 MindIE 模型补充部署链接
    page_items = [enrich_mindie_model(m) for m in page_items]

    categories = sorted(list(set(m.get('category', '') for m in mindie_models if m.get('category'))))
    sources = sorted(list(set(m.get('source', '') for m in mindie_models if m.get('source'))))
    data_dirs = sorted(list(set(m.get('data_dir', '') for m in mindie_models if m.get('data_dir'))))

    # 按目录统计
    dir_stats = {}
    for m in mindie_models:
        d = m.get('data_dir', '未知')
        dir_stats[d] = dir_stats.get(d, 0) + 1

    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'models': page_items,
        'categories': categories,
        'sources': sources,
        'data_dirs': data_dirs,
        'dir_stats': dir_stats
    })



