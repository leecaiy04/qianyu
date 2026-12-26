import json
from http.client import HTTPConnection, HTTPSConnection
from urllib.parse import urlsplit

REMOTE_TOOLS = ('nextcloud_', 'synology_')


def endpoint(address):
    url = urlsplit(address)
    local = url.hostname in ('localhost', '127.0.0.1', '::1')
    if (not url.hostname or url.username is not None or url.query or url.fragment or
            not (url.scheme == 'https' or (local and url.scheme == 'http'))):
        raise ValueError('请使用 HTTPS 地址，不要包含账号、查询参数或片段。本机可用 HTTP。')
    if url.port == 0:
        raise ValueError('端口无效')
    return url


def post(address, token, payload, headers=None, prompt=None, progress=None):
    url = endpoint(address)
    transport = HTTPSConnection if url.scheme == 'https' else HTTPConnection
    remote = (isinstance(payload,dict) and payload.get('method')=='tools/call' and
              str(payload.get('params',{}).get('name','')).startswith(REMOTE_TOOLS))
    connection = transport(url.hostname, url.port, timeout=1800 if remote else 45)
    fields = {'Content-Type':'application/json', 'Accept':'application/json'}
    fields.update(headers or {})
    if token:
        fields['Authorization'] = 'Bearer ' + token
    try:
        if payload is None:
            connection.request('GET', url.path or '/', headers=fields)
        else:
            connection.request('POST', url.path or '/', json.dumps(payload).encode(), fields)
        response = connection.getresponse()
        if response.status not in (200,202,204):
            raise ValueError('服务返回 HTTP %d，请检查地址、密钥和权限。' % response.status)
        session = response.getheader('Mcp-Session-Id')
        if response.status in (202,204):
            return {},session
        limit = 2000000
        if payload is not None and response.headers.get_content_type() == 'text/event-stream':
            parts = []
            while limit > 0:
                line = response.readline(limit+1)
                limit -= len(line)
                if not line or limit < 0:
                    break
                if line.startswith(b'data:'):
                    parts.append(line[5:].strip())
                elif not line.strip() and parts:
                    event = json.loads(b'\n'.join(parts))
                    parts.clear()
                    if (progress and isinstance(event,dict) and event.get('method')=='notifications/progress'
                            and isinstance(event.get('params'),dict)):
                        update = event['params']
                        if update.get('progressToken')==payload.get('params',{}).get('_meta',{}).get('progressToken'):
                            progress(str(update.get('message',''))[:160])
                        continue
                    if (prompt and isinstance(event,dict) and event.get('method')=='elicitation/create'
                            and 'id' in event):
                        params = event.get('params',{})
                        schema = params.get('requestedSchema',{})
                        accepted = (schema.get('properties',{}).get('approve',{}).get('type')=='boolean'
                                    and prompt(str(params.get('message',''))))
                        answer = dict(action='accept',content=dict(approve=True)) if accepted else dict(action='decline')
                        post(address,token,dict(jsonrpc='2.0',id=event['id'],result=answer),headers)
                        continue
                    if isinstance(event,dict) and event.get('id') == payload.get('id'):
                        return event,session
            raise ValueError('MCP 事件流未返回匹配的结果')
        raw = response.read(limit+1)
        if len(raw)>limit:
            raise ValueError('服务响应过大')
        return json.loads(raw),session
    finally:
        connection.close()


def api_base(address):
    base = address.rstrip('/')
    endpoint(base)
    if not base.endswith('/v1'):
        base += '/v1'
    return base


def models(address, token):
    result,_ = post(api_base(address)+'/models',token,None)
    rows = result.get('data') if isinstance(result,dict) else None
    if isinstance(rows,list):
        names = sorted({row['id'].strip() for row in rows if isinstance(row,dict)
                        and isinstance(row.get('id'),str) and row['id'].strip()},key=str.casefold)
        if names:
            return names
    raise ValueError('未取得可用模型，请检查密钥权限或手填模型名')


def new_api(address, model, token, instruction, text, tags_only=False, batch_count=0):
    base = api_base(address)
    messages = [dict(role='system',content=instruction),dict(role='user',content=text)]
    result,_ = post(base+'/chat/completions',token,dict(model=model,messages=messages,
                    stream=False,max_tokens=max(512,min(4096,batch_count*128))))
    try:
        content = result['choices'][0]['message']['content'].strip()
        if content.startswith('```') and content.endswith('```'):
            content = content.partition('\n')[2][:-3]
        data = json.loads(content)
        if batch_count:
            if isinstance(data,dict) and isinstance(data.get('results'),list):
                return data
            raise ValueError()
        if tags_only and isinstance(data,dict) and isinstance(data.get('tags'),list):
            return data
        if not tags_only and isinstance(data,dict) and isinstance(data.get('summary'),str):
            return data
    except (KeyError,IndexError,TypeError,ValueError,AttributeError):
        pass
    if batch_count:
        raise ValueError('模型未返回 results 数组')
    raise ValueError('模型未返回标签数组' if tags_only else '模型未返回包含 summary 的 JSON 对象')


class McpClient:
    def __init__(self, address, token, prompt=None, progress=None):
        self.prompt = prompt
        self.progress = progress
        self.address = address
        self.token = token
        self.headers = {'Accept':'application/json, text/event-stream'}
        self.number = 0
        self.tools = {}

    def request(self, method, params, notify=False):
        payload = dict(jsonrpc='2.0',method=method,params=params)
        if not notify:
            self.number += 1
            payload['id'] = self.number
        reply,session = post(self.address,self.token,payload,self.headers,self.prompt,self.progress)
        if notify:
            return
        if (not isinstance(reply,dict) or reply.get('id')!=self.number or
                reply.get('jsonrpc')!='2.0' or not isinstance(reply.get('result'),dict)):
            raise ValueError('MCP 请求失败：'+method)
        if method=='initialize' and session:
            self.headers['Mcp-Session-Id'] = session
        return reply['result']

    def discover(self, stop):
        capabilities = {'elicitation':{}} if self.prompt else {}
        info = self.request('initialize',dict(protocolVersion='2025-06-18',capabilities=capabilities,
                            clientInfo=dict(name='qianyu',version='1.5.1')))
        version = info.get('protocolVersion')
        if version not in ('2025-03-26','2025-06-18','2025-11-25'):
            raise ValueError('MCP 协议版本不支持')
        self.headers['MCP-Protocol-Version'] = version
        self.request('notifications/initialized',{},True)
        params = {}
        for page in range(10):
            if stop():
                return {}
            result = self.request('tools/list',params)
            for tool in result['tools']:
                self.tools[tool['name']] = tool
            if not result.get('nextCursor'):
                break
            params = {'cursor':result['nextCursor']}
        return self.tools

    def call(self, name, arguments):
        if name not in self.tools or not isinstance(arguments,dict):
            raise ValueError('请选择服务提供的工具，并填写 JSON 对象')
        params = dict(name=name,arguments=arguments)
        if name.startswith(REMOTE_TOOLS):
            params['_meta'] = dict(progressToken=self.number+1)
        result = self.request('tools/call',params)
        if result.get('isError'):
            if name.startswith(REMOTE_TOOLS):
                service = '群晖 Drive' if name.startswith('synology_') else 'Nextcloud'
                for item in result.get('content',[]):
                    if isinstance(item,dict) and item.get('type')=='text':
                        raise ValueError(service+' 工具执行失败，'+str(item.get('text',''))[:240])
            raise ValueError('MCP 工具执行失败，请检查参数')
        if 'structuredContent' in result:
            return json.dumps(result['structuredContent'],ensure_ascii=False,indent=2)
        return '\n'.join(item['text'] for item in result.get('content',[]) if item.get('type')=='text')
