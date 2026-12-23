from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from datetime import datetime

from PyQt5 import QtCore as Core, QtGui as Gui, QtWidgets as Ui
from PyQt5.QtCore import Qt
from PyQt5.QtSvg import QSvgRenderer

from library import COLORS, tag_path
from documents import available_path, extract
from jobs import Channel

BASE = Path(__file__).resolve().parent
ACCENT = '#007d70'
MUTED = '#65758a'
INK = '#223347'
STYLE = '''
QWidget { color:#233449; font-size:14px; }
QMainWindow, QDialog, #middle, #detail, QScrollArea, QAbstractItemView {background:white;}
#rail, #rail QListWidget, #rail QTreeWidget { background:#f4f7fa; }
QTreeWidget {border:none;outline:none;}
QTreeWidget::item {height:31px;}
QTreeWidget::item:selected {background:#d9efeb;color:#006c60;}
#rail { border-right:1px solid #e4eaf0; }
#detail { border-left:1px solid #e4eaf0; }
QLineEdit, QPlainTextEdit, QComboBox { padding:6px 9px; background:white;
    border:1px solid #dce3e9; border-radius:6px; selection-background-color:#138775; }
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus { border-color:#32a997; }
QComboBox::drop-down { border:none; width:23px; }
QComboBox::down-arrow {image:url(@arrow); width:13px; height:13px;}
QComboBox { padding-right:22px; min-height:20px; }
QPushButton { background:white; padding:6px 12px; border-radius:6px; border:1px solid #dce3e9; min-height:20px; }
QPushButton:hover, QPushButton:checked { background:#e5f3f0; border-color:#b3ded6; }
QPushButton#main { background:#007d70; color:white; border:1px solid #007d70; }
QPushButton#main:hover {background:#006c60;}
QPushButton#flat { padding:5px; background:transparent; border:none; }
QPushButton#flat:hover { background:#e4ecef; }
QPushButton:disabled, QPushButton#main:disabled { color:#8e9ba9; background:#eef1f4; border-color:#eef1f4; }
QListView, QScrollArea {border:none;outline:none;}
QListWidget::item {padding:7px 6px; border-radius:5px;}
QListWidget::item:hover {background:#eaf0f5;}
QListWidget::item:selected {background:#d9efeb;color:#006c60;}
QMenu {background:white; padding:5px;border:1px solid #dce3e9;}
QMenu::item {padding:7px 26px 7px 14px;}
QMenu::item:selected {background:#e4f4f1;}
QMenu::separator {height:1px;background:#e1e7ed;margin:5px;}
QScrollBar:vertical { background:transparent; width:8px; }
QScrollBar::handle:vertical {background:#ccd7de; border-radius:4px; min-height:24px;}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
QToolTip {background:#273c4c;color:white;border:none;padding:4px;}
'''.replace('@arrow', '"' + (BASE / 'icons/chevron-down.svg').as_posix() + '"')


@lru_cache(maxsize=128)
def icon(name, color=MUTED, filled=False):
    raw = (BASE / 'icons' / (name + '.svg')).read_text(encoding='utf8').replace('currentColor', color)
    if filled:
        raw = raw.replace('fill="none"', 'fill="%s"' % color)
    surface = Gui.QPixmap(64, 64)
    surface.fill(Qt.transparent)
    painter = Gui.QPainter(surface)
    QSvgRenderer(raw.encode()).render(painter)
    painter.end()
    return Gui.QIcon(surface)


def label(text, size=14, color=INK, bold=False):
    widget = Ui.QLabel()
    widget.setTextFormat(Qt.PlainText)
    widget.setText(text)
    widget.setStyleSheet('color:%s;font-size:%dpx;font-weight:%s;' %
                          (color, size, 'bold' if bold else 'normal'))
    widget.setProperty('labelStyle',widget.styleSheet())
    return widget


def button(symbol, tip, action, text='', primary=False):
    widget = Ui.QPushButton(text)
    widget.setToolTip(tip)
    widget.setAccessibleName(tip)
    widget.setIcon(icon(symbol, 'white' if primary else MUTED))
    widget.setIconSize(Core.QSize(17, 17))
    widget.setObjectName('main' if primary else ('' if text else 'flat'))
    widget.setCursor(Qt.PointingHandCursor)
    widget.clicked.connect(lambda: action())
    if not text:
        widget.setFixedSize(32, 32)
    return widget


def line(*widgets):
    layout = Ui.QHBoxLayout()
    layout.setSpacing(7)
    for widget in widgets:
        if widget is None:
            layout.addStretch()
        else:
            layout.addWidget(widget)
    return layout


def file_symbol(row):
    ext = Path(row['name']).suffix.lower()
    if ext == '.pdf':
        return 'file-text', '#d34f4f'
    if ext in ('.xls','.xlsx','.csv','.ods','.et'):
        return 'file-spreadsheet', '#198661'
    return {'图片': ('image', '#8058bd'), '文档': ('file-text', '#3874cd'),
            '视频': ('video', '#b74f8c'), '音频': ('music','#268490'),
            '压缩包': ('archive','#ae6919')}.get(row['kind'], ('file', MUTED))


def modified(row):
    return datetime.fromtimestamp(row['modified'] / 1e9).strftime('%Y-%m-%d')


def file_size(size):
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size < 1024 or unit == 'TB':
            return ('%d B' % size) if unit == 'B' else ('%.1f %s' % (size, unit))
        size /= 1024


class FileList(Ui.QListView):
    def __init__(self):
        super().__init__()
        self.thumbnails = OrderedDict()
        self.requested = {}
        self.loader = Channel(self)
        self.delay = Core.QTimer(self, singleShot=True, interval=110)
        self.delay.timeout.connect(self.load_images)
        self.verticalScrollBar().valueChanged.connect(self.stop_images)

    def stop_images(self):
        self.delay.stop()
        self.loader.cancel()
        self.requested.clear()

    def grid(self, enabled):
        self.stop_images()
        self.setViewMode(self.IconMode if enabled else self.ListMode)
        self.setMovement(self.Static)
        self.setResizeMode(self.Adjust)
        self.setDragEnabled(True)
        self.setGridSize(Core.QSize(154,142) if enabled else Core.QSize())
        if not enabled:
            self.thumbnails.clear()
        self.doItemsLayout()

    def thumbnail(self, row):
        key = row['path'], row['modified'], row['size']
        if key in self.thumbnails:
            self.thumbnails.move_to_end(key)
            return self.thumbnails[key]
        self.requested[key] = row
        if not self.delay.isActive():
            self.delay.start()

    def load_images(self):
        if not self.requested:
            return
        root = self.root
        batch, self.requested = dict(list(self.requested.items())[:96]), {}

        def load(stop):
            results = {}
            for key, row in batch.items():
                if stop():
                    break
                try:
                    results[key] = preview(available_path(root,row),row,128,90)
                except OSError:
                    results[key] = None
            return results

        def loaded(results, error):
            if error:
                return
            for key, image in results.items():
                self.thumbnails[key] = Gui.QPixmap.fromImage(image) if image else None
                if len(self.thumbnails) > 96:
                    self.thumbnails.popitem(last=False)
            self.viewport().update()

        self.loader.submit(load,loaded)

    def startDrag(self, actions):
        drag = Gui.QDrag(self)
        data = Core.QMimeData()
        data.setData('application/x-qianyu-files',b'local')
        drag.setMimeData(data)
        drag.setPixmap(icon('files', ACCENT).pixmap(30,30))
        drag.exec_(Qt.CopyAction)


class TagTree(Ui.QTreeWidget):
    dropped = Core.pyqtSignal(int, object)

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setIndentation(13)
        self.setUniformRowHeights(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(Ui.QAbstractItemView.DropOnly)
        self.nodes = {}
        self.groups = {}

    def fill(self, tags, counts, filters, needle, flat=False):
        collapsed = {path for path, item in self.groups.items() if not item.isExpanded()}
        scroll = self.verticalScrollBar().value()
        self.setUpdatesEnabled(False)
        self.clear()
        self.groups, self.nodes = {}, {}
        for key, tag in tags.items():
            full = tag_path(tag)
            if needle not in (full + ' ' + tag['aliases']).casefold():
                continue
            parent = self.invisibleRootItem()
            path = ()
            levels = [part.strip() for part in tag['category'].split('/') if part.strip()]
            for part in ([] if flat else levels or ['未分组']):
                path += (part.strip(),)
                if path not in self.groups:
                    group = Ui.QTreeWidgetItem(parent, [part.strip()])
                    group.setData(0,Qt.UserRole+1,'/'.join(path))
                    group.setFlags(Qt.ItemIsEnabled)
                    group.setForeground(0, Gui.QColor(MUTED))
                    group.setExpanded(bool(needle) or path not in collapsed)
                    self.groups[path] = group
                parent = self.groups[path]
            item = Ui.QTreeWidgetItem(parent)
            self.nodes[key] = item
            item.setIcon(0, icon('tag', COLORS[tag['color']]))
            item.setText(0, '%s    %d' % (full if flat else tag['name'],counts[key]))
            item.setToolTip(0, full + '\n' + tag['aliases'])
            item.setData(0, Qt.UserRole, key)
            item.setSelected(key in filters)
            for section, title in tag.get('shortcuts',[]):
                if (None,section) not in self.groups:
                    header = Ui.QTreeWidgetItem([section])
                    self.insertTopLevelItem(0,header)
                    header.setFlags(Qt.ItemIsEnabled)
                    header.setExpanded((None,section) not in collapsed)
                    self.groups[None,section] = header
                shortcut = Ui.QTreeWidgetItem(self.groups[None,section],[title])
                shortcut.setData(0,Qt.UserRole,key)
                shortcut.setIcon(0,icon('tag',COLORS[tag['color']]))
                shortcut.setSelected(key in filters)
        self.setUpdatesEnabled(True)
        self.verticalScrollBar().setValue(scroll)

    def dragEnterEvent(self, event):
        if isinstance(event.source(), FileList) or event.mimeData().hasUrls():
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dragMoveEvent(self, event):
        item = self.itemAt(event.pos())
        if item and item.data(0,Qt.UserRole):
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        item = self.itemAt(event.pos())
        if item and item.data(0,Qt.UserRole):
            paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
            if paths or isinstance(event.source(), FileList):
                event.setDropAction(Qt.CopyAction)
                event.accept()
                self.dropped.emit(item.data(0,Qt.UserRole), paths)


class Files(Core.QAbstractListModel):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.tags = {}
        self.groups = {}

    def reset(self, rows, tags):
        self.beginResetModel()
        self.rows, self.tags = rows, tags
        self.endResetModel()

    def rowCount(self, parent=Core.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def flags(self, index):
        return super().flags(index) | Qt.ItemIsDragEnabled

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid():
            row = self.rows[index.row()]
            if role == Qt.DisplayRole:
                return row['name']
            if role == Qt.ToolTipRole:
                return row['path'] + '\n' + ' · '.join(self.tags[key]['name'] for key in row['tags'])
        return None


class FilePainter(Ui.QStyledItemDelegate):
    def sizeHint(self, option, index):
        if self.parent().viewMode() == Ui.QListView.IconMode:
            return Core.QSize(150,138)
        return Core.QSize(100, 66)

    def paint(self, painter, option, index):
        painter.save()
        area = option.rect
        width = area.width()
        painter.translate(area.topLeft())
        painter.setRenderHint(Gui.QPainter.Antialiasing)
        model = index.model()
        row = model.rows[index.row()]
        dark = Ui.QApplication.instance().property('dark')
        ink = '#eceff2' if dark else INK
        selected = Gui.QColor('#20544e' if dark else '#e7f5f2')
        hover = Gui.QColor('#303438' if dark else '#f7f9fb')
        if self.parent().viewMode() == Ui.QListView.IconMode:
            if option.state & Ui.QStyle.State_Selected:
                painter.fillRect(0,0,width,area.height(),selected)
            elif option.state & Ui.QStyle.State_MouseOver:
                painter.fillRect(0,0,width,area.height(),hover)
            image = self.parent().thumbnail(row) if row['kind']=='图片' and not row['missing'] else None
            if image:
                painter.drawPixmap((width-image.width())//2, (100-image.height())//2, image)
            else:
                icon(*file_symbol(row)).paint(painter,(width-40)//2,28,40,40)
            if row['starred']:
                icon('star','#df9418',True).paint(painter,width-21,5,16,16)
            painter.setPen(Gui.QColor(ink))
            title = painter.fontMetrics().elidedText(row['name'],Qt.ElideMiddle,width-8)
            painter.drawText(Core.QRect(4,101,width-8,24),Qt.AlignCenter,title)
            painter.restore()
            return
        if option.state & Ui.QStyle.State_Selected:
            painter.fillRect(0, 0, width, 66, selected)
            painter.fillRect(0, 0, 3, 66, Gui.QColor(ACCENT))
        elif option.state & Ui.QStyle.State_MouseOver:
            painter.fillRect(0, 0, width, 66, hover)
        painter.fillRect(13, 65, width - 24, 1, Gui.QColor('#39434a' if dark else '#ebeff3'))
        symbol, color = file_symbol(row)
        icon(symbol, color).paint(painter, 12, 20, 25, 25)
        font = Gui.QFont(option.font)

        def text(value, left, top, length, tint, size=12, alignment=Qt.AlignLeft):
            font.setPixelSize(size)
            painter.setFont(font)
            painter.setPen(Gui.QColor(tint).lighter(170) if dark and tint!=ink else Gui.QColor(tint))
            painter.drawText(Core.QRect(left, top, length, 22), alignment | Qt.AlignVCenter,
                             painter.fontMetrics().elidedText(value, Qt.ElideMiddle, length))

        edge = width - (134 if width > 525 else 44)
        start = int(edge * .63) if width > 420 else edge
        text(row['name'], 48, 11, start - 57, ink, 14)
        parent = str(Path(row['path']).parent)
        prefix = '第 %d 组 · ' % model.groups[row['id']] if model.groups else ''
        text(prefix + (parent if parent != '.' else '根目录') + '  ·  ' + file_size(row['size']),
             48, 33, start - 57, MUTED)
        keys = sorted(row['tags'])
        for position, key in enumerate(keys):
            available = edge - start
            if available < 52:
                if available >= 23:
                    text('+' + str(len(keys) - position), start, 22, available, MUTED)
                break
            tag = model.tags[key]
            length = min(available - (30 if position + 1 < len(keys) else 0),
                         painter.fontMetrics().boundingRect(tag['name']).width() + 19, 105)
            if length < 38 and position + 1 < len(keys):
                text('+' + str(len(keys) - position), start, 22, available, MUTED)
                break
            color = Gui.QColor(COLORS[tag['color']])
            color.setAlpha(23)
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(start, 21, length, 24, 5, 5)
            text(tag['name'], start + 5, 22, length - 10, COLORS[tag['color']], 12, Qt.AlignHCenter)
            start += length + 6
        if width > 525:
            text(modified(row), edge + 6, 22, 85, MUTED)
        icon('star', '#df9418' if row['starred'] else '#becad4', bool(row['starred'])).paint(
            painter, width - 30, 24, 17, 17)
        painter.restore()


def preview(path, row, width, height=176):
    if row['kind'] == '图片' and path.suffix.lower() in ('.jpg','.jpeg','.bmp','.png','.gif','.webp'):
        reader = Gui.QImageReader(str(path))
        size = reader.size()
        if size.isValid() and 0 < size.width() * size.height() <= 30000000:
            reader.setAutoTransform(True)
            reader.setScaledSize(size.scaled(width, height, Qt.KeepAspectRatio))
            image = reader.read()
            if not image.isNull():
                return image
    return None if row['kind'] == '图片' else extract(path, 8192) or None


class HelpDialog(Ui.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle('签屿使用教程')
        available = Ui.QApplication.primaryScreen().availableGeometry()
        self.resize(min(820, available.width()-32), min(560, available.height()-60))
        layout = Ui.QVBoxLayout(self)
        self.search = Ui.QLineEdit()
        self.search.setPlaceholderText('搜索教程，例如「同步」「模型」「时间标签」')
        self.search.addAction(icon('search'), Ui.QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.topics = Ui.QListWidget()
        self.topics.setFixedWidth(216)
        self.browser = Ui.QTextBrowser()
        self.browser.setOpenLinks(False)
        self.browser.setFrameShape(Ui.QFrame.NoFrame)
        self.browser.document().setDocumentMargin(12)
        self.browser.setStyleSheet('background:transparent;')
        layout.addLayout(line(self.topics, self.browser), 1)
        close = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Close)
        close.button(Ui.QDialogButtonBox.Close).setText('关闭')
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        try:
            text = (BASE / 'HELP.md').read_text(encoding='utf8')
        except (OSError, UnicodeError) as error:
            text = '# 暂时无法读取教程\n' + str(error)
        self.chapters = [chapter.strip() for chapter in text.split('\n## ') if chapter.strip()]
        self.topics.currentRowChanged.connect(self.show_topic)
        self.search.textChanged.connect(self.find_topics)
        self.search.returnPressed.connect(self.topics.setFocus)
        Ui.QShortcut(Gui.QKeySequence.Find, self, activated=self.search.setFocus)
        self.find_topics('')

    def find_topics(self, text):
        words = text.casefold().split()
        self.topics.clear()
        for chapter in self.chapters:
            if all(word in chapter.casefold() for word in words):
                item = Ui.QListWidgetItem(chapter.splitlines()[0].lstrip('# '))
                item.setData(Qt.UserRole, chapter)
                self.topics.addItem(item)
        if self.topics.count():
            self.topics.setCurrentRow(0)
        else:
            self.browser.setPlainText('没有找到相关章节')

    def show_topic(self, index):
        if index < 0:
            return
        chapter = self.topics.item(index).data(Qt.UserRole).lstrip('# ')
        if hasattr(self.browser, 'setMarkdown'):
            self.browser.setMarkdown('## ' + chapter)
        else:
            self.browser.setPlainText(chapter.replace('`', '').replace('**', ''))
        self.browser.moveCursor(Gui.QTextCursor.Start)
        if self.search.text().strip():
            self.browser.find(self.search.text().strip())


class TagEditor(Ui.QDialog):
    def __init__(self, parent, selected):
        super().__init__(parent)
        self.setWindowTitle('编辑标签' if selected else '新建标签')
        self.setMinimumWidth(360)
        form = Ui.QFormLayout(self)
        form.setContentsMargins(22, 22, 22, 22)
        form.setVerticalSpacing(14)
        self.name = Ui.QLineEdit(selected.get('name',''))
        self.name.setMaxLength(120)
        self.group = Ui.QComboBox()
        self.group.setEditable(True)
        self.group.lineEdit().setPlaceholderText('例如：工作/公文/年度')
        self.group.addItems(sorted({tag['category'] for tag in parent.tags.values()}))
        self.group.setEditText(selected.get('category',''))
        self.aliases = Ui.QLineEdit(selected.get('aliases',''))
        self.colors = Ui.QButtonGroup(self)
        palette = Ui.QHBoxLayout()
        for number, (key, color) in enumerate(COLORS.items()):
            chip = Ui.QPushButton()
            chip.setFixedSize(30, 30)
            chip.setCheckable(True)
            chip.setToolTip(['蓝','绿','橙','紫','红','灰','黑'][number])
            chip.setStyleSheet('QPushButton { background:%s; border:3px solid white; border-radius:15px; padding:0; }'
                               'QPushButton:checked {border:3px solid #a9c7d4;}' % color)
            self.colors.addButton(chip, number)
            chip.setChecked(selected.get('color','blue') == key)
            palette.addWidget(chip)
        form.addRow('名称', self.name)
        form.addRow('分组', self.group)
        form.addRow('别名', self.aliases)
        form.addRow('颜色', palette)
        form.addRow(line(None, button('x','取消',self.reject,'取消'), button('check','保存',self.accept,'保存',True)))
        self.name.returnPressed.connect(self.accept)

    def values(self):
        return (self.name.text(), self.group.currentText(), list(COLORS)[self.colors.checkedId()], self.aliases.text())
