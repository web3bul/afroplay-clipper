"""The public test version: 30 free days and a feedback form.

A copy is "public" only when edition.json sits next to app.py. The build script writes it; the
owner's own copy has none, so nothing here applies to it.

    {"version": "0.1.0", "days": 30, "feedback": "https://docs.google.com/forms/..."}

The first day is remembered on this computer (a small file and a registry value). Nothing is sent
anywhere. When the days are over, making new clips stops; opening, downloading and sharing the
clips already made keeps working.
"""
import hashlib
import json
import os
import time
from pathlib import Path

from . import mac

ROOT = Path(__file__).resolve().parent.parent
DAY = 86400
KEY = r"Software\AfroPlayClipper"
OVER = "Your free test is over, so new clips can't be made. Everything you already made is still here. Send feedback to tell us what you'd like next."


def info():
    try:
        d = json.loads((ROOT / "edition.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def is_public():
    return bool(info())


def use_bundled_tools():
    """The public version brings its own FFmpeg: put it first on the PATH."""
    f = ROOT / "ffmpeg"
    if (f / ("ffmpeg" if mac.MAC else "ffmpeg.exe")).is_file():
        os.environ["PATH"] = str(f) + os.pathsep + os.environ.get("PATH", "")


# ------------------------------------------------------------------ the first day
def _file():
    if mac.MAC:
        return mac.STATE / "test.dat"
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AfroPlayClipper" / "test.dat"


def _sign(body):
    return hashlib.sha256(f"clipper-test:{body}".encode()).hexdigest()[:16]


def _parse(s):
    """'start|last|signature' -> (start, last), or None if missing or edited."""
    try:
        start, last, sig = str(s).strip().split("|")
        return (float(start), float(last)) if sig == _sign(f"{start}|{last}") else None
    except ValueError:
        return None


def _read_all():
    out = []
    try:
        out.append(_parse(_file().read_text(encoding="utf-8")))
    except OSError:
        pass
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as k:
            out.append(_parse(winreg.QueryValueEx(k, "test")[0]))
    except (ImportError, OSError):
        pass
    return [x for x in out if x]


def _write_all(start, last):
    body = f"{start:.0f}|{last:.0f}"
    s = f"{body}|{_sign(body)}"
    try:
        _file().parent.mkdir(parents=True, exist_ok=True)
        _file().write_text(s, encoding="utf-8")
    except OSError:
        pass
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY) as k:
            winreg.SetValueEx(k, "test", 0, winreg.REG_SZ, s)
    except (ImportError, OSError):
        pass


def status(now=None):
    """{"public": False} for the owner's copy, else days left and the feedback link."""
    d = info()
    if not d:
        return {"public": False}
    now, days = float(now or time.time()), int(d.get("days", 30))
    known = _read_all()
    start = min([k[0] for k in known], default=now)
    last = max([k[1] for k in known] + [now])          # turning the clock back doesn't add days
    if not known or last - max(k[1] for k in known) > 600 or len(known) < (1 if mac.MAC else 2):
        _write_all(start, last)
    left = max(0, days - int((last - start) // DAY))
    link = str(d.get("feedback") or "")
    return {"public": True, "version": str(d.get("version", "")), "days": days, "left": left, "over": left <= 0,
            "updates": str(d.get("updates") or ""),
            "feedback": link.replace("{version}", str(d.get("version", ""))) if link.startswith("https://") else ""}


def over():
    s = status()
    return bool(s.get("over"))
