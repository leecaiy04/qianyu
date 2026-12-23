import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cloud import recovery_files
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
