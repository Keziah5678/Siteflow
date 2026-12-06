"""Protection par mot de passe de l'interface (indispensable en ligne).

Le mot de passe vient de la variable d'environnement CLIPPER_PASSWORD. Une fois connecté,
un cookie signé (HMAC) reste valable 30 jours. Sans CLIPPER_PASSWORD (usage local), pas
de protection.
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
PUBLIC_PATHS = ("/login", "/healthz", "/static/")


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


def make_token(key: bytes, now: float | None = None) -> str:
    expiry = int((now or time.time()) + DURATION)
    sig = hmac.new(key, str(expiry).encode(), hashlib.sha256).hexdigest()
    return f"{expiry}.{sig}"


def check_token(key: bytes, token: str | None, now: float | None = None) -> bool:
    if not token or "." not in token:
        return False
    expiry, sig = token.split(".", 1)
    if not expiry.isdigit() or int(expiry) < (now or time.time()):
        return False
    expected = hmac.new(key, expiry.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


def check_password(given: str) -> bool:
    expected = password() or ""
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())


def is_public(path: str) -> bool:
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in PUBLIC_PATHS)
