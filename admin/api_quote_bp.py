"""
api_quote - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, sys, time, threading, uuid
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR
from admin.auth_bp import current_user

api_quote_bp = Blueprint('api_quote', __name__)

# ============ AI使能服务报价器 ============

QUOTE_CONFIG_FILE = DATA_DIR / 'quote_config.json'
QUOTE_HISTORY_FILE = DATA_DIR / 'quote_history.json'

# 服务目录（与 js/quote-data.js 保持一致，作为后端报价金额的权威来源）
# 默认内置目录；可通过后台管理页持久化到 data/quote_services.json 后增删改。
QUOTE_SERVICES_FILE = DATA_DIR / 'quote_services.json'

QUOTE_CATEGORIES = [
    {'id': 1, 'name': 'AI赋能'},
    {'id': 2, 'name': 'AI基础开发与运行环境搭建'},
    {'id': 3, 'name': '模型安装'},
    {'id': 4, 'name': '应用搭建'},
    {'id': 5, 'name': '硬件集群组网'},
    {'id': 6, 'name': '维护升级'},
]

_DEFAULT_QUOTE_SERVICES = [
    {'code': '45SC0109', 'name': '开发与运行环境部署赋能', 'days': 2, 'category': 1},
    {'code': '45SC0110', 'name': '集群环境搭建部署赋能', 'days': 2, 'category': 1},
    {'code': '45SC0111', 'name': '开发工具赋能', 'days': 2, 'category': 1},
    {'code': '45SC0133', 'name': '模型迁移/部署赋能', 'days': 2, 'category': 1},
    {'code': '45SC0134', 'name': '本地化知识库/工作流赋能', 'days': 2, 'category': 1},
    {'code': '45SC0112', 'name': '安装部署评估与方案设计（必选）', 'days': 2, 'category': 2},
    {'code': '45SC0113', 'name': '运行开发环境搭建', 'days': 1, 'category': 2},
    {'code': '45SC0114', 'name': '推理容器镜像', 'days': 2, 'category': 2},
    {'code': '45SC0115', 'name': '模型部署评估与方案设计（必选）', 'days': 2, 'category': 3},
    {'code': '42SC0118', 'name': '模型增量包（1人天/实例）', 'days': 1, 'category': 3},
    {'code': '42SC0119', 'name': 'DeepSeek集群部署（8人天）', 'days': 8, 'category': 3},
    {'code': '45SC0135', 'name': '常规大模型部署', 'days': 5, 'category': 3},
    {'code': '42SC0120', 'name': '专项调优（单次15人天）', 'days': 15, 'category': 3},
    {'code': '45SC0136', 'name': 'RAG模型部署', 'days': 3, 'category': 3},
    {'code': '42SC0121', 'name': '模型迁移评估与方案设计（必选-单次）', 'days': 5, 'category': 3},
    {'code': '42SC0122', 'name': '模型迁移(单个)', 'days': 10, 'category': 3},
    {'code': '45SC0137', 'name': '简易前端界面', 'days': 2, 'category': 4},
    {'code': '45SC0138', 'name': 'RAG服务', 'days': 3, 'category': 4},
    {'code': '45SC0139', 'name': '知识库/工作流demo构建', 'days': 2, 'category': 4},
    {'code': '45SC0120', 'name': '集群环境搭建方案设计', 'days': 3, 'category': 5},
    {'code': '45SC0121', 'name': '双机组网', 'days': 2, 'category': 5},
    {'code': '45SC0122', 'name': '多机跨交换机组网', 'days': 5, 'category': 5},
    {'code': '45SC0123', 'name': '集群验证', 'days': 5, 'category': 5},
    {'code': '45SC0124', 'name': '根据部署模型进行升级服务', 'days': 20, 'category': 6},
]


def load_quote_services():
    """读取服务目录；文件不存在或损坏时回退到内置默认目录。"""
    data = load_json(QUOTE_SERVICES_FILE)
    if isinstance(data, list) and data:
        return data
    return [dict(s) for s in _DEFAULT_QUOTE_SERVICES]


def get_quote_service_by_code():
    return {s['code']: s for s in load_quote_services()}

# ============ 昇腾模型适配清单（技术方案选型用）============
# 检索优先级：① 昇腾适配清单 → ② MindIE → ③ 大模型训练清单 → ④ 小模型清单
MODEL_ADAPT_FILE = DATA_DIR / 'models.json'
MODEL_ADAPT_DETAIL_FILE = DATA_DIR / 'models-detail.json'
MODEL_MINDIE_FILE = DATA_DIR / 'mindie-models.json'
MODEL_TRAIN_FILE = DATA_DIR / 'train-models.json'
MODEL_SMALL_ACL_FILE = DATA_DIR / 'acl-pytorch-models.json'
MODEL_SMALL_PT_FILE = DATA_DIR / 'pytorch-models.json'


def _load_model_list(path, key=None):
    """读取模型清单文件，统一返回列表。"""
    data = load_json(path)
    if not data:
        return []
    if isinstance(data, dict):
        if key and isinstance(data.get(key), list):
            return data[key]
        for v in data.values():
            if isinstance(v, list):
                return v
        return []
    return data if isinstance(data, list) else []


def _model_name(m):
    """取模型记录的名称字段（不同清单字段名不同）。"""
    for k in ('name', 'model_abbr_name', 'model_name'):
        if m.get(k):
            return str(m[k])
    return ''


def _find_model(name):
    """按优先级查找模型：适配清单 → MindIE → 训练清单 → 小模型清单。

    返回 {source, model, matched} 或 None（未找到）。
    """
    if not name:
        return None
    target = str(name).strip().lower()

    def _search(items, source):
        for m in items:
            if _model_name(m).strip().lower() == target:
                return {'source': source, 'model': m, 'matched': _model_name(m)}
        return None

    # ① 昇腾适配清单（主源，models.json / models-detail.json）
    for f in (MODEL_ADAPT_FILE, MODEL_ADAPT_DETAIL_FILE):
        r = _search(_load_model_list(f), '昇腾适配清单')
        if r:
            return r
    # ② MindIE
    r = _search(_load_model_list(MODEL_MINDIE_FILE), 'MindIE')
    if r:
        return r
    # ③ 大模型训练清单
    r = _search(_load_model_list(MODEL_TRAIN_FILE, 'models'), '大模型训练清单')
    if r:
        return r
    # ④ 小模型清单（ACL + PyTorch）
    for f in (MODEL_SMALL_ACL_FILE, MODEL_SMALL_PT_FILE):
        r = _search(_load_model_list(f), '小模型清单')
        if r:
            return r
    return None


def load_quote_config():
    """读取报价器 LLM 连接配置。

    支持用环境变量 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 覆盖配置文件，
    便于将凭据放在环境而非落盘到 data/ 目录（data/ 已被静态路由屏蔽，此处为纵深防御）。
    """
    cfg = load_json(QUOTE_CONFIG_FILE)
    if not cfg or not isinstance(cfg, dict):
        cfg = {'llm': {'base_url': '', 'api_key': '', 'model': ''}, 'price_per_day': 6000, 'enabled': True}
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


def save_quote_config(cfg):
    """保存报价器 LLM 连接配置。"""
    save_json(QUOTE_CONFIG_FILE, cfg)


def load_quote_history():
    """读取历史报价列表。"""
    hist = load_json(QUOTE_HISTORY_FILE)
    return hist if isinstance(hist, list) else []


_CN_SCALE_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
                    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_CLUSTER_SCALE_KEYWORDS = ("集群", "多机", "多台", "组网", "跨交换机", "双机")


def _scale_required_codes(text):
    """按算力规模判定必须包含的组网编码：2 台双机，3 台及以上多机。

    显式台数优先；无台数但出现集群/多机/组网描述时按多机处理。
    「2 台交换机」不算算力规模，直接忽略。
    """
    text = str(text or "")
    counts = []
    for match in re.finditer(r'(\d+|[一二两三四五六七八九十])\s*(?:台|节点|服务器|机)', text):
        if "交换机" in text[match.end():match.end() + 3]:
            continue
        raw = match.group(1)
        counts.append(int(raw) if raw.isdigit() else _CN_SCALE_DIGITS.get(raw, 0))
    count = max(counts) if counts else 0
    if "双机" in text and count < 2:
        count = 2
    clusterish = any(word in text for word in _CLUSTER_SCALE_KEYWORDS)
    if count < 2 and not clusterish:
        return [], ""
    if count == 2:
        return ["45SC0121"], "算力规模为 2 台，需双机组网"
    if count >= 3:
        return ["45SC0122"], "算力规模为 %d 台，需多机组网" % count
    return ["45SC0122"], "需求涉及集群/多机部署，需多机组网"


def _call_llm_for_quote(requirement, cfg):
    """调用本地大模型（OpenAI 兼容接口），返回推荐的报价 JSON 字符串。

    复用 _call_llm_json 的统一调用逻辑，仅在此构造报价专属的 system/user 提示词。
    """
    from admin.api_performance_bp import _call_llm_json
    catalog_lines = []
    for s in load_quote_services():
        catalog_lines.append(f"[{s['code']}] {s['name']}（{s['days']}人天）")

    system_prompt = (
        '你是昇腾AI使能服务的售前技术方案与报价专家。根据客户需求，先给出技术方案，再推荐服务项。\n'
        '只输出一个 JSON 对象，不要输出其他任何文字。JSON 格式：\n'
        '{"plan": "技术方案正文（markdown，含：需求分析/总体架构/模型选型与理由/部署与实施步骤/服务项说明，各章节用 ## 标题）", '
        '"model": "方案选用的模型名称（若需求明确指定则用指定名称，否则从客户描述中推断）", '
        '"codes": ["服务编码1", "服务编码2"], "summary": "一句话报价方案说明"}\n'
        '要求：\n'
        '1. plan 用 markdown 撰写，条理清晰、面向售前客户。\n'
        '2. model 尽量填写具体的模型名（如 DeepSeek-R1、Qwen2.5-72B），不要编造；不确定可留空。\n'
        '3. codes 只能包含下方目录中存在且与需求相关的服务编码。\n'
        '4. 若需求涉及模型部署/环境搭建，应包含对应的"必选"评估方案项。\n'
        '5. 不要编造目录中不存在的服务或编码。\n'
        '6. 算力规模达到 2 台服务器/节点（含 A2、A3、650、850 等）时，必须包含双机组网 45SC0121；'
        '3 台及以上或集群/多机/跨交换机部署时，必须包含多机跨交换机组网 45SC0122。\n'
        '服务目录：\n' + '\n'.join(catalog_lines)
    )
    return _call_llm_json(system_prompt, f'客户需求：{requirement}', cfg)


def _call_llm_for_quote_lite(requirement, full_codes, cfg):
    """在完整版编码基础上，请求 LLM 裁剪出轻量版（核心+必选，去除附加值/可延后项）。

    full_codes 是完整版已确定的编码清单，LLM 从中选择子集，
    确定性计价逻辑与完整版相同。
    """
    from admin.api_performance_bp import _call_llm_json
    catalog_lines = []
    services = load_quote_services()
    index = {s['code']: s for s in services}
    for code in full_codes:
        s = index.get(code)
        if s:
            catalog_lines.append(f"[{s['code']}] {s['name']}（{s['days']}人天）")

    system_prompt = (
        '你是昇腾AI使能服务的售前成本优化顾问。\n'
        '客户需求原预算不足，需要在已选服务编码中筛选出「轻量版」清单。\n'
        '策略：保留必选评估项和核心交付项，去掉附加值高/可延后/可以后续补充的服务。\n'
        '只输出一个 JSON 对象，不要输出其他文字。\n'
        '{"lite_codes": ["服务编码1", "服务编码2"], "summary": "轻量版方案说明（100字内）"}\n'
        '要求：\n'
        '1. lite_codes 必须是 full_codes 的子集，且不能为空。\n'
        '2. 目录中标有"必选"的服务编码必须保留。\n'
        '3. 赋能类（45SC01XX、45SC01XX 中带有"赋能"字样的）优先裁剪，可改为内部自学或后期采购。\n'
        '4. 不要编造目录中不存在的服务或编码。\n'
        '需要裁剪的完整编码清单：\n' + '\n'.join(catalog_lines)
    )
    try:
        obj = _call_llm_json(system_prompt, f'客户原始需求：{requirement}', cfg,
                             temperature=0.3, timeout=90)
    except Exception:
        return full_codes, 'LLM 轻量版裁剪失败，回退完整版'

    lite_codes = [str(c).strip() for c in (obj.get('lite_codes') or []) if str(c).strip()]
    lite_codes = [c for c in lite_codes if c in index]

    # 保留"必选" — 服务名或目录字段含"必选"二字
    for s in services:
        if '必选' in s.get('name', '') and s['code'] in full_codes:
            if s['code'] not in lite_codes:
                lite_codes.append(s['code'])

    if not lite_codes:
        return full_codes, '轻量版裁剪后为空，回退完整版'

    lite_summary = str(obj.get('summary', '') or '').strip()
    return lite_codes, lite_summary or '预算受限轻量版'


def _extract_json_object(content):
    """从文本中提取第一个可解析的完整 JSON 对象（字符串感知的括号配对）。

    跳过字符串值内部的 {}，避免 markdown 方案中的花括号干扰配对；
    若模型在 JSON 前输出了带花括号的解释文字，则继续向后尝试后续对象。
    """
    if not content:
        return None
    search_from = 0
    length = len(content)
    while search_from < length:
        start = content.find('{', search_from)
        if start == -1:
            return None
        depth = 0
        in_str = False
        esc = False
        for i in range(start, length):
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
                        obj = json.loads(content[start:i + 1])
                        if isinstance(obj, dict):
                            return obj
                    except Exception:
                        pass
                    break
        search_from = start + 1
    return None


def _build_quote_from_codes(codes, price_per_day):
    """根据服务编码列表，从权威目录计算报价明细与合计。"""
    service_by_code = get_quote_service_by_code()
    items = []
    for code in codes:
        svc = service_by_code.get(code)
        if not svc:
            continue
        amount = svc['days'] * price_per_day
        deliverables = svc.get('deliverables') or []
        if isinstance(deliverables, str):
            deliverables = [deliverables]
        deliverables = [str(x).strip() for x in deliverables if str(x).strip()]
        items.append({
            'code': svc['code'],
            'name': svc['name'],
            'days': svc['days'],
            'price_per_day': price_per_day,
            'amount': amount,
            'implementation': str(svc.get('scope') or '').strip()
                              or f"完成{svc['name']}相关的实施工作。",
            'deliverables': deliverables or [f"{svc['name']}交付记录"],
        })
    total_days = sum(it['days'] for it in items)
    total_amount = sum(it['amount'] for it in items)
    return items, total_days, total_amount


def _cn_upper_amount(num):
    """将金额转为人民币大写（分后截断）。"""
    units = ['', '拾', '佰', '仟', '万', '拾', '佰', '仟', '亿', '拾', '佰', '仟', '万亿', '拾', '佰', '仟']
    nums = '零壹贰叁肆伍陆柒捌玖'
    num = int(round(num))
    if num == 0:
        return '零元整'
    result = ''
    # 处理亿/万
    yi = num // 100000000
    wan = (num % 100000000) // 10000
    ge = num % 10000
    parts = []
    for i, val in enumerate([yi, wan, ge]):
        if val:
            s = _cn_four_digits(val, nums)
            if i == 0:
                s += '亿'
            elif i == 1:
                s += '万'
            parts.append(s)
    return ''.join(parts) + '元整'


def _cn_four_digits(val, nums):
    """把 0-9999 转成中文数字（不含单位后缀）。"""
    units = ['', '拾', '佰', '仟']
    if val == 0:
        return '零'
    s = ''
    zero = False
    pos = 3
    while pos >= 0:
        d = (val // (10 ** pos)) % 10
        if d == 0:
            zero = True
        else:
            if zero and s:
                s += '零'
            zero = False
            s += nums[d] + units[pos]
        pos -= 1
    return s


@api_quote_bp.route('/admin/api/quote/config', methods=['GET', 'POST'])
def api_quote_config():
    """读取/保存报价器 LLM 配置。"""
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        cfg = load_quote_config()
        if 'llm' in data and isinstance(data['llm'], dict):
            cfg['llm'].update({k: v for k, v in data['llm'].items() if v is not None})
        if 'price_per_day' in data:
            try:
                cfg['price_per_day'] = int(data['price_per_day'])
            except (TypeError, ValueError):
                pass
        if 'enabled' in data:
            cfg['enabled'] = bool(data['enabled'])
        save_quote_config(cfg)
        return jsonify(_mask_api_key(cfg))
    cfg = load_quote_config()
    return jsonify(_mask_api_key(cfg))


def _mask_api_key(cfg):
    """对返回给前端的配置掩码 api_key，避免明文凭据泄露（前端不使用该字段）。"""
    if isinstance(cfg, dict):
        llm = cfg.get('llm')
        if isinstance(llm, dict) and llm.get('api_key'):
            llm['api_key'] = '***'
    return cfg


@api_quote_bp.route('/admin/api/quote/catalog')
def api_quote_catalog():
    """返回服务目录（供前端展示/勾选，金额以后端计算为准）。"""
    cfg = load_quote_config()
    return jsonify({
        'services': load_quote_services(),
        'price_per_day': cfg.get('price_per_day', 6000),
        'categories': QUOTE_CATEGORIES,
    })


# ============ 使能服务目录管理（后台）============
def _save_quote_services(services):
    save_json(QUOTE_SERVICES_FILE, services)


@api_quote_bp.route('/admin/api/quote/services')
def api_quote_services_list():
    """后台：获取使能服务目录列表。"""
    return jsonify({
        'services': load_quote_services(),
        'categories': QUOTE_CATEGORIES,
    })


@api_quote_bp.route('/admin/api/quote/services', methods=['POST'])
def api_quote_services_create():
    """后台：新增使能服务。"""
    data = request.get_json(silent=True) or {}
    code = (data.get('code') or '').strip()
    name = (data.get('name') or '').strip()
    if not code or not name:
        return jsonify({'error': '服务编码与服务名不能为空'}), 400
    try:
        days = int(data.get('days', 1))
    except (TypeError, ValueError):
        days = 1
    category = int(data.get('category', 1) or 1)
    services = load_quote_services()
    if any(s['code'] == code for s in services):
        return jsonify({'error': f'服务编码 {code} 已存在'}), 409
    service = {'code': code, 'name': name, 'days': days, 'category': category}
    services.append(service)
    _save_quote_services(services)
    return jsonify({'success': True, 'service': service})


@api_quote_bp.route('/admin/api/quote/services/<code>', methods=['GET', 'PUT'])
def api_quote_services_update(code):
    """后台：读取/修改使能服务。"""
    if request.method == 'GET':
        services = load_quote_services()
        for s in services:
            if s.get('code') == code:
                return jsonify({'service': s, 'categories': QUOTE_CATEGORIES})
        return jsonify({'error': f'未找到服务 {code}'}), 404
    data = request.get_json(silent=True) or {}
    services = load_quote_services()
    for s in services:
        if s['code'] == code:
            if 'name' in data and data['name'] is not None:
                s['name'] = str(data['name']).strip()
            if 'days' in data:
                try:
                    s['days'] = int(data['days'])
                except (TypeError, ValueError):
                    pass
            if 'category' in data:
                try:
                    s['category'] = int(data['category'])
                except (TypeError, ValueError):
                    pass
            _save_quote_services(services)
            return jsonify({'success': True, 'service': s})
    return jsonify({'error': f'未找到服务 {code}'}), 404


@api_quote_bp.route('/admin/api/quote/services/<code>', methods=['DELETE'])
def api_quote_services_delete(code):
    """后台：删除使能服务。"""
    services = load_quote_services()
    new_services = [s for s in services if s['code'] != code]
    if len(new_services) == len(services):
        return jsonify({'error': f'未找到服务 {code}'}), 404
    _save_quote_services(new_services)
    return jsonify({'success': True})


@api_quote_bp.route('/admin/api/quote/services/export')
def api_quote_services_export():
    """导出使能服务目录为 CSV 格式（表格形式，可直接用 Excel 打开编辑）。"""
    services = load_quote_services()
    cat_map = {c['id']: c['name'] for c in QUOTE_CATEGORIES}

    import io
    import csv
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['服务编码', '服务名称', '人天', '类别'])
    for s in services:
        writer.writerow([
            s.get('code', ''),
            s.get('name', ''),
            s.get('days', 1),
            cat_map.get(s.get('category'), str(s.get('category', '')))
        ])
    csv_content = output.getvalue()

    return Response(
        csv_content,
        mimetype='text/csv; charset=utf-8-sig',
        headers={'Content-Disposition': 'attachment; filename=quote_services.csv'}
    )


@api_quote_bp.route('/admin/api/quote/services/import', methods=['POST'])
def api_quote_services_import():
    """导入使能服务目录（CSV 格式，覆盖当前数据）。"""
    file = request.files.get('file')
    if not file:
        return jsonify({'error': '请上传 CSV 文件'}), 400

    import io
    import csv
    cat_name_map = {c['name']: c['id'] for c in QUOTE_CATEGORIES}

    try:
        content = file.read().decode('utf-8-sig')
        reader = csv.DictReader(io.StringIO(content))
        services = []
        row_num = 0
        for row in reader:
            row_num += 1
            code = (row.get('服务编码') or '').strip()
            name = (row.get('服务名称') or '').strip()
            if not code or not name:
                return jsonify({'error': f'第 {row_num + 1} 行缺少服务编码或服务名称'}), 400
            try:
                days = int(row.get('人天', 1))
            except (ValueError, TypeError):
                days = 1
            cat_name = (row.get('类别') or '').strip()
            category = cat_name_map.get(cat_name, 1)
            services.append({
                'code': code,
                'name': name,
                'days': days,
                'category': category,
            })
        if not services:
            return jsonify({'error': 'CSV 文件为空或格式不正确'}), 400
        _save_quote_services(services)
        return jsonify({'success': True, 'count': len(services)})
    except Exception as e:
        return jsonify({'error': f'CSV 解析失败: {str(e)}'}), 400


@api_quote_bp.route('/admin/api/quote/generate', methods=['POST'])
def api_quote_generate():
    """根据客户需求调用 LLM 推荐服务项，并计算报价。"""
    from admin.api_performance_bp import _polish_quote_output
    data = request.get_json(silent=True) or {}
    requirement = (data.get('requirement') or '').strip()
    if not requirement:
        return jsonify({'error': '客户需求不能为空'}), 400

    cfg = load_quote_config()
    if not cfg.get('enabled', True):
        return jsonify({'error': '报价器已停用'}), 400

    try:
        result = _call_llm_for_quote(requirement, cfg)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': f'调用大模型失败: {e}'}), 502

    codes = [str(c).strip() for c in (result.get('codes') or []) if str(c).strip()]
    codes = list(dict.fromkeys(codes))
    required_codes, _scale_reason = _scale_required_codes(requirement)
    service_names = {s['code']: s['name'] for s in load_quote_services()}
    auto_added = [c for c in required_codes if c not in codes and c in service_names]
    if auto_added:
        codes = list(dict.fromkeys(codes + auto_added))
    scale_note = ''
    if auto_added:
        scale_note = '已按规模规则补充：' + '、'.join(
            '%s %s' % (c, service_names[c]) for c in auto_added)
    items, total_days, total_amount = _build_quote_from_codes(codes, cfg.get('price_per_day', 6000))
    if not items:
        return jsonify({'error': 'LLM 未能匹配到合适的服务项，请调整需求描述后重试'}), 422

    # 方案选型模型检索（按 适配清单→MindIE→训练→小模型 优先级）
    model_name = (result.get('model') or '').strip()
    model_found = _find_model(model_name) if model_name else None

    # 明细定稿后再润色总结性话语，校验不过则回退原文
    summary, plan, polish = _polish_quote_output(
        cfg, data.get('customer', ''), requirement, items, total_days, total_amount,
        result.get('plan', ''), result.get('summary', ''))

    # 轻量版：在完整版编码基础上裁剪（预算不足场景）
    lite_codes, lite_note = _call_llm_for_quote_lite(requirement, codes, cfg)
    lite_items, lite_days, lite_amount = _build_quote_from_codes(
        lite_codes, cfg.get('price_per_day', 6000))

    return jsonify({
        'plan': plan,
        'summary': summary,
        'polish': polish,
        'lite_note': lite_note,
        'auto_added': auto_added,
        'scale_note': scale_note,
        'model': {
            'name': model_name,
            'matched': (model_found or {}).get('matched', ''),
            'source': (model_found or {}).get('source', ''),
            'found': bool(model_found),
            'info': (model_found or {}).get('model') or None,
        } if model_name else None,
        'items': items,
        'total_days': total_days,
        'total_amount': total_amount,
        'total_amount_cn': _cn_upper_amount(total_amount),
        'lite_items': lite_items,
        'lite_days': lite_days,
        'lite_amount': lite_amount,
        'lite_amount_cn': _cn_upper_amount(lite_amount) if lite_amount > 0 else '',
        'price_per_day': cfg.get('price_per_day', 6000),
    })


@api_quote_bp.route('/admin/api/quote/history', methods=['GET', 'POST'])
def api_quote_history():
    """读取/保存历史报价。"""
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        if not data.get('requirement'):
            return jsonify({'error': '缺少需求信息'}), 400
        history = load_quote_history()
        record = {
            'id': f"Q{datetime.now().strftime('%Y%m%d%H%M%S')}",
            'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'customer': data.get('customer', ''),
            'requirement': data.get('requirement', ''),
            'plan': data.get('plan', ''),
            'summary': data.get('summary', ''),
            'items': data.get('items', []),
            'total_days': data.get('total_days', 0),
            'total_amount': data.get('total_amount', 0),
            'total_amount_cn': data.get('total_amount_cn', ''),
            'price_per_day': data.get('price_per_day', 6000),
        }
        history.insert(0, record)
        # 最多保留 200 条
        save_json(QUOTE_HISTORY_FILE, history[:200])
        return jsonify(record)
    history = load_quote_history()
    # 后端分页 + 搜索，避免每次全量拉取后本地过滤
    search = (request.args.get('search') or '').strip().lower()
    if search:
        history = [h for h in history
                   if search in (h.get('customer') or '').lower()
                   or search in (h.get('requirement') or '').lower()]
    total = len(history)
    page = _parse_int(request, 'page', 1, 1)
    page_size = _parse_int(request, 'page_size', 50, 1, 500)
    start = (page - 1) * page_size
    items = history[start:start + page_size]
    return jsonify({'items': items, 'total': total, 'page': page, 'page_size': page_size,
                    'total_pages': max(1, -(-total // page_size))})


@api_quote_bp.route('/admin/api/quote/history/batch-delete', methods=['POST'])
def api_quote_history_batch_delete():
    """批量删除历史报价。"""
    data = request.get_json(silent=True) or {}
    ids = data.get('ids') or []
    if not isinstance(ids, list) or not ids:
        return jsonify({'error': '缺少要删除的报价单 ID'}), 400
    id_set = set(str(i) for i in ids)
    history = load_quote_history()
    remaining = [h for h in history if h.get('id') not in id_set]
    deleted = len(history) - len(remaining)
    save_json(QUOTE_HISTORY_FILE, remaining)
    return jsonify({'ok': True, 'deleted': deleted})


@api_quote_bp.route('/admin/api/quote/history/<quote_id>', methods=['GET', 'DELETE'])
def api_quote_history_delete(quote_id):
    """读取/删除一条历史报价。"""
    history = load_quote_history()
    if request.method == 'GET':
        for h in history:
            if h.get('id') == quote_id:
                return jsonify({'record': h})
        return jsonify({'error': '报价单不存在'}), 404
    history = [h for h in history if h.get('id') != quote_id]
    save_json(QUOTE_HISTORY_FILE, history)
    return jsonify({'ok': True})


# ============ 方案对象（plans.json）统一保存与分享 ============
# 把「对比机型 + 选型约束 + 业务场景 + 选定设备 + 关联报价」封装为统一方案对象，
# 对比页与报价历史共用同一 plan 结构，支持保存/列表/读取/分享。
PLANS_FILE = DATA_DIR / 'plans.json'


def load_plans():
    data = load_json(PLANS_FILE)
    return data if isinstance(data, list) else []


def _plan_public(plan):
    """去敏感内部字段，返回可分享/展示的方案视图。"""
    return {
        'id': plan.get('id'),
        'created_at': plan.get('created_at'),
        'created_by': plan.get('created_by'),
        'customer': plan.get('customer', ''),
        'scenario': plan.get('scenario', ''),
        'title': plan.get('title', ''),
        'model': plan.get('model', ''),
        'ids': plan.get('ids', []),
        'selected_devices': plan.get('selected_devices', []),
        'quote_id': plan.get('quote_id', ''),
        'quote': plan.get('quote') or None,
        'constraints': plan.get('constraints') or {},
        'summary': plan.get('summary', ''),
    }


@api_quote_bp.route('/admin/api/plans', methods=['GET', 'POST'])
def api_plans():
    """方案对象：GET 列表 / POST 保存（新建或按 id 覆盖）。"""
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        plans = load_plans()
        user = current_user() or {}
        plan_id = (data.get('id') or '').strip()
        if not plan_id:
            plan_id = f"P{datetime.now().strftime('%Y%m%d%H%M%S')}{len(plans) + 1}"
        existing = next((p for p in plans if p.get('id') == plan_id), None)
        plan = {
            'id': plan_id,
            'created_at': (existing or {}).get('created_at') or datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'updated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'created_by': (existing or {}).get('created_by') or user.get('username') or 'unknown',
            'customer': data.get('customer', ''),
            'scenario': data.get('scenario', ''),
            'title': data.get('title', ''),
            'model': data.get('model', ''),
            'ids': [str(x) for x in (data.get('ids') or []) if x],
            'selected_devices': data.get('selected_devices') or [],
            'quote_id': data.get('quote_id', ''),
            'quote': data.get('quote') or None,
            'constraints': data.get('constraints') or {},
            'summary': data.get('summary', ''),
            'share_token': (existing or {}).get('share_token') or '',
        }
        # 覆盖或新增
        if existing:
            plans = [plan if p.get('id') == plan_id else p for p in plans]
        else:
            plans.insert(0, plan)
        plans = plans[:500]
        save_json(PLANS_FILE, plans)
        return jsonify({'ok': True, 'plan': _plan_public(plan)})

    # GET 列表
    plans = load_plans()
    user = current_user() or {}
    only_mine = (request.args.get('mine') or '').strip() in ('1', 'true')
    if only_mine and user.get('username'):
        plans = [p for p in plans if p.get('created_by') == user.get('username')]
    search = (request.args.get('search') or '').strip().lower()
    if search:
        plans = [p for p in plans
                 if search in (p.get('customer') or '').lower()
                 or search in (p.get('title') or '').lower()
                 or search in (p.get('scenario') or '').lower()]
    plans = sorted(plans, key=lambda p: p.get('updated_at') or p.get('created_at') or '', reverse=True)
    return jsonify({'items': [_plan_public(p) for p in plans], 'total': len(plans)})


@api_quote_bp.route('/admin/api/plans/<plan_id>', methods=['GET', 'DELETE'])
def api_plan_detail(plan_id):
    """方案对象：GET 读取单个 / DELETE 删除。"""
    plans = load_plans()
    plan = next((p for p in plans if p.get('id') == plan_id), None)
    if not plan:
        return jsonify({'error': '方案不存在'}), 404
    if request.method == 'GET':
        return jsonify({'plan': _plan_public(plan)})
    plans = [p for p in plans if p.get('id') != plan_id]
    save_json(PLANS_FILE, plans)
    return jsonify({'ok': True})


@api_quote_bp.route('/admin/api/plans/<plan_id>/share', methods=['POST'])
def api_plan_share(plan_id):
    """生成/刷新某个方案的分享令牌（返回可分享链接）。"""
    plans = load_plans()
    plan = next((p for p in plans if p.get('id') == plan_id), None)
    if not plan:
        return jsonify({'error': '方案不存在'}), 404
    if not plan.get('share_token'):
        plan['share_token'] = os.urandom(8).hex()
        save_json(PLANS_FILE, plans)
    host = request.host if request.host else '127.0.0.1:8000'
    scheme = request.scheme or 'http'
    share_url = f"{scheme}://{host}/plan/{plan['share_token']}"
    return jsonify({'ok': True, 'share_url': share_url, 'share_token': plan['share_token']})


@api_quote_bp.route('/plan/<share_token>')
def api_plan_public(share_token):
    """公开分享页：任何人均可查看（无需登录）。返回一个只读展示页。"""
    plans = load_plans()
    plan = next((p for p in plans if p.get('share_token') == share_token), None)
    if not plan:
        return '<html><body style="font-family:sans-serif;padding:40px;text-align:center"><h2>方案不存在或已删除</h2></body></html>', 404
    pub = _plan_public(plan)
    devices = (pub.get('selected_devices') or [])
    dev_html = ''.join(
        f"<li><b>{_html_esc(d.get('name') or '')}</b>"
        f"{('（' + str(d.get('cards')) + ' 卡）') if d.get('cards') else ''}"
        f"<span style='color:#666'> · {_html_esc(d.get('id') or '')}</span></li>"
        for d in devices) or '<li>未选择设备</li>'
    ids = pub.get('ids') or []
    ids_html = f"<p>对比机型：{', '.join(_html_esc(x) for x in ids) or '—'}</p>"
    quote_html = pub.get('quote') or {}
    quote_items = ''.join(
        f"<tr><td>{_html_esc(it.get('code') or '')}</td><td>{_html_esc(it.get('name') or '')}</td>"
        f"<td style='text-align:center'>{it.get('days') or ''}</td><td style='text-align:right'>{it.get('amount') or ''}</td></tr>"
        for it in (quote_html.get('items') or []))
    quote_section = ''
    if pub.get('quote_id') or quote_items:
        quote_section = (
            '<h3>报价关联</h3>' +
            (f"<p>报价单号：{_html_esc(pub['quote_id'])}</p>" if pub.get('quote_id') else '') +
            ('<table border="1" cellpadding="6" cellspacing="0" style="border-collapse:collapse;width:100%;max-width:640px">'
             '<tr style="background:#f0f4f8"><th align="left">编码</th><th align="left">服务</th><th>人天</th><th>金额</th></tr>'
             + quote_items + '</table>')
        )
    return (
        '<html lang="zh"><head><meta charset="utf-8"><title>方案分享 · ' + _html_esc(pub.get('title') or '硬件选型方案') + '</title></head>'
        '<body style="font-family:-apple-system,Segoe UI,Microsoft YaHei,sans-serif;background:#f7f8fa;margin:0;padding:32px">'
        '<div style="max-width:720px;margin:0 auto;background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:28px">'
        '<h2 style="margin-top:0">' + _html_esc(pub.get('title') or '硬件选型方案') + '</h2>'
        '<p style="color:#666">' + _html_esc(pub.get('summary') or '') + '</p>'
        '<p><b>客户：</b>' + _html_esc(pub.get('customer') or '—') + '　<b>场景：</b>' + _html_esc(pub.get('scenario') or '—') + '</p>'
        '<p><b>模型：</b>' + _html_esc(pub.get('model') or '—') + '</p>'
        + ids_html +
        '<h3>选定设备</h3><ul>' + dev_html + '</ul>'
        + quote_section +
        '<hr style="border:none;border-top:1px solid #eee;margin:24px 0">'
        '<p style="color:#999;font-size:0.85rem">由 ' + _html_esc(pub.get('created_by') or '') + ' 生成于 ' + _html_esc(pub.get('created_at') or '') + '。'
        '数据仅供参考，请以厂商官方最新公告为准。</p>'
        '</div></body></html>'
    )


def _html_esc(s):
    amp = '&' + 'amp;'
    lt = '&' + 'lt;'
    gt = '&' + 'gt;'
    quot = '&' + 'quot;'
    apos = '&#' + '39;'
    return (str(s or '')
            .replace('&', amp)
            .replace('<', lt)
            .replace('>', gt)
            .replace('"', quot)
            .replace("'", apos))


# ============ 报价器专家模式（多角色 SwarmFlow） ============
# 异步执行 skills/ascend-presales-quote-swarm 的 workflow.py：
# 需求分析 → 方案选码 → 确定性计价 → 审核回退 → 汇总。
# 进程内任务表保存阶段与日志，前端轮询展示过程。

QUOTE_SWARM_WORKFLOW = BASE_DIR / 'skills' / 'ascend-presales-quote-swarm' / 'scripts' / 'workflow.py'
QUOTE_SWARM_PHASES = ['需求结构化', '方案与选码', '确定性计价', '审核与回退', '汇总']
QUOTE_SWARM_SYSTEM_PROMPT = (
    '你是昇腾 AI 使能服务售前专家。严格按用户指令执行；'
    '需要 JSON 时只输出 JSON，不要输出额外解释。'
)
QUOTE_SWARM_TASK_TTL = 7200      # 任务保留 2 小时
QUOTE_SWARM_LOG_LIMIT = 300

_QUOTE_SWARM_TASKS = {}
_QUOTE_SWARM_LOCK = threading.Lock()
_QUOTE_SWARM_CTX = threading.local()
_QUOTE_SWARM_WF = None


def _quote_swarm_now():
    return datetime.now().strftime('%H:%M:%S')


def _quote_swarm_task():
    """取当前线程正在执行的任务（agent/log/phase 回调共用）。"""
    task_id = getattr(_QUOTE_SWARM_CTX, 'task_id', None)
    if not task_id:
        return None
    return _QUOTE_SWARM_TASKS.get(task_id)


def _quote_swarm_log(kind, message):
    """记录一条过程日志，供前端轮询展示。"""
    task = _quote_swarm_task()
    if task is None:
        return
    with _QUOTE_SWARM_LOCK:
        task['logs'].append({
            'ts': _quote_swarm_now(),
            'phase': task.get('current_phase', ''),
            'kind': kind,
            'message': str(message)[:500],
        })
        if len(task['logs']) > QUOTE_SWARM_LOG_LIMIT:
            del task['logs'][:-QUOTE_SWARM_LOG_LIMIT]
        task['updated_at'] = _quote_swarm_now()


_QUOTE_SWARM_SUMMARY_PREFIX = 'PHASE_SUMMARY::'


def _quote_swarm_log_primitive(message):
    """SwarmFlow log() 原语只接收一个位置参数。

    workflow 用 PHASE_SUMMARY:: 前缀回传阶段小结，这里解析后挂到对应阶段卡片，
    不进入普通日志流，避免刷屏。
    """
    message = str(message)
    if message.startswith(_QUOTE_SWARM_SUMMARY_PREFIX):
        try:
            data = json.loads(message[len(_QUOTE_SWARM_SUMMARY_PREFIX):])
        except (TypeError, ValueError):
            return
        if not isinstance(data, dict):
            return
        lines = data.get('lines') or []
        detail = str(data.get('detail') or '').strip()
        task = _quote_swarm_task()
        if task is None or not isinstance(lines, list):
            return
        text_lines = [str(x) for x in lines if str(x).strip()]
        with _QUOTE_SWARM_LOCK:
            target = next((p for p in task['phases']
                           if p['title'] == data.get('phase')), None)
            if target is None:
                target = next((p for p in task['phases'] if p['status'] == 'running'), None)
            if target is not None:
                target['summary'] = text_lines
                if detail:
                    target['detail'] = detail
                task['updated_at'] = _quote_swarm_now()
        return
    _quote_swarm_log('log', message)


def _quote_swarm_phase(name):
    """阶段切换：结束上一个运行中的阶段，标记新阶段为运行中。"""
    task = _quote_swarm_task()
    if task is None:
        return
    now = _quote_swarm_now()
    with _QUOTE_SWARM_LOCK:
        for phase in task['phases']:
            if phase['status'] == 'running':
                phase['status'] = 'done'
                phase['ended_at'] = now
        for phase in task['phases']:
            if phase['title'] == name:
                phase['status'] = 'running'
                phase['started_at'] = now
        task['current_phase'] = name
        task['updated_at'] = now
    _quote_swarm_log('phase', '进入阶段：' + name)


async def _quote_swarm_agent(prompt, label=None, phase=None, schema=None):
    """SwarmFlow agent 原语的本地实现：调用已配置的 LLM。

    workflow.py 以 await agent(...) 调用，因此这里必须是协程。
    """
    from admin.api_performance_bp import _call_llm_text
    label = label or 'agent'
    _quote_swarm_log('agent', '调用角色：' + label)
    cfg = load_quote_config()
    return _call_llm_text(QUOTE_SWARM_SYSTEM_PROMPT, prompt, cfg,
                          temperature=0.2, timeout=300)


def _quote_swarm_workflow():
    """加载 workflow.py；首次加载时注入最小 swarmflow 运行时。"""
    global _QUOTE_SWARM_WF
    if _QUOTE_SWARM_WF is not None:
        return _QUOTE_SWARM_WF
    import importlib.util
    import types
    with _QUOTE_SWARM_LOCK:
        if _QUOTE_SWARM_WF is not None:
            return _QUOTE_SWARM_WF
        if 'swarmflow' not in sys.modules:
            shim = types.ModuleType('swarmflow')
            shim.agent = _quote_swarm_agent
            shim.log = _quote_swarm_log_primitive
            shim.phase = _quote_swarm_phase
            sys.modules['swarmflow'] = shim
        spec = importlib.util.spec_from_file_location(
            'quote_swarm_workflow', str(QUOTE_SWARM_WORKFLOW))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _QUOTE_SWARM_WF = module
        return module


def _quote_swarm_worker(task_id, requirement, customer):
    """后台线程：执行工作流并把阶段/日志/结果写回任务表。"""
    import asyncio
    from admin.api_performance_bp import _polish_quote_output
    task = _QUOTE_SWARM_TASKS.get(task_id)
    if task is None:
        return
    _QUOTE_SWARM_CTX.task_id = task_id
    try:
        wf = _quote_swarm_workflow()
        cfg = load_quote_config()
        result = asyncio.run(wf.run({
            'requirement': requirement,
            'customer': customer,
            'service_catalog': load_quote_services(),
            'price_per_day': cfg.get('price_per_day', 6000),
            'max_audit_rounds': 2,
        }))
        # 专家模式原本没有 summary，这里统一补一段并润色 plan（失败保留原文）
        summary, plan, polish = _polish_quote_output(
            cfg, customer, requirement, result.get('items') or [],
            result.get('total_days', 0), result.get('total_amount', 0),
            result.get('plan', ''), result.get('summary', ''))
        result['summary'] = summary
        result['plan'] = plan
        result['polish'] = polish
        # 轻量版：workflow 已产出 lite_items，如果为空则从完整版裁剪
        if not result.get('lite_items'):
            lite_codes, lite_note = _call_llm_for_quote_lite(
                requirement, result.get('codes') or [], cfg)
            result['lite_items'], result['lite_days'], result['lite_amount'] = \
                _build_quote_from_codes(lite_codes, cfg.get('price_per_day', 6000))
            result['lite_amount_cn'] = _cn_upper_amount(result['lite_amount'])
            result['lite_note'] = lite_note
        else:
            result['lite_note'] = result.get('lite_summary') or '预算受限轻量版'
        with _QUOTE_SWARM_LOCK:
            task['result'] = result
            task['status'] = result.get('status', 'complete')
            task['updated_at'] = _quote_swarm_now()
    except Exception as exc:  # noqa: BLE001
        with _QUOTE_SWARM_LOCK:
            task['status'] = 'error'
            task['error'] = str(exc)
            task['updated_at'] = _quote_swarm_now()
        _quote_swarm_log('error', '流程异常：' + str(exc))
    finally:
        now = _quote_swarm_now()
        with _QUOTE_SWARM_LOCK:
            for phase in task['phases']:
                if phase['status'] == 'running':
                    phase['status'] = 'done'
                    phase['ended_at'] = now
            task['finished'] = True
            task['updated_at'] = now
        _QUOTE_SWARM_CTX.task_id = None


@api_quote_bp.route('/admin/api/quote/swarm/start', methods=['POST'])
def api_quote_swarm_start():
    """启动专家模式报价（异步）。"""
    data = request.get_json(silent=True) or {}
    requirement = (data.get('requirement') or '').strip()
    customer = (data.get('customer') or '').strip()
    if not requirement:
        return jsonify({'error': '客户需求不能为空'}), 400

    cfg = load_quote_config()
    if not cfg.get('enabled', True):
        return jsonify({'error': '报价器已停用'}), 400
    if not QUOTE_SWARM_WORKFLOW.exists():
        return jsonify({'error': '专家模式工作流文件缺失'}), 500

    task_id = datetime.now().strftime('%Y%m%d%H%M%S') + '-' + uuid.uuid4().hex[:6]
    task = {
        'id': task_id,
        'status': 'running',
        'customer': customer,
        'requirement': requirement,
        'current_phase': '',
        'phases': [{'title': title, 'status': 'pending', 'started_at': '', 'ended_at': '',
                    'summary': [], 'detail': ''}
                   for title in QUOTE_SWARM_PHASES],
        'logs': [],
        'result': None,
        'error': None,
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'updated_at': _quote_swarm_now(),
        'finished': False,
        'started_ts': time.time(),
    }
    with _QUOTE_SWARM_LOCK:
        cutoff = time.time() - QUOTE_SWARM_TASK_TTL
        for key in [k for k, v in _QUOTE_SWARM_TASKS.items()
                    if v.get('started_ts', 0) < cutoff]:
            _QUOTE_SWARM_TASKS.pop(key, None)
        _QUOTE_SWARM_TASKS[task_id] = task

    threading.Thread(target=_quote_swarm_worker,
                     args=(task_id, requirement, customer), daemon=True).start()
    return jsonify({'task_id': task_id,
                    'phases': [p['title'] for p in task['phases']]})


@api_quote_bp.route('/admin/api/quote/swarm/status/<task_id>')
def api_quote_swarm_status(task_id):
    """查询专家模式执行进度；since 用于增量拉取日志。"""
    task = _QUOTE_SWARM_TASKS.get(task_id)
    if task is None:
        return jsonify({'error': '任务不存在或已过期'}), 404
    try:
        since = max(0, int(request.args.get('since', 0)))
    except (TypeError, ValueError):
        since = 0
    with _QUOTE_SWARM_LOCK:
        logs = task['logs'][since:]
        payload = {
            'task_id': task_id,
            'status': task['status'],
            'finished': task['finished'],
            'current_phase': task['current_phase'],
            'phases': [dict(p) for p in task['phases']],
            'logs': logs,
            'next_index': len(task['logs']),
            'elapsed': int(time.time() - task.get('started_ts', time.time())),
            'result': task['result'] if task['finished'] else None,
            'error': task['error'],
        }
    return jsonify(payload)


# ============ 需求文件解析（报价器导入） ============

SUPPORTED_REQ_EXTS = {'.txt', '.md', '.docx', '.doc', '.pdf', '.xlsx', '.xls', '.csv'}


def _extract_req_text(filepath, ext):
    """根据扩展名从需求文件中抽取纯文本，返回 (text, note)。"""
    ext = (ext or '').lower()
    if ext in ('.txt', '.md', '.csv'):
        # 文本类：兼容常见编码，优先 utf-8，回退 gbk
        for enc in ('utf-8', 'gbk', 'utf-16'):
            try:
                return filepath.read_text(encoding=enc), ''
            except (UnicodeDecodeError, UnicodeError):
                continue
        # 全部失败则用 errors=replace 兜底
        return filepath.read_text(encoding='utf-8', errors='replace'), '（部分字符无法识别，已替换）'

    if ext in ('.docx',):
        import docx
        doc = docx.Document(str(filepath))
        parts = []
        for p in doc.paragraphs:
            t = p.text.strip()
            if t:
                parts.append(t)
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    parts.append(' | '.join(cells))
        return '\n'.join(parts), ''

    if ext in ('.doc',):
        # 旧版 .doc：先尝试 antiword/textract，失败则提示无法解析
        import subprocess
        for cmd in (['antiword', str(filepath)], ['textract', str(filepath)]):
            try:
                out = subprocess.run(cmd, capture_output=True, timeout=60, text=True)
                if out.returncode == 0 and out.stdout.strip():
                    return out.stdout, ''
            except Exception:
                continue
        raise ValueError('暂不支持旧版 .doc 格式，请转换为 .docx 后重试')

    if ext in ('.pdf',):
        import pdfplumber
        parts = []
        with pdfplumber.open(str(filepath)) as pdf:
            for page in pdf.pages:
                t = page.extract_text() or ''
                if t.strip():
                    parts.append(t)
        return '\n'.join(parts), ''

    if ext in ('.xlsx', '.xls'):
        import openpyxl
        wb = openpyxl.load_workbook(str(filepath), read_only=True, data_only=True)
        parts = []
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
                if cells:
                    parts.append(' | '.join(cells))
        return '\n'.join(parts), ''

    raise ValueError(f'不支持的文件格式：{ext}')


def _summarize_requirement(raw_text, cfg):
    """用 LLM 对需求文件原文做需求摘取，提炼关键信息。

    返回 (summary_text, used_llm)。LLM 未配置或调用失败时回退返回原文。
    """
    from admin.api_performance_bp import _call_llm_json
    if not cfg.get('enabled', True):
        return raw_text, False
    system_prompt = (
        '你是昇腾AI使能服务的售前需求分析师。用户会提供一份客户需求文件的原文，'
        '你需要从中摘取与「AI使能服务报价」相关的关键需求信息，剔除无关的冗余描述。\n'
        '只输出一个 JSON 对象，不要输出任何其他文字。JSON 格式：\n'
        '{"summary": "提炼后的客户需求摘要（一段连贯中文，按重要程度排列关键点：业务场景与目标、'
        '涉及的模型名称、算力规模（如卡数/集群/并发/QPS）、部署环境（昇腾/GPU/云）、'
        '配套需求（如RAG知识库、性能调优、运维维护、训练/推理等））。"}\n'
        '要求：\n'
        '1. 只保留与模型部署、算力、服务项相关的内容，忽略营销话术、公司介绍、签字盖章等无关内容。\n'
        '2. 若原文信息不足，仅描述已明确的内容，不要编造或补充。\n'
        '3. 摘要条理清晰，不要人为截断关键信息。'
    )
    try:
        obj = _call_llm_json(system_prompt, f'需求文件原文：\n{raw_text}', cfg, temperature=0.2)
        summary = (obj or {}).get('summary') or ''
        summary = summary.strip()
        if summary:
            return summary, True
    except Exception:
        pass
    return raw_text, False


@api_quote_bp.route('/admin/api/quote/parse-requirement', methods=['POST'])
def api_quote_parse_requirement():
    """上传需求文件，解析文本后调用 LLM 提炼关键需求，供报价器一键导入。

    支持 .txt / .md / .docx / .doc / .pdf / .xlsx / .xls / .csv。
    """
    if 'file' not in request.files:
        return jsonify({'error': '未选择文件'}), 400
    up = request.files['file']
    if not up or not up.filename:
        return jsonify({'error': '未选择文件'}), 400
    ext = Path(up.filename).suffix.lower()
    if ext not in SUPPORTED_REQ_EXTS:
        return jsonify({'error': f'不支持的文件格式：{ext or "未知"}，请上传 ' + ' / '.join(sorted(SUPPORTED_REQ_EXTS))}), 400

    # 限制上传大小（10MB）
    up.stream.seek(0, 2)
    size = up.stream.tell()
    up.stream.seek(0)
    if size > 10 * 1024 * 1024:
        return jsonify({'error': '文件过大，请上传 10MB 以内的文件'}), 400

    tmp = DATA_DIR / ('_req_upload_' + up.filename)
    try:
        up.save(str(tmp))
        text, note = _extract_req_text(tmp, ext)
    except Exception as e:
        return jsonify({'error': f'文件解析失败：{e}'}), 400
    finally:
        if tmp.exists():
            tmp.unlink()

    text = (text or '').strip()
    if not text:
        return jsonify({'error': '未能从文件中提取到有效内容'}), 422

    # 不限制原文长度，完整交给模型处理
    truncated = False

    # 用 LLM 提炼关键需求；失败则回退返回原文
    cfg = load_quote_config()
    summary, used_llm = _summarize_requirement(text, cfg)
    return jsonify({
        'text': text,
        'summary': summary,
        'used_llm': used_llm,
        'filename': up.filename,
        'note': note,
        'truncated': truncated,
    })



