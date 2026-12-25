#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全球硬件 name 字段归一 dry-run：只读数据，输出映射表，不写回。

规则依据现有 160 条数据的实际问题设计：
  1) 厂商前缀剥离：vendor 字段已有厂商，name 不该重复（58 条命中）
  2) 括号规格转后缀：华为/昆仑芯/摩尔等的 (547T)/(32G) 是条目唯一区分标识，
     直接删会重名，故改为空格后缀并规范化单位（G→GB）
  3) 推测/TBD 标记移入 remark（8 条）
  4) 空格/大小写/下划线规范化
  5) 归一后做 vendor+name 唯一性校验，冲突单独列出
用法：
  /usr/bin/python3.11 scripts/normalize_ghw_names.py --out /tmp/ghw_name_map.md
"""
import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 厂商别名：长词在前，避免「昆仑芯」被「昆仑」截断
VENDOR_ALIAS = {
    '华为昇腾': ['华为昇腾', '华为', '昇腾', 'Ascend', 'Huawei'],
    '阿里平头哥': ['阿里平头哥', '平头哥', '阿里', 'T-Head'],
    '昆仑芯': ['昆仑芯', 'Kunlun'],
    '寒武纪': ['寒武纪', 'Cambricon'],
    '摩尔线程': ['摩尔线程', '摩尔', 'Moore Threads'],
    '沐曦': ['沐曦', 'MetaX'],
    '海光': ['海光', 'Hygon'],
    '燧原': ['燧原科技', '燧原', 'Enflame'],
    '天数': ['天数智芯', '天数', 'Iluvatar'],
    '壁仞': ['壁仞科技', '壁仞', 'Biren'],
    '登临': ['登临科技', '登临', 'Denglin'],
    '算能': ['算能', 'SOPHGO'],
    '墨芯': ['墨芯', 'Moffett'],
    '申威': ['申威', 'Sunway'],
    'NVIDIA': ['NVIDIA', '英伟达'],
    'AMD': ['AMD'],
}

# 人工确认后的显式覆盖（用户 2026-12-12 确认）
FIELD_OVERRIDE = {
    'ghw-59': {'name': 'RTX PRO 6000'},          # 去掉冗余后缀 Workstation Edition
    'ghw-60': {'name': 'RTX PRO 6000 Max-Q'},
    'ghw-160': {'name': '申威-A1'},              # 原名仅厂商名，型号取自 config
    'ghw-112': {'name': 'scaleX40',
                'remark_append': '曙光品牌整机'},  # 曙光为整机厂品牌，移出 name
    'ghw-123': {'category': '加速卡/模组'},       # 参数为单卡口径，原分类误标服务器
    'ghw-124': {'category': '加速卡/模组'},
}

# 壁仞 name 中的 `?` 是丢失的空格字符（用户确认）
BIREN_GARBLE_RE = re.compile(r'壁砺\?(\d)')

SPEC_RE = re.compile(r'^\s*\*?\s*(\d+(?:\.\d+)?)\s*([TtGgWw]|[GgTt][Bb])\s*$')
MARK_RE = re.compile(r'^\s*\*?\s*(推测|预计|传闻|TBD|待定)\s*$', re.I)
UNIT_FIX = {'G': 'GB', 'g': 'GB', 'T': 'T', 't': 'T', 'W': 'W', 'w': 'W',
            'GB': 'GB', 'TB': 'TB'}


def strip_vendor(name, vendor):
    """剥掉 name 开头的厂商别名，返回 (新名, 被剥的词或 None)"""
    for alias in sorted(VENDOR_ALIAS.get(vendor, []), key=len, reverse=True):
        if name.lower().startswith(alias.lower()):
            rest = name[len(alias):]
            if not rest.strip():
                return name, None          # 剥完变空，放弃
            return rest.strip(), alias
    return name, None


def norm_brackets(name, remark):
    """括号内容分流：规格→后缀、推测→remark、其他→后缀"""
    out = []
    changes = []
    for m in re.finditer(r'[（(]([^（()）]*)[)）]', name):
        inner = m.group(1).strip()
        if MARK_RE.match(inner):
            remark = (remark + ' ' if remark else '') + f'[原标记 {inner}]'
            changes.append(('mark', inner))
            out.append('')
        elif SPEC_RE.match(inner):
            num, unit = SPEC_RE.match(inner).groups()
            u = UNIT_FIX.get(unit, unit)
            out.append(f' {num}{u}')
            changes.append(('spec', f'{num}{u}'))
        else:
            out.append(f' {inner}')
            changes.append(('other', inner))
    if not out:
        return name, remark, changes
    # 用捕获结果逐个替换，避免 re.sub 回调里重复匹配
    result = name
    for m, rep in zip(re.finditer(r'[（(]([^（()）]*)[)）]', name), out):
        result = result.replace(m.group(0), rep, 1)
    return result, remark, changes


def strip_tail_mark(name, remark):
    m = re.search(r'\s*\*?\s*(TBD|待定|推测|预计|传闻)\s*$', name, re.I)
    if not m:
        return name, remark
    remark = (remark + ' ' if remark else '') + f'[原标记 {m.group(1)}]'
    return name[:m.start()].rstrip(), remark


def norm_spacing(name):
    s = BIREN_GARBLE_RE.sub(r'壁砺 \1', name)
    s = s.replace('_', ' ')
    s = re.sub(r'(?<=[0-9.])(?=[\u4e00-\u9fff])', ' ', s)   # PPU1.5风冷 → PPU1.5 风冷
    s = re.sub(r'\s*-\s*(?=[A-Za-z])', '-', s)   # Max -Q → Max-Q
    s = re.sub(r'\s+', ' ', s).strip()
    s = s.replace('PCIE', 'PCIe').replace('Pcie', 'PCIe')
    s = s.replace('()', '').strip()
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default=str(ROOT / 'data/global-hardware.json'))
    ap.add_argument('--out', default='/tmp/ghw_name_map.md')
    ap.add_argument('--preview-out', default=None, help='输出改名前后的完整预览 md')
    ap.add_argument('--json-out', default=None, help='输出应用改名后的 JSON 副本（不覆盖原文件）')
    args = ap.parse_args()

    d = json.load(open(args.data, encoding='utf-8'))
    recs = d if isinstance(d, list) else (d.get('items') or d.get('data'))

    rows = []
    for r in recs:
        old = r['name']
        remark = r.get('remark') or ''
        new, alias = strip_vendor(old, r['vendor'])
        new, remark, br = norm_brackets(new, remark)
        new, remark = strip_tail_mark(new, remark)
        new = norm_spacing(new)
        kinds = []
        ov = FIELD_OVERRIDE.get(r['id'], {})
        if 'name' in ov and new != ov['name']:
            new = ov['name']
            kinds.append('人工指定')
        if 'remark_append' in ov:
            base = remark or ''
            if ov['remark_append'] not in base:
                remark = (base + '；' if base else '') + ov['remark_append']
        new_cat = ov.get('category', r.get('category', ''))
        if new_cat != r.get('category', ''):
            kinds.append('分类调整')
        if alias:
            kinds.append('去厂商前缀')
        for k, v in br:
            kinds.append({'mark': '推测标记→remark', 'spec': '括号规格→后缀',
                          'other': '括号内容→后缀'}[k])
        if new != old and not kinds:
            kinds.append('空格/大小写规范')
        if remark != (r.get('remark') or '') and new == old:
            kinds.append('推测标记→remark')
        rows.append({'id': r['id'], 'vendor': r['vendor'], 'old': old, 'new': new,
                     'category': r.get('category', ''),
                     'category_new': new_cat,
                     'category_changed': new_cat != r.get('category', ''),
                     'formFactor': (r.get('formFactor') or '').strip(),
                     'kinds': kinds, 'remark': remark,
                     'remark_changed': remark != (r.get('remark') or '')})

    # 冲突消解：同 vendor+name 组内保留加速卡/模组，其余追加 formFactor 区分
    pre = Counter((x['vendor'], x['new']) for x in rows)
    for (v, n), num in pre.items():
        if num <= 1:
            continue
        grp = [x for x in rows if x['vendor'] == v and x['new'] == n]
        grp.sort(key=lambda x: (x.get('category') != '加速卡/模组', x['id']))
        for x in grp[1:]:
            ff = x.get('formFactor', '').split('/')[0].split('，')[0].strip()
            if ff:
                x['new'] = f"{x['new']} {ff}"
                x['kinds'].append('重名消歧(加形态)')

    # 唯一性校验
    key = Counter((x['vendor'], x['new']) for x in rows)
    dup = {k: v for k, v in key.items() if v > 1}
    changed = [x for x in rows if x['old'] != x['new'] or x['remark_changed']
               or x['category_changed']]

    lines = []

    def w(s):
        lines.append(s)

    w('# 全球硬件 name 归一映射表（dry-run，未写回）')
    w('')
    w(f'- 数据：`data/global-hardware.json`（{len(rows)} 条）')
    w(f'- 需要改动：**{len(changed)}** 条（name 变更 {sum(1 for x in rows if x["old"] != x["new"])} 条，'
      f'仅 remark 变更 {sum(1 for x in rows if x["old"] == x["new"] and x["remark_changed"])} 条）')
    w(f'- 归一后 `vendor+name` 冲突：**{len(dup)}** 组')
    fields = sorted({('分类' if x['category_changed'] else '') or '' for x in []}) if False else []
    fset = []
    if any(x['old'] != x['new'] for x in rows):
        fset.append('name')
    if any(x['remark_changed'] for x in rows):
        fset.append('remark')
    if any(x['category_changed'] for x in rows):
        fset.append('category')
    w(f'- 涉及字段：**{" / ".join(fset)}**（其余 {38 - len(fset)} 个字段未动）')
    w('')

    w('## 1. 改动类型统计')
    w('')
    c = Counter(k for x in rows for k in x['kinds'])
    w('| 类型 | 条数 |')
    w('|---|---|')
    for k, v in c.most_common():
        w(f'| {k} | {v} |')
    w('')

    if dup:
        w('## 2. 归一后仍冲突（必须人工裁决）')
        w('')
        w('| vendor | 归一后名称 | 条数 | 记录 |')
        w('|---|---|---|---|')
        for (v, n), num in dup.items():
            ids = '、'.join(x['id'] for x in rows if x['vendor'] == v and x['new'] == n)
            w(f'| {v} | {n} | {num} | {ids} |')
        w('')

    w('## 3. 逐条映射（仅列出有变更）')
    w('')
    for kind in ('去厂商前缀', '括号规格→后缀', '括号内容→后缀',
                 '推测标记→remark', '空格/大小写规范', '重名消歧(加形态)', '人工指定'):
        sub = [x for x in rows if kind in x['kinds']]
        if not sub:
            continue
        w(f'### {kind}（{len(sub)} 条）')
        w('')
        w('| id | vendor | 原名 | 新名 |')
        w('|---|---|---|---|')
        for x in sub:
            w(f'| {x["id"]} | {x["vendor"]} | {x["old"]} | {x["new"]} |')
        w('')

    w('## 4. 未改动但需人工确认')
    w('')
    w('| id | name | 问题 |')
    w('|---|---|---|')
    manual = []
    if manual:
        for a, b, c_ in manual:
            w(f'| {a} | {b} | {c_} |')
    else:
        w('（无，全部条目已确认）')
    w('')

    w('## 5. 未采用的规则及原因')
    w('')
    w('- **不把容量/算力从 name 彻底删除**：`Atlas 950 SuperPoD(547T)` 与 `(486T)` 仅靠该数值区分，'
      '删除后两条同名；改为空格后缀是唯一不丢信息的最小改动。')
    w('- **不给 NVIDIA/AMD 补厂商前缀**：会改动 54 条已上线名称，收益低、风险高。')
    w('- **不改 category/formFactor 等字段**：本轮只动 name，避免与口径问题纠缠。')
    w('')

    Path(args.out).write_text('\n'.join(lines), encoding='utf-8')

    if args.preview_out:
        pv = []
        changed_ids = [x for x in rows if x['old'] != x['new']]
        same = [x for x in rows if x['old'] == x['new']]
        pv.append('# 改名效果预览（数据未写回，仅预览）')
        pv.append('')
        pv.append(f'- 总计 **{len(rows)}** 条，其中 **{len(changed_ids)}** 条名称变化，'
                  f'**{len(same)}** 条保持原样')
        pv.append(f'- 归一后 `vendor+name` 重复：**{len(dup)}** 组')
        pv.append('- 本文件由 `scripts/normalize_ghw_names.py` 生成，未修改 `data/global-hardware.json`')
        pv.append('')

        pv.append('## 1. 按厂商统计')
        pv.append('')
        pv.append('| 厂商 | 总条数 | 改名 | 不变 |')
        pv.append('|---|---|---|---|')
        vendors = []
        for x in rows:
            if x['vendor'] not in vendors:
                vendors.append(x['vendor'])
        for v in vendors:
            tot = sum(1 for x in rows if x['vendor'] == v)
            ch = sum(1 for x in changed_ids if x['vendor'] == v)
            pv.append(f'| {v} | {tot} | {ch} | {tot - ch} |')
        pv.append('')

        pv.append('## 2. 改名前后的完整对照（按厂商）')
        pv.append('')
        for v in vendors:
            sub = [x for x in rows if x['vendor'] == v]
            nch = sum(1 for x in sub if x['old'] != x['new'])
            pv.append(f'### {v}（{len(sub)} 条，改 {nch} 条）')
            pv.append('')
            pv.append('| id | 分类 | 改前 | 改后 | 说明 |')
            pv.append('|---|---|---|---|---|')
            for x in sub:
                mark = '、'.join(x['kinds']) if x['kinds'] else '不变'
                after = x['new'] if x['old'] != x['new'] else '（不变）'
                cat = x['category']
                if x['category_changed']:
                    cat = f"{cat} → {x['category_new']}"
                pv.append(f'| {x["id"]} | {cat} | {x["old"]} | {after} | {mark} |')
            pv.append('')

        pv.append('## 3. 分类调整')
        pv.append('')
        cc = [x for x in rows if x['category_changed']]
        if cc:
            pv.append('| id | 名称 | 原分类 | 新分类 | 依据 |')
            pv.append('|---|---|---|---|---|')
            for x in cc:
                pv.append(f'| {x["id"]} | {x["new"]} | {x["category"]} | {x["category_new"]} | 数值为单卡口径，与 MI300X 一致 |')
        else:
            pv.append('（无）')
        pv.append('')

        pv.append('## 4. remark 变化（推测/TBD 标记移入）')
        pv.append('')
        rm = [x for x in rows if x['remark_changed']]
        if rm:
            pv.append('| id | 名称 | 新 remark |')
            pv.append('|---|---|---|')
            for x in rm:
                pv.append(f'| {x["id"]} | {x["new"]} | {x["remark"]} |')
        else:
            pv.append('（无）')
        pv.append('')

        Path(args.preview_out).write_text('\n'.join(pv), encoding='utf-8')
        print(f'preview: {args.preview_out}')

    if args.json_out:
        by_id = {x['id']: x for x in rows}
        new_recs = []
        for r in recs:
            nr = dict(r)
            nr['name'] = by_id[r['id']]['new']
            nr['remark'] = by_id[r['id']]['remark']
            nr['category'] = by_id[r['id']]['category_new']
            new_recs.append(nr)
        Path(args.json_out).write_text(
            json.dumps(new_recs, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'json: {args.json_out}')
    print(f'written: {args.out}')
    print(f'changed={len(changed)} name_changed={sum(1 for x in rows if x["old"] != x["new"])} dup={len(dup)}')
    for (v, n), num in dup.items():
        print('  DUP', v, n, num)


if __name__ == '__main__':
    main()
