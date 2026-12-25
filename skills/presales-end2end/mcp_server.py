"""极简 MCP Server 运行时（stdio，JSON-RPC 2.0，纯标准库）。

环境无 mcp SDK 且无外网，因此按 MCP 规范直接实现最小可用子集：
initialize / notifications/initialized / ping / tools/list / tools/call。
消息按行分隔（一行一个 JSON-RPC 消息），与官方 stdio transport 一致。

工具返回约定：handler 返回 dict/list，运行时统一序列化成一条 text content；
抛异常时返回 isError=true 且保留错误信息，便于编排层判定。
"""

import json
import sys
import traceback

PROTOCOL_VERSION = '2024-11-05'
SUPPORTED_VERSIONS = ('2024-11-05', '2024-10-07', '2025-03-26', '2025-06-18')


class MCPServer:
    def __init__(self, name: str, version: str = '1.0.0'):
        self.name = name
        self.version = version
        self.tools = {}

    def tool(self, name: str, description: str, input_schema: dict):
        """注册工具（装饰器）。"""
        def deco(fn):
            self.tools[name] = {
                'name': name,
                'description': description,
                'inputSchema': input_schema,
                'handler': fn,
            }
            return fn
        return deco

    # ---------- JSON-RPC 分发 ----------
    def _handle(self, msg: dict):
        method = msg.get('method')
        msg_id = msg.get('id')
        params = msg.get('params') or {}

        if method == 'initialize':
            asked = params.get('protocolVersion')
            version = asked if asked in SUPPORTED_VERSIONS else PROTOCOL_VERSION
            return self._ok(msg_id, {
                'protocolVersion': version,
                'capabilities': {
                    'tools': {'listChanged': False},
                    'resources': {},
                    'prompts': {},
                },
                'serverInfo': {'name': self.name, 'version': self.version},
                'instructions': '昇腾AI使能售前能力。工具调用返回 JSON 文本，'
                                '文档类工具会把文件写入项目 data/ 目录并返回路径。',
            })

        if method in ('notifications/initialized', 'notifications/cancelled',
                      'notifications/roots/list_changed'):
            return None  # 通知无需响应

        if method == 'ping':
            return self._ok(msg_id, {})

        # 本实现不提供资源与提示模板，但按协议返回空集合，避免 Host 报错
        if method in ('resources/list', 'resources/templates/list'):
            key = 'resourceTemplates' if 'templates' in method else 'resources'
            return self._ok(msg_id, {key: []})

        if method == 'prompts/list':
            return self._ok(msg_id, {'prompts': []})

        if method == 'logging/setLevel':
            return self._ok(msg_id, {})

        if method == 'tools/list':
            return self._ok(msg_id, {
                'tools': [
                    {'name': t['name'], 'description': t['description'],
                     'inputSchema': t['inputSchema']}
                    for t in self.tools.values()
                ],
            })

        if method == 'tools/call':
            name = params.get('name')
            args = params.get('arguments') or {}
            if name not in self.tools:
                return self._err(msg_id, -32602, f'未知工具: {name}')
            try:
                result = self.tools[name]['handler'](**args)
                text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
                return self._ok(msg_id, {'content': [{'type': 'text', 'text': text}],
                                         'isError': False})
            except TypeError as e:
                return self._ok(msg_id, {'content': [{'type': 'text',
                                                     'text': f'参数错误: {e}'}],
                                         'isError': True})
            except Exception as e:
                traceback.print_exc(file=sys.stderr)
                return self._ok(msg_id, {'content': [{'type': 'text',
                                                     'text': f'{type(e).__name__}: {e}'}],
                                         'isError': True})

        return self._err(msg_id, -32601, f'未支持的方法: {method}')

    @staticmethod
    def _ok(msg_id, result):
        return {'jsonrpc': '2.0', 'id': msg_id, 'result': result}

    @staticmethod
    def _err(msg_id, code, message):
        return {'jsonrpc': '2.0', 'id': msg_id,
                'error': {'code': code, 'message': message}}

    def serve(self, stdin=None, stdout=None):
        """阻塞式读写循环，直到 stdin 关闭。"""
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                resp = self._err(None, -32700, 'JSON 解析失败')
            else:
                resp = self._handle(msg)
            if resp is None:
                continue
            stdout.write(json.dumps(resp, ensure_ascii=False) + '\n')
            stdout.flush()
