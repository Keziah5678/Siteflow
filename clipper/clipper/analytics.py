"""Mesure d'audience sans cookie : PostHog, hébergé en Europe (eu.i.posthog.com).

Tout part du serveur : aucun script ni cookie de mesure dans le navigateur (pas de bandeau à afficher).
- Visiteur non connecté : identifiant `v-…` = empreinte de (secret du jour + IP + navigateur), qui change
  chaque jour et ne permet pas de retrouver l'IP. Client connecté : `u<id>` (jamais l'e-mail).
- À l'inscription, `$identify` relie le visiteur du jour à son compte (entonnoir visite → inscription).
- PostHog est réglé pour effacer l'IP après en avoir tiré le pays (`anonymize_ips`).
- Envoi en tâche de fond (2 s max) : une panne de PostHog ne ralentit ni ne casse jamais Clipper.

Réglages `analytics` de config.yaml : `posthog_key` (jeton public du projet, phc_…), `posthog_host`.
Rien n'est envoyé hors du mode serveur (sauf `analytics.local: true`, pour les tests).
"""

from __future__ import annotations

import hashlib
import json
import threading
import urllib.request
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .config import Config
from .log import get_logger

log = get_logger("analytics")

BOTS = ("bot", "crawl", "spider", "slurp", "facebookexternalhit", "preview", "monitor", "curl", "python-", "headless")
# Pages HTML mesurées (le reste : API, fichiers, vidéos, service worker… n'est pas compté).
SKIP_PREFIXES = ("/api/", "/static/", "/exemples/", "/export/", "/scene/", "/sw.js", "/healthz", "/websub/", "/oauth/",
                 "/robots.txt", "/sitemap.xml", "/favicon", "/manifest", "/media/", "/clips/", "/thumbs/", "/files/")


def enabled(cfg: Config) -> bool:
    return bool(cfg.get("analytics.posthog_key")) and (cfg.server_mode or bool(cfg.get("analytics.local", False)))


def user_id(uid: int) -> str:
    return f"u{uid}"


def visitor_id(secret: str, ip: str, ua: str) -> str:
    """Identifiant d'un visiteur pour la journée (heure de Paris), sans cookie ni IP en clair."""
    day = datetime.now(ZoneInfo("Europe/Paris")).strftime("%Y-%m-%d")
    return "v-" + hashlib.sha256(f"{secret}|{day}|{ip}|{ua}".encode()).hexdigest()[:24]


def is_bot(ua: str) -> bool:
    ua = (ua or "").lower()
    return not ua or any(b in ua for b in BOTS)


def device(ua: str) -> str:
    ua = (ua or "").lower()
    if "ipad" in ua or "tablet" in ua:
        return "tablette"
    if "mobi" in ua or "iphone" in ua or "android" in ua:
        return "mobile"
    return "ordinateur"


def _post(url: str, body: bytes) -> None:
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=2) as r:  # noqa: S310 (adresse fixée par la config)
        r.read()


def payload(cfg: Config, event: str, distinct_id: str, props: dict[str, Any] | None = None) -> dict:
    p = dict(props or {})
    # Profil de personne seulement pour les comptes (pas pour les visiteurs anonymes du jour).
    p.setdefault("$process_person_profile", distinct_id.startswith("u"))
    p.setdefault("$lib", "clipper-serveur")
    return {"api_key": cfg.get("analytics.posthog_key"), "event": event, "distinct_id": distinct_id,
            "properties": p, "timestamp": datetime.now(timezone.utc).isoformat()}


def track(cfg: Config, event: str, distinct_id: str, props: dict[str, Any] | None = None) -> None:
    """Envoie un événement en tâche de fond ; ne lève jamais d'erreur."""
    if not enabled(cfg) or not distinct_id:
        return
    try:
        host = str(cfg.get("analytics.posthog_host", "https://eu.i.posthog.com")).rstrip("/")
        body = json.dumps(payload(cfg, event, distinct_id, props)).encode()
    except Exception as exc:  # noqa: BLE001
        log.debug("Mesure non préparée (%s) : %s", event, exc)
        return

    def send() -> None:
        try:
            _post(f"{host}/i/v0/e/", body)
        except Exception as exc:  # noqa: BLE001
            log.debug("Mesure non envoyée (%s) : %s", event, exc)

    threading.Thread(target=send, daemon=True).start()


def identify(cfg: Config, visitor: str, uid: int, props: dict[str, Any] | None = None) -> None:
    """Relie le visiteur anonyme du jour au compte qu'il vient de créer."""
    track(cfg, "$identify", user_id(uid), {"$anon_distinct_id": visitor, "$set": dict(props or {})})


def pageview(cfg: Config, distinct_id: str, url: str, path: str, query: dict, referrer: str, ua: str,
             ip: str, host: str) -> None:
    props: dict[str, Any] = {"$current_url": url, "$pathname": path, "$host": host, "appareil": device(ua),
                             "$ip": ip}
    if referrer:
        from urllib.parse import urlsplit
        ref = urlsplit(referrer)
        if ref.netloc and ref.netloc != host:  # on ne garde que les sites d'origine extérieurs
            props["$referrer"] = f"{ref.scheme}://{ref.netloc}"
            props["$referring_domain"] = ref.netloc
    for k in ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term"):
        if query.get(k):
            props[k] = str(query[k])[:100]
    track(cfg, "$pageview", distinct_id, props)
