#!/usr/bin/env python3
"""
抓取 NVIDIA 数据中心 GPU 产品规格。

说明：nvidia.cn 产品页已改版为营销内容，规格表位于 nvidia.com 同源产品页，
本脚本以英文站产品页为规格来源，输出统一结构供后续汇总/合并使用。
"""

import argparse
import html as html_lib
import json
import os
import re
import sys
import time
import urllib.request

try:
    from bs4 import BeautifulSoup
except ImportError:
    os.system(f'{sys.executable} -m pip install beautifulsoup4 -q')
    from bs4 import BeautifulSoup

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, 'data')
OUT_FILE = os.path.join(DATA_DIR, 'nvidia-gpu-specs.json')

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept-Language': 'en-US,en;q=0.9',
}

# 产品页：key 为展示用产品族名称
PRODUCT_PAGES = {
    'GB300 NVL72': 'https://www.nvidia.com/en-us/data-center/gb300-nvl72/',
    'GB200 NVL72': 'https://www.nvidia.com/en-us/data-center/gb200-nvl72/',
    'B200 (HGX)': 'https://www.nvidia.com/en-us/data-center/b200/',
    'H200': 'https://www.nvidia.com/en-us/data-center/h200/',
    'H100': 'https://www.nvidia.com/en-us/data-center/h100/',
    'A100': 'https://www.nvidia.com/en-us/data-center/a100/',
    'L40S': 'https://www.nvidia.com/en-us/data-center/l40s/',
    'L4': 'https://www.nvidia.com/en-us/data-center/l4/',
    'RTX PRO 6000 Blackwell 服务器版':
        'https://www.nvidia.com/en-us/data-center/rtx-pro-6000-blackwell-server-edition/',
    'DGX B300': 'https://www.nvidia.com/en-us/data-center/dgx-b300/',
    'DGX B200': 'https://www.nvidia.com/en-us/data-center/dgx-b200/',
    'RTX A5500': 'https://www.nvidia.com/en-us/products/workstations/rtx-a5500/',
}

SPEC_KEYS = (
    'GPU Memory', 'Memory Bandwidth', 'Tensor Core', 'FP16', 'FP8', 'FP4',
    'Form Factor', 'TDP', 'Interconnect', 'Decoders', 'MIG',
)


def fetch(url, retries=4, timeout=30):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode('utf-8', 'replace')
        except Exception as e:  # 网络偶发 DNS 抖动，重试
            last = e
            time.sleep(1.5 * (i + 1))
    raise last


def clean(node):
    for br in node.find_all('br'):
        br.replace_with(' / ')
    for sup in node.find_all('sup'):
        sup.decompose()  # 脚注上标，规格值中无意义
    text = node.get_text(' ', strip=True)
    text = html_lib.unescape(text)
    # 部分页面把上标写成转义文本 &lt;sup&gt;n&lt;/sup&gt;
    text = re.sub(r'<sup>.*?</sup>', '', text, flags=re.S)
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'[¹²³⁴⁵⁶⁷⁸⁹⁰]+', '', text)  # 脚注上标字符
    return re.sub(r'\s+', ' ', text).strip()


def parse_tables(html):
    """用 BeautifulSoup 解析，避免表头属性被误当作文本。"""
    out = []
    soup = BeautifulSoup(html, 'html.parser')
    for table in soup.find_all('table'):
        rows, has_head = [], False
        for idx, tr in enumerate(table.find_all('tr')):
            ths, tds = tr.find_all('th'), tr.find_all('td')
            cells = [clean(c) for c in ths + tds]
            if not cells:
                continue
            # 官网型号表首列通常为空（型号名从第二列起），据此判定表头行
            if idx == 0 and cells and cells[0] == '':
                has_head = True
            rows.append(cells)
        if not rows:
            continue
        out.append({
            'headers': rows[0],
            'rows': rows[1:] if has_head else rows,
            'has_head': has_head,
        })
    return out


def pick_spec_table(tables):
    """选择规格表：优先命中内存/算力等关键词最多的表"""
    best, best_score = None, 0
    for t in tables:
        body = t['rows']
        if len(body) < 4:
            continue
        score = sum(1 for r in body if r and any(k.lower() in r[0].lower() for k in SPEC_KEYS))
        if score > best_score:
            best, best_score = t, score
    return best if best_score >= 1 else None


def build_entry(name, url, html):
    tables = parse_tables(html)
    table = pick_spec_table(tables)
    if not table:
        return None

    headers = table['headers']
    if headers and not headers[0]:
        headers[0] = 'Item'

    if table['has_head']:
        # 多列表头才视为多型号；两列表头是“指标 | 描述”，仍属单产品
        variants = headers[1:] if len(headers) >= 3 else [name]
        body_rows = table['rows']
    else:
        # 无表头（如 DGX 规格表），全部行都是数据
        variants = [name]
        body_rows = table['rows']

    specs = {}
    for row in body_rows:
        if len(row) < 2:
            continue
        key = row[0].strip()
        if not key:
            continue
        vals = row[1:]
        # 型号变体 -> 规格值
        per_variant = {}
        for i, v in enumerate(vals):
            vname = variants[i] if i < len(variants) else f'Variant {i + 1}'
            if v:
                per_variant[vname] = v
        if per_variant:
            specs[key] = per_variant

    return {
        'name': name,
        'source': url,
        'variants': variants,
        'specs': specs,
    }


def main():
    parser = argparse.ArgumentParser(description='抓取 NVIDIA 数据中心 GPU 规格')
    parser.add_argument('--out', default=OUT_FILE)
    args = parser.parse_args()

    result = []
    for name, url in PRODUCT_PAGES.items():
        try:
            html = fetch(url)
        except Exception as e:
            print(f'[FAIL] {name}: {type(e).__name__} {e}', file=sys.stderr)
            continue
        entry = build_entry(name, url, html)
        if not entry:
            print(f'[SKIP] {name}: 未找到规格表', file=sys.stderr)
            continue
        entry['fetchedAt'] = time.strftime('%Y-%m-%d %H:%M:%S')
        result.append(entry)
        print(f'[OK] {name}: variants={entry["variants"]} specs={len(entry["specs"])}')
        time.sleep(0.8)

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f'\n保存 {len(result)} 个产品族 -> {args.out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
