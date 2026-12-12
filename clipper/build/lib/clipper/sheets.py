"""Tableau de suivi dans Google Sheets, rempli tout seul.

Clipper publie trois tableaux en CSV à une adresse secrète (`/export/<nom>.csv?k=<jeton>`) ; dans
Google Sheets, la formule `=IMPORTDATA("…")` les relit d'elle-même (environ toutes les heures).
Rien à installer côté Google, aucune clé Google sur le serveur. Le jeton vient de la variable
`CLIPPER_EXPORT_TOKEN`, sinon il est dérivé de la clé secrète du serveur ; jamais d'IBAN dans les exports.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import accounts, ambassador, business
from .config import Config
from .db import DB

TABLES = {
    "ventes": "Ventes : un client par ligne",
    "ambassadeurs": "Ambassadeurs : filleuls et gains",
    "jours": "Jour par jour : inscriptions, abonnements, vidéos, clips (90 jours)",
}


def token(secret: bytes) -> str:
    env = os.environ.get("CLIPPER_EXPORT_TOKEN", "").strip()
    if env:
        return env
    return hmac.new(secret, b"export-google-sheets", hashlib.sha256).hexdigest()[:32]


def check(secret: bytes, given: str) -> bool:
    return bool(given) and hmac.compare_digest(token(secret), given)


def _fr(x: float) -> str:
    return f"{x:.2f}".replace(".", ",")


def _date(iso: str | None, tz: ZoneInfo) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).astimezone(tz).strftime("%d/%m/%Y")
    except ValueError:
        return iso[:10]


def ventes(cfg: Config, db: DB) -> tuple[list, list]:
    tz = ZoneInfo(cfg.get("publish.timezone", "Europe/Paris"))
    plans = accounts.plans(cfg)
    head = ["E-mail", "Offre", "Paiement", "Statut", "Prix par mois (€ TTC)", "Fin prévue", "Inscrit le",
            "Abonné depuis", "Venu par un ambassadeur"]
    rows = []
    for u in db.users():
        if u["is_admin"]:
            continue
        active = accounts.is_active(u)
        status = ("Résiliation prévue" if u["cancel_at_end"] else "Actif") if active else "Sans abonnement"
        sponsor = db.user(u["referred_by"]) if u["referred_by"] else None
        rows.append([u["email"], (plans.get(u["plan"] or "", {}) or {}).get("name", ""),
                     {"month": "Mensuel", "year": "Annuel"}.get(u["billing"] or "", ""), status,
                     _fr(business.monthly_price(cfg, u)) if active else "0,00", "Oui" if u["cancel_at_end"] else "",
                     _date(u["created_at"], tz), _date(u["activated_at"], tz),
                     sponsor["email"] if sponsor and sponsor["affiliate_pct"] else ""])
    rows.sort(key=lambda r: (r[3] == "Sans abonnement", r[0]))
    return head, rows


def ambassadeurs(cfg: Config, db: DB) -> tuple[list, list]:
    tz = ZoneInfo(cfg.get("publish.timezone", "Europe/Paris"))
    head = ["E-mail", "Commission (%)", "Ambassadeur depuis", "Filleuls abonnés", "Gagné (€)", "Déjà versé (€)",
            "Retrait demandé (€)", "Disponible (€)", "Compte bancaire validé"]
    rows = []
    for u in db.conn.execute("SELECT * FROM users WHERE affiliate_pct > 0 ORDER BY email").fetchall():
        b = ambassador.balance(cfg, db, u["id"])
        subs = db.conn.execute("SELECT * FROM users WHERE referred_by=?", (u["id"],)).fetchall()
        rows.append([u["email"], f"{u['affiliate_pct']:g}", _date(u["affiliate_since"], tz),
                     sum(1 for s in subs if accounts.is_active(s)), _fr(b["earned"]), _fr(b["paid"]),
                     _fr(b["pending"]), _fr(b["available"] + b["locked"]), "Oui" if b["account_ok"] else "Non"])
    return head, rows


def jours(cfg: Config, db: DB, days: int = 90) -> tuple[list, list]:
    tz = ZoneInfo(cfg.get("publish.timezone", "Europe/Paris"))
    today = datetime.now(tz).date()
    start = today - timedelta(days=days - 1)
    since = datetime.combine(start, datetime.min.time(), tz).astimezone(timezone.utc).isoformat(timespec="seconds")
    counts: dict[str, dict[str, int]] = {}

    def tally(col: str, sql: str) -> None:
        for (iso,) in db.conn.execute(sql, (since,)).fetchall():
            if iso:
                d = datetime.fromisoformat(iso).astimezone(tz).date().isoformat()
                counts.setdefault(d, {}).setdefault(col, 0)
                counts[d][col] += 1

    tally("ins", "SELECT created_at FROM users WHERE is_admin=0 AND created_at >= ?")
    tally("abo", "SELECT activated_at FROM users WHERE is_admin=0 AND activated_at >= ?")
    tally("vid", "SELECT created_at FROM videos WHERE created_at >= ?")
    tally("clip", "SELECT created_at FROM clips WHERE status != 'hors_duree' AND created_at >= ?")
    head = ["Date", "Inscriptions", "Nouveaux abonnés", "Vidéos importées", "Clips créés"]
    rows = []
    for i in range(days):
        d = today - timedelta(days=i)
        c = counts.get(d.isoformat(), {})
        rows.append([d.strftime("%d/%m/%Y"), c.get("ins", 0), c.get("abo", 0), c.get("vid", 0), c.get("clip", 0)])
    return head, rows


BUILDERS = {"ventes": ventes, "ambassadeurs": ambassadeurs, "jours": jours}


def csv_text(cfg: Config, db: DB, name: str) -> str:
    head, rows = BUILDERS[name](cfg, db)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(head)
    w.writerows(rows)
    return buf.getvalue()
