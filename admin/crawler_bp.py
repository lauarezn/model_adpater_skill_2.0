"""
爬虫控制 Blueprint
提供 /admin/api/crawler/* 接口
"""
import sys
import threading
import subprocess
import select
from datetime import datetime

from flask import Blueprint, jsonify, request

from admin.common import DATA_DIR, SCRIPTS_DIR, load_json, save_json

crawler_bp = Blueprint('crawler', __name__)

# ============ 爬虫状态 ============
CRAWLER_STATUS_FILE = DATA_DIR / 'crawler-status.json'
CRAWLER_CONFIG_FILE = DATA_DIR / 'crawler-config.json'

crawler_status = {
    'running': False,
    'last_run': None,
    'last_status': None,
    'progress': '',
    'pid': None,
    'log': [],
    'history': []
}

CRAWLER_LOCK = threading.RLock()


def _load_crawler_status():
    data = load_json(CRAWLER_STATUS_FILE) or {}
    if isinstance(data, dict):
        crawler_status['last_run'] = data.get('last_run')
        crawler_status['last_status'] = data.get('last_status')
        crawler_status['log'] = data.get('log', [])
        crawler_status['history'] = data.get('history', [])
    return crawler_status


def _save_crawler_status():
    try:
        with CRAWLER_LOCK:
            save_json(CRAWLER_STATUS_FILE, crawler_status)
    except Exception:
        pass


# ============ 爬虫配置 ============
CRAWLER_PARSERS = [
    {'key': 'ascend_model_ecosystem', 'label': 'Ascend Model Ecosystem'},
    {'key': 'vllm_ascend', 'label': 'vLLM Ascend'},
    {'key': 'vllm_ascend_gitcode', 'label': 'vLLM Ascend (GitCode)'},
    {'key': 'vllm_omni', 'label': 'vLLM Omni'},
    {'key': 'sglang_ascend', 'label': 'SGLang Ascend'},
    {'key': 'gitcode_ai', 'label': 'GitCode AI'},
    {'key': 'ascend_sact', 'label': 'Ascend-SACT'},
    {'key': 'mindspeed_mm', 'label': 'MindSpeed-MM'},
    {'key': 'mindspeed_llm', 'label': 'MindSpeed-LLM'},
]
CRAWLER_PARSER_KEYS = {p['key'] for p in CRAWLER_PARSERS}

DEFAULT_CRAWLER_SOURCES = [
    {'key': 'ascend_model_ecosystem', 'name': 'Ascend Model Ecosystem',
     'url': 'https://gitcode.com/ascend-model-ecosystem', 'enabled': True},
    {'key': 'vllm_ascend', 'name': 'vLLM Ascend',
     'url': 'https://docs.vllm.ai/projects/ascend/zh-cn/latest/user_guide/support_matrix/supported_models.html', 'enabled': False},
    {'key': 'vllm_omni', 'name': 'vLLM Omni',
     'url': 'https://docs.vllm.ai/projects/vllm-omni/en/latest/models/supported_models/', 'enabled': False},
    {'key': 'sglang_ascend', 'name': 'SGLang Ascend',
     'url': 'https://docs.sglang.io/docs/hardware-platforms/ascend-npus/ascend_npu_support_models', 'enabled': False},
    {'key': 'gitcode_ai', 'name': 'GitCode AI',
     'url': 'https://gitcode.com/channels/ascend-ecosystem', 'enabled': False},
    {'key': 'ascend_sact', 'name': 'Ascend-SACT',
     'url': 'https://gitcode.com/org/Ascend-SACT/repos', 'enabled': False},
    {'key': 'mindspeed_mm', 'name': 'MindSpeed-MM',
     'url': 'https://raw.gitcode.com/Ascend/MindSpeed-MM/raw/master/docs/zh/pytorch/supported_models.md', 'enabled': True},
    {'key': 'mindspeed_llm', 'name': 'MindSpeed-LLM',
     'url': 'https://raw.gitcode.com/Ascend/MindSpeed-LLM/raw/master/docs/zh/pytorch/models/supported_models.md', 'enabled': True},
]


def load_crawler_sources():
    data = load_json(CRAWLER_CONFIG_FILE)
    if isinstance(data, list) and data:
        return [s for s in data if isinstance(s, dict) and s.get('key')]
    return [dict(s) for s in DEFAULT_CRAWLER_SOURCES]


def save_crawler_sources(sources):
    save_json(CRAWLER_CONFIG_FILE, sources)


def _validate_crawler_source(payload, require_key=True):
    key = (payload.get('key') or '').strip()
    name = (payload.get('name') or '').strip()
    url = (payload.get('url') or '').strip()
    if require_key and key not in CRAWLER_PARSER_KEYS:
        return None, '不支持的解析器类型'
    if not name:
        return None, '请填写数据源名称'
    if not url.startswith(('http://', 'https://')):
        return None, 'URL 必须以 http:// 或 https:// 开头'
    return {'key': key, 'name': name, 'url': url,
            'enabled': bool(payload.get('enabled', True))}, None


# ============ 路由 ============

@crawler_bp.route('/admin/api/crawler/status')
def api_crawler_status():
    with CRAWLER_LOCK:
        snapshot = {
            'running': crawler_status['running'],
            'last_run': crawler_status['last_run'],
            'last_status': crawler_status['last_status'],
            'progress': crawler_status['progress'],
            'pid': crawler_status['pid'],
            'log': list(crawler_status['log']),
            'history': list(crawler_status['history']),
        }
    return jsonify(snapshot)


def execute_crawler(full=False, source_keys=None):
    crawler_status['running'] = True
    crawler_status['last_run'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    crawler_status['last_status'] = None
    crawler_status['log'] = []
    crawler_status['progress'] = '正在启动爬虫...'
    _save_crawler_status()

    def append_log(line):
        line = line.rstrip('\n')
        if not line:
            return
        with CRAWLER_LOCK:
            crawler_status['log'].append(line)
            if len(crawler_status['log']) > 200:
                crawler_status['log'] = crawler_status['log'][-200:]
            crawler_status['progress'] = line
            _save_crawler_status()

    src_label = f"（指定数据源: {','.join(source_keys)}）" if source_keys else ""
    append_log(f"[{crawler_status['last_run']}] 开始运行爬虫{src_label}...")
    try:
        cmd = [sys.executable, '-u', str(SCRIPTS_DIR / 'crawler.py')]
        if full:
            cmd.append('--full')
        if source_keys:
            cmd.append('--sources')
            cmd.append(','.join(source_keys))
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, cwd=str(DATA_DIR.parent)
        )
        crawler_status['pid'] = proc.pid
        _save_crawler_status()

        try:
            while True:
                rlist, _, _ = select.select([proc.stdout], [], [], 0.5)
                if rlist:
                    line = proc.stdout.readline()
                    if line:
                        append_log(line)
                        continue
                    if proc.poll() is not None:
                        break
                else:
                    if proc.poll() is not None:
                        for rest in proc.stdout:
                            append_log(rest)
                        break
            proc.wait(timeout=1)
        except Exception:
            pass

        if proc.returncode == 0:
            crawler_status['last_status'] = 'success'
            append_log('爬取完成')
        else:
            crawler_status['last_status'] = 'failed'
            append_log(f'爬虫异常退出，退出码: {proc.returncode}')
    except subprocess.TimeoutExpired:
        crawler_status['last_status'] = 'failed'
        append_log('爬虫执行超时（>10分钟）')
    except Exception as e:
        crawler_status['last_status'] = 'failed'
        append_log(f'爬虫执行失败: {str(e)}')
    finally:
        crawler_status['running'] = False
        crawler_status['pid'] = None
        crawler_status['history'].append({
            'time': crawler_status['last_run'],
            'status': crawler_status['last_status'],
            'summary': crawler_status['log'][-1] if crawler_status['log'] else ''
        })
        if len(crawler_status['history']) > 20:
            crawler_status['history'] = crawler_status['history'][-20:]
        append_log(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 爬虫执行结束（状态: {crawler_status['last_status']}）")
        _save_crawler_status()


@crawler_bp.route('/admin/api/crawler/run', methods=['POST'])
def api_crawler_run():
    if crawler_status['running']:
        return jsonify({'error': '爬虫正在运行中'}), 400

    body = request.json or {}
    full = bool(body.get('full'))
    source_keys = body.get('sources')
    if source_keys is not None:
        if not isinstance(source_keys, list) or not source_keys:
            return jsonify({'error': 'sources 必须是包含数据源 key 的列表'}), 400
        invalid = [k for k in source_keys if k not in CRAWLER_PARSER_KEYS]
        if invalid:
            return jsonify({'error': f'不支持的解析器: {", ".join(invalid)}'}), 400

    thread = threading.Thread(target=execute_crawler, args=(full, source_keys), daemon=True)
    thread.start()

    msg = '完整抓取已启动' if full else '爬虫已启动'
    if source_keys:
        msg += f'（指定数据源: {",".join(source_keys)}）'
    return jsonify({'success': True, 'message': msg, 'full': full, 'sources': source_keys})


@crawler_bp.route('/admin/api/crawler/config')
def api_crawler_config_get():
    return jsonify({
        'sources': load_crawler_sources(),
        'parsers': CRAWLER_PARSERS
    })


@crawler_bp.route('/admin/api/crawler/config', methods=['POST'])
def api_crawler_config_add():
    source, error = _validate_crawler_source(request.json or {})
    if error:
        return jsonify({'error': error}), 400
    sources = load_crawler_sources()
    if any(s.get('key') == source['key'] for s in sources):
        return jsonify({'error': '该解析器类型已存在，请直接编辑对应数据源'}), 400
    sources.append(source)
    save_crawler_sources(sources)
    return jsonify({'success': True, 'source': source, 'sources': sources})


@crawler_bp.route('/admin/api/crawler/config/<key>', methods=['PUT'])
def api_crawler_config_update(key):
    sources = load_crawler_sources()
    target = next((s for s in sources if s.get('key') == key), None)
    if not target:
        return jsonify({'error': '数据源不存在'}), 404

    payload = request.json or {}
    source, error = _validate_crawler_source({
        'key': key,
        'name': payload.get('name', target.get('name')),
        'url': payload.get('url', target.get('url')),
        'enabled': payload.get('enabled', target.get('enabled', True)),
    }, require_key=False)
    if error:
        return jsonify({'error': error}), 400

    target.update(source)
    save_crawler_sources(sources)
    return jsonify({'success': True, 'source': target, 'sources': sources})


@crawler_bp.route('/admin/api/crawler/config/<key>', methods=['DELETE'])
def api_crawler_config_delete(key):
    sources = load_crawler_sources()
    remaining = [s for s in sources if s.get('key') != key]
    if len(remaining) == len(sources):
        return jsonify({'error': '数据源不存在'}), 404
    save_crawler_sources(remaining)
    return jsonify({'success': True, 'sources': remaining})
