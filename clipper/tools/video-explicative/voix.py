"""Fabrique la voix de Cléo : narration.wav + narration.js (durées des scènes, phrases, enveloppe de la bouche).

PIPER=/chemin/piper VOIX=/chemin/fr_FR-siwis-medium.onnx WAV=/tmp/narration.wav python3 voix.py
(le .wav n'est pas versionné : narration.js suffit pour l'animation)
Voix : Piper « fr_FR-siwis-medium » (gratuite, hors ligne, huggingface.co/rhasspy/piper-voices).
"""
import json, os, subprocess, tempfile, wave
from pathlib import Path

import numpy as np

ICI = Path(__file__).parent
FPS, SR = 30, 22050
LEAD, GAP, TAIL = 0.45, 0.18, 0.55   # silence avant la 1re phrase, entre phrases, après la dernière
SPEED = float(os.environ.get("VITESSE", "0.92"))  # < 1 = plus rapide

def tts(text: str, out: Path) -> np.ndarray:
    subprocess.run([os.environ["PIPER"], "-m", os.environ["VOIX"], "-f", str(out), "--length_scale", str(SPEED)],
                   input=text.encode(), check=True, capture_output=True)
    with wave.open(str(out)) as w:
        assert w.getframerate() == SR
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768

data = json.loads((ICI / "narration.json").read_text())
tmp = Path(tempfile.mkdtemp())
track, scenes, t0 = [], [], 0.0
for sc in data["scenes"]:
    cur, phrases = LEAD, []
    clips = []
    for k, ph in enumerate(sc["phrases"]):
        a = tts(ph.get("dit", ph["texte"]), tmp / f"{sc['id']}_{k}.wav")
        # coupe les silences de début et de fin de Piper
        idx = np.nonzero(np.abs(a) > 0.01)[0]
        a = a[max(0, idx[0] - 400): idx[-1] + 800] if len(idx) else a
        d = len(a) / SR
        phrases.append({"texte": ph["texte"], "a": round(t0 + cur, 3), "b": round(t0 + cur + d, 3)})
        clips.append((cur, a)); cur += d + GAP
    dur = max(sc["min"], cur - GAP + TAIL)
    buf = np.zeros(int(round(dur * SR)), np.float32)
    for at, a in clips:
        i = int(at * SR); buf[i:i + len(a)] += a[: len(buf) - i]
    track.append(buf)
    scenes.append({"id": sc["id"], "a": round(t0, 3), "b": round(t0 + dur, 3), "phrases": phrases})
    t0 += dur

audio = np.concatenate(track)
audio = audio / max(1e-6, np.abs(audio).max()) * 0.89
with wave.open(os.environ.get("WAV", str(ICI / "narration.wav")), "w") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
    w.writeframes((audio * 32767).astype(np.int16).tobytes())
# enveloppe (ouverture de la bouche) : volume par image, lissé
n = int(np.ceil(len(audio) / SR * FPS)); hop = SR / FPS
env = np.array([np.sqrt(np.mean(audio[int(i * hop): int((i + 1) * hop)] ** 2) + 1e-12) for i in range(n)])
env = np.clip(env / (np.percentile(env[env > 0.01], 95) if (env > 0.01).any() else 1), 0, 1)
env = np.convolve(env, [0.25, 0.5, 0.25], mode="same")
(ICI / "narration.js").write_text(
    "// Généré par voix.py : ne pas modifier à la main.\n"
    f"window.NARRATION = {json.dumps({'duration': round(t0, 3), 'scenes': scenes, 'env': [round(float(x), 2) for x in env]}, ensure_ascii=False)};\n")
print(f"durée {t0:.1f} s, {sum(len(s['phrases']) for s in scenes)} phrases")
