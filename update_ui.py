"""Desktop About dialog. Update requests only run on explicit user actions."""
from pathlib import Path

from PyQt5 import QtCore as Core, QtGui as Gui, QtWidgets as Ui
from PyQt5.QtCore import Qt

from app_version import VERSION, RELEASE_URL
from updater import PROXY_MODES, check, download, proxy_url
from widgets import button, file_size, line


class AboutDialog(Ui.QDialog):
    transferred = Core.pyqtSignal(int)

    def __init__(self, window):
        super().__init__(window)
        self.settings = window.settings
        self.jobs = window.updates
        self.release = None
        self.setWindowTitle('关于签屿')
        self.setMinimumWidth(410)
        layout = Ui.QVBoxLayout(self)
        layout.setContentsMargins(20,18,20,16)
        layout.setSpacing(12)
        logo = Ui.QLabel()
        logo.setPixmap(window.windowIcon().pixmap(36,36))
        layout.addLayout(line(logo,Ui.QLabel('签屿 · 文件标签管理'),None,Ui.QLabel('v'+VERSION)))
        self.mode = Ui.QComboBox()
        self.mode.addItems(['跟随系统','直连','HTTP 代理','SOCKS5 代理'])
        self.mode.setAccessibleName('更新连接方式')
        self.address = Ui.QLineEdit()
        self.address.setPlaceholderText('主机:端口')
        self.address.setAccessibleName('更新代理地址')
        mode, _, address = self.settings.value('update/proxy','system',type=str).partition('://')
        if mode in PROXY_MODES:
            self.mode.setCurrentIndex(PROXY_MODES.index(mode))
            self.address.setText(address)
        self.address.setVisible(self.mode.currentIndex()>=2)
        layout.addLayout(line(Ui.QLabel('更新连接'),self.mode,self.address,None))
        self.status = Ui.QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.status)
        self.bar = Ui.QProgressBar()
        self.bar.hide()
        layout.addWidget(self.bar)
        self.transferred.connect(self.bar.setValue)
        page = button('external-link','用浏览器查看 GitHub 发布页',self.page,'发布页')
        self.check_button = button('refresh-cw','检查更新',self.check,'检查更新',True)
        self.save_button = Ui.QPushButton('下载安装包…')
        self.save_button.clicked.connect(self.save)
        self.save_button.hide()
        self.cancel_button = button('x','取消当前请求',self.cancel,'取消')
        self.cancel_button.hide()
        close = Ui.QPushButton('关闭')
        close.clicked.connect(self.reject)
        layout.addLayout(line(page,None,self.check_button,self.save_button,self.cancel_button,close))
        self.mode.currentIndexChanged.connect(self.changed)
        self.address.textChanged.connect(self.changed)
        self.finished.connect(self.cancel)

    def changed(self):
        self.address.setVisible(self.mode.currentIndex()>=2)
        self.release = None
        self.save_button.hide()
        self.status.clear()

    def busy(self, active):
        self.mode.setEnabled(not active)
        self.address.setEnabled(not active)
        self.bar.setVisible(active)
        self.cancel_button.setVisible(active)
        self.check_button.setVisible(not active)
        self.save_button.setVisible(not active and bool(self.release and self.release['newer']))

    def cancel(self):
        if not self.mode.isEnabled():
            self.jobs.cancel()
            self.busy(False)
            self.status.setText('已取消')

    def check(self):
        try:
            proxy = proxy_url(PROXY_MODES[self.mode.currentIndex()],self.address.text())
        except ValueError as error:
            self.status.setText(str(error))
            self.address.setFocus()
            return
        self.settings.setValue('update/proxy',proxy)
        self.release = None
        self.busy(True)
        self.bar.setRange(0,0)
        self.status.setText('正在检查更新…')
        def done(result,error):
            self.release = result
            self.busy(False)
            if error:
                self.status.setText('检查失败\n'+error[:160])
                return
            channel = '试用版' if result['prerelease'] else '正式版'
            info = '最新可用版本 %s · %s' % (result['latest'],channel)
            if result['newer']:
                info += '\n'+result['file']
                if type(result['size']) is int:
                    info += ' · '+file_size(result['size'])
                self.proxy = proxy
            else:
                info += '\n暂无更新'
            self.status.setText(info)
        self.jobs.submit(lambda stop:check(proxy=proxy),done)

    def save(self):
        release, proxy = self.release, self.proxy
        folder = Core.QStandardPaths.writableLocation(Core.QStandardPaths.DownloadLocation)
        path = Ui.QFileDialog.getSaveFileName(self,'保存安装包',str(Path(folder)/release['file']),
                                               '安装包 (*%s)' % Path(release['file']).suffix)[0]
        if not path:
            return
        self.bar.setRange(0,100)
        self.bar.setValue(0)
        self.busy(True)
        self.status.setText('正在下载 '+release['file'])
        def done(saved,error):
            if not error:
                self.release = None
            self.busy(False)
            self.status.setText('下载失败，请检查网络、代理或保存位置。\n'+error[:160] if error
                                else '安装包已通过 SHA-256 校验，已保存到\n'+saved)
        self.jobs.submit(lambda stop:download(release,path,proxy,stop,self.transferred.emit),done)

    def page(self):
        url = self.release['url'] if self.release else RELEASE_URL
        if not Gui.QDesktopServices.openUrl(Core.QUrl(url)):
            self.status.setText('无法打开浏览器\n'+url)
