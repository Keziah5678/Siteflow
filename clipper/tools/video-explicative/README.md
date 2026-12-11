# Vidéo de présentation Clipper (9:16, 61 s)

Vidéo pour TikTok / Reels / Shorts, au tutoiement, pour un public jeune qui veut lancer un business :
accroche, problème, logo, les 3 étapes (importer, l'IA choisit, clips prêts + publier), atouts, puis le
programme ambassadeurs (preuve du compte sans nombre d'abonnés requis, lien, 25 % de chaque paiement, retrait sans minimum ni délai,
commission annulée si remboursement), le parrainage pour les abonnés et l'appel à l'action.
Aucun prix ni montant de gains (pas de promesse de revenus).
Style « typographie animée » choisi avec UI UX Pro Max, dans l'identité de l'appli (nuit, or, violet-magenta).

`clipper.html` dessine chaque image avec `render(t)` (aucune animation CSS : rendu image par image exact).
Ouvrir `clipper.html?t=12` dans un navigateur affiche l'instant 12 s. Textes et durées des scènes : `SCENES`.

Fabrication (Playwright + ffmpeg, sans musique : ajouter un son tendance dans TikTok / Instagram) :

```bash
mkdir -p /tmp/frames && OUT=/tmp/frames node render.js
ffmpeg -framerate 30 -i /tmp/frames/%05d.jpg -f lavfi -i anullsrc=r=44100:cl=stereo -shortest \
  -c:v libx264 -crf 18 -pix_fmt yuv420p -c:a aac -movflags +faststart clipper-business-9x16.mp4
```

Zones laissées libres pour l'interface de TikTok : les 400 px du bas et la colonne de droite.
