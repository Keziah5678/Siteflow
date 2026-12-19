"""Texte sur la vidéo : sous-titres et titre placés en haut / au milieu / en bas, ou retirés."""

import subprocess

import pytest
from fastapi.testclient import TestClient

from clipper import cut
from clipper.web import app as webapp


@pytest.fixture
def client(cfg, db, monkeypatch):
    db.add_video("v1", "u", None, "Ma vidéo", 3600)
    src = cfg.subdir("videos") / "v1.mkv"
    src.write_bytes(b"x")
    db.update_video("v1", status="en_revue", file_path=str(src), format="vertical")
    db.save_candidates("v1", [{"start": 100.0, "end": 150.0, "topic": "Sujet", "score": 88, "reason": "r"}])
    clip = db.clips("v1")[0]
    db.update_clip(clip["id"], title="Titre", cut_sig=cut.signature(100.0, 150.0), clip_path="/dev/null")
    jobs = []
    # Le planificateur d'un test précédent (mode serveur, fil en arrière-plan) peut soumettre « tick » ici.
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, key, *a: key == "tick" or jobs.append(key) or True)
    return TestClient(webapp.create_app(cfg)), clip["id"], jobs


def test_reglage_par_defaut_ne_change_pas_la_signature(db, client):
    _, cid, _ = client
    clip = db.clip(cid)
    assert cut.text_settings(clip) == ("bas", "aucun", "")
    assert cut.clip_signature(clip) == cut.signature(100.0, 150.0)


def test_titre_en_haut_relance_la_decoupe(client, db):
    c, cid, jobs = client
    r = c.post(f"/api/clip/{cid}/text", json={"sub_pos": "aucun", "title_pos": "haut", "title": "  Mon   titre "})
    assert r.status_code == 200
    data = r.json()
    assert (data["sub_pos"], data["title_pos"], data["overlay_title"]) == ("aucun", "haut", "Mon titre")
    assert data["recut_pending"] is True and jobs == [f"recut:{cid}"]
    # Retour au réglage d'origine : la signature redevient celle des bornes.
    c.post(f"/api/clip/{cid}/text", json={"sub_pos": "bas", "title_pos": "aucun", "title": ""})
    assert cut.clip_signature(db.clip(cid)) == cut.signature(100.0, 150.0)


def test_texte_refuse(client, db):
    c, cid, _ = client
    assert c.post(f"/api/clip/{cid}/text", json={"sub_pos": "gauche", "title_pos": "aucun"}).status_code == 400
    r = c.post(f"/api/clip/{cid}/text", json={"sub_pos": "bas", "title_pos": "haut", "title": " "})
    assert r.status_code == 400 and "titre" in r.json()["error"]
    db.update_clip(cid, status="programme")
    assert c.post(f"/api/clip/{cid}/text", json={"sub_pos": "aucun", "title_pos": "aucun"}).status_code == 409


def test_placement_empile_titre_et_sous_titres():
    # Même endroit : le titre passe au-dessus des sous-titres, sans chevauchement.
    lay = cut.text_layout(False, "bas", "bas")
    assert lay["sub"] == (2, 560) and lay["title"][0] == 2 and lay["title"][1] > 560 + 86
    lay = cut.text_layout(False, "haut", "haut")
    assert lay["title"] == (8, 300) and lay["sub"][1] > 300
    lay = cut.text_layout(True, "milieu", "aucun")
    assert set(lay) == {"sub"} and lay["sub"][0] == 8 and 400 < lay["sub"][1] < 540
    assert cut.text_layout(True, "aucun", "aucun") == {}


def test_ass_sans_sous_titres_avec_titre(tmp_path):
    groups = [(0.0, 1.0, "bonjour à tous")]
    out = cut.write_ass(groups, tmp_path / "a.ass", sub_pos="aucun", title="Le {grand} titre", title_pos="haut",
                        duration=12.0)
    text = out.read_text()
    assert "BONJOUR" not in text and "Style: Titre" in text
    assert "Dialogue: 1,0:00:00.00,0:00:12.00,Titre,,0,0,0,,Le (grand) titre" in text
    sans = cut.write_ass(groups, tmp_path / "b.ass").read_text()
    assert "BONJOUR À TOUS" in sans and ",Titre,," not in sans


def test_rendu_reel_avec_titre_en_haut(tmp_path):
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25",
                    "-t", "1", "-pix_fmt", "yuv420p", str(src)], check=True)
    ass = cut.write_ass([], tmp_path / "t.ass", landscape=True, sub_pos="bas", title="Titre", title_pos="haut",
                        duration=1.0)
    out = tmp_path / "o.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-vf", cut.video_filter("paysage", 0.5, ass),
                    str(out)], check=True)
    assert out.stat().st_size > 1000


def test_source_effacee_est_recuperee(client, db, cfg):
    """13/12/2026 : la vidéo d'origine effacée par le ménage du disque est retéléchargée avant de refaire
    le clip (avant : « ce clip ne peut plus être modifié »). Fichier envoyé depuis le téléphone : réimporter."""
    c, cid, jobs = client
    (cfg.subdir("videos") / "v1.mkv").unlink()
    db.update_video("v1", url="https://www.youtube.com/watch?v=v1")
    r = c.post(f"/api/clip/{cid}/text", json={"sub_pos": "haut", "title_pos": "aucun", "title": ""})
    assert r.status_code == 200 and jobs == [f"recut:{cid}"]
    db.update_video("v1", url="fichier:ma-video.mov")
    r = c.post(f"/api/clip/{cid}/text", json={"sub_pos": "milieu", "title_pos": "aucun", "title": ""})
    assert r.status_code == 409 and "réimportez" in r.json()["error"]


def test_retelechargement_garde_le_statut(cfg, db, monkeypatch):
    from clipper import ingest, pipeline
    db.add_video("v2", "https://www.youtube.com/watch?v=v2", None, "V2", 600)
    db.update_video("v2", status="en_revue", file_path=str(cfg.subdir("videos") / "absent.mkv"))

    def fake(c, d, vid):
        d.update_video(vid, status="telechargee", file_path="/dev/null")
        return "/dev/null"
    monkeypatch.setattr(ingest, "download", fake)
    pipeline.refetch_source(cfg, db, "v2")
    assert db.video("v2")["status"] == "en_revue" and db.video("v2")["file_path"] == "/dev/null"
