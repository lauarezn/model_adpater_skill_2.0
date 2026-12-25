#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文档新增厂商（Apple/Intel/Google/AWS）名称归一 + 字段映射 dry-run。

只读 docx 与现有数据，输出预览，不写任何数据文件。
名称规则沿用 normalize_ghw_names.py：厂商不进 name、括号规格转后缀、
推测标记进 remark；括号内描述性短语（含逗号/过长）也进 remark。
用法：
  /usr/bin/python3.11 scripts/preview_new_vendors.py --out /tmp/ghw_new_vendors.md
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dryrun_global_hw_gap import (  # noqa: E402
    FIELD_MAP, SCHEMA_GAP_KEYS, load_sections, section_pairs, primary_metric,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DOCX = ('/home/app/.jiuwenswarm/agent/sessions/'
                'web_1a26475137c_a39a86a57053/uploads/产品资料.docx')

# 本批新增厂商（文档标题前缀 → 统一 vendor 值）
NEW_VENDORS = {
    'Apple': ['apple'],
    'Intel': ['intel'],
    'Google': ['google cloud', 'google'],
    'AWS': ['aws', 'amazon'],
}

SPEC_RE = re.compile(r'^\s*\*?\s*(\d+(?:\.\d+)?)\s*([TtGgWw]|[GgTt][Bb])\s*$')
MARK_RE = re.compile(r'(推测|预计|传闻|TBD|待定|路线图)', re.I)

# 单代号/架构名，可安全作为 name 后缀
CODENAME_RE = re.compile(r'^[A-Za-z][A-Za-z0-9.\- ]{1,24}$')

DC_KEYWORDS = ('tpu', 'trainium', 'inferentia', 'gaudi', 'arc pro',
               'crescent island', 'jaguar shores', 'ponte vecchio', 'flex',
               'max series')
WORKSTATION_KEYWORDS = ('m1 ultra', 'm2 ultra', 'm3 ultra', 'm4 ultra', 'm5 ultra',
                        'm1 max', 'm2 max', 'm3 max', 'm4 max', 'm1 pro', 'm4 pro')
MOBILE_KEYWORDS = ('a17', 'a18', 'a19', 'core ultra')
CONSUMER_KEYWORDS = ('arc b580',)
EDGE_KEYWORDS = ('edge tpu',)

# 括号内这些词说明是归属/描述，不是型号代号
COMPANY_WORDS = ('habana', 'labs', 'nvidia', 'amd', 'intel', 'google', 'aws',
                 'tsmc', 'samsung', 'microsoft', 'meta')
SUMMARY_TITLE_RE = re.compile(r'(系列|M-Series|Max Series)', re.I)


def is_desc(inner):
    """括号内容是否为描述性短语（应进 remark，而不是当型号后缀）。"""
    if ',' in inner or '，' in inner:
        return True
    if re.search(r'[\u4e00-\u9fff]', inner):
        return True
    if len(inner) > 24:
        return True
    if '/' in inner:            # M2/M3/M4 Max/Ultra 这类清单
        return True
    if re.search(r'(TOPS|TFLOPS|Series|Rack|System|系统)', inner, re.I):
        return True
    if any(c in inner.lower() for c in COMPANY_WORDS):
        return True
    if len(inner.split()) > 2:
        return True
    return False


def norm_key(k):
    """键名去括号与修饰，用于二次匹配。"""
    k = re.sub(r'[（(][^（()）]*[)）]', '', k).strip()
    return re.sub(r'\s+', ' ', k)


def map_field(key):
    if key in FIELD_MAP:
        return FIELD_MAP[key]
    nk = norm_key(key)
    if nk in FIELD_MAP:
        return FIELD_MAP[nk]
    base = re.sub(r'(dense|sparse|密集|稀疏|每芯片|每加速器|算力|矩阵引擎|矩阵)',
                  '', nk, flags=re.I).strip()
    if base in FIELD_MAP:
        return FIELD_MAP[base]
    # HBM 容量/带宽 → 显存类
    if re.search(r'SRAM', nk, re.I):
        return None                      # 片上 SRAM 不是显存容量
    if re.search(r'HBM.*容量|HBM$', nk, re.I):
        return 'memoryGB'
    if re.search(r'HBM.*带宽|SRAM.*带宽', nk, re.I):
        return 'memoryBandwidth'
    if re.search(r'Pod|集群|机柜', nk):
        return 'config'
    return None


def norm_name(title, vendor):
    """返回 (name, remark_extra, kinds)"""
    name = title.strip()
    kinds = []
    remark = []
    for alias in NEW_VENDORS[vendor]:
        if name.lower().startswith(alias):
            rest = name[len(alias):].strip()
            if rest:
                name = rest
                kinds.append('去厂商前缀')
            break

    # 括号内容分流
    out = []
    for m in re.finditer(r'[（(]([^（()）]*)[)）]', name):
        inner = m.group(1).strip()
        if MARK_RE.search(inner):
            remark.append(inner)
            out.append('')
            kinds.append('推测标记→remark')
        elif SPEC_RE.match(inner):
            n, u = SPEC_RE.match(inner).groups()
            out.append(f' {n}{"GB" if u.upper() == "G" else u}')
            kinds.append('括号规格→后缀')
        elif is_desc(inner):
            remark.append(inner)
            out.append('')
            kinds.append('括号描述→remark')
        else:
            out.append(f' {inner}')
            kinds.append('括号代号→后缀')

    if out:
        for m, rep in zip(re.finditer(r'[（(]([^（()）]*)[)）]', name), out):
            name = name.replace(m.group(0), rep, 1)

    name = re.sub(r'\s*-\s*(?=[A-Za-z])', '-', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name, '；'.join(remark), kinds


def classify(title):
    low = title.lower()
    if 'jaguar shores' in low or 'rack-scale' in low:
        return '服务器/超节点', '数据中心'
    if any(k in low for k in EDGE_KEYWORDS):
        return '加速卡/模组', '边缘'
    if any(k in low for k in CONSUMER_KEYWORDS):
        return '加速卡/模组', '消费级'
    if any(k in low for k in MOBILE_KEYWORDS):
        return '加速卡/模组', '移动端'
    if any(k in low for k in WORKSTATION_KEYWORDS):
        return '加速卡/模组', '工作站'
    if any(k in low for k in DC_KEYWORDS):
        return '加速卡/模组', '数据中心'
    return '加速卡/模组', '待确认'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--docx', default=DEFAULT_DOCX)
    ap.add_argument('--data', default=str(ROOT / 'data/global-hardware.json'))
    ap.add_argument('--out', default='/tmp/ghw_new_vendors.md')
    args = ap.parse_args()

    sections = load_sections(Path(args.docx))
    existing = json.load(open(args.data, encoding='utf-8'))
    existing_names = {(r['vendor'], r['name']) for r in existing}

    items = []
    for s in sections:
        title = s['title']
        if '卡价库' in title:
            continue
        vendor = ''
        for v, aliases in NEW_VENDORS.items():
            if any(title.lower().startswith(a) for a in aliases):
                vendor = v
                break
        if not vendor:
            continue
        pairs, _summary = section_pairs(s)
        name, remark_extra, kinds = norm_name(title, vendor)
        category, scope = classify(title)
        summary = bool(SUMMARY_TITLE_RE.search(title)) or len(pairs) <= 6
        if summary:
            scope = '汇总条目'

        filled, skipped = {}, []
        for k, v, _src in pairs:
            field = map_field(k)
            if field:
                filled.setdefault(field, v)
            elif norm_key(k) in SCHEMA_GAP_KEYS:
                skipped.append(k)
            elif len(k) <= 30:
                skipped.append(k)

        items.append({
            'title': title, 'vendor': vendor, 'name': name,
            'remark_extra': remark_extra, 'kinds': kinds,
            'category': category, 'scope': scope, 'summary': summary,
            'filled': filled, 'skipped': skipped,
            'pairs': len(pairs), 'dup': (vendor, name) in existing_names,
        })

    lines = []

    def w(s):
        lines.append(s)

    w('# 新增厂商条目预览：名称归一 + 字段映射（dry-run，未写库）')
    w('')
    w(f'- 来源：`产品资料.docx`')
    w(f'- 命中条目：**{len(items)}** 条（Apple 17 / Intel 12 / Google 9 / AWS 5）')
    w(f'- 现状：`data/global-hardware.json` 中这 4 家厂商 **0 条**，属纯新增')
    w('')

    w('## 0. 先纠一个数')
    w('')
    w('上一轮统计里写的「Meta 2 条」是误判：文档中没有 Meta/Facebook/MTIA 条目，'
      '那 2 条是 `MetaX 沐曦 曦云 C600/C500`，前缀 `Meta` 被当成厂商词。'
      '沐曦已在现有数据中，不属新增。**本批实际是 43 条，不是 45 条。**')
    w('')

    w('## 1. 按厂商与范围')
    w('')
    w('| 厂商 | 条数 | 数据中心 | 工作站 | 移动端/消费级 | 边缘 | 汇总条目 |')
    w('|---|---|---|---|---|---|---|')
    for v in NEW_VENDORS:
        sub = [x for x in items if x['vendor'] == v]
        c1 = sum(1 for x in sub if x['scope'] == '数据中心')
        c2 = sum(1 for x in sub if x['scope'] == '工作站')
        c3 = sum(1 for x in sub if x['scope'] in ('移动端', '消费级'))
        c4 = sum(1 for x in sub if x['scope'] == '边缘')
        c5 = sum(1 for x in sub if x['scope'] == '汇总条目')
        w(f'| {v} | {len(sub)} | {c1} | {c2} | {c3} | {c4} | {c5} |')
    w('')
    w('> 范围是我按关键词自动判的：`数据中心` 指 TPU/Trainium/Inferentia/Gaudi/Arc Pro 等；'
      '`工作站` 指 Apple M* Ultra/Max/Pro；`移动端` 指 Apple A 系列、Intel Core Ultra；'
      '`汇总条目` 指只有 4-6 个键值对的系列级标题，无具体数值。')
    w('')

    w('## 2. 名称归一结果（43 条）')
    w('')
    for v in NEW_VENDORS:
        sub = [x for x in items if x['vendor'] == v]
        if not sub:
            continue
        w(f'### {v}（{len(sub)} 条）')
        w('')
        w('| 文档原标题 | 归一后 name | 范围 | 改动 | remark 追加 |')
        w('|---|---|---|---|---|')
        for x in sub:
            kinds = '、'.join(x['kinds']) or '不变'
            w(f'| {x["title"]} | **{x["name"]}** | {x["scope"]} | {kinds} | '
              f'{x["remark_extra"] or "—"} |')
        w('')

    w('## 3. 字段可填充情况')
    w('')
    w('| 厂商 | 条目 | 平均键值对 | 可直接映射字段 | 无法映射键 |')
    w('|---|---|---|---|---|')
    for v in NEW_VENDORS:
        sub = [x for x in items if x['vendor'] == v]
        if not sub:
            continue
        avg = sum(x['pairs'] for x in sub) / len(sub)
        fld = len({f for x in sub for f in x['filled']})
        unmapped = Counter(k for x in sub for k in x['skipped'])
        top = '、'.join(k for k, _ in unmapped.most_common(6))
        w(f'| {v} | {len(sub)} | {avg:.1f} | {fld} | {top} |')
    w('')

    w('### 逐条字段明细')
    w('')
    w('| 归一后 name | 可填字段 | 数量 |')
    w('|---|---|---|')
    for x in items:
        fields = '、'.join(f'{k}={v[:12]}' for k, v in x['filled'].items())
        w(f'| {x["name"]} | {fields or "（无）"} | {len(x["filled"])} |')
    w('')

    w('## 4. 需要你决定的 4 件事')
    w('')
    w('1. **范围**：端侧/工作站那批（Apple A17/A18/A19、Intel Core Ultra、'
      'Apple M1/M2 Max/Pro）要不要进「全球硬件」页面？现有 160 条里没有手机 SoC。')
    w('2. **系列汇总条目**：`Apple M-Series`、`Intel Data Center GPU Flex 系列`、'
      '`Intel Max Series (Ponte Vecchio)` 只有 4-5 个键值对、无具体数值，'
      '建议不导入或只进页面标注。')
    w('3. **分类**：TPU/Trainium/Inferentia/Gaudi 我暂定「加速卡/模组」，'
      '但 Jaguar Shores 是机柜级，是否改「服务器/超节点」？')
    w('4. **字段口径**：这批数值多为「每芯片」「密集」口径，'
      '与现有数据「单卡」口径是否视为一致？')
    w('')

    w('## 5. 字段映射可疑项（落库前必须核对）')
    w('')
    SUSPECT = [
        ('TPU 8i', 'memoryGB', '取到的是片上 SRAM，不是 HBM 容量'),
        ('TPU 8t', 'memoryGB', '值是「8× HBM3e 12层」，描述文字不是数值'),
        ('Jaguar Shores', 'powerCard', '~80-120 kW 是机柜功耗，应进 powerRack'),
        ('Crescent Island', 'fp8', '值为「待官方公布」，非数值'),
        ('M4 Ultra', 'memoryGB', '128GB / 192GB 多配置，须选定一条'),
        ('A19 Pro', 'formFactor', '值是散热方式描述，不是板卡形态'),
        ('Trainium 3', 'bf16', '单位 PFLOPS，须 ×1000 转 TFLOPS'),
        ('Gaudi 4', 'fp8', '单位 PFLOPS，须 ×1000 转 TFLOPS'),
    ]
    nz = {x['name']: x for x in items}
    w('| 条目 | 字段 | 当前取到的值 | 问题 |')
    w('|---|---|---|---|')
    for nm, fld, note in SUSPECT:
        v = nz.get(nm, {}).get('filled', {}).get(fld, '（未取到）')
        w(f'| {nm} | {fld} | {v[:36]} | {note} |')
    w('')
    pf = [x['name'] for x in items
          if any('PFLOPS' in str(v).upper() for v in x['filled'].values())]
    w(f'- 值中含 **PFLOPS** 的条目 {len(pf)} 条：{"、".join(pf) or "无"}')
    w('- 现有 38 字段无 `process`/`releaseDate`/`price`/`softwareStack` 等，'
      '文档里制程、发布时间、价格等只能丢或进 remark')
    w('')

    Path(args.out).write_text('\n'.join(lines), encoding='utf-8')
    print(f'written: {args.out}')
    print(f'items={len(items)} dup={sum(1 for x in items if x["dup"])}')
    for v in NEW_VENDORS:
        print(' ', v, sum(1 for x in items if x['vendor'] == v))


if __name__ == '__main__':
    main()
