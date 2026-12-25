"""MCP Server 2/4：方案生成 Agent。

工具：
  - generate_proposal —— 生成技术建议书 markdown，并落盘 Word
  - generate_ppt      —— 把建议书正文转成方案汇报 PPT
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
server = MCPServer('ascend-presales-proposal', '1.0.0')


@server.tool(
    'generate_proposal',
    '根据客户需求和需求卡片生成技术建议书（返回 markdown 与 Word 文件路径）',
    {
        'type': 'object',
        'properties': {
            'requirement': {'type': 'string', 'description': '客户需求原文'},
            'card': {'type': 'object', 'description': '需求卡片（可选，缺省时由需求文本自行推断）'},
            'report': {'type': 'object', 'description': '三级推荐报告（可选）'},
            'customer': {'type': 'string', 'description': '客户名称'},
        },
        'required': ['requirement'],
    },
)
def generate_proposal(requirement: str, card: dict = None, report: dict = None,
                      customer: str = '客户'):
    cfg = llm_client.load_quote_config(str(BASE_DIR))
    if not cfg.get('enabled', True):
        raise RuntimeError('LLM 服务已停用')
    proposal_md = orchestrator.generate_proposal_text(
        requirement, card, report, llm_client.call_llm_text, cfg, base_dir=str(BASE_DIR)
    )
    ts = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    meta = {
        'customer': customer or '客户',
        'project_name': '昇腾AI大模型使能服务',
        'doc_no': f'TECH-{ts}',
        'date': datetime.datetime.now().strftime('%Y年%m月%d日'),
        'version': 'V1.0',
    }
    docx_path = DATA_DIR / f'proposal_{ts}.docx'
    doc_generator.generate_technical_proposal(proposal_md, meta, str(docx_path))
    return {
        'proposal_md': proposal_md,
        'docx_path': str(docx_path),
        'meta': meta,
    }


@server.tool(
    'generate_ppt',
    '把技术建议书 markdown 转成方案汇报 PPT（封面/目录/章节页/结束页）',
    {
        'type': 'object',
        'properties': {
            'proposal_md': {'type': 'string', 'description': '技术建议书 markdown 正文'},
            'customer': {'type': 'string', 'description': '客户名称'},
            'project_name': {'type': 'string', 'description': '项目名称'},
        },
        'required': ['proposal_md'],
    },
)
def generate_ppt(proposal_md: str, customer: str = '客户',
                 project_name: str = '昇腾AI大模型使能服务'):
    ts = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    meta = {
        'customer': customer or '客户',
        'project_name': project_name or '昇腾AI大模型使能服务',
        'date': datetime.datetime.now().strftime('%Y年%m月%d日'),
    }
    pptx_path = DATA_DIR / f'proposal_{ts}.pptx'
    html_path = DATA_DIR / f'proposal_{ts}.html'
    doc_generator.generate_proposal_ppt(proposal_md, meta, str(pptx_path),
                                        html_output_path=str(html_path))
    return {
        'pptx_path': str(pptx_path),
        'html_path': str(html_path),
        'slides': len(doc_generator._parse_md_sections(proposal_md)) + 3,
        'meta': meta,
    }


@server.tool(
    'render_proposal_docs',
    '按最终版技术建议书 markdown 重新渲染 Word 与 PPT（内容被修订后调用）',
    {
        'type': 'object',
        'properties': {
            'proposal_md': {'type': 'string', 'description': '最终版建议书 markdown'},
            'customer': {'type': 'string', 'description': '客户名称'},
            'project_name': {'type': 'string', 'description': '项目名称'},
        },
        'required': ['proposal_md'],
    },
)
def render_proposal_docs(proposal_md: str, customer: str = '客户',
                         project_name: str = '昇腾AI大模型使能服务'):
    ts = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    meta = {
        'customer': customer or '客户',
        'project_name': project_name or '昇腾AI大模型使能服务',
        'doc_no': f'TECH-{ts}',
        'date': datetime.datetime.now().strftime('%Y年%m月%d日'),
        'version': 'V1.0',
    }
    docx_path = DATA_DIR / f'proposal_{ts}.docx'
    pptx_path = DATA_DIR / f'proposal_{ts}.pptx'
    html_path = DATA_DIR / f'proposal_{ts}.html'
    doc_generator.generate_technical_proposal(proposal_md, meta, str(docx_path))
    doc_generator.generate_proposal_ppt(proposal_md, meta, str(pptx_path),
                                        html_output_path=str(html_path))
    return {
        'docx_path': str(docx_path),
        'pptx_path': str(pptx_path),
        'html_path': str(html_path),
        'slides': len(doc_generator._parse_md_sections(proposal_md)) + 3,
        'meta': meta,
    }


if __name__ == '__main__':
    server.serve()
