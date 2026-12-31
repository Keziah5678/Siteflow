"""Lot 2 du dossier d'améliorations : note par critères, accroche, classement global, bonus du son,
apprentissage et recherche libre d'un moment."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from clipper import cut, llm, selection, transcript
from clipper.llm import ClaudeResult
from clipper.transcript import build_sentences, parse_deepgram
from tests.conftest import make_deepgram, seed_video


def answer(cands, title="Titre"):
    return json.dumps({"video_title": title, "candidates": cands})


def cand(a, b, crit=(25, 20, 15, 10, 5), hook="Il a tout perdu en une nuit", topic="Sujet"):
    keys = ("accroche", "autonomie", "chute", "emotion", "partage")
    return {"start_sentence": a, "end_sentence": b, "topic": topic, "reason": "r",
            "criteria": dict(zip(keys, crit)), "hook_text": hook}


def test_note_somme_des_criteres_bornes():
    s = build_sentences(parse_deepgram(make_deepgram(n_sentences=40)))
    text = answer([cand(2, 10, crit=(99, 20, 15, 10, 5), hook="  « Un deux trois quatre cinq six sept huit neuf dix »  ")])
    (c,), errors = selection.parse_candidates(text, s)
    assert not errors
    assert c["criteria"]["accroche"] == 30  # borné à son maximum
    assert c["score"] == 30 + 20 + 15 + 10 + 5
    assert c["hook"] == "Un deux trois quatre cinq six sept huit"  # 8 mots au plus, sans guillemets


def test_ancienne_reponse_sans_criteres_toujours_lue():
    s = build_sentences(parse_deepgram(make_deepgram(n_sentences=40)))
    old = json.dumps({"video_title": "x", "candidates": [
        {"start_sentence": 1, "end_sentence": 8, "topic": "t", "score": 77, "reason": "r"}]})
    (c,), _ = selection.parse_candidates(old, s)
    assert c["score"] == 77 and c["criteria"] is None and c["hook"] is None


def test_classement_global_sur_video_longue(cfg, db, monkeypatch):
    raw = make_deepgram(n_sentences=1500)  # ≈ 1 h 47 : plusieurs blocs
    seed_video(cfg, db, "longue00001", raw)
    transcript.transcribe(cfg, db, "longue00001")
    cfg.data.setdefault("selection", {}).update(chunk_minutes=40, chunk_overlap_minutes=5, audio_bonus=False)
    calls = []

    def fake(c, system, user, schema):
        calls.append(user)
        if "ranking" in schema["properties"]:
            # Le classement global inverse l'ordre des blocs : le candidat du dernier bloc devient le meilleur.
            n = user.count("<candidat ")
            ranking = [{"id": i, "criteria": {"accroche": 5 + i * 5, "autonomie": 10, "chute": 10, "emotion": 5,
                                              "partage": 5}} for i in range(n)]
            return ClaudeResult(json.dumps({"ranking": ranking}), "m", 10, 10)
        first = int(user.split("<transcription>\n#")[1].split(" ")[0])
        return ClaudeResult(answer([cand(first + 5, first + 20, crit=(30, 25, 20, 15, 10))]), "m", 10, 10)

    monkeypatch.setattr(llm, "call_claude", fake)
    final = selection.select(cfg.for_format("horizontal"), db, "longue00001")
    assert any("<candidat " in u for u in calls)  # une requête de classement a été faite
    scores = [c["score"] for c in final]
    assert scores == sorted(scores, reverse=True) and len(set(scores)) == len(scores)
    assert final[0]["start"] > final[-1]["start"]  # l'ordre vient du classement global


def test_exemples_appris_des_clips_gardes_et_jetes(cfg, db):
    raw = make_deepgram(n_sentences=40)
    seed_video(cfg, db, "ancienne001", raw, status="en_revue")
    db.save_candidates("ancienne001", [
        {"start": 0, "end": 40, "topic": "L'histoire du voyage", "score": 80},
        {"start": 50, "end": 90, "topic": "Les remerciements", "score": 60}])
    db.update_video("ancienne001", status="en_revue")
    ids = [c["id"] for c in db.clips("ancienne001")]
    db.update_clip(ids[0], status="valide", views=1200)
    db.update_clip(ids[1], status="rejete")
    seed_video(cfg, db, "nouvelle001", raw)
    text = selection.learning_examples(db, db.video("nouvelle001"))
    assert "gardé : « L'histoire du voyage » (1200 vues)" in text and "jeté : « Les remerciements »" in text
    assert selection.learning_examples(db, db.video("ancienne001")).count("gardé") == 0  # pas la vidéo elle-même


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")
def test_bonus_du_son_pour_un_eclat(cfg, tmp_path):
    src = tmp_path / "rires.mp4"
    # Voix calme, puis un éclat très fort de 4 s (rires, applaudissements) vers 40 s.
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=5",
                    "-f", "lavfi", "-i", "anoisesrc=amplitude=0.02:d=90",
                    "-f", "lavfi", "-i", "anoisesrc=amplitude=0.9:d=4",
                    "-filter_complex", "[2:a]adelay=40000|40000[b];[1:a][b]amix=inputs=2:normalize=0[a]",
                    "-map", "0:v", "-map", "[a]", "-t", "90", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    row = {"file_path": str(src), "id": "x"}
    calme = {"start": 5.0, "end": 30.0, "score": 70, "criteria": {"accroche": 20}}
    eclat = {"start": 30.0, "end": 60.0, "score": 70, "criteria": {"accroche": 20}}
    selection.audio_bonus(cfg, row, [calme, eclat])
    assert calme["score"] == 70
    assert 71 <= eclat["score"] <= 75 and eclat["criteria"]["bonus_son"] >= 1


def test_recherche_libre_ajoute_des_clips(cfg, db, monkeypatch):
    raw = make_deepgram(n_sentences=60)
    seed_video(cfg, db, "cherche0001", raw)
    transcript.transcribe(cfg, db, "cherche0001")
    db.save_candidates("cherche0001", [{"start": 0.0, "end": 40.0, "topic": "Déjà là", "score": 80}])
    db.update_video("cherche0001", status="en_revue")
    seen = {}

    def fake(c, system, user, schema):
        seen["user"] = user
        # Un passage qui recouvre le clip existant (écarté) et un nouveau.
        return ClaudeResult(answer([cand(0, 8, topic="Doublon"), cand(30, 45, topic="L'argent")]), "m", 5, 5)

    monkeypatch.setattr(llm, "call_claude", fake)
    added = selection.search_moments(cfg.for_format("vertical"), db, "cherche0001", "quand il parle d'argent")
    assert "<demande>quand il parle d'argent</demande>" in seen["user"]
    assert added == 1
    topics = {c["topic"]: c for c in db.clips("cherche0001")}
    assert "Doublon" not in topics and topics["L'argent"]["reason"].startswith("Trouvé pour « quand il parle d'argent »")
    assert topics["L'argent"]["hook"] == "Il a tout perdu en une nuit"
    assert db.video("cherche0001")["status"] == "selectionnee"  # repasse par bornes, titres, découpe


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")
def test_accroche_incrustee_au_debut(cfg, tmp_path):
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine", "-t", "6", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    ass = cut.write_ass([], tmp_path / "a.ass", hook="Il a tout perdu", duration=6, hook_seconds=2.5)
    text = ass.read_text(encoding="utf-8")
    assert "Style: Accroche" in text and "Dialogue: 2,0:00:00.00,0:00:02.50,Accroche,,0,0,0,,IL A TOUT PERDU" in text
    out = tmp_path / "clip.mp4"
    cut.cut_clip(cfg.for_format("vertical"), src, out, 0.0, 5.0, hook="Il a tout perdu")
    assert out.exists() and out.stat().st_size > 10_000
    # La signature change avec l'accroche (re-découpe), pas pour un ancien clip sans accroche.
    base = {"start": 0.0, "end": 5.0, "sub_pos": None, "title_pos": None, "overlay_title": None, "hook": None}
    assert cut.clip_signature(base) == "0.000-5.000"
    assert cut.clip_signature({**base, "hook": "Il a tout perdu"}).startswith("0.000-5.000|h")


def test_recherche_depuis_la_page(cfg, db, monkeypatch):
    from fastapi.testclient import TestClient

    from clipper.web import app as webapp

    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    jobs = []
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, key, label, fn: jobs.append((key, fn)) or True)
    client = TestClient(webapp.create_app(cfg), base_url="https://testserver")
    client.post("/login", data={"email": "admin", "password": "secret-test"}, follow_redirects=False)
    seed_video(cfg, db, "page0000001", make_deepgram(n_sentences=60))
    transcript.transcribe(cfg, db, "page0000001")
    db.save_candidates("page0000001", [{"start": 0.0, "end": 40.0, "topic": "Déjà là", "score": 80,
                                        "criteria": {"accroche": 25, "autonomie": 20, "chute": 15, "emotion": 10,
                                                     "partage": 10}}])
    db.update_video("page0000001", status="en_revue")
    page = client.get("/video/page0000001").text
    assert 'data-moment-search="page0000001"' in page and "Pourquoi ce passage ?" in page
    assert client.post("/api/video/page0000001/search", json={"query": "ok"}).status_code == 400
    r = client.post("/api/video/page0000001/search", json={"query": "quand il parle d'argent"})
    assert r.status_code == 200, r.text
    assert [k for k, _ in jobs if k.startswith("pipeline:")] == ["pipeline:page0000001"]
