"""Comptes clients : mots de passe, abonnement en cours, heures de vidéo consommées.

L'administrateur (le propriétaire de Clipper) n'a pas de limite et garde la publication
YouTube, les réglages et les clés. Les clients ont un abonnement Stripe (voir billing.py).
"""

from __future__ import annotations

import hashlib
import hmac
import math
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
        "SELECT COALESCE(SUM(duration), 0) FROM videos WHERE user_id=? AND created_at>=? AND cancelled = 0"
        " AND COALESCE(error, '') NOT LIKE 'import :%'"  # vidéo refusée au contrôle d'import : offerte
        " AND NOT (status='en_revue' AND NOT EXISTS (SELECT 1 FROM clips c WHERE c.video_id=videos.id"
        " AND c.status != 'hors_duree'))",  # vidéo sans aucun clip : offerte
        (user_id, month_start())).fetchone()[0]


def limit_seconds(cfg: Config, user) -> float:
    if user["is_admin"]:
        return float("inf")
    plan = plans(cfg).get(user["plan"] or "", {})
    return float(plan.get("hours", 0)) * 3600


# --- Crédits -------------------------------------------------------------------------

def clip_credits(cfg: Config, duration: float) -> int:
    """Prix d'un clip : 250 crédits par tranche de 30 s commencée, plafonné à 1 min 30."""
    step = float(cfg.get("credits.step_s", 30))
    steps = max(1, math.ceil(min(duration or 0, float(cfg.get("credits.max_s", 90))) / step - 1e-9))
    return steps * int(cfg.get("credits.per_step", 250))


def credit_grid(cfg: Config) -> list[tuple[str, int]]:
    """Barème affiché : [("0 à 30 s", 250), ("30 s à 1 min", 500), ("1 min à 1 min 30", 750)]."""
    step, top = int(cfg.get("credits.step_s", 30)), int(cfg.get("credits.max_s", 90))

    def label(s: int) -> str:
        m, r = divmod(s, 60)
        return f"{s} s" if not m else f"{m} min" + (f" {r}" if r else "")

    return [(f"{label(a) if a else '0'} à {label(a + step)}", (i + 1) * int(cfg.get("credits.per_step", 250)))
            for i, a in enumerate(range(0, top, step))]


def plan_credits(cfg: Config, plan: dict) -> int:
    return int(plan.get("credits") or float(plan.get("hours", 0)) * int(cfg.get("credits.per_hour", 5000)))


def used_credits(cfg: Config, db: DB, user_id: int) -> int:
    """Crédits des clips générés ce mois-ci (les clips écartés automatiquement ne comptent pas)."""
    rows = db.conn.execute(
        "SELECT c.start, c.end FROM clips c JOIN videos v ON v.id = c.video_id "
        "WHERE v.user_id=? AND c.created_at>=? AND c.status != 'hors_duree' AND v.cancelled = 0",
        (user_id, month_start())).fetchall()
    return sum(clip_credits(cfg, r["end"] - r["start"]) for r in rows)


def limit_credits(cfg: Config, user) -> float:
    if user["is_admin"]:
        return float("inf")
    return plan_credits(cfg, plans(cfg).get(user["plan"] or "", {}))


def check_room(cfg: Config, db: DB, user, seconds: float) -> None:
    """Refuse (ValueError en clair) si l'abonnement est inactif ou si le forfait du mois est dépassé."""
    if user["is_admin"]:
        return
    if not is_active(user):
        raise PermissionError("Choisissez un abonnement pour créer des clips")
    if used_credits(cfg, db, user["id"]) + clip_credits(cfg, 0) > limit_credits(cfg, user):
        raise ValueError("Plus assez de crédits ce mois-ci. Passez à l'abonnement supérieur "
                         "dans « Compte » ou attendez le mois prochain.")
    used, limit = used_seconds(db, user["id"]), limit_seconds(cfg, user)
    if used + (seconds or 0) > limit:
        left = max(0.0, limit - used) / 60
        raise ValueError(f"Forfait du mois dépassé : il vous reste {left:.0f} min de vidéo. "
                         "Passez à l'abonnement supérieur dans « Compte » ou attendez le mois prochain.")


def change_password(db: DB, user, old: str, new: str) -> None:
    if not check_password(old, user["pw_hash"]):
        raise ValueError("Mot de passe actuel incorrect")
    if len(new) < 8:
        raise ValueError("Nouveau mot de passe trop court : 8 caractères minimum")
    db.update_user(user["id"], pw_hash=hash_password(new))


def _temp_password() -> str:
    import secrets

    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"  # sans caractères ambigus (l, 1, o, 0)
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3))


GIFT = "offert"  # users.billing d'un abonnement offert par l'équipe (sans Stripe, rien à payer)


def gift_plan(cfg: Config, db: DB, email: str, plan: str, months: int) -> tuple[int, str | None]:
    """L'équipe offre une offre pendant `months` mois. Crée le compte s'il n'existe pas (mot de passe
    provisoire renvoyé, à donner au client). Renvoie (id du compte, mot de passe ou None).
    Sans abonnement Stripe (`stripe_sub` vide), la synchronisation Stripe n'y touche jamais."""
    email = (email or "").strip().lower()
    if plan not in plans(cfg):
        raise ValueError("Offre inconnue")
    if not 1 <= months <= 36:
        raise ValueError("Durée : de 1 à 36 mois")
    user = db.user_by_email(email)
    password = None
    if user is None:
        password = _temp_password()
        uid = create_user(db, email, password)
    elif user["is_admin"]:
        raise ValueError("L'administrateur a déjà tout Clipper")
    elif user["stripe_sub"] and user["sub_status"] in ACTIVE:
        raise ValueError("Ce client a déjà un abonnement payant : résiliez-le d'abord dans Stripe")
    else:
        uid = user["id"]
    end = datetime.now(timezone.utc) + timedelta(days=round(months * 30.44))
    db.update_user(uid, plan=plan, sub_status="active", billing=GIFT, stripe_sub=None, cancel_at_end=0,
                   period_end=end.isoformat(timespec="seconds"))
    return uid, password


def reset_password(db: DB, email: str) -> str:
    """Mot de passe oublié (fait par l'équipe) : pose un mot de passe provisoire et le renvoie."""
    user = db.user_by_email((email or "").strip().lower())
    if user is None:
        raise ValueError("Aucun compte avec cette adresse e-mail")
    if user["is_admin"]:
        raise ValueError("Le mot de passe administrateur se change dans les variables du serveur")
    temp = _temp_password()
    db.update_user(user["id"], pw_hash=hash_password(temp))
    return temp


def delete_account(cfg: Config, db: DB, user) -> int:
    """Efface un compte client et tout ce qui lui appartient (fichiers compris). Renvoie le nombre de vidéos."""
    if user["is_admin"]:
        raise ValueError("Le compte administrateur ne peut pas être supprimé")

    videos = db.user_videos(user["id"])
    for v in videos:
        delete_video(cfg, db, v["id"])
    with db.tx() as c:
        c.execute("DELETE FROM push_subs WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM support WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM devices WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM posts WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM ambassador_apps WHERE user_id=?", (user["id"],))
        c.execute("UPDATE withdrawals SET iban=NULL, holder=NULL,"  # IBAN effacé ; les montants versés restent
                  " status=CASE WHEN status='demande' THEN 'refuse' ELSE status END WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM users WHERE id=?", (user["id"],))
    from .youtube import token_path

    token_path(cfg, user["id"]).unlink(missing_ok=True)
    (cfg.subdir("logos") / f"{user['id']}.png").unlink(missing_ok=True)  # logo incrusté (lot 5)
    return len(videos)


def delete_video(cfg: Config, db: DB, video_id: str) -> None:
    """Efface une vidéo, ses clips et tous leurs fichiers."""
    import json
    from pathlib import Path

    def rm(path) -> None:
        if path:
            Path(path).unlink(missing_ok=True)
            for suffix in ("_tiktok.mp4", "_9x16.mp4"):  # versions 9:16 téléchargées
                Path(path).with_name(Path(path).stem + suffix).unlink(missing_ok=True)

    v = db.video(video_id)
    if v is None:
        return
    rm(v["file_path"])
    for c in db.clips(video_id):
        rm(c["clip_path"])
        rm(c["thumb_path"])
        for f in json.loads(c["frames_json"] or "{}").get("frames", []):
            rm(f.get("path"))
    for sub in ("transcripts", "llm"):
        for f in cfg.subdir(sub).glob(f"{video_id}.*"):
            f.unlink(missing_ok=True)
    with db.tx() as c:
        c.execute("DELETE FROM stats WHERE clip_id IN (SELECT id FROM clips WHERE video_id=?)", (video_id,))
        c.execute("DELETE FROM clips WHERE video_id=?", (video_id,))
        c.execute("DELETE FROM transcripts WHERE video_id=?", (video_id,))
        c.execute("DELETE FROM videos WHERE id=?", (video_id,))


def has_youtube(cfg: Config, user) -> bool:
    """Publication directe sur sa propre chaîne YouTube : offre Pro (ou administrateur)."""
    if user is None:
        return False
    if user["is_admin"]:
        return True
    return is_active(user) and bool(plans(cfg).get(user["plan"] or "", {}).get("youtube"))


def video_prefix(user) -> str:
    """Préfixe des identifiants de vidéo d'un client (deux clients peuvent clipper la même vidéo)."""
    return "" if user is None or user["is_admin"] else f"u{user['slug']}-"
