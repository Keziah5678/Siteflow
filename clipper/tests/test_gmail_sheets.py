"""Gmail par Composio (simulé), récap du soir par e-mail, tableaux pour Google Sheets."""

from datetime import datetime, timezone

import pytest

from clipper import accounts, automation, composio, mailer, sheets
from clipper.web import auth
from tests.test_saas import activate, client, signup, site  # noqa: F401


class FakeComposio:
    def __init__(self):
        self.calls = []

    def __call__(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "key": (headers or {}).get("x-api-key"), **(json or {})})
        data = {"emailAddress": "patron@gmail.com"} if url.endswith("GMAIL_GET_PROFILE") else {}
        return type("R", (), {"status_code": 200, "text": "", "json": lambda s: {"successful": True, "data": data}})()


@pytest.fixture
def gmail(monkeypatch):
    fake = FakeComposio()
    monkeypatch.setattr(composio.httpx, "post", fake)
    monkeypatch.setenv("COMPOSIO_API_KEY", "ak_test")
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    composio._me.clear()
    return fake


def test_les_emails_partent_de_gmail(cfg, db, gmail):
    uid = accounts.create_user(db, "client@exemple.fr", "motdepasse1")
    assert mailer.via(cfg) == "gmail"
    assert mailer.welcome(cfg, db.user(uid), "Créateur")
    call = gmail.calls[-1]
    assert call["url"].endswith("/GMAIL_SEND_EMAIL") and call["key"] == "ak_test" and call["user_id"] == "clipper"
    assert call["arguments"]["recipient_email"] == "client@exemple.fr" and call["arguments"]["is_html"] is True


def test_resend_si_on_le_choisit(cfg, gmail, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    cfg.save_override("email.via", "resend")
    assert mailer.via(cfg) == "resend"


def test_gmail_refuse_ne_bloque_pas(cfg, monkeypatch):
    monkeypatch.setenv("COMPOSIO_API_KEY", "ak_test")
    monkeypatch.setattr(composio.httpx, "post", lambda *a, **k: type("R", (), {
        "status_code": 401, "text": "", "json": lambda s: {"error": {"message": "Invalid API key"}}})())
    assert not mailer.send(cfg, "a@b.fr", "Sujet", "<p>x</p>", "x")


def test_recap_du_soir_dans_gmail(cfg, db, gmail):
    uid = accounts.create_user(db, "amb@exemple.fr", "motdepasse1")
    db.conn.execute("INSERT INTO withdrawals(user_id, amount_eur, status, created_at) VALUES (?,?,?,?)",
                    (uid, 12.5, "demande", "2026-12-11T10:00:00+00:00"))
    db.conn.commit()
    at = datetime(2026, 12, 11, 20, 30, tzinfo=timezone.utc)  # 21 h 30 à Paris
    assert automation.daily_summary(cfg, db, at)
    sent = [c for c in gmail.calls if c["url"].endswith("GMAIL_SEND_EMAIL")]
    assert len(sent) == 1
    mail = sent[0]["arguments"]
    assert mail["recipient_email"] == "patron@gmail.com"
    assert "1 chose à faire" in mail["subject"] and "Retraits à virer" in mail["body"]
    # Une seule fois par soir.
    assert not automation.daily_summary(cfg, db, at)
    assert len([c for c in gmail.calls if c["url"].endswith("GMAIL_SEND_EMAIL")]) == 1


def test_recap_desactive(cfg, db, gmail):
    cfg.save_override("email.daily_recap", False)
    at = datetime(2026, 12, 11, 20, 30, tzinfo=timezone.utc)
    assert automation.daily_summary(cfg, db, at)
    assert not [c for c in gmail.calls if c["url"].endswith("GMAIL_SEND_EMAIL")]


def test_export_google_sheets(site, cfg, db):  # noqa: F811
    c = client(site)
    signup(c, "vente@exemple.fr")
    activate(db, "vente@exemple.fr")
    tok = sheets.token(auth.secret_key(cfg.data_dir))
    anon = client(site)
    assert anon.get("/export/ventes.csv").status_code == 404
    assert anon.get("/export/ventes.csv?k=mauvais").status_code == 404
    assert anon.get(f"/export/inconnu.csv?k={tok}").status_code == 404
    r = anon.get(f"/export/ventes.csv?k={tok}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "vente@exemple.fr" in r.text and "Actif" in r.text and "IBAN" not in r.text
    for name in ("ambassadeurs", "jours"):
        assert anon.get(f"/export/{name}.csv?k={tok}").status_code == 200
    jours = anon.get(f"/export/jours.csv?k={tok}").text.splitlines()
    assert len(jours) == 91 and jours[0].startswith("Date,")


def test_jeton_fixe_par_variable(cfg, monkeypatch):
    monkeypatch.setenv("CLIPPER_EXPORT_TOKEN", "jeton-fixe")
    assert sheets.token(b"x") == "jeton-fixe" and sheets.check(b"x", "jeton-fixe") and not sheets.check(b"x", "")
