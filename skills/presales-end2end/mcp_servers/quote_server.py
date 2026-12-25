"""MCP Server 3/4：报价编制 Agent。

工具：
  - generate_quote       —— 生成服务方案 + 报价明细 + 服务建议书 Word
  - generate_quote_excel —— 把报价明细渲染成报价单 Excel
"""

import datetime
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent          # skills/presales-end2end
PROJECT_DIR = SKILL_DIR.parent.parent  # 项目根目录
sys.path.insert(0, str(SKILL_DIR))
sys.path.insert(0, str(PROJECT_DIR))

import orchestrator  # noqa: E402
import doc_generator  # noqa: E402
import llm_client  # noqa: E402
from mcp_server import MCPServer  # noqa: E402

BASE_DIR = PROJECT_DIR
DATA_DIR = BASE_DIR / 'data'
server = MCPServer('ascend-presales-quote', '1.0.0')


@server.tool(
    'generate_quote',
    '根据客户需求生成服务方案与报价明细（服务编码、人天、金额），并输出服务建议书 Word',
    {
        'type': 'object',
        'properties': {
            'requirement': {'type': 'string', 'description': '客户需求原文'},
            'customer': {'type': 'string', 'description': '客户名称'},
        },
        'required': ['requirement'],
    },
)
def generate_quote(requirement: str, customer: str = '客户'):
    cfg = llm_client.load_quote_config(str(BASE_DIR))
    if not cfg.get('enabled', True):
        raise RuntimeError('LLM 服务已停用')
    result = orchestrator.generate_quote_result(
        requirement, llm_client.call_llm_json,
        llm_client.build_quote_from_codes, llm_client.load_quote_services, cfg,
        call_llm_text_fn=llm_client.call_llm_text, base_dir=str(BASE_DIR)
    )
    ts = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    docx_path = DATA_DIR / f'service_proposal_{ts}.docx'
    doc_generator.generate_service_proposal(
        result['plan'], result['items'], result['total_days'],
        result['total_amount'], result['price_per_day'],
        {
            'customer': customer or '客户',
            'project_name': '昇腾AI使能服务',
            'doc_no': f'SVC-{ts}',
            'date': datetime.datetime.now().strftime('%Y年%m月%d日'),
            'version': 'V1.0',
        },
        str(docx_path)
    )
    return {
        'plan': result['plan'],
        'summary': result['summary'],
        'items': result['items'],
        'total_days': result['total_days'],
        'total_amount': result['total_amount'],
        'total_amount_cn': result['total_amount_cn'],
        'docx_path': str(docx_path),
    }


@server.tool(
    'generate_quote_excel',
    '把报价明细渲染成报价单 Excel（表头与条款来自知识层模板）',
    {
        'type': 'object',
        'properties': {
            'items': {'type': 'array', 'description': '报价明细列表',
                      'items': {'type': 'object'}},
            'total_days': {'type': 'number', 'description': '总人天'},
            'total_amount': {'type': 'number', 'description': '总金额'},
            'customer': {'type': 'string', 'description': '客户名称'},
            'price_per_day': {'type': 'number', 'description': '人天单价，缺省取配置'},
        },
        'required': ['items', 'total_days', 'total_amount'],
    },
)
def generate_quote_excel(items: list, total_days, total_amount,
                         customer: str = '客户', price_per_day=None):
    cfg = llm_client.load_quote_config(str(BASE_DIR))
    price_per_day = price_per_day or cfg.get('price_per_day', 6000)
    ts = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    xlsx_path = DATA_DIR / f'quote_{ts}.xlsx'
    doc_generator.generate_quote_excel(
        items, total_days, total_amount, price_per_day, customer or '客户', str(xlsx_path)
    )
    return {'xlsx_path': str(xlsx_path), 'items': items,
            'total_days': total_days, 'total_amount': total_amount}


if __name__ == '__main__':
    server.serve()
