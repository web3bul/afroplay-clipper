"""The ONE place the pipeline talks to an LLM.

Targets any OpenAI-compatible /chat/completions endpoint. Default (config.yaml) is local
Ollama at http://localhost:11434/v1. Online mode (a free provider chosen on the Models page)
is the same call with a different base_url, model and key, filled in by src.config.
No other module should import requests for LLM work.

Free tiers are rate limited and picky, so chat() also: waits and retries when the provider
says "too many requests" or has a hiccup, drops JSON mode (and asks for JSON in words) if the
provider rejects it, strips a reasoning model's <think> blocks, and never lets the API key
appear in an error message.
"""
import json
import re
import time
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import requests


class LLMError(RuntimeError):
    """kind: "limit" (the free plan is used up for now), "setup" (key or model is wrong), "busy" or ""."""
    def __init__(self, msg, kind=""):
        super().__init__(msg)
        self.kind = kind


RETRY_WAITS = (6, 20, 45)          # seconds between attempts when no Retry-After is given
MAX_WAIT = 90.0                    # a provider asking for longer than this has run out, not slowed down
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}
_NO_JSON_MODE = set()               # (base_url, model) pairs that rejected response_format


def _is_ollama(cfg):
    return urlparse(cfg.base_url).port == 11434


def _online(cfg):
    return bool(cfg.get("online"))


def _host(cfg):
    return urlparse(cfg.base_url).netloc or cfg.base_url


def _scrub(text, cfg):
    """Remove the API key from anything that might be shown or logged."""
    key = str(cfg.get("api_key") or "")
    text = str(text)
    return text.replace(key, "***") if len(key) >= 6 else text


def _reason(resp, cfg):
    """What the provider wrote about the refusal: (all of it, a short version fit to show)."""
    raw = resp.text[:6000]
    try:
        d = resp.json()
        d = d[0] if isinstance(d, list) and d else d
        e = d.get("error", d) if isinstance(d, dict) else {}
        meta = e.get("metadata") if isinstance(e, dict) and isinstance(e.get("metadata"), dict) else {}
        msg = str(meta.get("raw") or e.get("message") or "") if isinstance(e, dict) else str(e)
    except (ValueError, AttributeError):
        msg = "" if "<" in raw[:200] else raw
    msg = re.sub(r"\s*(in|for) organization \S+", "", msg)
    msg = " ".join(re.sub(r"https?://\S+", "", _scrub(msg, cfg)).split())
    if len(msg) > 220:
        msg = msg[:220].rsplit(" ", 1)[0] + "..."
    return raw, msg


def _asked_wait(resp, raw):
    """Seconds the provider asked us to wait, or None. Retry-After, else its own words ("try again in 7m12s")."""
    head = resp.headers.get("Retry-After") or ""
    try:
        return max(1.0, float(head))
    except ValueError:
        pass
    try:
        return max(1.0, parsedate_to_datetime(head).timestamp() - time.time())
    except (TypeError, ValueError, IndexError):
        pass
    m = re.search(r"(?:try again|retry) in ((?:\d+(?:\.\d+)?\s*(?:ms|h|m|s)\s*)+)", raw, re.I)
    if m:
        unit = {"h": 3600, "m": 60, "s": 1, "ms": .001}
        return max(1.0, sum(float(n) * unit[u.lower()] for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*(ms|h|m|s)", m.group(1), re.I)))
    m = re.search(r'x-ratelimit-reset"?\s*:\s*"?(\d{13})', raw, re.I)         # OpenRouter: a time in milliseconds
    return max(1.0, int(m.group(1)) / 1000 - time.time()) if m else None


def _in_words(sec):
    if sec < 90:
        return "about a minute"
    if sec < 5400:
        return f"about {round(sec / 60)} minutes"
    h = round(sec / 3600)
    return f"about {h} hours" if h < 36 else f"about {round(sec / 86400)} days"


def _used_up(resp, cfg, wait, raw, said):
    """An LLMError when waiting a little can't help (daily limit, no free use, no credit), else None."""
    who = cfg.get("provider") or _host(cfg)
    tail = f' {who} said: "{said}"' if said else ""
    if re.search(r"limit:\s*0\b", raw):
        return LLMError(f"{who} doesn't offer this model on your free plan. Choose another model.{tail}", "limit")
    if re.search(r"insufficient_quota|insufficient (credit|balance|funds)|out of credits", raw, re.I):
        return LLMError(f"Your {who} account has no free use or credit left. Choose another model or service.{tail}", "limit")
    if wait is not None and wait > MAX_WAIT:
        return LLMError(f"{who}'s free limit for this model is used up for now. It asks you to wait {_in_words(wait)}. "
                        f"Try again then, or choose another model.{tail}", "limit")
    # Google names the limit that was hit but still suggests a wait of seconds, which never helps for a daily one
    if re.search(r"PerDay|per-day", raw) or (wait is None and re.search(r"per day|daily|\b[TR]PD\b", raw, re.I)):
        return LLMError(f"{who}'s free limit for today is used up for this model. Try again tomorrow, or choose another model.{tail}", "limit")
    return None


def _strip_thinking(text):
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()


def _post(cfg, url, body, headers, attempts):
    """POST with waits and retries for rate limits and temporary provider errors."""
    last, said = None, ""
    for attempt in range(attempts):
        wait = float(RETRY_WAITS[min(attempt, len(RETRY_WAITS) - 1)])
        try:
            r = requests.post(url, json=body, headers=headers, timeout=cfg.timeout)
        except requests.Timeout:
            last, said = "the provider took too long to answer", ""
        except requests.ConnectionError:
            if _online(cfg):
                raise LLMError(f"Can't reach {_host(cfg)}. Check your internet connection.")
            raise LLMError(f"Can't reach the LLM at {cfg.base_url}. Is Ollama running?")
        else:
            if r.status_code not in RETRY_STATUS:
                return r
            last = f"HTTP {r.status_code}"
            raw, said = _reason(r, cfg)
            asked = _asked_wait(r, raw)
            if r.status_code == 429:
                stop = _used_up(r, cfg, asked, raw, said)
                if stop:
                    raise stop
            wait = min(asked, MAX_WAIT) if asked else wait
        if attempt + 1 < attempts:
            print(f"[llm] {last}: waiting {wait:.0f}s before trying again (attempt {attempt + 2} of {attempts})", flush=True)
            time.sleep(wait)
    tries = f"{attempts} {'try' if attempts == 1 else 'tries'}"
    hint = (" It's busy, or your free limit is used up. Try again in a few minutes, or choose another model."
            if last == "HTTP 429" else " Try again in a moment.")
    tail = f' {cfg.get("provider") or _host(cfg)} said: "{said}"' if said else ""
    raise LLMError(f"The model service kept refusing ({last}) after {tries}.{hint}{tail}", "limit" if last == "HTTP 429" else "busy")


def chat(cfg, messages, json_mode=True, temperature=None, retries=1, attempts=4):
    """Send chat messages; return parsed JSON (json_mode) or the reply text.

    cfg: the `llm` section of config (cfg.llm).
    messages: [{"role": "system"|"user"|"assistant", "content": "..."}]
    On malformed JSON, retries `retries` times, telling the model what went wrong.
    attempts: tries per request when the provider rate-limits or has a temporary error.
    """
    key = (cfg.base_url, cfg.model)
    use_json_format = json_mode and key not in _NO_JSON_MODE
    msgs = list(messages)
    if json_mode and not use_json_format:
        msgs.insert(0, {"role": "system", "content": "Reply with ONLY one valid JSON object. No prose, no code fences."})
    body = {
        "model": cfg.model,
        "messages": msgs,
        "temperature": cfg.temperature if temperature is None else temperature,
        "stream": False,
    }
    if use_json_format:
        body["response_format"] = {"type": "json_object"}
    if _is_ollama(cfg):
        # Ollama-only extra; other servers would reject unknown fields.
        body["options"] = {"num_ctx": cfg.num_ctx}
        if cfg.get("reasoning_effort"):  # "none" stops a thinking model spending minutes before it answers
            body["reasoning_effort"] = cfg.reasoning_effort

    url = cfg.base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {cfg.api_key}"}

    for attempt in range(retries + 1):
        r = _post(cfg, url, body, headers, attempts)
        if r.status_code in (400, 422) and "response_format" in body and re.search(r"response_format|json", r.text, re.I):
            _NO_JSON_MODE.add(key)  # this provider/model can't do JSON mode: ask in words instead
            body.pop("response_format")
            body["messages"] = [{"role": "system", "content": "Reply with ONLY one valid JSON object. No prose, no code fences."}] + body["messages"]
            r = _post(cfg, url, body, headers, attempts)
        if r.status_code in (401, 403):
            raise LLMError(f"{_host(cfg)} rejected the key (HTTP {r.status_code}). Check it on the Models page.", "setup")
        if r.status_code == 404 and _online(cfg):
            raise LLMError(f"{_host(cfg)} doesn't know the model '{cfg.model}'. Pick the exact model ID on the Models page.", "setup")
        if r.status_code != 200:
            raise LLMError(_scrub(f"The model service returned HTTP {r.status_code}: {r.text[:300]}", cfg))
        try:
            text = r.json()["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError):
            raise LLMError(_scrub(f"The model service sent a reply this app can't read: {r.text[:200]}", cfg))
        text = _strip_thinking(text)
        if not json_mode:
            return text
        parsed = _parse_json(text)
        if parsed is not None:
            return parsed
        if attempt < retries:
            body["messages"] = body["messages"] + [
                {"role": "assistant", "content": text},
                {"role": "user", "content": "That was not valid JSON. Reply again with ONLY the JSON object, nothing else."},
            ]
    raise LLMError(f"LLM did not return valid JSON after {retries + 1} attempts. Last reply: {text[:300]}")


def _parse_json(text):
    """Parse JSON, tolerating ```json fences or chatter around a single object."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    a, b = text.find("{"), text.rfind("}")
    if a != -1 and b > a:
        try:
            return json.loads(text[a:b + 1])
        except ValueError:
            pass
    return None


def estimate_tokens(messages):
    """Rough token count (about 3.5 chars per token for English). Good enough for budget warnings."""
    return int(sum(len(m["content"]) for m in messages) / 3.5)


def check(cfg):
    """Fail fast with a readable message if the endpoint, key or model isn't available."""
    if _online(cfg):
        if not (cfg.base_url and cfg.model):
            raise LLMError("No online model is chosen yet. Pick one on the Models page.")
        if not cfg.get("api_key"):
            raise LLMError(f"No key saved for {cfg.get('provider') or 'this provider'}. Add it on the Models page.")
        try:
            r = requests.get(cfg.base_url.rstrip("/") + "/models",
                             headers={"Authorization": f"Bearer {cfg.api_key}"}, timeout=15)
        except requests.RequestException:
            raise LLMError(f"Can't reach {_host(cfg)}. Check your internet connection.")
        if r.status_code in (401, 403):
            raise LLMError(f"{_host(cfg)} rejected the saved key (HTTP {r.status_code}). Update it on the Models page.", "setup")
        return  # other answers (including "no such page") are fine: the first real request tells the rest
    try:
        r = requests.get(cfg.base_url.rstrip("/") + "/models",
                         headers={"Authorization": f"Bearer {cfg.api_key}"}, timeout=5)
    except requests.ConnectionError:
        raise LLMError(f"Can't reach the LLM at {cfg.base_url}. Open Ollama, then: ollama pull {cfg.model}")
    if r.status_code == 200:
        ids = {m.get("id") for m in r.json().get("data", [])}
        if ids and cfg.model not in ids:
            raise LLMError(f"Model '{cfg.model}' not found at {cfg.base_url}. Run: ollama pull {cfg.model}")


def list_models(base_url, api_key, timeout=20):
    """Model IDs a provider offers (for finding the exact ID of a model by name)."""
    try:
        r = requests.get(base_url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {api_key}"},
                         timeout=timeout)
    except requests.RequestException:
        raise LLMError(f"Can't reach {urlparse(base_url).netloc}. Check your internet connection.")
    if r.status_code in (401, 403):
        raise LLMError("The provider rejected the key.")
    if r.status_code != 200:
        raise LLMError(f"The provider doesn't list its models (HTTP {r.status_code}). Type the exact ID instead.")
    try:
        data = r.json()
        items = data.get("data") or data.get("models") or []
        ids = [(m.get("id") or m.get("name") or "") for m in items if isinstance(m, dict)]
    except (ValueError, AttributeError):
        raise LLMError("The provider's model list wasn't readable. Type the exact ID instead.")
    return sorted({re.sub(r"^models/", "", i) for i in ids if i})[:600]


def unload(cfg):
    """Free VRAM before the next GPU stage. Ollama only; a no-op for other endpoints."""
    if not (_is_ollama(cfg) and cfg.get("unload_after_stage", True)):
        return
    p = urlparse(cfg.base_url)
    try:
        requests.post(f"{p.scheme}://{p.netloc}/api/generate",
                      json={"model": cfg.model, "keep_alive": 0}, timeout=30)
    except requests.RequestException:
        pass
