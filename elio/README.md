# Elio — site vitrine

Site one-page pour **Elio**, growth operator pour créateurs TikTok.
HTML / CSS / JavaScript, sans framework ni étape de build.

```
elio/
  index.html             structure et contenus (FR)
  styles.css             thème : quasi-noir, blanc, accents dorés
  js/scene3d.js          scène 3D du hero (WebGL, Three.js)
  js/scene.js            décor 2D de secours (Canvas 2D)
  js/frames.js           lecteur de séquence d'images (ta vidéo)
  js/main.js             scroll lissé, titres en fondu, apparitions, menu, FAQ, formulaire
  scripts/extract-frames.sh   découpe d'une vidéo en images avec ffmpeg
  frames/                images extraites (vide par défaut)
  vendor/three/          Three.js r160 embarqué (licence MIT) : aucun CDN requis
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
- **Scène 3D** (`data-hero-source="3d"`, par défaut) : une ville au bord d'une baie, la nuit.
  La caméra vole sur un trajet piloté par le scroll. Elle part d'un plan large sur la skyline,
  passe au ras de l'eau quand les fenêtres s'allument (l'audience), monte vers l'anneau de
  poussière d'or (l'offre), entre dans la grande avenue entre les tours, puis s'élève
  au-dessus de la ville quand le soleil se lève derrière les crêtes.
  Détails : reflets réels sur l'eau, façades et fenêtres procédurales (deux styles), couronnes
  dorées des tours, éclairage public, trafic, balises aviation, bateaux, brume, bloom, grain.
  Le trajet se règle dans `camPath` / `lookPath` (`js/scene3d.js`).
- **Repli automatique** sur le décor 2D (`js/scene.js`) si WebGL est indisponible.
- Qualité adaptative : si la machine ne tient pas 60 fps, la résolution baisse automatiquement.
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
Pour revenir à la scène 3D, remets `data-hero-source="3d"` (ou `"procedural"` pour le décor 2D).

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
fonctionnement, FAQ, formulaire et footer. Les couleurs sont des variables en tête de `styles.css`
(`--gold`, `--bg`, …).
