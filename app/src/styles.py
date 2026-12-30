"""Styles: who the clips are for, what to look for, how they look and how the posts sound.

A Style is a small YAML file. Ready-made ones are in styles/, a user's own are in styles/custom/
(not tracked by Git). apply() lays a Style over the loaded config, so the rest of the pipeline
keeps reading cfg.brand, cfg.select, cfg.copy and so on. A run keeps a copy of the Style it used
in <episode>/style.json, so clips added later match even if the Style was edited or deleted.

Styles can come from other people, so clean() rebuilds every Style from known fields only, with
limits on every value. Nothing in a Style can name a file, a web address or a command.
"""
import json
import re
from pathlib import Path

import yaml

CODE_ROOT = Path(__file__).resolve().parent.parent
BUILTIN = CODE_ROOT / "styles"
PLATFORMS = ("tiktok", "instagram", "x", "linkedin", "youtube")
FONTS = ("Arial Black", "Arial", "Impact", "Segoe UI Black", "Segoe UI", "Bahnschrift", "Verdana",
         "Trebuchet MS", "Georgia", "Comic Sans MS", "Consolas")       # all come with Windows
SIZES = {"small": 0.8, "medium": 1.0, "large": 1.25}
POSITIONS = {"bottom": None, "middle": {"vertical": 0.42, "landscape": 0.40}}
CAPTION_STYLES = ("outline", "box")
MUSIC_SOURCES = ("made", "tracks")
MUSIC_MOODS = ("match", "calm", "uplifting", "emotional", "playful", "energetic", "tense")

DEFAULTS = {
    "name": "My style", "description": "",
    "look": {"accent": "#FFD400", "dark": "#101010", "text": "#FFFFFF", "font": "Arial Black", "caption_size": "medium",
             "caption_position": "bottom", "caption_style": "outline", "uppercase": True, "words_per_line": 3,
             "word_highlight": True, "popups": True, "progress_bar": False, "name_tag": True, "teaser": True,
             "broll": False, "music": True, "music_source": "made", "music_mood": "match", "sound_effects": True},
    "content": {"about": "", "look_for": "", "avoid": "", "min_len": 20, "typical_max": 60, "max_len": 120, "max_clips": 8,
                "loud_moments": False},
    "voice": {"brand": "", "show": "", "host": "", "x_handle": "", "tone": "", "language": "", "emoji": False,
              "signoff": "", "strict_claims": False, "hashtags": []},
    "platforms": ["tiktok", "instagram", "youtube"],
}
BRIEF_TONE = "short, natural sentences. A punchy first line. Sounds like a real person who loves the video, not a company."


class StyleError(Exception):
    pass


# ------------------------------------------------------------------ cleaning
def _text(v, limit, lines=False):
    if isinstance(v, (list, tuple)):              # models like to return lists: one item per line
        v = "\n".join("- " + str(x).strip().lstrip("-• ").strip() for x in v if str(x).strip())
    s = str(v if v is not None else "")
    s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", s).strip()
    if not lines:
        s = re.sub(r"\s+", " ", s)
    return s[:limit].strip()


def _colour(v, default):
    s = str(v or "").strip()
    if re.fullmatch(r"#?[0-9a-fA-F]{3}", s):
        s = "".join(ch * 2 for ch in s.lstrip("#"))
    return "#" + s.lstrip("#").upper() if re.fullmatch(r"#?[0-9a-fA-F]{6}", s) else default


def _number(v, lo, hi, default):
    try:
        return int(min(hi, max(lo, round(float(v)))))
    except (TypeError, ValueError, OverflowError):
        return default


def _choice(v, allowed, default):
    return next((a for a in allowed if str(v).strip().lower() == a.lower()), default)


def _flag(v, default):
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes", "on", "1")
    return default if v is None else bool(v)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:40] or "style"


def clean(raw):
    """A complete, safe Style built from whatever was given. Unknown fields are dropped."""
    raw = raw if isinstance(raw, dict) else {}

    def part(k):
        return raw.get(k) if isinstance(raw.get(k), dict) else {}
    L, C, V, D = part("look"), part("content"), part("voice"), DEFAULTS
    out = {"name": _text(raw.get("name"), 40) or D["name"], "description": _text(raw.get("description"), 160)}
    d = D["look"]
    out["look"] = {
        "accent": _colour(L.get("accent"), d["accent"]), "dark": _colour(L.get("dark"), d["dark"]), "text": _colour(L.get("text"), d["text"]),
        "font": _choice(L.get("font"), FONTS, d["font"]), "caption_size": _choice(L.get("caption_size"), SIZES, d["caption_size"]),
        "caption_position": _choice(L.get("caption_position"), POSITIONS, d["caption_position"]),
        "caption_style": _choice(L.get("caption_style"), CAPTION_STYLES, d["caption_style"]),
        "music_source": _choice(L.get("music_source"), MUSIC_SOURCES, d["music_source"]),
        "music_mood": _choice(L.get("music_mood"), MUSIC_MOODS, d["music_mood"]),
        "words_per_line": _number(L.get("words_per_line"), 1, 6, d["words_per_line"]),
        **{k: _flag(L.get(k), d[k]) for k in ("uppercase", "word_highlight", "popups", "progress_bar", "name_tag", "teaser",
                                              "broll", "music", "sound_effects")}}
    d = D["content"]
    lo = _number(C.get("min_len"), 8, 120, d["min_len"])
    hi = max(_number(C.get("max_len"), 15, 180, d["max_len"]), lo + 5)
    out["content"] = {
        "about": _text(C.get("about"), 300), "look_for": _text(C.get("look_for"), 900, True), "avoid": _text(C.get("avoid"), 600, True),
        "min_len": lo, "max_len": hi, "typical_max": min(hi, max(lo, _number(C.get("typical_max"), 10, 180, d["typical_max"]))),
        "max_clips": _number(C.get("max_clips"), 1, 30, d["max_clips"]), "loud_moments": _flag(C.get("loud_moments"), False)}
    tags = V.get("hashtags") or []
    tags = re.split(r"[\s,]+", tags) if isinstance(tags, str) else tags if isinstance(tags, list) else []
    tags = [t for t in (re.sub(r"[^\w]", "", str(t))[:40] for t in tags) if t]
    handle = re.sub(r"[^A-Za-z0-9_]", "", str(V.get("x_handle") or ""))[:30]
    out["voice"] = {
        **{k: _text(V.get(k), 60) for k in ("brand", "show", "host", "language")}, "x_handle": "@" + handle if handle else "",
        "tone": _text(V.get("tone"), 400), "signoff": _text(V.get("signoff"), 60), "emoji": _flag(V.get("emoji"), False),
        "strict_claims": _flag(V.get("strict_claims"), False), "hashtags": tags[:5]}
    want = raw.get("platforms")
    want = [str(p).strip().lower() for p in want] if isinstance(want, list) else D["platforms"]
    out["platforms"] = [p for p in PLATFORMS if p in want] or list(D["platforms"])
    return out


# ------------------------------------------------------------------ files
def custom_dir():
    from . import config
    return Path(config.ROOT) / "styles" / "custom"


def _read(path):
    try:
        d = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise StyleError(f"That Style can't be read ({type(e).__name__}).")
    if not isinstance(d, dict):
        raise StyleError("That isn't a Style file.")
    return d


def _finish(d, sid, builtin):
    """Ready-made Styles may carry extra wording (`exact`) that users' and shared ones may not."""
    out = clean(d)
    out.update(id=sid, builtin=builtin)
    if builtin and isinstance(d.get("exact"), dict):
        out["exact"] = d["exact"]
    return out


def get(sid):
    """A Style by id, or from a run's style.json."""
    p = Path(str(sid))
    if p.name == "style.json" and p.is_file():
        d = _read(p)
        original = d.get("id") if d.get("builtin") else None
        if original and (BUILTIN / f"{slug(original)}.yaml").is_file():
            d["exact"] = _read(BUILTIN / f"{slug(original)}.yaml").get("exact")
        return _finish(d, _text(d.get("id"), 60) or "style", bool(original))
    name = str(sid or "")
    if re.fullmatch(r"my-[a-z0-9-]{1,60}", name) and (custom_dir() / f"{name}.yaml").is_file():
        return _finish(_read(custom_dir() / f"{name}.yaml"), name, False)
    if re.fullmatch(r"[a-z0-9-]{1,60}", name) and (BUILTIN / f"{name}.yaml").is_file():
        return _finish(_read(BUILTIN / f"{name}.yaml"), name, True)
    raise StyleError(f"The Style '{_text(name, 60)}' isn't here any more. Choose another one.")


def list_all():
    out = []
    for d in (custom_dir(), BUILTIN):
        for p in sorted(d.glob("*.yaml")) if d.is_dir() else []:
            try:
                out.append(get(p.stem))
            except StyleError:
                continue
    order = {"clean": 0, "podcast": 1, "streamer": 2, "talks": 3}
    return sorted(out, key=lambda s: (s["builtin"], order.get(s["id"], 9), s["name"].lower()))


def save(raw, sid=None):
    """Save a user's Style. A new one gets a free id; ready-made Styles are never overwritten."""
    s = clean(raw)
    folder = custom_dir()
    folder.mkdir(parents=True, exist_ok=True)
    if not (sid and re.fullmatch(r"my-[a-z0-9-]{1,60}", sid) and (folder / f"{sid}.yaml").is_file()):
        base = sid = "my-" + slug(s["name"])
        n = 2
        while (folder / f"{sid}.yaml").exists():
            sid, n = f"{base}-{n}", n + 1
    tmp = folder / f"{sid}.yaml.tmp"
    tmp.write_text(yaml.safe_dump(s, sort_keys=False, allow_unicode=True), encoding="utf-8")
    tmp.replace(folder / f"{sid}.yaml")
    return get(sid)


def delete(sid):
    p = custom_dir() / f"{sid}.yaml"
    if not re.fullmatch(r"my-[a-z0-9-]{1,60}", str(sid)) or not p.is_file():
        raise StyleError("Only your own Styles can be deleted.")
    p.unlink()


def snapshot(style, folder):
    """Keep the Style a run used next to its clips."""
    keep = {k: v for k, v in style.items() if k != "exact"}
    (Path(folder) / "style.json").write_text(json.dumps(keep, indent=1, ensure_ascii=False), encoding="utf-8")


# ------------------------------------------------------------------ onto the config
def apply(data, style):
    """Lay a Style over plain config data (before command-line overrides)."""
    L, C, V, X = style["look"], style["content"], style["voice"], style.get("exact") or {}

    def sec(k):
        if not isinstance(data.get(k), dict):
            data[k] = {}
        return data[k]
    sec("brand").update(accent=L["accent"], dark=L["dark"], text=L["text"], font=L["font"], uppercase=L["uppercase"],
                        caption_box=L["caption_style"] == "box")
    sec("graphics").update(word_highlight=L["word_highlight"], progress_bar=L["progress_bar"], lower_third=L["name_tag"])
    sec("edit").update(popups=L["popups"], flash_forward=L["teaser"])
    if not L["broll"]:
        sec("broll")["enabled"] = False
    snd = sec("sound")
    snd["music"], snd["sfx"] = bool(snd.get("music", True) and L["music"]), bool(snd.get("sfx", True) and L["sound_effects"])
    snd["music_source"], snd["music_mood"] = L["music_source"], L["music_mood"]
    for fmt, extra in (("vertical", 0), ("landscape", 2)):
        f = sec("render").setdefault(fmt, {})
        f["words_per_line"] = min(8, L["words_per_line"] + extra)
        f["caption_size"] = round(f.get("caption_size", 0.045) * SIZES[L["caption_size"]], 4)
        if POSITIONS[L["caption_position"]]:
            f["caption_margin"] = POSITIONS[L["caption_position"]][fmt]
    sel = sec("select")
    sel.update(min_len=C["min_len"], max_len=C["max_len"], typical_max=C["typical_max"], max_clips=C["max_clips"], overlap=C["max_len"])
    sel["types"] = {t["id"]: t["label"] for t in X.get("types", GENERIC_TYPES)}
    sel["audiences"] = {a["id"]: a["label"] for a in X.get("audiences", [])}
    sel["type_moods"] = {t["id"]: t["mood"] for t in X.get("types", []) if t.get("mood")}
    cp = sec("copy")
    cp.update(brand=V["brand"], show=V["show"], host=V["host"], x_handle=V["x_handle"], signoff=V["signoff"], emoji=V["emoji"],
              strict_claims=V["strict_claims"], platforms=list(style["platforms"]), always_tags=list(V["hashtags"]),
              linkedin_link_line=X.get("linkedin_link_line", ""), linkedin_heading=X.get("linkedin_heading", "LinkedIn"))
    data["style"] = style
    return data


GENERIC_TYPES = [
    {"id": "funny", "label": "Funny", "hint": "a joke, a roast, something going wrong"},
    {"id": "reaction", "label": "Big reaction", "hint": "shock, hype, rage, laughter"},
    {"id": "story", "label": "Story", "hint": "something that happened, with a beginning and an end"},
    {"id": "opinion", "label": "Strong opinion", "hint": "a hot take, a disagreement, an argument"},
    {"id": "advice", "label": "Advice", "hint": "a lesson, a tip, an explanation"},
    {"id": "emotional", "label": "Emotional", "hint": "honesty, vulnerability, something moving"},
    {"id": "skill", "label": "Skill", "hint": "an impressive play, trick or performance"},
]


# ------------------------------------------------------------------ wording for the prompts
def of(cfg):
    return cfg.get("style") if isinstance(cfg.get("style"), dict) else {}


def exact(cfg, key, default=""):
    """Fixed wording a ready-made Style brings along (so its prompts never change), else the default."""
    return (of(cfg).get("exact") or {}).get(key, default)


def where(cfg):
    """'the show X', 'the channel Y' or '' (a ready-made Style may bring its own phrase)."""
    given = exact(cfg, "show_phrase")
    if given:
        return given
    v = of(cfg).get("voice") or {}
    if v.get("show"):
        return f"the show {v['show']}"
    return f"the channel {v['brand']}" if v.get("brand") else ""


def guide(cfg):
    """The free-text part of a Style, for the prompts: its profile file if it has one, else what to look for."""
    name = exact(cfg, "profile_file")
    if name:
        from .examples import read_profile
        return read_profile(CODE_ROOT / Path(name).name)
    c = of(cfg).get("content") or {}
    out = []
    if c.get("about"):
        out.append("The video: " + c["about"])
    if c.get("look_for"):
        out.append("LOOK FOR:\n" + c["look_for"])
    if c.get("avoid"):
        out.append("AVOID:\n" + c["avoid"])
    return "\n\n".join(out)


def guide_title(cfg):
    return "BRAND PROFILE" if exact(cfg, "profile_file") else "STYLE GUIDE"


def uses_examples(cfg):
    return bool(exact(cfg, "uses_examples"))


def lengths_hint(cfg):
    """How many ~10-second transcript lines a clip spans, e.g. (4, 9) for 40-90 seconds."""
    lo = max(1, int(cfg.select.min_len // 10))
    return lo, max(lo + 1, int(cfg.select.typical_max // 10))


def public(style):
    """What the app's screens need: the Style without its fixed prompt wording."""
    x = style.get("exact") or {}
    return {**{k: v for k, v in style.items() if k != "exact"},
            "person_label": x.get("person_label", "Person in the video"), "project_label": x.get("project_label", "Show or channel"),
            "locked_wording": bool(x)}


# ------------------------------------------------------------------ "describe it in your own words"
DRAFT = """You set up a video clipping tool from a person's own words. Fill in this JSON. Use only what they ask for; for anything they don't mention pick what suits that kind of video. Never use a real company's or person's brand colours unless they ask.
{
 "name": "2 to 4 words",
 "description": "one short sentence",
 "look": {"text": "#RRGGBB colour of the captions themselves: if they ask for yellow captions, this is yellow", "accent": "#RRGGBB colour of the one word being spoken, clearly different from text", "dark": "#RRGGBB dark outline colour", "font": "one of: %s", "caption_size": "small|medium|large", "caption_position": "bottom|middle", "caption_style": "outline|box", "uppercase": true, "words_per_line": 1-6, "word_highlight": true, "popups": true, "progress_bar": false, "name_tag": true, "teaser": true, "broll": false, "music": true unless they say no music, "music_mood": "match|calm|uplifting|emotional|playful|energetic|tense (match = fits each clip)", "sound_effects": true},
 "content": {"about": "what the videos are, one sentence", "look_for": "3 to 6 short lines, each starting with - , of moments worth clipping", "avoid": "2 to 4 short lines, each starting with - ", "min_len": seconds, "typical_max": seconds, "max_len": seconds, never above 180 and never above what they ask for, "max_clips": 8, "loud_moments": true for streams, gaming, sport and comedy, else false},
 "voice": {"brand": "their channel name or empty", "show": "", "host": "", "x_handle": "", "tone": "how the captions sound, one sentence", "language": "full name of the language for the posts, such as French, only if they name one, else empty", "emoji": false, "signoff": "", "strict_claims": true for business, health, money or news, else false, "hashtags": []},
 "platforms": ["tiktok","instagram","x","linkedin","youtube" - only the ones that fit]
}
Reply with ONLY the JSON object.""" % ", ".join(FONTS)


def _rgb(h):
    return [int(h[i:i + 2], 16) for i in (1, 3, 5)]


def _near(a, b):
    return sum((x - y) ** 2 for x, y in zip(_rgb(a), _rgb(b))) ** 0.5 < 110


def _light(h):
    r, g, b = _rgb(h)
    return 0.3 * r + 0.59 * g + 0.11 * b > 128


def draft(words, llm_cfg):
    """Turn a sentence like "funny gaming moments, yellow captions" into a Style to review."""
    from . import llm
    words = _text(words, 600, True)
    if len(words) < 5:
        raise StyleError("Describe what you want in a sentence or two.")
    got = llm.chat(llm_cfg, [{"role": "system", "content": DRAFT}, {"role": "user", "content": words}], temperature=0.4)
    if not isinstance(got, dict) or not isinstance(got.get("look"), dict):
        raise StyleError("The model didn't return a usable Style. Try describing it another way.")
    s = clean(got)
    c = s["content"]
    c["max_len"] = max(c["min_len"] + 5, min(c["max_len"], c["typical_max"] * 2))     # models often leave the cap at 180
    look = s["look"]
    if _near(look["text"], look["dark"]):           # captions must stand out from their outline or box
        look["dark"] = "#101010" if _light(look["text"]) else "#FFFFFF"
    if _near(look["accent"], look["dark"]) or _near(look["accent"], look["text"]):
        look["accent"] = next(x for x in ("#FFFFFF", "#FFD400", "#FF5A1F", "#1E90FF") if not _near(x, look["dark"]) and not _near(x, look["text"]))
    if "#" not in words and "hashtag" not in words.lower():
        s["voice"]["hashtags"] = []
    return s
