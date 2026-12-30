"""Burned-in graphics as one animated ASS subtitle file per format (rendered by libass in the
same FFmpeg pass): captions with the spoken word highlighted, keyword pop-ups, guest
lower-third, progress bar. Times are on the output timeline (flash teaser first).
"""
import re
from pathlib import Path

from . import mac
from .util import ass_time

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{cap},{text},{text},{dark},{dark_shadow},1,0,0,0,100,100,0,0,{cap_border},{cap_ol},{cap_sh},2,60,60,{cap_mv},1
Style: Pop,{font},{pop},{dark},{dark},{accent},{accent},1,0,0,0,100,100,0,0,3,{pop_pad},0,5,0,0,0,1
Style: Name,{font},{lt},{dark},{dark},{accent},{accent},1,0,0,0,100,100,0,0,3,{lt_pad},0,7,0,0,0,1
Style: Title,Arial,{lt2},&H00FFFFFF,&H00FFFFFF,{dark_box},{dark_box},1,0,0,0,100,100,0,0,3,{lt_pad},0,7,0,0,0,1
Style: Bar,Arial,10,{accent},{accent},&HFF000000,&HFF000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def ass_color(hex_rgb, alpha=0):
    """'#RRGGBB' -> ASS '&HAABBGGRR'."""
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _clean(s):
    return str(s).replace("{", "").replace("}", "").replace("\\", "").strip()


def _dlg(layer, a, b, style, text):
    return f"Dialogue: {layer},{ass_time(a)},{ass_time(b)},{style},,0,0,0,,{text}\n"


def caption_events(words, words_per_line, accent, highlight=True, text="&H00FFFFFF", upper=True):
    """words: [(t0, t1, text)] on the output timeline. Groups of N words; the word being
    spoken is drawn in the accent colour."""
    out, group = [], []

    def flush():
        if not group:
            return
        texts = [_clean(g[2]).upper() if upper else _clean(g[2]) for g in group]
        if not highlight:
            out.append(_dlg(1, group[0][0], group[-1][1], "Cap", " ".join(texts)))
        else:
            for j, g in enumerate(group):
                a = g[0]
                b = group[j + 1][0] if j + 1 < len(group) else group[-1][1]
                if b - a < 0.02:
                    continue
                parts = [f"{{\\c{accent}}}{t}{{\\c{text}&}}" if k == j else t for k, t in enumerate(texts)]
                out.append(_dlg(1, a, b, "Cap", " ".join(parts)))
        group.clear()

    for w in words:
        if group and w[0] - group[-1][1] > 0.6:  # pause -> new caption
            flush()
        group.append(w)
        if len(group) >= words_per_line or w[2].strip()[-1:] in ".,?!":
            flush()
    flush()
    return out


def build(path, fmt, out_w, out_h, words, plan, fcfg, gcfg, brand, guest=None, captions=True, tag=None):
    """Write the full graphics file for one clip + format. fcfg: render.<fmt> settings.
    tag: (start, end, x, y) for the guest's name, from speakers.tag_plan; None shows no name."""
    accent = ass_color(brand["accent"])
    dark_hex = brand.get("dark", "#0F0502")
    dark, dark_shadow, dark_box = ass_color(dark_hex), ass_color(dark_hex, 0x64), ass_color(dark_hex, 0x30)
    vertical = fmt == "vertical"
    text, box = ass_color(brand.get("text", "#FFFFFF")), bool(brand.get("caption_box"))
    cap = int(out_h * fcfg["caption_size"])
    lt = int(out_h * (0.030 if vertical else 0.040))
    lines = [HEADER.format(
        w=out_w, h=out_h, font=mac.font(brand["font"]), accent=accent, dark=dark, dark_shadow=dark_shadow, dark_box=dark_box,
        text=text, cap_border=3 if box else 1, cap_sh=0 if box else 2,
        cap=cap, cap_ol=int(cap * 0.22) if box else max(3, cap // 14), cap_mv=int(out_h * fcfg["caption_margin"]),
        pop=int(cap * 1.3), pop_pad=int(cap * 0.28), lt=lt, lt2=int(lt * 0.75), lt_pad=int(lt * 0.35),
    )]
    total = plan["total"]

    # captions with the spoken word highlighted
    if captions:
        lines += caption_events(words, fcfg["words_per_line"], accent, gcfg.get("word_highlight", True), text, brand.get("uppercase", True))

    # keyword pop-ups: scale in with a small overshoot, upper third, fade out
    py = int(out_h * (0.20 if vertical else 0.16))
    for t, text in plan.get("popups", []):
        anim = (f"{{\\pos({out_w // 2},{py})\\fscx30\\fscy30\\t(0,140,\\fscx115\\fscy115)"
                f"\\t(140,240,\\fscx100\\fscy100)\\fad(0,180)}}")
        lines.append(_dlg(2, t, min(t + gcfg.get("popup_secs", 1.3), total), "Pop", anim + _clean(text)))

    # lower-third: only with a confirmed guest name (--guest), and only while the guest is on screen
    if gcfg.get("lower_third", True) and guest and guest.get("name") and tag:
        t0, t1, share, down = tag
        if t1 - t0 > 1.4:
            x = int(out_w * share)
            x0 = -out_w // 2 if share < 0.1 else x - int(out_w * 0.03)   # never slide in across the other person
            y = int(out_h * down)
            fade = 0 if share < 0.1 else 250
            move = f"\\move({x0},{y},{x},{y},0,350)\\fad({fade},250)"
            lines.append(_dlg(3, t0, t1, "Name", f"{{{move}}}{_clean(guest['name']).upper()}"))
            if guest.get("title"):
                y2 = y + int(lt * 1.9)
                move2 = f"\\move({x0},{y2},{x},{y2},80,430)\\fad({fade},250)"
                lines.append(_dlg(3, t0, t1, "Title", f"{{{move2}}}{_clean(guest['title'])}"))

    # progress bar across the top, filling over the whole clip
    if gcfg.get("progress_bar", True):
        bh = max(6, int(out_h * 0.006))
        ms = int(total * 1000)
        bar = (f"{{\\pos(0,0)\\p1\\clip(0,0,0,{bh})\\t(0,{ms},\\clip(0,0,{out_w},{bh}))}}"
               f"m 0 0 l {out_w} 0 l {out_w} {bh} l 0 {bh}{{\\p0}}")
        lines.append(_dlg(4, 0, total, "Bar", bar))

    Path(path).write_text("".join(lines), encoding="utf-8")


def timeline_words(segs, clip, plan):
    """Caption words on the output timeline: the flash teaser's words, then the clip's."""
    from .edit import clip_words
    out = []
    fl = plan.get("flash")
    if fl:
        a, b = fl["src_start"], fl["src_start"] + fl["dur"]
        for w in clip_words(segs, a, b):
            out.append((max(0.0, w["start"] - a), min(fl["dur"], w["end"] - a), w["word"]))
    F = plan["offset"]
    for w in clip_words(segs, clip["start"], clip["end"]):
        out.append((w["start"] - clip["start"] + F, w["end"] - clip["start"] + F, w["word"]))
    # Whisper splits some numbers into two "words" (" $3" + ",000."): glue them back
    merged = []
    for w in out:
        if merged and re.match(r"^[,.]\d", w[2].strip()):
            p = merged[-1]
            merged[-1] = (p[0], w[1], p[2].rstrip() + w[2].strip())
        else:
            merged.append(w)
    return merged
