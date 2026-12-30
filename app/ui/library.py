"""Free music library: searches Openverse (openly licensed audio) and adds tracks to assets/music.

Only the search words are sent, and only when the person presses Search. Results are limited to
licences that allow use in edited, commercial videos: CC0 / public domain (no credit) and CC BY
(credit needed, which the app then writes into the posts).

Without an account Openverse allows about 10 searches a day, so answers are kept for two weeks.
"""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.openverse.org/v1/audio/"
AGENT = "clipper-music-search"
KEEP = 14 * 86400
LICENCES = {"cc0": "CC0", "pdm": "Public domain", "by": "CC BY"}
HOSTS = ("jamendo.com", "freesound.org", "wikimedia.org", "ccmixter.org")      # where Openverse's music files live
MAX_BYTES = 30 * 1024 * 1024
LEFT = {"searches": None, "at": 0}


class LibraryError(Exception):
    pass


def _open(req, timeout):
    try:
        return urllib.request.build_opener(_SafeRedirect).open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            LEFT.update(searches=0, at=time.time())
            raise LibraryError("The free library's daily search limit is used up. It resets tomorrow. Searches you already made still work.")
        raise LibraryError(f"The free library answered with an error ({e.code}). Try again later.")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise LibraryError("Can't reach the free library. Check your internet connection.")


def allowed(url):
    u = urllib.parse.urlparse(str(url or ""))
    host = (u.hostname or "").lower()
    return u.scheme == "https" and u.port in (None, 443) and any(host == h or host.endswith("." + h) for h in HOSTS)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not (allowed(newurl) or newurl.startswith("https://api.openverse.org/")):
            raise LibraryError("That track's file is somewhere this app doesn't download from.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _text(v, n=120):
    return re.sub(r"[\x00-\x1f<>]+", " ", str(v or "")).strip()[:n]


def _row(r):
    """One result, reduced to what the screen needs, or None if it can't be used."""
    lic = str(r.get("license") or "").lower()
    if lic not in LICENCES or not allowed(r.get("url")) or not re.fullmatch(r"[0-9a-f-]{36}", str(r.get("id"))):
        return None
    secs = (r.get("duration") or 0) / 1000
    if secs < 20:
        return None
    title, artist, ver = _text(r.get("title")) or "Untitled", _text(r.get("creator")) or "unknown artist", _text(r.get("license_version"), 8)
    page = str(r.get("foreign_landing_url") or "")
    return {"id": r["id"], "title": title, "artist": artist, "secs": round(secs), "url": r["url"], "licence": f"{LICENCES[lic]} {ver}".strip(),
            "credit": f"Music: {title} by {artist} (CC BY {ver})".replace(" )", ")") if lic == "by" else "",
            "page": page if page.startswith("https://") or page.startswith("http://") else "", "genres": [_text(g, 24) for g in (r.get("genres") or [])[:4]]}


def _cache(folder):
    return Path(folder) / "music_library.json"


def _load(folder):
    try:
        d = json.loads(_cache(folder).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def search(q, cache_dir, no_credit=False):
    q = re.sub(r"\s+", " ", str(q or "")).strip().lower()[:80]
    if len(q) < 2:
        raise LibraryError("Type what you're after, for example piano or ambient.")
    key, d = f"{q}|{int(bool(no_credit))}", _load(cache_dir)
    hit = d.get(key)
    if hit and time.time() - hit["at"] < KEEP:
        return {"results": hit["results"], "saved": True, "left": LEFT["searches"]}
    url = API + "?" + urllib.parse.urlencode({"q": q, "category": "music", "page_size": 20, "license": "cc0,pdm" if no_credit else "cc0,pdm,by"})
    with _open(urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/json"}), 20) as r:
        left = r.headers.get("x-ratelimit-available-anon_search")
        body = r.read(4_000_000)
    if left and left.isdigit():
        LEFT.update(searches=int(left), at=time.time())
    try:
        rows = [x for x in (_row(i) for i in json.loads(body).get("results", []) if isinstance(i, dict)) if x]
    except (ValueError, AttributeError):
        raise LibraryError("The free library sent an answer this app can't read.")
    d = {k: v for k, v in d.items() if time.time() - v.get("at", 0) < KEEP}
    d[key] = {"at": time.time(), "results": rows}
    Path(cache_dir).mkdir(parents=True, exist_ok=True)
    _cache(cache_dir).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return {"results": rows, "saved": False, "left": LEFT["searches"]}


def find(track_id, cache_dir):
    """A track from an earlier search. Only those can be added, so nothing else can be downloaded."""
    for v in _load(cache_dir).values():
        for r in v.get("results", []):
            if r.get("id") == track_id:
                return r
    raise LibraryError("Search for that track again, then add it.")


def download(row, folder):
    """Save one track into the user's music folder. Returns the file name."""
    if not allowed(row["url"]):
        raise LibraryError("That track's file is somewhere this app doesn't download from.")
    with _open(urllib.request.Request(row["url"], headers={"User-Agent": AGENT}), 60) as r:
        kind = (r.headers.get("content-type") or "").lower()
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise LibraryError("That track is too big to add.")
    ext = ".mp3" if data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xfa") else ".ogg" if data[:4] == b"OggS" \
        else ".flac" if data[:4] == b"fLaC" else ".wav" if data[:4] == b"RIFF" else ""
    if not ext:
        raise LibraryError(f"That file isn't music this app can use ({kind or 'unknown type'}).")
    base = re.sub(r"[^\w .-]+", "", f"{row['artist']} - {row['title']}").strip(" .")[:80] or "track"
    p, n = Path(folder) / f"{base}{ext}", 2
    while p.exists():
        p, n = Path(folder) / f"{base} ({n}){ext}", n + 1
    p.write_bytes(data)
    return p.name
