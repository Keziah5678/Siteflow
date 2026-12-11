"""Vidéo sans paroles (match de tennis, foot, concert) : temps forts repérés au son."""

import json
import subprocess
import wave

import numpy as np

from clipper import highlights, pipeline, selection, transcript
from tests.conftest import seed_video


def make_match(path, seconds, bursts, rate=8000):
    """Vidéo de test : ambiance calme + explosions de son (applaudissements) aux instants donnés."""
    rng = np.random.default_rng(1)
    audio = rng.normal(0, 0.01, seconds * rate)
    for t in bursts:
        a = int(t * rate)
        n = int(5 * rate)
        audio[a:a + n] += rng.normal(0, 0.25, n) * np.hanning(n)
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=green:s=160x90:r=5:d={seconds}",
                    "-i", str(wav), "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


def empty_deepgram(duration):
    return {"metadata": {"duration": duration}, "results": {"channels": [{"alternatives": [{"transcript": "", "words": []}]}]}}


def test_pics_de_son_trouves(tmp_path):
    video = make_match(tmp_path / "match.mp4", 360, [90, 200, 300])
    moments = highlights.select_moments(video, 30, 90, 15, 360)
    assert len(moments) == 3
    for m, peak in zip(sorted(moments, key=lambda m: m["start"]), [90, 200, 300]):
        assert m["start"] < peak + 2 < m["end"] <= peak + 15   # l'action avant, la réaction dedans
        assert 30 <= m["end"] - m["start"] <= 90


def test_match_sans_paroles_donne_des_clips(cfg, db, tmp_path):
    seed_video(cfg, db, "tennis", empty_deepgram(360))
    db.update_video("tennis", file_path=str(make_match(tmp_path / "tennis.mp4", 360, [60, 180, 290])))
    transcript.transcribe(cfg, db, "tennis")           # plus d'erreur « transcription vide »
    assert db.video("tennis")["status"] == "transcrite"
    vcfg = cfg.for_format("vertical")
    called = []
    cands = selection.select(vcfg, db, "tennis", lambda *a: called.append(a))
    assert len(cands) == 3 and not called               # pas d'appel à Claude pour la sélection
    row = db.video("tennis")
    assert row["status"] == "selectionnee" and row["note"] is None
    assert json.loads(row["meta_json"])["mode"] == "temps_forts"
    clips = db.clips("tennis")
    assert all(c["topic"].startswith("Temps fort n°") and c["start_sentence"] is None for c in clips)
    # les bornes ne touchent pas à ces clips (pas de phrases), qui sont déjà à la bonne durée
    pipeline.STEPS["selectionnee"][1](vcfg, db, "tennis")
    assert all(c["status"] == "candidat" for c in db.clips("tennis"))


def test_clip_de_match_monte_sans_sous_titres(cfg, db, tmp_path):
    from clipper import bounds, cut, titles
    from clipper.llm import ClaudeResult

    seed_video(cfg, db, "foot", empty_deepgram(240))
    db.update_video("foot", file_path=str(make_match(tmp_path / "foot.mp4", 240, [120])), format="vertical")
    transcript.transcribe(cfg, db, "foot")
    vcfg = cfg.for_format("vertical")
    selection.select(vcfg, db, "foot")
    bounds.apply_bounds(vcfg, db, "foot")
    seen = {}

    def fake(c, system, user, schema):
        seen["user"] = user
        ids = [cl["id"] for cl in db.clips("foot")]
        return ClaudeResult(json.dumps({"clips": [{"clip_id": i, "titles": ["Le point qui a tout changé"], "description": "d",
                                                   "tags": ["sport"], "thumbnail_text": "INCROYABLE"} for i in ids]}),
                            "claude-opus-5-5", 10, 10)
    titles.make_titles(vcfg, db, "foot", fake)
    assert "Temps fort n°1" in seen["user"]
    cut.cut_video(vcfg, db, "foot")
    clip = db.clips("foot")[0]
    assert clip["clip_path"] and (tmp_path / "x").parent.exists()
    from pathlib import Path
    assert Path(clip["clip_path"]).stat().st_size > 1000
