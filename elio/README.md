# Elio — site vitrine

Site one-page pour **Elio**, growth operator pour créateurs TikTok.
HTML / CSS / JavaScript, sans framework ni étape de build.

```
elio/
  index.html             structure et contenus (FR)
  styles.css             thème : quasi-noir, blanc, accents dorés
  js/scene.js            décor procédural du hero (Canvas 2D)
  js/frames.js           lecteur de séquence d'images (ta vidéo)
  js/main.js             scroll lissé, titres en fondu, apparitions, menu, FAQ, formulaire
  scripts/extract-frames.sh   découpe d'une vidéo en images avec ffmpeg
  frames/                images extraites (vide par défaut)
  netlify.toml / vercel.json
```

## Lancer en local

```bash
cd elio
python3 -m http.server 4173     # ou : npx serve .
# → http://localhost:4173
```

(Le formulaire ne s'envoie pas en local : il a besoin de Netlify Forms ou d'un endpoint, voir plus bas.)

## Le hero cinématique

- Section de **500vh** avec un canvas collant (`position: sticky`) plein écran.
- La progression du scroll (0 → 1) est lue à chaque `requestAnimationFrame` puis **lissée**
  (`current += (target − current) · (1 − e^(−6.5·dt))`), ce qui donne le rendu « glissé ».
- Les 5 scènes de texte sont des blocs `.scene` avec `data-start` / `data-end` (en progression).
  Fondu entrant et sortant sur 5 % de scroll, avec un léger déplacement selon la position
  (centre, gauche, droite, bas).
- Le décor procédural évolue avec le scroll : nuit étoilée, la ville s'allume (l'audience),
  la poussière d'or forme un anneau (l'offre), puis l'aube et le soleil se lèvent derrière les crêtes.
- Qualité adaptative : si la machine ne tient pas 60 fps, la résolution du canvas baisse automatiquement.
- `prefers-reduced-motion` : pas de lissage ni de mouvement ambiant, titres en simple fondu,
  apparitions sans déplacement.

## Remplacer le décor par ta vidéo

1. Prépare une vidéo **sans coupe brutale**, idéalement 8 à 15 s, 16:9, sans texte incrusté.
2. Découpe-la en images :

   ```bash
   cd elio
   ./scripts/extract-frames.sh ma-video.mp4 24 1920
   # → frames/frame_0001.webp … et le nombre d'images à reporter
   ```

   Paramètres : images par seconde (24 par défaut) et largeur (1920 par défaut).
   Compte environ 100 à 250 images. Au-delà, le poids grimpe : baisse le fps ou la largeur
   (1280 suffit souvent).
3. Dans `index.html`, sur `<section id="hero">` :

   ```html
   data-hero-source="frames"
   data-frames-path="frames/frame_{i}.webp"
   data-frames-count="180"   <!-- le nombre affiché par le script -->
   data-frames-pad="4"
   ```

Les images se chargent du grossier au fin (1 image sur 16, puis 8, 4, 2, 1). Le hero est donc
utilisable immédiatement, et il affiche toujours l'image chargée la plus proche.
Pour revenir au décor procédural, remets `data-hero-source="procedural"`.

## Déploiement

Le dossier `elio/` est autonome : choisis-le comme dossier racine du déploiement.

**Netlify** : *Add new site → Import from Git*, **Base directory** `elio`, build command vide,
publish directory `.`. Le formulaire est détecté automatiquement par **Netlify Forms**
(`data-netlify="true"`) ; les demandes arrivent dans *Forms* du tableau de bord Netlify.

**Vercel** : *New Project*, **Root Directory** `elio`, Framework preset *Other*, sans build.
Vercel n'a pas de gestion de formulaire intégrée : crée un formulaire sur un service comme
Formspree, puis colle son URL dans `data-endpoint` sur `<form id="contactForm">`.

## Modifier les contenus

Tout le texte est dans `index.html` : scènes du hero, carte des services (libellé « Inclus »),
modèle, FAQ, formulaire et footer. Les couleurs sont des variables en tête de `styles.css`
(`--gold`, `--bg`, …).
