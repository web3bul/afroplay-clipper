#!/bin/bash
# Sets up AfroPlay Clipper for this user only. Started by the app:  install.sh <resources> <app folder> <version>
# Lines that start with @@ are shown in the window. Everything is written to setup.log.
# Running it again is safe: it keeps settings, Styles, music and clips, and skips what is already there.
set -u
RES=$1; DIR=$2; VER=$3
FF_BASE="https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1"
FF_SHA_ffmpeg=1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1
FF_SHA_ffprobe=6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd

mkdir -p "$DIR" && cd "$DIR" || exit 1
LOG="$DIR/setup.log"
echo "Setup $VER, macOS $(sw_vers -productVersion), $(uname -m)" > "$LOG"
say() { echo "@@ $1 $2"; echo "== $2" >> "$LOG"; }
die() { echo "$1" >> "$LOG"; exit 1; }
trap 'kill $(jobs -p) 2>/dev/null; exit 1' TERM INT

say 0.01 "Checking this Mac"
[ "$(uname -m)" = arm64 ] || die "This test version needs a Mac with an Apple chip (M1 or newer)."
[ "$(sw_vers -productVersion | cut -d. -f1)" -ge 15 ] || die "This test version needs macOS 15 or newer."
free=$(( $(df -k "$DIR" | awk 'NR==2 {print $4}') / 1048576 ))
[ "$free" -ge 4 ] || die "There isn't enough free space. Setup needs about 4 GB and you have $free GB."

say 0.03 "Copying the app"
rm -rf new && mkdir new && /usr/bin/unzip -q "$RES/app.zip" -d new >> "$LOG" 2>&1 || die "The app's files couldn't be unpacked. Download it again."
rm -rf src ui && cp -R new/. . && rm -rf new || die "The app's files couldn't be copied."
mkdir -p tools
cat "$RES/uv" > tools/uv && chmod 755 tools/uv || die "The setup tool couldn't be copied."

unset PYTHONPATH PYTHONHOME UV_INDEX_URL PIP_INDEX_URL
export UV_PYTHON_INSTALL_DIR="$DIR/python" UV_CACHE_DIR="$DIR/cache" UV_NO_PROGRESS=1 UV_PYTHON_PREFERENCE=only-managed UV_LINK_MODE=copy UV_NO_CONFIG=1 VIRTUAL_ENV="$DIR/.venv"
PY="$DIR/.venv/bin/python"
NET="The download stopped. Check your internet connection, then try again. It continues where it can."

if ! "$PY" -c "" 2>/dev/null; then
  say 0.05 "Getting Python"
  tools/uv venv --python 3.11 --clear .venv >> "$LOG" 2>&1 || die "$NET"
fi
if ! cmp -s requirements.lock .venv/installed.lock; then
  say 0.15 "Getting the app's libraries"
  tools/uv pip install --python "$PY" --only-binary :all: -r requirements.lock >> "$LOG" 2>&1 &
  p=$!; i=15
  while kill -0 $p 2>/dev/null; do sleep 2; [ $i -lt 68 ] && i=$((i + 1)); echo "@@ 0.$i Getting the app's libraries"; done
  wait $p || die "$NET"
  cp requirements.lock .venv/installed.lock
fi
rm -rf cache

mkdir -p ffmpeg
for t in ffmpeg ffprobe; do
  [ -x ffmpeg/$t ] && continue
  say 0.7$([ $t = ffprobe ] && echo 9 || echo 0) "Getting FFmpeg, the video tool"
  curl -fsSL --retry 2 -o ffmpeg/$t.zip "$FF_BASE/$t.zip" >> "$LOG" 2>&1 || die "$NET"
  want=FF_SHA_$t
  [ "$(shasum -a 256 ffmpeg/$t.zip | cut -d' ' -f1)" = "${!want}" ] || { rm -f ffmpeg/$t.zip; die "FFmpeg's download doesn't match its published checksum. Try again."; }
  /usr/bin/unzip -qo ffmpeg/$t.zip $t -d ffmpeg >> "$LOG" 2>&1 && chmod 755 ffmpeg/$t || die "FFmpeg couldn't be unpacked."
  rm -f ffmpeg/$t.zip
done

say 0.90 "Checking that everything starts"
"$PY" -c "import faster_whisper, mediapipe, cv2, fastapi, uvicorn, boto3, yaml, numpy; print('libraries ok')" >> "$LOG" 2>&1 || die "The app's libraries don't start on this Mac."
ffmpeg/ffprobe -version >> "$LOG" 2>&1 && ffmpeg/ffmpeg -hide_banner -filters 2>> "$LOG" | grep -q " ass " || die "FFmpeg doesn't start on this Mac."
echo "$VER" > installed.txt
say 1 "Ready"
