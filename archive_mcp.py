"""Qianyu historical archive MCP server (stdio or local Streamable HTTP)."""
import argparse
import json
import hmac
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from archive_tags import analyze, export, organize
from library import directory_id, scan_scopes

LIMIT = 1024 * 1024
TOOLS = [
    dict(name='list_folders', description='按页查看授权库子目录，跳过独立子库。根目录填 .',
         inputSchema=dict(type='object', properties=dict(folder=dict(type='string'),
             offset=dict(type='integer',minimum=0)), required=['folder'], additionalProperties=False)),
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


def browse(root, folder, offset=0):
    if (not isinstance(folder, str) or any(c in folder for c in '\\:\0')
            or type(offset) is not int or offset < 0):
        raise ValueError('无效的相对目录或分页位置')
    scan_scopes([folder])
    current = root
    for part in Path(folder).parts:
        current = current / part
        directory_id(current)
        if os.path.lexists(current / '.qianyu'):
            raise ValueError('已跳过独立子库')
    folders = sorted(p.relative_to(root).as_posix() for p in current.iterdir()
                     if not p.name.startswith(('.', '~$')) and p.name != '$$TGL.DATA'
                     and not p.is_symlink() and p.is_dir() and not os.path.lexists(p / '.qianyu'))
    return dict(folders=folders[offset:offset+50], total=len(folders))


def invoke(params, root, output, allow_write=False, online=False):
    name, args = params.get('name'), params.get('arguments')
    if isinstance(args, dict):
        if root and name == 'list_folders' and 'folder' in args and set(args) <= {'folder','offset'}:
            return browse(root, **args)
        if (name == 'organize_folder' and 'folder' in args and
                set(args) <= {'folder','mode','revision','exclude','choices','offset'}):
            if not allow_write and args.get('mode','preview') != 'preview':
                raise ValueError('当前仅预览，启动时加 --allow-write 才能写入资料库')
            if online:
                if not root:
                    raise ValueError('未授权目录')
                return organize(root, protect_children=True, **args)
            return organize(root, **args)
        if name == 'preview_tags' and set(args) == {'paths'}:
            paths = args['paths']
            if isinstance(paths, list) and 1 <= len(paths) <= 100:
                return analyze(paths)
        if output and not online and name == 'export_plan' and set(args) == {'folder'}:
            return export(root, output, args['folder'])
    raise ValueError('请按工具说明填写参数')


def rpc(data, root=None, output=None, allow_write=False, online=False):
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
                     (root and (t['name']!='export_plan' or (output and not online)))]
        if root and not allow_write:
            from copy import deepcopy
            available = deepcopy(available)
            available[-1]['description'] = '只读预览，跳过含 .qianyu 的子树。写入需以 --allow-write 启动。'
            available[-1]['inputSchema']['properties']['mode']['enum'] = ['preview']
        result = dict(tools=available)
    elif method == 'tools/call':
        try:
            summary = invoke(params, root, output, allow_write, online)
            if online and 'plan' in summary:
                summary['plan'] = Path(summary['plan']).relative_to(root.resolve()).as_posix()
            message = json.dumps(summary, ensure_ascii=False)
            if len(message.encode()) > LIMIT:
                raise ValueError('预览过大，请减少路径数量')
            result = dict(content=[dict(type='text', text=message)])
        except (ValueError, OSError, OverflowError, RecursionError) as exc:
            msg = '目录不可访问，请检查路径和权限' if online and isinstance(exc,OSError) else str(exc)
            result = dict(isError=True, content=[dict(type='text', text=msg)])
    else:
        return error(-32601, '未知方法')
    return dict(jsonrpc='2.0', id=key, result=result)


def server(port, root=None, output=None, allow_write=False, *, host=None, token=None,
           login=None, extra_origins=()):
    online = host is not None
    if online and (not host or not token or len(token) < 32 or not token.isascii() or not root):
        raise ValueError('在线模式需要主机名、授权目录和至少 32 字符的随机令牌')

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *args):
            if not online:
                super().log_message(*args)

        def do_POST(self):
            if self.path != '/mcp':
                return self.send_error(404)
            hosts = (host,) if online else ('127.0.0.1:%d' % self.server.server_port,
                                            'localhost:%d' % self.server.server_port)
            if self.headers.get_all('Host', []) not in [[h] for h in hosts]:
                return self.send_error(403)
            signing_in = online and login and self.headers.get('X-Qianyu-Login') == '1'
            if signing_in:
                allowed = ['https://' + host, *extra_origins]
                if self.headers.get_all('Origin', []) not in [[origin] for origin in allowed]:
                    return self.send_error(403)
            elif 'Origin' in self.headers:
                return self.send_error(403)
            elif online:
                auth = self.headers.get_all('Authorization', [])
                if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), ('Bearer '+token).encode()):
                    self.send_response(401)
                    self.send_header('WWW-Authenticate', 'Bearer')
                    self.end_headers()
                    return
            if 'Transfer-Encoding' in self.headers or len(self.headers.get_all('Content-Length', [])) > 1:
                return self.send_error(400)
            if self.headers.get_content_type() != 'application/json':
                return self.send_error(415)
            try:
                size = int(self.headers.get('Content-Length', ''))
            except ValueError:
                return self.send_error(411)
            if not 0 < size <= (4096 if signing_in else LIMIT):
                return self.send_error(413)
            data = self.rfile.read(size)
            if len(data) != size:
                return self.send_error(400)
            if signing_in:
                status = login.verify(data)
                body = json.dumps(dict(token=token) if status == 200 else {}).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            reply = rpc(data, root, output, allow_write, online)
            body = json.dumps(reply, ensure_ascii=False).encode('utf8','replace') if reply else b''
            self.send_response(200 if reply else 202)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != '/mcp':
                return self.send_error(404)
            accept = self.headers.get('Accept', '').lower()
            if 'text/html' not in accept or 'text/event-stream' in accept:
                self.send_response(405)
                self.send_header('Allow', 'POST')
                self.end_headers()
                return
            body = ('签屿 MCP 服务已连接。工具调用需要令牌。\n\n'
                    '1. 打开签屿桌面端的「模型与 MCP 设置」。\n'
                    '2. 将当前完整网址填入「MCP HTTP 端点」。\n'
                    '3. 在「MCP 密钥（本次）」填写令牌，点击「测试 MCP 并列出工具」。\n\n'
                    '其他客户端请选择 Streamable HTTP。请勿将令牌放入网址。').encode()
            self.send_response(200)
            if online and login:
                from mcp_login import PAGE, secrets
                nonce = secrets.token_hex(16)
                body = PAGE.replace('NONCE', nonce).encode()
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Security-Policy',
                    "default-src 'none'; connect-src 'self'; frame-ancestors 'none'; "
                    "base-uri 'none'; form-action 'none'; style-src 'unsafe-inline'; "
                    "script-src 'nonce-%s'" % nonce)
                self.send_header('Referrer-Policy','no-referrer')
            else:
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Vary', 'Accept')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return HTTPServer(('0.0.0.0' if online else '127.0.0.1', port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--allow-write', action='store_true', help='允许在指定目录创建 .qianyu/plan.json')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--proxy-host', help='反向代理传入的 Host（含端口），仅在隔离网络使用')
    parser.add_argument('--token-file', type=Path)
    parser.add_argument('--login-file', type=Path)
    parser.add_argument('--extra-origin', action='append', default=[])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--http', type=int, metavar='PORT')
    mode.add_argument('--export', metavar='FOLDER')
    args = parser.parse_args()
    if args.proxy_host is not None or args.token_file or args.login_file:
        if not (args.proxy_host and args.token_file and args.http and args.root and args.root.is_dir()) or args.output:
            parser.error('在线模式需要 --http --root --proxy-host --token-file，禁止 --output')
    if args.output and not args.root:
        parser.error('--output 需要 --root')
    if args.export is not None:
        try:
            print(json.dumps(export(args.root, args.output, args.export), ensure_ascii=False, indent=2))
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
    elif args.http is not None:
        token = args.token_file.read_text().strip() if args.token_file else None
        login = None
        if args.login_file:
            from mcp_login import Login
            login = Login(args.login_file)
        with server(args.http, args.root, args.output, args.allow_write, host=args.proxy_host,
                    token=token, login=login, extra_origins=args.extra_origin) as http:
            http.serve_forever()
    else:
        for line in sys.stdin.buffer:
            reply = rpc(line, args.root, args.output, args.allow_write) if len(line) <= LIMIT else rpc(b'')
            if reply:
                sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False).encode() + b'\n')
                sys.stdout.buffer.flush()


if __name__ == '__main__':
    main()
