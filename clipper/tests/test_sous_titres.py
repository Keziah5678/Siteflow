"""Lot 3 du dossier d'améliorations : dictionnaire, gros mots, découpage des groupes, couleur/taille, .srt."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from clipper import captions, cut, transcript
from clipper.transcript import Word
from tests.conftest import make_deepgram, seed_video


def W(text, t):
    return Word(text, t, t + 0.3, 0)


def test_dictionnaire_lu_et_applique():
    fixes = captions.parse_dictionary("clipeur = Clipper\njean pierre → Jean-Pierre\nligne sans signe\n = vide")
    assert fixes == [("clipeur", "Clipper"), ("jean pierre", "Jean-Pierre")]
    words = [W("Le", 0), W("clipeur,", .4), W("c'est", .8), W("Jean", 1.2), W("Pierre.", 1.6)]
    out = captions.apply_fixes(words, fixes)
    assert [w.text for w in out] == ["Le", "Clipper,", "c'est", "Jean-Pierre."]
    assert out[-1].start == 1.2 and out[-1].end == pytest.approx(1.9)
    assert captions.keyterms(fixes) == ["Clipper", "Jean-Pierre"]


def test_gros_mots_masques_sur_demande():
    words = [W("Putain,", 0), W("c'est", .4), W("beau", .8)]
    assert [w.text for w in captions.apply_fixes(words, [], mask=False)][0] == "Putain,"
    assert [w.text for w in captions.apply_fixes(words, [], mask=True)] == ["P*****,", "c'est", "beau"]
    assert captions.mask_word("consulter") == "consulter"


def test_petit_mot_jamais_seul_en_fin_de_groupe():
    words = [W(t, i * .35) for i, t in enumerate(["Il", "parle", "de", "son", "projet", "fou"])]
    groups = [g[2] for g in cut.caption_groups(words, 0, 10)]
    assert groups == ["Il parle", "de son projet", "fou"]
    assert not any(g.split()[-1] in captions.SMALL_WORDS for g in groups[:-1])


def test_couleur_et_taille(tmp_path):
    groups = [(0, 1, "BONJOUR", [])]
    base = cut.write_ass(groups, tmp_path / "a.ass").read_text(encoding="utf-8")
    big = cut.write_ass(groups, tmp_path / "b.ass", color=captions.COLORS["rose"], scale=1.2).read_text(encoding="utf-8")
    assert base != big and "&H00A307F1" in big
    size = lambda t: int(t.split("Style: Clip,")[1].split(",")[1])  # noqa: E731
    assert size(big) == round(size(base) * 1.2)


def test_export_srt_et_reglages(cfg, db, monkeypatch):
    from fastapi.testclient import TestClient

    from clipper.web import app as webapp

    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    client = TestClient(webapp.create_app(cfg), base_url="https://testserver")
    client.post("/login", data={"email": "admin", "password": "secret-test"}, follow_redirects=False)
    r = client.post("/api/account/captions", json={"color": "or", "size": "grand", "mask": True,
                                                    "dictionary": "bonjour = Salut"})
    assert r.json() == {"ok": True, "count": 1}
    assert client.post("/api/account/captions", json={"color": "violet"}).status_code == 400
    seed_video(cfg, db, "srt00000001", make_deepgram(n_sentences=30))
    transcript.transcribe(cfg, db, "srt00000001")
    db.save_candidates("srt00000001", [{"start": 0.0, "end": 20.0, "topic": "T", "score": 80,
                                        "start_sentence": 0, "end_sentence": 3}])
    clip = db.clips("srt00000001")[0]
    r = client.get(f"/clip/{clip['id']}/sous-titres.srt")
    assert r.status_code == 200 and r.text.startswith("1\n00:00:00,")
    assert " --> " in r.text and "attachment" in r.headers["content-disposition"]
    from clipper import accounts
    accounts.create_user(db, "sous@exemple.fr", "motdepasse1")
    cli = TestClient(webapp.create_app(cfg), base_url="https://testserver")
    cli.post("/login", data={"email": "sous@exemple.fr", "password": "motdepasse1"}, follow_redirects=False)
    assert 'id="cap-form"' in cli.get("/compte").text
    opts = captions.options(db.user_by_email("admin"))
    assert opts == {"color": "or", "size": "grand", "mask": True, "fixes": [("bonjour", "Salut")]}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")
def test_decoupe_avec_dictionnaire(cfg, tmp_path):
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine", "-t", "4", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    out = tmp_path / "c.mp4"
    words = [W("clipeur", .2), W("putain", .8)]
    cut.cut_clip(cfg.for_format("vertical"), src, out, 0.0, 3.0, words=words,
                 caption_opts={"color": "cyan", "size": "petit", "mask": True, "fixes": [("clipeur", "Clipper")]})
    ass = next(tmp_path.glob("*.ass"), None) or next(out.parent.glob("**/*.ass"), None)
    assert out.exists() and out.stat().st_size > 5000
    if ass:
        text = ass.read_text(encoding="utf-8")
        assert "CLIPPER" in text and "P*****" in text
