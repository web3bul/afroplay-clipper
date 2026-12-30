#!/bin/bash
# Builds out/AfroPlay-Clipper-Mac.zip. Runs on a Mac:  build.sh <version>   (needs app/ and mac/ next to each other)
set -euo pipefail
cd "$(dirname "$0")/.."
VER=$1; UV=0.14.0; APP="out/AfroPlay Clipper.app"; C="$APP/Contents"
rm -rf out && mkdir -p "$C/MacOS" "$C/Resources" build
sed "s/@VERSION@/$VER/g" mac/Info.plist > "$C/Info.plist" && plutil -lint "$C/Info.plist"
swiftc -O -swift-version 5 -target arm64-apple-macos15.0 -o "$C/MacOS/AfroPlay Clipper" mac/main.swift
curl -fsSL -o build/uv-aarch64-apple-darwin.tar.gz "https://github.com/astral-sh/uv/releases/download/$UV/uv-aarch64-apple-darwin.tar.gz"
curl -fsSL "https://github.com/astral-sh/uv/releases/download/$UV/uv-aarch64-apple-darwin.tar.gz.sha256" | (cd build && shasum -a 256 -c -)
tar -xzf build/uv-aarch64-apple-darwin.tar.gz -C build
cp build/uv-aarch64-apple-darwin/uv mac/install.sh "$C/Resources/"
chmod 755 "$C/Resources/uv" "$C/Resources/install.sh"
(cd app && zip -qr "../$C/Resources/app.zip" .)
mkdir -p build/i.iconset
for s in 16 32 128 256; do sips -z $s $s mac/clipper.png --out build/i.iconset/icon_${s}x$s.png > /dev/null; d=$((s * 2)); [ $d -le 256 ] && sips -z $d $d mac/clipper.png --out build/i.iconset/icon_${s}x$s@2x.png > /dev/null || true; done
iconutil -c icns build/i.iconset -o "$C/Resources/clipper.icns"
codesign --force --sign - "$C/Resources/uv"
codesign --force --sign - "$APP" && codesign --verify --deep --strict "$APP"
ditto -c -k --keepParent "$APP" out/AfroPlay-Clipper-Mac.zip
ls -la out
