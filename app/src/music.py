"""Which music goes under a clip, and who has to be credited for it.

Two sources, chosen in the Style:
  made    a piece composed for this clip (compose.py): its own seed, nobody to credit
  tracks  the user's files in assets/music, matched by mood and rotated so they don't repeat

What is known about each file (title, artist, mood, credit) is kept in assets/music/music.json.
Whatever is chosen is stored in clip["music"], so re-rendering a clip keeps its music. When a track
needs a credit, postcopy.py writes it into the posts.
"""
import json
import os
import re
from collections import Counter
from pathlib import Path

from .compose import MOODS, write

AUDIO_EXT = {".wav", ".mp3", ".m4a", ".ogg", ".flac"}
INFO = "music.json"
# mood for each kind of clip. A Style with its own clip types says their moods itself.
BY_TYPE = {
    "funny": "playful", "reaction": "energetic", "story": "calm", "opinion": "energetic", "advice": "calm", "emotional": "emotional",
    "skill": "energetic",
}
# next best moods when no track fits; tense is never a stand-in for another mood
NEAR = {
    "calm": ("emotional", "uplifting", "playful"), "uplifting": ("energetic", "calm", "playful"), "emotional": ("calm", "uplifting"),
    "playful": ("uplifting", "energetic", "calm"), "energetic": ("uplifting", "playful", "calm"), "tense": ("emotional", "calm"),
}
WORDS = [  # first guess at a file's mood from its name; people can correct it on the Music page
    ("tense", r"horror|dark|suspens|tense|scary|creepy|thrill|drone"), ("playful", r"fun|happy|quirk|playful|cute|funny|comedy|avocado|ukulele"),
    ("energetic", r"energ|hype|phonk|trap|rock|sport|power|action|workout|drill"), ("uplifting", r"epic|inspir|uplift|motivat|unstoppable|hope|corporate|aurora|success"),
    ("emotional", r"emotion|sad|piano|dramatic|cry|touching|heart"), ("calm", r"calm|ambient|lofi|lo-fi|chill|relax|soft|bed|background|peace"),
]


# ------------------------------------------------------------------ the user's tracks
def guess_mood(name):
    low = name.lower()
    return next((m for m, pat in WORDS if re.search(pat, low)), "calm")


def guess_credit(stem):
    """Credits we can tell are needed from where the file says it came from. Returns (title, artist, credit, where)."""
    m = re.match(r"^(.*?)\s+-\s+(.*?)\s*\(freetouse\.com\)$", stem, re.I)
    if m:
        artist, title = m.group(1).strip(), m.group(2).strip()
        return title, artist, f"Music: {title} by {artist}, freetouse.com/music", "Free To Use: free with this credit. Commercial use needs their paid licence."
    m = re.match(r"^(.*?)\s*\(chosic\.com\)$", stem, re.I)
    if m:
        title = re.sub(r"[-_]+", " ", m.group(1)).strip().title()
        artist = "Alex-Productions" if title.lower().startswith("alex productions") else ""
        title = title[len("Alex Productions"):].strip() if artist else title
        return title, artist, f"Music: {title}{' by ' + artist if artist else ''} (chosic.com)", "From Chosic: check the exact credit on the track's page."
    return re.sub(r"[-_]+", " ", re.sub(r"[-_]\d{4,}$", "", stem)).strip(), "", "", ""


def read_info(folder):
    try:
        d = json.loads((Path(folder) / INFO).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_info(folder, name, **values):
    d = read_info(folder)
    d.setdefault(name, {}).update(values)
    d = {k: v for k, v in d.items() if (Path(folder) / k).exists()}
    tmp = Path(folder) / (INFO + ".tmp")
    tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, Path(folder) / INFO)


def tracks(folder):
    """Every usable file with what is known (or guessed) about it."""
    info, out = read_info(folder), []
    for p in sorted(Path(folder).glob("*")):
        if p.suffix.lower() not in AUDIO_EXT:
            continue
        title, artist, credit, note = guess_credit(p.stem)
        d = info.get(p.name) or {}
        mood = d.get("mood") if d.get("mood") in MOODS else guess_mood(p.name)
        out.append({"file": p.name, "title": d.get("title") or title, "artist": d.get("artist", artist), "mood": mood,
                    "credit": d.get("credit", credit), "note": d.get("note", note), "source": d.get("source", ""), "on": d.get("on", True)})
    return out


def credit_for(folder, name):
    """The credit a finished clip's track needs ('' for made music or when none is needed)."""
    return next((t["credit"] for t in tracks(folder) if t["file"] == name), "") if name else ""


# ------------------------------------------------------------------ choosing
def _used_path(cfg):
    return Path(cfg.paths.cache) / "music_used.json"


def _used(cfg):
    try:
        return Counter(json.loads(_used_path(cfg).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return Counter()


def mood_of(clip, cfg):
    fixed = cfg.sound.get("music_mood", "match")
    return fixed if fixed in MOODS else (cfg.select.get("type_moods") or {}).get(clip.get("clip_type")) or BY_TYPE.get(clip.get("clip_type"), "calm")


def assign(clips, cfg, existing=()):
    """Choose the music for each clip that has none yet. Called before the posts are written, so credits can go in."""
    if not (cfg.sound.enabled and cfg.sound.music):
        return
    folder = cfg.paths.music
    have = [t for t in tracks(folder) if t["on"]]
    use_tracks = cfg.sound.get("music_source", "made") == "tracks" and have
    seen = Counter((c.get("music") or {}).get("file") or (c.get("stage4") or {}).get("music") for c in existing)
    ever = _used(cfg)
    for c in clips:
        if c.get("music"):
            continue
        mood = mood_of(c, cfg)
        old = (c.get("stage4") or {}).get("music")             # a clip from before this existed keeps its track
        t = next((x for x in have if x["file"] == old), None)
        if t is None and not use_tracks:
            c["music"] = {"source": "made", "mood": mood, "seed": int.from_bytes(os.urandom(5), "big")}
            continue
        if t is None:
            order = (mood,) + NEAR[mood]
            pool = next((p for p in ([x for x in have if x["mood"] == m] for m in order) if p), have)
            if all(seen[x["file"]] for x in pool):              # this mood is used up in this video: widen before repeating
                pool = [x for x in have if x["mood"] in order] or pool
            t = min(pool, key=lambda x: (seen[x["file"]], order.index(x["mood"]) if x["mood"] in order else 9, ever[x["file"]], x["file"]))
        seen[t["file"]] += 1
        ever[t["file"]] += 1
        c["music"] = {"source": "track", "mood": t["mood"], "file": t["file"], "credit": t["credit"]}
    try:
        _used_path(cfg).parent.mkdir(parents=True, exist_ok=True)
        _used_path(cfg).write_text(json.dumps({k: v for k, v in ever.items() if k}), encoding="utf-8")
    except OSError:
        pass


def file_for(clip, idx, total, outdir, cfg):
    """The audio file to mix under this clip (composed now if it is made music), or None."""
    m = clip.get("music") or {}
    if m.get("source") == "track":
        p = Path(cfg.paths.music) / m["file"]
        if p.is_file():
            return p
        print(f"  the track {m['file']} is gone: composing music for this clip instead")
        m = clip["music"] = {"source": "made", "mood": m.get("mood", "calm"), "seed": int.from_bytes(os.urandom(5), "big")}
    if m.get("source") != "made":
        return None
    folder = Path(outdir) / "music"
    folder.mkdir(exist_ok=True)
    return Path(write(folder / f"clip_{idx:02d}_music.wav", m.get("mood", "calm"), total, m.get("seed", 1)))


def describe(clip):
    m = clip.get("music") or {}
    if m.get("source") == "made":
        return f"made for this clip ({MOODS.get(m.get('mood'), 'Calm').lower()})"
    return m.get("file")
