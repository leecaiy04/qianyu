"""Synology Drive archive access restricted to named folders in My Drive."""
from collections import deque
from http.client import HTTPException, HTTPSConnection
import hashlib
import hmac
import json
import secrets
from pathlib import PurePosixPath
import ssl
from time import sleep
from urllib.parse import urlencode

from archive_nextcloud import DEPENDENCIES, visible
import archive_profile as profile
from archive_tags import review

CONFIG_FILES = {'plan.json',profile.PROFILE}


class DriveError(ValueError):
    pass


class Drive:
    def __init__(self,config):
        self.cfg = config
        self.sid = None
        self.conn = None

    def request(self,api,method,version=1,**fields):
        if (api,method) not in {('API.Auth','login'),('API.Auth','logout'),
                               ('SynologyDrive.Files','list'),('FileStation.List','list')}:
            raise DriveError('未授权的群晖接口')
        if api!='API.Auth':
            fields = {k:json.dumps(v,ensure_ascii=False) for k,v in fields.items()}
        fields.update(api='SYNO.'+api,method=method,version=version)
        if self.sid:
            fields['_sid'] = self.sid
        return self.send('/webapi/entry.cgi',urlencode(fields),'application/x-www-form-urlencoded')

    def connect(self):
        if self.conn and self.conn.sock:
            return self.conn
        cfg = self.cfg
        ctx = ssl.create_default_context()
        if cfg.get('pin'):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        conn = HTTPSConnection(cfg['host'],cfg.get('port',5001),context=ctx,timeout=20)
        conn.connect()
        conn.auto_open = False  # Each new connection must pass the pin check.
        if cfg.get('pin') and not hmac.compare_digest(
                hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest(),cfg['pin']):
            conn.close()
            raise DriveError('群晖证书变更，已停止连接')
        self.conn = conn
        return conn

    def post(self,url,data,content_type,limit):
        conn = self.connect()
        headers = {'Content-Type':content_type}
        if self.sid:
            headers['Cookie'] = 'id='+self.sid
        try:
            conn.request('POST',url,data,headers)
            res = conn.getresponse()
            body = res.read(limit+1)
        except (OSError,HTTPException):
            conn.close()
            raise DriveError('群晖连接中断，请重新预览并核对配置') from None
        if res.status!=200 or len(body)>limit:
            conn.close()
            raise DriveError('群晖请求失败或响应过大')
        return body

    def send(self,url,data,content_type):
        body = self.post(url,data,content_type,16*1024*1024)
        try:
            reply = json.loads(body)
        except ValueError:
            raise DriveError('群晖未返回 JSON') from None
        if not reply.get('success'):
            raise DriveError('群晖接口返回错误 %s' % reply.get('error',{}).get('code'))
        return reply.get('data',{})

    def __enter__(self):
        try:
            data = self.request('API.Auth','login',6,account=self.cfg['account'],
                                passwd=self.cfg['password'],session='SynologyDrive',format='sid')
            if not data.get('sid'):
                raise DriveError('群晖未返回有效会话')
            self.sid = data['sid']
        except Exception:
            if self.conn:
                self.conn.close()
            raise
        return self

    def __exit__(self,*args):
        try:
            if self.sid:
                self.request('API.Auth','logout',6,session='SynologyDrive')
        except (OSError,DriveError):
            pass
        finally:
            self.sid = None
            if self.conn:
                self.conn.close()

    def listing(self,path):
        result = {}
        while True:
            data = self.request('SynologyDrive.Files','list',path=path,limit=250,
                                offset=len(result),show_hidden=True)
            before = len(result)
            for row in data['items']:
                name = row['name']
                if not name or name in ('.','..') or '/' in name or name in result or row['display_path']!=path+'/'+name:
                    raise DriveError('群晖目录发生变化或返回范围不符，请重新扫描')
                result[name] = {k:row.get(k) for k in ('file_id','type','version_id','modified_time','size')}
            if len(result)==data['total']:
                return result
            if len(result)<=before or len(result)>data['total']:
                raise DriveError('目录分页不完整，请重新扫描')

    def check_config_path(self,folder,name):
        if name not in CONFIG_FILES or folder not in (
                '/home/'+self.cfg['base']+'/'+n for n in self.cfg['folders']):
            raise DriveError('仅可访问授权目录下的签屿配置')

    def read_metadata(self,folder,name):
        self.check_config_path(folder,name)
        args = dict(api='SYNO.FileStation.Download',version=2,method='download',
                    path=json.dumps(folder+'/.qianyu/'+name,ensure_ascii=False),mode='download',_sid=self.sid)
        limit = 256*1024 if name==profile.PROFILE else 16*1024*1024
        data = self.post('/webapi/entry.cgi',urlencode(args),'application/x-www-form-urlencoded',limit)
        if not data.lstrip().startswith(b'{'):
            raise DriveError('群晖配置回读失败')
        return data

    def upload(self,folder,name,data,replace):
        self.check_config_path(folder,name)
        if self.cfg.get('write') is not True:
            raise DriveError('群晖仅允许预览')
        boundary = secrets.token_hex(20)
        fields = dict(path=folder+'/.qianyu',create_parents='true',overwrite='true' if replace else 'false')
        body = bytearray()
        for key,value in fields.items():
            body.extend(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' %
                         (boundary,key,value)).encode())
        body.extend(('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n'
                     'Content-Type: application/json\r\n\r\n' % (boundary,name)).encode())
        body.extend(data)
        body.extend(('\r\n--%s--\r\n' % boundary).encode())
        self.send('/webapi/entry.cgi?api=SYNO.FileStation.Upload&version=2&method=upload',
                  body,'multipart/form-data; boundary='+boundary)


class SynologyArchive:
    def __init__(self,config,progress=None):
        self.cfg = config
        self.drive = Drive(config)
        self.progress = progress
        self.scopes = config['folders']
        extensions = config['extensions']
        if (not isinstance(extensions,list) or not extensions or
                not all(isinstance(x,str) and x.isalnum() for x in extensions)):
            raise ValueError('请指定允许的群晖文件扩展名')
        self.extensions = {'.'+x.lower() for x in extensions}
        if (not isinstance(self.scopes,list) or not self.scopes or
                not all(isinstance(n,str) and visible(n) and n not in DEPENDENCIES for n in self.scopes)):
            raise ValueError('群晖授权目录无效')
        base = config['base']
        if not isinstance(base,str) or not all(visible(n) and n not in DEPENDENCIES for n in base.split('/')):
            raise ValueError('群晖父目录无效')
        self.base = '/mydrive/'+base+'/'
        self.fs_base = '/home/'+base+'/'

    def resolve(self,folder):
        if not isinstance(folder,str) or folder not in self.scopes:
            raise ValueError('请指定授权清单中的一个群晖目录')
        return self.base+folder

    def browse(self,folder='.',offset=0):
        if folder!='.' or type(offset) is not int or offset<0:
            raise DriveError('只可列出授权清单，folder 请填点号')
        entries = self.drive.listing(self.base.rstrip('/'))
        names = [f for f in self.scopes if f in entries and entries[f]['type']=='dir']
        return dict(scope=self.cfg['base'],folders=names[offset:offset+50],total=len(names))

    def metadata(self,folder):
        self.resolve(folder)
        parent = self.fs_base+folder
        rows = self.drive.request('FileStation.List','list',folder_path=parent,limit=0,
                                  filetype='dir',filter='.qianyu')
        if not any(f['name']=='.qianyu' and f['path']==parent+'/.qianyu' and f['isdir'] for f in rows['files']):
            return None,None,None
        raw = self.drive.read_metadata(parent,profile.PROFILE)
        return profile.decode(raw,self.drive.read_metadata(parent,'plan.json'))

    def organize(self,folder,**options):
        target = self.resolve(folder)
        if options.get('inspect') is not None or not options.get('workflow') or options.get('mode') not in ('preview','confirm'):
            raise DriveError('群晖只支持按路径预览和确认')
        if options['mode']=='confirm' and self.cfg.get('write') is not True:
            raise DriveError('群晖仅允许预览')
        files, skipped, marker = self.scan(folder)
        state = self.metadata(folder)
        if marker != bool(state[0]):
            raise DriveError('Drive 和 File Station 中的 .qianyu 状态不一致，已保留原配置')
        def verify():
            if self.scan(folder)!=(files,skipped,marker) or self.metadata(folder)[2]!=state[2]:
                raise DriveError('确认期间目录发生变化，请重新预览')
        summary,data,settings = review(PurePosixPath(target),'群晖 Drive'+target,
            ['synology',target],files,skipped,*state,verify=verify,**options)
        summary.update(folder=folder,scope=self.cfg['base'])
        if data is not None:
            parent = self.fs_base+folder
            raw = profile.encode(data,settings)
            for key,content in [('plan.json',data),(profile.PROFILE,raw)]:
                if key==profile.PROFILE and state[0] and self.drive.read_metadata(parent,key)!=state[2]:
                    raise DriveError('分类方案发生变化，已停止写入')
                self.drive.upload(parent,key,content,bool(state[0]))
                # File Station may briefly return a stale response after upload.
                for delay in (0,0.25,1):
                    if delay:
                        sleep(delay)
                    if self.drive.read_metadata(parent,key)==content:
                        break
                else:
                    raise DriveError('云端配置回读不一致，暂停写入，请检查 .qianyu/'+key)
            if self.metadata(folder)[2]!=raw:
                raise DriveError('签屿配置校验不通过，请核对云端配置')
            summary.update(written=True,plan=folder+'/.qianyu/plan.json',profile=profile.PROFILE)
        return summary

    def scan(self,folder):
        target = self.resolve(folder)
        queue = deque([''])
        entries, skipped = {},[]
        marker = False
        visited = 0
        while queue:
            prefix = queue.popleft()
            records = self.drive.listing((target+'/'+prefix).rstrip('/'))
            visited += 1
            if self.progress and visited%50==0:
                self.progress('已检查 %d 个目录，找到 %d 份文档' % (visited,len(entries)))
            if '.qianyu' in records:
                if prefix:
                    skipped.append(prefix[:-1])
                    continue
                if records['.qianyu']['type']!='dir':
                    raise DriveError('已有同名文件 .qianyu')
                marker = True
            for name,item in records.items():
                if not visible(name):
                    continue
                path = prefix+name
                if item['type']=='dir':
                    if name in DEPENDENCIES:
                        skipped.append(path)
                    else:
                        queue.append(path+'/')
                elif item['type']=='file' and PurePosixPath(name).suffix.lower() in self.extensions:
                    identifier = item['file_id']
                    if not isinstance(identifier,str) or not identifier.isdecimal():
                        raise DriveError('群晖文件标识无效')
                    entries[path] = (identifier,item['version_id'],item['modified_time'],item['size'])
        return entries,sorted(skipped),marker
