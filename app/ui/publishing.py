"""Publishing: settings, checks and the schedule flow that ties hosting.py (R2) to buffer.py.

Settings live in config.local.yaml under `publishing` (gitignored, never sent anywhere but
Buffer and Cloudflare). Each clip's posting record lives next to its files in publishing.json.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src import config
from ui import buffer, hosting

# Which video goes where, per the build brief: vertical for TikTok / Instagram, landscape for X.
VIDEO_FOR = {"tiktok": "vertical", "instagram": "vertical", "x": "landscape"}
# Hard limits of each network, in seconds. Posting past these fails at the network.
MAX_SECONDS = {"x": 140, "instagram": 900, "tiktok": 600}
MIN_SECONDS = {"instagram": 5, "tiktok": 3}
MAX_MB = {"instagram": 300, "tiktok": 1024, "x": 512}
NETWORK_NAMES = {"x": "X", "instagram": "Instagram", "tiktok": "TikTok"}


class PublishError(Exception):
    pass


# ------------------------------------------------------------------ settings
def read():
    return config.read_local().get("publishing") or {}


def update(change):
    def f(d):
        change(d.setdefault("publishing", {}))
    return config.update_local(f).get("publishing") or {}


def view():
    """What the screen may see. Secrets never leave: only the last 4 characters of each."""
    p = read()
    r2 = p.get("r2") or {}
    key = p.get("buffer_key") or ""
    return {
        "buffer": {"connected": bool(key), "key_tail": key[-4:], "organization": p.get("organization") or {},
                   "channels": p.get("channels_list") or [], "mapping": p.get("mapping") or {}},
        "r2": {"configured": hosting.configured(r2),
               "account_id": r2.get("account_id", ""), "bucket": r2.get("bucket", ""),
               "public_base": r2.get("public_base", ""), "access_key_id_tail": (r2.get("access_key_id") or "")[-4:],
               "secret_saved": bool(r2.get("secret_access_key"))},
        "ready": {n: is_ready(n, p) for n in buffer.NETWORKS},
    }


def is_ready(network, p=None):
    p = p if p is not None else read()
    return bool(p.get("buffer_key") and (p.get("mapping") or {}).get(network) and hosting.configured(p.get("r2") or {}))


def connect_buffer(key, opener=None):
    """Check the key with Buffer, save it and pick the obvious channel for each network."""
    key = (key or "").strip()
    if not 20 <= len(key) <= 200 or re.search(r"\s", key):
        raise PublishError("That doesn't look like a Buffer key. Copy it again from Buffer, Settings, API.")
    info = buffer.connect(key, opener)
    chans = [{"id": c["id"], "label": c["label"], "network": c["network"],
              "usable": not (c.get("isDisconnected") or c.get("isLocked"))} for c in info["channels"]]

    def f(p):
        p["buffer_key"] = key
        p["organization"] = info["organization"]
        p["channels_list"] = chans
        m = p.setdefault("mapping", {})
        for n in buffer.NETWORKS:
            ids = [c["id"] for c in chans if c["network"] == n and c["usable"]]
            if m.get(n) not in [c["id"] for c in chans]:
                m.pop(n, None)
            if n not in m and len(ids) == 1:
                m[n] = ids[0]
    update(f)
    return view()


def set_mapping(mapping):
    p = read()
    valid = {c["id"]: c["network"] for c in p.get("channels_list") or []}
    clean = {}
    for n, cid in (mapping or {}).items():
        if n in buffer.NETWORKS and cid:
            if valid.get(cid) != n:
                raise PublishError(f"That channel isn't a {NETWORK_NAMES[n]} channel.")
            clean[n] = cid
    update(lambda p: p.update(mapping=clean))
    return view()


def save_r2(values):
    old = read().get("r2") or {}
    new = hosting.clean({**old, **{k: v for k, v in (values or {}).items() if v}})   # blank keeps what is saved
    if not new["public_base"].startswith("https://"):
        raise PublishError("The public link must start with https://")
    update(lambda p: p.update(r2=new))
    return view()


def forget(what):
    def f(p):
        if what == "buffer":
            for k in ("buffer_key", "organization", "channels_list", "mapping"):
                p.pop(k, None)
        elif what == "r2":
            p.pop("r2", None)
    update(f)
    return view()


# ------------------------------------------------------------------ per-clip record
def _record_path(d):
    return Path(d) / "publishing.json"


def load_record(d):
    p = _record_path(d)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except ValueError:
        return {}


def _save_record(d, rec):
    p = _record_path(d)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    tmp.replace(p)


# ------------------------------------------------------------------ checks
def parse_due(s, now=None):
    now = now or datetime.now(timezone.utc)
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        raise PublishError("That date and time isn't valid.")
    if t.tzinfo is None:
        raise PublishError("The time needs a time zone.")
    t = t.astimezone(timezone.utc)
    if t < now + timedelta(minutes=5):
        raise PublishError("Pick a time at least 5 minutes from now.")
    if t > now + timedelta(days=365):
        raise PublishError("Buffer can't schedule more than a year ahead.")
    return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def check_clip(network, seconds, size_bytes):
    """A reason this video can't go to the network, or ''."""
    name = NETWORK_NAMES[network]
    if seconds is not None:
        if seconds > MAX_SECONDS[network]:
            return f"{name} takes videos up to {MAX_SECONDS[network]} seconds. This one is {round(seconds)}."
        if seconds < MIN_SECONDS.get(network, 0):
            return f"{name} needs at least {MIN_SECONDS[network]} seconds."
    if size_bytes and size_bytes > MAX_MB[network] * 1024 * 1024:
        return f"{name} takes files up to {MAX_MB[network]} MB. This one is {round(size_bytes / 1048576)} MB."
    return ""


# ------------------------------------------------------------------ the flow
def schedule(d, eid, clip_n, seconds, items, confirmed, opener=None, uploader=None, video=None, label=None, progress=None):
    """Send one clip to Buffer for each requested network.

    items: [{network, text, mode: "draft"|"queue"|"schedule", due_at}]. Each network is independent: one
    failing doesn't stop the others. Returns {network: {ok, ...} or {ok: False, error}}.
    video: a video file chosen from the PC, sent to every network as is (instead of the clip's own
    vertical/landscape files); label names its record in publishing.json.
    progress: optional callable(fraction 0..1, message) so a screen can show a bar.
    """
    report = progress or (lambda frac, msg: None)
    if not confirmed:
        raise PublishError("Tick the box to confirm the text is checked first.")
    p = read()
    key, org = p.get("buffer_key"), (p.get("organization") or {}).get("id")
    if not key or not org:
        raise PublishError("Connect Buffer first (Publishing page).")
    if not hosting.configured(p.get("r2") or {}):
        raise PublishError("Set up video hosting first (Publishing page).")
    rec = load_record(d)
    key_clip = label or f"clip_{clip_n:02d}"
    out, hosted = {}, {}
    upload = uploader or hosting.upload
    items = [it for it in items if it.get("network") in buffer.NETWORKS]
    total = max(len(items), 1)
    for idx, it in enumerate(items):
        n = it.get("network")
        name = NETWORK_NAMES[n]

        def tick(inner, msg, idx=idx):          # inner: 0..1 progress within this network
            report((idx + inner) / total, msg)
        try:
            tick(0.02, f"Checking {name}")
            cid = (p.get("mapping") or {}).get(n)
            if not cid:
                raise PublishError(f"No {NETWORK_NAMES[n]} channel chosen on the Publishing page.")
            text = str(it.get("text") or "").strip()
            if not text:
                raise PublishError("There is no post text.")
            mode = it.get("mode") if it.get("mode") in ("queue", "schedule") else "draft"
            draft, queue = mode == "draft", mode == "queue"
            due = parse_due(it.get("due_at")) if mode == "schedule" else None
            want = it.get("video")                      # the user's choice: "vertical" or "landscape"
            kind = "own" if video else (want if want in ("vertical", "landscape") else VIDEO_FOR[n])
            f = Path(video) if video else Path(d) / f"{key_clip}_{kind}.mp4"
            if not f.is_file():
                raise PublishError(f"{f.name} hasn't been made." if not video else f"{f.name} is missing.")
            bad = check_clip(n, seconds, f.stat().st_size)
            if bad:
                raise PublishError(bad)
            if not draft and buffer.scheduled_count(key, org, cid, opener) >= buffer.FREE_PLAN_QUEUE:
                raise PublishError(f"Buffer's free plan holds {buffer.FREE_PLAN_QUEUE} scheduled posts per channel and this one is full.")
            if kind not in hosted:
                size, sent = max(f.stat().st_size, 1), [0]

                def on_bytes(n_bytes, size=size, sent=sent):
                    sent[0] += n_bytes
                    tick(0.1 + 0.7 * min(sent[0] / size, 1), f"Uploading the video ({min(round(sent[0] * 100 / size), 100)}%)")
                tick(0.1, "Uploading the video")
                hosted[kind] = upload(p["r2"], f, re.sub(r"[^A-Za-z0-9._-]+", "_", f"{eid}/{f.stem}-{int(f.stat().st_mtime)}.mp4"), on_bytes=on_bytes)
            tick(0.85, f"Sending to {name} in Buffer")
            post = buffer.create_post(key, cid, n, text, hosted[kind], due, draft, opener, queue=queue)
            out[n] = {"ok": True, "draft": draft, "queued": queue, "id": post.get("id"), "status": post.get("status"),
                      "due_at": due or (None if draft else post.get("dueAt")),    # for the queue, Buffer picks the time
                      "video": hosted[kind], "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            rec.setdefault(key_clip, {})[n] = out[n]
            tick(1, f"{name} done")
        except (PublishError, buffer.BufferError, hosting.HostingError) as e:
            out[n] = {"ok": False, "error": str(e)}
    _save_record(d, rec)
    report(1, "Done")
    return out
