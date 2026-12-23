import hashlib
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

from PyQt5 import QtCore, QtGui, QtSvg


ROOT = Path(__file__).resolve().parents[1]


def make_icon(destination):
    renderer = QtSvg.QSvgRenderer(str(ROOT / 'qianyu.svg'))
    if not renderer.isValid():
        raise ValueError('Invalid application icon')
    image = QtGui.QImage(256, 256, QtGui.QImage.Format_ARGB32)
    image.fill(QtCore.Qt.transparent)
    painter = QtGui.QPainter(image)
    renderer.render(painter)
    painter.end()
    if not image.save(str(destination), 'ICO'):
        raise OSError('Cannot encode Windows icon')


def build():
    if sys.platform != 'win32' or struct.calcsize('P') != 8:
        raise SystemExit('Use 64-bit Python on Windows')
    os.chdir(ROOT)
    version = next(line.split()[1] for line in Path('packaging/control').read_text(encoding='utf8').splitlines()
                   if line.startswith('Version:'))
    if os.getenv('GITHUB_REF_TYPE') == 'tag' and os.getenv('GITHUB_REF_NAME') != 'v' + version:
        raise SystemExit('Expected tag v' + version + ' from packaging/control')
    name = 'Qianyu-' + version + '-windows-x64'
    output = ROOT / 'dist' / 'windows'
    with tempfile.TemporaryDirectory() as temp:
        icon = Path(temp) / 'qianyu.ico'
        make_icon(icon)
        subprocess.run([
            sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onefile', '--windowed',
            '--name', name, '--icon', str(icon), '--distpath', str(output),
            '--specpath', temp, '--workpath', str(Path(temp) / 'work'),
            '--add-data', str(ROOT / 'icons') + ':icons',
            '--add-data', str(ROOT / 'qianyu.svg') + ':.',
            '--add-data', str(ROOT / 'HELP.md') + ':.', str(ROOT / 'main.py'),
        ], check=True)
    executable = output / (name + '.exe')
    digest = hashlib.sha256(executable.read_bytes()).hexdigest()
    (output / 'SHA256SUMS').write_text(f'{digest}  {executable.name}\n', encoding='ascii')


if __name__ == '__main__':
    app = QtCore.QCoreApplication(sys.argv)
    build()
