"""Quota de l'API YouTube Data v3 : 10 000 unités par jour, remises à zéro à minuit (heure du Pacifique).

Clipper tient son propre registre des unités consommées (table quota_usage). Si YouTube
répond « quota dépassé » malgré tout, le reste de la journée est marqué comme consommé.
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .config import Config
from .db import DB

PACIFIC = ZoneInfo("America/Los_Angeles")


def quota_day(at: datetime | None = None) -> str:
    """Jour de quota courant (date à Los Angeles)."""
    at = at or datetime.now(timezone.utc)
    return at.astimezone(PACIFIC).date().isoformat()


def daily_limit(cfg: Config) -> int:
    return int(cfg.get("publish.daily_quota", 10000))


def remaining(cfg: Config, db: DB, at: datetime | None = None) -> int:
    return max(0, daily_limit(cfg) - db.quota_used(quota_day(at)))


def cost(cfg: Config, op: str) -> int:
    defaults = {"upload": 1600, "thumbnail": 50, "playlist": 50, "list": 1}
    return int(cfg.get(f"publish.{op}_cost", defaults[op]))


def cost_per_clip(cfg: Config) -> int:
    """Unités pour publier un clip complet : upload + miniature + ajout à la playlist."""
    total = cost(cfg, "upload") + cost(cfg, "thumbnail")
    if cfg.get("publish.playlist_id"):
        total += cost(cfg, "playlist")
    return total


def uploads_left(cfg: Config, db: DB, at: datetime | None = None) -> int:
    return remaining(cfg, db, at) // cost_per_clip(cfg)


def can_spend(cfg: Config, db: DB, units: int, at: datetime | None = None) -> bool:
    return remaining(cfg, db, at) >= units


def spend(cfg: Config, db: DB, op: str, clip_id: int | None = None, at: datetime | None = None) -> None:
    db.add_quota(quota_day(at), cost(cfg, op), op, clip_id)


def exhaust(cfg: Config, db: DB, at: datetime | None = None) -> None:
    """YouTube dit que le quota est épuisé : on aligne le registre (plus rien aujourd'hui)."""
    left = remaining(cfg, db, at)
    if left > 0:
        db.add_quota(quota_day(at), left, "epuise_selon_youtube")


def summary(cfg: Config, db: DB, at: datetime | None = None) -> str:
    left = remaining(cfg, db, at)
    return (f"Quota YouTube : {left} / {daily_limit(cfg)} unités restantes aujourd'hui "
            f"→ {left // cost_per_clip(cfg)} upload(s) possible(s) (remise à zéro à 9 h, heure de Paris)")
