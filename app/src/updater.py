"""One-click updates for the public version. Standard library only.

In the app (ui/server.py):   check() -> download() -> start()
As a separate program:       python updater.py apply|recover <app folder>

Where updates come from: the address in edition.json ("updates"). latest.json there describes the
newest version and is signed with a private key only the owner has. The public half is below, so a
description that was changed by anyone else is refused, and so is a file that doesn't match it.

Installing happens while the app is closed: `apply` waits for it to stop, keeps a copy of every file
it replaces, starts the new version and checks that it answers. If anything fails, the old files go
back and the old version starts again. If the computer is switched off half way, the program that
opens the app runs `recover` first.
"""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

PUBLIC_N = int(
    "D8BD6682F556F4681AFD9D43855EB2BED9BF7FD0FB7D1BF86333ECBF85BF00F4DD696B06ADE13517E55947903E583195"
    "71D604F11F2BDAB9486668B579E13843CC37B090C2F71A0F0E5B63B209EC677B472972F5412041B69678B23D4D03FD3C"
    "9D7B25BFCD9AA8D28A5B55A5EC9AEECB2BCFB49F2D27C0EF97CCFCF3B47C648BA298DF956102A2A46F1F1F1C72E3F5E4"
    "ED403A751801B59E34F21F5BD53731470BB3796D555B1AAF02468120FEB08AB08B4C5B38687538E639D95A8E1E645387"
    "E448B3305952D071C109A90A614BB196BA158B27D8C7AC7FBB77A7E40AA9B09B9D3F2B6CEC50F3AF236E53B488E74BD9"
    "EC413D79FDFA972F68FC549ADA876E33FD7B2C5369BADB7A587FB40580C47EFADEE11FD13F3FC953C15834CF859D9512"
    "02AB5F282C5D0E612B964F1A9CB90C6F576F7A3DD448501F06A538B5718001CF9E8D0AD34FB9B81F748A64D1D510D204"
    "A913C5C4D3E6187DE01DB56E21A64AE1B17D959C6CDD7E66CFB2AF0F20BF5CEDF07AE102D3E9FD13E5939B061A8AD0FD", 16)
PUBLIC_E = 65537
MAX_INFO, MAX_ZIP = 64_000, 60_000_000
KEEP = {"config.local.yaml"}                     # the person's own settings and keys
OWN = ("src", "ui")                              # folders where files an older version left behind are removed
LOCKS = ("requirements.lock", "requirements-nvidia.lock")
NO_WINDOW = 0x08000000


class UpdateError(Exception):
    pass


# ---------------------------------------------------------------- is it really from the owner?
def signed_by_owner(data, sig):
    """RSA PKCS#1 v1.5 with SHA-256: rebuild the exact expected block and compare all of it."""
    size = (PUBLIC_N.bit_length() + 7) // 8
    if len(sig) != size:
        return False
    got = pow(int.from_bytes(sig, "big"), PUBLIC_E, PUBLIC_N).to_bytes(size, "big")
    tail = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(data).digest()
    return got == b"\x00\x01" + b"\xff" * (size - len(tail) - 3) + b"\x00" + tail


def number(v):
    if not re.fullmatch(r"\d{1,4}\.\d{1,4}\.\d{1,4}", str(v)):
        raise UpdateError("The update has no proper version number.")
    return tuple(int(x) for x in str(v).split("."))


def _get(url, limit, say=None, size=0):
    if not re.match(r"https://|http://127\.0\.0\.1:", url):
        raise UpdateError("The update address isn't secure.")
    req = urllib.request.Request(url, headers={"User-Agent": "AfroPlay-Clipper", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            out = bytearray()
            while chunk := r.read(1 << 16):
                out += chunk
                if len(out) > limit:
                    raise UpdateError("The update is larger than expected, so it wasn't used.")
                if say and size:
                    say(min(1.0, len(out) / size))
            return bytes(out)
    except (urllib.error.URLError, OSError):
        raise UpdateError("Couldn't reach the update page. Check your internet connection and try again.")


def read_info(raw):
    """The description inside latest.json, or UpdateError if it isn't the owner's."""
    try:
        d = json.loads(raw.decode("utf-8"))
        text, sig = d["payload"].encode("utf-8"), base64.b64decode(d["signature"], validate=True)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise UpdateError("The update information couldn't be read.")
    if not signed_by_owner(text, sig):
        raise UpdateError("This update isn't signed by the maker of the app, so it was refused.")
    i = json.loads(text)
    number(i["version"])
    if not re.fullmatch(r"app-[\d.]+\.zip", i["file"]) or not re.fullmatch(r"[0-9a-f]{64}", i["sha256"]):
        raise UpdateError("The update information couldn't be read.")
    return i


def check(base, current):
    """The newer version's description, or None when this is the newest."""
    i = read_info(_get(base.rstrip("/") + "/latest.json", MAX_INFO))
    return i if number(i["version"]) > number(current) else None


# ---------------------------------------------------------------- getting it ready (the app is still open)
def folder(root):
    return Path(root) / "update"


def _safe(root, name):
    p = (Path(root) / name).resolve()
    if not p.is_relative_to(Path(root).resolve()) or "\\" in name or ":" in name:
        raise UpdateError("The update has a file outside the app's folder, so it was refused.")
    return p


def download(base, info, root, say=None):
    """Fetch, check and unpack into update/new. Nothing in the app itself changes yet."""
    up, new = folder(root), folder(root) / "new"
    data = _get(f"{base.rstrip('/')}/{info['file']}", MAX_ZIP, say, info.get("size") or 0)
    if hashlib.sha256(data).hexdigest() != info["sha256"]:
        raise UpdateError("The update didn't arrive complete. Try again.")
    shutil.rmtree(up, ignore_errors=True)
    new.mkdir(parents=True)
    pack = up / "app.zip"
    pack.write_bytes(data)
    with zipfile.ZipFile(pack) as z:
        for n in z.namelist():
            _safe(new, n)
        z.extractall(new)
    pack.unlink()
    if json.loads((new / "edition.json").read_text(encoding="utf-8")).get("version") != info["version"] or not (new / "app.py").is_file():
        raise UpdateError("The update isn't complete, so it wasn't used.")


def start(root, pid, port):
    """Hand over to a separate process that waits for this one (pid) to stop."""
    up = folder(root)
    me = up / "updater.py"
    shutil.copy2(__file__, me)
    _write_state(root, phase="ready", pid=pid, port=port)
    log = open(up / "update.log", "a", encoding="utf-8")
    subprocess.Popen([sys.executable, str(me), "apply", str(root)], cwd=str(up), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                     creationflags=NO_WINDOW | 0x00000200, close_fds=True)


def last_result(root):
    """What happened last time, once: {"phase": "done"|"failed", ...} or None."""
    s = _read_state(root)
    if s.get("phase") not in ("done", "failed") or s.get("told"):
        return None
    _write_state(root, **{**s, "told": True})
    return s


# ---------------------------------------------------------------- the separate program
def _state_file(root):
    return folder(root) / "state.json"


def _read_state(root):
    try:
        return json.loads(_state_file(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_state(root, **s):
    f = _state_file(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as h:
        h.write(json.dumps(s))
        h.flush()
        os.fsync(h.fileno())
    for wait in (0, .05, .1, .2, .4, .8, 1.5, 3):  # Windows refuses while the app is reading the file
        time.sleep(wait)
        try:
            return os.replace(tmp, f)
        except PermissionError:
            continue
    raise UpdateError("the update's status couldn't be saved")


def _say(text):
    print(time.strftime("%H:%M:%S ") + text, flush=True)


def _lock(root):
    """Only one updater at a time. Returns the open file, or None if another one holds it."""
    import msvcrt
    f = open(folder(root) / "lock", "a+")
    try:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        return f
    except OSError:
        f.close()
        return None


def _port_open(port):
    import socket
    with socket.socket() as s:
        s.settimeout(.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _wait_closed(port, seconds=40):
    end = time.time() + seconds
    while time.time() < end:
        if not _port_open(port):
            return True
        time.sleep(.3)
    return False


def _put(src, dst):
    """Copy over dst. A program that is running can't be overwritten but can be renamed, so step around it."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".new")
    shutil.copy2(src, tmp)
    for wait in (0, .5, 1, 2, 3):                 # antivirus programs hold new files for a moment
        time.sleep(wait)
        try:
            os.replace(tmp, dst)
            return
        except PermissionError:
            if dst.suffix.lower() == ".exe":
                try:
                    os.replace(dst, dst.with_name(f"{dst.name}.old{int(time.time())}"))
                except OSError:
                    pass
    tmp.unlink(missing_ok=True)
    raise UpdateError(f"{dst.name} is in use by another program")


def _files(base):
    return [p.relative_to(base).as_posix() for p in Path(base).rglob("*") if p.is_file()]


def _swap(root, libs):
    """Keep a copy of what will change, then put the new files in."""
    root, new, old = Path(root), folder(root) / "new", folder(root) / "old"
    names = [n for n in _files(new) if Path(n).name not in KEEP]
    fresh = set(names)
    gone = [f"{d}/{n}" for d in OWN if (root / d).is_dir() for n in _files(root / d)
            if f"{d}/{n}" not in fresh and "__pycache__" not in n]
    shutil.rmtree(old, ignore_errors=True)
    old.mkdir(parents=True)
    for n in names + gone:
        if (root / n).is_file():
            (old / n).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / n, old / n)
    added = [n for n in names if not (root / n).exists()]
    _write_state(root, **{**_read_state(root), "phase": "applying", "added": added, "libs": libs})
    for n in names:
        _put(new / n, _safe(root, n))
    for n in gone:
        (root / n).unlink(missing_ok=True)


def _restore(root):
    root, old, s = Path(root), folder(root) / "old", _read_state(root)
    for n in s.get("added", []):
        _safe(root, n).unlink(missing_ok=True)
    for n in _files(old):
        _put(old / n, _safe(root, n))
    if s.get("libs"):
        _install_libs(root)


def _libs_changed(a, b):
    def read(d, n):
        try:
            return (Path(d) / n).read_text(encoding="utf-8").split()
        except OSError:
            return None
    return any(read(a, n) is not None and read(a, n) != read(b, n) for n in LOCKS)


def _install_libs(root):
    root, up = Path(root), folder(root)
    uv, py = root / "tools" / "uv.exe", root / ".venv" / "Scripts" / "python.exe"
    env = {**os.environ, "UV_CACHE_DIR": str(up / "cache"), "UV_NO_PROGRESS": "1", "UV_LINK_MODE": "copy", "UV_NO_CONFIG": "1"}
    for k in ("PYTHONPATH", "PYTHONHOME", "UV_INDEX_URL", "PIP_INDEX_URL"):
        env.pop(k, None)
    use = [LOCKS[0]] + ([LOCKS[1]] if list((root / ".venv/Lib/site-packages").glob("nvidia_cublas*")) else [])
    for n in use:
        _say(f"installing {n}")
        r = subprocess.run([str(uv), "pip", "install", "--python", str(py), "-r", str(root / n)], env=env, stdin=subprocess.DEVNULL,
                           stdout=sys.stdout, stderr=sys.stdout, creationflags=NO_WINDOW)
        if r.returncode:
            raise UpdateError("the app's libraries couldn't be downloaded")
    shutil.rmtree(up / "cache", ignore_errors=True)


def _run_app(root, port, version, seconds=150):
    """Start the app the way the program does and wait until it answers with this version."""
    state = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AfroPlayClipper"
    state.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", HF_HUB_DISABLE_SYMLINKS_WARNING="1")
    with open(state / "app.log", "w", encoding="utf-8") as out:
        p = subprocess.Popen([str(Path(root) / ".venv/Scripts/python.exe"), "app.py", "--no-browser"], cwd=str(root), stdin=subprocess.DEVNULL,
                             stdout=out, stderr=subprocess.STDOUT, env=env, creationflags=NO_WINDOW)
    end = time.time() + seconds
    while time.time() < end and p.poll() is None:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/version", timeout=3) as r:
                if json.loads(r.read())["version"] == version:
                    return True
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(.5)
    subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
    _wait_closed(port, 10)
    return False


def _version(root):
    try:
        return str(json.loads((Path(root) / "edition.json").read_text(encoding="utf-8")).get("version"))
    except (OSError, ValueError):
        return ""


def _windows_list(root, version):
    """Show the new number in Windows' "Installed apps", if this is the copy listed there."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AfroPlayClipper", 0,
                            winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            if Path(winreg.QueryValueEx(k, "InstallLocation")[0]).resolve() == Path(root).resolve():
                winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, version)
    except (ImportError, OSError):
        pass


def apply(root):
    s, was = _read_state(root), _version(root)
    port = int(s.get("port") or 8765)
    new = _version(folder(root) / "new")
    _say(f"updating {was} to {new}")
    if not new or not _wait_closed(port):
        _write_state(root, phase="failed", version=new, reason="the app didn't close in time")
        return 1
    why = ""
    try:
        libs = _libs_changed(folder(root) / "new", root)
        _swap(root, libs)
        if libs:
            _install_libs(root)
        if not _run_app(root, port, new, 300 if libs else 150):
            why = "the new version didn't start"
    except (UpdateError, OSError, subprocess.SubprocessError) as e:
        why = str(e)
    if not why:
        _write_state(root, phase="done", version=new, before=was)
        _windows_list(root, new)
        _tidy(root)
        _say("done")
        return 0
    _say(f"going back to {was}: {why}")
    try:
        _restore(root)
    except (UpdateError, OSError) as e:           # state stays "applying": the program tries again when it is opened
        _say(f"couldn't go back completely: {e}")
        return 1
    _write_state(root, phase="failed", version=new, before=was, reason=why)
    _tidy(root)
    _run_app(root, port, was)
    return 1


def _tidy(root):
    for d in ("new", "old", "cache"):
        shutil.rmtree(folder(root) / d, ignore_errors=True)
    for f in Path(root).glob("*.exe.old*"):
        try:
            f.unlink()
        except OSError:
            pass                                  # still running: removed next time


def recover(root):
    """Before the app is opened. 0: carry on. 3: an update is being installed right now."""
    s = _read_state(root)
    if s.get("phase") not in ("ready", "applying"):
        return 0
    lock = _lock(root)
    if not lock:
        return 3
    if s["phase"] == "applying" and (folder(root) / "old").is_dir():
        _say("an update was interrupted: putting the previous version back")
        _restore(root)
    _write_state(root, phase="failed", version=s.get("version", ""), reason="the update was interrupted")
    _tidy(root)
    return 0


if __name__ == "__main__":
    what, where = sys.argv[1], Path(sys.argv[2])
    if what == "recover":
        sys.exit(recover(where))
    held = _lock(where)
    sys.exit(apply(where) if held else 3)
