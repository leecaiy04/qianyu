from base64 import b64encode
from collections import defaultdict
from http.client import HTTPSConnection
from pathlib import PurePosixPath
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

from cloud import FILENAME, MAX_BYTES, encode, valid_path


DAV = '{DAV:}'
OC = '{http://owncloud.org/ns}'
NC = '{http://nextcloud.org/ns}'


def address(config):
    url = urlsplit(config['server'])
    if (url.scheme != 'https' or not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or not config['user'] or ':' in config['user']
            or '/' in config['user'] or not valid_path(config['user'])):
        raise ValueError('请填写 HTTPS 站点根地址和 Nextcloud 用户 ID。')
    return url


class WebDAV:
    def __init__(self, config, password, stop):
        self.url = address(config)
        self.stop = stop
        if not password:
            raise ValueError('请在同步设置中输入本次会话的应用密码。')
        self.auth = 'Basic ' + b64encode((config['user'] + ':' + password).encode()).decode('ascii')
        self.prefix = quote(unquote(self.url.path.rstrip('/'))) + '/remote.php/dav/'
        self.files = 'files/' + config['user'] + '/'
        self.folder = self.files + config['remote'] + '/'
        self.documents = self.files + config['documents']
        self.connection = None

    def close(self):
        if self.connection:
            self.connection.close()
            self.connection = None

    def request(self, method, path, accepted, data=None, **headers):
        if self.stop():
            raise InterruptedError('已暂停同步')
        headers['Authorization'] = self.auth
        for attempt in range(2):
            if not self.connection:
                self.connection = HTTPSConnection(self.url.hostname,self.url.port,timeout=10)
            try:
                self.connection.request(method,self.prefix + quote(path),data,headers)
                response = self.connection.getresponse()
                break
            except ConnectionError:
                self.close()
                if attempt or method not in ('GET','PROPFIND') or self.stop():
                    raise
        content = response.read(MAX_BYTES+1)
        if response.status not in accepted:
            message = {401:'应用密码或用户 ID 不正确',403:'没有访问权限',404:'未找到远程目录或文件',
                       409:'远程目录不存在或标签冲突',429:'请求过于频繁'}.get(response.status,'请检查服务器和路径')
            raise OSError('Nextcloud %s %d：%s' % (method,response.status,message))
        if len(content)>MAX_BYTES:
            raise ValueError('服务器响应超过 16 MiB。')
        return response.status,content

    def props(self, path, properties, missing=False):
        xml = ('<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns" xmlns:nc="http://nextcloud.org/ns">'
               '<d:prop>' + properties + '</d:prop></d:propfind>').encode()
        status,content = self.request('PROPFIND',path,(207,404) if missing else (207,),xml,
                                      Depth='1',**{'Content-Type':'application/xml; charset=utf-8'})
        if status == 404:
            return None
        if b'<!' in content or b'\0' in content:
            raise ValueError('无效的 WebDAV 响应。')
        tree = ElementTree.fromstring(content)
        if tree.tag != DAV+'multistatus':
            raise ValueError('服务器未返回 WebDAV 数据。')
        rows = {}
        for item in tree.findall(DAV+'response'):
            href = unquote(urlsplit(item.findtext(DAV+'href','')).path).rstrip('/')
            if not href.endswith('/'+path.rstrip('/')) and href.rsplit('/',1)[0].endswith('/'+path.rstrip('/')):
                values = {}
                for propstat in item.findall(DAV+'propstat'):
                    if ' 200 ' in propstat.findtext(DAV+'status',''):
                        values.update({node.tag:node for node in propstat.find(DAV+'prop')})
                rows[href.rsplit('/',1)[-1]] = values
        return rows

    def names(self):
        rows = self.props(self.folder,'<d:resourcetype/>',True)
        if rows is None:
            current = self.files
            if self.folder == self.documents + '/.qianyu/sync/':
                current = self.documents + '/'
                self.props(current,'<d:resourcetype/>')
            for part in self.folder[len(current):].strip('/').split('/'):
                current += part + '/'
                self.request('MKCOL',current,(201,405))
            rows = self.props(self.folder,'<d:resourcetype/>')
        return {name for name in rows if FILENAME.fullmatch(name)}

    def read(self, name):
        return self.request('GET',self.folder + name,(200,))[1]

    def write(self, name, content):
        status,_ = self.request('PUT',self.folder + name,(201,204,412),content,
                                **{'Content-Type':'application/json','If-None-Match':'*'})
        if status == 412 and self.read(name) != content:
            raise ValueError('服务器已有同名且内容不同的记录。')

    def catalog(self):
        tags = self.props('systemtags/', '<oc:display-name/><oc:can-assign/><oc:user-visible/>')
        return {values[OC+'display-name'].text:identifier for identifier,values in tags.items()
                if identifier.isdecimal() and OC+'display-name' in values and all(
                    field in values and values[field].text == 'true' for field in (OC+'can-assign',OC+'user-visible'))}

    def reconcile(self, library, previous):
        folders = defaultdict(dict)
        for row in library.db.execute('SELECT path FROM files WHERE missing=0'):
            path = PurePosixPath(row[0])
            if valid_path(row[0]):
                folders[str(path.parent)][path.name] = set()
        for path,name in library.db.execute('''SELECT path,name FROM links JOIN files ON file=files.id
                                             JOIN tags ON tag=tags.id WHERE missing=0'''):
            item = PurePosixPath(path)
            if valid_path(path):
                folders[str(item.parent)][item.name].add(name)
        state = previous.copy()
        changes = []
        catalog = None
        for folder,files in folders.items():
            remote = self.documents + ('/' + folder if folder != '.' else '') + '/'
            entries = self.props(remote,'<oc:fileid/><nc:system-tags/>',missing=folder!='.') or {}
            for filename,local in files.items():
                if filename not in entries:
                    continue
                fields = entries[filename]
                if OC+'fileid' not in fields or NC+'system-tags' not in fields:
                    raise ValueError('服务器不支持读取原生系统标签，已停止标签互通。')
                identifier = fields[OC+'fileid'].text
                if not identifier or not identifier.isdecimal():
                    continue
                path = str(PurePosixPath(folder) / filename)
                nodes = fields[NC+'system-tags'].findall(NC+'system-tag')
                web = {node.text:node.get(OC+'id') for node in nodes if node.text and len(node.text)<=120
                       and node.get(OC+'can-assign')=='true' and node.get(OC+'user-visible')=='true'
                       and node.get(OC+'id','').isdecimal()}
                before = set(previous.get(identifier,[]))
                desired = (local & set(web)) | ((set(web) | local) - before)
                for tag in sorted(desired - web.keys()):
                    if catalog is None:
                        catalog = self.catalog()
                    if tag not in catalog:
                        self.request('POST','systemtags/',(201,409),encode({'name':tag,'userVisible':True,
                                     'userAssignable':True}),**{'Content-Type':'application/json'})
                        catalog = self.catalog()
                    if tag not in catalog:
                        raise ValueError('无法分配同名系统标签：' + tag)
                    self.request('PUT','systemtags-relations/files/'+identifier+'/'+catalog[tag],(201,204),b'')
                for tag in sorted(web.keys() - desired):
                    self.request('DELETE','systemtags-relations/files/'+identifier+'/'+web[tag],(204,404))
                changes.extend((path,tag,tag in desired) for tag in sorted(desired ^ local))
                if desired:
                    state[identifier] = sorted(desired)
                else:
                    state.pop(identifier,None)
        return changes,state
