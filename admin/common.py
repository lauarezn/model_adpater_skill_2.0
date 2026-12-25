"""
Admin 后台共享工具函数和配置
从原 server.py 提取，供各 Blueprint 模块使用
"""
import os
import re
import json
import time
import urllib.request
import urllib.parse
import threading
from pathlib import Path
try:
    from flask import jsonify, request
except ImportError:  # msmodeling 后端（无 Flask）也可复用 admin.common 中的纯工具
    jsonify = request = None

# ============ 路径配置 ============
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / 'data'
SCRIPTS_DIR = BASE_DIR / 'scripts'

# DataLearner 模型详情页地址前缀
DATALEARNER_DETAIL_BASE = 'https://www.datalearner.com/ai-models/pretrained-models'
# 全球模型清单与参数库文件
GLOBAL_MODELS_FILE = DATA_DIR / 'global-models.json'
MODEL_PARAMS_FILE = DATA_DIR / 'model-params.json'

# 需纳入备份的 JSON 数据文件清单
BACKUP_FILES = [
    'models.json', 'models-lite.json', 'models-detail.json',
    'train-models.json', 'hardware.json', 'nv-hardware.json', 'global-hardware.json',
    'crawl-status.json',
    'acl-pytorch-models.json', 'pytorch-models.json', 'mindie-models.json',
    'global-models.json', 'benchmarks.json', 'model-params.json', 'ascend-model-params.json',
    'gpu_lib.json', 'performance.json', 'users.json', 'crawler-config.json',
]

# Admin 鉴权 token
ADMIN_TOKEN = os.environ.get('ADMIN_TOKEN', '').strip()

# ============ JSON 文件操作 ============

def load_json(filepath):
    """加载 JSON 文件，文件不存在或解析失败时返回 None"""
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


# JSON 文件 mtime 缓存（高频只读数据）
_JSON_CACHE = {}
_JSON_CACHE_LOCK = threading.Lock()


def load_json_cached(filepath):
    """加载 JSON 文件，带 mtime 缓存"""
    try:
        mtime = os.path.getmtime(filepath)
    except OSError:
        return None
    with _JSON_CACHE_LOCK:
        hit = _JSON_CACHE.get(str(filepath))
        if hit and hit[0] == mtime:
            return hit[1]
    data = load_json(filepath)
    with _JSON_CACHE_LOCK:
        _JSON_CACHE[str(filepath)] = (mtime, data)
    return data


def _invalidate_json_cache(filepath):
    """使某个 JSON 文件的缓存失效"""
    key = str(filepath)
    with _JSON_CACHE_LOCK:
        if key in _JSON_CACHE:
            _JSON_CACHE.pop(key, None)


def save_json(filepath, data):
    """保存 JSON 文件"""
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    _invalidate_json_cache(filepath)


# ============ 通用工具函数 ============

def paginate(items, page, page_size):
    """通用分页函数"""
    total = len(items)
    start = (page - 1) * page_size
    end = start + page_size
    return items[start:end], total, max(1, (total + page_size - 1) // page_size)


def filter_models(models, search='', source='', category=''):
    """通用模型筛选函数"""
    if search:
        search = search.lower()
        models = [m for m in models if search in m.get('name', '').lower()
                  or search in m.get('developer', '').lower()
                  or search in m.get('id', '').lower()]
    if source:
        models = [m for m in models if m.get('source') == source]
    if category:
        models = [m for m in models if m.get('category') == category]
    return models


def _parse_int(req, key, default, min_val=None, max_val=None):
    """安全解析整型请求参数"""
    try:
        val = int(req.args.get(key, default))
    except (TypeError, ValueError):
        return default
    if min_val is not None and val < min_val:
        return min_val
    if max_val is not None and val > max_val:
        return max_val
    return val


def get_all_sources():
    """获取所有数据来源"""
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    return sorted(list(set(m.get('source', '') for m in models if m.get('source'))))


def get_all_categories():
    """获取所有分类"""
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    return sorted(list(set(m.get('category', '') for m in models if m.get('category'))))


def get_data_size_mb():
    """计算 data 目录下所有文件的总大小（MB）"""
    total_bytes = sum(
        os.path.getsize(DATA_DIR / f) for f in os.listdir(DATA_DIR)
        if os.path.isfile(DATA_DIR / f)
    )
    return round(total_bytes / 1024 / 1024, 2)


def get_data_stats():
    """获取数据统计信息"""
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    detail = load_json_cached(DATA_DIR / 'models-detail.json') or []
    train = load_json_cached(DATA_DIR / 'train-models.json') or {}
    hardware = load_json_cached(DATA_DIR / 'hardware.json') or []
    status = load_json(DATA_DIR / 'crawl-status.json') or {}

    categories = {}
    for m in models:
        cat = m.get('category', '其他')
        categories[cat] = categories.get(cat, 0) + 1

    sources = {}
    for m in models:
        src = m.get('source', '未知')
        sources[src] = sources.get(src, 0) + 1

    return {
        'total_models': len(models),
        'total_detail': len(detail),
        'total_train': len(train.get('models', [])),
        'total_hardware': len(hardware),
        'categories': categories,
        'sources': sources,
        'crawl_status': status,
        'data_size_mb': get_data_size_mb()
    }


def load_model_params():
    """读取全球 AI 模型参数库。"""
    return load_json(MODEL_PARAMS_FILE) or []


def _no_cache(resp):
    """禁止浏览器缓存静态资源，确保改版后强制拉取最新 js/css。"""
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


def escAttr(s):
    """HTML 属性安全转义"""
    return str(s if s is not None else '').replace('&', '&amp;').replace('"', '&quot;').replace("'", '&#39;').replace('<', '&lt;').replace('>', '&gt;')








# ============ HTTP 工具函数（多蓝图共用）============
HF_MIRROR_BASE = 'https://hf-mirror.com'

# 统一外部请求 UA（避免在多处重复硬编码，且便于统一伪装为浏览器）
_HTTP_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
            '(KHTML, like Gecko) Chrome/120.0 Safari/537.36')
# 外部站点（hf-mirror / datalearner / LLM 网关）偶发超时/抖动，做有限次重试
_HTTP_RETRIES = 2
_HTTP_BACKOFF = 0.8


def _http_get(url, timeout=20):
    """GET 抓取外部页面文本，带有限次重试（应对外部站点偶发超时/抖动）。"""
    req = urllib.request.Request(url, headers={'User-Agent': _HTTP_UA})
    last_exc = None
    for attempt in range(_HTTP_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode('utf-8', errors='replace')
        except Exception as e:  # noqa: BLE001 - 网络层统一重试
            last_exc = e
            if attempt < _HTTP_RETRIES:
                threading.Event().wait(_HTTP_BACKOFF * (attempt + 1))
    raise last_exc


def _http_post_json(url, payload, timeout=120, headers=None, retries=0):
    """POST JSON 并返回解析后的响应体（OpenAI 兼容接口统一调用入口）。

    payload 为 dict，自动序列化并携带 UA；headers 可附加（如 Authorization）。
    """
    hdrs = {'User-Agent': _HTTP_UA, 'Content-Type': 'application/json'}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers=hdrs,
        method='POST',
    )
    last_exc = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except Exception as e:  # noqa: BLE001
            last_exc = e
            if attempt < retries:
                threading.Event().wait(_HTTP_BACKOFF * (attempt + 1))
    raise last_exc

def _extract_hf_link(detail_html):
    """从 DataLearner 详情页提取 Hugging Face 仓库链接"""
    m = re.search(r'href=["\'](https?://(?:huggingface\.co|hf-mirror\.com)/[^"\']+)["\']', detail_html, re.I)
    if not m:
        return None
    url = m.group(1)
    # 归一化为 repo 路径（org/name）
    url = re.sub(r'^https?://(?:huggingface\.co|hf-mirror\.com)/', '', url)
    url = url.rstrip('/')
    # 去掉 /blob/... /tree/... /resolve/... 等后缀
    url = re.split(r'/(blob|tree|resolve|raw|commit)/', url)[0]
    return url


def _deep_find(cfg, key):
    """递归在嵌套 dict 中查找指定 key 的第一个非空值。
    多模态模型（如 GLM5、Qwen-VL、Omni 等）的架构字段常嵌套在 text_config/vision_config 等子对象中。
    优先返回 text_config（文本部分），其次顶层，再其它子对象。
    """
    if not isinstance(cfg, dict):
        return None
    # 优先 text_config
    if 'text_config' in cfg and isinstance(cfg.get('text_config'), dict):
        v = cfg['text_config'].get(key)
        if v is not None and v != 0:
            return v
    # 顶层
    if key in cfg:
        v = cfg[key]
        if v is not None and v != 0:
            return v
    # 其它子对象深度查找
    for k, v in cfg.items():
        if k == 'text_config':
            continue
        if isinstance(v, dict):
            r = _deep_find(v, key)
            if r is not None:
                return r
    return None


def _fetch_hf_config(hf_repo):
    """抓取 hf-mirror 的 config.json 并解析架构字段（支持多模态嵌套结构）"""
    config_url = f'{HF_MIRROR_BASE}/{hf_repo}/raw/main/config.json'
    cfg_text = _http_get(config_url)
    cfg = json.loads(cfg_text)

    # 若存在 text_config，以其为文本部分主配置（多模态模型架构字段在其内）
    base = cfg.get('text_config') if isinstance(cfg.get('text_config'), dict) else cfg

    layers = _deep_find(cfg, 'num_hidden_layers')
    if layers is None:
        # ChatGLM 等模型用 num_layers 表示层数
        layers = _deep_find(cfg, 'num_layers')
    heads = _deep_find(cfg, 'num_attention_heads')
    # KV 头数字段名不统一：多数模型用 num_key_value_heads，Falcon 等用 num_kv_heads
    kv_heads = _deep_find(cfg, 'num_key_value_heads')
    if kv_heads is None:
        kv_heads = _deep_find(cfg, 'num_kv_heads')
    # 缺少 KV 头数字段时，默认等于注意力头数
    if kv_heads is None:
        kv_heads = heads
    hidden = _deep_find(cfg, 'hidden_size')
    head_dim = _deep_find(cfg, 'head_dim')
    qk_head_dim = _deep_find(cfg, 'qk_head_dim')
    v_head_dim = _deep_find(cfg, 'v_head_dim')
    context = _deep_find(cfg, 'max_position_embeddings')
    if context is None:
        # ChatGLM 等模型用 seq_length 表示上下文长度
        context = _deep_find(cfg, 'seq_length')
    if context is None:
        # 部分模型（如 Falcon）config.json 无 max_position_embeddings，
        # 回退到 tokenizer_config.json 的 model_max_length 获取上下文长度
        try:
            tok_cfg = json.loads(_http_get(f'{HF_MIRROR_BASE}/{hf_repo}/raw/main/tokenizer_config.json', timeout=15))
            context = tok_cfg.get('model_max_length')
        except Exception:
            context = None
    model_type = (base or {}).get('model_type') or cfg.get('model_type')

    out = {}
    if layers is not None:
        out['layers'] = layers
    if heads is not None:
        out['attentionHeads'] = heads
    if kv_heads is not None:
        out['kvHeads'] = kv_heads
    # head_dim=0 或缺失时，用 hidden_size/attention_heads 或 qk_head_dim 推算
    if head_dim not in (None, 0):
        out['headDim'] = head_dim
    elif qk_head_dim not in (None, 0):
        out['headDim'] = qk_head_dim
    elif hidden is not None and heads:
        out['headDim'] = int(hidden / heads)
    if context is not None:
        out['context'] = context
    if model_type:
        out['modelType'] = model_type

    # MoE 判断：检查各类专家字段或 model_type
    is_moe = bool(_deep_find(cfg, 'num_experts_per_tok')
                  or _deep_find(cfg, 'num_local_experts')
                  or _deep_find(cfg, 'n_routed_experts')
                  or _deep_find(cfg, 'num_experts')
                  or 'moe' in str(model_type or '').lower())
    if is_moe:
        out['isMoE'] = '是'
        out['architecture'] = 'MoE'
    elif out:
        out['isMoE'] = '否'
        out['architecture'] = 'Dense'

def _search_hf_repo(query):
    """用模型名在 hf-mirror 搜索 API 匹配仓库，返回最可能的 repo id（org/name）或 None。"""
    try:
        raw = _http_get(f'{HF_MIRROR_BASE}/api/models?search={urllib.parse.quote(query)}&limit=5', timeout=20)
        arr = json.loads(raw)
    except Exception:
        return None
    if not isinstance(arr, list) or not arr:
        return None
    for m in arr:
        rid = (m.get('id') or '').strip()
        # 优先与查询名精确匹配（忽略大小写与 -/_ 差异）
        if rid and rid.split('/')[-1].lower().replace('_', '-') == query.lower().replace('_', '-'):
            return rid
    return (arr[0].get('id') or '').strip() or None



def _resolve_hf_repo(global_model, existing):
    """解析一个模型的 HF repo id。优先级：已有 hfRepo → DataLearner 详情页提取 → hf-mirror 搜索。"""
    if existing and existing.get('hfRepo'):
        return existing['hfRepo']
    code = global_model.get('model_code')
    # 1) DataLearner 详情页提取 HF 链接
    if code:
        try:
            detail_html = _http_get(f'{DATALEARNER_DETAIL_BASE}/{code}', timeout=20)
            repo = _extract_hf_link(detail_html)
            if repo:
                return repo
        except Exception:
            pass
    # 2) hf-mirror 按模型名搜索兜底
    abbr = (global_model.get('model_abbr_name') or '').strip()
    if abbr:
        repo = _search_hf_repo(abbr)
        if repo:
            return repo
    return None


def _sync_model_params_from_global(fetch_hf=False, hf_errors=None):
    """按 global-models.json 全量对齐 model-params.json。

    返回 (items, summary)。items 为重建后的完整列表；summary 记录新增/更新/删除统计。
    fetch_hf=True 时对缺失架构字段的模型从 HF config.json 补全（较慢）。
    """
    gm = load_json(GLOBAL_MODELS_FILE) or {}
    gm_models = gm.get('models', []) or []
    old_items = load_model_params() or []
    old_by_code = {str(m.get('modelCode')): m for m in old_items if m.get('modelCode')}

    new_items = []
    added, updated, kept = 0, 0, 0
    for g in gm_models:
        code = (g.get('model_code') or '').strip()
        if not code:
            continue
        old = old_by_code.get(code)
        # 名称/参数量来自 global-models；架构字段优先保留已有，缺失时后续补
        item = {
            'modelCode': code,
            'name': (g.get('model_abbr_name') or code).strip(),
            'totalParams': g.get('totalParamsB'),
            'activeParams': g.get('activeParamsB'),
        }
        if old:
            # 保留已有架构字段与 hfRepo（避免重复抓取 / 丢失人工整理结果）
            for k in ('layers', 'attentionHeads', 'kvHeads', 'headDim', 'context',
                      'architecture', 'isMoE', 'hfRepo'):
                if old.get(k) is not None:
                    item[k] = old[k]
        # 缺架构字段时，若开启 fetch_hf 则从 HF 补全
        if fetch_hf and (item.get('layers') is None or item.get('context') is None):
            repo = item.get('hfRepo') or _resolve_hf_repo(g, old)
            if repo:
                try:
                    fields = _fetch_hf_config(repo)
                    for k, v in fields.items():
                        if k in ('layers', 'attentionHeads', 'kvHeads', 'headDim',
                                 'context', 'architecture', 'isMoE'):
                            if item.get(k) is None:
                                item[k] = v
                    item['hfRepo'] = repo
                except Exception as e:  # noqa: BLE001 - 单模型补全失败不阻断整体
                    if hf_errors is not None:
                        hf_errors.append({'code': code, 'error': str(e)})
        # 统计
        if old is None:
            added += 1
        elif item != old:
            updated += 1
        else:
            kept += 1
        new_items.append(item)

    removed = [c for c in old_by_code if c not in {m['modelCode'] for m in new_items}]
    summary = {
        'added': added,
        'updated': updated,
        'kept': kept,
        'removed': removed,
        'total_new': len(new_items),
        'total_old': len(old_items),
    }
    return new_items, summary


