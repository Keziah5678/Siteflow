"""Cookies YouTube : la solution gratuite pour que les liens marchent depuis le serveur.

L'administrateur exporte les cookies d'un compte YouTube connecté (compte secondaire conseillé)
et les dépose dans Réglages. Formats acceptés : cookies.txt (Netscape), export JSON des extensions
(Cookie-Editor, EditThisCookie…) ou simple en-tête « nom=valeur; nom2=valeur2 ».
On ne garde que les cookies YouTube / Google. L'état (dernier test, échec) est suivi dans
data/cookies_state.json : des cookies refusés ferment la page « Coller un lien » et préviennent
l'administrateur, au lieu de laisser les clients tomber sur des erreurs.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import Config

KEEP_DOMAINS = ("youtube.com", "google.com")
# Cookies qui prouvent que le compte est connecté (au moins un doit être présent).
AUTH_NAMES = {"SID", "HSID", "SSID", "APISID", "SAPISID", "__Secure-1PSID", "__Secure-3PSID",
              "__Secure-1PAPISID", "__Secure-3PAPISID", "LOGIN_INFO"}
HEADER = "# Netscape HTTP Cookie File\n# Cookies YouTube déposés dans Clipper (Réglages)\n"


def path(cfg: Config) -> Path:
    return cfg.data_dir / "cookies.txt"


def _state_path(cfg: Config) -> Path:
    return cfg.data_dir / "cookies_state.json"


def _keep(domain: str) -> bool:
    d = domain.lstrip(".").lower()
    return any(d == k or d.endswith("." + k) for k in KEEP_DOMAINS)


def _line(domain: str, cookie_path: str, secure: bool, expires: int, name: str, value: str) -> str:
    sub = "TRUE" if domain.startswith(".") else "FALSE"
    return "\t".join([domain, sub, cookie_path or "/", "TRUE" if secure else "FALSE",
                      str(int(expires or 0)), name, value])


def parse(text: str) -> list[dict]:
    """Lit un export de cookies (txt, JSON ou en-tête) et renvoie les cookies YouTube / Google."""
    text = (text or "").strip().lstrip("﻿")
    if not text:
        raise ValueError("Le contenu est vide")
    out: list[dict] = []
    if text[0] in "[{":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise ValueError("Export JSON illisible : recopiez-le en entier")
        items = data.get("cookies", []) if isinstance(data, dict) else data
        for c in items:
            if not isinstance(c, dict) or not c.get("name"):
                continue
            domain = str(c.get("domain") or "")
            if not domain.startswith(".") and not c.get("hostOnly", False) and domain:
                domain = "." + domain
            out.append({"domain": domain, "path": c.get("path") or "/", "secure": bool(c.get("secure", True)),
                         "expires": int(float(c.get("expirationDate") or c.get("expires") or c.get("expiry") or 0)),
                         "name": str(c["name"]), "value": str(c.get("value", ""))})
    elif "\t" in text:
        for raw in text.splitlines():
            line = raw.strip("\r")
            if line.startswith("#HttpOnly_"):
                line = line[len("#HttpOnly_"):]
            elif line.startswith("#") or not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            try:
                expires = int(float(parts[4] or 0))
            except ValueError:
                expires = 0
            out.append({"domain": parts[0], "path": parts[2], "secure": parts[3].upper() == "TRUE",
                        "expires": expires, "name": parts[5], "value": parts[6]})
    else:
        # En-tête « Cookie: a=b; c=d » copié depuis les outils du navigateur.
        header = text.split(":", 1)[1] if text.lower().startswith("cookie:") else text
        one_year = int(time.time()) + 365 * 86400
        for pair in header.split(";"):
            if "=" in pair:
                name, value = pair.strip().split("=", 1)
                if name:
                    out.append({"domain": ".youtube.com", "path": "/", "secure": True, "expires": one_year,
                                "name": name.strip(), "value": value.strip()})
    out = [c for c in out if _keep(c["domain"])]
    if not out:
        raise ValueError("Aucun cookie YouTube dans ce contenu : exportez-les depuis youtube.com")
    if not any(c["name"] in AUTH_NAMES for c in out):
        raise ValueError("Ces cookies ne viennent pas d'un compte connecté : connectez-vous à YouTube, puis exportez à nouveau")
    return out


def save(cfg: Config, text: str) -> dict:
    """Enregistre les cookies (format cookies.txt) et remet leur état à zéro. Renvoie le statut."""
    cookies = parse(text)
    p = path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(HEADER + "\n".join(_line(c["domain"], c["path"], c["secure"], c["expires"], c["name"], c["value"])
                                    for c in cookies) + "\n", encoding="utf-8")
    p.chmod(0o600)
    _state_path(cfg).unlink(missing_ok=True)
    return status(cfg)


def remove(cfg: Config) -> None:
    path(cfg).unlink(missing_ok=True)
    _state_path(cfg).unlink(missing_ok=True)


def _load_state(cfg: Config) -> dict:
    try:
        return json.loads(_state_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def mark(cfg: Config, ok: bool | None, message: str = "") -> None:
    """Note le résultat d'un vrai essai avec les cookies (test ou téléchargement).

    ok=None : essai non concluant (panne réseau…) ; seule la date du test est notée."""
    if not path(cfg).exists():
        return
    state = _load_state(cfg)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state.update({"tested_at": now, "message": message[:200]})
    if ok is not None:
        state["ok"] = ok
    if ok:
        state["last_ok"] = now
    _state_path(cfg).write_text(json.dumps(state), encoding="utf-8")


def usable(cfg: Config) -> bool:
    """Cookies présents et pas refusés au dernier essai (ni expirés)."""
    if not path(cfg).exists():
        return False
    st = status(cfg)
    return not st["expired"] and st.get("ok") is not False


def status(cfg: Config) -> dict:
    p = path(cfg)
    if not p.exists():
        return {"set": False, "expired": False}
    try:
        cookies = parse(p.read_text(encoding="utf-8"))
    except ValueError:
        return {"set": True, "count": 0, "expired": True, "ok": False, "message": "Fichier de cookies illisible"}
    auth = [c["expires"] for c in cookies if c["name"] in AUTH_NAMES and c["expires"] > 0]
    expires = min(auth) if auth else 0
    st = {"set": True, "count": len(cookies), "expires": expires,
          "expires_label": datetime.fromtimestamp(expires, timezone.utc).strftime("%d/%m/%Y") if expires else "",
          "expired": bool(expires and expires < time.time()),
          "saved_at": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")}
    st.update(_load_state(cfg))
    return st


def looks_rejected(error_text: str) -> bool:
    """L'erreur de yt-dlp dit-elle que YouTube refuse les cookies ou réclame une connexion ?"""
    t = (error_text or "").lower()
    return any(k in t for k in ("not a bot", "sign in to confirm", "cookies are no longer valid",
                                "login required", "use --cookies"))
