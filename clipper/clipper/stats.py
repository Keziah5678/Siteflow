"""Suivi : vues et durée moyenne de visionnage à 2 et 7 jours, stockées avec titre et note ; export CSV.

Les vues viennent de YouTube Analytics sur la fenêtre [jour de publication, +N jours[ ;
tant qu'Analytics n'a pas encore les données (délai de 2-3 jours), on enregistre les vues
temps réel et on complète au passage suivant.
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import quota
from .config import Config
from .db import DB
from .log import get_logger
from .youtube import QuotaExceeded, YouTube

log = get_logger("suivi")

CSV_COLUMNS = ["clip_id", "video_source", "youtube_id", "titre", "note", "sujet", "publie_le",
               "jours", "vues", "duree_moyenne_s", "pourcentage_moyen", "releve_le"]


def due_snapshots(cfg: Config, db: DB, at: datetime) -> list[tuple]:
    """(clip, N) dont le relevé à N jours est dû et pas encore complet."""
    out = []
    days = [int(d) for d in cfg.get("stats.days", [2, 7])]
    from .publish import clips_of

    for clip in clips_of(db, ["programme"]):  # statistiques de la chaîne de l'administrateur seulement
        if not clip["publish_at"] or not clip["youtube_id"]:
            continue
        published = datetime.fromisoformat(clip["publish_at"])
        for n in days:
            if at < published + timedelta(days=n):
                continue
            existing = db.stat(clip["id"], n)
            if existing is None or existing["avg_view_s"] is None:
                out.append((clip, n))
    return out


def update(cfg: Config, db: DB, yt_factory: Callable[[Config], YouTube] = YouTube,
           at: datetime | None = None) -> int:
    """Relève les statistiques dues. Renvoie le nombre de relevés enregistrés."""
    at = at or datetime.now(timezone.utc)
    due = due_snapshots(cfg, db, at)
    if not due:
        log.info("Aucun relevé de statistiques dû pour l'instant")
        return 0
    yt = yt_factory(cfg)
    saved = 0
    live: dict[str, int] = {}
    try:
        for clip, n in due:
            published = datetime.fromisoformat(clip["publish_at"]).astimezone(quota.PACIFIC).date()
            start, end = published.isoformat(), (published + timedelta(days=n - 1)).isoformat()
            report = yt.analytics_report(clip["youtube_id"], start, end)
            if report:
                db.save_stat(clip["id"], n, report["views"], report["avg_view_s"], report["avg_view_pct"],
                             clip["title"], clip["score"])
            else:
                if not live:
                    quota.spend(cfg, db, "list", at=at)
                    live = yt.views([c["youtube_id"] for c, _ in due])
                db.save_stat(clip["id"], n, live.get(clip["youtube_id"]), None, None,
                             clip["title"], clip["score"])
            saved += 1
            log.info("Clip %d à J+%d : %s", clip["id"], n,
                     f"{report['views']} vues, {report['avg_view_s']:.0f} s en moyenne" if report
                     else "vues temps réel enregistrées, durée moyenne pas encore disponible")
    except QuotaExceeded:
        quota.exhaust(cfg, db, at)
        log.warning("Quota YouTube atteint : relevés restants au prochain passage")
    return saved


def export_csv(db: DB, path: Path) -> Path:
    tmp = path.with_suffix(".tmp")
    # Point-virgule et BOM UTF-8 : s'ouvre directement dans Excel en français.
    with tmp.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh, delimiter=";")
        writer.writerow(CSV_COLUMNS)
        for r in db.all_stats():
            writer.writerow([r["clip_id"], r["video_id"], r["youtube_id"], r["title"], r["score"], r["topic"],
                             r["publish_at"], r["day_n"], r["views"],
                             "" if r["avg_view_s"] is None else round(r["avg_view_s"], 1),
                             "" if r["avg_view_pct"] is None else round(r["avg_view_pct"], 1),
                             r["fetched_at"]])
    tmp.replace(path)
    return path
