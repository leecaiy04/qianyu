import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from library import scan


class DirectoryScanCache(unittest.TestCase):
    def test_unchanged_directories_reuse_listing_but_stat_files(self):
        if os.name == 'nt':
            self.skipTest('Windows 目录时间不作为缓存依据')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            nested = root / '项目' / '会议'
            nested.mkdir(parents=True)
            document = nested / '记录.txt'
            document.write_text('第一版', encoding='utf8')
            cache = {}
            first = scan(root, directory_cache=cache)

            document.write_text('第二版内容', encoding='utf8')
            with patch('library.os.scandir', side_effect=AssertionError('不应重新列举目录')):
                second = scan(root, directory_cache=cache, cached_entries=first)

            self.assertEqual(set(first), set(second))
            self.assertNotEqual(first[str(Path('项目') / '会议' / '记录.txt').replace('\\', '/')],
                                second['项目/会议/记录.txt'])
            self.assertEqual(cache['version'], 1)

    def test_new_file_invalidates_changed_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'a.txt').write_text('a', encoding='utf8')
            cache = {}
            first = scan(root, directory_cache=cache)
            (root / 'b.txt').write_text('b', encoding='utf8')
            second = scan(root, directory_cache=cache, cached_entries=first)
            self.assertEqual(set(second), {'a.txt', 'b.txt'})

    def test_cancel_does_not_replace_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'a.txt').touch()
            cache = {}
            scan(root, directory_cache=cache)
            previous = repr(cache)
            self.assertIsNone(scan(root, cancelled=lambda: True, directory_cache=cache))
            self.assertEqual(repr(cache), previous)

    def test_read_error_keeps_previous_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'a.txt').touch()
            cache = {}
            first = scan(root, directory_cache=cache)
            previous = repr(cache)
            (root / 'new.txt').touch()
            with patch('library.os.scandir', side_effect=PermissionError('拒绝访问')):
                with self.assertRaises(OSError):
                    scan(root, directory_cache=cache, cached_entries=first)
            self.assertEqual(repr(cache), previous)
