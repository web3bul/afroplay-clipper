"""Stage 4 sound: sound effects, music bed with ducking, loudness normalisation.

SFX: files in assets/sfx whose NAME STARTS WITH whoosh, pop, hit or riser (wav/mp3) are used
if present; otherwise that kind is synthesised here with numpy (royalty-free by construction,
no download). Files with other names are ignored.
Music: a track from assets/music (you supply royalty-free tracks; nothing is synthesised),
looped and faded. Its level is set RELATIVE TO THE CLIP'S SPEECH (music_rel_db below the
voice), not by a fixed gain: tracks are mastered anywhere from -8 to -18 LUFS, so a fixed gain
buried the loud ones. It is then ducked further whenever someone talks (FFmpeg
sidechaincompress keyed by the speech).
Final mix is normalised to -14 LUFS (TikTok / IG / X target).
"""
import hashlib
import re
import subprocess
import wave
from pathlib import Path

import numpy as np

SR = 48000
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".ogg", ".flac"}


# ---------------------------------------------------------------- synthesis
def _env(n, attack, release):
    a, r = max(1, int(attack * SR)), max(1, int(release * SR))
    e = np.ones(n)
    e[:a] = np.linspace(0, 1, a) ** 2
    e[-r:] *= np.linspace(1, 0, r) ** 2
    return e


def _whoosh(rng):
    n = int(0.7 * SR)
    noise = rng.standard_normal(n)
    spec = np.fft.rfft(noise)
    out = np.zeros(n)
    chunks = 24
    for k in range(chunks):  # band-pass that sweeps up then down: the "air" moving past
        centre = 300 + 2600 * np.sin(np.pi * (k + 0.5) / chunks)
        f = np.fft.rfftfreq(n, 1 / SR)
        band = np.exp(-((f - centre) / (centre * 0.6)) ** 2)
        seg = np.fft.irfft(spec * band, n)
        a, b = k * n // chunks, (k + 1) * n // chunks
        out[a:b] = seg[a:b]
    return out * _env(n, 0.35, 0.3)


def _pop(rng):
    n = int(0.12 * SR)
    t = np.arange(n) / SR
    freq = 950 * np.exp(-t * 9)  # quick downward chirp
    return np.sin(2 * np.pi * np.cumsum(freq) / SR) * np.exp(-t * 38)


def _hit(rng):
    n = int(0.55 * SR)
    t = np.arange(n) / SR
    body = np.sin(2 * np.pi * np.cumsum(85 * np.exp(-t * 4) + 40) / SR) * np.exp(-t * 7)
    click = rng.standard_normal(n) * np.exp(-t * 300) * 0.4
    return body + click


def _riser(rng):
    n = int(1.2 * SR)
    t = np.arange(n) / SR
    tone = np.sin(2 * np.pi * np.cumsum(200 + 900 * (t / t[-1]) ** 2) / SR)  # rising pitch sweep
    return tone * _env(n, 1.0, 0.05)


SYNTH = {"whoosh": _whoosh, "pop": _pop, "hit": _hit, "riser": _riser}


def _write_wav(path, x):
    x = x / (np.abs(x).max() or 1) * 0.8
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((x * 32767).astype(np.int16).tobytes())


def sfx_file(kind, assets_dir, cache_dir, salt=0):
    """A user file for `kind` if present (rotated by salt), else a synthesised one (cached)."""
    user = sorted(p for p in Path(assets_dir).glob(f"{kind}*") if p.suffix.lower() in AUDIO_EXT)
    if user:
        return user[salt % len(user)]
    cache = Path(cache_dir) / "sfx"
    cache.mkdir(parents=True, exist_ok=True)
    p = cache / f"{kind}_synth.wav"
    if not p.exists():
        _write_wav(p, SYNTH[kind](np.random.default_rng(7)))
    return p


def loudness(path, start=None, dur=None):
    """Integrated loudness in LUFS of a file, or of a [start, start+dur] window. None if unmeasurable."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}"]
    cmd += ["-i", str(path), "-vn", "-af", "ebur128", "-f", "null", "-"]
    found = re.findall(r"^\s+I:\s+(-?\d+\.?\d*) LUFS", subprocess.run(cmd, capture_output=True, text=True).stderr, re.M)
    return float(found[-1]) if found else None


def music_gain_db(track, speech_lufs, rel_db, total, fallback=-24.0):
    """Gain that puts the part of the track that actually plays (its first `total` seconds,
    which for most tracks is a quieter intro than the whole-track average) `rel_db` below the
    clip's speech loudness, before ducking."""
    tl = loudness(track, 0.0, total)
    if tl is None or speech_lufs is None:
        return fallback
    return float(np.clip(speech_lufs + rel_db - tl, -40.0, 12.0))


def music_track(music_dir, key):
    """Pick a track deterministically per clip (so re-renders keep the same music)."""
    tracks = sorted(p for p in Path(music_dir).glob("*") if p.suffix.lower() in AUDIO_EXT)
    if not tracks:
        return None
    return tracks[int(hashlib.md5(key.encode()).hexdigest(), 16) % len(tracks)]


# ---------------------------------------------------------------- event list
def sfx_events(plan, scfg):
    """[(time, kind, gain_db)] on the output timeline. Sparing by design."""
    ev = []
    if plan.get("flash"):
        ev.append((max(0.0, plan["offset"] - 0.3), "whoosh", scfg["whoosh_db"]))
    for t0, _t1, _p in plan.get("broll", []):
        ev.append((max(0.0, t0 - 0.3), "whoosh", scfg["whoosh_db"]))
    for t, text in plan.get("popups", []):
        kind = "hit" if any(ch.isdigit() for ch in text) else "pop"
        ev.append((t, kind, scfg[f"{kind}_db"]))
    ev.sort()
    out, last = [], -9.0
    for e in ev:  # never two effects within 0.4s of each other
        if e[0] - last >= 0.4:
            out.append(e)
            last = e[0]
    return out


# ---------------------------------------------------------------- FFmpeg graph
def mix_graph(speech, first_input, sfx_inputs, music_input, total, scfg, n_out, music_gain=-24.0):
    """Filter-graph lines that mix speech + SFX + ducked music, normalised.
    speech: label of the speech stream. sfx_inputs: [(input_index, time, gain_db)].
    music_gain: dB applied to the music track (from music_gain_db). Returns (lines, output labels)."""
    lines, mix = [], []
    has_music = music_input is not None
    if has_music:
        lines.append(f"{speech}asplit=2[sp_main][sp_key]")
        mix.append("[sp_main]")
        lines.append(f"[{music_input}:a]atrim=0:{total:.3f},asetpts=PTS-STARTPTS,"
                     f"aresample={SR},volume={music_gain:.1f}dB,"
                     f"afade=t=in:d=1.0,afade=t=out:st={max(0.0, total - 1.5):.3f}:d=1.5[mus]")
        lines.append(f"[mus][sp_key]sidechaincompress=threshold={scfg['duck_threshold']}:"
                     f"ratio={scfg['duck_ratio']}:attack=20:release=400[duck]")
        mix.append("[duck]")
    else:
        mix.append(speech)
    for k, (idx, t, gain) in enumerate(sfx_inputs):
        ms = int(t * 1000)
        lines.append(f"[{idx}:a]aresample={SR},adelay={ms}:all=1,volume={gain}dB[sfx{k}]")
        mix.append(f"[sfx{k}]")
    outs = [f"[aout{i}]" for i in range(n_out)]
    norm = f"loudnorm=I={scfg['lufs']}:TP=-1.5:LRA=11,aresample={SR}"
    if len(mix) == 1:
        lines.append(f"{mix[0]}{norm},asplit={n_out}" + "".join(outs))
    else:
        lines.append("".join(mix) + f"amix=inputs={len(mix)}:normalize=0:duration=first,{norm},"
                     f"asplit={n_out}" + "".join(outs))
    return lines, outs
