"""Assemble images + voix + « whoosh » aux raccords → MP4 9:16.

python3 montage.py FRAMES_DIR VOIX.wav SORTIE.mp4
Les whooshs sont fabriqués par ffmpeg (bruit rose filtré) : aucun son sous droits.
"""
import json, subprocess, sys
from pathlib import Path

frames, voice, out = sys.argv[1:4]
timing = json.loads((Path(__file__).parent / "timing.js").read_text()[len("const TIMING = "):].rstrip().rstrip(";"))
cuts = [s["b"] for s in timing["scenes"][:-1]]
inputs = ["-framerate", "30", "-i", f"{frames}/%05d.jpg", "-i", voice]
fc = []
for k, t in enumerate(cuts):
    inputs += ["-f", "lavfi", "-i", "anoisesrc=c=pink:d=0.55:a=0.6:r=44100"]
    ms = max(0, int((t - 0.3) * 1000))
    fc.append(f"[{k + 2}]highpass=f=500,lowpass=f=5000,afade=t=in:d=0.32,afade=t=out:st=0.32:d=0.23,volume=0.22,adelay={ms}|{ms}[w{k}]")
mix = "".join(f"[w{k}]" for k in range(len(cuts)))
fc.append("[1]aresample=44100,highpass=f=80,acompressor=threshold=-18dB:ratio=3:attack=5:release=80[v]")
fc.append(f"[v]{mix}amix=inputs={len(cuts) + 1}:normalize=0,loudnorm=I=-14:TP=-1.5[a]")
subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *inputs, "-filter_complex", ";".join(fc), "-map", "0:v", "-map", "[a]",
                "-c:v", "libx264", "-crf", "18", "-preset", "slow", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                "-shortest", "-movflags", "+faststart", out], check=True)
print("ok", out)
