"""
端到端 Agent 编排器 — 将「需求解析 → 技术建议书 → 报价编制 → 作战包打包」
四个步骤串联成完整的端到端流水线。

依赖：
- server.py 中已有的 _call_llm_json, load_quote_services, _build_quote_from_codes
- doc_generator.py 的文档生成函数
- battlepack_index.json 作战包索引
"""

import json
import datetime
import tempfile
import os
import re
from pathlib import Path

BASE_DIR_DEFAULT = Path(__file__).resolve().parent.parent.parent
TEMPLATES_DIR = BASE_DIR_DEFAULT / 'data' / 'templates'


# ============ 模板加载（知识层） ============

def load_template(name: str, base_dir: str = None) -> str:
    """读取 data/templates/ 下的模板文件，返回去掉 YAML frontmatter 的正文。

    模板文件是知识层资产，业务人员可直接编辑章节与固定条款，无需改代码。
    文件缺失时返回空字符串，调用方回退到内置结构。
    """
    base = Path(base_dir) if base_dir else BASE_DIR_DEFAULT
    path = base / 'data' / 'templates' / name
    try:
        text = path.read_text(encoding='utf-8')
    except (FileNotFoundError, OSError):
        return ''
    # 去掉 YAML frontmatter
    if text.startswith('---'):
        parts = text.split('---', 2)
        if len(parts) >= 3:
            text = parts[2]
    return text.strip()


def parse_proposal_template(name: str, base_dir: str = None) -> dict:
    """解析建议书模板，抽出章节标题与写作要求。

    Returns:
        {'sections': [{'title': '1. 项目背景与需求分析', 'req': '...'}],
         'clauses': [{'title': '7. 服务边界与假设条件', 'lines': ['- ...']}]}
    """
    text = load_template(name, base_dir)
    if not text:
        return {'sections': [], 'clauses': []}
    sections, clauses = [], []
    # 按 "# 章节" / "# 固定条款" 分区
    chapter_part = text
    clause_part = ''
    m = re.search(r'^#\s*固定条款\s*$', text, re.M)
    if m:
        chapter_part = text[:m.start()]
        clause_part = text[m.end():]

    def _collect(block):
        out = []
        cur = None
        for line in block.split('\n'):
            h = re.match(r'^##\s+(.+)$', line.strip())
            if h:
                if cur:
                    out.append(cur)
                cur = {'title': h.group(1).strip(), 'req': '', 'lines': []}
                continue
            if cur is None:
                continue
            s = line.strip()
            if not s:
                continue
            if s.startswith('>'):
                cur['req'] += s.lstrip('>').strip() + ' '
            else:
                cur['lines'].append(s)
        if cur:
            out.append(cur)
        return out

    sections = _collect(chapter_part)
    clauses = _collect(clause_part)
    return {'sections': sections, 'clauses': clauses}


def fill_placeholders(text: str, values: dict) -> str:
    """替换模板中的 {{key}} 占位符。"""
    out = text or ''
    for k, v in (values or {}).items():
        out = out.replace('{{' + k + '}}', str(v if v is not None else ''))
    return out



# ============ 步骤1：需求解析 ============

# 行业列表
INDUSTRIES = ['金融', '政务', '运营商', '能源', '制造', '教育', '医疗', '互联网', '其他']

# 服务类型列表
SERVICE_TYPES = ['POC验证', '部署实施', '模型迁移', '性能调优', '运维维护', '升级服务', '知识库搭建']


# 意图枚举与阶段枚举
INTENTS = ['技术交流', 'POC验证', '部署实施', '模型迁移', '性能调优',
           '知识库搭建', '运维维护', '报价评估', '选型对比', '需求澄清', '其他']
INTENT_STAGES = ['需求澄清', '方案评估', 'POC验证', '实施交付', '运维运营', '商务评估']

# 关键词兜底：LLM 未返回有效意图时用于识别主/次意图
_INTENT_KEYWORDS = [
    ('POC验证', ('poc', '验证', '试点', '测试', '评估')),
    ('模型迁移', ('迁移', '移植', '模型转换')),
    ('性能调优', ('调优', '优化', '性能', '压测', '吞吐', '时延', '加速')),
    ('知识库搭建', ('知识库', 'rag', '检索增强')),
    ('运维维护', ('运维', '监控', '巡检', '维护', '升级')),
    ('部署实施', ('部署', '上线', '实施', '搭建', '环境准备')),
    ('报价评估', ('报价', '预算', '成本', '商务', '费用', '多少钱')),
    ('选型对比', ('选型', '对比', '机型', '硬件推荐')),
    ('技术交流', ('交流', '方案', '咨询', '介绍', '汇报')),
]

_INTENT_STAGE_MAP = {
    'POC验证': 'POC验证',
    '部署实施': '实施交付',
    '模型迁移': '实施交付',
    '性能调优': '实施交付',
    '知识库搭建': '实施交付',
    '运维维护': '运维运营',
    '报价评估': '商务评估',
    '技术交流': '方案评估',
    '选型对比': '方案评估',
    '需求澄清': '需求澄清',
    '其他': '方案评估',
}

_INTENT_ACTION_MAP = {
    'POC验证': '制定POC验证方案与测试计划',
    '部署实施': '生成部署实施方案与工作量报价',
    '模型迁移': '评估模型迁移路径与适配方案',
    '性能调优': '制定性能调优与压测方案',
    '知识库搭建': '规划知识库/RAG方案与实施范围',
    '运维维护': '明确运维范围与SLA服务项',
    '报价评估': '生成服务建议书与报价单',
    '选型对比': '输出模型与硬件选型对比建议',
    '技术交流': '生成技术建议书并安排方案交流',
    '需求澄清': '补充关键信息后再生成方案',
    '其他': '补充需求细节后确认服务范围',
}


def _as_text(value):
    if value is None:
        return ''
    return str(value).strip()


def _str_list(value, limit=8):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        s = _as_text(item)
        if s and s not in out:
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _fallback_summary(card: dict) -> str:
    """LLM 未给出有效摘要时，用结构化字段稳定拼装 20 字内摘要。"""
    industry = _as_text(card.get('industry'))
    model = _as_text(card.get('model_name'))
    types = card.get('service_types') or []
    service = _as_text(types[0]) if isinstance(types, list) and types else ''
    candidates = []
    if industry and model and service:
        candidates.append(f'{industry}{model}{service}')
    if model and service:
        candidates.append(f'{model}{service}')
    if industry and service:
        candidates.append(f'{industry}{service}')
    if service:
        candidates.append(f"{industry or '客户'}{service}")
    if model:
        candidates.append(f'{model}需求')
    if industry:
        candidates.append(f'{industry}AI使能需求')
    candidates.append('客户AI使能需求')
    for cand in candidates:
        cand = re.sub(r'\s+', '', cand)
        if cand and len(cand) <= 20:
            return cand
    return re.sub(r'\s+', '', candidates[0])[:20]


def _cluster_text(value) -> str:
    s = _as_text(value)
    if not s:
        return ''
    return s if '卡' in s else s + '卡'


def _fallback_summary_detail(card: dict, requirement: str) -> str:
    """LLM 未给出详细摘要时，按已识别字段拼装 2-3 句说明。"""
    parts = []
    industry = _as_text(card.get('industry'))
    if industry:
        parts.append(f'{industry}行业客户')
    types = _str_list(card.get('service_types'))
    if types:
        parts.append('服务范围包括' + '、'.join(types))
    model = _as_text(card.get('model_name'))
    if model:
        parts.append(f'涉及模型 {model}')
    hw = card.get('hardware') or {}
    npu = _as_text(hw.get('npu'))
    cluster = _cluster_text(hw.get('cluster_size'))
    if npu or cluster:
        hw_text = npu or '昇腾NPU'
        if cluster:
            hw_text += f' × {cluster}'
        parts.append(f'算力配置为 {hw_text}')
    tw = _as_text(card.get('time_window'))
    if tw:
        parts.append(f'期望交付周期 {tw}')
    if not parts:
        return _as_text(requirement)[:160]
    return '；'.join(parts) + '。'


def _rule_intent(requirement: str, card: dict) -> dict:
    """关键词规则识别意图，作为 LLM 结果的校验与兜底。"""
    text = (requirement or '').lower()
    matched = []
    for intent, keywords in _INTENT_KEYWORDS:
        if any(kw.lower() in text for kw in keywords):
            matched.append(intent)
    if matched:
        primary = matched[0]
        secondary = matched[1:3]
        confidence = 0.65
    elif len((requirement or '').strip()) < 30:
        primary, secondary, confidence = '需求澄清', [], 0.45
    else:
        primary, secondary, confidence = '技术交流', [], 0.55
    return {
        'primary': primary,
        'secondary': secondary,
        'confidence': confidence,
        'stage': _INTENT_STAGE_MAP.get(primary, '方案评估'),
        'next_action': _INTENT_ACTION_MAP.get(primary, _INTENT_ACTION_MAP['其他']),
    }


def _missing_slots(card: dict, extra=None) -> list:
    """列出影响方案/报价的关键缺失字段，统一用业务字段名展示。"""
    hw = card.get('hardware') or {}
    checks = [
        ('行业', card.get('industry')),
        ('服务类型', card.get('service_types')),
        ('模型', card.get('model_name')),
        ('NPU型号', hw.get('npu')),
        ('集群规模', hw.get('cluster_size')),
        ('交付周期', card.get('time_window')),
    ]
    missing = [label for label, val in checks if not val]
    for item in _str_list(extra, 6):
        if item not in missing:
            missing.append(item)
    return missing[:8]


def _normalize_intent(raw_intent, requirement: str, card: dict) -> dict:
    """校验 LLM 意图结果；不合法字段回退到规则识别。"""
    raw = raw_intent if isinstance(raw_intent, dict) else {}
    rule = _rule_intent(requirement, card)
    primary = _as_text(raw.get('primary'))
    used_llm = primary in INTENTS
    if not used_llm:
        primary = rule['primary']

    secondary = [s for s in _str_list(raw.get('secondary'), 4)
                 if s in INTENTS and s != primary]
    if not secondary and not used_llm:
        secondary = [s for s in rule['secondary'] if s != primary][:2]

    confidence = rule['confidence']
    if used_llm:
        try:
            confidence = float(raw.get('confidence'))
            if confidence != confidence:  # NaN
                raise ValueError
            confidence = max(0.0, min(1.0, confidence))
        except (TypeError, ValueError):
            confidence = 0.8

    stage = _as_text(raw.get('stage'))
    if stage not in INTENT_STAGES:
        stage = _INTENT_STAGE_MAP.get(primary, '方案评估')
    next_action = _as_text(raw.get('next_action')) or _INTENT_ACTION_MAP.get(
        primary, _INTENT_ACTION_MAP['其他'])
    missing = _missing_slots(card, raw.get('missing_slots'))
    needs_clarification = bool(raw.get('needs_clarification')) or \
        primary == '需求澄清' or confidence < 0.5 or len(missing) >= 3
    return {
        'primary': primary,
        'secondary': secondary[:3],
        'confidence': round(confidence, 2),
        'stage': stage,
        'next_action': next_action,
        'missing_slots': missing,
        'needs_clarification': needs_clarification,
    }


def _normalize_summary(raw_summary, card: dict, requirement: str) -> str:
    summary = _as_text(raw_summary).strip('"“”\'')
    summary = re.sub(r'\s+', ' ', summary).strip()
    if not summary or summary in ('null', 'None'):
        return _fallback_summary(card)
    return summary[:20]


def _normalize_summary_detail(raw_detail, card: dict, requirement: str) -> str:
    detail = _as_text(raw_detail)
    if len(detail) < 8 or detail in ('null', 'None'):
        detail = _fallback_summary_detail(card, requirement)
    return detail[:240]


def _llm_match_scenarios(requirement_text: str, card: dict, requirements: dict,
                         call_llm_fn, cfg: dict) -> list:
    """调用大模型从需求中提取并匹配业务场景，用于后续按场景做模型选型推荐。

    失败或无结果时返回空列表，由上层回退到已解析的场景/规则识别结果。
    """
    context_parts = []
    if requirement_text:
        context_parts.append('【需求原文】\n' + requirement_text[:4000])
    summary_detail = _as_text(card.get('summary_detail'))
    if summary_detail:
        context_parts.append('【需求摘要】\n' + summary_detail)
    key_points = []
    if isinstance(card.get('key_points'), list):
        key_points = [_as_text(x) for x in card.get('key_points')[:5] if _as_text(x)]
    if key_points:
        context_parts.append('【关键要点】\n' + '；'.join(key_points))
    req_scenarios = [str(x) for x in (requirements.get('scenario') or []) if str(x).strip()]
    req_business = [str(x) for x in (requirements.get('business') or []) if str(x).strip()]
    req_models = [str(x) for x in (requirements.get('model') or []) if str(x).strip()]
    if req_scenarios:
        context_parts.append('【初判场景】' + '、'.join(req_scenarios))
    if req_business:
        context_parts.append('【业务/合规要求】' + '、'.join(req_business[:5]))
    if req_models:
        context_parts.append('【需求模型】' + '、'.join(req_models[:5]))

    system_prompt = (
        '你是昇腾AI使能服务的售前需求分析师，负责识别客户需求对应的业务场景。\n'
        '请从需求原文（及摘要、关键要点）中提取真实业务场景，并匹配到最接近的标准场景类别；'
        '当需求未直接写明场景但描述了用途时，请据用途推断场景。\n'
        '标准场景参考：智能客服、知识库/RAG、金融风控、政务问答、文档审核、代码辅助、'
        '多模态、OCR、语音、翻译、推理、内容生成、医疗健康、行业助手、智能问答。\n'
        '规则：\n'
        '1. 场景名称优先采用需求原文中的具体业务场景表述（如“智能客服”“保险理赔审核”“政务问答”），'
        '若与标准场景等价则使用标准场景名；\n'
        '2. 不要输出模型名、硬件名、部署动作等非业务场景内容；\n'
        '3. 最多输出 4 个场景，按相关性从高到低排序；没有业务场景时返回空数组；\n'
        '4. 只输出一个 JSON 对象，不要输出 Markdown 代码块或解释文字。\n'
        '输出格式：{"scenarios": ["场景1", "场景2"], "canonical_scenarios": ["标准场景1"]}'
    )
    user_prompt = '\n\n'.join(context_parts) if context_parts else ''
    if not user_prompt:
        return []
    try:
        result = call_llm_fn(system_prompt, user_prompt, cfg)
    except Exception:
        return []
    if not isinstance(result, dict):
        return []
    raw_list = result.get('scenarios')
    if not isinstance(raw_list, list):
        raw_list = result.get('canonical_scenarios')
    if not isinstance(raw_list, list):
        return []
    out = []
    for item in raw_list:
        name = item.get('name') if isinstance(item, dict) else item
        name = _as_text(name).strip()
        if not name or len(name) > 30:
            continue
        if name not in out:
            out.append(name)
        if len(out) >= 4:
            break
    return out


def _llm_recommend_models(requirement_text: str, requirements: dict, scenarios: list,
                          matching: dict, call_llm_fn, cfg: dict) -> list:
    """调用大模型基于业务场景从昇腾模型适配清单候选中做模型选型推荐。"""
    sr = matching.get('scenario_recommendations') or {}
    mm = matching.get('model_matches') or {}
    candidates = []
    seen = set()

    def _add_candidate(rec, default_role='主推理模型'):
        if not isinstance(rec, dict):
            return
        name = _as_text(rec.get('name'))
        if not name:
            return
        key = re.sub(r'[^a-z0-9\u4e00-\u9fa5]+', '', name.lower())
        if not key or key in seen:
            return
        seen.add(key)
        candidates.append({
            'name': name,
            'role': _as_text(rec.get('role')) or default_role,
            'scenario': _as_text(rec.get('scenario')),
            'developer': _as_text(rec.get('developer')),
            'support_level': _as_text(rec.get('support_level') or rec.get('supportLevel')),
            'recommended_hardware': _as_text(rec.get('recommended_hardware') or rec.get('recommendedHardware')),
            'parameters': _as_text(rec.get('parameters')),
            'framework': _as_text(rec.get('framework')),
            'doc_url': _as_text(rec.get('doc_url') or rec.get('docUrl')),
        })

    for rec in sr.get('recommendations') or []:
        _add_candidate(rec)
    for rec in mm.get('candidates') or []:
        _add_candidate(rec)
    if not candidates:
        return []

    scenario_list = [_as_text(x) for x in (scenarios or []) if _as_text(x)]
    if not scenario_list:
        scenario_list = [_as_text(x) for x in (sr.get('canonical_scenarios') or []) if _as_text(x)]
    scenario_text = '、'.join(dict.fromkeys(scenario_list)) or '待识别'

    cand_lines = []
    for i, c in enumerate(candidates[:40], 1):
        parts = [c['name']]
        if c['role']:
            parts.append('角色:' + c['role'])
        if c['scenario']:
            parts.append('适配场景:' + c['scenario'])
        if c['support_level']:
            parts.append('适配状态:' + c['support_level'])
        if c['recommended_hardware']:
            parts.append('推荐硬件:' + c['recommended_hardware'])
        cand_lines.append(f'{i}. ' + ' | '.join(parts))

    req_excerpt = (requirement_text or '')[:3000]
    user_prompt = (
        '【业务场景】' + scenario_text + '\n\n'
        '【需求原文】\n' + req_excerpt + '\n\n'
        '【候选模型（来自昇腾模型适配清单，只能从中选择）】\n' + '\n'.join(cand_lines)
    )
    system_prompt = (
        '你是昇腾AI使能服务的售前模型选型专家。请根据业务场景和需求，从候选模型中为每个业务场景／模型角色'
        '选择最合适的部署模型，并说明推荐理由。\n'
        '规则：\n'
        '1. 只能从候选模型列表中选择，模型名称必须与列表完全一致；\n'
        '2. 针对不同业务场景分别选型，同一模型可用于多个场景，但需按场景说明理由；\n'
        '3. 多角色场景按角色分别选型（如知识库/RAG 需主推理、向量化、重排模型，文档处理需 OCR 与主推理模型）；\n'
        '4. 优先选择适配状态为已支持/已适配、推理框架优先 vLLM 的模型；\n'
        '5. 最多输出 8 条推荐；若业务场景未明确，可结合需求用途给出主推理推荐；\n'
        '6. 只输出一个 JSON 对象，不要输出 Markdown 代码块或解释文字。\n'
        '输出格式：{"recommendations":[{"scenario":"业务场景","role":"模型角色","model":"候选模型名","reason":"推荐理由"}]}'
    )
    try:
        result = call_llm_fn(system_prompt, user_prompt, cfg)
    except Exception:
        return []
    if not isinstance(result, dict):
        return []
    raw_items = result.get('recommendations')
    if not isinstance(raw_items, list):
        return []

    # 加载适配清单用于兜底匹配LLM选出的模型全称
    models_index = {}
    try:
        models_data = json.loads((BASE_DIR_DEFAULT / 'data' / 'models.json').read_text(encoding='utf-8'))
        for m in models_data if isinstance(models_data, list) else []:
            if isinstance(m, dict) and m.get('name'):
                key = re.sub(r'[^a-z0-9\u4e00-\u9fa5]+', '', str(m['name']).lower())
                models_index.setdefault(key, m)
    except Exception:
        models_index = {}

    by_key = {}
    for c in candidates:
        by_key[re.sub(r'[^a-z0-9\u4e00-\u9fa5]+', '', c['name'].lower())] = c

    out = []
    seen_out = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        name = _as_text(item.get('model') or item.get('name'))
        if not name:
            continue
        key = re.sub(r'[^a-z0-9\u4e00-\u9fa5]+', '', name.lower())
        cand = by_key.get(key)
        if not cand:
            raw_model = models_index.get(key)
            if raw_model:
                cand = {
                    'name': _as_text(raw_model.get('name')),
                    'role': _as_text(item.get('role')) or '主推理模型',
                    'scenario': _as_text(item.get('scenario')),
                    'developer': _as_text(raw_model.get('developer')),
                    'support_level': _as_text(raw_model.get('supportLevel')),
                    'recommended_hardware': _as_text(raw_model.get('recommendedHardware')),
                    'parameters': _as_text(raw_model.get('parameters')),
                    'framework': _as_text(raw_model.get('framework')),
                    'doc_url': _as_text(raw_model.get('docUrl')),
                }
            else:
                continue
        scenario_val = _as_text(item.get('scenario')) or scenario_text
        out_key = (key, scenario_val)
        if out_key in seen_out:
            continue
        seen_out.add(out_key)
        role_val = _as_text(item.get('role')) or cand.get('role') or '主推理模型'
        reason = _as_text(item.get('reason'))
        out.append({
            'id': '',
            'name': cand['name'],
            'category': '',
            'developer': cand.get('developer') or '',
            'parameters': cand.get('parameters') or '',
            'architecture': '',
            'support_level': cand.get('support_level') or '',
            'framework': cand.get('framework') or '',
            'min_hardware': '',
            'recommended_hardware': cand.get('recommended_hardware') or '',
            'cann_version': '',
            'inference_perf': '',
            'tags': [],
            'doc_url': cand.get('doc_url') or '',
            'source': 'data/models.json',
            'match_type': 'llm',
            'reasons': [reason] if reason else ['大模型基于业务场景选型推荐'],
            'role': role_val,
            'scenario': scenario_val,
        })
        if len(out) >= 8:
            break
    return out


def analyze_requirement(requirement_text: str, call_llm_fn, cfg: dict) -> dict:
    """解析客户需求，输出结构化需求卡片（含摘要与意图识别）

    Args:
        requirement_text: 客户需求文本
        call_llm_fn: _call_llm_json 函数引用
        cfg: 报价器配置 dict

    Returns:
        {
            "card": {
                "industry": "金融",
                "service_types": ["部署实施", "POC验证"],
                "model_name": "DeepSeek-R1",
                "hardware": {"npu": "Ascend 910B", "cluster_size": 8},
                "time_window": "2周",
                "key_points": ["模型推理部署", "集群环境搭建"],
                "summary": "一句话需求摘要",
                "summary_detail": "2-3句详细摘要",
                "intent": {
                    "primary": "POC验证",
                    "secondary": ["部署实施"],
                    "confidence": 0.86,
                    "stage": "POC验证",
                    "next_action": "制定POC验证方案与测试计划",
                    "missing_slots": ["交付周期"],
                    "needs_clarification": false
                }
            }
        }
    """
    system_prompt = (
        '你是昇腾AI使能服务的售前需求分析师。你会收到客户需求文本，以及可能附带的需求文档内容'
        '（文档可能来自 Word/PDF/Excel/PPT，含表格、页眉页脚、目录、模板条款、公司介绍、资质业绩、'
        '联系方式、免责声明、占位符、示例、历史版本或多项目信息，内容可能杂乱甚至相互重复）。\n'
        '请从全部输入中识别“本次真实需求”并完成需求拆解与结构化提取，忽略与当前需求无关的噪声。'
        '只输出一个 JSON 对象，不要输出 Markdown 代码块、注释或任何解释文字。\n'
        '\n'
        '【识别与去噪规则】\n'
        '1. 先找核心信息区：优先阅读“项目名称/项目概况/建设目标/需求清单/技术规格/交付要求/验收要求”'
        '等标题、字段标签、表格键值对、带编号的需求条目；正文叙述与标题/表格冲突时，优先采用'
        '明确、具体、可执行的字段或技术规格表。\n'
        '2. 忽略噪声：页眉页脚、目录、页码、水印、免责声明、法律商务条款（付款/违约/保密模板）、'
        '公司简介、资质业绩、联系人/电话/邮箱/地址、模板示例、占位符（如 XX、某某、示例、待定）、'
        '与当前项目无关的历史项目/案例/厂商对比。\n'
        '3. 区分角色：客户只认采购人/建设单位/业主/需求方/甲方/客户；不要把文档作者、招标代理、'
        '集成商、供应商、厂商、模板公司、联系人姓名当作客户。\n'
        '4. 区分需求与背景：只把客户明确要求适配、部署、使用、验证或必须满足的内容写入需求；'
        '背景介绍、愿景口号、厂商推荐、示例配置不要当成硬性要求。模型/平台/硬件若只是案例、'
        '竞品对比或“可参考”举例，不写入客户要求；无法判断是否必需时写入 business 的说明或'
        'missing_slots，不要臆造。\n'
        '5. 多值去重：同一字段多处出现时，保留所有不重复的有效值；数值指标有冲突时，优先采用'
        '“需求清单/技术规格/验收指标”中的明确值，不要自行取平均或编造；仍无法判断时在 '
        'missing_slots 标注“指标冲突待确认”。文档含多个独立项目且无法判断主项目时，抽取最主要的'
        '一个项目，并在 missing_slots 标注“存在多项目待确认”。\n'
        '\n'
        '【字段抽取规则】\n'
        'JSON 格式：\n'
        '{\n'
        '  "industry": "客户所属行业，从以下枚举中选择：' + '、'.join(INDUSTRIES) + '，不确定返回 null",\n'
        '  "service_types": ["需要的服务类型数组，从以下枚举选择：' + '、'.join(SERVICE_TYPES) +
        '，可多项；只选文档明确要求的动作"],\n'
        '  "project": {\n'
        '    "name": "项目名称：优先取原文明确的项目名称；未明确时按“客户主体+核心场景”概括简洁'
        '项目名（不超过25字）。禁止把服务方案名（如“基于昇腾的大模型AI使能服务方案”）、POC/验证/测试等'
        '临时事项、模板占位符当项目名；不要编造客户或行业信息",\n'
        '    "customer_name": "客户名称：取采购人/建设单位/业主/需求方/甲方全称；原文只给称谓时保留'
        '原文称谓（如“某市大数据局”“百信客户”），不要截断或补全原文未提及的主体后缀；不要把厂商、'
        '集成商、联系人、模板示例公司当客户"\n'
        '  },\n'
        '  "model_name": "客户明确要求部署/使用/适配的主模型名称（保留原始大小写与版本号，如 '
        'DeepSeek-R1、Qwen2.5-7B）；未明确返回 null",\n'
        '  "hardware": {\n'
        '    "npu": "涉及的NPU/算力芯片型号（如 Ascend 910B/910B4/910C、Atlas 800I A2），未明确返回 null",\n'
        '    "cluster_size": "集群规模（卡数，数字或原文数量描述），未明确返回 null"\n'
        '  },\n'
        '  "time_window": "交付周期/时间窗口（如 2周、3个月），未明确返回 null",\n'
        '  "requirements": {\n'
        '    "project_name": "项目名称（必须与 project.name 完全一致）",\n'
        '    "customer_name": "客户名称（必须与 project.customer_name 完全一致）",\n'
        '    "hardware": ["算力/硬件要求：逐项列出 NPU/芯片型号、显存容量、服务器或加速卡形态、集群卡数、'
        '训练/推理用途、精度（FP16/W8A8/INT8/INT4）等；只填明确要求，不要把背景里的现有设备或示例配置当要求"],\n'
        '    "model": ["模型要求：只填明确的模型名称/系列、参数量、embedding/rerank 等模型角色；不要把'
        '动作描述拼入模型名，不要把竞品或示例模型写入"],\n'
        '    "platform": ["平台要求：只填客户明确要求适配或使用的具体平台/操作系统/云平台/推理引擎/'
        '容器中间件名称（如 Dify、RAGFlow、ModelArts、华为云 Stack、openEuler、Kylin、统信 UOS、'
        'Kubernetes、Docker、vLLM、MindStudio、CANN）；不要把“大模型平台/知识库平台/推理平台”等泛化词'
        '或服务方案名称写入；无明确平台返回空数组"],\n'
        '    "business": ["业务与合规要求：只填 QPS/并发/时延/吞吐/可用性/准确率/数据不出域/私有化/等保/'
        '信创/多租户等约束，以及无法归入 performance 数值字段的指标说明；不要重复服务项动作"],\n'
        '    "scenario": ["业务场景要求：提取具体场景名称（如 智能客服、金融风控、RAG知识库、政务问答、'
        '文档审核、代码辅助、多模态、OCR、语音等）；不要把“AI使能/大模型/智能化”等泛化词当场景"],\n'
        '    "performance": {"qps": null, "concurrency": null, "input_len": null, "output_len": null, '
        '"ttft_ms": null, "throughput": null},\n'
        '    "delivery": "交付周期/时间窗口（与 time_window 保持一致）"\n'
        '  },\n'
        '  "key_points": ["关键需求要点列表，3-5项，只写核心需求，不抄文档噪声或整段原文"],\n'
        '  "summary": "一句话需求摘要（20字以内，必须包含客户对象与核心动作，不要空泛）",\n'
        '  "summary_detail": "2-3句详细需求摘要，覆盖已明确的行业、场景、模型、平台、算力、服务范围、'
        '交付周期；未明确项写“待确认”",\n'
        '  "intent": {\n'
        '    "primary": "主意图，从以下枚举选择：' + '、'.join(INTENTS) + '",\n'
        '    "secondary": ["次要意图，从同一枚举选择，最多3项"],\n'
        '    "confidence": 0.0,\n'
        '    "stage": "所处阶段，从以下枚举选择：' + '、'.join(INTENT_STAGES) + '",\n'
        '    "next_action": "建议的下一步动作，一句话",\n'
        '    "missing_slots": ["影响方案或报价的关键缺失或冲突信息，如项目名、客户名、算力规格、'
        '性能指标等"],\n'
        '    "needs_clarification": false\n'
        '  }\n'
        '}\n'
        '\n'
        '【输出约束】\n'
        '1. 只提取输入中有依据的信息；字段未提及返回 null 或 []，禁止用“待定/XX/示例/暂无”等占位词'
        '或编造值填充。\n'
        '2. performance 仅填明确数值；带 ≥/≤/约 的指标保留数值并同步写入 business 说明约束，'
        '无法确定数值的写 null。\n'
        '3. 所有数组去重、每项简短，不要粘贴大段原文。保留专有名词原始大小写和版本号。\n'
        '4. 一致性：project.name == requirements.project_name；'
        'project.customer_name == requirements.customer_name；'
        'model_name 与 requirements.model 主模型一致；time_window 与 requirements.delivery 一致；'
        'hardware 与 requirements.hardware 不矛盾。\n'
        '5. 意图识别需结合客户真正要完成的动作，区分“了解方案/技术交流”“POC验证”“部署实施”“报价评估”等；'
        '置信度 confidence 取 0 到 1 之间的小数，信息不足或指标冲突时降低置信度，'
        '并在 missing_slots 列出待补充项，needs_clarification 置为 true。'
    )
    user_prompt = (
        '以下是客户需求及需求文档/附件内容（可能含页眉页脚、目录、模板条款、公司介绍、示例或无关信息）。'
        '请识别本次核心需求并严格按 JSON 抽取：\n' + requirement_text
    )
    card = call_llm_fn(system_prompt, user_prompt, cfg)
    if not isinstance(card, dict):
        card = {}

    base_card = {
        'industry': card.get('industry'),
        'service_types': _str_list(card.get('service_types')),
        'model_name': card.get('model_name'),
        'hardware': card.get('hardware') if isinstance(card.get('hardware'), dict) else {},
        'time_window': card.get('time_window'),
        'key_points': _str_list(card.get('key_points'), 5),
    }
    base_card['summary'] = _normalize_summary(card.get('summary'), base_card, requirement_text)
    base_card['summary_detail'] = _normalize_summary_detail(
        card.get('summary_detail'), base_card, requirement_text)
    base_card['intent'] = _normalize_intent(card.get('intent'), requirement_text, base_card)

    # 需求拆解与匹配推荐：使用真实数据源（昇腾硬件/模型适配清单/性能库/权威平台目录）
    _skill_dir = str(Path(__file__).resolve().parent)
    if _skill_dir not in _sys.path:
        _sys.path.insert(0, _skill_dir)
    import requirement_matching
    requirements = requirement_matching.normalize_requirements(
        card, base_card, requirement_text)
    # 使用大模型做业务场景识别与匹配，再基于场景进行模型选型推荐
    llm_scenarios = _llm_match_scenarios(
        requirement_text, base_card, requirements, call_llm_fn, cfg)
    if llm_scenarios:
        requirements['scenario'] = llm_scenarios
        requirements['scenario_source'] = 'llm'
    matching = requirement_matching.match_all(
        requirements, base_card, requirement_text, base_dir=str(BASE_DIR_DEFAULT))
    # 使用大模型基于业务场景做模型选型推荐，并据此刷新场景推荐与部署结论
    llm_recs = _llm_recommend_models(
        requirement_text, requirements, llm_scenarios or requirements.get('scenario'),
        matching, call_llm_fn, cfg)
    if llm_recs:
        sr = matching.get('scenario_recommendations') or {}
        sr['recommendations'] = llm_recs
        sr['note'] = '由大模型结合业务场景与需求，从昇腾模型适配清单候选中完成选型推荐'
        sr['llm_used'] = True
        matching['scenario_recommendations'] = sr
        try:
            matching['deployment_conclusion'] = requirement_matching.build_deployment_conclusion(
                requirements, base_card, requirement_text,
                matching.get('hardware_matches') or {},
                matching.get('model_matches') or {},
                sr, matching.get('performance_data') or {},
                base_dir=str(BASE_DIR_DEFAULT))
        except Exception:
            pass

    base_card['project'] = {
        'name': requirements.get('project_name') or '',
        'customer_name': requirements.get('customer_name') or '',
    }
    base_card['project_name'] = requirements.get('project_name') or ''
    base_card['customer_name'] = requirements.get('customer_name') or ''
    base_card['requirements'] = requirements
    base_card['matching'] = matching
    base_card['deployment_conclusion'] = matching.get('deployment_conclusion')

    return {
        'card': base_card,
        'requirements': requirements,
        'matching': matching,
    }


# ============ 步骤2：生成技术建议书 ============

import sys as _sys
_SKILL_DIR = str(Path(__file__).resolve().parent)
if _SKILL_DIR not in _sys.path:
    _sys.path.insert(0, _SKILL_DIR)

from proposal_repair import (  # noqa: E402,F401
    _norm_title, _split_md_sections, _strip_truncated_table, _has_complete_table,
    _catalog_codes, _split_table_row, _sanitize_proposal_codes, _strip_mindie_mentions,
    _render_quote_section, _apply_quote_section, _lookup_model_adapt,
    _fallback_model_section, _fallback_section, _repair_sections,
    _cache_mod, _load_models_cached, _name_tokens, _retrieve_model_candidates,
)


def _cache_text_key(value) -> str:
    """缓存键归一化：去大小写/分隔符差异（'DeepSeek-R1' 与 'deepseek r1' 等价）。"""
    return re.sub(r'[^a-z0-9]+', '', str(value or '').lower())


def _cache_npu_key(value) -> str:
    """NPU 型号归一化：'Ascend 910B' 与 '910B' 视为同一型号。"""
    s = _cache_text_key(value)
    m = re.search(r'\d{3,4}[a-z]?', s)
    return m.group(0) if m else s


def generate_proposal_text(requirement: str, card: dict, report: dict,
                            call_llm_fn, cfg: dict, base_dir: str = None,
                            use_cache: bool = True) -> str:
    """生成技术建议书 Markdown 正文

    章节结构与固定条款来自知识层模板 data/templates/technical_proposal.md，
    模板缺失时回退到内置章节结构。

    Args:
        requirement: 原始需求文本
        card: analyze_requirement 的结构化需求卡片
        report: presales-recommend 的三级推荐报告（可选）
        call_llm_fn: LLM 调用函数
        cfg: LLM 配置
        base_dir: 项目根目录（用于定位模板）

    Returns:
        markdown 格式的技术建议书正文
    """
    # 命中缓存直接返回（键含模板指纹与模型名，模板/模型变更自动失效）
    cache = cache_key = None
    if use_cache:
        try:
            cache = _cache_mod()
            # 只取稳定的卡片字段：模型每次抽取的 key_points/summary 会漂移，
            # 若全量纳入键，同样的需求也命中不了缓存。
            hw = (card or {}).get('hardware') or {}
            matching_for_key = (card or {}).get('matching')
            if not isinstance(matching_for_key, dict):
                matching_for_key = {}
            sr_for_key = matching_for_key.get('scenario_recommendations')
            if not isinstance(sr_for_key, dict):
                sr_for_key = {}
            scenario_names = [str(r.get('name') or '') for r in sr_for_key.get('recommendations') or []
                              if isinstance(r, dict)]
            cache_key = cache.make_key('proposal', {
                'requirement': requirement,
                'industry': _cache_text_key((card or {}).get('industry')),
                'model_name': _cache_text_key((card or {}).get('model_name')),
                # service_types 每次抽取可能增减（如这次多出“环境搭建”），
                # 纳入键会让同一需求反复 miss，故只用需求原文和硬指标。
                'npu': _cache_npu_key(hw.get('npu')),
                'cluster_size': str(hw.get('cluster_size') or ''),
                'report': bool(report),
                'model': (cfg.get('llm') or {}).get('model') or '',
                'scenario_models': _cache_text_key('|'.join(scenario_names)),
            }, base_dir)
            hit = cache.get(cache_key, base_dir)
            if hit:
                return hit
        except Exception:
            cache = cache_key = None

    # 构建上下文
    ctx_parts = [f'客户需求：{requirement}']
    if card:
        ctx_parts.append(f'行业：{card.get("industry", "未知")}')
        ctx_parts.append(f'服务类型：{"、".join(card.get("service_types", ["通用"]))}')
        if card.get('model_name'):
            ctx_parts.append(f'模型：{card["model_name"]}')
        if card.get('hardware', {}).get('npu'):
            ctx_parts.append(f'算力：{card["hardware"]["npu"]}')
            if card['hardware'].get('cluster_size'):
                ctx_parts.append(f'集群规模：{_cluster_text(card["hardware"]["cluster_size"])}')
        if card.get('summary_detail'):
            ctx_parts.append(f'需求摘要：{card["summary_detail"]}')
        intent = card.get('intent') or {}
        if intent.get('primary'):
            intent_text = f'客户意图：{intent["primary"]}'
            if intent.get('stage'):
                intent_text += f'（阶段：{intent["stage"]}）'
            if intent.get('next_action'):
                intent_text += f'，建议下一步：{intent["next_action"]}'
            ctx_parts.append(intent_text)
    if report:
        candidates = report.get('step1', {}).get('candidates', [])
        if candidates:
            top = candidates[:3]
            ctx_parts.append('推荐模型：')
            for m in top:
                ctx_parts.append(f'- {m.get("name", "")}（{m.get("org", "")}，'
                                f'评分：{m.get("score", "")}，理由：{", ".join(m.get("reasons", []))}）')

    # 场景推荐模型与部署结论：来自昇腾模型适配清单（data/models.json），供选型章节优先采用
    matching = (card or {}).get('matching')
    if not isinstance(matching, dict):
        matching = {}
    dc = (card or {}).get('deployment_conclusion') or matching.get('deployment_conclusion')
    if isinstance(dc, dict) and dc.get('headline'):
        ctx_parts.append(f'部署结论：{dc["headline"]}')
        dc_models = [m for m in (dc.get('models') or []) if isinstance(m, dict)]
        if dc_models:
            ctx_parts.append('部署模型（模型选型与适配说明章节须保留以下简要说明与部署文档链接）：')
            for m in dc_models:
                line = (f"- {m.get('name') or ''}（{m.get('role') or '模型'}，"
                        f"框架 {m.get('framework') or '—'}，参数量 {m.get('parameters') or '—'}）："
                        f"{m.get('brief') or '—'}；部署文档：{m.get('doc_url') or '暂无'}")
                rec_details = [r for r in (m.get('recommended_model_details') or []) if isinstance(r, dict)]
                if rec_details:
                    rec_txt = '、'.join(
                        f"{r.get('name') or ''}（文档 {r.get('doc_url') or '暂无'}）" for r in rec_details[:5])
                    line += f"；推荐替代型号：{rec_txt}"
                ctx_parts.append(line)
    sr = matching.get('scenario_recommendations')
    if isinstance(sr, dict):
        sr_recs = [r for r in sr.get('recommendations') or [] if isinstance(r, dict)]
        if sr_recs:
            ctx_parts.append(
                '场景推荐模型（来自昇腾模型适配清单 data/models.json，结合业务场景与需求按模型角色推荐，'
                '模型选型与适配说明章节须优先采用以下推荐）：')
            for r in sr_recs:
                ctx_parts.append(
                    f"- {r.get('role') or '模型'}：{r.get('name') or ''}"
                    f"（厂商 {r.get('developer') or '—'}，参数量 {r.get('parameters') or '—'}，"
                    f"{r.get('support_level') or '适配状态待确认'}，框架 {r.get('framework') or '—'}，"
                    f"推荐硬件 {r.get('recommended_hardware') or '—'}，"
                    f"部署文档 {r.get('doc_url') or '暂无'}）")
        if sr.get('note'):
            ctx_parts.append(f'场景推荐说明：{sr["note"]}')

    # 从适配清单检索候选模型，给模型真实可引用的选型依据
    try:
        cands = _retrieve_model_candidates(requirement, card, base_dir)
        if cands:
            ctx_parts.append('适配清单候选模型（来自 data/models.json，选型时只可引用以下事实）：')
            for c in cands:
                ctx_parts.append(
                    f"- {c['name']}（参数量 {c['parameters']}，{c['supportLevel']}，"
                    f"推荐硬件 {c['recommendedHardware']}，CANN {c['cannVersion']}）")
    except Exception:
        pass

    context = '\n'.join(ctx_parts)

    # 从知识层模板读取章节结构与写作要求
    tpl = parse_proposal_template('technical_proposal.md', base_dir)
    if tpl['sections']:
        section_spec = '\n\n'.join(
            f"## {s['title']}\n{s['req'] or '按章节标题撰写实质性内容。'}"
            for s in tpl['sections']
        )
        struct_hint = section_spec
    else:
        struct_hint = (
            '## 1. 项目背景与需求分析\n## 2. 总体技术架构\n'
            '## 3. 模型选型与适配说明\n## 4. 部署实施方案\n'
            '## 5. 服务项与工作量\n## 6. 交付计划与里程碑'
        )

    system_prompt = (
        '你是昇腾AI使能服务的资深售前技术专家。请根据客户需求信息，撰写一份完整的技术建议书。\n'
        'markdown 正文结构如下（严格使用这些 ## 标题，每章写实质内容）：\n\n'
        + struct_hint + '\n\n'
        '要求：\n'
        '1. 语气专业、面向客户，体现昇腾方案的技术优势。\n'
        '2. 模型选型、适配等级等引用实际数据，不编造。\n'
        '3. 部署方案包含昇腾特有工具链（CANN、vLLM-Ascend）的合理引用，'
        '推理引擎优先采用 vLLM；全文不要提及 MindIE。\n'
        '4. 总篇幅在1000-2000字，每个章节有实质性内容。\n'
        '5. 每个 ## 章节都必须写完整，不得只写标题、半截表格或省略章节。\n'
        '直接输出 markdown 正文，不要包含外层 JSON。'
    )
    result = call_llm_fn(system_prompt, context, cfg, temperature=0.3, max_tokens=6000)
    if isinstance(result, dict):
        body = result.get('proposal', result.get('plan', json.dumps(result, ensure_ascii=False)))
    else:
        body = str(result) if result else ''

    if not body:
        raise ValueError('LLM 未返回建议书正文')

    # 章节完整性修复：模型输出可能被截断或漏写章节，用知识层数据补齐
    body = _repair_sections(body, tpl, card, requirement, report, base_dir)
    # 过滤模型编造的服务编码（真实编码以服务目录为准）
    body = _sanitize_proposal_codes(body, base_dir)
    # 推理引擎统一以 vLLM 为准，清理模型可能带出的 MindIE 表述
    body = _strip_mindie_mentions(body)

    # 固定条款由模板直出，不交给 LLM 改写（保证条款措辞稳定）
    if tpl['clauses']:
        clause_md = []
        for c in tpl['clauses']:
            clause_md.append(f"## {c['title']}")
            if c['req']:
                clause_md.append(c['req'])
            clause_md.extend(c['lines'])
        body = body.rstrip() + '\n\n' + '\n'.join(clause_md)

    if cache is not None and cache_key:
        try:
            cache.set(cache_key, body, base_dir)
        except Exception:
            pass
    return body


# ============ 步骤3：服务建议书+报价 ============

def generate_quote_result(requirement: str, call_llm_fn, build_quote_fn,
                           load_services_fn, cfg: dict,
                           call_llm_text_fn=None, base_dir: str = None,
                           use_cache: bool = True) -> dict:
    """生成报价方案（复用已有报价器逻辑的增强版）

    双阶段策略：优先按 JSON 格式调用；若模型未稳定返回 JSON，
    回退到纯文本模式并用正则从正文中提取服务编码，保证流程不中断。

    Args:
        requirement: 客户需求
        call_llm_fn: JSON 模式 LLM 调用函数
        build_quote_fn: _build_quote_from_codes
        load_services_fn: load_quote_services 函数
        cfg: 配置
        call_llm_text_fn: 文本模式 LLM 调用函数（回退用，可选）

    Returns:
        {"plan": str, "items": list, "total_days": int, "total_amount": float, ...}
    """
    cache = cache_key = None
    if use_cache:
        try:
            cache = _cache_mod()
            cache_key = cache.make_key('quote', {
                'requirement': requirement,
                'model': (cfg.get('llm') or {}).get('model') or '',
                'price_per_day': cfg.get('price_per_day', 6000),
            }, base_dir)
            hit = cache.get(cache_key, base_dir)
            if hit:
                return hit
        except Exception:
            cache = cache_key = None

    services = load_services_fn()
    catalog_lines = []
    for s in services:
        catalog_lines.append(f"[{s['code']}] {s['name']}（{s['days']}人天）")
    service_codes = {s['code'] for s in services}

    # 从知识层模板读取章节结构
    svc_tpl = parse_proposal_template('service_proposal.md', base_dir)
    if svc_tpl['sections']:
        svc_struct = ' / '.join(f"## {s['title']}" for s in svc_tpl['sections'])
        svc_hint = '\n'.join(f"## {s['title']}\n{s['req']}" for s in svc_tpl['sections'])
    else:
        svc_struct = '## 服务范围 / ## 服务方案说明 / ## 实施计划 / ## 交付物'
        svc_hint = svc_struct

    system_prompt = (
        '你是昇腾AI使能服务的售前技术方案与报价专家。根据客户需求，先给出服务方案，再推荐服务项。\n'
        '只输出一个 JSON 对象，不要输出其他文字。JSON 格式：\n'
        '{"plan": "服务方案正文（markdown，章节结构见下方要求）", '
        '"codes": ["服务编码1", "服务编码2"], '
        '"summary": "一句话报价方案说明"}\n'
        'plan 章节要求：\n' + svc_hint + '\n'
        '要求：\n'
        '1. plan 用 markdown 撰写，条理清晰、面向售前客户。\n'
        '2. codes 只能包含下方目录中存在且与需求相关的服务编码。\n'
        '3. 若需求涉及模型部署/环境搭建，应包含对应的"必选"评估方案项。\n'
        '4. 不要编造目录中不存在的服务或编码。\n'
        '服务目录：\n' + '\n'.join(catalog_lines)
    )

    plan = ''
    codes = []
    summary = ''
    try:
        result = call_llm_fn(system_prompt, f'客户需求：{requirement}', cfg)
        if isinstance(result, dict):
            plan = result.get('plan') or ''
            codes = [c for c in (result.get('codes') or []) if c in service_codes]
            summary = result.get('summary') or ''
    except Exception:
        # 回退：文本模式生成方案正文，再用正则提取目录内编码
        if call_llm_text_fn is not None:
            try:
                text_prompt = (
                    '你是昇腾AI使能服务的售前技术方案与报价专家。根据客户需求撰写服务方案，'
                    '用 markdown 输出（章节：' + svc_struct + '）。\n'
                    '在正文末尾追加一行「推荐服务编码：」，列出与需求相关、且来自下方目录的服务编码。\n'
                    '服务目录：\n' + '\n'.join(catalog_lines)
                )
                plan = call_llm_text_fn(text_prompt, f'客户需求：{requirement}', cfg,
                                        temperature=0.3, max_tokens=3000)
                # 从正文中按目录内编码精确匹配（避免误吞不存在的编码）
                codes = [c for c in service_codes if c in (plan or '')]
                summary = '由文本方案自动提取服务项'
            except Exception:
                plan, codes, summary = '', [], ''
        # 文本回退也失败时不抛出，交由下方关键词兜底

    if not codes:
        # 兜底：按需求关键词匹配目录内服务，保证报价不为空
        kw_rules = [
            (('部署', '推理', '模型'), ['45SC0115', '45SC0135']),
            (('环境', '搭建'), ['45SC0112', '45SC0113']),
            (('poc', 'POC', '验证', '评估'), ['45SC0115']),
            (('迁移',), ['42SC0121', '42SC0122']),
            (('调优', '优化', '性能'), ['42SC0120']),
            (('知识库', 'RAG', 'rag'), ['45SC0136', '45SC0138']),
            (('集群', '组网', '多机'), ['45SC0120', '45SC0121']),
        ]
        picked = []
        for kws, rule_codes in kw_rules:
            if any(kw in requirement for kw in kws):
                for c in rule_codes:
                    if c in service_codes and c not in picked:
                        picked.append(c)
        codes = picked or ['45SC0115', '45SC0135']
        if not plan:
            plan = f'## 服务范围\n\n针对客户需求提供昇腾AI使能服务。\n\n## 推荐服务编码\n\n' + \
                   '、'.join(codes)

    items, total_days, total_amount = build_quote_fn(codes, cfg.get('price_per_day', 6000))

    def _cn_upper(num):
        units = ['', '拾', '佰', '仟', '万', '拾', '佰', '仟', '亿']
        nums = '零壹贰叁肆伍陆柒捌玖'
        n = int(round(num))
        if n == 0:
            return '零元整'
        parts = []
        for unit, val in [('亿', n // 100000000), ('万', (n % 100000000) // 10000), ('', n % 10000)]:
            if val:
                s = ''
                zero = False
                for pos in range(3, -1, -1):
                    d = (val // (10 ** pos)) % 10
                    if d == 0:
                        zero = True
                    else:
                        if zero and s:
                            s += '零'
                        zero = False
                        s += nums[d] + ['', '拾', '佰', '仟'][pos]
                parts.append(s + unit)
        return ''.join(parts) + '元整'

    result = {
        'plan': plan,
        'summary': summary,
        'items': items,
        'total_days': total_days,
        'total_amount': total_amount,
        'total_amount_cn': _cn_upper(total_amount),
        'price_per_day': cfg.get('price_per_day', 6000),
    }
    if cache is not None and cache_key:
        try:
            cache.set(cache_key, result, base_dir)
        except Exception:
            pass
    return result


# ============ 步骤4：作战包匹配 ============

def match_battlepack_items(card: dict, service_codes: list, base_dir: str) -> list:
    """根据需求类型和服务编码，匹配作战包项

    Args:
        card: 需求卡片（含 service_types, key_points）
        service_codes: 报价服务编码列表
        base_dir: 项目根目录

    Returns:
        [{"id": "...", "name": "...", "type": "...", "desc": "..."}, ...]
    """
    base = Path(base_dir)
    index_path = base / 'data' / 'battlepack_index.json'
    if not index_path.exists():
        return []
    index = json.loads(index_path.read_text(encoding='utf-8'))
    scene_index = index.get('scene_index', {})

    # 从服务类型映射到作战包场景
    service_scene_map = {
        'POC验证': 'POC',
        '部署实施': '部署',
        '模型迁移': '迁移',
        '性能调优': '调优',
        '运维维护': '运维',
        '升级服务': '升级',
        '知识库搭建': '知识库',
    }
    # 从服务编码推断场景
    code_to_scene = {
        '45SC0112': '部署', '45SC0113': '部署', '45SC0114': '部署',
        '45SC0115': '部署', '42SC0118': '部署', '42SC0119': '部署',
        '45SC0135': '部署', '45SC0136': '部署',
        '42SC0120': '调优',
        '42SC0121': '迁移', '42SC0122': '迁移',
        '45SC0137': '知识库', '45SC0138': '知识库', '45SC0139': '知识库',
        '45SC0120': '集群', '45SC0121': '集群', '45SC0122': '集群', '45SC0123': '集群',
        '45SC0124': '升级',
    }

    scenes = set()
    # 从 service_types 映射
    for st in card.get('service_types', []):
        s = service_scene_map.get(st)
        if s:
            scenes.add(s)
    # 从服务编码映射
    for code in service_codes:
        s = code_to_scene.get(code)
        if s:
            scenes.add(s)
    # 从 key_points 推断
    keyword_scene_map = {
        '部署': ['部署', '安装', '搭建', '环境准备'],
        'POC': ['POC', '验证', '测试', '评估', '对比'],
        '迁移': ['迁移', '转换', '移植'],
        '调优': ['调优', '优化', '性能', '加速'],
        '运维': ['运维', '监控', '巡检', '维护'],
        '知识库': ['知识库', 'RAG', '检索', '文档'],
        '集群': ['集群', '组网', '多机'],
    }
    for kp in card.get('key_points', []):
        for scene, keywords in keyword_scene_map.items():
            if any(kw in kp for kw in keywords):
                scenes.add(scene)

    # 通用场景兜底
    scenes.add('通用')

    # 收集匹配的作战包项
    all_items = []
    for cat in index.get('categories', []):
        all_items.extend(cat.get('items', []))

    matched_ids = set()
    for scene in scenes:
        for item_id in scene_index.get(scene, []):
            matched_ids.add(item_id)

    matched = [it for it in all_items if it['id'] in matched_ids]
    return matched


# ============ 端到端全流程 ============

def _metrics_mod():
    """延迟导入指标模块。"""
    import sys
    d = str(Path(__file__).resolve().parent)
    if d not in sys.path:
        sys.path.insert(0, d)
    import presales_metrics
    return presales_metrics


def run_end2end(requirement: str, call_llm_fn, call_presales_fn,
                build_quote_fn, load_services_fn, load_quote_cfg_fn,
                base_dir: str, call_llm_text_fn=None,
                use_cache: bool = True) -> dict:
    """一键端到端执行 1→4 全流程

    Args:
        requirement: 客户需求文本
        call_llm_fn: _call_llm_json 函数
        call_presales_fn: 调用 /api/presales-recommend 的包装函数
        build_quote_fn: _build_quote_from_codes
        load_services_fn: load_quote_services
        load_quote_cfg_fn: load_quote_config
        base_dir: 项目根目录

    Returns:
        完整的结果 dict
    """
    cfg = load_quote_cfg_fn()
    if not cfg.get('enabled', True):
        raise ValueError('LLM 服务已停用，请在报价器页面启用')

    metrics = _metrics_mod()
    # 步骤1：需求解析
    with metrics.timer('step1_analyze'):
        analysis = analyze_requirement(requirement, call_llm_fn, cfg)
    card = analysis['card']

    # 步骤2：技术建议书
    presales_report = None
    try:
        # 调用 presales-recommend（如果 LLM 配置可用）
        if card.get('model_name'):
            presales_report = call_presales_fn(card)
    except Exception:
        presales_report = None

    # 步骤2 与步骤3 只依赖需求/卡片，互不依赖，并行执行以缩短端到端时延
    from concurrent.futures import ThreadPoolExecutor
    def _prop():
        with metrics.timer('step2_proposal'):
            return generate_proposal_text(requirement, card, presales_report,
                                          call_llm_text_fn or call_llm_fn, cfg,
                                          base_dir, use_cache)

    def _quote():
        with metrics.timer('step3_quote'):
            return generate_quote_result(requirement, call_llm_fn, build_quote_fn,
                                         load_services_fn, cfg, call_llm_text_fn,
                                         base_dir, use_cache)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_prop = pool.submit(_prop)
        f_quote = pool.submit(_quote)
        proposal_md = f_prop.result()
        quote_result = f_quote.result()

    # 第5章用真实报价明细覆盖，保证建议书与报价单同源
    proposal_md = _apply_quote_section(proposal_md, quote_result)

    # 步骤4：作战包匹配
    with metrics.timer('step4_battlepack'):
        battlepack_items = match_battlepack_items(
            card, [it['code'] for it in quote_result.get('items', [])], base_dir)

    return {
        'step1': {
            'name': '需求接入与自动解析',
            'card': card,
            'presales_params': None,
        },
        'step2': {
            'name': '技术建议书生成',
            'proposal_md': proposal_md,
            'presales_report': presales_report,
        },
        'step3': {
            'name': '服务建议书 + 报价单',
            'plan_md': quote_result.get('plan', ''),
            'summary': quote_result.get('summary', ''),
            'quote_items': quote_result.get('items', []),
            'total_days': quote_result.get('total_days', 0),
            'total_amount': quote_result.get('total_amount', 0),
            'total_amount_cn': quote_result.get('total_amount_cn', ''),
            'price_per_day': quote_result.get('price_per_day', 6000),
        },
        'step4': {
            'name': '作战包自动打包',
            'battlepack_items': battlepack_items,
            'battlepack_count': len(battlepack_items),
        },
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }


# ============ 命令行入口（argparse） ============
# 两种编排方式：
#   --transport direct  进程内直接调用四个能力函数（默认，最快）
#   --transport mcp     通过 MCP Client 调用 4 个独立 MCP Server（架构图要求的形态）

def _cli_deps():
    """CLI 所需的 LLM 与文档生成依赖（延迟导入，避免影响 server.py 动态加载）。"""
    import sys
    skill_dir = str(Path(__file__).resolve().parent)
    if skill_dir not in sys.path:
        sys.path.insert(0, skill_dir)
    import llm_client
    import doc_generator
    return llm_client, doc_generator


def _cli_analyze(args):
    llm, _ = _cli_deps()
    cfg = llm.load_quote_config(args.base_dir)
    return analyze_requirement(args.requirement, llm.call_llm_json, cfg)


def _cli_proposal(args):
    llm, doc_gen = _cli_deps()
    cfg = llm.load_quote_config(args.base_dir)
    card = json.loads(args.card_json) if getattr(args, 'card_json', None) else None
    md = generate_proposal_text(args.requirement, card, None,
                               llm.call_llm_text, cfg, base_dir=args.base_dir,
                               use_cache=args.use_cache)
    out = {'proposal_md': md}
    ts = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    meta = {
        'customer': args.customer or '客户',
        'project_name': '昇腾AI大模型使能服务',
        'doc_no': f'TECH-{ts}',
        'date': datetime.datetime.now().strftime('%Y年%m月%d日'),
        'version': 'V1.0',
    }
    if args.docx:
        path = str(Path(args.base_dir) / 'data' / f'proposal_{ts}.docx')
        doc_gen.generate_technical_proposal(md, meta, path)
        out['docx_path'] = path
    if args.ppt:
        path = str(Path(args.base_dir) / 'data' / f'proposal_{ts}.pptx')
        doc_gen.generate_proposal_ppt(md, meta, path)
        out['pptx_path'] = path
    return out


def _cli_quote(args):
    llm, doc_gen = _cli_deps()
    cfg = llm.load_quote_config(args.base_dir)
    result = generate_quote_result(
        args.requirement, llm.call_llm_json, llm.build_quote_from_codes,
        llm.load_quote_services, cfg, call_llm_text_fn=llm.call_llm_text,
        base_dir=args.base_dir, use_cache=args.use_cache
    )
    out = {
        'plan': result['plan'],
        'summary': result['summary'],
        'items': result['items'],
        'total_days': result['total_days'],
        'total_amount': result['total_amount'],
        'total_amount_cn': result['total_amount_cn'],
    }
    if args.excel:
        ts = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
        path = str(Path(args.base_dir) / 'data' / f'quote_{ts}.xlsx')
        doc_gen.generate_quote_excel(
            result['items'], result['total_days'], result['total_amount'],
            result['price_per_day'], args.customer or '客户', path)
        out['xlsx_path'] = path
    return out


def _cli_battlepack(args):
    llm, doc_gen = _cli_deps()
    card = json.loads(args.card_json) if args.card_json else {}
    codes = [c.strip() for c in (args.codes or '').split(',') if c.strip()]
    if not card and args.requirement:
        cfg = llm.load_quote_config(args.base_dir)
        card = analyze_requirement(args.requirement, llm.call_llm_json, cfg)['card']
    if not codes and args.requirement:
        cfg = llm.load_quote_config(args.base_dir)
        quote = generate_quote_result(
            args.requirement, llm.call_llm_json, llm.build_quote_from_codes,
            llm.load_quote_services, cfg, call_llm_text_fn=llm.call_llm_text,
            base_dir=args.base_dir)
        codes = [it['code'] for it in quote['items']]
    items = match_battlepack_items(card, codes, args.base_dir)
    out = {'count': len(items), 'items': items}
    if args.package:
        ts = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
        path = str(Path(args.base_dir) / 'data' / f'battlepack_{ts}.tar.gz')
        doc_gen.generate_battlepack([it['id'] for it in items], args.base_dir, path)
        out['battlepack_path'] = path
    return out


def run_end2end_mcp(requirement: str, customer: str, base_dir: str) -> dict:
    """MCP 方式执行全流程：编排层只做协议调用，不含业务实现。"""
    import sys
    skill_dir = str(Path(__file__).resolve().parent)
    if skill_dir not in sys.path:
        sys.path.insert(0, skill_dir)
    from concurrent.futures import ThreadPoolExecutor
    from mcp_client import get_client

    result = {
        'step1': {'name': '需求接入与自动解析'},
        'step2': {'name': '技术建议书生成'},
        'step3': {'name': '服务建议书 + 报价单'},
        'step4': {'name': '作战包自动打包'},
    }

    # 常驻连接池：同一 Server 复用进程，省掉每次调用的启动与导入开销
    metrics = _metrics_mod()
    with metrics.timer('step1_analyze'):
        analysis = get_client('requirement').call_tool(
            'analyze_requirement', {'requirement': requirement})
    card = analysis['card']
    result['step1']['card'] = card

    # 建议书与报价互不依赖，并行调用两个 MCP Server
    def _do_quote():
        with metrics.timer('step3_quote'):
            c = get_client('quote')
            quote = c.call_tool('generate_quote', {'requirement': requirement,
                                                   'customer': customer})
            excel = c.call_tool('generate_quote_excel', {
                'items': quote['items'], 'total_days': quote['total_days'],
                'total_amount': quote['total_amount'], 'customer': customer})
            quote['xlsx_path'] = excel['xlsx_path']
            return quote

    def _do_proposal():
        with metrics.timer('step2_proposal'):
            return get_client('proposal').call_tool('generate_proposal', {
                'requirement': requirement, 'card': card, 'customer': customer})

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_prop = pool.submit(_do_proposal)
        f_quote = pool.submit(_do_quote)
        prop = f_prop.result()
        quote = f_quote.result()

    # 第5章用真实报价明细覆盖，保证与报价单同源；再据此刷新 Word/PPT
    prop['proposal_md'] = _apply_quote_section(prop['proposal_md'], {
        'items': quote['items'], 'total_days': quote['total_days'],
        'total_amount': quote['total_amount'],
        'total_amount_cn': quote.get('total_amount_cn', ''),
        'price_per_day': quote.get('price_per_day', 6000),
    })
    result['step2']['proposal_md'] = prop['proposal_md']
    docs = get_client('proposal').call_tool('render_proposal_docs', {
        'proposal_md': prop['proposal_md'], 'customer': customer})
    result['step2']['docx_path'] = docs['docx_path']
    result['step2']['pptx_path'] = docs['pptx_path']

    for key in ('plan', 'summary', 'items', 'total_days', 'total_amount',
                'total_amount_cn', 'docx_path', 'xlsx_path'):
        result['step3']['plan_md' if key == 'plan' else
                        'quote_items' if key == 'items' else key] = quote[key]

    c = get_client('battlepack')
    with metrics.timer('step4_battlepack'):
        matched = c.call_tool('match_battlepack', {
            'card': card, 'service_codes': [it['code'] for it in quote['items']]})
    result['step4']['battlepack_items'] = matched['items']
    result['step4']['battlepack_count'] = matched['count']
    packed = c.call_tool('generate_battlepack',
                         {'ids': [it['id'] for it in matched['items']]})
    result['step4']['battlepack_path'] = packed['battlepack_path']

    result['generated_at'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    return result


def _cli_run(args):
    llm, doc_gen = _cli_deps()
    customer = args.customer or '客户'
    if args.transport == 'mcp':
        return run_end2end_mcp(args.requirement, customer, args.base_dir)

    result = run_end2end(
        args.requirement, llm.call_llm_json, lambda card: None,
        llm.build_quote_from_codes, llm.load_quote_services,
        llm.load_quote_config, args.base_dir,
        call_llm_text_fn=llm.call_llm_text, use_cache=args.use_cache
    )
    ts = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    data_dir = Path(args.base_dir) / 'data'
    meta = {
        'customer': customer,
        'project_name': '昇腾AI大模型使能服务',
        'doc_no': f'TECH-{ts}',
        'date': datetime.datetime.now().strftime('%Y年%m月%d日'),
        'version': 'V1.0',
    }
    if result['step2'].get('proposal_md'):
        p = str(data_dir / f'proposal_{ts}.docx')
        doc_gen.generate_technical_proposal(result['step2']['proposal_md'], meta, p)
        result['step2']['docx_path'] = p
        p = str(data_dir / f'proposal_{ts}.pptx')
        doc_gen.generate_proposal_ppt(result['step2']['proposal_md'], meta, p)
        result['step2']['pptx_path'] = p
    if result['step3'].get('quote_items'):
        p = str(data_dir / f'service_proposal_{ts}.docx')
        doc_gen.generate_service_proposal(
            result['step3']['plan_md'], result['step3']['quote_items'],
            result['step3']['total_days'], result['step3']['total_amount'],
            result['step3']['price_per_day'], dict(meta, doc_no=f'SVC-{ts}'), p)
        result['step3']['docx_path'] = p
        p = str(data_dir / f'quote_{ts}.xlsx')
        doc_gen.generate_quote_excel(
            result['step3']['quote_items'], result['step3']['total_days'],
            result['step3']['total_amount'], result['step3']['price_per_day'],
            customer, p)
        result['step3']['xlsx_path'] = p
    if result['step4'].get('battlepack_items'):
        p = str(data_dir / f'battlepack_{ts}.tar.gz')
        doc_gen.generate_battlepack(
            [it['id'] for it in result['step4']['battlepack_items']],
            args.base_dir, p)
        result['step4']['battlepack_path'] = p
    return result


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(
        description='昇腾AI使能服务 · 端到端 Agent 编排器')
    parser.add_argument('--base-dir', default=str(BASE_DIR_DEFAULT),
                        help='项目根目录（默认自动推断）')
    parser.add_argument('--no-cache', dest='use_cache', action='store_false',
                        help='跳过生成结果缓存，强制重新调用模型')
    sub = parser.add_subparsers(dest='command', required=True)

    p1 = sub.add_parser('analyze', help='解析客户需求为结构化卡片')
    p1.add_argument('--requirement', required=True)
    p1.set_defaults(func=_cli_analyze, use_cache=True)

    p2 = sub.add_parser('proposal', help='生成技术建议书（可选 Word/PPT）')
    p2.add_argument('--requirement', required=True)
    p2.add_argument('--customer', default='客户')
    p2.add_argument('--card-json', default='')
    p2.add_argument('--docx', action='store_true')
    p2.add_argument('--ppt', action='store_true')
    p2.set_defaults(func=_cli_proposal, use_cache=True)

    p3 = sub.add_parser('quote', help='生成服务方案与报价（可选 Excel）')
    p3.add_argument('--requirement', required=True)
    p3.add_argument('--customer', default='客户')
    p3.add_argument('--excel', action='store_true')
    p3.set_defaults(func=_cli_quote, use_cache=True)

    p4 = sub.add_parser('battlepack', help='匹配作战包（可选打包）')
    p4.add_argument('--requirement', default='')
    p4.add_argument('--card-json', default='')
    p4.add_argument('--codes', default='')
    p4.add_argument('--package', action='store_true')
    p4.set_defaults(func=_cli_battlepack, use_cache=True)

    p5 = sub.add_parser('run', help='一键执行 1→4 全流程')
    p5.add_argument('--requirement', required=True)
    p5.add_argument('--customer', default='客户')
    p5.add_argument('--transport', choices=['direct', 'mcp'], default='direct',
                    help='direct=进程内直调；mcp=通过 MCP 协议调用 4 个 Server')
    p5.set_defaults(func=_cli_run, use_cache=True)

    args = parser.parse_args(argv)
    try:
        out = args.func(args)
    except Exception as e:
        print(json.dumps({'success': False, 'error': f'{type(e).__name__}: {e}'},
                         ensure_ascii=False))
        return 1
    print(json.dumps({'success': True, 'result': out}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(main())
