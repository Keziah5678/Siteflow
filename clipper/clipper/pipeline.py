"""Orchestration de `clipper run` : chaque vidéo avance d'étape en étape.

- Idempotent : une étape déjà faite est sautée (statut en base + caches sur disque).
- Reprise après crash : on repart du dernier statut enregistré.
- Isolation : l'échec d'une vidéo est noté sur elle, puis on passe à la suivante.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from typing import Callable

from . import bounds, cut, ingest, selection, thumbs, titles, transcript
from .config import Config, ConfigError
from .db import DB, VIDEO_STEPS
from .log import get_logger

log = get_logger("pipeline")

# Étape à lancer selon le statut courant de la vidéo.
STEPS: dict[str, tuple[str, Callable[[Config, DB, str], object]]] = {
    # Les lambdas résolvent la fonction à l'appel (remplaçable dans les tests).
    "ajoutee": ("téléchargement", lambda c, d, v: ingest.download(c, d, v)),
    "telechargee": ("transcription", lambda c, d, v: transcript.transcribe(c, d, v)),
    "transcrite": ("sélection", lambda c, d, v: selection.select(c, d, v)),
    "selectionnee": ("bornes", lambda c, d, v: bounds.apply_bounds(c, d, v)),
    "bornee": ("titres", lambda c, d, v: titles.make_titles(c, d, v)),
    "titree": ("découpe", lambda c, d, v: cut.cut_video(c, d, v)),
    "decoupee": ("miniatures", lambda c, d, v: thumbs.thumbs_video(c, d, v)),
}
FINAL_STATUS = VIDEO_STEPS[-1]


# Étapes qui lisent le fichier vidéo.
NEEDS_SOURCE = ("telechargee", "transcrite", "titree", "decoupee")


def _source_lost(row) -> bool:
    path = row["file_path"]
    if not path:
        return False
    from .maintenance import _is_partial

    p = Path(path)
    return not p.exists() or _is_partial(p)


def can_refetch(row) -> bool:
    """La source peut-elle être retéléchargée ? Non pour un fichier envoyé depuis le téléphone."""
    return str(row["url"] or "").startswith("http")


def refetch_source(cfg: Config, db: DB, video_id: str) -> Path:
    """Retélécharge la vidéo d'origine (effacée par le ménage du disque ou inachevée) sans toucher à son
    avancement : le statut est remis tel quel. Lève une exception si c'est impossible."""
    row = db.video(video_id)
    if not can_refetch(row):
        raise RuntimeError("fichier envoyé depuis l'appareil : à réimporter")
    log.info("[%s] Vidéo source introuvable (%s) : nouveau téléchargement", video_id, row["file_path"])
    db.update_video(video_id, file_path=None)
    try:
        path = ingest.download(cfg, db, video_id)
    finally:
        db.update_video(video_id, status=row["status"])
    return path


def is_cancelled(row) -> bool:
    return bool(row is not None and "cancelled" in row.keys() and row["cancelled"])


def _record_time(db: DB, video_id: str, label: str, seconds: float) -> None:
    """Ajoute le temps d'une étape au journal de la vidéo (`videos.timings`, affiché à l'administrateur)."""
    row = db.video(video_id)
    try:
        timings = json.loads(row["timings"] or "{}") if "timings" in row.keys() else {}
    except ValueError:
        timings = {}
    timings[label] = round(timings.get(label, 0) + seconds, 1)
    db.update_video(video_id, timings=json.dumps(timings, ensure_ascii=False))


def process_video(cfg: Config, db: DB, video_id: str) -> bool:
    """Fait avancer une vidéo jusqu'au bout. Renvoie True si elle est arrivée au statut final."""
    advanced = False
    refetched = False
    while True:
        row = db.video(video_id)
        if is_cancelled(row):
            # « Annuler » : l'étape en cours se termine (rien n'est perdu), on s'arrête avant la suivante.
            log.info("[%s] Traitement annulé par l'utilisateur (statut %s)", video_id, row["status"])
            return False
        if not refetched and row["status"] in NEEDS_SOURCE and _source_lost(row):
            # Source effacée (ménage) ou fichier de téléchargement inachevé (.temp.mkv, 13/12/2026) :
            # sans ça, la découpe échouait à chaque passage. On retélécharge ; le reste est en cache.
            refetched = True
            # Seul le fichier est refait : le statut est remis tel quel (refaire la sélection créait des
            # doublons de clips, 13/12/2026).
            try:
                refetch_source(cfg, db, video_id)
            except Exception as exc:  # noqa: BLE001
                db.update_video(video_id, status="ajoutee")  # « Réessayer » repartira du téléchargement
                db.set_error(video_id, f"téléchargement : {exc}")
                log.error("[%s] Échec du nouveau téléchargement : %s", video_id, exc)
                return False
            continue
        if row["status"] not in STEPS:
            if advanced and row["status"] == FINAL_STATUS:
                _notify_ready(cfg, db, video_id)
            return row["status"] == FINAL_STATUS
        label, step = STEPS[row["status"]]
        vcfg = cfg.for_format(row["format"] if "format" in row.keys() else None)
        began = time.monotonic()
        try:
            step(vcfg, db, video_id)
        except ingest.MediaError as exc:
            # Fichier inutilisable (pas de son…) : message clair pour le client, et pas de nouvel essai.
            db.set_error(video_id, f"import : {exc}")
            db.update_video(video_id, note=str(exc), attempts=int(cfg.get("run.max_attempts", 3)))
            log.error("[%s] Vidéo refusée au contrôle d'import : %s", video_id, exc)
            return False
        except ConfigError as exc:
            # Erreur de configuration (clé manquante ou épuisée) : inutile de continuer avec les autres
            # vidéos. La vidéo est marquée « en pause » (le client voit un message rassurant) et
            # l'administrateur est prévenu ; elle repartira toute seule au prochain passage.
            db.update_video(video_id, paused=str(exc)[:300])
            try:
                from . import automation

                automation.admin_alert(cfg, db, "pause", "⚠️ Clipper est en pause",
                                       f"Les clips ne sont plus créés : {exc}", "/settings")
            except Exception:  # noqa: BLE001
                pass
            raise
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001 — on isole toute erreur sur la vidéo
            db.set_error(video_id, f"{label} : {exc}")
            log.error("[%s] Échec de l'étape %s : %s", video_id, label, exc)
            log.debug("Détail de l'erreur", exc_info=True)
            return False
        if db.video(video_id)["status"] == row["status"]:
            # Garde-fou : une étape doit faire avancer le statut.
            db.set_error(video_id, f"{label} : statut inchangé")
            return False
        db.update_video(video_id, attempts=0, error=None, paused=None)  # étape réussie : compteur remis à zéro
        _record_time(db, video_id, label, time.monotonic() - began)
        advanced = True


def _notify_ready(cfg: Config, db: DB, video_id: str) -> None:
    """Vidéo prête : publication automatique (Pro), notification, alerte crédits (jamais bloquant)."""
    try:
        from . import automation

        automation.on_video_ready(cfg, db, video_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("[%s] Notification non envoyée : %s", video_id, exc)


_claimed: set[str] = set()
_claim_lock = threading.Lock()


def claim(video_id: str) -> bool:
    """Réserve une vidéo pour un ouvrier : plusieurs traitements tournent en parallèle (un par client),
    jamais deux sur la même vidéo."""
    with _claim_lock:
        if video_id in _claimed:
            return False
        _claimed.add(video_id)
        return True


def release(video_id: str) -> None:
    with _claim_lock:
        _claimed.discard(video_id)


def run(cfg: Config, db: DB, only: str | None = None, force: bool = False) -> tuple[int, int, int]:
    """Traite toutes les vidéos en attente. Renvoie (terminées, échouées, sautées)."""
    max_attempts = int(cfg.get("run.max_attempts", 3))
    rows = [db.video(only)] if only else db.videos([s for s in STEPS])
    if only and rows[0] is None:
        raise ConfigError(f"Vidéo inconnue : {only}")
    done = failed = skipped = 0
    for row in rows:
        if row["status"] not in STEPS or is_cancelled(row):
            continue
        if row["attempts"] >= max_attempts and not force:
            log.warning("[%s] Sautée après %d échecs (relance avec --force). Dernière erreur : %s",
                        row["id"], row["attempts"], row["error"])
            skipped += 1
            continue
        if not claim(row["id"]):
            continue  # un autre ouvrier s'en occupe déjà
        try:
            row = db.video(row["id"])  # état à jour : un autre ouvrier a pu la terminer entre-temps
            if row["status"] not in STEPS or is_cancelled(row):
                continue
            log.info("[%s] Reprise à l'étape « %s » — %s", row["id"], row["status"], row["title"] or "")
            if process_video(cfg, db, row["id"]):
                done += 1
            else:
                failed += 1
        finally:
            release(row["id"])
    return done, failed, skipped
