"""Manual GitHub updates. Each transfer has its own proxy and TLS settings."""
import hashlib
from http.client import HTTPSConnection
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.error import HTTPError
from urllib.request import (HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request,
                            build_opener)

from app_version import RELEASES_URL, RELEASE_URL, VERSION

MAX_PACKAGE = 256 * 1024 * 1024
PROXY_MODES = ('system', 'direct', 'http', 'socks5')


def proxy_url(mode, address=''):
    """Return a local preference without credentials, paths or URL parameters."""
    if mode in ('system', 'direct'):
        return mode
    error = '请填写有效的代理地址和端口，例如 127.0.0.1:7890'
    value = address.strip()
    if mode not in ('http', 'socks5') or re.search(r'[\s@?#\\%]', value):
        raise ValueError(error)
    try:
        parts = urlsplit(value if '://' in value else mode+'://'+value)
        host, port = parts.hostname, parts.port
        if (parts.scheme != mode or not host or not port or parts.path not in ('', '/')
                or not re.fullmatch(r'(?:\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9.-]+):[0-9]{1,5}',parts.netloc)):
            raise ValueError
        if ':' in host:
            host = '[%s]' % ipaddress.IPv6Address(host)
        elif not re.fullmatch(r'[a-zA-Z0-9.-]+',host) or len(host)>253 or any(
                not label or label.startswith('-') or label.endswith('-') or len(label)>63
                for label in host.split('.')):
            raise ValueError
        elif re.fullmatch('[0-9.]+',host):
            ipaddress.IPv4Address(host)
    except ValueError:
        raise ValueError(error) from None
    return '%s://%s:%d' % (mode,host,port)


def _socks_connect(proxy, target, timeout):
    """SOCKS5 CONNECT with remote DNS. Only the proxy is resolved locally."""
    sock = socket.create_connection(proxy, timeout)
    def read(size):
        data = bytearray()
        while len(data) < size:
            part = sock.recv(size-len(data))
            if not part:
                raise OSError('SOCKS5 代理连接中断')
            data.extend(part)
        return data
    try:
        sock.sendall(b'\x05\x01\x00')
        if read(2) != b'\x05\x00':
            raise OSError('SOCKS5 代理拒绝免认证连接')
        host = target[0].encode('idna')
        sock.sendall(b'\x05\x01\x00\x03'+bytes([len(host)])+host+target[1].to_bytes(2,'big'))
        version, status, reserved, kind = read(4)
        if (version,status,reserved) != (5,0,0) or kind not in (1,3,4):
            raise OSError('SOCKS5 代理连接失败')
        size = read(1)[0] if kind == 3 else (4 if kind == 1 else 16)
        read(size+2)
        return sock
    except Exception:
        sock.close()
        raise


class _ProxyHTTPS(HTTPSHandler):
    def __init__(self, proxy):
        super().__init__()
        self.proxy = proxy

    def https_open(self, request):
        # Explicit proxies must not be bypassed by NO_PROXY or system settings.
        if self.proxy.scheme == 'http':
            request.set_proxy(self.proxy.netloc, 'http')
            return super().https_open(request)
        def connect(host, **options):
            connection = HTTPSConnection(host, **options)
            proxy = (self.proxy.hostname,self.proxy.port)
            connection._create_connection = lambda target,timeout,*args: _socks_connect(proxy,target,timeout)
            return connection
        return self.do_open(connect,request)


def _validate_url(url):
    parts = urlsplit(url)
    if (parts.scheme != 'https' or parts.port not in (None,443) or parts.username is not None
            or not (parts.hostname in ('api.github.com','github.com')
                    or (parts.hostname or '').endswith('.githubusercontent.com'))):
        raise ValueError('更新地址不属于 GitHub，已停止连接')


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_url(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def _open(url, proxy, timeout, accept):
    _validate_url(url)
    handlers = [_Redirect()]
    if proxy != 'system':
        handlers.append(ProxyHandler({}))
        if proxy != 'direct':
            mode, _, address = proxy.partition('://')
            handlers.append(_ProxyHTTPS(urlsplit(proxy_url(mode,address))))
    request = Request(url,headers={'Accept':accept,'User-Agent':'Qianyu'})
    try:
        return build_opener(*handlers).open(request,timeout=timeout)
    except HTTPError as error:
        error.close()
        if error.code == 429 or (error.code == 403 and error.headers.get('X-RateLimit-Remaining') == '0'):
            raise ValueError('GitHub 请求次数已达上限，请稍后重试或更换连接方式') from None
        raise


def version_key(value):
    match = re.fullmatch(r'v?([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})', str(value))
    return tuple(map(int, match.groups())) if match else (0, 0, 0)


def check(timeout=12, package=None, proxy='system'):
    if package is None:
        package = 'windows' if sys.platform == 'win32' else (
            'amd64' if getattr(sys, 'frozen', False) else 'all')
    with _open(RELEASES_URL,proxy,timeout,'application/vnd.github+json') as response:
        data = response.read(4000001)
    if len(data) > 4000000:
        raise ValueError('发布列表过大')
    best = (0, 0, 0)
    result = None
    for item in json.loads(data):
        if not isinstance(item, dict) or item.get('draft'):
            continue
        tag = item.get('tag_name', '')
        key = version_key(tag)
        if key <= best:
            continue
        version = tag.lstrip('v')
        file = ('Qianyu-%s-windows-x64.exe' % version if package == 'windows'
                else 'qianyu_%s_%s.deb' % (version, package))
        asset = next((a for a in item.get('assets', []) if a.get('name') == file
                      and a.get('state') == 'uploaded'),None)
        if not asset:
            continue
        best = key
        result = dict(latest=version, newer=key > version_key(VERSION),
                      url=RELEASE_URL+'/tag/'+tag, prerelease=bool(item.get('prerelease')),
                      download=RELEASE_URL+'/download/'+tag+'/'+file, file=file,
                      size=asset.get('size'), digest=asset.get('digest'))
    if not result:
        raise ValueError('未找到适用的桌面安装包')
    return result


def download(release, destination, proxy='system', stop=lambda:False, progress=lambda percent:None):
    """Stream to the destination volume. Never expose a partial or unverified installer."""
    size = release.get('size')
    digest = release.get('digest')
    if (type(size) is not int or not 0 < size <= MAX_PACKAGE or not isinstance(digest,str)
            or not re.fullmatch('sha256:[a-f0-9]{64}',digest)):
        raise ValueError('无法核验安装包，请查看发布页')
    hasher = hashlib.sha256()
    count, percent = 0, -1
    temporary = None
    try:
        with _open(release['download'],proxy,20,'application/octet-stream') as response:
            with tempfile.NamedTemporaryFile(dir=str(Path(destination).parent),prefix='.qianyu-',
                                             suffix='.part',delete=False) as output:
                temporary = Path(output.name)
                while not stop():
                    chunk = response.read(min(128*1024,size-count+1))
                    if not chunk:
                        break
                    count += len(chunk)
                    if count > size:
                        raise ValueError('安装包大小不符')
                    output.write(chunk)
                    hasher.update(chunk)
                    current = count*100//size
                    if current != percent:
                        percent = current
                        progress(percent)
        if stop():
            raise InterruptedError('下载已取消')
        if count != size or 'sha256:'+hasher.hexdigest() != digest:
            raise ValueError('安装包不完整或 SHA-256 校验失败')
        os.replace(temporary,destination)
        temporary = None
        return str(destination)
    finally:
        if temporary is not None:
            temporary.unlink()
