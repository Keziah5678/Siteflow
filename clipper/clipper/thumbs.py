"""Miniatures : 10 images extraites du clip, la plus nette avec un visage est retenue,
texte posé avec Pillow, 1280×720 en JPEG sous 2 Mo.

L'image retenue et le texte se changent depuis la revue ; la miniature est alors régénérée.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .config import Config
from .cut import signature
from .db import DB
from .log import get_logger

log = get_logger("miniatures")

ASSETS = Path(__file__).resolve().parent.parent / "assets"
DEFAULT_FONT = ASSETS / "fonts" / "InterDisplay-Black.otf"
MAX_BYTES = 2 * 1024 * 1024
W, H = 1280, 720


# --- Extraction et notation des images ------------------------------------------

def frame_times(start: float, end: float, n: int) -> list[float]:
    """n instants répartis dans le clip, en évitant les 5 % du début et de la fin."""
    d = end - start
    lo, hi = start + d * 0.05, end - d * 0.05
    if n == 1:
        return [(lo + hi) / 2]
    return [round(lo + (hi - lo) * i / (n - 1), 3) for i in range(n)]


def extract_frame(src: Path, t: float, out: Path) -> None:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.3f}", "-i", str(src),
           "-frames:v", "1",
           "-vf", f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2",
           "-q:v", "2", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)


_face_detector = None


def score_frame(path: Path) -> dict:
    """Netteté (variance du laplacien) et surface relative du plus grand visage détecté."""
    global _face_detector
    import cv2

    img = cv2.imread(str(path))
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    if _face_detector is None:
        _face_detector = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    faces = _face_detector.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6,
                                            minSize=(gray.shape[1] // 20, gray.shape[1] // 20))
    face = max((w * h for (_x, _y, w, h) in faces), default=0) / (gray.shape[0] * gray.shape[1])
    return {"sharpness": round(sharpness, 1), "face": round(face, 4)}


def pick_best(frames: list[dict]) -> int:
    """Index de la meilleure image : la plus nette parmi celles avec un visage, sinon la plus nette."""
    with_face = [i for i, f in enumerate(frames) if f["face"] > 0]
    pool = with_face or list(range(len(frames)))
    return max(pool, key=lambda i: frames[i]["sharpness"])


# --- Composition --------------------------------------------------------------------

def load_font(cfg: Config, size: int) -> ImageFont.FreeTypeFont:
    path = cfg.get("thumbnail.font") or ""
    for candidate in (path, str(DEFAULT_FONT)):
        if candidate and Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default(size=size)


def wrap(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    """Répartit les mots sur des lignes qui tiennent dans max_w pixels."""
    lines: list[str] = []
    for word in text.split():
        trial = f"{lines[-1]} {word}" if lines else word
        if lines and draw.textlength(trial, font=font) <= max_w:
            lines[-1] = trial
        else:
            lines.append(word)
    return lines


def compose(cfg: Config, frame: Path, text: str, out: Path) -> Path:
    img = Image.open(frame).convert("RGB").resize((W, H))
    text = (text or "").strip()
    if cfg.get("thumbnail.uppercase", True):
        text = text.upper()
    if text:
        draw = ImageDraw.Draw(img)
        size = int(cfg.get("thumbnail.font_size", 120))
        stroke = int(cfg.get("thumbnail.stroke_width", 8))
        pad = int(cfg.get("thumbnail.padding", 50))
        max_w = int(W * float(cfg.get("thumbnail.max_width", 0.62)))
        # Réduit la police jusqu'à tenir sur 3 lignes maximum.
        while True:
            font = load_font(cfg, size)
            lines = wrap(draw, text, font, max_w)
            widths = [draw.textlength(l, font=font) for l in lines]
            if (len(lines) <= 3 and max(widths) <= max_w) or size <= 40:
                break
            size -= 8
        line_h = int(size * 1.08)
        block_h = line_h * len(lines)
        block_w = int(max(widths))
        pos = cfg.get("thumbnail.position", "bottom-left")
        x = pad if "left" in pos else (W - pad - block_w if "right" in pos else (W - block_w) // 2)
        y = pad if pos.startswith("top") else (H - pad - block_h if pos.startswith("bottom") else (H - block_h) // 2)
        for i, line in enumerate(lines):
            lx = x if "left" in pos else (x + block_w - widths[i] if "right" in pos else (W - widths[i]) // 2)
            draw.text((lx, y + i * line_h), line, font=font,
                      fill=cfg.get("thumbnail.text_color", "#FFFFFF"),
                      stroke_width=stroke, stroke_fill=cfg.get("thumbnail.stroke_color", "#000000"))
    tmp = out.with_suffix(".tmp.jpg")
    for quality in (92, 85, 75, 65, 50):
        img.save(tmp, "JPEG", quality=quality, optimize=True)
        if tmp.stat().st_size < MAX_BYTES:
            break
    tmp.replace(out)
    return out


# --- Étapes -----------------------------------------------------------------------

def prepare_frames(cfg: Config, db: DB, clip_id: int) -> list[dict]:
    clip = db.clip(clip_id)
    sig = signature(clip["start"], clip["end"])  # les images dépendent des bornes du clip
    if clip["frames_json"] and json.loads(clip["frames_json"]).get("sig") == sig:
        frames = json.loads(clip["frames_json"])["frames"]
        if all(Path(f["path"]).exists() for f in frames):
            return frames
    src = Path(db.video(clip["video_id"])["file_path"])
    folder = cfg.subdir("frames") / f"{clip['video_id']}_{clip_id}"
    folder.mkdir(parents=True, exist_ok=True)
    frames = []
    for i, t in enumerate(frame_times(clip["start"], clip["end"], int(cfg.get("thumbnail.frames", 10)))):
        path = folder / f"{i:02d}.jpg"
        extract_frame(src, t, path)
        frames.append({"path": str(path), "t": t, **score_frame(path)})
    best = pick_best(frames)
    db.update_clip(clip_id, frames={"sig": sig, "frames": frames}, thumb_frame=best)
    return frames


def render_thumb(cfg: Config, db: DB, clip_id: int, force: bool = False) -> Path:
    """(Re)génère la miniature si l'image ou le texte ont changé."""
    frames = prepare_frames(cfg, db, clip_id)
    clip = db.clip(clip_id)
    idx = clip["thumb_frame"] if clip["thumb_frame"] is not None else pick_best(frames)
    idx = min(max(0, idx), len(frames) - 1)
    text = clip["thumb_text"] or ""
    sig = f"{frames[idx]['path']}|{text}|{signature(clip['start'], clip['end'])}"
    out = cfg.subdir("thumbs") / f"{clip['video_id']}_{clip_id}.jpg"
    if not force and clip["thumb_path"] and Path(clip["thumb_path"]).exists() and clip["thumb_sig"] == sig:
        return out
    compose(cfg, Path(frames[idx]["path"]), text, out)
    db.update_clip(clip_id, thumb_path=str(out), thumb_sig=sig, thumb_frame=idx)
    return out


def thumbs_video(cfg: Config, db: DB, video_id: str) -> None:
    """Étape « miniatures » : tous les clips retenus d'une vidéo, puis passage en revue."""
    clips = db.clips(video_id, ["candidat", "valide"])
    for c in clips:
        render_thumb(cfg, db, c["id"])
    db.update_video(video_id, status="en_revue", error=None)
    log.info("[%s] Miniatures prêtes : la vidéo est en revue", video_id)
