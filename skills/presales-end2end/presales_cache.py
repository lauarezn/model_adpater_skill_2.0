"""售前生成结果的磁盘缓存。

同一条需求在演示/反复报价时会被重复生成，建议书与报价都是几秒级的 LLM 调用，
缓存可把重复请求降到毫秒级。缓存键包含模板文件指纹与模型名，模板或模型变更即失效。
"""

import datetime
import hashlib
import json
import os
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent
BASE_DIR_DEFAULT = SKILL_DIR.parent.parent
CACHE_DIR = BASE_DIR_DEFAULT / 'data' / 'cache' / 'presales'
TTL_SECONDS = 12 * 3600


def _cache_dir(base_dir: str = None) -> Path:
    base = Path(base_dir) if base_dir else BASE_DIR_DEFAULT
    d = base / 'data' / 'cache' / 'presales'
    d.mkdir(parents=True, exist_ok=True)
    return d


def _fingerprint(base_dir: str = None) -> str:
    """模板与模型配置指纹：文件内容变了缓存就失效。"""
    base = Path(base_dir) if base_dir else BASE_DIR_DEFAULT
    parts = []
    for rel in ('data/templates/technical_proposal.md',
                'data/templates/service_proposal.md',
                'data/templates/quote_template.json'):
        p = base / rel
        try:
            st = p.stat()
            parts.append(f'{rel}:{int(st.st_mtime)}:{st.st_size}')
        except OSError:
            parts.append(f'{rel}:missing')
    return '|'.join(parts)


def make_key(kind: str, payload: dict, base_dir: str = None) -> str:
    raw = json.dumps({'kind': kind, 'payload': payload,
                      'fp': _fingerprint(base_dir)},
                     ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:32]


def get(key: str, base_dir: str = None):
    path = _cache_dir(base_dir) / f'{key}.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    created = data.get('created_at', '')
    try:
        age = (datetime.datetime.now()
               - datetime.datetime.strptime(created, '%Y-%m-%d %H:%M:%S')).total_seconds()
    except ValueError:
        return None
    if age > TTL_SECONDS:
        return None
    return data.get('payload')


def set(key: str, payload, base_dir: str = None) -> None:
    path = _cache_dir(base_dir) / f'{key}.json'
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps({
        'created_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'payload': payload,
    }, ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, path)


def clear(base_dir: str = None) -> int:
    d = _cache_dir(base_dir)
    n = 0
    for p in d.glob('*.json'):
        try:
            p.unlink()
            n += 1
        except OSError:
            pass
    return n
