"""Turns a clip's copy file (clip_XX_copy.md) into ready-to-share text for each platform.

Works for copy files from before Instagram and YouTube Shorts were added: those platforms then
get text derived from the TikTok caption / the clip title, and are marked "derived" so the
screen can say so.
"""
import re

# Character limits shown as a guide next to each box. Platforms change these; they are hints only.
LIMITS = {"tiktok": 2200, "instagram": 2200, "x": 280, "linkedin": 3000, "youtube_title": 100, "youtube_description": 5000}


def sections(md):
    """{heading: body} for every '## ' section, in order."""
    out, cur, buf = {}, None, []
    for line in md.splitlines():
        m = re.match(r"^##\s+(.*\S)\s*$", line)
        if m:
            if cur is not None:
                out[cur] = "\n".join(buf).strip()
            cur, buf = m.group(1), []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = "\n".join(buf).strip()
    return out


def _bullets(body, checkbox=False):
    pat = r"^-\s+\[[ xX]\]\s+(.*\S)\s*$" if checkbox else r"^-\s+(.*\S)\s*$"
    return [m.group(1) for line in body.splitlines() if (m := re.match(pat, line))]


def _strip_counter(body):
    """Drop the '_112/280 characters_' line the copy file adds under X posts."""
    return re.sub(r"\n*_\d+/\d+ characters_\s*$", "", body).strip()


def _with_shorts(text):
    return text if re.search(r"#shorts\b", text, re.I) else (text + " #Shorts").strip()


def parse(md, clip_title=""):
    """Per-platform text, the warnings and the verify checklist for one clip."""
    sec = sections(md or "")
    tiktok = sec.get("TikTok", "")
    out = {"limits": LIMITS, "derived": []}
    out["tiktok"] = tiktok
    if "Instagram Reels" in sec:
        out["instagram"] = sec["Instagram Reels"]
    else:
        out["instagram"] = tiktok
        if tiktok:
            out["derived"].append("instagram")
    out["x"] = [_strip_counter(b) for h, b in sec.items() if h.startswith("X option")]
    out["linkedin"] = next((b for h, b in sec.items() if h.startswith("LinkedIn")), "")
    yt = sec.get("YouTube Shorts")
    if yt is not None:
        m = re.match(r"^Title:\s*(.*?)\s*\n+Description:\s*\n?(.*)$", yt, re.S)
        out["youtube"] = {"title": m.group(1) if m else "", "description": m.group(2).strip() if m else yt}
    else:
        title = re.sub(r"\s+", " ", clip_title or "").strip()
        out["youtube"] = {"title": title[:100].rsplit(" ", 1)[0] if len(title) > 100 else title,
                          "description": _with_shorts(tiktok)}
        if tiktok:
            out["derived"].append("youtube")
    only = [p.strip() for p in sec.get("Platforms", "").split(",") if p.strip()]
    out["platforms"] = only or ["tiktok", "instagram", "x", "linkedin", "youtube"]
    out["derived"] = [p for p in out["derived"] if p in out["platforms"]]
    out["warnings"] = _bullets(sec.get("Needs attention", ""))
    out["verify"] = _bullets(sec.get("Verify before posting", ""), checkbox=True)
    return out


def add_credit(out, credit):
    """Make sure every post carries the music credit. Posts written before credits existed get it here,
    without changing the copy file. If it would push an X post over the limit, a warning says so."""
    if not credit:
        return out

    def put(text):
        return text if not text or credit.lower() in text.lower() else f"{text.rstrip()}\n\n{credit}"
    for k in ("tiktok", "instagram", "linkedin"):
        out[k] = put(out[k])
    out["youtube"]["description"] = put(out["youtube"]["description"])
    out["x"] = [put(t) for t in out["x"]]
    long = [i for i, t in enumerate(out["x"], 1) if len(t) > LIMITS["x"]]
    if long:
        out["warnings"].append(f"X option {' and '.join(map(str, long))}: over {LIMITS['x']} characters with the music credit. Shorten the text and keep the credit.")
    return out
