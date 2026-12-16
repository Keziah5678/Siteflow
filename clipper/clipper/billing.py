"""Paiements Stripe : abonnements mensuels ou annuels, sans webhook.

- Les produits et prix sont créés au premier besoin et retrouvés par leur `lookup_key`
  (clipper_<offre>_<month|year>) : la même code marche avec une clé de test ou de production.
- Le paiement passe par Stripe Checkout ; au retour, la session est relue pour activer le compte.
- Le planificateur resynchronise les abonnements toutes les heures (résiliation, impayé…).
- Le client gère sa carte, ses factures et sa résiliation dans le portail Stripe.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import httpx

from .config import Config
from .db import DB
from .log import get_logger

log = get_logger("paiement")
API = "https://api.stripe.com/v1"
INTERVALS = {"month": "monthly", "year": "yearly"}


class BillingError(Exception):
    """Erreur de paiement à afficher telle quelle au client."""


class StripeKeyError(BillingError):
    """Clé Stripe refusée (mauvaise clé, clé révoquée) : plus aucun paiement possible."""


KEY_DOWN_MSG = ("Le paiement en ligne est momentanément indisponible. L'équipe est prévenue : "
                "réessayez un peu plus tard, ou écrivez à l'assistant.")


def key() -> str | None:
    return os.environ.get("STRIPE_SECRET_KEY", "").strip() or None


def enabled() -> bool:
    return key() is not None


def _flatten(data: dict[str, Any], prefix: str = "") -> list[tuple[str, str]]:
    """Encodage « formulaire » de Stripe : a[b][0][c]=valeur."""
    out: list[tuple[str, str]] = []
    for k, v in data.items():
        name = f"{prefix}[{k}]" if prefix else str(k)
        if isinstance(v, dict):
            out += _flatten(v, name)
        elif isinstance(v, (list, tuple)):
            for i, item in enumerate(v):
                if isinstance(item, dict):
                    out += _flatten(item, f"{name}[{i}]")
                else:
                    out.append((f"{name}[{i}]", str(item)))
        elif isinstance(v, bool):
            out.append((name, "true" if v else "false"))
        elif v is not None:
            out.append((name, str(v)))
    return out


def stripe_request(method: str, path: str, data: dict | None = None) -> dict:
    """Appel à l'API Stripe (remplacé dans les tests)."""
    if not enabled():
        raise BillingError("Les paiements ne sont pas encore activés (clé Stripe absente)")
    params = _flatten(data or {})
    from urllib.parse import urlencode

    body_txt = urlencode(params)
    if method == "GET":
        r = httpx.request(method, API + path + (f"?{body_txt}" if body_txt else ""), auth=(key(), ""), timeout=30)
    else:
        r = httpx.request(method, API + path, auth=(key(), ""), timeout=30, content=body_txt,
                          headers={"Content-Type": "application/x-www-form-urlencoded"})
    body = r.json()
    if r.status_code >= 400:
        message = (body.get("error") or {}).get("message", r.text[:200])
        log.error("Stripe %s %s : %s", method, path, message)
        if r.status_code == 401 or "invalid api key" in message.lower():
            # Jamais le détail (préfixe de clé) au client : un message clair, l'admin est alerté.
            raise StripeKeyError(KEY_DOWN_MSG)
        raise BillingError(f"Stripe : {message}")
    return body


def check_key(value: str | None = None) -> str:
    """Vérifie une clé secrète Stripe (celle donnée, sinon celle enregistrée). Renvoie le mode
    (« réel » ou « test ») ; lève BillingError avec un message clair sinon. Jamais la clé dans le message."""
    value = (value if value is not None else key() or "").strip()
    if not value:
        raise BillingError("Aucune clé Stripe enregistrée")
    if not (value.startswith("sk_") or value.startswith("rk_")):
        raise BillingError("Ce n'est pas la clé secrète : sur dashboard.stripe.com/apikeys, ligne « Clé secrète », "
                           "touchez « Révéler » et copiez la clé qui commence par sk_live_")
    r = httpx.get(API + "/balance", auth=(value, ""), timeout=20)
    if r.status_code in (401, 403):
        raise BillingError("Stripe refuse cette clé : recopiez la clé secrète sk_live_… en entier")
    if r.status_code >= 400:
        raise BillingError(f"Stripe ne répond pas correctement (code {r.status_code}), réessayez")
    return "réel" if r.json().get("livemode") else "test"


# --- Catalogue -------------------------------------------------------------------------

_prices: dict[str, str] = {}
_products: dict[str, dict[str, list[str]]] = {}  # produit Stripe → prix (pour changer d'offre)


def lookup_key(plan: str, interval: str) -> str:
    return f"clipper_{plan}_{interval}"


def price_id(cfg: Config, plan: str, interval: str) -> str:
    """Prix Stripe d'une offre (créé s'il n'existe pas, recréé si le montant a changé)."""
    plans = cfg.get("plans", {}) or {}
    if plan not in plans or interval not in INTERVALS:
        raise BillingError("Offre inconnue")
    amount = int(round(float(plans[plan][INTERVALS[interval]]) * 100))
    lk = lookup_key(plan, interval)
    cache_key = f"{lk}:{amount}"
    if cache_key in _prices:
        return _prices[cache_key]
    found = stripe_request("GET", "/prices", {"lookup_keys": [lk], "active": True, "limit": 1})["data"]
    if found and found[0]["unit_amount"] == amount:
        _prices[cache_key] = found[0]["id"]
        _products.setdefault(found[0]["product"], []).append(found[0]["id"])
        return found[0]["id"]
    products = stripe_request("GET", "/products/search", {"query": f"metadata['clipper_plan']:'{plan}'"})["data"]
    if products:
        product = products[0]["id"]
    else:
        product = stripe_request("POST", "/products", {
            "name": f"Clipper {plans[plan]['name']}", "metadata": {"clipper_plan": plan},
            "description": f"{plans[plan].get('hours')} h de vidéo traitées par mois",
        })["id"]
    price = stripe_request("POST", "/prices", {
        "product": product, "currency": "eur", "unit_amount": amount,
        "recurring": {"interval": interval}, "lookup_key": lk, "transfer_lookup_key": True,
        "tax_behavior": "inclusive", "metadata": {"clipper_plan": plan},
    })
    log.info("Prix Stripe créé : %s (%.2f €/%s)", lk, amount / 100, interval)
    _prices[cache_key] = price["id"]
    _products.setdefault(product, []).append(price["id"])
    return price["id"]


# --- Parcours client -------------------------------------------------------------------

def checkout_url(cfg: Config, db: DB, user, plan: str, interval: str, base: str) -> str:
    data: dict[str, Any] = {
        "mode": "subscription",
        "line_items": [{"price": price_id(cfg, plan, interval), "quantity": 1}],
        "client_reference_id": str(user["id"]),
        "success_url": f"{base}/bienvenue?session={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{base}/compte?annule=1",
        "allow_promotion_codes": True,
        "locale": "fr",
        "subscription_data": {"metadata": {"clipper_user": str(user["id"]), "clipper_plan": plan}},
        "metadata": {"clipper_user": str(user["id"])},
    }
    from . import growth

    if growth.founder_eligible(cfg, db, user):
        # Offre fondateur : remise à vie (un seul bon de réduction possible au Checkout).
        data["discounts"] = [{"coupon": growth.founder_coupon(cfg)}]
        data.pop("allow_promotion_codes")
        data["metadata"]["clipper_founder"] = str(int(growth.founder_percent(cfg)))
    if user["stripe_customer"]:
        data["customer"] = user["stripe_customer"]
    else:
        data["customer_email"] = user["email"]
    return stripe_request("POST", "/checkout/sessions", data)["url"]


def _period_end(sub: dict) -> str | None:
    ts = sub.get("current_period_end")
    if ts is None:  # versions récentes de l'API : la période est portée par chaque ligne
        items = (sub.get("items") or {}).get("data") or []
        ts = max((i.get("current_period_end") or 0 for i in items), default=0) or None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds") if ts else None


def _plan_of(sub: dict) -> tuple[str | None, str | None]:
    items = (sub.get("items") or {}).get("data") or []
    if not items:
        return None, None
    price = items[0].get("price") or {}
    lk = price.get("lookup_key") or ""
    plan = (price.get("metadata") or {}).get("clipper_plan") or (lk.split("_")[1] if lk.count("_") >= 2 else None)
    return plan, (price.get("recurring") or {}).get("interval")


def apply_subscription(db: DB, user_id: int, sub: dict) -> None:
    plan, interval = _plan_of(sub)
    db.update_user(user_id, stripe_sub=sub["id"], stripe_customer=sub.get("customer"),
                   sub_status=sub.get("status"), period_end=_period_end(sub),
                   plan=plan, billing=interval, cancel_at_end=int(bool(sub.get("cancel_at_period_end"))))


def confirm_checkout(db: DB, user, session_id: str) -> bool:
    """Retour de Stripe Checkout : active l'abonnement si la session appartient bien au client."""
    session = stripe_request("GET", f"/checkout/sessions/{session_id}", {"expand": ["subscription"]})
    if session.get("client_reference_id") != str(user["id"]):
        raise BillingError("Cette session de paiement ne correspond pas à votre compte")
    sub = session.get("subscription")
    if not isinstance(sub, dict):
        return False
    apply_subscription(db, user["id"], sub)
    founder = (session.get("metadata") or {}).get("clipper_founder")
    if founder and founder.isdigit() and not user["founder"]:
        db.update_user(user["id"], founder=int(founder))
    log.info("Abonnement activé pour le compte %s", user["id"])
    return True


def recover_checkouts(db: DB, days: int = 3) -> list[int]:
    """Paiements faits sans retour sur Clipper (page fermée après Stripe) : la session de paiement
    terminée est retrouvée par `client_reference_id` et l'abonnement activé. Renvoie les comptes activés."""
    import time

    if not enabled():
        return []
    sessions = stripe_request("GET", "/checkout/sessions", {
        "status": "complete", "limit": 100, "created[gte]": int(time.time()) - days * 86400}).get("data", [])
    done = []
    for s in sessions:
        ref = s.get("client_reference_id") or ""
        if s.get("mode") != "subscription" or not ref.isdigit():
            continue
        user = db.user(int(ref))
        if user is None or user["stripe_sub"]:
            continue
        try:
            if confirm_checkout(db, user, s["id"]):
                done.append(user["id"])
        except Exception as exc:  # noqa: BLE001
            log.warning("Paiement à rattacher au compte %s : %s", ref, exc)
    return done


def sync_user(db: DB, user) -> None:
    if user["stripe_sub"]:
        apply_subscription(db, user["id"], stripe_request("GET", f"/subscriptions/{user['stripe_sub']}"))


def sync_all(db: DB) -> None:
    """Planificateur : relit les abonnements (résiliations, impayés, renouvellements)."""
    if not enabled():
        return
    for user in db.users():
        if user["stripe_sub"]:
            try:
                sync_user(db, user)
            except Exception as exc:  # noqa: BLE001 — un compte en erreur ne bloque pas les autres
                log.warning("Synchronisation Stripe du compte %s : %s", user["id"], exc)


def portal_url(db: DB, user, base: str, cfg: Config | None = None) -> str:
    if not user["stripe_customer"]:
        raise BillingError("Aucun abonnement à gérer pour l'instant")
    data = {"customer": user["stripe_customer"], "return_url": f"{base}/compte", "locale": "fr"}
    try:
        return stripe_request("POST", "/billing_portal/sessions", data)["url"]
    except BillingError as exc:
        if "configuration" not in str(exc).lower():
            raise
    # Premier usage : le portail client n'est pas encore configuré sur le compte Stripe.
    features: dict[str, Any] = {
        "invoice_history": {"enabled": True}, "payment_method_update": {"enabled": True},
        "subscription_cancel": {"enabled": True, "mode": "at_period_end"},
        "customer_update": {"enabled": True, "allowed_updates": ["email", "address", "tax_id"]},
    }
    if cfg is not None:
        for plan in cfg.get("plans", {}) or {}:
            for interval in INTERVALS:
                price_id(cfg, plan, interval)
        features["subscription_update"] = {
            "enabled": True, "default_allowed_updates": ["price"], "proration_behavior": "create_prorations",
            "products": [{"product": prod, "prices": sorted(set(prices))} for prod, prices in _products.items()],
        }
    stripe_request("POST", "/billing_portal/configurations", {
        "features": features, "default_return_url": f"{base}/compte",
    })
    return stripe_request("POST", "/billing_portal/sessions", data)["url"]
