"""Temps forts sans paroles (sport, concert, gaming…) : repérés au son, pas à la transcription.

Un match de tennis ou de foot n'a presque pas de paroles : la sélection par Claude n'a rien à lire.
On écoute alors l'énergie du son : un point gagnant, un but ou une action folle font monter le son
bien au-dessus du niveau ambiant (cris, applaudissements, commentateur qui s'emballe).

Méthode : volume (dB) par tranche de 0,5 s → niveau de fond (médiane glissante sur 60 s) →
« excitation » = volume − fond. Chaque pic d'excitation donne un clip qui se termine juste après
la réaction et commence assez tôt pour montrer l'action qui l'a provoquée.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from .log import get_logger

log = get_logger("temps-forts")

RATE = 8000      # Hz : assez pour l'énergie du son, léger à lire même pour 3 h de match
HOP = 0.5        # s : une mesure de volume toutes les 0,5 s


def loudness(video: Path) -> np.ndarray:
    """Volume en dB toutes les HOP secondes, lu en continu depuis ffmpeg (mémoire constante)."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1",
           "-ar", str(RATE), "-f", "s16le", "-"]
    step = int(RATE * HOP)
    out: list[float] = []
    rest = np.zeros(0, np.float32)
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        assert proc.stdout is not None
        while True:
            buf = proc.stdout.read(step * 2 * 240)  # 2 min d'audio à la fois
            if not buf:
                break
            x = np.concatenate([rest, np.frombuffer(buf[: len(buf) // 2 * 2], np.int16).astype(np.float32) / 32768])
            n = len(x) // step
            if n:
                frames = x[: n * step].reshape(n, step)
                rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-10)
                out.extend((20 * np.log10(rms)).tolist())
            rest = x[n * step:]
    if not out:
        raise RuntimeError("Impossible de lire le son de la vidéo")
    return np.array(out, np.float32)


def _smooth(x: np.ndarray, width: int) -> np.ndarray:
    if width <= 1 or len(x) < width:
        return x.copy()
    k = np.ones(width, np.float32) / width
    pad = np.pad(x, (width // 2, width - 1 - width // 2), mode="edge")
    return np.convolve(pad, k, mode="valid")


def _rolling_median(x: np.ndarray, width: int) -> np.ndarray:
    """Médiane glissante, calculée sur une grille grossière puis interpolée (rapide sur 3 h)."""
    if len(x) <= width:
        return np.full_like(x, float(np.median(x)))
    stride = max(1, width // 6)
    centers = np.arange(0, len(x), stride)
    half = width // 2
    med = np.array([np.median(x[max(0, c - half): c + half + 1]) for c in centers], np.float32)
    return np.interp(np.arange(len(x)), centers, med).astype(np.float32)


def excitement(db_curve: np.ndarray) -> np.ndarray:
    """dB au-dessus du fond sonore local, lissé sur 2 s."""
    level = _smooth(db_curve, int(1 / HOP))
    base = _rolling_median(level, int(60 / HOP))
    return _smooth(level - base, int(2 / HOP))


def find_moments(db_curve: np.ndarray, min_s: float, max_s: float, max_clips: int,
                 total: float | None = None) -> list[dict]:
    """Candidats (début, fin, note, raison) autour des pics d'excitation, sans chevauchement."""
    exc = excitement(db_curve)
    duration = total or len(db_curve) * HOP
    if len(exc) < int(2 * min_s / HOP):
        return []
    # seuil : nettement au-dessus du fond, et parmi les moments les plus forts de la vidéo
    threshold = max(3.0, float(np.percentile(exc, 92)))
    order = np.argsort(exc)[::-1]
    target = min(max_s, max(min_s, min_s + 8))   # ~38 s en vertical : l'action + la réaction
    taken: list[tuple[float, float]] = []
    peaks: list[tuple[float, float]] = []
    for i in order:
        value = float(exc[i])
        if value < threshold or len(peaks) >= max_clips:
            break
        t = i * HOP
        if any(a - 2 <= t <= b + 2 for a, b in taken):
            continue
        # fin : quand la réaction retombe (au plus 8 s après le pic)
        j = i
        while j + 1 < len(exc) and (j - i) * HOP < 8 and exc[j + 1] > value * 0.35:
            j += 1
        end = min(duration, j * HOP + 1.5)
        start = max(0.0, end - target)
        # début calé sur un creux de son proche (coupe plus propre)
        lo, hi = int(max(0, start - 3) / HOP), int(min(end - min_s, start + 3) / HOP)
        if hi > lo:
            start = float(lo + int(np.argmin(db_curve[lo:hi]))) * HOP
        if end - start < min_s:
            start = max(0.0, end - min_s)
        if any(not (end <= a or start >= b) for a, b in taken):
            continue
        taken.append((start, end))
        peaks.append((t, value))
    if not peaks:
        return []
    top = max(v for _, v in peaks)
    out = []
    for (start, end), (t, value) in sorted(zip(taken, peaks), key=lambda p: -p[1][1]):
        score = int(round(60 + 35 * min(1.0, value / top)))
        out.append({"start": round(start, 2), "end": round(end, 2), "score": score,
                    "peak": round(t, 1), "lift_db": round(value, 1)})
    return out


def select_moments(video: Path, min_s: float, max_s: float, max_clips: int, total: float | None) -> list[dict]:
    curve = loudness(video)
    moments = find_moments(curve, min_s, max_s, max_clips, total)
    log.info("%s : %d temps fort(s) repéré(s) au son", video.name, len(moments))
    return moments
