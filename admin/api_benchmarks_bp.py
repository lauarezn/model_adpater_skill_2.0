"""
api_benchmarks - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, DATA_DIR

api_benchmarks_bp = Blueprint('api_benchmarks', __name__)

# ============ 大模型评测基准（datalearner）============

def load_benchmarks():
    """加载大模型评测基准数据"""
    data = load_json_cached(DATA_DIR / 'benchmarks.json') or {}
    return data.get('benchmarks', []), data.get('fetched_at')


@api_benchmarks_bp.route('/admin/api/benchmarks')
def api_benchmarks():
    """大模型评测基准列表数据（支持搜索/筛选/分页）
    筛选维度：类别(category)、语言(language)、难度(difficulty)、机构(institution)
    """
    benchmarks, fetched_at = load_benchmarks()
    search = request.args.get('search', '').lower()
    category = request.args.get('category', '')
    language = request.args.get('language', '')
    difficulty = request.args.get('difficulty', '')
    institution = request.args.get('institution', '')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 24)

    filtered = benchmarks
    if search:
        filtered = [b for b in filtered
                    if search in b.get('shortName', '').lower()
                    or search in b.get('fullName', '').lower()
                    or search in b.get('description', '').lower()
                    or search in b.get('category', '').lower()]
    if category and category != 'all':
        filtered = [b for b in filtered if b.get('category') == category]
    if language and language != 'all':
        filtered = [b for b in filtered if b.get('language') == language]
    if difficulty and difficulty != 'all':
        filtered = [b for b in filtered if (b.get('difficultyLevel') or '') == difficulty]
    if institution and institution != 'all':
        filtered = [b for b in filtered if b.get('institution') == institution]

    page_items, total, total_pages = paginate(filtered, page, page_size)

    # 汇总筛选项
    categories = sorted(list(set(b.get('category', '') for b in benchmarks if b.get('category'))))
    languages = sorted(list(set(b.get('language', '') for b in benchmarks if b.get('language'))))
    difficulties = sorted(list(set(b.get('difficultyLevel', '') for b in benchmarks if b.get('difficultyLevel'))))
    institutions = sorted(list(set(b.get('institution', '') for b in benchmarks if b.get('institution'))))

    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'benchmarks': page_items,
        'filters': {
            'categories': categories,
            'languages': languages,
            'difficulties': difficulties,
            'institutions': institutions,
        },
        'meta': {
            'fetched_at': fetched_at,
            'total_all': len(benchmarks),
        }
    })


@api_benchmarks_bp.route('/admin/api/benchmarks/<benchmark_id>', methods=['GET', 'PUT'])
def api_benchmark_update(benchmark_id):
    """Admin：读取/保存编辑后的评测基准数据"""
    if request.method == 'GET':
        payload = load_json_cached(DATA_DIR / 'benchmarks.json') or {}
        for b in payload.get('benchmarks', []):
            if str(b.get('id')) == str(benchmark_id):
                return jsonify({'benchmark': b})
        return jsonify({'error': '评测基准不存在'}), 404
    data = request.json
    if not data:
        return jsonify({'error': '无效数据'}), 400
    payload = load_json_cached(DATA_DIR / 'benchmarks.json') or {}
    benchmarks = payload.get('benchmarks', [])
    for i, b in enumerate(benchmarks):
        if str(b.get('id')) == str(benchmark_id):
            benchmarks[i].update(data)
            payload['benchmarks'] = benchmarks
            save_json(DATA_DIR / 'benchmarks.json', payload)
            return jsonify({'success': True, 'benchmark': benchmarks[i]})
    return jsonify({'error': '评测基准不存在'}), 404



