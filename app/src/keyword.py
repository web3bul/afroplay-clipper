"""Keyword clips: find where a word or phrase was said, then cut the conversation around it.

lines() and manual() let the user highlight a conversation by hand: that exact stretch is clipped,
and the model only names and tags it.

search() is plain text matching on the saved transcript (instant, no model). Speech-to-text
often mishears names, so close spellings are reported too, and marked as such.

pick_around() asks the language model for one clip around each chosen mention, then applies the
same rules as normal selection. Because the user chose the moment, a low score never drops it:
it is shown with a warning instead.
"""
import copy
import re
from difflib import SequenceMatcher

from . import llm, styles
from .selection import HOOK_ALIASES, HOOK_TYPES, _ends_sentence, build_messages, dedupe, process
from .util import fmt, progress

MERGE_GAP = 20.0        # mentions closer than this (seconds) are one conversation
FUZZY = 0.8             # how alike a heard word must be to count as a close spelling
CONTEXT = 150.0         # transcript sent to the model on each side of a mention
MAX_MOMENTS = 8
MIN_MANUAL = 5.0        # a hand-picked cut may be shorter than the usual minimum, but not shorter than this


def _tok(s):
    return re.sub(r"[^a-z0-9]+", "", str(s).lower())


def terms(query):
    """'money, first job' -> [["money"], ["first", "job"]]."""
    out = []
    for part in re.split(r"[,;\n]+", str(query or "")):
        words = [w for w in (_tok(x) for x in part.split()) if w]
        if words and words not in out and len("".join(words)) >= 2:
            out.append(words)
    return out[:10]


def _stream(segs):
    """Every spoken word in order: (token, start, end, segment index)."""
    out = []
    for i, s in enumerate(segs):
        words = s.get("words") or []
        if words:
            out += [(_tok(w["word"]), w["start"], w["end"], i) for w in words if _tok(w["word"])]
        else:  # no word timings: spread the segment's text over its time
            ws = [t for t in (_tok(x) for x in s["text"].split()) if t]
            step = (s["end"] - s["start"]) / max(len(ws), 1)
            out += [(t, s["start"] + k * step, s["start"] + (k + 1) * step, i) for k, t in enumerate(ws)]
    return out


def _match(term, stream, k):
    """(words used, exact) if `term` is said starting at position k, else None."""
    n = len(term)
    got = [t[0] for t in stream[k:k + n]]
    if got == term:
        return n, True
    if n == 1 and got and got[0] in (term[0] + "s", term[0] + "es"):
        return 1, True
    target = "".join(term)
    for size in (1, 2, 3):  # "facetime" heard as "face time", or the other way round
        joined = "".join(t[0] for t in stream[k:k + size])
        if joined == target and size <= len(stream) - k:
            return size, True
    if len(target) >= 5:
        best = None
        for size in {n, 1, 2}:
            part = stream[k:k + size]
            joined = "".join(t[0] for t in part)
            if len(part) == size and abs(len(joined) - len(target)) <= 2 and joined[:1] == target[:1]:
                ratio = SequenceMatcher(None, joined, target).ratio()
                if ratio >= FUZZY and (best is None or ratio > best[0]):
                    best = (ratio, size)
        if best:
            return best[1], False
    return None


def search(segs, query):
    """Mentions in time order: {time, end, count, exact, found: [heard words], before, line, after}."""
    wanted = terms(query)
    if not wanted:
        return []
    stream, hits, k = _stream(segs), [], 0
    while k < len(stream):
        options = [m for m in (_match(t, stream, k) for t in wanted) if m]
        if options:
            size, exact = max(options, key=lambda m: (m[1], m[0]))
            a, b = stream[k], stream[k + size - 1]
            heard = " ".join(
                re.sub(r"^[^\w]+|[^\w]+$", "", w["word"].strip())
                for s in segs[a[3]:b[3] + 1] for w in (s.get("words") or [])
                if a[1] - 0.01 <= w["start"] <= b[1] + 0.01) or " ".join(t[0] for t in stream[k:k + size])
            hits.append({"time": a[1], "end": b[2], "seg": a[3], "exact": exact, "found": heard})
            k += size
        else:
            k += 1
    out = []
    for h in hits:
        last = out[-1] if out else None
        if last and h["time"] - last["end"] <= MERGE_GAP:
            last["end"], last["count"] = h["end"], last["count"] + 1
            last["exact"] = last["exact"] or h["exact"]
            if h["found"] not in last["found"]:
                last["found"].append(h["found"])
            continue
        i = h["seg"]
        out.append({"time": round(h["time"], 2), "end": round(h["end"], 2), "count": 1, "exact": h["exact"],
                    "found": [h["found"]],
                    "before": " ".join(s["text"] for s in segs[max(i - 2, 0):i]),
                    "line": segs[i]["text"],
                    "after": " ".join(s["text"] for s in segs[i + 1:i + 3])})
    return out


def overlapping(mention_time, clips):
    """Number (1-based) of an existing clip that already contains this moment, or None."""
    return next((i for i, c in enumerate(clips, 1) if c["start"] <= mention_time <= c["end"]), None)


def _holds(c, t):
    return c is not None and c["start"] - 0.5 <= t <= c["end"] + 0.5


def _shape(raw, segs, t, sc):
    """The usual rules for one proposal, except that they may not push the keyword out of the clip.
    The "open on the hook" rule can move the start to a later sentence; if that sentence comes after
    the keyword, keep the model's own start and say so."""
    c, why = process(raw, segs, sc)
    if _holds(c, t):
        return c, None
    try:
        a, b = float(raw["start"]), float(raw["end"])
    except (KeyError, TypeError, ValueError):
        return None, why or "unreadable timestamps"
    if not a - 0.5 <= t <= b + 0.5:
        return None, why or "it does not include the keyword moment"
    opening = next((s["text"] for s in segs if s["end"] > a + 0.5), "")
    c, why = process({**raw, "hook": opening}, segs, sc)
    if not _holds(c, t):
        return None, why or "it does not include the keyword moment"
    c["hook"] = opening
    c.setdefault("warnings", []).append("The opening line may not be the strongest one: the clip starts earlier so the keyword stays in.")
    return c, None


def _fallback(segs, t, query, sc):
    """A plain cut around the mention: start on a sentence shortly before it, run to a sentence end
    at or past the minimum length."""
    i = max((k for k, s in enumerate(segs) if s["start"] <= t + 0.05), default=0)
    j = i
    while j > 0 and t - segs[j - 1]["start"] <= 25 and not _ends_sentence(segs[j - 1]["text"]):
        j -= 1
    while j > 0 and t - segs[j - 1]["start"] <= 15:
        j -= 1
    while j > 0 and not _ends_sentence(segs[j - 1]["text"]) and t - segs[j - 1]["start"] <= 30:
        j -= 1
    start = segs[j]["start"]
    end = None
    for s in segs[i:]:
        if s["end"] - start > sc.max_len:
            break
        end = s["end"]
        if s["end"] - start >= sc.min_len and _ends_sentence(s["text"]):
            break
    if end is None or end - start < sc.min_len:  # near the end of the episode: start earlier instead
        end = segs[-1]["end"] if end is None else end
        while j > 0 and end - segs[j]["start"] < sc.min_len:
            j -= 1
        start = segs[j]["start"]
    if end - start < sc.min_len or end - start > sc.max_len:
        return None
    first = segs[j]["text"]
    return {"start": round(start, 2), "end": round(end, 2), "hook": first, "hook_type": "unlabelled",
            "title": f"About {query}"[:60], "clip_type": "other", "audience": [], "score": 4.0,
            "reason": "Plain cut around the keyword.",
            "warnings": ["The model didn't choose a clip here, so this is a plain cut around the keyword. "
                         "Check the opening line and the ending."]}


def lines(segs, longest=14.0):
    """The transcript as readable lines that end on a sentence (or after `longest` seconds), for
    highlighting by hand. Each line starts and ends on a speech-to-text segment boundary."""
    out, cur = [], []
    for s in segs:
        cur.append(s)
        if _ends_sentence(s["text"]) or cur[-1]["end"] - cur[0]["start"] >= longest:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return [{"s": round(b[0]["start"], 2), "e": round(b[-1]["end"], 2), "t": " ".join(x["text"] for x in b)} for b in out]


def suggest(segs, t, sc):
    """A starting highlight around a mention (instant, no model): [start, end] or None."""
    c = _fallback(segs, t, "", sc)
    return [c["start"], c["end"]] if c else None


def check_range(segs, start, end, max_len):
    """Why a hand-picked range can't be used, or ''."""
    if not segs or start < 0 or end > segs[-1]["end"] + 1:
        return "That selection is outside the episode."
    if end - start < MIN_MANUAL:
        return f"Highlight at least {MIN_MANUAL:.0f} seconds."
    if end - start > max_len + 0.5:
        return f"Clips can be {max_len:.0f} seconds at most. This selection is {end - start:.0f}."
    return ""


DESCRIBE = """You label a clip%SHOW%. The clip is already cut: do not change it.
Reply with ONLY a JSON object:
{"title": "short title, max 8 words, only facts said in the clip", "hook_type": "bold_claim|surprising_fact|question|story_opener|hot_take|unlabelled", "clip_type": "%TYPES%|other", %AUDIENCE%"score": 1-10 (honest: how strong is it as a short clip), "reason": "one sentence"}"""


def _describe(text, cfg):
    show, sc = styles.where(cfg), cfg.select
    aud = "|".join(sc.get("audiences") or {})
    system = (DESCRIBE.replace("%SHOW%", f" for {show}" if show else "")
              .replace("%TYPES%", "|".join(t for t in (sc.get("types") or {}) if t != "other"))
              .replace("%AUDIENCE%", f'"audience": ["{aud}"], ' if aud else ""))
    got = llm.chat(cfg.llm, [{"role": "system", "content": system}, {"role": "user", "content": "CLIP:\n" + text}])
    return got if isinstance(got, dict) else {}


def manual(segs, ranges, query, cfg):
    """Clips for stretches the user highlighted. Boundaries are kept exactly; returns (clips, skipped)."""
    made, skipped = [], []
    for n, (a, b) in enumerate(sorted(ranges)):
        progress("select", n, len(ranges), f"Reading your selection at {fmt(a)}")
        why = check_range(segs, a, b, cfg.select.max_len)
        if why:
            skipped.append(f"{fmt(a)}: {why}")
            continue
        inside = [s for s in segs if s["start"] >= a - 0.05 and s["end"] <= b + 0.05]
        if not inside:
            skipped.append(f"{fmt(a)}: no speech inside that selection")
            continue
        first = inside[0]["text"]
        print(f"[keyword] your selection {fmt(a)} to {fmt(b)} ({b - a:.0f}s)")
        try:
            d = _describe(" ".join(s["text"] for s in inside)[:6000], cfg)
        except llm.LLMError as e:
            print(f"  the model couldn't label it: {e}")
            d = {}
        ht = re.sub(r"[\s-]+", "_", str(d.get("hook_type", "")).strip().lower())
        ht = HOOK_ALIASES.get(ht, ht)
        aud = d.get("audience") or []
        aud = [aud] if isinstance(aud, str) else aud
        try:
            score = min(10.0, max(1.0, float(d.get("score", 5))))
        except (TypeError, ValueError):
            score = 5.0
        warnings = []
        if b - a < cfg.select.min_len:
            warnings.append(f"{b - a:.0f}s is shorter than your usual {cfg.select.min_len:.0f}s minimum.")
        if not d:
            warnings.append("The model didn't label this clip: check the title.")
        ct = str(d.get("clip_type", "other")).strip().lower()
        types, known = cfg.select.get("types") or {}, cfg.select.get("audiences") or {}
        ct = ct if ct in types else "other"
        aud = [x for x in (str(v).strip().lower() for v in aud) if x in known]
        made.append({
            "start": round(a, 2), "end": round(b, 2), "hook": first,
            "hook_type": ht if ht in HOOK_TYPES else "unlabelled",
            "title": str(d.get("title") or (f"About {query}" if query else " ".join(first.split()[:7])))[:80],
            "clip_type": ct, "type_label": types.get(ct, "Other"),
            "audience": aud, "audience_labels": [known[x] for x in aud],
            "score": score, "reason": str(d.get("reason") or "You highlighted this conversation."),
            "warnings": warnings, "keyword": query, "manual": True,
        })
    progress("select", len(ranges), len(ranges), "Read your selections")
    return made, skipped


def _ask(segs, t, query, cfg, profile, examples):
    window = [s for s in segs if t - CONTEXT <= s["start"] <= t + CONTEXT]
    msgs = build_messages(window, cfg, profile, examples)
    msgs[-1]["content"] += (
        f"\n\nTHIS TIME: return exactly ONE clip: the conversation about \"{query}\" around second {t:.1f}. "
        f"The clip MUST include second {t:.1f}. Start where that conversation starts and end where the point lands. "
        "Score it honestly even if it is weak.")
    reply = llm.chat(cfg.llm, msgs)
    got = reply.get("clips", []) if isinstance(reply, dict) else []
    return [x for x in got if isinstance(x, dict)] if isinstance(got, list) else []


def pick_around(segs, times, query, cfg, profile="", examples="", existing=()):
    """One clip per chosen mention. Returns (new clips in time order, messages about skipped ones)."""
    sc = copy.deepcopy(cfg.select)
    sc["min_score"] = sc["long_min_score"] = 1       # the user picked the moment: never drop it for its score
    made, skipped, last_error, failures = [], [], "", 0
    times = sorted(times)[:MAX_MOMENTS]
    for n, t in enumerate(times):
        progress("select", n, len(times), f"Cutting the conversation at {fmt(t)}")
        print(f"[keyword] \"{query}\" at {fmt(t)}")
        done = next((c for c in made if c["start"] <= t <= c["end"]), None)
        if done:
            skipped.append(f"{fmt(t)}: already inside the new clip starting {fmt(done['start'])}")
            continue
        clip = None
        try:
            for raw in _ask(segs, t, query, cfg, profile, examples):
                if raw.get("standalone") is False:
                    raw = {**raw, "standalone": True,
                           "warnings": ["The model thinks this may need context. Watch it before posting."]}
                c, why = _shape(raw, segs, t, sc)
                if c:
                    clip = c
                    break
                print(f"  proposal not used: {why}")
        except llm.LLMError as e:
            last_error, failures = str(e), failures + 1
            print(f"  model request failed: {e}")
            if "rejected the key" in last_error or "doesn't know the model" in last_error:
                raise
        clip = clip or _fallback(segs, t, query, sc)
        if clip is None:
            skipped.append(f"{fmt(t)}: no clip of {sc['min_len']} to {sc['max_len']} seconds fits here")
            continue
        old = next((i for i, c in enumerate(existing, 1)
                    if min(c["end"], clip["end"]) - max(c["start"], clip["start"])
                    > 0.7 * min(c["end"] - c["start"], clip["end"] - clip["start"])), None)
        if old:
            skipped.append(f"{fmt(t)}: this is almost the same as clip {old}")
            continue
        if clip["score"] < cfg.select.min_score:
            clip.setdefault("warnings", []).append(
                f"Scored {clip['score']:.0f}/10, below your usual bar of {cfg.select.min_score}. It may not be worth posting.")
        clip["keyword"] = query
        made.append(clip)
    if times and failures == len(times):
        raise llm.LLMError(f"The model didn't answer any request. Last problem: {last_error}")
    progress("select", len(times), len(times), "Chose the moments")
    return sorted(dedupe(made), key=lambda c: c["start"]), skipped
