"""
api_benchmark_detail - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
import urllib.request, urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, _http_get, DATA_DIR

api_benchmark_detail_bp = Blueprint('api_benchmark_detail', __name__)

# ============ 大模型评测基准详情（抓取 DataLearner 详情页数据）============

DATALEARNER_BENCHMARK_BASE = 'https://www.datalearner.com/benchmarks'


def extract_benchmark_initial_data(html):
    """从 DataLearner 基准详情页的 Next.js flight data 中提取 initialData JSON。
    返回 (benchmark, results, totalCount, offset, limit)，解析失败返回 (None, [], 0, 0, 0)。
    """
    # initialData 出现在某个 self.__next_f.push([1,"..."] ) 的 flight 字符串中
    i = html.find('initialData')
    if i == -1:
        return None, [], 0, 0, 0
    start = html.rfind('self.__next_f.push([1,"', 0, i)
    if start == -1:
        return None, [], 0, 0, 0
    paren = html.find('(', start)
    if paren == -1:
        return None, [], 0, 0, 0
    # 兼容两种 push 闭合格式：旧式带分号 "])；"，新式直接 "])"
    closing = html.find(');', paren)
    if closing == -1:
        closing = html.find('])', paren) + 1
    if closing == 0:
        return None, [], 0, 0, 0
    push_inner = html[paren + 1:closing]
    try:
        arr, _ = json.JSONDecoder().raw_decode(push_inner)
        inner = arr[1]  # 解码后的 flight 字符串
        ki = inner.find('initialData')
        colon = inner.find(':', ki)
        astart = inner.find('{', colon)
        obj, _ = json.JSONDecoder().raw_decode(inner[astart:])
        return (
            obj.get('benchmark'),
            obj.get('results') or [],
            obj.get('totalCount') or 0,
            obj.get('offset') or 0,
            obj.get('limit') or 0,
        )
    except Exception:
        return None, [], 0, 0, 0


@api_benchmark_detail_bp.route('/admin/api/benchmarks/detail/<benchmark_code>')
def api_benchmark_detail(benchmark_code):
    """代理抓取 DataLearner 对应评测基准详情页，解析其 initialData（基准信息 + 模型榜单），
    以 JSON 返回，供前端 benchmark_detail.html 渲染，避免跳转到 DataLearner 页面。
    """
    if not re.fullmatch(r'[A-Za-z0-9\-_]+', benchmark_code or ''):
        return jsonify({'error': '无效的基准标识'}), 400

    url = f'{DATALEARNER_BENCHMARK_BASE}/{benchmark_code}'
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

    benchmark, results, total_count, offset, limit = extract_benchmark_initial_data(html)
    if benchmark is None:
        return jsonify({'error': '未能解析该基准的详情数据'}), 502

    # 补充基准详情页链接
    benchmark['datalearnerUrl'] = url
    return jsonify({
        'benchmark': benchmark,
        'results': results,
        'totalCount': total_count,
        'offset': offset,
        'limit': limit,
    })



