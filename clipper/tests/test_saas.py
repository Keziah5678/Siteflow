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


class FakeHub:
    """Hub WebSub de Google : enregistre les demandes d'abonnement au lieu d'appeler Internet."""

    def __init__(self):
        self.calls = []

    def __call__(self, url, data=None, timeout=None):
        self.calls.append(data)
        return type("R", (), {"status_code": 202, "text": ""})()


@pytest.fixture(autouse=True)
def hub(monkeypatch):
    from clipper import websub

    fake = FakeHub()
    monkeypatch.setattr(websub.httpx, "post", fake)
    return fake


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


def activate(db, email, plan="clipper"):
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
    assert "Activer mon abonnement" in c.get("/").text
    r = c.post("/api/add", json={"url": "https://www.youtube.com/watch?v=abc", "rights": True})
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
    monkeypatch.setenv("CLIPPER_PROXY", "http://proxy.test:3128")  # lecture des liens ouverte
    a, b = client(site), client(site)
    signup(a, "a@exemple.fr")
    signup(b, "b@exemple.fr")
    ua, ub = activate(db, "a@exemple.fr"), activate(db, "b@exemple.fr")
    monkeypatch.setattr(ingest, "expand", lambda cfg, url: ("video", [
        {"id": "dQw4w9WgXcQ", "url": url, "title": "Ma vidéo", "duration": 1200}]))
    assert a.post("/api/add", json={"url": "https://www.tiktok.com/@moi/video/1", "rights": True, "format": "vertical"}).status_code == 200
    # La même vidéo peut être clippée par un autre client : identifiants distincts.
    assert b.post("/api/add", json={"url": "https://www.tiktok.com/@moi/video/1", "rights": True, "format": "horizontal"}).status_code == 200
    va = [v for v in db.videos() if v["user_id"] == ua["id"]][0]
    vb = [v for v in db.videos() if v["user_id"] == ub["id"]][0]
    assert va["id"] != vb["id"] and va["format"] == "vertical" and vb["format"] == "paysage"  # client : 16:9 court par défaut, jamais le 16:9 long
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
    monkeypatch.setenv("CLIPPER_PROXY", "http://proxy.test:3128")  # lecture des liens ouverte
    c = client(site)
    signup(c)
    activate(db, "client@exemple.fr")  # 10 h
    monkeypatch.setattr(ingest, "expand", lambda cfg, url: ("video", [
        {"id": url[-5:], "url": url, "title": "Longue", "duration": 6 * 3600}]))
    assert c.post("/api/add", json={"url": "https://youtu.be/aaaaa", "rights": True}).status_code == 200
    r = c.post("/api/add", json={"url": "https://youtu.be/bbbbb", "rights": True})
    assert r.status_code == 400 and "Forfait" in r.json()["error"]


def test_un_client_ne_colle_pas_une_chaine_entiere(site, db, monkeypatch):
    monkeypatch.setenv("CLIPPER_PROXY", "http://proxy.test:3128")  # lecture des liens ouverte
    c = client(site)
    signup(c)
    activate(db, "client@exemple.fr")
    monkeypatch.setattr(ingest, "expand", lambda cfg, url: ("chaine", [
        {"id": f"v{i}", "url": url, "title": "x", "duration": 900} for i in range(3)]))
    r = c.post("/api/add", json={"url": "https://www.youtube.com/@quelquun", "rights": True})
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
                                    "price": {"lookup_key": "clipper_clipper_year", "metadata": {"clipper_plan": "clipper"},
                                              "recurring": {"interval": "year"}}}]}}}
        if path == "/billing_portal/sessions":
            return {"url": "https://billing.stripe.com/p/session/1"}
        if path.startswith("/coupons"):
            return {"id": path.rsplit("/", 1)[1] if method == "GET" else data["id"]}
        if path.endswith("/balance_transactions"):
            return {"id": "cbtxn_1"}
        if path.startswith("/subscriptions/") and method == "DELETE":
            return {"id": path.rsplit("/", 1)[1], "status": "canceled"}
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
    r = c.post("/api/checkout", json={"plan": "clipper", "interval": "year"})
    assert r.status_code == 200 and r.json()["url"].startswith("https://checkout.stripe.com")
    session = [d for m, p, d in fake.calls if p == "/checkout/sessions"][-1]
    assert session["line_items"][0]["price"] == "price_clipper_clipper_year" and session["mode"] == "subscription"
    price = [d for m, p, d in fake.calls if p == "/prices" and m == "POST"][-1]
    assert price["unit_amount"] == 49000 and price["recurring"] == {"interval": "year"}
    # Retour de Stripe : l'abonnement est relu puis activé.
    assert "abonnement est actif" in c.get("/compte?session=cs_test_1").text
    user = db.user(user["id"])
    assert accounts.is_active(user) and user["plan"] == "clipper" and user["billing"] == "year"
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
    assert all(x in page for x in ("19 €", "190 €", "49 €", "490 €", "3 h de téléchargement", "10 h de téléchargement", "TikTok"))
    assert c.get("/cgv").status_code == 200
    assert c.get("/inscription?offre=pro").status_code == 200


def test_inscription_mene_directement_au_paiement(site, db, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    fake = FakeStripe()
    monkeypatch.setattr(billing, "stripe_request", fake)
    billing._prices.clear()
    c = client(site)
    r = c.post("/inscription", data={"email": "n@exemple.fr", "password": "motdepasse1", "cgv": "1",
                                     "interval": "year"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://checkout.stripe.com")
    session = [d for m, p, d in fake.calls if p == "/checkout/sessions"][0]
    assert session["success_url"].endswith("/bienvenue?session={CHECKOUT_SESSION_ID}")
    fake.user_id = str(db.user_by_email("n@exemple.fr")["id"])
    r = c.get("/bienvenue?session=cs_1", follow_redirects=False)
    assert r.headers["location"] == "/?bienvenue=1"
    assert accounts.is_active(db.user_by_email("n@exemple.fr"))
    home = c.get("/?bienvenue=1").text
    assert "Bienvenue" in home and "Importer une vidéo" in home


def test_galerie_de_clips_pour_le_client(site, db, cfg):
    c = client(site)
    signup(c)
    user = activate(db, "client@exemple.fr")
    db.add_video("u1-vid", "fichier:x.mp4", None, "Ma vidéo", 600, user_id=user["id"], fmt="vertical")
    db.update_video("u1-vid", status="en_revue")
    db.save_candidates("u1-vid", [{"start": 10, "end": 60, "topic": "Le secret", "score": 91}])
    clip = db.clips("u1-vid")[0]
    path = cfg.subdir("clips") / "u1-vid_1.mp4"
    path.write_bytes(b"x")
    db.update_clip(clip["id"], clip_path=str(path), title="Le secret de la réussite", tags=["réussite", "conseil"])
    page = c.get("/video/u1-vid").text
    assert "Publier" in page and "TikTok" in page and "Le secret de la réussite" in page
    assert "#réussite #conseil" in page  # légende prête à coller
    assert "Valider" not in page and "−1 s" not in page  # pas de réglages compliqués
    # Téléchargement direct de chaque clip (fichier enregistré, pas ouvert dans le lecteur)
    assert f'href="/clip/{clip["id"]}/telecharger"' in page and "Télécharger le clip" in page
    r = c.get(f"/clip/{clip['id']}/telecharger")
    assert r.status_code == 200 and r.content == b"x"
    assert r.headers["content-disposition"].startswith("attachment") and "Le%20secret%20de%20la%20r" in r.headers["content-disposition"]
    autre = client(site)
    signup(autre, "autre@exemple.fr")
    assert autre.get(f"/clip/{clip['id']}/telecharger").status_code == 404  # pas le clip d'un autre client


def test_page_telecharger_l_appli(site):
    c = client(site)
    page = c.get("/telecharger")
    assert page.status_code == 200 and "Sur l'écran d'accueil" in page.text and "Safari" in page.text
    assert c.get("/sw.js").headers["service-worker-allowed"] == "/"
    manifest = c.get("/static/manifest.webmanifest").json()
    assert manifest["display"] == "standalone" and any(i["sizes"] == "512x512" for i in manifest["icons"])
    assert 'rel="manifest"' in c.get("/").text and "/telecharger" in c.get("/").text


def test_formule_essentielle_a_19_euros(site, db, monkeypatch, cfg):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    fake = FakeStripe()
    monkeypatch.setattr(billing, "stripe_request", fake)
    billing._prices.clear()
    assert "Essentiel · 19 € / mois" in client(site).get("/inscription").text
    r = client(site).post("/inscription", data={"email": "e@exemple.fr", "password": "motdepasse1", "cgv": "1",
                                                "plan": "essentiel", "interval": "month"}, follow_redirects=False)
    assert r.headers["location"].startswith("https://checkout.stripe.com")
    price = [d for m, p, d in fake.calls if p == "/prices" and m == "POST"][-1]
    assert price["unit_amount"] == 1900 and price["lookup_key"] == "clipper_essentiel_month"
    user = activate(db, "e@exemple.fr", plan="essentiel")
    assert accounts.limit_seconds(cfg, user) == 3 * 3600


def test_credits_par_clip_et_par_abonnement(site, db, cfg):
    assert [accounts.clip_credits(cfg, d) for d in (5, 30, 31, 60, 61, 90, 140)] == [250, 250, 500, 500, 750, 750, 750]
    assert accounts.credit_grid(cfg) == [("0 à 30 s", 250), ("30 s à 1 min", 500), ("1 min à 1 min 30", 750)]
    plans = accounts.plans(cfg)
    assert accounts.plan_credits(cfg, plans["essentiel"]) == 15_000
    assert accounts.plan_credits(cfg, plans["clipper"]) == 50_000
    page = client(site).get("/").text
    assert "15 000 crédits" in page and "50 000 crédits" in page and "Clip de 0 à 30 s" in page

    c = client(site)
    signup(c)
    user = activate(db, "client@exemple.fr", plan="essentiel")
    db.add_video("u1-vid", "fichier:x.mp4", None, "Ma vidéo", 600, user_id=user["id"], fmt="vertical")
    db.save_candidates("u1-vid", [{"start": 0, "end": 25, "topic": "a", "score": 80},
                                  {"start": 100, "end": 170, "topic": "b", "score": 80},
                                  {"start": 300, "end": 500, "topic": "c", "score": 80}])
    hors = [x for x in db.clips("u1-vid") if x["start"] == 300][0]
    db.update_clip(hors["id"], status="hors_duree")  # écarté automatiquement : gratuit
    assert accounts.used_credits(cfg, db, user["id"]) == 250 + 750
    assert "14 000" in c.get("/").text and "1 000 crédits" in c.get("/compte").text

    # Crédits épuisés : plus d'envoi possible
    many = [{"start": 1000 + i * 100, "end": 1000 + i * 100 + 80, "topic": f"t{i}", "score": 80} for i in range(19)]
    db.save_candidates("u1-vid", many)
    assert accounts.used_credits(cfg, db, user["id"]) == 1000 + 19 * 750 > 15_000 - 250
    with pytest.raises(ValueError, match="crédits"):
        accounts.check_room(cfg, db, db.user(user["id"]), 60)


class FakeProYouTube:
    """Chaîne YouTube d'un client Pro (fabrique appelée avec user_id)."""

    def __init__(self, uploads_on_channel=None):
        self.uploads, self.users = [], []
        self.channel = uploads_on_channel or []

    def __call__(self, cfg, user_id=None):
        self.users.append(user_id)
        return self

    def upload(self, body, path):
        self.uploads.append(body)
        return f"yt{len(self.uploads)}"

    def recent_uploads(self):
        return self.channel

    def channel_info(self):
        return "UCsuperchaine0000000000a", "Ma Super Chaîne"


def pro_client(site, db, cfg):
    from clipper import youtube

    c = client(site)
    signup(c, "pro@exemple.fr")
    user = activate(db, "pro@exemple.fr", plan="pro")
    youtube.token_path(cfg, user["id"]).write_text("{}")
    return c, user


def test_offre_pro_et_page_d_acces(site, db, cfg):
    page = client(site).get("/pro")
    assert page.status_code == 200 and "99 €" in page.text and "/inscription?offre=pro" in page.text
    assert "Publication directe sur votre chaîne YouTube" in client(site).get("/").text
    c = client(site)
    signup(c, "simple@exemple.fr")
    assert not accounts.has_youtube(cfg, activate(db, "simple@exemple.fr", plan="clipper"))
    assert c.get("/oauth/start", follow_redirects=False).status_code == 403
    assert accounts.has_youtube(cfg, activate(db, "simple@exemple.fr", plan="pro"))


def test_connexion_de_la_chaine_du_client(site, db, cfg, monkeypatch, hub):
    from clipper import youtube

    c = client(site)
    signup(c, "pro@exemple.fr")
    user = activate(db, "pro@exemple.fr", plan="pro")
    assert "Connecter ma chaîne YouTube" in c.get("/compte").text
    seen = {}

    def finish(cfg_, redirect, response, owner=None):
        seen["owner"] = owner
        youtube.token_path(cfg_, owner).write_text("{}")
    monkeypatch.setattr(webapp.youtube, "finish_web_auth", finish)
    monkeypatch.setattr(webapp.youtube, "YouTube", FakeProYouTube())
    r = c.get("/oauth/callback?code=x&state=y", follow_redirects=False)
    assert r.headers["location"] == "/compte?youtube=ok" and seen["owner"] == user["id"]
    u = db.user(user["id"])
    assert u["yt_channel"] == "Ma Super Chaîne" and u["yt_since"]
    # Le robot est branché : alertes YouTube demandées pour cette chaîne
    assert u["yt_channel_id"] == "UCsuperchaine0000000000a" and u["websub_until"]
    sub = hub.calls[-1]
    assert sub["hub.mode"] == "subscribe" and sub["hub.callback"].endswith(f"/websub/{user['id']}")
    assert sub["hub.topic"].endswith("channel_id=UCsuperchaine0000000000a")
    assert youtube.token_path(cfg, user["id"]) != youtube.token_path(cfg)  # pas la chaîne de l'admin
    assert "Ma Super Chaîne" in c.get("/compte").text
    assert c.post("/api/youtube/disconnect").status_code == 200
    assert not youtube.token_path(cfg, user["id"]).exists()


def test_publier_sur_youtube_en_un_bouton(site, db, cfg):
    from datetime import datetime, timedelta, timezone

    c, user = pro_client(site, db, cfg)
    db.add_video("upro-vid", "fichier:x.mp4", None, "Ma vidéo", 600, user_id=user["id"], fmt="vertical")
    db.update_video("upro-vid", status="en_revue")
    db.save_candidates("upro-vid", [{"start": 10, "end": 55, "topic": "Le secret", "score": 91}])
    clip = db.clips("upro-vid")[0]
    path = cfg.subdir("clips") / "upro-vid_1.mp4"
    path.write_bytes(b"x")
    db.update_clip(clip["id"], clip_path=str(path), title="Le secret", description="Une astuce en or.",
                   tags=["réussite", "petit business", "conseil"])
    assert "Publier sur YouTube" in c.get("/video/upro-vid").text
    r = c.post(f"/api/clip/{clip['id']}/youtube")
    assert r.status_code == 200 and "15 minutes" in r.json()["message"]
    assert publish.queue(db) == []  # pas dans la file de l'administrateur
    fake = FakeProYouTube()
    at = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    assert publish.publish(cfg, db, yt_factory=fake, at=at, user_id=user["id"]) == 1
    body = fake.uploads[0]
    assert fake.users == [user["id"]]
    assert body["snippet"]["title"] == "Le secret"
    assert body["snippet"]["description"].endswith("#Shorts #réussite #petitbusiness #conseil")
    assert body["status"]["privacyStatus"] == "private"
    assert body["status"]["publishAt"] == (at + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    assert db.clip(clip["id"])["status"] == "programme"
    assert "Publié sur YouTube" in c.get("/video/upro-vid").text
    # Un autre client ne peut pas publier ce clip
    other = client(site)
    signup(other, "autre@exemple.fr")
    activate(db, "autre@exemple.fr", plan="pro")
    assert other.post(f"/api/clip/{clip['id']}/youtube").status_code in (404, 409)


def test_nouvelles_videos_de_la_chaine_du_client(site, db, cfg, monkeypatch):
    from clipper import watch

    _, user = pro_client(site, db, cfg)
    db.update_user(user["id"], yt_since="2026-12-01T00:00:00Z")
    db.add_video("upro-old", "fichier:x.mp4", None, "x", 60, user_id=user["id"], fmt="vertical")
    db.save_candidates("upro-old", [{"start": 0, "end": 30, "topic": "t", "score": 80}])
    db.update_clip(db.clips("upro-old")[0]["id"], youtube_id="monclip0001", status="programme")
    fake = FakeProYouTube([
        {"id": "nouvelle001", "title": "Nouvelle vidéo", "published_at": "2026-12-09T10:00:00Z"},
        {"id": "ancienne001", "title": "Avant connexion", "published_at": "2026-11-20T10:00:00Z"},
        {"id": "monclip0001", "title": "Un clip publié par Clipper", "published_at": "2026-12-09T12:00:00Z"},
    ])
    monkeypatch.setattr(watch, "links_ok", lambda cfg: False)
    assert watch.check_user(cfg, db, db.user(user["id"]), yt_factory=fake) == 1
    v = db.video(accounts.video_prefix(user) + "nouvelle001")
    assert v["user_id"] == user["id"] and v["format"] == "vertical" and v["status"] == "attente_fichier"
    assert watch.check_user(cfg, db, db.user(user["id"]), yt_factory=fake) == 0  # pas de doublon


ATOM = """<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
 <entry>
  <id>yt:video:{vid}</id><yt:videoId>{vid}</yt:videoId><yt:channelId>{ch}</yt:channelId>
  <title>Ma nouvelle vidéo</title><published>{pub}</published><updated>{pub}</updated>
 </entry>
</feed>"""


def test_robot_alerte_youtube_puis_notification(site, db, cfg, monkeypatch):
    import hashlib
    import hmac

    from clipper import notify, pipeline, watch, websub
    from clipper.web import auth

    c, user = pro_client(site, db, cfg)
    db.update_user(user["id"], yt_since="2026-12-01T00:00:00Z", yt_channel_id="UCpro00000000000000000001")
    anon = client(site)
    # 1. Google vérifie l'abonnement
    topic = websub.topic("UCpro00000000000000000001")
    r = anon.get(f"/websub/{user['id']}", params={"hub.mode": "subscribe", "hub.topic": topic,
                                                  "hub.challenge": "abc123"})
    assert r.status_code == 200 and r.text == "abc123"
    assert anon.get(f"/websub/{user['id']}", params={"hub.mode": "subscribe", "hub.topic": "x",
                                                     "hub.challenge": "z"}).status_code == 404
    # 2. Alerte « nouvelle vidéo » signée par le hub
    body = ATOM.format(vid="nouvelle002", ch="UCpro00000000000000000001", pub="2026-12-10T08:00:00+00:00").encode()
    sig = hmac.new(websub.secret(auth.secret_key(cfg.data_dir), user["id"]).encode(), body, hashlib.sha1).hexdigest()
    sent = []
    monkeypatch.setattr(notify, "sender", lambda cfg_, sub, payload: sent.append(payload) or 201)
    db.add_push_sub(user["id"], "https://push.example/abc", "clé", "auth")
    monkeypatch.setattr(watch, "links_ok", lambda cfg_: False)
    assert anon.post(f"/websub/{user['id']}", content=body, headers={"X-Hub-Signature": "sha1=faux"}).json() == {"ok": False}
    r = anon.post(f"/websub/{user['id']}", content=body, headers={"X-Hub-Signature": f"sha1={sig}"})
    assert r.json()["added"] == 1
    vid = accounts.video_prefix(user) + "nouvelle002"
    assert db.video(vid)["status"] == "attente_fichier"
    assert sent[-1]["title"] == "🎬 Nouvelle vidéo repérée"  # sans proxy : on demande le fichier
    # Même alerte une deuxième fois (YouTube renvoie aussi les modifications) : pas de doublon
    assert anon.post(f"/websub/{user['id']}", content=body, headers={"X-Hub-Signature": f"sha1={sig}"}).json()["added"] == 0
    # 3. Clips prêts → « Vos clips sont prêts »
    db.save_candidates(vid, [{"start": 0, "end": 40, "topic": "t", "score": 90}])
    db.update_video(vid, status="decoupee")
    monkeypatch.setitem(pipeline.STEPS, "decoupee", ("miniatures", lambda c_, d, v: d.update_video(v, status="en_revue")))
    assert pipeline.process_video(cfg, db, vid)
    assert sent[-1]["title"] == "✅ 1 clip prêt !" and sent[-1]["url"] == f"/video/{vid}"
    # Appli désinstallée : l'abonnement est supprimé
    monkeypatch.setattr(notify, "sender", lambda cfg_, sub, payload: 410)
    notify.notify(cfg, db, user["id"], "t", "b")
    assert db.push_subs(user["id"]) == []


def test_activer_les_notifications(site, db, cfg, monkeypatch):
    from clipper import notify

    c = client(site)
    signup(c)
    activate(db, "client@exemple.fr")
    assert "Activer les notifications" in c.get("/compte").text
    key = c.get("/api/push/key").json()["key"]
    assert len(key) == 87  # clé publique P-256 non compressée, en base64 URL
    assert c.post("/api/push/subscribe", json={"endpoint": "http://pas-https"}).status_code == 400
    sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/xyz", "keys": {"p256dh": "p", "auth": "a"}}
    assert c.post("/api/push/subscribe", json=sub).status_code == 200
    monkeypatch.setattr(notify, "sender", lambda cfg_, s, payload: 201)
    assert c.post("/api/push/test").status_code == 200
    assert client(site).get("/api/push/key", follow_redirects=False).status_code in (302, 303, 401)


def test_renouvellement_des_alertes_youtube(site, db, cfg, hub, monkeypatch):
    from clipper import maintenance, websub

    _, user = pro_client(site, db, cfg)
    db.update_user(user["id"], yt_channel_id="UCpro00000000000000000001", yt_since="2026-12-01T00:00:00Z")
    assert websub.needs_renewal(db.user(user["id"]))
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "clipper.example")
    from clipper import watch

    monkeypatch.setattr(watch, "check_user", lambda *a, **k: 0)
    maintenance.pro_channels(cfg, db)
    assert hub.calls[-1]["hub.callback"] == f"https://clipper.example/websub/{user['id']}"
    assert not websub.needs_renewal(db.user(user["id"]))


def test_page_resultats(site, db, cfg):
    from clipper import results

    assert "Pour youtubeurs" not in client(site).get("/").text  # mention retirée du haut de la page
    c, user = pro_client(site, db, cfg)
    page = c.get("/resultats")
    assert page.status_code == 200 and "Vos résultats" in page.text and "Connecter ma chaîne YouTube" not in page.text
    db.add_video("upro-r", "fichier:x.mp4", None, "Vidéo", 600, user_id=user["id"], fmt="vertical")
    db.save_candidates("upro-r", [{"start": 0, "end": 30, "topic": "a", "score": 80},
                                  {"start": 100, "end": 160, "topic": "b", "score": 80},
                                  {"start": 300, "end": 345, "topic": "c", "score": 80}])
    a, b, _ = db.clips("upro-r")
    db.update_clip(a["id"], status="programme", youtube_id="ytA", title="Clip A")
    db.update_clip(b["id"], status="programme", youtube_id="ytB", title="Clip B")

    class Fake(FakeProYouTube):
        def video_stats(self, ids):
            return {"ytA": {"views": 1200, "likes": 80, "comments": 9}, "ytB": {"views": 15400, "likes": 900, "comments": 41}}
    fake = Fake()
    assert results.stale(db, user["id"])
    assert results.refresh(cfg, db, user["id"], yt_factory=fake) == 2 and fake.users == [user["id"]]
    assert not results.stale(db, user["id"])
    r = results.summary(cfg, db, db.user(user["id"]))
    assert r["clips"] == 3 and r["published"] == 2 and r["views"] == 16600 and r["likes"] == 980
    assert [t["title"] for t in r["top"]] == ["Clip B", "Clip A"]  # le plus vu en premier
    assert sum(m["n"] for m in r["monthly"]) == 3 and len(r["monthly"]) == 6
    page = c.get("/resultats").text
    assert "16 600" in page and "Clip B" in page and "15 400 vues" in page
    # Un client sans offre Pro voit ses chiffres, et l'invitation à passer Pro
    other = client(site)
    signup(other, "simple@exemple.fr")
    activate(db, "simple@exemple.fr")
    page = other.get("/resultats").text
    assert "Découvrir l'offre Pro" in page and "Clip B" not in page


def test_pages_legales_et_apercu_du_lien(site):
    c = client(site)
    page = c.get("/confidentialite")
    assert page.status_code == 200 and "security.google.com/settings/security/permissions" in page.text
    assert "youtube.com/t/terms" in page.text and "policies.google.com/privacy" in page.text
    home = c.get("/").text
    assert 'property="og:image"' in home and "/static/og.png" in home and "/confidentialite" in home
    assert c.get("/static/og.png").status_code == 200
    assert "Format YouTube 16:9" not in home and "Comment marchent les crédits" in home
    # Page introuvable : une vraie page dans le navigateur, du JSON pour l'interface
    signup(c)
    r = c.get("/nexiste-pas", headers={"accept": "text/html"})
    assert r.status_code == 404 and "Page introuvable" in r.text and "Retour à l'accueil" in r.text
    assert c.get("/api/clip/999999").status_code in (401, 302, 303, 404)


def test_changer_son_mot_de_passe(site, db):
    c = client(site)
    signup(c)
    assert c.post("/api/account/password", json={"old": "faux", "new": "nouveau123"}).status_code == 400
    assert c.post("/api/account/password", json={"old": "motdepasse1", "new": "court"}).status_code == 400
    assert c.post("/api/account/password", json={"old": "motdepasse1", "new": "nouveau123"}).status_code == 200
    assert accounts.authenticate(db, "client@exemple.fr", "nouveau123")
    assert not accounts.authenticate(db, "client@exemple.fr", "motdepasse1")


def test_supprimer_son_compte(site, db, cfg, monkeypatch):
    from clipper import youtube

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    fake = FakeStripe()
    monkeypatch.setattr(billing, "stripe_request", fake)
    c, user = pro_client(site, db, cfg)
    db.add_video("upro-del", "fichier:x.mp4", None, "Vidéo", 600, user_id=user["id"], fmt="vertical")
    db.save_candidates("upro-del", [{"start": 0, "end": 30, "topic": "a", "score": 80}])
    clip_file = cfg.subdir("clips") / "upro-del_1.mp4"
    clip_file.write_bytes(b"x")
    db.update_clip(db.clips("upro-del")[0]["id"], clip_path=str(clip_file))
    db.add_push_sub(user["id"], "https://push.example/1", "p", "a")
    assert "Supprimer mon compte" in c.get("/compte").text
    assert c.post("/api/account/delete", json={"password": "faux"}).status_code == 400
    r = c.post("/api/account/delete", json={"password": "motdepasse1"})
    assert r.status_code == 200
    assert ("DELETE", "/subscriptions/sub_1", {}) in fake.calls  # plus aucun prélèvement
    assert db.user(user["id"]) is None and db.video("upro-del") is None and db.clips("upro-del") == []
    assert not clip_file.exists() and db.push_subs(user["id"]) == []
    assert not youtube.token_path(cfg, user["id"]).exists()
    assert c.get("/compte", follow_redirects=False).status_code in (302, 303, 401)  # déconnecté
    assert "Votre compte a bien été supprimé" in client(site).get("/?compte=supprime").text


def test_trop_d_essais_de_mot_de_passe(site, db):
    c = client(site)
    signup(c)
    anon = client(site)
    for _ in range(8):
        anon.post("/login", data={"email": "client@exemple.fr", "password": "faux"}, follow_redirects=False)
    r = anon.post("/login", data={"email": "client@exemple.fr", "password": "motdepasse1"}, follow_redirects=False)
    assert r.headers["location"] == "/login?e=2"  # même le bon mot de passe attend 15 min
    assert "Trop d" in anon.get("/login?e=2").text
