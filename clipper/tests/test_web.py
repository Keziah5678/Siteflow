"""Interface de revue : décisions, ajustements, champs éditables, enregistrés en SQLite."""

import pytest
from fastapi.testclient import TestClient

from clipper import cut
from clipper.web import app as webapp


@pytest.fixture
def client(cfg, db, monkeypatch):
    db.add_video("v1", "u", None, "Ma vidéo", 3600)
    src = cfg.subdir("videos") / "v1.mkv"
    src.write_bytes(b"x")
    db.update_video("v1", status="en_revue", file_path=str(src))
    db.save_candidates("v1", [{"start": 100.0, "end": 250.0, "topic": "Sujet", "score": 88, "reason": "r"}])
    clip = db.clips("v1")[0]
    db.update_clip(clip["id"], title="Titre", titles=["Titre", "Autre", "Encore"], tags=["a"],
                   cut_sig=cut.signature(100.0, 250.0), clip_path="/dev/null")
    monkeypatch.setattr(webapp.thumbs, "render_thumb", lambda *a, **k: None)
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, *a: True)
    return TestClient(webapp.create_app(cfg)), clip["id"]


def test_pages(client, cfg, db):
    c, _ = client
    assert "Ma vidéo" in c.get("/").text
    page = c.get("/video/v1").text
    assert "Sujet" in page and "Valider" in page
    assert f"/clip/{_}/telecharger" not in page  # fichier hors du dossier des clips : pas de bouton cassé
    clip_file = cfg.subdir("clips") / "v1.mp4"
    clip_file.write_bytes(b"x")
    db.update_clip(_, clip_path=str(clip_file))
    page = c.get("/video/v1").text
    assert f"/clip/{_}/telecharger" in page and "Télécharger le clip" in page  # aussi pour l'admin
    assert c.get("/video/inconnue").status_code == 404


def test_valider_puis_rejeter(client, db):
    c, cid = client
    r = c.post(f"/api/clip/{cid}/decision", json={"decision": "valide"})
    assert r.status_code == 200 and r.json()["status"] == "valide"
    assert db.clip(cid)["queued_at"] is not None
    c.post(f"/api/clip/{cid}/decision", json={"decision": "rejete"})
    assert db.clip(cid)["status"] == "rejete"


def test_ajuster_par_pas_de_1_s(client, db):
    c, cid = client
    r = c.post(f"/api/clip/{cid}/adjust", json={"which": "start", "delta": -1})
    assert r.status_code == 200
    clip = db.clip(cid)
    assert (clip["start"], clip["end"]) == (99.0, 250.0)
    assert r.json()["recut_pending"] is True
    # Valider pendant la re-découpe est refusé.
    assert c.post(f"/api/clip/{cid}/decision", json={"decision": "valide"}).status_code == 409


def test_ajustement_hors_limites_refuse(client, db):
    c, cid = client
    db.update_clip(cid, start=100.0, end=220.0)  # exactement 2 min
    r = c.post(f"/api/clip/{cid}/adjust", json={"which": "end", "delta": -1})
    assert r.status_code == 400 and "Durée hors limites" in r.json()["error"]
    assert db.clip(cid)["end"] == 220.0


def test_champs_editables(client, db):
    c, cid = client
    r = c.post(f"/api/clip/{cid}/fields", json={"title": "Nouveau titre", "tags": "un, deux ,trois",
                                                 "thumb_text": "Trois mots là"})
    assert r.status_code == 200
    clip = db.clip(cid)
    assert clip["title"] == "Nouveau titre" and clip["thumb_text"] == "Trois mots là"
    assert r.json()["tags"] == ["un", "deux", "trois"]
    r = c.post(f"/api/clip/{cid}/fields", json={"title": "x" * 61})
    assert r.status_code == 400


def test_reglages_enregistre_la_cle_dans_env(client, cfg, monkeypatch):
    c, _ = client
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    env = cfg.root / ".env"
    env.write_text("# commentaire\nDEEPGRAM_API_KEY=\nAUTRE=1\n", encoding="utf-8")
    assert "Clé manquante" in c.get("/settings").text
    assert c.post("/api/settings/key", json={"name": "DEEPGRAM_API_KEY", "value": "abc123"}).status_code == 200
    assert env.read_text(encoding="utf-8") == "# commentaire\nDEEPGRAM_API_KEY=abc123\nAUTRE=1\n"
    assert c.post("/api/settings/key", json={"name": "PATH", "value": "x"}).status_code == 400
    monkeypatch.delenv("DEEPGRAM_API_KEY")


def test_reglages_fichier_google(client, cfg):
    c, _ = client
    assert c.post("/api/settings/youtube-secret", json={"content": "pas du json"}).status_code == 400
    assert c.post("/api/settings/youtube-secret", json={"content": '{"web": {}}'}).status_code == 400
    assert c.post("/api/settings/youtube-secret", json={"content": '{"installed": {"client_id": "x"}}'}).status_code == 200
