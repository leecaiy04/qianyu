#!/bin/sh
set -eu
umask 077
keys="${XDG_DATA_HOME:-$HOME/.local/share}/qianyu-android-alpha"
input=${1:?Pass a verified unsigned APK}
output="${input%-unsigned.apk}.apk"
test "$input" != "$output"
test -f "$input"
test ! -e "$output"
if [ ! -d "$keys" ]; then
    mkdir -m 700 -p "$keys"
    openssl req -newkey rsa:3072 -nodes -x509 -days 10950 -subj '/CN=Qianyu Android Alpha/' \
        -keyout "$keys/key.pem" -out "$keys/cert.pem"
    openssl pkcs8 -topk8 -inform PEM -outform DER -in "$keys/key.pem" -nocrypt -out "$keys/key.pk8"
    rm "$keys/key.pem"
fi
apksigner sign --key "$keys/key.pk8" --cert "$keys/cert.pem" --out "$output" "$input"
apksigner verify --print-certs "$output"
sha256sum "$output"
