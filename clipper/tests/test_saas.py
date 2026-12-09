"""Version commerciale : comptes clients, abonnements Stripe (simulés), isolation, format vertical."""

import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clipper import accounts, billing, cut, ingest, publish
from clipper.transcript import Word
from clipper.web import app as webapp


@pytest.fixture
def site(cfg, monkeypatch):
    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, *a: True)
    return webapp.create_app(cfg)


def client(site):
    return TestClient(site, base_url="https://testserver")


def signup(c, email="client@exemple.fr", password="motdepasse1"):
    return c.post("/inscription", data={"email": email, "password": password, "cgv": "1"}, follow_redirects=False)


def activate(db, email, plan="createur"):
    user = db.user_by_email(email)
    db.update_user(user["id"], plan=plan, billing="month", sub_status="active", stripe_customer="cus_1",
                   stripe_sub="sub_1", period_end="2999-01-01T00:00:00+00:00")
    return db.user(user["id"])


def test_mots_de_passe():
    h = accounts.hash_password("bonjour123")
    assert accounts.check_password("bonjour123", h) and not accounts.check_password("autre", h)


def test_inscription_puis_abonnement_obligatoire(site, db):
    c = client(site)
    r = signup(c)
    assert r.status_code == 303 and r.headers["location"].startswith("/compte")
    assert c.get("/compte").status_code == 200
    # Sans abonnement : pas de traitement, et l'accueil propose de choisir une offre.
    assert "Choisir un abonnement" in c.get("/").text
    r = c.post("/api/add", json={"url": "https://www.youtube.com/watch?v=abc"})
    assert r.status_code == 402
    # Réservé à l'administrateur.
    assert c.get("/settings").status_code == 403
    assert c.post("/api/publish").status_code == 403


def test_inscription_refusee(site):
    c = client(site)
    assert c.post("/inscription", data={"email": "x@y.fr", "password": "motdepasse1"}).status_code == 400  # CGV
    assert c.post("/inscription", data={"email": "pas-un-mail", "password": "motdepasse1", "cgv": "1"}).status_code == 400
    assert c.post("/inscription", data={"email": "a@b.fr", "password": "court", "cgv": "1"}).status_code == 400
    signup(c, "a@b.fr")
    assert "existe déjà" in client(site).post("/inscription", data={"email": "A@b.fr", "password": "motdepasse1", "cgv": "1"}).text


def test_les_clients_ne_voient_que_leurs_videos(site, db, monkeypatch):
    a, b = client(site), client(site)
    signup(a, "a@exemple.fr")
    signup(b, "b@exemple.fr")
    ua, ub = activate(db, "a@exemple.fr"), activate(db, "b@exemple.fr")
    monkeypatch.setattr(ingest, "expand", lambda cfg, url: ("video", [
        {"id": "dQw4w9WgXcQ", "url": url, "title": "Ma vidéo", "duration": 1200}]))
    assert a.post("/api/add", json={"url": "https://www.tiktok.com/@moi/video/1", "format": "vertical"}).status_code == 200
    # La même vidéo peut être clippée par un autre client : identifiants distincts.
    assert b.post("/api/add", json={"url": "https://www.tiktok.com/@moi/video/1"}).status_code == 200
    va = [v for v in db.videos() if v["user_id"] == ua["id"]][0]
    vb = [v for v in db.videos() if v["user_id"] == ub["id"]][0]
    assert va["id"] != vb["id"] and va["format"] == "vertical"
    assert a.get(f"/video/{vb['id']}").status_code == 404
    assert a.post(f"/api/video/{vb['id']}/retry").status_code == 404
    assert list(a.get("/api/state").json()["videos"]) == [va["id"]]
    assert a.get("/api/state").json()["logs"] == []  # pas de journal des autres comptes
    # Un clip d'un autre compte est invisible.
    db.save_candidates(vb["id"], [{"start": 10, "end": 50, "topic": "x", "score": 80}])
    clip_b = db.clips(vb["id"])[0]
    assert a.get(f"/api/clip/{clip_b['id']}").status_code == 404
    assert b.get(f"/api/clip/{clip_b['id']}").status_code == 200


def test_forfait_mensuel(site, db, cfg, monkeypatch):
    c = client(site)
    signup(c)
    activate(db, "client@exemple.fr", plan="essentiel")  # 3 h
    monkeypatch.setattr(ingest, "expand", lambda cfg, url: ("video", [
        {"id": url[-5:], "url": url, "title": "Longue", "duration": 2 * 3600}]))
    assert c.post("/api/add", json={"url": "https://youtu.be/aaaaa"}).status_code == 200
    r = c.post("/api/add", json={"url": "https://youtu.be/bbbbb"})
    assert r.status_code == 400 and "Forfait" in r.json()["error"]


def test_un_client_ne_colle_pas_une_chaine_entiere(site, db, monkeypatch):
    c = client(site)
    signup(c)
    activate(db, "client@exemple.fr")
    monkeypatch.setattr(ingest, "expand", lambda cfg, url: ("chaine", [
        {"id": f"v{i}", "url": url, "title": "x", "duration": 900} for i in range(3)]))
    r = c.post("/api/add", json={"url": "https://www.youtube.com/@quelquun"})
    assert r.status_code == 400 and "une seule vidéo" in r.json()["error"]


class FakeStripe:
    def __init__(self):
        self.calls = []

    def __call__(self, method, path, data=None):
        self.calls.append((method, path, data or {}))
        if path == "/prices" and method == "GET":
            return {"data": []}
        if path == "/products/search":
            return {"data": []}
        if path == "/products":
            return {"id": "prod_1"}
        if path == "/prices":
            return {"id": f"price_{data['lookup_key']}"}
        if path == "/checkout/sessions":
            return {"url": "https://checkout.stripe.com/c/pay/cs_test_1"}
        if path.startswith("/checkout/sessions/"):
            return {"client_reference_id": self.user_id, "subscription": {
                "id": "sub_9", "customer": "cus_9", "status": "active", "cancel_at_period_end": False,
                "items": {"data": [{"current_period_end": int(time.time()) + 30 * 86400,
                                    "price": {"lookup_key": "clipper_pro_year", "metadata": {"clipper_plan": "pro"},
                                              "recurring": {"interval": "year"}}}]}}}
        if path == "/billing_portal/sessions":
            return {"url": "https://billing.stripe.com/p/session/1"}
        raise AssertionError(path)


def test_paiement_stripe(site, db, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    fake = FakeStripe()
    monkeypatch.setattr(billing, "stripe_request", fake)
    billing._prices.clear()
    c = client(site)
    signup(c)
    user = db.user_by_email("client@exemple.fr")
    fake.user_id = str(user["id"])
    r = c.post("/api/checkout", json={"plan": "pro", "interval": "year"})
    assert r.status_code == 200 and r.json()["url"].startswith("https://checkout.stripe.com")
    session = [d for m, p, d in fake.calls if p == "/checkout/sessions"][0]
    assert session["line_items"][0]["price"] == "price_clipper_pro_year" and session["mode"] == "subscription"
    price = [d for m, p, d in fake.calls if p == "/prices" and m == "POST"][0]
    assert price["unit_amount"] == 119000 and price["recurring"] == {"interval": "year"}
    # Retour de Stripe : l'abonnement est relu puis activé.
    assert "abonnement est actif" in c.get("/compte?session=cs_test_1").text
    user = db.user(user["id"])
    assert accounts.is_active(user) and user["plan"] == "pro" and user["billing"] == "year"
    assert c.post("/api/portal").json()["url"].startswith("https://billing.stripe.com")


def test_session_de_paiement_d_un_autre_compte(site, db, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    fake = FakeStripe()
    fake.user_id = "9999"
    monkeypatch.setattr(billing, "stripe_request", fake)
    c = client(site)
    signup(c)
    assert "ne correspond pas" in c.get("/compte?session=cs_autre").text
    assert not accounts.is_active(db.user_by_email("client@exemple.fr"))


def test_abonnement_expire():
    row = {"is_admin": 0, "sub_status": "active", "plan": "createur", "period_end": "2000-01-01T00:00:00+00:00"}
    assert not accounts.is_active(row)
    assert not accounts.is_active({**row, "sub_status": "canceled", "period_end": "2999-01-01T00:00:00+00:00"})
    assert accounts.is_active({**row, "period_end": "2999-01-01T00:00:00+00:00"})


def test_seuls_les_clips_de_l_admin_partent_sur_youtube(db):
    uid = accounts.create_user(db, "c@exemple.fr", "motdepasse1")
    db.add_video("admin1", "https://youtu.be/admin1", None, "A", 600)
    db.add_video("uX-client1", "https://youtu.be/client1", None, "B", 600, user_id=uid)
    for vid in ("admin1", "uX-client1"):
        db.save_candidates(vid, [{"start": 0, "end": 150, "topic": "t", "score": 90}])
        db.update_clip(db.clips(vid)[0]["id"], status="valide")
    assert [c["video_id"] for c in publish.queue(db)] == ["admin1"]


def test_reglages_par_format(cfg):
    v = cfg.for_format("vertical")
    assert v.get("clips.max_duration_s") == 90 and v.get("format") == "vertical" and v.get("captions")
    assert cfg.get("clips.max_duration_s") == 300  # l'original ne bouge pas


def test_sous_titres_par_petits_groupes():
    words = [Word(t, 10 + i * 0.4, 10.3 + i * 0.4, 0) for i, t in enumerate("Bonjour à tous, voici le secret du jour.".split())]
    groups = cut.caption_groups(words, 10.0, 20.0)
    assert [g[2] for g in groups] == ["Bonjour à tous,", "voici le secret", "du jour."]
    assert groups[0][0] == pytest.approx(0.0) and all(a < b for a, b, _ in groups)


def test_decoupe_verticale_sous_titree(cfg, tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg absent")
    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=10",
                    "-f", "lavfi", "-i", "sine=f=300", "-t", "3", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    out = tmp_path / "v.mp4"
    words = [Word("Salut", 0.2, 0.6, 0), Word("tout", 0.7, 1.0, 0), Word("le", 1.0, 1.2, 0), Word("monde.", 1.2, 1.8, 0)]
    cut.cut_clip(cfg.for_format("vertical"), src, out, 0.0, 2.5, words)
    size = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                           "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout.strip()
    assert size == "1080,1920"
    assert not out.with_suffix(".ass").exists()


def test_page_de_vente_et_cgv(site):
    c = client(site)
    page = c.get("/").text
    assert all(x in page for x in ("19 €", "49 €", "119 €", "490 €", "TikTok"))
    assert c.get("/cgv").status_code == 200
    assert c.get("/inscription?offre=pro").status_code == 200
