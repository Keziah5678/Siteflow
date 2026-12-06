"""Doublons, idempotence, reprise après crash, isolation des échecs."""

import json

import pytest

from clipper import ingest, pipeline, selection, transcript
from clipper.selection import ClaudeResult
from tests.conftest import make_deepgram, seed_video


class FakeClaude:
    """Renvoie des candidats plausibles et compte les appels."""

    def __init__(self, fail_for: set[str] | None = None):
        self.calls = 0
        self.fail_for = fail_for or set()

    def __call__(self, cfg, system, user, schema):
        self.calls += 1
        for vid in self.fail_for:
            if f"Vidéo {vid}" in user:
                raise RuntimeError("panne simulée")
        cands = [{"start_sentence": a, "end_sentence": a + 25, "topic": f"Sujet {a}",
                  "score": 90 - a // 10, "reason": "test"} for a in (5, 40, 42, 80)]
        return ClaudeResult(json.dumps({"candidates": cands}), "claude-opus-5-5", 20000, 800)


@pytest.fixture
def fake_claude(monkeypatch):
    fake = FakeClaude()
    monkeypatch.setattr(selection, "call_claude", fake)
    return fake


@pytest.fixture
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("aucun appel réseau attendu")
    monkeypatch.setattr(transcript, "deepgram_request", boom)
    monkeypatch.setattr(ingest, "download", boom)


def test_video_ajoutee_deux_fois(db):
    assert db.add_video("abc", "u", None) is True
    assert db.add_video("abc", "u", None) is False
    assert len(db.videos()) == 1


def test_candidats_non_dupliques(db):
    db.add_video("abc", "u", None)
    cand = {"start": 10.0, "end": 150.0, "topic": "t", "score": 80}
    assert db.save_candidates("abc", [cand]) == 1
    assert db.save_candidates("abc", [cand]) == 0
    assert len(db.clips("abc")) == 1


def test_pipeline_complet_puis_idempotent(cfg, db, fake_claude, no_network):
    seed_video(cfg, db, "vid1", make_deepgram())
    assert pipeline.run(cfg, db) == (1, 0, 0)
    row = db.video("vid1")
    assert row["status"] == "selectionnee"
    clips = db.clips("vid1")
    # (40→65) et (42→67) se chevauchent à > 20 % : un seul est gardé.
    assert len(clips) == 3
    assert fake_claude.calls == 1
    assert db.cost_by_video()["vid1"] == pytest.approx((20000 * 4 + 800 * 20) / 1e6)

    # Deuxième passage : rien à refaire, aucun appel payant.
    assert pipeline.run(cfg, db) == (0, 0, 0)
    assert fake_claude.calls == 1


def test_reprise_apres_crash_utilise_le_cache(cfg, db, fake_claude, no_network):
    seed_video(cfg, db, "vid1", make_deepgram())
    pipeline.run(cfg, db)
    # Simule un crash juste avant l'enregistrement des candidats.
    with db.tx() as c:
        c.execute("DELETE FROM clips")
        c.execute("UPDATE videos SET status='transcrite'")
    pipeline.run(cfg, db)
    assert fake_claude.calls == 1, "la réponse de Claude doit venir du cache"
    assert len(db.clips("vid1")) == 3


def test_transcription_jamais_refaite(cfg, db, monkeypatch, fake_claude):
    calls = []
    monkeypatch.setattr(transcript, "deepgram_request", lambda *a: calls.append(1))
    seed_video(cfg, db, "vid1", make_deepgram())  # transcription déjà en cache disque
    pipeline.run(cfg, db)
    assert calls == []
    assert db.transcript("vid1")["words_count"] == 1200


def test_un_echec_ne_bloque_pas_les_autres(cfg, db, monkeypatch, no_network):
    fake = FakeClaude(fail_for={"bad"})
    monkeypatch.setattr(selection, "call_claude", fake)
    seed_video(cfg, db, "bad", make_deepgram())
    seed_video(cfg, db, "good", make_deepgram())
    assert pipeline.run(cfg, db) == (1, 1, 0)
    assert db.video("good")["status"] == "selectionnee"
    bad = db.video("bad")
    assert bad["status"] == "transcrite"  # resté à l'étape échouée
    assert "panne simulée" in bad["error"] and bad["attempts"] == 1


def test_video_sautee_apres_trop_d_echecs(cfg, db, monkeypatch, no_network):
    monkeypatch.setattr(selection, "call_claude", FakeClaude(fail_for={"bad"}))
    seed_video(cfg, db, "bad", make_deepgram())
    for _ in range(3):
        pipeline.run(cfg, db)
    assert pipeline.run(cfg, db) == (0, 0, 1)
    assert pipeline.run(cfg, db, force=True) == (0, 1, 0)


def test_classification_url():
    assert ingest.classify_url("https://www.youtube.com/@MaChaine")[0] == "chaine"
    assert ingest.classify_url("https://www.youtube.com/@MaChaine").__getitem__(1).endswith("/videos")
    assert ingest.classify_url("https://www.youtube.com/playlist?list=PL123")[0] == "playlist"
    assert ingest.classify_url("https://www.youtube.com/watch?v=abc&list=PL1")[0] == "video"
    assert ingest.classify_url("https://youtu.be/abc")[0] == "video"
