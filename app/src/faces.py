"""MediaPipe Face Landmarker wrapper (CPU, no VRAM).

The detector is short-range: it misses faces that are small in the image. Running it per
region (each StreamYard box, or overlapping halves of a wide shot) roughly doubles the
detection rate on in-person two-shots. All coordinates returned are fractions of the full frame.
"""
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
MODEL = ROOT / "models" / "face_landmarker.task"
MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/face_landmarker/"
             "face_landmarker/float16/latest/face_landmarker.task")

# landmark indices (MediaPipe face mesh)
UPPER_LIP, LOWER_LIP, FOREHEAD, CHIN = 13, 14, 10, 152


class FaceFinder:
    def __init__(self, min_conf=0.3, max_faces=3):
        if not MODEL.exists():
            raise FileNotFoundError(f"Missing {MODEL}. Download it from:\n  {MODEL_URL}")
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision
        self._mp = mp
        self._lm = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(MODEL)),
            running_mode=vision.RunningMode.IMAGE, num_faces=max_faces,
            min_face_detection_confidence=min_conf, min_face_presence_confidence=min_conf,
            output_face_blendshapes=True))

    def detect(self, rgb, region=(0.0, 0.0, 1.0, 1.0), max_side=1280):
        """Faces inside region (x, y, w, h as frame fractions) of an RGB frame."""
        import cv2
        H, W = rgb.shape[:2]
        rx, ry, rw, rh = region
        x0, y0 = int(rx * W), int(ry * H)
        x1, y1 = int((rx + rw) * W), int((ry + rh) * H)
        tile = rgb[y0:y1, x0:x1]
        th, tw = tile.shape[:2]
        if th < 16 or tw < 16:
            return []
        scale = min(1.0, max_side / max(th, tw))
        if scale < 1.0:
            tile = cv2.resize(tile, (int(tw * scale), int(th * scale)), interpolation=cv2.INTER_AREA)
        img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=np.ascontiguousarray(tile))
        res = self._lm.detect(img)
        out = []
        for i, lms in enumerate(res.face_landmarks):
            xs = np.array([p.x for p in lms])
            ys = np.array([p.y for p in lms])
            fh = np.hypot(lms[FOREHEAD].x - lms[CHIN].x, (lms[FOREHEAD].y - lms[CHIN].y) * th / tw) or 1e-6
            mouth = np.hypot(lms[UPPER_LIP].x - lms[LOWER_LIP].x, (lms[UPPER_LIP].y - lms[LOWER_LIP].y) * th / tw) / fh
            bs = {c.category_name: c.score for c in res.face_blendshapes[i]} if res.face_blendshapes else {}
            out.append({
                "cx": rx + float(xs.mean()) * rw, "cy": ry + float(ys.mean()) * rh,
                "w": float(xs.max() - xs.min()) * rw, "h": float(ys.max() - ys.min()) * rh,
                "mouth": float(mouth),
                "jaw": bs.get("jawOpen", 0.0),
                "smile": (bs.get("mouthSmileLeft", 0.0) + bs.get("mouthSmileRight", 0.0)) / 2,
                "surprise": (bs.get("browInnerUp", 0.0) + (bs.get("eyeWideLeft", 0.0) + bs.get("eyeWideRight", 0.0)) / 2) / 2,
            })
        return out

    def detect_tiled(self, rgb, regions, dedupe=0.06):
        """Detect across several (possibly overlapping) regions; merge duplicates in overlaps."""
        faces = []
        for r in regions:
            for f in self.detect(rgb, r):
                if all(abs(f["cx"] - g["cx"]) > dedupe or abs(f["cy"] - g["cy"]) > dedupe for g in faces):
                    faces.append(f)
        return faces

    def close(self):
        self._lm.close()


HALVES = [(0.0, 0.0, 0.625, 1.0), (0.375, 0.0, 0.625, 1.0)]  # overlapping halves for wide shots
