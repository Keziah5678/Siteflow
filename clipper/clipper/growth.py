"""Croissance : offre fondateur, parrainage, ambassadeurs, vitrine d'exemples.

- Offre fondateur : les `growth.founder_seats` premiers abonnés gardent `growth.founder_percent` %
  de remise à vie (`users.founder` = le pourcentage obtenu) (coupon Stripe « clipper_fondateur », durée « forever », appliqué au Checkout).
- Parrainage : chaque client a un lien /r/<code>. Quand un filleul paie son premier abonnement,
  le parrain ET le filleul reçoivent un mois offert : un crédit sur leur solde Stripe, déduit
  automatiquement de leur prochaine facture. Pas de parrainage de soi-même (même appareil, même compte).
- Ambassadeurs (créateurs qui recommandent Clipper) : `users.affiliate_pct` > 0. Ils touchent ce
  pourcentage de chaque paiement réel de leurs filleuls (table `commission_lines`, une ligne par facture
  Stripe payée, voir `ambassador.accrue`). Retraits validés par l'administrateur (`ambassador.py`).
"""

from __future__ import annotations

import secrets
from datetime import datetime, timezone

from . import accounts
from .config import Config
from .db import DB, now
from .log import get_logger

log = get_logger("croissance")

REF_COOKIE = "clipper_ref"
REF_COOKIE_AGE = 60 * 86400
FOUNDER_COUPON = "clipper_fondateur"
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


# --- Offre fondateur ----------------------------------------------------------------------

def founder_percent(cfg: Config) -> float:
    return float(cfg.get("growth.founder_percent", 0) or 0)


def founders_taken(db: DB) -> int:
    return db.conn.execute("SELECT COUNT(*) FROM users WHERE founder > 0").fetchone()[0]


def founder_seats_left(cfg: Config, db: DB) -> int:
    if founder_percent(cfg) <= 0:
        return 0
    return max(0, int(cfg.get("growth.founder_seats", 0) or 0) - founders_taken(db))


def founder_price(cfg: Config, price: float) -> float:
    return round(price * (1 - founder_percent(cfg) / 100), 2)


def founder_coupon(cfg: Config) -> str:
    """Coupon Stripe de l'offre fondateur (créé au premier besoin)."""
    from . import billing

    pct = founder_percent(cfg)
    cid = f"{FOUNDER_COUPON}_{int(pct)}"
    try:
        billing.stripe_request("GET", f"/coupons/{cid}")
    except billing.BillingError:
        billing.stripe_request("POST", "/coupons", {
            "id": cid, "percent_off": pct, "duration": "forever", "name": f"Tarif fondateur -{int(pct)} %"})
        log.info("Coupon Stripe créé : %s", cid)
    return cid


def founder_eligible(cfg: Config, db: DB, user) -> bool:
    """Premier abonnement d'un client, et il reste des places."""
    return not user["is_admin"] and not user["activated_at"] and founder_seats_left(cfg, db) > 0


# --- Parrainage ---------------------------------------------------------------------------

def ref_code(db: DB, user) -> str:
    """Code de parrainage du client (créé au premier besoin)."""
    if user["ref_code"]:
        return user["ref_code"]
    while True:
        code = "".join(secrets.choice(_ALPHABET) for _ in range(6))
        if not db.conn.execute("SELECT 1 FROM users WHERE ref_code=?", (code,)).fetchone():
            break
    db.update_user(user["id"], ref_code=code)
    return code


def referrer_by_code(db: DB, code: str | None):
    if not code:
        return None
    return db.conn.execute("SELECT * FROM users WHERE ref_code=?", (code.strip().lower(),)).fetchone()


def attach_referrer(cfg: Config, db: DB, new_user_id: int, code: str | None, device_token: str | None) -> bool:
    """À l'inscription : relie le nouveau compte à son parrain (sauf parrainage de soi-même)."""
    from . import devices

    referrer = referrer_by_code(db, code)
    if referrer is None or referrer["id"] == new_user_id or referrer["is_admin"]:
        return False
    if device_token and devices.find(db, referrer["id"], device_token):
        log.info("Parrainage ignoré : même appareil que le parrain (compte %s)", referrer["id"])
        return False
    db.update_user(new_user_id, referred_by=referrer["id"])
    return True


def tell_referrer(cfg: Config, db: DB, referrer, title: str, message: str) -> None:
    """Le parrain est prévenu (notification + e-mail) ; une panne d'envoi ne bloque jamais l'inscription."""
    from . import mailer, notify

    url = "/ambassadeurs/espace" if referrer["affiliate_pct"] else "/compte#parrainage"
    try:
        notify.notify(cfg, db, referrer["id"], title, message, url)
    except Exception as exc:  # noqa: BLE001
        log.warning("Notification de parrainage : %s", exc)
    try:
        mailer.referral_news(cfg, referrer, title, message, mailer.site_url() + url)
    except Exception as exc:  # noqa: BLE001
        log.warning("E-mail de parrainage : %s", exc)


def on_signup(cfg: Config, db: DB, new_user_id: int) -> None:
    """Un filleul vient de créer son compte avec le lien : le parrain reçoit la validation."""
    user = db.user(new_user_id)
    referrer = db.user(user["referred_by"]) if user and user["referred_by"] else None
    if referrer is None:
        return
    if referrer["affiliate_pct"]:
        msg = ("Une personne vient de créer son compte Clipper avec votre lien : le parrainage est bien enregistré. "
               "Vous toucherez votre commission à chacun de ses paiements.")
    else:
        msg = ("Une personne vient de créer son compte Clipper avec votre lien : le parrainage est bien enregistré. "
               "Dès qu'elle s'abonne, vous recevez chacun 1 mois offert.")
    tell_referrer(cfg, db, referrer, "✅ Parrainage validé : nouveau filleul inscrit", msg)


def _credit_month(cfg: Config, db: DB, user, kind: str, other_id: int) -> float:
    """Un mois offert : crédit sur le solde Stripe du client, déduit de sa prochaine facture."""
    from . import billing
    from .business import monthly_price

    amount = round(monthly_price(cfg, user), 2)
    if amount <= 0 or not user["stripe_customer"]:
        return 0.0
    billing.stripe_request("POST", f"/customers/{user['stripe_customer']}/balance_transactions", {
        "amount": -int(round(amount * 100)), "currency": "eur",
        "description": "Parrainage Clipper : 1 mois offert" if kind != "filleul" else "Parrainage Clipper : 2e mois offert"})
    with db.tx() as c:
        c.execute("INSERT INTO rewards(user_id, kind, other_id, amount_eur, created_at) VALUES (?,?,?,?,?)",
                  (user["id"], kind, other_id, amount, now()))
    return amount


def on_activated(cfg: Config, db: DB, user) -> None:
    """Premier paiement d'un client : date d'activation, puis mois offerts du parrainage."""
    if not user["activated_at"]:
        db.update_user(user["id"], activated_at=now())
        user = db.user(user["id"])
    if not user["referred_by"] or user["referral_rewarded"] or not cfg.get("growth.referral", True):
        return
    referrer = db.user(user["referred_by"])
    db.update_user(user["id"], referral_rewarded=1)  # avant Stripe : jamais deux fois
    try:
        # 2ᵉ mois offert au filleul, quelle que soit l'offre : crédit = 1 mois de son abonnement, déduit de
        # sa prochaine facture. Facture à 0 € → ni Clipper ni l'ambassadeur ne touchent rien ce mois-là.
        if _credit_month(cfg, db, user, "filleul", referrer["id"] if referrer else 0):
            from . import notify

            notify.notify(cfg, db, user["id"], "🎁 Votre 2ᵉ mois est offert",
                          "Vous vous êtes abonné avec un lien de parrainage : votre prochain mois ne vous sera pas facturé.",
                          "/compte")
    except Exception as exc:  # noqa: BLE001
        log.error("Mois offert au filleul %s : %s", user["id"], exc)
    if referrer is None:
        return
    if referrer["affiliate_pct"]:
        tell_referrer(cfg, db, referrer, "💸 Nouveau filleul abonné !",
                      "Un filleul vient de s'abonner grâce à votre lien : vous touchez votre commission à chacun "
                      "de ses paiements. Son 2ᵉ mois est offert : ce mois-là, il ne paie rien et ne rapporte rien.")
        return  # un ambassadeur touche une commission à la place du mois offert
    if accounts.is_active(referrer):
        try:
            if _credit_month(cfg, db, referrer, "parrain", user["id"]):
                tell_referrer(cfg, db, referrer, "🎁 1 mois offert !",
                              "Un ami s'est abonné grâce à vous : votre prochain mois est offert.")
        except Exception as exc:  # noqa: BLE001
            log.error("Mois offert au parrain %s : %s", referrer["id"], exc)


def referral_stats(db: DB, user) -> dict:
    rows = db.conn.execute("SELECT activated_at, sub_status FROM users WHERE referred_by=?", (user["id"],)).fetchall()
    months = db.conn.execute("SELECT COUNT(*), COALESCE(SUM(amount_eur), 0) FROM rewards WHERE user_id=? AND kind='parrain'",
                             (user["id"],)).fetchone()
    return {"signed_up": len(rows), "subscribed": sum(1 for r in rows if r["activated_at"]),
            "months_offered": months[0], "offered_eur": months[1]}


# --- Ambassadeurs -------------------------------------------------------------------------

def set_ambassador(db: DB, email: str, pct: float) -> None:
    user = db.user_by_email((email or "").strip().lower())
    if user is None:
        raise ValueError("Aucun compte avec cette adresse : la personne doit d'abord créer son compte")
    if user["is_admin"]:
        raise ValueError("L'administrateur ne peut pas être ambassadeur")
    if not 0 <= pct <= 60:
        raise ValueError("Commission entre 0 et 60 %")
    db.update_user(user["id"], affiliate_pct=pct, affiliate_since=user["affiliate_since"] or now())
    ref_code(db, db.user(user["id"]))


def accrue_commissions(cfg: Config, db: DB, at: datetime | None = None) -> int:
    """Commissions des ambassadeurs : une par paiement réel d'un filleul (voir `ambassador.accrue`)."""
    from . import ambassador

    return ambassador.accrue(cfg, db, at)


def ambassador_stats(db: DB, user_id: int, at: datetime | None = None) -> dict:
    month = (at or datetime.now(timezone.utc)).strftime("%Y-%m")
    one = lambda q, *a: db.conn.execute(q, a).fetchone()[0]  # noqa: E731
    earned = one("SELECT COALESCE(SUM(amount_eur), 0) FROM commission_lines WHERE ambassador_id=? AND status='ok'",
                 user_id)
    this_month = one("SELECT COALESCE(SUM(amount_eur), 0) FROM commission_lines WHERE ambassador_id=? AND status='ok'"
                     " AND substr(paid_at, 1, 7)=?", user_id, month)
    paid = one("SELECT COALESCE(SUM(amount_eur), 0) FROM payouts WHERE ambassador_id=?", user_id)
    return {"earned": round(earned, 2), "this_month": round(this_month, 2), "paid": round(paid, 2),
            "due": round(earned - paid, 2)}


def ambassadors(db: DB) -> list[dict]:
    rows = db.conn.execute("SELECT * FROM users WHERE affiliate_pct > 0 ORDER BY email").fetchall()
    out = []
    for u in rows:
        st = ambassador_stats(db, u["id"])
        st.update({"id": u["id"], "email": u["email"], "pct": u["affiliate_pct"],
                   "referees": db.conn.execute("SELECT COUNT(*) FROM users WHERE referred_by=? AND activated_at IS NOT NULL",
                                               (u["id"],)).fetchone()[0]})
        out.append(st)
    return out


def record_payout(db: DB, ambassador_id: int, amount: float) -> None:
    if amount <= 0:
        raise ValueError("Montant invalide")
    with db.tx() as c:
        c.execute("INSERT INTO payouts(ambassador_id, amount_eur, created_at) VALUES (?,?,?)",
                  (ambassador_id, round(amount, 2), now()))


def summary(cfg: Config, db: DB) -> dict:
    """Tableau de croissance de l'administrateur."""
    one = lambda q, *a: db.conn.execute(q, a).fetchone()[0]  # noqa: E731
    ambs = ambassadors(db)
    return {
        "founder_percent": founder_percent(cfg), "founders": founders_taken(db),
        "founder_seats": int(cfg.get("growth.founder_seats", 0) or 0), "seats_left": founder_seats_left(cfg, db),
        "referred_signups": one("SELECT COUNT(*) FROM users WHERE referred_by IS NOT NULL"),
        "referred_subs": one("SELECT COUNT(*) FROM users WHERE referred_by IS NOT NULL AND activated_at IS NOT NULL"),
        "months_offered": one("SELECT COUNT(*) FROM rewards"),
        "offered_eur": round(one("SELECT COALESCE(SUM(amount_eur), 0) FROM rewards"), 2),
        "ambassadors": ambs, "commissions_due": round(sum(a["due"] for a in ambs), 2),
    }


# --- Vitrine ------------------------------------------------------------------------------

def featured_clips(db: DB, limit: int = 6) -> list:
    return db.conn.execute(
        "SELECT c.*, v.format AS fmt FROM clips c JOIN videos v ON v.id = c.video_id"
        " WHERE c.featured=1 AND c.clip_path IS NOT NULL ORDER BY c.score DESC LIMIT ?", (limit,)).fetchall()
