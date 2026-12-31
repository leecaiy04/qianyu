import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request

from updater import (_open, _Redirect, _socks_connect, check, download, proxy_url,
                     version_key)


class Updates(unittest.TestCase):
    def test_version_order(self):
        self.assertGreater(version_key('v1.10.0'), version_key('1.9.9'))
        self.assertEqual(version_key('alpha'), (0, 0, 0))

    def test_latest_non_draft_release(self):
        body = b'''[
          {"draft": true, "tag_name": "v9.0.0"},
          {"draft": false, "tag_name": "v1.10.0", "assets":[{"name":"qianyu_1.10.0_all.deb","state":"uploaded"}], "html_url": "https://example.invalid/new"},
          {"draft": false, "tag_name": "v1.9.8", "name": "Old"}
        ]'''
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, limit): return body
        with patch('updater._open', return_value=Response()) as opened:
            with patch('updater.VERSION', '1.9.9'):
                result = check(package='all')
            with patch('updater.VERSION', '1.10.0'):
                self.assertFalse(check(package='all')['newer'])
            self.assertEqual(opened.call_args[0][1], 'system')
            with self.assertRaises(ValueError):
                check(package='windows')
        self.assertEqual((result['latest'],result['newer'],result['url']),
                         ('1.10.0',True,'https://github.com/leecaiy04/qianyu/releases/tag/v1.10.0'))

    def test_proxy_settings(self):
        self.assertEqual(proxy_url('system','not used'),'system')
        self.assertEqual(proxy_url('direct','not used'),'direct')
        self.assertEqual(proxy_url('http',' localhost:7890 '),'http://localhost:7890')
        self.assertEqual(proxy_url('socks5','socks5://[::1]:1080/'),'socks5://[::1]:1080')
        for item in ('localhost','localhost:0','localhost:65536','user:pass@localhost:8080',
                     'http://proxy:80/path','proxy:80?secret','https://proxy:443',
                     'socks5://localhost:1080','bad host:80','proxy:8\n0','[::1]oops:80'):
            with self.subTest(item=item), self.assertRaises(ValueError):
                proxy_url('http',item)

    def test_update_only_proxy_and_redirect(self):
        url='https://api.github.com/repos/leecaiy04/qianyu/releases'
        with patch.dict(os.environ,{'no_proxy':'*','https_proxy':'http://env.example:88'}):
            with patch('http.client.HTTPSConnection.connect',side_effect=OSError('offline'),autospec=True) as connect:
                for route in ('http://proxy.example:7890','direct','system'):
                    with self.assertRaises(OSError):
                        _open(url,route,5,'application/json')
                    conn=connect.call_args[0][0]
                    if route.startswith('http:'):
                        self.assertEqual((conn.host,conn.port,conn._tunnel_host),
                                         ('proxy.example',7890,'api.github.com'))
                    else:
                        self.assertEqual(conn.host,'api.github.com')
        redirect=_Redirect()
        req=Request(url)
        for bad in ('http://github.com/a','https://github.com.example.org/','https://foo@github.com/'):
            with self.assertRaises(ValueError):
                redirect.redirect_request(req,None,302,'',{},bad)
        target='https://release-assets.githubusercontent.com/a?b=1'
        self.assertEqual(redirect.redirect_request(req,None,302,'',{},target).full_url,target)

    def test_socks5_routes_dns_through_proxy(self):
        sock=Mock()
        sock.recv.side_effect=[b'\x05',b'\x00',b'\x05\x00\x00\x01',bytes(6)]
        proxy=('localhost',1080)
        with patch('socket.create_connection',return_value=sock) as connect:
            self.assertIs(_socks_connect(proxy,('github.com',443),5),sock)
            connect.assert_called_once_with(proxy,5)
        self.assertEqual(sock.sendall.call_args[0][0],b'\x05\x01\x00\x03\x0agithub.com\x01\xbb')
        sock.recv.side_effect=[b'\x05\xff']
        with patch('socket.create_connection',return_value=sock), self.assertRaises(OSError):
            _socks_connect(proxy,('github.com',443),5)
        sock.close.assert_called_once()

    def test_rate_limit(self):
        error=HTTPError('https://api.github.com/',403,'Forbidden',{'X-RateLimit-Remaining':'0'},None)
        with patch('urllib.request.OpenerDirector.open',side_effect=error), self.assertRaisesRegex(ValueError,'次数'):
            check()

    def test_verified_download_only(self):
        payload=b'a'*150000
        info=dict(download='https://github.com/example',size=len(payload),
                  digest='sha256:'+hashlib.sha256(payload).hexdigest())
        proxy='socks5://localhost:1080'
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'package.deb'
            target.write_bytes(b'original')
            for body in (b'',payload+b'x',payload[:-1]+b'x'):
                with patch('updater._open',return_value=io.BytesIO(body)), self.assertRaises(ValueError):
                    download(info,target,proxy)
            steps=[]
            with patch('updater._open',return_value=io.BytesIO(payload)), self.assertRaises(InterruptedError):
                download(info,target,proxy,lambda:bool(steps),steps.append)
            self.assertEqual(target.read_bytes(),b'original')
            self.assertEqual(list(Path(folder).iterdir()),[target])
            with patch('updater._open',return_value=io.BytesIO(payload)) as opened:
                download(info,target,proxy,progress=steps.append)
                self.assertEqual(opened.call_args[0][1],proxy)
            self.assertEqual(steps[-1],100)
            self.assertEqual(target.read_bytes(),payload)
            with patch('updater._open') as opened, self.assertRaises(ValueError):
                download(dict(info,digest=None),target,proxy)
            opened.assert_not_called()
