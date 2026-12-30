"""Composes a quiet background piece for one clip, on this computer, with numpy only.

Nothing is sampled or copied: every note is synthesised from a random seed, so each clip gets its
own piece and there is nobody to credit. The seed is stored with the clip, so re-rendering gives the
same music. It is written to sit under speech: soft sounds, few notes, no lead in the voice range.

    compose("uplifting", 45.0, seed=123) -> stereo float array at SR
"""
import wave

import numpy as np

SR = 44100
MOODS = {
    "calm": "Calm", "uplifting": "Uplifting", "emotional": "Emotional", "playful": "Playful", "energetic": "Energetic", "tense": "Tense",
}
MAJOR, MINOR = (0, 2, 4, 5, 7, 9, 11), (0, 2, 3, 5, 7, 8, 10)
# tempo range, scale, chord progressions (scale degrees from 0), and how much of each part to use
RECIPES = {
    "calm": dict(bpm=(66, 80), scale=MAJOR, prog=[(0, 4, 5, 3), (0, 2, 3, 3), (3, 0, 4, 5), (0, 5, 3, 4), (5, 3, 0, 4)],
                 keys=("felt", "bell"), pad=1.0, bass=.55, drums=0.0, arp=.45, tune=.35, extra=(.6, .3)),
    "uplifting": dict(bpm=(92, 108), scale=MAJOR, prog=[(0, 4, 5, 3), (3, 4, 0, 5), (0, 3, 5, 4), (5, 3, 0, 4), (0, 5, 1, 4)],
                      keys=("felt", "pluck", "bell"), pad=.8, bass=.8, drums=.55, arp=.8, tune=.5, extra=(.4, .4)),
    "emotional": dict(bpm=(62, 76), scale=MINOR, prog=[(0, 5, 2, 6), (0, 3, 5, 4), (5, 6, 0, 0), (0, 6, 5, 6), (3, 0, 5, 6)],
                      keys=("felt",), pad=.9, bass=.6, drums=0.0, arp=.55, tune=.55, extra=(.5, .4)),
    "playful": dict(bpm=(104, 120), scale=MAJOR, prog=[(0, 5, 1, 4), (0, 3, 4, 3), (0, 1, 3, 4), (3, 4, 2, 5)],
                    keys=("pluck", "marimba"), pad=.35, bass=.85, drums=.6, arp=.75, tune=.7, extra=(.3, .2), swing=.12),
    "energetic": dict(bpm=(112, 126), scale=MINOR, prog=[(0, 5, 2, 6), (0, 0, 5, 6), (0, 3, 6, 5), (5, 6, 0, 2)],
                      keys=("pluck", "bell"), pad=.6, bass=1.0, drums=.95, arp=.9, tune=.4, extra=(.3, .2)),
    "tense": dict(bpm=(76, 90), scale=MINOR, prog=[(0, 0, 5, 0), (0, 5, 0, 4), (0, 1, 0, 6), (0, 3, 0, 4)],
                  keys=("felt", "marimba"), pad=1.0, bass=.9, drums=.3, arp=.6, tune=.2, extra=(.2, .2)),
}


def _hz(midi):
    return 440.0 * 2 ** ((midi - 69) / 12)


def _t(dur):
    return np.arange(max(1, int(dur * SR))) / SR


def _fade(x, a, r):
    n = len(x)
    a, r = min(n, max(1, int(a * SR))), min(n, max(1, int(r * SR)))
    x[:a] *= np.linspace(0, 1, a) ** 1.5
    x[n - r:] *= np.linspace(1, 0, r) ** 1.5
    return x


# ------------------------------------------------------------------ instruments (mono)
def _felt(f, dur, vel, rng):
    """A soft, muted piano: harmonics that die away faster the higher they are."""
    t = _t(dur)
    x = np.zeros(len(t))
    for n in range(1, 9):
        h = f * n * (1 + 0.00035 * n * n)          # real strings are slightly out of tune with themselves
        if h > 7000:
            break
        x += np.sin(2 * np.pi * h * t + rng.uniform(0, 6)) * np.exp(-t * (1.1 + 0.75 * n + f / 900)) / n ** (1.45 - 0.5 * vel)
    knock = rng.standard_normal(len(t)) * np.exp(-t * 160) * 0.03
    return _fade((x + knock) * vel, .004, .12)


def _bell(f, dur, vel, rng):
    t = _t(dur)
    mod = np.sin(2 * np.pi * f * 2.0 * t) * np.exp(-t * 3) * 1.1
    return _fade(np.sin(2 * np.pi * f * t + mod) * np.exp(-t * 1.7) * vel * .8, .006, .15)


def _pluck(f, dur, vel, rng):
    t = _t(dur)
    x = sum(np.sin(2 * np.pi * f * n * t) * np.exp(-t * (4 + 2.6 * n)) / n for n in range(1, 7) if f * n < 7000)
    return _fade(x * vel * .75, .003, .08)


def _marimba(f, dur, vel, rng):
    t = _t(dur)
    return _fade((np.sin(2 * np.pi * f * t) * np.exp(-t * 6) + .35 * np.sin(2 * np.pi * f * 3.98 * t) * np.exp(-t * 18)) * vel, .002, .05)


KEYS = {"felt": (_felt, 3.2), "bell": (_bell, 2.6), "pluck": (_pluck, 1.2), "marimba": (_marimba, .9)}


def _pad(f, dur, rng, bright):
    """Warm sustained tone, slightly different left and right so it feels wide."""
    t = _t(dur)
    out = []
    for side in (-1, 1):
        x = np.zeros(len(t))
        for det in (-.0025, .0015 * side, .003):
            ph = rng.uniform(0, 6)
            for n in range(1, 7):
                h = f * n * (1 + det)
                if h < 5000:
                    x += np.sin(2 * np.pi * h * t + ph * n) / n ** (2.4 - .8 * bright)
        out.append(_fade(x * (1 + .12 * np.sin(2 * np.pi * rng.uniform(.08, .2) * t)), min(1.2, dur * .3), min(1.6, dur * .4)))
    return np.stack(out, 1) / 3


def _bass(f, dur, vel):
    t = _t(dur)
    return _fade((np.sin(2 * np.pi * f * t) + .3 * np.sin(4 * np.pi * f * t) * np.exp(-t * 3)) * np.exp(-t * .9) * vel, .012, .1)


def _kick():
    t = _t(.32)
    return np.sin(2 * np.pi * np.cumsum(48 + 70 * np.exp(-t * 32)) / SR) * np.exp(-t * 11)


def _noise_hit(rng, dur, decay, lo, hi):
    t = _t(dur)
    X = np.fft.rfft(rng.standard_normal(len(t)))
    f = np.fft.rfftfreq(len(t), 1 / SR)
    X *= 1 / (1 + (lo / np.maximum(f, 1)) ** 4) / (1 + (f / hi) ** 4)
    x = np.fft.irfft(X, len(t)) * np.exp(-t * decay)
    return x / (np.abs(x).max() or 1)


# ------------------------------------------------------------------ building blocks
class _Mix:
    def __init__(self, total):
        self.n = int(total * SR)
        self.x = np.zeros((self.n + SR * 6, 2))

    def add(self, sound, at, gain, pan=0.0):
        i = int(at * SR)
        if i < 0 or i >= self.n:
            return
        s = sound if sound.ndim == 2 else sound[:, None] * np.array([np.sqrt((1 - pan) / 2), np.sqrt((1 + pan) / 2)]) * 1.414
        s = s[: len(self.x) - i]
        self.x[i:i + len(s)] += s * gain


def _reverb(x, rng, secs, wet):
    n = int(secs * SR)
    t = np.arange(n) / SR
    ir = rng.standard_normal((n, 2)) * np.exp(-t * 6.0 / secs)[:, None]
    ir[: int(.012 * SR)] = 0
    size = 1 << int(np.ceil(np.log2(len(x) + n)))
    f = np.fft.rfftfreq(size, 1 / SR)
    shape = 1 / (1 + (220 / np.maximum(f, 1)) ** 2) / (1 + (f / 4200) ** 2)       # no boom, no hiss in the tail
    out = np.empty_like(x)
    for c in range(2):
        y = np.fft.irfft(np.fft.rfft(x[:, c], size) * np.fft.rfft(ir[:, c], size) * shape, size)[: len(x)]
        out[:, c] = y
    out *= np.sqrt((x ** 2).mean()) / (np.sqrt((out ** 2).mean()) or 1)
    return x * (1 - wet) + out * wet


def _tone(x, dip_db=-2.0):
    """Leave room for the voice: a gentle dip around 1 to 4 kHz, softer top, no sub-rumble."""
    f = np.fft.rfftfreq(len(x), 1 / SR)
    tilt = 10 ** (np.clip(2.5 * np.log2(np.maximum(f, 1) / 220), -5, 9) / 20)        # brighter: a phone speaker can't play the lows
    g = tilt * 10 ** (dip_db / 20 * np.exp(-(np.log2(np.maximum(f, 1) / 2100) / 1.1) ** 2)) / (1 + (f / 9000) ** 4) / (1 + (32 / np.maximum(f, 1)) ** 4)
    return np.fft.irfft(np.fft.rfft(x, axis=0) * g[:, None], len(x), axis=0)


def _chord(root, scale, degree, extras, center):
    """Notes of a chord moved as close as possible to `center`, so chords glide instead of jumping."""
    tones = [root + scale[(degree + k) % 7] for k in extras]
    return sorted(int(round((center - p) / 12)) * 12 + p for p in tones)


def _motif(rng, n_steps, busy):
    """A short rhythm: which eighth-notes play, and which step of the chord scale each one uses."""
    hits = [0] + [s for s in range(1, n_steps) if rng.random() < busy * (.55 if s % 2 else .8)]
    step, out = int(rng.integers(0, 3)), []
    for s in hits:
        out.append((s, step))
        step = int(np.clip(step + rng.choice([-2, -1, -1, 1, 1, 2]), -1, 5))
    return out


# ------------------------------------------------------------------ the piece
def compose(mood, total, seed):
    r = RECIPES.get(mood) or RECIPES["calm"]
    rng = np.random.default_rng(int(seed))
    total = max(4.0, float(total))
    bpm = rng.uniform(*r["bpm"])
    bars = max(2, int(round(total / (240 / bpm))))
    bar = total / bars                                     # stretched slightly so the piece ends exactly with the clip
    beat, eighth = bar / 4, bar / 8
    root, scale = 48 + int(rng.integers(0, 12)), r["scale"]
    progs = [r["prog"][i] for i in rng.permutation(len(r["prog"]))[:2]]
    seventh, ninth = rng.random() < r["extra"][0], rng.random() < r["extra"][1]
    extras = (0, 2, 4) + ((6,) if seventh else ()) + ((8,) if ninth else ())
    name = str(rng.choice(r["keys"]))
    key_fn, key_len = KEYS[name]
    second = KEYS[str(rng.choice([k for k in KEYS if k != name]))]
    bright, swing = rng.uniform(.2, .8), r.get("swing", 0) * eighth
    arp_order = rng.permutation(8) % len(extras)
    arp_mask = rng.random(8) < (.35 + .6 * r["arp"])
    arp_mask[0] = True
    lift = 12 if name != "bell" and rng.random() < .7 else 0      # most pieces keep the broken chord an octave up, clear of the pad
    pads, notes_made = {}, {}                                      # the same note is only synthesised once

    def pad_note(p, dur):
        k = (p, round(dur, 3))
        if k not in pads:
            pads[k] = _pad(_hz(p), dur, rng, bright)
        return pads[k]

    def key_note(fn, p, dur, vel):
        k = (fn, p, round(vel / .06))
        if k not in notes_made:
            notes_made[k] = fn(_hz(p), dur, round(vel / .06) * .06, rng)
        return notes_made[k]
    motifs = [_motif(rng, 16, r["tune"]) for _ in range(2)]
    bass_mask = [(0, 1.0)] + [(s, .7) for s in (3, 4, 6, 7) if rng.random() < .35 * r["bass"]]
    drum_ghost = rng.random(8) < .4
    kick, hat = _kick(), _noise_hit(rng, .07, 70, 6000, 12000)
    shaker, clap = _noise_hit(rng, .09, 38, 4500, 9000), _noise_hit(rng, .16, 26, 900, 4200)
    loud_from = 4 if bars >= 12 else 2
    breakdown = int(rng.integers(bars // 2, max(bars // 2 + 1, bars - 5))) if bars >= 18 else -9   # two quieter bars for contrast
    m, center = _Mix(total), 62.0

    for b in range(bars):
        last = b == bars - 1
        section = b // 4
        deg = 0 if last else progs[(section // 2) % 2][b % 4]
        notes = _chord(root, scale, deg, extras, center)
        center = .7 * center + .3 * float(np.mean(notes))
        at = b * bar
        quiet = b in (breakdown, breakdown + 1)
        level = min(1.0, .55 + .45 * b / max(1, loud_from)) * (.7 if quiet else 1)
        # pad: one long chord per bar, overlapping into the next
        for p in notes[:4]:
            m.add(pad_note(p, bar * (1.0 if last else 1.35)), at, .055 * r["pad"] * level)
        # bass
        low = root + scale[deg % 7] - 12
        low += 12 if low < 40 else 0
        if last:
            m.add(_bass(_hz(low), bar, .9), at, .20 * r["bass"])
        elif b >= 1 and not quiet:
            for s, v in bass_mask:
                m.add(_bass(_hz(low), eighth * (3.2 if s == 0 else 1.4), v), at + s * eighth, .19 * r["bass"] * level)
        # broken chord
        if last:
            for k, p in enumerate(notes):                  # a rolled final chord, home key
                m.add(key_note(key_fn, p + lift, key_len, .55), at + k * .035, .22, (k - 1) * .2)
            continue
        for s in range(8):
            if arp_mask[s] and (b >= 1 or s % 2 == 0) and rng.random() > .07:
                p = notes[int(arp_order[(s + section) % 8]) % len(notes)] + lift + (12 if (s + b) % 5 == 4 and not lift else 0)
                m.add(key_note(key_fn, p, key_len, .42 + .16 * (s == 0) + rng.uniform(-.06, .06)),
                      at + s * eighth + (swing if s % 2 else 0) + rng.normal(0, .004), .20 * level, rng.uniform(-.35, .35))
        # a small tune now and then, two bars long, every other section
        if section % 2 == 1 and b % 2 == 0 and b + 1 < bars - 1 and not quiet:
            ladder = [root + 24 + scale[(d + k) % 7] + 12 * ((d + k) // 7) for d in (deg,) for k in (0, 1, 2, 4, 5, 7, 8)]
            for s, step in motifs[(b // 4 // 2) % 2]:
                p = ladder[step % len(ladder)]
                p -= 12 if p > 84 else 0
                m.add(key_note(second[0], p, second[1], .42), at + s * eighth + (swing if s % 2 else 0), .10 * level, .25)
        # drums
        if r["drums"] and b >= loud_from // 2 and not quiet:
            d = r["drums"] * (.6 if b < loud_from else 1)
            for q in range(4):
                if r["drums"] > .8 or q in (0, 2):
                    m.add(kick, at + q * beat, .30 * d)
                if q in (1, 3) and r["drums"] > .4 and b >= loud_from:
                    m.add(clap, at + q * beat, .055 * d, .1)
            for s in range(8):
                if s % 2 or drum_ghost[s]:
                    m.add(hat if r["drums"] > .8 else shaker, at + s * eighth + (swing if s % 2 else 0), .035 * d * (1 if s % 2 else .6), -.25)

    x = _tone(_reverb(m.x, rng, 2.6 if r["drums"] < .5 else 1.6, .30 if r["drums"] < .5 else .20)[: m.n])
    a, z = int(min(1.2, total / 8) * SR), int(min(2.2, total / 5) * SR)
    x[:a] *= np.linspace(0, 1, a)[:, None] ** 1.3
    x[-z:] *= np.linspace(1, 0, z)[:, None] ** 1.3
    x = np.tanh(x / (np.percentile(np.abs(x), 99.7) or 1) * .8)
    return x / (np.abs(x).max() or 1) * .7


def write(path, mood, total, seed):
    x = compose(mood, total, seed)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((x * 32767).astype("<i2").tobytes())
    return path
