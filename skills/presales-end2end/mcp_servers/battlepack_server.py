"""MCP Server 4/4：作战包 Agent。

工具：
  - match_battlepack    —— 按需求卡片与服务编码匹配作战包资产
  - generate_battlepack —— 把匹配结果打包为 tar.gz 交付件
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
server = MCPServer('ascend-presales-battlepack', '1.0.0')


@server.tool(
    'match_battlepack',
    '根据需求卡片与服务编码匹配作战包资产（SOP/迁移/调优/POC/运维/知识库等）',
    {
        'type': 'object',
        'properties': {
            'card': {'type': 'object', 'description': '需求卡片'},
            'service_codes': {'type': 'array', 'items': {'type': 'string'},
                              'description': '报价服务编码列表'},
        },
        'required': ['card'],
    },
)
def match_battlepack(card: dict, service_codes: list = None):
    items = orchestrator.match_battlepack_items(card or {}, service_codes or [], str(BASE_DIR))
    return {'count': len(items), 'items': items}


@server.tool(
    'generate_battlepack',
    '把选中的作战包资产打包为 tar.gz（含 manifest 与索引）',
    {
        'type': 'object',
        'properties': {
            'ids': {'type': 'array', 'items': {'type': 'string'},
                    'description': '作战包条目 ID 列表'},
        },
        'required': ['ids'],
    },
)
def generate_battlepack(ids: list):
    ts = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    out = DATA_DIR / f'battlepack_{ts}.tar.gz'
    doc_generator.generate_battlepack(ids, str(BASE_DIR), str(out))
    return {'battlepack_path': str(out), 'count': len(ids or [])}


if __name__ == '__main__':
    server.serve()
