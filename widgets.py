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
ACCENT = '#0d8a7a'
MUTED = '#64748b'
INK = '#1e293b'
STYLE = '''
QWidget { color:#1e293b; font-size:13px; }
QMainWindow, QDialog, #middle, QScrollArea, QAbstractItemView { background:#ffffff; }
#nav_rail { background:#171d24; border-right:1px solid #0f141a; }
#nav_rail QLabel { color:#e2e8f0; }
QPushButton#lib_tile { background:rgba(255,255,255,0.08); color:#e2e8f0; border:1px solid transparent;
    border-radius:9px; font-weight:700; font-size:13px; padding:0; }
QPushButton#lib_tile:hover { background:rgba(255,255,255,0.16); }
QPushButton#lib_tile[active="true"] { border:2px solid #2dd4bf; color:#ffffff; }
QPushButton#rail_btn { background:transparent; color:#94a3b8; border:none; border-radius:8px; padding:0; }
QPushButton#rail_btn:hover { background:rgba(255,255,255,0.12); color:#ffffff; }
#rail, #rail QListWidget, #rail QTreeWidget { background:#f6f8fa; }
#rail { border-right:1px solid #e2e8f0; }
#detail { background:#fafbfc; border-left:1px solid #e2e8f0; }
#detail QListWidget { background:transparent; }
#batch_bar { background:#f6f8fa; border-top:1px solid #e2e8f0; }
#seg_wrap { background:#eaf0f4; border:1px solid #dce4ec; border-radius:8px; }
QPushButton#seg { background:transparent; color:#64748b; border:none; border-radius:6px;
    padding:4px 8px; min-height:20px; font-size:12px; font-weight:500; }
QPushButton#seg:hover { color:#1e293b; background:rgba(255,255,255,0.55); }
QPushButton#seg:checked { background:#ffffff; color:#0d8a7a; font-weight:700; border:1px solid #d5e2e8; }
QPushButton#filter_chip { background:#e6f5f2; color:#0d8a7a; border:1px solid #b5ded7;
    border-radius:11px; padding:2px 9px; min-height:18px; font-size:12px; }
QPushButton#filter_chip:hover { background:#d4eee9; border-color:#8accc1; }
QFrame#info_card { background:#ffffff; border:1px solid #e2e8f0; border-radius:9px; }
QSplitter::handle { background:#e2e8f0; width:1px; height:1px; }
QSplitter::handle:hover { background:#0d8a7a; }
QTreeWidget { border:none; outline:none; }
QTreeWidget::item { height:30px; border-radius:6px; padding:0 4px; }
QTreeWidget::item:hover { background:#ebf1f5; }
QTreeWidget::item:selected { background:#dff3ef; color:#0a7063; font-weight:600; }
QLineEdit, QPlainTextEdit, QComboBox { padding:6px 10px; background:#ffffff;
    border:1px solid #d8e1ea; border-radius:7px; selection-background-color:#0d8a7a; }
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus { border-color:#1aa391; }
QComboBox::drop-down { border:none; width:22px; }
QComboBox::down-arrow { image:url(@arrow); width:13px; height:13px; }
QComboBox { padding-right:22px; min-height:20px; }
QPushButton { background:#ffffff; color:#334155; padding:6px 11px; border-radius:7px;
    border:1px solid #d8e1ea; min-height:20px; }
QPushButton:hover, QPushButton:checked { background:#e8f5f2; border-color:#a8dbd2; color:#0a7063; }
QPushButton#main { background:#0d8a7a; color:#ffffff; border:1px solid #0d8a7a; font-weight:600; }
QPushButton#main:hover { background:#0a7366; border-color:#0a7366; color:#ffffff; }
QPushButton#soft { background:#e8f5f2; color:#0d8a7a; border:1px solid #b8e0d8; font-weight:600; }
QPushButton#soft:hover { background:#d6eee9; }
QPushButton#flat { padding:5px; background:transparent; border:1px solid transparent; border-radius:7px; }
QPushButton#flat:hover { background:#e8eef3; border-color:#dbe4ec; }
QPushButton:disabled, QPushButton#main:disabled { color:#94a3b8; background:#f1f5f9; border-color:#e2e8f0; }
QListView, QScrollArea { border:none; outline:none; }
QListWidget::item { padding:6px 8px; border-radius:6px; }
QListWidget::item:hover { background:#ebf1f5; }
QListWidget::item:selected { background:#dff3ef; color:#0a7063; font-weight:600; }
QMenu { background:#ffffff; padding:6px; border:1px solid #d8e1ea; border-radius:8px; }
QMenu::item { padding:7px 26px 7px 14px; border-radius:5px; }
QMenu::item:selected { background:#e6f5f2; color:#0a7063; }
QMenu::separator { height:1px; background:#e5ebf1; margin:5px 6px; }
QScrollBar:vertical { background:transparent; width:8px; margin:2px 0; }
QScrollBar::handle:vertical { background:#cbd5e1; border-radius:4px; min-height:26px; }
QScrollBar::handle:vertical:hover { background:#94a3b8; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
QStatusBar { background:#f6f8fa; border-top:1px solid #e2e8f0; color:#64748b; font-size:12px; }
QToolTip { background:#1e293b; color:#f8fafc; border:none; padding:5px 8px; border-radius:5px; }
'''.replace('@arrow', '"' + (BASE / 'icons/chevron-down.svg').as_posix() + '"')

DARK_STYLE = '''
QWidget { color:#e6edf3; }
QMainWindow, QDialog, #middle, QScrollArea, QAbstractItemView, QMenu { background:#1f242c; }
#nav_rail { background:#11151a; border-right:1px solid #262c36; }
#rail, #rail QListWidget, #rail QTreeWidget, #batch_bar, QStatusBar { background:#181c22; }
#detail { background:#1a1f26; border-left:1px solid #2e3540; }
#rail { border-right:1px solid #2e3540; }
#batch_bar, QStatusBar { border-top:1px solid #2e3540; }
#seg_wrap { background:#232933; border:1px solid #323a46; }
QPushButton#seg { color:#8b97a6; }
QPushButton#seg:hover { color:#e6edf3; background:rgba(255,255,255,0.06); }
QPushButton#seg:checked { background:#2f3744; color:#5eead4; border:1px solid #3d4858; }
QPushButton#filter_chip { background:rgba(45,212,191,0.16); color:#5eead4; border:1px solid rgba(45,212,191,0.34); }
QPushButton#filter_chip:hover { background:rgba(45,212,191,0.24); }
QFrame#info_card { background:#252b34; border:1px solid #323a46; }
QSplitter::handle { background:#2e3540; }
QLineEdit, QComboBox, QPlainTextEdit, QPushButton { background:#262c35; color:#e6edf3; border-color:#3a4350; }
QPushButton#soft { background:rgba(45,212,191,0.15); color:#5eead4; border:1px solid rgba(45,212,191,0.32); }
QPushButton#soft:hover { background:rgba(45,212,191,0.24); }
QPushButton#flat:hover, QListWidget::item:hover, QTreeWidget::item:hover, QMenu::item:selected, QPushButton:hover {
    background:#2c3440; border-color:#3d4858; color:#e6edf3; }
QTreeWidget::item:selected, QListWidget::item:selected, QPushButton:checked {
    background:#194640; color:#7ef0dc; border-color:#266960; }
QPushButton:disabled, QPushButton#main:disabled { color:#64748b; background:#232830; border-color:#2d343e; }
QMenu { border-color:#3a4350; }
QMenu::separator { background:#323a46; }
QScrollBar::handle:vertical { background:#3d4756; }
QScrollBar::handle:vertical:hover { background:#536174; }
'''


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


def button(symbol, tip, action, text='', primary=False, soft=False):
    widget = Ui.QPushButton(text)
    widget.setToolTip(tip)
    widget.setAccessibleName(tip)
    widget.setIcon(icon(symbol, 'white' if primary else (ACCENT if soft else MUTED)))
    widget.setIconSize(Core.QSize(16, 16))
    widget.setObjectName('main' if primary else ('soft' if soft else ('' if text else 'flat')))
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
        self.setSpacing(6 if enabled else 0)
        self.setGridSize(Core.QSize(196, 206) if enabled else Core.QSize())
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
                    results[key] = preview(available_path(root,row),row,176,102)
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


class FolderTree(Ui.QTreeWidget):
    """TagLyst-style directory dimension tree with recursive file counts."""

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setIndentation(14)
        self.setUniformRowHeights(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.nodes = {}

    def fill(self, total, counts, active='', needle=''):
        collapsed = {path for path, item in self.nodes.items() if path and not item.isExpanded()}
        scroll = self.verticalScrollBar().value()
        needle = needle.casefold().strip()
        self.setUpdatesEnabled(False)
        self.clear()
        self.nodes = {}
        root_item = Ui.QTreeWidgetItem(self.invisibleRootItem(), ['全部目录    %d' % total])
        root_item.setIcon(0, icon('folder-tree', ACCENT if not active else MUTED))
        root_item.setData(0, Qt.UserRole, '')
        root_item.setSelected(not active)
        self.nodes[''] = root_item
        if counts.get('.'):
            if not needle or '根目录'.casefold() in needle or needle in '根目录':
                item = Ui.QTreeWidgetItem(self.invisibleRootItem(), ['根目录    %d' % counts['.']])
                item.setIcon(0, icon('folder', ACCENT if active == '.' else MUTED))
                item.setData(0, Qt.UserRole, '.')
                item.setSelected(active == '.')
                self.nodes['.'] = item
        folders = sorted((path for path in counts if path != '.'), key=lambda p: p.casefold())
        visible = set()
        if needle:
            for path in folders:
                if needle in path.casefold():
                    parts = path.split('/')
                    for depth in range(1, len(parts) + 1):
                        visible.add('/'.join(parts[:depth]))
        for path in folders:
            if needle and path not in visible:
                continue
            parent_path, _, name = path.rpartition('/')
            parent = self.nodes.get(parent_path, self.invisibleRootItem())
            item = Ui.QTreeWidgetItem(parent, ['%s    %d' % (name, counts[path])])
            item.setIcon(0, icon('folder', ACCENT if active == path else MUTED))
            item.setToolTip(0, path)
            item.setData(0, Qt.UserRole, path)
            item.setSelected(active == path)
            item.setExpanded(bool(needle) or path not in collapsed)
            self.nodes[path] = item
        self.setUpdatesEnabled(True)
        self.verticalScrollBar().setValue(scroll)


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
            return Core.QSize(186, 196)
        return Core.QSize(100, 68)

    def paint(self, painter, option, index):
        painter.save()
        area = option.rect
        width = area.width()
        height = area.height()
        painter.translate(area.topLeft())
        painter.setRenderHint(Gui.QPainter.Antialiasing)
        model = index.model()
        row = model.rows[index.row()]
        dark = bool(Ui.QApplication.instance().property('dark'))
        ink = '#e6edf3' if dark else INK
        muted = '#8b97a6' if dark else MUTED
        selected_bg = Gui.QColor('#194640' if dark else '#e6f5f2')
        hover_bg = Gui.QColor('#28303b' if dark else '#f4f7fa')
        is_selected = bool(option.state & Ui.QStyle.State_Selected)
        is_hover = bool(option.state & Ui.QStyle.State_MouseOver)
        symbol, color = file_symbol(row)
        font = Gui.QFont(option.font)

        def draw_text(value, left, top, length, tint, size=12, alignment=Qt.AlignLeft, bold=False):
            if length <= 4:
                return
            font.setPixelSize(size)
            font.setBold(bold)
            painter.setFont(font)
            col = Gui.QColor(tint)
            if dark and tint not in (ink, muted):
                col = col.lighter(155)
            painter.setPen(col)
            painter.drawText(Core.QRect(int(left), int(top), int(length), 22), alignment | Qt.AlignVCenter,
                             painter.fontMetrics().elidedText(value, Qt.ElideMiddle, int(length)))

        def draw_pill(tag, left, top, max_width, pill_height=22, font_size=11):
            font.setPixelSize(font_size)
            font.setBold(False)
            painter.setFont(font)
            text_w = painter.fontMetrics().boundingRect(tag['name']).width()
            pill_w = min(max_width, text_w + 16, 108)
            base = Gui.QColor(COLORS[tag['color']])
            fill = Gui.QColor(base)
            fill.setAlpha(44 if dark else 24)
            border = Gui.QColor(base)
            border.setAlpha(90 if dark else 58)
            painter.setPen(Gui.QPen(border, 1))
            painter.setBrush(fill)
            painter.drawRoundedRect(Core.QRectF(left + 0.5, top + 0.5, pill_w - 1, pill_height - 1), 5, 5)
            draw_text(tag['name'], left + 6, top, pill_w - 12, COLORS[tag['color']], font_size, Qt.AlignHCenter)
            return pill_w

        if self.parent().viewMode() == Ui.QListView.IconMode:
            card = Core.QRectF(4.5, 4.5, width - 9, height - 9)
            card_bg = Gui.QColor('#252b34' if dark else '#ffffff')
            border_color = Gui.QColor('#2dd4bf' if dark else ACCENT) if is_selected else (
                Gui.QColor('#465668' if dark else '#b2dad3') if is_hover else
                Gui.QColor('#303742' if dark else '#e2e8f0'))
            painter.setPen(Gui.QPen(border_color, 1.5 if is_selected else 1))
            painter.setBrush(selected_bg if is_selected else card_bg)
            painter.drawRoundedRect(card, 9, 9)

            cover_h = 104
            cover = Core.QRectF(card.left() + 1, card.top() + 1, card.width() - 2, cover_h)
            clip_path = Gui.QPainterPath()
            clip_path.addRoundedRect(card.adjusted(1, 1, -1, -1), 8, 8)
            painter.save()
            painter.setClipPath(clip_path)
            tint = Gui.QColor(color)
            tint.setAlpha(42 if dark else 24)
            painter.fillRect(cover, tint)
            image = self.parent().thumbnail(row) if row['kind'] == '图片' and not row['missing'] else None
            if image:
                painter.drawPixmap(int(cover.center().x() - image.width() / 2),
                                   int(cover.center().y() - image.height() / 2), image)
            else:
                icon(symbol, color).paint(painter, int(cover.center().x() - 18), int(cover.top() + 20), 36, 36)
                ext = (Path(row['name']).suffix.lstrip('.') or row['kind']).upper()[:6]
                draw_text(ext, cover.left() + 8, cover.top() + 62, cover.width() - 16,
                          color, 11, Qt.AlignHCenter, bold=True)
            painter.restore()

            if row['starred'] or is_hover:
                icon('star', '#e59a1a' if row['starred'] else '#94a3b8', bool(row['starred'])).paint(
                    painter, int(card.right() - 24), int(card.top() + 8), 16, 16)

            draw_text(row['name'], card.left() + 10, card.top() + cover_h + 7, card.width() - 20, ink, 13, bold=True)

            keys = sorted(row['tags'])
            tx = card.left() + 10
            ty = card.top() + cover_h + 33
            right_limit = card.right() - 10
            if not keys:
                draw_text('未贴标签', tx, ty, right_limit - tx, muted, 11)
            else:
                for pos, key in enumerate(keys):
                    avail = right_limit - tx
                    if avail < 42:
                        if avail >= 22:
                            draw_text('+%d' % (len(keys) - pos), tx, ty, avail, muted, 11)
                        break
                    reserve = 28 if pos + 1 < len(keys) else 0
                    if avail - reserve < 36 and pos + 1 < len(keys):
                        draw_text('+%d' % (len(keys) - pos), tx, ty, avail, muted, 11)
                        break
                    used = draw_pill(model.tags[key], tx, ty, avail - reserve, 20, 11)
                    tx += used + 5

            foot_y = card.bottom() - 24
            draw_text(modified(row), card.left() + 10, foot_y, 76, muted, 11)
            draw_text(file_size(row['size']), card.right() - 78, foot_y, 68, muted, 11, Qt.AlignRight)
            painter.restore()
            return

        if is_selected:
            painter.setPen(Qt.NoPen)
            painter.setBrush(selected_bg)
            painter.drawRoundedRect(Core.QRectF(6, 3, width - 12, 62), 7, 7)
            painter.setBrush(Gui.QColor('#2dd4bf' if dark else ACCENT))
            painter.drawRoundedRect(Core.QRectF(6, 12, 3.5, 44), 2, 2)
        elif is_hover:
            painter.setPen(Qt.NoPen)
            painter.setBrush(hover_bg)
            painter.drawRoundedRect(Core.QRectF(6, 3, width - 12, 62), 7, 7)
        painter.fillRect(16, 67, width - 32, 1, Gui.QColor('#2a313c' if dark else '#edf2f7'))

        tile_bg = Gui.QColor(color)
        tile_bg.setAlpha(44 if dark else 24)
        painter.setPen(Qt.NoPen)
        painter.setBrush(tile_bg)
        painter.drawRoundedRect(Core.QRectF(14, 16, 36, 36), 8, 8)
        icon(symbol, color).paint(painter, 22, 24, 20, 20)

        edge = width - (136 if width > 530 else 44)
        start = int(edge * .60) if width > 420 else edge
        draw_text(row['name'], 60, 11, start - 68, ink, 14, bold=is_selected)
        parent = str(Path(row['path']).parent)
        prefix = '第 %d 组 · ' % model.groups[row['id']] if model.groups else ''
        draw_text(prefix + (parent if parent != '.' else '根目录') + '  ·  ' + file_size(row['size']),
                  60, 35, start - 68, muted, 12)
        keys = sorted(row['tags'])
        for position, key in enumerate(keys):
            available = edge - start
            if available < 52:
                if available >= 24:
                    draw_text('+' + str(len(keys) - position), start, 22, available, muted, 12)
                break
            reserve = 30 if position + 1 < len(keys) else 0
            if available - reserve < 38 and position + 1 < len(keys):
                draw_text('+' + str(len(keys) - position), start, 22, available, muted, 12)
                break
            used = draw_pill(model.tags[key], start, 22, available - reserve, 23, 12)
            start += used + 6
        if width > 530:
            draw_text(modified(row), edge + 6, 23, 86, muted, 12)
        icon('star', '#e59a1a' if row['starred'] else ('#4e5a68' if dark else '#cbd5e1'),
             bool(row['starred'])).paint(painter, width - 30, 25, 17, 17)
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
