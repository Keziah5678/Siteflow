"""Bornes : recalage sur les mots, marge de 0,3 s, rejet hors 2-5 min avec raison."""

import json

import pytest

from clipper.bounds import apply_bounds, check_duration, fmt_duration, snap
from clipper.transcript import Word, build_sentences, parse_deepgram
from tests.conftest import make_deepgram, seed_video


def words_with_gaps():
    # Phrase 0 : 0-2 s ; pause ; phrase 1 : 5-9 s ; pause courte ; phrase 2 : 9,1-12 s
    return [Word("Un", 0.0, 0.5, 0), Word("deux.", 1.0, 2.0, 0),
            Word("Trois", 5.0, 6.0, 0), Word("quatre.", 8.0, 9.0, 0),
            Word("Cinq", 9.1, 10.0, 0), Word("six.", 11.0, 12.0, 0)]


def test_marge_de_03_s_quand_il_y_a_de_la_place():
    w = words_with_gaps()
    s = build_sentences(w)
    start, end = snap(s, w, 1, 1, margin=0.3)
    assert start == pytest.approx(4.7)   # 5,0 − 0,3
    assert end == pytest.approx(9.05)    # pause de 0,1 s : on s'arrête au milieu, sans mordre « Cinq »


def test_marge_ne_mord_pas_le_mot_precedent():
    w = words_with_gaps()
    s = build_sentences(w)
    start, _ = snap(s, w, 2, 2, margin=0.3)
    assert start == pytest.approx(9.05)  # milieu entre 9,0 (fin de « quatre. ») et 9,1


def test_bornes_limitees_au_debut_et_a_la_fin_de_la_video():
    w = words_with_gaps()
    s = build_sentences(w)
    start, end = snap(s, w, 0, 2, margin=0.3, total=12.1)
    assert start == 0.0
    assert end == pytest.approx(12.1)


def test_controle_de_duree_et_raisons():
    assert check_duration(0, 150, 120, 300) is None
    assert check_duration(0, 120, 120, 300) is None
    assert check_duration(0, 300, 120, 300) is None
    assert check_duration(0, 95, 120, 300) == "Trop court : 1 min 35 (minimum 2 min 00)"
    assert check_duration(10, 341, 120, 300) == "Trop long : 5 min 31 (maximum 5 min 00)"
    assert fmt_duration(42) == "42 s"


def test_controle_de_duree_tolere_une_seconde():
    assert check_duration(0, 90.4, 30, 90) is None  # « 1 min 30 (maximum 1 min 30) » n'est plus rejeté


def test_etape_bornes_rejette_et_explique(cfg, db):
    raw = make_deepgram(n_sentences=200)
    seed_video(cfg, db, "v", raw)
    from clipper.transcript import transcribe
    transcribe(cfg, db, "v")
    sentences = build_sentences(parse_deepgram(raw))
    cands = []
    for a, b in [(0, 10), (20, 55), (60, 140)]:  # ≈ 45 s, ≈ 2 min 35, ≈ 5 min 50
        cands.append({"start_sentence": a, "end_sentence": b, "start": sentences[a].start,
                      "end": sentences[b].end, "topic": f"t{a}", "score": 80})
    db.save_candidates("v", cands)
    apply_bounds(cfg, db, "v")
    clips = {c["start_sentence"]: c for c in db.clips("v")}
    assert clips[0]["status"] == "hors_duree" and clips[0]["reject_reason"].startswith("Trop court")
    # Trop long : raccourci (phrases de fin retirées) au lieu d'être écarté, l'accroche est gardée.
    long_ = clips[60]
    assert long_["status"] == "candidat" and long_["end_sentence"] < 140
    assert 120 <= long_["end"] - long_["start"] <= 301
    ok = clips[20]
    assert ok["status"] == "candidat"
    # Marge de 0,3 s, réduite au milieu de la pause quand la pause est plus courte que 2 × 0,3 s.
    prev_end, next_start = sentences[19].end, sentences[56].start
    assert ok["start"] == pytest.approx(max(sentences[20].start - 0.3, (prev_end + sentences[20].start) / 2))
    assert ok["end"] == pytest.approx(min(sentences[55].end + 0.3, (sentences[55].end + next_start) / 2))
    assert ok["start"] < sentences[20].start and ok["end"] > sentences[55].end
    assert db.video("v")["status"] == "bornee"
