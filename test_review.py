import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cloud import Folder, Journal, conflict_notes, decode_batch, recovery_files, sync_overview
from library import Library, scan
from review import apply_review, automatic_review, load_plan, plan_review, remote_review


class BatchReview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, XDG_DATA_HOME=temp.name, LOCALAPPDATA=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(temp.name) / '测试'
        self.plan = load_plan(Path(__file__).parent / 'examples' / 'folder-plan.json')
        self.file = self.root / self.plan['files'][0]['path']
        self.file.parent.mkdir(parents=True)
        self.file.touch()
        (self.root / '项目甲' / '无日期.txt').touch()
        (self.root / '项目甲二').mkdir()
        (self.root / '项目甲二' / '2023-02-29 合同.pdf').touch()
        self.library = Library(self.root)
        self.addCleanup(self.library.db.close)
        self.library.sync(scan(self.root))

    def preview(self):
        return plan_review(self.library.files(), self.library.tags(), self.plan)

    def test_scan_scope_and_cancellation(self):
        before = scan(self.root)
        for relative in ('.qianyu/sync/tmp', '项目甲/.qianyu/db', '$$TGL.DATA/ignored', '~$草稿.docx'):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        if os.name != 'nt':
            (self.root / '循环').symlink_to(self.root, target_is_directory=True)
            (self.root / '指向文件').symlink_to(self.file)
        directories = []
        self.assertEqual(scan(str(self.root), directories=directories), before)
        self.assertEqual(directories[0], str(self.root))
        self.assertEqual(len(directories), 4)
        self.assertIsNone(scan(self.root, cancelled=lambda: True))
        self.assertIn('项目甲/会议/' + self.file.name, before)

    def test_partial_undo_and_inheritance(self):
        project = self.library.save_tag('项目甲', '公司', color='red')
        self.library.folder_tag('项目甲', project)
        row = next(r for r in self.library.files() if r['name'] == self.file.name)
        self.library.note(row['id'], '保持')
        self.library.star([row['id']], True)
        self.plan['folders'].append(dict(path='空目录', tags=['项目甲']))
        self.plan['files'].append(dict(path='不存在.txt', tags=['项目甲']))
        review = self.preview()
        self.assertEqual(len(review.warnings), 3)
        self.assertEqual(len(review.changes), 2)
        self.assertEqual(review.existing, 2)
        self.assertTrue(all(change.path == row['path'] for change in review.changes))
        self.assertEqual(len(self.library.tags()), 1)
        self.assertFalse(recovery_files(self.library))
        apply_review(self.library, review, [0])
        self.assertEqual(len(recovery_files(self.library)), 1)
        self.assertEqual(len(self.library.tags()), 2)
        self.assertEqual(self.library.tags()[project]['category'], '公司')
        self.assertEqual(len(self.preview().changes), 1)
        self.library.undo()
        row = next(r for r in self.library.files() if r['name'] == self.file.name)
        self.assertEqual(row['tags'], {project})
        self.assertFalse(row['direct'])
        self.assertEqual(row['note'], '保持')
        self.assertTrue(row['starred'])
        self.assertEqual(len(self.preview().changes), 2)

    def test_repeated_and_atomic(self):
        review = self.preview()
        self.assertEqual(len(review.changes), 4)
        self.library.note(next(r['id'] for r in self.library.files() if r['name'] == self.file.name), '已改')
        with self.assertRaises(ValueError):
            apply_review(self.library, review, range(4))
        self.assertFalse(self.library.tags())
        self.assertFalse(any(r['tags'] for r in self.library.files()))
        review = self.preview()
        apply_review(self.library, review, range(4))
        self.assertEqual(self.preview().changes, [])
        with self.assertRaises(ValueError):
            apply_review(self.library, review, range(4))
        self.library.undo()
        self.assertFalse(any(r['tags'] for r in self.library.files()))

    def test_split_sync_retry_and_undo(self):
        other_root = self.root.parent / '另一台电脑'
        other_root.mkdir()
        other = Library(other_root)
        self.addCleanup(other.db.close)
        other.sync(scan(self.root))
        config = dict(space='review', filters=False, rules=False)
        sender, receiver = (Journal(lib, config) for lib in (self.library, other))
        folder = Folder(self.root, (self.root / '.qianyu/sync').resolve())
        keep = self.library.save_tag('原标签')
        row_id = self.library.files()[0]['id']
        self.library.assign([row_id], [keep])
        self.library.note(row_id, '保留原备注')
        sender.prepare()
        sender.exchange(folder, lambda: False)
        receiver.prepare()
        receiver.receive(receiver.exchange(folder, lambda: False)[1])
        review = self.preview()
        apply_review(self.library, review, range(len(review.changes)))

        def receive_all():
            for attempt in range(20):
                _, incoming = receiver.exchange(folder, lambda: False)
                if not incoming:
                    return
                receiver.receive(incoming)
            self.fail('接收批次未结束')

        with patch('cloud.MAX_BYTES', 240):
            sender.prepare()
            batches = self.library.db.execute('SELECT name,outbox FROM cloud_log WHERE outbox IS NOT NULL').fetchall()
            self.assertGreater(len(batches), 1)
            for name, blob in batches:
                self.assertLessEqual(len(blob), 240)
                self.assertTrue(decode_batch(name, blob))
            original = folder.write
            def interrupt(name, blob):
                if name == sorted(b[0] for b in batches)[1]:
                    raise OSError('断开')
                original(name,blob)
            with patch.object(folder, 'write', interrupt), self.assertRaises(OSError):
                sender.exchange(folder, lambda: False)
            self.assertEqual(sender.exchange(folder, lambda: False)[0], len(batches)-1)
            receive_all()
            self.assertEqual(sum(len(r['tags']) for r in other.files()), 5)
            self.library.undo()
            sender.prepare()
            sender.exchange(folder, lambda: False)
            receive_all()
            kept = [r for r in other.files() if r['tags']]
            self.assertEqual(len(kept), 1)
            self.assertEqual(kept[0]['note'], '保留原备注')
            self.assertEqual([other.tags()[key]['name'] for key in kept[0]['tags']], ['原标签'])

    def test_oversized_record_rolls_back(self):
        journal = Journal(self.library, dict(space='review', filters=False, rules=False))
        for i in range(10):
            self.library.save_tag('标签' + str(i))
        self.library.note(self.library.files()[0]['id'], '过长' * 100)
        with patch('cloud.MAX_BYTES', 200), self.assertRaisesRegex(ValueError, '单条'):
            journal.prepare()
        self.assertFalse(self.library.db.execute('SELECT 1 FROM cloud_log').fetchone())
        self.assertFalse(self.library.db.execute('SELECT 1 FROM cloud_history').fetchone())
        journal.prepare()
        self.assertEqual(self.library.db.execute('SELECT count(*) FROM cloud_log').fetchone()[0], 1)

    def test_local_sync_overview(self):
        source = self.library
        self.assertEqual(sync_overview(source.database, 'room'), (0,0,False,[]))
        row = source.files()[0]
        source.note(row['id'], '现在的备注')
        journal = Journal(source, dict(space='room', filters=False, rules=False))
        journal.prepare()
        with source.db:
            journal.history('备注冲突 · 1 项', {('note', row['path']): '另一台设备'})
        before = source.db.total_changes
        batches, size, delayed, conflicts = sync_overview(source.database, 'room')
        self.assertEqual(batches, 1)
        self.assertGreater(size, 0)
        self.assertFalse(delayed)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(sync_overview(source.database, 'other'), (0,0,False,[]))
        self.assertEqual(conflict_notes(source.database, 'room', conflicts[0][0]),
                         [(row['path'], '现在的备注', '另一台设备')])
        with self.assertRaises(ValueError):
            conflict_notes(source.database, 'other', conflicts[0][0])
        self.assertEqual(source.db.total_changes, before)

    def test_merge_single_conflict_and_propagate(self):
        config = dict(space='merge',rules=False,filters=False)
        lib = self.library
        one,two = lib.files()[:2]
        lib.note(one['id'],'旧版本')
        lib.note(two['id'],'不变')
        lib.star([one['id']],True)
        journal = Journal(lib,config)
        journal.prepare()
        with lib.db:
            journal.history('备注冲突 · 2 项',{('note',one['path']):'副本', ('note',two['path']):None})
        version = sync_overview(lib.database,'merge')[3][0][0]
        notes = conflict_notes(lib.database,'merge',version)
        note = next(n for n in notes if n[0]==one['path'])
        journal.resolve_note(version,note,'合并后')
        journal.prepare()
        self.assertEqual([r['note'] for r in lib.files()[:2]],['合并后','不变'])
        self.assertTrue(lib.files()[0]['starred'])
        previous = sync_overview(lib.database,'merge')[3][0][0]
        self.assertEqual(conflict_notes(lib.database,'merge',previous),[(one['path'],'合并后','旧版本')])
        other = Library(self.root.parent/'目标库')
        self.addCleanup(other.db.close)
        other.sync(scan(self.root))
        data = [(n,decode_batch(n,b)) for n,b in lib.db.execute(
            'SELECT name,outbox FROM cloud_log ORDER BY name')]
        self.assertEqual(Journal(other,config).receive(data),0)
        self.assertEqual([r['note'] for r in other.files()[:2]],['合并后','不变'])
        journal.resolve_note(version,next(n for n in notes if n[0]==two['path']),'')
        self.assertEqual(lib.files()[1]['note'],'')
        before_clear = sync_overview(lib.database,'merge')[3][0][0]
        journal.restore(before_clear)
        self.assertEqual([r['note'] for r in lib.files()[:2]],['合并后','不变'])
        self.assertTrue(lib.files()[0]['starred'])
        journal.restore(previous)
        self.assertEqual([r['note'] for r in lib.files()[:2]],['旧版本','不变'])

    def test_conflict_rejects_stale_or_unavailable(self):
        lib = self.library
        journal = Journal(lib,dict(space='conflict',rules=False,filters=False))
        row = lib.files()[0]
        with lib.db:
            journal.history('备注冲突 · 1 项',{('note',row['path']):'副本'})
        version = sync_overview(lib.database,'conflict')[3][0][0]
        note = conflict_notes(lib.database,'conflict',version)[0]
        lib.note(row['id'],'后来修改')
        with self.assertRaisesRegex(ValueError,'改变'):
            journal.resolve_note(version,note,'不应写入')
        with self.assertRaisesRegex(ValueError,'过期'):
            journal.resolve_note(version+100,note,'不应写入')
        with self.assertRaisesRegex(ValueError,'副本'):
            journal.resolve_note(version,(row['path'],'后来修改','其他'),'不应写入')
        with patch('cloud.MAX_BYTES',160),self.assertRaisesRegex(ValueError,'上限'):
            journal.resolve_note(version,note,'合并'*200)
        with lib.db:
            lib.db.execute('UPDATE files SET missing=1 WHERE id=?',(row['id'],))
        self.assertIsNone(conflict_notes(lib.database,'conflict',version)[0][1])
        with self.assertRaisesRegex(ValueError,'改变'):
            journal.resolve_note(version,(row['path'],'后来修改','副本'),'不应写入')
        self.assertEqual(len(sync_overview(lib.database,'conflict')[3]),1)
        self.assertEqual(lib.files()[0]['note'],'后来修改')

    def test_stale_and_cancel(self):
        review = self.preview()
        self.file.write_bytes(b'changed after preview')
        with self.assertRaises(ValueError):
            apply_review(self.library, review, range(4))
        self.assertFalse(self.library.tags())
        self.assertIsNone(plan_review(self.library.files(), {}, self.plan, lambda: True))
        self.assertIsNone(automatic_review(self.library.files(), {}, stop=lambda: True))
        for name in ('../a', 'x/.qianyu/sync', 'C:/a', 'x\0bad', '.'):
            self.plan['files'][0]['path'] = name
            with self.assertRaises(ValueError):
                self.preview()

    def test_offline_clues(self):
        self.library.save_tag('协议', aliases='合同，协定')
        self.library.save_tag('会议', aliases='周会')
        self.library.save_tag('2026', '时间')
        data = automatic_review(self.library.files(), self.library.tags())
        self.assertEqual([item.label for item in data.changes].count('会议'), 1)
        self.assertEqual({item.label for item in data.changes}, {'协议', '会议', '2026-12-23'})
        apply_review(self.library, data, range(3))
        again = automatic_review(self.library.files(), self.library.tags())
        self.assertFalse(again.changes)
        self.assertEqual(again.existing, 3)

    def test_remote_scope_and_limits(self):
        rows = self.library.files()
        self.library.save_tag('合同')
        tags = self.library.tags()
        row = rows[0]
        row['note'] = '敏' * 1300
        with self.library.db:
            self.library.db.execute('INSERT INTO documents VALUES (?,?)', (row['id'], '文' * 3000))

        def remote(items, text=False):
            return remote_review(items, tags, self.library.database, 'http://localhost', 'mock', 'key',
                                 text, lambda: False, lambda message: None)
        with patch('review.new_api', return_value={'tags': ['合同', '合同', '陌生', 0]}) as mock:
            data = remote([row])
            self.assertEqual(len(data.changes), 1)
            self.assertEqual(json.loads(mock.call_args[0][4]), {'filename': row['name'], 'labels': ['合同']})
            remote([row], True)
            sent = json.loads(mock.call_args[0][4])
            self.assertEqual((len(sent['note']), len(sent['body'])), (1200, 2400))
            with self.assertRaises(ValueError):
                remote([row] * 21)
        with patch('review.new_api', side_effect=OSError('private key')):
            data = remote(rows * 2)
            self.assertEqual(data.requests, 3)
            self.assertNotIn('private key', str(data.warnings))
        self.assertFalse(any(r['tags'] for r in self.library.files()))
