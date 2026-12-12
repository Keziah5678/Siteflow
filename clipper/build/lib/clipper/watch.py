"""Surveillance d'une chaîne YouTube : chaque nouvelle vidéo publiée est ajoutée toute seule.

Le serveur ne peut pas télécharger depuis YouTube (adresse bloquée) : sans proxy ni cookies,
la vidéo détectée attend son fichier (statut « attente_fichier ») et l'accueil propose de
l'envoyer en un geste. Avec un proxy, elle part directement dans le pipeline.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Callable

from . import quota
from .config import Config
from .db import DB
from .log import get_logger
from .youtube import YouTube

log = get_logger("veille")

WAITING = "attente_fichier"


def links_ok(cfg: Config) -> bool:
    """Le serveur peut-il télécharger un lien YouTube ? (en local : oui ; en ligne : proxy ou cookies)"""
    from . import cookies

    return (not cfg.server_mode or bool(cfg.get("ingest.proxy") or os.environ.get("CLIPPER_PROXY"))
            or cookies.usable(cfg))


def check(cfg: Config, db: DB, yt_factory: Callable[[Config], YouTube] = YouTube) -> int:
    """Ajoute les vidéos publiées depuis l'activation de la surveillance. Renvoie le nombre ajouté."""
    ref = (cfg.get("watch.channel") or "").strip()
    since = cfg.get("watch.since")
    if not ref or not since:
        return 0
    units = 2 * quota.cost(cfg, "list")
    if not quota.can_spend(cfg, db, units):
        log.info("Surveillance de la chaîne reportée : quota YouTube du jour épuisé")
        return 0
    quota.spend(cfg, db, "list")
    quota.spend(cfg, db, "list")
    videos = yt_factory(cfg).channel_uploads(ref)
    added = 0
    for v in videos:
        if not v.get("published_at") or v["published_at"] < since:
            continue  # publiée avant l'activation : on ne retraite pas tout l'historique
        url = f"https://www.youtube.com/watch?v={v['id']}"
        if db.add_video(v["id"], url, "veille:" + ref, v["title"], None):
            added += 1
            if not links_ok(cfg):
                db.update_video(v["id"], status=WAITING)
            log.info("Nouvelle vidéo détectée sur la chaîne : %s", v["title"])
    return added


def check_user(cfg: Config, db: DB, user, yt_factory: Callable[..., YouTube] = YouTube) -> int:
    """Offre Pro : les nouvelles vidéos de la chaîne connectée du client deviennent des clips verticaux.

    On ignore ce qui précède la connexion (`yt_since`) et les clips que Clipper a lui-même publiés
    sur sa chaîne (sinon on clipperait ses propres clips). Renvoie le nombre de vidéos ajoutées.
    """
    since = user["yt_since"]
    if not since:
        return 0
    units = 2 * quota.cost(cfg, "list")
    if not quota.can_spend(cfg, db, units):
        return 0
    quota.spend(cfg, db, "list")
    quota.spend(cfg, db, "list")
    videos = yt_factory(cfg, user_id=user["id"]).recent_uploads()
    added = 0
    for v in videos:
        status = add_channel_video(cfg, db, user, v)
        if status == "full":
            break
        if status:
            added += 1
    return added


def add_channel_video(cfg: Config, db: DB, user, v: dict) -> str | None:
    """Ajoute une vidéo de la chaîne d'un client Pro. Renvoie l'id ajouté, « full » si le forfait
    est épuisé, ou None si la vidéo est ignorée (déjà connue, antérieure à la connexion, clip Clipper)."""
    from . import accounts

    since = user["yt_since"]
    if not since or not v.get("published_at") or v["published_at"] < since:
        return None  # publiée avant la connexion : on ne retraite pas tout l'historique
    if db.conn.execute("SELECT 1 FROM clips WHERE youtube_id=?", (v["id"],)).fetchone():
        return None  # un clip que Clipper a lui-même publié sur la chaîne
    vid = accounts.video_prefix(user) + v["id"]
    if db.video(vid):
        return None
    try:
        accounts.check_room(cfg, db, user, 0)
    except (PermissionError, ValueError) as exc:
        log.info("Client %s : nouvelle vidéo « %s » non traitée (%s)", user["id"], v.get("title"), exc)
        return "full"
    url = f"https://www.youtube.com/watch?v={v['id']}"
    if not db.add_video(vid, url, "veille:pro", v.get("title") or "", None, user_id=user["id"], fmt="vertical"):
        return None
    log.info("Client %s : nouvelle vidéo sur sa chaîne : %s", user["id"], v.get("title"))
    if not links_ok(cfg):
        db.update_video(vid, status=WAITING)
        try:
            from . import notify

            notify.video_waiting(cfg, db, vid)
        except Exception as exc:  # noqa: BLE001
            log.warning("Notification non envoyée : %s", exc)
    return vid


def since_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
