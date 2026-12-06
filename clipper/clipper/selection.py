"""Sélection des clips candidats par Claude.

Claude reçoit la transcription découpée en phrases numérotées et rend des bornes
en numéros de phrase : les clips démarrent et finissent donc toujours sur une
frontière de phrase. Les transcriptions trop longues sont découpées en blocs qui
se recouvrent, puis les candidats sont fusionnés (chevauchement < 20 %).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .db import DB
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
        }
    },
    "required": ["candidates"],
    "additionalProperties": False,
}


@dataclass
class ClaudeResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int


# Signature d'une fonction d'appel à Claude : (cfg, system, user, schema) -> ClaudeResult.
# Remplaçable dans les tests.
Caller = Callable[[Config, str, str, dict], ClaudeResult]


# --- Prompts -------------------------------------------------------------------

def load_prompt(cfg: Config, name: str) -> tuple[str, str]:
    """Lit prompts/<name>.md et renvoie (système, gabarit utilisateur)."""
    text = (cfg.prompts_dir / f"{name}.md").read_text(encoding="utf-8")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()
    if "===SYSTEM_END===" not in text:
        return "", text
    system, user = text.split("===SYSTEM_END===", 1)
    return system.strip(), user.strip()


def render(template: str, values: dict[str, Any]) -> str:
    """Remplace les {{variables}}. Une variable inconnue reste telle quelle (visible au débogage)."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values.get(m.group(1), m.group(0))), template)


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

def extract_json(text: str) -> Any:
    """Tolère les blocs ```json``` ou du texte autour de l'objet JSON."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("Réponse de Claude sans JSON exploitable")
        return json.loads(text[start:end + 1])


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


# --- Appel à Claude -------------------------------------------------------------

def call_claude(cfg: Config, system: str, user: str, schema: dict) -> ClaudeResult:
    import anthropic

    # Sans ANTHROPIC_API_KEY, le client utilise la connexion `ant auth login` si elle existe.
    client = anthropic.Anthropic()
    # Streaming : évite les délais d'attente HTTP sur les longues réponses.
    # Repli côté serveur : si le modèle décline, l'API rejoue la requête sur un autre modèle.
    with client.beta.messages.stream(
        model=cfg.get("claude.model", "claude-opus-5-5"),
        max_tokens=int(cfg.get("claude.max_tokens", 32000)),
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={
            "effort": cfg.get("claude.effort", "high"),
            "format": {"type": "json_schema", "schema": schema},
        },
        system=system,
        messages=[{"role": "user", "content": user}],
    ) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude a refusé la requête")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("Réponse de Claude tronquée (augmente claude.max_tokens)")
    text = "".join(b.text for b in msg.content if b.type == "text")
    return ClaudeResult(text, msg.model, msg.usage.input_tokens, msg.usage.output_tokens)


def claude_cost(cfg: Config, res: ClaudeResult) -> float:
    prices = cfg.get(f"pricing.anthropic.{res.model}") or cfg.get(
        f"pricing.anthropic.{cfg.get('claude.model')}") or {"input": 0, "output": 0}
    return (res.input_tokens * prices["input"] + res.output_tokens * prices["output"]) / 1_000_000


# --- Étape complète ---------------------------------------------------------------

def select(cfg: Config, db: DB, video_id: str, caller: Caller | None = None) -> list[dict]:
    caller = caller or call_claude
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
    cache_dir = cfg.subdir("selections")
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
            "min_duration": cfg.get("clips.min_duration_s", 120) // 60,
            "max_duration": cfg.get("clips.max_duration_s", 300) // 60,
        })
        # Cache par contenu exact du prompt : une reprise après crash ne repaie pas un bloc déjà traité.
        key = hashlib.sha256((cfg.get("claude.model", "") + sys_txt + user).encode()).hexdigest()[:16]
        cache = cache_dir / f"{video_id}.bloc{n}.{key}.json"
        if cache.exists():
            text = json.loads(cache.read_text(encoding="utf-8"))["text"]
            log.info("[%s] Bloc %d/%d : réponse en cache", video_id, n, len(ranges))
        else:
            log.info("[%s] Bloc %d/%d : appel à Claude (%s)…", video_id, n, len(ranges),
                     cfg.get("claude.model"))
            res = caller(cfg, sys_txt, user, CANDIDATES_SCHEMA)
            text = res.text
            cost = claude_cost(cfg, res)
            db.add_cost(video_id, "anthropic", "selection", cost,
                        {"model": res.model, "in": res.input_tokens, "out": res.output_tokens})
            cache.write_text(json.dumps({"text": res.text, "model": res.model}, ensure_ascii=False),
                             encoding="utf-8")
            log.info("[%s] Bloc %d : %d jetons entrée, %d sortie, %.3f $", video_id, n,
                     res.input_tokens, res.output_tokens, cost)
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
    return final
