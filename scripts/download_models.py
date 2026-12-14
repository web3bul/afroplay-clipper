"""Download every model file once, so that runs can work offline afterwards.

    python scripts/download_models.py

About 7.5 GB for the image model, plus the speech model and the face model. The language model is
separate: it is pulled with Ollama (see the README).
"""
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FACE_URL = ("https://storage.googleapis.com/mediapipe-models/face_landmarker/"
            "face_landmarker/float16/latest/face_landmarker.task")


def main():
    from faster_whisper import download_model
    from huggingface_hub import hf_hub_download, snapshot_download

    from src import config
    from src.broll import BASE, LIGHTNING, VAE

    face = ROOT / "models" / "face_landmarker.task"
    if not face.exists():
        print("Face model ...")
        face.parent.mkdir(exist_ok=True)
        urllib.request.urlretrieve(FACE_URL, face)

    speech = config.load().transcribe.model
    print(f"Speech model ({speech}) ...")
    download_model(speech)

    print("Image model (SDXL-Lightning) ...")
    snapshot_download(BASE, allow_patterns=[
        "model_index.json", "scheduler/*.json", "unet/config.json",
        "text_encoder/config.json", "text_encoder/model.fp16.safetensors",
        "text_encoder_2/config.json", "text_encoder_2/model.fp16.safetensors",
        "tokenizer/*", "tokenizer_2/*"])
    hf_hub_download(*LIGHTNING)
    snapshot_download(VAE, allow_patterns=["config.json", "diffusion_pytorch_model.safetensors"])
    print("All models are on this computer.")


if __name__ == "__main__":
    main()
