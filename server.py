#!/usr/bin/env python3
"""
统一服务入口 - 同时托管静态网站和 Admin 后端
- 首页 (/) : 昇腾大模型适配清单
- Admin (/admin) : 管理后台
"""

import io
import os
import sys
import re
import json
import time
import zipfile
import hmac
import base64
import hashlib
import shutil
import subprocess
import threading
import uuid
import urllib.request
import urllib.parse
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory, send_file, Response, stream_with_context

# ============ 配置 ============
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / 'data'
SCRIPTS_DIR = BASE_DIR / 'scripts'

# 需纳入备份的 JSON 数据文件清单（手动备份与每日定时备份共用，避免两份清单不同步）
BACKUP_FILES = [
    'models.json', 'models-lite.json', 'models-detail.json',
    'train-models.json', 'hardware.json', 'nv-hardware.json', 'global-hardware.json',
    'crawl-status.json',
    'acl-pytorch-models.json', 'pytorch-models.json', 'mindie-models.json',
    'global-models.json', 'benchmarks.json', 'model-params.json',
    'gpu_lib.json', 'performance.json', 'users.json', 'crawler-config.json',
]

# 注意：不要用 static_url_path='' 把整个项目根目录挂载为静态目录，
# 否则 Flask 内置静态路由 /<path> 会优先于 static_files 白名单，
# 导致 server.py 源码、data/*.json 数据/凭据、日志等被匿名直接下载。
# 静态资源统一由下方 static_files 路由（含扩展名/目录白名单）处理。
app = Flask(__name__)

# ============ Blueprint 注册 ============
# Admin 后台功能模块已逐步拆分为独立 Blueprint，注册到主应用。
# 每个 Blueprint 的 before_request 由 server.py 的 _admin_api_auth / _auth_permission_gate
# 统一拦截（app.before_request 对 Blueprint 路由同样生效）。
from admin.auth_bp import auth_bp
from admin.crawler_bp import crawler_bp, crawler_status
from admin.crawler_bp import load_crawler_sources, _load_crawler_status, execute_crawler
from admin.backup_bp import backup_bp
from admin.gpu_lib_bp import gpu_lib_bp, load_gpu_lib
app.register_blueprint(auth_bp)
app.register_blueprint(crawler_bp)
app.register_blueprint(backup_bp)
app.register_blueprint(gpu_lib_bp)

# 爬虫运行状态（从 crawler_bp 导入，保持 singleton 引用一致）
# CRAWLER_STATUS_FILE / CRAWLER_CONFIG_FILE 已移至 admin/crawler_bp.py

# Admin 后台写操作鉴权：设置环境变量 ADMIN_TOKEN 后，所有 /admin/api/* 的
# POST/PUT/DELETE 请求必须携带匹配的 X-Admin-Token 请求头，否则返回 401。
# 未配置时保持向后兼容（放行），并在启动时打印安全提示。

from admin.api_models_bp import api_models_bp
from admin.api_homepage_bp import api_homepage_bp
from admin.api_global_models_bp import api_global_models_bp
from admin.api_hot_models_bp import api_hot_models_bp
from admin.api_global_detail_bp import api_global_detail_bp
from admin.api_detail_spec_bp import api_detail_spec_bp
from admin.api_hardware_bp import api_hardware_bp
from admin.api_model_params_bp import api_model_params_bp
from admin.api_ascend_model_params_bp import api_ascend_model_params_bp
from admin.api_train_models_bp import api_train_models_bp
from admin.api_ascend_adapter_bp import api_ascend_adapter_bp
from admin.api_benchmarks_bp import api_benchmarks_bp
from admin.api_benchmark_detail_bp import api_benchmark_detail_bp
from admin.api_community_bp import api_community_bp
from admin.api_quote_bp import api_quote_bp
from admin.api_performance_bp import api_performance_bp
from admin.api_compare_bp import api_compare_bp
from admin.api_presales_bp import api_presales_bp
from admin.api_end2end_bp import api_end2end_bp
from admin.api_modeling_bp import api_modeling_bp

app.register_blueprint(api_models_bp)
app.register_blueprint(api_homepage_bp)
app.register_blueprint(api_global_models_bp)
app.register_blueprint(api_hot_models_bp)
app.register_blueprint(api_global_detail_bp)
app.register_blueprint(api_detail_spec_bp)
app.register_blueprint(api_hardware_bp)
app.register_blueprint(api_model_params_bp)
app.register_blueprint(api_ascend_model_params_bp)
app.register_blueprint(api_train_models_bp)
app.register_blueprint(api_ascend_adapter_bp)
app.register_blueprint(api_benchmarks_bp)
app.register_blueprint(api_benchmark_detail_bp)
app.register_blueprint(api_community_bp)
app.register_blueprint(api_quote_bp)
app.register_blueprint(api_performance_bp)
app.register_blueprint(api_compare_bp)
app.register_blueprint(api_presales_bp)
app.register_blueprint(api_end2end_bp)
app.register_blueprint(api_modeling_bp)

ADMIN_TOKEN = os.environ.get('ADMIN_TOKEN', '').strip()


@app.before_request
def _admin_api_auth():
    """保护 Admin 后台的写操作，防止匿名篡改数据/执行爬虫/恢复备份。

    仅对 /admin/api/* 的写方法校验；GET 等只读接口保持开放（首页数据需公开展示）。
    配置了 ADMIN_TOKEN 才启用校验，未配置则放行。
    """
    if not ADMIN_TOKEN:
        return None
    if request.method not in ('POST', 'PUT', 'DELETE', 'PATCH'):
        return None
    if not (request.path.startswith('/admin/api/') or request.path.startswith('/msmodeling/api/perf/')):
        return None
    # 只读接口豁免：普通用户功能页（模型性能查询、AI使能服务报价器）里
    # 以 POST 承载的只读计算接口，无需管理员令牌
    READONLY_POST = {
        '/admin/api/performance/llm-advice',              # AI 选型建议（只读解读）
        '/admin/api/performance/recommend-by-requirement', # 按需求智能选型（只读推荐）
        '/admin/api/quote/generate',                      # 报价器生成报价（只读计算）
        '/admin/api/quote/swarm/start',                   # 专家模式启动（异步只读计算）
        '/admin/api/compare/insight',                     # 硬件对比 AI 解读（只读）
        '/admin/api/modeling/analyze',                    # 场景化极致性能分析（只读计算）
        '/admin/api/modeling/generate-script',            # 生成部署脚本（只读计算）
        '/admin/api/modeling/cancel',                     # 取消分析任务
        '/msmodeling/api/perf/analyze',                   # msmodeling 场景化极致性能分析
        '/msmodeling/api/perf/generate-script',           # msmodeling 生成部署脚本
        '/msmodeling/api/perf/cancel',                    # msmodeling 取消分析任务
    }
    if request.path.rstrip('/') in READONLY_POST:
        return None
    supplied = request.headers.get('X-Admin-Token', '')
    if supplied != ADMIN_TOKEN:
        return jsonify({'error': '未授权：管理员令牌无效或缺失'}), 401
    return None


# ============ 用户认证与权限体系 ============
# 数据模型：data/users.json 存用户（密码仅存 PBKDF2 哈希，绝不存明文）。
# 角色为累积式等级：viewer(1) < member(2) < editor(3) < admin(4)，
# 更高角色拥有更低角色的全部权限。注册默认 viewer（仅可见大模型），
# 由 admin 后台升级到 member 后可见硬件/报价/性能等敏感数据。
from werkzeug.security import generate_password_hash, check_password_hash

USERS_FILE = DATA_DIR / 'users.json'
AUTH_SECRET = os.environ.get('AUTH_SECRET', '').strip() or 'jiuwenswarm-default-auth-secret'
AUTH_TOKEN_TTL = 12 * 3600  # token 有效期 12 小时

# 角色等级映射（数值越大权限越高）
ROLE_LEVEL = {'viewer': 1, 'member': 2, 'editor': 3, 'admin': 4}
# 认证接口自身的路径，不参与权限拦截
AUTH_PUBLIC_PATHS = (
    '/api/auth/login', '/api/auth/register', '/api/auth/me', '/api/auth/logout',
    '/api/auth/change-password',
)

# 敏感数据接口前缀：仅 member(2) 及以上角色可访问（viewer 只能看大模型）。
# 覆盖硬件、报价、性能、评测基准、模型参数等内部价值数据。
SENSITIVE_API_PREFIXES = (
    '/admin/api/homepage/hardware', '/admin/api/homepage/nv-hardware',
    '/admin/api/homepage/global-hardware',
    '/admin/api/hardware-params', '/admin/api/quote/', '/admin/api/benchmarks',
    '/admin/api/compare/', '/admin/api/performance/', '/admin/api/model-params',
    '/admin/api/ascend-model-params', '/api/calc/hw',
    '/admin/api/homepage/nv',
    '/admin/api/end2end/',   # 端到端流水线（会调用 LLM 并生成文档落盘）
    '/admin/api/modeling/',  # 场景化极致性能（实测/缓存/仿真/脚本生成）
    '/msmodeling/api/perf/', # msmodeling 场景化极致性能（实测/缓存/仿真/脚本生成）
)
# 数据维护写操作：所有 /admin/api/* 的 POST/PUT/DELETE/PATCH 默认需 editor(3)+。
# 只读计算接口（READONLY_POST_PATHS）除外；admin 专属接口由 ADMIN_ONLY 优先判定。
EDITOR_WRITE_PREFIXES = ('/admin/api/',)
# 需 admin(4) 才能执行的接口前缀（爬虫/备份恢复/用户管理）
ADMIN_ONLY_PREFIXES = (
    '/admin/api/crawler/', '/admin/api/data/backup', '/admin/api/data/restore',
    '/admin/api/data/backups', '/admin/api/admin/users',
)

# 以 POST 承载的只读计算接口（无数据写副作用），不要求编辑角色，member 即可用
READONLY_POST_PATHS = {
    '/admin/api/quote/generate',                # 报价器生成报价（只读计算）
    '/admin/api/quote/parse-requirement',       # 需求解析（只读计算）
    '/admin/api/quote/swarm/start',             # 专家模式启动（异步只读计算）
    '/admin/api/performance/llm-advice',        # AI 选型建议（只读解读）
    '/admin/api/compare/insight',               # 硬件对比 AI 解读（只读）
    '/admin/api/compare/agent/run',             # 硬件对比智能体（只读工具编排）
    '/admin/api/performance/recommend-by-requirement',  # 按需求智能选型（只读推荐）
    '/api/presales-extract', '/api/presales-recommend',
    '/admin/api/gpu-lib/export',                        # GPU_LIB 导出（只读）
    '/admin/api/modeling/analyze',                      # 场景化极致性能分析（只读计算）
    '/admin/api/modeling/generate-script',              # 生成部署脚本（只读计算）
    '/admin/api/modeling/cancel',                       # 取消分析任务
    '/msmodeling/api/perf/analyze',                     # msmodeling 场景化极致性能分析
    '/msmodeling/api/perf/generate-script',             # msmodeling 生成部署脚本
    '/msmodeling/api/perf/cancel',                      # msmodeling 取消分析任务
}


def load_users():
    data = load_json(USERS_FILE) or {}
    return data.get('users', [])


def save_users(users):
    save_json(USERS_FILE, {'users': users})


def find_user(username=None, uid=None):
    users = load_users()
    if username is not None:
        return next((u for u in users if u.get('username') == username), None)
    return next((u for u in users if u.get('id') == uid), None)


def _b64e(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def _b64d(s):
    return base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))


def make_token(user):
    """签发 HS256 风格 JWT（自签，不依赖第三方库）。"""
    header = _b64e(json.dumps({'alg': 'HS256', 'typ': 'JWT'}).encode())
    payload = _b64e(json.dumps({
        'uid': user['id'], 'username': user['username'], 'role': user['role'],
        'exp': int(time.time()) + AUTH_TOKEN_TTL,
    }).encode())
    signing = f'{header}.{payload}'.encode()
    sig = hmac.new(AUTH_SECRET.encode(), signing, hashlib.sha256).digest()
    return f'{header}.{payload}.{_b64e(sig)}'


def verify_token(token):
    """校验并解析 token，成功返回用户 dict，失败返回 None。"""
    try:
        parts = token.split('.')
        if len(parts) != 3:
            return None
        header, payload, sig = parts
        expected = hmac.new(AUTH_SECRET.encode(), f'{header}.{payload}'.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64d(sig), expected):
            return None
        data = json.loads(_b64d(payload))
        if data.get('exp', 0) < time.time():
            return None
        user = find_user(uid=data.get('uid'))
        if not user or user.get('status') != 'active':
            return None
        # 以库中最新角色为准，避免 token 里角色过期后仍沿用旧权限
        data['role'] = user['role']
        return data
    except Exception:
        return None


def current_user():
    """从请求头 Authorization: Bearer <token> 解析当前用户，未登录返回 None。"""
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return None
    return verify_token(auth[len('Bearer '):].strip())


def role_level(role):
    return ROLE_LEVEL.get(role, 0)


@app.before_request
def _auth_permission_gate():
    """统一权限拦截：所有 /api/auth/* 之外的接口按需校验登录角色。

    - /api/auth/* 认证接口本身始终开放（除 me/change-password 需登录）；
    - 敏感数据接口要求 member(2)+；
    - 数据维护写操作要求 editor(3)+；
    - 爬虫/备份/用户管理要求 admin(4)+。
    未登录访问受保护接口返回 401，角色不足返回 403。
    """
    path = request.path.rstrip('/')
    # 认证接口自身放行（其中需登录的接口在各自函数内校验）
    if path.startswith('/api/auth/'):
        return None

    # 判定所需最低角色
    need = None
    # 场景化极致性能（实测/缓存/仿真/脚本生成）仅 member(2)+ 可用
    if path.startswith('/admin/api/modeling/') or path.startswith('/msmodeling/api/perf/'):
        need = 'member'
    # 前端 Admin 页面所有只读操作不再需要登录鉴权
    if request.method in ('POST', 'PUT', 'DELETE', 'PATCH'):
        # 只读计算接口（以 POST 承载的计算/推荐，无数据写副作用）不视为编辑写操作
        if path.rstrip('/') not in READONLY_POST_PATHS:
            if any(path.startswith(p) for p in EDITOR_WRITE_PREFIXES):
                need = 'editor'
        # admin 专属写操作
        if any(path.startswith(p) for p in ADMIN_ONLY_PREFIXES):
            need = 'admin'
    if need is None:
        return None

    user = current_user()
    if user is None:
        return jsonify({'error': '未登录或登录已过期，请先登录'}), 401
    if role_level(user.get('role')) < role_level(need):
        return jsonify({'error': f'权限不足：需要 {need} 及以上角色'}), 403
    return None


# 用户认证 API 移至 admin/auth_bp.py
# ============ 辅助函数 ============

def load_json(filepath):
    """加载 JSON 文件，文件不存在或解析失败时返回 None"""
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


# ============ JSON 文件 mtime 缓存 ============
# 高频只读数据文件（models-lite/hardware 等）在多个 API 中被反复读取，
# 每次全量解析开销较大。这里按文件 mtime 做进程内缓存：文件未变化时直接复用，
# 避免重复读盘与 json 解析。save_json 是唯一的 JSON 写入入口，写后自动失效。
_JSON_CACHE = {}
_JSON_CACHE_LOCK = threading.Lock()


def load_json_cached(filepath):
    """加载 JSON 文件，带 mtime 缓存（仅用于高频只读数据文件）。

    文件不存在/解析失败时返回 None，与 load_json 行为一致。
    """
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
    """使某个 JSON 文件（或路径前缀）的缓存失效。

    用于 save_json 之外的写路径（如备份恢复直接用 shutil 覆盖文件）。
    """
    key = str(filepath)
    with _JSON_CACHE_LOCK:
        if key in _JSON_CACHE:
            _JSON_CACHE.pop(key, None)


def save_json(filepath, data):
    """保存 JSON 文件"""
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    _invalidate_json_cache(filepath)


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


def paginate(items, page, page_size):
    """通用分页函数"""
    total = len(items)
    start = (page - 1) * page_size
    end = start + page_size
    return items[start:end], total, max(1, (total + page_size - 1) // page_size)


def _parse_int(request, key, default, min_val=None, max_val=None):
    """安全解析整型请求参数。

    非法值（非数字/越界）回退到 default，可选夹取到 [min_val, max_val]，
    避免 ?page=abc 之类的畸形参数直接抛 ValueError 导致 500。
    """
    try:
        val = int(request.args.get(key, default))
    except (TypeError, ValueError):
        val = default
    if min_val is not None:
        val = max(min_val, val)
    if max_val is not None:
        val = min(max_val, val)
    return val


def get_all_sources():
    """获取所有数据来源"""
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    return sorted(list(set(m.get('source', '未知') for m in models)))


def get_all_categories():
    """获取所有分类"""
    models = load_json_cached(DATA_DIR / 'models-lite.json') or []
    return sorted(list(set(m.get('category', '其他') for m in models)))


# ============ 静态文件路由 ============

@app.route('/')
def index():
    return send_from_directory(str(BASE_DIR), 'index.html')


@app.route('/presales-end2end')
def presales_end2end():
    """端到端 Agent 流水线对话工作台"""
    return send_from_directory(str(BASE_DIR), 'presales_end2end_chat.html')


# ============ Admin 路由 ============

def _no_cache(resp):
    """禁止浏览器缓存静态资源，确保改版后强制拉取最新 js/css。"""
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp

@app.route('/admin')
@app.route('/admin/')
def admin_index():
    return send_from_directory(str(BASE_DIR / 'admin'), 'index.html')


@app.route('/admin/css/<path:filename>')
def admin_css(filename):
    resp = send_from_directory(str(BASE_DIR / 'admin' / 'css'), filename)
    _no_cache(resp)
    return resp


@app.route('/admin/js/<path:filename>')
def admin_js(filename):
    resp = send_from_directory(str(BASE_DIR / 'admin' / 'js'), filename)
    _no_cache(resp)
    return resp



# api_models 移至 admin/api_models_bp.py
# api_homepage 移至 admin/api_homepage_bp.py
# api_global_models 移至 admin/api_global_models_bp.py
# api_hot_models 移至 admin/api_hot_models_bp.py
# api_global_detail 移至 admin/api_global_detail_bp.py
# api_detail_spec 移至 admin/api_detail_spec_bp.py
# api_hardware 移至 admin/api_hardware_bp.py
# api_model_params 移至 admin/api_model_params_bp.py
# api_train_models 移至 admin/api_train_models_bp.py
# api_ascend_adapter 移至 admin/api_ascend_adapter_bp.py
# api_benchmarks 移至 admin/api_benchmarks_bp.py
# api_benchmark_detail 移至 admin/api_benchmark_detail_bp.py
# ============ 定时备份任务 ============

def scheduled_backup():
    """每天晚上 23:00 自动备份数据"""
    backup_dir = DATA_DIR / 'backups'
    backup_dir.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    backed_up = []
    for f in BACKUP_FILES:
        src = DATA_DIR / f
        if src.exists():
            dst = backup_dir / f'{timestamp}_{f}'
            shutil.copy2(src, dst)
            backed_up.append(f)
    print(f"[{timestamp}] ⏰ 定时备份完成: {len(backed_up)} 个文件 ({', '.join(backed_up)})")


def run_daily_backup():
    """定时线程：每天 23:00 执行备份"""
    while True:
        now = datetime.now()
        # 计算到下一次 23:00 的秒数
        target = now.replace(hour=23, minute=0, second=0, microsecond=0)
        if now >= target:
            # 如果已经过了今天的 23:00，则计算到明天
            from datetime import timedelta
            target = target + timedelta(days=1)
        wait_seconds = (target - now).total_seconds()
        threading.Event().wait(wait_seconds)
        try:
            scheduled_backup()
        except Exception as e:
            print(f"[{datetime.now().strftime('%Y%m%d_%H%M%S')}] ⏰ 定时备份失败: {e}")


def run_daily_crawler():
    """定时线程：每天 24:00（午夜 0 点）自动执行模型爬取任务"""
    while True:
        now = datetime.now()
        # 计算到下一次 24:00（即次日 00:00）的秒数
        target = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        wait_seconds = (target - now).total_seconds()
        threading.Event().wait(wait_seconds)
        try:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ⏰ 定时爬取开始（每天 24:00）...")
            # 若上一次爬虫仍在运行则跳过本次，避免并发冲突
            if crawler_status['running']:
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ⏰ 定时爬取跳过：爬虫仍在运行中")
                continue
            execute_crawler()
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ⏰ 定时爬取结束（状态: {crawler_status['last_status']}）")
        except Exception as e:
            print(f"[{datetime.now().strftime('%Y%m%d_%H%M%S')}] ⏰ 定时爬取失败: {e}")


# api_quote 移至 admin/api_quote_bp.py
# api_performance 移至 admin/api_performance_bp.py
# api_compare 移至 admin/api_compare_bp.py
# ============ 首页静态文件路由（放在 Admin 路由之后）============

# 允许公开访问的静态资源扩展名（其余如 .py/.json/.log/.md/.xlsx 等一律屏蔽，
# 避免 server.py 源码、data/*.json 数据与凭据、日志等被匿名下载）
_PUBLIC_STATIC_EXTS = {
    '.html', '.htm', '.css', '.js', '.map',
    '.png', '.jpg', '.jpeg', '.gif', '.svg', '.ico', '.webp', '.avif',
    '.woff', '.woff2', '.ttf', '.eot', '.otf',
}
# 禁止直接服务的敏感目录（源码/数据/凭据/日志/版本库等）
_BLOCKED_STATIC_DIRS = (
    'data/', 'skills/', 'logs/', 'scripts/', 'node_modules/',
    '__pycache__/', '.git/', '.gitcode/', '.agent_history/', 'Yuxi/',
)


def _is_public_static(path):
    """判断 path 是否为允许公开访问的静态资源。

    规则：不在敏感目录内、扩展名在白名单内，才允许直接返回文件。
    """
    p = path.lstrip('/')
    if any(p.startswith(d) for d in _BLOCKED_STATIC_DIRS):
        return False
    ext = os.path.splitext(p)[1].lower()
    return ext in _PUBLIC_STATIC_EXTS


# ============ 建模仿真控制台（msmodeling Web Console 集成）============

MSMODELING_DIST = BASE_DIR / 'msmodeling' / 'web_ui' / 'frontend' / 'dist'
MSMODELING_BACKEND = os.environ.get('MSMODELING_BACKEND', 'http://127.0.0.1:8123')


@app.route('/msmodeling')
@app.route('/msmodeling/')
def msmodeling_index():
    if not (MSMODELING_DIST / 'index.html').exists():
        return jsonify({'error': 'msmodeling 前端未构建'}), 404
    resp = send_from_directory(str(MSMODELING_DIST), 'index.html')
    _no_cache(resp)
    return resp


@app.route('/msmodeling/perf')
@app.route('/msmodeling/perf/')
def msmodeling_perf():
    """/msmodeling/perf 由 msmodeling SPA 主界面路由渲染（内置「场景化极致性能」页面）。"""
    return msmodeling_index()


@app.route('/msmodeling/perf-frame')
def msmodeling_perf_frame():
    """场景化极致性能内容页（供 msmodeling 主界面 /perf 页面内嵌，API 走 /msmodeling/api/perf/*）。"""
    resp = send_from_directory(str(BASE_DIR), 'modeling_perf.html')
    _no_cache(resp)
    return resp


@app.route('/msmodeling/api/<path:path>', methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS'])
def msmodeling_api_proxy(path):
    """把 /msmodeling/api/* 反向代理到本机 msmodeling FastAPI 后端。"""
    import requests as _requests

    url = MSMODELING_BACKEND.rstrip('/') + '/api/' + path
    if request.query_string:
        url += '?' + request.query_string.decode('utf-8', errors='replace')
    fwd_headers = {
        k: v for k, v in request.headers.items()
        if k.lower() not in ('host', 'content-length', 'connection', 'accept-encoding')
    }
    body = request.get_data() if request.method not in ('GET', 'HEAD') else None
    try:
        upstream = _requests.request(
            method=request.method, url=url, headers=fwd_headers, data=body,
            stream=True, timeout=(5, 3600),
        )
    except Exception as exc:
        return jsonify({'detail': 'msmodeling 后端服务不可用: %s' % exc}), 502

    def _stream():
        try:
            for chunk in upstream.iter_content(chunk_size=8192):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    resp_headers = {
        k: v for k, v in upstream.headers.items()
        if k.lower() not in ('content-length', 'transfer-encoding', 'connection', 'content-encoding')
    }
    return Response(
        stream_with_context(_stream()),
        status=upstream.status_code,
        headers=resp_headers,
    )


@app.route('/msmodeling/<path:path>')
def msmodeling_static(path):
    if path.startswith('api/'):
        return jsonify({'detail': 'Not Found'}), 404
    target = MSMODELING_DIST / path
    if target.exists() and target.is_file():
        resp = send_from_directory(str(MSMODELING_DIST), path)
        _no_cache(resp)
        return resp
    # SPA 路由回退到 index.html
    if not (MSMODELING_DIST / 'index.html').exists():
        return jsonify({'error': 'msmodeling 前端未构建'}), 404
    return send_from_directory(str(MSMODELING_DIST), 'index.html')


# api_community 移至 admin/api_community_bp.py
# ============ 启动 ============
# api_presales 移至 admin/api_presales_bp.py
# api_end2end 移至 admin/api_end2end_bp.py

@app.route('/<path:path>')
def static_files(path):
    # 排除 admin 路由（让 Flask 匹配更具体的 admin 路由）
    if path.startswith('admin/'):
        return admin_index()
    # 仅允许公开静态资源，屏蔽源码/数据/凭据/日志等敏感文件
    if _is_public_static(path):
        file_path = BASE_DIR / path
        if file_path.exists() and file_path.is_file():
            resp = send_from_directory(str(BASE_DIR), path)
            _no_cache(resp)
            return resp
    # 未知路径或不公开文件：SPA 回退首页；敏感路径则返回 404，避免泄露
    if any(path.lstrip('/').startswith(d) for d in _BLOCKED_STATIC_DIRS):
        return ('Not Found', 404)
    # API 未知路径返回 JSON 404（而非 SPA HTML 回退），
    # 避免前端 res.json() 解析到 HTML 报 "Unexpected token '<'"。
    if path.startswith('api/') or path.startswith('admin/api/'):
        return jsonify({'error': '接口不存在'}), 404
    return send_from_directory(str(BASE_DIR), 'index.html')




READONLY_POST_PATHS.update({
    '/admin/api/end2end/analyze-requirement',
    '/admin/api/end2end/generate-proposal',
    '/admin/api/end2end/generate-ppt',
    '/admin/api/end2end/generate-service-proposal',
    '/admin/api/end2end/generate-quote-excel',
    '/admin/api/end2end/generate-battlepack',
    '/admin/api/end2end/download-all',
    '/admin/api/end2end/run',
})


if __name__ == '__main__':
    # 加载爬虫历史状态（重启后保留历史日志）
    _load_crawler_status()
    # 启动定时备份线程（每天 23:00 自动备份）
    backup_thread = threading.Thread(target=run_daily_backup, daemon=True)
    backup_thread.start()
    print("⏰ 定时备份已启动（每天 23:00 自动备份）")

    # 启动定时爬取线程（每天 24:00 / 午夜 0 点自动爬取模型）
    crawler_thread = threading.Thread(target=run_daily_crawler, daemon=True)
    crawler_thread.start()
    print("⏰ 定时爬取已启动（每天 24:00 自动爬取模型）")

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    print(f"🚀 服务启动于 http://localhost:{port}")
    print(f"   📋 首页: http://localhost:{port}/")
    print(f"   ⚙️  Admin: http://localhost:{port}/admin")
    if ADMIN_TOKEN:
        print("🔒 Admin 写操作鉴权已启用（X-Admin-Token）")
    else:
        print("⚠️  未设置 ADMIN_TOKEN 环境变量，Admin 写操作未鉴权；生产环境请设置 ADMIN_TOKEN 启用保护")
    # threaded=True：智能体 SSE 为长连接，必须允许并发处理其他请求
    app.run(host='0.0.0.0', port=port, debug=False, threaded=True)
