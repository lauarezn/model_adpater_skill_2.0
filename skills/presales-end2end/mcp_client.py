"""MCP Client（stdio），编排层通过它与 4 个 MCP Server 通信。

与 mcp_server.py 对应：一行一个 JSON-RPC 消息。每个 Client 管理一个子进程。
读超时用后台读线程 + 队列实现（直接 select 会被 TextIOWrapper 的预读误导），
stderr 也单独排空，避免 Server 打 traceback 时管道写满把子进程卡死。
"""

import json
import queue
import subprocess
import sys
import threading
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent
SERVERS_DIR = SKILL_DIR / 'mcp_servers'
DEFAULT_TIMEOUT = 600


class MCPError(RuntimeError):
    pass


class MCPTimeout(MCPError):
    pass


class MCPClient:
    def __init__(self, server: str, python: str = None, timeout: int = DEFAULT_TIMEOUT):
        self.script = SERVERS_DIR / f'{server}_server.py'
        if not self.script.exists():
            raise MCPError(f'MCP Server 不存在: {self.script}')
        self.python = python or sys.executable
        self.timeout = timeout
        self.proc = None
        self._next_id = 1
        self._lines = queue.Queue()
        self._stderr = []
        self._threads = []

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.close()

    def start(self):
        self.proc = subprocess.Popen(
            [self.python, str(self.script)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', bufsize=1,
        )
        self._spawn_reader(self.proc.stdout, self._lines)
        self._spawn_reader(self.proc.stderr, self._stderr)
        self._request('initialize', {'protocolVersion': '2024-11-05',
                                     'capabilities': {},
                                     'clientInfo': {'name': 'presales-orchestrator',
                                                    'version': '1.0.0'}})
        self._notify('notifications/initialized', {})
        return self

    def _spawn_reader(self, stream, sink):
        def run():
            try:
                for line in stream:
                    if isinstance(sink, queue.Queue):
                        sink.put(line)
                    else:
                        sink.append(line)
                        if len(sink) > 200:
                            del sink[:100]
            except Exception:
                pass
            finally:
                # 流结束放一个哨兵，让等待方立刻知道子进程退出了
                if isinstance(sink, queue.Queue):
                    sink.put('')
        th = threading.Thread(target=run, daemon=True)
        th.start()
        self._threads.append(th)

    def _stderr_text(self, limit: int = 800) -> str:
        return ''.join(self._stderr).strip()[-limit:]

    def _send(self, msg: dict):
        if not self.proc or self.proc.poll() is not None:
            raise MCPError(f'MCP Server 未运行: {self.script.name} {self._stderr_text()}')
        try:
            self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + '\n')
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            raise MCPError(f'MCP Server 管道已关闭: {self.script.name} ({e}) '
                           f'{self._stderr_text()}')

    def _read_response(self, want_id: int) -> dict:
        while True:
            try:
                line = self._lines.get(timeout=self.timeout)
            except queue.Empty:
                self.close()
                raise MCPTimeout(
                    f'MCP 调用超时（{self.timeout}s）: {self.script.name}，'
                    f'已终止子进程。{self._stderr_text()}')
            if line == '' or line is None:
                raise MCPError(f'MCP Server 提前退出: {self.script.name} '
                               f'{self._stderr_text()}')
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get('id') == want_id:
                return msg

    def _request(self, method: str, params: dict = None) -> dict:
        msg_id = self._next_id
        self._next_id += 1
        self._send({'jsonrpc': '2.0', 'id': msg_id, 'method': method,
                    'params': params or {}})
        resp = self._read_response(msg_id)
        if 'error' in resp:
            raise MCPError(resp['error'].get('message') or '调用失败')
        return resp.get('result') or {}

    def _notify(self, method: str, params: dict):
        self._send({'jsonrpc': '2.0', 'method': method, 'params': params})

    def list_tools(self) -> list:
        return self._request('tools/list').get('tools', [])

    def call_tool(self, name: str, arguments: dict = None):
        """调用工具；服务端返回的 text content 若是 JSON 则解析后返回。"""
        result = self._request('tools/call', {'name': name,
                                              'arguments': arguments or {}})
        content = result.get('content') or []
        text = content[0].get('text', '') if content else ''
        if result.get('isError'):
            raise MCPError(text or f'工具 {name} 执行失败')
        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return text

    def alive(self) -> bool:
        return bool(self.proc) and self.proc.poll() is None

    def close(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        self.proc = None


_POOL = {}
_POOL_LOCK = threading.Lock()


def get_client(server: str, timeout: int = DEFAULT_TIMEOUT) -> MCPClient:
    """获取常驻 Client（进程池）：同一 Server 复用，避免每次调用都付启动导入开销。

    进程死掉会重新拉起；调用方不要 close()，由 close_all() 在退出时统一回收。
    """
    with _POOL_LOCK:
        c = _POOL.get(server)
        if c is not None and c.alive():
            return c
        c = MCPClient(server, timeout=timeout)
        c.start()
        _POOL[server] = c
        return c


def close_all():
    with _POOL_LOCK:
        for c in list(_POOL.values()):
            try:
                c.close()
            except Exception:
                pass
        _POOL.clear()
