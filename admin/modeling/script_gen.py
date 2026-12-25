# -*- coding: utf-8 -*-
"""vLLM 部署脚本生成：复用报价器 LLM 配置 + deployment optimizer skill 提示词。

移植自 solution-agent backend/app_opencode.py 的脚本生成提示词与基准脚本定向修改逻辑，
适配为直连 LLM（OpenAI 兼容协议），不依赖 OpenCode/AtomCode CLI。
"""

import json
import re
from pathlib import Path

from admin.common import DATA_DIR, _http_post_json
from admin.modeling import store

PROMPTS_DIR = Path(__file__).resolve().parent / 'prompts'
SKILL_FILES = {
    '0.23.0': 'vllm-ascend-deployment-optimizer-0.23.md',
    '0.30.0': 'vllm-ascend-deployment-optimizer-0.30.md',
}


def _load_skill(vllm_version):
    ver = '0.30.0' if str(vllm_version) == '0.30.0' else '0.23.0'
    path = PROMPTS_DIR / SKILL_FILES[ver]
    try:
        return path.read_text(encoding='utf-8'), ver
    except Exception:
        return '', ver


def _load_llm_config():
    try:
        data = json.loads((DATA_DIR / 'quote_config.json').read_text(encoding='utf-8'))
    except Exception:
        data = {}
    return data.get('llm', {}) or {}


def _normalize_model_name(name):
    if not name:
        return ''
    return re.sub(r'[\s_\-]+', '', str(name)).lower()


def _quantize_series(quantize):
    q = str(quantize or '').upper()
    if q.startswith('W4A8'):
        return 'W4A8'
    if q.startswith('W8A8'):
        return 'W8A8'
    if q in ('FP16', 'BF16', 'DISABLED'):
        return 'BF16'
    return q


def lookup_base_script(user_config, is_disagg):
    """在实测库中找同模型+同硬件系列+同 PD 模式且有部署脚本的记录作为基准。"""
    if str(user_config.get('vllm_version', '0.23.0')) == '0.30.0':
        return None
    user_model = _normalize_model_name(user_config.get('model'))
    if not user_model:
        return None
    hw = str(user_config.get('hardware', '')).upper()
    if 'A3' in hw:
        hw_series = 'A3'
    elif 'A2' in hw:
        hw_series = 'A2'
    else:
        return None
    pd_mode = user_config.get('pd_mode')
    if pd_mode not in ('PD混部', 'PD分离'):
        pd_mode = 'PD分离' if is_disagg else 'PD混部'
    if is_disagg:
        target_cards = (user_config.get('p_cards') or 0) + (user_config.get('d_cards') or 0)
    else:
        target_cards = user_config.get('num_devices') or 0

    try:
        conn = store.get_perf_connection()
        rows = conn.execute(
            "SELECT id, model_name, hardware, pd_mode, total_cards, scene, output_tps, "
            "deploy_script, data_format, tp, dp, p_tp, d_tp FROM perf_records "
            "WHERE deploy_script IS NOT NULL AND deploy_script != '' "
            "AND length(deploy_script) >= 100 AND deploy_script LIKE '%vllm%' "
            "AND pd_mode = ? AND hardware LIKE ?",
            (pd_mode, f'%{hw_series}%')).fetchall()
        conn.close()
    except Exception:
        return None

    def model_rank(db_name):
        db_n = _normalize_model_name(db_name)
        if not db_n:
            return 0
        if db_n == user_model:
            return 2
        if db_n in user_model or user_model in db_n:
            return 1
        return 0

    matched = [(model_rank(r['model_name']), dict(r)) for r in rows]
    matched = [m for m in matched if m[0] > 0]
    if not matched:
        return None
    best_rank = max(m[0] for m in matched)
    same = [r for rank, r in matched if rank == best_rank]
    if target_cards:
        rec = min(same, key=lambda r: abs((r['total_cards'] or 0) - target_cards))
    else:
        rec = max(same, key=lambda r: (r['output_tps'] or 0))
    rec['hw_series'] = hw_series
    rec['target_cards'] = target_cards
    return rec


def _extract_scripts(text):
    """从模型回复中提取 <DEPLOY_SCRIPT>...</DEPLOY_SCRIPT> 片段。"""
    if not text:
        return ''
    parts = re.findall(r'<DEPLOY_SCRIPT>\s*(.*?)\s*</DEPLOY_SCRIPT>', text, re.S | re.I)
    if parts:
        return '\n\n'.join(p.strip() for p in parts if p.strip())
    # 兜底：无标签时若包含 vllm serve，取整段（去掉可能的 markdown 标注）
    if 'vllm serve' in text or 'vllm' in text.lower():
        cleaned = re.sub(r'^```[a-zA-Z]*\s*$', '', text, flags=re.M).strip()
        return cleaned
    return ''


def _build_plan_text(result, is_disagg, priority):
    """把分析结果转为提示词中的方案描述。"""
    if not result:
        return ''
    if is_disagg:
        rec = result.get('recommended_plans') or {}
        best = (rec.get('best_cost_efficiency')
                or (result.get('best_config') or {}).get('scenario_plan')
                or result.get('best_config') or {})
        prefill = result.get('prefill') or {}
        decode = result.get('decode') or {}
        return (
            '### PD分离选中方案（性价比最优）\n' + json.dumps(best, ensure_ascii=False, indent=2) +
            '\n### Prefill 阶段配置\n' + json.dumps(prefill, ensure_ascii=False, indent=2) +
            '\n### Decode 阶段配置\n' + json.dumps(decode, ensure_ascii=False, indent=2)
        )
    best = result.get('best') or (result.get('best_config') or {}).get('scenario_plan') or result.get('selected_plan') or {}
    return '### PD混部选中方案\n' + json.dumps(best, ensure_ascii=False, indent=2)


def generate_deploy_script(user_config, analysis_result, selected_plan=None):
    """调用 LLM 生成部署脚本，返回 {success, deploy_script, error}。"""
    is_disagg = user_config.get('pd_mode') == 'PD分离'
    vllm_version = user_config.get('vllm_version') or '0.23.0'
    priority = user_config.get('priority') or '高吞吐'
    skill_text, ver = _load_skill(vllm_version)

    if selected_plan:
        if is_disagg:
            merged = dict(analysis_result or {})
            merged['recommended_plans'] = {'best_cost_efficiency': selected_plan}
            cfg = selected_plan.get('config') or {}
            if selected_plan.get('prefill'):
                merged['prefill'] = selected_plan.get('prefill')
            elif cfg:
                merged['prefill'] = {
                    'cards': cfg.get('p_cards'), 'instances': cfg.get('p_instances'),
                    'tp': selected_plan.get('p_tp'), 'dp': selected_plan.get('p_dp'),
                }
            if selected_plan.get('decode'):
                merged['decode'] = selected_plan.get('decode')
            elif cfg:
                merged['decode'] = {
                    'cards': cfg.get('d_cards'), 'instances': cfg.get('d_instances'),
                    'tp': selected_plan.get('d_tp'), 'dp': selected_plan.get('d_dp'),
                    'mtp': selected_plan.get('mtp'),
                }
            analysis_result = merged
        else:
            analysis_result = dict(analysis_result or {})
            analysis_result['best'] = selected_plan

    plan_text = _build_plan_text(analysis_result, is_disagg, priority)
    base_record = lookup_base_script(user_config, is_disagg)

    base_section = ''
    if base_record:
        base_section = (
            '\n## 数据库实测基准脚本（以此为基础做定向修改）\n'
            f"来源：实测记录 id={base_record.get('id')}，模型={base_record.get('model_name')}，"
            f"硬件={base_record.get('hardware')}，PD模式={base_record.get('pd_mode')}，"
            f"总卡数={base_record.get('total_cards')}\n"
            '```bash\n' + (base_record.get('deploy_script') or '') + '\n```\n'
            '修改规则：并行度（tp/dp/pp/ep）按选中方案修改并满足 tp×dp×pp=卡数；'
            'max-model-len 按档位（input+output ≤16384→16384、≤32768→32768、≤65536→65536，超过翻倍）；'
            'max-num-seqs=concurrency；卡号分配与 PD 的 kv transfer 端口按实际卡数调整；'
            '其余参数默认沿用基准，量化不同时增删 --quantization ascend 及关联环境变量。\n'
        )

    pd_rule = ''
    if is_disagg:
        pd_rule = (
            'PD分离必须输出两个独立的 <DEPLOY_SCRIPT> 标签：第一个为 P 节点（kv_producer）脚本，'
            '第二个为 D 节点（kv_consumer）脚本；两套脚本通过 --kv-transfer-config（MooncakeConnector）传 KV，'
            'P/D 的 port、kv_port、engine_id、ASCEND_RT_VISIBLE_DEVICES 不同，'
            'P 节点参数取 Prefill 配置，D 节点参数取 Decode 配置。'
        )
    else:
        pd_rule = 'PD混部输出一个 <DEPLOY_SCRIPT> 标签，包含完整环境变量与 vllm serve 启动命令。'

    prompt = f"""你是昇腾 vLLM 部署脚本生成专家。请严格遵循以下 SKILL.md 指令为 Ascend NPU 生成可执行的 vLLM 部署脚本。

===== SKILL: vllm-ascend-deployment-optimizer {ver} =====
{skill_text}
===== END SKILL =====

## 用户配置
- 模型：{user_config.get('model')}
- 硬件：{user_config.get('hardware')}
- PD模式：{user_config.get('pd_mode')}
- 量化：{user_config.get('quantize')}
- 输入长度：{user_config.get('input_length')}
- 输出长度：{user_config.get('output_length')}
- 优化目标：{priority}
- vLLM 版本：{vllm_version}
- 卡数：{user_config.get('num_devices') or (str(user_config.get('p_cards')) + 'P/' + str(user_config.get('d_cards')) + 'D')}
- TTFT 约束：{user_config.get('ttft_limit')}
- TPOT 约束：{user_config.get('tpot_limit')}
- Prefix Cache：{user_config.get('prefix_cache')}

## 选中的性能方案
{plan_text}
{base_section}
## 输出要求
1. {pd_rule}
2. 脚本参数必须根据选中方案动态计算（并行度、max-num-seqs=concurrency、max-model-len 档位、cudagraph_capture_sizes）。
3. 只输出 <DEPLOY_SCRIPT> 标签包裹的脚本，不要输出额外解释文字，不要写文件。
"""

    llm = _load_llm_config()
    base_url = (llm.get('base_url') or '').rstrip('/')
    api_key = llm.get('api_key') or ''
    model = llm.get('model') or ''
    if not base_url or not model:
        return {'success': False, 'error': 'LLM 未配置：请在报价器页面设置 base_url 和 model'}
    if base_url.endswith('/chat/completions'):
        url = base_url
    elif base_url.endswith('/v1'):
        url = base_url + '/chat/completions'
    else:
        url = base_url + '/v1/chat/completions'
    headers = {'Authorization': 'Bearer ' + api_key} if api_key else {}
    payload = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': '你是资深的昇腾昇腾 vLLM 部署专家，只输出部署脚本。'},
            {'role': 'user', 'content': prompt},
        ],
        'temperature': float(llm.get('temperature', 0.2)),
        'stream': False,
    }
    try:
        body = _http_post_json(url, payload, headers=headers, timeout=900)
    except Exception as e:
        return {'success': False, 'error': f'LLM 调用失败: {e}'}

    content = ((body.get('choices') or [{}])[0].get('message') or {}).get('content') or ''
    script = _extract_scripts(content)
    if not script:
        return {'success': False, 'error': 'LLM 未返回可识别的部署脚本', 'raw': content[:2000]}
    return {'success': True, 'deploy_script': script, 'base_record_id': base_record.get('id') if base_record else None}
