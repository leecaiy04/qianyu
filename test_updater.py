import unittest
from unittest.mock import patch

from updater import check, version_key


class Updates(unittest.TestCase):
    def test_version_order(self):
        self.assertGreater(version_key('v1.10.0'), version_key('1.9.9'))
        self.assertEqual(version_key('alpha'), (0, 0, 0))

    def test_latest_non_draft_release(self):
        body = b'''[
          {"draft": true, "tag_name": "v9.0.0"},
          {"draft": false, "tag_name": "v1.10.0", "name": "New", "html_url": "https://example.invalid/new"},
          {"draft": false, "tag_name": "v1.9.8", "name": "Old"}
        ]'''
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return body
        with patch('updater.urlopen', return_value=Response()):
            result = check()
        self.assertEqual((result['latest'],result['newer'],result['url']),
                         ('1.10.0',True,'https://example.invalid/new'))
