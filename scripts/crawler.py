#!/usr/bin/env python3
"""
统一爬取脚本：从所有所需链接爬取Markdown/HTML内容，
解析模型名称和备注，输出JSON数据文件。
每天定时执行一次。
"""

import json
import os
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from urllib.parse import urljoin, urlparse

try:
    import requests
except ImportError:
    os.system(f'{sys.executable} -m pip install requests -q')
    import requests

try:
    from bs4 import BeautifulSoup
except ImportError:
    os.system(f'{sys.executable} -m pip install beautifulsoup4 -q')
    from bs4 import BeautifulSoup

# ============ 配置 ============
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, 'data')
os.makedirs(DATA_DIR, exist_ok=True)

# 备选 User-Agent（当浏览器 UA 被 CloudWAF 拦截 418 时使用）
CURL_UA = 'curl/8.0.1'
CURL_HEADERS = {'User-Agent': CURL_UA}

TIMEOUT = 30
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

# ============ 爬虫配置 ============
# 数据源与 URL 由 data/crawler-config.json 维护（Admin 后台爬虫配置页可增删改）。
CRAWLER_CONFIG_FILE = os.path.join(DATA_DIR, 'crawler-config.json')

# 配置文件缺失或损坏时使用的默认数据源
DEFAULT_SOURCES = [
    # 昇腾模型适配清单唯一来源：昇腾模型生态门户（底层数据由 GitCode AI 模型接口提供）
    {'key': 'ascend_model_ecosystem', 'name': 'Ascend Model Ecosystem',
     'url': 'https://gitcode.com/ascend-model-ecosystem',
     'enabled': True},
    # 以下模型来源已停用，不再进入适配清单（保留配置便于后台按需恢复）
    {'key': 'vllm_ascend', 'name': 'vLLM Ascend',
     'url': 'https://docs.vllm.ai/projects/ascend/zh-cn/latest/user_guide/support_matrix/supported_models.html',
     'enabled': False},
    {'key': 'vllm_omni', 'name': 'vLLM Omni',
     'url': 'https://docs.vllm.ai/projects/vllm-omni/en/latest/models/supported_models/',
     'enabled': False},
    {'key': 'sglang_ascend', 'name': 'SGLang Ascend',
     'url': 'https://docs.sglang.io/docs/hardware-platforms/ascend-npus/ascend_npu_support_models',
     'enabled': False},
    {'key': 'gitcode_ai', 'name': 'GitCode AI',
     'url': 'https://gitcode.com/channels/ascend-ecosystem',
     'enabled': False},
    {'key': 'ascend_sact', 'name': 'Ascend-SACT',
     'url': 'https://gitcode.com/org/Ascend-SACT/repos',
     'enabled': False},
    # 注意：GitCode 的 blob 页面会被 CloudWAF 拦截（HTTP 418），
    # 因此使用 raw.gitcode.com 的 raw 地址抓取，避免抓取返回空。
    {'key': 'mindspeed_mm', 'name': 'MindSpeed-MM',
     'url': 'https://raw.gitcode.com/Ascend/MindSpeed-MM/raw/master/docs/zh/pytorch/supported_models.md',
     'enabled': True},
    {'key': 'mindspeed_llm', 'name': 'MindSpeed-LLM',
     'url': 'https://raw.gitcode.com/Ascend/MindSpeed-LLM/raw/master/docs/zh/pytorch/models/supported_models.md',
     'enabled': True},
]


def load_crawler_sources():
    """读取爬虫配置；文件不存在/格式异常时回退到默认数据源"""
    try:
        with open(CRAWLER_CONFIG_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, list) and data:
            return [s for s in data if isinstance(s, dict) and s.get('key')]
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return [dict(s) for s in DEFAULT_SOURCES]


def fetch_url(url, timeout=TIMEOUT):
    """获取URL内容，支持重试"""
    for attempt in range(3):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=timeout)
            if resp.status_code == 200:
                return resp.text
            print(f"  [尝试{attempt+1}] HTTP {resp.status_code}: {url}")
        except Exception as e:
            print(f"  [尝试{attempt+1}] 失败: {e}")
        time.sleep(2)
    return None


def fetch_url_quick(url, timeout=5):
    """轻量版获取URL内容，最多3次重试。

    浏览器 UA 被 CloudWAF 拦截（HTTP 418）时，自动用 curl/8.0.1 UA 重试。
    DNS 解析失败时也会重试。"""
    for attempt in range(3):
        try:
            headers = CURL_HEADERS if attempt >= 1 else HEADERS
            resp = requests.get(url, headers=headers, timeout=timeout)
            if resp.status_code == 200:
                return resp.text
        except Exception:
            pass
        if attempt < 2:
            time.sleep(1)
    return None


# ============ 解析函数 ============

def parse_vllm_ascend(html):
    """解析 vLLM Ascend 支持矩阵页面"""
    models = []
    soup = BeautifulSoup(html, 'html.parser')
    tables = soup.find_all('table')

    for table in tables:
        prev_text = ''
        prev_el = table.find_previous_sibling()
        if prev_el:
            prev_text = prev_el.get_text(strip=True)

        category = 'LLM'
        if '多模态' in prev_text:
            category = '多模态'
        elif '池化' in prev_text:
            category = '嵌入/排序'

        rows = table.find_all('tr')
        headers = [th.get_text(strip=True) for th in rows[0].find_all('th')] if rows else []

        for row in rows[1:]:
            cells = row.find_all('td')
            if len(cells) < 2:
                continue

            model_cell = cells[0]
            model_link = model_cell.find('a')
            model_name = model_link.get_text(strip=True) if model_link else model_cell.get_text(strip=True)
            if not model_name:
                continue

            doc_href = model_link.get('href', '') if model_link else ''
            support_text = cells[1].get_text(strip=True) if len(cells) > 1 else ''

            support_level = '扩展兼容'
            if '✅' in support_text:
                support_level = '✅ 已支持'
            elif '🔵' in support_text:
                support_level = '🔵 实验性'
            elif '❌' in support_text:
                continue

            supported_hardware = 'A2/A3'
            doc_url = ''
            max_len = ''

            for i, header in enumerate(headers):
                if i >= len(cells):
                    continue
                h = header.strip()
                if '硬件' in h:
                    supported_hardware = cells[i].get_text(strip=True) or 'A2/A3'
                elif '文档' in h:
                    link = cells[i].find('a')
                    if link:
                        href = link.get('href', '')
                        if href and not href.startswith('http'):
                            href = urljoin('https://docs.vllm.ai/projects/ascend/zh-cn/latest/', href)
                        doc_url = href
                elif '长度' in h:
                    max_len = cells[i].get_text(strip=True)

            if not doc_url and doc_href:
                doc_url = doc_href if doc_href.startswith('http') else urljoin('https://docs.vllm.ai/projects/ascend/zh-cn/latest/', doc_href)

            developer = _detect_developer(model_name)
            architecture = _detect_architecture(model_name)
            tags = _detect_tags(model_name, category, architecture)

            model_id = re.sub(r'[^a-z0-9]', '-', model_name.lower()).strip('-')
            model_id = re.sub(r'-+', '-', model_id)

            # 从支持矩阵的硬件列提取部署硬件信息
            # 硬件列可能包含：A2/A3、Ascend 950 Products、Atlas 800I A3 等
            deploy_hardware = _parse_deploy_hardware(supported_hardware)

            models.append({
                'id': model_id,
                'name': model_name,
                'category': category,
                'developer': developer,
                'parameters': f'支持 {max_len} 上下文' if max_len else '多尺寸',
                'architecture': architecture,
                'supportLevel': support_level,
                'framework': 'PyTorch',
                'minHardware': deploy_hardware,
                'recommendedHardware': deploy_hardware,
                'inferencePerf': '优' if support_level == '✅ 已支持' else '良',
                'trainingPerf': '良',
                'mindsporeSupport': '支持' if developer in ['阿里云', '智谱AI', '百川智能', '上海AI实验室', '面壁智能', '深度求索'] else '需迁移',
                'cannVersion': '7.0+',
                'notes': f'vLLM Ascend {support_level} · 硬件: {supported_hardware}',
                'tags': tags,
                'docUrl': doc_url,
                'source': 'vLLM Ascend'
            })

    return models


def parse_vllm_omni(html):
    """解析 vLLM Omni 支持模型页面"""
    models = []
    soup = BeautifulSoup(html, 'html.parser')
    tables = soup.find_all('table')

    for table in tables:
        rows = table.find_all('tr')
        for row in rows[1:]:
            cells = row.find_all('td')
            if len(cells) < 4:
                continue

            arch_name = cells[0].get_text(strip=True)
            model_name = cells[1].get_text(strip=True)
            ascend_support = cells[3].get_text(strip=True) if len(cells) > 3 else ''

            if '✅' not in ascend_support:
                continue

            names = [n.strip() for n in model_name.split(',') if n.strip()]
            for name in names:
                clean_name = re.sub(r'\(.*?\)', '', name).strip()
                if not clean_name:
                    clean_name = name

                category = '多模态'
                if any(k in clean_name for k in ['TTS', 'Audio', 'Voice', 'Speech', 'Singer', 'SVC']):
                    category = '语音'
                elif any(k in clean_name for k in ['Video', 'T2V', 'I2V', 'V2V', 'S2V']):
                    category = '视频生成'
                elif any(k in clean_name for k in ['Image', 'Edit', 'DiT', 'Diffusion', 'SD', 'FLUX', 'Pipeline']):
                    category = '图像生成'
                elif any(k in clean_name for k in ['Robot', 'VLA', 'GR00T']):
                    category = '具身智能'

                developer = _detect_developer(clean_name)
                architecture = _detect_architecture(clean_name)
                tags = _detect_tags(clean_name, category, architecture)

                model_id = re.sub(r'[^a-z0-9]', '-', clean_name.lower()).strip('-')
                model_id = re.sub(r'-+', '-', model_id)

                hf_link = ''
                hf_link_el = cells[2].find('a') if len(cells) > 2 else None
                if hf_link_el:
                    hf_link = hf_link_el.get('href', '')

                models.append({
                    'id': model_id,
                    'name': clean_name,
                    'category': category,
                    'developer': developer,
                    'parameters': '多尺寸',
                    'architecture': architecture,
                    'supportLevel': '✅ 已支持',
                    'framework': 'PyTorch',
                    'minHardware': '',
                    'recommendedHardware': '',
                    'inferencePerf': '良',
                    'trainingPerf': '良',
                    'mindsporeSupport': '需迁移',
                    'cannVersion': '7.0+',
                    'notes': f'vLLM Omni 支持 · 架构: {arch_name}',
                    'tags': tags,
                    'docUrl': hf_link,
                    'source': 'vLLM Omni',
                    'archName': arch_name
                })

    return models


def parse_sglang_ascend(html):
    """解析 SGLang Ascend 支持模型页面"""
    models = []
    soup = BeautifulSoup(html, 'html.parser')
    tables = soup.find_all('table')

    for table in tables:
        rows = table.find_all('tr')
        for row in rows[1:]:
            cells = row.find_all('td')
            if len(cells) < 2:
                continue

            model_name = cells[0].get_text(strip=True)
            if not model_name:
                continue

            category = 'LLM'
            if any(k in model_name for k in ['VL', 'Vision', 'Omni']):
                category = '多模态'
            elif any(k in model_name for k in ['Coder', 'Code']):
                category = '代码'
            elif any(k in model_name for k in ['Audio', 'Voice', 'Speech']):
                category = '语音'
            elif any(k in model_name for k in ['Embedding', 'Reranker']):
                category = '嵌入/排序'

            developer = _detect_developer(model_name)
            architecture = _detect_architecture(model_name)
            tags = _detect_tags(model_name, category, architecture)

            support_level = '✅ 已支持'
            if 'experimental' in model_name.lower():
                support_level = '🔵 实验性'

            model_id = re.sub(r'[^a-z0-9]', '-', model_name.lower()).strip('-')
            model_id = re.sub(r'-+', '-', model_id)

            models.append({
                'id': model_id,
                'name': model_name,
                'category': category,
                'developer': developer,
                'parameters': '多尺寸',
                'architecture': architecture,
                'supportLevel': support_level,
                'framework': 'PyTorch',
                'minHardware': '',
                'recommendedHardware': '',
                'inferencePerf': '良',
                'trainingPerf': '良',
                'mindsporeSupport': '需迁移',
                'cannVersion': '7.0+',
                'notes': 'SGLang Ascend 支持',
                'tags': tags,
                'docUrl': '',
                'source': 'SGLang Ascend'
            })

    return models


def _extract_gitcode_from_html(html):
    """从 GitCode AI 页面 HTML 中提取 React Query 脱水数据中的模型（fallback）"""
    result = []
    push_matches = list(re.finditer(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', html))

    for match in push_matches:
        decoded = match.group(1)
        decoded = decoded.replace('\\n', '\n').replace('\\t', '\t').replace('\\\\', '\\').replace('\\"', '"')

        if 'dehydratedAt' not in decoded:
            continue

        idx = decoded.find('"data":')
        if idx < 0:
            continue

        data_start = idx + len('"data":')
        brace_count = 0
        start = -1
        for j, ch in enumerate(decoded[data_start:]):
            if ch == '{':
                if start == -1:
                    start = data_start + j
                brace_count += 1
            elif ch == '}':
                brace_count -= 1
                if brace_count == 0 and start >= 0:
                    data_str = decoded[start:data_start + j + 1]
                    try:
                        data = json.loads(data_str)
                        content = data.get('content', [])
                        result.extend(content)
                    except json.JSONDecodeError:
                        continue
                    break

    return result


GITCODE_AI_API = 'https://web-api.gitcode.com/aihub/api/v1/search/ai-projects'
GITCODE_LABELS_API = 'https://web-api.gitcode.com/aihub/api/v1/search/llm-labels'
GITCODE_AI_HOST = 'web-api.gitcode.com'
# 复用连接，避免每页都重新建连/解析 DNS（该域名 DNS 偶发抖动）
_GITCODE_AI_SESSION = requests.Session()
_GITCODE_AI_SESSION.mount('https://', requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=8))


def _gitcode_ai_get(url, params, retries=4):
    """请求 GitCode AI 接口：DNS 预解析 + 重试；500 时退避等待。
    返回 (data, err)。
    """
    import socket
    headers = dict(HEADERS)
    headers['Referer'] = 'https://ai.gitcode.com/models?ascendNative=true'
    headers['Origin'] = 'https://ai.gitcode.com'

    last_err = None
    for attempt in range(retries):
        try:
            socket.getaddrinfo(GITCODE_AI_HOST, 443)
        except Exception as dns_err:
            last_err = dns_err
            time.sleep(2 * (attempt + 1))
            continue
        try:
            resp = _GITCODE_AI_SESSION.get(url, params=params, headers=headers, timeout=10)
            if resp.status_code == 200:
                return resp.json(), None
            last_err = f"HTTP {resp.status_code}"
            if resp.status_code == 500:
                # 深分页越界或服务端限流：退避后重试
                print(f"  ⏳ GitCode AI 接口返回 500，等待 {10 * (attempt + 1)}s 后重试 {attempt + 1}/{retries}")
                time.sleep(10 * (attempt + 1))
                continue
        except Exception as exc:
            last_err = exc
        time.sleep(2 * (attempt + 1))
    return None, last_err


def _fetch_gitcode_ai_labels():
    """获取 GitCode AI 模型标签（任务/协议/框架），供 full 模式分区使用。

    接口失败时重试 3 轮，仍失败则读取 data/gitcode-ai-labels.json 缓存兜底，
    避免 DNS 抖动导致 full 模式静默降级为 1 万条。
    """
    err = None
    for attempt in range(3):
        data, err = _gitcode_ai_get(GITCODE_LABELS_API, {'repo_type': 'model'})
        if data:
            tasks = []
            for t in data.get('task') or []:
                for c in (t.get('child_labels') or []):
                    if c.get('code'):
                        tasks.append(c['code'])
            result = {'task': tasks}
            for key in ('license', 'library'):
                block = data.get(key) or {}
                result[key] = [c['code'] for c in (block.get('child_labels') or []) if c.get('code')]
            # 缓存一份，供接口不可用时兜底
            try:
                with open(os.path.join(DATA_DIR, 'gitcode-ai-labels.json'), 'w', encoding='utf-8') as f:
                    json.dump(result, f, ensure_ascii=False)
            except OSError:
                pass
            return result
        time.sleep(5 * (attempt + 1))

    cache_file = os.path.join(DATA_DIR, 'gitcode-ai-labels.json')
    try:
        with open(cache_file, 'r', encoding='utf-8') as f:
            cached = json.load(f)
        print("  ⚠ GitCode AI 标签接口不可用，使用本地缓存标签")
        return cached
    except (OSError, json.JSONDecodeError):
        print(f"  ✗ GitCode AI 标签接口失败: {err}，full 模式降级为快速模式")
        return {}


def _fetch_gitcode_ai_projects(full=False):
    """通过 GitCode AI 翻页接口抓取昇腾生态模型。

    频道页 https://gitcode.com/channels/ascend-ecosystem 的列表数据即来自该接口
    （ascendNative=true，total 约 2.85 万），匿名可调、支持翻页，per_page 上限 50。
    页面本身被 CloudWAF 拦截（418），因此只走接口、不再解析 HTML。

    接口为 ES 分页，offset 超过 1 万条（第 200 页）后固定返回 HTTP 500，
    因此基础列表固定只抓前 200 页（约 1 万条）。

    full=True 时再按 library（框架）/license（协议）/task（任务）标签分区补抓：
    多数分片各自分页且小于 1 万条；个别超过 1 万条的分片只取前 1 万，剩余部分
    由其他维度补齐。合并去重后可覆盖约 2 万条。没有打任何标签的仓库（约三成）
    无法被该接口触达，仍抓不到。
    """
    params = {
        'repo_type': 'model',
        'per_page': 50,
        'ascendNative': 'true',
        '__s': 'aihub',
    }

    all_models = []
    seen_urls = set()
    total = None

    def _collect(data):
        """把一页的数据并入结果（按 web_url 去重）。"""
        nonlocal total
        if not data:
            return 0
        # 只记录全量总数（首屏），分区页的 total 是该分片数量，不能覆盖
        if total is None:
            total = int(data.get('total') or 0)
        new_count = 0
        for m in data.get('content') or []:
            url = m.get('web_url', '')
            if url and url not in seen_urls:
                seen_urls.add(url)
                all_models.append(m)
                new_count += 1
        return new_count

    def _fetch_page(page, extra=None):
        """抓取单页；extra 为分区标签条件。返回 (data, err)。"""
        return _gitcode_ai_get(GITCODE_AI_API, {**params, **(extra or {}), 'page': page})

    # 第1页：获取总页数
    first, err = _fetch_page(1)
    if first is None:
        print(f"  ✗ GitCode AI 首页获取失败: {err}，放弃抓取")
        return []
    page_count = int(first.get('page_count') or 1)
    # 限制单次抓取页数，避免累计请求量触发服务端限流（实测约200页/1万条后开始限流）
    max_pages = 200
    if page_count > max_pages:
        print(f"  GitCode AI: 总页数 {page_count} 超过单次上限 {max_pages}，本次只抓前 {max_pages} 页")
        page_count = max_pages
    _collect(first)
    print(f"  GitCode AI 第1页: 获取 {len(first.get('content') or [])} 条, 总页数 {page_count}, 总计 {first.get('total')}")

    # 并发抓取其余页（6 个 worker）
    pages = list(range(2, page_count + 1))
    failed_pages = []
    with ThreadPoolExecutor(max_workers=6) as executor:
        future_map = {executor.submit(_fetch_page, p): p for p in pages}
        for future in as_completed(future_map):
            p = future_map[future]
            data, ferr = future.result()
            if data is None:
                print(f"  ✗ GitCode AI 第{p}页失败: {ferr}")
                failed_pages.append(p)
            else:
                n = _collect(data)
                print(f"  GitCode AI 第{p}页: 获取 {len(data.get('content') or [])} 条, 新增 {n} 条, 总 {len(all_models)}")
            time.sleep(0.05)

    # 补抓失败页（加大间隔，避开限流窗口）
    for fp in failed_pages:
        data, ferr = _fetch_page(fp)
        if data is None:
            print(f"  ✗ GitCode AI 补抓第{fp}页仍失败: {ferr}")
            continue
        n = _collect(data)
        print(f"  GitCode AI 补抓第{fp}页: 获取 {len(data.get('content') or [])} 条, 新增 {n} 条, 总 {len(all_models)}")
        time.sleep(1)

    def _crawl_slice(dim, code):
        """抓取单个标签分片；成功（含空分片）返回 None，首页失败返回错误信息。"""
        slice_first, serr = _fetch_page(1, {dim: code})
        if slice_first is None:
            return serr
        slice_total = int(slice_first.get('total') or 0)
        # 标签值无效时接口会忽略过滤条件，返回全量总数
        if slice_total == 0 or (total and slice_total >= total):
            return None
        slice_pages = min(200, (slice_total + 49) // 50)
        if slice_total > 10000:
            print(f"    ⚠ {dim}={code} 共 {slice_total} 条，超过 1 万条上限，本次只取前 1 万")
        _collect(slice_first)
        failed_pages = []
        if slice_pages > 1:
            with ThreadPoolExecutor(max_workers=6) as executor:
                futures = {
                    executor.submit(_fetch_page, p, {dim: code}): p
                    for p in range(2, slice_pages + 1)
                }
                for fut in as_completed(futures):
                    p = futures[fut]
                    data, ferr = fut.result()
                    if data is None:
                        failed_pages.append(p)
                        continue
                    _collect(data)
        # 补抓失败页（DNS 抖动场景）
        for p in failed_pages:
            data, ferr = _fetch_page(p, {dim: code})
            if data is None:
                print(f"    ✗ {dim}={code} 补抓第{p}页仍失败: {ferr}")
                continue
            _collect(data)
        print(f"    {dim}={code}: {slice_total} 条, 累计去重 {len(all_models)}")
        return None

    # 2) full 模式：按标签分区补抓前 1 万条之外的仓库
    if full:
        labels = _fetch_gitcode_ai_labels()
        dims = [
            ('library', labels.get('library') or []),
            ('license', labels.get('license') or []),
            ('task', labels.get('task') or []),
        ]
        failed_slices = []
        for dim, codes in dims:
            if not codes:
                continue
            print(f"  GitCode AI 分区补抓: {dim} 共 {len(codes)} 个标签")
            for idx, code in enumerate(codes, 1):
                err = _crawl_slice(dim, code)
                if err:
                    failed_slices.append((dim, code))
                    print(f"    ✗ [{idx}/{len(codes)}] {dim}={code} 首页失败: {err}")

        # 首页失败的分片统一二次重试（DNS 抖动通常几十秒内恢复）
        if failed_slices:
            print(f"  GitCode AI 分区补抓失败 {len(failed_slices)} 个标签，等待 15s 后重试")
            time.sleep(15)
            for dim, code in failed_slices:
                err = _crawl_slice(dim, code)
                if err:
                    print(f"    ✗ {dim}={code} 重试仍失败: {err}")
                else:
                    print(f"    ✓ {dim}={code} 重试成功, 累计去重 {len(all_models)}")

    print(f"  GitCode AI (翻页接口): 共获取 {len(all_models)} 个模型, 总计 {total} 个")
    return all_models


def _detect_framework_from_topics(topic_names):
    """从 GitCode AI API 返回的 topic_names 中推断模型框架。

    topic_names 是按活跃度排序的标签列表，从中检测框架相关的标签。
    优先级：vLLM > PyTorch > Transformers > Diffusers > PyG > ...
    """
    if not topic_names:
        return 'PyTorch'

    # 收集所有标签名（小写）
    names = []
    for t in topic_names:
        if isinstance(t, dict):
            names.append(t.get('name', '').strip().lower())
        elif isinstance(t, str):
            names.append(t.strip().lower())

    # 框架检测优先级（从高到低）
    if 'vllm' in names:
        return 'vLLM'
    if 'sglang' in names:
        return 'SGLang'
    if 'diffusers' in names or 'diffusion' in names:
        return 'Diffusers'
    if 'pyg' in names:
        return 'PyG'
    if 'pytorch' in names or 'torch' in names:
        return 'PyTorch'
    if 'transformers' in names:
        return 'Transformers'
    if 'tensorflow' in names or 'tf' in names:
        return 'TensorFlow'
    if 'paddlepaddle' in names or 'paddle' in names:
        return 'PaddlePaddle'
    if 'onnx' in names:
        return 'ONNX'
    if 'mlx' in names:
        return 'MLX'

    # 默认
    return 'PyTorch'


def _detect_source_from_namespace(namespace_info, web_url, default_source):
    """从 namespace 信息推断模型的实际来源。

    根据命名空间/组织名映射为可读的来源标识。
    """
    ns_name = (namespace_info or {}).get('name', '').strip().lower()

    # 已知组织映射
    source_map = {
        'ascend-sact': 'Ascend-SACT',
        'ascend-tribe': 'Ascend Tribe',
        'atomgit-ascend': 'Atomgit Ascend',
        'ai4science': 'AI4Science',
    }

    for key, val in source_map.items():
        if ns_name == key:
            return val

    # hf_mirrors 系列：来源为 HuggingFace Mirror
    if ns_name.startswith('hf_mirrors'):
        return 'HuggingFace Mirror'

    # 其他个人/组织 namespace，直接使用 namespace 名
    if ns_name:
        return ns_name.replace('_', ' ').title()

    return default_source


def parse_gitcode_ai(html=None, full=False, source_label='GitCode AI'):
    """解析 GitCode AI 昇腾原生模型

    只走 GitCode AI 翻页接口 (web-api.gitcode.com)：频道页面被 CloudWAF 拦截
    返回 418，无法解析；html 参数仅为保持统一解析器签名而保留。
    full=True 时按标签分区补抓（见 _fetch_gitcode_ai_projects）。
    source_label 用于区分同一接口下的不同展示来源（如昇腾模型生态门户）。
    接口失败时返回空列表。

    从 API 数据中推断的字段：
    - framework: 从 topic_names 标签检测（vLLM/PyTorch/Diffusers 等）
    - source: 从 namespace_info 映射实际来源（Ascend-SACT/Ascend Tribe 等）
    - minHardware: 保持默认值 Atlas 800I A3（后续爬虫会从部署页面补充提取）
    """
    models = []

    # 1. 通过 GitCode AI 翻页接口获取数据（per_page=50，支持全量翻页）
    api_models = []
    try:
        api_models = _fetch_gitcode_ai_projects(full=full)
    except Exception as e:
        print(f"  ✗ GitCode AI 翻页接口请求失败: {e}")

    # 2. 从页面脱水数据解析（作为补充）
    page_models = []
    if html:
        page_models = _extract_gitcode_from_html(html)
        if page_models:
            print(f"  GitCode AI (页面解析): 获取 {len(page_models)} 个模型")

    # 3. 合并去重（以 web_url 为 key）
    seen_urls = set()
    for m in api_models + page_models:
        url = m.get('web_url', '')
        if url and url not in seen_urls:
            seen_urls.add(url)
            models.append(m)
        elif not url:
            models.append(m)

    print(f"  GitCode AI: 合并后共 {len(models)} 个模型")

    # 转换为标准格式
    parsed_models = []
    for m in models:
        name = m.get('name', '')
        if not name:
            continue

        web_url = m.get('web_url', '')
        description = m.get('description', '')
        task = m.get('task', [])
        task_name = ''
        if task and isinstance(task, list) and len(task) > 0:
            task_name = task[0].get('name_en', '') if isinstance(task[0], dict) else ''
        elif isinstance(task, dict):
            task_name = task.get('name_en', '')
        download_count = m.get('download_count', 0)
        param_size = (m.get('model_param_size') or '').strip()
        org_name = m.get('namespace_info', {}).get('name', '')
        topic_names = m.get('topic_names', [])
        namespace_info = m.get('namespace_info', {})

        category = 'LLM'
        if any(k in task_name for k in ['Audio', 'Speech', 'Voice']):
            category = '语音'
        elif any(k in task_name for k in ['Image', 'Visual', 'Video']):
            category = '多模态'
        elif any(k in task_name for k in ['Feature', 'Embedding']):
            category = '嵌入/排序'
        elif any(k in name for k in ['VL', 'Vision', 'Omni', 'Image', 'Diffusion']):
            category = '多模态'
        elif any(k in name for k in ['Audio', 'Voice', 'Speech', 'ASR', 'TTS']):
            category = '语音'
        elif any(k in name for k in ['Embedding', 'Reranker']):
            category = '嵌入/排序'
        elif any(k in name for k in ['Coder', 'Code']):
            category = '代码'

        developer = _detect_developer(name)
        if developer == '社区' and ('Ascend' in org_name or 'ascend' in org_name or 'atomgit' in org_name):
            developer = '华为'

        architecture = _detect_architecture(name)
        tags = _detect_tags(name, category, architecture)

        model_id = re.sub(r'[^a-z0-9]', '-', name.lower()).strip('-')
        model_id = re.sub(r'-+', '-', model_id)

        # 从 API 数据推断 framework 和 source
        detected_framework = _detect_framework_from_topics(topic_names)
        detected_source = _detect_source_from_namespace(namespace_info, web_url, source_label)

        parsed_models.append({
            'id': model_id,
            'name': name,
            'category': category,
            'developer': developer,
            'parameters': param_size,
            'architecture': architecture,
            'supportLevel': '✅ 已支持',
            'framework': detected_framework,
            'minHardware': '',
            'recommendedHardware': '',
            'inferencePerf': '良',
            'trainingPerf': '良',
            'mindsporeSupport': '支持' if developer in ['华为', '阿里云', '智谱AI', '百川智能', '上海AI实验室', '面壁智能', '深度求索'] else '需迁移',
            'cannVersion': '7.0+',
            'notes': f'{detected_source} · 昇腾原生 · 下载 {download_count} · {web_url}',
            'tags': tags,
            'docUrl': web_url,
            'source': detected_source
        })

    return parsed_models


def parse_ascend_model_ecosystem(html=None, full=False):
    """解析昇腾模型生态门户（gitcode.com/ascend-model-ecosystem）

    门户的模型目录由 GitCode AI 模型接口提供，因此复用 GitCode AI 的抓取/解析
    逻辑，仅把来源标记为 Ascend Model Ecosystem，便于适配清单区分数据来源。
    """
    return parse_gitcode_ai(html, full=full, source_label='Ascend Model Ecosystem')

def _fetch_org_repos(org, per_page=100, max_pages=30):
    """通过 AtomGit 公开 API 分页获取组织仓库（匿名可调）。

    GitCode 组织页面（gitcode.com/org/...）会被 CloudWAF 拦截返回 418，
    因此改用 api.gitcode.com/api/v5/orgs/{org}/repos，per_page 上限 100。
    单页失败不影响后续页，失败页会在末尾统一补抓。
    """
    import socket

    api = f'https://api.gitcode.com/api/v5/orgs/{org}/repos'
    headers = dict(HEADERS)
    headers['Accept'] = 'application/json'

    repos = []
    seen = set()
    failed_pages = []

    def _fetch(page):
        last_err = None
        for attempt in range(4):
            try:
                socket.getaddrinfo('api.gitcode.com', 443)
            except Exception as dns_err:
                last_err = dns_err
                time.sleep(2 * (attempt + 1))
                continue
            try:
                resp = requests.get(api, params={'per_page': per_page, 'page': page},
                                    headers=headers, timeout=TIMEOUT)
                if resp.status_code == 200:
                    return resp.json(), None
                last_err = f"HTTP {resp.status_code}"
            except Exception as exc:
                last_err = exc
            time.sleep(2 * (attempt + 1))
        return None, last_err

    page = 1
    while page <= max_pages:
        data, err = _fetch(page)
        if data is None:
            print(f"  ✗ {org} 第{page}页失败: {err}，稍后补抓")
            failed_pages.append(page)
            page += 1
            continue
        if not isinstance(data, list) or not data:
            break
        for repo in data:
            name = (repo.get('name') or '').strip()
            if name and name not in seen:
                seen.add(name)
                repos.append(repo)
        print(f"  {org} 第{page}页: 获取 {len(data)} 个仓库, 累计 {len(repos)}")
        if len(data) < per_page:
            break
        page += 1
        time.sleep(0.2)

    for p in failed_pages:
        data, err = _fetch(p)
        if data is None:
            print(f"  ✗ {org} 补抓第{p}页仍失败: {err}")
            continue
        for repo in data or []:
            name = (repo.get('name') or '').strip()
            if name and name not in seen:
                seen.add(name)
                repos.append(repo)
        print(f"  {org} 补抓第{p}页: 累计 {len(repos)}")

    return repos


def parse_ascend_sact(html=None):
    """解析 Ascend-SACT 组织仓库

    优先走 AtomGit 公开 API（组织页面被 CloudWAF 拦截），
    接口失败时才回退到 HTML 页面解析。
    """
    repos = []  # [(repo_name, repo_url)]

    api_repos = []
    try:
        api_repos = _fetch_org_repos('Ascend-SACT')
    except Exception as e:
        print(f"  ✗ Ascend-SACT 接口请求失败: {e}")

    if api_repos:
        print(f"  Ascend-SACT: 接口获取 {len(api_repos)} 个仓库")
        for repo in api_repos:
            repo_name = (repo.get('name') or '').strip()
            if not repo_name:
                continue
            repo_url = repo.get('html_url') or f'https://gitcode.com/Ascend-SACT/{repo_name}'
            repos.append((repo_name, repo_url))
    elif html:
        print("  Ascend-SACT: 接口不可用，回退到页面解析")
        for match in re.finditer(r'<a[^>]*href="/Ascend-SACT/([^"/]+)"[^>]*>([^<]+)</a>', html):
            repo_name = match.group(1).strip()
            if repo_name:
                repos.append((repo_name, f'https://gitcode.com/Ascend-SACT/{repo_name}'))

    models = []
    seen_names = set()

    for repo_name, repo_url in repos:
        if repo_name in seen_names:
            continue
        seen_names.add(repo_name)

        if repo_name in ['Ascend-SACT-README', '.github'] or 'docker' in repo_name or 'benchmark' in repo_name:
            continue

        name = repo_name.replace('-', ' ').replace('_', ' ')

        category = 'LLM'
        if any(k in name for k in ['VL', 'Vision', 'Image', 'OCR', 'Diffusion', 'SD']):
            category = '多模态'
        elif any(k in name for k in ['Audio', 'Voice', 'Speech', 'ASR', 'TTS']):
            category = '语音'
        elif any(k in name for k in ['Embedding', 'Reranker']):
            category = '嵌入/排序'
        elif any(k in name for k in ['Coder', 'Code']):
            category = '代码'
        elif any(k in name for k in ['Timer', 'Forecast', 'Time']):
            category = '时序'
        elif any(k in name for k in ['Fold', 'Science', 'Chem']):
            category = '科学计算'

        developer = _detect_developer(name)
        if developer == '社区':
            developer = '华为'

        architecture = _detect_architecture(name)
        tags = _detect_tags(name, category, architecture)

        model_id = re.sub(r'[^a-z0-9]', '-', repo_name.lower()).strip('-')
        model_id = re.sub(r'-+', '-', model_id)

        doc_url = repo_url

        models.append({
            'id': model_id,
            'name': repo_name,
            'category': category,
            'developer': developer,
            'parameters': '',
            'architecture': architecture,
            'supportLevel': '✅ 已支持',
            'framework': 'PyTorch',
            'minHardware': '',
            'recommendedHardware': '',
            'inferencePerf': '良',
            'trainingPerf': '良',
            'mindsporeSupport': '支持',
            'cannVersion': '7.0+',
            'notes': f'Ascend-SACT · {doc_url}',
            'tags': tags,
            'docUrl': doc_url,
            'source': 'Ascend-SACT'
        })

    return models


def parse_mindspeed_mm(html):
    """解析 MindSpeed-MM 支持模型列表（从 HTML 表格解析）

    表格结构：
    | 模型任务 | 模型 | 参数量 | 任务 | 集群 | 精度格式 |

    注意：同一模型有多个参数量时，模型名跨行（第二行没有模型名）
    命名方式：模型-参数量（如 Wan2.2-T2V-5B）
    """
    models = []
    soup = BeautifulSoup(html, 'html.parser')
    tables = soup.find_all('table')

    for table in tables:
        rows = table.find_all('tr')
        if len(rows) < 2:
            continue

        headers = [th.get_text(strip=True) for th in rows[0].find_all(['th', 'td'])]
        current_category = '多模态生成'
        last_model_name = None  # 用于跨行追踪

        for row in rows[1:]:
            cells = row.find_all(['td', 'th'])
            cell_texts = [c.get_text(strip=True) for c in cells]

            # 分类行（只有1个单元格）
            if len(cells) == 1:
                cat = cell_texts[0]
                if cat in ['多模态生成', '多模态理解', '语音识别', '语音生成']:
                    current_category = cat
                last_model_name = None
                continue

            # 判断是否有模型名（6列：模型任务+模型+参数量+任务+集群+精度格式）
            # 或 5列：模型+参数量+任务+集群+精度格式（分类行已合并）
            # 或 4列：只有参数量+任务+集群+精度格式（跨行，无模型名）

            has_model_name = False
            model_name = None
            params = ''
            task = ''
            cluster = ''
            precision = 'BF16'

            if len(cell_texts) >= 6:
                # 完整行：模型任务 | 模型 | 参数量 | 任务 | 集群 | 精度格式
                cat_check = cell_texts[0]
                if cat_check in ['多模态生成', '多模态理解', '语音识别', '语音生成']:
                    current_category = cat_check
                model_name = cell_texts[1]
                params = cell_texts[2]
                task = cell_texts[3]
                cluster = cell_texts[4]
                precision = cell_texts[5]
                has_model_name = bool(model_name and not model_name.startswith('---'))
            elif len(cell_texts) == 5:
                # 5列：模型 | 参数量 | 任务 | 集群 | 精度格式
                model_name = cell_texts[0]
                params = cell_texts[1]
                task = cell_texts[2]
                cluster = cell_texts[3]
                precision = cell_texts[4]
                has_model_name = bool(model_name and not model_name.startswith('---'))
            elif len(cell_texts) == 4:
                # 4列：参数量 | 任务 | 集群 | 精度格式（跨行，无模型名）
                params = cell_texts[0]
                task = cell_texts[1]
                cluster = cell_texts[2]
                precision = cell_texts[3]
                model_name = last_model_name  # 使用上一行的模型名
                has_model_name = bool(model_name)
            else:
                continue

            if has_model_name:
                last_model_name = model_name
            elif not model_name:
                continue

            # 命名方式：模型-参数量
            full_name = f"{model_name}-{params}" if params else model_name

            desc_map = {
                'Lumina-mGPT': '多模态生成模型',
                'OpenSoraPlan': '视频生成模型',
                'Wan2.2-T2V': '文生视频模型',
                'Wan2.2-TI2V': '图文生视频模型',
                'Wan2.2-I2V': '图生视频模型',
                'Wan2.1-T2V': '文生视频模型',
                'Wan2.1-I2V': '图生视频模型',
                'Self-Forcing': '视频生成蒸馏模型',
                'HunyuanVideo': '视频生成模型',
                'OpenSora': '视频生成模型',
                'WFVAE': '视频VAE模型',
                'CogVideoX': '视频生成模型',
                'Qihoo-T2X': '文生图/视频模型',
                'SDXL': '文生图模型',
                'SD3.5': '文生图模型',
                'Flux': '文生图模型',
                'Flux2-T2I': '文生图模型',
                'Flux2-I2I': '图生图模型',
                'Flux-Kontext': '文生图模型',
                'Qwen-Image': '文生图模型',
                'Qwen-Image-Edit': '图编辑模型',
                'GLM-4.1V': '多模态理解模型',
                'DeepSeek-OCR': 'OCR识别模型',
                'LLaVA': '多模态理解模型',
                'InternVL': '多模态理解模型',
                'Qwen2-VL': '多模态理解模型',
                'Qwen2.5-VL': '多模态理解模型',
                'Qwen3-VL': '多模态理解模型',
                'Qwen3.5': '多模态理解模型',
                'Qwen2.5-Omni': '全模态理解模型',
                'Qwen3-Omni': '全模态理解模型',
                'Magistral': '多模态理解模型',
                'Whisper': '语音识别模型',
                'CosyVoice': '语音生成模型',
            }

            desc = '多模态模型'
            for key, val in desc_map.items():
                if key in model_name:
                    desc = val
                    break

            models.append({
                'name': full_name,
                'params': params,
                'task': task,
                'cluster': cluster,
                'precision': precision,
                'framework': 'MM',
                'status': '已支持',
                'category': current_category,
                'desc': desc,
                'source': 'MindSpeed-MM'
            })

    return models


def parse_mindspeed_llm(html):
    """解析 MindSpeed-LLM 支持模型列表（从 HTML 表格解析）

    表格结构（稠密/稀疏/状态空间模型）：
    | 模型 | 下载链接 | 脚本位置 | 序列长度 | 训练后端 | 集群规模 | 支持版本 | 贡献方 | 认证 |

    注意：同一模型有多个参数量时，模型名跨行（第二行没有模型名）
    命名方式：模型-参数量（如 Aquila-7B、LLaMA3-8B）
    附脚本链接：指向 MindSpeed-LLM 仓库中的训练脚本路径
    """
    models = []
    soup = BeautifulSoup(html, 'html.parser')
    tables = soup.find_all('table')

    current_category = '稠密模型'

    for table in tables:
        for prev in table.find_all_previous(['h2', 'h3', 'h4']):
            t = prev.get_text(strip=True)
            if t in ['稠密模型', '稀疏模型', '状态空间模型', '多模态模型']:
                current_category = t
                break

        if current_category == '多模态模型':
            continue

        rows = table.find_all('tr')
        if len(rows) < 2:
            continue

        headers = [th.get_text(strip=True) for th in rows[0].find_all(['th', 'td'])]
        last_model_name = None  # 用于跨行追踪
        last_script_path = ''   # 用于跨行继承脚本位置
        last_script_url = ''    # 用于跨行继承脚本链接

        for row in rows[1:]:
            cells = row.find_all(['td', 'th'])
            if len(cells) < 2:
                continue

            cell_texts = [c.get_text(strip=True) for c in cells]

            # 判断是否有模型名（9列：完整行；7列：跨行，无模型名和下载链接）
            has_model_name = False
            model_name = None
            params = ''
            script_path = ''
            script_url = ''
            download_url = ''
            seq_len = ''
            backend = ''
            cluster = ''
            version = ''
            contributor = ''
            status = '已支持'

            if len(cell_texts) >= 9:
                # 完整行：模型 | 下载链接 | 脚本位置 | 序列长度 | 训练后端 | 集群规模 | 支持版本 | 贡献方 | 认证
                model_name = cell_texts[0]
                params = cell_texts[1]
                script_path = cell_texts[2]
                seq_len = cell_texts[3]
                backend = cell_texts[4]
                cluster = cell_texts[5]
                version = cell_texts[6]
                contributor = cell_texts[7]
                cert = cell_texts[8] if len(cell_texts) > 8 else ''
                has_model_name = bool(model_name and not model_name.startswith('---'))

                # 提取下载链接 URL
                dl_link = cells[1].find('a') if len(cells) > 1 else None
                if dl_link:
                    download_url = dl_link.get('href', '')

                # 提取脚本链接 URL
                script_link = cells[2].find('a') if len(cells) > 2 else None
                if script_link:
                    script_url = script_link.get('href', '')

                # 认证状态
                if 'Test' in cert or '测试' in cert:
                    status = '测试中'
            elif len(cell_texts) == 8:
                # 8列：模型 | 下载链接 | 脚本位置 | 序列长度 | 训练后端 | 集群规模 | 支持版本 | 认证
                # 或 模型 | 下载链接 | 脚本位置 | 序列长度 | 训练后端 | 集群规模 | 贡献方 | 认证
                model_name = cell_texts[0]
                params = cell_texts[1]
                script_path = cell_texts[2]
                seq_len = cell_texts[3]
                backend = cell_texts[4]
                cluster = cell_texts[5]
                # 第6列可能是版本或贡献方
                version_or_contrib = cell_texts[6]
                cert = cell_texts[7]
                has_model_name = bool(model_name and not model_name.startswith('---'))

                # 尝试判断第6列是版本还是贡献方
                if any(kw in version_or_contrib for kw in ['Ascend', 'OpenMind', 'China Mobile']):
                    contributor = version_or_contrib
                else:
                    version = version_or_contrib

                # 提取下载链接 URL
                dl_link = cells[1].find('a') if len(cells) > 1 else None
                if dl_link:
                    download_url = dl_link.get('href', '')

                # 提取脚本链接 URL
                script_link = cells[2].find('a') if len(cells) > 2 else None
                if script_link:
                    script_url = script_link.get('href', '')

                if 'Test' in cert or '测试' in cert:
                    status = '测试中'
            elif len(cell_texts) == 7:
                # 7列：跨行，无模型名和脚本位置（col0/col2 有 rowspan）
                # 参数量 | 序列长度 | 训练后端 | 集群规模 | 支持版本 | 贡献方 | 认证
                params = cell_texts[0]
                seq_len = cell_texts[1]
                backend = cell_texts[2]
                cluster = cell_texts[3]
                version = cell_texts[4]
                contributor = cell_texts[5]
                cert = cell_texts[6] if len(cell_texts) > 6 else ''
                model_name = last_model_name  # 使用上一行的模型名
                has_model_name = bool(model_name)

                # 提取下载链接 URL（参数量列可能包含下载链接）
                dl_link = cells[0].find('a') if len(cells) > 0 else None
                if dl_link:
                    download_url = dl_link.get('href', '')

                # 脚本位置继承上一行的（col2 有 rowspan）
                script_path = last_script_path if last_script_path else ''
                script_url = last_script_url if last_script_url else ''

                if 'Test' in cert or '测试' in cert:
                    status = '测试中'
            else:
                continue

            if has_model_name:
                last_model_name = model_name
                last_script_path = script_path
                last_script_url = script_url
            elif not model_name:
                continue

            # 命名方式：模型-参数量
            full_name = f"{model_name}-{params}" if params else model_name

            desc_map = {
                'Aquila': '语言模型', 'Baichuan': '语言模型', 'Bloom': '多语言语言模型',
                'ChatGLM': '对话语言模型', 'GLM4': '对话语言模型', 'CodeLlama': '代码语言模型',
                'InternLM': '语言模型', 'LLaMA': '基础语言模型', 'LLaMA2': '语言模型',
                'LLaMA3': '语言模型', 'LLaMA3.1': '语言模型', 'LLaMA3.2': '轻量语言模型',
                'LLaMA3.3': '语言模型', 'Qwen': '语言模型', 'Qwen1.5': '语言模型',
                'Qwen2': '语言模型', 'Qwen2.5': '语言模型', 'Qwen3': '语言模型',
                'QwQ': '推理模型', 'Qwen2.5-Math': '数学推理模型', 'CodeQwen': '代码语言模型',
                'Yi': '语言模型', 'Yi1.5': '语言模型', 'Mistral': '语言模型',
                'Gemma': '语言模型', 'Gemma2': '语言模型', 'MiniCPM': '轻量语言模型',
                'MiniCPM3': '轻量语言模型', 'Phi3.5': '轻量语言模型',
                'DeepSeek-Math': '数学推理模型', 'DeepSeek-R1-Distill': '蒸馏推理模型',
                'Seed-OSS': '语言模型', 'Magistral': '语言模型', 'PLM': '语言模型',
                'Grok-1': 'MoE语言模型', 'Mixtral': 'MoE语言模型',
                'DeepSeek-V2': 'MoE语言模型', 'DeepSeek-V3': 'MoE语言模型',
                'DeepSeek-V4': 'MoE语言模型', 'Hunyuan': 'MoE语言模型',
                'GPT4': 'MoE语言模型', 'GLM4.5': 'MoE语言模型', 'GLM5': 'MoE语言模型',
                'Step3.5': 'MoE语言模型', 'LongCat': 'MoE语言模型',
                'MiniMax': 'MoE语言模型', 'Mamba2': 'SSM语言模型', 'Mamba3': 'SSM语言模型',
                'Ring': 'MoE语言模型', 'Ling-mini': 'MoE语言模型',
            }

            desc = '语言模型'
            for key, val in desc_map.items():
                if key in model_name:
                    desc = val
                    break

            models.append({
                'name': full_name,
                'params': params,
                'task': '预训练/微调',
                'cluster': cluster,
                'precision': 'BF16',
                'framework': 'LLM',
                'status': status,
                'category': current_category,
                'desc': desc,
                'script_path': script_path,
                'script_url': script_url,
                'download_url': download_url,
                'seq_len': seq_len,
                'backend': backend,
                'version': version,
                'contributor': contributor,
                'source': 'MindSpeed-LLM'
            })

    return models


# ============ 辅助函数 ============

def _parse_deploy_hardware(hardware_text):
    """解析部署硬件信息，将支持矩阵中的硬件列文本映射为标准硬件名称

    支持矩阵硬件列可能包含：
    - A2/A3 → Atlas 800I A3 / Atlas 800T A3
    - Ascend 950 Products → Atlas 800I A3 / Atlas 800T A3
    - Atlas 800I A3 / Atlas 800T A3 → 直接保留
    - 运行设备/硬件设备/设备/运行环境等字段 → 提取具体硬件型号

    Args:
        hardware_text: 支持矩阵中的硬件列文本

    Returns:
        标准化的硬件名称字符串
    """
    if not hardware_text:
        return 'Atlas 800I A3'

    text = hardware_text.strip()

    # 如果已经是标准硬件名称，直接返回
    if 'Atlas' in text:
        return text

    # 如果包含 A2/A3 等简写，映射为标准名称
    if 'A2' in text and 'A3' in text:
        return 'Atlas 800I A3 / Atlas 800T A3'
    elif 'A2' in text:
        return 'Atlas 800I A3'
    elif 'A3' in text:
        return 'Atlas 800T A3'

    # 如果包含 Ascend 950 等产品线名称，映射为标准名称
    if 'Ascend 950' in text or '950' in text:
        return 'Atlas 800I A3 / Atlas 800T A3'

    # 如果包含具体设备型号关键词，提取并保留
    if '运行设备' in text or '硬件设备' in text or '设备' in text or '运行环境' in text:
        # 尝试从文本中提取具体硬件型号
        hw_match = re.search(r'(Atlas\s+\w+(?:\s+\w+)?)', text)
        if hw_match:
            return hw_match.group(1)
        # 尝试提取 Ascend 产品信息
        ascend_match = re.search(r'(Ascend\s+\w+(?:\s+\w+)?)', text)
        if ascend_match:
            return ascend_match.group(1)

    # 默认返回
    return text if text else 'Atlas 800I A3'


# ============ GitCode vLLM Ascend Markdown 解析 ============

GITCODE_V4_API = 'https://api.gitcode.com/api/v4/projects/gh_mirrors%2Fvl%2Fvllm-ascend'
GITCODE_V4_HOST = 'api.gitcode.com'
GITCODE_V4_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Origin': 'https://gitcode.com',
    'Referer': 'https://gitcode.com/',
}


def _gitcode_v4_get(path, retries=4):
    import socket
    last_err = None
    for attempt in range(retries):
        try:
            socket.getaddrinfo(GITCODE_V4_HOST, 443)
        except Exception as dns_err:
            last_err = dns_err
            time.sleep(2 * (attempt + 1))
            continue
        try:
            url = f'{GITCODE_V4_API}{path}'
            resp = requests.get(url, headers=GITCODE_V4_HEADERS, timeout=15)
            if resp.status_code == 200:
                return resp
            if resp.status_code == 429:
                # 限流：退避 30s 后重试
                print(f'    ⏳ API 限流 (429)，等待 30s 后重试 {attempt + 1}/{retries}')
                time.sleep(30)
                last_err = 'HTTP 429'
                continue
            last_err = f'HTTP {resp.status_code}'
        except Exception as exc:
            last_err = exc
        time.sleep(2 * (attempt + 1))
    return None


def _extract_hardware_from_markdown_table(text):
    hardware_entries = []
    lines = text.split('\n')
    in_table = False
    header_idx = -1
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('|') and stripped.endswith('|'):
            cells = [c.strip() for c in stripped.strip('|').split('|')]
            for i, cell in enumerate(cells):
                if 'hardware' in cell.lower() or '硬件' in cell:
                    header_idx = i
                    in_table = True
            if in_table:
                continue
            if in_table and header_idx >= 0 and header_idx < len(cells):
                hw = cells[header_idx]
                if hw and hw != '-':
                    hardware_entries.append(hw)
        else:
            if in_table:
                break
    return hardware_entries


def _gitcode_get_md(basename):
    path = f'/repository/files/docs%2Fsource%2Ftutorials%2Fmodels%2F{basename}/raw?ref=main'
    resp = _gitcode_v4_get(path)
    if resp is None:
        return None
    return resp.text


def parse_vllm_ascend_gitcode(html=None, full=False):
    models = []
    tree_path = '/repository/tree?path=docs/source/tutorials/models&per_page=100'
    resp = _gitcode_v4_get(tree_path)
    if resp is None:
        print('  ✗ GitCode API V4 目录列表获取失败')
        return []

    items = resp.json()
    md_files = [it['name'] for it in items if it.get('type') == 'blob' and it['name'].endswith('.md') and it['name'] != 'index.md']
    print(f'  GitCode models 目录: 共 {len(md_files)} 个 .md 文件')

    for i, fname in enumerate(md_files, 1):
        print(f'  [{i}/{len(md_files)}] 解析 {fname}...')
        content = _gitcode_get_md(fname)
        if not content:
            print(f'    ✗ 读取失败')
            continue

        base_name = fname[:-3]
        title_match = re.search(r'^#\s+(.+)$', content, re.MULTILINE)
        display_name = title_match.group(1).strip() if title_match else base_name

        hw_entries = _extract_hardware_from_markdown_table(content)
        if not hw_entries:
            print(f'    - 无硬件需求表，跳过')
            continue

        for hw in hw_entries:
            deploy_hw = _parse_deploy_hardware(hw)
            model_name = base_name
            variant_match = re.match(r'^(\S+?)(?:\s*[\(（].+?[\)）])?$', display_name)
            if variant_match:
                model_name = variant_match.group(1)

            developer = _detect_developer(model_name)
            architecture = _detect_architecture(model_name)
            tags = _detect_tags(model_name, 'LLM', architecture)

            model_id = re.sub(r'[^a-z0-9]', '-', model_name.lower()).strip('-')
            model_id = re.sub(r'-+', '-', model_id)

            models.append({
                'id': model_id,
                'name': model_name,
                'displayName': display_name,
                'category': 'LLM',
                'developer': developer,
                'parameters': '',
                'architecture': architecture,
                'supportLevel': '✅ 已支持',
                'framework': 'vLLM',
                'minHardware': deploy_hw,
                'recommendedHardware': deploy_hw,
                'inferencePerf': '优',
                'trainingPerf': '良',
                'mindsporeSupport': '需迁移',
                'cannVersion': '8.0+',
                'notes': f'vLLM Ascend GitCode · 硬件: {hw}',
                'tags': tags,
                'docUrl': f'https://gitcode.com/gh_mirrors/vl/vllm-ascend/blob/main/docs/source/tutorials/models/{fname}',
                'source': 'vLLM Ascend GitCode'
            })

    print(f'  GitCode vLLM Ascend: 共解析 {len(models)} 个模型')
    return models


def _detect_developer(name):
    """根据模型名称检测开发者"""
    dev_map = {
        'DeepSeek': '深度求索', 'Qwen': '阿里云', 'GLM': '智谱AI', 'ChatGLM': '智谱AI',
        'CodeGeeX': '智谱AI', 'Baichuan': '百川智能', 'LLaMA': 'Meta', 'Llama': 'Meta',
        'Yi': '零一万物', 'Intern': '上海AI实验室', 'Mistral': 'Mistral AI', 'Mixtral': 'Mistral AI',
        'MiniCPM': '面壁智能', 'Phi': 'Microsoft', 'Gemma': 'Google', 'Kimi': '月之暗面',
        'MiniMax': 'MiniMax', 'MINIMAX': 'MiniMax', 'Ernie': '百度', 'ERNIE': '百度',
        'Stable': 'Stability AI', 'Whisper': 'OpenAI', 'Pangu': '华为', 'openPangu': '华为',
        'Hunyuan': '腾讯', 'FireRed': '华为', 'BAGEL': '字节跳动', 'ByteDance': '字节跳动',
        'Mammoth': '字节跳动', 'Helios': 'BestWishYsh', 'MagiHuman': 'SII-GAIR',
        'Ovis': 'OvisAI', 'LongCat': '美团', 'CosyVoice': 'FunAudioLLM', 'FunAudio': 'FunAudioLLM',
        'OmniVoice': 'k2-fsa', 'VoxCPM': 'OpenBMB', 'MOSS': 'OpenMOSS', 'Higgs': 'Boson AI',
        'IndexTTS': 'IndexTeam', 'NextStep': '阶跃星辰', 'stepfun': '阶跃星辰',
        'MiMo': '小米', 'Xiaomi': '小米', 'Fish': 'Fish Audio', 'fishaudio': 'Fish Audio',
        'SenseNova': '商汤', 'Lance': '字节跳动', 'HiDream': 'HiDream', 'Krea': 'Krea',
        'OmniGen': 'OmniGen', 'SoulX': 'Soul AI Lab', 'AudioX': 'zhangj1an',
        'GR00T': 'NVIDIA', 'nvidia': 'NVIDIA', 'Cosmos': 'NVIDIA', 'FLUX': 'Black Forest Labs',
        'Wan': 'Wan AI', 'LTX': 'Lightricks', 'Aria': 'Rhymes AI', 'Florence': 'Microsoft',
        'PaddleOCR': '百度', 'QVQ': '阿里云', 'Molmo': 'Allen AI', 'Bert': 'Google',
        'RoBERTa': 'Google',
    }
    for key, val in dev_map.items():
        if key in name:
            return val
    return '社区'


def _detect_architecture(name):
    """根据模型名称检测架构"""
    if any(k in name for k in ['MoE', 'A3B', 'A22B', 'W8A8', 'W4A8']):
        return 'MoE'
    if any(k in name for k in ['VL', 'Vision', 'Omni']):
        return 'Vision-Language'
    if any(k in name for k in ['Diffusion', 'SD']):
        return 'Diffusion'
    if any(k in name for k in ['Embedding', 'Reranker']):
        return 'Embedding'
    if any(k in name for k in ['Reward', 'RM']):
        return 'Reward Model'
    if any(k in name for k in ['TTS', 'Voice', 'Speech', 'Singer', 'Audio']):
        return '语音模型'
    if any(k in name for k in ['VLA']):
        return 'VLA'
    return 'Transformer'


def _detect_tags(name, category, architecture):
    """根据模型名称检测标签"""
    tags = [category]
    if architecture == 'MoE':
        tags.append('MoE')
    if any(k in name for k in ['VL', 'Vision', 'Omni', 'Image']):
        tags.append('视觉')
    if any(k in name for k in ['Video', 'T2V', 'I2V']):
        tags.append('视频')
    if any(k in name for k in ['Coder', 'Code']):
        tags.append('代码')
    if any(k in name for k in ['Embedding', 'Reranker']):
        tags.append('嵌入')
    if any(k in name for k in ['Reranker']):
        tags.append('排序')
    if any(k in name for k in ['Audio', 'Voice', 'Speech', 'ASR']):
        tags.append('音频')
    if any(k in name for k in ['TTS', 'Voice', 'Speech']):
        tags.append('语音合成')
    if any(k in name for k in ['Thinking', 'R1']):
        tags.append('推理')
    if any(k in name for k in ['Math']):
        tags.append('数学')
    if any(k in name for k in ['Diffusion', 'DiT']):
        tags.append('扩散模型')
    if any(k in name for k in ['Robot', 'VLA']):
        tags.append('具身智能')
    if any(k in name for k in ['Singer', 'SVC']):
        tags.append('歌声合成')
    if any(k in name for k in ['Edit']):
        tags.append('编辑')
    if any(k in name for k in ['OCR']):
        tags.append('OCR')
    return tags


def _detect_doc_type(doc_url, timeout=10, model_name=None):
    """通过爬取页面实际内容判断文档类型。

    类型定义：
      'deploy' — 部署文档：包含部署指导、环境准备、容器创建、硬件配置等
      'intro'  — 模型介绍：模型架构、评测、使用说明等（无部署指导内容）
      'quant'  — 量化说明：W8A8、W4A8、INT8 等量化权重说明
      ''       — 无法确定（留空，前端按兼容逻辑处理）

    判断策略（按优先级）：
      1. 页面 Title 关键词判断
      2. AI 生成简介关键词判断
      3. 页面标签栏（tags/徽章）关键词判断
      4. 页面内容关键词权重打分

    Args:
        doc_url: 页面 URL
        timeout: 请求超时（秒）
        model_name: 保留参数，不使用（由页面内容决定）

    Returns:
        文档类型字符串：'deploy', 'intro', 'quant', ''
    """
    if not doc_url:
        return ''

    # 尝试获取页面内容（自动处理 WAF 418 拦截，重试时换 curl UA）
    try:
        html = fetch_url_quick(doc_url, timeout=timeout)
        if not html:
            return ''
    except Exception:
        return ''

    try:
        soup = BeautifulSoup(html, 'html.parser')
        title = (soup.title.string or '') if soup.title else ''
        title_text = title.strip()
        page_text = soup.get_text(separator=' ', strip=True)

        # ----- 策略1：检查页面 Title -----
        # Title 中包含 AI 生成简介时，按简介内容判断
        # 量化关键词优先级高于部署关键词（如"降低 W4A8 量化场景的资源占用"应归为 quant）
        if '此简介由AI生成' in title_text:
            if any(kw in title_text for kw in ['量化', 'W4A8', 'W8A8', 'INT8', 'INT4']):
                return 'quant'
            if any(kw in title_text for kw in ['部署指导', '部署指南', '环境准备',
                                                '容器', '推理服务', '微调', '全参微调',
                                                '性能优化', '服务化', 'Docker镜像']):
                return 'deploy'
            # 只有 "模型介绍" 而无部署/量化关键词
            if any(kw in title_text for kw in ['模型介绍', '模型文件']):
                return 'intro'
            # 含 "部署" 单字时进一步判断（排除"降低量化场景的资源占用"这种误判）
            if '部署' in title_text:
                return 'deploy'

        # ----- 策略2：检查页面标签/徽章区域 -----
        tags_section = soup.find_all(['span', 'a', 'div'], class_=re.compile(r'tag|label|badge|topic|Topic'))
        tag_texts = ' '.join(t.get_text(strip=True) for t in tags_section)

        has_deploy_tag = any(kw in tag_texts for kw in ['Deployment', '部署', 'Inference', '推理', 'Serving'])
        has_quant_tag = any(kw in tag_texts for kw in ['Quantization', '量化', 'W8A8', 'W4A8', 'INT8', 'INT4'])
        has_intro_only = 'Model Introduction' in tag_texts and not has_deploy_tag and not has_quant_tag

        # 仅含 "Model Introduction" 标签且内容中无部署/量化关键词 → intro
        if has_intro_only:
            deploy_content_check = any(kw in page_text for kw in [
                '部署指导', '部署指南', '环境准备', '硬件配置', 'Docker',
                '容器', '推理服务', '启动参数', '性能基线',
            ])
            quant_content_check = any(kw in page_text for kw in [
                '量化说明', '量化格式', '量化权重', 'W8A8', 'W4A8',
            ])
            if not deploy_content_check and not quant_content_check:
                return 'intro'

        # ----- 策略3：页面内容关键词加权打分 -----
        deploy_score = 0
        intro_score = 0
        quant_score = 0

        # 部署文档关键词（权重高），词频加权
        deploy_kw = {
            '部署指导': 20, '部署指南': 20, '环境准备': 15, '硬件配置': 12,
            '快速开始': 5, '启动服务': 10, '推理服务': 12, '容器': 10,
            'Docker': 10, 'docker': 10, '镜像': 8, '启动参数': 10,
            '服务框架': 10, '端口': 5, '配置文件': 7,
            '全参微调': 10, '微调任务': 8, '推理任务': 10,
            '性能基线': 8, '性能测试': 8, '延迟测试': 6, '性能优化': 8,
            '模型路径': 6, '权重目录': 6, '交付目录': 8,
            'NPU': 6, 'npu': 6, 'Ascend': 4,
            '部署配置': 12, '部署流程': 12, '部署步骤': 12,
            '环境': 4, '适配': 4, '推理': 4, '优化': 3,
            # 用户补充规则：docker run + vllm serve → 部署文档
            'docker run': 25, 'vllm serve': 25,
            # 用户补充规则：python3 inference.py / python inference.py → 适配文档
            'python3 inference.py': 18, 'python inference.py': 18,
        }
        # 模型介绍关键词
        intro_kw = {
            '模型介绍': 15, 'Introduction': 8, '模型架构': 10, 'Architecture': 8,
            '评测结果': 10, 'Evaluation': 8, 'Benchmark': 5,
            '模型信息': 10, '训练数据': 8, 'Pretraining': 6,
            '技术报告': 8, '引用': 4, 'Citation': 4,
            'Model Card': 10, '模型卡片': 10,
            '下载模型': 6, '权重文件': 5, '模型文件': 5,
            '模型总参': 8, '激活参数': 8, '总参数': 6,
        }
        # 量化说明关键词
        quant_kw = {
            '量化说明': 20, '量化格式': 15, '量化权重': 15, '权重量化': 12,
            '激活量化': 12, '量化参数': 12, '量化配置': 12,
            'W8A8': 15, 'W4A8': 15, 'W4A16': 12, 'INT8': 10, 'INT4': 10,
            'W8A16': 10, 'FP8': 8, 'BF16': 4,
            'per-channel': 8, 'per-tensor': 8, 'per-token': 8,
            'symmetric': 6, 'asymmetric': 6, '非对称': 8,
            'ModelSlim': 10, 'quant_model': 10,
            '量化场景': 8, '量化': 5,
        }

        for kw, score in deploy_kw.items():
            if kw in page_text:
                deploy_score += score
        for kw, score in intro_kw.items():
            if kw in page_text:
                intro_score += score
        for kw, score in quant_kw.items():
            if kw in page_text:
                quant_score += score

        # 取最高分
        max_score = max(deploy_score, intro_score, quant_score)

        # 用户补充规则：链接中仅有 msmodelslim（无部署/介绍内容）→ 量化
        if 'msmodelslim' in page_text and deploy_score < 10 and intro_score < 5:
            return 'quant'

        if max_score < 15:  # 分数过低，无法判断
            return ''

        if quant_score == max_score and quant_score >= 18:
            return 'quant'
        if deploy_score == max_score and deploy_score >= 18:
            return 'deploy'
        if intro_score == max_score and intro_score >= 15:
            return 'intro'

        # 平局或不确定时：检查 Title 辅助判断
        if any(kw in title_text for kw in ['部署指导', '部署指南', '部署']):
            return 'deploy'
        if any(kw in title_text for kw in ['量化', 'W8A8', 'W4A8']):
            return 'quant'

        return ''

    except Exception:
        return ''


# ============ 仓库 README 硬件信息提取（repo-reader 方法）============
# GitCode 网页（gitcode.com/...）被 CloudWAF 拦截返回 418，
# 但 raw.gitcode.com 的 raw 地址可正常读取 README.md。
# 该通道作为硬件信息提取的首选通道，失败时才回退到网页解析。

_README_HOST = 'raw.gitcode.com'


def _repo_path_from_url(doc_url):
    """从 GitCode 仓库/文档链接中提取 owner/repo。

    支持：
      https://gitcode.com/{owner}/{repo}
      https://gitcode.com/{owner}/{repo}/tree/main/...
      https://ai.gitcode.com/{owner}/{repo}
      https://raw.gitcode.com/{owner}/{repo}/raw/main/README.md
    """
    if not doc_url:
        return None
    m = re.match(r'https?://(?:raw\.|ai\.)?gitcode\.com/([^/]+)/([^/?#]+)', doc_url)
    if not m:
        return None
    owner, repo = m.group(1), m.group(2)
    if owner in ('channels', 'org', 'explore', 'search', 'gh_mirrors'):
        return None
    return f'{owner}/{repo}'


def _fetch_repo_readme(doc_url, timeout=8, retries=3):
    """按 repo-reader 方法读取仓库 README.md（走 raw.gitcode.com）。

    依次尝试 main / master 分支，带 DNS 预解析与重试。
    返回 README 文本；仓库无 README 或全部失败时返回 None。
    """
    repo_path = _repo_path_from_url(doc_url)
    if not repo_path:
        return None

    import socket
    for branch in ('main', 'master'):
        url = f'https://{_README_HOST}/{repo_path}/raw/{branch}/README.md'
        for attempt in range(retries):
            try:
                socket.getaddrinfo(_README_HOST, 443)
            except Exception:
                time.sleep(2 * (attempt + 1))
                continue
            try:
                resp = requests.get(url, headers=HEADERS, timeout=timeout)
                if resp.status_code == 200 and resp.text.strip():
                    return resp.text
                if resp.status_code == 404:
                    break  # 该分支无 README，换下一个分支
            except Exception:
                pass
            time.sleep(1)
    return None


def _clean_hw_text(val):
    """清洗从 Markdown 表格/字段取到的硬件文本：合并空白、去残留标记、限长。"""
    if not val:
        return None
    val = re.sub(r'\s+', ' ', str(val)).strip().strip('|').strip()
    # 表格粘连（如 "Atlas 800T A3hostname卡型Ascend"）时截断到首个产品名
    for marker in ('hostname', 'Hostname', '卡型', '卡数', '镜像'):
        idx = val.find(marker)
        if idx > 0:
            val = val[:idx].strip()
    if len(val) > 100:
        val = val[:100].rstrip() + '…'
    return val or None


def _extract_hardware_from_readme(md):
    """从 README Markdown 中提取硬件部署要求。

    只认结构化字段（硬件章节内的表格、"适配硬件：xxx" 这类显式字段），
    避免从正文随机抓取 "Ascend ..." 造成脏值；无法确定时返回 None。
    """
    if not md:
        return None

    lines = md.split('\n')

    # 1) 定位硬件章节标题（## 2. 环境与硬件 / ### 2.1 硬件环境 / ## Hardware）
    section_start = None
    section_level = None
    for i, line in enumerate(lines):
        m = re.match(r'^(#{1,6})\s*(.+)$', line.strip())
        if m and re.search(r'(硬件|hardware)', m.group(2), re.I):
            section_start = i + 1
            section_level = len(m.group(1))
            break

    def _table_rows(block):
        rows = []
        for l in block:
            s = l.strip()
            if s.startswith('|') and s.endswith('|'):
                rows.append([c.strip() for c in s.strip('|').split('|')])
        return rows

    def _hw_field_value(cells):
        """形如 | 适配硬件 | Ascend 910 系列（Ascend910_9382 / A3） |"""
        if len(cells) < 2:
            return None
        key = cells[0].strip('*` ')
        if re.search(r'(适配硬件|支持硬件|硬件要求|硬件设备|运行设备|卡型|卡类型|^硬件$)', key, re.I):
            val = cells[1].strip('*` ')
            if val and val not in ('-', '—', 'N/A', 'NA', '') \
                    and val not in ('说明', '描述', '备注', '项目', '参数', '要求', '版本', '实测值'):
                return _clean_hw_text(val)
        return None

    if section_start is not None:
        block = []
        for l in lines[section_start:]:
            m = re.match(r'^(#{1,6})\s+', l.strip())
            if m and len(m.group(1)) <= section_level:
                break
            block.append(l)

        rows = _table_rows(block)
        for cells in rows:
            val = _hw_field_value(cells)
            if val:
                return val

        # 形如 | A3 | Ascend910C | Atlas 800I A3 | 8 卡默认 |
        atlas_products, ascend_chips = [], []
        for cells in rows:
            joined = ' '.join(cells)
            if not re.search(r'(Atlas|Ascend\s*9|A2|A3)', joined):
                continue
            for c in cells:
                if 'Atlas' in c and c not in atlas_products:
                    atlas_products.append(c)
                elif re.search(r'Ascend\s*9', c) and c not in ascend_chips:
                    ascend_chips.append(c)
        # 优先产品名（Atlas 800I A3），没有时退回芯片型号
        if atlas_products:
            return _clean_hw_text(' / '.join(atlas_products[:2]))
        if ascend_chips:
            return _clean_hw_text(' / '.join(ascend_chips[:2]))

    # 2) 全文档表格扫描：硬件字段可能出现在没有"硬件"标题的表格里
    #    （如"推理环境准备"章节的 | 硬件 | Atlas 800I A3 |）
    for line in lines:
        s = line.strip()
        if s.startswith('|') and s.endswith('|'):
            val = _hw_field_value([c.strip() for c in s.strip('|').split('|')])
            if val:
                return val

    # 3) 全文回退：只认显式硬件字段，避免误抓正文
    m = re.search(r'(?:适配硬件|支持硬件|硬件要求|硬件设备)[：:]\s*([^\n|]{2,60})', md)
    if m:
        val = m.group(1).strip()
        if val:
            return _clean_hw_text(val)
    return None


def _extract_hardware_from_deploy_page(doc_url):
    """从模型部署页面中提取硬件设备信息

    部署页面中可能包含以下字段：
    - 运行设备
    - 硬件设备
    - 设备
    - 运行环境
    - 支持硬件
    - 硬件要求

    这些字段通常以表格或列表形式出现在部署指南中。

    由于 GitCode 页面被 CloudWAF 拦截（418），提取顺序为：
    1. 走 raw.gitcode.com 读取仓库 README.md，解析其中的硬件表格/字段（首选，稳定可用）
    2. 回退：原始 doc_url 网页解析
    3. 回退：gitcode.com 的 raw 地址

    Args:
        doc_url: 模型部署页面 URL

    Returns:
        提取到的硬件名称字符串，如果无法提取则返回 None
    """
    if not doc_url:
        return None

    try:
        # 首选：repo-reader 方法（raw.gitcode.com 读取 README.md）
        # README 能拿到时以它为准（解析不到就返回 None），不再进入网页解析，
        # 避免把 Markdown 当 HTML 解析而抓出正文噪声。
        readme = _fetch_repo_readme(doc_url)
        if readme:
            return _extract_hardware_from_readme(readme)

        # GitCode 仓库页被 CloudWAF 拦截（418），README 拿不到时直接放弃。
        # 旧的正则策略会在正文里随机抓 "Ascend..." 产生脏值，不再使用。
        if _repo_path_from_url(doc_url):
            return None

        # 回退：网页解析（仅非 GitCode 仓库的数据源，如 docs.vllm.ai）
        html = fetch_url_quick(doc_url, timeout=5)

        if not html:
            return None

        # 回退路径可能拿到 raw Markdown（如 gitcode raw 地址可用时），
        # 此时按 Markdown 表格解析，不能用 HTML 正则策略（会从正文抓出脏值）。
        head = html[:400].lower()
        if '<html' not in head and '<table' not in head and '<div' not in head:
            return _extract_hardware_from_readme(html)

        soup = BeautifulSoup(html, 'html.parser')

        # 策略1：查找包含硬件关键词的表格
        tables = soup.find_all('table')
        for table in tables:
            rows = table.find_all('tr')
            if not rows:
                continue
            headers = [th.get_text(strip=True).lower() for th in rows[0].find_all(['th', 'td'])]
            for i, header in enumerate(headers):
                if any(kw in header for kw in ['运行设备', '硬件设备', '设备', '运行环境',
                                                '支持硬件', '硬件要求', '硬件', 'hardware',
                                                'device', 'environment']):
                    for row in rows[1:]:
                        cells = row.find_all(['td', 'th'])
                        if i < len(cells):
                            cell_text = cells[i].get_text(strip=True)
                            if cell_text and cell_text not in ['-', '—', '', 'N/A', 'NA']:
                                return _parse_deploy_hardware(cell_text)

        # 策略2：查找包含硬件关键词的定义列表或段落
        for keyword in ['运行设备', '硬件设备', '运行环境', '支持硬件', '硬件要求', '硬件']:
            # 查找包含关键词的 dt/dd 对
            dt_tags = soup.find_all('dt')
            for dt in dt_tags:
                if keyword in dt.get_text(strip=True):
                    dd = dt.find_next_sibling('dd')
                    if dd:
                        text = dd.get_text(strip=True)
                        if text and text not in ['-', '—', '', 'N/A', 'NA']:
                            return _parse_deploy_hardware(text)

            # 查找包含关键词的 strong/b 标签后的文本
            strong_tags = soup.find_all(['strong', 'b'])
            for tag in strong_tags:
                if keyword in tag.get_text(strip=True):
                    parent = tag.parent
                    if parent:
                        full_text = parent.get_text(strip=True)
                        # 尝试提取 Atlas 或 Ascend 型号
                        hw_match = re.search(r'(Atlas\s+\w+(?:\s+\w+)?)', full_text)
                        if hw_match:
                            return hw_match.group(1)
                        ascend_match = re.search(r'(Ascend\s+\w+(?:\s+\w+)?)', full_text)
                        if ascend_match:
                            return ascend_match.group(1)

        # 策略3：在页面文本中搜索 Atlas 硬件型号
        page_text = soup.get_text()
        atlas_matches = re.findall(r'Atlas\s+\w+(?:\s+\w+)?', page_text)
        if atlas_matches:
            # 去重并返回最常见的型号
            unique_hw = list(set(atlas_matches))
            if len(unique_hw) <= 3:
                return ' / '.join(unique_hw)
            return unique_hw[0]

        # 策略4：在页面文本中搜索 NPU 相关硬件描述
        # 匹配如 "Atlas 800I A3 NPU + Ascend 910B NPU * 4" 等完整硬件描述
        npu_matches = re.findall(
            r'(Atlas\s+\w+(?:\s+\w+)?(?:\s+NPU)?(?:\s*\+\s*Ascend\s+\w+(?:\s+\w+)?(?:\s+NPU)?(?:\s*\*\s*\d+)?)?)',
            page_text
        )
        if npu_matches:
            unique_npu = list(set(npu_matches))
            return ' / '.join(unique_npu)

        # 策略5：搜索 Ascend NPU 型号（如 Ascend 910B NPU）
        ascend_npu_matches = re.findall(r'Ascend\s+\w+(?:\s+\w+)?(?:\s+NPU)?(?:\s*\*\s*\d+)?', page_text)
        if ascend_npu_matches:
            unique_ascend = list(set(ascend_npu_matches))
            return ' / '.join(unique_ascend)

        return None

    except Exception:
        return None


def merge_models(all_source_models, no_dedup_sources=None, dedupe=True):
    """合并多个来源的模型。

    dedupe=False 时不做模型名去重，所有抓取到的记录原样保留（适配清单当前使用此模式）；
    dedupe=True 时按模型名去重，no_dedup_sources 中的来源除外。
    """
    if no_dedup_sources is None:
        no_dedup_sources = set()

    merged = []
    seen = set()

    for models in all_source_models:
        for m in models:
            source = m.get('source', '')
            if not dedupe or source in no_dedup_sources:
                # 不做去重，全部保留
                merged.append(m)
            else:
                # 其他来源按名称去重
                key = m.get('name', '').lower().replace(' ', '').replace('/', '').replace('-', '')
                if not key:
                    continue
                if key not in seen:
                    seen.add(key)
                    merged.append(m)

    return merged


# ============ 保留性增量合并（不覆盖手工整理结果） ============
# 背景：后台/定时爬取若全量覆盖 models.json、models-lite.json，
# 会把人工整理过的记录全部重置。因此爬取后以现有已整理文件为基线做“保留性”合并：
#   - 已存在条目（按 id+source 匹配）保留手工整理的 name/displayName，仅更新其他字段；
#   - 新增条目保持后端返回的原始模型名，不做变体名归一化（如 -w8a8 后缀原样保留）。


def _load_baseline():
    """读取现有已整理的 models.json 作为基线，返回匹配键->记录 索引。
    匹配键优先用 docUrl（对同一模型唯一稳定）；docUrl 为空时退回 (id, source)。
    同 (id, source) 存在多条（不同 docUrl 的独立条目）时，优先保留带
    displayName 的手工整理条目。"""
    path = os.path.join(DATA_DIR, 'models.json')
    if not os.path.exists(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            records = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}
    idx = {}
    for m in records:
        if m.get('docUrl'):
            key = ('url', m.get('docUrl'), m.get('source', ''))
        elif m.get('id'):
            key = ('id', m.get('id'), m.get('source', ''))
        else:
            continue
        old = idx.get(key)
        # 同一键多条时，优先保留带 displayName 的手工整理条目
        if old is None or ('displayName' in m and 'displayName' not in old):
            idx[key] = m
    return idx


def merge_crawled_with_baseline(merged_models):
    """把爬虫新抓取的模型与现有已整理数据做保留性合并，返回合并后的列表。"""
    baseline = _load_baseline()

    def _baseline_lookup(m):
        if m.get('docUrl'):
            return baseline.get(('url', m.get('docUrl'), m.get('source', '')))
        if m.get('id'):
            return baseline.get(('id', m.get('id'), m.get('source', '')))
        return None

    result = []
    kept = 0      # 命中基线、保留手工整理的条目数
    updated = 0   # 命中基线且字段有更新的条目数
    added = 0     # 新增条目数
    for m in merged_models:
        old = _baseline_lookup(m)
        if old is not None:
            # 已存在：保留手工整理的 name / displayName，其余字段用爬取到的新值
            if 'displayName' in old:
                m['displayName'] = old['displayName']
            if old.get('name'):
                m['name'] = old['name']
            kept += 1
            if old != m:
                updated += 1
        else:
            # 新增：保持后端返回的原始模型名（含变体后缀），不做名称归一化
            added += 1
        result.append(m)
    print(f"  保留基线条目: {kept}（其中字段更新 {updated}），新增条目: {added}")
    return result


# ============ 主函数 ============

# 数据源 key → 解析函数。新增数据源时需选用这里已支持的 key。
PARSERS = {
    'ascend_model_ecosystem': parse_ascend_model_ecosystem,
    'vllm_ascend': parse_vllm_ascend,
    'vllm_ascend_gitcode': parse_vllm_ascend_gitcode,
    'vllm_omni': parse_vllm_omni,
    'sglang_ascend': parse_sglang_ascend,
    'gitcode_ai': parse_gitcode_ai,
    'ascend_sact': parse_ascend_sact,
    'mindspeed_mm': parse_mindspeed_mm,
    'mindspeed_llm': parse_mindspeed_llm,
}

# 参与模型清单合并的推理/适配类数据源（训练类数据源单独写入 train-models.json）
# 适配清单现在只收录昇腾模型生态门户的模型。
MODEL_SOURCE_KEYS = ['ascend_model_ecosystem']

# 这些数据源走各自的后端接口抓取，页面本身被 CloudWAF 拦截（HTTP 418），无需再抓 HTML
API_ONLY_SOURCES = {'ascend_model_ecosystem', 'gitcode_ai', 'ascend_sact', 'vllm_ascend_gitcode'}


def crawl_all(full=False, source_keys=None):
    """按 data/crawler-config.json 的配置爬取数据源并保存数据

    full=True 时 GitCode AI 走分区补抓（约 2 万条），耗时和请求量显著增加；
    默认快速模式只抓前 200 页（约 1 万条），适合每日定时任务。

    source_keys: 可选，指定只爬取的数据源 key 列表；为 None 时爬取所有启用的数据源。
    """
    crawl_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    results = {}

    sources = load_crawler_sources()
    if source_keys is not None:
        source_keys_set = set(source_keys)
        sources = [s for s in sources if s.get('key') in source_keys_set]
    print(f"=== 开始爬取 ({crawl_time})，共 {len(sources)} 个数据源 ===")

    for i, src in enumerate(sources, 1):
        key = src.get('key', '')
        name = src.get('name') or key
        url = src.get('url', '')

        if not src.get('enabled', True):
            print(f"\n[{i}/{len(sources)}] 跳过 {name}（已停用）")
            continue

        parser = PARSERS.get(key)
        if not parser:
            print(f"\n[{i}/{len(sources)}] 跳过 {name}（不支持的解析器: {key}）")
            results[key] = []
            continue

        print(f"\n[{i}/{len(sources)}] 爬取 {name}...")
        if key in API_ONLY_SOURCES:
            # 接口型数据源：页面被 CloudWAF 拦截，直接走后端 API
            html = None
            if key in ('ascend_model_ecosystem', 'gitcode_ai'):
                models = parser(None, full=full)
            else:
                models = parser(html)
        else:
            html = fetch_url(url) if url else None
            models = parser(html) if html else []

        results[key] = models
        if models:
            print(f"  ✓ 解析到 {len(models)} 个模型")
        else:
            print("  ✗ 爬取失败或未解析到数据")

    # 合并模型清单数据
    print("\n=== 合并数据 ===")
    all_model_sources = [results.get(k, []) for k in MODEL_SOURCE_KEYS]
    # 适配清单不做模型名去重：同一模型的不同仓库/变体全部保留
    merged_models = merge_models(all_model_sources, dedupe=False)
    print(f"模型清单合并后: {len(merged_models)} 个模型")

    # 对缺少硬件信息的模型，尝试从部署页面提取硬件设备信息
    # 部署页面中可能包含：运行设备、硬件设备、设备、运行环境等字段
    # 由于 GitCode 页面被 CloudWAF 拦截，探测成功率较低。
    # 提取成功则更新 minHardware/recommendedHardware 为实际硬件名；
    # 提取不到或页面不可达则保持空值（不写默认值）。
    #
    # 探测顺序：优先探测 docType 已知为 deploy 的模型（部署页面更可能有硬件信息），
    # 然后再探测其他有 docUrl 的模型，逐批进行直到达到探测上限。
    # 每批内按 docUrl 域名去重，避免同一域名失败后重复尝试。
    if full:
        print("\n=== 从部署页面提取硬件信息（full 模式跳过）===")
    else:
        print("\n=== 从部署页面提取硬件信息 ===")
        hw_extracted_count = 0
        hw_attempts = 0
        # 动态上限：模型数量 1 万以下用 200，以上用 100；可用 CRAWLER_HW_MAX_ATTEMPTS 覆盖（批量补齐时调大）
        hw_max_attempts = int(os.environ.get(
            'CRAWLER_HW_MAX_ATTEMPTS', 200 if len(merged_models) < 10000 else 100))
        from urllib.parse import urlparse
        hw_skip_domains = set()

        # 按优先级排序：先探测已有 docType 的模型
        hw_candidates = sorted(
            [m for m in merged_models if m.get('docUrl') and not m.get('minHardware')],
            key=lambda m: (0 if m.get('docType') else 1, m.get('name', ''))
        )

        for m in hw_candidates:
            if hw_attempts >= hw_max_attempts:
                print(f"  已达到最大探测数量限制 ({hw_max_attempts})，跳过剩余模型")
                break

            doc_url = m.get('docUrl', '')
            # 跳过已知 DNS 解析失败的域名
            domain = urlparse(doc_url).netloc
            if domain in hw_skip_domains:
                continue

            hw_attempts += 1
            extracted_hw = _clean_hw_text(_extract_hardware_from_deploy_page(doc_url))
            if extracted_hw:
                m['minHardware'] = extracted_hw
                m['recommendedHardware'] = extracted_hw
                hw_extracted_count += 1
                print(f"  ✓ {m.get('name', '')}: {extracted_hw}")

        print(f"从部署页面提取硬件信息: 成功 {hw_extracted_count} 个（尝试 {hw_attempts} 个）")

    # 与现有已整理数据做保留性合并（不覆盖人工的变体合并/displayName）
    print("\n=== 与现有已整理数据合并（保留手工整理结果） ===")
    merged_models = merge_crawled_with_baseline(merged_models)
    print(f"合并后模型数: {len(merged_models)} 个")

    # 补充/更新 docType（通过爬取页面内容判断）
    print("\n=== 补充文档类型（docType）===")
    doc_type_updated = 0
    doc_type_attempts = 0
    doc_type_max = 200  # 限制探测数量，避免爬虫超时
    for m in merged_models:
        existing_doc_type = m.get('docType', '')
        if existing_doc_type:
            continue
        if doc_type_attempts >= doc_type_max:
            print(f"  已达到最大探测数量限制 ({doc_type_max})，跳过剩余模型")
            break
        doc_url = m.get('docUrl', '')
        if not doc_url:
            continue
        doc_type_attempts += 1
        detected = _detect_doc_type(doc_url)
        if detected:
            m['docType'] = detected
            doc_type_updated += 1
    print(f"文档类型已补充: {doc_type_updated} 个模型（尝试 {doc_type_attempts} 个）")

    # 保存模型清单数据（先备份旧文件，避免异常覆盖）
    models_file = os.path.join(DATA_DIR, 'models.json')
    if os.path.exists(models_file):
        backup_dir = os.path.join(DATA_DIR, 'backups')
        os.makedirs(backup_dir, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        try:
            shutil.copy2(models_file, os.path.join(backup_dir, f'{stamp}_models.json'))
        except OSError as exc:
            print(f"  ⚠ 备份 models.json 失败: {exc}")
    with open(models_file, 'w', encoding='utf-8') as f:
        json.dump(merged_models, f, ensure_ascii=False, indent=2)
    print(f"已保存: {models_file}")

    # 保存轻量版
    lite_models = []
    for m in merged_models:
        lite_models.append({
            'id': m.get('id', ''),
            'name': m.get('name', ''),
            'displayName': m.get('displayName', ''),
            'category': m.get('category', ''),
            'developer': m.get('developer', ''),
            'parameters': m.get('parameters', ''),
            'architecture': m.get('architecture', ''),
            'supportLevel': m.get('supportLevel', ''),
            'framework': m.get('framework', ''),
            'minHardware': m.get('minHardware', ''),
            'recommendedHardware': m.get('recommendedHardware', ''),
            'inferencePerf': m.get('inferencePerf', ''),
            'trainingPerf': m.get('trainingPerf', ''),
            'mindsporeSupport': m.get('mindsporeSupport', ''),
            'cannVersion': m.get('cannVersion', ''),
            'notes': m.get('notes', ''),
            'tags': m.get('tags', []),
            'docUrl': m.get('docUrl', ''),
            'docType': m.get('docType', ''),
            'source': m.get('source', '')
        })

    lite_file = os.path.join(DATA_DIR, 'models-lite.json')
    with open(lite_file, 'w', encoding='utf-8') as f:
        json.dump(lite_models, f, ensure_ascii=False, indent=2)
    print(f"已保存: {lite_file}")

    # 保存训练模型清单数据
    train_models = results.get('mindspeed_mm', []) + results.get('mindspeed_llm', [])
    train_file = os.path.join(DATA_DIR, 'train-models.json')
    with open(train_file, 'w', encoding='utf-8') as f:
        json.dump({
            'models': train_models,
            'crawl_time': crawl_time,
            'total': len(train_models),
            'mm_count': len(results.get('mindspeed_mm', [])),
            'llm_count': len(results.get('mindspeed_llm', []))
        }, f, ensure_ascii=False, indent=2)
    print(f"已保存: {train_file} ({len(train_models)} 个训练模型)")

    # 保存爬取状态
    status = {
        'crawl_time': crawl_time,
        'mode': 'full' if full else 'fast',
        'sources': {k: len(v) for k, v in results.items()},
        'total_models': len(merged_models),
        'total_train_models': len(train_models)
    }

    status_file = os.path.join(DATA_DIR, 'crawl-status.json')
    with open(status_file, 'w', encoding='utf-8') as f:
        json.dump(status, f, ensure_ascii=False, indent=2)
    print(f"已保存: {status_file}")

    print(f"\n=== 爬取完成 ({crawl_time}) ===")
    print(f"模型清单: {len(merged_models)} 个模型")
    print(f"训练模型清单: {len(train_models)} 个模型")

    return status


if __name__ == '__main__':
    full = '--full' in sys.argv or os.environ.get('CRAWLER_FULL') == '1'
    # 解析 --sources 参数：--sources key1,key2 或 --sources key1 --sources key2
    source_keys = None
    if '--sources' in sys.argv:
        idx = sys.argv.index('--sources')
        source_keys = []
        for val in sys.argv[idx + 1:]:
            if val.startswith('-'):
                break
            source_keys.extend(v.strip() for v in val.split(',') if v.strip())
        source_keys = source_keys or None
    elif os.environ.get('CRAWLER_SOURCES'):
        source_keys = [k.strip() for k in os.environ['CRAWLER_SOURCES'].split(',') if k.strip()]
    crawl_all(full=full, source_keys=source_keys)
