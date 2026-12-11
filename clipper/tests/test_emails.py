"""E-mails aux clients (Resend simulé) : bienvenue, clips prêts, mot de passe oublié, réglages."""

import re

import pytest

from clipper import automation, mailer
from tests.test_saas import activate, client, signup, site  # noqa: F401


class FakeResend:
    def __init__(self, status=200):
        self.sent, self.status = [], status

    def __call__(self, url, headers=None, json=None, timeout=None):
        self.sent.append({"url": url, "auth": headers["Authorization"], **json})
        return type("R", (), {"status_code": self.status, "text": "", "json": lambda s: {"message": "refusé"}})()


@pytest.fixture
def resend(monkeypatch):
    fake = FakeResend()
    monkeypatch.setattr(mailer.httpx, "post", fake)
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    return fake


def test_sans_cle_rien_ne_part(cfg, monkeypatch):
    fake = FakeResend()
    monkeypatch.setattr(mailer.httpx, "post", fake)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    assert not mailer.send(cfg, "a@b.fr", "Sujet", "<p>x</p>", "x")
    assert fake.sent == []


def test_bienvenue_et_clips_prets(cfg, db, resend):
    from clipper import accounts
    uid = accounts.create_user(db, "client@exemple.fr", "motdepasse1")
    user = db.user(uid)
    assert mailer.welcome(cfg, user, "Créateur")
    mail = resend.sent[-1]
    assert mail["to"] == ["client@exemple.fr"] and mail["auth"] == "Bearer re_test"
    assert mail["from"] == "Clipper <onboarding@resend.dev>" and "Créateur" in mail["html"]
    assert mailer.clips_ready(cfg, user, "Mon podcast", 1, "v1")
    assert resend.sent[-1]["subject"].startswith("✅ 1 clip prêt") and "/video/v1" in resend.sent[-1]["text"]


def test_erreur_resend_ne_bloque_pas(cfg, monkeypatch):
    monkeypatch.setattr(mailer.httpx, "post", FakeResend(status=403))
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    assert not mailer.send(cfg, "a@b.fr", "Sujet", "<p>x</p>", "x")
    with pytest.raises(RuntimeError, match="refusé"):
        mailer.test_email(cfg, "a@b.fr")


def test_mot_de_passe_oublie_par_email(site, db, resend):  # noqa: F811
    c = client(site)
    signup(c, "oubli@exemple.fr")
    c.cookies.clear()
    r = c.post("/mot-de-passe-oublie", data={"email": "oubli@exemple.fr"})
    assert r.status_code == 200 and "un e-mail vient de partir" in r.text
    link = re.search(r"https://testserver/reinitialiser\?t=[\w.]+", resend.sent[-1]["text"]).group(0)
    # Adresse inconnue : même réponse, aucun e-mail.
    n = len(resend.sent)
    assert "un e-mail vient de partir" in c.post("/mot-de-passe-oublie", data={"email": "inconnu@exemple.fr"}).text
    assert len(resend.sent) == n
    token = link.split("t=")[1]
    assert "Nouveau mot de passe" in c.get(link).text
    assert c.post("/reinitialiser", data={"t": token, "password": "court"}).status_code == 400
    r = c.post("/reinitialiser", data={"t": token, "password": "nouveau-mdp-1"}, follow_redirects=False)
    assert r.headers["location"] == "/login?ok=mdp"
    # Le lien ne sert qu'une fois.
    assert "plus valable" in c.get(link).text
    r = c.post("/login", data={"email": "oubli@exemple.fr", "password": "nouveau-mdp-1"}, follow_redirects=False)
    # Connexion acceptée (ici sur la page « autre appareil », les cookies ayant été effacés).
    assert r.headers.get("location") != "/login?e=1" and "Compte déjà utilisé ailleurs" in r.text


def test_mot_de_passe_oublie_sans_resend_renvoie_a_l_assistant(site, monkeypatch):  # noqa: F811
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    r = client(site).get("/mot-de-passe-oublie", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/assistant?sujet=")


def test_trop_de_demandes(site, db, resend):  # noqa: F811
    c = client(site)
    signup(c, "spam@exemple.fr")
    c.cookies.clear()
    for _ in range(5):
        c.post("/mot-de-passe-oublie", data={"email": "spam@exemple.fr"})
    assert len(resend.sent) == 3


def test_reglages_email(site, resend):  # noqa: F811
    c = client(site)
    c.post("/login", data={"email": "admin", "password": "secret-test"})
    assert "E-mails aux clients" in c.get("/settings").text
    r = c.post("/api/settings/email", json={"from": "Clipper <bonjour@clipper.fr>", "test_to": "moi@exemple.fr"})
    assert r.status_code == 200 and r.json()["from"] == "Clipper <bonjour@clipper.fr>"
    assert resend.sent[-1]["from"] == "Clipper <bonjour@clipper.fr>" and resend.sent[-1]["to"] == ["moi@exemple.fr"]
    assert c.post("/api/settings/email", json={"from": "pas-une-adresse"}).status_code == 400


def test_nouvel_abonne_recoit_la_bienvenue(cfg, db, resend, monkeypatch):
    from clipper import accounts, notify
    monkeypatch.setattr(notify, "notify", lambda *a, **k: None)
    uid = accounts.create_user(db, "bienvenue@exemple.fr", "motdepasse1")
    user = activate(db, "bienvenue@exemple.fr")
    automation.new_subscriber(cfg, db, user)
    assert resend.sent[-1]["to"] == ["bienvenue@exemple.fr"] and "Bienvenue" in resend.sent[-1]["subject"]
    assert uid == user["id"]


def test_mentions_legales(site):  # noqa: F811
    c = client(site)
    r = c.get("/mentions-legales")
    assert r.status_code == 200 and "Railway" in r.text and "en cours de mise à jour" in r.text
    assert 'href="/mentions-legales"' in c.get("/cgv").text
    c.post("/login", data={"email": "admin", "password": "secret-test"})
    assert "À compléter avant de vendre" in c.get("/settings").text
    assert c.post("/api/settings/legal", json={"siret": "123"}).status_code == 400
    r = c.post("/api/settings/legal", json={"editor": "Jean Dupont", "status": "Entrepreneur individuel",
                                            "siret": "123 456 789 00012", "address": "1 rue de Paris, 75001 Paris"})
    assert r.status_code == 200
    page = c.get("/mentions-legales").text
    assert "Jean Dupont" in page and "123 456 789 00012" in page and "Directeur de la publication : Jean Dupont" in page
    assert "✓ Informations complètes" in c.get("/settings").text


def test_clips_16_9_avec_sous_titres(tmp_path):
    from clipper import cut
    ass = cut.write_ass([(0.0, 1.0, "bonjour à tous")], tmp_path / "s.ass", landscape=True)
    text = ass.read_text()
    assert "PlayResX: 1920" in text and "PlayResY: 1080" in text and "BONJOUR À TOUS" in text
    vf = cut.video_filter("paysage", ass=ass)
    assert vf.startswith("scale=1920:1080") and "subtitles=" in vf
    assert "subtitles=" not in cut.video_filter("horizontal")
