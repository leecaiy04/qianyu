#!/bin/sh
set -eu
cd "$(dirname "$0")"
version=$(awk '/^Version:/ {print $2}' packaging/control)
test -n "$version"
build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT
pkg="$build/package"
app="$pkg/usr/share/qianyu"
install -Dm644 packaging/control "$pkg/DEBIAN/control"
install -Dm755 packaging/qianyu "$pkg/usr/bin/qianyu"
install -Dm644 packaging/qianyu.desktop "$pkg/usr/share/applications/qianyu.desktop"
install -Dm644 qianyu.svg "$pkg/usr/share/icons/hicolor/scalable/apps/qianyu.svg"
set -- main.py library.py widgets.py jobs.py documents.py extensions.py ai_client.py cloud.py nextcloud.py sync_ui.py qianyu.svg
install -Dm644 -t "$app" "$@"
install -Dm644 -t "$app/icons" icons/*.svg icons/LICENSE
install -Dm644 -t "$pkg/usr/share/doc/qianyu" README.md RESEARCH.md UOS.md HELP.md
ln -s ../doc/qianyu/HELP.md "$app/HELP.md"
chmod 755 "$pkg" "$pkg/DEBIAN"
mkdir -p dist
dpkg-deb --build --root-owner-group -Zxz "$pkg" "dist/qianyu_${version}_all.deb"
tar -czf "dist/qianyu-${version}-source.tar.gz" --transform='s,^,qianyu/,' \
    --exclude='__pycache__' \
    --mode='u+rwX,go+rX,go-w' "$@" icons packaging build.sh README.md RESEARCH.md UOS.md HELP.md
