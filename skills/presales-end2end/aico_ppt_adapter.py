"""AICO-PPT 适配器 — 用合并进来的 aico-ppt 技能生成华为红方案汇报 PPT。

流程：
1. 把技术建议书 markdown 组织为 AICO-PPT 风格的单文件 HTML 演示稿
   （1920×1080，封面 → 目录 → 章节内容 → 结语，品牌红 #b5333b 三色体系）；
2. 调用 aico-ppt/scripts/html2pptx/convert.py 导出 PPTX
   （优先可编辑模式，失败时回退图片模式）。
"""

import glob
import html
import json
import os
import re
import subprocess
import sys
from pathlib import Path

AICO_DIR = Path(__file__).resolve().parent / 'aico-ppt'
CONVERT_SCRIPT = AICO_DIR / 'scripts' / 'html2pptx' / 'convert.py'

# AICO-PPT 设计系统：品牌红 + 灰蓝 + 中性灰
BRAND_RED = '#b5333b'
BRAND_RED_DARK = '#8f2730'
TEXT_DARK = '#1a1a1c'
TEXT_BODY = '#585860'
BORDER = '#e7e7e7'
BG_ALT = '#fafafa'
DARK_BG = '#15171c'
FONT_SANS = "'Noto Sans SC','Noto Sans CJK SC','Microsoft YaHei',sans-serif"
FONT_MONO = "'JetBrains Mono','SFMono-Regular',Consolas,monospace"


def _esc(text) -> str:
    return html.escape(str(text or '').strip())


def _inline_md(text) -> str:
    """转义并保留 **加粗** 的内联 markdown。"""
    s = _esc(text)
    s = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', s)
    s = s.replace('`', '')
    return s


def _split_sentences(text: str) -> list:
    parts = [p.strip() for p in re.split(r'[。；;！!？?]', text or '') if p.strip()]
    return parts


def _parse_markdown(proposal_md: str):
    """把建议书 markdown 解析为 [(标题, 块列表)]，块类型支持 para/bullet/table。"""
    sections = []
    cur_title, cur_lines = None, []
    intro_lines = []
    for raw in (proposal_md or '').split('\n'):
        line = raw.rstrip()
        m = re.match(r'^##\s+(.+?)\s*$', line)
        if m:
            title = re.sub(r'^(\d+[.)、]\s*|[一二三四五六七八九十]+[、.)]\s*)+', '', m.group(1).strip()).strip()
            if cur_title is not None:
                sections.append((cur_title, cur_lines))
            elif any(x.strip() for x in intro_lines):
                sections.append(('方案概述', intro_lines))
            cur_title, cur_lines = title or m.group(1).strip(), []
        elif cur_title is None:
            if not re.match(r'^#\s+', line):
                intro_lines.append(line)
        else:
            cur_lines.append(line)
    if cur_title is not None:
        sections.append((cur_title, cur_lines))
    elif intro_lines and not sections and any(x.strip() for x in intro_lines):
        sections.append(('方案概述', intro_lines))

    parsed = []
    for title, lines in sections:
        blocks = []
        i = 0
        para_buf = []

        def flush_para():
            if para_buf:
                text = ' '.join(x.strip() for x in para_buf if x.strip()).strip()
                if text:
                    blocks.append({'type': 'para', 'text': _inline_md(text)})
                para_buf.clear()

        while i < len(lines):
            line = lines[i].strip()
            if not line:
                flush_para()
                i += 1
                continue
            if line.startswith('|'):
                flush_para()
                table_lines = []
                while i < len(lines) and lines[i].strip().startswith('|'):
                    table_lines.append(lines[i].strip())
                    i += 1
                rows = []
                for tl in table_lines:
                    if re.match(r'^\|[\s:\-|]+\|$', tl):
                        continue
                    cells = [c.strip() for c in tl.strip('|').split('|')]
                    rows.append([_inline_md(c) for c in cells])
                if len(rows) >= 2:
                    blocks.append({'type': 'table', 'header': rows[0], 'rows': rows[1:]})
                elif rows:
                    para_buf.append(' '.join(rows[0]))
                continue
            if re.match(r'^###\s+', line):
                flush_para()
                blocks.append({'type': 'para',
                               'text': '<strong>' + _inline_md(re.sub(r'^###\s+', '', line)) + '</strong>'})
                i += 1
                continue
            if re.match(r'^[-*]\s+', line) or re.match(r'^\d+[.)]\s+', line):
                flush_para()
                text = re.sub(r'^[-*]\s+|^\d+[.)]\s+', '', line)
                blocks.append({'type': 'bullet', 'text': _inline_md(text)})
                i += 1
                continue
            if line.startswith('>'):
                flush_para()
                blocks.append({'type': 'para', 'text': _inline_md(line.lstrip('>').strip())})
                i += 1
                continue
            para_buf.append(line)
            i += 1
        flush_para()
        parsed.append((title, blocks))
    return parsed


def _split_pages(sections):
    """把章节块按页面容量切页，保证 1920×1080 不溢出。"""
    pages = []  # {'title', 'lead', 'bullets': [], 'table': {}}
    for title, blocks in sections:
        current = {'title': title, 'lead': '', 'bullets': [], 'table': None}
        bullet_chars = 0

        def flush():
            nonlocal current, bullet_chars
            if current['lead'] or current['bullets'] or current['table']:
                pages.append(current)
            current = {'title': title, 'lead': '', 'bullets': [], 'table': None}
            bullet_chars = 0

        def add_bullet(text):
            nonlocal bullet_chars
            if len(current['bullets']) >= 6 or bullet_chars + len(text) > 520:
                flush()
            current['bullets'].append(text)
            bullet_chars += len(text)

        for blk in blocks:
            if blk['type'] == 'table':
                lead = ''
                if current['bullets']:
                    flush()
                else:
                    lead = current['lead']
                    current = {'title': title, 'lead': '', 'bullets': [], 'table': None}
                    bullet_chars = 0
                header, rows = blk['header'], blk['rows']
                chunk_size = 7
                for start in range(0, max(len(rows), 1), chunk_size):
                    chunk = rows[start:start + chunk_size]
                    pages.append({'title': title, 'lead': lead if start == 0 else '',
                                  'bullets': [], 'table': {'header': header, 'rows': chunk}})
            elif blk['type'] == 'para':
                text = blk['text']
                plain_len = len(re.sub(r'<[^>]+>', '', text))
                if not current['lead'] and not current['bullets'] and plain_len <= 160:
                    current['lead'] = text
                else:
                    sentences = _split_sentences(text)
                    if not sentences:
                        sentences = [text]
                    for sent in sentences:
                        add_bullet(sent if sent == text else _inline_md(sent))
            else:
                add_bullet(blk['text'])
        flush()
    return pages


def _cover_slide(title: str, meta: dict) -> str:
    customer = meta.get('customer') or ''
    date = meta.get('date') or ''
    project = meta.get('project_name') or '昇腾AI大模型使能服务'
    return f'''
<div class="slide-fit"><div class="slide-canvas">
<section data-label="封面" class="page cover">
  <div class="cover-bracket"></div>
  <div class="cover-main">
    <div class="eyebrow">HUAWEI · TECHNICAL PROPOSAL</div>
    <h1>{_inline_md(title)}</h1>
    <div class="cover-sub">技术方案汇报 · 昇腾AI使能服务</div>
  </div>
  <div class="cover-meta">
    {f'<div>客户：{_esc(customer)}</div>' if customer else ''}
    {f'<div>日期：{_esc(date)}</div>' if date else ''}
    <div>汇报团队：昇腾AI使能服务团队</div>
  </div>
  <div class="cover-foot"><span>Security Level:</span></div>
</section>
</div></div>'''


def _toc_slide(sections) -> str:
    items = ''.join(
        f'<div class="toc-card"><span class="toc-num">{i:02d}</span>'
        f'<span class="toc-title">{_inline_md(title)}</span></div>'
        for i, (title, _) in enumerate(sections[:12], start=1)
    )
    return f'''
<div class="slide-fit"><div class="slide-canvas">
<section data-label="目录" class="page toc">
  <h3>目录</h3>
  <div class="title-rule"></div>
  <div class="toc-grid">{items}</div>
</section>
</div></div>'''


def _table_html(table: dict) -> str:
    header = table['header']
    rows = table['rows']
    th = ''.join(f'<th>{c}</th>' for c in header)
    trs = ''
    for row in rows:
        cells = row + [''] * (len(header) - len(row))
        trs += '<tr>' + ''.join(f'<td>{c}</td>' for c in cells[:len(header)]) + '</tr>'
    return f'<table class="aico-table"><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table>'


def _content_slide(page: dict, idx: int, total: int, project: str) -> str:
    title = page['title']
    lead = page['lead']
    bullets = page['bullets']
    table = page['table']
    if table is not None:
        body = _table_html(table)
        body_cls = 'page-body table-body'
    else:
        cards = ''
        for i, b in enumerate(bullets, start=1):
            cards += (f'<div class="bullet-card"><span class="bullet-num">{i:02d}</span>'
                      f'<span class="bullet-text">{b}</span></div>')
        grid_cls = 'bullet-grid single' if len(bullets) <= 1 else 'bullet-grid'
        body = f'<div class="{grid_cls}">{cards}</div>'
        body_cls = 'page-body'
    lead_html = f'<p class="lead">{lead}</p>' if lead else ''
    return f'''
<div class="slide-fit"><div class="slide-canvas">
<section data-label="内容 {idx}" class="page content">
  <div class="eyebrow">{idx:02d} · {_esc(project)}</div>
  <h3>{_inline_md(title)}</h3>
  <div class="title-rule"></div>
  {lead_html}
  <div class="{body_cls}">{body}</div>
  <div class="page-foot"><span>{_esc(project)}</span><span class="pageno">{idx:02d} / {total:02d}</span></div>
</section>
</div></div>'''


def _thanks_slide(meta: dict) -> str:
    customer = meta.get('customer') or ''
    return f'''
<div class="slide-fit"><div class="slide-canvas">
<section data-label="结语页" class="page thanks">
  <div class="thanks-rule"></div>
  <h1>谢谢</h1>
  <p>昇腾AI使能服务团队</p>
  {f'<div class="thanks-customer">{_esc(customer)}</div>' if customer else ''}
</section>
</div></div>'''


_DECK_CSS = f'''
*{{box-sizing:border-box;}}
html,body{{margin:0;padding:0;background:#e9eaee;font-family:{FONT_SANS};color:{TEXT_DARK};}}
.stage{{display:flex;flex-direction:column;align-items:center;gap:24px;padding:24px;}}
.slide-fit{{width:1920px;height:1080px;flex:none;}}
.slide-canvas{{width:1920px;height:1080px;position:relative;background:#fff;overflow:hidden;}}
.page{{width:100%;height:100%;position:relative;overflow:hidden;background:#fff;
  font-family:{FONT_SANS};display:flex;flex-direction:column;padding:56px 90px;color:{TEXT_DARK};}}
.eyebrow{{font-family:{FONT_MONO};font-size:18px;letter-spacing:.2em;color:{BRAND_RED};margin-bottom:10px;}}
h3{{margin:0;font-weight:600;font-size:46px;line-height:1.22;letter-spacing:-.01em;color:{TEXT_DARK};}}
.title-rule{{width:92px;height:6px;background:{BRAND_RED};border-radius:3px;margin:18px 0 20px;flex:none;}}
.lead{{margin:0 0 20px;font-size:21px;line-height:1.5;color:{TEXT_BODY};max-width:1560px;flex:none;}}
.page-body{{flex:1;min-height:0;display:flex;flex-direction:column;}}
.bullet-grid{{flex:1;min-height:0;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));
  gap:20px;align-content:stretch;}}
.bullet-grid.single{{grid-template-columns:minmax(0,1fr);}}
.bullet-card{{background:#fff;border:1px solid {BORDER};border-radius:14px;padding:22px 26px;
  display:flex;gap:18px;align-items:center;min-height:0;}}
.bullet-num{{font-family:{FONT_MONO};font-size:18px;font-weight:700;color:{BRAND_RED};flex:none;}}
.bullet-text{{font-size:21px;line-height:1.45;color:{TEXT_DARK};}}
.bullet-text strong{{font-weight:700;}}
.table-body{{flex:1;min-height:0;display:flex;}}
.aico-table{{width:100%;height:100%;border-collapse:collapse;table-layout:fixed;
  border:2px solid {TEXT_DARK};font-size:20px;line-height:1.35;}}
.aico-table th{{background:{BRAND_RED};color:#fff;font-weight:700;text-align:center;
  padding:10px 12px;border:1px solid {TEXT_DARK};}}
.aico-table td{{color:{TEXT_DARK};padding:9px 12px;border:1px solid {TEXT_DARK};
  vertical-align:middle;overflow-wrap:anywhere;}}
.aico-table td:first-child{{background:#f5f6f8;font-weight:600;}}
.page-foot{{position:absolute;left:90px;right:90px;bottom:26px;display:flex;justify-content:space-between;
  font-family:{FONT_MONO};font-size:15px;color:#8a8f96;}}
.cover{{background:#fff;}}
.cover-bracket{{position:absolute;right:330px;top:255px;width:118px;height:86px;
  border-top:3px solid {BRAND_RED};border-left:3px solid {BRAND_RED};}}
.cover-main{{position:absolute;left:130px;top:150px;max-width:1320px;}}
.cover-main .eyebrow{{margin-bottom:24px;}}
.cover h1{{margin:0;font-size:64px;font-weight:700;line-height:1.22;letter-spacing:-.01em;color:{TEXT_DARK};}}
.cover-sub{{margin-top:26px;font-size:30px;font-weight:500;color:{TEXT_BODY};}}
.cover-meta{{position:absolute;left:132px;top:610px;font-size:24px;line-height:2.0;color:{TEXT_BODY};}}
.cover-foot{{position:absolute;left:0;bottom:0;width:100%;height:14%;background:#fff;
  display:flex;align-items:center;padding:0 170px 0 130px;font-size:18px;color:{TEXT_BODY};
  border-top:1px solid {BORDER};}}
.toc h3{{font-size:60px;letter-spacing:.02em;}}
.toc-grid{{flex:1;min-height:0;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));
  gap:18px 24px;margin-top:14px;align-content:center;}}
.toc-card{{display:flex;align-items:center;gap:20px;background:{BG_ALT};border:1px solid {BORDER};
  border-radius:14px;padding:20px 26px;min-height:0;}}
.toc-num{{font-family:{FONT_MONO};font-size:26px;font-weight:700;color:{BRAND_RED};flex:none;}}
.toc-title{{font-size:26px;font-weight:600;color:{TEXT_DARK};line-height:1.3;}}
.thanks{{background:{DARK_BG};align-items:center;justify-content:center;text-align:center;}}
.thanks-rule{{width:92px;height:6px;background:{BRAND_RED};border-radius:3px;margin-bottom:32px;}}
.thanks h1{{margin:0;font-size:84px;font-weight:700;color:#fff;letter-spacing:.06em;}}
.thanks p{{margin:22px 0 0;font-size:26px;color:#c9c9cf;}}
.thanks-customer{{margin-top:14px;font-family:{FONT_MONO};font-size:18px;letter-spacing:.12em;color:#8f949c;}}
'''


def generate_deck_html(proposal_md: str, meta: dict, output_html: str) -> str:
    """把技术建议书 markdown 渲染为 AICO-PPT 风格单文件 HTML 演示稿。"""
    meta = meta or {}
    sections = _parse_markdown(proposal_md)
    if not sections:
        sections = [('方案概述', [{'type': 'para', 'text': '暂无正文内容'}])]
    pages = _split_pages(sections)
    project = meta.get('project_name') or '昇腾AI大模型使能服务'
    title = meta.get('project_name') or '技术建议书'

    slides = [_cover_slide(title, meta), _toc_slide(sections)]
    total = len(pages)
    for i, page in enumerate(pages, start=1):
        slides.append(_content_slide(page, i, total, project))
    slides.append(_thanks_slide(meta))

    doc = (
        '<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="UTF-8">'
        f'<title>{_esc(title)}</title><style>{_DECK_CSS}</style></head><body>'
        '<div class="stage">' + ''.join(slides) + '</div></body></html>'
    )
    out = Path(output_html)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding='utf-8')
    return str(out)


def _find_chromium() -> str:
    env_path = os.environ.get('AICO_BROWSER_EXECUTABLE', '').strip()
    if env_path and Path(env_path).is_file():
        return env_path
    patterns = [
        '/home/app/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux-*/chrome-headless-shell',
        '/home/app/.cache/ms-playwright/chromium-*/chrome-linux*/chrome',
        str(Path.home() / '.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux-*/chrome-headless-shell'),
        str(Path.home() / '.cache/ms-playwright/chromium-*/chrome-linux*/chrome'),
    ]
    for pattern in patterns:
        hits = sorted(glob.glob(pattern), reverse=True)
        if hits:
            return hits[0]
    return ''


def _browser_env() -> dict:
    env = os.environ.copy()
    chromium = _find_chromium()
    if chromium:
        env['AICO_BROWSER_EXECUTABLE'] = chromium
    # 本地解压的 Chromium 运行库（无 root 环境补齐系统共享库）
    lib_dirs = []
    for base in ('/home/app/.local/aico-chromium-deps/root', str(Path.home() / '.local/aico-chromium-deps/root')):
        root = Path(base)
        if not root.is_dir():
            continue
        for pattern in ('usr/lib/*-linux-gnu', 'lib/*-linux-gnu', 'usr/lib', 'lib'):
            for d in sorted(root.glob(pattern)):
                if d.is_dir() and str(d) not in lib_dirs:
                    lib_dirs.append(str(d))
    if lib_dirs:
        existing = env.get('LD_LIBRARY_PATH', '')
        parts = lib_dirs + ([existing] if existing else [])
        env['LD_LIBRARY_PATH'] = ':'.join(parts)
    return env


def convert_html_to_pptx(html_path: str, pptx_path: str, timeout: int = 300) -> str:
    """调用 AICO-PPT 的 html2pptx 导出 PPTX：先可编辑模式，失败回退图片模式。"""
    if not CONVERT_SCRIPT.is_file():
        raise RuntimeError(f'AICO-PPT 导出脚本缺失：{CONVERT_SCRIPT}')
    env = _browser_env()
    last_err = ''
    for mode in ('editable', 'image'):
        proc = subprocess.run(
            [sys.executable, str(CONVERT_SCRIPT), str(html_path), str(pptx_path), '--mode', mode],
            cwd=str(AICO_DIR), env=env, capture_output=True, text=True, timeout=timeout,
        )
        if proc.returncode == 0 and Path(pptx_path).is_file():
            return pptx_path
        last_err = (proc.stderr or proc.stdout or '').strip()[-800:]
    raise RuntimeError(f'AICO-PPT 导出 PPTX 失败：{last_err}')


def generate_proposal_ppt(proposal_md: str, meta: dict, output_path: str,
                          html_output_path: str = None) -> str:
    """生成技术建议书方案汇报 PPT（AICO-PPT 华为红模板 + html2pptx 导出）。"""
    html_path = html_output_path or str(Path(output_path).with_suffix('.html'))
    generate_deck_html(proposal_md, meta, html_path)
    convert_html_to_pptx(html_path, output_path)
    return output_path
