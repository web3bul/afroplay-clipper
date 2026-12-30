#!/bin/bash
# Uses the built app like a person would, on GitHub's Mac: set it up, make a clip, look at it, delete it, quit.
set -uo pipefail
cd "$(dirname "$0")/.."
TOP=$PWD; R=$TOP/${1:-results}; mkdir -p "$R"; APP="$TOP/out/AfroPlay Clipper.app"; EXE="$APP/Contents/MacOS/AfroPlay Clipper"
DIR="$HOME/Library/Application Support/AfroPlay Clipper"; U=http://127.0.0.1:8765; bad=0
rm -f "$R/passed" "$R"/*.jpg "$R"/*.png "$R"/*.txt
sw_vers; sysctl -n machdep.cpu.brand_string
ok() { if [ "$2" = 0 ]; then echo "PASS $1"; else echo "FAIL $1"; bad=1; fi; }
get() { curl -s -m 20 "$U$1"; }
send() { curl -s -m 60 -X "$1" -H "X-Clipper: 1" -H "Content-Type: application/json" -d "${3:-{\}}" "$U$2"; }
val() { python3 -c "import sys,json;d=json.load(sys.stdin);print($1)" 2>/dev/null; }
waitfor() { local i; for ((i = 0; i < $1; i += 3)); do eval "$2" && return 0; sleep 3; done; return 1; }

echo "== set up"; t=$SECONDS
"$EXE" --install; r=$?; ok "setup finishes ($((SECONDS - t)) s)" $r
[ $r = 0 ] || { tail -40 "$DIR/setup.log"; exit 1; }
t=$SECONDS; "$EXE" --install > /dev/null; ok "setup again is quick ($((SECONDS - t)) s)" $?
"$DIR/.venv/bin/python" --version; du -sh "$DIR"

echo "== a made-up video: two Mac voices over a test picture"
export PATH="$DIR/ffmpeg:$PATH"
say -v Samantha -o /tmp/a.aiff "Most people wait too long to start. They want the perfect plan, and the perfect plan never comes. So here is what I tell everyone. Pick one small thing and finish it this week. When you finish something small, you learn what the next step is. That is how every good project I know began. Nobody saw the whole road at the start."
say -v Daniel -o /tmp/b.aiff "But what do you do when it goes wrong? You will make mistakes, and that is fine. Write down what happened, fix one part, and try again the next day. The people who win are not the ones who never fail. They are the ones who come back in the morning. So start small, keep going, and tell one friend about it. That friend will ask you how it went, and you will want a good answer."
ffmpeg -v error -y -i /tmp/a.aiff -i /tmp/b.aiff -filter_complex "[0][1]concat=n=2:v=0:a=1[a]" -map "[a]" /tmp/s.wav
ffmpeg -v error -y -f lavfi -i "testsrc2=s=1920x1080:r=30" -i /tmp/s.wav -shortest -c:v libx264 -preset ultrafast -pix_fmt yuv420p -c:a aac "$HOME/Movies/test talk.mp4"; ok "test video ($(ffprobe -v error -show_entries format=duration -of csv=p=0 "$HOME/Movies/test talk.mp4") s)" $?

python3 mac/mock_ai.py & MOCK=$!
cat > "$DIR/config.local.yaml" <<Y
setup_done: true
mode: online
online: {provider: Example AI, base_url: 'http://127.0.0.1:18801/v1', model: test-model}
keys: {Example AI: not-a-real-key}
Y

echo "== open the app"
"$EXE" > "$R/app-window.txt" 2>&1 & 
waitfor 120 'get /api/version | grep -q pid'; ok "the app starts" $?
get /api/health; echo; get /api/edition; echo
t=$SECONDS; send POST /api/settings/light/download > /dev/null
waitfor 400 'get /api/settings | val "d[\"light\"][\"ready\"]" | grep -q True'; ok "speech model downloads ($((SECONDS - t)) s)" $?
get /api/settings | val 'd["light"]'

echo "== make clips"; t=$SECONDS
J=$(send POST /api/jobs "{\"video\": \"$HOME/Movies/test talk.mp4\", \"title\": \"Test talk\", \"style\": \"podcast\", \"guest\": \"Test Voice\", \"guest_title\": \"Example\", \"formats\": [\"vertical\", \"landscape\"]}")
echo "$J" | head -c 300; echo; ID=$(echo "$J" | val 'd["id"]')
waitfor 900 'get /api/version | grep -q "\"busy\":false"'; echo "took $((SECONDS - t)) s"
E="$HOME/Movies/AfroPlay Clipper/$ID"; ls -la "$E"; tail -60 "$E/job.log"
for f in vertical landscape; do
  [ -s "$E/clip_01_$f.mp4" ]; ok "$f clip made" $?
  ffprobe -v error -show_entries stream=codec_name,width,height:format=duration -of csv "$E/clip_01_$f.mp4"
  for s in 3 5 9; do ffmpeg -v error -y -ss $s -i "$E/clip_01_$f.mp4" -frames:v 1 -vf scale=-2:640 "$R/$f-$s.jpg"; done
done
grep -h "^Style:" "$E"/*.ass 2>/dev/null | cut -d, -f1-3 | sort -u

echo "== close the window the normal way"
osascript -e 'tell application id "com.afroplay.clipper" to quit' 2>&1; sleep 5
! curl -s -m 2 "$U/api/version" > /dev/null; ok "quitting stops the app" $?

echo "== look at the pages"
for p in "new:#/new" "episode:#/episode/$ID" "models:#/models" "styles:#/styles"; do
  "$EXE" --shot "$R/page-${p%%:*}.png" "${p#*:}" >> "$R/app-window.txt" 2>&1 & w=$!
  for ((i = 0; i < 60; i++)); do kill -0 $w 2>/dev/null || break; sleep 1; done; kill -9 $w 2>/dev/null
  [ -s "$R/page-${p%%:*}.png" ]; ok "page ${p%%:*}" $?
done

echo "== stop a job, and the Trash"
"$EXE" >> "$R/app-window.txt" 2>&1 &
waitfor 60 'get /api/version | grep -q pid'
J2=$(send POST /api/jobs "{\"video\": \"$HOME/Movies/test talk.mp4\", \"title\": \"Second\", \"style\": \"clean\"}" | val 'd["id"]')
sleep 4; pgrep -f "run.py" > /dev/null; ok "a job is running" $?
send POST "/api/jobs/$J2/cancel" | head -c 80; echo; sleep 3
! pgrep -f "run.py" > /dev/null; ok "Cancel stops it" $?
send DELETE "/api/episodes/$J2"; echo; [ ! -e "$HOME/Movies/AfroPlay Clipper/$J2" ]; ok "Delete moves it to the Trash" $?
send POST "/api/episodes/$ID/open"; echo
[ -s "$HOME/Library/Application Support/AfroPlayClipper/test.dat" ]; ok "the first day is remembered" $?
osascript -e 'tell application id "com.afroplay.clipper" to quit' 2>&1; sleep 4
kill $MOCK
cp "$DIR/setup.log" "$R/setup-log.txt"; cat "$R/app-window.txt" | head -20
[ $bad = 0 ] && touch "$R/passed" && echo "ALL PASSED"
exit $bad
