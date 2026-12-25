"""
api_models - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, save_json, paginate, filter_models, _parse_int, get_all_sources, get_all_categories, get_data_stats, DATA_DIR, BACKUP_FILES, BASE_DIR

api_models_bp = Blueprint('api_models', __name__)

# ============ Admin 路由 ============

@api_models_bp.route('/admin/api/stats')
def api_stats():
    return jsonify(get_data_stats())


@api_models_bp.route('/admin/api/models')
def api_models():
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    search = request.args.get('search', '')
    source = request.args.get('source', '')
    category = request.args.get('category', '')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 50)

    filtered = filter_models(models, search, source, category)
    page_items, total, total_pages = paginate(filtered, page, page_size)

    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'models': page_items,
        'sources': get_all_sources(),
        'categories': get_all_categories()
    })


@api_models_bp.route('/admin/api/models/<model_id>', methods=['GET'])
def api_model_get(model_id):
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    detail = load_json_cached(DATA_DIR / 'models-detail.json') or []
    m = next((x for x in models if x.get('id') == model_id), None)
    d = next((x for x in detail if x.get('id') == model_id), None)
    if not m:
        return jsonify({'error': '模型不存在'}), 404
    return jsonify({'model': m, 'detail': d})


@api_models_bp.route('/admin/api/models/<model_id>', methods=['PUT'])
def api_model_update(model_id):
    data = request.json
    if not data:
        return jsonify({'error': '无效数据'}), 400
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    for i, m in enumerate(models):
        if m.get('id') == model_id:
            models[i].update(data)
            save_json(DATA_DIR / 'models-lite.json', models)
            return jsonify({'success': True, 'model': models[i]})
    return jsonify({'error': '模型不存在'}), 404


@api_models_bp.route('/admin/api/models/<model_id>', methods=['DELETE'])
def api_model_delete(model_id):
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    new_models = [m for m in models if m.get('id') != model_id]
    if len(new_models) == len(models):
        return jsonify({'error': '模型不存在'}), 404
    save_json(DATA_DIR / 'models-lite.json', new_models)
    full_models = load_json_cached(DATA_DIR / 'models.json') or []
    full_models = [m for m in full_models if m.get('id') != model_id]
    save_json(DATA_DIR / 'models.json', full_models)
    return jsonify({'success': True, 'deleted': model_id})


@api_models_bp.route('/admin/api/models/batch', methods=['POST'])
def api_models_batch():
    action = request.json.get('action')
    ids = request.json.get('ids', [])
    if not ids:
        return jsonify({'error': '请选择模型'}), 400
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    if action == 'delete':
        new_models = [m for m in models if m.get('id') not in ids]
        save_json(DATA_DIR / 'models-lite.json', new_models)
        full_models = load_json_cached(DATA_DIR / 'models.json') or []
        full_models = [m for m in full_models if m.get('id') not in ids]
        save_json(DATA_DIR / 'models.json', full_models)
        return jsonify({'success': True, 'deleted': len(ids), 'remaining': len(new_models)})
    elif action == 'export':
        selected = [m for m in models if m.get('id') in ids]
        return jsonify({'success': True, 'models': selected, 'count': len(selected)})
    return jsonify({'error': '未知操作'}), 400


# 爬虫控制接口移至 admin/crawler_bp.py
# 数据备份接口移至 admin/backup_bp.py



