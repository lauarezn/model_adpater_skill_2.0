"""
api_detail_spec - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
import urllib.request, urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json, load_json_cached, paginate, _parse_int, DATA_DIR, DATALEARNER_DETAIL_BASE

api_detail_spec_bp = Blueprint('api_detail_spec', __name__)

# ============ 模型详情规格解析（供对比页逐项对比使用）============
# 从 DataLearner 模型详情页纯文本中提取核心规格项，返回结构化 JSON
_MODEL_SPEC_LABELS = [
    '上下文长度', '模型参数', '最大输出长度', '模型类型', '输入/输出模态',
    '发布时间', '模型文件大小', 'MoE架构', '总参数 / 激活参数', '知识截止',
    '代码开源状态', '预训练权重开源', '推理能力', '多语言支持',
]
_MODEL_SPEC_STOP = [
    ' 更新于', ' 浏览量', ' 在线体验', ' GitHub', ' Hugging', ' DeepSeek',
    ' 开源', ' 官方', ' 评测', ' 常见', ' 发布', ' 模型解读', ' 推理过程',
    ' 思考模式', ' 上下文长度', ' 最大输出', ' 模型类型', ' 输入/输出',
    ' 模型文件', ' MoE架构', ' 总参数', ' 知识截止', ' 代码开源',
    ' 预训练权重', ' 推理能力', ' 多语言', ' 模型参数',
]


@api_detail_spec_bp.route('/admin/api/global-models/detail-spec/<model_code>')
def api_global_model_detail_spec(model_code):
    """抓取 DataLearner 模型详情页并提取核心规格项，返回 JSON 供对比页逐项对比。"""
    if not re.fullmatch(r'[A-Za-z0-9\-_]+', model_code or ''):
        return jsonify({'error': '无效的模型标识'}), 400

    url = f'{DATALEARNER_DETAIL_BASE}/{model_code}'
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    }
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            html = resp.read().decode('utf-8', errors='replace')
    except Exception as e:
        return jsonify({'error': f'抓取详情失败: {str(e)}'}), 502

    # 转为纯文本，便于按「标签 值」模式提取
    text = re.sub(r'<script.*?</script>', ' ', html, flags=re.S)
    text = re.sub(r'<style.*?</style>', ' ', text, flags=re.S)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = re.sub(r'\s+', ' ', text)

    specs = {}
    for label in _MODEL_SPEC_LABELS:
        idx = text.find(label)
        if idx == -1:
            specs[label] = ''
            continue
        after = text[idx + len(label):]
        nextpos = len(after)
        # 截断到下一个已知标签
        for other in _MODEL_SPEC_LABELS:
            if other != label:
                p = after.find(other)
                if p != -1 and p < nextpos:
                    nextpos = p
        # 截断到常见边界词
        for sep in _MODEL_SPEC_STOP:
            p = after.find(sep)
            if p != -1 and p < nextpos and p < 200:
                nextpos = p
        val = after[:nextpos].strip().lstrip(': ').strip()
        specs[label] = val[:120]

    return jsonify({'model_code': model_code, 'specs': specs})


@api_detail_spec_bp.route('/admin/api/homepage/models/<model_id>')
def api_homepage_model_detail(model_id):
    """首页模型详情"""
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    detail = load_json_cached(DATA_DIR / 'models-detail.json') or []
    m = next((x for x in models if x.get('id') == model_id), None)
    d = next((x for x in detail if x.get('id') == model_id), None)
    if not m:
        return jsonify({'error': '模型不存在'}), 404
    return jsonify({'model': m, 'detail': d})


@api_detail_spec_bp.route('/admin/api/homepage/hardware')
def api_homepage_hardware():
    """首页硬件数据"""
    hardware = load_json_cached(DATA_DIR / 'hardware.json') or []
    search = request.args.get('search', '').lower()
    hw_type = request.args.get('type', '')
    chip = request.args.get('chip', '')

    filtered = hardware
    if search:
        filtered = [h for h in filtered if search in h.get('name', '').lower()
                    or search in h.get('type', '').lower()
                    or search in h.get('chip', '').lower()
                    or search in h.get('scenario', '').lower()]
    if hw_type and hw_type != 'all':
        filtered = [h for h in filtered if h.get('type') == hw_type]
    if chip and chip != 'all':
        filtered = [h for h in filtered if chip in h.get('chip', '')]

    chips = sorted(list(set(h.get('chip', '') for h in hardware if h.get('chip'))))
    # 首页/对比页不需要官网原始规格（体积较大），仅保留精简后的产品字段
    lightweight = []
    for h in filtered:
        item = dict(h)
        item.pop('officialSpecs', None)
        item.pop('officialMeta', None)
        lightweight.append(item)
    return jsonify({
        'hardware': lightweight,
        'chips': chips
    })


@api_detail_spec_bp.route('/admin/api/homepage/nv-hardware')
def api_homepage_nv_hardware():
    """首页 NV（NVIDIA）产品数据"""
    hardware = load_json_cached(DATA_DIR / 'nv-hardware.json') or []
    search = request.args.get('search', '').lower()
    chip = request.args.get('chip', '')

    filtered = hardware
    if search:
        filtered = [h for h in filtered if search in h.get('name', '').lower()
                    or search in h.get('type', '').lower()
                    or search in h.get('chip', '').lower()
                    or search in h.get('scenario', '').lower()]
    if chip and chip != 'all':
        filtered = [h for h in filtered if chip in h.get('chip', '')]

    chips = sorted(list(set(h.get('chip', '') for h in hardware if h.get('chip'))))
    return jsonify({
        'hardware': filtered,
        'chips': chips
    })


@api_detail_spec_bp.route('/admin/api/homepage/global-hardware')
def api_homepage_global_hardware():
    """全球 AI 硬件总览（多厂商硬件参数表）"""
    hardware = load_json_cached(DATA_DIR / 'global-hardware.json') or []

    vendor_counts = {}
    category_counts = {}
    for h in hardware:
        vendor_counts[h.get('vendor', '')] = vendor_counts.get(h.get('vendor', ''), 0) + 1
        category_counts[h.get('category', '')] = category_counts.get(h.get('category', ''), 0) + 1

    vendors = [{'name': k, 'count': v} for k, v in vendor_counts.items() if k]
    vendors.sort(key=lambda x: (-x['count'], x['name']))
    categories = sorted(k for k in category_counts if k)

    return jsonify({
        'hardware': hardware,
        'total': len(hardware),
        'vendors': vendors,
        'categories': categories,
    })



