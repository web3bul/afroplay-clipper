"""Layout detection, once per episode (cached as layout.json, preview in layout.png).

  streamyard  composited camera boxes side by side
  wide        one camera, two or more people in frame (in-person interview)
  single      one camera, one person

How: sample ~30 frames across the episode.
  - Faces (MediaPipe on overlapping halves) cluster into horizontal "slots", one per person.
  - StreamYard is recognised by its box edges: a perfectly straight, sharp vertical line
    between two people that spans most of the frame height in most frames. Natural wide
    shots never have one (measured: StreamYard 73-100% of frames, in-person 0%). This is
    robust to mid-episode layout changes (screen shares, solo views) because it is a
    per-frame majority vote, not a whole-episode statistic.
  - Box sides: the strongest straight horizontal/vertical edges around each face.
  - Name tags: a short straight horizontal edge starting at the box's left side, in the
    bottom part of the box.
Override in config.yaml (layout.type / layout.boxes) if detection gets an episode wrong.
"""
import json
from pathlib import Path

import numpy as np

from .faces import HALVES, FaceFinder

STEP = 20            # brightness jump (0-255) that counts as a sharp edge pixel
STRAIGHT = 0.5       # an edge line must be sharp along at least this share of its length
SY_FRAMES = 0.5      # ...in at least this share of sampled frames to call it StreamYard


def _sample(video, n=30, small_w=480):
    import cv2
    cap = cv2.VideoCapture(str(video))
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    small, full = [], []
    for i in range(n):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (0.10 + 0.85 * i / (n - 1))))
        ok, f = cap.read()
        if not ok:
            continue
        rgb = cv2.cvtColor(f, cv2.COLOR_BGR2RGB)
        H, W = rgb.shape[:2]
        small.append(cv2.resize(rgb, (small_w, int(small_w * H / W)), interpolation=cv2.INTER_AREA))
        if i % 2 == 0:
            full.append(rgb)
    cap.release()
    if not small:
        raise RuntimeError(f"Could not read frames from {video}")
    return small, full, (W, H)


def _clusters(xs, n_frames, gap=0.12, min_share=0.2):
    """1-D clustering of face x-centres into person slots (sorted left to right)."""
    xs = sorted(xs)
    groups, cur = [], []
    for x in xs:
        if cur and x - cur[-1] > gap:
            groups.append(cur)
            cur = []
        cur.append(x)
    if cur:
        groups.append(cur)
    return [g for g in groups if len(g) >= min_share * n_frames]


class Edges:
    """Per-frame sharp-edge maps of the sampled frames (small resolution)."""

    def __init__(self, small):
        G = np.stack(small).astype(np.float32).mean(3)
        self.n, self.h, self.w = G.shape
        self.vx = np.abs(np.diff(G, axis=2)) > STEP   # vertical edges, (n, h, w-1)
        self.hy = np.abs(np.diff(G, axis=1)) > STEP   # horizontal edges, (n, h-1, w)

    def col_share(self, c, r0, r1):
        """Median over frames of the share of rows r0..r1 where column c is a sharp edge (±1px)."""
        c = int(np.clip(c, 1, self.w - 3))
        seg = self.vx[:, r0:r1, c - 1:c + 2].any(2).mean(1)
        return float(np.median(seg)), seg

    def row_share(self, r, c0, c1):
        r = int(np.clip(r, 1, self.h - 3))
        return float(np.median(self.hy[:, r - 1:r + 2, c0:c1].any(1).mean(1)))

    def best_col(self, lo, hi, r0, r1):
        lo, hi = int(max(lo, 1)), int(min(hi, self.w - 3))
        if hi <= lo:
            return None, 0.0
        scores = [self.col_share(c, r0, r1)[0] for c in range(lo, hi)]
        k = int(np.argmax(scores))
        return lo + k, scores[k]

    def best_row(self, lo, hi, c0, c1):
        lo, hi = int(max(lo, 1)), int(min(hi, self.h - 3))
        if hi <= lo:
            return None, 0.0
        scores = [self.row_share(r, c0, c1) for r in range(lo, hi)]
        k = int(np.argmax(scores))
        return lo + k, scores[k]

    def nearest_row(self, rows, c0, c1):
        """First row (in the given order, i.e. walking away from the face) that is a straight edge."""
        for r in rows:
            if 1 <= r < self.h - 3 and self.row_share(r, c0, c1) >= STRAIGHT:
                return r
        return None

    def nearest_col(self, cols, r0, r1):
        for c in cols:
            if 1 <= c < self.w - 3 and self.col_share(c, r0, r1)[0] >= STRAIGHT:
                return c
        return None


def _is_streamyard(E, slots):
    """True if a straight sharp vertical line separates neighbouring people in most frames."""
    r0, r1 = int(0.1 * E.h), int(0.75 * E.h)
    splits = []
    for a, b in zip(slots, slots[1:]):
        c, _ = E.best_col((a["cx"] + 0.04) * E.w, (b["cx"] - 0.04) * E.w, r0, r1)
        if c is None:
            return False, []
        _, per_frame = E.col_share(c, r0, r1)
        if (per_frame > 0.6).mean() < SY_FRAMES:
            return False, []
        splits.append(c)
    return True, splits


def _boxes(E, slots, splits):
    w, h = E.w, E.h
    bounds = [0] + splits + [w]
    boxes = []
    for i, s in enumerate(slots):
        x_lo, x_hi = bounds[i], bounds[i + 1]
        fx, fy, fh = s["cx"] * w, s["cy"] * h, s["h"] * h
        span = (int(x_lo + 2), int(x_hi - 2))
        # walk outward from the face: the box side is the NEAREST straight edge, not the strongest
        # (a full-width ticker edge below the box is stronger than the box's own bottom edge)
        bot = E.nearest_row(range(int(fy + 0.6 * fh), h - 2), *span)
        bottom = bot if bot is not None else h
        top_r = E.nearest_row(range(int(fy - 0.8 * fh), 0, -1), *span)
        top = top_r + 1 if top_r is not None else 0
        left, right = x_lo, x_hi  # the split side is already known
        if i == 0:
            c = E.nearest_col(range(int(fx - 0.6 * fh), 0, -1), top, bottom)
            left = c + 1 if c is not None else 0
        if i == len(slots) - 1:
            c = E.nearest_col(range(int(fx + 0.6 * fh), w - 2), top, bottom)
            right = c if c is not None else w
        tag = _tag(E, left, right, top, bottom)
        # Vertical crops stop above the name-tag band so a tag is never cut in half.
        # Tag detection is unreliable on dark backgrounds, so fall back to StreamYard's
        # usual tag position (~82% down the box).
        safe_bottom = tag[1] * h if tag else top + 0.82 * (bottom - top)
        box = {"x": left / w, "y": top / h, "w": (right - left) / w, "h": (bottom - top) / h,
               "slot": s["cx"], "tag": tag, "safe_h": (safe_bottom - top) / h}
        boxes.append(box)
    return boxes


def _tag(E, left, right, top, bottom):
    """StreamYard name tag: a straight horizontal edge that starts at the box's left side and
    runs 8-75% of the box width, in the bottom 40% of the box. Returns [x, y, w, h] or None."""
    bw = right - left
    best = None
    for r in range(int(top + 0.6 * (bottom - top)), int(bottom - 3)):
        row = np.median(E.hy[:, r - 1:r + 2, left:right].any(1), axis=0) > 0.5
        run = 0
        while run < len(row) and (row[run] or (run + 1 < len(row) and row[run + 1])):
            run += 1
        if 0.08 * bw <= run <= 0.75 * bw and (best is None or run > best[1]):
            best = (r, run)
    if not best:
        return None
    r, run = best
    return [left / E.w, r / E.h, run / E.w, (bottom - r) / E.h]


def detect_layout(video, lcfg=None, finder=None):
    lcfg = lcfg or {}
    small, full, (W, H) = _sample(video)
    ff = finder or FaceFinder()
    faces = [f for rgb in full for f in ff.detect_tiled(rgb, HALVES)]
    slots = []
    for g in _clusters([f["cx"] for f in faces], len(full)):
        members = [f for f in faces if g[0] <= f["cx"] <= g[-1]]
        slots.append({"cx": float(np.median([f["cx"] for f in members])),
                      "cy": float(np.median([f["cy"] for f in members])),
                      "h": float(np.median([f["h"] for f in members]))})

    E = Edges(small)
    sy, splits = _is_streamyard(E, slots) if len(slots) >= 2 else (False, [])
    kind = lcfg.get("type") or "auto"
    if kind == "auto":
        kind = "streamyard" if sy else ("wide" if len(slots) >= 2 else "single")
    out = {"type": kind, "size": [W, H], "slots": slots}
    if kind == "streamyard":
        if not splits:  # forced by config but no edges found: split halfway between people
            splits = [int((a["cx"] + b["cx"]) / 2 * E.w) for a, b in zip(slots, slots[1:])]
        out["boxes"] = _boxes(E, slots, splits)
    if lcfg.get("boxes"):  # manual override [[x, y, w, h], ...] as frame fractions
        out["type"] = "streamyard"
        out["boxes"] = [{"x": b[0], "y": b[1], "w": b[2], "h": b[3], "slot": b[0] + b[2] / 2, "tag": None,
                         "safe_h": b[3] * 0.82} for b in lcfg["boxes"]]
    out["_preview"] = np.median(np.stack(small), 0).astype(np.uint8)
    return out


def save_preview(layout, path):
    """Median frame with detected boxes (green), name tags (orange), face slots (cyan)."""
    import cv2
    img = cv2.cvtColor(layout["_preview"], cv2.COLOR_RGB2BGR).copy()
    h, w = img.shape[:2]

    def rect(r, color):
        cv2.rectangle(img, (int(r[0] * w), int(r[1] * h)), (int((r[0] + r[2]) * w) - 1, int((r[1] + r[3]) * h) - 1), color, 2)

    for b in layout.get("boxes", []):
        rect((b["x"], b["y"], b["w"], b["h"]), (0, 255, 0))
        y = int((b["y"] + b["safe_h"]) * h)  # vertical crops stay above this line
        cv2.line(img, (int(b["x"] * w), y), (int((b["x"] + b["w"]) * w) - 1, y), (255, 0, 255), 1)
        if b.get("tag"):
            rect(b["tag"], (0, 140, 255))
    for s in layout["slots"]:
        cv2.circle(img, (int(s["cx"] * w), int(s["cy"] * h)), 6, (255, 255, 0), -1)
    cv2.putText(img, layout["type"], (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
    cv2.imwrite(str(path), img)


def load_or_detect(video, outdir, lcfg=None, finder=None):
    path = Path(outdir) / "layout.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    layout = detect_layout(video, lcfg, finder)
    save_preview(layout, Path(outdir) / "layout.png")
    layout.pop("_preview")
    path.write_text(json.dumps(layout, indent=1), encoding="utf-8")
    return layout
