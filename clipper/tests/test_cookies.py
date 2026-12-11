"""Cookies YouTube (gratuit) puis proxy en secours : formats, état, ouverture des liens, alertes."""

import json
import time

import pytest

from clipper import automation, cookies, ingest, maintenance, watch

FUTURE = int(time.time()) + 200 * 86400
NETSCAPE = (
    "# Netscape HTTP Cookie File\n"
    f".youtube.com\tTRUE\t/\tTRUE\t{FUTURE}\tSAPISID\tabc\n"
    f"#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t{FUTURE}\t__Secure-3PSID\tdef\n"
    f".facebook.com\tTRUE\t/\tTRUE\t{FUTURE}\tc_user\tprive\n"
)


@pytest.fixture(autouse=True)
def server_mode(cfg, monkeypatch):
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    monkeypatch.delenv("CLIPPER_PROXY", raising=False)
    monkeypatch.setattr(type(cfg), "server_mode", property(lambda self: True))


def test_formats_acceptes_et_filtres(cfg):
    st = cookies.save(cfg, NETSCAPE)
    assert st["count"] == 2 and not st["expired"] and st["expires_label"]
    saved = cookies.path(cfg).read_text()
    assert "facebook" not in saved and saved.startswith("# Netscape")
    as_json = json.dumps([{"domain": ".youtube.com", "name": "LOGIN_INFO", "value": "x", "path": "/",
                           "secure": True, "expirationDate": FUTURE + 0.5}])
    assert cookies.save(cfg, as_json)["count"] == 1
    assert cookies.save(cfg, "Cookie: SID=a; HSID=b; PREF=c")["count"] == 3


@pytest.mark.parametrize("bad,msg", [("", "vide"), ("PREF=f6=40", "compte connecté"), ("bonjour", "Aucun cookie"),
                                      (".facebook.com\tTRUE\t/\tTRUE\t0\tc_user\tx", "Aucun cookie YouTube"),
                                      ("[{oups", "illisible")])
def test_contenus_refuses(cfg, bad, msg):
    with pytest.raises(ValueError, match=msg):
        cookies.save(cfg, bad)
    assert not cookies.path(cfg).exists()


def test_liens_ouverts_puis_fermes_si_youtube_refuse(cfg):
    assert not watch.links_ok(cfg)
    cookies.save(cfg, NETSCAPE)
    assert watch.links_ok(cfg)
    cookies.mark(cfg, False, "Sign in to confirm you're not a bot")
    assert not watch.links_ok(cfg)
    cookies.save(cfg, NETSCAPE)  # nouveaux cookies : rouvert
    assert watch.links_ok(cfg)
    expired = NETSCAPE.replace(str(FUTURE), str(int(time.time()) - 10))
    cookies.save(cfg, expired)
    assert cookies.status(cfg)["expired"] and not watch.links_ok(cfg)


class FakeYDL:
    """yt-dlp simulé : bloque sans proxy, passe avec."""
    calls: list = []

    def __init__(self, opts, use_proxy, block_direct=True, error="Sign in to confirm you're not a bot"):
        self.opts, self.use_proxy, self.block_direct, self.error = opts, use_proxy, block_direct, error

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download):
        FakeYDL.calls.append((self.use_proxy, self.opts.get("format")))
        if self.block_direct and not self.use_proxy:
            raise RuntimeError("ERROR: " + self.error)
        return {"id": "x", "title": "T"}


def test_proxy_seulement_en_secours(cfg, db, monkeypatch):
    alerts = []
    monkeypatch.setattr(automation, "admin_alert", lambda *a, **k: alerts.append(a[2]))
    cfg.save_override("ingest.proxy", "http://u:p@proxy.exemple:8000")
    cookies.save(cfg, NETSCAPE)
    FakeYDL.calls = []
    monkeypatch.setattr(ingest, "_ydl", lambda c, o, use_proxy=True: FakeYDL(o, use_proxy))
    info = ingest.extract(cfg, "https://www.youtube.com/watch?v=x", {"format": "bv*[height<=1080]"}, True)
    assert info["id"] == "x"
    assert FakeYDL.calls[0][0] is False and FakeYDL.calls[1][0] is True
    assert "1080" in FakeYDL.calls[1][1]  # proxy facturé au Go : 1080p maximum (réglage ingest.proxy_max_height)
    assert alerts == ["cookies"] and cookies.status(cfg)["ok"] is False

    # Les cookies marchent : le proxy n'est pas utilisé du tout.
    FakeYDL.calls = []
    monkeypatch.setattr(ingest, "_ydl", lambda c, o, use_proxy=True: FakeYDL(o, use_proxy, block_direct=False))
    ingest.extract(cfg, "https://www.youtube.com/watch?v=x", {}, False)
    assert FakeYDL.calls == [(False, None)] and cookies.status(cfg)["ok"] is True

    # Vidéo privée : pas la peine de payer le proxy.
    FakeYDL.calls = []
    monkeypatch.setattr(ingest, "_ydl", lambda c, o, use_proxy=True: FakeYDL(o, use_proxy, error="Private video"))
    with pytest.raises(Exception, match="Private"):
        ingest.extract(cfg, "https://www.youtube.com/watch?v=x", {}, False)
    assert len(FakeYDL.calls) == 1


def test_verification_quotidienne(cfg, db, monkeypatch):
    import clipper.selftest as st

    alerts = []
    monkeypatch.setattr(automation, "admin_alert", lambda *a, **k: alerts.append(a[2]))
    assert maintenance.check_cookies(cfg, db) is None  # pas de cookies : rien à faire
    cookies.save(cfg, NETSCAPE)
    monkeypatch.setattr(st, "_try", lambda *a, **k: "OK (12 formats)")
    assert maintenance.check_cookies(cfg, db) is True
    assert maintenance.check_cookies(cfg, db) is None  # déjà testé aujourd'hui
    monkeypatch.setattr(st, "_try", lambda *a, **k: "ÉCHEC : Sign in to confirm you're not a bot")
    assert maintenance.check_cookies(cfg, db, every_hours=0) is False
    assert alerts == ["cookies"] and not watch.links_ok(cfg)


def test_reglages_cookies_et_proxy(cfg, monkeypatch):
    from fastapi.testclient import TestClient

    from clipper.web import app as webapp

    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, *a: True)
    c = TestClient(webapp.create_app(cfg), base_url="https://testserver")
    c.post("/login", data={"email": "admin", "password": "secret-test"})
    page = c.get("/settings").text
    assert "Liens YouTube et plateformes" in page and "Fermée" in page
    assert c.post("/api/settings/cookies", json={"content": "n'importe quoi"}).status_code == 400
    r = c.post("/api/settings/cookies", json={"content": NETSCAPE})
    assert r.status_code == 200 and r.json()["status"]["count"] == 2
    assert "✓ Ouverte aux clients" in c.get("/settings").text
    assert c.get("/aide/cookies").status_code == 200
    assert c.post("/api/settings/publish", json={"proxy": "pas une adresse"}).status_code == 400
    assert c.post("/api/settings/publish", json={"proxy": "http://u:p@gate.exemple.com:7000",
                                                 "proxy_mode": "toujours"}).status_code == 200
    assert cfg.get("ingest.proxy_mode") == "toujours"
    assert c.post("/api/settings/cookies", json={"remove": True}).status_code == 200
    assert not cookies.path(cfg).exists()
