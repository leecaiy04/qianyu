import os
from pathlib import Path
import sys
import tempfile
from threading import Event, Timer
import time
import unittest
from unittest.mock import patch

from documents import clear_documents, command_text, index_images, ocr_engine, search_documents
from library import Library
from review import apply_review, automatic_review


class Images(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ,XDG_DATA_HOME=temp.name,LOCALAPPDATA=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.root = (Path(temp.name)/'图片').resolve()
        self.root.mkdir()
        for name in ('a.jpg','b.PNG','c.tiff'):
            (self.root/name).touch()
        self.lib = Library(self.root)
        self.addCleanup(self.lib.db.close)
        self.lib.refresh_index()
        self.rows = sorted(self.lib.files(),key=lambda row:row['path'])
        self.stop = Event()

    def index(self):
        with patch('documents.ocr_engine',return_value=('tool','chi_sim')):
            return index_images(self.root,self.lib.database,self.rows,self.stop.is_set,lambda status:None)

    def test_skip_resume_review_undo_and_clear(self):
        tag = self.lib.save_tag('费用',aliases='发票,Receipt')
        def interrupted(path, stop, engine):
            if path.name == 'b.PNG':
                self.stop.set()
            return 'Receipt'
        with patch('documents.recognize',side_effect=interrupted) as read:
            self.assertEqual(self.index(),(1,0,0,[]))
            self.assertEqual(read.call_count,2)
        self.stop.clear()
        with patch('documents.recognize',side_effect=['发票','空白']) as read:
            self.assertEqual(self.index(),(2,1,0,[]))
            self.assertEqual(read.call_count,2)
        with patch('documents.recognize') as read:
            self.assertEqual(self.index(),(0,3,0,[]))
            read.assert_not_called()
        db = self.lib.database
        self.assertIn(self.rows[0]['id'],search_documents(db,['receipt'],self.stop.is_set))
        self.assertFalse(automatic_review(self.rows,self.lib.tags()).changes)
        review = automatic_review(self.rows,self.lib.tags(),False,False,database=db)
        self.assertEqual([change.reason for change in review.changes],['图片文字 · receipt','图片文字 · 发票'])
        self.assertFalse(any(row['note'] or row['tags'] for row in self.lib.files()))
        apply_review(self.lib,review,[0])
        self.assertTrue(any(tag in row['tags'] for row in self.lib.files()))
        self.lib.undo()
        self.assertFalse(any(row['tags'] for row in self.lib.files()))
        clear_documents(db)
        self.assertFalse(search_documents(db,['receipt'],self.stop.is_set))

    def test_files_modified_during_and_after_recognition(self):
        def read(path, stop, engine):
            if path.name == 'a.jpg':
                path.write_bytes(b'now different')
            elif path.name == 'b.PNG':
                raise ValueError('坏图')
            return '文字'
        with patch('documents.recognize',side_effect=read):
            done, cached, failed, issues = self.index()
        self.assertEqual((done,cached,failed),(1,0,2))
        self.assertIn('改变',issues[0])
        self.assertIn('坏图',issues[1])
        (self.root/'c.tiff').write_bytes(b'updated')
        self.lib.refresh_index()
        self.assertFalse(self.lib.db.execute('SELECT 1 FROM documents').fetchone())

    def test_missing_and_stale_database_records(self):
        (self.root/'a.jpg').unlink()
        def read(path, stop, engine):
            if path.name=='b.PNG':
                with self.lib.db:
                    self.lib.db.execute('UPDATE files SET missing=1 WHERE path=?',(path.name,))
            return '文字'
        with patch('documents.recognize',side_effect=read) as reader:
            self.assertEqual(self.index()[:3],(1,0,2))
            self.assertEqual(reader.call_count,2)
        self.assertEqual(self.lib.db.execute('SELECT count(*) FROM documents').fetchone()[0],1)

    def test_languages_and_missing_tool(self):
        with patch('documents.shutil.which',return_value=None),self.assertRaisesRegex(ValueError,'Tesseract'):
            ocr_engine(None)
        with patch('documents.shutil.which',return_value='ocr'),patch('documents.command_text') as langs:
            langs.return_value = 'List\neng\nchi_sim\n'
            self.assertEqual(ocr_engine(None),('ocr','chi_sim+eng'))
            langs.return_value = 'List\neng\n'
            self.assertEqual(ocr_engine(None),('ocr','eng'))
            langs.return_value = 'List\nosd'
            with self.assertRaisesRegex(ValueError,'语言包'):
                ocr_engine(None)

    def test_cancel_and_timeout_blocked_process(self):
        args = [sys.executable,'-c','import time; time.sleep(15)']
        timer = Timer(0.25,self.stop.set)
        started = time.monotonic()
        timer.start()
        try:
            with self.assertRaises(InterruptedError):
                command_text(args,stop=self.stop.is_set)
        finally:
            timer.cancel()
        with self.assertRaises(ValueError):
            command_text(args,seconds=0.15)
        self.assertLess(time.monotonic()-started,5)
        self.assertEqual(command_text([sys.executable,'-c','print("ok")']),'ok')
