"""Robot des ambassadeurs : preuve du compte par un code en bio, décision, IBAN chiffré, retraits validés."""

from datetime import datetime, timedelta, timezone

import pytest

from clipper import accounts, ambassador, growth, notify
from tests.test_croissance import ANDROID, device, site, stripe, subscribe  # noqa: F401 — fixtures

IBAN = "FR7630006000011234567890189"


@pytest.fixture
def alerts(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "notify", lambda cfg, db, uid, title, body, url="/": sent.append((uid, title, body)) or 1)
    return sent


@pytest.fixture
def profile(monkeypatch):
    """Profil TikTok / YouTube simulé : modifiable par le test."""
    state = {"exists": True, "id": "6801", "name": "Influ", "bio": "", "followers": 5000, "videos": 40}

    def fetch(cfg, db, handle):
        if state.get("down"):
            raise ambassador.ProfileUnavailable("bloqué")
        return dict(state)

    monkeypatch.setattr(ambassador, "FETCHERS", {"tiktok": fetch, "youtube": fetch})
    return state


def candidate(site, db, email="influ@exemple.fr"):
    c = device(site)
    r = c.post("/inscription?ambassadeur=1", data={"email": email, "password": "motdepasse1", "cgv": "1", "amb": "1"},
               follow_redirects=False)
    assert r.headers["location"] == "/ambassadeurs/espace"  # compte gratuit : pas de passage par le paiement
    return c, db.user_by_email(email)


def test_parse_profil_et_iban():
    assert ambassador.parse_profile("tiktok", "https://www.tiktok.com/@Mon.Nom?lang=fr") == "mon.nom"
    assert ambassador.parse_profile("youtube", "https://youtube.com/@MaChaine/videos") == "@machaine"
    assert ambassador.parse_profile("youtube", "youtube.com/channel/UC1234567890123456789012") == "UC1234567890123456789012"
    with pytest.raises(ambassador.AmbassadorError):
        ambassador.parse_profile("tiktok", "pas un lien !")
    assert ambassador.clean_iban("fr76 3000 6000 0112 3456 7890 189") == IBAN
    for bad in ("FR7630006000011234567890188", "FR76300060000112345678901", "1234"):
        with pytest.raises(ambassador.AmbassadorError):
            ambassador.clean_iban(bad)
    page = ('<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{"__DEFAULT_SCOPE__":'
            '{"webapp.user-detail":{"userInfo":{"user":{"id":"6801","nickname":"A","signature":"Coucou CLIPPER-ABC234"},'
            '"stats":{"followerCount":1200,"videoCount":33}}}}}</script>')
    assert ambassador.parse_tiktok_page(page) == {"exists": True, "id": "6801", "name": "A", "bio": "Coucou CLIPPER-ABC234",
                                                  "followers": 1200, "videos": 33}
    with pytest.raises(ambassador.ProfileUnavailable):
        ambassador.parse_tiktok_page("<html>captcha</html>")


def test_robot_accepte_apres_preuve(site, cfg, db, profile, alerts):
    c, user = candidate(site, db)
    assert "Étape 1" in c.get("/ambassadeurs/espace").text
    out = c.post("/api/ambassador/apply", json={"platform": "tiktok", "profile": "tiktok.com/@influ"}).json()
    code = out["code"]
    assert code.startswith("CLIPPER-") and code in c.get("/ambassadeurs/espace").text
    # Code absent de la bio : pas de refus, il peut réessayer.
    r = c.post("/api/ambassador/check").json()
    assert r["status"] == "code" and "pas encore visible" in r["message"]
    profile["bio"] = f"Créatrice 🎬 {code.lower()}"
    r = c.post("/api/ambassador/check").json()
    assert r["status"] == "acceptee"
    user = db.user(user["id"])
    assert user["affiliate_pct"] == 25 and user["ref_code"]
    assert any(t == "🤝 Nouvel ambassadeur" and uid is None for uid, t, _ in alerts)
    page = c.get("/ambassadeurs/espace").text
    assert f"/r/{user['ref_code']}" in page and "Coordonnées bancaires" in page
    # Le même compte TikTok ne peut pas servir à un autre ambassadeur.
    c2, _ = candidate(site, db, "copie@exemple.fr")
    assert c2.post("/api/ambassador/apply", json={"platform": "tiktok", "profile": "@influ"}).status_code == 400
    # …même sous un autre pseudo : le robot reconnaît l'identifiant interne du compte.
    code2 = c2.post("/api/ambassador/apply", json={"platform": "tiktok", "profile": "@influ_renomme"}).json()["code"]
    profile["bio"] = code2
    r = c2.post("/api/ambassador/check").json()
    assert r["status"] == "refusee" and "déjà" in r["message"]
    # Un autre site ne peut pas agir à la place d'un utilisateur connecté (CSRF).
    r = c.post("/api/ambassador/withdraw", headers={"origin": "https://pirate.example"})
    assert r.status_code == 403
    assert IBAN not in c.get("/resultats").text


def test_robot_refuse_et_previent_admin(site, cfg, db, profile, alerts):
    cfg.data["growth"]["ambassador_min_followers"] = 1000  # seuil réglé par l'admin (0 par défaut)
    c, user = candidate(site, db)
    code = c.post("/api/ambassador/apply", json={"platform": "youtube", "profile": "youtube.com/@petite"}).json()["code"]
    profile.update(bio=code, followers=150)
    r = c.post("/api/ambassador/check").json()
    assert r["status"] == "refusee" and "1 000 abonnés" in r["message"]
    assert db.user(user["id"])["affiliate_pct"] == 0
    assert [t for uid, t, _ in alerts if uid is None] == ["🚫 Candidature ambassadeur refusée"]
    assert "Candidature non retenue" in c.get("/ambassadeurs/espace").text
    assert c.post("/api/ambassador/apply", json={"platform": "youtube", "profile": "@petite"}).status_code == 400  # 30 j
    # L'administrateur peut accepter quand même.
    admin = device(site, ANDROID)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    page = admin.get("/resultats").text
    assert "Accepter quand même" in page and "@petite" in page
    app_id = ambassador.application(db, user["id"])["id"]
    assert admin.post(f"/api/admin/ambassador/app/{app_id}", json={"decision": "accept"}).status_code == 200
    assert db.user(user["id"])["affiliate_pct"] == 25
    assert c.post(f"/api/admin/ambassador/app/{app_id}", json={"decision": "accept"}).status_code == 403


def test_profil_illisible_examen_manuel(site, cfg, db, profile, alerts):
    c, user = candidate(site, db)
    c.post("/api/ambassador/apply", json={"platform": "tiktok", "profile": "@bloque"})
    profile["down"] = True
    assert c.post("/api/ambassador/check").json()["status"] == "verif"
    assert alerts[-1][1] == "👀 Candidature ambassadeur à vérifier"
    assert c.post("/api/ambassador/check").status_code == 400
    admin = device(site, ANDROID)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    app_id = ambassador.application(db, user["id"])["id"]
    admin.post(f"/api/admin/ambassador/app/{app_id}", json={"decision": "refuse", "reason": "Compte privé"})
    assert ambassador.application(db, user["id"])["reason"] == "Compte privé"
    # Validation manuelle : le robot vérifie la preuve mais laisse la décision à l'admin.
    cfg.save_override("growth.ambassador_auto", False)
    c3, u3 = candidate(site, db, "trois@exemple.fr")
    code = c3.post("/api/ambassador/apply", json={"platform": "tiktok", "profile": "@trois"}).json()["code"]
    profile.update(down=False, bio=code)
    assert c3.post("/api/ambassador/check").json()["status"] == "verif"
    assert db.user(u3["id"])["affiliate_pct"] == 0


def test_iban_retrait_et_validation(site, cfg, db, stripe, profile, alerts):
    cfg.save_override("growth.founder_percent", 0)
    c, user = candidate(site, db)
    code = c.post("/api/ambassador/apply", json={"platform": "tiktok", "profile": "@influ"}).json()["code"]
    profile["bio"] = code
    c.post("/api/ambassador/check")
    user = db.user(user["id"])
    # Coordonnées bancaires : mot de passe exigé, IBAN vérifié puis chiffré.
    assert c.post("/api/ambassador/payout", json={"name": "Léa Martin", "iban": IBAN, "password": "faux"}).status_code == 400
    assert c.post("/api/ambassador/payout", json={"name": "Léa Martin", "iban": "FR76123", "password": "motdepasse1"}).status_code == 400
    r = c.post("/api/ambassador/payout", json={"name": "Léa Martin", "iban": IBAN, "password": "motdepasse1"})
    assert r.json()["iban"] == "FR76 •••• •••• 0189"
    assert alerts[-1][1] == "🏦 Coordonnées bancaires à valider"
    stored = db.user(user["id"])["payout_iban"]
    assert IBAN not in stored and ambassador.decrypt(cfg, stored) == IBAN
    # Un filleul s'abonne à 19 € : 25 % de chaque paiement réel, retirable 30 jours après.
    fan = device(site, ANDROID)
    fan.get(f"/r/{user['ref_code']}")
    filleul = subscribe(fan, db, "fan@exemple.fr")
    cus = f"cus_{filleul['id']}"

    def inv(i, cents, days):
        paid = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
        return {"id": i, "customer": cus, "amount_paid": cents, "currency": "eur", "status_transitions": {"paid_at": paid}}

    stripe.invoices[cus] = [inv("in_a", 1900, 40)]
    db.update_user(user["id"], affiliate_since=(datetime.now(timezone.utc) - timedelta(days=90)).isoformat())
    assert growth.accrue_commissions(cfg, db) == 1
    assert db.conn.execute("SELECT amount_eur FROM commission_lines").fetchone()[0] == 4.75
    # L'argent attend la validation du compte bancaire par l'administrateur.
    b = ambassador.balance(cfg, db, user["id"])
    assert b["available"] == 0 and b["locked"] == 4.75 and not b["account_ok"]
    assert c.post("/api/ambassador/withdraw").status_code == 400
    admin = device(site, ANDROID)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    page = admin.get("/resultats").text
    assert "Coordonnées bancaires à valider" in page and IBAN in page
    assert c.post(f"/api/admin/payout-account/{user['id']}", json={"ok": True}).status_code == 403
    assert admin.post(f"/api/admin/payout-account/{user['id']}", json={"ok": True}).status_code == 200
    assert alerts[-1][:2] == (user["id"], "🏦 Compte bancaire validé")
    # Nouveaux paiements : un ancien, un récent remboursé (annulé), un mois offert (rien).
    stripe.invoices[cus] += [inv("in_b", 1900, 35), inv("in_c", 1900, 2), inv("in_d", 0, 1)]
    stripe.charges[cus] = [{"created": int(datetime.now(timezone.utc).timestamp()) - 2 * 86400, "amount_refunded": 1900}]
    assert growth.accrue_commissions(cfg, db) == 2
    rows = dict(db.conn.execute("SELECT invoice_id, status FROM commission_lines").fetchall())
    assert rows == {"in_a": "ok", "in_b": "ok", "in_c": "annulee"}
    b = ambassador.balance(cfg, db, user["id"])
    assert b["available"] == 9.5 and b["waiting"] == 0
    cfg.save_override("growth.payout_min_eur", 20)  # un minimum reste réglable…
    assert c.post("/api/ambassador/withdraw").status_code == 400
    cfg.save_override("growth.payout_min_eur", 0)   # …par défaut aucun : il retire ce qu'il veut
    assert c.post("/api/ambassador/withdraw").json()["amount"] == 9.5
    assert alerts[-1][1] == "💸 Demande de retrait"
    assert c.post("/api/ambassador/withdraw").status_code == 400  # déjà une demande en cours
    # L'administrateur voit l'IBAN et les filleuls, fait le virement puis valide (une seule fois).
    page = admin.get("/resultats").text
    assert IBAN in page and "Léa Martin" in page and "Virement fait" in page and "fan@exemple.fr (2 paiements" in page
    wid = ambassador.withdrawals(db, user["id"])[0]["id"]
    assert c.post(f"/api/admin/withdrawal/{wid}", json={"ok": True}).status_code == 403
    assert admin.post(f"/api/admin/withdrawal/{wid}", json={"ok": True}).status_code == 200
    assert admin.post(f"/api/admin/withdrawal/{wid}", json={"ok": True}).status_code == 400  # déjà traitée
    b = ambassador.balance(cfg, db, user["id"])
    assert b["paid"] == 9.5 and b["available"] == 0
    assert alerts[-1][:2] == (user["id"], "💸 Virement envoyé")
    assert "viré ✓" in c.get("/ambassadeurs/espace").text
    # Changement d'IBAN : nouvelle validation exigée, puis retraits suspendus 72 h.
    c.post("/api/ambassador/payout", json={"name": "Léa Martin", "iban": "BE68539007547034", "password": "motdepasse1"})
    stripe.invoices[cus] += [inv("in_e", 4900, 45)]
    growth.accrue_commissions(cfg, db)
    r = c.post("/api/ambassador/withdraw")
    assert r.status_code == 400 and "validation" in r.json()["error"]
    admin.post(f"/api/admin/payout-account/{user['id']}", json={"ok": True})
    r = c.post("/api/ambassador/withdraw")
    assert r.status_code == 400 and "sécurité" in r.json()["error"]
    # Mot de passe du formulaire bancaire : 5 essais par heure.
    for _ in range(5):
        c.post("/api/ambassador/payout", json={"name": "X Y", "iban": IBAN, "password": "mauvais"})
    r = c.post("/api/ambassador/payout", json={"name": "Léa Martin", "iban": IBAN, "password": "motdepasse1"})
    assert "Trop d'essais" in r.json()["error"]
    ambassador._pw_failures.clear()
    # Deux demandes au même instant : la base n'en garde qu'une.
    db.conn.execute("INSERT INTO withdrawals(user_id, amount_eur, status, created_at) VALUES (?, 1, 'demande', 'x')",
                    (user["id"],))
    with pytest.raises(Exception):
        db.conn.execute("INSERT INTO withdrawals(user_id, amount_eur, status, created_at) VALUES (?, 1, 'demande', 'x')",
                        (user["id"],))
    db.conn.commit()
    # Suppression du compte : candidature et IBAN effacés.
    accounts.delete_account(cfg, db, db.user(user["id"]))
    assert db.conn.execute("SELECT COUNT(*) FROM withdrawals WHERE iban IS NOT NULL").fetchone()[0] == 0
    assert db.conn.execute("SELECT COUNT(*) FROM ambassador_apps").fetchone()[0] == 0


def test_regles_admin_et_page_publique(site, cfg, db):
    admin = device(site, ANDROID)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    assert admin.post("/api/settings/ambassadors", json={"ambassador_min_followers": "5 000", "ambassador_auto": False,
                                                         "payout_min_eur": 50}).status_code == 200
    r = ambassador.rules(cfg)
    assert r["min_followers"] == 5000 and r["auto"] is False and r["payout_min"] == 50
    assert admin.post("/api/settings/ambassadors", json={"ambassador_pct": 90}).status_code == 400
    page = device(site).get("/ambassadeurs").text
    assert "/inscription?ambassadeur=1" in page and "5 000 abonnés" in page
    assert "Compte gratuit pour devenir ambassadeur" in device(site).get("/inscription?ambassadeur=1").text


def test_retrait_immediat_et_remboursement_deduit(cfg, db, stripe):
    """Sans délai ni minimum : une commission se retire dès le paiement ; remboursée (même des mois après
    le versement), elle est annulée et déduite des gains suivants."""
    amb = db.user(accounts.create_user(db, "amb@exemple.fr", "motdepasse1"))
    fan = db.user(accounts.create_user(db, "fan@exemple.fr", "motdepasse1"))
    db.update_user(amb["id"], affiliate_pct=25, affiliate_since="2026-01-01T00:00:00+00:00", payout_ok=1,
                   payout_name="Léa Martin", payout_iban=ambassador.encrypt(cfg, IBAN))
    db.update_user(fan["id"], referred_by=amb["id"], stripe_customer="cus_f", activated_at="2026-01-02T00:00:00+00:00")
    paid = int(datetime.now(timezone.utc).timestamp()) - 200 * 86400  # payé il y a 200 jours
    stripe.invoices["cus_f"] = [{"id": "in_1", "customer": "cus_f", "amount_paid": 9900, "currency": "eur",
                                 "status_transitions": {"paid_at": paid}}]
    assert growth.accrue_commissions(cfg, db) == 1
    assert ambassador.balance(cfg, db, amb["id"])["available"] == 24.75
    assert ambassador.request_withdrawal(cfg, db, db.user(amb["id"])) == 24.75
    ambassador.settle(cfg, db, ambassador.withdrawals(db, amb["id"])[0]["id"], True)
    # Le filleul se fait rembourser : la commission est annulée et déduite du paiement suivant.
    stripe.charges["cus_f"] = [{"created": paid + 30, "amount_refunded": 1000}]  # remboursement partiel, 200 j après
    growth.accrue_commissions(cfg, db)
    assert db.conn.execute("SELECT status FROM commission_lines WHERE invoice_id='in_1'").fetchone()[0] == "annulee"
    stripe.charges["cus_f"] = []
    now_ts = int(datetime.now(timezone.utc).timestamp()) - 60
    stripe.invoices["cus_f"].append({"id": "in_2", "customer": "cus_f", "amount_paid": 1900, "currency": "eur",
                                     "status_transitions": {"paid_at": now_ts}})
    growth.accrue_commissions(cfg, db)
    b = ambassador.balance(cfg, db, amb["id"])
    assert b["earned"] == 4.75 and b["paid"] == 24.75 and b["available"] == 0  # 4,75 € absorbés par la dette


def test_code_tolerant_et_jamais_bloque(site, cfg, db, profile, alerts):
    """Le code est reconnu même réécrit (espaces, sans tiret, sans « CLIPPER ») ; s'il reste invisible
    (TikTok lent à montrer la nouvelle bio), l'équipe prend la main au 3ᵉ essai."""
    assert ambassador.code_in_bio("CLIPPER-AB23CD", "Moi 🎬 clipper ab23cd")
    assert ambassador.code_in_bio("CLIPPER-AB23CD", "code : AB23CD")
    assert not ambassador.code_in_bio("CLIPPER-AB23CD", "CLIPPER-AB23")
    c, user = candidate(site, db)
    assert db.user(user["id"])["ref_code"]  # lien de parrainage personnel dès l'inscription
    c.post("/api/ambassador/apply", json={"platform": "tiktok", "profile": "@lente"})
    assert c.post("/api/ambassador/check").json()["status"] == "code"
    assert c.post("/api/ambassador/check").json()["status"] == "code"
    r = c.post("/api/ambassador/check").json()
    assert r["status"] == "verif"
    assert alerts[-1][1] == "👀 Candidature ambassadeur à vérifier"
    profile.update(videos=0, bio=ambassador.application(db, user["id"])["code"])  # plus de minimum de vidéos
    c2, u2 = candidate(site, db, "debut@exemple.fr")
    code = c2.post("/api/ambassador/apply", json={"platform": "tiktok", "profile": "@debut"}).json()["code"]
    profile["bio"] = code
    assert c2.post("/api/ambassador/check").json()["status"] == "acceptee"


def test_admin_offre_pro_un_an(site, cfg, db, stripe, monkeypatch):
    from clipper import mailer
    mails = []
    monkeypatch.setattr(mailer, "send", lambda cfg, to, subject, body, text, raise_errors=False: mails.append((to, subject, text)) or True)
    admin = device(site, ANDROID)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    assert "Offrir un abonnement" in admin.get("/settings").text
    r = admin.post("/api/admin/gift", json={"email": "Ami@Exemple.fr", "plan": "pro", "months": 12}).json()
    assert r["plan"] == "Pro" and r["password"]
    u = db.user_by_email("ami@exemple.fr")
    assert accounts.is_active(u) and u["plan"] == "pro" and u["billing"] == "offert" and u["ref_code"]
    end = datetime.fromisoformat(u["period_end"])
    assert timedelta(days=360) < end - datetime.now(timezone.utc) < timedelta(days=370)
    assert accounts.authenticate(db, "ami@exemple.fr", r["password"])
    assert r["ambassador"] and r["mailed"] and u["affiliate_pct"] == 25
    to, subject, text = mails[-1]
    assert to == "ami@exemple.fr" and "ambassadeur" in subject and r["password"] in text and f"/r/{u['ref_code']}" in text
    ami = device(site)
    ami.post("/login", data={"email": "ami@exemple.fr", "password": r["password"]})
    page = ami.get("/compte").text
    assert "Offert" in page and "offerte par Clipper" in page and "data-portal" not in page
    from clipper.business import monthly_price
    assert monthly_price(cfg, u) == 0
    # Compte existant : l'offre est posée, le mot de passe ne change pas.
    r2 = admin.post("/api/admin/gift", json={"email": "ami@exemple.fr", "plan": "pro", "months": 12}).json()
    assert r2["password"] is None
    assert admin.post("/api/admin/gift", json={"email": "x@exemple.fr", "plan": "inconnue"}).status_code == 400
    assert device(site).post("/api/admin/gift", json={"email": "y@exemple.fr"}).status_code in (401, 403)
