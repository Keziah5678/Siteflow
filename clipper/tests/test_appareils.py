"""Un abonnement = une personne : le compte client ne marche que sur un appareil à la fois."""

import re

import pytest
from fastapi.testclient import TestClient

from clipper import devices
from clipper.web import app as webapp
from tests.test_saas import activate

IPHONE = {"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
                        "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"}
ANDROID = {"user-agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/120.0 Mobile Safari/537.36"}


@pytest.fixture
def site(cfg, monkeypatch):
    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, *a: True)
    return webapp.create_app(cfg)


def device(site, ua=IPHONE):
    return TestClient(site, base_url="https://testserver", headers=ua)


def login(c, email="client@exemple.fr", password="motdepasse1"):
    return c.post("/login", data={"email": email, "password": password}, follow_redirects=False)


def swap(c, page_html):
    pending = re.search(r'name="pending" value="([^"]+)"', page_html).group(1)
    return c.post("/appareil", data={"pending": pending}, follow_redirects=False)


@pytest.fixture
def owner(site, db):
    phone = device(site)
    phone.post("/inscription", data={"email": "client@exemple.fr", "password": "motdepasse1", "cgv": "1"},
               follow_redirects=False)
    activate(db, "client@exemple.fr")
    return phone


def test_compte_lie_au_premier_appareil(site, db, owner):
    assert owner.get("/", follow_redirects=False).status_code == 200
    user = db.user_by_email("client@exemple.fr")
    assert [d["label"] for d in devices.active(db, user["id"])] == ["iPhone · Safari"]
    # Le même appareil se reconnecte sans souci.
    owner.get("/logout")
    assert login(owner).headers["location"] == "/"
    # Un ami qui a le mot de passe : refusé, sans session.
    friend = device(site, ANDROID)
    r = login(friend)
    assert r.status_code == 200 and "Compte déjà utilisé ailleurs" in r.text and "iPhone · Safari" in r.text
    assert friend.get("/api/state").status_code == 401
    assert "Mon appareil" in owner.get("/compte").text


def test_changement_d_appareil_deconnecte_l_ancien(site, db, owner):
    new_phone = device(site, ANDROID)
    r = swap(new_phone, login(new_phone).text)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert new_phone.get("/api/state").status_code == 200
    # L'ancien appareil est déconnecté, avec une explication.
    r = owner.get("/", follow_redirects=False)
    assert r.headers["location"] == "/login?e=3"
    assert "utilisé sur un autre appareil" in owner.get("/login?e=3").text
    assert owner.get("/api/state").status_code == 401


def test_changements_limites_puis_equipe(site, cfg, db, owner):
    user = db.user_by_email("client@exemple.fr")
    for ua in (ANDROID, IPHONE):  # 2 changements permis
        c = device(site, ua)
        assert swap(c, login(c).text).status_code == 303
    c = device(site, ANDROID)
    page = login(c).text
    assert "Contacter l'assistant" in page and 'name="pending"' not in page
    assert devices.swaps_left(cfg, db, user["id"]) == 0
    # Un faux formulaire ne passe pas non plus.
    forged = devices.pending_token(b"mauvaise-cle", user["id"])
    assert c.post("/appareil", data={"pending": forged}, follow_redirects=False).headers["location"] == "/login"
    # L'équipe autorise le nouvel appareil depuis Messages.
    admin = device(site)
    login(admin, "admin", "secret-test")
    assert "Autoriser un nouvel appareil" in admin.get(f"/messages?u={user['id']}").text
    assert admin.post(f"/api/admin/user/{user['id']}/devices/reset").status_code == 200
    assert login(c).headers["location"] == "/"
    assert c.get("/api/state").status_code == 200
    # Un client ne peut pas utiliser la remise à zéro.
    assert c.post(f"/api/admin/user/{user['id']}/devices/reset").status_code == 403


def test_compte_ouvert_avant_la_protection(site, db, owner):
    user = db.user_by_email("client@exemple.fr")
    with db.tx() as c:
        c.execute("DELETE FROM devices")
    old_phone = device(site)
    old_phone.cookies.set("clipper_session", owner.cookies.get("clipper_session"))
    assert old_phone.get("/", follow_redirects=False).status_code == 200  # adopté, pas déconnecté
    assert len(devices.active(db, user["id"])) == 1
    assert old_phone.cookies.get(devices.COOKIE)


def test_admin_sur_plusieurs_appareils(site):
    for ua in (IPHONE, ANDROID):
        c = device(site, ua)
        assert login(c, "admin", "secret-test").headers["location"] == "/"
        assert c.get("/api/state").status_code == 200



def test_mot_de_passe_oublie(site, db, owner):
    visitor = device(site)
    assert "Mot de passe oublié ?" in visitor.get("/login").text
    admin = device(site, ANDROID)
    login(admin, "admin", "secret-test")
    assert "Créer un mot de passe provisoire" in admin.get("/messages?g=abc").text
    assert admin.post("/api/admin/password-reset", json={"email": "inconnu@exemple.fr"}).status_code == 400
    assert admin.post("/api/admin/password-reset", json={"email": "admin"}).status_code == 400
    temp = admin.post("/api/admin/password-reset", json={"email": "Client@exemple.fr"}).json()["password"]
    assert len(temp) == 14
    owner.get("/logout")
    assert login(owner).headers["location"] == "/login?e=1"  # l'ancien ne marche plus
    assert login(owner, password=temp).headers["location"] == "/"
    # Un client ne peut pas s'en servir.
    assert owner.post("/api/admin/password-reset", json={"email": "client@exemple.fr"}).status_code == 403
