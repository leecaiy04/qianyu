import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from ai_client import McpClient, endpoint, new_api, models


class MockService(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.calls.append((self.path,self.headers,None))
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(b'{"data":[{"id":"demo"},{"id":"alpha"},{"id":"demo"},{}]}')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.calls.append((self.path,self.headers,body))
        method = body.get('method')
        self.send_response(202 if method=='notifications/initialized' else 200)
        if not method:
            reply = {'choices':[{'message':{'content':'{"summary":"记录","tags":["项目"]}'}}]}
        else:
            results = {
                'initialize':{'protocolVersion':'2025-06-18','capabilities':{'tools':{}}},
                'tools/list':{'tools':[{'name':'echo','inputSchema':{'type':'object'}}]},
                'tools/call':{'content':[{'type':'text','text':'完成'}]}
            }
            reply = dict(jsonrpc='2.0',id=body.get('id'),result=results.get(method))
        if method=='initialize':
            self.send_header('Mcp-Session-Id','mock-id')
        stream = method=='tools/call'
        self.send_header('Content-Type','text/event-stream' if stream else 'application/json')
        self.end_headers()
        if method!='notifications/initialized':
            data = json.dumps(reply).encode()
            self.wfile.write(b'data: '+data+b'\n\n' if stream else data)


class Clients(unittest.TestCase):
    def test_services(self):
        with HTTPServer(('127.0.0.1',0),MockService) as server:
            server.calls = []
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                base = 'http://127.0.0.1:%d' % server.server_port
                answer = new_api(base+'/v1','demo','sample-a','摘要','样本')
                self.assertEqual(answer['tags'],['项目'])
                client = McpClient(base+'/mcp','sample-b')
                self.assertIn('echo',client.discover(lambda:False))
                with self.assertRaises(ValueError):
                    client.call('unknown',{})
                self.assertEqual(client.call('echo',{'value':'样本'}),'完成')
                self.assertEqual(len(server.calls),5)
                self.assertEqual(server.calls[0][0],'/v1/chat/completions')
                self.assertEqual(server.calls[0][1]['Authorization'],'Bearer sample-a')
                for path,headers,body in server.calls[1:]:
                    self.assertEqual(path,'/mcp')
                    self.assertEqual(headers['Authorization'],'Bearer sample-b')
                    if body['method']!='initialize':
                        self.assertEqual(headers['Mcp-Session-Id'],'mock-id')
                self.assertEqual(server.calls[-1][2]['params']['arguments'],{'value':'样本'})
                for url in (base,base+'/v1/'):
                    self.assertEqual(models(url,'sample-a'),['alpha','demo'])
                    self.assertEqual(server.calls[-1][0],'/v1/models')
                    self.assertEqual(server.calls[-1][1]['Authorization'],'Bearer sample-a')
            finally:
                server.shutdown()
                thread.join()

    def test_addresses(self):
        for invalid in ('http://example.invalid','https://user@example.invalid','https://example.invalid/?key=bad'):
            with self.assertRaises(ValueError):
                endpoint(invalid)
