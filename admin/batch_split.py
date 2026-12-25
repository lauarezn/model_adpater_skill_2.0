#!/usr/bin/env python3
"""
批量拆分 server.py 中的 admin API 路由为独立 Blueprint。
一次性创建所有蓝图文件并修改 server.py。

用法: cd /home/app/.jiuwenswarm/agent/workspace/code/model_adapater
       /usr/bin/python3.11 admin/batch_split.py
"""
import os, re

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_PY = os.path.join(BASE_DIR, 'server.py')

with open(SERVER_PY, 'r') as f:
    content = f.read()
    lines = content.split('\n')

print(f"server.py: {len(lines)} lines")

# ============================================================
# 第一步：把共享函数(_http_get, _http_post_json, _extract_hf_link等)
# 添加到 admin/common.py
# ============================================================

# 定位这些函数在 server.py 中的位置
shared_funcs_ranges = []

# _http_get ~ _http_post_json
for i, l in enumerate(lines, 1):
    if l.strip() == 'def _http_get(url, timeout=20):':
        shared_funcs_ranges.append(('_http_get', i))
    if l.strip() == 'def _http_post_json(url, payload, timeout=120, headers=None, retries=0):':
        shared_funcs_ranges.append(('_http_post_json', i))
    if l.strip() == 'def _extract_hf_link(detail_html):':
        shared_funcs_ranges.append(('_extract_hf_link', i))
    if l.strip() == 'def _deep_find(cfg, key):':
        shared_funcs_ranges.append(('_deep_find', i))
    if l.strip() == 'def _fetch_hf_config(hf_repo):':
        shared_funcs_ranges.append(('_fetch_hf_config', i))
    if l.strip() == 'def _search_hf_repo(query):':
        shared_funcs_ranges.append(('_search_hf_repo', i))
    if l.strip() == 'def _resolve_hf_repo(global_model, existing):':
        shared_funcs_ranges.append(('_resolve_hf_repo', i))
    if l.strip() == 'def _sync_model_params_from_global(fetch_hf=False, hf_errors=None):':
        shared_funcs_ranges.append(('_sync_model_params_from_global', i))
    if l.strip() == "HF_MIRROR_BASE = 'https://hf-mirror.com'":
        shared_funcs_ranges.append(('HF_MIRROR_BASE', i))

print(f"\nShared functions found:")
for name, line in shared_funcs_ranges:
    print(f"  {name}: line {line}")

# ============================================================
# 第二步：按行号定义每个模块的精确范围（使用实际的 header 注释定位）
# ============================================================

# 先找到所有 section header 的行号
headers = {}
for i, l in enumerate(lines, 1):
    m = re.match(r'^# =+ (.+) =+$', l.strip())
    if m:
        headers[m.group(1).strip()] = i

print(f"\nFound {len(headers)} section headers")

# 找到 routes 的列表
routes_list = []
for i, l in enumerate(lines, 1):
    m = re.match(r"^@app\.route\('([^']+)'", l.strip())
    if m:
        routes_list.append((i, m.group(1)))

# 将模块范围定义为一个列表：(开始行header, 结束行header, 模块名)
# 结束行是 exclusive（下一个 header 的行）
module_defs = [
    ('Admin 路由', '首页 API 端点（前后端分离）', 'api_models'),
    ('首页 API 端点（前后端分离）', '全球AI大模型列表（datalearner）', 'api_homepage'),
    ('全球AI大模型列表（datalearner）', '最热模型排行榜（实时抓取 hf-mirror）', 'api_global_models'),
    ('最热模型排行榜（实时抓取 hf-mirror）', '全球AI大模型详情代理（抓取 DataLearner 详情页）', 'api_hot_models'),
    ('全球AI大模型详情代理（抓取 DataLearner 详情页）', '模型详情规格解析（供对比页逐项对比使用）', 'api_global_detail'),
    ('模型详情规格解析（供对比页逐项对比使用）', '全球硬件参数管理（Admin 增删改查）', 'api_detail_spec'),
    ('全球硬件参数管理（Admin 增删改查）', '全球AI模型参数库（Admin 管理数据源 data/model-params.json）', 'api_hardware'),
    # model_params 包含 calc
    ('全球AI模型参数库（Admin 管理数据源 data/model-params.json）', '训练模型管理（后台 CRUD）', 'api_model_params'),
    ('训练模型管理（后台 CRUD）', '昇腾大模型适配清单（来自 Ascend-model-search）', 'api_train_models'),
    ('昇腾大模型适配清单（来自 Ascend-model-search）', '大模型评测基准（datalearner）', 'api_ascend_adapter'),
    ('大模型评测基准（datalearner）', '大模型评测基准详情（抓取 DataLearner 详情页数据）', 'api_benchmarks'),
    ('大模型评测基准详情（抓取 DataLearner 详情页数据）', '定时备份任务', 'api_benchmark_detail'),
    # 接下来是 quote 集群
    ('AI使能服务报价器', '昇腾模型适配清单（技术方案选型用）', 'api_quote'),
    # performance 集群
    ('模型性能查询', '硬件对比 AI 解读（只陈述事实，不打分/不排名）', 'api_performance'),
    # compare 集群
    ('硬件对比 AI 解读（只陈述事实，不打分/不排名）', '硬件对比智能体（工具编排，只读、可溯源）', 'api_compare'),
    ('硬件对比智能体（工具编排，只读、可溯源）', '首页静态文件路由（放在 Admin 路由之后）', 'api_compare_agent'),
    # community
    ('社区日报（community-daily 看板集成）', '售前三级推荐（编排 Skill 服务端封装）', 'api_community'),
    # presales
    ('售前三级推荐（编排 Skill 服务端封装）', '端到端 Agent 流水线 API', 'api_presales'),
    # end2end
    ('端到端 Agent 流水线 API', 'EOF', 'api_end2end'),
]

# 转换 headername -> line number
resolved = []
for start_name, end_name, mod_name in module_defs:
    start = headers.get(start_name)
    if end_name == 'EOF':
        end = len(lines) + 1
    else:
        end = headers.get(end_name)
    if start and end:
        resolved.append((mod_name, start, end))
        print(f"  {mod_name}: {start_name}({start}) -> {end_name}({end}) = {end-start} lines")
    else:
        print(f"  WARNING: cannot resolve {start_name}({start}) -> {end_name}({end})")

if not all(s and e for _, s, e in resolved):
    print("\nERROR: Some section boundaries could not be resolved. Aborting.")
    exit(1)

print(f"\nResolved {len(resolved)} module ranges")

# ============================================================
# 第三步：为每个模块创建蓝图文件
# ============================================================

def make_blueprint(name, code_text, extra_imports):
    """创建蓝图文件"""
    filename = os.path.join(BASE_DIR, f'admin/{name}_bp.py')
    
    # 代码已经包含从 server.py 提取的原始内容
    # 我们需要替换 @app.route 为 Blueprint 的 route，但保留函数定义
    # 实际上 Blueprint 使用 @bp_name.route，与 @app.route 语法一致
    # 只是需要在文件顶部定义 bp 对象
    
    bp_var = name  # e.g., api_models_bp
    lines_out = [
        f'"""',
        f'{name} - 从 server.py 自动拆分的 Blueprint',
        f'"""',
        f'import os, re, json, time, threading',
        f'from datetime import datetime, timedelta',
        f'from pathlib import Path',
        f'from collections import Counter',
        f'from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file',
        f'',
    ]
    
    # Add module-specific imports
    if extra_imports:
        lines_out.append(extra_imports)
        lines_out.append('')
    
    # Create Blueprint
    lines_out.append(f'{name}_bp = Blueprint(\'{name}\', __name__)')
    lines_out.append('')
    
    # 替换 @app.route 为 @{name}_bp.route
    # 但直接替换可能影响字符串中的 @app.route，所以需要精确替换
    code_modified = code_text
    # 只替换行首的 @app.route
    code_modified = re.sub(r'^@app\.route', f'@{name}_bp.route', code_modified, flags=re.MULTILINE)
    # 替换 @app.before_request 等
    code_modified = re.sub(r'^@app\.(before_request|errorhandler|after_request)', 
                           f'@{name}_bp.\\1', code_modified, flags=re.MULTILINE)
    
    lines_out.append(code_modified)
    
    with open(filename, 'w') as f:
        f.write('\n'.join(lines_out))
    
    return filename

# Actually for big sections like quote (3000-4300 lines), we need to be careful
# Let me just process the independent modules first, and the cluster modules later

# For now, let me create ALL blueprint files in one go
# The extra_imports each module needs

extra_imports_map = {
    'api_models': 'from admin.common import load_json_cached, load_json, save_json, paginate, filter_models, _parse_int, get_all_sources, get_all_categories, get_data_stats, DATA_DIR, BACKUP_FILES',
    'api_homepage': 'from admin.common import load_json_cached, paginate, _parse_int, get_all_categories, DATA_DIR',
    'api_global_models': 'from admin.common import load_json_cached, paginate, _parse_int, save_json, DATA_DIR',
    'api_hot_models': 'from admin.common import load_json_cached, paginate, _parse_int, _http_get, DATA_DIR',
    'api_hardware': 'from admin.common import load_json_cached, load_json, save_json, DATA_DIR',
    'api_model_params': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, _extract_hf_link, _deep_find, _fetch_hf_config, _search_hf_repo, _resolve_hf_repo, _sync_model_params_from_global, HF_MIRROR_BASE, DATA_DIR, BASE_DIR',
    'api_train_models': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, DATA_DIR',
    'api_ascend_adapter': 'from admin.common import load_json_cached, load_json, paginate, _parse_int, DATA_DIR',
    'api_benchmarks': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, DATA_DIR',
    'api_community': 'from admin.common import load_json_cached, load_json, _http_get, DATA_DIR',
}

# Cluster modules (need more imports)
extra_imports_map.update({
    'api_quote': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR\nfrom admin.crawler_bp import load_crawler_sources',
    'api_performance': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR',
    'api_compare': 'from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR',
})

print("\nCreating Blueprint files...")
for name, start, end in resolved:
    if name in extra_imports_map:
        code_text = '\n'.join(lines[start-1:end-1])  # exclude the blank line after end
        imp = extra_imports_map.get(name, '')
        fname = make_blueprint(name, code_text, imp)
        print(f"  Created {fname} ({end-start} lines)")
    else:
        print(f"  Skipping {name} (no extra_imports_map entry)")

print("\nDone creating Blueprint files.")
print("\nNext step: update server.py to remove extracted code and add blueprint registration.")
print("This must be done manually to handle line number shifts correctly.")
