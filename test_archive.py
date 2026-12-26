import json
from http.client import HTTPConnection
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

from ai_client import McpClient
from archive_mcp import server, invoke, browse
from archive_tags import classify, export, organize
from library import Library
from unittest.mock import patch
from prepare_import import validate_plan


class Archive(unittest.TestCase):
    def test_folder_specific_first_use_and_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def run(folder, **options):
                return invoke(dict(name='organize_folder',arguments=dict(folder=folder,**options)),
                              root,None,True,True,lambda msg,t:True)
            for rel in ['学校/青山校区/语文_月考.xlsx','学校/青山校区/数学_月考.xlsx',
                        '学校/南湖校区/语文_月考.xlsx','旅行/西湖_001.jpg','旅行/西湖_002.jpg']:
                (root/rel).parent.mkdir(exist_ok=True,parents=True)
                (root/rel).touch()
            school,trip = run('学校'),run('旅行')
            self.assertEqual(school['planning'],'first')
            self.assertFalse((root/'学校/.qianyu').exists())
            self.assertIn('青山校区',dict(school['topTags']))
            self.assertIn('校区',[t['category'] for t in school['taxonomy']])
            self.assertNotIn('青山校区',dict(trip['topTags']))
            self.assertEqual(trip['topTags'],[('西湖',2)])
            self.assertNotIn('项目/资金',[t['category'] for t in school['taxonomy']])
            rules = [dict(name=n,category='学校/校区',source='directory') for n in ('青山校区','南湖校区')]
            revised = run('学校',rules=rules)
            with self.assertRaisesRegex(ValueError,'重新预览'):
                run('学校',rules=rules,mode='confirm',revision=school['revision'],approved=['学校/校区'])
            run('学校',rules=rules,mode='confirm',revision=revised['revision'],approved=['学校/校区'])
            self.assertEqual(browse(root,'.')['managed'],['学校'])
            self.assertEqual(run('.')['skippedExamples'],['学校'])
            self.assertEqual(run('旅行')['planning'],'first')
            self.assertEqual(run('学校')['pending'],0)
            again = run('学校',replan=True)
            self.assertEqual(again['planning'],'replan')
            self.assertTrue(again['taxonomy'])
            self.assertGreaterEqual(again['matched'],1)
            self.assertEqual(again['sampleScope'],'all')
            (root/'学校/南湖校区/毕业典礼.txt').touch()
            preview = run('学校')
            self.assertEqual(preview['planning'],'reuse')
            self.assertEqual(preview['alreadyTagged'],3)
            self.assertEqual(preview['pending'],1)
            self.assertEqual(preview['examples'],[dict(path='南湖校区/毕业典礼.txt',tags=['南湖校区'])])
            result = run('学校',mode='confirm',revision=preview['revision'])
            self.assertEqual(result['matched'],1)
            data = json.loads((root/result['plan']).read_text())
            self.assertEqual(len(validate_plan(data)[1]),4)
            self.assertTrue(all(t['category']=='学校/校区' for t in data['tags']))
            self.assertEqual(run('学校')['pending'],0)

    def test_manual_or_modified_plan_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'请示.pdf').touch()
            preview = organize(root,'.',workflow=True)
            organize(root,'.','confirm',revision=preview['revision'],approved=['材料/文种'],
                     workflow=True,ask=lambda msg,t:True)
            saved = root/'.qianyu/plan.json'
            saved.write_text('manual')
            with self.assertRaisesRegex(ValueError,'编辑'):
                organize(root,'.',workflow=True)
            (root/'.qianyu/taxonomy.json').unlink()
            with self.assertRaisesRegex(ValueError,'保留'):
                organize(root,'.',workflow=True)
            self.assertEqual(saved.read_text(),'manual')

    def test_profile_failure_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root/'测试'
            target.mkdir()
            (target/'合同.pdf').touch()
            def first_or_more(mode='preview',**opts):
                return organize(root,'测试',mode,workflow=True,protect_children=True,
                                ask=lambda msg,t:True,**opts)
            rev = first_or_more()['revision']
            def fail_second(operation):
                def write(src,dst):
                    if dst.name=='taxonomy.json':
                        raise OSError('模拟保存失败')
                    return operation(src,dst)
                return write
            with patch('archive_profile.os.link',fail_second(os.link)):
                with self.assertRaises(OSError):
                    first_or_more('confirm',revision=rev,approved=['材料/文种'])
            self.assertFalse((target/'.qianyu').exists())
            first_or_more('confirm',revision=rev,approved=['材料/文种'])
            (target/'通知.pdf').touch()
            second = first_or_more()
            with patch('archive_profile.os.replace',fail_second(os.replace)):
                with self.assertRaises(OSError):
                    first_or_more('confirm',revision=second['revision'])
            self.assertEqual(first_or_more(),second)

    def test_replan_only_untagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'合同.pdf').touch()
            def run(**options):
                return organize(root,'.',workflow=True,ask=lambda msg,t:True,**options)
            run(mode='confirm',revision=run()['revision'],approved=['材料/文种'])
            (root/'青山小学.txt').touch()
            self.assertEqual(run()['unmatched'],1)
            options = dict(replan=True,rules=[dict(name='青山小学',category='学校')])
            preview = run(**options)
            self.assertEqual(preview['matched'],2)
            run(**options,mode='confirm',revision=preview['revision'],approved=['学校'])
            self.assertEqual(run()['approved'],['学校'])
            plan = json.loads((root/'.qianyu/plan.json').read_text())
            self.assertEqual(validate_plan(plan)[1],{'合同.pdf':{'合同'},'青山小学.txt':{'青山小学'}})

    def test_replan_merges_new_labels_into_existing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'合同.txt').touch()
            def run(**options):
                return organize(root,'.',workflow=True,ask=lambda msg,t:True,**options)
            first = run()
            run(mode='confirm',revision=first['revision'],approved=['材料/文种'])
            options = dict(replan=True,rules=[dict(name='合同材料',category='主题',
                keyword='合同',source='filename')])
            preview = run(**options)
            self.assertGreaterEqual(preview['matched'],1)
            run(**options,mode='confirm',revision=preview['revision'],approved=['主题'])
            plan = json.loads((root/'.qianyu/plan.json').read_text())
            self.assertEqual(validate_plan(plan)[1],{'合同.txt':{'合同','合同材料'}})

    def test_login(self):
        from mcp_login import Login, enroll
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'credentials'
            with patch('getpass.getpass', return_value='test-secret'):
                enroll('user', path)
            self.assertNotIn('test-secret', path.read_text())
            login = Login(path)
            with server(0, Path(tmp), host='test', token='a'*48, login=login) as srv:
                thread = Thread(target=srv.serve_forever)
                thread.start()
                try:
                    def verify(origin, password, status):
                        conn = HTTPConnection('127.0.0.1', srv.server_port)
                        conn.request('POST','/mcp',json.dumps(dict(username='user',password=password)),
                                     {'Host':'test','Origin':origin,'X-Qianyu-Login':'1',
                                      'Content-Type':'application/json'})
                        res = conn.getresponse()
                        body = res.read()
                        conn.close()
                        self.assertEqual(res.status,status)
                        self.assertEqual(b'a'*48 in body,status==200)
                    verify('https://other','test-secret',403)
                    verify('https://test','test-secret',200)
                    for _ in range(5):
                        verify('https://test','wrong',401)
                    verify('https://test','test-secret',429)
                finally:
                    srv.shutdown()
                    thread.join()

    def tags(self, path):
        return {hit['name'] for hit in classify(path)['matches']}

    def test_semantics(self):
        self.assertEqual(self.tags(r'中央预算内\20251203要素支付\可行性研究批复送审稿V1.2.pdf'),
                         {'中央预算内','2025-12-03','要素支付','可研','批复','送审稿','v1.2'})
        self.assertEqual(self.tags('两重/20240101初稿v1/2024年2月29日初设定稿V2.docx'),
                         {'两重','2024-02-29','初步设计','定稿','v2'})
        self.assertEqual(self.tags('xxxxv1.doc'), {'v1'})
        self.assertEqual(self.tags('20250229未定稿.pdf'), set())
        self.assertEqual(self.tags('2025/2025年0月/年度台账.pdf'), {'2025-00','台账'})
        self.assertEqual(self.tags('2025年12月/会议通知.pdf'), {'2025-12','通知'})
        self.assertEqual(self.tags('2025年12月0日/会议通知.pdf'), {'2025-12','通知'})
        hit = classify('初稿/定稿送审稿第3版.pdf')
        self.assertEqual([i['name'] for i in hit['matches']], ['v3'])
        self.assertEqual(len(hit['conflicts']), 1)

    def test_archive_parcel_numbers_are_not_dates(self):
        for code in ('单元AB2014-03', 'AB2014-R13-02地块', 'AB2014-07地块',
                     '[2013]16-19号地块', '2009 21号地地块'):
            with self.subTest(code=code):
                self.assertEqual(self.tags('2022年批文/'+code+'初设.pdf'), {'2022-00','初步设计'})
                self.assertEqual(self.tags(code+'（20230617）.pdf'), {'2023-06-17'})
        self.assertEqual(self.tags('2024年5月地块分析.pdf'), {'2024-05'})
        self.assertEqual(self.tags('单元AB2014-03_20251203.pdf'), {'2025-12-03'})

    def test_archive_nested_time_precision(self):
        self.assertEqual(self.tags('函〔2025〕12号 2025年12月3日.pdf'), {'2025-12-03'})
        self.assertEqual(self.tags('2022.6.1 函〔2022〕27号.pdf'), {'2022-06-01'})
        self.assertEqual(self.tags('2025年 2025-08-00.pdf'), {'2025-08'})
        for name in ('2023年 2024年9月26日', '2023年9月 2023年10月', '20230926 至 20230928'):
            with self.subTest(name=name):
                result = classify('2025年/'+name+'合同.pdf')
                self.assertEqual([h['name'] for h in result['matches']], ['合同'])
                self.assertEqual([c['category'] for c in result['conflicts']], ['时间'])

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
            for mode in ('auto','confirm'):
                with self.assertRaisesRegex(ValueError,'allow-write'):
                    invoke(dict(name='organize_folder',arguments=dict(folder='.',mode=mode)),root,out)
            with server(0, root, out, allow_write=True) as srv:
                thread = Thread(target=srv.serve_forever)
                thread.start()
                try:
                    client = McpClient('http://127.0.0.1:%d/mcp' % srv.server_port, '',lambda msg:True)
                    self.assertEqual(set(client.discover(lambda:False)), {'list_folders','preview_tags','export_plan','organize_folder'})
                    preview = json.loads(client.call('organize_folder', dict(folder='.')))
                    self.assertEqual(preview['skippedExamples'], ['甲'])
                    self.assertFalse(preview['written'])
                    confirmed = json.loads(client.call('organize_folder',dict(folder='.',mode='confirm',
                                                                              approved=[t['category'] for t in preview['taxonomy']],revision=preview['revision'])))
                    self.assertTrue(confirmed['written'])
                    result = json.loads(client.call('export_plan', dict(folder='甲')))
                finally:
                    srv.shutdown()
                    thread.join()
            self.assertEqual(result['scanned'], 1)
            plan = json.loads(Path(result['plan']).read_text(encoding='utf8'))
            self.assertEqual(validate_plan(plan), ({}, {path:{'2025-12-03','要素支付','可研','批复','v1'}}))
            self.assertEqual((root/path).read_bytes(), b'untouched')

    def test_online(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'项目').mkdir()
            (root/'项目/可研v1.pdf').touch()
            (root/'子库/.qianyu').mkdir(parents=True)
            (root/'子库/下级').mkdir()
            with self.assertRaises(ValueError):
                server(0, root, host='test')
            with server(0, root, host='test', token='a'*48, allow_write=True) as srv:
                thread = Thread(target=srv.serve_forever)
                thread.start()
                try:
                    client = McpClient('http://127.0.0.1:%d/mcp' % srv.server_port, '',lambda msg:True)
                    with self.assertRaisesRegex(ValueError,'403'):
                        client.discover(lambda:False)
                    for accept, status in [('text/html', 200), ('text/event-stream', 405)]:
                        conn = HTTPConnection('127.0.0.1', srv.server_port)
                        conn.request('GET', '/mcp', headers={'Accept': accept, 'Host': 'test'})
                        response = conn.getresponse()
                        self.assertEqual(response.status, status)
                        body = response.read().decode()
                        if status == 200:
                            self.assertIn('模型与 MCP 设置', body)
                            self.assertNotIn('a'*48, body)
                        conn.close()
                    client.headers['Host'] = 'test'
                    with self.assertRaisesRegex(ValueError,'401'):
                        client.discover(lambda:False)
                    client.token = 'a'*48
                    self.assertEqual(set(client.discover(lambda:False)), {'list_folders','preview_tags','organize_folder'})
                    self.assertEqual(json.loads(client.call('list_folders',dict(folder='.')))['folders'], ['项目'])
                    for name in ('list_folders','organize_folder'):
                        for path in ('子库/下级','..','/etc'):
                            with self.assertRaises(ValueError):
                                client.call(name,dict(folder=path))
                    with self.assertRaises(ValueError):
                        client.call('organize_folder',dict(folder='项目',mode='auto'))
                    plan = json.loads(client.call('organize_folder',dict(folder='项目')))
                    result = json.loads(client.call('organize_folder',dict(folder='项目',mode='confirm',
                        approved=['项目/阶段'],revision=plan['revision'])))
                    self.assertEqual(json.loads((root/result['plan']).read_text())['files'][0]['tags'],['可研'])
                    self.assertEqual(result['plan'], '项目/.qianyu/plan.json')
                    self.assertTrue((root/result['plan']).is_file())
                finally:
                    srv.shutdown()
                    thread.join()

    def test_organize_review(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ',XDG_DATA_HOME=tmp,LOCALAPPDATA=tmp):
            root = Path(tmp)/'库'
            target = root/'两重'
            protected = target/'已管理'
            (protected/'.qianyu').mkdir(parents=True)
            (protected/'深层').mkdir()
            (protected/'深层/合同.txt').touch()
            (target/'初稿定稿V2.pdf').touch()
            preview = organize(root,'两重')
            self.assertEqual(preview['scanned'],1)
            self.assertFalse((target/'.qianyu').exists())
            (target/'批复.txt').touch()
            with self.assertRaises(ValueError):
                organize(root,'两重','confirm',preview['revision'])
            revision = organize(root,'两重')['revision']
            with self.assertRaises(ValueError):
                organize(root,'两重','confirm',revision,choices={'1':'送审稿'})
            saved = organize(root,'两重','confirm',revision,exclude=['版本/编号'],choices={'1':'定稿'})
            with self.assertRaises(ValueError):
                organize(root,'两重','auto')
            lib = Library(root)
            try:
                lib.refresh_index()
                tags = lib.tags()
                names = {r['name']:{tags[t]['name'] for t in r['tags']} for r in lib.files()}
                self.assertEqual(names,{'合同.txt':set(),'批复.txt':{'两重','批复'},'初稿定稿V2.pdf':{'两重','定稿'}})
                Path(saved['plan']).unlink()
                lib.refresh_index()
                self.assertFalse(any(r['tags'] for r in lib.files()))
            finally:
                lib.db.close()

    def test_permissions(self):
        from archive_consent import Prompts
        prompts = Prompts()
        sent = []
        self.assertFalse(prompts.ask(sent.append,'test',0.01))
        self.assertFalse(prompts.answer(dict(id=sent[0]['id'],result=dict(action='accept',content=dict(approve=True)))))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'a.txt').write_text('可研批复')
            args = dict(folder='.',mode='confirm',inspect='a.txt',approved=['项目/阶段'],
                        revision=organize(root,'.',workflow=True)['revision'])
            call = dict(name='organize_folder',arguments=args)
            with self.assertRaises(ValueError):
                invoke(call,root,None,True)
            with patch('archive_consent.os.read',side_effect=AssertionError):
                denied = invoke(call,root,None,True,ask=lambda msg,t:t!=10)
                self.assertFalse(denied['written'])
            if os.name=='posix':
                result = invoke(call,root,None,True,ask=lambda msg,t:True)
                self.assertTrue(result['content']['read'])
                self.assertEqual(list(result['content']['tags']),['可研'])

    def test_auto(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'初稿定稿合同.txt').touch()
            (root/'.qianyu/sync').mkdir(parents=True)
            for folder in ('..','/','a/../b','.qianyu'):
                with self.assertRaises(ValueError):
                    organize(root,folder,'auto')
            result = organize(root,'.','auto')
            self.assertTrue((root/'.qianyu/sync').exists())
            self.assertEqual(result['questionCount'],1)
            self.assertEqual(result['examples'][0]['tags'],['合同'])
            self.assertTrue(result['written'])

    @unittest.skipIf(os.name=='nt','Windows symlinks need developer mode')
    def test_links_are_not_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/'库'
            root.mkdir()
            other = Path(tmp)/'外部'
            other.mkdir()
            (other/'合同.txt').touch()
            (root/'子目录').symlink_to(other, target_is_directory=True)
            with self.assertRaises(OSError):
                organize(root,'子目录','auto')
            (root/'.qianyu').symlink_to(other,target_is_directory=True)
            with self.assertRaises(OSError):
                organize(root,'.','auto')
            self.assertEqual(list(other.iterdir()),[other/'合同.txt'])
