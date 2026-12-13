"""Assistant Clipper, page « Coller un lien », messages d'erreur clairs pour le client."""

import json

import pytest

from clipper import assistant, llm, notify
from tests.test_saas import activate, client, signup, site  # noqa: F401


class FakeClaude:
    def __init__(self, answer="Votre crédit est de 50 000.", escalate=False):
        self.calls = []
        self.answer, self.escalate = answer, escalate

    def __call__(self, cfg, system, history, user_text, schema):
        self.calls.append({"system": system, "history": history, "user": user_text})
        return llm.ClaudeResult(json.dumps({"answer": self.answer, "escalate": self.escalate}), "claude-opus-5-5", 9000, 80)


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(notify, "sender", lambda cfg_, sub, payload: out.append(payload) or 201)
    return out


def test_assistant_repond_avec_le_contexte_du_client(site, db, cfg, monkeypatch):
    fake = FakeClaude()
    monkeypatch.setattr(assistant, "caller", fake)
    c = client(site)
    signup(c)
    activate(db, "client@exemple.fr")
    assert "Assistant Clipper" in c.get("/assistant").text
    r = c.post("/api/assistant", json={"message": "Combien de crédits me reste-t-il ?"})
    assert r.status_code == 200 and r.json() == {"answer": "Votre crédit est de 50 000.", "escalated": False}
    call = fake.calls[0]
    assert "FICHE CLIPPER" in call["system"] and "Créateur" in call["user"] and "0 crédits utilisés sur 50000" in call["user"]
    assert call["history"] == []
    # Deuxième question : l'historique suit, la fiche ne change pas (cache)
    c.post("/api/assistant", json={"message": "Et pour une vidéo de 2 h ?"})
    second = fake.calls[1]
    assert second["system"] == call["system"]
    assert [m["role"] for m in second["history"]] == ["user", "assistant"]
    thread = c.get("/api/assistant").json()["thread"]
    assert [m["role"] for m in thread] == ["user", "assistant", "user", "assistant"]
    # La conversation reste visible en rechargeant la page
    assert "Et pour une vidéo de 2 h ?" in c.get("/assistant").text


def test_transmission_a_l_equipe_et_reponse(site, db, cfg, monkeypatch, sent):
    monkeypatch.setattr(assistant, "caller", FakeClaude("J'ai transmis votre demande à l'équipe.", escalate=True))
    db.add_push_sub(db.user_by_email("admin")["id"], "https://push.example/admin", "clé", "auth")
    c = client(site)
    signup(c)
    user = activate(db, "client@exemple.fr")
    db.add_push_sub(user["id"], "https://push.example/client", "clé", "auth")
    assert c.post("/api/assistant", json={"message": "J'ai payé mais rien ne marche"}).json()["escalated"]
    assert sent[-1]["title"] == "💬 Question d'un client"
    admin = client(site)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    page = admin.get("/messages").text
    assert "client@exemple.fr" in page and "pill-error\">À traiter" in page
    assert "payé mais rien ne marche" in admin.get(f"/messages?u={user['id']}").text
    assert admin.post("/api/messages/reply", json={"user_id": user["id"], "text": "C'est réglé, désolé !"}).status_code == 200
    assert sent[-1]["title"] == "💬 L'équipe Clipper vous a répondu"
    assert c.get("/api/assistant").json()["thread"][-1] == {**c.get("/api/assistant").json()["thread"][-1],
                                                           "role": "admin", "content": "C'est réglé, désolé !"}
    assert "pill-error\">À traiter" not in admin.get("/messages").text
    # Un client ne lit pas les messages des autres
    assert c.get("/messages").status_code == 403


def test_assistant_pour_un_visiteur_et_limites(site, db, cfg, monkeypatch):
    monkeypatch.setattr(assistant, "caller", FakeClaude("L'offre Créateur convient à la plupart."))
    v = client(site)
    assert v.post("/api/assistant", json={"message": "Bonjour"}).status_code == 400  # pas encore de conversation
    assert v.get("/assistant").status_code == 200  # dépose l'identifiant du visiteur
    assert v.post("/api/assistant", json={"message": "Quelle offre choisir ?"}).status_code == 200
    assert v.post("/api/assistant", json={"message": "x" * 3000}).status_code == 400
    cfg.data["assistant"]["daily_limit_guest"] = 1
    r = v.post("/api/assistant", json={"message": "Encore une"})
    assert r.status_code == 400 and "demain" in r.json()["error"]
    # Un autre visiteur ne voit pas cette conversation
    other = client(site)
    other.get("/assistant")
    assert other.get("/api/assistant").json()["thread"] == []


def test_assistant_indisponible_transmet_a_l_equipe(site, db, cfg, monkeypatch, sent):
    def broken(*a):
        raise RuntimeError("panne")
    monkeypatch.setattr(assistant, "caller", broken)
    c = client(site)
    signup(c)
    r = c.post("/api/assistant", json={"message": "Bonjour"})
    assert r.status_code == 200 and r.json()["escalated"] and "transmis à l'équipe" in r.json()["answer"]


def test_page_coller_un_lien(site, db, cfg, monkeypatch):
    c = client(site)
    signup(c)
    activate(db, "client@exemple.fr")
    home = c.get("/").text
    assert 'href="/lien"' in home
    page = c.get("/lien").text
    assert "Bientôt disponible" in page and "Spotify n'est pas pris en charge" in page and "YouTube" in page
    r = c.post("/api/add", json={"url": "https://www.youtube.com/watch?v=abc", "rights": True})
    assert r.status_code == 400 and "bientôt" in r.json()["error"]
    # Le proxy arrive : la page s'ouvre toute seule
    monkeypatch.setenv("CLIPPER_PROXY", "http://proxy.test:3128")
    assert "Bientôt disponible" not in c.get("/lien").text
    r = c.post("/api/add", json={"url": "https://www.youtube.com/watch?v=abc"})
    assert r.status_code == 400 and "Cochez la case" in r.json()["error"]
    r = c.post("/api/add", json={"url": "https://open.spotify.com/episode/x", "rights": True})
    assert r.status_code == 400 and "Spotify" in r.json()["error"]
    # Côté admin, la marche à suivre s'affiche tant que le proxy manque
    monkeypatch.delenv("CLIPPER_PROXY")
    admin = client(site)
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    assert "proxy résidentiel" in admin.get("/lien").text


def test_le_client_ne_voit_pas_d_erreur_technique(site, db, cfg):
    c = client(site)
    signup(c)
    user = activate(db, "client@exemple.fr")
    db.add_video("uc-err", "fichier:x.mp4", None, "Ma vidéo", 600, user_id=user["id"], fmt="vertical")
    db.set_error("uc-err", "transcription : HTTP 500 Internal Server Error")
    page = c.get("/").text
    assert "HTTP 500" not in page and "La création des clips a échoué" in page and "/assistant?sujet=" in page


def test_lien_refuse_propose_import(site, db, cfg, monkeypatch):
    """13/12/2026 : lien refusé par la plateforme → « Importer la vidéo » + marche à suivre, sans détail technique."""
    from clipper import ingest
    c = client(site)
    signup(c)
    activate(db, "client@exemple.fr")
    monkeypatch.setenv("CLIPPER_PROXY", "http://proxy.test:3128")
    page = c.get("/lien").text
    assert 'id="import-help"' in page and "studio.youtube.com" in page and "Enregistrer la vidéo" in page

    def boom(*a, **k):
        raise RuntimeError("ERROR: unable to download video data: HTTP Error 403: Forbidden")
    monkeypatch.setattr(ingest, "add_url", boom)
    r = c.post("/api/add", json={"url": "https://www.youtube.com/watch?v=abc", "rights": True})
    assert r.status_code == 400 and r.json()["import"] is True
    assert "403" not in r.json()["error"]
    r = c.post("/api/add", json={"url": "https://www.youtube.com/watch?v=abc"})
    assert "import" not in r.json()  # case non cochée : pas l'encadré
