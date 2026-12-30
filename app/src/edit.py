"""Stage 3 edit plan per clip: flash-forward hook, punch-in zooms, keyword pop-ups.

The LLM proposes (one call per clip, while the model is loaded for copy):
    flash     the punchiest short phrase, replayed as a ~1s teaser before the clip starts
    emphasis  2-4 key lines worth a punch-in zoom
    popups    2-3 keywords / numbers to show on screen
Code decides:
    - every phrase must be found in the clip's Whisper word timings (model timestamps are
      never used); unmatched phrases are dropped
    - pop-up text must appear in the transcript (no invented text), no dashes or emoji
    - local loudness peaks add zooms where the model found none
    - zooms never cross a camera cut; any stretch longer than `max_static` seconds without
      a visual change (cut, zoom, pop-up) gets a subtle filler zoom
All plan times are on the OUTPUT timeline: the flash teaser occupies [0, offset) and the
clip itself starts at `offset`.
"""
import re
import subprocess
from collections import Counter
from difflib import SequenceMatcher

import numpy as np

from . import llm, styles

SYSTEM = """You are a short-form video editor{show}. You get the transcript of one clip. Choose editing moments. Copy every phrase EXACTLY, word for word, from the transcript.

Return ONLY a JSON object:
{{"flash": "the single punchiest COMPLETE phrase of 2 to 6 words (under 1.5 seconds spoken), from later in the clip (not the opening line). It plays as a teaser before the clip starts, so it must make sense and grab attention on its own, like 'nine returns' or 'this is not the real product'",
 "emphasis": ["2 to 4 exact phrases of 3 to 12 words that deserve a zoom-in: key claims, numbers, punchlines"],
 "popups": [{{"text": "1 to 3 words to show on screen: a number, name or key term, written exactly as said", "phrase": "the exact transcript words where it is said"}}],
 "broll": [{{"phrase": "the exact transcript words (3 to 10) the image illustrates", "prompt": "a concrete visual scene for a photo, 10 to 25 words: objects, place, light, mood"}}]}}
Rules: never invent words in phrases or popups. Give 2 to {popup_max} popups, only strong keywords or numbers. No emoji, no dashes.
B-roll: 1 to {broll_max} moments where a picture adds meaning (an idea, a place, money, technology). Each scene must be specific to what is being said at that moment and different from the others. The scene must have NO people, faces or hands, NO text, signs, logos, brand or product names, NO real places' landmarks, and nothing that shows writing (no screens with apps, no documents, no charts). Describe objects, light and setting in under 25 words."""


# ---------------------------------------------------------------- text matching
def _toks(s):
    return re.findall(r"[a-z0-9]+", str(s).lower().replace("'", ""))


def clip_words(segs, start, end):
    return [w for s in segs for w in s.get("words", []) if w["start"] >= start - 0.05 and w["end"] <= end + 0.05]


def locate(phrase, words, min_ratio=0.7):
    """(start, end) in source seconds of the best match of `phrase` in the word list, or None."""
    target = _toks(phrase)
    if not target:
        return None
    flat = [(i, t) for i, w in enumerate(words) for t in _toks(w["word"])]
    if not flat:
        return None
    n, best = len(target), None
    for k in range(len(flat)):
        window = [t for _, t in flat[k:k + n]]
        r = SequenceMatcher(None, target, window).ratio()
        if r >= min_ratio and (best is None or r > best[0]):
            best = (r, flat[k][0], flat[min(k + n, len(flat)) - 1][0])
    if not best:
        return None
    return words[best[1]]["start"], words[best[2]]["end"]


def popup_text_ok(text, transcript):
    """On-screen text must be short and made of words that are actually in the transcript."""
    toks = _toks(text)
    if not toks or len(text) > 24 or len(text.split()) > 4:
        return False
    flat = "".join(_toks(transcript))
    return all(t in flat for t in toks)


# ---------------------------------------------------------------- LLM pass
def ask_llm(clip, words, cfg):
    """One LLM call. Returns the raw dict (or {} on failure)."""
    text = " ".join("".join(w["word"] for w in words).split())
    msgs = [{"role": "system", "content": SYSTEM.format(show=" for " + styles.where(cfg) if styles.where(cfg) else "",
                                                        popup_max=cfg.edit.popup_max,
                                                        broll_max=cfg.broll.max_per_clip)},
            {"role": "user", "content": f"CLIP TITLE: {clip.get('title', '')}\n\nTRANSCRIPT:\n{text}"}]
    try:
        out = llm.chat(cfg.llm, msgs, temperature=0.3)
        return out if isinstance(out, dict) else {}
    except llm.LLMError as e:
        print(f"  edit pass failed ({e}); using loudness only")
        return {}


# ---------------------------------------------------------------- audio loudness
def word_loudness(video, start, end, words, sr=16000):
    """Loudness z-score per word (local, FFmpeg + numpy)."""
    cmd = ["ffmpeg", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(video),
           "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    a = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    if not len(a) or not words:
        return np.zeros(len(words))
    db = []
    for w in words:
        seg = a[max(0, int((w["start"] - start) * sr)): max(0, int((w["end"] - start) * sr))]
        db.append(20 * np.log10(np.sqrt(np.mean(seg ** 2)) + 1e-9) if len(seg) else -90.0)
    db = np.array(db)
    return (db - np.median(db)) / (db.std() or 1.0)


def mark_loud(video, segs, sr=8000, z=1.6, ratio=0.12):
    """Flag transcript segments where the sound jumps well above its surroundings (shouting, laughter,
    a crowd). Each second is compared with the two minutes around it, so a loud stream isn't all
    marked. At most `ratio` of the segments are flagged. Returns how many were."""
    cmd = ["ffmpeg", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    db = []
    while True:                                   # one second at a time: long streams don't fill the memory
        raw = p.stdout.read(sr * 2)
        if len(raw) < 2:
            break
        a = np.frombuffer(raw[:len(raw) // 2 * 2], np.int16).astype(np.float32) / 32768.0
        db.append(20 * np.log10(np.sqrt(np.mean(a ** 2)) + 1e-6))
    p.wait()
    if len(db) < 20 or not segs:
        return 0
    db = np.array(db)
    score = np.zeros(len(db))
    for i in range(len(db)):
        near = db[max(0, i - 60): i + 61]
        score[i] = (db[i] - np.median(near)) / max(float(near.std()), 1.5)
    ranked = []
    for k, s in enumerate(segs):
        nxt = segs[k + 1]["start"] if k + 1 < len(segs) else s["end"] + 3
        a, b = int(s["start"]), int(min(max(s["end"], min(nxt, s["end"] + 4)), len(db))) + 1   # a scream often comes just after the words
        if a < len(db):
            ranked.append((float(score[a:b].max()), k))
    ranked = sorted((r for r in ranked if r[0] >= z), reverse=True)[: max(1, int(len(segs) * ratio))]
    for _v, k in ranked:
        segs[k]["loud"] = True
    return len(ranked)


# ---------------------------------------------------------------- plan
def _fit_flash(a, b, words, fmin, fmax):
    """The teaser must be the WHOLE located phrase: trimming produced fragments like
    "that majority" in testing, which make a bad hook. Too long or too short -> no teaser."""
    if not (fmin <= b - a <= fmax):
        return None
    return a, b


def build_plan(clip, segs, shots, raw, loud, cfg, sanitize=lambda s: s, seen_prompts=()):
    """Edit plan on the output timeline. raw: LLM dict (may be {}). shots: Stage 2 shot list.
    seen_prompts: B-roll (t0, t1, prompt) already used by earlier clips of the episode."""
    seen_prompts = list(seen_prompts)
    ec = cfg.edit
    start, end = clip["start"], clip["end"]
    dur = end - start
    words = clip_words(segs, start, end)
    transcript = " ".join(w["word"] for w in words)
    notes = Counter()

    # 1. flash-forward teaser
    flash = None
    if ec.flash_forward and raw.get("flash"):
        loc = locate(raw["flash"], words)
        if loc and loc[0] - start >= 5.0:
            fit = _fit_flash(loc[0], loc[1], words, ec.flash_min, ec.flash_max)
            if fit:
                flash = {"src_start": round(fit[0], 3), "dur": round(fit[1] - fit[0], 3),
                         "text": " ".join(w["word"].strip() for w in words if fit[0] <= w["start"] < fit[1])}
        if not flash:
            notes["flash phrase not usable"] += 1
    F = flash["dur"] if flash else 0.0

    cuts = [s["t"] for s in shots[1:]]

    def clear_of_cuts(a, b):
        """Shrink [a, b] so it doesn't cross a camera cut; None if too short."""
        for c in cuts:
            if a < c < b:
                if c - a >= 1.0:
                    b = c - 0.05
                else:
                    return None
        return (a, b) if b - a >= 1.0 else None

    # 2. punch-in zooms: LLM emphasis lines first, then loudness peaks
    spans = []
    if ec.zoom:
        for ph in (raw.get("emphasis") or [])[:4]:
            loc = locate(ph, words)
            if not loc:
                notes["emphasis line not found"] += 1
                continue
            a, b = loc[0] - start - 0.1, min(loc[1] - start + 0.3, loc[0] - start + 4.0)
            spans.append((a, b, ec.zoom_scale, "emphasis"))
        if len(loud):
            for i in np.argsort(-loud):
                if loud[i] < ec.loud_z:
                    break
                a = words[i]["start"] - start - 0.1
                spans.append((a, a + 1.8, ec.zoom_scale, "loud"))
    zooms = []
    for a, b, s, kind in spans:  # keep in priority order, no overlaps, >= 3s apart
        a, b = max(0.2, a), min(dur - 0.2, b)
        ab = clear_of_cuts(a, b)
        if not ab:
            continue
        if all(ab[1] + 3.0 <= z[0] or ab[0] >= z[1] + 3.0 for z in zooms):
            zooms.append((ab[0], ab[1], s, kind))
    zooms = [z for z in zooms if z[3] == "emphasis"] + [z for z in zooms if z[3] == "loud"][:2]

    # 3. keyword pop-ups
    popups = []
    if ec.popups:
        for p in (raw.get("popups") or []):
            if not isinstance(p, dict):
                continue
            text = sanitize(str(p.get("text", ""))).strip().upper()
            loc = locate(p.get("phrase") or p.get("text", ""), words)
            if not loc or not popup_text_ok(text, transcript):
                notes["pop-up rejected (not in transcript)"] += 1
                continue
            # time it to the keyword itself, not the start of a long sentence
            inside = [w for w in words if loc[0] - 0.01 <= w["start"] <= loc[1]]
            kw = locate(text, inside, min_ratio=0.6)
            if kw:
                loc = kw
            t = loc[0] - start
            if t < 1.0 or t > dur - 1.5 or any(abs(t - q[0]) < 3.0 for q in popups):
                continue
            popups.append((t, text))
            if len(popups) >= ec.popup_max:
                break

    # 4. B-roll cutaways: after the hook, never over a reaction shot, >= 8s apart
    brolls = []
    bc = cfg.get("broll") or {}
    if bc.get("enabled") and raw.get("broll"):
        from .broll import clean_prompt, proper_nouns
        banned = proper_nouns(transcript)
        reactions = [(s["t"], shots[j + 1]["t"] if j + 1 < len(shots) else dur)
                     for j, s in enumerate(shots) if s.get("kind") == "reaction"]
        for b in raw["broll"]:
            if not isinstance(b, dict) or not b.get("prompt"):
                continue
            loc = locate(b.get("phrase", ""), words)
            if not loc:
                notes["b-roll phrase not found"] += 1
                continue
            t0 = loc[0] - start
            t1 = t0 + bc["secs"]
            if t0 < bc["not_before"] or t1 > dur - 1.0:
                continue
            if any(t0 < r1 and t1 > r0 for r0, r1 in reactions) or any(abs(t0 - q[0]) < 8.0 for q in brolls):
                continue
            prompt = clean_prompt(b["prompt"], banned)
            if len(prompt.split()) < 4:
                notes["b-roll skipped (scene had text, faces or names)"] += 1
                continue
            if any(SequenceMatcher(None, prompt.lower(), q[2].lower()).ratio() > 0.7 for q in brolls + seen_prompts):
                notes["b-roll prompt repeats another one"] += 1
                continue
            brolls.append((t0, t1, prompt))
            if len(brolls) >= bc["max_per_clip"]:
                break

    # 5. never more than max_static seconds without a visual change (after the hook)
    if ec.zoom:
        for _ in range(10):
            events = sorted({0.0, dur} | set(cuts) | {z[0] for z in zooms} | {z[1] for z in zooms}
                            | {p[0] for p in popups} | {b[0] for b in brolls} | {b[1] for b in brolls})
            gaps = [(b - a, a, b) for a, b in zip(events, events[1:]) if b - a > ec.max_static]
            if not gaps:
                break
            _, a, b = max(gaps)
            mid = (a + b) / 2
            cand = min(words, key=lambda w: abs(w["start"] - start - mid)) if words else None
            if not cand:
                break
            z0 = max(a + 0.5, cand["start"] - start - 0.1)
            ab = clear_of_cuts(z0, min(z0 + 2.5, b - 0.3))
            if not ab:
                ab = (mid - 1.0, mid + 1.0)  # no word nearby: centre of the gap
            zooms.append((ab[0], ab[1], ec.zoom_filler_scale, "filler"))
            notes["filler zooms added"] += 1

    # shift everything onto the output timeline
    zooms_out = [(round(a + F, 3), round(b + F, 3), s) for a, b, s, _ in sorted(zooms)]
    if flash:
        if ec.flash_zoom > 1.0:
            zooms_out.insert(0, (0.0, round(F, 3), ec.flash_zoom))
    return {
        "offset": F,
        "flash": flash,
        "zooms": zooms_out,
        "zoom_kinds": dict(Counter(z[3] for z in zooms)),
        "popups": [(round(t + F, 3), txt) for t, txt in sorted(popups)],
        "broll": [(round(a + F, 3), round(b + F, 3), p) for a, b, p in sorted(brolls)],
        "total": round(F + dur, 3),
        "notes": dict(notes),
    }
