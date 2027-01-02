"""Voix off (Piper, gratuite) + minutage des mots pour video.html.

PIPER=… VOIX=…/fr_FR-siwis-medium.onnx WAV=/chemin/voix.wav python3 voix.py
Écrit timing.js (scènes, phrases, mots avec leur instant) à côté de ce script.
Les *mots* entre astérisques sont les mots mis en couleur.
"""
import json, os, re, subprocess, tempfile, wave
from pathlib import Path

import numpy as np

ICI = Path(__file__).parent
SR = int(json.loads(Path(os.environ["VOIX"] + ".json").read_text())["audio"]["sample_rate"])
LEAD, GAP, TAIL = 0.35, 0.24, 0.5
SPEED = float(os.environ.get("VITESSE", "1.0"))


def tts(text, out):
    subprocess.run([os.environ["PIPER"], "-m", os.environ["VOIX"], "-f", str(out), "--length_scale", str(SPEED)],
                   input=text.encode(), check=True, capture_output=True)
    with wave.open(str(out)) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    idx = np.nonzero(np.abs(a) > 0.012)[0]
    return a[max(0, idx[0] - 300): idx[-1] + 600] if len(idx) else a


def words_of(phrase):
    out, hot = [], False
    for tok in phrase.split():
        if out and not tok.replace("*", "").strip(",.:?!;"):
            out[-1]["w"] += " " + tok.replace("*", "")
            continue
        start = tok.startswith("*")
        if start:
            hot = True
        clean = tok.replace("*", "")
        out.append({"w": clean, "hot": hot})
        if tok.rstrip(",.:?!").endswith("*") or tok.endswith("*"):
            hot = False
    return out


def times(a, n_words, weights):
    """Place les mots : instants répartis sur la parole (poids = longueur), calés sur l'énergie."""
    env = np.convolve(np.abs(a), np.ones(SR // 50) / (SR // 50), mode="same")
    voiced = np.cumsum(env > 0.02)
    total = voiced[-1] or 1
    cum = np.concatenate([[0], np.cumsum(weights)]) / sum(weights)
    res = []
    for k in range(n_words):
        target = cum[k] * total
        i = int(np.searchsorted(voiced, target))
        res.append(i / SR)
    return res


data = json.loads((ICI / "script.json").read_text())
tmp = Path(tempfile.mkdtemp())
track, scenes, t0 = [], [], 0.0
for sc in data["scenes"]:
    cur, phrases, parts = LEAD, [], []
    for k, ph in enumerate(sc["phrases"]):
        said = (sc.get("dit") or [None] * 9)[k] if k < len(sc.get("dit", [])) else None
        a = tts(said or ph.replace("*", ""), tmp / f"{sc['id']}_{k}.wav")
        ws = words_of(ph)
        ts = times(a, len(ws), [len(w["w"]) + 2 for w in ws])
        d = len(a) / SR
        phrases.append({"a": round(t0 + cur, 3), "b": round(t0 + cur + d, 3),
                        "words": [dict(w, t=round(t0 + cur + t, 3)) for w, t in zip(ws, ts)]})
        parts.append((cur, a)); cur += d + GAP
    dur = max(sc["min"], cur - GAP + TAIL)
    buf = np.zeros(int(round(dur * SR)), np.float32)
    for at, a in parts:
        i = int(at * SR); buf[i:i + len(a)] += a[: len(buf) - i]
    track.append(buf)
    scenes.append({"id": sc["id"], "a": round(t0, 3), "b": round(t0 + dur, 3), "phrases": phrases})
    t0 += dur
audio = np.concatenate(track)
with wave.open(os.environ.get("WAV", str(ICI / "voix.wav")), "w") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
    w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
(ICI / "timing.js").write_text("const TIMING = " + json.dumps({"duration": round(t0, 3), "scenes": scenes}, ensure_ascii=False) + ";\n")
print("durée", round(t0, 2), "s,", len(scenes), "scènes")
