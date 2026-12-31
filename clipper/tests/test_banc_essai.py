"""Section 11 du dossier d'améliorations : le banc d'essai tourne de bout en bout (services simulés)."""

from __future__ import annotations

import csv
import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest

from clipper import llm, transcript
from tests.conftest import make_deepgram
from tests.test_pipeline import FakeClaude

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")
def test_banc_d_essai(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("banc", ROOT / "tools" / "banc_essai.py")
    banc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(banc)
    videos = tmp_path / "videos"
    videos.mkdir()
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=5",
                    "-f", "lavfi", "-i", "sine", "-t", "300", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(videos / "une_personne.mp4")], check=True)
    monkeypatch.setattr(banc, "VIDEOS", videos)
    monkeypatch.setattr(banc, "OUT_BASE", tmp_path / "out")
    monkeypatch.setattr(transcript, "deepgram_request", lambda *a, **k: make_deepgram(n_sentences=60))
    monkeypatch.setattr(llm, "call_claude", FakeClaude())
    assert banc.main(["--format", "paysage"]) == 0
    report = next((tmp_path / "out").glob("*/rapport.csv"))
    rows = list(csv.DictReader(report.open(encoding="utf-8-sig"), delimiter=";"))
    assert rows[0]["video"] == "une_personne.mp4" and "min_par_heure_de_video" in rows[0]
    assert "publiable_sans_retouche" in rows[0]
