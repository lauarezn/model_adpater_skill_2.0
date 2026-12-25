"""需求拆解与匹配推荐（步骤1 需求分析增强）。

只读项目 data/ 下的真实数据源：
- 硬件推荐：data/global-hardware.json（筛选「华为昇腾」硬件）
- 模型匹配：data/models.json（昇腾模型适配清单）
- 性能查询：data/performance.json（昇腾推理性能基线）
- 平台匹配：内置公开权威来源目录；环境允许时可追加在线检索，否则明确降级

本模块不调用 LLM，便于单元测试，也避免与步骤1 的 LLM 解析耦合。
"""

import json
import math
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR_DEFAULT = Path(__file__).resolve().parent.parent.parent

_DATA_CACHE = {}


def _load_json(base_dir, filename):
    base = Path(base_dir or BASE_DIR_DEFAULT)
    path = base / 'data' / filename
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    key = str(path)
    cached = _DATA_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return None
    _DATA_CACHE[key] = (mtime, data)
    return data


def _as_text(value):
    if value is None:
        return ''
    return str(value).strip()


def _to_list(value, limit=8):
    if value is None:
        return []
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    elif isinstance(value, dict):
        items = [f'{k}：{v}' for k, v in value.items() if v not in (None, '')]
    else:
        return []
    out = []
    for item in items:
        text = _as_text(item)
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _norm(value):
    return re.sub(r'[\s\-_.()（）/]+', '', str(value or '').lower())


def _dedupe_substrings(items):
    """去掉被更短同类项包含的冗余拆解项（如保留 DeepSeek-R1，去掉 DeepSeek-R1模型推理）。"""
    out = []
    for i, item in enumerate(items or []):
        text = _as_text(item)
        if not text:
            continue
        redundant = False
        for j, other in enumerate(items or []):
            if i == j:
                continue
            other_text = _as_text(other)
            if len(other_text) >= 2 and len(other_text) < len(text) and other_text in text:
                redundant = True
                break
        if not redundant and text not in out:
            out.append(text)
    return out


_PLATFORM_KEEP_TOKENS = (
    '平台', '系统', '操作系统', 'os', '引擎', '云', '知识库', 'rag',
    'dify', 'ragflow', 'modelarts', 'openeuler', '欧拉', '麒麟', 'kylin',
    '统信', 'uos', 'kubernetes', 'k8s', 'docker', 'vllm', 'mindstudio',
    'cann', '鲲鹏', 'kunpeng', '百炼', '千帆', 'stack', 'hcs',
)


def _num(value):
    if value is None or value == '':
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


# ============ 需求拆解 ============

_PLATFORM_ALIASES = {
    'Dify': ('dify',),
    'RAGFlow': ('ragflow',),
    '华为云 ModelArts': ('modelarts',),
    '华为云 Stack': ('华为云stack', 'huaweicloudstack', 'hcs'),
    'openEuler': ('openeuler', '欧拉'),
    '麒麟 Kylin': ('麒麟', 'kylinos', 'kylin'),
    '统信 UOS': ('统信', 'uniontech', 'uos'),
    'Kubernetes': ('kubernetes', 'k8s'),
    'Docker': ('docker',),
    'vLLM': ('vllm',),
    'MindStudio': ('mindstudio',),
    'CANN': ('cann',),
    '鲲鹏平台': ('鲲鹏', 'kunpeng'),
    '阿里云百炼': ('百炼', 'modelstudio'),
    '百度千帆': ('千帆', 'qianfan'),
}

_PLATFORM_GENERIC = (
    '知识库平台', 'RAG平台', '大模型平台', '私有化平台', '信创平台',
    '云平台', '推理平台', '部署平台', 'AI平台',
)

_SCENARIO_ALIASES = (
    ('多轮客服', ('多轮客服', '智能客服', '客服机器人', '客服', '客户服务', '客户支持',
                  '呼叫中心', '工单')),
    ('知识库/RAG', ('知识库', 'rag', '检索增强', '知识检索', '文献检索', '科研检索',
                    '资料检索', '资料查询', '检索', '知识管理', '知识问答', '文档检索',
                    '向量库')),
    ('代码辅助', ('代码辅助', '代码生成', '编程', 'code', '研发助手', '编码助手')),
    ('文档处理', ('文档处理', '文档解析', '文档问答', '长文档', '文档审核', '合同审核',
                  '票据', '报告解析', '合同', '审核', '报告生成', '文档抽取')),
    ('多模态', ('多模态', '视觉', '图像', '图片', '视频', 'ocr', '影像')),
    ('语音', ('语音', 'asr', 'tts', '音频', '语音识别', '语音合成', '语音交互')),
    ('翻译', ('翻译',)),
    ('推理', ('深度推理', '复杂推理', '数学', '辅助决策', '逻辑推理', '分析决策')),
    ('内容生成', ('内容生成', '文案', '写作', '营销文案', '内容创作')),
    ('医疗健康', ('医疗', '医院', '诊疗', '临床', '病历', '导诊', '医学', '科室', '健康')),
    ('行业助手', ('行业助手', '金融风控', '风控', '行业问答', '金融', '银行', '保险',
                  '证券', '政务', '税务', '制造', '能源', '电力', '交通', '物流', '零售',
                  '招聘', '办公', '协同')),
    ('智能问答', ('智能问答', '问答', '对话', 'chatbot', '智能助手', '知识助手')),
)

_BUSINESS_KEYWORDS = (
    'qps', '并发', '时延', '延迟', '吞吐', '首token', 'ttft', 'tpot',
    '准确率', '合规', '私有化', '数据不出域', '高可用', '信创', '国产化',
    '安全', '等保', '可观测', '监控', '多租户',
)

_PERF_PATTERNS = {
    'qps': (r'(?:qps|每秒查询|每秒请求)[^\d]{0,8}(\d+(?:\.\d+)?)',),
    'concurrency': (r'(?:并发(?:数|量)?|连接数)[^\d]{0,8}(\d+)',),
    'input_len': (r'(?:输入(?:长度|token)?|in_len)[^\d]{0,8}(\d+)',),
    'output_len': (r'(?:输出(?:长度|token)?|out_len)[^\d]{0,8}(\d+)',),
    'ttft_ms': (r'(?:ttft|首token时延|首字时延)[^\d]{0,8}(\d+(?:\.\d+)?)\s*(ms|毫秒)?',),
    'throughput': (r'(?:吞吐(?:量)?|tps)[^\d]{0,8}(\d+(?:\.\d+)?)',),
}


_PROJECT_LABEL_RE = re.compile(
    r'(?:项目名称|项目名|工程名称|项目)\s*[：:]\s*([^\n\r；;，,。]+)')
_CUSTOMER_LABEL_RE = re.compile(
    r'(?:客户名称|客户名|客户单位|客户简称|客户|用户|甲方)\s*[：:]\s*([^\n\r；;，,。]+)')
_GENERIC_CUSTOMERS = {
    '客户', '用户', '甲方', '该项目', '本项目', '目标客户', '政企客户',
    '企业客户', '行业客户', '某客户', '客户方',
}


def _clean_label_value(value):
    s = _as_text(value).strip('“”"\' ')
    return s[:60].strip()


def _valid_project_name(value):
    s = _clean_label_value(value)
    if not s or s.lower() in ('null', 'none', '待确认', '未知'):
        return ''
    if any(x in s for x in ('需要', '希望', '计划')) or s.startswith(('客户', '该项目', '本项目')):
        return ''
    if any(x in s for x in ('服务方案', '解决方案', '实施方案', '使能服务',
                            'POC', 'poc', '验证项目', '测试项目', '试点项目')):
        return ''
    if s in ('项目', '大模型项目', 'AI项目', '人工智能项目', '智能化项目'):
        return ''
    return s


def _valid_customer_name(value):
    s = _clean_label_value(value)
    if not s or s.lower() in ('null', 'none', '待确认', '未知'):
        return ''
    if s in _GENERIC_CUSTOMERS:
        return ''
    if '项目名称' in s or '方案' in s or '需要' in s:
        return ''
    return s


def _extract_project_name(raw, raw_project, raw_req, text):
    # 1) 文本中的显式标签优先级最高，避免 LLM 改写或错位
    m = _PROJECT_LABEL_RE.search(text or '')
    if m:
        s = _valid_project_name(m.group(1))
        if s:
            return s
    # 2) LLM 返回的项目字段（兼容 project 为字符串以及顶层 project_name）
    project_value = raw.get('project')
    values = [
        project_value if isinstance(project_value, str) else None,
        raw.get('project_name'),
        raw_project.get('name'), raw_project.get('project_name'),
        raw_req.get('project_name'), raw_req.get('project'),
    ]
    for value in values:
        s = _valid_project_name(value)
        if s:
            return s
    # 3) 文本兜底：仅匹配明确的「XX项目」，排除 POC/验证/测试等临时事项
    for mm in re.finditer(
            r'([\u4e00-\u9fa5A-Za-z0-9（）()·\-]{2,30}项目)', text or ''):
        cand = mm.group(1)
        if any(x in cand for x in ('POC', 'poc', '验证项目', '测试项目', '试点项目')):
            continue
        s = _valid_project_name(cand)
        if s:
            return s
    return ''


def _extract_customer_name(raw, raw_project, raw_req, text):
    # 1) 显式标签优先
    m = _CUSTOMER_LABEL_RE.search(text or '')
    if m:
        s = _valid_customer_name(m.group(1))
        if s:
            return s
    # 2) LLM 返回的客户字段（兼容顶层 customer_name/customer）
    values = [
        raw.get('customer_name'), raw.get('customer'),
        raw_project.get('customer_name'), raw_project.get('customer'),
        raw_req.get('customer_name'), raw_req.get('customer'),
    ]
    customer = ''
    for value in values:
        s = _valid_customer_name(value)
        if s:
            customer = s
            break
    # 若 LLM 把「百信客户」缩成「百信」，按原文补回“客户/用户”称谓，避免截断
    if customer and not m:
        for suffix in ('客户', '用户'):
            if (customer + suffix) in (text or ''):
                customer = customer + suffix
                break
    if customer:
        return customer
    # 3) 文本兜底
    m = re.search(
        r'([\u4e00-\u9fa5A-Za-z0-9（）()·\-]{2,20}'
        r'(?:大数据局|管理局|委员会|中心|客户|公司|集团|银行|医院|大学|学院|政府|局|厅))',
        text or '')
    if not m:
        return ''
    cand = re.sub(r'^(?:面向|为|给|服务于|针对)', '', m.group(1))
    return _valid_customer_name(cand)


def _detect_platforms(text):
    lower = (text or '').lower()
    found = []
    for name, keywords in _PLATFORM_ALIASES.items():
        if any(k.lower() in lower for k in keywords):
            found.append(name)
    for phrase in _PLATFORM_GENERIC:
        if phrase.lower() in lower and phrase not in found:
            found.append(phrase)
    return found


def _detect_scenarios(text):
    text = text or ''
    lower = text.lower()
    found = []
    for scene, keywords in _SCENARIO_ALIASES:
        hit = None
        for k in keywords:
            if k.lower() in lower:
                hit = k
                break
        if not hit:
            continue
        # 展示名优先使用需求原文中的命中词（如 智能客服 / RAG 知识库），保留原文大小写
        m = re.search(re.escape(hit), text, re.I)
        label = m.group(0) if m else hit
        if label not in found:
            found.append(label)
    return found


def _extract_explicit_scenarios(text):
    """从需求原文中提取显式描述的业务场景（如“业务场景：智能客服、RAG”）。"""
    t = _as_text(text)
    if not t:
        return []

    def _clean(p):
        p = str(p or '').strip(' “”"\'：:')
        p = re.sub(r'(等|的场景|场景|方面|方向)$', '', p).strip()
        if not p or len(p) > 30 or len(p) < 2:
            return ''
        if re.search(r'(deepseek|qwen|glm|llama|mistral|model|flash|pro\b|模型|部署|昇腾|'
                     r'ascend|gpu|npu|硬件|服务器|算力|显卡)', p, re.I):
            return ''
        if p in ('AI', '大模型', '人工智能', '智能化', '模型部署', '方案'):
            return ''
        return p

    out = []
    patterns = (
        r'(?:业务场景|应用场景|使用场景|目标场景|场景要求|场景)\s*(?:为|是|包括|包含|有|：|:)\s*([^\n。；;]+)',
        r'(?:用于|面向|应用于|服务于|聚焦于?)\s*([^，。；;\n]{2,30}?)(?:场景|业务|领域|行业|应用)',
        r'(?:用于|面向|应用于|服务于|聚焦于?)\s*([^，。；;\n]{2,30})',
    )
    for pat in patterns:
        for m in re.finditer(pat, t):
            chunk = m.group(1).strip()
            is_labeled = bool(re.search(r'[：:]\s*', m.group(0)))
            parts = re.split(r'[、,，/]|和|及|与', chunk) if is_labeled else [chunk]
            for part in parts:
                p = _clean(part)
                if not p:
                    continue
                if p not in out:
                    out.append(p)
                if len(out) >= 6:
                    return out
    return out


def _detect_business(text):
    out = []
    for part in re.split(r'[。；;!！\n]', text or ''):
        s = part.strip()
        if not s:
            continue
        if any(k.lower() in s.lower() for k in _BUSINESS_KEYWORDS):
            out.append(s[:80])
        if len(out) >= 5:
            break
    return out


def _extract_performance(raw_perf, *texts):
    perf = {}
    if isinstance(raw_perf, dict):
        for key in ('qps', 'concurrency', 'input_len', 'output_len',
                    'ttft_ms', 'throughput'):
            val = _num(raw_perf.get(key))
            if val is not None:
                perf[key] = val
            elif key in raw_perf and isinstance(raw_perf.get(key), str):
                perf[key] = raw_perf.get(key).strip()
    joined = ' '.join(t for t in texts if t)
    for key, patterns in _PERF_PATTERNS.items():
        if key in perf:
            continue
        for pattern in patterns:
            m = re.search(pattern, joined, re.I)
            if m:
                val = _num(m.group(1))
                if val is not None:
                    if key == 'ttft_ms' and len(m.groups()) > 1 and \
                            (m.group(2) or '').lower() in ('s', '秒'):
                        val *= 1000
                    perf[key] = val
                break
    return perf


def normalize_requirements(raw, card, requirement_text):
    """把 LLM 输出归一为结构化需求拆解；LLM 缺失时用规则兜底。"""
    raw = raw if isinstance(raw, dict) else {}
    card = card if isinstance(card, dict) else {}
    raw_project = raw.get('project') if isinstance(raw.get('project'), dict) else {}
    raw_req = raw.get('requirements') if isinstance(raw.get('requirements'), dict) else {}
    if not raw_req:
        raw_req = raw.get('decomposition') if isinstance(raw.get('decomposition'), dict) else {}

    project_name = _extract_project_name(raw, raw_project, raw_req, requirement_text)
    customer_name = _extract_customer_name(raw, raw_project, raw_req, requirement_text)

    legacy_hw = card.get('hardware') if isinstance(card.get('hardware'), dict) else {}
    hw_reqs = _to_list(raw_req.get('hardware') or raw_req.get('hardware_requirements')
                       or raw.get('hardware_requirements'), 6)
    if not hw_reqs:
        npu = _as_text(legacy_hw.get('npu'))
        cluster = _as_text(legacy_hw.get('cluster_size'))
        if npu:
            hw_reqs.append(npu + (f' × {cluster}' if cluster else ''))
        elif cluster:
            hw_reqs.append(f'{cluster}卡集群')

    model_reqs = _to_list(raw_req.get('model') or raw_req.get('model_requirements')
                          or raw.get('model_requirements'), 6)
    model_name = _as_text(card.get('model_name'))
    if model_name and model_name not in model_reqs:
        model_reqs.insert(0, model_name)
    model_reqs = _dedupe_substrings(model_reqs)

    platform_reqs = _to_list(raw_req.get('platform') or raw_req.get('platform_requirements')
                             or raw.get('platform_requirements'), 6)
    platform_reqs = [x for x in platform_reqs
                     if any(tok in x.lower() for tok in _PLATFORM_KEEP_TOKENS)]
    platform_reqs = _dedupe_substrings(platform_reqs)
    if not platform_reqs:
        platform_reqs = _detect_platforms(requirement_text)
    if not platform_reqs and '平台' in (requirement_text or ''):
        m_platform = re.search(r'([\u4e00-\u9fa5A-Za-z0-9]{1,12}平台)', requirement_text)
        if m_platform:
            platform_reqs = [m_platform.group(1)]

    business_reqs = _to_list(raw_req.get('business') or raw_req.get('business_requirements')
                             or raw.get('business_requirements'), 6)
    if not business_reqs:
        business_reqs = _detect_business(requirement_text)
        if not business_reqs:
            business_reqs = _to_list(card.get('key_points'), 5)

    scenario_sources = [
        requirement_text,
        ' '.join(scenario_reqs_hint for scenario_reqs_hint in _to_list(card.get('key_points'), 5)),
        _as_text(card.get('summary')),
        _as_text(card.get('summary_detail')),
        ' '.join(business_reqs),
    ]
    scenario_text = '\n'.join(t for t in scenario_sources if t)
    scenario_reqs = _to_list(raw_req.get('scenario') or raw_req.get('scenario_requirements')
                             or raw.get('scenario_requirements'), 6)
    if not scenario_reqs:
        scenario_reqs = _extract_explicit_scenarios(scenario_text)
    if not scenario_reqs:
        for text_part in scenario_sources:
            for scene in _detect_scenarios(text_part):
                if scene not in scenario_reqs:
                    scenario_reqs.append(scene)
    if not scenario_reqs:
        industry = _as_text(card.get('industry'))
        if industry and industry not in ('待确认', '其他', '未知'):
            scenario_reqs = [industry + '业务']

    raw_perf = raw_req.get('performance') or raw.get('performance_requirements') or {}
    perf_texts = [requirement_text, ' '.join(business_reqs), ' '.join(scenario_reqs)]
    performance = _extract_performance(raw_perf, *perf_texts)
    performance = {k: v for k, v in performance.items() if v not in (None, '')}

    delivery = _as_text(raw_req.get('delivery') or raw_req.get('delivery_requirement')
                        or card.get('time_window'))
    other = _to_list(raw_req.get('other') or raw.get('other_requirements'), 6)

    # 项目名未明确时，基于客户主体 + 核心场景做可追溯的兜底命名，避免显示为空
    if not project_name:
        base_customer = re.sub(r'(?:客户|用户)$', '', customer_name).strip()
        scene_labels = [s for s in scenario_reqs if s][:2]
        if base_customer and scene_labels:
            project_name = f"{base_customer}{'与'.join(scene_labels)}项目"
        elif base_customer:
            project_name = f'{base_customer}AI使能项目'
        elif scene_labels:
            project_name = f"{'与'.join(scene_labels)}项目"
        project_name = project_name[:30]

    requirements = {
        'project_name': project_name,
        'customer_name': customer_name,
        'hardware': hw_reqs,
        'model': model_reqs,
        'platform': platform_reqs,
        'business': business_reqs,
        'scenario': scenario_reqs,
        'performance': performance,
        'delivery': delivery,
    }
    if other:
        requirements['other'] = other
    return requirements


# ============ 硬件匹配（全球AI硬件 → 昇腾硬件） ============

_HARDWARE_KEYWORDS = (
    '昇腾', 'ascend', 'atlas', 'npu', '910a', '910b', '910c', '910d',
    '950dt', '950pr', '310p', '310b', '加速卡', '推理卡', '服务器',
    '超节点', '集群', '算力', '显存', '卡',
)


def _is_ascend_hardware(item):
    text = ' '.join(str(item.get(k) or '') for k in
                    ('vendor', 'name', 'config', 'category')).lower()
    return ('昇腾' in text or 'ascend' in text or 'atlas' in text)


def _ascend_chip_family(text):
    lower = (text or '').lower()
    for chip in ('950dt', '950pr', '910c', '910b4', '910b3', '910b2',
                 '910b', '910a', '310p', '310b'):
        if chip in lower:
            return chip
    if 'a3' in lower or '800i a3' in lower or '800t a3' in lower:
        return '910c'
    if 'a2' in lower or '800i a2' in lower or '800t a2' in lower:
        return '910b'
    if '300i duo' in lower or '300v' in lower or '300i pro' in lower:
        return '310p'
    return ''


def _hardware_requested(requirements, card, requirement_text):
    hw_list = requirements.get('hardware') or []
    if hw_list:
        return True
    legacy = card.get('hardware') if isinstance(card.get('hardware'), dict) else {}
    if legacy.get('npu') or legacy.get('cluster_size'):
        return True
    lower = (requirement_text or '').lower()
    return any(k in lower for k in _HARDWARE_KEYWORDS)


def _hardware_spec(item):
    mem_gb = _as_text(item.get('memoryGB'))
    mem_type = _as_text(item.get('memoryType'))
    memory = (mem_gb + 'GB' if mem_gb else '') + (f' {mem_type}' if mem_type else '')
    return memory.strip()


def match_hardware(requirements, card, requirement_text, base_dir,
                   model_candidates=None, perf_items=None):
    global_hw = _load_json(base_dir, 'global-hardware.json') or []
    ascend = [h for h in global_hw if isinstance(h, dict) and _is_ascend_hardware(h)]
    requested = _hardware_requested(requirements, card, requirement_text)
    result = {
        'status': 'not_requested' if not requested else 'matched',
        'requested': requested,
        'source': 'data/global-hardware.json（筛选华为昇腾硬件）',
        'requirement': requirements.get('hardware') or [],
        'candidates': [],
        'note': '',
    }
    if not requested:
        result['note'] = '需求未明确提及硬件要求，未触发硬件推荐'
        return result
    if not ascend:
        result['status'] = 'no_data'
        result['note'] = '全球AI硬件库中未加载到昇腾硬件数据'
        return result

    hw_text = ' '.join((requirements.get('hardware') or []) + [
        _as_text((card.get('hardware') or {}).get('npu')),
        _as_text((card.get('hardware') or {}).get('cluster_size')),
        requirement_text or '',
    ])
    lower = hw_text.lower()
    target_chip = _ascend_chip_family(hw_text)

    mem_req = None
    m = re.search(r'(\d{2,4})\s*g(?:b)?', lower)
    if m:
        val = int(m.group(1))
        if 8 <= val <= 1024:
            mem_req = val

    prefer_card = any(k in lower for k in ('加速卡', '推理卡', '边缘', '模组', '插卡'))
    prefer_server = any(k in lower for k in ('服务器', '超节点', '集群', '训练'))
    training = any(k in lower for k in ('训练', '微调', '预训练'))

    rec_hw_text = ''
    if model_candidates:
        rec_hw_text = ' '.join(_as_text(c.get('recommended_hardware'))
                               for c in model_candidates if isinstance(c, dict))
    perf_hw_text = ''
    for rec in perf_items or []:
        if isinstance(rec, dict):
            perf_hw_text += ' ' + _as_text(rec.get('hardware')) + ' ' + _as_text(rec.get('product'))

    explicit_name = ''
    hw_norm_text = _norm(hw_text)
    for h in ascend:
        name = _as_text(h.get('name'))
        if not name:
            continue
        if name.lower() in lower or _norm(name) in hw_norm_text:
            explicit_name = name
            break

    scored = []
    for h in ascend:
        name = _as_text(h.get('name'))
        category = _as_text(h.get('category'))
        config = _as_text(h.get('config'))
        id_text = (name + ' ' + config + ' ' + category).lower()
        score, reasons = 0, []

        if explicit_name and name == explicit_name:
            score += 80
            reasons.append('需求明确指定该机型')
        if target_chip:
            if target_chip in id_text:
                score += 60
                reasons.append(f'芯片/型号匹配：{target_chip.upper()}')
            elif target_chip.startswith('910b') and re.search(r'910b[234]?', id_text):
                score += 45
                reasons.append('芯片系列匹配：Ascend 910B')
            elif target_chip == '910c' and '910c' in id_text:
                score += 60
                reasons.append('芯片/型号匹配：Ascend 910C')
            else:
                score -= 12

        if prefer_card:
            if '加速卡' in category or '模组' in category:
                score += 25
                reasons.append('形态匹配：加速卡/模组')
            elif '服务器' in category:
                score += 5
        if prefer_server:
            if '服务器' in category or '超节点' in category:
                score += 25
                reasons.append('形态匹配：服务器/超节点')
            elif '加速卡' in category:
                score += 5

        mem_val = _num(re.search(r'\d+', _as_text(h.get('memoryGB')) or '').group(0)) \
            if re.search(r'\d+', _as_text(h.get('memoryGB')) or '') else None
        if mem_req and mem_val is not None:
            if mem_val >= mem_req:
                score += 25
                reasons.append(f'单卡显存 {int(mem_val)}GB 满足 ≥{mem_req}GB 要求')
            elif mem_val >= mem_req * 0.75:
                score += 8
                reasons.append(f'单卡显存 {int(mem_val)}GB 接近 {mem_req}GB 要求')
            else:
                score -= 8

        if model_candidates and rec_hw_text:
            rec_lower = rec_hw_text.lower()
            if name.lower() in rec_lower or (config and config.lower() in rec_lower):
                score += 30
                reasons.append('与适配清单推荐硬件一致')
            elif target_chip and target_chip in rec_lower:
                score += 15
                reasons.append('与模型适配清单推荐芯片系列一致')

        if perf_hw_text:
            perf_lower = perf_hw_text.lower()
            if name.lower() in perf_lower or (target_chip and target_chip in perf_lower) \
                    or any(tok in perf_lower and tok in id_text
                           for tok in ('800i a2', '800i a3', '800t a2', '800t a3', '300i', '300v')):
                score += 20
                reasons.append('性能数据库存在同系列硬件基线')

        if training:
            fp16 = _num(h.get('fp16'))
            if fp16 and fp16 >= 500:
                score += 10
                reasons.append('高算力适合训练/大模型场景')
        else:
            if '加速卡' in category or '服务器' in category:
                score += 5

        if score <= 0 and target_chip:
            continue

        scored.append({
            'id': h.get('id') or '',
            'name': name,
            'vendor': h.get('vendor') or '',
            'category': category,
            'config': config,
            'chip_arch': h.get('chipArch') or '',
            'memory': _hardware_spec(h),
            'form_factor': h.get('formFactor') or '',
            'intra_interconnect': h.get('intraInterconnect') or '',
            'size': h.get('size') or '',
            'data_formats': h.get('dataFormats') or '',
            'fp16': h.get('fp16') or '',
            'fp8': h.get('fp8') or '',
            'int8': h.get('int8') or '',
            'power_card': h.get('powerCard') or '',
            'doc_url': h.get('docUrl') or '',
            'score': score,
            'reasons': reasons or ['昇腾硬件参数库候选'],
            'source': 'data/global-hardware.json',
        })

    if target_chip:
        chip_matched = [x for x in scored if target_chip in
                        (x['name'] + ' ' + x['config']).lower()
                        or (target_chip.startswith('910b') and '910b' in
                            (x['name'] + ' ' + x['config']).lower())]
        if chip_matched:
            scored = chip_matched

    scored.sort(key=lambda x: (-x['score'], -(_num(re.search(r'\d+', x['memory']).group(0))
                                                if re.search(r'\d+', x['memory']) else 0),
                               x['name']))
    result['candidates'] = scored[:4]
    if not result['candidates']:
        result['status'] = 'not_found'
        result['note'] = '昇腾硬件库中未匹配到满足条件的机型，建议放宽芯片/显存/形态约束或人工确认'
    else:
        result['note'] = '从全球AI硬件库中筛选华为昇腾硬件，按需求匹配度排序'
    return result


# ============ 模型匹配（昇腾模型适配清单） ============

def _model_record(m, match_type='', reasons=None):
    return {
        'id': m.get('id') or '',
        'name': m.get('name') or '',
        'category': m.get('category') or '',
        'developer': m.get('developer') or '',
        'parameters': m.get('parameters') or '',
        'architecture': m.get('architecture') or '',
        'support_level': m.get('supportLevel') or '',
        'framework': m.get('framework') or '',
        'min_hardware': m.get('minHardware') or '',
        'recommended_hardware': m.get('recommendedHardware') or '',
        'cann_version': m.get('cannVersion') or '',
        'inference_perf': m.get('inferencePerf') or '',
        'tags': m.get('tags') or [],
        'doc_url': m.get('docUrl') or '',
        'source': m.get('source') or 'data/models.json',
        'match_type': match_type,
        'reasons': reasons or [],
    }


def _model_preference_bonus(m):
    bonus, reasons = 0, []
    framework = _as_text(m.get('framework')).lower()
    if 'vllm' in framework:
        bonus += 6
        reasons.append('推理框架优先 vLLM')
    if '已支持' in _as_text(m.get('supportLevel')):
        bonus += 4
        reasons.append('昇腾适配清单标记已支持')
    if _as_text(m.get('recommendedHardware')):
        bonus += 1
    return bonus, reasons


def match_models(requirements, card, requirement_text, base_dir):
    models = _load_json(base_dir, 'models.json') or []
    targets = _to_list(requirements.get('model'), 6)
    model_name = _as_text(card.get('model_name'))
    if model_name and model_name not in targets:
        targets.insert(0, model_name)
    requested = bool(targets)
    result = {
        'status': 'not_requested' if not requested else 'matched',
        'requested': requested,
        'source': 'data/models.json（昇腾模型适配清单）',
        'requirement': targets,
        'candidates': [],
        'unmatched': [],
        'note': '',
    }
    if not requested:
        result['note'] = '需求未明确提及模型要求，未触发模型适配匹配'
        return result
    if not models:
        result['status'] = 'no_data'
        result['note'] = '未加载到昇腾模型适配清单'
        return result

    found, seen = [], set()
    for target in targets:
        tn = _norm(target)
        if len(tn) < 2 or tn in ('大模型', '模型', 'llm'):
            result['unmatched'].append(target)
            continue
        scored = []
        for m in models:
            if not isinstance(m, dict):
                continue
            name = _as_text(m.get('name'))
            if not name:
                continue
            mn = _norm(name)
            mid = _norm(m.get('id'))
            score, match_type, reasons = 0, '', []
            if tn == mn or (mid and tn == mid):
                score = 120
                match_type = 'exact'
                reasons.append('适配清单型号精确命中')
            elif mn.startswith(tn) or (mid and mid.startswith(tn)):
                score = 92 - min(20, abs(len(mn) - len(tn)))
                match_type = 'prefix'
                reasons.append('适配清单型号前缀匹配')
            elif tn.startswith(mn) and len(mn) >= 4:
                score = 82 - min(20, abs(len(mn) - len(tn)))
                match_type = 'prefix'
                reasons.append('适配清单型号前缀匹配')
            elif tn in mn or mn in tn:
                score = 72 - min(20, abs(len(mn) - len(tn)))
                match_type = 'fuzzy'
                reasons.append('适配清单型号模糊匹配')
            if score <= 0:
                continue
            bonus, pre_reasons = _model_preference_bonus(m)
            score += bonus
            reasons.extend(pre_reasons)
            scored.append((score, len(name), m, match_type, reasons))
        scored.sort(key=lambda x: (-x[0], x[1]))
        if not scored:
            result['unmatched'].append(target)
            continue
        for score, _, m, match_type, reasons in scored[:3]:
            name = m.get('name') or ''
            if name in seen:
                continue
            seen.add(name)
            item = _model_record(m, match_type, reasons)
            item['score'] = score
            found.append(item)
            if len(found) >= 6:
                break
        if len(found) >= 6:
            break

    result['candidates'] = found
    if found:
        result['status'] = 'partial' if result['unmatched'] else 'matched'
        result['note'] = '优先从昇腾模型适配清单匹配；未命中型号建议在 POC 阶段做适配验证'
    else:
        result['status'] = 'not_found'
        result['note'] = '昇腾模型适配清单未检索到同名/近似型号，建议确认模型名称或安排迁移适配评估'
    return result


# ============ 场景推荐模型 ============

_ROLE_LABELS = {
    'llm': '主推理模型',
    'embedding': '向量化模型',
    'rerank': '重排模型',
    'code': '代码模型',
    'multimodal': '多模态模型',
    'ocr': '文档/OCR模型',
    'speech': '语音模型',
    'reasoning': '推理模型',
}

# 每个业务场景需要哪些模型角色；多角色场景会按角色分别选取，避免被单一 LLM 淹没。
_SCENE_ROLE_PLAN = {
    '智能问答': ['llm'],
    '多轮客服': ['llm'],
    '行业助手': ['llm'],
    '医疗健康': ['llm'],
    '知识库/RAG': ['llm', 'embedding', 'rerank'],
    '代码辅助': ['code'],
    '文档处理': ['ocr', 'llm'],
    '多模态': ['multimodal'],
    '语音': ['speech'],
    '翻译': ['llm'],
    '推理': ['reasoning'],
    '内容生成': ['llm'],
}

_SCENE_KEYWORDS = {
    '智能问答': {'chat': 6, 'instruct': 6, 'qwen': 3, 'deepseek': 3,
                 'glm': 3, 'llama': 2, 'internlm': 2},
    '多轮客服': {'chat': 6, 'instruct': 6, 'qwen': 3, 'deepseek': 3,
                 'glm': 3, 'llama': 2},
    '行业助手': {'chat': 6, 'instruct': 6, 'qwen': 3, 'deepseek': 3,
                 'glm': 3, 'llama': 2, 'internlm': 2},
    '医疗健康': {'chat': 6, 'instruct': 6, 'qwen': 3, 'deepseek': 3,
                 'glm': 3, 'llama': 2, 'internlm': 2},
    '知识库/RAG': {'rag': 6, 'qwen': 3, 'deepseek': 3, 'embed': 4,
                   'bge': 5, 'rerank': 5},
    '代码辅助': {'coder': 8, 'code': 5, 'codestral': 5, 'codeqwen': 6,
                 'qwen': 2, 'deepseek': 2},
    '文档处理': {'ocr': 8, 'document': 5, 'mineru': 5, 'qwen': 2,
                 'deepseek': 2, 'vl': 3},
    '多模态': {'vl': 5, 'vision': 5, 'multimodal': 5, 'ocr': 4,
               'video': 4, 'image': 4},
    '语音': {'asr': 7, 'tts': 7, 'whisper': 7, 'audio': 5, 'speech': 5,
             'cosyvoice': 6, 'sensevoice': 6},
    '翻译': {'translate': 9, 'translation': 9, 'qwen': 2, 'glm': 2},
    '推理': {'deepseek-r1': 9, 'reasoner': 8, 'reasoning': 8, 'qwq': 8,
             'math': 6},
    '内容生成': {'qwen': 3, 'glm': 3, 'deepseek': 3, 'llama': 2,
                 'diffusion': 6},
}

_VARIANT_PENALTY_TOKENS = (
    ('w8a8', 8), ('w4a8', 8), ('a8w8', 8), ('a8w4', 8), ('quant', 7),
    ('quarot', 7), ('finetune', 8), ('fintune', 8), ('sft', 7),
    ('train', 6), ('lora', 6), ('grpo', 6), ('verl', 6), ('puring', 8),
    ('pruning', 8), ('eagle', 5), ('mtp', 5), ('mindspeed', 5),
    ('orange', 5), ('geogpt', 6),
)


def _canonical_for_text(text):
    lower = str(text or '').lower()
    matched = []
    for scene, keywords in _SCENARIO_ALIASES:
        if scene.lower() in lower or any(k.lower() in lower for k in keywords):
            matched.append(scene)
    out = []
    for scene in matched:
        # 优先更具体的场景，避免「智能客服」同时落入过于宽泛的智能问答
        if scene == '智能问答' and any(
                x in matched for x in ('多轮客服', '行业助手', '医疗健康')):
            continue
        if scene not in out:
            out.append(scene)
    return out


def _detect_requirement_roles(*texts):
    """从需求描述中识别需要覆盖的模型能力角色（OCR/语音/向量化/重排等）。

    场景别名未覆盖细分场景时，仍可依据需求原文中的能力要求补充对应角色推荐，
    避免所有推荐都落在主推理模型上。
    """
    text = ' '.join(_as_text(t) for t in texts if t).lower()
    roles = []

    def _add(role):
        if role not in roles:
            roles.append(role)

    if not text:
        return roles
    if re.search(r'ocr|文字识别|票据识别|票据|扫描件|单据|病历|病历结构化|报告解析'
                 r'|表格识别|证件识别|证照识别|图像识别', text):
        _add('ocr')
    if re.search(r'语音|asr|tts|转写|录音|音频|语音识别|语音合成|语音录入|语音交互', text):
        _add('speech')
    if re.search(r'知识库|rag|检索增强|知识检索|文献检索|科研检索|资料检索|资料查询'
                 r'|向量(?:化|库|检索)?|embedding|嵌入模型|重排|rerank|检索', text):
        _add('embedding')
        _add('rerank')
    if re.search(r'代码|编程|coding|code(?:r|qwen)?\b', text):
        _add('code')
    if re.search(r'多模态|视觉|图像|视频|影像|vl\b', text):
        _add('multimodal')
    if re.search(r'深度推理|复杂推理|数学推理|思维链|逻辑推理|reasoning', text):
        _add('reasoning')
    return roles


def _canonical_scenarios(scenarios):
    canonical = []
    for item in scenarios or []:
        for scene in _canonical_for_text(item):
            if scene not in canonical:
                canonical.append(scene)
    return canonical


def _canonical_scene_labels(scenarios):
    labels = {}
    for item in scenarios or []:
        raw = _as_text(item)
        if not raw:
            continue
        for scene in _canonical_for_text(raw):
            bucket = labels.setdefault(scene, [])
            if raw not in bucket:
                bucket.append(raw)
    return labels


def _model_capability_roles(m):
    """按名称、类别与标签识别模型能力角色（不依赖单一 category）。"""
    name = _as_text(m.get('name'))
    category = _as_text(m.get('category'))
    tags = {str(t) for t in (m.get('tags') or []) if t is not None}
    lname = name.lower()
    text = (name + ' ' + category + ' ' + ' '.join(tags)).lower()
    roles = set()
    if 'rerank' in text or '重排' in text or '排序' in tags:
        roles.add('rerank')
    if (any(k in lname for k in ('embed', 'bce-embed', 'text2vec',
                                 'sentence-transformers'))
            or re.search(r'(?:^|[-_])(bge[-_]?|gte[-_]|e5[-_])', lname)
            or '嵌入' in tags):
        if 'rerank' not in roles:
            roles.add('embedding')
    if category == '嵌入/排序' and not roles:
        roles.add('embedding')
    if 'OCR' in tags or 'ocr' in lname:
        roles.add('ocr')
    if (category == '代码' or '代码' in tags
            or re.search(r'(?:^|[-_])code|coder|codestral|codeqwen', lname)):
        roles.add('code')
    if (category == '多模态' or (tags & {'视觉', '视频'})
            or re.search(r'(?:^|[-_0-9])vl(?:[-_0-9]|$)|vision|multimodal'
                         r'|video|image', lname)):
        roles.add('multimodal')
    if (category == '语音' or (tags & {'语音', '音频', '语音合成'})
            or any(k in lname for k in ('asr', 'tts', 'whisper', 'cosyvoice',
                                        'sensevoice', 'speech', 'audio'))):
        if 'audiocraft' not in lname:
            roles.add('speech')
    if ((tags & {'推理', '数学'})
            or any(k in lname for k in ('deepseek-r1', 'reasoner', 'qwq', 'math'))):
        roles.add('reasoning')
    if ((category == 'LLM' or 'LLM' in tags)
            and not (roles & {'embedding', 'rerank', 'ocr', 'code',
                              'multimodal', 'speech'})
            and not any(k in lname for k in ('embed', 'rerank'))):
        roles.add('llm')
    return roles


def _parse_param_billions(text):
    m = re.search(r'(\d+(?:\.\d+)?)\s*([BM])(?![A-Za-z])', _as_text(text), re.I)
    if not m:
        return None
    value = float(m.group(1))
    return value / 1000 if m.group(2).upper() == 'M' else value


def _model_param_billions(m):
    for text in (_as_text(m.get('name')), _as_text(m.get('parameters'))):
        value = _parse_param_billions(text)
        if value is not None:
            return value
    return None


def _perf_model_norms(base_dir):
    perf = _load_json(base_dir, 'performance.json') or {}
    items = perf.get('items') if isinstance(perf, dict) else perf
    norms = set()
    for item in items or []:
        if isinstance(item, dict):
            norm = _norm(item.get('model'))
            if norm:
                norms.add(norm)
    return norms


def _hardware_memory_budget(requirements, requirement_text):
    hw = requirements.get('hardware') or []
    if isinstance(hw, str):
        hw_text = hw
    elif isinstance(hw, (list, tuple)):
        hw_text = ' '.join(_as_text(x) for x in hw)
    else:
        hw_text = ''
    search = hw_text or (requirement_text or '')
    mems = [float(x) for x in re.findall(r'(\d+(?:\.\d+)?)\s*GB', search, re.I)]
    if not mems:
        return None
    per_unit = max(mems)
    cards = 1
    m_card = re.search(r'(\d{1,4})\s*(?:张|卡)', search)
    if m_card:
        cards = int(m_card.group(1))
    else:
        m_mul = re.search(r'[×xX*]\s*(\d{1,4})', search)
        if m_mul:
            cards = int(m_mul.group(1))
    cards = max(1, min(cards, 4096))
    return per_unit * cards


def _requested_param_sizes(requirements):
    values = []
    for item in requirements.get('model') or []:
        value = _parse_param_billions(item)
        if value is not None:
            values.append(value)
    return values


def _variant_penalty(name):
    lower = _as_text(name).lower()
    penalty = 0
    for token, weight in _VARIANT_PENALTY_TOKENS:
        if token in lower:
            penalty += weight
    return penalty


def _scenario_model_score(m, role, plan_entry, ctx):
    name = _as_text(m.get('name'))
    category = _as_text(m.get('category'))
    tags = {str(t) for t in (m.get('tags') or [])}
    lname = name.lower()
    text = (name + ' ' + category + ' ' + ' '.join(tags) + ' '
            + _as_text(m.get('notes'))).lower()
    score = 50
    scene_labels = '、'.join(plan_entry['scene_labels']) or '业务场景'
    reasons = [f'匹配业务场景「{scene_labels}」→ {plan_entry["label"]}']

    if role == 'embedding':
        if category == '嵌入/排序':
            score += 10
        if '嵌入' in tags:
            score += 8
        if any(k in lname for k in ('embed', 'bce', 'gte', 'e5', 'text2vec',
                                    'sentence')):
            score += 12
        if re.search(r'(?:^|[-_])bge', lname):
            score += 12
        if any(k in lname for k in ('zh', 'chinese', 'multilingual', 'm3')):
            score += 9
        reasons.append('向量化/嵌入能力匹配知识库检索')
    elif role == 'rerank':
        if category == '嵌入/排序':
            score += 10
        if '排序' in tags:
            score += 8
        if any(k in lname for k in ('rerank', 'reranker')):
            score += 12
        if re.search(r'(?:^|[-_])bge', lname):
            score += 8
        if any(k in lname for k in ('zh', 'chinese', 'multilingual', 'v2',
                                    'm3', 'large')):
            score += 7
        reasons.append('重排/排序能力匹配知识库检索')
    elif role == 'ocr':
        if 'OCR' in tags or 'ocr' in lname:
            score += 15
        if category == '多模态':
            score += 5
        reasons.append('OCR/文档解析能力匹配文档处理')
    elif role == 'code':
        if category == '代码':
            score += 15
        if '代码' in tags:
            score += 8
        if any(k in lname for k in ('coder', 'codeqwen', 'codestral')):
            score += 10
        reasons.append('代码/编程能力匹配代码辅助')
    elif role == 'multimodal':
        if category == '多模态':
            score += 15
        if tags & {'视觉', '视频'}:
            score += 8
        if (any(k in lname for k in ('vision', 'multimodal', 'video', 'image'))
                or re.search(r'(?:^|[-_0-9])vl(?:[-_0-9]|$)', lname)):
            score += 10
        reasons.append('视觉/多模态能力匹配多模态场景')
    elif role == 'speech':
        if category == '语音':
            score += 15
        if tags & {'语音', '音频', '语音合成'}:
            score += 8
        if any(k in lname for k in ('asr', 'tts', 'whisper', 'cosyvoice',
                                    'sensevoice', 'speech', 'audio')):
            score += 10
        reasons.append('语音识别/合成能力匹配语音场景')
    elif role == 'reasoning':
        if '推理' in tags:
            score += 12
        if '数学' in tags:
            score += 8
        if any(k in lname for k in ('deepseek-r1', 'reasoner', 'qwq', 'math')):
            score += 10
        reasons.append('深度推理/数学能力匹配推理场景')
    elif role == 'llm':
        if category == 'LLM':
            score += 12
        if 'LLM' in tags:
            score += 8
        if 'instruct' in lname or 'chat' in lname:
            score += 5
        reasons.append('通用对话/指令理解能力匹配问答场景')

    kw_score = 0
    kw_scene = ''
    for scene in plan_entry.get('scenes') or []:
        for kw, weight in _SCENE_KEYWORDS.get(scene, {}).items():
            if kw in text and weight > kw_score:
                kw_score = weight
                kw_scene = scene
    if kw_score:
        score += kw_score
        if kw_scene:
            reasons.append(f'模型能力关键词匹配「{kw_scene}」')

    bonus, pre_reasons = _model_preference_bonus(m)
    score += bonus
    for reason in pre_reasons:
        if reason not in reasons:
            reasons.append(reason)

    developer = _as_text(m.get('developer'))
    if developer and developer not in ('社区', '未知', '其他'):
        score += 8
        reasons.append(f'厂商/社区来源：{developer}')
    source = _as_text(m.get('source'))
    if source and any(k in source for k in ('Ascend', 'Atomgit', 'Huawei', '华为',
                                            'HuggingFace', 'ModelScope', 'Eco-Tech')):
        score += 5
    elif source and source not in ('社区',):
        score -= 5

    norm = _norm(name)
    perf_hit = any(
        norm == pn or norm.startswith(pn)
        or (len(pn) >= 8 and pn.startswith(norm))
        for pn in ctx['perf_norms'])
    if perf_hit:
        score += 16
        reasons.append('性能数据库存在昇腾推理性能基线')

    if _as_text(m.get('parameters')):
        score += 2
    penalty = _variant_penalty(name)
    if penalty:
        score -= penalty

    param_b = _model_param_billions(m)
    if role in ('llm', 'reasoning') and param_b is not None:
        if param_b < 7:
            score -= 4
        elif param_b <= 72:
            score += 3
        else:
            score += 1

    if ctx['requested_params'] and param_b is not None:
        ratio, req_b = min(
            ((param_b / req, req) for req in ctx['requested_params'] if req),
            key=lambda x: abs(x[0] - 1))
        if 0.5 <= ratio <= 1.5:
            score += 8
            reasons.append(f'与需求模型规模接近（{req_b:g}B）')
        elif ratio < 0.35:
            score -= 5
        elif ratio > 2.0:
            score -= 4

    total_mem = ctx.get('memory_gb')
    if total_mem and param_b is not None:
        est_gb = param_b * 2.0
        if est_gb > total_mem * 0.95:
            score -= 12
        elif est_gb <= total_mem * 0.75:
            score += 4
            reasons.append(f'参数量 {param_b:g}B 与当前算力显存规模基本匹配')
        else:
            score += 1

    rec_hw = _as_text(m.get('recommendedHardware'))
    hw_text = ctx.get('hardware_text') or ''
    if rec_hw and hw_text:
        rec_hw_lower = rec_hw.lower()
        hw_tokens = re.findall(r'910[a-z0-9]*|a[23]|310p|64gb|32gb',
                               hw_text.lower())
        if any(tok in rec_hw_lower for tok in hw_tokens):
            score += 5
            reasons.append('适配清单推荐硬件与需求算力匹配')

    if norm and any(norm == ex or (len(ex) >= 4 and
                                   (norm.startswith(ex) or ex.startswith(norm)))
                    for ex in ctx['explicit_norm']):
        score += 25
        reasons.append('需求指定模型，已优先纳入')

    return score, list(dict.fromkeys(reasons))


def recommend_models_by_scenario(requirements, base_dir, explicit_model_names=None,
                                 requirement_text=None):
    models = _load_json(base_dir, 'models.json') or []
    scenarios = _to_list(requirements.get('scenario'), 6)
    # 需求拆解未显式给出场景时，先从需求原文提取显式场景，再按关键词兜底识别业务场景
    if not scenarios and requirement_text:
        explicit_scenes = _extract_explicit_scenarios(requirement_text)
        if explicit_scenes:
            scenarios = explicit_scenes[:6]
    if not scenarios and requirement_text:
        inferred = _canonical_for_text(requirement_text)
        if inferred:
            scenarios = inferred[:6]
    canonical = _canonical_scenarios(scenarios)
    if not canonical and requirement_text:
        canonical = _canonical_for_text(requirement_text)[:6]
    requested = bool(scenarios or canonical)
    result = {
        'status': 'not_requested' if not requested else 'matched',
        'requested': requested,
        'source': 'data/models.json（昇腾模型适配清单）',
        'requirement': scenarios,
        'canonical_scenarios': canonical,
        'recommendations': [],
        'note': '',
    }
    if not requested:
        result['note'] = '需求未明确提及场景要求，未触发场景模型推荐'
        return result
    if not models:
        result['status'] = 'no_data'
        result['note'] = '未加载到昇腾模型适配清单'
        return result

    label_map = _canonical_scene_labels(scenarios)
    plan = {}
    for scene in canonical:
        labels = label_map.get(scene) or [scene]
        for role in _SCENE_ROLE_PLAN.get(scene, []):
            entry = plan.get(role)
            if entry is None:
                entry = {
                    'role': role,
                    'label': _ROLE_LABELS.get(role, role),
                    'scenes': [],
                    'scene_labels': [],
                }
                plan[role] = entry
            if scene not in entry['scenes']:
                entry['scenes'].append(scene)
            for label in labels:
                if label not in entry['scene_labels']:
                    entry['scene_labels'].append(label)
    # 需求原文中的能力要求（OCR / 语音 / 知识库检索等）补充对应模型角色
    context_roles = _detect_requirement_roles(requirement_text, ' '.join(scenarios))
    for role in context_roles:
        if role in plan:
            if not plan[role].get('scene_labels'):
                plan[role]['scene_labels'] = scenarios or ['需求描述']
            continue
        plan[role] = {
            'role': role,
            'label': _ROLE_LABELS.get(role, role),
            'scenes': list(canonical),
            'scene_labels': scenarios or ['需求描述'],
            'from_requirement': True,
        }
    if not plan:
        # 未命中内置细分场景时，仍按通用主推理模型给出候选，避免空推荐
        plan['llm'] = {
            'role': 'llm',
            'label': _ROLE_LABELS['llm'],
            'scenes': [],
            'scene_labels': scenarios,
        }

    hw = requirements.get('hardware') or []
    if isinstance(hw, (list, tuple)):
        hardware_text = ' '.join(_as_text(x) for x in hw)
    else:
        hardware_text = _as_text(hw)
    ctx = {
        'explicit_norm': {_norm(x) for x in (explicit_model_names or []) if _norm(x)},
        'perf_norms': _perf_model_norms(base_dir),
        'requested_params': _requested_param_sizes(requirements),
        'memory_gb': _hardware_memory_budget(requirements, requirement_text),
        'hardware_text': hardware_text,
    }

    grouped = {role: [] for role in plan}
    for m in models:
        if not isinstance(m, dict) or not m.get('name'):
            continue
        model_roles = _model_capability_roles(m)
        name = _as_text(m.get('name'))
        for role, entry in plan.items():
            if role not in model_roles:
                continue
            score, reasons = _scenario_model_score(m, role, entry, ctx)
            if score <= 0:
                continue
            grouped[role].append((score, len(name), m, reasons))
    for role in grouped:
        grouped[role].sort(key=lambda x: (-x[0], x[1]))

    recs = []
    seen = set()
    indices = {role: 0 for role in grouped}
    role_order = list(plan.keys())

    def _next_for_role(role):
        arr = grouped[role]
        while indices[role] < len(arr):
            score, _, m, reasons = arr[indices[role]]
            indices[role] += 1
            norm = _norm(m.get('name'))
            if not norm or norm in seen:
                continue
            seen.add(norm)
            return score, m, reasons, norm
        return None

    # 多角色场景先各取 1 个，再按角色轮转补足；RAG 等场景不会只剩同质 LLM。
    max_recs = 8 if len(plan) > 1 else 5
    while len(recs) < max_recs:
        progressed = False
        for role in role_order:
            if len(recs) >= max_recs:
                break
            picked = _next_for_role(role)
            if not picked:
                continue
            score, m, reasons, _ = picked
            item = _model_record(m, 'scenario', reasons)
            item['role'] = _ROLE_LABELS.get(role, role)
            scene_entry = plan.get(role) or {}
            scene_labels = [x for x in (scene_entry.get('scene_labels') or []) if _as_text(x)]
            if not scene_labels:
                scene_labels = [x for x in (scene_entry.get('scenes') or []) if _as_text(x)]
            item['scenario'] = '、'.join(dict.fromkeys(scene_labels))
            item['score'] = score
            recs.append(item)
            progressed = True
        if not progressed:
            break

    result['recommendations'] = recs
    if recs:
        role_labels = '、'.join(dict.fromkeys(r['role'] for r in recs))
        note = (f'结合业务场景与需求，从昇腾模型适配清单按角色推荐（{role_labels}）；'
                '推理引擎优先 vLLM')
        if not canonical:
            if context_roles:
                note = ('未识别到内置细分场景，已根据需求描述中的模型能力要求补充推荐；' + note)
            else:
                note = ('未识别到内置细分场景，先按通用主推理模型推荐；'
                        '建议补充具体业务场景以细化选型。' + note)
        result['note'] = note
    else:
        result['status'] = 'not_found'
        result['note'] = '未在昇腾模型适配清单中找到与场景匹配的模型，建议人工补充场景信息'
    return result


# ============ 性能查询（性能数据库） ============

_PERF_SCENARIO_HINTS = (
    ('低时延', ('低时延', '时延', '延迟', '实时', 'ttft', '首token', '首字')),
    ('高吞吐', ('高吞吐', '吞吐', 'qps', '并发', '每秒')),
    ('超长序列', ('超长', '长文本', '长上下文', '长文档')),
)


def _perf_scenarios_from_text(text):
    lower = (text or '').lower()
    found = []
    for scene, keywords in _PERF_SCENARIO_HINTS:
        if any(k.lower() in lower for k in keywords):
            found.append(scene)
    return found


def _perf_model_score(targets, record_model):
    rn = _norm(record_model)
    if not rn:
        return 0, ''
    best = (0, '')
    for target in targets:
        tn = _norm(target)
        if not tn:
            continue
        if tn == rn:
            score, kind = 200, 'exact'
        elif len(tn) >= 3 and (rn.startswith(tn) or tn.startswith(rn)):
            score, kind = 160 - min(80, abs(len(rn) - len(tn)) * 8), 'series'
        elif len(tn) >= 4 and (tn in rn or rn in tn):
            score, kind = 120 - min(80, abs(len(rn) - len(tn)) * 8), 'fuzzy'
        else:
            continue
        if score > best[0]:
            best = (score, kind)
    return best


def _perf_framework_label(record):
    fw = _as_text(record.get('framework'))
    if 'vllm' in fw.lower():
        return 'vLLM-Ascend', False
    # 项目口径统一优先 vLLM-Ascend，不展示历史推理引擎名称。
    return 'vLLM-Ascend', True


def _perf_record_summary(record, reasons):
    framework, normalized = _perf_framework_label(record)
    return {
        'id': record.get('id') or '',
        'model': record.get('model') or '',
        'framework': framework,
        'framework_normalized': normalized,
        'product': record.get('product') or '',
        'hardware': record.get('hardware') or '',
        'scenario': record.get('scenario') or '',
        'total_cards': record.get('total_cards'),
        'data_format': record.get('data_format') or '',
        'avg_input': record.get('avg_input'),
        'avg_output': record.get('avg_output'),
        'concurrency': record.get('concurrency'),
        'ttft_ms': record.get('ttft_ms'),
        'tpot_ms': record.get('tpot_ms'),
        'output_tps': record.get('output_tps'),
        'per_card_output_tps': record.get('per_card_output_tps'),
        'e2e_tps': record.get('e2e_tps'),
        'qps': record.get('qps'),
        'reasons': reasons,
        'source': 'data/performance.json',
    }


def query_performance(requirements, card, requirement_text, base_dir,
                      hardware_matches=None, model_matches=None):
    perf_data = _load_json(base_dir, 'performance.json') or {}
    items = perf_data.get('items') if isinstance(perf_data, dict) else perf_data
    items = items if isinstance(items, list) else []
    perf_req = requirements.get('performance') or {}
    business = requirements.get('business') or []
    scenarios = requirements.get('scenario') or []

    targets = _to_list(requirements.get('model'), 6)
    model_name = _as_text(card.get('model_name'))
    if model_name and model_name not in targets:
        targets.insert(0, model_name)
    if not targets and model_matches:
        targets = [c.get('name') for c in model_matches.get('candidates') or []
                   if c.get('name')]
    requested = bool(perf_req) or bool(business) or bool(targets) or bool(scenarios)

    perf_scenarios = set(_perf_scenarios_from_text(
        ' '.join([requirement_text or '', ' '.join(business), ' '.join(scenarios)])))
    for rec_scene in ('低时延', '高吞吐', '超长序列'):
        if any(rec_scene in str(s) for s in scenarios):
            perf_scenarios.add(rec_scene)

    result = {
        'status': 'not_requested' if not requested else 'no_data',
        'requested': requested,
        'source': 'data/performance.json',
        'updated_at': perf_data.get('updated_at', '') if isinstance(perf_data, dict) else '',
        'requirement': {
            'model': targets,
            'scenario': sorted(perf_scenarios),
            'business': business,
            'performance': perf_req,
        },
        'total_matched': 0,
        'records': [],
        'simulation_suggested': False,
        'simulation': None,
        'note': '',
    }
    if not requested:
        result['note'] = '需求未提及业务/性能要求，未触发性能数据库查询'
        return result
    if not items:
        result['status'] = 'no_data'
        result['simulation_suggested'] = True
        result['simulation'] = _simulation_advice('性能数据库无数据')
        result['note'] = '性能数据库为空，建议进行性能仿真'
        return result

    hw_text = ' '.join(
        [requirement_text or '']
        + (requirements.get('hardware') or [])
        + [c.get('name', '') for c in (hardware_matches or {}).get('candidates') or []]
    ).lower()
    hw_tokens = [t for t in ('910b', '910c', '950', 'a2', 'a3', '300i', '300v')
                 if t in hw_text]

    cluster_need = _num((card.get('hardware') or {}).get('cluster_size'))
    if cluster_need is None:
        m_cluster = re.search(r'(\d+)\s*卡', requirement_text or '')
        if m_cluster:
            cluster_need = _num(m_cluster.group(1))

    qps_need = _num(perf_req.get('qps'))
    ttft_need = _num(perf_req.get('ttft_ms'))
    conc_need = _num(perf_req.get('concurrency'))
    in_need = _num(perf_req.get('input_len'))
    out_need = _num(perf_req.get('output_len'))

    scored = []
    for rec in items:
        if not isinstance(rec, dict):
            continue
        score, reasons = 0, []
        model_score, match_kind = _perf_model_score(targets, rec.get('model'))
        if targets:
            if model_score <= 0:
                continue
            score += model_score
            reasons.append(f'模型匹配（{match_kind}）')
        rec_scene = _as_text(rec.get('scenario'))
        if perf_scenarios:
            if rec_scene in perf_scenarios:
                score += 30
                reasons.append(f'场景匹配：{rec_scene}')
        rec_hw = (_as_text(rec.get('hardware')) + ' ' + _as_text(rec.get('product'))).lower()
        if hw_tokens:
            if any(tok in rec_hw for tok in hw_tokens):
                score += 24
                reasons.append('硬件系列匹配')
            elif targets:
                score -= 6
                reasons.append('性能库硬件系列与需求不完全一致')
        if qps_need is not None and _num(rec.get('qps')) is not None:
            if _num(rec.get('qps')) >= qps_need:
                score += 12
                reasons.append('QPS 满足需求')
            else:
                score -= 8
        if ttft_need is not None and _num(rec.get('ttft_ms')) is not None:
            if _num(rec.get('ttft_ms')) <= ttft_need:
                score += 12
                reasons.append('TTFT 满足需求')
            else:
                score -= 8
        if conc_need is not None and _num(rec.get('concurrency')) is not None:
            if _num(rec.get('concurrency')) >= conc_need:
                score += 6
            else:
                score -= 4
        if in_need is not None and _num(rec.get('avg_input')) is not None:
            if _num(rec.get('avg_input')) >= in_need:
                score += 4
        if out_need is not None and _num(rec.get('avg_output')) is not None:
            if _num(rec.get('avg_output')) >= out_need:
                score += 4
        rec_cards = _num(rec.get('total_cards'))
        if cluster_need and rec_cards:
            if rec_cards == cluster_need:
                score += 14
                reasons.append(f'卡数匹配：{int(rec_cards)}卡')
            elif rec_cards <= cluster_need * 2:
                score += 6
            else:
                score -= 4
        if score <= 0:
            continue
        scored.append((score, rec, reasons))

    # 优先展示 vLLM-Ascend 记录，其次按匹配分与单卡吞吐排序
    def _sort_key(x):
        score, rec, _ = x
        fw = _as_text(rec.get('framework')).lower()
        is_vllm = 1 if 'vllm' in fw else 0
        tps = _num(rec.get('per_card_output_tps')) or _num(rec.get('e2e_tps')) or 0
        return (-score, -is_vllm, -tps)

    scored.sort(key=_sort_key)
    records, seen = [], set()
    for score, rec, reasons in scored:
        key = (rec.get('model'), rec.get('product'), rec.get('avg_input'),
               rec.get('avg_output'), rec.get('scenario'))
        if key in seen:
            continue
        seen.add(key)
        summary = _perf_record_summary(rec, reasons)
        summary['score'] = score
        records.append(summary)
        if len(records) >= 5:
            break

    result['total_matched'] = len(scored)
    result['records'] = records
    if records:
        result['status'] = 'matched'
        result['note'] = ('已从性能数据库检索到匹配基线；性能库记录已按 vLLM-Ascend 优先口径展示，'
                          '落地前建议在目标硬件上复测')
    else:
        result['status'] = 'no_data'
        result['simulation_suggested'] = True
        reason = '性能数据库未检索到与当前模型/业务/场景/硬件匹配的记录'
        result['simulation'] = _simulation_advice(reason)
        result['note'] = reason + '，建议进行仿真评估'
    return result


def _simulation_advice(reason):
    return {
        'suggested': True,
        'reason': reason,
        'tools': ['gpu-hardware-compare（显存与卡数估算）', 'msmodeling（性能仿真）'],
        'next_step': '建议先进行显存/吞吐仿真估算，再在 POC 阶段实测校准 TTFT/TPOT/吞吐',
    }


# ============ 平台匹配（公开权威网站检索/权威目录） ============

_PLATFORM_CATALOG = [
    {
        'key': 'Dify', 'aliases': ('dify',),
        'name': 'Dify', 'category': '知识库/RAG 与 LLM 应用平台',
        'capabilities': ['知识库/RAG', 'LLM 应用编排', '模型接入', '私有化部署'],
        'official_url': 'https://docs.dify.ai/',
        'authoritative_source': 'Dify 官方文档',
        'ascend_note': '内部作战包含 Dify 平台昇腾环境部署 SOP（KB-009），建议结合现场版本复核。',
    },
    {
        'key': 'RAGFlow', 'aliases': ('ragflow',),
        'name': 'RAGFlow', 'category': '知识库/RAG 平台',
        'capabilities': ['深度文档解析', '知识库/RAG', '模型接入', '私有化部署'],
        'official_url': 'https://ragflow.io/docs/',
        'authoritative_source': 'RAGFlow 官方文档',
        'ascend_note': '内部作战包含 RAGFlow 平台部署 SOP（KB-010），建议结合现场版本复核。',
    },
    {
        'key': 'ModelArts', 'aliases': ('modelarts',),
        'name': '华为云 ModelArts', 'category': 'AI 开发与模型服务平台',
        'capabilities': ['模型开发', '训练/推理', '模型部署', '云上 AI 平台'],
        'official_url': 'https://support.huaweicloud.com/modelarts/',
        'authoritative_source': '华为云官方文档',
        'ascend_note': '华为云官方 AI 平台，具体区域/规格与昇腾资源可用性以官网及工单确认为准。',
    },
    {
        'key': 'HuaweiCloudStack', 'aliases': ('华为云stack', 'huaweicloudstack', 'hcs'),
        'name': '华为云 Stack', 'category': '混合云/私有云平台',
        'capabilities': ['私有云', '混合云', 'AI 平台', '政企云'],
        'official_url': 'https://support.huaweicloud.com/hcs/',
        'authoritative_source': '华为云官方文档',
        'ascend_note': '私有云场景需以目标版本与昇腾硬件兼容清单为准。',
    },
    {
        'key': 'openEuler', 'aliases': ('openeuler', '欧拉'),
        'name': 'openEuler', 'category': '操作系统/信创基础平台',
        'capabilities': ['服务器操作系统', '信创', '鲲鹏/昇腾生态', '长期支持'],
        'official_url': 'https://www.openeuler.org/',
        'authoritative_source': 'openEuler 官网',
        'ascend_note': '性能数据库中多条昇腾实测记录运行于 openEuler 22.03 LTS 系列。',
    },
    {
        'key': 'Kylin', 'aliases': ('麒麟', 'kylinos', 'kylin'),
        'name': '麒麟 Kylin', 'category': '操作系统/信创基础平台',
        'capabilities': ['服务器操作系统', '信创', '政企环境', '安全加固'],
        'official_url': 'https://www.kylinos.cn/',
        'authoritative_source': '麒麟软件官网',
        'ascend_note': '是否满足目标版本兼容性需在厂商官网及现场环境复核。',
    },
    {
        'key': 'UnionTech', 'aliases': ('统信', 'uniontech', 'uos'),
        'name': '统信 UOS', 'category': '操作系统/信创基础平台',
        'capabilities': ['桌面/服务器操作系统', '信创', '政企环境'],
        'official_url': 'https://www.uniontech.com/',
        'authoritative_source': '统信软件官网',
        'ascend_note': '是否满足目标版本兼容性需在厂商官网及现场环境复核。',
    },
    {
        'key': 'Kubernetes', 'aliases': ('kubernetes', 'k8s'),
        'name': 'Kubernetes', 'category': '容器编排平台',
        'capabilities': ['容器编排', '弹性伸缩', '多租户', '云原生部署'],
        'official_url': 'https://kubernetes.io/docs/',
        'authoritative_source': 'Kubernetes 官方文档',
        'ascend_note': '昇腾容器化部署需配合昇腾设备插件与驱动版本验证。',
    },
    {
        'key': 'Docker', 'aliases': ('docker',),
        'name': 'Docker', 'category': '容器运行时',
        'capabilities': ['容器运行', '镜像打包', '环境隔离'],
        'official_url': 'https://docs.docker.com/',
        'authoritative_source': 'Docker 官方文档',
        'ascend_note': '昇腾容器需确认驱动/固件与容器挂载配置。',
    },
    {
        'key': 'vLLM', 'aliases': ('vllm',),
        'name': 'vLLM', 'category': '大模型推理引擎/平台',
        'capabilities': ['高吞吐推理', 'OpenAI 兼容接口', 'PagedAttention', '昇腾适配'],
        'official_url': 'https://docs.vllm.ai/',
        'authoritative_source': 'vLLM 官方文档',
        'ascend_note': '项目统一优先采用 vLLM-Ascend 作为推理引擎，最终版本以适配清单为准。',
    },
    {
        'key': 'MindStudio', 'aliases': ('mindstudio',),
        'name': 'MindStudio', 'category': '昇腾开发工具平台',
        'capabilities': ['模型开发', '算子开发', '性能分析', '调试工具'],
        'official_url': 'https://www.hiascend.com/developer/mindstudio',
        'authoritative_source': '昇腾社区官网',
        'ascend_note': '来自昇腾官方工具链，具体版本能力以官网为准。',
    },
    {
        'key': 'CANN', 'aliases': ('cann',),
        'name': 'CANN', 'category': '昇腾异构计算架构/软件平台',
        'capabilities': ['算子库', '图编译', '运行时', '模型适配'],
        'official_url': 'https://www.hiascend.com/cann',
        'authoritative_source': '昇腾社区官网',
        'ascend_note': '模型适配清单中记录了各模型要求的 CANN 版本范围。',
    },
    {
        'key': 'Kunpeng', 'aliases': ('鲲鹏', 'kunpeng'),
        'name': '鲲鹏平台', 'category': '通用计算/信创平台',
        'capabilities': ['鲲鹏服务器', '信创', '与昇腾协同', 'openEuler 生态'],
        'official_url': 'https://www.huaweicloud.com/kunpeng/',
        'authoritative_source': '华为鲲鹏官网',
        'ascend_note': '性能数据库中多条昇腾实测环境采用鲲鹏 CPU + Atlas NPU。',
    },
    {
        'key': 'AliyunModelStudio', 'aliases': ('百炼', 'modelstudio'),
        'name': '阿里云百炼', 'category': '大模型服务平台',
        'capabilities': ['模型服务', '应用编排', '模型微调'],
        'official_url': 'https://help.aliyun.com/zh/model-studio/',
        'authoritative_source': '阿里云官方文档',
        'ascend_note': '昇腾私有化部署需求需另行评估平台与昇腾硬件的兼容性。',
    },
    {
        'key': 'Qianfan', 'aliases': ('千帆', 'qianfan'),
        'name': '百度千帆', 'category': '大模型服务平台',
        'capabilities': ['模型服务', '应用开发', '知识库'],
        'official_url': 'https://cloud.baidu.com/product/qianfan',
        'authoritative_source': '百度智能云官网',
        'ascend_note': '昇腾私有化部署需求需另行评估平台与昇腾硬件的兼容性。',
    },
]

_PLATFORM_GENERIC_MAP = {
    '知识库平台': ('Dify', 'RAGFlow'),
    'RAG平台': ('Dify', 'RAGFlow'),
    '知识库': ('Dify', 'RAGFlow'),
    'RAG': ('Dify', 'RAGFlow'),
    '大模型平台': ('ModelArts', 'Dify', 'vLLM'),
    '私有化平台': ('Dify', 'RAGFlow', 'openEuler', 'Kubernetes'),
    '信创平台': ('openEuler', 'Kylin', 'UnionTech', 'Kunpeng'),
    '云平台': ('ModelArts', 'HuaweiCloudStack'),
    '推理平台': ('vLLM', 'ModelArts'),
    '部署平台': ('Kubernetes', 'Docker', 'vLLM'),
    'AI平台': ('ModelArts', 'Dify', 'vLLM'),
}

_AUTHORITATIVE_DOMAINS = (
    'huawei.com', 'huaweicloud.com', 'hiascend.com', 'openeuler.org',
    'dify.ai', 'ragflow.io', 'kylinos.cn', 'uniontech.com',
    'kubernetes.io', 'docker.com', 'vllm.ai', 'aliyun.com', 'baidu.com',
)


def _search_enabled():
    for key in ('FREE_SEARCH_DDG_ENABLED', 'FREE_SEARCH_BING_ENABLED'):
        if str(os.environ.get(key, '')).strip().lower() in ('1', 'true', 'yes', 'on'):
            return True
    return False


def _online_platform_search(query):
    """可选的在线检索：仅在环境显式启用搜索时尝试，失败返回空列表。"""
    if not _search_enabled():
        return [], False
    url = os.environ.get('FREE_SEARCH_DDG_URL') or 'https://html.duckduckgo.com/html/'
    full_url = url + '?q=' + urllib.parse.quote(query)
    req = urllib.request.Request(full_url, headers={
        'User-Agent': 'Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36',
    })
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            html = resp.read(200000).decode('utf-8', errors='ignore')
    except Exception:
        return [], True
    results = []
    # DuckDuckGo HTML 结果：result__a 标题链接
    for m in re.finditer(r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
                         html, re.S | re.I):
        href = urllib.parse.unquote(m.group(1))
        title = re.sub(r'<[^>]+>', '', m.group(2)).strip()
        parsed = urllib.parse.urlparse(href)
        if parsed.scheme not in ('http', 'https'):
            continue
        if not any(parsed.netloc.endswith(d) for d in _AUTHORITATIVE_DOMAINS):
            continue
        if not title:
            continue
        results.append({'title': title[:100], 'url': href,
                        'domain': parsed.netloc})
        if len(results) >= 3:
            break
    return results, True


def match_platforms(requirements, requirement_text, base_dir):
    platform_reqs = _to_list(requirements.get('platform'), 6)
    requested = bool(platform_reqs)
    result = {
        'status': 'not_requested' if not requested else 'matched',
        'requested': requested,
        'requirement': platform_reqs,
        'search_mode': 'offline_authoritative_catalog',
        'matches': [],
        'unmatched': [],
        'note': '',
    }
    if not requested:
        result['note'] = '需求未明确提及平台要求，未触发平台匹配'
        return result

    catalog_by_key = {c['key']: c for c in _PLATFORM_CATALOG}
    online_attempted = False
    online_used = False
    matches, unmatched = [], []
    seen = set()

    def _catalog_match(key, req_text):
        c = catalog_by_key.get(key)
        if not c or c['name'] in seen:
            return
        seen.add(c['name'])
        matches.append({
            'name': c['name'],
            'category': c['category'],
            'capabilities': c['capabilities'],
            'match_status': 'candidate',
            'official_url': c['official_url'],
            'authoritative_source': c['authoritative_source'],
            'ascend_note': c['ascend_note'],
            'requirement': req_text,
            'evidence': '基于内置公开权威来源目录匹配；具体版本兼容性需以官网/现场复核为准',
        })

    for req_text in platform_reqs:
        req_lower = req_text.lower()
        hit_keys = []
        for key, aliases in _PLATFORM_GENERIC_MAP.items():
            if key.lower() in req_lower:
                hit_keys.extend(aliases)
        for c in _PLATFORM_CATALOG:
            if any(a.lower() in req_lower for a in c['aliases']) or \
                    c['name'].lower() in req_lower:
                hit_keys.append(c['key'])
        for key in hit_keys:
            _catalog_match(key, req_text)

        if hit_keys:
            continue

        # 目录无命中时，若环境允许则尝试公开权威网站检索
        results, attempted = _online_platform_search(
            f'{req_text} 官方 文档 昇腾 兼容')
        online_attempted = online_attempted or attempted
        if results:
            online_used = True
            for item in results:
                name = item['title'] or req_text
                if name in seen:
                    continue
                seen.add(name)
                matches.append({
                    'name': name,
                    'category': '公开网站检索结果',
                    'capabilities': [],
                    'match_status': 'needs_verification',
                    'official_url': item['url'],
                    'authoritative_source': item['domain'],
                    'ascend_note': '来自公开网页检索，需人工打开权威来源复核',
                    'requirement': req_text,
                    'evidence': f'在线检索命中：{item["title"]}',
                })
        else:
            unmatched.append(req_text)

    result['matches'] = matches
    result['unmatched'] = unmatched
    if online_used:
        result['search_mode'] = 'online_search_plus_authoritative_catalog'
        result['note'] = '平台匹配已结合在线公开网站检索与内置权威来源目录，仍需人工复核版本兼容性'
    elif online_attempted:
        result['search_mode'] = 'online_attempted_fallback_catalog'
        result['note'] = ('已尝试访问公开权威网站但当前网络不可达，'
                          '已回退到内置公开权威来源目录；未编造检索结果')
    else:
        result['search_mode'] = 'offline_authoritative_catalog'
        result['note'] = ('当前环境未启用/无法访问外网检索，'
                          '已基于内置公开权威来源目录匹配；具体兼容性建议人工在官网复核')
    if not matches:
        result['status'] = 'not_found'
        result['note'] += '；未匹配到已知平台，建议人工确认平台名称与部署环境'
    elif unmatched:
        result['status'] = 'partial'
    return result


# ============ 部署结论（几台什么机器部署几个什么模型） ============

def _hardware_unit_type(candidate):
    category = _as_text(candidate.get('category'))
    name = _as_text(candidate.get('name'))
    if '加速卡' in category or '模组' in category:
        return '加速卡'
    if 'superpod' in name.lower() or re.search(r'\bpod\b', name, re.I):
        return '超节点'
    if '超节点' in category and '服务器' not in category:
        return '超节点'
    return '服务器'


def _cards_per_unit(candidate):
    """返回 (单台卡数, 依据, 是否为估算)。"""
    config = _as_text(candidate.get('config'))
    interconnect = _as_text(candidate.get('intra_interconnect'))
    unit_type = _hardware_unit_type(candidate)
    for text in (config, interconnect):
        lower = text.lower()
        m = re.search(r'(\d+)\s*[*x×]\s*(?:ascend|nvidia|kunpeng|昇腾)', lower)
        if not m:
            m = re.search(r'(\d+)\s*(?:卡|p(?:\b|full|clos|mesh))', lower)
        if m:
            n = int(m.group(1))
            if 1 <= n <= 128:
                return n, f'按硬件参数（{text}）', False
    if unit_type == '加速卡':
        return 8, '按每台服务器 8 卡插槽估算', True
    return 8, '按昇腾服务器 8 卡整机估算', True


def _requested_counts(card, requirements, requirement_text):
    """从需求中提取总卡数或机器台数，返回 (卡数, 台数, 依据)。"""
    legacy = card.get('hardware') if isinstance(card.get('hardware'), dict) else {}
    cluster = _as_text(legacy.get('cluster_size'))
    if cluster:
        m = re.search(r'(\d+)', cluster)
        if m and int(m.group(1)) > 0:
            return int(m.group(1)), None, '需求明确集群规模'
    hw_text = ' '.join(requirements.get('hardware') or [])
    for text in (hw_text, requirement_text or ''):
        m_cards = re.search(r'(\d{1,4})\s*(?:卡|张)(?!\s*[A-Za-z])', text)
        if m_cards:
            n = int(m_cards.group(1))
            if 1 <= n <= 4096:
                return n, None, '需求明确集群卡数'
    for text in (hw_text, requirement_text or ''):
        m_machines = re.search(r'(\d{1,3})\s*台', text)
        if m_machines:
            n = int(m_machines.group(1))
            if 1 <= n <= 256:
                return None, n, '需求明确机器台数'
    return None, None, ''


def _find_model_candidate(raw, candidates):
    rn = _norm(raw)
    if not rn:
        return None
    for c in candidates or []:
        if not isinstance(c, dict):
            continue
        cn = _norm(c.get('name'))
        if not cn:
            continue
        if rn == cn or rn.startswith(cn) or cn.startswith(rn):
            return c
    return None


def _model_role(raw, record, index):
    text = (str(raw or '') + ' ' + str((record or {}).get('category') or '')).lower()
    if any(k in text for k in ('rerank', '重排', '排序')):
        return '重排模型'
    if any(k in text for k in ('embed', 'bge', '向量', 'retriev')):
        return '向量化模型'
    if any(k in text for k in ('ocr', '文档解析')):
        return '文档/OCR模型'
    category = str((record or {}).get('category') or '')
    if '多模态' in category:
        return '多模态模型'
    if '语音' in category:
        return '语音模型'
    if '代码' in category:
        return '代码模型'
    return '主推理模型' if index == 0 else '推理模型'


def _model_framework(record):
    fw = _as_text((record or {}).get('framework'))
    if 'vllm' in fw.lower():
        return 'vLLM'
    return 'vLLM-Ascend（优先）'


def _model_parameters(raw, record):
    params = _as_text((record or {}).get('parameters'))
    if params:
        return params
    m = re.search(r'(\d+(?:\.\d+)?)\s*([BM])\b', str(raw or ''), re.I)
    if m:
        return m.group(1) + m.group(2).upper()
    return ''


def _hardware_from_perf_record(record, base_dir):
    """当需求未指定硬件时，按性能数据库记录的硬件信息定位候选机型。

    仅当性能库硬件名与全球硬件库机型名称精确对应时沿用硬件库参数；
    否则保留性能库原始硬件名称与单机卡数，避免把相近型号误当成同一机型。
    """
    perf_hw = _as_text(record.get('hardware')) or _as_text(record.get('product'))
    if not perf_hw:
        return None
    perf_norm = _norm(perf_hw)
    global_hw = _load_json(base_dir, 'global-hardware.json') or []
    for h in global_hw:
        if not isinstance(h, dict) or not _is_ascend_hardware(h):
            continue
        name_norm = _norm(h.get('name'))
        if name_norm and (perf_norm == name_norm or perf_norm in name_norm or name_norm in perf_norm):
            return {
                'name': _as_text(h.get('name')),
                'category': _as_text(h.get('category')),
                'config': _as_text(h.get('config')),
                'memory': _hardware_spec(h),
                'form_factor': _as_text(h.get('formFactor')),
                'intra_interconnect': _as_text(h.get('intraInterconnect')),
                'source': 'data/global-hardware.json',
                '_perf_total_cards': _num(record.get('total_cards')),
                '_perf_product': _as_text(record.get('product')),
            }
    return {
        'name': perf_hw,
        'category': '服务器/超节点',
        'config': perf_hw,
        'memory': '',
        'form_factor': '',
        'intra_interconnect': '',
        'source': 'data/performance.json',
        '_perf_total_cards': _num(record.get('total_cards')),
        '_perf_product': _as_text(record.get('product')),
    }


def _perf_record_matches_models(record, models):
    if not models:
        return False
    record_model = _norm(record.get('model'))
    if not record_model:
        return False
    for m in models:
        mn = _norm(m.get('name'))
        if not mn:
            continue
        if mn in record_model or record_model.startswith(mn) or mn.startswith(record_model):
            return True
    return False


def _estimate_cards_from_perf(records, models, requirements):
    """用模型参数/并发/QPS/吞吐需求结合性能数据库记录推算所需卡数。"""
    perf_req = requirements.get('performance') or {}
    concurrency_req = _num(perf_req.get('concurrency'))
    qps_req = _num(perf_req.get('qps'))
    throughput_req = _num(perf_req.get('throughput'))
    ttft_req = _num(perf_req.get('ttft_ms'))
    numeric_requirement = any(v is not None for v in (
        concurrency_req, qps_req, throughput_req, ttft_req))

    evaluated = []
    for rec in records or []:
        if not isinstance(rec, dict) or not _perf_record_matches_models(rec, models):
            continue
        cards = _num(rec.get('total_cards'))
        if not cards or cards <= 0:
            continue
        rec_conc = _num(rec.get('concurrency'))
        rec_qps = _num(rec.get('qps'))
        rec_throughput = _num(rec.get('output_tps'))
        rec_per_card_tps = _num(rec.get('per_card_output_tps'))
        rec_ttft = _num(rec.get('ttft_ms'))

        factors = []
        needs = []
        if concurrency_req is not None:
            if not rec_conc or rec_conc <= 0:
                continue
            need = math.ceil(cards * concurrency_req / rec_conc)
            needs.append(need)
            factors.append(
                f'并发需求 {concurrency_req:g} ÷ 基线并发 {rec_conc:g} × 基线 {cards:g} 卡 → {need} 卡')
        if qps_req is not None:
            if not rec_qps or rec_qps <= 0:
                continue
            need = math.ceil(cards * qps_req / rec_qps)
            needs.append(need)
            factors.append(
                f'QPS 需求 {qps_req:g} ÷ 基线 QPS {rec_qps:g} × 基线 {cards:g} 卡 → {need} 卡')
        if throughput_req is not None:
            if rec_per_card_tps and rec_per_card_tps > 0:
                need = math.ceil(throughput_req / rec_per_card_tps)
                factors.append(
                    f'吞吐需求 {throughput_req:g} ÷ 单卡输出吞吐 {rec_per_card_tps:g} → {need} 卡')
            elif rec_throughput and rec_throughput > 0:
                need = math.ceil(cards * throughput_req / rec_throughput)
                factors.append(
                    f'吞吐需求 {throughput_req:g} ÷ 基线吞吐 {rec_throughput:g} × 基线 {cards:g} 卡 → {need} 卡')
            else:
                continue
            needs.append(need)
        if not needs:
            if numeric_requirement:
                continue
            need = math.ceil(cards)
            factors.append(f'性能数据库同模型基线：{cards:g} 卡（并发 {rec_conc or "—"}）')

        need_cards = max(1, max(needs) if needs else math.ceil(cards))
        ttft_ok = True
        if ttft_req is not None and rec_ttft is not None:
            ttft_ok = rec_ttft <= ttft_req * 1.05
            if not ttft_ok:
                factors.append(f'基线 TTFT {rec_ttft:g}ms 高于需求 {ttft_req:g}ms')
        score = _num(rec.get('score')) or 0
        evaluated.append({
            'cards': need_cards,
            'record': rec,
            'factors': factors,
            'ttft_ok': ttft_ok,
            'score': score,
        })
    if not evaluated:
        return None
    evaluated.sort(key=lambda x: (0 if x['ttft_ok'] else 1, -x['score'], x['cards']))
    best = evaluated[0]
    rec = best['record']
    return {
        'cards': best['cards'],
        'record': rec,
        'factors': best['factors'],
        'ttft_satisfied': best['ttft_ok'],
        'basis': '；'.join(best['factors']),
        'baseline_model': _as_text(rec.get('model')),
        'baseline_hardware': _as_text(rec.get('hardware')) or _as_text(rec.get('product')),
        'baseline_cards': _num(rec.get('total_cards')),
    }


def _deployment_model_brief(rec, matched=True):
    """为部署结论中的模型生成简要说明（厂商/适配状态/框架/硬件/匹配依据）。"""
    rec = rec if isinstance(rec, dict) else {}
    if not matched or not rec:
        return '未在昇腾模型适配清单命中，暂无部署文档；建议确认型号或安排迁移适配评估'
    bits = []
    if rec.get('developer'):
        bits.append(_as_text(rec.get('developer')))
    if rec.get('support_level'):
        bits.append(_as_text(rec.get('support_level')))
    if rec.get('framework'):
        bits.append('框架 ' + _as_text(rec.get('framework')))
    if rec.get('recommended_hardware'):
        bits.append('推荐硬件 ' + _as_text(rec.get('recommended_hardware')))
    reasons = [_as_text(x) for x in (rec.get('reasons') or []) if _as_text(x)]
    if reasons:
        bits.append('依据：' + '；'.join(reasons[:2]))
    brief = '，'.join(bits) if bits else '昇腾模型适配清单推荐型号'
    if not rec.get('doc_url'):
        brief += '；适配清单暂未提供部署文档链接'
    return brief


def build_deployment_conclusion(requirements, card, requirement_text,
                                hardware_matches, model_matches,
                                scenario_recommendations, performance_data,
                                base_dir=None):
    """基于匹配结果形成“几台什么机器部署几个什么模型”的部署结论。"""
    reqs = requirements if isinstance(requirements, dict) else {}
    card = card if isinstance(card, dict) else {}
    hw = hardware_matches if isinstance(hardware_matches, dict) else {}
    mm = model_matches if isinstance(model_matches, dict) else {}
    sr = scenario_recommendations if isinstance(scenario_recommendations, dict) else {}
    pd = performance_data if isinstance(performance_data, dict) else {}

    candidates = [c for c in hw.get('candidates') or [] if isinstance(c, dict)]
    # 优先整机/超节点；只有加速卡候选时再回退到加速卡
    machine_cand = next((c for c in candidates if _hardware_unit_type(c) != '加速卡'), None)
    if not machine_cand and candidates:
        machine_cand = candidates[0]

    # 性能推算仅需要模型名称，先构造轻量模型提示列表
    perf_records = [r for r in pd.get('records') or [] if isinstance(r, dict)]
    model_hints = []
    seen_hint = set()
    hint_targets = _to_list(reqs.get('model'), 6)
    hint_model_name = _as_text(card.get('model_name'))
    if hint_model_name and hint_model_name not in hint_targets:
        hint_targets.insert(0, hint_model_name)
    hint_candidates = [c for c in mm.get('candidates') or [] if isinstance(c, dict)]
    for raw in hint_targets:
        rec = _find_model_candidate(raw, hint_candidates)
        display = _as_text((rec or {}).get('name')) or _as_text(raw)
        key = _norm(display)
        if key and key not in seen_hint:
            seen_hint.add(key)
            model_hints.append({'name': display})

    # 需求未指定硬件时，允许用性能数据库基线中的硬件作为机型候选
    machine_from_perf = False
    if not machine_cand and hw.get('status') == 'not_requested' and perf_records:
        ordered_perf = sorted(perf_records, key=lambda r: -(_num(r.get('score')) or 0))
        for rec in ordered_perf:
            if not _perf_record_matches_models(rec, model_hints):
                continue
            cand = _hardware_from_perf_record(rec, base_dir)
            if cand:
                machine_cand = cand
                machine_from_perf = True
                break

    assumptions = []
    sources = []
    machine = None
    machine_count = None
    cards_per_machine = None
    required_cards = None
    installed_cards = None
    unit_type = ''
    cpm_estimated = False
    count_basis = ''
    perf_derived = False

    explicit_cards, explicit_machines, explicit_basis = _requested_counts(
        card, reqs, requirement_text)

    if machine_cand:
        unit_type = _hardware_unit_type(machine_cand)
        cards_per_machine, cpm_basis, cpm_estimated = _cards_per_unit(machine_cand)
        # 性能数据库伪候选若为单机记录，可直接采用记录卡数作为单机卡数
        perf_single_cards = _num(machine_cand.get('_perf_total_cards'))
        if '单机' in _as_text(machine_cand.get('_perf_product')) and perf_single_cards:
            cards_per_machine = int(perf_single_cards)
            cpm_basis = '按性能数据库单机基线卡数'
            cpm_estimated = False
        if cpm_estimated:
            assumptions.append(cpm_basis + '，需按机型配置确认')

        if explicit_cards or explicit_machines:
            required_cards = explicit_cards
            count_basis = explicit_basis
            if explicit_machines:
                machine_count = explicit_machines
                required_cards = explicit_machines * cards_per_machine
            else:
                machine_count = max(
                    1, (required_cards + cards_per_machine - 1) // cards_per_machine)
                if machine_count * cards_per_machine != required_cards:
                    assumptions.append(
                        f'按 {cards_per_machine} 卡/台向上取整为 {machine_count} 台，'
                        f'实际可用 {machine_count * cards_per_machine} 卡（需求 {required_cards} 卡）')
        else:
            estimate = _estimate_cards_from_perf(perf_records, model_hints, reqs)
            if estimate:
                perf_derived = True
                required_cards = estimate['cards']
                count_basis = (
                    f"基于性能数据库推算：{estimate['basis']}（基线模型 {estimate['baseline_model']}，"
                    f"硬件 {estimate['baseline_hardware']}）")
                machine_count = max(
                    1, (required_cards + cards_per_machine - 1) // cards_per_machine)
                if machine_count * cards_per_machine != required_cards:
                    assumptions.append(
                        f'按 {cards_per_machine} 卡/台向上取整为 {machine_count} 台，'
                        f'实际可用 {machine_count * cards_per_machine} 卡（推算需求 {required_cards} 卡）')
                assumptions.append(
                    '机器数量为基于模型参数/并发性能需求与性能数据库基线的推算值，'
                    '落地前需通过仿真或 POC 实测校准')
                if estimate.get('ttft_satisfied') is False:
                    assumptions.append('所选性能基线 TTFT 高于需求值，建议增加卡数或调整模型/并发后再仿真确认')
                sources.append('data/performance.json')
            else:
                assumptions.append(
                    '需求未明确卡数/台数，且性能数据库无匹配模型基线，无法推算机器数量；'
                    '请补充并发、QPS、吞吐或时延指标，或安排性能仿真')
        if machine_count is not None:
            installed_cards = machine_count * cards_per_machine
        machine = {
            'name': _as_text(machine_cand.get('name')),
            'category': _as_text(machine_cand.get('category')),
            'unit_type': unit_type,
            'config': _as_text(machine_cand.get('config')),
            'memory': _as_text(machine_cand.get('memory')),
            'form_factor': _as_text(machine_cand.get('form_factor')),
            'cards_per_machine': cards_per_machine,
            'machine_count': machine_count,
            'required_cards': required_cards,
            'installed_cards': installed_cards,
            'count_basis': count_basis or '需求未明确规格且性能数据库无法推算',
            'card_count_basis': cpm_basis,
            'source': _as_text(machine_cand.get('source')) or 'data/global-hardware.json',
        }
        sources.append('data/global-hardware.json')
        if machine_from_perf:
            sources.append('data/performance.json')
    else:
        if explicit_cards or explicit_machines:
            assumptions.append(
                f"需求已明确 {explicit_cards or explicit_machines} 卡/台规格，但未匹配到可用昇腾机型")
        elif hw.get('status') == 'not_requested':
            assumptions.append('需求未明确算力/硬件规格，且性能数据库无可用基线，暂无法确定机器型号与台数')
        else:
            assumptions.append(
                hw.get('note') or '未匹配到满足条件的昇腾机型，暂无法确定机器型号与台数')

    targets = _to_list(reqs.get('model'), 6)
    model_name = _as_text(card.get('model_name'))
    if model_name and model_name not in targets:
        targets.insert(0, model_name)
    models = []
    seen = set()
    model_candidates = [c for c in mm.get('candidates') or [] if isinstance(c, dict)]

    # 业务场景：优先取场景推荐中按角色命中的场景标签，否则回退到识别出的业务场景
    sr_recs = [r for r in sr.get('recommendations') or [] if isinstance(r, dict)]
    sr_scenarios = [_as_text(x) for x in (sr.get('requirement') or []) if _as_text(x)]
    if not sr_scenarios:
        sr_scenarios = [_as_text(x) for x in (sr.get('canonical_scenarios') or []) if _as_text(x)]
    if not sr_scenarios:
        sr_scenarios = [_as_text(x) for x in _to_list(reqs.get('scenario'), 6) if _as_text(x)]
    if not sr_scenarios:
        sr_scenarios = _extract_explicit_scenarios(requirement_text)
    if not sr_scenarios and requirement_text:
        sr_scenarios = _detect_scenarios(requirement_text)

    def _scenario_for_role(role_label, rec_hint=None):
        if isinstance(rec_hint, dict) and _as_text(rec_hint.get('scenario')):
            return _as_text(rec_hint.get('scenario'))
        for r in sr_recs:
            if _as_text(r.get('role')) == _as_text(role_label) and _as_text(r.get('scenario')):
                return _as_text(r.get('scenario'))
        if sr_scenarios:
            return '、'.join(dict.fromkeys(sr_scenarios))
        # 需求未描述业务场景（如仅指定模型）时，按模型角色给出默认业务场景
        default_scenes = {
            '主推理模型': '智能问答/通用对话',
            '推理模型': '推理',
            '向量化模型': '知识库/RAG',
            '重排模型': '知识库/RAG',
            '代码模型': '代码辅助',
            '文档/OCR模型': '文档处理',
            '多模态模型': '多模态',
            '语音模型': '语音',
        }
        return default_scenes.get(_as_text(role_label), '通用对话')

    for i, raw in enumerate(targets):
        rec = _find_model_candidate(raw, model_candidates)
        display = _as_text((rec or {}).get('name')) or _as_text(raw)
        key = _norm(display)
        if not key or key in seen:
            continue
        seen.add(key)
        role_label = _model_role(raw, rec, i)
        models.append({
            'name': display,
            'requested_as': _as_text(raw),
            'role': role_label,
            'scenario': _scenario_for_role(role_label),
            'matched': bool(rec),
            'framework': _model_framework(rec),
            'parameters': _model_parameters(raw, rec),
            'doc_url': _as_text((rec or {}).get('doc_url')),
            'brief': _deployment_model_brief(rec, bool(rec)),
            'instances': 1,
            'source': 'data/models.json',
        })
    scenario_fallback = False
    if not models:
        recs = [r for r in sr.get('recommendations') or [] if isinstance(r, dict)]
        if recs:
            scenario_fallback = True
            for rec in recs[:5]:
                rec_name = _as_text(rec.get('name'))
                rec_key = _norm(rec_name)
                if not rec_name or not rec_key or rec_key in seen:
                    continue
                seen.add(rec_key)
                fallback_role = _as_text(rec.get('role')) or _model_role('', rec, len(models))
                models.append({
                    'name': rec_name,
                    'requested_as': '',
                    'role': fallback_role,
                    'scenario': _as_text(rec.get('scenario')) or _scenario_for_role(fallback_role, rec),
                    'matched': False,
                    'framework': _model_framework(rec),
                    'parameters': _model_parameters('', rec),
                    'doc_url': _as_text(rec.get('doc_url')),
                    'brief': _deployment_model_brief(rec, True),
                    'instances': 1,
                    'source': 'data/models.json',
                })
            assumptions.append('需求未明确模型，暂以场景推荐候选模型作为起步建议，需客户确认')
        else:
            assumptions.append('需求未明确模型且未检索到场景推荐模型，暂无法确定部署模型')
    if models:
        sources.append('data/models.json')
    unmatched_models = [m['name'] for m in models
                        if not m.get('matched') and m.get('requested_as')]
    if unmatched_models:
        assumptions.append('模型未在昇腾适配清单命中：' + '、'.join(unmatched_models) +
                           '，需确认型号或安排迁移适配评估')

    # 为未适配的已知模型补充场景/适配清单推荐候选
    known_norms = {_norm(m.get('name')) for m in models}
    recommended_pool = []
    seen_pool = set()
    for rec in (list(sr.get('recommendations') or []) +
                list(mm.get('candidates') or [])):
        if not isinstance(rec, dict):
            continue
        name = _as_text(rec.get('name'))
        key = _norm(name)
        if not key or key in seen_pool or key in known_norms:
            continue
        seen_pool.add(key)
        role = _as_text(rec.get('role')) or _model_role(name, rec, 0)
        recommended_pool.append((name, role, rec))
        if len(recommended_pool) >= 8:
            break

    def _recommended_entries_for_model(model):
        role = _as_text(model.get('role'))
        if role in ('向量化模型', '重排模型', '代码模型', '多模态模型',
                    '语音模型', '文档/OCR模型'):
            ordered = ([x for x in recommended_pool if x[1] == role]
                       + [x for x in recommended_pool if x[1] != role])
        else:
            ordered = list(recommended_pool)
        out, seen_names = [], set()
        for name, r, rec in ordered:
            if name in seen_names:
                continue
            seen_names.add(name)
            out.append((name, r, rec))
            if len(out) >= 5:
                break
        return out

    for m in models:
        if m.get('matched'):
            m['adapt_status'] = 'matched'
            m['recommended_models'] = []
            m['recommended_model_details'] = []
        elif scenario_fallback or not m.get('requested_as'):
            m['adapt_status'] = 'recommended'
            m['recommended_models'] = []
            m['recommended_model_details'] = []
        else:
            m['adapt_status'] = 'unmatched'
            entries = _recommended_entries_for_model(m)
            m['recommended_models'] = [name for name, _, _ in entries]
            m['recommended_model_details'] = [{
                'name': name,
                'role': role,
                'doc_url': _as_text(rec.get('doc_url')),
                'brief': _deployment_model_brief(rec, True),
            } for name, role, rec in entries]
            if not m.get('brief'):
                m['brief'] = _deployment_model_brief(None, False)
    if pd.get('simulation_suggested'):
        assumptions.append('性能数据库无匹配基线，建议用显存/性能仿真及 POC 实测校准最终配置')
    sources = list(dict.fromkeys(sources))

    model_brief = '、'.join(f"{m['name']}（{m['role']}）" for m in models)
    if machine and machine_count and models:
        if unit_type == '加速卡':
            machine_brief = (
                f"{machine_count} 台服务器配置 {installed_cards} 张 {machine['name']} 加速卡"
                f"（按 {cards_per_machine} 卡/台估算）")
        else:
            machine_brief = (
                f"{machine_count} 台 {machine['name']}（{cards_per_machine} 卡/台，"
                f"共 {installed_cards} 卡）")
            if required_cards and installed_cards > required_cards:
                if perf_derived:
                    machine_brief += f"，推算需 {required_cards} 卡"
                else:
                    machine_brief += f"，满足 {required_cards} 卡需求"
        headline = f"建议 {machine_brief}，部署 {len(models)} 个模型：{model_brief}"
        core_gap = (cpm_estimated or perf_derived or scenario_fallback
                    or bool(unmatched_models))
        status = 'partial' if core_gap else 'ready'
    elif machine and models:
        status = 'partial'
        headline = (f"推荐机型 {machine['name']}，但台数待确认（需求未明确规格且性能数据库无法推算）；"
                    f"已识别 {len(models)} 个模型：{model_brief}")
    elif machine and machine_count:
        status = 'pending'
        headline = (f"建议 {machine_count} 台 {machine['name']}（{cards_per_machine} 卡/台，"
                    f"共 {installed_cards} 卡），但暂未识别到要部署的模型")
    elif machine:
        status = 'pending'
        headline = f"推荐机型 {machine['name']}，但台数与模型均待确认"
    elif models:
        status = 'pending'
        headline = f"待确认机器型号与台数，已识别 {len(models)} 个模型：{model_brief}"
    else:
        status = 'pending'
        headline = '暂无法形成部署结论：请补充算力规格（机型/卡数）和要部署的模型'

    return {
        'status': status,
        'headline': headline,
        'machine': machine,
        'machine_count': machine_count,
        'total_cards': installed_cards,
        'required_cards': required_cards,
        'models': models,
        'model_count': len(models),
        'assumptions': list(dict.fromkeys(assumptions)),
        'sources': sources,
        'note': '部署结论基于需求拆解与真实硬件/模型/性能数据匹配生成；未明确项需结合仿真或 POC 复核',
    }


# ============ 聚合入口 ============

def match_all(requirements, card, requirement_text, base_dir=None):
    """执行硬件、模型、场景、性能与平台匹配，返回结构化结果。"""
    base_dir = base_dir or str(BASE_DIR_DEFAULT)
    perf_data = _load_json(base_dir, 'performance.json') or {}
    perf_items = perf_data.get('items') if isinstance(perf_data, dict) else perf_data

    model_matches = match_models(requirements, card, requirement_text, base_dir)
    explicit_model_names = [c.get('name') for c in model_matches.get('candidates') or []]
    hardware_matches = match_hardware(
        requirements, card, requirement_text, base_dir,
        model_candidates=model_matches.get('candidates'), perf_items=perf_items)
    scenario_recommendations = recommend_models_by_scenario(
        requirements, base_dir,
        explicit_model_names=requirements.get('model') or explicit_model_names,
        requirement_text=requirement_text)
    performance_data = query_performance(
        requirements, card, requirement_text, base_dir,
        hardware_matches=hardware_matches, model_matches=model_matches)
    platform_matches = match_platforms(requirements, requirement_text, base_dir)
    deployment_conclusion = build_deployment_conclusion(
        requirements, card, requirement_text, hardware_matches, model_matches,
        scenario_recommendations, performance_data, base_dir=base_dir)

    return {
        'deployment_conclusion': deployment_conclusion,
        'hardware_matches': hardware_matches,
        'model_matches': model_matches,
        'platform_matches': platform_matches,
        'performance_data': performance_data,
        'simulation_suggested': bool(performance_data.get('simulation_suggested')),
        'scenario_recommendations': scenario_recommendations,
        'sources': {
            'hardware': 'data/global-hardware.json（筛选华为昇腾）',
            'models': 'data/models.json（昇腾模型适配清单）',
            'performance': 'data/performance.json（昇腾推理性能基线）',
            'platforms': '内置公开权威来源目录（可配置在线检索）',
        },
    }
