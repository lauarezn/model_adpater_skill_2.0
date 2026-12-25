"""
api_end2end - 从 server.py 拆分的 Flask Blueprint
"""
import io, os, re, json, hashlib, time, threading, zipfile
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR, ADMIN_TOKEN
from admin.api_quote_bp import load_quote_config, load_quote_services, _build_quote_from_codes
from admin.api_performance_bp import _call_llm_json, _call_llm_text, _e2e_metrics
from admin.api_presales_bp import _load_presales_module

api_end2end_bp = Blueprint('api_end2end', __name__)

# ============ 端到端 Agent 流水线 API ============

# 工具层：文档生成引擎
E2E_DOC_GEN = BASE_DIR / 'skills' / 'presales-end2end' / 'doc_generator.py'
E2E_ORCH = BASE_DIR / 'skills' / 'presales-end2end' / 'orchestrator.py'


def _load_e2e_module(rel_module):
    """动态加载端到端模块"""
    import importlib.util
    path = BASE_DIR / 'skills' / 'presales-end2end' / rel_module
    spec = importlib.util.spec_from_file_location('_e2e_mod', str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@api_end2end_bp.route('/admin/api/end2end/analyze-requirement', methods=['POST'])
def api_e2e_analyze_requirement():
    """步骤1：需求接入与自动解析

    输入需求文本，输出结构化需求卡片（行业、服务类型、模型、算力、时间窗口等）。
    """
    data = request.get_json(silent=True) or {}
    requirement = (data.get('requirement') or '').strip()
    if not requirement:
        return jsonify({'error': '请提供客户需求'}), 400
    cfg = load_quote_config()
    if not cfg.get('enabled', True):
        return jsonify({'error': 'LLM 服务已停用，请在报价器页面启用'}), 400
    try:
        orch = _load_e2e_module('orchestrator.py')
        result = orch.analyze_requirement(requirement, _call_llm_json, cfg)
        return jsonify({
            'success': True,
            'card': result['card'],
            'requirements': result.get('requirements'),
            'matching': result.get('matching'),
        })
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': f'需求解析失败: {e}'}), 502


@api_end2end_bp.route('/admin/api/end2end/parse-requirement-file', methods=['POST'])
def api_e2e_parse_requirement_file():
    """步骤1附件接入：解析上传的需求文档/附件，提取纯文本。

    支持多文件（最多 5 个）：txt/md/csv/json/log、docx、pdf、xlsx、pptx。
    返回提取文本，前端拼接到客户需求输入框，再走自动解析。
    """
    files = request.files.getlist('files')
    if not files:
        single = request.files.get('file')
        files = [single] if single else []
    if not files:
        return jsonify({'error': '请上传需求文档或附件'}), 400
    if len(files) > 5:
        return jsonify({'error': '一次最多上传 5 个文件'}), 400

    try:
        parser = _load_e2e_module('attachment_parser.py')
    except Exception as e:
        return jsonify({'error': f'附件解析模块加载失败: {e}'}), 502

    results, errors = [], []
    total_chars = 0
    max_total_chars = 24000
    for f in files:
        name = os.path.basename(f.filename or '')
        if not name:
            continue
        try:
            data = f.read()
            info = parser.extract_text_from_bytes(name, data)
            remaining = max_total_chars - total_chars
            text = info['text']
            if remaining <= 0:
                errors.append({'filename': name, 'error': '累计提取文本已达上限，已跳过该文件'})
                continue
            if len(text) > remaining:
                text = text[:remaining] + '\n...（总长度已达上限，已截断）'
            total_chars += len(text)
            results.append({'filename': name, 'ext': info['ext'],
                            'chars': len(text), 'text': text})
        except Exception as e:
            errors.append({'filename': name or '未命名文件', 'error': str(e)})

    if not results:
        return jsonify({'error': errors[0]['error'] if errors else '未解析到有效内容',
                        'errors': errors}), 400

    combined = '\n\n'.join(f'【附件：{r["filename"]}】\n{r["text"]}' for r in results)
    return jsonify({
        'success': True,
        'text': combined,
        'files': [{'filename': r['filename'], 'ext': r['ext'], 'chars': r['chars']}
                  for r in results],
        'errors': errors,
    })


def _e2e_compare_appendix(selected_ids=None, report=None):
    """构建「硬件对比结论与数据来源」附录，供建议书/PPT/作战包引用。

    只列可核对的事实：对比机型、数据来源文件、更新/生成时间、口径（实测/标称）。
    不评分、不做主观综合推荐。
    """
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    lines = [
        '## 附录：硬件对比结论与数据来源',
        '',
        f'- 数据生成时间：{now}',
    ]
    # 数据来源文件与更新时间
    for key, label in (
        ('global-hardware.json', '全球硬件参数库'),
        ('performance.json', '设备实测性能库'),
        ('device-alias.json', '设备别名映射表'),
    ):
        p = DATA_DIR / key
        try:
            mtime = datetime.fromtimestamp(p.stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S')
            lines.append(f'- 数据来源：{label}（{key}，文件更新时间 {mtime}）')
        except OSError:
            lines.append(f'- 数据来源：{label}（{key}，文件缺失）')
    # 对比机型（来自 report 或显式传入的机型 id）
    gh_names = []
    if selected_ids:
        try:
            gh = load_json_cached(DATA_DIR / 'global-hardware.json') or []
            by_id = {str(h.get('id')): h for h in gh}
            for cid in selected_ids:
                h = by_id.get(cid)
                if h:
                    gh_names.append(str(h.get('name') or cid))
        except Exception:
            pass
    if not gh_names and report:
        step3 = (report or {}).get('step3') or {}
        for hw in step3.get('hardware_candidates', []) or step3.get('recommendations', []) or []:
            name = hw.get('name') or hw.get('device') or hw.get('product')
            if name:
                gh_names.append(str(name))
    gh_names = list(dict.fromkeys([n for n in gh_names if n]))[:6]
    if gh_names:
        lines.append(f'- 对比机型：{"、".join(gh_names)}')
    lines += [
        '- 口径说明：实测数据来自 performance.json（标称/实测分别标注，不评综合分）；',
        '  全球硬件参数来自 global-hardware.json；功耗保持原始单位（单卡 W / 整机 KW，不换算）；',
        '  FP16/BF16/FP8/FP4/INT8 分别展示不合并；GB/s 与 Gbps 分层不互转。',
        '- 结论可核对：以上数字均可回溯到对应数据文件，仅供参考，请以厂商官方最新公告为准。',
        '',
    ]
    return '\n'.join(lines)


@api_end2end_bp.route('/admin/api/end2end/generate-proposal', methods=['POST'])
def api_e2e_generate_proposal():
    """步骤2：自动生成技术建议书

    输入：客户需求 + 可选的需求卡片 + 可选的三级推荐报告
    输出：markdown 正文 + Word 文档下载
    """
    data = request.get_json(silent=True) or {}
    requirement = (data.get('requirement') or '').strip()
    if not requirement:
        return jsonify({'error': '请提供客户需求'}), 400
    card = data.get('card')
    report = data.get('report')
    compare_ids = data.get('compare_ids') or data.get('device_ids')
    cfg = load_quote_config()
    if not cfg.get('enabled', True):
        return jsonify({'error': 'LLM 服务已停用'}), 400
    try:
        orch = _load_e2e_module('orchestrator.py')
        proposal_md = orch.generate_proposal_text(requirement, card, report, _call_llm_text, cfg,
                                                 base_dir=str(BASE_DIR))
        # 嵌入「硬件对比结论与数据来源」附录（建议书正文 + PPT 共用，保证结论可核对）
        proposal_md = proposal_md.rstrip() + '\n\n' + _e2e_compare_appendix(compare_ids, report)
        # 生成 Word 文档
        doc_gen = _load_e2e_module('doc_generator.py')
        meta = {
            'customer': (card or {}).get('industry', '') or '客户',
            'project_name': '昇腾AI大模型使能服务',
            'doc_no': f'TECH-{datetime.now().strftime("%Y%m%d%H%M%S")}',
            'date': datetime.now().strftime('%Y年%m月%d日'),
            'version': 'V1.0',
        }
        doc_path = str(DATA_DIR / f'proposal_{datetime.now().strftime("%Y%m%d%H%M%S")}.docx')
        doc_gen.generate_technical_proposal(proposal_md, meta, doc_path)
        return jsonify({
            'success': True,
            'proposal_md': proposal_md,
            'docx_path': f'/admin/api/end2end/download/{os.path.basename(doc_path)}',
            'meta': meta,
        })
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': f'生成建议书失败: {e}'}), 502


@api_end2end_bp.route('/admin/api/end2end/generate-service-proposal', methods=['POST'])
def api_e2e_generate_service_proposal():
    """步骤3a：自动生成服务建议书（Word）

    输入：客户需求
    输出：服务方案 markdown + 报价明细 + Word 文档
    """
    data = request.get_json(silent=True) or {}
    requirement = (data.get('requirement') or '').strip()
    if not requirement:
        return jsonify({'error': '请提供客户需求'}), 400
    cfg = load_quote_config()
    if not cfg.get('enabled', True):
        return jsonify({'error': 'LLM 服务已停用'}), 400
    try:
        orch = _load_e2e_module('orchestrator.py')
        quote_result = orch.generate_quote_result(
            requirement, _call_llm_json,
            _build_quote_from_codes, load_quote_services, cfg,
            call_llm_text_fn=_call_llm_text, base_dir=str(BASE_DIR)
        )
        # 生成 Word
        doc_gen = _load_e2e_module('doc_generator.py')
        meta = {
            'customer': data.get('customer', '客户'),
            'project_name': '昇腾AI使能服务',
            'doc_no': f'SVC-{datetime.now().strftime("%Y%m%d%H%M%S")}',
            'date': datetime.now().strftime('%Y年%m月%d日'),
            'version': 'V1.0',
        }
        doc_path = str(DATA_DIR / f'service_proposal_{datetime.now().strftime("%Y%m%d%H%M%S")}.docx')
        doc_gen.generate_service_proposal(
            quote_result['plan'], quote_result['items'],
            quote_result['total_days'], quote_result['total_amount'],
            quote_result['price_per_day'], meta, doc_path
        )
        return jsonify({
            'success': True,
            'plan': quote_result['plan'],
            'summary': quote_result['summary'],
            'items': quote_result['items'],
            'total_days': quote_result['total_days'],
            'total_amount': quote_result['total_amount'],
            'total_amount_cn': quote_result['total_amount_cn'],
            'docx_path': f'/admin/api/end2end/download/{os.path.basename(doc_path)}',
        })
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': f'生成服务建议书失败: {e}'}), 502


@api_end2end_bp.route('/admin/api/end2end/generate-quote-excel', methods=['POST'])
def api_e2e_generate_quote_excel():
    """步骤3b：自动生成报价单 Excel

    输入：客户需求 或 直接传入报价 items
    输出：Excel 报价单下载
    """
    data = request.get_json(silent=True) or {}
    requirement = (data.get('requirement') or '').strip()
    cfg = load_quote_config()
    if not cfg.get('enabled', True):
        return jsonify({'error': 'LLM 服务已停用'}), 400
    try:
        # 如果直接传入了 items 则直接使用，否则调用 LLM 生成
        items = data.get('items')
        total_days = data.get('total_days')
        total_amount = data.get('total_amount')

        if not items and requirement:
            orch = _load_e2e_module('orchestrator.py')
            quote_result = orch.generate_quote_result(
                requirement, _call_llm_json,
                _build_quote_from_codes, load_quote_services, cfg,
                call_llm_text_fn=_call_llm_text, base_dir=str(BASE_DIR)
            )
            items = quote_result['items']
            total_days = quote_result['total_days']
            total_amount = quote_result['total_amount']

        if not items:
            return jsonify({'error': '无法生成报价：缺少需求信息或服务项'}), 400

        price_per_day = data.get('price_per_day') or cfg.get('price_per_day', 6000)
        customer = data.get('customer', '客户')

        doc_gen = _load_e2e_module('doc_generator.py')
        xlsx_path = str(DATA_DIR / f'quote_{datetime.now().strftime("%Y%m%d%H%M%S")}.xlsx')
        doc_gen.generate_quote_excel(items, total_days, total_amount, price_per_day, customer, xlsx_path)

        return jsonify({
            'success': True,
            'items': items,
            'total_days': total_days,
            'total_amount': total_amount,
            'xlsx_path': f'/admin/api/end2end/download/{os.path.basename(xlsx_path)}',
        })
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': f'生成报价单失败: {e}'}), 502


@api_end2end_bp.route('/admin/api/end2end/generate-ppt', methods=['POST'])
def api_e2e_generate_ppt():
    """步骤2b：把技术建议书转成方案汇报 PPT

    输入：proposal_md（优先）或 requirement + 可选 card/report
    输出：pptx 下载地址
    """
    data = request.get_json(silent=True) or {}
    proposal_md = (data.get('proposal_md') or '').strip()
    requirement = (data.get('requirement') or '').strip()
    meta = data.get('meta') or {}

    if not proposal_md and not requirement:
        return jsonify({'error': '请提供 proposal_md 或客户需求'}), 400

    try:
        if not proposal_md:
            cfg = load_quote_config()
            if not cfg.get('enabled', True):
                return jsonify({'error': 'LLM 服务已停用'}), 400
            orch = _load_e2e_module('orchestrator.py')
            proposal_md = orch.generate_proposal_text(
                requirement, data.get('card'), data.get('report'), _call_llm_text, cfg,
                base_dir=str(BASE_DIR)
            )

        doc_gen = _load_e2e_module('doc_generator.py')
        meta = {
            'customer': meta.get('customer') or '客户',
            'project_name': meta.get('project_name') or '昇腾AI大模型使能服务',
            'date': meta.get('date') or datetime.now().strftime('%Y年%m月%d日'),
        }
        ts = datetime.now().strftime('%Y%m%d%H%M%S')
        pptx_path = str(DATA_DIR / f'proposal_{ts}.pptx')
        html_path = str(DATA_DIR / f'proposal_{ts}.html')
        doc_gen.generate_proposal_ppt(proposal_md, meta, pptx_path, html_output_path=html_path)

        return jsonify({
            'success': True,
            'pptx_path': f'/admin/api/end2end/download/{os.path.basename(pptx_path)}',
            'html_path': f'/admin/api/end2end/download/{os.path.basename(html_path)}',
            'slides': len(doc_gen._parse_md_sections(proposal_md)) + 3,
            'meta': meta,
        })
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': f'生成 PPT 失败: {e}'}), 502


@api_end2end_bp.route('/admin/api/end2end/generate-battlepack', methods=['POST'])
def api_e2e_generate_battlepack():
    """步骤4：作战包自动打包

    根据需求卡片和服务编码，自动匹配作战包资产并打包为 tar.gz
    """
    data = request.get_json(silent=True) or {}
    card = data.get('card', {})
    service_codes = data.get('service_codes', [])
    requirement = (data.get('requirement') or '').strip()
    compare_ids = data.get('compare_ids') or data.get('device_ids')

    # 如果没有提供 card，但有 requirement，先通过 LLM 解析
    if not card and requirement:
        cfg = load_quote_config()
        if cfg.get('enabled', True):
            try:
                orch = _load_e2e_module('orchestrator.py')
                result = orch.analyze_requirement(requirement, _call_llm_json, cfg)
                card = result['card']
                # 同时生成报价来获取 service_codes
                if not service_codes:
                    quote_result = orch.generate_quote_result(
                        requirement, _call_llm_json,
                        _build_quote_from_codes, load_quote_services, cfg,
                        call_llm_text_fn=_call_llm_text, base_dir=str(BASE_DIR)
                    )
                    service_codes = [it['code'] for it in quote_result.get('items', [])]
            except Exception:
                pass

    try:
        orch = _load_e2e_module('orchestrator.py')
        matched = orch.match_battlepack_items(card, service_codes, str(BASE_DIR))

        # 打包
        doc_gen = _load_e2e_module('doc_generator.py')
        selected_ids = [it['id'] for it in matched]
        bp_path = str(DATA_DIR / f'battlepack_{datetime.now().strftime("%Y%m%d%H%M%S")}.tar.gz')
        doc_gen.generate_battlepack(selected_ids, str(BASE_DIR), bp_path,
                                    extra_md=_e2e_compare_appendix(compare_ids))

        return jsonify({
            'success': True,
            'matched_count': len(matched),
            'matched_items': matched[:30],  # 返回前30项
            'battlepack_path': f'/admin/api/end2end/download/{os.path.basename(bp_path)}',
        })
    except Exception as e:
        return jsonify({'error': f'作战包打包失败: {e}'}), 502


E2E_HISTORY_FILE = DATA_DIR / 'run_history.json'


def _metrics_delta(before, after):
    """两次快照相减，得到本次请求的 LLM 调用量与时延。"""
    steps = {}
    for k, v in (after.get('steps') or {}).items():
        prev = (before.get('steps') or {}).get(k) or {'count': 0, 'seconds': 0.0}
        steps[k] = {'count': v['count'] - prev['count'],
                    'seconds': round(v['seconds'] - prev['seconds'], 3)}
    return {
        'llm_calls': after['llm_calls'] - before['llm_calls'],
        'llm_errors': after['llm_errors'] - before['llm_errors'],
        'prompt_tokens': after['prompt_tokens'] - before['prompt_tokens'],
        'completion_tokens': after['completion_tokens'] - before['completion_tokens'],
        'llm_seconds': round(after['llm_seconds'] - before['llm_seconds'], 3),
        'steps': steps,
    }


def _append_run_history(record, limit=200):
    """追加一条运行记录，仅保留最近 limit 条。"""
    history = load_json(E2E_HISTORY_FILE)
    if not isinstance(history, list):
        history = []
    history.append(record)
    save_json(E2E_HISTORY_FILE, history[-limit:])


@api_end2end_bp.route('/admin/api/end2end/run', methods=['POST'])
def api_e2e_run():
    """一键端到端执行（步骤1→4 全流程）

    输入：客户需求文本 + 可选参数
    输出：包含4个步骤完整结果的 JSON
    """
    data = request.get_json(silent=True) or {}
    requirement = (data.get('requirement') or '').strip()
    if not requirement:
        return jsonify({'error': '请提供客户需求'}), 400

    cfg = load_quote_config()
    if not cfg.get('enabled', True):
        return jsonify({'error': 'LLM 服务已停用，请在报价器页面启用'}), 400

    started_at = time.time()
    metrics_before = _e2e_metrics().snapshot()

    def _finalize(result, transport):
        """补充指标、写运行历史并返回响应。"""
        metrics = _metrics_delta(metrics_before, _e2e_metrics().snapshot())
        if transport == 'mcp' and metrics['llm_calls'] == 0:
            # LLM 在 MCP 子进程里执行，父进程拿不到 token 用量；明确标注而不是显示 0
            metrics['note'] = 'mcp 模式下 LLM 运行于子进程，token 用量未回传，步骤耗时仍可用'
        result['metrics'] = metrics
        card = (result.get('step1') or {}).get('card') or {}
        try:
            _append_run_history({
                'at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'transport': transport,
                'customer': data.get('customer', '客户'),
                'requirement': requirement[:200],
                'industry': card.get('industry'),
                'model_name': card.get('model_name'),
                'duration_seconds': round(time.time() - started_at, 1),
                'total_days': (result.get('step3') or {}).get('total_days'),
                'total_amount': (result.get('step3') or {}).get('total_amount'),
                'battlepack_count': (result.get('step4') or {}).get('battlepack_count'),
                'proposal_docx': (result.get('step2') or {}).get('docx_path'),
                'proposal_pptx': (result.get('step2') or {}).get('pptx_path'),
                'quote_xlsx': (result.get('step3') or {}).get('xlsx_path'),
                'battlepack': (result.get('step4') or {}).get('battlepack_path'),
                'metrics': metrics,
            })
        except Exception:
            pass
        return jsonify({'success': True, 'result': result,
                        'transport': transport, 'metrics': metrics})

    try:
        orch = _load_e2e_module('orchestrator.py')

        # MCP 编排模式：编排层只通过 MCP 协议调用 4 个独立 Server
        if (data.get('transport') or 'direct').lower() == 'mcp':
            result = orch.run_end2end_mcp(requirement, data.get('customer', '客户'),
                                          str(BASE_DIR))
            for step in ('step2', 'step3', 'step4'):
                for key, val in list((result.get(step) or {}).items()):
                    if key.endswith('_path') and isinstance(val, str) \
                            and val.startswith(str(DATA_DIR)):
                        result[step][key] = (
                            f'/admin/api/end2end/download/{os.path.basename(val)}')
            return _finalize(result, 'mcp')

        # 包装 presales 调用函数
        def _call_presales(card):
            """调用三级推荐引擎"""
            try:
                rec = _load_presales_module()
                scene = '智能问答'
                if card.get('service_types'):
                    scene_map = {
                        'POC验证': '智能问答', '部署实施': '推理', '模型迁移': '推理',
                        '性能调优': '推理', '知识库搭建': '中文档 RAG',
                    }
                    scene = scene_map.get(card['service_types'][0], scene)
                args = rec.argparse.Namespace(
                    repo=str(BASE_DIR), scene=scene, precision='fp16',
                    qps=30, in_len=None, out_len=None,
                    require_open=False, top=5, adapt_only=False, out=None)
                data_loader = rec.Data(str(BASE_DIR))
                data_loader.load()
                return rec.build_report(data_loader, args)
            except Exception:
                return None

        result = orch.run_end2end(
            requirement, _call_llm_json, _call_presales,
            _build_quote_from_codes, load_quote_services, load_quote_config,
            str(BASE_DIR), call_llm_text_fn=_call_llm_text
        )

        # 生成 Word 文档和 Excel
        doc_gen = _load_e2e_module('doc_generator.py')
        ts = datetime.now().strftime('%Y%m%d%H%M%S')

        # 技术建议书 Word
        if result['step2'].get('proposal_md'):
            meta = {
                'customer': (result['step1']['card'] or {}).get('industry', '') or '客户',
                'project_name': '昇腾AI大模型使能服务',
                'doc_no': f'TECH-{ts}',
                'date': datetime.now().strftime('%Y年%m月%d日'),
                'version': 'V1.0',
            }
            proposal_path = str(DATA_DIR / f'proposal_{ts}.docx')
            try:
                doc_gen.generate_technical_proposal(result['step2']['proposal_md'], meta, proposal_path)
                result['step2']['docx_path'] = f'/admin/api/end2end/download/{os.path.basename(proposal_path)}'
            except Exception:
                pass

            # 方案汇报 PPT（AICO-PPT 华为红 HTML 演示稿 + PPTX）
            pptx_path = str(DATA_DIR / f'proposal_{ts}.pptx')
            html_path = str(DATA_DIR / f'proposal_{ts}.html')
            try:
                doc_gen.generate_proposal_ppt(result['step2']['proposal_md'], meta, pptx_path,
                                              html_output_path=html_path)
                result['step2']['pptx_path'] = f'/admin/api/end2end/download/{os.path.basename(pptx_path)}'
                result['step2']['html_path'] = f'/admin/api/end2end/download/{os.path.basename(html_path)}'
            except Exception:
                pass

        # 服务建议书 Word
        if result['step3'].get('plan_md') and result['step3'].get('quote_items'):
            svc_meta = {
                'customer': data.get('customer', '客户'),
                'project_name': '昇腾AI使能服务',
                'doc_no': f'SVC-{ts}',
                'date': datetime.now().strftime('%Y年%m月%d日'),
                'version': 'V1.0',
            }
            svc_path = str(DATA_DIR / f'service_proposal_{ts}.docx')
            try:
                doc_gen.generate_service_proposal(
                    result['step3']['plan_md'], result['step3']['quote_items'],
                    result['step3']['total_days'], result['step3']['total_amount'],
                    result['step3']['price_per_day'], svc_meta, svc_path
                )
                result['step3']['docx_path'] = f'/admin/api/end2end/download/{os.path.basename(svc_path)}'
            except Exception:
                pass

            # 报价单 Excel
            xlsx_path = str(DATA_DIR / f'quote_{ts}.xlsx')
            try:
                doc_gen.generate_quote_excel(
                    result['step3']['quote_items'], result['step3']['total_days'],
                    result['step3']['total_amount'], result['step3']['price_per_day'],
                    data.get('customer', '客户'), xlsx_path
                )
                result['step3']['xlsx_path'] = f'/admin/api/end2end/download/{os.path.basename(xlsx_path)}'
            except Exception:
                pass

        # 作战包打包
        if result['step4'].get('battlepack_items'):
            bp_path = str(DATA_DIR / f'battlepack_{ts}.tar.gz')
            try:
                doc_gen.generate_battlepack(
                    [it['id'] for it in result['step4']['battlepack_items']],
                    str(BASE_DIR), bp_path
                )
                result['step4']['battlepack_path'] = f'/admin/api/end2end/download/{os.path.basename(bp_path)}'
            except Exception:
                pass

        return _finalize(result, 'direct')

    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'error': f'端到端流程执行失败: {e}'}), 502


@api_end2end_bp.route('/admin/api/end2end/history')
def api_e2e_history():
    """最近的端到端运行记录（含耗时、token 用量、交付物路径）。"""
    try:
        limit = min(max(int(request.args.get('limit', 20)), 1), 100)
    except ValueError:
        limit = 20
    history = load_json(E2E_HISTORY_FILE)
    if not isinstance(history, list):
        history = []
    return jsonify({'history': list(reversed(history[-limit:]))})


@api_end2end_bp.route('/admin/api/end2end/download-all', methods=['POST'])
def api_e2e_download_all():
    """把一次运行产出的多个交付物打成 zip 下载。"""
    data = request.get_json(silent=True) or {}
    files = data.get('files') or []
    if not isinstance(files, list) or not files:
        return jsonify({'error': '请提供要打包的文件列表'}), 400
    allowed_ext = {'.docx', '.pptx', '.xlsx', '.xls', '.tar.gz', '.gz', '.zip',
                   '.pdf', '.txt', '.md', '.html'}
    buf = io.BytesIO()
    added = 0
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for item in files:
            name = os.path.basename(str(item))
            path = (DATA_DIR / name).resolve()
            try:
                path.relative_to(DATA_DIR.resolve())
            except ValueError:
                continue
            if not path.is_file():
                continue
            ext = ''.join(path.suffixes) if name.endswith('.tar.gz') else path.suffix
            if ext not in allowed_ext:
                continue
            zf.write(path, arcname=name)
            added += 1
    if not added:
        return jsonify({'error': '没有可打包的文件（可能已过期）'}), 404
    buf.seek(0)
    return send_file(buf, mimetype='application/zip', as_attachment=True,
                     download_name=f'presales_{datetime.now().strftime("%Y%m%d%H%M%S")}.zip')


@api_end2end_bp.route('/admin/api/end2end/download/<filename>')
def api_e2e_download(filename):
    """下载端到端生成的文档（Word/Excel/tar.gz）"""
    filepath = DATA_DIR / filename
    if not filepath.exists() or not filepath.is_file():
        return jsonify({'error': '文件不存在或已过期'}), 404
    # 安全校验：仅允许 data/ 目录内、白名单扩展名的文件
    allowed_ext = {'.docx', '.pptx', '.xlsx', '.xls', '.tar.gz', '.gz', '.zip', '.pdf', '.txt', '.md', '.html'}
    ext = ''.join(filepath.suffixes) if filename.endswith('.tar.gz') else filepath.suffix
    if ext not in allowed_ext:
        return jsonify({'error': '不允许的文件类型'}), 403
    # 确保不越界到 data/ 之外
    try:
        filepath.relative_to(DATA_DIR)
    except ValueError:
        return jsonify({'error': '路径越界'}), 403
    return send_from_directory(str(DATA_DIR), filename, as_attachment=True)



