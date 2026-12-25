"""
api_community - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
import urllib.request, urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, _http_get, _no_cache, DATA_DIR, BASE_DIR

api_community_bp = Blueprint('api_community', __name__)

# ============ 社区日报（community-daily 看板集成）============

# 上游快照地址（与 community-daily/core.py 保持一致），优先使用环境变量覆盖
_COMMUNITY_SNAPSHOT_URLS = tuple(dict.fromkeys(url for url in (
    os.environ.get('PAE_COMMUNITY_SNAPSHOT_URL', '').strip(),
    'https://fastly.jsdelivr.net/gh/hucheng-star/vllm-ascend-monitor@main/data/state.json',
    'https://gcore.jsdelivr.net/gh/hucheng-star/vllm-ascend-monitor@main/data/state.json',
    'https://raw.githubusercontent.com/hucheng-star/vllm-ascend-monitor/main/data/state.json',
) if url))
_COMMUNITY_SNAPSHOT_TTL = 600
_COMMUNITY_SNAPSHOT_MIN_REFRESH = 30
_COMMUNITY_SNAPSHOT_CACHE = {'at': 0.0, 'body': None, 'lock': threading.Lock()}


def _fetch_community_snapshot():
    errors = []
    for url in _COMMUNITY_SNAPSHOT_URLS:
        try:
            req = urllib.request.Request(
                url, headers={'User-Agent': 'pae-community-daily', 'Accept': 'application/json'})
            with urllib.request.urlopen(req, timeout=20) as upstream:
                body = upstream.read()
            if not body.lstrip().startswith(b'{'):
                raise ValueError('response is not a JSON object')
            return body
        except Exception as exc:
            errors.append('%s: %s' % (url, exc))
    raise RuntimeError('快照不可用：' + ('; '.join(errors) or '未配置快照地址'))


@api_community_bp.route('/community-daily/api/snapshot')
def community_daily_snapshot():
    """代理社区日报上游快照，带 10 分钟缓存与旧快照兜底。"""
    refresh = request.args.get('refresh') == '1'
    now = time.monotonic()
    with _COMMUNITY_SNAPSHOT_CACHE['lock']:
        cached = _COMMUNITY_SNAPSHOT_CACHE['body']
        age = now - float(_COMMUNITY_SNAPSHOT_CACHE['at'] or 0)
        if cached and age < (_COMMUNITY_SNAPSHOT_MIN_REFRESH if refresh else _COMMUNITY_SNAPSHOT_TTL):
            resp = Response(cached, mimetype='application/json')
            _no_cache(resp)
            return resp
        try:
            body = _fetch_community_snapshot()
        except Exception as exc:
            if cached:
                resp = Response(cached, mimetype='application/json')
                _no_cache(resp)
                return resp
            return jsonify({'error': str(exc)}), 502
        _COMMUNITY_SNAPSHOT_CACHE.update(at=now, body=body)
    resp = Response(body, mimetype='application/json')
    _no_cache(resp)
    return resp





