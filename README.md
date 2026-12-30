# AfroPlay Clipper

## Download for Mac and Windows

**[Download AfroPlay Clipper](https://github.com/web3bul/afroplay-clipper/releases)**. It's an early test version, free for 30 days.

| Your computer | File to download |
|---|---|
| **Mac** with an Apple chip (M1 or newer) and macOS 15 or newer | `AfroPlay-Clipper-Mac.zip` |
| **Windows** 10 or 11, 64-bit | `AfroPlay-Clipper-Setup.exe` |

You also need an internet connection. The download page has the install steps for both, including how to get past the warning the first time you open it.

The rest of this page is about the source code, an earlier version of the project with its own setup.

## About the project

Turns a long founder interview into ready-to-post short clips and post copy, on your own computer.

It was built for [Onchain Africa](https://x.com/Afro_Play), AfroPlay's interview show with African Web3 founders. Cutting one episode into good clips by hand takes hours. This does the first pass: it finds the strong moments, frames the speaker, adds captions, and writes the posts. A person reviews and publishes.

![Finding a moment by keyword](docs/screenshots/find-a-moment.jpg)

## What it does

- **Picks the moments.** A language model reads the transcript and proposes clips of 40 seconds to 3 minutes. Code then enforces the rules: full sentences, a strong first line, a minimum score.
- **Renders two shapes.** Vertical (1080x1920) and landscape (1920x1080), the same length, with word-by-word captions.
- **Follows the speaker.** It detects side-by-side or single-camera layouts, tracks faces and mouth movement, and cuts to reactions.
- **Edits.** A flash-forward hook, keyword pop-ups, a name tag, generated B-roll, sound effects, a quiet music bed, and voice and picture noise removal.
- **Writes the posts.** TikTok, Instagram, X (two options), LinkedIn and YouTube Shorts, with a "verify before posting" list for claims, names and numbers.
- **Clips by keyword.** Search for a word, highlight the conversation in the transcript, preview it and cut exactly that.
- **Schedules.** Saves drafts, queues or schedules to X, Instagram and TikTok through Buffer.

| Highlight a conversation | Posts for each platform |
|---|---|
| ![Highlighting a conversation](docs/screenshots/highlight.jpg) | ![Share window](docs/screenshots/share.jpg) |

| Scheduling | New episode |
|---|---|
| ![Scheduling in Buffer](docs/screenshots/schedule.jpg) | ![New episode](docs/screenshots/new-episode.jpg) |

The screenshots use an invented guest and sample footage.

## How it works

```
video -> speech to text -> pick moments -> write posts and edit plan -> track faces -> make B-roll -> render
         faster-whisper    local LLM       local LLM                  MediaPipe      SDXL-Lightning   FFmpeg
```

| Part | Built with |
|---|---|
| Speech to text | faster-whisper (large-v3-turbo) |
| Language model | Ollama, qwen2.5:14b, through an OpenAI-compatible API |
| Face tracking | MediaPipe face landmarks |
| B-roll images | SDXL-Lightning with diffusers |
| Video and audio | FFmpeg (NVENC, with a CPU fallback) |
| App | FastAPI and plain HTML, CSS and JavaScript |
| Publishing | Buffer GraphQL API, Cloudflare R2 |

### Design decisions

- **Local first.** Interviews are unreleased material, so the default path sends nothing to a cloud AI service. An online model is an opt-in switch, and only transcript text is sent.
- **One graphics card, one model at a time.** A 12 GB card cannot hold everything, so each model is loaded for its stage and then released.
- **The model proposes, code decides.** Clip boundaries, post rules (no em dashes, no emoji, character limits, unsupported claims) and tags are enforced in code.
- **Both shapes from one decode**, so they can never drift in length.

## Setup

Built and tested on Windows 11 with an RTX 3060 (12 GB) and 32 GB of RAM.

You need Python 3.11, [FFmpeg](https://ffmpeg.org/download.html) on your PATH, [Ollama](https://ollama.com), and an NVIDIA graphics card.

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cu126
.venv\Scripts\python.exe -m pip install -r requirements.txt
ollama pull qwen2.5:14b
ollama create qwen2.5:14b-8k -f ollama/qwen2.5-14b-8k.Modelfile
.venv\Scripts\python.exe scripts/download_models.py
```

Then double-click `start_clipper.bat`, or run:

```powershell
.venv\Scripts\python.exe app.py
```

The app opens at `http://127.0.0.1:8765` and only accepts requests from your own computer. There is also a command line:

```powershell
.venv\Scripts\python.exe run.py "C:\Videos\episode.mp4" --guest "Ada Obi" --guest-title "Co-founder and CEO, Example Labs"
```

## Make it yours

- `config.yaml`: models, clip lengths, captions, sound levels, brand colours. Put personal settings in `config.local.yaml`, which Git ignores.
- `afroplay_profile.md`: who the audience is and what a great clip feels like.
- `examples/good/`: add clips you like, and copy `notes.example.txt` to `notes.txt` to say why.
- `assets/music/` and `assets/sfx/`: your own royalty-free audio. Sound effects are synthesised if the folder is empty.

## Optional online services

Nothing below is needed to make clips.

- **A free online language model**, chosen on the Models page.
- **Buffer and Cloudflare R2**, set up on the Publishing page. Buffer downloads each video from a link, so the clips you choose to send are copied to your own R2 bucket.

API keys are stored only in `config.local.yaml` on your computer.

## How it was built

I directed the product: the problem, the features, the rules for a good clip, and testing on real episodes. The code was written with AI assistance (Claude Code), as the commit history shows.
