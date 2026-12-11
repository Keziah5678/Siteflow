"""Titre de la vidéo par l'IA, vidéo sans clip expliquée, offerte et retirable."""

import json

from clipper import accounts, pipeline, selection, transcript
from clipper.llm import ClaudeResult
from tests.conftest import make_deepgram, seed_video


def caller_with(cands, video_title="Pourquoi l'Ethereum s'envole en ce moment"):
    def call(cfg, system, user, schema):
        return ClaudeResult(json.dumps({"video_title": video_title, "candidates": cands}),
                            "claude-opus-5-5", 1000, 100)
    return call


def prepare(cfg, db, vid, raw, url=None):
    seed_video(cfg, db, vid, raw)
    if url:
        db.conn.execute("UPDATE videos SET url=? WHERE id=?", (url, vid))
        db.conn.commit()
    transcript.transcribe(cfg, db, vid)


def test_fichier_renomme_par_l_ia(cfg, db):
    prepare(cfg, db, "fabc", make_deepgram(), url="fichier:ScreenRecording_12-07.mp4")
    cands = [{"start_sentence": 5, "end_sentence": 40, "topic": "Ethereum", "score": 90, "reason": "r"}]
    selection.select(cfg, db, "fabc", caller_with(cands))
    row = db.video("fabc")
    assert row["title"] == "Pourquoi l'Ethereum s'envole en ce moment"
    assert json.loads(row["meta_json"])["title"] == row["title"]
    assert row["note"] is None


def test_video_youtube_garde_son_titre(cfg, db):
    prepare(cfg, db, "yt001", make_deepgram())
    selection.select(cfg, db, "yt001", caller_with([]))
    assert db.video("yt001")["title"] == "Vidéo yt001"


def test_trop_peu_de_paroles_et_son_calme_explique(cfg, db, tmp_path):
    from tests.test_temps_forts import make_match

    prepare(cfg, db, "fcourt", make_deepgram(n_sentences=2, words_per_sentence=6), url="fichier:x.mp4")
    db.update_video("fcourt", file_path=str(make_match(tmp_path / "calme.mp4", 200, [])))
    assert selection.select(cfg.for_format("vertical"), db, "fcourt", caller_with([])) == []
    assert db.video("fcourt")["note"].startswith("Aucun temps fort repéré")


def test_video_sans_clip_offerte_et_retirable(cfg, db, monkeypatch):
    from fastapi.testclient import TestClient

    from clipper.web import app as webapp
    from tests.test_saas import activate, signup

    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, *a: True)
    server = TestClient(webapp.create_app(cfg), base_url="https://testserver")
    signup(server)
    user = activate(db, "client@exemple.fr")
    db.add_video("uvide", "fichier:a.mp4", None, "Vide", 600, user_id=user["id"])
    db.update_video("uvide", status="en_revue", note="Pas de clip : la vidéo contient trop peu de paroles (13 mots).")
    db.add_video("uplein", "fichier:b.mp4", None, "Pleine", 300, user_id=user["id"])
    db.update_video("uplein", status="en_revue")
    db.save_candidates("uplein", [{"start": 1.0, "end": 60.0, "score": 80, "topic": "t", "reason": "r",
                                   "start_sentence": 0, "end_sentence": 5}])
    db.update_video("uplein", status="en_revue")
    assert accounts.used_seconds(db, user["id"]) == 300

    page = server.get("/").text
    assert "Aucun clip" in page and "trop peu de paroles" in page and "Voir les 0" not in page
    assert server.get("/video/uvide").status_code == 200

    assert server.post("/api/video/uplein/delete").status_code == 409  # des clips ont été créés
    assert server.post("/api/video/uvide/delete").status_code == 200
    assert db.video("uvide") is None and db.video("uplein") is not None
