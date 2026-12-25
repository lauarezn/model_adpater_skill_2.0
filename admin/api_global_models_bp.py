"""
api_global_models - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, paginate, _parse_int, save_json, DATA_DIR

api_global_models_bp = Blueprint('api_global_models', __name__)

# ============ 全球AI大模型列表（datalearner）============

def load_global_models():
    """加载全球AI大模型数据"""
    data = load_json_cached(DATA_DIR / 'global-models.json') or {}
    return data.get('models', []), data.get('pagination'), data.get('fetched_at')


@api_global_models_bp.route('/admin/api/global-models')
def api_global_models():
    """全球AI大模型列表数据（支持搜索/筛选/分页）
    筛选维度：类型(type)、机构(publisher)、商业用途(commercial)、规模(scale)
    """
    models, pagination, fetched_at = load_global_models()
    search = request.args.get('search', '').lower()
    mtype = request.args.get('type', '')
    publisher = request.args.get('publisher', '')
    commercial = request.args.get('commercial', '')
    scale = request.args.get('scale', '')
    lifecycle = request.args.get('lifecycle', '')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 24)

    filtered = models
    if search:
        filtered = [m for m in filtered
                    if search in m.get('model_abbr_name', '').lower()
                    or search in m.get('orgName', '').lower()
                    or search in (m.get('model_code') or '').lower()]
    if mtype and mtype != 'all':
        filtered = [m for m in filtered if m.get('model_TYPE_NAME') == mtype]
    if publisher and publisher != 'all':
        filtered = [m for m in filtered if m.get('orgName') == publisher]
    if commercial and commercial != 'all':
        filtered = [m for m in filtered if (m.get('commercial_usage') or '') == commercial]
    if scale and scale != 'all':
        filtered = [m for m in filtered if (m.get('scaleBucket') or '') == scale]
    if lifecycle and lifecycle != 'all':
        filtered = [m for m in filtered if (m.get('lifecycleStatus') or '') == lifecycle]

    page_items, total, total_pages = paginate(filtered, page, page_size)

    # 汇总筛选项
    types = sorted(list(set(m.get('model_TYPE_NAME', '') for m in models if m.get('model_TYPE_NAME'))))
    publishers = sorted(list(set(m.get('orgName', '') for m in models if m.get('orgName'))))
    commercials = sorted(list(set(m.get('commercial_usage', '') for m in models if m.get('commercial_usage'))))
    scales = sorted(list(set(m.get('scaleBucket', '') for m in models if m.get('scaleBucket'))))

    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'models': page_items,
        'filters': {
            'types': types,
            'publishers': publishers,
            'commercials': commercials,
            'scales': scales,
        },
        'meta': {
            'fetched_at': fetched_at,
            'total_all': len(models),
        }
    })


@api_global_models_bp.route('/admin/api/global-models/<model_id>', methods=['GET', 'PUT'])
def api_global_model_update(model_id):
    """Admin：读取/保存编辑后的全球AI大模型数据"""
    if request.method == 'GET':
        payload = load_json_cached(DATA_DIR / 'global-models.json') or {}
        for m in payload.get('models', []):
            if str(m.get('model_id')) == str(model_id):
                return jsonify({'model': m})
        return jsonify({'error': '模型不存在'}), 404
    data = request.json
    if not data:
        return jsonify({'error': '无效数据'}), 400
    payload = load_json_cached(DATA_DIR / 'global-models.json') or {}
    models = payload.get('models', [])
    for i, m in enumerate(models):
        if str(m.get('model_id')) == str(model_id):
            models[i].update(data)
            payload['models'] = models
            save_json(DATA_DIR / 'global-models.json', payload)
            return jsonify({'success': True, 'model': models[i]})
    return jsonify({'error': '模型不存在'}), 404



