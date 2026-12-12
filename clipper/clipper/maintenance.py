"""Travaux automatiques (mode serveur) et ménage du disque.

Toutes les heures : traitement des vidéos en attente, envoi de la file de publication
(si la chaîne est connectée et l'envoi automatique activé), relevé des statistiques,
puis suppression des fichiers devenus inutiles.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from . import cut, pipeline, publish, stats
from .config import Config, ConfigError
from .db import DB
from .log import get_logger
from .youtube import token_path

log = get_logger("maintenance")


def source_needed(db: DB, video_id: str) -> bool:
    """La vidéo source sert encore tant qu'un clip est à décider ou attend une re-découpe."""
    for c in db.clips(video_id, ["candidat", "valide"]):
        if c["status"] == "candidat" or c["cut_sig"] != cut.clip_signature(c):
            return True
    return False


def cleanup(cfg: Config, db: DB) -> int:
    """Supprime sources revues et clips déjà envoyés. Renvoie le nombre d'octets libérés."""
    freed = 0
    if cfg.get("storage.delete_source_when_reviewed", True):
        for v in db.videos(["en_revue"]):
            path = Path(v["file_path"]) if v["file_path"] else None
            if path and path.exists() and not source_needed(db, v["id"]):
                freed += path.stat().st_size
                path.unlink()
                log.info("[%s] Vidéo source supprimée (tous les clips sont décidés)", v["id"])
    if cfg.get("storage.delete_clip_after_upload", False):  # par défaut on garde les clips (lecture + téléchargement)
        for c in publish.clips_of(db, ["programme"]):  # les clients gardent leurs clips à télécharger
            path = Path(c["clip_path"]) if c["clip_path"] else None
            if path and path.exists() and c["thumb_done"] and (
                    not cfg.get("publish.playlist_id") or c["playlist_done"]):
                freed += path.stat().st_size
                path.unlink()
    return freed


def disk_usage(cfg: Config) -> tuple[int, int]:
    """(octets libres, octets utilisés par data/)."""
    free = shutil.disk_usage(cfg.data_dir).free
    used = sum(p.stat().st_size for p in cfg.data_dir.rglob("*") if p.is_file())
    return free, used


def youtube_connected(cfg: Config) -> bool:
    return token_path(cfg).exists()


def _alert(cfg: Config, db: DB, key: str, title: str, body: str, url: str) -> None:
    try:
        from . import automation

        automation.admin_alert(cfg, db, key, title, body[:180], url)
    except Exception as exc:  # noqa: BLE001
        log.warning("Alerte non envoyée : %s", exc)


def pro_channels(cfg: Config, db: DB) -> None:
    """Offre Pro : nouvelles vidéos des chaînes connectées, puis envoi des clips que le client a publiés."""
    from . import accounts, notify, watch, websub
    from .web.auth import secret_key

    for user in db.users():
        if user["is_admin"] or not accounts.has_youtube(cfg, user) or not token_path(cfg, user["id"]).exists():
            continue
        if websub.needs_renewal(user):  # alertes YouTube en temps réel (abonnement de 10 jours)
            websub.subscribe(cfg, db, user, secret_key(cfg.data_dir), notify.site_url())
        try:
            if watch.check_user(cfg, db, user):
                pipeline.run(cfg, db)
        except Exception as exc:  # noqa: BLE001
            log.error("Chaîne du client %s : %s", user["id"], exc)
        try:
            from . import results

            if results.stale(db, user["id"], hours=3):
                results.refresh(cfg, db, user["id"])  # vues de ses clips (page Résultats)
        except Exception as exc:  # noqa: BLE001
            log.error("Résultats du client %s : %s", user["id"], exc)
        if publish.queue(db, user["id"]):
            try:
                publish.publish(cfg, db, user_id=user["id"])
            except Exception as exc:  # noqa: BLE001
                log.error("Publication du client %s : %s", user["id"], exc)


def check_cookies(cfg: Config, db: DB, every_hours: float = 24) -> bool | None:
    """Une fois par jour, vérifie que YouTube accepte encore les cookies (sinon : alerte + liens fermés)."""
    from datetime import datetime, timedelta, timezone

    from . import cookies

    if not cfg.server_mode or not cookies.path(cfg).exists():
        return None
    tested = cookies.status(cfg).get("tested_at")
    if tested and datetime.fromisoformat(tested) > datetime.now(timezone.utc) - timedelta(hours=every_hours):
        return None
    from .selftest import TEST_URL, _try

    res = _try(cfg, TEST_URL, "default", download=False, use_proxy=False)
    if res.startswith("OK"):
        cookies.mark(cfg, True)
        return True
    if cookies.looks_rejected(res):
        from .ingest import _cookies_rejected

        _cookies_rejected(cfg, RuntimeError(res))
        return False
    cookies.mark(cfg, None, "Test non concluant : " + res[:120])  # pas forcément la faute des cookies
    return None


def tick(cfg: Config, db: DB) -> None:
    """Un passage complet. Chaque partie est isolée : l'échec de l'une n'empêche pas les autres."""
    try:
        from . import billing

        billing.sync_all(db)  # résiliations, impayés et renouvellements des abonnements clients
    except Exception as exc:  # noqa: BLE001
        log.error("Synchronisation des abonnements : %s", exc)
    try:
        pipeline.run(cfg, db)
    except ConfigError as exc:
        log.warning("Traitement en pause : %s", exc)
        _alert(cfg, db, "pause", "⚠️ Clipper est en pause", f"Les clips ne sont plus créés : {exc}", "/settings")
    if youtube_connected(cfg):
        try:
            from . import watch

            if watch.check(cfg, db):
                pipeline.run(cfg, db)  # traite tout de suite ce qui peut l'être (avec un proxy)
        except Exception as exc:  # noqa: BLE001
            log.error("Surveillance de la chaîne : %s", exc)
        if cfg.get("publish.auto_admin", False):  # désactivé par défaut : rien ne part sur YouTube sans le demander
            try:
                publish.publish(cfg, db)
            except Exception as exc:  # noqa: BLE001
                log.error("Publication automatique : %s", exc)
        try:
            from . import results

            if results.stale(db, None, hours=3):
                results.refresh(cfg, db)
        except Exception as exc:  # noqa: BLE001
            log.error("Résultats : %s", exc)
        try:
            stats.update(cfg, db)
            stats.export_csv(db, cfg.data_dir / "stats.csv")
        except Exception as exc:  # noqa: BLE001
            log.error("Relevé des statistiques : %s", exc)
    pro_channels(cfg, db)
    try:
        from . import growth

        growth.accrue_commissions(cfg, db)  # commissions du mois des ambassadeurs
    except Exception as exc:  # noqa: BLE001
        log.error("Commissions des ambassadeurs : %s", exc)
    try:
        from . import contest

        if contest.reader_ready(cfg):
            contest.close_due(cfg, db)  # le lundi : classement de la semaine passée figé
            if contest.stale(db, hours=3):
                contest.refresh(cfg, db)  # vues du classement en direct
    except Exception as exc:  # noqa: BLE001
        log.error("Concours de la semaine : %s", exc)
    try:
        check_cookies(cfg, db)
    except Exception as exc:  # noqa: BLE001
        log.error("Vérification des cookies YouTube : %s", exc)
    try:
        from . import automation

        automation.daily_summary(cfg, db)
    except Exception as exc:  # noqa: BLE001
        log.error("Résumé du jour : %s", exc)
    freed = cleanup(cfg, db)
    if freed:
        log.info("Ménage : %.1f Go libérés", freed / 1e9)
