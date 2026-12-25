"""
api_hardware - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, save_json, DATA_DIR

api_hardware_bp = Blueprint('api_hardware', __name__)

# ============ 全球硬件参数管理（Admin 增删改查）============

HARDWARE_SOURCES = {
    'ascend': DATA_DIR / 'hardware.json',
    'nv': DATA_DIR / 'nv-hardware.json',
}


def load_hardware_source(source):
    """按来源加载硬件列表"""
    fp = HARDWARE_SOURCES.get(source)
    if not fp:
        return None
    return load_json(fp) or []


def save_hardware_source(source, items):
    """保存硬件列表到对应来源文件"""
    fp = HARDWARE_SOURCES[source]
    save_json(fp, items)


@api_hardware_bp.route('/admin/api/hardware-params')
def api_hardware_params():
    """全球硬件参数列表（hardware.json + nv-hardware.json 合并，带 source 标识）"""
    source = request.args.get('source', '')
    search = request.args.get('search', '').lower()
    hw_type = request.args.get('type', '')

    all_items = []
    for src in HARDWARE_SOURCES:
        for h in load_hardware_source(src):
            item = dict(h)
            item['_source'] = src
            all_items.append(item)

    filtered = all_items
    if source and source != 'all':
        filtered = [h for h in filtered if h.get('_source') == source]
    if search:
        filtered = [h for h in filtered
                    if search in h.get('name', '').lower()
                    or search in h.get('chip', '').lower()
                    or search in h.get('type', '').lower()
                    or search in h.get('id', '').lower()]
    if hw_type and hw_type != 'all':
        filtered = [h for h in filtered if h.get('type') == hw_type]

    # 汇总类型
    types = sorted(list(set(h.get('type', '') for h in all_items if h.get('type'))))
    return jsonify({
        'total': len(filtered),
        'total_all': len(all_items),
        'hardware': filtered,
        'filters': {'types': types}
    })


@api_hardware_bp.route('/admin/api/hardware-params', methods=['POST'])
def api_hardware_param_create():
    """Admin：新增全球硬件参数"""
    data = request.json
    if not data:
        return jsonify({'error': '无效数据'}), 400
    source = data.pop('_source', 'ascend')
    if source not in HARDWARE_SOURCES:
        return jsonify({'error': '无效的数据来源'}), 400
    # 自动生成 id（若未提供）
    if not data.get('id'):
        base = data.get('name', 'hardware')
        data['id'] = re.sub(r'[^a-zA-Z0-9]+', '-', base).strip('-').lower() or 'hardware'
    items = load_hardware_source(source)
    items.append(data)
    save_hardware_source(source, items)
    return jsonify({'success': True, 'hardware': data})


@api_hardware_bp.route('/admin/api/hardware-params/<source>/<hw_id>', methods=['PUT'])
def api_hardware_param_update(source, hw_id):
    """Admin：更新全球硬件参数"""
    if source not in HARDWARE_SOURCES:
        return jsonify({'error': '无效的数据来源'}), 400
    data = request.json
    if not data:
        return jsonify({'error': '无效数据'}), 400
    data.pop('_source', None)
    items = load_hardware_source(source)
    for i, h in enumerate(items):
        if str(h.get('id')) == str(hw_id):
            items[i].update(data)
            save_hardware_source(source, items)
            return jsonify({'success': True, 'hardware': items[i]})
    return jsonify({'error': '硬件不存在'}), 404


@api_hardware_bp.route('/admin/api/hardware-params/<source>/<hw_id>', methods=['DELETE'])
def api_hardware_param_delete(source, hw_id):
    """Admin：删除全球硬件参数"""
    if source not in HARDWARE_SOURCES:
        return jsonify({'error': '无效的数据来源'}), 400
    items = load_hardware_source(source)
    new_items = [h for h in items if str(h.get('id')) != str(hw_id)]
    if len(new_items) == len(items):
        return jsonify({'error': '硬件不存在'}), 404
    save_hardware_source(source, new_items)
    return jsonify({'success': True})


# GPU_LIB 参数库移至 admin/gpu_lib_bp.py（load_gpu_lib 从该模块导入）



