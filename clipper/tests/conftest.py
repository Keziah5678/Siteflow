"""Fixtures communes : config temporaire, base vide, transcription Deepgram synthétique."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from clipper.config import load_config
from clipper.db import DB

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def cfg(tmp_path: Path):
    data = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    data["paths"] = {"data_dir": str(tmp_path / "data"), "prompts_dir": str(ROOT / "prompts")}
    data["analytics"] = {"posthog_key": ""}  # jamais d'envoi réel à PostHog pendant les tests
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_config(tmp_path / "config.yaml")


@pytest.fixture
def db(cfg):
    return DB(cfg.db_path)


def make_deepgram(n_sentences: int = 120, words_per_sentence: int = 10,
                  word_s: float = 0.4, speakers: int = 2) -> dict:
    """Réponse Deepgram factice : phrases de N mots, locuteur alterné toutes les 6 phrases."""
    words, t = [], 0.0
    for s in range(n_sentences):
        speaker = (s // 6) % speakers
        for w in range(words_per_sentence):
            text = f"mot{s}_{w}"
            punct = text + ("." if w == words_per_sentence - 1 else "")
            words.append({"word": text, "punctuated_word": punct, "start": round(t, 2),
                          "end": round(t + word_s * 0.9, 2), "speaker": speaker})
            t += word_s
        t += 0.3  # pause entre phrases
    return {"metadata": {"duration": t},
            "results": {"channels": [{"alternatives": [{"words": words}]}]}}


@pytest.fixture
def deepgram_raw():
    return make_deepgram()


def seed_video(cfg, db, video_id: str, raw: dict, status: str = "telechargee") -> None:
    """Insère une vidéo déjà téléchargée, avec transcription en cache disque."""
    db.add_video(video_id, f"https://www.youtube.com/watch?v={video_id}", None,
                 f"Vidéo {video_id}", raw["metadata"]["duration"])
    db.update_video(video_id, status=status, file_path="/dev/null",
                    meta={"title": f"Vidéo {video_id}", "channel": "Test", "chapters": []})
    path = cfg.subdir("transcripts") / f"{video_id}.deepgram.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
