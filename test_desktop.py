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
        from PyQt5.QtCore import QThreadPool, QEvent
        self.window.close()
        QThreadPool.globalInstance().waitForDone(10000)
        self.app.processEvents()
        self.window.deleteLater()
        self.app.sendPostedEvents(None,QEvent.DeferredDelete)

    def settle(self):
        from PyQt5.QtTest import QTest
        deadline = time.monotonic() + 10
        while self.window.worker or self.window.tool_job.current or self.window.query_job.current or self.window.updates.current:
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

    def test_scope_and_hierarchical_tag_picker(self):
        from PyQt5.QtCore import Qt
        from review_ui import TagPicker
        self.assertEqual([self.window.scope.itemText(i).split(' · ')[0] for i in range(self.window.scope.count())],
                         ['选中文件', '当前结果', '整个资料库'])
        tags = {
            1: dict(name='可研', category='项目阶段', aliases='', color='blue'),
            2: dict(name='初步设计', category='项目阶段', aliases='', color='green'),
            3: dict(name='专项债', category='项目资金', aliases='', color='orange'),
        }
        picker = TagPicker(tags, {1: Qt.Unchecked, 2: Qt.PartiallyChecked, 3: Qt.Unchecked},
                           {1: 0, 2: 1, 3: 0}, 2, self.window)
        self.addCleanup(picker.deleteLater)
        group = next(picker.topLevelItem(i) for i in range(picker.topLevelItemCount())
                     if picker.topLevelItem(i).text(0) == '项目阶段')
        group.setCheckState(0, Qt.Checked)
        self.app.processEvents()
        self.assertEqual(picker.states()[1], Qt.Checked)
        self.assertEqual(picker.states()[2], Qt.Checked)
        picker.filter('可研')
        group.setCheckState(0, Qt.Unchecked)
        picker.filter('')
        self.assertEqual(picker.states()[1], Qt.Unchecked)
        self.assertEqual(picker.states()[2], Qt.Checked)
        self.assertEqual(group.checkState(0), Qt.PartiallyChecked)

    def test_about_is_manual_and_works_without_library(self):
        from PyQt5 import QtWidgets as Ui
        from update_ui import AboutDialog
        from app_version import VERSION
        window = self.window
        self.assertTrue(window.more.isEnabled())
        self.assertFalse(any('更新' in b.text() for b in window.rail.findChildren(Ui.QPushButton)))
        def select_about(menu,point):
            actions = {item.text():item for item in menu.actions()}
            self.assertFalse(any('检查更新' in title for title in actions))
            actions['关于签屿…'].trigger()
        result=dict(latest='2.0.0',prerelease=True,newer=True,file='example.deb',size=1024)
        with patch.object(Ui.QMenu,'exec_',select_about),patch('update_ui.check',return_value=result) as check:
            window.more.click()
            dialog = window.findChild(AboutDialog)
            self.assertTrue(dialog.isVisible())
            self.assertTrue(any(VERSION in l.text() for l in dialog.findChildren(Ui.QLabel)))
            dialog.mode.setCurrentIndex(2)
            dialog.address.setText('user:pass@localhost:1234')
            dialog.check_button.click()
            check.assert_not_called()
            self.assertFalse(window.settings.contains('update/proxy'))
            dialog.address.setText('localhost:7890')
            dialog.check_button.click()
            self.settle()
            proxy='http://localhost:7890'
            check.assert_called_once_with(proxy=proxy)
            self.assertEqual(window.settings.value('update/proxy'),proxy)
            self.assertTrue(dialog.save_button.isVisible())
            with patch.object(Ui.QFileDialog,'getSaveFileName',return_value=('path.deb','')), \
                    patch('update_ui.download',return_value='path.deb') as download:
                dialog.save_button.click()
                self.settle()
                self.assertEqual(download.call_args[0][:3],(result,'path.deb',proxy))
                self.assertIn('SHA-256',dialog.status.text())
            dialog.close()
            window.load(self.home)
            self.settle()
            window.more.click()
            self.assertTrue(dialog.isVisible())
            check.assert_called_once()
            dialog.close()

    def test_ai_quick_start_opens_guide_or_settings(self):
        from PyQt5 import QtWidgets as Ui
        from widgets import HelpDialog
        def choose(dialog):
            self.assertIn('AI 推荐标签',dialog.informativeText())
            next(item for item in dialog.buttons() if item.text()=='打开完整教程').click()
        with patch.object(Ui.QMessageBox,'exec_',choose):
            self.window.ai_quick_start()
        self.app.processEvents()
        guide = self.window.findChild(HelpDialog)
        self.assertTrue(guide and guide.isVisible())
        self.assertEqual(guide.topics.count(),1)
        self.assertIn('第一次使用只配置 New API',guide.browser.toPlainText())
        guide.close()

    def test_scoped_refresh_and_full_rescan(self):
        from PyQt5 import QtWidgets as Ui
        root = self.home / '测试目录'
        for name in ('甲','乙'):
            (root/name).mkdir(parents=True)
            (root/name/'初始.txt').touch()
        w = self.window
        w.load(root)
        self.settle()
        root = w.library.root
        for name in ('甲','乙'):
            (root/name/'新增.txt').touch()
        with patch.object(Ui.QFileDialog,'getExistingDirectory',return_value=str(root/'甲')):
            w.refresh_folder()
            self.settle()
        self.assertEqual(len(w.rows),3)
        self.assertEqual(set(map(Path,w.directories)),{root,root/'甲',root/'乙'})
        w.library.configure('watch',True)
        w.folder_changed(str(root/'乙'))
        w.folder_changed(str(root/'乙'))
        w.auto_refresh()
        self.assertEqual(w.worker.scopes,('乙',))
        self.settle()
        self.assertEqual(len(w.rows),4)
        (root/'甲/初始.txt').unlink()
        w.refresh_button.click()
        self.assertEqual(w.worker.scopes,())
        self.settle()
        self.assertEqual(w.counts[3],1)

    def test_stop_scanner_keeps_index(self):
        from threading import Event
        root = self.home / '中断'
        root.mkdir()
        (root/'记录.txt').touch()
        w = self.window
        w.load(root)
        self.settle()
        gate = Event()
        def slow_scan(root, cancelled, *args):
            gate.wait(2)
            return None if cancelled() else {}
        with patch('library.scan',slow_scan):
            w.refresh()
            self.assertEqual(w.refresh_button.accessibleName(),'停止扫描')
            w.refresh_button.click()
            gate.set()
            self.settle()
        self.assertFalse(w.library.files()[0]['missing'])
        self.assertTrue(w.refresh_button.isEnabled())
        self.assertIn('已停止',w.statusBar().currentMessage())

    def test_new_mount_does_not_create_sync_folder(self):
        from sync_ui import transfer
        root = self.home / '可移除'
        root.mkdir()
        (root/'文件').touch()
        self.window.load(root)
        self.settle()
        root = self.window.library.root
        root.rename(root.with_name('离线'))
        root.mkdir()
        with self.assertRaisesRegex(OSError,'挂载'):
            transfer(root, {}, '', False, lambda:False)
        self.assertFalse((root/'.qianyu').exists())

    def test_batch_controls(self):
        from PyQt5 import QtWidgets as Ui
        from review_ui import ReviewOptions
        root = self.home/'测试'
        (root/'甲'/'乙').mkdir(parents=True)
        rows = [dict(path='甲/乙/%d'%i,name=str(i),missing=False,tags=[]) for i in range(25)]
        rows.extend([dict(path='甲/直接文件',missing=False,tags=[1]),
                     dict(path='甲二/其他',missing=False,tags=[]),dict(path='甲/失联',missing=True,tags=[])])
        for selection in (0,1,21):
            dialog = ReviewOptions(self.window,rows[:selection],rows[:22],rows,root/'甲'/'..',True)
            self.assertEqual(dialog.scope.currentIndex(),0 if selection else 1)
            self.assertTrue(dialog.start.isEnabled())
            self.assertFalse(dialog.text.isChecked())
            self.assertEqual((dialog.batch.value(),dialog.concurrent.value()),(10,1))
            self.assertEqual(dialog.batch.isHidden(),selection==1)
            self.assertEqual(dialog.concurrent.isHidden(),selection==1)
            self.assertEqual(len(dialog.rows),selection or 22)
            dialog.scope.setCurrentIndex(2)
            self.assertFalse(dialog.start.isEnabled())
            with patch.object(Ui.QFileDialog,'getExistingDirectory',return_value=str(root/'甲')):
                dialog.browse.click()
            self.assertEqual(len(dialog.rows),26)
            self.assertFalse(dialog.batch.isHidden())
            dialog.untagged.setChecked(True)
            self.assertEqual(len(dialog.rows),25)
            self.assertIn('3 次请求',dialog.hint.text())
            dialog.batch.setValue(5)
            self.assertIn('5 次请求',dialog.hint.text())
            with patch.object(Ui.QFileDialog,'getExistingDirectory',return_value=str(root.parent)):
                dialog.browse.click()
            self.assertFalse(dialog.rows)
            self.assertFalse(dialog.start.isEnabled())
            self.assertIn('当前资料库内',dialog.hint.text())
            dialog.scope.setCurrentIndex(3)
            self.assertEqual(len(dialog.rows),26)
            dialog.close()
        dialog = ReviewOptions(self.window,[],rows,rows,root)
        self.assertFalse(dialog.local_text.isChecked())
        dialog.mode.setCurrentIndex(2)
        self.assertTrue(dialog.local_text.isHidden())
        dialog.close()

    def test_ai_menu_and_confirmation(self):
        from PyQt5 import QtWidgets as Ui
        from review_ui import ReviewOptions
        w = self.window
        root = self.home/'资料库'
        root.mkdir()
        for i in range(25):
            (root/('%d.txt'%i)).touch()
        w.load(root)
        self.settle()
        w.library.save_tag('会议')
        w.rebuild()
        self.settle()
        w.listing.setCurrentIndex(w.model.index(0,0))
        menu = Ui.QMenu(w)
        w.recommend_actions(menu,w.selected())
        self.assertEqual([a.text() for a in menu.actions()],['AI 推荐标签…','本机推荐标签…'])
        def setup():
            w.api_keys['gateway'] = 'sample'
            w.settings.setValue('ai/gateway_model','demo')
            return True
        def inspect(dialog):
            self.assertEqual(len(dialog.rows),1)
            dialog.scope.setCurrentIndex(3)
            return 1
        with patch.object(ReviewOptions,'exec_',inspect),patch.object(w,'ai_settings',side_effect=setup), \
                patch.object(w,'confirm',return_value=False) as confirm,patch('main.remote_review') as request:
            menu.actions()[0].trigger()
            self.assertIn('整个资料库 · 25 个文件',confirm.call_args[0][0])
            request.assert_not_called()
            confirm.return_value = True
            with patch.object(w,'review_batch') as preview:
                menu.actions()[0].trigger()
                self.settle()
                self.assertEqual(len(request.call_args[0][0]),25)
                self.assertEqual(request.call_args[0][-2:],(10,1))
                preview.assert_called_once()
                self.assertTrue(w.stop_recommend.isHidden())

    def test_rule_dialog_and_retract(self):
        from PyQt5 import QtWidgets as Ui
        from review_ui import RuleManager, ReviewDialog
        root = self.home/'规则'
        root.mkdir()
        for name in ('会议甲.txt','会议乙.txt'):
            (root/name).touch()
        w = self.window
        w.load(root)
        self.settle()
        key = w.library.save_tag('纪要','文种')
        w.rebuild()
        self.settle()
        def inspect(dialog):
            if isinstance(dialog, RuleManager):
                dialog.search.setText('不存在')
                self.assertFalse(dialog.edit.isEnabled())
                dialog.search.setText('会议')
                self.assertTrue(dialog.history.isEnabled())
                self.assertEqual(dialog.selected_key(),key)
                return 3
            model = dialog.model
            if not dialog.model.review.removing:
                self.assertTrue(dialog.save_only.isEnabled())
                self.assertFalse(dialog.apply.isEnabled())
                self.assertEqual(model.rowCount(),2)
                dialog.search.setText('会议甲')
                dialog.filter()
                dialog.select_all.click()
                self.assertFalse(dialog.save_only.isEnabled())
            else:
                self.assertEqual(model.rowCount(),1)
                dialog.select_all.click()
            return 1
        with patch.object(Ui.QInputDialog,'getMultiLineText',return_value=('会议',True)), \
                patch.object(w,'confirm', return_value=True),patch.object(ReviewDialog,'exec_',return_value=2):
            w.rule(key)
            self.settle()
        self.assertFalse(any(row['tags'] for row in w.rows))
        self.assertEqual(w.library.option('rules'),{str(key):['会议']})
        with patch.object(Ui.QInputDialog,'getMultiLineText',return_value=('会议',True)), \
                patch.object(w,'confirm', return_value=True),patch.object(Ui.QDialog,'exec_',inspect):
            w.rule(key)
            self.settle()
            self.assertEqual([r['name'] for r in w.rows if r['tags']],['会议甲.txt'])
            w.manage_rules()
            self.settle()
            self.assertFalse(any(row['tags'] for row in w.rows))
            w.undo_tags()
            self.settle()
            self.assertEqual([r['name'] for r in w.rows if r['tags']],['会议甲.txt'])
            w.rule(key,disable=True)
            self.settle()
            self.assertFalse(w.library.option('rules'))
            self.assertEqual([r['name'] for r in w.rows if r['tags']],['会议甲.txt'])

    def test_image_scope_and_preview(self):
        from PyQt5 import QtWidgets as Ui
        from review_ui import ReviewDialog
        root = self.home / '凭证'
        root.mkdir()
        for name in ('小票.png','扫描件.JPG','略过.txt','不支持.svg'):
            (root/name).touch()
        w = self.window
        w.load(root)
        self.settle()
        w.library.save_tag('发票')
        w.rebuild()
        self.settle()
        w.listing.setCurrentIndex(w.model.index(next(i for i,r in enumerate(w.model.rows)
                                                      if r['name']=='小票.png'),0))
        self.settle()
        def choose(parent,title,label,options,*args):
            self.assertEqual(options,['选中的图片 · 1 张','当前筛选中的图片 · 2 张'])
            return options[0],True
        def show_report(message):
            self.assertIn('新识别 1 张',message.text())
            next(b for b in message.buttons() if '预览' in b.text()).click()
            return 0
        with patch.object(Ui.QInputDialog,'getItem',choose),patch.object(w,'confirm',return_value=True), \
                patch('documents.ocr_engine',return_value=('tool','chi_sim')), \
                patch('documents.recognize',return_value='项目发票') as recognize, \
                patch.object(Ui.QMessageBox,'exec_',show_report), \
                patch.object(ReviewDialog,'exec_',return_value=0) as review,patch('review.new_api') as remote:
            w.batch_ocr()
            self.settle()
            self.assertEqual(recognize.call_args[0][0].name,'小票.png')
            recognize.assert_called_once()
            review.assert_called_once()
            remote.assert_not_called()
        self.assertFalse(any(row['note'] or row['tags'] for row in w.library.files()))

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
        with patch.object(Ui.QDialog, 'exec_', side_effect=[2,3]), \
                patch.object(Ui.QInputDialog,'getMultiLineText',return_value=('合并结果',True)) as editor, \
                patch.object(self.window,'confirm',return_value=True):
            sync.overview()
            self.settle()
        self.assertEqual(editor.call_args[0][3],'当前\n\n副本')
        self.assertEqual(lib.files()[0]['note'],'合并结果')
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

    def test_taglyst_dimensions_and_view_modes(self):
        from PyQt5 import QtWidgets as Ui
        root = self.home / '多维库'
        (root / '专项债' / '2025').mkdir(parents=True)
        (root / '项目A').mkdir(parents=True)
        (root / '说明.txt').write_text('root', encoding='utf8')
        (root / '专项债' / '2025' / '申报.docx').write_text('a', encoding='utf8')
        (root / '项目A' / '效果图.png').write_bytes(b'')
        w = self.window
        w.load(root)
        self.settle()
        self.assertEqual(w.dim_stack.count(), 4)
        self.assertIn('专项债', w.folder_tree.nodes)
        w.select_folder('专项债')
        self.settle()
        self.assertEqual([r['name'] for r in w.model.rows], ['申报.docx'])
        self.assertTrue(w.clear.isVisible())
        w.select_folder('')
        self.settle()
        self.assertEqual(len(w.model.rows), 3)
        w.view_grid_btn.click()
        self.assertEqual(w.listing.viewMode(), Ui.QListView.IconMode)
        w.view_list_btn.click()
        self.assertEqual(w.listing.viewMode(), Ui.QListView.ListMode)
        w.listing.selectAll()
        self.app.processEvents()
        self.assertTrue(w.multi_sheet.isVisible())
        self.assertIn('3 个文件', w.multi_title.text())
