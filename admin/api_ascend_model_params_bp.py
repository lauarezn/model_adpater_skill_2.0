"""
昇腾模型适配清单-模型参数 Blueprint

数据源：
- 模型清单：昇腾模型适配清单大模型（Ascend-model-search/data/ascend_model_with_adapter.json）
- 参数：逐个读取对应模型仓库（GitCode / Modelers）根目录 config.json 解析架构字段
数据文件：data/ascend-model-params.json
"""
import os
import json
import time
import base64
import shutil
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from flask import Blueprint, jsonify, request

from admin.common import BASE_DIR, DATA_DIR, load_json, save_json, paginate, _parse_int

api_ascend_model_params_bp = Blueprint('api_ascend_model_params', __name__)

ASCEND_MODEL_PARAMS_FILE = DATA_DIR / 'ascend-model-params.json'

# 字段与「全球AI模型参数」保持一致，便于后台统一展示/编辑
ASCEND_MODEL_PARAMS_FIELDS = [
    'modelCode', 'name', 'totalParams', 'activeParams', 'layers',
    'attentionHeads', 'kvHeads', 'headDim', 'context', 'architecture', 'isMoE',
    'modelType', 'adapterStatus', 'source', 'repoUrl',
]

_HTTP_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
            '(KHTML, like Gecko) Chrome/120.0 Safari/537.36')

_GITCODE_HEADERS = {
    'User-Agent': _HTTP_UA,
    'Accept': 'application/json, text/plain, */*',
    'Referer': 'https://gitcode.com/',
    'Origin': 'https://gitcode.com',
}

_MODELERS_HEADERS = {
    'User-Agent': _HTTP_UA,
    'Accept': 'application/json, text/plain, */*',
    'Referer': 'https://modelers.cn/',
    'Origin': 'https://modelers.cn',
}


def _resolve_ascend_adapter_path():
    """按优先级定位昇腾模型适配清单大模型数据文件。"""
    env_path = os.environ.get('ASCEND_ADAPTER_JSON', '').strip()
    candidates = []
    if env_path:
        candidates.append(Path(env_path))
    candidates.extend([
        DATA_DIR / 'ascend_model_with_adapter.json',
        BASE_DIR.parent / 'Ascend-model-search' / 'data' / 'ascend_model_with_adapter.json',
    ])
    for p in candidates:
        if p.is_file():
            return p
    return None


def load_ascend_model_params():
    return load_json(ASCEND_MODEL_PARAMS_FILE) or []


def save_ascend_model_params(items):
    save_json(ASCEND_MODEL_PARAMS_FILE, items)


_thread_local = threading.local()


def _get_session():
    """每线程复用 requests.Session（keep-alive 连接池），显著减少 TLS 握手开销。"""
    import requests
    sess = getattr(_thread_local, 'session', None)
    if sess is None:
        sess = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=8)
        sess.mount('https://', adapter)
        sess.mount('http://', adapter)
        _thread_local.session = sess
    return sess


def _get_json(url, headers, timeout=12, retries=3):
    """GET JSON；返回 (data, error)。

    error 为 None 表示成功；'notfound' 表示资源不存在（HTTP 400/403/404）；
    其它字符串表示网络/解析错误。对 429/5xx/DNS 抖动做退避重试。
    """
    last_err = None
    backoff = [0.5, 1.5]
    for attempt in range(retries):
        try:
            resp = _get_session().get(url, headers=headers,
                                      timeout=(6, timeout), allow_redirects=True)
            if resp.status_code in (400, 403, 404):
                return None, 'notfound'
            if resp.status_code == 429:
                last_err = 'HTTP 429'
                ra = resp.headers.get('Retry-After')
                if ra:
                    try:
                        time.sleep(min(int(ra), 10))
                    except (TypeError, ValueError):
                        pass
            elif resp.status_code >= 500:
                last_err = f'HTTP {resp.status_code}'
            elif resp.status_code >= 400:
                last_err = f'HTTP {resp.status_code}'
            else:
                try:
                    return resp.json(), None
                except ValueError:
                    last_err = '响应不是有效 JSON'
        except Exception as e:  # noqa: BLE001 - 外部站点网络抖动统一重试
            last_err = str(e)
        if attempt < retries - 1:
            time.sleep(backoff[min(attempt, len(backoff) - 1)])
    return None, last_err or '请求失败'





def _deep_find(cfg, key):
    """递归查找嵌套 config 中的字段，优先 text_config（多模态模型文本部分）。"""
    if not isinstance(cfg, dict):
        return None
    if 'text_config' in cfg and isinstance(cfg.get('text_config'), dict):
        v = cfg['text_config'].get(key)
        if v is not None and v != 0:
            return v
    if key in cfg:
        v = cfg[key]
        if v is not None and v != 0:
            return v
    for k, v in cfg.items():
        if k == 'text_config':
            continue
        if isinstance(v, dict):
            r = _deep_find(v, key)
            if r is not None:
                return r
    return None


def _parse_config(cfg):
    """从模型 config.json 解析架构参数。"""
    if not isinstance(cfg, dict):
        return {}
    base = cfg.get('text_config') if isinstance(cfg.get('text_config'), dict) else cfg
    model_type = (base or {}).get('model_type') or cfg.get('model_type')

    layers = _deep_find(cfg, 'num_hidden_layers')
    if layers is None:
        layers = _deep_find(cfg, 'num_layers')
    if layers is None:
        layers = _deep_find(cfg, 'n_layer')

    heads = _deep_find(cfg, 'num_attention_heads')
    if heads is None:
        heads = _deep_find(cfg, 'num_heads')
    if heads is None:
        heads = _deep_find(cfg, 'n_head')

    kv_heads = _deep_find(cfg, 'num_key_value_heads')
    if kv_heads is None:
        kv_heads = _deep_find(cfg, 'num_kv_heads')
    if kv_heads is None:
        kv_heads = heads

    hidden = _deep_find(cfg, 'hidden_size')
    if hidden is None:
        hidden = _deep_find(cfg, 'n_embd')
    if hidden is None:
        hidden = _deep_find(cfg, 'd_model')

    head_dim = None
    qk_nope = _deep_find(cfg, 'qk_nope_head_dim')
    qk_rope = _deep_find(cfg, 'qk_rope_head_dim')
    if qk_nope is not None and qk_rope is not None:
        head_dim = qk_nope + qk_rope
    else:
        head_dim = _deep_find(cfg, 'head_dim')
        if head_dim is None:
            head_dim = _deep_find(cfg, 'qk_head_dim')
        if head_dim is None and hidden is not None and heads:
            head_dim = int(hidden / heads)

    context = _deep_find(cfg, 'max_position_embeddings')
    if context is None:
        context = _deep_find(cfg, 'seq_length')
    if context is None:
        context = _deep_find(cfg, 'max_seq_len')
    if context is None:
        context = _deep_find(cfg, 'n_positions')

    # MoE 判断：专家字段或 model_type/architectures 含 moe
    arch_str = json.dumps({
        'model_type': model_type,
        'architectures': cfg.get('architectures') or (base or {}).get('architectures'),
    }, ensure_ascii=False).lower()
    is_moe = False
    for key in ('n_routed_experts', 'num_local_experts', 'num_experts',
                'num_experts_per_tok', 'moe_num_experts', 'moe_top_k',
                'moe_intermediate_size', 'moe_layers_enum'):
        v = _deep_find(cfg, key)
        if v not in (None, False, 0, ''):
            is_moe = True
            break
    if not is_moe and ('moe' in arch_str or 'mixture' in arch_str):
        is_moe = True

    out = {}
    if layers is not None:
        out['layers'] = layers
    if heads is not None:
        out['attentionHeads'] = heads
    if kv_heads is not None:
        out['kvHeads'] = kv_heads
    if head_dim not in (None, 0):
        out['headDim'] = head_dim
    if context is not None:
        out['context'] = context
    if model_type:
        out['modelType'] = model_type
    if layers is not None or heads is not None or context is not None or is_moe:
        out['isMoE'] = '是' if is_moe else '否'
        out['architecture'] = 'MoE' if is_moe else 'Dense'
    # 部分 config 直接给出参数量字段（非标准字段，存在则采用）
    for src_key, dst_key in (('total_params', 'totalParams'),
                             ('num_parameters', 'totalParams'),
                             ('active_params', 'activeParams')):
        v = _deep_find(cfg, src_key)
        if isinstance(v, (int, float)) and v > 0:
            out.setdefault(dst_key, v)
    return out


def _decode_config_text(cfg, source):
    if source == 'gitcode':
        content = cfg.get('content')
        if not content:
            return None
        text = base64.b64decode(content).decode('utf-8', errors='replace')
        return json.loads(text)
    stream = (cfg.get('data') or {}).get('stream') if isinstance(cfg.get('data'), dict) else None
    if not stream:
        return None
    text = base64.b64decode(stream).decode('utf-8', errors='replace')
    return json.loads(text)


def _fetch_gitcode_config(repo_path):
    """从 GitCode 仓库读取根目录 config.json（使用 raw 静态地址，避开 API 限流）。"""
    repo_path = repo_path.strip('/')
    last_err = None
    for branch in ('main', 'master'):
        url = f'https://raw.gitcode.com/{repo_path}/raw/{branch}/config.json'
        cfg, err = _get_json(url, _GITCODE_HEADERS)
        if isinstance(cfg, dict):
            return cfg, 'config.json'
        if err == 'notfound':
            continue
        if err:
            last_err = err
    if last_err:
        raise RuntimeError(last_err)
    # 根目录没有 config.json 即视为该仓库未包含模型配置文件
    # （GitCode 适配仓库多为部署文档，避免逐个拉取文件树造成限流）
    return None, None


def _fetch_modelers_config(repo_path):
    """从 Modelers 仓库读取 config.json（根目录，缺失时回退文件树查找）。"""
    repo_path = repo_path.strip('/')
    base = f'https://modelers.cn/coderepo/web/v1/file/{repo_path}'
    data, err = _get_json(f'{base}/content?path=config.json', _MODELERS_HEADERS)
    if data:
        try:
            cfg = _decode_config_text(data, 'modelers')
            if isinstance(cfg, dict):
                return cfg, 'config.json'
        except Exception:
            pass
    if err not in (None, 'notfound'):
        raise RuntimeError(err or 'Modelers 请求失败')

    # 根目录没有 config.json：列出文件树查找
    listing, lerr = _get_json(f'{base}?ref=main', _MODELERS_HEADERS)
    tree = ((listing or {}).get('data') or {}).get('tree') if isinstance(listing, dict) else None
    if isinstance(tree, list):
        paths = [x.get('path', '') for x in tree
                 if str(x.get('path', '')).lower().endswith('config.json')]
        paths.sort(key=lambda p: (p.count('/'), len(p)))
        for path in paths[:3]:
            q = urllib.parse.quote(path, safe='/')
            item, _ = _get_json(f'{base}/content?path={q}', _MODELERS_HEADERS)
            if item:
                try:
                    cfg = _decode_config_text(item, 'modelers')
                    if isinstance(cfg, dict):
                        return cfg, path
                except Exception:
                    continue
    return None, None


def _repo_path_from_url(url):
    """从模型 url 解析仓库路径（owner/repo）与来源。"""
    url = (url or '').strip()
    if 'gitcode.com/' in url:
        path = url.split('gitcode.com/', 1)[1].strip('/')
        return 'gitcode', path
    if 'modelers.cn/models/' in url:
        path = url.split('modelers.cn/models/', 1)[1].strip('/')
        return 'modelers', path
    return None, None


def _fetch_config_for_url(url):
    """按 url 来源抓取并解析 config.json，返回 (fields, path, source) 或抛错。"""
    source, repo_path = _repo_path_from_url(url)
    if not source or not repo_path:
        return None, None, None
    if source == 'gitcode':
        cfg, path = _fetch_gitcode_config(repo_path)
    else:
        cfg, path = _fetch_modelers_config(repo_path)
    if not cfg:
        return None, None, source
    return _parse_config(cfg), path, source


def _large_model_groups():
    """读取昇腾模型适配清单大模型，按 full_name 合并多来源记录。"""
    path = _resolve_ascend_adapter_path()
    if not path:
        return []
    raw = load_json(path) or {}
    models = raw.get('models', []) or []
    groups = {}
    order = []
    for m in models:
        code = (m.get('full_name') or m.get('name') or '').strip()
        if not code:
            continue
        url = (m.get('url') or '').strip()
        if code not in groups:
            groups[code] = {
                'modelCode': code,
                'name': (m.get('name') or m.get('model_name') or code).strip(),
                'modelType': m.get('model_type') or '',
                'adapterStatus': m.get('adapter_status') or '',
                'repoUrl': url,
                'urls': [url] if url else [],
            }
            order.append(code)
        elif url and url not in groups[code]['urls']:
            groups[code]['urls'].append(url)
    return [groups[c] for c in order]


def _has_params(m):
    return any(m.get(k) is not None and m.get(k) != ''
               for k in ('totalParams', 'activeParams', 'layers', 'attentionHeads',
                         'kvHeads', 'headDim', 'context'))


# ============ 同步任务（后台线程 + 进度查询） ============
_sync_lock = threading.Lock()
_sync_state = {
    'running': False, 'total': 0, 'done': 0, 'fetched': 0,
    'missing': 0, 'failed': 0, 'skipped': 0, 'force': False,
    'started_at': None, 'finished_at': None, 'message': '',
}


def _set_sync_state(**kw):
    with _sync_lock:
        _sync_state.update(kw)


def _sync_one(group, force, old):
    """处理单个模型：必要时抓取 config.json，返回更新后的条目与状态。"""
    code = group['modelCode']
    base_item = {
        'modelCode': code,
        'name': group['name'],
        'modelType': group['modelType'],
        'adapterStatus': group['adapterStatus'],
        'repoUrl': group['repoUrl'],
        'source': (old or {}).get('source') or '',
        'totalParams': (old or {}).get('totalParams'),
        'activeParams': (old or {}).get('activeParams'),
        'layers': (old or {}).get('layers'),
        'attentionHeads': (old or {}).get('attentionHeads'),
        'kvHeads': (old or {}).get('kvHeads'),
        'headDim': (old or {}).get('headDim'),
        'context': (old or {}).get('context'),
        'architecture': (old or {}).get('architecture'),
        'isMoE': (old or {}).get('isMoE'),
        'configPath': (old or {}).get('configPath'),
        'configCheckedAt': None if force else (old or {}).get('configCheckedAt'),
        'configFetchedAt': None if force else (old or {}).get('configFetchedAt'),
    }
    if old:
        for k in ASCEND_MODEL_PARAMS_FIELDS:
            if k not in base_item or base_item[k] in (None, '') and old.get(k) is not None:
                base_item[k] = old.get(k)
        # 名称/类型/适配状态始终以清单为准
        base_item['name'] = group['name']
        base_item['modelType'] = group['modelType']
        base_item['adapterStatus'] = group['adapterStatus']
        if old.get('repoUrl'):
            base_item['repoUrl'] = old.get('repoUrl')

    need_fetch = force or not base_item.get('configCheckedAt')
    if not need_fetch:
        return base_item, 'skipped'

    last_err = None
    # 同模型存在多来源时优先 Modelers（config.json 命中率高且限流较宽松）
    urls = sorted(group['urls'], key=lambda u: 0 if 'modelers.cn' in u else 1)
    for url in urls:
        try:
            fields, cfg_path, source = _fetch_config_for_url(url)
        except Exception as e:  # noqa: BLE001 - 单模型失败不阻断整批
            last_err = str(e)
            continue
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        if fields is None:
            # 该来源无 config.json，继续尝试其它来源
            continue
        for k in ('layers', 'attentionHeads', 'kvHeads', 'headDim', 'context',
                  'architecture', 'isMoE', 'totalParams', 'activeParams'):
            if fields.get(k) is not None:
                base_item[k] = fields[k]
        base_item['source'] = source or base_item.get('source') or ''
        base_item['repoUrl'] = url
        base_item['configPath'] = cfg_path
        base_item['configCheckedAt'] = now
        base_item['configFetchedAt'] = now
        return base_item, 'fetched'

    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    if last_err:
        # 网络/限流等临时错误：不写入检查时间，下次增量同步可自动重试
        return base_item, 'failed'
    base_item['configCheckedAt'] = now
    return base_item, 'missing'


def sync_ascend_model_params(force=False):
    """同步昇腾模型适配清单大模型及其 config.json 参数。"""
    groups = _large_model_groups()
    # 优先处理含 Modelers 仓库的模型（config.json 命中率高），再处理 GitCode 仓库
    groups = sorted(groups, key=lambda g: 0 if any('modelers.cn' in u for u in g['urls']) else 1)
    old_items = load_ascend_model_params()
    old_by_code = {m.get('modelCode'): m for m in old_items if m.get('modelCode')}
    results = {}
    summary = {'total': len(groups), 'fetched': 0, 'missing': 0,
               'failed': 0, 'skipped': 0}

    _set_sync_state(running=True, total=len(groups), done=0, fetched=0,
                    missing=0, failed=0, skipped=0, force=bool(force),
                    started_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    finished_at=None, message='同步中...')

    def handle(group):
        item, status = _sync_one(group, force, old_by_code.get(group['modelCode']))
        return group['modelCode'], item, status

    max_workers = 16
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futs = [ex.submit(handle, g) for g in groups]
            done = 0
            for fut in as_completed(futs):
                code, item, status = fut.result()
                results[code] = item
                summary[status] += 1
                done += 1
                if done % 20 == 0 or done == len(groups):
                    with _sync_lock:
                        _sync_state.update(done=done, fetched=summary['fetched'],
                                           missing=summary['missing'],
                                           failed=summary['failed'],
                                           skipped=summary['skipped'])
                    if done % 200 == 0:
                        ordered = [results.get(g['modelCode']) for g in groups
                                   if results.get(g['modelCode'])]
                        save_ascend_model_params(ordered)
    except Exception as e:  # noqa: BLE001
        _set_sync_state(running=False, message=f'同步失败: {e}',
                        finished_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        raise

    ordered = [results.get(g['modelCode']) for g in groups if results.get(g['modelCode'])]
    # 保留不在清单中、但人工新增的条目（无 repoUrl 的新增项）
    for m in old_items:
        code = m.get('modelCode')
        if code and code not in results and not m.get('repoUrl'):
            ordered.append(m)

    # 写前备份
    try:
        if ASCEND_MODEL_PARAMS_FILE.exists():
            bak_dir = DATA_DIR / 'backups'
            bak_dir.mkdir(exist_ok=True)
            ts = datetime.now().strftime('%Y%m%d_%H%M%S')
            shutil.copy(ASCEND_MODEL_PARAMS_FILE, bak_dir / f'ascend-model-params-backup-{ts}.json')
    except Exception:
        pass

    save_ascend_model_params(ordered)
    _set_sync_state(running=False, done=len(groups),
                    fetched=summary['fetched'], missing=summary['missing'],
                    failed=summary['failed'], skipped=summary['skipped'],
                    finished_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    message='同步完成')
    summary['total_saved'] = len(ordered)
    return summary


def _start_sync_thread(force=False):
    with _sync_lock:
        if _sync_state['running']:
            return False
        _sync_state['running'] = True
        _sync_state['message'] = '启动中...'
    t = threading.Thread(target=_safe_sync, kwargs={'force': force}, daemon=True)
    t.start()
    return True


def _safe_sync(force=False):
    try:
        sync_ascend_model_params(force=force)
    except Exception as e:  # noqa: BLE001
        _set_sync_state(running=False, message=f'同步失败: {e}',
                        finished_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S'))


# ============ API 路由 ============
@api_ascend_model_params_bp.route('/admin/api/ascend-model-params')
def api_ascend_model_params_list():
    """昇腾模型适配清单-模型参数列表（搜索/筛选/分页）"""
    search = request.args.get('search', '').lower()
    has_params = request.args.get('hasParams', '')
    source = request.args.get('source', '')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 50)

    items = load_ascend_model_params()
    if source:
        items = [m for m in items if (m.get('source') or '') == source]
    if search:
        items = [m for m in items
                 if search in (m.get('name') or '').lower()
                 or search in (m.get('modelCode') or '').lower()
                 or search in (m.get('repoUrl') or '').lower()]
    if has_params == 'yes':
        items = [m for m in items if _has_params(m)]
    elif has_params == 'no':
        items = [m for m in items if not _has_params(m)]

    page_items, total, total_pages = paginate(items, page, page_size)
    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'total_all': len(load_ascend_model_params()),
        'models': page_items,
    })


@api_ascend_model_params_bp.route('/admin/api/ascend-model-params', methods=['POST'])
def api_ascend_model_params_create():
    """Admin：新增昇腾模型参数"""
    data = request.json or {}
    code = (data.get('modelCode') or '').strip() or (data.get('name') or '').strip()
    if not code:
        return jsonify({'error': '模型标识不能为空'}), 400
    name = (data.get('name') or '').strip()
    if not name:
        return jsonify({'error': '模型名称不能为空'}), 400
    items = load_ascend_model_params()
    if any(m.get('modelCode') == code for m in items):
        return jsonify({'error': '该模型已存在'}), 400
    item = {f: data.get(f) for f in ASCEND_MODEL_PARAMS_FIELDS}
    item['modelCode'] = code
    item['name'] = name
    items.append(item)
    save_ascend_model_params(items)
    return jsonify({'success': True, 'model': item})


@api_ascend_model_params_bp.route('/admin/api/ascend-model-params/<path:amp_code>', methods=['PUT'])
def api_ascend_model_params_update(amp_code):
    """Admin：更新昇腾模型参数（按 modelCode 匹配）"""
    from urllib.parse import unquote
    amp_code = unquote(amp_code)
    data = request.json or {}
    items = load_ascend_model_params()
    for i, m in enumerate(items):
        if m.get('modelCode') == amp_code:
            new_code = (data.get('modelCode') or '').strip()
            if new_code and new_code != amp_code:
                if any(x.get('modelCode') == new_code for x in items):
                    return jsonify({'error': '模型标识已存在'}), 400
                items[i]['modelCode'] = new_code
            for f in ASCEND_MODEL_PARAMS_FIELDS:
                if f != 'modelCode' and f in data:
                    items[i][f] = data[f]
            save_ascend_model_params(items)
            return jsonify({'success': True, 'model': items[i]})
    return jsonify({'error': '模型不存在'}), 404


@api_ascend_model_params_bp.route('/admin/api/ascend-model-params/<path:amp_code>', methods=['DELETE'])
def api_ascend_model_params_delete(amp_code):
    """Admin：删除昇腾模型参数（按 modelCode 匹配）"""
    from urllib.parse import unquote
    amp_code = unquote(amp_code)
    items = load_ascend_model_params()
    new_items = [m for m in items if m.get('modelCode') != amp_code]
    if len(new_items) == len(items):
        return jsonify({'error': '模型不存在'}), 404
    save_ascend_model_params(new_items)
    return jsonify({'success': True})


@api_ascend_model_params_bp.route('/admin/api/ascend-model-params/sync', methods=['POST'])
def api_ascend_model_params_sync():
    """从昇腾模型适配清单同步模型清单并抓取 config.json 参数。

    请求体：{"force": false} 增量（跳过已抓取过的模型）；true 全量重抓。
    """
    data = request.json or {}
    force = bool(data.get('force'))
    if _start_sync_thread(force=force):
        return jsonify({'success': True, 'started': True,
                        'message': '同步任务已启动'})
    return jsonify({'success': True, 'started': False, 'running': True,
                    'message': '同步任务正在运行'})


@api_ascend_model_params_bp.route('/admin/api/ascend-model-params/sync/status')
def api_ascend_model_params_sync_status():
    with _sync_lock:
        state = dict(_sync_state)
    return jsonify(state)


@api_ascend_model_params_bp.route('/admin/api/ascend-model-params/fetch-config', methods=['POST'])
def api_ascend_model_params_fetch_config():
    """单个模型重新抓取 config.json 并回填参数。"""
    data = request.json or {}
    code = (data.get('code') or '').strip()
    if not code:
        return jsonify({'error': '缺少模型标识'}), 400
    items = load_ascend_model_params()
    rec = next((m for m in items if m.get('modelCode') == code), None)
    if not rec:
        return jsonify({'error': '模型不存在'}), 404

    urls = [rec.get('repoUrl')]
    # 兼容同模型多来源（清单中可能有 GitCode + Modelers 两个地址）
    for g in _large_model_groups():
        if g['modelCode'] == code:
            for u in g['urls']:
                if u and u not in urls:
                    urls.append(u)
            break

    last_err = None
    for url in urls:
        if not url:
            continue
        try:
            fields, cfg_path, source = _fetch_config_for_url(url)
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
            continue
        if fields is None:
            continue
        for k in ('layers', 'attentionHeads', 'kvHeads', 'headDim', 'context',
                  'architecture', 'isMoE', 'totalParams', 'activeParams'):
            if fields.get(k) is not None:
                rec[k] = fields[k]
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        rec['source'] = source or rec.get('source') or ''
        rec['repoUrl'] = url
        rec['configPath'] = cfg_path
        rec['configCheckedAt'] = now
        rec['configFetchedAt'] = now
        save_ascend_model_params(items)
        return jsonify({'success': True, 'model': rec, 'configPath': cfg_path})

    return jsonify({'error': last_err or '未在对应模型仓库中找到 config.json'}), 404
