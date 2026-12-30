"""Who is on screen when: active-speaker shots plus listener reaction cuts, per clip.

1. analyze()   decode the clip at ~8 fps (FFmpeg pipe), run MediaPipe per layout region and
               record, per person slot and sample: face position/size, mouth opening
               (inner lips / face height), smile and surprise (blendshapes).
2. build_shots() the active speaker at each moment is the person whose mouth is moving most
               (std of mouth opening over ~0.8s) while Whisper hears speech. Shots are
               smoothed: a switch needs the other person clearly talking for `switch_after`
               seconds and every shot lasts at least `min_shot`.
3. Reactions:  while one person talks, a clear smile / laugh / surprise on the listener
               (relative to their own baseline) gets a short cut to them. Never in the hook
               (first `no_reaction_before` s), at most one per `min_gap` s.
"""
import subprocess

import numpy as np

from .faces import HALVES

KEYS = ("cx", "cy", "h", "mouth", "jaw", "smile", "surprise")


# ---------------------------------------------------------------- 1. per-sample face data
def _frames(video, start, dur, fps, width):
    """Yield RGB frames of [start, start+dur] at `fps`, scaled to `width`, via an FFmpeg pipe."""
    from .util import probe
    W, H, _ = probe(video)
    w = min(width, W) // 2 * 2
    h = int(round(H * w / W / 2)) * 2
    cmd = ["ffmpeg", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(video),
           "-vf", f"fps={fps},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    size = w * h * 3
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            yield np.frombuffer(buf, np.uint8).reshape(h, w, 3)
    finally:
        p.stdout.close()
        p.wait()


def _regions(layout):
    if layout["type"] == "streamyard":
        return [(b["x"], b["y"], b["w"], b["h"]) for b in layout["boxes"]]
    if layout["type"] == "wide":
        return HALVES
    return [(0.0, 0.0, 1.0, 1.0)]


def _assign(face, layout):
    """Which person slot a detected face belongs to (None for background people)."""
    if layout["type"] == "streamyard":
        for i, b in enumerate(layout["boxes"]):
            if b["x"] <= face["cx"] <= b["x"] + b["w"] and b["y"] <= face["cy"] <= b["y"] + b["h"]:
                return i
        return None
    slots = layout["slots"] or [{"cx": 0.5, "h": face["h"]}]
    i = int(np.argmin([abs(face["cx"] - s["cx"]) for s in slots]))
    s = slots[i]
    if abs(face["cx"] - s["cx"]) > 0.18 or face["h"] < 0.5 * s["h"]:  # too far / too small: a bystander
        return None
    return i


def analyze(video, start, end, layout, finder, fps=8, width=1920):
    """Returns {"t": [...], "slots": [{key: np.array}], "cuts": [t...]} (times relative to start)."""
    n_slots = len(layout["boxes"]) if layout["type"] == "streamyard" else max(1, len(layout["slots"]))
    regions = _regions(layout)
    rows, cuts, prev = [], [], None
    for i, rgb in enumerate(_frames(video, start, end - start, fps, width)):
        t = i / fps
        small = rgb[::16, ::16].mean(2)
        if prev is not None and np.abs(small - prev).mean() > 30:  # hard cut in the source edit
            cuts.append(t)
        prev = small
        row = [None] * n_slots
        for f in finder.detect_tiled(rgb, regions):
            k = _assign(f, layout)
            if k is not None and (row[k] is None or f["h"] > row[k]["h"]):
                row[k] = f
        rows.append((t, row))
    t = np.array([r[0] for r in rows])
    slots = []
    for k in range(n_slots):
        slots.append({key: np.array([r[1][k][key] if r[1][k] else np.nan for r in rows]) for key in KEYS})
    return {"t": t, "slots": slots, "cuts": cuts, "fps": fps}


# ---------------------------------------------------------------- 2. speaker timeline
def _speech_mask(t, words, start, pad=0.25):
    mask = np.zeros(len(t), bool)
    for w in words:
        a, b = w["start"] - start - pad, w["end"] - start + pad
        mask |= (t >= a) & (t <= b)
    return mask


def _rolling_std(x, k):
    out = np.full(len(x), np.nan)
    for i in range(len(x)):
        seg = x[max(0, i - k): i + k + 1]
        seg = seg[~np.isnan(seg)]
        if len(seg) >= max(3, k):
            out[i] = seg.std()
    return out


def speaker_track(an, words, start, scfg):
    """Raw per-sample speaker guess (slot index or -1) and the activity arrays."""
    k = max(1, int(round(scfg["activity_window"] * an["fps"] / 2)))
    act = np.array([_rolling_std(s["mouth"], k) for s in an["slots"]])  # (slots, n)
    speech = _speech_mask(an["t"], words, start)
    guess = np.full(len(an["t"]), -1)
    for i in range(len(an["t"])):
        col = act[:, i]
        if not speech[i] or np.all(np.isnan(col)):
            continue
        order = np.argsort(np.nan_to_num(col, nan=-1))[::-1]
        best = col[order[0]]
        second = col[order[1]] if len(order) > 1 and not np.isnan(col[order[1]]) else 0.0
        if best >= scfg["min_activity"] and best >= scfg["dominance"] * second:
            guess[i] = order[0]
    return guess, act


def smooth(t, guess, scfg, default):
    """Turn per-sample guesses into shots [(t0, slot)] with hysteresis and a minimum length."""
    opening = guess[(t < 3.0) & (guess >= 0)]  # whoever talks most in the first 3 seconds
    cur = int(np.bincount(opening).argmax()) if len(opening) else default
    shots = [[0.0, cur]]
    dt = float(np.median(np.diff(t))) if len(t) > 1 else 0.125
    pending, since, talked = None, None, 0.0
    for ti, g in zip(t, guess):
        if g < 0:          # pause between words: neither cancels nor advances a pending switch
            continue
        if g == cur:       # the current speaker talked again: cancel the switch
            pending = None
            continue
        if g != pending:
            pending, since, talked = g, ti, 0.0
        talked += dt       # only time the other person is actually talking counts
        if talked >= scfg["switch_after"]:
            at = max(since, shots[-1][0] + scfg["min_shot"])
            if at <= ti:
                shots.append([float(at), int(g)])
                cur, pending = int(g), None
    return shots


# ---------------------------------------------------------------- 3. reaction cuts
def add_reactions(shots, an, guess, dur, rcfg):
    """Insert short listener cuts for clear smiles / laughs / surprise. Returns (shots, n_added)."""
    if not rcfg.get("enabled", True) or len(an["slots"]) < 2:
        return shots, 0
    t = an["t"]
    expr = []
    for s in an["slots"]:
        e = np.fmax(s["smile"], s["surprise"] * 0.8)
        base = np.nanmedian(e) if np.any(~np.isnan(e)) else 0.0
        expr.append(np.nan_to_num(e - base, nan=0.0))  # relative to the person's own resting face
    expr = np.array(expr)
    need = max(1, int(round(rcfg["min_hold"] * an["fps"])))

    def speaker_at(x):
        return [s for s in shots if s[0] <= x][-1][1]

    added, last = [], -1e9
    i = 0
    while i < len(t):
        ti = t[i]
        spk = speaker_at(ti)
        listener = [k for k in range(len(an["slots"])) if k != spk]
        hit = None
        for k in listener:
            win = expr[k, i:i + need]
            if len(win) == need and (win >= rcfg["threshold"]).all() and not (guess[i:i + need] == k).any():
                hit = k
                break
        # the reaction shot starts 0.2s before the expression, and must still be after the hook
        ok_time = rcfg["no_reaction_before"] <= ti - 0.2 <= dur - rcfg["length"] - 1.0 and ti - last >= rcfg["min_gap"]
        near_cut = any(abs(ti - s[0]) < 1.0 or abs(ti + rcfg["length"] - s[0]) < 1.0 for s in shots[1:])
        if hit is not None and ok_time and not near_cut:
            t0 = max(0.0, ti - 0.2)
            added.append((t0, t0 + rcfg["length"], hit, spk))
            last = ti
            i += need
            continue
        i += 1
    for t0, t1, who, back in added:
        shots = [s for s in shots if not (t0 < s[0] < t1)]
        shots.append([t0, who, "reaction"])
        shots.append([t1, back])
    shots.sort(key=lambda s: s[0])
    return shots, len(added)


def build_shots(an, words, start, end, cfg):
    """Shot list for one clip: [{"t": seconds from clip start, "slot": i, "kind": ...}]."""
    scfg, rcfg = cfg["speakers"], cfg["reactions"]
    if len(an["slots"]) < 2:
        return [{"t": 0.0, "slot": 0, "kind": "speaker"}], {"reactions": 0}
    guess, _act = speaker_track(an, words, start, scfg)
    counts = np.bincount(guess[guess >= 0], minlength=len(an["slots"]))
    default = int(np.argmax(counts)) if counts.sum() else 0
    shots = smooth(an["t"], guess, scfg, default)
    shots, n_react = add_reactions(shots, an, guess, end - start, rcfg)
    # collapse consecutive duplicates
    out = []
    for s in shots:
        kind = s[2] if len(s) > 2 else "speaker"
        if out and out[-1]["slot"] == s[1] and out[-1]["kind"] == kind:
            continue
        out.append({"t": round(float(s[0]), 2), "slot": int(s[1]), "kind": kind})
    known = guess >= 0
    stats = {"reactions": n_react, "speech_samples_attributed": round(float(known.mean()), 2),
             "face_coverage": [round(float(np.mean(~np.isnan(s["mouth"]))), 2) for s in an["slots"]]}
    return out, stats


# ---------------------------------------------------------------- the guest's name tag
def tag_plan(fmt, layout, shots, side, offset, total, src, out, crop_bottom, gcfg):
    """When and where the guest's name tag may show: (start, end, x, y), x and y as
    shares of the picture, or None for no tag. With two people on screen the owner says which side the guest is on. It is
    never guessed: either person can be the one who talks most, and a wrong name is worse than none."""
    at, secs = gcfg.get("lower_third_at", 3.5), gcfg.get("lower_third_secs", 4.0)
    first, x, y = offset + at, 0.06, 0.60 if fmt == "vertical" else 0.70
    spans = [(0.0, total)]
    boxes = layout.get("boxes") if layout["type"] == "streamyard" else None
    people = len(boxes) if boxes else len(layout.get("slots", []))
    if people >= 2:
        if side not in ("left", "right"):
            return None
        k = 0 if side == "left" else people - 1
        if fmt == "vertical":                    # one person at a time: only the guest's own shots
            ends = [s["t"] + offset for s in shots[1:]] + [total]
            spans = [(s["t"] + offset, e) for s, e in zip(shots, ends) if s["slot"] == k]
        else:                                    # everyone is visible: sit on the guest's side
            edge = boxes[k]["x"] if boxes else layout["slots"][k]["cx"] - 0.12
            w, h = src[0], src[1] * (1 - crop_bottom)
            cw = min(w, h * out[0] / out[1])     # the sides are trimmed when the picture is wider than the output
            x = max(0.06, (edge * w - (w - cw) / 2) / cw + 0.02)
            if boxes:                            # stay clear of the name label the recording already has there
                y = min(y, (boxes[k]["y"] + boxes[k]["safe_h"]) / (h / src[1]) - 0.15)
    fits = []
    for a, b in spans:
        a = max(a + 0.15, first)
        b = min(a + secs, b - 0.15, total - 0.5)
        if b - a >= 1.5:
            fits.append((a, b, x, y))
    good = [f for f in fits if f[1] - f[0] >= 2.5]
    return good[0] if good else max(fits, key=lambda f: f[1] - f[0], default=None)


# ---------------------------------------------------------------- 4. crop windows
def vertical_crops(shots, an, layout, src_w, src_h, out_w, out_h, crop_bottom=0.0):
    """Constant-size 9:16 crop window per shot, in source pixels: (cw, ch, [(t, x, y)])."""
    aspect = out_w / out_h
    boxes = layout.get("boxes") if layout["type"] == "streamyard" else None
    if boxes:
        used = {s["slot"] for s in shots}
        ch = min(min(b["safe_h"] * src_h, b["w"] * src_w / aspect) for i, b in enumerate(boxes) if i in used)
    else:
        ch = src_h * (1 - crop_bottom)
    ch = int(ch) // 2 * 2
    cw = int(ch * aspect) // 2 * 2
    t = an["t"]
    wins = []
    for j, s in enumerate(shots):
        t1 = shots[j + 1]["t"] if j + 1 < len(shots) else 1e9
        sl = an["slots"][s["slot"]] if s["slot"] < len(an["slots"]) else None
        sel = (t >= s["t"]) & (t < t1)
        cx = np.nanmedian(sl["cx"][sel]) if sl is not None and np.any(~np.isnan(sl["cx"][sel])) else np.nan
        cy = np.nanmedian(sl["cy"][sel]) if sl is not None and np.any(~np.isnan(sl["cy"][sel])) else np.nan
        if np.isnan(cx) and sl is not None and np.any(~np.isnan(sl["cx"])):  # face lost in this shot
            cx, cy = np.nanmedian(sl["cx"]), np.nanmedian(sl["cy"])
        if boxes:
            b = boxes[min(s["slot"], len(boxes) - 1)]
            bx0, by0 = b["x"] * src_w, b["y"] * src_h
            bx1, by1 = bx0 + b["w"] * src_w, by0 + b["safe_h"] * src_h
        else:
            bx0, by0, bx1, by1 = 0, 0, src_w, src_h * (1 - crop_bottom)
        if np.isnan(cx):
            cx = (bx0 + bx1) / 2 / src_w
            cy = (by0 + by1) / 2 / src_h
        x = int(np.clip(cx * src_w - cw / 2, bx0, max(bx0, bx1 - cw))) // 2 * 2
        y = int(np.clip(cy * src_h - ch * 0.4, by0, max(by0, by1 - ch))) // 2 * 2
        # where the face sits inside the crop (0-1): punch-in zooms keep this point still
        fx = float(np.clip((cx * src_w - x) / cw, 0, 1))
        fy = float(np.clip((cy * src_h - y) / ch, 0, 1))
        wins.append((s["t"], x, y, round(fx, 3), round(fy, 3)))
    return cw, ch, wins


def landscape_focus(shots, an, crop_bottom=0.0):
    """Per shot, the active speaker's face position in the (full-frame) landscape output."""
    t, out = an["t"], []
    for j, s in enumerate(shots):
        t1 = shots[j + 1]["t"] if j + 1 < len(shots) else 1e9
        sel = (t >= s["t"]) & (t < t1)
        sl = an["slots"][s["slot"]] if s["slot"] < len(an["slots"]) else None
        cx = cy = np.nan
        if sl is not None and np.any(~np.isnan(sl["cx"][sel])):
            cx, cy = np.nanmedian(sl["cx"][sel]), np.nanmedian(sl["cy"][sel])
        if np.isnan(cx):
            cx, cy = 0.5, 0.4
        out.append((s["t"], round(float(cx), 3), round(float(np.clip(cy / (1 - crop_bottom), 0, 1)), 3)))
    return out
