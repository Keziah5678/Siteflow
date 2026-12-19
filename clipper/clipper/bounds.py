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


TOLERANCE_S = 1.0  # une seconde de marge : « 1 min 30 (maximum 1 min 30) » ne doit plus être rejeté


def check_duration(start: float, end: float, min_s: float, max_s: float) -> str | None:
    """Renvoie la raison du rejet, ou None si la durée est acceptable."""
    d = end - start
    if d < min_s:
        return f"Trop court : {fmt_duration(d)} (minimum {fmt_duration(min_s)})"
    if d > max_s + TOLERANCE_S:
        return f"Trop long : {fmt_duration(d)} (maximum {fmt_duration(max_s)})"
    return None


def fit_long(sentences: list[Sentence], words: list[Word], first: int, last: int, margin: float,
             total: float | None, min_s: float, max_s: float) -> tuple[float, float, int] | None:
    """Raccourcit un passage trop long au lieu de le jeter : on retire les dernières phrases (le début,
    l'accroche, est gardé) jusqu'à tenir dans `max_s`. Une seule phrase trop longue : coupe après le
    dernier mot qui tient. Renvoie (début, fin, dernière phrase gardée) ou None si c'est impossible."""
    for b in range(last, first - 1, -1):
        start, end = snap(sentences, words, first, b, margin, total)
        if end - start <= max_s + TOLERANCE_S:
            if end - start >= min_s:
                return start, end, b
            break
    start, _ = snap(sentences, words, first, first, margin, total)
    w_first = sentences[first].first_word
    w_end = sentences[last].last_word
    fitting = [i for i in range(w_first, w_end + 1) if words[i].end + margin <= start + max_s]
    if not fitting:
        return None
    end = round(min(words[fitting[-1]].end + margin, start + max_s), 3)
    if end - start < min_s:
        return None
    return start, end, last


def shorten_clip(cfg: Config, db: DB, clip_id: int) -> tuple[float, float]:
    """Clip écarté car trop long : raccourci à la durée maximale et remis parmi les candidats."""
    clip = db.clip(clip_id)
    vcfg = cfg.for_format(db.video(clip["video_id"])["format"])
    min_s = float(vcfg.get("clips.min_duration_s", 120))
    max_s = float(vcfg.get("clips.max_duration_s", 300))
    words = load_words(db, clip["video_id"])
    sentences = build_sentences(words)
    a, b = clip["start_sentence"], clip["end_sentence"]
    fit = None
    if a is not None and b is not None and b < len(sentences):
        fit = fit_long(sentences, words, a, b, float(vcfg.get("clips.margin_s", 0.3)),
                       db.video(clip["video_id"])["duration"], min_s, max_s)
    if fit is None:  # pas de phrases (temps forts) : on garde simplement le début
        start = clip["start"]
        fit = (start, round(start + max_s, 3), b)
    start, end, last = fit
    fields = dict(start=start, end=end, status="candidat", reject_reason=None)
    if last is not None:
        fields["end_sentence"] = last
    db.update_clip(clip_id, **fields)
    log.info("[%s] Clip %s raccourci à %s", clip["video_id"], clip_id, fmt_duration(end - start))
    return start, end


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
        if reason and reason.startswith("Trop long"):
            fit = fit_long(sentences, words, a, b, margin, total, min_s, max_s)
            if fit:  # trop long : raccourci plutôt que jeté
                start, end, b = fit
                log.info("[%s] Clip « %s » raccourci à %s", video_id, clip["topic"][:60], fmt_duration(end - start))
                reason = None
        if reason:
            db.update_clip(clip["id"], start=start, end=end, status="hors_duree", reject_reason=reason)
            log.info("[%s] Clip « %s » rejeté : %s", video_id, clip["topic"][:60], reason)
            rejected += 1
        else:
            import sqlite3

            try:
                db.update_clip(clip["id"], start=start, end=end, end_sentence=b)
            except sqlite3.IntegrityError:
                # Même passage déjà enregistré (sélection refaite) : le doublon est retiré.
                with db.tx() as c:
                    c.execute("DELETE FROM clips WHERE id=? AND status='candidat'", (clip["id"],))
                continue
            kept += 1
    db.update_video(video_id, status="bornee", error=None)
    log.info("[%s] Bornes : %d clip(s) retenu(s), %d rejeté(s) pour durée", video_id, kept, rejected)
