"""Titres : longueur, tags, texte de miniature, parsing de la réponse."""

import json

import pytest

from clipper.titles import clean_tags, clean_thumb_text, footer, parse_titles, shorten


def test_titre_raccourci_sur_un_mot():
    long = "Pourquoi la plupart des gens échouent à épargner chaque mois et comment y remédier"
    out = shorten(long, 60)
    assert len(out) <= 60 and not out.endswith(" ")
    assert long.startswith(out)
    assert shorten("  « Titre court »  ", 60) == "Titre court"


def test_tags_nettoyes_dedoublonnes_et_limites():
    tags = ["#Finance", "finance", "Épargne", "budget, perso", ""] + [f"tag{i}" for i in range(20)]
    out = clean_tags(tags)
    assert len(out) == 10
    assert out[:3] == ["finance", "épargne", "budget perso"]


def test_texte_miniature_4_mots_max():
    assert clean_thumb_text("Le secret\n des riches enfin révélé") == "Le secret des riches"


def test_parsing_reponse_titres():
    text = json.dumps({"clips": [
        {"clip_id": 1, "titles": ["A" * 70, "Titre 2", "Titre 3", "Titre 4"], "description": "D",
         "tags": ["x"], "thumbnail_text": "Un deux trois"},
        {"clip_id": 99, "titles": ["X"], "description": "", "tags": [], "thumbnail_text": ""},
    ]})
    out, warnings = parse_titles(text, {1, 2}, 60)
    assert list(out) == [1]
    assert len(out[1]["titles"]) == 3 and len(out[1]["titles"][0]) <= 60
    assert any("inconnu" in w for w in warnings)
    assert any("sans titres" in w for w in warnings)


def test_parsing_sans_clips():
    with pytest.raises(ValueError):
        parse_titles('{"autre": 1}', {1}, 60)


def test_pied_de_description(cfg):
    out = footer(cfg, "abc123", 754.6, "Mon podcast")
    assert out == "Extrait de « Mon podcast » (à partir de 12:34) : https://www.youtube.com/watch?v=abc123&t=754s"
