"""Qianyu historical archive MCP server (stdio or local Streamable HTTP)."""
import argparse
import json
import hmac
import ipaddress
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from queue import Queue
import secrets
from copy import deepcopy
from archive_consent import Prompts
from pathlib import Path

from archive_tags import analyze, export, organize
from archive_profile import PROFILE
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
         description='先 preview。首次按本目录的文件名和相对目录单独规划。展示 taxonomy 及依据，结合 examples 与用户商定专属分类，调整 rules 后重新预览。confirm 需相同参数、revision 和 approved。reuse 时只对未贴标文件补标，省略 approved。每次写入需交互确认。inspect 每次另问，10 秒无答复拒绝。跳过独立子库。',
         inputSchema=dict(type='object', required=['folder'], additionalProperties=False, properties=dict(
             folder=dict(type='string',description='库内相对目录，全库填 .'),
             mode=dict(type='string',enum=['preview','confirm'],default='preview'),
             approved=dict(type='array',items=dict(type='string'),description='用户选定的分类全名'),
             replan=dict(type='boolean',default=False,description='重新设计该目录的分类，只影响待贴标和后续文件'),
             rules=dict(type='array',maxItems=64,description='本目录专属分类，按路径文字匹配，例如将青山小学归入学校',
                        items=dict(type='object',required=['category','name'],additionalProperties=False,
                                   properties=dict(category=dict(type='string'),name=dict(type='string'),
                                        keyword=dict(type='string',description='默认与标签名相同'),
                                        source=dict(type='string',enum=['path','directory','filename','extension'])))),
             inspect=dict(type='string',description='可选，仅申请读取本次未匹配的一个相对路径，10 秒超时拒绝'),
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
    folders, managed = [], []
    for p in current.iterdir():
        if p.name.startswith(('.', '~$')) or p.name=='$$TGL.DATA' or p.is_symlink() or not p.is_dir():
            continue
        rel = p.relative_to(root).as_posix()
        metadata = p/'.qianyu'
        if not os.path.lexists(metadata):
            folders.append(rel)
        elif not metadata.is_symlink() and (metadata/PROFILE).is_file():
            managed.append(rel)
    return dict(folders=sorted(folders)[offset:offset+50],total=len(folders),
                managed=sorted(managed)[offset:offset+50],managedTotal=len(managed))


def cloud_tools(allow_write,native=False,*,synology=False):
    prefix,service = ('synology','群晖 Drive') if synology else ('nextcloud','Nextcloud')
    browse_tool,organize_tool = deepcopy(TOOLS[0]),deepcopy(TOOLS[-1])
    browse_tool.update(name=prefix+'_folders',description='按页查看 '+service+' 授权目录，根目录填 .')
    organize_tool.update(name=prefix+'_organize',description=
        '内网 '+service+'。仅按目录和文件名独立规划，跳过独立子库。先 preview，再与用户商定规则并重新预览。'
        'confirm 需同一 revision 和 approved，reuse 时沿用已选分类。仅写入 .qianyu，不读取原件。')
    props = organize_tool['inputSchema']['properties']
    del props['inspect']
    if synology:
        browse_tool['inputSchema']['properties']['folder']['enum'] = ['.']
        props['folder']['description'] = '请从 synology_folders 的结果中选择一个目录原名'
    if not allow_write:
        props['mode']['enum'] = ['preview']
        organize_tool['description'] = '只读预览 '+service+' 指定目录，跳过独立子库。'
    tools = [browse_tool,organize_tool]
    if native and not synology:
        tools.append(dict(name='nextcloud_publish_tags',
            description='先预览签屿计划与 Nextcloud 原生标签间的差异。仅添加，不删除。原生标签名可能对其他用户可见，必须用户确认后才发布。',
            inputSchema=dict(type='object',required=['folder'],additionalProperties=False,properties=dict(
                folder=dict(type='string'),mode=dict(type='string',enum=['preview','confirm'] if allow_write else ['preview']),
                subfolder=dict(type='string',description='可选，分批处理指定子树，点号只处理本层文件，省略时覆盖全计划'),
                page=dict(type='integer',minimum=1,description='可选，按计划路径顺序每页 150 份，从 1 开始。预览和确认用相同页码'),
                revision=dict(type='string'),categories=dict(type='array',items=dict(type='string'))))))
    return tools


def invoke(params, root, output, allow_write=False, online=False, ask=None, cloud=None, progress=None,
           synology=None):
    name, args = params.get('name'), params.get('arguments')
    if isinstance(args, dict):
        if synology and name in ('synology_folders','synology_organize'):
            from archive_synology import SynologyArchive
            remote = SynologyArchive(synology,progress)
            if args.get('mode','preview')!='preview' and not (allow_write and synology.get('write') is True):
                raise ValueError('当前群晖 Drive 仅允许预览')
            if name=='synology_folders' and 'folder' in args and set(args)<={'folder','offset'}:
                with remote.drive:
                    return remote.browse(**args)
            if (name=='synology_organize' and 'folder' in args and
                    set(args)<=set(TOOLS[-1]['inputSchema']['properties'])-{'inspect'}):
                remote.resolve(args['folder'])
                with remote.drive:
                    return organize(None,workflow=True,remote=remote,ask=ask,**args)
        if cloud and name in ('nextcloud_folders','nextcloud_organize','nextcloud_publish_tags'):
            from archive_nextcloud import NextcloudArchive
            remote = NextcloudArchive(cloud,progress)
            try:
                if args.get('mode','preview')!='preview' and not (allow_write and cloud.get('write') is True):
                    raise ValueError('当前 Nextcloud 仅允许预览')
                if (name=='nextcloud_publish_tags' and 'folder' in args and
                        set(args)<={'mode','revision','folder','categories','subfolder','page'}):
                    return remote.publish(ask=ask,**args)
                if name=='nextcloud_folders' and 'folder' in args and set(args)<={'folder','offset'}:
                    return remote.browse(**args)
                if (name=='nextcloud_organize' and 'folder' in args and
                        set(args)<=set(TOOLS[-1]['inputSchema']['properties'])-{'inspect'}):
                    return organize(None,workflow=True,remote=remote,ask=ask,**args)
            finally:
                remote.close()
        if root and name == 'list_folders' and 'folder' in args and set(args) <= {'folder','offset'}:
            return browse(root, **args)
        if (name == 'organize_folder' and 'folder' in args and
                set(args) <= {'folder','mode','revision','exclude','choices','offset','approved','inspect','rules','replan'}):
            if not allow_write and args.get('mode','preview') != 'preview':
                raise ValueError('当前仅预览，启动时加 --allow-write 才能写入资料库')
            if args.get('mode','preview') not in ('preview','confirm'):
                raise ValueError('请先预览并确认分类')
            return organize(root, protect_children=True,workflow=True,ask=ask,**args)
        if name == 'preview_tags' and set(args) == {'paths'}:
            paths = args['paths']
            if isinstance(paths, list) and 1 <= len(paths) <= 100:
                return analyze(paths)
        if output and not online and name == 'export_plan' and set(args) == {'folder'}:
            return export(root, output, args['folder'])
    raise ValueError('请按工具说明填写参数')


def rpc(data, root=None, output=None, allow_write=False, online=False, ask=None, cloud=None, progress=None,
        synology=None):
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
            available = deepcopy(available)
            available[-1]['description'] = '只读预览，跳过含 .qianyu 的子树。写入需以 --allow-write 启动。'
            available[-1]['inputSchema']['properties']['mode']['enum'] = ['preview']
        if cloud:
            available.extend(cloud_tools(allow_write and cloud.get('write') is True,cloud.get('native') is True))
        if synology:
            available.extend(cloud_tools(allow_write and synology.get('write') is True,synology=True))
        result = dict(tools=available)
    elif method == 'tools/call':
        try:
            use_cloud = str(params.get('name')).startswith(('nextcloud_','synology_'))
            summary = invoke(params, root, output, allow_write, online, ask,cloud,progress,synology)
            if online and not use_cloud and 'plan' in summary:
                summary['plan'] = Path(summary['plan']).relative_to(root.resolve()).as_posix()
            message = json.dumps(summary, ensure_ascii=False)
            if len(message.encode()) > LIMIT:
                raise ValueError('预览过大，请减少路径数量')
            result = dict(content=[dict(type='text', text=message)])
        except (ValueError, OSError, OverflowError, RecursionError) as exc:
            msg = '目录不可访问，请检查路径和权限' if online and isinstance(exc,OSError) else str(exc)
            if use_cloud and isinstance(exc,OSError):
                from nextcloud import DavError
                msg = str(exc) if isinstance(exc,DavError) else '网盘连接中断，请重新预览并核对剩余项目'
            result = dict(isError=True, content=[dict(type='text', text=msg)])
    else:
        return error(-32601, '未知方法')
    return dict(jsonrpc='2.0', id=key, result=result)


def local_cloud(cloud, headers, peer):
    """Only trust the configured private gateway, never a client-supplied IP."""
    if not cloud or not cloud.get('lan'):
        return None
    try:
        proxy = ipaddress.ip_address(peer)
        forwarded = headers.get_all('X-Forwarded-For',[])
        if len(forwarded)!=1 or proxy!=ipaddress.ip_address(cloud['proxy']):
            return None
        address = ipaddress.ip_address(forwarded[0].split(',')[-1].strip())
        if address in ipaddress.ip_network(cloud['lan']) and str(address) not in cloud.get('deny',[]):
            return cloud
    except (KeyError,ValueError):
        pass
    return None


def server(port, root=None, output=None, allow_write=False, *, host=None, token=None,
           login=None, extra_origins=(),cloud=None,synology=None):
    online = host is not None
    if online and (not host or not token or len(token) < 32 or not token.isascii() or not root):
        raise ValueError('在线模式需要主机名、授权目录和至少 32 字符的随机令牌')

    prompts = Prompts()
    busy = Lock()
    login_lock = Lock()
    sessions = {}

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
                with login_lock:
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
            try:
                obj = json.loads(data)
                if not isinstance(obj,dict):
                    obj = {}
            except (ValueError,RecursionError):
                obj = {}
            if prompts.answer(obj):
                self.send_response(202)
                self.end_headers()
                return
            session = None
            if supports_forms(obj):
                session = secrets.token_hex(24)
                with prompts.lock:
                    if len(sessions)>=256:
                        sessions.pop(next(iter(sessions)))
                    sessions[session] = True
            streaming = False
            def send(event):
                nonlocal streaming
                if not streaming:
                    self.send_response(200)
                    self.send_header('Content-Type','text/event-stream')
                    self.send_header('Cache-Control','no-store')
                    self.end_headers()
                    streaming = True
                self.wfile.write(('event: message\ndata: '+json.dumps(event)+'\n\n').encode())
                self.wfile.flush()
            ask = None
            if (self.headers.get('Mcp-Session-Id') in sessions and
                    'text/event-stream' in self.headers.get('Accept','')):
                ask = lambda message,seconds: prompts.ask(send,message,seconds)
            if not busy.acquire(False):
                return self.send_error(503)
            try:
                params = obj.get('params')
                meta = params.get('_meta') if isinstance(params,dict) else None
                key = meta.get('progressToken') if isinstance(meta,dict) else None
                progress = None
                if key is not None and 'text/event-stream' in self.headers.get('Accept',''):
                    count = 0
                    def progress(message):
                        nonlocal count
                        count += 1
                        send(dict(jsonrpc='2.0',method='notifications/progress',
                                  params=dict(progressToken=key,progress=count,message=message)))
                scope = local_cloud(cloud,self.headers,self.client_address[0]) if online else cloud
                drive = local_cloud(synology,self.headers,self.client_address[0]) if online else synology
                reply = rpc(data, root, output, allow_write, online, ask,scope,progress,drive)
            finally:
                busy.release()
            if streaming:
                send(reply)
                return
            body = json.dumps(reply, ensure_ascii=False).encode('utf8','replace') if reply else b''
            self.send_response(200 if reply else 202)
            if session:
                self.send_header('Mcp-Session-Id',session)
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

    return ThreadingHTTPServer(('0.0.0.0' if online else '127.0.0.1', port), Handler)


def supports_forms(obj):
    params = obj.get('params')
    caps = params.get('capabilities') if isinstance(params,dict) else None
    forms = caps.get('elicitation') if isinstance(caps,dict) else None
    return obj.get('method')=='initialize' and isinstance(forms,dict) and (not forms or 'form' in forms)


def stdio(args):
    prompts = Prompts()
    queue = Queue(32)
    def receive():
        for line in sys.stdin.buffer:
            try:
                if len(line)<=LIMIT and prompts.answer(json.loads(line)):
                    continue
            except (ValueError, RecursionError):
                pass
            queue.put(line if len(line)<=LIMIT else b'')
        queue.put(None)
    def send(obj):
        sys.stdout.buffer.write(json.dumps(obj,ensure_ascii=False).encode()+b'\n')
        sys.stdout.buffer.flush()
    Thread(target=receive,daemon=True).start()
    ask = None
    for line in iter(queue.get,None):
        try:
            obj = json.loads(line)
            if isinstance(obj,dict) and supports_forms(obj):
                ask = lambda message,seconds: prompts.ask(send,message,seconds)
        except (ValueError, RecursionError):
            pass
        reply = rpc(line,args.root,args.output,args.allow_write,ask=ask,cloud=args.cloud,synology=args.synology)
        if reply:
            send(reply)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--allow-write', action='store_true', help='允许在指定目录创建 .qianyu/plan.json')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--proxy-host', help='反向代理传入的 Host（含端口），仅在隔离网络使用')
    parser.add_argument('--token-file', type=Path)
    parser.add_argument('--login-file', type=Path)
    parser.add_argument('--nextcloud-config', type=Path, help='服务端 Nextcloud 授权配置文件')
    parser.add_argument('--synology-config', type=Path, help='服务端群晖 Drive 授权配置文件')
    parser.add_argument('--extra-origin', action='append', default=[])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--http', type=int, metavar='PORT')
    mode.add_argument('--export', metavar='FOLDER')
    args = parser.parse_args()
    args.cloud = None
    args.synology = None
    if args.synology_config:
        from archive_synology import SynologyArchive
        args.synology = json.loads(args.synology_config.read_text(encoding='utf-8'))
        SynologyArchive(args.synology)
    if args.nextcloud_config:
        from archive_nextcloud import NextcloudArchive
        args.cloud = json.loads(args.nextcloud_config.read_text(encoding='utf-8'))
        NextcloudArchive(args.cloud).close()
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
                    token=token, login=login, extra_origins=args.extra_origin,cloud=args.cloud,
                    synology=args.synology) as http:
            http.serve_forever()
    else:
        stdio(args)


if __name__ == '__main__':
    main()
