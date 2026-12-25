#!/usr/bin/env python3
"""
全量拆分：基于精确行号创建所有 Blueprint 文件并更新 server.py

用法: cd /home/app/.jiuwenswarm/agent/workspace/code/model_adapater
       /usr/bin/python3.11 admin/split_all.py
"""
import os, re

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_PY = os.path.join(BASE_DIR, 'server.py')

with open(SERVER_PY, 'r') as f:
    lines = f.readlines()

total_lines = len(lines)
print(f"server.py: {total_lines} lines")

# ============================================================
# 精确行号定义（基于 grep -n '# ==' 的输出和手动确认）
# 每个条目: (模块名, 起始行1-based, 结束行1-based inclusive)
# ============================================================

# 独立模块（仅依赖 common.py）
INDEPENDENT = [
    ('api_models',       424,  542),
    ('api_homepage',     543,  612),
    ('api_global_models',613,  702),
    ('api_hot_models',   703,  866),
    ('api_global_detail',867,  1166),
    ('api_detail_spec',  1167, 1323),
    ('api_hardware',     1324, 1434),
    ('api_model_params', 1435, 2136),
    ('api_train_models', 2137, 2482),
    ('api_ascend_adapter',2483,2787),
    ('api_benchmarks',   2788, 2875),
    ('api_benchmark_detail', 2876, 2955),
    ('api_community',    7330, 7407),
]

# 集群模块（互相引用，需要保留共享函数在 server.py）
CLUSTER = [
    ('api_quote',        3011, 4316),
    ('api_performance',  4317, 5454),
    ('api_compare',      5455, 7230),
    ('api_presales',     7409, 7596),
    ('api_end2end',      7597, total_lines),
]

ALL_MODULES = INDEPENDENT + CLUSTER

# ============================================================
# 各模块需要的额外 import 定义
# ============================================================
EXTRA_IMPORTS = {
    'api_models': 'from admin.common import load_json_cached, load_json, save_json, paginate, filter_models, _parse_int, get_all_sources, get_all_categories, get_data_stats, DATA_DIR, BACKUP_FILES',
    'api_homepage': 'from admin.common import load_json_cached, paginate, _parse_int, get_all_categories, DATA_DIR',
    'api_global_models': 'from admin.common import load_json_cached, paginate, _parse_int, save_json, DATA_DIR',
    'api_hot_models': 'from admin.common import load_json_cached, paginate, _parse_int, _http_get, DATA_DIR',
    'api_global_detail': 'from admin.common import load_json_cached, load_json, paginate, _parse_int, _http_get, DATA_DIR',
    'api_detail_spec': 'from admin.common import load_json, load_json_cached, paginate, _parse_int, DATA_DIR',
    'api_hardware': 'from admin.common import load_json_cached, load_json, save_json, DATA_DIR',
    'api_model_params': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, _extract_hf_link, _deep_find, _fetch_hf_config, _search_hf_repo, _resolve_hf_repo, _sync_model_params_from_global, HF_MIRROR_BASE, DATA_DIR, BASE_DIR',
    'api_train_models': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, DATA_DIR\nfrom admin.crawler_bp import load_crawler_sources',
    'api_ascend_adapter': 'from admin.common import load_json_cached, load_json, paginate, _parse_int, DATA_DIR',
    'api_benchmarks': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, DATA_DIR',
    'api_benchmark_detail': 'from admin.common import load_json_cached, load_json, _http_get, DATA_DIR',
    'api_community': 'from admin.common import load_json_cached, load_json, _http_get, DATA_DIR',
    'api_quote': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR',
    'api_performance': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR',
    'api_compare': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR',
    'api_presales': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR',
    'api_end2end': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR',
}

def create_blueprint(name, start, end):
    """创建蓝图文件"""
    code_lines = lines[start-1:end]
    code_text = ''.join(code_lines)
    
    # 替换 @app.route -> @{name}_bp.route
    code_text = re.sub(r'^@app\.route', f'@{name}_bp.route', code_text, flags=re.MULTILINE)
    
    extra = EXTRA_IMPORTS.get(name, '')
    
    content = f'''"""
{name} - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

{extra}

{name}_bp = Blueprint('{name}', __name__)

{code_text}
'''
    fname = os.path.join(BASE_DIR, f'admin/{name}_bp.py')
    with open(fname, 'w') as f:
        f.write(content)
    print(f"  ✓ {os.path.basename(fname)} ({end-start+1} lines)")
    return fname

# ============================================================
# 创建所有蓝图文件
# ============================================================
print("\nCreating Blueprint files...")
for name, start, end in ALL_MODULES:
    create_blueprint(name, start, end)

print(f"\nTotal: {len(ALL_MODULES)} Blueprint files created.")
print(f"\n{'='*60}")
print("NOW: Update server.py")
print(f"{'='*60}")
print("""
1. Add these after existing blueprint imports (after line 59):
""")
for name, _, _ in ALL_MODULES:
    print(f"from admin.{name}_bp import {name}_bp")

print("\n2. Add these after existing blueprint registrations (after line 63):")
for name, _, _ in ALL_MODULES:
    print(f"app.register_blueprint({name}_bp)")

print("\n3. Remove extracted code blocks from server.py (replace with comments)")
print("   Delete lines in this order (reverse to avoid offset):")
for name, start, end in reversed(ALL_MODULES):
    print(f"   {name}: delete lines {start}-{end}")
