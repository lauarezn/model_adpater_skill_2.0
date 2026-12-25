"""
api_global_detail - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
import urllib.request, urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, paginate, _parse_int, _http_get, DATA_DIR

api_global_detail_bp = Blueprint('api_global_detail', __name__)

# ============ 全球AI大模型详情代理（抓取 DataLearner 详情页）============

DATALEARNER_DETAIL_BASE = 'https://www.datalearner.com/ai-models/pretrained-models'
DATALEARNER_ORIGIN = 'https://www.datalearner.com'


def _extract_thinking_modes(full_html):
    """从 DataLearner 完整详情页 HTML 解析该模型实际支持的思考模式细分选项。

    DataLearner 在页面 RSC 数据中通过 "thinkingModes":[...] 声明每个模型支持的
    细分模式（如 GLM-5.3 为 low/high/max），并附 thinkingModeCatalog 作为完整目录。
    这里只取该模型实际支持的 modes，返回 [(modeKey, displayNameZh, isDefault), ...]，
    解析失败时返回空列表（调用方回退到默认细分选项）。
    """
    start_marker = 'thinkingModes\\":['
    end_marker = 'thinkingModeCatalog'
    s = full_html.find(start_marker)
    if s == -1:
        return []
    s += len(start_marker)
    e = full_html.find(end_marker, s)
    if e == -1:
        return []
    raw = full_html[s:e]
    lb = raw.rfind(']')
    if lb == -1:
        return []
    elems = raw[:lb].rstrip().rstrip(',')
    try:
        unescaped = elems.replace('\\"', '"').replace('\\\\', '\\')
        arr = json.loads('[' + unescaped + ']')
        return [(it.get('modeKey'), it.get('displayNameZh'), it.get('isDefault', 0)) for it in arr]
    except Exception:
        return []


@api_global_detail_bp.route('/admin/api/global-models/detail/<model_code>')
def api_global_model_detail_proxy(model_code):
    """代理抓取 DataLearner 对应模型的详情页 HTML 并返回，
    使前端 iframe 能可靠显示"链接跳转后的实际内容"（避免浏览器第三方/跨域限制）。
    """
    # 安全校验 model_code，仅允许字母数字与中划线
    if not re.fullmatch(r'[A-Za-z0-9\-_]+', model_code or ''):
        return jsonify({'error': '无效的模型标识'}), 400

    # 接收测评筛选参数（思考模式 / 思考模式细分 / 工具使用），转发给 DataLearner 使其按对应模式抓取数据
    bm_thinking = (request.args.get('bm_thinking') or '').strip()
    bm_tool = (request.args.get('bm_tool') or '').strip()
    bm_mode = (request.args.get('bm_mode') or '').strip()
    name = (request.args.get('name') or '').strip()

    url = f'{DATALEARNER_DETAIL_BASE}/{model_code}'
    _bm_qs = []
    if bm_thinking:
        _bm_qs.append('bm_thinking=' + urllib.parse.quote(bm_thinking))
    if bm_tool:
        _bm_qs.append('bm_tool=' + urllib.parse.quote(bm_tool))
    if bm_mode:
        _bm_qs.append('bm_mode=' + urllib.parse.quote(bm_mode))
    if _bm_qs:
        url += '?' + '&'.join(_bm_qs)
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    }
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            html = resp.read().decode('utf-8', errors='replace')
    except Exception as e:
        return jsonify({'error': f'抓取详情失败: {str(e)}'}), 502

    # 解析该模型实际支持的思考模式细分选项（须在丢弃 <main> 之前从完整 HTML 提取）
    thinking_modes = _extract_thinking_modes(html)

    # 只保留页面的主要内容（<main> 主体），丢弃导航栏、页脚等外围元素
    main_match = re.search(r'<main[^>]*>(.*?)</main>', html, re.S)
    main_html = main_match.group(1) if main_match else html

    # 提取原页面 head 中的样式表链接，保证主体内容样式正常
    css_links = re.findall(r'<link[^>]+rel=["\']stylesheet["\'][^>]*>', html)
    if not css_links:
        css_links = re.findall(r'<link[^>]+stylesheet[^>]*>', html)
    css_links_abs = [re.sub(r'(href=)(["\'])/([^"\']*)', rf'\1\2{DATALEARNER_ORIGIN}/\3', l) for l in css_links]

    # 将主体内容中的相对资源路径改写为 DataLearner 绝对路径
    main_html = re.sub(r'(src|href)=(["\'])/([^"\']*)', rf'\1=\2{DATALEARNER_ORIGIN}/\3', main_html)

    # 去掉主体内容里的 SEO JSON-LD 脚本（不影响显示）
    main_html = re.sub(r'<script type="application/ld\+json">.*?</script>', '', main_html, flags=re.S)

    # 移除页面级辅助元素：面包屑导航（Breadcrumb）
    main_html = re.sub(r'<nav[^>]*aria-label="Breadcrumb"[^>]*>.*?</nav>', '', main_html, flags=re.S)

    # 删除 DataLearner 官方微信宣传块（含微信二维码）
    wechat_pos = main_html.find('DataLearner 官方微信')
    if wechat_pos != -1:
        sec_start = main_html.rfind('<section', 0, wechat_pos)
        sec_end = main_html.find('</section>', wechat_pos)
        if sec_start != -1 and sec_end != -1:
            main_html = main_html[:sec_start] + main_html[sec_end + len('</section>'):]

    # 需求1：删除 "查看评测深度分析" 和 "与其他模型对比" 两个跳转按钮
    def _remove_btn(h, text):
        while True:
            i = h.find(text)
            if i == -1:
                break
            a_start = h.rfind('<a', 0, i)
            a_end = h.find('</a>', i)
            if a_start == -1 or a_end == -1:
                break
            h = h[:a_start] + h[a_end + len('</a>'):]
        return h
    main_html = _remove_btn(main_html, '查看评测深度分析')
    main_html = _remove_btn(main_html, '与其他模型对比')

    # 删除 "和其他模型对比" 字段及其内容（id=common-comparisons 的整个 section）
    main_html = re.sub(
        r'<section[^>]*id=["\']common-comparisons["\'][^>]*>.*?</section>',
        '',
        main_html,
        count=1,
        flags=re.S
    )

    # 需求3：取消链接按钮组（在线体验/GitHub/Hugging Face/对比）中 "对比" 按钮的跳转链接
    # （保留按钮，移除 href 并改为禁用态，与 GitHub/Hugging Face 的"暂无"按钮样式一致）
    def _disable_compare_btn(m):
        tag = m.group(0)
        # 移除 href 跳转
        tag = re.sub(r'\s+href="[^"]*"', '', tag)
        # 加禁用标识与样式
        tag = re.sub(r'<a\b', '<a aria-disabled="true"', tag)
        tag = re.sub(r'class="([^"]*)"', r'class="\1 cursor-not-allowed opacity-40"', tag, count=1)
        return tag
    main_html = re.sub(
        r'<a[^>]*title="与其他模型进行规格对比"[^>]*>.*?</a>',
        _disable_compare_btn,
        main_html,
        flags=re.S
    )

    # 需求2：将模型详情链接改写为本项目 AI 大模型对应详情页（顶层跳转，而非 DataLearner）
    def _rewrite_model_link(match):
        prefix = match.group(1)
        code = match.group(2)
        suffix = match.group(3)
        # 从链接 title 属性提取模型名（如 title="查看模型详情: GLM-4.7-Flash"）
        title_m = re.search(r'title="[^"]*[:：]\s*([^"]+)"', prefix)
        if title_m:
            name = urllib.parse.quote(title_m.group(1).strip())
            return f'{prefix}href="/model_detail.html?code={code}&name={name}" target="_top"{suffix}'
        return f'{prefix}href="/model_detail.html?code={code}" target="_top"{suffix}'
    main_html = re.sub(
        r'(<a[^>]*?)href="https://www\.datalearner\.com/ai-models/pretrained-models/([a-z0-9\-]+)"([^>]*?)>',
        _rewrite_model_link,
        main_html
    )

    # 需求4：将评测结果中对应基准的跳转链接改写为本项目评测基准详情页
    # （DataLearner 详情页 /benchmarks/<code> -> 本站 benchmark_detail.html?code=<code>）
    main_html = re.sub(
        r'href="https://www\.datalearner\.com/benchmarks/([a-z0-9\-]+)"',
        r'href="/benchmark_detail.html?code=\1"',
        main_html
    )

    # 需求5：修复测评结果筛选按钮（思考模式 / 思考模式细分 / 工具使用）无法跳转的问题。
    # DataLearner 的这些按钮是 React 客户端组件（点击行为由打包 JS 提供），代理抓取丢弃了 JS，
    # 导致按钮成为纯静态 <button>、点击无反应。这里整体重建筛选工具栏，把按钮改写为带
    # 查询参数（bm_thinking / bm_tool / bm_mode）的 <a> 链接，使点击后能按对应模式重新抓取数据。
    def _rewrite_benchmark_toolbar(h, code, name, cur_thinking, cur_tool, cur_mode, thinking_modes):
        t_start = h.find('benchmark-toolbar')
        if t_start == -1:
            return h
        # 工具栏结束边界：优先取数据区（benchmark-category）；无数据时为空状态提示（py-7 文案块）。
        # 注意必须回退到对应 <div ...> 标签的起点，避免截断标签前缀产生残留字符。
        t_end = h.find('benchmark-category', t_start)
        if t_end == -1:
            t_end = h.find('class="py-7', t_start)
        if t_end == -1:
            return h
        div_back = h.rfind('<div', 0, t_end)
        if div_back == -1:
            return h
        # 回退到 toolbar 起始标签对应的 <div> 起点
        div_start = h.rfind('<div', 0, t_start)
        if div_start == -1:
            return h
        t_end = div_back

        def _href(override):
            p = {'code': code}
            if name:
                p['name'] = name
            th = override.get('bm_thinking', cur_thinking)
            tl = override.get('bm_tool', cur_tool)
            md = override.get('bm_mode', cur_mode)
            if th:
                p['bm_thinking'] = th
                # 思考模式细分仅对"思考"模式生效，其余情况下细分不参与
                if th == 'thinking' and md:
                    p['bm_mode'] = md
            if tl:
                p['bm_tool'] = tl
            return '/model_detail.html?' + '&'.join(f'{k}={urllib.parse.quote(str(v))}' for k, v in p.items())

        def _chip(label, active, override):
            cls = 'benchmark-filter-chip' + (' is-active' if active else '')
            aria = 'true' if active else 'false'
            return (f'<a href="{_href(override)}" '
                    f'class="{cls}" aria-pressed="{aria}" role="button">{label}</a>')

        def _group(label, items):
            # items: list of (显示名, 参数名, 参数值或None表示"全部")
            opts = []
            for disp, pname, pval in items:
                cur = {'bm_thinking': cur_thinking, 'bm_tool': cur_tool, 'bm_mode': cur_mode}.get(pname)
                active = (pval is None and not cur) or (pval is not None and cur == pval)
                opts.append(_chip(disp, active, {pname: pval}))
            return (f'<div class="benchmark-mode-filter">'
                    f'<span class="benchmark-filter-label">{label}</span>'
                    f'<div class="benchmark-filter-options">' + ''.join(opts) + '</div></div>')

        thinking_items = [
            ('全部', 'bm_thinking', None),
            ('常规', 'bm_thinking', 'normal'),
            ('思考', 'bm_thinking', 'thinking'),
        ]
        # 思考模式细分选项：优先取该模型实际支持的 modes（thinkingModes），
        # 解析失败时回退到通用档位（低/中/高/最高）
        mode_items = [('全部', 'bm_mode', None)]
        if thinking_modes:
            for _mk, _zh, _is_def in thinking_modes:
                if _mk:
                    mode_items.append((_zh, 'bm_mode', _mk))
        else:
            mode_items.extend([
                ('低', 'bm_mode', 'low'),
                ('中', 'bm_mode', 'medium'),
                ('高', 'bm_mode', 'high'),
                ('最高', 'bm_mode', 'max'),
            ])
        tool_items = [
            ('全部', 'bm_tool', None),
            ('使用工具', 'bm_tool', 'with'),
            ('不使用工具', 'bm_tool', 'without'),
        ]
        toolbar = ('<div class="benchmark-toolbar">'
                   + _group('思考模式', thinking_items)
                   # 与 DataLearner 原站交互一致：思考模式细分仅在选中"思考"模式时显示，
                   # 常规模式及未选择思考模式时不显示
                   + ('' if cur_thinking != 'thinking' else _group('思考模式细分', mode_items))
                   + _group('工具使用', tool_items)
                   + '</div>')
        return h[:div_start] + toolbar + h[t_end:]

    # 上游 DataLearner 页面结构可能改版，精细改写（toolbar 注入、按钮/链接删除）
    # 用 try/except 兜底：任一环节异常时降级为"保留原始 <main> 主体"，避免整页 500。
    try:
        main_html = _rewrite_benchmark_toolbar(
            main_html, model_code, name, bm_thinking, bm_tool, bm_mode, thinking_modes
        )

        # 需求6：删除 API 定价区域中的"了解不同定价模式详解"链接及其外层容器
        # （该链接指向 DataLearner 外部页面，在本站无对应目标，删除以保持页面纯净）
        _pm_key = main_html.find('了解不同定价模式详解')
        if _pm_key != -1:
            # 向前定位包裹该链接的外层 div（flex items-center justify-end，仅含此链接）
            _pm_start = main_html.rfind('<div class="flex items-center justify-end">', 0, _pm_key)
            _pm_a_end = main_html.find('</a>', _pm_key)
            if _pm_start != -1 and _pm_a_end != -1:
                _pm_div_end = main_html.find('</div>', _pm_a_end)
                if _pm_div_end != -1:
                    main_html = main_html[:_pm_start] + main_html[_pm_div_end + len('</div>'):]

        # 需求7：删除"了解数据收集方法"链接（指向 DataLearner 外部页面，本站无对应目标）
        main_html = _remove_btn(main_html, '了解数据收集方法')
    except Exception:
        # 解析失败时保持 main_html 为原始 <main> 主体，仍能正常展示
        pass

    doc = (
        '<!DOCTYPE html><html lang="zh-CN"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
        + ''.join(css_links_abs) +
        '</head><body>' + main_html + '</body></html>'
    )

    resp = Response(doc, content_type='text/html; charset=utf-8')
    # 禁止浏览器缓存代理抓取的详情页，避免切换筛选/刷新后显示旧内容
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp



