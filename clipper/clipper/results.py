"""Page « Résultats » : ce que les clips d'un compte ont produit.

Chiffres internes (clips créés, vidéos importées, minutes de clips, crédits, temps de montage
économisé) et, pour les clips publiés sur YouTube par Clipper (offre Pro ou administrateur),
vues, j'aime et commentaires relevés par l'API YouTube (1 unité par lot de 50 clips).
Les publications faites à la main sur TikTok ou Instagram ne remontent pas : ces plateformes
n'offrent pas de lecture des statistiques à Clipper.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable

from . import accounts, quota
from .config import Config
from .db import DB, now
from .log import get_logger
from .publish import _owner
from .youtube import YouTube

log = get_logger("resultats")

MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def owner_of(user) -> int | None:
    return None if user["is_admin"] else user["id"]


def _clips(db: DB, user_id: int | None) -> list:
    where, args = _owner(user_id)
    return db.conn.execute(
        "SELECT c.* FROM clips c JOIN videos v ON v.id = c.video_id LEFT JOIN users u ON u.id = v.user_id"
        f" WHERE c.status != 'hors_duree' AND {where} ORDER BY c.created_at", args).fetchall()


def months_back(at: datetime, n: int = 6) -> list[tuple[str, str]]:
    """[(« 2026-07 », « juil. »), …] des n derniers mois, du plus ancien au mois en cours."""
    y, m = at.year, at.month
    out = []
    for _ in range(n):
        out.append((f"{y:04d}-{m:02d}", MOIS[m - 1]))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out[::-1]


def summary(cfg: Config, db: DB, user, at: datetime | None = None) -> dict:
    at = at or datetime.now(timezone.utc)
    owner = owner_of(user)
    clips = _clips(db, owner)
    videos = db.user_videos(user["id"], admin=bool(user["is_admin"]))
    published = [c for c in clips if c["youtube_id"] and c["status"] == "programme"]
    per_clip = float(cfg.get("results.minutes_saved_per_clip", 15))
    seconds = sum(c["end"] - c["start"] for c in clips)
    counts = {k: 0 for k, _ in months_back(at)}
    for c in clips:
        key = (c["created_at"] or "")[:7]
        if key in counts:
            counts[key] += 1
    monthly = [{"key": k, "label": label, "n": counts[k]} for k, label in months_back(at)]
    top = sorted((c for c in published if c["views"] is not None), key=lambda c: c["views"], reverse=True)[:5]
    stamps = [c["stats_at"] for c in published if c["stats_at"]]
    return {
        "clips": len(clips), "videos": len(videos), "clip_minutes": seconds / 60,
        "hours_saved": len(clips) * per_clip / 60, "minutes_per_clip": int(per_clip),
        "credits_month": accounts.used_credits(cfg, db, user["id"]) if not user["is_admin"] else None,
        "published": len(published),
        "views": sum(c["views"] or 0 for c in published), "likes": sum(c["likes"] or 0 for c in published),
        "comments": sum(c["comments"] or 0 for c in published),
        "top": [{"id": c["id"], "video_id": c["video_id"], "title": c["title"] or c["topic"],
                 "youtube_id": c["youtube_id"], "views": c["views"] or 0, "likes": c["likes"] or 0,
                 "comments": c["comments"] or 0} for c in top],
        "top_max": max([c["views"] or 0 for c in top] + [1]),
        "monthly": monthly, "monthly_max": max([m["n"] for m in monthly] + [1]),
        "stats_at": max(stamps) if stamps else None,
    }


def stale(db: DB, user_id: int | None, hours: float = 1.0) -> bool:
    """Un clip publié n'a pas été relevé depuis `hours` heures ?"""
    where, args = _owner(user_id)
    limit = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
    return bool(db.conn.execute(
        "SELECT 1 FROM clips c JOIN videos v ON v.id = c.video_id LEFT JOIN users u ON u.id = v.user_id"
        f" WHERE c.status='programme' AND c.youtube_id IS NOT NULL AND (c.stats_at IS NULL OR c.stats_at < ?)"
        f" AND {where} LIMIT 1", (limit, *args)).fetchone())


def refresh(cfg: Config, db: DB, user_id: int | None = None,
            yt_factory: Callable[..., YouTube] = YouTube) -> int:
    """Relève vues, j'aime et commentaires des clips publiés d'un compte. Renvoie le nombre mis à jour."""
    where, args = _owner(user_id)
    rows = db.conn.execute(
        "SELECT c.id, c.youtube_id FROM clips c JOIN videos v ON v.id = c.video_id LEFT JOIN users u ON u.id = v.user_id"
        f" WHERE c.status='programme' AND c.youtube_id IS NOT NULL AND {where}", args).fetchall()
    if not rows:
        return 0
    batches = (len(rows) + 49) // 50
    if not quota.can_spend(cfg, db, batches * quota.cost(cfg, "list")):
        return 0
    for _ in range(batches):
        quota.spend(cfg, db, "list")
    yt = yt_factory(cfg) if user_id is None else yt_factory(cfg, user_id=user_id)
    stats = yt.video_stats([r["youtube_id"] for r in rows])
    stamp = now()
    for r in rows:
        st = stats.get(r["youtube_id"])
        if st:
            db.update_clip(r["id"], views=st["views"], likes=st["likes"], comments=st["comments"], stats_at=stamp)
        else:
            db.update_clip(r["id"], stats_at=stamp)  # encore privée ou supprimée : on réessaiera plus tard
    log.info("Résultats relevés pour %d clip(s)%s", len(rows), "" if user_id is None else f" (client {user_id})")
    return len(rows)
