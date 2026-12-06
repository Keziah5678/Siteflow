"""Découpe ffmpeg : précise à la frame, 1080p 16:9, fondu audio, volume normalisé (−14 LUFS).

Le `-ss` placé avant `-i` avec réencodage est précis à la frame (ffmpeg décode depuis
l'image clé précédente et jette ce qui précède). La normalisation se fait en deux
passes avec le filtre loudnorm : mesure, puis correction linéaire.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from .config import Config
from .db import DB
from .log import get_logger

log = get_logger("decoupe")


def signature(start: float, end: float) -> str:
    return f"{start:.3f}-{end:.3f}"


def measure_loudness(src: Path, start: float, duration: float, target: float) -> dict | None:
    """Première passe loudnorm sur l'audio du segment. None si la mesure échoue (silence…)."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{start:.3f}", "-i", str(src),
           "-t", f"{duration:.3f}", "-vn",
           "-af", f"loudnorm=I={target}:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", proc.stderr, flags=re.S)
    if proc.returncode != 0 or not match:
        return None
    data = json.loads(match.group(0))
    try:
        if float(data["input_i"]) == float("-inf") or data["input_i"] == "-inf":
            return None
    except ValueError:
        return None
    return data


def audio_filter(duration: float, fade: float, target: float, measured: dict | None) -> str:
    if measured:
        norm = (f"loudnorm=I={target}:TP=-1.5:LRA=11:measured_I={measured['input_i']}"
                f":measured_TP={measured['input_tp']}:measured_LRA={measured['input_lra']}"
                f":measured_thresh={measured['input_thresh']}:offset={measured['target_offset']}"
                f":linear=true")
    else:
        norm = f"loudnorm=I={target}:TP=-1.5:LRA=11"
    # loudnorm suréchantillonne en interne : retour à 48 kHz. Les fondus viennent après la
    # normalisation pour ne pas fausser la mesure.
    fade_out = max(0.0, duration - fade)
    return (f"{norm},aresample=48000,afade=t=in:st=0:d={fade},"
            f"afade=t=out:st={fade_out:.3f}:d={fade}")


def cut_clip(cfg: Config, src: Path, out: Path, start: float, end: float) -> None:
    duration = end - start
    fade = float(cfg.get("clips.fade_s", 0.3))
    target = float(cfg.get("clips.loudness_lufs", -14))
    measured = measure_loudness(src, start, duration, target)
    vf = ("scale=1920:1080:force_original_aspect_ratio=decrease:flags=lanczos,"
          "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p")
    tmp = out.with_suffix(".tmp.mp4")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}",
           "-map", "0:v:0", "-map", "0:a:0?",
           "-vf", vf, "-af", audio_filter(duration, fade, target, measured),
           "-c:v", "libx264", "-preset", cfg.get("clips.x264_preset", "medium"),
           "-crf", str(cfg.get("clips.crf", 18)), "-profile:v", "high",
           "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
           "-movflags", "+faststart", str(tmp)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg a échoué : {proc.stderr.strip()[-400:]}")
    tmp.replace(out)


def cut_one(cfg: Config, db: DB, clip_id: int) -> Path:
    """Découpe un clip si son fichier est absent ou si ses bornes ont changé."""
    clip = db.clip(clip_id)
    video = db.video(clip["video_id"])
    out = cfg.subdir("clips") / f"{clip['video_id']}_{clip_id}.mp4"
    sig = signature(clip["start"], clip["end"])
    if clip["clip_path"] and Path(clip["clip_path"]).exists() and clip["cut_sig"] == sig:
        return Path(clip["clip_path"])
    log.info("[%s] Découpe du clip %d (%.0f s)…", clip["video_id"], clip_id, clip["end"] - clip["start"])
    cut_clip(cfg, Path(video["file_path"]), out, clip["start"], clip["end"])
    db.update_clip(clip_id, clip_path=str(out), cut_sig=sig)
    return out


def cut_video(cfg: Config, db: DB, video_id: str) -> None:
    """Étape « découpe » : tous les clips retenus d'une vidéo."""
    clips = db.clips(video_id, ["candidat", "valide"])
    for c in clips:
        cut_one(cfg, db, c["id"])
    db.update_video(video_id, status="decoupee", error=None)
    log.info("[%s] %d clip(s) découpé(s)", video_id, len(clips))
