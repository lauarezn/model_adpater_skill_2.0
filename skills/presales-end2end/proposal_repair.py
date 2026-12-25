"""技术建议书的章节解析、修复与编码校验（纯逻辑，无 LLM / MCP 依赖）。

从 orchestrator.py 抽出，便于单独测试与复用：
- markdown 章节拆分与截断表格识别
- 章节缺失/过短兜底（第3章读 data/models.json 真实适配数据）
- 服务编码校验（剔除模型编造的编码）
- 第5章报价表渲染
- 适配清单候选检索与生成结果缓存
"""

import json
import re
from pathlib import Path

BASE_DIR_DEFAULT = Path(__file__).resolve().parent.parent.parent


def _norm_title(title: str) -> str:
    """章节标题归一化：去掉序号、空格与标点，用于模板章节匹配。"""
    t = re.sub(r'^\s*\d+[.、)]\s*', '', title or '')
    t = re.sub(r'^\s*[一二三四五六七八九十]+[.、)]\s*', '', t)
    return re.sub(r'[\s\-—_]+', '', t)


def _split_md_sections(md: str):
    """把 markdown 拆成 (前言, [(标题, 正文)])。"""
    pre_lines, secs = [], []
    cur_title, cur_lines = None, []
    for line in (md or '').split('\n'):
        if re.match(r'^##\s+', line):
            if cur_title is not None:
                secs.append((cur_title, '\n'.join(cur_lines).strip()))
            cur_title, cur_lines = re.sub(r'^##\s+', '', line).strip(), []
        elif cur_title is None:
            pre_lines.append(line)
        else:
            cur_lines.append(line)
    if cur_title is not None:
        secs.append((cur_title, '\n'.join(cur_lines).strip()))
    return '\n'.join(pre_lines).strip(), secs


def _strip_truncated_table(text: str) -> str:
    """模型输出被截断时，尾部可能只剩表头/半截表格，这里剔除不完整的表尾。"""
    lines = text.rstrip().split('\n')
    end = len(lines)
    while end > 0 and lines[end - 1].strip().startswith('|'):
        end -= 1
    tail = lines[end:]
    if not tail:
        return text
    # 完整表格必须有分隔行（|---|）且分隔行后还有数据行
    has_sep = any(re.match(r'^\|[\s:\-|]+\|$', ln.strip()) for ln in tail)
    sep_idx = next((i for i, ln in enumerate(tail)
                    if re.match(r'^\|[\s:\-|]+\|$', ln.strip())), -1)
    complete = has_sep and sep_idx < len(tail) - 1
    if complete:
        return text
    return '\n'.join(lines[:end]).rstrip()


def _has_complete_table(text: str) -> bool:
    lines = [ln.strip() for ln in (text or '').split('\n') if ln.strip()]
    for i, ln in enumerate(lines):
        if re.match(r'^\|[\s:\-|]+\|$', ln) and i + 1 < len(lines) \
                and lines[i + 1].startswith('|'):
            return True
    return False


def _lookup_model_adapt(name: str, base_dir: str = None) -> dict:
    """在知识层昇腾适配清单 data/models.json 中检索同名模型。"""
    if not name:
        return None
    path = Path(base_dir or BASE_DIR_DEFAULT) / 'data' / 'models.json'
    try:
        models = json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    if not isinstance(models, list):
        return None
    target = str(name).strip().lower()
    best = None
    for m in models:
        mname = str(m.get('name') or '').lower()
        if not mname:
            continue
        hit = mname == target or target in mname or mname in target
        # 优先取明确标注支持的型号
        if hit and (best is None or ('已支持' in str(m.get('supportLevel', ''))
                                     and '已支持' not in str(best.get('supportLevel', '')))):
            best = m
    return best


def _fallback_model_section(card: dict, report: dict, base_dir: str = None) -> str:
    """第3章兜底：用适配清单的真实字段拼出选型与适配说明。"""
    card = card or {}
    model_name = (card.get('model_name') or '').strip()
    hw = card.get('hardware') or {}
    npu = (hw.get('npu') or '').strip()
    size = hw.get('cluster_size')

    adapt = _lookup_model_adapt(model_name, base_dir) if model_name else None
    if not model_name and report:
        cands = (report.get('step1') or {}).get('candidates') or []
        if cands:
            model_name = cands[0].get('name') or ''
            adapt = _lookup_model_adapt(model_name, base_dir)

    rows = [('推荐模型', model_name or '待确认')]
    if adapt:
        rows += [
            ('适配清单登记型号', adapt.get('name') or ''),
            ('参数量', adapt.get('parameters') or '—'),
            ('架构', adapt.get('architecture') or '—'),
            ('昇腾适配等级', adapt.get('supportLevel') or '—'),
            ('推理框架', adapt.get('framework') or '—'),
            ('最低硬件', adapt.get('minHardware') or '—'),
            ('推荐硬件', adapt.get('recommendedHardware') or '—'),
            ('CANN 版本', adapt.get('cannVersion') or '—'),
        ]
    else:
        rows.append(('昇腾适配等级', '未在适配清单检索到同名型号，需在 POC 阶段完成适配验证'))
    if npu:
        rows.append(('本次部署形态', f'{npu} × {size} 卡' if size else npu))

    out = ['| 项目 | 内容 |', '|---|---|']
    out += [f'| {k} | {v} |' for k, v in rows if v not in (None, '')]
    out += [
        '',
        '选型与适配说明：',
        '- 适配依据：以上字段取自知识层「昇腾模型适配清单」（data/models.json），非推测结论；'
        + ('型号已在清单中标注为已支持，可按生产级交付。' if adapt else
           '清单中暂无同名型号，需在 POC 阶段完成精度与性能验证后再定型。'),
        '- 精度策略：优先 BF16 原生精度部署；显存或时延不满足时启用 W8A8 量化，'
        '并在 POC 中复测精度损失（建议 ≤1%）。',
        '- 版本约束：最终适配结论以实施前复核的 CANN / vLLM 版本为准，'
        '版本升级可能改变适配等级。',
    ]
    return '\n'.join(out)


def _catalog_codes(base_dir: str = None) -> set:
    """读取服务目录中的真实服务编码集合。"""
    path = Path(base_dir or BASE_DIR_DEFAULT) / 'data' / 'quote_services.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return set()
    return {s['code'] for s in data if isinstance(s, dict) and s.get('code')}


def _split_table_row(line: str) -> list:
    s = line.strip()
    if s.startswith('|'):
        s = s[1:]
    if s.endswith('|'):
        s = s[:-1]
    return [c.strip() for c in s.split('|')]


def _sanitize_proposal_codes(md: str, base_dir: str = None) -> str:
    """过滤模型编造的服务编码：编码表里非目录编码的行剔除，正文中三段式伪编码剔除。"""
    codes = _catalog_codes(base_dir)
    if not codes:
        return md
    lines = md.split('\n')
    out, removed = [], 0
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith('|'):
            block = []
            while i < len(lines) and lines[i].strip().startswith('|'):
                block.append(lines[i])
                i += 1
            rows = [_split_table_row(ln) for ln in block]
            sep_idx = next((k for k, r in enumerate(rows)
                            if r and all(re.match(r'^:?-{2,}:?$', c) for c in r if c)), -1)
            header = rows[sep_idx - 1] if sep_idx > 0 else []
            code_col = next((k for k, h in enumerate(header) if '编码' in h), -1)
            if code_col >= 0:
                keep = block[:sep_idx + 1]
                for ln, r in zip(block[sep_idx + 1:], rows[sep_idx + 1:]):
                    cell = r[code_col] if code_col < len(r) else ''
                    if cell and cell not in codes:
                        removed += 1
                        continue
                    keep.append(ln)
                if len(keep) <= sep_idx + 1:
                    keep = []          # 全被过滤，整表丢弃
                out.extend(keep)
            else:
                out.extend(block)
            continue
        # 正文中的三段式大写伪编码（如 ASC-FIN-POC-01），真实编码是 45SC0112 这种格式
        cleaned = re.sub(r'\b(?:[A-Z]{2,6}-){2,}\d{1,3}\b', '', line)
        if cleaned != line:
            removed += 1
            line = re.sub(r'[ \t]{2,}', ' ', cleaned).rstrip()
        out.append(line)
        i += 1
    text = '\n'.join(out)
    if removed:
        text += ('\n\n> 注：文档中引用的服务编码与金额已按服务目录校验，'
                 '最终以《服务建议书》与报价单为准。')
    return text


def _strip_mindie_mentions(md: str) -> str:
    """统一推理引擎口径：优先 vLLM，清理正文中的 MindIE 表述。"""
    if not md:
        return md
    text = md
    # 组合写法先整体替换，避免留下重复引擎名或悬空分隔符
    text = re.sub(r'MindIE\s*(?:/|、|,|，|\||与|和)\s*vLLM(?:-Ascend)?',
                  'vLLM-Ascend', text, flags=re.I)
    text = re.sub(r'vLLM(?:-Ascend)?\s*(?:/|、|,|，|\||与|和)\s*MindIE',
                  'vLLM-Ascend', text, flags=re.I)
    text = re.sub(r'CANN\s*/\s*MindIE', 'CANN / vLLM', text, flags=re.I)
    text = re.sub(r'\bMindIE\b', 'vLLM', text, flags=re.I)
    # 清理替换后可能产生的重复引擎名，如「vLLM / vLLM-Ascend」
    text = re.sub(r'vLLM(?:-Ascend)?(?:\s*(?:/|、|,|，|\||与|和)\s*vLLM(?:-Ascend)?)+',
                  'vLLM-Ascend', text, flags=re.I)
    return text


def _render_quote_section(items: list, total_days, total_amount,
                          price_per_day, total_amount_cn: str = '') -> str:
    """第5章：用真实报价明细渲染表格，不交给模型写数字。"""
    rows = ['| 服务编码 | 服务名称 | 人天 | 单价(元/人天) | 小计(元) |',
            '|---|---|---|---|---|']
    for it in items or []:
        rows.append(f'| {it.get("code", "")} | {it.get("name", "")} | '
                    f'{it.get("days", 0)} | {it.get("price_per_day", price_per_day)} | '
                    f'{it.get("amount", 0):,.0f} |')
    rows.append(f'| **合计** | — | **{total_days}** | — | **{total_amount:,.0f}** |')
    tail = ['']
    if total_amount_cn:
        tail.append(f'报价合计：人民币 {total_amount_cn}（¥{total_amount:,.0f}）。')
    tail.append('以上明细与同批产出的报价单同源，最终以双方确认的报价单为准。')
    return '\n'.join(rows + tail)


def _apply_quote_section(md: str, quote_result: dict) -> str:
    """把报价结果回填到建议书第5章（覆盖模型可能编造的服务项与金额）。"""
    if not quote_result or not quote_result.get('items'):
        return md
    pre, secs = _split_md_sections(md)
    if not secs:
        return md
    target = next((k for k, (t, _) in enumerate(secs)
                   if '服务项' in _norm_title(t) or '工作量' in _norm_title(t)), None)
    body = _render_quote_section(
        quote_result['items'], quote_result.get('total_days', 0),
        quote_result.get('total_amount', 0), quote_result.get('price_per_day', 6000),
        quote_result.get('total_amount_cn', ''))
    if target is None:
        secs.append(('5. 服务项与工作量', body))
    else:
        secs[target] = (secs[target][0], body)
    parts = [pre] if pre else []
    for title, text in secs:
        parts.append(f'## {title}\n\n{text}'.rstrip())
    return '\n\n'.join(parts).strip()


def _fallback_section(title: str, card: dict, requirement: str,
                      report: dict, base_dir: str = None) -> str:
    """按章节标题生成兜底正文（只用已知事实，不编造具体数字）。"""
    key = _norm_title(title)
    card = card or {}
    if '选型' in key or '适配' in key:
        return _fallback_model_section(card, report, base_dir)
    if '项目背景' in key:
        industry = card.get('industry') or '客户所属行业'
        points = '；'.join(card.get('key_points') or []) or (requirement or '')[:120]
        return (f'客户计划在自有算力环境上落地大模型推理与AI使能服务，'
                f'所处行业为{industry}。本次需求要点：{points}。'
                f'核心挑战集中在算力与显存的合理配置、推理性能与成本平衡，'
                f'以及从驱动固件到推理框架的全栈工程化交付。')
    if '架构' in key:
        return ('方案采用四层架构：基础设施层（昇腾服务器 + CANN 异构计算架构）、'
                '推理引擎层（vLLM-Ascend，首选推理引擎）、模型服务层（OpenAI 兼容 API、'
                '动态批处理与 KV Cache 管理）、应用层（业务系统接入与监控看板）。'
                '各层自下而上解耦，便于横向扩容与模型替换。')
    if '部署实施' in key:
        stages = [
            ('环境准备', '服务器上架与硬件自检、BIOS/固件版本核对、驱动与固件安装、'
                         'CANN Toolkit 安装、npu-smi 健康检查'),
            ('集群部署', 'HCCN / RoCE 网络配置、单机 8 卡环境验证、多机组网、共享存储挂载'),
            ('模型部署', '模型权重获取与转换、量化与图编译、vLLM 服务配置与拉起'),
            ('服务发布', 'OpenAI 兼容接口发布、网关与限流配置、灰度切换'),
            ('验收测试', '精度比对、TTFT/TPS 压测、稳定性与故障注入验证、验收报告输出'),
        ]
        lines = ['按以下阶段推进，各阶段均配套标准化作业资产（随交付作战包提供）：', '']
        for i, (name, detail) in enumerate(stages, 1):
            lines.append(f'{i}. **{name}**：{detail}。')
        lines += ['', '> 具体人天与排期见《服务建议书》与报价单，本处不重复列示。']
        return '\n'.join(lines)
    if '服务项' in key or '工作量' in key:
        types = '、'.join(card.get('service_types') or []) or '按需求确认'
        return (f'本次服务覆盖：{types}。服务项编码、名称、人天与金额以同批产出的'
                f'《服务建议书》与报价单为准，二者数据同源，避免口径不一致。')
    if '交付' in key or '里程碑' in key or '计划' in key:
        tw = card.get('time_window') or '以合同约定为准'
        return ('| 阶段 | 时间 | 交付物 |\n|---|---|---|\n'
                f'| 环境准备与集群部署 | 交付周期内 | 环境就绪确认单、部署记录 |\n'
                f'| 模型部署与服务发布 | 交付周期内 | 部署脚本、服务接口文档 |\n'
                f'| 验收测试 | 交付周期内 | 性能与精度测试报告 |\n'
                f'| 交付收尾 | 交付周期内 | 运维手册、作战包、验收签字页 |\n\n'
                f'总体交付周期：{tw}。')
    return ''


def _repair_sections(body: str, tpl: dict, card: dict, requirement: str,
                     report: dict, base_dir: str = None) -> str:
    """按模板章节顺序校验正文，缺失/空白/截断的章节用兜底内容补齐。"""
    titles = [s['title'] for s in (tpl.get('sections') or [])]
    if not titles:
        return body
    pre, secs = _split_md_sections(body)
    titles_norm = {_norm_title(t) for t in titles}
    got = {}
    for t, text in secs:
        got.setdefault(_norm_title(t), text)
    ordered = []
    for title in titles:
        text = got.pop(_norm_title(title), '')
        text = _strip_truncated_table(text)
        need = (not text.strip()) or len(text.strip()) < 120
        if not need and ('选型' in _norm_title(title) or '适配' in _norm_title(title)):
            need = not _has_complete_table(text)
        if need:
            fb = _fallback_section(title, card, requirement, report, base_dir)
            if fb:
                text = (text.strip() + '\n\n' + fb).strip() if text.strip() else fb
        ordered.append((title, text))
    # 模型自行追加的非模板章节保留在末尾
    ordered.extend((t, txt) for t, txt in secs if _norm_title(t) not in titles_norm)
    parts = [pre] if pre else []
    for title, text in ordered:
        parts.append(f'## {title}\n\n{text}'.rstrip())
    return '\n\n'.join(parts).strip()



# ============ 缓存与选型检索 ============

def _cache_mod():
    """延迟导入缓存模块（server.py 动态加载本文件时 skill 目录不一定在 sys.path）。"""
    import sys
    d = str(Path(__file__).resolve().parent)
    if d not in sys.path:
        sys.path.insert(0, d)
    import presales_cache
    return presales_cache


_MODELS_CACHE = {'mtime': None, 'items': []}


def _load_models_cached(base_dir: str = None) -> list:
    """读取 models.json（带 mtime 级内存缓存，避免每次请求重新解析 7MB）。"""
    path = Path(base_dir or BASE_DIR_DEFAULT) / 'data' / 'models.json'
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    if _MODELS_CACHE['mtime'] == mtime and _MODELS_CACHE['items']:
        return _MODELS_CACHE['items']
    try:
        items = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(items, list):
        items = []
    _MODELS_CACHE['mtime'] = mtime
    _MODELS_CACHE['items'] = items
    return items


def _name_tokens(text: str) -> set:
    return {w for w in re.split(r'[^a-z0-9]+', (text or '').lower()) if len(w) >= 2}


def _retrieve_model_candidates(requirement: str, card: dict,
                               base_dir: str = None, top_k: int = 5) -> list:
    """从适配清单里检索候选模型：名称 token 重叠 + 需求关键词命中，供选型参考。"""
    card = card or {}
    models = _load_models_cached(base_dir)
    if not models:
        return []
    hint = ' '.join(filter(None, [
        card.get('model_name') or '',
        ' '.join(card.get('key_points') or []),
        (requirement or '')[:200],
    ]))
    hint_tokens = _name_tokens(hint)
    prefer_supported = True

    scored = []
    for m in models:
        name = str(m.get('name') or '')
        if not name:
            continue
        name_tokens = _name_tokens(name)
        overlap = len(hint_tokens & name_tokens)
        bonus = 2 if (card.get('model_name') and
                      card['model_name'].lower() in name.lower()) else 0
        if overlap + bonus <= 0:
            continue
        score = overlap * 2 + bonus
        if prefer_supported and '已支持' in str(m.get('supportLevel', '')):
            score += 1
        scored.append((score, name, m))

    scored.sort(key=lambda x: (-x[0], len(x[1])))
    out, seen = [], set()
    for score, name, m in scored:
        if name in seen:
            continue
        seen.add(name)
        out.append({
            'name': name,
            'parameters': m.get('parameters') or '',
            'supportLevel': m.get('supportLevel') or '',
            'recommendedHardware': m.get('recommendedHardware') or '',
            'cannVersion': m.get('cannVersion') or '',
        })
        if len(out) >= top_k:
            break
    return out
