"""Découpe ffmpeg et miniatures sur une vraie (petite) vidéo synthétique."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from clipper.cut import cut_clip
from clipper.thumbs import compose, frame_times, pick_best

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")


@pytest.fixture(scope="module")
def source(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("src") / "source.mkv"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000",
                    "-t", "10", "-af", "volume=-30dB",
                    "-c:v", "libx264", "-preset", "ultrafast", "-g", "250", "-c:a", "aac", str(path)],
                   check=True)
    return path


def probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,width,height,sample_rate:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def loudness(path: Path) -> float:
    out = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", out)[-1])


def test_decoupe_precise_1080p_et_volume(cfg, source, tmp_path):
    cfg.data["clips"]["x264_preset"] = "ultrafast"
    out = tmp_path / "clip.mp4"
    # Début entre deux images clés (GOP de 10 s) : la découpe doit rester précise.
    cut_clip(cfg, source, out, 2.37, 6.37)
    info = probe(out)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    audio = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert (video["width"], video["height"]) == (1920, 1080)
    assert audio["sample_rate"] == "48000"
    assert float(info["format"]["duration"]) == pytest.approx(4.0, abs=0.06)
    assert loudness(out) == pytest.approx(-14, abs=1.5)  # source à environ −33 LUFS


def test_miniature_1280x720_sous_2_mo(cfg, source, tmp_path):
    frame = tmp_path / "f.jpg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", "3", "-i", str(source),
                    "-frames:v", "1", str(frame)], check=True)
    out = compose(cfg, frame, "Le secret des pros", tmp_path / "thumb.jpg")
    img = Image.open(out)
    assert img.size == (1280, 720)
    assert out.stat().st_size < 2 * 1024 * 1024


def test_choix_de_l_image():
    frames = [{"sharpness": 900, "face": 0}, {"sharpness": 300, "face": 0.05},
              {"sharpness": 500, "face": 0.02}, {"sharpness": 100, "face": 0}]
    assert pick_best(frames) == 2  # la plus nette parmi celles avec visage
    assert pick_best([{"sharpness": 1, "face": 0}, {"sharpness": 5, "face": 0}]) == 1


def test_instants_repartis_dans_le_clip():
    t = frame_times(100, 300, 10)
    assert len(t) == 10 and t[0] == 110 and t[-1] == 290


def test_notation_des_images(source, tmp_path):
    from clipper.thumbs import score_frame
    frame = tmp_path / "f.jpg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", "3", "-i", str(source),
                    "-frames:v", "1", str(frame)], check=True)
    score = score_frame(frame)
    assert score["sharpness"] > 0
    assert score["face"] == 0  # mire de test : pas de visage
