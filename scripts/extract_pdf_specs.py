#!/usr/bin/env python3
"""
从 product_data/ 下的华为技术白皮书 PDF 中提取产品规格。

PDF 的「产品规格」章节通常是多页三列表格（指标项 | 指标规格 | 说明），
使用 pdfplumber 的表格提取可保留列对应关系。

输出：data/pdf-product-specs.json
  [{ name, source_file, pages, specs: [{指标项, 指标规格, 说明}] }]
"""

import json
import os
import re
import sys

try:
    import pdfplumber
except ImportError:
    print('缺少 pdfplumber，请先安装：python3 -m pip install pdfplumber', file=sys.stderr)
    raise

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PDF_DIR = os.path.join(BASE_DIR, 'product_data')
OUTPUT_FILE = os.path.join(BASE_DIR, 'data', 'pdf-product-specs.json')

# 各 PDF 中「产品规格」章节的起始页（1-based），由目录与正文比对得出
SPEC_START_PAGE = {
    'Atlas 300I Duo 推理卡 技术白皮书 12.pdf': 14,
    'Atlas 350 加速卡 技术白皮书.pdf': 13,
    'Atlas 650 服务器 技术白皮书-0730.pdf': 80,
    'Atlas 650E 服务器 技术白皮书.pdf': 80,
    'Atlas 800I A2 推理服务器 技术白皮书 11.pdf': 43,
    'Atlas 850 技术白皮书.pdf': 72,
    'Atlas 850E超节点 技术白皮书 05.pdf': 73,
}

# 规格表表头特征（用于过滤附录等无关表格）
HEADER_HINTS = ('指标项', '指标规格', '特征', '规格', '环境指标', '项目')
# 指标项列中出现这些词说明不是产品规格表
EXCLUDE_LABELS = ('缩略语', '术语', '修订记录')


def clean_cell(value):
    """清理单元格：去换行、压缩空白，保留 ● 分条。"""
    if not value:
        return ''
    text = value.replace('\r', '')
    lines = [re.sub(r'[ \t\u00a0]+', ' ', ln).strip() for ln in text.split('\n')]
    return ' '.join(ln for ln in lines if ln)


def clean_label(value):
    """指标项名称常被换行拆开（如 NPU模 组），去掉内部空白。"""
    return re.sub(r'\s+', '', clean_cell(value))


# 文件名推导的产品名 -> 页面展示名（白皮书标题更准确）
DISPLAY_NAME = {
    'Atlas 850': 'Atlas 850 超节点',
    'Atlas 850E超节点': 'Atlas 850E 超节点',
    'Atlas 650 服务器': 'Atlas 650 服务器',
    'Atlas 650E 服务器': 'Atlas 650E 服务器',
}


def product_name_from_file(filename):
    """从文件名推导产品名：去掉 '技术白皮书' 及其后的版本号。"""
    name = re.sub(r'\.pdf$', '', filename, flags=re.I)
    name = re.sub(r'\s*技术白皮书.*$', '', name).strip()
    return DISPLAY_NAME.get(name, name)


def extract_specs(pdf_path, start_page):
    specs, pages_used = [], []
    with pdfplumber.open(pdf_path) as pdf:
        for page_no in range(start_page - 1, len(pdf.pages)):
            page = pdf.pages[page_no]
            tables = page.extract_tables() or []
            for table in tables:
                if not table or not table[0]:
                    continue
                header = [clean_cell(c) for c in table[0]]
                if not any(h in ' '.join(header) for h in HEADER_HINTS):
                    continue
                # 列索引：指标项 / 指标规格 / 说明
                label_idx = 0
                value_idx = 1 if len(header) > 1 else None
                note_idx = 2 if len(header) > 2 else None
                if value_idx is None:
                    continue
                for row in table[1:]:
                    if not row or len(row) <= value_idx:
                        continue
                    label = clean_label(row[label_idx])
                    value = clean_cell(row[value_idx])
                    note = clean_cell(row[note_idx]) if note_idx is not None and len(row) > note_idx else ''
                    if not label or not value:
                        continue
                    if any(x in label for x in EXCLUDE_LABELS):
                        continue
                    specs.append({'指标项': label, '指标规格': value, '说明': note})
            if tables:
                pages_used.append(page_no + 1)
    return specs, pages_used


def main():
    if not os.path.isdir(PDF_DIR):
        print(f'目录不存在: {PDF_DIR}', file=sys.stderr)
        return 1

    results = []
    for filename, start_page in SPEC_START_PAGE.items():
        pdf_path = os.path.join(PDF_DIR, filename)
        if not os.path.exists(pdf_path):
            print(f'跳过（文件不存在）: {filename}')
            continue
        specs, pages = extract_specs(pdf_path, start_page)
        results.append({
            'name': product_name_from_file(filename),
            'source_file': filename,
            'spec_pages': pages,
            'count': len(specs),
            'specs': specs,
        })
        print(f'{filename}: {len(specs)} 项规格（页 {pages[0] if pages else "-"}-{pages[-1] if pages else "-"}）')

    os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)
    with open(OUTPUT_FILE, 'w', encoding='utf-8') as f:
        json.dump({'source': 'product_data/*.pdf', 'products': results}, f, ensure_ascii=False, indent=2)
    print(f'\n已保存 -> {OUTPUT_FILE}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
