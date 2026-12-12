import os
import sqlite3
import sys
import traceback
from collections import Counter
from pathlib import Path

from PyQt5 import QtCore as Core, QtGui as Gui, QtWidgets as Ui
from PyQt5.QtCore import Qt

from library import COLORS, TYPES, Library, export_csv, filter_files, scan
from widgets import (ACCENT, BASE, MUTED, STYLE, FilePainter, Files, TagEditor, button,
                     file_size, file_symbol, icon, label, line, modified, preview)


VIEWS = ['全部文件', '我的星标', '未贴标签', '失联文件']


def needs_confirmation(path):
    if os.name == 'nt':
        return path.suffix.lower() in {
            '.exe', '.com', '.bat', '.cmd', '.ps1', '.msi', '.msp', '.vbs', '.vbe', '.js',
            '.jse', '.wsf', '.wsh', '.scr', '.pif', '.hta', '.reg', '.lnk', '.url', '.cpl', '.jar',
        }
    return path.suffix.lower() in ('.desktop','.sh','.run','.appimage','.exe') or os.access(path, os.X_OK)


class Scanner(Core.QThread):
    progress = Core.pyqtSignal(int)

    def __init__(self, folder):
        super().__init__()
        self.folder = folder
        self.result = self.error = None

    def run(self):
        try:
            self.result = scan(self.folder, self.isInterruptionRequested, self.progress.emit)
        except Exception as error:
            self.error = str(error)


class Window(Ui.QMainWindow):
    def __init__(self):
        super().__init__()
        available = Ui.QApplication.primaryScreen().availableGeometry()
        self.resize(min(1230, available.width() - 36), min(765, available.height() - 60))
        self.setWindowTitle('签屿 · 文件标签管理')
        self.setWindowIcon(Gui.QIcon(str(BASE / 'qianyu.svg')))
        self.setAcceptDrops(True)
        self.settings = Core.QSettings('qianyu', 'qianyu')
        self.library = self.worker = self.note_row = None
        self.pdf = None
        self.pdf_tool = Core.QStandardPaths.findExecutable('pdftoppm')
        self.view = 0
        self.rows, self.tags, self.filters = [], {}, set()
        self.model = Files()
        container = Ui.QWidget()
        self.setCentralWidget(container)
        layout = Ui.QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.rail = self.make_sidebar()
        self.middle = self.make_middle()
        self.detail = self.make_detail()
        layout.addWidget(self.rail)
        layout.addWidget(self.middle, 1)
        layout.addWidget(self.detail)
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().setStyleSheet('background:#f4f7fa;color:#61778a;font-size:12px;')
        self.keys = []
        for sequence, action in [('Ctrl+O', self.choose), ('F5', self.refresh), ('Ctrl+F', self.search.setFocus),
                                 ('Ctrl+T', self.batch), ('Escape', self.clear_filters),
                                 ('Ctrl+N', self.edit_tag)]:
            shortcut = Ui.QShortcut(Gui.QKeySequence(sequence), self)
            shortcut.activated.connect(action)
            self.keys.append(shortcut)
        self.history = self.settings.value('folders', [], type=list)
        self.rebuild()
        if self.history:
            self.load(self.history[0])

    def make_sidebar(self):
        rail = Ui.QWidget()
        rail.setObjectName('rail')
        rail.setFixedWidth(216)
        layout = Ui.QVBoxLayout(rail)
        layout.setContentsMargins(14, 18, 14, 12)
        logo = label('')
        logo.setPixmap(self.windowIcon().pixmap(34, 34))
        layout.addLayout(line(logo, label('签屿', 21, ACCENT, True), None,
                              button('folder-plus','打开资料库',self.choose)))
        layout.addSpacing(10)
        self.folders = Ui.QComboBox()
        self.folders.addItem('选择资料库')
        self.folders.setSizeAdjustPolicy(Ui.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.folders.activated.connect(self.switch)
        layout.addWidget(self.folders)
        layout.addSpacing(10)
        self.views = Ui.QListWidget()
        self.views.setFixedHeight(150)
        self.views.setIconSize(Core.QSize(18,18))
        self.views.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.views.currentRowChanged.connect(self.change_view)
        layout.addWidget(self.views)
        self.new_tag = button('plus','新建标签',self.edit_tag)
        layout.addLayout(line(label('标签', 13, MUTED, True), None, self.new_tag))
        self.find_tag = Ui.QLineEdit()
        self.find_tag.setPlaceholderText('查找标签')
        self.find_tag.setClearButtonEnabled(True)
        self.find_tag.textChanged.connect(self.show_tags)
        layout.addWidget(self.find_tag)
        self.tag_list = Ui.QListWidget()
        self.tag_list.setIconSize(Core.QSize(17,17))
        self.tag_list.setSelectionMode(Ui.QAbstractItemView.MultiSelection)
        self.tag_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tag_list.itemClicked.connect(self.toggle_tag)
        self.tag_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tag_list.customContextMenuRequested.connect(self.tag_menu)
        layout.addWidget(self.tag_list, 1)
        self.logic = Ui.QComboBox()
        self.logic.addItems(['标签：同时包含', '标签：包含任一'])
        self.logic.currentIndexChanged.connect(self.filter)
        layout.addWidget(self.logic)
        return rail

    def make_middle(self):
        middle = Ui.QWidget()
        middle.setObjectName('middle')
        middle.setMinimumWidth(445)
        layout = Ui.QVBoxLayout(middle)
        layout.setContentsMargins(18, 18, 18, 12)
        layout.setSpacing(12)
        self.search = Ui.QLineEdit()
        self.search.setMinimumHeight(35)
        self.search.addAction(icon('search'), Ui.QLineEdit.LeadingPosition)
        self.search.setPlaceholderText('搜索文件、路径、标签和备注')
        self.search.setClearButtonEnabled(True)
        self.debounce = Core.QTimer(self, singleShot=True, interval=160)
        self.debounce.timeout.connect(self.filter)
        self.search.textChanged.connect(lambda: self.debounce.start())
        self.refresh_button = button('refresh-cw', '刷新资料库', self.refresh)
        self.more = button('ellipsis', '资料库操作', self.menu)
        layout.addLayout(line(self.search, self.refresh_button,
                              button('panel-right','显示或隐藏详情',self.toggle_detail), self.more))
        self.title = label(VIEWS[0], 18, bold=True)
        self.count = label('', 13, MUTED)
        self.star = button('star','切换星标', self.toggle_star)
        self.assign = button('tags','批量管理标签', self.batch, '贴标签', True)
        layout.addLayout(line(self.title, self.count, None, self.star, self.assign))
        self.kind, self.days, self.sort = Ui.QComboBox(), Ui.QComboBox(), Ui.QComboBox()
        self.kind.addItems(['全部类型', *TYPES, '其他'])
        self.days.addItems(['修改时间', '近 7 天', '近 30 天', '近 1 年'])
        self.sort.addItems(['最新修改', '文件名称', '文件大小'])
        for combo in (self.kind, self.days, self.sort):
            combo.currentIndexChanged.connect(self.filter)
        self.clear = button('x', '清空所有筛选', self.clear_filters)
        layout.addLayout(line(self.kind, self.days, self.sort, None, self.clear))
        self.active_tags = label('', 13, ACCENT)
        self.active_tags.setWordWrap(True)
        self.active_tags.setMaximumHeight(46)
        layout.addWidget(self.active_tags)
        self.listing = Ui.QListView()
        self.listing.setModel(self.model)
        self.listing.setItemDelegate(FilePainter(self.listing))
        self.listing.setUniformItemSizes(True)
        self.listing.setMouseTracking(True)
        self.listing.setSelectionMode(Ui.QAbstractItemView.ExtendedSelection)
        self.listing.setVerticalScrollMode(Ui.QAbstractItemView.ScrollPerPixel)
        self.listing.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.listing.selectionModel().selectionChanged.connect(self.details)
        self.listing.doubleClicked.connect(self.open_file)
        self.listing.clicked.connect(self.click_row)
        self.listing.setContextMenuPolicy(Qt.CustomContextMenu)
        self.listing.customContextMenuRequested.connect(self.file_menu)
        layout.addWidget(self.listing, 1)
        self.empty = Ui.QWidget()
        empty_layout = Ui.QVBoxLayout(self.empty)
        empty_layout.addStretch()
        picture = label('')
        picture.setPixmap(icon('folder-open', ACCENT).pixmap(58, 58))
        empty_layout.addWidget(picture, alignment=Qt.AlignCenter)
        self.empty_label = label('', 16, MUTED)
        empty_layout.addWidget(self.empty_label, alignment=Qt.AlignCenter)
        self.start = button('folder-plus', '选择资料库文件夹', self.choose, '打开文件夹', True)
        empty_layout.addWidget(self.start, alignment=Qt.AlignCenter)
        empty_layout.addStretch()
        layout.addWidget(self.empty, 1)
        return middle

    def make_detail(self):
        detail = Ui.QWidget()
        detail.setObjectName('detail')
        detail.setFixedWidth(282)
        layout = Ui.QVBoxLayout(detail)
        layout.setContentsMargins(16, 19, 16, 12)
        layout.addLayout(line(label('文件详情',15,bold=True), None, button('x','收起',self.toggle_detail)))
        self.hint = label('未选择文件',14,MUTED)
        self.hint.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.hint, 1)
        self.sheet = Ui.QWidget()
        sheet = Ui.QVBoxLayout(self.sheet)
        sheet.setContentsMargins(0, 7, 0, 0)
        sheet.setSpacing(10)
        self.picture = label('')
        self.picture.setAlignment(Qt.AlignCenter)
        self.picture.setFixedSize(250, 180)
        self.picture.setStyleSheet('background:#f5f8fa;border-radius:6px;')
        self.excerpt = Ui.QPlainTextEdit()
        self.excerpt.setReadOnly(True)
        self.excerpt.setFixedHeight(180)
        self.excerpt.setStyleSheet('background:#f5f8fa;border:none;font-size:13px;')
        self.preview_area = Ui.QStackedWidget()
        self.preview_area.setFixedSize(250, 180)
        self.preview_area.addWidget(self.picture)
        self.preview_area.addWidget(self.excerpt)
        self.filename = label('',15,bold=True)
        self.filename.setFixedWidth(248)
        self.filename.setWordWrap(True)
        self.filename.setMaximumHeight(65)
        self.filename.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.meta = label('',12,MUTED)
        self.location = label('',12,MUTED)
        self.location.setFixedWidth(248)
        self.open_button = button('external-link','用默认程序打开',self.open_file,'打开')
        self.reveal_button = button('folder-open','打开所在目录',lambda:self.open_file(folder=True))
        for widget in (self.preview_area, self.filename, self.meta, self.location):
            sheet.addWidget(widget)
        sheet.addLayout(line(self.open_button, self.reveal_button, button('copy','复制路径',self.copy_path),None))
        sheet.addLayout(line(label('标签',14,bold=True),None,button('plus','管理标签',self.batch)))
        self.chips = Ui.QListWidget()
        self.chips.setFlow(Ui.QListView.LeftToRight)
        self.chips.setWrapping(True)
        self.chips.setSpacing(2)
        self.chips.setResizeMode(Ui.QListView.Adjust)
        self.chips.setMinimumHeight(50)
        self.chips.setMaximumHeight(100)
        self.chips.setSelectionMode(Ui.QAbstractItemView.NoSelection)
        self.chips.itemClicked.connect(self.detach)
        sheet.addWidget(self.chips)
        sheet.addWidget(label('备注',14,bold=True))
        self.note = Ui.QPlainTextEdit()
        self.note.setMinimumHeight(68)
        self.note.setPlaceholderText('添加备注')
        self.note_timer = Core.QTimer(self, singleShot=True, interval=450)
        self.note_timer.timeout.connect(self.save_note)
        self.note.textChanged.connect(lambda: self.note_timer.start())
        sheet.addWidget(self.note, 1)
        layout.addWidget(self.sheet, 1)
        return detail

    def toggle_detail(self):
        self.detail.setVisible(self.detail.isHidden())

    def choose(self):
        if self.worker:
            return
        path = Ui.QFileDialog.getExistingDirectory(self,'选择资料库文件夹')
        if path:
            self.load(path)

    def switch(self, number):
        if number == len(self.history):
            self.folders.setCurrentIndex(0)
            self.choose()
        elif number > 0:
            self.load(self.history[number])

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if not self.worker and len(urls) == 1 and urls[0].isLocalFile() and Path(urls[0].toLocalFile()).is_dir():
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.load(event.mimeData().urls()[0].toLocalFile())
        event.acceptProposedAction()

    def load(self, folder):
        if self.worker:
            return
        self.save_note()
        library = Library(folder)
        if self.library:
            self.library.db.close()
        self.library = library
        path = str(library.root)
        self.history = [path] + [name for name in self.history if name != path]
        self.settings.setValue('folders', self.history)
        self.folders.clear()
        for index, name in enumerate(self.history):
            self.folders.addItem(icon('folder'), Path(name).name or name)
            self.folders.setItemData(index, name, Qt.ToolTipRole)
        self.folders.addItem(icon('folder-plus'), '打开其他文件夹…')
        self.folders.setCurrentIndex(0)
        self.folders.setToolTip(path)
        self.setWindowTitle('%s · 签屿' % path)
        self.view = 0
        self.find_tag.clear()
        self.listing.clearSelection()
        self.clear_filters()
        self.rebuild()
        self.refresh()

    def refresh(self):
        if self.worker or not self.library:
            return
        self.worker = Scanner(self.library.root)
        self.folders.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.statusBar().showMessage('正在扫描…')
        self.worker.progress.connect(lambda count: self.statusBar().showMessage('已扫描 %d 个文件' % count))
        self.worker.finished.connect(self.scanned)
        self.worker.start()

    def scanned(self):
        worker, self.worker = self.worker, None
        self.folders.setEnabled(True)
        self.refresh_button.setEnabled(True)
        if worker.error:
            self.statusBar().showMessage('扫描失败，保留原索引。' + worker.error)
            Ui.QMessageBox.warning(self, '扫描失败', worker.error)
        elif worker.result is not None:
            moves = self.library.sync(worker.result)
            self.rebuild()
            self.statusBar().showMessage('已刷新 %d 个文件，识别到 %d 个改名或移动的文件' % (len(worker.result), moves), 5500)

    def rebuild(self):
        self.save_note()
        if self.library:
            self.tags = self.library.tags()
            self.rows = self.library.files()
        available = [row for row in self.rows if not row['missing']]
        counts = [len(available),sum(row['starred'] for row in available),
                  sum(not row['tags'] for row in available),len(self.rows)-len(available)]
        self.views.blockSignals(True)
        self.views.clear()
        for number, symbol in enumerate(['files','star','tag','triangle-alert']):
            item = Ui.QListWidgetItem(icon(symbol), '%s     %d' % (VIEWS[number], counts[number]))
            item.setSizeHint(Core.QSize(155, 36))
            self.views.addItem(item)
        self.views.setCurrentRow(self.view)
        self.views.blockSignals(False)
        self.filters.intersection_update(self.tags)
        self.tag_counts = Counter(key for row in available for key in row['tags'])
        self.show_tags()
        for widget in (self.more,self.new_tag):
            widget.setEnabled(bool(self.library))
        for widget in (self.folders,self.refresh_button):
            widget.setEnabled(bool(self.library) and not self.worker)
        self.filter()

    def show_tags(self):
        scroll = self.tag_list.verticalScrollBar().value()
        self.tag_list.clear()
        group = None
        needle = self.find_tag.text().casefold()
        for key, tag in self.tags.items():
            if needle not in ' '.join([tag['category'],tag['name'],tag['aliases']]).casefold():
                continue
            if group != tag['category']:
                group = tag['category']
                heading = Ui.QListWidgetItem(group or '未分组')
                heading.setFlags(Qt.NoItemFlags)
                heading.setForeground(Gui.QColor(MUTED))
                self.tag_list.addItem(heading)
            item = Ui.QListWidgetItem(icon('tag', COLORS[tag['color']]),
                                      '%s    %d' % (tag['name'], self.tag_counts[key]))
            item.setToolTip(tag['name'] + '\n' + tag['aliases'])
            item.setData(Qt.UserRole,key)
            self.tag_list.addItem(item)
            item.setSelected(key in self.filters)
        self.tag_list.verticalScrollBar().setValue(scroll)

    def change_view(self, number):
        self.view = number
        self.filters.clear()
        self.show_tags()
        self.filter()

    def toggle_tag(self, item):
        key = item.data(Qt.UserRole)
        if key is not None:
            if self.view == 2:
                self.view = 0
                self.views.setCurrentRow(0)
            self.filters.symmetric_difference_update({key})
            self.show_tags()
            self.filter()

    def clear_filters(self):
        self.filters.clear()
        self.search.clear()
        self.kind.setCurrentIndex(0)
        self.days.setCurrentIndex(0)
        self.show_tags()
        self.filter()

    def selected(self):
        return [self.model.rows[index.row()] for index in self.listing.selectedIndexes()]

    def filter(self):
        self.save_note()
        selected = {row['id'] for row in self.selected()}
        scroll = self.listing.verticalScrollBar().value()
        rows = list(filter_files(self.rows, self.tags, self.view, self.filters,
                                 not self.logic.currentIndex(), self.search.text(),
                                 self.kind.currentText() if self.kind.currentIndex() else '',
                                 [0,7,30,365][self.days.currentIndex()]))
        if self.sort.currentIndex() == 1:
            rows.sort(key=lambda row: row['name'].casefold())
        elif self.sort.currentIndex() == 2:
            rows.sort(key=lambda row: -row['size'])
        self.model.reset(rows, self.tags)
        self.empty.setVisible(not rows)
        self.listing.setVisible(bool(rows))
        self.empty_label.setText('还没有打开资料库' if not self.library else '没有符合条件的文件')
        self.start.setVisible(not self.library)
        self.title.setText(VIEWS[self.view])
        self.count.setText('%d 项' % len(rows))
        names = '  ·  '.join(self.tags[key]['name'] for key in sorted(self.filters))
        self.active_tags.setVisible(bool(names))
        self.active_tags.setText(names)
        self.active_tags.setToolTip(names)
        preserved = Core.QItemSelection()
        for number, row in enumerate(rows):
            if row['id'] in selected:
                position = self.model.index(number)
                preserved.select(position,position)
        if preserved:
            self.listing.selectionModel().select(preserved, Core.QItemSelectionModel.Select)
            self.listing.verticalScrollBar().setValue(scroll)
        self.details()

    def save_note(self):
        self.note_timer.stop()
        if self.note_row is not None:
            text = self.note.toPlainText()
            if text != self.note_row['note']:
                self.library.note(self.note_row['id'], text)
                self.note_row['note'] = text
                self.statusBar().showMessage('备注已保存', 1800)

    def safe_path(self, row):
        path = self.library.root / row['path']
        if row['missing'] or not path.is_file() or path.resolve() != path:
            raise OSError('文件已移动或不可用，请刷新资料库。')
        return path

    def details(self):
        self.save_note()
        if self.pdf:
            self.pdf.kill()
            self.pdf = None
        self.note_row = None
        chosen = self.selected()
        self.assign.setEnabled(bool(chosen))
        self.star.setEnabled(bool(chosen))
        filled = bool(chosen) and all(row['starred'] for row in chosen)
        self.star.setIcon(icon('star', '#df9418' if filled else MUTED, filled))
        self.hint.setVisible(len(chosen) != 1)
        if len(chosen) != 1:
            self.sheet.hide()
            self.hint.setText('已选择 %d 个文件' % len(chosen) if chosen else '未选择文件')
            return
        row = chosen[0]
        self.filename.setText(row['name'])
        self.filename.setToolTip(row['name'])
        self.meta.setText('%s  ·  %s  ·  %s' % (row['kind'], file_size(row['size']), modified(row)))
        path = self.library.root / row['path']
        self.location.setText(self.location.fontMetrics().elidedText(str(path.parent), Qt.ElideMiddle, 246))
        self.location.setToolTip(str(path))
        content = None
        ready = False
        try:
            self.safe_path(row)
            ready = True
            content = preview(path, row, 246)
        except Exception as error:
            self.statusBar().showMessage('预览不可用：%s' % error, 3500)
        self.open_button.setEnabled(ready)
        self.reveal_button.setEnabled(ready)
        if isinstance(content, str):
            self.preview_area.setCurrentWidget(self.excerpt)
            self.excerpt.setPlainText(content)
        else:
            self.preview_area.setCurrentWidget(self.picture)
            self.picture.setPixmap(content or icon(*file_symbol(row)).pixmap(64,64))
            if ready and self.pdf_tool and path.suffix.lower() == '.pdf':
                self.pdf_preview(path)
        self.chips.clear()
        for key in sorted(row['tags']):
            tag = self.tags[key]
            chip = Ui.QListWidgetItem(tag['name'] + '  ×')
            chip.setData(Qt.UserRole,key)
            chip.setToolTip('移除标签：' + tag['name'])
            color = Gui.QColor(COLORS[tag['color']])
            chip.setForeground(color)
            color.setAlpha(22)
            chip.setBackground(color)
            self.chips.addItem(chip)
        self.note_row = row
        self.note.blockSignals(True)
        self.note.setPlainText(row['note'])
        self.note.blockSignals(False)
        self.sheet.show()

    def pdf_preview(self, path):
        process = Core.QProcess(self)
        self.pdf = process

        def finished(code, status):
            if self.pdf is process:
                self.pdf = None
                page = Gui.QPixmap()
                if code == 0 and page.loadFromData(process.readAllStandardOutput()):
                    self.picture.setPixmap(page.scaled(246, 176, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            process.deleteLater()

        process.finished.connect(finished)
        process.start(self.pdf_tool, ['-f','1','-l','1','-singlefile','-scale-to','520','-png',str(path)])
        Core.QTimer.singleShot(5000, lambda: process.kill() if self.pdf is process else None)

    def click_row(self, index):
        point = self.listing.viewport().mapFromGlobal(Gui.QCursor.pos())
        if point.x() >= self.listing.viewport().width() - 38:
            row = self.model.rows[index.row()]
            self.library.star([row['id']], not row['starred'])
            self.rebuild()

    def toggle_star(self):
        rows = self.selected()
        if rows:
            self.library.star([row['id'] for row in rows], not all(row['starred'] for row in rows))
            self.rebuild()

    def open_file(self, index=None, folder=False):
        if not self.selected():
            return
        row = self.model.rows[index.row()] if index is not None else self.selected()[0]
        path = self.safe_path(row)
        if folder:
            path = path.parent
        elif needs_confirmation(path):
            if not self.confirm('打开此文件可能会运行程序，仍要继续吗？\n' + path.name):
                return
        if not Gui.QDesktopServices.openUrl(Core.QUrl.fromLocalFile(str(path))):
            raise OSError('无法打开文件，请检查默认应用。')

    def copy_path(self):
        text = '\n'.join(str(self.library.root / row['path']) for row in self.selected())
        Ui.QApplication.clipboard().setText(text)
        self.statusBar().showMessage('已复制路径',1800)

    def file_menu(self, point):
        index = self.listing.indexAt(point)
        if not index.isValid():
            return
        if index not in self.listing.selectedIndexes():
            self.listing.setCurrentIndex(index)
        menu = Ui.QMenu(self)
        if len(self.selected()) == 1:
            menu.addAction('打开', lambda: self.open_file())
            menu.addAction('打开所在目录', lambda: self.open_file(folder=True))
        menu.addAction('复制路径', self.copy_path)
        menu.addSeparator()
        menu.addAction('贴标签', self.batch)
        menu.addAction('切换星标', self.toggle_star)
        menu.exec_(self.listing.viewport().mapToGlobal(point))
        menu.deleteLater()

    def confirm(self, message):
        dialog = Ui.QMessageBox(Ui.QMessageBox.Question, '签屿', '', parent=self)
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(message)
        yes = dialog.addButton('确定', Ui.QMessageBox.AcceptRole)
        dialog.addButton('取消', Ui.QMessageBox.RejectRole)
        dialog.exec_()
        return dialog.clickedButton() == yes

    def edit_tag(self, key=None):
        if not self.library:
            return
        dialog = TagEditor(self, self.tags.get(key, {}))
        while dialog.exec_():
            try:
                saved = self.library.save_tag(*dialog.values(), key=key)
            except (ValueError, sqlite3.IntegrityError) as error:
                Ui.QMessageBox.warning(dialog, '无法保存', '标签名已存在' if isinstance(error,sqlite3.IntegrityError) else str(error))
                continue
            self.rebuild()
            return saved

    def tag_menu(self, point):
        item = self.tag_list.itemAt(point)
        if not item or item.data(Qt.UserRole) is None:
            return
        key = item.data(Qt.UserRole)
        menu = Ui.QMenu(self)
        if self.selected():
            menu.addAction('贴到所选文件', lambda: self.apply_tag(key))
            menu.addAction('从所选文件移除', lambda: self.apply_tag(key, True))
            menu.addSeparator()
        menu.addAction('编辑标签和分组', lambda: self.edit_tag(key))
        menu.addAction('删除标签', lambda: self.delete_tag(key))
        menu.exec_(self.tag_list.viewport().mapToGlobal(point))
        menu.deleteLater()

    def apply_tag(self, key, remove=False):
        ids = [row['id'] for row in self.selected()]
        self.library.assign(ids, [] if remove else [key], [key] if remove else [])
        self.rebuild()

    def detach(self, item):
        self.apply_tag(item.data(Qt.UserRole), True)

    def delete_tag(self, key):
        if self.confirm('从本库所有文件移除标签「%s」？原文件不会被删除。' % self.tags[key]['name']):
            self.library.delete_tag(key)
            self.rebuild()

    def batch(self):
        rows = self.selected()
        if not rows:
            return
        dialog = Ui.QDialog(self)
        dialog.setWindowTitle('管理标签 · %d 个文件' % len(rows))
        dialog.resize(390, 475)
        layout = Ui.QVBoxLayout(dialog)
        search = Ui.QLineEdit()
        search.setPlaceholderText('查找标签')
        search.setClearButtonEnabled(True)
        choices = Ui.QListWidget()
        choices.setSelectionMode(Ui.QAbstractItemView.NoSelection)
        layout.addWidget(search)
        layout.addWidget(choices)
        original = {}
        totals = Counter(key for row in rows for key in row['tags'])

        def add_item(key, checked=False):
            tag = self.tags[key]
            title = (tag['category'] + ' / ' if tag['category'] else '') + tag['name']
            count = totals[key]
            state = Qt.Checked if count == len(rows) else (Qt.PartiallyChecked if count else Qt.Unchecked)
            item = Ui.QListWidgetItem(icon('tag', COLORS[tag['color']]), title)
            item.setData(Qt.UserRole, key)
            item.setCheckState(Qt.Checked if checked else state)
            original[key] = state
            choices.addItem(item)

        def create():
            key = self.edit_tag()
            if key:
                search.clear()
                add_item(key, True)
                choices.scrollToBottom()

        def narrow(text):
            for number in range(choices.count()):
                item = choices.item(number)
                item.setHidden(text.casefold() not in item.text().casefold())

        for key in self.tags:
            add_item(key)
        search.textChanged.connect(narrow)
        layout.addLayout(line(button('plus','新建标签',create,'新建'),None,
                              button('x','取消',dialog.reject,'取消'),button('check','应用',dialog.accept,'应用',True)))
        if dialog.exec_():
            add, remove = [], []
            for number in range(choices.count()):
                item = choices.item(number)
                key = item.data(Qt.UserRole)
                if item.checkState() != original[key]:
                    (add if item.checkState() == Qt.Checked else remove).append(key)
            self.library.assign([row['id'] for row in rows], add, remove)
            self.rebuild()
        dialog.deleteLater()

    def menu(self):
        menu = Ui.QMenu(self)
        menu.addAction('打开其他资料库…', self.choose)
        menu.addAction('导入 TagLyst 文件名标签…', self.import_tags).setEnabled(not self.worker)
        menu.addSeparator()
        menu.addAction('导出当前结果为 CSV…', lambda: self.output(True))
        menu.addAction('备份全库标签和备注…', lambda: self.output(False))
        menu.addAction('合并 JSON 备份…', self.restore).setEnabled(not self.worker)
        menu.exec_(self.more.mapToGlobal(Core.QPoint(0,self.more.height())))
        menu.deleteLater()

    def output(self, as_csv):
        self.save_note()
        suffix = '.csv' if as_csv else '.json'
        filename = Ui.QFileDialog.getSaveFileName(self, '导出到新文件', '签屿' + suffix, '*' + suffix)[0]
        if filename:
            if not filename.lower().endswith(suffix):
                filename += suffix
            if as_csv:
                export_csv(filename, self.model.rows, self.tags)
            else:
                self.library.backup(filename)
            self.statusBar().showMessage('已保存至 ' + filename, 6000)

    def merged(self, counts):
        self.rebuild()
        Ui.QMessageBox.information(self,'导入完成','匹配 %d 个文件，跳过 %d 个未匹配的路径。' % counts)

    def import_tags(self):
        if self.confirm('读取本库 TagLyst 配置和文件名标签（默认 #），合并标签与星标？\n普通文件名中的分隔符也可能被识别。不会改名或写回原库。'):
            self.save_note()
            self.merged(self.library.import_taglyst())

    def restore(self):
        filename = Ui.QFileDialog.getOpenFileName(self,'选择签屿备份','','JSON (*.json)')[0]
        if filename and self.confirm('按相对路径合并到当前库？已有的备注和同名标签定义将保留。'):
            self.save_note()
            self.merged(self.library.restore(filename))

    def closeEvent(self, event):
        self.save_note()
        if self.pdf:
            self.pdf.kill()
            self.pdf.waitForFinished(1000)
        if self.worker:
            self.worker.requestInterruption()
            self.worker.wait()
        if self.library:
            self.library.db.close()
        event.accept()


def report_error(kind, error, trace):
    traceback.print_exception(kind, error, trace)
    message = '文件已存在，请换一个新文件名。' if isinstance(error,FileExistsError) else str(error)
    box = Ui.QMessageBox(Ui.QMessageBox.Warning, '操作未完成', '')
    box.setTextFormat(Qt.PlainText)
    box.setText(message[:600])
    box.exec_()


def main():
    Ui.QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    app = Ui.QApplication(sys.argv)
    app.setApplicationName('签屿')
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    sys.excepthook = report_error
    window = Window()
    window.show()
    return app.exec_()


if __name__ == '__main__':
    sys.exit(main())
