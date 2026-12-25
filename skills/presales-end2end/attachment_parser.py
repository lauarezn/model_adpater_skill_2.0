"""需求文档/附件解析 — 从上传文件中提取纯文本，供需求解析使用。

支持格式：txt/md/csv/json/log、docx、pdf、xlsx、pptx。
解析在内存中完成，不落盘；单文件大小与提取长度受控，避免超长文本拖慢 LLM。
"""

import io
import os
import re
import sys
from pathlib import Path

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_CHARS_PER_FILE = 12000

TEXT_EXTS = {'.txt', '.md', '.markdown', '.csv', '.json', '.log', '.yaml', '.yml'}
SUPPORTED_EXTS = TEXT_EXTS | {'.docx', '.pdf', '.xlsx', '.pptx'}


def _ensure_site_packages_on_path():
    """服务由系统 Python 启动时，补齐虚拟环境中已安装的文档解析依赖。"""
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


def _decode_text(data: bytes) -> str:
    for enc in ('utf-8-sig', 'utf-8', 'gb18030'):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode('utf-8', errors='replace')


def _clean_text(text: str) -> str:
    text = (text or '').replace('\x00', '')
    text = re.sub(r'[ \t]+\n', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def _extract_docx(data: bytes) -> str:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(io.BytesIO(data))
    parts = []
    # 按正文顺序遍历段落与表格
    body = doc.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit('}', 1)[-1]
        if tag == 'p':
            text = Paragraph(child, doc).text.strip()
            if text:
                parts.append(text)
        elif tag == 'tbl':
            tbl = Table(child, doc)
            for row in tbl.rows:
                cells = [c.text.strip().replace('\n', ' ') for c in row.cells]
                if any(cells):
                    parts.append(' | '.join(cells))
    return '\n'.join(parts)


def _extract_pdf(data: bytes) -> str:
    from PyPDF2 import PdfReader

    reader = PdfReader(io.BytesIO(data))
    parts = []
    for page in reader.pages[:60]:
        try:
            text = page.extract_text() or ''
        except Exception:
            text = ''
        if text.strip():
            parts.append(text.strip())
    if not parts:
        raise ValueError('PDF 未提取到可用文本（可能是扫描件，需先 OCR 或提供 Word/文本版）')
    return '\n\n'.join(parts)


def _extract_xlsx(data: bytes) -> str:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts = []
    try:
        for ws in wb.worksheets:
            rows = []
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i >= 400:
                    rows.append('...（该表行数较多，已截断）')
                    break
                cells = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if cells:
                    rows.append(' | '.join(cells))
            if rows:
                parts.append(f'【工作表：{ws.title}】\n' + '\n'.join(rows))
    finally:
        wb.close()
    return '\n\n'.join(parts)


def _extract_pptx(data: bytes) -> str:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    parts = []
    for idx, slide in enumerate(prs.slides, start=1):
        texts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                t = shape.text_frame.text.strip()
                if t:
                    texts.append(t)
            if getattr(shape, 'has_table', False) and shape.has_table:
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells]
                    if any(cells):
                        texts.append(' | '.join(cells))
        if texts:
            parts.append(f'【第 {idx} 页】\n' + '\n'.join(texts))
    return '\n\n'.join(parts)


def extract_text_from_bytes(filename: str, data: bytes) -> dict:
    """从文件字节流提取文本，返回 {'filename','ext','chars','text'}。"""
    name = os.path.basename(filename or '未命名文件')
    ext = Path(name).suffix.lower()
    if not data:
        raise ValueError('文件内容为空')
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f'文件超过 {MAX_FILE_BYTES // (1024 * 1024)}MB 限制')
    if ext not in SUPPORTED_EXTS:
        raise ValueError(f'不支持的文件类型 {ext or "（无扩展名）"}，'
                         f'支持 txt/md/csv/docx/pdf/xlsx/pptx')

    if ext in TEXT_EXTS:
        text = _decode_text(data)
    elif ext == '.docx':
        text = _extract_docx(data)
    elif ext == '.pdf':
        text = _extract_pdf(data)
    elif ext == '.xlsx':
        text = _extract_xlsx(data)
    elif ext == '.pptx':
        text = _extract_pptx(data)
    else:
        raise ValueError(f'不支持的文件类型 {ext}')

    text = _clean_text(text)
    if not text:
        raise ValueError('未从文件中提取到文本内容')
    if len(text) > MAX_CHARS_PER_FILE:
        text = text[:MAX_CHARS_PER_FILE] + '\n...（内容过长已截断）'
    return {'filename': name, 'ext': ext, 'chars': len(text), 'text': text}


def extract_text(filename: str, data: bytes) -> str:
    """兼容简化调用：仅返回提取后的文本。"""
    return extract_text_from_bytes(filename, data)['text']
