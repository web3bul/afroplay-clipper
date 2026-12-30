"""FFmpeg render: one pass per clip, two outputs.

  clip_XX_vertical.mp4   1080x1920, follows the active speaker (Stage 2 shot list) (TikTok / IG)
  clip_XX_landscape.mp4  1920x1080, full frame (X / LinkedIn)

Pipeline inside one filter graph:
  [flash teaser] + [clip]  ->  concat (Stage 3 flash-forward, audio crossfaded at the join)
  -> noise removal on voice and picture (render.voice_cleanup / picture_cleanup)
  -> split per format -> framing (vertical: time-based crop that moves at each cut)
  -> punch-in zoom (per-frame scale + crop that keeps the speaker's face still)
  -> white flash at the hook cut -> graphics (ASS: captions, pop-ups, lower-third, bar)
Both outputs come from the same decoded frames, so they are always the same length.
NVENC first, libx264 fallback.
"""
import subprocess
from pathlib import Path

from . import sound
from .mac import MAC
from .util import has_audio, probe

FORMATS = ("vertical", "landscape")
_NO_NVENC = set()               # filled after the first failure, so later clips go straight to the processor


def _fit(out_w, out_h):
    """Scale to fit inside out_w x out_h and pad the rest (for sources with another aspect ratio)."""
    return (f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,"
            f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2,setsar=1")


def _stepwise(points, k):
    """FFmpeg expression for a value that jumps at each point's time: if(lt(t,T1),V0,if(...))."""
    expr = str(points[-1][k])
    for j in range(len(points) - 2, -1, -1):
        expr = f"if(lt(t,{points[j + 1][0]:.3f}),{points[j][k]},{expr})"
    return expr


def _zoom_expr(zooms, ease):
    """1 + sum of eased bumps: ramps up over `ease` s after a, down over `ease` s before b."""
    terms = [f"{s - 1:.3f}*clip((t-{a:.3f})/{ease},0,1)*clip(({b:.3f}-t)/{ease},0,1)" for a, b, s in zooms]
    return "1+" + "+".join(terms)


def _shift(points, offset, flash_rel):
    """Move clip-relative timed points onto the output timeline (flash teaser first)."""
    if not offset:
        return points
    at = [p for p in points if p[0] <= flash_rel][-1]  # framing of the shot the teaser comes from
    return [(0.0,) + tuple(at[1:])] + [(round(p[0] + offset, 3),) + tuple(p[1:]) for p in points]


def _framing(fmt, src_w, src_h, out_w, out_h, crop_bottom, crop_plan):
    if fmt == "vertical" and crop_plan:
        cw, ch, wins = crop_plan
        return f"crop={cw}:{ch}:'{_stepwise(wins, 1)}':'{_stepwise(wins, 2)}',scale={out_w}:{out_h},setsar=1"
    h = int(src_h * (1 - crop_bottom)) // 2 * 2
    if src_w / h > out_w / out_h + 1e-3:  # wider than the target: crop the sides, centred
        cw = int(h * out_w / out_h) // 2 * 2
        x = (src_w - cw) // 2 // 2 * 2
        return f"crop={cw}:{h}:{x}:0,scale={out_w}:{out_h},setsar=1"
    if h != src_h:
        return f"crop={src_w}:{h}:0:0," + _fit(out_w, out_h)
    return _fit(out_w, out_h)


def _zoom(out_w, out_h, zooms, focus, ease):
    """Per-frame zoom; `focus` = [(t, fx, fy)] point (0-1) of the output that stays still."""
    z = _zoom_expr(zooms, ease)
    fx, fy = _stepwise(focus, 1), _stepwise(focus, 2)
    return (f",scale=w='trunc({out_w}*({z})/2)*2':h='trunc({out_h}*({z})/2)*2':eval=frame"
            f",crop={out_w}:{out_h}:'(iw-{out_w})*({fx})':'(ih-{out_h})*({fy})'")


def _encoder_args(rcfg, gpu):
    if gpu:
        nv = rcfg.nvenc
        v = ["-c:v", "h264_nvenc", "-preset", nv["preset"], "-cq", str(nv["cq"])]
    else:
        x = rcfg.x264
        v = ["-c:v", "libx264", "-preset", x["preset"], "-crf", str(x["crf"])]
    return v + ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", rcfg.audio_bitrate, "-movflags", "+faststart"]


def render(video, clip, idx, outdir, rcfg, formats=FORMATS, plan=None):
    """Render one clip in every requested format. Returns {format: Path}.

    plan (all optional): crop (cw, ch, wins) for vertical, lfocus [(t, fx, fy)] for landscape,
    edit {offset, flash, zooms, total}, ass {format: filename}, ease (s)."""
    plan = plan or {}
    outdir = Path(outdir)
    src_w, src_h, _ = probe(video)
    audio = has_audio(video)
    dur = clip["end"] - clip["start"]
    formats = [f for f in FORMATS if f in formats]
    ed = plan.get("edit") or {"offset": 0.0, "flash": None, "zooms": []}
    F, flash = ed["offset"], ed.get("flash")
    # framing for the teaser = the shot at the teaser's midpoint (a speaker switch often
    # lands exactly on the phrase start)
    flash_rel = (flash["src_start"] - clip["start"] + F / 2) if flash else 0.0
    if flash and plan.get("teaser_t") is not None:  # chosen upstream: the speaker, not a reaction
        flash_rel = plan["teaser_t"]
    crop_bottom = rcfg.get("crop_bottom", 0.0)

    src = str(Path(video).resolve())
    inputs, pre = [], []
    if flash:
        inputs += ["-ss", f"{flash['src_start']:.3f}", "-t", f"{F:.3f}", "-i", src]
        inputs += ["-ss", f"{clip['start']:.3f}", "-t", f"{dur:.3f}", "-i", src]
        if audio:
            pre.append(f"[0:a]afade=t=out:st={max(0.0, F - 0.03):.3f}:d=0.03[fa];[1:a]afade=t=in:d=0.03[ma]")
            pre.append("[0:v][fa][1:v][ma]concat=n=2:v=1:a=1[cv][ca]")
        else:
            pre.append("[0:v][1:v]concat=n=2:v=1:a=0[cv]")
        vin, speech = "[cv]", "[ca]"
    else:
        inputs += ["-ss", f"{clip['start']:.3f}", "-t", f"{dur:.3f}", "-i", src]
        vin, speech = "[0:v]", "[0:a]"
    n_in = len([x for x in inputs if x == "-i"])

    # noise removal on the interview footage only: before the music and effects are added, and before
    # the split, so it is done once per clip whatever the number of formats
    if audio and rcfg.get("voice_cleanup"):
        pre.append(f"{speech}{rcfg['voice_cleanup']}[spc]")
        speech = "[spc]"
    if rcfg.get("picture_cleanup"):
        pre.append(f"{vin}{rcfg['picture_cleanup']}[vc]")
        vin = "[vc]"

    # Stage 4 B-roll: one looped still per (moment, format), shown with a slow push-in
    brolls = plan.get("broll") or []  # [(t0, t1, {format: png})] on the output timeline
    b_in = {}
    for k, (t0, t1, paths) in enumerate(brolls):
        for fmt in formats:
            if fmt in paths:
                inputs += ["-loop", "1", "-framerate", "30", "-t", f"{t1 - t0:.3f}",
                           "-i", str(Path(paths[fmt]).resolve())]
                b_in[(k, fmt)] = n_in
                n_in += 1

    # audio: speech (+ Stage 4 SFX and ducked music bed), normalised, one copy per output
    snd = plan.get("sound")
    if audio and snd:
        sfx_in = []
        for t, path, gain in snd["sfx"]:
            inputs += ["-i", str(Path(path).resolve())]
            sfx_in.append((n_in, t, gain))
            n_in += 1
        music_in = None
        if snd.get("music"):
            inputs += ["-stream_loop", "-1", "-i", str(Path(snd["music"]).resolve())]
            music_in = n_in
            n_in += 1
        lines, outs = sound.mix_graph(speech, None, sfx_in, music_in, ed.get("total", F + dur),
                                      snd["cfg"], len(formats), snd.get("music_gain") or -24.0)
        pre += lines
        amaps = [["-map", o] for o in outs]
    elif audio:
        # a filter-graph stream can feed only one output: one audio copy per format
        pre.append(f"{speech}asplit={len(formats)}" + "".join(f"[ca{i}]" for i in range(len(formats))))
        amaps = [["-map", f"[ca{i}]"] for i in range(len(formats))]
    else:
        amaps = [[] for _ in formats]

    crop_plan = plan.get("crop")
    if crop_plan:
        crop_plan = (crop_plan[0], crop_plan[1], _shift(crop_plan[2], F, flash_rel))
    chains, outputs = [], {}
    for i, fmt in enumerate(formats):
        out_w, out_h = rcfg[fmt]["size"]
        name = f"clip_{idx:02d}_{fmt}"
        chain = _framing(fmt, src_w, src_h, out_w, out_h, crop_bottom, crop_plan if fmt == "vertical" else None)
        if ed["zooms"]:
            if fmt == "vertical" and crop_plan:
                focus = [(w[0], w[3], w[4]) for w in crop_plan[2]]
            else:
                focus = _shift(plan.get("lfocus") or [(0.0, 0.5, 0.4)], F, flash_rel)
            chain += _zoom(out_w, out_h, ed["zooms"], focus, plan.get("ease", 0.3))
        cur = f"f{i}"
        chains.append(f"[v{i}]{chain}[{cur}]")
        for k, (t0, t1, _paths) in enumerate(brolls):  # B-roll cutaways over the speaker
            if (k, fmt) not in b_in:
                continue
            d, kb = t1 - t0, plan.get("ken_burns", 0.08)
            chains.append(
                f"[{b_in[(k, fmt)]}:v]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
                f"crop={out_w}:{out_h},setsar=1,"
                f"scale=w='trunc({out_w}*(1+{kb}*t/{d:.3f})/2)*2':h='trunc({out_h}*(1+{kb}*t/{d:.3f})/2)*2':eval=frame,"
                f"crop={out_w}:{out_h},setpts=PTS-STARTPTS+{t0:.3f}/TB[b{i}_{k}]")
            chains.append(f"[{cur}][b{i}_{k}]overlay=0:0:eof_action=pass:"
                          f"enable='between(t,{t0:.3f},{t1:.3f})'[f{i}_{k}]")
            cur = f"f{i}_{k}"
        tail = []
        if flash:  # 2-frame white flash on the cut from the teaser into the clip
            tail.append(f"drawbox=x=0:y=0:w=iw:h=ih:color=white@0.85:t=fill:enable='between(t,{F:.3f},{F + 0.07:.3f})'")
        ass = (plan.get("ass") or {}).get(fmt)
        if ass:
            tail.append(f"subtitles={ass}")  # relative path avoids Windows C:\ escaping issues
        chains.append(f"[{cur}]{','.join(tail) or 'null'}[o{i}]")
        outputs[fmt] = f"{name}.mp4"

    split = f"{vin}split={len(formats)}" + "".join(f"[v{i}]" for i in range(len(formats)))
    graph = ";".join(pre + [split] + chains)

    def cmd(gpu):
        c = ["ffmpeg", "-y", "-loglevel", "error"] + inputs + ["-filter_complex", graph]
        for i, fmt in enumerate(formats):
            c += ["-map", f"[o{i}]"] + amaps[i] + _encoder_args(rcfg, gpu) + [outputs[fmt]]
        return c

    gpu = rcfg.get("encoder", "auto") != "cpu" and not _NO_NVENC and not MAC
    if gpu and subprocess.run(cmd(True), cwd=outdir).returncode != 0:
        print("  no NVIDIA video encoder here: using the processor (slower)")
        _NO_NVENC.add(True)
        gpu = False
        subprocess.run(cmd(False), cwd=outdir, check=True)
    elif not gpu:
        subprocess.run(cmd(False), cwd=outdir, check=True)

    paths = {fmt: outdir / f for fmt, f in outputs.items()}
    durs = {fmt: probe(p)[2] for fmt, p in paths.items()}
    if max(durs.values()) - min(durs.values()) > 0.1:
        print(f"  WARNING: output lengths differ: {durs}")
    return paths
