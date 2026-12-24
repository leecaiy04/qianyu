"""Qianyu historical archive MCP server (stdio or local Streamable HTTP)."""
import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from archive_tags import analyze, export, organize

LIMIT = 1024 * 1024
TOOLS = [
    dict(name='preview_tags', description='预览相对路径的标签、来源、冲突和计数，无文件访问。',
         inputSchema=dict(type='object', properties=dict(paths=dict(type='array', minItems=1,
             maxItems=100, items=dict(type='string'))), required=['paths'], additionalProperties=False)),
    dict(name='export_plan', description='扫描已授权资料库的相对子目录，生成签屿待复核计划。全库请填 .',
         inputSchema=dict(type='object', properties=dict(folder=dict(type='string')),
                          required=['folder'], additionalProperties=False)),
    dict(name='organize_folder',
         description='整理指定目录，跳过含 .qianyu 的子树。默认 preview，向用户展示建议并询问 questions，确认后带 revision 和 choices 用 confirm。仅用户明确要求自动整理时用 auto。写入 .qianyu/plan.json，不覆盖。',
         inputSchema=dict(type='object', required=['folder'], additionalProperties=False, properties=dict(
             folder=dict(type='string',description='库内相对目录，全库填 .'),
             mode=dict(type='string',enum=['preview','confirm','auto'],default='preview'),
             revision=dict(type='string',description='预览返回的 revision'),
             exclude=dict(type='array',items=dict(type='string'),description='排除标签名或完整分组名'),
             choices=dict(type='object',additionalProperties=dict(type='string'),description='问题编号映射到候选标签，未回答则跳过'),
             offset=dict(type='integer',minimum=0,description='问题和文件样例起始位置，每页20条'))))
]


def invoke(params, root, output, allow_write=False):
    name, args = params.get('name'), params.get('arguments')
    if isinstance(args, dict):
        if (name == 'organize_folder' and 'folder' in args and
                set(args) <= {'folder','mode','revision','exclude','choices','offset'}):
            if not allow_write and args.get('mode','preview') != 'preview':
                raise ValueError('当前仅预览，启动时加 --allow-write 才能写入资料库')
            return organize(root, **args)
        if name == 'preview_tags' and set(args) == {'paths'}:
            paths = args['paths']
            if isinstance(paths, list) and 1 <= len(paths) <= 100:
                return analyze(paths)
        if name == 'export_plan' and set(args) == {'folder'}:
            return export(root, output, args['folder'])
    raise ValueError('请按工具说明填写参数')


def rpc(data, root=None, output=None, allow_write=False):
    def error(code, message):
        return dict(jsonrpc='2.0', id=key, error=dict(code=code, message=message))

    key = None
    try:
        request = json.loads(data)
    except (ValueError, RecursionError):
        return error(-32700, 'JSON 格式错误')
    if not isinstance(request, dict) or request.get('jsonrpc') != '2.0' or not isinstance(request.get('method'), str):
        return error(-32600, '无效请求')
    if 'id' not in request:
        return None
    key = request['id']
    method, params = request['method'], request.get('params', {})
    if not isinstance(params, dict):
        return error(-32602, '参数需要对象')
    if method == 'initialize':
        version = params.get('protocolVersion')
        if version not in ('2025-03-26', '2025-06-18', '2025-11-25'):
            version = '2025-06-18'
        result = dict(protocolVersion=version, capabilities=dict(tools={}),
                      serverInfo=dict(name='qianyu-archive', version='1.1.0'))
    elif method == 'ping':
        result = {}
    elif method == 'tools/list':
        available = [t for t in TOOLS if t['name']=='preview_tags' or
                     (root and (output or t['name']=='organize_folder'))]
        if root and not allow_write:
            from copy import deepcopy
            available = deepcopy(available)
            available[-1]['description'] = '只读预览，跳过含 .qianyu 的子树。写入需以 --allow-write 启动。'
            available[-1]['inputSchema']['properties']['mode']['enum'] = ['preview']
        result = dict(tools=available)
    elif method == 'tools/call':
        try:
            summary = invoke(params, root, output, allow_write)
            message = json.dumps(summary, ensure_ascii=False)
            if len(message.encode()) > LIMIT:
                raise ValueError('预览过大，请减少路径数量')
            result = dict(content=[dict(type='text', text=message)])
        except (ValueError, OSError, OverflowError) as exc:
            result = dict(isError=True, content=[dict(type='text', text=str(exc))])
    else:
        return error(-32601, '未知方法')
    return dict(jsonrpc='2.0', id=key, result=result)


def server(port, root=None, output=None, allow_write=False):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != '/mcp':
                return self.send_error(404)
            if self.headers.get('Origin') or self.headers.get('Host') not in (
                    '127.0.0.1:%d' % self.server.server_port, 'localhost:%d' % self.server.server_port):
                return self.send_error(403)
            if self.headers.get_content_type() != 'application/json':
                return self.send_error(415)
            try:
                size = int(self.headers.get('Content-Length', ''))
            except ValueError:
                return self.send_error(411)
            if not 0 < size <= LIMIT:
                return self.send_error(413)
            reply = rpc(self.rfile.read(size), root, output, allow_write)
            body = json.dumps(reply, ensure_ascii=False).encode() if reply else b''
            self.send_response(200 if reply else 202)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.send_error(405)

    return HTTPServer(('127.0.0.1', port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--allow-write', action='store_true', help='允许在指定目录创建 .qianyu/plan.json')
    parser.add_argument('--output', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--http', type=int, metavar='PORT')
    mode.add_argument('--export', metavar='FOLDER')
    args = parser.parse_args()
    if args.output and not args.root:
        parser.error('--output 需要 --root')
    if args.export is not None:
        try:
            print(json.dumps(export(args.root, args.output, args.export), ensure_ascii=False, indent=2))
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
    elif args.http is not None:
        with server(args.http, args.root, args.output, args.allow_write) as http:
            http.serve_forever()
    else:
        for line in sys.stdin.buffer:
            reply = rpc(line, args.root, args.output, args.allow_write) if len(line) <= LIMIT else rpc(b'')
            if reply:
                sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False).encode() + b'\n')
                sys.stdout.buffer.flush()


if __name__ == '__main__':
    main()
