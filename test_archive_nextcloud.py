import json
import unittest
from xml.etree import ElementTree as ET
from unittest.mock import patch

from archive_mcp import rpc, local_cloud
from archive_nextcloud import NextcloudArchive
from nextcloud import DAV,OC,NC


class FakeDrive:
    def __init__(self):
        self.items = {'项目/':None,'项目/可研v1.pdf':b'original','项目/旧库/':None,
                      '项目/旧库/.qianyu/':None,'项目/旧库/合同.txt':b'original'}
        self.calls = []
        self.labels = {}
        self.links = set()
        self.fail = None

    def catalog(self):
        return self.labels.copy()

    def file_tags(self,identifier):
        return {key:name for name,key in self.labels.items() if (identifier,key) in self.links}

    def props(self,path,fields,strict):
        assert strict and path.startswith('files/demo/资料/')
        prefix = path[len('files/demo/资料/'):]
        rows = {}
        for i,(key,data) in enumerate(self.items.items()):
            if not key.startswith(prefix) or key==prefix:
                continue
            name = key[len(prefix):].rstrip('/')
            if '/' in name:
                continue
            kind = ET.Element(DAV+'resourcetype')
            if data is None:
                ET.SubElement(kind,DAV+'collection')
            row = {DAV+'resourcetype':kind}
            if 'system-tags' in fields:
                node = ET.Element(NC+'system-tags')
                for label,tagid in self.labels.items():
                    if (str(i+1),tagid) in self.links:
                        ET.SubElement(node,NC+'system-tag').text=label
                row[NC+'system-tags']=node
            for prop,value in [(OC+'fileid',str(i+1)),(DAV+'getetag',str(hash(data)))]:
                row[prop] = ET.Element(prop)
                row[prop].text = value
            rows[name] = row
        return rows

    def request(self,method,path,accepted,data=None,**headers):
        if path=='systemtags/':
            assert method=='POST'
            label=json.loads(data)['name']
            self.labels[label]=str(1+len(self.labels))
            return 201,b''
        if path.startswith('systemtags-relations/files/'):
            assert method=='PUT'
            self.links.add(tuple(path.split('/')[-2:]))
            return 201,b''
        assert path.startswith('files/demo/资料/项目/.qianyu/')
        key = path[len('files/demo/资料/'):]
        self.calls.append((method,key))
        if method=='MKCOL':
            assert key not in self.items
            self.items[key]=None
            return 201,b''
        assert key.rsplit('/',1)[1] in ('plan.json','taxonomy.json')
        if method=='GET':
            self.etag = str(hash(self.items[key]))
            return 200,self.items[key]
        if key in self.items:
            assert headers.get('If-Match')==str(hash(self.items[key]))
        else:
            assert headers.get('If-None-Match')=='*'
        if method=='PUT':
            if key==self.fail:
                raise OSError('test')
            self.items[key] = data
        else:
            assert method=='DELETE'
            del self.items[key]
        return 204,b''

    def close(self):
        pass


class Remote(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(server='https://example.org',account='demo',password='test',directory='资料',write=True)
        self.drive = FakeDrive()
        self.fake = patch('archive_nextcloud.WebDAV',return_value=self.drive)
        self.fake.start()
        self.addCleanup(self.fake.stop)
        self.drive.documents = 'files/demo/资料'

    def call(self,folder='项目',name='nextcloud_organize',ask=lambda m,s:True,error=False,**options):
        req = dict(jsonrpc='2.0',id=1,method='tools/call',
                   params=dict(name=name,arguments=dict(folder=folder,**options)))
        result = rpc(json.dumps(req),cloud=self.cfg,allow_write=True,ask=ask)['result']
        self.assertEqual(bool(result.get('isError')),error,result)
        if not error:
            return json.loads(result['content'][0]['text'])

    def test_preview_confirm_and_append(self):
        self.assertEqual(self.call('.',name='nextcloud_folders')['folders'],['项目'])
        first = self.call()
        self.assertEqual(first['skippedExamples'],['旧库'])
        self.assertEqual(first['scanned'],1)
        opts = dict(mode='confirm',revision=first['revision'],approved=['项目/阶段'])
        self.call(**opts,ask=lambda m,s:False,error=True)
        self.assertFalse(self.drive.calls)
        self.assertTrue(self.call(**opts)['written'])
        self.drive.items['项目/初设.pdf'] = b'file2'
        second = self.call()
        self.assertEqual(second['pending'],1)
        self.assertEqual(second['planning'],'reuse')
        self.assertTrue(self.call(mode='confirm',revision=second['revision'])['written'])
        plan = json.loads(self.drive.items['项目/.qianyu/plan.json'])
        self.assertEqual(len(plan['files']),2)
        self.assertEqual(self.drive.items['项目/可研v1.pdf'],b'original')

    def test_guards(self):
        for folder in ('../其他','/','项目/旧库/下级','项目/.qianyu','..','a\\b'):
            self.call(folder,error=True)
        self.call(inspect='可研v1.pdf',error=True)
        first = self.call()
        opts = dict(mode='confirm',revision=first['revision'],approved=['项目/阶段'])
        def change(*args):
            self.drive.items['项目/可研v1.pdf']=b'changed'
            return True
        self.call(**opts,ask=change,error=True)
        self.assertFalse(self.drive.calls)
        self.cfg['write']=False
        self.call(**opts,error=True)
        self.assertFalse(self.drive.calls)

    def test_gateway(self):
        from email.message import Message
        headers = Message()
        headers['X-Forwarded-For']='192.168.1.12'
        cfg = dict(proxy='172.16.0.3',lan='192.168.1.0/24',deny=['192.168.1.1'])
        self.assertIsNone(local_cloud(cfg,headers,'172.16.0.4'))
        self.assertIs(local_cloud(cfg,headers,'172.16.0.3'),cfg)
        for sender in ['192.168.1.12, 203.0.113.1','192.168.1.1','invalid']:
            headers.replace_header('X-Forwarded-For',sender)
            self.assertIsNone(local_cloud(cfg,headers,'172.16.0.3'))

    def test_partial_write(self):
        self.drive.fail = '项目/.qianyu/taxonomy.json'
        self.call(mode='confirm',revision=self.call()['revision'],approved=['项目/阶段'],error=True)
        self.assertNotIn('项目/.qianyu/plan.json',self.drive.items)
        self.assertEqual(self.drive.items['项目/可研v1.pdf'],b'original')

    def test_filter_and_dependencies(self):
        self.cfg['extensions']=['pdf']
        self.drive.items['项目/node_modules/']=None
        self.drive.items['项目/node_modules/概算.pdf']=b'cache'
        self.drive.items['项目/通知.jpg']=b'image'
        self.drive.items['项目/批复.PDF']=b'document'
        result=self.call()
        self.assertEqual(result['scanned'],2)
        self.assertEqual(result['skipped'],2)
        self.assertNotIn('通知',dict(result['topTags']))
        self.call('项目/node_modules',error=True)

    def test_publish_requires_separate_consent_and_does_not_duplicate(self):
        self.call(mode='confirm',revision=self.call()['revision'],approved=['项目/阶段','版本/编号'])
        tool='nextcloud_publish_tags'
        self.call(name=tool,error=True)
        self.cfg['native']=True
        preview=self.call(name=tool,categories=['项目/阶段'])
        self.assertEqual(preview['pending'],1)
        args=dict(name=tool,mode='confirm',revision=preview['revision'],categories=['项目/阶段'])
        self.call(**args,ask=lambda msg,t:False,error=True)
        self.assertEqual(self.drive.labels,{})
        self.assertEqual(self.call(**args)['added'],1)
        self.assertEqual(set(self.drive.labels),{'可研'})
        self.assertEqual(self.call(name=tool,categories=['项目/阶段'])['pending'],0)
        self.assertEqual(self.call(name=tool)['pending'],1)
        self.cfg['nativeCategories']={'项目':['项目/阶段']}
        self.assertEqual(self.call(name=tool)['pending'],0)
        self.call(name=tool,categories=['版本/编号'],error=True)

    def test_publish_by_subfolder_and_recheck(self):
        self.drive.items['项目/分组/']=None
        self.drive.items['项目/分组/初设.pdf']=b'a'
        self.cfg['native']=True
        self.call(mode='confirm',revision=self.call()['revision'],approved=['项目/阶段'])
        tool='nextcloud_publish_tags'
        opts=dict(name=tool,subfolder='分组')
        self.call(name=tool,subfolder='../资料',error=True)
        self.assertEqual(self.call(name=tool,subfolder='.')['labels'],[['可研',1]])
        first=self.call(**opts)
        self.assertEqual(first['labels'],[['初步设计',1]])
        self.assertEqual(first['checked'],1)
        self.call(name=tool,subfolder='.',mode='confirm',revision=first['revision'],error=True)
        self.drive.items['项目/分组/初设.pdf']=b'b'
        self.call(**opts,mode='confirm',revision=first['revision'],error=True)
        self.assertFalse(self.drive.links)
        done=self.call(**opts,mode='confirm',revision=self.call(**opts)['revision'])
        self.assertEqual(done['verified'],1)
        self.assertEqual(self.call(name=tool)['labels'],[['可研',1]])

    def test_pages_do_not_shift_after_success(self):
        for i in range(150):
            self.drive.items['项目/%03d初设.pdf'%i]=b'2'
        self.cfg['native']=True
        self.call(mode='confirm',revision=self.call()['revision'],approved=['项目/阶段'])
        tool='nextcloud_publish_tags'
        self.call(name=tool,page=0,error=True)
        first=self.call(name=tool,page=1)
        last=self.call(name=tool,page=2)
        self.assertEqual((first['pages'],first['checked'],last['checked']),(2,150,1))
        self.call(name=tool,page=2,mode='confirm',revision=first['revision'],error=True)
        self.call(name=tool,page=1,mode='confirm',revision=first['revision'])
        self.assertEqual(self.call(name=tool,page=1)['pending'],0)
        self.assertEqual(self.call(name=tool,page=2),last)

    def test_one_writer_per_file(self):
        from threading import get_ident
        self.cfg['native']=True
        self.call(mode='confirm',revision=self.call()['revision'],approved=['项目/阶段','版本/编号'])
        tool='nextcloud_publish_tags'
        writers=[]
        request=self.drive.request
        def track(method,path,*args,**kwargs):
            if path.startswith('systemtags-relations/files/'):
                writers.append(get_ident())
            return request(method,path,*args,**kwargs)
        self.drive.request=track
        done=self.call(name=tool,mode='confirm',revision=self.call(name=tool)['revision'])
        self.assertEqual(done['verified'],2)
        self.assertEqual(len(writers),2)
        self.assertEqual(len(set(writers)),1)

    def test_incomplete_directory_labels(self):
        self.cfg['native']=True
        self.call(mode='confirm',revision=self.call()['revision'],approved=['项目/阶段','版本/编号'])
        tool='nextcloud_publish_tags'
        props=self.drive.props
        def truncated(*args,**kwargs):
            rows=props(*args,**kwargs)
            for fields in rows.values():
                if NC+'system-tags' in fields:
                    del fields[NC+'system-tags'][1:]
            return rows
        self.drive.props=truncated
        done=self.call(name=tool,mode='confirm',revision=self.call(name=tool)['revision'])
        self.assertEqual(done['verified'],2)
        self.assertEqual(self.call(name=tool)['pending'],0)

    def test_unverified_conflict_stops(self):
        self.cfg['native']=True
        self.call(mode='confirm',revision=self.call()['revision'],approved=['项目/阶段'])
        tool='nextcloud_publish_tags'
        request=self.drive.request
        def conflict(method,path,*args,**kwargs):
            if path.startswith('systemtags-relations/files/'):
                return 409,b''
            return request(method,path,*args,**kwargs)
        self.drive.request=conflict
        self.call(name=tool,mode='confirm',revision=self.call(name=tool)['revision'],error=True)
        self.assertEqual(self.call(name=tool)['pending'],1)
