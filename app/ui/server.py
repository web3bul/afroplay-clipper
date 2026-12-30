"""Local web app for the clipper. Listens on 127.0.0.1 only: nothing leaves this PC.

Runs the pipeline (run.py) as a separate process so a job can be cancelled cleanly and a crash
can't take the app down, and reads its progress from the @@PROGRESS lines run.py prints.
One job runs at a time (the GPU can only handle one); the rest wait in a queue.
"""
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from src import compose, config, edition, keyword, llm, mac, music, styles, updater  # noqa: E402
from src import faces  # noqa: E402
from src.util import has_audio, probe  # noqa: E402
from ui import models as feedmod  # noqa: E402
from ui import buffer, hosting, library, publishing, share  # noqa: E402

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
STAGES = [  # key, label shown in the app, weight in the overall percentage
    ("transcribe", "Listen to the episode", 20),
    ("select", "Pick the best moments", 12),
    ("copy", "Write the posts", 10),
    ("edit", "Plan the edits", 5),
    ("frame", "Follow the speakers", 10),
    ("broll", "Make B-roll", 13),
    ("render", "Render the videos", 30),
]
KEYS = [k for k, _, _ in STAGES]
NOISE = re.compile(
    r"^\s*$|^(W0000|I0000|INFO: Created|WARNING: Logging)|inference_feedback|Loading weights|\[transformers\]|"
    r"torchvision|clean_up_tokenization|Token indices|huggingface_hub|warnings\.warn|UserWarning|"
    r"transcribed up to|unauthenticated requests|symlinks")


def cfg():
    return config.load()


def workspace():
    p = Path(cfg().get("ui", {}).get("workspace", "workspace")).expanduser()
    p = p if p.is_absolute() else ROOT / p
    p.mkdir(parents=True, exist_ok=True)
    return p.resolve()


def library_roots():
    out = []
    for p in cfg().get("ui", {}).get("extra_library", []) or []:
        p = Path(p)
        if p.is_dir():
            out.append(p.resolve())
    return out


def slug(s, n=30):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:n] or "episode"


# ---------------------------------------------------------------- jobs
JOBS, PROCS, QUEUE = {}, {}, []
LOCK = threading.Lock()
WORKER = {"thread": None}


def blank_stages():
    return {k: {"state": "pending", "i": None, "n": None, "msg": "", "secs": None} for k in KEYS}


def _close_stage(st):
    """A stage that was running is finished: note how long it took. Pending ones were skipped (saved/cached)."""
    if st["state"] == "active":
        st["state"] = "done"
        st["secs"] = round(time.time() - st.get("t0", time.time()), 1)
    elif st["state"] == "pending":
        st["state"] = "skipped"


def save_job(job):
    if job.get("task"):  # adds clips to an episode: that episode's own job.json stays as it is
        return
    d = Path(job["out"])
    d.mkdir(parents=True, exist_ok=True)
    keep = {k: v for k, v in job.items() if k != "log"}
    (d / "job.json").write_text(json.dumps(keep, indent=1, ensure_ascii=False), encoding="utf-8")


def percent(job):
    total = done = 0.0
    for k, _, w in STAGES:
        st = job["stages"][k]
        total += w
        if st["state"] in ("done", "skipped"):
            done += w
        elif st["state"] == "active" and st["n"]:
            done += w * max(0.0, min(1.0, (st["i"] or 0) / st["n"]))
    return int(round(100 * done / total))


def apply_marker(job, m):
    s = m.get("stage")
    if s == "done":
        for k in KEYS:
            _close_stage(job["stages"][k])
        job["message"] = "Finished"
    elif s in KEYS:
        idx = KEYS.index(s)
        for k in KEYS[:idx]:  # everything before this stage is finished, or was skipped (saved/cached)
            _close_stage(job["stages"][k])
        if job["stages"][s]["state"] != "active":
            job["stages"][s]["t0"] = time.time()
        job["stages"][s].update(state="active", i=m.get("i"), n=m.get("n"), msg=m.get("msg", ""))
        job["message"] = m.get("msg", "")
        if job.get("stage") != s:
            save_job(job)
        job["stage"] = s
    job["percent"] = 100 if s == "done" else percent(job)


def handle_line(job, line):
    line = line.rstrip()
    if line.startswith("@@PROGRESS "):
        try:
            apply_marker(job, json.loads(line[len("@@PROGRESS "):]))
        except ValueError:
            pass
        return
    if line.startswith("@@PROBLEM "):          # a language model problem, already in plain words
        try:
            p = json.loads(line[len("@@PROBLEM "):])
            job["problem"] = {"kind": str(p.get("kind") or ""), "text": str(p.get("text") or "")[:900]}
        except (ValueError, AttributeError):
            pass
        return
    if NOISE.search(line):
        return
    job["log"].append(line)
    del job["log"][:-600]
    with open(Path(job["out"]) / ("keyword.log" if job.get("task") else "job.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_job(job):
    job.update(status="running", started=time.time(), finished=None, stages=blank_stages(), percent=0, message="Starting",
               error=None, problem=None)
    save_job(job)
    cmd = [sys.executable, str(ROOT / "run.py"), job["video"], "--out", job["out"]]
    if job.get("guest"):
        cmd += ["--guest", job["guest"]]
    if job.get("guest_title"):
        cmd += ["--guest-title", job["guest_title"]]
    if job.get("guest_side") in ("left", "right"):
        cmd += ["--guest-side", job["guest_side"]]
    if job.get("tags"):
        cmd += ["--tags", json.dumps(job["tags"], ensure_ascii=False)]
    if job.get("style_file") or job.get("style"):
        cmd += ["--style", job.get("style_file") or job["style"]]
    if job.get("max_clips"):
        cmd += ["--clips", str(job["max_clips"])]
    if job.get("formats"):
        cmd += ["--formats", ",".join(job["formats"])]
    if job.get("crop_bottom"):
        cmd += ["--crop-bottom", str(job["crop_bottom"])]
    if job.get("no_captions"):
        cmd += ["--no-captions"]
    if job.get("skip_llm"):
        cmd += ["--skip-llm"]
    if job.get("keyword"):
        cmd += ["--keyword", job["keyword"]]
        if job.get("at"):
            cmd += ["--at", ",".join(f"{t:.2f}" for t in job["at"])]
        if job.get("ranges"):
            cmd += ["--ranges", ",".join(f"{a:.2f}-{b:.2f}" for a, b in job["ranges"])]
    cmd += ["--mode", job.get("mode") or "offline"]  # fixed when the job was created, not when it starts
    env = dict(os.environ, CLIPPER_PROGRESS="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
               HF_HUB_DISABLE_SYMLINKS_WARNING="1")
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", bufsize=1,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), start_new_session=mac.MAC)
    except OSError as e:
        job.update(status="failed", error=str(e), finished=time.time())
        save_job(job)
        return
    PROCS[job["id"]] = proc
    job["pid"] = proc.pid
    for line in proc.stdout:  # universal newlines: carriage-return progress updates arrive as lines
        handle_line(job, line)
    rc = proc.wait()
    PROCS.pop(job["id"], None)
    job["finished"] = time.time()
    if job.get("cancel"):
        job.update(status="cancelled", message="Cancelled")
    elif rc == 0:
        job.update(status="done", percent=100, message="Finished")
    else:
        tail = [x for x in job["log"] if x.strip()][-6:]
        if job.get("problem"):
            limit = job["problem"]["kind"] == "limit"
            job.update(status="failed", error=job["problem"]["text"],
                       message="The free AI's limit is used up" if limit else "The language model couldn't be used")
        elif job.get("keyword") and any("No new clips were made" in x for x in tail):
            job.update(status="failed", message="No new clips were made",
                       error=next(x for x in tail if "No new clips were made" in x))
        elif any("didn't find any good clips" in x for x in tail):
            job.update(status="failed", message="No clips found in this video",
                       error="The model didn't find a moment that passed the quality checks. This is normal for a short "
                             "or low-energy video. Try a longer episode, or one with a clearer story or claim.")
        else:
            job.update(status="failed", error="\n".join(tail) or f"The pipeline stopped (exit code {rc}).",
                       message="Something went wrong")
    if job["status"] in ("failed", "cancelled"):
        for st in job["stages"].values():
            if st["state"] == "active":
                st["state"] = "failed"
    if job["status"] != "done":
        try:
            llm.unload(cfg().llm)  # make sure the language model gives its memory back
        except Exception:
            pass
    save_job(job)


def worker():
    while True:
        with LOCK:
            job = next((JOBS[i] for i in QUEUE if JOBS[i]["status"] == "queued"), None)
            if job:
                QUEUE.remove(job["id"])
        if not job:
            WORKER["thread"] = None
            return
        run_job(job)


def kick():
    with LOCK:
        if WORKER["thread"] is None or not WORKER["thread"].is_alive():
            WORKER["thread"] = threading.Thread(target=worker, daemon=True)
            WORKER["thread"].start()


def load_history():
    for p in workspace().glob("*/job.json"):
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if j.get("status") in ("running", "queued"):
            j.update(status="interrupted", message="The app was closed while this was running")
        j.setdefault("log", [])
        log = p.parent / "job.log"
        if log.exists():
            j["log"] = log.read_text(encoding="utf-8", errors="replace").splitlines()[-300:]
        JOBS[j["id"]] = j


def public(job, tail=200):
    out = {k: v for k, v in job.items() if k not in ("log", "pid")}
    out["log"] = job["log"][-tail:]
    out["stage_list"] = [{"key": k, "label": lab, **job["stages"][k]} for k, lab, _ in STAGES]
    return out


# ---------------------------------------------------------------- episodes
def episodes():
    """Finished and running work: this app's jobs plus any extra library folders (read-only imports)."""
    out = {}
    for j in JOBS.values():
        if j.get("task"):
            continue
        out[j["id"]] = {"id": j["id"], "title": j["title"], "dir": j["out"], "status": j["status"],
                        "created": j["created"], "job": True}
    for root in library_roots():
        for d in sorted(root.iterdir()):
            if d.is_dir() and (d / "selection.json").exists() and not (d / "job.json").exists():
                eid = "x-" + slug(f"{root.name}-{d.name}", 60)
                out[eid] = {"id": eid, "title": d.name.replace("_", " "), "dir": str(d), "status": "imported",
                            "created": (d / "selection.json").stat().st_mtime, "job": False}
    for e in out.values():
        sel = Path(e["dir"]) / "selection.json"
        try:
            e["clips"] = len(json.loads(sel.read_text(encoding="utf-8"))) if sel.exists() else 0
        except ValueError:
            e["clips"] = 0
    return sorted(out.values(), key=lambda e: -e["created"])


def episode_dir(eid):
    for e in episodes():
        if e["id"] == eid:
            return Path(e["dir"]).resolve()
    raise HTTPException(404, "Episode not found")


def clip_details(d):
    sel = d / "selection.json"
    clips = json.loads(sel.read_text(encoding="utf-8")) if sel.exists() else []
    out = []
    look = episode_cfg(d).select if any(not c.get("type_label") for c in clips) else {}     # older clips have no labels yet
    types, people = look.get("types") or {}, look.get("audiences") or {}
    credits = {t["file"]: t["credit"] for t in music.tracks(cfg().paths.music)}
    for i, c in enumerate(clips, 1):
        files = {f: f"clip_{i:02d}_{f}.mp4" for f in ("vertical", "landscape") if (d / f"clip_{i:02d}_{f}.mp4").exists()}
        copy = d / f"clip_{i:02d}_copy.md"
        copy_md = copy.read_text(encoding="utf-8") if copy.exists() else ""
        m = c.get("music") or {}
        # the track's credit: as chosen when the clip was made, or looked up for clips from before credits existed
        credit = "" if m.get("source") == "made" else m.get("credit") or credits.get(m.get("file") or (c.get("stage4") or {}).get("music"), "")
        out.append({
            "music_credit": credit, "n": i, "title": c.get("title", ""), "start": c.get("start"), "end": c.get("end"),
            "score": c.get("score"), "hook": c.get("hook", ""), "hook_type": c.get("hook_type", ""),
            "clip_type": c.get("clip_type", ""), "type_label": c.get("type_label") or types.get(c.get("clip_type"), ""),
            "audience": c.get("audience", []), "audience_labels": c.get("audience_labels") or [people.get(a, a) for a in c.get("audience", [])], "reason": c.get("reason", ""),
            "warnings": c.get("warnings", []), "files": files,
            "copy": copy_md, "share": share.add_credit(share.parse(copy_md, c.get("title", "")), credit),
            "broll": [{"t": t, "prompt": p, "key": k} for t, p, k in (c.get("stage4") or {}).get("broll", [])],
            "music": (c.get("stage4") or {}).get("music"),
        })
    return out


# ---------------------------------------------------------------- app
def _code_mtime():
    """Newest change time of the Python files this app runs from. The page itself (HTML, JS, CSS) is
    always re-read from disk, but Python code is only read when the app starts."""
    files = [*ROOT.glob("src/*.py"), *ROOT.glob("ui/*.py"), ROOT / "run.py", ROOT / "app.py"]
    return max((f.stat().st_mtime for f in files if f.exists()), default=0.0)


BOOT_MTIME = _code_mtime()
VERSION = str(edition.info().get("version") or "")
UPDATE = {"stage": "idle", "frac": 0.0, "error": "", "checked": 0.0, "checking": False, "info": None}    # stage: idle, downloading, restarting

app = FastAPI(title="AfroPlay Clipper", docs_url=None, redoc_url=None)

LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


@app.middleware("http")
async def protect(request: Request, call_next):
    """Keep other websites from driving this app (matters now that it can hold a Buffer key).

    - Host must be the local address, which blocks DNS-rebinding.
    - A change request (POST/PUT/DELETE) must carry X-Clipper, which a web page on another
      site cannot add without the browser asking this app's permission first.
    - An Origin header, when sent, must be this app itself.
    """
    hostport = request.headers.get("host") or ""
    host = hostport if hostport.endswith("]") else hostport.rsplit(":", 1)[0]
    if host not in LOCAL_HOSTS:
        return JSONResponse({"detail": "Open the app at http://127.0.0.1 only."}, status_code=403)
    origin = request.headers.get("origin")
    if origin and origin.split("://", 1)[-1] != request.headers.get("host"):
        return JSONResponse({"detail": "Blocked: the request came from another website."}, status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-clipper") != "1":
        return JSONResponse({"detail": "Blocked: missing the app's own header. Reload the page."}, status_code=403)
    if UPDATE["stage"] != "idle" and request.method not in ("GET", "HEAD", "OPTIONS"):
        return JSONResponse({"detail": "The app is updating. Wait a moment."}, status_code=409)
    return await call_next(request)


@app.on_event("startup")
def _startup():
    load_history()
    feedmod.configure(workspace())
    feedmod.start_auto_check(prefs)


# ---------------------------------------------------------------- settings: mode, keys, model choice
def _local():
    return config.read_local()


def prefs():
    m = _local().get("models") or {}
    return {"auto_check": bool(m.get("auto_check", True)), "hide_training": bool(m.get("hide_training", True))}


def keys_saved():
    """{provider: last 4 characters}. The keys themselves never leave config.local.yaml."""
    return {p: str(v)[-4:] for p, v in (_local().get("keys") or {}).items() if v}


def online_ready(loc=None):
    loc = loc if loc is not None else _local()
    o = loc.get("online") or {}
    return bool(o.get("provider") and o.get("model") and o.get("base_url")
                and (loc.get("keys") or {}).get(o.get("provider")))


def settings_view():
    c, loc = cfg(), _local()
    o = loc.get("online") or {}
    return {"mode": c.mode, "label": config.describe_llm(c), "local_model": c.llm.local_model,
            "online": {k: o.get(k, "") for k in ("provider", "model", "display")}, "online_ready": online_ready(loc),
            "keys": keys_saved(), "prefs": prefs(), "light": light_view(c)}


SPEECH = {"downloading": "", "error": ""}
FACE_MODEL = faces.MODEL
PICTURES = importlib.util.find_spec("diffusers") is not None      # the image model's software is optional


def speech_ready(model):
    """Is this speech model already on the computer? (Never goes online.)"""
    try:
        from faster_whisper.utils import download_model
        download_model(model, local_files_only=True)
        return True
    except Exception:       # noqa: BLE001 - any failure means it can't be used offline
        return False


SPEECH_SIZE = {"base": "about 150 MB", "small": "about 480 MB", "medium": "about 1.5 GB", "large-v3-turbo": "about 1.6 GB", "large-v3": "about 3 GB"}


def light_view(c):
    """How hard this computer works, and whether the speech and face models it needs are here."""
    m = c.transcribe.model
    return {"on": bool(c.light), "model": m, "size": SPEECH_SIZE.get(m, "a large download"), "ready": FACE_MODEL.is_file() and speech_ready(m), "pictures": PICTURES, "downloading": SPEECH["downloading"] == m, "error": SPEECH["error"]}


async def _json(request: Request):
    try:
        p = await request.json()
    except ValueError:
        raise HTTPException(400, "That request wasn't readable. Try again.")
    if not isinstance(p, dict):
        raise HTTPException(400, "That request wasn't readable. Try again.")
    return p


def _provider(p):
    name = str(p.get("provider") or "")
    if name not in feedmod.KNOWN:
        raise HTTPException(400, "That provider isn't one this app has reviewed.")
    return name


@app.get("/api/settings")
def get_settings():
    return settings_view()


@app.post("/api/settings/mode")
async def set_mode(request: Request):
    mode = str((await _json(request)).get("mode") or "")
    if mode not in ("offline", "online"):
        raise HTTPException(400, "Choose offline or online.")
    if mode == "online" and not online_ready():
        raise HTTPException(400, "Online needs a model and its key first. Open the Models page to choose one.")
    config.update_local(lambda d: d.update(mode=mode))
    return settings_view()


@app.post("/api/settings/light")
async def set_light(request: Request):
    on = bool((await _json(request)).get("on"))
    config.update_local(lambda d: d.update(light=on))
    return settings_view()


@app.post("/api/settings/light/download")
def download_speech():
    """Fetch the speech model (Hugging Face) and the small face model (Google) once. Only runs when the person presses Download."""
    m = light_view(cfg())["model"]
    if SPEECH["downloading"]:
        return settings_view()
    SPEECH.update(downloading=m, error="")

    def go():
        try:
            if not FACE_MODEL.is_file():
                import urllib.request
                FACE_MODEL.parent.mkdir(parents=True, exist_ok=True)
                part = FACE_MODEL.with_suffix(".part")
                urllib.request.urlretrieve(faces.MODEL_URL, part)
                part.replace(FACE_MODEL)
            from faster_whisper.utils import download_model
            download_model(m)
        except Exception as e:      # noqa: BLE001
            SPEECH["error"] = f"The download didn't finish ({type(e).__name__}). Check your internet connection and try again."
        SPEECH["downloading"] = ""
    threading.Thread(target=go, daemon=True).start()
    return settings_view()


@app.post("/api/settings/key")
async def save_key(request: Request):
    p = await _json(request)
    name, key = _provider(p), str(p.get("key") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-.=:+/]{8,512}", key):
        raise HTTPException(400, "That doesn't look like a key. Copy it again from the provider's page, without spaces.")
    config.update_local(lambda d: d.setdefault("keys", {}).update({name: key}))
    return settings_view()


@app.post("/api/settings/key/delete")
async def delete_key(request: Request):
    name = _provider(await _json(request))

    def drop(d):
        d.get("keys", {}).pop(name, None)
        if (d.get("online") or {}).get("provider") == name:
            d["mode"] = "offline"  # can't stay online without the key
    config.update_local(drop)
    return settings_view()


@app.post("/api/settings/prefs")
async def set_prefs(request: Request):
    p = await _json(request)

    def change(d):
        m = d.setdefault("models", {})
        for k in ("auto_check", "hide_training"):
            if k in p:
                m[k] = bool(p[k])
    config.update_local(change)
    return settings_view()


@app.post("/api/settings/online")
async def choose_online(request: Request):
    """Remember which model to use online. The server address comes from the app's own pinned list,
    never from the request, so a key can only ever be sent to the provider's real address."""
    p = await _json(request)
    name, model = _provider(p), str(p.get("model") or "").strip()
    display = str(p.get("display") or model)[:120]
    base = feedmod.provider_api(name)
    if not base:
        raise HTTPException(400, "This provider can't be chosen right now. Check the list first (or its address changed).")
    if not re.fullmatch(r"[A-Za-z0-9_\-.:/@+ ()]{1,200}", model):
        raise HTTPException(400, "Enter the exact model ID, for example llama-3.3-70b or openai/gpt-oss-120b.")
    config.update_local(lambda d: d.update(online={"provider": name, "base_url": base, "model": model, "display": display}))
    return settings_view()


@app.get("/api/models")
def get_models():
    c = cfg()
    return feedmod.view(keys_saved(), prefs()["hide_training"], c.llm.local_model,
                        feedmod.parse_size_b(c.llm.local_model or "") or 14.0)


@app.post("/api/models/refresh")
def refresh_models():
    feedmod.refresh()
    return get_models()


@app.post("/api/models/test")
async def test_model(request: Request):
    """Sends one tiny made-up message (nothing of yours) to check the key and model work."""
    p = await _json(request)
    name, model = _provider(p), str(p.get("model") or "").strip()
    base, key = feedmod.provider_api(name), (_local().get("keys") or {}).get(name)
    if not base:
        raise HTTPException(400, "This provider can't be chosen right now.")
    if not key:
        raise HTTPException(400, "Save the key first.")
    if not model:
        raise HTTPException(400, "Enter the model ID first.")
    c = config.Config({"base_url": base, "model": model, "api_key": key, "temperature": 0.2, "timeout": 60,
                       "online": True, "provider": name, "num_ctx": 8192})
    t0 = time.time()
    try:
        out = llm.chat(c, [{"role": "system", "content": "You are a connection test. Reply with one JSON object only."},
                           {"role": "user", "content": 'Return {"ok": true, "word": "<any single word>"}'}], attempts=2)
    except llm.LLMError as e:
        return {"ok": False, "message": str(e)}
    if not isinstance(out, dict):
        return {"ok": False, "message": "It answered, but not in the format this app needs."}
    return {"ok": True, "seconds": round(time.time() - t0, 1), "message": "Works. The model answered correctly."}


@app.post("/api/models/resolve")
async def resolve_model(request: Request):
    """Finds the provider's exact model IDs that match a name from the list (needs the saved key)."""
    p = await _json(request)
    name, wanted = _provider(p), str(p.get("name") or "")
    base, key = feedmod.provider_api(name), (_local().get("keys") or {}).get(name)
    if not base or not key:
        raise HTTPException(400, "Save the key first.")
    try:
        ids = llm.list_models(base, key)
    except llm.LLMError as e:
        raise HTTPException(400, str(e))
    norm = lambda s: re.sub(r"[^a-z0-9]", "", re.sub(r"\(.*?\)", "", s.lower()))
    w = norm(wanted)
    hits = [i for i in ids if w and (w in norm(i) or norm(i) in w)]
    hits.sort(key=lambda i: abs(len(norm(i)) - len(w)))
    return {"matches": hits[:12], "total": len(ids), "all": ids[:80] if not hits else []}


@app.get("/api/version")
def version():
    """Light check the page repeats: has the app's code changed since this copy started?"""
    return {"restart_needed": UPDATE["stage"] == "idle" and _code_mtime() > BOOT_MTIME + 1, "version": VERSION, "pid": os.getpid(),
            "busy": any(j.get("status") in ("running", "queued") for j in JOBS.values())}


# ---------------------------------------------------------------- updates (public version only)
def _updates_from():
    e = edition.info()
    return str(e.get("updates") or "")


def _check_update():
    try:
        UPDATE["info"], UPDATE["error"] = updater.check(_updates_from(), VERSION), ""
    except updater.UpdateError as e:
        UPDATE["error"] = str(e)
    except Exception:
        UPDATE["error"] = "The update information couldn't be read."
    UPDATE.update(checked=time.time(), checking=False)


def _update_view():
    i = UPDATE["info"]
    return {"on": bool(_updates_from()), "version": VERSION, "stage": UPDATE["stage"], "frac": UPDATE["frac"], "error": UPDATE["error"],
            "checked": UPDATE["checked"], "checking": UPDATE["checking"],
            "available": {"version": i["version"], "notes": [str(n)[:200] for n in (i.get("notes") or [])[:8]],
                          "libraries": bool(i.get("libraries"))} if i else None}


@app.get("/api/update")
def get_update():
    """Is there a newer version? Asks the update page at most every 12 hours. Nothing about you is sent."""
    if _updates_from() and not UPDATE["checking"] and time.time() - UPDATE["checked"] > 12 * 3600:
        UPDATE["checking"] = True
        threading.Thread(target=_check_update, daemon=True).start()
    return {**_update_view(), "result": updater.last_result(ROOT) if _updates_from() else None}


@app.post("/api/update/check")
def check_update():
    if not _updates_from():
        raise HTTPException(400, "This copy doesn't update itself.")
    _check_update()
    return _update_view()


def _busy_with():
    if any(j.get("status") in ("running", "queued") for j in JOBS.values()):
        return "A video is being worked on. Update when it's finished."
    if any(j.get("state") == "running" for j in PUB_JOBS.values()):
        return "A clip is being sent. Update when it's finished."
    if SPEECH["downloading"]:
        return "The speech model is downloading. Update when it's finished."
    return ""


@app.post("/api/update/install")
def install_update():
    i = UPDATE["info"]
    if not i:
        raise HTTPException(400, "There's no update to install.")
    with LOCK:
        why = _busy_with()
        if why:
            raise HTTPException(409, why)
        UPDATE.update(stage="downloading", frac=0.0, error="")

    def work():
        try:
            updater.download(_updates_from(), i, ROOT, lambda f: UPDATE.update(frac=f))
            UPDATE["stage"] = "restarting"
            updater.start(ROOT, os.getpid(), int(cfg().get("ui", {}).get("port", 8765)))
        except Exception as e:
            UPDATE.update(stage="idle", error=str(e) if isinstance(e, updater.UpdateError) else "The update couldn't be installed. Nothing was changed.")
            return
        time.sleep(1.2)                       # let the page see "restarting" before this copy closes
        os._exit(0)
    threading.Thread(target=work, daemon=True).start()
    return _update_view()


@app.get("/api/health")
def health():
    c = cfg()
    out = {"ffmpeg": bool(shutil.which("ffmpeg")), "model": config.describe_llm(c), "mode": c.mode,
           "provider": c.llm.get("provider") or "" if c.mode == "online" else ""}
    try:
        llm.check(c.llm)
        out["llm"] = {"ok": True}
    except llm.LLMError as e:
        out["llm"] = {"ok": False, "error": str(e)}
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=5)
        name, used, total = [x.strip() for x in r.stdout.strip().splitlines()[0].split(",")]
        out["gpu"] = {"name": name, "free_gb": round((int(total) - int(used)) / 1024, 1), "total_gb": round(int(total) / 1024, 1)}
    except Exception:
        out["gpu"] = None
    out["disk_free_gb"] = round(shutil.disk_usage(workspace()).free / 2 ** 30)
    ext = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}
    out["music"] = len([p for p in Path(c.paths.music).glob("*") if p.suffix.lower() in ext])
    out["light"] = bool(c.light)
    out["running"] = any(j["status"] == "running" for j in JOBS.values())
    return out


@app.get("/api/probe")
def probe_video(path: str):
    p = Path(path.strip().strip('"'))
    if not p.is_file() or p.suffix.lower() not in VIDEO_EXT:
        raise HTTPException(400, "That isn't a video file this app can read (mp4, mov, mkv, webm, m4v or avi).")
    try:
        w, h, dur = probe(p)
    except Exception:
        raise HTTPException(400, "Couldn't read that video.")
    return {"path": str(p), "name": p.name, "width": w, "height": h, "duration": dur,
            "size_mb": round(p.stat().st_size / 2 ** 20), "audio": has_audio(p)}


@app.post("/api/pick-file")
def pick_file():
    """Opens the normal Windows file dialog (in its own process) and returns the chosen path."""
    if mac.MAC:
        return {"path": mac.pick_file()}
    script = ("import tkinter as tk\nfrom tkinter import filedialog\nr = tk.Tk(); r.withdraw(); "
              "r.attributes('-topmost', True)\nprint(filedialog.askopenfilename(title='Choose the episode video', "
              "filetypes=[('Video', '*.mp4 *.mov *.mkv *.webm *.m4v *.avi'), ('All files', '*.*')]))")
    r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=900)
    return {"path": os.path.normpath(r.stdout.strip()) if r.stdout.strip() else ""}


@app.put("/api/upload")
async def upload(request: Request, name: str):
    safe = re.sub(r"[^\w.\- ]+", "_", Path(name).name)
    if Path(safe).suffix.lower() not in VIDEO_EXT:
        raise HTTPException(400, "Choose a video file (mp4, mov, mkv, webm, m4v or avi).")
    dest_dir = workspace() / "_uploads"
    dest_dir.mkdir(exist_ok=True)
    dest = dest_dir / f"{int(time.time())}_{safe}"
    with open(dest, "wb") as f:
        async for chunk in request.stream():
            f.write(chunk)
    return {"path": str(dest)}


def _still_testing():
    if edition.over():
        raise HTTPException(403, edition.OVER)


@app.get("/api/edition")
def get_edition():
    """Owner's copy: {"public": false}. Public test version: days left, feedback link, and what setup is still missing."""
    e = edition.status()
    if not e["public"]:
        return e
    loc = _local()
    return {**e, "setup_done": bool(loc.get("setup_done")), "details": {
        "App version": e["version"], **({"macOS": platform.mac_ver()[0]} if mac.MAC else {"Windows": platform.version()}), "Mode": cfg().mode, "Lighter PC": "yes" if cfg().light else "no", "Days left": e["left"]}}


@app.post("/api/edition/setup")
async def finish_setup(request: Request):
    done = bool((await _json(request)).get("done"))
    config.update_local(lambda d: d.update(setup_done=done))
    return get_edition()


@app.post("/api/jobs")
async def create_job(request: Request):
    _still_testing()
    try:
        p = await request.json()
    except ValueError:
        raise HTTPException(400, "That request wasn't readable. Try again.")
    video = Path(str(p.get("video", "")).strip().strip('"'))
    if not video.is_file() or video.suffix.lower() not in VIDEO_EXT:
        raise HTTPException(400, "Choose a video first.")
    title = (p.get("title") or video.stem).strip()
    formats = [f for f in (p.get("formats") or []) if f in ("vertical", "landscape")]
    c = cfg()
    if c.mode == "online" and not online_ready():
        raise HTTPException(400, "Online needs a model and its key. Open the Models page to set them up, or switch to Offline.")
    jid = time.strftime("%Y%m%d-%H%M%S") + "-" + slug(title)
    try:
        style = styles.get(p.get("style") or c.style["id"])
    except styles.StyleError as e:
        raise HTTPException(400, str(e))
    out_dir = workspace() / jid
    out_dir.mkdir(parents=True, exist_ok=True)
    styles.snapshot(style, out_dir)
    job = {
        "mode": c.mode, "model_label": config.describe_llm(c),  # fixed now: switching later doesn't change this job
        "id": jid, "title": title, "video": str(video), "out": str(out_dir),
        "style": style["id"], "style_name": style["name"], "style_file": str(out_dir / "style.json"),
        "guest": (p.get("guest") or "").strip(), "guest_title": (p.get("guest_title") or "").strip(),
        "guest_side": p.get("guest_side") if p.get("guest_side") in ("left", "right") else "",
        "tags": {k: str(v).strip()[:80] for k, v in (p.get("tags") or {}).items()
                 if k in ("guest_x", "guest_linkedin", "project_x", "project_linkedin") and str(v).strip()},
        "max_clips": int(p["max_clips"]) if p.get("max_clips") else None, "formats": formats or None,
        "crop_bottom": float(p["crop_bottom"]) if p.get("crop_bottom") else None,
        "no_captions": bool(p.get("no_captions")), "skip_llm": False,
        "status": "queued", "created": time.time(), "stages": blank_stages(), "percent": 0,
        "message": "Waiting for its turn", "log": [],
    }
    with LOCK:
        JOBS[jid] = job
        QUEUE.append(jid)
    save_job(job)
    kick()
    return {"id": jid}


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    if jid not in JOBS:
        raise HTTPException(404, "Job not found")
    return public(JOBS[jid])


@app.post("/api/jobs/{jid}/retry")
def retry_job(jid: str):
    """Run a stopped episode again with the model chosen now. The saved transcript is reused."""
    _still_testing()
    job = JOBS.get(jid)
    if not job:
        raise HTTPException(404, "Job not found")
    if not Path(job["video"]).is_file():
        raise HTTPException(400, "The video isn't where it was. Put it back, or start a new episode.")
    c = cfg()
    if c.mode == "online" and not online_ready():
        raise HTTPException(400, "Online needs a model and its key. Open the Models page to set them up, or switch to Offline.")
    with LOCK:
        if job.get("task") or job["status"] not in ("failed", "cancelled", "interrupted"):
            raise HTTPException(400, "This episode can't be run again from here.")
        job.pop("cancel", None)
        job.update(status="queued", mode=c.mode, model_label=config.describe_llm(c), stages=blank_stages(), percent=0,
                   started=None, finished=None, error=None, problem=None, message="Waiting for its turn")
        job["log"].append("--- Trying again ---")
        QUEUE.append(jid)
    save_job(job)
    kick()
    return {"id": jid}


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str):
    job = JOBS.get(jid)
    if not job:
        raise HTTPException(404, "Job not found")
    if job["status"] == "queued":
        with LOCK:
            if jid in QUEUE:
                QUEUE.remove(jid)
        job.update(status="cancelled", message="Cancelled", finished=time.time())
        save_job(job)
    elif job["status"] == "running":
        job["cancel"] = True
        proc = PROCS.get(jid)
        if proc and mac.MAC:
            mac.stop_group(proc.pid)
        elif proc:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    return public(job)


@app.get("/api/episodes")
def list_episodes():
    return episodes()


@app.get("/api/episodes/{eid}")
def get_episode(eid: str):
    d = episode_dir(eid)
    meta = next(e for e in episodes() if e["id"] == eid)
    layout = {}
    if (d / "layout.json").exists():
        layout = json.loads((d / "layout.json").read_text(encoding="utf-8"))
    return {**meta, "layout": layout.get("type"), "clip_list": clip_details(d), "style": style_name(d),
            "job": public(JOBS[eid]) if eid in JOBS else None}


def _recycle(path):
    """Move a folder or file to the Windows Recycle Bin, so a delete can be undone from there."""
    path = Path(path)
    if mac.MAC:
        if not mac.trash(path):
            raise HTTPException(500, "The Mac could not move it to the Trash. Close anything using those files and try again.")
        return
    kind = "DeleteDirectory" if path.is_dir() else "DeleteFile"
    ps = ("Add-Type -AssemblyName Microsoft.VisualBasic; "
          f"[Microsoft.VisualBasic.FileIO.FileSystem]::{kind}($env:CLIPPER_DEL, 'OnlyErrorDialogs', 'SendToRecycleBin')")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True,
                       timeout=120, env={**os.environ, "CLIPPER_DEL": str(path)})
    if r.returncode != 0 or path.exists():
        raise HTTPException(500, "Windows could not move it to the Recycle Bin. Close anything using those files and try again.")


@app.delete("/api/episodes/{eid}")
def delete_episode(eid: str):
    """Moves an episode's folder to the Recycle Bin and forgets it. Running work must be cancelled first."""
    d = episode_dir(eid)
    job = JOBS.get(eid)
    if any(j["status"] in ("running", "queued") and (j["id"] == eid or j.get("episode") == eid) for j in JOBS.values()):
        raise HTTPException(400, "This episode is still being made. Cancel it first, then delete it.")
    roots = [workspace(), *library_roots()]
    if d in roots or not any(r in d.parents for r in roots):
        raise HTTPException(400, "That folder can't be deleted from here.")
    removed_source = False
    uploads = workspace() / "_uploads"
    src = Path(job["video"]) if job and job.get("video") else None
    _recycle(d)
    with LOCK:
        JOBS.pop(eid, None)
        if eid in QUEUE:
            QUEUE.remove(eid)
    if src and src.is_file() and uploads in src.resolve().parents:
        still_used = any(j.get("video") == str(src) for j in JOBS.values())
        if not still_used:
            try:
                _recycle(src)
                removed_source = True
            except HTTPException:
                pass
    return {"ok": True, "removed_source": removed_source}


# ---------------------------------------------------------------- music
def _music_dir():
    p = Path(cfg().paths.music)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _music_file(name):
    p = _music_dir() / str(name or "")
    if p.parent != _music_dir() or p.suffix.lower() not in music.AUDIO_EXT or not p.is_file():
        raise HTTPException(404, "That track isn't here.")
    return p


def music_view():
    return {"moods": compose.MOODS, "tracks": music.tracks(_music_dir()), "left": library.LEFT["searches"]}


@app.get("/api/music")
def get_music():
    return music_view()


@app.get("/api/music/sample")
def music_sample(mood: str = "calm", seed: int = 1):
    """A 24-second example of made-for-this-clip music."""
    if mood not in compose.MOODS:
        raise HTTPException(400, "Choose a mood.")
    d = workspace() / "_music"
    d.mkdir(exist_ok=True)
    p = d / f"sample_{mood}.wav"
    compose.write(p, mood, 24.0, abs(seed) % 2 ** 40)
    return FileResponse(p, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.get("/api/music/file/{name}")
def music_file(name: str):
    return FileResponse(_music_file(name), headers={"Cache-Control": "no-cache"})


@app.post("/api/music/track")
async def edit_track(request: Request):
    """Change a track's mood, credit, or whether it may be used."""
    p = await _json(request)
    f, new = _music_file(p.get("file")), {}
    if p.get("mood") in compose.MOODS:
        new["mood"] = p["mood"]
    if "credit" in p:
        new["credit"] = re.sub(r"\s+", " ", str(p["credit"] or "")).strip()[:200]
    if "on" in p:
        new["on"] = bool(p["on"])
    music.save_info(_music_dir(), f.name, **new)
    return music_view()


@app.delete("/api/music/file/{name}")
def delete_track(name: str):
    _recycle(_music_file(name))
    return music_view()


@app.put("/api/music/upload")
async def upload_track(request: Request, name: str):
    safe = re.sub(r"[^\w.\- ()]+", "_", Path(name).name)
    if Path(safe).suffix.lower() not in music.AUDIO_EXT:
        raise HTTPException(400, "Choose a music file (mp3, wav, m4a, ogg or flac).")
    dest = _music_dir() / safe
    if dest.exists():
        raise HTTPException(400, "A track with that name is already here.")
    size, tmp = 0, dest.with_name(dest.name + ".part")
    with open(tmp, "wb") as f:
        async for chunk in request.stream():
            size += len(chunk)
            if size > 100 * 2 ** 20:
                break
            f.write(chunk)
    if size > 100 * 2 ** 20 or not has_audio(tmp):
        tmp.unlink()
        raise HTTPException(400, "That file isn't music this app can play, or it is over 100 MB.")
    tmp.replace(dest)
    return music_view()


def _lib(fn, *a):
    try:
        return fn(*a)
    except library.LibraryError as e:
        raise HTTPException(400, str(e))


@app.get("/api/music/library")
def search_library(q: str = "", free: bool = False):
    return _lib(library.search, q, cfg().paths.cache, free)


@app.post("/api/music/library/add")
def add_from_library(p: dict):
    row = _lib(library.find, str(p.get("id") or ""), cfg().paths.cache)
    if any(t["source"] == row["id"] for t in music.tracks(_music_dir())):
        raise HTTPException(400, "You already added that track.")
    name = _lib(library.download, row, _music_dir())
    if not has_audio(_music_dir() / name):
        (_music_dir() / name).unlink()
        raise HTTPException(400, "That file couldn't be played, so it wasn't added.")
    mood = p.get("mood") if p.get("mood") in compose.MOODS else music.guess_mood(" ".join([row["title"], *row["genres"]]))
    music.save_info(_music_dir(), name, title=row["title"], artist=row["artist"], mood=mood, credit=row["credit"], source=row["id"],
                    note=f"{row['licence']} from the free library" + (". The credit is added to your posts." if row["credit"] else ". No credit needed."))
    return {**music_view(), "added": name}


# ---------------------------------------------------------------- styles
def episode_cfg(d):
    """The settings with the Style this episode was made in."""
    f = d / "style.json"
    try:
        return config.load(None, {"style": str(f) if f.is_file() else cfg().get("legacy_style", "clean")})
    except styles.StyleError:
        return cfg()


def style_name(d):
    f = d / "style.json"
    try:
        return styles.get(str(f))["name"] if f.is_file() else ""
    except styles.StyleError:
        return ""


def _style_call(fn, *a):
    try:
        return fn(*a)
    except styles.StyleError as e:
        raise HTTPException(400, str(e))
    except llm.LLMError as e:
        raise HTTPException(400, f"The language model couldn't do it: {e}")


def styles_view():
    return {"styles": [styles.public(s) for s in styles.list_all()], "default": cfg().style["id"],
            "fonts": list(styles.FONTS), "platforms": list(styles.PLATFORMS), "blank": styles.clean({})}


@app.get("/api/styles")
def get_styles():
    return styles_view()


@app.post("/api/styles")
async def save_style(request: Request):
    """Save a new Style, or changes to one of the user's own. Also used to add one from a file."""
    p = await _json(request)
    if not isinstance(p.get("style"), dict):
        raise HTTPException(400, "That isn't a Style file.")
    s = _style_call(styles.save, p["style"], str(p.get("id") or "") or None)
    return {**styles_view(), "saved": s["id"]}


@app.post("/api/styles/check")
async def check_style(request: Request):
    """A Style from a file, reduced to known, safe values so the editor can show it."""
    s = (await _json(request)).get("style")
    if not isinstance(s, dict) or not isinstance(s.get("look"), dict):
        raise HTTPException(400, "That isn't a Style file.")
    return {"style": styles.clean(s)}


@app.post("/api/styles/default")
async def default_style(request: Request):
    s = _style_call(styles.get, str((await _json(request)).get("id") or ""))
    config.update_local(lambda d: d.update(style=s["id"]))
    return styles_view()


@app.post("/api/styles/draft")
def draft_style(p: dict):
    """Fill in a Style from a description. Nothing is saved: the person reviews it in the editor first."""
    if any(j.get("status") == "running" for j in JOBS.values()) and cfg().mode != "online":
        raise HTTPException(400, "A clip job is using the language model. Try again when it finishes, or fill the Style in by hand.")
    c = cfg()
    try:
        return {"style": _style_call(styles.draft, p.get("text"), c.llm)}
    finally:
        try:
            llm.unload(c.llm)            # hand the graphics card back for the next clip job
        except Exception:                # noqa: BLE001
            pass


@app.delete("/api/styles/{sid}")
def delete_style(sid: str):
    _style_call(styles.delete, sid)
    if (_local().get("style") or "") == sid:
        config.update_local(lambda d: d.pop("style", None))
    return styles_view()


# ---------------------------------------------------------------- keyword clips
def _transcript(d):
    p = d / "transcript.json"
    if not p.is_file():
        raise HTTPException(400, "This episode has no saved transcript, so it can't be searched.")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        raise HTTPException(400, "The saved transcript can't be read.")


def _episode_clips(d):
    sel = d / "selection.json"
    return json.loads(sel.read_text(encoding="utf-8")) if sel.exists() else []


@app.get("/api/episodes/{eid}/search")
def search_episode(eid: str, q: str = ""):
    """Where a word or phrase was said. Plain text matching on the saved transcript: instant, no model."""
    d = episode_dir(eid)
    if not keyword.terms(q):
        raise HTTPException(400, "Type a word or phrase of at least two letters.")
    clips = _episode_clips(d)
    found = keyword.search(_transcript(d), q[:200])
    segs, sc = _transcript(d), episode_cfg(d).select
    for m in found[:60]:
        m["clip"] = keyword.overlapping(m["time"], clips)
        m["suggest"] = keyword.suggest(segs, m["time"], sc)
    return {"mentions": found[:60], "total": len(found), "video_ok": bool(_source_video(eid)),
            "max": keyword.MAX_MOMENTS, "min_len": sc.min_len, "max_len": sc.max_len, "shortest": keyword.MIN_MANUAL}


SOURCES = {}  # episode id -> a video the user chose for an episode the app didn't make


def _source_video(eid):
    path = SOURCES.get(eid) or (JOBS.get(eid) or {}).get("video")
    return Path(path) if path and Path(path).is_file() else None


@app.get("/api/episodes/{eid}/transcript")
def episode_transcript(eid: str):
    return {"lines": keyword.lines(_transcript(episode_dir(eid)))}


@app.post("/api/episodes/{eid}/source")
async def set_source(eid: str, request: Request):
    episode_dir(eid)
    p = Path(str((await _json(request)).get("path") or "").strip().strip('"'))
    if not p.is_file() or p.suffix.lower() not in VIDEO_EXT:
        raise HTTPException(400, "Choose a video file.")
    SOURCES[eid] = str(p)
    return {"ok": True}


@app.get("/api/episodes/{eid}/source")
def episode_source(eid: str):
    """The episode video itself, so a highlighted stretch can be played before clipping it."""
    episode_dir(eid)
    p = _source_video(eid)
    if not p:
        raise HTTPException(404, "The episode video can't be found.")
    return FileResponse(p, headers={"Cache-Control": "no-cache"})  # supports seeking (Range requests)


@app.post("/api/episodes/{eid}/keyword")
async def make_keyword_clips(eid: str, request: Request):
    """Queue a run that adds clips around the chosen mentions to this episode."""
    _still_testing()
    p = await _json(request)
    d = episode_dir(eid)
    q = re.sub(r"\s+", " ", str(p.get("q") or "")).strip()[:200]
    if not keyword.terms(q):
        raise HTTPException(400, "Type a word or phrase first.")
    try:
        at = sorted({round(float(t), 2) for t in (p.get("times") or [])})
        ranges = sorted({(round(float(r[0]), 2), round(float(r[1]), 2)) for r in (p.get("ranges") or [])})
    except (TypeError, ValueError, IndexError, KeyError):
        raise HTTPException(400, "Choose the mentions again.")
    if not at and not ranges:
        raise HTTPException(400, "Tick at least one mention.")
    if len(at) + len(ranges) > keyword.MAX_MOMENTS:
        raise HTTPException(400, f"Choose up to {keyword.MAX_MOMENTS} mentions at a time.")
    segs = _transcript(d)
    for a, b in ranges:
        why = keyword.check_range(segs, a, b, episode_cfg(d).select.max_len)
        if why:
            raise HTTPException(400, why)
    base = JOBS.get(eid) or {}
    video = Path(str(p.get("video") or SOURCES.get(eid) or base.get("video") or "").strip().strip('"'))
    if not video.is_file() or video.suffix.lower() not in VIDEO_EXT:
        raise HTTPException(400, "The episode video can't be found. Choose the video file, then try again.")
    if any(j["status"] in ("running", "queued") and (j.get("episode") == eid or j["id"] == eid) for j in JOBS.values()):
        raise HTTPException(400, "This episode already has a run in progress. Wait for it to finish.")
    c = cfg()
    if c.mode == "online" and not online_ready():
        raise HTTPException(400, "Online needs a model and its key. Open the Models page to set them up, or switch to Offline.")
    formats = base.get("formats") or [f for f in ("vertical", "landscape") if (d / f"clip_01_{f}.mp4").exists()]
    meta = next(e for e in episodes() if e["id"] == eid)
    jid = "kw-" + time.strftime("%Y%m%d-%H%M%S") + "-" + slug(q, 20)
    job = {
        "style": c.get("legacy_style", "clean"),       # only used for episodes from before Styles existed
        "style_file": str(d / "style.json") if (d / "style.json").is_file() else None,
        "id": jid, "task": True, "episode": eid, "keyword": q, "at": at, "ranges": ranges,
        "mode": c.mode, "model_label": config.describe_llm(c),
        "title": f"{meta['title']}: clips about \"{q}\"", "video": str(video), "out": str(d),
        "guest": base.get("guest", ""), "guest_title": base.get("guest_title", ""),
        "guest_side": base.get("guest_side", ""), "tags": base.get("tags") or {},
        "max_clips": None, "formats": formats or None, "crop_bottom": base.get("crop_bottom"),
        "no_captions": bool(base.get("no_captions")), "skip_llm": False,
        "status": "queued", "created": time.time(), "stages": blank_stages(), "percent": 0,
        "message": "Waiting for its turn", "log": [],
    }
    with LOCK:
        JOBS[jid] = job
        QUEUE.append(jid)
    kick()
    return {"id": jid}


@app.post("/api/episodes/{eid}/open")
def open_folder(eid: str):
    if mac.MAC:
        mac.show(episode_dir(eid))
    else:
        os.startfile(str(episode_dir(eid)))  # Windows Explorer
    return {"ok": True}


@app.post("/api/episodes/{eid}/reveal")
async def reveal_file(eid: str, request: Request):
    """Opens Explorer with one of this episode's clip videos selected, ready to drag into an upload page."""
    name = str((await _json(request)).get("file") or "")
    if not re.fullmatch(r"clip_\d\d_(vertical|landscape)\.mp4", name):
        raise HTTPException(400, "That isn't one of this episode's clip videos.")
    p = episode_dir(eid) / name
    if not p.is_file():
        raise HTTPException(404, "That video isn't here.")
    if mac.MAC:
        mac.show(p, select=True)
        return {"ok": True}
    subprocess.Popen(["explorer", f"/select,{os.path.normpath(p)}"])  # Explorer returns 1 even when it works
    return {"ok": True}


# ---------------------------------------------------------------- publishing (Buffer + Cloudflare R2)
def _pub_call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except (publishing.PublishError, buffer.BufferError, hosting.HostingError) as e:
        raise HTTPException(400, str(e))


@app.get("/api/publishing")
def get_publishing():
    return publishing.view()


@app.post("/api/publishing/buffer")
async def pub_connect(request: Request):
    return _pub_call(publishing.connect_buffer, (await _json(request)).get("key"))


@app.post("/api/publishing/buffer/map")
async def pub_map(request: Request):
    return _pub_call(publishing.set_mapping, await _json(request))


@app.post("/api/publishing/r2")
async def pub_r2(request: Request):
    p = await _json(request)
    return _pub_call(publishing.save_r2, {k: str(p.get(k) or "") for k in hosting.FIELDS})


@app.post("/api/publishing/r2/test")
def pub_r2_test():
    steps = hosting.test(publishing.read().get("r2") or {})
    return {"ok": all(ok for _, ok, _ in steps), "steps": [{"step": s, "ok": ok, "detail": d} for s, ok, d in steps]}


@app.post("/api/publishing/forget")
async def pub_forget(request: Request):
    what = str((await _json(request)).get("what") or "")
    if what not in ("buffer", "r2"):
        raise HTTPException(400, "Choose buffer or r2.")
    return publishing.forget(what)


@app.get("/api/episodes/{eid}/publishing")
def get_clip_publishing(eid: str):
    return publishing.load_record(episode_dir(eid))


PUB_JOBS = {}


def _start_pub(fn):
    """Run a send in the background so the screen can show a progress bar. Returns {job: id}."""
    for k in [k for k, j in PUB_JOBS.items() if time.time() - j["t"] > 3600]:
        PUB_JOBS.pop(k, None)                       # forget old finished sends
    jid = os.urandom(6).hex()
    job = PUB_JOBS[jid] = {"state": "running", "frac": 0.0, "msg": "Starting", "result": None, "error": "", "t": time.time()}

    def progress(frac, msg):
        job["frac"], job["msg"] = round(frac, 3), msg

    def run():
        try:
            job["result"] = fn(progress)
            job["state"] = "done"
        except (publishing.PublishError, buffer.BufferError, hosting.HostingError) as e:
            job["error"], job["state"] = str(e), "error"
        except Exception:                           # noqa: BLE001 - never leave the bar spinning
            job["error"], job["state"] = "Something went wrong while sending. Try again.", "error"
    threading.Thread(target=run, daemon=True).start()
    return {"job": jid}


@app.get("/api/publishing/jobs/{jid}")
def pub_job(jid: str):
    j = PUB_JOBS.get(jid)
    if not j:
        raise HTTPException(404, "That send is no longer tracked.")
    return {k: j[k] for k in ("state", "frac", "msg", "result", "error")}


@app.post("/api/episodes/{eid}/publish")
async def publish_clip(eid: str, request: Request):
    p = await _json(request)
    d = episode_dir(eid)
    try:
        n = int(p.get("clip"))
    except (TypeError, ValueError):
        raise HTTPException(400, "Which clip?")
    clip = next((c for c in clip_details(d) if c["n"] == n), None)
    if not clip:
        raise HTTPException(404, "Clip not found.")
    secs = (clip["end"] - clip["start"]) if clip.get("start") is not None and clip.get("end") is not None else None
    items = p.get("items")
    if not isinstance(items, list) or not items:
        raise HTTPException(400, "Choose at least one platform.")
    # no confirmation step for the app's own clips (removed by the owner); the checklist stays in the copy file
    return _start_pub(lambda pr: publishing.schedule(d, eid, n, secs, items[:3], True, progress=pr))


@app.post("/api/publishing/post")
async def publish_video(request: Request):
    """Send any video from this PC (not one of the app's clips) to Buffer."""
    p = await _json(request)
    video = Path(str(p.get("path") or "").strip().strip('"'))
    if not video.is_file():
        raise HTTPException(400, "Choose a video first.")
    if video.suffix.lower() not in (".mp4", ".mov"):
        raise HTTPException(400, "Buffer takes MP4 or MOV videos. Convert this one first.")
    items = p.get("items")
    if not isinstance(items, list) or not items:
        raise HTTPException(400, "Choose at least one platform.")
    try:
        secs = probe(video)[2]
    except Exception:
        raise HTTPException(400, "Couldn't read that video.")
    d = workspace() / "_posts"
    d.mkdir(exist_ok=True)
    label = "video_" + slug(video.stem, 40)
    return _start_pub(lambda pr: publishing.schedule(d, "own", 0, secs, items[:3], bool(p.get("confirmed")),
                                                     video=video, label=label, progress=pr))


@app.get("/media/{eid}/{rel:path}")
def media(eid: str, rel: str):
    d = episode_dir(eid)
    p = (d / rel).resolve()
    if d not in p.parents or not p.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(p, headers={"Cache-Control": "no-cache"})  # supports seeking (Range requests)


class FreshStatic(StaticFiles):
    """The app's own page, script and styles: always re-checked, so an update shows up on reload."""

    def file_response(self, *args, **kwargs):
        r = super().file_response(*args, **kwargs)
        r.headers["Cache-Control"] = "no-cache"
        return r


app.mount("/", FreshStatic(directory=str(Path(__file__).parent / "static"), html=True), name="static")
