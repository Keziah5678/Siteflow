"""Gmail de l'administrateur, branché par Composio (https://composio.dev).

Composio garde l'accès Google (OAuth) ; Clipper n'a besoin que de la clé du projet Composio
(`COMPOSIO_API_KEY`, Réglages → « E-mails ») et de l'identifiant d'utilisateur Composio qui a
relié son Gmail (`email.composio_user`, « clipper » par défaut). Les e-mails partent alors de la
vraie boîte Gmail : ils arrivent mieux qu'une adresse de test, et les réponses tombent dans Gmail.
"""
from __future__ import annotations

import os
import time

import httpx

from .config import Config
from .log import get_logger

log = get_logger("gmail")

API = "https://backend.composio.dev/api/v3/tools/execute/"
DEFAULT_USER = "clipper"
_me: dict = {}  # adresse Gmail connectée, gardée 1 h


class ComposioError(RuntimeError):
    pass


def key() -> str | None:
    return os.environ.get("COMPOSIO_API_KEY", "").strip() or None


def enabled() -> bool:
    return key() is not None


def user_id(cfg: Config) -> str:
    return str(cfg.get("email.composio_user", "") or DEFAULT_USER).strip()


def execute(cfg: Config, slug: str, arguments: dict, timeout: float = 30) -> dict:
    """Lance un outil Composio et renvoie ses données ; lève `ComposioError` sinon."""
    if not enabled():
        raise ComposioError("Clé Composio manquante")
    r = httpx.post(API + slug, headers={"x-api-key": key()}, timeout=timeout,
                   json={"user_id": user_id(cfg), "arguments": arguments})
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 300:
        err = data.get("error") if isinstance(data, dict) else None
        msg = (err.get("message") if isinstance(err, dict) else err) or r.text
        raise ComposioError(f"Composio a refusé ({r.status_code}) : {str(msg)[:300]}")
    if isinstance(data, dict) and data.get("successful") is False:
        raise ComposioError(f"Gmail a refusé : {str(data.get('error'))[:300]}")
    return (data.get("data") if isinstance(data, dict) else None) or {}


def gmail_address(cfg: Config) -> str | None:
    """Adresse de la boîte Gmail reliée (pour s'envoyer le résumé du soir)."""
    if _me.get("at", 0) > time.time() - 3600:
        return _me.get("email")
    try:
        data = execute(cfg, "GMAIL_GET_PROFILE", {}, timeout=15)
        email = data.get("emailAddress") or (data.get("response_data") or {}).get("emailAddress")
    except Exception as exc:  # noqa: BLE001
        log.warning("Adresse Gmail illisible : %s", exc)
        return None
    _me.update(email=email, at=time.time())
    return email


def send_email(cfg: Config, to: str, subject: str, body_html: str) -> None:
    execute(cfg, "GMAIL_SEND_EMAIL", {"recipient_email": to, "subject": subject, "body": body_html, "is_html": True})
