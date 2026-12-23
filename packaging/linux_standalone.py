import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def version():
    return next(line.split()[1] for line in (ROOT / "packaging/control").read_text().splitlines()
                if line.startswith("Version:"))


def run(*args):
    subprocess.run(args, cwd=ROOT, check=True)


def build():
    if sys.platform != "linux" or os.uname().machine not in {"x86_64", "amd64"}:
        raise SystemExit("Build the standalone UOS package on Linux x86_64")
    current = version()
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        temporary = Path(temporary)
        run(
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
            "--onedir", "--windowed", "--name", "qianyu",
            "--distpath", str(temporary / "dist"),
            "--workpath", str(temporary / "work"),
            "--specpath", str(temporary),
            "--hidden-import", "PyQt5.QtSvg",
            "--add-data", f"{ROOT / 'icons'}:icons",
            "--add-data", f"{ROOT / 'qianyu.svg'}:.",
            "--add-data", f"{ROOT / 'HELP.md'}:.",
            str(ROOT / "main.py"),
        )
        package = temporary / "package"
        docs = package / "usr/share/doc/qianyu"
        docs.mkdir(parents=True)
        shutil.copy2(ROOT / "UOS.md", docs)
        shutil.copy2(ROOT / "HELP.md", docs)
        shutil.copytree(temporary / "dist/qianyu", package / "usr/lib/qianyu", symlinks=True)
        launcher = package / "usr/bin/qianyu"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("#!/bin/sh\nexec /usr/lib/qianyu/qianyu \"$@\"\n")
        launcher.chmod(0o755)
        desktop = package / "usr/share/applications/qianyu.desktop"
        desktop.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "packaging/qianyu.desktop", desktop)
        icon = package / "usr/share/icons/hicolor/scalable/apps/qianyu.svg"
        icon.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "qianyu.svg", icon)
        control = package / "DEBIAN/control"
        control.parent.mkdir(parents=True)
        control.write_text(f"""Package: qianyu
Version: {current}
Section: utils
Priority: optional
Architecture: amd64
Depends: libc6 (>= 2.28), libgl1, libx11-6, libxcb1, libxkbcommon-x11-0, libfontconfig1, libdbus-1-3, libglib2.0-0, libx11-xcb1, libxrender1, libxi6, libsm6, libice6, libxcb-xinerama0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-render-util0, libxcb-randr0, libxcb-shape0, libxcb-sync1, libxcb-xfixes0, libxcb-xinput0, libxcb-xkb1
Maintainer: Qianyu Project <qianyu@localhost>
Description: Qianyu standalone UOS file tag manager
 Includes the Python runtime, PyQt5 and cryptography.
""")
        shutil.copytree(package, output / "standalone", symlinks=True)


if __name__ == "__main__":
    build()
