# Vidéo TikTok de Clipper : l'histoire de Léo (9:16, ~50 s, racontée par Cléo)

Format histoire (choix du 11/12/2026). Cléo est la narratrice : elle raconte, elle ne parle pas à la place de Clipper.
- partie 1 (~32 s) : « Léo cherche de quoi se faire de l'argent » → son idée : poster des clips, mais « je n'arrive
  pas à découper mes vidéos » → il essaie seul, une soirée, zéro clip → « Et si une IA pouvait faire ça ? » →
  logo + nom Clipper sur fond noir qui avance vers l'écran (scène `rev`, Cléo s'efface) → démo → « Problème n°1 réglé » ;
- partie 2 (~14 s) : « je n'ai pas d'argent pour commencer » → programme ambassadeur (gratuit, lien,
  25 % de chaque paiement des abonnés venus par lui, « ça peut même lui payer son abonnement ») ;
- fin : « Et toi, c'est quoi ton blocage ? Dis-le moi en commentaire ».
Léo est un personnage dessiné (pas un témoignage) : aucun chiffre de gains ni résultat inventé.
Voix : `VITESSE=0.88` pour `voix.py`.

**Cléo**, petite robot aux couleurs de Clipper, est en bas à gauche pendant toute la vidéo : sa bouche suit sa voix,
et sa bulle affiche la phrase en cours mot par mot (compréhensible même sans le son).
Texte de la narration : `narration.json` (`texte` affiché, `dit` = orthographe pour la voix, `min` = durée mini de la scène).
`voix.py` fabrique la voix (Piper, voix féminine française gratuite `fr_FR-siwis-medium`) et `narration.js`
(durées des scènes calées sur la voix, phrases, ouverture de la bouche). Après une modification du texte :

```bash
pip install piper-tts numpy   # + télécharger fr_FR-siwis-medium.onnx et .onnx.json (huggingface.co/rhasspy/piper-voices)
PIPER=piper VOIX=fr_FR-siwis-medium.onnx WAV=/tmp/narration.wav python3 voix.py
```
Style « typographie animée » choisi avec UI UX Pro Max, dans l'identité de l'appli (nuit, or, violet-magenta).

`clipper.html` dessine chaque image avec `render(t)` (aucune animation CSS : rendu image par image exact).
Ouvrir `clipper.html?t=12` dans un navigateur affiche l'instant 12 s. Textes et durées des scènes : `SCENES`.

Fabrication (Playwright + ffmpeg ; voix seule : une musique tendance peut être ajoutée dans TikTok à volume bas) :

```bash
mkdir -p /tmp/frames && OUT=/tmp/frames node render.js
ffmpeg -framerate 30 -i /tmp/frames/%05d.jpg -i /tmp/narration.wav \
  -af "highpass=f=80,acompressor=threshold=-18dB:ratio=3:attack=5:release=80,loudnorm=I=-14:TP=-1.5" \
  -c:v libx264 -crf 18 -pix_fmt yuv420p -c:a aac -b:a 160k -ar 44100 -shortest -movflags +faststart clipper-histoire-leo-v2-9x16.mp4
```

Zones laissées libres pour l'interface de TikTok : les 400 px du bas et la colonne de droite.
