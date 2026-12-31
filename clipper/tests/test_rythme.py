"""Lot 5 du dossier d'améliorations : blancs raccourcis (sous-titres recalés) et logo du client."""

from __future__ import annotations

import json
import shutil
import subprocess
from io import BytesIO

import pytest

from clipper import cut
from clipper.transcript import Word

ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")


def W(text, a, b):
    return Word(text, a, b, 0)


# Clip de 100 à 110 s : un blanc de 3 s entre 102 et 105, un petit blanc de 0,4 s ensuite.
WORDS = [W("Bonjour", 100.2, 100.8), W("à", 100.9, 101.0), W("tous.", 101.0, 102.0),
         W("Voici", 105.0, 105.5), W("la", 105.9, 106.0), W("suite.", 106.0, 107.0)]


def test_morceaux_gardes_et_temps_recales():
    segs = cut.keep_segments(WORDS, 100, 110, 0.6)
    assert segs == [(0.0, 2.1), (4.9, 10.0)]  # 0,1 s gardé de chaque côté du blanc
    assert cut.remap_time(5.0, segs) == pytest.approx(2.2)
    moved = cut.remap_words(WORDS, 100, segs)
    assert moved[0].start == pytest.approx(100.2)          # avant la coupe : inchangé
    assert moved[3].start == pytest.approx(102.2)          # « Voici » arrive 2,8 s plus tôt
    assert cut.keep_segments(WORDS, 100, 110, 0.35) == [(0.0, 2.1), (4.9, 5.6), (5.8, 10.0)]


@ffmpeg
def test_clip_raccourci_et_sous_titres_synchrones(cfg, tmp_path):
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=300", "-t", "112", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    seen = {}
    real = cut.write_ass

    def spy(groups, out, *a, **k):
        seen["groups"] = groups
        seen["duration"] = k.get("duration")
        return real(groups, out, *a, **k)

    cut.write_ass, saved = spy, cut.write_ass
    try:
        out = tmp_path / "c.mp4"
        cut.cut_clip(cfg.for_format("paysage"), src, out, 100.0, 110.0, words=WORDS, trim="normal")
    finally:
        cut.write_ass = saved
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(out)],
                           capture_output=True, text=True, check=True)
    dur = float(json.loads(probe.stdout)["format"]["duration"])
    assert 7.0 <= dur <= 7.4          # 10 s − 2,8 s de blanc
    assert seen["duration"] == pytest.approx(7.2)
    voici = next(g for g in seen["groups"] if "Voici" in g[2])
    assert voici[0] == pytest.approx(2.2, abs=0.01)  # sous-titre calé sur le clip raccourci


@ffmpeg
def test_logo_incruste(cfg, tmp_path):
    from PIL import Image

    logo = tmp_path / "logo.png"
    Image.new("RGBA", (300, 120), (255, 194, 61, 255)).save(logo)
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=black:size=1280x720:rate=25",
                    "-f", "lavfi", "-i", "sine", "-t", "3", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    out = tmp_path / "c.mp4"
    cut.cut_clip(cfg.for_format("paysage"), src, out, 0.0, 2.0, logo=logo)
    frame = tmp_path / "f.png"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", "1", "-i", str(out), "-frames:v", "1", str(frame)],
                   check=True)
    img = Image.open(frame).convert("RGB")
    r, g, b = img.getpixel((1920 - 40 - 100, 40 + 30))    # dans le logo (en haut à droite)
    assert r > 150 and g > 110 and b < 90
    assert max(img.getpixel((200, 900))) < 40              # ailleurs, l'image noire


def test_reglages_rythme_et_logo(cfg, db, monkeypatch):
    from fastapi.testclient import TestClient
    from PIL import Image

    from clipper import accounts
    from clipper.web import app as webapp

    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    uid = accounts.create_user(db, "rythme@exemple.fr", "motdepasse1")
    client = TestClient(webapp.create_app(cfg), base_url="https://testserver")
    client.post("/login", data={"email": "rythme@exemple.fr", "password": "motdepasse1"}, follow_redirects=False)
    assert 'data-rhythm' in client.get("/compte").text
    assert client.post("/api/account/rhythm", json={"mode": "serre"}).json() == {"ok": True}
    assert client.post("/api/account/rhythm", json={"mode": "vite"}).status_code == 400
    owner = db.user(uid)
    assert cut.owner_trim(owner) == "serre" and cut.render_signature(cfg, owner) == "tserre"
    buf = BytesIO()
    Image.new("RGB", (1200, 400), "white").save(buf, "JPEG")
    assert client.put("/api/account/logo", content=buf.getvalue()).status_code == 200
    assert client.put("/api/account/logo", content=b"pas une image").status_code == 400
    path = cut.owner_logo(cfg, owner)
    assert path and Image.open(path).size == (600, 200)
    assert client.get("/compte/logo.png").status_code == 200
    assert cut.render_signature(cfg, owner).startswith("tserre|l")
    client.post("/api/account/logo/delete", json={})
    assert cut.owner_logo(cfg, owner) is None


@ffmpeg
def test_vertical_avec_coupes_logo_et_cadrage(cfg, tmp_path):
    from PIL import Image

    logo = tmp_path / "logo.png"
    Image.new("RGBA", (200, 80), (255, 0, 0, 255)).save(logo)
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25",
                    "-f", "lavfi", "-i", "sine", "-t", "112", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    for framing_choice in ("visage", "duo", "flou"):
        out = tmp_path / f"{framing_choice}.mp4"
        cut.cut_clip(cfg.for_format("vertical"), src, out, 100.0, 110.0, words=WORDS, trim="normal", logo=logo,
                     framing=framing_choice, hook="Accroche")
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                "stream=width,height:format=duration", "-of", "json", str(out)],
                               capture_output=True, text=True, check=True)
        info = json.loads(probe.stdout)
        assert (info["streams"][0]["width"], info["streams"][0]["height"]) == (1080, 1920)
        assert 7.0 <= float(info["format"]["duration"]) <= 7.4
