import json
import unittest
from unittest.mock import patch

from archive_mcp import rpc
from archive_profile import decode
from archive_synology import Drive, DriveError, SynologyArchive


class FakeDrive:
    parent = '/home/资料/项目'

    def __init__(self):
        self.files = {
            '可研v1.pdf': dict(type='file',file_id='1',version_id='v1',modified_time=1,size=1),
            '忽略.jpg': dict(type='file'), 'node_modules': dict(type='dir'),
            '旧库': dict(type='dir'), '.隐藏': dict(type='dir')}
        self.configs = {}
        self.uploads = []
        self.stale = 0

    def __enter__(self):
        return self

    def __exit__(self,*args):
        pass

    def listing(self,path):
        root = '/mydrive/资料'
        if path==root:
            return {'项目':dict(type='dir'),'其他':dict(type='dir')}
        if path==root+'/项目/旧库':
            return {'.qianyu':dict(type='dir'),'通知.pdf':dict(type='file')}
        assert path==root+'/项目'
        return self.files

    def request(self,api,method,**args):
        assert (api,method)==('FileStation.List','list') and args['folder_path']==self.parent
        return dict(files=[dict(name='.qianyu',isdir=True,path=self.parent+'/.qianyu')] if self.configs else [])

    def read_metadata(self,parent,name):
        assert parent==self.parent and name in ('taxonomy.json','plan.json')
        if self.stale:
            self.stale -= 1
            return b'{}'
        if name not in self.configs:
            raise DriveError('缺少配置')
        return self.configs[name]

    def upload(self,parent,name,data,replace):
        assert parent==self.parent and name in ('taxonomy.json','plan.json')
        assert replace==(name in self.configs)
        self.files['.qianyu'] = dict(type='dir')
        self.configs[name] = data
        self.uploads.append(name)


class ArchiveDrive(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(base='资料',folders=['项目'],extensions=['pdf'],write=True)
        self.drive = FakeDrive()
        fake = patch('archive_synology.Drive',return_value=self.drive)
        fake.start()
        self.addCleanup(fake.stop)

    def call(self,folder='项目',name='synology_organize',ask=lambda m,s:True,error=False,
             allow_write=True,**options):
        req = dict(jsonrpc='2.0',id=1,method='tools/call',
                   params=dict(name=name,arguments=dict(folder=folder,**options)))
        result = rpc(json.dumps(req),synology=self.cfg,allow_write=allow_write,online=True,ask=ask)['result']
        self.assertEqual(bool(result.get('isError')),error,result)
        if not error:
            return json.loads(result['content'][0]['text'])

    def confirmation(self):
        return dict(mode='confirm',revision=self.call()['revision'],approved=['项目/阶段'])

    def test_catalog_and_scope(self):
        message = json.dumps(dict(jsonrpc='2.0',id=1,method='tools/list'))
        result = rpc(message,synology=dict(self.cfg,native=True))['result']['tools']
        self.assertEqual([t['name'] for t in result],['preview_tags','synology_folders','synology_organize'])
        props = result[-1]['inputSchema']['properties']
        self.assertNotIn('inspect',props)
        self.assertEqual(props['mode']['enum'],['preview'])
        self.assertEqual(self.call('.',name='synology_folders')['folders'],['项目'])
        self.call('项目',name='synology_folders',error=True)
        for folder in ('.','..','项目/旧库','其他','/项目','项目/.qianyu'):
            self.call(folder,error=True)
        for scopes in ('项目',['..'],['node_modules'],['项目/旧库'],[]):
            with self.assertRaises(ValueError):
                SynologyArchive(dict(self.cfg,folders=scopes))
        self.call(inspect='可研v1.pdf',error=True)
        self.call(mode='auto',error=True)
        self.call(name='synology_publish_tags',error=True)
        self.assertEqual(self.drive.uploads,[])

    def test_incremental(self):
        first = self.call()
        self.assertEqual(first['scanned'],1)
        self.assertEqual(first['skippedExamples'],['node_modules','旧库'])
        self.assertFalse(self.drive.uploads)
        self.assertTrue(self.call(**self.confirmation())['written'])
        self.assertEqual(self.drive.uploads,['plan.json','taxonomy.json'])
        second = self.call()
        self.assertEqual((second['planning'],second['pending']),('reuse',0))
        self.assertFalse(self.call(mode='confirm',revision=second['revision'])['written'])
        self.assertEqual(len(self.drive.uploads),2)
        self.drive.files['初设.PDF'] = dict(self.drive.files['可研v1.pdf'],file_id='2')
        self.assertEqual(self.call(mode='confirm',revision=self.call()['revision'])['matched'],1)
        state,plan,_ = decode(self.drive.configs['taxonomy.json'],self.drive.configs['plan.json'])
        self.assertEqual(state['approved'],['项目/阶段'])
        self.assertEqual([r['tags'] for r in plan['files']],[['可研'],['初步设计']])

    def test_reject_or_changed(self):
        args = self.confirmation()
        self.call(ask=None,**args,error=True)
        self.call(ask=lambda m,s:False,**args,error=True)
        self.call(allow_write=False,**args,error=True)
        def change(message,seconds):
            self.drive.files['可研v1.pdf']['version_id'] = 'v2'
            return True
        self.call(ask=change,**args,error=True)
        self.call(**args,error=True)
        self.cfg['write'] = False
        self.call(**self.confirmation(),error=True)
        self.assertFalse(self.drive.uploads)

    @patch('archive_synology.sleep')
    def test_delayed_readback(self,wait):
        self.drive.stale = 1
        self.assertTrue(self.call(**self.confirmation())['written'])
        self.assertEqual(self.drive.uploads,['plan.json','taxonomy.json'])
        wait.assert_called_once()

    @patch('archive_synology.sleep')
    def test_partial_write_never_overwritten(self,wait):
        self.drive.stale = 3
        self.call(**self.confirmation(),error=True)
        self.call(error=True)
        self.assertEqual(self.drive.uploads,['plan.json'])

    def test_transport_restrictions(self):
        client = Drive(self.cfg)
        for folder,name in [('/home/资料/项目','原件.pdf'),('/home/资料/其他','plan.json')]:
            with self.assertRaises(DriveError):
                client.read_metadata(folder,name)
            with self.assertRaises(DriveError):
                client.upload(folder,name,b'{}',False)
        with self.assertRaises(DriveError):
            client.request('SynologyDrive.Labels','create')
        with self.assertRaises(DriveError):
            client.request('SynologyDrive.Files','label')

    def test_pagination_and_path_identity(self):
        client = Drive(self.cfg)
        def page(name,path):
            return dict(total=2,items=[dict(name=name,display_path=path,type='dir')])
        first = page('A','/mydrive/资料/A')
        with patch.object(client,'request',side_effect=[first,page('B','/mydrive/资料/B')]):
            self.assertEqual(list(client.listing('/mydrive/资料')),['A','B'])
        for bad in (first,page('B','/mydrive/其他/B')):
            with patch.object(client,'request',side_effect=[first,bad]), self.assertRaises(DriveError):
                client.listing('/mydrive/资料')
