"""Travaux automatiques (mode serveur) et ménage du disque.

Toutes les heures : traitement des vidéos en attente, envoi de la file de publication
(si la chaîne est connectée et l'envoi automatique activé), relevé des statistiques,
puis suppression des fichiers devenus inutiles.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from . import cut, ingest, pipeline, publish, stats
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


def _age_h(path: Path) -> float:
    return (time.time() - path.stat().st_mtime) / 3600


def _drop_source(db: DB, v, path: Path, why: str) -> int:
    size = path.stat().st_size
    path.unlink()
    if v["status"] not in ("en_revue",):  # vidéo pas terminée : « Réessayer » la retéléchargera
        db.update_video(v["id"], status="ajoutee", file_path=None)
    log.info("[%s] Vidéo source supprimée (%s, %.1f Go)", v["id"], why, size / 1e9)
    return size


def _is_partial(p: Path) -> bool:
    return p.suffix in (".part", ".ytdl", ".temp") or ".part-" in p.name or ".temp" in p.suffixes or any(
        ingest.is_fragment(x) for x in p.suffixes)


def _drop_partials(cfg: Config, min_age_h: float) -> int:
    freed = 0
    for p in cfg.subdir("videos").iterdir():
        if p.is_file() and _is_partial(p) and _age_h(p) >= min_age_h:
            freed += p.stat().st_size
            p.unlink()
    return freed


def breakdown(cfg: Config) -> dict[str, float]:
    """Place occupée par dossier de data/ (Go), pour le journal et le diagnostic."""
    out: dict[str, float] = {}
    for p in cfg.data_dir.rglob("*"):
        if p.is_file():
            top = p.relative_to(cfg.data_dir).parts[0]
            out[top] = out.get(top, 0) + p.stat().st_size / 1e9
    return {k: round(v, 2) for k, v in sorted(out.items(), key=lambda kv: -kv[1])}


def cleanup(cfg: Config, db: DB) -> int:
    """Ménage du disque (volume Railway limité). Renvoie le nombre d'octets libérés :
    - téléchargements interrompus (`.part`, `.ytdl`, fragments) de plus de 2 h ;
    - anciennes versions 9:16 `_tiktok.mp4` (remplacées par `_9x16.mp4`) et versions 9:16 de plus de
      `storage.vertical_keep_days` jours (refaites au prochain téléchargement) ;
    - source d'une vidéo terminée dès que tous ses clips sont décidés, et dans tous les cas après
      `storage.source_keep_hours` h (les clients ne « décident » jamais leurs clips : sans ça le disque
      se remplissait) ; ensuite le texte et les bornes d'un clip ne peuvent plus être modifiés ;
    - source d'une vidéo en erreur après `storage.failed_keep_hours` h.
    Les clips eux-mêmes sont gardés (lecture et téléchargement)."""
    freed = 0
    freed += _drop_partials(cfg, 2)
    keep_days = float(cfg.get("storage.vertical_keep_days", 7))
    for p in cfg.subdir("clips").glob("*.mp4"):
        if p.name.endswith("_tiktok.mp4") or (p.name.endswith("_9x16.mp4") and _age_h(p) > keep_days * 24):
            freed += p.stat().st_size
            p.unlink()
    keep_h = float(cfg.get("storage.source_keep_hours", 48))
    failed_h = float(cfg.get("storage.failed_keep_hours", 24))
    for v in db.videos():
        path = Path(v["file_path"]) if v["file_path"] else None
        if not path or not path.exists() or v["status"] == "enregistrement":
            continue
        if v["status"] == "en_revue" and _age_h(path) > keep_h:
            freed += _drop_source(db, v, path, f"gardée {keep_h:g} h")
        elif v["status"] != "en_revue" and v["error"] and _age_h(path) > failed_h:
            freed += _drop_source(db, v, path, "vidéo en erreur")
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


def ensure_space(cfg: Config, db: DB, keep_id: str | None = None, strict: bool = True,
                 need_gb: float | None = None) -> None:
    """Avant un téléchargement : il faut `storage.min_free_gb` Go libres. Sinon ménage normal, puis
    sources des vidéos terminées des plus anciennes aux plus récentes. Lève OSError si ça ne suffit pas."""
    need = float(need_gb if need_gb is not None else cfg.get("storage.min_free_gb", 3)) * 1e9
    free = lambda: shutil.disk_usage(cfg.data_dir).free  # noqa: E731
    if free() >= need:
        return
    # Restes de téléchargements interrompus : pas modifiés depuis 15 min (ceux en cours, chez un autre ouvrier, le sont).
    freed = cleanup(cfg, db) + _drop_partials(cfg, 0.25)
    done = [v for v in db.videos(["en_revue"]) if v["id"] != keep_id and v["file_path"] and Path(v["file_path"]).exists()]
    done.sort(key=lambda v: Path(v["file_path"]).stat().st_mtime)
    for v in done:
        if free() >= need:
            break
        freed += _drop_source(db, v, Path(v["file_path"]), "place manquante pour une nouvelle vidéo")
    if freed:
        log.warning("Disque presque plein : %.1f Go libérés", freed / 1e9)
    if free() < need / 3 and strict:
        _alert(cfg, db, "disque_plein", "💾 Disque du serveur plein",
               "Plus assez de place pour télécharger une vidéo : agrandissez le volume Railway.", "/settings")
        raise OSError("Le serveur manque de place pour cette vidéo")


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


def backup_db(cfg: Config, db: DB, keep: int | None = None) -> Path | None:
    """Copie de la base (comptes, abonnements, commissions, IBAN chiffrés) une fois par jour, dans
    data/backups, gardée `storage.db_backups` jours (7). Copie cohérente par l'API de sauvegarde SQLite,
    même pendant que le site tourne. Protège d'une base abîmée ou d'une mauvaise manipulation."""
    import sqlite3
    from datetime import datetime, timezone

    keep = int(keep if keep is not None else cfg.get("storage.db_backups", 7))
    folder = cfg.subdir("backups")
    target = folder / f"clipper-{datetime.now(timezone.utc):%Y-%m-%d}.db"
    if target.exists() or keep <= 0:
        return None
    tmp = target.with_suffix(".tmp")
    src = sqlite3.connect(str(cfg.db_path), timeout=30)
    try:
        dst = sqlite3.connect(str(tmp))
        with dst:
            src.backup(dst)
        dst.close()
    finally:
        src.close()
    tmp.replace(target)
    for old in sorted(folder.glob("clipper-*.db"))[:-keep]:
        old.unlink()
    log.info("Base sauvegardée : %s (%.1f Mo)", target.name, target.stat().st_size / 1e6)
    return target


def stripe_key_alert(cfg: Config, db: DB) -> None:
    """Clé Stripe refusée : l'administrateur est prévenu (au plus toutes les 12 h)."""
    _alert(cfg, db, "stripe_cle", "💳 Paiements en panne",
           "Stripe refuse la clé enregistrée : plus personne ne peut s'abonner. Réglages → Paiements : "
           "collez la clé secrète (sk_live_…) de votre compte Stripe.", "/settings")


def activations(cfg: Config, db: DB) -> None:
    """Rattrapage des nouveaux abonnés (14/12/2026) : paiement fait sans revenir sur Clipper, ou
    parrainage pas encore traité. Sinon le filleul d'un ambassadeur n'avait pas son 2ᵉ mois offert."""
    from . import accounts, automation, billing, growth

    try:
        for uid in billing.recover_checkouts(db):
            log.info("Abonnement rattrapé pour le compte %s (pas de retour après le paiement)", uid)
            user = db.user(uid)
            if accounts.is_active(user):
                automation.new_subscriber(cfg, db, user)
    except Exception as exc:  # noqa: BLE001
        log.error("Rattrapage des paiements : %s", exc)
    rows = db.conn.execute("SELECT id FROM users WHERE referred_by IS NOT NULL AND COALESCE(referral_rewarded, 0)=0"
                           " AND stripe_sub IS NOT NULL").fetchall()
    for r in rows:
        user = db.user(r["id"])
        if accounts.is_active(user) and user["billing"] != accounts.GIFT:
            try:
                growth.on_activated(cfg, db, user)
            except Exception as exc:  # noqa: BLE001
                log.error("Parrainage du compte %s : %s", r["id"], exc)


def tick(cfg: Config, db: DB) -> None:
    """Un passage complet. Chaque partie est isolée : l'échec de l'une n'empêche pas les autres."""
    try:
        from . import billing

        billing.sync_all(db)  # résiliations, impayés et renouvellements des abonnements clients
    except Exception as exc:  # noqa: BLE001
        log.error("Synchronisation des abonnements : %s", exc)
    try:
        from . import billing

        if billing.enabled():
            billing.stripe_request("GET", "/balance")  # la clé marche-t-elle encore ?
    except billing.StripeKeyError:
        stripe_key_alert(cfg, db)
    except Exception:  # noqa: BLE001
        pass
    activations(cfg, db)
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
        backup_db(cfg, db)
    except Exception as exc:  # noqa: BLE001
        log.error("Sauvegarde de la base : %s", exc)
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
    try:  # garde toujours de la place libre d'avance (un disque plein fait planter tout le site)
        # Passage horaire : simple marge de sécurité (avant, il visait 3 Go et effaçait chaque heure la
        # source d'une vidéo toute fraîche : clips impossibles à modifier).
        ensure_space(cfg, db, strict=False, need_gb=float(cfg.get("storage.tick_min_free_gb", 1.5)))
        if shutil.disk_usage(cfg.data_dir).free < 1e9:
            _alert(cfg, db, "disque_plein", "💾 Disque du serveur presque plein",
                   "Moins d'1 Go libre : agrandissez le volume Railway.", "/settings")
    except Exception as exc:  # noqa: BLE001
        log.error("Place disque : %s", exc)
