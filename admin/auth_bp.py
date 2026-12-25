"""
用户认证与权限 Blueprint
提供 /api/auth/* 登录注册和 /admin/api/admin/users 用户管理接口
"""
import os
import re
import json
import time
import hmac
import base64
import hashlib
from datetime import datetime

from flask import Blueprint, jsonify, request
from werkzeug.security import generate_password_hash, check_password_hash

from admin.common import DATA_DIR, load_json, save_json

auth_bp = Blueprint('auth', __name__)

# ============ 配置 ============
USERS_FILE = DATA_DIR / 'users.json'
AUTH_SECRET = os.environ.get('AUTH_SECRET', '').strip() or 'jiuwenswarm-default-auth-secret'
AUTH_TOKEN_TTL = 12 * 3600  # token 有效期 12 小时

ROLE_LEVEL = {'viewer': 1, 'member': 2, 'editor': 3, 'admin': 4}

# 认证接口自身的路径（不参与权限拦截）
AUTH_PUBLIC_PATHS = (
    '/api/auth/login', '/api/auth/register', '/api/auth/me', '/api/auth/logout',
    '/api/auth/change-password',
)

# 敏感数据接口前缀：仅 member(2) 及以上角色可访问
SENSITIVE_API_PREFIXES = (
    '/admin/api/homepage/hardware', '/admin/api/homepage/nv-hardware',
    '/admin/api/homepage/global-hardware',
    '/admin/api/hardware-params', '/admin/api/quote/', '/admin/api/benchmarks',
    '/admin/api/compare/', '/admin/api/performance/', '/admin/api/model-params',
    '/admin/api/ascend-model-params', '/api/calc/hw',
    '/admin/api/homepage/nv',
    '/admin/api/end2end/',
)
# 数据维护写操作：所有 /admin/api/* 的 POST/PUT/DELETE/PATCH 默认需 editor(3)+
EDITOR_WRITE_PREFIXES = ('/admin/api/',)
# 需 admin(4) 才能执行的接口前缀
ADMIN_ONLY_PREFIXES = (
    '/admin/api/crawler/', '/admin/api/data/backup', '/admin/api/data/restore',
    '/admin/api/data/backups', '/admin/api/admin/users',
)

# 以 POST 承载的只读计算接口（无数据写副作用）
READONLY_POST_PATHS = {
    '/admin/api/quote/generate',
    '/admin/api/quote/parse-requirement',
    '/admin/api/quote/swarm/start',
    '/admin/api/performance/llm-advice',
    '/admin/api/compare/insight',
    '/admin/api/compare/agent/run',
    '/admin/api/performance/recommend-by-requirement',
    '/api/presales-extract', '/api/presales-recommend',
    '/admin/api/gpu-lib/export',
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
    """签发 HS256 风格 JWT"""
    header = _b64e(json.dumps({'alg': 'HS256', 'typ': 'JWT'}).encode())
    payload = _b64e(json.dumps({
        'uid': user['id'], 'username': user['username'], 'role': user['role'],
        'exp': int(time.time()) + AUTH_TOKEN_TTL,
    }).encode())
    signing = f'{header}.{payload}'.encode()
    sig = hmac.new(AUTH_SECRET.encode(), signing, hashlib.sha256).digest()
    return f'{header}.{payload}.{_b64e(sig)}'


def verify_token(token):
    """校验并解析 token"""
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
        data['role'] = user['role']
        return data
    except Exception:
        return None


def current_user():
    """从请求头解析当前用户"""
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return None
    return verify_token(auth[len('Bearer '):].strip())


def role_level(role):
    return ROLE_LEVEL.get(role, 0)


# ============ 用户认证 API ============

@auth_bp.route('/api/auth/register', methods=['POST'])
def api_auth_register():
    data = request.json or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    email = (data.get('email') or '').strip()

    if not username or not password:
        return jsonify({'error': '用户名和密码不能为空'}), 400
    if not re.fullmatch(r'[A-Za-z0-9_\-]{3,32}', username):
        return jsonify({'error': '用户名需为 3-32 位字母、数字、下划线或中划线'}), 400
    if len(password) < 6:
        return jsonify({'error': '密码长度不能少于 6 位'}), 400
    if find_user(username=username):
        return jsonify({'error': '用户名已存在'}), 409

    users = load_users()
    user = {
        'id': f"u_{int(time.time())}_{len(users) + 1}",
        'username': username,
        'password_hash': generate_password_hash(password),
        'email': email,
        'role': 'viewer',
        'status': 'active',
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'last_login': None,
    }
    users.append(user)
    save_users(users)
    return jsonify({'success': True, 'message': '注册成功，默认权限为查看大模型；如需查看硬件等数据请联系管理员升级权限',
                    'user': {'id': user['id'], 'username': username, 'role': user['role']}}), 201


@auth_bp.route('/api/auth/login', methods=['POST'])
def api_auth_login():
    data = request.json or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    user = find_user(username=username)
    if not user or not check_password_hash(user.get('password_hash', ''), password):
        return jsonify({'error': '用户名或密码错误'}), 401
    if user.get('status') != 'active':
        return jsonify({'error': '账号已被禁用，请联系管理员'}), 403

    users = load_users()
    for u in users:
        if u.get('id') == user['id']:
            u['last_login'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    save_users(users)

    token = make_token(user)
    return jsonify({'success': True, 'token': token, 'user': {
        'id': user['id'], 'username': user['username'], 'role': user['role'],
    }})


@auth_bp.route('/api/auth/me', methods=['GET'])
def api_auth_me():
    user = current_user()
    if not user:
        return jsonify({'error': '未登录'}), 401
    return jsonify({'user': {
        'id': user['uid'], 'username': user['username'], 'role': user['role'],
    }})


@auth_bp.route('/api/auth/logout', methods=['POST'])
def api_auth_logout():
    return jsonify({'success': True})


@auth_bp.route('/api/auth/change-password', methods=['POST'])
def api_auth_change_password():
    user = current_user()
    if not user:
        return jsonify({'error': '未登录'}), 401
    data = request.json or {}
    old_pw = data.get('old_password') or ''
    new_pw = data.get('new_password') or ''
    if len(new_pw) < 6:
        return jsonify({'error': '新密码长度不能少于 6 位'}), 400
    users = load_users()
    for u in users:
        if u.get('id') == user['uid']:
            if not check_password_hash(u.get('password_hash', ''), old_pw):
                return jsonify({'error': '原密码错误'}), 400
            u['password_hash'] = generate_password_hash(new_pw)
            save_users(users)
            return jsonify({'success': True, 'message': '密码修改成功'})
    return jsonify({'error': '用户不存在'}), 404


# ============ 用户管理 API（admin）============

@auth_bp.route('/admin/api/admin/users', methods=['GET'])
def api_admin_users_list():
    users = load_users()
    return jsonify({'users': [{
        'id': u['id'], 'username': u['username'], 'email': u.get('email', ''),
        'role': u['role'], 'status': u.get('status', 'active'),
        'created_at': u.get('created_at', ''), 'last_login': u.get('last_login', ''),
    } for u in users]})


@auth_bp.route('/admin/api/admin/users', methods=['POST'])
def api_admin_user_create():
    data = request.json or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    role = data.get('role') or 'viewer'
    if not username or not password:
        return jsonify({'error': '用户名和密码不能为空'}), 400
    if role not in ROLE_LEVEL:
        return jsonify({'error': '无效的角色'}), 400
    if find_user(username=username):
        return jsonify({'error': '用户名已存在'}), 409
    users = load_users()
    user = {
        'id': f"u_{int(time.time())}_{len(users) + 1}",
        'username': username,
        'password_hash': generate_password_hash(password),
        'email': (data.get('email') or '').strip(),
        'role': role,
        'status': 'active',
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'last_login': None,
    }
    users.append(user)
    save_users(users)
    return jsonify({'success': True, 'user': user}), 201


@auth_bp.route('/admin/api/admin/users/<user_id>', methods=['PUT'])
def api_admin_user_update(user_id):
    data = request.json or {}
    users = load_users()
    for u in users:
        if u.get('id') == user_id:
            if 'role' in data:
                if data['role'] not in ROLE_LEVEL:
                    return jsonify({'error': '无效的角色'}), 400
                u['role'] = data['role']
            if 'status' in data:
                if data['status'] == '__toggle':
                    u['status'] = 'disabled' if u.get('status') == 'active' else 'active'
                else:
                    u['status'] = 'active' if data['status'] == 'active' else 'disabled'
            if data.get('password'):
                if len(data['password']) < 6:
                    return jsonify({'error': '密码长度不能少于 6 位'}), 400
                u['password_hash'] = generate_password_hash(data['password'])
            save_users(users)
            return jsonify({'success': True, 'user': u})
    return jsonify({'error': '用户不存在'}), 404


@auth_bp.route('/admin/api/admin/users/<user_id>', methods=['DELETE'])
def api_admin_user_delete(user_id):
    users = load_users()
    new_users = [u for u in users if u.get('id') != user_id]
    if len(new_users) == len(users):
        return jsonify({'error': '用户不存在'}), 404
    save_users(new_users)
    return jsonify({'success': True})
