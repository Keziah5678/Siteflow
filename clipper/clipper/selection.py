"""Sélection des clips candidats par Claude.

Claude reçoit la transcription découpée en phrases numérotées et rend des bornes
en numéros de phrase : les clips démarrent et finissent donc toujours sur une
frontière de phrase. Les transcriptions trop longues sont découpées en blocs qui
se recouvrent, puis les candidats sont fusionnés (chevauchement < 20 %).
"""

from __future__ import annotations

import json
from typing import Any

from . import llm
from .bounds import fmt_duration
from .config import Config
from .db import DB
from .llm import ClaudeResult, Caller, extract_json, load_prompt, render  # noqa: F401 (réexport)
from .log import get_logger
from .transcript import Sentence, build_sentences, fmt_ts, load_words

log = get_logger("selection")

# Schéma imposé à la réponse de Claude (sorties structurées).
CANDIDATES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "candidates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "start_sentence": {"type": "integer"},
                    "end_sentence": {"type": "integer"},
                    "topic": {"type": "string"},
                    "score": {"type": "integer"},
                    "reason": {"type": "string"},
                },
                "required": ["start_sentence", "end_sentence", "topic", "score", "reason"],
                "additionalProperties": False,
            },
        },
        "video_title": {"type": "string"},
    },
    "required": ["video_title", "candidates"],
    "additionalProperties": False,
}


def format_transcript(sentences: list[Sentence]) -> str:
    return "\n".join(
        f"#{s.idx} [{fmt_ts(s.start)}–{fmt_ts(s.end)}] S{s.speaker}: {s.text}" for s in sentences
    )


def format_chapters(meta: dict[str, Any]) -> str:
    chapters = meta.get("chapters") or []
    if not chapters:
        return "(aucun)"
    return "\n".join(f"- {fmt_ts(c.get('start_time', 0))} {c.get('title', '')}" for c in chapters)


# --- Découpage en blocs ---------------------------------------------------------

def chunk_ranges(sentences: list[Sentence], max_s: float, overlap_s: float) -> list[tuple[int, int]]:
    """Blocs [i, j] (inclus) de durée ≤ max_s, chaque bloc reprenant les overlap_s dernières secondes du précédent."""
    if not sentences:
        return []
    if sentences[-1].end - sentences[0].start <= max_s:
        return [(0, len(sentences) - 1)]
    ranges: list[tuple[int, int]] = []
    i = 0
    while i < len(sentences):
        j = i
        while j + 1 < len(sentences) and sentences[j + 1].end - sentences[i].start <= max_s:
            j += 1
        ranges.append((i, j))
        if j == len(sentences) - 1:
            break
        # Début du bloc suivant : première phrase qui commence dans la zone de recouvrement.
        restart = j
        while restart > i + 1 and sentences[j].end - sentences[restart - 1].start <= overlap_s:
            restart -= 1
        i = max(restart, i + 1)
    return ranges


# --- Parsing et validation de la réponse ----------------------------------------

def parse_candidates(text: str, sentences: list[Sentence],
                     allowed: tuple[int, int] | None = None) -> tuple[list[dict], list[str]]:
    """Valide les candidats. Renvoie (candidats valides, motifs de rejet)."""
    data = extract_json(text)
    items = data.get("candidates") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError("Réponse de Claude : champ 'candidates' absent ou invalide")
    lo, hi = allowed or (0, len(sentences) - 1)
    valid: list[dict] = []
    errors: list[str] = []
    for n, item in enumerate(items, 1):
        try:
            a, b = int(item["start_sentence"]), int(item["end_sentence"])
            score = int(round(float(item["score"])))
            topic = str(item["topic"]).strip()
        except (KeyError, TypeError, ValueError) as exc:
            errors.append(f"candidat {n} : champ manquant ou invalide ({exc})")
            continue
        if not (lo <= a <= hi and lo <= b <= hi):
            errors.append(f"candidat {n} : phrases #{a}–#{b} hors de la transcription (#{lo}–#{hi})")
            continue
        if b < a:
            errors.append(f"candidat {n} : fin (#{b}) avant le début (#{a})")
            continue
        if not topic:
            errors.append(f"candidat {n} : sujet vide")
            continue
        valid.append({
            "start_sentence": a, "end_sentence": b,
            "start": sentences[a].start, "end": sentences[b].end,
            "topic": topic, "score": max(0, min(100, score)),
            "reason": str(item.get("reason", "")).strip(),
        })
    return valid, errors


# --- Fusion -----------------------------------------------------------------------

def overlap_ratio(a: dict, b: dict) -> float:
    """Chevauchement rapporté à la durée du plus court des deux clips."""
    inter = min(a["end"], b["end"]) - max(a["start"], b["start"])
    if inter <= 0:
        return 0.0
    shortest = min(a["end"] - a["start"], b["end"] - b["start"])
    return inter / shortest if shortest > 0 else 1.0


def merge_candidates(cands: list[dict], max_overlap: float, max_clips: int) -> list[dict]:
    """Garde les meilleurs candidats sans chevauchement excessif, triés par note."""
    kept: list[dict] = []
    for c in sorted(cands, key=lambda c: (-c["score"], c["start"])):
        if all(overlap_ratio(c, k) < max_overlap for k in kept):
            kept.append(c)
        if len(kept) >= max_clips:
            break
    return kept


FORMAT_DESC = {
    "horizontal": "des extraits horizontaux publiés comme des vidéos YouTube autonomes",
    "vertical": ("des clips verticaux courts pour TikTok, Instagram Reels et YouTube Shorts : "
                 "il faut une accroche dans les 3 premières secondes (phrase choc, question, "
                 "promesse), du rythme, et une chute nette"),
}


# --- Étape complète ---------------------------------------------------------------

def select(cfg: Config, db: DB, video_id: str, caller: Caller | None = None) -> list[dict]:
    row = db.video(video_id)
    meta = json.loads(row["meta_json"] or "{}")
    sentences = build_sentences(load_words(db, video_id))
    system, user_tpl = load_prompt(cfg, "selection")

    min_clips = int(cfg.get("selection.min_clips", 5))
    max_clips = int(cfg.get("selection.max_clips", 15))
    ranges = chunk_ranges(sentences, float(cfg.get("selection.chunk_minutes", 90)) * 60,
                          float(cfg.get("selection.chunk_overlap_minutes", 10)) * 60)
    log.info("[%s] Sélection : %d phrases, %d bloc(s)", video_id, len(sentences), len(ranges))

    all_cands: list[dict] = []
    for n, (a, b) in enumerate(ranges, 1):
        part = sentences[a:b + 1]
        chunk_note = "" if len(ranges) == 1 else (
            f"Ceci est le bloc {n}/{len(ranges)} de la vidéo ({fmt_ts(part[0].start)} à "
            f"{fmt_ts(part[-1].end)}). Les blocs se recouvrent : ne propose que des clips "
            f"entièrement contenus dans ce bloc. Propose jusqu'à {max_clips} candidats pour ce bloc."
        )
        user = render(user_tpl, {
            "title": meta.get("title") or row["title"] or "", "channel": meta.get("channel") or "",
            "duration": fmt_ts(meta.get("duration") or row["duration"] or 0),
            "chapters": format_chapters(meta), "chunk_note": chunk_note,
            "transcript": format_transcript(part),
        })
        sys_txt = render(system, {
            "min_clips": min_clips, "max_clips": max_clips,
            "min_duration": fmt_duration(cfg.get("clips.min_duration_s", 120)),
            "max_duration": fmt_duration(cfg.get("clips.max_duration_s", 300)),
            "format_desc": FORMAT_DESC.get(cfg.get("format") or "horizontal", FORMAT_DESC["horizontal"]),
        })
        text = llm.cached_call(cfg, db, video_id, "selection", f"selection-bloc{n}",
                               sys_txt, user, CANDIDATES_SCHEMA, caller)
        if n == 1:
            _maybe_retitle(db, video_id, row, text)
        cands, errors = parse_candidates(text, sentences, (a, b))
        for e in errors:
            log.warning("[%s] Candidat écarté : %s", video_id, e)
        all_cands.extend(cands)

    final = merge_candidates(all_cands, float(cfg.get("selection.max_overlap", 0.2)), max_clips)
    if len(final) < min_clips:
        log.warning("[%s] Seulement %d candidat(s) retenu(s) (minimum visé : %d)",
                    video_id, len(final), min_clips)
    inserted = db.save_candidates(video_id, final)
    log.info("[%s] %d candidat(s) enregistré(s)", video_id, inserted)
    if not final:
        words = sum(len(s.text.split()) for s in sentences)
        if words < int(cfg.get("selection.min_words", 150)):
            note = (f"Pas de clip : la vidéo contient trop peu de paroles ({words} mot{'s' if words > 1 else ''}). "
                    "Clipper découpe les passages où quelqu'un parle : importez une vidéo de quelques minutes "
                    "(podcast, interview, face caméra, live…).")
        else:
            note = ("Pas de clip : l'IA n'a trouvé aucun passage qui tienne seul et donne envie de regarder. "
                    "Essayez une vidéo plus longue ou plus riche en échanges.")
        db.update_video(video_id, note=note)
    return final


def _maybe_retitle(db: DB, video_id: str, row, text: str) -> None:
    """Vidéo envoyée en fichier : le nom du fichier (« ScreenRecording… ») est remplacé par un vrai titre."""
    if not str(row["url"] or "").startswith("fichier:"):
        return  # les vidéos YouTube gardent leur titre
    try:
        title = str((extract_json(text) or {}).get("video_title") or "").strip().strip("«»\"' ")[:80]
    except (ValueError, AttributeError):
        return
    if len(title) >= 4:
        db.update_video(video_id, title=title)
        meta = json.loads(row["meta_json"] or "{}")
        meta["title"] = title
        db.update_video(video_id, meta=meta)
        log.info("[%s] Titre de la vidéo : %s", video_id, title)
