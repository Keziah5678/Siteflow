"""Phrases, blocs qui se recouvrent, fusion sans chevauchement."""

from clipper.selection import chunk_ranges, load_prompt, merge_candidates, overlap_ratio, render
from clipper.transcript import Word, build_sentences, fmt_ts, parse_deepgram
from tests.conftest import make_deepgram


def test_phrases_coupees_sur_ponctuation_et_locuteur():
    words = [Word("Bonjour", 0, .5, 0), Word("à", .5, .7, 0), Word("tous.", .7, 1, 0),
             Word("Oui", 1.2, 1.5, 0), Word("merci", 1.6, 2, 1), Word("!", 2, 2.1, 1),
             Word("Et", 2.5, 2.7, 1), Word("ensuite?", 2.7, 3, 1)]
    s = build_sentences(words)
    assert [x.text for x in s] == ["Bonjour à tous.", "Oui", "merci !", "Et ensuite?"]
    assert [x.speaker for x in s] == [0, 0, 1, 1]
    assert s[0].start == 0 and s[0].end == 1


def test_tirade_sans_ponctuation_coupee():
    words = [Word(f"m{i}", i, i + .5, 0) for i in range(200)]
    assert len(build_sentences(words, max_words=80)) == 3


def test_un_seul_bloc_si_court():
    s = build_sentences(parse_deepgram(make_deepgram(n_sentences=20)))
    assert chunk_ranges(s, 3600, 600) == [(0, len(s) - 1)]


def test_blocs_couvrent_tout_et_se_recouvrent():
    # ~4,3 s par phrase × 1500 phrases ≈ 1 h 47
    s = build_sentences(parse_deepgram(make_deepgram(n_sentences=1500)))
    ranges = chunk_ranges(s, max_s=40 * 60, overlap_s=5 * 60)
    assert len(ranges) >= 3
    assert ranges[0][0] == 0 and ranges[-1][1] == len(s) - 1
    for (a1, b1), (a2, b2) in zip(ranges, ranges[1:]):
        assert a2 <= b1, "les blocs doivent se recouvrir"
        overlap = s[b1].end - s[a2].start
        assert 4 * 60 <= overlap <= 5 * 60 + 5
        assert a2 > a1, "progression garantie"
    for a, b in ranges:
        assert s[b].end - s[a].start <= 40 * 60


def c(start, end, score):
    return {"start": start, "end": end, "score": score, "topic": "t"}


def test_chevauchement_rapporte_au_plus_court():
    assert overlap_ratio(c(0, 100, 0), c(90, 300, 0)) == 0.1
    assert overlap_ratio(c(0, 100, 0), c(100, 200, 0)) == 0
    assert overlap_ratio(c(0, 300, 0), c(100, 200, 0)) == 1.0


def test_fusion_garde_le_meilleur_et_rejette_les_doublons():
    cands = [c(0, 200, 70), c(10, 210, 90), c(195, 400, 80), c(500, 700, 60), c(500, 700, 60)]
    kept = merge_candidates(cands, max_overlap=0.2, max_clips=15)
    assert [k["score"] for k in kept] == [90, 80, 60]


def test_fusion_plafonnee():
    cands = [c(i * 300, i * 300 + 200, 50 + i) for i in range(30)]
    kept = merge_candidates(cands, 0.2, 15)
    assert len(kept) == 15 and kept[0]["score"] == 79


def test_prompt_charge_et_rendu(cfg):
    system, user = load_prompt(cfg, "selection")
    assert "<!--" not in system and "Tu es éditeur" in system
    assert "{{transcript}}" in user
    out = render(user, {"transcript": "#0 [0:00–0:03] S0: Salut."})
    assert "#0 [0:00–0:03] S0: Salut." in out
    assert "{{title}}" in out  # variable non fournie : laissée visible


def test_format_temps():
    assert fmt_ts(12.7) == "0:12"
    assert fmt_ts(3725) == "1:02:05"
