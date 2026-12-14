#!/usr/bin/env python3
"""
LOCAL AI VIDEO CLIPPER — runs 100% offline on your PC. No ChatGPT, Claude or any cloud API.

Pipeline:
  1. Whisper (faster-whisper, on your RTX 3060)   -> transcript with word timestamps
  2. Local LLM (Qwen 2.5 14B via Ollama)          -> picks the best 20-60s moments
  3. OpenCV face detection                         -> finds the speaker for the 9:16 crop
  4. FFmpeg (NVENC GPU encoding)                   -> cuts, crops vertical, burns captions

SETUP (Windows 11, one time):
  1. Install Python 3.11 from python.org (tick "Add python.exe to PATH")
  2. Install FFmpeg:   winget install Gyan.FFmpeg
  3. Install Ollama from ollama.com, then run:   ollama pull qwen2.5:14b
  4. Update your NVIDIA driver (GeForce Experience / nvidia.com)
  5. In this folder:   pip install -r requirements.txt

USAGE:
  python clipper.py "C:\\Videos\\episode.mp4"
  python clipper.py "C:\\Videos\\episode.mp4" --clips 10 --min 25 --max 50
  python clipper.py video.mp4 --llm qwen2.5:7b          (faster, slightly dumber picks)
  python clipper.py video.mp4 --no-vertical            (keep original 16:9 framing)

Output goes to a folder named <video>_clips/ next to your video:
  clip_01.mp4, clip_02.mp4 ...   ready-to-post vertical clips with captions
  clips.md                       titles, hooks and scores for each clip
  transcript.json                cached, so re-runs skip transcription
"""
import argparse
import gc
import json
import os
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

OLLAMA_URL = "http://localhost:11434/api/generate"


# ---------------------------------------------------------------- helpers
def fmt(t):
    m, s = divmod(int(t), 60)
    h, m = divmod(m, 60)
    return f"{h:d}:{m:02d}:{s:02d}"


def ass_time(t):
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def add_cuda_dlls():
    """Windows: make pip-installed cuBLAS/cuDNN DLLs visible to faster-whisper."""
    if os.name != "nt":
        return
    import site
    paths = list(site.getsitepackages())
    try:
        paths.append(site.getusersitepackages())
    except Exception:
        pass
    for sp in paths:
        base = Path(sp) / "nvidia"
        if base.exists():
            for b in base.glob("*/bin"):
                try:
                    os.add_dll_directory(str(b))
                except Exception:
                    pass
                os.environ["PATH"] = str(b) + os.pathsep + os.environ.get("PATH", "")


def check_tools():
    if not shutil.which("ffmpeg"):
        sys.exit("FFmpeg not found. Install it with:  winget install Gyan.FFmpeg  (then reopen the terminal)")
    import requests
    try:
        requests.get("http://localhost:11434/api/tags", timeout=5)
    except Exception:
        sys.exit("Ollama isn't running. Install it from ollama.com and open it, then run:  ollama pull qwen2.5:14b")


# ---------------------------------------------------------------- 1. transcribe
def transcribe(video, model_name, language=None):
    add_cuda_dlls()
    from faster_whisper import WhisperModel
    try:
        model = WhisperModel(model_name, device="cuda", compute_type="float16")
        print(f"[1/4] Transcribing on GPU with Whisper {model_name} ...")
    except Exception as e:
        print(f"  GPU load failed ({e}); falling back to CPU (slower).")
        model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segments, info = model.transcribe(
        str(video), word_timestamps=True, vad_filter=True, language=language
    )
    segs = []
    for s in segments:
        words = [{"start": w.start, "end": w.end, "word": w.word} for w in (s.words or [])]
        segs.append({"start": s.start, "end": s.end, "text": s.text.strip(), "words": words})
        print(f"\r  transcribed up to {fmt(s.end)}", end="", flush=True)
    print()
    del model  # free VRAM before the LLM loads
    gc.collect()
    return segs


# ---------------------------------------------------------------- 2. pick moments
PROMPT = """You are an expert short-form video editor for TikTok, Reels and YouTube Shorts.
Below is a timestamped transcript chunk from a longer video. Each line is [start-end seconds] text.

Pick up to {n} moments that would work as standalone viral clips. Rules:
- Each clip must be {min_len}-{max_len} seconds long.
- It must make sense on its own with no prior context.
- The first sentence must be a strong hook (bold claim, surprising fact, question, story opener, hot take).
- Prefer complete thoughts: insights, stories, punchlines, strong opinions, practical tips.
- Never cut mid-sentence. Use the timestamps given.
- Skip intros, outros, sponsor reads, small talk and filler.

Return ONLY JSON in this exact shape:
{{"clips": [{{"start": 123.4, "end": 170.2, "title": "short catchy title", "hook": "the opening line", "score": 8, "reason": "why it works"}}]}}
score is 1-10 for viral potential. If nothing is good, return {{"clips": []}}.

TRANSCRIPT:
{transcript}"""


def ask_ollama(model, prompt):
    import requests
    r = requests.post(
        OLLAMA_URL,
        json={
            "model": model,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.3, "num_ctx": 8192},
        },
        timeout=900,
    )
    r.raise_for_status()
    try:
        return json.loads(r.json()["response"]).get("clips", [])
    except Exception:
        return []


def chunk_segments(segs, window=480, overlap=60):
    """Split transcript into ~8 minute windows so it fits the local model's context."""
    if not segs:
        return []
    chunks, start, end_time = [], 0.0, segs[-1]["end"]
    while start < end_time:
        stop = start + window
        chunk = [s for s in segs if s["start"] >= start and s["start"] < stop]
        if chunk:
            chunks.append(chunk)
        start = stop - overlap
    return chunks


def snap(clip, segs, min_len, max_len):
    """Snap LLM timestamps to real sentence boundaries and enforce length limits."""
    try:
        cs, ce = float(clip["start"]), float(clip["end"])
    except Exception:
        return None
    starts = [s["start"] for s in segs]
    ends = [s["end"] for s in segs]
    st = max([x for x in starts if x <= cs + 0.5], default=starts[0])
    en = min([x for x in ends if x >= ce - 0.5], default=ends[-1])
    if en - st > max_len:
        en = max([x for x in ends if st < x <= st + max_len], default=st + max_len)
    if en - st < min_len:
        return None
    out = dict(clip)
    out["start"], out["end"] = round(st, 2), round(en, 2)
    try:
        out["score"] = float(clip.get("score", 5))
    except Exception:
        out["score"] = 5.0
    return out


def dedupe(clips):
    """Drop clips that overlap a higher-scoring clip by more than 40%."""
    kept = []
    for c in sorted(clips, key=lambda c: -c["score"]):
        ok = True
        for k in kept:
            ov = min(c["end"], k["end"]) - max(c["start"], k["start"])
            if ov > 0.4 * min(c["end"] - c["start"], k["end"] - k["start"]):
                ok = False
                break
        if ok:
            kept.append(c)
    return kept


def pick_clips(segs, llm, n, min_len, max_len):
    print(f"[2/4] Finding the best moments with local LLM ({llm}) ...")
    chunks = chunk_segments(segs)
    found = []
    for i, ch in enumerate(chunks, 1):
        text = "\n".join(f"[{s['start']:.1f}-{s['end']:.1f}] {s['text']}" for s in ch)
        print(f"  chunk {i}/{len(chunks)} ({fmt(ch[0]['start'])} - {fmt(ch[-1]['end'])})")
        for c in ask_ollama(llm, PROMPT.format(n=3, min_len=min_len, max_len=max_len, transcript=text)):
            s = snap(c, segs, min_len, max_len)
            if s:
                found.append(s)
    clips = dedupe(found)[:n]
    return sorted(clips, key=lambda c: c["start"])


# ---------------------------------------------------------------- 3. framing
def video_size(video):
    import cv2
    cap = cv2.VideoCapture(str(video))
    w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()
    return w, h


def face_center_x(video, start, end, width, samples=12):
    import cv2
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    cap = cv2.VideoCapture(str(video))
    xs = []
    for i in range(samples):
        t = start + (end - start) * (i + 0.5) / samples
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if not ok:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = cascade.detectMultiScale(gray, 1.1, 5, minSize=(60, 60))
        if len(faces):
            x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
            xs.append(x + w / 2)
    cap.release()
    return statistics.median(xs) if xs else width / 2


# ---------------------------------------------------------------- captions
ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,Arial Black,{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,{outline},2,2,60,60,{margin},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def write_captions(path, segs, start, end, w, h, words_per_line=3):
    words = [
        wd for s in segs for wd in s["words"]
        if wd["end"] > start and wd["start"] < end
    ]
    size = int(h * 0.042)
    lines = [ASS_HEADER.format(w=w, h=h, size=size, outline=max(3, size // 14), margin=int(h * 0.22))]
    group = []

    def flush():
        if not group:
            return
        txt = " ".join(g["word"].strip() for g in group).upper().replace("{", "").replace("}", "")
        a, b = group[0]["start"] - start, group[-1]["end"] - start
        lines.append(f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Cap,,0,0,0,,{txt}\n")
        group.clear()

    for wd in words:
        if group and wd["start"] - group[-1]["end"] > 0.6:  # pause -> new caption
            flush()
        group.append(wd)
        if len(group) >= words_per_line or wd["word"].strip()[-1:] in ".,?!":
            flush()
    flush()
    Path(path).write_text("".join(lines), encoding="utf-8")


# ---------------------------------------------------------------- 4. render
def render(video, clip, idx, outdir, segs, vertical, captions):
    w, h = video_size(video)
    dur = clip["end"] - clip["start"]
    filters = []
    if vertical and w / h > 9 / 16:
        cw = int(h * 9 / 16) // 2 * 2
        cx = face_center_x(video, clip["start"], clip["end"], w)
        x = int(min(max(cx - cw / 2, 0), w - cw)) // 2 * 2
        filters += [f"crop={cw}:{h}:{x}:0", "scale=1080:1920"]
        out_w, out_h = 1080, 1920
    else:
        out_w, out_h = w // 2 * 2, h // 2 * 2
        filters.append(f"scale={out_w}:{out_h}")
    if captions:
        sub = f"clip_{idx:02d}.ass"
        write_captions(outdir / sub, segs, clip["start"], clip["end"], out_w, out_h)
        filters.append(f"subtitles={sub}")  # relative path avoids Windows C:\ escaping issues

    out = f"clip_{idx:02d}.mp4"
    base = ["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{clip['start']:.2f}", "-i", str(Path(video).resolve()),
            "-t", f"{dur:.2f}", "-vf", ",".join(filters)]
    audio = ["-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out]
    gpu = ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "21", "-pix_fmt", "yuv420p"]
    cpu = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
    r = subprocess.run(base + gpu + audio, cwd=outdir)
    if r.returncode != 0:
        print("  NVENC failed, retrying on CPU ...")
        subprocess.run(base + cpu + audio, cwd=outdir, check=True)
    return outdir / out


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Local offline AI video clipper")
    ap.add_argument("video")
    ap.add_argument("--out", help="output folder (default: <video>_clips)")
    ap.add_argument("--clips", type=int, default=8, help="max number of clips")
    ap.add_argument("--min", type=float, default=20, help="min clip length (s)")
    ap.add_argument("--max", type=float, default=60, help="max clip length (s)")
    ap.add_argument("--whisper", default="large-v3-turbo", help="Whisper model")
    ap.add_argument("--llm", default="qwen2.5:14b", help="Ollama model")
    ap.add_argument("--language", default=None, help="e.g. en (auto-detect if omitted)")
    ap.add_argument("--no-vertical", action="store_true")
    ap.add_argument("--no-captions", action="store_true")
    a = ap.parse_args()

    video = Path(a.video)
    if not video.exists():
        sys.exit(f"Video not found: {video}")
    check_tools()
    outdir = Path(a.out) if a.out else video.with_name(video.stem + "_clips")
    outdir.mkdir(parents=True, exist_ok=True)

    cache = outdir / "transcript.json"
    if cache.exists():
        print("[1/4] Using cached transcript")
        segs = json.loads(cache.read_text(encoding="utf-8"))
    else:
        segs = transcribe(video, a.whisper, a.language)
        cache.write_text(json.dumps(segs, ensure_ascii=False), encoding="utf-8")
    if not segs:
        sys.exit("No speech found in the video.")

    clips = pick_clips(segs, a.llm, a.clips, a.min, a.max)
    if not clips:
        sys.exit("The model didn't find any good clips. Try --min 15 or a different --llm.")

    print(f"[3/4] Rendering {len(clips)} clips ...")
    report = [f"# Clips from {video.name}\n"]
    for i, c in enumerate(clips, 1):
        print(f"  clip {i}: {fmt(c['start'])}-{fmt(c['end'])}  score {c['score']:.0f}  {c.get('title', '')}")
        render(video, c, i, outdir, segs, not a.no_vertical, not a.no_captions)
        report.append(
            f"\n## clip_{i:02d}.mp4 — {c.get('title', '')}\n"
            f"- Time: {fmt(c['start'])} → {fmt(c['end'])} ({c['end'] - c['start']:.0f}s)\n"
            f"- Score: {c['score']:.0f}/10\n- Hook: {c.get('hook', '')}\n- Why: {c.get('reason', '')}\n"
        )
    (outdir / "clips.md").write_text("".join(report), encoding="utf-8")
    print(f"[4/4] Done. Clips saved in: {outdir}")


if __name__ == "__main__":
    main()
