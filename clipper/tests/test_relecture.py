"""Lot 6 du dossier d'améliorations : réglage sur les mots, mots corrigés sur un clip, ZIP + CSV."""

from __future__ import annotations

import csv
import io
import zipfile

from fastapi.testclient import TestClient

from clipper import cut, transcript
from clipper.web import app as webapp
from tests.conftest import make_deepgram, seed_video


def setup(cfg, db, monkeypatch, jobs):
    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, key, label, fn: (key != "tick" and jobs.append(key)) or True)
    client = TestClient(webapp.create_app(cfg), base_url="https://testserver")
    client.post("/login", data={"email": "admin", "password": "secret-test"}, follow_redirects=False)
    seed_video(cfg, db, "relu0000001", make_deepgram(n_sentences=120))
    transcript.transcribe(cfg, db, "relu0000001")
    src = cfg.subdir("videos") / "relu0000001.mp4"
    src.write_bytes(b"x")
    db.update_video("relu0000001", file_path=str(src), format="paysage")
    db.save_candidates("relu0000001", [{"start": 40.0, "end": 100.0, "topic": "Le sujet", "score": 82,
                                        "start_sentence": 9, "end_sentence": 22}])
    db.update_video("relu0000001", status="en_revue")
    return client, db.clips("relu0000001")[0]["id"]


def test_debut_et_fin_choisis_sur_les_mots(cfg, db, monkeypatch):
    jobs = []
    client, cid = setup(cfg, db, monkeypatch, jobs)
    data = client.get(f"/api/clip/{cid}/words").json()
    words = data["words"]
    assert words[0]["t0"] >= 20 and any(w["inside"] for w in words) and not all(w["inside"] for w in words)
    first_in = next(w for w in words if w["inside"])
    later = [w for w in words if w["t0"] > first_in["t0"] + 45][0]
    r = client.post(f"/api/clip/{cid}/bounds", json={"start_word": first_in["t0"], "end_word": later["t0"]})
    assert r.status_code == 200, r.text
    c = db.clip(cid)
    assert first_in["t0"] - 0.16 <= c["start"] <= first_in["t0"]
    assert later["t1"] <= c["end"] <= later["t1"] + 0.31
    assert jobs == [f"recut:{cid}"]
    too_short = [w for w in words if w["t0"] > first_in["t0"]][2]
    assert client.post(f"/api/clip/{cid}/bounds", json={"end_word": too_short["t0"]}).status_code == 400
    assert client.post(f"/api/clip/{cid}/bounds", json={"start_word": 12345.6}).status_code == 400


def test_mot_corrige_sur_un_clip(cfg, db, monkeypatch):
    jobs = []
    client, cid = setup(cfg, db, monkeypatch, jobs)
    word = next(w for w in client.get(f"/api/clip/{cid}/words").json()["words"] if w["inside"])["text"]
    r = client.post(f"/api/clip/{cid}/bounds", json={"word_fix": f"{word} = Clipper\nligne fausse"})
    assert r.status_code == 200
    c = db.clip(cid)
    assert c["word_fix"] == f"{word.strip('.,;:!?').lower()} = Clipper"
    assert "|w" in cut.clip_signature(c) and jobs == [f"recut:{cid}"]
    assert any(w.text.startswith("Clipper") for w in cut.clip_words(db, c))


def test_zip_avec_csv(cfg, db, monkeypatch):
    jobs = []
    client, cid = setup(cfg, db, monkeypatch, jobs)
    assert client.get("/video/relu0000001/clips.zip").status_code == 404  # pas encore de fichier
    clip_file = cfg.subdir("clips") / "relu0000001_1.mp4"
    clip_file.write_bytes(b"\x00" * 2048)
    db.update_clip(cid, clip_path=str(clip_file), title="Le titre « été »", description="Desc", tags_json='["shorts","podcast"]')
    r = client.get("/video/relu0000001/clips.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = z.namelist()
    assert "clips.csv" in names and any(n.endswith(".mp4") for n in names)
    rows = list(csv.reader(io.StringIO(z.read("clips.csv").decode("utf-8-sig")), delimiter=";"))
    assert rows[0][0] == "fichier" and rows[1][1] == "Le titre « été »" and rows[1][3] == "#shorts #podcast"
    assert not list(cfg.subdir("tmp").glob("*.zip"))  # fichier temporaire effacé après l'envoi
    page = client.get("/video/relu0000001").text
    assert "clips.zip" in page and "data-word-bounds" in page
