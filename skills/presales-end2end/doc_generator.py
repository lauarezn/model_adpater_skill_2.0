"""
文档生成引擎 — Word（技术建议书/服务建议书）和 Excel（报价单）的生成工具。

复用 python-docx / openpyxl 标准库，输出格式参考原有的报价器数据与售前推荐报告结构。
所有 docx 输出采用通用的昇腾蓝主题配色。
"""

import os
import re
import json
import sys
import tarfile
import datetime
from pathlib import Path


def _ensure_site_packages_on_path():
    """服务由系统 Python 启动时，补齐虚拟环境中已安装的文档依赖路径。"""
    candidates = []
    if os.environ.get('MODEL_ADAPTER_SITE_PACKAGES'):
        candidates.append(os.environ['MODEL_ADAPTER_SITE_PACKAGES'])
    venv_dir = os.environ.get('VIRTUAL_ENV')
    if venv_dir:
        candidates += [str(p) for p in Path(venv_dir).glob('lib/python*/site-packages')]
    candidates += [str(p) for p in Path('/app/.venv').glob('lib/python*/site-packages')]
    for p in candidates:
        if p and os.path.isdir(p) and p not in sys.path:
            sys.path.append(p)


_ensure_site_packages_on_path()

try:
    from docx import Document
    from docx.shared import Inches, Pt, Cm, RGBColor, Emu
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.section import WD_ORIENT
    from docx.oxml.ns import qn, nsdecls
    from docx.oxml import parse_xml
    DOCX_AVAILABLE = True
except ImportError:
    DOCX_AVAILABLE = False

try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    EXCEL_AVAILABLE = True
except ImportError:
    EXCEL_AVAILABLE = False

try:
    from pptx import Presentation
    from pptx.util import Inches as PptInches, Pt as PptPt
    from pptx.dml.color import RGBColor as PptRGB
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    from pptx.enum.shapes import MSO_SHAPE
    PPTX_AVAILABLE = True
except ImportError:
    PPTX_AVAILABLE = False

# ============ 常量 ============
# 昇腾蓝主题色（python-docx 缺失时不提前构造，避免模块导入即报 NameError）
if DOCX_AVAILABLE:
    ASCEND_BLUE = RGBColor(0x00, 0x6D, 0xB9)
    ASCEND_DARK = RGBColor(0x00, 0x3D, 0x6B)
    ASCEND_LIGHT = RGBColor(0xE8, 0xF0, 0xF8)
    WHITE = RGBColor(0xFF, 0xFF, 0xFF)
    BLACK = RGBColor(0x33, 0x33, 0x33)
    GRAY = RGBColor(0x66, 0x66, 0x66)
    LIGHT_GRAY = RGBColor(0xF5, 0xF5, 0xF5)

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DATA_DIR = BASE_DIR / 'data'


def _load_quote_template() -> dict:
    """读取知识层报价单模板 data/templates/quote_template.json。

    文件缺失或损坏时返回空 dict，调用方回退到内置表头与条款。
    """
    path = DATA_DIR / 'templates' / 'quote_template.json'
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return {}


def fill_placeholders(text: str, values: dict) -> str:
    """替换模板中的 {{key}} 占位符。"""
    out = text or ''
    for k, v in (values or {}).items():
        out = out.replace('{{' + k + '}}', str(v if v is not None else ''))
    return out


def _ensure_docx():
    if not DOCX_AVAILABLE:
        raise RuntimeError("python-docx 未安装: pip install python-docx")


def _ensure_excel():
    if not EXCEL_AVAILABLE:
        raise RuntimeError("openpyxl 未安装: pip install openpyxl")


def _add_heading(doc, text, level=1):
    """添加带主题色的标题段落"""
    h = doc.add_heading(text, level=level)
    for run in h.runs:
        if level == 1:
            run.font.color.rgb = ASCEND_DARK
        elif level == 2:
            run.font.color.rgb = ASCEND_BLUE
        elif level == 3:
            run.font.color.rgb = ASCEND_DARK
    return h


def _add_para(doc, text, bold=False, color=None, font_size=None, alignment=None):
    """添加普通段落"""
    p = doc.add_paragraph()
    run = p.add_run(text)
    run.font.color.rgb = color or BLACK
    if bold:
        run.bold = True
    if font_size:
        run.font.size = Pt(font_size)
    if alignment:
        p.alignment = alignment
    return p


def _add_table(doc, headers, rows, col_widths=None):
    """添加格式化表格"""
    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    table.style = 'Light Grid Accent 1'
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    # 表头
    for i, h in enumerate(headers):
        cell = table.rows[0].cells[i]
        cell.text = h
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True
                run.font.color.rgb = WHITE
                run.font.size = Pt(10)
        # 蓝色背景
        shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="006DB9"/>')
        cell._tc.get_or_add_tcPr().append(shading)
    # 数据行
    for r_idx, row_data in enumerate(rows):
        for c_idx, val in enumerate(row_data):
            cell = table.rows[r_idx + 1].cells[c_idx]
            cell.text = str(val)
            for paragraph in cell.paragraphs:
                for run in paragraph.runs:
                    run.font.size = Pt(9.5)
                    run.font.color.rgb = BLACK
            # 交替行背景
            if r_idx % 2 == 1:
                shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="E8F0F8"/>')
                cell._tc.get_or_add_tcPr().append(shading)
    return table


def _set_page_a4(doc):
    """设置 A4 纸型等默认页面布局"""
    section = doc.sections[0]
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.5)
    section.bottom_margin = Cm(2.5)
    section.left_margin = Cm(2.8)
    section.right_margin = Cm(2.8)


def _add_cover_page(doc, title, subtitle, meta_info):
    """添加封面页"""
    for _ in range(4):
        doc.add_paragraph()
    # 主标题
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(title)
    run.font.size = Pt(26)
    run.bold = True
    run.font.color.rgb = ASCEND_DARK
    # 分割线
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run('━' * 36)
    run.font.color.rgb = ASCEND_BLUE
    run.font.size = Pt(12)
    # 副标题
    if subtitle:
        doc.add_paragraph()
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(subtitle)
        run.font.size = Pt(16)
        run.font.color.rgb = ASCEND_BLUE
    for _ in range(6):
        doc.add_paragraph()
    # 元信息
    for k, v in meta_info.items():
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(f'{k}：{v}')
        run.font.size = Pt(11)
        run.font.color.rgb = GRAY
    doc.add_page_break()


# ============ 公开 API ============

def _parse_md_table(block: list):
    """解析 markdown 表格块，返回 (表头, 数据行)；不是合法表格则返回 ([], [])。"""
    def cells(line):
        s = line.strip()
        if s.startswith('|'):
            s = s[1:]
        if s.endswith('|'):
            s = s[:-1]
        return [c.strip() for c in s.split('|')]

    rows = [cells(ln) for ln in block if ln.strip()]
    if len(rows) < 2:
        return [], []
    sep_idx = None
    for k, r in enumerate(rows):
        vals = [c for c in r if c]
        if vals and all(re.match(r'^:?-{2,}:?$', c) for c in vals):
            sep_idx = k
            break
    if sep_idx is None or sep_idx == 0:
        return [], []
    headers = rows[sep_idx - 1]
    data = rows[sep_idx + 1:]
    width = len(headers)
    data = [(r + [''] * width)[:width] for r in data]
    return headers, data


def _strip_md_emphasis(text: str) -> str:
    """去掉 markdown 粗体/行内代码标记，避免 Word 中露出 ** 或反引号。"""
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    text = re.sub(r'__(.+?)__', r'\1', text)
    return text.replace('`', '')


def generate_technical_proposal(proposal_md: str, meta: dict, output_path: str) -> str:
    """根据 Markdown 文本生成技术建议书 Word 文档

    Args:
        proposal_md: LLM 生成的 markdown 格式建议书正文
        meta: 元信息 dict，含 {客户名称, 项目名称, 文档编号, 日期, 版本} 等
        output_path: 输出 .docx 文件路径
    Returns:
        输出的文件路径
    """
    _ensure_docx()
    doc = Document()
    _set_page_a4(doc)
    # 封面
    _add_cover_page(doc, '昇腾AI使能服务\n技术建议书',
                    meta.get('project_name', ''),
                    {'客户名称': meta.get('customer', ''),
                     '文档编号': meta.get('doc_no', ''),
                     '日期': meta.get('date', datetime.date.today().strftime('%Y年%m月%d日')),
                     '版本': meta.get('version', 'V1.0'),
                     '密级': '内部公开'})
    # 目录页（占位）
    _add_heading(doc, '目  录', level=1)
    _add_para(doc, '（生成目录：请在 Word 中右键更新域）', color=GRAY)
    doc.add_page_break()
    # 正文
    _add_heading(doc, '1. 文档概述', level=1)
    _add_para(doc, f'本文档为{meta.get("customer", "")}基于昇腾AI平台的大模型AI使能服务技术建议书，'
                   f'旨在为客户提供完整的技术方案与服务交付计划。')
    # 将 markdown 正文转为 Word 段落
    lines = proposal_md.split('\n')
    idx = 0
    while idx < len(lines):
        line = lines[idx].strip()
        idx += 1
        if not line:
            continue
        # 表格：连续以 | 开头的行作为一个表格块
        if line.startswith('|'):
            block = [line]
            while idx < len(lines) and lines[idx].strip().startswith('|'):
                block.append(lines[idx].strip())
                idx += 1
            headers, rows = _parse_md_table(block)
            if headers:
                _add_table(doc, headers, rows)
                doc.add_paragraph()
            else:
                # 不是合法表格（如输出被截断），按普通段落保底
                for ln in block:
                    _add_para(doc, _strip_md_emphasis(ln))
            continue
        line = _strip_md_emphasis(line)
        # 标题
        h_match = re.match(r'^(#{1,4})\s+(.+)$', line)
        if h_match:
            level = len(h_match.group(1))
            text = h_match.group(2)
            _add_heading(doc, text, level=level)
            continue
        # 引用块
        if line.startswith('> '):
            _add_para(doc, line[2:], color=GRAY)
            continue
        # 列表项
        if line.startswith('- ') or line.startswith('* '):
            p = doc.add_paragraph(line[2:], style='List Bullet')
            continue
        if re.match(r'^\d+[\.\)]\s', line):
            p = doc.add_paragraph(line, style='List Number')
            continue
        # 普通段落
        _add_para(doc, line)
    # 附录
    doc.add_page_break()
    _add_heading(doc, '附录', level=1)
    _add_para(doc, f'文档版本：{meta.get("version", "V1.0")}')
    _add_para(doc, f'生成日期：{meta.get("date", datetime.date.today().strftime("%Y-%m-%d"))}')
    _add_para(doc, '本文档由AI使能服务Agent自动生成，仅供参考，最终以双方确认为准。')
    doc.save(output_path)
    return output_path


def generate_service_proposal(proposal_md: str, quote_items: list,
                               total_days: int, total_amount: float,
                               price_per_day: int, meta: dict,
                               output_path: str) -> str:
    """生成服务建议书（含报价明细的 Word 文档）

    Args:
        proposal_md: LLM 生成的方案 markdown 正文
        quote_items: 报价明细列表 [{code, name, days, price_per_day, amount}, ...]
        total_days: 总人天
        total_amount: 总金额
        price_per_day: 单人天单价
        meta: 元信息 {customer, project_name, ...}
        output_path: 输出 .docx 路径
    Returns:
        输出文件路径
    """
    _ensure_docx()
    doc = Document()
    _set_page_a4(doc)
    # 封面
    _add_cover_page(doc, '昇腾AI使能服务\n服务建议书',
                    meta.get('project_name', ''),
                    {'客户名称': meta.get('customer', ''),
                     '文档编号': meta.get('doc_no', ''),
                     '日期': meta.get('date', datetime.date.today().strftime('%Y年%m月%d日')),
                     '版本': meta.get('version', 'V1.0'),
                     '密级': '内部公开'})
    doc.add_page_break()
    # 正文
    lines = proposal_md.split('\n')
    for line in lines:
        line = line.strip()
        if not line:
            continue
        h_match = re.match(r'^(#{1,4})\s+(.+)$', line)
        if h_match:
            level = len(h_match.group(1))
            text = h_match.group(2)
            _add_heading(doc, text, level=level)
            continue
        if line.startswith('- ') or line.startswith('* '):
            p = doc.add_paragraph(line[2:], style='List Bullet')
            continue
        if re.match(r'^\d+[\.\)]\s', line):
            doc.add_paragraph(line, style='List Number')
            continue
        _add_para(doc, line)
    # 报价明细表
    doc.add_page_break()
    _add_heading(doc, '报价明细', level=1)
    _add_para(doc, f'单人天单价：¥{price_per_day:,} 元', bold=True)
    rows = []
    for item in quote_items:
        rows.append([item['code'], item['name'], str(item['days']),
                     f"¥{item['price_per_day']:,}", f"¥{item['amount']:,}"])
    _add_table(doc,
               ['服务编码', '服务名称', '人天数', '单价（元）', '金额（元）'],
               rows)
    doc.add_paragraph()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = p.add_run(f'合计：{total_days} 人天  |  ¥{total_amount:,} 元（大写：{_cn_upper_amount(total_amount)}）')
    run.bold = True
    run.font.color.rgb = ASCEND_DARK
    run.font.size = Pt(11)
    # 附录
    doc.add_page_break()
    _add_heading(doc, '附录', level=1)
    _add_para(doc, '附1：服务范围说明')
    _add_para(doc, '附2：交付验收标准')
    _add_para(doc, f'生成日期：{meta.get("date", datetime.date.today().strftime("%Y-%m-%d"))}')
    _add_para(doc, '本文档由AI使能服务Agent自动生成，仅供参考，最终以双方确认为准。')
    doc.save(output_path)
    return output_path


def generate_quote_excel(quote_items: list, total_days: int, total_amount: float,
                          price_per_day: int, customer: str, output_path: str) -> str:
    """生成报价单 Excel 文件

    Args:
        quote_items: 报价明细 [{code, name, days, price_per_day, amount}, ...]
        total_days: 总人天
        total_amount: 总金额
        price_per_day: 单人天单价
        customer: 客户名称
        output_path: 输出 .xlsx 路径
    Returns:
        输出文件路径
    """
    _ensure_excel()
    # 读取知识层模板（业务人员可调整表头/列宽/备注，无需改代码）
    tpl = _load_quote_template()
    tpl_cols = tpl.get('columns') or []
    theme = tpl.get('theme') or {}
    primary = theme.get('primary', '006DB9')
    dark = theme.get('dark', '003D6B')
    light = theme.get('light', 'E8F0F8')
    ncols = len(tpl_cols) if tpl_cols else 5

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = tpl.get('sheet_name', '报价单')
    # 样式定义
    header_font = Font(name='微软雅黑', size=11, bold=True, color='FFFFFF')
    header_fill = PatternFill(start_color=primary, end_color=primary, fill_type='solid')
    title_font = Font(name='微软雅黑', size=16, bold=True, color=dark)
    subtitle_font = Font(name='微软雅黑', size=10, color='666666')
    data_font = Font(name='微软雅黑', size=10)
    bold_font = Font(name='微软雅黑', size=10, bold=True)
    thin_border = Border(
        left=Side(style='thin', color='CCCCCC'),
        right=Side(style='thin', color='CCCCCC'),
        top=Side(style='thin', color='CCCCCC'),
        bottom=Side(style='thin', color='CCCCCC'),
    )
    center = Alignment(horizontal='center', vertical='center', wrap_text=True)
    left_align = Alignment(horizontal='left', vertical='center', wrap_text=True)
    right_align = Alignment(horizontal='right', vertical='center')
    # 行号跟踪
    r = 1
    # 标题
    last_col = get_column_letter(ncols)
    ws.merge_cells(f'A1:{last_col}1')
    cell = ws.cell(row=1, column=1, value=tpl.get('title', 'AI使能服务报价单'))
    cell.font = title_font
    cell.alignment = center
    r = 2
    # 客户信息（模板占位符）
    hdr = fill_placeholders(tpl.get('header', ''), {
        'customer': customer,
        'date': datetime.date.today().strftime('%Y-%m-%d'),
        'price_per_day': f'{price_per_day:,}',
    }) or f'客户：{customer}    日期：{datetime.date.today().strftime("%Y-%m-%d")}    单价：¥{price_per_day:,}/人天'
    ws.merge_cells(f'A{r}:{last_col}{r}')
    cell = ws.cell(row=r, column=1, value=hdr)
    cell.font = subtitle_font
    cell.alignment = left_align
    r = 3
    # 空行
    r = 4
    # 表头
    if tpl_cols:
        headers = [c.get('label', c.get('key', '')) for c in tpl_cols]
        col_widths = [c.get('width', 14) for c in tpl_cols]
        col_keys = [c.get('key', '') for c in tpl_cols]
    else:
        headers = ['服务编码', '服务名称', '人天数', '单价（元/人天）', '金额（元）']
        col_widths = [14, 40, 10, 16, 16]
        col_keys = ['code', 'name', 'days', 'price_per_day', 'amount']
    for c, (h, w) in enumerate(zip(headers, col_widths), start=1):
        cell = ws.cell(row=r, column=c, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center
        cell.border = thin_border
        ws.column_dimensions[get_column_letter(c)].width = w
    r += 1
    # 数据行（按模板列定义取值）
    for item in quote_items:
        for c, key in enumerate(col_keys, start=1):
            val = item.get(key, '')
            cell = ws.cell(row=r, column=c, value=val)
            cell.font = data_font
            col_cfg = tpl_cols[c - 1] if tpl_cols else {}
            align = col_cfg.get('align', 'left')
            cell.alignment = center if align == 'center' else (right_align if align == 'right' else left_align)
            if key in ('price_per_day', 'amount'):
                cell.number_format = '#,##0'
            cell.border = thin_border
        # 交替行
        if (r - 5) % 2 == 1:
            fill = PatternFill(start_color=light, end_color=light, fill_type='solid')
            for c in range(1, ncols + 1):
                ws.cell(row=r, column=c).fill = fill
        r += 1
    # 空行
    r += 1
    # 合计
    ws.merge_cells(f'A{r}:C{r}')
    cell = ws.cell(row=r, column=1,
                   value=fill_placeholders(tpl.get('total_label', ''), {'total_days': total_days})
                   or f'合计：{total_days} 人天')
    cell.font = bold_font
    cell.alignment = center
    cell.border = thin_border
    for c in range(2, 4):
        ws.cell(row=r, column=c).border = thin_border
    ws.cell(row=r, column=4, value='').border = thin_border
    total_cell = ws.cell(row=r, column=5, value=total_amount)
    total_cell.font = Font(name='微软雅黑', size=11, bold=True, color='003D6B')
    total_cell.alignment = right_align
    total_cell.number_format = '#,##0'
    total_cell.border = thin_border
    r += 1
    # 大写金额
    ws.merge_cells(f'A{r}:{last_col}{r}')
    cell = ws.cell(row=r, column=1,
                   value=fill_placeholders(tpl.get('capital_label', ''),
                                           {'total_amount_cn': _cn_upper_amount(total_amount)})
                   or f'人民币（大写）：{_cn_upper_amount(total_amount)}')
    cell.font = bold_font
    cell.alignment = Alignment(horizontal='left', vertical='center')
    r += 2
    # 备注（模板条款，逐条渲染）
    note_font = Font(name='微软雅黑', size=9, color='999999')
    ws.merge_cells(f'A{r}:{last_col}{r}')
    ws.cell(row=r, column=1, value='备注：').font = note_font
    r += 1
    notes = tpl.get('notes') or [
        '1. 以上报价不含硬件设备费用，仅含AI使能服务费；',
        '2. 有效期为报价之日起30天；',
        '3. 本文档由AI使能服务Agent自动生成，最终以双方确认为准。',
    ]
    note_values = {
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
        'total_days': total_days,
        'total_amount': f'{total_amount:,}',
        'total_amount_cn': _cn_upper_amount(total_amount),
        'price_per_day': f'{price_per_day:,}',
        'customer': customer,
    }
    for note in notes:
        ws.merge_cells(f'A{r}:{last_col}{r}')
        ws.cell(row=r, column=1, value=fill_placeholders(note, note_values)).font = note_font
        r += 1
    # 打印设置
    ws.page_setup.orientation = 'landscape'
    ws.page_setup.paper_size = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    wb.save(output_path)
    return output_path


def _parse_md_sections(md: str) -> list:
    """把建议书 markdown 解析为章节列表 [{'title': str, 'bullets': [str]}]。

    - '## ' 开头视为章节标题
    - '- ' / '* ' / '1. ' 开头视为要点
    - 表格行与引用块忽略；其余段落按句号/分号切分，取前 4 句作为要点
    """
    sections = []
    cur = None
    for raw in (md or '').split('\n'):
        line = raw.strip()
        if not line:
            continue
        h = re.match(r'^##+\s+(.+)$', line)
        if h:
            title = h.group(1).strip()
            # 去掉标题自带的序号，避免与 PPT 目录/页码序号重复
            title = re.sub(r'^(\d+[.)、]\s*|[一二三四五六七八九十]+[、.)]\s*)+', '', title).strip()
            cur = {'title': title or h.group(1).strip(), 'bullets': []}
            sections.append(cur)
            continue
        if cur is None:
            continue
        if re.match(r'^[-*]\s+', line):
            cur['bullets'].append(re.sub(r'^[-*]\s+', '', line))
        elif re.match(r'^\d+[.)]\s+', line):
            cur['bullets'].append(re.sub(r'^\d+[.)]\s+', '', line))
        elif line.startswith('|') or line.startswith('>'):
            continue
        else:
            sentences = [s.strip() for s in re.split(r'[。；;]', line) if s.strip()]
            cur['bullets'].extend(sentences[:4])
    # 每章最多 6 条，单条最长 90 字，避免溢出页面；同时去掉 markdown 强调标记
    for s in sections:
        cleaned = []
        for b in s['bullets']:
            b = re.sub(r'(\*\*|__|`)', '', b).strip()
            if b:
                cleaned.append(b[:90])
        s['bullets'] = cleaned[:6]
    return sections


def _generate_proposal_ppt_legacy(proposal_md: str, meta: dict, output_path: str) -> str:
    """legacy：python-pptx 直接生成方案汇报 PPT（AICO-PPT 不可用时的兜底）。

    Args:
        proposal_md: 建议书 markdown 正文
        meta: {'customer','project_name','date'} 等元信息
        output_path: 输出 .pptx 路径
    Returns:
        输出文件路径
    """
    if not PPTX_AVAILABLE:
        raise RuntimeError('python-pptx 未安装，无法生成 PPT')

    blue = PptRGB(0x00, 0x6D, 0xB9)
    dark = PptRGB(0x00, 0x3D, 0x6B)
    gray = PptRGB(0x66, 0x66, 0x66)

    prs = Presentation()
    prs.slide_width = PptInches(13.333)
    prs.slide_height = PptInches(7.5)
    blank = prs.slide_layouts[6]

    def add_text(slide, text, left, top, width, height, size, color,
                 bold=False, align=PP_ALIGN.LEFT):
        box = slide.shapes.add_textbox(PptInches(left), PptInches(top),
                                       PptInches(width), PptInches(height))
        tf = box.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.alignment = align
        run = p.add_run()
        run.text = text
        run.font.size = PptPt(size)
        run.font.bold = bold
        run.font.color.rgb = color
        return box

    def add_bar(slide, top=0.0, height=0.12):
        shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, PptInches(0),
                                       PptInches(top), prs.slide_width,
                                       PptInches(height))
        shape.fill.solid()
        shape.fill.fore_color.rgb = blue
        shape.line.fill.background()

    sections = _parse_md_sections(proposal_md)
    title = (meta or {}).get('project_name') or '昇腾AI使能服务'
    customer = (meta or {}).get('customer') or ''
    date = (meta or {}).get('date') or ''

    # 封面
    s = prs.slides.add_slide(blank)
    add_bar(s, 0, 0.2)
    add_text(s, title, 1.0, 2.2, 11.3, 1.4, 40, dark, bold=True, align=PP_ALIGN.CENTER)
    add_text(s, '技术方案汇报', 1.0, 3.5, 11.3, 0.8, 24, blue, align=PP_ALIGN.CENTER)
    if customer:
        add_text(s, f'客户：{customer}', 1.0, 4.6, 11.3, 0.6, 16, gray, align=PP_ALIGN.CENTER)
    if date:
        add_text(s, date, 1.0, 5.2, 11.3, 0.6, 14, gray, align=PP_ALIGN.CENTER)
    add_bar(s, 7.3, 0.2)

    # 目录
    if sections:
        s = prs.slides.add_slide(blank)
        add_bar(s, 0, 0.12)
        add_text(s, '目录', 0.8, 0.5, 11.7, 0.8, 30, dark, bold=True)
        top = 1.6
        for idx, sec in enumerate(sections[:10], start=1):
            add_text(s, f'{idx}. {sec["title"]}', 1.2, top, 11.0, 0.5, 16, gray)
            top += 0.52

    # 每章一页
    for idx, sec in enumerate(sections, start=1):
        s = prs.slides.add_slide(blank)
        add_bar(s, 0, 0.12)
        add_text(s, sec['title'], 0.8, 0.45, 11.7, 0.9, 26, dark, bold=True)
        add_text(s, '─' * 46, 0.8, 1.3, 11.7, 0.3, 10, blue)
        top = 1.8
        bullets = sec['bullets'] or ['（本章节内容详见技术建议书正文）']
        for b in bullets:
            if top > 6.6:
                break
            add_text(s, '• ' + b, 1.1, top, 11.3, 0.7, 15, gray)
            top += 0.72
        add_text(s, f'{idx} / {len(sections)}', 11.8, 7.0, 1.0, 0.35, 10, gray,
                 align=PP_ALIGN.RIGHT)

    # 结束页
    s = prs.slides.add_slide(blank)
    add_bar(s, 0, 0.2)
    add_text(s, '谢谢', 1.0, 3.0, 11.3, 1.2, 40, dark, bold=True, align=PP_ALIGN.CENTER)
    add_text(s, '昇腾AI使能服务团队', 1.0, 4.3, 11.3, 0.6, 16, gray, align=PP_ALIGN.CENTER)
    add_bar(s, 7.3, 0.2)

    prs.save(output_path)
    return output_path


def generate_proposal_ppt(proposal_md: str, meta: dict, output_path: str,
                          html_output_path: str = None) -> str:
    """根据技术建议书 markdown 生成方案汇报 PPT（16:9）。

    优先使用合并进本技能的 AICO-PPT 技能：生成华为红单文件 HTML 演示稿，
    再经 aico-ppt/scripts/html2pptx/convert.py 导出 PPTX；
    浏览器或导出链路不可用时回退到原有 python-pptx 生成。
    """
    try:
        import sys as _sys
        skill_dir = str(Path(__file__).resolve().parent)
        if skill_dir not in _sys.path:
            _sys.path.insert(0, skill_dir)
        import aico_ppt_adapter
        return aico_ppt_adapter.generate_proposal_ppt(
            proposal_md, meta, output_path, html_output_path=html_output_path)
    except Exception as exc:
        print(f'[aico-ppt] 导出失败，回退 python-pptx 生成：{exc}', flush=True)
        return _generate_proposal_ppt_legacy(proposal_md, meta, output_path)


def generate_battlepack(selected_ids: list, base_dir: str, output_path: str,
                        extra_md: str = None) -> str:
    """把选中的作战包资产打包为 tar.gz。

    依据 data/battlepack_index.json 查找 selected_ids 对应的 md 文件，
    连同 manifest.json 与索引本身一起归档；索引缺失时产出空包。
    extra_md 可选：额外写入的 markdown（如硬件对比结论与数据来源），归档为 compare-conclusion.md。

    Args:
        selected_ids: 作战包条目 ID 列表
        base_dir: 项目根目录（含 data/）
        output_path: 输出 .tar.gz 路径
        extra_md: 可选附加 markdown 内容
    Returns:
        输出文件路径
    """
    base = Path(base_dir)
    index_path = base / 'data' / 'battlepack_index.json'
    if not index_path.exists():
        # 无索引文件时创建空包
        with tarfile.open(output_path, 'w:gz') as tar:
            pass
        return output_path
    index = json.loads(index_path.read_text(encoding='utf-8'))
    # 查找所有匹配项
    all_items = []
    for cat in index.get('categories', []):
        all_items.extend(cat.get('items', []))
    item_map = {it['id']: it for it in all_items}
    with tarfile.open(output_path, 'w:gz') as tar:
        # 添加清单文件
        manifest = []
        for sid in selected_ids:
            it = item_map.get(sid)
            if it:
                manifest.append(it)
                # 如果有实际文件路径且文件存在，则打包
                if it.get('file') and (base / it['file']).exists():
                    tar.add(str(base / it['file']), arcname=it['file'])
        # 打包清单
        import io
        manifest_content = json.dumps(manifest, ensure_ascii=False, indent=2)
        info = tarfile.TarInfo(name='manifest.json')
        info.size = len(manifest_content.encode('utf-8'))
        tar.addfile(info, io.BytesIO(manifest_content.encode('utf-8')))
        # 打包索引（供解包参考）
        index_content = json.dumps(index, ensure_ascii=False, indent=2)
        info2 = tarfile.TarInfo(name='battlepack_index.json')
        info2.size = len(index_content.encode('utf-8'))
        tar.addfile(info2, io.BytesIO(index_content.encode('utf-8')))
        # 附加硬件对比结论与数据来源
        if extra_md:
            extra_content = extra_md.encode('utf-8')
            info3 = tarfile.TarInfo(name='compare-conclusion.md')
            info3.size = len(extra_content)
            tar.addfile(info3, io.BytesIO(extra_content))
    return output_path


def _cn_upper_amount(num):
    """金额转人民币大写"""
    units = ['', '拾', '佰', '仟', '万', '拾', '佰', '仟', '亿', '拾', '佰', '仟', '万亿']
    nums = '零壹贰叁肆伍陆柒捌玖'
    num = int(round(num))
    if num == 0:
        return '零元整'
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
    units = ['', '拾', '佰', '仟']
    if val == 0:
        return '零'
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
            s += nums[d] + units[pos]
    return s
