"""Lot 1 du dossier d'améliorations : contrôle des vidéos à l'import, bouton « Annuler », temps par étape.

Les vidéos sont de vrais fichiers fabriqués avec ffmpeg : sans son, à images par seconde variables
(comme un téléphone), et tournées de 90° (vidéo filmée en portrait).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clipper import cut, ingest, maintenance, pipeline
from clipper.web import app as webapp

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


def _rates(path: Path) -> tuple[str, str]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                          "stream=r_frame_rate,avg_frame_rate", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True)
    s = json.loads(out.stdout)["streams"][0]
    return s["r_frame_rate"], s["avg_frame_rate"]


@pytest.fixture
def silent(tmp_path) -> Path:
    path = tmp_path / "muet.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=2", "-t", "250",
            "-c:v", "libx264", "-preset", "ultrafast", str(path))
    return path


@pytest.fixture
def vfr(tmp_path) -> Path:
    """30 images/s la première seconde, puis une image sur trois : images par seconde variables."""
    path = tmp_path / "telephone.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i", "sine", "-t", "6",
            "-vf", r"select='lt(n\,30)+not(mod(n\,3))'", "-fps_mode", "vfr",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(path))
    return path


def test_video_sans_son_refusee_avec_un_message_clair(cfg, db, silent):
    info = ingest.inspect(silent)
    assert info["has_audio"] is False
    with pytest.raises(ingest.MediaError, match="pas de son"):
        ingest.register_file(cfg, db, silent, "muet.mp4")
    assert db.conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 0


def test_fichier_illisible_refuse(cfg, db, tmp_path):
    bad = tmp_path / "faux.mp4"
    bad.write_bytes(b"ceci n'est pas une video" * 100)
    with pytest.raises(ingest.MediaError, match="image vidéo lisible"):
        ingest.inspect(bad)


def test_images_par_seconde_variables_rendues_constantes(cfg, vfr, tmp_path):
    info = ingest.inspect(vfr)
    assert info["vfr"] is True and info["cfr_fps"] == 30.0
    real, avg = _rates(vfr)
    assert real != avg  # avant : fréquence variable

    out = tmp_path / "clip.mp4"
    cut.cut_clip(cfg, vfr, out, 0.5, 5.5, cfr_fps=info["cfr_fps"])
    real, avg = _rates(out)
    assert real == avg == "30/1"  # après : fréquence constante, le son ne peut plus se décaler


def test_video_tournee_du_telephone(tmp_path):
    plain = tmp_path / "plain.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i", "sine", "-t", "3",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(plain))
    rot = tmp_path / "portrait.mp4"
    _ffmpeg("-display_rotation:v:0", "90", "-i", str(plain), "-c", "copy", str(rot))
    info = ingest.inspect(rot)
    assert info["rotation"] in (90, 270) and (info["width"], info["height"]) == (360, 640)
    # OpenCV redresse aussi l'image : la vidéo est bien vue comme verticale (cadrage « plein »).
    assert cut.vertical_layout(rot, 0, 3)[0] == "plein"


def test_media_info_ralenti_ramene_a_60():
    probe = {"streams": [{"codec_type": "video", "width": 1920, "height": 1080,
                          "r_frame_rate": "240/1", "avg_frame_rate": "240/1"},
                         {"codec_type": "audio", "codec_name": "aac"}], "format": {"duration": "12"}}
    info = ingest.media_info(probe)
    assert info["cfr_fps"] == 60.0 and info["vfr"] is False
    # Vidéo ordinaire à 25 images/s constantes : rien à changer.
    probe["streams"][0].update(r_frame_rate="25/1", avg_frame_rate="25/1")
    assert ingest.media_info(probe)["cfr_fps"] is None


def test_telechargement_sans_son_pas_de_nouvel_essai(cfg, db, silent, monkeypatch):
    db.add_video("vid00000001", "https://www.youtube.com/watch?v=vid00000001", None, "Muette", 70)

    def fake_download(c, d, vid):
        dest = c.subdir("videos") / f"{vid}.mp4"
        shutil.copy(silent, dest)
        info = ingest.inspect(dest)
        ingest.require_audio(info)

    monkeypatch.setattr(ingest, "download", fake_download)
    assert pipeline.process_video(cfg, db, "vid00000001") is False
    row = db.video("vid00000001")
    assert row["error"].startswith("import :") and "pas de son" in row["note"]
    assert row["attempts"] >= int(cfg.get("run.max_attempts", 3))
    # « Réactive tout » ne la relance pas : réessayer ne servirait à rien.
    db.conn.execute("UPDATE videos SET updated_at='2000-01-01T00:00:00' WHERE id='vid00000001'")
    db.conn.commit()
    assert maintenance.revive(cfg, db) == 0


def test_temps_de_chaque_etape_enregistre(cfg, db, monkeypatch):
    db.add_video("vid00000002", "https://www.youtube.com/watch?v=vid00000002", None, "Temps", 60)

    def step_ok(c, d, vid):
        d.update_video(vid, status="telechargee")

    def step_stop(c, d, vid):
        raise RuntimeError("panne simulée")

    monkeypatch.setitem(pipeline.STEPS, "ajoutee", ("téléchargement", step_ok))
    monkeypatch.setitem(pipeline.STEPS, "telechargee", ("transcription", step_stop))
    pipeline.process_video(cfg, db, "vid00000002")
    timings = json.loads(db.video("vid00000002")["timings"])
    assert list(timings) == ["téléchargement"]  # l'étape en panne n'est pas comptée
    assert webapp.timings_text(db.video("vid00000002")["timings"]).startswith("téléchargement ")
    assert webapp.timings_text(json.dumps({"téléchargement": 75, "transcription": 30})) == \
        "téléchargement 1 min 15 s · transcription 30 s · total 1 min 45 s"


def test_video_annulee_s_arrete_puis_reprend(cfg, db, monkeypatch):
    db.add_video("vid00000003", "https://www.youtube.com/watch?v=vid00000003", None, "Annulée", 60)
    calls = []

    def step(c, d, vid):
        calls.append(vid)
        d.update_video(vid, status="telechargee", cancelled=1)  # annulée pendant l'étape

    monkeypatch.setitem(pipeline.STEPS, "ajoutee", ("téléchargement", step))
    monkeypatch.setitem(pipeline.STEPS, "telechargee", ("transcription", lambda c, d, v: calls.append("trop loin")))
    assert pipeline.process_video(cfg, db, "vid00000003") is False
    assert calls == ["vid00000003"]  # l'étape en cours se termine, la suivante n'est pas lancée
    assert db.video("vid00000003")["error"] is None
    assert pipeline.run(cfg, db) == (0, 0, 0)  # le passage horaire la laisse tranquille
    db.update_video("vid00000003", cancelled=0)
    pipeline.run(cfg, db)
    assert calls[-1] == "trop loin"


@pytest.fixture
def server(cfg, monkeypatch):
    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    jobs = []
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, key, *a: jobs.append(key) or True)
    client = TestClient(webapp.create_app(cfg), base_url="https://testserver")
    client.jobs = jobs
    return client


def test_boutons_annuler_reprendre_retirer(server, db):
    server.post("/login", data={"email": "admin", "password": "secret-test"}, follow_redirects=False)
    db.add_video("vid00000004", "https://www.youtube.com/watch?v=vid00000004", None, "En cours", 60)
    home = server.get("/").text
    assert 'data-cancel-video="vid00000004"' in home

    assert server.post("/api/video/vid00000004/cancel").status_code == 200
    assert db.video("vid00000004")["cancelled"] == 1
    home = server.get("/").text
    assert "Annulée" in home and 'data-resume-video="vid00000004"' in home

    assert server.post("/api/video/vid00000004/resume").status_code == 200
    assert db.video("vid00000004")["cancelled"] == 0 and "pipeline:vid00000004" in [k for k in server.jobs if "tick" != k]

    server.post("/api/video/vid00000004/cancel")
    assert server.post("/api/video/vid00000004/delete").status_code == 200
    assert db.video("vid00000004") is None

    # Une vidéo dont les clips sont prêts ne s'annule plus.
    db.add_video("vid00000005", "https://www.youtube.com/watch?v=vid00000005", None, "Prête", 60)
    db.update_video("vid00000005", status="en_revue")
    assert server.post("/api/video/vid00000005/cancel").status_code == 409


def test_video_annulee_pas_decomptee(cfg, db):
    from clipper import accounts

    uid = accounts.create_user(db, "client@exemple.fr", "motdepasse-test")
    db.add_video("uvid0000001", "https://www.youtube.com/watch?v=uvid0000001", None, "Client", 600, user_id=uid)
    assert accounts.used_seconds(db, uid) == 600
    db.update_video("uvid0000001", cancelled=1)
    assert accounts.used_seconds(db, uid) == 0
