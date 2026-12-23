import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cloud import Journal, decode_batch, recovery_files
from library import Library
from review import apply_review, rule_counts, rule_removals, rule_review


class Rules(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        env = patch.dict(os.environ,XDG_DATA_HOME=temporary.name,LOCALAPPDATA=temporary.name)
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(temporary.name)/'工作'
        self.lib = self.device(self.root)
        self.key = self.lib.save_tag('财务','公司')
        self.lib.folder_tag('继承',self.key)
        self.lib.assign([self.row('已贴发票.pdf')['id']],[self.key])

    def device(self, root):
        (root/'继承').mkdir(parents=True)
        for name in ['甲发票.pdf','乙发票.pdf','已贴发票.pdf','继承/发票.pdf','保存.txt']:
            (root/name).touch()
        lib = Library(root)
        self.addCleanup(lib.db.close)
        lib.refresh_index()
        return lib

    def row(self,name):
        return next(r for r in self.lib.files() if r['path']==name)

    def preview(self,words=(' 票 ','发票','发票','ABC','abc')):
        return rule_review(self.lib.files(),self.lib.tags(),self.key,
                           self.lib.option('rules',{}).get(str(self.key),[]),words)

    def removals(self):
        return rule_removals(self.lib.database,self.lib.tags(),self.key)

    def test_save_only_scan_and_disable(self):
        review = self.preview()
        self.assertEqual(review.existing,2)
        self.assertEqual(len(review.changes),2)
        self.assertEqual({item.reason for item in review.changes},{'文件名 · 发票'})
        self.assertFalse(recovery_files(self.lib))
        apply_review(self.lib,review,())
        self.assertEqual(self.lib.option('rules'),{str(self.key):['abc','发票','票']})
        self.assertFalse(self.removals().changes)
        self.assertFalse(self.row('甲发票.pdf')['tags'])
        self.assertTrue(self.lib.db.execute('SELECT 1 FROM undo_links').fetchone())
        for name in ('继承/新增发票.pdf','新增发票.pdf','Abc.txt','已贴发票.pdf'):
            (self.root/name).write_bytes(b'updated')
        self.lib.refresh_index()
        self.assertFalse(self.row('继承/新增发票.pdf')['direct'])
        self.assertEqual({item.path for item in self.removals().changes},{'新增发票.pdf','Abc.txt'})
        self.assertEqual(rule_counts(self.lib.database,lambda:False),{self.key:2})
        apply_review(self.lib,self.preview(()),())
        (self.root/'未贴发票.pdf').touch()
        self.lib.refresh_index()
        self.assertFalse(self.row('未贴发票.pdf')['tags'])
        self.assertEqual(len(self.removals().changes),2)
        self.assertFalse(self.lib.option('rules'))

    def test_upgrade_existing_database_preserves_manual_and_undo_state(self):
        self.lib.configure('rules',{str(self.key):['发票']})
        self.lib.db.executescript('DROP TABLE undo_rule_links; DROP TABLE rule_links;')
        before = self.lib.files()
        self.lib.db.close()
        upgraded = Library(self.root)
        self.addCleanup(upgraded.db.close)
        self.assertEqual(upgraded.files(),before)
        self.assertFalse(rule_counts(upgraded.database,lambda:False))
        self.assertEqual(upgraded.option('rules'),{str(self.key):['发票']})
        upgraded.undo()
        self.assertFalse(any(row['direct'] for row in upgraded.files()))
        (self.root/'新发票.txt').touch()
        upgraded.refresh_index()
        self.assertEqual(rule_counts(upgraded.database,lambda:False),{self.key:1})
        self.assertEqual(upgraded.db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        self.assertFalse(upgraded.db.execute('PRAGMA foreign_key_check').fetchall())

    def test_rule_scan_can_stop_and_resume_without_partial_links(self):
        self.lib.configure('rules',{str(self.key):['发票']})
        paths = [self.root/('新发票%d.txt'%i) for i in range(8)]
        for path in paths:
            path.touch()
        before = self.lib.files()
        def stop():
            return bool(self.lib.db.execute('SELECT 1 FROM rule_links LIMIT 1').fetchone())
        self.assertIsNone(self.lib.refresh_index(cancelled=stop))
        self.assertFalse(self.removals().changes)
        self.assertEqual(before,self.lib.files())
        self.lib.refresh_index()
        self.assertEqual(len(self.removals().changes),len(paths))

    def test_select_remove_and_undo(self):
        review = self.preview()
        apply_review(self.lib,review,[1])
        self.assertEqual(self.removals().changes[0].path,review.changes[1].path)
        self.assertFalse(self.row(review.changes[0].path)['direct'])
        self.lib.undo()
        self.assertFalse(self.removals().changes)
        self.assertTrue(self.lib.option('rules'))
        apply_review(self.lib,self.preview(),[0,1])
        removal = self.removals()
        path = removal.changes[1].path
        self.lib.folder_tag('.',self.key)
        apply_review(self.lib,removal,[1])
        self.assertFalse(self.row(path)['direct'])
        self.assertIn(self.key,self.row(path)['inherited'])
        self.assertIn(self.key,self.row('已贴发票.pdf')['direct'])
        self.lib.undo()
        self.assertEqual(len(self.removals().changes),2)
        self.assertIn(self.key,self.row(path)['direct'])
        self.assertFalse(self.lib.db.execute('PRAGMA foreign_key_check').fetchall())

    def test_manual_reassignment_and_stale_source(self):
        apply_review(self.lib,self.preview(),[0,1])
        review = self.removals()
        item = self.row(review.changes[1].path)['id']
        self.lib.assign([item],remove=[self.key])
        self.lib.undo()
        with self.assertRaisesRegex(ValueError,'来源'):
            apply_review(self.lib,review,[0,1])
        self.assertEqual(len(self.removals().changes),2)
        review = self.removals()
        self.lib.assign([item],remove=[self.key])
        self.lib.assign([item],[self.key])
        with self.assertRaisesRegex(ValueError,'来源'):
            apply_review(self.lib,review,[0,1])
        self.assertEqual(len(self.removals().changes),1)
        self.lib.delete_tag(self.key)
        self.assertFalse(rule_counts(self.lib.database,lambda:False))

    def test_reject_stale_rule_and_rollback(self):
        review = self.preview()
        self.lib.configure('rules',{str(self.key):['其他']})
        with self.assertRaisesRegex(ValueError,'规则已改变'):
            apply_review(self.lib,review,[0])
        review = self.preview()
        self.lib.assign([self.row(review.changes[1].path)['id']],[self.key])
        with self.assertRaisesRegex(ValueError,'已变更'):
            apply_review(self.lib,review,[0,1])
        self.assertEqual(self.lib.option('rules'),{str(self.key):['其他']})
        self.assertFalse(self.removals().changes)
        self.assertIsNone(rule_review(self.lib.files(),self.lib.tags(),self.key,[],['票'],lambda:True))
        with patch('cloud.MAX_BYTES',128),self.assertRaisesRegex(ValueError,'上限|超过'):
            self.preview()

    def test_sync_transfers_links_and_rules_without_ownership(self):
        other = self.device(self.root.parent/'其他电脑')
        config = dict(space='test',filters=False,rules=True)
        source, target = Journal(self.lib,config), Journal(other,config)
        apply_review(self.lib,self.preview(),[0,1])
        def transfer():
            source.prepare()
            batches = [(n,decode_batch(n,b)) for n,b in self.lib.db.execute(
                'SELECT name,outbox FROM cloud_log ORDER BY name')]
            self.assertFalse(target.receive(batches))
        transfer()
        self.assertEqual(self.lib.option('rules'),other.option('rules'))
        self.assertEqual(sum(bool(row['direct']) for row in other.files()),3)
        self.assertFalse(rule_counts(other.database,lambda:False))
        apply_review(self.lib,self.removals(),[0,1])
        transfer()
        self.assertEqual(sum(bool(row['direct']) for row in other.files()),1)
        self.assertTrue(next(row for row in other.files() if row['name']=='已贴发票.pdf')['tags'])
