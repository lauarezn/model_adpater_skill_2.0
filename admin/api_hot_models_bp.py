"""
api_hot_models - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, paginate, _parse_int, _http_get, DATA_DIR, HF_MIRROR_BASE

api_hot_models_bp = Blueprint('api_hot_models', __name__)

# ============ 最热模型排行榜（实时抓取 hf-mirror）============

HOT_MODELS_CACHE = {'data': None, 'fetched_at': None}
HOT_MODELS_CACHE_TTL = 600  # 缓存 10 分钟，避免频繁请求外部接口
HOT_MODELS_LOCK = threading.Lock()

# 任务类型中文映射
HOT_MODELS_PIPELINE_ZH = {
    'text-generation': '文本生成',
    'image-text-to-text': '多模态图文',
    'image-to-text': '图生文',
    'text-to-image': '文生图',
    'text-to-video': '文生视频',
    'image-to-video': '图生视频',
    'image-text-to-video': '图文生视频',
    'text-to-speech': '语音合成',
    'automatic-speech-recognition': '语音识别',
    'fill-mask': '填空',
    'sentence-similarity': '句向量',
    'zero-shot-image-classification': '零样本图像分类',
    'image-classification': '图像分类',
    'object-detection': '目标检测',
    'image-segmentation': '图像分割',
    'mask-generation': '掩码分割',
    'time-series-forecasting': '时序预测',
    'feature-extraction': '特征提取',
    'text-classification': '文本分类',
    'token-classification': '词元分类',
    'question-answering': '问答',
    'summarization': '摘要',
    'translation': '翻译',
    'text2text-generation': '文本到文本生成',
    'conversational': '对话',
    'audio-classification': '音频分类',
    'image-feature-extraction': '图像特征提取',
}


def _pipeline_zh(tag):
    """将 HF pipeline_tag 映射为中文，未知返回原值"""
    if not tag:
        return '未分类'
    return HOT_MODELS_PIPELINE_ZH.get(tag, tag)


def _fmt_size(num):
    """将数字格式化为易读的 K/M/B 形式"""
    if num is None:
        return '0'
    try:
        num = float(num)
    except (TypeError, ValueError):
        return str(num or 0)
    if num >= 1e9:
        return f'{num/1e9:.1f}B'
    if num >= 1e6:
        return f'{num/1e6:.1f}M'
    if num >= 1e3:
        return f'{num/1e3:.1f}K'
    return f'{int(num)}'


def _fetch_hf_hot_models(limit=50):
    """实时抓取 hf-mirror /api/models（默认按热度 trending 排序），返回模型排行榜列表。

    返回字段：rank、developer(开发商)、model_name、model_id、pipeline_tag(中文)、
    downloads(原始)、downloads_display、likes、trending_score、created_at、hf_url。
    """
    url = f'{HF_MIRROR_BASE}/api/models?limit={int(limit)}'
    raw = _http_get(url, timeout=30)
    arr = json.loads(raw)
    if not isinstance(arr, list):
        return []

    out = []
    for idx, m in enumerate(arr, start=1):
        mid = m.get('id') or m.get('modelId') or ''
        # id 形如 "org/ModelName"，斜杠前为开发商/作者
        if '/' in mid:
            developer, model_name = mid.split('/', 1)
        else:
            developer, model_name = '', mid
        pipeline = m.get('pipeline_tag') or ''
        downloads = m.get('downloads') or 0
        likes = m.get('likes') or 0
        out.append({
            'rank': idx,
            'developer': developer,
            'model_name': model_name,
            'model_id': mid,
            'pipeline_tag': pipeline,
            'pipeline_zh': _pipeline_zh(pipeline),
            'downloads': downloads,
            'downloads_display': _fmt_size(downloads),
            'likes': likes,
            'trending_score': m.get('trendingScore') or 0,
            'created_at': m.get('createdAt') or '',
            'hf_url': f'{HF_MIRROR_BASE}/{mid}',
        })
    return out


@api_hot_models_bp.route('/admin/api/hot-models')
def api_hot_models():
    """最热模型排行榜：实时抓取 hf-mirror，带 10 分钟缓存。

    参数：limit（默认 30，最大 100）、sort（trending/downloads/likes，默认 trending）
    """
    try:
        limit = _parse_int(request, 'limit', 30)
    except (TypeError, ValueError):
        limit = 30
    limit = max(1, min(limit, 100))
    sort_key = request.args.get('sort', 'trending')

    now = datetime.utcnow()
    # 命中缓存则直接返回（缓存存 limit=100 的完整数据，前端再按需裁剪）
    with HOT_MODELS_LOCK:
        cache_valid = (
            HOT_MODELS_CACHE['data'] is not None
            and HOT_MODELS_CACHE['fetched_at'] is not None
            and (now - HOT_MODELS_CACHE['fetched_at']).total_seconds() < HOT_MODELS_CACHE_TTL
        )
        if cache_valid:
            items = HOT_MODELS_CACHE['data']
            fetched_at = HOT_MODELS_CACHE['fetched_at']
        else:
            fetched_at = None
            items = None

    if items is None:
        try:
            items = _fetch_hf_hot_models(limit=100)
        except Exception as e:
            # 抓取失败时返回错误，前端展示失败提示
            return jsonify({'success': False, 'error': f'抓取 hf-mirror 失败：{e}'}), 502
        with HOT_MODELS_LOCK:
            HOT_MODELS_CACHE['data'] = items
            HOT_MODELS_CACHE['fetched_at'] = now
        fetched_at = now

    # 排序
    if sort_key == 'downloads':
        items = sorted(items, key=lambda x: x['downloads'], reverse=True)
        for i, it in enumerate(items, start=1):
            it['rank'] = i
    elif sort_key == 'likes':
        items = sorted(items, key=lambda x: x['likes'], reverse=True)
        for i, it in enumerate(items, start=1):
            it['rank'] = i
    # trending 为默认顺序，rank 已按返回顺序编号

    page_items = items[:limit]
    fetched_iso = fetched_at.isoformat() if fetched_at else None
    return jsonify({
        'success': True,
        'total': len(items),
        'limit': limit,
        'sort': sort_key,
        'fetched_at': fetched_iso,
        'models': page_items,
    })



