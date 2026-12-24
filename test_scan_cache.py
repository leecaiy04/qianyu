import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from library import Library, ScanConfirmation, directory_id, scan, scan_scopes


class Refresh(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, XDG_DATA_HOME=tmp.name, LOCALAPPDATA=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.root = (Path(tmp.name) / '测试库').resolve()
        self.doc = self.root / '项目/会议/记录.txt'
        self.other = self.root / '项目二/资料.txt'
        for path in (self.doc,self.other):
            path.parent.mkdir(parents=True)
            path.write_bytes(b'first')
        self.lib = Library(self.root)
        self.addCleanup(self.lib.db.close)
        self.lib.refresh_index()

    def test_same_directory_time_and_old_manifest(self):
        hidden = self.root / '.b'
        hidden.touch()
        info = self.root.stat()
        key = [*directory_id(self.root),info.st_mtime_ns,info.st_size]
        self.lib.configure('scan_manifest', {'version':1,'directories':{'':{'key':key}}})
        with self.lib.db:
            self.lib.db.execute("DELETE FROM preferences WHERE name='scan_root'")
        hidden.rename(self.root / 'bb')
        os.utime(self.root,ns=(info.st_atime_ns,info.st_mtime_ns))
        self.assertEqual(self.lib.refresh_index(),(3,0,True))
        self.assertIsNone(self.lib.option('scan_manifest'))
        self.assertIn('bb', {r['path'] for r in self.lib.files()})
        before = self.lib.db.total_changes
        self.assertEqual(self.lib.refresh_index(),(3,0,False))
        self.assertEqual(self.lib.db.total_changes,before)

    def test_scope_bounds_rules_and_renames(self):
        key = self.lib.save_tag('会议')
        self.lib.configure('rules',{str(key):['纪要']})
        self.other.unlink()
        self.doc.rename(self.doc.with_name('纪要.txt'))
        dirs = []
        self.assertEqual(self.lib.refresh_index(['项目/会议','项目'],directories=dirs),(1,1,True))
        self.assertEqual(set(map(Path,dirs)), {self.doc.parent,self.doc.parent.parent})
        by_name = {r['name']:r for r in self.lib.files()}
        self.assertFalse(by_name['资料.txt']['missing'])
        self.assertIn(key,by_name['纪要.txt']['direct'])
        self.assertEqual(self.lib.refresh_index(['项目二']),(0,0,True))
        self.assertEqual(sum(r['missing'] for r in self.lib.files()),1)

    def test_cross_folder_requires_full_check(self):
        row = next(r for r in self.lib.files() if r['name']=='资料.txt')
        self.lib.note(row['id'],'跟随')
        self.other.rename(self.doc.parent / self.other.name)
        with self.assertRaisesRegex(ValueError,'F5'):
            self.lib.refresh_index(['项目'])
        self.assertEqual(self.lib.refresh_index(),(2,1,True))
        moved = next(r for r in self.lib.files() if r['name']=='资料.txt')
        self.assertEqual((moved['path'],moved['note']),('项目/会议/资料.txt','跟随'))

    def test_no_changes_on_error_or_cancel(self):
        before = self.lib.files()
        self.doc.write_bytes(b'updated file')
        with patch('library.os.scandir',side_effect=PermissionError('拒绝访问')), self.assertRaises(OSError):
            self.lib.refresh_index(['项目'])
        self.assertIsNone(self.lib.refresh_index(cancelled=lambda:True))
        # Cancel just after SQLite has written a change, before it commits.
        changes = self.lib.db.total_changes
        self.assertIsNone(self.lib.refresh_index(cancelled=lambda:self.lib.db.total_changes!=changes))
        self.assertEqual(self.lib.files(),before)
        self.assertEqual(self.lib.refresh_index(['项目']),(1,0,True))

    def test_reconnected_root_and_empty_guard(self):
        before = self.lib.files()
        self.root.rename(self.root.with_name('暂时离线'))
        with self.assertRaises(OSError):
            self.lib.refresh_index()
        self.root.mkdir()
        with self.assertRaises(ScanConfirmation) as replaced:
            self.lib.refresh_index()
        self.assertEqual(self.lib.files(),before)
        with self.assertRaises(ScanConfirmation) as empty:
            self.lib.refresh_index(confirmed=replaced.exception.state)
        self.assertEqual(self.lib.files(),before)
        self.lib.refresh_index(confirmed=empty.exception.state)
        self.assertTrue(all(r['missing'] for r in self.lib.files()))

    def test_scopes_and_exclusions(self):
        for path in ('../bad','/bad','bad//dir','项目/.qianyu','$$TGL.DATA','~$test'):
            with self.assertRaises(ValueError):
                scan(self.root,scopes=[path])
        self.assertEqual(scan_scopes(['项目','项目二','项目/会议','项目']),('项目','项目二'))
        self.assertEqual(scan_scopes(['.','项目']),())
        if os.name != 'nt':
            (self.root/'链接').symlink_to(self.doc.parent,target_is_directory=True)
            with self.assertRaises(OSError):
                self.lib.refresh_index(['链接'])

    def test_nested_folder_config_tags_are_additive(self):
        config = {
            'format':'qianyu-folder-1',
            'tags':[{'name':'项目','category':'工作/项目','color':'blue','aliases':''}]}
        (self.root/'.qianyu').mkdir()
        (self.root/'.qianyu/tags.json').write_text(json.dumps(config),encoding='utf8')
        nested = self.root/'项目/.qianyu'
        nested.mkdir()
        nested_config = dict(format='qianyu-folder-1',
            tags=[{'name':'会议','category':'工作/文种','color':'green','aliases':'纪要'}])
        (nested/'tags.json').write_text(json.dumps(nested_config),encoding='utf8')
        self.lib.refresh_index()
        rows = {row['path']:row for row in self.lib.files()}
        self.assertEqual({self.lib.tags()[key]['name'] for key in rows['项目/会议/记录.txt']['tags']},
                         {'项目','会议'})
        self.assertEqual({self.lib.tags()[key]['name'] for key in rows['项目二/资料.txt']['tags']},
                         {'项目'})
        self.assertEqual(self.lib.option('folder_config_warnings'),[])
        (nested/'tags.json').unlink()
        self.lib.refresh_index()
        self.assertEqual({self.lib.tags()[key]['name'] for key in self.lib.files()[0]['tags']},
                         {'项目'})
