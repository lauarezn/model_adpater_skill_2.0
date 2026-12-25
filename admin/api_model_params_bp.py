"""
api_model_params - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
import shutil
import urllib.request, urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, _extract_hf_link, _deep_find, _fetch_hf_config, _search_hf_repo, _resolve_hf_repo, _sync_model_params_from_global, HF_MIRROR_BASE, DATA_DIR, BASE_DIR, DATALEARNER_DETAIL_BASE, _HTTP_UA, _HTTP_RETRIES, _HTTP_BACKOFF

api_model_params_bp = Blueprint('api_model_params', __name__)

# ============ 全球AI模型参数库（Admin 管理数据源 data/model-params.json） ============
MODEL_PARAMS_FILE = DATA_DIR / 'model-params.json'
# 字段：名称、总参、激活、层数、注意力头数、KV头数、头维度、上下文、架构、是否MoE
MODEL_PARAMS_FIELDS = ['modelCode', 'name', 'totalParams', 'activeParams', 'layers',
                       'attentionHeads', 'kvHeads', 'headDim', 'context', 'architecture', 'isMoE']


def load_model_params():
    return load_json(MODEL_PARAMS_FILE) or []


def save_model_params(items):
    save_json(MODEL_PARAMS_FILE, items)


@api_model_params_bp.route('/admin/api/model-params')
def api_model_params_list():
    """全球AI模型参数列表（支持搜索/分页）"""
    search = request.args.get('search', '').lower()
    has_params = request.args.get('hasParams', '')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 50)

    items = load_model_params()
    filtered = items
    if search:
        filtered = [m for m in filtered
                    if search in m.get('name', '').lower()
                    or search in m.get('modelCode', '').lower()]
    if has_params == 'yes':
        filtered = [m for m in filtered if m.get('totalParams') is not None]
    elif has_params == 'no':
        filtered = [m for m in filtered if m.get('totalParams') is None]

    page_items, total, total_pages = paginate(filtered, page, page_size)
    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'total_all': len(items),
        'models': page_items
    })


@api_model_params_bp.route('/admin/api/model-params', methods=['POST'])
def api_model_params_create():
    """Admin：新增全球AI模型参数"""
    data = request.json
    if not data:
        return jsonify({'error': '无效数据'}), 400
    code = (data.get('modelCode') or '').strip() or (data.get('name') or '').strip()
    if not code:
        return jsonify({'error': '模型标识不能为空'}), 400
    name = (data.get('name') or '').strip()
    if not name:
        return jsonify({'error': '模型名称不能为空'}), 400
    items = load_model_params()
    if any(m.get('modelCode') == code for m in items):
        return jsonify({'error': '该模型已存在'}), 400
    item = {f: data.get(f) for f in MODEL_PARAMS_FIELDS}
    item['modelCode'] = code
    item['name'] = name
    items.append(item)
    save_model_params(items)
    return jsonify({'success': True, 'model': item})


@api_model_params_bp.route('/admin/api/model-params/<path:mp_code>', methods=['PUT'])
def api_model_params_update(mp_code):
    """Admin：更新全球AI模型参数（按 modelCode 匹配）"""
    from urllib.parse import unquote
    mp_code = unquote(mp_code)
    data = request.json
    if not data:
        return jsonify({'error': '无效数据'}), 400
    items = load_model_params()
    for i, m in enumerate(items):
        if m.get('modelCode') == mp_code:
            new_code = (data.get('modelCode') or '').strip()
            if new_code and new_code != mp_code:
                if any(x.get('modelCode') == new_code for x in items):
                    return jsonify({'error': '模型标识已存在'}), 400
                items[i]['modelCode'] = new_code
            for f in MODEL_PARAMS_FIELDS:
                if f != 'modelCode' and f in data:
                    items[i][f] = data[f]
            save_model_params(items)
            return jsonify({'success': True, 'model': items[i]})
    return jsonify({'error': '模型不存在'}), 404


@api_model_params_bp.route('/admin/api/model-params/<path:mp_code>', methods=['DELETE'])
def api_model_params_delete(mp_code):
    """Admin：删除全球AI模型参数（按 modelCode 匹配）"""
    from urllib.parse import unquote
    mp_code = unquote(mp_code)
    items = load_model_params()
    new_items = [m for m in items if m.get('modelCode') != mp_code]
    if len(new_items) == len(items):
        return jsonify({'error': '模型不存在'}), 404
    save_model_params(new_items)
    return jsonify({'success': True})


# ============ 统一计算 API（复用 Skill 计算引擎，单一口径） ============
# 计算逻辑统一由 skills/ 下的 Python 引擎承担，避免与前端 JS / 编排 Skill 多处重复实现漂移。
SKILLS_DIR = BASE_DIR / 'skills'


def _load_calc_engine(rel_module):
    """动态加载 Skill 计算引擎模块（路径含目录名，用 importlib 避免目录包约束）。"""
    import importlib.util
    path = SKILLS_DIR / rel_module
    spec = importlib.util.spec_from_file_location('_calc_engine', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@api_model_params_bp.route('/api/calc/token')
def api_calc_token():
    """LLM Token 计算：复用 llm-token-calculator 引擎，口径与页面 recalc() 一致。

    参数：gpu, model, gpu_count, quant, kv_prec, prompt_len, gen_len,
          efficiency, tp_coef, seq
    """
    gpu = request.args.get('gpu', '')
    model = request.args.get('model', '')
    if not gpu or not model:
        return jsonify({'error': '缺少 gpu 或 model 参数'}), 400
    try:
        eng = _load_calc_engine('llm-token-calculator/token_calc.py')
        gpu_lib = eng.load_gpu_lib(str(BASE_DIR))
        model_lib = eng.load_model_lib(str(BASE_DIR))
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': '计算引擎加载失败: %s' % e}), 500

    def f(name, default=None):
        v = request.args.get(name)
        if v is None or v == '':
            return default
        try:
            return float(v)
        except ValueError:
            return default

    if gpu not in gpu_lib:
        return jsonify({'error': 'GPU 型号不存在: %s' % gpu}), 404
    m = model_lib.get(model)
    if m is None:
        low = model.lower()
        m = next((v for k, v in model_lib.items()
                  if k.lower() == low or v['modelCode'].lower() == low), None)
        if m is None:
            return jsonify({'error': '模型不存在: %s' % model}), 404

    params = {
        'gpu_name': gpu, 'model_name': m['name'],
        'gpu_count': int(f('gpu_count', 8) or 8),
        'bandwidth': gpu_lib[gpu]['bw'], 'fp16': gpu_lib[gpu]['fp16'],
        'vram': gpu_lib[gpu]['vram'],
        'quant_prec': request.args.get('quant', 'INT8'),
        'kv_prec': request.args.get('kv_prec', 'FP16'),
        'prompt_len': f('prompt_len', 512), 'gen_len': f('gen_len', 128000),
        'efficiency': f('efficiency', 0.65), 'tp_coef': f('tp_coef', 0.92),
        'seq': f('seq', 8192),
        'model': m,
    }
    try:
        r = eng.calc(params)
        # 不同量化精度对比（与页面「不同量化精度对比」表口径一致）
        active = m['active']
        vram = gpu_lib[gpu]['vram']
        bw = gpu_lib[gpu]['bw']
        eff = f('efficiency', 0.65)
        quant_compare = []
        for p in ('FP32', 'FP16', 'INT8', 'INT4', 'INT2'):
            b = eng.QUANT_BYTES[p]
            w = active * b
            t = bw / w if w > 0 else 0
            quant_compare.append({
                'precision': p, 'bytes': b, 'weight_gb': w,
                'theo_decode_toks': t, 'actual_decode_toks': t * eff,
                'enough_single_gpu': w <= vram,
            })
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': '计算失败: %s' % e}), 400
    return jsonify({'gpu': gpu_lib[gpu], 'model': m, 'result': r, 'quant_compare': quant_compare})


@api_model_params_bp.route('/api/calc/hw')
def api_calc_hw():
    """GPU 硬件对比/选型：复用 gpu-hardware-compare 引擎，口径与 hw_estimate() 一致。

    参数：model, precision, in_len, out_len, qps, mode(compare/recommend/all), gpus(逗号分隔)
    """
    model = request.args.get('model', '')
    if not model:
        return jsonify({'error': '缺少 model 参数'}), 400
    try:
        eng = _load_calc_engine('gpu-hardware-compare/hw_compare.py')
        model_lib = eng.load_model_lib(str(BASE_DIR))
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': '计算引擎加载失败: %s' % e}), 500

    m = eng.resolve_model(model_lib, model)
    if m is None:
        return jsonify({'error': '模型不存在: %s' % model}), 404

    def f(name, default):
        v = request.args.get(name)
        if v is None or v == '':
            return default
        try:
            return float(v)
        except ValueError:
            return default

    precision = request.args.get('precision', 'fp16').lower()
    in_len = f('in_len', 512)
    out_len = f('out_len', 512)
    qps = f('qps', 1.0)
    mode = request.args.get('mode', 'all')
    gpus = None
    if request.args.get('gpus'):
        gpus = [g.strip() for g in request.args.get('gpus').split(',') if g.strip()]

    report = {'model': {k: m[k] for k in ('name', 'modelCode', 'total', 'active', 'layers',
                                          'kvHeads', 'headDim', 'ctx', 'arch', 'moe')}}
    try:
        if mode in ('compare', 'all'):
            report['compare'] = eng.gpu_compare(m, precision, in_len, out_len, gpus, str(BASE_DIR))
        if mode in ('recommend', 'all'):
            report['recommend'] = eng.recommend_cards(m, precision, in_len, out_len, qps, str(BASE_DIR))
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': '计算失败: %s' % e}), 400
    return jsonify(report)


# ---------- HF（hf-mirror）架构字段补全 ----------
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
    return out


@api_model_params_bp.route('/admin/api/model-params/fetch-hf', methods=['POST'])
def api_model_params_fetch_hf():
    """从 HF（hf-mirror）抓取模型 config 补全架构字段。
    请求体：{"code": "glm-5-3"} 或 {"codes": ["glm-5-3", ...]}，或 {"repo": "zai-org/GLM-5.3"} 指定 HF 仓库
    """
    data = request.json or {}
    codes = data.get('codes') or ([data['code']] if data.get('code') else [])
    explicit_repo = data.get('repo') or ''
    results = []
    for code in codes:
        items = load_model_params()
        rec = next((m for m in items if m.get('modelCode') == code), None)
        if not rec:
            results.append({'code': code, 'success': False, 'error': '模型不存在'})
            continue
        try:
            hf_repo = explicit_repo
            if not hf_repo:
                # 抓取 datalearner 详情页提取 HF 链接
                detail_url = f'{DATALEARNER_DETAIL_BASE}/{code}'
                detail_html = _http_get(detail_url)
                hf_repo = _extract_hf_link(detail_html)
            if not hf_repo:
                results.append({'code': code, 'success': False, 'error': '未找到对应 HF 仓库（可能为闭源模型）'})
                continue
            fields = _fetch_hf_config(hf_repo)
            if not fields:
                results.append({'code': code, 'success': False, 'error': 'config.json 无架构字段'})
                continue
            # 回填
            for k, v in fields.items():
                if k in ('layers', 'attentionHeads', 'kvHeads', 'headDim', 'context', 'architecture', 'isMoE'):
                    rec[k] = v
            rec['hfRepo'] = hf_repo
            save_model_params(items)
            results.append({'code': code, 'success': True, 'hfRepo': hf_repo,
                            'model': {k: rec.get(k) for k in MODEL_PARAMS_FIELDS}})
        except Exception as e:
            results.append({'code': code, 'success': False, 'error': str(e)})
    return jsonify({'results': results, 'success_count': sum(1 for r in results if r['success'])})


# ============ 从 global-models.json 全量对齐 model-params.json ============
# 数据来源调整：模型名称/清单来自 DataLearner 抓取的 global-models.json，
# 架构字段（层数/KV头数/头维度/上下文/是否MoE）从 HF config.json/tokenizer_config.json 补全。
# 策略：全量对齐 —— 以 global-models.json 为准重建 model-params.json，
#       已存在的条目保留其架构字段（优先已有值，其次 HF 补全）。
GLOBAL_MODELS_FILE = DATA_DIR / 'global-models.json'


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


@api_model_params_bp.route('/admin/api/model-params/sync', methods=['POST'])
def api_model_params_sync():
    """从 global-models.json 全量对齐 model-params.json。

    请求体可选 {"fetch_hf": true}：对齐后对缺失架构字段的模型从 HF config.json 补全。
    写前自动备份到 data/backups/。
    """
    data = request.json or {}
    fetch_hf = bool(data.get('fetch_hf'))
    hf_errors = []

    try:
        items, summary = _sync_model_params_from_global(fetch_hf=fetch_hf, hf_errors=hf_errors)
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': f'同步失败: {e}'}), 500

    # 写前备份
    try:
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        bak_dir = DATA_DIR / 'backups'
        bak_dir.mkdir(exist_ok=True)
        shutil.copy(MODEL_PARAMS_FILE, bak_dir / f'model-params-backup-{ts}.json')
    except Exception:
        pass  # 备份失败不阻断同步

    save_model_params(items)
    return jsonify({
        'success': True,
        'fetch_hf': fetch_hf,
        'summary': summary,
        'hf_errors': hf_errors[:20],  # 仅返回前 20 条错误，避免响应过大
        'hf_error_count': len(hf_errors),
    })


# 训练模型部署链接映射（模型名 → 部署指南 URL）
TRAIN_MODEL_URLS = {
    # Wan2.2 系列
    'Wan2.2-T2V-5B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/wan2.2/README.md',
    'Wan2.2-T2V-A14B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/wan2.2/README.md',
    'Wan2.2-TI2V-5B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/wan2.2/README.md',
    'Wan2.2-I2V-A14B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/wan2.2/README.md',
    # Wan2.1 系列
    'Wan2.1-T2V-1.3B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/wan2.1/README.md',
    'Wan2.1-T2V-14B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/wan2.1/README.md',
    'Wan2.1-I2V-1.3B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/wan2.1/README.md',
    'Wan2.1-I2V-14B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/wan2.1/README.md',
    # 其他多模态生成
    'Self-Forcing-1.3B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/self-forcing/README.md',
    'HunyuanVideo1.5-T2V-8B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/hunyuanvideo_1.5/README.md',
    'Qihoo-T2X-1.1B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qihoo_t2x/README.md',
    'SD3.5-8.1B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/diffusers/sd3.5/README.md',
    'Flux-12B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/diffusers/flux/README.md',
    'Flux2-T2I-32B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/diffusers/flux2/README.md',
    'Flux2-I2I-32B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/diffusers/flux2/README.md',
    'Flux-Kontext-12B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/diffusers/flux_kontext/README.md',
    'Qwen-Image-27B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen_image/README.md',
    'Qwen-Image-Edit-27B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen_image/README.md',
    # 多模态理解
    'LLaVA 1.5-7B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/llava1.5/README.md',
    'InternVL 3.5-30B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/internvl3.5/README.md',
    'Qwen2.5-VL-3B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen2.5_vl/README.md',
    'Qwen2.5-VL-7B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen2.5_vl/README.md',
    'Qwen2.5-VL-32B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen2.5_vl/README.md',
    'Qwen2.5-VL-72B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen2.5_vl/README.md',
    'Qwen3-VL-8B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen3vl/README.md',
    'Qwen3-VL-30B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen3vl/README.md',
    'Qwen3-VL-235B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen3vl/README.md',
    'Qwen3.5-27B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen3_5/README.md',
    'Qwen3.5-35B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen3_5/README.md',
    'Qwen3.5-397B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen3_5/README.md',
    'Qwen2.5-Omni-7B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen2.5_omni/README.md',
    'Qwen3-Omni-30B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/qwen3omni/README.md',
    'Magistral-Small-2509-24B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/magistral-2509/README.md',
    # 语音
    'Whisper-1.5B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/whisper/README.md',
    'CosyVoice3-0.5B': 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/examples/cosyvoice3/README.md',
}


def enrich_train_model(m):
    """为训练模型补充部署链接等额外信息"""
    m = dict(m)  # 不修改原始数据
    # 补充稳定 id（训练模型原始数据不含 id，前端详情弹窗依赖 id 定位）
    if not m.get('id'):
        import re as _re
        _id = _re.sub(r'[^a-z0-9]', '-', m.get('name', '').lower()).strip('-')
        m['id'] = _re.sub(r'-+', '-', _id)
    # 优先使用精确匹配，否则根据 source 生成通用链接
    name = m.get('name', '')
    if name in TRAIN_MODEL_URLS:
        m['model_url'] = TRAIN_MODEL_URLS[name]
    elif m.get('source') == 'MindSpeed-MM':
        m['model_url'] = 'https://gitcode.com/Ascend/MindSpeed-MM/blob/master/docs/zh/pytorch/supported_models.md'
    elif m.get('source') == 'MindSpeed-LLM':
        m['model_url'] = 'https://gitcode.com/Ascend/MindSpeed-LLM/blob/master/docs/zh/pytorch/models/supported_models.md'
    return m


@api_model_params_bp.route('/admin/api/homepage/train-models')
def api_homepage_train_models():
    """首页训练模型数据"""
    train = load_json_cached(DATA_DIR / 'train-models.json') or {}
    train_models = train.get('models', [])
    search = request.args.get('search', '').lower()
    framework = request.args.get('framework', '')
    category = request.args.get('category', '')
    status = request.args.get('status', '')
    page = _parse_int(request, 'page', 1)
    page_size = _parse_int(request, 'page_size', 30)

    filtered = train_models
    if search:
        filtered = [m for m in filtered if search in m.get('name', '').lower()
                    or search in m.get('framework', '').lower()]
    if framework and framework != 'all':
        filtered = [m for m in filtered if m.get('framework') == framework]
    if category and category != 'all':
        filtered = [m for m in filtered if m.get('category') == category]
    if status and status != 'all':
        filtered = [m for m in filtered if m.get('status') == status]

    page_items, total, total_pages = paginate(filtered, page, page_size)

    # 为每个模型补充部署链接
    page_items = [enrich_train_model(m) for m in page_items]

    categories = sorted(list(set(m.get('category', '') for m in train_models if m.get('category'))))
    return jsonify({
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'models': page_items,
        'categories': categories
    })



