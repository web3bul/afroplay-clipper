"""The free-model list: fetched from free.alplab.co, cleaned, remembered, rated for clipping.

What this file does and does not do:
  - Downloads ONE public JSON file. Nothing about you, your videos or your keys is sent.
  - Treats everything in it as untrusted text: it is validated, size-limited and cleaned here,
    and the screen escapes it again before showing it.
  - Never lets the list decide where your API key goes. Each provider's API address and sign-in
    site are pinned below (KNOWN). If the list shows a different address for a known provider,
    or a provider this app hasn't reviewed, it is shown but can't be chosen.
  - Finds NEW models by comparing with what it saw on the previous check (the site's own "added"
    dates can't be used: every entry was added within one two-week window).
"""
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

FEED_URL = "https://free.alplab.co/data/providers.json"
MAX_BYTES = 3_000_000
CHECK_EVERY = 12 * 3600
NEW_FOR_DAYS = 14
EPISODE_REQUESTS = 40      # an hour-long episode: about 11 selection + ~20 copy + 8 edit requests
EPISODE_TOKENS_K = 200     # ... and roughly this many thousand tokens

# Providers this app has reviewed. api_host is where the key is sent; site/key_url is where
# you sign in. Anything else from the list is shown but cannot be chosen.
KNOWN = {
    "Google AI Studio": ("generativelanguage.googleapis.com", "aistudio.google.com", "https://aistudio.google.com/apikey",
                         "Sign in with a Google account, then press Create API key."),
    "Groq": ("api.groq.com", "console.groq.com", "https://console.groq.com/keys",
             "Sign in, then press Create API Key."),
    "OpenRouter (:free)": ("openrouter.ai", "openrouter.ai", "https://openrouter.ai/keys",
                           "Sign in, then press Create Key. One key works for all its free models."),
    "NVIDIA NIM": ("integrate.api.nvidia.com", "build.nvidia.com", "https://build.nvidia.com/",
                   "Sign in, open any model and press Get API Key."),
    "Mistral La Plateforme": ("api.mistral.ai", "console.mistral.ai", "https://console.mistral.ai/api-keys",
                              "Sign in, open API keys and create a new key."),
    "Vercel AI Gateway": ("ai-gateway.vercel.sh", "vercel.com", "https://vercel.com/ai-gateway",
                          "Sign in, open AI Gateway and look for API keys."),
    "OpenCode Zen": ("opencode.ai", "opencode.ai", "https://opencode.ai/zen",
                     "Sign in to the OpenCode Console and create a key."),
    "Z AI (Zhipu)": ("api.z.ai", "z.ai", "https://z.ai/",
                     "Sign in, then look for API keys in the menu."),
    "Cerebras": ("api.cerebras.ai", "cloud.cerebras.ai", "https://cloud.cerebras.ai/platform/",
                 "Sign in, open API keys and create a key. This one needs a payment card."),
}
FLAG_LABEL = {
    "training": "May train on your text", "card": "Needs a payment card", "eval": "Evaluation only",
    "low_tpm": "Slow: low token cap", "failed_count": "Failed requests use your quota", "trial": "Trial credits expire",
}
LOCK = threading.RLock()
_state_dir = {"path": None}


def configure(workspace):
    _state_dir["path"] = Path(workspace)


def _file(name):
    return _state_dir["path"] / name


def _read(name, default):
    try:
        return json.loads(_file(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(name, data):
    p = _file(name)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


# ---------------------------------------------------------------- cleaning what the site sends
def _s(x, n):
    return str(x if x is not None else "")[:n]


def _https(u):
    u = _s(u, 300)
    return u if urlparse(u).scheme == "https" and urlparse(u).netloc else ""


def sanitize(data):
    """Validate and trim the feed. Raises ValueError if it isn't the expected shape."""
    if not isinstance(data, dict) or not isinstance(data.get("providers"), list):
        raise ValueError("The list isn't in the expected format.")
    providers = []
    for p in data["providers"][:40]:
        if not isinstance(p, dict) or not p.get("name"):
            continue
        api = p.get("api") if isinstance(p.get("api"), dict) else {}
        fu = p.get("free_until") if isinstance(p.get("free_until"), dict) else {}
        models = []
        for m in (p.get("models") or [])[:200]:
            if isinstance(m, dict) and m.get("name"):
                models.append({
                    "name": _s(m["name"], 120), "context": _s(m.get("context"), 12) or None,
                    "caps": [_s(c, 20) for c in (m.get("caps") or [])[:8] if isinstance(c, str)],
                    "released": _s(m.get("released"), 10) or None, "added": _s(m.get("added"), 10) or None,
                    "url": _https(m.get("url")),
                })
        providers.append({
            "name": _s(p["name"], 80), "url": _https(p.get("url")), "docs": _https(p.get("docs")),
            "limits_short": _s(p.get("limits_short"), 120), "limits_detail": _s(p.get("limits_detail"), 700),
            "free_until": {"type": _s(fu.get("type"), 20), "detail": _s(fu.get("detail"), 300)},
            "caveats": [{"flag": _s(c.get("flag"), 20), "text": _s(c.get("text"), 300)}
                        for c in (p.get("caveats") or [])[:10] if isinstance(c, dict)],
            "api": {"base_url": _https(api.get("base_url")), "openai_compatible": api.get("openai_compatible") is True},
            "models": models,
        })
    changelog = [{"date": _s(c.get("date"), 10), "text": _s(c.get("text"), 200)}
                 for c in (data.get("changelog") or [])[:30] if isinstance(c, dict)]
    return {"verified": _s(data.get("verified"), 10), "providers": providers, "changelog": changelog}


# ---------------------------------------------------------------- fetching and remembering
def state():
    return _read("models_state.json", {"fetched": None, "attempt": None, "error": None, "baseline_at": None,
                                       "seen": {}, "gone": {}, "diff": {"added": [], "removed": [], "at": None}})


def refresh():
    """Download the list, update what we've seen, and return the new state. Never raises."""
    with LOCK:
        st = state()
        st["attempt"] = time.time()
        try:
            r = requests.get(FEED_URL, timeout=20, stream=True,
                             headers={"User-Agent": "AfroPlayClipper/1.0 (local app; public list check)"})
            r.raise_for_status()
            raw = b""
            for chunk in r.iter_content(65536):
                raw += chunk
                if len(raw) > MAX_BYTES:
                    raise ValueError("The list is unexpectedly large.")
            feed = sanitize(json.loads(raw.decode("utf-8")))
        except requests.RequestException:
            st["error"] = "Couldn't reach free.alplab.co. Check your internet connection and try again."
            _write("models_state.json", st)
            return st
        except (ValueError, UnicodeDecodeError) as e:
            st["error"] = f"The list couldn't be read ({e}). Showing the last good copy."
            _write("models_state.json", st)
            return st
        now = time.time()
        keys = {f"{p['name']}|{m['name']}": (p["name"], m["name"]) for p in feed["providers"] for m in p["models"]}
        if st["baseline_at"] is None:                  # first check: everything is baseline, nothing is "new"
            st["baseline_at"] = now
            st["seen"] = {k: now for k in keys}
            diff = {"added": [], "removed": [], "at": now}
        else:
            added = [k for k in keys if k not in st["seen"]]
            removed = [k for k in st["seen"] if k not in keys and k not in st["gone"]]
            for k in added:
                st["seen"][k] = now
                st["gone"].pop(k, None)
            for k in removed:
                st["gone"][k] = now
            diff = {"added": [{"provider": k.split("|", 1)[0], "name": k.split("|", 1)[1]} for k in added],
                    "removed": [{"provider": k.split("|", 1)[0], "name": k.split("|", 1)[1]} for k in removed],
                    "at": now}
            if added or removed:
                st["diff"] = diff
            else:
                diff = st["diff"]
        st.update(fetched=now, error=None, diff=diff)
        _write("models_feed.json", feed)
        _write("models_state.json", st)
        return st


def feed():
    return _read("models_feed.json", None)


def start_auto_check(get_prefs):
    """Background thread: check at start-up and every 12 hours while the app is open, if switched on."""
    def loop():
        time.sleep(4)
        while True:
            try:
                st = state()
                if get_prefs().get("auto_check", True) and (not st["fetched"] or time.time() - st["fetched"] > CHECK_EVERY):
                    refresh()
            except Exception:
                pass
            time.sleep(900)
    threading.Thread(target=loop, daemon=True).start()


# ---------------------------------------------------------------- rating models for clipping
def parse_context(s):
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kKmM]?)\s*", s or "")
    if not m:
        return None
    return int(float(m.group(1)) * {"": 1, "k": 1000, "m": 1_000_000}[m.group(2).lower()])


def parse_size_b(name):
    """Parameters in billions that do the work, from a model name ("qwen3.8-27b" -> 27).
    Mixture-of-experts names carry the active size ("...-550b-a55b" -> 55, "26b-a4b" -> 4).
    None when the name says nothing. Only a name-based guess: the list has no benchmarks."""
    n = name.lower()
    act = re.search(r"(?<![a-z0-9.])a(\d+(?:\.\d+)?)b(?![a-z0-9])", n)
    if act:
        return float(act.group(1))
    m = re.search(r"(?<![\w.])(\d+(?:\.\d+)?)b(?![a-z0-9])", n)
    return float(m.group(1)) if m else None


def trust(p):
    """(trusted, note) for a provider: only reviewed providers at their pinned address can be chosen."""
    if not p["api"]["openai_compatible"]:
        return False, "Uses a connection style this app can't use yet."
    known = KNOWN.get(p["name"])
    if not known:
        return False, "A provider this app hasn't reviewed yet, so it can't be chosen."
    if urlparse(p["api"]["base_url"]).netloc != known[0]:
        return False, "The list shows a different server address than the one this app trusts. Not selectable."
    return True, ""


def limit_note(p):
    t = p["limits_short"].lower()
    m = re.search(r"(\d[\d,\.]*)\s*(k)?\s*req(?:uests?)?\s*/\s*day", t)
    if m:
        n = float(m.group(1).replace(",", "")) * (1000 if m.group(2) else 1)
        eps = int(n // EPISODE_REQUESTS)
        note = f"About {eps} {'episode' if eps == 1 else 'episodes'} a day" if eps >= 1 else "Less than one episode a day"
    elif "credit" in t:
        note = "Credit based: depends on the model's price"
    else:
        note = "Limits vary: see the provider"
    m = re.search(r"(\d+)\s*k\s*tok(?:ens)?\s*/\s*min", t)
    if m:
        mins = round(EPISODE_TOKENS_K / int(m.group(1)))
        note += f"; about {mins} minutes per episode"
    return note


def rate(p, m, trusted):
    """How well a model suits clipping, in plain words: level good / ok / no, plus the reasons."""
    flags = {c["flag"] for c in p["caveats"]}
    ctx = parse_context(m["context"])
    notes, level = [], "good"
    caps = set(m["caps"])
    if not p["api"]["openai_compatible"] or not trusted:
        return {"level": "no", "notes": ["Can't be used with this app yet"], "ctx": ctx}
    if re.search(r"whisper|embed|tts|rerank|transcrib|guard|moderat", m["name"], re.I) or caps == {"audio"}:
        return {"level": "no", "notes": ["Not a text chat model"], "ctx": ctx}
    if ctx is not None and ctx < 12_000:
        return {"level": "no", "notes": ["Too small to read a transcript"], "ctx": ctx}
    for f in ("training", "card", "eval", "trial", "low_tpm", "failed_count"):
        if f in flags:
            notes.append(FLAG_LABEL[f])
    if "reasoning" in caps:
        notes.append("Thinking model: slower, sometimes fussy about JSON")
    if "code" in caps and not caps & {"vision", "reasoning", "omni"}:
        notes.append("Built for code, may be weaker at conversation")
    return {"level": "ok" if notes else "good", "notes": notes, "ctx": ctx}


def suggestions(rows, baseline_b, hide_training):
    """Models that look worth testing against the local model: bigger and newer, usable, large context."""
    out = []
    for r in rows:
        f = r["fit"]
        if f["level"] == "no" or (r["context_n"] or 0) < 64_000:
            continue
        flags = set(r["provider_flags"])
        if flags & {"card", "eval", "trial"} or (hide_training and "training" in flags):
            continue
        size, rel = r["size_b"], r["released"] or ""
        # "Flash" and "lite" names are the fast, small tiers, so they don't count as bigger.
        top_tier = re.search(r"large|ultra|super|\bpro\b|opus|\bmax\b", r["name"], re.I)
        bigger = size is not None and size >= baseline_b * 1.5
        if rel < "2026-01" or not (bigger or (size is None and top_tier)):
            continue
        if bigger:
            why = f"Bigger and newer than your {baseline_b:g}B model ({size:g}B, released {rel})"
        else:
            why = f"Newer than your {baseline_b:g}B model (released {rel}). Its size isn't listed, so test it"
        out.append({**{k: r[k] for k in ("key", "provider", "name", "context", "released", "size_b")}, "why": why})
    out.sort(key=lambda x: (x["released"], x["size_b"] or 0), reverse=True)
    picked, per = [], {}
    for x in out:                                      # at most two per provider, so the list has variety
        if per.get(x["provider"], 0) < 2:
            picked.append(x)
            per[x["provider"]] = per.get(x["provider"], 0) + 1
    return picked[:6]


def view(keys_saved, hide_training, baseline_label, baseline_b=14.0):
    """Everything the Models page needs. keys_saved: {provider: last4}."""
    st, f = state(), feed()
    base = {"fetched": st["fetched"], "error": st["error"], "first_check": st["baseline_at"] is not None and
            st["fetched"] == st["baseline_at"], "diff": st["diff"], "baseline": baseline_label}
    if not f:
        return {**base, "verified": None, "counts": {"providers": 0, "models": 0, "usable": 0, "new": 0},
                "providers": [], "suggested": [], "changelog": []}
    now, rows, providers, n_new, n_ok = time.time(), [], [], 0, 0
    for p in f["providers"]:
        ok, tnote = trust(p)
        known = KNOWN.get(p["name"])
        flags = [{"flag": c["flag"], "label": FLAG_LABEL.get(c["flag"], c["flag"]), "text": c["text"]} for c in p["caveats"]]
        models = []
        for m in p["models"]:
            key = f"{p['name']}|{m['name']}"
            first = st["seen"].get(key)
            # the first check stamps every model with one identical time: only later arrivals are NEW
            is_new = bool(first and st["baseline_at"] and first > st["baseline_at"] and now - first < NEW_FOR_DAYS * 86400)
            fit = rate(p, m, ok)
            n_new += is_new
            n_ok += fit["level"] != "no"
            models.append({"key": key, "name": m["name"], "context": m["context"], "caps": m["caps"],
                           "released": m["released"], "url": m["url"], "new": is_new, "fit": fit})
            rows.append({"key": key, "provider": p["name"], "name": m["name"], "context": m["context"],
                         "context_n": fit["ctx"], "released": m["released"], "size_b": parse_size_b(m["name"]),
                         "fit": fit, "provider_flags": [c["flag"] for c in p["caveats"]]})
        providers.append({
            "name": p["name"], "trusted": ok, "trust_note": tnote, "site": p["url"],
            "key_url": known[2] if known else "", "key_hint": known[3] if known else "",
            "compatible": p["api"]["openai_compatible"], "limits_short": p["limits_short"],
            "limits_detail": p["limits_detail"], "limit_note": limit_note(p), "free_until": p["free_until"],
            "flags": flags, "has_key": p["name"] in keys_saved, "key_last4": keys_saved.get(p["name"], ""),
            "models": models,
        })
    providers.sort(key=lambda x: (not x["trusted"], x["name"]))
    return {**base, "verified": f["verified"], "changelog": f["changelog"][:8],
            "counts": {"providers": len(providers), "models": len(rows), "usable": n_ok, "new": n_new},
            "providers": providers, "suggested": suggestions(rows, baseline_b, hide_training)}


def provider_api(name):
    """The pinned API base URL of a trusted provider from the latest list, else None."""
    f = feed()
    for p in (f or {}).get("providers", []):
        if p["name"] == name and trust(p)[0]:
            return p["api"]["base_url"]
    return None
