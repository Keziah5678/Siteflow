"""Webhook Stripe signé (lot 8 du dossier d'améliorations), en plus de la synchronisation existante.

Sans webhook, Clipper relit déjà Stripe : retour de Checkout, `billing.recover_checkouts` et `sync_all`
à chaque passage horaire. Le webhook rend l'activation, la résiliation et les impayés immédiats.
Il est facultatif : sans `STRIPE_WEBHOOK_SECRET`, l'adresse répond 404 et rien ne change.

- Signature vérifiée (en-tête `Stripe-Signature`, HMAC-SHA256 de « t.corps », 5 min de tolérance),
  comparaison à temps constant. Corps non signé ou trop vieux : refusé (400), rien n'est fait.
- Chaque événement n'est traité qu'une fois (table `stripe_events`, identifiant unique) : Stripe peut
  envoyer deux fois le même.
- L'abonnement n'est jamais pris tel quel dans le corps : il est relu chez Stripe (`GET /subscriptions/…`),
  la source de vérité.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Callable

from . import billing
from .db import DB, now
from .log import get_logger

log = get_logger("stripe")

TOLERANCE_S = 300
HANDLED = ("checkout.session.completed", "customer.subscription.created", "customer.subscription.updated",
           "customer.subscription.deleted", "invoice.payment_failed", "invoice.paid", "charge.refunded",
           "charge.dispute.created")

SCHEMA = """
CREATE TABLE IF NOT EXISTS stripe_events (
    id          TEXT PRIMARY KEY,
    type        TEXT NOT NULL,
    result      TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL
);
"""


class SignatureError(ValueError):
    pass


def verify(payload: bytes, header: str | None, secret: str, at: float | None = None) -> dict:
    """Événement Stripe vérifié, ou SignatureError."""
    if not header or not secret:
        raise SignatureError("signature absente")
    parts: dict[str, list[str]] = {}
    for item in header.split(","):
        k, _, v = item.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        ts = int(parts.get("t", [""])[0])
    except ValueError:
        raise SignatureError("horodatage illisible")
    if abs((at or time.time()) - ts) > TOLERANCE_S:
        raise SignatureError("événement trop ancien")
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, sig) for sig in parts.get("v1", [])):
        raise SignatureError("signature invalide")
    try:
        return json.loads(payload)
    except ValueError:
        raise SignatureError("corps illisible")


def sign(payload: bytes, secret: str, at: int | None = None) -> str:
    """En-tête `Stripe-Signature` (tests)."""
    ts = int(at or time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def _user_by(db: DB, sub_id: str | None = None, customer: str | None = None):
    for col, val in (("stripe_sub", sub_id), ("stripe_customer", customer)):
        if val:
            row = db.conn.execute(f"SELECT * FROM users WHERE {col} = ?", (val,)).fetchone()
            if row:
                return row
    return None


def first_time(db: DB, event: dict) -> bool:
    """Vrai la première fois qu'on voit cet événement (insertion atomique)."""
    db.conn.executescript(SCHEMA)
    with db.tx() as c:
        cur = c.execute("INSERT OR IGNORE INTO stripe_events(id, type, received_at) VALUES (?,?,?)",
                        (str(event.get("id")), str(event.get("type")), now()))
        return cur.rowcount == 1


def _note(db: DB, event_id: str, result: str) -> None:
    with db.tx() as c:
        c.execute("UPDATE stripe_events SET result=? WHERE id=?", (result[:200], event_id))


def handle(db: DB, event: dict, on_checkout: Callable[[Any, str], Any],
           notify_user: Callable[[int, str, str], Any] | None = None,
           alert_admin: Callable[[str, str], Any] | None = None) -> str:
    """Traite un événement vérifié. Renvoie un court résultat (journal, réponse au webhook)."""
    etype, obj = event.get("type", ""), (event.get("data") or {}).get("object") or {}
    if etype not in HANDLED:
        return "ignoré"
    if not first_time(db, event):
        return "doublon"
    result = "rien à faire"
    try:
        if etype == "checkout.session.completed":
            ref = str(obj.get("client_reference_id") or "")
            user = db.user(int(ref)) if ref.isdigit() else None
            if user and obj.get("mode") == "subscription":
                on_checkout(user, obj["id"])  # relit la session chez Stripe, active, annonce
                result = f"abonnement activé (compte {user['id']})"
        elif etype.startswith("customer.subscription."):
            user = _user_by(db, obj.get("id"), obj.get("customer"))
            if user:
                sub = billing.stripe_request("GET", f"/subscriptions/{obj['id']}")
                if user["stripe_sub"] in (None, "", sub["id"]) or sub.get("status") in ("active", "trialing"):
                    billing.apply_subscription(db, user["id"], sub)
                    result = f"abonnement {sub.get('status')} (compte {user['id']})"
        elif etype == "invoice.payment_failed":
            user = _user_by(db, obj.get("subscription"), obj.get("customer"))
            if user:
                if user["stripe_sub"]:
                    billing.sync_user(db, user)
                if notify_user:
                    notify_user(user["id"], "💳 Paiement refusé",
                                "Votre dernier paiement Clipper n'est pas passé : mettez à jour votre carte dans Compte.")
                if alert_admin:
                    alert_admin("💳 Paiement refusé", f"Le paiement du compte {user['id']} a échoué.")
                result = f"paiement refusé (compte {user['id']})"
        elif etype == "invoice.paid":
            user = _user_by(db, obj.get("subscription"), obj.get("customer"))
            if user and user["stripe_sub"]:
                billing.sync_user(db, user)
                result = f"paiement reçu (compte {user['id']})"
        elif etype in ("charge.refunded", "charge.dispute.created"):
            user = _user_by(db, customer=obj.get("customer"))
            if alert_admin:
                what = "remboursé" if etype == "charge.refunded" else "contesté"
                who = f" du compte {user['id']}" if user else ""
                alert_admin(f"↩️ Paiement {what}", f"Un paiement{who} a été {what} : "
                            "la commission de l'ambassadeur est annulée au prochain passage.")
            result = "remboursement noté"
    except Exception as exc:  # noqa: BLE001 — l'événement est noté ; la synchro horaire rattrape
        log.error("Webhook Stripe %s (%s) : %s", etype, event.get("id"), exc)
        result = f"erreur : {exc}"
    _note(db, str(event.get("id")), result)
    log.info("Webhook Stripe %s : %s", etype, result)
    return result
