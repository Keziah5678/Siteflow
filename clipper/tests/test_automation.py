"""Automatisations du business : publication automatique Pro, alertes, résumé du soir, tableau de bord."""

from datetime import datetime, timedelta, timezone

import pytest

from clipper import accounts, automation, billing, business, notify, publish
from tests.test_saas import FakeProYouTube, FakeStripe, activate, client, pro_client, signup, site  # noqa: F401


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(notify, "sender", lambda cfg_, sub, payload: out.append(payload) or 201)
    return out


def admin_device(db):
    db.add_push_sub(db.user_by_email("admin")["id"], "https://push.example/admin", "clé", "auth")


def pro_video(db, cfg, user, vid="upro-auto", scores=(95, 80, 60)):
    db.add_video(vid, "fichier:x.mp4", None, "Ma grande vidéo", 1200, user_id=user["id"], fmt="vertical")
    db.update_video(vid, status="en_revue")
    db.save_candidates(vid, [{"start": 10 + 60 * i, "end": 50 + 60 * i, "topic": f"Sujet {i}", "score": s}
                             for i, s in enumerate(scores)])
    for i, clip in enumerate(db.clips(vid)):
        path = cfg.subdir("clips") / f"{vid}_{i}.mp4"
        path.write_bytes(b"x")
        db.update_clip(clip["id"], clip_path=str(path), title=f"Titre {i}", description="d", tags=["astuce"])
    return vid


def test_publication_automatique_des_meilleurs_clips(site, db, cfg, sent):
    c, user = pro_client(site, db, cfg)
    assert "Publication automatique" in c.get("/compte").text
    assert c.post("/api/account/auto-publish", json={"count": 9}).status_code == 400
    assert c.post("/api/account/auto-publish", json={"count": 2}).status_code == 200
    assert db.user(user["id"])["auto_pub"] == 2
    vid = pro_video(db, cfg, user)
    assert publish.auto_queue(cfg, db, vid) == 2  # le clip noté 60 reste en candidat
    chosen = sorted(c_["score"] for c_ in db.clips(vid, ["valide"]))
    assert chosen == [80, 95]
    fake = FakeProYouTube()
    at = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    assert publish.publish(cfg, db, yt_factory=fake, at=at, user_id=user["id"]) == 2
    slots = sorted(datetime.fromisoformat(c_["publish_at"]) for c_ in db.clips(vid, ["programme"]))
    assert slots[0] == at + timedelta(minutes=15)
    assert slots[1] - slots[0] == timedelta(hours=3)  # espacés pour ne pas inonder les abonnés


def test_pas_de_publication_automatique_sans_reglage(site, db, cfg):
    c, user = pro_client(site, db, cfg)
    vid = pro_video(db, cfg, user)
    assert publish.auto_queue(cfg, db, vid) == 0
    # Un client sans offre Pro ne peut pas l'activer
    other = client(site)
    signup(other, "simple@exemple.fr")
    activate(db, "simple@exemple.fr", plan="clipper")
    assert other.post("/api/account/auto-publish", json={"count": 2}).status_code in (400, 403)


def test_video_prete_publie_et_previent(site, db, cfg, sent, monkeypatch):
    c, user = pro_client(site, db, cfg)
    db.update_user(user["id"], auto_pub=1)
    db.add_push_sub(user["id"], "https://push.example/pro", "clé", "auth")
    vid = pro_video(db, cfg, user)
    calls = []
    monkeypatch.setattr(publish, "publish", lambda cfg_, db_, user_id=None: calls.append(user_id) or 1)
    automation.on_video_ready(cfg, db, vid)
    assert calls == [user["id"]]
    assert sent[-1]["title"] == "✅ 3 clip(s) prêt(s) !" and "part(ent) sur votre chaîne" in sent[-1]["body"]


def test_alerte_credits_une_fois_par_mois(site, db, cfg, sent):
    c = client(site)
    signup(c)
    user = activate(db, "client@exemple.fr", plan="essentiel")  # 15 000 crédits
    db.add_push_sub(user["id"], "https://push.example/c", "clé", "auth")
    db.add_video("uc-v1", "fichier:x.mp4", None, "V", 3600, user_id=user["id"], fmt="vertical")
    def clips(a, b):
        return [{"start": 100 * i, "end": 100 * i + 85, "topic": "t", "score": 80} for i in range(a, b)]
    db.save_candidates("uc-v1", clips(0, 15))  # 15 × 750
    assert not automation.credits_check(cfg, db, db.user(user["id"]))  # 11 250 < 12 000
    db.save_candidates("uc-v1", clips(15, 17))  # 12 750
    assert automation.credits_check(cfg, db, db.user(user["id"]))
    assert sent[-1]["title"] == "⚡ Crédits bientôt épuisés" and "2\u202f250 crédits" in sent[-1]["body"]
    assert not automation.credits_check(cfg, db, db.user(user["id"]))  # déjà prévenu ce mois-ci


def test_alertes_admin_limitees(site, db, cfg, sent):
    admin_device(db)
    assert automation.admin_alert(cfg, db, "pause", "⚠️ Pause", "clé manquante")
    assert not automation.admin_alert(cfg, db, "pause", "⚠️ Pause", "clé manquante")
    assert automation.admin_alert(cfg, db, "autre", "Autre", "x")
    assert [p["title"] for p in sent] == ["⚠️ Pause", "Autre"]


def test_resume_du_soir(site, db, cfg, sent):
    admin_device(db)
    signup(client(site))
    activate(db, "client@exemple.fr", plan="clipper")
    morning = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)   # 10 h à Paris
    evening = datetime(2026, 12, 10, 20, 30, tzinfo=timezone.utc)  # 21 h 30 à Paris
    assert not automation.daily_summary(cfg, db, morning)
    assert automation.daily_summary(cfg, db, evening)
    assert sent[-1]["title"] == "📊 Votre journée Clipper" and "1 abonné(s), 49 €/mois" in sent[-1]["body"]
    assert not automation.daily_summary(cfg, db, evening + timedelta(hours=1))  # une fois par jour


def test_nouveau_client_annonce_a_l_admin(site, db, cfg, sent, monkeypatch):
    admin_device(db)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    fake = FakeStripe()
    monkeypatch.setattr(billing, "stripe_request", fake)
    c = client(site)
    signup(c)
    fake.user_id = str(db.user_by_email("client@exemple.fr")["id"])
    c.get("/compte?session=cs_test_1")
    assert sent[-1]["title"] == "💶 Nouveau client !" and "Créateur annuel" in sent[-1]["body"]
    n = len(sent)
    c.get("/compte?session=cs_test_1")  # retour rechargé : pas d'annonce en double
    assert len(sent) == n


def test_reglages_business_et_pas_d_essai_gratuit(site, db, cfg, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    fake = FakeStripe()
    monkeypatch.setattr(billing, "stripe_request", fake)
    billing._prices.clear()
    admin = client(site)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    assert admin.post("/api/settings/business", json={"vat_pct": 99}).status_code == 400
    assert admin.post("/api/settings/business", json={"hosting_eur": "5,5"}).status_code == 200
    assert business.settings(cfg)["hosting_eur"] == 5.5
    c = client(site)
    signup(c)
    assert c.post("/api/checkout", json={"plan": "clipper", "interval": "month"}).status_code == 200
    session = [d for m, p, d in fake.calls if p == "/checkout/sessions"][-1]
    assert "trial_period_days" not in session["subscription_data"]
    assert "essai gratuit" not in client(site).get("/").text
    assert c.post("/api/settings/business", json={"vat_pct": 0}).status_code in (401, 403)


def test_tableau_de_bord_business(site, db, cfg):
    for email, plan in (("a@exemple.fr", "clipper"), ("b@exemple.fr", "essentiel"), ("c@exemple.fr", "pro")):
        signup(client(site), email)
        activate(db, email, plan=plan)
    db.update_user(db.user_by_email("c@exemple.fr")["id"], billing="year")
    signup(client(site), "d@exemple.fr")  # sans abonnement
    a = db.user_by_email("a@exemple.fr")
    db.add_video("ua-v", "fichier:x.mp4", None, "V", 600, user_id=a["id"])
    db.add_cost("ua-v", "anthropic", "selection", 2.0)
    b = business.summary(cfg, db)
    assert b["active"] == 3 and b["accounts"] == 4
    assert b["mrr_ttc"] == pytest.approx(49 + 19 + 990 / 12)
    assert b["variable"] == pytest.approx(2.0 * 0.92)
    a_row = next(c_ for c_ in b["clients"] if c_["email"] == "a@exemple.fr")
    assert a_row["revenue"] == 49 and a_row["margin"] == pytest.approx(49 - 1.84)
    assert b["by_plan"]["pro"]["n"] == 1 and b["break_even"] == 1
    admin = client(site)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    page = admin.get("/resultats").text
    assert "Revenu mensuel" in page and "Rentabilité par client" in page and "a@exemple.fr" in page
    c = client(site)
    c.post("/login", data={"email": "a@exemple.fr", "password": "motdepasse1"})
    assert "Rentabilité par client" not in c.get("/resultats").text


def test_video_en_pause_message_rassurant(site, db, cfg, sent, monkeypatch):
    from clipper import pipeline
    from clipper.config import ConfigError

    admin_device(db)
    c = client(site)
    signup(c)
    user = activate(db, "client@exemple.fr")
    db.add_video("uc-pause", "fichier:x.mp4", None, "Ma vidéo", 600, user_id=user["id"], fmt="vertical")
    db.update_video("uc-pause", status="telechargee")

    def no_key(cfg_, d, v):
        raise ConfigError("Clé absente : DEEPGRAM_API_KEY")
    monkeypatch.setitem(pipeline.STEPS, "telechargee", ("transcription", no_key))
    with pytest.raises(ConfigError):
        pipeline.process_video(cfg, db, "uc-pause")
    assert db.video("uc-pause")["paused"] and not db.video("uc-pause")["error"]
    page = c.get("/").text
    assert "En file d&#39;attente" in page or "En file d'attente" in page
    assert "DEEPGRAM" not in page  # le client ne voit pas les détails techniques
    assert sent[-1]["title"] == "⚠️ Clipper est en pause"
    # La clé revient : la vidéo repart et le message disparaît
    monkeypatch.setitem(pipeline.STEPS, "telechargee", ("transcription", lambda c_, d, v: d.update_video(v, status="en_revue")))
    assert pipeline.process_video(cfg, db, "uc-pause")
    assert db.video("uc-pause")["paused"] is None
