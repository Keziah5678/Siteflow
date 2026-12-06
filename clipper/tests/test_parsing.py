"""Parsing et validation de la sortie de Claude."""

import json

import pytest

from clipper.selection import extract_json, parse_candidates
from clipper.transcript import build_sentences, parse_deepgram
from tests.conftest import make_deepgram


@pytest.fixture
def sentences():
    return build_sentences(parse_deepgram(make_deepgram(n_sentences=50)))


def cand(a, b, score=80, topic="Un sujet", reason="Parce que"):
    return {"start_sentence": a, "end_sentence": b, "topic": topic, "score": score, "reason": reason}


def test_json_valide(sentences):
    text = json.dumps({"candidates": [cand(2, 20), cand(25, 40, 91)]})
    valid, errors = parse_candidates(text, sentences)
    assert errors == []
    assert [c["score"] for c in valid] == [80, 91]
    assert valid[0]["start"] == sentences[2].start
    assert valid[0]["end"] == sentences[20].end


def test_bloc_markdown_et_texte_autour(sentences):
    text = "Voici :\n```json\n" + json.dumps({"candidates": [cand(1, 9)]}) + "\n```\nBonne journée"
    valid, _ = parse_candidates(text, sentences)
    assert len(valid) == 1


def test_json_noye_dans_du_texte():
    assert extract_json('blabla {"candidates": []} fin') == {"candidates": []}


def test_liste_nue_acceptee(sentences):
    valid, _ = parse_candidates(json.dumps([cand(3, 8)]), sentences)
    assert len(valid) == 1


def test_candidats_invalides_ecartes_avec_motif(sentences):
    text = json.dumps({"candidates": [
        cand(10, 5),                       # fin avant début
        cand(0, 999),                      # hors transcription
        {"start_sentence": 1, "topic": "x", "score": 50},  # champ manquant
        cand(1, 4, topic="   "),           # sujet vide
        cand(5, 12, score="abc"),          # note non numérique
        cand(6, 14),                       # le seul valide
    ]})
    valid, errors = parse_candidates(text, sentences)
    assert len(valid) == 1 and valid[0]["start_sentence"] == 6
    assert len(errors) == 5
    assert any("avant le début" in e for e in errors)
    assert any("hors de la transcription" in e for e in errors)


def test_note_bornee_et_arrondie(sentences):
    text = json.dumps({"candidates": [cand(1, 5, score=140), cand(6, 9, score=-3), cand(10, 12, score=77.6)]})
    valid, _ = parse_candidates(text, sentences)
    assert [c["score"] for c in valid] == [100, 0, 78]


def test_bornes_limitees_au_bloc(sentences):
    text = json.dumps({"candidates": [cand(5, 15), cand(25, 30)]})
    valid, errors = parse_candidates(text, sentences, allowed=(20, 40))
    assert [c["start_sentence"] for c in valid] == [25]
    assert len(errors) == 1


def test_reponse_sans_json(sentences):
    with pytest.raises(ValueError):
        parse_candidates("Désolé, je ne peux pas.", sentences)


def test_champ_candidates_absent(sentences):
    with pytest.raises(ValueError):
        parse_candidates('{"clips": []}', sentences)
