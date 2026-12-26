import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO

from autotag import dates, execute, export_report, main
from cloud import Folder, Journal
from library import Library, scan


class Gateway(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.calls.append(json.loads(request['messages'][1]['content']))
        reply = json.dumps({'tags':[{'name':'合同','confidence':0.95},
                                     {'name':'项目甲','confidence':0.5},
                                     {'name':'不允许','confidence':1}]})
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({'choices':[{'message':{'content':reply}}]}).encode())


class AutoTag(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'库'
        self.workspace = Path(tmp.name)/'私有配置'
        self.workspace.mkdir()
        (self.root/'项目甲'/'会议').mkdir(parents=True)
        env = patch.dict(os.environ, XDG_DATA_HOME=tmp.name,LOCALAPPDATA=tmp.name,QIANYU_API_KEY='mock')
        env.start()
        self.addCleanup(env.stop)
        self.plan = dict(format='qianyu-plan-1',
                         tags=[dict(name=n,category='工作',color='blue',aliases='') for n in ('项目甲','合同','会议纪要')],
                         folders=[dict(path='项目甲',tags=['项目甲'])], files=[])
        self.write('plan',self.plan)
        self.write('settings',dict(keywords={'会议纪要':['周会']}))

    def write(self,name,data):
        (self.workspace/(name+'.json')).write_text(json.dumps(data),encoding='utf8')

    def act(self,action='run',*ids):
        return execute(self.root,self.workspace,action,ids)

    def test_preview_untouched_and_repeat(self):
        (self.root/'项目甲/会议/2024-02-29 周会.txt').touch()
        (self.root/'未归类.txt').touch()
        data = self.act('preview')
        self.assertEqual((data['would_add'],data['added'],data['requests']), (3,0,0))
        self.assertEqual(self.act('list'), [])
        self.assertFalse((self.root/'.qianyu').exists())
        state = self.workspace/'state.sqlite3'
        self.assertFalse(state.exists())
        self.assertEqual(self.act()['added'], data['would_add'])
        snapshot = state.read_bytes()
        sync = self.root/'.qianyu/sync'
        before = {p.name:p.read_bytes() for p in sync.iterdir()}
        self.assertEqual(self.act('preview')['unchanged'],2)
        self.assertEqual(self.act('preview')['would_add'],0)
        self.assertEqual(before,{p.name:p.read_bytes() for p in sync.iterdir()})
        self.assertEqual(state.read_bytes(),snapshot)
        (self.root/'项目甲/会议/2024-02-29 周会.txt').write_bytes(b'updated')
        preview = self.act('preview')
        self.assertEqual((preview['skipped'], preview['would_add']), (3,0))
        self.assertEqual(state.read_bytes(),snapshot)

    def test_preview_ai_off_and_report(self):
        self.write('settings',dict(ai=dict(base='http://127.0.0.1:1',model='mock',send_text=True),limit=1))
        (self.root/'=1+1.txt').touch()
        (self.root/'2.txt').touch()
        with patch('autotag.suggest') as suggest, patch('autotag.extract') as extract:
            data = self.act('preview')
            self.assertEqual((data['needs_ai'], data['remaining']), (1,1))
            suggest.assert_not_called()
            extract.assert_not_called()
        report = self.workspace/'试跑.csv'
        export_report(self.root,report,data)
        self.assertIn('待 AI 判断',report.read_text(encoding='utf-8-sig'))
        with self.assertRaises(FileExistsError):
            export_report(self.root,report,data)
        with self.assertRaises(ValueError):
            export_report(self.root,self.root/'报告.csv',data)
        export_report(self.root,self.workspace/'审核.csv',[dict(id=3,path='=1+1.txt',tag='合同',score=0.8)])
        self.assertIn("'=1+1.txt",(self.workspace/'审核.csv').read_text(encoding='utf-8-sig'))

    def test_deleted_history_blocks_preview(self):
        (self.root/'项目甲/会议/周会.txt').touch()
        self.act()
        record = next((self.root/'.qianyu/sync').glob('qy1-*.json'))
        record.unlink()
        with self.assertRaisesRegex(ValueError,'历史缺失'):
            self.act('preview')

    def test_split_batches(self):
        for index in range(20):
            (self.root / '项目甲' / ('会议 %d.txt' % index)).touch()
        with patch('cloud.MAX_BYTES', 260):
            self.assertEqual(self.act()['added'],20)
            records = list((self.root/'.qianyu/sync').glob('qy1-*.json'))
            self.assertGreater(len(records),1)
            self.assertTrue(all(record.stat().st_size<=260 for record in records))
            self.assertEqual(self.act()['added'],0)

    def test_rules_and_manual_removal(self):
        self.assertEqual(self.act()['added'],0)
        path = self.root/'项目甲/会议/2024-02-29周会.txt'
        path.write_text('会议',encoding='utf8')
        self.assertEqual(self.act()['added'],3)
        self.assertEqual(self.act()['processed'],0)
        self.assertEqual(list(dates('2023-02-29 20241201 2025年3月1日')),
                         ['2024-12-01','2025-03-01'])
        lib = Library(self.root)
        self.addCleanup(lib.db.close)
        lib.sync(scan(self.root))
        journal = Journal(lib,dict(space='test',rules=False,filters=False))
        store = Folder(self.root,self.root/'.qianyu/sync')
        def sync():
            journal.prepare()
            _,changes = journal.exchange(store,lambda:False)
            journal.receive(changes)
        sync()
        row = lib.files()[0]
        self.assertEqual({lib.tags()[k]['name'] for k in row['tags']},{'项目甲','会议纪要','2024-02-29'})
        lib.assign([row['id']],remove=row['tags'])
        sync()
        path.write_text('改稿内容',encoding='utf8')
        self.assertEqual(self.act()['added'],0)
        sync()
        self.assertFalse(lib.files()[0]['tags'])

    def test_watch(self):
        self.plan['files'] = [dict(path='项目甲/20261223.txt',tags=['合同'])]
        self.write('plan',self.plan)
        output = StringIO()
        def wait(seconds):
            self.assertEqual(seconds,1800)
            path = self.root/'项目甲/20261223.txt'
            if path.exists():
                raise KeyboardInterrupt
            path.touch()
        mask = os.umask(0o077)
        try:
            with patch('sys.argv',['autotag',str(self.root),str(self.workspace),'watch']), \
                    patch('autotag.time.sleep',wait), redirect_stdout(output), self.assertRaises(KeyboardInterrupt):
                main()
        finally:
            os.umask(mask)
        self.assertEqual([json.loads(line)['added'] for line in output.getvalue().splitlines()],[0,3])

    def test_offline(self):
        self.write('settings',dict(ai=dict(base='http://127.0.0.1:1',model='mock')))
        for i in range(5):
            (self.root/str(i)).touch()
        (self.root/'项目甲'/'文档.txt').touch()
        with patch('autotag.suggest',side_effect=OSError('offline')):
            stats = self.act()
            self.assertEqual((stats['errors'],stats['added']),(3,1))
        with patch('autotag.suggest',return_value={}):
            self.assertEqual(self.act()['requests'],5)

    def test_ai_review(self):
        with HTTPServer(('127.0.0.1',0),Gateway) as server:
            server.calls = []
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                self.write('settings',dict(ai=dict(base='http://127.0.0.1:%d'%server.server_port,model='mock')))
                path = self.root/'其他.txt'
                path.write_text('仅本地',encoding='utf8')
                (self.root/'项目甲'/'文件.txt').touch()
                stats = self.act()
                self.assertEqual((stats['added'],stats['requests'],stats['pending']),(2,1,1))
                self.assertEqual(server.calls[0]['text'],'')
                self.assertEqual(self.act()['requests'],0)
                item = self.act('list')[0]
                path.write_text('更改文件内容',encoding='utf8')
                with self.assertRaises(ValueError):
                    self.act('approve',item['id'])
                self.act()
                self.assertEqual(self.act('approve',self.act('list')[0]['id'])['added'],1)
                (self.root/'新文件.txt').touch()
                self.act()
                self.assertEqual(self.act('reject',self.act('list')[0]['id'])['pending'],0)
                self.assertEqual(self.act()['requests'],0)
            finally:
                server.shutdown()
