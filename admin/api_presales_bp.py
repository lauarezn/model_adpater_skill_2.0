"""
api_presales - 从 server.py 拆分的 Flask Blueprint
"""
import os, re, json, hashlib, time, threading
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

from flask import Blueprint, jsonify, request, Response, stream_with_context, send_from_directory, send_file

from admin.common import load_json_cached, load_json, save_json, paginate, _parse_int, _http_get, _http_post_json, DATA_DIR, BASE_DIR
from admin.api_quote_bp import load_quote_config
from admin.api_performance_bp import _call_llm_json

api_presales_bp = Blueprint('api_presales', __name__)

# ============ 售前三级推荐（编排 Skill 服务端封装）============
def _load_presales_module():
    """动态加载编排 Skill 的 recommend.py（避免顶层 import 与路径耦合）。"""
    import importlib.util
    path = BASE_DIR / 'skills' / 'ascend-presales-recommend' / 'recommend.py'
    spec = importlib.util.spec_from_file_location('presales_recommend', str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# 售前选型可识别的场景/精度枚举（与 skills/ascend-presales-recommend/recommend.py 保持一致，
# 优先从模块动态读取，避免两处硬编码漂移）
_PRESALES_SCENES = [
    '智能问答', '内容生成', '代码辅助', '文档处理', '知识抽取', '翻译', '多模态', '语音', '推理',
    '多轮客服', '行业助手', 'Code Agent 短链', 'Code Agent 中链', '全仓库',
    '中文档 RAG', '全文档 QA', '整本书 QA',
]
_PRESALES_PRECISIONS = ['fp16', 'int8', 'int4', '极高', '较高', '一般']


def _norm_scene(text):
    """把 LLM 提取的场景归一到已知枚举；无法匹配返回 None。"""
    text = re.sub(r'[\s\-_.()（）]+', '', str(text or '').lower())
    if not text:
        return None
    for sc in _PRESALES_SCENES:
        if text == re.sub(r'[\s\-_.()（）]+', '', sc.lower()):
            return sc
    # 模糊包含匹配：长枚举优先，避免短词误吞
    best, best_len = None, 0
    for sc in _PRESALES_SCENES:
        ns = re.sub(r'[\s\-_.()（）]+', '', sc.lower())
        if ns and (ns in text or text in ns) and len(ns) > best_len:
            best, best_len = sc, len(ns)
    return best


@api_presales_bp.route('/api/presales-extract', methods=['POST'])
def api_presales_extract():
    """用 LLM 从大段自然语言需求中提取售前选型关键参数。

    输入：{"requirement": "客户大段需求描述"}
    输出：{success, params:{scene,precision,qps,in_len,out_len,top,require_open},
          missing:[未提取到的字段], summary:需求要点摘要}
    参数做归一化与数值校验；in_len/out_len 缺省时按场景预设套用（与推荐引擎一致）。
    """
    data = request.get_json(silent=True) or {}
    requirement = (data.get('requirement') or '').strip()
    if not requirement:
        return jsonify({'error': '请提供需求描述'}), 400

    cfg = load_quote_config()
    if not cfg.get('enabled', True):
        return jsonify({'error': 'LLM 服务已停用，请在报价器页面启用'}), 400

    scene_enum = ' / '.join(_PRESALES_SCENES)
    prec_enum = ' / '.join(_PRESALES_PRECISIONS)
    system_prompt = (
        '你是昇腾售前选型的需求解析助手。请从用户的大段业务需求描述中，提取售前选型所需的关键参数，'
        '只输出一个 JSON 对象，不要输出其他文字。字段如下（无法确定的字段返回 null 或省略）：\n'
        '{\n'
        '  "scene": 业务场景，只能取以下枚举之一：' + scene_enum + '，\n'
        '  "precision": 精度档位，只能取：' + prec_enum + '（缺省倾向 fp16），\n'
        '  "qps": 并发/峰值每秒请求数(数值)，\n'
        '  "in_len": 平均输入长度(tokens, 整数)，\n'
        '  "out_len": 平均输出长度(tokens, 整数)，\n'
        '  "top": 期望的候选模型数量(整数)，\n'
        '  "require_open": 是否要求开源/可私有化(布尔，true/false)，\n'
        '  "summary": 一句话概括核心需求要点(字符串)\n'
        '}\n'
        '判断依据：场景看业务类型；in_len/out_len 看输入输出规模或是否长文本/代码/文档；'
        'qps 看并发/吞吐要求；require_open 看是否提到私有化、开源、信创、数据不出域。'
    )
    try:
        obj = _call_llm_json(system_prompt, '客户需求：\n' + requirement, cfg)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': f'调用大模型失败: {e}'}), 502
    if not isinstance(obj, dict):
        return jsonify({'error': 'LLM 返回格式异常'}), 502

    def _num(v):
        try:
            f = float(v)
            return f if f > 0 else None
        except (TypeError, ValueError):
            return None

    scene = _norm_scene(obj.get('scene'))
    precision = obj.get('precision')
    if precision not in _PRESALES_PRECISIONS:
        precision = 'fp16'
    qps = _num(obj.get('qps'))
    top_raw = _num(obj.get('top'))
    top = int(top_raw) if top_raw else None
    if top is not None:
        top = max(1, min(20, top))

    # in_len/out_len：显式给出则用，否则按场景预设(与推荐引擎 SCENE_PRESETS 一致)
    in_len = _num(obj.get('in_len'))
    out_len = _num(obj.get('out_len'))
    if scene:
        try:
            rec = _load_presales_module()
            preset = getattr(rec, 'SCENE_PRESETS', {}).get(scene, {})
            if in_len is None:
                in_len = preset.get('in_len')
            if out_len is None:
                out_len = preset.get('out_len')
        except Exception:  # noqa: BLE001
            pass
    if in_len is not None:
        in_len = int(in_len)
    if out_len is not None:
        out_len = int(out_len)

    params = {
        'scene': scene, 'precision': precision, 'qps': qps,
        'in_len': in_len, 'out_len': out_len,
        'top': top, 'require_open': bool(obj.get('require_open')),
        'summary': obj.get('summary') or '',
    }
    missing = [k for k, v in params.items() if k != 'summary' and v in (None, '')]
    return jsonify({'success': True, 'params': params, 'missing': missing})


@api_presales_bp.route('/api/presales-recommend', methods=['GET', 'POST'])
def api_presales_recommend():
    """售前三级推荐：①全球大模型推荐 → ②昇腾适配筛选 → ③硬件推荐+TCO。

    参数（GET query 或 POST JSON，均可）：
      scene        业务场景(智能问答/内容生成/代码辅助/文档处理/知识抽取/翻译/多模态/语音/推理)
      precision    精度档位(fp16/int8/int4/极高/较高/一般)
      qps          并发 QPS
      in_len       平均输入长度(tokens)
      out_len      平均输出长度(tokens)
      require_open 仅推荐开源/可私有化模型(1/true)
      top          候选模型数量
      adapt_only   只跑①②不做硬件估算(1/true)
    """
    src = request.get_json(silent=True) or {}
    def gv(k, default=None):
        v = request.args.get(k)
        if v is None and k in src:
            v = src[k]
        return v

    scene = gv('scene') or '智能问答'
    precision = gv('precision') or 'fp16'
    qps = float(gv('qps') or 30)
    # in_len/out_len 缺省传 None，交由 skill 按场景预设(SCENE_PRESETS)套用
    def _int_opt(k):
        v = gv(k)
        return int(v) if v not in (None, '') else None
    in_len = _int_opt('in_len')
    out_len = _int_opt('out_len')
    top = int(gv('top') or 5)
    def truthy(v):
        return str(v).lower() in ('1', 'true', 'yes', 'on')
    require_open = truthy(gv('require_open', ''))
    adapt_only = truthy(gv('adapt_only', ''))

    try:
        rec = _load_presales_module()
        args = rec.argparse.Namespace(
            repo=str(BASE_DIR), scene=scene, precision=precision, qps=qps,
            in_len=in_len, out_len=out_len, require_open=require_open,
            top=top, adapt_only=adapt_only, out=None)
        data = rec.Data(str(BASE_DIR))
        data.load()
        report = rec.build_report(data, args)
        if adapt_only:
            report.pop('step3', None)
        # params 反映套用场景预设后的实际值（report.meta 是 build_report 解析后的最终值）
        meta = report.get('meta', {})
        return jsonify({'success': True, 'params': {
            'scene': scene, 'precision': precision, 'qps': qps,
            'in_len': meta.get('in_len', in_len), 'out_len': meta.get('out_len', out_len),
            'require_open': require_open, 'top': top, 'adapt_only': adapt_only,
        }, 'report': report})
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500



