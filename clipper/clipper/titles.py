"""Titres (3 propositions), description, 10 tags et texte de miniature, pour tous les clips d'une vidéo.

Un seul appel à Claude par vidéo (le contexte est commun, c'est moins cher).
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import llm
from .config import Config
from .db import DB
from .log import get_logger
from .transcript import build_sentences, fmt_ts, load_words

log = get_logger("titres")

# Textes par plateforme (lot 7) : légende et 3 à 5 hashtags adaptés à chacune.
PLATFORMS = ("tiktok", "instagram", "youtube")
PLATFORM_LABELS = {"tiktok": "TikTok", "instagram": "Instagram Reels", "youtube": "YouTube Shorts"}
PLATFORM_MAX = {"tiktok": 300, "instagram": 600, "youtube": 100}


def clean_platforms(raw: Any) -> dict[str, dict]:
    """{plateforme: {text, hashtags}} : texte raccourci à la limite de la plateforme, 3 à 5 hashtags
    en minuscules sans espace ni doublon. Vide si absent (anciennes réponses en cache)."""
    out: dict[str, dict] = {}
    if not isinstance(raw, dict):
        return out
    for key in PLATFORMS:
        item = raw.get(key)
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("text", "")).split())
        tags: list[str] = []
        for t in item.get("hashtags") or []:
            tag = re.sub(r"[^\w]", "", str(t).lstrip("#").lower(), flags=re.UNICODE)
            if tag and tag not in tags:
                tags.append(tag)
        if text:
            out[key] = {"text": shorten(text, PLATFORM_MAX[key]), "hashtags": tags[:5]}
    return out


TITLES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "clips": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "clip_id": {"type": "integer"},
                    "titles": {"type": "array", "items": {"type": "string"}},
                    "description": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "thumbnail_text": {"type": "string"},
                    "platforms": {
                        "type": "object",
                        "properties": {k: {
                            "type": "object",
                            "properties": {"text": {"type": "string"},
                                           "hashtags": {"type": "array", "items": {"type": "string"}}},
                            "required": ["text", "hashtags"], "additionalProperties": False,
                        } for k in PLATFORMS},
                        "required": list(PLATFORMS), "additionalProperties": False,
                    },
                },
                "required": ["clip_id", "titles", "description", "tags", "thumbnail_text", "platforms"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["clips"],
    "additionalProperties": False,
}

TAGS_TOTAL_MAX = 450  # YouTube limite l'ensemble des tags à 500 caractères


def shorten(text: str, limit: int) -> str:
    """Coupe proprement sur un mot si le texte dépasse la limite."""
    text = " ".join(text.split()).strip().strip('"«» ')
    if len(text) <= limit:
        return text
    head = text[:limit + 1]
    if " " not in head:
        return text[:limit]
    cut = head.rsplit(" ", 1)[0].rstrip(" ,;:-–—")
    return cut or text[:limit]


def clean_tags(tags: list[str], count: int = 10) -> list[str]:
    seen: list[str] = []
    total = 0
    for t in tags:
        t = " ".join(str(t).lower().replace("#", "").replace(",", " ").split())[:30]
        if t and t not in seen and total + len(t) <= TAGS_TOTAL_MAX:
            seen.append(t)
            total += len(t)
        if len(seen) >= count:
            break
    return seen


def clean_thumb_text(text: str, max_words: int = 4) -> str:
    words = str(text).replace("\n", " ").split()
    return " ".join(words[:max_words])


def parse_titles(text: str, clip_ids: set[int], max_chars: int) -> tuple[dict[int, dict], list[str]]:
    """Valide la réponse. Renvoie ({clip_id: champs}, avertissements)."""
    data = llm.extract_json(text)
    items = data.get("clips") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError("Réponse de Claude : champ 'clips' absent ou invalide")
    out: dict[int, dict] = {}
    warnings: list[str] = []
    for item in items:
        try:
            cid = int(item["clip_id"])
        except (KeyError, TypeError, ValueError):
            warnings.append("élément sans clip_id valide ignoré")
            continue
        if cid not in clip_ids:
            warnings.append(f"clip_id {cid} inconnu ignoré")
            continue
        titles = [shorten(str(t), max_chars) for t in (item.get("titles") or []) if str(t).strip()]
        if not titles:
            warnings.append(f"clip {cid} : aucun titre")
            continue
        if any(len(str(t)) > max_chars for t in item.get("titles") or []):
            warnings.append(f"clip {cid} : titre trop long raccourci")
        out[cid] = {
            "titles": titles[:3],
            "description": str(item.get("description", "")).strip(),
            "tags": clean_tags(item.get("tags") or []),
            "thumb_text": clean_thumb_text(item.get("thumbnail_text", "")),
            "platforms": clean_platforms(item.get("platforms")),
        }
    missing = clip_ids - out.keys()
    if missing:
        warnings.append(f"clips sans titres : {sorted(missing)}")
    return out, warnings


def youtube_id(url: str) -> str | None:
    m = re.search(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/)|youtu\.be/)([\w-]+)", url or "")
    return m.group(1) if m else None


def footer(cfg: Config, video_id: str, start: float, source_title: str) -> str:
    tpl = cfg.get("titles.description_footer",
                  "Extrait de « {source_title} » (à partir de {timecode}) : {url}")
    t = int(start)
    url = f"https://www.youtube.com/watch?v={video_id}&t={t}s"
    return tpl.format(url=url, timecode=fmt_ts(start), source_title=source_title, seconds=t)


def credit_line(credit: dict) -> str:
    """Mention obligatoire quand on clippe un autre créateur avec son autorisation."""
    line = f"Extrait d'une vidéo de {credit.get('name') or 'son créateur'}, publié avec son autorisation."
    if credit.get("channel_url"):
        line += f"\nSa chaîne : {credit['channel_url']}"
    return line


def make_titles(cfg: Config, db: DB, video_id: str, caller: llm.Caller | None = None) -> None:
    """Étape « titres » pour tous les clips retenus d'une vidéo qui n'en ont pas encore."""
    row = db.video(video_id)
    meta = json.loads(row["meta_json"] or "{}")
    source_title = meta.get("title") or row["title"] or ""
    clips = [c for c in db.clips(video_id, ["candidat", "valide"]) if not c["titles_json"]]
    if not clips:
        db.update_video(video_id, status="titree", error=None)
        return
    words = load_words(db, video_id)
    sentences = build_sentences(words)

    blocks = []
    for c in clips:
        text = " ".join(s.text for s in sentences if s.end > c["start"] and s.start < c["end"])
        blocks.append(f"<clip id=\"{c['id']}\" debut=\"{fmt_ts(c['start'])}\" "
                      f"duree=\"{(c['end'] - c['start']) / 60:.1f} min\">\n"
                      f"Sujet : {c['topic']}\n{text}\n</clip>")
    max_chars = int(cfg.get("titles.max_chars", 60))
    system, user_tpl = llm.load_prompt(cfg, "titles")
    system = llm.render(system, {"max_title_chars": max_chars})
    user = llm.render(user_tpl, {"title": source_title, "channel": meta.get("channel") or "",
                                 "clips": "\n\n".join(blocks), "max_title_chars": max_chars})
    text = llm.cached_call(cfg, db, video_id, "titres", "titres", system, user, TITLES_SCHEMA, caller)
    results, warnings = parse_titles(text, {c["id"] for c in clips}, max_chars)
    for w in warnings:
        log.warning("[%s] Titres : %s", video_id, w)

    for c in clips:
        r = results.get(c["id"])
        if not r:
            continue
        desc = r["description"]
        yt_id = youtube_id(row["url"])
        if yt_id:  # lien vers la source seulement pour une vidéo YouTube
            desc = (desc + "\n\n" + footer(cfg, yt_id, c["start"], source_title)).strip()
        if meta.get("credit"):
            desc = (desc + "\n\n" + credit_line(meta["credit"])).strip()
        db.update_clip(c["id"], titles=r["titles"], title=r["titles"][0], description=desc,
                       tags=r["tags"], thumb_text=r["thumb_text"],
                       platforms_json=json.dumps(r["platforms"], ensure_ascii=False) if r["platforms"] else None)
    if any(c["id"] not in results for c in clips):
        # Rejouable : le prochain run redemandera les titres manquants (nouveau prompt, donc nouvel appel).
        raise RuntimeError("titres manquants pour certains clips")
    db.update_video(video_id, status="titree", error=None)
    log.info("[%s] Titres générés pour %d clip(s)", video_id, len(clips))
