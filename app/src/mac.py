"""The parts of the app that work differently on a Mac. Nothing here runs on Windows."""
import os
import signal
import subprocess
import sys
from pathlib import Path

MAC = sys.platform == "darwin"
STATE = Path.home() / "Library" / "Application Support" / "AfroPlayClipper"
# caption fonts that only come with Windows -> the closest one every Mac has
FONTS = {"Segoe UI Black": "Arial Black", "Segoe UI": "Helvetica Neue", "Bahnschrift": "DIN Alternate", "Consolas": "Menlo"}


def font(name):
    return FONTS.get(name, name) if MAC else name


def stop_group(pid):
    """Stop a job and everything it started (jobs run in their own process group)."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _helper(*args, timeout=60):
    """The Mac program that opened the app can also show the file window and use the Trash."""
    exe = os.environ.get("CLIPPER_MAC_APP")
    if not exe or not Path(exe).is_file():
        return None
    return subprocess.run([exe, *map(str, args)], capture_output=True, text=True, timeout=timeout)


def trash(path):
    r = _helper("--trash", path)
    return bool(r) and r.returncode == 0 and not Path(path).exists()


def pick_file():
    r = _helper("--pick", timeout=900)
    return r.stdout.strip() if r and r.returncode == 0 else ""


def show(path, select=False):
    subprocess.Popen(["/usr/bin/open", *(["-R"] if select else []), str(path)])
