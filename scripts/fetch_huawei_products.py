#!/usr/bin/env python3
"""
从华为企业支持站点抓取昇腾 / Atlas 产品清单。

主入口（分类页，用搜索引擎 UA 触发服务端渲染）：
  - 边缘计算与一体机：
    https://support.huawei.com/enterprise/zh/category/edge-computing-and-server-pid-1789547439226
  - 昇腾计算：
    https://support.huawei.com/enterprise/zh/category/ascend-computing-pid-1557196528909

回退入口（全站产品目录接口，分类页失败时使用）：
  https://support.huawei.com/supportgateway/mysupport/v1/enterprise/index/all-product?mid=SUPE_DOC

说明：
  - 分类页默认对浏览器 UA 返回客户端渲染空壳，对爬虫 UA 返回 SSR 完整 HTML。
  - 分类页能覆盖全站接口按名称前缀筛不到的型号（A300I A2、A800-9000 等）。
  - 本脚本只抓产品清单，产品文档正文由 fetch_huawei_ascend_specs.py 负责。

用法：
  python3 scripts/fetch_huawei_products.py            # 抓取并保存
  python3 scripts/fetch_huawei_products.py --diff     # 抓取后与 hardware.json 对比
"""

import argparse
import json
import os
import re
import sys
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, 'data')
OUTPUT_FILE = os.path.join(DATA_DIR, 'huawei-ascend-products.json')
HARDWARE_FILE = os.path.join(DATA_DIR, 'hardware.json')

API_URL = ('https://support.huawei.com/supportgateway/mysupport/v1/'
           'enterprise/index/all-product?mid=SUPE_DOC')
PRODUCT_BASE = 'https://support.huawei.com/enterprise/zh/'

# 昇腾相关的两个产品分类页（作为主入口，能覆盖 API 目录里以 A300/A800 命名的产品）
CATEGORY_PAGES = {
    '边缘计算与一体机': 'https://support.huawei.com/enterprise/zh/category/edge-computing-and-server-pid-1789547439226',
    '昇腾计算': 'https://support.huawei.com/enterprise/zh/category/ascend-computing-pid-1557196528909',
}

HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'),
    'Accept': 'application/json',
    'Cookie': 'lang=zh',
}
# 分类页默认返回客户端渲染的空壳，用搜索引擎 UA 才会返回服务端渲染的完整 HTML
SPIDER_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)',
    'Accept': 'text/html,application/xhtml+xml',
    'Accept-Language': 'zh-CN,zh;q=0.9',
    'Cookie': 'lang=zh',
}

# 只保留昇腾相关的产品（Atlas 硬件、Ascend 部件、昇腾解决方案）
NAME_PATTERN = re.compile(r'^(Atlas|Ascend)\b|^昇腾')
# 分类页中的产品链接：/enterprise/zh/<分类>/<slug>-pid-<数字>
PRODUCT_LINK_RE = re.compile(
    r'<a[^>]+href="(/enterprise/zh/[a-z0-9\-]+/[a-z0-9\-]+-pid-\d+)"[^>]*>([\s\S]{0,160}?)</a>')


def fetch_catalog(timeout=30):
    req = urllib.request.Request(API_URL, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode('utf-8', errors='replace'))
    if str(payload.get('status')) != '200':
        raise RuntimeError(f"接口返回异常: {payload.get('status')} {payload.get('message')}")
    return payload.get('data') or {}


def fetch_category_products(timeout=30):
    """抓取分类页（SSR），返回 [{id, name, category, url}]。

    分类页能覆盖全站产品接口里按名称前缀筛不到的型号（如 A300I A2、A800-9000）。
    """
    products, seen = [], set()
    for category, page_url in CATEGORY_PAGES.items():
        req = urllib.request.Request(page_url, headers=SPIDER_HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html = resp.read().decode('utf-8', errors='replace')
        for path, inner in PRODUCT_LINK_RE.findall(html):
            name = re.sub(r'<[^>]+>', ' ', inner)
            name = re.sub(r'\s+', ' ', name).strip()
            if not name or path in seen:
                continue
            seen.add(path)
            products.append({
                'id': path.rsplit('-pid-', 1)[-1],
                'name': name,
                'category': category,
                'url': 'https://support.huawei.com' + path,
            })
    return products


def normalize_name(name):
    """归一化产品名，用于与本地数据比对（忽略空格、括号、大小写等）。"""
    return re.sub(r'[\s（）()\-_/]+', '', name).lower()


def collect_products(catalog):
    products = []
    for letter in sorted(catalog):
        for item in catalog[letter]:
            name = (item.get('name') or '').strip()
            if not NAME_PATTERN.match(name):
                continue
            name_url = item.get('nameUrl') or ''
            products.append({
                'id': item.get('id'),
                'name': name,
                'category': category_from_url(name_url),
                'url': PRODUCT_BASE + name_url if name_url else '',
            })
    return products


def category_from_url(name_url):
    """nameUrl 形如 atlas-computing/atlas-800i-a3-pid-264117745，取首段为分类标识。"""
    return name_url.split('/', 1)[0] if '/' in name_url else ''


def load_local_hardware():
    if not os.path.exists(HARDWARE_FILE):
        return []
    with open(HARDWARE_FILE, encoding='utf-8') as f:
        data = json.load(f)
    return data if isinstance(data, list) else []


def save(products):
    os.makedirs(DATA_DIR, exist_ok=True)
    payload = {
        'source': list(CATEGORY_PAGES.values()),
        'fallback_api': API_URL,
        'count': len(products),
        'products': products,
    }
    with open(OUTPUT_FILE, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f'已保存 {len(products)} 个昇腾/Atlas 产品 -> {OUTPUT_FILE}')


def print_diff(products):
    local = load_local_hardware()
    local_names = [normalize_name(h.get('name', '')) for h in local]

    def is_covered(remote_name):
        """完全同名，或本地名称以站点产品名开头（本地常带「推理服务器（32GB 款）」等后缀）。"""
        key = normalize_name(remote_name)
        return any(local_name == key or local_name.startswith(key) for local_name in local_names)

    missing = [p for p in products if not is_covered(p['name'])]
    remote_keys = [normalize_name(p['name']) for p in products]
    extra = [h.get('name', '') for h in local
             if not any(normalize_name(h.get('name', '')) == k or normalize_name(h.get('name', '')).startswith(k)
                        for k in remote_keys)]

    print(f'\n本地 hardware.json: {len(local)} 款')
    print(f'站点昇腾/Atlas 产品: {len(products)} 款')
    print(f'\n站点有、本地未收录（{len(missing)} 款）:')
    for p in missing:
        print(f"  {p['name']:<40s} {p['category']}")
    if extra:
        print(f'\n本地有、站点目录未匹配到（{len(extra)} 款，可能为命名差异）:')
        for name in extra:
            print(f'  {name}')


def main():
    parser = argparse.ArgumentParser(description='抓取华为支持站点昇腾产品清单')
    parser.add_argument('--diff', action='store_true', help='与 data/hardware.json 对比差异')
    args = parser.parse_args()

    try:
        products = fetch_category_products()
    except Exception as e:
        print(f'分类页抓取失败，回退到全站产品接口: {e}', file=sys.stderr)
        products = []

    if not products:
        try:
            products = collect_products(fetch_catalog())
        except Exception as e:
            print(f'抓取失败: {e}', file=sys.stderr)
            return 1

    save(products)
    if args.diff:
        print_diff(products)
    return 0


if __name__ == '__main__':
    sys.exit(main())
