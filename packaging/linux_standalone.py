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
            "--onefile", "--windowed", "--name", "qianyu-standalone",
            "--distpath", str(temporary / "dist"),
            "--workpath", str(temporary / "work"),
            "--specpath", str(temporary),
            "--collect-all", "PyQt5",
            "--collect-all", "cryptography",
            "--add-data", f"{ROOT / 'icons'}:icons",
            "--add-data", f"{ROOT / 'qianyu.svg'}:.",
            str(ROOT / "main.py"),
        )
        package = temporary / "package"
        binary = package / "usr/lib/qianyu/qianyu"
        binary.parent.mkdir(parents=True)
        shutil.copy2(temporary / "dist/qianyu-standalone", binary)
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
        control.write_text(f"""Package: qianyu-standalone
Version: {current}
Section: utils
Priority: optional
Architecture: amd64
Maintainer: Qianyu Project <qianyu@localhost>
Description: Qianyu standalone UOS file tag manager
 Includes the Python runtime, PyQt5 and cryptography.
""")
        target = output / f"qianyu_{current}_amd64.deb"
        if target.exists():
            target.unlink()
        run("dpkg-deb", "--build", "--root-owner-group", "-Zxz", str(package), str(target))
        subprocess.run(["dpkg-deb", "-I", str(target)], check=True)


if __name__ == "__main__":
    build()
