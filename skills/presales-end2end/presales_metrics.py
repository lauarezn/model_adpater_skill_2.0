"""售前流水线的轻量指标采集（进程内，线程安全）。

记录每次 LLM 调用的耗时与 token 用量，以及各步骤耗时，供 run_history 与接口返回使用。
不依赖第三方库，也刻意不落日志文件——由调用方决定写到哪里。
"""

import threading
import time
from contextlib import contextmanager

_LOCK = threading.Lock()
_STATE = {
    'llm_calls': 0,
    'llm_errors': 0,
    'prompt_tokens': 0,
    'completion_tokens': 0,
    'llm_seconds': 0.0,
    'steps': {},
}


def record_llm(seconds: float, usage: dict = None, error: bool = False) -> None:
    with _LOCK:
        _STATE['llm_calls'] += 1
        _STATE['llm_seconds'] += float(seconds or 0)
        if error:
            _STATE['llm_errors'] += 1
        usage = usage or {}
        _STATE['prompt_tokens'] += int(usage.get('prompt_tokens') or 0)
        _STATE['completion_tokens'] += int(usage.get('completion_tokens') or 0)


@contextmanager
def timer(step: str):
    start = time.time()
    try:
        yield
    finally:
        elapsed = time.time() - start
        with _LOCK:
            bucket = _STATE['steps'].setdefault(step, {'count': 0, 'seconds': 0.0})
            bucket['count'] += 1
            bucket['seconds'] = round(bucket['seconds'] + elapsed, 3)


def snapshot() -> dict:
    with _LOCK:
        data = {
            'llm_calls': _STATE['llm_calls'],
            'llm_errors': _STATE['llm_errors'],
            'prompt_tokens': _STATE['prompt_tokens'],
            'completion_tokens': _STATE['completion_tokens'],
            'llm_seconds': round(_STATE['llm_seconds'], 3),
            'steps': {k: {'count': v['count'], 'seconds': round(v['seconds'], 3)}
                      for k, v in _STATE['steps'].items()},
        }
    return data


def reset() -> None:
    with _LOCK:
        _STATE.update({'llm_calls': 0, 'llm_errors': 0, 'prompt_tokens': 0,
                       'completion_tokens': 0, 'llm_seconds': 0.0, 'steps': {}})
