"""Desktop batch review. Only the visible cells need Qt widgets."""
from pathlib import Path

from PyQt5 import QtCore as Core, QtGui as Gui, QtWidgets as Ui
from PyQt5.QtCore import Qt

from library import tag_path
from review import DEFAULT_BATCH_SIZE, MAX_BATCH_SIZE, MAX_CONCURRENCY
from widgets import BASE, MUTED, button, icon, line


class TagPicker(Ui.QTreeWidget):
    """Hierarchical, tri-state tag chooser shared by batch actions."""

    changed = Core.pyqtSignal()

    def __init__(self, tags, states, counts, total, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setUniformRowHeights(True)
        self.setIndentation(17)
        self.setMinimumHeight(260)
        self.tag_items = {}
        self.group_items = {}
        self._changing = False
        self._build(tags, states, counts, total)
        self.itemChanged.connect(self._item_changed)
        self._sync_groups()
        self.expandToDepth(0)

    def _build(self, tags, states, counts, total):
        root = self.invisibleRootItem()
        for key, tag in sorted(tags.items(), key=lambda pair: pair[1]['name'].casefold()):
            parent = root
            path = ()
            for part in (piece.strip() for piece in tag.get('category','').split('/') if piece.strip()):
                path += (part,)
                if path not in self.group_items:
                    group = Ui.QTreeWidgetItem(parent, [part])
                    group.setData(0, Qt.UserRole, None)
                    group.setFlags(group.flags() | Qt.ItemIsUserCheckable)
                    group.setCheckState(0, Qt.Unchecked)
                    group.setForeground(0, Gui.QColor(MUTED))
                    self.group_items[path] = group
                parent = self.group_items[path]
            item = Ui.QTreeWidgetItem(parent)
            item.setData(0, Qt.UserRole, key)
            item.setText(0, '%s    ·    %d / %d' % (tag['name'], counts.get(key, 0), total))
            item.setToolTip(0, tag_path(tag) + ('\n别名：' + tag['aliases'] if tag.get('aliases') else ''))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(0, states.get(key, Qt.Unchecked))
            self.tag_items[key] = item

    def _descendant_tags(self, item):
        result = []
        for index in range(item.childCount()):
            child = item.child(index)
            key = child.data(0, Qt.UserRole)
            result.extend([key] if key is not None else self._descendant_tags(child))
        return result

    def _item_changed(self, item, column):
        if self._changing:
            return
        key = item.data(0, Qt.UserRole)
        if key is None:
            state = item.checkState(0)
            if state in (Qt.Checked, Qt.Unchecked):
                self._changing = True
                for child_key in self._descendant_tags(item):
                    if not self.tag_items[child_key].isHidden():
                        self.tag_items[child_key].setCheckState(0, state)
                self._changing = False
        self._sync_groups()
        self.changed.emit()

    def _sync_groups(self):
        self._changing = True
        for group in sorted(self.group_items.values(), key=lambda item: self._depth(item), reverse=True):
            states = [self.tag_items[key].checkState(0) for key in self._descendant_tags(group)
                      if not self.tag_items[key].isHidden()]
            if not states:
                state = Qt.Unchecked
            elif all(value == Qt.Checked for value in states):
                state = Qt.Checked
            elif all(value == Qt.Unchecked for value in states):
                state = Qt.Unchecked
            else:
                state = Qt.PartiallyChecked
            group.setCheckState(0, state)
        self._changing = False

    def _depth(self, item):
        depth = 0
        while item.parent() is not None:
            depth += 1
            item = item.parent()
        return depth

    def states(self):
        return {key:item.checkState(0) for key,item in self.tag_items.items()}

    def filter(self, text):
        needle = text.casefold().strip()
        for key, item in self.tag_items.items():
            item.setHidden(bool(needle) and needle not in item.toolTip(0).casefold())
        for group in self.group_items.values():
            group.setHidden(bool(needle) and not any(not self.tag_items[key].isHidden()
                            for key in self._descendant_tags(group)))
            if needle and not group.isHidden():
                group.setExpanded(True)
        self._sync_groups()


class ReviewOptions(Ui.QDialog):
    def __init__(self, parent, selection, results, all_rows, root, remote=False):
        super().__init__(parent)
        self.remote = remote
        self.root = root
        self.setWindowTitle('AI 推荐标签' if remote else '本机推荐标签')
        layout = Ui.QFormLayout(self)
        self.sources = [[r for r in rows if not r['missing']] for rows in (selection,results,(),all_rows)]
        selected,filtered,_,total = map(len,self.sources)
        self.scope = Ui.QComboBox()
        self.scope.addItems(['选中文件 · %d' % selected, '当前筛选结果 · %d' % filtered,
                             '指定文件夹及子文件夹', '整个资料库 · %d' % total])
        self.scope.model().item(0).setEnabled(bool(selected))
        self.scope.setCurrentIndex(0 if selected else 1)
        layout.addRow('范围', self.scope)
        self.folder = Ui.QLineEdit()
        self.folder.setReadOnly(True)
        self.folder.setPlaceholderText('请选择库内文件夹')
        self.browse = button('folder-open','选择文件夹',self.choose_folder,'选择文件夹')
        self.browse.setAutoDefault(False)
        layout.addRow(line(self.folder,self.browse))
        self.untagged = Ui.QCheckBox('只处理未贴标签的文件')
        layout.addRow(self.untagged)
        if remote:
            self.text = Ui.QCheckBox('同时发送备注和已索引正文片段')
            layout.addRow(self.text)
            self.batch = Ui.QSpinBox()
            self.batch.setRange(1, MAX_BATCH_SIZE)
            self.batch.setValue(DEFAULT_BATCH_SIZE)
            self.batch.setSuffix(' 个文件')
            self.concurrent = Ui.QSpinBox()
            self.concurrent.setRange(1, MAX_CONCURRENCY)
            self.concurrent.setSuffix(' 个请求')
            self.batch_title = Ui.QLabel('每次最多合并')
            self.parallel_title = Ui.QLabel('同时最多发送')
            layout.addRow(self.batch_title,line(self.batch,self.parallel_title,self.concurrent))
            self.batch.valueChanged.connect(self.estimate)
        else:
            self.mode = Ui.QComboBox()
            self.mode.addItems(['已有标签和文件名日期', '仅已有标签', '仅文件名日期'])
            self.local_text = Ui.QCheckBox('本机匹配已索引正文和图片文字的前 8192 字')
            layout.addRow('匹配内容',self.mode)
            layout.addRow(self.local_text)
            self.mode.currentIndexChanged.connect(lambda index:self.local_text.setVisible(index < 2))
        self.hint = Ui.QLabel()
        self.hint.setTextFormat(Qt.PlainText)
        self.hint.setWordWrap(True)
        layout.addRow(self.hint)
        controls = Ui.QDialogButtonBox(Ui.QDialogButtonBox.Ok | Ui.QDialogButtonBox.Cancel)
        controls.button(Ui.QDialogButtonBox.Cancel).setText('取消')
        self.start = controls.button(Ui.QDialogButtonBox.Ok)
        self.start.setText('下一步' if remote else '生成预览')
        self.start.setObjectName('main')
        controls.accepted.connect(self.accept)
        controls.rejected.connect(self.reject)
        layout.addRow(controls)

        self.scope.currentIndexChanged.connect(self.change)
        self.untagged.toggled.connect(self.change)
        self.change()
        self.resize(460, self.sizeHint().height())

    def choose_folder(self):
        start = self.root / self.folder.text()
        chosen = Ui.QFileDialog.getExistingDirectory(self,'选择文件夹及其子文件夹',str(start))
        if not chosen:
            return
        try:
            relative = Path(chosen).resolve().relative_to(self.root.resolve()).as_posix()
        except (ValueError,OSError,RuntimeError):
            self.folder.clear()
            self.folder.setToolTip('')
            self.sources[2] = []
            self.change()
            self.hint.setText('请选择当前资料库内的文件夹')
            return
        if relative == '.':
            self.scope.setCurrentIndex(3)
            return
        self.folder.setText(relative)
        self.folder.setToolTip(relative)
        self.sources[2] = [r for r in self.sources[3] if r['path'].startswith(relative + '/')]
        self.change()

    def change(self):
        index = self.scope.currentIndex()
        self.folder.setVisible(index == 2)
        self.browse.setVisible(index == 2)
        rows = self.sources[index]
        self.rows = [r for r in rows if not r['tags']] if self.untagged.isChecked() else rows
        self.start.setEnabled(bool(self.rows))
        self.estimate()

    def estimate(self):
        count = len(self.rows)
        if self.remote:
            for control in (self.batch_title,self.batch,self.parallel_title,self.concurrent):
                control.setVisible(count>1)
        if not count:
            self.hint.setText('请选择文件夹' if self.scope.currentIndex()==2 and not self.folder.text()
                              else '此范围内没有可处理的文件')
        elif self.remote and count==1:
            self.hint.setText(self.rows[0]['name'] + ' · 最多 1 次请求')
        elif self.remote:
            size = self.batch.value()
            self.hint.setText('%d 个文件 · 预计约 %d 次请求，内容较长时会拆分' %
                              (count,(count+size-1)//size))
        else:
            self.hint.setText('%d 个文件 · 仅在本机处理' % count)

    def scope_name(self):
        if self.scope.currentIndex() == 2:
            return self.folder.text() + '（含子文件夹）'
        return self.scope.currentText().split(' · ')[0]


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
                            ('文件名规则预览' if review.rule else 'AI 推荐标签 · 预览' if review.remote else '贴标预览'))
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
        if review.rule or review.removing or review.remote:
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
