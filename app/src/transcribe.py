"""Stage 1: faster-whisper transcription with word timestamps (GPU, CPU fallback).

WhisperSession loads the model lazily, once, and frees VRAM on close(), so the episode and
any new example clips share one load, and nothing is loaded at all when everything is cached.
"""
import gc
import json
from pathlib import Path

from .mac import MAC
from .util import add_cuda_dlls, fmt, probe, progress


def _not_downloaded(e):
    """True when a model load failed only because the files aren't cached and the run is offline."""
    s = f"{type(e).__name__} {e}".lower()
    return "localentrynotfound" in s or "cached snapshot" in s or "offline mode" in s or "hf_hub_offline" in s


class WhisperSession:
    def __init__(self, tcfg):
        self.tcfg = tcfg
        self._model = None

    def model(self):
        if self._model is None:
            add_cuda_dlls()
            from faster_whisper import WhisperModel
            if MAC or self.tcfg.get("device", "auto") == "cpu":
                try:
                    self._model = WhisperModel(self.tcfg.model, device="cpu", compute_type="int8")
                except Exception as e:
                    if _not_downloaded(e):
                        self._not_downloaded_exit()
                    raise
                print(f"[transcribe] processor only, Whisper {self.tcfg.model}")
                return self._model
            try:
                self._model = WhisperModel(self.tcfg.model, device="cuda", compute_type="float16")
                print(f"[transcribe] GPU, Whisper {self.tcfg.model}")
            except Exception as e:
                if _not_downloaded(e):
                    self._not_downloaded_exit()
                print(f"  GPU load failed ({e}); falling back to CPU (slower).")
                try:
                    self._model = WhisperModel(self.tcfg.model, device="cpu", compute_type="int8")
                except Exception as e2:
                    if _not_downloaded(e2):
                        self._not_downloaded_exit()
                    raise
        return self._model

    def _not_downloaded_exit(self):
        raise SystemExit(f"The speech model '{self.tcfg.model}' isn't on this computer yet, and runs are offline. "
                         "Open the Models page in the app and press Download under This computer.")

    def transcribe(self, media, report=True):
        """Return [{"start", "end", "text", "words": [{"start", "end", "word"}]}].
        report=False for side jobs (example clips) so they don't move the episode's progress bar."""
        total = probe(media)[2] if report else 0
        if report:
            progress("transcribe", 0, total, "Loading the speech model")
        segments, _info = self.model().transcribe(
            str(media), word_timestamps=True, vad_filter=self.tcfg.vad_filter, language=self.tcfg.language
        )
        segs = []
        for s in segments:
            words = [{"start": w.start, "end": w.end, "word": w.word} for w in (s.words or [])]
            segs.append({"start": s.start, "end": s.end, "text": s.text.strip(), "words": words})
            print(f"\r  transcribed up to {fmt(s.end)}", end="", flush=True)
            if report:
                progress("transcribe", s.end, total, f"Transcribed up to {fmt(s.end)}")
        print()
        return segs

    def close(self):
        """Free VRAM before the LLM loads."""
        if self._model is not None:
            del self._model
            self._model = None
            gc.collect()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def load_or_transcribe(video, cache_path, whisper):
    """Use the cached transcript if present, otherwise transcribe and cache it."""
    cache_path = Path(cache_path)
    if cache_path.exists():
        print("[transcribe] using cached transcript")
        progress("transcribe", 1, 1, "Using the saved transcript")
        return json.loads(cache_path.read_text(encoding="utf-8"))
    segs = whisper.transcribe(video)
    cache_path.write_text(json.dumps(segs, ensure_ascii=False), encoding="utf-8")
    return segs
