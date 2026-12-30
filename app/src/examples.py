"""Few-shot reference clips (NOT fine-tuning).

examples/good and examples/bad hold clip files plus a notes.txt ("## <filename>" sections
explaining why). Each clip is transcribed once and cached in <paths.cache>/examples.json,
keyed by file size + mtime, so a replaced file is re-transcribed automatically.
The result is a compact text block injected into the selection prompt.
"""
import json
import re
from pathlib import Path

MEDIA = {".mp4", ".mov", ".mkv", ".webm", ".m4a", ".mp3", ".wav"}


def read_notes(folder):
    """Parse notes.txt -> {filename_lower: note}. Text before the first '## ' is ignored."""
    p = Path(folder) / "notes.txt"
    if not p.exists():
        return {}
    notes, current = {}, None
    for line in p.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            current = m.group(1).lower()
            notes[current] = []
        elif current is not None:
            notes[current].append(line)
    return {k: " ".join(" ".join(v).split()) for k, v in notes.items()}


def read_profile(path):
    """Brand profile text with <!-- comments --> stripped. Empty string if missing."""
    p = Path(path)
    if not p.exists():
        return ""
    text = re.sub(r"<!--.*?-->", "", p.read_text(encoding="utf-8"), flags=re.S)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _fingerprint(f):
    st = f.stat()
    return f"{st.st_size}:{int(st.st_mtime)}"


def load_examples(cfg, whisper):
    """Return {"good": [...], "bad": [...]}, each item {name, text, duration, note}.
    Transcribes only clips that are new or changed (whisper is a lazy WhisperSession)."""
    cache_file = Path(cfg.paths.cache) / "examples.json"
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    out, changed = {"good": [], "bad": []}, False
    for kind in ("good", "bad"):
        folder = Path(cfg.paths[f"examples_{kind}"])
        if not folder.exists():
            continue
        notes = read_notes(folder)
        for f in sorted(p for p in folder.iterdir() if p.suffix.lower() in MEDIA):
            key, fp = f"{kind}/{f.name}", _fingerprint(f)
            entry = cache.get(key)
            if not entry or entry.get("fp") != fp:
                print(f"[examples] transcribing {key}")
                segs = whisper.transcribe(f, report=False)
                entry = {
                    "fp": fp,
                    "text": " ".join(s["text"] for s in segs).strip(),
                    "duration": round(segs[-1]["end"] - segs[0]["start"], 1) if segs else 0,
                }
                cache[key], changed = entry, True
            out[kind].append({"name": f.name, "text": entry["text"], "duration": entry["duration"],
                              "note": notes.get(f.name.lower(), "")})
    # drop cache entries for deleted files
    live = {f"{k}/{e['name']}" for k in out for e in out[k]}
    if set(cache) - live:
        cache = {k: v for k, v in cache.items() if k in live}
        changed = True
    if changed:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cache, indent=1, ensure_ascii=False), encoding="utf-8")
    return out


def _excerpt(text, head, tail):
    words = text.split()
    if len(words) <= head + tail:
        return text
    return " ".join(words[:head]) + " [...] " + " ".join(words[-tail:])


def format_examples(examples, ecfg, cfg=None):
    """Compact few-shot block. Clips with notes are preferred; capped by config to save context."""
    def pick(items, n):
        return sorted(items, key=lambda e: (not e["note"], e["name"]))[:n]

    good, bad = pick(examples["good"], ecfg.max_good), pick(examples["bad"], ecfg.max_bad)
    if not good and not bad:
        return ""
    from . import styles
    who = (styles.exact(cfg, "curator") if cfg else "") or "the editor"
    lines = [f"REFERENCE CLIPS that {who} picked by hand. Learn the taste: hooks, "
             "length, what makes a moment work. Do not copy their topics or wording."]
    for label, items, why in (("GOOD", good, "Why it works"), ("BAD", bad, "Why to avoid")):
        for i, e in enumerate(items, 1):
            lines.append(f"\n{label} EXAMPLE {i} ({e['duration']:.0f}s)")
            lines.append(f'Transcript: "{_excerpt(e["text"], ecfg.head_words, ecfg.tail_words)}"')
            if e["note"]:
                lines.append(f"{why}: {e['note']}")
    return "\n".join(lines)
