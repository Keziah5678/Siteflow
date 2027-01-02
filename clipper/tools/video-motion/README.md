# Vidéo Clipper en motion design (9:16, 49 s)

Inspirée de la technique d'une vidéo modèle (analyse : `ANALYSE.md`), aux couleurs de Clipper.
- `script.json` : texte de la voix par scène (`*mots*` = mis en couleur, `dit` = orthographe pour la voix).
- `voix.py` : voix off gratuite (Piper, `fr_FR-tom-medium`, `VITESSE=0.95`) → `voix.wav` + `timing.js` (instant de chaque mot).
- `video.html` : dessin de chaque image par `render(t)` (`video.html?t=12` affiche l'instant 12 s). Scènes dans `S`, raccords dans `TRANS`.
- `render.js` : images avec Playwright ; `montage.py` : images + voix + « whoosh » synthétiques → MP4 à −14 LUFS.

```bash
PIPER=piper VOIX=fr_FR-siwis-medium.onnx WAV=/tmp/voix.wav python3 voix.py
mkdir -p /tmp/frames && OUT=/tmp/frames node render.js          # ≈ 4 min
python3 montage.py /tmp/frames /tmp/voix.wav sortie/clipper-motion-9x16.mp4
```
Pas de musique (droits) : ajouter un son tendance dans TikTok, volume bas. Bas de l'écran et colonne de droite laissés libres.
