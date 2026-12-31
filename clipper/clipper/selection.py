"""Sélection des clips candidats par Claude.

Claude reçoit la transcription découpée en phrases numérotées et rend des bornes
en numéros de phrase : les clips démarrent et finissent donc toujours sur une
frontière de phrase. Les transcriptions trop longues sont découpées en blocs qui
se recouvrent, puis les candidats sont fusionnés (chevauchement < 20 %).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import llm
from .bounds import fmt_duration
from .config import Config, ConfigError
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
                    "criteria": {
                        "type": "object",
                        "properties": {k: {"type": "integer"} for k in ("accroche", "autonomie", "chute",
                                                                         "emotion", "partage")},
                        "required": ["accroche", "autonomie", "chute", "emotion", "partage"],
                        "additionalProperties": False,
                    },
                    "hook_text": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["start_sentence", "end_sentence", "topic", "criteria", "hook_text", "reason"],
                "additionalProperties": False,
            },
        },
        "video_title": {"type": "string"},
    },
    "required": ["video_title", "candidates"],
    "additionalProperties": False,
}


# Note sur 100 = somme de 5 critères (dossier d'améliorations, section 3). C'est un classement interne
# entre les passages d'une vidéo, jamais une prédiction de vues.
CRITERIA: dict[str, int] = {"accroche": 30, "autonomie": 25, "chute": 20, "emotion": 15, "partage": 10}
CRITERIA_LABELS = {"accroche": "Accroche", "autonomie": "Compréhensible seul", "chute": "Vraie fin",
                   "emotion": "Émotion, surprise", "partage": "Envie de partager", "bonus_son": "Réaction du public"}
HOOK_MAX_WORDS = 8


def clamp_criteria(raw: Any) -> dict[str, int] | None:
    """Critères bornés à leur maximum ; None si la réponse n'en contient pas (anciennes réponses en cache)."""
    if not isinstance(raw, dict):
        return None
    out = {}
    for key, top in CRITERIA.items():
        try:
            out[key] = max(0, min(top, int(round(float(raw.get(key, 0))))))
        except (TypeError, ValueError):
            out[key] = 0
    return out


def clean_hook(text: Any) -> str:
    """Texte d'accroche affiché au début du clip : 8 mots au plus, sans guillemets autour."""
    words = " ".join(str(text or "").split()).strip(" «»\"'").split()
    return " ".join(words[:HOOK_MAX_WORDS])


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
            criteria = clamp_criteria(item.get("criteria"))
            score = sum(criteria.values()) if criteria else int(round(float(item["score"])))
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
            "criteria": criteria, "hook": clean_hook(item.get("hook_text")) or None,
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
    "paysage": ("des clips courts en 16:9 (plein écran) pour YouTube, TikTok, Instagram et Facebook : "
                "il faut une accroche dans les 3 premières secondes (phrase choc, question, "
                "promesse), du rythme, et une chute nette"),
    "vertical": ("des clips verticaux courts pour TikTok, Instagram Reels et YouTube Shorts : "
                 "il faut une accroche dans les 3 premières secondes (phrase choc, question, "
                 "promesse), du rythme, et une chute nette"),
}


# --- Étape complète ---------------------------------------------------------------

def select(cfg: Config, db: DB, video_id: str, caller: Caller | None = None) -> list[dict]:
    row = db.video(video_id)
    meta = json.loads(row["meta_json"] or "{}")
    sentences = build_sentences(load_words(db, video_id))
    words = sum(len(s.text.split()) for s in sentences)
    if words < int(cfg.get("selection.min_words", 150)):
        # Pas assez de paroles pour que Claude choisisse : match, concert, gaming… → temps forts au son.
        return select_highlights(cfg, db, video_id, words)
    system, user_tpl = load_prompt(cfg, "selection")

    min_clips = int(cfg.get("selection.min_clips", 5))
    max_clips = int(cfg.get("selection.max_clips", 15))
    ranges = chunk_ranges(sentences, float(cfg.get("selection.chunk_minutes", 90)) * 60,
                          float(cfg.get("selection.chunk_overlap_minutes", 10)) * 60)
    log.info("[%s] Sélection : %d phrases, %d bloc(s)", video_id, len(sentences), len(ranges))

    examples = learning_examples(db, row)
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
            "examples": examples, "transcript": format_transcript(part),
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

    if len(ranges) > 1 and len(all_cands) > 1:
        rank_globally(cfg, db, video_id, sentences, all_cands, caller)
    audio_bonus(cfg, row, all_cands)
    final = merge_candidates(all_cands, float(cfg.get("selection.max_overlap", 0.2)), max_clips)
    if len(final) < min_clips:
        log.warning("[%s] Seulement %d candidat(s) retenu(s) (minimum visé : %d)",
                    video_id, len(final), min_clips)
    inserted = db.save_candidates(video_id, final)
    log.info("[%s] %d candidat(s) enregistré(s)", video_id, inserted)
    if not final:
        db.update_video(video_id, note="Aucun passage assez fort pour un clip : essayez une vidéo plus longue ou plus vivante.")
    return final


# --- Classement global, bonus du son, apprentissage, recherche libre ----------------

RANKING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"ranking": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"},
                       "criteria": CANDIDATES_SCHEMA["properties"]["candidates"]["items"]["properties"]["criteria"]},
        "required": ["id", "criteria"], "additionalProperties": False}}},
    "required": ["ranking"], "additionalProperties": False,
}


def _clip_text(sentences: list[Sentence], c: dict, limit: int = 600) -> str:
    text = " ".join(s.text for s in sentences[c["start_sentence"]:c["end_sentence"] + 1])
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " …"


def rank_globally(cfg: Config, db: DB, video_id: str, sentences: list[Sentence], cands: list[dict],
                  caller: Caller | None = None) -> None:
    """Vidéo découpée en plusieurs blocs : les notes données bloc par bloc ne sont pas comparables.
    Une seule requête compare tous les candidats entre eux et renote leurs critères (sur place).
    En cas d'échec, on garde les notes des blocs."""
    system, user_tpl = load_prompt(cfg, "classement")
    blocks = []
    for i, c in enumerate(cands):
        blocks.append(f'<candidat id="{i}" debut="{fmt_ts(c["start"])}" duree="{c["end"] - c["start"]:.0f} s">\n'
                      f"Sujet : {c['topic']}\n{_clip_text(sentences, c)}\n</candidat>")
    user = render(user_tpl, {"candidates": "\n\n".join(blocks)})
    try:
        text = llm.cached_call(cfg, db, video_id, "selection", "selection-classement", system, user,
                               RANKING_SCHEMA, caller)
        data = extract_json(text)
        for item in data.get("ranking", []) if isinstance(data, dict) else []:
            i, crit = int(item.get("id", -1)), clamp_criteria(item.get("criteria"))
            if 0 <= i < len(cands) and crit:
                cands[i]["criteria"], cands[i]["score"] = crit, sum(crit.values())
        log.info("[%s] Classement global de %d candidats", video_id, len(cands))
    except ConfigError:
        raise
    except Exception as exc:  # noqa: BLE001 — le classement est un plus, pas une étape obligatoire
        log.warning("[%s] Classement global impossible, notes des blocs gardées : %s", video_id, exc)


def audio_bonus(cfg: Config, row, cands: list[dict]) -> None:
    """Rires, applaudissements, éclats de voix : jusqu'à +5 points pour un passage où le son s'emballe
    (même mesure que le mode temps forts). Sans effet si la source n'est pas lisible."""
    if not cands or not cfg.get("selection.audio_bonus", True):
        return
    path = Path(row["file_path"] or "")
    if not path.is_file():
        return
    try:
        from . import highlights

        exc = highlights.excitement(highlights.loudness(path))
    except Exception as e:  # noqa: BLE001
        log.warning("[%s] Bonus du son non calculé : %s", row["id"], e)
        return
    if not len(exc):
        return
    top = float(cfg.get("selection.audio_bonus_max", 5))
    for c in cands:
        a, b = int(c["start"] / highlights.HOP), int(c["end"] / highlights.HOP) + 1
        window = exc[max(0, a):max(a + 1, b)]
        if not len(window):
            continue
        bonus = int(round(min(top, max(0.0, (float(window.max()) - 6.0) / 2))))
        if bonus:
            c["score"] = min(100, c["score"] + bonus)
            c["criteria"] = {**(c.get("criteria") or {}), "bonus_son": bonus}


def learning_examples(db: DB, row, limit: int = 5) -> str:
    """Apprentissage : les passages que ce compte a gardés (les plus vus d'abord) et jetés sur ses autres
    vidéos, donnés en exemples à Claude. Vide pour un nouveau compte."""
    owner = "v.user_id IS NULL" if row["user_id"] is None else "v.user_id = ?"
    args = [] if row["user_id"] is None else [row["user_id"]]
    q = ("SELECT c.topic, c.score, c.views FROM clips c JOIN videos v ON v.id = c.video_id "
         f"WHERE {owner} AND c.video_id != ? AND c.status IN ({{}}) ORDER BY COALESCE(c.views, -1) DESC, "
         "c.updated_at DESC LIMIT ?")
    kept = db.conn.execute(q.format("'valide','upload_en_cours','programme'"), (*args, row["id"], limit)).fetchall()
    dropped = db.conn.execute(q.format("'rejete'"), (*args, row["id"], limit)).fetchall()
    if not kept and not dropped:
        return ""
    lines = ["Passages déjà jugés par ce créateur sur ses autres vidéos (inspire-toi de ses goûts, sans copier) :"]
    lines += [f"- gardé : « {r['topic']} »" + (f" ({r['views']} vues)" if r["views"] else "") for r in kept]
    lines += [f"- jeté : « {r['topic']} »" for r in dropped]
    return "\n".join(lines)


def search_moments(cfg: Config, db: DB, video_id: str, query: str, caller: Caller | None = None) -> int:
    """Recherche libre (« les moments où il parle d'argent ») : nouveaux candidats ajoutés à une vidéo
    déjà traitée, puis la vidéo repasse par bornes → titres → découpe → miniatures. Renvoie le nombre ajouté."""
    row = db.video(video_id)
    sentences = build_sentences(load_words(db, video_id))
    if not sentences:
        return 0
    system, user_tpl = load_prompt(cfg, "recherche")
    max_clips = int(cfg.get("selection.search_max_clips", 5))
    sys_txt = render(system, {
        "max_clips": max_clips,
        "min_duration": fmt_duration(cfg.get("clips.min_duration_s", 120)),
        "max_duration": fmt_duration(cfg.get("clips.max_duration_s", 300)),
        "format_desc": FORMAT_DESC.get(cfg.get("format") or "horizontal", FORMAT_DESC["horizontal"]),
    })
    ranges = chunk_ranges(sentences, float(cfg.get("selection.chunk_minutes", 90)) * 60,
                          float(cfg.get("selection.chunk_overlap_minutes", 10)) * 60)
    found: list[dict] = []
    for n, (a, b) in enumerate(ranges, 1):
        user = render(user_tpl, {"query": query, "title": row["title"] or "",
                                 "transcript": format_transcript(sentences[a:b + 1])})
        text = llm.cached_call(cfg, db, video_id, "recherche", f"recherche-bloc{n}", sys_txt, user,
                               CANDIDATES_SCHEMA, caller)
        cands, _errors = parse_candidates(text, sentences, (a, b))
        found.extend(cands)
    existing = [dict(start=c["start"], end=c["end"]) for c in db.clips(video_id) if c["status"] != "hors_duree"]
    max_overlap = float(cfg.get("selection.max_overlap", 0.2))
    new = [c for c in merge_candidates(found, max_overlap, max_clips)
           if all(overlap_ratio(c, e) < max_overlap for e in existing)]
    if not new:
        return 0
    for c in new:
        c["reason"] = (f"Trouvé pour « {query} ». " + (c.get("reason") or "")).strip()
    return db.save_candidates(video_id, new)


def select_highlights(cfg: Config, db: DB, video_id: str, words: int = 0) -> list[dict]:
    """Vidéo sans (ou presque sans) paroles : un clip par temps fort repéré au son (highlights.py)."""
    from . import highlights

    row = db.video(video_id)
    min_s = float(cfg.get("clips.min_duration_s", 120))
    max_s = float(cfg.get("clips.max_duration_s", 300))
    max_clips = int(cfg.get("selection.max_clips", 15))
    moments = highlights.select_moments(Path(row["file_path"]), min_s, max_s, max_clips, row["duration"])
    cands = []
    for n, m in enumerate(sorted(moments, key=lambda m: m["start"]), 1):
        cands.append({
            "start": m["start"], "end": m["end"], "score": m["score"],
            "topic": f"Temps fort n°{n} (vers {fmt_ts(m['peak'])}) : le son s'emballe, le public ou le "
                     f"commentateur réagit fort. Vidéo sans paroles (sport, action, spectacle).",
            "reason": f"Pic sonore +{m['lift_db']} dB au-dessus de l'ambiance à {fmt_ts(m['peak'])}",
        })
    meta = json.loads(row["meta_json"] or "{}")
    meta["mode"] = "temps_forts"
    db.update_video(video_id, meta=meta)
    inserted = db.save_candidates(video_id, cands)
    log.info("[%s] Mode temps forts (%d mots) : %d clip(s)", video_id, words, inserted)
    if not cands:
        db.update_video(video_id, note=(
            "Aucun temps fort repéré : la vidéo n'a presque pas de paroles et le son ne s'emballe jamais "
            "(pas de cris, d'applaudissements ni de commentaire animé). Essayez une vidéo avec le son d'origine."))
    return cands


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
