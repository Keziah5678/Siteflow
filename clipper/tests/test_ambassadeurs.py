"""Robot des ambassadeurs : preuve du compte par un code en bio, décision, IBAN chiffré, retraits validés."""

from datetime import datetime, timedelta, timezone

import pytest

from clipper import ambassador, growth, notify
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
    state = {"exists": True, "name": "Influ", "bio": "", "followers": 5000, "videos": 40}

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
            '{"webapp.user-detail":{"userInfo":{"user":{"nickname":"A","signature":"Coucou CLIPPER-ABC234"},'
            '"stats":{"followerCount":1200,"videoCount":33}}}}}</script>')
    assert ambassador.parse_tiktok_page(page) == {"exists": True, "name": "A", "bio": "Coucou CLIPPER-ABC234",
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
    assert r["status"] == "code" and "introuvable" in r["message"]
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


def test_robot_refuse_et_previent_admin(site, cfg, db, profile, alerts):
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
    stored = db.user(user["id"])["payout_iban"]
    assert IBAN not in stored and ambassador.decrypt(cfg, stored) == IBAN
    # Un filleul s'abonne : la commission s'ajoute toute seule, retirable après 30 jours.
    fan = device(site, ANDROID)
    fan.get(f"/r/{user['ref_code']}")
    subscribe(fan, db, "fan@exemple.fr")
    assert growth.accrue_commissions(cfg, db) == 1
    assert ambassador.balance(cfg, db, user["id"])["available"] == 0
    assert c.post("/api/ambassador/withdraw").status_code == 400
    old = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
    db.conn.execute("UPDATE commissions SET created_at=?", (old,))
    db.conn.execute("UPDATE commissions SET amount_eur=24.5")  # 2 mois de commissions
    db.conn.commit()
    assert ambassador.balance(cfg, db, user["id"])["available"] == 24.5
    assert c.post("/api/ambassador/withdraw").json()["amount"] == 24.5
    assert alerts[-1][1] == "💸 Demande de retrait"
    assert c.post("/api/ambassador/withdraw").status_code == 400  # déjà une demande en cours
    # L'administrateur voit l'IBAN en clair, fait le virement puis valide.
    admin = device(site, ANDROID)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    page = admin.get("/resultats").text
    assert IBAN in page and "Léa Martin" in page and "Virement fait" in page
    wid = ambassador.withdrawals(db, user["id"])[0]["id"]
    assert c.post(f"/api/admin/withdrawal/{wid}", json={"ok": True}).status_code == 403
    assert admin.post(f"/api/admin/withdrawal/{wid}", json={"ok": True}).status_code == 200
    assert admin.post(f"/api/admin/withdrawal/{wid}", json={"ok": True}).status_code == 400  # déjà traitée
    b = ambassador.balance(cfg, db, user["id"])
    assert b["paid"] == 24.5 and b["available"] == 0
    assert alerts[-1][:2] == (user["id"], "💸 Virement envoyé")
    assert "viré ✓" in c.get("/ambassadeurs/espace").text
    # Changement d'IBAN : retraits suspendus 72 h.
    c.post("/api/ambassador/payout", json={"name": "Léa Martin", "iban": "BE68539007547034", "password": "motdepasse1"})
    db.conn.execute("INSERT INTO commissions(ambassador_id, referee_id, month, amount_eur, created_at) VALUES (?,?,?,?,?)",
                    (user["id"], 999, "2000-01", 30, old))
    db.conn.commit()
    r = c.post("/api/ambassador/withdraw")
    assert r.status_code == 400 and "sécurité" in r.json()["error"]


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
