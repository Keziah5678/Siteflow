"""Concours de la semaine : inscription vérifiée, classement sur les vues gagnées, clôture, lots."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from clipper import accounts, billing, contest, growth
from clipper.web import app as webapp
from tests.test_saas import FakeStripe, activate

MONDAY = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)  # semaine 2026-W50


class FakeReader:
    """Vidéos YouTube simulées : {id: {...}} modifiables par le test."""

    def __init__(self):
        self.videos: dict[str, dict] = {}

    def __call__(self, cfg):
        return self

    def details(self, ids):
        return {i: dict(self.videos[i]) for i in ids if i in self.videos}

    def add(self, vid, code, views=0, duration=50, likes=None, privacy="public", desc=None):
        self.videos[vid] = {"views": views, "likes": views // 20 if likes is None else likes, "duration": duration,
                            "privacy": privacy, "published_at": "2099-01-01T00:00:00Z", "title": "Clip",
                            "description": f"Fait avec Clipper https://site/r/{code}" if desc is None else desc}


@pytest.fixture
def yt(monkeypatch):
    fake = FakeReader()
    monkeypatch.setattr(contest, "YouTubeReader", fake)
    return fake


def member(db, cfg, email, n=1):
    """Abonné avec une vidéo et n clips de 50 s."""
    uid = accounts.create_user(db, email, "motdepasse1")
    user = activate(db, email)
    vid = f"u{uid}-vid"
    db.add_video(vid, "fichier:x.mp4", None, "Vidéo", 600, user_id=uid, fmt="vertical")
    db.save_candidates(vid, [{"start": 10 + 100 * i, "end": 60 + 100 * i, "topic": f"Sujet {i}", "score": 90}
                             for i in range(n)])
    for c in db.clips(vid):
        path = cfg.subdir("clips") / f"{vid}_{c['id']}.mp4"
        path.write_bytes(b"x")
        db.update_clip(c["id"], clip_path=str(path))
    return db.user(uid), db.clips(vid), growth.ref_code(db, user)


def test_semaines():
    week, start, end = contest.week_of(MONDAY)
    assert week == "2026-W50" and start == datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)
    assert end - start == timedelta(days=7) and contest.week_label(week) == "du 07/12 au 13/12"
    assert contest.video_id("https://youtube.com/shorts/abcdefghijk?feature=share") == "abcdefghijk"
    assert contest.video_id("https://youtu.be/abcdefghijk") == "abcdefghijk"
    assert contest.video_id("https://tiktok.com/@x/video/1") is None


def test_inscription_verifiee(cfg, db, yt):
    cfg.save_override("contest.enabled", True)
    alice, clips, code = member(db, cfg, "alice@exemple.fr", n=3)
    clip = clips[0]
    enter = lambda vid, c=clip, alias="Alice": contest.enter(  # noqa: E731
        cfg, db, db.user(alice["id"]), c, f"https://youtube.com/shorts/{vid}", alias, at=MONDAY)

    def refused(vid, needle, **kw):
        with pytest.raises(contest.ContestError, match=needle):
            enter(vid, **kw)

    refused("x" * 11, "introuvable")
    yt.add("privee00001", code, privacy="unlisted")
    refused("privee00001", "pas publique")
    yt.add("tropcourte1", code, duration=20)
    refused("tropcourte1", "durée du clip")
    yt.add("sanslien001", code, desc="Ma vidéo")
    refused("sanslien001", "lien de parrainage")
    yt.add("autrecode01", "zzzzzz")
    refused("autrecode01", "lien de parrainage")  # la vidéo de quelqu'un d'autre
    yt.add("bonne000001", code, views=100)
    refused("bonne000001", "Pseudo", alias="a")
    refused("bonne000001", "vie privée", alias="alice@mail.fr")
    assert enter("bonne000001")
    refused("bonne000001", "déjà inscrite", c=clips[1])
    yt.add("bonne000002", code)
    refused("bonne000002", "déjà inscrit")  # même clip
    # Un autre abonné ne peut pas inscrire la même vidéo, même avec son propre clip.
    bob, bclips, bcode = member(db, cfg, "bob@exemple.fr")
    with pytest.raises(contest.ContestError, match="déjà inscrite"):
        contest.enter(cfg, db, bob, bclips[0], "https://youtu.be/bonne000001", "Bob", at=MONDAY)
    # Abonnement arrêté : plus d'inscription.
    db.update_user(bob["id"], sub_status="canceled")
    yt.add("bob00000001", bcode)
    with pytest.raises(contest.ContestError, match="réservé aux abonnés"):
        contest.enter(cfg, db, db.user(bob["id"]), bclips[0], "https://youtu.be/bob00000001", "Bob", at=MONDAY)
    # Concours fermé : « bientôt » pour les clients.
    cfg.save_override("contest.enabled", False)
    with pytest.raises(contest.ContestError, match="bientôt"):
        enter("bonne000002", c=clips[1])


def test_limite_de_clips(cfg, db, yt):
    cfg.save_override("contest.enabled", True)
    cfg.save_override("contest.max_entries", 2)
    user, clips, code = member(db, cfg, "max@exemple.fr", n=3)
    for i in range(3):
        yt.add(f"limite00{i:03d}", code)
    for i in range(2):
        contest.enter(cfg, db, user, clips[i], f"https://youtu.be/limite00{i:03d}", "Max", at=MONDAY)
    with pytest.raises(contest.ContestError, match="2 clips maximum"):
        contest.enter(cfg, db, user, clips[2], "https://youtu.be/limite00002", "Max", at=MONDAY)


def test_classement_cloture_et_lots(cfg, db, yt, monkeypatch):
    cfg.save_override("contest.enabled", True)
    cfg.save_override("contest.min_views", 100)
    stripe = FakeStripe()
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setattr(billing, "stripe_request", stripe)
    people = []
    for i, name in enumerate(["Ana", "Ben", "Cyd", "Dan", "Eve"]):
        user, clips, code = member(db, cfg, f"{name.lower()}@exemple.fr", n=2)
        db.update_user(user["id"], stripe_customer=f"cus_{name}")
        vid = f"{name.lower()}clip0001"[:11]
        yt.add(vid, code, views=1000)  # vues d'avant l'inscription : elles ne comptent pas
        contest.enter(cfg, db, user, clips[0], f"https://youtu.be/{vid}", name, at=MONDAY)
        people.append((user, vid))
    # Ben a un 2e clip : seul son meilleur compte.
    ben, ben_vid = people[1]
    yt.add("benclip0002", growth.ref_code(db, ben), views=0)
    contest.enter(cfg, db, ben, db.clips(f"u{ben['id']}-vid")[1], "https://youtu.be/benclip0002", "Ben", at=MONDAY)
    gains = {"anaclip0001": 900, "benclip0001": 300, "benclip0002": 5000, "cydclip0001": 2000,
             "danclip0001": 50, "eveclip0001": 1500}
    for vid, g in gains.items():
        yt.videos[vid]["views"] += g
    yt.videos["eveclip0001"]["likes"] = 0  # vues suspectes
    contest.refresh(cfg, db)
    live = contest.ranking(db, "2026-W50")
    assert [(r["alias"], r["score"]) for r in live[:4]] == [("Ben", 5000), ("Cyd", 2000), ("Eve", 1500), ("Ana", 900)]
    assert len([r for r in live if r["alias"] == "Ben"]) == 1

    # Pas de clôture pendant la semaine ; le lundi suivant, classement figé (Dan sous le seuil).
    assert contest.close_due(cfg, db, at=MONDAY + timedelta(days=2)) == []
    assert contest.close_due(cfg, db, at=MONDAY + timedelta(days=7)) == ["2026-W50"]
    assert contest.close_due(cfg, db, at=MONDAY + timedelta(days=7, hours=1)) == []  # une seule fois
    board = contest.podium(cfg, db, "2026-W50")
    assert [r["alias"] for r in board] == ["Ben", "Cyd", "Eve", "Ana"]
    assert [r["place"] for r in board] == [1, 2, 3, None] and board[2]["flag"]
    assert board[0]["prize"]["label"] == "Carte cadeau de 150 €"

    # Eve disqualifiée (vues achetées) : Ana monte sur le podium et prend le 3e lot.
    contest.disqualify(cfg, db, "2026-W50", 3, "Vues artificielles")
    board = contest.podium(cfg, db, "2026-W50")
    assert [(r["alias"], r["place"]) for r in board if r["place"]] == [("Ben", 1), ("Cyd", 2), ("Ana", 3)]
    with pytest.raises(contest.ContestError):
        contest.validate(cfg, db, "2026-W50", 3)  # Eve n'est plus sur le podium

    # 1er : carte cadeau envoyée à la main, gagnant prévenu dans sa conversation.
    assert contest.validate(cfg, db, "2026-W50", 1)["status"] == "valide"
    msg = db.conn.execute("SELECT content FROM support WHERE user_id=? AND role='admin'", (ben["id"],)).fetchone()[0]
    assert "Carte cadeau de 150 €" in msg and "1er" in msg
    contest.mark_sent(cfg, db, "2026-W50", 1)
    # 3e : un mois offert, crédité tout seul sur Stripe.
    ana = people[0][0]
    assert contest.validate(cfg, db, "2026-W50", 4)["status"] == "envoye"
    credits = [(p, d["amount"]) for m, p, d in stripe.calls if p.endswith("/balance_transactions")]
    assert credits == [(f"/customers/cus_Ana/balance_transactions", -4900)]
    with pytest.raises(contest.ContestError):
        contest.validate(cfg, db, "2026-W50", 4)  # jamais deux fois
    assert [r["alias"] for r in contest.winners(cfg, db)[0]["rows"]] == ["Ben", "Ana"]

    # La semaine suivante repart de zéro avec les mêmes clips.
    assert contest.ranking(db, "2026-W51")[0]["score"] == 0
    yt.videos["cydclip0001"]["views"] += 40
    contest.refresh(cfg, db)
    assert contest.ranking(db, "2026-W51")[0]["alias"] == "Cyd"
    # Vidéo passée en privé : retirée du concours.
    yt.videos["cydclip0001"]["privacy"] = "private"
    contest.refresh(cfg, db)
    assert all(r["alias"] != "Cyd" for r in contest.ranking(db, "2026-W51"))


def test_reglages_des_lots(cfg):
    with pytest.raises(contest.ContestError, match="entre 0 et 150"):
        contest.save_settings(cfg, {"prizes": [{"label": "A", "value": 200}] * 3})
    contest.save_settings(cfg, {"prizes": [{"label": "Casque", "value": 120, "kind": "cadeau"},
                                           {"label": "30 € de crédit", "value": 30, "kind": "credit"},
                                           {"label": "Mois offert", "value": 0, "kind": "mois"}],
                                "min_views": 1000, "enabled": True})
    assert contest.enabled(cfg) and contest.min_views(cfg) == 1000
    assert [p["label"] for p in contest.prizes(cfg)] == ["Casque", "30 € de crédit", "Mois offert"]


@pytest.fixture
def site(cfg, monkeypatch):
    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, *a: True)
    return webapp.create_app(cfg)


def test_pages_du_concours(site, cfg, db, yt):
    visitor = TestClient(site, base_url="https://testserver")
    page = visitor.get("/concours").text
    assert "Prochainement" in page and "Carte cadeau de 150 €" in page and "Classement en direct" not in page
    assert "Prochainement" in visitor.get("/").text and visitor.get("/concours/reglement").status_code == 200
    user, clips, code = member(db, cfg, "zoe@exemple.fr")
    c = TestClient(site, base_url="https://testserver")
    c.post("/login", data={"email": "zoe@exemple.fr", "password": "motdepasse1"})
    assert "Inscrire un clip" not in c.get("/concours").text  # fermé pour les clients
    yt.add("zoeclip0001", code, views=10)
    body = {"clip_id": clips[0]["id"], "url": "https://youtu.be/zoeclip0001", "alias": "Zoé"}
    assert c.post("/api/contest/enter", json=body).status_code == 400
    assert c.post("/api/admin/contest/settings", json={"enabled": True}).status_code == 403
    admin = TestClient(site, base_url="https://testserver")
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    assert "Gestion du concours" in admin.get("/concours").text
    assert admin.post("/api/admin/contest/settings", json={"enabled": True}).json()["enabled"] is True
    page = c.get("/concours").text
    assert "Inscrire un clip" in page and f"/r/{code}" in page and "Prochainement" not in page
    assert c.post("/api/contest/enter", json=body).status_code == 200
    page = c.get("/concours").text
    assert "Zoé" in page and "Mes clips inscrits" in page
    # Le clip d'un autre compte est introuvable.
    other, oclips, _ = member(db, cfg, "max@exemple.fr")
    assert c.post("/api/contest/enter", json={**body, "clip_id": oclips[0]["id"]}).status_code == 404
    entry = db.conn.execute("SELECT id FROM contest_entries").fetchone()[0]
    assert c.post(f"/api/contest/withdraw/{entry}", json={}).status_code == 200
    assert "concours" in visitor.get("/sitemap.xml").text
