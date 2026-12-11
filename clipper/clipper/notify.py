"""Notifications sur le téléphone (Web Push, l'appli installée depuis /telecharger).

Les clés VAPID sont créées au premier besoin dans data/vapid_private.pem. Chaque appareil
qui accepte les notifications enregistre un abonnement (table push_subs) ; un abonnement
refusé par le service de notification (404 / 410 : appli désinstallée) est supprimé.
Sur iPhone, les notifications ne marchent que pour l'appli ajoutée à l'écran d'accueil (iOS 16.4+).
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

from .config import Config
from .db import DB
from .log import get_logger

log = get_logger("notifications")


def _key_path(cfg: Config) -> Path:
    return cfg.data_dir / "vapid_private.pem"


def _vapid(cfg: Config):
    from py_vapid import Vapid01

    path = _key_path(cfg)
    if not path.exists():
        v = Vapid01()
        v.generate_keys()
        path.write_bytes(v.private_pem())
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return v
    return Vapid01.from_file(str(path))


def public_key(cfg: Config) -> str:
    """Clé publique (applicationServerKey) attendue par le navigateur, en base64 URL."""
    from cryptography.hazmat.primitives import serialization

    raw = _vapid(cfg).public_key.public_bytes(serialization.Encoding.X962,
                                              serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def site_url() -> str:
    if os.environ.get("PUBLIC_URL"):
        return os.environ["PUBLIC_URL"].rstrip("/")
    if os.environ.get("RAILWAY_PUBLIC_DOMAIN"):
        return "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
    return ""


def send_raw(cfg: Config, sub: dict, payload: dict) -> int:
    """Envoie une notification à un appareil. Renvoie le code HTTP du service de notification."""
    from pywebpush import WebPushException, webpush

    _vapid(cfg)  # crée la clé si besoin
    try:
        webpush(sub, json.dumps(payload), vapid_private_key=str(_key_path(cfg)),
                vapid_claims={"sub": site_url() or "https://clipper.app"}, ttl=86400, timeout=10)
        return 201
    except WebPushException as exc:
        return getattr(exc.response, "status_code", 0) or 0


def notify(cfg: Config, db: DB, user_id: int | None, title: str, body: str, url: str = "/") -> int:
    """Prévient tous les appareils d'un compte (None = administrateur). Renvoie le nombre d'envois réussis."""
    if user_id is None:
        admin = db.user_by_email("admin")
        if not admin:
            return 0
        user_id = admin["id"]
    sent = 0
    for row in db.push_subs(user_id):
        sub = {"endpoint": row["endpoint"], "keys": {"p256dh": row["p256dh"], "auth": row["auth"]}}
        try:
            code = sender(cfg, sub, {"title": title, "body": body, "url": url})
        except Exception as exc:  # noqa: BLE001 — une notification ratée ne doit rien casser
            log.warning("Notification impossible : %s", exc)
            continue
        if code in (404, 410):
            db.delete_push_sub(row["endpoint"])
        elif 200 <= code < 300:
            sent += 1
        else:
            log.warning("Notification refusée (code %s)", code)
    return sent


sender = send_raw  # remplacé dans les tests


def video_ready(cfg: Config, db: DB, video_id: str) -> None:
    """La vidéo est découpée : « Vos clips sont prêts »."""
    v = db.video(video_id)
    n = len([c for c in db.clips(video_id) if c["status"] not in ("hors_duree", "rejete")])
    if not v or not n:
        return
    title = (v["title"] or "votre vidéo")[:60]
    s = "s" if n > 1 else ""
    notify(cfg, db, v["user_id"], f"✅ {n} clip{s} prêt{s} !",
           f"« {title} » : touchez pour voir et publier vos clips.", f"/video/{video_id}")


def video_waiting(cfg: Config, db: DB, video_id: str) -> None:
    """Nouvelle vidéo repérée mais le serveur ne peut pas la télécharger : on demande le fichier."""
    v = db.video(video_id)
    if v:
        notify(cfg, db, v["user_id"], "🎬 Nouvelle vidéo repérée",
               f"« {(v['title'] or '')[:60]} » : envoyez son fichier, Clipper fait le reste.", "/")
