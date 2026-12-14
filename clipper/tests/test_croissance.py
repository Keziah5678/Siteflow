"""Croissance : offre fondateur, parrainage (1 mois offert à chacun), ambassadeurs, vitrine, SEO."""

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from clipper import accounts, billing, growth
from clipper.business import monthly_price
from clipper.web import app as webapp
from tests.test_saas import FakeStripe

IPHONE = {"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Safari/604.1"}
ANDROID = {"user-agent": "Mozilla/5.0 (Linux; Android 14) Chrome/120.0 Mobile Safari/537.36"}


class Stripe(FakeStripe):
    """Stripe simulé qui renvoie, au retour du paiement, les métadonnées de la dernière session créée."""

    def __init__(self):
        super().__init__()
        self.meta, self.customers = {}, {}
        self.invoices, self.charges = {}, {}  # factures payées et paiements, par client Stripe

    def __call__(self, method, path, data=None):
        if path == "/invoices":
            self.calls.append((method, path, data or {}))
            return {"data": self.invoices.get(data["customer"], [])}
        if path == "/charges":
            self.calls.append((method, path, data or {}))
            return {"data": self.charges.get(data["customer"], [])}
        if path == "/checkout/sessions":
            self.meta = (data or {}).get("metadata", {})
            self.user_id = self.meta.get("clipper_user")
        out = super().__call__(method, path, data)
        if path.startswith("/checkout/sessions/"):
            out["metadata"] = self.meta
            out["subscription"]["customer"] = f"cus_{self.user_id}"
            out["subscription"]["items"]["data"][0]["price"]["lookup_key"] = "clipper_clipper_month"
            out["subscription"]["items"]["data"][0]["price"]["recurring"] = {"interval": "month"}
        return out

    def credits(self):
        return [(p.split("/")[2], d["amount"]) for m, p, d in self.calls if p.endswith("/balance_transactions")]


@pytest.fixture
def stripe(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    fake = Stripe()
    monkeypatch.setattr(billing, "stripe_request", fake)
    billing._prices.clear()
    return fake


@pytest.fixture
def site(cfg, monkeypatch):
    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, *a: True)
    return webapp.create_app(cfg)


def device(site, ua=IPHONE):
    return TestClient(site, base_url="https://testserver", headers=ua)


def subscribe(c, db, email):
    c.post("/inscription", data={"email": email, "password": "motdepasse1", "cgv": "1"}, follow_redirects=False)
    c.post("/api/checkout", json={"plan": "clipper", "interval": "month"})
    c.get("/compte?session=cs_test_1")
    return db.user_by_email(email)


def test_offre_fondateur(site, cfg, db, stripe):
    cfg.save_override("growth.founder_seats", 1)
    page = device(site).get("/").text
    assert "-30 % à vie" in page and "plus que <strong>1</strong> place" in page and "34,30 €" in page
    first = subscribe(device(site), db, "un@exemple.fr")
    session = [d for m, p, d in stripe.calls if p == "/checkout/sessions"][-1]
    assert session["discounts"] == [{"coupon": "clipper_fondateur_30"}] and "allow_promotion_codes" not in session
    assert first["founder"] == 30 and monthly_price(cfg, first) == pytest.approx(49 * 0.7)
    # Plus de place : prix normal, codes promo permis.
    second = subscribe(device(site, ANDROID), db, "deux@exemple.fr")
    session = [d for m, p, d in stripe.calls if p == "/checkout/sessions"][-1]
    assert "discounts" not in session and session["allow_promotion_codes"] is True and second["founder"] == 0
    assert "Offre de lancement" not in device(site).get("/").text


def test_parrainage_un_mois_offert_a_chacun(site, cfg, db, stripe, monkeypatch):
    from clipper import mailer, notify
    told = []
    monkeypatch.setattr(notify, "notify", lambda cfg, db, uid, title, body, url="/": told.append((uid, title)) or 1)
    monkeypatch.setattr(mailer, "referral_news", lambda cfg, user, title, msg, url: told.append((user["email"], title)) or True)
    cfg.save_override("growth.founder_percent", 0)
    phone = device(site)
    parrain = subscribe(phone, db, "parrain@exemple.fr")
    code = growth.ref_code(db, parrain)
    ami = device(site, ANDROID)
    r = ami.get(f"/r/{code}", follow_redirects=False)
    assert r.headers["location"].startswith("/?invitation=1")
    assert "Un ami vous invite" in ami.get("/").text
    filleul = subscribe(ami, db, "ami@exemple.fr")
    assert filleul["referred_by"] == parrain["id"] and filleul["referral_rewarded"] == 1
    # Le parrain reçoit la validation à l'inscription du filleul, puis à son abonnement (notification + e-mail).
    assert (parrain["id"], "✅ Parrainage validé : nouveau filleul inscrit") in told
    assert ("parrain@exemple.fr", "✅ Parrainage validé : nouveau filleul inscrit") in told
    assert ("parrain@exemple.fr", "🎁 1 mois offert !") in told
    assert sorted(stripe.credits()) == sorted([(f"cus_{parrain['id']}", -4900), (f"cus_{filleul['id']}", -4900)])
    assert growth.referral_stats(db, parrain) == {"signed_up": 1, "subscribed": 1, "months_offered": 1, "offered_eur": 49.0}
    # Un retour de paiement rejoué ne donne rien de plus.
    ami.get("/compte?session=cs_test_1")
    assert len(stripe.credits()) == 2
    page = phone.get("/compte").text
    assert "Parrainez vos amis" in page and f"/r/{code}" in page


def test_pas_de_parrainage_de_soi_meme(site, cfg, db, stripe):
    phone = device(site)
    parrain = subscribe(phone, db, "moi@exemple.fr")
    code = growth.ref_code(db, parrain)
    phone.get("/logout")
    phone.get(f"/r/{code}")
    second = subscribe(phone, db, "moi2@exemple.fr")  # même téléphone
    assert second["referred_by"] is None and stripe.credits() == []
    assert device(site).get("/r/inconnu", follow_redirects=False).cookies.get(growth.REF_COOKIE) is None


def test_ambassadeur_commissions(site, cfg, db, stripe):
    cfg.save_override("growth.founder_percent", 0)
    amb_device = device(site)
    amb_device.post("/inscription", data={"email": "influ@exemple.fr", "password": "motdepasse1", "cgv": "1"},
                    follow_redirects=False)
    admin = device(site, ANDROID)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    assert admin.post("/api/admin/ambassador", json={"email": "personne@exemple.fr", "pct": 25}).status_code == 400
    assert admin.post("/api/admin/ambassador", json={"email": "influ@exemple.fr", "pct": 25}).status_code == 200
    amb = db.user_by_email("influ@exemple.fr")
    fan = device(site, ANDROID)
    fan.get(f"/r/{amb['ref_code']}")
    filleul = subscribe(fan, db, "fan@exemple.fr")
    # Le filleul a son mois offert, l'ambassadeur (pas abonné) touche une commission à la place.
    assert stripe.credits() == [(f"cus_{filleul['id']}", -4900)]
    # Commission sur chaque paiement réel (facture Stripe payée) ; rien sur un mois offert (0 €).
    cus, ts = f"cus_{filleul['id']}", int(datetime.now(timezone.utc).timestamp())
    stripe.invoices[cus] = [
        {"id": "in_1", "customer": cus, "amount_paid": 4900, "currency": "eur", "status_transitions": {"paid_at": ts}},
        {"id": "in_2", "customer": cus, "amount_paid": 0, "currency": "eur", "status_transitions": {"paid_at": ts}}]
    assert growth.accrue_commissions(cfg, db) == 1
    assert growth.accrue_commissions(cfg, db) == 0  # une facture n'est jamais comptée deux fois
    st = growth.ambassador_stats(db, amb["id"])
    assert st == {"earned": 12.25, "this_month": 12.25, "paid": 0, "due": 12.25}
    assert "12,25 €" in admin.get("/resultats").text
    assert admin.post("/api/admin/payout", json={"user_id": amb["id"], "amount": "12,25"}).status_code == 200
    assert growth.ambassador_stats(db, amb["id"])["due"] == 0
    assert "Programme ambassadeur" in amb_device.get("/compte").text
    assert fan.post("/api/admin/payout", json={"user_id": amb["id"], "amount": 5}).status_code == 403


def test_vitrine_et_pages_publiques(site, cfg, db, tmp_path):
    visitor = device(site)
    assert "Des clips faits avec Clipper" not in visitor.get("/").text  # rien en vitrine : section absente
    db.add_video("admin01", "fichier:a.mp4", None, "A", 600)
    db.save_candidates("admin01", [{"start": 1.0, "end": 40.0, "score": 90, "topic": "Sujet fort", "reason": "r"}])
    clip = db.clips("admin01")[0]
    f = tmp_path / "clip.mp4"
    f.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    db.update_clip(clip["id"], clip_path=str(f), title="Pourquoi l'Ethereum s'envole")
    assert visitor.get(f"/exemples/{clip['id']}.mp4").status_code == 404  # pas en vitrine
    admin = device(site, ANDROID)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    assert admin.post(f"/api/clip/{clip['id']}/featured", json={"featured": True}).status_code == 200
    assert visitor.get(f"/exemples/{clip['id']}.mp4").status_code == 200
    page = visitor.get("/").text
    assert "Des clips faits avec Clipper" in page and "Pourquoi l&#39;Ethereum s&#39;envole" in page
    assert visitor.post(f"/api/clip/{clip['id']}/featured", json={"featured": False}).status_code in (401, 403)
    assert "25 %" in visitor.get("/ambassadeurs").text
    assert "Sitemap:" in visitor.get("/robots.txt").text
    assert "<loc>https://testserver/ambassadeurs</loc>" in visitor.get("/sitemap.xml").text


def test_deuxieme_mois_offert_meme_sans_retour_sur_clipper(site, cfg, db, stripe, monkeypatch):
    """14/12/2026 : le filleul d'un ambassadeur a son 2ᵉ mois offert quelle que soit l'offre, même s'il ferme
    la page après le paiement Stripe (rattrapage au passage horaire). Facture à 0 € → aucune commission."""
    from clipper import maintenance, notify
    told = []
    monkeypatch.setattr(notify, "notify", lambda cfg, db, uid, title, body, url="/": told.append((uid, title)) or 1)
    cfg.save_override("growth.founder_percent", 0)
    amb_device = device(site)
    amb_device.post("/inscription", data={"email": "influ@exemple.fr", "password": "motdepasse1", "cgv": "1"},
                    follow_redirects=False)
    amb = db.user_by_email("influ@exemple.fr")
    growth.set_ambassador(db, amb["email"], 25)
    amb = db.user(amb["id"])
    fan = device(site, ANDROID)
    fan.get(f"/r/{amb['ref_code']}")
    page = fan.get("/inscription?offre=essentiel").text
    assert "2ᵉ mois est offert" in page
    fan.post("/inscription", data={"email": "fan@exemple.fr", "password": "motdepasse1", "cgv": "1"},
             follow_redirects=False)
    fan.post("/api/checkout", json={"plan": "clipper", "interval": "month"})
    filleul = db.user_by_email("fan@exemple.fr")
    assert filleul["referred_by"] == amb["id"] and not filleul["stripe_sub"]
    # Il a payé mais n'est jamais revenu sur Clipper : la session terminée est retrouvée.
    real = stripe.__call__

    def with_list(method, path, data=None):
        if path == "/checkout/sessions" and method == "GET":
            return {"data": [{"id": "cs_test_1", "mode": "subscription", "client_reference_id": str(filleul["id"])}]}
        return real(method, path, data)
    monkeypatch.setattr(billing, "stripe_request", with_list)
    maintenance.activations(cfg, db)
    filleul = db.user(filleul["id"])
    assert accounts.is_active(filleul) and filleul["referral_rewarded"] == 1
    assert stripe.credits() == [(f"cus_{filleul['id']}", -4900)]
    assert (filleul["id"], "🎁 Votre 2ᵉ mois est offert") in told
    maintenance.activations(cfg, db)
    assert len(stripe.credits()) == 1  # jamais deux fois
