# Local AI Clipper: build brief

Offline AI agent that turns AfroPlay / Onchain Africa interviews into ready-to-post clips plus post copy.
Owner: Benjamin (Web3bull), founder of AfroPlay. Builds collaboratively; explain the plan before writing large chunks of code.

## Hard constraints
- 100% local. No ChatGPT, Claude, DeepSeek or any cloud AI API in the default path.
- LLM calls go through ONE function that targets an OpenAI-compatible endpoint (default: Ollama at http://localhost:11434/v1). Switching to a cloud endpoint later must be a config change only. Default stays local.
- Target machine: Windows 11, i7-12700KF, 32GB RAM, RTX 3060 12GB, 1TB NVMe. VRAM is the bottleneck: load models one at a time and unload between stages (Whisper -> LLM -> image model).
- Python 3.11, FFmpeg (NVENC available, fall back to libx264).

## Starting point
`clipper.py` is a working v1: faster-whisper transcription -> Ollama (qwen2.5:14b) picks moments -> OpenCV face-centred 9:16 crop -> ASS captions -> FFmpeg render. Refactor it into a package rather than growing one file.

Suggested layout:
```
clipper/
  config.yaml          # models, lengths, paths, endpoint
  afroplay_profile.md  # audience + clip types + voice rules (see below)
  examples/good/       # example clips + notes.txt (why each is good)
  examples/bad/        # optional: clips to avoid
  assets/sfx/          # royalty-free whoosh, pop, hit, riser
  assets/music/        # royalty-free low-key beds
  src/  transcribe.py  select.py  layout.py  edit.py  broll.py  captions.py  copy.py  render.py
  run.py
```

## Output per clip
1. `clip_XX_vertical.mp4`: 1080x1920, TikTok/IG, burned captions
2. `clip_XX_landscape.mp4`: 1920x1080, X/LinkedIn, burned captions (smaller)
3. Both versions are the SAME length.
4. `clip_XX_copy.md`: TikTok caption + hashtags; TWO X post options; one LinkedIn post (Company Page)

## Clip selection
- Length: 40s to 3 min hard cap, decided by content. Most clips 40-90s; only strong stories run longer. Never pad.
- Hook is everything: first 3 seconds must be a bold claim, surprising fact, question, story opener or hot take.
- Self-contained, no context needed, never cut mid-sentence (snap to Whisper segment boundaries).
- Score each clip 1-10 and tag which audience it serves.
- Few-shot learning (NOT fine-tuning): transcribe `examples/good` (and `bad`) once, cache, and inject as reference examples into the selection prompt with Benjamin's notes. Fine-tuning only once there are 100+ approved clips.
- Transcript chunked (~8 min windows, overlap) to fit local context.

## Audience (priority order)
1. People who want to get into Web3
2. Web3 builders
3. VCs
4. Other founders
5. People interested in tech

## Clip types (Hot Seat interview sections)
Doubt; Money and Trust; Law or Sustainability; Competition and Moat; Founder Under the Hood; The Turn.
Principle: human story first, product second, inspiration for African builders always present.

## Layouts to handle
- StreamYard side-by-side boxes (most interviews): detect the two boxes, know who is speaking, crop to the active speaker; cut to the listener box for reactions.
- Single wide camera, two people in frame (in-person): detect both faces, switch crop between them.
- Speaker detection: local diarization and/or mouth-movement / audio energy per face region.

## Editing features (stage 2+)
- Flash-forward hook: 0.5-1s of the clip's best moment at the start, then cut to the beginning.
- Punch-in zoom: REMOVED by the owner. Keep `edit.zoom: false` and `edit.flash_zoom: 1.0` in config.yaml.
- Reaction capture: cut to listener on laughter / smile / strong expression (local laughter detection + facial expression, e.g. MediaPipe blendshapes).
- B-roll: LLM writes image prompts from transcript; generate locally (SDXL / SDXL-Turbo on the 3060); slow Ken Burns zoom; overlay 2-4s. NEVER generate real identifiable people (guests included) or brand/project logos.
- Motion graphics: keyword pop-ups, guest name + title lower-third, optional progress bar.
- Sound: royalty-free SFX from assets (whoosh on cuts, subtle hit on key numbers, sparingly); quiet music bed with sidechain ducking under speech (FFmpeg sidechaincompress). No copyrighted/trending music.
- Change the visual at least every ~5-8s (zoom, cut, B-roll, pop-up).

## Copy rules (non-negotiable, enforce in code after generation)
- NEVER em dashes (strip/replace with commas). NEVER emoji.
- No filler, no corporate tone, no AI-sounding language. Short declarative sentences, punchy hooks.
- X: present TWO options; close with "Africa is building." plus relevant hashtags.
- LinkedIn: keyword-rich prose, broader hashtag set, no links in body, use "link in comments". Posts go on the AfroPlay Company Page.
- Accuracy: never state funding/backing ("backed by"), "first", "zero fees" or similar claims unless verified; confirm guest's exact title; flag unverifiable claims rather than embedding them. Add a "verify before posting" list to each copy file for any claim/title/number used.
- Brand: AfroPlay, show Onchain Africa, host Web3bull. X @Afro_Play. Sign-off "Africa is building."

## Build stages
1. Refactor + config + OpenAI-compatible LLM layer + few-shot examples + audience profile + dual-format render (vertical + landscape, captions) + copy generation with rule enforcement.
2. Layout detection (StreamYard / wide cam) + active-speaker crop + reaction cuts.
3. Punch-in zooms, flash-forward hook, motion graphics.
4. Local B-roll generation + SFX/music bed.
5. Optional: yt-dlp helper to download example clips; simple review UI.

Test each stage on a real episode before moving on.
