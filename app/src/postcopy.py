"""Stage 3: post copy per clip (TikTok, two X options, one LinkedIn post), rules enforced in code.

The LLM drafts; code enforces. After generation:
  - em dashes -> commas, emoji stripped, links stripped, hashtags normalised and capped
  - X: the Style's sign-off added by code (never trusted to the model), 280-char limit
  - LinkedIn: no links in body, "link in comments" line guaranteed
  - AI-sounding phrases and unsupported hard claims ("backed by", "first", "zero fees"...)
    trigger ONE regeneration with feedback. If they survive: unsupported claim sentences are
    removed, phrases are flagged.
  - every claim, number, name and title used goes on a "verify before posting" checklist.
Named postcopy.py, not copy.py, so it never shadows the stdlib `copy` module.
"""
import re
from collections import Counter

from . import llm, styles

# ---------------------------------------------------------------- patterns
EM_DASH = re.compile(r"[ \t]*[—―][ \t]*")
SPACED_DASH = re.compile(r"[ \t]+(?:–|--?)[ \t]+")
EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\U00002190-\U000021FF"
    "\U00002300-\U000023FF\U0000FE00-\U0000FE0F\U0000200D\U000020E3\U000E0020-\U000E007F]"
)
URL = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+\.(?:com|io|xyz|org|net|co|app|africa|fi|so|gg|ai)\b(?:/\S*)?", re.I)
TRAILING_TAGS = re.compile(r"(?:\s*#\w+)+\s*$")
LINK_IN_COMMENTS = re.compile(r"\b(?:link|episode)\b[^.\n]{0,40}\bin (?:the )?comments", re.I)

AI_PHRASES = [
    "delve", "game changer", "game-changer", "revolutioniz", "revolutionis", "unlock", "unleash",
    "tapestry", "testament to", "in today's", "fast-paced", "ever-evolving", "landscape",
    "navigate the", "seamless", "cutting-edge", "groundbreaking", "elevate", "harness", "empower",
    "dive into", "deep dive", "let that sink in", "here's the thing", "buckle up", "synergy",
    "leverage", "paradigm", "robust", "embark", "in a world where", "not just",
]
# Claims that must never appear unless the guest says them in the clip (then still verified).
HARD_CLAIMS = {
    "backed by": r"\bbacked by\b",
    "funded by": r"\bfunded by\b",
    "first": r"\bfirst\b",
    "zero fees": r"\b(?:zero|no)[- ]fees?\b|\bfee[- ]free\b",
    "largest / biggest": r"\b(?:largest|biggest)\b",
    "number one": r"\bnumber one\b|#1\b",
    "leading": r"\bleading\b",
    "partnership": r"\bpartner(?:ed|ship|s)?\b",
    "guarantee": r"\bguarantee",
}
# Claims that may appear but always go on the verify list.
SOFT_CLAIMS = {
    "only": r"\bonly\b",
    "funding": r"\b(?:raised?|raising|funding|investors?|valuation|round)\b",
    "traction": r"\b(?:users|customers|revenue|profitable|profit|growth|volume|transactions)\b",
    "regulatory": r"\b(?:licen[cs]ed?|regulated|approved|compliant|sec)\b",
    "award": r"\b(?:award|won|winner)\b",
}
NUMBER = re.compile(r"\$\s?\d[\d,.]*\s*(?:k|m|bn|million|billion|thousand)?\b|\b\d[\d,.]*\s*(?:k|m|bn|million|billion|thousand|%|percent)(?!\w)|\b\d{2,}[\d,.]*\b", re.I)
TITLE_WORDS = re.compile(r"\b(?:ceo|cto|coo|cfo|co-?founder|founder|president|director|head of|chief)\b", re.I)
KNOWN_CAPS = {"I", "X", "LinkedIn", "TikTok", "Instagram", "YouTube", "Full", "AI", "OK"}   # plus the Style's own names

# ---------------------------------------------------------------- prompt
# The brand, voice and platforms come from the Style (see styles.py).
SYSTEM = """{role}

VOICE: {tone} No filler, no corporate tone, no AI-sounding words (delve, unlock, game changer, landscape, seamless, empower, leverage, journey talk). Never use em dashes. {emoji} Never include links or URLs.{language}

ACCURACY:
- Only state facts the {person} says in the clip transcript. Never invent numbers, names or events.
{strict}- {guest_rule}
- Whisper transcripts misspell names. Use names exactly as they appear, they will be checked.

POSTS:
{posts}
- claims: list every fact, number, name, title and claim you used, so a human can verify them.

OUTPUT: ONLY a JSON object:
{{{shape}"claims": ["..."]}}"""

STRICT = """- Never write "backed by", "funded by", "first", "only", "zero fees", "largest", "leading", "partnered with" or similar unless the {person} says it in the transcript.
"""
BRIEFS = {
    "tiktok": "- tiktok: 1 to 3 short lines that make people watch, plus {lo} to {hi} hashtags.",
    "x": "- x: exactly TWO options with different angles (for example one leads with the {person}'s strongest line, one with a bold claim or question). Each under {x_body} characters.{signoff} {lo} to {hi} hashtags each.",
    "linkedin": "- linkedin: {linkedin} {lo} to {hi} hashtags, broader set.",
    "instagram": "- instagram: the caption for an Instagram Reel. 1 to 3 short lines, the first line is the hook. {lo} to {hi} hashtags.",
    "youtube": "- youtube: for a YouTube Short. title: plain words, under 90 characters, no hashtags, makes people click. description: 1 to 3 short sentences. {lo} to {hi} hashtags.",
}
SHAPES = {
    "tiktok": '"tiktok": {"caption": "...", "hashtags": ["%s", "..."]}',
    "instagram": '"instagram": {"caption": "...", "hashtags": ["..."]}',
    "x": '"x": [{"text": "...", "hashtags": ["..."]}, {"text": "...", "hashtags": ["..."]}]',
    "linkedin": '"linkedin": {"text": "...", "hashtags": ["..."]}',
    "youtube": '"youtube": {"title": "...", "description": "...", "hashtags": ["..."]}',
}
ALL_PLATFORMS = ("tiktok", "instagram", "x", "linkedin", "youtube")
GENERIC_LINKEDIN = "60 to 150 words of plain, useful prose about the idea in the clip, in short paragraphs."

USER = """GUEST: {guest}
CLIP TITLE: {title}
HOOK: {hook}
CLIP TYPE: {clip_type}
AUDIENCE: {audience}

CLIP TRANSCRIPT (the only source of facts):
{transcript}"""


DEFAULT_TAGS = {"tiktok": [3, 6], "instagram": [3, 8], "x": [1, 3], "linkedin": [5, 10], "youtube": [2, 5]}


def tag_range(cc, platform):
    """[min, max] hashtags for a platform: from config, else a sensible default."""
    return list((cc.get("hashtags") or {}).get(platform) or DEFAULT_TAGS[platform])


def enabled(cc):
    """The platforms this Style writes for."""
    return [p for p in ALL_PLATFORMS if p in (cc.get("platforms") or ALL_PLATFORMS)]


def system_prompt(guest_rule, guest, cfg, credit=""):
    cc, on = cfg.copy, enabled(cfg.copy)
    style = styles.of(cfg)
    voice, person = style.get("voice") or {}, styles.exact(cfg, "person", "speaker")
    show, handle = styles.where(cfg), voice.get("x_handle")
    role = styles.exact(cfg, "writer_role") or (
        f"You write social posts about one short video clip{' from ' + show if show else ''}."
        + (f" The show is hosted by {voice['host']}." if voice.get("host") else "") + (f" The X account is {handle}." if handle else ""))
    m = "\n\n".join(x for x in (mention_line("x", guest), credit) if x)
    briefs = []
    for p in ("tiktok", "x", "linkedin", "instagram", "youtube"):
        if p in on:
            lo, hi = tag_range(cc, p)
            briefs.append(BRIEFS[p].format(
                lo=lo, hi=hi, person=person, x_body=cc.x_max_chars - 60 - (len(m) + 2 if m else 0),
                signoff=" Do NOT add a sign-off, it is added automatically." if cc.signoff else "",
                linkedin=styles.exact(cfg, "linkedin_brief", GENERIC_LINKEDIN)))
    shape = "".join(SHAPES[p].replace("%s", styles.exact(cfg, "example_tag", "#topic")) + ", " for p in ALL_PLATFORMS if p in on)
    return SYSTEM.format(
        role=role, tone=(voice.get("tone") or styles.BRIEF_TONE).strip(), person=person, guest_rule=guest_rule,
        emoji="You may use one or two emoji where they fit." if cc.get("emoji") else "Never use emoji.",
        language=f" Write everything in {voice['language']}." if voice.get("language") else "",
        strict=STRICT.format(person=person) if cc.get("strict_claims", True) else "", posts="\n".join(briefs), shape=shape)


def guest_info(guest, unnamed="the speaker", person="speaker"):
    name, title = (guest or {}).get("name"), (guest or {}).get("title")
    if name and title:
        return f"{name}, {title}", f"Name the {person} exactly as {name!r} and use the title exactly as {title!r}. No other title."
    if name:
        return f"{name} (title not confirmed)", f"Name the {person} exactly as {name!r}. Do NOT state any job title."
    return "not provided", f"The {person}'s name and title are not confirmed. Do NOT name the {person} or state a title. Say '{unnamed}' or similar."


def build_messages(clip, transcript, guest, cfg, profile=""):
    gdesc, grule = guest_info(guest, styles.exact(cfg, "unnamed", "the speaker"), styles.exact(cfg, "person", "speaker"))
    system = system_prompt(grule, guest, cfg, (clip.get("music") or {}).get("credit") or "")
    if profile.strip():
        system += f"\n\n{styles.guide_title(cfg)}:\n" + profile.strip()
    user = USER.format(guest=gdesc, title=clip.get("title", ""), hook=clip.get("hook", ""),
                       clip_type=clip.get("clip_type", ""), audience=", ".join(clip.get("audience", [])),
                       transcript=transcript)
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


# ---------------------------------------------------------------- text helpers
def clip_transcript(segs, start, end):
    words = [w["word"] for s in segs for w in s.get("words", []) if w["start"] >= start - 0.05 and w["end"] <= end + 0.05]
    if words:
        return " ".join("".join(words).split())
    return " ".join(s["text"] for s in segs if s["end"] > start and s["start"] < end)


def sanitize(s, fixes, keep_emoji=False):
    """Em/en dashes -> commas, emoji removed (unless the Style allows them), punctuation and spacing tidied."""
    s = str(s or "")
    n = len(EM_DASH.findall(s))
    s = EM_DASH.sub(", ", s)
    n += len(SPACED_DASH.findall(s))
    s = SPACED_DASH.sub(", ", s)
    n += s.count("–")
    s = s.replace("–", "-")  # unspaced en dash is a range: 2019-2021
    if n:
        fixes["dashes replaced with commas"] += n
    e = 0 if keep_emoji else len(EMOJI.findall(s))
    if e:
        s = EMOJI.sub("", s)
        fixes["emoji removed"] += e
    s = re.sub(r",[ \t]*,", ",", s)
    s = re.sub(r"[ \t]+,", ",", s)
    s = re.sub(r",[ \t]*([.!?:;])", r"\1", s)
    s = re.sub(r"(^|\n)[ \t]*,[ \t]*", r"\1", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip(" \t\n,")


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def norm_tags(tags, cap):
    if isinstance(tags, str):
        tags = re.split(r"[\s,]+", tags)
    out, seen = [], set()
    for t in tags or []:
        t = re.sub(r"[^\w]", "", str(t))
        if not t or t.isdigit() or t.lower() in seen:
            continue
        seen.add(t.lower())
        out.append("#" + t)
    return out[:cap]


def _numcore(s):
    return re.sub(r"[^\d.]", "", s).strip(".")


# ---------------------------------------------------------------- structure
def _post(d, key="text"):
    if isinstance(d, str):
        return {"text": d, "tags": []}
    if not isinstance(d, dict):
        return {"text": "", "tags": []}
    return {"text": str(d.get(key) or d.get("text") or d.get("caption") or ""), "tags": d.get("hashtags") or []}


def _youtube(d):
    """A YouTube Short has a title as well as a description (kept in "text")."""
    if not isinstance(d, dict):
        return {"text": "", "tags": [], "title": ""}
    return {"text": str(d.get("description") or d.get("text") or ""), "tags": d.get("hashtags") or [],
            "title": str(d.get("title") or "")}


def normalize(raw):
    raw = raw if isinstance(raw, dict) else {}
    xs = raw.get("x") or []
    xs = [xs] if isinstance(xs, (dict, str)) else xs
    claims = raw.get("claims") or []
    return {
        "tiktok": _post(raw.get("tiktok"), "caption"),
        "instagram": _post(raw.get("instagram"), "caption"),
        "x": [_post(x) for x in xs[:2]],
        "linkedin": _post(raw.get("linkedin")),
        "youtube": _youtube(raw.get("youtube")),
        "claims": [str(c) for c in claims] if isinstance(claims, list) else [str(claims)],
    }


def posts(c):
    """(label, post dict, platform) for every post on the Style's platforms."""
    on = c.get("platforms") or ALL_PLATFORMS
    out = [("TikTok", c["tiktok"], "tiktok"), ("Instagram Reels", c["instagram"], "instagram")]
    out += [(f"X option {i}", x, "x") for i, x in enumerate(c["x"], 1)]
    out += [("LinkedIn", c["linkedin"], "linkedin"), ("YouTube Shorts", c["youtube"], "youtube")]
    return [x for x in out if x[2] in on]


def _x_handle(v):
    v = re.sub(r"[\s,]+", "", str(v or "")).lstrip("@")
    return "@" + v if v else ""


def build_tags(cfg, raw=None):
    """Who gets tagged: {"x": ["@guest", "@project"], "linkedin": ["Guest Name", "Project"]}.
    The person in the video and their project, show or channel. Values come from the New video
    page (a JSON string); the config's optional `tags` section can fill gaps."""
    import json
    try:
        given = json.loads(raw) if raw else {}
    except ValueError:
        given = {}
    given = given if isinstance(given, dict) else {}
    base = cfg.get("tags") or {}

    def pick(key):
        return str(given.get(key) or base.get(key) or "").strip()

    x, seen = [], set()
    for k in ("guest_x", "project_x"):
        h = _x_handle(pick(k))
        if h and h.lower() not in seen:
            seen.add(h.lower())
            x.append(h)
    li, seen = [], set()
    for k in ("guest_linkedin", "project_linkedin"):
        n = sanitize(pick(k).lstrip("@").strip(), Counter())
        if n and n.lower() not in seen:
            seen.add(n.lower())
            li.append(n)
    return {"x": x, "linkedin": li}


def mention_line(platform, guest):
    t = ((guest or {}).get("tags") or {}).get(platform) or []
    if not t:
        return ""
    return " ".join(t) if platform == "x" else "With " + ", ".join("@" + n for n in t)


def add_mentions(c, guest):
    """Tag line at the very end of each X post and the LinkedIn post. Added by code, never by the model."""
    for p in c["x"]:
        p["mentions"] = mention_line("x", guest)
    c["linkedin"]["mentions"] = mention_line("linkedin", guest) if c["linkedin"]["text"] else ""


def add_credit(c, credit):
    """The music credit, word for word, on every post. Added by code, so the model can't drop or reword it."""
    for _label, p, _platform in posts(c):
        p["credit"] = credit


def assemble(post, platform, cc):
    out = _assemble(post, platform, cc)
    for extra in (post.get("mentions"), post.get("credit")):
        if extra:
            out = f"{out}\n\n{extra}"
    return out


def _assemble(post, platform, cc):
    body, tags = post["text"], list(post["tags"])
    if platform == "youtube" and not any(t.lower() == "#shorts" for t in tags):
        tags.append("#Shorts")  # helps YouTube file it as a Short
    tags = " ".join(tags)
    if platform == "x":
        return f"{body}\n\n{f'{cc.signoff} {tags}'.strip()}".strip()
    return f"{body}\n\n{tags}".strip()


# ---------------------------------------------------------------- enforcement
def clean(raw, cc, fixes, clip_title=""):
    """Deterministic fixes. Returns normalised copy."""
    c = normalize(raw)
    on = c["platforms"] = enabled(cc)
    fixed_tags = list(cc.get("always_tags") or [])
    signoff = re.compile(r"\s*" + re.escape(cc.signoff.rstrip(".")) + r"\.?", re.I) if cc.signoff else None
    for _label, p, platform in posts(c):
        if platform == "youtube":  # the title: no links, hashtags, dashes or emoji, and 100 characters at most
            t = sanitize(re.sub(r"#\w+", "", URL.sub("", p.get("title", ""))), fixes).strip()
            if len(t) > 100:
                t = t[:100].rsplit(" ", 1)[0].rstrip(" ,.:;")
                fixes["YouTube title shortened to 100 characters"] += 1
            p["title"] = t
        m = TRAILING_TAGS.search(p["text"])  # hashtags the model left at the end of the body
        text = p["text"][: m.start()] if m else p["text"]
        inline = re.findall(r"#(\w+)", m.group()) if m else []
        if URL.search(text):  # drop the whole sentence, so no dangling "Watch at" is left behind
            lines = []
            for line in text.split("\n"):
                parts = re.split(r"(?<=[.!?])\s+", line)
                keep = [s for s in parts if not URL.search(s)]
                fixes["sentences with links removed"] += len(parts) - len(keep)
                lines.append(" ".join(keep))
            text = "\n".join(lines)
        if platform == "x" and signoff:
            text = signoff.sub("", text)
        p["text"] = sanitize(text, fixes, bool(cc.get("emoji")))
        p["tags"] = norm_tags(fixed_tags + list(p["tags"]) + inline, tag_range(cc, platform)[1])
    # If the model skipped Instagram or YouTube, fill them from the TikTok caption and say so.
    c["derived"] = []
    tt = c["tiktok"]
    if "instagram" in on and not c["instagram"]["text"] and tt["text"]:
        c["instagram"] = {"text": tt["text"], "tags": tt["tags"][: tag_range(cc, "instagram")[1]]}
        c["derived"].append("Instagram caption was copied from the TikTok caption because the model didn't write one. Check it.")
    yt = c["youtube"]
    if "youtube" in on and not yt["title"] and clip_title:
        t = sanitize(re.sub(r"#\w+", "", clip_title), Counter()).strip()
        yt["title"] = t[:100].rsplit(" ", 1)[0] if len(t) > 100 else t
        c["derived"].append("YouTube title was taken from the clip's working title because the model didn't write one. Check it.")
    if "youtube" in on and not yt["text"] and tt["text"]:
        yt["text"], yt["tags"] = tt["text"], tt["tags"][: tag_range(cc, "youtube")[1]]
        c["derived"].append("YouTube description was copied from the TikTok caption because the model didn't write one. Check it.")
    li = c["linkedin"]
    if li["text"] and cc.linkedin_link_line and not LINK_IN_COMMENTS.search(li["text"]):
        li["text"] += "\n\n" + cc.linkedin_link_line
        fixes["'link in comments' line added"] += 1
    c["claims"] = [sanitize(x, Counter()) for x in c["claims"]]
    return c


def problems(c, transcript, cc):
    """Rule violations worth one regeneration. Returns list of (kind, label, detail)."""
    out, on = [], enabled(cc)
    if "tiktok" in on and not c["tiktok"]["text"]:
        out.append(("missing", "TikTok", "no caption"))
    if "x" in on and (len(c["x"]) < 2 or not all(x["text"] for x in c["x"])):
        out.append(("missing", "X", "need exactly two X options"))
    if "linkedin" in on and not c["linkedin"]["text"]:
        out.append(("missing", "LinkedIn", "no post"))
    claims = HARD_CLAIMS if cc.get("strict_claims", True) else {}
    t = transcript.lower()
    for label, p, platform in posts(c):
        low = (p["text"] + " " + p.get("title", "")).lower()
        for ph in AI_PHRASES:
            if ph in low:
                out.append(("phrase", label, ph))
        for name, pat in claims.items():
            if re.search(pat, low) and not re.search(pat, t):
                out.append(("claim", label, name))
        if platform == "x" and len(assemble(p, "x", cc)) > cc.x_max_chars:
            out.append(("length", label, f"{len(assemble(p, 'x', cc))} chars, max {cc.x_max_chars}"))
    return out


def feedback(probs):
    lines = ["Your posts broke these rules. Rewrite and return the full JSON again:"]
    for kind, label, detail in probs:
        lines.append({
            "missing": f"- {label}: {detail}.",
            "phrase": f"- {label}: remove the AI-sounding phrase \"{detail}\".",
            "claim": f"- {label}: remove the \"{detail}\" claim. The guest does not say it in the clip.",
            "length": f"- {label}: too long ({detail}). Shorten it.",
        }[kind])
    return "\n".join(lines)


def finalize(c, transcript, cc, fixes):
    """Last resort after the retry: strip unsupported claim sentences, fit X length.
    Returns warnings for whatever could not be fixed automatically."""
    warnings, on = [], enabled(cc)
    claims = HARD_CLAIMS if cc.get("strict_claims", True) else {}
    t = transcript.lower()
    for label, p, platform in posts(c):
        kept = []
        for line in p["text"].split("\n"):
            parts = re.split(r"(?<=[.!?])\s+", line)
            good = []
            for s in parts:
                bad = [n for n, pat in claims.items() if re.search(pat, s.lower()) and not re.search(pat, t)]
                if bad:
                    warnings.append(f'{label}: removed "{s.strip()}" (unsupported claim: {", ".join(bad)})')
                    fixes["unsupported claim sentences removed"] += 1
                else:
                    good.append(s)
            kept.append(" ".join(good))
        p["text"] = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
        if platform == "x":
            while len(assemble(p, "x", cc)) > cc.x_max_chars and len(p["tags"]) > 1:
                p["tags"].pop()
                fixes["X hashtags dropped to fit 280"] += 1
            n = len(assemble(p, "x", cc))
            if n > cc.x_max_chars:
                warnings.append(f"{label}: {n} characters, over the {cc.x_max_chars} limit. Shorten before posting.")
        if platform == "youtube" and p.get("title"):  # an unsupported claim in the title can't be cut like a sentence
            bad = [n for n, pat in claims.items() if re.search(pat, p["title"].lower()) and not re.search(pat, t)]
            if bad:
                warnings.append(f'{label}: the title "{p["title"]}" makes an unsupported claim ({", ".join(bad)}). Reword it.')
        low = (p["text"] + " " + p.get("title", "")).lower()
        for ph in AI_PHRASES:
            if ph in low:
                warnings.append(f'{label}: AI-sounding phrase "{ph}" still present. Reword.')
        lo = tag_range(cc, platform)[0]
        if len(p["tags"]) < lo:
            warnings.append(f"{label}: only {len(p['tags'])} hashtags, aim for {lo}+.")
    if "linkedin" in on and not c["linkedin"]["text"]:
        warnings.append("LinkedIn: post missing. Write it by hand.")
    if "x" in on and len(c["x"]) < 2:
        warnings.append(f"X: only {len(c['x'])} option(s) generated.")
    return warnings


def verify_list(c, transcript, guest, known=()):
    """Everything a human must check before posting."""
    items, seen = [], set()

    def add(s):
        if s.lower() not in seen:
            seen.add(s.lower())
            items.append(s)

    name, title = (guest or {}).get("name"), (guest or {}).get("title")
    add(f"Guest name: {name or 'NOT PROVIDED (copy avoids naming the guest)'}")
    add(f"Guest title: {title or 'NOT PROVIDED (copy should state no title)'}")
    tags = (guest or {}).get("tags") or {}
    if tags.get("x"):
        add("Tagged on X: " + " ".join(tags["x"]) + ". Check each handle is the right account.")
    if tags.get("linkedin"):
        add("Tagged on LinkedIn: " + ", ".join(tags["linkedin"]) + ". LinkedIn only makes a real tag when you type @ and pick the person in its own box, so retype each @ there.")
    t = transcript.lower()
    tnums = {_numcore(m) for m in re.findall(r"\d[\d,.]*", transcript)}
    names = []
    nums = {}  # each number is listed once, with every platform that uses it
    for label, p, _platform in posts(c):
        body = [(x, False) for x in sentences(p["text"])]
        head = [(x, True) for x in sentences(p["title"])] if p.get("title") else []
        for s, is_title in body + head:
            low = s.lower()
            if TITLE_WORDS.search(s) and (not title or title.lower() not in low):
                add(f'Title or role used: "{s}" ({label})')
            for n, pat in HARD_CLAIMS.items():
                if re.search(pat, low):
                    add(f'Claim "{n}": "{s}" (guest says it in the clip, still verify) ({label})')
            for n, pat in SOFT_CLAIMS.items():
                if re.search(pat, low):
                    add(f'{n.capitalize()} claim: "{s}" ({label})')
            for m in NUMBER.findall(s):
                where = "in the clip" if _numcore(m) in tnums else "NOT FOUND in the clip transcript"
                e = nums.setdefault(_numcore(m), {"m": m.strip(), "where": where, "s": s, "labels": []})
                if label not in e["labels"]:
                    e["labels"].append(label)
            if is_title:  # Title Case would make every word look like a name
                continue
            # capitalised words, except ones that start a sentence, a quote or follow a colon
            for m in re.finditer(r"(?<![#@\w])[A-Z][\w'&.-]*[A-Za-z0-9]", s):
                tok = re.sub(r"'s$", "", m.group())
                before = s[: m.start()].rstrip()
                if not before or before[-1] in ":\"'“‘":
                    continue
                if (tok in KNOWN_CAPS or tok in known or TITLE_WORDS.fullmatch(tok) or tok in names
                        or (name and tok.lower() in name.lower())):
                    continue
                names.append(tok)
    for e in nums.values():
        add(f'Number "{e["m"]}" ({e["where"]}): "{e["s"]}" (used in {", ".join(e["labels"])})')
    if names:
        add("Spelling of names, projects and places (Whisper mishears these): " + ", ".join(names))
    for claim in c["claims"]:
        add(f"Model-listed claim: {claim}")
    return items


# ---------------------------------------------------------------- main entry
def generate(clip, segs, guest, cfg, profile=""):
    """Returns {"copy", "verify", "warnings", "fixes"}."""
    cc = cfg.copy
    transcript = clip_transcript(segs, clip["start"], clip["end"])
    msgs = build_messages(clip, transcript, guest, cfg, profile)
    fixes = Counter()
    raw = llm.chat(cfg.llm, msgs, temperature=cc.temperature)
    c = clean(raw, cc, fixes, clip.get("title", ""))
    credit = (clip.get("music") or {}).get("credit") or ""
    add_mentions(c, guest)
    add_credit(c, credit)
    probs = problems(c, transcript, cc)
    if probs:
        retry_fixes = Counter()
        try:
            raw2 = llm.chat(cfg.llm, msgs + [{"role": "assistant", "content": str(raw)},
                                             {"role": "user", "content": feedback(probs)}],
                            temperature=cc.temperature)
            c2 = clean(raw2, cc, retry_fixes, clip.get("title", ""))
            add_mentions(c2, guest)
            add_credit(c2, credit)
            if len(problems(c2, transcript, cc)) < len(probs):
                c, fixes = c2, retry_fixes
                fixes["regenerated once to fix rule breaks"] += 1
        except llm.LLMError as e:
            print(f"  copy retry failed: {e}")
    warnings = finalize(c, transcript, cc, fixes)
    warnings += c.get("derived", [])
    voice = styles.of(cfg).get("voice") or {}
    known = set(styles.exact(cfg, "known_words") or []) | {w for k in ("brand", "show", "host") for w in str(voice.get(k) or "").split()}
    return {"copy": c, "verify": verify_list(c, transcript, guest, known), "warnings": warnings, "fixes": fixes}


def to_markdown(idx, clip, files, result, cfg):
    cc, c = cfg.copy, result["copy"]
    title = sanitize(clip.get("title", ""), Counter())
    out = [f"# Clip {idx:02d}: {title}\n",
           f"{' / '.join(files)} ({clip['end'] - clip['start']:.0f}s)\n"]
    for label, p, platform in posts(c):
        head = (cc.get("linkedin_heading") or "LinkedIn") if platform == "linkedin" else label
        if platform == "youtube":  # title and description are separate boxes on YouTube
            out.append(f"\n## {head}\n\nTitle: {p['title']}\n\nDescription:\n{assemble(p, platform, cc)}\n")
            continue
        out.append(f"\n## {head}\n\n{assemble(p, platform, cc)}\n")
        if platform == "x":
            out.append(f"\n_{len(assemble(p, 'x', cc))}/{cc.x_max_chars} characters_\n")
    if result["warnings"]:
        out.append("\n## Needs attention\n\n" + "".join(f"- {w}\n" for w in result["warnings"]))
    out.append("\n## Verify before posting\n\n" + "".join(f"- [ ] {v}\n" for v in result["verify"]))
    if result["fixes"]:
        out.append("\n## Auto-fixes applied\n\n" + "".join(f"- {k}: {n}\n" for k, n in result["fixes"].items()))
    if len(enabled(cc)) < len(ALL_PLATFORMS):  # so the Share window only shows tabs for these
        out.append(f"\n## Platforms\n\n{', '.join(enabled(cc))}\n")
    return "".join(out)
