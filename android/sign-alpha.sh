#!/bin/sh
set -eu
umask 077
keys="${XDG_DATA_HOME:-$HOME/.local/share}/qianyu-android-alpha"
input=${1:?Pass a verified unsigned APK}
output="${input%-unsigned.apk}.apk"
test "$input" != "$output"
test -f "$input"
test ! -e "$output"
expected=1dddb2a1ea9d4118551d5f2bff7014b93127092274235302c780d88c82c241c6
if [ ! -f "$keys/key.pk8" ] || [ ! -f "$keys/cert.pem" ]; then
    printf '%s\n' '缺少原 Android Alpha 签名，请在原签名环境执行。' >&2
    exit 1
fi
fingerprint=$(openssl x509 -in "$keys/cert.pem" -outform der | sha256sum)
if [ "${fingerprint%% *}" != "$expected" ]; then
    printf '%s\n' '证书不匹配，安装包将无法覆盖现有测试版。' >&2
    exit 1
fi
apksigner sign --key "$keys/key.pk8" --cert "$keys/cert.pem" --out "$output" "$input"
apksigner verify --print-certs "$output"
sha256sum "$output"
