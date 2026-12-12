"""Pilotage du business (administrateur) : abonnés, revenu mensuel, coûts réels et marge.

Revenu mensuel récurrent (MRR) = somme des abonnements actifs ramenés au mois (annuel / 12),
en TTC (prix affichés), et en HT avec le taux de TVA réglé (0 % en franchise de TVA).
Coûts variables = table `costs` (IA + transcription, en dollars, convertis en euros) ;
coûts fixes = hébergement + proxy (réglables) ; frais Stripe estimés par paiement.
"""

from __future__ import annotations

from datetime import datetime, timezone

from . import accounts
from .config import Config
from .db import DB


def settings(cfg: Config) -> dict:
    return {
        "usd_eur": float(cfg.get("business.usd_eur", 0.92)),
        "vat_pct": float(cfg.get("business.vat_pct", 0)),          # 0 = franchise de TVA (micro-entreprise)
        "hosting_eur": float(cfg.get("business.hosting_eur", 5)),   # Railway
        "proxy_eur": float(cfg.get("business.proxy_eur", 0)),       # proxy résidentiel
        "stripe_pct": float(cfg.get("business.stripe_pct", 1.5)),
        "stripe_fixed_eur": float(cfg.get("business.stripe_fixed_eur", 0.25)),
    }


def monthly_price(cfg: Config, user) -> float:
    """Ce que rapporte un abonné par mois (TTC)."""
    if user["billing"] == accounts.GIFT:
        return 0.0  # abonnement offert par l'équipe : ne rapporte rien
    plan = accounts.plans(cfg).get(user["plan"] or "", {})
    price = float(plan.get("yearly", 0)) / 12 if user["billing"] == "year" else float(plan.get("monthly", 0))
    founder = user["founder"] if "founder" in user.keys() else 0
    return price * (1 - float(founder or 0) / 100)  # tarif fondateur : remise à vie


def costs_by_user(db: DB, since: str) -> dict[int | None, float]:
    """Coûts IA + transcription (en dollars) depuis `since`, par propriétaire de la vidéo."""
    rows = db.conn.execute(
        "SELECT v.user_id AS uid, COALESCE(SUM(c.amount_usd), 0) AS total FROM costs c"
        " LEFT JOIN videos v ON v.id = c.video_id WHERE c.created_at >= ? GROUP BY v.user_id", (since,)).fetchall()
    return {r["uid"]: r["total"] for r in rows}


def summary(cfg: Config, db: DB, at: datetime | None = None) -> dict:
    at = at or datetime.now(timezone.utc)
    s = settings(cfg)
    since = accounts.month_start()
    users = [u for u in db.users() if not u["is_admin"]]
    active = [u for u in users if accounts.is_active(u)]
    costs = costs_by_user(db, since)
    plans = accounts.plans(cfg)

    mrr_ttc = sum(monthly_price(cfg, u) for u in active)
    mrr_ht = mrr_ttc / (1 + s["vat_pct"] / 100)
    # Frais Stripe : un paiement par mois pour les mensuels, ramené au mois pour les annuels
    stripe_fees = sum(monthly_price(cfg, u) * s["stripe_pct"] / 100
                      + (s["stripe_fixed_eur"] if u["billing"] != "year" else s["stripe_fixed_eur"] / 12)
                      for u in active)
    variable = sum(costs.values()) * s["usd_eur"]
    fixed = s["hosting_eur"] + s["proxy_eur"]
    total_costs = variable + fixed + stripe_fees
    margin = mrr_ht - total_costs

    clients = []
    for u in users:
        revenue = monthly_price(cfg, u) / (1 + s["vat_pct"] / 100) if accounts.is_active(u) else 0.0
        cost = costs.get(u["id"], 0.0) * s["usd_eur"]
        clients.append({
            "email": u["email"], "plan": (plans.get(u["plan"] or "", {}) or {}).get("name", "—"),
            "billing": {"month": "mensuel", "year": "annuel"}.get(u["billing"] or "", ""),
            "active": accounts.is_active(u), "cancel": bool(u["cancel_at_end"]),
            "revenue": revenue, "cost": cost, "margin": revenue - cost,
            "credits": accounts.used_credits(cfg, db, u["id"]),
            "credits_limit": accounts.limit_credits(cfg, u) if accounts.is_active(u) else 0,
            "created": u["created_at"],
        })
    clients.sort(key=lambda c: (not c["active"], -c["revenue"], c["email"]))
    by_plan = {}
    for key, p in plans.items():
        n = sum(1 for u in active if u["plan"] == key)
        by_plan[key] = {"name": p.get("name", key), "n": n, "mrr": sum(monthly_price(cfg, u) for u in active if u["plan"] == key)}
    return {
        "settings": s, "active": len(active), "accounts": len(users),
        "new_month": sum(1 for u in users if (u["created_at"] or "") >= since),
        "cancelling": sum(1 for u in active if u["cancel_at_end"]),
        "mrr_ttc": mrr_ttc, "mrr_ht": mrr_ht, "arr_ttc": mrr_ttc * 12,
        "variable": variable, "fixed": fixed, "stripe_fees": stripe_fees, "total_costs": total_costs,
        "admin_cost": costs.get(None, 0.0) * s["usd_eur"],
        "margin": margin, "margin_pct": (100 * margin / mrr_ht) if mrr_ht else None,
        "by_plan": by_plan, "clients": clients,
        "break_even": _break_even(cfg, fixed),
    }


def _break_even(cfg: Config, fixed: float) -> int:
    """Nombre d'abonnés à la plus petite offre pour couvrir les coûts fixes."""
    plans = accounts.plans(cfg)
    cheapest = min((float(p.get("monthly", 0)) for p in plans.values()), default=0)
    if cheapest <= 0:
        return 0
    n = 0
    while n * cheapest < fixed and n < 1000:
        n += 1
    return max(n, 1)
