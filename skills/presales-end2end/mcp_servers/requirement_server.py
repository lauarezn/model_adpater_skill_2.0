"""MCP Server 1/4：需求解析 Agent。

工具：analyze_requirement —— 从客户自然语言需求中抽取结构化需求卡片。
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent          # skills/presales-end2end
PROJECT_DIR = SKILL_DIR.parent.parent  # 项目根目录
sys.path.insert(0, str(SKILL_DIR))
sys.path.insert(0, str(PROJECT_DIR))

import orchestrator  # noqa: E402
import llm_client  # noqa: E402
from mcp_server import MCPServer  # noqa: E402

BASE_DIR = str(PROJECT_DIR)
server = MCPServer('ascend-presales-requirement', '1.0.0')


@server.tool(
    'analyze_requirement',
    '解析客户需求文本，输出结构化需求卡片（行业、模型、NPU、集群规模、服务类型等）',
    {
        'type': 'object',
        'properties': {
            'requirement': {'type': 'string', 'description': '客户需求原文'},
        },
        'required': ['requirement'],
    },
)
def analyze_requirement(requirement: str):
    cfg = llm_client.load_quote_config(BASE_DIR)
    if not cfg.get('enabled', True):
        raise RuntimeError('LLM 服务已停用')
    return orchestrator.analyze_requirement(requirement, llm_client.call_llm_json, cfg)


if __name__ == '__main__':
    server.serve()
