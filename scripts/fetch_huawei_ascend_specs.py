#!/usr/bin/env python3
"""
从华为企业支持站点抓取昇腾 / Atlas 产品的技术规格。

原理：
  该站点默认对浏览器 UA 返回客户端渲染的空壳，但对搜索引擎爬虫（Googlebot 等）
  会返回服务端渲染（SSR）的完整 HTML。因此使用爬虫 UA 即可直接解析：

    产品页 -> 文档列表（用户指南 / 产品描述）
           -> 文档目录 -> 「产品规格 / 技术规格」章节
           -> 章节内的指标表格（指标项 | 指标规格 | 说明）

输入：data/huawei-ascend-products.json（由 fetch_huawei_products.py 生成）
输出：data/huawei-ascend-specs.json

用法：
  python3 scripts/fetch_huawei_ascend_specs.py --limit 2     # 先小样本试跑
  python3 scripts/fetch_huawei_ascend_specs.py               # 全量抓取
  python3 scripts/fetch_huawei_ascend_specs.py --only "Atlas 800I A3"
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from html import unescape

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, 'data')
CATALOG_FILE = os.path.join(DATA_DIR, 'huawei-ascend-products.json')
OUTPUT_FILE = os.path.join(DATA_DIR, 'huawei-ascend-specs.json')

BASE_URL = 'https://support.huawei.com'
# 使用搜索引擎 UA 触发服务端渲染（返回完整 HTML 而非 SPA 空壳）
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)',
    'Accept': 'text/html,application/xhtml+xml',
    'Accept-Language': 'zh-CN,zh;q=0.9',
    'Cookie': 'lang=zh',
}
TIMEOUT = 30
REQUEST_INTERVAL = 0.6  # 请求间隔，避免给对方站点造成压力

# 文档优先级：用户指南 / 产品描述里通常含完整产品规格
DOC_KEYWORDS = ('用户指南', '产品描述', '配置指南', '产品文档')
# 规格章节关键词。整机文档多为「产品规格 / 技术规格」，
# 标卡与边缘设备则拆成「基本规格 / 环境条件 / 电源管理 / 散热规格」等子章节。
SPEC_KEYWORDS = re.compile(
    r'产品规格|技术规格|规格参数|硬件规格|基本规格|散热规格'
    r'|环境条件|时钟要求|热插拔|电源管理|物理规格|环境规格|电源规格')


def fetch(url, timeout=TIMEOUT, retries=3):
    """请求页面，DNS/网络抖动时重试。"""
    last_error = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode('utf-8', errors='replace')
        except Exception as e:
            last_error = e
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    raise last_error


def clean_text(html):
    text = re.sub(r'<[^>]+>', ' ', html or '')
    text = unescape(text)
    return re.sub(r'\s+', ' ', text).strip()


def extract_links(html):
    """返回 [(绝对URL, 标题)]，过滤空标题并去重。"""
    links, seen = [], set()
    for href, inner in re.findall(r'<a[^>]+href="([^"]+)"[^>]*>([\s\S]{0,200}?)</a>', html):
        title = clean_text(inner)
        if not title:
            continue
        url = href if href.startswith('http') else BASE_URL + href
        key = (url, title)
        if key in seen:
            continue
        seen.add(key)
        links.append((url, title))
    return links


# 产品名中的通用后缀词，提取型号关键字时截断
STOP_WORDS = {
    'server', 'superpod', 'pod', 'supernode', 'lite', 'pro', 'max', 'flex',
    '2up', 'box16', 'kit', 'developer', 'inference', 'training', 'solution',
    'hdk', 'component', 'duo', 'soc',
}


def model_key(name):
    """提取型号关键字：Atlas 800I A3 Server -> atlas800ia3。"""
    keep = []
    for word in re.findall(r'[A-Za-z0-9]+', name):
        if word.lower() in STOP_WORDS and keep:
            break
        keep.append(word)
    return ''.join(keep).lower()


def rank_docs(links, product_name):
    """返回本产品自己的用户指南 / 产品描述文档，按优先级排序。

    产品页会链接到大量配件手册（RAID 卡、网卡、灵衢总线等），
    必须要求文档标题包含产品型号关键字，否则会抓错规格。
    """
    key = model_key(product_name)
    scored = []
    for url, title in links:
        if '/doc/EDOC' not in url:
            continue
        title_key = re.sub(r'[\s\-_/]+', '', title).lower()
        if key not in title_key:
            continue
        if '用户指南' in title:
            score = 0
        elif '产品描述' in title:
            score = 1
        elif '配置指南' in title:
            score = 2
        else:
            continue
        scored.append((score, url, title))
    scored.sort(key=lambda x: x[0])
    return [(url, title) for _, url, title in scored]


def find_spec_chapters(links, exclude_url=None, limit=5):
    """在文档目录中定位规格章节，返回按优先级排序的 [(url, title)]。

    「技术规格」「环境规格」「物理规格」「电源规格」等并列子章节都会返回，
    以便合并出完整规格；exclude_url 用于跳过当前页自身。
    """
    priority = ('技术规格', '产品规格', '基本规格', '规格参数', '硬件规格', '散热规格',
                '环境规格', '物理规格', '电源规格', '环境条件', '时钟要求', '热插拔', '电源管理')
    matched = []
    for url, title in links:
        if '/doc/' not in url or (exclude_url and url == exclude_url):
            continue
        if not SPEC_KEYWORDS.search(title):
            continue
        rank = next((i for i, kw in enumerate(priority) if kw in title), len(priority))
        matched.append((rank, url, title))
    matched.sort(key=lambda x: x[0])
    # 同一 URL 只保留一次
    seen, result = set(), []
    for _, url, title in matched:
        if url in seen:
            continue
        seen.add(url)
        result.append((url, title))
        if len(result) >= limit:
            break
    return result


def parse_spec_tables(html):
    """解析页面内的指标表格，返回 [{指标项: 值, ...}]。

    只接受「指标项 / 规格 / 参数」类表格，避免把配件对比表当成整机规格。
    """
    records = []
    for table in re.findall(r'<table[\s\S]*?</table>', html):
        rows = re.findall(r'<tr[\s\S]*?</tr>', table)
        if len(rows) < 3:
            continue
        header = [clean_text(c) for c in re.findall(r'<t[dh][^>]*>([\s\S]*?)</t[dh]>', rows[0])]
        if not header:
            continue
        header_text = ' '.join(header)
        if not re.search(r'指标项|规格|参数|项目', header_text):
            continue
        for row in rows[1:]:
            cells = [clean_text(c) for c in re.findall(r'<t[dh][^>]*>([\s\S]*?)</t[dh]>', row)]
            if not cells or len(cells) < 2:
                continue
            records.append(dict(zip(header, cells)))
    return records


def fetch_product_specs(product):
    """抓取单个产品的规格，返回 dict；失败返回带 error 的 dict。"""
    name = product['name']
    result = {'id': product['id'], 'name': name, 'url': product['url'], 'specs': [], 'source': {}}
    try:
        product_html = fetch(product['url'])
        time.sleep(REQUEST_INTERVAL)
        candidates = rank_docs(extract_links(product_html), name)
        if not candidates:
            result['error'] = '未找到可在线查看的产品文档'
            return result

        # 依次尝试候选文档，直到找到含规格章节且有表格的
        for doc_url, doc_title in candidates[:4]:
            doc_html = fetch(doc_url)
            time.sleep(REQUEST_INTERVAL)

            chapters = find_spec_chapters(extract_links(doc_html))
            if not chapters:
                continue

            records = []
            chapter_titles = []
            for chapter_url, chapter_title in chapters:
                chapter_html = fetch(chapter_url)
                time.sleep(REQUEST_INTERVAL)
                chapter_records = parse_spec_tables(chapter_html)
                chapter_titles.append(chapter_title)

                # 章节可能是导航页（无表格），继续向下找其子章节
                if not chapter_records:
                    for sub_url, sub_title in find_spec_chapters(
                            extract_links(chapter_html), exclude_url=chapter_url):
                        sub_html = fetch(sub_url)
                        time.sleep(REQUEST_INTERVAL)
                        sub_records = parse_spec_tables(sub_html)
                        if sub_records:
                            chapter_records.extend(sub_records)
                            if sub_title not in chapter_titles:
                                chapter_titles.append(sub_title)

                records.extend(chapter_records)

            if records:
                result['specs'] = records
                result['source'] = {
                    'doc': doc_title, 'doc_url': doc_url,
                    'chapters': chapter_titles,
                }
                return result

        result['error'] = '文档中未解析到规格表格'
    except Exception as e:
        result['error'] = f'{type(e).__name__}: {e}'
    return result


def load_catalog():
    if not os.path.exists(CATALOG_FILE):
        raise FileNotFoundError(
            f'缺少 {CATALOG_FILE}，请先运行: python3 scripts/fetch_huawei_products.py')
    with open(CATALOG_FILE, encoding='utf-8') as f:
        data = json.load(f)
    return data.get('products', [])


def main():
    parser = argparse.ArgumentParser(description='抓取昇腾/Atlas 产品技术规格')
    parser.add_argument('--limit', type=int, default=0, help='仅处理前 N 个产品（0 表示全部）')
    parser.add_argument('--only', default='', help='仅处理名称包含该字符串的产品')
    args = parser.parse_args()

    products = load_catalog()
    if args.only:
        products = [p for p in products if args.only.lower() in p['name'].lower()]
    if args.limit > 0:
        products = products[:args.limit]
    if not products:
        print('没有待处理的产品')
        return 1

    results = []
    for i, product in enumerate(products, 1):
        print(f"[{i}/{len(products)}] {product['name']} ...", end=' ', flush=True)
        item = fetch_product_specs(product)
        status = f"{len(item['specs'])} 项规格" if item.get('specs') else f"失败：{item.get('error')}"
        print(status)
        results.append(item)

        # 每处理一个就落盘，避免中途失败丢失进度
        with open(OUTPUT_FILE, 'w', encoding='utf-8') as f:
            json.dump({'source': CATALOG_FILE, 'count': len(results), 'products': results},
                      f, ensure_ascii=False, indent=2)

    ok = sum(1 for r in results if r.get('specs'))
    print(f'\n完成：{ok}/{len(results)} 个产品解析到规格 -> {OUTPUT_FILE}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
