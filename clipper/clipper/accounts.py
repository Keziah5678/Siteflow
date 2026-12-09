"""Comptes clients : mots de passe, abonnement en cours, heures de vidéo consommées.

L'administrateur (le propriétaire de Clipper) n'a pas de limite et garde la publication
YouTube, les réglages et les clés. Les clients ont un abonnement Stripe (voir billing.py).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from .config import Config
from .db import DB

ITERATIONS = 240_000
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)
ACTIVE = ("active", "trialing", "past_due")
GRACE = timedelta(days=3)  # délai après la date de fin avant de couper (retard de paiement)


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), ITERATIONS).hex()
    return f"pbkdf2${ITERATIONS}${salt}${digest}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
    except ValueError:
        return False
    given = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(rounds)).hex()
    return hmac.compare_digest(given, digest)


def create_user(db: DB, email: str, password: str, is_admin: bool = False) -> int:
    email = email.strip().lower()
    if not is_admin and not EMAIL_RE.match(email):
        raise ValueError("Adresse e-mail invalide")
    if len(password) < 8:
        raise ValueError("Mot de passe trop court : 8 caractères minimum")
    if db.user_by_email(email):
        raise ValueError("Un compte existe déjà avec cette adresse : connectez-vous")
    return db.add_user(email, hash_password(password), secrets.token_hex(4), is_admin)


def authenticate(db: DB, email: str, password: str):
    user = db.user_by_email(email.strip())
    if user and check_password(password, user["pw_hash"]):
        return user
    return None


def ensure_admin(db: DB) -> None:
    """Compte « admin » avec le mot de passe CLIPPER_PASSWORD (créé ou mis à jour au démarrage)."""
    password = os.environ.get("CLIPPER_PASSWORD")
    if not password:
        return
    admin = db.user_by_email("admin")
    if not admin:
        db.add_user("admin", hash_password(password), "", True)
    elif not check_password(password, admin["pw_hash"]):
        db.update_user(admin["id"], pw_hash=hash_password(password), is_admin=1)


# --- Abonnement et consommation ------------------------------------------------------

def plans(cfg: Config) -> dict:
    """Offres, de la moins chère à la plus chère."""
    raw = cfg.get("plans", {}) or {}
    return dict(sorted(raw.items(), key=lambda kv: float(kv[1].get("monthly", 0))))


def is_active(user) -> bool:
    if user is None:
        return False
    if user["is_admin"]:
        return True
    if user["sub_status"] not in ACTIVE or not user["period_end"] or not user["plan"]:
        return False
    return datetime.fromisoformat(user["period_end"]) + GRACE > datetime.now(timezone.utc)


def month_start() -> str:
    n = datetime.now(timezone.utc)
    return n.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


def used_seconds(db: DB, user_id: int) -> float:
    """Durée des vidéos ajoutées ce mois-ci (calendaire, UTC)."""
    return db.conn.execute(
        "SELECT COALESCE(SUM(duration), 0) FROM videos WHERE user_id=? AND created_at>=?",
        (user_id, month_start())).fetchone()[0]


def limit_seconds(cfg: Config, user) -> float:
    if user["is_admin"]:
        return float("inf")
    plan = plans(cfg).get(user["plan"] or "", {})
    return float(plan.get("hours", 0)) * 3600


def check_room(cfg: Config, db: DB, user, seconds: float) -> None:
    """Refuse (ValueError en clair) si l'abonnement est inactif ou si le forfait du mois est dépassé."""
    if user["is_admin"]:
        return
    if not is_active(user):
        raise PermissionError("Choisissez un abonnement pour créer des clips")
    used, limit = used_seconds(db, user["id"]), limit_seconds(cfg, user)
    if used + (seconds or 0) > limit:
        left = max(0.0, limit - used) / 60
        raise ValueError(f"Forfait du mois dépassé : il vous reste {left:.0f} min de vidéo. "
                         "Passez à l'abonnement supérieur dans « Compte » ou attendez le mois prochain.")


def video_prefix(user) -> str:
    """Préfixe des identifiants de vidéo d'un client (deux clients peuvent clipper la même vidéo)."""
    return "" if user is None or user["is_admin"] else f"u{user['slug']}-"
