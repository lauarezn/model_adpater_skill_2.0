#!/usr/bin/env python3.11
# -*- coding: utf-8 -*-
"""全球硬件数据集补全 dry-run（只读）。

对比 产品资料.docx 与 data/global-hardware.json：
1. 文档条目抽取与字段映射
2. 名称匹配（高置信 / 候选 / 未匹配）
3. 字段级「可补全 / 冲突 / 文档缺覆盖」
4. 口径与结构性问题清单（稀疏、单位、多值、schema 缺口）

不写任何数据文件，报告输出到 stdout 或 --out 指定路径。
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import docx
import docx.table as dt
import docx.text.paragraph as dp
from docx.oxml.ns import qn

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DOCX = Path(
    '/home/app/.jiuwenswarm/agent/sessions/web_1a26475137c_a39a86a57053/uploads/产品资料.docx'
)
DEFAULT_DATA = ROOT / 'data' / 'global-hardware.json'

# ---------------------------------------------------------------- docx 解析

SUMMARY_RE = re.compile(r'^[\d.]+\s*(GB|TB)')
SUMMARY_FULL_RE = re.compile(
    r'^(?P<mem>[\d.]+)\s*(?P<memu>GB|TB).*?'
    r'(?:FP16\s*(?P<fp16>[\d.]+)\s*T)?.*?'
    r'(?:FP8\s*(?P<fp8>[\d.]+)\s*T)?.*?'
    r'(?P<power>[\d.]+)\s*W$',
    re.I,
)


def load_sections(docx_path: Path):
    document = docx.Document(str(docx_path))
    body = document.element.body
    sections, cur = [], None
    for child in body.iterchildren():
        if child.tag == qn('w:p'):
            par = dp.Paragraph(child, document)
            text = par.text.strip()
            if par.style.name.startswith('Heading') and text:
                cur = {'title': text, 'paras': [], 'tables': []}
                sections.append(cur)
            elif cur is not None and text:
                cur['paras'].append(text)
        elif child.tag == qn('w:tbl') and cur is not None:
            cur['tables'].append(dt.Table(child, document))
    return sections


def section_pairs(section):
    """返回 [(key, value, source)]，source 为 table/para。"""
    pairs = []
    for table in section['tables']:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if len(cells) >= 2 and cells[0] and cells[1]:
                pairs.append((cells[0], cells[1], 'table'))

    paras = list(section['paras'])
    summary = None
    if paras and SUMMARY_RE.match(paras[0].replace(' ', '')):
        summary = paras.pop(0)
    i = 0
    while i + 1 < len(paras):
        key, val = paras[i], paras[i + 1]
        if len(key) <= 30 and len(val) >= len(key) * 0.6:
            pairs.append((key, val, 'para'))
            i += 2
        else:
            i += 1
    return pairs, summary


# ---------------------------------------------------------------- 字段映射

FIELD_MAP = {
    'FP64': 'fp64', 'FP64 算力': 'fp64',
    'FP32': 'fp32', 'FP32 算力': 'fp32', 'FP32 GPU': 'fp32',
    'FP16': 'fp16', 'FP16 算力': 'fp16', 'FP16 GPU': 'fp16', 'FP16 Tensor': 'fp16',
    'BF16': 'bf16', 'BF16 算力': 'bf16',
    'FP8': 'fp8', 'FP8 算力': 'fp8', 'FP8 Tensor': 'fp8',
    'FP4': 'fp4', 'FP4 算力': 'fp4',
    'INT8': 'int8', 'INT8 算力': 'int8',
    '显存': 'memoryGB', '显存容量': 'memoryGB', 'GPU 内存': 'memoryGB',
    '内存': 'memoryGB', '统一内存': 'memoryGB',
    '显存类型': 'memoryType', '显存规格': 'memoryType', '内存类型': 'memoryType',
    '显存带宽': 'memoryBandwidth', 'GPU 带宽': 'memoryBandwidth',
    '内存带宽': 'memoryBandwidth', 'HBM 带宽': 'memoryBandwidth',
    'TDP': 'powerCard', '功耗': 'powerCard', '显卡功耗': 'powerCard',
    '整机功耗': 'powerRack', '系统功耗': 'powerRack', '机柜功耗': 'powerRack',
    '互联': 'intraInterconnect', 'NVLink': 'intraInterconnect',
    'NV-HBI': 'intraInterconnect', '片间互联': 'intraInterconnect',
    '互联带宽': 'd2dBandwidth', 'NVLink 带宽': 'd2dBandwidth',
    'PCIe': 'hostInterface', '接口': 'hostInterface',
    '主机接口': 'hostInterface', '总线': 'hostInterface',
    'PCIe 带宽': 'hostBandwidth', '主机带宽': 'hostBandwidth',
    '形态': 'formFactor', '板卡形态': 'formFactor', '形式': 'formFactor',
    '封装': 'formFactor', '散热': 'formFactor',
    '尺寸': 'size', '板卡尺寸': 'size',
    '架构': 'chipArch', 'GPU 架构': 'chipArch', '芯片架构': 'chipArch',
    '虚拟化': 'virtualization', 'vGPU': 'virtualization', 'SR-IOV': 'virtualization',
    '机密计算': 'confidential', 'TEE': 'confidential',
    '视频解码': 'decoder', '解码': 'decoder',
    '视频编码': 'encoder', '编码': 'encoder',
    'JPEG': 'jpegDecoder',
    '官网': 'docUrl', '产品页': 'docUrl', '资料': 'docUrl',
    '配置': 'config', '规格': 'config',
    '支持精度': 'dataFormats', '数据类型': 'dataFormats',
}

# 文档有、schema 没有 → 结构性缺口
SCHEMA_GAP_KEYS = {
    '制程': 'process', '制程工艺': 'process', '代工': 'process', '工艺': 'process',
    '价格': 'price', '卡价': 'price',
    '发布': 'releaseDate', '发布时间': 'releaseDate', '上市': 'releaseDate',
    '量产': 'releaseDate', '量产时间': 'releaseDate', '首发': 'releaseDate',
    '首发日期': 'releaseDate',
    '软件栈': 'softwareStack', 'AI 框架': 'softwareStack', 'CUDA': 'softwareStack',
    '公司': 'meta', '厂商': 'meta', '制造商': 'meta', '总部': 'meta', '成立': 'meta',
    '目标市场': 'segment', 'GPU 核心': 'coreCount', 'CUDA 核心': 'coreCount',
    'Tensor Core': 'coreCount', 'CPU 核心': 'coreCount',
    '频率': 'clock', '基础频率': 'clock', 'Boost 频率': 'clock',
}

AMBIGUOUS_KEYS = {'FP8/FP4 算力', 'FP16 / BF16 算力', 'FP16/BF16 算力'}

# ---------------------------------------------------------------- 值归一化

UNIT_TABLE = {
    'TFLOPS': ('TFLOPS', 1.0), 'T': ('TFLOPS', 1.0), 'PFLOPS': ('TFLOPS', 1000.0),
    'TOPS': ('TOPS', 1.0), 'T OPS': ('TOPS', 1.0),
    'GB': ('GB', 1.0), 'G': ('GB', 1.0), 'TB': ('GB', 1000.0), 'MB': ('GB', 0.001),
    'GB/S': ('GB/s', 1.0), 'TB/S': ('GB/s', 1000.0), 'MB/S': ('GB/s', 0.001),
    'W': ('W', 1.0), 'KW': ('W', 1000.0),
}

NUM_RE = re.compile(r'(\d[\d,.]*)\s*([A-Za-z/]+)?')


def parse_metrics(value: str):
    """从文本抽出 [(num, unit)]，按量纲族归一。"""
    out = []
    for m in NUM_RE.finditer(value):
        raw = m.group(1).replace(',', '')
        try:
            num = float(raw)
        except ValueError:
            continue
        unit = (m.group(2) or '').upper()
        if unit in UNIT_TABLE:
            canon, factor = UNIT_TABLE[unit]
            out.append((num * factor, canon))
        else:
            out.append((num, '?'))
    return out


def primary_metric(value: str, family: str):
    """family: TFLOPS/GB/GB/s/W。返回 (数值, 是否单位未知, 多值列表)。"""
    metrics = parse_metrics(value)
    matched = [(n, u) for n, u in metrics if u == family]
    unknown = [(n, u) for n, u in metrics if u == '?']
    if matched:
        vals = [round(n, 4) for n, _ in matched]
        return vals[0], False, vals
    if unknown:
        vals = [round(n, 4) for n, _ in unknown]
        return vals[0], True, vals
    return None, False, []


FIELD_FAMILY = {
    'fp64': 'TFLOPS', 'fp32': 'TFLOPS', 'fp16': 'TFLOPS', 'bf16': 'TFLOPS',
    'fp8': 'TFLOPS', 'fp4': 'TFLOPS', 'int8': 'TOPS',
    'memoryGB': 'GB', 'memoryBandwidth': 'GB/s', 'd2dBandwidth': 'GB/s',
    'hostBandwidth': 'GB/s', 'powerCard': 'W', 'powerRack': 'W',
}

# ---------------------------------------------------------------- 名称匹配

VENDOR_ALIAS = {
    'nvidia': 'NVIDIA',
    'apple': 'Apple',
    'amd': 'AMD',
    'intel': 'Intel',
    'google': 'Google',
    'aws': 'AWS',
    'meta': 'Meta',
    'huawei': '华为昇腾', '华为': '华为昇腾', 'ascend': '华为昇腾', '昇腾': '华为昇腾',
    'cambricon': '寒武纪', '寒武纪': '寒武纪',
    'kunlun': '昆仑芯', '昆仑芯': '昆仑芯', '百度': '昆仑芯',
    'hygon': '海光', '海光': '海光',
    'metax': '沐曦', '沐曦': '沐曦',
    'enflame': '燧原', '燧原': '燧原',
    '天数智芯': '天数', '天垓': '天数', '天数': '天数',
    'moore threads': '摩尔线程', '摩尔线程': '摩尔线程',
    '阿里': '阿里平头哥', '平头哥': '阿里平头哥',
    '壁仞': '壁仞', '登临': '登临', '算能': '算能', '墨芯': '墨芯', '申威': '申威',
}

VENDOR_WORDS = {
    'nvidia', 'amd', 'intel', 'apple', 'google', 'aws', 'meta', 'huawei', '华为',
    '昇腾', 'ascend', '寒武纪', 'cambricon', '昆仑芯', 'kunlun', '海光', 'hygon',
    '沐曦', 'metax', '燧原', 'enflame', '天数智芯', '天垓', '摩尔线程',
    'moorethreads', '阿里', '平头哥', '壁仞', '登临', '算能', '墨芯', '申威',
    'instinct', 'radeon', 'geforce', '思元', '曦云', '曦思', '曦彩', '智铠', '云燧',
}

GENERIC_TOKENS = {
    '系列', '芯片', '加速卡', '超节点', '整机', '服务器', '工作站', 'gpu', 'apu',
    'cpu', 'npu', 'soc', 'chip', 'datacenter', 'cloud', 'edition', '版', '款',
    'superpod', 'tbd', 'pro', 'max', 'ultra',
}

ARCH_TOKENS = {
    'blackwell', 'hopper', 'ampere', 'ada', 'lovelace', 'turing', 'cdna', 'rdna',
    'grace', 'rubin', 'volta', 'pascal', 'trillium', 'ironwood',
}


def norm_tokens(text: str):
    """归一化为型号 token 集合（保留架构名，用于消歧）。"""
    text = text.lower().replace('（', '(').replace('）', ')')
    text = re.sub(r'\([^)]*\)', ' ', text)
    text = re.sub(r'(\d)\s+([a-z])\b', r'\1\2', text)   # 5090 D -> 5090d
    toks = []
    for tok in re.split(r'[^a-z0-9\u4e00-\u9fff]+', text):
        if not tok or tok in VENDOR_WORDS or tok in GENERIC_TOKENS:
            continue
        if tok.isdigit() and len(tok) < 2:      # 丢弃 5/8 这类计数
            continue
        toks.append(tok)
    return set(toks)


def split_tokens(tokens):
    base = {t for t in tokens if t not in ARCH_TOKENS}
    arch = {t for t in tokens if t in ARCH_TOKENS}
    return base, arch


def has_digit(tokens):
    return any(re.search(r'\d', t) for t in tokens)


def guess_vendor(title: str) -> str:
    low = title.lower()
    for alias, canon in sorted(VENDOR_ALIAS.items(), key=lambda x: -len(x[0])):
        if alias in low:
            return canon
    return ''


def match_score(doc_title: str, doc_vendor: str, data_name: str, data_vendor: str):
    """返回 (score, how)。score>=0.7 视为候选；仅 1 个候选视为一对一可信。"""
    if doc_vendor and data_vendor and doc_vendor != data_vendor:
        return 0.0, 'vendor-mismatch'
    bd, ad = split_tokens(norm_tokens(doc_title))
    bn, an = split_tokens(norm_tokens(data_name))
    if not bd or not bn:
        return 0.0, 'none'
    inter = bd & bn
    # 必须共享一个含数字的型号码，避免只靠 rtx/pro 这类词误配
    if not has_digit(inter):
        return 0.0, 'none'
    if bd == bn:
        score, how = 1.0, 'exact'
    elif bd < bn:
        score, how = 0.85, 'subset'
    elif bn < bd:
        # 文档标题带有数据记录没有的限定词（如中国特供版、v2），降权
        score, how = 0.7, 'doc-superset'
    else:
        jaccard = len(inter) / len(bd | bn)
        if jaccard < 0.5:
            return 0.0, 'none'
        score, how = 0.7, 'token'
    # 架构名冲突降权（6000 Blackwell vs 6000 Ada）
    if ad and an and not (ad & an):
        score = round(score - 0.35, 2)
    elif ad & an:
        score = round(min(1.0, score + 0.1), 2)
    return score, how


def build_matches(doc_items, data):
    """每条文档条目返回 (item, candidates)，candidates 已按分数降序。"""
    result = []
    for item in doc_items:
        cands = []
        for rec in data:
            score, how = match_score(item['title'], item['vendor'], rec['name'], rec['vendor'])
            if score:
                cands.append((score, how, rec))
        cands.sort(key=lambda x: -x[0])
        result.append((item, cands))
    return result


# ---------------------------------------------------------------- 报告

def fmt(v):
    if v is None:
        return '—'
    if isinstance(v, float):
        return f'{v:g}'
    return str(v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--docx', default=str(DEFAULT_DOCX))
    ap.add_argument('--data', default=str(DEFAULT_DATA))
    ap.add_argument('--out', default='')
    args = ap.parse_args()

    sections = load_sections(Path(args.docx))
    data = json.loads(Path(args.data).read_text(encoding='utf-8'))

    doc_items = []
    schema_gap = Counter()
    ambiguous = Counter()
    parse_fail = []
    summary_only = 0

    for sec in sections:
        title = sec['title']
        if title == '卡价库':
            continue
        pairs, summary = section_pairs(sec)
        if summary:
            summary_only += 1
        fields = {}
        for key, val, _src in pairs:
            key_norm = key.strip()
            if key_norm in AMBIGUOUS_KEYS:
                ambiguous[key_norm] += 1
                continue
            field = FIELD_MAP.get(key_norm)
            if field is None:
                gap = SCHEMA_GAP_KEYS.get(key_norm)
                if gap:
                    schema_gap[gap] += 1
                continue
            if field in fields:
                continue
            fields[field] = val
        doc_items.append({
            'title': title,
            'vendor': guess_vendor(title),
            'fields': fields,
            'raw_count': len(pairs),
            'has_summary': bool(summary),
        })

    matches = build_matches(doc_items, data)
    one2one = []      # 唯一候选
    one2many = []     # 多个候选（粒度差异）
    miss = []         # 无候选
    for item, cands in matches:
        if not cands:
            miss.append(item)
        elif len(cands) == 1:
            one2one.append((item, cands[0]))
        else:
            one2many.append((item, cands))

    used = defaultdict(list)
    for item, (_s, _h, rec) in one2one:
        used[rec['id']].append(item['title'])
    dup = {k: v for k, v in used.items() if len(v) > 1}

    # 字段级补全 / 冲突
    fill = Counter()
    conflict = defaultdict(list)      # 真数值冲突
    caliber = defaultdict(list)       # 口径差异：稀疏/稠密、层级、单位
    text_diff = defaultdict(list)     # 文本字段差异
    same = Counter()
    doc_missing = Counter()
    unit_risk = Counter()
    multi_value = Counter()

    for item, (_score, _how, rec) in one2one:
        for field, doc_val in item['fields'].items():
            data_val = str(rec.get(field, '') or '').strip()
            if not data_val:
                fill[field] += 1
                continue
            family = FIELD_FAMILY.get(field)
            if not family:
                if doc_val.strip() != data_val:
                    text_diff[field].append((item['title'], doc_val, data_val))
                else:
                    same[field] += 1
                continue
            doc_num, unit_unknown, vals = primary_metric(doc_val, family)
            if doc_num is None:
                same[field] += 1
                continue
            if len(vals) > 1:
                multi_value[field] += 1
            if unit_unknown:
                unit_risk[field] += 1
            data_nums = parse_metrics(data_val)
            data_num = None
            data_unit = None
            for n, u in data_nums:
                if u == family:
                    data_num, data_unit = n, u
                    break
            if data_num is None:
                data_num = data_nums[0][0] if data_nums else None
                data_unit = data_nums[0][1] if data_nums else None
            if data_num is None:
                conflict[field].append((item['title'], doc_val, data_val, '数据值无法解析', '无法解析'))
                continue
            diff = abs(doc_num - data_num) / max(abs(data_num), 1e-9)
            ratio = doc_num / data_num if data_num else 0
            if diff <= 0.05:
                same[field] += 1
            elif '稀疏' in doc_val and '稀疏' not in data_val:
                caliber[field].append((item['title'], doc_val, data_val, f'×{ratio:.2f}', '稀疏/稠密'))
            elif '密集' in doc_val and '稀疏' not in data_val and '密集' not in data_val:
                caliber[field].append((item['title'], doc_val, data_val, f'×{ratio:.2f}', '密集标注'))
            elif ratio >= 4 or ratio <= 0.25:
                caliber[field].append((item['title'], doc_val, data_val, f'×{ratio:.2f}', '层级/总量（整机 vs 单卡）'))
            elif 1.9 <= ratio <= 2.1:
                caliber[field].append((item['title'], doc_val, data_val, f'×{ratio:.2f}', '倍数≈2（疑稀疏/板卡口径）'))
            elif unit_unknown:
                caliber[field].append((item['title'], doc_val, data_val, f'×{ratio:.2f}', '单位待确认'))
            else:
                conflict[field].append((item['title'], doc_val, data_val, f'差 {diff*100:.0f}%', f'×{ratio:.2f}'))

    for field in ('fp64', 'fp32', 'fp16', 'bf16', 'fp8', 'fp4', 'int8', 'memoryGB',
                  'memoryBandwidth', 'powerCard', 'powerRack', 'd2dBandwidth'):
        doc_missing[field] = len(one2one) - sum(
            1 for item, _ in one2one if field in item['fields']
        )

    # 稀疏 / 推测 标记
    sparse = sum(1 for i in doc_items if any('稀疏' in v for v in i['fields'].values()))
    ROADMAP_RE = re.compile(r'推测|路线图|TBD|预计|传闻')
    roadmap = [i['title'] for i in doc_items
               if ROADMAP_RE.search(i['title'])
               or any(ROADMAP_RE.search(str(v)) for v in i['fields'].values())]

    lines = []
    w = lines.append
    w('# 全球硬件数据补全 dry-run 报告')
    w('')
    w(f'- 文档：`{Path(args.docx).name}`')
    w(f'- 数据：`{Path(args.data).relative_to(ROOT)}`（{len(data)} 条）')
    w('')
    w('## 1. 文档结构')
    w('')
    w(f'- 产品条目：**{len(doc_items)}**（已剔除「卡价库」分隔标题）')
    w(f'- 含摘要行（`288GBFP16 9000TFP8 35000T2300W`）：{summary_only} 条')
    w(f'- 平均键值对：{sum(i["raw_count"] for i in doc_items)/max(len(doc_items),1):.1f} 行/条')
    empty = [i['title'] for i in doc_items if i['raw_count'] == 0]
    w(f'- 空条目：{len(empty)} 条 {empty}')
    w('')
    w('## 2. 名称匹配')
    w('')
    w(f'- 一对一匹配（唯一候选）：**{len(one2one)}**')
    w(f'- 一对多匹配（同型号多形态，需人工定粒度）：{len(one2many)}')
    w(f'- 未匹配：{len(miss)}')
    w(f'- 归一化后同名多条目：{len(dup)} 组')
    w('')
    w('### 一对一匹配明细')
    w('')
    w('| 文档条目 | 数据记录 | 依据 |')
    w('|---|---|---|')
    for item, (score, how, rec) in one2one:
        w(f'| {item["title"]} | `{rec["id"]}` {rec["name"]} | {how} {score:.2f} |')
    w('')
    if dup:
        w('| 数据记录 | 命中的文档标题 |')
        w('|---|---|')
        for rid, titles in list(dup.items())[:20]:
            w(f'| `{rid}` | {"；".join(titles)} |')
        w('')
    w('### 一对多匹配（候选）')
    w('')
    w('| 文档条目 | 候选数据记录 |')
    w('|---|---|')
    for item, cands in one2many:
        names = '；'.join(c[2]['name'] for c in cands[:5])
        w(f'| {item["title"]} | {names} |')
    w('')
    w('### 未匹配的文档条目（前 40）')
    w('')
    for item in miss[:40]:
        w(f'- {item["title"]}（vendor={item["vendor"] or "?"}, 字段 {len(item["fields"])}）')
    w('')
    w('### 未被文档覆盖的数据记录（前 20）')
    w('')
    covered = {rec['id'] for _, (_s, _h, rec) in one2one}
    uncovered = [r for r in data if r['id'] not in covered]
    w(f'共 {len(uncovered)} 条，示例：')
    for r in uncovered[:20]:
        w(f'- `{r["id"]}` {r["name"]}（{r["vendor"]}）')
    w('')

    w('## 3. 字段级：可补全 / 冲突')
    w('')
    w('| 字段 | 可补全 | 一致 | 真冲突 | 口径差异 | 文本差异 | 文档缺覆盖 | 多值 |')
    w('|---|---|---|---|---|---|---|---|')
    for field in ('fp64', 'fp32', 'fp16', 'bf16', 'fp8', 'fp4', 'int8',
                  'memoryGB', 'memoryBandwidth', 'powerCard', 'powerRack',
                  'd2dBandwidth', 'memoryType', 'chipArch', 'formFactor',
                  'docUrl', 'virtualization', 'confidential', 'decoder', 'encoder'):
        w(f'| {field} | {fill[field]} | {same[field]} | {len(conflict.get(field, ()))} | '
          f'{len(caliber.get(field, ()))} | {len(text_diff.get(field, ()))} | '
          f'{doc_missing.get(field, "—")} | {multi_value[field]} |')
    w('')
    w('### 真冲突（文档与数据都非空、数值差异，需裁决）')
    w('')
    if not conflict:
        w('（无）')
        w('')
    for field, rows in sorted(conflict.items(), key=lambda x: -len(x[1])):
        w(f'**{field}**（{len(rows)} 条）')
        w('')
        w('| 文档条目 | 文档值 | 现有值 | 差异 |')
        w('|---|---|---|---|')
        for title, dv, ev, d, _r in rows[:8]:
            w(f'| {title} | {dv} | {ev} | {d} |')
        w('')
    w('### 口径差异（不是数据错误，需先统一规则）')
    w('')
    if not caliber:
        w('（无）')
        w('')
    for field, rows in sorted(caliber.items(), key=lambda x: -len(x[1])):
        w(f'**{field}**（{len(rows)} 条）')
        w('')
        w('| 文档条目 | 文档值 | 现有值 | 倍率 | 类型 |')
        w('|---|---|---|---|---|')
        for title, dv, ev, r, kind in rows[:8]:
            w(f'| {title} | {dv} | {ev} | {r} | {kind} |')
        w('')
    if text_diff:
        w('### 文本字段差异（表述不同，需人工确认是否等价）')
        w('')
        for field, rows in sorted(text_diff.items(), key=lambda x: -len(x[1])):
            w(f'**{field}**（{len(rows)} 条）')
            w('')
            w('| 文档条目 | 文档值 | 现有值 |')
            w('|---|---|---|')
            for title, dv, ev in rows[:5]:
                w(f'| {title} | {dv[:60]} | {ev[:60]} |')
            w('')
    if ambiguous:
        w('### 语义歧义键（未计入补全）')
        w('')
        for k, v in ambiguous.items():
            w(f'- `{k}`：{v} 次（同时覆盖两个精度，需人工拆分）')
        w('')
    if schema_gap:
        w('### schema 缺口（文档有、数据模型无对应字段）')
        w('')
        w('| 建议字段 | 文档出现次数 |')
        w('|---|---|')
        for k, v in schema_gap.most_common():
            w(f'| {k} | {v} |')
        w('')
    # 命名映射建议
    doc_vendor_spell = defaultdict(Counter)
    for item in doc_items:
        toks = item['title'].split()
        low = [t.strip('()（）,，').lower() for t in toks[:2]]
        alias = None
        if len(low) >= 2 and ' '.join(low[:2]) in VENDOR_ALIAS:
            alias = VENDOR_ALIAS[' '.join(low[:2])]
            spell = ' '.join(toks[:2])
        elif low and low[0] in VENDOR_ALIAS:
            alias = VENDOR_ALIAS[low[0]]
            spell = toks[0]
        else:
            canonical = item['vendor']
            alias = canonical or '未识别'
            spell = toks[0] if toks else '?'
        doc_vendor_spell[alias][spell] += 1

    data_vendors = {r.get('vendor', '') for r in data}
    w('## 4. 命名映射建议')
    w('')
    w('### 4.1 厂商别名归一（文档写法 → 统一名）')
    w('')
    w('| 统一厂商名 | 文档写法 | 条目数 | 现有数据是否已有 | 处理建议 |')
    w('|---|---|---|---|---|')
    for alias, spells in sorted(doc_vendor_spell.items(), key=lambda x: -sum(x[1].values())):
        spell_txt = ' / '.join(f'`{k}`({v})' for k, v in spells.most_common())
        total = sum(spells.values())
        if alias in data_vendors:
            advice = '可直接匹配，写法统一到现有 vendor 值'
        elif alias == '未识别':
            advice = '标题无厂商前缀，需人工补 vendor'
        else:
            advice = '数据中不存在 → 属新增厂商，不是补全'
        w(f'| {alias} | {spell_txt} | {total} | {"是" if alias in data_vendors else "否"} | {advice} |')
    w('')
    w('### 4.2 产品名粒度归一（一对多候选的取舍）')
    w('')
    w('| 文档条目 | 候选记录 | 建议 |')
    w('|---|---|---|')
    for item, cands in one2many[:8]:
        names = '、'.join(r['name'] for _sc, _h, r in cands[:4])
        w(f'| {item["title"]} | {names} | 文档条目为系列/整机粒度，按形态拆到最接近的一条，其余形态保留原值 |')
    w('')
    w('### 4.3 命名归一规则（落库时须固化）')
    w('')
    w('1. 先剥厂商词（`VENDOR_WORDS`）与架构词（`ARCH_TOKENS`），再剥营销词（Pro/Max/Ultra/系列/芯片/加速卡/版）。')
    w('2. 型号匹配必须以数字型号码为主键（`H200`、`5090D`、`MLU590`、`BW150`），避免 `RTX PRO 5000` 命中 `RTX PRO 5000 72GB` 之外的同系列卡。')
    w('3. 文档系列级条目（含「系列」或一对多）不新建记录，先按形态拆分；拆不出形态的进 `remark`，不写数值字段。')
    w('4. 厂商名统一采用现有数据写法（华为昇腾/寒武纪/昆仑芯/天数/摩尔线程），中英混写只在 `remark` 保留原文。')
    w('5. 新增厂商（Apple 17 / Intel 12 / Google 9 / AWS 5，合计 43 条）单独一批导入，不参与本轮补全 diff。')
    w('')
    w('## 5. 口径风险')
    w('')
    w(f'- 文档含「稀疏」标记的条目：{sparse}；现有数据含「稀疏」：0 → 口径不一致')
    w(f'- 标题或字段含「推测/路线图/TBD/预计/传闻」：{len(roadmap)} 条（未发布/未证实数据，建议只进页面标注、不进选型计算）')
    if roadmap:
        w(f'  - {"; ".join(roadmap[:15])}')
    w(f'- 多值字段（如「96GB 版 / 144GB 版」）：{sum(multi_value.values())} 处，需选型规则')
    w('')
    w('## 6. 结论')
    w('')
    total_fill = sum(fill.values())
    total_conflict = sum(len(v) for v in conflict.values())
    total_caliber = sum(len(v) for v in caliber.values())
    w(f'- 一对一匹配对：{len(one2one)}；一对多：{len(one2many)}')
    w(f'- 可直接补全的字段值：**{total_fill}** 处')
    w(f'- 需人工裁决的数值冲突：**{total_conflict}** 处')
    w(f'- 口径差异（稀疏/层级/单位）：**{total_caliber}** 处，不能直接覆盖')
    w(f'- 文档无法覆盖的数据字段：见上表「文档缺覆盖」列')
    w('- 建议顺序：先定口径（稀疏/单位/多值）→ 只补空值 → 冲突入 remark → 再谈扩厂商')

    report = '\n'.join(lines)
    if args.out:
        Path(args.out).write_text(report, encoding='utf-8')
        print(f'written: {args.out}')
    else:
        print(report)


if __name__ == '__main__':
    sys.exit(main())
