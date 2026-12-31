"""Publication : file des clips validés → upload en privé avec date de publication programmée.

Rien ne part en public directement : la vidéo est envoyée en « privé » avec une date
publishAt ; c'est YouTube qui la rend publique à l'heure prévue.
Quand le quota du jour ne suffit plus, on s'arrête : les clips restent dans la file
et partiront au prochain `clipper publish`.

Offre Pro : chaque client a sa propre file (ses clips) envoyée sur SA chaîne (son jeton OAuth).
Ses clips sont programmés quelques minutes après l'envoi (« Publier » = en ligne tout de suite),
avec #Shorts et les hashtags dans la description. Le quota YouTube (10 000 unités par jour)
est commun à tout le projet Google : il est partagé entre l'administrateur et les clients.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from . import quota
from .config import Config
from .db import DB, now
from .log import get_logger
from .youtube import QuotaExceeded, YouTube

log = get_logger("publication")

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


# --- Créneaux de publication ------------------------------------------------------

def next_slot(cfg: Config, after: datetime) -> datetime:
    """Premier créneau (jours + heures de config.yaml) strictement après `after`. Renvoie de l'UTC."""
    tz = ZoneInfo(cfg.get("publish.timezone", "Europe/Paris"))
    slots = sorted(cfg.get("publish.slots", ["18:00"]))
    days = {d.lower()[:3] for d in cfg.get("publish.days", DAYS)}
    local = after.astimezone(tz)
    for offset in range(0, 15):
        day = (local + timedelta(days=offset)).date()
        if DAYS[day.weekday()] not in days:
            continue
        for slot in slots:
            hh, mm = (int(x) for x in slot.split(":"))
            candidate = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
            if candidate > local:
                return candidate.astimezone(timezone.utc)
    raise ValueError("Aucun créneau de publication valide dans config.yaml (publish.days / publish.slots)")


# --- Propriétaire des clips (administrateur ou client Pro) ---------------------------

def _owner(user_id: int | None) -> tuple[str, tuple]:
    if user_id is None:
        return "(v.user_id IS NULL OR u.is_admin = 1)", ()
    return "v.user_id = ?", (user_id,)


def clips_of(db: DB, statuses: list[str], user_id: int | None = None) -> list:
    """Clips d'un propriétaire (None = administrateur) dans ces statuts."""
    where, args = _owner(user_id)
    marks = ",".join("?" * len(statuses))
    return db.conn.execute(
        "SELECT c.* FROM clips c JOIN videos v ON v.id = c.video_id LEFT JOIN users u ON u.id = v.user_id"
        f" WHERE c.status IN ({marks}) AND {where} ORDER BY c.updated_at, c.id", (*statuses, *args)).fetchall()


def schedule_base(cfg: Config, db: DB, at: datetime) -> datetime:
    """On programme après le dernier clip déjà programmé, et au moins `min_lead_hours` dans le futur."""
    lead = at + timedelta(hours=float(cfg.get("publish.min_lead_hours", 2)))
    where, args = _owner(None)
    row = db.conn.execute(
        "SELECT MAX(c.publish_at) FROM clips c JOIN videos v ON v.id = c.video_id"
        f" LEFT JOIN users u ON u.id = v.user_id WHERE c.status IN ('programme', 'upload_en_cours') AND {where}",
        args).fetchone()[0]
    if row:
        last = datetime.fromisoformat(row)
        return max(lead, last)
    return lead


def last_same_source(db: DB, video_id: str, exclude: int) -> datetime | None:
    """Dernière publication prévue d'un autre clip de la même vidéo."""
    row = db.conn.execute("SELECT MAX(publish_at) FROM clips WHERE video_id = ? AND id != ? AND publish_at IS NOT NULL"
                          " AND status IN ('programme', 'upload_en_cours')", (video_id, exclude)).fetchone()[0]
    return datetime.fromisoformat(row) if row else None


def spaced_from_source(cfg: Config, db: DB, clip, slot: datetime, customer: bool) -> datetime:
    """Écart minimal entre deux clips d'une même vidéo (lot 7) : la chaîne ne publie pas 3 extraits du même
    podcast d'affilée. Administrateur : créneau suivant après l'écart ; client : simple décalage."""
    gap = float(cfg.get("publish.customer_same_source_gap_hours" if customer else "publish.same_source_gap_hours",
                        3 if customer else 20))
    last = last_same_source(db, clip["video_id"], clip["id"])
    if not gap or last is None or slot >= last + timedelta(hours=gap):
        return slot
    earliest = last + timedelta(hours=gap)
    return earliest if customer else next_slot(cfg, earliest - timedelta(seconds=1))


def last_customer_slot(db: DB, user_id: int) -> datetime:
    where, args = _owner(user_id)
    row = db.conn.execute(
        "SELECT MAX(c.publish_at) FROM clips c JOIN videos v ON v.id = c.video_id LEFT JOIN users u ON u.id = v.user_id"
        f" WHERE c.status IN ('programme', 'upload_en_cours') AND {where}", args).fetchone()[0]
    return datetime.fromisoformat(row) if row else datetime.min.replace(tzinfo=timezone.utc)


def auto_queue(cfg: Config, db: DB, video_id: str) -> int:
    """Offre Pro, publication automatique : met les N meilleurs clips de la vidéo dans la file du client."""
    from . import accounts
    from .youtube import token_path

    v = db.video(video_id)
    user = db.user(v["user_id"]) if v and v["user_id"] else None
    if not user or user["is_admin"] or not user["auto_pub"] or not accounts.has_youtube(cfg, user) \
            or not token_path(cfg, user["id"]).exists():
        return 0
    min_score = int(cfg.get("publish.auto_min_score", 70))
    best = sorted((c for c in db.clips(video_id, ["candidat"]) if c["clip_path"] and c["score"] >= min_score),
                  key=lambda c: c["score"], reverse=True)[:int(user["auto_pub"])]
    for c in best:
        db.update_clip(c["id"], status="valide", queued_at=now(), auto_pub=1)
    if best:
        log.info("[%s] %d clip(s) mis en publication automatique (client %s)", video_id, len(best), user["id"])
    return len(best)


# --- Corps de la requête -----------------------------------------------------------

def _clean(text: str) -> str:
    return re.sub(r"[<>]", "", text or "").strip()  # YouTube refuse < et >


def hashtags(tags: list[str], n: int = 4) -> str:
    """« #Shorts #motivation #business » : YouTube affiche les 3 premiers au-dessus du titre."""
    out = ["#Shorts"] + ["#" + "".join(t.split()) for t in tags[:n] if "".join(t.split())]
    return " ".join(dict.fromkeys(out))


def build_body(cfg: Config, clip, publish_at: datetime, shorts: bool = False) -> dict:
    tags = json.loads(clip["tags_json"] or "[]")
    lang = cfg.get("transcription.language", "fr")
    description = _clean(clip["description"])
    if shorts:
        description = (description + "\n\n" + hashtags(tags)).strip()
    snippet = {
        "title": _clean(clip["title"])[:100],
        "description": description[:5000],
        "tags": tags,
        "categoryId": str(cfg.get("publish.category_id", "27")),
    }
    if lang and lang != "auto":
        snippet["defaultLanguage"] = lang
        snippet["defaultAudioLanguage"] = lang
    return {
        "snippet": snippet,
        "status": {
            "privacyStatus": "private",  # jamais public directement
            "publishAt": publish_at.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "selfDeclaredMadeForKids": False,
        },
    }


def queue(db: DB, user_id: int | None = None) -> list:
    """File de publication d'un propriétaire : clips validés, dans l'ordre de validation.

    Par défaut celle de l'administrateur (sa chaîne) ; avec user_id, celle d'un client Pro (la sienne).
    """
    where, args = _owner(user_id)
    return db.conn.execute(
        "SELECT c.* FROM clips c JOIN videos v ON v.id = c.video_id LEFT JOIN users u ON u.id = v.user_id"
        f" WHERE c.status='valide' AND {where}"
        " ORDER BY COALESCE(c.queued_at, c.updated_at), c.id", args
    ).fetchall()


# --- Étapes -----------------------------------------------------------------------

def recover_interrupted(cfg: Config, db: DB, yt: YouTube, user_id: int | None = None) -> None:
    """Clips restés « upload_en_cours » (crash) : on vérifie sur la chaîne s'ils ont été reçus."""
    stuck = clips_of(db, ["upload_en_cours"], user_id)
    if not stuck:
        return
    quota.spend(cfg, db, "list")
    quota.spend(cfg, db, "list")
    uploads = {u["title"]: u["id"] for u in yt.recent_uploads()}
    for clip in stuck:
        vid = uploads.get(_clean(clip["title"])[:100])
        if vid:
            log.info("Clip %d : retrouvé sur YouTube (%s) après interruption, pas de nouvel envoi", clip["id"], vid)
            db.update_clip(clip["id"], status="programme", youtube_id=vid, uploaded_at=now())
        else:
            log.info("Clip %d : upload interrompu, remis dans la file", clip["id"])
            db.update_clip(clip["id"], status="valide", publish_at=None)


def finish_extras(cfg: Config, db: DB, yt: YouTube) -> None:
    """Miniature et playlist des clips déjà envoyés par l'administrateur (rattrapage après interruption ou quota)."""
    playlist = cfg.get("publish.playlist_id")
    for clip in clips_of(db, ["programme"]):
        if not clip["thumb_done"] and clip["thumb_path"] and quota.can_spend(cfg, db, quota.cost(cfg, "thumbnail")):
            try:
                quota.spend(cfg, db, "thumbnail", clip["id"])
                yt.set_thumbnail(clip["youtube_id"], Path(clip["thumb_path"]))
                db.update_clip(clip["id"], thumb_done=1)
            except QuotaExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                # Cas fréquent : chaîne non vérifiée (miniatures personnalisées interdites).
                log.warning("Clip %d : miniature refusée par YouTube (%s)", clip["id"], exc)
                db.update_clip(clip["id"], thumb_done=-1)
        if playlist and not clip["playlist_done"] and quota.can_spend(cfg, db, quota.cost(cfg, "playlist")):
            try:
                quota.spend(cfg, db, "playlist", clip["id"])
                yt.add_to_playlist(playlist, clip["youtube_id"])
                db.update_clip(clip["id"], playlist_done=1)
            except QuotaExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("Clip %d : ajout à la playlist impossible (%s)", clip["id"], exc)
                db.update_clip(clip["id"], playlist_done=-1)


def publish(cfg: Config, db: DB, yt_factory: Callable[..., YouTube] = YouTube,
            at: datetime | None = None, limit: int | None = None, user_id: int | None = None) -> int:
    """Envoie autant de clips de la file que le quota le permet. Renvoie le nombre envoyé.

    user_id : file et chaîne d'un client Pro ; None : celles de l'administrateur.
    """
    at = at or datetime.now(timezone.utc)
    customer = user_id is not None
    pending = queue(db, user_id)
    stuck = clips_of(db, ["upload_en_cours"], user_id)
    extras = [] if customer else [
        c for c in clips_of(db, ["programme"])
        if not c["thumb_done"] or (cfg.get("publish.playlist_id") and not c["playlist_done"])]
    log.info(quota.summary(cfg, db, at))
    if not pending and not stuck and not extras:
        log.info("File de publication vide : validez des clips dans la revue")
        return 0
    if quota.remaining(cfg, db, at) < quota.cost(cfg, "list") * 2:
        log.warning("Quota du jour épuisé : %d clip(s) restent dans la file, reprise demain", len(pending))
        return 0

    yt = yt_factory(cfg, user_id=user_id) if customer else yt_factory(cfg)
    per_clip = quota.cost(cfg, "upload") if customer else quota.cost_per_clip(cfg)
    sent = 0
    try:
        recover_interrupted(cfg, db, yt, user_id)
        if not customer:
            finish_extras(cfg, db, yt)
        for clip in queue(db, user_id):
            if limit is not None and sent >= limit:
                break
            if not quota.can_spend(cfg, db, per_clip, at):
                log.warning("Quota insuffisant pour un nouvel upload (%d unités restantes, %d nécessaires) : "
                            "%d clip(s) attendent demain", quota.remaining(cfg, db, at),
                            per_clip, len(queue(db, user_id)))
                break
            if not clip["clip_path"] or not Path(clip["clip_path"]).exists():
                log.error("Clip %d : fichier vidéo absent, ignoré (relancez le traitement)", clip["id"])
                continue
            if customer:  # « Publier » : en ligne quelques minutes après l'envoi
                slot = at + timedelta(minutes=float(cfg.get("publish.customer_lead_minutes", 15)))
                if clip["auto_pub"]:  # publication automatique : clips espacés pour ne pas inonder la chaîne
                    slot = max(slot, last_customer_slot(db, user_id) +
                               timedelta(hours=float(cfg.get("publish.customer_spacing_hours", 3))))
                    slot = spaced_from_source(cfg, db, clip, slot, customer=True)
            else:
                slot = spaced_from_source(cfg, db, clip, next_slot(cfg, schedule_base(cfg, db, at)), customer=False)
            body = build_body(cfg, clip, slot, shorts=customer)
            db.update_clip(clip["id"], status="upload_en_cours", publish_at=slot.isoformat())
            log.info("Clip %d : envoi « %s », publication prévue le %s", clip["id"], clip["title"],
                     slot.astimezone(ZoneInfo(cfg.get("publish.timezone", "Europe/Paris"))).strftime("%d/%m à %H:%M"))
            quota.spend(cfg, db, "upload", clip["id"], at)
            try:
                video_id = yt.upload(body, Path(clip["clip_path"]))
            except QuotaExceeded:
                db.update_clip(clip["id"], status="valide", publish_at=None)
                raise
            except Exception:
                db.update_clip(clip["id"], status="valide", publish_at=None)
                raise
            db.update_clip(clip["id"], status="programme", youtube_id=video_id, uploaded_at=now())
            sent += 1
            log.info("Clip %d : envoyé en privé (https://youtu.be/%s)", clip["id"], video_id)
            if not customer:
                finish_extras(cfg, db, yt)
    except QuotaExceeded as exc:
        quota.exhaust(cfg, db, at)
        log.warning("YouTube signale le quota atteint (%s) : la file est conservée, reprise demain", exc)
    log.info("%d clip(s) envoyé(s). %s", sent, quota.summary(cfg, db, at))
    return sent
