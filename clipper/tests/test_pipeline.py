"""Doublons, idempotence, reprise après crash, isolation des échecs."""

import json

import pytest

import re

from clipper import cut, ingest, llm, pipeline, thumbs, transcript
from clipper.llm import ClaudeResult
from tests.conftest import make_deepgram, seed_video


class FakeClaude:
    """Répond aux deux prompts (sélection, titres) et compte les appels."""

    def __init__(self, fail_for: set[str] | None = None):
        self.calls = 0
        self.fail_for = fail_for or set()

    def __call__(self, cfg, system, user, schema):
        self.calls += 1
        for vid in self.fail_for:
            if f"Vidéo {vid}" in user:
                raise RuntimeError("panne simulée")
        if "candidates" in schema["properties"]:
            # ~4,3 s par phrase : 35 phrases ≈ 2 min 30.
            cands = [{"start_sentence": a, "end_sentence": a + 35, "topic": f"Sujet {a}",
                      "score": 90 - a // 10, "reason": "test"} for a in (5, 45, 47, 84)]
            return ClaudeResult(json.dumps({"candidates": cands}), "claude-opus-5-5", 20000, 800)
        ids = [int(i) for i in re.findall(r'<clip id="(\d+)"', user)]
        clips = [{"clip_id": i, "titles": [f"Titre A {i}", f"Titre B {i}", f"Titre C {i}"],
                  "description": "Desc.", "tags": [f"t{k}" for k in range(12)],
                  "thumbnail_text": "Trois mots ici"} for i in ids]
        return ClaudeResult(json.dumps({"clips": clips}), "claude-opus-5-5", 5000, 1500)


@pytest.fixture(autouse=True)
def no_media(monkeypatch):
    """Découpe et miniatures factices (testées à part sur une vraie vidéo)."""
    def fake_cut(cfg, db, vid):
        for c in db.clips(vid, ["candidat", "valide"]):
            db.update_clip(c["id"], clip_path="/dev/null", cut_sig=cut.signature(c["start"], c["end"]))
        db.update_video(vid, status="decoupee")

    def fake_thumbs(cfg, db, vid):
        db.update_video(vid, status="en_revue")
    monkeypatch.setattr(cut, "cut_video", fake_cut)
    monkeypatch.setattr(thumbs, "thumbs_video", fake_thumbs)


@pytest.fixture
def fake_claude(monkeypatch):
    fake = FakeClaude()
    monkeypatch.setattr(llm, "call_claude", fake)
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
    assert row["status"] == "en_revue"
    clips = db.clips("vid1")
    # (45→80) et (47→82) se chevauchent à > 20 % : un seul est gardé.
    assert len(clips) == 3
    assert all(c["title"] == f"Titre A {c['id']}" for c in clips)
    assert all(len(json.loads(c["tags_json"])) == 10 for c in clips)
    assert all("watch?v=vid1&t=" in c["description"] for c in clips)
    assert fake_claude.calls == 2  # sélection + titres
    expected = (20000 * 4 + 800 * 20 + 5000 * 4 + 1500 * 20) / 1e6
    assert db.cost_by_video()["vid1"] == pytest.approx(expected)

    # Deuxième passage : rien à refaire, aucun appel payant.
    assert pipeline.run(cfg, db) == (0, 0, 0)
    assert fake_claude.calls == 2


def test_reprise_apres_crash_utilise_le_cache(cfg, db, fake_claude, no_network, monkeypatch):
    seed_video(cfg, db, "vid1", make_deepgram())
    # Crash juste après la réponse de Claude, avant l'enregistrement des candidats.
    real_save = db.save_candidates
    monkeypatch.setattr(db, "save_candidates", lambda *a: (_ for _ in ()).throw(RuntimeError("crash")))
    assert pipeline.run(cfg, db) == (0, 1, 0)
    assert db.video("vid1")["status"] == "transcrite"
    monkeypatch.setattr(db, "save_candidates", real_save)
    assert pipeline.run(cfg, db) == (1, 0, 0)
    assert fake_claude.calls == 2, "la sélection doit venir du cache (1 appel sélection + 1 appel titres)"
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
    monkeypatch.setattr(llm, "call_claude", fake)
    seed_video(cfg, db, "bad", make_deepgram())
    seed_video(cfg, db, "good", make_deepgram())
    assert pipeline.run(cfg, db) == (1, 1, 0)
    assert db.video("good")["status"] == "en_revue"
    bad = db.video("bad")
    assert bad["status"] == "transcrite"  # resté à l'étape échouée
    assert "panne simulée" in bad["error"] and bad["attempts"] == 1


def test_video_sautee_apres_trop_d_echecs(cfg, db, monkeypatch, no_network):
    monkeypatch.setattr(llm, "call_claude", FakeClaude(fail_for={"bad"}))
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
