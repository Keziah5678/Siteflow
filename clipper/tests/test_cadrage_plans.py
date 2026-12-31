"""Lot 4 du dossier d'améliorations : cadrage plan par plan, écran partagé, choix manuel."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from clipper import cut, framing
from clipper.framing import Shot

ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")


def shot(a, b, centers, tried=4, pairs=()):
    return Shot(a, b, tried, list(centers), list(pairs))


def test_cadre_fixe_dans_un_plan_coupe_franche_au_changement():
    shots = [shot(0, 5, [0.30, 0.31, 0.29, 0.30]), shot(5, 9, [0.70, 0.72, 0.71]), shot(9, 12, [0.72, 0.70])]
    expr, steps = framing.crop_expr(shots)
    assert steps == [0.3, 0.71]  # 3ᵉ plan à moins de 6 % du 2ᵉ : le cadre ne bouge pas (pas de tremblement)
    assert expr == "if(lt(t,5.000),0.3000,0.7100)"


def test_plan_sans_visage_garde_le_cadre_precedent():
    shots = [shot(0, 4, [0.6, 0.6, 0.6]), shot(4, 8, []), shot(8, 12, [0.6, 0.61])]
    assert framing.crop_expr(shots) == (0.6, [0.6])


def test_choix_automatique():
    one = [shot(0, 10, [0.4] * 4)]
    assert framing.choose(one, 16 / 9).layout == "visage"
    duo = [shot(0, 10, [0.3, 0.7, 0.3, 0.7], pairs=[(0.3, 0.7)] * 4)]
    plan = framing.choose(duo, 16 / 9)
    assert plan.layout == "duo" and plan.duo == (0.3, 0.7)
    rare = [shot(0, 10, [0.5], tried=6)]  # visage vu sur 1 image sur 6 : incertain
    assert framing.choose(rare, 16 / 9).layout == "flou"
    assert framing.choose(one, 9 / 16).layout == "plein"


@ffmpeg
def test_changements_de_plan_reperes(tmp_path):
    src = tmp_path / "plans.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:d=3",
                    "-f", "lavfi", "-i", "color=c=red:size=640x360:rate=25:d=3",
                    "-f", "lavfi", "-i", "mandelbrot=size=640x360:rate=25",
                    "-filter_complex", "[2:v]trim=duration=3,setpts=PTS-STARTPTS[m];[0:v][1:v][m]concat=n=3:v=1[v]",
                    "-map", "[v]", "-pix_fmt", "yuv420p", str(src)], check=True)
    cuts = framing.scene_cuts(src, 0, 9)
    assert len(cuts) == 2 and abs(cuts[0] - 3) < 0.2 and abs(cuts[1] - 6) < 0.2
    shots, aspect = framing.analyze(src, 0, 9)
    assert len(shots) == 3 and round(aspect, 2) == 1.78 and all(s.tried >= 2 for s in shots)
    assert framing.plan_for(src, 0, 9).layout == "flou"          # aucun visage : image entière
    assert framing.plan_for(src, 0, 9, "visage", 0.3).x == 0.3    # choix du client respecté


def _render(tmp_path, vf):
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25",
                    "-t", "2", "-pix_fmt", "yuv420p", str(src)], check=True)
    out = tmp_path / "o.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-vf", vf, "-c:v", "libx264",
                    "-preset", "ultrafast", str(out)], check=True)
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height", "-of", "json", str(out)], capture_output=True, text=True, check=True)
    st = json.loads(probe.stdout)["streams"][0]
    return st["width"], st["height"]


@ffmpeg
def test_rendu_ecran_partage_et_cadre_par_plan(tmp_path):
    assert _render(tmp_path, cut.video_filter("vertical", 0.5, None, "duo", (0.3, 0.7))) == (1080, 1920)
    expr = "if(lt(t,1.000),0.3000,0.7000)"
    assert _render(tmp_path, cut.video_filter("vertical", expr, None, "visage")) == (1080, 1920)


def test_cadrage_impose_change_la_signature():
    base = {"start": 0.0, "end": 5.0, "sub_pos": None, "title_pos": None, "overlay_title": None, "hook": None,
            "framing": None, "frame_x": None}
    assert cut.clip_signature(base) == "0.000-5.000"
    assert cut.clip_signature({**base, "framing": "duo"}) == "0.000-5.000|cduo"
    assert cut.clip_signature({**base, "framing": "visage", "frame_x": 0.3}) == "0.000-5.000|cvisage0.30"


def test_choix_du_cadrage_par_api(cfg, db, monkeypatch):
    from fastapi.testclient import TestClient

    from clipper.web import app as webapp
    from tests.conftest import make_deepgram, seed_video

    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    jobs = []
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, key, label, fn: (key != "tick" and jobs.append(key)) or True)
    client = TestClient(webapp.create_app(cfg), base_url="https://testserver")
    client.post("/login", data={"email": "admin", "password": "secret-test"}, follow_redirects=False)
    seed_video(cfg, db, "cadre000001", make_deepgram(n_sentences=20))
    src = cfg.subdir("videos") / "cadre000001.mp4"
    src.write_bytes(b"x")
    db.update_video("cadre000001", status="en_revue", format="vertical", file_path=str(src))
    db.save_candidates("cadre000001", [{"start": 0.0, "end": 30.0, "topic": "T", "score": 80}])
    db.update_video("cadre000001", status="en_revue")
    cid = db.clips("cadre000001")[0]["id"]
    assert 'data-framing' in client.get("/video/cadre000001").text
    body = {"sub_pos": "bas", "title_pos": "aucun", "title": "", "framing": "duo", "frame_pos": "auto"}
    assert client.post(f"/api/clip/{cid}/text", json=body).status_code == 200
    assert db.clip(cid)["framing"] == "duo" and jobs == [f"recut:{cid}"]
    assert client.post(f"/api/clip/{cid}/text", json={**body, "framing": "zoom"}).status_code == 400
    client.post(f"/api/clip/{cid}/text", json={**body, "framing": "visage", "frame_pos": "gauche"})
    assert db.clip(cid)["frame_x"] == 0.3
