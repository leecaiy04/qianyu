import hashlib
import os
import subprocess
from pathlib import Path
import time

from PyQt5 import QtCore as Core, QtWidgets as Ui

from cloud import Folder, Journal, atomic_write, conflict_notes, encode, sync_overview, valid_path
from jobs import Channel
from library import Library, directory_id
from nextcloud import WebDAV, address
from widgets import button, file_size, line


def credential(database, config, password=None):
    identity = hashlib.sha256(encode([database.stem,config['server'],config['user']])).hexdigest()
    if os.name == 'nt':
        import ctypes
        class Blob(ctypes.Structure):
            _fields_ = [('size',ctypes.c_ulong),('data',ctypes.c_void_p)]
        path = database.parent / (identity + '.dpapi')
        if password == '':
            if path.exists():
                path.unlink()
            return
        raw = password.encode() if password else path.read_bytes()
        buffer = ctypes.create_string_buffer(raw)
        source, result = Blob(len(raw),ctypes.addressof(buffer)), Blob()
        api = ctypes.windll.crypt32
        operation = api.CryptProtectData if password else api.CryptUnprotectData
        if not operation(ctypes.byref(source),None,None,None,None,1,ctypes.byref(result)):
            raise ctypes.WinError()
        try:
            data = ctypes.string_at(result.data,result.size)
            if not password:
                return data.decode()
            atomic_write(path.parent,path.name,data)
        finally:
            ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))
        return
    action = ['store','--label=Qianyu Nextcloud'] if password else ['lookup' if password is None else 'clear']
    try:
        process = subprocess.run(['secret-tool',*action,'qianyu',identity],input=(password or '').encode(),
                                 stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10,check=True)
        return process.stdout.decode().rstrip('\n')
    except (OSError,subprocess.SubprocessError) as error:
        raise OSError('无法访问系统密钥环，请检查 secret-tool 和密钥环解锁状态。') from error


class Settings(Ui.QDialog):
    def __init__(self, parent, config):
        super().__init__(parent)
        self.setWindowTitle('Nextcloud · ' + parent.library.root.name)
        self.setMinimumWidth(440)
        form = Ui.QFormLayout(self)
        form.setContentsMargins(20,20,20,20)
        form.setVerticalSpacing(10)
        self.mode = Ui.QComboBox()
        self.mode.addItems(['关闭','本地同步目录','WebDAV 直连'])
        self.mode.setCurrentIndex(config.get('mode',0))
        form.addRow('同步方式',self.mode)
        self.local = Ui.QWidget()
        self.folder = Ui.QLineEdit(config.get('folder') or str(parent.library.root / '.qianyu' / 'sync'))
        local = Ui.QFormLayout(self.local)
        local.setContentsMargins(0,0,0,0)
        local.addRow('元数据目录',line(self.folder,button('folder-open','选择同步目录',self.choose)))
        form.addRow(self.local)
        self.native = Ui.QCheckBox('与网页端互通原生标签（其他用户可能可见）')
        self.native.setChecked(config.get('native',False))
        form.addRow(self.native)
        self.web = Ui.QWidget()
        web = Ui.QFormLayout(self.web)
        web.setContentsMargins(0,0,0,0)
        self.server = Ui.QLineEdit(config.get('server',''))
        self.server.setPlaceholderText('https://cloud.example.com')
        self.user = Ui.QLineEdit(config.get('user',''))
        self.password = Ui.QLineEdit()
        self.password.setEchoMode(Ui.QLineEdit.Password)
        self.password.setPlaceholderText('仅本次会话使用')
        self.documents = Ui.QLineEdit(config.get('documents',parent.library.root.name))
        suffix = '/.qianyu/sync'
        self.remote = Ui.QLineEdit(config.get('remote') or self.documents.text()+suffix)
        self.automatic = Ui.QCheckBox('使用资料目录内的 .qianyu/sync')
        self.automatic.setChecked(self.remote.text()==self.documents.text()+suffix)
        def update_remote():
            self.remote.setReadOnly(self.automatic.isChecked())
            if self.automatic.isChecked():
                self.remote.setText(self.documents.text().strip().strip('/')+suffix)
        self.documents.textChanged.connect(update_remote)
        self.automatic.toggled.connect(update_remote)
        update_remote()
        web.addRow('站点地址',self.server)
        web.addRow('用户 ID',self.user)
        web.addRow('应用密码',self.password)
        self.remember = Ui.QCheckBox('使用系统保护保存应用密码')
        self.remember.setChecked(config.get('remember',False))
        web.addRow(self.remember)
        web.addRow('远程资料目录',self.documents)
        web.addRow(self.automatic)
        web.addRow('远程元数据目录',self.remote)
        form.addRow(self.web)
        self.rules = Ui.QCheckBox('文件名规则')
        self.filters = Ui.QCheckBox('常用筛选')
        self.rules.setChecked(config.get('rules',False))
        self.filters.setChecked(config.get('filters',False))
        form.addRow('附加同步',line(self.rules,self.filters,None))
        form.addRow(line(None,button('x','取消',self.reject,'取消'),button('check','保存',self.accept,'保存',True)))
        self.mode.currentIndexChanged.connect(self.update_mode)
        self.native.toggled.connect(self.update_mode)
        self.update_mode()

    def update_mode(self):
        mode = self.mode.currentIndex()
        self.local.setVisible(mode==1)
        self.native.setVisible(mode!=0)
        self.web.setVisible(mode==2 or (mode==1 and self.native.isChecked()))
        self.remote.setEnabled(mode==2)
        self.automatic.setVisible(mode==2)
        self.documents.setEnabled(mode==2 or self.native.isChecked())
        self.rules.setEnabled(mode!=0)
        self.filters.setEnabled(mode!=0)
        self.adjustSize()

    def choose(self):
        path = Ui.QFileDialog.getExistingDirectory(self,'选择此库专用的元数据目录',self.folder.text())
        if path:
            self.folder.setText(path)

    def values(self):
        mode = self.mode.currentIndex()
        config = dict(mode=mode,folder=self.folder.text().strip(),server=self.server.text().strip().rstrip('/'),
                      user=self.user.text().strip(),remote=self.remote.text().strip().strip('/'),
                      documents=self.documents.text().strip().strip('/'),native=self.native.isChecked(),
                      rules=self.rules.isChecked(),filters=self.filters.isChecked())
        if mode==1 and not Path(config['folder']).is_absolute():
            raise ValueError('请选择元数据目录。')
        if mode==2 or (mode and config['native']):
            address(config)
        if mode==2 and not valid_path(config['remote']):
            raise ValueError('请填写专用的远程元数据目录。')
        if mode==2 or (mode and config['native']):
            if not valid_path(config['documents']):
                raise ValueError('请填写对应的远程资料目录。')
            if mode==2 and config['remote'] not in (config['documents']+'/.qianyu/sync', config['documents']+'/.qianyu-sync'):
                if (config['remote']+'/').startswith(config['documents']+'/'):
                    raise ValueError('库内同步请使用 .qianyu/sync。')
        scope = [config['folder']] if mode==1 else [config['server'],config['user'],config['remote']]
        config['space'] = hashlib.sha256(encode(scope)).hexdigest()
        config['remember'] = self.web.isVisibleTo(self) and self.remember.isChecked()
        return config


def transfer(root, config, password, dirty, stop):
    if Path(root).resolve(strict=True) != Path(root):
        raise OSError('资料库位置已改变，请重新打开原资料库。')
    library = Library(root)
    dav = None
    try:
        prior = library.root_identity()
        if prior and directory_id(root) != prior:
            raise OSError('资料库根目录或挂载设备已改变，请先按 F5 核对。')
        journal = Journal(library,config)
        delayed = dirty and journal.prepare()
        if config['mode']==2:
            dav = WebDAV(config,password,stop)
            store = dav
        else:
            store = Folder(root,config['folder'])
        sent,incoming = journal.exchange(store,stop)
        native = None
        if config['native'] and password and not incoming:
            if not dirty:
                journal.load()
            dav = dav or WebDAV(config,password,stop)
            identity = [config['server'],config['user'],config['documents']]
            previous = journal.native.get('files',{}) if journal.native.get('identity')==identity else {}
            changes,files = dav.reconcile(library,previous)
            state = dict(identity=identity,files=files)
            if changes or state != journal.native:
                native = changes,state
        return sent,incoming,native,delayed
    finally:
        if dav:
            dav.close()
        library.db.close()


class Sync:
    def __init__(self, window):
        self.window = window
        self.job = Channel(window)
        self.timer = Core.QTimer(window,singleShot=True)
        self.timer.timeout.connect(self.run)
        self.status = Ui.QLabel()
        window.statusBar().addPermanentWidget(self.status)
        self.reset()

    def reset(self):
        self.timer.stop()
        self.job.cancel()
        self.password = ''
        self.config = {}
        self.status.clear()
        self.status.setToolTip('')
        self.dirty = True
        self.failures = 0
        self.paused = False

    def start(self, config, password=''):
        self.reset()
        if config.get('mode'):
            self.password = password
            self.config = config
            if config.get('remember') and not password:
                database = self.window.library.database
                self.status.setText('Nextcloud · 正在解锁')
                def unlocked(value,error):
                    self.password = value or ''
                    if self.password:
                        self.changed()
                    else:
                        self.status.setText('Nextcloud · 待登录')
                self.job.submit(lambda stop:credential(database,config),unlocked)
                return
            if not password and config['mode']==2:
                self.status.setText('Nextcloud · 待登录')
            else:
                self.changed()

    def changed(self):
        if not self.window.closing and not self.window.backup_timer.isActive():
            self.window.backup_timer.start()
        if self.config and not self.window.closing:
            self.dirty = True
            if not self.paused and (self.config['mode']!=2 or self.password):
                self.timer.start(3500)

    def settings(self):
        library = self.window.library
        old = library.option('cloud',{})
        dialog = Settings(self.window,old)
        while dialog.exec_():
            try:
                config = dialog.values()
                password = dialog.password.text()
                if config['mode']:
                    if not password and (old.get('server'),old.get('user')) == (config['server'],config['user']):
                        password = self.password
                    if (config['mode']==2 or config['native']) and not password:
                        raise ValueError('请填写应用密码。')
                    if config['mode']==1:
                        Folder(library.root,config['folder'])
                    warning = '同步目录应为当前库专用。相对路径、标签、星标及备注将以明文同步，移除标签也会传播。'
                    if config['native']:
                        warning += '\n将创建可见的系统标签，并修改远程资料目录下同路径文件的标签关联。'
                    if not self.window.confirm(warning+'\n确认保存？'):
                        continue
                if config['remember']:
                    credential(library.database,config,password)
                if old.get('remember') and (not config['remember'] or any(old[field]!=config[field] for field in ('server','user'))):
                    credential(library.database,old,'')
                library.configure('cloud',config)
                self.start(config,password)
                break
            except (ValueError,OSError) as error:
                Ui.QMessageBox.warning(dialog,'无法保存',str(error))
        dialog.deleteLater()

    def run(self, manual=False):
        window, config = self.window,self.config
        if not config or window.closing:
            return
        if manual:
            self.paused = False
        elif self.paused:
            return
        if manual and (config['mode']==2 or config['native']) and not self.password:
            self.settings()
            return
        if window.worker or window.tool_job.current or self.job.current or Ui.QApplication.activeModalWidget():
            self.timer.start(3000)
            return
        window.save_note()
        root,password = window.library.root,self.password
        dirty = self.dirty or manual
        self.dirty = False
        self.timer.stop()
        self.status.setText('Nextcloud · 同步中')
        self.job.submit(lambda stop:transfer(root,config,password,dirty,stop),self.finished)

    def finished(self, result, error):
        window, config = self.window,self.config
        if error:
            self.failures += 1
            self.dirty = True
            self.status.setText('Nextcloud · 待重试')
            self.status.setToolTip(error)
            window.statusBar().showMessage('同步未完成：'+error,8000)
            self.timer.start(min(600000,15000 * 2**min(self.failures,5)))
            return
        self.failures = 0
        sent,incoming,native,delayed = result
        if (self.dirty or window.worker or window.tool_job.current or Ui.QApplication.activeModalWidget()
                or window.note_timer.isActive()):
            self.status.setText('Nextcloud · 待合并')
            self.changed()
            return
        self.timer.start(60000 if config['mode']==1 and not config['native'] else 180000)
        self.status.setText('原生标签 · 待登录' if config['native'] and not self.password else 'Nextcloud · '+time.strftime('%H:%M'))
        self.status.setToolTip('发送 %d 批，接收 %d 批' % (sent,len(incoming)))
        if incoming or native or delayed:
            def merge(library):
                count = Journal(library,config).receive(incoming,native)
                if count:
                    return '有 %d 条备注冲突，已保留副本，请查看同步历史。' % count
                return '同步完成 · 发送 %d 批，接收 %d 批' % (sent,len(incoming))

            window.metadata('合并同步记录',merge,cloud=True)
            if incoming or native:
                self.timer.start(4000)

    def overview(self):
        window = self.window
        if not self.config:
            self.settings()
            return
        window.save_note()
        database, space = window.library.database, self.config['space']
        def show(summary):
            if self.config.get('space') != space or window.library.database != database:
                return
            batches, size, delayed, conflicts = summary
            dialog = Ui.QDialog(window)
            dialog.setWindowTitle('同步状态与冲突')
            layout = Ui.QFormLayout(dialog)
            def row(name, text):
                value = Ui.QLabel()
                value.setWordWrap(True)
                value.setTextFormat(Core.Qt.PlainText)
                value.setTextInteractionFlags(Core.Qt.TextSelectableByMouse)
                value.setText(text)
                layout.addRow(name, value)
            local = self.config['mode'] == 1
            row('同步方式', '本地同步目录' if local else 'WebDAV 直连')
            row('标注目录', self.config['folder'] if local else self.config['remote'])
            row('当前状态', self.status.text() or '尚未完成同步')
            row('已排队待发送', '%d 批 · %s' % (batches, file_size(size)))
            if self.dirty:
                row('本机变更', '下次同步时核对')
            if delayed:
                row('延迟合并', '等待对应文件或路径')
            if self.failures:
                row('最近错误', self.status.toolTip())
            versions = Ui.QComboBox()
            versions.setEnabled(bool(conflicts))
            for version, stamp, title in conflicts:
                versions.addItem(stamp + ' · ' + title, version)
            if not conflicts:
                versions.addItem('暂无保留的备注冲突')
            view = button('file-text', '对照当前备注与副本', lambda:dialog.done(2), '对照')
            view.setEnabled(bool(conflicts))
            layout.addRow('冲突历史', line(versions,view))
            sync = button('refresh-cw', '立即同步', dialog.accept, '立即同步', True)
            close = Ui.QPushButton('关闭')
            close.clicked.connect(dialog.reject)
            layout.addRow(line(None,close,sync))
            dialog.resize(540,240)
            result = dialog.exec_()
            version = versions.currentData()
            dialog.deleteLater()
            if result == 2:
                window.run_tool('读取冲突副本', lambda stop: conflict_notes(database,space,version),
                                lambda notes:self.compare_notes(notes,space,version))
            elif result == 1:
                self.run(True)

        window.run_tool('读取同步状态', lambda stop: sync_overview(database,space), show)

    def compare_notes(self, notes, space, version):
        if not notes or space != self.config.get('space'):
            return
        dialog = Ui.QDialog(self.window)
        dialog.setWindowTitle('备注冲突对照')
        layout = Ui.QVBoxLayout(dialog)
        paths = Ui.QComboBox()
        paths.setSizeAdjustPolicy(Ui.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        paths.addItems([item[0] for item in notes])
        layout.addWidget(paths)
        fields = []
        columns = Ui.QHBoxLayout()
        for title in ('当前备注','冲突副本'):
            column = Ui.QVBoxLayout()
            field = Ui.QPlainTextEdit()
            field.setReadOnly(True)
            copy = button('copy','复制'+title,lambda editor=field:Ui.QApplication.clipboard().setText(editor.toPlainText()))
            column.addLayout(line(Ui.QLabel(title),None,copy))
            column.addWidget(field)
            columns.addLayout(column)
            fields.append((field,copy))
        layout.addLayout(columns)
        use_copy = button('check','用冲突副本替换当前备注',lambda:dialog.done(2),'采用副本')
        combine = button('file-text','编辑合并后的备注',lambda:dialog.done(3),'编辑合并…',True)
        def display(index):
            path, current, alternate = notes[index]
            paths.setToolTip(path)
            use_copy.setEnabled(current is not None and current != (alternate or ''))
            combine.setEnabled(current is not None)
            for (field,copy),value in zip(fields,(current,alternate)):
                field.setPlainText(value or '')
                field.setPlaceholderText('本机暂无此文件' if field is fields[0][0] and value is None else '空备注')
                copy.setEnabled(bool(value))
        paths.currentIndexChanged.connect(display)
        display(0)
        close = Ui.QPushButton('关闭')
        close.clicked.connect(dialog.reject)
        layout.addLayout(line(close,None,use_copy,combine))
        dialog.resize(730,430)
        try:
            while True:
                action = dialog.exec_()
                if action not in (2,3):
                    return
                note = notes[paths.currentIndex()]
                path, current, alternate = note
                replacement = alternate or ''
                if action == 3:
                    initial = '\n\n'.join(dict.fromkeys(filter(None,(current,alternate))))
                    replacement, accepted = Ui.QInputDialog.getMultiLineText(
                        self.window,'编辑合并 · ' + Path(path).name,'合并后的备注',initial)
                    if not accepted:
                        continue
                if replacement == current:
                    continue
                verb = '更新' if replacement else '清空'
                if not self.window.confirm('%s「%s」的备注？\n合并前的文字将留在本机历史，变更会随下次同步发送。'
                                           % (verb,path)):
                    continue
                config = self.config.copy()
                if config.get('space') != space:
                    raise ValueError('同步设置已改变，请重新打开冲突对照。')
                self.window.metadata('合并备注', lambda library: Journal(library,config).resolve_note(
                    version,note,replacement), keep_undo=True)
                return
        finally:
            dialog.deleteLater()

    def history(self):
        library = self.window.library
        config = library.option('cloud',{})
        journal = Journal(library,config)
        choices = {'%s  %s  #%d' % (stamp,label,key):key for key,stamp,label in library.db.execute(
            'SELECT id,created,label FROM cloud_history WHERE space=? ORDER BY id DESC',(journal.space,))}
        if not choices:
            self.window.statusBar().showMessage('本机暂无同步历史',4000)
            return
        choice,accepted = Ui.QInputDialog.getItem(self.window,'同步历史','恢复到',list(choices),0,False)
        if accepted and self.window.confirm('恢复将替换本库元数据，冲突副本仅替换对应备注。变更会同步到其他设备，继续？'):
            self.window.metadata('恢复同步版本',lambda db:Journal(db,config).restore(choices[choice]))

    def menu(self, menu, idle):
        actions = menu.addMenu('Nextcloud 同步')
        actions.addAction('同步设置…',self.settings).setEnabled(idle and not self.job.current)
        if self.config:
            actions.addAction('同步状态与冲突…',self.overview).setEnabled(idle and not self.job.current)
            actions.addAction('立即同步',lambda:self.run(True)).setEnabled(idle and not self.job.current)
            actions.addAction('同步历史与恢复…',self.history).setEnabled(idle and not self.job.current)
            if not self.paused:
                actions.addAction('暂停同步',self.pause)

    def pause(self):
        self.paused = True
        self.timer.stop()
        self.job.cancel()
        self.status.setText('Nextcloud · 已暂停')
