"""Un abonnement = une personne : le compte client ne marche que sur son appareil.

Chaque navigateur reçoit un cookie `clipper_device` (aléatoire, 400 jours). À la connexion, le
premier appareil est enregistré ; tant qu'il est actif, un autre appareil ne peut pas se connecter.
Le client peut passer sur un nouvel appareil lui-même (l'ancien est alors déconnecté), au plus
`devices.swaps_per_month` fois sur 30 jours ; au-delà, l'équipe le fait depuis /messages.
L'administrateur n'est pas concerné.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta, timezone

from .config import Config
from .db import DB

COOKIE = "clipper_device"
COOKIE_AGE = 400 * 86400
PENDING_S = 15 * 60  # durée de validité de la confirmation « utiliser cet appareil »


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_token() -> str:
    return secrets.token_urlsafe(24)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def max_devices(cfg: Config) -> int:
    return max(1, int(cfg.get("devices.max", 1) or 1))


def swaps_allowed(cfg: Config) -> int:
    return int(cfg.get("devices.swaps_per_month", 2) or 0)


def label(user_agent: str) -> str:
    ua = user_agent or ""
    if "iPhone" in ua:
        dev = "iPhone"
    elif "iPad" in ua:
        dev = "iPad"
    elif "Android" in ua:
        dev = "Android"
    elif "Macintosh" in ua:
        dev = "Mac"
    elif "Windows" in ua:
        dev = "PC Windows"
    else:
        dev = "Appareil"
    if "CriOS" in ua or ("Chrome" in ua and "Edg" not in ua):
        nav = "Chrome"
    elif "Edg" in ua:
        nav = "Edge"
    elif "Firefox" in ua or "FxiOS" in ua:
        nav = "Firefox"
    elif "Safari" in ua or dev in ("iPhone", "iPad"):
        nav = "Safari"
    else:
        nav = ""
    return f"{dev} · {nav}" if nav else dev


def active(db: DB, user_id: int) -> list:
    return db.conn.execute("SELECT * FROM devices WHERE user_id=? AND revoked_at IS NULL ORDER BY id",
                           (user_id,)).fetchall()


def find(db: DB, user_id: int, token: str | None):
    if not token:
        return None
    return db.conn.execute("SELECT * FROM devices WHERE user_id=? AND token_hash=? AND revoked_at IS NULL",
                           (user_id, _hash(token))).fetchone()


def swaps_used(db: DB, user_id: int) -> int:
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="seconds")
    return db.conn.execute("SELECT COUNT(*) FROM devices WHERE user_id=? AND revoked_at>=?",
                           (user_id, since)).fetchone()[0]


def swaps_left(cfg: Config, db: DB, user_id: int) -> int:
    return max(0, swaps_allowed(cfg) - swaps_used(db, user_id))


def register(db: DB, user_id: int, token: str, user_agent: str) -> None:
    with db.tx() as c:
        c.execute("INSERT INTO devices(user_id, token_hash, label, created_at, last_seen) VALUES (?,?,?,?,?)",
                  (user_id, _hash(token), label(user_agent), now(), now()))


def touch(db: DB, device) -> None:
    """Dernière utilisation (au plus une écriture par heure)."""
    if device["last_seen"] < (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds"):
        with db.tx() as c:
            c.execute("UPDATE devices SET last_seen=? WHERE id=?", (now(), device["id"]))


def admit(cfg: Config, db: DB, user, token: str, user_agent: str) -> bool:
    """Connexion depuis l'appareil `token` : True si elle est permise (appareil enregistré au besoin)."""
    if user["is_admin"]:
        return True
    dev = find(db, user["id"], token)
    if dev:
        touch(db, dev)
        return True
    if len(active(db, user["id"])) < max_devices(cfg):
        register(db, user["id"], token, user_agent)
        return True
    return False


def swap(cfg: Config, db: DB, user, token: str, user_agent: str) -> None:
    """Passe le compte sur cet appareil : le plus ancien appareil actif est déconnecté."""
    if swaps_left(cfg, db, user["id"]) <= 0:
        raise ValueError("Vous avez déjà changé d'appareil plusieurs fois ce mois-ci")
    devs = active(db, user["id"])
    with db.tx() as c:
        for d in devs[:max(0, len(devs) - max_devices(cfg) + 1)]:
            c.execute("UPDATE devices SET revoked_at=? WHERE id=?", (now(), d["id"]))
    register(db, user["id"], token, user_agent)


def never_registered(db: DB, user_id: int) -> bool:
    """Compte ouvert avant cette protection : aucun appareil n'a jamais été enregistré."""
    return db.conn.execute("SELECT 1 FROM devices WHERE user_id=? LIMIT 1", (user_id,)).fetchone() is None


def reset(db: DB, user_id: int) -> None:
    """Remise à zéro par l'équipe : tous les appareils sont déconnectés, le prochain qui se
    connecte devient celui du client. Ne compte pas dans les changements du mois."""
    with db.tx() as c:
        c.execute("UPDATE devices SET revoked_at='2000-01-01T00:00:00+00:00' WHERE user_id=? AND revoked_at IS NULL",
                  (user_id,))


def session_ok(cfg: Config, db: DB, user, token: str | None) -> bool:
    """Une session client n'est valable que sur un appareil actif du compte."""
    if user["is_admin"]:
        return True
    dev = find(db, user["id"], token)
    if dev:
        touch(db, dev)
        return True
    return False


# --- Confirmation « utiliser Clipper sur cet appareil » (après le mot de passe) ---------------

def pending_token(key: bytes, user_id: int) -> str:
    payload = f"{int(user_id)}.{int(time.time() + PENDING_S)}"
    sig = hmac.new(key, b"appareil." + payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def check_pending(key: bytes, token: str) -> int | None:
    parts = (token or "").split(".")
    if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit() or int(parts[1]) < time.time():
        return None
    expected = hmac.new(key, b"appareil." + f"{parts[0]}.{parts[1]}".encode(), hashlib.sha256).hexdigest()
    return int(parts[0]) if hmac.compare_digest(expected, parts[2]) else None
