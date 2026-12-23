import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch


@unittest.skipUnless(importlib.util.find_spec('PyQt5'), '需要 PyQt5')
class Desktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PyQt5 import QtWidgets
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        from PyQt5.QtCore import QSettings
        from main import Window
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, XDG_DATA_HOME=temp.name, LOCALAPPDATA=temp.name)
        env.start()
        self.addCleanup(env.stop)
        settings = QSettings(str(self.home / 'test.ini'), QSettings.IniFormat)
        with patch('main.Core.QSettings', return_value=settings):
            self.window = Window()
        self.window.show()
        self.app.processEvents()
        self.addCleanup(self.close_window)

    def close_window(self):
        from PyQt5.QtCore import QThreadPool
        self.window.close()
        QThreadPool.globalInstance().waitForDone(10000)
        self.app.processEvents()

    def settle(self):
        from PyQt5.QtTest import QTest
        deadline = time.monotonic() + 10
        while self.window.worker or self.window.tool_job.current or self.window.query_job.current:
            self.assertLess(time.monotonic(), deadline)
            QTest.qWait(10)
        self.app.processEvents()

    def test_help_before_open(self):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest
        from widgets import HelpDialog
        QTest.keyClick(self.window, Qt.Key_F1)
        dialog = self.window.findChild(HelpDialog)
        self.assertTrue(dialog and dialog.isVisible())
        dialog.search.setText('Nextcloud WebDAV')
        self.assertIn('.qianyu/sync', dialog.browser.toPlainText())
        dialog.search.setText('不存在的关键词')
        self.assertFalse(dialog.topics.count())
        dialog.close()

    def test_batch_controls(self):
        from review_ui import ReviewOptions
        for selection in (0, 1, 21):
            dialog = ReviewOptions(self.window, selection, 42)
            self.assertEqual(dialog.scope.currentIndex(), 0 if selection else 1)
            dialog.mode.setCurrentIndex(3)
            self.assertEqual(dialog.start.isEnabled(), selection == 1)
            self.assertFalse(dialog.text.isChecked())
            self.assertFalse(dialog.scope.isEnabled())
            dialog.mode.setCurrentIndex(2)
            self.assertTrue(dialog.start.isEnabled())
            dialog.close()

    def test_local_conflict_dialog(self):
        from PyQt5 import QtWidgets as Ui
        from cloud import Journal
        root = self.home / '同步库'
        root.mkdir()
        (root / '示例.txt').touch()
        self.window.load(root)
        self.settle()
        sync = self.window.cloud
        sync.config = dict(space='demo', mode=1, folder=str(root / '.qianyu/sync'), native=False,
                           rules=False, filters=False)
        sync.pause()
        lib = self.window.library
        lib.note(lib.files()[0]['id'], '当前')
        journal = Journal(lib, sync.config)
        with lib.db:
            journal.history('备注冲突 · 1 项', {('note','示例.txt'): '副本'})
        shown = []
        def inspect(dialog):
            shown.append(dialog.windowTitle())
            if dialog.windowTitle() == '同步状态与冲突':
                return 2
            self.assertEqual([editor.toPlainText() for editor in dialog.findChildren(Ui.QPlainTextEdit)],
                             ['当前', '副本'])
            return 0
        with patch.object(Ui.QDialog, 'exec_', inspect):
            sync.overview()
            self.settle()
        self.assertEqual(shown, ['同步状态与冲突','备注冲突对照'])
        self.assertFalse((root/'.qianyu').exists())
        self.assertTrue(sync.paused)

    def test_preview_filter_apply_and_undo(self):
        from PyQt5 import QtWidgets as Ui
        from review_ui import ReviewDialog
        root = self.home / '资料库'
        (root / '项目甲/会议').mkdir(parents=True)
        (root / '项目甲/会议/2026-12-23 周会.pdf').touch()
        self.window.load(root)
        self.settle()
        plan = str(Path(__file__).parent / 'examples/folder-plan.json')
        selected = []

        def pick_date(dialog):
            self.assertEqual(dialog.model.rowCount(), 3)
            dialog.search.setText('时间/')
            self.assertFalse(dialog.select_all.isEnabled())
            dialog.filter()
            dialog.select_all.click()
            self.assertEqual(len(dialog.model.checked), 1)
            dialog.search.clear()
            dialog.only_checked.click()
            self.assertEqual(dialog.model.rowCount(), 1)
            dialog.only_checked.click()
            self.assertEqual(dialog.model.rowCount(), 3)
            dialog.search.setText('文种')
            dialog.filter()
            self.assertEqual(dialog.model.rowCount(), 1)
            self.assertIn('会议纪要', dialog.model.index(0, 1).data())
            selected.extend(dialog.model.checked)
            return Ui.QDialog.Accepted

        with patch.object(Ui.QFileDialog, 'getOpenFileName', return_value=(plan, '')), \
                patch.object(ReviewDialog, 'exec_', pick_date), \
                patch.object(self.window, 'confirm', return_value=True) as confirm:
            self.window.import_plan()
            self.settle()
            self.assertIn('1 项被当前筛选隐藏', confirm.call_args[0][0])
        self.assertEqual(len(selected), 1)
        self.assertEqual(len(self.window.tags), 1)
        self.assertEqual(next(iter(self.window.tags.values()))['name'], '2026-12-23')
        self.assertEqual(len(self.window.rows[0]['tags']), 1)
        self.window.undo_tags()
        self.settle()
        self.assertFalse(self.window.rows[0]['tags'])
