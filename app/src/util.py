"""Small shared helpers (time formatting, CUDA DLL setup, tool checks)."""
import json
import os
import shutil
import sys
from pathlib import Path


def progress(stage, i=None, n=None, msg=""):
    """Machine-readable progress for the desktop app. A no-op in a normal terminal run:
    it prints only when CLIPPER_PROGRESS=1 (set by the app when it starts a job).
    Stages, in order: transcribe, select, copy, edit, frame, broll, render, done."""
    if os.environ.get("CLIPPER_PROGRESS") == "1":
        print("@@PROGRESS " + json.dumps({"stage": stage, "i": i, "n": n, "msg": msg}), flush=True)


def stop(e):
    """End the run on a language model problem. The app also gets it on its own line, to show it with the right buttons."""
    if os.environ.get("CLIPPER_PROGRESS") == "1":
        print("\n@@PROBLEM " + json.dumps({"kind": getattr(e, "kind", ""), "text": str(e)}), flush=True)
    sys.exit(str(e))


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


def probe(path):
    """(width, height, duration_seconds) of a media file via ffprobe."""
    import json
    import subprocess
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    d = json.loads(r.stdout)
    st = (d.get("streams") or [{}])[0]
    return st.get("width"), st.get("height"), float(d.get("format", {}).get("duration", 0))


def has_audio(path):
    import subprocess
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return bool(r.stdout.strip())


def require_ffmpeg():
    if not shutil.which("ffmpeg"):
        if sys.platform == "darwin":
            sys.exit("FFmpeg is missing. Open AfroPlay Clipper again so it can finish setting up.")
        sys.exit("FFmpeg not found. Install it with:  winget install Gyan.FFmpeg  (then reopen the terminal)")
