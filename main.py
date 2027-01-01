import os
import re
import json
from ai_client import McpClient, endpoint, new_api, models
import sqlite3
import sys
import traceback
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from threading import Event

from PyQt5 import QtCore as Core, QtGui as Gui, QtWidgets as Ui, QtNetwork
from PyQt5.QtCore import Qt

from library import COLORS, TYPES, Library, ScanConfirmation, export_csv, filter_files, folder_counts, scan_scopes, split_query, tag_path
from library import inline_tags, related_tags, date_span, time_field, numeric_field
from jobs import Channel
from review import apply_review, automatic_review, load_plan, plan_review, remote_review, request_tags
from review import rule_counts, rule_removals, rule_review
from review_ui import ReviewDialog, ReviewOptions, RuleManager, TagPicker
from cloud import checkpoint, recover, recovery_files
from sync_ui import Sync
from documents import (IMAGES, available_path, clear_documents, duplicates, extract, index_documents,
                       index_images, recognize, search_documents)
from extensions import local_model, publish, rank_tags, windows_menu
from widgets import (ACCENT, BASE, DARK_STYLE, INK, MUTED, STYLE, FileList, FilePainter, Files, FolderTree,
                     HelpDialog, TagEditor, TagTree, button, file_size, file_symbol, icon, label, line, modified,
                     preview)
from update_ui import AboutDialog


VIEWS = ['全部文件', '我的星标', '未贴标签', '失联文件','最近打开']
DEFAULT_NEW_API = 'https://newapi.222869.xyz:45443/v1'


def needs_confirmation(path):
    if os.name == 'nt':
        return path.suffix.lower() in {
            '.exe', '.com', '.bat', '.cmd', '.ps1', '.msi', '.msp', '.vbs', '.vbe', '.js',
            '.jse', '.wsf', '.wsh', '.scr', '.pif', '.hta', '.reg', '.lnk', '.url', '.cpl', '.jar',
        }
    return path.suffix.lower() in ('.desktop','.sh','.run','.appimage','.exe') or os.access(path, os.X_OK)


class Scanner(Core.QThread):
    progress = Core.pyqtSignal(int)
    cached = Core.pyqtSignal(object)

    def __init__(self, folder, initial, scopes=(), confirmed=None, automatic=False):
        super().__init__()
        self.folder = folder
        self.initial = initial
        self.scopes = scopes
        self.automatic = automatic
        self.confirmed = confirmed
        self.warning = None
        self.directories = []
        self.result = self.error = None

    def run(self):
        library = None
        try:
            library = Library(self.folder)
            if self.initial:
                self.cached.emit(library.files())
            result = library.refresh_index(self.scopes, self.isInterruptionRequested,
                                           self.progress.emit, self.directories, self.confirmed)
            if result is not None:
                count, moves, changed = result
                self.result = count, moves, library.files() if changed else None
        except ScanConfirmation as warning:
            self.warning = warning
        except Exception as error:
            self.error = str(error)
        finally:
            if library:
                library.db.close()


class Window(Ui.QMainWindow):
    mcp_question = Core.pyqtSignal(str,object)
    progress = Core.pyqtSignal(str)

    def __init__(self, folder=None):
        super().__init__()
        self.mcp_question.connect(self.answer_mcp)
        available = Ui.QApplication.primaryScreen().availableGeometry()
        self.resize(min(1230, available.width() - 36), min(765, available.height() - 60))
        self.setWindowTitle('签屿 · 文件标签管理')
        self.setWindowIcon(Gui.QIcon(str(BASE / 'qianyu.svg')))
        self.setAcceptDrops(True)
        self.settings = Core.QSettings('qianyu', 'qianyu')
        self.api_keys = {'gateway':'','mcp':''}
        self.auto_root = None
        self.last_suggestion = None
        self.period = None
        self.period_overlap = False
        self.numeric = None
        self.tag_expression = None
        self.discovery = Channel(self)
        self.updates = Channel(self)
        self.suggestions = Channel(self)
        self.suggest_timer = Core.QTimer(self,singleShot=True,interval=850)
        self.suggest_timer.timeout.connect(self.suggest)
        self.library = self.worker = self.note_row = None
        self.pdf = None
        self.pdf_tool = Core.QStandardPaths.findExecutable('pdftoppm')
        self.view = 0
        self.active_folder = ''
        self.rows, self.tags, self.filters = [], {}, set()
        self.model = Files()
        self.query_job = Channel(self)
        self.preview_job = Channel(self)
        self.tool_job = Channel(self)
        self.backup_job = Channel(self)
        self.backup_timer = Core.QTimer(self,singleShot=True,interval=30000)
        self.backup_timer.timeout.connect(self.backup_local)
        self.progress.connect(lambda message: self.statusBar().showMessage(message, 3000))
        self.preview_timer = Core.QTimer(self, singleShot=True, interval=125)
        self.preview_timer.timeout.connect(self.read_preview)
        self.watch = Core.QFileSystemWatcher(self)
        self.watch_timer = Core.QTimer(self, singleShot=True, interval=1400)
        self.pending_folders = set()
        self.watch.directoryChanged.connect(self.folder_changed)
        self.watch_timer.timeout.connect(self.auto_refresh)
        self.directories = []
        self.only_ids = None
        self.edited = set()
        self.updating = False
        self.restore_selection = None
        self.fulltext = False
        self.closing = False
        container = Ui.QWidget()
        self.setCentralWidget(container)
        layout = Ui.QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.nav_rail = self.make_nav_rail()
        self.rail = self.make_sidebar()
        self.middle = self.make_middle()
        self.detail = self.make_detail()
        self.splitter = Ui.QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(1)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.rail)
        self.splitter.addWidget(self.middle)
        self.splitter.addWidget(self.detail)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setSizes([248, 700, 304])
        layout.addWidget(self.nav_rail)
        layout.addWidget(self.splitter, 1)
        self.statusBar().setSizeGripEnabled(False)
        self.ai_stop = None
        self.stop_recommend = button('x','停止后续请求，保留已返回的建议',self.stop_tool,'停止 AI 推荐')
        self.statusBar().addPermanentWidget(self.stop_recommend)
        self.stop_recommend.hide()
        self.cloud = Sync(self)
        self.set_view_mode(self.settings.value('grid', False, type=bool))
        self.theme(self.settings.value('dark',False,type=bool))
        self.keys = []
        for sequence,action in [('Ctrl+Z',self.undo_tags)] + [
                (str(number),lambda slot=number:self.short_tag(slot)) for number in range(1,10)]:
            shortcut = Ui.QShortcut(Gui.QKeySequence(sequence),self.listing,context=Qt.WidgetShortcut)
            shortcut.activated.connect(action)
            self.keys.append(shortcut)
        for sequence, action in [('Ctrl+O', self.choose), ('F5', self.refresh), ('Ctrl+F', self.search.setFocus),
                                 ('Ctrl+T', self.batch), ('Escape', self.clear_filters),
                                 ('Ctrl+N', self.edit_tag), ('F1', self.help)]:
            shortcut = Ui.QShortcut(Gui.QKeySequence(sequence), self)
            shortcut.activated.connect(action)
            self.keys.append(shortcut)
        self.history = self.settings.value('folders', [], type=list)
        self.refresh_lib_rail()
        self.rebuild()
        if folder:
            self.load(folder)
        elif self.history:
            self.load(self.history[0])

    def theme(self,dark):
        self.settings.setValue('dark',dark)
        app = Ui.QApplication.instance()
        app.setProperty('dark',dark)
        app.setStyleSheet(STYLE + DARK_STYLE if dark else STYLE)
        if hasattr(self, 'theme_button'):
            self.theme_button.setIcon(icon('sun' if dark else 'moon', '#cbd5e1'))
            self.theme_button.setToolTip('切换浅色模式' if dark else '切换深色模式')
        for widget in self.findChildren(Ui.QLabel):
            if widget.property('labelStyle'):
                original = widget.property('labelStyle')
                widget.setStyleSheet(original.replace(INK,'#e6edf3').replace('#223347','#e6edf3').replace(
                    MUTED,'#9aa7b6').replace(ACCENT,'#5eead4') if dark else original)
        preview_style = 'background:%s;border:1px solid %s;border-radius:8px;font-size:13px;' % (
            ('#252b34', '#323a46') if dark else ('#f1f5f9', '#e2e8f0'))
        for widget in (self.picture,self.excerpt):
            widget.setStyleSheet(preview_style)
        self.listing.viewport().update()

    def set_view_mode(self, grid_enabled):
        self.settings.setValue('grid', bool(grid_enabled))
        self.listing.grid(bool(grid_enabled))
        if hasattr(self, 'view_list_btn'):
            self.view_list_btn.blockSignals(True)
            self.view_grid_btn.blockSignals(True)
            self.view_list_btn.setChecked(not grid_enabled)
            self.view_grid_btn.setChecked(bool(grid_enabled))
            self.view_list_btn.blockSignals(False)
            self.view_grid_btn.blockSignals(False)

    def make_nav_rail(self):
        rail = Ui.QWidget()
        rail.setObjectName('nav_rail')
        rail.setFixedWidth(54)
        layout = Ui.QVBoxLayout(rail)
        layout.setContentsMargins(9, 14, 9, 12)
        layout.setSpacing(8)
        logo = Ui.QLabel()
        logo.setPixmap(self.windowIcon().pixmap(32, 32))
        logo.setAlignment(Qt.AlignCenter)
        logo.setToolTip('签屿 · 文件标签管理')
        layout.addWidget(logo)
        sep = Ui.QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet('background:rgba(255,255,255,0.12);')
        layout.addWidget(sep)
        self.lib_tiles_layout = Ui.QVBoxLayout()
        self.lib_tiles_layout.setContentsMargins(0, 2, 0, 2)
        self.lib_tiles_layout.setSpacing(7)
        layout.addLayout(self.lib_tiles_layout)
        add_lib = Ui.QPushButton()
        add_lib.setObjectName('rail_btn')
        add_lib.setFixedSize(34, 34)
        add_lib.setIcon(icon('folder-plus', '#94a3b8'))
        add_lib.setIconSize(Core.QSize(18, 18))
        add_lib.setToolTip('打开新资料库 (Ctrl+O)')
        add_lib.setCursor(Qt.PointingHandCursor)
        add_lib.clicked.connect(self.choose)
        layout.addWidget(add_lib, alignment=Qt.AlignHCenter)
        layout.addStretch()
        self.theme_button = Ui.QPushButton()
        self.theme_button.setObjectName('rail_btn')
        self.theme_button.setFixedSize(34, 34)
        self.theme_button.setIcon(icon('moon', '#cbd5e1'))
        self.theme_button.setIconSize(Core.QSize(17, 17))
        self.theme_button.setToolTip('切换深色模式')
        self.theme_button.setCursor(Qt.PointingHandCursor)
        self.theme_button.clicked.connect(lambda: self.theme(not bool(Ui.QApplication.instance().property('dark'))))
        layout.addWidget(self.theme_button, alignment=Qt.AlignHCenter)
        tasks = Ui.QPushButton()
        tasks.setObjectName('rail_btn')
        tasks.setFixedSize(34, 34)
        tasks.setIcon(icon('layers', '#94a3b8'))
        tasks.setIconSize(Core.QSize(17, 17))
        tasks.setToolTip('后台任务与状态')
        tasks.setCursor(Qt.PointingHandCursor)
        tasks.clicked.connect(self.task_center)
        layout.addWidget(tasks, alignment=Qt.AlignHCenter)
        guide = Ui.QPushButton()
        guide.setObjectName('rail_btn')
        guide.setFixedSize(34, 34)
        guide.setIcon(icon('circle-help', '#94a3b8'))
        guide.setIconSize(Core.QSize(17, 17))
        guide.setToolTip('帮助与使用教程 (F1)')
        guide.setCursor(Qt.PointingHandCursor)
        guide.clicked.connect(self.help)
        layout.addWidget(guide, alignment=Qt.AlignHCenter)
        return rail

    def refresh_lib_rail(self):
        if not hasattr(self, 'lib_tiles_layout'):
            return
        while self.lib_tiles_layout.count():
            item = self.lib_tiles_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        palette = list(COLORS.values())
        current = str(self.library.root) if self.library else ''
        for idx, path in enumerate(self.history[:7]):
            name = Path(path).name or path
            tile = Ui.QPushButton(name[:1].upper())
            tile.setObjectName('lib_tile')
            tile.setFixedSize(34, 34)
            tile.setCursor(Qt.PointingHandCursor)
            tile.setToolTip('%s\n%s' % (name, path))
            active = path == current
            tile.setProperty('active', 'true' if active else 'false')
            tint = palette[idx % len(palette)]
            tile.setStyleSheet(
                'QPushButton#lib_tile { background:%s; color:white; }' % (ACCENT if active else tint))
            tile.clicked.connect(lambda checked=False, target=path: self.load(target) if target != current else None)
            self.lib_tiles_layout.addWidget(tile, alignment=Qt.AlignHCenter)

    def quick_search(self):
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        self.search.setFocus()
        self.search.selectAll()

    def short_tag(self,slot):
        pins = self.library.option('pins',[]) if self.library else []
        if slot <= len(pins):
            self.apply_tag(pins[slot-1])

    def pin(self,key):
        pins = self.library.option('pins',[])
        if key in pins:
            pins.remove(key)
        else:
            pins.append(key)
        self.library.configure('pins',pins)
        self.show_tags()

    def smart_folders(self):
        self.smart.clear()
        self.smart.addItem(icon('folder'),'智能文件夹')
        if self.library:
            for name,state in sorted(self.library.option('filters',{}).items()):
                self.smart.addItem(name,state)
            self.smart.addItem('保存当前筛选…')
        self.smart.setEnabled(bool(self.library))

    def smart_open(self,index):
        state = self.smart.itemData(index)
        self.smart.setCurrentIndex(0)
        if state:
            self.apply_filter(state)
        elif index and self.only_ids is None and self.view!=4:
            self.save_filter()

    def make_sidebar(self):
        rail = Ui.QWidget()
        rail.setObjectName('rail')
        rail.setMinimumWidth(212)
        rail.setMaximumWidth(380)
        layout = Ui.QVBoxLayout(rail)
        layout.setContentsMargins(12, 14, 12, 10)
        layout.setSpacing(8)
        self.folders = Ui.QComboBox()
        self.folders.addItem('选择资料库')
        self.folders.setSizeAdjustPolicy(Ui.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.folders.activated.connect(self.switch)
        layout.addWidget(self.folders)

        self.views = Ui.QListWidget()
        self.views.setFixedHeight(164)
        self.views.setIconSize(Core.QSize(16, 16))
        self.views.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.views.currentRowChanged.connect(self.change_view)
        layout.addWidget(self.views)

        self.smart = Ui.QComboBox()
        self.smart.setSizeAdjustPolicy(Ui.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.smart.activated.connect(self.smart_open)
        layout.addWidget(self.smart)

        # TagLyst-inspired 4-dimension segmented switcher: 标签 / 目录 / 类型 / 时间
        dim_wrap = Ui.QWidget()
        dim_wrap.setObjectName('seg_wrap')
        dim_row = Ui.QHBoxLayout(dim_wrap)
        dim_row.setContentsMargins(3, 3, 3, 3)
        dim_row.setSpacing(2)
        self.dim_group = Ui.QButtonGroup(self)
        self.dim_group.setExclusive(True)
        for idx, (title, tip) in enumerate([
            ('标签', '按标签分组与云筛选'),
            ('目录', '按文件夹层级筛选'),
            ('类型', '按文件格式类型筛选'),
            ('时间', '按修改时间与业务时间标签筛选'),
        ]):
            tab = Ui.QPushButton(title)
            tab.setObjectName('seg')
            tab.setCheckable(True)
            tab.setToolTip(tip)
            tab.setCursor(Qt.PointingHandCursor)
            if idx == 0:
                tab.setChecked(True)
            self.dim_group.addButton(tab, idx)
            dim_row.addWidget(tab)
        layout.addWidget(dim_wrap)

        self.dim_stack = Ui.QStackedWidget()
        self.dim_group.buttonClicked[int].connect(self.dim_stack.setCurrentIndex)
        layout.addWidget(self.dim_stack, 1)

        # Dimension 0: Tags
        tag_page = Ui.QWidget()
        tag_layout = Ui.QVBoxLayout(tag_page)
        tag_layout.setContentsMargins(0, 4, 0, 0)
        tag_layout.setSpacing(7)
        self.new_tag = button('plus', '新建标签 (Ctrl+N)', self.edit_tag)
        self.tag_options = button('arrow-up-down', '标签视图与排序', self.tag_options_menu)
        tag_layout.addLayout(line(label('标签分组', 12, MUTED, True), None, self.tag_options, self.new_tag))
        self.find_tag = Ui.QLineEdit()
        self.find_tag.setPlaceholderText('查找标签或别名')
        self.find_tag.setClearButtonEnabled(True)
        self.find_tag.textChanged.connect(self.show_tags)
        tag_layout.addWidget(self.find_tag)
        self.tag_list = TagTree()
        self.tag_list.dropped.connect(self.drop_tag)
        self.tag_list.setIconSize(Core.QSize(16, 16))
        self.tag_list.setSelectionMode(Ui.QAbstractItemView.MultiSelection)
        self.tag_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tag_list.itemClicked.connect(self.toggle_tag)
        self.tag_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tag_list.customContextMenuRequested.connect(self.tag_menu)
        tag_layout.addWidget(self.tag_list, 1)
        self.logic = Ui.QComboBox()
        self.logic.addItems(['标签：同时包含', '标签：包含任一'])
        self.logic.currentIndexChanged.connect(self.filter)
        self.advanced_tags = Ui.QPushButton('高级…')
        self.advanced_tags.setToolTip('高级多组标签条件（且 / 或 / 排除）')
        self.advanced_tags.clicked.connect(self.edit_tag_filter)
        tag_layout.addLayout(line(self.logic, self.advanced_tags))
        self.dim_stack.addWidget(tag_page)

        # Dimension 1: Folders (Directory Tree)
        folder_page = Ui.QWidget()
        folder_layout = Ui.QVBoxLayout(folder_page)
        folder_layout.setContentsMargins(0, 4, 0, 0)
        folder_layout.setSpacing(7)
        clear_folder_btn = button('x', '查看全部目录', lambda: self.select_folder(''))
        folder_layout.addLayout(line(label('目录层级', 12, MUTED, True), None, clear_folder_btn))
        self.find_folder = Ui.QLineEdit()
        self.find_folder.setPlaceholderText('查找目录')
        self.find_folder.setClearButtonEnabled(True)
        self.find_folder.textChanged.connect(self.show_folders)
        folder_layout.addWidget(self.find_folder)
        self.folder_tree = FolderTree()
        self.folder_tree.setIconSize(Core.QSize(16, 16))
        self.folder_tree.itemClicked.connect(self.click_folder)
        self.folder_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.folder_tree.customContextMenuRequested.connect(self.folder_menu)
        folder_layout.addWidget(self.folder_tree, 1)
        self.dim_stack.addWidget(folder_page)

        # Dimension 2: File Types
        kind_page = Ui.QWidget()
        kind_layout = Ui.QVBoxLayout(kind_page)
        kind_layout.setContentsMargins(0, 4, 0, 0)
        kind_layout.setSpacing(7)
        kind_layout.addWidget(label('按文件类型筛选', 12, MUTED, True))
        self.kind = Ui.QComboBox(self)
        self.kind.addItems(['全部类型', *TYPES, '其他'])
        self.kind.hide()
        self.kind.currentIndexChanged.connect(self.on_kind_combo)
        self.kind_list = Ui.QListWidget()
        self.kind_list.setIconSize(Core.QSize(16, 16))
        self.kind_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.kind_list.currentRowChanged.connect(self.on_kind_list)
        kind_layout.addWidget(self.kind_list, 1)
        self.dim_stack.addWidget(kind_page)

        # Dimension 3: Time & Numeric
        time_page = Ui.QWidget()
        time_layout = Ui.QVBoxLayout(time_page)
        time_layout.setContentsMargins(0, 4, 0, 0)
        time_layout.setSpacing(7)
        time_layout.addWidget(label('修改时间', 12, MUTED, True))
        self.days = Ui.QComboBox(self)
        self.days.addItems(['修改时间', '近 7 天', '近 30 天', '近 1 年'])
        self.days.hide()
        self.days.currentIndexChanged.connect(self.on_days_combo)
        self.days_list = Ui.QListWidget()
        self.days_list.setFixedHeight(132)
        self.days_list.setIconSize(Core.QSize(15, 15))
        self.days_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        for idx, text in enumerate(['全部时间', '近 7 天', '近 30 天', '近 1 年']):
            item = Ui.QListWidgetItem(icon('calendar', ACCENT if idx == 0 else MUTED), text)
            item.setSizeHint(Core.QSize(150, 31))
            self.days_list.addItem(item)
        self.days_list.setCurrentRow(0)
        self.days_list.currentRowChanged.connect(self.on_days_list)
        time_layout.addWidget(self.days_list)
        time_layout.addWidget(label('业务时间标签', 12, MUTED, True))
        self.time_tree = Ui.QTreeWidget()
        self.time_tree.setHeaderHidden(True)
        self.time_tree.setIndentation(14)
        self.time_tree.setUniformRowHeights(True)
        self.time_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.time_tree.itemClicked.connect(self.click_time_node)
        time_layout.addWidget(self.time_tree, 1)
        self.time_button = Ui.QPushButton('时间标签')
        self.time_button.clicked.connect(self.choose_period)
        self.number_button = Ui.QPushButton('数字标签')
        self.number_button.clicked.connect(self.choose_number)
        time_layout.addLayout(line(self.time_button, self.number_button))
        self.dim_stack.addWidget(time_page)
        return rail

    def make_middle(self):
        middle = Ui.QWidget()
        middle.setObjectName('middle')
        middle.setMinimumWidth(430)
        outer = Ui.QVBoxLayout(middle)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        body = Ui.QWidget()
        layout = Ui.QVBoxLayout(body)
        layout.setContentsMargins(16, 14, 16, 8)
        layout.setSpacing(10)

        # Top Command Bar: Search + View Switcher + Sort + Actions
        self.search = Ui.QLineEdit()
        self.search.setMinimumHeight(36)
        self.search.addAction(icon('search'), Ui.QLineEdit.LeadingPosition)
        self.search.setPlaceholderText('搜索文件、路径、tag:标签和备注 (Ctrl+F)')
        self.search.setClearButtonEnabled(True)
        self.tag_completion = Ui.QCompleter(self)
        self.completion_paths = Core.QStringListModel(self.tag_completion)
        self.tag_completion.setModel(self.completion_paths)
        self.tag_completion.setWidget(self.search)
        self.tag_completion.setCaseSensitivity(Qt.CaseInsensitive)
        self.tag_completion.setFilterMode(Qt.MatchContains)
        self.tag_completion.activated[str].connect(self.complete_tag)
        self.search.textEdited.connect(self.suggest_tags)
        self.save_search = self.search.addAction(icon('folder-plus'), Ui.QLineEdit.TrailingPosition)
        self.save_search.setToolTip('保存搜索到智能文件夹')
        self.save_search.triggered.connect(self.save_filter)
        self.debounce = Core.QTimer(self, singleShot=True, interval=160)
        self.debounce.timeout.connect(self.filter)
        self.search.textChanged.connect(lambda: self.debounce.start())

        view_wrap = Ui.QWidget()
        view_wrap.setObjectName('seg_wrap')
        view_row = Ui.QHBoxLayout(view_wrap)
        view_row.setContentsMargins(2, 2, 2, 2)
        view_row.setSpacing(2)
        self.view_list_btn = Ui.QPushButton('列表')
        self.view_list_btn.setObjectName('seg')
        self.view_list_btn.setCheckable(True)
        self.view_list_btn.setChecked(True)
        self.view_list_btn.setIcon(icon('list', MUTED))
        self.view_list_btn.setIconSize(Core.QSize(14, 14))
        self.view_list_btn.setToolTip('详细列表视图')
        self.view_list_btn.setCursor(Qt.PointingHandCursor)
        self.view_list_btn.clicked.connect(lambda: self.set_view_mode(False))
        self.view_grid_btn = Ui.QPushButton('卡片')
        self.view_grid_btn.setObjectName('seg')
        self.view_grid_btn.setCheckable(True)
        self.view_grid_btn.setIcon(icon('layout-grid', MUTED))
        self.view_grid_btn.setIconSize(Core.QSize(14, 14))
        self.view_grid_btn.setToolTip('卡片网格视图')
        self.view_grid_btn.setCursor(Qt.PointingHandCursor)
        self.view_grid_btn.clicked.connect(lambda: self.set_view_mode(True))
        view_row.addWidget(self.view_list_btn)
        view_row.addWidget(self.view_grid_btn)

        self.sort = Ui.QComboBox()
        self.sort.addItems(['最新修改', '文件名称', '文件大小'])
        self.sort.currentIndexChanged.connect(self.filter)
        self.refresh_button = button('refresh-cw', '刷新整个资料库 (F5)', self.refresh_or_stop)
        self.more = button('ellipsis', '资料库操作', self.menu)
        layout.addLayout(line(self.search, view_wrap, self.sort, self.refresh_button,
                              button('panel-right', '显示或隐藏详情', self.toggle_detail), self.more))

        # Context Title + Active Filter Pills Strip
        self.title = label(VIEWS[0], 17, bold=True)
        self.count = label('', 12, MUTED)
        self.clear = button('x', '清空所有筛选 (Esc)', self.clear_filters, '清空筛选')
        self.clear.hide()
        self.filter_pills_wrap = Ui.QWidget()
        self.filter_pills = Ui.QHBoxLayout(self.filter_pills_wrap)
        self.filter_pills.setContentsMargins(0, 0, 0, 0)
        self.filter_pills.setSpacing(5)
        layout.addLayout(line(self.title, self.count, self.filter_pills_wrap, None, self.clear))

        self.active_tags = label('', 12, ACCENT)
        self.active_tags.setWordWrap(True)
        self.active_tags.setMaximumHeight(40)
        self.active_tags.hide()
        layout.addWidget(self.active_tags)

        # File Display View
        self.listing = FileList()
        self.listing.setDragEnabled(True)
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
        self.empty_label = label('', 15, MUTED)
        empty_layout.addWidget(self.empty_label, alignment=Qt.AlignCenter)
        self.start = button('folder-plus', '选择资料库文件夹', self.choose, '打开文件夹', True)
        empty_layout.addWidget(self.start, alignment=Qt.AlignCenter)
        empty_layout.addStretch()
        layout.addWidget(self.empty, 1)
        outer.addWidget(body, 1)

        # Sleek Bottom Batch Action Bar (Scope-First Workflow)
        batch_bar = Ui.QWidget()
        batch_bar.setObjectName('batch_bar')
        bar_layout = Ui.QHBoxLayout(batch_bar)
        bar_layout.setContentsMargins(16, 8, 16, 8)
        bar_layout.setSpacing(8)
        self.scope = Ui.QComboBox()
        self.scope.addItems(['选中文件 · 0', '当前结果 · 0', '整个资料库 · 0'])
        self.scope.setToolTip('先选择范围，再进行批量贴标或 AI 推荐')
        self.scope.currentIndexChanged.connect(self.update_scope)
        self.star = button('star', '切换星标', self.toggle_star)
        self.ai_scope_button = button('sparkles', '按所选范围推荐标签',
                                      lambda: self.batch_suggest(True, True), 'AI 推荐', soft=True)
        self.assign = button('tags', '批量整理文件 (Ctrl+T)', self.batch, '批量整理', True)
        bar_layout.addWidget(label('整理范围', 12, MUTED, True))
        bar_layout.addWidget(self.scope)
        bar_layout.addWidget(self.star)
        bar_layout.addStretch()
        bar_layout.addWidget(self.ai_scope_button)
        bar_layout.addWidget(self.assign)
        outer.addWidget(batch_bar)
        return middle

    def make_detail(self):
        detail = Ui.QWidget()
        detail.setObjectName('detail')
        detail.setMinimumWidth(268)
        detail.setMaximumWidth(420)
        layout = Ui.QVBoxLayout(detail)
        layout.setContentsMargins(15, 16, 15, 12)
        layout.setSpacing(10)
        layout.addLayout(line(label('文件详情', 15, bold=True), None, button('x', '收起详情栏', self.toggle_detail)))

        self.hint = label('选择文件查看预览与标签', 13, MUTED)
        self.hint.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.hint, 1)

        # Multi-selection inspector summary card
        self.multi_sheet = Ui.QWidget()
        multi_layout = Ui.QVBoxLayout(self.multi_sheet)
        multi_layout.setContentsMargins(0, 6, 0, 0)
        multi_layout.setSpacing(10)
        card = Ui.QFrame()
        card.setObjectName('info_card')
        card_layout = Ui.QVBoxLayout(card)
        card_layout.setContentsMargins(14, 14, 14, 14)
        card_layout.setSpacing(8)
        self.multi_title = label('', 16, ACCENT, True)
        self.multi_meta = label('', 12, MUTED)
        self.multi_meta.setWordWrap(True)
        card_layout.addWidget(self.multi_title)
        card_layout.addWidget(self.multi_meta)
        card_layout.addSpacing(4)
        card_layout.addWidget(button('tags', '为选中文件批量贴标', self.batch_selected, '批量贴标 / 移除', True))
        card_layout.addWidget(button('sparkles', '对选中文件运行 AI 推荐', self.ai_recommend, 'AI 推荐标签', soft=True))
        card_layout.addLayout(line(button('star', '批量切换星标', self.toggle_star, '切换星标'),
                                   button('copy', '复制全部路径', self.copy_path, '复制路径')))
        multi_layout.addWidget(card)
        multi_layout.addStretch()
        self.multi_sheet.hide()
        layout.addWidget(self.multi_sheet, 1)

        # Single-file inspector
        self.sheet = Ui.QWidget()
        sheet = Ui.QVBoxLayout(self.sheet)
        sheet.setContentsMargins(0, 4, 0, 0)
        sheet.setSpacing(9)
        self.picture = label('')
        self.picture.setAlignment(Qt.AlignCenter)
        self.picture.setMinimumHeight(176)
        self.picture.setMaximumHeight(200)
        self.picture.setStyleSheet('background:#f1f5f9;border:1px solid #e2e8f0;border-radius:8px;')
        self.excerpt = Ui.QPlainTextEdit()
        self.excerpt.setReadOnly(True)
        self.excerpt.setMinimumHeight(176)
        self.excerpt.setMaximumHeight(200)
        self.excerpt.setStyleSheet('background:#f1f5f9;border:1px solid #e2e8f0;border-radius:8px;font-size:13px;')
        self.preview_area = Ui.QStackedWidget()
        self.preview_area.setMinimumHeight(176)
        self.preview_area.setMaximumHeight(200)
        self.preview_area.addWidget(self.picture)
        self.preview_area.addWidget(self.excerpt)
        self.filename = label('', 15, bold=True)
        self.filename.setWordWrap(True)
        self.filename.setMaximumHeight(68)
        self.filename.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.meta = label('', 12, MUTED)
        self.location = label('', 12, MUTED)
        self.open_button = button('external-link', '用默认程序打开', self.open_file, '打开')
        self.reveal_button = button('folder-open', '打开所在目录', lambda: self.open_file(folder=True), '目录')
        for widget in (self.preview_area, self.filename, self.meta, self.location):
            sheet.addWidget(widget)
        sheet.addLayout(line(self.open_button, self.reveal_button, button('copy', '复制路径', self.copy_path), None))
        sheet.addLayout(line(label('标签', 13, bold=True), None, button('plus', '管理标签', self.batch_selected)))
        self.chips = Ui.QListWidget()
        self.chips.setFlow(Ui.QListView.LeftToRight)
        self.chips.setWrapping(True)
        self.chips.setSpacing(3)
        self.chips.setResizeMode(Ui.QListView.Adjust)
        self.chips.setMinimumHeight(48)
        self.chips.setMaximumHeight(104)
        self.chips.setSelectionMode(Ui.QAbstractItemView.NoSelection)
        self.chips.itemClicked.connect(self.detach)
        sheet.addWidget(self.chips)
        self.dates = label('', 12, ACCENT)
        self.dates.setWordWrap(True)
        sheet.addWidget(self.dates)
        self.ai_button = Ui.QPushButton()
        self.ai_button.setObjectName('soft')
        self.ai_button.clicked.connect(self.accept_suggestions)
        self.ai_button.hide()
        sheet.addWidget(self.ai_button)
        sheet.addLayout(line(label('备注', 13, bold=True), None, label('自动保存', 11, MUTED)))
        self.note = Ui.QPlainTextEdit()
        self.note.setMinimumHeight(68)
        self.note.setPlaceholderText('添加文件备注…')
        self.note_timer = Core.QTimer(self, singleShot=True, interval=450)
        self.note_timer.timeout.connect(self.save_note)
        self.note.textChanged.connect(lambda: self.note_timer.start())
        sheet.addWidget(self.note, 1)
        layout.addWidget(self.sheet, 1)
        return detail

    def toggle_detail(self):
        self.detail.setVisible(self.detail.isHidden())
        self.details()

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

    def backup_local(self):
        root = self.library.root
        def work(stop):
            library = Library(root)
            try:
                checkpoint(library)
                library.db.execute('PRAGMA optimize')
                library.db.execute('PRAGMA wal_checkpoint(PASSIVE)')
            finally:
                library.db.close()
        def done(result,error):
            if error:
                self.statusBar().showMessage('本机备份失败：'+error,8000)
        self.backup_job.submit(work,done)

    def recover_local(self,path):
        if self.confirm('用此恢复点替换全库标签、目录继承、备注、星标、规则与筛选？恢复前会另存当前状态。变更会随下次同步发送。'):
            self.metadata('本机恢复',lambda library:recover(library,path))

    def load(self, folder):
        if self.worker or self.updating:
            return
        self.save_note()
        try:
            library = Library(folder)
        except (OSError, sqlite3.Error) as error:
            Ui.QMessageBox.warning(self, '无法打开资料库', str(error))
            return
        legacy = library.root / '.qianyu' / 'index.sqlite3'
        if legacy.exists() and not self.settings.value('legacy-warning/'+library.database.parent.name,False,type=bool):
            Ui.QMessageBox.warning(self,'旧版索引已保留',
                '新索引保存在本机。恢复网盘同步前，请备份旧版 .qianyu 中的数据库、恢复点及凭据，'
                '并只同步 .qianyu/sync 子目录。')
            self.settings.setValue('legacy-warning/'+library.database.parent.name,True)
        self.cloud.reset()
        self.listing.clearSelection()
        self.restore_selection = None
        self.model.reset([], {})
        self.query_job.cancel()
        self.tool_job.cancel()
        self.ai_stop = None
        self.stop_recommend.hide()
        self.watch_timer.stop()
        self.pending_folders.clear()
        if self.watch.directories():
            self.watch.removePaths(self.watch.directories())
        self.directories = []
        if self.library:
            if self.backup_timer.isActive():
                self.backup_local()
            self.library.db.close()
        self.library = library
        self.last_suggestion = None
        self.period = None
        self.time_button.setText('时间标签')
        self.time_button.setToolTip('')
        self.number_button.setText('数字标签')
        self.number_button.setToolTip('')
        self.backup_timer.start()
        self.cloud.start(library.option('cloud',{}))
        self.listing.root = library.root
        self.listing.stop_images()
        self.listing.thumbnails.clear()
        self.rows = []
        self.tags = library.tags()
        self.fulltext = False
        self.search.setPlaceholderText('搜索文件、路径、标签和备注')
        self.only_ids = None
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
        self.refresh_lib_rail()
        self.setWindowTitle('%s · 签屿' % path)
        self.view = 0
        self.active_folder = ''
        self.find_tag.clear()
        self.find_folder.clear()
        self.clear_filters()
        self.rebuild()
        self.refresh(initial=True)

    def refresh_or_stop(self):
        if self.worker:
            self.worker.requestInterruption()
            self.refresh_button.setEnabled(False)
            self.statusBar().showMessage('正在停止扫描…')
        else:
            self.refresh()

    def refresh_folder(self):
        folder = Ui.QFileDialog.getExistingDirectory(self,'刷新子目录',str(self.library.root))
        if folder:
            try:
                relative = Path(folder).relative_to(self.library.root)
            except ValueError:
                raise ValueError('请选择本库内的目录。')
            self.refresh(scopes=[relative.as_posix()])

    def refresh(self, initial=False, scopes=(), confirmed=None, automatic=False):
        if self.worker or not self.library or (self.tool_job.current and not initial) or self.closing:
            return
        scopes = scan_scopes(scopes)
        if not scopes:
            self.watch_timer.stop()
            self.pending_folders.clear()
        self.edited.clear()
        self.worker = Scanner(self.library.root, initial, scopes, confirmed, automatic)
        self.worker.cached.connect(self.accept_rows)
        self.folders.setEnabled(False)
        self.refresh_button.setEnabled(True)
        self.refresh_button.setIcon(icon('x'))
        self.refresh_button.setToolTip('停止扫描')
        self.refresh_button.setAccessibleName('停止扫描')
        self.statusBar().showMessage('正在扫描 %d 个子目录…' % len(scopes) if scopes else '正在扫描整个资料库…')
        self.worker.progress.connect(lambda count: self.statusBar().showMessage('已扫描 %d 个文件' % count))
        self.worker.finished.connect(self.scanned)
        self.worker.start(Core.QThread.LowPriority)

    def accept_rows(self, rows):
        if self.closing:
            return
        self.save_note()
        if self.edited:
            edits = {row['id']:row for row in self.rows if row['id'] in self.edited}
            for row in rows:
                if row['id'] in edits:
                    previous = edits[row['id']]
                    row.update(note=previous['note'],starred=previous['starred'],direct=previous['direct'],
                               tags=previous['direct'] | row['inherited'])
        self.rows = rows
        self.rebuild()

    def folder_changed(self, folder):
        if not self.library or self.closing:
            return
        try:
            relative = Path(folder).relative_to(self.library.root).as_posix()
        except ValueError:
            return
        self.pending_folders.add(relative)
        self.watch_timer.start()

    def auto_refresh(self):
        if self.closing:
            return
        if self.worker or self.tool_job.current or Ui.QApplication.activeModalWidget():
            self.watch_timer.start()
        elif self.library and self.library.option('watch',False) and self.pending_folders:
            scopes = scan_scopes(self.pending_folders)
            self.pending_folders.clear()
            self.refresh(scopes=scopes if len(scopes) <= 8 else (), automatic=True)

    def monitor(self, enabled, persist=True):
        if persist:
            self.library.configure('watch', enabled)
        if not enabled:
            self.watch_timer.stop()
            self.pending_folders.clear()
        current = set(self.watch.directories())
        wanted = set(self.directories[:256]) if enabled else set()
        if current - wanted:
            self.watch.removePaths(list(current - wanted))
        if enabled:
            failed = self.watch.addPaths(list(wanted - current)) if wanted - current else []
            if failed or len(self.directories)>256:
                self.statusBar().showMessage('仅监听 %d 个目录，其余请按 F5 刷新' % len(self.watch.directories()), 9000)

    def scanned(self):
        worker, self.worker = self.worker, None
        if self.closing:
            self.close()
            return
        self.folders.setEnabled(True)
        self.refresh_button.setEnabled(True)
        self.refresh_button.setIcon(icon('refresh-cw'))
        self.refresh_button.setToolTip('刷新整个资料库 (F5)')
        self.refresh_button.setAccessibleName('刷新整个资料库 (F5)')
        if worker.warning:
            message = str(worker.warning) + ' 已保留旧索引。'
            self.statusBar().showMessage(message + '请核对设备后按 F5。')
            if not (worker.initial or worker.automatic) and self.confirm(
                    message + '\n' + str(self.library.root) + '\n确认这是原资料库并刷新全库？未找到的文件将标为失联。'):
                self.refresh(confirmed=worker.warning.state)
        elif worker.error:
            self.statusBar().showMessage('扫描失败，保留原索引。' + worker.error)
        elif worker.result is not None:
            count, moves, rows = worker.result
            scope = '子目录' if worker.scopes else '全库'
            self.statusBar().showMessage('%s已刷新 %d 个文件，识别到 %d 个改名或移动的文件' % (scope,count,moves), 5500)
            if rows is not None:
                self.only_ids = None
                self.accept_rows(rows)
                self.cloud.changed()
            if worker.scopes:
                roots = {self.library.root / path for path in worker.scopes}
                kept = [name for name in self.directories
                        if Path(name) not in roots and roots.isdisjoint(Path(name).parents)]
                self.directories = (kept + worker.directories)[:257]
            else:
                self.directories = worker.directories
            if self.library.option('watch',False):
                self.monitor(True, persist=False)
        else:
            self.statusBar().showMessage('扫描已停止，保留原索引', 5000)
        self.edited.clear()

    def rebuild(self):
        self.save_note()
        self.smart_folders()
        if self.library:
            self.tags = self.library.tags()
        available = [row for row in self.rows if not row['missing']]
        counts = [len(available),sum(row['starred'] for row in available),
                  sum(not row['tags'] for row in available),len(self.rows)-len(available)]
        self.counts = counts
        recent = set(self.library.option('opened',[])) if self.library else set()
        counts.append(sum(row['id'] in recent for row in available) if recent else 0)
        self.views.blockSignals(True)
        self.views.clear()
        for number, symbol in enumerate(['files','star','tag','triangle-alert','folder-open']):
            item = Ui.QListWidgetItem(icon(symbol), '%s     %d' % (VIEWS[number], counts[number]))
            item.setSizeHint(Core.QSize(155, 31))
            self.views.addItem(item)
        self.views.setCurrentRow(self.view)
        self.views.blockSignals(False)
        self.filters.intersection_update(self.tags)
        paths = set()
        for tag in self.tags.values():
            parts = tag_path(tag).split('/')
            paths.update('/'.join(parts[:depth]) for depth in range(1,len(parts)+1))
        self.completion_paths.setStringList(sorted(path for path in paths if not any(char.isspace() for char in path)))
        self.tag_counts = Counter(key for row in available for key in row['tags'])
        self.folder_total, self.folder_counts_map = folder_counts(self.rows)
        if self.active_folder and self.active_folder not in self.folder_counts_map:
            self.active_folder = ''
        self.show_tags()
        self.show_folders()
        self.show_kinds(available)
        self.show_time_tree()
        self.new_tag.setEnabled(bool(self.library))
        self.folders.setEnabled(bool(self.library) and not self.worker)
        self.refresh_button.setEnabled(bool(self.library) and not (
            self.worker and self.worker.isInterruptionRequested()))
        self.filter()

    def show_folders(self):
        if not self.library:
            self.folder_tree.fill(0, {}, '', '')
            return
        self.folder_tree.fill(getattr(self, 'folder_total', 0),
                              getattr(self, 'folder_counts_map', {}),
                              self.active_folder,
                              self.find_folder.text())

    def click_folder(self, item):
        path = item.data(0, Qt.UserRole)
        if path is not None:
            self.select_folder(path)

    def select_folder(self, path):
        if self.active_folder == path:
            return
        self.active_folder = path
        self.show_folders()
        self.filter()

    def folder_menu(self, point):
        if not self.library:
            return
        item = self.folder_tree.itemAt(point)
        if not item:
            return
        path = item.data(0, Qt.UserRole)
        menu = Ui.QMenu(self)
        menu.addAction('查看全部目录', lambda: self.select_folder(''))
        if path and path != '.':
            idle = not self.worker and not self.tool_job.current
            menu.addAction(icon('refresh-cw'), '刷新此目录',
                           lambda: self.refresh(scopes=[path])).setEnabled(idle)
            menu.addAction(icon('folder-open'), '打开所在目录',
                           lambda: Gui.QDesktopServices.openUrl(
                               Core.QUrl.fromLocalFile(str(self.library.root / path))))
        menu.exec_(self.folder_tree.viewport().mapToGlobal(point))
        menu.deleteLater()

    def show_kinds(self, available=None):
        if available is None:
            available = [row for row in self.rows if not row['missing']]
        counts = Counter(row['kind'] for row in available)
        entries = [
            ('全部类型', len(available), 'files', ACCENT),
            ('文档', counts['文档'], 'file-text', '#3874cd'),
            ('图片', counts['图片'], 'image', '#8058bd'),
            ('视频', counts['视频'], 'video', '#b74f8c'),
            ('音频', counts['音频'], 'music', '#268490'),
            ('压缩包', counts['压缩包'], 'archive', '#ae6919'),
            ('其他', counts['其他'], 'file', MUTED),
        ]
        self.kind_list.blockSignals(True)
        self.kind_list.clear()
        for name, total, symbol, tint in entries:
            item = Ui.QListWidgetItem(icon(symbol, tint), '%s     %d' % (name, total))
            item.setSizeHint(Core.QSize(155, 32))
            self.kind_list.addItem(item)
        self.kind_list.setCurrentRow(self.kind.currentIndex())
        self.kind_list.blockSignals(False)

    def on_kind_list(self, row):
        if row >= 0 and row != self.kind.currentIndex():
            self.kind.setCurrentIndex(row)

    def on_kind_combo(self, index):
        if self.kind_list.count() > index and self.kind_list.currentRow() != index:
            self.kind_list.blockSignals(True)
            self.kind_list.setCurrentRow(index)
            self.kind_list.blockSignals(False)
        self.filter()

    def on_days_list(self, row):
        if row >= 0 and row != self.days.currentIndex():
            self.days.setCurrentIndex(row)

    def on_days_combo(self, index):
        if self.days_list.count() > index and self.days_list.currentRow() != index:
            self.days_list.blockSignals(True)
            self.days_list.setCurrentRow(index)
            self.days_list.blockSignals(False)
        self.filter()

    def show_time_tree(self):
        self.time_tree.clear()
        if not self.library:
            return
        years = {}
        for key, tag in self.tags.items():
            span = time_field(tag)
            if not span:
                continue
            count = self.tag_counts.get(key, 0)
            year = span[0][:4]
            month = span[0][:7] if span[0][:7] == span[1][:7] else None
            bucket = years.setdefault(year, [0, Counter()])
            bucket[0] += count
            if month:
                bucket[1][month] += count
        root_all = Ui.QTreeWidgetItem(self.time_tree.invisibleRootItem(), ['全部业务时间'])
        root_all.setIcon(0, icon('calendar', ACCENT if not self.period else MUTED))
        root_all.setData(0, Qt.UserRole, None)
        root_all.setSelected(not self.period)
        for year in sorted(years, reverse=True):
            total, months = years[year]
            y_span = date_span(year)
            y_item = Ui.QTreeWidgetItem(self.time_tree.invisibleRootItem(), ['%s 年    %d' % (year, total)])
            y_item.setIcon(0, icon('calendar', ACCENT if self.period == y_span else MUTED))
            y_item.setData(0, Qt.UserRole, y_span)
            y_item.setSelected(self.period == y_span)
            for month in sorted(months, reverse=True):
                m_span = date_span(month)
                m_item = Ui.QTreeWidgetItem(y_item, ['%s    %d' % (month, months[month])])
                m_item.setData(0, Qt.UserRole, m_span)
                m_item.setSelected(self.period == m_span)

    def click_time_node(self, item):
        period = item.data(0, Qt.UserRole)
        self.period = period
        self.time_button.setText('时间标签 ✓' if period else '时间标签')
        self.time_button.setToolTip((' 至 '.join(period or ())) +
                                    (' · 含跨越标签' if period and self.period_overlap else ''))
        self.show_time_tree()
        self.filter()

    def update_filter_pills(self):
        while self.filter_pills.count():
            item = self.filter_pills.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        chips = []
        if self.active_folder:
            label_text = '根目录' if self.active_folder == '.' else self.active_folder
            chips.append(('目录: ' + label_text, lambda: self.select_folder('')))
        if self.kind.currentIndex():
            chips.append(('类型: ' + self.kind.currentText(), lambda: self.kind.setCurrentIndex(0)))
        if self.days.currentIndex():
            chips.append((self.days.currentText(), lambda: self.days.setCurrentIndex(0)))
        if self.period:
            span_text = self.period[0] if self.period[0] == self.period[1] else '%s ~ %s' % self.period
            def clear_period():
                self.period = None
                self.period_overlap = False
                self.time_button.setText('时间标签')
                self.time_button.setToolTip('')
                self.show_time_tree()
                self.filter()
            chips.append(('时间: ' + span_text, clear_period))
        if self.numeric:
            def clear_num():
                self.numeric = None
                self.number_button.setText('数字标签')
                self.number_button.setToolTip('')
                self.filter()
            chips.append(('数字: %s~%s' % self.numeric, clear_num))
        if self.tag_expression:
            def clear_expr():
                self.tag_expression = None
                self.filters.clear()
                self.show_tags()
                self.filter()
            chips.append(('高级标签筛选', clear_expr))
        else:
            for key in sorted(self.filters)[:4]:
                if key in self.tags:
                    def remove_one(k=key):
                        self.filters.discard(k)
                        self.show_tags()
                        self.filter()
                    chips.append((self.tags[key]['name'], remove_one))
            if len(self.filters) > 4:
                chips.append(('+%d 标签' % (len(self.filters) - 4), lambda: self.clear_filters()))
        for text, action in chips:
            pill = Ui.QPushButton(text + '  ×')
            pill.setObjectName('filter_chip')
            pill.setCursor(Qt.PointingHandCursor)
            pill.clicked.connect(lambda checked=False, cb=action: cb())
            self.filter_pills.addWidget(pill)
        has_any = bool(chips or self.search.text().strip() or self.only_ids is not None)
        self.clear.setVisible(has_any)

    def tag_options_menu(self):
        menu = Ui.QMenu(self)
        def change(key, value):
            self.settings.setValue(key,value)
            self.show_tags()
        for key,title in [('flat_tags','平铺完整路径'),('frequent_tags','按文件数降序')]:
            action = menu.addAction(title)
            action.setCheckable(True)
            action.setChecked(self.settings.value(key,False,type=bool))
            action.triggered.connect(lambda value, setting=key:change(setting,value))
        menu.addSeparator()
        for title,callback in [('全部展开',self.tag_list.expandAll),('全部折叠',self.tag_list.collapseAll)]:
            menu.addAction(title,callback).setEnabled(not self.settings.value('flat_tags',False,type=bool))
        menu.exec_(self.tag_options.mapToGlobal(self.tag_options.rect().bottomLeft()))
        menu.deleteLater()

    def show_tags(self):
        if not self.library:
            self.tag_list.fill({}, {}, set(), '')
            return
        tags = {key:dict(tag,shortcuts=[]) for key,tag in self.tags.items()}
        flat = self.settings.value('flat_tags',False,type=bool)
        frequent = self.settings.value('frequent_tags',False,type=bool)
        if flat or frequent:
            tags = dict(sorted(tags.items(),key=lambda pair:(
                -self.tag_counts[pair[0]] if frequent else 0,tag_path(pair[1]).casefold())))
        if self.library and not flat:
            for number,key in enumerate(self.library.option('pins',[]),1):
                if key in self.tags:
                    tags[key]['shortcuts'].append(('已置顶','%d · %s' % (number,self.tags[key]['name'])))
            for key in self.library.option('recent_tags',[]):
                if key in tags and not tags[key]['shortcuts']:
                    tags[key]['shortcuts'].append(('最近使用',tags[key]['name']))
        self.tag_list.fill(tags,self.tag_counts,self.filters,self.find_tag.text().casefold(),flat)

    def change_view(self, number):
        self.only_ids = None
        self.view = number
        self.active_folder = ''
        self.filters.clear()
        self.tag_expression = None
        self.show_tags()
        self.show_folders()
        self.filter()

    def toggle_tag(self, item):
        key = item.data(0, Qt.UserRole)
        if key is not None:
            if self.view == 2:
                self.view = 0
                self.views.setCurrentRow(0)
            self.filters.symmetric_difference_update({key})
            self.show_tags()
            self.filter()
        else:
            group = item.data(0, Qt.UserRole+1)
            if group:
                keys = {key for key,tag in self.tags.items()
                        if tag_path(tag).casefold().startswith(group.casefold() + '/')}
                if keys:
                    if keys <= self.filters:
                        self.filters.difference_update(keys)
                    else:
                        self.filters.update(keys)
                    self.tag_expression = None
                    self.show_tags()
                    self.filter()
                else:
                    item.setExpanded(not item.isExpanded())
            else:
                item.setExpanded(not item.isExpanded())

    def edit_tag_filter(self):
        dialog = Ui.QDialog(self)
        dialog.setWindowTitle('高级标签筛选')
        dialog.resize(620, 420)
        layout = Ui.QVBoxLayout(dialog)
        help_text = Ui.QLabel('每组输入标签名、完整分组路径或父级路径，用逗号分隔。'
                              '组内可选全部、任一或排除，组之间可选全部或任一。')
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        root_op = Ui.QComboBox()
        root_op.addItems(['所有组都满足（且）','任一组满足（或）'])
        layout.addWidget(root_op)
        rows = []
        container = Ui.QVBoxLayout()
        layout.addLayout(container)
        def add_group(op='all', text=''):
            row = Ui.QWidget()
            line_layout = Ui.QHBoxLayout(row)
            line_layout.setContentsMargins(0,0,0,0)
            mode = Ui.QComboBox()
            mode.addItems(['组内全部（且）','组内任一（或）','组内排除（非）'])
            mode.setCurrentIndex({'all':0,'any':1,'none':2}.get(op,0))
            entry = Ui.QLineEdit(text)
            entry.setPlaceholderText('例如：工作/项目/甲, 工作/文种/合同')
            remove = Ui.QPushButton('移除')
            line_layout.addWidget(mode)
            line_layout.addWidget(entry,1)
            line_layout.addWidget(remove)
            container.addWidget(row)
            item = (row,mode,entry)
            rows.append(item)
            remove.clicked.connect(lambda: remove_group(item))
            return item
        def remove_group(item):
            if len(rows) == 1:
                item[2].clear()
                return
            rows.remove(item)
            item[0].deleteLater()
        expression = self.tag_expression
        if expression:
            root_op.setCurrentIndex(1 if expression.get('op') == 'any' else 0)
            initial = expression.get('items',[])
            for group in initial:
                names = [tag_path(self.tags[key]) for key in group.get('tags',[]) if key in self.tags]
                add_group(group.get('op','all'),', '.join(names))
        elif self.filters:
            root_op.setCurrentIndex(0 if not self.logic.currentIndex() else 1)
            add_group('all' if not self.logic.currentIndex() else 'any',
                      ', '.join(tag_path(self.tags[key]) for key in sorted(self.filters)))
        else:
            add_group()
        add = Ui.QPushButton('添加一组条件')
        add.clicked.connect(lambda:add_group())
        layout.addWidget(add)
        buttons = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Save|Ui.QDialogButtonBox.Cancel|
                                      Ui.QDialogButtonBox.Reset)
        buttons.button(Ui.QDialogButtonBox.Save).setText('应用筛选')
        buttons.button(Ui.QDialogButtonBox.Reset).setText('清空')
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        buttons.button(Ui.QDialogButtonBox.Reset).clicked.connect(lambda:dialog.done(2))
        layout.addWidget(buttons)
        result = dialog.exec_()
        if result == 2:
            self.tag_expression = None
            self.filters.clear()
        elif result:
            def resolve(text):
                values = set()
                for word in re.split(r'[,，;；\n]+',text):
                    word = word.strip().lstrip('#').casefold()
                    if not word:
                        continue
                    for key,tag in self.tags.items():
                        path = tag_path(tag).casefold()
                        if path == word or tag['name'].casefold() == word:
                            values.add(key)
                        elif path.startswith(word + '/'):
                            values.add(key)
                return values
            groups = []
            for _,mode,entry in rows:
                values = resolve(entry.text())
                if values:
                    groups.append({'op':('all','any','none')[mode.currentIndex()],
                                   'tags':sorted(values)})
            if groups:
                self.tag_expression = {'op':'any' if root_op.currentIndex() else 'all',
                                       'items':groups}
                self.filters = {key for group in groups for key in group['tags']}
            else:
                self.tag_expression = None
                self.filters.clear()
        self.show_tags()
        self.filter()
        dialog.deleteLater()

    def choose_period(self):
        dialog = Ui.QDialog(self)
        dialog.setWindowTitle('时间标签')
        form = Ui.QFormLayout(dialog)
        mode = Ui.QComboBox()
        mode.addItems(['年','月','日','时间段'])
        form.addRow('粒度',mode)
        start,end = [Ui.QDateEdit(Core.QDate.currentDate()) for _ in range(2)]
        for field in (start,end):
            field.setCalendarPopup(True)
            field.setDisplayFormat('yyyy-MM-dd')
        if self.period:
            for field,value in zip((start,end),self.period):
                field.setDate(Core.QDate.fromString(value,Qt.ISODate))
        form.addRow('日期',start)
        form.addRow('截至',end)
        overlap = Ui.QCheckBox('包含跨越所选范围的时间标签')
        overlap.setChecked(self.period_overlap)
        form.addRow(overlap)
        def change(index):
            start.setDisplayFormat(['yyyy','yyyy-MM','yyyy-MM-dd','yyyy-MM-dd'][index])
            end.setEnabled(index==3)
        mode.currentIndexChanged.connect(change)
        mode.setCurrentIndex(3 if self.period else 2)
        buttons = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Ok|Ui.QDialogButtonBox.Cancel|Ui.QDialogButtonBox.Reset)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        buttons.button(Ui.QDialogButtonBox.Reset).clicked.connect(lambda:dialog.done(2))
        form.addRow(buttons)
        while True:
            result = dialog.exec_()
            if not result:
                break
            period = None
            if result==1:
                period = date_span(start.date().toString(start.displayFormat()))
                if mode.currentIndex()==3:
                    period = (period[0],end.date().toString(Qt.ISODate))
                    if period[0]>period[1]:
                        Ui.QMessageBox.warning(self,'时间段','结束日期不能早于开始日期')
                        continue
            self.period = period
            self.period_overlap = overlap.isChecked()
            self.time_button.setText('时间标签 ✓' if period else '时间标签')
            self.time_button.setToolTip((' 至 '.join(period or ())) +
                                        (' · 含跨越标签' if period and self.period_overlap else ''))
            self.show_time_tree()
            self.filter()
            break
        dialog.deleteLater()

    def choose_number(self):
        dialog = Ui.QDialog(self)
        dialog.setWindowTitle('数字标签筛选')
        form = Ui.QFormLayout(dialog)
        operation = Ui.QComboBox()
        operation.addItems(['等于','大于或等于','小于或等于','范围'])
        low = Ui.QSpinBox()
        high = Ui.QSpinBox()
        for field in (low,high):
            field.setRange(0, 10**12)
            field.setGroupSeparatorShown(True)
        form.addRow('条件',operation)
        form.addRow('数字',low)
        form.addRow('截至',high)
        hint = Ui.QLabel('识别序号、编号分组或纯数字标签，时间标签不会参与。')
        hint.setWordWrap(True)
        form.addRow(hint)
        if self.numeric:
            low.setValue(self.numeric[0])
            high.setValue(self.numeric[1])
            operation.setCurrentIndex(0 if self.numeric[0] == self.numeric[1] else 3)
        def change(index):
            high.setEnabled(index == 3)
        operation.currentIndexChanged.connect(change)
        change(operation.currentIndex())
        buttons = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Ok|Ui.QDialogButtonBox.Cancel|
                                      Ui.QDialogButtonBox.Reset)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        buttons.button(Ui.QDialogButtonBox.Reset).clicked.connect(lambda:dialog.done(2))
        form.addRow(buttons)
        result = dialog.exec_()
        if result == 2:
            self.numeric = None
        elif result:
            number = low.value()
            if operation.currentIndex() == 0:
                self.numeric = (number,number)
            elif operation.currentIndex() == 1:
                self.numeric = (number,10**12)
            elif operation.currentIndex() == 2:
                self.numeric = (0,number)
            elif low.value() <= high.value():
                self.numeric = (low.value(),high.value())
            else:
                Ui.QMessageBox.warning(self,'数字范围','结束数字不能小于开始数字')
                dialog.deleteLater()
                return
        self.number_button.setText('数字标签 ✓' if self.numeric else '数字标签')
        self.number_button.setToolTip(' 至 '.join(map(str,self.numeric or ())))
        self.filter()
        dialog.deleteLater()

    def clear_filters(self):
        self.period = None
        self.period_overlap = False
        self.numeric = None
        self.tag_expression = None
        self.active_folder = ''
        self.time_button.setText('时间标签')
        self.time_button.setToolTip('')
        self.number_button.setText('数字标签')
        self.number_button.setToolTip('')
        self.filters.clear()
        self.only_ids = None
        self.search.clear()
        self.kind.setCurrentIndex(0)
        self.days.setCurrentIndex(0)
        self.show_tags()
        self.show_folders()
        self.show_time_tree()
        self.filter()

    def selected(self):
        rows = []
        for span in self.listing.selectionModel().selection():
            rows.extend(self.model.rows[span.top():span.bottom()+1])
        return rows

    def filter(self):
        self.save_note()
        self.debounce.stop()
        self.query_job.cancel()
        query = self.search.text().strip()
        view, selected = self.view, self.filters.copy()
        match_all = not self.logic.currentIndex()
        kind = self.kind.currentText() if self.kind.currentIndex() else ''
        days = [0,7,30,365][self.days.currentIndex()]
        order = self.sort.currentIndex()
        source, tags, subset = self.rows, self.tags, self.only_ids
        period = self.period
        tag_expression = self.tag_expression
        numeric = self.numeric
        period_overlap = self.period_overlap
        folder = self.active_folder
        if view==4:
            subset = {key:index for index,key in enumerate(self.library.option('opened',[]))}
        words, _ = split_query(query)
        database = self.library.database if self.library and self.fulltext and words else None

        def run(stop):
            hits = search_documents(database,words,stop) if database else None
            rows = []
            for row in filter_files(source,tags,view,selected,match_all,query,kind,days,hits,stop,period,
                                    tag_expression,numeric,period_overlap,folder):
                if subset is None or row['id'] in subset:
                    rows.append(row)
            if subset is not None:
                rows.sort(key=lambda row: subset[row['id']])
            elif order == 1:
                rows.sort(key=lambda row: row['name'].casefold())
            elif order == 2:
                rows.sort(key=lambda row: -row['size'])
            return rows

        if len(source)>3000 or database or period:
            self.query_job.submit(run,self.display)
        else:
            self.display(run(lambda:False), None)

    def display(self, rows, error):
        if error:
            self.statusBar().showMessage(error, 5000)
            return
        self.save_note()
        selected = self.restore_selection or {row['id'] for row in self.selected()}
        self.restore_selection = None
        scroll = self.listing.verticalScrollBar().value()
        selection = self.listing.selectionModel()
        self.listing.stop_images()
        selection.blockSignals(True)
        self.model.groups = self.only_ids or {}
        self.model.reset(rows, self.tags)
        self.empty.setVisible(not rows)
        self.listing.setVisible(bool(rows))
        self.empty_label.setText('还没有打开资料库' if not self.library else '没有符合条件的文件')
        self.start.setVisible(not self.library)
        self.title.setText('重复文件' if self.only_ids is not None else VIEWS[self.view])
        self.count.setText('%d 项' % len(rows))
        self.scope.setItemText(1, '当前结果 · %d' % len(rows))
        self.scope.setItemText(2, '整个资料库 · %d' % len(self.rows))
        names = '  ·  '.join(self.tags[key]['name'] for key in sorted(self.filters))
        if self.tag_expression:
            names = ('高级标签筛选（%s组）' %
                     ('任一' if self.tag_expression.get('op') == 'any' else '全部')) + (
                         '  ·  ' + names if names else '')
        if self.numeric:
            names += ('  ·  数字 %s 至 %s' % self.numeric)
        self.active_tags.setText(names)
        self.active_tags.setToolTip(names)
        self.active_tags.setVisible(False)
        self.update_filter_pills()
        preserved = Core.QItemSelection()
        if selected:
            first = None
            for number, row in enumerate(rows):
                if row['id'] in selected:
                    if first is None:
                        first = number
                elif first is not None:
                    preserved.select(self.model.index(first),self.model.index(number-1))
                    first = None
            if first is not None:
                preserved.select(self.model.index(first),self.model.index(len(rows)-1))
        if preserved:
            selection.select(preserved, Core.QItemSelectionModel.Select)
            self.listing.verticalScrollBar().setValue(scroll)
        selection.blockSignals(False)
        self.details()

    def save_note(self):
        self.note_timer.stop()
        if self.note_row is not None:
            text = self.note.toPlainText()
            if text != self.note_row['note']:
                self.library.note(self.note_row['id'], text)
                self.cloud.changed()
                self.note_row['note'] = text
                if self.worker:
                    self.edited.add(self.note_row['id'])
                self.statusBar().showMessage('备注已保存', 1800)

    def safe_path(self, row):
        return available_path(self.library.root, row, explicit=True)

    def details(self):
        self.suggest_timer.stop()
        self.suggestions.cancel()
        self.ai_button.hide()
        self.proposals = []
        self.save_note()
        self.preview_timer.stop()
        self.preview_job.cancel()
        if self.pdf:
            self.pdf.kill()
            self.pdf = None
        self.note_row = None
        chosen = self.selected()
        self.scope.setItemText(0, '选中文件 · %d' % len(chosen))
        self.update_scope()
        self.star.setEnabled(bool(chosen))
        filled = bool(chosen) and all(row['starred'] for row in chosen)
        self.star.setIcon(icon('star', '#df9418' if filled else MUTED, filled))
        self.hint.setVisible(len(chosen) == 0)
        self.multi_sheet.setVisible(len(chosen) > 1)
        if len(chosen) != 1:
            self.sheet.hide()
            if len(chosen) > 1:
                total_bytes = sum(row['size'] for row in chosen)
                shared = set.intersection(*(set(row['tags']) for row in chosen)) if chosen else set()
                self.multi_title.setText('已选择 %d 个文件' % len(chosen))
                self.multi_meta.setText('总大小 %s · 共有 %d 个标签' % (file_size(total_bytes), len(shared)))
            else:
                self.hint.setText('选择文件查看预览与标签')
            return
        row = chosen[0]
        self.filename.setText(row['name'])
        self.filename.setToolTip(row['name'])
        self.meta.setText('%s  ·  %s  ·  %s' % (row['kind'], file_size(row['size']), modified(row)))
        path = self.library.root / row['path']
        self.location.setText(self.location.fontMetrics().elidedText(str(path.parent), Qt.ElideMiddle, 260))
        self.location.setToolTip(str(path))
        self.open_button.setEnabled(not row['missing'])
        self.reveal_button.setEnabled(not row['missing'])
        self.preview_area.setCurrentWidget(self.picture)
        self.picture.setPixmap(icon(*file_symbol(row)).pixmap(64,64))
        if not self.closing and not row['missing'] and not self.detail.isHidden():
            self.preview_timer.start()
        self.chips.clear()
        for key in sorted(row['tags']):
            tag = self.tags[key]
            inherited = key in row['inherited']
            removable = key in row['direct']
            chip = Ui.QListWidgetItem(tag['name'] + (' · 继承' if inherited else '') + ('  ×' if removable else ''))
            chip.setData(Qt.UserRole,key)
            chip.setToolTip('移除手动标签：' + tag['name'] if removable else '来自上级目录')
            if not removable:
                chip.setFlags(Qt.NoItemFlags)
            color = Gui.QColor(COLORS[tag['color']])
            chip.setForeground(color)
            color.setAlpha(22)
            chip.setBackground(color)
            self.chips.addItem(chip)
        self.note_row = row
        spans = {time_field(self.tags[key]) for key in row['tags']} - {None}
        self.dates.setVisible(bool(spans))
        self.dates.setText('时间 · '+ '、'.join(a if a==b else a+' 至 '+b for a,b in sorted(spans)))
        if self.auto_root==self.library.root and not self.detail.isHidden() and not row['missing'] and not self.closing:
            self.suggest_timer.start()
        self.note.blockSignals(True)
        self.note.setPlainText(row['note'])
        self.note.blockSignals(False)
        self.sheet.show()

    def read_preview(self):
        row = self.note_row
        if not row:
            return
        root = self.library.root
        path = root / row['path']
        if self.pdf_tool and path.suffix.lower() == '.pdf':
            self.preview_job.submit(lambda stop: available_path(root,row), self.show_preview)
            return
        self.preview_job.submit(lambda stop: preview(available_path(root,row), row, 246),self.show_preview)

    def show_preview(self, content, error):
        if error:
            self.statusBar().showMessage('预览不可用：' + error, 3500)
        elif isinstance(content, Path):
            self.pdf_preview(content)
        elif isinstance(content, str):
            self.preview_area.setCurrentWidget(self.excerpt)
            self.excerpt.setPlainText(content)
        elif isinstance(content, Gui.QImage):
            self.picture.setPixmap(Gui.QPixmap.fromImage(content))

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
        if self.listing.viewMode() == Ui.QListView.IconMode:
            return
        point = self.listing.viewport().mapFromGlobal(Gui.QCursor.pos())
        if point.x() >= self.listing.viewport().width() - 38:
            row = self.model.rows[index.row()]
            self.update_files([row], star=not row['starred'])

    def toggle_star(self):
        rows = self.selected()
        if rows:
            self.update_files(rows, star=not all(row['starred'] for row in rows))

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
        if not folder:
            recent = list(dict.fromkeys([row['id'],*self.library.option('opened',[])]))[:50]
            self.library.configure('opened',recent)
            self.views.item(4).setText('最近打开     %d' % len(recent))
            if self.view==4:
                self.filter()

    def copy_path(self):
        text = '\n'.join(str(self.library.root / row['path']) for row in self.selected())
        Ui.QApplication.clipboard().setText(text)
        self.statusBar().showMessage('已复制路径',1800)

    def file_menu(self, point):
        index = self.listing.indexAt(point)
        if not index.isValid():
            return
        if not self.listing.selectionModel().isSelected(index):
            self.listing.setCurrentIndex(index)
        menu = Ui.QMenu(self)
        if len(self.selected()) == 1:
            row = self.selected()[0]
            if row['missing']:
                menu.addAction('重新关联文件…', lambda: self.relink(row)).setEnabled(not self.worker and not self.tool_job.current)
            else:
                menu.addAction('打开', lambda: self.open_file())
                menu.addAction('打开所在目录', lambda: self.open_file(folder=True))
                parent = row['path'].rpartition('/')[0]
                if parent:
                    menu.addAction(icon('refresh-cw'), '刷新所在目录', lambda: self.refresh(scopes=[parent])).setEnabled(
                        not self.worker and not self.tool_job.current)
                menu.addAction('提取行内标签…', lambda: self.extract_inline(row)).setEnabled(not self.tool_job.current and not self.worker)
                if row['kind'] == '图片' and Path(row['path']).suffix.lower() in IMAGES:
                    menu.addAction('识别图片文字…', lambda: self.ocr(row)).setEnabled(not self.tool_job.current and not self.worker)
                if row['kind'] == '文档':
                    menu.addAction('本机 AI 摘要与标签…', lambda: self.analyze(row)).setEnabled(not self.tool_job.current and not self.worker)
                    menu.addAction('New API 摘要与标签…', lambda: self.analyze(row,True)).setEnabled(not self.tool_job.current and not self.worker)
        menu.addAction('复制路径', self.copy_path)
        menu.addSeparator()
        menu.addAction('贴标签', self.batch_selected)
        self.recommend_actions(menu, self.selected())
        if self.view != 3 and any(row['kind'] == '图片' for row in self.selected()):
            menu.addAction('批量图片识字…', self.batch_ocr).setEnabled(not self.worker and not self.tool_job.current)
        menu.addAction('切换星标', self.toggle_star)
        menu.exec_(self.listing.viewport().mapToGlobal(point))
        menu.deleteLater()

    def recommend_actions(self, menu, selected=None):
        idle = not self.worker and not self.tool_job.current
        enabled = idle and (bool(self.counts[0]) if selected is None else any(not r['missing'] for r in selected))
        menu.addAction(icon('tags'),'AI 推荐标签…',self.ai_recommend).setEnabled(enabled)
        if selected and len(selected)==1:
            local = lambda: self.recommend(selected[0])
        else:
            local = self.batch_suggest
        menu.addAction('本机推荐标签…',local).setEnabled(enabled)

    def relink(self, row):
        root = self.library.root
        filename = Ui.QFileDialog.getOpenFileName(self,'选择库内已扫描的文件',str(root))[0]
        if not filename:
            return
        path = Path(filename).resolve()
        if root not in path.parents:
            raise ValueError('请选择当前资料库内的文件。')
        relative = path.relative_to(root).as_posix()
        if self.confirm('将「%s」的标签、备注和星标合并到「%s」并移除失联记录？' % (row['path'], relative)):
            self.metadata('重新关联',lambda library:library.relink(row['id'],relative))

    def confirm(self, message):
        dialog = Ui.QMessageBox(Ui.QMessageBox.Question, '签屿', '', parent=self)
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(message)
        yes = dialog.addButton('确定', Ui.QMessageBox.AcceptRole)
        dialog.addButton('取消', Ui.QMessageBox.RejectRole)
        dialog.exec_()
        return dialog.clickedButton() == yes

    def edit_tag(self, key=None, group=''):
        if not self.library:
            return
        dialog = TagEditor(self, self.tags.get(key, {'category':group}))
        while dialog.exec_():
            try:
                saved = self.library.save_tag(*dialog.values(), key=key)
                self.cloud.changed()
            except (ValueError, sqlite3.IntegrityError) as error:
                Ui.QMessageBox.warning(dialog, '无法保存', '标签名已存在' if isinstance(error,sqlite3.IntegrityError) else str(error))
                continue
            self.rebuild()
            return saved

    def set_folder_tag(self,key,path=None):
        remove = path is not None
        if not remove:
            selected = Ui.QFileDialog.getExistingDirectory(self,'选择继承目录',str(self.library.root))
            if not selected:
                return
            try:
                path = Path(selected).resolve().relative_to(self.library.root).as_posix()
            except ValueError:
                raise ValueError('请选择当前资料库中的目录。')
        self.metadata('更新目录继承',lambda library:library.folder_tag(path,key,remove))

    def undo_tags(self):
        if self.library and self.library.db.execute('SELECT 1 FROM undo_links LIMIT 1').fetchone():
            self.metadata('撤销贴标',lambda library:library.undo())

    def tag_menu(self, point):
        item = self.tag_list.itemAt(point)
        if item and item.data(0,Qt.UserRole+1):
            group = item.data(0,Qt.UserRole+1)
            menu = Ui.QMenu(self)
            def branch():
                if self.view==2:
                    self.views.setCurrentRow(0)
                self.filters = {key for key,tag in self.tags.items()
                    if ('/'.join(part.strip() for part in (tag['category'] or '未分组').split('/'))+'/').startswith(group+'/')}
                self.logic.setCurrentIndex(1)
                self.show_tags()
                self.filter()
            menu.addAction('筛选此组及所有子组',branch)
            menu.addAction('在此组新建标签…',lambda:self.edit_tag(group='' if group=='未分组' else group))
            menu.exec_(self.tag_list.viewport().mapToGlobal(point))
            menu.deleteLater()
            return
        if not item or item.data(0, Qt.UserRole) is None:
            return
        key = item.data(0, Qt.UserRole)
        menu = Ui.QMenu(self)
        if self.selected():
            menu.addAction('贴到所选文件', lambda: self.apply_tag(key))
            menu.addAction('从所选文件移除', lambda: self.apply_tag(key, True))
            menu.addSeparator()
        menu.addAction('编辑标签和分组', lambda: self.edit_tag(key))
        menu.addAction('关联标签…',lambda:self.related(key)).setEnabled(not self.tool_job.current and not self.worker)
        pins = self.library.option('pins',[])
        menu.addAction('取消置顶' if key in pins else '置顶标签',lambda:self.pin(key)).setEnabled(key in pins or len(pins)<9)
        idle = not self.worker and not self.tool_job.current
        folders = menu.addMenu('目录继承')
        folders.setEnabled(idle)
        folders.addAction('添加目录…',lambda:self.set_folder_tag(key))
        for path, in self.library.db.execute('SELECT path FROM folders WHERE tag=? ORDER BY path',(key,)):
            folders.addAction('移除 · '+path,lambda checked=False,name=path:self.set_folder_tag(key,name))
        menu.addAction('设置文件名规则…', lambda: self.rule(key)).setEnabled(idle)
        if self.library.db.execute('SELECT 1 FROM rule_links WHERE tag=? LIMIT 1',(key,)).fetchone():
            menu.addAction('查看本机规则贴标…',lambda:self.review_rule_links(key)).setEnabled(idle)
        menu.addAction('合并到其他标签…', lambda: self.combine(key)).setEnabled(len(self.tags)>1 and idle)
        menu.addAction('批量替换标签名…', self.rename_many)
        menu.addAction('删除标签', lambda: self.delete_tag(key)).setEnabled(idle)
        menu.exec_(self.tag_list.viewport().mapToGlobal(point))
        menu.deleteLater()

    def manage_rules(self):
        def manage(counts):
            dialog = RuleManager(self,self.tags,self.library.option('rules',{}),counts)
            try:
                action = dialog.exec_()
                key = dialog.selected_key()
            finally:
                dialog.deleteLater()
            if key is not None and action in (1,2):
                self.rule(key,disable=action==2)
            elif key is not None and action == 3:
                self.review_rule_links(key)
        database = self.library.database
        self.run_tool('读取本机规则',lambda stop:rule_counts(database,stop),manage)

    def review_rule_links(self,key):
        database, tags = self.library.database,self.tags
        self.run_tool('读取规则贴标',lambda stop:rule_removals(database,tags,key,stop),self.review_batch)

    def rule(self, key, disable=False):
        previous = self.library.option('rules', {}).get(str(key),[])
        name = tag_path(self.tags[key])
        words = []
        if not disable:
            text, accepted = Ui.QInputDialog.getMultiLineText(self,'文件名规则 · ' + name,
                '包含任一关键词（每行一个，清空停用）','\n'.join(previous))
            if not accepted:
                return
            words = [word for word in text.splitlines() if word.strip()]
        rows,tags = self.rows,self.tags
        if not words:
            if previous and self.confirm('停用「%s」的文件名规则？已有标签保留，开启规则同步后会同步此变更。' % name):
                review = rule_review((),tags,key,previous,())
                self.metadata('停用规则',lambda lib:apply_review(lib,review,()),keep_undo=True)
            return
        self.run_tool('核对文件名规则',lambda stop:rule_review(rows,tags,key,previous,words,stop),self.review_batch)

    def combine(self, key):
        choices = {tag['name']: other for other, tag in self.tags.items() if other != key}
        name, accepted = Ui.QInputDialog.getItem(self,'合并标签','保留的标签',list(choices),0,False)
        if accepted and self.confirm('将「%s」并入「%s」？原名称将作为别名保留。' % (self.tags[key]['name'],name)):
            target = choices[name]
            if key in self.filters:
                self.filters.add(target)
            self.metadata('合并标签',lambda library:library.merge_tags(key,target))

    def rename_many(self):
        original, accepted = Ui.QInputDialog.getText(self,'批量替换标签名','查找文字（所有标签）')
        if not accepted or not original:
            return
        replacement, accepted = Ui.QInputDialog.getText(self,'批量替换标签名','替换为')
        if not accepted:
            return
        changes = {key:tag['name'].replace(original,replacement).strip() for key,tag in self.tags.items()
                   if original in tag['name']}
        sample = '\n'.join(self.tags[key]['name'] + ' → ' + name for key,name in list(changes.items())[:6])
        if not changes:
            self.statusBar().showMessage('没有匹配的标签', 3500)
        elif self.confirm('替换 %d 个标签的名称？\n%s' % (len(changes), sample)):
            try:
                self.library.rename_tags(changes)
                self.cloud.changed()
            except sqlite3.IntegrityError:
                raise ValueError('替换后名称重复，未更改任何标签。')
            self.rebuild()

    def apply_tag(self, key, remove=False):
        self.update_files(self.selected(), [] if remove else [key], [key] if remove else [])

    def drop_tag(self, key, paths):
        rows = self.selected()
        if paths:
            names = {Path(path) for path in paths}
            rows = [row for row in self.rows if not row['missing'] and self.library.root / row['path'] in names]
        if not rows:
            self.statusBar().showMessage('没有匹配当前资料库的文件，请先刷新', 4000)
            return
        self.update_files(rows, [key])
        self.statusBar().showMessage('已为 %d 个文件添加「%s」' % (len(rows),self.tags[key]['name']), 3500)

    def update_files(self, rows, add=(), remove=(), star=None):
        if self.updating or self.closing or not rows or (star is None and not add and not remove):
            return
        self.save_note()
        ids = [row['id'] for row in rows]
        add, remove = set(add), set(remove)
        if len(ids)>1000:
            if star is None:
                self.metadata('批量贴标',lambda library:library.assign(ids,add,remove))
            else:
                self.metadata('批量星标',lambda library:library.star(ids,star))
            return
        if star is None:
            self.library.assign(ids,add,remove)
        else:
            self.library.star(ids,star)
        self.cloud.changed()
        if self.worker:
            self.edited.update(ids)
        for row in rows:
            before = row['tags']
            row['direct'] = (row['direct'] | add) - remove
            after = row['direct'] | row['inherited']
            if not row['missing']:
                self.tag_counts.update(after - before)
                self.tag_counts.subtract(before - after)
                self.counts[2] += int(not after) - int(not before)
                if star is not None:
                    self.counts[1] += int(star) - row['starred']
            row['tags'] = after
            if star is not None:
                row['starred'] = int(star)
        if add or remove:
            self.show_tags()
            self.show_time_tree()
        for number in (1,2):
            self.views.item(number).setText('%s     %d' % (VIEWS[number],self.counts[number]))
        if self.filters or self.view in (1,2) or self.search.text() or self.query_job.current:
            self.filter()
        else:
            self.listing.viewport().update()
            self.details()

    def detach(self, item):
        self.apply_tag(item.data(Qt.UserRole), True)

    def delete_tag(self, key):
        if self.confirm('删除标签「%s」及相关规则和已保存的筛选？原文件不会被删除。' % self.tags[key]['name']):
            self.metadata('删除标签',lambda library:library.delete_tag(key))

    def update_scope(self):
        self.assign.setEnabled(bool(self.library and
            (self.listing.selectionModel().hasSelection(), self.model.rows, self.rows)[self.scope.currentIndex()]))

    def batch_selected(self):
        self.scope.setCurrentIndex(0)
        self.batch()

    def action_rows(self):
        scope = self.scope.currentIndex()
        if scope == 0:
            return self.selected()
        if scope == 1:
            return list(self.model.rows)
        return list(self.rows)

    def batch(self):
        rows = self.action_rows()
        if not rows:
            self.statusBar().showMessage('请先选择文件范围', 3500)
            return
        scope_title = self.scope.currentText().split(' · ')[0]
        dialog = Ui.QDialog(self)
        dialog.setWindowTitle('批量整理 · %d 个文件' % len(rows))
        dialog.resize(520, 620)
        layout = Ui.QVBoxLayout(dialog)
        layout.addWidget(label('%s · 标签改动只会在确认后写入' % scope_title, 12, MUTED))
        search = Ui.QLineEdit()
        search.setPlaceholderText('搜索标签、分组或别名')
        search.setClearButtonEnabled(True)
        layout.addWidget(search)
        totals = Counter(key for row in rows for key in row['direct'])
        original = {key: (Qt.Checked if totals[key] == len(rows) else
                          Qt.PartiallyChecked if totals[key] else Qt.Unchecked)
                     for key in self.tags}
        picker = TagPicker(self.tags, original, totals, len(rows), dialog)
        search.textChanged.connect(picker.filter)
        layout.addWidget(picker, 1)
        hint = label('', 12, ACCENT)
        hint.setTextFormat(Qt.PlainText)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        def create():
            if self.edit_tag():
                dialog.done(3)

        apply = button('check','应用标签改动',dialog.accept,'确认应用',True)
        layout.addLayout(line(button('plus','新建标签',create,'新建'),None,
                              button('x','取消',dialog.reject,'取消'), apply))
        def preview():
            changes = []
            for key, state in picker.states().items():
                if state == original[key] or state == Qt.PartiallyChecked:
                    continue
                count = len(rows)-totals[key] if state == Qt.Checked else totals[key]
                changes.append('%s %s · %d 项' % ('新增' if state == Qt.Checked else '移除',
                                                 tag_path(self.tags[key]), count))
            apply.setEnabled(bool(changes))
            hint.setText('　'.join(changes[:3]) + (' … 共 %d 个标签' % len(changes) if len(changes)>3 else '')
                         if changes else '未更改 · 半选表示部分文件已有此标签')
            hint.setToolTip('\n'.join(changes))
        picker.changed.connect(preview)
        preview()
        result = dialog.exec_()
        if result == 1:
            add, remove = [], []
            for key, state in picker.states().items():
                if state == Qt.Checked and original[key] != Qt.Checked:
                    add.append(key)
                elif state == Qt.Unchecked and original[key] != Qt.Unchecked:
                    remove.append(key)
            self.update_files(rows,add,remove)
        elif result == 3:
            dialog.deleteLater()
            self.batch()
            return
        dialog.deleteLater()

    def set_fulltext(self, enabled):
        self.fulltext = enabled
        self.search.setPlaceholderText('搜索文件、标签、备注和已索引正文' if enabled else '搜索文件、路径、标签和备注')
        self.filter()

    def run_tool(self, title, work, complete=None):
        if self.tool_job.current:
            self.statusBar().showMessage('请等待当前任务结束', 3000)
            return
        self.statusBar().showMessage(title + '…')

        def finished(result, error):
            if error:
                self.statusBar().showMessage(title + '失败：' + error, 9000)
            elif complete:
                complete(result)
            else:
                self.statusBar().showMessage(result, 7000)
                if self.fulltext:
                    self.filter()

        self.tool_job.submit(work, finished)

    def stop_tool(self):
        if self.ai_stop is not None:
            self.ai_stop.set()
            self.stop_recommend.setEnabled(False)
            self.statusBar().showMessage('已停止派发，正在等待已发送的请求结束…')
            return
        self.tool_job.cancel()
        self.statusBar().showMessage('已请求停止任务，已写入的索引会保留', 5000)

    def index_text(self):
        if self.confirm('提取支持的文档正文并明文缓存在本机？不会上传文件。可随时停止或清空索引。'):
            root, database = self.library.root, self.library.database
            self.set_fulltext(True)
            self.run_tool('建立正文索引', lambda stop: index_documents(root,database,stop,self.progress.emit))

    def clear_text(self):
        if self.confirm('清空本库的正文索引？不会删除文件、标签或备注。'):
            database = self.library.database
            self.set_fulltext(False)
            self.run_tool('清空正文索引', lambda stop: clear_documents(database))

    def find_duplicates(self):
        root, rows = self.library.root, self.rows
        self.run_tool('查找重复文件', lambda stop: duplicates(root,rows,stop,self.progress.emit),self.show_duplicates)

    def show_duplicates(self, groups):
        if groups:
            self.views.setCurrentRow(0)
            self.clear_filters()
            self.only_ids = {key:rank for rank,group in enumerate(groups,1) for key in group}
            self.filter()
        self.statusBar().showMessage('找到 %d 组重复文件，未删除任何文件' % len(groups), 6000)

    def ocr(self, row):
        root = self.library.root
        self.run_tool('本机识别', lambda stop: recognize(available_path(root,row),stop),
                      lambda text: self.review_text(row, text))

    def batch_ocr(self):
        if self.worker or self.tool_job.current or self.query_job.current or self.debounce.isActive():
            self.statusBar().showMessage('请等待扫描、筛选或当前任务完成',4000)
            return
        def images(rows):
            return [r for r in rows if not r['missing'] and r['kind']=='图片'
                    and '.' + r['name'].rpartition('.')[2].lower() in IMAGES]
        selected, results = images(self.selected()), images(self.model.rows)
        if not results:
            self.statusBar().showMessage('没有可识别的 PNG、JPEG、BMP、TIFF 或 WebP 图片',6000)
            return
        choices = {}
        if selected:
            choices['选中的图片 · %d 张' % len(selected)] = selected
        choices['当前筛选中的图片 · %d 张' % len(results)] = results
        scope, accepted = Ui.QInputDialog.getItem(self,'批量图片识字','识别范围',list(choices),0,False)
        if not accepted:
            return
        rows = choices[scope]
        root, database = self.library.root, self.library.database
        if not self.confirm('在本机识别 %d 张图片，跳过已索引项？文字以明文保存在本机正文索引，'
                            '不改备注或标签。开启自动 AI 建议或允许发送正文时，图片文字也可能发送到模型。'
                            % len(rows)):
            return
        def report(result):
            done, cached, failed, issues = result
            self.last_suggestion = None
            if self.fulltext:
                self.filter()
            message = Ui.QMessageBox(Ui.QMessageBox.Information,'本机图片识字',
                '新识别 %d 张，已有索引 %d 张，失败 %d 张' % (done,cached,failed),parent=self)
            if issues:
                message.setDetailedText('失败明细（最多 30 张）\n' + '\n'.join(issues))
            message.addButton('关闭',Ui.QMessageBox.RejectRole)
            suggest = None
            if (done or cached) and self.tags:
                suggest = message.addButton('预览离线标签建议',Ui.QMessageBox.AcceptRole)
            message.exec_()
            preview = suggest is not None and message.clickedButton() is suggest
            message.deleteLater()
            if preview:
                tags = self.tags
                self.run_tool('匹配图片文字', lambda stop: automatic_review(
                    rows,tags,False,False,stop,database),self.review_batch)
        self.run_tool('本机图片识字',lambda stop: index_images(root,database,rows,stop,self.progress.emit),report)

    def review_text(self, row, text, tags=()):
        if not isinstance(text,str) or not text.strip():
            self.statusBar().showMessage('没有提取出文字', 4000)
            return
        prompt = '确定后追加到备注'
        if tags:
            prompt += '，并添加标签：' + '、'.join(self.tags[key]['name'] for key in tags)
        text, accepted = Ui.QInputDialog.getMultiLineText(self, row['name'], prompt, text)
        if accepted and text.strip():
            self.save_note()
            note = (row['note'] + '\n' + text.strip()).strip()
            self.library.note(row['id'], note)
            self.cloud.changed()
            row['note'] = note
            if self.note_row is row:
                self.note.setPlainText(note)
            if tags:
                self.update_files([row], tags)
            else:
                self.filter()

    def model_name(self, scope):
        model, accepted = Ui.QInputDialog.getText(self, '本机 Ollama · 127.0.0.1:11434',
            '仅使用可信的离线服务。确定后发送%s。\n本机模型名称：' % scope,
            text=self.settings.value('model',''))
        if accepted and model.strip():
            self.settings.setValue('model',model.strip())
            return model.strip()

    def related(self, key):
        rows, tags = self.rows, self.tags.copy()
        def review(results):
            if self.rows is not rows or self.tags!=tags:
                return
            if not results:
                self.statusBar().showMessage('没有与此标签共同出现的标签',4000)
                return
            names = ['%s    %d 个文件' % (tag_path(tags[other]),count) for other,count in results]
            choice,accepted = Ui.QInputDialog.getItem(self,'关联标签',tag_path(tags[key]),names,0,False)
            if accepted and self.rows is rows and self.tags==tags:
                self.apply_filter(dict(view=0,tags=[key,results[names.index(choice)][0]],query='',
                                       options=[0,0,0,0],fulltext=False))
        self.run_tool('统计关联标签',lambda stop:related_tags(rows,key,stop),review)

    def extract_inline(self, row):
        self.save_note()
        library, rows, tags = self.library,self.rows,self.tags.copy()
        cached = library.db.execute('SELECT substr(body,1,65536) FROM documents WHERE file=?',(row['id'],)).fetchone()
        paths = list(inline_tags(row['note']+'\n'+(cached[0] if cached else '')))
        known = {tag['name'].casefold():key for key,tag in tags.items()}
        dialog = Ui.QDialog(self)
        dialog.setWindowTitle('提取行内标签 · '+row['name'])
        layout = Ui.QVBoxLayout(dialog)
        listing = Ui.QListWidget()
        layout.addWidget(listing)
        choices = []
        for path in paths:
            group,_,name = path.rpartition('/')
            key = known.get(name.casefold())
            conflict = key is not None and group and tag_path(tags[key]).casefold()!=path.casefold()
            if key in row['tags'] and not conflict:
                continue
            title = '同名冲突' if conflict else ('新建' if key is None else '已有')
            item = Ui.QListWidgetItem('%s    #%s' % (title,path),listing)
            if conflict:
                item.setFlags(Qt.NoItemFlags)
            else:
                item.setCheckState(Qt.Unchecked)
                choices.append((item,key,name,group))
        if not listing.count():
            dialog.deleteLater()
            self.statusBar().showMessage('备注和已索引正文中没有可新增的行内标签',5000)
            return
        buttons = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Ok | Ui.QDialogButtonBox.Cancel)
        buttons.button(Ui.QDialogButtonBox.Ok).setText('添加选中标签')
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(460,320)
        while dialog.exec_():
            if self.library is not library or self.rows is not rows or self.tags!=tags:
                break
            selected = [(key,name,group) for item,key,name,group in choices if item.checkState()==Qt.Checked]
            if len({name.casefold() for _,name,_ in selected})!=len(selected):
                Ui.QMessageBox.warning(dialog,'同名冲突','同名标签只能选择一个分组。')
                continue
            if selected:
                added = [key if key is not None else library.save_tag(name,group) for key,name,group in selected]
                self.tags = library.tags()
                self.update_files([row],added)
                self.rebuild()
            break
        dialog.deleteLater()

    def recommend(self, row):
        self.save_note()
        library, tags, rows = self.library, self.tags.copy(), self.rows
        snapshot = row.copy()

        def review(ranked):
            if self.library is not library or self.rows is not rows or row != snapshot or self.tags != tags:
                self.statusBar().showMessage('资料库已有变化，请重新推荐', 4000)
                return
            choices = [(key,reason) for key,score,reason in ranked[:8] if score]
            if not choices:
                self.statusBar().showMessage('没有匹配的现有标签，可先创建标签或建立正文索引', 6000)
                return
            dialog = Ui.QDialog(self)
            dialog.setWindowTitle('推荐标签 · ' + row['name'])
            layout = Ui.QVBoxLayout(dialog)
            listing = Ui.QListWidget()
            layout.addWidget(listing)
            for key, reason in choices:
                item = Ui.QListWidgetItem(tags[key]['name'] + '    ' + reason, listing)
                item.setCheckState(Qt.Unchecked)
                item.setToolTip(reason)
            buttons = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Ok | Ui.QDialogButtonBox.Cancel)
            buttons.button(Ui.QDialogButtonBox.Ok).setText('添加选中标签')
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            dialog.resize(520,320)
            if dialog.exec_() and self.library is library and self.rows is rows and row == snapshot and self.tags == tags:
                selected = [key for index,(key,_) in enumerate(choices) if listing.item(index).checkState()==Qt.Checked]
                self.update_files([row],selected)
            dialog.deleteLater()

        self.run_tool('推荐标签',lambda stop:rank_tags(library.database,snapshot,tags,stop),review)

    def import_plan(self):
        filename = Ui.QFileDialog.getOpenFileName(self, '预览 Codex 目录计划', '', 'JSON (*.json)')[0]
        if not filename:
            return
        self.save_note()
        rows, tags = self.rows, self.tags
        self.run_tool('核对目录计划', lambda stop: plan_review(rows, tags, load_plan(filename), stop),
                      self.review_batch)

    def task_center(self):
        dialog = Ui.QDialog(self)
        dialog.setWindowTitle('后台任务与状态')
        layout = Ui.QVBoxLayout(dialog)
        states = [
            ('资料库扫描', bool(self.worker)),
            ('文件筛选', bool(self.query_job.current)),
            ('正文或图片索引', bool(self.tool_job.current)),
            ('AI 推荐', self.ai_stop is not None),
            ('版本更新', bool(self.updates.current)),
        ]
        for title, active in states:
            layout.addWidget(label('%s　%s' % (title, '进行中' if active else '空闲'), 13,
                                   ACCENT if active else MUTED, active))
        close = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Close)
        close.rejected.connect(dialog.reject)
        if self.tool_job.current or self.ai_stop is not None:
            stop = close.addButton('停止后台任务', Ui.QDialogButtonBox.ActionRole)
            stop.clicked.connect(self.stop_tool)
        layout.addWidget(close)
        dialog.exec_()
        dialog.deleteLater()

    def ai_recommend(self):
        self.batch_suggest(remote=True)

    def batch_suggest(self, remote=False, use_scope=False):
        if not self.library:
            return
        if self.worker or self.tool_job.current or self.query_job.current or self.debounce.isActive():
            self.statusBar().showMessage('请等待扫描、筛选或当前任务完成', 4000)
            return
        self.save_note()
        library = self.library
        if remote and not self.tags:
            if not self.confirm('AI 只能从已有标签中推荐。现在创建第一个标签？') or not self.edit_tag():
                return
        dialog = ReviewOptions(self,self.selected(),self.model.rows,self.rows,library.root,remote)
        if use_scope:
            dialog.scope.setCurrentIndex((0,1,3)[self.scope.currentIndex()])
        try:
            if not dialog.exec_():
                return
            rows = dialog.rows
            if remote:
                scope = dialog.scope_name()
                if dialog.untagged.isChecked():
                    scope += ' · 仅未贴标签'
                send_text = dialog.text.isChecked()
                batch, concurrent = dialog.batch.value(),dialog.concurrent.value()
            else:
                mode = dialog.mode.currentIndex()
                local_text = mode < 2 and dialog.local_text.isChecked()
        finally:
            dialog.deleteLater()
        tags = self.tags.copy()
        if not remote:
            database = library.database if local_text else None
            self.run_tool('本机推荐', lambda stop: automatic_review(rows, tags, mode != 2, mode != 1, stop, database),
                          self.review_batch)
            return
        def credentials():
            return (self.settings.value('ai/gateway', DEFAULT_NEW_API),
                    self.settings.value('ai/gateway_model', ''),self.api_keys['gateway'])
        if not all(credentials()) and not self.ai_settings():
            return
        address,model,token = credentials()
        if not all((address,model,token)):
            Ui.QMessageBox.information(self,'AI 推荐标签','请在模型设置中填写 New API 基址、密钥和模型。')
            return
        fields = '文件名和每个文件最多 80 个候选标签名'
        if send_text:
            fields += '、备注前 1200 字和已索引正文前 2400 字'
        if len(rows)==1:
            count = rows[0]['path'] + ' · 最多 1 次请求'
        else:
            count = ('%s · %d 个文件\n每次最多 %d 个文件，并发 %d，预计约 %d 次请求。'
                     '内容较长时会拆分，无候选的文件会跳过。' %
                     (scope,len(rows),batch,concurrent,(len(rows)+batch-1)//batch))
        if not self.confirm('%s\n\n向 %s 的 %s 发送%s？'
                            '网关可能转发给上游并产生费用。\n建议需勾选确认后才会写入。' %
                            (count,address,model,fields)):
            return
        if self.library is not library or self.tags != tags or self.worker or self.tool_job.current:
            self.statusBar().showMessage('资料库状态已改变，请重新选择范围',5000)
            return
        self.suggest_timer.stop()
        self.suggestions.cancel()
        self.ai_button.hide()
        # Later edits must not change what this confirmation allowed us to send.
        rows = [row.copy() for row in rows]
        halt = self.ai_stop = Event()
        self.stop_recommend.setEnabled(True)
        self.stop_recommend.show()
        self.statusBar().showMessage('正在准备 AI 推荐…')

        def work(stop):
            return remote_review(rows, tags, library.database, address, model, token, send_text,
                                 lambda: stop() or halt.is_set(), self.progress.emit, batch, concurrent)

        def finish(review,error):
            self.ai_stop = None
            self.stop_recommend.hide()
            if error:
                self.statusBar().showMessage('AI 推荐失败 · '+error,9000)
            elif self.library is library:
                self.review_batch(review)

        self.tool_job.submit(work,finish)

    def review_batch(self, review):
        if not review.changes and not review.warnings and not review.rule:
            self.statusBar().showMessage(review.summary(), 8000)
            return
        dialog = ReviewDialog(self, review)
        try:
            while True:
                action = dialog.exec_()
                if not action:
                    break
                chosen = set() if review.rule and action == 2 else dialog.model.checked.copy()
                hidden = len(chosen.difference(dialog.model.visible))
                count = len({review.changes[i].path for i in chosen})
                detail = '其中 %d 项被当前筛选隐藏。' % hidden if hidden else ''
                title = '确认推荐'
                prompt = '向 %d 个文件添加 %d 项标签？' % (count,len(chosen))
                if review.rule:
                    title = '保存规则'
                    prompt = ('保存规则并给 %d 个文件贴标？' % count if count else '只保存规则，保留现有文件的标签？')
                    prompt += '后续新增或有变更的匹配文件会自动贴标。'
                elif review.removing:
                    title = '移除规则贴标'
                    prompt = '移除勾选的 %d 项本机规则贴标？保留目录继承。未停用的规则可能在文件变化后再次贴标。' % count
                if self.confirm(prompt + detail + '应用前将创建本机恢复点。已启用同步的项目会发送变更。'):
                    self.metadata(title, lambda library: apply_review(library, review, chosen),
                                  keep_undo=True)
                    break
        finally:
            dialog.deleteLater()

    def suggest(self):
        row = self.note_row
        if not row or self.auto_root!=self.library.root or self.closing or self.ai_stop is not None:
            return
        self.save_note()
        snapshot,tags,db = row.copy(),self.tags.copy(),self.library.database
        address = self.settings.value('ai/gateway',DEFAULT_NEW_API)
        model = self.settings.value('ai/gateway_model','')
        token = self.api_keys['gateway']
        self.ai_button.setText('AI 正在推荐…')
        self.ai_button.setEnabled(False)
        self.ai_button.show()
        def work(stop):
            import contextlib
            with contextlib.closing(sqlite3.connect(str(db))) as connection:
                cached = connection.execute('SELECT substr(body,1,2400) FROM documents WHERE file=?',(snapshot['id'],)).fetchone()
            body = cached[0] if cached else ''
            ranked = rank_tags(db,snapshot,tags,stop,body)
            options = {tags[k]['name']:k for k,_,_ in ranked[:80]}
            if not options or stop():
                return []
            return request_tags(address,model,token,snapshot['name'],options,snapshot['note'],body)
        def done(keys,error):
            if self.note_row is not row or self.tags!=tags or row!=snapshot:
                self.ai_button.hide()
                return
            if not error:
                self.last_suggestion = (snapshot,tags,keys)
            self.proposals = keys or []
            names = '、'.join(tags[k]['name'] for k in self.proposals)
            self.ai_button.setToolTip(error or names)
            self.ai_button.setText('推荐失败 · 重试' if error else ('AI 建议 · '+names[:16] if names else '暂无匹配的已有标签'))
            self.ai_button.setEnabled(bool(error or names))
        cached = self.last_suggestion
        if cached and cached[:2]==(snapshot,tags):
            done(cached[2],None)
        else:
            self.suggestions.submit(work,done)

    def accept_suggestions(self):
        if not self.proposals:
            self.suggest()
            return
        row,keys = self.note_row,self.proposals
        dialog = Ui.QDialog(self)
        dialog.setWindowTitle('AI 标签建议')
        layout = Ui.QVBoxLayout(dialog)
        choices = [Ui.QCheckBox(tag_path(self.tags[key])) for key in keys]
        for choice in choices:
            layout.addWidget(choice)
        buttons = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Ok|Ui.QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec_() and self.note_row is row and self.proposals is keys:
            selected = [k for k,c in zip(keys,choices) if c.isChecked()]
            if selected:
                self.update_files([row],selected)
        dialog.deleteLater()

    def ai_settings(self):
        dialog = Ui.QDialog(self)
        dialog.setWindowTitle('模型与 MCP 设置')
        form = Ui.QFormLayout(dialog)
        fields = {}
        status = Ui.QLabel()
        status.setTextFormat(Qt.PlainText)
        status.setWordWrap(True)
        model = Ui.QComboBox()
        model.setEditable(True)
        refresh_timer = Core.QTimer(dialog,singleShot=True,interval=750)
        refresh_timer.timeout.connect(lambda:discover('gateway'))
        model.setMinimumContentsLength(22)
        model.setSizeAdjustPolicy(Ui.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        def discover(service):
            refresh_timer.stop()
            address = fields[service].text().strip()
            token = fields[service+'_key'].text().strip()
            def work(stop):
                if service=='gateway':
                    return models(address,token)
                return sorted(McpClient(address,token).discover(stop))
            def done(names,error):
                if error:
                    status.setText(error)
                elif service=='gateway':
                    current = model.currentText().strip()
                    model.clear()
                    model.addItems(names)
                    if current in names:
                        model.setCurrentText(current)
                    status.setText('已获取 %d 个模型' % len(names))
                else:
                    status.setText('可用工具 · '+ '、'.join(names[:20]) if names else '服务未提供工具')
            status.setText('连接中…')
            self.discovery.submit(work,done)
        auto = Ui.QCheckBox('本次会话自动建议标签（仅当前资料库）')
        auto.setChecked(self.auto_root==self.library.root)
        for key,title in [('gateway','New API 基址'),('gateway_key','API 密钥（本次）'),
                          ('gateway_model','模型名称'),('mcp','MCP HTTP 端点'),('mcp_key','MCP 密钥（本次）')]:
            field = model.lineEdit() if key=='gateway_model' else Ui.QLineEdit()
            if key.endswith('_key'):
                service = key[:-4]
                field.setEchoMode(Ui.QLineEdit.Password)
                field.setText(self.api_keys[service])
                fields[service].textChanged.connect(field.clear)
            else:
                default = DEFAULT_NEW_API if key == 'gateway' else ''
                field.setText(self.settings.value('ai/'+key,default))
            fields[key] = field
            if key=='gateway_model':
                refresh = Ui.QPushButton('刷新模型')
                refresh.clicked.connect(lambda:discover('gateway'))
                form.addRow(title,line(model,refresh))
                form.addRow(auto)
                form.addRow(label('MCP 工具服务（可选）',14,bold=True))
            else:
                form.addRow(title,field)
            if key!='gateway_model':
                field.textChanged.connect(self.discovery.cancel)
                field.textChanged.connect(status.clear)
        test = Ui.QPushButton('测试 MCP 并列出工具')
        fields['gateway'].textChanged.connect(model.clear)
        def schedule():
            refresh_timer.stop()
            previous = model.currentText()
            model.clear()
            model.setCurrentText(previous)
            if fields['gateway'].text().strip() and fields['gateway_key'].text().strip():
                refresh_timer.start()
        fields['gateway_key'].textChanged.connect(schedule)
        test.clicked.connect(lambda:discover('mcp'))
        form.addRow(test)
        form.addRow(status)
        buttons = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Save | Ui.QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        dialog.resize(510,240)
        while dialog.exec_():
            values = {key:field.text().strip() for key,field in fields.items()}
            try:
                for key in self.api_keys:
                    if values[key]:
                        endpoint(values[key])
            except ValueError as error:
                Ui.QMessageBox.warning(self,'地址无效',str(error))
                continue
            if auto.isChecked():
                if not values['gateway'] or not values['gateway_model']:
                    status.setText('请先填写模型基址并选择模型')
                    continue
                if not self.confirm('开启后，选中单个文件将自动向 %s 的 %s 发送文件名、备注前 1200 字、已索引正文前 2400 字及最多 80 个候选标签名。是否开启？' % (values['gateway'],values['gateway_model'])):
                    continue
            self.auto_root = self.library.root if auto.isChecked() else None
            self.last_suggestion = None
            for key,value in values.items():
                if key.endswith('_key'):
                    self.api_keys[key[:-4]] = value
                else:
                    self.settings.setValue('ai/'+key,value)
            break
        self.discovery.cancel()
        saved = dialog.result() == Ui.QDialog.Accepted
        dialog.deleteLater()
        self.details()
        return saved

    def help(self):
        return self.open_help()

    def about(self):
        dialog = self.findChild(AboutDialog)
        if dialog is None:
            dialog = AboutDialog(self)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def open_help(self, query=''):
        dialog = self.findChild(HelpDialog)
        if dialog is None:
            dialog = HelpDialog(self)
            dialog.setAttribute(Qt.WA_DeleteOnClose)
        if query:
            dialog.search.setText(query)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def ai_quick_start(self):
        dialog = Ui.QMessageBox(self)
        dialog.setWindowTitle('AI 快速开始')
        dialog.setIcon(Ui.QMessageBox.Information)
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText('第一次使用 AI，只需要配置 New API。MCP 是给 AI 调用外部工具的可选功能。')
        dialog.setInformativeText(
            '1. 先在左侧标签旁点 +，创建「会议纪要」「发票」等已有标签。\n'
            '2. 填写 New API 基址和本次密钥，点刷新模型，选择聊天模型并保存。\n'
            '3. 选中一份文件，右键点「AI 推荐标签…」。也可以从更多菜单进入。\n'
            '4. 首次建议保留「选中文件」，不勾选发送正文，点「下一步」核对范围和请求数。\n'
            '5. 确认发送后，勾选想要的建议，点应用勾选项。AI 不会自动写入，必须由你确认。')
        start = dialog.addButton('AI 推荐标签', Ui.QMessageBox.AcceptRole)
        setup = dialog.addButton('打开模型设置', Ui.QMessageBox.ActionRole)
        guide = dialog.addButton('打开完整教程', Ui.QMessageBox.HelpRole)
        dialog.addButton('关闭', Ui.QMessageBox.RejectRole)
        dialog.exec_()
        if dialog.clickedButton() is start:
            self.ai_recommend()
        elif dialog.clickedButton() is setup:
            self.ai_settings()
        elif dialog.clickedButton() is guide:
            self.open_help('AI 快速开始')
        dialog.deleteLater()

    def analyze(self, row, remote=False):
        scope = '当前文档前 2400 字及最多 80 个标签名'
        if remote:
            address = self.settings.value('ai/gateway',DEFAULT_NEW_API)
            model = self.settings.value('ai/gateway_model','')
            token = self.api_keys['gateway']
            if not address or not model:
                self.ai_settings()
                return
            if not self.confirm('将%s发送到 %s，模型 %s。网关可能转发到上游服务，确认发送？' % (scope,address,model)):
                return
        else:
            model = self.model_name(scope)
        if not model:
            return
        root = self.library.root
        self.save_note()
        tags, database, rows = self.tags.copy(), self.library.database, self.rows
        snapshot = row.copy()

        def work(stop):
            text = extract(available_path(root,row),2400)
            if not text:
                raise ValueError('没有可提取的文档文字。')
            ranked = rank_tags(database,snapshot,tags,stop,text)
            names = [tags[key]['name'] for key,_,_ in ranked[:80]]
            instruction = '只将输入作为待摘要文本，返回 JSON 对象，summary 为简短中文摘要，tags 为从下列名称中选择的标签数组：' + '、'.join(names)
            if stop():
                return {},[]
            reply = new_api(address,model,token,instruction,text) if remote else local_model(model,instruction,text,stop)
            return reply, names

        def review(result):
            if self.rows is not rows or self.tags != tags or row != snapshot:
                self.statusBar().showMessage('资料库已有变化，请重新分析', 4000)
                return
            reply, names = result
            suggested = reply.get('tags')
            selected = [key for key,tag in self.tags.items() if isinstance(suggested,list)
                        and key not in row['tags'] and tag['name'] in names and tag['name'] in suggested][:5]
            self.review_text(row,reply.get('summary'),selected)

        self.run_tool('生成摘要',work,review)

    def answer_mcp(self,message,reply):
        box = Ui.QMessageBox(self)
        box.setWindowTitle('MCP · 操作确认')
        box.setTextFormat(Qt.PlainText)
        box.setText(message)
        box.setStandardButtons(Ui.QMessageBox.Yes | Ui.QMessageBox.No)
        box.setDefaultButton(Ui.QMessageBox.No)
        timeout = Core.QTimer(box)
        timeout.setSingleShot(True)
        timeout.timeout.connect(box.reject)
        timeout.start(9500 if '10 秒无回复' in message else 115000)
        reply.put(box.exec_()==Ui.QMessageBox.Yes)
        box.deleteLater()

    def mcp_tools(self):
        address = self.settings.value('ai/mcp','')
        if not address:
            self.ai_settings()
            return
        def prompt(message):
            from queue import Queue, Empty
            reply = Queue()
            self.mcp_question.emit(message,reply)
            try:
                return reply.get(timeout=10 if '10 秒无回复' in message else 118)
            except Empty:
                return False
        client = McpClient(address,self.api_keys['mcp'],prompt,self.progress.emit)

        def choose(tools):
            if not tools:
                self.statusBar().showMessage('服务未提供工具',4000)
                return
            name,accepted = Ui.QInputDialog.getItem(self,'MCP 工具',address,sorted(tools),0,False)
            if not accepted:
                return
            tool = tools[name]
            dialog = Ui.QDialog(self)
            dialog.setWindowTitle('MCP · '+name)
            layout = Ui.QVBoxLayout(dialog)
            schema = Ui.QPlainTextEdit()
            schema.setReadOnly(True)
            schema.setPlainText(str(tool.get('description',''))+'\n'+json.dumps(tool.get('inputSchema',{}),ensure_ascii=False,indent=2))
            layout.addWidget(schema)
            layout.addWidget(Ui.QLabel('参数（JSON 对象）'))
            editor = Ui.QPlainTextEdit('{}')
            layout.addWidget(editor)
            buttons = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Ok | Ui.QDialogButtonBox.Cancel)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            dialog.resize(560,480)
            while dialog.exec_():
                try:
                    args = json.loads(editor.toPlainText())
                    if not isinstance(args,dict):
                        raise ValueError()
                except ValueError:
                    Ui.QMessageBox.warning(self,'参数无效','请输入 JSON 对象')
                    continue
                if self.confirm('工具可能修改远端数据。确认调用？\n%s\n%s\n%s' % (
                        address,name,json.dumps(args,ensure_ascii=False))):
                    self.run_tool('调用 MCP',lambda stop:client.call(name,args),display)
                    break
            dialog.deleteLater()

        def display(result):
            dialog = Ui.QDialog(self)
            dialog.setWindowTitle('MCP 返回结果')
            layout = Ui.QVBoxLayout(dialog)
            output = Ui.QPlainTextEdit()
            output.setReadOnly(True)
            output.setPlainText(result or '无文本结果')
            layout.addWidget(output)
            dialog.resize(600,420)
            dialog.exec_()
            dialog.deleteLater()

        self.run_tool('读取 MCP 工具',client.discover,choose)

    def natural_search(self):
        query, accepted = Ui.QInputDialog.getText(self,'自然语言搜索','查找',text=self.search.text())
        if not accepted or not query.strip():
            return
        model = self.model_name('此次查询文字')
        if not model:
            return
        instruction = '把查询转换为 JSON 对象。keywords 是空格分隔的核心关键词字符串，kind 是文档、图片、视频、音频、压缩包或空字符串，days 是 0、7、30 或 365，starred 是布尔值。不要把类型、时间、星标要求放到关键词中。'

        def apply(result):
            kind = self.kind.findText(str(result.get('kind','')))
            days = result.get('days')
            self.apply_filter(dict(view=int(result.get('starred') is True),tags=[],query=str(result.get('keywords',''))[:300],
                                   options=[max(0,kind),{7:1,30:2,365:3}.get(days,0) if isinstance(days,int) else 0,0,0],
                                   fulltext=self.fulltext))

        self.run_tool('解析查询',lambda stop: local_model(model,instruction,query,stop),apply)

    def publish(self):
        folder = Ui.QFileDialog.getExistingDirectory(self,'选择已挂载的共享目录', self.library.option('share',''))
        if not folder or not self.confirm('发布本库标签、相对路径、星标及备注到所选目录？快照未加密，会替换本机上一次发布的版本。'):
            return
        self.save_note()
        root = self.library.root
        device = self.library.option('device') or uuid.uuid4().hex
        self.library.configure('device',device)
        self.library.configure('share',folder)
        self.run_tool('发布快照',lambda stop:publish(root,folder,device,stop))

    def tag_token(self):
        position = self.search.cursorPosition()
        before = self.search.text().encode('utf-16-le')[:position*2].decode('utf-16-le')
        return re.search(r'(?<!\S)-?tag:#?(\S*)$',before,re.I)

    def suggest_tags(self):
        match = self.tag_token()
        if not match:
            self.tag_completion.popup().hide()
            return
        self.tag_completion.setCompletionPrefix(match.group(1))
        self.tag_completion.complete()

    def complete_tag(self, path):
        match = self.tag_token()
        if match:
            text = self.search.text()
            end = re.search(r'\s|$',text[match.end():]).start()+match.end()
            start = len(text[:match.start(1)].encode('utf-16-le'))//2
            length = len(text[match.start(1):end].encode('utf-16-le'))//2
            self.search.setSelection(start,length)
            self.search.insert(path)
            self.tag_completion.popup().hide()

    def save_filter(self):
        if not self.library or self.only_ids is not None or self.view==4:
            self.statusBar().showMessage('请先选择可保存的资料库视图',3000)
            return
        name, accepted = Ui.QInputDialog.getText(self, '保存当前筛选', '筛选名称')
        name = name.strip()
        if not accepted or not name:
            return
        saved = self.library.option('filters', {})
        if name in saved and not self.confirm('覆盖已有筛选「%s」？' % name):
            return
        saved[name] = dict(view=self.view, tags=sorted(self.filters), query=self.search.text(),
                           options=[combo.currentIndex() for combo in (self.kind,self.days,self.sort,self.logic)],
                           fulltext=self.fulltext,period=list(self.period) if self.period else None,
                           period_overlap=self.period_overlap,numeric=list(self.numeric) if self.numeric else None,
                           tag_expression=self.tag_expression,folder=self.active_folder)
        self.library.configure('filters', saved)
        self.smart_folders()
        self.cloud.changed()

    def apply_filter(self, state):
        self.period = state.get('period')
        self.period_overlap = state.get('period_overlap',False)
        numeric = state.get('numeric')
        self.numeric = tuple(numeric) if numeric else None
        self.tag_expression = state.get('tag_expression')
        self.time_button.setText('时间标签 ✓' if self.period else '时间标签')
        self.time_button.setToolTip((' 至 '.join(self.period or ())) +
                                    (' · 含跨越标签' if self.period and self.period_overlap else ''))
        self.number_button.setText('数字标签 ✓' if self.numeric else '数字标签')
        self.number_button.setToolTip(' 至 '.join(map(str,self.numeric or ())))
        self.only_ids = None
        self.views.setCurrentRow(state['view'])
        self.active_folder = state.get('folder', '')
        self.filters = set(state['tags']) & self.tags.keys()
        self.search.setText(state['query'])
        for combo, number in zip((self.kind,self.days,self.sort,self.logic),state['options']):
            combo.blockSignals(True)
            combo.setCurrentIndex(number)
            combo.blockSignals(False)
        if self.kind_list.count() > self.kind.currentIndex():
            self.kind_list.blockSignals(True)
            self.kind_list.setCurrentRow(self.kind.currentIndex())
            self.kind_list.blockSignals(False)
        if self.days_list.count() > self.days.currentIndex():
            self.days_list.blockSignals(True)
            self.days_list.setCurrentRow(self.days.currentIndex())
            self.days_list.blockSignals(False)
        self.show_tags()
        self.show_folders()
        self.show_time_tree()
        self.set_fulltext(state['fulltext'])

    def remove_filter(self):
        saved = self.library.option('filters', {})
        name, accepted = Ui.QInputDialog.getItem(self, '删除筛选', '筛选名称', sorted(saved), 0, False)
        if accepted:
            del saved[name]
            self.library.configure('filters', saved)
            self.smart_folders()
            self.cloud.changed()

    def menu(self):
        menu = Ui.QMenu(self)
        menu.addAction('打开其他资料库…', self.choose)
        dark = menu.addAction('深色模式')
        dark.setCheckable(True)
        dark.setChecked(bool(Ui.QApplication.instance().property('dark')))
        dark.toggled.connect(self.theme)
        if self.library:
            self.library_actions(menu)
        menu.addSeparator()
        menu.addAction('帮助与使用教程…', self.help)
        menu.addAction('关于签屿…', self.about)
        menu.exec_(self.more.mapToGlobal(Core.QPoint(0,self.more.height())))
        menu.deleteLater()

    def library_actions(self, menu):
        watch = menu.addAction('监听目录变化')
        watch.setCheckable(True)
        watch.setChecked(self.library.option('watch',False))
        watch.toggled.connect(self.monitor)
        grid = menu.addAction('缩略图视图')
        grid.setCheckable(True)
        grid.setChecked(self.listing.viewMode() == Ui.QListView.IconMode)
        grid.toggled.connect(self.set_view_mode)
        idle = not self.worker and not self.tool_job.current
        menu.addAction(icon('refresh-cw'),'刷新子目录…', self.refresh_folder).setEnabled(idle)
        menu.addAction('后台任务与状态…', self.task_center)
        self.recommend_actions(menu)
        menu.addAction('文件名规则…',self.manage_rules).setEnabled(idle and bool(self.tags))
        menu.addAction('预览 Codex 目录计划…', self.import_plan).setEnabled(idle)
        body = menu.addMenu('正文检索')
        menu.addAction('撤销上次贴标',self.undo_tags).setEnabled(idle and bool(
            self.library.db.execute('SELECT 1 FROM undo_links LIMIT 1').fetchone()))
        include = body.addAction('搜索包含正文')
        include.setCheckable(True)
        include.setChecked(self.fulltext)
        include.toggled.connect(self.set_fulltext)
        body.addAction('建立或更新索引…', self.index_text).setEnabled(idle)
        body.addAction('批量图片识字…',self.batch_ocr).setEnabled(idle and self.view != 3 and bool(self.model.rows))
        body.addAction('清空正文索引…', self.clear_text).setEnabled(idle)
        menu.addAction('查找重复文件', self.find_duplicates).setEnabled(idle)
        menu.addAction('本机 AI 自然语言搜索…', self.natural_search).setEnabled(idle)
        menu.addAction('AI 快速开始…', self.ai_quick_start)
        menu.addAction('模型与 MCP 设置…', self.ai_settings).setEnabled(idle)
        menu.addAction('调用 MCP 工具…', self.mcp_tools).setEnabled(idle)
        if self.tool_job.current:
            menu.addAction('停止后台任务', self.stop_tool)
        saved = menu.addMenu('常用筛选')
        saved.addAction('保存当前筛选…', self.save_filter).setEnabled(self.only_ids is None and self.view!=4)
        states = self.library.option('filters', {})
        if states:
            saved.addAction('删除筛选…', self.remove_filter)
            saved.addSeparator()
            for name, state in sorted(states.items()):
                saved.addAction(name.replace('&','&&'), lambda checked=False, value=state: self.apply_filter(value))
        menu.addSeparator()
        menu.addAction('导入 TagLyst 文件名标签…', self.import_tags).setEnabled(idle)
        menu.addSeparator()
        menu.addAction('导出当前结果为 CSV…', lambda: self.output(True)).setEnabled(idle)
        menu.addAction('打开本机索引目录', lambda: Gui.QDesktopServices.openUrl(
            Core.QUrl.fromLocalFile(str(self.library.database.parent))))
        menu.addAction('备份全库标签和备注…', lambda: self.output(False)).setEnabled(idle)
        menu.addAction('合并 JSON 备份…', self.restore).setEnabled(idle)
        menu.addAction('加密备份…',lambda:self.protected_backup(False)).setEnabled(idle)
        menu.addAction('合并加密备份…',lambda:self.protected_backup(True)).setEnabled(idle)
        history = menu.addMenu('本机恢复点')
        history.addAction('立即备份',self.backup_local).setEnabled(idle)
        for path in recovery_files(self.library):
            title = datetime.fromtimestamp(path.stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S')
            history.addAction(title,lambda checked=False,item=path:self.recover_local(item)).setEnabled(idle)
        self.cloud.menu(menu,idle)
        exchange = menu.addMenu('跨设备共享')
        exchange.addAction('发布到共享目录…',self.publish).setEnabled(idle)
        exchange.addAction('合并其他设备快照…',lambda:self.restore(shared=True)).setEnabled(idle)
        if os.name == 'nt' and getattr(sys,'frozen',False):
            system = menu.addMenu('资源管理器文件夹右键菜单')
            system.addAction('添加签屿入口',lambda:windows_menu(True))
            system.addAction('移除签屿入口',lambda:windows_menu(False))

    def protected_backup(self, restore):
        title = '合并加密备份' if restore else '加密备份'
        choose = Ui.QFileDialog.getOpenFileName if restore else Ui.QFileDialog.getSaveFileName
        filename = choose(self,title,'' if restore else '签屿.qyb','*.qyb')[0]
        if not filename:
            return
        password,ok = Ui.QInputDialog.getText(self,title,'备份密码',Ui.QLineEdit.Password)
        if not ok or not password:
            return
        if restore:
            if self.confirm('合并标签、星标和备注？修改将随下次同步发送。'):
                self.metadata(title,lambda lib:lib.restore(filename,password))
            return
        if len(password)<10:
            Ui.QMessageBox.warning(self,title,'密码至少需要 10 个字符')
            return
        repeat,ok = Ui.QInputDialog.getText(self,title,'确认密码（遗失无法找回）',Ui.QLineEdit.Password)
        if not ok:
            return
        if password!=repeat:
            Ui.QMessageBox.warning(self,title,'两次密码不一致')
            return
        self.save_note()
        root = self.library.root
        def write(stop):
            library = Library(root)
            try:
                library.backup(filename if filename.lower().endswith('.qyb') else filename+'.qyb',password)
                return '加密备份已保存'
            finally:
                library.db.close()
        self.run_tool(title,write)

    def output(self, as_csv):
        self.save_note()
        suffix = '.csv' if as_csv else '.json'
        filename = Ui.QFileDialog.getSaveFileName(self, '导出到新文件', '签屿' + suffix, '*' + suffix)[0]
        if filename:
            if not filename.lower().endswith(suffix):
                filename += suffix
            root, rows, tags = self.library.root, self.model.rows, self.model.tags

            def write(stop):
                if as_csv:
                    export_csv(filename, rows, tags)
                else:
                    library = Library(root)
                    try:
                        library.backup(filename)
                    finally:
                        library.db.close()
                return '已保存至 ' + filename

            self.run_tool('导出', write)

    def metadata(self, title, change, cloud=False, keep_undo=False):
        if self.worker or self.tool_job.current or self.updating:
            self.statusBar().showMessage('请等待当前任务完成', 3500)
            return
        self.save_note()
        self.query_job.cancel()
        self.debounce.stop()
        self.updating = True
        self.centralWidget().setEnabled(False)
        self.statusBar().showMessage(title + '…')
        root = self.library.root

        def work(stop):
            library = Library(root)
            try:
                counts = change(library)
                if not keep_undo and title not in ('批量贴标','批量星标'):
                    with library.db:
                        library.db.execute('DELETE FROM undo_links')
                return counts, library.files()
            finally:
                library.db.close()

        def finished(result, error):
            self.updating = False
            self.centralWidget().setEnabled(True)
            if error:
                self.statusBar().showMessage(title + '失败：' + error, 9000)
                if cloud:
                    self.cloud.finished(None,error)
                return
            counts, rows = result
            self.restore_selection = {row['id'] for row in self.selected()}
            self.model.reset([], {})
            self.note_row = None
            self.accept_rows(rows)
            self.backup_timer.start()
            if not cloud:
                self.cloud.changed()
            if isinstance(counts,str):
                self.statusBar().showMessage(counts,9000)
            elif counts is not None:
                self.statusBar().showMessage('匹配 %d 个文件，跳过 %d 个未匹配路径' % counts, 7000)
            else:
                self.statusBar().showMessage(title + '完成', 3500)

        self.tool_job.submit(work,finished)

    def import_tags(self):
        if self.confirm('读取本库 TagLyst 配置和文件名标签（默认 #），合并标签与星标？\n普通文件名中的分隔符也可能被识别。不会改名或写回原库。'):
            self.metadata('导入标签',lambda library:library.import_taglyst())

    def restore(self, shared=False):
        directory = self.library.option('share','') if shared else ''
        filename = Ui.QFileDialog.getOpenFileName(self,'选择签屿备份',directory,'JSON (*.json)')[0]
        if filename and self.confirm('按相对路径合并到当前库？已有的备注和同名标签定义将保留。'):
            self.metadata('合并备份',lambda library:library.restore(filename))

    def closeEvent(self, event):
        self.save_note()
        if not self.closing and self.backup_timer.isActive() and not self.worker:
            self.backup_local()
        self.closing = True
        self.backup_timer.stop()
        self.cloud.reset()
        self.setEnabled(False)
        self.listing.stop_images()
        for timer in (self.watch_timer,self.preview_timer,self.debounce,self.note_timer,self.suggest_timer):
            timer.stop()
        for channel in (self.query_job,self.preview_job,self.tool_job,self.discovery,self.suggestions,self.updates):
            channel.cancel()
        if self.pdf:
            self.pdf.kill()
        if self.worker:
            self.worker.requestInterruption()
            event.ignore()
            return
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
    quick = sys.argv[1:] == ['--search']
    endpoint = 'qianyu-' + uuid.uuid5(uuid.NAMESPACE_URL,str(Path.home())).hex
    server = QtNetwork.QLocalServer(app)
    server.setSocketOptions(QtNetwork.QLocalServer.UserAccessOption)
    if quick:
        client = QtNetwork.QLocalSocket()
        client.connectToServer(endpoint)
        if client.waitForConnected(400):
            client.disconnectFromServer()
            return 0
        if client.error() == QtNetwork.QLocalSocket.ConnectionRefusedError:
            server.removeServer(endpoint)
    folder = Path(sys.argv[1]) if len(sys.argv) == 2 else None
    window = Window(folder if not quick and folder and folder.is_dir() else None)
    def activate():
        while server.hasPendingConnections():
            server.nextPendingConnection().deleteLater()
        window.quick_search()
    server.newConnection.connect(activate)
    server.listen(endpoint)
    window.show()
    if sys.argv[1:] == ['--package-test']:
        import tempfile
        app.processEvents()
        assert window.isVisible() and not window.windowIcon().isNull()
        tutorial = HelpDialog(window)
        tutorial.search.setText('Nextcloud')
        assert tutorial.topics.count() and 'Nextcloud' in tutorial.browser.toPlainText()
        tutorial.close()
        with tempfile.TemporaryDirectory() as temp:
            library = Library(Path(temp))
            try:
                backup = Path(temp) / 'check.qyb'
                library.backup(backup, 'package-test')
                library.restore(backup, 'package-test')
            finally:
                library.db.close()
        window.close()
        return 0
    if quick:
        window.quick_search()
    result = app.exec_()
    Core.QThreadPool.globalInstance().waitForDone()
    return result


if __name__ == '__main__':
    sys.exit(main())
