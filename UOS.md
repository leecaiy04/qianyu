# 签屿 1.10.0 统信 UOS 安装与升级

在文件管理器打开安装包所在目录，右键选择「在终端中打开」。以下命令需要有安装权限的账号。先检查系统架构和运行库。

```sh
dpkg --print-architecture
getconf GNU_LIBC_VERSION
```

普通包 `qianyu_1.10.0_all.deb` 体积小，适合能使用官方软件源的电脑。独立包 `qianyu_1.10.0_amd64.deb` 适用于 amd64、glibc 2.28 及以上的 UOS 桌面。arm64、loongarch64 等架构请使用普通包并确认依赖可用。

## 普通包首次配置

1. 联网更新软件源索引，检查所需组件是否有候选版本。

```sh
sudo apt update
apt-cache policy python3 python3-pyqt5 python3-pyqt5.qtsvg python3-cryptography libsqlite3-0
```

2. 安装系统依赖。已安装的组件可保留。

```sh
sudo apt install python3 python3-pyqt5 python3-pyqt5.qtsvg python3-cryptography libsqlite3-0
```

3. 验证系统 Python 能加载 Qt、SVG、SQLite 和加密备份组件。出现 OK 即可继续。

```sh
/usr/bin/python3 -c 'import sys,sqlite3; from PyQt5 import QtCore,QtWidgets,QtSvg,QtNetwork; from cryptography.hazmat.primitives.ciphers.aead import AESGCM; assert sys.version_info >= (3,7) and sqlite3.sqlite_version_info >= (3,24); print("OK",QtCore.PYQT_VERSION_STR)'
```

4. 安装后从启动器打开「签屿」，或在终端执行最后一行。

```sh
sudo apt install ./qianyu_1.10.0_all.deb
qianyu
```

## 独立包

独立包自带 Python、PyQt5 和 cryptography，不修改系统 Python。仍使用系统图形库。离线安装前先模拟安装，确认不需要额外下载且没有依赖错误。

```sh
apt -s install ./qianyu_1.10.0_amd64.deb
sudo apt install ./qianyu_1.10.0_amd64.deb
```

## 可选的本机图片识字

普通包和独立包都可以在需要识字时另装 Tesseract，不会增加默认安装包的大小。

```sh
sudo apt install tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-eng
tesseract --list-langs
```

确认能看到 `chi_sim` 或 `eng`。从「… → 正文检索 → 批量图片识字」选择几张图片试用。只装英文语言包时无法准确识别中文。识字结果保存在本机正文索引，文件和备注不会改变。按 F1 搜索「图片识字」查看范围和隐私说明。

## 升级与排错

- 先退出签屿。两种包都叫 `qianyu`，新版本只需用对应的安装命令并换成新文件名，无需卸载或重建资料库。同版本切换可用 `sudo apt install --reinstall ./qianyu_1.10.0_amd64.deb`。用 `dpkg-query -W qianyu` 核对版本。
- 提示找不到 python3-cryptography 或候选版本为「无」时，检查 UOS 官方软件源授权及网络，联系管理员恢复本机版本对应的软件源，或在符合要求的 amd64 电脑上改用独立包。不要混用其他发行版软件源或使用 sudo pip 覆盖系统 Python。
- 若之前用 dpkg 安装中断，可先运行 `apt -s --fix-broken install` 查看修复计划，确认不会移除需要的软件后再执行 `sudo apt --fix-broken install`。
- 提示安装包路径无效时执行 `ls *.deb`，核对文件名并保留命令中的 `./`。若系统策略禁止第三方软件安装，请联系管理员。
- 需要 PDF 正文索引时可另装 `sudo apt install poppler-utils`。基础标签功能不需要此组件。
