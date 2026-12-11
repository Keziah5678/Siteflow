"""Mesure d'audience sans cookie (PostHog) : pages vues, parcours client, jamais l'admin ni les robots."""

import json

import pytest

from clipper import analytics
from tests.test_croissance import ANDROID, device, site, stripe, subscribe  # noqa: F401 — fixtures


@pytest.fixture
def sent(cfg, monkeypatch):
    """Active la mesure et capture les envois (synchrones, sans réseau)."""
    cfg.data["analytics"] = {"posthog_key": "phc_test", "posthog_host": "https://eu.i.posthog.com"}
    out = []

    class SyncThread:
        def __init__(self, target, daemon=True):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(analytics.threading, "Thread", SyncThread)
    monkeypatch.setattr(analytics, "_post", lambda url, body: out.append((url, json.loads(body))))
    return out


def events(sent):
    return [b["event"] for _, b in sent]


def test_visiteur_sans_cookie(site, sent):
    c = device(site)
    r = c.get("/?utm_source=tiktok&utm_campaign=leo", headers={"referer": "https://www.tiktok.com/@clipper"})
    assert r.status_code == 200
    url, body = sent[-1]
    assert url == "https://eu.i.posthog.com/i/v0/e/" and body["event"] == "$pageview"
    p = body["properties"]
    assert body["distinct_id"].startswith("v-") and p["$process_person_profile"] is False
    assert p["utm_source"] == "tiktok" and p["$referring_domain"] == "www.tiktok.com" and p["appareil"] == "mobile"
    assert p["$pathname"] == "/" and "?" not in p["$current_url"]
    # aucun cookie de mesure posé
    assert not any("posthog" in k or k.startswith("ph_") for k in r.cookies.keys())
    # même visiteur le même jour = même identifiant ; l'API, les fichiers et les robots ne comptent pas
    c.get("/ambassadeurs")
    assert sent[-1][1]["distinct_id"] == body["distinct_id"]
    n = len(sent)
    c.get("/robots.txt")
    c.get("/static/style.css")
    device(site, {"user-agent": "Googlebot/2.1"}).get("/")
    assert len(sent) == n


def test_parcours_inscription_abonnement(site, sent, db, stripe):
    c = device(site, ANDROID)
    c.get("/")
    visitor = sent[-1][1]["distinct_id"]
    subscribe(c, db, "lea@exemple.fr")
    uid = db.user_by_email("lea@exemple.fr")["id"]
    ev = events(sent)
    assert "$identify" in ev and "inscription" in ev and "abonnement_active" in ev
    ident = next(b for _, b in sent if b["event"] == "$identify")
    assert ident["distinct_id"] == f"u{uid}" and ident["properties"]["$anon_distinct_id"] == visitor
    act = next(b for _, b in sent if b["event"] == "abonnement_active")
    assert act["properties"]["offre"] == "clipper"
    # jamais l'e-mail dans ce qui part chez PostHog
    assert "lea@exemple.fr" not in json.dumps([b for _, b in sent])


def test_admin_jamais_mesure(site, sent):
    c = device(site)
    c.post("/login", data={"email": "admin", "password": "secret-test"})
    n = len(sent)
    c.get("/")
    c.get("/resultats")
    assert len(sent) == n


def test_rien_hors_serveur(cfg, monkeypatch):
    monkeypatch.delenv("CLIPPER_SERVER", raising=False)
    cfg.data["analytics"] = {"posthog_key": "phc_test"}
    assert not analytics.enabled(cfg)
    cfg.data["analytics"]["local"] = True
    assert analytics.enabled(cfg)
    assert analytics.device("Mozilla/5.0 (iPad; CPU OS 17_0)") == "tablette"
    assert analytics.is_bot("") and analytics.is_bot("facebookexternalhit/1.1")
