"""Sessions : cookie signé (HMAC) qui porte l'identifiant du compte, valable 30 jours.

Le compte « admin » a pour mot de passe CLIPPER_PASSWORD. Sans CLIPPER_PASSWORD (usage local
sur son ordinateur), pas de connexion : on est administrateur d'office.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

COOKIE = "clipper_session"
DURATION = 30 * 24 * 3600
PUBLIC_PATHS = ("/", "/login", "/appareil", "/mot-de-passe-oublie", "/reinitialiser", "/inscription", "/cgv", "/confidentialite", "/mentions-legales", "/pro", "/telecharger", "/assistant", "/api/assistant", "/aide/recuperer-video", "/sw.js", "/healthz", "/r/", "/exemples/", "/export/", "/scene/", "/ambassadeurs", "/concours", "/concours/reglement", "/robots.txt", "/sitemap.xml", "/static/", "/websub/", "/oauth/callback", "/stripe/webhook")


def password() -> str | None:
    return os.environ.get("CLIPPER_PASSWORD") or None


def secret_key(data_dir: Path) -> bytes:
    env = os.environ.get("CLIPPER_SECRET")
    if env:
        return env.encode()
    path = data_dir / "secret.key"
    if not path.exists():
        data_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32), encoding="utf-8")
        path.chmod(0o600)
    return path.read_text(encoding="utf-8").strip().encode()


def make_token(key: bytes, user_id: int, now: float | None = None) -> str:
    payload = f"{int(user_id)}.{int((now or time.time()) + DURATION)}"
    sig = hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def check_token(key: bytes, token: str | None, now: float | None = None) -> int | None:
    """Identifiant du compte si le cookie est valide, sinon None."""
    parts = (token or "").split(".")
    if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    if int(parts[1]) < (now or time.time()):
        return None
    expected = hmac.new(key, f"{parts[0]}.{parts[1]}".encode(), hashlib.sha256).hexdigest()
    return int(parts[0]) if hmac.compare_digest(expected, parts[2]) else None


def is_public(path: str) -> bool:
    return any(path == p or (p.endswith("/") and p != "/" and path.startswith(p)) for p in PUBLIC_PATHS)
