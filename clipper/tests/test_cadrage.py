"""Cadrage des clips verticaux : visage recadré, sinon image entière sur fond flou (jeu, sport, écran)."""

import subprocess
from pathlib import Path

from clipper import cut


def make_video(path: Path, size: str) -> Path:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25",
                    "-t", "4", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def test_sans_visage_image_entiere_sur_fond_flou(tmp_path):
    src = make_video(tmp_path / "jeu.mp4", "1280x720")
    assert cut.vertical_layout(src, 0.5, 3.5) == ("flou", 0.5)
    vf = cut.video_filter("vertical", 0.5, None, "flou")
    assert "boxblur" in vf and "overlay" in vf and "scale=1080:-2" in vf and "crop=w=" not in vf


def test_source_deja_verticale_pas_de_fond_flou(tmp_path):
    src = make_video(tmp_path / "tel.mp4", "720x1280")
    assert cut.vertical_layout(src, 0.5, 3.5)[0] == "visage"


def test_rendu_vertical_flou_en_1080x1920(tmp_path):
    src = make_video(tmp_path / "jeu.mp4", "1280x720")
    out = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-t", "1",
                    "-vf", cut.video_filter("vertical", 0.5, None, "flou"), str(out)], check=True)
    dims = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                           "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout.strip()
    assert dims == "1080,1920"


def test_recoller_le_meme_lien_refait_la_video(cfg, db, monkeypatch):
    from clipper import ingest
    monkeypatch.setattr(ingest, "expand", lambda c, url: ("video", [
        {"id": "abc123", "url": url, "title": "Ma partie", "duration": 900}]))
    url = "https://www.youtube.com/watch?v=abc123"
    assert ingest.add_url(cfg, db, url, None, "vertical") == (1, 0, 0)
    assert ingest.add_url(cfg, db, url, None, "paysage") == (1, 0, 0)
    ids = sorted(v["id"] for v in db.videos())
    assert ids == ["abc123", "abc123-2"]
    assert db.video("abc123-2")["format"] == "paysage"
