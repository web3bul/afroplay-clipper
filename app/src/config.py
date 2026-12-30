"""Config loader.

Reads config.yaml (tracked in git, safe defaults), then config.local.yaml next to it (written
by the app, gitignored, holds the offline/online choice and API keys) merged on top, then
dotted-key overrides from the command line.

Offline / online: `mode` is "offline" (default: the local Ollama model) or "online" (an
OpenAI-compatible free provider chosen on the Models page). In online mode the `llm` section is
filled from the `online` block and the key saved for that provider, so every module keeps
reading cfg.llm and nothing else needs to know.
"""
import os
import threading
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
_LOCK = threading.Lock()


class Config(dict):
    """dict with attribute access: cfg.llm.model.

    Config keys win over dict methods, so a section named `copy` or `items` still works
    (cfg.copy is the config section, not dict.copy). Nested sections are converted once
    at load time, so cfg.select is the same object every time and edits to it stick."""

    def __init__(self, data=()):
        super().__init__(data)
        for k, v in self.items():
            if isinstance(v, dict) and not isinstance(v, Config):
                dict.__setitem__(self, k, Config(v))

    def __getattribute__(self, k):
        if not k.startswith("_") and dict.__contains__(self, k):
            return dict.__getitem__(self, k)
        return super().__getattribute__(k)

    def __getattr__(self, k):
        raise AttributeError(k)


def _merge(base, extra):
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def local_path(path=None):
    return (Path(path).resolve().parent if path else ROOT) / "config.local.yaml"


def read_local(path=None):
    p = local_path(path)
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}


def update_local(change, path=None):
    """Read config.local.yaml, let `change(dict)` edit it, write it back atomically."""
    p = local_path(path)
    with _LOCK:
        data = read_local(path)
        change(data)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
        os.replace(tmp, p)
    return data


def _lighten(data):
    """Lighter PC: a small speech model, no image model, less picture work."""
    lm = data.get("light_mode") or {}
    data.setdefault("transcribe", {})["model"] = lm.get("speech_model", "small")
    data.setdefault("broll", {})["enabled"] = False
    data.setdefault("speakers", {})["fps"] = lm.get("face_fps", 5)
    data.setdefault("render", {})["picture_cleanup"] = lm.get("picture_cleanup", "")


def _resolve_mode(data):
    mode = str(data.get("mode") or "offline").strip().lower()
    data["mode"] = mode if mode in ("offline", "online") else "offline"
    llm = data.setdefault("llm", {})
    llm["local_model"] = llm.get("model")
    llm["online"] = data["mode"] == "online"
    if llm["online"]:
        o = data.get("online") or {}
        llm.update(
            provider=o.get("provider", ""), base_url=o.get("base_url", ""), model=o.get("model", ""),
            api_key=(data.get("keys") or {}).get(o.get("provider"), ""),
            num_ctx=32768,                          # only used for the prompt-size warning
            timeout=min(int(llm.get("timeout", 900)), 300),
        )


def describe_llm(cfg):
    """Short label for screens and logs: where the language model runs and which one."""
    llm = cfg["llm"]
    if llm.get("online"):
        return f"Online: {llm.get('model') or 'no model chosen'} ({llm.get('provider') or 'no provider'})"
    return f"Offline: {llm.get('model')}"


def load(path=None, overrides=None):
    """Load config. overrides: {"llm.model": "qwen2.5:7b", "mode": "online", ...} (None values skipped).
    The chosen Style (overrides["style"], else `style` in the settings) is laid over the file's
    values first, so anything asked for on the command line still wins."""
    from . import styles
    overrides = dict(overrides or {})
    p = Path(path) if path else ROOT / "config.yaml"
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    _merge(data, read_local(path))
    asked = overrides.pop("style", None)
    try:
        style = styles.get(asked or data.get("style") or "clean")
    except styles.StyleError:
        if asked:
            raise
        style = styles.get("clean")     # the saved default was deleted: keep the app usable
    styles.apply(data, style)
    asked_light = overrides.pop("light", None)
    data["light"] = bool(data.get("light") if asked_light is None else asked_light)
    if data["light"]:
        _lighten(data)
    for key, val in overrides.items():
        if val is None:
            continue
        node = data
        *parents, last = key.split(".")
        for part in parents:
            node = node.setdefault(part, {})
        node[last] = val
    for k, v in data.get("paths", {}).items():
        data["paths"][k] = str((p.resolve().parent / v).resolve())
    _resolve_mode(data)
    return Config(data)
