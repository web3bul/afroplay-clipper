"""Stage 2: pick clip moments with the LLM, then enforce the rules in code.

The LLM proposes; code decides. Every proposal goes through:
  snap to Whisper segments -> make sure it opens on its hook -> trim leading filler
  -> length / score / tag checks -> dedupe.
Rejections are returned with reasons so prompts and thresholds can be tuned.

Named selection.py, not select.py, so it never shadows the stdlib `select` module.
"""
import json
import re

from . import llm, styles
from .util import fmt, progress

HOOK_TYPES = {"bold_claim", "surprising_fact", "question", "story_opener", "hot_take"}
HOOK_ALIASES = {  # wording models use instead of the five names above
    "statement": "bold_claim", "claim": "bold_claim", "bold_statement": "bold_claim", "assertion": "bold_claim",
    "fact": "surprising_fact", "statistic": "surprising_fact", "stat": "surprising_fact", "surprising": "surprising_fact",
    "story": "story_opener", "anecdote": "story_opener", "personal_story": "story_opener", "narrative": "story_opener",
    "opinion": "hot_take", "controversial": "hot_take", "hot_opinion": "hot_take", "take": "hot_take",
    "rhetorical_question": "question",
}
OUTPUT_RESERVE = 800  # tokens kept free for the model's JSON reply
FILLER = {"um", "uh", "erm", "er", "hmm", "mm", "yeah", "okay", "ok", "so", "well", "like", "and"}

# Who the clips are for, the clip types and the opening line come from the Style (see styles.py).
SYSTEM = """{role}

{audience}CLIP TYPES{types_note}. Tag each clip with the closest one, or "other":
{types}

{principle}RULES
1. The first 3 seconds decide everything. The clip's FIRST sentence must be a bold_claim, surprising_fact, question, story_opener or hot_take. If the best material starts weak, start the clip later, on a strong sentence. Never open on filler, greetings or a host question, unless the question itself is the hook.
2. Self-contained. A stranger must understand it with zero context. No openers that point back to something earlier ("that's why", "like I said", "he", "it").
3. Length is decided by the content: {min_len}s minimum, {max_len}s hard cap. Most clips are {min_len}-{typical_max}s. Only a strong, complete story runs longer. Never pad: end the moment the point lands.
   CHECK THE MATH: end minus start must be at least {min_len}. Each transcript line is roughly 10 seconds, so a clip usually spans {lines_lo} to {lines_hi} consecutive lines. A strong question is a great hook: start on it and run through the full answer.
4. Start and end on sentence boundaries. Use the timestamps shown.
5. Skip intros, outros, sponsor reads, small talk and technical issues.
6. Score honestly, 1-10. 8 or more means you would post it today. Most moments are not clips. Returning fewer clips, or none, is fine.{extra_rules}

OUTPUT: ONLY a JSON object in this shape:
{{"clips": [{{"start": 123.4, "end": 171.0, "hook": "the exact first sentence of the clip, verbatim from the transcript", "hook_type": "question", "title": "short title, max 8 words", "clip_type": "{example_type}", {example_audience}"score": 8, "standalone": true, "reason": "one sentence on why it works"}}]}}
If nothing qualifies, return {{"clips": []}}."""

USER = """{examples}Pick up to {n} clips from this transcript chunk. Each line is [start-end seconds] text.

TRANSCRIPT:
{transcript}"""


# ---------------------------------------------------------------- prompt
def window_settings(cfg):
    """(chunk length in seconds, clips to ask for per chunk). Online models have a much larger
    context, so they get bigger chunks: fewer requests, and the fixed examples/profile text is
    sent fewer times (that text is most of every prompt)."""
    sc = cfg.select
    if cfg.llm.get("online") and sc.get("window_online"):
        return int(sc.window_online), int(sc.get("clips_per_chunk_online") or sc.clips_per_chunk)
    return int(sc.window), int(sc.clips_per_chunk)


def system_prompt(cfg):
    """The instructions for picking clips, worded for the Style in use."""
    sc = cfg.select
    types = styles.exact(cfg, "types") or styles.GENERIC_TYPES
    aud = styles.exact(cfg, "audiences") or []
    lo, hi = styles.lengths_hint(cfg)
    show = styles.where(cfg)
    role = styles.exact(cfg, "editor_role") or (
        f"You are a short-form video editor{' for ' + show if show else ''}. You find the best moments in long videos and turn them into short clips people watch to the end.")
    note, principle = styles.exact(cfg, "types_note"), styles.exact(cfg, "principle")
    loud = ("\n7. Lines marked (LOUD) are where someone shouted, laughed or the room got loud. Those are often the best moments: "
            "check them first, and include the few seconds before that show why." if sc.get("loud_marked") else "")
    return SYSTEM.format(
        role=role, min_len=int(sc.min_len), max_len=int(sc.max_len), typical_max=int(sc.typical_max), lines_lo=lo, lines_hi=hi,
        audience=("AUDIENCE, in priority order. Tag each clip with who it serves, primary first:\n"
                  + "\n".join(f"{i}. {a['id']}: {a['hint']}" for i, a in enumerate(aud, 1)) + "\n\n") if aud else "",
        types_note=f" ({note})" if note else "", types="\n".join(f"- {t['id']}: {t['hint']}" for t in types),
        principle=f"PRINCIPLE: {principle}\n\n" if principle else "", extra_rules=loud,
        example_type=styles.exact(cfg, "example_type") or types[0]["id"],
        example_audience=f'"audience": {json.dumps(styles.exact(cfg, "example_audience") or [aud[0]["id"]])}, ' if aud else "")


def build_messages(chunk, cfg, profile="", examples=""):
    """profile: the Style's guide text. examples: reference clips, for Styles that use them."""
    sc = cfg.select
    system = system_prompt(cfg)
    if profile.strip():
        system += f"\n\n{styles.guide_title(cfg)} (follow it):\n" + profile.strip()
    blocks = merge_blocks(chunk, sc.prompt_block)
    text = "\n".join(f"[{s['start']:.1f}-{s['end']:.1f}] {'(LOUD) ' if s.get('loud') else ''}{s['text']}" for s in blocks)
    user = USER.format(examples=(examples.strip() + "\n\n") if examples.strip() else "",
                       n=window_settings(cfg)[1], transcript=text)
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


# ---------------------------------------------------------------- transcript helpers
def _ends_sentence(text):
    return text.rstrip().endswith((".", "?", "!"))


def merge_blocks(segs, target=10.0):
    """Merge Whisper's short segments (often ~2s) into ~target-second lines that end on a
    sentence, for the PROMPT ONLY. The model judges duration far better from a few dozen
    10s lines than from hundreds of 2s ones. Snapping still uses the real segments."""
    blocks, cur = [], []
    for s in segs:
        cur.append(s)
        dur = cur[-1]["end"] - cur[0]["start"]
        if (dur >= target and _ends_sentence(s["text"])) or dur >= target * 2:
            blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)
    return [{"start": b[0]["start"], "end": b[-1]["end"], "text": " ".join(x["text"] for x in b),
             "loud": any(x.get("loud") for x in b)} for b in blocks]


def chunk_segments(segs, window=480, overlap=60):
    """Split transcript into windows that fit the local model's context.
    overlap should be >= max clip length so a story crossing a boundary is fully inside one chunk."""
    if not segs:
        return []
    step = max(window - overlap, 30)
    chunks, start, end_time = [], 0.0, segs[-1]["end"]
    while start < end_time:
        chunk = [s for s in segs if start <= s["start"] < start + window]
        if chunk:
            chunks.append(chunk)
        start += step
    return chunks


def _norm(s):
    return re.sub(r"[^a-z0-9' ]+", " ", str(s).lower()).split()


def _words_from(segs, a, b):
    return [w for s in segs for w in s.get("words", []) if a - 0.05 <= w["start"] < b]


def _overlap(needle, hay):
    if not needle:
        return 0.0
    pool = set(hay)
    return sum(t in pool for t in needle) / len(needle)


# ---------------------------------------------------------------- per-clip enforcement
def snap(clip, segs, max_len):
    """Snap LLM timestamps to Whisper segment boundaries and enforce the hard cap.
    The minimum is handled later by extend_to_min. Returns (clip, None) or (None, reason)."""
    try:
        cs, ce = float(clip["start"]), float(clip["end"])
    except (KeyError, TypeError, ValueError):
        return None, "missing or unreadable timestamps"
    if ce <= cs:
        return None, "end is before start"
    starts = [s["start"] for s in segs]
    ends = [s["end"] for s in segs]
    st = max([x for x in starts if x <= cs + 0.5], default=starts[0])
    en = min([x for x in ends if x >= ce - 0.5], default=ends[-1])
    if en - st > max_len:
        en = max([x for x in ends if st < x <= st + max_len], default=None)
        if en is None:  # no segment boundary fits under the cap; never cut mid-sentence
            return None, f"no sentence boundary within the {max_len:.0f}s cap"
    out = dict(clip)
    out["start"], out["end"] = round(st, 2), round(en, 2)
    return out, None


def extend_to_min(clip, segs, min_len, slack=30.0):
    """Short pick (often a question hook): keep the start, extend the END to the first
    sentence end at or past min_len, at most `slack` seconds further. Flagged for review.
    Returns (clip, None) or (None, reason)."""
    dur = clip["end"] - clip["start"]
    if dur >= min_len:
        return clip, None
    target = clip["start"] + min_len
    cands = [s for s in segs if target <= s["end"] <= target + slack]
    pick = [s for s in cands if _ends_sentence(s["text"])] or cands
    if not pick:
        return None, f"too short ({dur:.0f}s) and no sentence end within {slack:.0f}s past {min_len:.0f}s"
    out = dict(clip)
    out["end"] = round(pick[0]["end"], 2)
    out.setdefault("warnings", []).append(
        f"model picked {dur:.0f}s; extended to {out['end'] - out['start']:.0f}s to reach the "
        f"{min_len:.0f}s minimum. Check it ends on a complete thought.")
    return out, None


def align_hook(clip, segs, search=30.0):
    """Make sure the clip opens on the hook the LLM named.
    LLM timestamps drift; if the hook sentence starts a little later, move the start to it
    (and the end too if that leaves nothing; extend_to_min then restores the length).
    Returns (clip, warning or None)."""
    hook = _norm(clip.get("hook", ""))[:8]
    if not hook:
        return clip, "no hook text returned"
    st, en = clip["start"], clip["end"]
    opening = _norm(" ".join(w["word"] for w in _words_from(segs, st, st + 3.5)))
    if not opening:  # no word timestamps: fall back to the first segment's text
        opening = _norm(next((s["text"] for s in segs if s["start"] >= st - 0.05), ""))[: len(hook) + 4]
    if _overlap(hook, opening) >= 0.6:
        return clip, None
    best = None
    for s in segs:
        if st < s["start"] <= st + search:
            score = _overlap(hook, _norm(s["text"])[: len(hook) + 4])
            if score >= 0.6 and (best is None or score > best[0]):
                best = (score, s["start"], s["end"])
    if best:
        out = dict(clip)
        out["start"] = round(best[1], 2)
        out["end"] = max(en, round(best[2], 2))
        return out, None
    return clip, "hook sentence not found at the clip start"


def trim_filler(clip, segs, max_trim=1.5):
    """Drop leading filler words ("so", "um", "yeah") so the hook lands in the first second."""
    st = clip["start"]
    for w in _words_from(segs, st, st + max_trim + 1.0):
        tok = _norm(w["word"])
        if not tok or (all(t in FILLER for t in tok) and w["start"] - st < max_trim):
            continue
        if w["start"] > st + 0.05:
            out = dict(clip)
            out["start"] = round(max(w["start"] - 0.05, st), 2)
            return out
        break
    return clip


def validate(clip, sc):
    """Normalise tags and apply the hard rules. Returns (clip, None) or (None, reason)."""
    c = dict(clip)
    ht = re.sub(r"[\s-]+", "_", str(c.get("hook_type", "")).strip().lower())
    ht = HOOK_ALIASES.get(ht, ht)
    if ht not in HOOK_TYPES:
        # The label is the model's wording, not evidence the hook is weak (a good 46s clip was
        # once thrown away because it said "statement"). Keep it, rank it lower, flag it.
        c["hook_type"] = "unlabelled"
        c["_penalty"] = c.get("_penalty", 0) + 1
        c.setdefault("warnings", []).append("the model did not name the hook type: check the opening line")
        if not str(c.get("hook", "")).strip():
            return None, "no hook text"
    else:
        c["hook_type"] = ht
    if c.get("standalone") is False:
        return None, "model says it needs context"
    ct = str(c.get("clip_type", "other")).strip().lower()
    types, known = dict(sc.get("types") or {}), sc.get("audiences") or {}
    c["clip_type"] = ct if ct in types else "other"
    c["type_label"] = types.get(c["clip_type"], "Other")
    aud = c.get("audience") or []
    if isinstance(aud, str):
        aud = [aud]
    c["audience"] = [a for a in (str(x).strip().lower() for x in aud) if a in known]
    c["audience_labels"] = [known[a] for a in c["audience"]]
    if known and not c["audience"]:
        c.setdefault("warnings", []).append("no valid audience tag")
    try:
        c["score"] = min(10.0, max(1.0, float(c.get("score", 5))))
    except (TypeError, ValueError):
        c["score"] = 5.0
    c["score"] -= c.pop("_penalty", 0)
    dur = c["end"] - c["start"]
    if dur < sc.min_len:
        return None, f"too short after trimming ({dur:.0f}s)"
    if c["score"] < sc.min_score:
        return None, f"score {c['score']:.0f} below {sc.min_score}"
    if dur > sc.typical_max and c["score"] < sc.long_min_score:
        return None, f"{dur:.0f}s needs score {sc.long_min_score}+, got {c['score']:.0f}"
    return c, None


def process(raw, segs, sc):
    """Run one LLM proposal through every rule. Returns (clip, None) or (None, reason)."""
    c, why = snap(raw, segs, sc.max_len)
    if c is None:
        return None, why
    c, warn = align_hook(c, segs, sc.hook_search)
    if warn:
        c.setdefault("warnings", []).append(warn)
        c["_penalty"] = 1  # unverified hook: still allowed, but ranked lower
    c = trim_filler(c, segs)
    c, why = extend_to_min(c, segs, sc.min_len, sc.extend_slack)
    if c is None:
        return None, why
    return validate(c, sc)


def dedupe(clips):
    """Drop clips that overlap a higher-scoring clip by more than 40%."""
    kept = []
    for c in sorted(clips, key=lambda c: -c["score"]):
        if all(
            min(c["end"], k["end"]) - max(c["start"], k["start"])
            <= 0.4 * min(c["end"] - c["start"], k["end"] - k["start"])
            for k in kept
        ):
            kept.append(c)
    return kept


def ask_chunk(ch, cfg, profile, examples, depth=0):
    """One request per chunk. If the provider says the request is too big for its limits
    (HTTP 413, common on free plans), split the chunk in two and ask for each half."""
    try:
        return [llm.chat(cfg.llm, build_messages(ch, cfg, profile, examples))]
    except llm.LLMError as e:
        if "HTTP 413" not in str(e) or depth >= 2 or len(ch) < 12:
            raise
        half = len(ch) // 2
        second_from = ch[half]["start"] - cfg.select.overlap      # keep an overlap so a story at the cut stays whole
        print(" (too big for this model's limit: asking in two parts)", end="", flush=True)
        return (ask_chunk(ch[:half], cfg, profile, examples, depth + 1)
                + ask_chunk([s for s in ch if s["start"] >= second_from], cfg, profile, examples, depth + 1))


# ---------------------------------------------------------------- main entry
def pick_clips(segs, cfg, profile="", examples=""):
    """Returns (clips sorted by start, rejected proposals with reasons)."""
    sc = cfg.select
    print(f"[select] finding moments with {cfg.llm.model}")
    chunks = chunk_segments(segs, window_settings(cfg)[0], sc.overlap)
    if chunks:
        biggest = max(chunks, key=lambda ch: sum(len(s["text"]) for s in ch))
        need = llm.estimate_tokens(build_messages(biggest, cfg, profile, examples)) + OUTPUT_RESERVE
        print(f"  prompt budget: ~{need} of {cfg.llm.num_ctx} tokens")
        if need > cfg.llm.num_ctx:
            print("  WARNING: prompt may not fit the model context and the start would be cut off. "
                  "Lower examples.max_good / select.window, or raise llm.num_ctx.")
    found, rejected = [], []
    failures, last_error, last_kind = 0, "", ""
    for i, ch in enumerate(chunks, 1):
        progress("select", i - 1, len(chunks), f"Reading minutes {fmt(ch[0]['start'])} to {fmt(ch[-1]['end'])}")
        print(f"  chunk {i}/{len(chunks)} ({fmt(ch[0]['start'])} - {fmt(ch[-1]['end'])})", end="")
        try:
            replies = ask_chunk(ch, cfg, profile, examples)
        except llm.LLMError as e:
            print(f"  skipped: {e}")
            failures, last_error, last_kind = failures + 1, str(e), e.kind
            if e.kind == "setup" or (e.kind == "limit" and not found):
                raise  # nothing later will work either: stop and say why
            continue
        proposals = []
        for reply in replies:
            got = reply.get("clips", []) if isinstance(reply, dict) else []
            proposals += got if isinstance(got, list) else []
        kept = 0
        for raw in proposals:
            if not isinstance(raw, dict):
                continue
            c, why = process(raw, segs, sc)
            if c:
                found.append(c)
                kept += 1
            else:
                rejected.append({**raw, "rejected": why})
        print(f"  {kept}/{len(proposals)} kept")
    if chunks and failures == len(chunks):  # every request failed: that is not "no good clips"
        raise llm.LLMError(f"None of the {len(chunks)} requests to the model worked. Last problem: {last_error}", last_kind)
    progress("select", len(chunks), len(chunks), "Chose the best moments")
    clips = dedupe(found)[: sc.max_clips]
    return sorted(clips, key=lambda c: c["start"]), rejected
