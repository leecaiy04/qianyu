import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from library import Library


class BackupTest(unittest.TestCase):
    def test_protected(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_DATA_HOME=tmp, LOCALAPPDATA=tmp):
            lib = Library(Path(tmp)/'root')
            try:
                lib.sync({'a.txt': ('1','1',20,10)})
                lib.note(1,'私密备注')
                file = Path(tmp)/'test.qyb'
                lib.backup(file,'test-password')
                blob = file.read_bytes()
                self.assertNotIn('私密备注'.encode(),blob)
                lib.note(1,'')
                with self.assertRaises(ValueError):
                    lib.restore(file,'wrong')
                lib.restore(file,'test-password')
                self.assertEqual(lib.files()[0]['note'],'私密备注')
                file.write_bytes(blob[:-1])
                with self.assertRaises(ValueError):
                    lib.restore(file,'test-password')
            finally:
                lib.db.close()
