import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

from ai_client import McpClient
from archive_mcp import server
from archive_tags import classify, export
from prepare_import import validate_plan


class Archive(unittest.TestCase):
    def tags(self, path):
        return {hit['name'] for hit in classify(path)['matches']}

    def test_semantics(self):
        self.assertEqual(self.tags(r'中央预算内\20251203要素支付\可行性研究批复送审稿V1.2.pdf'),
                         {'中央预算内','2025-12-03','要素支付','可研','批复','送审稿','v1.2'})
        self.assertEqual(self.tags('两重/20240101初稿v1/2024年2月29日初设定稿V2.docx'),
                         {'两重','2024-02-29','初步设计','定稿','v2'})
        self.assertEqual(self.tags('xxxxv1.doc'), {'v1'})
        self.assertEqual(self.tags('20250229未定稿.pdf'), set())
        hit = classify('初稿/定稿送审稿第3版.pdf')
        self.assertEqual([i['name'] for i in hit['matches']], ['v3'])
        self.assertEqual(len(hit['conflicts']), 1)

    def test_stdio(self):
        payload = dict(jsonrpc='2.0', id=1, method='tools/call',
                       params=dict(name='preview_tags', arguments=dict(paths=['可研.pdf'])))
        reply = subprocess.check_output([sys.executable, str(Path(__file__).with_name('archive_mcp.py'))],
                                        input=json.dumps(payload).encode()+b'\n')
        self.assertEqual(json.loads(json.loads(reply)['result']['content'][0]['text'])['matched'], 1)

    def test_http_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, out = Path(tmp)/'库', Path(tmp)/'计划'
            path = '甲/20251203要素支付/可研批复v1.pdf'
            (root/path).parent.mkdir(parents=True)
            (root/path).write_bytes(b'untouched')
            (root/'甲/.qianyu').mkdir()
            (root/'甲/.qianyu/定稿.txt').touch()
            (root/'甲二').mkdir()
            (root/'甲二/合同.txt').touch()
            for scope in ('../', '/etc', '.qianyu', '甲/..'):
                with self.assertRaises(ValueError):
                    export(root, out, scope)
            with self.assertRaises(ValueError):
                export(root, root/'计划')
            with server(0, root, out) as srv:
                thread = Thread(target=srv.serve_forever)
                thread.start()
                try:
                    client = McpClient('http://127.0.0.1:%d/mcp' % srv.server_port, '')
                    self.assertEqual(set(client.discover(lambda:False)), {'preview_tags','export_plan'})
                    result = json.loads(client.call('export_plan', dict(folder='甲')))
                finally:
                    srv.shutdown()
                    thread.join()
            self.assertEqual(result['scanned'], 1)
            plan = json.loads(Path(result['plan']).read_text(encoding='utf8'))
            self.assertEqual(validate_plan(plan), ({}, {path:{'2025-12-03','要素支付','可研','批复','v1'}}))
            self.assertEqual((root/path).read_bytes(), b'untouched')
