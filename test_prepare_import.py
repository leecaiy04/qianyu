import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from library import Library, scan
from prepare_import import prepare


class ImportPlan(unittest.TestCase):
    def test_round_trip(self):
        plan = json.loads(Path(__file__).with_name('examples').joinpath('folder-plan.json').read_text(encoding='utf8'))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_DATA_HOME=tmp, LOCALAPPDATA=tmp):
            root = Path(tmp) / 'docs'
            for name in (plan['files'][0]['path'], '项目甲/预算.txt', '项目甲二/文件.txt', '项目甲/.qianyu/test'):
                file = root / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.touch()
            data = prepare(root, plan)
            self.assertEqual([len(item['tags']) for item in data['files']], [3, 1])
            output = Path(tmp) / 'import.json'
            output.write_text(json.dumps(data), encoding='utf8')
            lib = Library(root)
            try:
                lib.sync(scan(root))
                lib.note(1, '原备注')
                lib.star([1], True)
                for _ in range(2):
                    self.assertEqual(lib.restore(output), (2, 0))
                self.assertEqual(sum(len(row['tags']) for row in lib.files()), 4)
                first = next(row for row in lib.files() if row['id']==1)
                self.assertTrue(first['starred'])
                self.assertEqual(first['note'], '原备注')
            finally:
                lib.db.close()
            for path in ('../非法', '未找到', '/绝对路径'):
                plan['folders'][0]['path'] = path
                with self.assertRaises(ValueError):
                    prepare(root, plan)
