"""LLM 与知识层数据访问（脱离 Flask 进程可用）。

MCP Server 与命令行入口都需要独立调用大模型和服务目录，不能复用 server.py
（那会带来 Flask app 的副作用）。本模块用标准库 urllib 实现 OpenAI 兼容调用，
并把 server.py 中验证过的 JSON 容错策略原样搬过来。
"""

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

BASE_DIR_DEFAULT = Path(__file__).resolve().parent.parent.parent


def _base_dir(base_dir=None) -> Path:
    return Path(base_dir) if base_dir else BASE_DIR_DEFAULT


def _metrics():
    d = str(Path(__file__).resolve().parent)
    if d not in sys.path:
        sys.path.insert(0, d)
    import presales_metrics
    return presales_metrics


def load_quote_config(base_dir=None) -> dict:
    """读取 data/quote_config.json，环境变量可覆盖连接参数。"""
    path = _base_dir(base_dir) / 'data' / 'quote_config.json'
    try:
        cfg = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(cfg, dict):
            raise ValueError
    except (FileNotFoundError, OSError, json.JSONDecodeError, ValueError):
        cfg = {'llm': {'base_url': '', 'api_key': '', 'model': ''},
               'price_per_day': 6000, 'enabled': True}
    cfg.setdefault('price_per_day', 6000)
    cfg.setdefault('enabled', True)
    cfg.setdefault('llm', {})
    llm = cfg['llm']
    for env_key, cfg_key in (('LLM_BASE_URL', 'base_url'),
                             ('LLM_API_KEY', 'api_key'),
                             ('LLM_MODEL', 'model')):
        val = os.environ.get(env_key, '').strip()
        if val:
            llm[cfg_key] = val
    return cfg


def load_quote_services(base_dir=None) -> list:
    """读取服务目录 data/quote_services.json。"""
    path = _base_dir(base_dir) / 'data' / 'quote_services.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, list) else []
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return []


def get_quote_service_by_code(base_dir=None) -> dict:
    return {s['code']: s for s in load_quote_services(base_dir)}


def build_quote_from_codes(codes, price_per_day, base_dir=None):
    """按服务编码从权威目录计算报价明细与合计。"""
    service_by_code = get_quote_service_by_code(base_dir)
    items = []
    for code in codes or []:
        svc = service_by_code.get(code)
        if not svc:
            continue
        deliverables = svc.get('deliverables') or []
        if isinstance(deliverables, str):
            deliverables = [deliverables]
        deliverables = [str(x).strip() for x in deliverables if str(x).strip()]
        items.append({
            'code': svc['code'],
            'name': svc['name'],
            'days': svc['days'],
            'price_per_day': price_per_day,
            'amount': svc['days'] * price_per_day,
            'implementation': str(svc.get('scope') or '').strip()
                              or ('完成' + svc['name'] + '相关的实施工作。'),
            'deliverables': deliverables or [svc['name'] + '交付记录'],
        })
    return (items,
            sum(it['days'] for it in items),
            sum(it['amount'] for it in items))


def extract_json_object(content):
    """从文本中提取第一个完整 JSON 对象（字符串感知的括号配对）。"""
    if not content:
        return None
    start = content.find('{')
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(content)):
        ch = content[i]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(content[start:i + 1])
                except Exception:
                    return None
    return None


def _llm_url(cfg: dict) -> str:
    llm = cfg.get('llm', {})
    base_url = (llm.get('base_url') or '').rstrip('/')
    model = llm.get('model') or ''
    if not base_url or not model:
        raise ValueError('LLM 未配置：请先在报价器页面设置 base_url 和 model')
    if base_url.endswith('/chat/completions'):
        return base_url
    if base_url.endswith('/v1'):
        return base_url + '/chat/completions'
    return base_url + '/v1/chat/completions'


def _post_json(url: str, payload: dict, headers: dict, timeout: int = 240) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers={'Content-Type': 'application/json', **(headers or {})},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8', errors='replace'))


def _do_call(system_prompt, user_content, cfg, temperature, max_tokens,
             limit_key: str = 'max_tokens_text') -> str:
    llm = cfg.get('llm', {})
    api_key = llm.get('api_key') or ''
    # 不限制输入输出长度：请求中不传 max_tokens，由模型服务按自身上限处理。
    # max_tokens / limit_key 仅为兼容既有调用方保留，不再生效。
    payload = {
        'model': llm.get('model') or '',
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_content},
        ],
        'temperature': float(llm.get('temperature', temperature)),
        'stream': False,
    }
    headers = {'Authorization': f'Bearer {api_key}'} if api_key else {}
    timeout = int(llm.get('timeout') or os.environ.get('LLM_TIMEOUT') or 240)
    started = time.time()
    try:
        body = _post_json(_llm_url(cfg), payload, headers, timeout=timeout)
    except Exception:
        _metrics().record_llm(time.time() - started, None, error=True)
        raise
    _metrics().record_llm(time.time() - started, body.get('usage'))
    return (body['choices'][0]['message']['content'] or '')


def call_llm_json(system_prompt, user_content, cfg, temperature=0.2, max_tokens=2000):
    """要求模型返回 JSON 对象，带三层容错回退。"""
    content = _do_call(system_prompt, user_content, cfg, temperature, max_tokens,
                       limit_key='max_tokens_json')
    obj = extract_json_object(content)
    if obj is None:
        import re as _re
        cleaned = _re.sub(r'^```(?:json)?\s*|\s*```$', '', content.strip(), flags=_re.S)
        obj = extract_json_object(cleaned)
    if obj is None:
        try:
            obj = json.loads(content.strip())
        except Exception:
            pass
    if obj is None:
        raise ValueError('LLM 返回内容不包含有效 JSON')
    return obj


def call_llm_text(system_prompt, user_content, cfg, temperature=0.3, max_tokens=4000):
    """要求模型返回纯文本；空响应重试一次，仍为空则报错（不返回占位串）。"""
    for attempt in range(2):
        text = _do_call(system_prompt, user_content, cfg, temperature, max_tokens).strip()
        if text:
            return text
    raise ValueError('LLM 返回空内容，请检查模型服务状态后重试')
