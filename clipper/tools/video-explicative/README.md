# Première vidéo TikTok de Clipper (9:16, 33 s, racontée par Cléo)

Ton « naturel » (choix du 11/12/2026) : Cléo parle à quelqu'un comme une amie, pas une pub ; pas d'argent ni de
prix dans cette première vidéo (ça fait fuir). Stratégie :
- accroche en moins de 2 s qui interpelle sur une douleur connue : « Tu montes encore tes clips à la main ? » ;
- empathie (« Franchement, je te comprends ») puis démo du produit au centre (montrer, pas expliquer) ;
- Cléo se présente au milieu (« Moi, c'est Cléo. Donne-moi ta vidéo. ») : lien de proximité ;
- fin = question qui appelle des commentaires (« ta vidéo la plus longue, elle dure combien ? ») au lieu d'un
  appel à acheter ; « lien en bio » discret. Répondre aux commentaires par des vidéos donne la suite de la série.
- Vidéos suivantes (séries) : réponses aux commentaires, avant/après sur une vraie vidéo, puis le programme
  ambassadeurs présenté simplement (la version « business » avec ambassadeurs est dans l'historique git, commit 3fface3).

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
  -c:v libx264 -crf 18 -pix_fmt yuv420p -c:a aac -b:a 160k -ar 44100 -shortest -movflags +faststart clipper-premiere-video-9x16.mp4
```

Zones laissées libres pour l'interface de TikTok : les 400 px du bas et la colonne de droite.
