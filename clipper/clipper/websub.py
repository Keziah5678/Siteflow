"""Alertes YouTube en temps réel (WebSub / PubSubHubbub) : le « bot » de l'offre Pro.

Dès qu'un client Pro publie une vidéo, le hub de Google envoie une alerte à
/websub/<id du client> (gratuit, sans quota). Clipper ajoute alors la vidéo et la traite
tout de suite. L'abonnement au hub dure 10 jours : `maintenance.tick` le renouvelle.
La lecture horaire de la chaîne (watch.check_user) reste en filet de sécurité.
"""

from __future__ import annotations

import hashlib
import hmac
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import httpx

from .config import Config
from .db import DB
from .log import get_logger

log = get_logger("alertes")

HUB = "https://pubsubhubbub.appspot.com/subscribe"
LEASE = 10 * 24 * 3600
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}


def topic(channel_id: str) -> str:
    return f"https://www.youtube.com/xml/feeds/videos.xml?channel_id={channel_id}"


def secret(key: bytes, user_id: int) -> str:
    """Secret partagé avec le hub pour signer les alertes de ce client."""
    return hmac.new(key, f"websub:{user_id}".encode(), hashlib.sha256).hexdigest()


def valid_signature(key: bytes, user_id: int, body: bytes, header: str | None) -> bool:
    """En-tête X-Hub-Signature : « sha1=<hmac du corps> »."""
    if not header or "=" not in header:
        return False
    algo, sig = header.split("=", 1)
    if algo not in ("sha1", "sha256", "sha512"):
        return False
    expected = hmac.new(secret(key, user_id).encode(), body, algo).hexdigest()
    return hmac.compare_digest(expected, sig.strip())


def parse(body: bytes) -> list[dict]:
    """Vidéos annoncées : [{id, channel_id, title, published_at}] (les suppressions sont ignorées)."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return []
    out = []
    for e in root.findall("a:entry", NS):
        vid = e.findtext("yt:videoId", namespaces=NS)
        if vid:
            out.append({"id": vid, "channel_id": e.findtext("yt:channelId", namespaces=NS) or "",
                        "title": e.findtext("a:title", namespaces=NS) or "",
                        "published_at": e.findtext("a:published", namespaces=NS) or ""})
    return out


def subscribe(cfg: Config, db: DB, user, key: bytes, base: str, mode: str = "subscribe") -> bool:
    """Demande au hub de prévenir Clipper des nouvelles vidéos de la chaîne du client."""
    if not user["yt_channel_id"] or not base:
        return False
    try:
        r = httpx.post(HUB, data={
            "hub.callback": f"{base}/websub/{user['id']}", "hub.topic": topic(user["yt_channel_id"]),
            "hub.mode": mode, "hub.verify": "async", "hub.lease_seconds": str(LEASE),
            "hub.secret": secret(key, user["id"])}, timeout=15)
    except httpx.HTTPError as exc:
        log.warning("Client %s : hub YouTube injoignable (%s)", user["id"], exc)
        return False
    if r.status_code not in (202, 204):
        log.warning("Client %s : le hub YouTube refuse l'abonnement (%s %s)", user["id"], r.status_code, r.text[:200])
        return False
    until = None if mode == "unsubscribe" else (
        datetime.now(timezone.utc) + timedelta(seconds=LEASE)).isoformat(timespec="seconds")
    db.update_user(user["id"], websub_until=until)
    log.info("Client %s : alertes YouTube %s", user["id"], "coupées" if until is None else "activées")
    return True


def needs_renewal(user) -> bool:
    if not user["yt_channel_id"]:
        return False
    if not user["websub_until"]:
        return True
    return datetime.fromisoformat(user["websub_until"]) < datetime.now(timezone.utc) + timedelta(days=2)
