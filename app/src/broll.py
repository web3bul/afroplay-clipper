"""Stage 4: local B-roll stills with SDXL-Lightning (4 steps), fully offline.

Licence: SDXL-Lightning and SDXL base are OpenRAIL++ (commercial use allowed within the
licence's use restrictions). SDXL-Turbo was NOT used: its licence is non-commercial.

Safety, enforced in code (the prompt alone is not trusted):
  - names / brands the guest mentioned (capitalised mid-sentence in the transcript) are
    removed from image prompts, and every prompt gets a "no people, no text, no logos" suffix
    (SDXL-Lightning runs without guidance, so negative prompts would have no effect)
  - every image is scanned with the MediaPipe face detector; images with a face are
    regenerated with a new seed and dropped after `max_tries`
VRAM: load -> generate everything for all clips -> unload, after the LLM has been unloaded.
"""
import gc
import hashlib
import json
import re
from pathlib import Path

import numpy as np

from .util import progress

BASE ="stabilityai/stable-diffusion-xl-base-1.0"
LIGHTNING = ("ByteDance/SDXL-Lightning", "sdxl_lightning_4step_unet.safetensors")
VAE = "madebyollin/sdxl-vae-fp16-fix"
# CLIP reads only 77 tokens: scene (capped at MAX_WORDS) + style + this suffix must fit,
# otherwise the safety words at the end are silently dropped (seen in testing).
SAFE = "no people, no faces, no hands, no text, no letters, no signs, no logos"
MAX_WORDS = 30
SIZES = {"vertical": (768, 1344), "landscape": (1344, 768)}


def proper_nouns(transcript):
    """Capitalised words that are not sentence starts: names, brands, projects, places."""
    out = set()
    for m in re.finditer(r"(?<=[a-z,;] )([A-Z][A-Za-z0-9]+)", transcript):
        if m.group(1) not in {"I", "I'm", "I've", "I'll", "OK"}:
            out.add(m.group(1).lower())
    return out


# Subjects that inherently carry text, numbers or printed faces (banknotes show real people).
RISKY = re.compile(
    r"\$|\b(?:bills?|banknotes?|paper money|cash|dollars?|naira|currency notes?|screens?|apps?|interface|"
    r"displaying|monitor|code|signs?|signage|posters?|billboards?|newspapers?|documents?|charts?|graphs?|"
    r"letters?|text|question mark|logos?|labels?|calculator|book covers?|keyboard keys)\b", re.I)


def clean_prompt(prompt, banned):
    """Drop words naming people / brands from the clip. Returns "" if the scene is built
    around something that carries text or faces (the caller then skips it)."""
    p = re.sub(r"\b(?:with )?no [^,.;]*", "", str(prompt), flags=re.I)  # model's own "no people or text"
    if RISKY.search(p):
        return ""
    words = [w for w in re.split(r"\s+", p) if re.sub(r"\W", "", w).lower() not in banned]
    return re.sub(r"\s+", " ", " ".join(words[:MAX_WORDS])).strip(" ,.")


def check_token_budget(pipe, text):
    """Number of CLIP tokens in the final prompt (must be <= 77 or the end is dropped)."""
    return len(pipe.tokenizer(text).input_ids)


class ImageGen:
    def __init__(self, style=""):
        import torch
        from diffusers import AutoencoderKL, EulerDiscreteScheduler, StableDiffusionXLPipeline, UNet2DConditionModel
        from huggingface_hub import hf_hub_download
        from safetensors.torch import load_file
        from transformers import CLIPTextModel, CLIPTextModelWithProjection, CLIPTokenizer
        self.torch = torch
        self.style = style
        fp16, local = torch.float16, {"local_files_only": True}
        # assembled from parts: only the files downloaded for this (no SDXL base UNet or VAE)
        unet = UNet2DConditionModel.from_config(UNet2DConditionModel.load_config(BASE, subfolder="unet", **local))
        unet.load_state_dict(load_file(hf_hub_download(*LIGHTNING, **local)))
        self.pipe = StableDiffusionXLPipeline(
            vae=AutoencoderKL.from_pretrained(VAE, dtype=fp16, **local),
            text_encoder=CLIPTextModel.from_pretrained(BASE, subfolder="text_encoder", variant="fp16", dtype=fp16, **local),
            text_encoder_2=CLIPTextModelWithProjection.from_pretrained(BASE, subfolder="text_encoder_2", variant="fp16",
                                                                       dtype=fp16, **local),
            tokenizer=CLIPTokenizer.from_pretrained(BASE, subfolder="tokenizer", **local),
            tokenizer_2=CLIPTokenizer.from_pretrained(BASE, subfolder="tokenizer_2", **local),
            unet=unet.to(fp16),
            scheduler=EulerDiscreteScheduler.from_pretrained(BASE, subfolder="scheduler", timestep_spacing="trailing", **local),
        ).to("cuda")
        self.pipe.set_progress_bar_config(disable=True)

    def generate(self, prompt, size, seed):
        g = self.torch.Generator("cuda").manual_seed(seed)
        full = f"{prompt}, {self.style}, {SAFE}" if self.style else f"{prompt}, {SAFE}"
        words = prompt.split()
        while check_token_budget(self.pipe, full) > 77 and len(words) > 6:  # trim the scene, never the safety words
            words = words[:-2]
            full = f"{' '.join(words)}, {self.style}, {SAFE}" if self.style else f"{' '.join(words)}, {SAFE}"
        return self.pipe(full, num_inference_steps=4, guidance_scale=0, width=size[0], height=size[1],
                         generator=g).images[0]

    def close(self):
        del self.pipe
        gc.collect()
        self.torch.cuda.empty_cache()


def _has_face(img, finder):
    from .faces import HALVES
    rgb = np.asarray(img.convert("RGB"))
    return bool(finder.detect_tiled(rgb, HALVES + [(0.0, 0.0, 1.0, 1.0)]))


def generate_all(requests, outdir, cfg, finder):
    """requests: [{"key": "clip_02_b1", "prompt": str}]. Writes broll/<key>_<fmt>.png.
    Returns {key: {fmt: path}} for images that passed the face check, plus a log list."""
    bdir = Path(outdir) / "broll"
    bdir.mkdir(exist_ok=True)
    meta_file = bdir / "broll.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    todo, done, log = [], {}, []
    wanted = {f"{r['key']}_{f}.png" for r in requests for f in cfg.render.formats}
    for old in bdir.glob("clip_*.png"):  # images from earlier runs that this plan no longer uses
        if old.name not in wanted:
            old.unlink()
    meta = {k: v for k, v in meta.items() if any(k == r["key"] for r in requests)}
    for r in requests:
        h = hashlib.md5((r["prompt"] + cfg.broll.style).encode()).hexdigest()[:10]
        paths = {f: bdir / f"{r['key']}_{f}.png" for f in cfg.render.formats}
        if meta.get(r["key"]) == h and all(p.exists() for p in paths.values()):
            done[r["key"]] = {f: str(p) for f, p in paths.items()}  # cached
        else:
            todo.append((r, h, paths))
    if todo:
        print(f"[broll] loading SDXL-Lightning, {len(todo)} image moments to generate")
        progress("broll", 0, len(todo), "Loading the image model")
        gen = ImageGen(cfg.broll.style)
        try:
            for k, (r, h, paths) in enumerate(todo):
                progress("broll", k, len(todo), f"Drawing image {k + 1} of {len(todo)}")
                ok = {}
                for f, p in paths.items():
                    for attempt in range(cfg.broll.max_tries):
                        seed = int(h, 16) % 10_000_000 + attempt * 7919
                        img = gen.generate(r["prompt"], SIZES[f], seed)
                        if _has_face(img, finder):
                            log.append(f"{r['key']} {f}: face detected, regenerating (try {attempt + 1})")
                            continue
                        img.save(p)
                        ok[f] = str(p)
                        break
                if len(ok) == len(paths):
                    done[r["key"]] = ok
                    meta[r["key"]] = h
                else:
                    log.append(f"{r['key']}: dropped, faces kept appearing")
        finally:
            gen.close()
            print("[broll] image model unloaded")
        meta_file.write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return done, log
