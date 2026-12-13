"""Bornes des clips : recalage sur les mots, marge, contrôle de durée.

Les candidats arrivent déjà alignés sur des phrases (numéros de phrase rendus par
Claude). On cale le début juste avant le premier mot de la première phrase et la
fin juste après le dernier mot de la dernière phrase, avec une marge (0,3 s), sans
déborder sur le mot voisin. Hors de [2 min, 5 min], le clip est rejeté avec la raison.
"""

from __future__ import annotations

from .config import Config
from .db import DB
from .log import get_logger
from .transcript import Sentence, Word, build_sentences, load_words

log = get_logger("bornes")


def fmt_duration(seconds: float) -> str:
    m, s = divmod(int(round(seconds)), 60)
    return f"{m} min {s:02d}" if m else f"{s} s"


def snap(sentences: list[Sentence], words: list[Word], first: int, last: int,
         margin: float, total: float | None = None) -> tuple[float, float]:
    """Bornes (début, fin) en secondes pour les phrases first..last, marge incluse.

    La marge est réduite si elle mordrait sur le mot précédent ou suivant.
    """
    w_first = sentences[first].first_word
    w_last = sentences[last].last_word
    start = words[w_first].start - margin
    end = words[w_last].end + margin
    if w_first > 0:
        start = max(start, (words[w_first - 1].end + words[w_first].start) / 2)
    if w_last + 1 < len(words):
        end = min(end, (words[w_last].end + words[w_last + 1].start) / 2)
    start = max(0.0, start)
    if total:
        end = min(end, total)
    return round(start, 3), round(end, 3)


def check_duration(start: float, end: float, min_s: float, max_s: float) -> str | None:
    """Renvoie la raison du rejet, ou None si la durée est acceptable."""
    d = end - start
    if d < min_s:
        return f"Trop court : {fmt_duration(d)} (minimum {fmt_duration(min_s)})"
    if d > max_s:
        return f"Trop long : {fmt_duration(d)} (maximum {fmt_duration(max_s)})"
    return None


def apply_bounds(cfg: Config, db: DB, video_id: str) -> None:
    """Étape « bornes » : recale tous les candidats d'une vidéo, rejette ceux hors durée."""
    words = load_words(db, video_id)
    sentences = build_sentences(words)
    total = db.video(video_id)["duration"]
    margin = float(cfg.get("clips.margin_s", 0.3))
    min_s = float(cfg.get("clips.min_duration_s", 120))
    max_s = float(cfg.get("clips.max_duration_s", 300))
    kept = rejected = 0
    for clip in db.clips(video_id, ["candidat"]):
        a, b = clip["start_sentence"], clip["end_sentence"]
        if a is None or b is None or b >= len(sentences):
            continue  # clip ajusté à la main ou transcription changée : on ne touche pas
        start, end = snap(sentences, words, a, b, margin, total)
        reason = check_duration(start, end, min_s, max_s)
        if reason:
            db.update_clip(clip["id"], start=start, end=end, status="hors_duree", reject_reason=reason)
            log.info("[%s] Clip « %s » rejeté : %s", video_id, clip["topic"][:60], reason)
            rejected += 1
        else:
            import sqlite3

            try:
                db.update_clip(clip["id"], start=start, end=end)
            except sqlite3.IntegrityError:
                # Même passage déjà enregistré (sélection refaite) : le doublon est retiré.
                with db.tx() as c:
                    c.execute("DELETE FROM clips WHERE id=? AND status='candidat'", (clip["id"],))
                continue
            kept += 1
    db.update_video(video_id, status="bornee", error=None)
    log.info("[%s] Bornes : %d clip(s) retenu(s), %d rejeté(s) pour durée", video_id, kept, rejected)
