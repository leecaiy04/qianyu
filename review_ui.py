"""Desktop batch review. Only the visible cells need Qt widgets."""
from PyQt5 import QtCore as Core, QtWidgets as Ui
from PyQt5.QtCore import Qt

from library import tag_path
from review import MAX_REMOTE_FILES
from widgets import BASE, button, icon, line


class ReviewOptions(Ui.QDialog):
    def __init__(self, parent, selection, results):
        super().__init__(parent)
        self.setWindowTitle('批量推荐标签')
        layout = Ui.QFormLayout(self)
        self.scope = Ui.QComboBox()
        self.scope.addItems(['选中文件 · %d' % selection, '当前筛选结果 · %d' % results])
        self.scope.model().item(0).setEnabled(bool(selection))
        self.scope.setCurrentIndex(0 if selection else 1)
        self.mode = Ui.QComboBox()
        self.mode.addItems(['离线 · 已有标签和文件名日期', '离线 · 仅已有标签',
                            '离线 · 仅文件名日期', 'New API · 仅选中文件'])
        self.text = Ui.QCheckBox('同时发送备注和已索引正文片段')
        self.text.hide()
        self.local_text = Ui.QCheckBox('本机匹配已索引正文和图片文字的前 8192 字')
        self.hint = Ui.QLabel()
        self.hint.setTextFormat(Qt.PlainText)
        self.hint.setWordWrap(True)
        layout.addRow('来源', self.mode)
        layout.addRow('范围', self.scope)
        layout.addRow(self.local_text)
        layout.addRow(self.text)
        layout.addRow(self.hint)
        controls = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Ok | Ui.QDialogButtonBox.Cancel)
        controls.button(Ui.QDialogButtonBox.Cancel).setText('取消')
        self.start = controls.button(Ui.QDialogButtonBox.Ok)
        self.start.setText('生成预览')
        self.start.setObjectName('main')
        controls.accepted.connect(self.accept)
        controls.rejected.connect(self.reject)
        layout.addRow(controls)

        def change(index):
            remote = index == 3
            self.text.setVisible(remote)
            self.local_text.setVisible(index < 2)
            self.scope.setEnabled(not remote)
            if remote:
                self.scope.setCurrentIndex(0)
            elif not selection:
                self.scope.setCurrentIndex(1)
            enabled = not remote or 0 < selection <= MAX_REMOTE_FILES
            self.start.setEnabled(enabled)
            self.hint.setText('请先选中 1 至 %d 个文件' % MAX_REMOTE_FILES if not enabled else '')
            self.hint.setVisible(not enabled)
        self.mode.currentIndexChanged.connect(change)
        change(0)
        self.resize(410, 140)


class RuleManager(Ui.QDialog):
    def __init__(self, parent, tags, rules, counts):
        super().__init__(parent)
        self.setWindowTitle('文件名规则')
        self.resize(590,420)
        layout = Ui.QVBoxLayout(self)
        self.search = Ui.QLineEdit()
        self.search.setPlaceholderText('筛选标签或关键词')
        self.search.addAction(icon('search'),Ui.QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.entries = Ui.QListView()
        self.entries.setEditTriggers(Ui.QAbstractItemView.NoEditTriggers)
        self.entries.setUniformItemSizes(True)
        self.entries.setStyleSheet('QListView::item {padding:7px 6px;border-radius:5px;}'
                                   'QListView::item:selected {background:#d9efeb;color:#006c60;}')
        self.entries.setTextElideMode(Qt.ElideMiddle)
        model = Core.QStringListModel(self.entries)
        self.entries.setModel(model)
        labels = []
        for key in sorted(tags,key=lambda k:(str(k) not in rules,not counts.get(k),tag_path(tags[k]))):
            words = rules.get(str(key),())
            state = '、'.join(words) if words else '未启用'
            title = '%s    ·    %s' % (tag_path(tags[key]),state)
            if counts.get(key):
                title += '    ·    本机贴标 %d 项' % counts[key]
            labels.append((key,title,title.casefold()))
        layout.addWidget(self.search)
        layout.addWidget(self.entries)
        close = Ui.QPushButton('关闭')
        close.clicked.connect(self.reject)
        self.disable = button('x','停用规则并保留已贴标签',lambda:self.done(2),'停用')
        self.history = button('tags','复核本机规则贴标',lambda:self.done(3),'查看贴标')
        self.edit = button('file-text','编辑文件名关键词',self.accept,'编辑规则',True)
        layout.addLayout(line(close,None,self.disable,self.history,self.edit))
        for control in self.findChildren(Ui.QPushButton):
            control.setAutoDefault(False)
        def update():
            key = self.selected_key()
            self.edit.setEnabled(key is not None)
            self.disable.setEnabled(str(key) in rules)
            self.history.setEnabled(bool(counts.get(key)))
        def narrow(text):
            words = text.casefold().split()
            self.visible = [(key,title) for key,title,search in labels if all(w in search for w in words)]
            model.setStringList([title for key,title in self.visible])
            self.entries.setCurrentIndex(model.index(0))
            update()
        self.entries.selectionModel().currentChanged.connect(update)
        self.entries.activated.connect(self.accept)
        self.search.textChanged.connect(narrow)
        narrow('')

    def selected_key(self):
        index = self.entries.currentIndex()
        return self.visible[index.row()][0] if index.isValid() and index.row() < len(self.visible) else None


class Changes(Core.QAbstractTableModel):
    countChanged = Core.pyqtSignal()

    def __init__(self, review, parent):
        super().__init__(parent)
        self.review = review
        self.labels = {name: tag_path(tag) for name, tag in review.definitions.items()}
        self.checked = set()
        self.visible = range(len(review.changes))
        self.only_checked = False

    def rowCount(self, parent=Core.QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def columnCount(self, parent=Core.QModelIndex()):
        return 4

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return ('文件相对路径', '标签', '定义', '依据')[section]

    def flags(self, index):
        flags = super().flags(index)
        return flags | Qt.ItemIsUserCheckable if index.column() == 0 else flags

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return
        number = self.visible[index.row()]
        if role == Qt.CheckStateRole and index.column() == 0:
            return Qt.Checked if number in self.checked else Qt.Unchecked
        if role not in (Qt.DisplayRole, Qt.ToolTipRole):
            return
        item = self.review.changes[number]
        tag = self.review.definitions[item.label]
        if role == Qt.ToolTipRole:
            return (item.path + '\n' + self.labels[item.label] + '\n' + item.reason).replace('<', '＜')
        return (item.path, self.labels[item.label], '已有' if 'id' in tag else '新建', item.reason)[index.column()]

    def setData(self, index, value, role=Qt.EditRole):
        if role != Qt.CheckStateRole or index.column() != 0 or not index.isValid():
            return False
        number = self.visible[index.row()]
        (self.checked.add if value == Qt.Checked else self.checked.discard)(number)
        if self.only_checked and number not in self.checked:
            self.beginRemoveRows(Core.QModelIndex(), index.row(), index.row())
            del self.visible[index.row()]
            self.endRemoveRows()
        else:
            self.dataChanged.emit(index, index, [role])
        self.countChanged.emit()
        return True

    def mark(self, checked):
        if not self.visible:
            return
        (self.checked.update if checked else self.checked.difference_update)(self.visible)
        if self.only_checked and not checked:
            self.beginResetModel()
            self.visible = []
            self.endResetModel()
        else:
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount()-1, 0), [Qt.CheckStateRole])
        self.countChanged.emit()

    def filter(self, text, kind, only_checked=False):
        words = text.casefold().split()
        self.beginResetModel()
        self.only_checked = only_checked
        self.visible = []
        for number, item in enumerate(self.review.changes):
            if only_checked and number not in self.checked:
                continue
            if kind and ('id' in self.review.definitions[item.label]) != (kind == 1):
                continue
            if words:
                match = '\n'.join((item.path, self.labels[item.label], item.reason)).casefold()
                if not all(word in match for word in words):
                    continue
            self.visible.append(number)
        self.endResetModel()
        self.countChanged.emit()


class ReviewDialog(Ui.QDialog):
    def __init__(self, parent, review):
        super().__init__(parent)
        self.setWindowTitle('移除本机规则贴标' if review.removing else
                            ('文件名规则预览' if review.rule else '贴标预览'))
        available = Ui.QApplication.primaryScreen().availableGeometry()
        self.resize(min(940, available.width()-32), min(570, available.height()-60))
        self.model = Changes(review, self)
        layout = Ui.QVBoxLayout(self)
        heading = Ui.QLabel(review.summary())
        heading.setTextFormat(Qt.PlainText)
        if review.rule:
            title = next(tag_path(tag) for tag in review.definitions.values() if tag.get('id') == review.rule.key)
            heading.setText('「%s」 · %d 个关键词\n%s' % (title,len(review.rule.words),review.summary()))
        heading.setWordWrap(True)
        heading.setStyleSheet('font-size:15px;font-weight:600;')
        layout.addWidget(heading)
        self.search = Ui.QLineEdit()
        self.search.addAction(icon('search'), Ui.QLineEdit.LeadingPosition)
        self.search.setPlaceholderText('筛选路径、标签或依据')
        self.search.setClearButtonEnabled(True)
        self.kind = Ui.QComboBox()
        self.kind.addItems(['所有定义', '已有标签', '新建标签'])
        if review.rule or review.removing:
            self.kind.hide()
        self.only_checked = Ui.QCheckBox('只看已勾选')
        self.select_all = button('check', '勾选当前可见项', lambda: self.model.mark(True), '勾选可见项')
        self.clear = button('x', '取消可见项的勾选', lambda: self.model.mark(False))
        layout.addLayout(line(self.search, self.kind, self.only_checked, self.select_all, self.clear))
        self.table = Ui.QTableView()
        self.table.setModel(self.model)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.setSelectionBehavior(Ui.QAbstractItemView.SelectRows)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.setColumnWidth(1, min(220, self.width() // 4))
        self.table.setColumnWidth(2, 62)
        self.table.setColumnWidth(3, min(185, self.width() // 5))
        self.table.horizontalHeader().setSectionResizeMode(0, Ui.QHeaderView.Stretch)
        self.table.setStyleSheet('''
            QTableView {background:transparent;border:none;selection-background-color:#216d66;selection-color:white;}
            QTableView::indicator {width:15px;height:15px;border:1px solid #81949e;border-radius:3px;background:white;}
            QTableView::indicator:checked {background:#85e2d4;border-color:#007d70;image:url("%s");}
            QHeaderView::section {padding:5px;border:none;border-bottom:1px solid #93abb4;background:%s;}
        ''' % ((BASE / 'icons/check.svg').as_posix(),
               '#303438' if Ui.QApplication.instance().property('dark') else '#f4f7fa'))
        layout.addWidget(self.table, 1)
        if review.warnings:
            issues = Ui.QPlainTextEdit()
            issues.setReadOnly(True)
            issues.setPlainText('\n'.join(review.warnings[:200]) + (
                '\n仅显示前 200 项' if len(review.warnings) > 200 else ''))
            issues.setMaximumHeight(100)
            layout.addWidget(issues)
        self.total = Ui.QLabel()
        cancel = Ui.QPushButton('取消')
        cancel.clicked.connect(self.reject)
        action = '移除勾选项' if review.removing else ('保存并贴标' if review.rule else '应用勾选项')
        self.apply = button('check', action, self.accept, action, True)
        bottom = line(self.total,None,cancel)
        if review.rule:
            self.save_only = button('file-text','只保存规则，保留当前文件的标签',lambda:self.done(2),'只保存规则')
            bottom.addWidget(self.save_only)
        bottom.addWidget(self.apply)
        layout.addLayout(bottom)
        for control in self.findChildren(Ui.QPushButton):
            control.setAutoDefault(False)
        self.model.countChanged.connect(self.update_total)
        self.timer = Core.QTimer(self, singleShot=True, interval=160)
        self.search.textChanged.connect(self.queue_filter)
        self.search.returnPressed.connect(self.filter)
        self.kind.currentIndexChanged.connect(self.filter)
        self.only_checked.toggled.connect(self.filter)
        self.timer.timeout.connect(self.filter)
        self.update_total()

    def queue_filter(self):
        self.timer.start()
        self.select_all.setEnabled(False)
        self.clear.setEnabled(False)
        self.apply.setEnabled(False)

    def filter(self):
        self.timer.stop()
        self.model.filter(self.search.text(), self.kind.currentIndex(), self.only_checked.isChecked())

    def update_total(self):
        size, checked = self.model.rowCount(), len(self.model.checked)
        self.total.setText('当前显示 %d 项    共勾选 %d 项' % (size, checked))
        self.select_all.setEnabled(bool(size) and not self.only_checked.isChecked())
        self.clear.setEnabled(bool(size))
        self.apply.setEnabled(bool(checked))
        if self.model.review.rule:
            self.save_only.setEnabled(not checked)
