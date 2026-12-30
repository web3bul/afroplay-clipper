#!/usr/bin/env python3
"""Local AI clipper: long videos -> ready-to-post clips.

100% local by default (faster-whisper + Ollama + OpenCV + FFmpeg). Settings live in
config.yaml; flags below override them for one run.

  python run.py "C:\\Videos\\episode.mp4"
  python run.py episode.mp4 --clips 10 --llm qwen2.5:7b
  python run.py episode.mp4 --formats landscape --no-captions
  python run.py episode.mp4 --guest "Ada Obi" --guest-title "Head Chef, Example Kitchen"
  python run.py episode.mp4 --mode online     (use the free online model chosen in the app)
  python run.py episode.mp4 --out done_folder --keyword "first job" --at 512.4,1290.0
      (adds clips about a keyword to a finished folder; the app's "Find a moment" box does this)

Offline means offline: the speech and image models are already on this PC, so the run never
contacts the internet for them (HF_HUB_OFFLINE=1). Only in online mode do the language-model
requests go to the chosen provider. To download a missing model once, run with HF_HUB_OFFLINE=0.
"""
import os

os.environ.setdefault("HF_HUB_OFFLINE", "1")  # must be set before any Hugging Face library loads

import argparse
import json
import sys
from pathlib import Path

from collections import Counter

from src import config, edition, keyword, llm, postcopy, styles
from src.render import FORMATS, render
from src.selection import pick_clips
from src.examples import format_examples, load_examples
from src.transcribe import WhisperSession, load_or_transcribe
from src import broll, edit, graphics, music, sound, speakers
from src.faces import FaceFinder
from src.layout import load_or_detect
from src.util import fmt, probe, progress, require_ffmpeg, stop


def main():
    ap = argparse.ArgumentParser(description="Local offline AI video clipper")
    ap.add_argument("video")
    ap.add_argument("--out", help="output folder (default: <video>_clips)")
    ap.add_argument("--config", help="path to config.yaml")
    ap.add_argument("--clips", type=int, help="max number of clips")
    ap.add_argument("--min", type=float, help="min clip length (s)")
    ap.add_argument("--max", type=float, help="max clip length (s)")
    ap.add_argument("--whisper", help="Whisper model")
    ap.add_argument("--llm", help="LLM model name")
    ap.add_argument("--language", help="e.g. en (auto-detect if omitted)")
    ap.add_argument("--formats", help="comma list: vertical,landscape (default from config)")
    ap.add_argument("--no-captions", action="store_true")
    ap.add_argument("--crop-bottom", type=float,
                    help="fraction of the source bottom to cut, e.g. 0.17 if it has burned-in captions")
    ap.add_argument("--skip-llm", action="store_true",
                    help="re-render from the last run's selection.json (no LLM, copy files kept)")
    ap.add_argument("--guest", help='guest name exactly as it should appear, e.g. "Ada Obi"')
    ap.add_argument("--guest-title", help='confirmed title, e.g. "Head Chef, Example Kitchen"')
    ap.add_argument("--guest-side", choices=["left", "right"],
                    help="where the guest is when two people are on screen; without it such videos get no name tag")
    ap.add_argument("--tags", help='JSON: {"guest_x","guest_linkedin","project_x","project_linkedin"}')
    ap.add_argument("--style", help="Style to use: a name from styles/ such as clean or podcast, my-..., or a style.json from a run")
    ap.add_argument("--light", action="store_true", default=None, help="Lighter PC mode: small speech model, no generated pictures")
    ap.add_argument("--keyword", help="add clips about this word or phrase to an existing output folder")
    ap.add_argument("--at", help="comma list of seconds where it was said (default: every mention, up to 8)")
    ap.add_argument("--ranges", help='hand-picked stretches to clip exactly, in seconds: "512.4-561.0,900-955.5"')
    ap.add_argument("--mode", choices=["offline", "online"],
                    help="where the language model runs (default: what the app has saved, else offline)")
    a = ap.parse_args()
    edition.use_bundled_tools()
    if edition.over():
        sys.exit(edition.OVER)

    try:
        cfg = load_config(a)
    except styles.StyleError as e:
        sys.exit(str(e))
    bad = set(cfg.render.formats) - set(FORMATS)
    if bad or not cfg.render.formats:
        sys.exit(f"Unknown format(s) {sorted(bad)}. Choose from: {', '.join(FORMATS)}")

    video = Path(a.video)
    if not video.exists():
        sys.exit(f"Video not found: {video}")
    require_ffmpeg()
    if not a.skip_llm:
        print(f"[mode] {config.describe_llm(cfg)}")
        if cfg.llm.online:
            print("[mode] the episode text goes to the provider above; video, audio and images stay on this PC")
        try:
            llm.check(cfg.llm)
        except llm.LLMError as e:
            stop(e)
    outdir = Path(a.out) if a.out else video.with_name(video.stem + "_clips")
    outdir.mkdir(parents=True, exist_ok=True)

    # Stage A: Whisper (GPU), one load for episode + new example clips, freed before the LLM loads
    with WhisperSession(cfg.transcribe) as whisper:
        segs = load_or_transcribe(video, outdir / "transcript.json", whisper)
        examples = load_examples(cfg, whisper) if styles.uses_examples(cfg) else {"good": [], "bad": []}
    if not segs:
        sys.exit("No speech found in the video.")
    profile = styles.guide(cfg)
    few_shot = format_examples(examples, cfg.examples, cfg)
    styles.snapshot(cfg.style, outdir)
    print(f"[style] {cfg.style['name']}" + ("; Lighter PC mode" if cfg.light else ""))
    if cfg.style["content"]["loud_moments"] and not a.skip_llm:
        progress("transcribe", 1, 1, "Listening for loud moments")
        n = edit.mark_loud(video, segs)
        cfg.select["loud_marked"] = n
        print(f"[style] {n} loud moments marked for the model")
    print(f"[examples] {len(examples['good'])} good, {len(examples['bad'])} bad; "
          f"profile {'loaded' if profile else 'missing'}")

    # Stage B: LLM -> unloaded before rendering / later GPU stages
    sel_file = outdir / "selection.json"
    if a.keyword or a.ranges:
        add_keyword_clips(a, video, outdir, segs, cfg, profile, few_shot)
        return
    if a.skip_llm:
        if not sel_file.exists():
            sys.exit(f"--skip-llm needs {sel_file} from a previous run.")
        clips = json.loads(sel_file.read_text(encoding="utf-8"))
        print(f"[select] reusing {len(clips)} clips from selection.json; copy files left as they are")
        if not all("edit_llm" in c for c in clips):
            print("  (clips from before Stage 3: zooms from loudness only, no flash-forward or pop-ups)")
        render_all(video, clips, outdir, segs, cfg, guest={"name": a.guest, "title": a.guest_title, "side": a.guest_side})
        return

    try:
        clips, rejected = pick_clips(segs, cfg, profile, few_shot)
    except llm.LLMError as e:
        llm.unload(cfg.llm)
        stop(e)
    (outdir / "rejected.json").write_text(json.dumps(rejected, indent=2, ensure_ascii=False), encoding="utf-8")
    sel_file.write_text(json.dumps(clips, indent=2, ensure_ascii=False), encoding="utf-8")
    if not clips:
        llm.unload(cfg.llm)
        sys.exit("The model didn't find any good clips. Try a lower --min or a different --llm.")

    guest = write_posts_and_plans(a, clips, outdir, segs, cfg, profile)
    sel_file.write_text(json.dumps(clips, indent=2, ensure_ascii=False), encoding="utf-8")
    llm.unload(cfg.llm)
    render_all(video, clips, outdir, segs, cfg, len(rejected), guest)


def load_config(a):
    return config.load(a.config, {
        "mode": a.mode, "style": a.style, "light": a.light,
        "select.max_clips": a.clips, "select.min_len": a.min, "select.max_len": a.max,
        "transcribe.model": a.whisper, "transcribe.language": a.language, "llm.model": a.llm,
        "render.captions": False if a.no_captions else None,
        "render.crop_bottom": a.crop_bottom,
        "render.formats": [f.strip() for f in a.formats.split(",")] if a.formats else None,
    })


def write_posts_and_plans(a, clips, outdir, segs, cfg, profile, first=1):
    """Post copy and the edit plan for each clip while the language model is loaded. `first` is the
    number of the first clip (more than 1 when clips are added to a finished folder)."""
    # Stage C: post copy while the LLM is still loaded, then unload before rendering
    guest = {"name": a.guest, "title": a.guest_title, "side": a.guest_side, "tags": postcopy.build_tags(cfg, a.tags)}
    if not a.guest:
        print("[copy] no --guest given: copy will not name the guest or state a title")
    done = json.loads((outdir / "selection.json").read_text(encoding="utf-8")) if first > 1 else []
    music.assign(clips, cfg, done)            # before the posts, so a track that needs a credit gets one
    print(f"[copy] writing posts for {len(clips)} clips")
    for k, c in enumerate(clips):
        i = first + k
        progress("copy", k, len(clips), f"Writing the posts for clip {k + 1} of {len(clips)}")
        files = [f"clip_{i:02d}_{f}.mp4" for f in FORMATS if f in cfg.render.formats]
        try:
            result = postcopy.generate(c, segs, guest, cfg, profile)
            md = postcopy.to_markdown(i, c, files, result, cfg)
            print(f"  clip {i}: {len(result['verify'])} items to verify, {len(result['warnings'])} warnings")
        except llm.LLMError as e:
            md = f"# Clip {i:02d}\n\nCopy generation failed: {e}\n"
            print(f"  clip {i}: copy failed ({e})")
        (outdir / f"clip_{i:02d}_copy.md").write_text(md, encoding="utf-8")

    # Stage 3 edit pass (flash-forward, emphasis lines, pop-ups), same loaded model
    print(f"[edit] choosing flash-forward, zoom lines and pop-ups for {len(clips)} clips")
    progress("copy", len(clips), len(clips), "Post copy written")
    for k, c in enumerate(clips):
        progress("edit", k, len(clips), f"Planning the edit for clip {k + 1} of {len(clips)}")
        c["edit_llm"] = edit.ask_llm(c, edit.clip_words(segs, c["start"], c["end"]), cfg)
    return guest


def add_keyword_clips(a, video, outdir, segs, cfg, profile, few_shot):
    """Clips about a keyword, added after the ones already in the folder. selection.json is only
    rewritten once the new videos are rendered, so a failed run leaves the old clips as they were."""
    sel_file = outdir / "selection.json"
    existing = json.loads(sel_file.read_text(encoding="utf-8")) if sel_file.exists() else []
    try:
        times = [float(x) for x in (a.at or "").split(",") if x.strip()]
        ranges = [tuple(float(v) for v in x.split("-")) for x in (a.ranges or "").split(",") if x.strip()]
        if any(len(r) != 2 for r in ranges):
            raise ValueError
    except ValueError:
        llm.unload(cfg.llm)
        sys.exit('--at needs seconds ("12,90") and --ranges needs pairs ("12-60,90-150").')
    query = a.keyword or ""
    if not times and not ranges:
        times = [m["time"] for m in keyword.search(segs, query)]
        if not times:
            llm.unload(cfg.llm)
            sys.exit(f"\"{query}\" wasn't said in this episode.")
    try:
        clips, skipped = keyword.manual(segs, ranges, query, cfg) if ranges else ([], [])
        if times:  # places the user ticked without highlighting: the model chooses where to cut
            auto, more = keyword.pick_around(segs, times, query, cfg, profile, few_shot, existing + clips)
            clips, skipped = sorted(clips + auto, key=lambda c: c["start"]), skipped + more
    except llm.LLMError as e:
        llm.unload(cfg.llm)
        stop(e)
    for line in skipped:
        print(f"  skipped {line}")
    if not clips:
        llm.unload(cfg.llm)
        sys.exit("No new clips were made. " + " ".join(skipped))
    first = len(existing) + 1
    guest = write_posts_and_plans(a, clips, outdir, segs, cfg, profile, first)
    llm.unload(cfg.llm)
    render_all(video, clips, outdir, segs, cfg, guest=guest, existing=existing)


def frame_clips(video, clips, outdir, segs, cfg, first=1):
    """Stage 2: detect the layout once, then a shot list + vertical crop plan per clip."""
    progress("frame", 0, len(clips), "Finding the people in frame")
    finder = FaceFinder(cfg.speakers.get("min_detection_confidence", 0.3))
    layout = load_or_detect(video, outdir, cfg.layout, finder)
    print(f"[layout] {layout['type']} ({len(layout['slots'])} people found), preview: layout.png")
    src_w, src_h, _ = probe(video)
    out_w, out_h = cfg.render.vertical["size"]
    plans = []
    cb = cfg.render.get("crop_bottom", 0.0)
    for i, c in enumerate(clips, 1):
        words = [w for s in segs for w in s.get("words", []) if w["end"] > c["start"] and w["start"] < c["end"]]
        an = speakers.analyze(video, c["start"], c["end"], layout, finder, fps=cfg.speakers.fps)
        shots, stats = speakers.build_shots(an, words, c["start"], c["end"], cfg)
        plans.append({"crop": speakers.vertical_crops(shots, an, layout, src_w, src_h, out_w, out_h, cb),
                      "lfocus": speakers.landscape_focus(shots, an, cb)})
        c["shots"], c["shot_stats"] = shots, stats
        progress("frame", i, len(clips), f"Framed clip {i} of {len(clips)}")
        print(f"  clip {first + i - 1}: {len(shots)} shots, {stats['reactions']} reaction cuts, "
              f"faces found {stats.get('face_coverage', '-')}")
    finder.close()
    return layout, plans


def describe_shots(c, layout):
    names = (["left person", "right person"] if len(layout.get("slots", [])) == 2
             else [f"person {k + 1}" for k in range(8)])
    return ", ".join(f"{s['t']:.1f}s {names[s['slot']] if s['slot'] < len(names) else s['slot']}"
                     + (" (reaction)" if s["kind"] == "reaction" else "") for s in c.get("shots", []))


def edit_and_graphics(video, c, i, outdir, segs, cfg, plan, guest, seen_broll=(), layout=None):
    """Stage 3/4: edit plan (flash, zooms, pop-ups, B-roll moments) + one graphics file per format."""
    words = edit.clip_words(segs, c["start"], c["end"])
    loud = edit.word_loudness(video, c["start"], c["end"], words) if cfg.edit.zoom else []
    ed = edit.build_plan(c, segs, c.get("shots", []), c.get("edit_llm") or {}, loud, cfg,
                         sanitize=lambda s: postcopy.sanitize(s, Counter()), seen_prompts=seen_broll)
    tw = graphics.timeline_words(segs, c, ed)
    ass, shots = {}, c.get("shots") or [{"t": 0.0, "slot": 0, "kind": "speaker"}]
    layout = layout or {"type": "single", "slots": []}
    for f in cfg.render.formats:
        name = f"clip_{i:02d}_{f}.ass"
        out_w, out_h = cfg.render[f]["size"]
        tag = speakers.tag_plan(f, layout, shots, (guest or {}).get("side"), ed["offset"], ed["total"], probe(video)[:2],
                                (out_w, out_h), cfg.render.get("crop_bottom", 0.0) or 0.0, cfg.graphics)
        graphics.build(outdir / name, f, out_w, out_h, tw, ed, cfg.render[f], cfg.graphics, cfg.brand, guest,
                       captions=cfg.render.captions, tag=tag)
        ass[f] = name
    c["edit_plan"] = {k: ed[k] for k in ("offset", "flash", "zooms", "zoom_kinds", "popups", "broll", "notes")}
    teaser_t = None
    if ed["flash"]:  # frame the teaser on whoever SAYS the line, never on a reaction shot
        shots = c.get("shots") or [{"t": 0.0, "kind": "speaker"}]
        mid = ed["flash"]["src_start"] - c["start"] + ed["offset"] / 2
        k = max(j for j, s in enumerate(shots) if s["t"] <= mid)
        if shots[k]["kind"] == "reaction" and k > 0:
            k -= 1
        teaser_t = shots[k]["t"]
    return dict(plan, edit=ed, ass=ass, ease=cfg.edit.zoom_ease, teaser_t=teaser_t)


def describe_edit(c):
    e = c.get("edit_plan") or {}
    parts = []
    if e.get("flash"):
        parts.append(f"flash-forward \"{e['flash']['text']}\" ({e['flash']['dur']:.1f}s)")
    kinds = e.get("zoom_kinds") or {}
    if kinds:
        parts.append("zooms: " + ", ".join(f"{n} {k}" for k, n in kinds.items()))
    if e.get("popups"):
        parts.append("pop-ups: " + ", ".join(t for _, t in e["popups"]))
    return "; ".join(parts) or "none"


def describe_stage4(c):
    s = c.get("stage4") or {}
    lines = [f"- B-roll at {t:.1f}s: \"{p}\" (broll/{k}_*.png, check for text or logos)"
             for t, p, k in s.get("broll", [])]
    lines.append(f"- Sound: {s.get('sfx', 0)} effects, music: {s.get('music') or 'none'}")
    return "".join(x + "\n" for x in lines)


def sound_plan(c, i, plan, cfg, video, outdir):
    """Stage 4: SFX events (sparing) + a music track for this clip, levelled against its speech."""
    sc = cfg.sound
    ed = dict(plan["edit"], broll=[(a, b, None) for a, b, _ in plan.get("broll", [])])
    sfx = []
    if sc.sfx:
        for j, (t, kind, gain) in enumerate(sound.sfx_events(ed, sc)):
            sfx.append((t, sound.sfx_file(kind, cfg.paths.sfx, cfg.paths.cache, salt=i + j), gain))
    bed = music.file_for(c, i, plan["edit"]["total"], outdir, cfg) if sc.music else None
    gain = None
    if bed:
        speech = sound.loudness(video, c["start"], c["end"] - c["start"])
        gain = sound.music_gain_db(bed, speech, sc.music_rel_db, plan["edit"]["total"])
    return {"sfx": sfx, "music": bed, "music_gain": gain, "cfg": sc}


def render_all(video, clips, outdir, segs, cfg, n_rejected=None, guest=None, existing=()):
    existing = list(existing)
    first = len(existing) + 1
    layout, plans = frame_clips(video, clips, outdir, segs, cfg, first)
    if guest and guest.get("name") and not guest.get("side") and len(layout.get("slots", [])) >= 2:
        print("[graphics] two people are on screen and the guest's side was not given, so no name tag is shown")
    # Stage 3 plans + graphics for every clip first (CPU), so Stage 4 images are made in one GPU session
    full, seen = [], [b for c in existing for b in (c.get("edit_plan") or {}).get("broll", [])]
    for i, c in enumerate(clips, first):  # B-roll scenes are not repeated across the episode
        full.append(edit_and_graphics(video, c, i, outdir, segs, cfg, plans[i - first], guest, seen, layout))
        seen += full[-1]["edit"]["broll"]

    # Stage 4 B-roll: load the image model once (LLM and Whisper are already unloaded)
    imgs = {}
    if cfg.broll.enabled:
        reqs = [{"key": f"clip_{i:02d}_b{k + 1}", "prompt": p}
                for i, pl in enumerate(full, first) for k, (_a, _b, p) in enumerate(pl["edit"]["broll"])]
        if reqs:
            finder = FaceFinder(cfg.speakers.get("min_detection_confidence", 0.3))
            imgs, blog = broll.generate_all(reqs, outdir, cfg, finder)
            finder.close()
            for line in blog:
                print(f"  {line}")
    music.assign(clips, cfg, existing)        # re-rendered clips from before keep their track

    print(f"[render] {len(clips)} clips")
    report = [f"# Clips from {video.name}\n\nLayout: {layout['type']} (see layout.png)\n"]
    for i, (c, plan) in enumerate(zip(clips, full), first):
        progress("render", i - first, len(clips), f"Rendering clip {i - first + 1} of {len(clips)}: {c.get('title', '')}")
        print(f"  clip {i}: {fmt(c['start'])}-{fmt(c['end'])}  score {c['score']:.0f}  {c.get('title', '')}")
        keys = [f"clip_{i:02d}_b{k + 1}" for k in range(len(plan["edit"]["broll"]))]
        plan["broll"] = [(a, b, imgs[key]) for (a, b, _p), key in zip(plan["edit"]["broll"], keys) if key in imgs]
        plan["ken_burns"] = cfg.broll.ken_burns
        if cfg.sound.enabled:
            plan["sound"] = sound_plan(c, i, plan, cfg, video, outdir)
        c["stage4"] = {
            "broll": [(a, p, key) for (a, _b, p), key in zip(plan["edit"]["broll"], keys) if key in imgs],
            "sfx": len(plan.get("sound", {}).get("sfx", [])),
            "music": music.describe(c) if plan.get("sound", {}).get("music") else None,
        }
        outs = render(video, c, i, outdir, cfg.render, cfg.render.formats, plan)
        labels = cfg.select.get("audiences") or {}
        aud = ", ".join(labels.get(x, x) for x in c["audience"]) or "untagged"
        report.append(
            f"\n## Clip {i:02d}: {postcopy.sanitize(c.get('title', ''), Counter())}\n"
            f"- Files: {', '.join(p.name for p in outs.values())}, clip_{i:02d}_copy.md\n"
            f"- Time: {fmt(c['start'])} to {fmt(c['end'])} ({c['end'] - c['start']:.0f}s)\n"
            f"- Score: {c['score']:.0f}/10\n"
            f"- Hook ({c['hook_type'].replace('_', ' ')}): {c.get('hook', '')}\n"
            f"- Type: {c.get('type_label') or (cfg.select.get('types') or {}).get(c['clip_type'], 'Other')}\n- Audience: {aud}\n"
            f"- Why: {c.get('reason', '')}\n"
            f"- Vertical shots: {describe_shots(c, layout)}\n"
            f"- Edit: {describe_edit(c)}\n"
            + describe_stage4(c)
            + "".join(f"- Warning: {w}\n" for w in c.get("warnings", []))
        )
    (outdir / "selection.json").write_text(json.dumps(existing + clips, indent=2, ensure_ascii=False), encoding="utf-8")
    old_report = outdir / "clips.md"
    if existing and old_report.exists():  # keep the earlier clips' notes and add the new ones under them
        report[0] = old_report.read_text(encoding="utf-8")
    if n_rejected is not None:
        report.append(f"\n{n_rejected} proposals rejected, see rejected.json\n")
    (outdir / "clips.md").write_text("".join(report), encoding="utf-8")
    print(f"[done] clips saved in: {outdir}")
    progress("render", len(clips), len(clips), "All clips rendered")
    progress("done", 1, 1, "Finished")


if __name__ == "__main__":
    main()
